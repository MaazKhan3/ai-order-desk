"""CSV and XLSX price-list catalog loader with deterministic synonym column mapping."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

import charset_normalizer
import openpyxl

CATALOG_COL_SYNONYMS: dict[str, set[str]] = {
    "sku": {"sku", "item", "item #", "item code", "item number", "part", "part #", "part number", "product code", "variant sku", "code"},
    "description": {"description", "desc", "title", "name", "product", "product name", "product description", "item description", "item name"},
    "brand": {"brand", "vendor", "manufacturer", "mfg", "make"},
    "mpn": {"mpn", "mfg part", "mfg part #", "manufacturer part number", "model", "model #"},
    "gtin": {"gtin", "upc", "ean", "barcode", "variant barcode", "gtin12", "gtin13"},
    "uom": {"uom", "u/m", "unit", "unit of measure", "sell unit", "selling unit", "pack unit"},
    "pack_qty": {"pack_qty", "pack qty", "pack", "case pack", "qty/case", "units per case", "pack size", "case qty"},
    "price": {"price", "unit price", "list price", "variant price", "cost", "rate", "wholesale price", "msrp"},
    "category": {"category", "type", "product type", "department", "group", "class"},
    "url": {"url", "product url", "link", "handle"},
}


def _norm_col(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower()).rstrip(":")


def _map_headers(headers: list[str]) -> dict[str, int]:
    col_map: dict[str, int] = {}
    for idx, h in enumerate(headers):
        norm = _norm_col(h)
        clean = re.sub(r"\([^)]*\)", "", norm).strip()
        for target, syns in CATALOG_COL_SYNONYMS.items():
            if target in col_map:
                continue
            if norm in syns or clean in syns:
                col_map[target] = idx
                break
    return col_map


def load_catalog_from_file(path: Path) -> list[dict[str, Any]]:
    """Read a CSV or XLSX price list into raw catalog dicts."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Catalog file not found: {path}")

    rows: list[list[str]] = []
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        ws = wb.active
        for r in ws.iter_rows(values_only=True):
            rows.append(["" if v is None else str(v).strip() for v in r])
        wb.close()
    else:
        raw = path.read_bytes()
        best = charset_normalizer.from_bytes(raw).best()
        text = (str(best) if best is not None else raw.decode("utf-8", errors="replace")).lstrip("\ufeff")
        sample = "\n".join(text.splitlines()[:20])
        try:
            delim = csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
        except csv.Error:
            delim = ";" if sample.count(";") > sample.count(",") else ","
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim)]

    # Find header row within first 15 rows
    header_idx: int | None = None
    col_map: dict[str, int] = {}
    for idx, row in enumerate(rows[:15]):
        cmap = _map_headers(row)
        if len(cmap) > len(col_map):
            header_idx = idx
            col_map = cmap

    if header_idx is None or ("sku" not in col_map and "description" not in col_map):
        raise ValueError(f"Could not detect SKU/Description headers in {path.name}.")

    items: list[dict[str, Any]] = []
    for row in rows[header_idx + 1 :]:
        if not any(row):
            continue

        def _get(col: str) -> str:
            if col not in col_map:
                return ""
            ci = col_map[col]
            return row[ci].strip() if ci < len(row) else ""

        sku = _get("sku")
        desc = _get("description")
        if not sku and not desc:
            continue
        items.append({
            "sku": sku,
            "description": desc,
            "brand": _get("brand"),
            "mpn": _get("mpn"),
            "gtin": _get("gtin"),
            "uom": _get("uom"),
            "pack_qty": _get("pack_qty"),
            "price": _get("price"),
            "category": _get("category"),
            "url": _get("url"),
        })

    return items
