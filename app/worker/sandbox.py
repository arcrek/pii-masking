"""Subprocess isolation sandbox for untrusted PDF/OCR execution (OPS-03*).

Guarantees:
- Never forks the worker process; always spawns via `subprocess.Popen(..., start_new_session=True)`.
- Strictly allowlisted environment: `PYTHONPATH` is pinned exclusively to the trusted
  application root, protected runtime guards cannot be overridden, and `extra_safe_env`
  only permits keys in `EXTRA_ENV_ALLOWLIST`.
- Exclusive per-attempt staging directory aligned with `LocalDocumentStore` retention layout
  (`temp_storage_dir / job_id / f"attempt_{attempt}_{nonce}"`) with symlink/traversal guards
  and guaranteed `finally` cleanup without following symlinks.
- Non-blocking monitoring loop enforcing wall-clock timeout, process-tree RSS memory cap
  via `psutil`, periodic lease heartbeats, and cooperative cancellation checks.
- Process-group `SIGKILL` (`os.killpg`) BEFORE reaping `proc.wait()` on EVERY exit path
  (including normal exit code 0) so no surviving grandchild or zombie ever outlives a job.
"""

from __future__ import annotations

import errno
import os
import re
import selectors
import signal
import subprocess
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Sequence

import psutil

from config.logger import get_logger, scrub_log_text

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_DEFAULT_PATH = "/usr/local/bin:/usr/bin:/bin"
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_MAX_CAPTURED_STREAM_BYTES = 2 * 1024 * 1024  # 2 MiB per stream ceiling to protect worker RAM

# Strict allowlist of optional non-secret extension environment variables.
EXTRA_ENV_ALLOWLIST: frozenset[str] = frozenset(
    {
        "TESSDATA_PREFIX",
        "LC_CTYPE",
    }
)
PROTECTED_ENV_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "HOME",
        "PYTHONPATH",
        "MALLOC_ARENA_MAX",
        "OPENBLAS_NUM_THREADS",
        "OMP_THREAD_LIMIT",
        "PYTHONUNBUFFERED",
        "PYTHONDONTWRITEBYTECODE",
    }
)

_LOGGER = get_logger("app.worker.sandbox", scrub_pii=True)
_HAS_WAITID_NOWAIT = all(
    hasattr(os, attr) for attr in ("waitid", "P_PID", "WEXITED", "WNOHANG", "WNOWAIT")
)


class SubprocessSandboxError(RuntimeError):
    """Base exception for isolated worker subprocess failures."""

    default_error_code = "SUBPROCESS_SANDBOX_ERROR"

    def __init__(
        self,
        message: str,
        *,
        error_code: Optional[str] = None,
        returncode: Optional[int] = None,
        peak_rss_mb: Optional[float] = None,
        elapsed_seconds: Optional[float] = None,
        stderr_excerpt: str = "",
    ) -> None:
        self.error_code = error_code or self.default_error_code
        self.message = scrub_log_text(message, scrub_pii=True)
        self.returncode = returncode
        self.peak_rss_mb = peak_rss_mb
        self.elapsed_seconds = elapsed_seconds
        self.stderr_excerpt = scrub_log_text(stderr_excerpt, scrub_pii=True)[:500]
        super().__init__(f"{self.error_code}: {self.message}")


class SandboxTimeoutError(SubprocessSandboxError):
    """Raised when an isolated subprocess exceeds its wall-clock timeout."""

    default_error_code = "SUBPROCESS_TIMEOUT"


class SandboxMemoryLimitError(SubprocessSandboxError):
    """Raised when an isolated subprocess process tree exceeds its RSS memory cap."""

    default_error_code = "SUBPROCESS_MEMORY_EXCEEDED"


class SandboxCancelledError(SubprocessSandboxError):
    """Raised when a job is cancelled or its document is tombstoned mid-execution."""

    default_error_code = "JOB_CANCELLED"


class SandboxExecutionError(SubprocessSandboxError):
    """Raised when an isolated subprocess exits with a non-zero exit code."""

    default_error_code = "SUBPROCESS_FAILED"


@dataclass(frozen=True)
class SandboxResult:
    """Outcome of a cleanly exited isolated subprocess."""

    returncode: int
    stdout: str
    stderr: str
    peak_rss_mb: float
    elapsed_seconds: float


def validate_safe_job_id(job_id: str) -> str:
    """Validate that a job identifier cannot introduce path traversal or control characters."""
    if not isinstance(job_id, str) or not _SAFE_ID_RE.fullmatch(job_id):
        raise ValueError("Invalid job_id for staging directory.")
    return job_id


def build_scrubbed_env(
    extra_safe_env: Optional[Mapping[str, str]] = None,
    *,
    tmp_dir: Optional[Path] = None,
    home_dir: Optional[Path] = None,
) -> Dict[str, str]:
    """Construct a strict allowlist-only environment for isolated worker subprocesses.

    - Strips all secrets (`DATABASE_URL`, `JWT_SECRET_KEY`, `ML_SERVICE_TOKEN`,
      `POSTGRES_*`, tokens, keys) and all non-allowlisted host environment variables.
    - Pins `PYTHONPATH` exclusively to the trusted application root (never inherits
      arbitrary host `PYTHONPATH` entries).
    - Only permits `extra_safe_env` keys in `EXTRA_ENV_ALLOWLIST` and never allows
      overriding `PROTECTED_ENV_KEYS`.
    """
    resolved_tmp = str(tmp_dir) if tmp_dir is not None else (os.environ.get("TMPDIR") or "/tmp")
    resolved_home = str(home_dir) if home_dir is not None else resolved_tmp

    env: Dict[str, str] = {
        "PATH": os.environ.get("PATH") or _DEFAULT_PATH,
        "LANG": os.environ.get("LANG") or "C.UTF-8",
        "LC_ALL": os.environ.get("LC_ALL") or "C.UTF-8",
        "TMPDIR": resolved_tmp,
        "HOME": resolved_home,
        "PYTHONPATH": _PROJECT_ROOT,
        "MALLOC_ARENA_MAX": "2",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_THREAD_LIMIT": "1",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    if extra_safe_env:
        for raw_key, raw_val in extra_safe_env.items():
            key = str(raw_key).strip()
            if not key or key in PROTECTED_ENV_KEYS or key not in EXTRA_ENV_ALLOWLIST:
                raise ValueError(f"Disallowed extra environment variable: {key!r}")
            val = str(raw_val)
            if "\x00" in val or "\n" in val or "\r" in val:
                raise ValueError(f"Invalid control character in environment variable: {key!r}")
            env[key] = val

    return env


def _cleanup_dir_safe(root_dir: Path) -> int:
    """Recursively remove a staging directory without ever following symlinks.

    Returns the count of entries that failed to remove (0 means complete cleanup).
    """
    if not root_dir.exists() and not root_dir.is_symlink():
        return 0
    if root_dir.is_symlink():
        try:
            root_dir.unlink()
            return 0
        except OSError:
            return 1

    errors = 0
    for current, dirs, files in os.walk(root_dir, topdown=False, followlinks=False):
        current_path = Path(current)
        for fname in files:
            fpath = current_path / fname
            try:
                fpath.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                errors += 1
        for dname in dirs:
            dpath = current_path / dname
            try:
                if dpath.is_symlink():
                    dpath.unlink()
                else:
                    dpath.rmdir()
            except FileNotFoundError:
                pass
            except OSError:
                errors += 1
    try:
        root_dir.rmdir()
    except FileNotFoundError:
        pass
    except OSError:
        errors += 1
    return errors


def _validate_staging_dir(staging_dir: Path) -> Path:
    """Ensure staging directory path is traversal-free, non-symlink, and exists."""
    raw = Path(staging_dir)
    if ".." in raw.parts:
        raise ValueError("Staging directory path must not contain '..'.")
    if raw.is_symlink():
        raise ValueError("Staging directory must not be a symlink.")
    raw.mkdir(parents=True, exist_ok=True)
    resolved = raw.resolve()
    if not resolved.is_dir():
        raise ValueError("Staging path is not a directory.")
    try:
        os.chmod(resolved, 0o700)
    except OSError:
        pass
    return resolved


@contextmanager
def job_staging_dir(
    temp_storage_dir: Path,
    job_id: str,
    *,
    attempt: int = 0,
) -> Iterator[Path]:
    """Create an exclusive per-attempt staging directory and guarantee cleanup in `finally`.

    Layout: `<temp_storage_dir>/<job_id>/attempt_<attempt>_<nonce>` so concurrent attempts
    never collide and retention (`LocalDocumentStore.purge_document_artifacts`) sweeps the
    same `<temp_storage_dir>/<job_id>` parent directory on tombstone delete.
    """
    safe_job_id = validate_safe_job_id(job_id)
    if int(attempt) < 0:
        raise ValueError("attempt must be >= 0.")
    base_raw = Path(temp_storage_dir)
    if ".." in base_raw.parts or base_raw.is_symlink():
        raise ValueError("Invalid temp_storage_dir.")
    base_raw.mkdir(parents=True, exist_ok=True)
    base_resolved = base_raw.resolve()

    resolved_parent: Optional[Path] = None
    resolved_attempt: Optional[Path] = None
    for _ in range(8):
        job_parent = base_resolved / safe_job_id
        if job_parent.is_symlink():
            raise ValueError("Job staging parent directory must not be a symlink.")
        try:
            job_parent.mkdir(exist_ok=True)
            candidate_parent = job_parent.resolve()
            if not candidate_parent.is_relative_to(base_resolved):
                raise ValueError("Job staging parent escapes temp_storage_dir.")

            attempt_name = f"attempt_{int(attempt)}_{uuid.uuid4().hex[:8]}"
            attempt_dir = candidate_parent / attempt_name
            attempt_dir.mkdir(mode=0o700, exist_ok=False)
            candidate_attempt = attempt_dir.resolve()
            if not candidate_attempt.is_relative_to(candidate_parent):
                raise ValueError("Attempt staging directory escapes job staging parent.")
            resolved_parent = candidate_parent
            resolved_attempt = candidate_attempt
            break
        except (FileNotFoundError, FileExistsError):
            # Sibling attempt concurrently removed empty parent dir or nonce collided; retry
            continue

    if resolved_parent is None or resolved_attempt is None:
        raise RuntimeError("Failed to create exclusive per-attempt staging directory.")

    try:
        os.chmod(resolved_attempt, 0o700)
    except OSError:
        pass

    try:
        yield resolved_attempt
    finally:
        cleanup_errors = _cleanup_dir_safe(resolved_attempt)
        if cleanup_errors > 0:
            _LOGGER.warning(
                "staging_cleanup_incomplete job_id=%s attempt=%d failed_entries=%d",
                safe_job_id,
                int(attempt),
                cleanup_errors,
            )
        # Best-effort remove empty job parent dir (leaves intact if concurrent attempt is active)
        try:
            if resolved_parent.is_dir() and not resolved_parent.is_symlink():
                resolved_parent.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):
                _LOGGER.warning(
                    "staging_parent_cleanup_error job_id=%s errno=%s",
                    safe_job_id,
                    exc.errno,
                )


def _measure_tree_rss_and_pids(root_pid: int) -> tuple[int, set[int]]:
    """Sum RSS bytes and collect descendant PIDs for root_pid via psutil."""
    total_rss = 0
    descendant_pids: set[int] = set()
    try:
        root = psutil.Process(root_pid)
        children = root.children(recursive=True)
        procs = [root, *children]
        descendant_pids.update(child.pid for child in children)
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return 0, descendant_pids

    for proc in procs:
        try:
            total_rss += int(proc.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return total_rss, descendant_pids


def _collect_pgid_children_of_self(pgid: int) -> set[int]:
    """Find any direct children of this process belonging to `pgid` (e.g. orphans reparented to PID 1)."""
    found: set[int] = set()
    try:
        me = psutil.Process(os.getpid())
        for child in me.children(recursive=False):
            try:
                if os.getpgid(child.pid) == pgid:
                    found.add(child.pid)
            except (ProcessLookupError, PermissionError, OSError):
                continue
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    return found


def _leader_has_exited_without_reaping(pid: int) -> bool:
    """Return True if child `pid` has exited, leaving it unreaped so its PGID stays pinned."""
    if _HAS_WAITID_NOWAIT:
        try:
            info = os.waitid(
                os.P_PID,
                pid,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )
            return info is not None
        except ChildProcessError:
            return True
    try:
        proc = psutil.Process(pid)
        return proc.status() == psutil.STATUS_ZOMBIE
    except psutil.ZombieProcess:
        return True
    except psutil.NoSuchProcess:
        return True
    except psutil.AccessDenied:
        return False


def _kill_process_group_only(
    proc: subprocess.Popen[bytes],
    observed_descendants: set[int],
) -> None:
    """Kill the entire process group with SIGKILL BEFORE reaping `proc`."""
    try:
        root = psutil.Process(proc.pid)
        observed_descendants.update(child.pid for child in root.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        pass
    observed_descendants.update(_collect_pgid_children_of_self(proc.pid))

    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        try:
            proc.kill()
        except OSError:
            pass
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def _reap_reparented_descendants(descendant_pids: set[int], pgid: int) -> None:
    """Reap any killed descendants reparented to this process (when running as PID 1 / subreaper)."""
    targets = set(descendant_pids) | _collect_pgid_children_of_self(pgid)
    if not targets:
        return
    deadline = time.monotonic() + 1.0
    remaining = set(targets)
    while remaining and time.monotonic() < deadline:
        still_waiting: set[int] = set()
        for dpid in list(remaining):
            try:
                waited_pid, _ = os.waitpid(dpid, os.WNOHANG)
                if waited_pid == 0:
                    still_waiting.add(dpid)
            except ChildProcessError:
                pass
            except OSError:
                pass
        remaining = still_waiting
        if remaining:
            time.sleep(0.02)


def _kill_and_reap_process_group(
    proc: subprocess.Popen[bytes],
    observed_descendants: set[int],
) -> int:
    """Kill the entire subprocess process group BEFORE reaping the leader and descendants."""
    _kill_process_group_only(proc, observed_descendants)
    try:
        returncode = proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        returncode = proc.wait(timeout=5.0)
    _reap_reparented_descendants(observed_descendants, proc.pid)
    return returncode


def _drain_fd_nonblocking(fd: int, buf: bytearray, max_bytes: int) -> bool:
    """Read available bytes from a non-blocking pipe fd; returns False on EOF."""
    while True:
        try:
            chunk = os.read(fd, 8192)
        except BlockingIOError:
            return True
        except OSError:
            return False
        if not chunk:
            return False
        remaining = max_bytes - len(buf)
        if remaining > 0:
            buf.extend(chunk[:remaining])


def run_isolated_subprocess(
    cmd: Sequence[str],
    *,
    staging_dir: Path,
    timeout_seconds: float,
    max_rss_mb: float,
    poll_interval_seconds: float = 0.2,
    heartbeat_interval_seconds: float = 30.0,
    cancel_check_interval_seconds: float = 5.0,
    on_heartbeat: Optional[Callable[[], Any]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    extra_env: Optional[Mapping[str, str]] = None,
) -> SandboxResult:
    """Execute a command in a scrubbed, process-group-isolated subprocess with hard guardrails."""
    if not cmd or not all(isinstance(part, str) and part for part in cmd):
        raise ValueError("cmd must be a non-empty sequence of non-empty strings.")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be > 0.")
    if max_rss_mb <= 0:
        raise ValueError("max_rss_mb must be > 0.")
    if poll_interval_seconds <= 0:
        raise ValueError("poll_interval_seconds must be > 0.")

    resolved_staging = _validate_staging_dir(staging_dir)
    scrubbed_env = build_scrubbed_env(
        extra_safe_env=extra_env,
        tmp_dir=resolved_staging,
        home_dir=resolved_staging,
    )

    max_rss_bytes = int(max_rss_mb * 1024 * 1024)
    start_ts = time.monotonic()
    last_heartbeat = start_ts
    last_cancel_check = start_ts
    peak_rss_bytes = 0
    observed_descendants: set[int] = set()
    reaped = False

    stdout_buf = bytearray()
    stderr_buf = bytearray()
    selector = selectors.DefaultSelector()
    proc: Optional[subprocess.Popen[bytes]] = None

    try:
        proc = subprocess.Popen(
            list(cmd),
            start_new_session=True,
            env=scrubbed_env,
            cwd=str(resolved_staging),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            close_fds=True,
        )
        assert proc.stdout is not None and proc.stderr is not None
        stdout_fd = proc.stdout.fileno()
        stderr_fd = proc.stderr.fileno()
        os.set_blocking(stdout_fd, False)
        os.set_blocking(stderr_fd, False)
        selector.register(stdout_fd, selectors.EVENT_READ, data=stdout_buf)
        selector.register(stderr_fd, selectors.EVENT_READ, data=stderr_buf)

        while True:
            now = time.monotonic()
            elapsed = now - start_ts

            # 1. Measure process-tree RSS & record descendants
            rss_bytes, desc_pids = _measure_tree_rss_and_pids(proc.pid)
            observed_descendants.update(desc_pids)
            if rss_bytes > peak_rss_bytes:
                peak_rss_bytes = rss_bytes
            if rss_bytes > max_rss_bytes:
                _kill_and_reap_process_group(proc, observed_descendants)
                reaped = True
                raise SandboxMemoryLimitError(
                    f"Subprocess RSS {rss_bytes / (1024 * 1024):.1f} MiB exceeded cap {max_rss_mb:.1f} MiB.",
                    peak_rss_mb=peak_rss_bytes / (1024 * 1024),
                    elapsed_seconds=elapsed,
                    stderr_excerpt=stderr_buf.decode("utf-8", errors="replace"),
                )

            # 2. Enforce wall-clock timeout
            if elapsed >= timeout_seconds:
                _kill_and_reap_process_group(proc, observed_descendants)
                reaped = True
                raise SandboxTimeoutError(
                    f"Subprocess exceeded wall-clock timeout of {timeout_seconds:.2f}s.",
                    peak_rss_mb=peak_rss_bytes / (1024 * 1024),
                    elapsed_seconds=elapsed,
                    stderr_excerpt=stderr_buf.decode("utf-8", errors="replace"),
                )

            # 3. Periodic lease heartbeat
            if on_heartbeat is not None and (now - last_heartbeat) >= heartbeat_interval_seconds:
                on_heartbeat()
                last_heartbeat = now

            # 4. Periodic tombstone / cancellation check
            if is_cancelled is not None and (now - last_cancel_check) >= cancel_check_interval_seconds:
                last_cancel_check = now
                if is_cancelled():
                    _kill_and_reap_process_group(proc, observed_descendants)
                    reaped = True
                    raise SandboxCancelledError(
                        "Subprocess terminated due to job cancellation or document deletion.",
                        peak_rss_mb=peak_rss_bytes / (1024 * 1024),
                        elapsed_seconds=elapsed,
                    )

            # 5. Detect leader exit WITHOUT reaping so PGID stays pinned until grandchildren die
            if _leader_has_exited_without_reaping(proc.pid):
                # Drain any already-buffered output first
                for key in list(selector.get_map().values()):
                    _drain_fd_nonblocking(int(key.fd), key.data, _MAX_CAPTURED_STREAM_BYTES)
                # Kill any surviving grandchildren in the process group BEFORE reaping leader
                _kill_process_group_only(proc, observed_descendants)
                # Drain any remaining pipe bytes now that all pipe writers are terminated
                for key in list(selector.get_map().values()):
                    _drain_fd_nonblocking(int(key.fd), key.data, _MAX_CAPTURED_STREAM_BYTES)
                    selector.unregister(key.fd)
                break

            # 6. Compute bounded wait slice until next poll / timeout / heartbeat / cancel check
            wait_candidates = [poll_interval_seconds, max(0.01, timeout_seconds - elapsed)]
            if on_heartbeat is not None:
                wait_candidates.append(
                    max(0.01, heartbeat_interval_seconds - (now - last_heartbeat))
                )
            if is_cancelled is not None:
                wait_candidates.append(
                    max(0.01, cancel_check_interval_seconds - (now - last_cancel_check))
                )
            wait_slice = min(wait_candidates)

            if selector.get_map():
                events = selector.select(timeout=wait_slice)
                for key, _ in events:
                    still_open = _drain_fd_nonblocking(
                        int(key.fd), key.data, _MAX_CAPTURED_STREAM_BYTES
                    )
                    if not still_open:
                        selector.unregister(key.fd)
            else:
                time.sleep(wait_slice)

        # Reap leader (preserving exact exit status) and any reparented descendants
        returncode = proc.wait(timeout=5.0)
        reaped = True
        _reap_reparented_descendants(observed_descendants, proc.pid)

        elapsed_final = time.monotonic() - start_ts
        peak_rss_mb = peak_rss_bytes / (1024 * 1024)
        stdout_text = stdout_buf.decode("utf-8", errors="replace")
        stderr_text = stderr_buf.decode("utf-8", errors="replace")

        if returncode != 0:
            raise SandboxExecutionError(
                f"Subprocess exited with code {returncode}.",
                returncode=returncode,
                peak_rss_mb=peak_rss_mb,
                elapsed_seconds=elapsed_final,
                stderr_excerpt=stderr_text,
            )

        return SandboxResult(
            returncode=returncode,
            stdout=stdout_text,
            stderr=stderr_text,
            peak_rss_mb=peak_rss_mb,
            elapsed_seconds=elapsed_final,
        )
    finally:
        try:
            selector.close()
        except Exception:
            pass
        if proc is not None:
            if not reaped:
                try:
                    _kill_and_reap_process_group(proc, observed_descendants)
                except Exception:
                    pass
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
