"""WooCommerce public Store API catalog fetcher (robots.txt respected)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from orderdesk.onboard.robots import PoliteHttpClient


def _woo_price(prices: dict[str, Any] | None) -> str:
    if not isinstance(prices, dict):
        return ""
    raw_p = prices.get("price")
    if raw_p is None or str(raw_p).strip() == "":
        return ""
    minor = int(prices.get("currency_minor_unit", 2) or 2)
    try:
        val = Decimal(str(raw_p)) / (Decimal(10) ** minor)
        return f"{val:.2f}"
    except Exception:
        return ""


def fetch_woocommerce_catalog(
    client: PoliteHttpClient,
    base_url: str,
    max_pages: int = 20,
    max_items: int = 5000,
) -> list[dict[str, Any]]:
    """Fetch public WooCommerce Store API products (v1 or unversioned)."""
    base = base_url.rstrip("/")
    endpoints = [f"{base}/wp-json/wc/store/v1/products", f"{base}/wp-json/wc/store/products"]

    active_ep: str | None = None
    first_batch: list[dict[str, Any]] = []
    for ep in endpoints:
        resp = client.get(f"{ep}?per_page=100&page=1")
        if resp.status_code == 200:
            try:
                data = resp.json()
                if isinstance(data, list) and data:
                    active_ep = ep
                    first_batch = data
                    break
            except Exception:
                continue

    if not active_ep:
        return []

    items: list[dict[str, Any]] = []

    def _ingest_batch(batch: list[dict[str, Any]]) -> None:
        for prod in batch:
            sku = str(prod.get("sku") or "").strip() or f"WOO-{prod.get('id')}"
            name = str(prod.get("name") or "").strip()
            cats = prod.get("categories") or []
            cat_name = str(cats[0].get("name") or "") if cats and isinstance(cats[0], dict) else ""
            items.append({
                "sku": sku,
                "description": name,
                "brand": "",
                "mpn": "",
                "gtin": "",
                "uom": "",
                "pack_qty": "",
                "price": _woo_price(prod.get("prices")),
                "category": cat_name,
                "url": str(prod.get("permalink") or base),
            })

    _ingest_batch(first_batch)
    if len(first_batch) < 100 or len(items) >= max_items:
        return items[:max_items]

    for page in range(2, max_pages + 1):
        resp = client.get(f"{active_ep}?per_page=100&page={page}")
        if resp.status_code != 200:
            break
        try:
            batch = resp.json()
        except Exception:
            break
        if not isinstance(batch, list) or not batch:
            break
        _ingest_batch(batch)
        if len(batch) < 100 or len(items) >= max_items:
            break

    return items[:max_items]
