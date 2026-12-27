"""QA-06: End-to-end CPU performance, memory, and bounded-concurrency benchmark."""

from __future__ import annotations

import argparse
import io
import json
import os
import platform
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import psutil
import pymupdf
from PIL import Image, ImageDraw

from app.contracts.geometry import VisualRect
from app.ml_service.inference import PiiInferenceEngine
from app.ocr.classifier import classify_document
from app.verification.models import RedactionTarget
from app.verification.structure_check import verify_pdf_structure
from app.verification.text_check import verify_text_redaction
from config.system_config import SystemConfig

try:
    from app.redaction import (
        RedactionRegionInput,
        RedactionRequest,
        redact_pdf,
    )

    HAS_REDACTION_ENGINE = True
except ImportError:
    HAS_REDACTION_ENGINE = False

BENCHMARK_VERSION = "1.0.0"
DEFAULT_RSS_BUDGET_MB = 1024.0


@dataclass
class StageTiming:
    """Wall-clock timing and status for a single pipeline stage."""

    stage: str
    status: str
    total_ms: float
    ms_per_page: float
    items_processed: int


@dataclass
class ScenarioResult:
    """Measured latency, throughput, and RSS metrics for one synthetic PDF scenario."""

    doc_type: str
    page_count: int
    pdf_size_kb: float
    total_ms: float
    ms_per_page: float
    pages_per_sec: float
    peak_rss_mb: float
    rss_delta_mb: float
    within_timeout: bool
    within_rss_budget: bool
    stages: List[StageTiming]


class _RssSampler:
    """Background RSS peak sampler for the current process."""

    def __init__(self, interval_s: float = 0.01) -> None:
        self._proc = psutil.Process(os.getpid())
        self._interval_s = interval_s
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.start_rss_mb = 0.0
        self.peak_rss_mb = 0.0

    def _sample_once(self) -> float:
        rss_mb = self._proc.memory_info().rss / (1024 * 1024)
        if rss_mb > self.peak_rss_mb:
            self.peak_rss_mb = rss_mb
        return rss_mb

    def _run(self) -> None:
        while not self._stop.is_set():
            self._sample_once()
            self._stop.wait(self._interval_s)

    def __enter__(self) -> "_RssSampler":
        self.start_rss_mb = self._sample_once()
        self.peak_rss_mb = self.start_rss_mb
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        self._sample_once()


def _make_synthetic_scan_png(page_num: int, width: int = 600, height: int = 800) -> bytes:
    img = Image.new("RGB", (width, height), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle((40, 40, width - 40, 120), outline=(40, 40, 40), width=2)
    draw.text((60, 65), f"SYNTHETIC SCAN PAGE {page_num:03d}", fill=(10, 10, 10))
    draw.text((60, 150), f"Applicant: Synthetic User {page_num}", fill=(20, 20, 20))
    draw.text((60, 190), f"Email: synth.user.{page_num}@example.test", fill=(20, 20, 20))
    draw.text((60, 230), f"Phone: +84 90 000 {page_num:04d}", fill=(20, 20, 20))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def generate_synthetic_pdf(
    output_path: Path,
    *,
    doc_type: str,
    page_count: int,
) -> Path:
    """Create a deterministic, PII-free synthetic PDF of type native, scanned, or mixed."""
    if doc_type not in {"native", "scanned", "mixed"}:
        raise ValueError(f"Unsupported doc_type: {doc_type}")
    if page_count < 1:
        raise ValueError("page_count must be >= 1")

    doc = pymupdf.open()
    try:
        # Reuse a small set of synthetic raster tiles for speed on 50-page benchmarks
        cached_scan_png = _make_synthetic_scan_png(1) if doc_type == "scanned" else b""
        cached_mixed_png = (
            _make_synthetic_scan_png(1, width=320, height=180) if doc_type == "mixed" else b""
        )

        for idx in range(1, page_count + 1):
            page = doc.new_page(width=595, height=842)
            if doc_type in {"native", "mixed"}:
                lines = [
                    f"SYNTHETIC BENCHMARK DOCUMENT - PAGE {idx:03d}",
                    f"Full Name: Nguyen Van Synthetic {idx}",
                    f"Email: synthetic.user.{idx}@example.test",
                    f"Phone: 090123{idx:04d}",
                    f"ID Number: 079090{idx:06d}",
                    "Address: 123 Le Loi Street, District 1, Ho Chi Minh City",
                    "Date: 15/06/2026 | Reference: INV-BENCH-0001",
                ]
                y = 72.0
                for line in lines:
                    page.insert_text((64.0, y), line, fontsize=11)
                    y += 22.0
                if doc_type == "mixed":
                    page.insert_image(pymupdf.Rect(64, 260, 384, 440), stream=cached_mixed_png)
            else:
                page.insert_image(pymupdf.Rect(0, 0, 595, 842), stream=cached_scan_png)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(output_path), garbage=3, deflate=True)
    finally:
        doc.close()
    return output_path


def _extract_native_page_texts(pdf_path: Path) -> List[str]:
    texts: List[str] = []
    with pymupdf.open(str(pdf_path)) as doc:
        for page in doc:
            texts.append(page.get_text("text") or "")
    return texts


def benchmark_single_document(
    pdf_path: Path,
    *,
    doc_type: str,
    page_count: int,
    engine: PiiInferenceEngine,
    timeout_seconds: float,
    rss_budget_mb: float,
    work_dir: Path,
) -> ScenarioResult:
    """Measure OCR-01, ML-06, optional RED-01..07, and VER-01/VER-03 on one PDF."""
    pdf_size_kb = round(pdf_path.stat().st_size / 1024.0, 2)
    stages: List[StageTiming] = []

    with _RssSampler() as sampler:
        t_start = time.perf_counter()

        # Stage 1: OCR-01 document classification
        t0 = time.perf_counter()
        cls_results = classify_document(pdf_path)
        t1 = time.perf_counter()
        cls_ms = (t1 - t0) * 1000.0
        stages.append(
            StageTiming(
                stage="ocr_01_classify",
                status="measured",
                total_ms=round(cls_ms, 2),
                ms_per_page=round(cls_ms / page_count, 3),
                items_processed=len(cls_results),
            )
        )

        # Stage 2: ML-06 bilingual inference + hybrid arbiter
        page_texts = _extract_native_page_texts(pdf_path)
        t0 = time.perf_counter()
        total_entities = 0
        for text in page_texts:
            if text.strip():
                spans = engine.predict(text, lang_hint="mixed")
                total_entities += len(spans)
        t1 = time.perf_counter()
        ml_ms = (t1 - t0) * 1000.0
        stages.append(
            StageTiming(
                stage="ml_06_inference_hybrid",
                status="measured",
                total_ms=round(ml_ms, 2),
                ms_per_page=round(ml_ms / page_count, 3),
                items_processed=total_entities,
            )
        )

        # Stage 3: RED-01..07 destructive redaction (if merged on current branch)
        verify_pdf_path = pdf_path
        sample_targets = [
            RedactionTarget(
                region_id=f"bench-p{p}-email",
                page_number=p,
                rect=VisualRect(x0=60.0, y0=102.0, x1=320.0, y1=124.0),
            )
            for p in range(1, page_count + 1)
        ]

        if HAS_REDACTION_ENGINE:
            out_pdf = work_dir / f"{pdf_path.stem}_redacted.pdf"
            req = RedactionRequest(
                document_id=f"bench-{doc_type}-{page_count}",
                revision_id="rev-bench-1",
                revision_no=1,
                revision_status="LOCKED",
                regions=[
                    RedactionRegionInput(
                        region_id=t.region_id,
                        page_number=t.page_number,
                        visual_rects=[[t.rect.x0, t.rect.y0, t.rect.x1, t.rect.y1]],
                        status="ACCEPTED",
                    )
                    for t in sample_targets
                ],
            )
            t0 = time.perf_counter()
            redact_pdf(input_pdf=pdf_path, output_pdf=out_pdf, request=req)
            t1 = time.perf_counter()
            red_ms = (t1 - t0) * 1000.0
            verify_pdf_path = out_pdf
            stages.append(
                StageTiming(
                    stage="red_01_07_redaction",
                    status="measured",
                    total_ms=round(red_ms, 2),
                    ms_per_page=round(red_ms / page_count, 3),
                    items_processed=len(sample_targets),
                )
            )
        else:
            stages.append(
                StageTiming(
                    stage="red_01_07_redaction",
                    status="skipped_module_not_on_branch",
                    total_ms=0.0,
                    ms_per_page=0.0,
                    items_processed=0,
                )
            )

        # Stage 4: VER-01 text check + VER-03 structural audit
        t0 = time.perf_counter()
        verify_text_redaction(verify_pdf_path, sample_targets)
        verify_pdf_structure(verify_pdf_path)
        t1 = time.perf_counter()
        ver_ms = (t1 - t0) * 1000.0
        stages.append(
            StageTiming(
                stage="ver_01_03_verification",
                status="measured",
                total_ms=round(ver_ms, 2),
                ms_per_page=round(ver_ms / page_count, 3),
                items_processed=page_count,
            )
        )

        total_ms = (time.perf_counter() - t_start) * 1000.0

    rss_delta_mb = max(0.0, sampler.peak_rss_mb - sampler.start_rss_mb)
    pages_per_sec = page_count / max(total_ms / 1000.0, 1e-6)
    return ScenarioResult(
        doc_type=doc_type,
        page_count=page_count,
        pdf_size_kb=pdf_size_kb,
        total_ms=round(total_ms, 2),
        ms_per_page=round(total_ms / page_count, 3),
        pages_per_sec=round(pages_per_sec, 2),
        peak_rss_mb=round(sampler.peak_rss_mb, 2),
        rss_delta_mb=round(rss_delta_mb, 2),
        within_timeout=(total_ms / 1000.0) <= timeout_seconds,
        within_rss_budget=sampler.peak_rss_mb <= rss_budget_mb,
        stages=stages,
    )


def benchmark_bounded_concurrency(
    pdf_paths: Sequence[Path],
    *,
    doc_type: str,
    page_count: int,
    engine: PiiInferenceEngine,
    max_workers: int,
    timeout_seconds: float,
    rss_budget_mb: float,
    work_dir: Path,
) -> Dict[str, Any]:
    """Compare sequential vs bounded ThreadPoolExecutor execution (OPS-03 worker_concurrency)."""
    # Sequential baseline
    with _RssSampler() as seq_sampler:
        t0 = time.perf_counter()
        for idx, path in enumerate(pdf_paths):
            benchmark_single_document(
                path,
                doc_type=doc_type,
                page_count=page_count,
                engine=engine,
                timeout_seconds=timeout_seconds,
                rss_budget_mb=rss_budget_mb,
                work_dir=work_dir / f"seq_{idx}",
            )
        seq_ms = (time.perf_counter() - t0) * 1000.0

    # Bounded concurrent execution
    def _run_one(item: tuple[int, Path]) -> ScenarioResult:
        idx, path = item
        sub_dir = work_dir / f"conc_{idx}"
        sub_dir.mkdir(parents=True, exist_ok=True)
        return benchmark_single_document(
            path,
            doc_type=doc_type,
            page_count=page_count,
            engine=engine,
            timeout_seconds=timeout_seconds,
            rss_budget_mb=rss_budget_mb,
            work_dir=sub_dir,
        )

    with _RssSampler() as conc_sampler:
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(_run_one, enumerate(pdf_paths)))
        conc_ms = (time.perf_counter() - t0) * 1000.0

    total_pages = len(pdf_paths) * page_count
    speedup = seq_ms / max(conc_ms, 1e-6)
    return {
        "job_count": len(pdf_paths),
        "pages_per_job": page_count,
        "total_pages": total_pages,
        "max_workers": max_workers,
        "sequential_total_ms": round(seq_ms, 2),
        "concurrent_total_ms": round(conc_ms, 2),
        "speedup_ratio": round(speedup, 2),
        "concurrent_pages_per_sec": round(total_pages / max(conc_ms / 1000.0, 1e-6), 2),
        "sequential_peak_rss_mb": round(seq_sampler.peak_rss_mb, 2),
        "concurrent_peak_rss_mb": round(conc_sampler.peak_rss_mb, 2),
        "all_within_timeout": all(r.within_timeout for r in results),
        "all_within_rss_budget": conc_sampler.peak_rss_mb <= rss_budget_mb,
    }


def run_benchmark_suite(
    *,
    page_counts: Sequence[int] = (10, 50),
    doc_types: Sequence[str] = ("native", "scanned", "mixed"),
    concurrency_jobs: int = 4,
    concurrency_pages: int = 10,
    max_workers: Optional[int] = None,
    rss_budget_mb: float = DEFAULT_RSS_BUDGET_MB,
) -> Dict[str, Any]:
    """Run the full QA-06 benchmark suite and return a PII-free metrics dictionary."""
    cfg = SystemConfig()
    workers = max_workers or cfg.worker_concurrency
    timeout_s = float(cfg.job_timeout_seconds)

    engine = PiiInferenceEngine()
    spacy_loaded = getattr(engine, "_spacy_nlp", None) is not None
    en_ner_obj = getattr(engine, "_en_ner", None)
    en_ner_available = bool(getattr(en_ner_obj, "is_available", False)) if en_ner_obj else False

    scenarios: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="qa06_bench_") as tmp:
        tmp_path = Path(tmp)

        for pages in page_counts:
            for dtype in doc_types:
                pdf_path = generate_synthetic_pdf(
                    tmp_path / f"synth_{dtype}_{pages}p.pdf",
                    doc_type=dtype,
                    page_count=pages,
                )
                sub_dir = tmp_path / f"run_{dtype}_{pages}"
                sub_dir.mkdir(parents=True, exist_ok=True)
                res = benchmark_single_document(
                    pdf_path,
                    doc_type=dtype,
                    page_count=pages,
                    engine=engine,
                    timeout_seconds=timeout_s,
                    rss_budget_mb=rss_budget_mb,
                    work_dir=sub_dir,
                )
                scenarios.append(asdict(res))

        # Bounded concurrency check using synthetic native PDFs
        conc_pdfs = [
            generate_synthetic_pdf(
                tmp_path / f"conc_native_{i}.pdf",
                doc_type="native",
                page_count=concurrency_pages,
            )
            for i in range(concurrency_jobs)
        ]
        concurrency_summary = benchmark_bounded_concurrency(
            conc_pdfs,
            doc_type="native",
            page_count=concurrency_pages,
            engine=engine,
            max_workers=workers,
            timeout_seconds=timeout_s,
            rss_budget_mb=rss_budget_mb,
            work_dir=tmp_path / "conc_runs",
        )

    all_passed = (
        all(s["within_timeout"] and s["within_rss_budget"] for s in scenarios)
        and concurrency_summary["all_within_timeout"]
        and concurrency_summary["all_within_rss_budget"]
    )

    return {
        "benchmark_name": "qa-06-e2e-performance-benchmark",
        "benchmark_version": BENCHMARK_VERSION,
        "function_id": "QA-06",
        "contains_real_pii": False,
        "environment": {
            "os": platform.system(),
            "os_release": platform.release(),
            "python_version": platform.python_version(),
            "cpu_count_logical": os.cpu_count() or 1,
            "spacy_vn_model_loaded": spacy_loaded,
            "en_neural_ner_available": en_ner_available,
            "redaction_engine_available": HAS_REDACTION_ENGINE,
        },
        "ops_03_limits": {
            "job_timeout_seconds": cfg.job_timeout_seconds,
            "max_file_size_mb": cfg.max_file_size_mb,
            "max_pdf_pages": cfg.max_pdf_pages,
            "worker_concurrency": workers,
            "ml_max_concurrency": cfg.ml_max_concurrency,
            "rss_budget_mb": rss_budget_mb,
        },
        "all_limits_satisfied": all_passed,
        "scenarios": scenarios,
        "bounded_concurrency": concurrency_summary,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="QA-06: Run CPU performance, RSS, and bounded-concurrency benchmark."
    )
    parser.add_argument(
        "--pages",
        type=int,
        nargs="+",
        default=[10, 50],
        help="Page counts to benchmark (default: 10 50).",
    )
    parser.add_argument(
        "--doc-types",
        nargs="+",
        default=["native", "scanned", "mixed"],
        choices=["native", "scanned", "mixed"],
        help="Document types to benchmark.",
    )
    parser.add_argument(
        "--concurrency-jobs",
        type=int,
        default=4,
        help="Number of documents in the bounded-concurrency test.",
    )
    parser.add_argument(
        "--concurrency-pages",
        type=int,
        default=10,
        help="Pages per document in the bounded-concurrency test.",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write JSON benchmark metrics.",
    )
    args = parser.parse_args(argv)

    result = run_benchmark_suite(
        page_counts=args.pages,
        doc_types=args.doc_types,
        concurrency_jobs=args.concurrency_jobs,
        concurrency_pages=args.concurrency_pages,
    )

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(result, indent=2))
    return 0 if result["all_limits_satisfied"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
