"""Integration tests for BE-04/05 (upload, list, safe preview) and BE-08/09 (review, lock, retry)."""

from __future__ import annotations

import ast
import hashlib
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import (
    AuditLogORM,
    Base,
    DetectedEntityORM,
    DocumentORM,
    DocumentPageORM,
    JobORM,
    ReviewRegionORM,
    ReviewRevisionORM,
    UserORM,
)
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.security.auth import hash_password
from app.security.csrf import CSRF_HEADER_NAME
from config.system_config import SystemConfig

TEST_JWT_SECRET = "test-strong-jwt-secret-key-at-least-32-chars-0123456789"
MINIMAL_PDF_BYTES = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
MINIMAL_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
    b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _create_app_with_storage(tmp_dir: str, **cfg_overrides):
    root = Path(tmp_dir)
    storage_root = root / "private"
    temp_dir = root / "temp"
    dist_dir = root / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text("<html><body>App Root</body></html>", encoding="utf-8")
    (dist_dir / "login").mkdir(parents=True, exist_ok=True)
    (dist_dir / "login" / "index.html").write_text("<html><body>Login Page</body></html>", encoding="utf-8")

    params = {
        "app_env": "test",
        "jwt_secret_key": TEST_JWT_SECRET,
        "cookie_secure": False,
        "storage_root": storage_root,
        "temp_storage_dir": temp_dir,
        "max_file_size_mb": 1,
    }
    params.update(cfg_overrides)
    cfg = SystemConfig(**params)
    engine = create_db_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with create_session_factory(engine)() as db:
        db.add_all(
            [
                UserORM(
                    id="u-alice-001",
                    username="alice",
                    password_hash=hash_password("AliceStrongPass!2026"),
                    role="reviewer",
                    is_active=True,
                ),
                UserORM(
                    id="u-bob-002",
                    username="bob",
                    password_hash=hash_password("BobStrongPass!2026"),
                    role="reviewer",
                    is_active=True,
                ),
            ]
        )
        db.commit()

    app = create_app(config=cfg, engine=engine, frontend_dist_dir=dist_dir)
    return app, engine, storage_root, temp_dir


def _login(client: TestClient, username: str, password: str) -> str:
    res = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["csrf_token"]


def _seed_analyzed_doc(engine, storage_root: Path, *, failed_page2: bool = False) -> str:
    doc_id = "doc-review-001"
    with create_session_factory(engine)() as db:
        db.add(
            DocumentORM(
                id=doc_id,
                owner_id="u-alice-001",
                original_filename="contract_vn.pdf",
                file_size_bytes=4096,
                sha256_checksum="d" * 64,
                status="ANALYZED",
                page_count=2,
                storage_path=str(storage_root / "originals" / f"{doc_id}.pdf"),
            )
        )
        db.add_all(
            [
                DocumentPageORM(
                    id="pg-001",
                    document_id=doc_id,
                    page_number=1,
                    classification="NATIVE",
                    quality="OK",
                    unrot_width=595.0,
                    unrot_height=842.0,
                    visual_width=595.0,
                    visual_height=842.0,
                    rotation_deg=0,
                    has_untrusted_ocr_layer=False,
                ),
                DocumentPageORM(
                    id="pg-002",
                    document_id=doc_id,
                    page_number=2,
                    classification="SCANNED",
                    quality="FAILED" if failed_page2 else "OK",
                    unrot_width=595.0,
                    unrot_height=842.0,
                    visual_width=595.0,
                    visual_height=842.0,
                    rotation_deg=90,
                    has_untrusted_ocr_layer=True,
                ),
            ]
        )
        db.add(
            DetectedEntityORM(
                id="ent-001",
                document_id=doc_id,
                page_number=1,
                raw_label="IDCARDNUM",
                canonical_group="ID_NUMBER",
                char_start=10,
                char_end=22,
                text_hash="e" * 64,
                confidence_score=0.92,
                source="hybrid",
                model_version="1.0.0",
            )
        )
        db.add(
            ReviewRevisionORM(
                id="rev-001",
                document_id=doc_id,
                revision_no=1,
                status="DRAFT",
                pipeline_version="1.0.0",
                model_version="1.0.0",
                reviewed_pages={"1": False, "2": False},
            )
        )
        db.add(
            ReviewRegionORM(
                id="reg-001",
                revision_id="rev-001",
                entity_id="ent-001",
                page_number=1,
                canonical_group="ID_NUMBER",
                visual_rects=[[50.0, 100.0, 200.0, 120.0]],
                status="PROPOSED",
                provenance="auto",
            )
        )
        db.commit()

    preview_dir = storage_root / "previews" / doc_id
    preview_dir.mkdir(parents=True, exist_ok=True)
    (preview_dir / "page_1.png").write_bytes(MINIMAL_PNG_BYTES)
    return doc_id


class TestDocumentsAndReviewApi(unittest.TestCase):
    """End-to-end integration tests for BE-04, BE-05, BE-08, and BE-09."""

    def test_01_upload_quarantine_sanitization_size_cap_magic_bytes_and_owner_listing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, _, temp_dir = _create_app_with_storage(tmp_dir, max_file_size_mb=1)
            with TestClient(app) as client_alice, TestClient(app) as client_bob:
                csrf_alice = _login(client_alice, "alice", "AliceStrongPass!2026")
                _login(client_bob, "bob", "BobStrongPass!2026")

                # Missing CSRF rejected -> 403
                no_csrf = client_alice.post(
                    "/api/v1/documents",
                    files={"file": ("test.pdf", MINIMAL_PDF_BYTES, "application/pdf")},
                )
                self.assertEqual(no_csrf.status_code, 403)

                # Invalid non-PDF header rejected -> 422 and leaves zero orphan files
                bad_pdf = client_alice.post(
                    "/api/v1/documents",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    files={"file": ("fake.pdf", b"NOT_A_PDF_CONTENT", "application/pdf")},
                )
                self.assertEqual(bad_pdf.status_code, 422)
                self.assertEqual(bad_pdf.json()["error_code"], "INVALID_PDF_FILE")
                self.assertEqual(list(temp_dir.glob("*")), [])

                # Oversized file (> 1 MB) rejected -> 413 and leaves zero orphan files
                oversized = b"%PDF-1.4\n" + (b"A" * (1024 * 1024 + 128))
                big_res = client_alice.post(
                    "/api/v1/documents",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    files={"file": ("huge.pdf", oversized, "application/pdf")},
                )
                self.assertEqual(big_res.status_code, 413)
                self.assertEqual(big_res.json()["error_code"], "PAYLOAD_TOO_LARGE")
                self.assertEqual(list(temp_dir.glob("*")), [])

                # Valid upload with path-traversal filename is sanitized and quarantined
                ok_res = client_alice.post(
                    "/api/v1/documents",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    files={"file": ("../../etc/contract.pdf", MINIMAL_PDF_BYTES, "application/pdf")},
                )
                self.assertEqual(ok_res.status_code, 202)
                body = ok_res.json()
                self.assertEqual(body["filename"], "contract.pdf")
                self.assertEqual(body["status"], "PENDING_INTAKE")
                self.assertEqual(body["file_size_bytes"], len(MINIMAL_PDF_BYTES))

                doc_id = body["document_id"]
                quarantine_file = temp_dir / f"quarantine_{doc_id}.pdf"
                self.assertTrue(quarantine_file.is_file())
                self.assertEqual(quarantine_file.read_bytes(), MINIMAL_PDF_BYTES)

                # Verify DB DocumentORM SHA-256 + queued ANALYZE JobORM
                with create_session_factory(engine)() as db:
                    doc = db.get(DocumentORM, doc_id)
                    self.assertIsNotNone(doc)
                    assert doc is not None
                    self.assertEqual(doc.sha256_checksum, hashlib.sha256(MINIMAL_PDF_BYTES).hexdigest())
                    jobs = db.execute(select(JobORM).where(JobORM.document_id == doc_id)).scalars().all()
                    self.assertEqual(len(jobs), 1)
                    self.assertEqual(jobs[0].job_type, "ANALYZE")
                    self.assertEqual(jobs[0].status, "QUEUED")

                # Alice sees her uploaded document; Bob sees empty list (RBAC isolation)
                alice_list = client_alice.get("/api/v1/documents")
                self.assertEqual(alice_list.status_code, 200)
                self.assertEqual(len(alice_list.json()["documents"]), 1)
                self.assertEqual(alice_list.json()["documents"][0]["document_id"], doc_id)

                bob_list = client_bob.get("/api/v1/documents")
                self.assertEqual(bob_list.status_code, 200)
                self.assertEqual(bob_list.json()["documents"], [])

    def test_02_safe_preview_serving_headers_rbac_and_corrupt_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, _ = _create_app_with_storage(tmp_dir)
            doc_id = _seed_analyzed_doc(engine, storage_root)

            with TestClient(app) as client_alice, TestClient(app) as client_bob:
                _login(client_alice, "alice", "AliceStrongPass!2026")
                _login(client_bob, "bob", "BobStrongPass!2026")

                # Owner receives valid PNG with nosniff, no-store, and strict CSP
                ok_prev = client_alice.get(f"/api/v1/documents/{doc_id}/pages/1/preview")
                self.assertEqual(ok_prev.status_code, 200)
                self.assertEqual(ok_prev.headers.get("content-type"), "image/png")
                self.assertEqual(ok_prev.headers.get("x-content-type-options"), "nosniff")
                self.assertEqual(ok_prev.headers.get("cache-control"), "no-store")
                self.assertEqual(
                    ok_prev.headers.get("content-security-policy"),
                    "default-src 'none'; img-src 'self'",
                )
                self.assertEqual(ok_prev.content, MINIMAL_PNG_BYTES)

                # Page 2 exists in DB but PNG not generated yet -> 404 PREVIEW_NOT_READY
                missing_prev = client_alice.get(f"/api/v1/documents/{doc_id}/pages/2/preview")
                self.assertEqual(missing_prev.status_code, 404)
                self.assertEqual(missing_prev.json()["error_code"], "PREVIEW_NOT_READY")

                # Cross-user Bob blocked -> 403
                bob_prev = client_bob.get(f"/api/v1/documents/{doc_id}/pages/1/preview")
                self.assertEqual(bob_prev.status_code, 403)

    def test_03_be08_review_get_patch_bounds_409_conflict_and_immutable_entities(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, _ = _create_app_with_storage(tmp_dir)
            doc_id = _seed_analyzed_doc(engine, storage_root)

            with TestClient(app) as client_alice, TestClient(app) as client_bob:
                csrf_alice = _login(client_alice, "alice", "AliceStrongPass!2026")
                csrf_bob = _login(client_bob, "bob", "BobStrongPass!2026")

                # Cross-user GET/PATCH rejected -> 403
                self.assertEqual(client_bob.get(f"/api/v1/documents/{doc_id}/review").status_code, 403)
                self.assertEqual(
                    client_bob.patch(
                        f"/api/v1/documents/{doc_id}/review",
                        headers={CSRF_HEADER_NAME: csrf_bob},
                        json={"expected_revision_no": 1, "regions": []},
                    ).status_code,
                    403,
                )

                # Owner loads initial review document
                get_res = client_alice.get(f"/api/v1/documents/{doc_id}/review")
                self.assertEqual(get_res.status_code, 200)
                doc_data = get_res.json()
                self.assertEqual(doc_data["revision_no"], 1)
                self.assertEqual(doc_data["revision_status"], "DRAFT")
                self.assertEqual(len(doc_data["pages"]), 2)
                self.assertEqual(len(doc_data["regions"]), 1)
                self.assertAlmostEqual(doc_data["regions"][0]["score"], 0.92)
                self.assertEqual(doc_data["regions"][0]["source"], "hybrid")

                # Out-of-bounds manual box (> visual_width 595.0) rejected -> 422
                oob_res = client_alice.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={
                        "expected_revision_no": 1,
                        "reviewed_pages": {"1": True, "2": False},
                        "regions": [
                            {
                                "region_id": "manual-1",
                                "page_number": 1,
                                "status": "MANUAL",
                                "canonical_group": "MANUAL",
                                "visual_rects": [[10.0, 20.0, 700.0, 50.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(oob_res.status_code, 422)
                self.assertEqual(oob_res.json()["error_code"], "REGION_OUT_OF_BOUNDS")

                # Valid PATCH rejects detected region and adds manual region -> revision advances to 2
                patch_res = client_alice.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={
                        "expected_revision_no": 1,
                        "reviewed_pages": {"1": True, "2": True},
                        "regions": [
                            {
                                "region_id": "reg-001",
                                "page_number": 1,
                                "status": "REJECTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            },
                            {
                                "region_id": "manual-sig-1",
                                "page_number": 2,
                                "status": "MANUAL",
                                "canonical_group": "MANUAL",
                                "visual_rects": [[40.0, 60.0, 180.0, 110.0]],
                            },
                        ],
                    },
                )
                self.assertEqual(patch_res.status_code, 200)
                updated = patch_res.json()
                self.assertEqual(updated["revision_no"], 2)
                self.assertEqual(updated["reviewed_pages"], {"1": True, "2": True})
                self.assertEqual(len(updated["regions"]), 2)

                # Stale concurrent edit with expected_revision_no=1 -> 409 REVISION_CONFLICT
                conflict_res = client_alice.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"expected_revision_no": 1, "regions": []},
                )
                self.assertEqual(conflict_res.status_code, 409)
                self.assertEqual(conflict_res.json()["error_code"], "REVISION_CONFLICT")

                # Reloading GET /review preserves saved decisions & original DetectedEntityORM stays immutable
                reload_res = client_alice.get(f"/api/v1/documents/{doc_id}/review")
                self.assertEqual(reload_res.status_code, 200)
                self.assertEqual(reload_res.json()["revision_no"], 2)
                self.assertEqual(reload_res.json()["reviewed_pages"], {"1": True, "2": True})
                with create_session_factory(engine)() as db:
                    ent = db.get(DetectedEntityORM, "ent-001")
                    self.assertIsNotNone(ent)
                    assert ent is not None
                    self.assertEqual(ent.canonical_group, "ID_NUMBER")

    def test_04_be09_lock_gates_supersede_on_edit_and_page_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, _ = _create_app_with_storage(tmp_dir)
            doc_id = _seed_analyzed_doc(engine, storage_root, failed_page2=True)

            with TestClient(app) as client:
                csrf = _login(client, "alice", "AliceStrongPass!2026")

                # 1. Blocked by FAILED page -> 422
                lock_failed_pg = client.post(
                    f"/api/v1/documents/{doc_id}/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": 1},
                )
                self.assertEqual(lock_failed_pg.status_code, 422)
                self.assertEqual(lock_failed_pg.json()["error_code"], "LOCK_PRECONDITION_FAILED")

                # Fix page 2 quality to OK
                with create_session_factory(engine)() as db:
                    pg2 = db.get(DocumentPageORM, "pg-002")
                    assert pg2 is not None
                    pg2.quality = "OK"
                    db.commit()

                # 2. Blocked by unreviewed pages -> 422
                lock_unreviewed = client.post(
                    f"/api/v1/documents/{doc_id}/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": 1},
                )
                self.assertEqual(lock_unreviewed.status_code, 422)

                # Mark all pages reviewed but leave reg-001 PROPOSED -> 422
                rev2_res = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 1,
                        "reviewed_pages": {"1": True, "2": True},
                        "regions": [
                            {
                                "region_id": "reg-001",
                                "page_number": 1,
                                "status": "PROPOSED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(rev2_res.status_code, 200)
                rev2_reg_id = rev2_res.json()["regions"][0]["region_id"]

                lock_pending = client.post(
                    f"/api/v1/documents/{doc_id}/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": 2},
                )
                self.assertEqual(lock_pending.status_code, 422)

                # Accept rev 2's auto region -> rev 3 -> lock succeeds and preserves entity_id
                save_ok = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 2,
                        "reviewed_pages": {"1": True, "2": True},
                        "regions": [
                            {
                                "region_id": rev2_reg_id,
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(save_ok.status_code, 200)
                self.assertEqual(save_ok.json()["revision_no"], 3)
                self.assertAlmostEqual(save_ok.json()["regions"][0]["score"], 0.92)
                self.assertEqual(save_ok.json()["regions"][0]["source"], "hybrid")

                # Stale lock -> 409
                stale_lock = client.post(
                    f"/api/v1/documents/{doc_id}/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": 2},
                )
                self.assertEqual(stale_lock.status_code, 409)

                # Valid lock -> 200 LOCKED
                locked_res = client.post(
                    f"/api/v1/documents/{doc_id}/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": 3},
                )
                self.assertEqual(locked_res.status_code, 200)
                locked_body = locked_res.json()
                self.assertEqual(locked_body["revision_status"], "LOCKED")
                self.assertIsNotNone(locked_body["locked_revision"])
                self.assertEqual(locked_body["locked_revision"]["revision_no"], 3)

                # Page retry supersedes LOCKED revision, resets page 2 reviewed flag, and queues ANALYZE job
                retry_res = client.post(
                    f"/api/v1/documents/{doc_id}/pages/2/retry",
                    headers={CSRF_HEADER_NAME: csrf},
                )
                self.assertEqual(retry_res.status_code, 200)
                retry_body = retry_res.json()
                self.assertEqual(retry_body["revision_no"], 4)
                self.assertEqual(retry_body["revision_status"], "DRAFT")
                self.assertIsNone(retry_body["locked_revision"])
                self.assertFalse(retry_body["reviewed_pages"]["2"])

                with create_session_factory(engine)() as db:
                    revs = (
                        db.execute(
                            select(ReviewRevisionORM)
                            .where(ReviewRevisionORM.document_id == doc_id)
                            .order_by(ReviewRevisionORM.revision_no.asc())
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual([r.status for r in revs], ["SUPERSEDED", "SUPERSEDED", "SUPERSEDED", "DRAFT"])
                    retry_jobs = db.execute(select(JobORM).where(JobORM.document_id == doc_id)).scalars().all()
                    self.assertEqual(len(retry_jobs), 1)
                    self.assertEqual(retry_jobs[0].job_type, "ANALYZE")
                    audit_actions = [
                        a.action
                        for a in db.execute(select(AuditLogORM)).scalars().all()
                    ]
                    self.assertIn("REVIEW_LOCKED", audit_actions)
                    self.assertIn("PAGE_RETRY_REQUESTED", audit_actions)

    def test_05_multipage_spa_login_index_and_zero_pymupdf_in_storage_and_services(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, _, _, _ = _create_app_with_storage(tmp_dir)
            with TestClient(app) as client:
                login_page = client.get("/login/")
                self.assertEqual(login_page.status_code, 200)
                self.assertIn("Login Page", login_page.text)

        repo_root = Path(__file__).resolve().parent.parent
        guarded = [
            *sorted((repo_root / "app" / "storage").rglob("*.py")),
            *sorted((repo_root / "app" / "services").rglob("*.py")),
            *sorted((repo_root / "app" / "api").rglob("*.py")),
            repo_root / "app" / "main.py",
        ]
        for py_file in guarded:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], ("fitz", "pymupdf"))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".")[0], ("fitz", "pymupdf"))

    def test_06_security_hardening_preauth_upload_401_body_limit_retry_dedup_and_required_rev(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, temp_dir = _create_app_with_storage(tmp_dir, max_file_size_mb=1)
            doc_id = _seed_analyzed_doc(engine, storage_root)

            with TestClient(app) as anon, TestClient(app) as client:
                # 1. Unauthenticated upload rejected at ASGI middleware BEFORE spooling body -> 401
                anon_upload = anon.post(
                    "/api/v1/documents",
                    content=b"X" * (3 * 1024 * 1024),
                    headers={"Content-Type": "multipart/form-data; boundary=abc"},
                )
                self.assertEqual(anon_upload.status_code, 401)
                self.assertEqual(anon_upload.json()["error_code"], "AUTHENTICATION_REQUIRED")
                self.assertEqual(list(temp_dir.glob("*")), [])

                # 2. Oversized authenticated upload rejected at ASGI middleware -> 413 before spooling
                csrf = _login(client, "alice", "AliceStrongPass!2026")
                huge_body = client.post(
                    "/api/v1/documents",
                    headers={
                        CSRF_HEADER_NAME: csrf,
                        "Content-Type": "multipart/form-data; boundary=abc",
                    },
                    content=b"A" * (3 * 1024 * 1024),
                )
                self.assertEqual(huge_body.status_code, 413)
                self.assertEqual(huge_body.json()["error_code"], "PAYLOAD_TOO_LARGE")

                # 3. Omitting expected_revision_no on existing revision is rejected -> 422
                missing_rev = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"regions": []},
                )
                self.assertEqual(missing_rev.status_code, 422)
                self.assertEqual(missing_rev.json()["error_code"], "VALIDATION_ERROR")

                # 4. Duplicate retry while ANALYZE job is active returns 409 ANALYSIS_ALREADY_IN_PROGRESS
                first_retry = client.post(
                    f"/api/v1/documents/{doc_id}/pages/1/retry",
                    headers={CSRF_HEADER_NAME: csrf},
                )
                self.assertEqual(first_retry.status_code, 200)
                second_retry = client.post(
                    f"/api/v1/documents/{doc_id}/pages/1/retry",
                    headers={CSRF_HEADER_NAME: csrf},
                )
                self.assertEqual(second_retry.status_code, 409)
                self.assertEqual(second_retry.json()["error_code"], "ANALYSIS_ALREADY_IN_PROGRESS")

    def test_07_preauth_upload_rejects_dummy_jwt_and_missing_csrf_and_chunked_413(self) -> None:
        import datetime

        import jwt as pyjwt

        from app.security.csrf import SESSION_COOKIE_NAME

        with tempfile.TemporaryDirectory() as tmp_dir:
            app, _, _, temp_dir = _create_app_with_storage(tmp_dir, max_file_size_mb=1)
            with TestClient(app) as anon, TestClient(app) as client:
                # 1. Dummy access_token cookie cannot bypass pre-auth multipart guard -> 401
                dummy_res = anon.post(
                    "/api/v1/documents",
                    content=b"X" * (3 * 1024 * 1024),
                    headers={
                        "Cookie": f"{SESSION_COOKIE_NAME}=forged-dummy-token",
                        "Content-Type": "multipart/form-data; boundary=abc",
                    },
                )
                self.assertEqual(dummy_res.status_code, 401)
                self.assertEqual(dummy_res.json()["error_code"], "INVALID_TOKEN")
                self.assertEqual(list(temp_dir.glob("*")), [])

                # 2. Expired JWT cookie rejected before multipart parsing -> 401 TOKEN_EXPIRED
                expired_tok = pyjwt.encode(
                    {
                        "sub": "u-alice-001",
                        "jti": "expired-jti",
                        "exp": int(
                            (
                                datetime.datetime.now(datetime.timezone.utc)
                                - datetime.timedelta(minutes=5)
                            ).timestamp()
                        ),
                    },
                    TEST_JWT_SECRET,
                    algorithm="HS256",
                )
                expired_res = anon.post(
                    "/api/v1/documents",
                    content=b"X" * (3 * 1024 * 1024),
                    headers={
                        "Cookie": f"{SESSION_COOKIE_NAME}={expired_tok}",
                        "Content-Type": "multipart/form-data; boundary=abc",
                    },
                )
                self.assertEqual(expired_res.status_code, 401)
                self.assertEqual(expired_res.json()["error_code"], "TOKEN_EXPIRED")

                # 3. Valid session cookie without CSRF header rejected -> 403 BEFORE body size/spooling
                csrf = _login(client, "alice", "AliceStrongPass!2026")
                missing_csrf_big = client.post(
                    "/api/v1/documents",
                    content=b"X" * (3 * 1024 * 1024),
                    headers={"Content-Type": "multipart/form-data; boundary=abc"},
                )
                self.assertEqual(missing_csrf_big.status_code, 403)
                self.assertEqual(missing_csrf_big.json()["error_code"], "CSRF_VALIDATION_FAILED")
                self.assertEqual(list(temp_dir.glob("*")), [])

                # 4. Chunked streaming upload (no Content-Length) exceeding limit -> 413 PAYLOAD_TOO_LARGE
                def oversized_multipart_chunks():
                    yield b"--abc\r\nContent-Disposition: form-data; name=\"file\"; filename=\"big.pdf\"\r\nContent-Type: application/pdf\r\n\r\n%PDF-1.4\n"
                    chunk = b"B" * (256 * 1024)
                    for _ in range(12):  # 3 MiB > 1 MiB + 1 MiB framing headroom
                        yield chunk
                    yield b"\r\n--abc--\r\n"

                chunked_upload = client.post(
                    "/api/v1/documents",
                    headers={
                        CSRF_HEADER_NAME: csrf,
                        "Content-Type": "multipart/form-data; boundary=abc",
                    },
                    content=oversized_multipart_chunks(),
                )
                self.assertEqual(chunked_upload.status_code, 413)
                self.assertEqual(chunked_upload.json()["error_code"], "PAYLOAD_TOO_LARGE")
                self.assertEqual(list(temp_dir.glob("*")), [])

                # 5. Chunked streaming JSON body (no Content-Length) exceeding 4 MiB -> 413 PAYLOAD_TOO_LARGE
                def oversized_json_chunks():
                    yield b'{"username":"alice","password":"'
                    chunk = b"Z" * (512 * 1024)
                    for _ in range(10):  # 5 MiB > 4 MiB default cap
                        yield chunk
                    yield b'"}'

                chunked_json = anon.post(
                    "/api/v1/auth/login",
                    headers={"Content-Type": "application/json"},
                    content=oversized_json_chunks(),
                )
                self.assertEqual(chunked_json.status_code, 413)
                self.assertEqual(chunked_json.json()["error_code"], "PAYLOAD_TOO_LARGE")

    def test_08_review_provenance_integrity_and_lock_blocked_while_analyze_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, _ = _create_app_with_storage(tmp_dir)
            doc_id = _seed_analyzed_doc(engine, storage_root)

            with TestClient(app) as client:
                csrf = _login(client, "alice", "AliceStrongPass!2026")

                # 1. Silently omitting auto-detected region reg-001 rejected -> 422 MISSING_AUTO_REGIONS
                omit_auto = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 1,
                        "reviewed_pages": {"1": True, "2": True},
                        "regions": [],
                    },
                )
                self.assertEqual(omit_auto.status_code, 422)
                self.assertEqual(omit_auto.json()["error_code"], "MISSING_AUTO_REGIONS")

                # 2. Duplicate region_id rejected -> 422 DUPLICATE_REGION_ID
                dup_res = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 1,
                        "regions": [
                            {
                                "region_id": "reg-001",
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            },
                            {
                                "region_id": "reg-001",
                                "page_number": 1,
                                "status": "REJECTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            },
                        ],
                    },
                )
                self.assertEqual(dup_res.status_code, 422)
                self.assertEqual(dup_res.json()["error_code"], "DUPLICATE_REGION_ID")

                # 3. Unknown region_id with non-MANUAL status rejected -> 422 INVALID_REGION_PROVENANCE
                spoof_auto = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 1,
                        "regions": [
                            {
                                "region_id": "reg-001",
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            },
                            {
                                "region_id": "spoofed-auto-id",
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "PERSON",
                                "visual_rects": [[10.0, 20.0, 100.0, 40.0]],
                            },
                        ],
                    },
                )
                self.assertEqual(spoof_auto.status_code, 422)
                self.assertEqual(spoof_auto.json()["error_code"], "INVALID_REGION_PROVENANCE")

                # 4. Converting existing auto region into MANUAL rejected -> 422 INVALID_REGION_STATUS_TRANSITION
                auto_to_manual = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 1,
                        "regions": [
                            {
                                "region_id": "reg-001",
                                "page_number": 1,
                                "status": "MANUAL",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(auto_to_manual.status_code, 422)
                self.assertEqual(
                    auto_to_manual.json()["error_code"], "INVALID_REGION_STATUS_TRANSITION"
                )

                # 5. Accept auto region + add manual region -> rev 2; then trying to convert manual->ACCEPTED rejected
                rev2 = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 1,
                        "reviewed_pages": {"1": True, "2": True},
                        "regions": [
                            {
                                "region_id": "reg-001",
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            },
                            {
                                "region_id": "manual-1",
                                "page_number": 2,
                                "status": "MANUAL",
                                "canonical_group": "MANUAL",
                                "visual_rects": [[20.0, 20.0, 120.0, 60.0]],
                            },
                        ],
                    },
                )
                self.assertEqual(rev2.status_code, 200)
                rev2_regions = rev2.json()["regions"]
                rev2_auto = next(r for r in rev2_regions if r["provenance"] == "auto")
                rev2_manual = next(r for r in rev2_regions if r["provenance"] == "manual")

                manual_to_auto = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 2,
                        "regions": [
                            {
                                "region_id": rev2_auto["region_id"],
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            },
                            {
                                "region_id": rev2_manual["region_id"],
                                "page_number": 2,
                                "status": "ACCEPTED",
                                "canonical_group": "MANUAL",
                                "visual_rects": [[20.0, 20.0, 120.0, 60.0]],
                            },
                        ],
                    },
                )
                self.assertEqual(manual_to_auto.status_code, 422)
                self.assertEqual(
                    manual_to_auto.json()["error_code"], "INVALID_REGION_STATUS_TRANSITION"
                )

                # 6. Retry queues ANALYZE job; BOTH PATCH /review and POST /review/lock MUST be blocked -> 409
                retry_res = client.post(
                    f"/api/v1/documents/{doc_id}/pages/2/retry",
                    headers={CSRF_HEADER_NAME: csrf},
                )
                self.assertEqual(retry_res.status_code, 200)
                retry_data = retry_res.json()
                retry_auto = next(r for r in retry_data["regions"] if r["provenance"] == "auto")

                patch_while_queued = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": retry_data["revision_no"],
                        "reviewed_pages": {"1": True, "2": True},
                        "regions": [
                            {
                                "region_id": retry_auto["region_id"],
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(patch_while_queued.status_code, 409)
                self.assertEqual(
                    patch_while_queued.json()["error_code"], "ANALYSIS_ALREADY_IN_PROGRESS"
                )

                lock_while_queued = client.post(
                    f"/api/v1/documents/{doc_id}/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": retry_data["revision_no"]},
                )
                self.assertEqual(lock_while_queued.status_code, 409)
                self.assertEqual(
                    lock_while_queued.json()["error_code"], "ANALYSIS_ALREADY_IN_PROGRESS"
                )

                # Mark job RUNNING -> still blocked with 409 on both PATCH and LOCK
                with create_session_factory(engine)() as db:
                    job = db.execute(select(JobORM).where(JobORM.document_id == doc_id)).scalar_one()
                    job.status = "RUNNING"
                    db.commit()

                patch_while_running = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": retry_data["revision_no"],
                        "reviewed_pages": {"1": True, "2": True},
                        "regions": [
                            {
                                "region_id": retry_auto["region_id"],
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(patch_while_running.status_code, 409)
                self.assertEqual(
                    patch_while_running.json()["error_code"], "ANALYSIS_ALREADY_IN_PROGRESS"
                )

                lock_while_running = client.post(
                    f"/api/v1/documents/{doc_id}/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": retry_data["revision_no"]},
                )
                self.assertEqual(lock_while_running.status_code, 409)
                self.assertEqual(
                    lock_while_running.json()["error_code"], "ANALYSIS_ALREADY_IN_PROGRESS"
                )

                # Once job SUCCEEDED -> PATCH marks page 2 reviewed and LOCK succeeds
                with create_session_factory(engine)() as db:
                    job = db.execute(select(JobORM).where(JobORM.document_id == doc_id)).scalar_one()
                    job.status = "SUCCEEDED"
                    db.commit()

                mark_reviewed = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": retry_data["revision_no"],
                        "reviewed_pages": {"1": True, "2": True},
                        "regions": [
                            {
                                "region_id": retry_auto["region_id"],
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(mark_reviewed.status_code, 200)

                lock_after_done = client.post(
                    f"/api/v1/documents/{doc_id}/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": mark_reviewed.json()["revision_no"]},
                )
                self.assertEqual(lock_after_done.status_code, 200)
                self.assertEqual(lock_after_done.json()["revision_status"], "LOCKED")

    def test_09_issue40_lock_completeness_entity_id_immutability_preauth_and_pagination(self) -> None:
        from app.security.csrf import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME

        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, temp_dir = _create_app_with_storage(tmp_dir, max_file_size_mb=1)
            doc_id = _seed_analyzed_doc(engine, storage_root)

            # Seed page warnings + a second SCANNED_FLATTENED doc + a PENDING_INTAKE doc + a REJECTED doc
            with create_session_factory(engine)() as db:
                pg1 = db.get(DocumentPageORM, "pg-001")
                assert pg1 is not None
                pg1.warnings = ["LOW_CONTRAST_SCAN"]

                db.add_all(
                    [
                        DocumentORM(
                            id="doc-incomplete",
                            owner_id="u-alice-001",
                            original_filename="partial.pdf",
                            file_size_bytes=1024,
                            sha256_checksum="b" * 64,
                            status="ANALYZED",
                            page_count=2,
                            storage_path=str(storage_root / "originals" / "doc-incomplete.pdf"),
                        ),
                        DocumentPageORM(
                            id="pg-inc-1",
                            document_id="doc-incomplete",
                            page_number=1,
                            classification="SCANNED_FLATTENED",
                            quality="OK",
                            unrot_width=595.0,
                            unrot_height=842.0,
                            visual_width=595.0,
                            visual_height=842.0,
                            rotation_deg=0,
                            has_untrusted_ocr_layer=False,
                        ),
                        ReviewRevisionORM(
                            id="rev-inc-1",
                            document_id="doc-incomplete",
                            revision_no=1,
                            status="DRAFT",
                            reviewed_pages={"1": True},
                        ),
                        DocumentORM(
                            id="doc-pending",
                            owner_id="u-alice-001",
                            original_filename="pending.pdf",
                            file_size_bytes=1024,
                            sha256_checksum="c" * 64,
                            status="PENDING_INTAKE",
                            page_count=0,
                            storage_path=str(storage_root / "originals" / "doc-pending.pdf"),
                        ),
                        DocumentORM(
                            id="doc-rejected",
                            owner_id="u-alice-001",
                            original_filename="rejected.pdf",
                            file_size_bytes=1024,
                            sha256_checksum="f" * 64,
                            status="REJECTED",
                            page_count=0,
                            storage_path=str(storage_root / "originals" / "doc-rejected.pdf"),
                        ),
                    ]
                )
                db.commit()

            with TestClient(app) as client:
                csrf = _login(client, "alice", "AliceStrongPass!2026")

                # 1. Critical lock completeness: missing page 2 of page_count=2 MUST fail with 422
                lock_incomplete = client.post(
                    "/api/v1/documents/doc-incomplete/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": 1},
                )
                self.assertEqual(lock_incomplete.status_code, 422)
                self.assertEqual(
                    lock_incomplete.json()["error_code"], "LOCK_PRECONDITION_FAILED"
                )

                # Non-ANALYZED status with complete pages MUST also fail lock -> 422
                with create_session_factory(engine)() as db:
                    d_inc = db.get(DocumentORM, "doc-incomplete")
                    assert d_inc is not None
                    d_inc.status = "PENDING_INTAKE"
                    d_inc.page_count = 1
                    db.commit()
                lock_non_analyzed = client.post(
                    "/api/v1/documents/doc-incomplete/review/lock",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={"expected_revision_no": 1},
                )
                self.assertEqual(lock_non_analyzed.status_code, 422)
                self.assertEqual(
                    lock_non_analyzed.json()["error_code"], "LOCK_PRECONDITION_FAILED"
                )

                # 2. PATCH /review blocked on PENDING_INTAKE and REJECTED documents -> 422
                for bad_doc_id in ("doc-pending", "doc-rejected"):
                    bad_patch = client.patch(
                        f"/api/v1/documents/{bad_doc_id}/review",
                        headers={CSRF_HEADER_NAME: csrf},
                        json={"regions": []},
                    )
                    self.assertEqual(bad_patch.status_code, 422)
                    self.assertEqual(
                        bad_patch.json()["error_code"], "REVIEW_PRECONDITION_FAILED"
                    )

                # 3. GET /review exposes warnings & read-only entity_id
                rev1 = client.get(f"/api/v1/documents/{doc_id}/review").json()
                self.assertEqual(rev1["pages"][0]["warnings"], ["LOW_CONTRAST_SCAN"])
                self.assertEqual(rev1["regions"][0]["entity_id"], "ent-001")

                # 4. Auto region cannot change page_number or visual_rects -> 422 AUTO_REGION_IMMUTABLE
                move_page = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 1,
                        "regions": [
                            {
                                "region_id": "reg-001",
                                "page_number": 2,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(move_page.status_code, 422)
                self.assertEqual(move_page.json()["error_code"], "AUTO_REGION_IMMUTABLE")

                resize_auto = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 1,
                        "regions": [
                            {
                                "region_id": "reg-001",
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[10.0, 10.0, 300.0, 200.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(resize_auto.status_code, 422)
                self.assertEqual(resize_auto.json()["error_code"], "AUTO_REGION_IMMUTABLE")

                # 5. Client can correlate auto region across revisions using stable entity_id
                save_by_entity = client.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf},
                    json={
                        "expected_revision_no": 1,
                        "reviewed_pages": {"1": True, "2": True},
                        "regions": [
                            {
                                "region_id": "ent-001",
                                "page_number": 1,
                                "status": "ACCEPTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(save_by_entity.status_code, 200)
                self.assertEqual(save_by_entity.json()["regions"][0]["entity_id"], "ent-001")

                # 6. GET /documents pagination + SCANNED_FLATTENED -> SCANNED
                all_docs = client.get("/api/v1/documents").json()["documents"]
                self.assertEqual(len(all_docs), 4)
                inc_entry = next(d for d in all_docs if d["document_id"] == "doc-incomplete")
                self.assertEqual(inc_entry["page_type"], "SCANNED")

                page1_docs = client.get("/api/v1/documents?limit=2&offset=0").json()["documents"]
                page2_docs = client.get("/api/v1/documents?limit=2&offset=2").json()["documents"]
                self.assertEqual(len(page1_docs), 2)
                self.assertEqual(len(page2_docs), 2)
                self.assertEqual(
                    {d["document_id"] for d in page1_docs} | {d["document_id"] for d in page2_docs},
                    {d["document_id"] for d in all_docs},
                )

                # 7. Upload preauth checks Origin, Sec-Fetch-Site, non-ASCII CSRF, revoked session & inactive user BEFORE spooling
                bad_origin = client.post(
                    "/api/v1/documents",
                    content=b"X" * (3 * 1024 * 1024),
                    headers={
                        CSRF_HEADER_NAME: csrf,
                        "Origin": "https://evil.example",
                        "Content-Type": "multipart/form-data; boundary=abc",
                    },
                )
                self.assertEqual(bad_origin.status_code, 403)
                self.assertEqual(bad_origin.json()["error_code"], "CSRF_ORIGIN_REJECTED")
                self.assertEqual(list(temp_dir.glob("*")), [])

                bad_sfs = client.post(
                    "/api/v1/documents",
                    content=b"X" * (3 * 1024 * 1024),
                    headers={
                        CSRF_HEADER_NAME: csrf,
                        "Sec-Fetch-Site": "cross-site",
                        "Content-Type": "multipart/form-data; boundary=abc",
                    },
                )
                self.assertEqual(bad_sfs.status_code, 403)
                self.assertEqual(bad_sfs.json()["error_code"], "CSRF_ORIGIN_REJECTED")

                # Non-ASCII raw latin-1 CSRF on upload preauth returns 403 JSON (not plain-text 500)
                import asyncio
                import json

                saved_access = client.cookies.get(SESSION_COOKIE_NAME)
                assert saved_access is not None
                captured_upload: list[dict] = []

                async def _recv_upload():
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def _send_upload(msg):
                    captured_upload.append(msg)

                non_ascii_scope = {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": "/api/v1/documents",
                    "raw_path": b"/api/v1/documents",
                    "query_string": b"",
                    "client": ("127.0.0.1", 50000),
                    "server": ("testserver", 80),
                    "headers": [
                        (b"host", b"testserver"),
                        (
                            b"cookie",
                            f"{SESSION_COOKIE_NAME}={saved_access}; {CSRF_COOKIE_NAME}=".encode("ascii")
                            + b"bad-\xe9",
                        ),
                        (b"x-csrf-token", b"bad-\xe9"),
                        (b"content-type", b"multipart/form-data; boundary=abc"),
                    ],
                    "app": app,
                }
                asyncio.run(app(non_ascii_scope, _recv_upload, _send_upload))
                start_msg = next(m for m in captured_upload if m["type"] == "http.response.start")
                body_bytes = b"".join(
                    m.get("body", b"") for m in captured_upload if m["type"] == "http.response.body"
                )
                self.assertEqual(start_msg["status"], 403)
                self.assertEqual(
                    json.loads(body_bytes.decode("utf-8"))["error_code"],
                    "CSRF_VALIDATION_FAILED",
                )

                # Logout revokes session; replaying old unexpired JWT + CSRF MUST fail 401 BEFORE spooling
                logout_res = client.post(
                    "/api/v1/auth/logout",
                    headers={CSRF_HEADER_NAME: csrf},
                )
                self.assertEqual(logout_res.status_code, 204)
                with TestClient(app) as replay_client:
                    revoked_upload = replay_client.post(
                        "/api/v1/documents",
                        content=b"X" * (3 * 1024 * 1024),
                        headers={
                            "Cookie": f"{SESSION_COOKIE_NAME}={saved_access}; {CSRF_COOKIE_NAME}={csrf}",
                            CSRF_HEADER_NAME: csrf,
                            "Content-Type": "multipart/form-data; boundary=abc",
                        },
                    )
                    self.assertEqual(revoked_upload.status_code, 401)
                    self.assertEqual(revoked_upload.json()["error_code"], "SESSION_REVOKED")
                    self.assertEqual(list(temp_dir.glob("*")), [])

                # Inactive user with valid session JWT MUST fail 401 BEFORE spooling
                csrf2 = _login(client, "alice", "AliceStrongPass!2026")
                with create_session_factory(engine)() as db:
                    alice_row = db.get(UserORM, "u-alice-001")
                    assert alice_row is not None
                    alice_row.is_active = False
                    db.commit()
                inactive_upload = client.post(
                    "/api/v1/documents",
                    content=b"X" * (3 * 1024 * 1024),
                    headers={
                        CSRF_HEADER_NAME: csrf2,
                        "Content-Type": "multipart/form-data; boundary=abc",
                    },
                )
                self.assertEqual(inactive_upload.status_code, 401)
                self.assertEqual(inactive_upload.json()["error_code"], "USER_INACTIVE")
                self.assertEqual(list(temp_dir.glob("*")), [])


if __name__ == "__main__":
    unittest.main()
