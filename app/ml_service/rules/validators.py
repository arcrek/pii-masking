"""Checksum and structural validators for policy-governed PII identifiers (ML-04).

Only identifiers with deterministic mathematical or official structural rules
are checksum-validated here (credit cards via Luhn, IBAN via ISO 13616 MOD-97,
US SSN/ITIN structural ranges, Vietnamese CCCD 63 official province codes,
VN MST 10/10-3 weighted checksum, and Gregorian calendar dates).
"""

from __future__ import annotations

import datetime
import re

# Official 63 Vietnam province/municipality codes used in 12-digit CCCD
VALID_VN_PROVINCE_CODES = frozenset(
    {
        1, 2, 4, 6, 8, 10, 11, 12, 14, 15, 17, 19,
        20, 22, 24, 25, 26, 27,
        30, 31, 33, 34, 35, 36, 37, 38,
        40, 42, 44, 45, 46, 48, 49,
        51, 52, 54, 56, 58,
        60, 62, 64, 66, 67, 68,
        70, 72, 74, 75, 77, 79,
        80, 82, 83, 84, 86, 87, 89,
        91, 92, 93, 94, 95, 96,
    }
)

# Valid IRS ITIN middle 2-digit ranges: 50-65, 70-88, 90-92, 94-99
VALID_ITIN_MIDDLE_RANGES = (
    set(range(50, 66))
    | set(range(70, 89))
    | set(range(90, 93))
    | set(range(94, 100))
)


def is_valid_luhn(raw_number: str) -> bool:
    """Return True if digits-only form passes ISO/IEC 7812 Luhn checksum (13-19 digits)."""
    digits = re.sub(r"[\s-]+", "", raw_number)
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    # Reject trivial repeated single digits such as 0000...0000
    if len(set(digits)) == 1:
        return False

    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def is_valid_iban(raw_iban: str) -> bool:
    """Return True if IBAN satisfies ISO 13616 structure and MOD-97 == 1."""
    cleaned = re.sub(r"\s+", "", raw_iban).upper()
    if not (15 <= len(cleaned) <= 34):
        return False
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", cleaned):
        return False

    rearranged = cleaned[4:] + cleaned[:4]
    numeric_str = "".join(
        str(ord(ch) - 55) if "A" <= ch <= "Z" else ch
        for ch in rearranged
    )
    return int(numeric_str) % 97 == 1


def is_valid_us_ssn(raw_ssn: str) -> bool:
    """Validate US SSN against SSA area/group/serial rules (3-2-4)."""
    digits = re.sub(r"[\s-]+", "", raw_ssn)
    if not digits.isdigit() or len(digits) != 9:
        return False
    area = int(digits[0:3])
    group = int(digits[3:5])
    serial = int(digits[5:9])
    if area in (0, 666) or area >= 900:
        return False
    if group == 0 or serial == 0:
        return False
    return True


def is_valid_us_itin(raw_itin: str) -> bool:
    """Validate IRS Individual Taxpayer Identification Number (9XX-XX-XXXX)."""
    digits = re.sub(r"[\s-]+", "", raw_itin)
    if not digits.isdigit() or len(digits) != 9:
        return False
    if digits[0] != "9":
        return False
    middle = int(digits[3:5])
    serial = int(digits[5:9])
    return middle in VALID_ITIN_MIDDLE_RANGES and serial != 0


def is_valid_vn_cccd(raw_cccd: str) -> bool:
    """Validate 12-digit Vietnamese CCCD against the 63 official province codes."""
    digits = raw_cccd.strip()
    if not digits.isdigit() or len(digits) != 12:
        return False
    province = int(digits[0:3])
    gender_century = int(digits[3])
    return province in VALID_VN_PROVINCE_CODES and 0 <= gender_century <= 9


def is_valid_vn_tax_checksum(raw_mst: str) -> bool:
    """Check official 10-digit (or 10-3 branch) Vietnamese MST weighted checksum."""
    cleaned = raw_mst.strip()
    if "-" in cleaned:
        parts = cleaned.split("-")
        if len(parts) != 2 or not (parts[1].isdigit() and len(parts[1]) == 3):
            return False
        base = parts[0]
    else:
        base = cleaned

    if not base.isdigit() or len(base) != 10:
        return False
    weights = (31, 29, 23, 19, 17, 13, 7, 5, 3)
    weighted_sum = sum((ord(base[i]) - 48) * weights[i] for i in range(9))
    expected_check = 10 - (weighted_sum % 11)
    if expected_check >= 10:
        return False
    return (ord(base[9]) - 48) == expected_check


def is_valid_calendar_date(year: int, month: int, day: int) -> bool:
    """Return True if (year, month, day) represents a valid Gregorian calendar date."""
    if year < 100:
        year = 2000 + year if year <= 49 else 1900 + year
    if not (1900 <= year <= 2100):
        return False
    try:
        datetime.date(year, month, day)
        return True
    except ValueError:
        return False
