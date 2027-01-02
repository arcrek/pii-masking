"""VER-05: Fail-closed verification orchestrator running VER-01..VER-06 checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Union

from app.contracts.ml_service import LangHint
from app.verification.image_check import CHECK_CODE_VER02, verify_image_redaction
from app.verification.integrity_check import CHECK_CODE_VER04, verify_page_integrity
from app.verification.models import (
    VERIFIER_VERSION,
    CheckResult,
    ExpectedPageSpec,
    ExtractedPageText,
    RedactionTarget,
    RejectedRegionSpec,
    VerificationFinding,
    VerificationSummary,
    combine_statuses,
)
from app.verification.pii_rescan import (
    CHECK_CODE_VER06,
    extract_residual_page_texts,
    verify_pii_rescan,
)
from app.verification.structure_check import verify_pdf_structure
from app.verification.text_check import verify_text_redaction


def run_verification(
    pdf_path: Union[str, Path],
    targets: Sequence[RedactionTarget],
    *,
    expected_page_boxes: Optional[Sequence[ExpectedPageSpec]] = None,
    ml_client: Optional[Any] = None,
    rejected_regions: Optional[Sequence[RejectedRegionSpec]] = None,
    extracted_pages: Optional[Sequence[ExtractedPageText]] = None,
    extraction_error: Optional[str] = None,
    require_full_suite: bool = False,
    run_image_check: bool = True,
    run_rendered_ocr: bool = True,
    qpdf_binary: str = "qpdf",
    qpdf_timeout_seconds: float = 30.0,
    pdftoppm_binary: str = "pdftoppm",
    tesseract_binary: str = "tesseract",
    tesseract_lang: str = "vie+eng",
    render_dpi: int = 150,
    bbox_tolerance_pt: float = 0.5,
    dimension_tolerance_pt: float = 1.5,
    max_walk_depth: int = 32,
    lang_hint: LangHint = "auto",
    request_id: Optional[str] = None,
    on_heartbeat: Optional[Callable[[], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    verifier_version: str = VERIFIER_VERSION,
) -> VerificationSummary:
    """Execute independent verification checks and aggregate fail-closed.

    Check execution rules:
    - Always runs VER-01 (text) and VER-03 (structure), plus VER-02 (image/raster/OCR)
      when ``run_image_check=True``.
    - Runs VER-04 (page geometry integrity) whenever ``expected_page_boxes`` is supplied,
      or fails closed with INCONCLUSIVE when ``require_full_suite=True`` and omitted.
    - Runs VER-06 (outside-target PII rescan) whenever ``ml_client`` is supplied,
      or fails closed with INCONCLUSIVE when ``require_full_suite=True`` and omitted.
    """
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

    checks: Dict[str, CheckResult] = {
        ver01_result.check_code: ver01_result,
    }

    if run_image_check or require_full_suite:
        ver02_result = verify_image_redaction(
            pdf_path,
            targets,
            pdftoppm_binary=pdftoppm_binary,
            tesseract_binary=tesseract_binary,
            tesseract_lang=tesseract_lang,
            render_dpi=render_dpi,
            run_rendered_ocr=run_rendered_ocr or require_full_suite,
        )
        checks[CHECK_CODE_VER02] = ver02_result

    checks[ver03_result.check_code] = ver03_result

    if expected_page_boxes is not None:
        checks[CHECK_CODE_VER04] = verify_page_integrity(
            pdf_path,
            expected_page_boxes,
            dimension_tolerance_pt=dimension_tolerance_pt,
        )
    elif require_full_suite:
        checks[CHECK_CODE_VER04] = CheckResult(
            check_code=CHECK_CODE_VER04,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER04,
                    category="MISSING_EXPECTED_PAGES",
                    object_path="Document",
                    detail=(
                        "require_full_suite=True requires expected_page_boxes for VER-04; "
                        "failing closed."
                    ),
                )
            ],
            metadata={"require_full_suite": True},
        )

    if ml_client is not None or require_full_suite:
        if extracted_pages is None and extraction_error is None:
            resolved_pages, resolved_error = extract_residual_page_texts(pdf_path)
        else:
            resolved_pages = list(extracted_pages or ())
            resolved_error = extraction_error
        expected_count: Optional[int] = None
        if expected_page_boxes is not None:
            expected_count = len(expected_page_boxes)
        elif isinstance(ver01_result.metadata.get("pages_total"), int) and ver01_result.metadata["pages_total"] > 0:
            expected_count = int(ver01_result.metadata["pages_total"])
        checks[CHECK_CODE_VER06] = verify_pii_rescan(
            resolved_pages,
            ml_client=ml_client,
            rejected_regions=rejected_regions,
            expected_page_count=expected_count,
            extraction_error=resolved_error,
            lang_hint=lang_hint,
            request_id=request_id,
            on_heartbeat=on_heartbeat,
            is_cancelled=is_cancelled,
        )

    overall_status = combine_statuses(check.status for check in checks.values())
    return VerificationSummary(
        overall_status=overall_status,
        checks=checks,
        verifier_version=verifier_version,
    )


__all__ = ["run_verification"]
