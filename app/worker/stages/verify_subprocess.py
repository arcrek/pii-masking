"""Isolated subprocess worker for independent PDF verification (VER-01..04) and text extraction (BE-06).

Architecture invariants:
- Strictly zero `fitz` / `pymupdf` imports (uses `pdfplumber` and `qpdf` via `app.verification`).
- Runs inside `app.worker.sandbox.run_isolated_subprocess` with zero secrets.
- Extracts residual page text strictly to `--extract-text-json` inside the ephemeral
  job staging directory so the parent worker can run `VER-06` against `ml-service`
  and immediately unlink the staging file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pdfplumber

from app.verification._logging import suppress_parser_logs
from app.verification.models import RedactionTarget
from app.verification.runner import run_verification


def _extract_residual_page_texts(pdf_path: Path) -> Dict[str, Any]:
    """Extract per-page residual text via pdfplumber for parent-side VER-06 ML scanning."""
    pages: List[Dict[str, Any]] = []
    try:
        with suppress_parser_logs():
            with pdfplumber.open(str(pdf_path)) as pdf:
                for idx, page in enumerate(pdf.pages, start=1):
                    text = page.extract_text() or ""
                    pages.append({"page_number": idx, "text": text})
    except Exception as exc:
        return {
            "pages": [],
            "text_extraction_error": type(exc).__name__,
        }
    return {
        "pages": pages,
        "text_extraction_error": None,
    }


def run_verify_subprocess(
    *,
    input_pdf: Path,
    targets_json: Path,
    output_json: Path,
    extract_text_json: Path,
    qpdf_binary: str = "qpdf",
) -> Dict[str, Any]:
    """Run independent VER-01..04 checks and extract per-page text for parent-side VER-06."""
    raw_targets = json.loads(targets_json.read_text(encoding="utf-8"))
    targets = [RedactionTarget.model_validate(item) for item in raw_targets]

    summary = run_verification(
        input_pdf,
        targets,
        qpdf_binary=qpdf_binary,
    )
    report_details = summary.to_report_details()
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(report_details, ensure_ascii=False), encoding="utf-8")

    extracted_text_payload = _extract_residual_page_texts(input_pdf)
    extract_text_json.parent.mkdir(parents=True, exist_ok=True)
    extract_text_json.write_text(
        json.dumps(extracted_text_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    return report_details


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Isolated independent verification runner (VER-01..04 + pdfplumber text extraction)."
    )
    parser.add_argument("--input", required=True, help="Path to staged redacted PDF.")
    parser.add_argument("--targets-json", required=True, help="Path to RedactionTarget list JSON.")
    parser.add_argument("--output-json", required=True, help="Path to write verification report JSON.")
    parser.add_argument(
        "--extract-text-json",
        required=True,
        help="Path to write temporary extracted page texts for parent-side VER-06.",
    )
    parser.add_argument("--qpdf-binary", default="qpdf", help="Path or name of qpdf binary.")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    try:
        run_verify_subprocess(
            input_pdf=Path(args.input),
            targets_json=Path(args.targets_json),
            output_json=Path(args.output_json),
            extract_text_json=Path(args.extract_text_json),
            qpdf_binary=args.qpdf_binary,
        )
    except Exception as exc:
        sys.stderr.write(f"VERIFY_SUBPROCESS_ERROR:{type(exc).__name__}\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
