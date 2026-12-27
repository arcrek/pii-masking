"""Comprehensive tests for destructive PDF redaction (RED-01..07), VER-01/03, and DATA-04."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List
from unittest import mock

import numpy as np
import pdfplumber
import pikepdf
import pymupdf
import pytest
from PIL import Image
from pydantic import ValidationError

from app.contracts.api import LockedRevisionDTO, ReviewPageDTO, ReviewRegionDTO
from app.contracts.geometry import VisualRect
from app.redaction import (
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
