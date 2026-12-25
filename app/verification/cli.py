"""OPS-03 sandbox CLI entrypoint for independent verification (VER-01..VER-04 + VER-06 Step 1).

Architecture invariants:
- Independent parser stack; runs inside app.worker.sandbox.run_isolated_subprocess with zero secrets.
- Executes VER-01 (text), VER-02 (raster/SMask/OCR), VER-03 (structure), and optionally VER-04
  (page integrity) when --expected-pages is provided (required when --require-sandbox-suite is set).
- Optionally extracts residual per-page text via pdfplumber into --extracted-text-out so the
  parent worker (holding ML_SERVICE_TOKEN) can execute VER-06 Step 2 and unlink the temp file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pydantic import ValidationError

from app.verification.integrity_check import CHECK_CODE_VER04
from app.verification.models import (
    CheckResult,
    ExpectedPageSpec,
    RedactionTarget,
    VerificationFinding,
    VerificationSummary,
    combine_statuses,
)
from app.verification.pii_rescan import extract_residual_page_texts
from app.verification.runner import run_verification


def _paths_alias(first: Path, second: Path) -> bool:
    """Return True if two paths resolve to the same target or share the same existing inode."""
    if first.resolve() == second.resolve():
        return True
    try:
        if first.exists() and second.exists() and os.path.samefile(first, second):
            return True
    except OSError:
        return False
    return False


def _validate_distinct_paths(
    *,
    input_pdf: Path,
    targets_json: Path,
    output_json: Path,
    expected_pages_json: Optional[Path],
    extracted_text_out: Optional[Path],
) -> None:
    """Prevent output paths from aliasing each other or overwriting input files (incl. hard links)."""
    inputs: List[Path] = [input_pdf, targets_json]
    if expected_pages_json is not None:
        inputs.append(expected_pages_json)

    for inp in inputs:
        if _paths_alias(output_json, inp):
            raise ValueError("Output report path must not alias an input path.")

    if extracted_text_out is not None:
        if _paths_alias(extracted_text_out, output_json):
            raise ValueError("Extracted text output path must be distinct from --output.")
        for inp in inputs:
            if _paths_alias(extracted_text_out, inp):
                raise ValueError("Extracted text output path must not alias an input path.")


def _load_targets(targets_path: Path) -> List[RedactionTarget]:
    raw = json.loads(targets_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Targets JSON must be a list of RedactionTarget objects.")
    return [RedactionTarget.model_validate(item) for item in raw]


def _load_expected_pages(expected_pages_path: Path) -> List[ExpectedPageSpec]:
    raw = json.loads(expected_pages_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Expected pages JSON must be a list of ExpectedPageSpec objects.")
    return [ExpectedPageSpec.model_validate(item) for item in raw]


def run_cli_verification(
    *,
    input_pdf: Path,
    targets_json: Path,
    output_json: Path,
    expected_pages_json: Optional[Path] = None,
    extracted_text_out: Optional[Path] = None,
    require_sandbox_suite: bool = False,
    qpdf_binary: str = "qpdf",
    pdftoppm_binary: str = "pdftoppm",
    tesseract_binary: str = "tesseract",
    tesseract_lang: str = "vie+eng",
    render_dpi: int = 150,
    run_rendered_ocr: bool = True,
) -> Dict[str, Any]:
    """Run sandboxed VER-01..VER-04 checks and optional VER-06 Step 1 text extraction."""
    _validate_distinct_paths(
        input_pdf=input_pdf,
        targets_json=targets_json,
        output_json=output_json,
        expected_pages_json=expected_pages_json,
        extracted_text_out=extracted_text_out,
    )

    targets = _load_targets(targets_json)
    expected_pages = (
        _load_expected_pages(expected_pages_json) if expected_pages_json is not None else None
    )

    summary = run_verification(
        input_pdf,
        targets,
        expected_page_boxes=expected_pages,
        ml_client=None,
        require_full_suite=False,
        run_image_check=True,
        run_rendered_ocr=run_rendered_ocr,
        qpdf_binary=qpdf_binary,
        pdftoppm_binary=pdftoppm_binary,
        tesseract_binary=tesseract_binary,
        tesseract_lang=tesseract_lang,
        render_dpi=render_dpi,
    )

    if require_sandbox_suite and CHECK_CODE_VER04 not in summary.checks:
        checks = dict(summary.checks)
        checks[CHECK_CODE_VER04] = CheckResult(
            check_code=CHECK_CODE_VER04,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER04,
                    category="MISSING_EXPECTED_PAGES",
                    object_path="Document",
                    detail=(
                        "--require-sandbox-suite requires --expected-pages for VER-04; "
                        "failing closed."
                    ),
                )
            ],
            metadata={"require_sandbox_suite": True},
        )
        summary = VerificationSummary(
            overall_status=combine_statuses(c.status for c in checks.values()),
            checks=checks,
            verifier_version=summary.verifier_version,
        )

    report_details = summary.to_report_details()
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(report_details, ensure_ascii=False), encoding="utf-8")

    if extracted_text_out is not None:
        pages, extraction_error = extract_residual_page_texts(input_pdf)
        payload = {
            "pages": [page.model_dump(mode="json") for page in pages],
            "text_extraction_error": extraction_error,
        }
        extracted_text_out.parent.mkdir(parents=True, exist_ok=True)
        extracted_text_out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    return report_details


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Sandboxed independent PDF verification CLI (VER-01..VER-04 + VER-06 text extraction)."
        )
    )
    parser.add_argument("--input", required=True, help="Path to redacted PDF to verify.")
    parser.add_argument(
        "--targets",
        "--targets-json",
        dest="targets",
        required=True,
        help="Path to RedactionTarget list JSON.",
    )
    parser.add_argument(
        "--output",
        "--output-json",
        dest="output",
        required=True,
        help="Path to write PII-free VerificationSummary JSON.",
    )
    parser.add_argument(
        "--expected-pages",
        "--expected-pages-json",
        dest="expected_pages",
        default=None,
        help="Optional path to ExpectedPageSpec list JSON for VER-04.",
    )
    parser.add_argument(
        "--extracted-text-out",
        "--extract-text-json",
        dest="extracted_text_out",
        default=None,
        help="Optional path to write temporary per-page extracted text JSON for parent-side VER-06.",
    )
    parser.add_argument(
        "--require-sandbox-suite",
        action="store_true",
        help="Fail closed if VER-04 expected pages are omitted.",
    )
    parser.add_argument("--qpdf-binary", default="qpdf", help="Path or name of qpdf binary.")
    parser.add_argument(
        "--pdftoppm-binary", default="pdftoppm", help="Path or name of pdftoppm binary."
    )
    parser.add_argument(
        "--tesseract-binary", default="tesseract", help="Path or name of tesseract binary."
    )
    parser.add_argument(
        "--tesseract-lang",
        default="vie+eng",
        help="Tesseract language specification (default: vie+eng).",
    )
    parser.add_argument(
        "--render-dpi",
        type=int,
        default=150,
        help="DPI used by pdftoppm for VER-02 rendered crop verification.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        run_cli_verification(
            input_pdf=Path(args.input),
            targets_json=Path(args.targets),
            output_json=Path(args.output),
            expected_pages_json=Path(args.expected_pages) if args.expected_pages else None,
            extracted_text_out=Path(args.extracted_text_out) if args.extracted_text_out else None,
            require_sandbox_suite=bool(args.require_sandbox_suite),
            qpdf_binary=args.qpdf_binary,
            pdftoppm_binary=args.pdftoppm_binary,
            tesseract_binary=args.tesseract_binary,
            tesseract_lang=args.tesseract_lang,
            render_dpi=args.render_dpi,
        )
    except ValidationError:
        print(
            json.dumps({"error": "ValidationError", "detail": "Invalid verification CLI JSON input."}),
            file=sys.stderr,
        )
        return 2
    except (ValueError, json.JSONDecodeError, OSError) as exc:
        print(
            json.dumps({"error": type(exc).__name__, "detail": "Verification CLI input or path error."}),
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
