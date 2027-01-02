"""QA-06: End-to-end CPU performance, child-process RSS, concurrency, and review-effort benchmark."""

from __future__ import annotations

import argparse
import io
import json
import os
import platform
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

import psutil
import pymupdf
from PIL import Image, ImageDraw

from app.contracts.geometry import VisualRect
from app.contracts.ml_service import (
    DetectBlockInput,
    DetectBlockResult,
    DetectedSpanDTO,
    DetectResponse,
)
from app.ml_service.inference import PiiInferenceEngine
from app.ocr.classifier import classify_document
from app.ocr.scanned_extractor import extract_scanned_page
from app.ocr.tesseract_engine import TesseractOcrEngine
from app.redaction import (
    RedactionRegionInput,
    RedactionRequest,
    redact_pdf,
)
from app.verification.integrity_check import extract_expected_page_specs
from app.verification.models import RedactionTarget
from app.verification.runner import run_verification
from config.system_config import SystemConfig

BENCHMARK_VERSION = "2.0.0"
DEFAULT_RSS_BUDGET_MB = 1024.0
DEFAULT_OCR_DPI = 300.0
_REDACTION_LOCK = threading.Lock()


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
    """Measured latency, throughput, verification status, and process-tree RSS for one PDF scenario."""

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
    verification_overall_status: str
    verification_checks: Dict[str, str] = field(default_factory=dict)
    verification_total_leaks: int = 0
    stages: List[StageTiming] = field(default_factory=list)


class _RssSampler:
    """Background RSS peak sampler summing parent process and all active child subprocesses."""

    def __init__(self, interval_s: float = 0.01) -> None:
        self._proc = psutil.Process(os.getpid())
        self._interval_s = interval_s
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.start_rss_mb = 0.0
        self.peak_rss_mb = 0.0

    def _process_tree_rss_bytes(self) -> int:
        total = 0
        try:
            total += int(self._proc.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            return total
        try:
            children = self._proc.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            children = []
        for child in children:
            try:
                total += int(child.memory_info().rss)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return total

    def _sample_once(self) -> float:
        rss_mb = self._process_tree_rss_bytes() / (1024 * 1024)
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


class _InProcessMlClient:
    """In-process adapter matching `MlServiceClient.detect_blocks` for VER-06 rescan."""

    def __init__(self, engine: PiiInferenceEngine) -> None:
        self._engine = engine

    def detect_blocks(
        self,
        blocks: Sequence[Union[DetectBlockInput, Dict[str, Any]]],
        request_id: Optional[str] = None,
    ) -> DetectResponse:
        results: List[DetectBlockResult] = []
        for raw_block in blocks:
            blk = (
                raw_block
                if isinstance(raw_block, DetectBlockInput)
                else DetectBlockInput.model_validate(raw_block)
            )
            detected_lang = self._engine.detect_language(blk.text) if blk.lang_hint == "auto" else blk.lang_hint
            spans = self._engine.predict(blk.text, lang_hint=blk.lang_hint)
            results.append(
                DetectBlockResult(
                    block_id=blk.block_id,
                    detected_lang=detected_lang,
                    spans=[
                        DetectedSpanDTO(
                            entity_id=s.entity_id,
                            start=s.start,
                            end=s.end,
                            raw_label=s.raw_label,
                            canonical_group=s.canonical_group,
                            score=s.score,
                            source=s.source,
                            model_version=s.model_version,
                            attribution=s.attribution,
                        )
                        for s in spans
                    ],
                )
            )
        return DetectResponse(
            request_id=request_id or "qa06-ver06-rescan",
            model_version=self._engine.model_version,
            degraded=False,
            results=results,
        )


def _positive_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected positive integer, got '{raw}'.") from exc
    if value < 1:
        raise argparse.ArgumentTypeError(f"Value must be >= 1, got {value}.")
    return value


def _positive_float(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected positive number, got '{raw}'.") from exc
    if value <= 0.0:
        raise argparse.ArgumentTypeError(f"Value must be > 0, got {value}.")
    return value


def _make_synthetic_scan_png(page_num: int, width: int = 600, height: int = 800) -> bytes:
    img = Image.new("RGB", (width, height), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle((40, 40, width - 40, 110), outline=(40, 40, 40), width=2)
    draw.text((60, 65), f"SYNTHETIC SCAN HEADER {page_num:03d}", fill=(10, 10, 10))
    draw.text((60, 145), f"Applicant: Synthetic User {page_num}", fill=(20, 20, 20))
    draw.text((60, 185), f"Email: synth.user.{page_num}@example.test", fill=(20, 20, 20))
    draw.text((60, 225), f"Phone: +84 90 000 {page_num:04d}", fill=(20, 20, 20))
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
        cached_scan_png = _make_synthetic_scan_png(1) if doc_type == "scanned" else b""
        cached_mixed_png = (
            _make_synthetic_scan_png(1, width=320, height=180) if doc_type == "mixed" else b""
        )

        for idx in range(1, page_count + 1):
            page = doc.new_page(width=595, height=842)
            if doc_type in {"native", "mixed"}:
                # Non-PII header preserved outside the redaction target box
                page.insert_text((64.0, 56.0), f"SYNTHETIC BENCHMARK HEADER {idx:03d}", fontsize=11)
                # Synthetic PII block inside [56, 82, 520, 228] for clean full-block redaction
                pii_lines = [
                    f"Full Name: Nguyen Van Synthetic {idx}",
                    f"Email: synthetic.user.{idx}@example.test",
                    f"Phone: 090123{idx:04d}",
                    f"ID Number: 079090{idx:06d}",
                    "Address: 123 Le Loi Street, District 1, Ho Chi Minh City",
                    "Date: 15/06/2026 | Reference: INV-BENCH-0001",
                ]
                y = 96.0
                for line in pii_lines:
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


def _run_scanned_or_mixed_ocr_stage(
    pdf_path: Path,
    *,
    doc_type: str,
    page_count: int,
    ocr_dpi: float = DEFAULT_OCR_DPI,
) -> tuple[StageTiming, List[str]]:
    """Run real 300 DPI rendering + Tesseract OCR on scanned/mixed PDFs (or 300 DPI render-only if no tesseract)."""
    if doc_type == "native":
        return (
            StageTiming(
                stage="ocr_03_04_scanned_ocr",
                status="not_applicable_native",
                total_ms=0.0,
                ms_per_page=0.0,
                items_processed=0,
            ),
            [],
        )

    tesseract_bin = shutil.which("tesseract")
    ocr_texts: List[str] = []
    t0 = time.perf_counter()

    with pymupdf.open(str(pdf_path)) as doc:
        if tesseract_bin is not None:
            ocr_engine = TesseractOcrEngine(tesseract_cmd=tesseract_bin, lang="eng")
            for page in doc:
                res = extract_scanned_page(page, engine=ocr_engine, dpi=ocr_dpi)
                ocr_texts.append(" ".join(tok.text for tok in res.tokens))
            stage_status = "measured_tesseract"
        else:
            # Measure real 300 DPI page rasterization cost even when Tesseract binary is absent
            for page in doc:
                _ = page.get_pixmap(dpi=int(ocr_dpi))
                ocr_texts.append("")
            stage_status = "render_only_tesseract_unavailable"

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return (
        StageTiming(
            stage="ocr_03_04_scanned_ocr",
            status=stage_status,
            total_ms=round(elapsed_ms, 2),
            ms_per_page=round(elapsed_ms / page_count, 3),
            items_processed=page_count,
        ),
        ocr_texts,
    )


def benchmark_single_document(
    pdf_path: Path,
    *,
    doc_type: str,
    page_count: int,
    engine: PiiInferenceEngine,
    timeout_seconds: float,
    rss_budget_mb: float,
    work_dir: Path,
    ocr_dpi: float = DEFAULT_OCR_DPI,
) -> ScenarioResult:
    """Measure OCR-01, OCR-03/04, ML-06, RED-01..07, and VER-01..06 on one synthetic PDF."""
    work_dir.mkdir(parents=True, exist_ok=True)
    pdf_size_kb = round(pdf_path.stat().st_size / 1024.0, 2)
    stages: List[StageTiming] = []
    ml_client = _InProcessMlClient(engine)

    # Target box covers the synthetic PII block (or scanned PII strip) while preserving header
    if doc_type == "scanned":
        target_box = (40.0, 125.0, 560.0, 275.0)
    else:
        target_box = (56.0, 82.0, 520.0, 228.0)

    sample_targets = [
        RedactionTarget(
            region_id=f"bench-p{p}-pii",
            page_number=p,
            rect=VisualRect(*target_box),
        )
        for p in range(1, page_count + 1)
    ]

    with _RssSampler() as sampler:
        t_start = time.perf_counter()

        # Stage 1: OCR-01 document classification
        t0 = time.perf_counter()
        cls_results = classify_document(pdf_path)
        cls_ms = (time.perf_counter() - t0) * 1000.0
        stages.append(
            StageTiming(
                stage="ocr_01_classify",
                status="measured",
                total_ms=round(cls_ms, 2),
                ms_per_page=round(cls_ms / page_count, 3),
                items_processed=len(cls_results),
            )
        )

        # Stage 2: OCR-03/04 scanned & mixed 300 DPI rendering + Tesseract OCR
        ocr_stage, ocr_texts = _run_scanned_or_mixed_ocr_stage(
            pdf_path,
            doc_type=doc_type,
            page_count=page_count,
            ocr_dpi=ocr_dpi,
        )
        stages.append(ocr_stage)

        # Stage 3: ML-06 bilingual inference + hybrid arbiter
        native_texts = _extract_native_page_texts(pdf_path)
        combined_texts = [
            "\n".join(part for part in (n_txt, o_txt) if part.strip())
            for n_txt, o_txt in zip(
                native_texts,
                ocr_texts if ocr_texts else [""] * len(native_texts),
            )
        ]
        t0 = time.perf_counter()
        total_entities = 0
        for text in combined_texts:
            if text.strip():
                spans = engine.predict(text, lang_hint="mixed")
                total_entities += len(spans)
        ml_ms = (time.perf_counter() - t0) * 1000.0
        stages.append(
            StageTiming(
                stage="ml_06_inference_hybrid",
                status="measured",
                total_ms=round(ml_ms, 2),
                ms_per_page=round(ml_ms / page_count, 3),
                items_processed=total_entities,
            )
        )

        # Stage 4: RED-01..07 destructive redaction
        expected_pages = extract_expected_page_specs(pdf_path)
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
        with _REDACTION_LOCK:
            redact_pdf(input_pdf=pdf_path, output_pdf=out_pdf, request=req)
        red_ms = (time.perf_counter() - t0) * 1000.0
        stages.append(
            StageTiming(
                stage="red_01_07_redaction",
                status="measured",
                total_ms=round(red_ms, 2),
                ms_per_page=round(red_ms / page_count, 3),
                items_processed=len(sample_targets),
            )
        )

        # Stage 5: VER-01..06 full independent verification suite
        t0 = time.perf_counter()
        ver_summary = run_verification(
            out_pdf,
            sample_targets,
            expected_page_boxes=expected_pages,
            ml_client=ml_client,
            run_image_check=True,
            run_rendered_ocr=shutil.which("tesseract") is not None,
            tesseract_lang="eng",
        )
        ver_ms = (time.perf_counter() - t0) * 1000.0
        stages.append(
            StageTiming(
                stage="ver_01_06_verification",
                status=f"measured_{ver_summary.overall_status.lower()}",
                total_ms=round(ver_ms, 2),
                ms_per_page=round(ver_ms / page_count, 3),
                items_processed=page_count,
            )
        )

        total_ms = (time.perf_counter() - t_start) * 1000.0

    ver_checks = {code: res.status for code, res in sorted(ver_summary.checks.items())}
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
        verification_overall_status=ver_summary.overall_status,
        verification_checks=ver_checks,
        verification_total_leaks=sum(c.leak_count for c in ver_summary.checks.values()),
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
    ocr_dpi: float = DEFAULT_OCR_DPI,
) -> Dict[str, Any]:
    """Compare sequential vs bounded ThreadPoolExecutor execution (OPS-03 worker_concurrency)."""
    work_dir.mkdir(parents=True, exist_ok=True)

    with _RssSampler() as seq_sampler:
        t0 = time.perf_counter()
        for idx, path in enumerate(pdf_paths):
            seq_dir = work_dir / f"seq_{idx}"
            seq_dir.mkdir(parents=True, exist_ok=True)
            benchmark_single_document(
                path,
                doc_type=doc_type,
                page_count=page_count,
                engine=engine,
                timeout_seconds=timeout_seconds,
                rss_budget_mb=rss_budget_mb,
                work_dir=seq_dir,
                ocr_dpi=ocr_dpi,
            )
        seq_ms = (time.perf_counter() - t0) * 1000.0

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
            ocr_dpi=ocr_dpi,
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
        "total_leaks_across_jobs": sum(r.verification_total_leaks for r in results),
    }


def measure_review_effort_baseline(
    repo_root: Path,
    engine: PiiInferenceEngine,
    *,
    triage_seconds_per_proposal: float = 1.5,
    manual_box_seconds_per_entity: float = 8.0,
    page_scan_seconds: float = 12.0,
) -> Dict[str, Any]:
    """Measure reviewer edit actions and modeled time vs manual redaction on DATA-04 native/mixed PDFs."""
    manifest_path = repo_root / "evaluation" / "gold_suite" / "manifest.json"
    if not manifest_path.exists():
        return {"status": "skipped_gold_suite_missing"}

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pdfs_dir = manifest_path.parent / "pdfs"

    docs_evaluated = 0
    total_gt_entities = 0
    auto_accepted = 0
    false_positives_rejected = 0
    manual_boxes_added = 0
    inference_total_ms = 0.0

    for doc_meta in manifest.get("documents", []):
        if doc_meta.get("doc_type") not in {"native", "mixed"}:
            continue
        pdf_path = pdfs_dir / str(doc_meta["filename"])
        if not pdf_path.exists():
            continue

        docs_evaluated += 1
        page_texts = _extract_native_page_texts(pdf_path)
        full_text = "\n".join(page_texts)

        t0 = time.perf_counter()
        predicted = engine.predict(full_text, lang_hint=doc_meta.get("language", "mixed"))
        inference_total_ms += (time.perf_counter() - t0) * 1000.0

        gt_texts = [str(e.get("text", "")).strip().lower() for e in doc_meta.get("entities", []) if e.get("text")]
        pred_texts = [str(p.text).strip().lower() for p in predicted if p.text.strip()]

        matched_pred_indices: set[int] = set()
        for gt_val in gt_texts:
            total_gt_entities += 1
            hit_idx = next(
                (
                    i
                    for i, pv in enumerate(pred_texts)
                    if i not in matched_pred_indices and (gt_val in pv or pv in gt_val)
                ),
                None,
            )
            if hit_idx is not None:
                matched_pred_indices.add(hit_idx)
                auto_accepted += 1
            else:
                manual_boxes_added += 1

        false_positives_rejected += max(0, len(pred_texts) - len(matched_pred_indices))

    manual_actions = total_gt_entities
    assisted_triage_actions = auto_accepted + false_positives_rejected
    assisted_manual_adds = manual_boxes_added

    manual_total_s = docs_evaluated * page_scan_seconds + manual_actions * manual_box_seconds_per_entity
    assisted_total_s = (
        (inference_total_ms / 1000.0)
        + assisted_triage_actions * triage_seconds_per_proposal
        + assisted_manual_adds * manual_box_seconds_per_entity
    )
    time_saved_pct = (
        ((manual_total_s - assisted_total_s) / manual_total_s) * 100.0 if manual_total_s > 0 else 0.0
    )

    return {
        "status": "measured_on_data04_native_and_mixed",
        "documents_evaluated": docs_evaluated,
        "total_ground_truth_entities": total_gt_entities,
        "auto_accepted_proposals": auto_accepted,
        "false_positives_rejected": false_positives_rejected,
        "manual_boxes_added": manual_boxes_added,
        "auto_recall_pct": round((auto_accepted / max(total_gt_entities, 1)) * 100.0, 2),
        "inference_total_ms": round(inference_total_ms, 2),
        "time_model_assumptions_s": {
            "triage_seconds_per_proposal": triage_seconds_per_proposal,
            "manual_box_seconds_per_entity": manual_box_seconds_per_entity,
            "page_scan_seconds": page_scan_seconds,
        },
        "manual_baseline_total_seconds": round(manual_total_s, 2),
        "assisted_review_total_seconds": round(assisted_total_s, 2),
        "estimated_time_reduction_pct": round(time_saved_pct, 2),
    }


def run_benchmark_suite(
    *,
    page_counts: Sequence[int] = (10, 50),
    doc_types: Sequence[str] = ("native", "scanned", "mixed"),
    concurrency_jobs: int = 4,
    concurrency_pages: int = 10,
    max_workers: Optional[int] = None,
    rss_budget_mb: float = DEFAULT_RSS_BUDGET_MB,
    ocr_dpi: float = DEFAULT_OCR_DPI,
    include_review_effort: bool = False,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run the full QA-06 benchmark suite and return a PII-free metrics dictionary."""
    cfg = SystemConfig()
    workers = cfg.worker_concurrency if max_workers is None else max_workers
    if workers < 1:
        raise ValueError(f"max_workers must be >= 1, got {workers}.")
    if rss_budget_mb <= 0.0:
        raise ValueError(f"rss_budget_mb must be > 0, got {rss_budget_mb}.")

    timeout_s = float(cfg.job_timeout_seconds)
    engine = PiiInferenceEngine()
    spacy_loaded = getattr(engine, "_spacy_nlp", None) is not None
    en_ner_obj = getattr(engine, "_en_ner", None)
    en_ner_available = bool(getattr(en_ner_obj, "is_available", False)) if en_ner_obj else False

    scenarios: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="qa06_bench_") as tmp:
        tmp_path = Path(tmp)

        for pages in page_counts:
            if pages < 1:
                raise ValueError(f"page_count must be >= 1, got {pages}.")
            for dtype in doc_types:
                pdf_path = generate_synthetic_pdf(
                    tmp_path / f"synth_{dtype}_{pages}p.pdf",
                    doc_type=dtype,
                    page_count=pages,
                )
                sub_dir = tmp_path / f"run_{dtype}_{pages}"
                res = benchmark_single_document(
                    pdf_path,
                    doc_type=dtype,
                    page_count=pages,
                    engine=engine,
                    timeout_seconds=timeout_s,
                    rss_budget_mb=rss_budget_mb,
                    work_dir=sub_dir,
                    ocr_dpi=ocr_dpi,
                )
                scenarios.append(asdict(res))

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
            ocr_dpi=ocr_dpi,
        )

    review_effort: Optional[Dict[str, Any]] = None
    if include_review_effort:
        root = (repo_root or Path(__file__).resolve().parents[1]).resolve()
        review_effort = measure_review_effort_baseline(root, engine)

    all_passed = (
        all(
            s["within_timeout"]
            and s["within_rss_budget"]
            and s["verification_total_leaks"] == 0
            and s["verification_checks"].get("VER-01") == "PASS"
            and s["verification_checks"].get("VER-04") == "PASS"
            for s in scenarios
        )
        and concurrency_summary["all_within_timeout"]
        and concurrency_summary["all_within_rss_budget"]
        and concurrency_summary["total_leaks_across_jobs"] == 0
    )

    payload: Dict[str, Any] = {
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
            "redaction_engine_available": True,
            "qpdf_available": shutil.which("qpdf") is not None,
            "pdftoppm_available": shutil.which("pdftoppm") is not None,
            "tesseract_available": shutil.which("tesseract") is not None,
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
    if review_effort is not None:
        payload["review_effort_baseline"] = review_effort
    return payload


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="QA-06: Run CPU performance, process-tree RSS, concurrency, and review-effort benchmark."
    )
    parser.add_argument(
        "--pages",
        type=_positive_int,
        nargs="+",
        default=[10, 50],
        help="Positive page counts to benchmark (default: 10 50).",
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
        type=_positive_int,
        default=4,
        help="Number of documents in the bounded-concurrency test.",
    )
    parser.add_argument(
        "--concurrency-pages",
        type=_positive_int,
        default=10,
        help="Pages per document in the bounded-concurrency test.",
    )
    parser.add_argument(
        "--max-workers",
        type=_positive_int,
        default=None,
        help="Override worker_concurrency for the bounded-concurrency test.",
    )
    parser.add_argument(
        "--rss-budget-mb",
        type=_positive_float,
        default=DEFAULT_RSS_BUDGET_MB,
        help="Process-tree RSS budget in MB (default: 1024.0).",
    )
    parser.add_argument(
        "--ocr-dpi",
        type=_positive_float,
        default=DEFAULT_OCR_DPI,
        help="DPI used when rendering scanned/mixed pages for OCR (default: 300.0).",
    )
    parser.add_argument(
        "--with-review-effort",
        action="store_true",
        help="Measure reviewer edit counts and modeled duration vs manual redaction on DATA-04.",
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
        max_workers=args.max_workers,
        rss_budget_mb=args.rss_budget_mb,
        ocr_dpi=args.ocr_dpi,
        include_review_effort=args.with_review_effort,
    )

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(result, indent=2))
    return 0 if result["all_limits_satisfied"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
