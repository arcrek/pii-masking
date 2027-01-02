"""Independent zero-shared-code PDF verification engine (VER-01..VER-06)."""

from app.verification.image_check import CHECK_CODE_VER02, verify_image_redaction
from app.verification.integrity_check import (
    CHECK_CODE_VER04,
    extract_expected_page_specs,
    verify_page_integrity,
)
from app.verification.models import (
    CANONICAL_UUID_RE,
    VERIFIER_VERSION,
    CheckResult,
    ExpectedPageSpec,
    ExtractedPageText,
    RedactionTarget,
    RejectedRegionSpec,
    VerificationFinding,
    VerificationStatus,
    VerificationSummary,
    combine_statuses,
    sanitize_region_id,
    sha256_text,
)
from app.verification.pii_rescan import (
    CHECK_CODE_VER06,
    compute_rejected_context_sha256,
    extract_residual_page_texts,
    normalize_span_text,
    verify_pdf_pii_rescan,
    verify_pii_rescan,
)
from app.verification.runner import run_verification
from app.verification.structure_check import CHECK_CODE_VER03, verify_pdf_structure
from app.verification.text_check import CHECK_CODE_VER01, verify_text_redaction

__all__ = [
    "VERIFIER_VERSION",
    "CANONICAL_UUID_RE",
    "CHECK_CODE_VER01",
    "CHECK_CODE_VER02",
    "CHECK_CODE_VER03",
    "CHECK_CODE_VER04",
    "CHECK_CODE_VER06",
    "VerificationStatus",
    "RedactionTarget",
    "ExpectedPageSpec",
    "RejectedRegionSpec",
    "ExtractedPageText",
    "VerificationFinding",
    "CheckResult",
    "VerificationSummary",
    "combine_statuses",
    "sanitize_region_id",
    "sha256_text",
    "verify_text_redaction",
    "verify_image_redaction",
    "verify_pdf_structure",
    "extract_expected_page_specs",
    "verify_page_integrity",
    "compute_rejected_context_sha256",
    "extract_residual_page_texts",
    "normalize_span_text",
    "verify_pii_rescan",
    "verify_pdf_pii_rescan",
    "run_verification",
]
