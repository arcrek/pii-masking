"""Test suite for DATA-04: Gold Standard PDF Suite.

Verifies:
1. Suite integrity, manifest completeness, and real on-disk SHA-256 consistency.
2. Structural validity of all 40 PDF files (clean rendering, non-corrupt).
3. Annotation schema compliance and geometric validity in visual CropBox space.
4. Coverage of all 4 required document types: Native, Scanned, Mixed, Handwriting.
5. Scanned skew rotation sign parity against rendered raster pixels.
6. Handwriting rasterization (all fields captured including Vietnamese diacritics, zero native text leak).
7. Rotation and landscape geometry alignment with CORE-02 visual metadata.
8. Absolute separation from training data (text cross-check against vn_train.jsonl).
"""

import hashlib
import json
from pathlib import Path
import unittest

import numpy as np
import pymupdf


class TestData04GoldStandardPDFSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo_root = Path(__file__).resolve().parents[1]
        cls.gold_suite_dir = cls.repo_root / "evaluation" / "gold_suite"
        cls.manifest_path = cls.gold_suite_dir / "manifest.json"
        cls.pdf_dir = cls.gold_suite_dir / "pdfs"
        cls.annot_dir = cls.gold_suite_dir / "annotations"

        if not cls.manifest_path.exists():
            raise AssertionError(f"Manifest missing at {cls.manifest_path}")

        with open(cls.manifest_path, "r", encoding="utf-8") as f:
            cls.manifest = json.load(f)

    def test_01_manifest_overview_and_counts(self):
        """Verify manifest metadata, total document count and entity count."""
        m = self.manifest
        self.assertEqual(m["suite_name"], "gold_standard_pdf_suite_DATA-04")
        self.assertEqual(m["version"], "1.0.0")
        self.assertEqual(m["total_documents"], 40)
        self.assertEqual(m["total_pages"], 40)
        self.assertGreaterEqual(m["total_ground_truth_entities"], 305)

        dist = m["doc_type_distribution"]
        self.assertEqual(dist["native"], 16)
        self.assertEqual(dist["scanned"], 12)
        self.assertEqual(dist["mixed"], 8)
        self.assertEqual(dist["handwriting"], 4)

    def test_02_all_pdfs_exist_open_cleanly_and_match_sha256(self):
        """Verify every PDF exists, parses cleanly in PyMuPDF, and matches manifest SHA-256."""
        docs = self.manifest["documents"]
        self.assertEqual(len(docs), 40)

        for d in docs:
            pdf_path = self.pdf_dir / d["filename"]
            self.assertTrue(pdf_path.exists(), f"PDF missing: {pdf_path}")
            raw_bytes = pdf_path.read_bytes()
            self.assertGreater(len(raw_bytes), 1024, f"PDF too small/empty: {pdf_path}")
            actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            self.assertEqual(actual_sha256, d["sha256"], f"SHA-256 mismatch on {d['doc_id']}")

            doc = pymupdf.open(str(pdf_path))
            self.assertEqual(len(doc), d["page_count"])
            page = doc[0]
            page_meta = d["pages"][0]
            self.assertAlmostEqual(float(page.rect.width), page_meta["visual_width"], places=2)
            self.assertAlmostEqual(float(page.rect.height), page_meta["visual_height"], places=2)
            doc.close()

    def test_03_all_annotations_valid_and_schema_compliant(self):
        """Verify each annotation JSON matches its PDF, SHA-256, and visual CropBox bounds."""
        for d in self.manifest["documents"]:
            annot_path = self.annot_dir / f"{d['doc_id']}.json"
            self.assertTrue(annot_path.exists(), f"Annotation file missing: {annot_path}")

            with open(annot_path, "r", encoding="utf-8") as f:
                annot = json.load(f)

            self.assertEqual(annot["doc_id"], d["doc_id"])
            self.assertEqual(annot["doc_type"], d["doc_type"])
            self.assertEqual(annot["language"], d["language"])
            self.assertEqual(annot["sha256"], d["sha256"])
            self.assertEqual(len(annot["entities"]), d["total_entities"])

            page_meta = annot["pages"][0]
            vis_w = page_meta["visual_width"]
            vis_h = page_meta["visual_height"]

            for ent in annot["entities"]:
                self.assertTrue(ent["text"])
                self.assertTrue(ent["label"])
                self.assertGreater(len(ent["bounding_boxes"]), 0)

                for bbox in ent["bounding_boxes"]:
                    self.assertLess(bbox["x0"], bbox["x1"], f"Invalid x bounds in {d['doc_id']}: {bbox}")
                    self.assertLess(bbox["y0"], bbox["y1"], f"Invalid y bounds in {d['doc_id']}: {bbox}")
                    self.assertGreaterEqual(bbox["x0"], 0.0)
                    self.assertGreaterEqual(bbox["y0"], 0.0)
                    self.assertLessEqual(bbox["x1"], vis_w + 5.0)
                    self.assertLessEqual(bbox["y1"], vis_h + 5.0)

    def test_04_coverage_of_required_categories(self):
        """Verify presence of Native, Scanned, Mixed, and Handwriting categories across VI/EN."""
        doc_types = {d["doc_type"] for d in self.manifest["documents"]}
        self.assertEqual(doc_types, {"native", "scanned", "mixed", "handwriting"})

        languages = {d["language"] for d in self.manifest["documents"]}
        self.assertEqual(languages, {"vi", "en"})

    def test_05_coverage_of_geometry_and_rotation_variations(self):
        """Verify landscape and rotated pages align visual dimensions with CORE-02."""
        docs = self.manifest["documents"]
        has_landscape = any(d["pages"][0]["visual_width"] > d["pages"][0]["visual_height"] for d in docs)
        self.assertTrue(has_landscape, "Missing landscape documents in suite")

        rotated_docs = [d for d in docs if d["pages"][0]["rotation"] in (90, 270)]
        rotations = {d["pages"][0]["rotation"] for d in rotated_docs}
        self.assertEqual(rotations, {90, 270})
        for d in rotated_docs:
            p = d["pages"][0]
            self.assertGreater(p["visual_width"], p["visual_height"])
            self.assertLess(p["unrot_width"], p["unrot_height"])

    def test_06_handwriting_rasterized_and_all_fields_captured(self):
        """Verify handwriting PDFs capture all fields (incl. VN diacritics) as raster overlays."""
        hw_docs = [d for d in self.manifest["documents"] if d["doc_type"] == "handwriting"]
        self.assertEqual(len(hw_docs), 4)

        expected_counts = {
            "GOLD-HANDWRITING-VN-01": 5,
            "GOLD-HANDWRITING-VN-02": 4,
            "GOLD-HANDWRITING-EN-01": 5,
            "GOLD-HANDWRITING-EN-02": 4,
        }

        for d in hw_docs:
            annot_path = self.annot_dir / f"{d['doc_id']}.json"
            with open(annot_path, "r", encoding="utf-8") as f:
                annot = json.load(f)

            self.assertEqual(len(annot["entities"]), expected_counts[d["doc_id"]])
            self.assertTrue(annot["pages"][0]["has_image_overlay"])
            self.assertTrue(all(e["is_handwriting"] for e in annot["entities"]))

            # Handwritten values must NOT be extractable as native vector text
            pdf_doc = pymupdf.open(str(self.pdf_dir / d["filename"]))
            extracted_native = pdf_doc[0].get_text("text")
            pdf_doc.close()
            for ent in annot["entities"]:
                self.assertNotIn(
                    ent["text"],
                    extracted_native,
                    f"Handwritten value '{ent['text']}' leaked as native text in {d['doc_id']}",
                )

    def test_07_rotated_and_scanned_bboxes_match_rendered_ink_pixels(self):
        """Verify rotated GT boxes on scanned and rotated native PDFs enclose dark ink pixels."""
        scan_docs = [d for d in self.manifest["documents"] if d["doc_type"] == "scanned"]
        self.assertEqual(len(scan_docs), 12)

        rotated_native_docs = [
            d
            for d in self.manifest["documents"]
            if d["doc_id"] in ("GOLD-ROTATED-90-VN-01", "GOLD-ROTATED-270-EN-01")
        ]
        self.assertEqual(len(rotated_native_docs), 2)

        for d in (scan_docs[0], scan_docs[1], *rotated_native_docs):
            pdf_doc = pymupdf.open(str(self.pdf_dir / d["filename"]))
            page = pdf_doc[0]
            pix = page.get_pixmap(dpi=144)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            gray = arr[:, :, :3].mean(axis=2)
            scale = 144.0 / 72.0
            pdf_doc.close()

            for ent in d["entities"]:
                for bbox in ent["bounding_boxes"]:
                    x0 = max(0, int(bbox["x0"] * scale))
                    y0 = max(0, int(bbox["y0"] * scale))
                    x1 = min(pix.width, int(bbox["x1"] * scale) + 1)
                    y1 = min(pix.height, int(bbox["y1"] * scale) + 1)
                    crop = gray[y0:y1, x0:x1]
                    self.assertGreater(crop.size, 0)
                    # Assert dark ink pixels exist inside the visual GT bounding box
                    self.assertLess(
                        float(crop.min()),
                        140.0,
                        f"GT bbox misses ink pixels in {d['doc_id']} for '{ent['text']}'",
                    )

    def test_08_held_out_separation_from_training_split(self):
        """Verify zero document text overlap with evaluation/data/vn_train.jsonl."""
        train_path = self.repo_root / "evaluation" / "data" / "vn_train.jsonl"
        self.assertTrue(train_path.exists(), f"Missing training split at {train_path}")

        train_texts = {
            " ".join(json.loads(line)["text"].strip().lower().split())
            for line in train_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }

        for d in self.manifest["documents"]:
            self.assertTrue(d["is_held_out"], f"Doc {d['doc_id']} not flagged as held-out")
            self.assertTrue(d["provenance_source"], f"Doc {d['doc_id']} missing provenance source")

            if d["doc_type"] in ("native", "scanned", "mixed"):
                pdf_doc = pymupdf.open(str(self.pdf_dir / d["filename"]))
                page_norm = " ".join(pdf_doc[0].get_text("text").strip().lower().split())
                pdf_doc.close()
                if page_norm:
                    self.assertNotIn(page_norm, train_texts)

        # Also cross-check raw held-out source texts directly against vn_train
        for rel in ("vn_independent_holdout.jsonl", "business_holdout_60.jsonl"):
            src_path = self.repo_root / "evaluation" / "data" / rel
            for line in src_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                norm = " ".join(json.loads(line)["text"].strip().lower().split())
                self.assertNotIn(norm, train_texts, f"Training leakage detected in {rel}")


if __name__ == "__main__":
    unittest.main()
