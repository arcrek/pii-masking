"""Tests for independent zero-PyMuPDF verification checks VER-01 & VER-03."""

from __future__ import annotations

import ast
import io
import json
import logging
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from pydantic import ValidationError

from app.contracts.api import VerificationReportResponse
from app.contracts.geometry import VisualRect
from app.verification import (
    VERIFIER_VERSION,
    RedactionTarget,
    VerificationFinding,
    combine_statuses,
    run_verification,
    sanitize_region_id,
    sha256_text,
    verify_pdf_structure,
    verify_text_redaction,
)
from tests.helpers.adversarial_pdf_factory import (
    DEFAULT_TARGET_VISUAL_RECT,
    create_clean_pdf,
    create_clean_pdf_with_alt_font_text_and_comment,
    create_clean_pdf_with_indirect_length_stream_eof,
    create_clean_pdf_with_js_font_name,
    create_clean_pdf_with_long_numeric_sequence,
    create_clean_pdf_with_multidigit_indirect_length_stream_eof,
    create_clean_pdf_with_stream_eof,
    create_fake_overlay_pdf,
    create_identical_text_outside_target_pdf,
    create_incremental_ff_nul_eof,
    create_incremental_leading_spaces_eof,
    create_incremental_update_pdf,
    create_invisible_3tr_pdf,
    create_malformed_operand_log_pdf,
    create_missing_terminal_eof_with_stream_eof,
    create_multipage_leak_then_bad_userunit_pdf,
    create_rotated_cropbox_pdf,
    create_same_page_direct_props_collision_pdf,
    create_shared_form_page_order_pdf,
    create_shared_indirect_xobject_map_page_order_pdf,
    create_user_unit_3tr_pdf,
    create_ver03_adversarial_pdf,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
VERIFICATION_PKG_DIR = REPO_ROOT / "app" / "verification"
FORBIDDEN_MODULES = ("fitz", "pymupdf")
DYNAMIC_IMPORT_TARGETS = frozenset(
    {
        "__import__",
        "builtins.__import__",
        "importlib.__import__",
        "importlib.import_module",
        "importlib.util.find_spec",
    }
)


def _is_forbidden_module_name(name: str) -> bool:
    lowered = name.strip().lower()
    return any(
        lowered == forbidden or lowered.startswith(f"{forbidden}.")
        for forbidden in FORBIDDEN_MODULES
    )


def _extract_call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _extract_call_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _resolve_aliased_callee(callee: str, alias_map: dict[str, str]) -> str:
    if not callee:
        return ""
    if callee in alias_map:
        return alias_map[callee]
    parts = callee.split(".")
    if parts[0] in alias_map:
        return ".".join([alias_map[parts[0]], *parts[1:]])
    return callee


def _collect_string_constants(node: ast.AST) -> list[str]:
    strings: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            strings.append(child.value)
    return strings


def _scan_source_for_forbidden_imports(source: str, filename: str) -> list[str]:
    """Scan Python source AST for static, aliased, or keyword dynamic fitz/pymupdf imports."""
    tree = ast.parse(source, filename=filename)
    violations: list[str] = []
    alias_map: dict[str, str] = {}

    # First pass: collect module & symbol import aliases across the file.
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound_name = alias.asname or alias.name.split(".")[0]
                alias_map[bound_name] = alias.name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                bound_name = alias.asname or alias.name
                alias_map[bound_name] = f"{mod}.{alias.name}" if mod else alias.name

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden_module_name(alias.name):
                    violations.append(f"{filename}:{node.lineno} import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if _is_forbidden_module_name(mod):
                violations.append(f"{filename}:{node.lineno} from {mod} import ...")
            for alias in node.names:
                if _is_forbidden_module_name(alias.name):
                    violations.append(f"{filename}:{node.lineno} import {alias.name}")
        elif isinstance(node, ast.Call):
            raw_callee = _extract_call_name(node.func)
            resolved_callee = _resolve_aliased_callee(raw_callee, alias_map)
            is_dynamic_import = (
                resolved_callee in DYNAMIC_IMPORT_TARGETS
                or resolved_callee.endswith(".import_module")
                or resolved_callee.endswith(".find_spec")
                or raw_callee in ("__import__", "import_module", "find_spec")
            )
            if is_dynamic_import:
                for literal in _collect_string_constants(node):
                    if _is_forbidden_module_name(literal):
                        violations.append(
                            f"{filename}:{node.lineno} dynamic import {resolved_callee}({literal!r})"
                        )
                # Inspect positional and keyword args (e.g. name=..., package=...).
                if node.args and not isinstance(node.args[0], ast.Constant):
                    violations.append(
                        f"{filename}:{node.lineno} non-constant dynamic import {resolved_callee}(...)"
                    )
                for kw in node.keywords:
                    if kw.arg in ("name", "package", None):
                        if not isinstance(kw.value, ast.Constant):
                            violations.append(
                                f"{filename}:{node.lineno} non-constant keyword import "
                                f"{resolved_callee}({kw.arg}=...)"
                            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _is_forbidden_module_name(node.value):
                violations.append(
                    f"{filename}:{node.lineno} forbidden module string {node.value!r}"
                )

    return violations


class TestZeroPyMuPDFIsolation:
    """Strict AST + dynamic-import + meta_path runtime guard ensuring zero PyMuPDF/fitz usage."""

    def test_ast_and_dynamic_import_guard_zero_fitz_or_pymupdf(self) -> None:
        py_files = sorted(VERIFICATION_PKG_DIR.rglob("*.py"))
        assert py_files, "Expected Python modules under app/verification/"

        violations: list[str] = []
        for py_file in py_files:
            rel = str(py_file.relative_to(REPO_ROOT))
            source = py_file.read_text(encoding="utf-8")
            violations.extend(_scan_source_for_forbidden_imports(source, rel))

        assert violations == [], f"Forbidden PyMuPDF/fitz references found: {violations}"

    def test_ast_guard_detects_aliased_and_keyword_dynamic_imports(self) -> None:
        samples = [
            "import importlib as il\nil.import_module('fitz')\n",
            "from importlib import import_module as im\nim(name='pymupdf')\n",
            "from importlib import import_module as im\nmod = 'x'\nim(name=mod)\n",
            "from builtins import __import__ as bi\nbi(name='fitz')\n",
            "import importlib.util as ilu\nilu.find_spec(name='pymupdf.table')\n",
        ]
        for idx, sample in enumerate(samples):
            found = _scan_source_for_forbidden_imports(sample, f"synthetic_{idx}.py")
            assert found, f"AST guard missed aliased/keyword dynamic import sample #{idx}"

    def test_runtime_meta_path_blocker_during_full_verification_execution(
        self, tmp_path: Path
    ) -> None:
        clean = create_clean_pdf(tmp_path / "clean_runtime.pdf")
        leaky = create_fake_overlay_pdf(tmp_path / "leaky_runtime.pdf")
        dirty = create_ver03_adversarial_pdf(
            tmp_path / "dirty_runtime.pdf", "inline_actualtext_page"
        )

        probe = f"""
import sys
from pathlib import Path

class _BlockingPyMuPDFFinder:
    def __init__(self):
        self.attempted_imports = []

    def find_spec(self, fullname, path=None, target=None):
        low = fullname.lower()
        if low in ("fitz", "pymupdf") or low.startswith(("fitz.", "pymupdf.")):
            self.attempted_imports.append(fullname)
            raise AssertionError(f"Forbidden runtime import attempted: {{fullname}}")
        return None

blocker = _BlockingPyMuPDFFinder()
sys.meta_path.insert(0, blocker)

from app.contracts.geometry import VisualRect
from app.verification import (
    RedactionTarget,
    run_verification,
    verify_pdf_structure,
    verify_text_redaction,
)

target = [RedactionTarget(region_id="550e8400-e29b-41d4-a716-446655440000", page_number=1, rect=VisualRect(72.0, 180.0, 340.0, 210.0))]

r_clean = run_verification(Path({str(clean.path)!r}), target)
assert r_clean.overall_status == "PASS", r_clean

r_leak = verify_text_redaction(Path({str(leaky.path)!r}), target)
assert r_leak.status == "FAIL", r_leak

r_dirty = verify_pdf_structure(Path({str(dirty.path)!r}))
assert r_dirty.status == "FAIL", r_dirty

r_dirty_run = run_verification(Path({str(dirty.path)!r}), target)
assert r_dirty_run.overall_status == "FAIL", r_dirty_run

assert blocker.attempted_imports == [], f"Unexpected import attempts: {{blocker.attempted_imports}}"
assert "fitz" not in sys.modules, "fitz loaded into sys.modules"
assert "pymupdf" not in sys.modules, "pymupdf loaded into sys.modules"
"""
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Runtime meta_path isolation failed:\n{proc.stderr}"


class TestVer01TextCheck:
    """VER-01 pdfplumber text leakage checks, /UserUnit scaling, and validation tests."""

    def test_clean_pdf_passes(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "clean.pdf")
        result = verify_text_redaction(fixture.path, fixture.targets)

        assert result.check_code == "VER-01"
        assert result.status == "PASS"
        assert result.leak_count == 0
        assert result.findings == []
        assert result.metadata["pages_checked"] == 1
        assert result.metadata["regions_checked"] == 1

    def test_fake_overlay_fails_without_leaking_raw_text(self, tmp_path: Path) -> None:
        fixture = create_fake_overlay_pdf(tmp_path / "fake_overlay.pdf")
        result = verify_text_redaction(fixture.path, fixture.targets)

        assert result.status == "FAIL"
        assert result.leak_count == 1
        assert len(result.findings) == 1
        finding = result.findings[0]
        assert finding.check_code == "VER-01"
        assert finding.category == "TEXT_LEAK_IN_REDACTED_REGION"
        assert finding.page_number == 1
        assert finding.region_id == sanitize_region_id("reg-fake-overlay-1")
        assert finding.char_count == len(fixture.sentinel_tokens[0])
        assert finding.text_sha256 == sha256_text(fixture.sentinel_tokens[0])

        serialized = json.dumps(result.to_dict())
        for token in fixture.sentinel_tokens:
            assert token not in serialized

    def test_invisible_3tr_text_is_caught_without_leaking_plaintext(self, tmp_path: Path) -> None:
        fixture = create_invisible_3tr_pdf(tmp_path / "invisible_3tr.pdf")
        result = verify_text_redaction(fixture.path, fixture.targets)

        assert result.status == "FAIL"
        assert result.leak_count == 1
        finding = result.findings[0]
        assert finding.category == "TEXT_LEAK_IN_REDACTED_REGION"
        assert finding.region_id == sanitize_region_id("reg-invis-3tr-1")
        assert finding.char_count == len(fixture.sentinel_tokens[0])
        assert finding.text_sha256 == sha256_text(fixture.sentinel_tokens[0])

        serialized = json.dumps(result.to_dict())
        for token in fixture.sentinel_tokens:
            assert token not in serialized

    def test_identical_text_outside_redacted_region_does_not_false_positive(
        self, tmp_path: Path
    ) -> None:
        fixture = create_identical_text_outside_target_pdf(tmp_path / "outside_only.pdf")
        result = verify_text_redaction(fixture.path, fixture.targets)

        assert result.status == "PASS"
        assert result.leak_count == 0
        assert result.findings == []

    @pytest.mark.parametrize("rotation", [0, 90, 180, 270])
    def test_rotated_nonzero_cropbox_leak_caught_and_clean_passes(
        self, tmp_path: Path, rotation: int
    ) -> None:
        leaky = create_rotated_cropbox_pdf(
            tmp_path / f"rot_{rotation}_leak.pdf",
            rotation=rotation,
            include_leak=True,
        )
        leak_result = verify_text_redaction(leaky.path, leaky.targets)
        assert leak_result.status == "FAIL", f"Expected leak catch at rotation={rotation}"
        assert leak_result.leak_count == 1
        assert leak_result.findings[0].category == "TEXT_LEAK_IN_REDACTED_REGION"
        assert leak_result.findings[0].text_sha256 == sha256_text(leaky.sentinel_tokens[0])
        serialized = json.dumps(leak_result.to_dict())
        assert leaky.sentinel_tokens[0] not in serialized

        clean = create_rotated_cropbox_pdf(
            tmp_path / f"rot_{rotation}_clean.pdf",
            rotation=rotation,
            include_leak=False,
        )
        clean_result = verify_text_redaction(clean.path, clean.targets)
        assert clean_result.status == "PASS", f"Unexpected false positive at rotation={rotation}"
        assert clean_result.leak_count == 0

    @pytest.mark.parametrize("rotation", [0, 90, 180, 270])
    def test_user_unit_2_3tr_invisible_text_caught_and_clean_passes(
        self, tmp_path: Path, rotation: int
    ) -> None:
        leaky = create_user_unit_3tr_pdf(
            tmp_path / f"uu2_rot_{rotation}_leak.pdf",
            user_unit=2.0,
            rotation=rotation,
            include_leak=True,
        )
        leak_result = verify_text_redaction(leaky.path, leaky.targets)
        assert leak_result.status == "FAIL", f"Expected /UserUnit 2 catch at rotation={rotation}"
        assert leak_result.leak_count == 1
        assert leak_result.findings[0].category == "TEXT_LEAK_IN_REDACTED_REGION"
        assert leak_result.findings[0].text_sha256 == sha256_text(leaky.sentinel_tokens[0])
        assert leaky.sentinel_tokens[0] not in json.dumps(leak_result.to_dict())

        clean = create_user_unit_3tr_pdf(
            tmp_path / f"uu2_rot_{rotation}_clean.pdf",
            user_unit=2.0,
            rotation=rotation,
            include_leak=False,
        )
        clean_result = verify_text_redaction(clean.path, clean.targets)
        assert clean_result.status == "PASS", f"Unexpected /UserUnit 2 false positive at {rotation}"
        assert clean_result.leak_count == 0

    def test_zero_area_and_off_page_targets_rejected_fail_closed(self, tmp_path: Path) -> None:
        # Zero-area rectangles must be rejected at model construction.
        with pytest.raises(ValidationError):
            RedactionTarget(
                region_id="reg-zero-w",
                page_number=1,
                rect=VisualRect(10.0, 10.0, 10.0, 30.0),
            )
        with pytest.raises(ValidationError):
            RedactionTarget(
                region_id="reg-zero-h",
                page_number=1,
                rect=VisualRect(10.0, 20.0, 50.0, 20.0),
            )

        fixture = create_fake_overlay_pdf(tmp_path / "overlay_bounds.pdf")

        # Defense-in-depth: even if validation is bypassed via model_construct, VER-01 fails closed.
        bypassed_zero = RedactionTarget.model_construct(
            region_id="reg-bypass-zero",
            page_number=1,
            rect=VisualRect(10.0, 10.0, 10.0, 25.0),
            expected_removed_hashes=[],
        )
        zero_res = verify_text_redaction(fixture.path, [bypassed_zero])
        assert zero_res.status == "FAIL"
        assert any(f.category == "INVALID_TARGET_REGION" for f in zero_res.findings)

        # Entirely off-page target rectangle must FAIL (never silently PASS).
        off_page = RedactionTarget(
            region_id="reg-off-page",
            page_number=1,
            rect=VisualRect(900.0, 900.0, 980.0, 940.0),
        )
        off_res = verify_text_redaction(fixture.path, [off_page])
        assert off_res.status == "FAIL"
        assert any(f.category == "INVALID_TARGET_REGION" for f in off_res.findings)

        # Negative coordinates out of bounds also FAIL.
        neg_target = RedactionTarget(
            region_id="reg-neg-bounds",
            page_number=1,
            rect=VisualRect(-20.0, 10.0, 50.0, 30.0),
        )
        neg_res = verify_text_redaction(fixture.path, [neg_target])
        assert neg_res.status == "FAIL"
        assert any(f.category == "INVALID_TARGET_REGION" for f in neg_res.findings)

        # Off-page rectangle sitting within 1e-3 epsilon of visual_width (612.0) must FAIL.
        eps_off_page = RedactionTarget(
            region_id="reg-eps-off-page",
            page_number=1,
            rect=VisualRect(612.0001, 10.0, 612.0005, 20.0),
        )
        eps_res = verify_text_redaction(fixture.path, [eps_off_page])
        assert eps_res.status == "FAIL"
        assert any(f.category == "INVALID_TARGET_REGION" for f in eps_res.findings)

    def test_first_page_hard_leak_not_downgraded_by_later_page_userunit_error(
        self, tmp_path: Path
    ) -> None:
        fixture = create_multipage_leak_then_bad_userunit_pdf(
            tmp_path / "p1_leak_p2_bad_uu.pdf"
        )
        result = verify_text_redaction(fixture.path, fixture.targets)

        assert result.status == "FAIL"
        assert result.leak_count >= 1
        categories = {f.category for f in result.findings}
        assert "TEXT_LEAK_IN_REDACTED_REGION" in categories
        assert "PAGE_PARSE_ERROR" in categories
        serialized = json.dumps(result.to_dict())
        for token in fixture.sentinel_tokens:
            assert token not in serialized

    def test_untrusted_and_pii_shaped_region_ids_hashed_only_uuids_verbatim(
        self, tmp_path: Path
    ) -> None:
        # Control characters and blank strings are rejected on RedactionTarget.
        for bad_id in ("", "   ", "bad\nid", "null\x00byte"):
            with pytest.raises(ValidationError):
                RedactionTarget(
                    region_id=bad_id,
                    page_number=1,
                    rect=DEFAULT_TARGET_VISUAL_RECT,
                )

        # Canonical UUID passes through verbatim.
        valid_uuid = "550e8400-e29b-41d4-a716-446655440000"
        uuid_finding = VerificationFinding(
            check_code="VER-01",
            category="TEXT_LEAK_IN_REDACTED_REGION",
            page_number=1,
            region_id=valid_uuid,
            detail="Residual characters detected.",
        )
        assert uuid_finding.region_id == valid_uuid

        # SSN-shaped and phone-shaped region_ids MUST be hashed and never appear in JSON.
        fixture = create_fake_overlay_pdf(tmp_path / "pii_region_id.pdf")
        ssn_id = "123-45-6789"
        phone_id = "0912-345-678"
        pii_targets = [
            RedactionTarget(
                region_id=ssn_id,
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            ),
            RedactionTarget(
                region_id=phone_id,
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            ),
        ]
        result = verify_text_redaction(fixture.path, pii_targets)
        assert result.status == "FAIL"
        assert len(result.findings) == 2
        for finding in result.findings:
            assert finding.region_id is not None
            assert finding.region_id.startswith("sha256:")
        serialized = json.dumps(result.to_dict())
        assert ssn_id not in serialized
        assert phone_id not in serialized
        assert fixture.sentinel_tokens[0] not in serialized

        # Hash-shaped caller strings MUST be hashed (NEVER passed through verbatim)
        # and distinct targets MUST NOT collide or merge into fewer findings.
        spoofed_hash_id = "sha256:1234567890123456"
        assert sanitize_region_id(spoofed_hash_id) != spoofed_hash_id
        assert sanitize_region_id(spoofed_hash_id) == f"sha256:{sha256_text(spoofed_hash_id)[:16]}"

        alpha_hash = sanitize_region_id("alpha-region")
        assert alpha_hash is not None
        three_targets = [
            RedactionTarget(
                region_id="alpha-region",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            ),
            RedactionTarget(
                region_id=alpha_hash,
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            ),
            RedactionTarget(
                region_id=spoofed_hash_id,
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            ),
        ]
        collision_res = verify_text_redaction(fixture.path, three_targets)
        assert collision_res.status == "FAIL"
        assert len(collision_res.findings) == 3
        collision_json = json.dumps(collision_res.to_dict())
        assert spoofed_hash_id not in collision_json

        # Direct VerificationFinding construction rejects raw unsanitized non-UUID strings.
        with pytest.raises(ValidationError):
            VerificationFinding(
                check_code="VER-01",
                category="TEXT_LEAK_IN_REDACTED_REGION",
                page_number=1,
                region_id="SYNTHETIC PII user@example.com",
                detail="Residual characters detected.",
            )

    def test_out_of_range_target_page_fails_closed(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "single_page.pdf")
        bad_targets = [
            RedactionTarget(
                region_id="reg-missing-page",
                page_number=5,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ]
        result = verify_text_redaction(fixture.path, bad_targets)
        assert result.status == "FAIL"
        assert any(f.category == "TARGET_PAGE_OUT_OF_RANGE" for f in result.findings)

    def test_corrupted_pdf_returns_inconclusive_fail_closed(self, tmp_path: Path) -> None:
        fixture = create_ver03_adversarial_pdf(tmp_path / "corrupted.pdf", "corrupted")
        result = verify_text_redaction(fixture.path, fixture.targets)

        assert result.status == "INCONCLUSIVE"
        assert result.findings
        assert result.findings[0].category == "PDF_PARSE_ERROR"
        serialized = json.dumps(result.to_dict())
        for token in fixture.sentinel_tokens:
            assert token not in serialized

    def test_missing_file_returns_inconclusive(self, tmp_path: Path) -> None:
        targets = [
            RedactionTarget(
                region_id="reg-1",
                page_number=1,
                rect=VisualRect(10.0, 10.0, 50.0, 30.0),
            )
        ]
        result = verify_text_redaction(tmp_path / "does_not_exist.pdf", targets)
        assert result.status == "INCONCLUSIVE"
        assert result.findings[0].category == "PDF_READ_ERROR"


class TestParserLogIsolation:
    """Ensure third-party pdfminer/pdfplumber/pikepdf logs never leak plaintext at WARNING/DEBUG."""

    @pytest.mark.parametrize("log_level", [logging.WARNING, logging.DEBUG])
    def test_parser_logs_do_not_leak_plaintext(
        self, tmp_path: Path, log_level: int
    ) -> None:
        fixture = create_malformed_operand_log_pdf(tmp_path / f"malformed_log_{log_level}.pdf")
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setLevel(log_level)

        root_logger = logging.getLogger()
        pdfminer_interp = logging.getLogger("pdfminer.pdfinterp")
        prev_root_level = root_logger.level
        prev_interp_level = pdfminer_interp.level
        root_logger.addHandler(handler)
        root_logger.setLevel(log_level)
        pdfminer_interp.setLevel(log_level)
        try:
            ver01 = verify_text_redaction(fixture.path, fixture.targets)
            ver03 = verify_pdf_structure(fixture.path)
            summary = run_verification(fixture.path, fixture.targets)
        finally:
            root_logger.removeHandler(handler)
            root_logger.setLevel(prev_root_level)
            pdfminer_interp.setLevel(prev_interp_level)

        captured = stream.getvalue()
        assert ver01.status == "FAIL"
        assert ver03.status in ("PASS", "FAIL")
        assert summary.overall_status == "FAIL"
        for marker in fixture.sentinel_tokens:
            assert marker not in captured, (
                f"Plaintext marker leaked into logs at level {log_level}: {captured!r}"
            )
            assert marker not in json.dumps(summary.to_report_details())


class TestVer03StructureCheck:
    """VER-03 pikepdf + qpdf structural, EOF, resource-name, and marked-content tests."""

    def test_clean_pdf_passes_structure_check(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "clean.pdf")
        result = verify_pdf_structure(fixture.path)

        assert result.check_code == "VER-03"
        assert result.status == "PASS"
        assert result.leak_count == 0
        assert result.findings == []
        assert result.metadata["eof_count"] == 1
        assert result.metadata["has_terminal_eof"] is True
        assert result.metadata["qpdf_exit_code"] == 0
        assert result.metadata["pages_checked"] == 1
        assert result.metadata["content_streams_checked"] >= 1

    def test_clean_pdf_with_js_and_aa_font_resource_names_passes(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf_with_js_font_name(tmp_path / "js_font_clean.pdf")
        result = verify_pdf_structure(fixture.path)

        assert result.status == "PASS", f"Unexpected failure on /JS font name: {result.findings}"
        assert result.leak_count == 0
        assert result.findings == []

    def test_clean_pdf_with_alt_font_ctrl_alt_text_and_actualtext_comment_passes(
        self, tmp_path: Path
    ) -> None:
        fixture = create_clean_pdf_with_alt_font_text_and_comment(
            tmp_path / "alt_font_comment_clean.pdf"
        )
        result = verify_pdf_structure(fixture.path)

        assert result.status == "PASS", f"Unexpected failure on clean /Alt PDF: {result.findings}"
        assert result.leak_count == 0
        assert result.findings == []

    def test_eof_edge_cases_stream_payload_missing_terminal_and_whitespace(
        self, tmp_path: Path
    ) -> None:
        # (a) Missing terminal %%EOF with %%EOF inside a stream payload must FAIL.
        missing_term = create_missing_terminal_eof_with_stream_eof(
            tmp_path / "missing_terminal_eof.pdf"
        )
        res_missing = verify_pdf_structure(missing_term.path)
        assert res_missing.status == "FAIL"
        assert res_missing.metadata["eof_count"] == 0
        assert res_missing.metadata["has_terminal_eof"] is False
        assert any(f.category == "MISSING_EOF" for f in res_missing.findings)

        # (b) Incremental update with leading spaces before first %%EOF must FAIL.
        leading_sp = create_incremental_leading_spaces_eof(
            tmp_path / "incremental_leading_spaces.pdf"
        )
        res_inc = verify_pdf_structure(leading_sp.path)
        assert res_inc.status == "FAIL"
        assert res_inc.metadata["eof_count"] == 2
        assert any(f.category == "INCREMENTAL_UPDATE_EOF" for f in res_inc.findings)

        # (c) Incremental update with form-feed (\x0c) & NUL (\x00) padding must FAIL.
        ff_nul = create_incremental_ff_nul_eof(tmp_path / "incremental_ff_nul.pdf")
        res_ff = verify_pdf_structure(ff_nul.path)
        assert res_ff.status == "FAIL"
        assert res_ff.metadata["eof_count"] == 2
        assert any(f.category == "INCREMENTAL_UPDATE_EOF" for f in res_ff.findings)

        # (d) Clean PDF with literal %%EOF inside a direct-length stream payload must PASS.
        stream_eof = create_clean_pdf_with_stream_eof(tmp_path / "clean_stream_eof.pdf")
        res_clean = verify_pdf_structure(stream_eof.path)
        assert res_clean.status == "PASS", f"False failure on stream %%EOF: {res_clean.findings}"
        assert res_clean.metadata["eof_count"] == 1
        assert res_clean.metadata["has_terminal_eof"] is True

        # (e) Clean PDF with indirect /Length stream containing literal endstream + %%EOF must PASS.
        indirect_eof = create_clean_pdf_with_indirect_length_stream_eof(
            tmp_path / "clean_indirect_len_eof.pdf"
        )
        res_indirect = verify_pdf_structure(indirect_eof.path)
        assert res_indirect.status == "PASS", (
            f"False failure on indirect-length stream %%EOF: {res_indirect.findings}"
        )
        assert res_indirect.metadata["eof_count"] == 1
        assert res_indirect.metadata["has_terminal_eof"] is True

        # (f) Clean PDF with multi-digit indirect /Length 10 0 R containing endstream + %%EOF must PASS.
        multidigit_eof = create_clean_pdf_with_multidigit_indirect_length_stream_eof(
            tmp_path / "clean_multidigit_len_eof.pdf"
        )
        res_multi = verify_pdf_structure(multidigit_eof.path)
        assert res_multi.status == "PASS", (
            f"False failure on /Length 10 0 R stream %%EOF: {res_multi.findings}"
        )
        assert res_multi.metadata["eof_count"] == 1
        assert res_multi.metadata["has_terminal_eof"] is True

        # (g) Clean PDF containing a 5,000-digit numeric sequence must PASS without ValueError.
        long_digits = create_clean_pdf_with_long_numeric_sequence(
            tmp_path / "clean_long_digits.pdf"
        )
        res_digits = verify_pdf_structure(long_digits.path)
        assert res_digits.status == "PASS", (
            f"Unexpected failure on 5,000-digit sequence: {res_digits.findings}"
        )
        assert res_digits.metadata["eof_count"] == 1

    @pytest.mark.parametrize("valid_page_first", [True, False])
    def test_shared_form_property_resolution_fails_regardless_of_page_order(
        self, tmp_path: Path, valid_page_first: bool
    ) -> None:
        fixture = create_shared_form_page_order_pdf(
            tmp_path / f"shared_form_order_{valid_page_first}.pdf",
            valid_page_first=valid_page_first,
        )
        result = verify_pdf_structure(fixture.path)
        assert result.status == "FAIL", (
            f"Expected FAIL for valid_page_first={valid_page_first}, got {result}"
        )
        assert any(
            f.category == "UNRESOLVED_MARKED_CONTENT_PROPERTIES" for f in result.findings
        )

    @pytest.mark.parametrize(
        ("variant", "expected_category"),
        [
            ("incremental_update", "INCREMENTAL_UPDATE_EOF"),
            ("docinfo", "FORBIDDEN_DOCINFO_METADATA"),
            ("xmp_metadata", "FORBIDDEN_XMP_METADATA"),
            ("piece_info", "FORBIDDEN_PIECE_INFO"),
            ("annots", "FORBIDDEN_ANNOTATIONS"),
            ("acroform", "FORBIDDEN_ACROFORM"),
            ("xfa", "FORBIDDEN_XFA"),
            ("embedded_files", "FORBIDDEN_EMBEDDED_FILES"),
            ("javascript_openaction", "FORBIDDEN_ACTIVE_CONTENT"),
            ("outlines", "FORBIDDEN_OUTLINES"),
            ("struct_tree", "FORBIDDEN_STRUCT_TREE"),
            ("dss", "FORBIDDEN_DSS"),
            ("thumb", "FORBIDDEN_THUMBNAIL"),
            ("ocproperties", "FORBIDDEN_OCPROPERTIES"),
            ("nested_xobject_metadata", "FORBIDDEN_XMP_METADATA"),
            ("inline_actualtext_page", "FORBIDDEN_MARKED_CONTENT_TEXT"),
            ("inline_actualtext_form_xobject", "FORBIDDEN_MARKED_CONTENT_TEXT"),
            ("inline_alt_e_lang_page", "FORBIDDEN_MARKED_CONTENT_TEXT"),
            ("unparseable_content_stream", "UNPARSEABLE_CONTENT_STREAM"),
            ("corrupt_flate_content_stream", "UNPARSEABLE_CONTENT_STREAM"),
            ("direct_pieceinfo_under_parent", "FORBIDDEN_PIECE_INFO"),
            ("direct_pieceinfo_under_p", "FORBIDDEN_PIECE_INFO"),
            ("custom_trailer_pieceinfo", "FORBIDDEN_PIECE_INFO"),
            ("standalone_embedded_file_stream", "FORBIDDEN_EMBEDDED_FILES"),
            ("short_custom_key_pieceinfo", "FORBIDDEN_PIECE_INFO"),
            ("shared_type3_charprocs_actualtext", "FORBIDDEN_MARKED_CONTENT_TEXT"),
            ("invalid_bdc_operand_count", "INVALID_MARKED_CONTENT_OPERANDS"),
            ("invalid_bdc_operand_type", "INVALID_MARKED_CONTENT_OPERANDS"),
            ("unresolved_bdc_named_props", "UNRESOLVED_MARKED_CONTENT_PROPERTIES"),
            ("trailer_id_pieceinfo", "FORBIDDEN_PIECE_INFO"),
            ("partial_malformed_form_actualtext", "UNPARSEABLE_CONTENT_STREAM"),
            ("malformed_trailer_info_array_pieceinfo", "FORBIDDEN_PIECE_INFO"),
        ],
    )
    def test_adversarial_hidden_data_variants_fail_without_leaking_secrets(
        self,
        tmp_path: Path,
        variant: str,
        expected_category: str,
    ) -> None:
        fixture = create_ver03_adversarial_pdf(tmp_path / f"{variant}.pdf", variant)
        result = verify_pdf_structure(fixture.path)

        assert result.status == "FAIL", f"Expected FAIL for variant={variant}"
        assert result.leak_count >= 1
        categories = {f.category for f in result.findings}
        assert expected_category in categories, (
            f"Expected {expected_category} in {categories} for variant={variant}"
        )

        if variant == "incremental_update":
            assert result.metadata["eof_count"] == 2
        if variant == "annots":
            annot_findings = [f for f in result.findings if f.category == "FORBIDDEN_ANNOTATIONS"]
            assert annot_findings[0].page_number == 1
            assert annot_findings[0].object_path == "Page[1]/Annots[0]"
        if variant == "nested_xobject_metadata":
            xmp_findings = [f for f in result.findings if f.category == "FORBIDDEN_XMP_METADATA"]
            assert xmp_findings[0].page_number == 1
            assert xmp_findings[0].object_path is not None
            assert "XObject" in xmp_findings[0].object_path
            assert "Fm0" not in xmp_findings[0].object_path
        if variant == "inline_actualtext_form_xobject":
            mc_findings = [
                f for f in result.findings if f.category == "FORBIDDEN_MARKED_CONTENT_TEXT"
            ]
            assert mc_findings[0].page_number == 1
            assert mc_findings[0].object_path is not None
            assert "XObject" in mc_findings[0].object_path
            assert "ActualText" in mc_findings[0].object_path
        if variant == "short_custom_key_pieceinfo":
            pi_findings = [f for f in result.findings if f.category == "FORBIDDEN_PIECE_INFO"]
            assert pi_findings[0].object_path == "Catalog/<CUSTOM_KEY>/PieceInfo"
        if variant == "malformed_trailer_info_array_pieceinfo":
            assert "MALFORMED_TRAILER_INFO" in categories

        serialized = json.dumps(result.to_dict())
        for token in fixture.sentinel_tokens:
            assert token not in serialized, f"Untrusted token leaked in VER-03 report for {variant}"

    def test_missing_qpdf_binary_fails_closed_as_inconclusive_on_clean_pdf(
        self, tmp_path: Path
    ) -> None:
        fixture = create_clean_pdf(tmp_path / "clean.pdf")
        result = verify_pdf_structure(
            fixture.path,
            qpdf_binary="/nonexistent/qpdf-binary-missing",
        )

        assert result.status == "INCONCLUSIVE"
        assert result.metadata["qpdf_exit_code"] is None
        assert result.metadata["qpdf_status"] == "INCONCLUSIVE"
        assert any(f.category == "QPDF_UNAVAILABLE" for f in result.findings)

    def test_missing_qpdf_binary_still_returns_fail_when_hard_finding_exists(
        self, tmp_path: Path
    ) -> None:
        fixture = create_ver03_adversarial_pdf(tmp_path / "docinfo.pdf", "docinfo")
        result = verify_pdf_structure(
            fixture.path,
            qpdf_binary="/nonexistent/qpdf-binary-missing",
        )

        assert result.status == "FAIL"
        categories = {f.category for f in result.findings}
        assert "FORBIDDEN_DOCINFO_METADATA" in categories
        assert "QPDF_UNAVAILABLE" in categories

    def test_qpdf_nonzero_exit_fails_without_leaking_tool_output(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "clean.pdf")
        fake_proc = subprocess.CompletedProcess(
            args=["qpdf", "--check", str(fixture.path)],
            returncode=3,
            stdout=b"SYNTHETIC-QPDF-STDOUT-MARKER-001",
            stderr=b"SYNTHETIC-QPDF-STDERR-MARKER-002",
        )
        with mock.patch("app.verification.structure_check.subprocess.run", return_value=fake_proc):
            result = verify_pdf_structure(fixture.path)

        assert result.status == "FAIL"
        assert result.metadata["qpdf_exit_code"] == 3
        assert any(f.category == "QPDF_CHECK_FAILED" for f in result.findings)
        serialized = json.dumps(result.to_dict())
        assert "SYNTHETIC-QPDF-STDOUT-MARKER-001" not in serialized
        assert "SYNTHETIC-QPDF-STDERR-MARKER-002" not in serialized

    def test_qpdf_timeout_returns_inconclusive(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "clean.pdf")
        with mock.patch(
            "app.verification.structure_check.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["qpdf"], timeout=1.0),
        ):
            result = verify_pdf_structure(fixture.path, qpdf_timeout_seconds=1.0)

        assert result.status == "INCONCLUSIVE"
        assert any(f.category == "QPDF_TIMEOUT" for f in result.findings)

    def test_corrupted_pdf_returns_fail_or_inconclusive_without_raw_leak(
        self, tmp_path: Path
    ) -> None:
        fixture = create_ver03_adversarial_pdf(tmp_path / "corrupt.pdf", "corrupted")
        result = verify_pdf_structure(fixture.path)

        assert result.status in ("FAIL", "INCONCLUSIVE")
        serialized = json.dumps(result.to_dict())
        for token in fixture.sentinel_tokens:
            assert token not in serialized

    def test_max_walk_depth_guard_fails_closed(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "clean.pdf")
        result = verify_pdf_structure(fixture.path, max_walk_depth=1)

        assert result.status == "FAIL"
        assert any(f.category == "UNSUPPORTED_NESTED_STRUCTURE" for f in result.findings)

    @pytest.mark.parametrize("valid_page_first", [True, False])
    def test_shared_indirect_xobject_map_fails_regardless_of_page_order(
        self,
        tmp_path: Path,
        valid_page_first: bool,
    ) -> None:
        fixture = create_shared_indirect_xobject_map_page_order_pdf(
            tmp_path / f"shared_xobj_map_{valid_page_first}.pdf",
            valid_page_first=valid_page_first,
        )
        result = verify_pdf_structure(fixture.path)
        assert result.status == "FAIL"
        assert any(f.category == "UNRESOLVED_MARKED_CONTENT_PROPERTIES" for f in result.findings)

    @pytest.mark.parametrize("valid_parent_first", [True, False])
    def test_same_page_direct_props_collision_fails_regardless_of_order(
        self,
        tmp_path: Path,
        valid_parent_first: bool,
    ) -> None:
        fixture = create_same_page_direct_props_collision_pdf(
            tmp_path / f"same_page_direct_props_{valid_parent_first}.pdf",
            valid_parent_first=valid_parent_first,
        )
        result = verify_pdf_structure(fixture.path)
        assert result.status == "FAIL"
        assert any(f.category == "UNRESOLVED_MARKED_CONTENT_PROPERTIES" for f in result.findings)


class TestVerificationRunnerAggregation:
    """Runner aggregation and VerificationReportORM.details schema compatibility tests."""

    def test_combine_statuses_precedence(self) -> None:
        assert combine_statuses([]) == "INCONCLUSIVE"
        assert combine_statuses(["PASS", "PASS"]) == "PASS"
        assert combine_statuses(["PASS", "INCONCLUSIVE"]) == "INCONCLUSIVE"
        assert combine_statuses(["INCONCLUSIVE", "FAIL"]) == "FAIL"
        assert combine_statuses(["PASS", "FAIL"]) == "FAIL"

    def test_runner_pass_and_report_details_orm_compatibility(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "clean.pdf")
        summary = run_verification(fixture.path, fixture.targets)

        assert summary.overall_status == "PASS"
        assert summary.verifier_version == VERIFIER_VERSION
        assert set(summary.checks.keys()) == {"VER-01", "VER-02", "VER-03"}
        assert summary.checks["VER-01"].status == "PASS"
        assert summary.checks["VER-02"].status == "PASS"
        assert summary.checks["VER-03"].status == "PASS"

        details = summary.to_report_details()
        encoded = json.dumps(details)
        decoded = json.loads(encoded)
        assert decoded["overall_status"] == "PASS"
        assert decoded["total_leak_count"] == 0
        assert set(decoded["checks"].keys()) == {"VER-01", "VER-02", "VER-03"}

        # Verify strict compatibility with VerificationReportResponse / VerificationReportORM.
        api_response = VerificationReportResponse(
            report_id="rep-001",
            export_id="exp-001",
            document_id="doc-001",
            revision_no=1,
            overall_status=summary.overall_status,
            details=decoded,
            created_at="2026-12-12T00:00:00+00:00",
        )
        assert api_response.overall_status == "PASS"
        assert api_response.details["verifier_version"] == VERIFIER_VERSION

    def test_runner_fail_overrides_inconclusive(self, tmp_path: Path) -> None:
        fixture = create_fake_overlay_pdf(tmp_path / "fake.pdf")
        summary = run_verification(
            fixture.path,
            fixture.targets,
            qpdf_binary="/nonexistent/qpdf-binary-missing",
        )

        assert summary.checks["VER-01"].status == "FAIL"
        assert summary.checks["VER-03"].status == "INCONCLUSIVE"
        assert summary.overall_status == "FAIL"

        serialized = json.dumps(summary.to_report_details())
        for token in fixture.sentinel_tokens:
            assert token not in serialized

    def test_runner_inconclusive_blocks_pass(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "clean.pdf")
        summary = run_verification(
            fixture.path,
            fixture.targets,
            qpdf_binary="/nonexistent/qpdf-binary-missing",
        )

        assert summary.checks["VER-01"].status == "PASS"
        assert summary.checks["VER-03"].status == "INCONCLUSIVE"
        assert summary.overall_status == "INCONCLUSIVE"

    def test_runner_incremental_update_fails_overall(self, tmp_path: Path) -> None:
        fixture = create_incremental_update_pdf(tmp_path / "inc.pdf")
        summary = run_verification(fixture.path, fixture.targets)

        assert summary.checks["VER-01"].status == "PASS"
        assert summary.checks["VER-03"].status == "FAIL"
        assert summary.overall_status == "FAIL"
