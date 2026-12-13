"""Reciprocal Rank Fusion (k=60) + attribute-aware scoring (PLAN.md §5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from orderdesk.match.attributes import AttributeComparison, compare_attributes, extract_attributes
from orderdesk.match.lexical import RetrieverHit


@dataclass
class FusedCandidate:
    sku: str
    item: dict[str, Any]
    rrf_raw: float
    rrf_norm: float
    fused_score: float
    bm25_rank: int | None = None
    code_rank: int | None = None
    semantic_rank: int | None = None
    bm25_affinity: float = 0.0
    code_affinity: float = 0.0
    semantic_affinity: float = 0.0
    top1_agreement_count: int = 0
    attr_comparison: AttributeComparison = field(default_factory=AttributeComparison)


def fuse_candidates(
    catalog_by_sku: dict[str, dict[str, Any]],
    po_text: str,
    bm25_hits: list[RetrieverHit],
    code_hits: list[RetrieverHit],
    semantic_hits: list[RetrieverHit],
    k: int = 60,
    top_n: int = 20,
) -> list[FusedCandidate]:
    """Combine BM25, rapidfuzz, and semantic hits with RRF (k=60) + Tier 3 attribute gate."""
    bm25_map = {h.sku: h for h in bm25_hits}
    code_map = {h.sku: h for h in code_hits}
    sem_map = {h.sku: h for h in semantic_hits}

    active_lists = [lst for lst in (bm25_hits, code_hits, semantic_hits) if lst]
    if not active_lists:
        return []

    max_rrf = len(active_lists) / float(k + 1)

    all_skus = set(bm25_map) | set(code_map) | set(sem_map)
    # Step 1: pure RRF to select top_n candidates
    rrf_scored: list[tuple[str, float]] = []
    for sku in all_skus:
        if sku not in catalog_by_sku:
            continue
        r_score = 0.0
        if sku in bm25_map:
            r_score += 1.0 / (k + bm25_map[sku].rank)
        if sku in code_map:
            r_score += 1.0 / (k + code_map[sku].rank)
        if sku in sem_map:
            r_score += 1.0 / (k + sem_map[sku].rank)
        rrf_scored.append((sku, r_score))

    rrf_scored.sort(key=lambda x: x[1], reverse=True)
    top_rrf = rrf_scored[:top_n]

    # Step 2: extract PO attributes once and run Tier 3 attribute gate + calibrated 0..1 fusion
    po_attrs = extract_attributes(po_text)

    bm25_top1 = bm25_hits[0].sku if bm25_hits else None
    code_top1 = code_hits[0].sku if code_hits else None
    sem_top1 = semantic_hits[0].sku if semantic_hits else None

    fused: list[FusedCandidate] = []
    for sku, rrf_raw in top_rrf:
        item = catalog_by_sku[sku]
        cat_attrs = item.get("attributes") or extract_attributes(item.get("description", ""))
        comp = compare_attributes(po_attrs, cat_attrs)

        b_hit = bm25_map.get(sku)
        c_hit = code_map.get(sku)
        s_hit = sem_map.get(sku)

        rrf_norm = rrf_raw / max_rrf if max_rrf > 0 else 0.0

        # Affinity across active retrievers
        aff_values: list[float] = []
        if bm25_hits:
            aff_values.append(b_hit.affinity if b_hit else 0.0)
        if code_hits:
            aff_values.append(c_hit.affinity if c_hit else 0.0)
        if semantic_hits:
            aff_values.append(s_hit.affinity if s_hit else 0.0)
        mean_affinity = sum(aff_values) / max(1, len(aff_values))

        # Rank-decayed agreement bonus (separates #1 from #2 meaningfully when retrievers agree)
        top1_count = sum(1 for t in (bm25_top1, code_top1, sem_top1) if t == sku)
        agreement_ratio = top1_count / max(1, len(active_lists))

        # Attribute boost / conflict penalty
        attr_bonus = 0.0
        if comp.po_attr_count > 0:
            match_ratio = len(comp.matched) / comp.po_attr_count
            attr_bonus = 0.14 * match_ratio
        conflict_penalty = 0.32 * len(comp.conflicts)

        # Calibrated score in [0.0, 1.0]
        score = (0.28 * rrf_norm) + (0.50 * mean_affinity) + (0.14 * agreement_ratio) + attr_bonus - conflict_penalty
        score = max(0.0, min(1.0, round(score, 4)))

        fused.append(
            FusedCandidate(
                sku=sku,
                item=item,
                rrf_raw=round(rrf_raw, 6),
                rrf_norm=round(rrf_norm, 4),
                fused_score=score,
                bm25_rank=b_hit.rank if b_hit else None,
                code_rank=c_hit.rank if c_hit else None,
                semantic_rank=s_hit.rank if s_hit else None,
                bm25_affinity=b_hit.affinity if b_hit else 0.0,
                code_affinity=c_hit.affinity if c_hit else 0.0,
                semantic_affinity=s_hit.affinity if s_hit else 0.0,
                top1_agreement_count=top1_count,
                attr_comparison=comp,
            )
        )

    # Sort primarily by fused_score desc, then fewer conflicts, then rrf_raw desc
    fused.sort(key=lambda c: (-c.fused_score, len(c.attr_comparison.conflicts), -c.rrf_raw))
    return fused
