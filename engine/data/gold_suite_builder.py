"""Gold Standard PDF Suite Builder (DATA-04).

Builds a reproducible benchmark suite of 40 PDF documents covering Native,
Scanned, Mixed, and rasterized Handwriting categories with ground-truth
bounding boxes in visual top-left PDF points (CORE-02).

Strictly consumes held-out datasets:
- evaluation/data/vn_independent_holdout.jsonl
- evaluation/data/business_holdout_60.jsonl
Guaranteed zero data leakage from training splits.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
from pathlib import Path
from typing import Any, Literal, Optional

import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pydantic import BaseModel


class BoundingBox(BaseModel):
    x0: float
    y0: float
    x1: float
    y1: float
    coord_origin: str = "visual_cropbox_top_left"


class GroundTruthEntity(BaseModel):
    entity_id: str
    label: str
    text: str
    char_start: int
    char_end: int
    page_index: int
    bounding_boxes: list[BoundingBox]
    source_type: Literal["native_text", "scanned_image", "handwriting"]
    is_handwriting: bool = False


class PageMetadata(BaseModel):
    page_index: int
    width_pts: float
    height_pts: float
    unrot_width: float
    unrot_height: float
    visual_width: float
    visual_height: float
    rotation: int = 0
    dpi: int = 72
    has_image_overlay: bool = False


class GoldSuiteDocumentMetadata(BaseModel):
    doc_id: str
    title: str
    doc_type: Literal["native", "scanned", "mixed", "handwriting"]
    language: Literal["vi", "en"]
    category: str
    filename: str
    page_count: int
    pages: list[PageMetadata]
    total_entities: int
    entities: list[GroundTruthEntity]
    sha256: str
    is_held_out: bool = True
    provenance_source: str


def rotate_point(x: float, y: float, cx: float, cy: float, angle_rad: float) -> tuple[float, float]:
    """Rotate point (x, y) around (cx, cy) by angle_rad in top-left (y-down) space."""
    cos_a = math.cos(angle_rad)
    sin_a = math.sin(angle_rad)
    nx = cx + (x - cx) * cos_a - (y - cy) * sin_a
    ny = cy + (x - cx) * sin_a + (y - cy) * cos_a
    return nx, ny


def transform_rect_by_pil_ccw_rotation(
    rect: pymupdf.Rect, cx: float, cy: float, pil_ccw_angle_deg: float
) -> BoundingBox:
    """Transform rect to match PIL.Image.rotate(pil_ccw_angle_deg) counter-clockwise rotation.

    In top-left (y-down) coordinates, a counter-clockwise rotation by theta corresponds to
    rotating by -theta in standard clockwise y-down trigonometry.
    """
    angle_rad = math.radians(-pil_ccw_angle_deg)
    corners = [
        (rect.x0, rect.y0),
        (rect.x1, rect.y0),
        (rect.x1, rect.y1),
        (rect.x0, rect.y1),
    ]
    rotated_corners = [rotate_point(x, y, cx, cy, angle_rad) for x, y in corners]
    xs = [p[0] for p in rotated_corners]
    ys = [p[1] for p in rotated_corners]
    return BoundingBox(
        x0=round(max(0.0, min(xs)), 2),
        y0=round(max(0.0, min(ys)), 2),
        x1=round(max(xs), 2),
        y1=round(max(ys), 2),
    )


def _find_first_existing_font(candidates: list[Path]) -> Optional[Path]:
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _resolve_cross_platform_fonts() -> tuple[Optional[Path], Optional[Path], Optional[Path]]:
    """Resolve cross-platform Unicode TrueType fonts (sans, serif, italic/handwriting)."""
    sans_candidates = [
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        Path("/Library/Fonts/Arial.ttf"),
    ]
    serif_candidates = [
        Path(r"C:\Windows\Fonts\times.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf"),
        Path("/System/Library/Fonts/Supplemental/Times New Roman.ttf"),
        Path("/Library/Fonts/Times New Roman.ttf"),
    ]
    handwriting_candidates = [
        Path(r"C:\Windows\Fonts\ariali.ttf"),
        Path(r"C:\Windows\Fonts\timesi.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSans-Italic.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Italic.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Italic.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
    ]

    sans = _find_first_existing_font(sans_candidates)
    serif = _find_first_existing_font(serif_candidates) or sans
    handwriting = _find_first_existing_font(handwriting_candidates) or sans
    return sans, serif, handwriting


def create_scanned_stamp_image(size: tuple[int, int] = (140, 140)) -> Image.Image:
    """Generate a red circular corporate stamp with texture."""
    img = Image.new("RGBA", size, (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.ellipse((8, 8, w - 8, h - 8), outline=(204, 30, 30, 220), width=4)
    draw.ellipse((20, 20, w - 20, h - 20), outline=(204, 30, 30, 200), width=2)
    draw.polygon(
        [
            (w / 2, 40),
            (w / 2 + 8, 56),
            (w / 2 + 26, 56),
            (w / 2 + 12, 68),
            (w / 2 + 17, 86),
            (w / 2, 74),
            (w / 2 - 17, 86),
            (w / 2 - 12, 68),
            (w / 2 - 26, 56),
            (w / 2 - 8, 56),
        ],
        fill=(204, 30, 30, 210),
    )
    draw.text((w / 2 - 34, h - 38), "CERTIFIED", fill=(204, 30, 30, 220))
    return img


def create_signature_image(size: tuple[int, int] = (180, 60)) -> Image.Image:
    """Generate a blue ink signature."""
    img = Image.new("RGBA", size, (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    points = [
        (16, 40), (35, 16), (48, 48), (64, 14), (82, 36),
        (100, 30), (120, 44), (146, 26), (164, 48), (134, 52), (82, 50),
    ]
    draw.line(points, fill=(15, 45, 140, 230), width=3, joint="curve")
    return img


class GoldSuiteBuilder:
    """Orchestrates creation of the 40-document Gold Standard PDF Suite."""

    def __init__(self, workspace_root: Path):
        self.root = workspace_root
        self.data_dir = self.root / "evaluation" / "data"
        self.output_pdf_dir = self.root / "evaluation" / "gold_suite" / "pdfs"
        self.output_annot_dir = self.root / "evaluation" / "gold_suite" / "annotations"
        self.manifest_path = self.root / "evaluation" / "gold_suite" / "manifest.json"

        self.sans_font, self.serif_font, self.handwriting_font = _resolve_cross_platform_fonts()
        self.output_pdf_dir.mkdir(parents=True, exist_ok=True)
        self.output_annot_dir.mkdir(parents=True, exist_ok=True)

    def _register_page_fonts(self, page: pymupdf.Page) -> tuple[str, str]:
        """Register Unicode TTF fonts when available, otherwise use safe PyMuPDF built-ins."""
        if self.sans_font is not None:
            page.insert_font(fontname="main_font", fontfile=str(self.sans_font))
            main_name = "main_font"
        else:
            main_name = "helv"

        if self.serif_font is not None:
            page.insert_font(fontname="header_font", fontfile=str(self.serif_font))
            header_name = "header_font"
        else:
            header_name = "tiro"

        return main_name, header_name

    @staticmethod
    def _insert_wrapped_paragraphs(
        page: pymupdf.Page,
        raw_text: str,
        fontname: str,
        max_chars_per_line: int,
        max_paragraphs: int,
        start_y: float = 120.0,
        left_margin: float = 54.0,
        line_height: float = 16.0,
        max_y: Optional[float] = None,
        color: tuple[float, float, float] = (0.05, 0.05, 0.05),
    ) -> float:
        """Render wrapped paragraphs onto a PyMuPDF page and return final y_cursor."""
        paragraphs = [p.strip() for p in raw_text.split("\n") if p.strip()]
        y_cursor = start_y

        for para in paragraphs[:max_paragraphs]:
            words = para.split(" ")
            curr_line: list[str] = []
            for word in words:
                curr_line.append(word)
                if len(" ".join(curr_line)) > max_chars_per_line and len(curr_line) > 1:
                    page.insert_text(
                        pymupdf.Point(left_margin, y_cursor),
                        " ".join(curr_line[:-1]),
                        fontname=fontname,
                        fontsize=10,
                        color=color,
                    )
                    y_cursor += line_height
                    curr_line = [word]
            if curr_line:
                page.insert_text(
                    pymupdf.Point(left_margin, y_cursor),
                    " ".join(curr_line),
                    fontname=fontname,
                    fontsize=10,
                    color=color,
                )
                y_cursor += line_height + 4.0

            if max_y is not None and y_cursor > max_y:
                break

        return y_cursor

    @staticmethod
    def _save_compact_pdf(doc: pymupdf.Document, pdf_path: Path) -> str:
        """Subset embedded fonts when possible, save compressed PDF, and return SHA-256."""
        try:
            doc.subset_fonts()
        except Exception:
            pass
        doc.save(str(pdf_path), garbage=4, deflate=True, clean=True)
        doc.close()
        return hashlib.sha256(pdf_path.read_bytes()).hexdigest()

    def load_held_out_sources(self) -> tuple[list[dict], list[dict]]:
        """Load documents strictly from held-out JSONL files."""
        vn_path = self.data_dir / "vn_independent_holdout.jsonl"
        en_path = self.data_dir / "business_holdout_60.jsonl"

        vn_docs = [
            json.loads(line)
            for line in vn_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        en_docs = [
            json.loads(line)
            for line in en_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        return vn_docs, en_docs

    def build_native_document(
        self,
        doc_id: str,
        title: str,
        language: Literal["vi", "en"],
        category: str,
        text_source: dict,
        is_landscape: bool = False,
        rotation: int = 0,
    ) -> GoldSuiteDocumentMetadata:
        """Create a native vector PDF with CORE-02 visual CropBox ground truth coordinates."""
        unrot_w, unrot_h = (841.92, 595.32) if is_landscape else (595.32, 841.92)
        doc = pymupdf.open()
        page = doc.new_page(width=unrot_w, height=unrot_h)
        main_font, header_font = self._register_page_fonts(page)

        shape = page.new_shape()
        shape.draw_rect(pymupdf.Rect(40, 40, unrot_w - 40, unrot_h - 40))
        shape.finish(width=0.8, color=(0.7, 0.7, 0.7))
        shape.commit()

        page.insert_text(
            pymupdf.Point(54, 70),
            title.upper(),
            fontname=header_font,
            fontsize=13,
            color=(0.1, 0.1, 0.3),
        )
        page.insert_text(
            pymupdf.Point(54, 88),
            f"REF NO: {doc_id}  |  CLASSIFICATION: RESTRICTED",
            fontname=main_font,
            fontsize=8.5,
            color=(0.4, 0.4, 0.4),
        )

        self._insert_wrapped_paragraphs(
            page,
            text_source["text"],
            fontname=main_font,
            max_chars_per_line=95 if is_landscape else 72,
            max_paragraphs=18,
            max_y=unrot_h - 80,
        )

        # Apply page rotation after inserting upright text; search_for() always returns
        # unrotated CropBox coordinates, so project via page.rotation_matrix into visual space.
        if rotation in (90, 180, 270):
            page.set_rotation(rotation)

        visual_w = float(page.rect.width)
        visual_h = float(page.rect.height)
        rot_matrix = page.rotation_matrix

        gt_entities: list[GroundTruthEntity] = []
        for idx, span in enumerate(text_source.get("spans", [])):
            val = span["text"].strip()
            if not val or len(val) < 2:
                continue
            rects = page.search_for(val)
            if rects:
                bboxes = []
                for r in rects:
                    vr = r * rot_matrix
                    bboxes.append(
                        BoundingBox(
                            x0=round(vr.x0, 2),
                            y0=round(vr.y0, 2),
                            x1=round(vr.x1, 2),
                            y1=round(vr.y1, 2),
                        )
                    )
                gt_entities.append(
                    GroundTruthEntity(
                        entity_id=f"{doc_id}_ent_{idx+1:03d}",
                        label=span["label"],
                        text=val,
                        char_start=span["start"],
                        char_end=span["end"],
                        page_index=0,
                        bounding_boxes=bboxes,
                        source_type="native_text",
                        is_handwriting=False,
                    )
                )

        pdf_filename = f"{doc_id}.pdf"
        pdf_path = self.output_pdf_dir / pdf_filename
        doc_sha256 = self._save_compact_pdf(doc, pdf_path)

        meta = GoldSuiteDocumentMetadata(
            doc_id=doc_id,
            title=title,
            doc_type="native",
            language=language,
            category=category,
            filename=pdf_filename,
            page_count=1,
            pages=[
                PageMetadata(
                    page_index=0,
                    width_pts=visual_w,
                    height_pts=visual_h,
                    unrot_width=unrot_w,
                    unrot_height=unrot_h,
                    visual_width=visual_w,
                    visual_height=visual_h,
                    rotation=rotation,
                    dpi=72,
                    has_image_overlay=False,
                )
            ],
            total_entities=len(gt_entities),
            entities=gt_entities,
            sha256=doc_sha256,
            provenance_source=text_source.get("source", "held_out_dataset"),
        )
        (self.output_annot_dir / f"{doc_id}.json").write_text(
            meta.model_dump_json(indent=2), encoding="utf-8"
        )
        return meta

    def build_scanned_document(
        self,
        doc_id: str,
        title: str,
        language: Literal["vi", "en"],
        category: str,
        text_source: dict,
        dpi: int = 150,
        skew_angle: float = 0.9,
    ) -> GoldSuiteDocumentMetadata:
        """Create a scanned PDF with raster noise, skew, and matching rotated bboxes."""
        width_pts, height_pts = 595.32, 841.92
        temp_doc = pymupdf.open()
        page = temp_doc.new_page(width=width_pts, height=height_pts)
        main_font, header_font = self._register_page_fonts(page)

        page.insert_text(
            pymupdf.Point(54, 70),
            title.upper(),
            fontname=header_font,
            fontsize=13,
            color=(0.15, 0.15, 0.15),
        )
        page.insert_text(
            pymupdf.Point(54, 88),
            f"OFFICIAL ARCHIVE  |  SCAN DPI: {dpi}  |  REF: {doc_id}",
            fontname=main_font,
            fontsize=8.5,
            color=(0.4, 0.4, 0.4),
        )

        self._insert_wrapped_paragraphs(
            page,
            text_source["text"],
            fontname=main_font,
            max_chars_per_line=72,
            max_paragraphs=18,
            color=(0.1, 0.1, 0.1),
        )

        native_rect_map: list[tuple[dict, list[pymupdf.Rect]]] = []
        for span in text_source.get("spans", []):
            val = span["text"].strip()
            if not val or len(val) < 2:
                continue
            rects = page.search_for(val)
            if rects:
                native_rect_map.append((span, rects))

        pix = page.get_pixmap(dpi=dpi)
        temp_doc.close()

        img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        img_skewed = img.rotate(
            skew_angle, resample=Image.BICUBIC, expand=False, fillcolor=(255, 255, 255)
        )
        img_skewed = img_skewed.filter(ImageFilter.GaussianBlur(radius=0.4))

        scan_doc = pymupdf.open()
        scan_page = scan_doc.new_page(width=width_pts, height=height_pts)

        img_bytes = io.BytesIO()
        img_skewed.save(img_bytes, format="JPEG", quality=75, optimize=True)
        scan_page.insert_image(scan_page.rect, stream=img_bytes.getvalue())

        cx, cy = width_pts / 2.0, height_pts / 2.0
        gt_entities: list[GroundTruthEntity] = []
        for idx, (span, rects) in enumerate(native_rect_map):
            transformed_boxes = [
                transform_rect_by_pil_ccw_rotation(r, cx, cy, skew_angle) for r in rects
            ]
            gt_entities.append(
                GroundTruthEntity(
                    entity_id=f"{doc_id}_ent_{idx+1:03d}",
                    label=span["label"],
                    text=span["text"].strip(),
                    char_start=span["start"],
                    char_end=span["end"],
                    page_index=0,
                    bounding_boxes=transformed_boxes,
                    source_type="scanned_image",
                    is_handwriting=False,
                )
            )

        pdf_filename = f"{doc_id}.pdf"
        pdf_path = self.output_pdf_dir / pdf_filename
        doc_sha256 = self._save_compact_pdf(scan_doc, pdf_path)

        meta = GoldSuiteDocumentMetadata(
            doc_id=doc_id,
            title=title,
            doc_type="scanned",
            language=language,
            category=category,
            filename=pdf_filename,
            page_count=1,
            pages=[
                PageMetadata(
                    page_index=0,
                    width_pts=width_pts,
                    height_pts=height_pts,
                    unrot_width=width_pts,
                    unrot_height=height_pts,
                    visual_width=width_pts,
                    visual_height=height_pts,
                    rotation=0,
                    dpi=dpi,
                    has_image_overlay=True,
                )
            ],
            total_entities=len(gt_entities),
            entities=gt_entities,
            sha256=doc_sha256,
            provenance_source=text_source.get("source", "held_out_dataset"),
        )
        (self.output_annot_dir / f"{doc_id}.json").write_text(
            meta.model_dump_json(indent=2), encoding="utf-8"
        )
        return meta

    def build_mixed_document(
        self,
        doc_id: str,
        title: str,
        language: Literal["vi", "en"],
        category: str,
        text_source: dict,
    ) -> GoldSuiteDocumentMetadata:
        """Create a mixed PDF: native vector body + embedded scanned stamp and signature."""
        width_pts, height_pts = 595.32, 841.92
        doc = pymupdf.open()
        page = doc.new_page(width=width_pts, height=height_pts)
        main_font, header_font = self._register_page_fonts(page)

        page.insert_text(
            pymupdf.Point(54, 70),
            title.upper(),
            fontname=header_font,
            fontsize=13,
            color=(0.1, 0.1, 0.3),
        )
        page.insert_text(
            pymupdf.Point(54, 88),
            f"COMMERCIAL CONTRACT & CERTIFIED ANNEX  |  REF: {doc_id}",
            fontname=main_font,
            fontsize=8.5,
            color=(0.4, 0.4, 0.4),
        )

        y_cursor = self._insert_wrapped_paragraphs(
            page,
            text_source["text"],
            fontname=main_font,
            max_chars_per_line=72,
            max_paragraphs=12,
        )

        stamp_bytes = io.BytesIO()
        create_scanned_stamp_image().save(stamp_bytes, format="PNG", optimize=True)
        sig_bytes = io.BytesIO()
        create_signature_image().save(sig_bytes, format="PNG", optimize=True)

        stamp_rect = pymupdf.Rect(360, y_cursor + 20, 470, y_cursor + 130)
        sig_rect = pymupdf.Rect(280, y_cursor + 45, 410, y_cursor + 95)
        page.insert_image(stamp_rect, stream=stamp_bytes.getvalue())
        page.insert_image(sig_rect, stream=sig_bytes.getvalue())

        page.insert_text(
            pymupdf.Point(280, y_cursor + 110),
            "Authorized Signature & Corporate Seal",
            fontname=main_font,
            fontsize=9,
            color=(0.3, 0.3, 0.3),
        )

        gt_entities: list[GroundTruthEntity] = []
        for idx, span in enumerate(text_source.get("spans", [])):
            val = span["text"].strip()
            if not val or len(val) < 2:
                continue
            rects = page.search_for(val)
            if rects:
                bboxes = [
                    BoundingBox(
                        x0=round(r.x0, 2),
                        y0=round(r.y0, 2),
                        x1=round(r.x1, 2),
                        y1=round(r.y1, 2),
                    )
                    for r in rects
                ]
                gt_entities.append(
                    GroundTruthEntity(
                        entity_id=f"{doc_id}_ent_{idx+1:03d}",
                        label=span["label"],
                        text=val,
                        char_start=span["start"],
                        char_end=span["end"],
                        page_index=0,
                        bounding_boxes=bboxes,
                        source_type="native_text",
                        is_handwriting=False,
                    )
                )

        pdf_filename = f"{doc_id}.pdf"
        pdf_path = self.output_pdf_dir / pdf_filename
        doc_sha256 = self._save_compact_pdf(doc, pdf_path)

        meta = GoldSuiteDocumentMetadata(
            doc_id=doc_id,
            title=title,
            doc_type="mixed",
            language=language,
            category=category,
            filename=pdf_filename,
            page_count=1,
            pages=[
                PageMetadata(
                    page_index=0,
                    width_pts=width_pts,
                    height_pts=height_pts,
                    unrot_width=width_pts,
                    unrot_height=height_pts,
                    visual_width=width_pts,
                    visual_height=height_pts,
                    rotation=0,
                    dpi=72,
                    has_image_overlay=True,
                )
            ],
            total_entities=len(gt_entities),
            entities=gt_entities,
            sha256=doc_sha256,
            provenance_source=text_source.get("source", "held_out_dataset"),
        )
        (self.output_annot_dir / f"{doc_id}.json").write_text(
            meta.model_dump_json(indent=2), encoding="utf-8"
        )
        return meta

    def _render_handwriting_snippet(self, text: str, dpi: int = 200) -> tuple[bytes, float, float]:
        """Render Unicode handwritten-style text as a raster image so native text extraction cannot read it."""
        scale = dpi / 72.0
        font_px = int(round(12.0 * scale))
        if self.handwriting_font is not None:
            pil_font = ImageFont.truetype(str(self.handwriting_font), size=font_px)
        else:
            pil_font = ImageFont.load_default()

        dummy = Image.new("RGB", (10, 10), (255, 255, 255))
        draw_tmp = ImageDraw.Draw(dummy)
        left, top, right, bottom = draw_tmp.textbbox((0, 0), text, font=pil_font)
        pad_px = 6
        img_w = max(20, (right - left) + 2 * pad_px)
        img_h = max(20, (bottom - top) + 2 * pad_px)

        img = Image.new("RGB", (img_w, img_h), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.text((pad_px - left, pad_px - top), text, font=pil_font, fill=(14, 38, 128))
        # Subtle skew to mimic natural slant without clipping glyphs
        img = img.rotate(0.6, resample=Image.BICUBIC, expand=False, fillcolor=(255, 255, 255))

        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), img_w / scale, img_h / scale

    def build_handwriting_document(
        self,
        doc_id: str,
        title: str,
        language: Literal["vi", "en"],
        category: str,
        form_fields: list[dict],
    ) -> GoldSuiteDocumentMetadata:
        """Create a printed form with rasterized Unicode handwritten entries for manual-box testing."""
        width_pts, height_pts = 595.32, 841.92
        doc = pymupdf.open()
        page = doc.new_page(width=width_pts, height=height_pts)
        main_font, _ = self._register_page_fonts(page)

        page.insert_text(
            pymupdf.Point(54, 70),
            title.upper(),
            fontname=main_font,
            fontsize=13,
            color=(0.0, 0.0, 0.0),
        )
        page.insert_text(
            pymupdf.Point(54, 88),
            "OFFICIAL REGISTRATION & DECLARATION FORM (HANDWRITTEN ENTRIES)",
            fontname=main_font,
            fontsize=8.5,
            color=(0.3, 0.3, 0.3),
        )

        y_cursor = 130.0
        gt_entities: list[GroundTruthEntity] = []

        for idx, field in enumerate(form_fields):
            label_text = field["label_text"] + ":"
            value_text = field["value_text"]
            pii_type = field["pii_type"]

            page.insert_text(
                pymupdf.Point(54, y_cursor),
                label_text,
                fontname=main_font,
                fontsize=10.5,
                color=(0.15, 0.15, 0.15),
            )

            shape = page.new_shape()
            shape.draw_line(
                pymupdf.Point(190, y_cursor + 4),
                pymupdf.Point(width_pts - 54, y_cursor + 4),
            )
            shape.finish(width=0.6, color=(0.6, 0.6, 0.6))
            shape.commit()

            png_bytes, box_w, box_h = self._render_handwriting_snippet(value_text)
            x0 = 200.0
            y1 = y_cursor + 2.0
            y0 = max(95.0, y1 - box_h)
            x1 = min(width_pts - 54.0, x0 + box_w)
            hw_rect = pymupdf.Rect(x0, y0, x1, y1)
            page.insert_image(hw_rect, stream=png_bytes)

            gt_entities.append(
                GroundTruthEntity(
                    entity_id=f"{doc_id}_hw_{idx+1:03d}",
                    label=pii_type,
                    text=value_text,
                    char_start=0,
                    char_end=len(value_text),
                    page_index=0,
                    bounding_boxes=[
                        BoundingBox(
                            x0=round(hw_rect.x0, 2),
                            y0=round(hw_rect.y0, 2),
                            x1=round(hw_rect.x1, 2),
                            y1=round(hw_rect.y1, 2),
                        )
                    ],
                    source_type="handwriting",
                    is_handwriting=True,
                )
            )
            y_cursor += 38.0

        assert len(gt_entities) == len(form_fields), (
            f"{doc_id}: expected {len(form_fields)} handwriting entities, got {len(gt_entities)}"
        )

        pdf_filename = f"{doc_id}.pdf"
        pdf_path = self.output_pdf_dir / pdf_filename
        doc_sha256 = self._save_compact_pdf(doc, pdf_path)

        meta = GoldSuiteDocumentMetadata(
            doc_id=doc_id,
            title=title,
            doc_type="handwriting",
            language=language,
            category=category,
            filename=pdf_filename,
            page_count=1,
            pages=[
                PageMetadata(
                    page_index=0,
                    width_pts=width_pts,
                    height_pts=height_pts,
                    unrot_width=width_pts,
                    unrot_height=height_pts,
                    visual_width=width_pts,
                    visual_height=height_pts,
                    rotation=0,
                    dpi=200,
                    has_image_overlay=True,
                )
            ],
            total_entities=len(gt_entities),
            entities=gt_entities,
            sha256=doc_sha256,
            provenance_source="simulated_handwritten_forms",
        )
        (self.output_annot_dir / f"{doc_id}.json").write_text(
            meta.model_dump_json(indent=2), encoding="utf-8"
        )
        return meta

    def build_entire_suite(self) -> dict[str, Any]:
        """Build the complete 40-document gold standard suite."""
        vn_docs, en_docs = self.load_held_out_sources()
        created_docs: list[GoldSuiteDocumentMetadata] = []

        # 1. Native Documents (12 docs: 6 VN + 6 EN)
        for i in range(6):
            created_docs.append(
                self.build_native_document(
                    doc_id=f"GOLD-NATIVE-VN-{i+1:02d}",
                    title=f"Văn bản Hành chính & Nhân sự Số {i+1:02d}",
                    language="vi",
                    category="administrative",
                    text_source=vn_docs[i],
                )
            )
        for i in range(6):
            created_docs.append(
                self.build_native_document(
                    doc_id=f"GOLD-NATIVE-EN-{i+1:02d}",
                    title=f"Corporate Agreement & Record {i+1:02d}",
                    language="en",
                    category="corporate",
                    text_source=en_docs[i],
                )
            )

        # 2. Scanned Documents (12 docs: 6 VN + 6 EN, dpi 150/300, skew)
        for i in range(6):
            created_docs.append(
                self.build_scanned_document(
                    doc_id=f"GOLD-SCAN-VN-{i+1:02d}",
                    title=f"Hồ sơ Lưu trữ Scan Số {i+1:02d}",
                    language="vi",
                    category="scanned_archive",
                    text_source=vn_docs[6 + i],
                    dpi=150 if i % 2 == 0 else 300,
                    skew_angle=0.8 if i % 2 == 0 else -1.2,
                )
            )
        for i in range(6):
            created_docs.append(
                self.build_scanned_document(
                    doc_id=f"GOLD-SCAN-EN-{i+1:02d}",
                    title=f"Archived Scanned Invoice & Notice {i+1:02d}",
                    language="en",
                    category="scanned_record",
                    text_source=en_docs[6 + i],
                    dpi=150 if i % 2 == 0 else 300,
                    skew_angle=-0.9 if i % 2 == 0 else 1.1,
                )
            )

        # 3. Mixed Documents (8 docs: 4 VN + 4 EN with embedded stamps and signatures)
        for i in range(4):
            created_docs.append(
                self.build_mixed_document(
                    doc_id=f"GOLD-MIXED-VN-{i+1:02d}",
                    title=f"Hợp đồng Kinh tế & Xác nhận Con dấu {i+1:02d}",
                    language="vi",
                    category="contract_stamped",
                    text_source=vn_docs[12 + i],
                )
            )
        for i in range(4):
            created_docs.append(
                self.build_mixed_document(
                    doc_id=f"GOLD-MIXED-EN-{i+1:02d}",
                    title=f"Certified Executive Agreement {i+1:02d}",
                    language="en",
                    category="executive_agreement",
                    text_source=en_docs[12 + i],
                )
            )

        # 4. Handwriting & Geometry Variations (8 docs)
        sample_hw_fields_vn = [
            {"label_text": "Họ và tên người khai", "value_text": "Trần Thị Mai Anh", "pii_type": "GIVENNAME"},
            {"label_text": "Số Căn cước công dân", "value_text": "001198012345", "pii_type": "IDCARDNUM"},
            {"label_text": "Ngày tháng năm sinh", "value_text": "24/08/1998", "pii_type": "DATE"},
            {"label_text": "Số điện thoại liên hệ", "value_text": "0987654321", "pii_type": "TELEPHONENUM"},
            {"label_text": "Địa chỉ thường trú", "value_text": "Số 15 Phố Huế, Hoàn Kiếm, Hà Nội", "pii_type": "STREET"},
        ]
        sample_hw_fields_en = [
            {"label_text": "Applicant Full Name", "value_text": "Alexander James Miller", "pii_type": "PERSON"},
            {"label_text": "Social Security Number", "value_text": "123-45-6789", "pii_type": "US_SSN"},
            {"label_text": "Date of Birth", "value_text": "1985-11-12", "pii_type": "DATE_TIME"},
            {"label_text": "Primary Mobile Phone", "value_text": "(555) 234-5678", "pii_type": "PHONE_NUMBER"},
            {"label_text": "Contact Email Address", "value_text": "alex.miller@example.org", "pii_type": "EMAIL_ADDRESS"},
        ]

        created_docs.extend(
            [
                self.build_handwriting_document(
                    doc_id="GOLD-HANDWRITING-VN-01",
                    title="Tờ Khai Thông Tin Cư Trú Cá Nhân",
                    language="vi",
                    category="registration_form",
                    form_fields=sample_hw_fields_vn,
                ),
                self.build_handwriting_document(
                    doc_id="GOLD-HANDWRITING-VN-02",
                    title="Đơn Xin Cấp Lại Giấy Phép Lái Xe",
                    language="vi",
                    category="license_form",
                    form_fields=sample_hw_fields_vn[:4],
                ),
                self.build_handwriting_document(
                    doc_id="GOLD-HANDWRITING-EN-01",
                    title="Patient Registration & Medical History",
                    language="en",
                    category="medical_form",
                    form_fields=sample_hw_fields_en,
                ),
                self.build_handwriting_document(
                    doc_id="GOLD-HANDWRITING-EN-02",
                    title="Beneficiary Designation Form",
                    language="en",
                    category="financial_form",
                    form_fields=sample_hw_fields_en[:4],
                ),
            ]
        )

        # 4.2. 2 Landscape documents
        created_docs.extend(
            [
                self.build_native_document(
                    doc_id="GOLD-LANDSCAPE-VN-01",
                    title="Bảng Kê Khai Tài Chính & Nhân Sự (Khổ Ngang)",
                    language="vi",
                    category="ledger_table",
                    text_source=vn_docs[16],
                    is_landscape=True,
                ),
                self.build_native_document(
                    doc_id="GOLD-LANDSCAPE-EN-01",
                    title="Quarterly Payroll & Tax Ledger (Landscape)",
                    language="en",
                    category="ledger_table",
                    text_source=en_docs[16],
                    is_landscape=True,
                ),
            ]
        )

        # 4.3. 2 Rotated documents (90 deg and 270 deg)
        created_docs.extend(
            [
                self.build_native_document(
                    doc_id="GOLD-ROTATED-90-VN-01",
                    title="Văn bản Xoay 90 Độ (Định hướng Trang)",
                    language="vi",
                    category="rotated_page",
                    text_source=vn_docs[17],
                    rotation=90,
                ),
                self.build_native_document(
                    doc_id="GOLD-ROTATED-270-EN-01",
                    title="Corporate Appendix Page Rotated 270 Degrees",
                    language="en",
                    category="rotated_page",
                    text_source=en_docs[17],
                    rotation=270,
                ),
            ]
        )

        total_entities = sum(d.total_entities for d in created_docs)
        doc_type_counts: dict[str, int] = {}
        label_counts: dict[str, int] = {}
        for d in created_docs:
            doc_type_counts[d.doc_type] = doc_type_counts.get(d.doc_type, 0) + 1
            for ent in d.entities:
                label_counts[ent.label] = label_counts.get(ent.label, 0) + 1

        manifest_data = {
            "suite_name": "gold_standard_pdf_suite_DATA-04",
            "version": "1.0.0",
            "created_by": "Dương Minh Đức (SE4 - Data & PDF Engine)",
            "reviewer": "Nguyễn Tuấn Vinh (SE3 - Document/OCR)",
            "total_documents": len(created_docs),
            "total_pages": sum(d.page_count for d in created_docs),
            "total_ground_truth_entities": total_entities,
            "doc_type_distribution": doc_type_counts,
            "label_distribution": label_counts,
            "documents": [d.model_dump() for d in created_docs],
        }
        self.manifest_path.write_text(
            json.dumps(manifest_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return manifest_data


if __name__ == "__main__":
    builder = GoldSuiteBuilder(workspace_root=Path(__file__).resolve().parents[2])
    manifest = builder.build_entire_suite()
    print(
        f"Generated {manifest['total_documents']} PDFs with "
        f"{manifest['total_ground_truth_entities']} entities."
    )
