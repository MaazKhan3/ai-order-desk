"""Tier 1 exact identifier lookup: Customer XRef -> Own SKU -> MPN -> GTIN (PLAN.md §5)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from orderdesk.db import Database
from orderdesk.extract.schema import MatchMethod
from orderdesk.match.normalize import (
     normalize_code,
     normalize_gtin,
     normalize_shorthand_xref_key,
     validate_gtin,
)


@dataclass(frozen=True)
class ExactLookupResult:
    item: dict[str, Any]
    method: MatchMethod
    matched_on: str


def exact_identifier_lookup(
    db: Database,
    demo_slug: str,
    raw_code: str | None,
    customer_id: str | None = None,
    catalog_by_sku: dict[str, dict[str, Any]] | None = None,
) -> ExactLookupResult | None:
    """Tier 1 exact lookup in strict priority order:
    1. Customer cross-reference table (customer-specific, then '*' wildcard)
    2. Our own SKU (sku_norm)
    3. Manufacturer part number (mpn_norm)
    4. GTIN/UPC with valid check digit (gtin_norm)
    """
    if not raw_code or not str(raw_code).strip():
        return None

    norm = normalize_code(raw_code)
    if not norm:
        return None

    conn = db.connect()
    try:
        # 1. Customer cross-reference table
        cust_keys = [customer_id.strip().lower(), "*"] if customer_id and customer_id.strip() else ["*"]
        for ckey in cust_keys:
            row = conn.execute(
                """
                SELECT sku FROM customer_xref
                WHERE demo_slug = ? AND LOWER(customer_id) = ? AND customer_part_norm = ?
                LIMIT 1
                """,
                (demo_slug, ckey, norm),
            ).fetchone()
            if row:
                sku = row["sku"]
                item = _fetch_item(conn, demo_slug, sku, catalog_by_sku)
                if item:
                    return ExactLookupResult(item=item, method=MatchMethod.EXACT_XREF, matched_on="customer_xref")

        # 2. Our own SKU
        row = conn.execute(
            "SELECT sku FROM catalog_items WHERE demo_slug = ? AND sku_norm = ? LIMIT 1",
            (demo_slug, norm),
        ).fetchone()
        if row:
            item = _fetch_item(conn, demo_slug, row["sku"], catalog_by_sku)
            if item:
                return ExactLookupResult(item=item, method=MatchMethod.EXACT_ID, matched_on="sku")

        # 3. Manufacturer part number (MPN)
        row = conn.execute(
            "SELECT sku FROM catalog_items WHERE demo_slug = ? AND mpn_norm != '' AND mpn_norm = ? LIMIT 1",
            (demo_slug, norm),
        ).fetchone()
        if row:
            item = _fetch_item(conn, demo_slug, row["sku"], catalog_by_sku)
            if item:
                return ExactLookupResult(item=item, method=MatchMethod.EXACT_ID, matched_on="mpn")

        # 4. GTIN / UPC (only if check digit is valid!)
        if validate_gtin(raw_code):
            gtin_digits = normalize_gtin(raw_code)
            gtin_norm = normalize_code(gtin_digits)
            row = conn.execute(
                """
                SELECT sku FROM catalog_items
                WHERE demo_slug = ? AND gtin_norm != '' AND (gtin = ? OR gtin_norm = ?)
                LIMIT 1
                """,
                (demo_slug, gtin_digits, gtin_norm),
            ).fetchone()
            if row:
                item = _fetch_item(conn, demo_slug, row["sku"], catalog_by_sku)
                if item:
                    return ExactLookupResult(item=item, method=MatchMethod.EXACT_ID, matched_on="gtin")

        return None
    finally:
        conn.close()


def description_xref_lookup(
    db: Database,
    demo_slug: str,
    raw_description: str | None,
    customer_id: str | None = None,
    catalog_by_sku: dict[str, dict[str, Any]] | None = None,
) -> ExactLookupResult | None:
    """Fallback customer_xref lookup keyed on normalized shorthand description (`DESC:...`)."""
    desc_key = normalize_shorthand_xref_key(raw_description)
    if not desc_key:
        return None

    conn = db.connect()
    try:
        cust_keys = [customer_id.strip().lower(), "*"] if customer_id and customer_id.strip() else ["*"]
        for ckey in cust_keys:
            row = conn.execute(
                """
                SELECT sku FROM customer_xref
                WHERE demo_slug = ? AND LOWER(customer_id) = ? AND customer_part_norm = ?
                LIMIT 1
                """,
                (demo_slug, ckey, desc_key),
            ).fetchone()
            if row:
                item = _fetch_item(conn, demo_slug, row["sku"], catalog_by_sku)
                if item:
                    return ExactLookupResult(
                        item=item,
                        method=MatchMethod.EXACT_XREF,
                        matched_on="customer_xref_desc",
                    )
        return None
    finally:
        conn.close()


def _fetch_item(
    conn: Any,
    demo_slug: str,
    sku: str,
    catalog_by_sku: dict[str, dict[str, Any]] | None,
) -> dict[str, Any] | None:
    if catalog_by_sku is not None and sku in catalog_by_sku:
        return catalog_by_sku[sku]
    import json

    row = conn.execute(
        "SELECT * FROM catalog_items WHERE demo_slug = ? AND sku = ? LIMIT 1",
        (demo_slug, sku),
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["sellable_uoms"] = json.loads(d.pop("sellable_uoms_json", '["EA"]'))
    d["conversions"] = json.loads(d.pop("conversions_json", "{}"))
    d["attributes"] = json.loads(d.pop("attributes_json", "{}"))
    return d
