"""Unit and gold-suite tests for native PDF extraction (OCR-02) and normalization (OCR-05, OCR-07)."""

from __future__ import annotations

import json
from pathlib import Path
import re
import unittest

import numpy as np
import pymupdf

from app.contracts.document_ir import CanonicalEntity, PageQuality, TokenIR
from app.contracts.geometry import VisualRect, build_page_transforms, merge_line_rects
from app.ocr.region_mapper import map_entities_to_regions
from app.ocr.native_extractor import (
    NativeExtractionResult,
    extract_native_page,
    extract_native_tokens,
)
from app.ocr.normalizer import (
    NormalizedPageText,
    normalize_bbox_to_visual,
    normalize_tokens_to_page_text,
)


def _rotated_rawdict_smoke_unused_helper_note() -> None:
    """Placeholder removed: rotated pages flow directly through normalizer + region_mapper."""


class _MockCharFlagsPage:
    """Minimal page stub simulating PyMuPDF 2.0 rawdict char_flags filtering."""

    def __init__(self) -> None:
        self.cropbox = pymupdf.Rect(0, 0, 400, 300)
        self.rect = pymupdf.Rect(0, 0, 400, 300)
        self.rotation = 0

    def get_texttrace(self) -> list[dict]:
        return []

    def get_text(self, kind: str, flags: int = 0) -> dict:
        assert kind == "rawdict"
        return {
            "blocks": [
                {
                    "type": 0,
                    "lines": [
                        {
                            "dir": (1.0, 0.0),
                            "spans": [
                                {
                                    "size": 12.0,
                                    "chars": [
                                        {"c": "O", "bbox": (20, 40, 29, 52), "origin": (20, 50), "char_flags": 16},
                                        {"c": "K", "bbox": (29, 40, 37, 52), "origin": (29, 50), "char_flags": 24},
                                        {"c": " ", "bbox": (37, 40, 40, 52), "origin": (37, 50), "char_flags": 16},
                                        {"c": "X", "bbox": (40, 40, 48, 52), "origin": (40, 50), "char_flags": 0},
                                        {"c": "Y", "bbox": (48, 40, 56, 52), "origin": (48, 50), "char_flags": 7},
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ]
        }


class _MockLigaturePage:
    """Stub emitting literal Unicode ligature 'ﬁ' and combining/NBSP characters in rawdict."""

    def __init__(self) -> None:
        self.cropbox = pymupdf.Rect(0, 0, 400, 300)
        self.rect = pymupdf.Rect(0, 0, 400, 300)
        self.rotation = 0

    def get_texttrace(self) -> list[dict]:
        return []

    def get_text(self, kind: str, flags: int = 0) -> dict:
        assert kind == "rawdict"
        return {
            "blocks": [
                {
                    "type": 0,
                    "lines": [
                        {
                            "dir": (1.0, 0.0),
                            "spans": [
                                {
                                    "size": 12.0,
                                    "chars": [
                                        {"c": "o", "bbox": (20, 40, 27, 52), "origin": (20, 50)},
                                        {"c": "\ufb01", "bbox": (27, 40, 35, 52), "origin": (27, 50)},
                                        {"c": "c", "bbox": (35, 40, 41, 52), "origin": (35, 50)},
                                        {"c": "e", "bbox": (41, 40, 48, 52), "origin": (41, 50)},
                                        {"c": "\u00a0", "bbox": (48, 40, 51, 52), "origin": (48, 50)},
                                        {"c": "ﬁ", "bbox": (51, 40, 59, 52), "origin": (51, 50)},
                                        {"c": "l", "bbox": (59, 40, 63, 52), "origin": (59, 50)},
                                        {"c": "e", "bbox": (63, 40, 70, 52), "origin": (63, 50)},
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ]
        }


class _FailingPage:
    @property
    def cropbox(self) -> pymupdf.Rect:
        raise RuntimeError("corrupt page dictionary")


class TestOCR02NativeExtractorAndNormalizer(unittest.TestCase):
    def test_visible_render_mode_3_and_zero_opacity_filtering(self) -> None:
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), "Visible John Doe", fontsize=12)
        page.insert_text((72, 130), "HiddenTr3 Secret1", fontsize=12, render_mode=3)
        page.insert_text((72, 160), "HiddenOp0 Secret2", fontsize=12, fill_opacity=0.0)
        # Underscore exercises origin-based matching for glyphs slightly below baseline.
        page.insert_text((72, 190), "hidden_token_3", fontsize=12, render_mode=3)

        res = extract_native_page(page)
        self.assertIsInstance(res, NativeExtractionResult)
        self.assertEqual(res.quality, PageQuality.OK)
        self.assertEqual(res.warnings, [])
        self.assertEqual([t.text for t in res.tokens], ["Visible", "John", "Doe"])
        self.assertGreaterEqual(res.filtered_invisible_chars, 40)
        self.assertEqual(extract_native_tokens(page), res.tokens)
        for tok in res.tokens:
            self.assertEqual(tok.source, "native")
            self.assertIsNone(tok.ocr_confidence)

        # Verify PyMuPDF 2.0 char_flags bitmask (char_flags & 24) == 0 filtering.
        flag_res = extract_native_page(_MockCharFlagsPage())  # type: ignore[arg-type]
        self.assertEqual(flag_res.quality, PageQuality.OK)
        self.assertEqual([t.text for t in flag_res.tokens], ["OK"])
        self.assertEqual(flag_res.filtered_invisible_chars, 2)
        doc.close()

    def test_nfkc_ligature_decomposition_and_nbsp(self) -> None:
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_htmlbox(
            pymupdf.Rect(72, 80, 400, 140),
            "Con&#xFB01;dential&#x00A0;&#xFB02;ow",
        )

        res = extract_native_page(page)
        self.assertEqual(res.quality, PageQuality.OK)
        self.assertEqual([t.text for t in res.tokens], ["Confidential", "flow"])

        norm = normalize_tokens_to_page_text(res.tokens)
        self.assertEqual(norm.text, "Confidential flow")
        for tok in norm.tokens:
            self.assertEqual(norm.text[tok.char_start : tok.char_end], tok.text)
        doc.close()

        # Also exercise literal U+FB01 ('ﬁ') ligature glyph unioning inside rawdict.
        lig_res = extract_native_page(_MockLigaturePage())  # type: ignore[arg-type]
        self.assertEqual([t.text for t in lig_res.tokens], ["ofice", "file"])
        self.assertEqual(lig_res.tokens[0].visual_bbox, [20.0, 40.0, 48.0, 52.0])
        self.assertEqual(lig_res.tokens[1].visual_bbox, [51.0, 40.0, 70.0, 52.0])

    def test_rotated_pages_with_nonzero_cropbox_match_visual_geometry_and_ink(self) -> None:
        mediabox = (0.0, 0.0, 612.0, 792.0)
        cropbox = (50.0, 60.0, 562.0, 732.0)

        for rot in (0, 90, 180, 270):
            with self.subTest(rotation=rot):
                doc = pymupdf.open()
                page = doc.new_page(width=mediabox[2], height=mediabox[3])
                page.insert_text((140, 200), "Alice Mercer", fontsize=14)
                # Outside cropbox margin text must not leak inside visual bounds.
                page.insert_text((10, 20), "CROPPED", fontsize=12)
                page.set_cropbox(pymupdf.Rect(*cropbox))
                page.set_rotation(rot)

                res = extract_native_page(page)
                self.assertEqual(res.quality, PageQuality.OK)
                self.assertEqual(res.rotation_deg, rot)
                self.assertAlmostEqual(res.unrot_width, 512.0, places=2)
                self.assertAlmostEqual(res.unrot_height, 672.0, places=2)
                self.assertAlmostEqual(res.visual_width, float(page.rect.width), places=2)
                self.assertAlmostEqual(res.visual_height, float(page.rect.height), places=2)
                self.assertEqual([t.text for t in res.tokens], ["Alice", "Mercer"])

                # Cross-check against PyMuPDF's search_for() rotated into visual CropBox space.
                search_alice = page.search_for("Alice")
                search_mercer = page.search_for("Mercer")
                self.assertTrue(search_alice and search_mercer)
                for tok, unrot_rect in zip(res.tokens, (search_alice[0], search_mercer[0])):
                    expected_rect = unrot_rect * page.rotation_matrix
                    for got, exp in zip(
                        tok.visual_bbox,
                        (expected_rect.x0, expected_rect.y0, expected_rect.x1, expected_rect.y1),
                    ):
                        self.assertLessEqual(abs(got - exp), 1.5)

                # Also verify visual bboxes enclose dark ink pixels in rendered pixmap.
                pix = page.get_pixmap(dpi=144)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                gray = arr[:, :, :3].mean(axis=2)
                scale = 144.0 / 72.0
                for tok in res.tokens:
                    x0, y0, x1, y1 = tok.visual_bbox
                    px0 = max(0, int(x0 * scale))
                    py0 = max(0, int(y0 * scale))
                    px1 = min(pix.width, int(x1 * scale) + 1)
                    py1 = min(pix.height, int(y1 * scale) + 1)
                    crop = gray[py0:py1, px0:px1]
                    self.assertGreater(crop.size, 0)
                    self.assertLess(float(crop.min()), 140.0)
                doc.close()

    def test_blank_and_invisible_only_and_failed_pages(self) -> None:
        doc = pymupdf.open()
        blank = doc.new_page(width=595, height=842)
        res_blank = extract_native_page(blank)
        self.assertEqual(res_blank.tokens, [])
        self.assertEqual(res_blank.quality, PageQuality.NEEDS_ATTENTION)
        self.assertIn("EMPTY_NATIVE_TEXT", res_blank.warnings)

        invis_only = doc.new_page(width=595, height=842)
        invis_only.insert_text((72, 100), "Only invisible OCR", fontsize=12, render_mode=3)
        res_invis = extract_native_page(invis_only)
        self.assertEqual(res_invis.tokens, [])
        self.assertEqual(res_invis.quality, PageQuality.NEEDS_ATTENTION)
        self.assertIn("EMPTY_NATIVE_TEXT", res_invis.warnings)
        self.assertGreater(res_invis.filtered_invisible_chars, 0)
        doc.close()

        res_err = extract_native_page(_FailingPage())  # type: ignore[arg-type]
        self.assertEqual(res_err.tokens, [])
        self.assertEqual(res_err.quality, PageQuality.FAILED)
        self.assertIn("NATIVE_EXTRACTION_FAILED", res_err.warnings)

    def test_normalize_tokens_invariant_line_clustering_and_tokens_for_span(self) -> None:
        raw_tokens = [
            # Intentionally shuffled order + jittered y + NFKC + empty token.
            TokenIR(99, "Doe", 0, 0, [110.0, 100.8, 138.0, 112.8], "native"),
            TokenIR(98, "  \u00a0 ", 0, 0, [145.0, 100.0, 150.0, 112.0], "ocr", 0.9),
            TokenIR(97, "John", 0, 0, [72.0, 100.0, 104.0, 112.0], "native"),
            TokenIR(96, "Street", 0, 0, [120.0, 120.2, 160.0, 132.2], "native"),
            TokenIR(95, "123\u00a0Main", 0, 0, [72.0, 120.0, 115.0, 132.0], "native"),
            TokenIR(94, "ﬁle:", 0, 0, [142.0, 100.2, 165.0, 112.2], "native"),
            TokenIR(93, "John", 0, 0, [72.0, 140.0, 104.0, 152.0], "native"),
            TokenIR(92, "Doe", 0, 0, [110.0, 140.4, 138.0, 152.4], "native"),
            TokenIR(91, ",", 0, 0, [160.5, 127.0, 163.5, 132.5], "native"),
        ]

        norm = normalize_tokens_to_page_text(raw_tokens, line_y_tolerance=3.0)
        self.assertEqual(norm.text, "John Doe file:\n123 Main Street ,\nJohn Doe")
        self.assertEqual([t.token_id for t in norm.tokens], list(range(len(norm.tokens))))
        for tok in norm.tokens:
            self.assertEqual(norm.text[tok.char_start : tok.char_end], tok.text)

        # Input tokens must not be mutated.
        self.assertEqual(raw_tokens[0].token_id, 99)

        # Repeated PII: first "John Doe" vs second "John Doe" must map strictly to its own tokens.
        first_start = norm.text.index("John Doe")
        second_start = norm.text.rindex("John Doe")
        self.assertNotEqual(first_start, second_start)

        first_toks = norm.tokens_for_span(first_start, first_start + len("John Doe"))
        second_toks = norm.tokens_for_span(second_start, second_start + len("John Doe"))
        self.assertEqual([t.token_id for t in first_toks], [0, 1])
        self.assertEqual([t.token_id for t in second_toks], [6, 7])

        # Multi-line span overlapping end of line 1 and start of line 2.
        multi_start = norm.text.index("file:")
        multi_end = norm.text.index("123 Main") + len("123 Main")
        multi_toks = norm.tokens_for_span(multi_start, multi_end)
        self.assertEqual([t.text for t in multi_toks], ["file:", "123 Main"])

        # Empty/inverted spans yield no tokens.
        self.assertEqual(norm.tokens_for_span(2, 2), [])
        self.assertEqual(norm.tokens_for_span(5, 2), [])

        # Empty input yields empty NormalizedPageText.
        empty_norm = normalize_tokens_to_page_text([])
        self.assertEqual(empty_norm.text, "")
        self.assertEqual(empty_norm.tokens, [])

    def test_normalize_bbox_to_visual_across_all_three_spaces(self) -> None:
        transforms = build_page_transforms(
            unrot_width=500.0,
            unrot_height=700.0,
            rotation_deg=90,
            cropbox=[50.0, 60.0, 550.0, 760.0],
            dpi=300.0,
        )
        # Visual size after 90 deg CW rotation is 700 x 500.
        # Unrotated (100, 120, 200, 150) -> visual (700-150, 100, 700-120, 200) = (550, 100, 580, 200).
        vis_from_unrot = normalize_bbox_to_visual(
            (100.0, 120.0, 200.0, 150.0),
            transforms,
            source_space="unrotated",
        )
        self.assertAlmostEqual(vis_from_unrot.x0, 550.0, places=4)
        self.assertAlmostEqual(vis_from_unrot.y0, 100.0, places=4)
        self.assertAlmostEqual(vis_from_unrot.x1, 580.0, places=4)
        self.assertAlmostEqual(vis_from_unrot.y1, 200.0, places=4)

        # Visual space with clamp=True vs clamp=False.
        vis_clamped = normalize_bbox_to_visual(
            (-10.0, 20.0, 720.0, 510.0),
            transforms,
            source_space="visual",
            clamp=True,
        )
        self.assertEqual(vis_clamped.as_tuple(), (0.0, 20.0, 700.0, 500.0))

        vis_unclamped = normalize_bbox_to_visual(
            (-10.0, 20.0, 720.0, 510.0),
            transforms,
            source_space="visual",
            clamp=False,
        )
        self.assertEqual(vis_unclamped.as_tuple(), (-10.0, 20.0, 720.0, 510.0))

        # Pixel space at 300 DPI.
        scale = 300.0 / 72.0
        vis_from_px = normalize_bbox_to_visual(
            (550.0 * scale, 100.0 * scale, 580.0 * scale, 200.0 * scale),
            transforms,
            source_space="pixel",
        )
        for got, exp in zip(vis_from_px.as_tuple(), (550.0, 100.0, 580.0, 200.0)):
            self.assertAlmostEqual(got, exp, places=4)

        # Pixel space with a 90-degree-free deskew affine matrix (small translation + rotation).
        deskew_mat = [[1.0, 0.0, 12.0], [0.0, 1.0, -8.0]]
        deskew_transforms = build_page_transforms(
            unrot_width=500.0,
            unrot_height=700.0,
            rotation_deg=90,
            cropbox=[50.0, 60.0, 550.0, 760.0],
            dpi=300.0,
            deskew_cv2_matrix=deskew_mat,
        )
        vis_deskewed = normalize_bbox_to_visual(
            (550.0 * scale + 12.0, 100.0 * scale - 8.0, 580.0 * scale + 12.0, 200.0 * scale - 8.0),
            deskew_transforms,
            source_space="pixel",
        )
        for got, exp in zip(vis_deskewed.as_tuple(), (550.0, 100.0, 580.0, 200.0)):
            self.assertAlmostEqual(got, exp, places=4)

        with self.assertRaises(ValueError):
            normalize_bbox_to_visual((0.0, 0.0, 10.0, 10.0), transforms, source_space="invalid")

    def test_all_16_gold_suite_native_rotated_and_landscape_pdfs(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        gold_dir = repo_root / "evaluation" / "gold_suite"
        manifest = json.loads((gold_dir / "manifest.json").read_text(encoding="utf-8"))
        native_docs = [d for d in manifest["documents"] if d["doc_type"] == "native"]
        self.assertEqual(len(native_docs), 16)

        for doc_meta in native_docs:
            doc_id = doc_meta["doc_id"]
            annot = json.loads((gold_dir / "annotations" / f"{doc_id}.json").read_text(encoding="utf-8"))
            pdf_path = gold_dir / "pdfs" / doc_meta["filename"]

            with self.subTest(doc_id=doc_id):
                pdf_doc = pymupdf.open(str(pdf_path))
                try:
                    page = pdf_doc[0]
                    res = extract_native_page(page)
                finally:
                    pdf_doc.close()

                page_meta = annot["pages"][0]
                self.assertEqual(res.quality, PageQuality.OK)
                self.assertEqual(res.warnings, [])
                self.assertEqual(res.filtered_invisible_chars, 0)
                self.assertEqual(res.rotation_deg, page_meta["rotation"])
                self.assertAlmostEqual(res.unrot_width, page_meta["unrot_width"], places=1)
                self.assertAlmostEqual(res.unrot_height, page_meta["unrot_height"], places=1)
                self.assertAlmostEqual(res.visual_width, page_meta["visual_width"], places=1)
                self.assertAlmostEqual(res.visual_height, page_meta["visual_height"], places=1)
                self.assertGreater(len(res.tokens), 0)

                for tok in res.tokens:
                    self.assertEqual(tok.source, "native")
                    self.assertIsNone(tok.ocr_confidence)
                    x0, y0, x1, y1 = tok.visual_bbox
                    self.assertGreater(x1, x0)
                    self.assertGreater(y1, y0)
                    self.assertGreaterEqual(x0, 0.0)
                    self.assertGreaterEqual(y0, 0.0)
                    self.assertLessEqual(x1, res.visual_width + 1e-6)
                    self.assertLessEqual(y1, res.visual_height + 1e-6)

                norm = normalize_tokens_to_page_text(res.tokens)
                self.assertEqual([t.token_id for t in norm.tokens], list(range(len(norm.tokens))))
                for tok in norm.tokens:
                    self.assertEqual(norm.text[tok.char_start : tok.char_end], tok.text)

                for idx, ent in enumerate(annot["entities"]):
                    ent_text = " ".join(ent["text"].split())
                    ent_pat = re.sub(r"\\\s+", r"\\s+", re.escape(ent_text))
                    matches = [m.span() for m in re.finditer(ent_pat, norm.text)]
                    self.assertTrue(matches, msg=f"Missing entity {ent_text!r} in {doc_id}")

                    gt_rects = [
                        VisualRect(b["x0"], b["y0"], b["x1"], b["y1"])
                        for b in ent["bounding_boxes"]
                    ]
                    matched_any_gt = False
                    for occ_idx, (m_start, m_end) in enumerate(matches):
                        span_toks = norm.tokens_for_span(m_start, m_end)
                        self.assertGreater(len(span_toks), 0)
                        exact_word_match = " ".join(t.text for t in span_toks) == ent_text
                        ce = CanonicalEntity(
                            entity_id=f"{doc_id}-e{idx}-{occ_idx}",
                            raw_label=ent["label"],
                            canonical_group="PERSON",
                            text=ent_text,
                            char_start=m_start,
                            char_end=m_end,
                            score=1.0,
                            source="rule",
                            model_version="gold-check",
                        )
                        mapped = map_entities_to_regions(
                            [ce],
                            norm.tokens,
                            page_number=1,
                            visual_width=res.visual_width,
                            visual_height=res.visual_height,
                            reading_rotation_deg=res.rotation_deg,
                        )
                        self.assertEqual(mapped.unmapped_entity_ids, [])
                        merged = [VisualRect(*vr) for vr in mapped.regions[0].visual_rects]
                        all_close = True
                        for m_rect in merged:
                            if exact_word_match:
                                has_gt_partner = any(
                                    abs(m_rect.x0 - gt.x0) <= 1.5
                                    and abs(m_rect.y0 - gt.y0) <= 1.5
                                    and abs(m_rect.x1 - gt.x1) <= 1.5
                                    and abs(m_rect.y1 - gt.y1) <= 1.5
                                    for gt in gt_rects
                                )
                            else:
                                # Boundary token includes adjacent punctuation (e.g. ',' or '(').
                                has_gt_partner = any(
                                    m_rect.intersects(gt)
                                    and abs(m_rect.y0 - gt.y0) <= (1.5 if res.rotation_deg in (0, 180) else 8.0)
                                    and abs(m_rect.y1 - gt.y1) <= (1.5 if res.rotation_deg in (0, 180) else 8.0)
                                    and abs(m_rect.x0 - gt.x0) <= (8.0 if res.rotation_deg in (0, 180) else 1.5)
                                    and abs(m_rect.x1 - gt.x1) <= (8.0 if res.rotation_deg in (0, 180) else 1.5)
                                    for gt in gt_rects
                                )
                            if not has_gt_partner:
                                all_close = False
                                break
                        if all_close:
                            matched_any_gt = True
                            break

                    self.assertTrue(
                        matched_any_gt,
                        msg=f"Entity {ent_text!r} bboxes mismatch in {doc_id}",
                    )

    def test_tj_spacing_soft_hyphen_nan_validation_and_180_reading_order(self) -> None:
        # 1. TJ kerning without explicit space glyphs must split separate words
        doc = pymupdf.open()
        page = doc.new_page(width=595.0, height=842.0)
        page.insert_text((72.0, 100.0), "X", fontsize=12)
        xref = page.get_contents()[0]
        doc.update_stream(xref, b"BT /Helv 12 Tf 72 742 Td [(John) -500 (Doe) -1200 (john@example.com)] TJ ET")
        res = extract_native_page(page)
        doc.close()
        self.assertEqual([t.text for t in res.tokens], ["John", "Doe", "john@example.com"])

        # 2. Soft hyphen U+00AD normalizes to ASCII hyphen and NaN coordinates raise ValueError
        norm_hyp = normalize_tokens_to_page_text(
            [TokenIR(0, "529\u00ad44\u00ad1872", 0, 11, [10.0, 20.0, 80.0, 32.0], "native")]
        )
        self.assertEqual(norm_hyp.text, "529-44-1872")

        with self.assertRaises(ValueError):
            normalize_tokens_to_page_text(
                [TokenIR(0, "Bad", 0, 3, [float("nan"), 10.0, 20.0, 22.0], "native")]
            )

        # 3. Explicit 180-deg native reading-frame unrotation preserves unrotated reading order
        rot180_tokens = [
            TokenIR(0, "FirstLine", 0, 9, [420.0, 700.0, 490.0, 712.0], "native"),
            TokenIR(1, "SecondWord", 10, 20, [310.0, 700.0, 405.0, 712.0], "native"),
            TokenIR(2, "LineTwo", 21, 28, [420.0, 670.0, 480.0, 682.0], "native"),
        ]
        norm_180 = normalize_tokens_to_page_text(rot180_tokens, reading_rotation_deg=180)
        self.assertEqual(norm_180.text, "FirstLine SecondWord\nLineTwo")


if __name__ == "__main__":
    unittest.main()
