"""Isolated subprocess wrapper for sandboxed PDF verification (VER-01..04) and VER-06 Step 1 (BE-06).

Architecture invariants:
- Strictly zero `fitz` / `pymupdf` imports; delegates verification and residual text extraction
  directly to `app.verification.cli.run_cli_verification` and `extract_expected_page_specs`.
- Runs inside `app.worker.sandbox.run_isolated_subprocess` with zero secrets so native PDF
  inspection (`pikepdf`, `pdfplumber`, `qpdf`, `pdftoppm`, `tesseract`) never executes in the
  parent worker process.
- Enforces path-aliasing checks and emits strictly PII-free error codes on stderr.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from pydantic import ValidationError

from app.verification.cli import _paths_alias, run_cli_verification
from app.verification.integrity_check import CHECK_CODE_VER04, extract_expected_page_specs
from app.verification.models import (
    CheckResult,
    VerificationFinding,
    VerificationStatus,
    combine_statuses,
)


def _validate_wrapper_paths(
    *,
    input_pdf: Path,
    targets_json: Path,
    output_json: Path,
    original_pdf: Optional[Path],
    expected_pages_json: Optional[Path],
    extract_text_json: Optional[Path],
) -> None:
    """Prevent generated expected-page or output files from aliasing any input path."""
    if original_pdf is not None:
        for out_path in (output_json, expected_pages_json, extract_text_json):
            if out_path is not None and _paths_alias(original_pdf, out_path):
                raise ValueError("Output or staging path must not alias --original-pdf.")

    if expected_pages_json is not None and original_pdf is not None:
        for other in (input_pdf, targets_json, output_json, extract_text_json):
            if other is not None and _paths_alias(expected_pages_json, other):
                raise ValueError("Expected pages output path must be distinct from all other paths.")


def _normalize_verif_status(raw: Any) -> VerificationStatus:
    upper = str(raw or "").strip().upper()
    if upper == "PASS":
        return "PASS"
    if upper == "FAIL":
        return "FAIL"
    return "INCONCLUSIVE"


def run_verify_subprocess(
    *,
    input_pdf: Path,
    targets_json: Path,
    output_json: Path,
    extract_text_json: Optional[Path] = None,
    original_pdf: Optional[Path] = None,
    expected_pages_json: Optional[Path] = None,
    require_sandbox_suite: bool = True,
    qpdf_binary: str = "qpdf",
    pdftoppm_binary: str = "pdftoppm",
    tesseract_binary: str = "tesseract",
    tesseract_lang: str = "vie+eng",
    render_dpi: int = 150,
    run_rendered_ocr: bool = True,
) -> Dict[str, Any]:
    """Extract expected page specs (if --original-pdf given) and delegate to run_cli_verification."""
    _validate_wrapper_paths(
        input_pdf=input_pdf,
        targets_json=targets_json,
        output_json=output_json,
        original_pdf=original_pdf,
        expected_pages_json=expected_pages_json,
        extract_text_json=extract_text_json,
    )

    temp_dir: Optional[tempfile.TemporaryDirectory[str]] = None
    resolved_expected_pages = expected_pages_json
    orig_extract_error: Optional[str] = None

    try:
        if original_pdf is not None:
            if resolved_expected_pages is None:
                temp_dir = tempfile.TemporaryDirectory(prefix="ver04_pages_")
                resolved_expected_pages = Path(temp_dir.name) / "expected_pages.json"
            try:
                specs = extract_expected_page_specs(original_pdf)
                resolved_expected_pages.parent.mkdir(parents=True, exist_ok=True)
                resolved_expected_pages.write_text(
                    json.dumps(
                        [spec.model_dump(mode="json") for spec in specs],
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except Exception as exc:
                orig_extract_error = type(exc).__name__
                resolved_expected_pages = None

        report_details = run_cli_verification(
            input_pdf=input_pdf,
            targets_json=targets_json,
            output_json=output_json,
            expected_pages_json=resolved_expected_pages,
            extracted_text_out=extract_text_json,
            require_sandbox_suite=require_sandbox_suite,
            qpdf_binary=qpdf_binary,
            pdftoppm_binary=pdftoppm_binary,
            tesseract_binary=tesseract_binary,
            tesseract_lang=tesseract_lang,
            render_dpi=render_dpi,
            run_rendered_ocr=run_rendered_ocr,
        )

        if orig_extract_error is not None:
            checks = dict(report_details.get("checks") or {})
            checks[CHECK_CODE_VER04] = CheckResult(
                check_code=CHECK_CODE_VER04,
                status="INCONCLUSIVE",
                leak_count=0,
                findings=[
                    VerificationFinding(
                        check_code=CHECK_CODE_VER04,
                        category="ORIGINAL_PDF_GEOMETRY_ERROR",
                        object_path="Document",
                        detail=(
                            "Failed to extract expected page geometry from original PDF "
                            f"({orig_extract_error}); failing closed."
                        ),
                    )
                ],
                metadata={
                    "error_type": orig_extract_error,
                    "require_sandbox_suite": bool(require_sandbox_suite),
                },
            ).to_dict()
            report_details["checks"] = checks
            report_details["overall_status"] = combine_statuses(
                _normalize_verif_status(item.get("status"))
                for item in checks.values()
                if isinstance(item, dict)
            )
            report_details["total_leak_count"] = sum(
                int(item.get("leak_count") or 0)
                for item in checks.values()
                if isinstance(item, dict)
            )
            output_json.write_text(
                json.dumps(report_details, ensure_ascii=False),
                encoding="utf-8",
            )

        return report_details
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Isolated independent verification wrapper around app.verification.cli "
            "(VER-01..VER-04 + VER-06 Step 1 text extraction)."
        )
    )
    parser.add_argument("--input", required=True, help="Path to staged redacted PDF.")
    parser.add_argument(
        "--targets",
        "--targets-json",
        dest="targets_json",
        required=True,
        help="Path to RedactionTarget list JSON.",
    )
    parser.add_argument(
        "--output",
        "--output-json",
        dest="output_json",
        required=True,
        help="Path to write verification report JSON.",
    )
    parser.add_argument(
        "--original-pdf",
        default=None,
        help="Optional path to verified original PDF to extract ExpectedPageSpec list for VER-04.",
    )
    parser.add_argument(
        "--expected-pages",
        "--expected-pages-json",
        dest="expected_pages_json",
        default=None,
        help="Optional path to ExpectedPageSpec list JSON for VER-04.",
    )
    parser.add_argument(
        "--extracted-text-out",
        "--extract-text-json",
        dest="extract_text_json",
        default=None,
        help="Optional path to write temporary extracted page texts for parent-side VER-06.",
    )
    parser.add_argument(
        "--require-sandbox-suite",
        action="store_true",
        help="Fail closed if VER-04 expected pages are missing or unreadable.",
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
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    try:
        run_verify_subprocess(
            input_pdf=Path(args.input),
            targets_json=Path(args.targets_json),
            output_json=Path(args.output_json),
            extract_text_json=(
                Path(args.extract_text_json) if args.extract_text_json else None
            ),
            original_pdf=Path(args.original_pdf) if args.original_pdf else None,
            expected_pages_json=(
                Path(args.expected_pages_json) if args.expected_pages_json else None
            ),
            require_sandbox_suite=bool(args.require_sandbox_suite),
            qpdf_binary=args.qpdf_binary,
            pdftoppm_binary=args.pdftoppm_binary,
            tesseract_binary=args.tesseract_binary,
            tesseract_lang=args.tesseract_lang,
            render_dpi=args.render_dpi,
        )
    except ValidationError:
        print(
            json.dumps(
                {"error": "ValidationError", "detail": "Invalid verification CLI JSON input."}
            ),
            file=sys.stderr,
        )
        return 2
    except Exception as exc:
        print(
            json.dumps(
                {
                    "error": type(exc).__name__,
                    "detail": "Verification subprocess input or execution error.",
                }
            ),
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
