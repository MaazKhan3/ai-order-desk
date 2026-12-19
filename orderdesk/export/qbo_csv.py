"""QuickBooks Online native Invoice CSV exporter (PLAN.md §7b)."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from orderdesk.extract.schema import ValidatedLine, ValidatedOrder

# Exact official QuickBooks Online Invoice import sample CSV headers (verified live in QBO US Sandbox)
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
    "Taxable",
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


def _require_positive_qty(ln: ValidatedLine) -> tuple[Decimal, str]:
    """Validate that line has an explicit positive quantity (never fall back to '1')."""
    if ln.qty is None or not str(ln.qty).strip():
        raise ValueError(f"Line {ln.line_no} is missing quantity; refusing QBO export.")
    q_str = str(ln.qty).strip()
    try:
        q_dec = Decimal(q_str)
    except InvalidOperation as exc:
        raise ValueError(f"Line {ln.line_no} has invalid quantity {ln.qty!r}; refusing QBO export.") from exc
    if q_dec <= Decimal("0"):
        raise ValueError(f"Line {ln.line_no} has non-positive quantity {ln.qty!r}; refusing QBO export.")
    return q_dec, str(q_dec.normalize())


def export_qbo_csv_batch(orders: list[ValidatedOrder], locale: str = "US") -> str:
    """Render one or more validated orders into a single QuickBooks Online invoice import CSV."""
    if not orders:
        raise ValueError("At least one approved order is required for QBO export.")

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(QBO_OFFICIAL_HEADERS)

    used_invoice_nos: set[str] = set()
    for order in orders:
        if not order.lines:
            raise ValueError(f"Order {order.header.po_number or order.upload_id or ''} has 0 lines.")

        inv_date = _parse_iso_or_today(order.header.order_date)
        due_date = inv_date + timedelta(days=30)
        if order.header.requested_ship_date:
            req = _parse_iso_or_today(order.header.requested_ship_date)
            if req > due_date:
                due_date = req

        po_num = (order.header.po_number or "DRAFT").strip()
        base_inv = f"SO-{po_num}"[:21]  # QBO InvoiceNo max 21 chars
        invoice_no = base_inv
        suffix_idx = 2
        while invoice_no in used_invoice_nos:
            sfx = f"-{suffix_idx}"
            invoice_no = f"{base_inv[: max(1, 21 - len(sfx))]}{sfx}"
            suffix_idx += 1
        used_invoice_nos.add(invoice_no)

        customer = (order.header.customer_name or "Wholesale Customer").strip()
        memo_parts = [f"PO #{po_num}"]
        if order.header.ship_to:
            memo_parts.append(f"Ship To: {order.header.ship_to}")
        if order.header.ship_via:
            memo_parts.append(f"Via: {order.header.ship_via}")
        memo = " | ".join(memo_parts)

        # QBO US Sandbox requires Taxable = 'Y' or 'N' on every line item
        taxable_flag = "N"
        if order.header.tax:
            try:
                if Decimal(str(order.header.tax)) > Decimal("0"):
                    taxable_flag = "Y"
            except InvalidOperation:
                pass

        for ln in order.lines:
            q_dec, qty_str = _require_positive_qty(ln)
            rate_str = _dec_2(ln.unit_price)
            if ln.line_total:
                amt_str = _dec_2(ln.line_total)
            else:
                amt_str = f"{(q_dec * Decimal(rate_str)):.2f}"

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
                taxable_flag,
                memo,
            ])

    return buf.getvalue()


def export_qbo_csv(order: ValidatedOrder, locale: str = "US") -> str:
    """Render validated order as a QuickBooks Online invoice import CSV."""
    return export_qbo_csv_batch([order], locale=locale)
