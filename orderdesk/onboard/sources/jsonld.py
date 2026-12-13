"""Sitemap + schema.org Product JSON-LD public catalog extractor (robots.txt respected)."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from orderdesk.onboard.robots import PoliteHttpClient


def _extract_product_nodes(obj: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(obj, list):
        for el in obj:
            found.extend(_extract_product_nodes(el))
    elif isinstance(obj, dict):
        typ = obj.get("@type")
        is_prod = typ == "Product" or (isinstance(typ, list) and "Product" in typ)
        if is_prod:
            found.append(obj)
        if "@graph" in obj:
            found.extend(_extract_product_nodes(obj["@graph"]))
    return found


def parse_jsonld_products(html: str, page_url: str) -> list[dict[str, Any]]:
    """Extract schema.org Product entries from JSON-LD scripts inside an HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    items: list[dict[str, Any]] = []

    for script in soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)}):
        raw = script.string or script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        for node in _extract_product_nodes(data):
            name = str(node.get("name") or "").strip()
            sku = str(node.get("sku") or node.get("productID") or "").strip()
            mpn = str(node.get("mpn") or "").strip()
            gtin = str(
                node.get("gtin13") or node.get("gtin12") or node.get("gtin14")
                or node.get("gtin8") or node.get("gtin") or ""
            ).strip()
            brand_val = node.get("brand")
            brand = str(brand_val.get("name") or "") if isinstance(brand_val, dict) else str(brand_val or "")
            category = str(node.get("category") or "").strip()

            offers = node.get("offers")
            price = ""
            if isinstance(offers, list) and offers:
                offers = offers[0]
            if isinstance(offers, dict):
                price = str(offers.get("price") or offers.get("lowPrice") or "").strip()

            if not sku and not name:
                continue
            items.append({
                "sku": sku or mpn or f"PROD-{abs(hash(name)) % 100000}",
                "description": name,
                "brand": brand.strip(),
                "mpn": mpn,
                "gtin": gtin,
                "uom": "",
                "pack_qty": "",
                "price": price,
                "category": category,
                "url": str(node.get("url") or page_url),
            })
    return items


def _discover_urls_from_sitemap(client: PoliteHttpClient, base_url: str, max_urls: int = 60) -> list[str]:
    base = base_url.rstrip("/")
    urls: list[str] = []
    try:
        resp = client.get(f"{base}/sitemap.xml")
        if resp.status_code != 200:
            return []
        root = ET.fromstring(resp.text)
        locs = [el.text.strip() for el in root.iter() if el.tag.endswith("loc") and el.text]
        # Prefer product URLs if present
        prod_locs = [u for u in locs if any(k in u.lower() for k in ("/product", "/item", "/sku", "/p/", "/catalog"))]
        chosen = prod_locs if prod_locs else locs
        urls = chosen[:max_urls]
    except Exception:
        return []
    return urls


def fetch_jsonld_catalog(
    client: PoliteHttpClient,
    base_url: str,
    max_pages: int = 40,
) -> list[dict[str, Any]]:
    """Crawl sitemap.xml (or homepage) politely and parse schema.org Product JSON-LD."""
    urls = _discover_urls_from_sitemap(client, base_url, max_urls=max_pages)
    if not urls:
        urls = [base_url]

    items: list[dict[str, Any]] = []
    for u in urls[:max_pages]:
        try:
            resp = client.get(u)
            if resp.status_code != 200:
                continue
            items.extend(parse_jsonld_products(resp.text, page_url=u))
        except Exception:
            continue
    return items
