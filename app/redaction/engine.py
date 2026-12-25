"""Destructive format-preserving PDF redaction engine (RED-03, RED-04, RED-06, RED-07)."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import pymupdf
from pydantic import ValidationError

from app.redaction.sanitizer import (
    SanitizationStats,
    sanitize_hidden_data,
    sanitize_pre_redaction,
)
from app.redaction.validator import (
    RedactionError,
    RedactionRequest,
    RedactionSettings,
    RedactionValidationError,
    UnsupportedPdfStructureError,
    ValidatedRedactionPlan,
    validate_redaction_paths,
    validate_redaction_plan,
)
from app.redaction.xobject_decoupler import (
    DecouplingStats,
    decouple_shared_content_streams,
    decouple_shared_xobjects,
    materialize_inherited_page_resources,
    validate_form_xobject_depth,
)

REDACTION_ENGINE_VERSION = "1.0.0"
_HASH_CHUNK_BYTES = 65536
_LINE_ART_BORDER_OPS = frozenset({"l", "re"})
_XREF_REF_RE = re.compile(r"^\s*(\d+)\s+\d+\s+R\s*$")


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


def _merge_stats(base: SanitizationStats, extra: SanitizationStats) -> SanitizationStats:
    return SanitizationStats(
        removed_annotations=base.removed_annotations + extra.removed_annotations,
        stripped_hidden_ocg_blocks=base.stripped_hidden_ocg_blocks + extra.stripped_hidden_ocg_blocks,
        removed_hidden_xobjects=base.removed_hidden_xobjects + extra.removed_hidden_xobjects,
        stripped_marked_content_ops=base.stripped_marked_content_ops + extra.stripped_marked_content_ops,
        sanitized_indirect_objects=base.sanitized_indirect_objects + extra.sanitized_indirect_objects,
        sanitized_streams=base.sanitized_streams + extra.sanitized_streams,
    )


def _resolve_page_user_unit(doc: pymupdf.Document, page: pymupdf.Page) -> float:
    """Read and validate ISO 32000-1 `/UserUnit` for a page, failing closed on invalid values."""
    vt, vv = doc.xref_get_key(page.xref, "UserUnit")
    if vt == "null":
        return 1.0
    if vt == "xref":
        m = _XREF_REF_RE.match(vv)
        if not m:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Malformed indirect /UserUnit reference on page {page.number + 1}.",
            )
        vv = doc.xref_object(int(m.group(1)), compressed=False).strip()
        try:
            user_unit = float(vv)
        except ValueError as exc:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Invalid indirect /UserUnit value on page {page.number + 1}.",
            ) from exc
    elif vt in ("int", "real"):
        try:
            user_unit = float(vv)
        except ValueError as exc:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Invalid /UserUnit value on page {page.number + 1}.",
            ) from exc
    else:
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Unsupported /UserUnit type {vt!r} on page {page.number + 1}.",
        )

    if not math.isfinite(user_unit) or user_unit <= 0.0:
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"PDF /UserUnit must be positive finite (got {user_unit!r}).",
        )
    return user_unit


def _is_large_gridline_or_border(
    drw: Dict[str, Any],
    drawing_rect: pymupdf.Rect,
    *,
    page_w: float,
    page_h: float,
    unrot_box: pymupdf.Rect,
) -> bool:
    """Allow IF_COVERED exemption strictly for simple unfilled stroke borders or gridlines."""
    # Never exempt filled shapes or stroke-less paths (outlined glyph fills must use IF_TOUCHED)
    if drw.get("fill") is not None or drw.get("color") is None:
        return False
    items = drw.get("items") or ()
    if not items or len(items) > 4:
        return False
    if not all(isinstance(it, (tuple, list)) and it and it[0] in _LINE_ART_BORDER_OPS for it in items):
        return False

    sw = float(drw.get("width") or 0.0)
    if sw > 4.0:
        return False

    dw = abs(drawing_rect.x1 - drawing_rect.x0)
    dh = abs(drawing_rect.y1 - drawing_rect.y0)
    if dh <= 4.0 and dw > max(page_w * 0.45, unrot_box.width * 2.5):
        return True
    if dw <= 4.0 and dh > max(page_h * 0.45, unrot_box.height * 2.5):
        return True
    margin = (0.5 * sw) + 4.0
    if (
        dw >= page_w * 0.6
        and dh >= page_h * 0.6
        and drawing_rect.x0 < unrot_box.x0 - margin
        and drawing_rect.x1 > unrot_box.x1 + margin
        and drawing_rect.y0 < unrot_box.y0 - margin
        and drawing_rect.y1 > unrot_box.y1 + margin
    ):
        return True
    return False


def _has_straddling_vector_glyph(
    drawings: Sequence[Dict[str, Any]],
    *,
    page_w: float,
    page_h: float,
    unrot_box: pymupdf.Rect,
) -> bool:
    """Return True if any non-border vector path intersects and extends outside `unrot_box`."""
    for drw in drawings:
        base_rect = drw.get("rect")
        if base_rect is None or base_rect.is_empty or base_rect.is_infinite:
            continue
        half_sw = 0.5 * max(0.0, float(drw.get("width") or 0.0))
        drect = pymupdf.Rect(
            base_rect.x0 - half_sw,
            base_rect.y0 - half_sw,
            base_rect.x1 + half_sw,
            base_rect.y1 + half_sw,
        )
        if not drect.intersects(unrot_box):
            continue
        if _is_large_gridline_or_border(
            drw, drect, page_w=page_w, page_h=page_h, unrot_box=unrot_box
        ):
            continue
        # Zero tolerance window: any extension past unrot_box triggers REMOVE_IF_TOUCHED
        if (
            drect.x0 < unrot_box.x0
            or drect.y0 < unrot_box.y0
            or drect.x1 > unrot_box.x1
            or drect.y1 > unrot_box.y1
        ):
            return True
    return False


def _collect_overlapping_invisible_chars(
    page: pymupdf.Page,
    unrot_boxes: Sequence[pymupdf.Rect],
    *,
    tolerance_pt: float = 0.5,
) -> List[pymupdf.Rect]:
    """Collect widened bboxes of `type == 3` or `opacity <= 0.0` glyphs overlapping any target box."""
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
        is_invisible = span.get("type") == 3 or float(span.get("opacity", 1.0)) <= 0.0
        if not is_invisible:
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


def _stream_hash_and_check_clean_eof(pdf_path: Path) -> Tuple[str, int, int]:
    """Compute SHA-256 and file size in 64 KiB chunks and verify non-incremental single `%%EOF`."""
    hasher = hashlib.sha256()
    size_bytes = 0
    in_stream = False
    eof_count = 0
    trailing_tail = b""

    with pdf_path.open("rb") as fh:
        # Read line-by-line (keeping original bytes) for O(1) RSS memory structural scan
        while True:
            chunk = fh.readline(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
            size_bytes += len(chunk)
            trailing_tail = (trailing_tail + chunk)[-256:]

            stripped = chunk.strip()
            if not in_stream:
                if stripped == b"%%EOF" or chunk.lstrip().startswith(b"%%EOF"):
                    eof_count += 1
                elif stripped.endswith(b"stream") and not stripped.endswith(b"endstream"):
                    in_stream = True
            else:
                if stripped == b"endstream" or b"endstream" in stripped:
                    in_stream = False

    has_terminal_eof = trailing_tail.rstrip().endswith(b"%%EOF")
    if not has_terminal_eof:
        raise RedactionError(
            "INCREMENTAL_SAVE_LEAK",
            "Saved PDF does not terminate cleanly with %%EOF.",
            details={"eof_count": eof_count},
        )
    return hasher.hexdigest(), size_bytes, eof_count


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
        report_path: Optional[Union[str, Path]] = None,
    ) -> RedactionReport:
        """Apply destructive vector/raster redaction + hidden-data purge atomically."""
        in_path = Path(input_pdf)
        out_path = Path(output_pdf)
        rep_path = Path(report_path) if report_path is not None else None
        validate_redaction_paths(in_path, out_path, report_path=rep_path)

        try:
            doc = pymupdf.open(str(in_path))
        except Exception as exc:
            raise RedactionValidationError(
                "PDF_OPEN_FAILED",
                f"Could not open input PDF: {in_path.name}",
            ) from exc

        temp_out: Optional[Path] = None
        prev_small_glyph = pymupdf.TOOLS.set_small_glyph_heights(True)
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

            page_dims: Dict[int, Tuple[float, float]] = {}
            page_rotations: Dict[int, int] = {}
            page_user_units: Dict[int, float] = {}
            for idx in range(doc.page_count):
                pno = idx + 1
                pg = doc[idx]
                page_dims[pno] = (float(pg.rect.width), float(pg.rect.height))
                page_rotations[pno] = int(pg.rotation or 0) % 360
                page_user_units[pno] = _resolve_page_user_unit(doc, pg)

            plan: ValidatedRedactionPlan = validate_redaction_plan(
                request,
                page_visual_dimensions=page_dims,
                page_rotations=page_rotations,
                expected_document_id=expected_document_id,
                settings=self.settings,
            )

            # Fail closed on cyclic / >max_depth Form DAGs before mutating streams or OCGs
            validate_form_xobject_depth(
                doc,
                max_depth=self.settings.max_form_xobject_depth,
                max_pdf_object_depth=self.settings.max_pdf_object_depth,
            )

            # C1/C5/I1: materialize inherited /Resources + isolate shared /Contents +
            # strip pre-existing annotations/widgets and hidden OCGs BEFORE apply_redactions()
            pre_decouple_stats = DecouplingStats()
            materialize_inherited_page_resources(
                doc,
                stats=pre_decouple_stats,
                max_pdf_object_depth=self.settings.max_pdf_object_depth,
            )
            decouple_shared_content_streams(
                doc,
                redacted_pages=set(range(1, doc.page_count + 1)),
                stats=pre_decouple_stats,
            )
            pre_san_stats = sanitize_pre_redaction(
                doc, max_pdf_object_depth=self.settings.max_pdf_object_depth
            )

            # RED-04: isolate shared Image XObjects, /SMask, /Resources, and Form XObjects
            decouple_stats: DecouplingStats = decouple_shared_xobjects(
                doc,
                redacted_pages=set(plan.boxes_by_page.keys()),
                max_form_xobject_depth=self.settings.max_form_xobject_depth,
                max_cloned_xrefs=self.settings.max_cloned_xrefs,
                max_pdf_object_depth=self.settings.max_pdf_object_depth,
            )
            decouple_stats.cloned_resources_dicts += pre_decouple_stats.cloned_resources_dicts
            decouple_stats.cloned_content_streams += pre_decouple_stats.cloned_content_streams

            # RED-03 / RED-04: project visual CropBox rects into scaled unrotated space and redact
            per_page_counts: Dict[int, int] = {}
            invis_text_mode = getattr(
                pymupdf, "PDF_REDACT_TEXT_REMOVE_INVISIBLE", pymupdf.PDF_REDACT_TEXT_REMOVE
            )

            for page_idx in range(doc.page_count):
                page_no = page_idx + 1
                boxes = plan.boxes_by_page.get(page_no, [])
                if not boxes:
                    continue

                page = doc[page_idx]
                derot = page.derotation_matrix
                uu = page_user_units[page_no]
                drawings = page.get_drawings()
                page_unrot_w = float(page.cropbox.width) * uu if page.cropbox else float(page.rect.width)
                page_unrot_h = float(page.cropbox.height) * uu if page.cropbox else float(page.rect.height)

                covered_rects: List[pymupdf.Rect] = []
                touched_rects: List[pymupdf.Rect] = []
                all_unrot_rects: List[pymupdf.Rect] = []

                for box in boxes:
                    unscaled_vis = pymupdf.Rect(
                        box.visual_rect.x0 / uu,
                        box.visual_rect.y0 / uu,
                        box.visual_rect.x1 / uu,
                        box.visual_rect.y1 / uu,
                    )
                    unrot_rect = (unscaled_vis * derot) * uu
                    all_unrot_rects.append(unrot_rect)
                    if box.requires_touched_line_art or _has_straddling_vector_glyph(
                        drawings,
                        page_w=page_unrot_w,
                        page_h=page_unrot_h,
                        unrot_box=unrot_rect,
                    ):
                        touched_rects.append(unrot_rect)
                    else:
                        covered_rects.append(unrot_rect)

                invisible_char_rects = _collect_overlapping_invisible_chars(
                    page, all_unrot_rects
                )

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

                if invisible_char_rects:
                    for cr in invisible_char_rects:
                        page.add_redact_annot(cr, text=None, fill=None, cross_out=False)
                    page.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_NONE,
                        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                        text=invis_text_mode,
                    )

                per_page_counts[page_no] = len(boxes)

            # RED-05: role-aware recursive purge of metadata, hidden keys, patterns, trailer
            post_san_stats = sanitize_hidden_data(
                doc, max_pdf_object_depth=self.settings.max_pdf_object_depth
            )
            sanitization_stats = _merge_stats(pre_san_stats, post_san_stats)

            # Check trailer /Prev is cleared before save
            prev_t, _ = doc.xref_get_key(-1, "Prev")
            if prev_t != "null":
                doc.xref_set_key(-1, "Prev", "null")

            # RED-06 / RED-07: write clean non-incremental temp PDF, stream-verify, swap atomically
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

            sha256_hex, size_bytes, eof_count = _stream_hash_and_check_clean_eof(temp_out)
            if eof_count != 1:
                raise RedactionError(
                    "INCREMENTAL_SAVE_LEAK",
                    f"Clean non-incremental PDF save expected 1 structural %%EOF marker, found {eof_count}.",
                    details={"eof_count": eof_count},
                )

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
            pymupdf.TOOLS.set_small_glyph_heights(prev_small_glyph)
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
    report_path: Optional[Union[str, Path]] = None,
) -> RedactionReport:
    """Convenience functional entrypoint wrapping `RedactionEngine.redact`."""
    return RedactionEngine(settings=settings).redact(
        input_pdf=input_pdf,
        output_pdf=output_pdf,
        request=request,
        expected_document_id=expected_document_id,
        report_path=report_path,
    )


def _write_json_atomic(target: Path, payload: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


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
        in_path = Path(args.input)
        out_path = Path(args.output)
        rep_path = Path(args.report) if args.report else None
        validate_redaction_paths(in_path, out_path, report_path=rep_path)

        plan_raw = Path(args.plan).read_text(encoding="utf-8")
        plan_payload = json.loads(plan_raw)
        request = RedactionRequest.model_validate(plan_payload)
        report = redact_pdf(
            input_pdf=in_path,
            output_pdf=out_path,
            request=request,
            expected_document_id=args.expected_document_id,
            report_path=rep_path,
        )
        serialized = json.dumps(report.to_dict(), indent=2)
        if rep_path is not None:
            _write_json_atomic(rep_path, serialized)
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
    except (FileNotFoundError, OSError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        err_payload = {
            "status": "FAILED",
            "error_code": "INVALID_REDACTION_INPUT",
            "message": type(exc).__name__,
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
