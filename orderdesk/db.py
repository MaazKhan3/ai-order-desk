"""SQLite database layer (WAL mode, FTS5 catalog search, cache, spend log, uploads)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS demos (
    slug TEXT PRIMARY KEY,
    company_name TEXT NOT NULL,
    locale TEXT NOT NULL DEFAULT 'US',
    currency TEXT NOT NULL DEFAULT 'USD',
    logo_url TEXT,
    catalog_size INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS catalog_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    demo_slug TEXT NOT NULL REFERENCES demos(slug) ON DELETE CASCADE,
    sku TEXT NOT NULL,
    sku_norm TEXT NOT NULL,
    description TEXT NOT NULL,
    brand TEXT NOT NULL DEFAULT '',
    mpn TEXT NOT NULL DEFAULT '',
    mpn_norm TEXT NOT NULL DEFAULT '',
    gtin TEXT NOT NULL DEFAULT '',
    gtin_norm TEXT NOT NULL DEFAULT '',
    uom TEXT NOT NULL DEFAULT 'EA',
    pack_qty INTEGER,
    sellable_uoms_json TEXT NOT NULL DEFAULT '["EA"]',
    conversions_json TEXT NOT NULL DEFAULT '{}',
    price TEXT,
    category TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    attributes_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(demo_slug, sku)
);

CREATE INDEX IF NOT EXISTS idx_catalog_sku_norm ON catalog_items(demo_slug, sku_norm);
CREATE INDEX IF NOT EXISTS idx_catalog_mpn_norm ON catalog_items(demo_slug, mpn_norm);
CREATE INDEX IF NOT EXISTS idx_catalog_gtin_norm ON catalog_items(demo_slug, gtin_norm);

CREATE VIRTUAL TABLE IF NOT EXISTS catalog_fts USING fts5(
    demo_slug UNINDEXED,
    sku UNINDEXED,
    description,
    brand,
    attributes,
    tokenize='porter unicode61'
);

CREATE TABLE IF NOT EXISTS customer_xref (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    demo_slug TEXT NOT NULL REFERENCES demos(slug) ON DELETE CASCADE,
    customer_id TEXT NOT NULL DEFAULT '*',
    customer_part_norm TEXT NOT NULL,
    customer_part_raw TEXT NOT NULL,
    sku TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(demo_slug, customer_id, customer_part_norm)
);

CREATE INDEX IF NOT EXISTS idx_xref_lookup
    ON customer_xref(demo_slug, customer_id, customer_part_norm);

CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key TEXT PRIMARY KEY,
    prompt_version TEXT NOT NULL,
    model TEXT NOT NULL,
    response_json TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS spend_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    tier TEXT NOT NULL,
    purpose TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd TEXT NOT NULL,
    demo_slug TEXT,
    doc_hash TEXT
);

CREATE TABLE IF NOT EXISTS uploads (
    id TEXT PRIMARY KEY,
    demo_slug TEXT NOT NULL,
    filename TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    input_type TEXT NOT NULL,
    po_number TEXT,
    status TEXT NOT NULL,
    result_json TEXT NOT NULL,
    storage_path TEXT,
    ip_address TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_uploads_demo_po ON uploads(demo_slug, po_number);
CREATE INDEX IF NOT EXISTS idx_uploads_expires ON uploads(expires_at);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    demo_slug TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_demo ON events(demo_slug, created_at);

CREATE TABLE IF NOT EXISTS rate_limits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket_key TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rate_limits_key ON rate_limits(bucket_key, created_at);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Thin, thread-safe-per-call SQLite manager using WAL mode."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    @contextmanager
    def transaction(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        conn = self.connect()
        try:
            conn.executescript(SCHEMA_SQL)
        finally:
            conn.close()

    # --- Demo & Catalog Helpers ---

    def upsert_demo(
        self,
        slug: str,
        company_name: str,
        locale: str = "US",
        currency: str = "USD",
        logo_url: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO demos (slug, company_name, locale, currency, logo_url, created_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    company_name = excluded.company_name,
                    locale = excluded.locale,
                    currency = excluded.currency,
                    logo_url = COALESCE(excluded.logo_url, demos.logo_url),
                    metadata_json = excluded.metadata_json
                """,
                (slug, company_name, locale, currency, logo_url, now, json.dumps(metadata or {})),
            )

    def get_demo(self, slug: str) -> dict[str, Any] | None:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM demos WHERE slug = ?", (slug,)).fetchone()
            if not row:
                return None
            data = dict(row)
            data["metadata"] = json.loads(data.pop("metadata_json", "{}"))
            return data
        finally:
            conn.close()

    def replace_catalog(self, demo_slug: str, items: list[dict[str, Any]]) -> int:
        """Replace all catalog rows and rebuild FTS5 rows for a demo."""
        with self.transaction() as conn:
            conn.execute("DELETE FROM catalog_items WHERE demo_slug = ?", (demo_slug,))
            conn.execute("DELETE FROM catalog_fts WHERE demo_slug = ?", (demo_slug,))
            for item in items:
                attrs = item.get("attributes") or {}
                sellable = item.get("sellable_uoms") or [item.get("uom", "EA")]
                conversions = item.get("conversions") or {}
                conn.execute(
                    """
                    INSERT INTO catalog_items (
                        demo_slug, sku, sku_norm, description, brand,
                        mpn, mpn_norm, gtin, gtin_norm, uom, pack_qty,
                        sellable_uoms_json, conversions_json, price,
                        category, url, attributes_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        demo_slug,
                        item["sku"],
                        item["sku_norm"],
                        item["description"],
                        item.get("brand", ""),
                        item.get("mpn", ""),
                        item.get("mpn_norm", ""),
                        item.get("gtin", ""),
                        item.get("gtin_norm", ""),
                        item.get("uom", "EA"),
                        item.get("pack_qty"),
                        json.dumps(sellable),
                        json.dumps(conversions),
                        str(item["price"]) if item.get("price") is not None else None,
                        item.get("category", ""),
                        item.get("url", ""),
                        json.dumps(attrs),
                    ),
                )
                attr_text = " ".join(f"{k}:{v}" for k, v in attrs.items() if v is not None)
                conn.execute(
                    """
                    INSERT INTO catalog_fts (demo_slug, sku, description, brand, attributes)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (demo_slug, item["sku"], item["description"], item.get("brand", ""), attr_text),
                )
            conn.execute(
                "UPDATE demos SET catalog_size = ? WHERE slug = ?",
                (len(items), demo_slug),
            )
        return len(items)

    def get_catalog_items(self, demo_slug: str) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT * FROM catalog_items WHERE demo_slug = ? ORDER BY id",
                (demo_slug,),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                d["sellable_uoms"] = json.loads(d.pop("sellable_uoms_json", '["EA"]'))
                d["conversions"] = json.loads(d.pop("conversions_json", "{}"))
                d["attributes"] = json.loads(d.pop("attributes_json", "{}"))
                result.append(d)
            return result
        finally:
            conn.close()

    def upsert_xref(
        self,
        demo_slug: str,
        customer_id: str,
        customer_part_norm: str,
        customer_part_raw: str,
        sku: str,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO customer_xref (
                    demo_slug, customer_id, customer_part_norm, customer_part_raw, sku, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(demo_slug, customer_id, customer_part_norm) DO UPDATE SET
                    sku = excluded.sku,
                    customer_part_raw = excluded.customer_part_raw,
                    created_at = excluded.created_at
                """,
                (demo_slug, customer_id, customer_part_norm, customer_part_raw, sku, now),
            )

    def log_event(self, demo_slug: str, event_type: str, payload: dict[str, Any] | None = None) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO events (demo_slug, event_type, payload_json, created_at) VALUES (?, ?, ?, ?)",
                (demo_slug, event_type, json.dumps(payload or {}), utc_now_iso()),
            )
