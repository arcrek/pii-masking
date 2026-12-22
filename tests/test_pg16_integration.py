"""Live PostgreSQL 16 integration tests for Alembic migrations, /ready, and DbLoginRateLimiter.

When REQUIRE_PG16_TESTS=1 (mandatory on CI), missing TEST_DATABASE_URL fails hard
rather than silently skipping.
"""

from __future__ import annotations

import datetime
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.db.models import (
    DocumentORM,
    DocumentPageORM,
    LoginRateLimitORM,
    ReviewRevisionORM,
    UserORM,
    VerificationReportORM,
)
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.security.auth import hash_password
from app.security.auth_db import DbLoginRateLimiter
from app.services.retention_service import delete_document_tombstone
from app.storage.local_store import LocalDocumentStore
from config.system_config import SystemConfig

TEST_JWT_SECRET = "pg16-test-strong-jwt-secret-key-at-least-32-chars-0123456789"


def _resolve_pg16_url() -> str:
    require = (os.environ.get("REQUIRE_PG16_TESTS") or "").strip() == "1"
    url = (os.environ.get("TEST_DATABASE_URL") or "").strip()
    if not url:
        if require:
            raise AssertionError(
                "REQUIRE_PG16_TESTS=1 is set, but TEST_DATABASE_URL is empty. "
                "Refusing to silently skip PostgreSQL 16 integration tests."
            )
        raise unittest.SkipTest("TEST_DATABASE_URL not set; skipping live PostgreSQL 16 tests.")
    if not (url.startswith("postgresql://") or url.startswith("postgresql+psycopg://") or url.startswith("postgres://")):
        raise AssertionError(f"TEST_DATABASE_URL must be a PostgreSQL URL, got scheme: {url.split(':', 1)[0]}")
    return url


def _make_alembic_config(db_url: str) -> AlembicConfig:
    repo_root = Path(__file__).resolve().parent.parent
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def _reset_public_schema(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))


class TestPostgres16Integration(unittest.TestCase):
    """Runtime verification against a live PostgreSQL 16 server."""

    db_url: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.db_url = _resolve_pg16_url()

    def setUp(self) -> None:
        self.engine = create_db_engine(self.db_url)
        _reset_public_schema(self.engine)
        self._prev_db_url = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = self.db_url

    def tearDown(self) -> None:
        if self._prev_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = self._prev_db_url
        self.engine.dispose()

    def _upgrade_head(self) -> AlembicConfig:
        alembic_cfg = _make_alembic_config(self.db_url)
        alembic_command.upgrade(alembic_cfg, "head")
        return alembic_cfg

    def test_01_alembic_migrations_and_ready_probe_fail_closed_before_head(self) -> None:
        cfg = SystemConfig(
            app_env="test",
            jwt_secret_key=TEST_JWT_SECRET,
            cookie_secure=False,
            database_url=self.db_url,
        )
        app = create_app(config=cfg, engine=self.engine)

        with TestClient(app) as client:
            # 1. Empty fresh PostgreSQL DB -> /ready MUST return 503 schema_not_ready
            before = client.get("/ready")
            self.assertEqual(before.status_code, 503)
            self.assertEqual(before.json(), {"status": "not_ready", "database": "schema_not_ready"})

            # 2. Apply migrations up to 0002 only -> /ready still 503 (not at head)
            alembic_cfg = _make_alembic_config(self.db_url)
            alembic_command.upgrade(alembic_cfg, "0002_reviewed_pages_fk_idx")
            at_0002 = client.get("/ready")
            self.assertEqual(at_0002.status_code, 503)
            self.assertEqual(at_0002.json()["status"], "not_ready")

            # 3. Apply full upgrade head (0003) -> /ready returns 200 with exact contract payload
            alembic_command.upgrade(alembic_cfg, "head")
            at_head = client.get("/ready")
            self.assertEqual(at_head.status_code, 200)
            self.assertEqual(at_head.json(), {"status": "ready", "database": "ok"})

            # 4. Downgrade 0003 -> 0002 and re-upgrade head succeeds cleanly
            alembic_command.downgrade(alembic_cfg, "0002_reviewed_pages_fk_idx")
            alembic_command.upgrade(alembic_cfg, "head")
            after_roundtrip = client.get("/ready")
            self.assertEqual(after_roundtrip.status_code, 200)
            self.assertEqual(after_roundtrip.json(), {"status": "ready", "database": "ok"})

    def test_02_pg16_rate_limiter_on_conflict_edge_cases_concurrency_per_ip_and_pruning(self) -> None:
        self._upgrade_head()
        SessionLocal = create_session_factory(self.engine)

        # 1. max_attempts=1 edge case: first attempt locks immediately, second blocks,
        #    and after lockout expiry reset STILL locks immediately (no None locked_until bug)
        limiter_one = DbLoginRateLimiter(
            max_attempts=1,
            window_seconds=300,
            lockout_seconds=900,
            ip_max_attempts=50,
            prune_interval_seconds=3600,
        )
        with SessionLocal() as db:
            res1 = limiter_one.reserve_attempt(db, "edge_user", "10.1.1.1")
            self.assertFalse(res1.blocked)
            self.assertEqual(res1.attempts, 1)
            self.assertTrue(res1.triggered_lockout)

            res2 = limiter_one.reserve_attempt(db, "edge_user", "10.1.1.1")
            self.assertTrue(res2.blocked)
            self.assertEqual(res2.attempts, 1)
            self.assertIsNotNone(res2.retry_after)

            # Force lockout expiration in DB and verify should_reset preserves locked_until for max_attempts=1
            user_key = limiter_one._make_key("edge_user", "10.1.1.1")
            row = db.get(LoginRateLimitORM, user_key)
            assert row is not None
            row.locked_until = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=5)
            db.commit()

            res3 = limiter_one.reserve_attempt(db, "edge_user", "10.1.1.1")
            self.assertFalse(res3.blocked)
            self.assertEqual(res3.attempts, 1)

            res4 = limiter_one.reserve_attempt(db, "edge_user", "10.1.1.1")
            self.assertTrue(res4.blocked)
            self.assertEqual(res4.attempts, 1)

        # 2. Concurrent burst on PostgreSQL 16 (12 threads, max_attempts=5): exact 5 allowed, 7 blocked
        limiter_burst = DbLoginRateLimiter(
            max_attempts=5,
            window_seconds=300,
            lockout_seconds=900,
            ip_max_attempts=50,
            prune_interval_seconds=3600,
        )

        def _worker(_: int) -> bool:
            with SessionLocal() as thread_db:
                return limiter_burst.reserve_attempt(thread_db, "burst_user", "10.2.2.2").blocked

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(_worker, range(12)))
        self.assertEqual(results.count(False), 5)
        self.assertEqual(results.count(True), 7)

        # 3. Per-IP budget caps rotating random usernames from one IP and stops creating rows
        limiter_ip = DbLoginRateLimiter(
            max_attempts=5,
            window_seconds=300,
            lockout_seconds=900,
            ip_max_attempts=4,
            prune_interval_seconds=3600,
        )
        with SessionLocal() as db:
            for idx in range(4):
                res_i = limiter_ip.reserve_attempt(db, f"spray_{idx}", "10.3.3.3")
                self.assertFalse(res_i.blocked)
                self.assertEqual(res_i.triggered_lockout, idx == 3)
            res_5 = limiter_ip.reserve_attempt(db, "spray_blocked", "10.3.3.3")
            self.assertTrue(res_5.blocked)
            self.assertIsNotNone(res_5.retry_after)
            blocked_user_row = db.get(
                LoginRateLimitORM, limiter_ip._make_key("spray_blocked", "10.3.3.3")
            )
            self.assertIsNone(blocked_user_row)

            # 4. Boundary valid login at ip_max_attempts (including ip_max_attempts=1) refunds cleanly without locking IP
            for idx in range(3):
                r_fail = limiter_ip.reserve_attempt(db, f"nat_fail_{idx}", "10.4.4.4")
                self.assertFalse(r_fail.blocked)
            # 4th attempt hits ip_max_attempts boundary, then succeeds -> refunds to 3 and clears locked_until
            r_boundary = limiter_ip.reserve_attempt(db, "nat_valid_user", "10.4.4.4")
            self.assertFalse(r_boundary.blocked)
            self.assertTrue(r_boundary.triggered_lockout)
            limiter_ip.record_success(db, "nat_valid_user", "10.4.4.4")

            ip_row_after = db.get(LoginRateLimitORM, limiter_ip._make_ip_key("10.4.4.4"))
            assert ip_row_after is not None
            self.assertEqual(ip_row_after.attempts, 3)
            self.assertIsNone(ip_row_after.locked_until)

            # Next valid login from same shared-NAT IP is still allowed and refunds back to 3
            r_next = limiter_ip.reserve_attempt(db, "nat_other_valid", "10.4.4.4")
            self.assertFalse(r_next.blocked)
            limiter_ip.record_success(db, "nat_other_valid", "10.4.4.4")

            # ip_max_attempts=1 valid login immediately deletes IP row without self-lockout
            limiter_ip_one = DbLoginRateLimiter(
                max_attempts=5,
                ip_max_attempts=1,
                prune_interval_seconds=3600,
            )
            r_ip1 = limiter_ip_one.reserve_attempt(db, "solo_valid", "10.5.5.5")
            self.assertFalse(r_ip1.blocked)
            limiter_ip_one.record_success(db, "solo_valid", "10.5.5.5")
            self.assertIsNone(db.get(LoginRateLimitORM, limiter_ip_one._make_ip_key("10.5.5.5")))

        # 5. Concurrent PostgreSQL READ COMMITTED refunds on shared-NAT IP leak zero attempts
        limiter_nat = DbLoginRateLimiter(
            max_attempts=5,
            ip_max_attempts=20,
            prune_interval_seconds=3600,
        )

        def _concurrent_valid_login(idx: int) -> None:
            with SessionLocal() as thread_db:
                r = limiter_nat.reserve_attempt(thread_db, f"nat_user_{idx}", "10.6.6.6")
                self.assertFalse(r.blocked)
                limiter_nat.record_success(thread_db, f"nat_user_{idx}", "10.6.6.6")

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(_concurrent_valid_login, range(8)))

        with SessionLocal() as db:
            self.assertIsNone(db.get(LoginRateLimitORM, limiter_nat._make_ip_key("10.6.6.6")))

            # 6. Bounded TTL pruning removes expired rows while keeping active locked rows
            stale_ts = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)
            db.add(
                LoginRateLimitORM(
                    key="u:expired-row-test",
                    attempts=2,
                    locked_until=None,
                    last_attempt_at=stale_ts,
                )
            )
            db.commit()
            pruned = limiter_ip.prune_expired(db)
            self.assertGreaterEqual(pruned, 1)
            self.assertIsNone(db.get(LoginRateLimitORM, "u:expired-row-test"))
            self.assertIsNotNone(db.get(LoginRateLimitORM, limiter_ip._make_ip_key("10.3.3.3")))

    def test_03_migration_0003_warnings_nullable_export_report_and_tombstone_purge(self) -> None:
        self._upgrade_head()
        SessionLocal = create_session_factory(self.engine)

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            store = LocalDocumentStore(
                storage_root=root / "private",
                temp_storage_dir=root / "temp",
            )
            cfg = SystemConfig(
                app_env="test",
                jwt_secret_key=TEST_JWT_SECRET,
                cookie_secure=False,
                database_url=self.db_url,
                storage_root=root / "private",
                temp_storage_dir=root / "temp",
            )

            with SessionLocal() as db:
                user = UserORM(
                    id="u-pg16-1",
                    username="pg16_alice",
                    password_hash=hash_password("Pg16StrongPass!2026"),
                    role="reviewer",
                    is_active=True,
                )
                doc = DocumentORM(
                    id="doc-pg16-1",
                    owner_id=user.id,
                    original_filename="pg16_scan.pdf",
                    file_size_bytes=2048,
                    sha256_checksum="a" * 64,
                    status="ANALYZED",
                    page_count=1,
                    storage_path=str(root / "private" / "originals" / "doc-pg16-1.pdf"),
                )
                page = DocumentPageORM(
                    id="pg-pg16-1",
                    document_id=doc.id,
                    page_number=1,
                    classification="SCANNED_FLATTENED",
                    quality="NEEDS_ATTENTION",
                    unrot_width=595.0,
                    unrot_height=842.0,
                    visual_width=595.0,
                    visual_height=842.0,
                    rotation_deg=0,
                    has_untrusted_ocr_layer=True,
                    warnings=["UNTRUSTED_INVISIBLE_OCR_LAYER", "LOW_DPI_SCAN"],
                )
                rev = ReviewRevisionORM(
                    id="rev-pg16-1",
                    document_id=doc.id,
                    revision_no=1,
                    status="LOCKED",
                    reviewed_pages={"1": True},
                    locked_by_user_id=user.id,
                    locked_at=datetime.datetime.now(datetime.timezone.utc),
                )
                # Migration 0003: FAIL report persisted with export_id=None (0 ExportArtifactORM rows)
                verif = VerificationReportORM(
                    id="ver-pg16-fail",
                    export_id=None,
                    document_id=doc.id,
                    revision_id=rev.id,
                    overall_status="FAIL",
                    details={"ver_01": "FAIL", "finding_count": 1},
                    created_at=datetime.datetime.now(datetime.timezone.utc),
                )
                db.add(user)
                db.flush()
                db.add(doc)
                db.flush()
                db.add_all([page, rev])
                db.flush()
                db.add(verif)
                db.commit()

            app = create_app(config=cfg, engine=self.engine)
            with TestClient(app) as client:
                login_res = client.post(
                    "/api/v1/auth/login",
                    json={"username": "pg16_alice", "password": "Pg16StrongPass!2026"},
                )
                self.assertEqual(login_res.status_code, 200)

                # GET /documents reports SCANNED for SCANNED_FLATTENED
                docs_res = client.get("/api/v1/documents")
                self.assertEqual(docs_res.status_code, 200)
                self.assertEqual(docs_res.json()["documents"][0]["page_type"], "SCANNED")

                # GET /review exposes warnings JSONB and FAIL verification_status from export_id=None report
                rev_res = client.get("/api/v1/documents/doc-pg16-1/review")
                self.assertEqual(rev_res.status_code, 200)
                rev_body = rev_res.json()
                self.assertEqual(
                    rev_body["pages"][0]["warnings"],
                    ["UNTRUSTED_INVISIBLE_OCR_LAYER", "LOW_DPI_SCAN"],
                )
                self.assertEqual(rev_body["locked_revision"]["verification_status"], "FAIL")

                # GET /verification returns the export_id=None FAIL report
                ver_res = client.get("/api/v1/documents/doc-pg16-1/verification")
                self.assertEqual(ver_res.status_code, 200)
                self.assertIsNone(ver_res.json()["export_id"])
                self.assertEqual(ver_res.json()["overall_status"], "FAIL")

            # Tombstone delete purges export_id=None VerificationReportORM without FK errors
            with SessionLocal() as db:
                doc_row = db.get(DocumentORM, "doc-pg16-1")
                assert doc_row is not None
                delete_document_tombstone(
                    db,
                    doc=doc_row,
                    store=store,
                    actor_user_id="u-pg16-1",
                )
                remaining_reports = db.execute(select(VerificationReportORM)).scalars().all()
                self.assertEqual(remaining_reports, [])


if __name__ == "__main__":
    unittest.main()
