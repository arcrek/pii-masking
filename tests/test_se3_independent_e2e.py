"""Independent adversarial end-to-end QA suite for SE3 OCR core pipeline."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import unittest
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from unittest import mock

import numpy as np
import pymupdf
from PIL import Image, ImageDraw

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional in minimal CI environments
    cv2 = None  # type: ignore[assignment]

from app.contracts.document_ir import (
    CanonicalEntity,
    PageClassification,
    PageIR,
    PageQuality,
    TokenIR,
)
from app.contracts.geometry import (
    VisualRect,
    pdf_user_to_unrot_rect,
    unrot_to_pdf_user_rect,
    unrot_to_visual_rect,
    visual_to_unrot_rect,
)
from app.contracts.ml_service import DetectedSpanDTO
from app.contracts.pii_taxonomy import map_raw_label
from app.ocr.classifier import classify_page
from app.ocr.native_extractor import extract_native_page
from app.ocr.normalizer import normalize_bbox_to_visual, normalize_tokens_to_page_text
from app.ocr.region_mapper import map_entities_to_regions
from app.ocr.scanned_extractor import extract_scanned_page
from app.ocr.tesseract_engine import TesseractOcrEngine

REPO_ROOT = Path(__file__).resolve().parents[1]
GOLD_SUITE_DIR = REPO_ROOT / "evaluation" / "gold_suite"


def _get_tessdata_dir(*, require_vie: bool = False) -> Optional[str]:
    candidates: List[Path] = []
    env_dir = os.environ.get("TESSDATA_PREFIX", "")
    if env_dir:
        candidates.append(Path(env_dir))
    for fixed in (
        Path(r"C:\Program Files\Tesseract-OCR\tessdata"),
        Path("/usr/share/tesseract-ocr/5/tessdata"),
        Path("/usr/share/tesseract-ocr/4.00/tessdata"),
        Path("/usr/share/tessdata"),
    ):
        candidates.append(fixed)
    for cand in candidates:
        if cand.is_dir():
            if not require_vie or (cand / "vie.traineddata").is_file():
                return str(cand)
    return None


def _has_live_tesseract(*, require_vie: bool = False) -> Tuple[bool, Optional[str]]:
    has_bin = bool(shutil.which("tesseract") or Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe").is_file())
    if not has_bin:
        return False, None
    tdir = _get_tessdata_dir(require_vie=require_vie)
    if require_vie and tdir is None:
        return False, None
    return True, tdir


def _strip_accents_with_map(text: str) -> Tuple[str, List[int]]:
    """Return accent-folded lowercase string and index map back to original string."""
    folded_chars: List[str] = []
    index_map: List[int] = []
    for orig_idx, ch in enumerate(text):
        replaced = "D" if ch == "Đ" else ("d" if ch == "đ" else ch)
        decomposed = unicodedata.normalize("NFD", replaced)
        base_chars = [c for c in decomposed if unicodedata.category(c) != "Mn"]
        if not base_chars:
            continue
        for bc in base_chars:
            folded_chars.append(bc.lower())
            index_map.append(orig_idx)
    return "".join(folded_chars), index_map


def _canonical_group_for_label(raw_label: str) -> str:
    group, _ = map_raw_label(raw_label, strict=False)
    return group.value if group is not None else "EXCLUDED"


def _build_page_ir_and_assert_invariants(
    *,
    page_number: int,
    cls_res,
    quality: PageQuality,
    norm_text: str,
    norm_tokens: List[TokenIR],
    entities: List[CanonicalEntity],
    regions,
    warnings: List[str],
) -> PageIR:
    page_ir = PageIR(
        page_number=page_number,
        classification=cls_res.classification,
        quality=quality,
        unrot_width=cls_res.unrot_width,
        unrot_height=cls_res.unrot_height,
        visual_width=cls_res.visual_width,
        visual_height=cls_res.visual_height,
        rotation_deg=cls_res.rotation_deg,
        cropbox=list(cls_res.cropbox),
        mediabox=list(cls_res.mediabox),
        has_untrusted_ocr_layer=cls_res.has_untrusted_ocr_layer,
        normalized_text=norm_text,
        tokens=list(norm_tokens),
        entities=list(entities),
        regions=list(regions),
        warnings=list(warnings),
    )
    payload = page_ir.to_dict()
    assert payload["visual_rect"] == [0.0, 0.0, cls_res.visual_width, cls_res.visual_height]
    for idx, tok in enumerate(page_ir.tokens):
        assert tok.token_id == idx
        assert page_ir.normalized_text[tok.char_start : tok.char_end] == tok.text
        x0, y0, x1, y1 = tok.visual_bbox
        assert 0.0 <= x0 <= x1 <= page_ir.visual_width + 1e-6
        assert 0.0 <= y0 <= y1 <= page_ir.visual_height + 1e-6
    for reg in page_ir.regions:
        assert len(reg.visual_rects) >= 1
        for rx0, ry0, rx1, ry1 in reg.visual_rects:
            assert 0.0 <= rx0 < rx1 <= page_ir.visual_width + 1e-6
            assert 0.0 <= ry0 < ry1 <= page_ir.visual_height + 1e-6
    return page_ir


class TestSE3IndependentE2E(unittest.TestCase):
    """Independent adversarial QA tests covering DATA-04, OCR-02..07, ML-08, CORE-02, and R5.4."""

    def _run_native_e2e_doc(self, doc_id: str) -> Tuple[float, int, List[str]]:
        annot = json.loads((GOLD_SUITE_DIR / "annotations" / f"{doc_id}.json").read_text(encoding="utf-8"))
        pdf_path = GOLD_SUITE_DIR / "pdfs" / f"{doc_id}.pdf"

        with pymupdf.open(str(pdf_path)) as pdf_doc:
            page = pdf_doc[0]
            cls_res = classify_page(page, page_number=1)
            nat_res = extract_native_page(page)

        self.assertEqual(cls_res.classification, PageClassification.NATIVE, f"{doc_id}: wrong class")
        self.assertEqual(nat_res.quality, PageQuality.OK, f"{doc_id}: bad native quality")
        self.assertFalse(cls_res.has_untrusted_ocr_layer, f"{doc_id}: unexpected untrusted OCR flag")
        self.assertEqual(nat_res.filtered_invisible_chars, 0, f"{doc_id}: unexpected filtered chars")

        norm = normalize_tokens_to_page_text(nat_res.tokens)
        self.assertGreater(len(norm.tokens), 0)

        page_entities: List[CanonicalEntity] = []
        entity_gt_pairs: List[Tuple[CanonicalEntity, List[VisualRect], str]] = []
        failures: List[str] = []
        max_exact_err_pt = 0.0

        for ent in annot["entities"]:
            ent_text = " ".join(ent["text"].split())
            pat = r"\s+".join(re.escape(w) for w in ent_text.split())
            matches = [m.span() for m in re.finditer(pat, norm.text)]
            if not matches:
                failures.append(f"{doc_id}: entity {ent_text!r} not found in normalized_text")
                continue

            gt_rects = [VisualRect(b["x0"], b["y0"], b["x1"], b["y1"]) for b in ent["bounding_boxes"]]
            group_name = _canonical_group_for_label(ent["label"])

            # Align against the occurrence matching GT geometry cleanly via map_entities_to_regions
            best_ce: Optional[CanonicalEntity] = None
            best_err = float("inf")
            for m_idx, (m_start, m_end) in enumerate(matches):
                ce = CanonicalEntity(
                    entity_id=f"{ent['entity_id']}#{m_idx}",
                    raw_label=ent["label"],
                    canonical_group=group_name,
                    text=ent_text,
                    char_start=m_start,
                    char_end=m_end,
                    score=1.0,
                    source="rule",
                    model_version="gt-eval",
                )
                reg_res = map_entities_to_regions(
                    [ce],
                    norm.tokens,
                    page_number=1,
                    visual_width=cls_res.visual_width,
                    visual_height=cls_res.visual_height,
                )
                if not reg_res.regions:
                    continue
                vis_rects = [VisualRect(*r) for r in reg_res.regions[0].visual_rects]
                span_toks = norm.tokens_for_span(m_start, m_end)
                exact_word = " ".join(t.text for t in span_toks) == ent_text

                all_ok = True
                occ_err = 0.0
                for vr in vis_rects:
                    if exact_word:
                        err = min(
                            max(abs(vr.x0 - g.x0), abs(vr.y0 - g.y0), abs(vr.x1 - g.x1), abs(vr.y1 - g.y1))
                            for g in gt_rects
                        )
                        occ_err = max(occ_err, err)
                        if err > 1.5:
                            all_ok = False
                    else:
                        partners = [g for g in gt_rects if vr.intersects(g)]
                        if not partners:
                            all_ok = False
                            occ_err = max(occ_err, 999.0)
                        else:
                            err_y = min(max(abs(vr.y0 - g.y0), abs(vr.y1 - g.y1)) for g in partners)
                            err_x = min(max(abs(vr.x0 - g.x0), abs(vr.x1 - g.x1)) for g in partners)
                            perp_err = err_y if nat_res.rotation_deg in (0, 180) else err_x
                            along_err = err_x if nat_res.rotation_deg in (0, 180) else err_y
                            occ_err = max(occ_err, perp_err)
                            if perp_err > 1.5 or along_err > 8.0:
                                all_ok = False
                if all_ok:
                    best_ce = ce
                    best_err = occ_err
                    break
                if occ_err < best_err:
                    best_err = occ_err
                    best_ce = ce

            if best_ce is None:
                failures.append(f"{doc_id}: entity {ent_text!r} produced no mapped region")
                continue

            page_entities.append(best_ce)
            entity_gt_pairs.append((best_ce, gt_rects, ent_text))

        # Run full batch map_entities_to_regions -> PageIR
        batch_regions = map_entities_to_regions(
            page_entities,
            norm.tokens,
            page_number=1,
            visual_width=cls_res.visual_width,
            visual_height=cls_res.visual_height,
        )
        self.assertEqual(batch_regions.unmapped_entity_ids, [], f"{doc_id}: unmapped {batch_regions.unmapped_entity_ids}")

        _build_page_ir_and_assert_invariants(
            page_number=1,
            cls_res=cls_res,
            quality=nat_res.quality,
            norm_text=norm.text,
            norm_tokens=norm.tokens,
            entities=page_entities,
            regions=batch_regions.regions,
            warnings=cls_res.warnings + nat_res.warnings + norm.warnings + batch_regions.warnings,
        )

        reg_by_ent = {r.entity_id: r for r in batch_regions.regions}
        for ce, gt_rects, ent_text in entity_gt_pairs:
            reg = reg_by_ent[ce.entity_id]
            vis_rects = [VisualRect(*r) for r in reg.visual_rects]
            span_toks = norm.tokens_for_span(ce.char_start, ce.char_end)
            exact_word = " ".join(t.text for t in span_toks) == ent_text
            for vr in vis_rects:
                if exact_word:
                    err = min(
                        max(abs(vr.x0 - g.x0), abs(vr.y0 - g.y0), abs(vr.x1 - g.x1), abs(vr.y1 - g.y1))
                        for g in gt_rects
                    )
                    max_exact_err_pt = max(max_exact_err_pt, err)
                    if err > 1.5:
                        failures.append(
                            f"{doc_id}: {ent_text!r} rect {vr.as_tuple()} exceeded 1.5pt (err={err:.3f})"
                        )
                else:
                    partners = [g for g in gt_rects if vr.intersects(g)]
                    if not partners:
                        failures.append(f"{doc_id}: {ent_text!r} rect {vr.as_tuple()} did not intersect GT")
                    else:
                        err_y = min(max(abs(vr.y0 - g.y0), abs(vr.y1 - g.y1)) for g in partners)
                        err_x = min(max(abs(vr.x0 - g.x0), abs(vr.x1 - g.x1)) for g in partners)
                        perp_err = err_y if nat_res.rotation_deg in (0, 180) else err_x
                        along_err = err_x if nat_res.rotation_deg in (0, 180) else err_y
                        if perp_err > 1.5 or along_err > 8.0:
                            failures.append(
                                f"{doc_id}: {ent_text!r} glued rect {vr.as_tuple()} drifted (perp={perp_err:.3f}, along={along_err:.3f})"
                            )

        return max_exact_err_pt, len(annot["entities"]), failures

    def test_data04_native_portrait_and_landscape_14_pdfs_e2e(self) -> None:
        """All 12 Native + 2 Landscape DATA-04 PDFs must pass full E2E pipeline within <= 1.5 pt."""
        doc_ids = (
            [f"GOLD-NATIVE-VN-0{i}" for i in range(1, 7)]
            + [f"GOLD-NATIVE-EN-0{i}" for i in range(1, 7)]
            + ["GOLD-LANDSCAPE-VN-01", "GOLD-LANDSCAPE-EN-01"]
        )
        all_failures: List[str] = []
        max_err = 0.0
        total_ents = 0
        for doc_id in doc_ids:
            with self.subTest(doc_id=doc_id):
                doc_err, ent_count, fails = self._run_native_e2e_doc(doc_id)
                max_err = max(max_err, doc_err)
                total_ents += ent_count
                all_failures.extend(fails)
                self.assertEqual(fails, [], msg="\n".join(fails))

        self.assertGreater(total_ents, 80)
        self.assertLessEqual(max_err, 1.5)
        self.assertEqual(all_failures, [])

    def test_data04_rotated_90_and_270_real_pipeline_e2e(self) -> None:
        """Real E2E pipeline (including normalize_tokens_to_page_text + map_entities_to_regions) on 90/270 rotated PDFs."""
        failures: List[str] = []
        for doc_id in ("GOLD-ROTATED-90-VN-01", "GOLD-ROTATED-270-EN-01"):
            _, _, doc_fails = self._run_native_e2e_doc(doc_id)
            failures.extend(doc_fails)
        self.assertEqual(
            failures,
            [],
            msg="Rotated 90/270 real pipeline failed:\n" + "\n".join(failures),
        )

    def test_data04_rotated_90_and_270_direct_tokens_region_mapper(self) -> None:
        """Even with unscrambled raw extractor tokens, map_entities_to_regions must merge rotated line rects."""
        for doc_id in ("GOLD-ROTATED-90-VN-01", "GOLD-ROTATED-270-EN-01"):
            annot = json.loads((GOLD_SUITE_DIR / "annotations" / f"{doc_id}.json").read_text(encoding="utf-8"))
            with pymupdf.open(str(GOLD_SUITE_DIR / "pdfs" / f"{doc_id}.pdf")) as pdf_doc:
                nat_res = extract_native_page(pdf_doc[0])

            chars = [" "] * nat_res.tokens[-1].char_end
            for tok in nat_res.tokens:
                chars[tok.char_start : tok.char_end] = list(tok.text)
            flat_text = "".join(chars)

            for ent in annot["entities"]:
                ent_text = " ".join(ent["text"].split())
                if " " not in ent_text:
                    continue
                m = re.search(re.escape(ent_text), flat_text)
                self.assertIsNotNone(m, f"{doc_id}: missing {ent_text!r} in raw tokens")
                assert m is not None
                ce = CanonicalEntity(
                    entity_id=ent["entity_id"],
                    raw_label=ent["label"],
                    canonical_group=_canonical_group_for_label(ent["label"]),
                    text=ent_text,
                    char_start=m.start(),
                    char_end=m.end(),
                    score=1.0,
                    source="rule",
                    model_version="gt-eval",
                )
                reg_res = map_entities_to_regions(
                    [ce],
                    nat_res.tokens,
                    page_number=1,
                    visual_width=nat_res.visual_width,
                    visual_height=nat_res.visual_height,
                )
                gt_rects = [VisualRect(b["x0"], b["y0"], b["x1"], b["y1"]) for b in ent["bounding_boxes"]]
                self.assertEqual(
                    len(reg_res.regions[0].visual_rects),
                    len(gt_rects),
                    f"{doc_id}: {ent_text!r} expected {len(gt_rects)} merged line rect(s), "
                    f"got {len(reg_res.regions[0].visual_rects)}: {reg_res.regions[0].visual_rects}",
                )

    def test_data04_scanned_12_pdfs_e2e(self) -> None:
        """All 12 Scanned VN/EN DATA-04 PDFs through classify -> scanned OCR -> normalize -> map_entities_to_regions -> PageIR."""
        ready, tessdata_dir = _has_live_tesseract(require_vie=True)
        if not ready:
            self.skipTest("Tesseract binary or vie.traineddata not installed in environment.")
        engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=30.0)
        doc_ids = [f"GOLD-SCAN-VN-0{i}" for i in range(1, 7)] + [f"GOLD-SCAN-EN-0{i}" for i in range(1, 7)]

        total_ents = 0
        total_exact_hits = 0
        total_ascii_hits = 0
        doc_ious: List[float] = []

        for doc_id in doc_ids:
            with self.subTest(doc_id=doc_id):
                annot = json.loads((GOLD_SUITE_DIR / "annotations" / f"{doc_id}.json").read_text(encoding="utf-8"))
                pdf_path = GOLD_SUITE_DIR / "pdfs" / f"{doc_id}.pdf"
                with pymupdf.open(str(pdf_path)) as pdf_doc:
                    page = pdf_doc[0]
                    cls_res = classify_page(page, page_number=1)
                    scan_res = extract_scanned_page(page, engine=engine, dpi=300.0)

                self.assertEqual(cls_res.classification, PageClassification.SCANNED_FLATTENED)
                self.assertEqual(scan_res.ocr_status, "OK")
                self.assertEqual(scan_res.quality, PageQuality.OK)
                self.assertGreaterEqual(scan_res.mean_ocr_confidence, 0.85)
                self.assertGreater(abs(scan_res.skew_angle_deg), 0.3)

                norm = normalize_tokens_to_page_text(scan_res.tokens)
                self.assertGreater(len(norm.tokens), 40)

                folded_norm, idx_map = _strip_accents_with_map(norm.text)
                page_entities: List[CanonicalEntity] = []
                ent_gt_map: Dict[str, List[VisualRect]] = {}

                for ent in annot["entities"]:
                    total_ents += 1
                    ent_text = " ".join(ent["text"].split())
                    exact_pat = r"\s+".join(re.escape(w) for w in ent_text.split())
                    exact_matches = [m.span() for m in re.finditer(exact_pat, norm.text)]
                    if exact_matches:
                        total_exact_hits += 1

                    ent_folded, _ = _strip_accents_with_map(ent_text)
                    ascii_pat = r"\s+".join(re.escape(w) for w in ent_folded.split())
                    ascii_matches = [
                        (idx_map[m.start()], idx_map[m.end() - 1] + 1)
                        for m in re.finditer(ascii_pat, folded_norm)
                    ]
                    self.assertTrue(
                        ascii_matches,
                        f"{doc_id}: missed entity {ent_text!r} even after accent folding",
                    )
                    total_ascii_hits += 1

                    gt_rects = [VisualRect(b["x0"], b["y0"], b["x1"], b["y1"]) for b in ent["bounding_boxes"]]
                    use_spans = exact_matches if exact_matches else ascii_matches
                    group_name = _canonical_group_for_label(ent["label"])

                    best_ce: Optional[CanonicalEntity] = None
                    best_iou = -1.0
                    for idx_m, (m_s, m_e) in enumerate(use_spans):
                        ce = CanonicalEntity(
                            entity_id=f"{ent['entity_id']}#{idx_m}",
                            raw_label=ent["label"],
                            canonical_group=group_name,
                            text=ent_text,
                            char_start=m_s,
                            char_end=m_e,
                            score=1.0,
                            source="ocr",
                            model_version="tesseract-gt",
                        )
                        probe = map_entities_to_regions(
                            [ce],
                            norm.tokens,
                            page_number=1,
                            visual_width=cls_res.visual_width,
                            visual_height=cls_res.visual_height,
                        )
                        if not probe.regions:
                            continue
                        vr = VisualRect(*probe.regions[0].visual_rects[0])
                        iou = max(vr.iou(g) for g in gt_rects)
                        if iou > best_iou:
                            best_iou = iou
                            best_ce = ce

                    self.assertIsNotNone(best_ce, f"{doc_id}: failed to map {ent_text!r}")
                    assert best_ce is not None
                    page_entities.append(best_ce)
                    ent_gt_map[best_ce.entity_id] = gt_rects

                reg_res = map_entities_to_regions(
                    page_entities,
                    norm.tokens,
                    page_number=1,
                    visual_width=cls_res.visual_width,
                    visual_height=cls_res.visual_height,
                )
                self.assertEqual(reg_res.unmapped_entity_ids, [])

                _build_page_ir_and_assert_invariants(
                    page_number=1,
                    cls_res=cls_res,
                    quality=scan_res.quality,
                    norm_text=norm.text,
                    norm_tokens=norm.tokens,
                    entities=page_entities,
                    regions=reg_res.regions,
                    warnings=cls_res.warnings + scan_res.warnings + norm.warnings + reg_res.warnings,
                )

                ent_ious: List[float] = []
                for reg in reg_res.regions:
                    gt_rects = ent_gt_map[reg.entity_id]
                    best_iou = max(
                        VisualRect(*vr).iou(g)
                        for vr in reg.visual_rects
                        for g in gt_rects
                    )
                    self.assertGreater(
                        best_iou,
                        0.30,
                        f"{doc_id}: {reg.entity_id} IoU={best_iou:.3f} <= 0.30",
                    )
                    ent_ious.append(best_iou)

                mean_doc_iou = sum(ent_ious) / len(ent_ious)
                doc_ious.append(mean_doc_iou)
                self.assertGreaterEqual(mean_doc_iou, 0.65, f"{doc_id}: avg IoU {mean_doc_iou:.3f} < 0.65")

        self.assertEqual(total_ascii_hits, total_ents)
        self.assertGreaterEqual(total_exact_hits / total_ents, 0.90)
        self.assertGreaterEqual(sum(doc_ious) / len(doc_ious), 0.70)

    def test_adversarial_invisible_3tr_zero_opacity_and_coincident_visible_text(self) -> None:
        """Invisible 3 Tr + fill_opacity=0.0 must be dropped while preserving coincident visible text cleanly."""
        doc = pymupdf.open()
        page = doc.new_page(width=595.0, height=842.0)

        # Standalone invisible layers
        page.insert_text((72.0, 90.0), "HiddenTr3 Layer", fontsize=12, render_mode=3)
        page.insert_text((72.0, 120.0), "HiddenOpacityZero Layer", fontsize=12, fill_opacity=0.0)

        # Coincident identical text at exact same origin (invisible first, visible second)
        page.insert_text((72.0, 160.0), "John Doe", fontsize=12, fill_opacity=0.0)
        page.insert_text((72.0, 160.0), "John Doe", fontsize=12)

        # Coincident DIFFERENT text sharing baseline/origin AND shared '_' position at x~103.34!
        page.insert_text((72.0, 200.0), "FAKE_OCR_TEXT", fontsize=12, render_mode=3)
        page.insert_text((72.0, 200.0), "REAL_VIS_TEXT", fontsize=12)

        # Coincident same word with different font sizes (oversized invisible vs normal visible)
        page.insert_text((72.0, 240.0), "Alice", fontsize=24, render_mode=3)
        page.insert_text((72.0, 240.0), "Alice", fontsize=12)

        cls_res = classify_page(page, page_number=1)
        self.assertEqual(cls_res.classification, PageClassification.NATIVE)
        self.assertTrue(cls_res.has_untrusted_ocr_layer)
        self.assertIn("UNTRUSTED_INVISIBLE_OCR_LAYER", cls_res.warnings)

        nat_res = extract_native_page(page)
        norm = normalize_tokens_to_page_text(nat_res.tokens)
        doc.close()

        extracted_texts = [t.text for t in norm.tokens]
        self.assertEqual(
            extracted_texts,
            ["John", "Doe", "REAL_VIS_TEXT", "Alice"],
            f"Coincident invisible/visible collision corrupted tokens: {extracted_texts}",
        )
        # Also verify Alice's bbox height matches fontsize 12 (~12-16pt), not fontsize 24 (~28-33pt)
        alice_tok = norm.tokens[-1]
        alice_h = alice_tok.visual_bbox[3] - alice_tok.visual_bbox[1]
        self.assertLessEqual(alice_h, 18.0, f"Kept oversized invisible Alice bbox height={alice_h:.2f}")

    def test_adversarial_multiline_and_repeated_identical_pii_both_dtos(self) -> None:
        """Repeated identical 'John Doe' (3x) and wrapped multi-line address map via both DTO types."""
        doc = pymupdf.open()
        page = doc.new_page(width=595.0, height=842.0)
        page.insert_text((72.0, 100.0), "Applicant: John Doe", fontsize=12)
        page.insert_text((72.0, 150.0), "Address: 128 Nguyen Thi", fontsize=12)
        page.insert_text((72.0, 168.0), "Minh Khai, Q1", fontsize=12)
        page.insert_text((72.0, 220.0), "Witness: John Doe,", fontsize=12)
        page.insert_text((72.0, 290.0), "Approver: John Doe.", fontsize=12)

        nat_res = extract_native_page(page)
        norm = normalize_tokens_to_page_text(nat_res.tokens)
        doc.close()

        occurrences = [m.span() for m in re.finditer(r"John Doe", norm.text)]
        self.assertEqual(len(occurrences), 3)

        addr_start = norm.text.index("128 Nguyen Thi")
        addr_end = norm.text.index("Minh Khai, Q1") + len("Minh Khai, Q1")

        # Mix CanonicalEntity and DetectedSpanDTO
        entities = [
            CanonicalEntity(
                entity_id="john-1",
                raw_label="PERSON",
                canonical_group="PERSON",
                text="John Doe",
                char_start=occurrences[0][0],
                char_end=occurrences[0][1],
                score=0.95,
                source="model",
                model_version="1.0",
            ),
            DetectedSpanDTO(
                entity_id="john-2",
                start=occurrences[1][0],
                end=occurrences[1][1],
                raw_label="PERSON",
                canonical_group="PERSON",
                score=0.94,
                source="model",
                model_version="1.0",
            ),
            CanonicalEntity(
                entity_id="john-3",
                raw_label="PERSON",
                canonical_group="PERSON",
                text="John Doe",
                char_start=occurrences[2][0],
                char_end=occurrences[2][1],
                score=0.96,
                source="hybrid",
                model_version="1.0",
            ),
            DetectedSpanDTO(
                entity_id="addr-ml",
                start=addr_start,
                end=addr_end,
                raw_label="STREET",
                canonical_group="ADDRESS",
                score=0.91,
                source="rule",
                model_version="1.0",
            ),
        ]

        res = map_entities_to_regions(entities, norm.tokens, page_number=1, visual_width=595.0, visual_height=842.0)
        self.assertEqual(res.unmapped_entity_ids, [])
        self.assertEqual(len(res.regions), 4)

        y_centers = [0.5 * (r.visual_rects[0][1] + r.visual_rects[0][3]) for r in res.regions[:3]]
        self.assertLess(y_centers[0], y_centers[1])
        self.assertLess(y_centers[1], y_centers[2])
        self.assertGreater(y_centers[1] - y_centers[0], 100.0)
        self.assertGreater(y_centers[2] - y_centers[1], 50.0)

        addr_rects = res.regions[3].visual_rects
        self.assertEqual(len(addr_rects), 2)
        self.assertLess(addr_rects[0][3], addr_rects[1][1])
        # Line 2 ("Minh Khai, Q1") starts at left margin ~72, whereas Line 1 starts after "Address: " (~122)
        self.assertGreater(addr_rects[0][0], addr_rects[1][0] + 30.0)

    def test_adversarial_glued_punctuation_and_partial_word_tokens(self) -> None:
        """Glued tokens ('Email:alice@example.com', 'CCCD:079099001234') map partial sub-spans cleanly."""
        ready, tessdata_dir = _has_live_tesseract(require_vie=True)

        doc = pymupdf.open()
        page = doc.new_page(width=595.0, height=842.0)
        page.insert_text((72.0, 120.0), "Email:alice@example.com", fontsize=16)
        page.insert_text((72.0, 170.0), "CCCD:079099001234", fontsize=16)
        nat_res = extract_native_page(page)
        pix = page.get_pixmap(dpi=300, alpha=False)
        doc.close()

        cases = [("native", nat_res.tokens)]
        if ready:
            engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=30.0)
            scan_doc = pymupdf.open()
            scan_page = scan_doc.new_page(width=595.0, height=842.0)
            scan_page.insert_image(scan_page.rect, stream=pix.tobytes("png"))
            scan_res = extract_scanned_page(scan_page, engine=engine, dpi=300.0)
            scan_doc.close()
            cases.append(("scanned", scan_res.tokens))

        for label, raw_tokens in cases:
            with self.subTest(mode=label):
                norm = normalize_tokens_to_page_text(raw_tokens)
                self.assertIn("alice@example.com", norm.text)
                self.assertIn("079099001234", norm.text)

                e_start = norm.text.index("alice@example.com")
                c_start = norm.text.index("079099001234")
                spans = [
                    CanonicalEntity(
                        entity_id="e-email",
                        raw_label="EMAIL",
                        canonical_group="EMAIL",
                        text="alice@example.com",
                        char_start=e_start,
                        char_end=e_start + len("alice@example.com"),
                        score=0.99,
                        source="rule",
                        model_version="1.0",
                    ),
                    DetectedSpanDTO(
                        entity_id="e-cccd",
                        start=c_start,
                        end=c_start + len("079099001234"),
                        raw_label="IDCARDNUM",
                        canonical_group="ID_NUMBER",
                        score=0.99,
                        source="rule",
                        model_version="1.0",
                    ),
                ]
                mapped = map_entities_to_regions(spans, norm.tokens, visual_width=595.0, visual_height=842.0)
                self.assertEqual(mapped.unmapped_entity_ids, [])
                self.assertEqual(len(mapped.regions), 2)
                self.assertGreater(mapped.regions[0].visual_rects[0][2], mapped.regions[0].visual_rects[0][0])
                self.assertGreater(mapped.regions[1].visual_rects[0][2], mapped.regions[1].visual_rects[0][0])

    @unittest.skipIf(cv2 is None, "opencv-python-headless not installed in environment.")
    def test_adversarial_nonzero_cropbox_mediabox_all_rotations_and_skew_roundtrip(self) -> None:
        """Non-zero MediaBox + CropBox + 0/90/180/270 rotation + +3.5/-4.0 skew round-trips <= 1.5 pt."""
        ready, tessdata_dir = _has_live_tesseract(require_vie=True)
        if not ready:
            self.skipTest("Tesseract binary or vie.traineddata not installed in environment.")
        engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=30.0)
        vis_w, vis_h = 512.0, 672.0
        dpi = 300.0
        scale = dpi / 72.0

        src_doc = pymupdf.open()
        src_page = src_doc.new_page(width=vis_w, height=vis_h)
        lines = [
            (72.0, 120.0, "CONFIDENTIAL RECORD ALPHA"),
            (72.0, 170.0, "SUBJECT John Doe"),
            (72.0, 220.0, "IDNUM 079099001234"),
            (72.0, 270.0, "ARCHIVE SECTION OMEGA"),
        ]
        for x, y, txt in lines:
            src_page.insert_text((x, y), txt, fontsize=18)
        targets = ["CONFIDENTIAL", "ALPHA", "John", "Doe", "079099001234"]
        search_rects = {w: src_page.search_for(w)[0] for w in targets}
        pix = src_page.get_pixmap(dpi=int(dpi), alpha=False)
        img_bgr = cv2.cvtColor(
            np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3),
            cv2.COLOR_RGB2BGR,
        )
        src_doc.close()

        ih, iw = img_bgr.shape[:2]
        max_roundtrip_err = 0.0

        for rot in (0, 90, 180, 270):
            unrot_w = vis_h if rot in (90, 270) else vis_w
            unrot_h = vis_w if rot in (90, 270) else vis_h
            for skew_deg in (3.5, -4.0):
                with self.subTest(rotation=rot, skew=skew_deg):
                    m_apply = cv2.getRotationMatrix2D((iw * 0.5, ih * 0.5), skew_deg, 1.0)
                    skewed = cv2.warpAffine(
                        img_bgr,
                        m_apply,
                        (iw, ih),
                        flags=cv2.INTER_CUBIC,
                        borderMode=cv2.BORDER_CONSTANT,
                        borderValue=(255, 255, 255),
                    )
                    gt_vis: Dict[str, Tuple[float, float, float, float]] = {}
                    for word, sr in search_rects.items():
                        sx0, sy0 = max(0, int(sr.x0 * scale)), max(0, int(sr.y0 * scale))
                        sx1, sy1 = min(iw, int(sr.x1 * scale) + 1), min(ih, int(sr.y1 * scale) + 1)
                        sub = cv2.cvtColor(img_bgr[sy0:sy1, sx0:sx1], cv2.COLOR_BGR2GRAY)
                        ys, xs = np.where(sub < 128)
                        corners = [
                            (sx0 + int(xs.min()), sy0 + int(ys.min())),
                            (sx0 + int(xs.max()) + 1, sy0 + int(ys.min())),
                            (sx0 + int(xs.max()) + 1, sy0 + int(ys.max()) + 1),
                            (sx0 + int(xs.min()), sy0 + int(ys.max()) + 1),
                        ]
                        wpts = [
                            (
                                (m_apply[0, 0] * px + m_apply[0, 1] * py + m_apply[0, 2]) / scale,
                                (m_apply[1, 0] * px + m_apply[1, 1] * py + m_apply[1, 2]) / scale,
                            )
                            for px, py in corners
                        ]
                        gt_vis[word] = (
                            min(p[0] for p in wpts),
                            min(p[1] for p in wpts),
                            max(p[0] for p in wpts),
                            max(p[1] for p in wpts),
                        )

                    if rot == 0:
                        unrot_bgr = skewed
                    elif rot == 90:
                        unrot_bgr = cv2.rotate(skewed, cv2.ROTATE_90_COUNTERCLOCKWISE)
                    elif rot == 180:
                        unrot_bgr = cv2.rotate(skewed, cv2.ROTATE_180)
                    else:
                        unrot_bgr = cv2.rotate(skewed, cv2.ROTATE_90_CLOCKWISE)

                    ok, png_buf = cv2.imencode(".png", unrot_bgr)
                    self.assertTrue(ok)

                    out_doc = pymupdf.open()
                    out_p = out_doc.new_page(width=unrot_w + 150.0, height=unrot_h + 150.0)
                    out_doc.xref_set_key(
                        out_p.xref,
                        "MediaBox",
                        f"[100 100 {100.0 + unrot_w + 150.0} {100.0 + unrot_h + 150.0}]",
                    )
                    out_doc.xref_set_key(
                        out_p.xref,
                        "CropBox",
                        f"[150 160 {150.0 + unrot_w} {160.0 + unrot_h}]",
                    )
                    reloaded_bytes = out_doc.tobytes()
                    out_doc.close()

                    work_doc = pymupdf.open(stream=reloaded_bytes, filetype="pdf")
                    work_p = work_doc[0]
                    work_p.insert_image(work_p.rect, stream=png_buf.tobytes())
                    work_p.set_rotation(rot)

                    scan_res = extract_scanned_page(work_p, engine=engine, dpi=dpi)
                    self.assertEqual(scan_res.ocr_status, "OK")
                    self.assertEqual(scan_res.transforms.rotation_deg, rot)
                    self.assertAlmostEqual(scan_res.skew_angle_deg, skew_deg, delta=0.25)

                    tok_by_text = {t.text: t for t in scan_res.tokens}
                    for word, exp_vis in gt_vis.items():
                        self.assertIn(word, tok_by_text, f"Missing {word} at rot={rot}, skew={skew_deg}")
                        got_vis = tuple(tok_by_text[word].visual_bbox)
                        err = max(abs(a - b) for a, b in zip(got_vis, exp_vis))
                        max_roundtrip_err = max(max_roundtrip_err, err)
                        self.assertLessEqual(err, 1.5, f"{word} rot={rot} skew={skew_deg} err={err:.3f}")

                        # Verify full unrotated <-> visual <-> ISO PDF user <-> normalizer round-trip
                        unrot_r = visual_to_unrot_rect(got_vis, unrot_w, unrot_h, rot)
                        back_vis = unrot_to_visual_rect(unrot_r, unrot_w, unrot_h, rot)
                        for a, b in zip(back_vis.as_tuple(), got_vis):
                            self.assertAlmostEqual(a, b, places=4)

                        vis_via_norm = normalize_bbox_to_visual(
                            unrot_r.as_tuple(), scan_res.transforms, source_space="unrotated"
                        )
                        for a, b in zip(vis_via_norm.as_tuple(), got_vis):
                            self.assertAlmostEqual(a, b, places=4)

                        pdf_user = unrot_to_pdf_user_rect(unrot_r, scan_res.transforms)
                        unrot_from_pdf = pdf_user_to_unrot_rect(pdf_user, scan_res.transforms)
                        for a, b in zip(unrot_from_pdf.as_tuple(), unrot_r.as_tuple()):
                            self.assertAlmostEqual(a, b, places=4)
                        if rot == 0:
                            pymupdf_pdf = pymupdf.Rect(*unrot_r.as_tuple()) * (~work_p.transformation_matrix)
                            for a, b in zip(
                                pdf_user,
                                (pymupdf_pdf.x0, pymupdf_pdf.y0, pymupdf_pdf.x1, pymupdf_pdf.y1),
                            ):
                                self.assertAlmostEqual(a, b, places=3)
                    work_doc.close()

        self.assertLessEqual(max_roundtrip_err, 1.5)

    def test_tesseract_engine_missing_binary_timeout_and_blank_statuses(self) -> None:
        """TesseractOcrEngine must cleanly report ERROR, TIMEOUT, and EMPTY without crashing."""
        ready, tessdata_dir = _has_live_tesseract(require_vie=True)
        blank = np.full((300, 300, 3), 255, dtype=np.uint8)

        # 1. Missing binary -> ERROR
        missing_engine = TesseractOcrEngine(tesseract_cmd=r"C:\nonexistent_dir\missing_tesseract.exe")
        err_res = missing_engine.recognize_image(blank)
        self.assertEqual(err_res.status, "ERROR")
        self.assertEqual(err_res.words, [])
        self.assertIn("OCR_ENGINE_ERROR", err_res.warnings)

        # 2. Mocked Timeout -> TIMEOUT (works without OS tesseract binary)
        real_engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=15.0)
        with mock.patch("app.ocr.tesseract_engine._resolve_tesseract_cmd", return_value="tesseract"):
            real_engine.tesseract_cmd = real_engine.tesseract_cmd or "tesseract"
            with mock.patch(
                "app.ocr.tesseract_engine.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["tesseract"], timeout=0.01),
            ):
                to_mock = real_engine.recognize_image(blank, timeout_sec=0.01)
        self.assertEqual(to_mock.status, "TIMEOUT")
        self.assertEqual(to_mock.warnings, ["OCR_TIMEOUT"])

        if not ready:
            return

        # 3. Invalid language on real binary -> non-zero exit -> ERROR
        real_engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=15.0)
        bad_lang_res = real_engine.recognize_image(blank, lang="zzz_nonexistent_lang")
        self.assertEqual(bad_lang_res.status, "ERROR")
        self.assertIn("OCR_ENGINE_ERROR", bad_lang_res.warnings)
        self.assertTrue(bad_lang_res.error_message)

        pil_sample = Image.new("RGB", (600, 600), (255, 255, 255))
        ImageDraw.Draw(pil_sample).text((40, 200), "TIMEOUT TEST", fill=(0, 0, 0))
        to_real = real_engine.recognize_image(pil_sample, timeout_sec=0.001)
        self.assertEqual(to_real.status, "TIMEOUT")
        self.assertEqual(to_real.warnings, ["OCR_TIMEOUT"])

        # 4. Blank white image -> EMPTY
        empty_np = real_engine.recognize_image(blank)
        self.assertEqual(empty_np.status, "EMPTY")
        self.assertEqual(empty_np.words, [])
        self.assertIn("EMPTY_IMAGE_PAGE", empty_np.warnings)

        empty_pil = real_engine.recognize_image(Image.new("RGB", (300, 300), (255, 255, 255)))
        self.assertEqual(empty_pil.status, "EMPTY")
        self.assertIn("EMPTY_IMAGE_PAGE", empty_pil.warnings)

    def test_r54_strict_module_isolation_ast_and_subprocess(self) -> None:
        """app.ocr, tesseract_engine, normalizer, region_mapper must keep pymupdf, fitz, cv2 out of AST & sys.modules."""
        forbidden_libs = ("pymupdf", "fitz", "cv2")
        target_files = {
            "app.ocr": REPO_ROOT / "app" / "ocr" / "__init__.py",
            "app.ocr.tesseract_engine": REPO_ROOT / "app" / "ocr" / "tesseract_engine.py",
            "app.ocr.normalizer": REPO_ROOT / "app" / "ocr" / "normalizer.py",
            "app.ocr.region_mapper": REPO_ROOT / "app" / "ocr" / "region_mapper.py",
        }

        ast_violations: List[str] = []
        for mod_name, file_path in target_files.items():
            tree = ast.parse(file_path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0].lower()
                        if top in forbidden_libs:
                            ast_violations.append(f"{mod_name}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    top = (node.module or "").split(".")[0].lower()
                    if top in forbidden_libs:
                        ast_violations.append(f"{mod_name}: from {node.module} import ...")

        subprocess_violations: List[str] = []
        for mod_name in target_files:
            probe = (
                f"import sys, {mod_name}; "
                "found = [m for m in ('pymupdf', 'fitz', 'cv2') if m in sys.modules]; "
                "assert not found, ','.join(found)"
            )
            proc = subprocess.run(
                [sys.executable, "-c", probe],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                subprocess_violations.append(f"{mod_name}: {(proc.stderr or proc.stdout).strip()}")

        self.assertEqual(
            ast_violations + subprocess_violations,
            [],
            f"R5.4 isolation violations: AST={ast_violations}, Subprocess={subprocess_violations}",
        )

    def test_classifier_handles_none_opacity_in_texttrace(self) -> None:
        """classify_page must guard opacity=None in get_texttrace() just like native_extractor does."""

        class _TraceNoneOpacityPage:
            number = 0
            cropbox = pymupdf.Rect(0, 0, 595, 842)
            mediabox = pymupdf.Rect(0, 0, 595, 842)
            rect = pymupdf.Rect(0, 0, 595, 842)
            rotation = 0

            def get_texttrace(self):
                return [{"type": 0, "opacity": None, "chars": [(65, 0, (72, 100), (72, 88, 80, 100))]}]

            def get_image_info(self, xrefs=False):
                return []

            def get_drawings(self):
                return []

        res = classify_page(_TraceNoneOpacityPage(), page_number=1)  # type: ignore[arg-type]
        self.assertEqual(res.classification, PageClassification.NATIVE)
        self.assertEqual(res.metrics.visible_chars, 1)

    def test_native_nonzero_mediabox_cropbox_0_and_180_e2e(self) -> None:
        """Native PDF with non-zero MediaBox and CropBox != MediaBox at 0 and 180 deg maps within <= 1.5 pt."""
        for rot in (0, 180):
            with self.subTest(rotation=rot):
                doc = pymupdf.open()
                page = doc.new_page(width=612.0, height=792.0)
                pos = (400.0, 400.0) if rot == 180 else (200.0, 220.0)
                page.insert_text(pos, "Alice Mercer", fontsize=14, rotate=rot)
                page.insert_text((20.0, 20.0), "OUTSIDE_CROP", fontsize=12, rotate=rot)
                doc.xref_set_key(page.xref, "MediaBox", "[100 100 712 892]")
                doc.xref_set_key(page.xref, "CropBox", "[150 160 662 832]")
                raw_bytes = doc.tobytes()
                doc.close()

                with pymupdf.open(stream=raw_bytes, filetype="pdf") as work_doc:
                    wp = work_doc[0]
                    wp.set_rotation(rot)
                    cls_res = classify_page(wp, page_number=1)
                    nat_res = extract_native_page(wp)
                    norm = normalize_tokens_to_page_text(nat_res.tokens)

                    self.assertEqual(cls_res.classification, PageClassification.NATIVE)
                    self.assertEqual(norm.text, "Alice Mercer")
                    prev_sgh = bool(pymupdf.TOOLS.set_small_glyph_heights(None))
                    pymupdf.TOOLS.set_small_glyph_heights(True)
                    try:
                        sr_full = [r * wp.rotation_matrix for r in wp.search_for("Alice Mercer")]
                    finally:
                        pymupdf.TOOLS.set_small_glyph_heights(prev_sgh)
                    self.assertEqual(len(sr_full), 1)
                    exp = sr_full[0]

                    ce = CanonicalEntity(
                        entity_id="alice-1",
                        raw_label="PERSON",
                        canonical_group="PERSON",
                        text="Alice Mercer",
                        char_start=0,
                        char_end=len("Alice Mercer"),
                        score=1.0,
                        source="rule",
                        model_version="1.0",
                    )
                    rr = map_entities_to_regions(
                        [ce],
                        norm.tokens,
                        page_number=1,
                        visual_width=cls_res.visual_width,
                        visual_height=cls_res.visual_height,
                    )
                    self.assertEqual(len(rr.regions), 1)
                    self.assertEqual(len(rr.regions[0].visual_rects), 1)
                    got = rr.regions[0].visual_rects[0]
                    err = max(abs(a - b) for a, b in zip(got, (exp.x0, exp.y0, exp.x1, exp.y1)))
                    self.assertLessEqual(err, 1.5)


if __name__ == "__main__":
    unittest.main()
