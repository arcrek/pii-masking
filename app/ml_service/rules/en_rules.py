"""Production deterministic rules for English PII extraction (ML-03 / ML-04).

Free of benchmark-overfitted heuristics. Applies official checksum and
structural validators where applicable (Luhn, IBAN MOD-97, SSA SSN, IRS ITIN,
calendar date validity, and context-anchored IDs/credentials).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from app.ml_service.rules.validators import (
    is_valid_calendar_date,
    is_valid_iban,
    is_valid_luhn,
    is_valid_us_itin,
    is_valid_us_ssn,
)

# Email (strict domain labels, no consecutive dots or leading/trailing hyphen)
EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,24}\b"
)

# US / International Phone Numbers (leading negative lookbehind avoids partial digit captures like 991-555-234-5678 or 1234-567-8901)
EN_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9-])(?:\+?1[-. ]|\+?1(?=\())?(?:\([2-9]\d{2}\)|[2-9]\d{2})[-. ]?\d{3}[-. ]?\d{4}\b"
)

# US Social Security Number (SSN: 3-2-4 digits, validated against SSA rules)
US_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
US_SSN_CTX_RE = re.compile(
    r"(?i)\b(?:ssn|social\s+security(?:\s+number)?)(?:\s*(?:is|#|:))?\s*(\d{3}[-\s]?\d{2}[-\s]?\d{4})\b"
)

# US ITIN (9XX-XX-XXXX, validated against IRS ITIN middle ranges)
US_ITIN_RE = re.compile(r"\b9\d{2}-\d{2}-\d{4}\b")

# Context-anchored Passport, Driver License, Bank Account, and Password/Secret
US_PASSPORT_CTX_RE = re.compile(
    r"(?i)\b(?:passport(?:\s+(?:no|number|#))?)(?:\s*(?:is|:|#))?\s*([A-Z0-9]{8,10})\b"
)
US_DRIVER_LICENSE_CTX_RE = re.compile(
    r"(?i)\b(?:driver'?s?\s+licen[cs]e(?:\s+(?:no|number|#))?|dl\s*(?:no|#))(?:\s*(?:is|:|#))?\s*([A-Z0-9-]{6,15})\b"
)
US_BANK_ACCOUNT_CTX_RE = re.compile(
    r"(?i)\b(?:bank\s+account(?:\s+(?:no|number|#))?|account\s+(?:no|number)|acct(?:\s*#)?)(?:\s*(?:is|:|#))?\s*(\d{6,17})\b"
)
PASSWORD_CTX_RE = re.compile(
    r"(?i)\b(?:password|passcode|pin\s+code|secret\s+key)\s*(?P<sep>is|:|=)\s*(?P<val>[^\s,;]{4,64})"
)
PASSWORD_PROSE_STOPWORDS = frozenset(
    {
        "required", "optional", "expired", "invalid", "missing", "incorrect",
        "wrong", "reset", "changed", "protected", "encrypted", "masked",
        "hidden", "stored", "hashed", "valid", "strong", "weak", "empty",
        "blank", "unknown", "redacted", "deleted", "verified", "updated",
    }
)

# Credit Card Numbers (15-digit Amex 4-6-5, 16-digit 4-4-4-4, or 13-19 bare digits, Luhn validated)
CREDIT_CARD_RE = re.compile(
    r"\b(?:\d{4}[ -]?\d{6}[ -]?\d{5}|(?:\d{4}[ -]?){3}\d{4}|\d{13,19})\b"
)

# Dates (ISO, numeric slash, and month-name formats)
ISO_DATE_RE = re.compile(r"\b(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})\b")
SLASH_DATE_RE = re.compile(r"\b(?P<p1>\d{1,2})/(?P<p2>\d{1,2})/(?P<year>\d{2,4})\b")
MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
MONTH_NAME_DATE_RE = re.compile(
    r"\b(?P<month>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\.?\s+(?P<day>\d{1,2}),?\s+(?P<year>\d{4})\b",
    re.IGNORECASE,
)
EN_DOB_PREFIX_RE = re.compile(
    r"(?i)(?:date\s+of\s+birth|birth\s*date|dob|born(?:\s+on)?)(?:\s*[:#-])?\s*$"
)

# IBAN Code (ISO 13616 structure + MOD-97 checksum)
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,4})?\b")


def extract_en_production_rules(text: str) -> List[Dict[str, Any]]:
    """Extract deterministic English PII spans from text."""
    if not text:
        return []

    spans: List[Dict[str, Any]] = []

    # 1. Email
    for m in EMAIL_RE.finditer(text):
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "EMAIL_ADDRESS",
            "score": 1.0,
            "source": "rule",
        })

    # 2. Phone
    for m in EN_PHONE_RE.finditer(text):
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "PHONE_NUMBER",
            "score": 0.99,
            "source": "rule",
        })

    # 3. US ITIN (checked before SSN so 9XX ranges map specifically to US_ITIN)
    itin_ranges: set[tuple[int, int]] = set()
    for m in US_ITIN_RE.finditer(text):
        if is_valid_us_itin(m.group(0)):
            itin_ranges.add((m.start(), m.end()))
            spans.append({
                "start": m.start(),
                "end": m.end(),
                "raw_label": "US_ITIN",
                "score": 0.98,
                "source": "rule",
            })

    # 4. US SSN (SSA validated)
    ssn_ranges: set[tuple[int, int]] = set()
    for m in US_SSN_RE.finditer(text):
        if (m.start(), m.end()) in itin_ranges:
            continue
        if is_valid_us_ssn(m.group(0)):
            ssn_ranges.add((m.start(), m.end()))
            spans.append({
                "start": m.start(),
                "end": m.end(),
                "raw_label": "US_SSN",
                "score": 0.99,
                "source": "rule",
            })
    for m in US_SSN_CTX_RE.finditer(text):
        rng = (m.start(1), m.end(1))
        if rng in ssn_ranges or rng in itin_ranges:
            continue
        if is_valid_us_ssn(m.group(1)):
            spans.append({
                "start": rng[0],
                "end": rng[1],
                "raw_label": "US_SSN",
                "score": 0.99,
                "source": "rule",
            })

    # 5. IBAN Code (ISO 13616 MOD-97 validated)
    for m in IBAN_RE.finditer(text):
        if is_valid_iban(m.group(0)):
            spans.append({
                "start": m.start(),
                "end": m.end(),
                "raw_label": "IBAN_CODE",
                "score": 0.99,
                "source": "rule",
            })

    # 6. Credit Card (Luhn checksum validated)
    for m in CREDIT_CARD_RE.finditer(text):
        if is_valid_luhn(m.group(0)):
            spans.append({
                "start": m.start(),
                "end": m.end(),
                "raw_label": "CREDIT_CARD",
                "score": 0.99,
                "source": "rule",
            })

    # 7. Context-anchored Passport, Driver License, Bank Account, Password
    for m in US_PASSPORT_CTX_RE.finditer(text):
        val = m.group(1)
        if any(ch.isdigit() for ch in val):
            spans.append({
                "start": m.start(1),
                "end": m.end(1),
                "raw_label": "US_PASSPORT",
                "score": 0.95,
                "source": "rule",
            })

    for m in US_DRIVER_LICENSE_CTX_RE.finditer(text):
        val = m.group(1)
        if any(ch.isdigit() for ch in val):
            spans.append({
                "start": m.start(1),
                "end": m.end(1),
                "raw_label": "US_DRIVER_LICENSE",
                "score": 0.95,
                "source": "rule",
            })

    for m in US_BANK_ACCOUNT_CTX_RE.finditer(text):
        spans.append({
            "start": m.start(1),
            "end": m.end(1),
            "raw_label": "US_BANK_NUMBER",
            "score": 0.95,
            "source": "rule",
        })

    for m in PASSWORD_CTX_RE.finditer(text):
        raw_val = m.group("val")
        trimmed = raw_val.rstrip(".,;:!?)]}'\"")
        if len(trimmed) < 4:
            continue
        sep = m.group("sep").lower()
        if trimmed.lower() in PASSWORD_PROSE_STOPWORDS:
            continue
        if sep == "is" and trimmed.isalpha() and trimmed.islower():
            continue
        spans.append({
            "start": m.start("val"),
            "end": m.start("val") + len(trimmed),
            "raw_label": "PASSWORD",
            "score": 0.95,
            "source": "rule",
        })

    # 8. Date Time (Calendar validated; boosted when DOB context precedes)
    for m in ISO_DATE_RE.finditer(text):
        if not is_valid_calendar_date(int(m.group("year")), int(m.group("month")), int(m.group("day"))):
            continue
        prefix = text[max(0, m.start() - 32) : m.start()]
        is_dob = bool(EN_DOB_PREFIX_RE.search(prefix))
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "DATE_TIME",
            "score": 0.97 if is_dob else 0.95,
            "source": "rule",
        })

    for m in SLASH_DATE_RE.finditer(text):
        p1, p2, yr = int(m.group("p1")), int(m.group("p2")), int(m.group("year"))
        # Accept valid US MM/DD/YYYY or international DD/MM/YYYY
        if not (is_valid_calendar_date(yr, p1, p2) or is_valid_calendar_date(yr, p2, p1)):
            continue
        prefix = text[max(0, m.start() - 32) : m.start()]
        is_dob = bool(EN_DOB_PREFIX_RE.search(prefix))
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "DATE_TIME",
            "score": 0.97 if is_dob else 0.95,
            "source": "rule",
        })

    for m in MONTH_NAME_DATE_RE.finditer(text):
        month = MONTH_MAP[m.group("month").lower()]
        if not is_valid_calendar_date(int(m.group("year")), month, int(m.group("day"))):
            continue
        prefix = text[max(0, m.start() - 32) : m.start()]
        is_dob = bool(EN_DOB_PREFIX_RE.search(prefix))
        spans.append({
            "start": m.start(),
            "end": m.end(),
            "raw_label": "DATE_TIME",
            "score": 0.97 if is_dob else 0.95,
            "source": "rule",
        })

    return spans
