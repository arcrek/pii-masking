"""Unit tests for Authentication (BE-01) and Session Management (BE-02)."""

from __future__ import annotations

import datetime
import tempfile
import time
import unittest
from pathlib import Path

from sqlalchemy import func, select

import app.security as security_pkg
import app.security.auth as auth_mod
from app.db.models import Base, LoginRateLimitORM
from app.db.session import create_db_engine, create_session_factory
from app.security.auth import (
    hash_password,
    verify_password,
)
from app.security.auth_db import DbLoginRateLimiter
from app.security.session import (
    SessionManager,
)
from config.system_config import SystemConfig


class TestAuthAndSession(unittest.TestCase):
    """Test suite for BE-01 and BE-02."""

    def test_be01_password_hashing_and_verification(self) -> None:
        raw_pw = "DemoUser2026@Secret!"
        hashed = hash_password(raw_pw)

        self.assertNotEqual(raw_pw, hashed)
        # Supports Argon2id ($argon2id$) or bcrypt ($2b$ / $2a$)
        self.assertTrue(
            hashed.startswith("$argon2id$") or hashed.startswith("$2b$") or hashed.startswith("$2a$"),
            f"Expected Argon2id or bcrypt hash prefix, got {hashed[:15]}",
        )
        self.assertTrue(verify_password(raw_pw, hashed))
        self.assertFalse(verify_password("WrongPassword123", hashed))
        self.assertFalse(verify_password("", hashed))
        self.assertFalse(verify_password(raw_pw, ""))

    def test_be01_verify_password_missing_library_raises_runtime_error(self) -> None:
        """verify_password must fail fast with RuntimeError when required backend is unavailable."""
        import app.security.auth as auth_mod
        orig_argon = auth_mod._ARGON2_HASHER
        orig_bcrypt = auth_mod.bcrypt

        try:
            # Missing argon2 backend
            auth_mod._ARGON2_HASHER = None
            with self.assertRaises(RuntimeError):
                verify_password("test", "$argon2id$v=19$m=19456,t=2,p=1$fakehash")

            # Missing bcrypt backend
            auth_mod.bcrypt = None
            with self.assertRaises(RuntimeError):
                verify_password("test", "$2b$12$fakehashfakehashfakehashfakeha")
        finally:
            auth_mod._ARGON2_HASHER = orig_argon
            auth_mod.bcrypt = orig_bcrypt

    def test_be01_in_memory_login_rate_limiter_removed_and_db_limiter_locks_out(self) -> None:
        self.assertFalse(hasattr(auth_mod, "LoginRateLimiter"))
        self.assertFalse(hasattr(security_pkg, "LoginRateLimiter"))

        with tempfile.TemporaryDirectory() as tmp_dir:
            engine = create_db_engine(f"sqlite:///{Path(tmp_dir) / 'rl1.db'}")
            Base.metadata.create_all(engine)
            sf = create_session_factory(engine)
            limiter = DbLoginRateLimiter(
                max_attempts=3,
                window_seconds=10,
                lockout_seconds=30,
                prune_interval_seconds=3600,
            )
            username = "test_user"
            ip = "192.168.1.100"
            try:
                with sf() as db:
                    # Attempts 1 and 2: not locked
                    r1 = limiter.reserve_attempt(db, username, ip)
                    self.assertFalse(r1.blocked)
                    self.assertEqual(r1.attempts, 1)
                    self.assertFalse(r1.triggered_lockout)

                    r2 = limiter.reserve_attempt(db, username, ip)
                    self.assertFalse(r2.blocked)
                    self.assertEqual(r2.attempts, 2)
                    self.assertFalse(r2.triggered_lockout)

                    # Attempt 3: reaches threshold, triggers lockout for subsequent attempts
                    r3 = limiter.reserve_attempt(db, username, ip)
                    self.assertFalse(r3.blocked)
                    self.assertEqual(r3.attempts, 3)
                    self.assertTrue(r3.triggered_lockout)

                    # Attempt 4: blocked with positive retry_after
                    r4 = limiter.reserve_attempt(db, username, ip)
                    self.assertTrue(r4.blocked)
                    self.assertEqual(r4.attempts, 3)
                    self.assertGreater(r4.retry_after or 0, 0)

                    # Different user on same IP is NOT locked (IP budget is 20)
                    other = limiter.reserve_attempt(db, "other_user", ip)
                    self.assertFalse(other.blocked)

                    # Reset on success clears lockout
                    limiter.record_success(db, username, ip)
                    after_success = limiter.reserve_attempt(db, username, ip)
                    self.assertFalse(after_success.blocked)
                    self.assertEqual(after_success.attempts, 1)
            finally:
                engine.dispose()

    def test_be01_lockout_persists_past_window_seconds(self) -> None:
        """Lockout must NOT be cleared early when time exceeds window_seconds."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            engine = create_db_engine(f"sqlite:///{Path(tmp_dir) / 'rl2.db'}")
            Base.metadata.create_all(engine)
            sf = create_session_factory(engine)
            limiter = DbLoginRateLimiter(
                max_attempts=2,
                window_seconds=0,
                lockout_seconds=5,
                prune_interval_seconds=3600,
            )
            username = "brute_force_user"
            ip = "10.10.10.10"
            try:
                with sf() as db:
                    r1 = limiter.reserve_attempt(db, username, ip)
                    self.assertFalse(r1.blocked)
                    # Same instant / window: manually force second failure inside window before sleep
                    row = db.get(LoginRateLimitORM, limiter._make_key(username, ip))
                    assert row is not None
                    row.last_attempt_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=5)
                    db.commit()

                    r2 = limiter.reserve_attempt(db, username, ip)
                    self.assertFalse(r2.blocked)
                    self.assertEqual(r2.attempts, 2)
                    self.assertTrue(r2.triggered_lockout)

                    # Wait past window_seconds (0s), while staying inside lockout_seconds (5s)
                    time.sleep(0.1)

                    r3 = limiter.reserve_attempt(db, username, ip)
                    self.assertTrue(r3.blocked)
                    self.assertEqual(r3.attempts, 2)
                    self.assertGreater(r3.retry_after or 0, 0)
            finally:
                engine.dispose()

    def test_be01_rate_limiter_per_ip_spray_cap_and_pruning(self) -> None:
        """DbLoginRateLimiter bounds per-IP username-rotation sprays and prunes expired rows."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            engine = create_db_engine(f"sqlite:///{Path(tmp_dir) / 'rl3.db'}")
            Base.metadata.create_all(engine)
            sf = create_session_factory(engine)
            limiter = DbLoginRateLimiter(
                max_attempts=5,
                ip_max_attempts=4,
                window_seconds=60,
                ip_window_seconds=60,
                lockout_seconds=120,
                ip_lockout_seconds=120,
                prune_batch_size=50,
                prune_interval_seconds=3600,
            )
            spray_ip = "203.0.113.77"
            try:
                with sf() as db:
                    for idx in range(4):
                        res = limiter.reserve_attempt(db, f"victim_{idx}", spray_ip)
                        self.assertFalse(res.blocked)
                    # 5th attempt from same IP with a brand-new username is blocked before creating a user row
                    blocked_res = limiter.reserve_attempt(db, "victim_999", spray_ip)
                    self.assertTrue(blocked_res.blocked)
                    total_rows = int(
                        db.execute(select(func.count()).select_from(LoginRateLimitORM)).scalar_one()
                    )
                    # At most 1 IP row + 4 user rows created despite continued spray
                    self.assertEqual(total_rows, 5)

                    future = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=300)
                    pruned = limiter.prune_expired(db, now=future)
                    self.assertEqual(pruned, 5)
            finally:
                engine.dispose()

    def test_be02_session_creation_and_validation(self) -> None:
        session_mgr = SessionManager()
        session_data = session_mgr.create_session(
            user_id="u-001",
            username="vinh_lead",
            role="lead",
            ip_address="10.0.0.1",
        )

        token = session_data["access_token"]
        self.assertIsInstance(token, str)

        # Validate token
        is_valid, payload, err = session_mgr.validate_token(token)
        self.assertTrue(is_valid)
        self.assertIsNone(err)
        self.assertEqual(payload["sub"], "u-001")
        self.assertEqual(payload["username"], "vinh_lead")
        self.assertEqual(payload["role"], "lead")

    def test_be02_session_manager_rejects_placeholder_secret_in_prod_and_staging(self) -> None:
        """SessionManager must fail closed on default placeholder dev secrets in prod and staging."""
        # Production with dev secret -> ValueError
        prod_cfg = SystemConfig(app_env="production", jwt_secret_key="change-this-insecure-secret-key-for-local-dev-only-32bytes")
        with self.assertRaises(ValueError):
            SessionManager(config=prod_cfg)

        # Staging with dev secret -> ValueError
        staging_cfg = SystemConfig(app_env="staging", jwt_secret_key="change-this-insecure-secret-key-for-local-dev-only-32bytes")
        with self.assertRaises(ValueError):
            SessionManager(config=staging_cfg)

        # Dev with dev secret -> Allowed
        dev_cfg = SystemConfig(app_env="development", jwt_secret_key="change-this-insecure-secret-key-for-local-dev-only-32bytes")
        mgr = SessionManager(config=dev_cfg)
        self.assertIsNotNone(mgr)

    def test_be02_session_revocation_on_logout(self) -> None:
        session_mgr = SessionManager()
        session_data = session_mgr.create_session(user_id="u-002", username="reviewer")
        token = session_data["access_token"]
        jti = session_data["jti"]

        # Valid initially
        is_valid, _, _ = session_mgr.validate_token(token)
        self.assertTrue(is_valid)

        # Logout / Revoke
        revoked = session_mgr.revoke_session(jti)
        self.assertTrue(revoked)

        # Now validation MUST fail with SESSION_REVOKED
        is_valid_after, payload, err = session_mgr.validate_token(token)
        self.assertFalse(is_valid_after)
        self.assertIsNone(payload)
        self.assertEqual(err, "SESSION_REVOKED")

    def test_be02_revoke_user_sessions(self) -> None:
        """Revoking all sessions for a specific user invalidates all their active tokens."""
        session_mgr = SessionManager()
        s1 = session_mgr.create_session(user_id="u-bulk-01", username="user1")
        s2 = session_mgr.create_session(user_id="u-bulk-01", username="user1")
        s3 = session_mgr.create_session(user_id="u-other-02", username="user2")

        revoked_count = session_mgr.revoke_user_sessions("u-bulk-01")
        self.assertEqual(revoked_count, 2)

        # Both user1 tokens are revoked
        v1, _, err1 = session_mgr.validate_token(s1["access_token"])
        v2, _, err2 = session_mgr.validate_token(s2["access_token"])
        self.assertFalse(v1)
        self.assertEqual(err1, "SESSION_REVOKED")
        self.assertFalse(v2)
        self.assertEqual(err2, "SESSION_REVOKED")

        # user2 token remains valid
        v3, _, err3 = session_mgr.validate_token(s3["access_token"])
        self.assertTrue(v3)
        self.assertIsNone(err3)

    def test_be02_token_expiration(self) -> None:
        """Expired tokens must fail validation with TOKEN_EXPIRED."""
        session_mgr = SessionManager()
        session_mgr.expire_minutes = -1
        session_data = session_mgr.create_session(user_id="u-exp", username="expired_user")
        token = session_data["access_token"]

        is_valid, payload, err = session_mgr.validate_token(token)
        self.assertFalse(is_valid)
        self.assertIsNone(payload)
        self.assertEqual(err, "TOKEN_EXPIRED")

    def test_be02_purge_expired_sessions(self) -> None:
        """Purging expired sessions removes them from in-memory storage."""
        session_mgr = SessionManager()
        session_mgr.expire_minutes = -5
        s1 = session_mgr.create_session(user_id="u-p1", username="purge1")
        session_mgr.expire_minutes = 60
        s2 = session_mgr.create_session(user_id="u-p2", username="active2")

        purged = session_mgr.purge_expired_sessions()
        self.assertGreaterEqual(purged, 1)
        self.assertNotIn(s1["jti"], session_mgr._sessions)
        self.assertIn(s2["jti"], session_mgr._sessions)

    def test_be02_tampered_or_invalid_token(self) -> None:
        session_mgr = SessionManager()
        fake_token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.invalidpayload.tampered"

        is_valid, payload, err = session_mgr.validate_token(fake_token)
        self.assertFalse(is_valid)
        self.assertIsNone(payload)
        self.assertEqual(err, "INVALID_TOKEN")
