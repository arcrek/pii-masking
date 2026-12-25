"""Database-backed authentication, rate limiting, and revocable session services (BE-01, BE-02)."""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import threading
import time
import uuid
from typing import Any, Iterable, NamedTuple, Optional, Tuple, cast

import jwt
from fastapi import Request
from sqlalchemy import CursorResult, and_, case, delete, or_, select, update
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


def _dialect_timestamp(db: Session, dt: datetime.datetime) -> datetime.datetime:
    """Adapt UTC datetime to naive UTC for SQLite comparisons and aware UTC for PostgreSQL."""
    utc_dt = (
        dt.astimezone(datetime.timezone.utc)
        if dt.tzinfo
        else dt.replace(tzinfo=datetime.timezone.utc)
    )
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "sqlite":
        return utc_dt.replace(tzinfo=None)
    return utc_dt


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


class RateLimitReservation(NamedTuple):
    """Result of an atomic login rate-limit pre-reservation across IP and (username, IP) buckets."""

    blocked: bool
    attempts: int
    retry_after: Optional[int]
    triggered_lockout: bool = False


class DbLoginRateLimiter:
    """Atomic DB-backed login rate limiter enforcing both per-IP and per-(username, IP) budgets.

    Uses PostgreSQL `INSERT ... ON CONFLICT DO UPDATE ... WHERE (not locked) RETURNING`
    for lock-free atomic pre-reservation immune to microsecond timestamp collisions, and
    a serialized retry loop on SQLite. Periodically prunes expired rows in bounded batches.
    """

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window_seconds: int = 300,
        lockout_seconds: int = 900,
        ip_max_attempts: int = 20,
        ip_window_seconds: int = 300,
        ip_lockout_seconds: int = 900,
        prune_batch_size: int = 500,
        prune_interval_seconds: int = 60,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.lockout_seconds = lockout_seconds
        self.ip_max_attempts = ip_max_attempts
        self.ip_window_seconds = ip_window_seconds
        self.ip_lockout_seconds = ip_lockout_seconds
        self.prune_batch_size = max(1, prune_batch_size)
        self.prune_interval_seconds = max(0, prune_interval_seconds)
        self._sqlite_lock = threading.Lock()
        self._prune_lock = threading.Lock()
        self._last_prune_monotonic: float = 0.0

    @staticmethod
    def _make_key(username: str, client_ip: str) -> str:
        raw = f"{username.strip().lower()}::{client_ip.strip()}".encode("utf-8")
        return "u:" + hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _make_ip_key(client_ip: str) -> str:
        raw = client_ip.strip().encode("utf-8")
        return "ip:" + hashlib.sha256(raw).hexdigest()

    def prune_expired(
        self,
        db: Session,
        *,
        now: Optional[datetime.datetime] = None,
        limit: Optional[int] = None,
    ) -> int:
        """Delete a bounded batch of expired `login_rate_limits` rows."""
        ref_now = _ensure_utc(now) or _utc_now()
        max_window = max(self.window_seconds, self.ip_window_seconds)
        cutoff = ref_now - datetime.timedelta(seconds=max_window)
        now_sql = _dialect_timestamp(db, ref_now)
        cutoff_sql = _dialect_timestamp(db, cutoff)
        batch_limit = max(1, limit if limit is not None else self.prune_batch_size)

        expired_keys_subq = (
            select(LoginRateLimitORM.key)
            .where(
                or_(
                    and_(
                        LoginRateLimitORM.locked_until.is_not(None),
                        LoginRateLimitORM.locked_until <= now_sql,
                    ),
                    and_(
                        LoginRateLimitORM.locked_until.is_(None),
                        LoginRateLimitORM.last_attempt_at.is_not(None),
                        LoginRateLimitORM.last_attempt_at < cutoff_sql,
                    ),
                )
            )
            .limit(batch_limit)
        )
        bind = db.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""
        stmt = delete(LoginRateLimitORM).where(LoginRateLimitORM.key.in_(expired_keys_subq))
        if dialect_name == "sqlite":
            with self._sqlite_lock:
                res = cast(CursorResult[Any], db.execute(stmt))
                db.commit()
        else:
            res = cast(CursorResult[Any], db.execute(stmt))
            db.commit()
        return int(res.rowcount or 0)

    def _maybe_prune_expired(self, db: Session, now: datetime.datetime) -> None:
        mono = time.monotonic()
        with self._prune_lock:
            if (mono - self._last_prune_monotonic) < self.prune_interval_seconds:
                return
            self._last_prune_monotonic = mono
        try:
            self.prune_expired(db, now=now)
        except Exception:
            db.rollback()

    def _reserve_key(
        self,
        db: Session,
        *,
        key: str,
        max_attempts: int,
        window_seconds: int,
        lockout_seconds: int,
        now: datetime.datetime,
    ) -> Tuple[bool, int, Optional[int]]:
        window_cutoff = now - datetime.timedelta(seconds=window_seconds)
        next_locked_until = now + datetime.timedelta(seconds=lockout_seconds)
        reset_locked_until = next_locked_until if max_attempts <= 1 else None

        bind = db.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""

        if dialect_name == "postgresql":
            not_currently_locked = (
                LoginRateLimitORM.locked_until.is_(None)
                | (LoginRateLimitORM.locked_until <= now)
            )
            should_reset = (
                LoginRateLimitORM.locked_until.is_not(None)
                & (LoginRateLimitORM.locked_until <= now)
            ) | (
                LoginRateLimitORM.last_attempt_at.is_not(None)
                & (LoginRateLimitORM.last_attempt_at < window_cutoff)
            )
            next_attempts = case(
                (should_reset, 1),
                else_=LoginRateLimitORM.attempts + 1,
            )
            computed_locked_until = case(
                (should_reset, reset_locked_until),
                (LoginRateLimitORM.attempts + 1 >= max_attempts, next_locked_until),
                else_=None,
            )
            for _ in range(2):
                stmt = (
                    pg_insert(LoginRateLimitORM)
                    .values(
                        key=key,
                        attempts=1,
                        locked_until=reset_locked_until,
                        last_attempt_at=now,
                    )
                    .on_conflict_do_update(
                        index_elements=[LoginRateLimitORM.key],
                        set_={
                            "attempts": next_attempts,
                            "locked_until": computed_locked_until,
                            "last_attempt_at": now,
                        },
                        where=not_currently_locked,
                    )
                    .returning(LoginRateLimitORM.attempts)
                )
                reserved = db.execute(stmt).one_or_none()
                db.commit()
                if reserved is not None:
                    return False, int(reserved[0]), None

                # Row existed and failed the `not_currently_locked` predicate -> inspect remaining lockout
                existing = db.get(LoginRateLimitORM, key)
                if existing is not None:
                    existing_locked = _ensure_utc(existing.locked_until)
                    if existing_locked is not None and existing_locked > now:
                        remaining = max(1, int((existing_locked - now).total_seconds()))
                        return True, int(existing.attempts), remaining
                # Lock expired or row was pruned between statements; retry once
            return True, max_attempts, lockout_seconds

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
                            locked_until=reset_locked_until,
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
                    and (now - last_attempt).total_seconds() > window_seconds
                )
                if lockout_elapsed or window_elapsed:
                    record.attempts = 1
                    record.locked_until = reset_locked_until
                    record.last_attempt_at = now
                    db.commit()
                    return False, 1, None

                record.attempts += 1
                record.last_attempt_at = now
                if record.attempts >= max_attempts:
                    record.locked_until = next_locked_until
                db.commit()
                return False, record.attempts, None

            return True, max_attempts, lockout_seconds

    def reserve_attempt(
        self,
        db: Session,
        username: str,
        client_ip: str,
    ) -> RateLimitReservation:
        """Atomically enforce per-IP and per-(username, IP) rate-limit budgets before verification.

        Returns:
            RateLimitReservation(blocked, attempts, retry_after, triggered_lockout)
            - Checks per-IP budget first so username-rotation sprays from a single IP cannot
              create unbounded rows or trigger Argon2id dummy verification once capped.
            - Then reserves the per-(username, IP) slot.
            - `triggered_lockout` is True when this attempt reached either the per-IP or
              per-(username, IP) lockout threshold (or was already blocked).
        """
        now = _utc_now()
        self._maybe_prune_expired(db, now)

        ip_key = self._make_ip_key(client_ip)
        ip_locked, ip_attempts, ip_retry_after = self._reserve_key(
            db,
            key=ip_key,
            max_attempts=self.ip_max_attempts,
            window_seconds=self.ip_window_seconds,
            lockout_seconds=self.ip_lockout_seconds,
            now=now,
        )
        if ip_locked:
            return RateLimitReservation(
                blocked=True,
                attempts=ip_attempts,
                retry_after=ip_retry_after,
                triggered_lockout=True,
            )

        user_key = self._make_key(username, client_ip)
        user_locked, user_attempts, user_retry_after = self._reserve_key(
            db,
            key=user_key,
            max_attempts=self.max_attempts,
            window_seconds=self.window_seconds,
            lockout_seconds=self.lockout_seconds,
            now=now,
        )
        if user_locked:
            return RateLimitReservation(
                blocked=True,
                attempts=user_attempts,
                retry_after=user_retry_after,
                triggered_lockout=True,
            )

        triggered_lockout = (
            ip_attempts >= self.ip_max_attempts or user_attempts >= self.max_attempts
        )
        return RateLimitReservation(
            blocked=False,
            attempts=user_attempts,
            retry_after=None,
            triggered_lockout=triggered_lockout,
        )

    def record_success(self, db: Session, username: str, client_ip: str) -> None:
        """Clear per-(username, IP) failure tracking and atomically refund 1 IP attempt slot.

        Reachable only after `reserve_attempt()` reserved 1 slot on an unlocked IP.
        Decrements `attempts` first in a single atomic UPDATE (clearing `locked_until`
        whenever `attempts - 1 < ip_max_attempts` so a valid login on the boundary
        attempt never locks out a shared-NAT IP, and eliminating PostgreSQL READ COMMITTED
        concurrent refund drops), then deletes rows whose counter reached 0.
        """
        user_key = self._make_key(username, client_ip)
        ip_key = self._make_ip_key(client_ip)

        def _apply_success() -> None:
            db.execute(delete(LoginRateLimitORM).where(LoginRateLimitORM.key == user_key))
            db.execute(
                update(LoginRateLimitORM)
                .where(
                    LoginRateLimitORM.key == ip_key,
                    LoginRateLimitORM.attempts > 0,
                )
                .values(
                    attempts=LoginRateLimitORM.attempts - 1,
                    locked_until=case(
                        (
                            LoginRateLimitORM.attempts - 1 < self.ip_max_attempts,
                            None,
                        ),
                        else_=LoginRateLimitORM.locked_until,
                    ),
                )
            )
            db.execute(
                delete(LoginRateLimitORM).where(
                    LoginRateLimitORM.key == ip_key,
                    LoginRateLimitORM.attempts <= 0,
                )
            )
            db.commit()

        bind = db.get_bind()
        if bind is not None and bind.dialect.name == "sqlite":
            with self._sqlite_lock:
                _apply_success()
        else:
            _apply_success()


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
