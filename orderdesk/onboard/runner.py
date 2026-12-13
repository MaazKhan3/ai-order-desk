"""End-to-end prospect onboarding orchestrator writing timed onboard_report.json (PLAN.md §6)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from orderdesk.config import Settings
from orderdesk.db import Database, utc_now_iso
from orderdesk.match.semantic import SemanticIndex
from orderdesk.onboard.enrich import normalize_and_enrich_catalog
from orderdesk.onboard.robots import PoliteHttpClient, RobotsBlockedError
from orderdesk.onboard.samples import generate_demo_samples
from orderdesk.onboard.sources.file import load_catalog_from_file
from orderdesk.onboard.sources.jsonld import fetch_jsonld_catalog
from orderdesk.onboard.sources.shopify import fetch_shopify_catalog
from orderdesk.onboard.sources.woocommerce import fetch_woocommerce_catalog

FOUNDER_VISUAL_CHECK_SECONDS = 120.0  # PLAN.md §6 Step 7 (2 min manual check included in 15-min SLA)
SLA_MAX_SECONDS = 15 * 60.0  # 900s = 15 min


def sanitize_slug(slug: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\-]+", "-", slug.strip().lower()).strip("-")
    if not cleaned:
        raise ValueError("Slug must contain letters or digits.")
    return cleaned


def onboard_prospect(
    db: Database,
    settings: Settings,
    company_name: str,
    slug: str,
    source: str,
    locale: str = "US",
    currency: str = "USD",
    logo_url: str | None = None,
    delay_seconds: float = 1.0,
    max_pages: int = 20,
    http_transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Run all 6 automated onboarding steps, persist demo + indexes + samples, and emit onboard_report.json."""
    t_start = time.perf_counter()
    clean_slug = sanitize_slug(slug)
    loc = locale.upper()
    cur = currency.upper()
    timings: dict[str, float] = {}
    source_kind = "unknown"
    discovered_logo = logo_url

    # --- Step 1: Source catalog ---
    t0 = time.perf_counter()
    is_url = source.lower().startswith(("http://", "https://"))
    raw_rows: list[dict[str, Any]] = []
    source_notes: list[str] = []

    if not is_url:
        raw_rows = load_catalog_from_file(Path(source))
        source_kind = "file"
    else:
        with PoliteHttpClient(delay_seconds=delay_seconds, transport=http_transport) as client:
            if not discovered_logo:
                discovered_logo = client.discover_logo_url(source)

            # Try Shopify -> WooCommerce -> Sitemap+JSON-LD in PLAN.md §6 order
            for adapter_name, fn in (
                ("shopify", lambda: fetch_shopify_catalog(client, source, max_pages=max_pages)),
                ("woocommerce", lambda: fetch_woocommerce_catalog(client, source, max_pages=max_pages)),
                ("jsonld", lambda: fetch_jsonld_catalog(client, source, max_pages=max_pages)),
            ):
                try:
                    rows = fn()
                    if rows:
                        raw_rows = rows
                        source_kind = adapter_name
                        break
                    source_notes.append(f"{adapter_name}: 0 products")
                except RobotsBlockedError as exc:
                    source_notes.append(f"{adapter_name}: blocked ({exc})")
                    continue
                except Exception as exc:
                    source_notes.append(f"{adapter_name}: error ({exc})")
                    continue

        if not raw_rows:
            raise RuntimeError(
                f"Could not source catalog from {source} ({'; '.join(source_notes)}). "
                "Site may block bots or lack public product feeds — export a CSV/XLSX price list and run with --source <file>."
            )

    timings["step1_source_sec"] = round(time.perf_counter() - t0, 3)

    # --- Steps 2 & 3: Normalize & Enrich ---
    t0 = time.perf_counter()
    enriched = normalize_and_enrich_catalog(raw_rows)
    if not enriched.items:
        raise ValueError("Catalog contained 0 usable items after normalization.")
    timings["step2_3_normalize_enrich_sec"] = round(time.perf_counter() - t0, 3)

    # --- Step 4: Persist & Index (SQLite FTS5 + bge-small ONNX embeddings) ---
    t0 = time.perf_counter()
    demo_dir = settings.demos_dir / clean_slug
    demo_dir.mkdir(parents=True, exist_ok=True)
    db.upsert_demo(
        slug=clean_slug,
        company_name=company_name,
        locale=loc,
        currency=cur,
        logo_url=discovered_logo,
        metadata={"source": source, "source_kind": source_kind, "quality": enriched.quality_report},
    )
    count = db.replace_catalog(clean_slug, enriched.items)

    embedded_count = 0
    if settings.enable_semantic_embeddings:
        sem_idx = SemanticIndex(demos_dir=settings.demos_dir, model_name=settings.embedding_model)
        embedded_count = sem_idx.build_index(clean_slug, db.get_catalog_items(clean_slug))
    timings["step4_index_sec"] = round(time.perf_counter() - t0, 3)

    # --- Step 5: Sample POs in customer language ---
    t0 = time.perf_counter()
    samples_dir = demo_dir / "samples"
    samples_manifest = generate_demo_samples(
        slug=clean_slug,
        company_name=company_name,
        catalog_items=enriched.items,
        out_dir=samples_dir,
        locale=loc,
        currency=cur,
    )
    timings["step5_samples_sec"] = round(time.perf_counter() - t0, 3)

    # --- Step 6: Brand & Publish report ---
    t0 = time.perf_counter()
    db.upsert_demo(
        slug=clean_slug,
        company_name=company_name,
        locale=loc,
        currency=cur,
        logo_url=discovered_logo,
        metadata={
            "source": source,
            "source_kind": source_kind,
            "quality": enriched.quality_report,
            "samples": samples_manifest,
        },
    )
    timings["step6_brand_publish_sec"] = round(time.perf_counter() - t0, 3)

    automated_total = round(time.perf_counter() - t_start, 3)
    projected_total_with_check = round(automated_total + FOUNDER_VISUAL_CHECK_SECONDS, 3)

    report = {
        "slug": clean_slug,
        "company_name": company_name,
        "demo_url": f"/demo/{clean_slug}",
        "locale": loc,
        "currency": cur,
        "logo_url": discovered_logo,
        "source": source,
        "source_kind": source_kind,
        "catalog_size": count,
        "embedded_count": embedded_count,
        "quality_report": enriched.quality_report,
        "samples": samples_manifest,
        "timings_sec": timings,
        "automated_total_sec": automated_total,
        "projected_total_with_2min_check_sec": projected_total_with_check,
        "passed_15min_sla": projected_total_with_check <= SLA_MAX_SECONDS,
        "created_at": utc_now_iso(),
    }
    report_path = demo_dir / "onboard_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    report["report_path"] = str(report_path)
    return report
