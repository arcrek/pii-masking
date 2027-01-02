"""End-to-end, security, crash-recovery, and PostgreSQL 16 tests for BE-06 Worker Pipeline Orchestrator."""

from __future__ import annotations

import ast
import datetime
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pymupdf
from sqlalchemy import select

from app.contracts.ml_service import (
    MAX_CHARS_PER_BLOCK,
    MAX_DETECT_BLOCKS,
    MAX_TOTAL_CHARS,
    DetectBlockResult,
    DetectedSpanDTO,
    DetectResponse,
)
from app.db.models import (
    AuditLogORM,
    Base,
    DetectedEntityORM,
    DocumentORM,
    DocumentPageORM,
    ExportArtifactORM,
    JobORM,
    ReviewRegionORM,
    ReviewRevisionORM,
    UserORM,
    VerificationReportORM,
)
from app.db.session import create_db_engine, create_session_factory
from app.ml_service.client import MlServiceUnavailableError
from app.security.errors import ApiException
from app.storage.local_store import LocalDocumentStore
from app.verification.models import sha256_text
from app.verification.pii_rescan import normalize_span_text
from app.worker.runner import StageContext, WorkerRunner
from app.worker.stages.analyze_stage import (
    _default_ml_client_factory,
    _pack_ml_batches,
    _split_page_text_chunks,
    handle_analyze,
    parse_page_retry_key,
)
from app.worker.stages.export_stage import handle_export, parse_export_revision_no
from config.system_config import SystemConfig

_REPO_ROOT = Path(__file__).resolve().parent.parent
_TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()
_REQUIRE_PG16 = os.environ.get("REQUIRE_PG16_TESTS", "").strip().lower() in ("1", "true", "yes")


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _make_sample_pdf(path: Path, page_lines: Sequence[Sequence[str]]) -> Tuple[int, str]:
    """Create a real multi-page PDF with selectable native text and return (size, sha256)."""
    doc = pymupdf.open()
    for lines in page_lines:
        page = doc.new_page(width=612, height=792)
        y = 72.0
        for line in lines:
            page.insert_text((72.0, y), line, fontsize=12)
            y += 24.0
    doc.save(str(path), garbage=4, deflate=True)
    doc.close()
    raw = path.read_bytes()
    return len(raw), hashlib.sha256(raw).hexdigest()


def _make_valid_png(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=100, height=100)
    pix = page.get_pixmap(dpi=72, alpha=False)
    pix.save(str(path))
    doc.close()


def _ensure_qpdf_binary(tmp_dir: Path) -> str:
    """Return real qpdf when installed (CI), else create a local stub emitting clean qpdf JSON."""
    existing = shutil.which("qpdf")
    if existing:
        return existing
    stub_path = tmp_dir / "qpdf_stub.py"
    stub_code = """#!/usr/bin/env python3
import json
import sys

payload = {
    "version": "2",
    "objects": {
        "obj:1 0 R": {
            "value": {
                "/Type": "/Catalog",
                "/Pages": "2 0 R",
            }
        },
        "obj:2 0 R": {
            "value": {
                "/Type": "/Pages",
                "/Count": 1,
                "/Kids": ["3 0 R"],
            }
        },
        "obj:3 0 R": {
            "value": {
                "/Type": "/Page",
                "/MediaBox": [0, 0, 612, 792],
            }
        },
    },
    "trailer": {
        "value": {
            "/Root": "1 0 R",
        }
    },
}
sys.stdout.write(json.dumps(payload))
"""
    stub_path.write_text(stub_code, encoding="utf-8")
    os.chmod(stub_path, 0o755)
    return str(stub_path)


def _create_test_redactor_script(tmp_dir: Path) -> Path:
    """Create a real destructive PyMuPDF redactor subprocess matching SE4's RedactionRequest CLI."""
    script = tmp_dir / "test_redactor.py"
    code = """import argparse
import json
from pathlib import Path
import pymupdf
from app.contracts.geometry import visual_to_unrot_rect

parser = argparse.ArgumentParser()
parser.add_argument("--input", required=True)
parser.add_argument("--output", required=True)
parser.add_argument("--plan", required=True)
parser.add_argument("--report", required=False)
parser.add_argument("--expected-document-id", required=False)
args = parser.parse_args()

plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
assert plan["revision_status"] == "LOCKED"
if args.expected_document_id:
    assert plan["document_id"] == args.expected_document_id

doc = pymupdf.open(args.input)
redacted_boxes = 0
for reg in plan.get("regions", []):
    if reg.get("status") not in ("ACCEPTED", "MANUAL"):
        continue
    pno = int(reg["page_number"])
    page = doc[pno - 1]
    crop = page.cropbox
    rot = int(page.rotation) % 360
    for rect in reg.get("visual_rects", []):
        unrot = visual_to_unrot_rect(
            tuple(rect),
            unrot_width=float(crop.width),
            unrot_height=float(crop.height),
            rotation_deg=rot,
        )
        page.add_redact_annot(pymupdf.Rect(*unrot.as_tuple()), fill=(0, 0, 0))
        redacted_boxes += 1

for page in doc:
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)

doc.set_metadata({})
doc.save(args.output, garbage=4, deflate=True, clean=True)
doc.close()

if args.report:
    Path(args.report).write_text(
        json.dumps({"status": "OK", "redacted_boxes": redacted_boxes}),
        encoding="utf-8",
    )
"""
    script.write_text(code, encoding="utf-8")
    return script


class _FakeMlClient:
    """Deterministic offset-only fake MlServiceClient for tests."""

    def __init__(
        self,
        *,
        patterns: Sequence[Tuple[str, str, str]],
        model_version: str = "test-ner-1.0",
        degraded: bool = False,
        on_call: Optional[Callable[[List[Any]], None]] = None,
        raise_exc: Optional[Exception] = None,
    ) -> None:
        self.patterns = list(patterns)
        self.model_version = model_version
        self.degraded = degraded
        self.on_call = on_call
        self.raise_exc = raise_exc
        self.calls: List[Dict[str, Any]] = []

    def detect_blocks(
        self,
        blocks: Sequence[Any],
        request_id: Optional[str] = None,
    ) -> DetectResponse:
        self.calls.append({"request_id": request_id, "block_count": len(blocks)})
        if self.on_call is not None:
            self.on_call(list(blocks))
        if self.raise_exc is not None:
            raise self.raise_exc

        results: List[DetectBlockResult] = []
        for blk in blocks:
            text = blk.text if hasattr(blk, "text") else blk["text"]
            block_id = blk.block_id if hasattr(blk, "block_id") else blk["block_id"]
            spans: List[DetectedSpanDTO] = []
            for needle, raw_label, canonical_group in self.patterns:
                start = 0
                while True:
                    idx = text.find(needle, start)
                    if idx < 0:
                        break
                    spans.append(
                        DetectedSpanDTO(
                            entity_id=str(uuid.uuid4()),
                            start=idx,
                            end=idx + len(needle),
                            raw_label=raw_label,
                            canonical_group=canonical_group,
                            score=0.98,
                            source="model",
                            model_version=self.model_version,
                        )
                    )
                    start = idx + len(needle)
            results.append(
                DetectBlockResult(
                    block_id=block_id,
                    detected_lang="en",
                    spans=spans,
                )
            )
        return DetectResponse(
            request_id=request_id or "req-test",
            model_version=self.model_version,
            degraded=self.degraded,
            results=results,
        )

    def close(self) -> None:
        return None


def _seed_user_and_doc(
    session_factory: Any,
    store: LocalDocumentStore,
    *,
    page_lines: Sequence[Sequence[str]],
    doc_id: Optional[str] = None,
    user_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    create_job: bool = True,
) -> Tuple[str, str, Optional[str]]:
    uid = user_id or str(uuid.uuid4())
    did = doc_id or str(uuid.uuid4())
    store.ensure_dirs()
    quarantine_path = store.temp_storage_dir / f"quarantine_{did}.pdf"
    size_bytes, sha256_hex = _make_sample_pdf(quarantine_path, page_lines)

    jid: Optional[str] = str(uuid.uuid4()) if create_job else None
    with session_factory() as db:
        if db.get(UserORM, uid) is None:
            db.add(
                UserORM(
                    id=uid,
                    username=f"user_{uid[:8]}",
                    password_hash="not-a-real-hash",
                    role="reviewer",
                    is_active=True,
                )
            )
            db.flush()
        db.add(
            DocumentORM(
                id=did,
                owner_id=uid,
                original_filename="sample.pdf",
                file_size_bytes=size_bytes,
                sha256_checksum=sha256_hex,
                status="PENDING_INTAKE",
                page_count=0,
                storage_path=str(quarantine_path),
            )
        )
        db.flush()
        if jid is not None:
            db.add(
                JobORM(
                    id=jid,
                    document_id=did,
                    job_type="ANALYZE",
                    status="QUEUED",
                    attempt=0,
                    max_attempts=3,
                    available_at=_utc_now(),
                    idempotency_key=idempotency_key or f"analyze:{did}:v1",
                )
            )
        db.commit()
    return uid, did, jid


class TestAtomicStorageAndGuards(unittest.TestCase):
    """Unit and security tests for LocalDocumentStore atomic writes and PyMuPDF AST guards."""

    def test_preview_and_export_atomic_writes_and_negative_security_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = LocalDocumentStore(
                storage_root=root / "private",
                temp_storage_dir=root / "temp",
            )
            store.ensure_dirs()

            doc_id = str(uuid.uuid4())
            export_id = str(uuid.uuid4())
            src_png = root / "src.png"
            _make_valid_png(src_png)

            dest_png = store.write_preview_png_atomic(
                doc_id=doc_id,
                page_number=1,
                source_path=src_png,
            )
            self.assertEqual(dest_png, (root / "private" / "previews" / doc_id / "page_1.png").resolve())
            self.assertEqual(stat.S_IMODE(dest_png.stat().st_mode), 0o640)
            self.assertEqual(store.resolve_preview_png(doc_id=doc_id, page_number=1), dest_png)

            # Negative: invalid PNG header rejected with zero orphan temp files
            bad_png = root / "bad.png"
            bad_png.write_bytes(b"NOT_A_PNG_FILE_BYTES")
            with self.assertRaises(ApiException) as ctx_bad_png:
                store.write_preview_png_atomic(doc_id=doc_id, page_number=2, source_path=bad_png)
            self.assertEqual(ctx_bad_png.exception.error_code, "INVALID_PREVIEW_ARTIFACT")
            self.assertEqual(list(dest_png.parent.glob(".tmp_*")), [])

            # Negative: symlink source rejected
            sym_png = root / "sym.png"
            sym_png.symlink_to(src_png)
            with self.assertRaises(ApiException) as ctx_sym:
                store.write_preview_png_atomic(doc_id=doc_id, page_number=2, source_path=sym_png)
            self.assertEqual(ctx_sym.exception.error_code, "INVALID_PREVIEW_ARTIFACT")

            # Negative: symlink destination directory rejected
            evil_doc = str(uuid.uuid4())
            outside_dir = root / "outside"
            outside_dir.mkdir()
            (root / "private" / "previews" / evil_doc).symlink_to(outside_dir)
            with self.assertRaises(ApiException) as ctx_dir_sym:
                store.write_preview_png_atomic(doc_id=evil_doc, page_number=1, source_path=src_png)
            self.assertEqual(ctx_dir_sym.exception.error_code, "INVALID_STORAGE_PATH")

            # Export PDF atomic promotion + open_verified_export_pdf parity
            src_pdf = root / "redacted.pdf"
            size_b, expected_sha = _make_sample_pdf(src_pdf, [["Redacted output"]])
            dest_pdf, out_size, out_sha = store.promote_export_pdf_atomic(
                doc_id=doc_id,
                export_id=export_id,
                source_path=src_pdf,
                expected_sha256=expected_sha,
            )
            self.assertEqual(out_size, size_b)
            self.assertEqual(out_sha, expected_sha)
            self.assertEqual(stat.S_IMODE(dest_pdf.stat().st_mode), 0o640)
            fh, verified_size = store.open_verified_export_pdf(
                export_storage_path=str(dest_pdf),
                expected_sha256=out_sha,
            )
            try:
                self.assertEqual(verified_size, size_b)
                self.assertTrue(fh.read(5) == b"%PDF-")
            finally:
                fh.close()

            # Negative: checksum mismatch fails closed with zero orphan temp files
            with self.assertRaises(ApiException) as ctx_sha:
                store.promote_export_pdf_atomic(
                    doc_id=doc_id,
                    export_id=str(uuid.uuid4()),
                    source_path=src_pdf,
                    expected_sha256="0" * 64,
                )
            self.assertEqual(ctx_sha.exception.error_code, "ARTIFACT_INTEGRITY_ERROR")
            self.assertEqual(list(dest_pdf.parent.glob(".tmp_*")), [])

            # Negative: invalid %PDF- header rejected
            bad_pdf = root / "bad.pdf"
            bad_pdf.write_bytes(b"NOT_A_PDF_HEADER")
            with self.assertRaises(ApiException) as ctx_pdf:
                store.promote_export_pdf_atomic(
                    doc_id=doc_id,
                    export_id=str(uuid.uuid4()),
                    source_path=bad_pdf,
                )
            self.assertEqual(ctx_pdf.exception.error_code, "CORRUPT_EXPORT_ARTIFACT")

            # Purge cleans both previews and exports cleanly
            removed = store.purge_document_artifacts(doc_id=doc_id)
            self.assertGreaterEqual(removed, 2)
            self.assertFalse(dest_png.exists())
            self.assertFalse(dest_pdf.exists())

    def test_zero_pymupdf_in_parent_stage_and_verify_modules(self) -> None:
        guarded = (
            _REPO_ROOT / "app" / "storage" / "local_store.py",
            _REPO_ROOT / "app" / "worker" / "runner.py",
            _REPO_ROOT / "app" / "worker" / "stages" / "__init__.py",
            _REPO_ROOT / "app" / "worker" / "stages" / "analyze_stage.py",
            _REPO_ROOT / "app" / "worker" / "stages" / "export_stage.py",
            _REPO_ROOT / "app" / "worker" / "stages" / "verify_subprocess.py",
        )
        for py_file in guarded:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(
                            alias.name.split(".")[0],
                            ("fitz", "pymupdf"),
                            f"Forbidden PyMuPDF import in {py_file}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(
                        node.module.split(".")[0],
                        ("fitz", "pymupdf"),
                        f"Forbidden PyMuPDF import in {py_file}",
                    )

    def test_ml_chunking_and_key_parsers(self) -> None:
        long_text = ("word " * 25_000).strip()
        chunks = _split_page_text_chunks(1, long_text)
        self.assertGreaterEqual(len(chunks), 3)
        for ch in chunks:
            self.assertLessEqual(len(ch.block.text), MAX_CHARS_PER_BLOCK)
            self.assertEqual(
                long_text[ch.char_offset : ch.char_offset + len(ch.block.text)],
                ch.block.text,
            )

        many_chunks = []
        for pno in range(1, 80):
            many_chunks.extend(_split_page_text_chunks(pno, "A" * 5000))
        batches = _pack_ml_batches(many_chunks)
        self.assertGreaterEqual(len(batches), 2)
        for batch in batches:
            self.assertLessEqual(len(batch), MAX_DETECT_BLOCKS)
            self.assertLessEqual(sum(len(c.block.text) for c in batch), MAX_TOTAL_CHARS)

        doc_id = str(uuid.uuid4())
        self.assertIsNone(parse_page_retry_key(f"analyze:{doc_id}:v1", doc_id))
        self.assertEqual(parse_page_retry_key(f"retry:{doc_id}:p3:r2", doc_id), (3, 2))
        self.assertEqual(parse_export_revision_no(f"export:{doc_id}:r4", doc_id), 4)
        self.assertEqual(parse_export_revision_no(f"export:{doc_id}:r4:abcdef1234", doc_id), 4)

        client = _default_ml_client_factory(
            SystemConfig(
                ml_service_url="http://ml-service.test:8001",
                ml_service_token="unit-test-token-12345678",
                job_timeout_seconds=45,
            )
        )
        try:
            self.assertEqual(client.base_url, "http://ml-service.test:8001")
        finally:
            client.close()


class TestBe06WorkerPipelineE2E(unittest.TestCase):
    """End-to-end tests covering ANALYZE, PAGE_RETRY, BE-07 crash recovery, EXPORT, and tombstones."""

    def _build_env(self, td: str) -> Tuple[Path, SystemConfig, LocalDocumentStore, Any, Any]:
        root = Path(td)
        db_url = f"sqlite:///{root / 'be06.db'}"
        cfg = SystemConfig(
            app_env="test",
            database_url=db_url,
            storage_root=root / "private",
            temp_storage_dir=root / "temp",
            ml_service_url="http://ml-service.test:8001",
            ml_service_token="test-ml-token-secret-value-0001",
            job_timeout_seconds=60,
        )
        store = LocalDocumentStore(
            storage_root=cfg.storage_root,
            temp_storage_dir=cfg.temp_storage_dir,
        )
        store.ensure_dirs()
        engine = create_db_engine(db_url)
        Base.metadata.create_all(engine)
        session_factory = create_session_factory(engine)
        return root, cfg, store, engine, session_factory

    def test_analyze_page_retry_and_be07_crash_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, cfg, store, engine, sf = self._build_env(td)
            try:
                _, doc_id, job_id = _seed_user_and_doc(
                    sf,
                    store,
                    page_lines=[
                        ["Contact alice@example.com for details."],
                        ["Call 0912345678 immediately."],
                    ],
                )
                fake_ml = _FakeMlClient(
                    patterns=[
                        ("alice@example.com", "EMAIL", "EMAIL"),
                        ("0912345678", "PHONE", "PHONE"),
                    ]
                )

                def _analyze_handler(ctx: StageContext) -> str:
                    return handle_analyze(ctx, ml_client_factory=lambda _c: fake_ml)

                runner = WorkerRunner(
                    config=cfg,
                    session_factory=sf,
                    store=store,
                    handlers={"ANALYZE": _analyze_handler},
                )
                outcome = runner.run_once()
                self.assertEqual(outcome, "SUCCEEDED")

                with sf() as db:
                    doc = db.get(DocumentORM, doc_id)
                    assert doc is not None
                    self.assertEqual(doc.status, "ANALYZED")
                    self.assertEqual(doc.page_count, 2)

                    pages = list(
                        db.execute(
                            select(DocumentPageORM)
                            .where(DocumentPageORM.document_id == doc_id)
                            .order_by(DocumentPageORM.page_number.asc())
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(len(pages), 2)
                    self.assertEqual(pages[0].classification, "NATIVE")
                    self.assertIsInstance(pages[0].warnings, list)
                    self.assertTrue(Path(pages[0].preview_path or "").is_file())
                    self.assertTrue(Path(pages[1].preview_path or "").is_file())

                    entities = list(
                        db.execute(
                            select(DetectedEntityORM).where(DetectedEntityORM.document_id == doc_id)
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(len(entities), 2)
                    for ent in entities:
                        self.assertEqual(len(ent.text_hash or ""), 64)

                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    self.assertEqual(rev1.status, "DRAFT")

                    regions = list(
                        db.execute(
                            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(len(regions), 2)
                    self.assertTrue(all(r.status == "PROPOSED" and r.provenance == "auto" for r in regions))

                    job_row = db.get(JobORM, job_id)
                    assert job_row is not None
                    self.assertEqual(job_row.status, "SUCCEEDED")

                # BE-07 Crash Recovery / Retry Idempotency: re-run ANALYZE job attempt 2 over existing rows
                with sf() as db:
                    job_row = db.get(JobORM, job_id)
                    assert job_row is not None
                    job_row.status = "QUEUED"
                    job_row.available_at = _utc_now()
                    db.commit()

                self.assertEqual(runner.run_once(), "SUCCEEDED")
                with sf() as db:
                    self.assertEqual(
                        len(
                            db.execute(
                                select(DocumentPageORM).where(DocumentPageORM.document_id == doc_id)
                            )
                            .scalars()
                            .all()
                        ),
                        2,
                    )
                    self.assertEqual(
                        len(
                            db.execute(
                                select(ReviewRevisionORM).where(ReviewRevisionORM.document_id == doc_id)
                            )
                            .scalars()
                            .all()
                        ),
                        1,
                    )

                # PAGE_RETRY: supersede rev 1 -> create rev 2 DRAFT with a MANUAL region on page 1
                manual_region_id = str(uuid.uuid4())
                retry_job_id = str(uuid.uuid4())
                with sf() as db:
                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    rev1_regions = list(
                        db.execute(
                            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                        )
                        .scalars()
                        .all()
                    )
                    rev1.status = "SUPERSEDED"
                    db.flush()

                    rev2 = ReviewRevisionORM(
                        id=str(uuid.uuid4()),
                        document_id=doc_id,
                        revision_no=2,
                        status="DRAFT",
                        reviewed_pages={"1": False, "2": True},
                    )
                    db.add(rev2)
                    db.flush()

                    for prev in rev1_regions:
                        db.add(
                            ReviewRegionORM(
                                id=str(uuid.uuid4()),
                                revision_id=rev2.id,
                                entity_id=prev.entity_id,
                                page_number=prev.page_number,
                                canonical_group=prev.canonical_group,
                                visual_rects=prev.visual_rects,
                                status=prev.status,
                                provenance=prev.provenance,
                            )
                        )
                    db.add(
                        ReviewRegionORM(
                            id=manual_region_id,
                            revision_id=rev2.id,
                            entity_id=None,
                            page_number=1,
                            canonical_group="MANUAL",
                            visual_rects=[[10.0, 10.0, 40.0, 25.0]],
                            status="MANUAL",
                            provenance="manual",
                        )
                    )
                    db.add(
                        JobORM(
                            id=retry_job_id,
                            document_id=doc_id,
                            job_type="ANALYZE",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"retry:{doc_id}:p1:r2",
                        )
                    )
                    db.commit()

                # Page 1 retry discovers a new span ("Contact") while preserving MANUAL & page 2
                fake_ml_retry = _FakeMlClient(patterns=[("Contact", "PERSON", "PERSON")])
                runner.register_handler(
                    "ANALYZE",
                    lambda ctx: handle_analyze(ctx, ml_client_factory=lambda _c: fake_ml_retry),
                )
                self.assertEqual(runner.run_once(), "SUCCEEDED")

                with sf() as db:
                    rev2 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 2,
                        )
                    ).scalar_one()
                    r2_regions = list(
                        db.execute(
                            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev2.id)
                        )
                        .scalars()
                        .all()
                    )
                    p1_manual = [r for r in r2_regions if r.id == manual_region_id]
                    p1_auto = [r for r in r2_regions if r.page_number == 1 and r.provenance == "auto"]
                    p2_auto = [r for r in r2_regions if r.page_number == 2 and r.provenance == "auto"]

                    self.assertEqual(len(p1_manual), 1)
                    self.assertEqual(len(p1_auto), 1)
                    self.assertEqual(p1_auto[0].canonical_group, "PERSON")
                    self.assertEqual(len(p2_auto), 1)
                    self.assertEqual(p2_auto[0].canonical_group, "PHONE")
                    self.assertFalse(rev2.reviewed_pages["1"])
                    self.assertTrue(rev2.reviewed_pages["2"])

                    analyze_audits = list(
                        db.execute(
                            select(AuditLogORM).where(
                                AuditLogORM.action.in_(
                                    ["ANALYZE_COMPLETED", "PAGE_RETRY_COMPLETED"]
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    by_action = {row.action: row for row in analyze_audits}
                    self.assertIn("ANALYZE_COMPLETED", by_action)
                    self.assertIn("PAGE_RETRY_COMPLETED", by_action)
                    self.assertEqual(by_action["ANALYZE_COMPLETED"].resource_type, "document")
                    self.assertEqual(
                        by_action["ANALYZE_COMPLETED"].metadata_["model_version"],
                        "test-ner-1.0",
                    )
                    self.assertEqual(by_action["PAGE_RETRY_COMPLETED"].resource_type, "document")
                    self.assertEqual(
                        by_action["PAGE_RETRY_COMPLETED"].metadata_["model_version"],
                        "test-ner-1.0",
                    )
                    self.assertEqual(
                        by_action["PAGE_RETRY_COMPLETED"].metadata_["page_number"],
                        1,
                    )
                    for row in analyze_audits:
                        serialized = str(row.metadata_ or "")
                        self.assertNotIn("alice@example.com", serialized)
                        self.assertNotIn("0912345678", serialized)

                # Negative: superseded PAGE_RETRY fails terminally without retries
                stale_retry_id = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=stale_retry_id,
                            document_id=doc_id,
                            job_type="ANALYZE",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"retry:{doc_id}:p1:r1",
                        )
                    )
                    db.commit()
                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    stale_job = db.get(JobORM, stale_retry_id)
                    assert stale_job is not None
                    self.assertEqual(stale_job.status, "FAILED")
                    self.assertEqual(stale_job.attempt, 1)
                    self.assertEqual(stale_job.error_message, "PAGE_RETRY_SUPERSEDED")
            finally:
                engine.dispose()

    def test_export_pass_fail_inconclusive_and_tamper_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, cfg, store, engine, sf = self._build_env(td)
            qpdf_bin = _ensure_qpdf_binary(root)
            redactor_script = _create_test_redactor_script(root)

            def _build_redaction_cmd(
                input_pdf: Path,
                output_pdf: Path,
                plan_json: Path,
                report_json: Path,
                doc_id: str,
            ) -> Sequence[str]:
                return [
                    sys.executable,
                    str(redactor_script),
                    "--input",
                    str(input_pdf),
                    "--output",
                    str(output_pdf),
                    "--plan",
                    str(plan_json),
                    "--report",
                    str(report_json),
                    "--expected-document-id",
                    doc_id,
                ]

            try:
                _, doc_id, _ = _seed_user_and_doc(
                    sf,
                    store,
                    page_lines=[
                        ["Secret email alice@example.com and allowed tag BETA99."],
                    ],
                )
                analyze_ml = _FakeMlClient(
                    patterns=[
                        ("alice@example.com", "EMAIL", "EMAIL"),
                        ("BETA99", "ID_NUMBER", "ID_NUMBER"),
                    ]
                )

                runner = WorkerRunner(
                    config=cfg,
                    session_factory=sf,
                    store=store,
                    handlers={
                        "ANALYZE": lambda ctx: handle_analyze(
                            ctx, ml_client_factory=lambda _c: analyze_ml
                        ),
                    },
                )
                self.assertEqual(runner.run_once(), "SUCCEEDED")

                # Lock revision 1: ACCEPT alice@example.com, REJECT BETA99
                with sf() as db:
                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    regs = list(
                        db.execute(
                            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                        )
                        .scalars()
                        .all()
                    )
                    for reg in regs:
                        if reg.canonical_group == "EMAIL":
                            reg.status = "ACCEPTED"
                        else:
                            reg.status = "REJECTED"
                    rev1.status = "LOCKED"
                    rev1.locked_at = _utc_now()
                    db.commit()

                # 1. VER-06 FAIL (residual unrejected PII "Secret" detected outside rejected spans)
                fail_ml = _FakeMlClient(
                    patterns=[
                        ("Secret", "PERSON", "PERSON"),
                        ("BETA99", "ID_NUMBER", "ID_NUMBER"),
                    ]
                )
                runner.register_handler(
                    "EXPORT",
                    lambda ctx: handle_export(
                        ctx,
                        ml_client_factory=lambda _c: fail_ml,
                        redaction_cmd_builder=_build_redaction_cmd,
                        qpdf_binary=qpdf_bin,
                    ),
                )
                fail_job_id = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=fail_job_id,
                            document_id=doc_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{doc_id}:r1:failrun",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    fail_job = db.get(JobORM, fail_job_id)
                    assert fail_job is not None
                    self.assertEqual(fail_job.status, "FAILED")
                    self.assertEqual(fail_job.attempt, 1)
                    self.assertEqual(fail_job.error_message, "VERIFICATION_FAILED")

                    # ZERO ExportArtifactORM, revision stays LOCKED, report has export_id=None
                    exports = list(
                        db.execute(
                            select(ExportArtifactORM).where(ExportArtifactORM.document_id == doc_id)
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(len(exports), 0)
                    reports = list(
                        db.execute(
                            select(VerificationReportORM).where(
                                VerificationReportORM.document_id == doc_id
                            )
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(len(reports), 1)
                    self.assertIsNone(reports[0].export_id)
                    self.assertEqual(reports[0].overall_status, "FAIL")
                    self.assertEqual(reports[0].details["checks"]["VER-06"]["status"], "FAIL")
                    self.assertEqual(reports[0].details["checks"]["VER-06"]["leak_count"], 1)
                    self.assertEqual(
                        reports[0].details["checks"]["VER-06"]["metadata"][
                            "suppressed_rejected_count"
                        ],
                        1,
                    )

                    rev1_after = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    self.assertEqual(rev1_after.status, "LOCKED")
                    doc_after = db.get(DocumentORM, doc_id)
                    assert doc_after is not None
                    self.assertEqual(doc_after.status, "ANALYZED")

                # 2. VER-06 INCONCLUSIVE (ML service unavailable during VER-06 -> fail closed)
                inc_ml = _FakeMlClient(
                    patterns=[],
                    raise_exc=MlServiceUnavailableError("ML service down"),
                )
                runner.register_handler(
                    "EXPORT",
                    lambda ctx: handle_export(
                        ctx,
                        ml_client_factory=lambda _c: inc_ml,
                        redaction_cmd_builder=_build_redaction_cmd,
                        qpdf_binary=qpdf_bin,
                    ),
                )
                inc_job_id = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=inc_job_id,
                            document_id=doc_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{doc_id}:r1:incrun",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    inc_job = db.get(JobORM, inc_job_id)
                    assert inc_job is not None
                    self.assertEqual(inc_job.error_message, "VERIFICATION_INCONCLUSIVE")
                    self.assertEqual(
                        len(
                            db.execute(
                                select(ExportArtifactORM).where(
                                    ExportArtifactORM.document_id == doc_id
                                )
                            )
                            .scalars()
                            .all()
                        ),
                        0,
                    )

                # 3. EXPORT PASS (only REJECTED span "BETA99" matches ML -> skipped -> PASS)
                pass_ml = _FakeMlClient(
                    patterns=[
                        ("alice@example.com", "EMAIL", "EMAIL"),
                        ("BETA99", "ID_NUMBER", "ID_NUMBER"),
                    ]
                )
                runner.register_handler(
                    "EXPORT",
                    lambda ctx: handle_export(
                        ctx,
                        ml_client_factory=lambda _c: pass_ml,
                        redaction_cmd_builder=_build_redaction_cmd,
                        qpdf_binary=qpdf_bin,
                    ),
                )
                pass_job_id = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=pass_job_id,
                            document_id=doc_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{doc_id}:r1:passrun",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "SUCCEEDED")
                with sf() as db:
                    pass_job = db.get(JobORM, pass_job_id)
                    assert pass_job is not None
                    self.assertEqual(pass_job.status, "SUCCEEDED")

                    doc_final = db.get(DocumentORM, doc_id)
                    assert doc_final is not None
                    self.assertEqual(doc_final.status, "REDACTED")

                    artifact = db.execute(
                        select(ExportArtifactORM).where(ExportArtifactORM.document_id == doc_id)
                    ).scalar_one()
                    self.assertTrue(Path(artifact.storage_path).is_file())
                    self.assertEqual(stat.S_IMODE(Path(artifact.storage_path).stat().st_mode), 0o640)

                    fh, byte_len = store.open_verified_export_pdf(
                        export_storage_path=artifact.storage_path,
                        expected_sha256=artifact.sha256_checksum,
                    )
                    try:
                        self.assertEqual(byte_len, artifact.file_size_bytes)
                    finally:
                        fh.close()

                    pass_report = db.execute(
                        select(VerificationReportORM).where(
                            VerificationReportORM.export_id == artifact.id
                        )
                    ).scalar_one()
                    self.assertEqual(pass_report.overall_status, "PASS")
                    for req_check in ("VER-01", "VER-02", "VER-03", "VER-04", "VER-06"):
                        self.assertIn(req_check, pass_report.details["checks"])
                        self.assertEqual(
                            pass_report.details["checks"][req_check]["status"],
                            "PASS",
                        )
                    self.assertEqual(
                        pass_report.details["checks"]["VER-06"]["metadata"][
                            "suppressed_rejected_count"
                        ],
                        1,
                    )

                    audit_rows = list(db.execute(select(AuditLogORM)).scalars().all())
                    audit_by_action = {row.action: row for row in audit_rows}
                    self.assertIn("EXPORT_PUBLISHED", audit_by_action)
                    self.assertIn("VERIFICATION_FAILED", audit_by_action)
                    self.assertIn("VERIFICATION_INCONCLUSIVE", audit_by_action)

                    published_audit = audit_by_action["EXPORT_PUBLISHED"]
                    self.assertEqual(published_audit.resource_type, "export_artifact")
                    self.assertEqual(published_audit.resource_id, artifact.id)
                    self.assertEqual(published_audit.metadata_["report_id"], pass_report.id)
                    self.assertEqual(
                        published_audit.metadata_["model_version"],
                        "test-ner-1.0",
                    )
                    self.assertIn("verifier_version", published_audit.metadata_)

                    ver_fail_audit = audit_by_action["VERIFICATION_FAILED"]
                    self.assertEqual(ver_fail_audit.resource_type, "document")
                    self.assertIn("report_id", ver_fail_audit.metadata_)
                    self.assertEqual(ver_fail_audit.metadata_["model_version"], "test-ner-1.0")
                    self.assertIn("VER-06", ver_fail_audit.metadata_["failed_checks"])

                    ver_inc_audit = audit_by_action["VERIFICATION_INCONCLUSIVE"]
                    self.assertEqual(ver_inc_audit.resource_type, "document")
                    self.assertIn("report_id", ver_inc_audit.metadata_)
                    self.assertEqual(ver_inc_audit.metadata_["model_version"], "test-ner-1.0")
                    self.assertIn("VER-06", ver_inc_audit.metadata_["failed_checks"])

                    for row in audit_rows:
                        serialized = str(row.metadata_ or "")
                        self.assertNotIn("alice@example.com", serialized)
                        self.assertNotIn("BETA99", serialized)

                # 4. Negative: tampering original PDF SHA-256 fails closed BEFORE export handler
                handler_called = {"called": False}

                def _never_called(_ctx: StageContext) -> str:
                    handler_called["called"] = True
                    return "SUCCEEDED"

                runner.register_handler("EXPORT", _never_called)
                orig_pdf = cfg.storage_root / "originals" / f"{doc_id}.pdf"
                orig_pdf.write_bytes(orig_pdf.read_bytes() + b"\n%tampered")

                tamper_job_id = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=tamper_job_id,
                            document_id=doc_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{doc_id}:r1:tamper",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "FAILED")
                self.assertFalse(handler_called["called"])
                with sf() as db:
                    tamper_job = db.get(JobORM, tamper_job_id)
                    assert tamper_job is not None
                    self.assertEqual(tamper_job.error_message, "PDF_CORRUPTED")
                # 5. Negative: EXPORT against non-LOCKED (DRAFT) revision fails terminally with EXPORT_SUPERSEDED
                draft_doc_id = str(uuid.uuid4())
                _, draft_doc_id, _ = _seed_user_and_doc(
                    sf,
                    store,
                    doc_id=draft_doc_id,
                    page_lines=[["Draft only document text."]],
                )
                self.assertEqual(runner.run_once(), "SUCCEEDED")
                runner.register_handler(
                    "EXPORT",
                    lambda ctx: handle_export(
                        ctx,
                        ml_client_factory=lambda _c: pass_ml,
                        redaction_cmd_builder=_build_redaction_cmd,
                        qpdf_binary=qpdf_bin,
                    ),
                )
                draft_export_job_id = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=draft_export_job_id,
                            document_id=draft_doc_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{draft_doc_id}:r1",
                        )
                    )
                    db.commit()
                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    draft_job = db.get(JobORM, draft_export_job_id)
                    assert draft_job is not None
                    self.assertEqual(draft_job.error_message, "EXPORT_SUPERSEDED")
            finally:
                engine.dispose()

    def test_mid_job_tombstone_cancels_analyze_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, cfg, store, engine, sf = self._build_env(td)
            qpdf_bin = _ensure_qpdf_binary(root)
            redactor_script = _create_test_redactor_script(root)
            try:
                # 1. Mid-ANALYZE tombstone -> CANCELLED, zero revisions, zero preview PNGs on disk
                _, doc_id, job_id = _seed_user_and_doc(
                    sf,
                    store,
                    page_lines=[["Contact bob@example.com right now."]],
                )

                def _tombstone_during_ml(_blocks: List[Any]) -> None:
                    with sf() as db:
                        doc = db.get(DocumentORM, doc_id)
                        assert doc is not None
                        doc.deleted_at = _utc_now()
                        db.commit()

                ml_client = _FakeMlClient(
                    patterns=[("bob@example.com", "EMAIL", "EMAIL")],
                    on_call=_tombstone_during_ml,
                )
                runner = WorkerRunner(
                    config=cfg,
                    session_factory=sf,
                    store=store,
                    handlers={
                        "ANALYZE": lambda ctx: handle_analyze(
                            ctx, ml_client_factory=lambda _c: ml_client
                        )
                    },
                )
                outcome = runner.run_once()
                self.assertEqual(outcome, "CANCELLED")
                self.assertFalse((cfg.storage_root / "previews" / doc_id).exists())
                with sf() as db:
                    job_row = db.get(JobORM, job_id)
                    assert job_row is not None
                    self.assertEqual(job_row.status, "CANCELLED")
                    self.assertEqual(job_row.error_message, "DOCUMENT_DELETED")
                    self.assertEqual(
                        len(
                            db.execute(
                                select(ReviewRevisionORM).where(
                                    ReviewRevisionORM.document_id == doc_id
                                )
                            )
                            .scalars()
                            .all()
                        ),
                        0,
                    )

                # 2. Mid-EXPORT tombstone during VER-06 -> CANCELLED, zero exports on disk or DB
                _, doc2_id, _ = _seed_user_and_doc(
                    sf,
                    store,
                    page_lines=[["Contact carol@example.com for invoice."]],
                )
                runner.register_handler(
                    "ANALYZE",
                    lambda ctx: handle_analyze(
                        ctx,
                        ml_client_factory=lambda _c: _FakeMlClient(
                            patterns=[("carol@example.com", "EMAIL", "EMAIL")]
                        ),
                    ),
                )
                self.assertEqual(runner.run_once(), "SUCCEEDED")

                export_tomb_job_id = str(uuid.uuid4())
                with sf() as db:
                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc2_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    for reg in db.execute(
                        select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                    ).scalars().all():
                        reg.status = "ACCEPTED"
                    rev1.status = "LOCKED"
                    rev1.locked_at = _utc_now()
                    db.add(
                        JobORM(
                            id=export_tomb_job_id,
                            document_id=doc2_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{doc2_id}:r1",
                        )
                    )
                    db.commit()

                def _tombstone_during_ver06(_blocks: List[Any]) -> None:
                    with sf() as db:
                        doc2 = db.get(DocumentORM, doc2_id)
                        assert doc2 is not None
                        doc2.deleted_at = _utc_now()
                        db.commit()

                runner.register_handler(
                    "EXPORT",
                    lambda ctx: handle_export(
                        ctx,
                        ml_client_factory=lambda _c: _FakeMlClient(
                            patterns=[("carol@example.com", "EMAIL", "EMAIL")],
                            on_call=_tombstone_during_ver06,
                        ),
                        redaction_cmd_builder=lambda inp, out, plan, rep, did: [
                            sys.executable,
                            str(redactor_script),
                            "--input",
                            str(inp),
                            "--output",
                            str(out),
                            "--plan",
                            str(plan),
                            "--report",
                            str(rep),
                            "--expected-document-id",
                            did,
                        ],
                        qpdf_binary=qpdf_bin,
                    ),
                )
                self.assertEqual(runner.run_once(), "CANCELLED")
                self.assertFalse((cfg.storage_root / "exports" / doc2_id).exists())
                with sf() as db:
                    tomb_job = db.get(JobORM, export_tomb_job_id)
                    assert tomb_job is not None
                    self.assertEqual(tomb_job.status, "CANCELLED")
                    self.assertEqual(tomb_job.error_message, "DOCUMENT_DELETED")
                    self.assertEqual(
                        len(
                            db.execute(
                                select(ExportArtifactORM).where(
                                    ExportArtifactORM.document_id == doc2_id
                                )
                            )
                            .scalars()
                            .all()
                        ),
                        0,
                    )
            finally:
                engine.dispose()

    def test_export_ver04_blocks_page_count_dimension_rotation_and_userunit_drift(self) -> None:
        """VER-04 runs during EXPORT and blocks page truncation, dimension drift, /Rotate, and /UserUnit tampering."""
        with tempfile.TemporaryDirectory() as td:
            root, cfg, store, engine, sf = self._build_env(td)
            qpdf_bin = _ensure_qpdf_binary(root)
            clean_redactor = _create_test_redactor_script(root)

            tampering_redactor = root / "tampering_redactor.py"
            tampering_redactor.write_text(
                """import argparse
import json
from pathlib import Path
import pikepdf
import pymupdf
from app.contracts.geometry import visual_to_unrot_rect

parser = argparse.ArgumentParser()
parser.add_argument("--input", required=True)
parser.add_argument("--output", required=True)
parser.add_argument("--plan", required=True)
parser.add_argument("--mode", required=True)
args = parser.parse_args()

plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
doc = pymupdf.open(args.input)
for reg in plan.get("regions", []):
    if reg.get("status") not in ("ACCEPTED", "MANUAL"):
        continue
    pno = int(reg["page_number"])
    page = doc[pno - 1]
    crop = page.cropbox
    rot = int(page.rotation) % 360
    for rect in reg.get("visual_rects", []):
        unrot = visual_to_unrot_rect(
            tuple(rect),
            unrot_width=float(crop.width),
            unrot_height=float(crop.height),
            rotation_deg=rot,
        )
        page.add_redact_annot(pymupdf.Rect(*unrot.as_tuple()), fill=(0, 0, 0))

for page in doc:
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)

if args.mode == "truncate_page":
    doc.delete_page(1)
elif args.mode == "dimension_drift":
    doc[0].set_mediabox(pymupdf.Rect(0, 0, 700, 792))
    doc[0].set_cropbox(pymupdf.Rect(0, 0, 700, 792))
elif args.mode == "rotate_tamper":
    doc[0].set_rotation(90)

doc.set_metadata({})
tmp_out = str(args.output) + ".pre"
doc.save(tmp_out, garbage=4, deflate=True, clean=True)
doc.close()

if args.mode == "userunit_tamper":
    with pikepdf.open(tmp_out) as pdf:
        pdf.pages[0].obj["/UserUnit"] = 2.0
        pdf.save(args.output)
    Path(tmp_out).unlink(missing_ok=True)
else:
    Path(tmp_out).replace(args.output)
""",
                encoding="utf-8",
            )

            try:
                _, doc_id, _ = _seed_user_and_doc(
                    sf,
                    store,
                    page_lines=[
                        ["Page one secret alice@example.com."],
                        ["Page two clean statement."],
                    ],
                )
                ml = _FakeMlClient(patterns=[("alice@example.com", "EMAIL", "EMAIL")])
                runner = WorkerRunner(
                    config=cfg,
                    session_factory=sf,
                    store=store,
                    handlers={
                        "ANALYZE": lambda ctx: handle_analyze(
                            ctx, ml_client_factory=lambda _c: ml
                        ),
                    },
                )
                self.assertEqual(runner.run_once(), "SUCCEEDED")

                with sf() as db:
                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    for reg in (
                        db.execute(
                            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                        )
                        .scalars()
                        .all()
                    ):
                        reg.status = "ACCEPTED"
                    rev1.status = "LOCKED"
                    rev1.locked_at = _utc_now()
                    db.commit()

                expected_ver04_categories = (
                    ("truncate_page", "PAGE_COUNT_MISMATCH"),
                    ("dimension_drift", "PAGE_DIMENSIONS_MISMATCH"),
                    ("rotate_tamper", "PAGE_ROTATION_MISMATCH"),
                    ("userunit_tamper", "PAGE_USER_UNIT_MISMATCH"),
                )

                for mode, expected_cat in expected_ver04_categories:
                    runner.register_handler(
                        "EXPORT",
                        lambda ctx, m=mode: handle_export(
                            ctx,
                            ml_client_factory=lambda _c: ml,
                            redaction_cmd_builder=lambda inp, out, plan, _rep, _did, mm=m: [
                                sys.executable,
                                str(tampering_redactor),
                                "--input",
                                str(inp),
                                "--output",
                                str(out),
                                "--plan",
                                str(plan),
                                "--mode",
                                mm,
                            ],
                            qpdf_binary=qpdf_bin,
                        ),
                    )
                    jid = str(uuid.uuid4())
                    with sf() as db:
                        db.add(
                            JobORM(
                                id=jid,
                                document_id=doc_id,
                                job_type="EXPORT",
                                status="QUEUED",
                                attempt=0,
                                max_attempts=3,
                                available_at=_utc_now(),
                                idempotency_key=f"export:{doc_id}:r1:{mode}",
                            )
                        )
                        db.commit()

                    self.assertEqual(runner.run_once(), "FAILED")
                    with sf() as db:
                        job_row = db.get(JobORM, jid)
                        assert job_row is not None
                        self.assertEqual(job_row.status, "FAILED")
                        self.assertEqual(job_row.error_message, "VERIFICATION_FAILED")
                        self.assertEqual(
                            len(
                                db.execute(
                                    select(ExportArtifactORM).where(
                                        ExportArtifactORM.document_id == doc_id
                                    )
                                )
                                .scalars()
                                .all()
                            ),
                            0,
                        )
                        latest_report = db.execute(
                            select(VerificationReportORM)
                            .where(VerificationReportORM.document_id == doc_id)
                            .order_by(VerificationReportORM.created_at.desc())
                            .limit(1)
                        ).scalar_one()
                        self.assertIsNone(latest_report.export_id)
                        ver04 = latest_report.details["checks"]["VER-04"]
                        self.assertEqual(ver04["status"], "FAIL")
                        cats = {f["category"] for f in ver04["findings"]}
                        self.assertIn(expected_cat, cats)

                # Clean redaction preserving 2 pages & geometry passes all required checks including VER-04.
                runner.register_handler(
                    "EXPORT",
                    lambda ctx: handle_export(
                        ctx,
                        ml_client_factory=lambda _c: ml,
                        redaction_cmd_builder=lambda inp, out, plan, rep, did: [
                            sys.executable,
                            str(clean_redactor),
                            "--input",
                            str(inp),
                            "--output",
                            str(out),
                            "--plan",
                            str(plan),
                            "--report",
                            str(rep),
                            "--expected-document-id",
                            did,
                        ],
                        qpdf_binary=qpdf_bin,
                    ),
                )
                clean_jid = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=clean_jid,
                            document_id=doc_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{doc_id}:r1:cleanver04",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "SUCCEEDED")
                with sf() as db:
                    art = db.execute(
                        select(ExportArtifactORM).where(ExportArtifactORM.document_id == doc_id)
                    ).scalar_one()
                    rep = db.execute(
                        select(VerificationReportORM).where(
                            VerificationReportORM.export_id == art.id
                        )
                    ).scalar_one()
                    for req_code in ("VER-01", "VER-02", "VER-03", "VER-04", "VER-06"):
                        self.assertEqual(rep.details["checks"][req_code]["status"], "PASS")
                    self.assertEqual(
                        rep.details["checks"]["VER-04"]["metadata"]["expected_page_count"],
                        2,
                    )
                    self.assertEqual(
                        rep.details["checks"]["VER-04"]["metadata"]["actual_page_count"],
                        2,
                    )
            finally:
                engine.dispose()

    def test_ver06_1to1_rejected_suppression_and_degraded_fail_closed(self) -> None:
        """VER-06 suppresses strictly 1 occurrence per REJECTED region and fails closed on degraded ML."""
        with tempfile.TemporaryDirectory() as td:
            root, cfg, store, engine, sf = self._build_env(td)
            cfg.allow_rule_only_fallback = True
            qpdf_bin = _ensure_qpdf_binary(root)
            clean_redactor = _create_test_redactor_script(root)

            try:
                # Two occurrences of BETA99 on page 1 + one email.
                # ANALYZE initially sees only the first BETA99 + email (e.g. via one-shot ML stub),
                # while VER-06 scans ALL occurrences of BETA99 on page 1.
                _, doc_id, _ = _seed_user_and_doc(
                    sf,
                    store,
                    page_lines=[
                        ["Primary tag BETA99, email alice@example.com, second tag BETA99."],
                    ],
                )

                class _FirstBetaOnlyAnalyzeMl(_FakeMlClient):
                    def detect_blocks(
                        self,
                        blocks: Sequence[Any],
                        request_id: Optional[str] = None,
                    ) -> DetectResponse:
                        resp = super().detect_blocks(blocks, request_id=request_id)
                        for res in resp.results:
                            seen_beta = False
                            kept: List[DetectedSpanDTO] = []
                            for sp in res.spans:
                                if sp.canonical_group == "ID_NUMBER":
                                    if seen_beta:
                                        continue
                                    seen_beta = True
                                kept.append(sp)
                            res.spans = kept
                        return resp

                analyze_ml = _FirstBetaOnlyAnalyzeMl(
                    patterns=[
                        ("alice@example.com", "EMAIL", "EMAIL"),
                        ("BETA99", "ID_NUMBER", "ID_NUMBER"),
                    ]
                )
                runner = WorkerRunner(
                    config=cfg,
                    session_factory=sf,
                    store=store,
                    handlers={
                        "ANALYZE": lambda ctx: handle_analyze(
                            ctx, ml_client_factory=lambda _c: analyze_ml
                        ),
                    },
                )
                self.assertEqual(runner.run_once(), "SUCCEEDED")

                # Reviewer marks the single auto-detected BETA99 region REJECTED and email ACCEPTED.
                with sf() as db:
                    ent_beta = db.execute(
                        select(DetectedEntityORM).where(
                            DetectedEntityORM.document_id == doc_id,
                            DetectedEntityORM.canonical_group == "ID_NUMBER",
                        )
                    ).scalar_one()
                    self.assertEqual(
                        ent_beta.text_hash,
                        sha256_text(normalize_span_text("BETA99")),
                    )

                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    for reg in (
                        db.execute(
                            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                        )
                        .scalars()
                        .all()
                    ):
                        reg.status = (
                            "ACCEPTED" if reg.canonical_group == "EMAIL" else "REJECTED"
                        )
                    rev1.status = "LOCKED"
                    rev1.locked_at = _utc_now()
                    db.commit()

                def _clean_cmd(
                    inp: Path, out: Path, plan: Path, rep: Path, did: str
                ) -> Sequence[str]:
                    return [
                        sys.executable,
                        str(clean_redactor),
                        "--input",
                        str(inp),
                        "--output",
                        str(out),
                        "--plan",
                        str(plan),
                        "--report",
                        str(rep),
                        "--expected-document-id",
                        did,
                    ]

                # 1. Second unrejected occurrence of BETA99 on the same page MUST trigger FAIL
                # (strict 1-to-1 suppression: 1 suppressed, 1 leak).
                rescan_all_ml = _FakeMlClient(
                    patterns=[
                        ("alice@example.com", "EMAIL", "EMAIL"),
                        ("BETA99", "ID_NUMBER", "ID_NUMBER"),
                    ]
                )
                runner.register_handler(
                    "EXPORT",
                    lambda ctx: handle_export(
                        ctx,
                        ml_client_factory=lambda _c: rescan_all_ml,
                        redaction_cmd_builder=_clean_cmd,
                        qpdf_binary=qpdf_bin,
                    ),
                )
                dup_job_id = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=dup_job_id,
                            document_id=doc_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{doc_id}:r1:dupbeta",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    dup_job = db.get(JobORM, dup_job_id)
                    assert dup_job is not None
                    self.assertEqual(dup_job.error_message, "VERIFICATION_FAILED")
                    rep_dup = db.execute(
                        select(VerificationReportORM)
                        .where(VerificationReportORM.document_id == doc_id)
                        .order_by(VerificationReportORM.created_at.desc())
                        .limit(1)
                    ).scalar_one()
                    ver06_dup = rep_dup.details["checks"]["VER-06"]
                    self.assertEqual(ver06_dup["status"], "FAIL")
                    self.assertEqual(ver06_dup["leak_count"], 1)
                    self.assertEqual(ver06_dup["metadata"]["suppressed_rejected_count"], 1)

                # 2. Degraded ML response (degraded=True) MUST fail closed (INCONCLUSIVE) even when
                # cfg.allow_rule_only_fallback=True and the single rejected BETA99 is suppressed!
                degraded_single_ml = _FirstBetaOnlyAnalyzeMl(
                    patterns=[("BETA99", "ID_NUMBER", "ID_NUMBER")],
                    degraded=True,
                )
                runner.register_handler(
                    "EXPORT",
                    lambda ctx: handle_export(
                        ctx,
                        ml_client_factory=lambda _c: degraded_single_ml,
                        redaction_cmd_builder=_clean_cmd,
                        qpdf_binary=qpdf_bin,
                    ),
                )
                deg_job_id = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=deg_job_id,
                            document_id=doc_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{doc_id}:r1:degraded",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    deg_job = db.get(JobORM, deg_job_id)
                    assert deg_job is not None
                    self.assertEqual(deg_job.error_message, "VERIFICATION_INCONCLUSIVE")
                    rep_deg = db.execute(
                        select(VerificationReportORM)
                        .where(VerificationReportORM.document_id == doc_id)
                        .order_by(VerificationReportORM.created_at.desc())
                        .limit(1)
                    ).scalar_one()
                    ver06_deg = rep_deg.details["checks"]["VER-06"]
                    self.assertEqual(ver06_deg["status"], "INCONCLUSIVE")
                    self.assertTrue(ver06_deg["metadata"]["ml_degraded"])
                    self.assertIn(
                        "ML_SERVICE_DEGRADED",
                        {f["category"] for f in ver06_deg["findings"]},
                    )

                # 3. Single occurrence matching the single REJECTED region with healthy ML -> PASS.
                healthy_single_ml = _FirstBetaOnlyAnalyzeMl(
                    patterns=[("BETA99", "ID_NUMBER", "ID_NUMBER")],
                    degraded=False,
                )
                runner.register_handler(
                    "EXPORT",
                    lambda ctx: handle_export(
                        ctx,
                        ml_client_factory=lambda _c: healthy_single_ml,
                        redaction_cmd_builder=_clean_cmd,
                        qpdf_binary=qpdf_bin,
                    ),
                )
                ok_job_id = str(uuid.uuid4())
                with sf() as db:
                    db.add(
                        JobORM(
                            id=ok_job_id,
                            document_id=doc_id,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{doc_id}:r1:singleok",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "SUCCEEDED")
                with sf() as db:
                    art = db.execute(
                        select(ExportArtifactORM).where(ExportArtifactORM.document_id == doc_id)
                    ).scalar_one()
                    rep_ok = db.execute(
                        select(VerificationReportORM).where(
                            VerificationReportORM.export_id == art.id
                        )
                    ).scalar_one()
                    self.assertEqual(rep_ok.details["checks"]["VER-06"]["status"], "PASS")
                    self.assertEqual(
                        rep_ok.details["checks"]["VER-06"]["metadata"][
                            "suppressed_rejected_count"
                        ],
                        1,
                    )
            finally:
                engine.dispose()

    def test_analyze_chunk_overlap_boundary_straddling_and_deduplication(self) -> None:
        """512-char chunk overlap detects entities straddling MAX_CHARS_PER_BLOCK without duplicates."""
        with tempfile.TemporaryDirectory() as td:
            _, cfg, store, engine, sf = self._build_env(td)
            try:
                overlap_email = "overlap.user@example.com"
                straddle_person = "Nguyen Van Straddle"

                # Build page lines totaling > MAX_CHARS_PER_BLOCK (50,000 chars) so that:
                # - `overlap_email` sits inside [MAX_CHARS_PER_BLOCK - 512, MAX_CHARS_PER_BLOCK]
                #   (present in BOTH chunk 0 and chunk 1), and
                # - `straddle_person` straddles index MAX_CHARS_PER_BLOCK (split by chunk 0's right
                #   boundary, intact inside chunk 1's 512-char overlap window).
                filler = ("fillerword " * 18).strip()  # 197 chars + 1 space = 198 per line
                pre_count = (MAX_CHARS_PER_BLOCK - 310) // (len(filler) + 1)
                lines: List[str] = [filler for _ in range(pre_count)]
                lines.append(f"Contact {overlap_email} here")
                while len(" ".join(lines)) + 1 + len(filler) < MAX_CHARS_PER_BLOCK - 25:
                    lines.append(filler)
                cur_len = len(" ".join(lines))
                pad_len = max(1, (MAX_CHARS_PER_BLOCK - 8) - (cur_len + 2))
                lines.append(f"{'p' * pad_len} {straddle_person} endline")
                for _ in range(15):
                    lines.append(filler)

                # Render all lines well inside CropBox on a single tall page.
                uid = str(uuid.uuid4())
                doc_id = str(uuid.uuid4())
                job_id = str(uuid.uuid4())
                store.ensure_dirs()
                quarantine_path = store.temp_storage_dir / f"quarantine_{doc_id}.pdf"
                pdf_doc = pymupdf.open()
                page = pdf_doc.new_page(width=1000, height=2000)
                y = 16.0
                for ln in lines:
                    page.insert_text((16.0, y), ln, fontsize=5)
                    y += 6.0
                pdf_doc.save(str(quarantine_path), garbage=4, deflate=True)
                pdf_doc.close()
                raw_bytes = quarantine_path.read_bytes()
                sha_hex = hashlib.sha256(raw_bytes).hexdigest()

                with sf() as db:
                    db.add(
                        UserORM(
                            id=uid,
                            username=f"user_{uid[:8]}",
                            password_hash="not-a-real-hash",
                            role="reviewer",
                            is_active=True,
                        )
                    )
                    db.flush()
                    db.add(
                        DocumentORM(
                            id=doc_id,
                            owner_id=uid,
                            original_filename="long_overlap.pdf",
                            file_size_bytes=len(raw_bytes),
                            sha256_checksum=sha_hex,
                            status="PENDING_INTAKE",
                            page_count=0,
                            storage_path=str(quarantine_path),
                        )
                    )
                    db.flush()
                    db.add(
                        JobORM(
                            id=job_id,
                            document_id=doc_id,
                            job_type="ANALYZE",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"analyze:{doc_id}:v1",
                        )
                    )
                    db.commit()

                # Also simulate a boundary-sensitive NER model that emits a partial truncated prefix
                # at chunk 0's artificial right cut AND the full entity in chunk 1.
                class _BoundaryNerMlClient(_FakeMlClient):
                    def detect_blocks(
                        self,
                        blocks: Sequence[Any],
                        request_id: Optional[str] = None,
                    ) -> DetectResponse:
                        resp = super().detect_blocks(blocks, request_id=request_id)
                        for blk, res in zip(blocks, resp.results):
                            txt = blk.text if hasattr(blk, "text") else blk["text"]
                            if len(txt) == MAX_CHARS_PER_BLOCK and "Nguyen" in txt[-32:]:
                                cut_idx = txt.rfind("Nguyen")
                                if cut_idx >= 0 and straddle_person not in txt[cut_idx:]:
                                    res.spans.append(
                                        DetectedSpanDTO(
                                            entity_id=str(uuid.uuid4()),
                                            start=cut_idx,
                                            end=len(txt),
                                            raw_label="PERSON",
                                            canonical_group="PERSON",
                                            score=0.75,
                                            source="model",
                                            model_version=self.model_version,
                                        )
                                    )
                        return resp

                ml_client = _BoundaryNerMlClient(
                    patterns=[
                        (overlap_email, "EMAIL", "EMAIL"),
                        (straddle_person, "PERSON", "PERSON"),
                    ]
                )
                runner = WorkerRunner(
                    config=cfg,
                    session_factory=sf,
                    store=store,
                    handlers={
                        "ANALYZE": lambda ctx: handle_analyze(
                            ctx, ml_client_factory=lambda _c: ml_client
                        )
                    },
                )
                self.assertEqual(runner.run_once(), "SUCCEEDED")
                self.assertGreaterEqual(
                    sum(call["block_count"] for call in ml_client.calls),
                    2,
                )

                with sf() as db:
                    entities = list(
                        db.execute(
                            select(DetectedEntityORM)
                            .where(DetectedEntityORM.document_id == doc_id)
                            .order_by(DetectedEntityORM.char_start.asc())
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(len(entities), 2)
                    self.assertEqual(entities[0].canonical_group, "EMAIL")
                    self.assertEqual(
                        entities[0].text_hash,
                        sha256_text(normalize_span_text(overlap_email)),
                    )
                    self.assertEqual(entities[1].canonical_group, "PERSON")
                    self.assertGreater(entities[1].char_end, MAX_CHARS_PER_BLOCK)
                    self.assertLess(entities[1].char_start, MAX_CHARS_PER_BLOCK)
                    self.assertEqual(
                        entities[1].text_hash,
                        sha256_text(normalize_span_text(straddle_person)),
                    )

                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    regions = list(
                        db.execute(
                            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(len(regions), 2)
                    self.assertEqual(
                        sorted(r.canonical_group for r in regions),
                        ["EMAIL", "PERSON"],
                    )
            finally:
                engine.dispose()

    def test_analyze_revision_protection_and_reviewed_pages_reset(self) -> None:
        """handle_analyze resets reviewed_pages on rev 1 retry and rejects revision_no > 1 / LOCKED."""
        with tempfile.TemporaryDirectory() as td:
            _, cfg, store, engine, sf = self._build_env(td)
            try:
                _, doc_id, job_id = _seed_user_and_doc(
                    sf,
                    store,
                    page_lines=[
                        ["Contact alice@example.com."],
                        ["Phone 0912345678."],
                    ],
                )
                ml = _FakeMlClient(
                    patterns=[
                        ("alice@example.com", "EMAIL", "EMAIL"),
                        ("0912345678", "PHONE", "PHONE"),
                    ]
                )
                runner = WorkerRunner(
                    config=cfg,
                    session_factory=sf,
                    store=store,
                    handlers={
                        "ANALYZE": lambda ctx: handle_analyze(
                            ctx, ml_client_factory=lambda _c: ml
                        )
                    },
                )
                self.assertEqual(runner.run_once(), "SUCCEEDED")

                # 1. Simulate rev 1 DRAFT having reviewed_pages={"1": True, "2": True} + a manual region,
                # then re-run full ANALYZE: reviewed_pages MUST reset to {} while preserving manual region.
                manual_id = str(uuid.uuid4())
                with sf() as db:
                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    rev1.reviewed_pages = {"1": True, "2": True}
                    db.add(
                        ReviewRegionORM(
                            id=manual_id,
                            revision_id=rev1.id,
                            entity_id=None,
                            page_number=1,
                            canonical_group="MANUAL",
                            visual_rects=[[15.0, 15.0, 50.0, 30.0]],
                            status="MANUAL",
                            provenance="manual",
                        )
                    )
                    job_row = db.get(JobORM, job_id)
                    assert job_row is not None
                    job_row.status = "QUEUED"
                    job_row.available_at = _utc_now()
                    db.commit()

                self.assertEqual(runner.run_once(), "SUCCEEDED")
                with sf() as db:
                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    self.assertEqual(rev1.reviewed_pages, {})
                    regs = list(
                        db.execute(
                            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(sum(1 for r in regs if r.id == manual_id), 1)
                    self.assertEqual(
                        sum(1 for r in regs if r.provenance == "auto" and r.status == "PROPOSED"),
                        2,
                    )

                # 2. LOCKED revision 1 -> full ANALYZE MUST fail terminally with ANALYZE_SUPERSEDED.
                locked_job_id = str(uuid.uuid4())
                with sf() as db:
                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    for r in (
                        db.execute(
                            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                        )
                        .scalars()
                        .all()
                    ):
                        if r.status == "PROPOSED":
                            r.status = "ACCEPTED"
                    rev1.status = "LOCKED"
                    rev1.locked_at = _utc_now()
                    db.add(
                        JobORM(
                            id=locked_job_id,
                            document_id=doc_id,
                            job_type="ANALYZE",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"analyze:{doc_id}:locked",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    locked_job = db.get(JobORM, locked_job_id)
                    assert locked_job is not None
                    self.assertEqual(locked_job.status, "FAILED")
                    self.assertEqual(locked_job.attempt, 1)
                    self.assertEqual(locked_job.error_message, "ANALYZE_SUPERSEDED")

                # 3. Post-save / post-unlock DRAFT revision_no == 2 -> full ANALYZE MUST fail terminally
                # with ANALYZE_SUPERSEDED without clobbering reviewer decisions or reviewed_pages.
                rev2_job_id = str(uuid.uuid4())
                rev2_region_id = str(uuid.uuid4())
                with sf() as db:
                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    rev1.status = "SUPERSEDED"
                    db.flush()

                    rev2 = ReviewRevisionORM(
                        id=str(uuid.uuid4()),
                        document_id=doc_id,
                        revision_no=2,
                        status="DRAFT",
                        reviewed_pages={"1": True, "2": True},
                    )
                    db.add(rev2)
                    db.flush()
                    db.add(
                        ReviewRegionORM(
                            id=rev2_region_id,
                            revision_id=rev2.id,
                            entity_id=None,
                            page_number=1,
                            canonical_group="EMAIL",
                            visual_rects=[[72.0, 60.0, 200.0, 76.0]],
                            status="REJECTED",
                            provenance="auto",
                        )
                    )
                    db.add(
                        JobORM(
                            id=rev2_job_id,
                            document_id=doc_id,
                            job_type="ANALYZE",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"analyze:{doc_id}:rev2",
                        )
                    )
                    db.commit()

                self.assertEqual(runner.run_once(), "FAILED")
                with sf() as db:
                    rev2_job = db.get(JobORM, rev2_job_id)
                    assert rev2_job is not None
                    self.assertEqual(rev2_job.status, "FAILED")
                    self.assertEqual(rev2_job.attempt, 1)
                    self.assertEqual(rev2_job.error_message, "ANALYZE_SUPERSEDED")

                    rev2_after = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == doc_id,
                            ReviewRevisionORM.revision_no == 2,
                        )
                    ).scalar_one()
                    self.assertEqual(rev2_after.reviewed_pages, {"1": True, "2": True})
                    rev2_regs = list(
                        db.execute(
                            select(ReviewRegionORM).where(
                                ReviewRegionORM.revision_id == rev2_after.id
                            )
                        )
                        .scalars()
                        .all()
                    )
                    self.assertEqual(len(rev2_regs), 1)
                    self.assertEqual(rev2_regs[0].id, rev2_region_id)
                    self.assertEqual(rev2_regs[0].status, "REJECTED")
            finally:
                engine.dispose()

    def test_analyze_subprocess_native_fallback_filters_3tr_and_restores_glyph_heights(
        self,
    ) -> None:
        """Live MIXED extraction deduplicates native+OCR and _extract_native_fallback filters 3 Tr / opacity<=0."""
        from unittest import mock

        from app.worker.stages.analyze_subprocess import run_analyze_extraction

        adv06_pdf = (
            _REPO_ROOT
            / "evaluation"
            / "adversarial_suite"
            / "pdfs"
            / "ADV-06-invisible-3tr-ocr-layer.pdf"
        )
        self.assertTrue(adv06_pdf.is_file())

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Live SE3 extraction on ADV-06 MIXED page: visible header once + raster scan tokens, zero 3 Tr poison.
            for initial_flag in (False, True):
                pymupdf.TOOLS.set_small_glyph_heights(initial_flag)
                payload = run_analyze_extraction(
                    input_pdf=adv06_pdf,
                    output_json=root / f"adv06_live_{initial_flag}.json",
                    previews_dir=root / f"prev_live_{initial_flag}",
                )
                self.assertEqual(bool(pymupdf.TOOLS.set_small_glyph_heights()), initial_flag)
                page_info = payload["pages"][0]
                self.assertEqual(page_info["classification"], "MIXED")
                self.assertTrue(page_info["has_untrusted_ocr_layer"])
                self.assertEqual(page_info["full_text"].count("SYNTHETIC-ADV06-VISIBLE-HEADER"), 1)
                self.assertNotIn("3TR", page_info["full_text"])
                self.assertIn("SCAN-BOX-1", page_info["full_text"])

            # 2. Explicit _extract_native_fallback verification (when optional OCR modules are patched out).
            with mock.patch(
                "app.worker.stages.analyze_subprocess._try_import_attr",
                return_value=None,
            ):
                for initial_flag in (False, True):
                    pymupdf.TOOLS.set_small_glyph_heights(initial_flag)
                    fb_payload = run_analyze_extraction(
                        input_pdf=adv06_pdf,
                        output_json=root / f"adv06_fb_{initial_flag}.json",
                        previews_dir=root / f"prev_fb_{initial_flag}",
                    )
                    self.assertEqual(bool(pymupdf.TOOLS.set_small_glyph_heights()), initial_flag)
                    fb_page = fb_payload["pages"][0]
                    self.assertEqual(fb_page["full_text"], "SYNTHETIC-ADV06-VISIBLE-HEADER")
                    self.assertEqual(
                        [tok["text"] for tok in fb_page["tokens"]],
                        ["SYNTHETIC-ADV06-VISIBLE-HEADER"],
                    )

            # 3. Also verify zero-opacity text on a MIXED page is excluded while visible text is kept.
            opacity_pdf = root / "zero_opacity_mixed.pdf"
            doc = pymupdf.open()
            page = doc.new_page(width=612, height=792)
            png_path = root / "bg.png"
            _make_valid_png(png_path)
            page.insert_image(pymupdf.Rect(50, 200, 350, 500), filename=str(png_path))
            page.insert_text((72, 72), "VISIBLE-HEADER", fontsize=12)
            page.insert_text(
                (72, 260),
                "HIDDEN-ZERO-OPACITY-TOKEN",
                fontsize=12,
                fill_opacity=0.0,
                stroke_opacity=0.0,
            )
            doc.save(str(opacity_pdf), garbage=4, deflate=True)
            doc.close()

            pymupdf.TOOLS.set_small_glyph_heights(False)
            op_payload = run_analyze_extraction(
                input_pdf=opacity_pdf,
                output_json=root / "opacity.json",
                previews_dir=root / "prev_opacity",
            )
            self.assertFalse(bool(pymupdf.TOOLS.set_small_glyph_heights()))
            self.assertEqual(op_payload["pages"][0]["full_text"], "VISIBLE-HEADER")
            self.assertNotIn("HIDDEN-ZERO-OPACITY-TOKEN", op_payload["pages"][0]["full_text"])

    def test_parent_worker_sys_modules_has_zero_fitz_or_pymupdf_after_analyze_and_export(
        self,
    ) -> None:
        """Execute ANALYZE + EXPORT in a clean parent worker process and verify zero fitz/pymupdf in sys.modules."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample_pdf = root / "seed_input.pdf"
            size_bytes, sha_hex = _make_sample_pdf(
                sample_pdf,
                [["Parent isolation check alice@example.com."]],
            )
            qpdf_bin = _ensure_qpdf_binary(root)
            redactor_script = _create_test_redactor_script(root)

            parent_worker_script = root / "run_clean_parent_worker.py"
            parent_worker_script.write_text(
                """import datetime
import shutil
import sys
import uuid
from pathlib import Path
from sqlalchemy import select

assert "fitz" not in sys.modules and "pymupdf" not in sys.modules

from app.contracts.ml_service import DetectBlockResult, DetectedSpanDTO, DetectResponse
from app.db.models import Base, DocumentORM, JobORM, ReviewRegionORM, ReviewRevisionORM, UserORM
from app.db.session import create_db_engine, create_session_factory
from app.storage.local_store import LocalDocumentStore
from app.worker.runner import WorkerRunner
from app.worker.stages import handle_analyze, handle_export
from config.system_config import SystemConfig

root = Path(sys.argv[1])
seed_pdf = Path(sys.argv[2])
size_bytes = int(sys.argv[3])
sha_hex = sys.argv[4]
qpdf_bin = sys.argv[5]
redactor_script = Path(sys.argv[6])


def _assert_no_pymupdf(stage_label: str) -> None:
    leaked = [
        name
        for name in sys.modules
        if name in ("fitz", "pymupdf")
        or name.startswith("fitz.")
        or name.startswith("pymupdf.")
    ]
    assert not leaked, f"Forbidden PyMuPDF modules loaded in parent worker after {stage_label}: {leaked}"


_assert_no_pymupdf("imports")

db_url = f"sqlite:///{root / 'clean_parent.db'}"
cfg = SystemConfig(
    app_env="test",
    database_url=db_url,
    storage_root=root / "private",
    temp_storage_dir=root / "temp",
    ml_service_url="http://ml-service.test:8001",
    ml_service_token="test-ml-token-secret-value-0002",
    job_timeout_seconds=60,
)
store = LocalDocumentStore(storage_root=cfg.storage_root, temp_storage_dir=cfg.temp_storage_dir)
store.ensure_dirs()
engine = create_db_engine(db_url)
Base.metadata.create_all(engine)
sf = create_session_factory(engine)


class _StubMl:
    def detect_blocks(self, blocks, request_id=None):
        results = []
        for blk in blocks:
            idx = blk.text.find("alice@example.com")
            spans = []
            if idx >= 0:
                spans.append(
                    DetectedSpanDTO(
                        entity_id=str(uuid.uuid4()),
                        start=idx,
                        end=idx + len("alice@example.com"),
                        raw_label="EMAIL",
                        canonical_group="EMAIL",
                        score=0.99,
                        source="model",
                        model_version="test-ner-1.0",
                    )
                )
            results.append(DetectBlockResult(block_id=blk.block_id, detected_lang="en", spans=spans))
        return DetectResponse(
            request_id=request_id or "req-1",
            model_version="test-ner-1.0",
            degraded=False,
            results=results,
        )

    def close(self):
        return None


try:
    uid = str(uuid.uuid4())
    did = str(uuid.uuid4())
    quarantine_pdf = store.temp_storage_dir / f"quarantine_{did}.pdf"
    shutil.copyfile(seed_pdf, quarantine_pdf)
    now = datetime.datetime.now(datetime.timezone.utc)

    with sf() as db:
        db.add(UserORM(id=uid, username="clean_worker_u", password_hash="x", role="reviewer", is_active=True))
        db.flush()
        db.add(
            DocumentORM(
                id=did,
                owner_id=uid,
                original_filename="clean.pdf",
                file_size_bytes=size_bytes,
                sha256_checksum=sha_hex,
                status="PENDING_INTAKE",
                page_count=0,
                storage_path=str(quarantine_pdf),
            )
        )
        db.flush()
        db.add(
            JobORM(
                id=str(uuid.uuid4()),
                document_id=did,
                job_type="ANALYZE",
                status="QUEUED",
                attempt=0,
                max_attempts=3,
                available_at=now,
                idempotency_key=f"analyze:{did}:v1",
            )
        )
        db.commit()

    runner = WorkerRunner(
        config=cfg,
        session_factory=sf,
        store=store,
        handlers={
            "ANALYZE": lambda ctx: handle_analyze(ctx, ml_client_factory=lambda _c: _StubMl()),
            "EXPORT": lambda ctx: handle_export(
                ctx,
                ml_client_factory=lambda _c: _StubMl(),
                qpdf_binary=qpdf_bin,
            ),
        },
    )

    assert runner.run_once() == "SUCCEEDED"
    _assert_no_pymupdf("ANALYZE")

    with sf() as db:
        rev1 = db.execute(
            select(ReviewRevisionORM).where(ReviewRevisionORM.document_id == did)
        ).scalar_one()
        for reg in db.execute(
            select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
        ).scalars().all():
            reg.status = "ACCEPTED"
        rev1.status = "LOCKED"
        rev1.locked_at = datetime.datetime.now(datetime.timezone.utc)
        db.add(
            JobORM(
                id=str(uuid.uuid4()),
                document_id=did,
                job_type="EXPORT",
                status="QUEUED",
                attempt=0,
                max_attempts=3,
                available_at=datetime.datetime.now(datetime.timezone.utc),
                idempotency_key=f"export:{did}:r1",
            )
        )
        db.commit()

    assert runner.run_once() == "SUCCEEDED"
    _assert_no_pymupdf("EXPORT")
finally:
    engine.dispose()
""",
                encoding="utf-8",
            )

            env = dict(os.environ)
            env["PYTHONPATH"] = str(_REPO_ROOT)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(parent_worker_script),
                    str(root),
                    str(sample_pdf),
                    str(size_bytes),
                    sha_hex,
                    qpdf_bin,
                    str(redactor_script),
                ],
                cwd=str(_REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=90,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Clean parent worker failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )


class TestBe06LivePostgreSQL16(unittest.TestCase):
    """Live PostgreSQL 16 concurrency (FOR UPDATE SKIP LOCKED) and E2E pipeline tests."""

    def setUp(self) -> None:
        if not _TEST_DATABASE_URL:
            if _REQUIRE_PG16:
                self.fail("REQUIRE_PG16_TESTS=1 is set but TEST_DATABASE_URL is empty.")
            self.skipTest("TEST_DATABASE_URL is not set; skipping live PostgreSQL 16 BE-06 tests.")

    def test_pg16_concurrent_workers_skip_locked_and_export_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = SystemConfig(
                app_env="test",
                database_url=_TEST_DATABASE_URL,
                storage_root=root / "private",
                temp_storage_dir=root / "temp",
                ml_service_url="http://ml-service.test:8001",
                ml_service_token="pg16-test-ml-token-0001",
                job_timeout_seconds=60,
            )
            store = LocalDocumentStore(
                storage_root=cfg.storage_root,
                temp_storage_dir=cfg.temp_storage_dir,
            )
            store.ensure_dirs()
            qpdf_bin = _ensure_qpdf_binary(root)
            redactor_script = _create_test_redactor_script(root)

            engine = create_db_engine(_TEST_DATABASE_URL)
            Base.metadata.create_all(engine)
            sf = create_session_factory(engine)

            doc_ids: List[str] = []
            uid = str(uuid.uuid4())
            try:
                for i in range(4):
                    _, did, _ = _seed_user_and_doc(
                        sf,
                        store,
                        user_id=uid,
                        page_lines=[[f"Client {i} email user{i}@example.com"]],
                    )
                    doc_ids.append(did)

                processed_docs: List[str] = []
                lock = threading.Lock()

                def _analyze_handler(ctx: StageContext) -> str:
                    with lock:
                        processed_docs.append(ctx.document_id)
                    ml = _FakeMlClient(
                        patterns=[
                            (f"user{i}@example.com", "EMAIL", "EMAIL") for i in range(4)
                        ]
                    )
                    return handle_analyze(ctx, ml_client_factory=lambda _c: ml)

                def _worker_loop() -> List[str]:
                    runner = WorkerRunner(
                        config=cfg,
                        session_factory=sf,
                        store=store,
                        handlers={"ANALYZE": _analyze_handler},
                    )
                    outcomes: List[str] = []
                    while True:
                        res = runner.run_once()
                        if res is None:
                            break
                        outcomes.append(res)
                    return outcomes

                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut1 = pool.submit(_worker_loop)
                    fut2 = pool.submit(_worker_loop)
                    all_outcomes = fut1.result() + fut2.result()

                self.assertEqual(all_outcomes.count("SUCCEEDED"), 4)
                self.assertEqual(sorted(processed_docs), sorted(doc_ids))

                # Lock doc 0 and run EXPORT PASS on live PostgreSQL 16
                target_doc = doc_ids[0]
                with sf() as db:
                    rev1 = db.execute(
                        select(ReviewRevisionORM).where(
                            ReviewRevisionORM.document_id == target_doc,
                            ReviewRevisionORM.revision_no == 1,
                        )
                    ).scalar_one()
                    for reg in db.execute(
                        select(ReviewRegionORM).where(ReviewRegionORM.revision_id == rev1.id)
                    ).scalars().all():
                        reg.status = "ACCEPTED"
                    rev1.status = "LOCKED"
                    rev1.locked_at = _utc_now()
                    db.add(
                        JobORM(
                            id=str(uuid.uuid4()),
                            document_id=target_doc,
                            job_type="EXPORT",
                            status="QUEUED",
                            attempt=0,
                            max_attempts=3,
                            available_at=_utc_now(),
                            idempotency_key=f"export:{target_doc}:r1",
                        )
                    )
                    db.commit()

                export_runner = WorkerRunner(
                    config=cfg,
                    session_factory=sf,
                    store=store,
                    handlers={
                        "EXPORT": lambda ctx: handle_export(
                            ctx,
                            ml_client_factory=lambda _c: _FakeMlClient(
                                patterns=[("user0@example.com", "EMAIL", "EMAIL")]
                            ),
                            redaction_cmd_builder=lambda inp, out, plan, rep, did: [
                                sys.executable,
                                str(redactor_script),
                                "--input",
                                str(inp),
                                "--output",
                                str(out),
                                "--plan",
                                str(plan),
                                "--report",
                                str(rep),
                                "--expected-document-id",
                                did,
                            ],
                            qpdf_binary=qpdf_bin,
                        )
                    },
                )
                self.assertEqual(export_runner.run_once(), "SUCCEEDED")
                with sf() as db:
                    doc0 = db.get(DocumentORM, target_doc)
                    assert doc0 is not None
                    self.assertEqual(doc0.status, "REDACTED")
            finally:
                with sf() as db:
                    for did in doc_ids:
                        for exp in db.execute(
                            select(ExportArtifactORM).where(ExportArtifactORM.document_id == did)
                        ).scalars().all():
                            db.delete(exp)
                    db.flush()
                    for did in doc_ids:
                        doc = db.get(DocumentORM, did)
                        if doc is not None:
                            db.delete(doc)
                    db.flush()
                    user = db.get(UserORM, uid)
                    if user is not None:
                        db.delete(user)
                    db.commit()
                engine.dispose()


if __name__ == "__main__":
    unittest.main()
