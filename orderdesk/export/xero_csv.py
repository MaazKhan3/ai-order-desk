"""Xero native Sales Invoice CSV exporter (PLAN.md §7b — imports as draft invoices)."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from orderdesk.extract.schema import ValidatedLine, ValidatedOrder

# Exact official 27-column Xero Sales Invoice CSV template headers
XERO_OFFICIAL_HEADERS: list[str] = [
    "*ContactName",
    "EmailAddress",
    "POAddressLine1",
    "POAddressLine2",
    "POAddressLine3",
    "POAddressLine4",
    "POCity",
    "PORegion",
    "POPostalCode",
    "POCountry",
    "*InvoiceNumber",
    "Reference",
    "*InvoiceDate",
    "*DueDate",
    "InventoryItemCode",
    "*Description",
    "*Quantity",
    "*UnitAmount",
    "Discount",
    "*AccountCode",
    "*TaxType",
    "TrackingName1",
    "TrackingOption1",
    "TrackingName2",
    "TrackingOption2",
    "Currency",
    "BrandingTheme",
]


def _parse_iso_or_today(iso_str: str | None) -> date:
    if iso_str:
        try:
            return date.fromisoformat(iso_str)
        except ValueError:
            pass
    return date.today()


def _format_date(d: date, locale: str = "US") -> str:
    # Unambiguous Xero-documented format ("25 Dec 2026") accepted across US, UK, and Global Xero orgs
    return d.strftime("%d %b %Y")


def _dec_2(val: str | None) -> str:
    if not val:
        return "0.00"
    try:
        return f"{Decimal(str(val)):.2f}"
    except Exception:
        return "0.00"


def _require_positive_qty(ln: ValidatedLine) -> str:
    """Validate that line has an explicit positive quantity (never fall back to '1')."""
    if ln.qty is None or not str(ln.qty).strip():
        raise ValueError(f"Line {ln.line_no} is missing quantity; refusing Xero export.")
    q_str = str(ln.qty).strip()
    try:
        q_dec = Decimal(q_str)
    except InvalidOperation as exc:
        raise ValueError(f"Line {ln.line_no} has invalid quantity {ln.qty!r}; refusing Xero export.") from exc
    if q_dec <= Decimal("0"):
        raise ValueError(f"Line {ln.line_no} has non-positive quantity {ln.qty!r}; refusing Xero export.")
    return str(q_dec.normalize())


def export_xero_csv_batch(
    orders: list[ValidatedOrder],
    locale: str = "US",
    currency: str = "USD",
    account_code: str = "200",
) -> str:
    """Render one or more validated orders using official Xero 27-column sales invoice CSV format."""
    if not orders:
        raise ValueError("At least one approved order is required for Xero export.")

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(XERO_OFFICIAL_HEADERS)

    used_invoice_nos: set[str] = set()
    for order in orders:
        if not order.lines:
            raise ValueError(f"Order {order.header.po_number or order.upload_id or ''} has 0 lines.")

        inv_date = _parse_iso_or_today(order.header.order_date)
        due_date = inv_date + timedelta(days=30)

        po_num = (order.header.po_number or "DRAFT").strip()
        base_inv = f"SO-{po_num}"
        invoice_no = base_inv
        suffix_idx = 2
        while invoice_no in used_invoice_nos:
            invoice_no = f"{base_inv}-{suffix_idx}"
            suffix_idx += 1
        used_invoice_nos.add(invoice_no)

        contact = (order.header.customer_name or "Wholesale Customer").strip()
        cur = (order.header.currency or currency or "USD").upper()
        tax_type = "20% (VAT on Income)" if locale.upper() == "UK" else "Tax Exempt"

        addr_parts = [p.strip() for p in (order.header.ship_to or "").split(",") if p.strip()]
        addr1 = addr_parts[0] if len(addr_parts) >= 1 else ""
        city = addr_parts[1] if len(addr_parts) >= 2 else ""
        region_zip = addr_parts[2] if len(addr_parts) >= 3 else ""

        for ln in order.lines:
            qty_str = _require_positive_qty(ln)
            unit_amt = _dec_2(ln.unit_price)
            writer.writerow([
                contact,
                "",
                addr1,
                "",
                "",
                "",
                city,
                region_zip,
                "",
                "UK" if locale.upper() == "UK" else "US",
                invoice_no,
                f"PO #{po_num}",
                _format_date(inv_date, locale),
                _format_date(due_date, locale),
                ln.matched_sku or "",
                (ln.matched_description or ln.description or "").strip(),
                qty_str,
                unit_amt,
                "",
                account_code,
                tax_type,
                "",
                "",
                "",
                "",
                cur,
                "",
            ])

    return buf.getvalue()


def export_xero_csv(
    order: ValidatedOrder,
    locale: str = "US",
    currency: str = "USD",
    account_code: str = "200",
) -> str:
    """Render validated order using exact official Xero 27-column sales invoice CSV format."""
    return export_xero_csv_batch([order], locale=locale, currency=currency, account_code=account_code)
