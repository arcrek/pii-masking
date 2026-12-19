"""Isolated subprocess worker for PDF page classification, extraction, and preview rendering (BE-06).

Runs ONLY inside `app.worker.sandbox.run_isolated_subprocess` with zero secrets and
bounded CPU/RSS/timeout limits. Never prints or logs raw PDF text.
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pymupdf

from app.contracts.document_ir import PageClassification, PageQuality, TokenIR
from app.contracts.geometry import clamp_and_pad_rect, unrot_to_visual_rect
from app.ocr.classifier import PageClassificationResult, classify_page

DEFAULT_PREVIEW_DPI = 150
MIN_PREVIEW_DPI = 72
MAX_PREVIEW_DPI = 300


def _try_import_attr(module_name: str, attr_name: str) -> Any:
    """Best-effort lazy import for optional SE3 OCR modules."""
    try:
        mod = importlib.import_module(module_name)
    except ImportError:
        return None
    return getattr(mod, attr_name, None)


def _normalize_text(raw: str) -> str:
    return unicodedata.normalize("NFKC", raw).replace("\u00ad", "-")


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
        "visual_bbox": [float(v) for v in getattr(token, "visual_bbox", [0.0, 0.0, 0.0, 0.0])[:4]],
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


def _extract_native_fallback(
    page: pymupdf.Page,
    cls_res: PageClassificationResult,
) -> Tuple[str, List[Dict[str, Any]], PageQuality, List[str]]:
    """Lightweight PyMuPDF native word extractor aligned with visual CropBox coordinates."""
    raw_words = page.get_text("words", sort=True)
    tokens: List[TokenIR] = []
    parts: List[str] = []
    cursor = 0

    for word in raw_words:
        if len(word) < 5:
            continue
        x0, y0, x1, y1 = float(word[0]), float(word[1]), float(word[2]), float(word[3])
        raw_text = str(word[4]).strip()
        if not raw_text:
            continue
        if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
            continue
        ux0, ux1 = sorted((x0, x1))
        uy0, uy1 = sorted((y0, y1))
        vis = unrot_to_visual_rect(
            (ux0, uy0, ux1, uy1),
            unrot_width=cls_res.unrot_width,
            unrot_height=cls_res.unrot_height,
            rotation_deg=cls_res.rotation_deg,
        )
        clamped = clamp_and_pad_rect(
            vis,
            max_width=cls_res.visual_width,
            max_height=cls_res.visual_height,
            padding=0.0,
        )
        if clamped.x1 <= clamped.x0 or clamped.y1 <= clamped.y0:
            continue

        norm = _normalize_text(raw_text)
        if not norm:
            continue
        if parts:
            parts.append(" ")
            cursor += 1
        start = cursor
        parts.append(norm)
        cursor += len(norm)
        tokens.append(
            TokenIR(
                token_id=len(tokens),
                text=norm,
                char_start=start,
                char_end=cursor,
                visual_bbox=[
                    round(clamped.x0, 3),
                    round(clamped.y0, 3),
                    round(clamped.x1, 3),
                    round(clamped.y1, 3),
                ],
                source="native",
                ocr_confidence=None,
            )
        )

    warnings = list(cls_res.warnings)
    quality = cls_res.quality
    return "".join(parts), [t.to_dict() for t in tokens], quality, warnings


def _extract_page_payload(
    page: pymupdf.Page,
    *,
    page_number: int,
    previews_dir: Path,
    dpi: int,
) -> Dict[str, Any]:
    """Classify, extract text/tokens, and render preview PNG for a single PDF page."""
    cls_res = classify_page(page, page_number=page_number)

    preview_path = previews_dir / f"page_{page_number}.png"
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    pix.save(str(preview_path))

    # 1. Prefer unified SE3 PR 2 pipeline entrypoint when installed.
    process_page_to_ir = _try_import_attr("app.ocr", "process_page_to_ir")
    if callable(process_page_to_ir):
        page_ir = process_page_to_ir(page, page_number=page_number)
        ir_tokens = [_serialize_token(t, idx) for idx, t in enumerate(getattr(page_ir, "tokens", []))]
        ir_text = str(getattr(page_ir, "normalized_text", "") or "")
        if not ir_text and ir_tokens:
            ir_text, ir_tokens = _tokens_to_text_and_dicts(ir_tokens)
        cls_val = getattr(page_ir, "classification", cls_res.classification)
        qual_val = getattr(page_ir, "quality", cls_res.quality)
        return {
            "page_number": page_number,
            "classification": cls_val.value if hasattr(cls_val, "value") else str(cls_val),
            "quality": qual_val.value if hasattr(qual_val, "value") else str(qual_val),
            "unrot_width": float(getattr(page_ir, "unrot_width", cls_res.unrot_width)),
            "unrot_height": float(getattr(page_ir, "unrot_height", cls_res.unrot_height)),
            "visual_width": float(getattr(page_ir, "visual_width", cls_res.visual_width)),
            "visual_height": float(getattr(page_ir, "visual_height", cls_res.visual_height)),
            "rotation_deg": int(getattr(page_ir, "rotation_deg", cls_res.rotation_deg)) % 360,
            "mediabox": list(getattr(page_ir, "mediabox", None) or cls_res.mediabox),
            "cropbox": list(getattr(page_ir, "cropbox", None) or cls_res.cropbox),
            "has_untrusted_ocr_layer": bool(
                getattr(page_ir, "has_untrusted_ocr_layer", cls_res.has_untrusted_ocr_layer)
            ),
            "warnings": list(getattr(page_ir, "warnings", None) or cls_res.warnings),
            "full_text": ir_text,
            "tokens": ir_tokens,
            "preview_file": preview_path.name,
        }

    # 2. Prefer SE3 PR 1 extractors when installed.
    warnings: List[str] = list(cls_res.warnings)
    quality: PageQuality = cls_res.quality
    tokens_dicts: List[Dict[str, Any]] = []
    full_text = ""

    extract_native_page = _try_import_attr("app.ocr.native_extractor", "extract_native_page")
    extract_scanned_page = _try_import_attr("app.ocr.scanned_extractor", "extract_scanned_page")

    collected_tokens: List[Any] = []
    if cls_res.classification in (PageClassification.NATIVE, PageClassification.MIXED):
        if callable(extract_native_page):
            native_res = extract_native_page(page)
            collected_tokens.extend(getattr(native_res, "tokens", []) or [])
            warnings.extend(getattr(native_res, "warnings", []) or [])
            native_qual = getattr(native_res, "quality", PageQuality.OK)
            if native_qual == PageQuality.FAILED:
                quality = PageQuality.FAILED
            elif native_qual == PageQuality.NEEDS_ATTENTION and quality == PageQuality.OK:
                quality = PageQuality.NEEDS_ATTENTION
        else:
            full_text, tokens_dicts, quality, warnings = _extract_native_fallback(page, cls_res)

    if cls_res.classification in (PageClassification.SCANNED_FLATTENED, PageClassification.MIXED):
        if callable(extract_scanned_page):
            try:
                scanned_res = extract_scanned_page(page)
                collected_tokens.extend(getattr(scanned_res, "tokens", []) or [])
                warnings.extend(getattr(scanned_res, "warnings", []) or [])
                scanned_qual = getattr(scanned_res, "quality", PageQuality.OK)
                if scanned_qual == PageQuality.FAILED:
                    quality = PageQuality.FAILED
                elif scanned_qual == PageQuality.NEEDS_ATTENTION and quality == PageQuality.OK:
                    quality = PageQuality.NEEDS_ATTENTION
            except Exception:
                warnings.append("OCR_EXTRACTION_FAILED")
                if quality == PageQuality.OK:
                    quality = PageQuality.NEEDS_ATTENTION
        else:
            warnings.append("OCR_ENGINE_UNAVAILABLE")
            if quality == PageQuality.OK:
                quality = PageQuality.NEEDS_ATTENTION

    if collected_tokens:
        if tokens_dicts:
            combined = tokens_dicts + collected_tokens
            full_text, tokens_dicts = _tokens_to_text_and_dicts(combined)
        else:
            full_text, tokens_dicts = _tokens_to_text_and_dicts(collected_tokens)

    dedup_warnings = list(dict.fromkeys(str(w) for w in warnings if str(w).strip()))
    return {
        "page_number": page_number,
        "classification": cls_res.classification.value,
        "quality": quality.value,
        "unrot_width": cls_res.unrot_width,
        "unrot_height": cls_res.unrot_height,
        "visual_width": cls_res.visual_width,
        "visual_height": cls_res.visual_height,
        "rotation_deg": cls_res.rotation_deg,
        "mediabox": list(cls_res.mediabox),
        "cropbox": list(cls_res.cropbox),
        "has_untrusted_ocr_layer": cls_res.has_untrusted_ocr_layer,
        "warnings": dedup_warnings,
        "full_text": full_text,
        "tokens": tokens_dicts,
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
    parser.add_argument("--output-json", required=True, help="Path to write extracted JSON payload.")
    parser.add_argument("--previews-dir", required=True, help="Directory for rendered preview PNGs.")
    parser.add_argument("--page", type=int, default=None, help="Optional 1-indexed single page to process.")
    parser.add_argument("--dpi", type=int, default=DEFAULT_PREVIEW_DPI, help="Preview rendering DPI.")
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
