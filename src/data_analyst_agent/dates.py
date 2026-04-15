"""Date and datetime parsing with explicit, auditable behaviour.

The agent coerces dates to ISO 8601 (YYYY-MM-DD for dates, full ISO for
datetimes). Ambiguous dd/mm vs mm/dd inputs are resolved using the configured
``dayfirst`` preference (Border Force context defaults to day-first).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from dateutil import parser as du_parser


_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DT = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$")
_AMBIGUOUS_SLASH = re.compile(r"^\s*(\d{1,2})[/\-\.](\d{1,2})[/\-\.](\d{2,4})\s*$")


@dataclass
class DateResolution:
    iso: str               # empty string on failure
    confidence: str        # "high" | "medium" | "low"
    reason: str
    original: str


def parse_date(value, *, dayfirst: bool = True) -> DateResolution:
    """Parse a date-like value. Always returns a ``DateResolution``."""
    if value is None or (isinstance(value, float) and value != value):  # NaN
        return DateResolution("", "high", "Empty value preserved.", original="")

    original = str(value).strip()
    if original == "":
        return DateResolution("", "high", "Empty value preserved.", original=original)

    # Pandas / Excel may give us datetime objects directly.
    if isinstance(value, (datetime, date)) and not isinstance(value, bool):
        d = value.date() if isinstance(value, datetime) else value
        return DateResolution(d.isoformat(), "high", "Already a date object.", original)

    if _ISO_DATE.match(original):
        try:
            d = datetime.strptime(original, "%Y-%m-%d").date()
            return DateResolution(d.isoformat(), "high", "ISO 8601 date.", original)
        except ValueError:
            pass

    is_ambiguous = bool(_AMBIGUOUS_SLASH.match(original))

    try:
        parsed = du_parser.parse(original, dayfirst=dayfirst, fuzzy=False)
    except (ValueError, OverflowError, du_parser.ParserError):
        return DateResolution("", "low", f"Unparseable date: '{original}'.", original)

    iso = parsed.date().isoformat()
    if is_ambiguous:
        # The day/month pair could be interpreted either way if both <= 12.
        m = _AMBIGUOUS_SLASH.match(original)
        a, b, _ = m.groups() if m else ("0", "0", "0")
        if a.isdigit() and b.isdigit() and int(a) <= 12 and int(b) <= 12 and int(a) != int(b):
            return DateResolution(
                iso,
                "medium",
                f"Ambiguous date '{original}' resolved as "
                f"{'day-first' if dayfirst else 'month-first'}.",
                original,
            )
    return DateResolution(iso, "high", "Parsed successfully.", original)


def parse_datetime(value, *, dayfirst: bool = True) -> DateResolution:
    """Parse a datetime-like value to ISO 8601."""
    if value is None or (isinstance(value, float) and value != value):
        return DateResolution("", "high", "Empty value preserved.", original="")

    original = str(value).strip()
    if original == "":
        return DateResolution("", "high", "Empty value preserved.", original=original)

    if isinstance(value, datetime):
        return DateResolution(value.isoformat(), "high", "Already a datetime.", original)
    if isinstance(value, date):
        return DateResolution(
            datetime.combine(value, datetime.min.time()).isoformat(),
            "high",
            "Date promoted to datetime.",
            original,
        )

    if _ISO_DT.match(original):
        try:
            # Accept trailing Z and space separator.
            clean = original.replace(" ", "T").replace("Z", "+00:00")
            dt = datetime.fromisoformat(clean)
            return DateResolution(dt.isoformat(), "high", "ISO 8601 datetime.", original)
        except ValueError:
            pass

    try:
        parsed = du_parser.parse(original, dayfirst=dayfirst, fuzzy=False)
    except (ValueError, OverflowError, du_parser.ParserError):
        return DateResolution("", "low", f"Unparseable datetime: '{original}'.", original)

    return DateResolution(parsed.isoformat(), "high", "Parsed successfully.", original)


def parse_number(value) -> tuple[Optional[float], str]:
    """Parse a numeric value. Returns (value, reason)."""
    if value is None:
        return None, "Empty value."
    raw = str(value).strip()
    if raw == "":
        return None, "Empty value."
    # Strip thousand separators and stray whitespace.
    cleaned = raw.replace(",", "").replace("\u00a0", "").strip()
    try:
        return float(cleaned), "Parsed as number."
    except ValueError:
        return None, f"Cannot parse number from '{raw}'."
