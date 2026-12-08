"""Database-backed authentication, rate limiting, and revocable session services (BE-01, BE-02)."""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import threading
import uuid
from typing import Any, Iterable, Optional, Tuple, cast

import jwt
from fastapi import Request
from sqlalchemy import CursorResult, case, delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import LoginRateLimitORM, SessionORM, UserORM
from app.security.auth import hash_password, verify_password
from app.security.errors import ApiException
from config.system_config import SystemConfig

# Precomputed valid Argon2id/bcrypt dummy hash so missing-user login performs constant-work verification
_DUMMY_PASSWORD_HASH: Optional[str] = None


def _get_dummy_password_hash() -> str:
    global _DUMMY_PASSWORD_HASH
    if _DUMMY_PASSWORD_HASH is None:
        _DUMMY_PASSWORD_HASH = hash_password("dummy-timing-equalizer-not-a-real-secret")
    return _DUMMY_PASSWORD_HASH


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _ensure_utc(dt: Optional[datetime.datetime]) -> Optional[datetime.datetime]:
    """Normalize naive SQLite datetimes and timezone-aware PostgreSQL datetimes to UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def is_trusted_proxy(ip_str: str, trusted_cidrs: Iterable[str]) -> bool:
    """Return True when ip_str falls inside any configured trusted proxy CIDR."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    for raw_cidr in trusted_cidrs:
        try:
            network = ipaddress.ip_network(raw_cidr.strip(), strict=False)
        except ValueError:
            continue
        if ip_obj in network:
            return True
    return False


_is_trusted_proxy = is_trusted_proxy


def extract_client_ip(request: Request, trusted_proxy_cidrs: Iterable[str] = ()) -> str:
    """Resolve canonical client IP honoring X-Forwarded-For only from trusted proxy CIDRs."""
    peer_host = request.client.host if request.client and request.client.host else "127.0.0.1"
    cidrs = tuple(trusted_proxy_cidrs)
    if not cidrs or not _is_trusted_proxy(peer_host, cidrs):
        try:
            return str(ipaddress.ip_address(peer_host))[:45]
        except ValueError:
            return peer_host[:45]

    xff_values = request.headers.getlist("x-forwarded-for")
    xff = ",".join(xff_values)
    if not xff:
        return peer_host[:45]

    hops = [part.strip() for part in xff.split(",") if part.strip()]
    # Walk right-to-left skipping trusted proxies; pick the first untrusted client hop
    parsed_hops: list[str] = []
    for hop in reversed(hops):
        try:
            ip_obj = ipaddress.ip_address(hop)
        except ValueError:
            return peer_host[:45]
        canonical = str(ip_obj)[:45]
        parsed_hops.append(canonical)
        if not _is_trusted_proxy(canonical, cidrs):
            return canonical
    return parsed_hops[-1] if parsed_hops else peer_host[:45]


class DbLoginRateLimiter:
    """Atomic DB-backed login rate limiter keyed by SHA-256(username::client_ip).

    Uses PostgreSQL `INSERT ... ON CONFLICT DO UPDATE` for lock-free atomic
    pre-reservation on PostgreSQL, and a serialized retry loop on SQLite so
    concurrent bursts cannot cause TOCTOU bypasses, lost updates, or PK 500s.
    """

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window_seconds: int = 300,
        lockout_seconds: int = 900,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.lockout_seconds = lockout_seconds
        self._sqlite_lock = threading.Lock()

    @staticmethod
    def _make_key(username: str, client_ip: str) -> str:
        raw = f"{username.strip().lower()}::{client_ip.strip()}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def is_locked(self, db: Session, username: str, client_ip: str) -> Tuple[bool, Optional[int]]:
        """Check whether (username, client_ip) is currently locked out."""
        key = self._make_key(username, client_ip)
        now = _utc_now()
        record = db.get(LoginRateLimitORM, key)
        if record is None:
            return False, None

        locked_until = _ensure_utc(record.locked_until)
        if locked_until is not None and locked_until > now:
            remaining = int((locked_until - now).total_seconds())
            return True, max(1, remaining)

        last_attempt = _ensure_utc(record.last_attempt_at)
        if last_attempt is not None and (now - last_attempt).total_seconds() > self.window_seconds:
            db.execute(delete(LoginRateLimitORM).where(LoginRateLimitORM.key == key))
            db.commit()
            return False, None

        return False, None

    def reserve_attempt(
        self,
        db: Session,
        username: str,
        client_ip: str,
    ) -> Tuple[bool, int, Optional[int]]:
        """Atomically check lockout and reserve an attempt slot before password verification.

        Returns:
            (blocked_before_verify, attempt_count, retry_after_seconds)
            - If already locked: returns (True, attempts, remaining_seconds) without incrementing.
            - Otherwise atomically increments attempts (setting `locked_until` when reaching
              `max_attempts` so subsequent concurrent requests are blocked immediately) and
              returns (False, new_attempts, None).
        """
        key = self._make_key(username, client_ip)
        now = _utc_now()
        window_cutoff = now - datetime.timedelta(seconds=self.window_seconds)
        next_locked_until = now + datetime.timedelta(seconds=self.lockout_seconds)

        bind = db.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""

        if dialect_name == "postgresql":
            is_currently_locked = (LoginRateLimitORM.locked_until.is_not(None)) & (
                LoginRateLimitORM.locked_until > now
            )
            should_reset = (
                LoginRateLimitORM.locked_until.is_not(None)
                & (LoginRateLimitORM.locked_until <= now)
            ) | (
                LoginRateLimitORM.last_attempt_at.is_not(None)
                & (LoginRateLimitORM.last_attempt_at < window_cutoff)
            )
            next_attempts = case(
                (is_currently_locked, LoginRateLimitORM.attempts),
                (should_reset, 1),
                else_=LoginRateLimitORM.attempts + 1,
            )
            computed_locked_until = case(
                (is_currently_locked, LoginRateLimitORM.locked_until),
                (should_reset, None),
                (LoginRateLimitORM.attempts + 1 >= self.max_attempts, next_locked_until),
                else_=None,
            )
            stmt = (
                pg_insert(LoginRateLimitORM)
                .values(
                    key=key,
                    attempts=1,
                    locked_until=next_locked_until if self.max_attempts <= 1 else None,
                    last_attempt_at=now,
                )
                .on_conflict_do_update(
                    index_elements=[LoginRateLimitORM.key],
                    set_={
                        "attempts": next_attempts,
                        "locked_until": computed_locked_until,
                        "last_attempt_at": case(
                            (is_currently_locked, LoginRateLimitORM.last_attempt_at),
                            else_=now,
                        ),
                    },
                )
                .returning(
                    LoginRateLimitORM.attempts,
                    LoginRateLimitORM.locked_until,
                    LoginRateLimitORM.last_attempt_at,
                )
            )
            attempts_val, locked_until_raw, last_attempt_raw = db.execute(stmt).one()
            db.commit()
            locked_until = _ensure_utc(locked_until_raw)
            last_attempt = _ensure_utc(last_attempt_raw)
            if locked_until is not None and locked_until > now and last_attempt != now:
                remaining = max(1, int((locked_until - now).total_seconds()))
                return True, int(attempts_val), remaining
            return False, int(attempts_val), None

        # SQLite / generic fallback: serialize in-process and retry on PK race
        with self._sqlite_lock:
            for _ in range(3):
                db.expire_all()
                record = db.get(LoginRateLimitORM, key)
                if record is None:
                    db.add(
                        LoginRateLimitORM(
                            key=key,
                            attempts=1,
                            locked_until=next_locked_until if self.max_attempts <= 1 else None,
                            last_attempt_at=now,
                        )
                    )
                    try:
                        db.commit()
                        return False, 1, None
                    except IntegrityError:
                        db.rollback()
                        continue

                locked_until = _ensure_utc(record.locked_until)
                if locked_until is not None and locked_until > now:
                    remaining = max(1, int((locked_until - now).total_seconds()))
                    return True, record.attempts, remaining

                last_attempt = _ensure_utc(record.last_attempt_at)
                lockout_elapsed = locked_until is not None and locked_until <= now
                window_elapsed = (
                    last_attempt is not None
                    and (now - last_attempt).total_seconds() > self.window_seconds
                )
                if lockout_elapsed or window_elapsed:
                    record.attempts = 1
                    record.locked_until = next_locked_until if self.max_attempts <= 1 else None
                    record.last_attempt_at = now
                    db.commit()
                    return False, 1, None

                record.attempts += 1
                record.last_attempt_at = now
                if record.attempts >= self.max_attempts:
                    record.locked_until = next_locked_until
                db.commit()
                return False, record.attempts, None

            return True, self.max_attempts, self.lockout_seconds

    def record_failure(self, db: Session, username: str, client_ip: str) -> Tuple[bool, int]:
        """Record a failed login attempt atomically (legacy helper delegating to reserve_attempt)."""
        blocked, attempts, _ = self.reserve_attempt(db, username, client_ip)
        return blocked or attempts >= self.max_attempts, attempts

    def record_success(self, db: Session, username: str, client_ip: str) -> None:
        """Clear failed-attempt tracking after successful authentication without StaleDataError."""
        key = self._make_key(username, client_ip)
        db.execute(delete(LoginRateLimitORM).where(LoginRateLimitORM.key == key))
        db.commit()


class DbSessionService:
    """Issues JWTs backed by server-side revocable `sessions` rows in PostgreSQL."""

    def __init__(self, config: SystemConfig) -> None:
        self.config = config
        self.secret_key = config.jwt_secret_key
        self.algorithm = config.jwt_algorithm
        self.expire_minutes = config.access_token_expire_minutes

    def verify_user_credentials(self, db: Session, username: str, plain_password: str) -> Optional[UserORM]:
        """Verify username/password with constant-work dummy verification when user is absent."""
        normalized = username.strip()
        user = db.execute(select(UserORM).where(UserORM.username == normalized)).scalar_one_or_none()
        if user is None or not user.is_active:
            verify_password(plain_password, _get_dummy_password_hash())
            return None
        if not verify_password(plain_password, user.password_hash):
            return None
        return user

    def create_session(
        self,
        db: Session,
        *,
        user: UserORM,
        ip_address: str,
        user_agent: str = "",
    ) -> Tuple[str, SessionORM, int]:
        """Issue signed JWT and persist an active revocable SessionORM row."""
        now = _utc_now()
        expires_in = self.expire_minutes * 60
        expires_at = now + datetime.timedelta(seconds=expires_in)
        jti = str(uuid.uuid4())
        session_id = str(uuid.uuid4())

        payload = {
            "sub": user.id,
            "username": user.username,
            "role": user.role,
            "jti": jti,
            "iat": int(now.timestamp()),
            "exp": int(expires_at.timestamp()),
        }
        token = jwt.encode(payload, self.secret_key, algorithm=self.algorithm)

        session_row = SessionORM(
            id=session_id,
            user_id=user.id,
            token_jti=jti,
            ip_address=ip_address[:45],
            user_agent=user_agent[:512] if user_agent else None,
            is_revoked=False,
            expires_at=expires_at,
            created_at=now,
        )
        db.add(session_row)
        db.commit()
        return token, session_row, expires_in

    def authenticate_token(self, db: Session, token: str) -> Tuple[UserORM, SessionORM]:
        """Decode JWT and verify active, non-revoked, unexpired DB session and active user."""
        try:
            payload = jwt.decode(
                token,
                self.secret_key,
                algorithms=[self.algorithm],
                options={"require": ["exp", "sub", "jti"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise ApiException(
                status_code=401,
                error_code="TOKEN_EXPIRED",
                message="Session has expired. Please sign in again.",
            ) from exc
        except jwt.InvalidTokenError as exc:
            raise ApiException(
                status_code=401,
                error_code="INVALID_TOKEN",
                message="Invalid authentication credentials.",
            ) from exc

        jti = payload.get("jti")
        sub = payload.get("sub")
        if not isinstance(jti, str) or not isinstance(sub, str):
            raise ApiException(
                status_code=401,
                error_code="INVALID_TOKEN",
                message="Invalid authentication credentials.",
            )

        session_row = db.execute(
            select(SessionORM).where(SessionORM.token_jti == jti)
        ).scalar_one_or_none()
        if session_row is None or session_row.is_revoked or session_row.user_id != sub:
            raise ApiException(
                status_code=401,
                error_code="SESSION_REVOKED",
                message="Session is no longer valid. Please sign in again.",
            )

        expires_at = _ensure_utc(session_row.expires_at)
        if expires_at is None or expires_at <= _utc_now():
            raise ApiException(
                status_code=401,
                error_code="TOKEN_EXPIRED",
                message="Session has expired. Please sign in again.",
            )

        user = db.get(UserORM, sub)
        if user is None or not user.is_active:
            raise ApiException(
                status_code=401,
                error_code="USER_INACTIVE",
                message="Account is disabled or no longer exists.",
            )

        return user, session_row

    def revoke_session(self, db: Session, token_jti: str) -> bool:
        """Mark a session row revoked server-side."""
        result = cast(
            CursorResult[Any],
            db.execute(
                update(SessionORM)
                .where(SessionORM.token_jti == token_jti, SessionORM.is_revoked.is_(False))
                .values(is_revoked=True)
            ),
        )
        db.commit()
        return bool(result.rowcount)

    def revoke_user_sessions(self, db: Session, user_id: str) -> int:
        """Revoke all active sessions belonging to a user."""
        result = cast(
            CursorResult[Any],
            db.execute(
                update(SessionORM)
                .where(SessionORM.user_id == user_id, SessionORM.is_revoked.is_(False))
                .values(is_revoked=True)
            ),
        )
        db.commit()
        return int(result.rowcount or 0)
