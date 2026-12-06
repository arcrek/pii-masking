"""Unit and contract validation tests for Phase 1 (CORE-01, CORE-02, CORE-03)."""

from __future__ import annotations

import math
import re
import sqlite3
import unittest

try:
    import cv2  # type: ignore[import-not-found]
    import numpy as np
except ImportError:  # pragma: no cover - optional until Phase 2 runtime deps
    cv2 = None
    np = None

from pydantic import ValidationError

from app.contracts.api import (
    ApiErrorResponse,
    DocumentUploadResponse,
    ExportRequest,
    ExportResponse,
    JobStatusResponse,
    RegionUpdatePayload,
    ReviewLockRequest,
    ReviewRevisionCreateRequest,
    ReviewRevisionResponse,
)
from app.contracts.document_ir import (
    CanonicalEntity,
    PageClassification,
    PageIR,
    PageQuality,
    RegionPayload,
    TokenIR,
)
from app.contracts.geometry import (
    AffineMatrix2D,
    UnrotRect,
    VisualRect,
    build_page_transforms,
    clamp_and_pad_rect,
    merge_line_rects,
    ocr_bbox_to_visual_rect,
    ocr_quad_to_visual_rect,
    pdf_user_to_unrot_rect,
    unrot_to_pdf_user_rect,
    unrot_to_visual_rect,
    visual_to_unrot_rect,
)
from app.contracts.pii_taxonomy import (
    EXCLUDED_LABELS,
    TAXONOMY_VERSION,
    CanonicalGroup,
    map_raw_label,
)
from app.db.models import SQL_SCHEMA_DDL
from evaluation.metrics import GRAVITEE_25_LABELS
from evaluation.prepare_vn_data import OPENPII_19_LABELS


class TestPhase01Contracts(unittest.TestCase):
    """Test suite ensuring strict cross-module contracts and invariants."""

    def test_core01_taxonomy_version_and_groups(self) -> None:
        self.assertEqual(TAXONOMY_VERSION, "1.0.0")
        groups = {g.value for g in CanonicalGroup}
        expected_groups = {"PERSON", "EMAIL", "PHONE", "ADDRESS", "DATE", "ID_NUMBER"}
        self.assertEqual(groups, expected_groups)
        self.assertIsInstance(EXCLUDED_LABELS, set)
        self.assertIn("URL", EXCLUDED_LABELS)

    def test_core01_vietnamese_19_labels_exhaustive_coverage(self) -> None:
        """Every label in OPENPII_19_LABELS must map to CanonicalGroup or EXCLUDED_LABELS."""
        for label in OPENPII_19_LABELS:
            group, is_excluded = map_raw_label(label, strict=True)
            self.assertTrue(
                (group is not None and not is_excluded) or (group is None and is_excluded),
                f"Vietnamese label {label} must either map to CanonicalGroup or be explicitly excluded",
            )

    def test_core01_english_25_labels_exhaustive_coverage(self) -> None:
        """Every label in GRAVITEE_25_LABELS must map to CanonicalGroup or EXCLUDED_LABELS."""
        for label in GRAVITEE_25_LABELS:
            group, is_excluded = map_raw_label(label, strict=True)
            self.assertTrue(
                (group is not None and not is_excluded) or (group is None and is_excluded),
                f"English label {label} must either map to CanonicalGroup or be explicitly excluded",
            )

    def test_core01_strict_mode_rejects_unknown_label(self) -> None:
        with self.assertRaises(ValueError):
            map_raw_label("UNKNOWN_RANDOM_LABEL", strict=True)

    def test_core02_geometry_corner_coordinates(self) -> None:
        """Verify concrete corner-coordinate mappings for 0, 90, 180, 270 clockwise rotations.

        Cross-checks PyMuPDF coordinate convention on page (W=612, H=792):
        - 0 deg:   Identity mapping
        - 90 deg:  vx = H - uy, vy = ux
        - 180 deg: vx = W - ux, vy = H - uy
        - 270 deg: vx = uy,     vy = W - ux
        """
        page_w = 612.0
        page_h = 792.0
        unrot = UnrotRect(0.0, 0.0, 100.0, 50.0)

        # 0 deg CW
        v0 = unrot_to_visual_rect(unrot, page_w, page_h, rotation_deg=0)
        self.assertEqual((v0.x0, v0.y0, v0.x1, v0.y1), (0.0, 0.0, 100.0, 50.0))
        u0 = visual_to_unrot_rect(v0, page_w, page_h, rotation_deg=0)
        self.assertEqual((u0.x0, u0.y0, u0.x1, u0.y1), (0.0, 0.0, 100.0, 50.0))

        # 90 deg CW (vx = H - uy, vy = ux):
        # vx0 = 792 - 50 = 742, vx1 = 792 - 0 = 792
        # vy0 = 0, vy1 = 100
        v90 = unrot_to_visual_rect(unrot, page_w, page_h, rotation_deg=90)
        self.assertEqual((v90.x0, v90.y0, v90.x1, v90.y1), (742.0, 0.0, 792.0, 100.0))
        u90 = visual_to_unrot_rect(v90, page_w, page_h, rotation_deg=90)
        self.assertEqual((u90.x0, u90.y0, u90.x1, u90.y1), (0.0, 0.0, 100.0, 50.0))

        # 180 deg CW (vx = W - ux, vy = H - uy):
        # vx0 = 612 - 100 = 512, vx1 = 612 - 0 = 612
        # vy0 = 792 - 50 = 742, vy1 = 792 - 0 = 792
        v180 = unrot_to_visual_rect(unrot, page_w, page_h, rotation_deg=180)
        self.assertEqual((v180.x0, v180.y0, v180.x1, v180.y1), (512.0, 742.0, 612.0, 792.0))
        u180 = visual_to_unrot_rect(v180, page_w, page_h, rotation_deg=180)
        self.assertEqual((u180.x0, u180.y0, u180.x1, u180.y1), (0.0, 0.0, 100.0, 50.0))

        # 270 deg CW (vx = uy, vy = W - ux):
        # vx0 = 0, vx1 = 50
        # vy0 = 612 - 100 = 512, vy1 = 612 - 0 = 612
        v270 = unrot_to_visual_rect(unrot, page_w, page_h, rotation_deg=270)
        self.assertEqual((v270.x0, v270.y0, v270.x1, v270.y1), (0.0, 512.0, 50.0, 612.0))
        u270 = visual_to_unrot_rect(v270, page_w, page_h, rotation_deg=270)
        self.assertEqual((u270.x0, u270.y0, u270.x1, u270.y1), (0.0, 0.0, 100.0, 50.0))

    def test_core02_geometry_roundtrip_all_rotations(self) -> None:
        """Verify round-trip coordinate preservation across 0, 90, 180, 270 rotations."""
        page_w = 612.0
        page_h = 792.0

        test_rects = [
            (50.0, 100.0, 200.0, 150.0),
            (0.0, 0.0, 100.0, 50.0),
            (300.0, 500.0, 500.0, 700.0),
        ]

        for rot in (0, 90, 180, 270):
            vis_w = page_h if rot in (90, 270) else page_w
            vis_h = page_w if rot in (90, 270) else page_h

            for rect in test_rects:
                v_rect = VisualRect(
                    min(rect[0], vis_w - 50),
                    min(rect[1], vis_h - 50),
                    min(rect[2], vis_w),
                    min(rect[3], vis_h),
                )

                unrot = visual_to_unrot_rect(v_rect, page_w, page_h, rotation_deg=rot)
                roundtrip = unrot_to_visual_rect(unrot, page_w, page_h, rotation_deg=rot)

                self.assertAlmostEqual(v_rect.x0, roundtrip.x0, places=2)
                self.assertAlmostEqual(v_rect.y0, roundtrip.y0, places=2)
                self.assertAlmostEqual(v_rect.x1, roundtrip.x1, places=2)
                self.assertAlmostEqual(v_rect.y1, roundtrip.y1, places=2)

    def test_core02_clamp_and_pad(self) -> None:
        rect = VisualRect(10.0, 10.0, 50.0, 50.0)
        padded = clamp_and_pad_rect(rect, max_width=100.0, max_height=100.0, padding=2.0)
        self.assertEqual((padded.x0, padded.y0, padded.x1, padded.y1), (8.0, 8.0, 52.0, 52.0))

        # Check edge clamping
        edge_rect = VisualRect(1.0, 1.0, 99.0, 99.0)
        clamped = clamp_and_pad_rect(edge_rect, max_width=100.0, max_height=100.0, padding=5.0)
        self.assertEqual((clamped.x0, clamped.y0, clamped.x1, clamped.y1), (0.0, 0.0, 100.0, 100.0))

        # Out of bounds rect must clamp safely and never invert bounds
        out_rect = VisualRect(500.0, 600.0, 700.0, 800.0)
        clamped_out = clamp_and_pad_rect(out_rect, max_width=300.0, max_height=400.0)
        self.assertLessEqual(clamped_out.x0, clamped_out.x1)
        self.assertLessEqual(clamped_out.y0, clamped_out.y1)
        self.assertEqual((clamped_out.x0, clamped_out.y0, clamped_out.x1, clamped_out.y1), (300.0, 400.0, 300.0, 400.0))

    def test_core02_document_ir_serialization(self) -> None:
        token = TokenIR(
            token_id=0,
            text="Nguyen",
            char_start=0,
            char_end=6,
            visual_bbox=[50.0, 50.0, 100.0, 65.0],
            source="native",
        )
        entity = CanonicalEntity(
            entity_id="e-001",
            raw_label="GIVENNAME",
            canonical_group="PERSON",
            text="Nguyen",
            char_start=0,
            char_end=6,
            score=0.98,
            source="rule",
            model_version="1.0.0",
        )
        page = PageIR(
            page_number=1,
            classification=PageClassification.NATIVE,
            quality=PageQuality.OK,
            unrot_width=595.0,
            unrot_height=842.0,
            visual_width=595.0,
            visual_height=842.0,
            rotation_deg=0,
            cropbox=[0.0, 0.0, 595.0, 842.0],
            tokens=[token],
            entities=[entity],
        )

        d = page.to_dict()
        self.assertEqual(d["page_number"], 1)
        self.assertEqual(d["classification"], "NATIVE")
        self.assertEqual(len(d["tokens"]), 1)
        self.assertEqual(d["tokens"][0]["text"], "Nguyen")
        self.assertEqual(d["entities"][0]["canonical_group"], "PERSON")

    def test_core03_database_ddl_and_partial_indexes(self) -> None:
        self.assertIn("uq_one_draft_per_doc", SQL_SCHEMA_DDL)
        self.assertIn("uq_jobs_active_idempotency", SQL_SCHEMA_DDL)
        self.assertIn("idx_jobs_active ON jobs (status, available_at)", SQL_SCHEMA_DDL)
        self.assertIn("deleted_at TIMESTAMP WITH TIME ZONE", SQL_SCHEMA_DDL)
        self.assertIn("max_attempts INTEGER NOT NULL DEFAULT 3", SQL_SCHEMA_DDL)

    def test_core03_database_ddl_sqlite_syntax_execution(self) -> None:
        """Validate that all DDL statements in SQL_SCHEMA_DDL execute cleanly in a SQL engine."""
        ddl_sqlite = SQL_SCHEMA_DDL
        ddl_sqlite = re.sub(r"TIMESTAMP WITH TIME ZONE", "TEXT", ddl_sqlite, flags=re.IGNORECASE)
        ddl_sqlite = re.sub(r"JSONB", "TEXT", ddl_sqlite, flags=re.IGNORECASE)
        ddl_sqlite = re.sub(r"UUID", "TEXT", ddl_sqlite, flags=re.IGNORECASE)
        ddl_sqlite = re.sub(r"BYTEA", "BLOB", ddl_sqlite, flags=re.IGNORECASE)
        ddl_sqlite = re.sub(r"BOOLEAN", "INTEGER", ddl_sqlite, flags=re.IGNORECASE)
        ddl_sqlite = re.sub(r"DOUBLE PRECISION", "REAL", ddl_sqlite, flags=re.IGNORECASE)

        conn = sqlite3.connect(":memory:")
        cursor = conn.cursor()
        statements = [s.strip() for s in ddl_sqlite.split(";") if s.strip()]
        executed = 0
        for stmt in statements:
            cursor.execute(stmt)
            executed += 1
        self.assertGreater(executed, 10)
        conn.close()

    def test_contracts_dto_serialization_and_defaults(self) -> None:
        """Verify API and IR DTOs instantiate, have correct defaults, and serialize."""
        region = RegionPayload(
            region_id="reg-001",
            entity_id="ent-001",
            canonical_group="PERSON",
            visual_rects=[[10.0, 10.0, 100.0, 50.0]],
        )
        self.assertEqual(region.status, "PROPOSED")
        r_dict = region.to_dict()
        self.assertEqual(r_dict["status"], "PROPOSED")

        err = ApiErrorResponse(error_code="UNAUTHORIZED", message="Invalid token")
        self.assertEqual(err.to_dict()["error_code"], "UNAUTHORIZED")

        upload = DocumentUploadResponse(
            document_id="doc-001",
            filename="sample.pdf",
            file_size_bytes=1024,
            status="PENDING_INTAKE",
            created_at="2026-11-28T10:00:00Z",
            job_id="job-01",
        )
        self.assertEqual(upload.to_dict()["document_id"], "doc-001")

        export = ExportResponse(
            export_id="exp-01",
            document_id="doc-001",
            revision_no=1,
            download_url="/api/v1/download/exp-01",
            sha256_checksum="abc123",
            verification_status="PASS",
            created_at="2026-11-28T10:00:00Z",
        )
        self.assertEqual(export.to_dict()["verification_status"], "PASS")

        job = JobStatusResponse(
            job_id="job-02",
            document_id="doc-001",
            job_type="ANALYZE",
            status="RUNNING",
            attempt=1,
            max_attempts=3,
        )
        self.assertEqual(job.to_dict()["status"], "RUNNING")

    def test_core02_nonzero_cropbox_pymupdf_parity_and_iso_user_space(self) -> None:
        """Verify non-zero CropBox + rotation parity with PyMuPDF and ISO 32000-1 round-trips."""
        import pymupdf

        mediabox = [0.0, 0.0, 612.0, 792.0]
        cropbox = [50.0, 60.0, 562.0, 732.0]
        unrot_w = cropbox[2] - cropbox[0]
        unrot_h = cropbox[3] - cropbox[1]
        sample_unrot = UnrotRect(100.0, 120.0, 200.0, 160.0)

        doc = pymupdf.open()
        for rot in (0, 90, 180, 270):
            page = doc.new_page(width=612.0, height=792.0)
            page.set_cropbox(pymupdf.Rect(*cropbox))
            page.set_rotation(rot)

            transforms = build_page_transforms(
                unrot_width=unrot_w,
                unrot_height=unrot_h,
                rotation_deg=rot,
                cropbox=cropbox,
                mediabox=mediabox,
                dpi=300.0,
            )

            self.assertAlmostEqual(transforms.visual_width, float(page.rect.width), places=4)
            self.assertAlmostEqual(transforms.visual_height, float(page.rect.height), places=4)

            pymupdf_vis = pymupdf.Rect(*sample_unrot.as_tuple()) * page.rotation_matrix
            our_vis = transforms.unrot_to_visual.apply_rect(sample_unrot.as_tuple())
            for a, b in zip(our_vis, (pymupdf_vis.x0, pymupdf_vis.y0, pymupdf_vis.x1, pymupdf_vis.y1)):
                self.assertAlmostEqual(a, b, places=4)

            back_unrot = transforms.visual_to_unrot.apply_rect(our_vis)
            for a, b in zip(back_unrot, sample_unrot.as_tuple()):
                self.assertAlmostEqual(a, b, places=4)

            page.insert_text((sample_unrot.x0, sample_unrot.y0), "ISO")
            tm_match = re.search(r"1 0 0 1 ([\d.-]+) ([\d.-]+) Tm", page.read_contents().decode("latin1"))
            self.assertIsNotNone(tm_match)
            stream_px, stream_py = float(tm_match.group(1)), float(tm_match.group(2))
            mapped_px, mapped_py = transforms.unrot_to_pdf_user.apply_point(sample_unrot.x0, sample_unrot.y0)
            self.assertAlmostEqual(mapped_px, stream_px, places=4)
            self.assertAlmostEqual(mapped_py, stream_py, places=4)
            if rot == 0:
                pymupdf_pdf_user = pymupdf.Rect(*sample_unrot.as_tuple()) * (~page.transformation_matrix)
                pdf_user_check = unrot_to_pdf_user_rect(sample_unrot, transforms)
                for a, b in zip(pdf_user_check, (pymupdf_pdf_user.x0, pymupdf_pdf_user.y0, pymupdf_pdf_user.x1, pymupdf_pdf_user.y1)):
                    self.assertAlmostEqual(a, b, places=4)

            pdf_user = unrot_to_pdf_user_rect(sample_unrot, transforms)
            recovered_unrot = pdf_user_to_unrot_rect(pdf_user, transforms)
            for a, b in zip(recovered_unrot.as_tuple(), sample_unrot.as_tuple()):
                self.assertAlmostEqual(a, b, places=4)

        nz_doc = pymupdf.open()
        nz_page = nz_doc.new_page(width=612.0, height=792.0)
        nz_doc.xref_set_key(nz_page.xref, "MediaBox", "[100 100 712 892]")
        nz_doc.xref_set_key(nz_page.xref, "CropBox", "[150 160 662 832]")
        nz_transforms = build_page_transforms(
            unrot_width=float(nz_page.cropbox.width),
            unrot_height=float(nz_page.cropbox.height),
            rotation_deg=0,
            cropbox=[float(nz_page.cropbox.x0), float(nz_page.cropbox.y0), float(nz_page.cropbox.x1), float(nz_page.cropbox.y1)],
            mediabox=[float(nz_page.mediabox.x0), float(nz_page.mediabox.y0), float(nz_page.mediabox.x1), float(nz_page.mediabox.y1)],
        )
        nz_pdf_user = unrot_to_pdf_user_rect(sample_unrot, nz_transforms)
        nz_pymupdf = pymupdf.Rect(*sample_unrot.as_tuple()) * (~nz_page.transformation_matrix)
        for a, b in zip(nz_pdf_user, (nz_pymupdf.x0, nz_pymupdf.y0, nz_pymupdf.x1, nz_pymupdf.y1)):
            self.assertAlmostEqual(a, b, places=4)
        self.assertEqual(nz_pdf_user, (250.0, 672.0, 350.0, 712.0))

    def test_core02_opencv_2x3_transpose_pure_math(self) -> None:
        cropbox = [50.0, 60.0, 562.0, 732.0]
        unrot_w = cropbox[2] - cropbox[0]
        unrot_h = cropbox[3] - cropbox[1]
        dpi = 300.0
        scale = dpi / 72.0
        gt_vis = (120.0, 140.0, 260.0, 162.0)

        for rot in (0, 90, 180, 270):
            vis_w = unrot_h if rot in (90, 270) else unrot_w
            vis_h = unrot_w if rot in (90, 270) else unrot_h
            cx, cy = 0.5 * vis_w * scale, 0.5 * vis_h * scale

            for angle in (-5.0, 3.5, 5.0):
                rad = math.radians(angle)
                alpha = math.cos(rad)
                beta = math.sin(rad)
                m_cv = [
                    [alpha, beta, (1.0 - alpha) * cx - beta * cy],
                    [-beta, alpha, beta * cx + (1.0 - alpha) * cy],
                ]
                vis_quad = [(gt_vis[0], gt_vis[1]), (gt_vis[2], gt_vis[1]), (gt_vis[2], gt_vis[3]), (gt_vis[0], gt_vis[3])]
                warped_px = [
                    (
                        m_cv[0][0] * (vx * scale) + m_cv[0][1] * (vy * scale) + m_cv[0][2],
                        m_cv[1][0] * (vx * scale) + m_cv[1][1] * (vy * scale) + m_cv[1][2],
                    )
                    for vx, vy in vis_quad
                ]
                transforms = build_page_transforms(
                    unrot_width=unrot_w,
                    unrot_height=unrot_h,
                    rotation_deg=rot,
                    cropbox=cropbox,
                    dpi=dpi,
                    deskew_cv2_matrix=m_cv,
                )
                recovered = ocr_quad_to_visual_rect(warped_px, transforms, clamp=True)
                for got, exp in zip(recovered.as_tuple(), gt_vis):
                    self.assertLessEqual(abs(got - exp), 1.5)

                untransposed = AffineMatrix2D(
                    m_cv[0][0], m_cv[0][1], m_cv[1][0], m_cv[1][1], m_cv[0][2], m_cv[1][2]
                )
                wrong_pts = (untransposed.inverse() @ AffineMatrix2D.scale(1.0 / scale, 1.0 / scale)).apply_quad(warped_px)
                self.assertGreater(abs(min(p[1] for p in wrong_pts) - gt_vis[1]), 5.0)

        t0 = build_page_transforms(595.0, 842.0, rotation_deg=0, dpi=300.0)
        vis_box = ocr_bbox_to_visual_rect((300.0, 600.0, 900.0, 660.0), t0)
        self.assertAlmostEqual(vis_box.x0, 300.0 / (300.0 / 72.0), places=4)
        self.assertAlmostEqual(vis_box.y1, 660.0 / (300.0 / 72.0), places=4)

        with self.assertRaises(ValueError):
            AffineMatrix2D(1.0, 2.0, 2.0, 4.0, 0.0, 0.0).inverse()

    @unittest.skipIf(cv2 is None or np is None, "opencv-python-headless/numpy optional until Phase 2")
    def test_core02_opencv_deskew_transpose_and_ocr_roundtrip(self) -> None:
        cropbox = [50.0, 60.0, 562.0, 732.0]
        unrot_w = cropbox[2] - cropbox[0]
        unrot_h = cropbox[3] - cropbox[1]
        dpi = 300.0
        scale = dpi / 72.0
        gt_vis = (120.0, 140.0, 260.0, 162.0)

        for rot in (0, 90, 180, 270):
            vis_w = unrot_h if rot in (90, 270) else unrot_w
            vis_h = unrot_w if rot in (90, 270) else unrot_h
            img_w, img_h = int(round(vis_w * scale)), int(round(vis_h * scale))
            px_center = (0.5 * img_w, 0.5 * img_h)

            src = np.full((img_h, img_w), 255, dtype=np.uint8)
            px0, py0, px1, py1 = [int(round(v * scale)) for v in gt_vis]
            src[py0:py1, px0:px1] = 0

            for angle in (-5.0, 3.5, 5.0):
                m_cv = cv2.getRotationMatrix2D(px_center, angle, 1.0)
                warped = cv2.warpAffine(src, m_cv, (img_w, img_h), borderValue=255)
                ys, xs = np.where(warped < 128)
                pts = np.column_stack([xs, ys]).astype(np.float32)
                warped_quad = [tuple(pt) for pt in cv2.boxPoints(cv2.minAreaRect(pts))]

                transforms = build_page_transforms(
                    unrot_width=unrot_w,
                    unrot_height=unrot_h,
                    rotation_deg=rot,
                    cropbox=cropbox,
                    dpi=dpi,
                    deskew_cv2_matrix=m_cv,
                )

                recovered_vis = ocr_quad_to_visual_rect(warped_quad, transforms, clamp=True)
                self.assertLessEqual(abs(recovered_vis.x0 - gt_vis[0]), 1.5)
                self.assertLessEqual(abs(recovered_vis.y0 - gt_vis[1]), 1.5)
                self.assertLessEqual(abs(recovered_vis.x1 - gt_vis[2]), 1.5)
                self.assertLessEqual(abs(recovered_vis.y1 - gt_vis[3]), 1.5)

    def test_core02_multiline_merge_and_page_ir_mediabox(self) -> None:
        line1 = [
            VisualRect(120.0, 100.0, 142.0, 114.0),
            VisualRect(146.0, 100.0, 192.0, 114.0),
            VisualRect(196.0, 100.0, 224.0, 114.0),
        ]
        line2 = [
            VisualRect(72.0, 118.0, 108.0, 132.0),
            VisualRect(112.0, 118.0, 144.0, 132.0),
            VisualRect(148.0, 118.0, 192.0, 132.0),
        ]
        merged = merge_line_rects(line1 + line2)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0].as_tuple(), (120.0, 100.0, 224.0, 114.0))
        self.assertEqual(merged[1].as_tuple(), (72.0, 118.0, 192.0, 132.0))

        jittered = [
            VisualRect(10.0, 100.4, 40.0, 114.4),
            VisualRect(45.0, 100.6, 80.0, 114.6),
            VisualRect(85.0, 100.2, 120.0, 114.2),
            VisualRect(300.0, 100.3, 360.0, 114.3),
        ]
        merged_jitter = merge_line_rects(jittered)
        self.assertEqual(len(merged_jitter), 2)
        self.assertEqual(merged_jitter[0].as_tuple(), (10.0, 100.2, 120.0, 114.6))
        self.assertEqual(merged_jitter[1].as_tuple(), (300.0, 100.3, 360.0, 114.3))

        page = PageIR(
            page_number=1,
            classification=PageClassification.NATIVE,
            quality=PageQuality.OK,
            unrot_width=512.0,
            unrot_height=672.0,
            visual_width=672.0,
            visual_height=512.0,
            rotation_deg=90,
            mediabox=[0.0, 0.0, 612.0, 792.0],
            cropbox=[50.0, 60.0, 562.0, 732.0],
        )
        d = page.to_dict()
        self.assertEqual(d["mediabox"], [0.0, 0.0, 612.0, 792.0])
        self.assertEqual(d["visual_rect"], [0.0, 0.0, 672.0, 512.0])

        page_no_media = PageIR(
            page_number=1,
            classification=PageClassification.NATIVE,
            quality=PageQuality.OK,
            unrot_width=512.0,
            unrot_height=672.0,
            visual_width=512.0,
            visual_height=672.0,
            rotation_deg=0,
            cropbox=[50.0, 60.0, 562.0, 732.0],
        )
        self.assertIsNone(page_no_media.to_dict()["mediabox"])

    def test_core03_pydantic_all_models_serialization_and_json_roundtrip(self) -> None:
        """Verify all 8 CORE-03 Pydantic v2 API models serialize and round-trip JSON."""
        region = RegionUpdatePayload(
            region_id="reg-001",
            status="ACCEPTED",
            canonical_group="PERSON",
            visual_rects=[[10.0, 20.0, 110.0, 45.0], [10.0, 50.0, 80.0, 75.0]],
        )
        models = [
            ApiErrorResponse(
                error_code="VALIDATION_ERROR",
                message="Invalid payload",
                details={"field": "revision_no"},
            ),
            DocumentUploadResponse(
                document_id="doc-001",
                filename="contract.pdf",
                file_size_bytes=0,
                status="PENDING_INTAKE",
                created_at="2026-12-06T00:00:00Z",
                job_id="job-001",
            ),
            region,
            ReviewRevisionCreateRequest(
                regions=[region],
                comment="Reviewer verified PERSON span",
            ),
            ReviewRevisionResponse(
                revision_no=1,
                document_id="doc-001",
                status="DRAFT",
                created_at="2026-12-06T00:01:00Z",
            ),
            ExportRequest(
                revision_no=2,
                idempotency_key="exp-doc-001-rev-2",
            ),
            ExportResponse(
                export_id="exp-001",
                document_id="doc-001",
                revision_no=2,
                download_url="/api/v1/exports/exp-001/download",
                sha256_checksum="a" * 64,
                verification_status="PASS",
                created_at="2026-12-06T00:02:00Z",
            ),
            JobStatusResponse(
                job_id="job-001",
                document_id="doc-001",
                job_type="EXPORT",
                status="SUCCEEDED",
                attempt=0,
                max_attempts=3,
                error_message=None,
                created_at="2026-12-06T00:00:00Z",
                updated_at="2026-12-06T00:02:00Z",
            ),
        ]

        for model in models:
            self.assertEqual(model.to_dict(), model.model_dump())
            raw_json = model.model_dump_json()
            reconstructed = type(model).model_validate_json(raw_json)
            self.assertEqual(reconstructed, model)
            self.assertEqual(reconstructed.to_dict(), model.to_dict())

    def test_core03_pydantic_rejects_unknown_extra_fields(self) -> None:
        """Verify extra='forbid' rejects unknown fields on every CORE-03 API contract."""
        valid_payloads = [
            (ApiErrorResponse, {"error_code": "ERR", "message": "Boom"}),
            (
                DocumentUploadResponse,
                {
                    "document_id": "doc-1",
                    "filename": "a.pdf",
                    "file_size_bytes": 128,
                    "status": "ANALYZED",
                    "created_at": "2026-12-06T00:00:00Z",
                    "job_id": "job-1",
                },
            ),
            (RegionUpdatePayload, {"region_id": "reg-1", "status": "MANUAL"}),
            (
                ReviewRevisionCreateRequest,
                {"regions": [{"region_id": "reg-1", "status": "PROPOSED"}]},
            ),
            (
                ReviewRevisionResponse,
                {
                    "revision_no": 1,
                    "document_id": "doc-1",
                    "status": "LOCKED",
                    "created_at": "2026-12-06T00:00:00Z",
                },
            ),
            (ExportRequest, {"revision_no": 1}),
            (
                ExportResponse,
                {
                    "export_id": "exp-1",
                    "document_id": "doc-1",
                    "revision_no": 1,
                    "download_url": "/api/v1/download/exp-1",
                    "sha256_checksum": "0" * 64,
                    "verification_status": "INCONCLUSIVE",
                    "created_at": "2026-12-06T00:00:00Z",
                },
            ),
            (
                JobStatusResponse,
                {
                    "job_id": "job-1",
                    "document_id": "doc-1",
                    "job_type": "ANALYZE",
                    "status": "QUEUED",
                    "attempt": 0,
                    "max_attempts": 3,
                },
            ),
        ]

        for model_cls, payload in valid_payloads:
            with self.subTest(model=model_cls.__name__):
                with self.assertRaises(ValidationError):
                    model_cls(**payload, unexpected_extra_field="nope")

    def test_core03_pydantic_rejects_invalid_enums_and_bounds(self) -> None:
        """Verify Literal enums and numeric bounds reject out-of-contract payloads."""
        # Invalid DocumentUploadResponse.status (e.g., JobStatus 'QUEUED' or unknown)
        with self.assertRaises(ValidationError):
            DocumentUploadResponse(
                document_id="doc-1",
                filename="a.pdf",
                file_size_bytes=100,
                status="QUEUED",  # type: ignore[arg-type]
                created_at="2026-12-06T00:00:00Z",
                job_id="job-1",
            )

        # Negative file_size_bytes
        with self.assertRaises(ValidationError):
            DocumentUploadResponse(
                document_id="doc-1",
                filename="a.pdf",
                file_size_bytes=-1,
                status="PENDING_INTAKE",
                created_at="2026-12-06T00:00:00Z",
                job_id="job-1",
            )

        # Invalid RegionUpdatePayload.status
        with self.assertRaises(ValidationError):
            RegionUpdatePayload(region_id="reg-1", status="UNKNOWN")  # type: ignore[arg-type]

        # Invalid ReviewRevisionResponse.status, revision_no < 1, regions_count < 0
        with self.assertRaises(ValidationError):
            ReviewRevisionResponse(
                revision_no=1,
                document_id="doc-1",
                status="ARCHIVED",  # type: ignore[arg-type]
                created_at="2026-12-06T00:00:00Z",
            )
        with self.assertRaises(ValidationError):
            ReviewRevisionResponse(
                revision_no=0,
                document_id="doc-1",
                status="DRAFT",
                created_at="2026-12-06T00:00:00Z",
            )
        with self.assertRaises(ValidationError):
            ReviewRevisionResponse(
                revision_no=1,
                document_id="doc-1",
                status="DRAFT",
                created_at="2026-12-06T00:00:00Z",
                regions_count=-1,
            )

        # ExportRequest revision_no < 1
        with self.assertRaises(ValidationError):
            ExportRequest(revision_no=0)

        # ExportResponse invalid verification_status and revision_no < 1
        with self.assertRaises(ValidationError):
            ExportResponse(
                export_id="exp-1",
                document_id="doc-1",
                revision_no=1,
                download_url="/api/v1/download/exp-1",
                sha256_checksum="abc",
                verification_status="UNKNOWN",  # type: ignore[arg-type]
                created_at="2026-12-06T00:00:00Z",
            )
        with self.assertRaises(ValidationError):
            ExportResponse(
                export_id="exp-1",
                document_id="doc-1",
                revision_no=0,
                download_url="/api/v1/download/exp-1",
                sha256_checksum="abc",
                verification_status="FAIL",
                created_at="2026-12-06T00:00:00Z",
            )

        # JobStatusResponse invalid job_type, status, attempt < 0, max_attempts < 1
        with self.assertRaises(ValidationError):
            JobStatusResponse(
                job_id="job-1",
                document_id="doc-1",
                job_type="DELETE",  # type: ignore[arg-type]
                status="QUEUED",
                attempt=0,
                max_attempts=3,
            )
        with self.assertRaises(ValidationError):
            JobStatusResponse(
                job_id="job-1",
                document_id="doc-1",
                job_type="ANALYZE",
                status="DONE",  # type: ignore[arg-type]
                attempt=0,
                max_attempts=3,
            )
        with self.assertRaises(ValidationError):
            JobStatusResponse(
                job_id="job-1",
                document_id="doc-1",
                job_type="ANALYZE",
                status="QUEUED",
                attempt=-1,
                max_attempts=3,
            )
        with self.assertRaises(ValidationError):
            JobStatusResponse(
                job_id="job-1",
                document_id="doc-1",
                job_type="ANALYZE",
                status="QUEUED",
                attempt=0,
                max_attempts=0,
            )

    def test_core03_pydantic_region_visual_rects_validation(self) -> None:
        """Verify visual_rects enforces 4 finite floats with x1 > x0 and y1 > y0."""
        # Valid payloads: None, empty list, valid 4-float rects
        self.assertIsNone(RegionUpdatePayload(region_id="r0", status="REJECTED").visual_rects)
        self.assertEqual(
            RegionUpdatePayload(region_id="r1", status="REJECTED", visual_rects=[]).visual_rects,
            [],
        )
        valid = RegionUpdatePayload(
            region_id="r2",
            status="MANUAL",
            visual_rects=[[0.0, 0.0, 10.5, 20.5], [15.0, 30.0, 45.0, 60.0]],
        )
        self.assertEqual(len(valid.visual_rects or []), 2)

        invalid_rect_cases = [
            ("too_short", [[10.0, 20.0, 30.0]]),
            ("too_long", [[10.0, 20.0, 30.0, 40.0, 50.0]]),
            ("negative_x0", [[-1.0, 10.0, 50.0, 40.0]]),
            ("negative_y0", [[10.0, -0.5, 50.0, 40.0]]),
            ("x1_equals_x0", [[50.0, 10.0, 50.0, 40.0]]),
            ("x1_less_than_x0", [[100.0, 10.0, 50.0, 40.0]]),
            ("y1_equals_y0", [[10.0, 40.0, 50.0, 40.0]]),
            ("y1_less_than_y0", [[10.0, 80.0, 50.0, 40.0]]),
            ("nan_coord", [[float("nan"), 10.0, 50.0, 40.0]]),
            ("pos_inf_coord", [[10.0, 10.0, float("inf"), 40.0]]),
            ("neg_inf_coord", [[float("-inf"), 10.0, 50.0, 40.0]]),
            ("bool_coords", [[False, False, True, True]]),
        ]
        for label, bad_rects in invalid_rect_cases:
            with self.subTest(case=label):
                with self.assertRaises(ValidationError):
                    RegionUpdatePayload(
                        region_id="r-bad",
                        status="ACCEPTED",
                        visual_rects=bad_rects,
                    )

        # MANUAL region cannot specify an explicit empty visual_rects list
        with self.assertRaises(ValidationError):
            RegionUpdatePayload(region_id="r-manual-empty", status="MANUAL", visual_rects=[])

        # Integer coordinates remain valid in both Python and JSON, while JSON booleans fail
        int_coord_region = RegionUpdatePayload(
            region_id="r-int-coords",
            status="ACCEPTED",
            visual_rects=[[0, 0, 10, 20]],
        )
        self.assertEqual(int_coord_region.visual_rects, [[0.0, 0.0, 10.0, 20.0]])
        int_coord_json = RegionUpdatePayload.model_validate_json(
            '{"region_id":"r-int-json","page_number":1,"status":"ACCEPTED","canonical_group":"PERSON","visual_rects":[[0,0,10,20]]}'
        )
        self.assertEqual(int_coord_json.visual_rects, [[0.0, 0.0, 10.0, 20.0]])
        self.assertEqual(int_coord_json.page_number, 1)

        # Frontend reviewAdapter PATCH /review & POST /review/lock payload parity
        fe_patch = ReviewRevisionCreateRequest.model_validate_json(
            '{"expected_revision_no":2,"reviewed_pages":{"1":true,"2":false},'
            '"regions":[{"region_id":"reg-1","page_number":1,"status":"ACCEPTED",'
            '"canonical_group":"ID_NUMBER","visual_rects":[[12,24,120,44]]}]}'
        )
        self.assertEqual(fe_patch.expected_revision_no, 2)
        self.assertEqual(fe_patch.reviewed_pages, {"1": True, "2": False})
        self.assertEqual(fe_patch.regions[0].page_number, 1)

        lock_req = ReviewLockRequest.model_validate_json('{"expected_revision_no": 3}')
        self.assertEqual(lock_req.expected_revision_no, 3)

        # Reject invalid canonical_group, invalid reviewed_pages keys/bools, oversized idempotency_key
        with self.assertRaises(ValidationError):
            RegionUpdatePayload(region_id="r-grp", status="ACCEPTED", canonical_group="UNKNOWN")  # type: ignore[arg-type]
        for bad_page_key in ("0", "01", "abc", "\u0661", "501"):
            with self.subTest(bad_page_key=bad_page_key):
                with self.assertRaises(ValidationError):
                    ReviewRevisionCreateRequest(regions=[], reviewed_pages={bad_page_key: True})
        with self.assertRaises(ValidationError):
            ReviewRevisionCreateRequest.model_validate_json('{"regions":[],"reviewed_pages":{"1":1}}')
        with self.assertRaises(ValidationError):
            ReviewLockRequest(expected_revision_no=0)
        with self.assertRaises(ValidationError):
            ExportRequest(revision_no=1, idempotency_key="k" * 129)

        # Cumulative visual_rects budget (MAX_TOTAL_RECTS_PER_REVIEW = 10,000) enforced
        rect = [0.0, 0.0, 10.0, 10.0]
        with self.assertRaises(ValidationError):
            ReviewRevisionCreateRequest(
                regions=[
                    RegionUpdatePayload(
                        region_id=f"r-{i}",
                        status="ACCEPTED",
                        visual_rects=[rect] * 256,
                    )
                    for i in range(40)  # 40 * 256 = 10,240 > 10,000
                ]
            )

        with self.assertRaises(ValidationError):
            RegionUpdatePayload.model_validate_json(
                '{"region_id":"r-bool","status":"ACCEPTED","visual_rects":[[false,false,true,true]]}'
            )
        with self.assertRaises(ValidationError):
            ExportRequest(revision_no=True)  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            ExportRequest.model_validate_json('{"revision_no": true}')
        with self.assertRaises(ValidationError):
            DocumentUploadResponse(
                document_id="doc-bool",
                filename="a.pdf",
                file_size_bytes=True,  # type: ignore[arg-type]
                status="PENDING_INTAKE",
                created_at="2026-12-06T00:00:00Z",
                job_id="job-bool",
            )
        with self.assertRaises(ValidationError):
            JobStatusResponse(
                job_id="j-bool",
                document_id="d-bool",
                job_type="ANALYZE",
                status="QUEUED",
                attempt=False,  # type: ignore[arg-type]
                max_attempts=True,  # type: ignore[arg-type]
            )

    def test_core03_orm_metadata_matches_sql_schema_ddl(self) -> None:
        """Verify SQLAlchemy Base.metadata matches all 12 tables and partial unique indexes."""
        try:
            import sqlalchemy  # noqa: F401
        except ImportError:
            self.skipTest("sqlalchemy is not installed in this environment")

        import app.db.models as db_models

        base = getattr(db_models, "Base", None)
        self.assertIsNotNone(base, "SQLAlchemy Base ORM metadata must be defined in app.db.models")

        expected_tables = {
            "users",
            "sessions",
            "login_rate_limits",
            "documents",
            "document_pages",
            "detected_entities",
            "review_revisions",
            "review_regions",
            "jobs",
            "export_artifacts",
            "verification_reports",
            "audit_logs",
        }
        metadata = base.metadata
        self.assertEqual(set(metadata.tables.keys()), expected_tables)

        for table_name in expected_tables:
            self.assertRegex(
                SQL_SCHEMA_DDL,
                rf"CREATE TABLE IF NOT EXISTS {table_name}\b",
                f"Table {table_name} must exist in SQL_SCHEMA_DDL",
            )

        rev_indexes = {idx.name: idx for idx in metadata.tables["review_revisions"].indexes}
        self.assertIn("uq_one_draft_per_doc", rev_indexes)
        self.assertIn("uq_one_draft_per_doc", SQL_SCHEMA_DDL)
        draft_idx = rev_indexes["uq_one_draft_per_doc"]
        self.assertTrue(draft_idx.unique)
        draft_pg_where = (
            draft_idx.dialect_options.get("postgresql", {}).get("where")
            if hasattr(draft_idx, "dialect_options")
            else None
        )
        if draft_pg_where is None and hasattr(draft_idx, "dialect_kwargs"):
            draft_pg_where = draft_idx.dialect_kwargs.get("postgresql_where")
        self.assertIsNotNone(draft_pg_where, "uq_one_draft_per_doc must define postgresql_where")

        job_indexes = {idx.name: idx for idx in metadata.tables["jobs"].indexes}
        self.assertIn("uq_jobs_active_idempotency", job_indexes)
        self.assertIn("uq_jobs_active_idempotency", SQL_SCHEMA_DDL)
        idemp_idx = job_indexes["uq_jobs_active_idempotency"]
        self.assertTrue(idemp_idx.unique)
        idemp_pg_where = (
            idemp_idx.dialect_options.get("postgresql", {}).get("where")
            if hasattr(idemp_idx, "dialect_options")
            else None
        )
        if idemp_pg_where is None and hasattr(idemp_idx, "dialect_kwargs"):
            idemp_pg_where = idemp_idx.dialect_kwargs.get("postgresql_where")
        self.assertIsNotNone(
            idemp_pg_where,
            "uq_jobs_active_idempotency must define postgresql_where",
        )

        self.assertIn("idx_jobs_active", job_indexes)
        self.assertIn("idx_jobs_active", SQL_SCHEMA_DDL)
        active_idx = job_indexes["idx_jobs_active"]
        self.assertFalse(active_idx.unique)
        self.assertEqual([c.name for c in active_idx.columns], ["status", "available_at"])
        active_pg_where = (
            active_idx.dialect_options.get("postgresql", {}).get("where")
            if hasattr(active_idx, "dialect_options")
            else None
        )
        if active_pg_where is None and hasattr(active_idx, "dialect_kwargs"):
            active_pg_where = active_idx.dialect_kwargs.get("postgresql_where")
        self.assertIsNotNone(active_pg_where, "idx_jobs_active must define postgresql_where")
