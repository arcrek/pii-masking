"""Hermetic tests for QA-06 performance, process-tree RSS, concurrency, and review-effort benchmark."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import psutil
import pytest

from scripts.benchmark_e2e_performance import (
    BENCHMARK_VERSION,
    _RssSampler,
    generate_synthetic_pdf,
    run_benchmark_suite,
)
from scripts.benchmark_e2e_performance import main as benchmark_cli_main


def test_generate_synthetic_pdfs_across_doc_types(tmp_path: Path):
    for dtype in ("native", "scanned", "mixed"):
        out = generate_synthetic_pdf(
            tmp_path / f"sample_{dtype}.pdf",
            doc_type=dtype,
            page_count=2,
        )
        assert out.exists()
        assert out.stat().st_size > 0


def test_rss_sampler_sums_parent_and_child_processes_and_handles_exited_child():
    sampler = _RssSampler()
    parent_mem = SimpleNamespace(rss=100 * 1024 * 1024)
    child_ok = mock.Mock()
    child_ok.memory_info.return_value = SimpleNamespace(rss=50 * 1024 * 1024)
    child_gone = mock.Mock()
    child_gone.memory_info.side_effect = psutil.NoSuchProcess(pid=99999)

    with (
        mock.patch.object(sampler._proc, "memory_info", return_value=parent_mem),
        mock.patch.object(sampler._proc, "children", return_value=[child_ok, child_gone]),
    ):
        total_bytes = sampler._process_tree_rss_bytes()

    assert total_bytes == 150 * 1024 * 1024


def test_run_benchmark_suite_hermetic_full_five_stages():
    result = run_benchmark_suite(
        page_counts=(2,),
        doc_types=("native", "scanned", "mixed"),
        concurrency_jobs=2,
        concurrency_pages=2,
        max_workers=2,
        ocr_dpi=150.0,
        include_review_effort=True,
    )

    assert result["benchmark_version"] == BENCHMARK_VERSION
    assert result["function_id"] == "QA-06"
    assert result["contains_real_pii"] is False
    assert result["all_limits_satisfied"] is True
    assert len(result["scenarios"]) == 3

    has_qpdf = shutil.which("qpdf") is not None
    has_tesseract = shutil.which("tesseract") is not None

    for scenario in result["scenarios"]:
        assert scenario["page_count"] == 2
        assert scenario["total_ms"] > 0
        assert scenario["ms_per_page"] > 0
        assert scenario["peak_rss_mb"] > 0
        assert scenario["within_timeout"] is True
        assert scenario["within_rss_budget"] is True
        assert scenario["verification_total_leaks"] == 0
        assert scenario["verification_checks"]["VER-01"] == "PASS"
        assert scenario["verification_checks"]["VER-04"] == "PASS"
        assert scenario["verification_checks"]["VER-06"] == "PASS"
        if has_qpdf:
            assert scenario["verification_checks"]["VER-03"] == "PASS"

        stage_names = [s["stage"] for s in scenario["stages"]]
        assert stage_names == [
            "ocr_01_classify",
            "ocr_03_04_scanned_ocr",
            "ml_06_inference_hybrid",
            "red_01_07_redaction",
            "ver_01_06_verification",
        ]
        ocr_stage = scenario["stages"][1]
        if scenario["doc_type"] in {"scanned", "mixed"}:
            assert ocr_stage["total_ms"] > 0
            expected_status = "measured_tesseract" if has_tesseract else "render_only_tesseract_unavailable"
            assert ocr_stage["status"] == expected_status

    conc = result["bounded_concurrency"]
    assert conc["job_count"] == 2
    assert conc["total_pages"] == 4
    assert conc["max_workers"] == 2
    assert conc["all_within_timeout"] is True
    assert conc["all_within_rss_budget"] is True
    assert conc["total_leaks_across_jobs"] == 0

    review = result["review_effort_baseline"]
    assert review["status"] == "measured_on_data04_native_and_mixed"
    assert review["documents_evaluated"] == 24
    assert review["total_ground_truth_entities"] == 194
    assert review["manual_baseline_total_seconds"] > 0


def test_benchmark_cli_writes_pii_free_json_and_rejects_invalid_args(tmp_path: Path):
    out_json = tmp_path / "qa06_metrics.json"
    exit_code = benchmark_cli_main(
        [
            "--pages",
            "2",
            "--doc-types",
            "native",
            "--concurrency-jobs",
            "2",
            "--concurrency-pages",
            "2",
            "--max-workers",
            "2",
            "--rss-budget-mb",
            "1024",
            "--json-out",
            str(out_json),
        ]
    )
    assert exit_code == 0
    assert out_json.exists()

    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["function_id"] == "QA-06"
    assert payload["contains_real_pii"] is False
    assert len(payload["scenarios"]) == 1

    # Invalid zero / negative CLI arguments fail cleanly via argparse
    for bad_args in (
        ["--pages", "0"],
        ["--concurrency-jobs", "-1"],
        ["--max-workers", "0"],
        ["--rss-budget-mb", "0"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            benchmark_cli_main(bad_args)
        assert exc_info.value.code == 2
