"""Deterministic Decimal money/number parser and math reconciliation (PLAN.md §4b)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from orderdesk.validate.reasons import ReasonCode

CENT = Decimal("0.01")

_CURRENCY_SYMBOLS = re.compile(r"[\$£€¥]")
_CURRENCY_CODES = re.compile(r"\b(USD|GBP|EUR|CAD|AUD)\b", re.IGNORECASE)
_US_NUM = re.compile(r"^\d{1,3}(,\d{3})+(\.\d+)?$")
_EU_NUM = re.compile(r"^\d{1,3}(\.\d{3})+(,\d+)?$")
_SIMPLE_DOT = re.compile(r"^\d+(\.\d+)?$")
_SIMPLE_COMMA_DEC = re.compile(r"^\d+,\d{1,2}$")
_AMBIGUOUS_SINGLE_SEP = re.compile(r"^\d{1,3}[,\.]\d{3}$")


@dataclass(frozen=True)
class ParsedNumber:
    value: Decimal | None
    reason: ReasonCode | None = None
    raw: str | None = None


def parse_number(raw: str | int | float | Decimal | None, locale_hint: str | None = None) -> ParsedNumber:
    """Parse US/EU/accounting numbers into exact Decimal without float rounding.

    Examples:
        '$1,234.50' -> Decimal('1234.50')
        '1.234,50'  -> Decimal('1234.50')
        '(12.00)'   -> Decimal('-12.00')
        '1,234'     -> US thousands if unambiguous or ambiguous if locale unclear & comma/dot conflict
    """
    if raw is None:
        return ParsedNumber(value=None)
    if isinstance(raw, Decimal):
        return ParsedNumber(value=raw, raw=str(raw))
    if isinstance(raw, int):
        return ParsedNumber(value=Decimal(raw), raw=str(raw))
    if isinstance(raw, float):
        return ParsedNumber(value=Decimal(str(raw)), raw=str(raw))

    text = str(raw).strip()
    if not text:
        return ParsedNumber(value=None, raw=text)

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()

    text = _CURRENCY_SYMBOLS.sub("", text)
    text = _CURRENCY_CODES.sub("", text).strip()
    # Strip trailing/leading whitespace around sign
    if text.startswith("-"):
        negative = not negative
        text = text[1:].strip()
    elif text.startswith("+"):
        text = text[1:].strip()

    # Remove spaces used as thin thousands separators only when cleanly spaced (e.g., "1 234.50")
    cleaned = text.replace("\u00a0", " ").strip()
    if re.match(r"^\d{1,3}( \d{3})+([.,]\d+)?$", cleaned):
        cleaned = cleaned.replace(" ", "")

    if not cleaned:
        return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))

    # Reject mixed garbage or multiple decimal signs like "12.34.56" or "1,23,45"
    has_comma = "," in cleaned
    has_dot = "." in cleaned

    normalized: str | None = None

    if has_comma and has_dot:
        # Both present: whichever comes last is the decimal separator
        if _US_NUM.match(cleaned):
            normalized = cleaned.replace(",", "")
        elif _EU_NUM.match(cleaned):
            normalized = cleaned.replace(".", "").replace(",", ".")
        else:
            return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))
    elif has_comma and not has_dot:
        if cleaned.count(",") > 1:
            if _US_NUM.match(cleaned):
                normalized = cleaned.replace(",", "")
            else:
                return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))
        else:
            # Single comma: e.g. "12,50" (EU decimal) vs "1,234" (US thousands or EU 3-decimal)
            left, right = cleaned.split(",")
            if len(right) in (1, 2):
                normalized = f"{left}.{right}"
            elif len(right) == 3 and 1 <= len(left) <= 3:
                if locale_hint == "EU":
                    # Ambiguous in EU: could be 1.234 or 1234
                    return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))
                # In US/UK standard B2B POs, "1,250" is 1250; only ambiguous if left == "0"
                if left == "0":
                    return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))
                normalized = f"{left}{right}"
            else:
                return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))
    elif has_dot and not has_comma:
        if cleaned.count(".") > 1:
            # Multiple dots: "1.234.567" -> EU thousands
            if re.match(r"^\d{1,3}(\.\d{3})+$", cleaned):
                normalized = cleaned.replace(".", "")
            else:
                return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))
        else:
            # Single dot: "12.50" or "0.125" or EU thousands "1.250"
            left, right = cleaned.split(".")
            if locale_hint == "EU" and len(right) == 3 and left != "0" and len(left) <= 3:
                # Could be EU thousands (1250) vs 3-decimal unit price (1.250)
                return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))
            if _SIMPLE_DOT.match(cleaned):
                normalized = cleaned
            else:
                return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))
    else:
        if cleaned.isdigit():
            normalized = cleaned
        else:
            return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))

    try:
        dec = Decimal(normalized)
    except InvalidOperation:
        return ParsedNumber(value=None, reason=ReasonCode.AMBIGUOUS_NUMBER, raw=str(raw))

    if negative:
        dec = -dec
    return ParsedNumber(value=dec, raw=str(raw))


def parse_price_basis(raw: str | int | None) -> int:
    """Parse pricing basis: default 1, 'C' or '/100' -> 100, 'M' or '/1000' -> 1000."""
    if raw is None:
        return 1
    if isinstance(raw, int) and raw in (1, 10, 100, 1000):
        return raw
    s = str(raw).strip().upper()
    if not s or s in ("1", "EA", "EACH", "PER 1", "/1"):
        return 1
    if s in ("C", "100", "/C", "PER C", "PER 100", "/100"):
        return 100
    if s in ("M", "1000", "/M", "PER M", "PER 1000", "/1000", "PER 1,000"):
        return 1000
    m = re.search(r"(?:PER|/)\s*(\d+)", s)
    if m:
        val = int(m.group(1))
        if val > 0:
            return val
    return 1


def check_line_math(
    qty: Decimal,
    unit_price: Decimal,
    line_total: Decimal,
    price_basis: int = 1,
    tolerance: Decimal = CENT,
) -> bool:
    """Verify qty * unit_price / price_basis == line_total within ±$0.01."""
    expected = (qty * unit_price / Decimal(price_basis)).quantize(CENT, rounding=ROUND_HALF_UP)
    return abs(expected - line_total) <= tolerance


def compute_line_total(qty: Decimal, unit_price: Decimal, price_basis: int = 1) -> Decimal:
    return (qty * unit_price / Decimal(price_basis)).quantize(CENT, rounding=ROUND_HALF_UP)


def check_price_deviation(
    po_price: Decimal,
    catalog_price: Decimal,
    max_deviation_pct: Decimal = Decimal("0.10"),
) -> bool:
    """Return True if deviation exceeds max_deviation_pct (>10%)."""
    if catalog_price <= Decimal("0"):
        return False
    diff_ratio = abs(po_price - catalog_price) / catalog_price
    return diff_ratio > max_deviation_pct


def check_document_totals(
    line_totals: list[Decimal],
    subtotal: Decimal | None,
    tax: Decimal | None,
    freight: Decimal | None,
    total: Decimal | None,
    per_line_tolerance: Decimal = CENT,
) -> bool:
    """Return True if document math reconciles cleanly; False -> DOC_TOTAL_MISMATCH."""
    n = max(1, len(line_totals))
    sum_lines = sum(line_totals, Decimal("0.00"))

    if subtotal is not None:
        if abs(sum_lines - subtotal) > (per_line_tolerance * Decimal(n)):
            return False

    if total is not None:
        base = subtotal if subtotal is not None else sum_lines
        expected_total = base + (tax or Decimal("0.00")) + (freight or Decimal("0.00"))
        if abs(expected_total - total) > (per_line_tolerance * Decimal(n if subtotal is None else 1)):
            return False

    return True
