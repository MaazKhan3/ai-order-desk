"""Tier 2 Retriever #2: rapidfuzz character/token similarity + near-miss code detector."""

from __future__ import annotations

from typing import Any

from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

from orderdesk.match.lexical import RetrieverHit
from orderdesk.match.normalize import normalize_code, normalize_description


def detect_code_near_miss(
    raw_code: str | None,
    catalog_items: list[dict[str, Any]],
    xref_codes: list[tuple[str, str]] | None = None,
) -> tuple[bool, list[tuple[str, float]]]:
    """Detect if a PO customer_part_number is a near-miss to any catalog SKU/MPN/GTIN/xref.

    PLAN.md §5: A near-miss code (e.g. ABC-1001 vs ABC-1007) is NEVER green!
    Returns (is_near_miss, [(sku, similarity_0_to_100), ...]).
    """
    norm = normalize_code(raw_code)
    if not norm or len(norm) < 4:
        return False, []

    scored: dict[str, float] = {}
    is_near = False

    def _check_candidate(sku: str, cand_norm: str) -> None:
        nonlocal is_near
        if not cand_norm or len(cand_norm) < 4 or cand_norm == norm:
            return
        dist = Levenshtein.distance(norm, cand_norm)
        ratio = float(fuzz.ratio(norm, cand_norm))
        # Near-miss rules:
        # - Edit distance 1 or 2 on codes of similar length (>=4 chars) with ratio >= 70
        # - OR ratio >= 80
        if (dist <= 2 and abs(len(norm) - len(cand_norm)) <= 2 and ratio >= 70.0) or ratio >= 80.0:
            is_near = True
            scored[sku] = max(scored.get(sku, 0.0), ratio)

    for item in catalog_items:
        sku = item["sku"]
        _check_candidate(sku, item.get("sku_norm", ""))
        _check_candidate(sku, item.get("mpn_norm", ""))
        _check_candidate(sku, item.get("gtin_norm", ""))

    for xref_norm, sku in (xref_codes or []):
        _check_candidate(sku, xref_norm)

    ranked = sorted(scored.items(), key=lambda x: x[1], reverse=True)
    return is_near, ranked[:10]


def search_code_fuzzy(
    catalog_items: list[dict[str, Any]],
    raw_code: str | None,
    description: str | None,
    limit: int = 20,
) -> list[RetrieverHit]:
    """Rapidfuzz retriever scoring codes (ratio/partial_ratio) and descriptions (token_set/token_sort)."""
    norm_code = normalize_code(raw_code)
    norm_desc = normalize_description(description)
    if not norm_code and not norm_desc:
        return []

    scored: list[tuple[str, float]] = []

    for item in catalog_items:
        code_score = 0.0
        if norm_code:
            cand_codes = [c for c in (item.get("sku_norm"), item.get("mpn_norm"), item.get("gtin_norm")) if c]
            for c in cand_codes:
                r1 = float(fuzz.ratio(norm_code, c))
                r2 = float(fuzz.partial_ratio(norm_code, c)) if min(len(norm_code), len(c)) >= 4 else 0.0
                code_score = max(code_score, 0.7 * r1 + 0.3 * r2)

        desc_score = 0.0
        if norm_desc:
            cand_text = normalize_description(f"{item.get('brand', '')} {item.get('description', '')}")
            ts = float(fuzz.token_set_ratio(norm_desc, cand_text))
            tso = float(fuzz.token_sort_ratio(norm_desc, cand_text))
            # Token-set rewards shorthand subsets; token-sort penalizes unrelated noise
            desc_score = 0.72 * ts + 0.28 * tso

        if norm_code and norm_desc:
            best = max(code_score, desc_score * 0.95)
        elif norm_code:
            best = code_score
        else:
            best = desc_score

        if best > 25.0:
            scored.append((item["sku"], best))

    scored.sort(key=lambda x: x[1], reverse=True)
    hits: list[RetrieverHit] = []
    for idx, (sku, raw_s) in enumerate(scored[:limit], start=1):
        hits.append(RetrieverHit(sku=sku, rank=idx, raw_score=round(raw_s, 2), affinity=round(raw_s / 100.0, 4)))
    return hits
