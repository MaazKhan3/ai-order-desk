"""Step 2 & 3 of onboarding: normalize, enrich attributes, deduplicate SKUs, validate GTINs, report quality."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from orderdesk.match.attributes import extract_attributes
from orderdesk.match.normalize import normalize_code, normalize_gtin, validate_gtin
from orderdesk.validate.money import parse_number
from orderdesk.validate.uom import load_uom_config, normalize_uom_token

_UOM_IN_DESC_RE = re.compile(
    r"\b(?:per\s+|/\s*)(cs|case|ctn|carton|bx|box|pk|pack|rl|roll|bg|bag|bdl|bundle|ea|each|dz|dozen|gal|pr|pair)\b",
    re.IGNORECASE,
)


@dataclass
class EnrichResult:
    items: list[dict[str, Any]]
    quality_report: dict[str, Any]


def _infer_uom(raw_uom: str, description: str, aliases: dict[str, str]) -> tuple[str, bool]:
    tok = normalize_uom_token(raw_uom)
    if tok and tok in aliases:
        return aliases[tok], False
    m = _UOM_IN_DESC_RE.search(description)
    if m:
        found = m.group(1).upper()
        if found in aliases:
            return aliases[found], False
    return "EA", True


def normalize_and_enrich_catalog(raw_rows: list[dict[str, Any]]) -> EnrichResult:
    """Normalize raw catalog entries, extract attributes, merge duplicates, and produce quality report."""
    aliases, _ = load_uom_config()
    by_sku: dict[str, dict[str, Any]] = {}
    missing_uom_cnt = 0
    missing_price_cnt = 0
    invalid_gtin_cnt = 0
    dup_merged_cnt = 0

    for idx, row in enumerate(raw_rows, start=1):
        sku = str(row.get("sku") or "").strip()
        desc = str(row.get("description") or "").strip()
        if not sku and not desc:
            continue
        if not sku:
            sku = f"ITEM-{idx:04d}"
        if not desc:
            desc = sku

        uom, uom_missing = _infer_uom(str(row.get("uom") or ""), desc, aliases)
        if uom_missing:
            missing_uom_cnt += 1

        raw_price = str(row.get("price") or "").strip()
        price_val: str | None = None
        if raw_price:
            p_num = parse_number(raw_price)
            if p_num.value is not None and p_num.value >= Decimal("0"):
                price_val = f"{p_num.value:.2f}"
        if price_val is None:
            missing_price_cnt += 1

        raw_gtin = str(row.get("gtin") or "").strip()
        clean_gtin = ""
        if raw_gtin:
            if validate_gtin(raw_gtin):
                clean_gtin = normalize_gtin(raw_gtin)
            else:
                invalid_gtin_cnt += 1

        attrs = extract_attributes(desc)
        pack_qty: int | None = None
        raw_pack = str(row.get("pack_qty") or "").strip()
        if raw_pack and raw_pack.isdigit() and int(raw_pack) > 0:
            pack_qty = int(raw_pack)
        elif "pack_count" in attrs:
            pack_qty = int(attrs["pack_count"])

        sellable_uoms = [uom]
        conversions: dict[str, Any] = {}
        if pack_qty and pack_qty > 1 and uom in ("CS", "BX", "PK", "BDL"):
            conversions["EA"] = {"to": uom, "divide_by": pack_qty}

        enriched = {
            "sku": sku,
            "sku_norm": normalize_code(sku),
            "description": desc,
            "brand": str(row.get("brand") or "").strip(),
            "mpn": str(row.get("mpn") or "").strip(),
            "mpn_norm": normalize_code(row.get("mpn")),
            "gtin": clean_gtin,
            "gtin_norm": normalize_code(clean_gtin),
            "uom": uom,
            "pack_qty": pack_qty,
            "sellable_uoms": sellable_uoms,
            "conversions": conversions,
            "price": price_val,
            "category": str(row.get("category") or "").strip(),
            "url": str(row.get("url") or "").strip(),
            "attributes": attrs,
        }

        key = enriched["sku_norm"] or sku.upper()
        if key in by_sku:
            dup_merged_cnt += 1
            existing = by_sku[key]
            # Merge richer fields deterministically
            if len(enriched["description"]) > len(existing["description"]):
                existing["description"] = enriched["description"]
                existing["attributes"] = enriched["attributes"]
            for fld in ("brand", "mpn", "mpn_norm", "gtin", "gtin_norm", "price", "category", "url", "pack_qty"):
                if not existing.get(fld) and enriched.get(fld):
                    existing[fld] = enriched[fld]
        else:
            by_sku[key] = enriched

    items = list(by_sku.values())
    total_raw = max(1, len(raw_rows))
    report = {
        "total_raw": len(raw_rows),
        "deduped_count": len(items),
        "duplicates_merged": dup_merged_cnt,
        "missing_uom_pct": round(missing_uom_cnt / total_raw * 100.0, 2),
        "missing_price_pct": round(missing_price_cnt / total_raw * 100.0, 2),
        "invalid_gtin_cleared": invalid_gtin_cnt,
    }
    return EnrichResult(items=items, quality_report=report)
