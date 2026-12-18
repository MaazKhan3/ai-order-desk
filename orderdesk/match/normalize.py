"""Identifier and text normalization + GTIN check-digit validation (PLAN.md §5)."""

from __future__ import annotations

import re

_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]+")
_WS_RE = re.compile(r"\s+")


def normalize_code(raw: str | None) -> str:
    """Normalize part numbers/SKUs: uppercase, strip spaces/dashes/dots/punctuation and leading zeros."""
    if not raw:
        return ""
    alnum = _NON_ALNUM_RE.sub("", str(raw).upper())
    if not alnum:
        return ""
    stripped = alnum.lstrip("0")
    return stripped if stripped else "0"


def normalize_gtin(raw: str | None) -> str:
    """Keep digits only for GTIN check-digit validation (do NOT strip leading zeros before check)."""
    if not raw:
        return ""
    return re.sub(r"\D+", "", str(raw))


def validate_gtin(raw: str | None) -> bool:
    """Validate GTIN-8, GTIN-12 (UPC), GTIN-13 (EAN), or GTIN-14 check digit (GS1 Mod-10)."""
    digits = normalize_gtin(raw)
    if len(digits) not in (8, 12, 13, 14):
        return False
    nums = [int(ch) for ch in digits]
    check = nums[-1]
    body = nums[:-1]
    # Weight from right to left (excluding check digit): 3, 1, 3, 1, ...
    total = 0
    for idx, d in enumerate(reversed(body)):
        weight = 3 if idx % 2 == 0 else 1
        total += d * weight
    expected = (10 - (total % 10)) % 10
    return check == expected


def normalize_description(raw: str | None) -> str:
    if not raw:
        return ""
    text = str(raw).lower()
    text = text.replace("\u201d", '"').replace("\u201c", '"').replace("\u2019", "'")
    return _WS_RE.sub(" ", text).strip()


_LEADING_QTY_UOM_RE = re.compile(
    r"^(?:(?:\d+(?:\.\d+)?)\s*"
    r"(?:cases?|cs|ctns?|cartons?|boxes?|bx|each|ea|pcs?|pieces?|rolls?|rl|packs?|pk|pkgs?|"
    r"bags?|bg|pairs?|pr|dozens?|dz|gallons?|gal|pallets?|plt|bundles?|bdl|units?)\b"
    r"(?:\s+of\b)?\s*)",
    re.IGNORECASE,
)
_DESC_XREF_CLEAN_RE = re.compile(r"[^a-z0-9\s]+")
DESC_XREF_PREFIX = "DESC:"


def normalize_shorthand_xref_key(raw: str | None) -> str:
    """Build a deterministic `DESC:...` cross-reference key for part-number-less shorthand lines."""
    if not raw:
        return ""
    text = normalize_description(raw)
    text = _DESC_XREF_CLEAN_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    text = _LEADING_QTY_UOM_RE.sub("", text).strip()
    if not text:
        return ""
    return f"{DESC_XREF_PREFIX}{text}"
