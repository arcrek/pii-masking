"""Hermetic tests for QA-06 performance, RSS, and bounded-concurrency benchmark harness."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.benchmark_e2e_performance import (
    BENCHMARK_VERSION,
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


def test_run_benchmark_suite_hermetic_small_pages():
    result = run_benchmark_suite(
        page_counts=(2,),
        doc_types=("native", "scanned", "mixed"),
        concurrency_jobs=2,
        concurrency_pages=2,
        max_workers=2,
    )

    assert result["benchmark_version"] == BENCHMARK_VERSION
    assert result["function_id"] == "QA-06"
    assert result["contains_real_pii"] is False
    assert result["all_limits_satisfied"] is True
    assert len(result["scenarios"]) == 3

    for scenario in result["scenarios"]:
        assert scenario["page_count"] == 2
        assert scenario["total_ms"] > 0
        assert scenario["ms_per_page"] > 0
        assert scenario["peak_rss_mb"] > 0
        assert scenario["within_timeout"] is True
        assert scenario["within_rss_budget"] is True
        stage_names = [s["stage"] for s in scenario["stages"]]
        assert stage_names == [
            "ocr_01_classify",
            "ml_06_inference_hybrid",
            "red_01_07_redaction",
            "ver_01_03_verification",
        ]

    conc = result["bounded_concurrency"]
    assert conc["job_count"] == 2
    assert conc["total_pages"] == 4
    assert conc["max_workers"] == 2
    assert conc["all_within_timeout"] is True
    assert conc["all_within_rss_budget"] is True


def test_benchmark_cli_writes_pii_free_json(tmp_path: Path):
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
