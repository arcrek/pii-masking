"""End-to-end, security, crash-recovery, and PostgreSQL 16 tests for BE-06 Worker Pipeline Orchestrator."""

from __future__ import annotations

import ast
import datetime
import hashlib
import os
import shutil
import stat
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
                        reports[0].details["checks"]["VER-06"]["metadata"]["skipped_rejected_spans"],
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
                    self.assertEqual(pass_report.details["checks"]["VER-01"]["status"], "PASS")
                    self.assertEqual(pass_report.details["checks"]["VER-03"]["status"], "PASS")
                    self.assertEqual(pass_report.details["checks"]["VER-06"]["status"], "PASS")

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
