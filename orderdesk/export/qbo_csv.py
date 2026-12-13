"""QuickBooks Online native Invoice CSV exporter (PLAN.md §7b)."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from decimal import Decimal

from orderdesk.extract.schema import ValidatedOrder

# Exact official QuickBooks Online Invoice import sample CSV headers
QBO_OFFICIAL_HEADERS: list[str] = [
    "InvoiceNo",
    "Customer",
    "InvoiceDate",
    "DueDate",
    "Item(Product/Service)",
    "ItemDescription",
    "ItemQuantity",
    "ItemRate",
    "ItemAmount",
    "Memo",
]


def _parse_iso_or_today(iso_str: str | None) -> date:
    if iso_str:
        try:
            return date.fromisoformat(iso_str)
        except ValueError:
            pass
    return date.today()


def _format_date(d: date, locale: str = "US") -> str:
    return d.strftime("%d/%m/%Y") if locale.upper() == "UK" else d.strftime("%m/%d/%Y")


def _dec_2(val: str | None) -> str:
    if not val:
        return "0.00"
    try:
        return f"{Decimal(str(val)):.2f}"
    except Exception:
        return "0.00"


def export_qbo_csv(order: ValidatedOrder, locale: str = "US") -> str:
    """Render validated order as a QuickBooks Online invoice import CSV."""
    inv_date = _parse_iso_or_today(order.header.order_date)
    due_date = inv_date + timedelta(days=30)
    if order.header.requested_ship_date:
        req = _parse_iso_or_today(order.header.requested_ship_date)
        if req > due_date:
            due_date = req

    po_num = (order.header.po_number or "DRAFT").strip()
    invoice_no = f"SO-{po_num}"[:21]  # QBO InvoiceNo max 21 chars
    customer = (order.header.customer_name or "Wholesale Customer").strip()
    memo_parts = [f"PO #{po_num}"]
    if order.header.ship_to:
        memo_parts.append(f"Ship To: {order.header.ship_to}")
    if order.header.ship_via:
        memo_parts.append(f"Via: {order.header.ship_via}")
    memo = " | ".join(memo_parts)

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(QBO_OFFICIAL_HEADERS)

    for ln in order.lines:
        qty_str = ln.qty or ln.raw_qty or "1"
        rate_str = _dec_2(ln.unit_price)
        if ln.line_total:
            amt_str = _dec_2(ln.line_total)
        else:
            amt_str = f"{(Decimal(qty_str) * Decimal(rate_str)):.2f}"

        writer.writerow([
            invoice_no,
            customer,
            _format_date(inv_date, locale),
            _format_date(due_date, locale),
            ln.matched_sku or "",
            (ln.matched_description or ln.description or "").strip(),
            qty_str,
            rate_str,
            amt_str,
            memo,
        ])

    return buf.getvalue()
