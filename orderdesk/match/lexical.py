"""Tier 2 Retriever #1: SQLite FTS5 BM25 over description, brand, and attributes."""

from __future__ import annotations

import re
from dataclasses import dataclass

from orderdesk.db import Database

_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+")
_STOPWORDS = {
    "the", "and", "for", "with", "of", "in", "on", "to", "a", "an",
    "please", "send", "need", "want", "order", "item", "pcs", "ea", "cs", "bx", "pk",
}


@dataclass(frozen=True)
class RetrieverHit:
    sku: str
    rank: int          # 1-indexed
    raw_score: float
    affinity: float    # calibrated 0..1 strength


def _build_fts_query(query_text: str) -> tuple[str, list[str]]:
    raw_tokens = [t.lower() for t in _TOKEN_RE.findall(query_text)]
    tokens = [t for t in raw_tokens if len(t) >= 2 and t not in _STOPWORDS]
    if not tokens:
        tokens = [t for t in raw_tokens if t]
    # Deduplicate while preserving order
    unique = list(dict.fromkeys(tokens))[:16]
    if not unique:
        return "", []
    # Quote each token safely for FTS5 OR query
    fts_expr = " OR ".join(f'"{t}"' for t in unique)
    return fts_expr, unique


def search_lexical_bm25(
    db: Database,
    demo_slug: str,
    query_text: str,
    limit: int = 20,
) -> list[RetrieverHit]:
    """Query SQLite FTS5 BM25 and return top-N RetrieverHit with calibrated 0..1 affinity."""
    fts_expr, tokens = _build_fts_query(query_text)
    if not fts_expr:
        return []

    conn = db.connect()
    try:
        rows = conn.execute(
            """
            SELECT sku, description, brand, attributes, bm25(catalog_fts) AS bm25_score
            FROM catalog_fts
            WHERE catalog_fts MATCH ? AND demo_slug = ?
            ORDER BY bm25_score ASC
            LIMIT ?
            """,
            (fts_expr, demo_slug, limit),
        ).fetchall()
    except Exception:
        return []
    finally:
        conn.close()

    if not rows:
        return []

    # In SQLite FTS5, more negative bm25() = better match
    pos_scores = [max(0.0, -float(r["bm25_score"])) for r in rows]
    max_pos = max(pos_scores) if pos_scores else 1.0
    if max_pos <= 0:
        max_pos = 1.0

    hits: list[RetrieverHit] = []
    for idx, (row, pos_score) in enumerate(zip(rows, pos_scores), start=1):
        haystack = f"{row['description']} {row['brand']} {row['attributes']}".lower()
        hay_tokens = set(_TOKEN_RE.findall(haystack))
        # Token overlap coverage of meaningful query terms
        matched_cnt = sum(1 for t in tokens if t in hay_tokens or t in haystack)
        coverage = matched_cnt / max(1, len(tokens))
        # Combine BM25 strength (normalized saturating curve) with coverage
        bm25_strength = pos_score / (pos_score + 3.0)
        affinity = min(1.0, 0.55 * coverage + 0.45 * bm25_strength)
        hits.append(RetrieverHit(sku=row["sku"], rank=idx, raw_score=pos_score, affinity=round(affinity, 4)))

    return hits
