"""Isolated subprocess worker for PDF page classification, extraction, and preview rendering (BE-06).

Runs ONLY inside `app.worker.sandbox.run_isolated_subprocess` with zero secrets and
bounded CPU/RSS/timeout limits. Never prints or logs raw PDF text.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pymupdf

from app.ocr.pipeline import process_page_to_ir

DEFAULT_PREVIEW_DPI = 150
MIN_PREVIEW_DPI = 72
MAX_PREVIEW_DPI = 300


def _serialize_token(token: Any, fallback_id: int) -> Dict[str, Any]:
    """Serialize TokenIR or dict token into canonical JSON form."""
    if isinstance(token, dict):
        bbox = token.get("visual_bbox") or token.get("visual_rect") or [0.0, 0.0, 0.0, 0.0]
        raw_start = token.get("char_start")
        if raw_start is None:
            raw_start = token.get("start", 0)
        raw_end = token.get("char_end")
        if raw_end is None:
            raw_end = token.get("end", 0)
        return {
            "token_id": int(token.get("token_id", fallback_id)),
            "text": str(token.get("text", "")),
            "char_start": int(raw_start),
            "char_end": int(raw_end),
            "visual_bbox": [float(v) for v in bbox[:4]],
            "source": str(token.get("source", "native")),
            "ocr_confidence": (
                float(token["ocr_confidence"])
                if token.get("ocr_confidence") is not None
                else None
            ),
        }
    return {
        "token_id": int(getattr(token, "token_id", fallback_id)),
        "text": str(getattr(token, "text", "")),
        "char_start": int(getattr(token, "char_start", 0)),
        "char_end": int(getattr(token, "char_end", 0)),
        "visual_bbox": [
            float(v) for v in getattr(token, "visual_bbox", [0.0, 0.0, 0.0, 0.0])[:4]
        ],
        "source": str(getattr(token, "source", "native")),
        "ocr_confidence": (
            float(token.ocr_confidence)
            if getattr(token, "ocr_confidence", None) is not None
            else None
        ),
    }


def _tokens_to_text_and_dicts(tokens: List[Any]) -> Tuple[str, List[Dict[str, Any]]]:
    """Rebuild deterministic normalized page text and offset-aligned token dicts."""
    serialized: List[Dict[str, Any]] = []
    parts: List[str] = []
    cursor = 0
    for idx, tok in enumerate(tokens):
        item = _serialize_token(tok, idx)
        text = item["text"]
        if not text:
            continue
        if parts:
            parts.append(" ")
            cursor += 1
        start = cursor
        parts.append(text)
        cursor += len(text)
        item["token_id"] = len(serialized)
        item["char_start"] = start
        item["char_end"] = cursor
        serialized.append(item)
    return "".join(parts), serialized


def _extract_page_payload(
    page: pymupdf.Page,
    *,
    page_number: int,
    previews_dir: Path,
    dpi: int,
) -> Dict[str, Any]:
    """Classify, extract text/tokens via OCR-09 `process_page_to_ir`, and render preview PNG."""
    preview_path = previews_dir / f"page_{page_number}.png"
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    pix.save(str(preview_path))

    page_ir = process_page_to_ir(page, page_number=page_number)
    ir_tokens = [
        _serialize_token(t, idx)
        for idx, t in enumerate(page_ir.tokens)
    ]
    ir_text = str(page_ir.normalized_text or "")
    if not ir_text and ir_tokens:
        ir_text, ir_tokens = _tokens_to_text_and_dicts(ir_tokens)

    return {
        "page_number": page_number,
        "classification": page_ir.classification.value,
        "quality": page_ir.quality.value,
        "unrot_width": float(page_ir.unrot_width),
        "unrot_height": float(page_ir.unrot_height),
        "visual_width": float(page_ir.visual_width),
        "visual_height": float(page_ir.visual_height),
        "rotation_deg": int(page_ir.rotation_deg) % 360,
        "mediabox": list(page_ir.mediabox),
        "cropbox": list(page_ir.cropbox),
        "has_untrusted_ocr_layer": bool(page_ir.has_untrusted_ocr_layer),
        "warnings": list(page_ir.warnings),
        "full_text": ir_text,
        "tokens": ir_tokens,
        "preview_file": preview_path.name,
    }


def run_analyze_extraction(
    *,
    input_pdf: Path,
    output_json: Path,
    previews_dir: Path,
    target_page: Optional[int] = None,
    dpi: int = DEFAULT_PREVIEW_DPI,
) -> Dict[str, Any]:
    """Run isolated PDF classification, text/token extraction, and preview rendering."""
    bounded_dpi = max(MIN_PREVIEW_DPI, min(MAX_PREVIEW_DPI, int(dpi)))
    previews_dir.mkdir(parents=True, exist_ok=True)

    with pymupdf.open(str(input_pdf)) as doc:
        total_pages = len(doc)
        if total_pages <= 0:
            raise ValueError("PDF document has zero pages.")

        if target_page is not None:
            if target_page < 1 or target_page > total_pages:
                raise ValueError(
                    f"Target page {target_page} is out of bounds for {total_pages}-page document."
                )
            page_numbers = [target_page]
        else:
            page_numbers = list(range(1, total_pages + 1))

        pages_payload = [
            _extract_page_payload(
                doc[pno - 1],
                page_number=pno,
                previews_dir=previews_dir,
                dpi=bounded_dpi,
            )
            for pno in page_numbers
        ]

    payload: Dict[str, Any] = {
        "page_count": total_pages,
        "target_page": target_page,
        "pages": pages_payload,
    }
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Isolated PDF page classification, extraction, and preview renderer."
    )
    parser.add_argument("--input", required=True, help="Path to verified staged PDF.")
    parser.add_argument(
        "--output-json", required=True, help="Path to write extracted JSON payload."
    )
    parser.add_argument(
        "--previews-dir", required=True, help="Directory for rendered preview PNGs."
    )
    parser.add_argument(
        "--page",
        type=int,
        default=None,
        help="Optional 1-indexed single page to process.",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=DEFAULT_PREVIEW_DPI,
        help="Preview rendering DPI.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    try:
        run_analyze_extraction(
            input_pdf=Path(args.input),
            output_json=Path(args.output_json),
            previews_dir=Path(args.previews_dir),
            target_page=args.page,
            dpi=args.dpi,
        )
    except Exception as exc:
        # Emit PII-free structured error code only; never leak PDF contents to stderr.
        sys.stderr.write(f"ANALYZE_SUBPROCESS_ERROR:{type(exc).__name__}\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
