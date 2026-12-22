"""EXPORT pipeline orchestrator stage: isolated RED + VER-01..06 fail-closed gate (BE-06, BE-10).

Architecture invariants:
- Strictly zero `fitz` / `pymupdf` imports in the parent worker process.
- Executes destructive redaction (`app.redaction.engine`) and independent PDF verification
  (`app.worker.stages.verify_subprocess`) in separate short-lived isolated subprocesses
  via `run_isolated_subprocess` with zero secrets.
- Parent worker runs `VER-06` residual PII scanning against `ml-service` using its
  `ML_SERVICE_TOKEN`, filters out spans explicitly `REJECTED` by the reviewer, deletes
  the temporary extracted text JSON immediately in `finally`, and aggregates fail-closed.
- On `PASS`: atomically promotes PDF (`0640`, `O_NOFOLLOW`, `fsync`, per-doc flock),
  inserts `ExportArtifactORM` + `VerificationReportORM(export_id=artifact.id)`, updates
  `DocumentORM.status = 'REDACTED'`, and CAS-commits `JobORM.status = 'SUCCEEDED'`.
- On `FAIL` or `INCONCLUSIVE`: deletes staged PDF, writes ZERO `ExportArtifactORM`,
  persists `VerificationReportORM(export_id=None, document_id=..., revision_id=...)`,
  keeps revision `LOCKED`, and CAS-commits terminal `JobORM.status = 'FAILED'`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.api import VerificationStatus
from app.contracts.geometry import VisualRect
from app.contracts.ml_service import DetectResponse
from app.db.models import (
    DetectedEntityORM,
    DocumentPageORM,
    ExportArtifactORM,
    ReviewRegionORM,
    ReviewRevisionORM,
    VerificationReportORM,
)
from app.ml_service.client import MlServiceError
from app.security.audit import record_audit_event
from app.verification.models import (
    VERIFIER_VERSION,
    CheckResult,
    RedactionTarget,
    VerificationFinding,
    combine_statuses,
    sha256_text,
)
from app.worker.runner import (
    DocumentTombstonedError,
    LeaseLostError,
    StageContext,
    TerminalJobError,
    _cas_update_owned_job,
    check_attempt_state,
)
from app.worker.sandbox import SandboxExecutionError, run_isolated_subprocess
from app.worker.stages.analyze_stage import (
    MlClientFactory,
    _default_ml_client_factory,
    _pack_ml_batches,
    _split_page_text_chunks,
)

_EXPORT_KEY_RE = re.compile(
    r"^export:([A-Za-z0-9][A-Za-z0-9_-]{0,63}):r([1-9][0-9]*)(?::[A-Za-z0-9_-]{1,64})?$"
)
_PDF_MAGIC = b"%PDF-"
_DEFAULT_EXPORT_MAX_RSS_MB = 1024.0
_ACTIVE_REDACT_STATUSES = frozenset({"ACCEPTED", "MANUAL"})
_VALID_VERIF_STATUSES = frozenset({"PASS", "FAIL", "INCONCLUSIVE"})
CHECK_CODE_VER06 = "VER-06"

RedactionCmdBuilder = Callable[
    [Path, Path, Path, Path, str],
    Sequence[str],
]


@dataclass(frozen=True)
class _ExportSnapshot:
    revision_id: str
    revision_no: int
    model_version: str
    redaction_plan: Dict[str, Any]
    verif_targets: List[Dict[str, Any]]
    rejected_hashes_by_page: Dict[int, Set[str]]


def parse_export_revision_no(
    idempotency_key: Optional[str],
    document_id: str,
) -> int:
    """Deterministically parse revision_no from `export:<doc_id>:r<rev>[:<hash>]`."""
    if not idempotency_key or not idempotency_key.strip():
        raise TerminalJobError(
            "INVALID_EXPORT_KEY",
            "EXPORT job is missing a scoped idempotency_key.",
        )
    match = _EXPORT_KEY_RE.fullmatch(idempotency_key.strip())
    if not match:
        raise TerminalJobError(
            "INVALID_EXPORT_KEY",
            "EXPORT job idempotency_key does not match expected format.",
        )
    key_doc_id, raw_rev = match.groups()
    if key_doc_id != document_id:
        raise TerminalJobError(
            "INVALID_EXPORT_KEY",
            "EXPORT job idempotency_key document_id mismatch.",
        )
    return int(raw_rev)


def _ensure_attempt_active(ctx: StageContext) -> None:
    state = check_attempt_state(
        ctx.session_factory,
        ctx.job.id,
        ctx.document_id,
        ctx.job.attempt,
    )
    if state == "TOMBSTONED":
        raise DocumentTombstonedError("Document tombstoned during EXPORT stage.")
    if state == "LEASE_LOST":
        raise LeaseLostError("Lease lost during EXPORT stage.")


def _load_latest_revision(db: Session, document_id: str) -> Optional[ReviewRevisionORM]:
    return db.execute(
        select(ReviewRevisionORM)
        .where(ReviewRevisionORM.document_id == document_id)
        .order_by(ReviewRevisionORM.revision_no.desc())
        .limit(1)
    ).scalar_one_or_none()


def _load_export_snapshot(
    db: Session,
    *,
    document_id: str,
    target_rev_no: int,
    default_model_version: str,
) -> _ExportSnapshot:
    """Load and validate the target LOCKED revision, regions, and page geometry contracts."""
    latest_rev = _load_latest_revision(db, document_id)
    if (
        latest_rev is None
        or int(latest_rev.revision_no) != target_rev_no
        or str(latest_rev.status).upper() != "LOCKED"
    ):
        raise TerminalJobError(
            "EXPORT_SUPERSEDED",
            "Target revision is no longer the latest LOCKED revision.",
        )

    pages = list(
        db.execute(
            select(DocumentPageORM)
            .where(DocumentPageORM.document_id == document_id)
            .order_by(DocumentPageORM.page_number.asc())
        )
        .scalars()
        .all()
    )
    for page in pages:
        if str(page.quality).upper() == "FAILED":
            raise TerminalJobError(
                "EXPORT_PRECONDITION_FAILED",
                f"Page {page.page_number} has FAILED analysis quality.",
            )

    regions = list(
        db.execute(
            select(ReviewRegionORM)
            .where(ReviewRegionORM.revision_id == latest_rev.id)
            .order_by(ReviewRegionORM.page_number.asc(), ReviewRegionORM.id.asc())
        )
        .scalars()
        .all()
    )

    entity_ids = [r.entity_id for r in regions if r.entity_id]
    entity_hash_by_id: Dict[str, str] = {}
    for idx in range(0, len(entity_ids), 500):
        chunk = entity_ids[idx : idx + 500]
        rows = db.execute(
            select(DetectedEntityORM.id, DetectedEntityORM.text_hash).where(
                DetectedEntityORM.id.in_(chunk)
            )
        ).all()
        for ent_id, ent_hash in rows:
            if ent_hash:
                entity_hash_by_id[str(ent_id)] = str(ent_hash)

    plan_regions: List[Dict[str, Any]] = []
    verif_targets: List[Dict[str, Any]] = []
    rejected_hashes_by_page: Dict[int, Set[str]] = {}

    for reg in regions:
        reg_status = str(reg.status).upper()
        if reg_status == "PROPOSED":
            raise TerminalJobError(
                "EXPORT_UNRESOLVED_REGIONS",
                "LOCKED revision still contains unresolved PROPOSED regions.",
            )
        raw_rects = reg.visual_rects if isinstance(reg.visual_rects, list) else []
        cleaned_rects: List[List[float]] = []
        for raw_rect in raw_rects:
            if isinstance(raw_rect, (list, tuple)) and len(raw_rect) == 4:
                cleaned_rects.append([float(v) for v in raw_rect])

        if not cleaned_rects:
            continue

        reg_prov = str(reg.provenance or "auto").strip().lower()
        if reg_prov not in ("auto", "manual"):
            reg_prov = "manual" if reg_status == "MANUAL" else "auto"

        plan_regions.append(
            {
                "region_id": str(reg.id),
                "page_number": int(reg.page_number),
                "visual_rects": cleaned_rects,
                "status": reg_status,
                "provenance": reg_prov,
                "canonical_group": str(reg.canonical_group or "MANUAL"),
            }
        )

        ent_hash = entity_hash_by_id.get(str(reg.entity_id)) if reg.entity_id else None
        if reg_status == "REJECTED":
            if ent_hash:
                rejected_hashes_by_page.setdefault(int(reg.page_number), set()).add(ent_hash)
        elif reg_status in _ACTIVE_REDACT_STATUSES:
            expected_hashes = [ent_hash] if ent_hash else []
            for rect_vals in cleaned_rects:
                x0, y0, x1, y1 = rect_vals
                if x1 <= x0 or y1 <= y0:
                    continue
                target = RedactionTarget(
                    region_id=str(reg.id),
                    page_number=int(reg.page_number),
                    rect=VisualRect(x0=x0, y0=y0, x1=x1, y1=y1),
                    expected_removed_hashes=expected_hashes,
                )
                verif_targets.append(target.model_dump(mode="json"))

    page_contracts: Dict[str, Dict[str, Any]] = {}
    for page in pages:
        if float(page.visual_width) > 0.0 and float(page.visual_height) > 0.0:
            page_contracts[str(int(page.page_number))] = {
                "page_number": int(page.page_number),
                "visual_width": float(page.visual_width),
                "visual_height": float(page.visual_height),
                "rotation_deg": int(page.rotation_deg) % 360,
            }

    redaction_plan: Dict[str, Any] = {
        "document_id": document_id,
        "revision_id": str(latest_rev.id),
        "revision_no": int(latest_rev.revision_no),
        "revision_status": "LOCKED",
        "regions": plan_regions,
        "page_contracts": page_contracts,
    }

    rev_model_version = (
        str(latest_rev.model_version or "").strip() or str(default_model_version)
    )[:32]

    return _ExportSnapshot(
        revision_id=str(latest_rev.id),
        revision_no=int(latest_rev.revision_no),
        model_version=rev_model_version,
        redaction_plan=redaction_plan,
        verif_targets=verif_targets,
        rejected_hashes_by_page=rejected_hashes_by_page,
    )


def _default_redaction_cmd(
    input_pdf: Path,
    output_pdf: Path,
    plan_json: Path,
    report_json: Path,
    document_id: str,
) -> Sequence[str]:
    if importlib.util.find_spec("app.redaction.engine") is None:
        raise TerminalJobError(
            "REDACTION_ENGINE_UNAVAILABLE",
            "Destructive redaction engine module (app.redaction.engine) is not installed.",
        )
    return [
        sys.executable,
        "-m",
        "app.redaction.engine",
        "--input",
        str(input_pdf),
        "--output",
        str(output_pdf),
        "--plan",
        str(plan_json),
        "--report",
        str(report_json),
        "--expected-document-id",
        document_id,
    ]


def _validate_staged_pdf_file(path: Path) -> None:
    """Confirm staged redacted PDF is a regular non-symlink file starting with %PDF-."""
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_binary = getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, os.O_RDONLY | o_nofollow | o_binary)
    except OSError as exc:
        raise TerminalJobError(
            "REDACTION_OUTPUT_MISSING",
            "Redaction subprocess did not produce a readable regular PDF file.",
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size < len(_PDF_MAGIC):
            raise TerminalJobError(
                "REDACTION_OUTPUT_INVALID",
                "Redaction output is not a valid regular PDF file.",
            )
        header = os.read(fd, len(_PDF_MAGIC))
        if header != _PDF_MAGIC:
            raise TerminalJobError(
                "REDACTION_OUTPUT_INVALID",
                "Redaction output does not start with %PDF- header.",
            )
    finally:
        os.close(fd)


def _normalize_status(raw: Any) -> VerificationStatus:
    upper = str(raw or "").strip().upper()
    if upper == "PASS":
        return "PASS"
    if upper == "FAIL":
        return "FAIL"
    return "INCONCLUSIVE"


def _run_ver06_parent_scan(
    ctx: StageContext,
    *,
    extract_text_json: Path,
    rejected_hashes_by_page: Mapping[int, Set[str]],
    ml_client_factory: Optional[MlClientFactory] = None,
) -> CheckResult:
    """Run parent-side VER-06 residual PII check via MlServiceClient (fail-closed)."""
    if not extract_text_json.is_file():
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[],
            metadata={"reason": "EXTRACTED_TEXT_MISSING"},
        )

    try:
        extracted = json.loads(extract_text_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[],
            metadata={"reason": "EXTRACTED_TEXT_INVALID", "error_type": type(exc).__name__},
        )

    if extracted.get("text_extraction_error"):
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[],
            metadata={
                "reason": "PDF_TEXT_EXTRACTION_FAILED",
                "error_type": str(extracted["text_extraction_error"])[:64],
            },
        )

    pages = extracted.get("pages")
    if not isinstance(pages, list):
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[],
            metadata={"reason": "EXTRACTED_PAGES_INVALID"},
        )

    page_text_by_no: Dict[int, str] = {}
    all_chunks = []
    for item in pages:
        pno = int(item.get("page_number", 0))
        text = str(item.get("text") or "")
        if pno < 1:
            continue
        page_text_by_no[pno] = text
        all_chunks.extend(_split_page_text_chunks(pno, text))

    batches = _pack_ml_batches(all_chunks)
    if not batches:
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="PASS",
            leak_count=0,
            findings=[],
            metadata={"scanned_pages": len(page_text_by_no), "skipped_rejected_spans": 0},
        )

    findings: List[VerificationFinding] = []
    skipped_rejected = 0
    model_version = ctx.config.default_ner_version
    degraded_seen = False

    client_factory = ml_client_factory or _default_ml_client_factory
    ml_client = client_factory(ctx.config)
    try:
        for batch_idx, batch in enumerate(batches):
            ctx.on_heartbeat()
            _ensure_attempt_active(ctx)
            req_id = f"ver06-{ctx.job.id[:16]}-a{ctx.job.attempt}-b{batch_idx}"
            chunk_lookup = {item.block.block_id: item for item in batch}
            try:
                resp: DetectResponse = ml_client.detect_blocks(
                    [item.block for item in batch],
                    request_id=req_id,
                )
            except (MlServiceError, OSError, RuntimeError) as exc:
                return CheckResult(
                    check_code=CHECK_CODE_VER06,
                    status="INCONCLUSIVE",
                    leak_count=0,
                    findings=[],
                    metadata={
                        "reason": "ML_SERVICE_VERIFICATION_UNAVAILABLE",
                        "error_type": type(exc).__name__,
                    },
                )

            if resp.model_version:
                model_version = str(resp.model_version)[:32]
            if resp.degraded:
                degraded_seen = True
                if not ctx.config.allow_rule_only_fallback:
                    return CheckResult(
                        check_code=CHECK_CODE_VER06,
                        status="INCONCLUSIVE",
                        leak_count=0,
                        findings=[],
                        metadata={
                            "reason": "ML_SERVICE_DEGRADED",
                            "model_version": model_version,
                        },
                    )

            for block_result in resp.results:
                chunk = chunk_lookup.get(block_result.block_id)
                if chunk is None:
                    continue
                page_text = page_text_by_no.get(chunk.page_number, "")
                page_len = len(page_text)
                allowed_rejected = rejected_hashes_by_page.get(chunk.page_number, set())
                for span in block_result.spans:
                    abs_start = chunk.char_offset + int(span.start)
                    abs_end = chunk.char_offset + int(span.end)
                    if abs_start < 0 or abs_end <= abs_start or abs_end > page_len:
                        continue
                    span_text = page_text[abs_start:abs_end]
                    span_hash = sha256_text(span_text)
                    if span_hash in allowed_rejected:
                        skipped_rejected += 1
                        continue
                    findings.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER06,
                            category="RESIDUAL_PII_DETECTED",
                            page_number=chunk.page_number,
                            region_id=None,
                            object_path=None,
                            char_count=abs_end - abs_start,
                            text_sha256=span_hash,
                            detail=(
                                f"Residual {str(span.canonical_group)[:32]} span detected "
                                "outside explicitly rejected regions."
                            ),
                        )
                    )
    finally:
        close_fn = getattr(ml_client, "close", None)
        if callable(close_fn):
            close_fn()

    status: VerificationStatus = "FAIL" if findings else "PASS"
    return CheckResult(
        check_code=CHECK_CODE_VER06,
        status=status,
        leak_count=len(findings),
        findings=findings,
        metadata={
            "scanned_pages": len(page_text_by_no),
            "skipped_rejected_spans": skipped_rejected,
            "model_version": model_version,
            "degraded": degraded_seen,
        },
    )


def handle_export(
    ctx: StageContext,
    *,
    ml_client_factory: Optional[MlClientFactory] = None,
    redaction_cmd_builder: Optional[RedactionCmdBuilder] = None,
    qpdf_binary: str = "qpdf",
    subprocess_max_rss_mb: float = _DEFAULT_EXPORT_MAX_RSS_MB,
) -> str:
    """Execute EXPORT redaction + VER-01..06 fail-closed gate and CAS-commit outcome atomically."""
    _ensure_attempt_active(ctx)
    target_rev_no = parse_export_revision_no(ctx.job.idempotency_key, ctx.document_id)

    with ctx.session_factory() as db:
        snapshot = _load_export_snapshot(
            db,
            document_id=ctx.document_id,
            target_rev_no=target_rev_no,
            default_model_version=ctx.config.default_ner_version,
        )

    plan_json_path = ctx.staging_dir / "redaction_plan.json"
    redaction_report_path = ctx.staging_dir / "redaction_report.json"
    staged_redacted_pdf = ctx.staging_dir / f"redacted_r{target_rev_no}.pdf"
    verif_targets_path = ctx.staging_dir / "verif_targets.json"
    verif_output_path = ctx.staging_dir / "verif_output.json"
    extract_text_path = ctx.staging_dir / "extract_text.json"

    plan_json_path.write_text(
        json.dumps(snapshot.redaction_plan, ensure_ascii=False),
        encoding="utf-8",
    )
    os.chmod(plan_json_path, 0o600)

    cmd_builder = redaction_cmd_builder or _default_redaction_cmd
    redact_cmd = list(
        cmd_builder(
            ctx.pdf_path,
            staged_redacted_pdf,
            plan_json_path,
            redaction_report_path,
            ctx.document_id,
        )
    )

    timeout_s = max(5.0, float(ctx.config.job_timeout_seconds))
    try:
        run_isolated_subprocess(
            redact_cmd,
            staging_dir=ctx.staging_dir,
            timeout_seconds=timeout_s,
            max_rss_mb=subprocess_max_rss_mb,
            on_heartbeat=ctx.on_heartbeat,
            is_cancelled=ctx.is_cancelled,
        )
    except SandboxExecutionError as exc:
        if exc.returncode == 2:
            raise TerminalJobError(
                "REDACTION_REJECTED",
                "Redaction engine rejected document or region snapshot.",
            ) from exc
        raise

    _validate_staged_pdf_file(staged_redacted_pdf)
    ctx.on_heartbeat()
    _ensure_attempt_active(ctx)

    # Execute VER-01..04 + pdfplumber text extraction in isolated zero-secret subprocess.
    verif_targets_path.write_text(
        json.dumps(snapshot.verif_targets, ensure_ascii=False),
        encoding="utf-8",
    )
    os.chmod(verif_targets_path, 0o600)

    verify_cmd = [
        sys.executable,
        "-m",
        "app.worker.stages.verify_subprocess",
        "--input",
        str(staged_redacted_pdf),
        "--targets-json",
        str(verif_targets_path),
        "--output-json",
        str(verif_output_path),
        "--extract-text-json",
        str(extract_text_path),
        "--qpdf-binary",
        qpdf_binary,
    ]

    checks_dict: Dict[str, Dict[str, Any]] = {}
    verifier_version = VERIFIER_VERSION
    subproc_verif_failed = False

    try:
        try:
            run_isolated_subprocess(
                verify_cmd,
                staging_dir=ctx.staging_dir,
                timeout_seconds=timeout_s,
                max_rss_mb=subprocess_max_rss_mb,
                on_heartbeat=ctx.on_heartbeat,
                is_cancelled=ctx.is_cancelled,
            )
            raw_verif = json.loads(verif_output_path.read_text(encoding="utf-8"))
            verifier_version = str(raw_verif.get("verifier_version") or VERIFIER_VERSION)[:32]
            raw_checks = raw_verif.get("checks")
            if isinstance(raw_checks, dict) and raw_checks:
                for code, check_payload in raw_checks.items():
                    if isinstance(check_payload, dict):
                        checks_dict[str(code)] = dict(check_payload)
            else:
                subproc_verif_failed = True
        except (SandboxExecutionError, OSError, ValueError) as exc:
            subproc_verif_failed = True
            checks_dict["VER-SUBPROCESS"] = CheckResult(
                check_code="VER-SUBPROCESS",
                status="INCONCLUSIVE",
                leak_count=0,
                findings=[],
                metadata={
                    "reason": "VERIFICATION_SUBPROCESS_ERROR",
                    "error_type": type(exc).__name__,
                },
            ).to_dict()

        ver06_result = _run_ver06_parent_scan(
            ctx,
            extract_text_json=extract_text_path,
            rejected_hashes_by_page=snapshot.rejected_hashes_by_page,
            ml_client_factory=ml_client_factory,
        )
        checks_dict[CHECK_CODE_VER06] = ver06_result.to_dict()
    finally:
        # Always scrub temporary extracted page text immediately after VER-06.
        ctx.store.delete_file_quiet(extract_text_path)

    statuses: List[VerificationStatus] = [
        _normalize_status(payload.get("status")) for payload in checks_dict.values()
    ]
    if subproc_verif_failed:
        statuses.append("INCONCLUSIVE")

    overall_status = combine_statuses(statuses)
    total_leak_count = sum(int(payload.get("leak_count") or 0) for payload in checks_dict.values())
    report_details: Dict[str, Any] = {
        "verifier_version": verifier_version,
        "overall_status": overall_status,
        "revision_no": snapshot.revision_no,
        "total_leak_count": total_leak_count,
        "checks": checks_dict,
    }

    if overall_status != "PASS":
        # Fail closed: unlink staged PDF, persist VerificationReportORM(export_id=None),
        # keep revision LOCKED, write ZERO ExportArtifactORM, and mark job terminal FAILED.
        ctx.store.delete_file_quiet(staged_redacted_pdf)
        terminal_code = (
            "VERIFICATION_FAILED" if overall_status == "FAIL" else "VERIFICATION_INCONCLUSIVE"
        )
        audit_action = terminal_code
        report_id = str(uuid.uuid4())
        failed_checks = sorted(
            code
            for code, payload in checks_dict.items()
            if _normalize_status(payload.get("status")) != "PASS"
        )

        with ctx.session_factory() as db:
            now, _ = _cas_update_owned_job(
                db,
                job_id=ctx.job.id,
                document_id=ctx.document_id,
                expected_attempt=ctx.job.attempt,
                values={
                    "status": "FAILED",
                    "lease_expires_at": None,
                    "error_message": terminal_code,
                },
            )
            db.add(
                VerificationReportORM(
                    id=report_id,
                    export_id=None,
                    document_id=ctx.document_id,
                    revision_id=snapshot.revision_id,
                    overall_status=overall_status,
                    details=report_details,
                    created_at=now,
                )
            )
            record_audit_event(
                db,
                action=audit_action,
                resource_type="document",
                resource_id=ctx.document_id,
                status="FAILED",
                metadata={
                    "job_id": ctx.job.id,
                    "attempt": ctx.job.attempt,
                    "revision_id": snapshot.revision_id,
                    "revision_no": snapshot.revision_no,
                    "report_id": report_id,
                    "model_version": snapshot.model_version,
                    "verifier_version": verifier_version,
                    "overall_status": overall_status,
                    "total_leak_count": total_leak_count,
                    "failed_checks": failed_checks,
                },
                commit=False,
            )
            record_audit_event(
                db,
                action="JOB_TERMINAL_FAILED",
                resource_type="job",
                resource_id=ctx.job.id,
                status="FAILED",
                metadata={
                    "document_id": ctx.document_id,
                    "job_type": ctx.job.job_type,
                    "attempt": ctx.job.attempt,
                    "error_code": terminal_code,
                },
                commit=False,
            )
            db.commit()
        return "FAILED"

    # overall_status == "PASS": acquire CAS-fenced (documents -> jobs) lock and verify
    # revision is STILL LOCKED BEFORE promoting any file into storage_root/exports/.
    export_id = str(uuid.uuid4())
    promoted_path: Optional[Path] = None
    try:
        with ctx.session_factory() as db:
            now, doc = _cas_update_owned_job(
                db,
                job_id=ctx.job.id,
                document_id=ctx.document_id,
                expected_attempt=ctx.job.attempt,
                values={
                    "status": "SUCCEEDED",
                    "lease_expires_at": None,
                    "error_message": None,
                },
            )
            latest_rev_locked = _load_latest_revision(db, ctx.document_id)
            if (
                latest_rev_locked is None
                or str(latest_rev_locked.id) != snapshot.revision_id
                or str(latest_rev_locked.status).upper() != "LOCKED"
            ):
                db.rollback()
                ctx.store.delete_file_quiet(staged_redacted_pdf)
                raise TerminalJobError(
                    "EXPORT_SUPERSEDED",
                    "Target revision was superseded before export promotion.",
                )

            promoted_path, file_size_bytes, sha256_hex = ctx.store.promote_export_pdf_atomic(
                doc_id=ctx.document_id,
                export_id=export_id,
                source_path=staged_redacted_pdf,
            )

            db.add(
                ExportArtifactORM(
                    id=export_id,
                    document_id=ctx.document_id,
                    revision_id=snapshot.revision_id,
                    storage_path=str(promoted_path),
                    sha256_checksum=sha256_hex,
                    file_size_bytes=file_size_bytes,
                    created_at=now,
                )
            )
            db.flush()

            pass_report_id = str(uuid.uuid4())
            db.add(
                VerificationReportORM(
                    id=pass_report_id,
                    export_id=export_id,
                    document_id=ctx.document_id,
                    revision_id=snapshot.revision_id,
                    overall_status="PASS",
                    details=report_details,
                    created_at=now,
                )
            )

            doc.status = "REDACTED"
            doc.updated_at = now

            record_audit_event(
                db,
                action="EXPORT_PUBLISHED",
                resource_type="export_artifact",
                resource_id=export_id,
                status="SUCCESS",
                metadata={
                    "document_id": ctx.document_id,
                    "revision_id": snapshot.revision_id,
                    "revision_no": snapshot.revision_no,
                    "report_id": pass_report_id,
                    "job_id": ctx.job.id,
                    "file_size_bytes": file_size_bytes,
                    "model_version": snapshot.model_version,
                    "verifier_version": verifier_version,
                    "overall_status": "PASS",
                },
                commit=False,
            )
            record_audit_event(
                db,
                action="JOB_SUCCEEDED",
                resource_type="job",
                resource_id=ctx.job.id,
                status="SUCCESS",
                metadata={
                    "document_id": ctx.document_id,
                    "job_type": ctx.job.job_type,
                    "attempt": ctx.job.attempt,
                },
                commit=False,
            )
            db.commit()
    except Exception:
        if promoted_path is not None:
            ctx.store.delete_file_quiet(promoted_path)
        raise

    return "SUCCEEDED"
