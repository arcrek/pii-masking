"""Safe Logging utility for PII Detection & Redaction MVP.

Ensures that logs never contain raw secrets, credentials, tokens, or unmasked sensitive PII,
fulfilling the OPS-01 acceptance criteria ("không ghi secret vào artifact/log").
"""
from __future__ import annotations

import logging
import re
import sys

DEFAULT_LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
DEFAULT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

MANAGED_GLOBAL_LOGGERS: tuple[str, ...] = (
    "uvicorn",
    "uvicorn.access",
    "uvicorn.error",
    "sqlalchemy",
    "sqlalchemy.engine",
    "sqlalchemy.engine.Engine",
    "httpx",
    "httpcore",
)

# Regex patterns for sensitive credentials and tokens
_SECRET_KEY_NAMES = (
    r"password|passwd|pwd|secret_key|secret|x-api-key|x_api_key|api-key|api_key|apikey|"
    r"access_token|refresh_token|auth_token|private_key|jwt_secret_key|ml_service_token|token"
)

SECRET_PATTERNS = [
    # Bearer tokens and full Authorization headers (HTTP line, bytes-tuple, and JSON/dict forms)
    (re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.+/=]{10,}", re.IGNORECASE), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"(Authorization:\s*)[^\r\n]+", re.IGNORECASE), r"\1[REDACTED_AUTH]"),
    (
        re.compile(
            r"(\(\s*b['\"]authorization['\"]\s*,\s*b\")((?:\\.|[^\"\\])+)(\"\s*\))",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_AUTH]\3",
    ),
    (
        re.compile(
            r"(\(\s*b['\"]authorization['\"]\s*,\s*b')((?:\\.|[^'\\])+)('\s*\))",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_AUTH]\3",
    ),
    (
        re.compile(r"(['\"]authorization['\"]\s*:\s*\")((?:\\.|[^\"\\])+)(\")", re.IGNORECASE),
        r"\1[REDACTED_AUTH]\3",
    ),
    (
        re.compile(r"(['\"]authorization['\"]\s*:\s*')((?:\\.|[^'\\])+)(')", re.IGNORECASE),
        r"\1[REDACTED_AUTH]\3",
    ),
    # Cookie and Set-Cookie headers (HTTP line, bytes-tuple, and JSON/dict forms)
    (re.compile(r"((?:Set-)?Cookie:\s*)[^\r\n]+", re.IGNORECASE), r"\1[REDACTED_COOKIE]"),
    (
        re.compile(
            r"(\(\s*b['\"](?:set-)?cookie['\"]\s*,\s*b\")((?:\\.|[^\"\\])+)(\"\s*\))",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_COOKIE]\3",
    ),
    (
        re.compile(
            r"(\(\s*b['\"](?:set-)?cookie['\"]\s*,\s*b')((?:\\.|[^'\\])+)('\s*\))",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_COOKIE]\3",
    ),
    (
        re.compile(r"(['\"](?:set-)?cookie['\"]\s*:\s*\")((?:\\.|[^\"\\])+)(\")", re.IGNORECASE),
        r"\1[REDACTED_COOKIE]\3",
    ),
    (
        re.compile(r"(['\"](?:set-)?cookie['\"]\s*:\s*')((?:\\.|[^'\\])+)(')", re.IGNORECASE),
        r"\1[REDACTED_COOKIE]\3",
    ),
    # Bytes-tuple API key headers (httpcore/httpx/ASGI style)
    (
        re.compile(
            r"(\(\s*b['\"](?:x-api-key|x_api_key|api-key|api_key)['\"]\s*,\s*b\")((?:\\.|[^\"\\])+)(\"\s*\))",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_SECRET]\3",
    ),
    (
        re.compile(
            r"(\(\s*b['\"](?:x-api-key|x_api_key|api-key|api_key)['\"]\s*,\s*b')((?:\\.|[^'\\])+)('\s*\))",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_SECRET]\3",
    ),
    # Database connection URLs with credentials (handles '@' in password, Unix-socket empty host, and empty-username Redis URLs)
    (
        re.compile(
            r"((?:postgres(?:ql)?(?:\+\w+)?|mysql(?:\+\w+)?|redis|rediss|mongodb(?:\+srv)?)://[^/\s:@]*:)([^\s/]+)(@[^\s/@]*)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_DB_PASS]\3",
    ),
    # Querystring credential parameters in URLs (e.g., DATABASE_URL=...&pass=...)
    (
        re.compile(
            r"([?&](?:password|passwd|pwd|pass|secret|token|api_key|apikey|key|auth|credential|sslpassword)=)(?!\[REDACTED_[A-Z_]+\])[^&\s'\"]+",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_SECRET]",
    ),
    # Hugging Face tokens
    (re.compile(r"\bhf_[A-Za-z0-9]{20,}\b"), "[REDACTED_HF_TOKEN]"),
    # JWT tokens (negative lookbehind prevents O(n^2) backtracking on repeated 'eyJ')
    (
        re.compile(r"(?<![A-Za-z0-9_\-])eyJ[A-Za-z0-9_\-]+=*\.[A-Za-z0-9_\-]+=*(?:\.[A-Za-z0-9_\-+/=]*)?"),
        "[REDACTED_JWT]",
    ),
    # Private Key blocks (PKCS#8, RSA/EC/OPENSSH, encrypted PEM headers; prevents O(n^2) on unmatched BEGIN)
    (
        re.compile(
            r"-----BEGIN (?:[A-Z0-9]{1,24} ){0,4}PRIVATE KEY-----(?:(?!-----BEGIN )[\s\S])+?-----END (?:[A-Z0-9]{1,24} ){0,4}PRIVATE KEY-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    # Double-quoted API keys, secrets, tokens, and passwords (handles escaped quotes)
    (
        re.compile(
            rf"((?:{_SECRET_KEY_NAMES})['\"]?\s*[:=]\s*\")((?:\\.|[^\"\\])+)(\")",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_SECRET]\3",
    ),
    # Single-quoted API keys, secrets, tokens, and passwords (handles escaped quotes)
    (
        re.compile(
            rf"((?:{_SECRET_KEY_NAMES})['\"]?\s*[:=]\s*')((?:\\.|[^'\\])+)(')",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_SECRET]\3",
    ),
    # Unquoted API keys, secrets, tokens, and passwords
    (
        re.compile(
            rf"((?:{_SECRET_KEY_NAMES})\s*[:=]\s*)(?!\[REDACTED_[A-Z_]+\])[^\s,;'\"&]+",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_SECRET]",
    ),
]

# Sensitive PII patterns to sanitize from application logs
PII_LOG_PATTERNS = [
    # Credit Card Numbers (13-19 digits)
    (re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b"), "[REDACTED_CARD]"),
    # Vietnamese Citizen ID (CCCD - 12 digits)
    (re.compile(r"\b\d{12}\b"), "[REDACTED_CCCD]"),
    # US SSN / ITIN (XXX-XX-XXXX, including 9XX-XX-XXXX ITIN)
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_US_TIN]"),
    # US Passport numbers in passport context (bounded whitespace to prevent ReDoS; supports JSON/quoted)
    (
        re.compile(
            r"(\b(?:us[ \t]+)?passport(?:[ \t]+(?:no\.?|number|#))?['\"]?[ \t]{0,2}(?:[:=#][ \t]{0,4})?['\"]?)(?=[A-Z0-9]*\d)[A-Z0-9]{6,9}\b",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_PASSPORT]",
    ),
    # Email addresses (negative lookbehind prevents O(n^2) backtracking on repeated dot-separated tokens)
    (
        re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    # Vietnamese Mobile Phone numbers (10 digits starting with 03, 05, 07, 08, 09 or +84)
    (
        re.compile(r"(?<![\w+])(?:\+84|0)(?:3[2-9]|5[689]|7[06-9]|8[1-9]|9[0-9])\d{7}\b"),
        "[REDACTED_PHONE]",
    ),
]


def scrub_log_text(text: str, *, scrub_pii: bool = True) -> str:
    """Scrub secrets and optionally high-risk PII from a log string."""
    sanitized = text

    for pattern, replacement in SECRET_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)

    if scrub_pii:
        for pattern, replacement in PII_LOG_PATTERNS:
            sanitized = pattern.sub(replacement, sanitized)

    return sanitized


class SafeFormatter(logging.Formatter):
    """Custom logging formatter that scrubs secrets and raw PII before writing."""

    def __init__(
        self,
        fmt: str | None = None,
        datefmt: str | None = None,
        scrub_pii: bool = True,
        base_formatter: logging.Formatter | None = None,
    ) -> None:
        super().__init__(fmt, datefmt)
        self.scrub_pii = scrub_pii
        self._base_formatter = base_formatter

    def format(self, record: logging.LogRecord) -> str:
        if self._base_formatter is not None:
            original = self._base_formatter.format(record)
        else:
            original = super().format(record)
        return scrub_log_text(original, scrub_pii=self.scrub_pii)


def _wrap_handler_formatter(handler: logging.Handler, *, scrub_pii: bool) -> None:
    """Ensure a logging handler formats records through SafeFormatter without double-wrapping."""
    existing = handler.formatter
    if isinstance(existing, SafeFormatter):
        existing.scrub_pii = scrub_pii
        return

    if existing is not None:
        handler.setFormatter(
            SafeFormatter(
                fmt=None,
                datefmt=None,
                scrub_pii=scrub_pii,
                base_formatter=existing,
            )
        )
    else:
        handler.setFormatter(
            SafeFormatter(
                fmt=DEFAULT_LOG_FORMAT,
                datefmt=DEFAULT_DATE_FORMAT,
                scrub_pii=scrub_pii,
            )
        )


def configure_global_logging(level: int = logging.INFO, scrub_pii: bool = True) -> None:
    """Configure root and managed third-party loggers with SafeFormatter idempotently.

    - Attaches a single SafeFormatter StreamHandler to root when root has no handlers.
    - Wraps/replaces formatters on all existing root and managed third-party handlers.
    - Ensures handlerless managed third-party loggers propagate cleanly to root without duplicates.
    """
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if not root_logger.handlers:
        root_handler = logging.StreamHandler(sys.stdout)
        root_handler.setLevel(level)
        root_handler.setFormatter(
            SafeFormatter(
                fmt=DEFAULT_LOG_FORMAT,
                datefmt=DEFAULT_DATE_FORMAT,
                scrub_pii=scrub_pii,
            )
        )
        setattr(root_handler, "_pii_safe_global_handler", True)
        root_logger.addHandler(root_handler)
    else:
        for existing_handler in root_logger.handlers:
            _wrap_handler_formatter(existing_handler, scrub_pii=scrub_pii)
            if getattr(existing_handler, "_pii_safe_global_handler", False):
                existing_handler.setLevel(level)

    for logger_name in MANAGED_GLOBAL_LOGGERS:
        managed_logger = logging.getLogger(logger_name)
        if managed_logger.handlers:
            for managed_handler in managed_logger.handlers:
                _wrap_handler_formatter(managed_handler, scrub_pii=scrub_pii)
        else:
            managed_logger.propagate = True


def get_logger(name: str = "pii_masking", level: int = logging.INFO, scrub_pii: bool = True) -> logging.Logger:
    """Create or retrieve a safe logger equipped with SafeFormatter."""
    logger = logging.getLogger(name)
    logger.setLevel(level)

    for existing_handler in logger.handlers:
        _wrap_handler_formatter(existing_handler, scrub_pii=scrub_pii)

    if not any(isinstance(h, logging.StreamHandler) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(level)
        formatter = SafeFormatter(
            fmt=DEFAULT_LOG_FORMAT,
            datefmt=DEFAULT_DATE_FORMAT,
            scrub_pii=scrub_pii,
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.propagate = False

    return logger
