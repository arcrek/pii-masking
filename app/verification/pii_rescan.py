"""VER-06: Two-stage OPS-03 PII rescan outside redacted targets (pdfplumber + MlServiceClient)."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple, Union

import pdfplumber

from app.contracts.ml_service import (
    MAX_CHARS_PER_BLOCK,
    MAX_DETECT_BLOCKS,
    MAX_TOTAL_CHARS,
    DetectBlockInput,
    DetectResponse,
    LangHint,
)
from app.verification._logging import suppress_parser_logs
from app.verification.models import (
    CheckResult,
    ExtractedPageText,
    RejectedRegionSpec,
    VerificationFinding,
    VerificationStatus,
    sha256_text,
)

CHECK_CODE_VER06 = "VER-06"
_CHUNK_OVERLAP_CHARS = 512
_CONTEXT_WINDOW_CHARS = 24
_ALLOWED_ERROR_CODES = frozenset(
    {
        "FileNotFoundError",
        "IsADirectoryError",
        "PermissionError",
        "OSError",
        "ValueError",
        "TypeError",
        "RuntimeError",
        "PDFSyntaxError",
        "PDFEncryptionError",
        "PdfError",
        "PSEOF",
        "PSSyntaxError",
        "MlServiceError",
        "MlServiceAuthError",
        "MlServiceValidationError",
        "MlServiceUnavailableError",
        "ExtractionError",
    }
)


class _DetectBlocksClient(Protocol):
    """Minimal structural protocol matching MlServiceClient.detect_blocks()."""

    def detect_blocks(
        self,
        blocks: Sequence[Union[DetectBlockInput, Dict[str, Any]]],
        request_id: Optional[str] = None,
    ) -> DetectResponse: ...


def _sanitize_error_code(raw: str) -> str:
    """Allow only explicitly allowlisted error codes; normalize all other caller strings."""
    cleaned = raw.strip()
    if cleaned in _ALLOWED_ERROR_CODES:
        return cleaned
    return "ExtractionError"


def normalize_span_text(text: str) -> str:
    """Normalize whitespace before hashing for REJECTED span suppression."""
    return " ".join(text.split())


def compute_rejected_context_sha256(
    page_text: str,
    start: int,
    end: int,
    *,
    window_chars: int = _CONTEXT_WINDOW_CHARS,
) -> str:
    """Return a deterministic SHA-256 of the surrounding unchanged text context."""
    left = normalize_span_text(page_text[max(0, start - window_chars) : start])
    right = normalize_span_text(page_text[end : min(len(page_text), end + window_chars)])
    return sha256_text(f"{left}\x00{right}")


def extract_residual_page_texts(
    pdf_path: Union[str, Path],
) -> Tuple[List[ExtractedPageText], Optional[str]]:
    """Step 1 (sandbox-safe, zero secrets): extract per-page text via pdfplumber.

    Returns ``(pages, None)`` on success or ``([], error_type)`` on failure.
    """
    path = Path(pdf_path)
    if not path.is_file():
        return ([], "FileNotFoundError")

    pages: List[ExtractedPageText] = []
    try:
        with suppress_parser_logs():
            with pdfplumber.open(str(path)) as pdf:
                for idx, page in enumerate(pdf.pages, start=1):
                    text = page.extract_text() or ""
                    pages.append(ExtractedPageText(page_number=idx, text=text))
    except Exception as exc:
        return ([], _sanitize_error_code(type(exc).__name__))
    return (pages, None)


def _chunk_page_texts(
    extracted_pages: Sequence[ExtractedPageText],
    *,
    max_chars_per_block: int = MAX_CHARS_PER_BLOCK,
    overlap_chars: int = _CHUNK_OVERLAP_CHARS,
) -> List[Tuple[str, int, int, str]]:
    """Split page texts into bounded DetectBlockInput chunks with absolute offsets."""
    chunks: List[Tuple[str, int, int, str]] = []
    safe_overlap = min(overlap_chars, max(0, max_chars_per_block // 4))
    step = max(1, max_chars_per_block - safe_overlap)

    for page in extracted_pages:
        text = page.text
        if not text or text.isspace():
            continue
        if len(text) <= max_chars_per_block:
            chunks.append((f"p{page.page_number}-c0", page.page_number, 0, text))
            continue

        chunk_idx = 0
        offset = 0
        while offset < len(text):
            piece = text[offset : offset + max_chars_per_block]
            chunks.append((f"p{page.page_number}-c{chunk_idx}", page.page_number, offset, piece))
            if offset + max_chars_per_block >= len(text):
                break
            offset += step
            chunk_idx += 1

    return chunks


def _batch_chunks(
    chunks: Sequence[Tuple[str, int, int, str]],
    *,
    max_blocks: int = MAX_DETECT_BLOCKS,
    max_total_chars: int = MAX_TOTAL_CHARS,
) -> List[List[Tuple[str, int, int, str]]]:
    """Pack text chunks into ML service batches honoring block and character caps."""
    batches: List[List[Tuple[str, int, int, str]]] = []
    current: List[Tuple[str, int, int, str]] = []
    current_chars = 0

    for item in chunks:
        piece_len = len(item[3])
        if current and (
            len(current) >= max_blocks or (current_chars + piece_len) > max_total_chars
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(item)
        current_chars += piece_len

    if current:
        batches.append(current)
    return batches


def _matches_rejected_spec(
    *,
    spec: RejectedRegionSpec,
    raw_digest: str,
    norm_digest: str,
    canonical_group: str,
    context_digest: str,
    page_content_digest: str,
) -> bool:
    """Return True iff the detected span matches a user-rejected span on unchanged content."""
    if spec.text_sha256 not in (raw_digest, norm_digest):
        return False
    if spec.canonical_group is not None and spec.canonical_group.upper() != canonical_group.upper():
        return False
    if spec.page_content_sha256 is not None and spec.page_content_sha256 != page_content_digest:
        return False
    if spec.context_sha256 is not None and spec.context_sha256 != context_digest:
        return False
    return True


def verify_pii_rescan(
    extracted_pages: Sequence[ExtractedPageText],
    *,
    ml_client: Optional[_DetectBlocksClient],
    rejected_regions: Optional[Sequence[RejectedRegionSpec]] = None,
    expected_page_count: Optional[int] = None,
    extraction_error: Optional[str] = None,
    lang_hint: LangHint = "auto",
    request_id: Optional[str] = None,
    on_heartbeat: Optional[Callable[[], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> CheckResult:
    """Step 2 (parent worker): rescan residual page text via MlServiceClient.detect_blocks().

    Security invariants:
    - Strictly fail-closed (INCONCLUSIVE) on text extraction error, empty/incomplete page
      coverage, missing ml_client, ML outage/auth/validation errors, cancellation/tombstone,
      or degraded regex-only ML inference (never allows degraded fallback to PASS).
    - Invokes optional ``is_cancelled`` and ``on_heartbeat`` callbacks before every ML batch
      so ``export_stage.py`` can renew its 120s worker lease and abort early on tombstone
      without leaking or swallowing caller lease/tombstone exceptions.
    - Suppresses spans explicitly marked REJECTED via strict 1-to-1 matching (one
      ``RejectedRegionSpec`` suppresses at most one occurrence, anchored either by
      ``context_sha256``/``page_content_sha256`` or by LOCKED ``region_id`` +
      ``canonical_group`` for pages containing both ``ACCEPTED`` and ``REJECTED`` regions).
    - Returns FAIL (blocking export while preserving LOCKED review state) on any
      unapproved residual PII outside redacted regions, even when a batch is partial/degraded.
    - Zero raw PII text in findings or metadata (stores only sha256_text, counts, labels).
    """
    if extraction_error is not None:
        safe_err = _sanitize_error_code(extraction_error)
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER06,
                    category="TEXT_EXTRACTION_ERROR",
                    object_path="Document",
                    detail=(
                        f"Residual text extraction failed before VER-06 rescan ({safe_err})."
                    ),
                )
            ],
            metadata={
                "error_type": safe_err,
                "pages_scanned": 0,
                "ml_calls": 0,
                "suppressed_rejected_count": 0,
                "keep_review_locked": True,
            },
        )

    if ml_client is None:
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER06,
                    category="ML_CLIENT_MISSING",
                    object_path="Document",
                    detail=(
                        "MlServiceClient is required for VER-06 PII rescan; "
                        "failing closed without regex fallback."
                    ),
                )
            ],
            metadata={
                "pages_scanned": len(extracted_pages),
                "ml_calls": 0,
                "suppressed_rejected_count": 0,
                "keep_review_locked": True,
            },
        )

    if not extracted_pages:
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER06,
                    category="EMPTY_EXTRACTED_PAGES",
                    object_path="Document",
                    detail=(
                        "No extracted pages were supplied for VER-06 rescan; failing closed."
                    ),
                )
            ],
            metadata={
                "pages_scanned": 0,
                "ml_calls": 0,
                "suppressed_rejected_count": 0,
                "keep_review_locked": True,
            },
        )

    page_text_map: Dict[int, str] = {}
    page_digest_map: Dict[int, str] = {}
    for page in extracted_pages:
        if page.page_number in page_text_map:
            return CheckResult(
                check_code=CHECK_CODE_VER06,
                status="INCONCLUSIVE",
                leak_count=0,
                findings=[
                    VerificationFinding(
                        check_code=CHECK_CODE_VER06,
                        category="INVALID_EXTRACTED_PAGES",
                        page_number=page.page_number,
                        object_path=f"Page[{page.page_number}]",
                        detail=(
                            f"Duplicate extracted page payload for page {page.page_number}."
                        ),
                    )
                ],
                metadata={
                    "pages_scanned": len(extracted_pages),
                    "ml_calls": 0,
                    "suppressed_rejected_count": 0,
                    "keep_review_locked": True,
                },
            )
        page_text_map[page.page_number] = page.text
        page_digest_map[page.page_number] = sha256_text(page.text)

    required_count = (
        expected_page_count if expected_page_count is not None else len(page_text_map)
    )
    if required_count < 1 or set(page_text_map.keys()) != set(range(1, required_count + 1)):
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER06,
                    category="INCOMPLETE_EXTRACTED_PAGES",
                    object_path="Document",
                    detail=(
                        f"Extracted page coverage ({len(page_text_map)} page(s)) does not "
                        f"match contiguous 1..{max(1, required_count)} page contract."
                    ),
                )
            ],
            metadata={
                "pages_scanned": len(page_text_map),
                "expected_page_count": expected_page_count,
                "ml_calls": 0,
                "suppressed_rejected_count": 0,
                "keep_review_locked": True,
            },
        )

    chunks = _chunk_page_texts(extracted_pages)
    if not chunks:
        if is_cancelled is not None and is_cancelled():
            return CheckResult(
                check_code=CHECK_CODE_VER06,
                status="INCONCLUSIVE",
                leak_count=0,
                findings=[
                    VerificationFinding(
                        check_code=CHECK_CODE_VER06,
                        category="VER06_CANCELLED",
                        object_path="Document",
                        detail=(
                            "VER-06 PII rescan stopped early due to cancellation or "
                            "document tombstone before completing verification."
                        ),
                    )
                ],
                metadata={
                    "pages_scanned": len(extracted_pages),
                    "blocks_submitted": 0,
                    "ml_calls": 0,
                    "ml_degraded": False,
                    "suppressed_rejected_count": 0,
                    "keep_review_locked": True,
                    "cancelled": True,
                },
            )
        return CheckResult(
            check_code=CHECK_CODE_VER06,
            status="PASS",
            leak_count=0,
            findings=[],
            metadata={
                "pages_scanned": len(extracted_pages),
                "blocks_submitted": 0,
                "ml_calls": 0,
                "ml_degraded": False,
                "suppressed_rejected_count": 0,
                "keep_review_locked": False,
            },
        )

    rejected_by_page: Dict[int, List[RejectedRegionSpec]] = defaultdict(list)
    seen_rejected_ids: set[Tuple[int, str]] = set()
    for spec in rejected_regions or ():
        if spec.region_id is not None:
            id_key = (spec.page_number, spec.region_id)
            if id_key in seen_rejected_ids:
                continue
            seen_rejected_ids.add(id_key)
        rejected_by_page[spec.page_number].append(spec)
    consumed_rejected: Dict[int, set[int]] = defaultdict(set)

    batches = _batch_chunks(chunks)
    hard_findings: List[VerificationFinding] = []
    inconclusive_findings: List[VerificationFinding] = []
    seen_spans: set[Tuple[int, int, int, str]] = set()
    suppressed_count = 0
    ml_calls = 0
    ml_degraded = False
    cancelled = False
    model_version: Optional[str] = None
    error_type: Optional[str] = None

    for batch_idx, batch in enumerate(batches):
        if is_cancelled is not None and is_cancelled():
            cancelled = True
            inconclusive_findings.append(
                VerificationFinding(
                    check_code=CHECK_CODE_VER06,
                    category="VER06_CANCELLED",
                    object_path="Document",
                    detail=(
                        "VER-06 PII rescan stopped early due to cancellation or "
                        "document tombstone before completing all ML batches."
                    ),
                )
            )
            break
        if on_heartbeat is not None:
            on_heartbeat()

        block_inputs = [
            DetectBlockInput(block_id=block_id, text=piece, lang_hint=lang_hint)
            for block_id, _, _, piece in batch
        ]
        chunk_lookup = {
            block_id: (page_no, offset, piece) for block_id, page_no, offset, piece in batch
        }
        batch_request_id = (
            f"{request_id}-b{batch_idx}"
            if request_id is not None and len(batches) > 1
            else request_id
        )

        try:
            response = ml_client.detect_blocks(block_inputs, request_id=batch_request_id)
            ml_calls += 1
        except Exception as exc:
            error_type = _sanitize_error_code(type(exc).__name__)
            inconclusive_findings.append(
                VerificationFinding(
                    check_code=CHECK_CODE_VER06,
                    category="ML_SERVICE_UNAVAILABLE",
                    object_path="MLService/v1/detect",
                    detail=(
                        f"ML service call failed during VER-06 rescan ({error_type}); "
                        "failing closed."
                    ),
                )
            )
            break

        model_version = response.model_version
        if response.degraded:
            ml_degraded = True
            inconclusive_findings.append(
                VerificationFinding(
                    check_code=CHECK_CODE_VER06,
                    category="ML_SERVICE_DEGRADED",
                    object_path="MLService/v1/detect",
                    detail=(
                        "ML service ran in degraded mode during VER-06 rescan; "
                        "failing closed to prevent neural NER blind spots."
                    ),
                )
            )

        returned_ids = {result.block_id for result in response.results}
        missing_ids = [bid for bid in chunk_lookup if bid not in returned_ids]
        if missing_ids:
            inconclusive_findings.append(
                VerificationFinding(
                    check_code=CHECK_CODE_VER06,
                    category="ML_INCOMPLETE_RESPONSE",
                    object_path="MLService/v1/detect",
                    detail=(
                        f"ML service omitted {len(missing_ids)} submitted block(s) "
                        "during VER-06 rescan."
                    ),
                )
            )

        # Always inspect every returned block even on partial/degraded responses so
        # confirmed PII leaks (FAIL) take precedence over INCONCLUSIVE.
        for block_result in response.results:
            chunk_meta = chunk_lookup.get(block_result.block_id)
            if chunk_meta is None:
                continue
            page_no, base_offset, chunk_text = chunk_meta
            full_page_text = page_text_map[page_no]
            page_digest = page_digest_map[page_no]
            page_rejected = rejected_by_page.get(page_no, ())
            page_consumed = consumed_rejected[page_no]

            for span in block_result.spans:
                if span.start < 0 or span.end > len(chunk_text) or span.end <= span.start:
                    inconclusive_findings.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER06,
                            category="INVALID_ML_SPAN_OFFSETS",
                            page_number=page_no,
                            object_path=f"Page[{page_no}]/Text",
                            detail=(
                                f"ML service returned out-of-bounds span offsets on page {page_no}."
                            ),
                        )
                    )
                    continue

                abs_start = base_offset + span.start
                abs_end = base_offset + span.end
                dedup_key = (page_no, abs_start, abs_end, span.canonical_group.upper())
                if dedup_key in seen_spans:
                    continue
                seen_spans.add(dedup_key)

                # Inspect raw span strictly in memory to hash/suppress; never retain or log.
                raw_span = chunk_text[span.start : span.end]
                if not raw_span or raw_span.isspace():
                    continue

                raw_digest = sha256_text(raw_span)
                norm_digest = sha256_text(normalize_span_text(raw_span))
                ctx_digest = compute_rejected_context_sha256(full_page_text, abs_start, abs_end)

                matched_idx: Optional[int] = None
                for rej_idx, spec in enumerate(page_rejected):
                    if rej_idx in page_consumed:
                        continue
                    if _matches_rejected_spec(
                        spec=spec,
                        raw_digest=raw_digest,
                        norm_digest=norm_digest,
                        canonical_group=span.canonical_group,
                        context_digest=ctx_digest,
                        page_content_digest=page_digest,
                    ):
                        matched_idx = rej_idx
                        break

                if matched_idx is not None:
                    page_consumed.add(matched_idx)
                    suppressed_count += 1
                    continue

                hard_findings.append(
                    VerificationFinding(
                        check_code=CHECK_CODE_VER06,
                        category="UNREDACTED_PII_OUTSIDE_TARGETS",
                        page_number=page_no,
                        object_path=f"Page[{page_no}]/Text[{abs_start}:{abs_end}]",
                        char_count=len(raw_span),
                        text_sha256=raw_digest,
                        detail=(
                            f"Detected unapproved {span.canonical_group} ({span.raw_label}) "
                            f"span outside redacted regions (score={span.score:.2f})."
                        ),
                    )
                )

    findings = hard_findings + inconclusive_findings
    status: VerificationStatus
    if hard_findings:
        status = "FAIL"
        leak_count = len(hard_findings)
    elif inconclusive_findings:
        status = "INCONCLUSIVE"
        leak_count = 0
    else:
        status = "PASS"
        leak_count = 0

    metadata: Dict[str, Any] = {
        "pages_scanned": len(extracted_pages),
        "blocks_submitted": len(chunks),
        "ml_calls": ml_calls,
        "ml_degraded": ml_degraded,
        "suppressed_rejected_count": suppressed_count,
        "keep_review_locked": status != "PASS",
    }
    if model_version is not None:
        metadata["model_version"] = model_version
    if error_type is not None:
        metadata["error_type"] = error_type
    if cancelled:
        metadata["cancelled"] = True

    return CheckResult(
        check_code=CHECK_CODE_VER06,
        status=status,
        leak_count=leak_count,
        findings=findings,
        metadata=metadata,
    )


def verify_pdf_pii_rescan(
    pdf_path: Union[str, Path],
    *,
    ml_client: Optional[_DetectBlocksClient],
    rejected_regions: Optional[Sequence[RejectedRegionSpec]] = None,
    expected_page_count: Optional[int] = None,
    lang_hint: LangHint = "auto",
    request_id: Optional[str] = None,
    on_heartbeat: Optional[Callable[[], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> CheckResult:
    """Convenience wrapper executing Step 1 extraction + Step 2 ML rescan in one call."""
    pages, extraction_error = extract_residual_page_texts(pdf_path)
    return verify_pii_rescan(
        pages,
        ml_client=ml_client,
        rejected_regions=rejected_regions,
        expected_page_count=expected_page_count,
        extraction_error=extraction_error,
        lang_hint=lang_hint,
        request_id=request_id,
        on_heartbeat=on_heartbeat,
        is_cancelled=is_cancelled,
    )


__all__ = [
    "CHECK_CODE_VER06",
    "compute_rejected_context_sha256",
    "extract_residual_page_texts",
    "normalize_span_text",
    "verify_pdf_pii_rescan",
    "verify_pii_rescan",
]
