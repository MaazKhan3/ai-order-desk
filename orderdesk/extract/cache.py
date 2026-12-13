"""SQLite-backed response cache keyed by sha256(file) + prompt_version + model."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from orderdesk.db import Database, utc_now_iso


@dataclass(frozen=True)
class CachedResponse:
    cache_key: str
    prompt_version: str
    model: str
    payload: dict[str, Any]
    input_tokens: int
    output_tokens: int


class ResponseCache:
    """Deterministic LLM response cache so repeated eval runs cost $0."""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def make_key(content_hash: str, prompt_version: str, model: str, scope: str = "po") -> str:
        raw = f"{scope}|{content_hash}|{prompt_version}|{model}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def get(self, cache_key: str, bypass: bool = False) -> CachedResponse | None:
        if bypass:
            return None
        conn = self.db.connect()
        try:
            row = conn.execute(
                "SELECT * FROM llm_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row:
                return None
            return CachedResponse(
                cache_key=row["cache_key"],
                prompt_version=row["prompt_version"],
                model=row["model"],
                payload=json.loads(row["response_json"]),
                input_tokens=int(row["input_tokens"]),
                output_tokens=int(row["output_tokens"]),
            )
        finally:
            conn.close()

    def put(
        self,
        cache_key: str,
        prompt_version: str,
        model: str,
        payload: dict[str, Any],
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO llm_cache (
                    cache_key, prompt_version, model, response_json,
                    input_tokens, output_tokens, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    response_json = excluded.response_json,
                    input_tokens = excluded.input_tokens,
                    output_tokens = excluded.output_tokens,
                    created_at = excluded.created_at
                """,
                (
                    cache_key,
                    prompt_version,
                    model,
                    json.dumps(payload),
                    int(input_tokens),
                    int(output_tokens),
                    utc_now_iso(),
                ),
            )
