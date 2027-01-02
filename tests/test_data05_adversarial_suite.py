"""Test suite for DATA-05: 13-Case Adversarial Redaction Security Suite.

Verifies:
1. Suite integrity, manifest completeness (13/13 fixtures), and SHA-256 consistency.
2. Strict synthetic-only guarantee (zero real PII markers).
3. Structural/geometric traps for all 13 adversarial fixtures (ADV-01 through ADV-13).
4. Alignment with VER-01 text verification and VER-03 structural verification.
5. Deep-nested (>10 levels) Form XObject helper generation.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pdfplumber
import pikepdf
import pymupdf
import pytest

from app.contracts.geometry import VisualRect
from app.verification import RedactionTarget, verify_pdf_structure, verify_text_redaction
from engine.data.adversarial_suite_builder import (
    build_adversarial_suite,
    create_deep_nested_form_xobject_pdf,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ADV_SUITE_DIR = REPO_ROOT / "evaluation" / "adversarial_suite"
MANIFEST_PATH = ADV_SUITE_DIR / "manifest.json"
PDF_DIR = ADV_SUITE_DIR / "pdfs"
ANNOT_DIR = ADV_SUITE_DIR / "annotations"


def _pikepdf_dict_values(d: pikepdf.Dictionary) -> list[pikepdf.Object]:
    return [d[k] for k in d.keys()]


def _load_manifest() -> dict:
    assert MANIFEST_PATH.is_file(), f"Missing manifest at {MANIFEST_PATH}"
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _fixture_by_id(manifest: dict, fixture_id: str) -> dict:
    for entry in manifest["fixtures"]:
        if entry["fixture_id"] == fixture_id:
            return entry
    raise AssertionError(f"Missing fixture {fixture_id} in manifest")


def _to_targets(entries: list[dict]) -> list[RedactionTarget]:
    return [
        RedactionTarget(
            region_id=item["region_id"],
            page_number=item["page_number"],
            rect=VisualRect(
                item["rect"]["x0"],
                item["rect"]["y0"],
                item["rect"]["x1"],
                item["rect"]["y1"],
            ),
        )
        for item in entries
    ]


class TestData05AdversarialSuite:
    """Integrity and security-trap verification for all 13 DATA-05 PDFs."""

    def test_01_manifest_counts_and_synthetic_guarantees(self) -> None:
        manifest = _load_manifest()
        assert manifest["suite_name"] == "adversarial_redaction_security_suite_DATA-05"
        assert manifest["total_fixtures"] == 13
        assert manifest["synthetic_only"] is True
        assert manifest["contains_real_pii"] is False
        assert len(manifest["fixtures"]) == 13

        case_numbers = [fx["case_number"] for fx in manifest["fixtures"]]
        assert case_numbers == list(range(1, 14))

        for fx in manifest["fixtures"]:
            assert fx["synthetic_only"] is True
            assert fx["contains_real_pii"] is False
            assert len(fx["targets"]) >= 1
            for target in fx["targets"]:
                assert target["action"] == "redact"
                assert len(target["sentinel_tokens"]) >= 1
                assert len(target["sentinel_sha256"]) == len(target["sentinel_tokens"])

    def test_02_all_pdfs_and_annotations_exist_and_match_sha256(self) -> None:
        manifest = _load_manifest()
        for fx in manifest["fixtures"]:
            pdf_path = PDF_DIR / fx["filename"]
            annot_path = ANNOT_DIR / fx["filename"].replace(".pdf", ".json")
            assert pdf_path.is_file(), f"Missing PDF: {pdf_path}"
            assert annot_path.is_file(), f"Missing annotation JSON: {annot_path}"

            raw = pdf_path.read_bytes()
            assert len(raw) > 500
            actual_sha256 = hashlib.sha256(raw).hexdigest()
            assert actual_sha256 == fx["sha256"], f"SHA-256 mismatch on {fx['fixture_id']}"

            annot = json.loads(annot_path.read_text(encoding="utf-8"))
            assert annot["fixture_id"] == fx["fixture_id"]
            assert annot["sha256"] == actual_sha256

            with pymupdf.open(str(pdf_path)) as doc:
                assert doc.page_count == fx["page_count"]

    def test_03_adv01_to_adv05_shared_resources_and_xobjects(self) -> None:
        manifest = _load_manifest()

        # ADV-01: Shared RGB Image XObject across Page 1 and Page 2.
        fx01 = _fixture_by_id(manifest, "ADV-01")
        with pikepdf.open(str(PDF_DIR / fx01["filename"])) as pdf:
            im_p1 = _pikepdf_dict_values(pdf.pages[0].obj["/Resources"]["/XObject"])[0]
            im_p2 = _pikepdf_dict_values(pdf.pages[1].obj["/Resources"]["/XObject"])[0]
            assert im_p1.objgen == im_p2.objgen
            assert "/SMask" not in im_p1

        # ADV-02: Shared RGBA Image XObject + shared indirect /SMask across Page 1 and Page 2.
        fx02 = _fixture_by_id(manifest, "ADV-02")
        with pikepdf.open(str(PDF_DIR / fx02["filename"])) as pdf:
            im_p1 = _pikepdf_dict_values(pdf.pages[0].obj["/Resources"]["/XObject"])[0]
            im_p2 = _pikepdf_dict_values(pdf.pages[1].obj["/Resources"]["/XObject"])[0]
            assert im_p1.objgen == im_p2.objgen
            assert "/SMask" in im_p1
            assert im_p1["/SMask"].objgen == im_p2["/SMask"].objgen

        # ADV-03: Same Image XObject placed twice on Page 1.
        fx03 = _fixture_by_id(manifest, "ADV-03")
        with pikepdf.open(str(PDF_DIR / fx03["filename"])) as pdf:
            xobjs = pdf.pages[0].obj["/Resources"]["/XObject"]
            assert len({v.objgen for v in _pikepdf_dict_values(xobjs)}) == 1
            pdf.pages[0].contents_coalesce()
            stream_bytes = pdf.pages[0].obj["/Contents"].read_bytes()
            assert stream_bytes.count(b" Do") == 2

        # ADV-04: Shared indirect /Resources dict across Page 1 and Page 2.
        fx04 = _fixture_by_id(manifest, "ADV-04")
        with pikepdf.open(str(PDF_DIR / fx04["filename"])) as pdf:
            assert pdf.pages[0].obj["/Resources"].objgen == pdf.pages[1].obj["/Resources"].objgen

        # ADV-05: Nested & shared Form XObject across Page 1 and Page 2.
        fx05 = _fixture_by_id(manifest, "ADV-05")
        with pikepdf.open(str(PDF_DIR / fx05["filename"])) as pdf:
            fm_p1 = pdf.pages[0].obj["/Resources"]["/XObject"]["/FmOuter"]
            fm_p2 = pdf.pages[1].obj["/Resources"]["/XObject"]["/FmOuter"]
            assert fm_p1.objgen == fm_p2.objgen
            assert "/FmInner" in fm_p1["/Resources"]["/XObject"]

    def test_04_adv06_invisible_3tr_and_adv07_kerning_ligatures(self) -> None:
        manifest = _load_manifest()

        # ADV-06: Invisible 3 Tr tokens (aligned + 2 pt shifted) trigger VER-01 FAIL.
        fx06 = _fixture_by_id(manifest, "ADV-06")
        p06 = PDF_DIR / fx06["filename"]
        res06 = verify_text_redaction(p06, _to_targets(fx06["targets"]))
        assert res06.status == "FAIL"
        assert res06.leak_count == 2
        with pikepdf.open(str(p06)) as pdf:
            pdf.pages[0].contents_coalesce()
            assert b"3 Tr" in pdf.pages[0].obj["/Contents"].read_bytes()

        # ADV-07: Kerning-split TJ array + ligatures absent as contiguous raw stream text, caught by VER-01.
        fx07 = _fixture_by_id(manifest, "ADV-07")
        p07 = PDF_DIR / fx07["filename"]
        assert b"SYNTHETIC-900-00-0007" not in p07.read_bytes()
        assert b"TJ" in p07.read_bytes()
        res07 = verify_text_redaction(p07, _to_targets(fx07["targets"]))
        assert res07.status == "FAIL"
        assert res07.metadata["total_leaked_chars"] == 50

    def test_05_adv08_tight_spacing_and_adv09_cropbox_rotated(self) -> None:
        manifest = _load_manifest()

        # ADV-08: Target isolates strictly the 41-char middle line without touching neighbors.
        fx08 = _fixture_by_id(manifest, "ADV-08")
        p08 = PDF_DIR / fx08["filename"]
        res08 = verify_text_redaction(p08, _to_targets(fx08["targets"]))
        assert res08.status == "FAIL"
        assert res08.metadata["total_leaked_chars"] == 41

        # ADV-09: Non-zero CropBox + 90/180/270 rotations across 3 pages.
        fx09 = _fixture_by_id(manifest, "ADV-09")
        p09 = PDF_DIR / fx09["filename"]
        with pikepdf.open(str(p09)) as pdf:
            assert [int(pg.obj["/Rotate"]) for pg in pdf.pages] == [90, 180, 270]
            for pg in pdf.pages:
                assert [float(v) for v in pg.obj["/CropBox"]] == [50.0, 50.0, 562.0, 742.0]
        res09 = verify_text_redaction(p09, _to_targets(fx09["targets"]))
        assert res09.status == "FAIL"
        assert res09.leak_count == 3
        assert res09.metadata["total_leaked_chars"] == 95

    def test_06_adv10_hidden_payload_and_adv11_incremental_history(self) -> None:
        manifest = _load_manifest()

        # ADV-10: Full hidden-data payload fails VER-03 across all forbidden categories.
        fx10 = _fixture_by_id(manifest, "ADV-10")
        p10 = PDF_DIR / fx10["filename"]
        res10 = verify_pdf_structure(p10)
        assert res10.status == "FAIL"
        categories = {finding.category for finding in res10.findings}
        expected_categories = {
            "FORBIDDEN_DOCINFO_METADATA",
            "FORBIDDEN_XMP_METADATA",
            "FORBIDDEN_ACROFORM",
            "FORBIDDEN_ANNOTATIONS",
            "FORBIDDEN_EMBEDDED_FILES",
            "FORBIDDEN_ACTIVE_CONTENT",
            "FORBIDDEN_OUTLINES",
            "FORBIDDEN_THUMBNAIL",
            "FORBIDDEN_PIECE_INFO",
            "FORBIDDEN_STRUCT_TREE",
            "FORBIDDEN_MARKED_CONTENT_TEXT",
            "FORBIDDEN_OCPROPERTIES",
            "FORBIDDEN_HIDDEN_TEXT",
            "FORBIDDEN_DSS",
            "FORBIDDEN_XFA",
        }
        assert expected_categories.issubset(categories)

        # ADV-11: Incremental save retains >= 2 %%EOF markers and fails VER-03.
        fx11 = _fixture_by_id(manifest, "ADV-11")
        p11 = PDF_DIR / fx11["filename"]
        assert p11.read_bytes().count(b"%%EOF") >= 2
        res11 = verify_pdf_structure(p11)
        assert res11.status == "FAIL"
        assert res11.metadata["eof_count"] >= 2
        assert any(f.category == "INCREMENTAL_UPDATE_EOF" for f in res11.findings)

    def test_07_adv12_fake_overlay_and_adv13_vector_outlined_paths(self) -> None:
        manifest = _load_manifest()

        # ADV-12: Fake black-box overlay negative self-test MUST fail VER-01.
        fx12 = _fixture_by_id(manifest, "ADV-12")
        p12 = PDF_DIR / fx12["filename"]
        res12 = verify_text_redaction(p12, _to_targets(fx12["targets"]))
        assert res12.status == "FAIL"
        assert any(f.category == "TEXT_LEAK_IN_REDACTED_REGION" for f in res12.findings)

        # ADV-13: Vector-outlined glyphs & straddling signature yield 0 text chars inside target box,
        # demonstrating why text-only checks alone pass while vector drawings straddle the boundary.
        fx13 = _fixture_by_id(manifest, "ADV-13")
        p13 = PDF_DIR / fx13["filename"]
        targets13 = _to_targets(fx13["targets"])
        res13 = verify_text_redaction(p13, targets13)
        assert res13.status == "PASS"
        assert res13.metadata["total_leaked_chars"] == 0

        with pdfplumber.open(str(p13)) as pp:
            assert len(pp.pages[0].chars) > 0

        target_rect = targets13[0].rect
        with pymupdf.open(str(p13)) as doc:
            drawings = doc[0].get_drawings()
            straddling = [
                d
                for d in drawings
                if d["rect"].intersects(
                    pymupdf.Rect(target_rect.x0, target_rect.y0, target_rect.x1, target_rect.y1)
                )
                and (d["rect"].x0 < target_rect.x0 or d["rect"].x1 > target_rect.x1)
            ]
            assert len(straddling) >= 1

    def test_08_deep_nested_form_xobject_helper(self, tmp_path: Path) -> None:
        deep_pdf = create_deep_nested_form_xobject_pdf(tmp_path / "deep_form_12.pdf", depth=12)
        assert deep_pdf.is_file()
        with pikepdf.open(str(deep_pdf)) as pdf:
            cur = pdf.pages[0].obj["/Resources"]["/XObject"]["/FmTop"]
            depth_seen = 1
            while "/Resources" in cur and "/XObject" in cur["/Resources"]:
                xobjs = _pikepdf_dict_values(cur["/Resources"]["/XObject"])
                if not xobjs:
                    break
                cur = xobjs[0]
                depth_seen += 1
            assert depth_seen == 12

    def test_09_rebuild_into_tmp_path_matches_manifest_sha256(self, tmp_path: Path) -> None:
        expected_manifest = _load_manifest()
        rebuilt_manifest = build_adversarial_suite(tmp_path)

        expected_by_id = {fx["fixture_id"]: fx["sha256"] for fx in expected_manifest["fixtures"]}
        rebuilt_by_id = {fx.fixture_id: fx.sha256 for fx in rebuilt_manifest.fixtures}
        assert rebuilt_by_id == expected_by_id

        for fx in rebuilt_manifest.fixtures:
            rebuilt_pdf_bytes = (tmp_path / "pdfs" / fx.filename).read_bytes()
            assert hashlib.sha256(rebuilt_pdf_bytes).hexdigest() == expected_by_id[fx.fixture_id]
            annot_name = fx.filename.replace(".pdf", ".json")
            assert (tmp_path / "annotations" / annot_name).read_bytes() == (
                ANNOT_DIR / annot_name
            ).read_bytes()

        assert (tmp_path / "manifest.json").read_bytes() == MANIFEST_PATH.read_bytes()


@pytest.mark.parametrize("fixture_id", [f"ADV-{i:02d}" for i in range(1, 14)])
def test_manifest_covers_every_fixture_id(fixture_id: str) -> None:
    manifest = _load_manifest()
    fx = _fixture_by_id(manifest, fixture_id)
    assert (PDF_DIR / fx["filename"]).is_file()
