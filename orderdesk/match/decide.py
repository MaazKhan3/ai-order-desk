"""Tier 4 strict SKU matching orchestrator with FUZZY_AUTO_ACCEPT kill switch (PLAN.md §5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.extract.schema import MatchMethod, SkuSuggestion
from orderdesk.match.codes import detect_code_near_miss, search_code_fuzzy
from orderdesk.match.crossref import description_xref_lookup, exact_identifier_lookup
from orderdesk.match.fuse import FusedCandidate, fuse_candidates
from orderdesk.match.lexical import search_lexical_bm25
from orderdesk.match.normalize import DESC_XREF_PREFIX
from orderdesk.match.semantic import SemanticIndex
from orderdesk.validate.reasons import ReasonCode


@dataclass
class MatchDecision:
    matched_sku: str | None = None
    matched_item: dict[str, Any] | None = None
    method: MatchMethod = MatchMethod.UNMATCHED
    score: float | None = None
    reason_codes: list[ReasonCode] = field(default_factory=list)
    suggestions: list[SkuSuggestion] = field(default_factory=list)
    retriever_top1: dict[str, str | None] = field(default_factory=dict)


def _to_suggestion(cand: FusedCandidate) -> SkuSuggestion:
    return SkuSuggestion(
        sku=cand.sku,
        description=cand.item.get("description", ""),
        uom=cand.item.get("uom", "EA"),
        price=cand.item.get("price"),
        fused_score=cand.fused_score,
        bm25_rank=cand.bm25_rank,
        code_rank=cand.code_rank,
        semantic_rank=cand.semantic_rank,
        matched_attributes=list(cand.attr_comparison.matched),
        conflicting_attributes=list(cand.attr_comparison.conflicts),
        missing_attributes=list(cand.attr_comparison.missing_on_candidate),
        why_chips=cand.attr_comparison.why_chips,
    )


class SkuMatcher:
    """Full 4-tier deterministic SKU matcher."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        semantic_index: SemanticIndex | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.semantic_index = semantic_index or SemanticIndex(
            demos_dir=settings.demos_dir,
            model_name=settings.embedding_model,
        )

    def _load_xref_codes(self, demo_slug: str) -> list[tuple[str, str]]:
        conn = self.db.connect()
        try:
            rows = conn.execute(
                "SELECT customer_part_norm, sku FROM customer_xref WHERE demo_slug = ?",
                (demo_slug,),
            ).fetchall()
            return [
                (r["customer_part_norm"], r["sku"])
                for r in rows
                if not str(r["customer_part_norm"]).startswith(DESC_XREF_PREFIX)
            ]
        finally:
            conn.close()

    def match_line(
        self,
        demo_slug: str,
        customer_part_number: str | None,
        description: str | None,
        customer_id: str | None = None,
        catalog_items: list[dict[str, Any]] | None = None,
        catalog_by_sku: dict[str, dict[str, Any]] | None = None,
    ) -> MatchDecision:
        if catalog_items is None:
            catalog_items = self.db.get_catalog_items(demo_slug)
        if catalog_by_sku is None:
            catalog_by_sku = {item["sku"]: item for item in catalog_items}

        # --- TIER 1: Exact Identifier Lookup ---
        exact = exact_identifier_lookup(
            db=self.db,
            demo_slug=demo_slug,
            raw_code=customer_part_number,
            customer_id=customer_id,
            catalog_by_sku=catalog_by_sku,
        )
        if exact is not None:
            return MatchDecision(
                matched_sku=exact.item["sku"],
                matched_item=exact.item,
                method=exact.method,
                score=1.0,
                reason_codes=[],
                suggestions=[],
                retriever_top1={"exact": exact.item["sku"]},
            )

        # Fallback to saved shorthand description XRef when no part number was supplied
        if not (customer_part_number and str(customer_part_number).strip()):
            desc_exact = description_xref_lookup(
                db=self.db,
                demo_slug=demo_slug,
                raw_description=description,
                customer_id=customer_id,
                catalog_by_sku=catalog_by_sku,
            )
            if desc_exact is not None:
                return MatchDecision(
                    matched_sku=desc_exact.item["sku"],
                    matched_item=desc_exact.item,
                    method=desc_exact.method,
                    score=1.0,
                    reason_codes=[],
                    suggestions=[],
                    retriever_top1={"exact": desc_exact.item["sku"]},
                )

        # Check near-miss code rule BEFORE fuzzy auto-accept!
        # PLAN.md §5: A near-miss code (e.g. ABC-1001 vs ABC-1007) is NEVER green.
        xref_codes = self._load_xref_codes(demo_slug)
        is_near_miss, near_miss_ranked = detect_code_near_miss(
            raw_code=customer_part_number,
            catalog_items=catalog_items,
            xref_codes=xref_codes,
        )

        # --- TIER 2: Candidate Generation (3 parallel retrievers) ---
        query_text = " ".join(p for p in (customer_part_number, description) if p).strip()
        if not query_text:
            return MatchDecision(reason_codes=[ReasonCode.SKU_UNMATCHED])

        bm25_hits = search_lexical_bm25(self.db, demo_slug, query_text, limit=20)
        code_hits = search_code_fuzzy(catalog_items, customer_part_number, description, limit=20)
        sem_hits = (
            self.semantic_index.search(demo_slug, query_text, limit=20)
            if self.settings.enable_semantic_embeddings
            else []
        )

        retriever_top1 = {
            "bm25": bm25_hits[0].sku if bm25_hits else None,
            "code": code_hits[0].sku if code_hits else None,
            "semantic": sem_hits[0].sku if sem_hits else None,
        }

        # --- TIER 3: RRF Fusion + Attribute Gate ---
        fused = fuse_candidates(
            catalog_by_sku=catalog_by_sku,
            po_text=description or query_text,
            bm25_hits=bm25_hits,
            code_hits=code_hits,
            semantic_hits=sem_hits,
            k=self.settings.rrf_k,
            top_n=20,
        )

        # If near-miss detected, prioritize near-miss SKUs in top-3 suggestions and NEVER auto-accept
        if is_near_miss:
            fused_by_sku = {c.sku: c for c in fused}
            suggestions: list[SkuSuggestion] = []
            seen: set[str] = set()
            for nm_sku, nm_ratio in near_miss_ranked:
                if nm_sku in fused_by_sku:
                    sugg = _to_suggestion(fused_by_sku[nm_sku])
                    sugg.why_chips.insert(0, f"⚠ code similarity {nm_ratio:.0f}%")
                    suggestions.append(sugg)
                    seen.add(nm_sku)
                elif nm_sku in catalog_by_sku:
                    it = catalog_by_sku[nm_sku]
                    suggestions.append(
                        SkuSuggestion(
                            sku=nm_sku,
                            description=it.get("description", ""),
                            uom=it.get("uom", "EA"),
                            price=it.get("price"),
                            fused_score=round(nm_ratio / 100.0, 4),
                            why_chips=[f"⚠ code similarity {nm_ratio:.0f}%"],
                        )
                    )
                    seen.add(nm_sku)
                if len(suggestions) >= 3:
                    break
            for c in fused:
                if c.sku not in seen and len(suggestions) < 3:
                    suggestions.append(_to_suggestion(c))
                    seen.add(c.sku)
            return MatchDecision(
                matched_sku=None,
                matched_item=None,
                method=MatchMethod.UNMATCHED,
                score=fused[0].fused_score if fused else None,
                reason_codes=[ReasonCode.SKU_CODE_NEAR_MISS],
                suggestions=suggestions[:3],
                retriever_top1=retriever_top1,
            )

        if not fused:
            return MatchDecision(
                reason_codes=[ReasonCode.SKU_UNMATCHED],
                retriever_top1=retriever_top1,
            )

        top1 = fused[0]
        top2 = fused[1] if len(fused) > 1 else None
        margin = round(top1.fused_score - (top2.fused_score if top2 else 0.0), 4)
        top3_suggestions = [_to_suggestion(c) for c in fused[:3]]

        # Check if an explicit attribute conflict blocks the best lexical/semantic candidate
        has_attr_conflict = len(top1.attr_comparison.conflicts) > 0
        if not has_attr_conflict:
            # Also detect when the candidate that ranked #1 BEFORE attribute penalty conflicted!
            # i.e. top1_agreement_count == 0 on current top1, while a conflicted candidate had high retriever agreement
            for cand in fused[:5]:
                if cand.attr_comparison.conflicts and cand.top1_agreement_count >= 2:
                    has_attr_conflict = True
                    break

        # --- TIER 4: Strict Decision Rules + Kill Switch ---
        if not self.settings.fuzzy_auto_accept:
            reasons = [ReasonCode.SKU_ATTR_CONFLICT] if has_attr_conflict else [ReasonCode.SKU_UNMATCHED]
            return MatchDecision(
                matched_sku=None,
                matched_item=None,
                method=MatchMethod.UNMATCHED,
                score=top1.fused_score,
                reason_codes=reasons,
                suggestions=top3_suggestions,
                retriever_top1=retriever_top1,
            )

        # Required conditions (ALL must hold for FUZZY_STRICT):
        # 1. Fused score of top-1 >= fuzzy_min_score (0.85)
        # 2. Margin over #2 >= fuzzy_min_margin (0.15)
        # 3. Attribute conflicts == 0 (and no top-agreed candidate conflicted!)
        # 4. Positively matched attributes >= 2 when PO line has >= 2 attributes
        # 5. Independent agreement: top-1 is same in >= 2 retrievers (or all active if <2 active)
        active_retrievers = sum(1 for v in retriever_top1.values() if v is not None)
        min_agree = min(self.settings.fuzzy_min_retriever_agreement, max(1, active_retrievers))

        attr_req_ok = (
            len(top1.attr_comparison.matched) >= self.settings.fuzzy_min_attr_matches
            if top1.attr_comparison.po_attr_count >= self.settings.fuzzy_min_attr_matches
            else True
        )

        # If customer supplied a completely unknown part number AND top1 isn't strongly supported, don't accept weakly
        passed_strict = (
            top1.fused_score >= self.settings.fuzzy_min_score
            and margin >= self.settings.fuzzy_min_margin
            and len(top1.attr_comparison.conflicts) == 0
            and not has_attr_conflict
            and attr_req_ok
            and top1.top1_agreement_count >= min_agree
        )

        if passed_strict:
            return MatchDecision(
                matched_sku=top1.sku,
                matched_item=top1.item,
                method=MatchMethod.FUZZY_STRICT,
                score=top1.fused_score,
                reason_codes=[],
                suggestions=top3_suggestions,
                retriever_top1=retriever_top1,
            )

        reasons = [ReasonCode.SKU_ATTR_CONFLICT] if has_attr_conflict else [ReasonCode.SKU_UNMATCHED]
        return MatchDecision(
            matched_sku=None,
            matched_item=None,
            method=MatchMethod.UNMATCHED,
            score=top1.fused_score,
            reason_codes=reasons,
            suggestions=top3_suggestions,
            retriever_top1=retriever_top1,
        )
