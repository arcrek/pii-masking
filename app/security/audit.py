"""PII-free audit trail persistence helper (BE-12)."""

from __future__ import annotations

import datetime
import uuid
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.db.models import AuditLogORM
from config.logger import scrub_log_text

_FORBIDDEN_METADATA_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "token",
        "access_token",
        "csrf_token",
        "cookie",
        "authorization",
        "secret",
        "raw_text",
        "pii",
        "original_filename",
        "filename",
    }
)


def _sanitize_audit_value(value: Any, *, depth: int = 0) -> Any:
    """Recursively strip secrets, raw PII, and disallowed keys from audit metadata."""
    if depth > 4:
        return "[TRUNCATED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return scrub_log_text(value, scrub_pii=True)[:500]
    if isinstance(value, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.strip().lower() in _FORBIDDEN_METADATA_KEYS:
                continue
            cleaned[key_str[:64]] = _sanitize_audit_value(v, depth=depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize_audit_value(item, depth=depth + 1) for item in value[:50]]
    return scrub_log_text(str(value), scrub_pii=True)[:500]


def record_audit_event(
    db: Session,
    *,
    action: str,
    resource_type: str,
    status: str,
    user_id: Optional[str] = None,
    resource_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
    commit: bool = True,
) -> AuditLogORM:
    """Persist a sanitized, PII-free audit event into `audit_logs`."""
    safe_metadata = _sanitize_audit_value(metadata) if metadata is not None else None
    entry = AuditLogORM(
        id=str(uuid.uuid4()),
        user_id=user_id,
        action=action[:64],
        resource_type=resource_type[:32],
        resource_id=resource_id[:36] if resource_id else None,
        status=status[:32],
        metadata_=safe_metadata,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    db.add(entry)
    if commit:
        db.commit()
    else:
        db.flush()
    return entry
