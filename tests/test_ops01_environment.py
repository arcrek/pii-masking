"""Unit and verification tests for OPS-01 (Môi trường và cấu hình phiên bản).

Verifies:
1. Reproducible system and environment configuration (SystemConfig & .env parser).
2. Semantic versioning and Model Registry integrity (checkpoints, labels, versions).
3. Secret scanning script behavior (single-pass tree scan, git staged scan, catches leaks).
4. Safe logging masking credentials and sensitive PII (token, password, card, cccd, phone, email).
5. Environment template (.env.example) and .dockerignore hygiene.
6. Container health endpoint handler.
"""
from __future__ import annotations

import io
import logging
import os
import tempfile
import time
import unittest
from pathlib import Path

from config.logger import (
    MANAGED_GLOBAL_LOGGERS,
    SafeFormatter,
    configure_global_logging,
    get_logger,
    scrub_log_text,
)
from config.model_registry import get_model_registry
from config.system_config import SystemConfig, _parse_dotenv
from scripts.check_secrets import (
    install_pre_commit_hook,
    scan_directory,
    scan_file,
)


class TestSystemConfig(unittest.TestCase):
    """Test suite for SystemConfig initialization, environment overrides, and validation."""

    def test_default_versions(self) -> None:
        cfg = SystemConfig()
        self.assertEqual(cfg.system_version, "0.1.0")
        self.assertEqual(cfg.api_version, "v1")
        self.assertEqual(cfg.pipeline_version, "1.0.0")
        self.assertEqual(cfg.app_env, "development")

    def test_environment_variable_override(self) -> None:
        custom_env = {
            "APP_ENV": "staging",
            "APP_PORT": "9000",
            "SYSTEM_VERSION": "0.2.0",
            "STORAGE_ROOT": "/custom/storage",
            "MAX_FILE_SIZE_MB": "50",
            "JOB_TIMEOUT_SECONDS": "600",
            "WORKER_CONCURRENCY": "4",
        }
        cfg = SystemConfig.from_env(custom_env)
        self.assertEqual(cfg.app_env, "staging")
        self.assertEqual(cfg.app_port, 9000)
        self.assertEqual(cfg.system_version, "0.2.0")
        self.assertEqual(str(cfg.storage_root), "/custom/storage")
        self.assertEqual(cfg.max_file_size_mb, 50)
        self.assertEqual(cfg.job_timeout_seconds, 600)
        self.assertEqual(cfg.worker_concurrency, 4)

    def test_dotenv_parser_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_env = Path(tmp_dir) / ".env"
            tmp_env.write_text("APP_PORT=8888\nAPP_ENV=test_env\n# Comment\nINVALID_LINE\n", encoding="utf-8")
            parsed = _parse_dotenv(tmp_env)
            self.assertEqual(parsed.get("APP_PORT"), "8888")
            self.assertEqual(parsed.get("APP_ENV"), "test_env")
            self.assertNotIn("INVALID_LINE", parsed)

    def test_security_validation_production_rejects_weak_jwt(self) -> None:
        cfg_prod = SystemConfig(app_env="production", jwt_secret_key="change-this-insecure-key")
        violations_prod = cfg_prod.validate_security()
        self.assertTrue(any("Production requires a robust" in v for v in violations_prod))

        cfg_staging = SystemConfig(app_env="staging", jwt_secret_key="change-this-insecure-key")
        violations_staging = cfg_staging.validate_security()
        self.assertTrue(any("Staging requires a robust" in v for v in violations_staging))

    def test_security_validation_valid_configuration(self) -> None:
        cfg = SystemConfig(
            app_env="production",
            jwt_secret_key="a" * 32,
            max_file_size_mb=25,
            max_pdf_pages=100,
        )
        violations = cfg.validate_security()
        self.assertEqual(violations, [])

    def test_allow_insecure_dev_jwt_env_parsing(self) -> None:
        default_cfg = SystemConfig.from_env({})
        self.assertFalse(default_cfg.allow_insecure_dev_jwt)

        for truthy in ("true", "TRUE", "1", "yes"):
            cfg = SystemConfig.from_env({"ALLOW_INSECURE_DEV_JWT": truthy})
            self.assertTrue(cfg.allow_insecure_dev_jwt, f"Expected True for {truthy!r}")

        false_cfg = SystemConfig.from_env({"ALLOW_INSECURE_DEV_JWT": "false"})
        self.assertFalse(false_cfg.allow_insecure_dev_jwt)

    def test_strict_jwt_and_startup_security_fail_closed_in_dev_unless_opted_in(self) -> None:
        dev_default = SystemConfig(app_env="development")
        # Backwards-compatible default validate_security() still permits local dev default
        self.assertEqual(dev_default.validate_security(), [])

        # strict_jwt=True rejects default JWT even in development
        strict_violations = dev_default.validate_security(strict_jwt=True)
        self.assertTrue(any("JWT_SECRET_KEY" in v for v in strict_violations))

        # validate_startup_security(require_jwt=True) raises RuntimeError without leaking raw secret
        raw_weak_secret = "short-weak-test-jwt-sentinel"
        dev_weak = SystemConfig(app_env="development", jwt_secret_key=raw_weak_secret)
        with self.assertRaises(RuntimeError) as ctx:
            dev_weak.validate_startup_security(require_jwt=True)
        self.assertIn("JWT_SECRET_KEY", str(ctx.exception))
        self.assertNotIn(raw_weak_secret, str(ctx.exception))

        # Explicit ALLOW_INSECURE_DEV_JWT=true permits local dev startup
        dev_opt_in = SystemConfig(app_env="development", allow_insecure_dev_jwt=True)
        self.assertEqual(dev_opt_in.validate_security(strict_jwt=True), [])
        dev_opt_in.validate_startup_security(require_jwt=True)

        # Strong secret in development passes without ALLOW_INSECURE_DEV_JWT
        dev_strong = SystemConfig(app_env="development", jwt_secret_key="s" * 40)
        self.assertEqual(dev_strong.validate_security(strict_jwt=True), [])
        dev_strong.validate_startup_security(require_jwt=True)

    def test_prod_and_staging_always_reject_weak_jwt_even_with_dev_flag(self) -> None:
        weak_secrets = [
            "change-this-insecure-secret-key-for-local-dev-only-32bytes",
            "placeholder-secret-value-exceeding-32-characters-long",
            "short-secret",
            "has whitespace " + ("x" * 32),
        ]
        for env_name in ("production", "staging"):
            for secret in weak_secrets:
                cfg = SystemConfig(
                    app_env=env_name,
                    jwt_secret_key=secret,
                    allow_insecure_dev_jwt=True,
                )
                violations = cfg.validate_security(strict_jwt=True)
                self.assertTrue(
                    any("JWT_SECRET_KEY" in v for v in violations),
                    f"Expected rejection for env={env_name} weak secret",
                )
                with self.assertRaises(RuntimeError) as ctx:
                    cfg.validate_startup_security(require_jwt=True)
                self.assertNotIn(secret, str(ctx.exception))

    def test_startup_security_require_jwt_false_and_ml_token_option(self) -> None:
        # Services like ml-service do not use JWT; require_jwt=False must not fail on default JWT
        ml_prod_cfg = SystemConfig(app_env="production", ml_service_token="short-tok")
        ml_prod_cfg.validate_startup_security(require_jwt=False, require_ml_token=False)

        # When require_ml_token=True, weak token fails closed without leaking the raw token
        with self.assertRaises(RuntimeError) as ctx:
            ml_prod_cfg.validate_startup_security(require_jwt=False, require_ml_token=True)
        self.assertIn("ML_SERVICE_TOKEN", str(ctx.exception))
        self.assertNotIn("short-tok", str(ctx.exception))

        # Case-insensitive APP_ENV check (e.g., PRODUCTION / STAGING) must still reject short token
        for env_name in ("PRODUCTION", " Staging "):
            upper_cfg = SystemConfig.from_env({"APP_ENV": env_name, "ML_SERVICE_TOKEN": "short"})
            self.assertIsNotNone(upper_cfg.validate_ml_service_token())
            with self.assertRaises(RuntimeError):
                upper_cfg.validate_startup_security(require_jwt=False, require_ml_token=True)

    def test_empty_jwt_secret_rejected_and_compose_dev_fallback(self) -> None:
        # Empty JWT_SECRET_KEY in env falls back to default dev placeholder (not empty string)
        compose_dev = SystemConfig.from_env(
            {"APP_ENV": "development", "JWT_SECRET_KEY": "", "ALLOW_INSECURE_DEV_JWT": "true"}
        )
        self.assertTrue(len(compose_dev.jwt_secret_key) >= 32)
        compose_dev.validate_startup_security(require_jwt=True)

        # Explicitly empty/whitespace jwt_secret_key must ALWAYS fail closed, even with dev opt-in
        for bad_secret in ("", "   "):
            bad_cfg = SystemConfig(
                app_env="development",
                jwt_secret_key=bad_secret,
                allow_insecure_dev_jwt=True,
            )
            with self.assertRaises(RuntimeError):
                bad_cfg.validate_startup_security(require_jwt=True)

    def test_fastapi_lifespan_fails_closed_on_insecure_jwt_and_serves_health_when_valid(self) -> None:
        from fastapi.testclient import TestClient

        from app.db.models import Base
        from app.db.session import create_db_engine
        from app.main import create_app

        repo_root = Path(__file__).resolve().parent.parent
        self.assertFalse(
            (repo_root / "config" / "health.py").exists(),
            "Legacy Phase-1 stdlib config/health.py stub must stay removed.",
        )

        insecure_dev_cfg = SystemConfig(
            app_env="development",
            allow_insecure_dev_jwt=False,
            database_url="postgresql+psycopg://pii_user:strong_local_pw_123456@localhost:5432/pii",
        )
        root_logger = logging.getLogger()
        saved_root_handlers = list(root_logger.handlers)
        saved_root_level = root_logger.level
        try:
            with self.assertRaises(RuntimeError):
                with TestClient(create_app(config=insecure_dev_cfg)):
                    pass

            with tempfile.TemporaryDirectory() as tmp_dir:
                db_path = Path(tmp_dir) / "health_test.db"
                engine = create_db_engine(f"sqlite:///{db_path}")
                Base.metadata.create_all(engine)
                valid_cfg = SystemConfig(
                    app_env="development",
                    jwt_secret_key="s" * 40,
                    database_url="postgresql+psycopg://pii_user:strong_local_pw_123456@localhost:5432/pii",
                    storage_root=Path(tmp_dir) / "storage",
                    temp_storage_dir=Path(tmp_dir) / "tmp_storage",
                )
                try:
                    with TestClient(create_app(config=valid_cfg, engine=engine)) as client:
                        res = client.get("/health")
                        self.assertEqual(res.status_code, 200)
                        self.assertEqual(res.json()["status"], "ok")
                finally:
                    engine.dispose()
        finally:
            root_logger.handlers[:] = saved_root_handlers
            root_logger.setLevel(saved_root_level)

    def test_app_env_allowlist_treats_unknown_envs_as_prod_like(self) -> None:
        for env_name in ("prod", "stage", "uat", "live", ""):
            cfg = SystemConfig(
                app_env=env_name,
                jwt_secret_key="change-this-insecure-secret-key-for-local-dev-only-32bytes",
                ml_service_token="short-tok",
                allow_insecure_dev_jwt=True,
            )
            self.assertFalse(cfg.is_local_dev_env(), f"Expected {env_name!r} to be prod-like")
            self.assertTrue(any("JWT_SECRET_KEY" in v for v in cfg.validate_security()))
            self.assertIsNotNone(cfg.validate_ml_service_token())
            with self.assertRaises(RuntimeError):
                cfg.validate_startup_security(require_jwt=True)

        for local_env in ("development", "dev", "local", "test", " DEV "):
            cfg = SystemConfig(app_env=local_env)
            self.assertTrue(cfg.is_local_dev_env())

    def test_database_url_validation_and_startup_enforcement(self) -> None:
        # Production rejects placeholder password even without require_database_url=True when URL is set
        prod_placeholder = SystemConfig(
            app_env="production",
            jwt_secret_key="x" * 40,
            database_url="postgresql+psycopg://pii_user:change-this-postgres-password-local-dev@postgres:5432/pii",
        )
        self.assertIsNotNone(prod_placeholder.validate_database_url())
        self.assertTrue(any("DATABASE_URL" in v for v in prod_placeholder.validate_security()))
        with self.assertRaises(RuntimeError) as ctx:
            prod_placeholder.validate_startup_security(require_jwt=True, require_database_url=True)
        self.assertIn("DATABASE_URL", str(ctx.exception))
        self.assertNotIn("change-this-postgres-password-local-dev", str(ctx.exception))

        # Empty URL fails when require_database_url=True
        missing_db = SystemConfig(app_env="development", allow_insecure_dev_jwt=True, database_url="")
        with self.assertRaises(RuntimeError):
            missing_db.validate_startup_security(require_jwt=True, require_database_url=True)

        # Invalid scheme, empty driver, malformed IPv6, and percent-encoded placeholder rejected
        bad_scheme = SystemConfig(app_env="development", database_url="sqlite:///tmp/test.db")
        self.assertIsNotNone(bad_scheme.validate_database_url(require_present=True))
        empty_driver = SystemConfig(app_env="development", database_url="postgresql+://user:pw@db:5432/app")
        self.assertIsNotNone(empty_driver.validate_database_url(require_present=True))
        malformed_ipv6 = SystemConfig(app_env="production", database_url="postgresql://user:secret@[::1/db")
        self.assertIsNotNone(malformed_ipv6.validate_database_url(require_present=True))
        encoded_placeholder = SystemConfig(
            app_env="production",
            database_url="postgresql+psycopg://pii_user:change%2Dthis-pw@postgres:5432/pii",
        )
        self.assertIsNotNone(encoded_placeholder.validate_database_url(require_present=True))

        # Valid PostgreSQL URL passes in production
        prod_valid = SystemConfig(
            app_env="production",
            jwt_secret_key="x" * 40,
            database_url="postgresql+psycopg://pii_user:strong_prod_pw_987654321@postgres:5432/pii",
        )
        self.assertIsNone(prod_valid.validate_database_url(require_present=True))
        prod_valid.validate_startup_security(require_jwt=True, require_database_url=True)

    def test_boolean_env_parsing_strips_whitespace_and_ml_token_rejects_control_chars(self) -> None:
        cfg = SystemConfig.from_env(
            {
                "SAFE_LOGGING": " true ",
                "ALLOW_RULE_ONLY_FALLBACK": " yes ",
            }
        )
        self.assertTrue(cfg.safe_logging)
        self.assertTrue(cfg.allow_rule_only_fallback)

        ctl_cfg = SystemConfig(app_env="development", ml_service_token="valid_tok\x00evil")
        self.assertIsNotNone(ctl_cfg.validate_ml_service_token())
        internal_space_cfg = SystemConfig(app_env="development", ml_service_token="valid tok")
        self.assertIsNotNone(internal_space_cfg.validate_ml_service_token())


class TestModelRegistry(unittest.TestCase):
    """Test suite for Model Registry, version pinning, and checkpoint verification."""

    def setUp(self) -> None:
        self.registry = get_model_registry()

    def test_registry_loaded_and_versioned(self) -> None:
        self.assertEqual(self.registry.registry_version, "1.0.0")
        models = self.registry.list_models()
        self.assertGreaterEqual(len(models), 2)

        # spacy_vn_19_ner should be present with version 1.0.0
        spacy_model = self.registry.get_model("spacy_vn_19_ner", "1.0.0")
        self.assertEqual(spacy_model.version, "1.0.0")
        self.assertEqual(spacy_model.language, "vi")
        self.assertEqual(spacy_model.label_count, 19)

    def test_checkpoint_files_exist_on_disk(self) -> None:
        status = self.registry.verify_checkpoints()
        self.assertIn("spacy_vn_19_ner:1.0.0", status)
        self.assertTrue(status["spacy_vn_19_ner:1.0.0"])

    def test_label_space_matches_19_classes(self) -> None:
        labels = self.registry.load_label_space("spacy_vn_19_ner", "1.0.0")
        self.assertEqual(len(labels), 19)
        self.assertIn("GIVENNAME", labels)
        self.assertIn("IDCARDNUM", labels)
        self.assertIn("CREDITCARDNUMBER", labels)

    def test_get_nonexistent_model_raises_key_error(self) -> None:
        with self.assertRaises(KeyError):
            self.registry.get_model("unknown_model_id")


class TestSafeLogger(unittest.TestCase):
    """Test suite for safe logging and masking of credentials and sensitive PII."""

    def setUp(self) -> None:
        self.formatter = SafeFormatter(scrub_pii=True)

    def _format_message(self, msg: str) -> str:
        record = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg=msg,
            args=(),
            exc_info=None,
        )
        return self.formatter.format(record)

    def test_bearer_token_masked(self) -> None:
        sanitized = self._format_message("User request with Bearer secrettoken123456789")
        self.assertIn("[REDACTED_TOKEN]", sanitized)
        self.assertNotIn("secrettoken123456789", sanitized)

    def test_password_assignment_masked(self) -> None:
        sanitized = self._format_message("Connecting with password = 'supersecretpassword123'")
        self.assertIn("[REDACTED_SECRET]", sanitized)
        self.assertNotIn("supersecretpassword123", sanitized)

    def test_credit_card_masked(self) -> None:
        sanitized = self._format_message("User card is 4532-1234-5678-9012 processed")
        self.assertIn("[REDACTED_CARD]", sanitized)
        self.assertNotIn("4532-1234-5678-9012", sanitized)

    def test_citizen_id_cccd_masked(self) -> None:
        sanitized = self._format_message("Target CCCD 001234567890 extracted")
        self.assertIn("[REDACTED_CCCD]", sanitized)
        self.assertNotIn("001234567890", sanitized)

    def test_email_address_masked(self) -> None:
        sanitized = self._format_message("Send invoice to john.doe@example.com immediately")
        self.assertIn("[REDACTED_EMAIL]", sanitized)
        self.assertNotIn("john.doe@example.com", sanitized)

    def test_vietnamese_phone_masked(self) -> None:
        sanitized = self._format_message("User phone is 0987654321 registered")
        self.assertIn("[REDACTED_PHONE]", sanitized)
        self.assertNotIn("0987654321", sanitized)

    def test_unquoted_secrets_masked(self) -> None:
        msg = (
            "config dump password=unquoted_pass_987, api_key=dummy_key_val_456 "
            "ml_service_token=dummy_ml_tok_789&other=safe"
        )
        sanitized = self._format_message(msg)
        self.assertIn("password=[REDACTED_SECRET]", sanitized)
        self.assertIn("api_key=[REDACTED_SECRET]", sanitized)
        self.assertIn("ml_service_token=[REDACTED_SECRET]&other=safe", sanitized)
        self.assertNotIn("unquoted_pass_987", sanitized)
        self.assertNotIn("dummy_key_val_456", sanitized)
        self.assertNotIn("dummy_ml_tok_789", sanitized)

    def test_database_url_credentials_masked(self) -> None:
        pg_msg = "DATABASE_URL=postgresql+psycopg://appuser:dbpass_sample_123@db:5432/app"
        pg_sanitized = self._format_message(pg_msg)
        self.assertIn("postgresql+psycopg://appuser:[REDACTED_DB_PASS]@db:5432/app", pg_sanitized)
        self.assertNotIn("dbpass_sample_123", pg_sanitized)

        redis_msg = "Cache URL redis://:redis_sample_pw@redis:6379/0"
        redis_sanitized = self._format_message(redis_msg)
        self.assertIn("redis://:[REDACTED_DB_PASS]@redis:6379/0", redis_sanitized)
        self.assertNotIn("redis_sample_pw", redis_sanitized)

        qs_msg = "DATABASE_URL=postgresql://db:5432/app?pass=query_sample_pw&sslmode=require"
        qs_sanitized = self._format_message(qs_msg)
        self.assertIn("?pass=[REDACTED_SECRET]&sslmode=require", qs_sanitized)
        self.assertNotIn("query_sample_pw", qs_sanitized)

    def test_cookie_and_set_cookie_headers_masked(self) -> None:
        cookie_msg = "Request header Cookie: session_id=dummy_cookie_val; theme=dark"
        cookie_sanitized = self._format_message(cookie_msg)
        self.assertIn("Cookie: [REDACTED_COOKIE]", cookie_sanitized)
        self.assertNotIn("dummy_cookie_val", cookie_sanitized)

        set_cookie_msg = "Response header Set-Cookie: sid=dummy_set_cookie; HttpOnly; Secure"
        set_cookie_sanitized = self._format_message(set_cookie_msg)
        self.assertIn("Set-Cookie: [REDACTED_COOKIE]", set_cookie_sanitized)
        self.assertNotIn("dummy_set_cookie", set_cookie_sanitized)

    def test_us_ssn_itin_and_passport_masked(self) -> None:
        tin_msg = "Applicant SSN 123-45-6789 and ITIN 912-70-1234 submitted"
        tin_sanitized = self._format_message(tin_msg)
        self.assertEqual(tin_sanitized.count("[REDACTED_US_TIN]"), 2)
        self.assertNotIn("123-45-6789", tin_sanitized)
        self.assertNotIn("912-70-1234", tin_sanitized)

        passport_msg = "US Passport: 543219876 and passport number: A12345678 verified"
        passport_sanitized = self._format_message(passport_msg)
        self.assertEqual(passport_sanitized.count("[REDACTED_PASSPORT]"), 2)
        self.assertNotIn("543219876", passport_sanitized)
        self.assertNotIn("A12345678", passport_sanitized)

        # Plain status words after "passport" must not be falsely redacted
        harmless = self._format_message("Document check: passport verified successfully")
        self.assertIn("passport verified successfully", harmless)
        self.assertNotIn("[REDACTED_PASSPORT]", harmless)


class TestGlobalSafeLogging(unittest.TestCase):
    """Test suite for configure_global_logging across root and third-party loggers."""

    def setUp(self) -> None:
        self._saved_state: dict[str, tuple[list[logging.Handler], int, bool]] = {}
        for name in ("", *MANAGED_GLOBAL_LOGGERS):
            logger = logging.getLogger(name)
            self._saved_state[name] = (list(logger.handlers), logger.level, logger.propagate)
            logger.handlers.clear()
            logger.setLevel(logging.NOTSET)
            logger.propagate = True

    def tearDown(self) -> None:
        for name, (handlers, level, propagate) in self._saved_state.items():
            logger = logging.getLogger(name)
            logger.handlers[:] = handlers
            logger.setLevel(level)
            logger.propagate = propagate

    def test_configure_global_logging_scrubs_root_and_third_party_loggers(self) -> None:
        root_stream = io.StringIO()
        root_handler = logging.StreamHandler(root_stream)
        root_handler.setFormatter(logging.Formatter("%(name)s|%(message)s"))
        logging.getLogger().addHandler(root_handler)

        # Simulate uvicorn having its own pre-existing custom handler with non-safe formatter
        uvicorn_stream = io.StringIO()
        uvicorn_handler = logging.StreamHandler(uvicorn_stream)
        uvicorn_handler.setFormatter(logging.Formatter("UVICORN|%(message)s"))
        uvicorn_logger = logging.getLogger("uvicorn")
        uvicorn_logger.addHandler(uvicorn_handler)
        uvicorn_logger.propagate = False

        # Ensure handlerless managed loggers with propagate=False are restored to propagate safely
        logging.getLogger("httpx").propagate = False

        configure_global_logging(level=logging.INFO, scrub_pii=True)

        self.assertIsInstance(root_handler.formatter, SafeFormatter)
        self.assertIsInstance(uvicorn_handler.formatter, SafeFormatter)
        self.assertTrue(logging.getLogger("httpx").propagate)

        logging.getLogger().info("root leak password=root_dummy_pw SSN 123-45-6789")
        logging.getLogger("uvicorn").info("uvicorn leak Cookie: sid=uv_dummy_cookie")
        logging.getLogger("uvicorn.access").info("access leak api_key=uv_access_dummy_key")
        logging.getLogger("sqlalchemy.engine").info(
            "connect postgresql+psycopg://svc:sql_dummy_pw@db:5432/app"
        )
        logging.getLogger("httpx").info("httpx leak ml_service_token=httpx_dummy_tok")

        root_output = root_stream.getvalue()
        uvicorn_output = uvicorn_stream.getvalue()

        # Root + propagated third-party loggers are scrubbed
        self.assertIn("password=[REDACTED_SECRET]", root_output)
        self.assertIn("[REDACTED_US_TIN]", root_output)
        self.assertIn("[REDACTED_DB_PASS]", root_output)
        self.assertIn("ml_service_token=[REDACTED_SECRET]", root_output)

        # Pre-existing uvicorn custom handler preserved its prefix and scrubbed both uvicorn & uvicorn.access
        self.assertIn("UVICORN|uvicorn leak Cookie: [REDACTED_COOKIE]", uvicorn_output)
        self.assertIn("UVICORN|access leak api_key=[REDACTED_SECRET]", uvicorn_output)

        combined_output = root_output + "\n" + uvicorn_output
        for leaked in (
            "root_dummy_pw",
            "123-45-6789",
            "uv_dummy_cookie",
            "uv_access_dummy_key",
            "sql_dummy_pw",
            "httpx_dummy_tok",
        ):
            self.assertNotIn(leaked, combined_output)

    def test_configure_global_logging_is_idempotent(self) -> None:
        configure_global_logging(level=logging.INFO, scrub_pii=True)
        root_logger = logging.getLogger()
        initial_root_count = len(root_logger.handlers)
        self.assertEqual(initial_root_count, 1)
        self.assertIsInstance(root_logger.handlers[0].formatter, SafeFormatter)

        # Calling multiple times must not attach duplicate handlers
        configure_global_logging(level=logging.INFO, scrub_pii=True)
        configure_global_logging(level=logging.DEBUG, scrub_pii=True)
        self.assertEqual(len(root_logger.handlers), 1)
        self.assertEqual(root_logger.level, logging.DEBUG)
        for name in MANAGED_GLOBAL_LOGGERS:
            self.assertEqual(len(logging.getLogger(name).handlers), 0)

        # Verify single emission (no duplicate lines)
        buf = io.StringIO()
        root_logger.handlers[0].stream = buf  # type: ignore[attr-defined]
        logging.getLogger("sqlalchemy.engine").info("single line password=dup_check_pw")
        lines = [line for line in buf.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertIn("password=[REDACTED_SECRET]", lines[0])
        self.assertNotIn("dup_check_pw", lines[0])

    def test_authorization_dict_cookies_secret_key_and_embedded_quotes_scrubbed(self) -> None:
        # Full Authorization header values across Basic / short Bearer / ApiKey
        for hdr, leaked in (
            ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA=="),
            ("Authorization: Bearer short123", "short123"),
            ("Authorization: ApiKey dummy_key_val_999", "dummy_key_val_999"),
        ):
            sanitized = scrub_log_text(hdr, scrub_pii=True)
            self.assertIn("[REDACTED_AUTH]", sanitized)
            self.assertNotIn(leaked, sanitized)

        # Dict / JSON Cookie, Set-Cookie, and Authorization headers (httpx/uvicorn style)
        for payload, leaked, marker in (
            ('headers={"Cookie": "sid=cookie_val_123"}', "cookie_val_123", "[REDACTED_COOKIE]"),
            ('headers={"Set-Cookie": "sid=set_val_456; HttpOnly"}', "set_val_456", "[REDACTED_COOKIE]"),
            ("headers={'Authorization': 'Basic dXNlcjpwdw=='}", "dXNlcjpwdw==", "[REDACTED_AUTH]"),
        ):
            sanitized = scrub_log_text(payload, scrub_pii=True)
            self.assertIn(marker, sanitized)
            self.assertNotIn(leaked, sanitized)

        # SECRET_KEY (quoted and unquoted) and embedded opposite quotes in password
        for payload, leaked in (
            ("SECRET_KEY=unquoted_dummy_val_123", "unquoted_dummy_val_123"),
            ('secret_key="quoted_dummy_val_456"', "quoted_dummy_val_456"),
            ("password=\"my'quote_dummy_val\"", "quote_dummy_val"),
            ("password='my\"quote_dummy_val'", "quote_dummy_val"),
        ):
            sanitized = scrub_log_text(payload, scrub_pii=True)
            self.assertIn("[REDACTED_SECRET]", sanitized)
            self.assertNotIn(leaked, sanitized)

    def test_passport_regex_no_redos_and_json_quoted_scrubbed(self) -> None:
        adversarial_cases = [
            "passport" + (" " * 20_000) + "X",
            ("-----BEGIN " + "RSA PRIVATE KEY-----") * 1000,
            "eyJ" * 4000,
            "a." * 4000,
            "a@" + ("a." * 4000) + "1",
        ]
        for payload in adversarial_cases:
            t0 = time.perf_counter()
            scrub_log_text(payload, scrub_pii=True)
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 0.25, f"Regex exhibited slow backtracking: {elapsed:.3f}s")

        for payload, leaked in (
            ('{"passport": "A12345678"}', "A12345678"),
            ('passport="543219876"', "543219876"),
            ("passport#B9876543", "B9876543"),
        ):
            sanitized = scrub_log_text(payload, scrub_pii=True)
            self.assertIn("[REDACTED_PASSPORT]", sanitized)
            self.assertNotIn(leaked, sanitized)

    def test_hardened_scrubbing_bytes_tuples_escaped_quotes_headers_db_at_and_pem(self) -> None:
        # httpcore/httpx/ASGI bytes-tuple headers
        tuple_log = (
            "headers=[(b'authorization', b'Basic dXNlcjpwYXNz'), "
            "(b'cookie', b'sid=secret_cookie_999'), "
            "(b'x-api-key', b'dummy_tuple_api_key_777')]"
        )
        tuple_sanitized = scrub_log_text(tuple_log, scrub_pii=True)
        self.assertIn("[REDACTED_AUTH]", tuple_sanitized)
        self.assertIn("[REDACTED_COOKIE]", tuple_sanitized)
        self.assertIn("[REDACTED_SECRET]", tuple_sanitized)
        for leaked in ("dXNlcjpwYXNz", "secret_cookie_999", "dummy_tuple_api_key_777"):
            self.assertNotIn(leaked, tuple_sanitized)

        # Escaped quote inside JSON string must not leak tail
        escaped_json = r'{"password": "abc\"real_secret_tail_999"}'
        escaped_sanitized = scrub_log_text(escaped_json, scrub_pii=True)
        self.assertIn("[REDACTED_SECRET]", escaped_sanitized)
        self.assertNotIn("real_secret_tail_999", escaped_sanitized)

        # Hyphenated X-API-Key header and base64 Bearer token with +, /, =
        api_hdr = scrub_log_text("X-API-Key: my_super_secret_api_key_999", scrub_pii=True)
        self.assertIn("[REDACTED_SECRET]", api_hdr)
        self.assertNotIn("my_super_secret_api_key_999", api_hdr)

        bearer_b64 = scrub_log_text("Auth failed for Bearer abc+def/ghi=12345678", scrub_pii=True)
        self.assertIn("[REDACTED_TOKEN]", bearer_b64)
        self.assertNotIn("abc+def/ghi=12345678", bearer_b64)

        # DB password containing '@' and Unix-socket empty-host DB URL
        db_at = scrub_log_text("postgresql://app:p@ssword123@db:5432/app", scrub_pii=True)
        self.assertIn("postgresql://app:[REDACTED_DB_PASS]@db:5432/app", db_at)
        self.assertNotIn("ssword123", db_at)
        db_sock = scrub_log_text("postgresql://app:sock_pw_999@/mydb?host=/var/run/postgresql", scrub_pii=True)
        self.assertIn("postgresql://app:[REDACTED_DB_PASS]@/mydb", db_sock)
        self.assertNotIn("sock_pw_999", db_sock)

        # International Vietnamese phone (+84...) at start-of-string and after delimiters
        for phone_msg in ("+84912345678", "phone=+84912345678", "call +84912345678 now"):
            phone_sanitized = scrub_log_text(phone_msg, scrub_pii=True)
            self.assertIn("[REDACTED_PHONE]", phone_sanitized)
            self.assertNotIn("84912345678", phone_sanitized)

        # Encrypted RSA PEM and standard PKCS#8 PEM private keys
        pem_block = (
            "-----BEGIN " + "RSA PRIVATE KEY-----\n"
            "Proc-Type: 4,ENCRYPTED\n"
            "DEK-Info: AES-128-CBC,0123456789ABCDEF\n\n"
            "MIIE_DUMMY_ENCRYPTED_KEY_BODY\n"
            "-----END " + "RSA PRIVATE KEY-----"
        )
        pem_sanitized = scrub_log_text(pem_block, scrub_pii=True)
        self.assertEqual(pem_sanitized, "[REDACTED_PRIVATE_KEY]")
        self.assertNotIn("MIIE_DUMMY_ENCRYPTED_KEY_BODY", pem_sanitized)

        pkcs8_block = (
            "-----BEGIN " + "PRIVATE KEY-----\n"
            "MIIEvQ_DUMMY_PKCS8_BODY\n"
            "-----END " + "PRIVATE KEY-----"
        )
        pkcs8_sanitized = scrub_log_text(pkcs8_block, scrub_pii=True)
        self.assertEqual(pkcs8_sanitized, "[REDACTED_PRIVATE_KEY]")
        self.assertNotIn("MIIEvQ_DUMMY_PKCS8_BODY", pkcs8_sanitized)

    def test_wrap_brace_style_formatter_sqlalchemy_engine_and_get_logger_existing_handler(self) -> None:
        # Pre-existing '{' style formatter with literal '%' must not raise ValueError
        brace_stream = io.StringIO()
        brace_handler = logging.StreamHandler(brace_stream)
        brace_handler.setFormatter(logging.Formatter("{levelname}|100%|{message}", style="{"))
        sql_engine_logger = logging.getLogger("sqlalchemy.engine.Engine")
        sql_engine_logger.addHandler(brace_handler)
        sql_engine_logger.propagate = False

        configure_global_logging(level=logging.INFO, scrub_pii=True)
        self.assertIsInstance(brace_handler.formatter, SafeFormatter)
        sql_engine_logger.info("connect password=brace_dummy_pw")
        brace_out = brace_stream.getvalue()
        self.assertIn("INFO|100%|connect password=[REDACTED_SECRET]", brace_out)
        self.assertNotIn("brace_dummy_pw", brace_out)

        # get_logger() must wrap a pre-existing unformatted StreamHandler on a named logger
        custom_name = "pii_masking.test_existing_handler"
        custom_logger = logging.getLogger(custom_name)
        custom_logger.handlers.clear()
        custom_stream = io.StringIO()
        raw_handler = logging.StreamHandler(custom_stream)
        raw_handler.setFormatter(logging.Formatter("RAW|{message}", style="{"))
        custom_logger.addHandler(raw_handler)
        custom_logger.propagate = False
        try:
            safe_logger = get_logger(custom_name, level=logging.INFO, scrub_pii=True)
            self.assertIsInstance(raw_handler.formatter, SafeFormatter)
            safe_logger.info("leak token=existing_handler_tok")
            self.assertIn("[REDACTED_SECRET]", custom_stream.getvalue())
            self.assertNotIn("existing_handler_tok", custom_stream.getvalue())
        finally:
            custom_logger.handlers.clear()


class TestSecretScanner(unittest.TestCase):
    """Test suite for the secret scanning script (scripts/check_secrets.py)."""

    def test_clean_repository_scan_returns_zero(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        exit_code = scan_directory(repo_root)
        self.assertEqual(exit_code, 0)

    def test_scanner_catches_fake_aws_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            leak_file = tmp_path / "leak.py"
            leak_file.write_text("AWS_KEY = 'AKIA1234567890ABCDEF'\n", encoding="utf-8")
            findings = scan_file(leak_file, tmp_path)
            self.assertTrue(any(rule == "AWS Access Key" for _, rule, _ in findings))

    def test_scanner_catches_private_key_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            key_file = tmp_path / "server.py"
            key_file.write_text("-----BEGIN RSA PRIVATE KEY-----\nMIIE...\n-----END RSA PRIVATE KEY-----\n", encoding="utf-8")
            findings = scan_file(key_file, tmp_path)
            self.assertTrue(any(rule == "Private Key Block" for _, rule, _ in findings))

    def test_scanner_catches_forbidden_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            env_file = tmp_path / ".env"
            env_file.write_text("SECRET=real_secret_value\n", encoding="utf-8")
            exit_code = scan_directory(tmp_path)
            self.assertEqual(exit_code, 1)

    def test_pre_commit_hook_installer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            (tmp_path / ".git").mkdir()
            code = install_pre_commit_hook(tmp_path)
            self.assertEqual(code, 0)
            hook = tmp_path / ".git" / "hooks" / "pre-commit"
            self.assertTrue(hook.is_file())
            self.assertTrue(os.access(hook, os.X_OK))


class TestHygieneAndDocker(unittest.TestCase):
    """Verify .env.example, .dockerignore, and health check handler."""

    def test_env_example_keys_and_safety(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        env_example = repo_root / ".env.example"
        self.assertTrue(env_example.is_file(), ".env.example must exist")

        content = env_example.read_text(encoding="utf-8")
        self.assertIn("APP_ENV=", content)
        self.assertIn("SYSTEM_VERSION=", content)
        self.assertIn("JWT_SECRET_KEY=", content)
        self.assertIn("STORAGE_ROOT=", content)

        # Ensure no real AWS, Github or RSA secrets
        self.assertNotIn("AKIA", content)
        self.assertNotIn("ghp_", content)
        self.assertNotIn("BEGIN RSA PRIVATE KEY", content)

    def test_dockerignore_rules(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        dockerignore = repo_root / ".dockerignore"
        self.assertTrue(dockerignore.is_file(), ".dockerignore must exist")

        content = dockerignore.read_text(encoding="utf-8")
        self.assertIn(".git", content)
        self.assertIn("**/.env", content)
        self.assertIn("**/.env.*", content)
        self.assertIn("!**/.env.example", content)
        self.assertIn("**/*.key", content)
        self.assertIn("**/*.pem", content)
        self.assertIn(".venv", content)
        self.assertIn(".pytest_cache", content)
        self.assertNotIn("tuan*.md", content)


if __name__ == "__main__":
    unittest.main()
