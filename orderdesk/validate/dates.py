"""Deterministic date parser with US/UK ambiguity detection and range sanity checks (PLAN.md §4c)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from dateutil import parser as dateutil_parser

from orderdesk.validate.reasons import ReasonCode

_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_NUMERIC_RE = re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})$")
_NAMED_MONTH_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|"
    r"january|february|march|april|june|july|august|september|october|november|december)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedDate:
    iso_date: str | None
    parsed: date | None
    reason: ReasonCode | None = None


def parse_po_date(
    raw: str | None,
    locale: str | None = None,
    is_requested_ship_date: bool = False,
    reference_date: date | None = None,
    max_future_days: int = 365,
) -> ParsedDate:
    """Parse a PO date deterministically, flagging ambiguous slash dates when locale is unset."""
    if not raw or not str(raw).strip():
        return ParsedDate(iso_date=None, parsed=None)

    text = str(raw).strip()
    ref = reference_date or date.today()
    resolved: date | None = None

    iso_m = _ISO_RE.match(text)
    if iso_m:
        y, m, d = int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3))
        try:
            resolved = date(y, m, d)
        except ValueError:
            return ParsedDate(iso_date=None, parsed=None, reason=ReasonCode.MISSING_DATE)
    elif _NAMED_MONTH_RE.search(text):
        try:
            dt = dateutil_parser.parse(text, fuzzy=False)
            resolved = dt.date()
        except (ValueError, OverflowError):
            return ParsedDate(iso_date=None, parsed=None, reason=ReasonCode.MISSING_DATE)
    else:
        num_m = _NUMERIC_RE.match(text)
        if num_m:
            a, b, y_raw = int(num_m.group(1)), int(num_m.group(2)), int(num_m.group(3))
            y = 2000 + y_raw if y_raw < 100 else y_raw
            if a > 12 and 1 <= b <= 12:
                # Unambiguously DD/MM/YYYY
                month, day = b, a
            elif b > 12 and 1 <= a <= 12:
                # Unambiguously MM/DD/YYYY
                month, day = a, b
            elif 1 <= a <= 12 and 1 <= b <= 12:
                if a == b:
                    month, day = a, b
                elif locale is None or locale.upper() not in ("US", "UK"):
                    # Both <= 12, a != b, and locale unset -> AMBIGUOUS_DATE
                    return ParsedDate(iso_date=None, parsed=None, reason=ReasonCode.AMBIGUOUS_DATE)
                elif locale.upper() == "UK":
                    month, day = b, a
                else:
                    month, day = a, b
            else:
                return ParsedDate(iso_date=None, parsed=None, reason=ReasonCode.MISSING_DATE)

            try:
                resolved = date(y, month, day)
            except ValueError:
                return ParsedDate(iso_date=None, parsed=None, reason=ReasonCode.MISSING_DATE)
        else:
            # Fallback to dateutil only if unambiguous format
            try:
                dt = dateutil_parser.parse(text, fuzzy=False)
                resolved = dt.date()
            except (ValueError, OverflowError):
                return ParsedDate(iso_date=None, parsed=None, reason=ReasonCode.MISSING_DATE)

    reason: ReasonCode | None = None
    if is_requested_ship_date and resolved is not None:
        if resolved < ref or resolved > (ref + timedelta(days=max_future_days)):
            reason = ReasonCode.DATE_OUT_OF_RANGE

    return ParsedDate(iso_date=resolved.isoformat(), parsed=resolved, reason=reason)
