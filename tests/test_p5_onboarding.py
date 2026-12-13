"""Unit & Criterion #10 tests for Phase P5: Prospect Onboarding CLI & all 4 source adapters."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import httpx
import pytest

from eval.catalogs import build_eval_catalog
from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.onboard.robots import PoliteHttpClient, RobotsBlockedError
from orderdesk.onboard.runner import onboard_prospect


def _write_csv_catalog(path: Path, items: list[dict]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["SKU", "Description", "Brand", "MPN", "GTIN", "UoM", "Pack Qty", "Price", "Category"])
        for it in items:
            w.writerow([
                it["sku"], it["description"], it.get("brand", ""), it.get("mpn", ""),
                it.get("gtin", ""), it.get("uom", "EA"), it.get("pack_qty", ""),
                it.get("price", ""), it.get("category", ""),
            ])
        # Duplicate row to test deduplication
        if items:
            w.writerow([items[0]["sku"], items[0]["description"], "", "", "", "EA", "", "", ""])
    return path


def _shopify_mock_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url == "https://shop.example.com" or url == "https://shop.example.com/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text='<html><head><meta property="og:image" content="https://shop.example.com/logo.png"></head></html>',
            )
        if "/products.json" in url:
            if "page=1" in url:
                return httpx.Response(
                    200,
                    json={
                        "products": [
                            {
                                "id": 101,
                                "title": "Blue Nitrile Exam Gloves 4 mil",
                                "vendor": "MedShield",
                                "product_type": "PPE",
                                "handle": "blue-nitrile-gloves",
                                "variants": [
                                    {"id": 1001, "sku": "SHP-GLV-L", "title": "Large / Case", "price": "68.50", "barcode": ""},
                                    {"id": 1002, "sku": "SHP-GLV-M", "title": "Medium / Case", "price": "68.50", "barcode": ""},
                                ],
                            },
                            {
                                "id": 102,
                                "title": "Clear Hand Stretch Wrap 18in x 1500ft 80 Gauge",
                                "vendor": "PackPro",
                                "product_type": "Packaging",
                                "handle": "stretch-wrap-18",
                                "variants": [
                                    {"id": 1003, "sku": "SHP-WRP-18", "title": "Default Title", "price": "14.50", "barcode": ""},
                                ],
                            },
                        ]
                    },
                )
            return httpx.Response(200, json={"products": []})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _woocommerce_mock_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if "/wp-json/wc/store/v1/products" in url:
            if "page=1" in url:
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 201,
                            "sku": "WOO-CUP-12",
                            "name": "White Paper Hot Coffee Cups 12 oz 1000/Case",
                            "permalink": "https://woo.example.com/product/cups-12oz",
                            "prices": {"price": "7400", "currency_minor_unit": 2},
                            "categories": [{"name": "Foodservice"}],
                        },
                        {
                            "id": 202,
                            "sku": "WOO-FOIL-18",
                            "name": "Heavy Duty Aluminum Foil Roll 18in x 500ft",
                            "permalink": "https://woo.example.com/product/foil-18",
                            "prices": {"price": "3800", "currency_minor_unit": 2},
                            "categories": [{"name": "Foodservice"}],
                        },
                    ],
                )
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _jsonld_mock_transport() -> httpx.MockTransport:
    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://ld.example.com/product/tape-2in</loc></url>"
        "<url><loc>https://ld.example.com/product/box-12x12</loc></url>"
        "</urlset>"
    )
    page1 = """<html><head><script type="application/ld+json">
    {"@context":"https://schema.org","@type":"Product","name":"Clear Acrylic Carton Tape 2in x 110yd 36/Case",
     "sku":"LD-TAPE-2","mpn":"SF-2110","brand":{"@type":"Brand","name":"SealFast"},
     "offers":{"@type":"Offer","price":"52.00"}}
    </script></head></html>"""
    page2 = """<html><head><script type="application/ld+json">
    {"@context":"https://schema.org","@type":"Product","name":"Corrugated Kraft Shipping Box 12in x 12in x 12in 25/Bundle",
     "sku":"LD-BOX-12","brand":"BoxCraft","offers":{"@type":"Offer","price":"24.75"}}
    </script></head></html>"""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url.endswith("/sitemap.xml"):
            return httpx.Response(200, text=sitemap)
        if url.endswith("/product/tape-2in"):
            return httpx.Response(200, headers={"content-type": "text/html"}, text=page1)
        if url.endswith("/product/box-12x12"):
            return httpx.Response(200, headers={"content-type": "text/html"}, text=page2)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_robots_txt_disallow_and_403_refusal() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow: /products.json\n")
        if "/secret" in str(request.url):
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(200, text="ok")

    with PoliteHttpClient(delay_seconds=0.0, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RobotsBlockedError):
            client.get("https://blocked.example.com/products.json")
        with pytest.raises(RobotsBlockedError):
            client.get("https://blocked.example.com/secret")


def test_criterion10_onboard_three_catalogs_under_15_min(tmp_path: Path) -> None:
    """Verify Criterion #10: onboarding 3 diverse catalogs (CSV, Shopify, WooCommerce + JSON-LD)
    completes well under 15 min each, builds FTS5 + bge-small embeddings, generates 3 sample POs,
    and writes timed onboard_report.json.
    """
    cfg = Settings(data_dir=tmp_path / "data", enable_semantic_embeddings=True)
    db = Database(cfg.db_path)
    eval_items, _ = build_eval_catalog()
    csv_path = _write_csv_catalog(tmp_path / "acme_pricelist.csv", eval_items)

    # Catalog 1: CSV price list (US)
    r1 = onboard_prospect(
        db=db,
        settings=cfg,
        company_name="Acme Industrial Supply",
        slug="acme-industrial",
        source=str(csv_path),
        locale="US",
        currency="USD",
    )
    assert r1["source_kind"] == "file"
    assert r1["catalog_size"] == len(eval_items)
    assert r1["quality_report"]["duplicates_merged"] == 1
    assert r1["embedded_count"] == len(eval_items)
    assert r1["passed_15min_sla"] is True
    assert Path(r1["report_path"]).exists()
    assert len(r1["samples"]) == 3

    # Catalog 2: Shopify public /products.json (UK/GBP)
    r2 = onboard_prospect(
        db=db,
        settings=cfg,
        company_name="Thames PPE Ltd",
        slug="thames-ppe",
        source="https://shop.example.com",
        locale="UK",
        currency="GBP",
        delay_seconds=0.0,
        http_transport=_shopify_mock_transport(),
    )
    assert r2["source_kind"] == "shopify"
    assert r2["catalog_size"] == 3
    assert r2["logo_url"] == "https://shop.example.com/logo.png"
    assert r2["passed_15min_sla"] is True

    # Catalog 3: WooCommerce Store API
    r3 = onboard_prospect(
        db=db,
        settings=cfg,
        company_name="Harbor Foodservice",
        slug="harbor-food",
        source="https://woo.example.com",
        locale="US",
        currency="USD",
        delay_seconds=0.0,
        http_transport=_woocommerce_mock_transport(),
    )
    assert r3["source_kind"] == "woocommerce"
    assert r3["catalog_size"] == 2
    assert r3["passed_15min_sla"] is True

    # Bonus Catalog 4: Sitemap + schema.org JSON-LD
    r4 = onboard_prospect(
        db=db,
        settings=cfg,
        company_name="Beacon Pack JSONLD",
        slug="beacon-jsonld",
        source="https://ld.example.com",
        locale="US",
        currency="USD",
        delay_seconds=0.0,
        http_transport=_jsonld_mock_transport(),
    )
    assert r4["source_kind"] == "jsonld"
    assert r4["catalog_size"] == 2
    assert r4["passed_15min_sla"] is True

    # Verify onboard_report.json content
    saved = json.loads(Path(r1["report_path"]).read_text(encoding="utf-8"))
    assert "step1_source_sec" in saved["timings_sec"]
    assert "step4_index_sec" in saved["timings_sec"]
    assert saved["projected_total_with_2min_check_sec"] <= 900.0
