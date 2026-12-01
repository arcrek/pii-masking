"""Tests for ML-04: Policy-governed deterministic rules, checksums, and near-miss rejections."""

from __future__ import annotations

from app.ml_service.inference import PiiInferenceEngine
from app.ml_service.rules.en_rules import extract_en_production_rules
from app.ml_service.rules.validators import (
    is_valid_calendar_date,
    is_valid_iban,
    is_valid_luhn,
    is_valid_us_itin,
    is_valid_us_ssn,
    is_valid_vn_cccd,
    is_valid_vn_tax_checksum,
)
from app.ml_service.rules.vn_rules import extract_vn_production_rules


def test_luhn_and_iban_validators_reject_near_misses():
    # Valid Luhn test card (4111-1111-1111-1111 passes Luhn) vs non-Luhn order number
    assert is_valid_luhn("4111-1111-1111-1111") is True
    assert is_valid_luhn("1234-5678-9012-3456") is False
    assert is_valid_luhn("0000-0000-0000-0000") is False

    # Valid German IBAN vs corrupted check digit
    assert is_valid_iban("DE89 3704 0044 0532 0130 00") is True
    assert is_valid_iban("DE89 3704 0044 0532 0130 01") is False


def test_us_ssn_and_itin_structural_rules():
    assert is_valid_us_ssn("123-45-6789") is True
    assert is_valid_us_ssn("000-45-6789") is False
    assert is_valid_us_ssn("666-45-6789") is False
    assert is_valid_us_ssn("900-45-6789") is False
    assert is_valid_us_ssn("123-00-6789") is False
    assert is_valid_us_ssn("123-45-0000") is False

    assert is_valid_us_itin("912-75-1234") is True
    assert is_valid_us_itin("912-68-1234") is False  # 68 not in IRS ITIN ranges


def test_vn_cccd_and_bhxh_and_near_miss_rejection():
    assert is_valid_vn_cccd("001095012345") is True
    assert is_valid_vn_cccd("099095012345") is False  # invalid province 099
    assert is_valid_vn_cccd("000095012345") is False  # invalid province 000

    text = (
        "CCCD hợp lệ: 001095012345, mã lỗi tỉnh: 099095012345, "
        "Số BHXH: 7912345678, số đơn hàng 7912345678."
    )
    spans = extract_vn_production_rules(text)
    idcards = [text[s["start"]:s["end"]] for s in spans if s["raw_label"] == "IDCARDNUM"]
    bhxh = [text[s["start"]:s["end"]] for s in spans if s["raw_label"] == "SOCIALNUM"]

    assert idcards == ["001095012345"]
    assert bhxh == ["7912345678"]  # only the context-anchored BHXH matches


def test_calendar_date_validation_and_dob_context_boost():
    assert is_valid_calendar_date(2024, 2, 29) is True
    assert is_valid_calendar_date(2023, 2, 29) is False
    assert is_valid_calendar_date(2025, 2, 31) is False

    vn_text = "Ngày sinh: ngày 15 tháng 08 năm 1995. Ngày sai: 31/02/2025. Ngày ký: 01/12/2026."
    vn_dates = [s for s in extract_vn_production_rules(vn_text) if s["raw_label"] == "DATE"]
    vn_vals = [vn_text[s["start"]:s["end"]] for s in vn_dates]
    assert "ngày 15 tháng 08 năm 1995" in vn_vals
    assert "01/12/2026" in vn_vals
    assert "31/02/2025" not in vn_vals
    dob_span = next(s for s in vn_dates if vn_text[s["start"]:s["end"]] == "ngày 15 tháng 08 năm 1995")
    normal_span = next(s for s in vn_dates if vn_text[s["start"]:s["end"]] == "01/12/2026")
    assert dob_span["score"] > normal_span["score"]

    en_text = "DOB: 1990-04-12. Invalid: 2025-13-45 and 02/31/2025. Meeting: Jan 15, 2026."
    en_dates = [s for s in extract_en_production_rules(en_text) if s["raw_label"] == "DATE_TIME"]
    en_vals = [en_text[s["start"]:s["end"]] for s in en_dates]
    assert en_vals == ["1990-04-12", "Jan 15, 2026"]


def test_contextual_en_ids_and_taxonomy_projection():
    text = (
        "Passport No: P12345678, Driver's License: D9876543, "
        "Bank Account: 123456789012, Password: s3cr3t!Pass, "
        "ITIN: 912-75-1234, Fake Card: 1234-5678-9012-3456, "
        "Valid Card: 4111-1111-1111-1111."
    )
    engine = PiiInferenceEngine()
    entities = engine.predict(text, lang_hint="en")
    by_label = {e.raw_label: e for e in entities}

    assert "US_PASSPORT" in by_label and by_label["US_PASSPORT"].text == "P12345678"
    assert "US_DRIVER_LICENSE" in by_label and by_label["US_DRIVER_LICENSE"].text == "D9876543"
    assert "US_BANK_NUMBER" in by_label and by_label["US_BANK_NUMBER"].text == "123456789012"
    assert "PASSWORD" in by_label and by_label["PASSWORD"].text == "s3cr3t!Pass"
    assert "US_ITIN" in by_label and by_label["US_ITIN"].text == "912-75-1234"
    assert "CREDIT_CARD" in by_label and by_label["CREDIT_CARD"].text == "4111-1111-1111-1111"
    for e in entities:
        assert e.canonical_group == "ID_NUMBER"


def test_vn_tax_checksum_helper_behaves_consistently():
    # Synthetic MST used in ML-03 still matches via context, while checksum helper distinguishes valid checksums
    assert is_valid_vn_tax_checksum("0100109106") is True
    assert is_valid_vn_tax_checksum("12345") is False


def test_email_and_phone_near_misses():
    vn_text = "Email lỗi: user@bad..com và user@-bad.com. Phiên bản v09.12.3456. SĐT (+84) 912 345 678."
    vn_spans = extract_vn_production_rules(vn_text)
    emails = [vn_text[s["start"]:s["end"]] for s in vn_spans if s["raw_label"] == "EMAIL"]
    phones = [vn_text[s["start"]:s["end"]] for s in vn_spans if s["raw_label"] == "TELEPHONENUM"]
    assert emails == []
    assert phones == ["(+84) 912 345 678"]

    en_text = "Bad email: a@b..c. Good email: jane.doe+work@sub.company.co.uk. Bad phone: 1234-567-8901."
    en_spans = extract_en_production_rules(en_text)
    assert [en_text[s["start"]:s["end"]] for s in en_spans if s["raw_label"] == "EMAIL_ADDRESS"] == [
        "jane.doe+work@sub.company.co.uk"
    ]
    assert [s for s in en_spans if s["raw_label"] == "PHONE_NUMBER"] == []


def test_business_holdout_structured_rule_accuracy():
    import json
    from collections import Counter
    from pathlib import Path

    holdout_path = Path(__file__).resolve().parents[1] / "evaluation" / "data" / "business_holdout_60.jsonl"
    engine = PiiInferenceEngine()
    counts: Counter[str] = Counter()
    with holdout_path.open("r", encoding="utf-8") as f:
        for line in f:
            doc = json.loads(line)
            for ent in engine.predict(doc["text"], lang_hint="en"):
                counts[ent.raw_label] += 1

    assert counts["DATE_TIME"] == 114
    assert counts["EMAIL_ADDRESS"] == 62
    assert counts["PHONE_NUMBER"] == 61
    assert counts["US_SSN"] == 61
