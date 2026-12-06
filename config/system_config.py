"""System and Environment Configuration module for PII Detection & Redaction MVP.

Provides centralized, version-pinned settings with environment variable overrides
and security constraints aligned with OPS-01.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

SYSTEM_VERSION = "0.1.0"
API_VERSION = "v1"
PIPELINE_VERSION = "1.0.0"


def _parse_dotenv(path: Path) -> dict[str, str]:
    """Parse a simple .env file without external dependencies."""
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                result[k] = v
    except Exception:
        pass
    return result


@dataclass
class SystemConfig:
    """Central configuration for application runtime, security, and storage."""

    # Application & Versioning
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    system_version: str = SYSTEM_VERSION
    api_version: str = API_VERSION
    pipeline_version: str = PIPELINE_VERSION

    # Security & Authentication
    jwt_secret_key: str = "change-this-insecure-secret-key-for-local-dev-only-32bytes"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    allow_insecure_dev_jwt: bool = False

    # Database (PostgreSQL 16)
    database_url: str = ""

    # Storage Paths & Resource Isolation
    storage_root: Path = field(default_factory=lambda: Path("./storage/private"))
    temp_storage_dir: Path = field(default_factory=lambda: Path("./storage/temp"))
    checkpoints_dir: Path = field(default_factory=lambda: Path("./checkpoints"))

    # Processing Limits (OPS-01 & OPS-03 alignment)
    max_file_size_mb: int = 25
    max_pdf_pages: int = 100
    allowed_mime_types: List[str] = field(default_factory=lambda: ["application/pdf"])
    job_timeout_seconds: int = 300
    worker_concurrency: int = 2
    safe_logging: bool = True

    # Default Models & Hugging Face Hub
    default_ner_model: str = "spacy_vn_19_ner"
    default_ner_version: str = "1.0.0"
    hf_repo_id: str = "arcrek/pii-masking-vn-19"
    hf_revision: str = "main"

    # Internal ML Serving Layer
    ml_service_url: str = "http://ml-service:8001"
    ml_service_port: int = 8001
    ml_service_token: str = ""
    ml_max_concurrency: int = 2
    allow_rule_only_fallback: bool = False

    @classmethod
    def from_env(cls, env_dict: dict[str, str] | None = None) -> SystemConfig:
        """Instantiate configuration from environment variables, .env file, or custom dict."""
        if env_dict is not None:
            source = env_dict
        else:
            # Merge .env file if present, overridden by os.environ
            dotenv_path = Path(__file__).resolve().parent.parent / ".env"
            if not dotenv_path.is_file():
                dotenv_path = Path(".env")
            file_env = _parse_dotenv(dotenv_path)
            source = {**file_env, **os.environ}

        storage_root_str = source.get("STORAGE_ROOT", "./storage/private")
        temp_storage_str = source.get("TEMP_STORAGE_DIR", "./storage/temp")
        checkpoints_str = source.get("CHECKPOINTS_DIR", "./checkpoints")

        raw_port = source.get("APP_PORT", "8000")
        raw_token_expire = source.get("ACCESS_TOKEN_EXPIRE_MINUTES", "60")
        raw_max_size = source.get("MAX_FILE_SIZE_MB", "25")
        raw_max_pages = source.get("MAX_PDF_PAGES", "100")
        raw_timeout = source.get("JOB_TIMEOUT_SECONDS", "300")
        raw_concurrency = source.get("WORKER_CONCURRENCY", "2")
        raw_safe_logging = source.get("SAFE_LOGGING", "true").lower() in ("true", "1", "yes")
        raw_allow_insecure_dev_jwt = source.get("ALLOW_INSECURE_DEV_JWT", "false").strip().lower() in (
            "true",
            "1",
            "yes",
        )
        raw_ml_port = source.get("ML_SERVICE_PORT") or "8001"
        raw_ml_max_concurrency = source.get("ML_MAX_CONCURRENCY") or "2"
        raw_allow_rule_only_fallback = source.get("ALLOW_RULE_ONLY_FALLBACK", "false").lower() in (
            "true",
            "1",
            "yes",
        )

        return cls(
            app_env=source.get("APP_ENV", "development"),
            app_host=source.get("APP_HOST", "0.0.0.0"),
            app_port=int(raw_port),
            system_version=source.get("SYSTEM_VERSION", SYSTEM_VERSION),
            api_version=source.get("API_VERSION", API_VERSION),
            pipeline_version=source.get("PIPELINE_VERSION", PIPELINE_VERSION),
            jwt_secret_key=(
                source.get("JWT_SECRET_KEY")
                or "change-this-insecure-secret-key-for-local-dev-only-32bytes"
            ),
            jwt_algorithm=source.get("JWT_ALGORITHM", "HS256"),
            access_token_expire_minutes=int(raw_token_expire),
            allow_insecure_dev_jwt=raw_allow_insecure_dev_jwt,
            database_url=source.get("DATABASE_URL", ""),
            storage_root=Path(storage_root_str),
            temp_storage_dir=Path(temp_storage_str),
            checkpoints_dir=Path(checkpoints_str),
            max_file_size_mb=int(raw_max_size),
            max_pdf_pages=int(raw_max_pages),
            job_timeout_seconds=int(raw_timeout),
            worker_concurrency=int(raw_concurrency),
            safe_logging=raw_safe_logging,
            default_ner_model=source.get("DEFAULT_NER_MODEL") or "spacy_vn_19_ner",
            default_ner_version=source.get("DEFAULT_NER_VERSION") or "1.0.0",
            hf_repo_id=source.get("HF_REPO_ID") or "arcrek/pii-masking-vn-19",
            hf_revision=source.get("HF_REVISION") or "main",
            ml_service_url=source.get("ML_SERVICE_URL") or "http://ml-service:8001",
            ml_service_port=int(raw_ml_port),
            ml_service_token=source.get("ML_SERVICE_TOKEN", ""),
            ml_max_concurrency=int(raw_ml_max_concurrency),
            allow_rule_only_fallback=raw_allow_rule_only_fallback,
        )

    def _validate_jwt_secret(self, *, strict_jwt: bool) -> Optional[str]:
        """Validate JWT secret strength without ever echoing the raw secret."""
        env_normalized = self.app_env.strip().lower()
        is_prod_like = env_normalized in ("production", "staging")
        secret = self.jwt_secret_key
        if not secret or not secret.strip():
            return "JWT_SECRET_KEY must be configured and non-empty."
        lowered = secret.lower()
        has_whitespace = any(ch.isspace() for ch in secret)
        is_weak = (
            len(secret) < 32
            or has_whitespace
            or "change-this" in lowered
            or "placeholder" in lowered
        )
        if is_prod_like:
            if is_weak:
                return (
                    f"{env_normalized.capitalize()} requires a robust, non-default "
                    "JWT_SECRET_KEY of at least 32 characters without whitespace."
                )
            return None
        if strict_jwt and not self.allow_insecure_dev_jwt and is_weak:
            return (
                "JWT_SECRET_KEY must be a robust, non-default secret of at least 32 characters "
                "without whitespace (or explicitly set ALLOW_INSECURE_DEV_JWT=true for local development)."
            )
        return None

    def validate_security(
        self,
        *,
        strict_jwt: bool = False,
        check_jwt: bool = True,
    ) -> List[str]:
        """Validate security posture; returns list of sanitized violation messages."""
        violations: List[str] = []
        if check_jwt:
            jwt_violation = self._validate_jwt_secret(strict_jwt=strict_jwt)
            if jwt_violation is not None:
                violations.append(jwt_violation)
        if self.max_file_size_mb <= 0 or self.max_file_size_mb > 100:
            violations.append("MAX_FILE_SIZE_MB must be between 1 and 100 MB.")
        if self.max_pdf_pages <= 0 or self.max_pdf_pages > 500:
            violations.append("MAX_PDF_PAGES must be between 1 and 500 pages.")
        if self.ml_max_concurrency < 1:
            violations.append("ML_MAX_CONCURRENCY must be at least 1.")
        return violations

    def validate_startup_security(
        self,
        *,
        require_jwt: bool = True,
        require_ml_token: bool = False,
    ) -> None:
        """Fail closed at startup if required security configuration is invalid.

        Raises RuntimeError with a sanitized summary that never echoes raw secret values.
        """
        violations = self.validate_security(strict_jwt=require_jwt, check_jwt=require_jwt)
        if require_ml_token:
            token_err = self.validate_ml_service_token()
            if token_err is not None:
                violations.append(token_err)
        if violations:
            summary = "; ".join(violations)
            raise RuntimeError(f"Startup security validation failed: {summary}")

    def validate_ml_service_token(self) -> Optional[str]:
        """Validate internal ML service bearer token strength and presence."""
        token = self.ml_service_token.strip()
        if not token:
            return "ML_SERVICE_TOKEN must be configured and non-empty."
        if any(ch.isspace() for ch in token):
            return "ML_SERVICE_TOKEN must not contain whitespace or control characters."
        env_normalized = self.app_env.strip().lower()
        if env_normalized in ("production", "staging"):
            lowered = token.lower()
            if len(token) < 32 or "change-this" in lowered or "placeholder" in lowered:
                return (
                    f"{env_normalized.capitalize()} requires a robust, non-default "
                    "ML_SERVICE_TOKEN of at least 32 characters."
                )
        return None

    def ensure_directories(self) -> None:
        """Create necessary storage directories if they do not exist."""
        self.storage_root.mkdir(parents=True, exist_ok=True)
        self.temp_storage_dir.mkdir(parents=True, exist_ok=True)


# Global singleton instance
_CONFIG_INSTANCE: SystemConfig | None = None


def get_config(reload: bool = False) -> SystemConfig:
    """Retrieve global cached SystemConfig instance."""
    global _CONFIG_INSTANCE
    if _CONFIG_INSTANCE is None or reload:
        _CONFIG_INSTANCE = SystemConfig.from_env()
    return _CONFIG_INSTANCE


if __name__ == "__main__":
    cfg = get_config()
    print(f"System Version: {cfg.system_version}")
    print(f"API Version: {cfg.api_version}")
    print(f"Environment: {cfg.app_env}")
    print(f"Storage Root: {cfg.storage_root}")
    print("Configuration loaded successfully.")
