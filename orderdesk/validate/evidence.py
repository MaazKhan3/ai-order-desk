"""Evidence verifier (anti-hallucination) and OCR dual-read numeric checker (PLAN.md §4a)."""

from __future__ import annotations

import re

from orderdesk.validate.reasons import ReasonCode

_WS_RE = re.compile(r"\s+")
_NUM_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)*")
_CURRENCY_EQUIV: dict[str, set[str]] = {
    "usd": {"$", "usd", "us$"},
    "gbp": {"£", "gbp"},
    "eur": {"€", "eur"},
    "cad": {"cad", "ca$", "c$"},
    "aud": {"aud", "au$", "a$"},
}


def normalize_text(text: str) -> str:
    """Collapse whitespace and lowercase for deterministic verbatim substring verification."""
    return _WS_RE.sub(" ", text).strip().lower()


def _digits_and_sep_variants(num_str: str) -> set[str]:
    """Generate canonical numeric variants so '1,234.50', '1234.50', '1234.5' match reliably."""
    cleaned = num_str.strip().lstrip("$£€¥").strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = cleaned[1:-1].strip()
    cleaned = cleaned.lstrip("-+").strip()
    variants = {cleaned.lower()}

    # Pure digits without commas/spaces
    no_commas = cleaned.replace(",", "")
    variants.add(no_commas.lower())

    # If European format "1.234,50"
    if "." in cleaned and "," in cleaned:
        variants.add(cleaned.replace(".", "").replace(",", ".").lower())
    elif "," in cleaned:
        variants.add(cleaned.replace(",", ".").lower())

    # Strip trailing decimal zeros (e.g. "12.00" -> "12", "12.50" -> "12.5")
    extra: set[str] = set()
    for v in list(variants):
        if re.match(r"^\d+\.\d+$", v):
            stripped = v.rstrip("0").rstrip(".")
            extra.add(stripped)
            # Also add 2-decimal formatting
            try:
                extra.add(f"{float(v):.2f}")
            except ValueError:
                pass
    variants.update(extra)
    return {v for v in variants if v}


def verify_evidence_in_source(value: str | None, evidence: str | None, source_text: str) -> ReasonCode | None:
    """Verify two anti-hallucination invariants:
    1. The verbatim `evidence` snippet appears in `source_text` (whitespace & case normalized).
    2. The extracted `value` appears inside its own `evidence` snippet.
    """
    if value is None or not str(value).strip():
        return None  # Missing values are handled by required-field checks, not UNVERIFIED_VALUE

    if not evidence or not str(evidence).strip():
        return ReasonCode.UNVERIFIED_VALUE

    norm_source = normalize_text(source_text)
    norm_evidence = normalize_text(evidence)

    if norm_evidence not in norm_source:
        # Also allow punctuation-tolerant fallback ONLY when exact alphanumeric token sequence matches
        src_alnum = re.sub(r"[^a-z0-9]+", " ", norm_source).strip()
        evi_alnum = re.sub(r"[^a-z0-9]+", " ", norm_evidence).strip()
        if not evi_alnum or evi_alnum not in src_alnum:
            return ReasonCode.UNVERIFIED_VALUE

    # Rule 2: parsed value must appear inside its own snippet
    norm_val = normalize_text(str(value))
    if norm_val in norm_evidence:
        return None

    # Allow canonical currency symbol <-> ISO code equivalence (e.g. value="USD", evidence="$")
    if norm_val in _CURRENCY_EQUIV:
        if any(sym in norm_evidence for sym in _CURRENCY_EQUIV[norm_val]):
            return None

    # Allow numeric formatting differences between value ("1200.00") and snippet ("$1,200.00")
    if re.search(r"\d", norm_val):
        val_variants = _digits_and_sep_variants(str(value))
        evi_nums = _NUM_TOKEN_RE.findall(evidence)
        evi_variants: set[str] = set()
        for tok in evi_nums:
            evi_variants.update(_digits_and_sep_variants(tok))
        if val_variants & evi_variants:
            return None

    # Allow punctuation-insensitive match inside snippet (e.g. "PO-1042" vs "PO 1042")
    val_alnum = re.sub(r"[^a-z0-9]+", " ", norm_val).strip()
    evi_alnum = re.sub(r"[^a-z0-9]+", " ", norm_evidence).strip()
    if val_alnum and val_alnum in evi_alnum:
        return None

    return ReasonCode.UNVERIFIED_VALUE


def verify_ocr_numeric_agreement(value: str | None, ocr_tokens: list[str] | None) -> ReasonCode | None:
    """Dual-read check for scanned PDFs/images (PLAN.md §2 & §4a):
    Every numeric value returned by the LLM must match an independent OCR token
    (allowing for comma/dot separator differences). Otherwise flag OCR_DISAGREE.
    """
    if value is None or not str(value).strip():
        return None
    if ocr_tokens is None:
        return None

    val_variants = _digits_and_sep_variants(str(value))
    ocr_variants: set[str] = set()
    for tok in ocr_tokens:
        for num in _NUM_TOKEN_RE.findall(tok):
            ocr_variants.update(_digits_and_sep_variants(num))

    if val_variants & ocr_variants:
        return None
    return ReasonCode.OCR_DISAGREE
