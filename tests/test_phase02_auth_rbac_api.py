"""Integration tests for app/main.py, DB auth/sessions, CSRF, Owner RBAC (BE-01..03), and SPA serving."""

from __future__ import annotations

import ast
import datetime
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AuditLogORM, Base, DocumentORM, LoginRateLimitORM, SessionORM, UserORM
from app.db.session import create_db_engine, create_session_factory, get_db, normalize_database_url
from app.main import create_app
from app.security.auth import hash_password
from app.security.auth_db import extract_client_ip
from app.security.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME, verify_csrf
from app.security.rbac import AuthenticatedContext, get_current_user, require_document_owner
from config.system_config import SystemConfig
from scripts.seed_demo_users import generate_seed_data, seed_users_to_db

TEST_JWT_SECRET = "test-strong-jwt-secret-key-at-least-32-chars-0123456789"


def _build_test_config(**overrides) -> SystemConfig:
    params = {
        "app_env": "test",
        "jwt_secret_key": TEST_JWT_SECRET,
        "allow_insecure_dev_jwt": False,
        "cookie_secure": False,
        "safe_logging": True,
    }
    params.update(overrides)
    return SystemConfig(**params)


def _create_test_engine():
    engine = create_db_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine


def _seed_two_users_and_docs(engine) -> None:
    session_factory = create_session_factory(engine)
    with session_factory() as db:
        alice = UserORM(
            id="u-alice-001",
            username="alice",
            password_hash=hash_password("AliceStrongPass!2026"),
            role="reviewer",
            is_active=True,
        )
        bob = UserORM(
            id="u-bob-002",
            username="bob",
            password_hash=hash_password("BobStrongPass!2026"),
            role="reviewer",
            is_active=True,
        )
        inactive = UserORM(
            id="u-disabled-003",
            username="disabled_user",
            password_hash=hash_password("DisabledPass!2026"),
            role="viewer",
            is_active=False,
        )
        db.add_all([alice, bob, inactive])
        db.flush()

        doc_alice = DocumentORM(
            id="doc-alice-001",
            owner_id=alice.id,
            original_filename="alice_salary_secret.pdf",
            file_size_bytes=1024,
            sha256_checksum="a" * 64,
            status="ANALYZED",
            page_count=2,
            storage_path="/app/storage/private/originals/doc-alice-001.pdf",
        )
        doc_bob = DocumentORM(
            id="doc-bob-002",
            owner_id=bob.id,
            original_filename="bob_medical_secret.pdf",
            file_size_bytes=2048,
            sha256_checksum="b" * 64,
            status="ANALYZED",
            page_count=1,
            storage_path="/app/storage/private/originals/doc-bob-002.pdf",
        )
        doc_deleted = DocumentORM(
            id="doc-deleted-003",
            owner_id=alice.id,
            original_filename="deleted.pdf",
            file_size_bytes=512,
            sha256_checksum="c" * 64,
            status="ANALYZED",
            page_count=1,
            storage_path="/app/storage/private/originals/doc-deleted-003.pdf",
            deleted_at=datetime.datetime.now(datetime.timezone.utc),
        )
        db.add_all([doc_alice, doc_bob, doc_deleted])
        db.commit()


class TestPhase02AuthRbacAndApi(unittest.TestCase):
    """End-to-end tests for FastAPI app, DB auth/sessions, CSRF, Owner RBAC, and SPA mount."""

    def test_01_startup_security_fail_closed_and_url_normalization(self) -> None:
        self.assertEqual(
            normalize_database_url("postgresql://u:p@db:5432/app"),
            "postgresql+psycopg://u:p@db:5432/app",
        )
        self.assertEqual(
            normalize_database_url("postgresql+psycopg://u:p@db:5432/app"),
            "postgresql+psycopg://u:p@db:5432/app",
        )

        # Missing DATABASE_URL fails closed when no test engine is injected
        no_db_cfg = _build_test_config(database_url="")
        app_no_db = create_app(config=no_db_cfg)
        with self.assertRaises(RuntimeError) as ctx_db:
            with TestClient(app_no_db):
                pass
        self.assertIn("DATABASE_URL", str(ctx_db.exception))

        # Production rejects COOKIE_SECURE=false even with strong JWT and DB URL
        prod_insecure_cookie = SystemConfig(
            app_env="production",
            jwt_secret_key=TEST_JWT_SECRET,
            database_url="postgresql+psycopg://pii:strong_prod_pw_999@postgres:5432/pii",
            cookie_secure=False,
        )
        app_prod_bad = create_app(config=prod_insecure_cookie, engine=_create_test_engine())
        with self.assertRaises(RuntimeError) as ctx_cookie:
            with TestClient(app_prod_bad):
                pass
        self.assertIn("COOKIE_SECURE", str(ctx_cookie.exception))

        # from_env defaults COOKIE_SECURE=true and allowed_origins=[] in production
        prod_from_env = SystemConfig.from_env({"APP_ENV": "production"})
        dev_from_env = SystemConfig.from_env({"APP_ENV": "development"})
        self.assertTrue(prod_from_env.cookie_secure)
        self.assertEqual(prod_from_env.allowed_origins, [])
        self.assertFalse(dev_from_env.cookie_secure)
        self.assertIn("http://localhost:5173", dev_from_env.allowed_origins)

    def test_02_health_and_readiness_probes(self) -> None:
        engine = _create_test_engine()
        app = create_app(config=_build_test_config(), engine=engine)
        with TestClient(app) as client:
            health_res = client.get("/health")
            self.assertEqual(health_res.status_code, 200)
            self.assertEqual(health_res.json()["status"], "ok")
            self.assertEqual(health_res.json()["version"], "0.1.0")

            ready_res = client.get("/ready")
            self.assertEqual(ready_res.status_code, 200)
            self.assertEqual(ready_res.json(), {"status": "ready", "database": "ok"})

            # Simulate broken engine -> 503
            app.state.engine = None
            unready_res = client.get("/ready")
            self.assertEqual(unready_res.status_code, 503)
            self.assertEqual(unready_res.json()["status"], "not_ready")

    def test_03_login_me_logout_revocation_and_cookie_flags(self) -> None:
        engine = _create_test_engine()
        _seed_two_users_and_docs(engine)
        app = create_app(config=_build_test_config(), engine=engine)

        with TestClient(app) as client:
            # Unauthenticated /me returns 401 ApiErrorResponse
            unauth = client.get("/api/v1/auth/me")
            self.assertEqual(unauth.status_code, 401)
            self.assertIn("error_code", unauth.json())
            self.assertIn("message", unauth.json())

            # Inactive account rejected with 401
            disabled_res = client.post(
                "/api/v1/auth/login",
                json={"username": "disabled_user", "password": "DisabledPass!2026"},
            )
            self.assertEqual(disabled_res.status_code, 401)

            # Valid login sets HttpOnly access_token + readable csrf_token
            login_res = client.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(login_res.status_code, 200)
            body = login_res.json()
            self.assertEqual(body["user"]["username"], "alice")
            self.assertEqual(body["user"]["role"], "reviewer")
            csrf_token = body["csrf_token"]
            self.assertTrue(len(csrf_token) >= 32)

            set_cookies = login_res.headers.get_list("set-cookie")
            access_hdr = next(h for h in set_cookies if h.startswith(f"{SESSION_COOKIE_NAME}="))
            csrf_hdr = next(h for h in set_cookies if h.startswith(f"{CSRF_COOKIE_NAME}="))
            self.assertIn("HttpOnly", access_hdr)
            self.assertIn("SameSite=lax", access_hdr)
            self.assertNotIn("HttpOnly", csrf_hdr)

            saved_access_cookie = client.cookies.get(SESSION_COOKIE_NAME)
            self.assertIsNotNone(saved_access_cookie)

            # /me succeeds with active cookie and carries no-store cache headers
            self.assertEqual(login_res.headers.get("cache-control"), "no-store")
            self.assertEqual(login_res.headers.get("pragma"), "no-cache")
            me_res = client.get("/api/v1/auth/me")
            self.assertEqual(me_res.status_code, 200)
            self.assertEqual(me_res.headers.get("cache-control"), "no-store")
            self.assertEqual(me_res.headers.get("pragma"), "no-cache")
            self.assertEqual(me_res.json()["user_id"], "u-alice-001")

            # Logout without CSRF header rejected with 403
            logout_no_csrf = client.post("/api/v1/auth/logout")
            self.assertEqual(logout_no_csrf.status_code, 403)
            self.assertEqual(logout_no_csrf.json()["error_code"], "CSRF_VALIDATION_FAILED")

            # Logout with mismatched CSRF header rejected with 403
            logout_bad_csrf = client.post(
                "/api/v1/auth/logout",
                headers={CSRF_HEADER_NAME: "wrong-csrf-token"},
            )
            self.assertEqual(logout_bad_csrf.status_code, 403)

            # Logout with valid CSRF revokes session server-side
            logout_ok = client.post(
                "/api/v1/auth/logout",
                headers={CSRF_HEADER_NAME: csrf_token},
            )
            self.assertEqual(logout_ok.status_code, 204)

            # Replaying old session cookie must immediately fail with 401 (server-side revocation)
            client.cookies.set(SESSION_COOKIE_NAME, saved_access_cookie or "")
            replay_res = client.get("/api/v1/auth/me")
            self.assertEqual(replay_res.status_code, 401)
            self.assertEqual(replay_res.json()["error_code"], "SESSION_REVOKED")

            # Verify SessionORM row is marked is_revoked=True in DB
            with create_session_factory(engine)() as db:
                rows = db.execute(select(SessionORM)).scalars().all()
                self.assertEqual(len(rows), 1)
                self.assertTrue(rows[0].is_revoked)

    def test_04_db_rate_limiter_lockout_persistence_and_xff_anti_spoofing(self) -> None:
        engine = _create_test_engine()
        _seed_two_users_and_docs(engine)

        # Untrusted peer: X-Forwarded-For spoofing MUST NOT bypass rate limit
        app1 = create_app(config=_build_test_config(trusted_proxy_cidrs=[]), engine=engine)
        with TestClient(app1) as client:
            for attempt in range(5):
                res = client.post(
                    "/api/v1/auth/login",
                    headers={"X-Forwarded-For": f"203.0.113.{attempt + 10}"},
                    json={"username": "alice", "password": "wrong-password"},
                )
                self.assertEqual(res.status_code, 401)

            # 6th attempt even with different spoofed XFF and correct password must return 429
            locked_res = client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "198.51.100.99"},
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(locked_res.status_code, 429)
            self.assertEqual(locked_res.json()["error_code"], "TOO_MANY_ATTEMPTS")
            self.assertIn("Retry-After", locked_res.headers)

        # Lockout persists across a brand new app instance sharing the same DB
        app2 = create_app(config=_build_test_config(trusted_proxy_cidrs=[]), engine=engine)
        with TestClient(app2) as client2:
            still_locked = client2.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(still_locked.status_code, 429)

        # Verify DB rows exist in login_rate_limits (per-user+IP locked at 5 + per-IP bucket)
        with create_session_factory(engine)() as db:
            rl_rows = db.execute(select(LoginRateLimitORM)).scalars().all()
            user_rows = [r for r in rl_rows if r.key.startswith("u:")]
            ip_rows = [r for r in rl_rows if r.key.startswith("ip:")]
            self.assertEqual(len(user_rows), 1)
            self.assertEqual(user_rows[0].attempts, 5)
            self.assertIsNotNone(user_rows[0].locked_until)
            self.assertEqual(len(ip_rows), 1)
            self.assertGreaterEqual(ip_rows[0].attempts, 5)

    def test_05_csrf_origin_and_sec_fetch_site_blocking(self) -> None:
        engine = _create_test_engine()
        _seed_two_users_and_docs(engine)
        app = create_app(config=_build_test_config(), engine=engine)

        with TestClient(app) as client:
            # Cross-origin login rejected
            evil_login = client.post(
                "/api/v1/auth/login",
                headers={"Origin": "https://evil.example"},
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(evil_login.status_code, 403)
            self.assertEqual(evil_login.json()["error_code"], "CSRF_ORIGIN_REJECTED")

            # Cross-site and same-site Sec-Fetch-Site rejected (strict same-origin only)
            for bad_site in ("cross-site", "same-site"):
                cross_site = client.post(
                    "/api/v1/auth/login",
                    headers={"Sec-Fetch-Site": bad_site},
                    json={"username": "alice", "password": "AliceStrongPass!2026"},
                )
                self.assertEqual(cross_site.status_code, 403)

            # Allowed origin succeeds
            ok_login = client.post(
                "/api/v1/auth/login",
                headers={"Origin": "http://localhost:5173"},
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(ok_login.status_code, 200)

    def test_12_csrf_proxy_x_forwarded_proto_default_ports_and_schema_index_parity(self) -> None:
        from app.db.models import SQL_SCHEMA_DDL
        from app.security.csrf import verify_request_origin
        from app.security.errors import ApiException

        # 1. Behind a trusted HTTPS-terminating proxy forwarding plain HTTP to api:8000
        trusted_cfg = _build_test_config(
            app_env="production",
            cookie_secure=True,
            allowed_origins=[],
            trusted_proxy_cidrs=["10.0.0.0/8"],
        )
        proxied_scope = {
            "type": "http",
            "scheme": "http",
            "method": "POST",
            "path": "/api/v1/auth/login",
            "client": ("10.0.0.12", 44321),
            "headers": [
                (b"host", b"pii.example.com"),
                (b"x-forwarded-proto", b"https"),
                (b"origin", b"https://pii.example.com"),
            ],
        }
        verify_request_origin(Request(proxied_scope), trusted_cfg)

        # Default port normalization (:443 on https and :80 on http)
        proxied_port_scope = dict(
            proxied_scope,
            headers=[
                (b"host", b"pii.example.com:443"),
                (b"x-forwarded-proto", b"https"),
                (b"origin", b"https://pii.example.com"),
            ],
        )
        verify_request_origin(Request(proxied_port_scope), trusted_cfg)

        http_port_scope = {
            "type": "http",
            "scheme": "http",
            "method": "POST",
            "path": "/api/v1/auth/login",
            "client": ("127.0.0.1", 50000),
            "headers": [
                (b"host", b"localhost:80"),
                (b"origin", b"http://localhost"),
            ],
        }
        verify_request_origin(Request(http_port_scope), _build_test_config(allowed_origins=[]))

        # 2. Untrusted peer spoofing X-Forwarded-Proto MUST be rejected
        untrusted_scope = dict(proxied_scope, client=("198.51.100.77", 44321))
        with self.assertRaises(ApiException) as ctx:
            verify_request_origin(Request(untrusted_scope), trusted_cfg)
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(ctx.exception.error_code, "CSRF_ORIGIN_REJECTED")

        # Client-injected leading X-Forwarded-Proto value cannot override rightmost proxy-appended http
        appended_spoof_scope = dict(
            proxied_scope,
            headers=[
                (b"host", b"pii.example.com"),
                (b"x-forwarded-proto", b"https, http"),
                (b"origin", b"https://pii.example.com"),
            ],
        )
        with self.assertRaises(ApiException) as ctx_spoof:
            verify_request_origin(Request(appended_spoof_scope), trusted_cfg)
        self.assertEqual(ctx_spoof.exception.status_code, 403)
        self.assertEqual(ctx_spoof.exception.error_code, "CSRF_ORIGIN_REJECTED")

        # 3. Empty string env vars from docker-compose keep safe env defaults
        prod_empty = SystemConfig.from_env(
            {"APP_ENV": "production", "COOKIE_SECURE": "", "ALLOWED_ORIGINS": ""}
        )
        self.assertTrue(prod_empty.cookie_secure)
        self.assertEqual(prod_empty.allowed_origins, [])
        dev_empty = SystemConfig.from_env(
            {"APP_ENV": "development", "COOKIE_SECURE": "", "ALLOWED_ORIGINS": ""}
        )
        self.assertFalse(dev_empty.cookie_secure)
        self.assertIn("http://localhost:5173", dev_empty.allowed_origins)

        # 4. Migration 0002 & 0003 FK indexes exist in both ORM Base.metadata and SQL_SCHEMA_DDL
        expected_indexes = {
            "sessions": ("idx_sessions_user_id",),
            "documents": ("idx_documents_owner_deleted",),
            "review_regions": ("idx_review_regions_revision_id",),
            "jobs": ("idx_jobs_document_id",),
            "verification_reports": (
                "idx_verification_reports_doc_rev",
                "idx_verification_reports_export_id",
            ),
        }
        for table_name, index_names in expected_indexes.items():
            table_index_names = {idx.name for idx in Base.metadata.tables[table_name].indexes}
            for index_name in index_names:
                self.assertIn(index_name, table_index_names)
                self.assertIn(index_name, SQL_SCHEMA_DDL)

    def test_11_concurrent_login_burst_atomic_rate_limit_and_multi_xff_header(self) -> None:
        # 1. Multi-header X-Forwarded-For behind trusted proxy selects proxy-appended IP
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/auth/login",
            "client": ("10.0.0.5", 50000),
            "headers": [
                (b"x-forwarded-for", b"198.51.100.1"),
                (b"x-forwarded-for", b"203.0.113.55, 10.0.0.2"),
            ],
        }
        req = Request(scope)
        self.assertEqual(extract_client_ip(req, ("10.0.0.0/8",)), "203.0.113.55")

        # 2. Concurrent burst of 12 failed logins must never 500 and must cap at 5 attempts before 429
        # Use a file-backed SQLite DB so concurrent threads get separate connections instead of StaticPool
        with tempfile.TemporaryDirectory() as tmp_dir:
            engine = create_db_engine(f"sqlite:///{Path(tmp_dir) / 'burst.db'}")
            Base.metadata.create_all(engine)
            _seed_two_users_and_docs(engine)
            app = create_app(config=_build_test_config(), engine=engine)
            try:
                with TestClient(app, raise_server_exceptions=False) as client:
                    def attempt_once(_: int) -> int:
                        res = client.post(
                            "/api/v1/auth/login",
                            json={"username": "bob", "password": "wrong-password"},
                        )
                        return res.status_code

                    with ThreadPoolExecutor(max_workers=6) as pool:
                        statuses = list(pool.map(attempt_once, range(12)))
            finally:
                engine.dispose()

        self.assertNotIn(500, statuses)
        self.assertEqual(statuses.count(401), 5)
        self.assertEqual(statuses.count(429), 7)

    def test_06_be03_owner_rbac_blocks_cross_user_idor_and_records_audit(self) -> None:
        engine = _create_test_engine()
        _seed_two_users_and_docs(engine)

        # Mount test-scoped document routes exercising require_document_owner + verify_csrf
        test_router = APIRouter(prefix="/api/v1/test-docs")

        @test_router.get("/{doc_id}")
        def get_doc(
            doc_id: str,
            current: AuthenticatedContext = Depends(get_current_user),
            db: Session = Depends(get_db),
        ):
            doc = require_document_owner(doc_id, db, current)
            return {"document_id": doc.id, "owner_id": doc.owner_id}

        @test_router.post("/{doc_id}/mutate", dependencies=[Depends(verify_csrf)])
        def mutate_doc(
            doc_id: str,
            current: AuthenticatedContext = Depends(get_current_user),
            db: Session = Depends(get_db),
        ):
            doc = require_document_owner(doc_id, db, current)
            return {"document_id": doc.id, "mutated": True}

        app = create_app(
            config=_build_test_config(),
            engine=engine,
            extra_routers=[test_router],
        )

        with TestClient(app) as client_alice, TestClient(app) as client_bob:
            alice_login = client_alice.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(alice_login.status_code, 200)
            alice_csrf = alice_login.json()["csrf_token"]

            bob_login = client_bob.post(
                "/api/v1/auth/login",
                json={"username": "bob", "password": "BobStrongPass!2026"},
            )
            self.assertEqual(bob_login.status_code, 200)

            # Owner accesses own document -> 200
            own_res = client_alice.get("/api/v1/test-docs/doc-alice-001")
            self.assertEqual(own_res.status_code, 200)
            self.assertEqual(own_res.json()["document_id"], "doc-alice-001")

            # Cross-account IDOR attempt -> 403 without leaking Bob's filename
            idor_res = client_alice.get("/api/v1/test-docs/doc-bob-002")
            self.assertEqual(idor_res.status_code, 403)
            self.assertEqual(idor_res.json()["error_code"], "FORBIDDEN")
            self.assertNotIn("bob_medical_secret.pdf", idor_res.text)

            # Cross-account mutating attempt with valid CSRF still blocked by RBAC -> 403
            idor_mut = client_alice.post(
                "/api/v1/test-docs/doc-bob-002/mutate",
                headers={CSRF_HEADER_NAME: alice_csrf},
            )
            self.assertEqual(idor_mut.status_code, 403)
            self.assertEqual(idor_mut.json()["error_code"], "FORBIDDEN")

            # Tombstone-deleted document returns 404 even for owner
            deleted_res = client_alice.get("/api/v1/test-docs/doc-deleted-003")
            self.assertEqual(deleted_res.status_code, 404)
            self.assertEqual(deleted_res.json()["error_code"], "DOCUMENT_NOT_FOUND")

            # Verify PII-free ACCESS_DENIED audit event recorded
            with create_session_factory(engine)() as db:
                denied_logs = db.execute(
                    select(AuditLogORM).where(AuditLogORM.action == "ACCESS_DENIED")
                ).scalars().all()
                self.assertEqual(len(denied_logs), 2)
                self.assertEqual(denied_logs[0].user_id, "u-alice-001")
                self.assertEqual(denied_logs[0].resource_id, "doc-bob-002")

    def test_07_validation_and_unhandled_errors_follow_api_error_response_without_pii(self) -> None:
        engine = _create_test_engine()
        boom_router = APIRouter()

        @boom_router.get("/api/v1/test-boom")
        def boom():
            raise RuntimeError("sensitive internal secret=leak_me_999")

        app = create_app(
            config=_build_test_config(),
            engine=engine,
            extra_routers=[boom_router],
        )

        with TestClient(app, raise_server_exceptions=False) as client:
            # Unknown extra field on LoginRequest triggers 422 ApiErrorResponse with scrubbed loc
            long_pii_key = ("x" * 125) + "alice.secret@example.com"
            bad_val = client.post(
                "/api/v1/auth/login",
                json={
                    "username": "alice",
                    "password": "secret",
                    "john.doe@example.com": "extra",
                    long_pii_key: "extra2",
                },
            )
            self.assertEqual(bad_val.status_code, 422)
            body = bad_val.json()
            self.assertEqual(body["error_code"], "VALIDATION_ERROR")
            self.assertIn("message", body)
            self.assertNotIn("john.doe@example.com", bad_val.text)
            self.assertNotIn("alice.secret", bad_val.text)

            # Unhandled 500 never leaks exception message or secrets
            res_500 = client.get("/api/v1/test-boom")
            self.assertEqual(res_500.status_code, 500)
            self.assertEqual(res_500.json()["error_code"], "INTERNAL_SERVER_ERROR")
            self.assertNotIn("leak_me_999", res_500.text)

    def test_08_spa_fallback_and_api_404_isolation(self) -> None:
        engine = _create_test_engine()
        with tempfile.TemporaryDirectory() as tmp_dir:
            dist = Path(tmp_dir)
            (dist / "index.html").write_text("<html><body>PII Studio SPA</body></html>", encoding="utf-8")
            (dist / "login").mkdir()
            (dist / "login" / "index.html").write_text(
                "<html><body>PII Shield Login</body></html>",
                encoding="utf-8",
            )
            (dist / "bundle.js").write_text("console.log('ok');", encoding="utf-8")

            app = create_app(config=_build_test_config(), engine=engine, frontend_dist_dir=dist)
            with TestClient(app) as client:
                root_res = client.get("/")
                self.assertEqual(root_res.status_code, 200)
                self.assertIn("PII Studio SPA", root_res.text)

                login_res = client.get("/login/")
                self.assertEqual(login_res.status_code, 200)
                self.assertIn("PII Shield Login", login_res.text)

                login_file_res = client.get("/login/index.html")
                self.assertEqual(login_file_res.status_code, 200)
                self.assertIn("PII Shield Login", login_file_res.text)

                deep_res = client.get("/studio/doc-123")
                self.assertEqual(deep_res.status_code, 200)
                self.assertIn("PII Studio SPA", deep_res.text)

                for html_res in (root_res, login_res, login_file_res, deep_res):
                    self.assertEqual(html_res.headers.get("cache-control"), "no-store")
                    self.assertEqual(html_res.headers.get("x-content-type-options"), "nosniff")
                    self.assertEqual(html_res.headers.get("x-frame-options"), "DENY")
                    self.assertEqual(html_res.headers.get("referrer-policy"), "no-referrer")
                    csp = html_res.headers.get("content-security-policy", "")
                    self.assertIn("default-src 'self'", csp)
                    self.assertIn("frame-ancestors 'none'", csp)

                asset_res = client.get("/bundle.js")
                self.assertEqual(asset_res.status_code, 200)
                self.assertIn("console.log('ok')", asset_res.text)
                self.assertEqual(asset_res.headers.get("x-content-type-options"), "nosniff")
                self.assertNotEqual(asset_res.headers.get("cache-control"), "no-store")

                # Unknown /api/v1/* must return JSON 404, NOT index.html
                api_404 = client.get("/api/v1/does-not-exist")
                self.assertEqual(api_404.status_code, 404)
                self.assertEqual(api_404.json()["error_code"], "NOT_FOUND")

    def test_09_seed_demo_users_to_db_and_login(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "seed_test.db"
            db_url = f"sqlite:///{db_path}"
            engine = create_db_engine(db_url)
            Base.metadata.create_all(engine)

            records, plain_passwords, _ = generate_seed_data()
            count1 = seed_users_to_db(records, db_url)
            count2 = seed_users_to_db(records, db_url)
            self.assertEqual(count1, 3)
            self.assertEqual(count2, 3)

            app = create_app(config=_build_test_config(), engine=engine)
            with TestClient(app) as client:
                res = client.post(
                    "/api/v1/auth/login",
                    json={"username": "reviewer", "password": plain_passwords["reviewer"]},
                )
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.json()["user"]["role"], "reviewer")
            engine.dispose()

    def test_10_api_package_never_imports_pymupdf(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        guarded_paths = [
            repo_root / "app" / "main.py",
            *sorted((repo_root / "app" / "api").rglob("*.py")),
            *sorted((repo_root / "app" / "security").rglob("*.py")),
            *sorted((repo_root / "app" / "db").rglob("*.py")),
        ]
        for py_file in guarded_paths:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, ("fitz", "pymupdf"), f"Forbidden import in {py_file}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, ("fitz", "pymupdf"), f"Forbidden import in {py_file}")

    def test_13_ready_schema_gate_non_ascii_csrf_per_ip_budget_and_pruning(self) -> None:
        import datetime
        import os
        from unittest import mock

        from app.security.auth_db import DbLoginRateLimiter
        from tests.test_pg16_integration import _resolve_pg16_url

        # 1. /ready returns 503 schema_not_ready on an empty DB without core tables
        empty_engine = create_db_engine("sqlite:///:memory:")
        app_empty = create_app(config=_build_test_config(), engine=empty_engine)
        with TestClient(app_empty) as client:
            not_ready = client.get("/ready")
            self.assertEqual(not_ready.status_code, 503)
            self.assertEqual(
                not_ready.json(), {"status": "not_ready", "database": "schema_not_ready"}
            )
            Base.metadata.create_all(empty_engine)
            now_ready = client.get("/ready")
            self.assertEqual(now_ready.status_code, 200)
            self.assertEqual(now_ready.json(), {"status": "ready", "database": "ok"})
        empty_engine.dispose()

        # 2. Non-ASCII raw latin-1 CSRF cookie/header returns JSON 403 CSRF_VALIDATION_FAILED (never 500)
        import asyncio
        import json

        engine = _create_test_engine()
        _seed_two_users_and_docs(engine)
        app = create_app(config=_build_test_config(), engine=engine)
        with TestClient(app) as client:
            login_res = client.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(login_res.status_code, 200)
            access_cookie = client.cookies.get("access_token")
            assert access_cookie is not None

            captured: list[dict] = []

            async def _recv():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def _send(msg):
                captured.append(msg)

            raw_scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/api/v1/auth/logout",
                "raw_path": b"/api/v1/auth/logout",
                "query_string": b"",
                "client": ("127.0.0.1", 50000),
                "server": ("testserver", 80),
                "headers": [
                    (b"host", b"testserver"),
                    (b"cookie", f"access_token={access_cookie}; csrf_token=".encode("ascii") + b"t\xe9st-non-ascii"),
                    (b"x-csrf-token", b"t\xe9st-non-ascii"),
                ],
                "app": app,
            }
            asyncio.run(app(raw_scope, _recv, _send))
            start_msg = next(m for m in captured if m["type"] == "http.response.start")
            body_bytes = b"".join(m.get("body", b"") for m in captured if m["type"] == "http.response.body")
            self.assertEqual(start_msg["status"], 403)
            self.assertEqual(json.loads(body_bytes.decode("utf-8"))["error_code"], "CSRF_VALIDATION_FAILED")

            # 3. Per-IP rate limit blocks rotating random usernames from one IP and caps DB rows
            app.state.rate_limiter = DbLoginRateLimiter(
                max_attempts=5,
                window_seconds=300,
                lockout_seconds=900,
                ip_max_attempts=4,
                prune_interval_seconds=3600,
            )
            for idx in range(4):
                res = client.post(
                    "/api/v1/auth/login",
                    json={"username": f"random_user_{idx}", "password": "wrong-password"},
                )
                self.assertEqual(res.status_code, 401)
            blocked = client.post(
                "/api/v1/auth/login",
                json={"username": "random_user_5", "password": "wrong-password"},
            )
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked.json()["error_code"], "TOO_MANY_ATTEMPTS")

        with create_session_factory(engine)() as db:
            limiter = app.state.rate_limiter
            self.assertIsNone(
                db.get(LoginRateLimitORM, limiter._make_key("random_user_5", "testclient"))
            )
            # 4. Bounded TTL pruning deletes expired rows while retaining active locked rows
            stale_ts = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)
            db.add(
                LoginRateLimitORM(
                    key="u:stale-entry-to-prune",
                    attempts=2,
                    locked_until=None,
                    last_attempt_at=stale_ts,
                )
            )
            db.commit()
            pruned = limiter.prune_expired(db)
            self.assertGreaterEqual(pruned, 1)
            self.assertIsNone(db.get(LoginRateLimitORM, "u:stale-entry-to-prune"))
            self.assertIsNotNone(
                db.get(LoginRateLimitORM, limiter._make_ip_key("testclient"))
            )
        engine.dispose()

        # 5. REQUIRE_PG16_TESTS=1 with missing TEST_DATABASE_URL MUST fail hard (never silently skip)
        with (
            mock.patch.dict(os.environ, {"REQUIRE_PG16_TESTS": "1", "TEST_DATABASE_URL": ""}, clear=False),
            self.assertRaises(AssertionError),
        ):
            _resolve_pg16_url()

    def test_14_rate_limit_ip_refund_boundary_and_per_ip_audit_locked_telemetry(self) -> None:
        from app.security.auth_db import DbLoginRateLimiter

        engine = _create_test_engine()
        _seed_two_users_and_docs(engine)
        app = create_app(config=_build_test_config(), engine=engine)

        with TestClient(app) as client:
            # 1. Valid login on boundary attempt ip_max_attempts refunds cleanly & does NOT lock IP
            app.state.rate_limiter = DbLoginRateLimiter(
                max_attempts=5,
                ip_max_attempts=4,
                prune_interval_seconds=3600,
            )
            for idx in range(3):
                fail_res = client.post(
                    "/api/v1/auth/login",
                    json={"username": f"wrong_{idx}", "password": "wrong-password"},
                )
                self.assertEqual(fail_res.status_code, 401)

            boundary_ok = client.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(boundary_ok.status_code, 200)

            with create_session_factory(engine)() as db:
                ip_row = db.get(
                    LoginRateLimitORM, app.state.rate_limiter._make_ip_key("testclient")
                )
                assert ip_row is not None
                self.assertEqual(ip_row.attempts, 3)
                self.assertIsNone(ip_row.locked_until)

            # Shared-NAT second valid login on same IP still succeeds (not locked out)
            second_ok = client.post(
                "/api/v1/auth/login",
                json={"username": "bob", "password": "BobStrongPass!2026"},
            )
            self.assertEqual(second_ok.status_code, 200)

            # 4th failed attempt (fresh username) triggers per-IP lockout -> AUTH_LOGIN_FAILED logs locked=True
            trigger_fail = client.post(
                "/api/v1/auth/login",
                json={"username": "fresh_username_hits_ip_cap", "password": "wrong-password"},
            )
            self.assertEqual(trigger_fail.status_code, 401)

            with create_session_factory(engine)() as db:
                failed_audits = (
                    db.execute(
                        select(AuditLogORM)
                        .where(AuditLogORM.action == "AUTH_LOGIN_FAILED")
                        .order_by(AuditLogORM.timestamp.desc())
                    )
                    .scalars()
                    .all()
                )
                self.assertGreaterEqual(len(failed_audits), 4)
                self.assertTrue(
                    any(
                        isinstance(a.metadata_, dict) and a.metadata_.get("locked") is True
                        for a in failed_audits
                    )
                )

            # Next request from same IP is blocked -> 429
            now_blocked = client.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(now_blocked.status_code, 429)

            # 2. ip_max_attempts=1: valid login refunds to 0 and deletes row without locking IP
            with create_session_factory(engine)() as db:
                db.query(LoginRateLimitORM).delete()
                db.commit()
            app.state.rate_limiter = DbLoginRateLimiter(
                max_attempts=5,
                ip_max_attempts=1,
                prune_interval_seconds=3600,
            )
            ok1 = client.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": "AliceStrongPass!2026"},
            )
            self.assertEqual(ok1.status_code, 200)
            ok2 = client.post(
                "/api/v1/auth/login",
                json={"username": "bob", "password": "BobStrongPass!2026"},
            )
            self.assertEqual(ok2.status_code, 200)
            with create_session_factory(engine)() as db:
                self.assertEqual(db.execute(select(LoginRateLimitORM)).scalars().all(), [])
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
