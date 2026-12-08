"""Integration tests for BE-11 (tombstone delete & retention), BE-10 (export/jobs API), and OPS-02/04/05."""

from __future__ import annotations

import ast
import datetime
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
    ExportArtifactORM,
    JobORM,
    ReviewRegionORM,
    ReviewRevisionORM,
    SessionORM,
    UserORM,
    VerificationReportORM,
)
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.security.auth import hash_password
from app.security.csrf import CSRF_HEADER_NAME
from app.services.retention_service import purge_expired_documents
from app.storage.local_store import LocalDocumentStore
from config.system_config import SystemConfig

TEST_JWT_SECRET = "test-strong-jwt-secret-key-at-least-32-chars-0123456789"
MINIMAL_PDF_BYTES = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
MINIMAL_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
    b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _setup_app(tmp_dir: str):
    root = Path(tmp_dir)
    storage_root = root / "private"
    temp_dir = root / "temp"
    cfg = SystemConfig(
        app_env="test",
        jwt_secret_key=TEST_JWT_SECRET,
        cookie_secure=False,
        storage_root=storage_root,
        temp_storage_dir=temp_dir,
        max_file_size_mb=5,
        retention_days=7,
    )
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
                UserORM(
                    id="u-admin-003",
                    username="admin",
                    password_hash=hash_password("AdminStrongPass!2026"),
                    role="admin",
                    is_active=True,
                ),
            ]
        )
        db.commit()

    app = create_app(config=cfg, engine=engine)
    return app, engine, storage_root, temp_dir


def _login(client: TestClient, username: str, password: str) -> str:
    res = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["csrf_token"]


def _seed_locked_doc(
    engine,
    storage_root: Path,
    temp_dir: Path,
    *,
    doc_id: str,
    owner_id: str = "u-alice-001",
    filename: str = "salary_report_vn.pdf",
    revision_status: str = "LOCKED",
    created_at: datetime.datetime | None = None,
) -> tuple[str, str]:
    now = created_at or datetime.datetime.now(datetime.timezone.utc)
    rev_id = f"rev-{doc_id}-1"
    reg_id = f"reg-{doc_id}-1"

    (storage_root / "originals").mkdir(parents=True, exist_ok=True)
    (storage_root / "previews" / doc_id).mkdir(parents=True, exist_ok=True)
    temp_dir.mkdir(parents=True, exist_ok=True)

    orig_path = storage_root / "originals" / f"{doc_id}.pdf"
    orig_path.write_bytes(MINIMAL_PDF_BYTES)
    (storage_root / "previews" / doc_id / "page_1.png").write_bytes(MINIMAL_PNG_BYTES)
    (temp_dir / f"quarantine_{doc_id}.pdf").write_bytes(MINIMAL_PDF_BYTES)

    with create_session_factory(engine)() as db:
        db.add(
            DocumentORM(
                id=doc_id,
                owner_id=owner_id,
                original_filename=filename,
                file_size_bytes=len(MINIMAL_PDF_BYTES),
                sha256_checksum=hashlib.sha256(MINIMAL_PDF_BYTES).hexdigest(),
                status="ANALYZED",
                page_count=1,
                storage_path=str(orig_path),
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            DocumentPageORM(
                id=f"pg-{doc_id}-1",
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
                preview_path=str(storage_root / "previews" / doc_id / "page_1.png"),
                created_at=now,
            )
        )
        db.add(
            DetectedEntityORM(
                id=f"ent-{doc_id}-1",
                document_id=doc_id,
                page_number=1,
                raw_label="IDCARDNUM",
                canonical_group="ID_NUMBER",
                char_start=0,
                char_end=12,
                text_hash="f" * 64,
                confidence_score=0.95,
                source="hybrid",
                model_version="1.0.0",
                created_at=now,
            )
        )
        db.add(
            ReviewRevisionORM(
                id=rev_id,
                document_id=doc_id,
                revision_no=1,
                status=revision_status,
                pipeline_version="1.0.0",
                model_version="1.0.0",
                reviewed_pages={"1": True},
                locked_by_user_id=owner_id if revision_status == "LOCKED" else None,
                locked_at=now if revision_status == "LOCKED" else None,
                created_at=now,
            )
        )
        db.add(
            ReviewRegionORM(
                id=reg_id,
                revision_id=rev_id,
                entity_id=f"ent-{doc_id}-1",
                page_number=1,
                canonical_group="ID_NUMBER",
                visual_rects=[[50.0, 100.0, 200.0, 120.0]],
                status="ACCEPTED" if revision_status == "LOCKED" else "PROPOSED",
                provenance="auto",
                created_at=now,
            )
        )
        db.commit()
    return rev_id, reg_id


class TestLifecycleExportsAndOps(unittest.TestCase):
    """End-to-end tests for BE-11, BE-10 API layer, Jobs API, and OPS-02/04/05."""

    def test_01_be11_tombstone_delete_cancels_jobs_purges_pii_rows_and_files_and_blocks_idor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, temp_dir = _setup_app(tmp_dir)
            doc_id = "doc-del-001"
            rev_id, _ = _seed_locked_doc(engine, storage_root, temp_dir, doc_id=doc_id)

            # Seed export artifact, verification report, active jobs, temp job dir, and outside-root file
            exports_dir = storage_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)
            export_path = exports_dir / "exp-del-001.pdf"
            export_path.write_bytes(MINIMAL_PDF_BYTES)

            staging_dir = temp_dir / "export_job-del-run"
            staging_dir.mkdir(parents=True, exist_ok=True)
            (staging_dir / "redacted.pdf").write_bytes(MINIMAL_PDF_BYTES)

            outside_file = Path(tmp_dir) / "do_not_delete_outside.txt"
            outside_file.write_text("must survive purge", encoding="utf-8")

            # Actively exercise managed-root containment & non-following symlink purge:
            # 1) symlink inside previews/<doc_id>/ pointing to outside_file
            evil_symlink = storage_root / "previews" / doc_id / "evil_link.png"
            evil_symlink.symlink_to(outside_file)

            with create_session_factory(engine)() as db:
                # 2) out-of-root path stored in DB preview_path (passed via extra_paths)
                page_row = db.get(DocumentPageORM, f"pg-{doc_id}-1")
                assert page_row is not None
                page_row.preview_path = str(outside_file)
                db.add_all(
                    [
                        JobORM(
                            id="job-del-queued",
                            document_id=doc_id,
                            job_type="ANALYZE",
                            status="QUEUED",
                        ),
                        JobORM(
                            id="job-del-run",
                            document_id=doc_id,
                            job_type="EXPORT",
                            status="RUNNING",
                            error_message="previous detail on salary_report_vn.pdf",
                        ),
                        ExportArtifactORM(
                            id="exp-del-001",
                            document_id=doc_id,
                            revision_id=rev_id,
                            storage_path=str(export_path),
                            sha256_checksum=hashlib.sha256(MINIMAL_PDF_BYTES).hexdigest(),
                            file_size_bytes=len(MINIMAL_PDF_BYTES),
                        ),
                        VerificationReportORM(
                            id="ver-del-001",
                            export_id="exp-del-001",
                            overall_status="PASS",
                            details={"ver_01": "PASS"},
                        ),
                    ]
                )
                db.commit()

            with TestClient(app) as client_alice, TestClient(app) as client_bob:
                csrf_alice = _login(client_alice, "alice", "AliceStrongPass!2026")
                csrf_bob = _login(client_bob, "bob", "BobStrongPass!2026")

                # Cross-user Bob blocked -> 403
                bob_del = client_bob.delete(
                    f"/api/v1/documents/{doc_id}",
                    headers={CSRF_HEADER_NAME: csrf_bob},
                )
                self.assertEqual(bob_del.status_code, 403)

                # Missing CSRF rejected -> 403
                no_csrf = client_alice.delete(f"/api/v1/documents/{doc_id}")
                self.assertEqual(no_csrf.status_code, 403)

                # Owner deletes with valid CSRF -> 200 DELETED
                ok_del = client_alice.delete(
                    f"/api/v1/documents/{doc_id}",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                )
                self.assertEqual(ok_del.status_code, 200)
                body = ok_del.json()
                self.assertEqual(body["status"], "DELETED")
                self.assertEqual(body["cancelled_jobs"], 2)
                self.assertGreaterEqual(body["purged_files"], 5)

                # All document endpoints now return 404
                self.assertEqual(client_alice.get(f"/api/v1/documents/{doc_id}/review").status_code, 404)
                self.assertEqual(
                    client_alice.get(f"/api/v1/documents/{doc_id}/pages/1/preview").status_code, 404
                )
                self.assertEqual(
                    client_alice.get(f"/api/v1/documents/{doc_id}/exports/exp-del-001/download").status_code,
                    404,
                )
                self.assertEqual(
                    client_alice.delete(
                        f"/api/v1/documents/{doc_id}", headers={CSRF_HEADER_NAME: csrf_alice}
                    ).status_code,
                    404,
                )

            # Verify DB PII purge + tombstone + cancelled jobs + audit event
            with create_session_factory(engine)() as db:
                doc = db.get(DocumentORM, doc_id)
                assert doc is not None
                self.assertIsNotNone(doc.deleted_at)
                self.assertEqual(doc.original_filename, "[DELETED]")
                self.assertEqual(doc.storage_path, "")
                self.assertEqual(db.execute(select(DocumentPageORM)).scalars().all(), [])
                self.assertEqual(db.execute(select(DetectedEntityORM)).scalars().all(), [])
                self.assertEqual(db.execute(select(ReviewRegionORM)).scalars().all(), [])
                self.assertEqual(db.execute(select(ReviewRevisionORM)).scalars().all(), [])
                self.assertEqual(db.execute(select(ExportArtifactORM)).scalars().all(), [])
                self.assertEqual(db.execute(select(VerificationReportORM)).scalars().all(), [])

                jobs = db.execute(select(JobORM).where(JobORM.document_id == doc_id)).scalars().all()
                self.assertEqual({j.status for j in jobs}, {"CANCELLED"})
                self.assertTrue(all(j.error_message is None for j in jobs))

                del_audits = (
                    db.execute(select(AuditLogORM).where(AuditLogORM.action == "DOCUMENT_DELETED"))
                    .scalars()
                    .all()
                )
                self.assertEqual(len(del_audits), 1)
                self.assertEqual(del_audits[0].resource_id, doc_id)

            # Verify disk purge + non-following symlink removal + managed-root containment
            self.assertFalse((storage_root / "originals" / f"{doc_id}.pdf").exists())
            self.assertFalse((storage_root / "previews" / doc_id).exists())
            self.assertFalse(evil_symlink.exists() or evil_symlink.is_symlink())
            self.assertFalse((temp_dir / f"quarantine_{doc_id}.pdf").exists())
            self.assertFalse(export_path.exists())
            self.assertFalse(staging_dir.exists())
            self.assertTrue(outside_file.is_file())
            self.assertEqual(outside_file.read_text(encoding="utf-8"), "must survive purge")

    def test_02_be11_retention_ttl_purge_and_expired_sessions_cleanup(self) -> None:
        from unittest import mock

        from app.services import retention_service

        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, storage_root, temp_dir = _setup_app(tmp_dir)
            now = datetime.datetime.now(datetime.timezone.utc)
            _seed_locked_doc(
                engine,
                storage_root,
                temp_dir,
                doc_id="doc-old-001",
                created_at=now - datetime.timedelta(days=10),
            )
            _seed_locked_doc(
                engine,
                storage_root,
                temp_dir,
                doc_id="doc-old-002",
                created_at=now - datetime.timedelta(days=9),
            )
            fresh_rev_id, _ = _seed_locked_doc(
                engine,
                storage_root,
                temp_dir,
                doc_id="doc-fresh-003",
                created_at=now - datetime.timedelta(days=1),
            )

            # Seed an aged orphaned flat export PDF (post-commit crash), a brand-new in-flight export
            # (within 60s grace window), and an active DB-referenced export
            import os

            exports_dir = storage_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)
            orphaned_export = exports_dir / "orphaned-crash.pdf"
            orphaned_export.write_bytes(MINIMAL_PDF_BYTES)
            stale_ts = (now - datetime.timedelta(minutes=5)).timestamp()
            os.utime(orphaned_export, (stale_ts, stale_ts))

            inflight_export = exports_dir / "inflight-commit.pdf"
            inflight_export.write_bytes(MINIMAL_PDF_BYTES)

            active_export = exports_dir / "active-keep.pdf"
            active_export.write_bytes(MINIMAL_PDF_BYTES)

            # Seed an expired session, an active session, and an active ExportArtifactORM
            with create_session_factory(engine)() as db:
                db.add_all(
                    [
                        ExportArtifactORM(
                            id="exp-fresh-keep",
                            document_id="doc-fresh-003",
                            revision_id=fresh_rev_id,
                            storage_path=str(active_export),
                            sha256_checksum=hashlib.sha256(MINIMAL_PDF_BYTES).hexdigest(),
                            file_size_bytes=len(MINIMAL_PDF_BYTES),
                        ),
                        SessionORM(
                            id="sess-expired",
                            user_id="u-alice-001",
                            token_jti="jti-exp",
                            ip_address="127.0.0.1",
                            is_revoked=False,
                            expires_at=now - datetime.timedelta(minutes=10),
                        ),
                        SessionORM(
                            id="sess-active",
                            user_id="u-alice-001",
                            token_jti="jti-act",
                            ip_address="127.0.0.1",
                            is_revoked=False,
                            expires_at=now + datetime.timedelta(hours=1),
                        ),
                    ]
                )
                db.commit()

            # Simulate concurrent user deletion of doc-old-001 right before the retention loop reaches it
            real_delete = retention_service.delete_document_tombstone

            def racing_delete(db_sess, *, doc, store, actor_user_id, reason="user_delete"):
                if doc.id == "doc-old-001":
                    doc.deleted_at = now
                    db_sess.commit()
                return real_delete(
                    db_sess,
                    doc=doc,
                    store=store,
                    actor_user_id=actor_user_id,
                    reason=reason,
                )

            store = LocalDocumentStore(storage_root=storage_root, temp_storage_dir=temp_dir)
            with (
                create_session_factory(engine)() as db,
                mock.patch.object(
                    retention_service, "delete_document_tombstone", side_effect=racing_delete
                ),
            ):
                summary = purge_expired_documents(
                    db, store=store, retention_days=7, now=now, batch_size=1
                )

            self.assertEqual(summary["concurrently_deleted_skipped"], 1)
            self.assertEqual(summary["expired_documents_deleted"], 1)
            self.assertEqual(summary["orphaned_exports_purged"], 1)
            self.assertEqual(summary["expired_sessions_pruned"], 1)
            # Concurrent tombstone's disk files were still swept in phase 2, and doc-old-002 purged
            self.assertFalse((storage_root / "originals" / "doc-old-001.pdf").exists())
            self.assertFalse((storage_root / "originals" / "doc-old-002.pdf").exists())
            self.assertFalse(orphaned_export.exists())
            # Fresh document, active export, and in-flight (<60s) export remain intact
            self.assertTrue((storage_root / "originals" / "doc-fresh-003.pdf").is_file())
            self.assertTrue(active_export.is_file())
            self.assertTrue(inflight_export.is_file())

            with create_session_factory(engine)() as db:
                old_doc2 = db.get(DocumentORM, "doc-old-002")
                fresh_doc = db.get(DocumentORM, "doc-fresh-003")
                assert old_doc2 is not None and fresh_doc is not None
                self.assertIsNotNone(old_doc2.deleted_at)
                self.assertIsNone(fresh_doc.deleted_at)
                remaining_sessions = [s.id for s in db.execute(select(SessionORM)).scalars().all()]
                self.assertEqual(remaining_sessions, ["sess-active"])

    def test_03_be10_export_trigger_preconditions_idempotency_tenant_isolation_and_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, temp_dir = _setup_app(tmp_dir)
            _seed_locked_doc(
                engine, storage_root, temp_dir, doc_id="doc-draft-001", revision_status="DRAFT"
            )
            _seed_locked_doc(
                engine, storage_root, temp_dir, doc_id="doc-alice-lock", owner_id="u-alice-001"
            )
            _seed_locked_doc(
                engine, storage_root, temp_dir, doc_id="doc-bob-lock", owner_id="u-bob-002"
            )

            with TestClient(app) as client_alice, TestClient(app) as client_bob:
                csrf_alice = _login(client_alice, "alice", "AliceStrongPass!2026")
                csrf_bob = _login(client_bob, "bob", "BobStrongPass!2026")

                # 1. Draft revision rejected -> 422
                draft_res = client_alice.post(
                    "/api/v1/documents/doc-draft-001/exports",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"revision_no": 1},
                )
                self.assertEqual(draft_res.status_code, 422)
                self.assertEqual(draft_res.json()["error_code"], "EXPORT_PRECONDITION_FAILED")

                # 2. Stale revision number -> 409 REVISION_CONFLICT
                stale_res = client_alice.post(
                    "/api/v1/documents/doc-alice-lock/exports",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"revision_no": 99},
                )
                self.assertEqual(stale_res.status_code, 409)
                self.assertEqual(stale_res.json()["error_code"], "REVISION_CONFLICT")

                # 3. Valid export request -> 202 queued, reused=False
                exp1 = client_alice.post(
                    "/api/v1/documents/doc-alice-lock/exports",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"revision_no": 1, "idempotency_key": "shared-client-key"},
                )
                self.assertEqual(exp1.status_code, 202)
                exp1_body = exp1.json()
                self.assertEqual(exp1_body["status"], "QUEUED")
                self.assertFalse(exp1_body["reused"])

                # 4. Duplicate request with same idempotency_key reuses active job cleanly
                exp2 = client_alice.post(
                    "/api/v1/documents/doc-alice-lock/exports",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"revision_no": 1, "idempotency_key": "shared-client-key"},
                )
                self.assertEqual(exp2.status_code, 202)
                self.assertTrue(exp2.json()["reused"])
                self.assertEqual(exp2.json()["job_id"], exp1_body["job_id"])

                # 4b. Different idempotency_key while an EXPORT job is still active -> 409 conflict
                dup_diff_key = client_alice.post(
                    "/api/v1/documents/doc-alice-lock/exports",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"revision_no": 1, "idempotency_key": "another-key-while-active"},
                )
                self.assertEqual(dup_diff_key.status_code, 409)
                self.assertEqual(dup_diff_key.json()["error_code"], "EXPORT_ALREADY_IN_PROGRESS")

                # 5. Bob using the exact same caller idempotency_key on Bob's doc does NOT collide
                bob_exp = client_bob.post(
                    "/api/v1/documents/doc-bob-lock/exports",
                    headers={CSRF_HEADER_NAME: csrf_bob},
                    json={"revision_no": 1, "idempotency_key": "shared-client-key"},
                )
                self.assertEqual(bob_exp.status_code, 202)
                self.assertFalse(bob_exp.json()["reused"])
                self.assertNotEqual(bob_exp.json()["job_id"], exp1_body["job_id"])

                # 6. Mark Alice's job FAILED -> retry with same key succeeds (new job_id)
                with create_session_factory(engine)() as db:
                    job_row = db.get(JobORM, exp1_body["job_id"])
                    assert job_row is not None
                    job_row.status = "FAILED"
                    job_row.error_message = "transient timeout"
                    db.commit()

                exp_retry = client_alice.post(
                    "/api/v1/documents/doc-alice-lock/exports",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"revision_no": 1, "idempotency_key": "shared-client-key"},
                )
                self.assertEqual(exp_retry.status_code, 202)
                self.assertFalse(exp_retry.json()["reused"])
                self.assertNotEqual(exp_retry.json()["job_id"], exp1_body["job_id"])

                # 7. Jobs API enforces Owner RBAC and lists both jobs
                alice_jobs = client_alice.get("/api/v1/documents/doc-alice-lock/jobs")
                self.assertEqual(alice_jobs.status_code, 200)
                self.assertEqual(len(alice_jobs.json()["jobs"]), 2)

                single_job = client_alice.get(
                    f"/api/v1/documents/doc-alice-lock/jobs/{exp_retry.json()['job_id']}"
                )
                self.assertEqual(single_job.status_code, 200)
                self.assertEqual(single_job.json()["job_type"], "EXPORT")

                self.assertEqual(
                    client_bob.get("/api/v1/documents/doc-alice-lock/jobs").status_code, 403
                )

                # 8. Negative preconditions on request_export: active ANALYZE (409), FAILED page (422), PROPOSED region (422)
                _seed_locked_doc(engine, storage_root, temp_dir, doc_id="doc-precond-check")
                with create_session_factory(engine)() as db:
                    db.add(
                        JobORM(
                            id="job-analyze-active",
                            document_id="doc-precond-check",
                            job_type="ANALYZE",
                            status="QUEUED",
                        )
                    )
                    db.commit()
                active_analyze_res = client_alice.post(
                    "/api/v1/documents/doc-precond-check/exports",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"revision_no": 1},
                )
                self.assertEqual(active_analyze_res.status_code, 409)
                self.assertEqual(
                    active_analyze_res.json()["error_code"], "ANALYSIS_ALREADY_IN_PROGRESS"
                )

                with create_session_factory(engine)() as db:
                    aj = db.get(JobORM, "job-analyze-active")
                    pg = db.get(DocumentPageORM, "pg-doc-precond-check-1")
                    assert aj is not None and pg is not None
                    aj.status = "SUCCEEDED"
                    pg.quality = "FAILED"
                    db.commit()
                failed_pg_res = client_alice.post(
                    "/api/v1/documents/doc-precond-check/exports",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"revision_no": 1},
                )
                self.assertEqual(failed_pg_res.status_code, 422)
                self.assertEqual(failed_pg_res.json()["error_code"], "EXPORT_PRECONDITION_FAILED")

                with create_session_factory(engine)() as db:
                    pg = db.get(DocumentPageORM, "pg-doc-precond-check-1")
                    rg = db.get(ReviewRegionORM, "reg-doc-precond-check-1")
                    assert pg is not None and rg is not None
                    pg.quality = "OK"
                    rg.status = "PROPOSED"
                    db.commit()
                proposed_reg_res = client_alice.post(
                    "/api/v1/documents/doc-precond-check/exports",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={"revision_no": 1},
                )
                self.assertEqual(proposed_reg_res.status_code, 422)
                self.assertEqual(
                    proposed_reg_res.json()["error_code"], "EXPORT_PRECONDITION_FAILED"
                )

    def test_04_be10_export_download_fail_closed_gates_and_verification_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, temp_dir = _setup_app(tmp_dir)
            doc_id = "doc-exp-dl"
            rev_id, reg_id = _seed_locked_doc(engine, storage_root, temp_dir, doc_id=doc_id)

            exports_dir = storage_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)
            pdf_bytes = b"%PDF-1.4\n%redacted-clean-output\n%%EOF\n"
            artifact_path = exports_dir / "exp-001.pdf"
            artifact_path.write_bytes(pdf_bytes)
            good_sha = hashlib.sha256(pdf_bytes).hexdigest()

            with create_session_factory(engine)() as db:
                db.add(
                    ExportArtifactORM(
                        id="exp-001",
                        document_id=doc_id,
                        revision_id=rev_id,
                        storage_path=str(artifact_path),
                        sha256_checksum=good_sha,
                        file_size_bytes=len(pdf_bytes),
                    )
                )
                db.commit()

            with TestClient(app) as client_alice, TestClient(app) as client_bob:
                csrf_alice = _login(client_alice, "alice", "AliceStrongPass!2026")
                _login(client_bob, "bob", "BobStrongPass!2026")

                # 1. No verification report -> 409 VERIFICATION_NOT_PASSED
                no_rep = client_alice.get(f"/api/v1/documents/{doc_id}/exports/exp-001/download")
                self.assertEqual(no_rep.status_code, 409)
                self.assertEqual(no_rep.json()["error_code"], "VERIFICATION_NOT_PASSED")

                # 2. FAIL report -> 409 VERIFICATION_NOT_PASSED
                with create_session_factory(engine)() as db:
                    db.add(
                        VerificationReportORM(
                            id="ver-fail",
                            export_id="exp-001",
                            overall_status="FAIL",
                            details={"ver_01": "FAIL", "leak_count": 1},
                            created_at=datetime.datetime.now(datetime.timezone.utc)
                            - datetime.timedelta(minutes=1),
                        )
                    )
                    db.commit()
                fail_rep = client_alice.get(f"/api/v1/documents/{doc_id}/exports/exp-001/download")
                self.assertEqual(fail_rep.status_code, 409)

                # 3. PASS report -> download succeeds with security headers, Bob still blocked (403)
                with create_session_factory(engine)() as db:
                    db.add(
                        VerificationReportORM(
                            id="ver-pass",
                            export_id="exp-001",
                            overall_status="PASS",
                            details={"ver_01": "PASS", "ver_03": "PASS"},
                            created_at=datetime.datetime.now(datetime.timezone.utc),
                        )
                    )
                    db.commit()

                self.assertEqual(
                    client_bob.get(f"/api/v1/documents/{doc_id}/exports/exp-001/download").status_code,
                    403,
                )

                # Tampered file on disk fails closed with 500 ARTIFACT_INTEGRITY_ERROR
                artifact_path.write_bytes(b"%PDF-1.4\n%tampered\n%%EOF\n")
                tampered = client_alice.get(f"/api/v1/documents/{doc_id}/exports/exp-001/download")
                self.assertEqual(tampered.status_code, 500)
                self.assertEqual(tampered.json()["error_code"], "ARTIFACT_INTEGRITY_ERROR")

                # Non-PDF magic bytes fails closed with 500 CORRUPT_EXPORT_ARTIFACT
                artifact_path.write_bytes(b"NOT_A_PDF_AT_ALL")
                corrupt = client_alice.get(f"/api/v1/documents/{doc_id}/exports/exp-001/download")
                self.assertEqual(corrupt.status_code, 500)
                self.assertEqual(corrupt.json()["error_code"], "CORRUPT_EXPORT_ARTIFACT")

                # Symlink and path-traversal export paths rejected with 404 EXPORT_ARTIFACT_MISSING
                outside_pdf = Path(tmp_dir) / "outside_secret.pdf"
                outside_pdf.write_bytes(pdf_bytes)
                sym_export = exports_dir / "exp-sym.pdf"
                sym_export.symlink_to(outside_pdf)
                with create_session_factory(engine)() as db:
                    art_row = db.get(ExportArtifactORM, "exp-001")
                    assert art_row is not None
                    art_row.storage_path = str(sym_export)
                    db.commit()
                sym_res = client_alice.get(f"/api/v1/documents/{doc_id}/exports/exp-001/download")
                self.assertEqual(sym_res.status_code, 404)
                self.assertEqual(sym_res.json()["error_code"], "EXPORT_ARTIFACT_MISSING")

                with create_session_factory(engine)() as db:
                    art_row = db.get(ExportArtifactORM, "exp-001")
                    assert art_row is not None
                    art_row.storage_path = str(outside_pdf)
                    db.commit()
                trav_res = client_alice.get(f"/api/v1/documents/{doc_id}/exports/exp-001/download")
                self.assertEqual(trav_res.status_code, 404)
                self.assertEqual(trav_res.json()["error_code"], "EXPORT_ARTIFACT_MISSING")

                # Restore authentic path + bytes -> 200 PDF download
                with create_session_factory(engine)() as db:
                    art_row = db.get(ExportArtifactORM, "exp-001")
                    assert art_row is not None
                    art_row.storage_path = str(artifact_path)
                    db.commit()
                artifact_path.write_bytes(pdf_bytes)
                ok_dl = client_alice.get(f"/api/v1/documents/{doc_id}/exports/exp-001/download")
                self.assertEqual(ok_dl.status_code, 200)
                self.assertEqual(ok_dl.content, pdf_bytes)
                self.assertEqual(ok_dl.headers.get("content-type"), "application/pdf")
                self.assertEqual(ok_dl.headers.get("x-content-type-options"), "nosniff")
                self.assertEqual(ok_dl.headers.get("cache-control"), "no-store")
                self.assertEqual(ok_dl.headers.get("content-security-policy"), "default-src 'none'")
                self.assertIn("attachment; filename=", ok_dl.headers.get("content-disposition", ""))

                # Verification report & export metadata endpoints
                ver_res = client_alice.get(f"/api/v1/documents/{doc_id}/verification")
                self.assertEqual(ver_res.status_code, 200)
                self.assertEqual(ver_res.json()["overall_status"], "PASS")
                self.assertEqual(ver_res.json()["export_id"], "exp-001")

                list_exp = client_alice.get(f"/api/v1/documents/{doc_id}/exports")
                self.assertEqual(list_exp.status_code, 200)
                self.assertEqual(len(list_exp.json()["exports"]), 1)

                meta_exp = client_alice.get(f"/api/v1/documents/{doc_id}/exports/exp-001")
                self.assertEqual(meta_exp.status_code, 200)
                self.assertEqual(meta_exp.json()["sha256_checksum"], good_sha)

                # 4. Subsequent review edit supersedes LOCKED revision -> old export blocked (409)
                edit_res = client_alice.patch(
                    f"/api/v1/documents/{doc_id}/review",
                    headers={CSRF_HEADER_NAME: csrf_alice},
                    json={
                        "expected_revision_no": 1,
                        "reviewed_pages": {"1": True},
                        "regions": [
                            {
                                "region_id": reg_id,
                                "page_number": 1,
                                "status": "REJECTED",
                                "canonical_group": "ID_NUMBER",
                                "visual_rects": [[50.0, 100.0, 200.0, 120.0]],
                            }
                        ],
                    },
                )
                self.assertEqual(edit_res.status_code, 200)

                superseded_dl = client_alice.get(
                    f"/api/v1/documents/{doc_id}/exports/exp-001/download"
                )
                self.assertEqual(superseded_dl.status_code, 409)
                self.assertEqual(superseded_dl.json()["error_code"], "EXPORT_SUPERSEDED")

    def test_05_ops04_metrics_and_ops02_ops05_artifacts_and_zero_pymupdf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, engine, storage_root, temp_dir = _setup_app(tmp_dir)
            _seed_locked_doc(
                engine, storage_root, temp_dir, doc_id="doc-met-001", filename="secret_hr_pii.pdf"
            )
            with create_session_factory(engine)() as db:
                db.add(
                    JobORM(
                        id="job-met-fail",
                        document_id="doc-met-001",
                        job_type="ANALYZE",
                        status="FAILED",
                        error_message="ocr timeout",
                    )
                )
                db.commit()

            with TestClient(app) as anon, TestClient(app) as reviewer_client, TestClient(app) as admin_client:
                # Unauthenticated /metrics rejected -> 401
                self.assertEqual(anon.get("/metrics").status_code, 401)

                # Non-admin reviewer rejected -> 403 FORBIDDEN
                _login(reviewer_client, "alice", "AliceStrongPass!2026")
                rev_met = reviewer_client.get("/metrics")
                self.assertEqual(rev_met.status_code, 403)
                self.assertEqual(rev_met.json()["error_code"], "FORBIDDEN")

                # Admin receives PII-free operational metrics -> 200 (degraded due to active failed job)
                _login(admin_client, "admin", "AdminStrongPass!2026")
                met = admin_client.get("/metrics")
                self.assertEqual(met.status_code, 200)
                self.assertEqual(met.headers.get("cache-control"), "no-store")
                data = met.json()
                self.assertEqual(data["status"], "degraded")
                self.assertEqual(data["jobs"]["FAILED"], 1)
                self.assertEqual(data["jobs"]["active_failed"], 1)
                self.assertEqual(data["documents"]["active"], 1)
                self.assertIn("FAILED_JOBS_PRESENT", data["alerts"])
                self.assertGreater(data["storage"]["total_bytes"], 0)
                # Strictly PII-free: no filenames or user emails
                self.assertNotIn("secret_hr_pii.pdf", met.text)

                # Once a newer retry SUCCEEDS for that (doc, job_type), alert clears automatically
                with create_session_factory(engine)() as db:
                    db.add(
                        JobORM(
                            id="job-met-retry-ok",
                            document_id="doc-met-001",
                            job_type="ANALYZE",
                            status="SUCCEEDED",
                            created_at=datetime.datetime.now(datetime.timezone.utc)
                            + datetime.timedelta(seconds=5),
                        )
                    )
                    db.commit()
                met_recovered = admin_client.get("/metrics")
                self.assertEqual(met_recovered.status_code, 200)
                rec_data = met_recovered.json()
                self.assertEqual(rec_data["status"], "ok")
                self.assertEqual(rec_data["jobs"]["active_failed"], 0)
                self.assertNotIn("FAILED_JOBS_PRESENT", rec_data["alerts"])

        repo_root = Path(__file__).resolve().parent.parent
        caddyfile = (repo_root / "docker" / "Caddyfile").read_text(encoding="utf-8")
        self.assertIn("X-Forwarded-Proto", caddyfile)
        self.assertIn("X-Forwarded-For", caddyfile)
        self.assertIn("Strict-Transport-Security", caddyfile)
        self.assertIn("respond @metrics 403", caddyfile)

        compose = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("pii_storage:", compose)
        self.assertIn("caddy_data:", compose)
        self.assertIn("read_only: true", compose)

        opf_compose = (repo_root / "docker-compose.opf.yml").read_text(encoding="utf-8")
        self.assertIn("ML_MODEL_PROFILE=opf_high_ram", opf_compose)

        runbook = repo_root / "docs" / "ops" / "OPS-05-runbook-rollback-retention.md"
        self.assertTrue(runbook.is_file())

        # AST guard: zero PyMuPDF/fitz imports in API, services, or storage
        for py_file in (
            repo_root / "app" / "services" / "common.py",
            repo_root / "app" / "services" / "retention_service.py",
            repo_root / "app" / "services" / "export_service.py",
            repo_root / "app" / "api" / "routes" / "exports.py",
            repo_root / "app" / "api" / "routes" / "health.py",
            repo_root / "app" / "storage" / "local_store.py",
        ):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], ("fitz", "pymupdf"))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".")[0], ("fitz", "pymupdf"))


if __name__ == "__main__":
    unittest.main()
