"""Deterministic clean-up of values returned by the extraction agent.

The model is asked to copy values as written; this module turns them into stable types
(ISO dates, numbers, lower-case emails...) without guessing. When a value cannot be
normalized safely it is kept as written and ``normalized`` is False.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from app.domain.enums import FieldType

_DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y",
    "%b. %d, %Y", "%d %B %Y", "%d %b %Y", "%d-%b-%Y", "%d-%B-%Y", "%B %Y", "%b %Y", "%Y%m%d",
)
_CURRENCY_SYMBOLS = {"$": None, "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR"}
_CURRENCY_CODE = re.compile(r"\b(CAD|USD|EUR|GBP|AUD|NZD|JPY|INR|CHF|MXN|CNY)\b", re.I)
_NUMBER = re.compile(r"[-+]?\(?\d[\d,\s]*(?:\.\d+)?\)?")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_ORDINAL = re.compile(r"(\d)(st|nd|rd|th)\b", re.I)


def collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def parse_date(raw: str) -> str | None:
    text = _ORDINAL.sub(r"\1", collapse(raw)).strip(" .,")
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt).date()  # noqa: DTZ007 - calendar date only
        except ValueError:
            continue
        if fmt in ("%B %Y", "%b %Y"):
            return parsed.strftime("%Y-%m")
        return parsed.isoformat()
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", text)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        y = y + 2000 if y < 100 else y
        # Only unambiguous numeric dates are converted (one part > 12).
        if a > 12 >= b:
            return _safe_date(y, b, a)
        if b > 12 >= a:
            return _safe_date(y, a, b)
    return None


def _safe_date(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def parse_number(raw: str) -> float | None:
    text = collapse(raw)
    if re.search(r"\d\.\d+\.\d", text):     # versions / IPs / dotted dates are not numbers
        return None
    m = _NUMBER.search(text.replace("−", "-"))
    if not m:
        return None
    token = m.group(0)
    negative = token.startswith("-") or (token.startswith("(") and token.endswith(")"))
    digits = re.sub(r"[^\d.]", "", token)
    if digits.count(".") > 1 or not digits.strip("."):
        return None
    value = float(digits)
    return -value if negative else value


def detect_currency(raw: str) -> str | None:
    m = _CURRENCY_CODE.search(raw or "")
    if m:
        return m.group(1).upper()
    for symbol, code in _CURRENCY_SYMBOLS.items():
        if symbol in (raw or "") and code:
            return code
    return None


def normalize_value(field_type: str, raw: str) -> tuple[Any, bool, dict[str, Any]]:
    """Returns (value, normalized_ok, extra). ``extra`` may carry e.g. a detected currency."""
    raw = (raw or "").strip()
    try:
        ftype = FieldType(field_type)
    except ValueError:
        ftype = FieldType.STRING
    if not raw:
        return None, True, {}
    if ftype in (FieldType.STRING, FieldType.ADDRESS, FieldType.TEXT):
        return collapse(raw), True, {}
    if ftype == FieldType.DATE:
        iso = parse_date(raw)
        return (iso, True, {}) if iso else (collapse(raw), False, {})
    if ftype in (FieldType.NUMBER, FieldType.CURRENCY):
        num = parse_number(raw)
        extra = {}
        if ftype == FieldType.CURRENCY and (cur := detect_currency(raw)):
            extra["currency"] = cur
        return (num, True, extra) if num is not None else (collapse(raw), False, extra)
    if ftype == FieldType.EMAIL:
        email = raw.strip(" <>.,;").lower()
        return (email, True, {}) if _EMAIL.match(email) else (raw, False, {})
    if ftype == FieldType.PHONE:
        digits = re.sub(r"[^\d+]", "", raw)
        ok = 7 <= len(digits.lstrip("+")) <= 15
        return (digits if ok else raw), ok, {}
    if ftype == FieldType.BOOLEAN:
        low = raw.lower()
        if low in ("yes", "true", "y", "signed", "present", "1"):
            return True, True, {}
        if low in ("no", "false", "n", "unsigned", "absent", "0"):
            return False, True, {}
        return raw, False, {}
    if ftype == FieldType.LIST:
        items = [collapse(x) for x in re.split(r"\s\|\s|;|\n", raw)]
        return [x for x in items if x], True, {}
    return collapse(raw), True, {}


def guess_field_type(name: str) -> str:
    """Type for an ad-hoc custom field, from its name."""
    low = name.lower().replace("_", " ").replace("-", " ")
    words = set(low.split())
    if "email" in low or "e mail" in low:
        return FieldType.EMAIL.value
    if words & {"phone", "telephone", "mobile", "fax", "tel"}:
        return FieldType.PHONE.value
    if "date" in words or words & {"dob", "birthday", "expiry", "expires"} or low.endswith(" on"):
        return FieldType.DATE.value
    if words & {"amount", "total", "balance", "price", "cost", "fee", "salary", "premium",
                "subtotal", "tax", "payment", "due"} and "date" not in words:
        return FieldType.CURRENCY.value
    if words & {"address"}:
        return FieldType.ADDRESS.value
    return FieldType.STRING.value


def evidence_in_text(evidence: str, text: str) -> bool:
    ev = collapse(evidence).casefold()
    return bool(ev) and ev in collapse(text).casefold()
