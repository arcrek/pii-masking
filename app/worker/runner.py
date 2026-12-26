"""Background worker runner, SKIP LOCKED job queue, lease management, and intake promotion (OPS-03*).

Architecture invariants:
- Never imports PyMuPDF (`fitz`) in the parent worker process; untrusted PDFs are always
  validated and processed inside isolated short-lived subprocesses via `app.worker.sandbox`.
- Claims jobs from PostgreSQL using `SELECT ... FOR UPDATE SKIP LOCKED` with conditional
  compare-and-swap (CAS) `UPDATE` so SQLite test runs and multi-worker deployments can
  never double-claim or double-reap a job.
- Every heartbeat (`renew_lease`), promotion, rejection, requeue, cancellation, and terminal
  state transition acquires write locks FIRST (`FOR UPDATE` on PostgreSQL in canonical
  `documents` -> `jobs` order; `BEGIN IMMEDIATE` on SQLite), captures a fresh UTC
  timestamp STRICTLY AFTER lock acquisition, and executes a conditional CAS `UPDATE jobs
  ... WHERE id = :id AND attempt = :expected_attempt AND status = 'RUNNING' AND
  lease_expires_at > :now` (`rowcount == 1`) BEFORE mutating documents or touching disk.
- Cleanly distinguishes document tombstones (`deleted_at IS NOT NULL`) from lease loss /
  superseding retries: quarantine cleanup is permitted ONLY after THIS attempt commits an
  authorized cancellation/rejection/promotion (`rowcount == 1`), serialized by a per-doc
  `fcntl.flock` lockfile and `(st_dev, st_ino)` identity verification.
"""

from __future__ import annotations

import datetime
import errno
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import signal
import stat
import sys
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Literal, Mapping, Optional, Tuple, cast

from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import DocumentORM, JobORM
from app.db.session import create_db_engine, create_session_factory
from app.security.audit import record_audit_event
from app.services.common import lock_document_row
from app.storage.local_store import LocalDocumentStore
from app.worker.sandbox import (
    SandboxCancelledError,
    SandboxExecutionError,
    SandboxMemoryLimitError,
    SandboxTimeoutError,
    SubprocessSandboxError,
    job_staging_dir,
    run_isolated_subprocess,
)
from config.logger import configure_global_logging, get_logger, scrub_log_text
from config.system_config import SystemConfig, get_config

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_COPY_CHUNK_BYTES = 64 * 1024
_MAX_CLAIM_CAS_ATTEMPTS = 64
_INTAKE_REJECTION_CODES = frozenset(
    {
        "PDF_ENCRYPTED",
        "PDF_CORRUPTED",
        "PDF_LIMIT_EXCEEDED",
        "PDF_BOMB_DETECTED",
        "QUARANTINE_CHECKSUM_MISMATCH",
    }
)

AttemptState = Literal["ACTIVE", "TOMBSTONED", "LEASE_LOST"]


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _ensure_utc(dt: Optional[datetime.datetime]) -> Optional[datetime.datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _dialect_timestamp(db: Session, dt: datetime.datetime) -> datetime.datetime:
    """Adapt UTC datetime to naive UTC for SQLite comparisons and aware UTC for PostgreSQL."""
    utc_dt = (
        dt.astimezone(datetime.timezone.utc)
        if dt.tzinfo is not None
        else dt.replace(tzinfo=datetime.timezone.utc)
    )
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "sqlite":
        return utc_dt.replace(tzinfo=None)
    return utc_dt


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def _is_sqlite(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "sqlite"


def _acquire_sqlite_write_lock(db: Session) -> None:
    """Acquire SQLite's immediate write lock (`BEGIN IMMEDIATE`) before sampling timestamps."""
    if not _is_sqlite(db):
        return
    if db.in_transaction():
        db.rollback()
    raw_conn = db.connection().connection.dbapi_connection
    if raw_conn is not None:
        if getattr(raw_conn, "in_transaction", False):
            raw_conn.rollback()
        raw_conn.execute("BEGIN IMMEDIATE")


def _lock_job_row(db: Session, job_id: str) -> None:
    """Acquire an exclusive row lock on `jobs` on PostgreSQL."""
    if _is_postgres(db):
        db.execute(
            select(JobORM.id).where(JobORM.id == job_id).with_for_update()
        ).one_or_none()


def _lock_document_and_job(db: Session, document_id: str, job_id: str) -> None:
    """Acquire write locks in canonical order (`documents` -> `jobs` on PG; `BEGIN IMMEDIATE` on SQLite)."""
    if _is_sqlite(db):
        _acquire_sqlite_write_lock(db)
        return
    lock_document_row(db, document_id)
    _lock_job_row(db, job_id)


@contextmanager
def _document_file_lock(temp_storage_dir: Path, doc_id: str) -> Iterator[None]:
    """Serialize per-document file publish & inode-verified unlink via `fcntl.flock`."""
    if not _SAFE_ID_RE.fullmatch(doc_id):
        raise ValueError("Invalid document_id for file lock.")
    base = temp_storage_dir.resolve()
    locks_dir = base / ".locks"
    if locks_dir.is_symlink():
        raise TerminalJobError("INVALID_STORAGE_PATH", "File lock directory is a symlink.")
    locks_dir.mkdir(mode=0o700, exist_ok=True)
    lock_path = locks_dir / f"{doc_id}.lock"
    if lock_path.is_symlink():
        raise TerminalJobError("INVALID_STORAGE_PATH", "Document lockfile is a symlink.")

    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | o_nofollow, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _unlink_if_same_regular_file_locked(
    temp_storage_dir: Path,
    doc_id: str,
    path: Path,
    expected_dev_ino: Optional[Tuple[int, int]],
) -> bool:
    """Under per-document flock, unlink `path` iff it is a regular non-symlink matching `(st_dev, st_ino)`."""
    with _document_file_lock(temp_storage_dir, doc_id):
        try:
            st = path.lstat()
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return False
        if expected_dev_ino is not None and (st.st_dev, st.st_ino) != expected_dev_ino:
            return False
        try:
            path.unlink()
            return True
        except OSError:
            return False


class TerminalJobError(RuntimeError):
    """Non-retryable structured job error (e.g., invalid input or unimplemented stage)."""

    def __init__(self, error_code: str, message: str = "") -> None:
        self.error_code = error_code[:64]
        self.message = scrub_log_text(message or error_code, scrub_pii=True)
        super().__init__(f"{self.error_code}: {self.message}")


class LeaseLostError(RuntimeError):
    """Raised when a worker attempt has lost its lease or been superseded by another attempt."""

    error_code = "JOB_LEASE_LOST"


class DocumentTombstonedError(SandboxCancelledError):
    """Raised when the target document has been soft-deleted/tombstoned."""

    default_error_code = "DOCUMENT_DELETED"

    def __init__(self, message: str, *, already_committed: bool = False) -> None:
        self.already_committed = already_committed
        super().__init__(message)


@dataclass(frozen=True)
class ClaimedJob:
    """Detached snapshot of a claimed job row."""

    id: str
    document_id: str
    job_type: str
    attempt: int
    max_attempts: int
    idempotency_key: Optional[str] = None


@dataclass(frozen=True)
class IntakeResult:
    """Structured outcome of isolated PDF intake validation and atomic promotion."""

    ok: bool
    error_code: Optional[str]
    reason: Optional[str]
    page_count: int
    xref_count: int
    total_uncompressed_bytes: int
    total_image_pixels: int
    promoted_path: Optional[Path] = None
    verified_path: Optional[Path] = None


@dataclass(frozen=True)
class StageContext:
    """Execution context supplied to pluggable ANALYZE / EXPORT job handlers."""

    job: ClaimedJob
    document_id: str
    pdf_path: Path
    staging_dir: Path
    config: SystemConfig
    store: LocalDocumentStore
    session_factory: sessionmaker[Session]
    on_heartbeat: Callable[[], None]
    is_cancelled: Callable[[], bool]
    page_count: int = 0


JobHandler = Callable[[StageContext], Any]


def _cas_cancel_if_tombstoned(
    db: Session,
    *,
    job_id: str,
    expected_attempt: int,
    now: datetime.datetime,
) -> bool:
    """Conditionally cancel THIS unexpired attempt on confirmed tombstone."""
    now_sql = _dialect_timestamp(db, now)
    res = cast(
        CursorResult[object],
        db.execute(
            update(JobORM)
            .where(
                JobORM.id == job_id,
                JobORM.attempt == int(expected_attempt),
                JobORM.status == "RUNNING",
                JobORM.lease_expires_at.is_not(None),
                JobORM.lease_expires_at > now_sql,
            )
            .values(
                status="CANCELLED",
                lease_expires_at=None,
                error_message="DOCUMENT_DELETED",
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        ),
    )
    return int(res.rowcount or 0) == 1


def _cas_update_owned_job(
    db: Session,
    *,
    job_id: str,
    document_id: str,
    expected_attempt: int,
    values: Mapping[str, Any],
) -> Tuple[datetime.datetime, DocumentORM]:
    """Acquire write locks FIRST, capture fresh `now`, and CAS-update THIS unexpired attempt.

    - Raises `DocumentTombstonedError(already_committed=True)` ONLY if the document is
      tombstoned AND this attempt itself committed the `rowcount == 1` cancellation.
    - Raises `LeaseLostError` (with rollback) if `rowcount != 1`, including when another
      worker or retention already cancelled/reclaimed the job.
    """
    _lock_document_and_job(db, document_id, job_id)
    now = _utc_now()
    now_sql = _dialect_timestamp(db, now)

    doc = db.get(DocumentORM, document_id)
    if doc is None or doc.deleted_at is not None:
        if _cas_cancel_if_tombstoned(db, job_id=job_id, expected_attempt=expected_attempt, now=now):
            db.commit()
            raise DocumentTombstonedError(
                "Document tombstoned; attempt cancelled.", already_committed=True
            )
        db.rollback()
        raise LeaseLostError(
            f"Attempt {expected_attempt} failed tombstone cancellation CAS for job {job_id}."
        )

    update_values = dict(values)
    update_values["updated_at"] = now
    res = cast(
        CursorResult[object],
        db.execute(
            update(JobORM)
            .where(
                JobORM.id == job_id,
                JobORM.attempt == int(expected_attempt),
                JobORM.status == "RUNNING",
                JobORM.lease_expires_at.is_not(None),
                JobORM.lease_expires_at > now_sql,
            )
            .values(**update_values)
            .execution_options(synchronize_session=False)
        ),
    )
    if int(res.rowcount or 0) != 1:
        db.rollback()
        raise LeaseLostError(
            f"Attempt {expected_attempt} no longer holds an unexpired RUNNING lease for job {job_id}."
        )

    return now, doc


def check_attempt_state(
    session_factory: sessionmaker[Session],
    job_id: str,
    document_id: str,
    expected_attempt: int,
    *,
    now: Optional[datetime.datetime] = None,
) -> AttemptState:
    """Distinguish ACTIVE attempt ownership from TOMBSTONED document vs LEASE_LOST."""
    ref_now = _ensure_utc(now) or _utc_now()
    with session_factory() as db:
        doc_deleted = db.execute(
            select(DocumentORM.deleted_at).where(DocumentORM.id == document_id)
        ).one_or_none()
        if doc_deleted is None or doc_deleted[0] is not None:
            return "TOMBSTONED"

        job_row = db.execute(
            select(JobORM.status, JobORM.attempt, JobORM.lease_expires_at).where(
                JobORM.id == job_id
            )
        ).one_or_none()
        if job_row is None:
            return "LEASE_LOST"
        status_val, attempt_val, lease_val = job_row
        if str(status_val).upper() != "RUNNING":
            return "LEASE_LOST"
        if int(attempt_val) != int(expected_attempt):
            return "LEASE_LOST"
        lease_utc = _ensure_utc(lease_val)
        if lease_utc is None or lease_utc <= ref_now:
            return "LEASE_LOST"
        return "ACTIVE"


def renew_lease(
    session_factory: sessionmaker[Session],
    job_id: str,
    *,
    expected_attempt: int,
    lease_seconds: int = 120,
    clock: Callable[[], datetime.datetime] = _utc_now,
) -> bool:
    """Acquire write lock FIRST, sample fresh `clock()`, and extend `lease_expires_at` iff owned."""
    with session_factory() as db:
        if _is_sqlite(db):
            _acquire_sqlite_write_lock(db)
            doc_id = db.execute(
                select(JobORM.document_id).where(JobORM.id == job_id)
            ).scalar_one_or_none()
            if doc_id is None:
                db.rollback()
                return False
        else:
            doc_id = db.execute(
                select(JobORM.document_id).where(JobORM.id == job_id)
            ).scalar_one_or_none()
            if doc_id is None:
                return False
            _lock_document_and_job(db, doc_id, job_id)

        # Sample fresh UTC timestamp STRICTLY AFTER acquiring write lock
        ref_now = _ensure_utc(clock()) or _utc_now()
        now_sql = _dialect_timestamp(db, ref_now)
        new_expiry = ref_now + datetime.timedelta(seconds=lease_seconds)

        doc_deleted = db.execute(
            select(DocumentORM.deleted_at).where(DocumentORM.id == doc_id)
        ).one_or_none()
        if doc_deleted is None or doc_deleted[0] is not None:
            db.rollback()
            return False

        result = cast(
            CursorResult[object],
            db.execute(
                update(JobORM)
                .where(
                    JobORM.id == job_id,
                    JobORM.attempt == int(expected_attempt),
                    JobORM.status == "RUNNING",
                    JobORM.lease_expires_at.is_not(None),
                    JobORM.lease_expires_at > now_sql,
                )
                .values(lease_expires_at=new_expiry, updated_at=ref_now)
                .execution_options(synchronize_session=False)
            ),
        )
        if int(result.rowcount or 0) != 1:
            db.rollback()
            return False

        db.commit()
        return True


def is_tombstoned_or_cancelled(
    session_factory: sessionmaker[Session],
    job_id: str,
    document_id: str,
    *,
    expected_attempt: Optional[int] = None,
    now: Optional[datetime.datetime] = None,
) -> bool:
    """Return True if the document is tombstoned or the job attempt is no longer active."""
    if expected_attempt is not None:
        return (
            check_attempt_state(
                session_factory,
                job_id,
                document_id,
                expected_attempt,
                now=now,
            )
            != "ACTIVE"
        )
    ref_now = _ensure_utc(now) or _utc_now()
    with session_factory() as db:
        doc_deleted = db.execute(
            select(DocumentORM.deleted_at).where(DocumentORM.id == document_id)
        ).one_or_none()
        if doc_deleted is None or doc_deleted[0] is not None:
            return True

        job_row = db.execute(
            select(JobORM.status, JobORM.lease_expires_at).where(JobORM.id == job_id)
        ).one_or_none()
        if job_row is None:
            return True
        status_val, lease_val = job_row
        if str(status_val).upper() != "RUNNING":
            return True
        lease_utc = _ensure_utc(lease_val)
        if lease_utc is not None and lease_utc <= ref_now:
            return True
        return False


class WorkerRunner:
    """Polling background worker with CAS SKIP LOCKED queue semantics and sandboxed intake."""

    def __init__(
        self,
        *,
        config: SystemConfig,
        session_factory: sessionmaker[Session],
        store: Optional[LocalDocumentStore] = None,
        handlers: Optional[Mapping[str, JobHandler]] = None,
        lease_seconds: int = 120,
        poll_interval_seconds: float = 1.0,
        heartbeat_interval_seconds: float = 30.0,
        cancel_check_interval_seconds: float = 5.0,
        subprocess_poll_interval_seconds: float = 0.2,
        intake_timeout_seconds: Optional[float] = None,
        intake_max_rss_mb: float = 1024.0,
        backoff_base_seconds: float = 10.0,
        backoff_max_seconds: float = 300.0,
        intake_limits: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.config = config
        self.session_factory = session_factory
        self.store = store or LocalDocumentStore(
            storage_root=config.storage_root,
            temp_storage_dir=config.temp_storage_dir,
        )
        self.handlers: Dict[str, JobHandler] = {
            k.strip().upper(): v for k, v in (handlers or {}).items()
        }
        self.lease_seconds = max(1, int(lease_seconds))
        self.poll_interval_seconds = max(0.05, float(poll_interval_seconds))
        self.heartbeat_interval_seconds = max(0.05, float(heartbeat_interval_seconds))
        self.cancel_check_interval_seconds = max(0.05, float(cancel_check_interval_seconds))
        self.subprocess_poll_interval_seconds = max(0.02, float(subprocess_poll_interval_seconds))
        self.intake_timeout_seconds = (
            float(intake_timeout_seconds)
            if intake_timeout_seconds is not None
            else float(min(config.job_timeout_seconds, 120))
        )
        self.intake_max_rss_mb = float(intake_max_rss_mb)
        self.backoff_base_seconds = max(0.0, float(backoff_base_seconds))
        self.backoff_max_seconds = max(self.backoff_base_seconds, float(backoff_max_seconds))
        self.intake_limits: Dict[str, Any] = dict(intake_limits or {})
        self._stop_event = threading.Event()
        self.logger = get_logger("app.worker.runner", scrub_pii=config.safe_logging)

    def register_handler(self, job_type: str, handler: JobHandler) -> None:
        """Register or replace a pluggable stage handler for ANALYZE or EXPORT."""
        self.handlers[job_type.strip().upper()] = handler

    def stop(self) -> None:
        """Signal the worker polling loop to stop cleanly after the current iteration."""
        self._stop_event.set()

    def _compute_backoff_seconds(self, attempt: int) -> float:
        exponent = max(0, int(attempt) - 1)
        return min(self.backoff_max_seconds, self.backoff_base_seconds * (2**exponent))

    def renew_lease(
        self,
        job_id: str,
        *,
        expected_attempt: int,
        clock: Callable[[], datetime.datetime] = _utc_now,
    ) -> bool:
        """Renew this worker attempt's lease on `job_id`."""
        return renew_lease(
            self.session_factory,
            job_id,
            expected_attempt=expected_attempt,
            lease_seconds=self.lease_seconds,
            clock=clock,
        )

    def is_tombstoned_or_cancelled(
        self,
        job_id: str,
        document_id: str,
        *,
        expected_attempt: Optional[int] = None,
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        """Check whether the document has been tombstoned or this attempt is no longer active."""
        return is_tombstoned_or_cancelled(
            self.session_factory,
            job_id,
            document_id,
            expected_attempt=expected_attempt,
            now=now,
        )

    def reap_stale_leases(
        self,
        db: Session,
        *,
        now: Optional[datetime.datetime] = None,
    ) -> Dict[str, int]:
        """Requeue or dead-letter expired RUNNING jobs using conditional CAS updates."""
        ref_now = _ensure_utc(now) or _utc_now()
        now_sql = _dialect_timestamp(db, ref_now)

        stmt = (
            select(JobORM)
            .where(
                JobORM.status == "RUNNING",
                JobORM.lease_expires_at.is_not(None),
                JobORM.lease_expires_at <= now_sql,
            )
            .order_by(JobORM.lease_expires_at.asc())
        )
        if _is_postgres(db):
            stmt = stmt.with_for_update(skip_locked=True)

        stale_jobs = list(db.execute(stmt).scalars().all())
        requeued = 0
        dead_lettered = 0
        cancelled = 0

        for job in stale_jobs:
            expected_attempt = int(job.attempt)
            job_id = job.id
            doc_id = job.document_id
            job_type = job.job_type
            max_attempts = int(job.max_attempts)

            doc = db.get(DocumentORM, doc_id)
            if doc is None or doc.deleted_at is not None:
                res = cast(
                    CursorResult[object],
                    db.execute(
                        update(JobORM)
                        .where(
                            JobORM.id == job_id,
                            JobORM.status == "RUNNING",
                            JobORM.attempt == expected_attempt,
                            JobORM.lease_expires_at.is_not(None),
                            JobORM.lease_expires_at <= now_sql,
                        )
                        .values(
                            status="CANCELLED",
                            lease_expires_at=None,
                            error_message="DOCUMENT_DELETED",
                            updated_at=ref_now,
                        )
                        .execution_options(synchronize_session=False)
                    ),
                )
                if int(res.rowcount or 0) == 1:
                    cancelled += 1
                continue

            if expected_attempt < max_attempts:
                backoff_s = self._compute_backoff_seconds(expected_attempt)
                res = cast(
                    CursorResult[object],
                    db.execute(
                        update(JobORM)
                        .where(
                            JobORM.id == job_id,
                            JobORM.status == "RUNNING",
                            JobORM.attempt == expected_attempt,
                            JobORM.lease_expires_at.is_not(None),
                            JobORM.lease_expires_at <= now_sql,
                        )
                        .values(
                            status="QUEUED",
                            available_at=ref_now + datetime.timedelta(seconds=backoff_s),
                            lease_expires_at=None,
                            updated_at=ref_now,
                        )
                        .execution_options(synchronize_session=False)
                    ),
                )
                if int(res.rowcount or 0) == 1:
                    requeued += 1
                    record_audit_event(
                        db,
                        action="JOB_LEASE_REQUEUED",
                        resource_type="job",
                        resource_id=job_id,
                        status="SUCCESS",
                        metadata={
                            "document_id": doc_id,
                            "job_type": job_type,
                            "attempt": expected_attempt,
                            "max_attempts": max_attempts,
                        },
                        commit=False,
                    )
            else:
                res = cast(
                    CursorResult[object],
                    db.execute(
                        update(JobORM)
                        .where(
                            JobORM.id == job_id,
                            JobORM.status == "RUNNING",
                            JobORM.attempt == expected_attempt,
                            JobORM.lease_expires_at.is_not(None),
                            JobORM.lease_expires_at <= now_sql,
                        )
                        .values(
                            status="FAILED",
                            lease_expires_at=None,
                            error_message="JOB_LEASE_EXPIRED_MAX_ATTEMPTS",
                            updated_at=ref_now,
                        )
                        .execution_options(synchronize_session=False)
                    ),
                )
                if int(res.rowcount or 0) == 1:
                    dead_lettered += 1
                    record_audit_event(
                        db,
                        action="JOB_LEASE_EXPIRED",
                        resource_type="job",
                        resource_id=job_id,
                        status="FAILED",
                        metadata={
                            "document_id": doc_id,
                            "job_type": job_type,
                            "attempt": expected_attempt,
                            "max_attempts": max_attempts,
                            "error_code": "JOB_LEASE_EXPIRED_MAX_ATTEMPTS",
                        },
                        commit=False,
                    )

        if requeued or dead_lettered or cancelled:
            db.commit()
            db.expire_all()
            self.logger.info(
                "reaped_stale_leases requeued=%d dead_lettered=%d cancelled=%d",
                requeued,
                dead_lettered,
                cancelled,
            )

        return {
            "requeued": requeued,
            "dead_lettered": dead_lettered,
            "cancelled": cancelled,
        }

    def claim_next_job(
        self,
        db: Session,
        *,
        now: Optional[datetime.datetime] = None,
    ) -> Optional[ClaimedJob]:
        """Claim the oldest ready QUEUED job using SKIP LOCKED + conditional CAS UPDATE."""
        ref_now = _ensure_utc(now) or _utc_now()
        now_sql = _dialect_timestamp(db, ref_now)

        for _ in range(_MAX_CLAIM_CAS_ATTEMPTS):
            stmt = (
                select(JobORM)
                .where(
                    JobORM.status == "QUEUED",
                    or_(JobORM.available_at.is_(None), JobORM.available_at <= now_sql),
                )
                .order_by(JobORM.available_at.asc(), JobORM.created_at.asc())
                .limit(1)
            )
            if _is_postgres(db):
                stmt = stmt.with_for_update(skip_locked=True)

            job = db.execute(stmt).scalar_one_or_none()
            if job is None:
                return None

            job_id = job.id
            doc_id = job.document_id
            job_type = job.job_type
            expected_attempt = int(job.attempt)
            max_attempts = int(job.max_attempts)
            idempotency_key = job.idempotency_key

            doc = db.get(DocumentORM, doc_id)
            if doc is None or doc.deleted_at is not None:
                cancel_res = cast(
                    CursorResult[object],
                    db.execute(
                        update(JobORM)
                        .where(
                            JobORM.id == job_id,
                            JobORM.status == "QUEUED",
                            JobORM.attempt == expected_attempt,
                        )
                        .values(
                            status="CANCELLED",
                            error_message="DOCUMENT_DELETED",
                            lease_expires_at=None,
                            updated_at=ref_now,
                        )
                        .execution_options(synchronize_session=False)
                    ),
                )
                db.commit()
                if int(cancel_res.rowcount or 0) == 1:
                    self.logger.info(
                        "job_cancelled_on_claim job_id=%s document_id=%s reason=DOCUMENT_DELETED",
                        job_id,
                        doc_id,
                    )
                db.expire_all()
                continue

            new_attempt = expected_attempt + 1
            lease_expiry = ref_now + datetime.timedelta(seconds=self.lease_seconds)
            claim_res = cast(
                CursorResult[object],
                db.execute(
                    update(JobORM)
                    .where(
                        JobORM.id == job_id,
                        JobORM.status == "QUEUED",
                        JobORM.attempt == expected_attempt,
                        or_(JobORM.available_at.is_(None), JobORM.available_at <= now_sql),
                    )
                    .values(
                        status="RUNNING",
                        attempt=new_attempt,
                        lease_expires_at=lease_expiry,
                        updated_at=ref_now,
                    )
                    .execution_options(synchronize_session=False)
                ),
            )
            db.commit()
            if int(claim_res.rowcount or 0) == 1:
                claimed = ClaimedJob(
                    id=job_id,
                    document_id=doc_id,
                    job_type=job_type,
                    attempt=new_attempt,
                    max_attempts=max_attempts,
                    idempotency_key=idempotency_key,
                )
                self.logger.info(
                    "job_claimed job_id=%s document_id=%s job_type=%s attempt=%d/%d",
                    claimed.id,
                    claimed.document_id,
                    claimed.job_type,
                    claimed.attempt,
                    claimed.max_attempts,
                )
                return claimed

            db.expire_all()

        return None

    def _validate_exact_quarantine_path(self, *, doc_id: str, raw_path: str) -> Path:
        """Enforce exact `temp_storage_dir/quarantine_{doc_id}.pdf` path with no symlink escape."""
        if not _SAFE_ID_RE.fullmatch(doc_id):
            raise TerminalJobError("INVALID_DOCUMENT_ID", "Invalid document identifier.")
        if not raw_path or not raw_path.strip():
            raise TerminalJobError("QUARANTINE_FILE_MISSING", "Document storage_path is empty.")
        candidate = Path(raw_path)
        if ".." in candidate.parts or candidate.is_symlink():
            raise TerminalJobError("INVALID_STORAGE_PATH", "Quarantine path failed hygiene check.")
        if self.store.temp_storage_dir.is_symlink():
            raise TerminalJobError("INVALID_STORAGE_PATH", "temp_storage_dir must not be a symlink.")
        if candidate.is_relative_to(self.store.temp_storage_dir):
            if self.store._has_symlink_component_under(self.store.temp_storage_dir, candidate):
                raise TerminalJobError(
                    "INVALID_STORAGE_PATH", "Quarantine path traverses a symlink."
                )
        expected = (self.store.temp_storage_dir / f"quarantine_{doc_id}.pdf").resolve()
        resolved = candidate.resolve()
        if resolved != expected or not resolved.is_relative_to(self.store.temp_storage_dir):
            raise TerminalJobError(
                "INVALID_STORAGE_PATH",
                "Quarantine storage_path does not match expected quarantine filename.",
            )
        if not resolved.exists():
            raise TerminalJobError("QUARANTINE_FILE_MISSING", "Quarantine PDF file not found.")
        return resolved

    def _stage_verified_snapshot_from_path(
        self,
        *,
        source_path: Path,
        staging_dir: Path,
        expected_sha256: str,
        snapshot_prefix: str,
        missing_error_code: str,
        symlink_error_code: str,
    ) -> Tuple[Path, Tuple[int, int], bool]:
        """Open `source_path` once with `O_NOFOLLOW`, copy into attempt staging dir, and check SHA-256."""
        o_nofollow = getattr(os, "O_NOFOLLOW", 0)
        o_binary = getattr(os, "O_BINARY", 0)
        o_nonblock = getattr(os, "O_NONBLOCK", 0)
        max_bytes = self.config.max_file_size_mb * 1024 * 1024

        try:
            src_fd = os.open(source_path, os.O_RDONLY | o_nofollow | o_binary | o_nonblock)
        except OSError as exc:
            if exc.errno == errno.ELOOP or source_path.is_symlink():
                raise TerminalJobError(
                    symlink_error_code, "Source PDF path is a symlink."
                ) from exc
            raise TerminalJobError(
                missing_error_code, "Source PDF file could not be opened."
            ) from exc

        staged_path = staging_dir / f"{snapshot_prefix}_{uuid.uuid4().hex[:8]}.pdf"
        hasher = hashlib.sha256()
        total_bytes = 0
        dest_fd = -1
        try:
            st = os.fstat(src_fd)
            if not stat.S_ISREG(st.st_mode):
                raise TerminalJobError(
                    symlink_error_code, "Source PDF path is not a regular file."
                )
            dev_ino = (st.st_dev, st.st_ino)

            dest_fd = os.open(
                staged_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | o_nofollow | o_binary,
                0o600,
            )
            with os.fdopen(src_fd, "rb") as src_fh, os.fdopen(dest_fd, "wb") as dest_fh:
                src_fd = -1
                dest_fd = -1
                while True:
                    chunk = src_fh.read(_COPY_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise TerminalJobError(
                            "PDF_LIMIT_EXCEEDED",
                            "PDF exceeds configured maximum file size.",
                        )
                    hasher.update(chunk)
                    dest_fh.write(chunk)
        except Exception:
            if src_fd >= 0:
                try:
                    os.close(src_fd)
                except OSError:
                    pass
            if dest_fd >= 0:
                try:
                    os.close(dest_fd)
                except OSError:
                    pass
            self.store.delete_file_quiet(staged_path)
            raise

        computed = hasher.hexdigest().lower()
        expected = (expected_sha256 or "").strip().lower()
        checksum_ok = bool(expected) and hmac.compare_digest(computed, expected)
        return staged_path, dev_ino, checksum_ok

    def _resolve_originals_dir_and_dest(self, doc_id: str) -> Tuple[Path, Path]:
        if not _SAFE_ID_RE.fullmatch(doc_id):
            raise TerminalJobError("INVALID_DOCUMENT_ID", "Invalid document identifier.")
        self.store.ensure_dirs()
        originals_dir = self.store._resolve_managed_subdir("originals")
        if originals_dir is None:
            raise TerminalJobError(
                "INVALID_STORAGE_PATH", "Originals directory is missing or unsafe."
            )
        raw_dest = originals_dir / f"{doc_id}.pdf"
        if raw_dest.is_symlink() or self.store._has_symlink_component_under(
            self.store.storage_root, raw_dest
        ):
            raise TerminalJobError(
                "INVALID_STORAGE_PATH", "Originals destination path contains a symlink."
            )
        dest_resolved = raw_dest.resolve()
        if not dest_resolved.is_relative_to(originals_dir):
            raise TerminalJobError(
                "INVALID_STORAGE_PATH", "Originals destination escapes originals directory."
            )
        return originals_dir, dest_resolved

    def _write_verified_original_atomic(
        self,
        *,
        staged_path: Path,
        originals_dir: Path,
        dest_path: Path,
        doc_id: str,
        expected_sha256: str,
    ) -> Tuple[int, int]:
        """Under per-doc flock, stream staged snapshot into unpredictable temp file, fsync, replace, and return `(st_dev, st_ino)`."""
        o_nofollow = getattr(os, "O_NOFOLLOW", 0)
        o_binary = getattr(os, "O_BINARY", 0)
        tmp_path = originals_dir / f".tmp_{doc_id}_{uuid.uuid4().hex}"

        src_fd = -1
        dest_fd = -1
        created_tmp = False
        with _document_file_lock(self.store.temp_storage_dir, doc_id):
            try:
                src_fd = os.open(staged_path, os.O_RDONLY | o_nofollow | o_binary)
                st_src = os.fstat(src_fd)
                if not stat.S_ISREG(st_src.st_mode):
                    raise TerminalJobError(
                        "INVALID_STORAGE_PATH", "Staged snapshot is not a regular file."
                    )

                dest_fd = os.open(
                    tmp_path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | o_nofollow | o_binary,
                    0o640,
                )
                created_tmp = True
                st_dest = os.fstat(dest_fd)
                published_dev_ino = (st_dest.st_dev, st_dest.st_ino)

                hasher = hashlib.sha256()
                with os.fdopen(src_fd, "rb") as src_fh, os.fdopen(dest_fd, "wb") as dest_fh:
                    src_fd = -1
                    dest_fd = -1
                    while True:
                        chunk = src_fh.read(_COPY_CHUNK_BYTES)
                        if not chunk:
                            break
                        hasher.update(chunk)
                        dest_fh.write(chunk)
                    dest_fh.flush()
                    os.fchmod(dest_fh.fileno(), 0o640)
                    os.fsync(dest_fh.fileno())

                if not hmac.compare_digest(
                    hasher.hexdigest().lower(), expected_sha256.strip().lower()
                ):
                    raise TerminalJobError(
                        "QUARANTINE_CHECKSUM_MISMATCH",
                        "Promoted PDF bytes failed SHA-256 verification.",
                    )

                if dest_path.is_symlink() or self.store._has_symlink_component_under(
                    self.store.storage_root, dest_path
                ):
                    raise TerminalJobError(
                        "INVALID_STORAGE_PATH", "Originals destination became a symlink."
                    )

                os.replace(tmp_path, dest_path)
                created_tmp = False
                return published_dev_ino
            except Exception:
                if src_fd >= 0:
                    try:
                        os.close(src_fd)
                    except OSError:
                        pass
                if dest_fd >= 0:
                    try:
                        os.close(dest_fd)
                    except OSError:
                        pass
                if created_tmp:
                    self.store.delete_file_quiet(tmp_path)
                raise

    def _authorize_tombstone_cancel_and_cleanup(
        self,
        *,
        job: ClaimedJob,
        quarantine_path: Optional[Path],
        quarantine_dev_ino: Optional[Tuple[int, int]],
    ) -> None:
        """Commit authorized tombstone cancellation FIRST, then clean quarantine iff `rowcount == 1`.

        Raises `DocumentTombstonedError(already_committed=True)` iff this attempt committed the
        cancellation; otherwise raises `LeaseLostError` WITHOUT unlinking any file.
        """
        with self.session_factory() as db:
            _lock_document_and_job(db, job.document_id, job.id)
            now = _utc_now()
            doc = db.get(DocumentORM, job.document_id)
            if doc is not None and doc.deleted_at is None:
                db.rollback()
                raise LeaseLostError("Document is not tombstoned; attempt lost lease.")
            if not _cas_cancel_if_tombstoned(
                db, job_id=job.id, expected_attempt=job.attempt, now=now
            ):
                db.rollback()
                raise LeaseLostError(
                    "Tombstone cancellation CAS failed; leaving cleanup to authorized owner/retention."
                )
            db.commit()

        # Only unlink quarantine AFTER THIS attempt committed the authorized cancellation
        if quarantine_path is not None:
            _unlink_if_same_regular_file_locked(
                self.store.temp_storage_dir,
                job.document_id,
                quarantine_path,
                quarantine_dev_ino,
            )
        raise DocumentTombstonedError(
            "Document tombstoned; attempt cancelled and cleaned up.",
            already_committed=True,
        )

    def _reject_intake_authorized(
        self,
        *,
        job: ClaimedJob,
        error_code: str,
        reason: str,
        quarantine_path: Optional[Path],
        quarantine_dev_ino: Optional[Tuple[int, int]],
        page_count: int = 0,
        xref_count: int = 0,
        total_uncompressed_bytes: int = 0,
        total_image_pixels: int = 0,
    ) -> IntakeResult:
        """Persist intake rejection via CAS ownership check and unlink quarantine ONLY after commit."""
        safe_code = error_code if error_code in _INTAKE_REJECTION_CODES else "PDF_CORRUPTED"
        safe_reason = scrub_log_text(reason or safe_code, scrub_pii=True)[:500]

        with self.session_factory() as db:
            try:
                now, _ = _cas_update_owned_job(
                    db,
                    job_id=job.id,
                    document_id=job.document_id,
                    expected_attempt=job.attempt,
                    values={
                        "status": "FAILED",
                        "lease_expires_at": None,
                        "error_message": safe_code,
                    },
                )
            except DocumentTombstonedError:
                # _cas_update_owned_job ONLY raises DocumentTombstonedError when THIS attempt committed cancel
                if quarantine_path is not None:
                    _unlink_if_same_regular_file_locked(
                        self.store.temp_storage_dir,
                        job.document_id,
                        quarantine_path,
                        quarantine_dev_ino,
                    )
                raise

            doc_res = cast(
                CursorResult[object],
                db.execute(
                    update(DocumentORM)
                    .where(
                        DocumentORM.id == job.document_id,
                        DocumentORM.deleted_at.is_(None),
                    )
                    .values(
                        status="REJECTED",
                        storage_path="",
                        page_count=0,
                        updated_at=now,
                    )
                    .execution_options(synchronize_session=False)
                ),
            )
            if int(doc_res.rowcount or 0) != 1:
                db.rollback()
                self._authorize_tombstone_cancel_and_cleanup(
                    job=job,
                    quarantine_path=quarantine_path,
                    quarantine_dev_ino=quarantine_dev_ino,
                )

            record_audit_event(
                db,
                action="DOCUMENT_INTAKE_REJECTED",
                resource_type="document",
                resource_id=job.document_id,
                status="FAILED",
                metadata={
                    "job_id": job.id,
                    "attempt": job.attempt,
                    "error_code": safe_code,
                    "page_count": page_count,
                    "xref_count": xref_count,
                    "total_uncompressed_bytes": total_uncompressed_bytes,
                    "total_image_pixels": total_image_pixels,
                },
                commit=False,
            )
            db.commit()

        # Unlink quarantine ONLY AFTER attempt-authorized rejection commits and under per-doc flock
        if quarantine_path is not None:
            _unlink_if_same_regular_file_locked(
                self.store.temp_storage_dir,
                job.document_id,
                quarantine_path,
                quarantine_dev_ino,
            )

        self.logger.warning(
            "intake_rejected job_id=%s document_id=%s attempt=%d error_code=%s",
            job.id,
            job.document_id,
            job.attempt,
            safe_code,
        )
        return IntakeResult(
            ok=False,
            error_code=safe_code,
            reason=safe_reason,
            page_count=page_count,
            xref_count=xref_count,
            total_uncompressed_bytes=total_uncompressed_bytes,
            total_image_pixels=total_image_pixels,
            promoted_path=None,
            verified_path=None,
        )

    def _run_intake_in_staging(
        self,
        *,
        job: ClaimedJob,
        staging_dir: Path,
        on_heartbeat: Optional[Callable[[], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> IntakeResult:
        with self.session_factory() as db:
            state = check_attempt_state(self.session_factory, job.id, job.document_id, job.attempt)
            if state == "TOMBSTONED":
                raise DocumentTombstonedError("Document tombstoned before intake validation.")
            if state == "LEASE_LOST":
                raise LeaseLostError("Job lease lost before intake validation.")
            doc = db.get(DocumentORM, job.document_id)
            if doc is None or doc.deleted_at is not None:
                raise DocumentTombstonedError("Document tombstoned before intake validation.")
            doc_status = str(doc.status).upper()
            doc_storage_path = doc.storage_path
            doc_page_count = int(doc.page_count or 0)
            doc_sha256 = doc.sha256_checksum

        # Retry path: document was already promoted to originals/{doc_id}.pdf -> verify integrity & map symlink errors to PDF_CORRUPTED
        if doc_storage_path and doc_page_count > 0:
            try:
                _, expected_original = self._resolve_originals_dir_and_dest(job.document_id)
            except TerminalJobError as exc:
                raise TerminalJobError(
                    "PDF_CORRUPTED",
                    "Promoted original PDF failed path or symlink verification.",
                ) from exc

            raw_existing = Path(doc_storage_path)
            if (
                ".." in raw_existing.parts
                or raw_existing.is_symlink()
                or self.store._has_symlink_component_under(self.store.storage_root, raw_existing)
                or raw_existing.resolve() != expected_original
            ):
                raise TerminalJobError(
                    "PDF_CORRUPTED",
                    "Promoted original PDF path failed hygiene verification.",
                )
            verified_snapshot, _, orig_sha_ok = self._stage_verified_snapshot_from_path(
                source_path=expected_original,
                staging_dir=staging_dir,
                expected_sha256=doc_sha256,
                snapshot_prefix="verified_original",
                missing_error_code="PDF_CORRUPTED",
                symlink_error_code="PDF_CORRUPTED",
            )
            if not orig_sha_ok:
                self.store.delete_file_quiet(verified_snapshot)
                raise TerminalJobError(
                    "PDF_CORRUPTED",
                    "Promoted original PDF SHA-256 checksum mismatch.",
                )
            return IntakeResult(
                ok=True,
                error_code=None,
                reason=None,
                page_count=doc_page_count,
                xref_count=0,
                total_uncompressed_bytes=0,
                total_image_pixels=0,
                promoted_path=expected_original,
                verified_path=verified_snapshot,
            )

        if doc_status == "REJECTED":
            raise TerminalJobError("DOCUMENT_ALREADY_REJECTED", "Document was already rejected.")

        quarantine_path = self._validate_exact_quarantine_path(
            doc_id=job.document_id,
            raw_path=doc_storage_path,
        )
        staged_pdf, quarantine_dev_ino, checksum_ok = self._stage_verified_snapshot_from_path(
            source_path=quarantine_path,
            staging_dir=staging_dir,
            expected_sha256=doc_sha256,
            snapshot_prefix="intake_snapshot",
            missing_error_code="QUARANTINE_FILE_MISSING",
            symlink_error_code="INVALID_STORAGE_PATH",
        )
        if not checksum_ok:
            return self._reject_intake_authorized(
                job=job,
                error_code="QUARANTINE_CHECKSUM_MISMATCH",
                reason="Quarantine PDF SHA-256 does not match uploaded document checksum.",
                quarantine_path=quarantine_path,
                quarantine_dev_ino=quarantine_dev_ino,
            )

        output_json = staging_dir / "intake_result.json"
        max_pages = int(self.intake_limits.get("max_pages", self.config.max_pdf_pages))
        cmd = [
            sys.executable,
            "-m",
            "app.worker.intake_validator",
            "--input",
            str(staged_pdf),
            "--output",
            str(output_json),
            "--max-pages",
            str(max_pages),
        ]
        flag_map = (
            ("max_xref_objects", "--max-xref"),
            ("max_uncompressed_mb", "--max-uncompressed-mb"),
            ("max_stream_inflation_mb", "--max-stream-inflation-mb"),
            ("max_inflation_ratio", "--max-inflation-ratio"),
            ("max_image_pixels", "--max-image-pixels"),
            ("max_total_image_pixels", "--max-total-image-pixels"),
        )
        for limit_key, cli_flag in flag_map:
            if limit_key in self.intake_limits and self.intake_limits[limit_key] is not None:
                cmd.extend([cli_flag, str(self.intake_limits[limit_key])])

        abort_state: Dict[str, Optional[AttemptState]] = {"reason": None}

        def _default_heartbeat() -> None:
            if not self.renew_lease(job.id, expected_attempt=job.attempt):
                state_hb = check_attempt_state(
                    self.session_factory, job.id, job.document_id, job.attempt
                )
                abort_state["reason"] = state_hb
                if state_hb == "TOMBSTONED":
                    raise DocumentTombstonedError("Document tombstoned during intake heartbeat.")
                raise LeaseLostError("Job lease lost during intake heartbeat.")

        def _default_is_cancelled() -> bool:
            state_cc = check_attempt_state(
                self.session_factory, job.id, job.document_id, job.attempt
            )
            if state_cc == "ACTIVE":
                return False
            abort_state["reason"] = state_cc
            return True

        hb_cb: Callable[[], None] = on_heartbeat if on_heartbeat is not None else _default_heartbeat
        cancel_cb = is_cancelled if is_cancelled is not None else _default_is_cancelled

        try:
            run_isolated_subprocess(
                cmd,
                staging_dir=staging_dir,
                timeout_seconds=self.intake_timeout_seconds,
                max_rss_mb=self.intake_max_rss_mb,
                poll_interval_seconds=self.subprocess_poll_interval_seconds,
                heartbeat_interval_seconds=self.heartbeat_interval_seconds,
                cancel_check_interval_seconds=self.cancel_check_interval_seconds,
                on_heartbeat=hb_cb,
                is_cancelled=cancel_cb,
            )
        except DocumentTombstonedError:
            self._authorize_tombstone_cancel_and_cleanup(
                job=job,
                quarantine_path=quarantine_path,
                quarantine_dev_ino=quarantine_dev_ino,
            )
        except LeaseLostError:
            raise
        except SandboxCancelledError:
            state_after = abort_state["reason"] or check_attempt_state(
                self.session_factory, job.id, job.document_id, job.attempt
            )
            if state_after == "TOMBSTONED":
                self._authorize_tombstone_cancel_and_cleanup(
                    job=job,
                    quarantine_path=quarantine_path,
                    quarantine_dev_ino=quarantine_dev_ino,
                )
            raise LeaseLostError("Attempt lost lease during intake validation.")
        except (SandboxMemoryLimitError, SandboxTimeoutError) as exc:
            return self._reject_intake_authorized(
                job=job,
                error_code="PDF_BOMB_DETECTED",
                reason=f"Intake validator exceeded resource guardrail ({exc.error_code}).",
                quarantine_path=quarantine_path,
                quarantine_dev_ino=quarantine_dev_ino,
            )

        if not output_json.is_file():
            raise SandboxExecutionError(
                "Intake validator exited without writing JSON output.",
                error_code="INTAKE_OUTPUT_MISSING",
            )

        try:
            payload = json.loads(output_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SandboxExecutionError(
                "Intake validator produced unreadable JSON output.",
                error_code="INTAKE_OUTPUT_INVALID",
            ) from exc

        if not isinstance(payload, dict):
            raise SandboxExecutionError(
                "Intake validator JSON payload is not an object.",
                error_code="INTAKE_OUTPUT_INVALID",
            )

        page_count = int(payload.get("page_count") or 0)
        xref_count = int(payload.get("xref_count") or 0)
        total_uncompressed_bytes = int(payload.get("total_uncompressed_bytes") or 0)
        total_image_pixels = int(payload.get("total_image_pixels") or 0)

        if not bool(payload.get("ok")):
            raw_code = str(payload.get("error_code") or "PDF_CORRUPTED").strip().upper()
            error_code = raw_code if raw_code in _INTAKE_REJECTION_CODES else "PDF_CORRUPTED"
            reason = str(payload.get("reason") or error_code)
            return self._reject_intake_authorized(
                job=job,
                error_code=error_code,
                reason=reason,
                quarantine_path=quarantine_path,
                quarantine_dev_ino=quarantine_dev_ino,
                page_count=page_count,
                xref_count=xref_count,
                total_uncompressed_bytes=total_uncompressed_bytes,
                total_image_pixels=total_image_pixels,
            )

        # Valid PDF: lock & CAS-fence Job ownership FIRST before writing originals/
        with self.session_factory() as db:
            try:
                promote_now, doc = _cas_update_owned_job(
                    db,
                    job_id=job.id,
                    document_id=job.document_id,
                    expected_attempt=job.attempt,
                    values={},
                )
            except DocumentTombstonedError:
                # _cas_update_owned_job ONLY raises DocumentTombstonedError after committing cancel
                _unlink_if_same_regular_file_locked(
                    self.store.temp_storage_dir,
                    job.document_id,
                    quarantine_path,
                    quarantine_dev_ino,
                )
                raise

            originals_dir, dest_path = self._resolve_originals_dir_and_dest(job.document_id)
            published_dev_ino: Optional[Tuple[int, int]] = None
            commit_attempted = False
            try:
                doc_res = cast(
                    CursorResult[object],
                    db.execute(
                        update(DocumentORM)
                        .where(
                            DocumentORM.id == job.document_id,
                            DocumentORM.deleted_at.is_(None),
                        )
                        .values(
                            storage_path=str(dest_path),
                            page_count=page_count,
                            updated_at=promote_now,
                        )
                        .execution_options(synchronize_session=False)
                    ),
                )
                if int(doc_res.rowcount or 0) != 1:
                    db.rollback()
                    self._authorize_tombstone_cancel_and_cleanup(
                        job=job,
                        quarantine_path=quarantine_path,
                        quarantine_dev_ino=quarantine_dev_ino,
                    )

                published_dev_ino = self._write_verified_original_atomic(
                    staged_path=staged_pdf,
                    originals_dir=originals_dir,
                    dest_path=dest_path,
                    doc_id=job.document_id,
                    expected_sha256=doc.sha256_checksum,
                )

                record_audit_event(
                    db,
                    action="DOCUMENT_INTAKE_PROMOTED",
                    resource_type="document",
                    resource_id=job.document_id,
                    status="SUCCESS",
                    metadata={
                        "job_id": job.id,
                        "attempt": job.attempt,
                        "page_count": page_count,
                        "xref_count": xref_count,
                        "total_uncompressed_bytes": total_uncompressed_bytes,
                        "total_image_pixels": total_image_pixels,
                    },
                    commit=False,
                )
                commit_attempted = True
                db.commit()
            except Exception:
                # Only remove our exact published inode if failure occurred BEFORE db.commit()
                # and while DB locks are STILL held; never delete blindly if commit outcome is uncertain.
                if not commit_attempted and published_dev_ino is not None:
                    _unlink_if_same_regular_file_locked(
                        self.store.temp_storage_dir,
                        job.document_id,
                        dest_path,
                        published_dev_ino,
                    )
                db.rollback()
                raise

        # Unlink quarantine ONLY AFTER DB commit succeeds and under per-doc flock
        _unlink_if_same_regular_file_locked(
            self.store.temp_storage_dir,
            job.document_id,
            quarantine_path,
            quarantine_dev_ino,
        )

        self.logger.info(
            "intake_promoted job_id=%s document_id=%s attempt=%d page_count=%d",
            job.id,
            job.document_id,
            job.attempt,
            page_count,
        )
        return IntakeResult(
            ok=True,
            error_code=None,
            reason=None,
            page_count=page_count,
            xref_count=xref_count,
            total_uncompressed_bytes=total_uncompressed_bytes,
            total_image_pixels=total_image_pixels,
            promoted_path=dest_path,
            verified_path=staged_pdf,
        )

    def run_intake_and_promote(
        self,
        *,
        job: ClaimedJob,
        staging_dir: Optional[Path] = None,
        on_heartbeat: Optional[Callable[[], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> IntakeResult:
        """Validate a quarantine PDF in an isolated subprocess and promote atomically."""
        if staging_dir is not None:
            return self._run_intake_in_staging(
                job=job,
                staging_dir=staging_dir,
                on_heartbeat=on_heartbeat,
                is_cancelled=is_cancelled,
            )
        with job_staging_dir(
            self.store.temp_storage_dir, job.id, attempt=job.attempt
        ) as managed_dir:
            return self._run_intake_in_staging(
                job=job,
                staging_dir=managed_dir,
                on_heartbeat=on_heartbeat,
                is_cancelled=is_cancelled,
            )

    def _mark_job_terminal_failed(
        self,
        *,
        job: ClaimedJob,
        error_code: str,
        audit_action: str,
    ) -> str:
        safe_code = scrub_log_text(error_code, scrub_pii=True)[:128]
        with self.session_factory() as db:
            try:
                _cas_update_owned_job(
                    db,
                    job_id=job.id,
                    document_id=job.document_id,
                    expected_attempt=job.attempt,
                    values={
                        "status": "FAILED",
                        "lease_expires_at": None,
                        "error_message": safe_code,
                    },
                )
            except DocumentTombstonedError:
                return "CANCELLED"
            except LeaseLostError:
                return "LEASE_LOST"

            record_audit_event(
                db,
                action=audit_action,
                resource_type="job",
                resource_id=job.id,
                status="FAILED",
                metadata={
                    "document_id": job.document_id,
                    "job_type": job.job_type,
                    "error_code": safe_code,
                    "attempt": job.attempt,
                },
                commit=False,
            )
            db.commit()
        return "FAILED"

    def _mark_job_cancelled_tombstoned(self, *, job: ClaimedJob) -> str:
        """Cancel THIS unexpired RUNNING attempt ONLY when document tombstone is confirmed.

        Raises `LeaseLostError` whenever the cancellation CAS fails (`rowcount != 1`).
        """
        with self.session_factory() as db:
            _lock_document_and_job(db, job.document_id, job.id)
            now = _utc_now()
            doc = db.get(DocumentORM, job.document_id)
            if doc is not None and doc.deleted_at is None:
                db.rollback()
                raise LeaseLostError("Document is not tombstoned; cannot cancel.")
            if not _cas_cancel_if_tombstoned(
                db, job_id=job.id, expected_attempt=job.attempt, now=now
            ):
                db.rollback()
                raise LeaseLostError(
                    f"Tombstone cancellation CAS failed for job {job.id} attempt {job.attempt}."
                )
            db.commit()
        return "CANCELLED"

    def _mark_job_succeeded(self, *, job: ClaimedJob) -> str:
        with self.session_factory() as db:
            try:
                _cas_update_owned_job(
                    db,
                    job_id=job.id,
                    document_id=job.document_id,
                    expected_attempt=job.attempt,
                    values={
                        "status": "SUCCEEDED",
                        "lease_expires_at": None,
                        "error_message": None,
                    },
                )
            except DocumentTombstonedError:
                return "CANCELLED"
            except LeaseLostError:
                return "LEASE_LOST"

            record_audit_event(
                db,
                action="JOB_SUCCEEDED",
                resource_type="job",
                resource_id=job.id,
                status="SUCCESS",
                metadata={
                    "document_id": job.document_id,
                    "job_type": job.job_type,
                    "attempt": job.attempt,
                },
                commit=False,
            )
            db.commit()
        return "SUCCEEDED"

    def _handle_transient_failure(self, *, job: ClaimedJob, error_code: str) -> str:
        safe_code = scrub_log_text(error_code, scrub_pii=True)[:128]
        should_requeue = int(job.attempt) < int(job.max_attempts)
        backoff_s = self._compute_backoff_seconds(int(job.attempt)) if should_requeue else 0.0

        with self.session_factory() as db:
            _lock_document_and_job(db, job.document_id, job.id)
            now = _utc_now()
            now_sql = _dialect_timestamp(db, now)

            doc = db.get(DocumentORM, job.document_id)
            if doc is None or doc.deleted_at is not None:
                if _cas_cancel_if_tombstoned(
                    db, job_id=job.id, expected_attempt=job.attempt, now=now
                ):
                    db.commit()
                    return "CANCELLED"
                db.rollback()
                return "LEASE_LOST"

            if should_requeue:
                values: Dict[str, Any] = {
                    "status": "QUEUED",
                    "available_at": now + datetime.timedelta(seconds=backoff_s),
                    "lease_expires_at": None,
                    "error_message": safe_code,
                    "updated_at": now,
                }
                audit_action = "JOB_REQUEUED"
                audit_meta: Dict[str, Any] = {
                    "document_id": job.document_id,
                    "job_type": job.job_type,
                    "error_code": safe_code,
                    "attempt": job.attempt,
                    "max_attempts": job.max_attempts,
                    "backoff_seconds": round(backoff_s, 2),
                }
            else:
                values = {
                    "status": "FAILED",
                    "lease_expires_at": None,
                    "error_message": safe_code,
                    "updated_at": now,
                }
                audit_action = "JOB_FAILED_MAX_ATTEMPTS"
                audit_meta = {
                    "document_id": job.document_id,
                    "job_type": job.job_type,
                    "error_code": safe_code,
                    "attempt": job.attempt,
                    "max_attempts": job.max_attempts,
                }

            res = cast(
                CursorResult[object],
                db.execute(
                    update(JobORM)
                    .where(
                        JobORM.id == job.id,
                        JobORM.attempt == int(job.attempt),
                        JobORM.status == "RUNNING",
                        JobORM.lease_expires_at.is_not(None),
                        JobORM.lease_expires_at > now_sql,
                    )
                    .values(**values)
                    .execution_options(synchronize_session=False)
                ),
            )
            if int(res.rowcount or 0) != 1:
                db.rollback()
                return "LEASE_LOST"

            record_audit_event(
                db,
                action=audit_action,
                resource_type="job",
                resource_id=job.id,
                status="FAILED",
                metadata=audit_meta,
                commit=False,
            )
            db.commit()

        if should_requeue:
            self.logger.warning(
                "job_requeued job_id=%s attempt=%d/%d error_code=%s backoff_s=%.1f",
                job.id,
                job.attempt,
                job.max_attempts,
                safe_code,
                backoff_s,
            )
            return "QUEUED"

        self.logger.error(
            "job_dead_lettered job_id=%s attempt=%d/%d error_code=%s",
            job.id,
            job.attempt,
            job.max_attempts,
            safe_code,
        )
        return "FAILED"

    def process_job(self, job: ClaimedJob) -> str:
        """Execute a claimed job inside an exclusive per-attempt staging directory."""
        abort_state: Dict[str, Optional[AttemptState]] = {"reason": None}

        def on_heartbeat() -> None:
            if not self.renew_lease(job.id, expected_attempt=job.attempt):
                state_hb = check_attempt_state(
                    self.session_factory, job.id, job.document_id, job.attempt
                )
                abort_state["reason"] = state_hb
                if state_hb == "TOMBSTONED":
                    raise DocumentTombstonedError("Document tombstoned during heartbeat.")
                raise LeaseLostError("Job lease lost during heartbeat.")

        def is_cancelled() -> bool:
            state_cc = check_attempt_state(
                self.session_factory, job.id, job.document_id, job.attempt
            )
            if state_cc == "ACTIVE":
                return False
            abort_state["reason"] = state_cc
            return True

        try:
            with job_staging_dir(
                self.store.temp_storage_dir, job.id, attempt=job.attempt
            ) as staging_dir:
                initial_state = check_attempt_state(
                    self.session_factory, job.id, job.document_id, job.attempt
                )
                if initial_state == "TOMBSTONED":
                    raise DocumentTombstonedError("Document tombstoned before execution.")
                if initial_state == "LEASE_LOST":
                    raise LeaseLostError("Lease lost before execution.")

                job_type = job.job_type.strip().upper()
                if job_type == "ANALYZE":
                    intake = self.run_intake_and_promote(
                        job=job,
                        staging_dir=staging_dir,
                        on_heartbeat=on_heartbeat,
                        is_cancelled=is_cancelled,
                    )
                    if not intake.ok:
                        return "FAILED"

                    handler = self.handlers.get("ANALYZE")
                    if handler is None:
                        return self._mark_job_terminal_failed(
                            job=job,
                            error_code="PIPELINE_STAGE_NOT_IMPLEMENTED",
                            audit_action="JOB_STAGE_NOT_IMPLEMENTED",
                        )

                    stage_pdf = intake.verified_path or intake.promoted_path
                    assert stage_pdf is not None
                    ctx = StageContext(
                        job=job,
                        document_id=job.document_id,
                        pdf_path=stage_pdf,
                        staging_dir=staging_dir,
                        config=self.config,
                        store=self.store,
                        session_factory=self.session_factory,
                        on_heartbeat=on_heartbeat,
                        is_cancelled=is_cancelled,
                        page_count=intake.page_count,
                    )
                    handler_outcome = handler(ctx)
                    if handler_outcome in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        return str(handler_outcome)
                    return self._mark_job_succeeded(job=job)

                if job_type == "EXPORT":
                    handler = self.handlers.get("EXPORT")
                    if handler is None:
                        return self._mark_job_terminal_failed(
                            job=job,
                            error_code="PIPELINE_STAGE_NOT_IMPLEMENTED",
                            audit_action="JOB_STAGE_NOT_IMPLEMENTED",
                        )

                    with self.session_factory() as db:
                        doc = db.get(DocumentORM, job.document_id)
                        if doc is None or doc.deleted_at is not None:
                            raise DocumentTombstonedError("Document tombstoned before EXPORT.")
                        state_now = check_attempt_state(
                            self.session_factory, job.id, job.document_id, job.attempt
                        )
                        if state_now == "TOMBSTONED":
                            raise DocumentTombstonedError("Document tombstoned before EXPORT.")
                        if state_now == "LEASE_LOST":
                            raise LeaseLostError("Lease lost before EXPORT.")
                        doc_storage_path = doc.storage_path
                        doc_sha256 = doc.sha256_checksum
                        page_count = int(doc.page_count or 0)

                    try:
                        _, expected_original = self._resolve_originals_dir_and_dest(job.document_id)
                    except TerminalJobError as exc:
                        raise TerminalJobError(
                            "PDF_CORRUPTED",
                            "Promoted original PDF failed path or symlink verification before EXPORT.",
                        ) from exc

                    raw_existing = Path(doc_storage_path) if doc_storage_path else Path("")
                    if (
                        not doc_storage_path
                        or ".." in raw_existing.parts
                        or raw_existing.is_symlink()
                        or self.store._has_symlink_component_under(
                            self.store.storage_root, raw_existing
                        )
                        or raw_existing.resolve() != expected_original
                    ):
                        raise TerminalJobError(
                            "PDF_CORRUPTED",
                            "Promoted original PDF path failed hygiene verification before EXPORT.",
                        )

                    verified_snapshot, _, orig_sha_ok = self._stage_verified_snapshot_from_path(
                        source_path=expected_original,
                        staging_dir=staging_dir,
                        expected_sha256=doc_sha256,
                        snapshot_prefix="export_original",
                        missing_error_code="PDF_CORRUPTED",
                        symlink_error_code="PDF_CORRUPTED",
                    )
                    if not orig_sha_ok:
                        self.store.delete_file_quiet(verified_snapshot)
                        raise TerminalJobError(
                            "PDF_CORRUPTED",
                            "Promoted original PDF SHA-256 checksum mismatch before EXPORT.",
                        )

                    ctx = StageContext(
                        job=job,
                        document_id=job.document_id,
                        pdf_path=verified_snapshot,
                        staging_dir=staging_dir,
                        config=self.config,
                        store=self.store,
                        session_factory=self.session_factory,
                        on_heartbeat=on_heartbeat,
                        is_cancelled=is_cancelled,
                        page_count=page_count,
                    )
                    handler_outcome = handler(ctx)
                    if handler_outcome in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        return str(handler_outcome)
                    return self._mark_job_succeeded(job=job)

                return self._mark_job_terminal_failed(
                    job=job,
                    error_code="UNSUPPORTED_JOB_TYPE",
                    audit_action="JOB_UNSUPPORTED_TYPE",
                )
        except DocumentTombstonedError as exc:
            self.logger.info(
                "job_cancelled_tombstone job_id=%s document_id=%s attempt=%d",
                job.id,
                job.document_id,
                job.attempt,
            )
            if exc.already_committed:
                return "CANCELLED"
            try:
                return self._mark_job_cancelled_tombstoned(job=job)
            except LeaseLostError:
                return "LEASE_LOST"
        except LeaseLostError:
            self.logger.warning(
                "job_attempt_aborted_lease_lost job_id=%s document_id=%s attempt=%d",
                job.id,
                job.document_id,
                job.attempt,
            )
            return "LEASE_LOST"
        except SandboxCancelledError:
            state_cancel = abort_state["reason"] or check_attempt_state(
                self.session_factory, job.id, job.document_id, job.attempt
            )
            if state_cancel == "TOMBSTONED":
                self.logger.info(
                    "job_cancelled_tombstone job_id=%s document_id=%s attempt=%d",
                    job.id,
                    job.document_id,
                    job.attempt,
                )
                try:
                    return self._mark_job_cancelled_tombstoned(job=job)
                except LeaseLostError:
                    return "LEASE_LOST"
            self.logger.warning(
                "job_attempt_aborted_lease_lost job_id=%s document_id=%s attempt=%d",
                job.id,
                job.document_id,
                job.attempt,
            )
            return "LEASE_LOST"
        except TerminalJobError as exc:
            self.logger.warning(
                "job_terminal_error job_id=%s document_id=%s attempt=%d error_code=%s",
                job.id,
                job.document_id,
                job.attempt,
                exc.error_code,
            )
            return self._mark_job_terminal_failed(
                job=job,
                error_code=exc.error_code,
                audit_action="JOB_TERMINAL_FAILED",
            )
        except (
            SandboxTimeoutError,
            SandboxMemoryLimitError,
            SandboxExecutionError,
            SubprocessSandboxError,
        ) as exc:
            return self._handle_transient_failure(job=job, error_code=exc.error_code)
        except Exception as exc:
            err_code = f"WORKER_RUNTIME_ERROR:{type(exc).__name__}"
            return self._handle_transient_failure(job=job, error_code=err_code)

    def run_once(self) -> Optional[str]:
        """Reap expired leases, claim at most one ready job, and process it."""
        with self.session_factory() as db:
            self.reap_stale_leases(db)
            claimed = self.claim_next_job(db)

        if claimed is None:
            return None
        return self.process_job(claimed)

    def run_forever(self, *, install_signal_handlers: bool = True) -> None:
        """Continuously poll and execute queued jobs until stopped or signalled."""
        if install_signal_handlers and threading.current_thread() is threading.main_thread():

            def _handle_signal(signum: int, _frame: Any) -> None:
                self.logger.info("worker_signal_received signum=%d", signum)
                self.stop()

            signal.signal(signal.SIGTERM, _handle_signal)
            signal.signal(signal.SIGINT, _handle_signal)

        self.logger.info(
            "worker_started env=%s concurrency=%d lease_seconds=%d",
            self.config.app_env,
            self.config.worker_concurrency,
            self.lease_seconds,
        )
        while not self._stop_event.is_set():
            try:
                outcome = self.run_once()
            except Exception as exc:
                self.logger.error("worker_loop_error exc_type=%s", type(exc).__name__)
                self._stop_event.wait(timeout=self.poll_interval_seconds)
                continue

            if outcome is None:
                self._stop_event.wait(timeout=self.poll_interval_seconds)

        self.logger.info("worker_stopped")


def main() -> None:
    """Entrypoint for `python -m app.worker.runner`."""
    from app.worker.stages import handle_analyze, handle_export

    cfg = get_config()
    configure_global_logging(level=logging.INFO, scrub_pii=cfg.safe_logging)
    cfg.validate_startup_security(
        require_jwt=False,
        require_ml_token=True,
        require_database_url=True,
        require_cookie_secure=False,
    )

    store = LocalDocumentStore(
        storage_root=cfg.storage_root,
        temp_storage_dir=cfg.temp_storage_dir,
    )
    store.ensure_dirs()

    engine = create_db_engine(cfg.database_url)
    session_factory = create_session_factory(engine)
    runner = WorkerRunner(
        config=cfg,
        session_factory=session_factory,
        store=store,
        handlers={
            "ANALYZE": handle_analyze,
            "EXPORT": handle_export,
        },
    )
    try:
        runner.run_forever(install_signal_handlers=True)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
