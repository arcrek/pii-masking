"""Independent zero-shared-code PDF verification engine (VER-01, VER-03)."""

from app.verification.models import (
    CANONICAL_UUID_RE,
    VERIFIER_VERSION,
    CheckResult,
    RedactionTarget,
    VerificationFinding,
    VerificationStatus,
    VerificationSummary,
    combine_statuses,
    sanitize_region_id,
    sha256_text,
)
from app.verification.runner import run_verification
from app.verification.structure_check import CHECK_CODE_VER03, verify_pdf_structure
from app.verification.text_check import CHECK_CODE_VER01, verify_text_redaction

__all__ = [
    "VERIFIER_VERSION",
    "CANONICAL_UUID_RE",
    "CHECK_CODE_VER01",
    "CHECK_CODE_VER03",
    "VerificationStatus",
    "RedactionTarget",
    "VerificationFinding",
    "CheckResult",
    "VerificationSummary",
    "combine_statuses",
    "sanitize_region_id",
    "sha256_text",
    "verify_text_redaction",
    "verify_pdf_structure",
    "run_verification",
]
