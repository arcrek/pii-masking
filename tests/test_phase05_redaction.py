"""Comprehensive tests for destructive PDF redaction (RED-01..07) and 40/40 DATA-04 coverage."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

import numpy as np
from PIL import Image
import pymupdf
import pytest

from app.redaction import (
    PageDimensionContract,
    RedactionError,
    RedactionRegionInput,
    RedactionRequest,
    RedactionSettings,
    RedactionValidationError,
    UnsupportedPdfStructureError,
    ValidatedRedactionBox,
    merge_and_pad_page_boxes,
    redact_pdf,
    validate_redaction_plan,
)
from app.contracts.geometry import VisualRect


def _make_png_bytes(width: int, height: int, rgb: tuple[int, ...]) -> bytes:
    mode = "RGBA" if len(rgb) == 4 else "RGB"
    img = Image.new(mode, (width, height), rgb)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _sample_text_for_visual_rect(page: pymupdf.Page, vis_rect: List[float]) -> str:
    """Return text intersecting a visual top-left CropBox rect via derotation_matrix."""
    rect = pymupdf.Rect(*vis_rect) * page.derotation_matrix
    words = page.get_text("words") or []
    hits = [w[4] for w in words if pymupdf.Rect(w[:4]).intersects(rect)]
    return " ".join(hits)


class TestRed01AndRed02Validation:
    """RED-01 snapshot/bounds validation and RED-02 safe merge + padding."""

    def test_rejects_unlocked_proposed_out_of_bounds_and_immutable_source(self, tmp_path: Path):
        in_pdf = tmp_path / "source.pdf"
        doc = pymupdf.open()
        doc.new_page(width=400, height=600).insert_text((50, 80), "TOP SECRET 123456")
        doc.save(str(in_pdf))
        doc.close()

        dims = {1: (400.0, 600.0)}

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

        with pytest.raises(RedactionValidationError, match="PAGE_DIMENSION_MISMATCH"):
            validate_redaction_plan(
                RedactionRequest(
                    document_id="doc-1",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    page_contracts={
                        1: PageDimensionContract(page_number=1, visual_width=595.0, visual_height=842.0)
                    },
                    regions=[],
                ),
                page_visual_dimensions=dims,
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

    def test_padding_clamps_to_cropbox_and_merges_only_same_line(self):
        settings = RedactionSettings(pad_x_pt=2.0, pad_y_pt=1.0, same_line_horizontal_gap_pt=3.0)
        boxes = [
            # Line 1 left token near top-left corner (clamps x0/y0 >= 0)
            ValidatedRedactionBox(
                page_number=1,
                visual_rect=VisualRect(0.5, 0.4, 40.0, 12.4),
                source_region_ids=("r1",),
                provenance="auto",
                requires_touched_line_art=False,
            ),
            # Line 1 right token within horizontal gap -> should merge with r1
            ValidatedRedactionBox(
                page_number=1,
                visual_rect=VisualRect(43.0, 0.5, 90.0, 12.5),
                source_region_ids=("r2",),
                provenance="manual",
                requires_touched_line_art=True,
            ),
            # Line 2 directly below Line 1 (vertical gap after 1pt pad) -> MUST NOT merge vertically
            ValidatedRedactionBox(
                page_number=1,
                visual_rect=VisualRect(0.5, 16.0, 90.0, 28.0),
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
        assert merged[0].visual_rect.as_tuple() == (0.0, 0.0, 92.0, 13.5)
        assert merged[0].source_region_ids == ("r1", "r2")
        assert merged[0].provenance == "manual"
        assert merged[0].requires_touched_line_art is True
        assert merged[1].visual_rect.as_tuple() == (0.0, 15.0, 92.0, 29.0)


class TestRed03VectorTextAndRotatedCropBox:
    """RED-03 native text removal, straddling vector glyphs, and rotated CropBox geometry."""

    def test_native_text_rejected_region_preserved_and_non_zero_cropbox_rotated(self, tmp_path: Path):
        in_pdf = tmp_path / "rotated_crop.pdf"
        out_pdf = tmp_path / "rotated_crop_redacted.pdf"

        doc = pymupdf.open()
        page = doc.new_page(width=700, height=900)
        page.set_cropbox(pymupdf.Rect(50, 60, 645, 860))
        page.insert_text((110, 180), "SSN_SECRET_987654321", fontsize=12)
        page.insert_text((110, 225), "FALSE_POSITIVE_ID", fontsize=12)
        page.insert_text((110, 270), "PUBLIC_CONTRACT_CLAUSE", fontsize=12)
        page.set_rotation(270)

        vis_secret = page.search_for("SSN_SECRET_987654321")[0] * page.rotation_matrix
        vis_rejected = page.search_for("FALSE_POSITIVE_ID")[0] * page.rotation_matrix
        doc.save(str(in_pdf))
        doc.close()

        before_sha = hashlib.sha256(in_pdf.read_bytes()).hexdigest()
        req = RedactionRequest(
            document_id="doc-rot",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="reg-secret",
                    page_number=1,
                    visual_rects=[[vis_secret.x0, vis_secret.y0, vis_secret.x1, vis_secret.y1]],
                    status="ACCEPTED",
                    provenance="auto",
                ),
                RedactionRegionInput(
                    region_id="reg-rej",
                    page_number=1,
                    visual_rects=[[vis_rejected.x0, vis_rejected.y0, vis_rejected.x1, vis_rejected.y1]],
                    status="REJECTED",
                    provenance="auto",
                ),
            ],
        )

        report = redact_pdf(input_pdf=in_pdf, output_pdf=out_pdf, request=req)
        assert hashlib.sha256(in_pdf.read_bytes()).hexdigest() == before_sha
        assert report.eof_count == 1
        assert report.rejected_region_count == 1
        assert report.applied_box_count == 1

        out_doc = pymupdf.open(str(out_pdf))
        extracted = out_doc[0].get_text("text")
        assert "SSN_SECRET_987654321" not in extracted
        assert "FALSE_POSITIVE_ID" in extracted
        assert "PUBLIC_CONTRACT_CLAUSE" in extracted
        assert abs(out_doc[0].rect.width - 800.0) < 0.1
        assert abs(out_doc[0].rect.height - 595.0) < 0.1
        out_doc.close()

    def test_manual_signature_vector_paths_straddling_bbox_are_removed(self, tmp_path: Path):
        in_pdf = tmp_path / "vector_sig.pdf"
        out_pdf = tmp_path / "vector_sig_redacted.pdf"

        doc = pymupdf.open()
        page = doc.new_page(width=500, height=500)
        shape = page.new_shape()
        # Draw vector signature curve that slightly straddles the redaction box edge
        shape.draw_line(pymupdf.Point(95, 195), pymupdf.Point(215, 225))
        shape.draw_line(pymupdf.Point(105, 220), pymupdf.Point(205, 190))
        shape.finish(color=(0.0, 0.0, 0.8), width=2.0)
        # Keep safe vector line elsewhere on page
        shape.draw_line(pymupdf.Point(100, 350), pymupdf.Point(300, 350))
        shape.finish(color=(0.0, 0.5, 0.0), width=1.5)
        shape.commit()
        doc.save(str(in_pdf))
        doc.close()

        req = RedactionRequest(
            document_id="doc-vec",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="manual-sig",
                    page_number=1,
                    visual_rects=[[100.0, 192.0, 210.0, 222.0]],
                    status="MANUAL",
                    provenance="manual",
                )
            ],
        )
        redact_pdf(input_pdf=in_pdf, output_pdf=out_pdf, request=req)

        out_doc = pymupdf.open(str(out_pdf))
        remaining_blue = [
            d for d in out_doc[0].get_drawings() if d.get("color") and d["color"][2] > 0.5
        ]
        remaining_green = [
            d for d in out_doc[0].get_drawings() if d.get("color") and d["color"][1] > 0.3
        ]
        assert remaining_blue == [], f"Straddling vector signature strokes survived: {remaining_blue}"
        assert len(remaining_green) == 1
        out_doc.close()


class TestRed04XObjectDecouplingAndRasterOcr:
    """RED-04 shared Image XObject, /SMask, /Resources, same-page dual Do, Form XObjects, 3 Tr."""

    def test_decouples_shared_image_smask_and_same_page_duplicate_without_cross_corruption(
        self, tmp_path: Path
    ):
        in_pdf = tmp_path / "shared_assets.pdf"
        out_pdf = tmp_path / "shared_assets_redacted.pdf"

        # Bright orange semi-transparent image with alpha /SMask so shared mask decoupling is exercised
        img_bytes = _make_png_bytes(120, 60, (240, 120, 30, 200))
        doc = pymupdf.open()
        doc.new_page(width=600, height=800)
        doc.new_page(width=600, height=800)

        # Page 1 draws the same image twice; Page 2 shares the same Image XObject & /SMask
        img_xref = doc[0].insert_image((50, 50, 250, 150), stream=img_bytes)
        doc[0].insert_image((320, 50, 520, 150), xref=img_xref)
        doc[1].insert_image((50, 50, 250, 150), xref=img_xref)

        # Also add invisible 3 Tr OCR text on top of the first placement
        doc[0].insert_text((80, 105), "INVISIBLE_OCR_SECRET", fontsize=11, render_mode=3)
        doc[0].insert_text((350, 105), "INVISIBLE_OCR_KEEP", fontsize=11, render_mode=3)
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
        assert report.decoupling["cloned_image_xobjects"] >= 2
        assert report.decoupling["cloned_smasks"] >= 2

        out_doc = pymupdf.open(str(out_pdf))
        p0_text = out_doc[0].get_text("text")
        assert "INVISIBLE_OCR_SECRET" not in p0_text
        assert "INVISIBLE_OCR_KEEP" in p0_text

        # Render Page 1 & Page 2 at 72 DPI: Page 1 first box is black; second box + Page 2 stay orange!
        pix0 = out_doc[0].get_pixmap(dpi=72)
        arr0 = np.frombuffer(pix0.samples, dtype=np.uint8).reshape(pix0.height, pix0.width, pix0.n)
        redacted_center = arr0[95:105, 140:160, :3]
        kept_same_page = arr0[95:105, 410:430, :3]
        assert float(redacted_center.max()) < 15.0
        assert float(kept_same_page[:, :, 0].mean()) > 200.0

        pix1 = out_doc[1].get_pixmap(dpi=72)
        arr1 = np.frombuffer(pix1.samples, dtype=np.uint8).reshape(pix1.height, pix1.width, pix1.n)
        kept_page2 = arr1[95:105, 140:160, :3]
        assert float(kept_page2[:, :, 0].mean()) > 200.0
        out_doc.close()

    def test_shared_resources_dict_and_deep_form_xobject_fail_closed(self, tmp_path: Path):
        # 1. Shared Form XObject & shared /Resources dict across pages
        in_shared = tmp_path / "shared_form.pdf"
        out_shared = tmp_path / "shared_form_redacted.pdf"
        d = pymupdf.open()
        d.new_page(width=400, height=400)
        d.new_page(width=400, height=400)
        img_bytes = _make_png_bytes(60, 40, (20, 200, 40))
        d[0].insert_image((40, 40, 140, 100), stream=img_bytes)
        res_vt, res_vv = d.xref_get_key(d[0].xref, "Resources")
        assert res_vt == "xref"
        d.xref_set_key(d[1].xref, "Resources", res_vv)
        c0_vt, c0_vv = d.xref_get_key(d[0].xref, "Contents")
        d.xref_set_key(d[1].xref, "Contents", c0_vv)
        d.save(str(in_shared))
        d.close()

        req = RedactionRequest(
            document_id="doc-res",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="r-res",
                    page_number=1,
                    visual_rects=[[50.0, 50.0, 130.0, 90.0]],
                    status="ACCEPTED",
                )
            ],
        )
        rep = redact_pdf(input_pdf=in_shared, output_pdf=out_shared, request=req)
        assert rep.decoupling["cloned_resources_dicts"] >= 1
        d_out = pymupdf.open(str(out_shared))
        arr0 = np.frombuffer(d_out[0].get_pixmap(dpi=72).samples, dtype=np.uint8).reshape(400, 400, 3)
        arr1 = np.frombuffer(d_out[1].get_pixmap(dpi=72).samples, dtype=np.uint8).reshape(400, 400, 3)
        assert float(arr0[65:75, 85:95, :].max()) < 15.0
        assert float(arr1[65:75, 85:95, 1].mean()) > 160.0
        d_out.close()

        # 2. Nested Form XObject > 10 deep fails closed with UNSUPPORTED_PDF_STRUCTURE
        in_deep = tmp_path / "deep_forms.pdf"
        out_deep = tmp_path / "deep_forms_out.pdf"
        dd = pymupdf.open()
        p = dd.new_page(width=200, height=200)
        child_xref = dd.get_new_xref()
        dd.update_object(
            child_xref,
            "<< /Type /XObject /Subtype /Form /BBox [0 0 100 100] /Resources << >> >>",
        )
        dd.update_stream(child_xref, b"q Q", new=True)
        for level in range(11):
            parent_xref = dd.get_new_xref()
            dd.update_object(
                parent_xref,
                f"<< /Type /XObject /Subtype /Form /BBox [0 0 100 100] "
                f"/Resources << /XObject << /F{level} {child_xref} 0 R >> >> >>",
            )
            dd.update_stream(parent_xref, f"/F{level} Do".encode("ascii"), new=True)
            child_xref = parent_xref
        dd.xref_set_key(p.xref, "Resources", f"<< /XObject << /Ftop {child_xref} 0 R >> >>")
        dd.save(str(in_deep))
        dd.close()

        with pytest.raises(UnsupportedPdfStructureError) as exc_info:
            redact_pdf(
                input_pdf=in_deep,
                output_pdf=out_deep,
                request=RedactionRequest(
                    document_id="doc-deep",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[],
                ),
            )
        assert exc_info.value.error_code == "UNSUPPORTED_PDF_STRUCTURE"
        assert not out_deep.exists()

    def test_shared_form_xobject_image_and_shifted_3tr_straddle(self, tmp_path: Path):
        in_pdf = tmp_path / "shared_form_and_3tr.pdf"
        out_pdf = tmp_path / "shared_form_and_3tr_redacted.pdf"

        doc = pymupdf.open()
        doc.new_page(width=400, height=400)
        doc.new_page(width=400, height=400)

        img_xref = doc[0].insert_image((0, 0, 100, 50), stream=_make_png_bytes(60, 30, (255, 220, 40)))
        img_name = next(
            k for k in doc[0].get_images(full=True) if k[0] == img_xref
        )[7]
        # Clear page 0 content; put shared Form XObject containing text + image on both pages
        form_xref = doc.get_new_xref()
        doc.update_object(
            form_xref,
            f"<< /Type /XObject /Subtype /Form /BBox [0 0 220 120] "
            f"/Resources << /XObject << /{img_name} {img_xref} 0 R >> "
            f"/Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>",
        )
        doc.update_stream(
            form_xref,
            f"q 100 0 0 50 10 40 cm /{img_name} Do Q BT /F1 12 Tf 10 20 Td (FORM_SECRET_999) Tj ET".encode("ascii"),
            new=True,
        )
        for p_idx in (0, 1):
            doc.xref_set_key(doc[p_idx].xref, "Resources", f"<< /XObject << /FmShared {form_xref} 0 R >> >>")
            cx = doc.get_new_xref()
            doc.update_object(cx, "<< >>")
            doc.update_stream(cx, b"q 1 0 0 1 40 200 cm /FmShared Do Q", new=True)
            doc.xref_set_key(doc[p_idx].xref, "Contents", f"{cx} 0 R")

        # Add slightly shifted straddling 3 Tr invisible text + safe 3 Tr text on page 0
        doc[0].insert_text((40, 260), "SHIFTED_3TR_SECRET", fontsize=11, render_mode=3)
        doc[0].insert_text((40, 320), "SAFE_SEARCHABLE_3TR", fontsize=11, render_mode=3)
        doc.save(str(in_pdf))
        doc.close()

        inspect_doc = pymupdf.open(str(in_pdf))
        r_form = inspect_doc[0].search_for("FORM_SECRET_999")[0]
        r_3tr = inspect_doc[0].search_for("SHIFTED_3TR_SECRET")[0]
        inspect_doc.close()

        req = RedactionRequest(
            document_id="doc-fm",
            revision_id="rev-1",
            revision_no=1,
            revision_status="LOCKED",
            regions=[
                RedactionRegionInput(
                    region_id="r-form-text",
                    page_number=1,
                    visual_rects=[[r_form.x0, r_form.y0, r_form.x1, r_form.y1]],
                    status="ACCEPTED",
                ),
                RedactionRegionInput(
                    region_id="r-form-img",
                    page_number=1,
                    visual_rects=[[65.0, 118.0, 135.0, 152.0]],
                    status="ACCEPTED",
                ),
                RedactionRegionInput(
                    region_id="r-3tr-shifted",
                    page_number=1,
                    # Intentionally straddle inside left/right boundaries of 3 Tr string
                    visual_rects=[[r_3tr.x0 + 4.0, r_3tr.y0 + 1.0, r_3tr.x1 - 4.0, r_3tr.y1 - 1.0]],
                    status="ACCEPTED",
                ),
            ],
        )
        rep = redact_pdf(input_pdf=in_pdf, output_pdf=out_pdf, request=req)
        assert rep.decoupling["cloned_form_xobjects"] >= 1

        out_doc = pymupdf.open(str(out_pdf))
        p0_text = out_doc[0].get_text("text")
        p1_text = out_doc[1].get_text("text")
        assert "FORM_SECRET_999" not in p0_text
        assert "FORM_SECRET_999" in p1_text
        assert "SHIFTED_3TR_SECRET" not in p0_text
        assert not any(ch in p0_text for ch in ("3TR_SECRET", "SHIFTED_"))
        assert "SAFE_SEARCHABLE_3TR" in p0_text
        arr0 = np.frombuffer(out_doc[0].get_pixmap(dpi=72).samples, dtype=np.uint8).reshape(400, 400, 3)
        arr1 = np.frombuffer(out_doc[1].get_pixmap(dpi=72).samples, dtype=np.uint8).reshape(400, 400, 3)
        assert float(arr0[128:142, 85:115, :].max()) < 15.0
        assert float(arr1[128:142, 85:115, 0].mean()) > 220.0
        out_doc.close()


class TestRed05AndRed06Sanitization:
    """RED-05 hidden data, OCG stripping, XMP/Info purge, and RED-06 clean single-EOF save."""

    def test_strips_hidden_ocg_metadata_active_content_forms_and_incremental_eof(
        self, tmp_path: Path
    ):
        in_pdf = tmp_path / "adversarial_payload.pdf"
        out_pdf = tmp_path / "adversarial_cleaned.pdf"

        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        ocg_on = doc.add_ocg("VisibleLayer", on=True)
        ocg_off = doc.add_ocg("SecretHiddenLayer", on=False)

        page.insert_text((50, 70), "VISIBLE_NON_PII_HEADER", fontsize=11, oc=ocg_on)
        page.insert_text((50, 100), "REDACT_THIS_NAME", fontsize=11, oc=ocg_on)
        page.insert_text((50, 140), "HIDDEN_OCG_LEAK_KEY", fontsize=11, oc=ocg_off)

        # Annotations + Form Widget + Attachment + Metadata + Bookmarks
        page.add_text_annot((400, 100), "Secret reviewer comment")
        widget = pymupdf.Widget()
        widget.rect = pymupdf.Rect(50, 200, 250, 230)
        widget.field_name = "secret_ssn_field"
        widget.field_value = "123-45-6789"
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        page.add_widget(widget)

        doc.embfile_add("secret.txt", b"embedded-pii-payload")
        doc.set_metadata({"author": "Secret Author", "title": "Confidential", "keywords": "PII"})
        doc.set_xml_metadata(
            '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF/></x:xmpmeta><?xpacket end="w"?>'
        )
        doc.set_toc([[1, "Secret Outline PII", 1]])

        # Inject forbidden Catalog, Page, and inline marked-content stream keys
        cat = doc.pdf_catalog()
        doc.xref_set_key(cat, "PieceInfo", "<< /CustomApp << /Secret (value) >> >>")
        doc.xref_set_key(cat, "OpenAction", "<< /S /JavaScript /JS (app.alert('xss')) >>")
        doc.xref_set_key(cat, "AA", "<< /WC << /S /URI /URI (https://evil.invalid) >> >>")
        doc.xref_set_key(cat, "DSS", "<< /Certs [ ] >>")
        doc.xref_set_key(cat, "StructTreeRoot", "<< /Type /StructTreeRoot /Alt (hidden_alt) >>")
        doc.xref_set_key(cat, "Lang", "(vi-VN)")
        doc.xref_set_key(page.xref, "PieceInfo", "<< /App (secret) >>")

        # Inject inline BDC marked-content hidden /ActualText /Alt stream chunk
        mc_xref = doc.get_new_xref()
        doc.update_object(mc_xref, "<< >>")
        doc.update_stream(
            mc_xref,
            b"/Span << /ActualText (INLINE_ACTUALTEXT_SECRET) /Alt (ALT_SECRET) /E (E_SECRET) /Lang (en) >> BDC EMC",
            new=True,
        )
        c_refs = page.get_contents()
        doc.xref_set_key(
            page.xref,
            "Contents",
            "[ " + " ".join(f"{x} 0 R" for x in c_refs) + f" {mc_xref} 0 R ]",
        )

        # Save normally, then reopen and append incrementally to create >=2 %%EOF markers
        doc.save(str(in_pdf))
        doc.close()
        doc_incr = pymupdf.open(str(in_pdf))
        doc_incr[0].insert_text((50, 780), "INCREMENTAL_UPDATE_TRAIL", fontsize=8)
        doc_incr.saveIncr()
        doc_incr.close()
        assert in_pdf.read_bytes().count(b"%%EOF") >= 2

        vis_box = pymupdf.open(str(in_pdf))[0].search_for("REDACT_THIS_NAME")[0]
        report = redact_pdf(
            input_pdf=in_pdf,
            output_pdf=out_pdf,
            request=RedactionRequest(
                document_id="doc-adv",
                revision_id="rev-1",
                revision_no=1,
                revision_status="LOCKED",
                regions=[
                    RedactionRegionInput(
                        region_id="r-adv",
                        page_number=1,
                        visual_rects=[[vis_box.x0, vis_box.y0, vis_box.x1, vis_box.y1]],
                        status="ACCEPTED",
                    )
                ],
            ),
        )
        assert report.eof_count == 1
        raw_out = out_pdf.read_bytes()
        assert raw_out.count(b"%%EOF") == 1
        assert b"HIDDEN_OCG_LEAK_KEY" not in raw_out
        assert b"INLINE_ACTUALTEXT_SECRET" not in raw_out
        assert b"embedded-pii-payload" not in raw_out

        out_doc = pymupdf.open(str(out_pdf))
        extracted = out_doc[0].get_text("text")
        assert "VISIBLE_NON_PII_HEADER" in extracted
        assert "REDACT_THIS_NAME" not in extracted
        assert "HIDDEN_OCG_LEAK_KEY" not in extracted
        assert list(out_doc[0].annots() or []) == []
        assert list(out_doc[0].widgets() or []) == []
        assert out_doc.embfile_count() == 0
        assert out_doc.get_toc() == []
        assert out_doc.get_ocgs() == {}
        assert not any(v for v in out_doc.metadata.values() if v and v != "PDF 1.7")
        assert "/Info" not in out_doc.pdf_trailer()

        forbidden_markers = (
            b"/PieceInfo",
            b"/OpenAction",
            b"/JavaScript",
            b"/JS",
            b"/AcroForm",
            b"/XFA",
            b"/EmbeddedFiles",
            b"/OCProperties",
            b"/StructTreeRoot",
            b"/DSS",
            b"/ActualText",
            b"/Alt",
        )
        for xref in range(1, out_doc.xref_length()):
            obj_bytes = out_doc.xref_object(xref, compressed=False).encode("latin-1", "ignore")
            for marker in forbidden_markers:
                assert marker not in obj_bytes, f"Forbidden key {marker!r} survived in xref {xref}"
        out_doc.close()

    def test_unsupported_ocg_as_rules_fail_closed(self, tmp_path: Path):
        in_pdf = tmp_path / "ocg_as.pdf"
        out_pdf = tmp_path / "ocg_as_out.pdf"
        doc = pymupdf.open()
        p = doc.new_page(width=300, height=300)
        ocg_off = doc.add_ocg("DynamicHidden", on=False)
        p.insert_text((40, 80), "DYNAMIC_OCG_TEXT", oc=ocg_off)
        cat = doc.pdf_catalog()
        doc.xref_set_key(cat, "OCProperties/D/AS", f"[ << /Event /View /OCGs [ {ocg_off} 0 R ] /Category [ /View ] >> ]")
        doc.save(str(in_pdf))
        doc.close()

        with pytest.raises(UnsupportedPdfStructureError) as exc_info:
            redact_pdf(
                input_pdf=in_pdf,
                output_pdf=out_pdf,
                request=RedactionRequest(
                    document_id="doc-ocg-as",
                    revision_id="rev-1",
                    revision_no=1,
                    revision_status="LOCKED",
                    regions=[],
                ),
            )
        assert exc_info.value.error_code == "UNSUPPORTED_OCG_STRUCTURE"
        assert not out_pdf.exists()


class TestData04GoldSuiteRedactionAndCli:
    """RED-01..07 end-to-end verification across all 40 PDFs in evaluation/gold_suite/ and CLI."""

    def test_redacts_all_40_gold_suite_pdfs_preserving_safe_content(self, tmp_path: Path):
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

            assert report.eof_count == 1, f"{doc_id}: expected 1 %%EOF"
            assert report.page_count == 1

            out_doc = pymupdf.open(str(out_pdf))
            out_page = out_doc[0]
            assert abs(out_page.rect.width - float(annot["pages"][0]["visual_width"])) < 0.5
            assert abs(out_page.rect.height - float(annot["pages"][0]["visual_height"])) < 0.5

            if annot["doc_type"] in ("native", "mixed"):
                # Non-redacted header ref marker stays readable (normalize soft-hyphen/nbsp)
                full_text = out_page.get_text("text").replace("\xad", "-").replace("\xa0", " ")
                assert doc_id in full_text, f"{doc_id}: non-redacted document reference missing"
                # Zero words remain inside any redacted bounding box
                for ent in annot["entities"]:
                    for box in ent["bounding_boxes"]:
                        leaked = _sample_text_for_visual_rect(
                            out_page,
                            [box["x0"] + 0.5, box["y0"] + 0.5, box["x1"] - 0.5, box["y1"] - 0.5]
                            if (box["x1"] - box["x0"] > 2.0 and box["y1"] - box["y0"] > 2.0)
                            else [box["x0"], box["y0"], box["x1"], box["y1"]],
                        )
                        assert leaked == "", f"{doc_id}: leaked words {leaked!r} inside redacted box"
            else:
                # Scanned / Handwriting raster PDFs: rendered core inside redaction boxes must be solid black
                pix = out_page.get_pixmap(dpi=144)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                scale = 144.0 / 72.0
                for ent in annot["entities"]:
                    for box in ent["bounding_boxes"]:
                        x0 = int(box["x0"] * scale) + 2
                        y0 = int(box["y0"] * scale) + 2
                        x1 = int(box["x1"] * scale) - 2
                        y1 = int(box["y1"] * scale) - 2
                        if x1 > x0 and y1 > y0:
                            patch = arr[y0:y1, x0:x1, :3]
                            assert float(patch.mean()) < 15.0, (
                                f"{doc_id}: expected black raster fill inside {box}"
                            )
            out_doc.close()

    def test_cli_subprocess_entrypoint_and_atomic_cleanup_on_failure(self, tmp_path: Path):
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

        proc = subprocess.run(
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
        assert proc.returncode == 0, proc.stderr
        assert out_pdf.exists()
        rep_data = json.loads(report_json.read_text(encoding="utf-8"))
        assert rep_data["eof_count"] == 1
        assert rep_data["applied_box_count"] == 1
        assert "SECRET_CLI_TOKEN" not in json.dumps(rep_data)

        # Negative CLI test: unlocked revision leaves zero output or .tmp files behind
        bad_out = tmp_path / "bad_out.pdf"
        bad_plan = tmp_path / "bad_plan.json"
        bad_plan.write_text(
            json.dumps(
                {
                    "document_id": "doc-cli",
                    "revision_id": "rev-cli",
                    "revision_no": 1,
                    "revision_status": "DRAFT",
                    "regions": [],
                }
            ),
            encoding="utf-8",
        )
        bad_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.redaction.engine",
                "--input",
                str(in_pdf),
                "--output",
                str(bad_out),
                "--plan",
                str(bad_plan),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert bad_proc.returncode == 2
        assert not bad_out.exists()
        assert list(tmp_path.glob("*.tmp")) == []
