"""Step 5 of onboarding: generate realistic customer-style sample POs (PDF + Email + XLSX)."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from eval.build_set import POSpec, SpecLine, _render_email, _render_pdf, _render_xlsx


def _make_customer_shorthand(item: dict[str, Any]) -> str:
    """Turn a catalog description into realistic buyer shorthand (e.g. 'blue nitrile gloves large')."""
    desc = str(item.get("description") or item["sku"]).strip()
    # Strip trailing pack boilerplate like "10 Boxes/Case" while keeping core product & attributes
    short = re.sub(r"\b\d+\s+(?:boxes|packs|rolls)/(?:case|box)\b", "", desc, flags=re.I)
    short = re.sub(r"\bpowder-free\b", "", short, flags=re.I)
    short = re.sub(r"\s+", " ", short).strip(" ,;-")
    return short.lower() if len(short) >= 8 else desc.lower()


def _near_miss_code(sku: str) -> str:
    """Mutate the last digit or character of a SKU to simulate a realistic buyer typo (for demo red line)."""
    if not sku:
        return "SKU-9999"
    for i in range(len(sku) - 1, -1, -1):
        if sku[i].isdigit():
            d = (int(sku[i]) + 1) % 10
            return sku[:i] + str(d) + sku[i + 1 :]
    return sku[:-1] + ("X" if sku[-1] != "X" else "Z")


def generate_demo_samples(
    slug: str,
    company_name: str,
    catalog_items: list[dict[str, Any]],
    out_dir: Path,
    locale: str = "US",
    currency: str = "USD",
) -> list[dict[str, Any]]:
    """Pick up to 8 real SKUs and render 1 PDF PO, 1 Email PO, and 1 XLSX PO with known ground truth."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if not catalog_items:
        return []

    # Pick up to 8 diverse SKUs (prefer items with prices and attributes)
    ranked = sorted(
        catalog_items,
        key=lambda it: (
            1 if it.get("price") else 0,
            len(it.get("attributes") or {}),
            len(it.get("description") or ""),
        ),
        reverse=True,
    )
    chosen = ranked[: min(8, len(ranked))]

    today = date.today()
    req_date = today + timedelta(days=7)
    date_fmt = "%d/%m/%Y" if locale.upper() == "UK" else "%m/%d/%Y"
    ship_to = (
        "14 Docklands Road, London, E14 5AB"
        if locale.upper() == "UK"
        else "420 Industrial Pkwy, Columbus, OH 43228"
    )
    buyer_name = "Thames Logistics Ltd" if locale.upper() == "UK" else "Midwest Logistics LLC"

    def _item_price(it: dict[str, Any]) -> Decimal:
        try:
            return Decimal(str(it["price"])) if it.get("price") else Decimal("25.00")
        except Exception:
            return Decimal("25.00")

    # 1. Sample PDF PO: 2-3 clean exact lines + 1 realistic typo/near-miss line so buyer sees BOTH green & red guardrail!
    pdf_items = chosen[: min(4, len(chosen))]
    pdf_lines: list[SpecLine] = []
    pdf_sub = Decimal("0.00")
    for idx, it in enumerate(pdf_items):
        qty = Decimal(str(2 + idx))
        price = _item_price(it)
        lt = (qty * price).quantize(Decimal("0.01"))
        pdf_sub += lt
        is_typo = (idx == len(pdf_items) - 1) and len(pdf_items) >= 2 and len(it["sku"]) >= 5
        part_str = _near_miss_code(it["sku"]) if is_typo else it["sku"]
        pdf_lines.append(
            SpecLine(
                part=part_str,
                desc=it["description"][:44],
                qty=str(int(qty)),
                uom=it.get("uom") or "EA",
                unit_price=f"{price:.2f}",
                line_total=f"{lt:.2f}",
                expected_sku=None if is_typo else it["sku"],
                expected_flags=["SKU_CODE_NEAR_MISS"] if is_typo else [],
            )
        )

    pdf_spec = POSpec(
        po_id=f"{slug}_sample_pdf",
        kind="digital_pdf",
        template_id=2,
        po_number=f"PO-{today.year}-4821",
        order_date=today.strftime(date_fmt),
        requested_ship_date=req_date.strftime(date_fmt),
        customer_name=buyer_name,
        ship_to=ship_to,
        currency=currency,
        subtotal=f"{pdf_sub:.2f}",
        total=f"{pdf_sub:.2f}",
        lines=pdf_lines,
    )
    (out_dir / "sample_po.pdf").write_bytes(_render_pdf(pdf_spec))

    # 2. Sample Email PO: shorthand buyer email (no prices -> catalog price badge) + quoted thread & signature
    email_items = chosen[: min(3, len(chosen))]
    email_lines: list[SpecLine] = []
    for idx, it in enumerate(email_items):
        email_lines.append(
            SpecLine(
                part=None,
                desc=_make_customer_shorthand(it),
                qty=str(3 + idx),
                uom=it.get("uom") or "EA",
                unit_price=None,
                line_total=None,
                expected_sku=it["sku"],
            )
        )
    email_spec = POSpec(
        po_id=f"{slug}_sample_email",
        kind="email",
        po_number=f"PO-{today.year}-4822",
        order_date=today.strftime(date_fmt),
        requested_ship_date=req_date.strftime(date_fmt),
        customer_name=buyer_name,
        ship_to=ship_to,
        currency=currency,
        email_opts={"with_quoted_reply": True, "with_signature": True},
        lines=email_lines,
    )
    (out_dir / "sample_email.txt").write_bytes(_render_email(email_spec))

    # 3. Sample Excel PO: offset header + merged title + clean SKUs (ready for instant 1-click export!)
    xlsx_items = chosen[min(2, len(chosen) - 1) : min(6, len(chosen))] or chosen[:2]
    xlsx_lines: list[SpecLine] = []
    xlsx_sub = Decimal("0.00")
    for idx, it in enumerate(xlsx_items):
        qty = Decimal(str(4 + idx))
        price = _item_price(it)
        lt = (qty * price).quantize(Decimal("0.01"))
        xlsx_sub += lt
        xlsx_lines.append(
            SpecLine(
                part=it["sku"],
                desc=it["description"][:44],
                qty=str(int(qty)),
                uom=it.get("uom") or "EA",
                unit_price=f"{price:.2f}",
                line_total=f"{lt:.2f}",
                expected_sku=it["sku"],
            )
        )
    xlsx_spec = POSpec(
        po_id=f"{slug}_sample_xlsx",
        kind="xlsx",
        po_number=f"PO-{today.year}-4823",
        order_date=today.strftime(date_fmt),
        requested_ship_date=req_date.strftime(date_fmt),
        customer_name=buyer_name,
        ship_to=ship_to,
        currency=currency,
        subtotal=f"{xlsx_sub:.2f}",
        total=f"{xlsx_sub:.2f}",
        sheet_opts={"merged_title": True, "extra_notes": True, "header_style": "alt"},
        lines=xlsx_lines,
    )
    (out_dir / "sample_order.xlsx").write_bytes(_render_xlsx(xlsx_spec))

    manifest = [
        {
            "id": "pdf",
            "label": "Sample PDF PO (with 1 part-number typo guardrail)",
            "filename": "sample_po.pdf",
            "kind": "digital_pdf",
            "line_count": len(pdf_lines),
        },
        {
            "id": "email",
            "label": "Sample Shorthand Email Order (no prices)",
            "filename": "sample_email.txt",
            "kind": "email",
            "line_count": len(email_lines),
        },
        {
            "id": "xlsx",
            "label": "Sample Excel Order Sheet (clean, export-ready)",
            "filename": "sample_order.xlsx",
            "kind": "sheet",
            "line_count": len(xlsx_lines),
        },
    ]
    (out_dir / "samples_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
