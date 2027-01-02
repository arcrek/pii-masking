"""Comprehensive tests for destructive PDF redaction (RED-01..07), VER-01/03, and DATA-04."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Dict, List
from unittest import mock

import numpy as np
import pdfplumber
import pikepdf
import pymupdf
import pytest
from PIL import Image, ImageDraw
from pydantic import ValidationError

from app.contracts.api import LockedRevisionDTO, ReviewPageDTO, ReviewRegionDTO
from app.contracts.geometry import VisualRect
from app.redaction import (
    DecouplingStats,
    PageDimensionContract,
    RedactionRegionInput,
    RedactionRequest,
    RedactionSettings,
    RedactionValidationError,
    UnsupportedPdfStructureError,
    ValidatedRedactionBox,
    from_locked_revision_dto,
    merge_and_pad_page_boxes,
    redact_pdf,
    validate_redaction_plan,
)
from app.redaction.engine import _redact_page_image_masks, _stream_hash_and_check_clean_eof
from app.redaction.xobject_decoupler import _CloneBudget
from app.verification.image_check import verify_image_redaction
from app.verification.models import RedactionTarget
from app.verification.structure_check import verify_pdf_structure
from app.verification.text_check import (
    _char_to_visual_rect,
    _extract_page_coordinate_frame,
    verify_text_redaction,
)


def _make_png_bytes(width: int, height: int, rgb: tuple[int, ...]) -> bytes:
    mode = "RGBA" if len(rgb) == 4 else "RGB"
    img = Image.new(mode, (width, height), rgb)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _assert_passes_ver01_and_ver03(
    pdf_path: Path,
    targets: List[RedactionTarget],
) -> None:
    """Assert independent VER-01 and VER-03 find zero leaks or structural errors."""
    ver01 = verify_text_redaction(pdf_path, targets)
    assert ver01.status == "PASS", f"VER-01 failed on {pdf_path.name}: {ver01.findings}"
    assert ver01.leak_count == 0

    ver03 = verify_pdf_structure(pdf_path)
    if shutil.which("qpdf") is not None:
        assert ver03.status == "PASS", f"VER-03 failed on {pdf_path.name}: {ver03.findings}"
        assert ver03.findings == []
    else:
        non_qpdf = [f for f in ver03.findings if f.category != "QPDF_UNAVAILABLE"]
        assert non_qpdf == [], f"VER-03 structural findings on {pdf_path.name}: {non_qpdf}"
        assert ver03.leak_count == 0
        assert ver03.metadata["eof_count"] == 1
        assert ver03.metadata["has_terminal_eof"] is True


class TestRed01AndRed02Validation:
    """RED-01 snapshot/bounds/DTO contracts and RED-02 merge-before-pad."""

    def test_rejects_unlocked_proposed_out_of_bounds_rotation_and_permissive_defaults(
        self, tmp_path: Path
    ):
        in_pdf = tmp_path / "source.pdf"
        doc = pymupdf.open()
        doc.new_page(width=400, height=400).insert_text((50, 80), "TOP SECRET 123456")
        doc.save(str(in_pdf))
        doc.close()

        dims = {1: (400.0, 400.0)}
        rots = {1: 180}

        # Permissive defaults are disabled on RedactionRequest and RedactionRegionInput
        with pytest.raises(ValidationError):
            RedactionRequest(document_id="doc-1", revision_id="rev-1", revision_no=1)  # type: ignore[call-arg]
        with pytest.raises(ValidationError):
            RedactionRegionInput(region_id="r1", page_number=1, visual_rects=[[10.0, 10.0, 50.0, 20.0]])  # type: ignore[call-arg]

        with pytest.raises(RedactionValidationError, match="REVISION_NOT_LOCKED"):
            validate_redaction_plan(
                RedactionRequest(
                    document_id="doc-1",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="DRAFT",
                    regions=[],
                ),
                page_visual_dimensions=dims,
            )

        with pytest.raises(RedactionValidationError, match="UNRESOLVED_PROPOSED_REGIONS"):
            validate_redaction_plan(
                RedactionRequest(
                    document_id="doc-1",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[
                        RedactionRegionInput(
                            region_id="r1",
                            page_number=1,
                            visual_rects=[[40.0, 60.0, 180.0, 90.0]],
                            status="PROPOSED",
                        )
                    ],
                ),
                page_visual_dimensions=dims,
            )

        with pytest.raises(RedactionValidationError, match="REGION_OUT_OF_BOUNDS"):
            validate_redaction_plan(
                RedactionRequest(
                    document_id="doc-1",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[
                        RedactionRegionInput(
                            region_id="r1",
                            page_number=1,
                            visual_rects=[[40.0, 60.0, 420.0, 90.0]],
                            status="ACCEPTED",
                        )
                    ],
                ),
                page_visual_dimensions=dims,
            )

        # PageDimensionContract key != page_number fails
        with pytest.raises(RedactionValidationError, match="PAGE_CONTRACT_MISMATCH"):
            validate_redaction_plan(
                RedactionRequest(
                    document_id="doc-1",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    page_contracts={
                        1: PageDimensionContract(
                            page_number=2, visual_width=400.0, visual_height=400.0
                        )
                    },
                    regions=[],
                ),
                page_visual_dimensions=dims,
            )

        # Rotation mismatch on square/180-deg page fails
        with pytest.raises(RedactionValidationError, match="PAGE_ROTATION_MISMATCH"):
            validate_redaction_plan(
                RedactionRequest(
                    document_id="doc-1",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    page_contracts={
                        1: PageDimensionContract(
                            page_number=1,
                            visual_width=400.0,
                            visual_height=400.0,
                            rotation_deg=0,
                        )
                    },
                    regions=[],
                ),
                page_visual_dimensions=dims,
                page_rotations=rots,
            )

        with pytest.raises(RedactionValidationError, match="IMMUTABLE_SOURCE_VIOLATION"):
            redact_pdf(
                input_pdf=in_pdf,
                output_pdf=in_pdf,
                request=RedactionRequest(
                    document_id="doc-1",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[],
                ),
            )

    def test_from_locked_revision_dto_adapter_roundtrip(self, tmp_path: Path):
        in_pdf = tmp_path / "dto_in.pdf"
        out_pdf = tmp_path / "dto_out.pdf"
        doc = pymupdf.open()
        page = doc.new_page(width=400, height=500)
        page.insert_text((50, 90), "DTO_SECRET_ALPHA", fontsize=12)
        page.insert_text((50, 140), "DTO_PUBLIC_BETA", fontsize=12)
        r = page.search_for("DTO_SECRET_ALPHA")[0]
        doc.save(str(in_pdf))
        doc.close()

        dto = LockedRevisionDTO(
            revision_id="rev-locked-9",
            revision_no=2,
            document_id="doc-dto-1",
            filename="dto_in.pdf",
            status="LOCKED",
            regions=[
                ReviewRegionDTO(
                    region_id="reg-1",
                    entity_id="ent-1",
                    page_number=1,
                    canonical_group="PERSON",
                    visual_rects=[[r.x0, r.y0, r.x1, r.y1]],
                    status="ACCEPTED",
                    provenance="auto",
                    score=0.98,
                    source="hybrid",
                    model_version="1.0.0",
                    resolution_reason="exact_match",
                )
            ],
        )
        pages = [
            ReviewPageDTO(
                page_number=1,
                preview_url="/api/v1/documents/doc-dto-1/pages/1/preview",
                visual_width=400.0,
                visual_height=500.0,
                rotation_deg=0,
            )
        ]

        req = from_locked_revision_dto(dto, pages)
        redact_pdf(
            input_pdf=in_pdf,
            output_pdf=out_pdf,
            request=req,
            expected_document_id="doc-dto-1",
        )
        _assert_passes_ver01_and_ver03(
            out_pdf,
            [
                RedactionTarget(
                    region_id="reg-1",
                    page_number=1,
                    rect=VisualRect(r.x0, r.y0, r.x1, r.y1),
                )
            ],
        )

    def test_merge_before_pad_does_not_merge_tight_adjacent_vertical_lines(self):
        settings = RedactionSettings(pad_x_pt=2.0, pad_y_pt=1.0, same_line_horizontal_gap_pt=3.0)
        boxes = [
            ValidatedRedactionBox(
                page_number=1,
                visual_rect=VisualRect(1.0, 10.0, 40.0, 20.0),
                source_region_ids=("r1",),
                provenance="auto",
                requires_touched_line_art=False,
            ),
            # Same line, gap 2.0 <= 3.0 -> merges before padding
            ValidatedRedactionBox(
                page_number=1,
                visual_rect=VisualRect(42.0, 10.2, 85.0, 20.2),
                source_region_ids=("r2",),
                provenance="manual",
                requires_touched_line_art=True,
            ),
            # Tight next line only 0.4 pt below line 1 -> MUST NOT merge across lines
            ValidatedRedactionBox(
                page_number=1,
                visual_rect=VisualRect(1.0, 20.6, 85.0, 30.6),
                source_region_ids=("r3",),
                provenance="auto",
                requires_touched_line_art=False,
            ),
        ]

        merged = merge_and_pad_page_boxes(
            boxes,
            visual_width=100.0,
            visual_height=50.0,
            settings=settings,
        )
        assert len(merged) == 2
        assert merged[0].source_region_ids == ("r1", "r2")
        assert merged[0].provenance == "manual"
        assert merged[1].source_region_ids == ("r3",)
        assert merged[1].visual_rect.as_tuple() == (0.0, 19.6, 87.0, 31.6)


class TestRed03VectorUserUnitAndPreExistingAnnots:
    """RED-03 rotated non-zero CropBox + /UserUnit, pre-existing annots, vector paths, opacity 0."""

    @pytest.mark.parametrize("rotation", [0, 90, 180, 270])
    def test_rotated_nonzero_cropbox_and_user_unit_2_passes_ver01_and_ver03(
        self, tmp_path: Path, rotation: int
    ):
        in_pdf = tmp_path / f"uu2_rot_{rotation}.pdf"
        out_pdf = tmp_path / f"uu2_rot_{rotation}_redacted.pdf"

        pdf = pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(400, 500))
        page.obj["/CropBox"] = pikepdf.Array([50, 40, 380, 460])
        page.obj["/Rotate"] = rotation
        page.obj["/UserUnit"] = 2
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica"),
            )
        )
        page.obj["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        page.obj["/Contents"] = pdf.make_stream(
            b"BT /F1 12 Tf 1 0 0 1 100 320 Tm (UU2_SECRET_PII) Tj ET\n"
            b"BT /F1 12 Tf 1 0 0 1 100 220 Tm (UU2_KEEP_SAFE) Tj ET\n"
        )
        pdf.save(str(in_pdf))

        with pdfplumber.open(str(in_pdf)) as pp:
            frame = _extract_page_coordinate_frame(pp.pages[0])
            chars_secret = pp.pages[0].chars[: len("UU2_SECRET_PII")]
            assert "".join(c["text"] for c in chars_secret) == "UU2_SECRET_PII"
            secret_rects = [_char_to_visual_rect(c, frame=frame) for c in chars_secret]
            vis_box = VisualRect(
                x0=min(r.x0 for r in secret_rects),
                y0=min(r.y0 for r in secret_rects),
                x1=max(r.x1 for r in secret_rects),
                y1=max(r.y1 for r in secret_rects),
            )

        req = RedactionRequest(
            document_id="doc-uu",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            page_contracts={
                1: PageDimensionContract(
                    page_number=1,
                    visual_width=frame.visual_width,
                    visual_height=frame.visual_height,
                    rotation_deg=rotation,
                )
            },
            regions=[
                RedactionRegionInput(
                    region_id="r-uu-1",
                    page_number=1,
                    visual_rects=[list(vis_box.as_tuple())],
                    status="ACCEPTED",
                    provenance="auto",
                )
            ],
        )
        redact_pdf(input_pdf=in_pdf, output_pdf=out_pdf, request=req)

        out_doc = pymupdf.open(str(out_pdf))
        txt = out_doc[0].get_text("text")
        out_doc.close()
        assert "UU2_SECRET_PII" not in txt
        assert "UU2_KEEP_SAFE" in txt
        _assert_passes_ver01_and_ver03(
            out_pdf,
            [RedactionTarget(region_id="r-uu-1", page_number=1, rect=vis_box)],
        )

    def test_preexisting_malicious_redact_annotation_never_executes(self, tmp_path: Path):
        in_pdf = tmp_path / "malicious_annot.pdf"
        out_pdf = tmp_path / "malicious_annot_cleaned.pdf"

        doc = pymupdf.open()
        page = doc.new_page(width=400, height=300)
        page.insert_text((40, 80), "REAL_SECRET_999", fontsize=12)
        page.insert_text((40, 150), "SAFE_CLAUSE_MUST_SURVIVE", fontsize=12)
        r_secret = page.search_for("REAL_SECRET_999")[0]
        r_safe = page.search_for("SAFE_CLAUSE_MUST_SURVIVE")[0]

        # Attacker plants a pre-existing /Redact annotation covering SAFE_CLAUSE with overlay text
        evil = page.add_redact_annot(
            pymupdf.Rect(r_safe.x0 - 2, r_safe.y0 - 2, r_safe.x1 + 2, r_safe.y1 + 2),
            text="ATTACKER_OVERLAY",
        )
        evil.update()
        doc.save(str(in_pdf))
        doc.close()

        req = RedactionRequest(
            document_id="doc-pre-annot",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="reg-1",
                    page_number=1,
                    visual_rects=[[r_secret.x0, r_secret.y0, r_secret.x1, r_secret.y1]],
                    status="ACCEPTED",
                )
            ],
        )
        report = redact_pdf(input_pdf=in_pdf, output_pdf=out_pdf, request=req)
        assert report.sanitization["removed_annotations"] >= 1

        out_doc = pymupdf.open(str(out_pdf))
        extracted = out_doc[0].get_text("text")
        out_doc.close()
        assert "REAL_SECRET_999" not in extracted
        assert "ATTACKER_OVERLAY" not in extracted
        assert "SAFE_CLAUSE_MUST_SURVIVE" in extracted

    def test_compound_filled_path_straddling_vector_and_zero_opacity_ocr(self, tmp_path: Path):
        in_pdf = tmp_path / "vector_and_opacity.pdf"
        out_pdf = tmp_path / "vector_and_opacity_out.pdf"

        doc = pymupdf.open()
        page = doc.new_page(width=500, height=500)

        # 1. Compound large filled shape (>= 60% page) containing outlined letter strokes inside
        shape = page.new_shape()
        shape.draw_rect(pymupdf.Rect(20, 20, 460, 460))
        shape.finish(fill=(0.95, 0.95, 0.95), color=(0.2, 0.2, 0.2), width=1.0)
        # Straddling vector line extending 0.25 pt beyond redaction target (100..200) -> must remove!
        shape.draw_line(pymupdf.Point(99.75, 195), pymupdf.Point(200.25, 215))
        shape.finish(color=(0.0, 0.0, 0.9), width=1.5)
        shape.commit()

        # 2. Zero-opacity invisible OCR span overlapping box
        page.insert_text((105, 260), "ZERO_OPACITY_SECRET", fontsize=11, fill_opacity=0.0)
        page.insert_text((105, 320), "VISIBLE_SAFE_TEXT", fontsize=11)
        r_opac = page.search_for("ZERO_OPACITY_SECRET")[0]
        doc.save(str(in_pdf))
        doc.close()

        req = RedactionRequest(
            document_id="doc-vec-opac",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="reg-vec",
                    page_number=1,
                    # With 1pt pad -> x=[100..200], unpadded x=[101..199]; stroke straddles by <0.5pt before pad
                    visual_rects=[[101.0, 192.0, 199.0, 218.0]],
                    status="ACCEPTED",
                    provenance="auto",
                ),
                RedactionRegionInput(
                    region_id="reg-opac",
                    page_number=1,
                    visual_rects=[[r_opac.x0 + 3.0, r_opac.y0 + 1.0, r_opac.x1 - 3.0, r_opac.y1 - 1.0]],
                    status="ACCEPTED",
                ),
            ],
        )
        redact_pdf(input_pdf=in_pdf, output_pdf=out_pdf, request=req)

        out_doc = pymupdf.open(str(out_pdf))
        blue_lines = [d for d in out_doc[0].get_drawings() if d.get("color") and d["color"][2] > 0.7]
        extracted = out_doc[0].get_text("text")
        out_doc.close()
        assert blue_lines == []
        assert "ZERO_OPACITY_SECRET" not in extracted
        assert "ZERO" not in extracted and "SECRET" not in extracted
        assert "VISIBLE_SAFE_TEXT" in extracted


class TestRed04XObjectDecouplingAndBudget:
    """RED-04 raw image pixel wipe, shared /Contents + Form DAG, and inherited /Resources."""

    def test_decouples_shared_contents_image_smask_and_verifies_raw_extract_image_pixels(
        self, tmp_path: Path
    ):
        in_pdf = tmp_path / "shared_contents_smask.pdf"
        out_pdf = tmp_path / "shared_contents_smask_redacted.pdf"

        img_bytes = _make_png_bytes(120, 60, (240, 120, 30, 200))
        doc = pymupdf.open()
        doc.new_page(width=600, height=800)
        doc.new_page(width=600, height=800)

        img_xref = doc[0].insert_image((50, 50, 250, 150), stream=img_bytes)
        # Second placement on page 0 -> Pass 1 rewrites Do, must NOT double-clone in Pass 2
        doc[0].insert_image((320, 50, 520, 150), xref=img_xref)
        doc[0].insert_text((80, 105), "INVISIBLE_OCR_SECRET", fontsize=11, render_mode=3)
        doc[0].insert_text((350, 105), "INVISIBLE_OCR_KEEP", fontsize=11, render_mode=3)

        # Make page 1 share BOTH the same /Resources AND the same /Contents stream as page 0!
        res_vt, res_vv = doc.xref_get_key(doc[0].xref, "Resources")
        cnt_vt, cnt_vv = doc.xref_get_key(doc[0].xref, "Contents")
        assert res_vt == "xref" and cnt_vt in ("xref", "array")
        doc.xref_set_key(doc[1].xref, "Resources", res_vv)
        doc.xref_set_key(doc[1].xref, "Contents", cnt_vv)
        doc.save(str(in_pdf))
        doc.close()

        req = RedactionRequest(
            document_id="doc-shared",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="r-img-1",
                    page_number=1,
                    visual_rects=[[65.0, 75.0, 235.0, 125.0]],
                    status="ACCEPTED",
                    provenance="auto",
                )
            ],
        )
        report = redact_pdf(input_pdf=in_pdf, output_pdf=out_pdf, request=req)
        assert report.decoupling["cloned_content_streams"] >= 1
        assert report.decoupling["cloned_image_xobjects"] == 2
        assert report.decoupling["cloned_smasks"] == 2

        out_doc = pymupdf.open(str(out_pdf))
        assert "INVISIBLE_OCR_SECRET" not in out_doc[0].get_text("text")
        assert "INVISIBLE_OCR_KEEP" in out_doc[0].get_text("text")
        # Page 1 shared /Contents must still contain both strings (uncorrupted!)
        assert "INVISIBLE_OCR_SECRET" in out_doc[1].get_text("text")

        # Verify raw underlying image pixels via doc.extract_image (white 255 in redacted, orange kept)
        p0_imgs = out_doc[0].get_images(full=True)
        p1_imgs = out_doc[1].get_images(full=True)
        assert len(p0_imgs) == 2 and len(p1_imgs) == 2
        p0_arrays = [
            np.array(Image.open(io.BytesIO(out_doc.extract_image(im[0])["image"])))
            for im in p0_imgs
        ]
        # First image has white center (min == 255, ptp == 0); second image kept orange
        center_means = sorted(float(arr[20:40, 40:80, :3].mean()) for arr in p0_arrays)
        assert center_means[0] < 150.0  # orange kept (~130)
        assert center_means[1] == 255.0  # redacted underlying image blanked to 255

        # Rendered Page 0 redacted crop is solid black, unredacted + Page 1 remain orange
        arr0 = np.frombuffer(out_doc[0].get_pixmap(dpi=72).samples, dtype=np.uint8).reshape(800, 600, 3)
        arr1 = np.frombuffer(out_doc[1].get_pixmap(dpi=72).samples, dtype=np.uint8).reshape(800, 600, 3)
        assert float(arr0[95:105, 140:160, :3].max()) < 15.0
        assert float(arr0[95:105, 410:430, 0].mean()) > 180.0
        assert float(arr1[95:105, 140:160, 0].mean()) > 180.0
        out_doc.close()
        _assert_passes_ver01_and_ver03(
            out_pdf,
            [RedactionTarget(region_id="r-img-1", page_number=1, rect=VisualRect(65.0, 75.0, 235.0, 125.0))],
        )

    def test_form_dag_fanout_hits_clone_cap_instead_of_oom_and_inherited_resources_work(
        self, tmp_path: Path
    ):
        # 1. Inherited /Resources from parent /Pages node onto leaf /Page
        in_inh = tmp_path / "inherited_res.pdf"
        out_inh = tmp_path / "inherited_res_out.pdf"
        d = pymupdf.open()
        d.new_page(width=400, height=400)
        d.new_page(width=400, height=400)
        img_xref = d[0].insert_image((40, 40, 140, 100), stream=_make_png_bytes(60, 40, (20, 200, 40)))
        res_vt, res_vv = d.xref_get_key(d[0].xref, "Resources")
        cnt_vt, cnt_vv = d.xref_get_key(d[0].xref, "Contents")
        # Move /Resources up onto parent /Pages dict and remove from both pages
        pages_xref = int(d.xref_get_key(d.pdf_catalog(), "Pages")[1].split()[0])
        d.xref_set_key(pages_xref, "Resources", res_vv)
        d.xref_set_key(d[0].xref, "Resources", "null")
        d.xref_set_key(d[1].xref, "Resources", "null")
        d.xref_set_key(d[1].xref, "Contents", cnt_vv)
        _ = img_xref
        d.save(str(in_inh))
        d.close()

        req = RedactionRequest(
            document_id="doc-inh",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="r-inh",
                    page_number=1,
                    visual_rects=[[50.0, 50.0, 130.0, 90.0]],
                    status="ACCEPTED",
                )
            ],
        )
        redact_pdf(input_pdf=in_inh, output_pdf=out_inh, request=req)
        d_out = pymupdf.open(str(out_inh))
        arr0 = np.frombuffer(d_out[0].get_pixmap(dpi=72).samples, dtype=np.uint8).reshape(400, 400, 3)
        arr1 = np.frombuffer(d_out[1].get_pixmap(dpi=72).samples, dtype=np.uint8).reshape(400, 400, 3)
        assert float(arr0[65:75, 85:95, :].max()) < 15.0
        assert float(arr1[65:75, 85:95, 1].mean()) > 160.0
        d_out.close()

        # 2. Form DAG (depth 9, fanout 3 -> <= 10 depth limit, but exponential clones) trips clone budget fast
        in_dag = tmp_path / "form_dag.pdf"
        out_dag = tmp_path / "form_dag_out.pdf"
        dd = pymupdf.open()
        p = dd.new_page(width=200, height=200)
        child_xref = dd.get_new_xref()
        dd.update_object(
            child_xref,
            "<< /Type /XObject /Subtype /Form /BBox [0 0 100 100] /Resources << >> >>",
        )
        dd.update_stream(child_xref, b"q Q", new=True)
        for level in range(8):
            parent_xref = dd.get_new_xref()
            dd.update_object(
                parent_xref,
                f"<< /Type /XObject /Subtype /Form /BBox [0 0 100 100] "
                f"/Resources << /XObject << /F0 {child_xref} 0 R >> >> >>",
            )
            dd.update_stream(parent_xref, b"/F0 Do /F0 Do /F0 Do", new=True)
            child_xref = parent_xref
        dd.xref_set_key(p.xref, "Resources", f"<< /XObject << /Ftop {child_xref} 0 R >> >>")
        top_stream = dd.get_new_xref()
        dd.update_object(top_stream, "<< >>")
        dd.update_stream(top_stream, b"/Ftop Do", new=True)
        dd.xref_set_key(p.xref, "Contents", f"{top_stream} 0 R")
        dd.save(str(in_dag))
        dd.close()

        with pytest.raises(UnsupportedPdfStructureError) as exc_info:
            redact_pdf(
                input_pdf=in_dag,
                output_pdf=out_dag,
                request=RedactionRequest(
                    document_id="doc-dag",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[
                        RedactionRegionInput(
                            region_id="r-dag",
                            page_number=1,
                            visual_rects=[[10.0, 10.0, 40.0, 40.0]],
                            status="ACCEPTED",
                        )
                    ],
                ),
                settings=RedactionSettings(max_cloned_xrefs=25),
            )
        assert exc_info.value.error_code == "UNSUPPORTED_PDF_STRUCTURE"
        assert not out_dag.exists()


class TestRed05SanitizerRoleAwarenessAndOcg:
    """RED-05 OCG split/unclosed/indirect, #XX escapes, role-aware /E & /AP, Type3/Pattern/Trailer."""

    def test_role_aware_preserves_type3_e_glyph_ap_resource_and_stream_tag_e(self, tmp_path: Path):
        in_pdf = tmp_path / "role_aware.pdf"
        out_pdf = tmp_path / "role_aware_redacted.pdf"

        pdf = pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(500, 500))

        # Type 3 font with /CharProcs keyed by /E (letter E!) and resource /AP for another font
        char_e_stream = pdf.make_stream(b"500 0 0 0 400 700 d1 0 0 400 700 re f")
        type3_font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type3"),
                FontBBox=pikepdf.Array([0, 0, 500, 700]),
                FontMatrix=pikepdf.Array([0.001, 0, 0, 0.001, 0, 0]),
                CharProcs=pdf.make_indirect(pikepdf.Dictionary(E=char_e_stream)),
                Encoding=pikepdf.Dictionary(
                    Type=pikepdf.Name("/Encoding"),
                    Differences=pikepdf.Array([69, pikepdf.Name("/E")]),
                ),
                FirstChar=69,
                LastChar=69,
                Widths=pikepdf.Array([500]),
            )
        )
        ap_font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica"),
            )
        )
        font_map = pdf.make_indirect(pikepdf.Dictionary(T3=type3_font, AP=ap_font))
        page.obj["/Resources"] = pikepdf.Dictionary(
            Font=font_map,
            Properties=pikepdf.Dictionary(MC0=pikepdf.Dictionary(MCID=0)),
        )
        # Valid inline dict using /Tag /E + forbidden #54 hex escape /Actual#54ext + Catalog/Names hazards
        page.obj["/Contents"] = pdf.make_stream(
            b"/Span << /Tag /E /Actual#54ext (HEX_SECRET_LEAK) /MCID 0 >> BDC EMC\n"
            b"BT /AP 12 Tf 50 400 Td (REDACT_ME_NOW) Tj ET\n"
            b"/Span << /Tag /E /MCID 1 >> BDC "
            b"BT /AP 12 Tf 50 300 Td (SAFE_PUBLIC_TEXT) Tj ET EMC\n"
            b"BT /T3 12 Tf 50 220 Td (E) Tj ET\n"
            b"/Pattern cs /P1 scn 200 200 30 30 re f\n"
        )
        pdf.Root["/Names"] = pdf.make_indirect(
            pikepdf.Dictionary(
                JavaScript=pikepdf.Dictionary(Names=pikepdf.Array([])),
                AP=pikepdf.Dictionary(Names=pikepdf.Array([])),
            )
        )
        # Tiling pattern with forbidden /Alt inside stream and forbidden trailer custom key
        tiling = pdf.make_stream(
            b"/Span << /Alt (PATTERN_ALT_SECRET) >> BDC 0 0 10 10 re f EMC"
        )
        tiling.stream_dict["/Type"] = pikepdf.Name("/Pattern")
        tiling.stream_dict["/PatternType"] = 1
        tiling.stream_dict["/PaintType"] = 1
        tiling.stream_dict["/TilingType"] = 1
        tiling.stream_dict["/BBox"] = pikepdf.Array([0, 0, 10, 10])
        tiling.stream_dict["/XStep"] = 10
        tiling.stream_dict["/YStep"] = 10
        page.obj["/Resources"]["/Pattern"] = pikepdf.Dictionary(P1=pdf.make_indirect(tiling))

        # Forbidden #XX indirect array & custom trailer key
        pdf.Root["/CustomLeakArr"] = pdf.make_indirect(
            pikepdf.Array([pikepdf.Dictionary(PieceInfo=pikepdf.Dictionary(X=1))])
        )
        pdf.trailer["/CustomTrailerKey"] = pdf.make_indirect(
            pikepdf.Dictionary(**{"/#4as": "app.alert(1)"})
        )
        pdf.save(str(in_pdf))

        inspect_d = pymupdf.open(str(in_pdf))
        r_secret = inspect_d[0].search_for("REDACT_ME_NOW")[0]
        inspect_d.close()

        req = RedactionRequest(
            document_id="doc-role",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="reg-1",
                    page_number=1,
                    visual_rects=[[r_secret.x0, r_secret.y0, r_secret.x1, r_secret.y1]],
                    status="ACCEPTED",
                )
            ],
        )
        redact_pdf(input_pdf=in_pdf, output_pdf=out_pdf, request=req)

        # Verify Type3 /CharProcs[/E], /Resources/Font[/AP], and /Tag /E survived intact, while hazards died!
        with pikepdf.open(str(out_pdf)) as clean:
            out_p0 = clean.pages[0]
            assert "/E" in out_p0.obj["/Resources"]["/Font"]["/T3"]["/CharProcs"]
            assert "/AP" in out_p0.obj["/Resources"]["/Font"]
            assert "/Names" not in clean.Root
            assert "/CustomTrailerKey" not in clean.trailer
            stream_text = bytes(out_p0.obj["/Contents"].read_bytes())
            assert b"HEX_SECRET_LEAK" not in stream_text
            assert b"/Tag/E" in stream_text or b"/Tag /E" in stream_text
            p1_stream = bytes(out_p0.obj["/Resources"]["/Pattern"]["/P1"].read_bytes())
            assert b"PATTERN_ALT_SECRET" not in p1_stream

        _assert_passes_ver01_and_ver03(
            out_pdf,
            [
                RedactionTarget(
                    region_id="reg-1",
                    page_number=1,
                    rect=VisualRect(r_secret.x0, r_secret.y0, r_secret.x1, r_secret.y1),
                )
            ],
        )

    def test_ocg_split_stream_inline_oc_indirect_ocgs_dp_and_unclosed_fail_closed(
        self, tmp_path: Path
    ):
        # 1. Split-stream hidden OCG, inline /OC /OCMD on XObject, indirect /OCMD /OCGs array, DP, mixed /Properties
        in_ocg = tmp_path / "complex_ocg.pdf"
        out_ocg = tmp_path / "complex_ocg_clean.pdf"

        pdf = pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(500, 500))
        ocg_on = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name="Vis"))
        ocg_off = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name="Hid"))
        pdf.Root["/OCProperties"] = pikepdf.Dictionary(
            OCGs=pikepdf.Array([ocg_on, ocg_off]),
            D=pikepdf.Dictionary(
                BaseState=pikepdf.Name("/ON"),
                ON=pikepdf.Array([ocg_on]),
                OFF=pikepdf.Array([ocg_off]),
                Order=pikepdf.Array([ocg_on, ocg_off]),
            ),
        )
        # Indirect /OCMD /OCGs array pointing to hidden OCG
        ocmd_ind_arr = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/OCMD"),
                OCGs=pdf.make_indirect(pikepdf.Array([ocg_off])),
                P=pikepdf.Name("/AnyOn"),
            )
        )
        # Hidden Form XObject attached via inline /OC dict
        hidden_form = pdf.make_stream(
            b"BT /F1 12 Tf 40 200 Td (INLINE_OC_XOBJ_SECRET) Tj ET"
        )
        hidden_form.stream_dict["/Type"] = pikepdf.Name("/XObject")
        hidden_form.stream_dict["/Subtype"] = pikepdf.Name("/Form")
        hidden_form.stream_dict["/BBox"] = pikepdf.Array([0, 0, 300, 300])
        hidden_form.stream_dict["/OC"] = pikepdf.Dictionary(
            Type=pikepdf.Name("/OCMD"),
            OCGs=pikepdf.Array([ocg_off]),
        )
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica"),
            )
        )
        page.obj["/Resources"] = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=font),
            XObject=pikepdf.Dictionary(HidFm=pdf.make_indirect(hidden_form)),
            Properties=pikepdf.Dictionary(
                OC_HID=ocmd_ind_arr,
                OC_VIS=ocg_on,
                MC_KEEP=pikepdf.Dictionary(MCID=0),
            ),
        )
        # Stream 0 opens hidden block, Stream 1 closes it; also uses DP and visible/hidden mixed
        s0 = pdf.make_stream(
            b"BT /F1 12 Tf 40 400 Td (REDACT_TARGET) Tj ET\n"
            b"/OC /OC_VIS DP\n"
            b"/HidFm Do\n"
            b"/OC /OC_HID BDC BT /F1 12 Tf 40 350 Td (SPLIT_STREAM_HIDDEN) Tj ET "
        )
        s1 = pdf.make_stream(
            b"EMC\n"
            b"/Span /MC_KEEP BDC BT /F1 12 Tf 40 280 Td (SAFE_VISIBLE_OCG_TEXT) Tj ET EMC\n"
        )
        page.obj["/Contents"] = pikepdf.Array([s0, s1])
        pdf.save(str(in_ocg))

        inspect_d = pymupdf.open(str(in_ocg))
        r_target = inspect_d[0].search_for("REDACT_TARGET")[0]
        inspect_d.close()

        req = RedactionRequest(
            document_id="doc-ocg-complex",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="reg-1",
                    page_number=1,
                    visual_rects=[[r_target.x0, r_target.y0, r_target.x1, r_target.y1]],
                    status="ACCEPTED",
                )
            ],
        )
        redact_pdf(input_pdf=in_ocg, output_pdf=out_ocg, request=req)

        out_doc = pymupdf.open(str(out_ocg))
        txt = out_doc[0].get_text("text")
        out_doc.close()
        assert "REDACT_TARGET" not in txt
        assert "SPLIT_STREAM_HIDDEN" not in txt
        assert "INLINE_OC_XOBJ_SECRET" not in txt
        assert "SAFE_VISIBLE_OCG_TEXT" in txt

        with pikepdf.open(str(out_ocg)) as clean:
            res_p0 = clean.pages[0].obj["/Resources"]
            assert "/HidFm" not in res_p0.get("/XObject", {})
            assert "/MC_KEEP" in res_p0.get("/Properties", {})
            assert "/OC_HID" not in res_p0.get("/Properties", {})
            assert "/OC_VIS" not in res_p0.get("/Properties", {})

        _assert_passes_ver01_and_ver03(
            out_ocg,
            [
                RedactionTarget(
                    region_id="reg-1",
                    page_number=1,
                    rect=VisualRect(r_target.x0, r_target.y0, r_target.x1, r_target.y1),
                )
            ],
        )

        # 2. Unclosed /OC /Hidden BDC at EOF fails closed with UNSUPPORTED_OCG_STRUCTURE
        in_unclosed = tmp_path / "unclosed_ocg.pdf"
        out_unclosed = tmp_path / "unclosed_ocg_out.pdf"
        d_un = pymupdf.open()
        p_un = d_un.new_page(width=300, height=300)
        ocg_u = d_un.add_ocg("HidUnclosed", on=False)
        p_un.insert_text((40, 80), "UNCLOSED_SECRET", oc=ocg_u)
        d_un.save(str(in_unclosed))
        d_un.close()
        with pikepdf.open(str(in_unclosed), allow_overwriting_input=True) as pu:
            c_xref = pu.pages[0].obj["/Contents"]
            if isinstance(c_xref, pikepdf.Array):
                last = c_xref[-1]
                last.write(bytes(last.read_bytes()).replace(b"EMC", b""))
            else:
                c_xref.write(bytes(c_xref.read_bytes()).replace(b"EMC", b""))
            pu.save(str(in_unclosed))

        with pytest.raises(UnsupportedPdfStructureError) as exc_un:
            redact_pdf(
                input_pdf=in_unclosed,
                output_pdf=out_unclosed,
                request=RedactionRequest(
                    document_id="doc-un",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[],
                ),
            )
        assert exc_un.value.error_code == "UNSUPPORTED_OCG_STRUCTURE"
        assert not out_unclosed.exists()

        # 3. Indirect /OCProperties/D/AS fails closed with UNSUPPORTED_OCG_STRUCTURE
        in_as = tmp_path / "indirect_as.pdf"
        pdf_as = pikepdf.Pdf.new()
        pdf_as.add_blank_page(page_size=(300, 300))
        o_off = pdf_as.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name="H"))
        as_arr = pdf_as.make_indirect(
            pikepdf.Array(
                [
                    pikepdf.Dictionary(
                        Event=pikepdf.Name("/View"),
                        OCGs=pikepdf.Array([o_off]),
                        Category=pikepdf.Array([pikepdf.Name("/View")]),
                    )
                ]
            )
        )
        pdf_as.Root["/OCProperties"] = pikepdf.Dictionary(
            OCGs=pikepdf.Array([o_off]),
            D=pikepdf.Dictionary(OFF=pikepdf.Array([o_off]), AS=as_arr),
        )
        pdf_as.save(str(in_as))

        with pytest.raises(UnsupportedPdfStructureError) as exc_as:
            redact_pdf(
                input_pdf=in_as,
                output_pdf=tmp_path / "indirect_as_out.pdf",
                request=RedactionRequest(
                    document_id="doc-as",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[],
                ),
            )
        assert exc_as.value.error_code == "UNSUPPORTED_OCG_STRUCTURE"

    def test_parser_depth_limit_and_forbidden_stream_payload_purge(self, tmp_path: Path):
        in_pdf = tmp_path / "forbidden_stream.pdf"
        out_pdf = tmp_path / "forbidden_stream_out.pdf"
        pdf = pikepdf.Pdf.new()
        pdf.add_blank_page(page_size=(300, 300))
        evil_stream = pdf.make_stream(b"SENSITIVE_METADATA_PAYLOAD")
        evil_stream.stream_dict["/Type"] = pikepdf.Name("/Metadata")
        evil_stream.stream_dict["/Subtype"] = pikepdf.Name("/XML")
        pdf.Root["/Metadata"] = pdf.make_indirect(evil_stream)
        pdf.save(str(in_pdf))

        redact_pdf(
            input_pdf=in_pdf,
            output_pdf=out_pdf,
            request=RedactionRequest(
                document_id="doc-meta-stream",
                revision_id="rev-1",
                revision_no=1,
                revision_status="LOCKED",
                regions=[],
            ),
        )
        assert b"SENSITIVE_METADATA_PAYLOAD" not in out_pdf.read_bytes()
        _assert_passes_ver01_and_ver03(out_pdf, [])

        # Deeply nested indirect dict hits max_pdf_object_depth -> UNSUPPORTED_PDF_STRUCTURE
        in_deep = tmp_path / "deep_obj.pdf"
        pdf_d = pikepdf.Pdf.new()
        pdf_d.add_blank_page(page_size=(300, 300))
        inner = pikepdf.Dictionary(Val=1)
        for _ in range(80):
            inner = pikepdf.Dictionary(Nested=inner)
        pdf_d.Root["/CustomNested"] = pdf_d.make_indirect(inner)
        pdf_d.save(str(in_deep))

        with pytest.raises(UnsupportedPdfStructureError) as exc_deep:
            redact_pdf(
                input_pdf=in_deep,
                output_pdf=tmp_path / "deep_obj_out.pdf",
                request=RedactionRequest(
                    document_id="doc-deep",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[],
                ),
            )
        assert exc_deep.value.error_code == "UNSUPPORTED_PDF_STRUCTURE"


class TestData04GoldSuiteAndCliIntegration:
    """RED-01..07 on 40/40 DATA-04 PDFs (incl. VER-01 + VER-03) and CLI collision/atomicity."""

    def test_redacts_all_40_gold_suite_pdfs_and_passes_ver01_ver03(self, tmp_path: Path):
        repo_root = Path(__file__).resolve().parents[1]
        gold_dir = repo_root / "evaluation" / "gold_suite"
        manifest = json.loads((gold_dir / "manifest.json").read_text(encoding="utf-8"))
        docs: List[Dict[str, object]] = manifest["documents"]
        assert len(docs) == 40

        for idx, doc_meta in enumerate(docs):
            doc_id = str(doc_meta["doc_id"])
            annot = json.loads((gold_dir / "annotations" / f"{doc_id}.json").read_text(encoding="utf-8"))
            in_pdf = gold_dir / "pdfs" / str(annot["filename"])
            out_pdf = tmp_path / "redacted" / f"{doc_id}_redacted.pdf"

            regions = [
                RedactionRegionInput(
                    region_id=str(ent["entity_id"]),
                    page_number=int(ent["page_index"]) + 1,
                    visual_rects=[
                        [b["x0"], b["y0"], b["x1"], b["y1"]] for b in ent["bounding_boxes"]
                    ],
                    status="MANUAL" if ent.get("is_handwriting") else "ACCEPTED",
                    provenance="manual" if ent.get("is_handwriting") else "auto",
                )
                for ent in annot["entities"]
            ]

            req = RedactionRequest(
                document_id=doc_id,
                revision_id=f"rev-{idx+1}",
                revision_no=1,
                revision_status="LOCKED",
                regions=regions,
            )
            report = redact_pdf(
                input_pdf=in_pdf,
                output_pdf=out_pdf,
                request=req,
                expected_document_id=doc_id,
            )
            assert report.eof_count == 1
            assert report.page_count == 1

            out_doc = pymupdf.open(str(out_pdf))
            out_page = out_doc[0]
            assert abs(out_page.rect.width - float(annot["pages"][0]["visual_width"])) < 0.5
            assert abs(out_page.rect.height - float(annot["pages"][0]["visual_height"])) < 0.5

            if annot["doc_type"] in ("native", "mixed"):
                full_text = out_page.get_text("text").replace("\xad", "-").replace("\xa0", " ")
                assert doc_id in full_text, f"{doc_id}: non-redacted document reference missing"

            if annot["doc_type"] in ("scanned", "handwriting", "mixed"):
                pix = out_page.get_pixmap(dpi=144)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                scale = 144.0 / 72.0
                if annot["doc_type"] in ("scanned", "handwriting"):
                    for ent in annot["entities"]:
                        for box in ent["bounding_boxes"]:
                            x0 = int(box["x0"] * scale) + 2
                            y0 = int(box["y0"] * scale) + 2
                            x1 = int(box["x1"] * scale) - 2
                            y1 = int(box["y1"] * scale) - 2
                            if x1 > x0 and y1 > y0:
                                assert float(arr[y0:y1, x0:x1, :3].mean()) < 15.0
                # Also assert mixed PDFs still preserve embedded unredacted stamp/signature images
                if annot["doc_type"] == "mixed":
                    assert len(out_page.get_images()) >= 1
            out_doc.close()

            # Independent VER-01 & VER-03 checks on EVERY native/mixed/scanned/handwriting output!
            targets = [
                RedactionTarget(
                    region_id=str(ent["entity_id"]),
                    page_number=int(ent["page_index"]) + 1,
                    rect=VisualRect(b["x0"], b["y0"], b["x1"], b["y1"]),
                )
                for ent in annot["entities"]
                for b in ent["bounding_boxes"]
            ]
            _assert_passes_ver01_and_ver03(out_pdf, targets)

    def test_cli_report_collision_exit_code_2_and_atomic_replace_cleanup(self, tmp_path: Path):
        in_pdf = tmp_path / "cli_in.pdf"
        out_pdf = tmp_path / "cli_out.pdf"
        plan_json = tmp_path / "plan.json"
        report_json = tmp_path / "report.json"

        d = pymupdf.open()
        p = d.new_page(width=400, height=300)
        p.insert_text((40, 80), "SECRET_CLI_TOKEN", fontsize=12)
        p.insert_text((40, 130), "KEEP_ME_SAFE", fontsize=12)
        box = p.search_for("SECRET_CLI_TOKEN")[0]
        d.save(str(in_pdf))
        d.close()

        in_sha = hashlib.sha256(in_pdf.read_bytes()).hexdigest()
        plan_json.write_text(
            json.dumps(
                {
                    "document_id": "doc-cli",
                    "revision_id": "rev-cli",
                    "revision_no": 1,
                    "revision_status": "LOCKED",
                    "regions": [
                        {
                            "region_id": "reg-1",
                            "page_number": 1,
                            "visual_rects": [[box.x0, box.y0, box.x1, box.y1]],
                            "status": "ACCEPTED",
                            "provenance": "auto",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        # 1. Passing --report equal to --input or --output must exit 2 before mutating files
        for bad_rep in (in_pdf, out_pdf):
            col_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "app.redaction.engine",
                    "--input",
                    str(in_pdf),
                    "--output",
                    str(out_pdf),
                    "--plan",
                    str(plan_json),
                    "--report",
                    str(bad_rep),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert col_proc.returncode == 2
            assert hashlib.sha256(in_pdf.read_bytes()).hexdigest() == in_sha
            assert not out_pdf.exists()

        # 2. Malformed JSON plan returns exit code 2 without host path leak
        bad_json = tmp_path / "broken_plan.json"
        bad_json.write_text("{not valid json", encoding="utf-8")
        json_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.redaction.engine",
                "--input",
                str(in_pdf),
                "--output",
                str(out_pdf),
                "--plan",
                str(bad_json),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert json_proc.returncode == 2
        assert str(tmp_path) not in json_proc.stderr

        # 3. Normal CLI execution writes report atomically and passes VER-01 + VER-03
        ok_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.redaction.engine",
                "--input",
                str(in_pdf),
                "--output",
                str(out_pdf),
                "--plan",
                str(plan_json),
                "--report",
                str(report_json),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert ok_proc.returncode == 0, ok_proc.stderr
        assert out_pdf.exists() and report_json.exists()
        _assert_passes_ver01_and_ver03(
            out_pdf,
            [RedactionTarget(region_id="reg-1", page_number=1, rect=VisualRect(box.x0, box.y0, box.x1, box.y1))],
        )

        # 4. Simulated os.replace crash mid-publish leaves zero temp or corrupted output files
        crash_out = tmp_path / "crash_out.pdf"
        with mock.patch("app.redaction.engine.os.replace", side_effect=OSError("disk full")):
            with pytest.raises(OSError, match="disk full"):
                redact_pdf(
                    input_pdf=in_pdf,
                    output_pdf=crash_out,
                    request=RedactionRequest.model_validate_json(plan_json.read_text(encoding="utf-8")),
                )
        assert not crash_out.exists()
        assert list(tmp_path.glob("*.tmp")) == []
        assert list(tmp_path.glob(".*.tmp")) == []


def test_nested_shared_form_xobject_inline_resources_preserves_unredacted_page(tmp_path: Path):
    """Regression for ADV-05: nested shared Form XObjects with inline /Resources preserve unredacted pages."""
    src_pdf = tmp_path / "nested_shared_form.pdf"
    out_pdf = tmp_path / "nested_shared_form_out.pdf"

    with pikepdf.new() as pdf:
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica"),
            )
        )
        inner_form = pdf.make_indirect(
            pikepdf.Stream(
                pdf,
                b"BT /F1 12 Tf 1 0 0 1 4 10 Tm (NESTED-FORM-SECRET-999) Tj ET\n",
                Type=pikepdf.Name("/XObject"),
                Subtype=pikepdf.Name("/Form"),
                BBox=pikepdf.Array([0, 0, 280, 30]),
                Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
            )
        )
        outer_form = pdf.make_indirect(
            pikepdf.Stream(
                pdf,
                b"q /FmInner Do Q\n",
                Type=pikepdf.Name("/XObject"),
                Subtype=pikepdf.Name("/Form"),
                BBox=pikepdf.Array([0, 0, 280, 30]),
                Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(FmInner=inner_form)),
            )
        )

        for label, y_pos in (("PAGE1-SAFE", 580), ("PAGE2-SAFE", 340)):
            stream = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    (
                        f"BT /F1 12 Tf 72 720 Td ({label}) Tj ET\n"
                        f"q 1 0 0 1 72 {y_pos} cm /FmOuter Do Q\n"
                    ).encode("latin-1"),
                )
            )
            page_dict = pikepdf.Dictionary(
                Type=pikepdf.Name("/Page"),
                MediaBox=pikepdf.Array([0, 0, 612, 792]),
                Resources=pikepdf.Dictionary(
                    Font=pikepdf.Dictionary(F1=font),
                    XObject=pikepdf.Dictionary(FmOuter=outer_form),
                ),
                Contents=stream,
            )
            pdf.pages.append(pikepdf.Page(page_dict))

        pdf.save(str(src_pdf))

    # Page 1 target visual box corresponds to y_pos=580..610 in PDF space -> y0=182..212 in visual top-left
    target_box = [70.0, 178.0, 354.0, 212.0]
    req = RedactionRequest(
        document_id="doc-nested-form",
        revision_id="rev-1",
        revision_no=1,
        revision_status="LOCKED",
        regions=[
            RedactionRegionInput(
                region_id="reg-nested-p1",
                page_number=1,
                visual_rects=[target_box],
                status="ACCEPTED",
            )
        ],
    )
    report = redact_pdf(input_pdf=src_pdf, output_pdf=out_pdf, request=req)
    assert report.decoupling["cloned_form_xobjects"] == 2

    _assert_passes_ver01_and_ver03(
        out_pdf,
        [RedactionTarget(region_id="reg-nested-p1", page_number=1, rect=VisualRect(*target_box))],
    )

    doc = pymupdf.open(str(out_pdf))
    try:
        p1_text = doc[0].get_text("text")
        p2_text = doc[1].get_text("text")
        assert "PAGE1-SAFE" in p1_text
        assert "NESTED-FORM-SECRET-999" not in p1_text
        assert "PAGE2-SAFE" in p2_text
        assert "NESTED-FORM-SECRET-999" in p2_text
    finally:
        doc.close()


class TestPr48ReviewBlockingRegressions:
    """Targeted regression suite for all PR #48 blocking & important review findings."""

    def test_stream_objects_with_forbidden_keys_preserve_streams_after_sanitization(
        self, tmp_path: Path
    ):
        """Image, Form, Pattern, and Font/ToUnicode streams with forbidden keys keep stream bytes intact."""
        in_pdf = tmp_path / "streams_forbidden_keys.pdf"
        out_pdf = tmp_path / "streams_forbidden_keys_out.pdf"

        rgb_arr = np.full((40, 80, 3), (210, 65, 35), dtype=np.uint8)
        tounicode_cmap = (
            b"/CIDInit /ProcSet findresource begin\n"
            b"12 dict begin\nbegincmap\n"
            b"/CMapName /Custom-UTF16 def\n/CMapType 2 def\n"
            b"1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
            b"1 beginbfchar\n<41> <0041>\nendbfchar\n"
            b"endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n"
        )

        with pikepdf.new() as pdf:
            page = pdf.add_blank_page(page_size=(500, 500))
            xmp_meta = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    b"<x:xmpmeta>STREAM_METADATA_SECRET</x:xmpmeta>",
                    Type=pikepdf.Name("/Metadata"),
                    Subtype=pikepdf.Name("/XML"),
                )
            )

            # 1. Image XObject stream carrying /Metadata, /PieceInfo, /Alternates, /StructParents, and #2F key
            alt_img = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    zlib.compress(np.zeros((10, 10, 3), dtype=np.uint8).tobytes()),
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Image"),
                    Width=10,
                    Height=10,
                    ColorSpace=pikepdf.Name("/DeviceRGB"),
                    BitsPerComponent=8,
                    Filter=pikepdf.Name("/FlateDecode"),
                )
            )
            img_stream = pikepdf.Stream(
                pdf,
                zlib.compress(rgb_arr.tobytes()),
                Type=pikepdf.Name("/XObject"),
                Subtype=pikepdf.Name("/Image"),
                Width=80,
                Height=40,
                ColorSpace=pikepdf.Name("/DeviceRGB"),
                BitsPerComponent=8,
                Filter=pikepdf.Name("/FlateDecode"),
                Metadata=xmp_meta,
                PieceInfo=pikepdf.Dictionary(Private="IMG_PIECEINFO_SECRET"),
                Alternates=pikepdf.Array([pikepdf.Dictionary(Image=alt_img)]),
                StructParents=4,
            )
            img_stream.stream_dict[pikepdf.Name("/Custom/Slash")] = pikepdf.Dictionary(
                JS="app.alert('IMG_SLASH_SECRET')"
            )
            img_ind = pdf.make_indirect(img_stream)

            # 2. Font with /ToUnicode stream carrying /Metadata & /PieceInfo
            cmap_stream = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    tounicode_cmap,
                    Metadata=xmp_meta,
                    PieceInfo=pikepdf.Dictionary(Private="FONT_CMAP_SECRET"),
                )
            )
            font = pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                    ToUnicode=cmap_stream,
                )
            )

            # 3. Form XObject stream carrying /Metadata, /PieceInfo, /StructParents, and inline /Resources hazard
            form_ind = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    b"BT /F1 12 Tf 20 350 Td (FORM_STREAM_SURVIVED_OK) Tj ET\n",
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Form"),
                    BBox=pikepdf.Array([0, 0, 400, 450]),
                    Metadata=xmp_meta,
                    PieceInfo=pikepdf.Dictionary(Private="FORM_PIECEINFO_SECRET"),
                    StructParents=7,
                    Resources=pikepdf.Dictionary(
                        Font=pikepdf.Dictionary(F1=font),
                        PieceInfo=pikepdf.Dictionary(Private="INLINE_RES_SECRET"),
                    ),
                )
            )

            # 4. Tiling Pattern (/PatternType 1) stream carrying /Metadata, /PieceInfo, and inline /Resources hazard
            pat_ind = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    b"0.1 0.7 0.2 rg 0 0 10 10 re f\n",
                    Type=pikepdf.Name("/Pattern"),
                    PatternType=1,
                    PaintType=1,
                    TilingType=1,
                    BBox=pikepdf.Array([0, 0, 10, 10]),
                    XStep=10,
                    YStep=10,
                    Metadata=xmp_meta,
                    PieceInfo=pikepdf.Dictionary(Private="PAT_PIECEINFO_SECRET"),
                    Resources=pikepdf.Dictionary(
                        PieceInfo=pikepdf.Dictionary(Private="PAT_RES_SECRET"),
                    ),
                )
            )

            page.obj["/Resources"] = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(F1=font),
                XObject=pikepdf.Dictionary(Im0=img_ind, Fm0=form_ind),
                Pattern=pikepdf.Dictionary(Pat0=pat_ind),
            )
            page.obj["/Contents"] = pdf.make_stream(
                b"q 80 0 0 40 40 400 cm /Im0 Do Q\n"
                b"/Fm0 Do\n"
                b"/Pattern cs /Pat0 scn 40 200 50 50 re f\n"
                b"BT /F1 12 Tf 40 120 Td (A) Tj ET\n"
            )
            pdf.save(str(in_pdf))

        redact_pdf(
            input_pdf=in_pdf,
            output_pdf=out_pdf,
            request=RedactionRequest(
                document_id="doc-stream-preserve",
                revision_id="rev-1",
                revision_no=1,
                revision_status="LOCKED",
                regions=[],
            ),
        )

        _assert_passes_ver01_and_ver03(out_pdf, [])
        raw_out = out_pdf.read_bytes()
        assert b"IMG_PIECEINFO_SECRET" not in raw_out
        assert b"FORM_PIECEINFO_SECRET" not in raw_out
        assert b"PAT_PIECEINFO_SECRET" not in raw_out
        assert b"FONT_CMAP_SECRET" not in raw_out
        assert b"IMG_SLASH_SECRET" not in raw_out

        # Verify Image, Form, Pattern, and Font ToUnicode streams are ALL intact streams
        d_out = pymupdf.open(str(out_pdf))
        try:
            assert "FORM_STREAM_SURVIVED_OK" in d_out[0].get_text("text")
            imgs = d_out[0].get_images(full=True)
            assert len(imgs) == 1
            pix = pymupdf.Pixmap(d_out, imgs[0][0])
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            assert (pix.width, pix.height) == (80, 40)
            assert np.all(arr[:, :, 0] == 210) and np.all(arr[:, :, 1] == 65)
        finally:
            d_out.close()

        with pikepdf.open(str(out_pdf)) as p_out:
            p0_res = p_out.pages[0].obj["/Resources"]
            pat_obj = p0_res["/Pattern"]["/Pat0"]
            assert isinstance(pat_obj, pikepdf.Stream)
            assert b"re f" in bytes(pat_obj.read_bytes())
            assert "/PieceInfo" not in pat_obj.stream_dict
            assert "/Metadata" not in pat_obj.stream_dict
            cmap_obj = p0_res["/Font"]["/F1"]["/ToUnicode"]
            assert isinstance(cmap_obj, pikepdf.Stream)
            assert b"beginbfchar" in bytes(cmap_obj.read_bytes())

    def test_shared_form_xobject_inheriting_resources_with_per_page_ocg_visibility(
        self, tmp_path: Path
    ):
        """Shared Form XObject omitting /Resources keeps Page 1 visible OCG and strips Page 2 hidden OCG."""
        in_pdf = tmp_path / "shared_form_ocg_inherit.pdf"
        out_pdf = tmp_path / "shared_form_ocg_inherit_out.pdf"

        with pikepdf.new() as pdf:
            ocg_on = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name="VisLayer"))
            ocg_off = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name="HidLayer"))
            pdf.Root["/OCProperties"] = pikepdf.Dictionary(
                OCGs=pikepdf.Array([ocg_on, ocg_off]),
                D=pikepdf.Dictionary(
                    BaseState=pikepdf.Name("/ON"),
                    ON=pikepdf.Array([ocg_on]),
                    OFF=pikepdf.Array([ocg_off]),
                ),
            )
            font = pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                )
            )
            # Nested child Form ALSO omitting /Resources (inherits /P1 & /F1 two levels up from Page!)
            nested_child_form = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    b"/OC /P1 BDC BT /F1 12 Tf 40 300 Td (NESTED_INHERITED_OCG_TOKEN) Tj ET EMC\n",
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Form"),
                    BBox=pikepdf.Array([0, 0, 400, 400]),
                )
            )
            # Outer shared Form omitting /Resources completely (inherits /P1, /F1, and /FmChild from Page!)
            shared_form = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    b"/OC /P1 BDC BT /F1 12 Tf 40 360 Td (SHARED_FORM_OCG_TOKEN) Tj ET EMC\n"
                    b"/FmChild Do\n",
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Form"),
                    BBox=pikepdf.Array([0, 0, 400, 400]),
                )
            )

            p1 = pdf.add_blank_page(page_size=(500, 500))
            p1.obj["/Resources"] = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(F1=font),
                Properties=pikepdf.Dictionary(P1=ocg_on),
                XObject=pikepdf.Dictionary(FmShared=shared_form, FmChild=nested_child_form),
            )
            p1.obj["/Contents"] = pdf.make_stream(
                b"BT /F1 12 Tf 40 440 Td (P1_REDACT_ME) Tj ET\n/FmShared Do\n"
            )

            p2 = pdf.add_blank_page(page_size=(500, 500))
            p2.obj["/Resources"] = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(F1=font),
                Properties=pikepdf.Dictionary(P1=ocg_off),
                XObject=pikepdf.Dictionary(FmShared=shared_form, FmChild=nested_child_form),
            )
            p2.obj["/Contents"] = pdf.make_stream(
                b"BT /F1 12 Tf 40 440 Td (P2_SAFE_HEADER) Tj ET\n/FmShared Do\n"
            )
            pdf.save(str(in_pdf))

        d_in = pymupdf.open(str(in_pdf))
        r_p1 = d_in[0].search_for("P1_REDACT_ME")[0]
        d_in.close()

        target_rect = VisualRect(r_p1.x0, r_p1.y0, r_p1.x1, r_p1.y1)
        redact_pdf(
            input_pdf=in_pdf,
            output_pdf=out_pdf,
            request=RedactionRequest(
                document_id="doc-shared-form-ocg",
                revision_id="rev-1",
                revision_no=1,
                revision_status="LOCKED",
                regions=[
                    RedactionRegionInput(
                        region_id="reg-p1",
                        page_number=1,
                        visual_rects=[list(target_rect.as_tuple())],
                        status="ACCEPTED",
                    )
                ],
            ),
        )

        d_out = pymupdf.open(str(out_pdf))
        try:
            p1_txt = d_out[0].get_text("text")
            p2_txt = d_out[1].get_text("text")
            assert "P1_REDACT_ME" not in p1_txt
            assert "SHARED_FORM_OCG_TOKEN" in p1_txt
            assert "NESTED_INHERITED_OCG_TOKEN" in p1_txt
            assert "P2_SAFE_HEADER" in p2_txt
            assert "SHARED_FORM_OCG_TOKEN" not in p2_txt
            assert "NESTED_INHERITED_OCG_TOKEN" not in p2_txt
        finally:
            d_out.close()

        _assert_passes_ver01_and_ver03(
            out_pdf,
            [RedactionTarget(region_id="reg-p1", page_number=1, rect=target_rect)],
        )

    def test_smask_and_explicit_mask_redacted_and_verified_by_ver02(self, tmp_path: Path):
        """Redacting images with /SMask and explicit /Mask wipes target mask pixels (VER-02 == PASS)."""
        # Part 1: Full end-to-end redact_pdf on shared multi-page PDF with /SMask AND explicit 1-bit /Mask
        in_pdf = tmp_path / "smask_and_mask.pdf"
        out_pdf = tmp_path / "smask_and_mask_out.pdf"

        rgb = Image.new("RGB", (400, 200), color=(25, 130, 215))
        smask_img = Image.new("L", (400, 200), color=255)
        sdraw = ImageDraw.Draw(smask_img)
        sdraw.rectangle([8, 8, 35, 35], fill=110)  # Preserved outside region
        for x in range(60, 240, 10):
            sdraw.line([(x, 80), (x, 140)], fill=15, width=3)  # Target alpha silhouette

        mask_img = Image.new("1", (400, 200), color=1)
        mdraw = ImageDraw.Draw(mask_img)
        mdraw.rectangle([8, 8, 35, 35], fill=0)  # Preserved outside region
        for x in range(60, 240, 10):
            mdraw.line([(x, 80), (x, 140)], fill=0, width=3)  # Target 1-bit mask silhouette

        with pikepdf.new() as pdf:
            sm_stream = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    zlib.compress(smask_img.tobytes()),
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Image"),
                    Width=400,
                    Height=200,
                    ColorSpace=pikepdf.Name("/DeviceGray"),
                    BitsPerComponent=8,
                    Filter=pikepdf.Name("/FlateDecode"),
                )
            )
            im_smask = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    zlib.compress(rgb.tobytes()),
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Image"),
                    Width=400,
                    Height=200,
                    ColorSpace=pikepdf.Name("/DeviceRGB"),
                    BitsPerComponent=8,
                    Filter=pikepdf.Name("/FlateDecode"),
                    SMask=sm_stream,
                )
            )
            mk_stream = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    zlib.compress(mask_img.tobytes()),
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Image"),
                    Width=400,
                    Height=200,
                    ImageMask=True,
                    BitsPerComponent=1,
                    Filter=pikepdf.Name("/FlateDecode"),
                )
            )
            im_mask = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    zlib.compress(rgb.tobytes()),
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Image"),
                    Width=400,
                    Height=200,
                    ColorSpace=pikepdf.Name("/DeviceRGB"),
                    BitsPerComponent=8,
                    Filter=pikepdf.Name("/FlateDecode"),
                    Mask=mk_stream,
                )
            )

            for _ in range(2):
                pg = pdf.add_blank_page(page_size=(612.0, 792.0))
                pg.obj["/Resources"] = pikepdf.Dictionary(
                    XObject=pikepdf.Dictionary(ImSm=im_smask, ImMk=im_mask)
                )
                pg.obj["/Contents"] = pdf.make_stream(
                    b"q 400 0 0 200 50 450 cm /ImSm Do Q\n"
                    b"q 400 0 0 200 50 150 cm /ImMk Do Q\n"
                )
            pdf.save(str(in_pdf))

        t_smask = RedactionTarget(
            region_id="r-smask",
            page_number=1,
            rect=VisualRect(100.0, 212.0, 300.0, 292.0),
        )
        t_mask = RedactionTarget(
            region_id="r-mask",
            page_number=1,
            rect=VisualRect(100.0, 512.0, 300.0, 592.0),
        )
        redact_pdf(
            input_pdf=in_pdf,
            output_pdf=out_pdf,
            request=RedactionRequest(
                document_id="doc-masks-e2e",
                revision_id="rev-1",
                revision_no=1,
                revision_status="LOCKED",
                regions=[
                    RedactionRegionInput(
                        region_id="r-smask",
                        page_number=1,
                        visual_rects=[list(t_smask.rect.as_tuple())],
                        status="ACCEPTED",
                    ),
                    RedactionRegionInput(
                        region_id="r-mask",
                        page_number=1,
                        visual_rects=[list(t_mask.rect.as_tuple())],
                        status="ACCEPTED",
                    ),
                ],
            ),
        )

        ver02_e2e = verify_image_redaction(out_pdf, [t_smask, t_mask])
        assert ver02_e2e.status == "PASS", f"VER-02 failed: {ver02_e2e.findings}"
        _assert_passes_ver01_and_ver03(out_pdf, [t_smask, t_mask])

        # Unredacted Page 2 must still fail VER-02 on those exact coordinates (proving decoupling!)
        ver02_p2 = verify_image_redaction(
            out_pdf,
            [
                RedactionTarget(region_id="p2-sm", page_number=2, rect=t_smask.rect),
                RedactionTarget(region_id="p2-mk", page_number=2, rect=t_mask.rect),
            ],
        )
        assert ver02_p2.status == "FAIL"

        # Part 2: Direct mask-projection test when base RGB was already uniform (0,0,0) and
        # attached /SMask + explicit 1-bit /Mask remain dirty (exercising _redact_page_image_masks directly)
        dirty_pdf = tmp_path / "dirty_both_masks.pdf"
        clean_pdf = tmp_path / "clean_both_masks.pdf"
        black_rgb = Image.new("RGB", (400, 200), color=(0, 0, 0))
        with pikepdf.new() as pdf2:
            pg = pdf2.add_blank_page(page_size=(612.0, 792.0))
            sm2 = pdf2.make_indirect(
                pikepdf.Stream(
                    pdf2,
                    zlib.compress(smask_img.tobytes()),
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Image"),
                    Width=400,
                    Height=200,
                    ColorSpace=pikepdf.Name("/DeviceGray"),
                    BitsPerComponent=8,
                    Filter=pikepdf.Name("/FlateDecode"),
                )
            )
            mk2 = pdf2.make_indirect(
                pikepdf.Stream(
                    pdf2,
                    zlib.compress(mask_img.tobytes()),
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Image"),
                    Width=400,
                    Height=200,
                    ImageMask=True,
                    BitsPerComponent=1,
                    Filter=pikepdf.Name("/FlateDecode"),
                )
            )
            im_sm2 = pdf2.make_indirect(
                pikepdf.Stream(
                    pdf2,
                    zlib.compress(black_rgb.tobytes()),
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Image"),
                    Width=400,
                    Height=200,
                    ColorSpace=pikepdf.Name("/DeviceRGB"),
                    BitsPerComponent=8,
                    Filter=pikepdf.Name("/FlateDecode"),
                    SMask=sm2,
                )
            )
            im_mk2 = pdf2.make_indirect(
                pikepdf.Stream(
                    pdf2,
                    zlib.compress(black_rgb.tobytes()),
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Image"),
                    Width=400,
                    Height=200,
                    ColorSpace=pikepdf.Name("/DeviceRGB"),
                    BitsPerComponent=8,
                    Filter=pikepdf.Name("/FlateDecode"),
                    Mask=mk2,
                )
            )
            pg.obj["/Resources"] = pikepdf.Dictionary(
                XObject=pikepdf.Dictionary(ImSm=im_sm2, ImMk=im_mk2)
            )
            pg.obj["/Contents"] = pdf2.make_stream(
                b"q 400 0 0 200 50 450 cm /ImSm Do Q\n"
                b"q 0 0 0 rg 100 500 200 80 re f Q\n"
                b"q 400 0 0 200 50 150 cm /ImMk Do Q\n"
                b"q 0 0 0 rg 100 200 200 80 re f Q\n"
            )
            pdf2.save(str(dirty_pdf))

        pre_res = verify_image_redaction(dirty_pdf, [t_smask, t_mask])
        assert pre_res.status == "FAIL"
        pre_cats = {f.category for f in pre_res.findings}
        assert "SMASK_UNREDACTED_PIXELS" in pre_cats
        assert "MASK_UNREDACTED_PIXELS" in pre_cats

        d_fix = pymupdf.open(str(dirty_pdf))
        try:
            _redact_page_image_masks(
                d_fix,
                d_fix[0],
                boxes=[
                    ValidatedRedactionBox(1, t_smask.rect, ("r-smask",), "auto", False),
                    ValidatedRedactionBox(1, t_mask.rect, ("r-mask",), "auto", False),
                ],
                rotation_deg=0,
                user_unit=1.0,
                protected_masks=set(),
                claimed_mask_owners={},
                budget=_CloneBudget(32),
                stats=DecouplingStats(),
                max_form_depth=10,
                max_pdf_object_depth=64,
            )
            d_fix.save(str(clean_pdf), garbage=4, deflate=True, clean=True)
        finally:
            d_fix.close()

        post_res = verify_image_redaction(clean_pdf, [t_smask, t_mask])
        assert post_res.status == "PASS", f"Direct mask wipe failed VER-02: {post_res.findings}"
        assert post_res.metadata["smasks_checked"] >= 1
        assert post_res.metadata["masks_checked"] >= 1

    def test_catalog_font_and_non_resources_maps_scrubbed_strictly_passing_ver03(
        self, tmp_path: Path
    ):
        """/Catalog/Font << /ActualText (LEAK) /JS (...) >> is scrubbed while /Resources/Font stays intact."""
        in_pdf = tmp_path / "catalog_font_leak.pdf"
        out_pdf = tmp_path / "catalog_font_leak_out.pdf"

        with pikepdf.new() as pdf:
            page = pdf.add_blank_page(page_size=(400, 400))
            real_font = pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                )
            )
            # Legitimate indirect /Resources with /Font keyed by /E and /AP
            page.obj["/Resources"] = pdf.make_indirect(
                pikepdf.Dictionary(
                    Font=pikepdf.Dictionary(E=real_font, AP=real_font),
                )
            )
            page.obj["/Contents"] = pdf.make_stream(
                b"BT /E 12 Tf 40 300 Td (SAFE_TEXT_IN_FONT_E) Tj ET\n"
            )

            # Adversarial non-/Resources /Font, /XObject, and /Properties under /Catalog and /Page
            pdf.Root["/Font"] = pikepdf.Dictionary(
                ActualText="CATALOG_FONT_ACTUALTEXT_LEAK",
                JS="app.alert(1)",
            )
            pdf.Root["/Properties"] = pdf.make_indirect(
                pikepdf.Dictionary(
                    Alt="CATALOG_PROPS_ALT_LEAK",
                    OpenAction=pikepdf.Dictionary(S=pikepdf.Name("/JavaScript"), JS="evil()"),
                )
            )
            page.obj["/XObject"] = pikepdf.Dictionary(
                URI="https://evil.invalid/exfil",
                PieceInfo=pikepdf.Dictionary(Private="PAGE_XOBJ_LEAK"),
            )
            pdf.save(str(in_pdf))

        # Pre-redaction VER-03 must detect the Catalog/Font & Page/XObject leaks
        pre_ver03 = verify_pdf_structure(in_pdf)
        assert pre_ver03.status == "FAIL"

        redact_pdf(
            input_pdf=in_pdf,
            output_pdf=out_pdf,
            request=RedactionRequest(
                document_id="doc-cat-font",
                revision_id="rev-1",
                revision_no=1,
                revision_status="LOCKED",
                regions=[],
            ),
        )

        _assert_passes_ver01_and_ver03(out_pdf, [])
        raw_out = out_pdf.read_bytes()
        assert b"CATALOG_FONT_ACTUALTEXT_LEAK" not in raw_out
        assert b"CATALOG_PROPS_ALT_LEAK" not in raw_out
        assert b"PAGE_XOBJ_LEAK" not in raw_out

        d_out = pymupdf.open(str(out_pdf))
        try:
            assert "SAFE_TEXT_IN_FONT_E" in d_out[0].get_text("text")
        finally:
            d_out.close()

    def test_tiling_pattern_ocg_inline_configs_split_inline_oc_and_slash_escaped_names(
        self, tmp_path: Path
    ):
        """Closes Tiling Pattern OCG, inline /Configs, split inline /OC BDC, and #2F resource bypasses."""
        # 1. Inline dictionary inside /OCProperties/Configs fails closed with UNSUPPORTED_OCG_STRUCTURE
        in_cfg = tmp_path / "inline_configs.pdf"
        with pikepdf.new() as p_cfg:
            p_cfg.add_blank_page(page_size=(300, 300))
            ocg1 = p_cfg.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name="L1"))
            p_cfg.Root["/OCProperties"] = pikepdf.Dictionary(
                OCGs=pikepdf.Array([ocg1]),
                D=pikepdf.Dictionary(ON=pikepdf.Array([ocg1])),
                Configs=pikepdf.Array([pikepdf.Dictionary(Name="AltConfig", ON=pikepdf.Array([ocg1]))]),
            )
            p_cfg.save(str(in_cfg))

        with pytest.raises(UnsupportedPdfStructureError) as exc_cfg:
            redact_pdf(
                input_pdf=in_cfg,
                output_pdf=tmp_path / "inline_configs_out.pdf",
                request=RedactionRequest(
                    document_id="doc-cfg",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[],
                ),
            )
        assert exc_cfg.value.error_code == "UNSUPPORTED_OCG_STRUCTURE"

        # 2. Tiling Pattern OCG + split-stream inline `/OC << ... >> BDC` + `#2F`-escaped resource names
        in_all = tmp_path / "pattern_split_slash.pdf"
        out_all = tmp_path / "pattern_split_slash_out.pdf"
        with pikepdf.new() as pdf:
            page = pdf.add_blank_page(page_size=(500, 500))
            ocg_on = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name="On"))
            ocg_off = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name="Off"))
            pdf.Root["/OCProperties"] = pikepdf.Dictionary(
                OCGs=pikepdf.Array([ocg_on, ocg_off]),
                D=pikepdf.Dictionary(
                    BaseState=pikepdf.Name("/ON"),
                    ON=pikepdf.Array([ocg_on]),
                    OFF=pikepdf.Array([ocg_off]),
                ),
            )
            font = pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                )
            )

            # Tiling pattern with hidden OCG block + visible OCG block + #2F property name
            pat_props = pikepdf.Dictionary()
            pat_props[pikepdf.Name("/P/Hid")] = ocg_off
            pat_props[pikepdf.Name("/P/Vis")] = ocg_on
            tiling = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    b"/OC /P#2FHid BDC BT /F1 10 Tf 2 2 Td (PATTERN_OCG_HIDDEN_LEAK) Tj ET EMC\n"
                    b"/OC /P#2FVis BDC 0 0 8 8 re f EMC\n",
                    Type=pikepdf.Name("/Pattern"),
                    PatternType=1,
                    PaintType=1,
                    TilingType=1,
                    BBox=pikepdf.Array([0, 0, 20, 20]),
                    XStep=20,
                    YStep=20,
                    Resources=pikepdf.Dictionary(
                        Font=pikepdf.Dictionary(F1=font),
                        Properties=pat_props,
                    ),
                )
            )

            # Form XObject referenced via `#2F`-escaped name `/Fm#2F1` invoked twice on same page!
            slash_form = pdf.make_indirect(
                pikepdf.Stream(
                    pdf,
                    b"BT /F1 12 Tf 4 10 Td (SLASH_FORM_CONTENT) Tj ET\n",
                    Type=pikepdf.Name("/XObject"),
                    Subtype=pikepdf.Name("/Form"),
                    BBox=pikepdf.Array([0, 0, 250, 30]),
                    Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
                )
            )
            xobj_dict = pikepdf.Dictionary()
            xobj_dict[pikepdf.Name("/Fm/1")] = slash_form

            page.obj["/Resources"] = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(F1=font),
                XObject=xobj_dict,
                Pattern=pikepdf.Dictionary(Pat1=tiling),
            )

            # Split inline `/OC << /Type /OCMD /OCGs [ X 0 R ] >> BDC ... EMC` across two /Contents streams!
            off_objnum = ocg_off.objgen[0]
            s0 = pdf.make_stream(
                b"/Pattern cs /Pat1 scn 10 10 40 40 re f\n"
                b"q 1 0 0 1 40 420 cm /Fm#2F1 Do Q\n"
                b"q 1 0 0 1 40 320 cm /Fm#2F1 Do Q\n"
                + f"/OC << /Type /OCMD /OCGs [ {off_objnum} 0 R ] ".encode("latin-1")
            )
            s1 = pdf.make_stream(
                b">> BDC BT /F1 12 Tf 40 220 Td (SPLIT_INLINE_OC_HIDDEN_SECRET) Tj ET EMC\n"
            )
            page.obj["/Contents"] = pikepdf.Array([s0, s1])
            pdf.save(str(in_all))

        # First /Fm#2F1 placement is at PDF y=[420..450] on 500pt page -> visual top-left y=[50..80]
        target = VisualRect(40.0, 50.0, 240.0, 80.0)
        redact_pdf(
            input_pdf=in_all,
            output_pdf=out_all,
            request=RedactionRequest(
                document_id="doc-pat-split-slash",
                revision_id="rev-1",
                revision_no=1,
                revision_status="LOCKED",
                regions=[
                    RedactionRegionInput(
                        region_id="r-slash",
                        page_number=1,
                        visual_rects=[list(target.as_tuple())],
                        status="ACCEPTED",
                    )
                ],
            ),
        )

        _assert_passes_ver01_and_ver03(
            out_all,
            [RedactionTarget(region_id="r-slash", page_number=1, rect=target)],
        )
        raw_out = out_all.read_bytes()
        assert b"PATTERN_OCG_HIDDEN_LEAK" not in raw_out
        assert b"SPLIT_INLINE_OC_HIDDEN_SECRET" not in raw_out

        d_out = pymupdf.open(str(out_all))
        try:
            # First invocation of `/Fm#2F1` was redacted; second invocation survived via `#XX`-escaped clone!
            assert "SLASH_FORM_CONTENT" in d_out[0].get_text("text")
        finally:
            d_out.close()

    def test_basefont_bitstream_passes_clean_eof_check(self, tmp_path: Path):
        """Tokens like `/BaseFont /Bitstream` must never latch `in_stream` during EOF verification."""
        in_pdf = tmp_path / "bitstream_font.pdf"
        out_pdf = tmp_path / "bitstream_font_out.pdf"

        with pikepdf.new() as pdf:
            page = pdf.add_blank_page(page_size=(400, 300))
            bitstream_font = pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Bitstream"),
                )
            )
            page.obj["/Resources"] = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(F1=bitstream_font)
            )
            page.obj["/Contents"] = pdf.make_stream(
                b"BT /F1 12 Tf 40 200 Td (BITSTREAM_SAFE_LINE) Tj ET\n"
            )
            pdf.save(str(in_pdf))

        # Also test direct _stream_hash_and_check_clean_eof on raw uncompressed `/BaseFont /Bitstream\n` line
        raw_probe = tmp_path / "raw_bitstream_probe.pdf"
        raw_bytes = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<<\n  /Type /Font\n  /Subtype /Type1\n  /BaseFont /Bitstream\n>>\nendobj\n"
            b"2 0 obj\n<< /Note (>>\nstream\n%%EOF\n) >>\nendobj\n"
            b"trailer\n<< /Size 3 >>\nstartxref\n9\n%%EOF\n"
        )
        raw_probe.write_bytes(raw_bytes)
        sha_hex, sz, eofs = _stream_hash_and_check_clean_eof(raw_probe)
        assert eofs == 1
        assert sz == len(raw_bytes)
        assert sha_hex == hashlib.sha256(raw_bytes).hexdigest()

        rep = redact_pdf(
            input_pdf=in_pdf,
            output_pdf=out_pdf,
            request=RedactionRequest(
                document_id="doc-bitstream",
                revision_id="rev-1",
                revision_no=1,
                revision_status="LOCKED",
                regions=[],
            ),
        )
        assert rep.eof_count == 1
        _assert_passes_ver01_and_ver03(out_pdf, [])
