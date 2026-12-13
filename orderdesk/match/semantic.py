"""Tier 2 Retriever #3: Lazy-loaded fastembed (BAAI/bge-small-en-v1.5 ONNX CPU) + NumPy cosine."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import numpy as np

from orderdesk.match.lexical import RetrieverHit

logger = logging.getLogger(__name__)

_EMBEDDER_LOCK = threading.Lock()
_EMBEDDER_CACHE: dict[str, Any] = {}


def _get_embedder(model_name: str) -> Any:
    """Lazy-load fastembed TextEmbedding once per process (Locked Decision #4 for Railway Free RAM)."""
    with _EMBEDDER_LOCK:
        if model_name not in _EMBEDDER_CACHE:
            from fastembed import TextEmbedding

            logger.info("Lazy-loading fastembed model %s (ONNX CPU)...", model_name)
            _EMBEDDER_CACHE[model_name] = TextEmbedding(model_name=model_name)
        return _EMBEDDER_CACHE[model_name]


class SemanticIndex:
    """Stores catalog embeddings per demo slug in .npz and performs brute-force NumPy cosine search."""

    def __init__(self, demos_dir: Path, model_name: str = "BAAI/bge-small-en-v1.5") -> None:
        self.demos_dir = Path(demos_dir)
        self.model_name = model_name
        self._mem_cache: dict[str, tuple[list[str], np.ndarray]] = {}

    def _index_path(self, demo_slug: str) -> Path:
        return self.demos_dir / demo_slug / "embeddings.npz"

    @staticmethod
    def _item_text(item: dict[str, Any]) -> str:
        attrs = item.get("attributes") or {}
        attr_str = " ".join(f"{k} {v}" for k, v in attrs.items() if v is not None)
        parts = [
            item.get("brand", ""),
            item.get("description", ""),
            item.get("category", ""),
            item.get("uom", ""),
            attr_str,
        ]
        return " ".join(p for p in parts if p).strip()

    def build_index(self, demo_slug: str, catalog_items: list[dict[str, Any]]) -> int:
        """Compute and persist L2-normalized float32 embeddings for all items in a catalog."""
        if not catalog_items:
            return 0
        embedder = _get_embedder(self.model_name)
        skus = [item["sku"] for item in catalog_items]
        texts = [self._item_text(item) for item in catalog_items]
        vecs = np.asarray(list(embedder.embed(texts)), dtype=np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        vecs = vecs / norms

        out_path = self._index_path(demo_slug)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(out_path, skus=np.asarray(skus, dtype=object), vectors=vecs)
        self._mem_cache[demo_slug] = (skus, vecs)
        return len(skus)

    def _load(self, demo_slug: str) -> tuple[list[str], np.ndarray] | None:
        if demo_slug in self._mem_cache:
            return self._mem_cache[demo_slug]
        path = self._index_path(demo_slug)
        if not path.exists():
            return None
        data = np.load(path, allow_pickle=True)
        skus = [str(s) for s in data["skus"].tolist()]
        vecs = np.asarray(data["vectors"], dtype=np.float32)
        self._mem_cache[demo_slug] = (skus, vecs)
        return skus, vecs

    def invalidate(self, demo_slug: str) -> None:
        self._mem_cache.pop(demo_slug, None)

    def search(self, demo_slug: str, query_text: str, limit: int = 20) -> list[RetrieverHit]:
        """Embed query on CPU and run brute-force cosine similarity against stored catalog matrix."""
        if not query_text or not query_text.strip():
            return []
        loaded = self._load(demo_slug)
        if loaded is None:
            return []
        skus, vecs = loaded
        if len(skus) == 0:
            return []

        embedder = _get_embedder(self.model_name)
        q_vec = np.asarray(next(iter(embedder.embed([query_text.strip()]))), dtype=np.float32)
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm == 0.0:
            return []
        q_vec = q_vec / q_norm

        sims = vecs @ q_vec  # cosine similarities in [-1, 1]
        top_k = min(limit, len(skus))
        top_idx = np.argsort(-sims)[:top_k]

        hits: list[RetrieverHit] = []
        for rank, idx in enumerate(top_idx, start=1):
            sim = float(sims[int(idx)])
            # Map cosine sim cleanly into [0, 1] (bge-small scores ~0.55 for unrelated, ~0.82-0.96 for matches)
            affinity = max(0.0, min(1.0, (sim - 0.35) / 0.60))
            hits.append(RetrieverHit(sku=skus[int(idx)], rank=rank, raw_score=round(sim, 4), affinity=round(affinity, 4)))
        return hits
