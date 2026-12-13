"""Fail-closed verification orchestrator running VER-01 and VER-03 checks."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence, Union

from app.verification.models import (
    VERIFIER_VERSION,
    RedactionTarget,
    VerificationSummary,
    combine_statuses,
)
from app.verification.structure_check import verify_pdf_structure
from app.verification.text_check import verify_text_redaction


def run_verification(
    pdf_path: Union[str, Path],
    targets: Sequence[RedactionTarget],
    *,
    qpdf_binary: str = "qpdf",
    qpdf_timeout_seconds: float = 30.0,
    bbox_tolerance_pt: float = 0.5,
    max_walk_depth: int = 32,
    verifier_version: str = VERIFIER_VERSION,
) -> VerificationSummary:
    """Execute independent VER-01 and VER-03 checks and aggregate fail-closed."""
    ver01_result = verify_text_redaction(
        pdf_path,
        targets,
        bbox_tolerance_pt=bbox_tolerance_pt,
    )
    ver03_result = verify_pdf_structure(
        pdf_path,
        qpdf_binary=qpdf_binary,
        qpdf_timeout_seconds=qpdf_timeout_seconds,
        max_walk_depth=max_walk_depth,
    )

    checks = {
        ver01_result.check_code: ver01_result,
        ver03_result.check_code: ver03_result,
    }
    overall_status = combine_statuses(check.status for check in checks.values())
    return VerificationSummary(
        overall_status=overall_status,
        checks=checks,
        verifier_version=verifier_version,
    )


__all__ = ["run_verification"]
