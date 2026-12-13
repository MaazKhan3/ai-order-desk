"""Shopify public /products.json paginated catalog fetcher (robots.txt respected)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

from orderdesk.onboard.robots import PoliteHttpClient


def _strip_html(raw: str | None) -> str:
    if not raw:
        return ""
    return re.sub(r"<[^>]+>", " ", raw)


def fetch_shopify_catalog(
    client: PoliteHttpClient,
    base_url: str,
    max_pages: int = 20,
    max_items: int = 5000,
) -> list[dict[str, Any]]:
    """Fetch public Shopify /products.json pages and expand variants into catalog items."""
    base = base_url.rstrip("/")
    items: list[dict[str, Any]] = []

    for page in range(1, max_pages + 1):
        url = f"{base}/products.json?limit=250&page={page}"
        resp = client.get(url)
        if resp.status_code != 200:
            break
        try:
            payload = resp.json()
        except Exception:
            break
        products = payload.get("products") if isinstance(payload, dict) else None
        if not products:
            break

        for prod in products:
            title = str(prod.get("title") or "").strip()
            vendor = str(prod.get("vendor") or "").strip()
            ptype = str(prod.get("product_type") or "").strip()
            handle = str(prod.get("handle") or "").strip()
            prod_url = urljoin(base + "/", f"products/{handle}") if handle else base

            variants = prod.get("variants") or []
            if not variants:
                continue
            for v in variants:
                sku = str(v.get("sku") or "").strip() or f"SHOP-{v.get('id') or prod.get('id')}"
                v_title = str(v.get("title") or "").strip()
                desc = title if (not v_title or v_title.lower() == "default title") else f"{title} {v_title}"
                items.append({
                    "sku": sku,
                    "description": desc.strip(),
                    "brand": vendor,
                    "mpn": "",
                    "gtin": str(v.get("barcode") or "").strip(),
                    "uom": "",
                    "pack_qty": "",
                    "price": str(v.get("price") or "").strip(),
                    "category": ptype,
                    "url": prod_url,
                })
                if len(items) >= max_items:
                    return items

        if len(products) < 250:
            break

    return items
