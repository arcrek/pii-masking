"""Unit and integration tests for OPS-03* worker sandbox, deep PDF intake, and queue runner."""

from __future__ import annotations

import ast
import datetime
import hashlib
import json
import os
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

import fitz
import psutil
import pymupdf
import yaml
from sqlalchemy import select

from app.db.models import AuditLogORM, Base, DocumentORM, JobORM, UserORM
from app.db.session import create_db_engine, create_session_factory
from app.storage.local_store import LocalDocumentStore
from app.worker.intake_validator import validate_pdf_file
from app.worker.runner import (
    ClaimedJob,
    LeaseLostError,
    StageContext,
    WorkerRunner,
    check_attempt_state,
    is_tombstoned_or_cancelled,
    renew_lease,
)
from app.worker.sandbox import (
    SandboxCancelledError,
    SandboxExecutionError,
    SandboxMemoryLimitError,
    SandboxTimeoutError,
    build_scrubbed_env,
    job_staging_dir,
    run_isolated_subprocess,
)
from config.system_config import SystemConfig


def _create_valid_pdf(path: Path, *, pages: int = 2) -> bytes:
    doc = fitz.open()
    try:
        for idx in range(pages):
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 72), f"Sample clean page {idx + 1}")
        doc.save(str(path))
    finally:
        doc.close()
    return path.read_bytes()


def _create_encrypted_pdf(path: Path) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "Encrypted test document")
        doc.save(
            str(path),
            encryption=fitz.PDF_ENCRYPT_AES_256,
            user_pw="user-pass-123",
            owner_pw="owner-pass-456",
        )
    finally:
        doc.close()
    return path.read_bytes()


def _create_repaired_pdf(path: Path) -> bytes:
    """Create a malformed PDF with a broken xref offset that PyMuPDF must repair on open."""
    raw = _create_valid_pdf(path, pages=1)
    # Corrupt startxref byte offset so MuPDF triggers its repair parser (is_repaired == True)
    marker = b"startxref\n"
    idx = raw.rfind(marker)
    assert idx != -1
    broken = raw[: idx + len(marker)] + b"99999999\n%%EOF\n"
    path.write_bytes(broken)
    return broken


def _create_stream_inflation_bomb_pdf(path: Path, *, uncompressed_mb: int = 12) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "Stream bomb test")
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, b"\x00" * (uncompressed_mb * 1024 * 1024), compress=True)
        doc.save(str(path), garbage=0, deflate=True)
    finally:
        doc.close()
    return path.read_bytes()


def _create_chained_filter_bomb_pdf(path: Path) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "Chained filter bomb")
        xref = doc.get_new_xref()
        inner = zlib.compress(b"\x00" * 4096)
        outer = zlib.compress(inner)
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, outer, compress=False)
        doc.xref_set_key(xref, "Filter", "[/FlateDecode /FlateDecode]")
        doc.save(str(path), garbage=0, deflate=False)
    finally:
        doc.close()
    return path.read_bytes()


def _create_truncated_flate_pdf(path: Path) -> bytes:
    """Create a PDF containing a valid zlib header whose FlateDecode payload is truncated before EOF."""
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "Truncated flate test")
        xref = doc.get_new_xref()
        # Produce an incomplete zlib stream (valid header + partial deflate block, missing EOF/adler32)
        comp = zlib.compressobj(level=6)
        partial = comp.compress(b"A" * 4096) + comp.flush(zlib.Z_SYNC_FLUSH)
        assert len(partial) > 6
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, partial, compress=False)
        doc.xref_set_key(xref, "Filter", "/FlateDecode")
        doc.save(str(path), garbage=0, deflate=False)
    finally:
        doc.close()
    return path.read_bytes()


def _create_lzw_filter_pdf(path: Path) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "LZW filter test")
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, b"\x80\x00\x01", compress=False)
        doc.xref_set_key(xref, "Filter", "/LZWDecode")
        doc.save(str(path), garbage=0, deflate=False)
    finally:
        doc.close()
    return path.read_bytes()


def _create_empty_flate_pdf(path: Path) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "Empty flate test")
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, b"", compress=False)
        doc.xref_set_key(xref, "Filter", "/FlateDecode")
        doc.save(str(path), garbage=0, deflate=False)
    finally:
        doc.close()
    return path.read_bytes()


def _create_indirect_filter_pdf(path: Path) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "Indirect filter test")
        filter_xref = doc.get_new_xref()
        doc.update_object(filter_xref, "/FlateDecode")
        stream_xref = doc.get_new_xref()
        doc.update_object(stream_xref, "<< >>")
        doc.update_stream(stream_xref, zlib.compress(b"hello"), compress=False)
        doc.xref_set_key(stream_xref, "Filter", f"{filter_xref} 0 R")
        doc.save(str(path), garbage=0, deflate=False)
    finally:
        doc.close()
    return path.read_bytes()


def _create_prefix_spoof_filter_pdf(path: Path) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "Prefix spoof filter test")
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, zlib.compress(b"hello"), compress=False)
        doc.xref_set_key(xref, "Filter", "/FlateDecodeEvil")
        doc.save(str(path), garbage=0, deflate=False)
    finally:
        doc.close()
    return path.read_bytes()


def _create_crypt_flate_chained_pdf(path: Path) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "Crypt + Flate chained filter test")
        xref = doc.get_new_xref()
        doc.update_object(xref, "<< >>")
        doc.update_stream(xref, zlib.compress(b"hello"), compress=False)
        doc.xref_set_key(xref, "Filter", "[/Crypt /FlateDecode]")
        doc.save(str(path), garbage=0, deflate=False)
    finally:
        doc.close()
    return path.read_bytes()


def _create_zero_dim_image_pdf(path: Path) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_image(fitz.Rect(0, 0, 50, 50), stream=_build_1bit_png_bytes(64, 32))
        for img in page.get_images(full=True):
            doc.xref_set_key(int(img[0]), "Width", "0")
        doc.save(str(path), garbage=0)
    finally:
        doc.close()
    return path.read_bytes()


def _build_1bit_png_bytes(width: int, height: int) -> bytes:
    """Create a tiny compressed 1-bit grayscale PNG with arbitrary dimensions."""
    assert width % 8 == 0

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    row = b"\x00" + (b"\xaa" * (width // 8))
    compressed = zlib.compress(row * height, level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", compressed)
        + _chunk(b"IEND", b"")
    )


def _create_image_pixel_bomb_pdf(path: Path, *, width: int = 8000, height: int = 7000) -> bytes:
    png_bytes = _build_1bit_png_bytes(width, height)
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_image(fitz.Rect(0, 0, 200, 200), stream=png_bytes)
        doc.save(str(path))
    finally:
        doc.close()
    return path.read_bytes()


def _create_xref_bomb_pdf(path: Path, *, extra_xrefs: int = 30) -> bytes:
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), "Xref bomb test")
        for _ in range(extra_xrefs):
            xref = doc.get_new_xref()
            doc.update_object(xref, "<< /Type /Dummy >>")
        doc.save(str(path), garbage=0)
    finally:
        doc.close()
    return path.read_bytes()


def _wait_for_pid_gone(pid: int, *, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not psutil.pid_exists(pid):
            return True
        time.sleep(0.03)
    return not psutil.pid_exists(pid)


def _setup_worker_env(tmp_dir: str, **runner_kwargs):
    root = Path(tmp_dir)
    storage_root = root / "private"
    temp_dir = root / "temp"
    db_path = root / "worker_test.db"

    cfg = SystemConfig(
        app_env="test",
        storage_root=storage_root,
        temp_storage_dir=temp_dir,
        max_file_size_mb=25,
        max_pdf_pages=100,
        job_timeout_seconds=60,
        safe_logging=True,
    )
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    with session_factory() as db:
        db.add(
            UserORM(
                id="u-worker-test-1",
                username="worker_tester",
                password_hash="not-used-in-worker-test",
                role="reviewer",
                is_active=True,
            )
        )
        db.commit()

    store = LocalDocumentStore(storage_root=storage_root, temp_storage_dir=temp_dir)
    store.ensure_dirs()
    runner = WorkerRunner(
        config=cfg,
        session_factory=session_factory,
        store=store,
        **runner_kwargs,
    )
    return cfg, engine, session_factory, store, runner


def _seed_document_and_job(
    session_factory,
    store: LocalDocumentStore,
    *,
    doc_id: str,
    job_id: str,
    pdf_bytes: bytes,
    job_type: str = "ANALYZE",
    job_status: str = "QUEUED",
    doc_status: str = "PENDING_INTAKE",
    attempt: int = 0,
    max_attempts: int = 3,
    available_at: datetime.datetime | None = None,
    lease_expires_at: datetime.datetime | None = None,
    deleted_at: datetime.datetime | None = None,
    storage_path_override: Path | None = None,
    sha256_override: str | None = None,
) -> Path:
    now = datetime.datetime.now(datetime.timezone.utc)
    if storage_path_override is not None:
        target_path = storage_path_override
    else:
        target_path = store.temp_storage_dir / f"quarantine_{doc_id}.pdf"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(pdf_bytes)

    with session_factory() as db:
        db.add(
            DocumentORM(
                id=doc_id,
                owner_id="u-worker-test-1",
                original_filename="test_doc.pdf",
                file_size_bytes=len(pdf_bytes),
                sha256_checksum=sha256_override
                if sha256_override is not None
                else hashlib.sha256(pdf_bytes).hexdigest(),
                status=doc_status,
                page_count=0,
                storage_path=str(target_path),
                deleted_at=deleted_at,
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            JobORM(
                id=job_id,
                document_id=doc_id,
                job_type=job_type,
                status=job_status,
                attempt=attempt,
                max_attempts=max_attempts,
                available_at=available_at if available_at is not None else now,
                lease_expires_at=lease_expires_at,
                idempotency_key=f"{job_type.lower()}:{doc_id}:{job_id}",
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()
    return target_path


class TestSubprocessSandbox(unittest.TestCase):
    """Verify OPS-03* subprocess env allowlist, RSS kill, timeout/normal killpg, and staging."""

    def test_env_scrubbing_strict_allowlist_and_pinned_pythonpath(self) -> None:
        injected_env = {
            "DATABASE_URL": "postgresql+psycopg://u:super_secret_db_pw@db:5432/pii",
            "JWT_SECRET_KEY": "super-secret-jwt-key-value-never-pass-to-child",
            "ML_SERVICE_TOKEN": "super-secret-ml-token-never-pass-to-child",
            "POSTGRES_PASSWORD": "postgres-secret-password",
            "ARBITRARY_HOST_VAR": "should-not-leak-into-sandbox",
            "PYTHONPATH": "/tmp/untrusted_host_pythonpath:/opt/injected",
        }
        repo_root = str(Path(__file__).resolve().parent.parent)
        with (
            tempfile.TemporaryDirectory() as tmp_dir,
            mock.patch.dict(os.environ, injected_env, clear=False),
        ):
            staging = Path(tmp_dir) / "stage_env"
            res = run_isolated_subprocess(
                [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"],
                staging_dir=staging,
                timeout_seconds=10.0,
                max_rss_mb=512.0,
                extra_env={"TESSDATA_PREFIX": "/usr/share/tesseract-ocr/5/tessdata"},
            )
            child_env = json.loads(res.stdout)

            for forbidden_key in (
                "DATABASE_URL",
                "JWT_SECRET_KEY",
                "ML_SERVICE_TOKEN",
                "POSTGRES_PASSWORD",
                "ARBITRARY_HOST_VAR",
            ):
                self.assertNotIn(forbidden_key, child_env)

            # PYTHONPATH must be pinned exclusively to trusted app root (no host entries)
            self.assertEqual(child_env.get("PYTHONPATH"), repo_root)
            self.assertEqual(
                child_env.get("TESSDATA_PREFIX"), "/usr/share/tesseract-ocr/5/tessdata"
            )
            self.assertEqual(child_env.get("MALLOC_ARENA_MAX"), "2")
            self.assertEqual(child_env.get("OPENBLAS_NUM_THREADS"), "1")
            self.assertEqual(child_env.get("OMP_THREAD_LIMIT"), "1")
            self.assertEqual(child_env.get("TMPDIR"), str(staging.resolve()))
            self.assertEqual(child_env.get("HOME"), str(staging.resolve()))

            # Strict allowlist: reject arbitrary vars and protected overrides
            for bad_extra in (
                {"JWT_SECRET_KEY": "nope"},
                {"DATABASE_URL": "postgresql://nope"},
                {"ARBITRARY_NON_SECRET": "blocked"},
                {"PATH": "/evil/bin"},
                {"PYTHONPATH": "/evil/pkg"},
                {"MALLOC_ARENA_MAX": "99"},
                {"TESSDATA_PREFIX": "bad\nvalue"},
            ):
                with self.assertRaises(ValueError):
                    build_scrubbed_env(bad_extra)

    def test_real_rss_cap_kills_memory_hog_without_zombies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            staging = Path(tmp_dir) / "stage_rss"
            pid_file = staging / "child.pid"
            script = (
                "import os, pathlib, time; "
                f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
                "buf = bytearray(96 * 1024 * 1024); "
                "buf[:] = b'A' * len(buf); "
                "time.sleep(30)"
            )
            with self.assertRaises(SandboxMemoryLimitError) as ctx:
                run_isolated_subprocess(
                    [sys.executable, "-c", script],
                    staging_dir=staging,
                    timeout_seconds=15.0,
                    max_rss_mb=32.0,
                    poll_interval_seconds=0.05,
                )
            self.assertEqual(ctx.exception.error_code, "SUBPROCESS_MEMORY_EXCEEDED")
            self.assertGreater(ctx.exception.peak_rss_mb or 0.0, 32.0)

            if pid_file.is_file():
                child_pid = int(pid_file.read_text().strip())
                self.assertTrue(_wait_for_pid_gone(child_pid), "Killed child must be reaped")

    def test_real_timeout_kills_entire_process_group_including_grandchild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            staging = Path(tmp_dir) / "stage_timeout"
            pids_file = staging / "pids.json"
            gc_ready = staging / "gc.ready"
            # Wait deterministically until grandchild is running before writing pids_file
            script = (
                "import json, os, pathlib, subprocess, sys, time; "
                f"gc_ready = {str(gc_ready)!r}; "
                "gc = subprocess.Popen([sys.executable, '-c', "
                "f'import pathlib, time; pathlib.Path({gc_ready!r}).write_text(\"ok\"); time.sleep(60)']); "
                "deadline = time.monotonic() + 5.0; "
                "exec('while not pathlib.Path(gc_ready).is_file() and time.monotonic() < deadline: time.sleep(0.01)'); "
                f"pathlib.Path({str(pids_file)!r}).write_text("
                "json.dumps({'child': os.getpid(), 'grandchild': gc.pid})); "
                "time.sleep(60)"
            )
            with self.assertRaises(SandboxTimeoutError) as ctx:
                run_isolated_subprocess(
                    [sys.executable, "-c", script],
                    staging_dir=staging,
                    timeout_seconds=1.2,
                    max_rss_mb=512.0,
                    poll_interval_seconds=0.05,
                )
            self.assertEqual(ctx.exception.error_code, "SUBPROCESS_TIMEOUT")
            self.assertTrue(pids_file.is_file(), "Child should have recorded PIDs before timeout")
            pids = json.loads(pids_file.read_text())

            self.assertTrue(_wait_for_pid_gone(pids["child"]), "Child process must be dead")
            self.assertTrue(
                _wait_for_pid_gone(pids["grandchild"]),
                "Grandchild process in process group must also be killed and reaped",
            )

    def test_normal_leader_exit_zero_kills_surviving_grandchild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            staging = Path(tmp_dir) / "stage_normal_gc"
            gc_pid_file = staging / "gc.pid"
            # Leader spawns long-sleeping grandchild, waits for it to start, prints ok, and exits 0
            script = (
                "import pathlib, subprocess, sys, time; "
                f"pid_path = {str(gc_pid_file)!r}; "
                "gc = subprocess.Popen([sys.executable, '-c', "
                "f'import os, pathlib, time; pathlib.Path({pid_path!r}).write_text(str(os.getpid())); time.sleep(60)']); "
                "deadline = time.monotonic() + 5.0; "
                "exec('while not pathlib.Path(pid_path).is_file() and time.monotonic() < deadline: time.sleep(0.01)'); "
                "print('LEADER_DONE', flush=True); "
                "sys.exit(0)"
            )
            res = run_isolated_subprocess(
                [sys.executable, "-c", script],
                staging_dir=staging,
                timeout_seconds=10.0,
                max_rss_mb=512.0,
                poll_interval_seconds=0.05,
            )
            self.assertEqual(res.returncode, 0)
            self.assertIn("LEADER_DONE", res.stdout)
            self.assertTrue(gc_pid_file.is_file())
            gc_pid = int(gc_pid_file.read_text().strip())
            self.assertTrue(
                _wait_for_pid_gone(gc_pid),
                "Grandchild surviving normal exit(0) must be killed and reaped",
            )

    def test_job_staging_dir_per_attempt_isolation_and_retention_alignment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            storage_root = Path(tmp_dir) / "private"
            temp_root = Path(tmp_dir) / "temp"
            store = LocalDocumentStore(storage_root=storage_root, temp_storage_dir=temp_root)
            store.ensure_dirs()

            with self.assertRaises(ValueError):
                with job_staging_dir(temp_root, "../escape", attempt=1):
                    pass

            # Concurrent attempts share parent temp_root/<job_id> with isolated exclusive subdirs
            with job_staging_dir(temp_root, "job-concurrent-1", attempt=1) as stage_a1:
                self.assertEqual(stage_a1.parent, (temp_root / "job-concurrent-1").resolve())
                (stage_a1 / "a1.tmp").write_text("attempt1")
                with job_staging_dir(temp_root, "job-concurrent-1", attempt=2) as stage_a2:
                    self.assertNotEqual(stage_a1, stage_a2)
                    self.assertEqual(stage_a2.parent, stage_a1.parent)
                    (stage_a2 / "a2.tmp").write_text("attempt2")
                # Closing attempt 2 cleans only attempt 2; attempt 1 remains intact
                self.assertFalse(stage_a2.exists())
                self.assertTrue((stage_a1 / "a1.tmp").is_file())

            # Closing attempt 1 cleans attempt 1 and empty parent temp_root/<job_id>
            self.assertFalse((temp_root / "job-concurrent-1").exists())

            # Retention purge sweeps leftover files under temp_root/<job_id>
            leaked_dir = temp_root / "job-ret-1" / "attempt_1_deadbeef"
            leaked_dir.mkdir(parents=True)
            (leaked_dir / "leftover.tmp").write_text("stale")
            removed = store.purge_document_artifacts(doc_id="doc-ret-1", job_ids=["job-ret-1"])
            self.assertGreaterEqual(removed, 1)
            self.assertFalse((temp_root / "job-ret-1").exists())

            # Concurrent create/cleanup stress on the same job_id must never hit ENOENT
            thread_errors: list[BaseException] = []
            barrier = threading.Barrier(4)

            def _churn(worker_idx: int) -> None:
                try:
                    barrier.wait()
                    for step in range(25):
                        with job_staging_dir(
                            temp_root, "job-race-stage", attempt=worker_idx * 100 + step
                        ) as d:
                            (d / "f.tmp").write_text("x")
                except BaseException as exc:  # pragma: no cover - surfaced below
                    thread_errors.append(exc)

            threads = [threading.Thread(target=_churn, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)
            self.assertEqual(thread_errors, [], f"Concurrent staging failed: {thread_errors}")
            self.assertFalse((temp_root / "job-race-stage").exists())

    def test_nonzero_exit_raises_sandbox_execution_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            staging = Path(tmp_dir) / "stage_fail"
            with self.assertRaises(SandboxExecutionError) as ctx:
                run_isolated_subprocess(
                    [sys.executable, "-c", "import sys; sys.stderr.write('err'); sys.exit(7)"],
                    staging_dir=staging,
                    timeout_seconds=5.0,
                    max_rss_mb=256.0,
                )
            self.assertEqual(ctx.exception.error_code, "SUBPROCESS_FAILED")
            self.assertEqual(ctx.exception.returncode, 7)

    def test_is_cancelled_callback_kills_subprocess_and_raises_cancelled_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            staging = Path(tmp_dir) / "stage_cancel"
            checks = {"count": 0}

            def _cancel_on_second_check() -> bool:
                checks["count"] += 1
                return checks["count"] >= 2

            with self.assertRaises(SandboxCancelledError) as ctx:
                run_isolated_subprocess(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    staging_dir=staging,
                    timeout_seconds=10.0,
                    max_rss_mb=256.0,
                    poll_interval_seconds=0.05,
                    cancel_check_interval_seconds=0.08,
                    is_cancelled=_cancel_on_second_check,
                )
            self.assertEqual(ctx.exception.error_code, "JOB_CANCELLED")


class TestDeepPdfIntakeValidator(unittest.TestCase):
    """Verify deep PyMuPDF validation, SHA-256 TOCTOU checks, and atomic promotion / rejection."""

    def test_valid_pdf_promotes_atomically_with_0640_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                src_pdf = Path(tmp_dir) / "valid.pdf"
                pdf_bytes = _create_valid_pdf(src_pdf, pages=3)
                q_path = _seed_document_and_job(
                    sf, store, doc_id="doc-valid-1", job_id="job-valid-1", pdf_bytes=pdf_bytes
                )

                with sf() as db:
                    claimed = runner.claim_next_job(db)
                assert claimed is not None

                intake = runner.run_intake_and_promote(job=claimed)
                self.assertTrue(intake.ok)
                self.assertIsNone(intake.error_code)
                self.assertEqual(intake.page_count, 3)
                assert intake.promoted_path is not None

                expected_orig = (store.storage_root / "originals" / "doc-valid-1.pdf").resolve()
                self.assertEqual(intake.promoted_path, expected_orig)
                self.assertTrue(expected_orig.is_file())
                self.assertEqual(expected_orig.read_bytes(), pdf_bytes)
                self.assertFalse(q_path.exists(), "Quarantine file must be unlinked after commit")
                self.assertEqual(stat.S_IMODE(expected_orig.stat().st_mode), 0o640)
                self.assertFalse((store.temp_storage_dir / "job-valid-1").exists())
                # Ensure no stray temp files left in originals/
                self.assertEqual(list((store.storage_root / "originals").iterdir()), [expected_orig])

                with sf() as db:
                    doc = db.get(DocumentORM, "doc-valid-1")
                    assert doc is not None
                    self.assertEqual(doc.storage_path, str(expected_orig))
                    self.assertEqual(doc.page_count, 3)
                    audits = (
                        db.execute(
                            select(AuditLogORM).where(
                                AuditLogORM.action == "DOCUMENT_INTAKE_PROMOTED",
                                AuditLogORM.resource_id == "doc-valid-1",
                            )
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(len(audits), 1)
            finally:
                engine.dispose()

    def test_encrypted_pdf_rejected_and_quarantine_unlinked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                enc_pdf = Path(tmp_dir) / "enc.pdf"
                pdf_bytes = _create_encrypted_pdf(enc_pdf)
                q_path = _seed_document_and_job(
                    sf, store, doc_id="doc-enc-1", job_id="job-enc-1", pdf_bytes=pdf_bytes
                )

                outcome = runner.run_once()
                self.assertEqual(outcome, "FAILED")
                self.assertFalse(q_path.exists(), "Rejected quarantine PDF must be deleted")
                self.assertFalse((store.storage_root / "originals" / "doc-enc-1.pdf").exists())

                with sf() as db:
                    doc = db.get(DocumentORM, "doc-enc-1")
                    job = db.get(JobORM, "job-enc-1")
                    assert doc is not None and job is not None
                    self.assertEqual(doc.status, "REJECTED")
                    self.assertEqual(job.status, "FAILED")
                    self.assertEqual(job.error_message, "PDF_ENCRYPTED")
            finally:
                engine.dispose()

    def test_repaired_and_corrupted_pdfs_rejected_and_purged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                repaired_path = Path(tmp_dir) / "repaired.pdf"
                repaired_bytes = _create_repaired_pdf(repaired_path)

                cases = [
                    ("doc-corrupt-hdr", "job-corrupt-hdr", b"NOT_A_PDF_AT_ALL"),
                    (
                        "doc-corrupt-body",
                        "job-corrupt-body",
                        b"%PDF-1.7\n1 0 obj << /BrokenStream /Truncated",
                    ),
                    ("doc-repaired", "job-repaired", repaired_bytes),
                ]
                for doc_id, job_id, raw_bytes in cases:
                    q_path = _seed_document_and_job(
                        sf, store, doc_id=doc_id, job_id=job_id, pdf_bytes=raw_bytes
                    )
                    outcome = runner.run_once()
                    self.assertEqual(outcome, "FAILED", f"Failed for {doc_id}")
                    self.assertFalse(q_path.exists(), f"Quarantine not purged for {doc_id}")
                    with sf() as db:
                        doc = db.get(DocumentORM, doc_id)
                        job = db.get(JobORM, job_id)
                        assert doc is not None and job is not None
                        self.assertEqual(doc.status, "REJECTED")
                        self.assertEqual(job.status, "FAILED")
                        self.assertEqual(job.error_message, "PDF_CORRUPTED")
            finally:
                engine.dispose()

    def test_over_max_pages_rejected_as_pdf_limit_exceeded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir, intake_limits={"max_pages": 3}
            )
            try:
                big_pdf = Path(tmp_dir) / "five_pages.pdf"
                pdf_bytes = _create_valid_pdf(big_pdf, pages=5)
                q_path = _seed_document_and_job(
                    sf, store, doc_id="doc-pages-1", job_id="job-pages-1", pdf_bytes=pdf_bytes
                )

                outcome = runner.run_once()
                self.assertEqual(outcome, "FAILED")
                self.assertFalse(q_path.exists())
                with sf() as db:
                    doc = db.get(DocumentORM, "doc-pages-1")
                    job = db.get(JobORM, "job-pages-1")
                    assert doc is not None and job is not None
                    self.assertEqual(doc.status, "REJECTED")
                    self.assertEqual(job.status, "FAILED")
                    self.assertEqual(job.error_message, "PDF_LIMIT_EXCEEDED")
            finally:
                engine.dispose()

    def test_pdf_bombs_stream_chained_filters_image_xref_and_intake_oom_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            # 1. Bounded FlateDecode stream inflation bomb under default limits
            stream_bomb_path = Path(tmp_dir) / "stream_bomb.pdf"
            _create_stream_inflation_bomb_pdf(stream_bomb_path, uncompressed_mb=12)
            stream_res = validate_pdf_file(stream_bomb_path)
            self.assertFalse(stream_res["ok"])
            self.assertEqual(stream_res["error_code"], "PDF_BOMB_DETECTED")

            # 2. Chained compression filter bomb ([/FlateDecode /FlateDecode])
            chained_path = Path(tmp_dir) / "chained_bomb.pdf"
            _create_chained_filter_bomb_pdf(chained_path)
            chained_res = validate_pdf_file(chained_path)
            self.assertFalse(chained_res["ok"])
            self.assertEqual(chained_res["error_code"], "PDF_BOMB_DETECTED")

            # 2b. Truncated FlateDecode stream must fail closed with PDF_CORRUPTED (decomp.eof check)
            trunc_path = Path(tmp_dir) / "truncated_flate.pdf"
            _create_truncated_flate_pdf(trunc_path)
            trunc_res = validate_pdf_file(trunc_path)
            self.assertFalse(trunc_res["ok"])
            self.assertEqual(trunc_res["error_code"], "PDF_CORRUPTED")

            # 2c. Unsupported potentially expanding filter (/LZWDecode) rejected without unbounded decode
            lzw_path = Path(tmp_dir) / "lzw_filter.pdf"
            _create_lzw_filter_pdf(lzw_path)
            lzw_res = validate_pdf_file(lzw_path)
            self.assertFalse(lzw_res["ok"])
            self.assertEqual(lzw_res["error_code"], "PDF_BOMB_DETECTED")

            # 2d. Empty Flate payload, indirect /Filter ref, spoofed prefix, and [/Crypt /FlateDecode]
            empty_flate_path = Path(tmp_dir) / "empty_flate.pdf"
            _create_empty_flate_pdf(empty_flate_path)
            self.assertEqual(validate_pdf_file(empty_flate_path)["error_code"], "PDF_CORRUPTED")

            indirect_filter_path = Path(tmp_dir) / "indirect_filter.pdf"
            _create_indirect_filter_pdf(indirect_filter_path)
            self.assertEqual(
                validate_pdf_file(indirect_filter_path)["error_code"], "PDF_CORRUPTED"
            )

            spoof_filter_path = Path(tmp_dir) / "spoof_filter.pdf"
            _create_prefix_spoof_filter_pdf(spoof_filter_path)
            self.assertEqual(validate_pdf_file(spoof_filter_path)["error_code"], "PDF_CORRUPTED")

            crypt_flate_path = Path(tmp_dir) / "crypt_flate.pdf"
            _create_crypt_flate_chained_pdf(crypt_flate_path)
            self.assertEqual(
                validate_pdf_file(crypt_flate_path)["error_code"], "PDF_BOMB_DETECTED"
            )

            # 2e. Image validation must NEVER construct pymupdf.Pixmap and rejects invalid/zero dimensions
            valid_img_pdf = Path(tmp_dir) / "valid_with_img.pdf"
            _create_image_pixel_bomb_pdf(valid_img_pdf, width=64, height=32)
            zero_dim_pdf = Path(tmp_dir) / "zero_dim_img.pdf"
            _create_zero_dim_image_pdf(zero_dim_pdf)
            with (
                mock.patch.object(
                    pymupdf,
                    "Pixmap",
                    side_effect=AssertionError("Pixmap must not be constructed during validation"),
                ) as mock_pymupdf_pixmap,
                mock.patch.object(
                    fitz,
                    "Pixmap",
                    side_effect=AssertionError("Pixmap must not be constructed during validation"),
                ),
            ):
                # Self-check: verify the patch genuinely intercepts PyMuPDF's get_image_info(xrefs=True)
                probe_doc = pymupdf.open(str(valid_img_pdf))
                try:
                    with self.assertRaises(AssertionError):
                        probe_doc.load_page(0).get_image_info(xrefs=True)
                finally:
                    probe_doc.close()
                mock_pymupdf_pixmap.reset_mock()

                valid_img_res = validate_pdf_file(valid_img_pdf)
                self.assertTrue(valid_img_res["ok"])
                self.assertEqual(valid_img_res["total_image_pixels"], 64 * 32)
                self.assertEqual(mock_pymupdf_pixmap.call_count, 0)

                bomb_no_pix_res = validate_pdf_file(
                    valid_img_pdf, max_image_pixels=1000
                )
                self.assertFalse(bomb_no_pix_res["ok"])
                self.assertEqual(bomb_no_pix_res["error_code"], "PDF_BOMB_DETECTED")
                self.assertEqual(mock_pymupdf_pixmap.call_count, 0)

                zero_dim_res = validate_pdf_file(zero_dim_pdf)
                self.assertFalse(zero_dim_res["ok"])
                self.assertEqual(zero_dim_res["error_code"], "PDF_CORRUPTED")
                self.assertEqual(mock_pymupdf_pixmap.call_count, 0)

            # 3. Embedded image pixel bomb (8000x7000 = 56M > 50M default limit)
            img_bomb_path = Path(tmp_dir) / "image_bomb.pdf"
            _create_image_pixel_bomb_pdf(img_bomb_path, width=8000, height=7000)
            img_res = validate_pdf_file(img_bomb_path)
            self.assertFalse(img_res["ok"])
            self.assertEqual(img_res["error_code"], "PDF_BOMB_DETECTED")

            # 4. Xref object count bomb via runner end-to-end
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir, intake_limits={"max_xref_objects": 15}
            )
            try:
                xref_bomb_path = Path(tmp_dir) / "xref_bomb.pdf"
                xref_bytes = _create_xref_bomb_pdf(xref_bomb_path, extra_xrefs=30)
                q_path = _seed_document_and_job(
                    sf, store, doc_id="doc-bomb-1", job_id="job-bomb-1", pdf_bytes=xref_bytes
                )

                outcome = runner.run_once()
                self.assertEqual(outcome, "FAILED")
                self.assertFalse(q_path.exists())
                with sf() as db:
                    doc = db.get(DocumentORM, "doc-bomb-1")
                    job = db.get(JobORM, "job-bomb-1")
                    assert doc is not None and job is not None
                    self.assertEqual(doc.status, "REJECTED")
                    self.assertEqual(job.status, "FAILED")
                    self.assertEqual(job.error_message, "PDF_BOMB_DETECTED")

                # 5. Intake validator killed by RSS/timeout -> terminal PDF_BOMB_DETECTED + REJECTED + purge
                valid_bytes = _create_valid_pdf(Path(tmp_dir) / "oom_victim.pdf", pages=1)
                q_oom = _seed_document_and_job(
                    sf, store, doc_id="doc-oom-bomb", job_id="job-oom-bomb", pdf_bytes=valid_bytes
                )
                with mock.patch(
                    "app.worker.runner.run_isolated_subprocess",
                    side_effect=SandboxMemoryLimitError("RSS cap breached in intake"),
                ):
                    oom_outcome = runner.run_once()
                self.assertEqual(oom_outcome, "FAILED")
                self.assertFalse(q_oom.exists(), "Quarantine must be purged on intake OOM bomb")
                with sf() as db:
                    doc_oom = db.get(DocumentORM, "doc-oom-bomb")
                    job_oom = db.get(JobORM, "job-oom-bomb")
                    assert doc_oom is not None and job_oom is not None
                    self.assertEqual(doc_oom.status, "REJECTED")
                    self.assertEqual(job_oom.status, "FAILED")
                    self.assertEqual(job_oom.error_message, "PDF_BOMB_DETECTED")
            finally:
                engine.dispose()

    def test_ascii85_and_asciihex_flate_two_page_pdfs_accepted_and_bombs_rejected(self) -> None:
        import base64

        def _write_two_page_chained_pdf(
            dest: Path,
            *,
            filter_expr: str,
            raw_stream: bytes,
        ) -> bytes:
            doc = fitz.open()
            try:
                for pno in (1, 2):
                    page = doc.new_page(width=595, height=842)
                    page.insert_text((72, 72), f"Synthetic ASCII+Flate test page {pno}")
                xref = doc.get_new_xref()
                doc.update_object(xref, "<< >>")
                doc.update_stream(xref, raw_stream, compress=False)
                doc.xref_set_key(xref, "Filter", filter_expr)
                doc.save(str(dest), garbage=0, deflate=False)
            finally:
                doc.close()
            return dest.read_bytes()

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            compressed_sample = zlib.compress(b"BT /F1 12 Tf 72 720 Td (SYNTHETIC-OK) Tj ET")

            # 1. Valid 2-page [/ASCII85Decode /FlateDecode] and [/A85 /Fl] promote cleanly (Issue #59)
            a85_payload = base64.a85encode(compressed_sample, adobe=False) + b"~>\n"
            a85_pdf = root / "valid_a85_flate.pdf"
            a85_bytes = _write_two_page_chained_pdf(
                a85_pdf,
                filter_expr="[/ASCII85Decode /FlateDecode]",
                raw_stream=a85_payload,
            )
            a85_res = validate_pdf_file(a85_pdf)
            self.assertTrue(a85_res["ok"], f"Expected valid ASCII85+Flate PDF, got {a85_res}")
            self.assertEqual(a85_res["page_count"], 2)

            a85_short_pdf = root / "valid_a85_short.pdf"
            _write_two_page_chained_pdf(
                a85_short_pdf,
                filter_expr="[/A85 /Fl]",
                raw_stream=a85_payload,
            )
            self.assertTrue(validate_pdf_file(a85_short_pdf)["ok"])

            # Verify full worker intake promotion succeeds on the 2-page ASCII85+Flate fixture
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-a85-flate",
                    job_id="job-a85-flate",
                    pdf_bytes=a85_bytes,
                )
                with sf() as db:
                    claimed = runner.claim_next_job(db)
                assert claimed is not None
                promoted = runner.run_intake_and_promote(job=claimed)
                self.assertTrue(promoted.ok)
                self.assertEqual(promoted.page_count, 2)
            finally:
                engine.dispose()

            # 2. Valid 2-page [/ASCIIHexDecode /FlateDecode] passes bounded validation
            hex_payload = compressed_sample.hex().encode("ascii") + b">\n"
            hex_pdf = root / "valid_hex_flate.pdf"
            _write_two_page_chained_pdf(
                hex_pdf,
                filter_expr="[/ASCIIHexDecode /FlateDecode]",
                raw_stream=hex_payload,
            )
            self.assertTrue(validate_pdf_file(hex_pdf)["ok"])

            # 3. Malformed ASCII85 (missing EOD, invalid chars, or non-whitespace after ~>) -> PDF_CORRUPTED
            for idx, bad_raw in enumerate(
                (
                    base64.a85encode(compressed_sample, adobe=False),  # missing ~>
                    b"~~~invalid_ascii85~~~>",
                    a85_payload + b"SMUGGLED",
                )
            ):
                bad_pdf = root / f"bad_a85_{idx}.pdf"
                _write_two_page_chained_pdf(
                    bad_pdf,
                    filter_expr="[/ASCII85Decode /FlateDecode]",
                    raw_stream=bad_raw,
                )
                bad_res = validate_pdf_file(bad_pdf)
                self.assertFalse(bad_res["ok"])
                self.assertEqual(bad_res["error_code"], "PDF_CORRUPTED")

            # 4. Flate inflation bomb wrapped inside ASCII85 -> PDF_BOMB_DETECTED
            bomb_flate = zlib.compress(b"\x00" * (12 * 1024 * 1024))
            bomb_a85_pdf = root / "bomb_a85_flate.pdf"
            _write_two_page_chained_pdf(
                bomb_a85_pdf,
                filter_expr="[/ASCII85Decode /FlateDecode]",
                raw_stream=base64.a85encode(bomb_flate, adobe=False) + b"~>",
            )
            bomb_a85_res = validate_pdf_file(bomb_a85_pdf)
            self.assertFalse(bomb_a85_res["ok"])
            self.assertEqual(bomb_a85_res["error_code"], "PDF_BOMB_DETECTED")

            # 5. Single-filter /ASCII85Decode 'z'-run expansion exceeding budget -> PDF_BOMB_DETECTED
            z_bomb_pdf = root / "z_run_a85_bomb.pdf"
            _write_two_page_chained_pdf(
                z_bomb_pdf,
                filter_expr="/ASCII85Decode",
                raw_stream=(b"z" * (600 * 1024)) + b"~>",
            )
            z_bomb_res = validate_pdf_file(z_bomb_pdf, max_uncompressed_mb=1.0)
            self.assertFalse(z_bomb_res["ok"])
            self.assertEqual(z_bomb_res["error_code"], "PDF_BOMB_DETECTED")

            # 6. Disallowed filter order or 3-filter chains stay rejected with PDF_BOMB_DETECTED
            for idx, disallowed in enumerate(
                (
                    "[/FlateDecode /ASCII85Decode]",
                    "[/ASCII85Decode /FlateDecode /FlateDecode]",
                    "[/ASCII85Decode /LZWDecode]",
                )
            ):
                dis_pdf = root / f"disallowed_chain_{idx}.pdf"
                _write_two_page_chained_pdf(
                    dis_pdf,
                    filter_expr=disallowed,
                    raw_stream=a85_payload,
                )
                dis_res = validate_pdf_file(dis_pdf)
                self.assertFalse(dis_res["ok"])
                self.assertEqual(dis_res["error_code"], "PDF_BOMB_DETECTED")

    def test_file_substitution_sha256_mismatch_and_symlink_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                good_bytes = _create_valid_pdf(Path(tmp_dir) / "good.pdf", pages=1)
                swapped_bytes = _create_valid_pdf(Path(tmp_dir) / "swapped.pdf", pages=2)

                # 1. SHA-256 mismatch (bytes swapped in quarantine after upload): worker cleans corrupted file
                q_mismatch = _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-sha-bad",
                    job_id="job-sha-bad",
                    pdf_bytes=swapped_bytes,
                    sha256_override=hashlib.sha256(good_bytes).hexdigest(),
                )
                self.assertEqual(runner.run_once(), "FAILED")
                self.assertFalse((store.storage_root / "originals" / "doc-sha-bad.pdf").exists())
                self.assertFalse(
                    q_mismatch.exists(),
                    "Worker must automatically delete the mismatched quarantine inode after authorized rejection",
                )
                with sf() as db:
                    doc = db.get(DocumentORM, "doc-sha-bad")
                    job = db.get(JobORM, "job-sha-bad")
                    assert doc is not None and job is not None
                    self.assertEqual(doc.status, "REJECTED")
                    self.assertEqual(job.status, "FAILED")
                    self.assertEqual(job.error_message, "QUARANTINE_CHECKSUM_MISMATCH")

                # 1b. If quarantine path was replaced with a new inode before rejection unlink, preserve replacement
                q_swap_ino = _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-sha-ino",
                    job_id="job-sha-ino",
                    pdf_bytes=swapped_bytes,
                    sha256_override=hashlib.sha256(good_bytes).hexdigest(),
                )
                real_reject = runner._reject_intake_authorized

                def _replace_inode_before_reject(*args, **kwargs):
                    replacement = q_swap_ino.parent / "replacement_tmp.pdf"
                    replacement.write_bytes(good_bytes)
                    os.replace(replacement, q_swap_ino)
                    return real_reject(*args, **kwargs)

                with mock.patch.object(
                    runner, "_reject_intake_authorized", side_effect=_replace_inode_before_reject
                ):
                    self.assertEqual(runner.run_once(), "FAILED")
                self.assertTrue(
                    q_swap_ino.is_file(),
                    "Authorized rejection must NOT unlink a replacement inode",
                )
                self.assertEqual(q_swap_ino.read_bytes(), good_bytes)

                # 2. Symlink substitution at quarantine path
                secret_outside = Path(tmp_dir) / "outside.pdf"
                secret_outside.write_bytes(good_bytes)
                q_sym = _seed_document_and_job(
                    sf, store, doc_id="doc-sym-bad", job_id="job-sym-bad", pdf_bytes=good_bytes
                )
                q_sym.unlink()
                q_sym.symlink_to(secret_outside)

                self.assertEqual(runner.run_once(), "FAILED")
                self.assertFalse((store.storage_root / "originals" / "doc-sym-bad.pdf").exists())
                with sf() as db:
                    job_sym = db.get(JobORM, "job-sym-bad")
                    assert job_sym is not None
                    self.assertEqual(job_sym.status, "FAILED")
                    self.assertEqual(job_sym.error_message, "INVALID_STORAGE_PATH")

                # 3. Non-matching quarantine filename inside temp_storage_dir
                wrong_name = store.temp_storage_dir / "other_name.pdf"
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-wrong-name",
                    job_id="job-wrong-name",
                    pdf_bytes=good_bytes,
                    storage_path_override=wrong_name,
                )
                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    job_wn = db.get(JobORM, "job-wrong-name")
                    assert job_wn is not None
                    self.assertEqual(job_wn.status, "FAILED")
                    self.assertEqual(job_wn.error_message, "INVALID_STORAGE_PATH")
            finally:
                engine.dispose()


class TestWorkerQueueConcurrencyAndFencing(unittest.TestCase):
    """Verify CAS claims, attempt-fenced leases, heartbeat renewal, and tombstone races."""

    def test_concurrent_sqlite_claims_never_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                pdf_bytes = _create_valid_pdf(Path(tmp_dir) / "cas.pdf", pages=1)
                _seed_document_and_job(
                    sf, store, doc_id="doc-cas-1", job_id="job-cas-1", pdf_bytes=pdf_bytes
                )

                barrier = threading.Barrier(2)
                results: list[object] = [None, None]
                thread_errors: list[BaseException] = []

                def _claim_worker(idx: int) -> None:
                    try:
                        barrier.wait()
                        with sf() as db:
                            results[idx] = runner.claim_next_job(db)
                    except BaseException as exc:  # pragma: no cover - surfaced below
                        thread_errors.append(exc)

                t0 = threading.Thread(target=_claim_worker, args=(0,))
                t1 = threading.Thread(target=_claim_worker, args=(1,))
                t0.start()
                t1.start()
                t0.join(timeout=5.0)
                t1.join(timeout=5.0)
                self.assertEqual(thread_errors, [], f"Claim threads raised: {thread_errors}")

                claimed_list = [r for r in results if r is not None]
                self.assertEqual(len(claimed_list), 1, "Exactly one worker may claim the job")
                with sf() as db:
                    job = db.get(JobORM, "job-cas-1")
                    assert job is not None
                    self.assertEqual(job.status, "RUNNING")
                    self.assertEqual(job.attempt, 1)
            finally:
                engine.dispose()

    def test_stale_attempt_cannot_renew_complete_promote_or_delete_retry_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir,
                lease_seconds=60,
                backoff_base_seconds=0.0,
                backoff_max_seconds=0.0,
            )
            try:
                pdf_bytes = _create_valid_pdf(Path(tmp_dir) / "stale_fence.pdf", pages=2)
                q_path = _seed_document_and_job(
                    sf, store, doc_id="doc-fence-1", job_id="job-fence-1", pdf_bytes=pdf_bytes
                )

                # Worker 1 claims attempt 1
                with sf() as db:
                    attempt1 = runner.claim_next_job(db)
                assert attempt1 is not None
                self.assertEqual(attempt1.attempt, 1)

                # Attempt 1 lease expires -> reaper requeues -> Worker 2 claims attempt 2
                past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=5)
                with sf() as db:
                    j = db.get(JobORM, "job-fence-1")
                    assert j is not None
                    j.lease_expires_at = past
                    db.commit()
                    reaped = runner.reap_stale_leases(db)
                    self.assertEqual(reaped["requeued"], 1)
                    attempt2 = runner.claim_next_job(db)
                assert attempt2 is not None
                self.assertEqual(attempt2.attempt, 2)

                with sf() as db:
                    attempt2_lease = db.get(JobORM, "job-fence-1").lease_expires_at  # type: ignore[union-attr]

                # 1. Stale attempt 1 cannot renew attempt 2's lease
                self.assertFalse(runner.renew_lease("job-fence-1", expected_attempt=1))
                self.assertEqual(
                    check_attempt_state(sf, "job-fence-1", "doc-fence-1", expected_attempt=1),
                    "LEASE_LOST",
                )
                self.assertEqual(
                    check_attempt_state(sf, "job-fence-1", "doc-fence-1", expected_attempt=2),
                    "ACTIVE",
                )

                # 2. Stale attempt 1 running process_job aborts with LEASE_LOST and leaves attempt 2 + quarantine untouched
                runner.register_handler("ANALYZE", lambda _ctx: None)
                stale_outcome = runner.process_job(attempt1)
                self.assertEqual(stale_outcome, "LEASE_LOST")
                self.assertTrue(
                    q_path.is_file(),
                    "Expired attempt 1 must NEVER delete attempt 2's quarantine PDF",
                )
                self.assertFalse((store.storage_root / "originals" / "doc-fence-1.pdf").exists())
                with sf() as db:
                    j2 = db.get(JobORM, "job-fence-1")
                    d2 = db.get(DocumentORM, "doc-fence-1")
                    assert j2 is not None and d2 is not None
                    self.assertEqual(j2.status, "RUNNING")
                    self.assertEqual(j2.attempt, 2)
                    self.assertEqual(j2.lease_expires_at, attempt2_lease)
                    self.assertEqual(d2.status, "PENDING_INTAKE")

                # 3. Stale attempt 1 cannot succeed/fail/requeue attempt 2 directly either
                self.assertEqual(runner._mark_job_succeeded(job=attempt1), "LEASE_LOST")
                self.assertEqual(
                    runner._mark_job_terminal_failed(
                        job=attempt1, error_code="BAD", audit_action="TEST"
                    ),
                    "LEASE_LOST",
                )

                # 4. Now authorized Worker 2 completes attempt 2 cleanly
                ok_outcome = runner.process_job(attempt2)
                self.assertEqual(ok_outcome, "SUCCEEDED")
                self.assertTrue((store.storage_root / "originals" / "doc-fence-1.pdf").is_file())
                self.assertFalse(q_path.exists())
            finally:
                engine.dispose()

    def test_post_validation_tombstone_race_right_before_promotion_aborts_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                pdf_bytes = _create_valid_pdf(Path(tmp_dir) / "race_promote.pdf", pages=1)
                q_path = _seed_document_and_job(
                    sf, store, doc_id="doc-race-prom", job_id="job-race-prom", pdf_bytes=pdf_bytes
                )

                real_run_sub = run_isolated_subprocess

                def _tombstone_immediately_after_validation(*args, **kwargs):
                    res = real_run_sub(*args, **kwargs)
                    with sf() as db:
                        doc = db.get(DocumentORM, "doc-race-prom")
                        assert doc is not None
                        doc.deleted_at = datetime.datetime.now(datetime.timezone.utc)
                        db.commit()
                    return res

                with mock.patch(
                    "app.worker.runner.run_isolated_subprocess",
                    side_effect=_tombstone_immediately_after_validation,
                ):
                    outcome = runner.run_once()

                self.assertEqual(outcome, "CANCELLED")
                self.assertFalse(
                    (store.storage_root / "originals" / "doc-race-prom.pdf").exists(),
                    "Tombstoned document must never be promoted after validation",
                )
                self.assertFalse(q_path.exists(), "Tombstoned quarantine file must be purged")
                with sf() as db:
                    job = db.get(JobORM, "job-race-prom")
                    assert job is not None
                    self.assertEqual(job.status, "CANCELLED")
                    self.assertEqual(job.error_message, "DOCUMENT_DELETED")
            finally:
                engine.dispose()

    def test_heartbeat_renews_lease_during_subprocess_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir,
                lease_seconds=120,
                heartbeat_interval_seconds=0.1,
                subprocess_poll_interval_seconds=0.05,
            )
            try:
                pdf_path = Path(tmp_dir) / "hb.pdf"
                pdf_bytes = _create_valid_pdf(pdf_path, pages=1)
                _seed_document_and_job(
                    sf, store, doc_id="doc-hb-1", job_id="job-hb-1", pdf_bytes=pdf_bytes
                )
                with sf() as db:
                    claimed = runner.claim_next_job(db)
                    assert claimed is not None
                    initial_lease = db.get(JobORM, claimed.id).lease_expires_at  # type: ignore[union-attr]

                assert initial_lease is not None
                hb_count = {"n": 0}
                hb_done_file = Path(tmp_dir) / "hb.done"

                def _hb_and_release() -> None:
                    ok = renew_lease(
                        sf,
                        claimed.id,
                        expected_attempt=claimed.attempt,
                        lease_seconds=120,
                    )
                    self.assertTrue(ok)
                    hb_count["n"] += 1
                    if hb_count["n"] >= 2:
                        hb_done_file.write_text("done")

                # Subprocess exits deterministically once 2 heartbeats have fired
                wait_script = (
                    "import pathlib, time; "
                    f"p = pathlib.Path({str(hb_done_file)!r}); "
                    "deadline = time.monotonic() + 10.0; "
                    "exec('while not p.is_file() and time.monotonic() < deadline: time.sleep(0.02)')"
                )
                with job_staging_dir(store.temp_storage_dir, claimed.id, attempt=claimed.attempt) as stage:
                    run_isolated_subprocess(
                        [sys.executable, "-c", wait_script],
                        staging_dir=stage,
                        timeout_seconds=10.0,
                        max_rss_mb=256.0,
                        poll_interval_seconds=0.04,
                        heartbeat_interval_seconds=0.1,
                        on_heartbeat=_hb_and_release,
                    )

                self.assertGreaterEqual(hb_count["n"], 2)
                with sf() as db:
                    updated_lease = db.get(JobORM, claimed.id).lease_expires_at  # type: ignore[union-attr]
                assert updated_lease is not None
                self.assertGreater(
                    updated_lease,
                    initial_lease,
                    "Heartbeat must advance lease_expires_at in DB",
                )
            finally:
                engine.dispose()

    def test_tombstone_mid_job_kills_subprocess_cleans_staging_and_blocks_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir,
                cancel_check_interval_seconds=0.08,
                subprocess_poll_interval_seconds=0.04,
            )
            try:
                pdf_path = Path(tmp_dir) / "tomb.pdf"
                pdf_bytes = _create_valid_pdf(pdf_path, pages=1)
                q_path = _seed_document_and_job(
                    sf, store, doc_id="doc-tomb-mid", job_id="job-tomb-mid", pdf_bytes=pdf_bytes
                )

                subproc_started = threading.Event()
                watcher_errors: list[BaseException] = []
                watchers: list[threading.Thread] = []

                def _slow_intake_subprocess(cmd, **kwargs):
                    ready_file = kwargs["staging_dir"] / "started.flag"

                    def _poll_started() -> None:
                        try:
                            deadline = time.monotonic() + 5.0
                            while not ready_file.is_file() and time.monotonic() < deadline:
                                time.sleep(0.01)
                            if not ready_file.is_file():
                                raise TimeoutError("Readiness sentinel file was never created")
                            subproc_started.set()
                        except BaseException as exc:  # pragma: no cover - surfaced below
                            watcher_errors.append(exc)
                            subproc_started.set()

                    watcher = threading.Thread(target=_poll_started, daemon=True)
                    watchers.append(watcher)
                    watcher.start()
                    return run_isolated_subprocess(
                        [
                            sys.executable,
                            "-c",
                            f"import pathlib, time; pathlib.Path({str(ready_file)!r}).write_text('1'); time.sleep(30)",
                        ],
                        staging_dir=kwargs["staging_dir"],
                        timeout_seconds=15.0,
                        max_rss_mb=256.0,
                        poll_interval_seconds=0.04,
                        heartbeat_interval_seconds=kwargs["heartbeat_interval_seconds"],
                        cancel_check_interval_seconds=0.08,
                        on_heartbeat=kwargs["on_heartbeat"],
                        is_cancelled=kwargs["is_cancelled"],
                    )

                killer_errors: list[BaseException] = []

                def _tombstone_once_started() -> None:
                    try:
                        if not subproc_started.wait(timeout=5.0):
                            raise TimeoutError("Subprocess did not signal readiness")
                        with sf() as db:
                            doc = db.get(DocumentORM, "doc-tomb-mid")
                            assert doc is not None
                            doc.deleted_at = datetime.datetime.now(datetime.timezone.utc)
                            db.commit()
                    except BaseException as exc:  # pragma: no cover - surfaced below
                        killer_errors.append(exc)

                killer_thread = threading.Thread(target=_tombstone_once_started, daemon=True)
                killer_thread.start()

                with mock.patch(
                    "app.worker.runner.run_isolated_subprocess", side_effect=_slow_intake_subprocess
                ):
                    outcome = runner.run_once()
                killer_thread.join(timeout=2.0)
                self.assertFalse(killer_thread.is_alive())
                for w in watchers:
                    w.join(timeout=2.0)
                    self.assertFalse(w.is_alive())
                self.assertEqual(watcher_errors, [], f"Watcher failed: {watcher_errors}")
                self.assertEqual(killer_errors, [], f"Tombstone thread failed: {killer_errors}")

                self.assertEqual(outcome, "CANCELLED")
                self.assertFalse((store.temp_storage_dir / "job-tomb-mid").exists())
                self.assertFalse(
                    (store.storage_root / "originals" / "doc-tomb-mid.pdf").exists(),
                    "Tombstoned document must never be promoted to originals/",
                )
                self.assertFalse(q_path.exists(), "Quarantine file should be cleaned on tombstone")

                with sf() as db:
                    job = db.get(JobORM, "job-tomb-mid")
                    assert job is not None
                    self.assertEqual(job.status, "CANCELLED")
                self.assertTrue(
                    is_tombstoned_or_cancelled(sf, "job-tomb-mid", "doc-tomb-mid", expected_attempt=1)
                )
            finally:
                engine.dispose()

    def test_lease_loss_mid_subprocess_kills_child_without_deleting_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir,
                cancel_check_interval_seconds=0.08,
                subprocess_poll_interval_seconds=0.04,
            )
            try:
                pdf_bytes = _create_valid_pdf(Path(tmp_dir) / "lease_mid.pdf", pages=1)
                q_path = _seed_document_and_job(
                    sf, store, doc_id="doc-lease-mid", job_id="job-lease-mid", pdf_bytes=pdf_bytes
                )
                subproc_started = threading.Event()
                watcher_errors: list[BaseException] = []
                watchers: list[threading.Thread] = []

                def _slow_intake(cmd, **kwargs):
                    ready_file = kwargs["staging_dir"] / "started.flag"

                    def _watch() -> None:
                        try:
                            deadline = time.monotonic() + 5.0
                            while not ready_file.is_file() and time.monotonic() < deadline:
                                time.sleep(0.01)
                            if not ready_file.is_file():
                                raise TimeoutError("Readiness sentinel file was never created")
                            subproc_started.set()
                        except BaseException as exc:  # pragma: no cover - surfaced below
                            watcher_errors.append(exc)
                            subproc_started.set()

                    w = threading.Thread(target=_watch, daemon=True)
                    watchers.append(w)
                    w.start()
                    return run_isolated_subprocess(
                        [
                            sys.executable,
                            "-c",
                            f"import pathlib, time; pathlib.Path({str(ready_file)!r}).write_text('1'); time.sleep(30)",
                        ],
                        staging_dir=kwargs["staging_dir"],
                        timeout_seconds=15.0,
                        max_rss_mb=256.0,
                        poll_interval_seconds=0.04,
                        heartbeat_interval_seconds=kwargs["heartbeat_interval_seconds"],
                        cancel_check_interval_seconds=0.08,
                        on_heartbeat=kwargs["on_heartbeat"],
                        is_cancelled=kwargs["is_cancelled"],
                    )

                superseder_errors: list[BaseException] = []

                def _supersede_with_attempt2() -> None:
                    try:
                        if not subproc_started.wait(timeout=5.0):
                            raise TimeoutError("Subprocess did not signal readiness")
                        with sf() as db:
                            j = db.get(JobORM, "job-lease-mid")
                            assert j is not None
                            j.attempt = 2
                            j.lease_expires_at = datetime.datetime.now(
                                datetime.timezone.utc
                            ) + datetime.timedelta(seconds=120)
                            db.commit()
                    except BaseException as exc:  # pragma: no cover - surfaced below
                        superseder_errors.append(exc)

                superseder = threading.Thread(target=_supersede_with_attempt2, daemon=True)
                superseder.start()
                with mock.patch("app.worker.runner.run_isolated_subprocess", side_effect=_slow_intake):
                    outcome = runner.run_once()
                superseder.join(timeout=2.0)
                self.assertFalse(superseder.is_alive())
                for w in watchers:
                    w.join(timeout=2.0)
                    self.assertFalse(w.is_alive())
                self.assertEqual(watcher_errors, [], f"Watcher failed: {watcher_errors}")
                self.assertEqual(superseder_errors, [], f"Superseder failed: {superseder_errors}")

                self.assertEqual(outcome, "LEASE_LOST")
                self.assertTrue(
                    q_path.is_file(),
                    "Lease loss mid-subprocess MUST preserve quarantine PDF for attempt 2",
                )
                with sf() as db:
                    j = db.get(JobORM, "job-lease-mid")
                    assert j is not None
                    self.assertEqual(j.status, "RUNNING")
                    self.assertEqual(j.attempt, 2)
            finally:
                engine.dispose()

    def test_stale_lease_reaper_requeues_or_dead_letters_at_max_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir, backoff_base_seconds=15.0, backoff_max_seconds=300.0
            )
            try:
                now = datetime.datetime.now(datetime.timezone.utc)
                past_lease = now - datetime.timedelta(seconds=30)
                future_lease = now + datetime.timedelta(seconds=60)
                pdf_bytes = _create_valid_pdf(Path(tmp_dir) / "reap.pdf", pages=1)

                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-reap-retry",
                    job_id="job-reap-retry",
                    pdf_bytes=pdf_bytes,
                    job_status="RUNNING",
                    attempt=1,
                    max_attempts=3,
                    lease_expires_at=past_lease,
                )
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-reap-dead",
                    job_id="job-reap-dead",
                    pdf_bytes=pdf_bytes,
                    job_status="RUNNING",
                    attempt=3,
                    max_attempts=3,
                    lease_expires_at=past_lease,
                )
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-reap-active",
                    job_id="job-reap-active",
                    pdf_bytes=pdf_bytes,
                    job_status="RUNNING",
                    attempt=1,
                    max_attempts=3,
                    lease_expires_at=future_lease,
                )

                with sf() as db:
                    stats = runner.reap_stale_leases(db, now=now)

                self.assertEqual(stats, {"requeued": 1, "dead_lettered": 1, "cancelled": 0})
                with sf() as db:
                    j_retry = db.get(JobORM, "job-reap-retry")
                    j_dead = db.get(JobORM, "job-reap-dead")
                    j_active = db.get(JobORM, "job-reap-active")
                    assert j_retry is not None and j_dead is not None and j_active is not None
                    self.assertEqual(j_retry.status, "QUEUED")
                    self.assertIsNone(j_retry.lease_expires_at)
                    self.assertIsNotNone(j_retry.available_at)
                    self.assertEqual(j_dead.status, "FAILED")
                    self.assertEqual(j_dead.error_message, "JOB_LEASE_EXPIRED_MAX_ATTEMPTS")
                    self.assertIsNone(j_dead.lease_expires_at)
                    self.assertEqual(j_active.status, "RUNNING")
            finally:
                engine.dispose()

    def test_claim_cancels_tombstoned_job_and_claims_next_ready_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                now = datetime.datetime.now(datetime.timezone.utc)
                pdf_bytes = _create_valid_pdf(Path(tmp_dir) / "claim.pdf", pages=1)

                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-deleted-first",
                    job_id="job-deleted-first",
                    pdf_bytes=pdf_bytes,
                    available_at=now - datetime.timedelta(seconds=20),
                    deleted_at=now - datetime.timedelta(seconds=5),
                )
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-future",
                    job_id="job-future",
                    pdf_bytes=pdf_bytes,
                    available_at=now + datetime.timedelta(seconds=120),
                )
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-ready-second",
                    job_id="job-ready-second",
                    pdf_bytes=pdf_bytes,
                    available_at=now - datetime.timedelta(seconds=10),
                )

                with sf() as db:
                    claimed = runner.claim_next_job(db, now=now)
                assert claimed is not None
                self.assertEqual(claimed.id, "job-ready-second")
                self.assertEqual(claimed.attempt, 1)

                with sf() as db:
                    deleted_job = db.get(JobORM, "job-deleted-first")
                    ready_job = db.get(JobORM, "job-ready-second")
                    future_job = db.get(JobORM, "job-future")
                    assert deleted_job is not None and ready_job is not None and future_job is not None
                    self.assertEqual(deleted_job.status, "CANCELLED")
                    self.assertEqual(deleted_job.error_message, "DOCUMENT_DELETED")
                    self.assertEqual(ready_job.status, "RUNNING")
                    self.assertIsNotNone(ready_job.lease_expires_at)
                    self.assertEqual(future_job.status, "QUEUED")
            finally:
                engine.dispose()

    def test_custom_analyze_handler_succeeds_end_to_end_and_unregistered_fails_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                pdf_bytes = _create_valid_pdf(Path(tmp_dir) / "stage.pdf", pages=2)

                # 1. Without handler registered, ANALYZE promotes PDF then fails cleanly (never fakes ANALYZED)
                _seed_document_and_job(
                    sf, store, doc_id="doc-unreg-a", job_id="job-unreg-a", pdf_bytes=pdf_bytes
                )
                outcome_unreg = runner.run_once()
                self.assertEqual(outcome_unreg, "FAILED")
                with sf() as db:
                    doc_a = db.get(DocumentORM, "doc-unreg-a")
                    job_a = db.get(JobORM, "job-unreg-a")
                    assert doc_a is not None and job_a is not None
                    self.assertEqual(job_a.status, "FAILED")
                    self.assertEqual(job_a.error_message, "PIPELINE_STAGE_NOT_IMPLEMENTED")
                    self.assertNotEqual(doc_a.status, "ANALYZED")
                    self.assertEqual(doc_a.page_count, 2)

                # 2. Unregistered EXPORT also fails cleanly with PIPELINE_STAGE_NOT_IMPLEMENTED
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-unreg-e",
                    job_id="job-unreg-e",
                    pdf_bytes=pdf_bytes,
                    job_type="EXPORT",
                )
                outcome_export = runner.run_once()
                self.assertEqual(outcome_export, "FAILED")
                with sf() as db:
                    job_e = db.get(JobORM, "job-unreg-e")
                    assert job_e is not None
                    self.assertEqual(job_e.status, "FAILED")
                    self.assertEqual(job_e.error_message, "PIPELINE_STAGE_NOT_IMPLEMENTED")

                # 3. Registered custom ANALYZE handler runs end-to-end and cleans staging dir
                seen_contexts: list[StageContext] = []

                def _custom_analyze(ctx: StageContext) -> None:
                    seen_contexts.append(ctx)
                    assert ctx.pdf_path.is_file()
                    assert ctx.staging_dir.is_dir()
                    (ctx.staging_dir / "temp_work.txt").write_text("scratch")
                    with ctx.session_factory() as db:
                        doc = db.get(DocumentORM, ctx.document_id)
                        assert doc is not None
                        doc.status = "ANALYZED"
                        db.commit()

                runner.register_handler("ANALYZE", _custom_analyze)
                _seed_document_and_job(
                    sf, store, doc_id="doc-custom-ok", job_id="job-custom-ok", pdf_bytes=pdf_bytes
                )
                outcome_ok = runner.run_once()
                self.assertEqual(outcome_ok, "SUCCEEDED")
                self.assertEqual(len(seen_contexts), 1)
                self.assertEqual(seen_contexts[0].page_count, 2)
                self.assertFalse(
                    seen_contexts[0].staging_dir.exists(),
                    "Staging dir must be cleaned up after handler succeeds",
                )
                with sf() as db:
                    doc_ok = db.get(DocumentORM, "doc-custom-ok")
                    job_ok = db.get(JobORM, "job-custom-ok")
                    assert doc_ok is not None and job_ok is not None
                    self.assertEqual(doc_ok.status, "ANALYZED")
                    self.assertEqual(job_ok.status, "SUCCEEDED")
                    self.assertIsNone(job_ok.error_message)
            finally:
                engine.dispose()

    def test_transient_failure_requeues_then_dead_letters_at_max_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir, backoff_base_seconds=0.0, backoff_max_seconds=0.0
            )
            try:
                pdf_bytes = _create_valid_pdf(Path(tmp_dir) / "transient.pdf", pages=1)
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-transient",
                    job_id="job-transient",
                    pdf_bytes=pdf_bytes,
                    max_attempts=2,
                )

                def _flaky_handler(_ctx: StageContext) -> None:
                    raise SandboxTimeoutError("simulated stage timeout")

                runner.register_handler("ANALYZE", _flaky_handler)

                # Attempt 1 -> requeued
                self.assertEqual(runner.run_once(), "QUEUED")
                with sf() as db:
                    job = db.get(JobORM, "job-transient")
                    assert job is not None
                    self.assertEqual(job.status, "QUEUED")
                    self.assertEqual(job.attempt, 1)
                    self.assertEqual(job.error_message, "SUBPROCESS_TIMEOUT")

                # Attempt 2 (reuses promoted originals PDF idempotently) -> dead-lettered FAILED
                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    job = db.get(JobORM, "job-transient")
                    assert job is not None
                    self.assertEqual(job.status, "FAILED")
                    self.assertEqual(job.attempt, 2)
                    self.assertEqual(job.error_message, "SUBPROCESS_TIMEOUT")
            finally:
                engine.dispose()

    def test_interleaved_stale_attempt_completion_rejection_promotion_and_heartbeat_loss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir,
                lease_seconds=60,
                heartbeat_interval_seconds=0.08,
                cancel_check_interval_seconds=10.0,
                subprocess_poll_interval_seconds=0.03,
            )
            try:
                valid_bytes = _create_valid_pdf(Path(tmp_dir) / "interleave_ok.pdf", pages=1)
                enc_bytes = _create_encrypted_pdf(Path(tmp_dir) / "interleave_enc.pdf")

                def _supersede_job(job_id: str) -> datetime.datetime:
                    new_lease = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
                        seconds=120
                    )
                    with sf() as db:
                        j = db.get(JobORM, job_id)
                        assert j is not None
                        j.status = "RUNNING"
                        j.attempt = 2
                        j.lease_expires_at = new_lease
                        db.commit()
                    return new_lease

                # (a) Stale attempt 1 completes handler right AFTER attempt 2 commits RUNNING
                _seed_document_and_job(
                    sf, store, doc_id="doc-int-comp", job_id="job-int-comp", pdf_bytes=valid_bytes
                )

                def _handler_interleaved_supersede(_ctx: StageContext) -> None:
                    _supersede_job("job-int-comp")

                runner.register_handler("ANALYZE", _handler_interleaved_supersede)
                self.assertEqual(runner.run_once(), "LEASE_LOST")
                with sf() as db:
                    j_comp = db.get(JobORM, "job-int-comp")
                    assert j_comp is not None
                    self.assertEqual(j_comp.status, "RUNNING")
                    self.assertEqual(j_comp.attempt, 2)

                # (b) Stale attempt 1 rejection right AFTER attempt 2 commits RUNNING
                q_rej = _seed_document_and_job(
                    sf, store, doc_id="doc-int-rej", job_id="job-int-rej", pdf_bytes=enc_bytes
                )
                real_run_sub = run_isolated_subprocess

                def _supersede_after_validation(*args, **kwargs):
                    res = real_run_sub(*args, **kwargs)
                    _supersede_job("job-int-rej")
                    return res

                with mock.patch(
                    "app.worker.runner.run_isolated_subprocess",
                    side_effect=_supersede_after_validation,
                ):
                    self.assertEqual(runner.run_once(), "LEASE_LOST")

                self.assertTrue(
                    q_rej.is_file(),
                    "Stale attempt 1 rejection must NOT unlink attempt 2's quarantine file",
                )
                with sf() as db:
                    d_rej = db.get(DocumentORM, "doc-int-rej")
                    j_rej = db.get(JobORM, "job-int-rej")
                    assert d_rej is not None and j_rej is not None
                    self.assertEqual(d_rej.status, "PENDING_INTAKE")
                    self.assertEqual(j_rej.status, "RUNNING")
                    self.assertEqual(j_rej.attempt, 2)

                # (c) Stale attempt 1 promotion right AFTER attempt 2 commits RUNNING
                q_prom = _seed_document_and_job(
                    sf, store, doc_id="doc-int-prom", job_id="job-int-prom", pdf_bytes=valid_bytes
                )

                def _supersede_before_promotion(*args, **kwargs):
                    res = real_run_sub(*args, **kwargs)
                    _supersede_job("job-int-prom")
                    return res

                with mock.patch(
                    "app.worker.runner.run_isolated_subprocess",
                    side_effect=_supersede_before_promotion,
                ):
                    self.assertEqual(runner.run_once(), "LEASE_LOST")

                self.assertTrue(q_prom.is_file(), "Stale promotion must leave quarantine intact")
                self.assertFalse(
                    (store.storage_root / "originals" / "doc-int-prom.pdf").exists(),
                    "Stale attempt 1 must NOT publish to originals/",
                )
                with sf() as db:
                    j_prom = db.get(JobORM, "job-int-prom")
                    assert j_prom is not None
                    self.assertEqual(j_prom.status, "RUNNING")
                    self.assertEqual(j_prom.attempt, 2)

                # (d) Lease renewal failure during active heartbeat immediately aborts with LEASE_LOST
                q_hb = _seed_document_and_job(
                    sf, store, doc_id="doc-int-hb", job_id="job-int-hb", pdf_bytes=valid_bytes
                )
                hb_ready = threading.Event()
                hb_errors: list[BaseException] = []
                hb_watcher_errors: list[BaseException] = []
                hb_watchers: list[threading.Thread] = []

                def _slow_until_heartbeat(cmd, **kwargs):
                    ready_file = kwargs["staging_dir"] / "hb_ready.flag"

                    def _watch() -> None:
                        try:
                            deadline = time.monotonic() + 5.0
                            while not ready_file.is_file() and time.monotonic() < deadline:
                                time.sleep(0.01)
                            if not ready_file.is_file():
                                raise TimeoutError("Heartbeat readiness sentinel was never created")
                            hb_ready.set()
                        except BaseException as exc:  # pragma: no cover - surfaced below
                            hb_watcher_errors.append(exc)
                            hb_ready.set()

                    w = threading.Thread(target=_watch, daemon=True)
                    hb_watchers.append(w)
                    w.start()
                    return real_run_sub(
                        [
                            sys.executable,
                            "-c",
                            f"import pathlib, time; pathlib.Path({str(ready_file)!r}).write_text('1'); time.sleep(30)",
                        ],
                        staging_dir=kwargs["staging_dir"],
                        timeout_seconds=15.0,
                        max_rss_mb=256.0,
                        poll_interval_seconds=0.03,
                        heartbeat_interval_seconds=0.08,
                        cancel_check_interval_seconds=10.0,
                        on_heartbeat=kwargs["on_heartbeat"],
                        is_cancelled=kwargs["is_cancelled"],
                    )

                def _expire_lease_once_started() -> None:
                    try:
                        if not hb_ready.wait(timeout=5.0):
                            raise TimeoutError("Subprocess did not become ready")
                        with sf() as db:
                            j = db.get(JobORM, "job-int-hb")
                            assert j is not None
                            j.lease_expires_at = datetime.datetime.now(
                                datetime.timezone.utc
                            ) - datetime.timedelta(seconds=10)
                            db.commit()
                    except BaseException as exc:  # pragma: no cover - surfaced below
                        hb_errors.append(exc)

                t_hb = threading.Thread(target=_expire_lease_once_started, daemon=True)
                t_hb.start()
                with mock.patch(
                    "app.worker.runner.run_isolated_subprocess", side_effect=_slow_until_heartbeat
                ):
                    hb_outcome = runner.run_once()
                t_hb.join(timeout=2.0)
                self.assertFalse(t_hb.is_alive())
                for w in hb_watchers:
                    w.join(timeout=2.0)
                    self.assertFalse(w.is_alive())
                self.assertEqual(hb_watcher_errors, [], f"Watcher failed: {hb_watcher_errors}")
                self.assertEqual(hb_errors, [], f"Heartbeat test thread failed: {hb_errors}")
                self.assertEqual(hb_outcome, "LEASE_LOST")
                self.assertTrue(q_hb.is_file(), "Expired heartbeat abort must preserve quarantine")
            finally:
                engine.dispose()

    def test_retry_rejects_tampered_or_symlinked_promoted_original(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(
                tmp_dir, backoff_base_seconds=0.0, backoff_max_seconds=0.0
            )
            try:
                good_bytes = _create_valid_pdf(Path(tmp_dir) / "retry_good.pdf", pages=1)
                tampered_bytes = _create_valid_pdf(Path(tmp_dir) / "retry_tampered.pdf", pages=2)

                # Case 1: Tampered bytes in originals/{doc_id}.pdf -> PDF_CORRUPTED
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-retry-tamper",
                    job_id="job-retry-tamper",
                    pdf_bytes=good_bytes,
                    max_attempts=2,
                )

                handler_calls = {"n": 0}

                def _fail_first_only(_ctx: StageContext) -> None:
                    handler_calls["n"] += 1
                    if handler_calls["n"] == 1:
                        raise SandboxTimeoutError("transient timeout after promotion")

                runner.register_handler("ANALYZE", _fail_first_only)

                self.assertEqual(runner.run_once(), "QUEUED")
                orig_path = store.storage_root / "originals" / "doc-retry-tamper.pdf"
                self.assertTrue(orig_path.is_file())

                orig_path.write_bytes(tampered_bytes)

                self.assertEqual(runner.run_once(), "FAILED")
                self.assertEqual(handler_calls["n"], 1, "Handler must NOT run on tampered original")
                with sf() as db:
                    j = db.get(JobORM, "job-retry-tamper")
                    assert j is not None
                    self.assertEqual(j.status, "FAILED")
                    self.assertEqual(j.error_message, "PDF_CORRUPTED")

                # Case 2: Actual symlink at originals/{doc_id}.pdf -> PDF_CORRUPTED (not INVALID_STORAGE_PATH)
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-retry-sym",
                    job_id="job-retry-sym",
                    pdf_bytes=good_bytes,
                    max_attempts=2,
                )
                sym_calls = {"n": 0}

                def _fail_first_sym(_ctx: StageContext) -> None:
                    sym_calls["n"] += 1
                    if sym_calls["n"] == 1:
                        raise SandboxTimeoutError("transient timeout before symlink swap")

                runner.register_handler("ANALYZE", _fail_first_sym)
                self.assertEqual(runner.run_once(), "QUEUED")

                outside_copy = Path(tmp_dir) / "outside_same_bytes.pdf"
                outside_copy.write_bytes(good_bytes)
                orig_sym = store.storage_root / "originals" / "doc-retry-sym.pdf"
                orig_sym.unlink()
                orig_sym.symlink_to(outside_copy)

                self.assertEqual(runner.run_once(), "FAILED")
                self.assertEqual(sym_calls["n"], 1, "Handler must NOT run on symlinked original")
                with sf() as db:
                    j_sym = db.get(JobORM, "job-retry-sym")
                    assert j_sym is not None
                    self.assertEqual(j_sym.status, "FAILED")
                    self.assertEqual(j_sym.error_message, "PDF_CORRUPTED")
            finally:
                engine.dispose()

    def test_unauthorized_tombstone_cas_failure_never_deletes_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                valid_bytes = _create_valid_pdf(Path(tmp_dir) / "unauth_tomb.pdf", pages=1)
                q_path = _seed_document_and_job(
                    sf, store, doc_id="doc-unauth-tomb", job_id="job-unauth-tomb", pdf_bytes=valid_bytes
                )
                real_run_sub = run_isolated_subprocess

                # Simulate retention / attempt 2 already taking over (job CANCELLED/reclaimed) AND doc tombstoned
                def _already_cancelled_after_validation(*args, **kwargs):
                    res = real_run_sub(*args, **kwargs)
                    with sf() as db:
                        doc = db.get(DocumentORM, "doc-unauth-tomb")
                        job = db.get(JobORM, "job-unauth-tomb")
                        assert doc is not None and job is not None
                        doc.deleted_at = datetime.datetime.now(datetime.timezone.utc)
                        job.attempt = 2
                        job.status = "RUNNING"
                        db.commit()
                    return res

                with mock.patch(
                    "app.worker.runner.run_isolated_subprocess",
                    side_effect=_already_cancelled_after_validation,
                ):
                    outcome = runner.run_once()

                self.assertEqual(outcome, "LEASE_LOST")
                self.assertTrue(
                    q_path.is_file(),
                    "Failed tombstone CAS must NEVER delete another owner's quarantine file",
                )
                self.assertFalse((store.storage_root / "originals" / "doc-unauth-tomb.pdf").exists())

                # Direct _mark_job_cancelled_tombstoned must raise LeaseLostError on CAS failure
                with sf() as db:
                    j_row = db.get(JobORM, "job-unauth-tomb")
                    assert j_row is not None
                    stale_snapshot = ClaimedJob(
                        id=j_row.id,
                        document_id=j_row.document_id,
                        job_type=j_row.job_type,
                        attempt=1,
                        max_attempts=j_row.max_attempts,
                    )
                with self.assertRaises(LeaseLostError):
                    runner._mark_job_cancelled_tombstoned(job=stale_snapshot)
            finally:
                engine.dispose()

    def test_sqlite_begin_immediate_lock_wait_prevents_expired_lease_resurrection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir, lease_seconds=60)
            try:
                valid_bytes = _create_valid_pdf(Path(tmp_dir) / "sqlite_lock.pdf", pages=1)
                # Lease expires in 0.15s
                now = datetime.datetime.now(datetime.timezone.utc)
                short_expiry = now + datetime.timedelta(milliseconds=150)
                _seed_document_and_job(
                    sf,
                    store,
                    doc_id="doc-sql-lock",
                    job_id="job-sql-lock",
                    pdf_bytes=valid_bytes,
                    job_status="RUNNING",
                    attempt=1,
                    lease_expires_at=short_expiry,
                )

                lock_held = threading.Event()
                holder_errors: list[BaseException] = []

                def _hold_sqlite_write_lock() -> None:
                    try:
                        with sf() as db:
                            raw = db.connection().connection.dbapi_connection
                            assert raw is not None
                            if raw.in_transaction:
                                raw.rollback()
                            raw.execute("BEGIN IMMEDIATE")
                            lock_held.set()
                            # Hold write lock past the 0.15s lease expiry
                            time.sleep(0.35)
                            db.commit()
                    except BaseException as exc:  # pragma: no cover - surfaced below
                        holder_errors.append(exc)
                        lock_held.set()

                t_holder = threading.Thread(target=_hold_sqlite_write_lock, daemon=True)
                t_holder.start()
                self.assertTrue(lock_held.wait(timeout=5.0))

                # renew_lease must block on BEGIN IMMEDIATE, sample `now` AFTER lock wait, and return False
                renewed = renew_lease(sf, "job-sql-lock", expected_attempt=1, lease_seconds=60)
                t_holder.join(timeout=2.0)
                self.assertFalse(t_holder.is_alive())
                self.assertEqual(holder_errors, [], f"Holder thread failed: {holder_errors}")
                self.assertFalse(
                    renewed,
                    "renew_lease waiting on SQLite write lock must NOT resurrect an expired lease",
                )
            finally:
                engine.dispose()

    def test_promotion_rollback_removes_only_our_inode_before_commit_and_keeps_on_uncertain_commit(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, engine, sf, store, runner = _setup_worker_env(tmp_dir)
            try:
                valid_bytes = _create_valid_pdf(Path(tmp_dir) / "prom_rb.pdf", pages=1)

                # Case 1: Failure BEFORE db.commit() (e.g. record_audit_event raises) removes our published inode
                q_pre = _seed_document_and_job(
                    sf, store, doc_id="doc-rb-pre", job_id="job-rb-pre", pdf_bytes=valid_bytes
                )
                with sf() as db:
                    c_pre = runner.claim_next_job(db)
                assert c_pre is not None

                with (
                    mock.patch(
                        "app.worker.runner.record_audit_event",
                        side_effect=RuntimeError("pre-commit audit failure"),
                    ),
                    self.assertRaises(RuntimeError),
                ):
                    runner.run_intake_and_promote(job=c_pre)

                self.assertFalse(
                    (store.storage_root / "originals" / "doc-rb-pre.pdf").exists(),
                    "Pre-commit failure must remove our newly published inode before rollback",
                )
                self.assertTrue(q_pre.is_file(), "Quarantine must stay intact on pre-commit failure")

                # Case 1b: If originals/{doc_id}.pdf was replaced with a newer inode before pre-commit failure,
                # rollback MUST preserve the replacement inode!
                replacement_bytes = _create_valid_pdf(Path(tmp_dir) / "prom_rb_repl.pdf", pages=2)
                _seed_document_and_job(
                    sf, store, doc_id="doc-rb-repl", job_id="job-rb-repl", pdf_bytes=valid_bytes
                )
                with sf() as db:
                    c_repl = runner.claim_next_job(db)
                assert c_repl is not None

                def _replace_published_inode_then_fail(*_args, **_kwargs) -> None:
                    dest = store.storage_root / "originals" / "doc-rb-repl.pdf"
                    newer = dest.parent / "newer_inode.tmp"
                    newer.write_bytes(replacement_bytes)
                    os.replace(newer, dest)
                    raise RuntimeError("pre-commit audit failure after newer inode swap")

                with (
                    mock.patch(
                        "app.worker.runner.record_audit_event",
                        side_effect=_replace_published_inode_then_fail,
                    ),
                    self.assertRaises(RuntimeError),
                ):
                    runner.run_intake_and_promote(job=c_repl)

                repl_dest = store.storage_root / "originals" / "doc-rb-repl.pdf"
                self.assertTrue(
                    repl_dest.is_file(),
                    "Pre-commit rollback must NOT delete a replacement inode at originals/{doc_id}.pdf",
                )
                self.assertEqual(repl_dest.read_bytes(), replacement_bytes)

                # Case 2: Failure AT db.commit() (uncertain commit) must NOT blindly delete destination
                _seed_document_and_job(
                    sf, store, doc_id="doc-rb-commit", job_id="job-rb-commit", pdf_bytes=valid_bytes
                )
                with sf() as db:
                    c_com = runner.claim_next_job(db)
                assert c_com is not None

                orig_session_commit = sf().commit

                def _fail_commit_once(session_self) -> None:
                    raise RuntimeError("uncertain commit transport failure")

                with (
                    mock.patch.object(
                        type(sf()), "commit", autospec=True, side_effect=_fail_commit_once
                    ),
                    self.assertRaises(RuntimeError),
                ):
                    runner.run_intake_and_promote(job=c_com)
                _ = orig_session_commit

                self.assertTrue(
                    (store.storage_root / "originals" / "doc-rb-commit.pdf").is_file(),
                    "Uncertain db.commit() error must NOT blindly delete promoted original",
                )
            finally:
                engine.dispose()


class TestWorkerDockerAndBoundaryHygiene(unittest.TestCase):
    """Verify Dockerfile, docker-compose.yml, and parent-worker PyMuPDF isolation."""

    def test_dockerfile_and_compose_worker_hardening(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        dockerfile_text = (repo_root / "docker" / "Dockerfile").read_text(encoding="utf-8")

        worker_stage_start = dockerfile_text.index("FROM python-base AS worker")
        ml_stage_start = dockerfile_text.index("FROM python-base AS ml-service")
        worker_stage = dockerfile_text[worker_stage_start:ml_stage_start]

        for required_token in (
            "tesseract-ocr",
            "tesseract-ocr-vie",
            "tesseract-ocr-eng",
            "poppler-utils",
            "qpdf",
            "libgl1",
            "libglib2.0-0",
            "libgomp1",
            "USER appuser",
            "HEALTHCHECK NONE",
            'CMD ["python", "-m", "app.worker.runner"]',
        ):
            self.assertIn(required_token, worker_stage)
        self.assertNotIn("time.sleep", worker_stage)

        compose = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
        worker_svc = compose["services"]["worker"]
        self.assertEqual(worker_svc["command"], ["python", "-m", "app.worker.runner"])
        self.assertEqual(worker_svc["networks"], ["backend_internal"])
        self.assertIs(worker_svc["read_only"], True)
        self.assertIn("ALL", worker_svc["cap_drop"])
        self.assertIn("no-new-privileges:true", worker_svc["security_opt"])
        self.assertIn(
            "ALLOW_INSECURE_DEV_JWT=${ALLOW_INSECURE_DEV_JWT:-false}",
            worker_svc["environment"],
        )

    def test_parent_worker_modules_never_import_fitz(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        for py_file in (
            repo_root / "app" / "worker" / "__init__.py",
            repo_root / "app" / "worker" / "sandbox.py",
            repo_root / "app" / "worker" / "runner.py",
        ):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(
                            alias.name.split(".")[0],
                            ("fitz", "pymupdf"),
                            f"Parent worker module {py_file.name} must not import PyMuPDF",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(
                        node.module.split(".")[0],
                        ("fitz", "pymupdf"),
                        f"Parent worker module {py_file.name} must not import PyMuPDF",
                    )


if __name__ == "__main__":
    unittest.main()
