"""Production deterministic rules for Vietnamese PII extraction (ML-03 / ML-04).

Free of benchmark-overfitted heuristics. Applies structural and checksum
validation for IDs, payment cards, and calendar/contextual DOB dates.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from app.ml_service.rules.validators import (
    is_valid_calendar_date,
    is_valid_luhn,
    is_valid_vn_cccd,
    is_valid_vn_tax_checksum,
)

# Email (strict domain labels, no consecutive dots or leading/trailing hyphen)
EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,24}\b"
)

# Vietnamese Phone Numbers (mobile + landline with optional separators . - space)
# Mobiles: 10 digits total starting with 03, 05, 07, 08, 09 or +84 / (+84)
VN_MOBILE_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?:\(\+?84\)|\+?84|0)[-.\s]?(?:3[2-9]|5[25689]|7[06-9]|8[1-9]|9\d)(?:[-.\s]?\d){7}\b"
)
# Landlines: 11 digits total starting with 02x (e.g. 024 Hanoi, 028 HCMC, 02xx provinces)
VN_LANDLINE_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?:\(\+?84\)|\+?84|0)[-.\s]?2\d{1,2}(?:[-.\s]?\d){7,8}\b"
)

# Citizen ID: CCCD (12 digits starting with 0, validated for province 001..096), CMND (9 digits with context)
CCCD_STANDALONE_RE = re.compile(r"\b0\d{11}\b")
VN_ID_CTX_RE = re.compile(
    r"(?i)(?:căn\s+cước\s+công\s+dân|cccd|chứng\s+minh\s+nhân\s+dân|chứng\s+minh\s+thư|cmnd|cmnd/cccd|số\s+định\s+danh)\s*(?:số|là)?\s*[:#(-]?\s*"
    r"(\d{9}|\d{12})\b"
)

# Social Insurance Number (BHXH: 10 digits with context anchor)
VN_BHXH_CTX_RE = re.compile(
    r"(?i)(?:số\s+bhxh|mã\s+số\s+bhxh|bảo\s+hiểm\s+xã\s+hội|bhxh)\s*(?:số|là)?\s*[:#(-]?\s*"
    r"(\d{10})\b"
)

# Tax ID (MST: 10 or 10-3 digits with context anchor)
VN_TAX_CTX_RE = re.compile(
    r"(?i)(?:mã\s+số\s+thuế(?:\s+cá\s+nhân)?|mst|mã\s+thuế|tax\s*(?:id|code)?)\s*(?:số|là)?\s*[:#(-]?\s*"
    r"(\d{10}(?:-\d{3})?)\b"
)

# Vietnamese Passport Number (B, C, G, H, K, L, M + 7 or 8 digits)
VN_PASSPORT_RE = re.compile(r"\b[BCGHIKLM]\d{7,8}\b")

# Dates (DD/MM/YYYY, YYYY-MM-DD, and written Vietnamese dates)
NUMERIC_DATE_RE = re.compile(
    r"\b(?P<p1>\d{1,4})(?P<sep>[/-])(?P<p2>\d{1,2})(?P=sep)(?P<p3>\d{1,4})\b"
)
VN_WRITTEN_DATE_RE = re.compile(
    r"(?i)\bng[àa]y\s+(?P<day>\d{1,2})\s+th[áa]ng\s+(?P<month>\d{1,2})\s+n[ăa]m\s+(?P<year>\d{4})\b"
)
DOB_CONTEXT_PREFIX_RE = re.compile(
    r"(?i)(?:ng[àa]y\s+sinh|sinh\s+ng[àa]y|n[ăa]m\s+sinh|date\s+of\s+birth|dob)\s*[:#-]?\s*$"
)

# Credit Card Numbers (Luhn-validated)
CREDIT_CARD_RE = re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b")


def _parse_vn_numeric_date(p1: str, p2: str, p3: str) -> bool:
    """Validate DMY or YMD calendar date without accepting impossible dates like 31/02/2025."""
    a, b, c = int(p1), int(p2), int(p3)
    if len(p1) == 4:  # YYYY-MM-DD
        return is_valid_calendar_date(a, b, c)
    if len(p3) in (2, 4):  # DD/MM/YYYY
        return is_valid_calendar_date(c, b, a)
    return False


def extract_vn_production_rules(text: str) -> List[Dict[str, Any]]:
    """Extract deterministic Vietnamese PII spans from text."""
    if not text:
        return []

    spans: List[Dict[str, Any]] = []

    # 1. Email
    for m in EMAIL_RE.finditer(text):
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "EMAIL",
            "score": 1.0,
            "source": "rule",
        })

    # 2. Phone (Mobile & Landline)
    for m in VN_MOBILE_RE.finditer(text):
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "TELEPHONENUM",
            "score": 0.99,
            "source": "rule",
        })
    for m in VN_LANDLINE_RE.finditer(text):
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "TELEPHONENUM",
            "score": 0.99,
            "source": "rule",
        })

    # 3. Credit Card (Luhn checksum validated)
    for m in CREDIT_CARD_RE.finditer(text):
        if is_valid_luhn(m.group(0)):
            spans.append({
                "start": m.start(),
                "end": m.end(),
                "raw_label": "CREDITCARDNUMBER",
                "score": 0.99,
                "source": "rule",
            })

    # 4. Passport
    for m in VN_PASSPORT_RE.finditer(text):
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "PASSPORTNUM",
            "score": 0.95,
            "source": "rule",
        })

    # 5. CCCD / CMND
    for m in CCCD_STANDALONE_RE.finditer(text):
        if is_valid_vn_cccd(m.group(0)):
            spans.append({
                "start": m.start(),
                "end": m.end(),
                "raw_label": "IDCARDNUM",
                "score": 0.98,
                "source": "rule",
            })
    for m in VN_ID_CTX_RE.finditer(text):
        val = m.group(1)
        if len(val) == 12 and not is_valid_vn_cccd(val):
            continue
        spans.append({
            "start": m.start(1),
            "end": m.end(1),
            "raw_label": "IDCARDNUM",
            "score": 0.99,
            "source": "rule",
        })

    # 6. BHXH (Context anchored)
    for m in VN_BHXH_CTX_RE.finditer(text):
        spans.append({
            "start": m.start(1),
            "end": m.end(1),
            "raw_label": "SOCIALNUM",
            "score": 0.97,
            "source": "rule",
        })

    # 7. Tax ID (Context anchored; checksum boosts score when valid)
    for m in VN_TAX_CTX_RE.finditer(text):
        mst = m.group(1)
        score = 0.98 if is_valid_vn_tax_checksum(mst) else 0.95
        spans.append({
            "start": m.start(1),
            "end": m.end(1),
            "raw_label": "TAXNUM",
            "score": score,
            "source": "rule",
        })

    # 8. Dates (Calendar validated; boosted when DOB context precedes)
    for m in NUMERIC_DATE_RE.finditer(text):
        if not _parse_vn_numeric_date(m.group("p1"), m.group("p2"), m.group("p3")):
            continue
        prefix = text[max(0, m.start() - 32) : m.start()]
        is_dob = bool(DOB_CONTEXT_PREFIX_RE.search(prefix))
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "DATE",
            "score": 0.97 if is_dob else 0.90,
            "source": "rule",
        })

    for m in VN_WRITTEN_DATE_RE.finditer(text):
        if not is_valid_calendar_date(
            int(m.group("year")), int(m.group("month")), int(m.group("day"))
        ):
            continue
        prefix = text[max(0, m.start() - 32) : m.start()]
        is_dob = bool(DOB_CONTEXT_PREFIX_RE.search(prefix))
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "DATE",
            "score": 0.97 if is_dob else 0.92,
            "source": "rule",
        })

    return spans
