"""ANALYZE and PAGE_RETRY pipeline orchestrator stage (BE-06, BE-07).

Architecture invariants:
- Strictly zero `fitz` / `pymupdf` imports in the parent worker process.
- Untrusted PDF page classification, extraction, and preview PNG rendering execute inside
  `run_isolated_subprocess(python -m app.worker.stages.analyze_subprocess)` with zero secrets.
- Parent worker batches overlapping page text windows (`_CHUNK_OVERLAP_CHARS = 512`) against
  `MlServiceClient.detect_blocks()` honoring `MAX_DETECT_BLOCKS`, `MAX_CHARS_PER_BLOCK`, and
  `MAX_TOTAL_CHARS`, and deduplicates spans cleanly across chunk boundaries.
- Domain rows (`document_pages`, `detected_entities`, `review_revisions`, `review_regions`,
  `documents.status`) and `JobORM.status = 'SUCCEEDED'` commit atomically inside ONE
  CAS-fenced transaction (`_cas_update_owned_job`) so retries and crash recovery are
  strictly idempotent and lease-safe.
"""

from __future__ import annotations

import importlib
import json
import re
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.contracts.document_ir import CanonicalEntity, RegionPayload, TokenIR
from app.contracts.geometry import VisualRect, clamp_and_pad_rect, merge_line_rects
from app.contracts.ml_service import (
    MAX_CHARS_PER_BLOCK,
    MAX_DETECT_BLOCKS,
    MAX_TOTAL_CHARS,
    DetectBlockInput,
    DetectResponse,
)
from app.db.models import (
    DetectedEntityORM,
    DocumentPageORM,
    ReviewRegionORM,
    ReviewRevisionORM,
)
from app.ml_service.client import (
    MlServiceAuthError,
    MlServiceClient,
    MlServiceUnavailableError,
    MlServiceValidationError,
)
from app.security.audit import record_audit_event
from app.verification.models import sha256_text
from app.verification.pii_rescan import normalize_span_text
from app.worker.runner import (
    DocumentTombstonedError,
    LeaseLostError,
    StageContext,
    TerminalJobError,
    _cas_update_owned_job,
    check_attempt_state,
)
from app.worker.sandbox import run_isolated_subprocess
from config.system_config import SystemConfig

_PAGE_RETRY_KEY_RE = re.compile(
    r"^retry:([A-Za-z0-9][A-Za-z0-9_-]{0,63}):p([1-9][0-9]*):r([1-9][0-9]*)$"
)
_DEFAULT_ANALYZE_MAX_RSS_MB = 1024.0
_DEFAULT_PREVIEW_DPI = 150
_DEFAULT_REGION_PADDING_PT = 1.5
_CHUNK_OVERLAP_CHARS = 512

MlClientFactory = Callable[[SystemConfig], Any]


@dataclass(frozen=True)
class _TextChunk:
    page_number: int
    char_offset: int
    block: DetectBlockInput
    chunk_index: int = 0


@dataclass(frozen=True)
class _EntityRecord:
    id: str
    page_number: int
    raw_label: str
    canonical_group: str
    char_start: int
    char_end: int
    text_hash: str
    confidence_score: float
    source: str
    model_version: str


@dataclass(frozen=True)
class _ChunkSpanCandidate:
    entity: _EntityRecord
    chunk_index: int
    touches_left_cut: bool
    touches_right_cut: bool
    left_cut_pos: int
    right_cut_pos: int


def parse_page_retry_key(
    idempotency_key: Optional[str],
    document_id: str,
) -> Optional[Tuple[int, int]]:
    """Parse `retry:<doc_id>:p<page_number>:r<revision_no>` into `(page_number, revision_no)`.

    Returns `None` for normal full-document ANALYZE jobs.
    Raises `TerminalJobError` if a `retry:` key is malformed or targets another document.
    """
    if not idempotency_key:
        return None
    trimmed = idempotency_key.strip()
    if not trimmed.startswith("retry:"):
        return None
    match = _PAGE_RETRY_KEY_RE.fullmatch(trimmed)
    if not match:
        raise TerminalJobError(
            "INVALID_PAGE_RETRY_KEY",
            "Malformed PAGE_RETRY idempotency key.",
        )
    key_doc_id, raw_page, raw_rev = match.groups()
    if key_doc_id != document_id:
        raise TerminalJobError(
            "INVALID_PAGE_RETRY_KEY",
            "PAGE_RETRY idempotency key document_id mismatch.",
        )
    return int(raw_page), int(raw_rev)


def _split_page_text_chunks(
    page_number: int,
    text: str,
    *,
    max_chars_per_block: int = MAX_CHARS_PER_BLOCK,
    overlap_chars: int = _CHUNK_OVERLAP_CHARS,
) -> List[_TextChunk]:
    """Split oversized page text into overlapping offset-tracked blocks within MAX_CHARS_PER_BLOCK."""
    if not text or not text.strip():
        return []
    total = len(text)
    if total <= max_chars_per_block:
        return [
            _TextChunk(
                page_number=page_number,
                char_offset=0,
                block=DetectBlockInput(
                    block_id=f"p{page_number}-c0",
                    text=text,
                    lang_hint="auto",
                ),
                chunk_index=0,
            )
        ]

    safe_overlap = min(max(0, int(overlap_chars)), max(0, max_chars_per_block // 4))
    step = max(1, max_chars_per_block - safe_overlap)
    chunks: List[_TextChunk] = []
    offset = 0
    chunk_idx = 0

    while offset < total:
        piece = text[offset : offset + max_chars_per_block]
        if piece.strip():
            chunks.append(
                _TextChunk(
                    page_number=page_number,
                    char_offset=offset,
                    block=DetectBlockInput(
                        block_id=f"p{page_number}-c{chunk_idx}",
                        text=piece,
                        lang_hint="auto",
                    ),
                    chunk_index=chunk_idx,
                )
            )
            chunk_idx += 1
        if offset + max_chars_per_block >= total:
            break
        offset += step

    return chunks


def _is_mid_token_cut(page_text: str, cut_pos: int) -> bool:
    """Return True if an artificial chunk cut sliced directly through non-whitespace text."""
    if cut_pos <= 0 or cut_pos >= len(page_text):
        return False
    return not page_text[cut_pos - 1].isspace() and not page_text[cut_pos].isspace()


def _deduplicate_page_candidates(
    candidates: Sequence[_ChunkSpanCandidate],
    page_text: str,
) -> List[_EntityRecord]:
    """Deduplicate overlapping chunk detections and suppress truncated boundary-cut fragments."""
    if not candidates:
        return []

    span_windows: Dict[Tuple[int, int, str], set[int]] = {}
    for cand in candidates:
        key = (
            cand.entity.char_start,
            cand.entity.char_end,
            cand.entity.canonical_group.upper(),
        )
        span_windows.setdefault(key, set()).add(cand.chunk_index)

    adjacent_confirmed = {
        key for key, idxs in span_windows.items() if any((i + 1) in idxs for i in idxs)
    }

    # Step 1: Drop truncated fragments touching an artificial chunk cut unless confirmed by
    # adjacent overlapping windows or untouched by any overlapping non-cut/longer detection.
    filtered: List[_ChunkSpanCandidate] = []
    for cand in candidates:
        touches_cut = cand.touches_left_cut or cand.touches_right_cut
        if not touches_cut:
            filtered.append(cand)
            continue

        key = (
            cand.entity.char_start,
            cand.entity.char_end,
            cand.entity.canonical_group.upper(),
        )
        if key in adjacent_confirmed:
            filtered.append(cand)
            continue

        cut_mid_token = (
            cand.touches_left_cut and _is_mid_token_cut(page_text, cand.left_cut_pos)
        ) or (
            cand.touches_right_cut and _is_mid_token_cut(page_text, cand.right_cut_pos)
        )
        if cut_mid_token:
            continue

        cand_len = cand.entity.char_end - cand.entity.char_start
        superseded_by_intact = any(
            other is not cand
            and other.entity.char_start < cand.entity.char_end
            and other.entity.char_end > cand.entity.char_start
            and (
                not (other.touches_left_cut or other.touches_right_cut)
                or (other.entity.char_end - other.entity.char_start) > cand_len
            )
            for other in candidates
        )
        if not superseded_by_intact:
            filtered.append(cand)

    # Step 2: Collapse exact duplicate (char_start, char_end, canonical_group) detections across
    # overlapping windows, preferring non-cut spans and higher confidence scores.
    best_by_exact: Dict[Tuple[int, int, str], _ChunkSpanCandidate] = {}
    for cand in filtered:
        key = (
            cand.entity.char_start,
            cand.entity.char_end,
            cand.entity.canonical_group.upper(),
        )
        prev = best_by_exact.get(key)
        if prev is None:
            best_by_exact[key] = cand
            continue
        prev_cut = prev.touches_left_cut or prev.touches_right_cut
        curr_cut = cand.touches_left_cut or cand.touches_right_cut
        if (prev_cut and not curr_cut) or (
            prev_cut == curr_cut
            and cand.entity.confidence_score > prev.entity.confidence_score
        ):
            best_by_exact[key] = cand

    ordered_unique = sorted(
        (c.entity for c in best_by_exact.values()),
        key=lambda e: (
            e.char_start,
            -(e.char_end - e.char_start),
            e.canonical_group,
            -e.confidence_score,
        ),
    )

    # Step 3: Drop strict sub-spans of the same canonical_group (e.g. partial multi-word fragments
    # at a space boundary inside an overlapping chunk window).
    deduped: List[_EntityRecord] = []
    for ent in ordered_unique:
        is_contained_same_group = any(
            kept.canonical_group.upper() == ent.canonical_group.upper()
            and kept.char_start <= ent.char_start
            and ent.char_end <= kept.char_end
            for kept in deduped
        )
        if not is_contained_same_group:
            deduped.append(ent)

    return deduped


def _pack_ml_batches(
    chunks: Sequence[_TextChunk],
    *,
    max_blocks: int = MAX_DETECT_BLOCKS,
    max_total_chars: int = MAX_TOTAL_CHARS,
) -> List[List[_TextChunk]]:
    """Pack text chunks into DetectRequest batches honoring block and char ceilings."""
    batches: List[List[_TextChunk]] = []
    current: List[_TextChunk] = []
    current_chars = 0

    for chunk in chunks:
        chunk_len = len(chunk.block.text)
        if current and (
            len(current) >= max_blocks or current_chars + chunk_len > max_total_chars
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(chunk)
        current_chars += chunk_len

    if current:
        batches.append(current)
    return batches


def _try_import_se3_region_mapper() -> Any:
    try:
        mod = importlib.import_module("app.ocr.region_mapper")
    except ImportError:
        return None
    return getattr(mod, "map_entities_to_regions", None)


def _map_page_entities_to_regions(
    *,
    page_data: Mapping[str, Any],
    entities: Sequence[_EntityRecord],
) -> List[RegionPayload]:
    """Map offset-only detected entities to visual CropBox regions via token offsets only."""
    if not entities:
        return []

    visual_width = float(page_data["visual_width"])
    visual_height = float(page_data["visual_height"])
    page_number = int(page_data["page_number"])
    raw_tokens = page_data.get("tokens") or []

    token_irs: List[TokenIR] = []
    for idx, tok in enumerate(raw_tokens):
        bbox = tok.get("visual_bbox") or tok.get("visual_rect")
        if not bbox or len(bbox) != 4:
            continue
        token_irs.append(
            TokenIR(
                token_id=int(tok.get("token_id", idx)),
                text=str(tok.get("text", "")),
                char_start=int(tok.get("char_start", 0)),
                char_end=int(tok.get("char_end", 0)),
                visual_bbox=[float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])],
                source=str(tok.get("source", "native")),
                ocr_confidence=(
                    float(tok["ocr_confidence"])
                    if tok.get("ocr_confidence") is not None
                    else None
                ),
            )
        )

    se3_mapper = _try_import_se3_region_mapper()
    if callable(se3_mapper) and token_irs:
        canonical_entities = [
            CanonicalEntity(
                entity_id=ent.id,
                raw_label=ent.raw_label,
                canonical_group=ent.canonical_group,
                text="",
                char_start=ent.char_start,
                char_end=ent.char_end,
                score=ent.confidence_score,
                source=ent.source,
                model_version=ent.model_version,
                page_number=page_number,
            )
            for ent in entities
        ]
        mapping_res = se3_mapper(
            canonical_entities,
            token_irs,
            page_number=page_number,
            visual_width=visual_width,
            visual_height=visual_height,
        )
        regions_out = list(getattr(mapping_res, "regions", []) or [])
        return [
            RegionPayload(
                region_id=str(uuid.uuid4()),
                entity_id=r.entity_id,
                canonical_group=r.canonical_group,
                visual_rects=r.visual_rects,
                status=r.status,
                provenance=r.provenance,
            )
            for r in regions_out
        ]

    # Deterministic offset-overlap fallback mapper using shared CORE-02 merge_line_rects.
    mapped: List[RegionPayload] = []
    for ent in entities:
        matched_rects: List[VisualRect] = []
        for tok in token_irs:
            if tok.char_start < ent.char_end and tok.char_end > ent.char_start:
                x0, y0, x1, y1 = tok.visual_bbox
                if x1 > x0 and y1 > y0:
                    matched_rects.append(VisualRect(x0=x0, y0=y0, x1=x1, y1=y1))

        visual_rects: List[List[float]] = []
        for line_rect in merge_line_rects(matched_rects):
            padded = clamp_and_pad_rect(
                line_rect,
                max_width=visual_width,
                max_height=visual_height,
                padding=_DEFAULT_REGION_PADDING_PT,
            )
            if padded.x1 > padded.x0 and padded.y1 > padded.y0:
                visual_rects.append(
                    [
                        round(padded.x0, 3),
                        round(padded.y0, 3),
                        round(padded.x1, 3),
                        round(padded.y1, 3),
                    ]
                )

        if not visual_rects:
            continue
        mapped.append(
            RegionPayload(
                region_id=str(uuid.uuid4()),
                entity_id=ent.id,
                canonical_group=ent.canonical_group,
                visual_rects=visual_rects,
                status="PROPOSED",
                provenance="auto",
            )
        )
    return mapped


def _default_ml_client_factory(config: SystemConfig) -> MlServiceClient:
    return MlServiceClient(
        base_url=config.ml_service_url,
        token=config.ml_service_token,
        read_timeout=min(60.0, float(config.job_timeout_seconds)),
    )


def _ensure_attempt_active(ctx: StageContext) -> None:
    """Check tombstone / lease ownership and raise the exact runner exception."""
    state = check_attempt_state(
        ctx.session_factory,
        ctx.job.id,
        ctx.document_id,
        ctx.job.attempt,
    )
    if state == "TOMBSTONED":
        raise DocumentTombstonedError("Document tombstoned during ANALYZE stage.")
    if state == "LEASE_LOST":
        raise LeaseLostError("Lease lost during ANALYZE stage.")


def _load_latest_revision(db: Session, document_id: str) -> Optional[ReviewRevisionORM]:
    return db.execute(
        select(ReviewRevisionORM)
        .where(ReviewRevisionORM.document_id == document_id)
        .order_by(ReviewRevisionORM.revision_no.desc())
        .limit(1)
    ).scalar_one_or_none()


def _assert_full_analyze_allowed(db: Session, document_id: str) -> Optional[ReviewRevisionORM]:
    """Return existing revision 1 DRAFT if present, or fail terminally if reviewer work exists."""
    latest_rev = _load_latest_revision(db, document_id)
    if latest_rev is None:
        return None
    if int(latest_rev.revision_no) > 1 or str(latest_rev.status).upper() != "DRAFT":
        raise TerminalJobError(
            "ANALYZE_SUPERSEDED",
            "Document already has reviewer edits or a non-DRAFT revision.",
        )
    return latest_rev


def _upsert_document_page(
    db: Session,
    *,
    document_id: str,
    page_data: Mapping[str, Any],
    preview_path: str,
    warnings: List[str],
) -> None:
    page_number = int(page_data["page_number"])
    existing = db.execute(
        select(DocumentPageORM).where(
            DocumentPageORM.document_id == document_id,
            DocumentPageORM.page_number == page_number,
        )
    ).scalar_one_or_none()

    if existing is not None:
        existing.classification = str(page_data["classification"])[:32]
        existing.quality = str(page_data["quality"])[:32]
        existing.unrot_width = float(page_data["unrot_width"])
        existing.unrot_height = float(page_data["unrot_height"])
        existing.visual_width = float(page_data["visual_width"])
        existing.visual_height = float(page_data["visual_height"])
        existing.rotation_deg = int(page_data["rotation_deg"]) % 360
        existing.mediabox = list(page_data.get("mediabox") or [])
        existing.cropbox = list(page_data.get("cropbox") or [])
        existing.has_untrusted_ocr_layer = bool(page_data.get("has_untrusted_ocr_layer", False))
        existing.warnings = list(warnings)
        existing.preview_path = preview_path
        return

    db.add(
        DocumentPageORM(
            id=str(uuid.uuid4()),
            document_id=document_id,
            page_number=page_number,
            classification=str(page_data["classification"])[:32],
            quality=str(page_data["quality"])[:32],
            unrot_width=float(page_data["unrot_width"]),
            unrot_height=float(page_data["unrot_height"]),
            visual_width=float(page_data["visual_width"]),
            visual_height=float(page_data["visual_height"]),
            rotation_deg=int(page_data["rotation_deg"]) % 360,
            mediabox=list(page_data.get("mediabox") or []),
            cropbox=list(page_data.get("cropbox") or []),
            has_untrusted_ocr_layer=bool(page_data.get("has_untrusted_ocr_layer", False)),
            warnings=list(warnings),
            preview_path=preview_path,
        )
    )


def handle_analyze(
    ctx: StageContext,
    *,
    ml_client_factory: Optional[MlClientFactory] = None,
    preview_dpi: int = _DEFAULT_PREVIEW_DPI,
    subprocess_max_rss_mb: float = _DEFAULT_ANALYZE_MAX_RSS_MB,
) -> str:
    """Execute full ANALYZE or single-page PAGE_RETRY and CAS-commit SUCCEEDED atomically."""
    _ensure_attempt_active(ctx)
    retry_target = parse_page_retry_key(ctx.job.idempotency_key, ctx.document_id)

    # Pre-check revision & page bounds before burning subprocess/ML compute.
    if retry_target is not None:
        target_page_no, target_rev_no = retry_target
        if ctx.page_count > 0 and target_page_no > ctx.page_count:
            raise TerminalJobError(
                "INVALID_PAGE_NUMBER",
                f"PAGE_RETRY target page {target_page_no} exceeds document page count {ctx.page_count}.",
            )
        with ctx.session_factory() as db:
            latest_rev = _load_latest_revision(db, ctx.document_id)
            if (
                latest_rev is None
                or int(latest_rev.revision_no) != target_rev_no
                or str(latest_rev.status).upper() != "DRAFT"
            ):
                raise TerminalJobError(
                    "PAGE_RETRY_SUPERSEDED",
                    "Target draft revision for PAGE_RETRY has been superseded or locked.",
                )
    else:
        with ctx.session_factory() as db:
            _assert_full_analyze_allowed(db, ctx.document_id)

    output_json = ctx.staging_dir / "analyze_pages.json"
    previews_staging_dir = ctx.staging_dir / "previews"
    previews_staging_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "app.worker.stages.analyze_subprocess",
        "--input",
        str(ctx.pdf_path),
        "--output-json",
        str(output_json),
        "--previews-dir",
        str(previews_staging_dir),
        "--dpi",
        str(preview_dpi),
    ]
    if retry_target is not None:
        cmd.extend(["--page", str(retry_target[0])])

    timeout_s = max(5.0, float(ctx.config.job_timeout_seconds))
    run_isolated_subprocess(
        cmd,
        staging_dir=ctx.staging_dir,
        timeout_seconds=timeout_s,
        max_rss_mb=subprocess_max_rss_mb,
        on_heartbeat=ctx.on_heartbeat,
        is_cancelled=ctx.is_cancelled,
    )

    if not output_json.is_file():
        raise TerminalJobError(
            "ANALYZE_SUBPROCESS_OUTPUT_MISSING",
            "Isolated analyze subprocess did not produce expected JSON payload.",
        )

    try:
        extracted = json.loads(output_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TerminalJobError(
            "ANALYZE_SUBPROCESS_OUTPUT_INVALID",
            "Isolated analyze subprocess produced malformed JSON.",
        ) from exc

    pages_list = extracted.get("pages")
    total_page_count = int(extracted.get("page_count") or 0)
    if not isinstance(pages_list, list) or not pages_list or total_page_count <= 0:
        raise TerminalJobError(
            "ANALYZE_SUBPROCESS_OUTPUT_INVALID",
            "Isolated analyze subprocess returned empty page metadata.",
        )

    # Refresh lease & verify document not tombstoned before invoking ML service.
    ctx.on_heartbeat()
    _ensure_attempt_active(ctx)

    # Build overlapping offset-tracked ML blocks and invoke ML service in bounded batches.
    all_chunks: List[_TextChunk] = []
    page_text_by_no: Dict[int, str] = {}
    for page_data in pages_list:
        page_no = int(page_data["page_number"])
        full_text = str(page_data.get("full_text") or "")
        page_text_by_no[page_no] = full_text
        all_chunks.extend(_split_page_text_chunks(page_no, full_text))

    batches = _pack_ml_batches(all_chunks)
    candidates_by_page: Dict[int, List[_ChunkSpanCandidate]] = {
        int(p["page_number"]): [] for p in pages_list
    }
    detected_model_version = ctx.config.default_ner_version
    ml_degraded = False

    if batches:
        client_factory = ml_client_factory or _default_ml_client_factory
        ml_client = client_factory(ctx.config)
        try:
            for batch_idx, batch in enumerate(batches):
                ctx.on_heartbeat()
                _ensure_attempt_active(ctx)
                req_id = f"analyze-{ctx.job.id[:16]}-a{ctx.job.attempt}-b{batch_idx}"
                chunk_lookup = {item.block.block_id: item for item in batch}
                try:
                    resp: DetectResponse = ml_client.detect_blocks(
                        [item.block for item in batch],
                        request_id=req_id,
                    )
                except (MlServiceAuthError, MlServiceValidationError) as exc:
                    raise TerminalJobError(
                        "ML_SERVICE_REJECTED",
                        f"ML service rejected detection request ({type(exc).__name__}).",
                    ) from exc

                if resp.model_version:
                    detected_model_version = str(resp.model_version)[:32]
                if resp.degraded:
                    if not ctx.config.allow_rule_only_fallback:
                        raise MlServiceUnavailableError(
                            "ML service returned degraded rule-only output while fallback is disabled."
                        )
                    ml_degraded = True

                for block_result in resp.results:
                    chunk = chunk_lookup.get(block_result.block_id)
                    if chunk is None:
                        continue
                    page_text = page_text_by_no.get(chunk.page_number, "")
                    page_len = len(page_text)
                    chunk_text_len = len(chunk.block.text)
                    chunk_start = chunk.char_offset
                    chunk_end = chunk_start + chunk_text_len
                    has_left_cut = chunk_start > 0
                    has_right_cut = chunk_end < page_len

                    for span in block_result.spans:
                        rel_start = int(span.start)
                        rel_end = int(span.end)
                        if rel_start < 0 or rel_end <= rel_start or rel_end > chunk_text_len:
                            continue
                        abs_start = chunk_start + rel_start
                        abs_end = chunk_start + rel_end
                        if abs_start < 0 or abs_end <= abs_start or abs_end > page_len:
                            continue
                        span_text = page_text[abs_start:abs_end]
                        norm_span = normalize_span_text(span_text)
                        if not norm_span:
                            continue
                        ent = _EntityRecord(
                            id=str(uuid.uuid4()),
                            page_number=chunk.page_number,
                            raw_label=str(span.raw_label)[:64],
                            canonical_group=str(span.canonical_group)[:32],
                            char_start=abs_start,
                            char_end=abs_end,
                            text_hash=sha256_text(norm_span),
                            confidence_score=float(span.score),
                            source=str(span.source)[:32],
                            model_version=str(span.model_version or detected_model_version)[:32],
                        )
                        candidates_by_page[chunk.page_number].append(
                            _ChunkSpanCandidate(
                                entity=ent,
                                chunk_index=chunk.chunk_index,
                                touches_left_cut=has_left_cut and abs_start <= chunk_start,
                                touches_right_cut=has_right_cut and abs_end >= chunk_end,
                                left_cut_pos=chunk_start,
                                right_cut_pos=chunk_end,
                            )
                        )
        finally:
            close_fn = getattr(ml_client, "close", None)
            if callable(close_fn):
                close_fn()

    entities_by_page: Dict[int, List[_EntityRecord]] = {
        page_no: _deduplicate_page_candidates(
            cands,
            page_text_by_no.get(page_no, ""),
        )
        for page_no, cands in candidates_by_page.items()
    }

    # Map detected entities to visual CropBox regions via token offsets.
    regions_by_page: Dict[int, List[RegionPayload]] = {}
    warnings_by_page: Dict[int, List[str]] = {}
    for page_data in pages_list:
        page_no = int(page_data["page_number"])
        page_warnings = list(page_data.get("warnings") or [])
        if ml_degraded and "ML_DEGRADED_RULE_ONLY" not in page_warnings:
            page_warnings.append("ML_DEGRADED_RULE_ONLY")
        warnings_by_page[page_no] = page_warnings
        regions_by_page[page_no] = _map_page_entities_to_regions(
            page_data=page_data,
            entities=entities_by_page.get(page_no, []),
        )

    total_entities = sum(len(v) for v in entities_by_page.values())
    total_regions = sum(len(v) for v in regions_by_page.values())

    # Atomic CAS-fenced DB commit: lock (documents -> jobs), verify lease & non-tombstone,
    # then persist preview PNGs atomically + commit domain rows + JobORM.status='SUCCEEDED'.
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

        if retry_target is not None:
            target_page_no, target_rev_no = retry_target
            latest_rev = _load_latest_revision(db, ctx.document_id)
            if (
                latest_rev is None
                or int(latest_rev.revision_no) != target_rev_no
                or str(latest_rev.status).upper() != "DRAFT"
            ):
                db.rollback()
                raise TerminalJobError(
                    "PAGE_RETRY_SUPERSEDED",
                    "Target draft revision for PAGE_RETRY was superseded before commit.",
                )

            target_page_data = next(
                (p for p in pages_list if int(p["page_number"]) == target_page_no),
                None,
            )
            if target_page_data is None:
                db.rollback()
                raise TerminalJobError(
                    "ANALYZE_SUBPROCESS_OUTPUT_INVALID",
                    "PAGE_RETRY subprocess output did not include the target page.",
                )

            preview_name = str(
                target_page_data.get("preview_file") or f"page_{target_page_no}.png"
            )
            staged_png = previews_staging_dir / Path(preview_name).name
            dest_png = ctx.store.write_preview_png_atomic(
                doc_id=ctx.document_id,
                page_number=target_page_no,
                source_path=staged_png,
            )

            _upsert_document_page(
                db,
                document_id=ctx.document_id,
                page_data=target_page_data,
                preview_path=str(dest_png),
                warnings=warnings_by_page[target_page_no],
            )

            # Replace ONLY auto regions on target page; preserve manual regions & other pages.
            db.execute(
                delete(ReviewRegionORM).where(
                    ReviewRegionORM.revision_id == latest_rev.id,
                    ReviewRegionORM.page_number == target_page_no,
                    ReviewRegionORM.provenance == "auto",
                )
            )
            existing_entity_ids = list(
                db.execute(
                    select(DetectedEntityORM.id).where(
                        DetectedEntityORM.document_id == ctx.document_id,
                        DetectedEntityORM.page_number == target_page_no,
                    )
                )
                .scalars()
                .all()
            )
            if existing_entity_ids:
                for idx in range(0, len(existing_entity_ids), 500):
                    id_chunk = existing_entity_ids[idx : idx + 500]
                    db.execute(
                        update(ReviewRegionORM)
                        .where(ReviewRegionORM.entity_id.in_(id_chunk))
                        .values(entity_id=None)
                        .execution_options(synchronize_session=False)
                    )
                db.execute(
                    delete(DetectedEntityORM).where(
                        DetectedEntityORM.document_id == ctx.document_id,
                        DetectedEntityORM.page_number == target_page_no,
                    )
                )
            db.flush()

            for ent in entities_by_page.get(target_page_no, []):
                db.add(
                    DetectedEntityORM(
                        id=ent.id,
                        document_id=ctx.document_id,
                        page_number=ent.page_number,
                        raw_label=ent.raw_label,
                        canonical_group=ent.canonical_group,
                        char_start=ent.char_start,
                        char_end=ent.char_end,
                        text_hash=ent.text_hash,
                        confidence_score=ent.confidence_score,
                        source=ent.source,
                        model_version=ent.model_version,
                        created_at=now,
                    )
                )
            db.flush()

            for reg in regions_by_page.get(target_page_no, []):
                db.add(
                    ReviewRegionORM(
                        id=str(uuid.uuid4()),
                        revision_id=latest_rev.id,
                        entity_id=reg.entity_id,
                        page_number=target_page_no,
                        canonical_group=str(reg.canonical_group)[:32],
                        visual_rects=reg.visual_rects,
                        status="PROPOSED",
                        provenance="auto",
                        created_at=now,
                    )
                )

            reviewed_map = (
                dict(latest_rev.reviewed_pages)
                if isinstance(latest_rev.reviewed_pages, dict)
                else {}
            )
            reviewed_map[str(target_page_no)] = False
            latest_rev.reviewed_pages = reviewed_map
            latest_rev.pipeline_version = ctx.config.pipeline_version[:32]
            latest_rev.model_version = detected_model_version[:32]

            doc.status = "ANALYZED"
            doc.updated_at = now

            record_audit_event(
                db,
                action="PAGE_RETRY_COMPLETED",
                resource_type="document",
                resource_id=ctx.document_id,
                status="SUCCESS",
                metadata={
                    "job_id": ctx.job.id,
                    "attempt": ctx.job.attempt,
                    "page_number": target_page_no,
                    "revision_no": target_rev_no,
                    "entity_count": total_entities,
                    "region_count": total_regions,
                    "model_version": detected_model_version[:32],
                    "degraded": ml_degraded,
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
            return "SUCCEEDED"

        # Full ANALYZE idempotent persistence (safe across retry attempts / crash recovery).
        # Reject terminally if revision_no > 1 or non-DRAFT exists BEFORE touching previews.
        try:
            existing_draft = _assert_full_analyze_allowed(db, ctx.document_id)
        except TerminalJobError:
            db.rollback()
            raise

        persisted_previews: Dict[int, str] = {}
        for page_data in pages_list:
            page_no = int(page_data["page_number"])
            preview_name = str(page_data.get("preview_file") or f"page_{page_no}.png")
            staged_png = previews_staging_dir / Path(preview_name).name
            dest_png = ctx.store.write_preview_png_atomic(
                doc_id=ctx.document_id,
                page_number=page_no,
                source_path=staged_png,
            )
            persisted_previews[page_no] = str(dest_png)

        for page_data in pages_list:
            page_no = int(page_data["page_number"])
            _upsert_document_page(
                db,
                document_id=ctx.document_id,
                page_data=page_data,
                preview_path=persisted_previews[page_no],
                warnings=warnings_by_page[page_no],
            )
        db.execute(
            delete(DocumentPageORM).where(
                DocumentPageORM.document_id == ctx.document_id,
                DocumentPageORM.page_number > total_page_count,
            )
        )

        # Resolve or create initial revision 1 DRAFT and reset reviewed_pages on re-run so
        # pages containing fresh unreviewed PROPOSED regions are never left marked reviewed=True.
        if existing_draft is not None:
            revision = existing_draft
            revision.pipeline_version = ctx.config.pipeline_version[:32]
            revision.model_version = detected_model_version[:32]
            revision.reviewed_pages = {}
        else:
            revision = ReviewRevisionORM(
                id=str(uuid.uuid4()),
                document_id=ctx.document_id,
                revision_no=1,
                status="DRAFT",
                pipeline_version=ctx.config.pipeline_version[:32],
                model_version=detected_model_version[:32],
                reviewed_pages={},
                created_at=now,
            )
            db.add(revision)
            db.flush()

        # Idempotently replace auto regions (preserving any manual regions) and detected entities.
        db.execute(
            delete(ReviewRegionORM).where(
                ReviewRegionORM.revision_id == revision.id,
                ReviewRegionORM.provenance == "auto",
            )
        )
        old_entity_ids = list(
            db.execute(
                select(DetectedEntityORM.id).where(
                    DetectedEntityORM.document_id == ctx.document_id,
                )
            )
            .scalars()
            .all()
        )
        if old_entity_ids:
            for idx in range(0, len(old_entity_ids), 500):
                id_chunk = old_entity_ids[idx : idx + 500]
                db.execute(
                    update(ReviewRegionORM)
                    .where(ReviewRegionORM.entity_id.in_(id_chunk))
                    .values(entity_id=None)
                    .execution_options(synchronize_session=False)
                )
            db.execute(
                delete(DetectedEntityORM).where(
                    DetectedEntityORM.document_id == ctx.document_id,
                )
            )
        db.flush()

        for page_no in sorted(entities_by_page.keys()):
            for ent in entities_by_page[page_no]:
                db.add(
                    DetectedEntityORM(
                        id=ent.id,
                        document_id=ctx.document_id,
                        page_number=ent.page_number,
                        raw_label=ent.raw_label,
                        canonical_group=ent.canonical_group,
                        char_start=ent.char_start,
                        char_end=ent.char_end,
                        text_hash=ent.text_hash,
                        confidence_score=ent.confidence_score,
                        source=ent.source,
                        model_version=ent.model_version,
                        created_at=now,
                    )
                )
        db.flush()

        for page_no in sorted(regions_by_page.keys()):
            for reg in regions_by_page[page_no]:
                db.add(
                    ReviewRegionORM(
                        id=str(uuid.uuid4()),
                        revision_id=revision.id,
                        entity_id=reg.entity_id,
                        page_number=page_no,
                        canonical_group=str(reg.canonical_group)[:32],
                        visual_rects=reg.visual_rects,
                        status="PROPOSED",
                        provenance="auto",
                        created_at=now,
                    )
                )

        doc.status = "ANALYZED"
        doc.page_count = total_page_count
        doc.updated_at = now

        record_audit_event(
            db,
            action="ANALYZE_COMPLETED",
            resource_type="document",
            resource_id=ctx.document_id,
            status="SUCCESS",
            metadata={
                "job_id": ctx.job.id,
                "attempt": ctx.job.attempt,
                "page_count": total_page_count,
                "entity_count": total_entities,
                "region_count": total_regions,
                "revision_no": int(revision.revision_no),
                "model_version": detected_model_version[:32],
                "degraded": ml_degraded,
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

    return "SUCCEEDED"
