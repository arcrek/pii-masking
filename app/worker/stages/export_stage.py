"""EXPORT pipeline orchestrator stage: isolated RED + VER-01..06 fail-closed gate (BE-06, BE-10).

Architecture invariants:
- Strictly zero `fitz` / `pymupdf` imports in the parent worker process.
- Executes destructive redaction (`app.redaction.engine`) and independent PDF verification
  (`VER-01..04` + `VER-06` Step 1 text extraction via `app.verification.cli` with
  `--require-sandbox-suite` and expected page geometry specs) in separate short-lived
  isolated subprocesses via `run_isolated_subprocess` with zero secrets.
- Parent worker delegates `VER-06` Step 2 residual PII scanning directly to
  `app.verification.pii_rescan.verify_pii_rescan` against `ml-service` using its
  `ML_SERVICE_TOKEN` and `RejectedRegionSpec` 1-to-1 suppression, unlinks temporary
  staging files immediately in `finally`, and aggregates fail-closed.
- On `PASS`: atomically promotes PDF (`0640`, `O_NOFOLLOW`, `fsync`, per-doc flock),
  inserts `ExportArtifactORM` + `VerificationReportORM(export_id=artifact.id)`, updates
  `DocumentORM.status = 'REDACTED'`, and CAS-commits `JobORM.status = 'SUCCEEDED'`.
- On `FAIL` or `INCONCLUSIVE`: deletes staged PDF, writes ZERO `ExportArtifactORM`,
  persists `VerificationReportORM(export_id=None, document_id=..., revision_id=...)`,
  keeps revision `LOCKED`, and CAS-commits terminal `JobORM.status = 'FAILED'`.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.api import VerificationStatus
from app.contracts.geometry import VisualRect
from app.db.models import (
    DetectedEntityORM,
    DocumentPageORM,
    ExportArtifactORM,
    ReviewRegionORM,
    ReviewRevisionORM,
    VerificationReportORM,
)
from app.security.audit import record_audit_event
from app.verification.models import (
    VERIFIER_VERSION,
    CheckResult,
    ExtractedPageText,
    RedactionTarget,
    RejectedRegionSpec,
    combine_statuses,
)
from app.verification.pii_rescan import CHECK_CODE_VER06, verify_pii_rescan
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
)

_EXPORT_KEY_RE = re.compile(
    r"^export:([A-Za-z0-9][A-Za-z0-9_-]{0,63}):r([1-9][0-9]*)(?::[A-Za-z0-9_-]{1,64})?$"
)
_PDF_MAGIC = b"%PDF-"
_DEFAULT_EXPORT_MAX_RSS_MB = 1024.0
_ACTIVE_REDACT_STATUSES = frozenset({"ACCEPTED", "MANUAL"})
_REQUIRED_SANDBOX_CHECKS = ("VER-01", "VER-02", "VER-03", "VER-04")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

RedactionCmdBuilder = Callable[
    [Path, Path, Path, Path, str],
    Sequence[str],
]


@dataclass(frozen=True)
class _ExportSnapshot:
    revision_id: str
    revision_no: int
    model_version: str
    expected_page_count: int
    redaction_plan: Dict[str, Any]
    verif_targets: List[Dict[str, Any]]
    rejected_regions: List[RejectedRegionSpec]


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
    entity_info_by_id: Dict[str, Tuple[str, str]] = {}
    for idx in range(0, len(entity_ids), 500):
        chunk = entity_ids[idx : idx + 500]
        rows = db.execute(
            select(
                DetectedEntityORM.id,
                DetectedEntityORM.text_hash,
                DetectedEntityORM.canonical_group,
            ).where(DetectedEntityORM.id.in_(chunk))
        ).all()
        for ent_id, ent_hash, ent_group in rows:
            if ent_hash:
                entity_info_by_id[str(ent_id)] = (
                    str(ent_hash).strip().lower(),
                    str(ent_group or "").strip(),
                )

    plan_regions: List[Dict[str, Any]] = []
    verif_targets: List[Dict[str, Any]] = []
    rejected_regions: List[RejectedRegionSpec] = []

    for reg in regions:
        reg_status = str(reg.status).upper()
        if reg_status == "PROPOSED":
            raise TerminalJobError(
                "EXPORT_UNRESOLVED_REGIONS",
                "LOCKED revision still contains unresolved PROPOSED regions.",
            )

        ent_info = entity_info_by_id.get(str(reg.entity_id)) if reg.entity_id else None
        ent_hash = ent_info[0] if ent_info else None
        ent_group = ent_info[1] if ent_info else None

        if reg_status == "REJECTED":
            resolved_group = (ent_group or str(reg.canonical_group or "")).strip()
            if ent_hash and _SHA256_HEX_RE.fullmatch(ent_hash) and resolved_group:
                rejected_regions.append(
                    RejectedRegionSpec(
                        page_number=int(reg.page_number),
                        text_sha256=ent_hash,
                        region_id=str(reg.id),
                        canonical_group=resolved_group[:64],
                    )
                )

        is_active_redact = reg_status in _ACTIVE_REDACT_STATUSES
        if is_active_redact and (
            not isinstance(reg.visual_rects, list) or len(reg.visual_rects) == 0
        ):
            raise TerminalJobError(
                "EXPORT_INVALID_REGION_GEOMETRY",
                "Active redaction region has no valid visual_rects.",
            )

        raw_rects = reg.visual_rects if isinstance(reg.visual_rects, list) else []
        cleaned_rects: List[List[float]] = []
        for raw_rect in raw_rects:
            if not isinstance(raw_rect, (list, tuple)) or len(raw_rect) != 4:
                if is_active_redact:
                    raise TerminalJobError(
                        "EXPORT_INVALID_REGION_GEOMETRY",
                        "Active redaction region contains malformed visual_rects entry.",
                    )
                continue
            coords: List[float] = []
            valid_coords = True
            for val in raw_rect:
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    valid_coords = False
                    break
                fval = float(val)
                if not math.isfinite(fval):
                    valid_coords = False
                    break
                coords.append(fval)
            if not valid_coords or coords[2] <= coords[0] or coords[3] <= coords[1]:
                if is_active_redact:
                    raise TerminalJobError(
                        "EXPORT_INVALID_REGION_GEOMETRY",
                        "Active redaction region contains non-finite or degenerate visual_rects.",
                    )
                continue
            cleaned_rects.append(coords)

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

        if reg_status in _ACTIVE_REDACT_STATUSES:
            expected_hashes = [ent_hash] if (ent_hash and _SHA256_HEX_RE.fullmatch(ent_hash)) else []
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
        expected_page_count=len(pages),
        redaction_plan=redaction_plan,
        verif_targets=verif_targets,
        rejected_regions=rejected_regions,
    )


_REDACTION_ENGINE_PATH = Path(__file__).resolve().parents[2] / "redaction" / "engine.py"


def _default_redaction_cmd(
    input_pdf: Path,
    output_pdf: Path,
    plan_json: Path,
    report_json: Path,
    document_id: str,
) -> Sequence[str]:
    if not _REDACTION_ENGINE_PATH.is_file():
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


def _load_extracted_pages_payload(
    extract_text_json: Path,
) -> Tuple[List[ExtractedPageText], Optional[str]]:
    """Load transient sandbox-extracted page texts for parent-side verify_pii_rescan()."""
    if not extract_text_json.is_file():
        return ([], "FileNotFoundError")
    try:
        raw = json.loads(extract_text_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return ([], type(exc).__name__)
    if not isinstance(raw, dict):
        return ([], "ValueError")
    if raw.get("text_extraction_error"):
        return ([], str(raw["text_extraction_error"]))
    raw_pages = raw.get("pages")
    if not isinstance(raw_pages, list):
        return ([], "ValueError")
    try:
        pages = [ExtractedPageText.model_validate(item) for item in raw_pages]
    except (ValidationError, ValueError, TypeError) as exc:
        return ([], type(exc).__name__)
    return (pages, None)


def handle_export(
    ctx: StageContext,
    *,
    ml_client_factory: Optional[MlClientFactory] = None,
    redaction_cmd_builder: Optional[RedactionCmdBuilder] = None,
    qpdf_binary: str = "qpdf",
    pdftoppm_binary: str = "pdftoppm",
    tesseract_binary: str = "tesseract",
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
    expected_pages_path = ctx.staging_dir / "expected_pages.json"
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

    # Execute VER-01..04 (via app.verification.cli --require-sandbox-suite + expected pages)
    # and VER-06 Step 1 pdfplumber text extraction inside an isolated zero-secret subprocess.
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
        "--original-pdf",
        str(ctx.pdf_path),
        "--expected-pages",
        str(expected_pages_path),
        "--targets",
        str(verif_targets_path),
        "--output",
        str(verif_output_path),
        "--extracted-text-out",
        str(extract_text_path),
        "--require-sandbox-suite",
        "--qpdf-binary",
        qpdf_binary,
        "--pdftoppm-binary",
        pdftoppm_binary,
        "--tesseract-binary",
        tesseract_binary,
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

        for req_code in _REQUIRED_SANDBOX_CHECKS:
            if req_code not in checks_dict:
                subproc_verif_failed = True
                checks_dict[req_code] = CheckResult(
                    check_code=req_code,
                    status="INCONCLUSIVE",
                    leak_count=0,
                    findings=[],
                    metadata={"reason": "SANDBOX_CHECK_MISSING"},
                ).to_dict()

        ver04_meta = (checks_dict.get("VER-04") or {}).get("metadata") or {}
        ver04_expected = ver04_meta.get("expected_page_count")
        resolved_expected_pages: Optional[int] = None
        if isinstance(ver04_expected, int) and ver04_expected > 0:
            resolved_expected_pages = ver04_expected
        elif snapshot.expected_page_count > 0:
            resolved_expected_pages = snapshot.expected_page_count
        elif ctx.page_count > 0:
            resolved_expected_pages = ctx.page_count

        extracted_pages, extraction_error = _load_extracted_pages_payload(extract_text_path)
        client_factory = ml_client_factory or _default_ml_client_factory
        ml_client = client_factory(ctx.config)
        try:
            ver06_result = verify_pii_rescan(
                extracted_pages,
                ml_client=ml_client,
                rejected_regions=snapshot.rejected_regions,
                expected_page_count=resolved_expected_pages,
                extraction_error=extraction_error,
                request_id=f"ver06-{ctx.job.id[:16]}-a{ctx.job.attempt}",
                on_heartbeat=ctx.on_heartbeat,
                is_cancelled=ctx.is_cancelled,
            )
        finally:
            close_fn = getattr(ml_client, "close", None)
            if callable(close_fn):
                close_fn()
        checks_dict[CHECK_CODE_VER06] = ver06_result.to_dict()
    finally:
        # Always scrub temporary extracted page text immediately after VER-06.
        ctx.store.delete_file_quiet(extract_text_path)
        ctx.store.delete_file_quiet(expected_pages_path)

    # If the document was tombstoned or lease was lost during VER-06, abort before persisting a report.
    try:
        _ensure_attempt_active(ctx)
    except (DocumentTombstonedError, LeaseLostError):
        ctx.store.delete_file_quiet(staged_redacted_pdf)
        raise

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
