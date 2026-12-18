"""Generic Sales Order XLSX exporter with 3 sheets: Order, Lines, Audit (PLAN.md §7b)."""

from __future__ import annotations

import io
import json
from decimal import Decimal, InvalidOperation

import openpyxl
from openpyxl.styles import Font, PatternFill

from orderdesk.db import utc_now_iso
from orderdesk.extract.schema import LineStatus, ValidatedOrder

GENERIC_XLSX_SHEETS = ["Order", "Lines", "Audit"]
LINES_HEADERS = [
    "Line #",
    "SKU",
    "Customer Part #",
    "Description",
    "Qty",
    "UoM",
    "UoM Conversion",
    "Unit Price",
    "Price Source",
    "Line Total",
    "Match Method",
    "Status",
]
AUDIT_HEADERS = [
    "Scope",
    "Line #",
    "Status",
    "Reason Codes",
    "Evidence Snippets",
    "Human Confirmed",
    "Model Used",
    "OCR Backend",
]


def export_generic_xlsx(order: ValidatedOrder) -> bytes:
    """Build 3-sheet Sales Order workbook (Order / Lines / Audit) ready for any ERP import mapper."""
    wb = openpyxl.Workbook()
    header_font = Font(bold=True)
    header_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")

    # Sheet 1: Order
    ws_order = wb.active
    ws_order.title = "Order"
    ws_order.append(["Field", "Value"])
    for cell in ws_order[1]:
        cell.font = header_font
        cell.fill = header_fill

    h = order.header
    order_rows = [
        ("PO Number", h.po_number or ""),
        ("Order Date", h.order_date or ""),
        ("Requested Ship Date", h.requested_ship_date or ""),
        ("Customer", h.customer_name or ""),
        ("Bill To", h.bill_to or ""),
        ("Ship To", h.ship_to or ""),
        ("Ship Via", h.ship_via or ""),
        ("Currency", h.currency or ""),
        ("Subtotal", h.subtotal or ""),
        ("Tax", h.tax or ""),
        ("Freight", h.freight or ""),
        ("Total", h.total or ""),
        ("Header Status", h.status.value),
        ("Exported At (UTC)", utc_now_iso()),
    ]
    for row in order_rows:
        ws_order.append(list(row))

    # Sheet 2: Lines
    ws_lines = wb.create_sheet("Lines")
    ws_lines.append(LINES_HEADERS)
    for cell in ws_lines[1]:
        cell.font = header_font
        cell.fill = header_fill

    for ln in order.lines:
        if ln.qty is None or not str(ln.qty).strip():
            raise ValueError(f"Line {ln.line_no} is missing quantity; refusing XLSX export.")
        try:
            q_dec = Decimal(str(ln.qty).strip())
        except InvalidOperation as exc:
            raise ValueError(f"Line {ln.line_no} has invalid quantity {ln.qty!r}; refusing XLSX export.") from exc
        if q_dec <= Decimal("0"):
            raise ValueError(f"Line {ln.line_no} has non-positive quantity {ln.qty!r}; refusing XLSX export.")
        ws_lines.append([
            ln.line_no,
            ln.matched_sku or "",
            ln.customer_part_number or "",
            ln.matched_description or ln.description or "",
            str(q_dec.normalize()),
            ln.uom or "",
            ln.uom_conversion_note or "",
            ln.unit_price or "0.00",
            ln.price_source,
            ln.line_total or "0.00",
            ln.match_method.value,
            ln.status.value,
        ])

    # Sheet 3: Audit
    ws_audit = wb.create_sheet("Audit")
    ws_audit.append(AUDIT_HEADERS)
    for cell in ws_audit[1]:
        cell.font = header_font
        cell.fill = header_fill

    ws_audit.append([
        "HEADER",
        0,
        h.status.value,
        ", ".join(h.reason_codes),
        "",
        "No",
        order.model_used,
        order.ocr_backend or "",
    ])
    for ln in order.lines:
        ws_audit.append([
            "LINE",
            ln.line_no,
            ln.status.value,
            ", ".join(ln.reason_codes),
            json.dumps({k: v for k, v in ln.raw_evidence.items() if v}),
            "Yes" if ln.status == LineStatus.CONFIRMED else "No",
            order.model_used,
            order.ocr_backend or "",
        ])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
