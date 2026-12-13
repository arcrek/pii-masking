"""Destructive format-preserving PDF redaction engine (RED-03, RED-04, RED-06, RED-07)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

import pymupdf

from app.redaction.sanitizer import SanitizationStats, sanitize_hidden_data
from app.redaction.validator import (
    RedactionError,
    RedactionRequest,
    RedactionSettings,
    RedactionValidationError,
    ValidatedRedactionBox,
    ValidatedRedactionPlan,
    validate_redaction_paths,
    validate_redaction_plan,
)
from app.redaction.xobject_decoupler import DecouplingStats, decouple_shared_xobjects

REDACTION_ENGINE_VERSION = "1.0.0"


@dataclass
class RedactionReport:
    """PII-free execution report emitted by the redaction engine."""

    document_id: str
    revision_id: str
    revision_no: int
    engine_version: str
    output_path: str
    output_sha256: str
    output_size_bytes: int
    eof_count: int
    page_count: int
    raw_box_count: int
    applied_box_count: int
    rejected_region_count: int
    per_page_box_counts: Dict[int, int] = field(default_factory=dict)
    decoupling: Dict[str, int] = field(default_factory=dict)
    sanitization: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def _is_large_gridline_or_border(
    drawing_rect: pymupdf.Rect,
    *,
    page_w: float,
    page_h: float,
    unrot_box: pymupdf.Rect,
) -> bool:
    """Heuristically identify outer borders or full-row gridlines so IF_COVERED stays safe."""
    dw = abs(drawing_rect.x1 - drawing_rect.x0)
    dh = abs(drawing_rect.y1 - drawing_rect.y0)
    # Thin long horizontal/vertical separator lines spanning much wider/taller than target box
    if dh <= 3.0 and dw > max(page_w * 0.45, unrot_box.width * 2.5):
        return True
    if dw <= 3.0 and dh > max(page_h * 0.45, unrot_box.height * 2.5):
        return True
    # Large surrounding page frame rect containing the redaction box strictly inside
    if (
        dw >= page_w * 0.6
        and dh >= page_h * 0.6
        and drawing_rect.x0 < unrot_box.x0 - 4.0
        and drawing_rect.x1 > unrot_box.x1 + 4.0
        and drawing_rect.y0 < unrot_box.y0 - 4.0
        and drawing_rect.y1 > unrot_box.y1 + 4.0
    ):
        return True
    return False


def _has_straddling_vector_glyph(page: pymupdf.Page, unrot_box: pymupdf.Rect) -> bool:
    """Return True if non-gridline vector paths intersect the redaction rect boundary."""
    drawings = page.get_drawings()
    if not drawings:
        return False
    page_w = float(page.cropbox.width) if page.cropbox else float(page.rect.width)
    page_h = float(page.cropbox.height) if page.cropbox else float(page.rect.height)

    for drw in drawings:
        drect = drw.get("rect")
        if drect is None or drect.is_empty or drect.is_infinite:
            continue
        if not drect.intersects(unrot_box):
            continue
        if _is_large_gridline_or_border(drect, page_w=page_w, page_h=page_h, unrot_box=unrot_box):
            continue
        # If vector drawing extends beyond the redaction rect boundary, IF_COVERED would leave it!
        tolerance = 0.5
        if (
            drect.x0 < unrot_box.x0 - tolerance
            or drect.y0 < unrot_box.y0 - tolerance
            or drect.x1 > unrot_box.x1 + tolerance
            or drect.y1 > unrot_box.y1 + tolerance
        ):
            return True
    return False


def _collect_overlapping_invisible_chars(
    page: pymupdf.Page,
    unrot_boxes: Sequence[pymupdf.Rect],
    *,
    tolerance_pt: float = 0.5,
) -> List[pymupdf.Rect]:
    """Collect widened bboxes of invisible `3 Tr` glyphs overlapping any target box."""
    if not unrot_boxes:
        return []
    expanded_targets = [
        pymupdf.Rect(
            b.x0 - tolerance_pt,
            b.y0 - tolerance_pt,
            b.x1 + tolerance_pt,
            b.y1 + tolerance_pt,
        )
        for b in unrot_boxes
    ]
    char_rects: List[pymupdf.Rect] = []
    for span in page.get_texttrace():
        if span.get("type") != 3:
            continue
        for char_entry in span.get("chars", ()):
            cb = char_entry[3]
            crect = pymupdf.Rect(cb)
            if any(crect.intersects(target) for target in expanded_targets):
                char_rects.append(
                    pymupdf.Rect(
                        crect.x0 - 0.5,
                        crect.y0 - 0.5,
                        crect.x1 + 0.5,
                        crect.y1 + 0.5,
                    )
                )
    return char_rects


class RedactionEngine:
    """Orchestrates RED-01..07 into a verified non-incremental PDF export artifact."""

    def __init__(self, settings: Optional[RedactionSettings] = None) -> None:
        self.settings = settings or RedactionSettings()

    def redact(
        self,
        *,
        input_pdf: Union[str, Path],
        output_pdf: Union[str, Path],
        request: RedactionRequest,
        expected_document_id: Optional[str] = None,
    ) -> RedactionReport:
        """Apply destructive vector/raster redaction + hidden-data purge atomically."""
        in_path = Path(input_pdf)
        out_path = Path(output_pdf)
        validate_redaction_paths(in_path, out_path)

        try:
            doc = pymupdf.open(str(in_path))
        except Exception as exc:
            raise RedactionValidationError(
                "PDF_OPEN_FAILED",
                f"Could not open input PDF: {in_path.name}",
            ) from exc

        temp_out: Optional[Path] = None
        try:
            if doc.needs_pass:
                raise RedactionValidationError(
                    "ENCRYPTED_PDF_UNSUPPORTED",
                    "Encrypted password-protected PDFs cannot be redacted without decryption.",
                )

            if doc.page_count <= 0:
                raise RedactionValidationError(
                    "EMPTY_PDF_DOCUMENT",
                    "PDF has no pages to redact.",
                )

            page_dims: Dict[int, Tuple[float, float]] = {
                idx + 1: (float(doc[idx].rect.width), float(doc[idx].rect.height))
                for idx in range(doc.page_count)
            }
            plan: ValidatedRedactionPlan = validate_redaction_plan(
                request,
                page_visual_dimensions=page_dims,
                expected_document_id=expected_document_id,
                settings=self.settings,
            )

            # RED-04: isolate shared Image XObjects, /SMask, /Resources, and Form XObjects first
            decouple_stats: DecouplingStats = decouple_shared_xobjects(
                doc,
                max_form_xobject_depth=self.settings.max_form_xobject_depth,
            )

            # RED-03 / RED-04: project visual CropBox rects via derotation_matrix and redact
            pymupdf.TOOLS.set_small_glyph_heights(True)
            per_page_counts: Dict[int, int] = {}

            for page_idx in range(doc.page_count):
                page_no = page_idx + 1
                boxes = plan.boxes_by_page.get(page_no, [])
                if not boxes:
                    continue

                page = doc[page_idx]
                derot = page.derotation_matrix
                covered_rects: List[pymupdf.Rect] = []
                touched_rects: List[pymupdf.Rect] = []
                all_unrot_rects: List[pymupdf.Rect] = []

                for box in boxes:
                    vis_rect = pymupdf.Rect(
                        box.visual_rect.x0,
                        box.visual_rect.y0,
                        box.visual_rect.x1,
                        box.visual_rect.y1,
                    )
                    unrot_rect = vis_rect * derot
                    all_unrot_rects.append(unrot_rect)
                    if box.requires_touched_line_art or _has_straddling_vector_glyph(page, unrot_rect):
                        touched_rects.append(unrot_rect)
                    else:
                        covered_rects.append(unrot_rect)

                invisible_char_rects = _collect_overlapping_invisible_chars(page, all_unrot_rects)

                if covered_rects:
                    for rect in covered_rects:
                        page.add_redact_annot(
                            rect,
                            text=None,
                            fill=self.settings.fill_color,
                            cross_out=False,
                        )
                    page.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                        graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                    )

                if touched_rects:
                    for rect in touched_rects:
                        page.add_redact_annot(
                            rect,
                            text=None,
                            fill=self.settings.fill_color,
                            cross_out=False,
                        )
                    page.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                        graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                    )

                # Strip any straddling 3 Tr invisible OCR characters cleanly without extra black fill
                if invisible_char_rects:
                    for cr in invisible_char_rects:
                        page.add_redact_annot(cr, text=None, fill=None, cross_out=False)
                    page.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_NONE,
                        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                        text=pymupdf.PDF_REDACT_TEXT_REMOVE_INVISIBLE,
                    )

                per_page_counts[page_no] = len(boxes)

            # RED-05: purge all metadata, hidden OCGs, annotations, forms, active keys
            sanitization_stats: SanitizationStats = sanitize_hidden_data(doc)

            # RED-06 / RED-07: write clean non-incremental temp PDF, verify 1 %%EOF, then swap atomically
            out_path.parent.mkdir(parents=True, exist_ok=True)
            temp_out = out_path.with_name(
                f".{out_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            )
            doc.save(
                str(temp_out),
                garbage=4,
                deflate=True,
                clean=True,
                incremental=False,
            )
            page_count = doc.page_count
            doc.close()
            doc = None

            raw_out = temp_out.read_bytes()
            eof_count = raw_out.count(b"%%EOF")
            if eof_count != 1:
                raise RedactionError(
                    "INCREMENTAL_SAVE_LEAK",
                    f"Clean non-incremental PDF save expected 1 %%EOF marker, found {eof_count}.",
                    details={"eof_count": eof_count},
                )
            sha256_hex = hashlib.sha256(raw_out).hexdigest()
            size_bytes = len(raw_out)

            os.replace(temp_out, out_path)
            temp_out = None

            return RedactionReport(
                document_id=plan.document_id,
                revision_id=plan.revision_id,
                revision_no=plan.revision_no,
                engine_version=REDACTION_ENGINE_VERSION,
                output_path=str(out_path),
                output_sha256=sha256_hex,
                output_size_bytes=size_bytes,
                eof_count=eof_count,
                page_count=page_count,
                raw_box_count=plan.raw_box_count,
                applied_box_count=plan.merged_box_count,
                rejected_region_count=plan.rejected_region_count,
                per_page_box_counts=per_page_counts,
                decoupling=asdict(decouple_stats),
                sanitization=asdict(sanitization_stats),
            )
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass
            if temp_out is not None and temp_out.exists():
                temp_out.unlink(missing_ok=True)


def redact_pdf(
    *,
    input_pdf: Union[str, Path],
    output_pdf: Union[str, Path],
    request: RedactionRequest,
    expected_document_id: Optional[str] = None,
    settings: Optional[RedactionSettings] = None,
) -> RedactionReport:
    """Convenience functional entrypoint wrapping `RedactionEngine.redact`."""
    return RedactionEngine(settings=settings).redact(
        input_pdf=input_pdf,
        output_pdf=output_pdf,
        request=request,
        expected_document_id=expected_document_id,
    )


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Execute destructive format-preserving PDF redaction (RED-01..07)."
    )
    parser.add_argument("--input", required=True, help="Path to immutable source PDF.")
    parser.add_argument("--output", required=True, help="Path for clean redacted PDF output.")
    parser.add_argument("--plan", required=True, help="Path to RedactionRequest JSON file.")
    parser.add_argument("--report", required=False, help="Optional output path for RedactionReport JSON.")
    parser.add_argument("--expected-document-id", required=False, default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_cli_parser()
    args = parser.parse_args(argv)
    try:
        plan_payload = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        request = RedactionRequest.model_validate(plan_payload)
        report = redact_pdf(
            input_pdf=args.input,
            output_pdf=args.output,
            request=request,
            expected_document_id=args.expected_document_id,
        )
        serialized = json.dumps(report.to_dict(), indent=2)
        if args.report:
            report_path = Path(args.report)
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(serialized, encoding="utf-8")
        print(serialized)
        return 0
    except RedactionError as exc:
        err_payload = {
            "status": "FAILED",
            "error_code": exc.error_code,
            "message": exc.message,
            "details": exc.details,
        }
        print(json.dumps(err_payload), file=sys.stderr)
        return 2
    except Exception as exc:
        err_payload = {
            "status": "FAILED",
            "error_code": "REDACTION_INTERNAL_ERROR",
            "message": type(exc).__name__,
        }
        print(json.dumps(err_payload), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "REDACTION_ENGINE_VERSION",
    "RedactionEngine",
    "RedactionReport",
    "redact_pdf",
]
