"""Pre-download export validators enforcing PLAN.md §7b invariants (Criterion #7)."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

import openpyxl

from orderdesk.export.generic_xlsx import AUDIT_HEADERS, GENERIC_XLSX_SHEETS, LINES_HEADERS
from orderdesk.export.qbo_csv import QBO_OFFICIAL_HEADERS
from orderdesk.export.xero_csv import XERO_OFFICIAL_HEADERS
from orderdesk.extract.schema import LineStatus, ValidatedOrder

_US_DATE_RE = re.compile(r"^(0[1-9]|1[0-2])/(0[1-9]|[12]\d|3[01])/\d{4}$")
_UK_DATE_RE = re.compile(r"^(0[1-9]|[12]\d|3[01])/(0[1-9]|1[0-2])/\d{4}$")
_XERO_DATE_RE = re.compile(r"^(0[1-9]|[12]\d|3[01]) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4}$")
_MONEY_2DEC_RE = re.compile(r"^\d+\.\d{2}$")


@dataclass
class ExportValidationResult:
    valid: bool
    errors: list[str] = field(default_factory=list)


def validate_order_ready_for_export(order: ValidatedOrder, catalog_skus: set[str]) -> ExportValidationResult:
    """Enforce zero red lines, non-red header, and every SKU present in catalog."""
    errors: list[str] = []
    if not order.lines:
        errors.append("Order has 0 lines.")
    if order.header.status == LineStatus.RED:
        errors.append(f"Header still has unresolved red flags: {order.header.reason_codes}")
    for ln in order.lines:
        if ln.status == LineStatus.RED:
            errors.append(f"Line {ln.line_no} is RED ({ln.reason_codes}); resolve before export.")
        if not ln.matched_sku:
            errors.append(f"Line {ln.line_no} has no matched SKU.")
        elif catalog_skus and ln.matched_sku not in catalog_skus:
            errors.append(f"Line {ln.line_no} SKU '{ln.matched_sku}' does not exist in demo catalog.")
        if ln.qty is None or not str(ln.qty).strip():
            errors.append(f"Line {ln.line_no} is missing quantity.")
        else:
            try:
                if Decimal(str(ln.qty).strip()) <= Decimal("0"):
                    errors.append(f"Line {ln.line_no} has non-positive quantity '{ln.qty}'.")
            except InvalidOperation:
                errors.append(f"Line {ln.line_no} has invalid quantity '{ln.qty}'.")
    return ExportValidationResult(valid=len(errors) == 0, errors=errors)


def validate_qbo_csv(csv_text: str, catalog_skus: set[str], locale: str = "US") -> ExportValidationResult:
    errors: list[str] = []
    rows = list(csv.reader(io.StringIO(csv_text)))
    if len(rows) < 2:
        return ExportValidationResult(False, ["QBO CSV has no data rows."])
    if rows[0] != QBO_OFFICIAL_HEADERS:
        errors.append(f"QBO header mismatch: got {rows[0]} expected {QBO_OFFICIAL_HEADERS}")
        return ExportValidationResult(False, errors)

    date_re = _UK_DATE_RE if locale.upper() == "UK" else _US_DATE_RE
    for idx, row in enumerate(rows[1:], start=2):
        if len(row) != len(QBO_OFFICIAL_HEADERS):
            errors.append(f"Row {idx}: wrong column count ({len(row)})")
            continue
        inv_no, cust, inv_d, due_d, sku, desc, qty, rate, amt, taxable, _memo = row
        if not inv_no.strip():
            errors.append(f"Row {idx}: empty InvoiceNo")
        if not cust.strip():
            errors.append(f"Row {idx}: empty Customer")
        if not date_re.match(inv_d):
            errors.append(f"Row {idx}: invalid InvoiceDate '{inv_d}' for locale {locale}")
        if not date_re.match(due_d):
            errors.append(f"Row {idx}: invalid DueDate '{due_d}' for locale {locale}")
        if catalog_skus and sku not in catalog_skus:
            errors.append(f"Row {idx}: SKU '{sku}' not in catalog")
        try:
            if Decimal(qty) <= 0:
                errors.append(f"Row {idx}: non-positive ItemQuantity '{qty}'")
        except InvalidOperation:
            errors.append(f"Row {idx}: invalid ItemQuantity '{qty}'")
        if not _MONEY_2DEC_RE.match(rate):
            errors.append(f"Row {idx}: ItemRate '{rate}' not formatted to 2 decimals")
        if not _MONEY_2DEC_RE.match(amt):
            errors.append(f"Row {idx}: ItemAmount '{amt}' not formatted to 2 decimals")
        if taxable not in ("Y", "N"):
            errors.append(f"Row {idx}: Taxable '{taxable}' must be 'Y' or 'N'")

    return ExportValidationResult(valid=len(errors) == 0, errors=errors)


def validate_xero_csv(csv_text: str, catalog_skus: set[str], locale: str = "US") -> ExportValidationResult:
    errors: list[str] = []
    rows = list(csv.reader(io.StringIO(csv_text)))
    if len(rows) < 2:
        return ExportValidationResult(False, ["Xero CSV has no data rows."])
    if rows[0] != XERO_OFFICIAL_HEADERS:
        errors.append(f"Xero header mismatch: got {rows[0]} expected {XERO_OFFICIAL_HEADERS}")
        return ExportValidationResult(False, errors)

    date_re = _UK_DATE_RE if locale.upper() == "UK" else _US_DATE_RE
    idx_map = {h: i for i, h in enumerate(XERO_OFFICIAL_HEADERS)}
    for r_i, row in enumerate(rows[1:], start=2):
        if len(row) != len(XERO_OFFICIAL_HEADERS):
            errors.append(f"Row {r_i}: wrong column count ({len(row)})")
            continue
        if not row[idx_map["*ContactName"]].strip():
            errors.append(f"Row {r_i}: empty *ContactName")
        if not row[idx_map["*InvoiceNumber"]].strip():
            errors.append(f"Row {r_i}: empty *InvoiceNumber")
        inv_d_val = row[idx_map["*InvoiceDate"]]
        due_d_val = row[idx_map["*DueDate"]]
        if not (_XERO_DATE_RE.match(inv_d_val) or date_re.match(inv_d_val)):
            errors.append(f"Row {r_i}: invalid *InvoiceDate '{inv_d_val}'")
        if not (_XERO_DATE_RE.match(due_d_val) or date_re.match(due_d_val)):
            errors.append(f"Row {r_i}: invalid *DueDate '{due_d_val}'")
        sku = row[idx_map["InventoryItemCode"]]
        if catalog_skus and sku not in catalog_skus:
            errors.append(f"Row {r_i}: InventoryItemCode '{sku}' not in catalog")
        if not row[idx_map["*Description"]].strip():
            errors.append(f"Row {r_i}: empty *Description")
        try:
            if Decimal(row[idx_map["*Quantity"]]) <= 0:
                errors.append(f"Row {r_i}: non-positive *Quantity")
        except InvalidOperation:
            errors.append(f"Row {r_i}: invalid *Quantity")
        if not _MONEY_2DEC_RE.match(row[idx_map["*UnitAmount"]]):
            errors.append(f"Row {r_i}: *UnitAmount not 2-decimal formatted")
        if not row[idx_map["*AccountCode"]].strip():
            errors.append(f"Row {r_i}: empty *AccountCode")
        if not row[idx_map["*TaxType"]].strip():
            errors.append(f"Row {r_i}: empty *TaxType")

    return ExportValidationResult(valid=len(errors) == 0, errors=errors)


def validate_generic_xlsx(xlsx_bytes: bytes, catalog_skus: set[str]) -> ExportValidationResult:
    errors: list[str] = []
    try:
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    except Exception as exc:
        return ExportValidationResult(False, [f"Invalid XLSX file: {exc}"])

    if wb.sheetnames != GENERIC_XLSX_SHEETS:
        errors.append(f"Expected sheets {GENERIC_XLSX_SHEETS}, got {wb.sheetnames}")
        return ExportValidationResult(False, errors)

    ws_lines = wb["Lines"]
    headers = [ws_lines.cell(1, c).value for c in range(1, len(LINES_HEADERS) + 1)]
    if headers != LINES_HEADERS:
        errors.append(f"Lines sheet headers mismatch: {headers}")
    if (ws_lines.max_row or 0) < 2:
        errors.append("Lines sheet has no data rows.")
    for r in range(2, (ws_lines.max_row or 1) + 1):
        sku = str(ws_lines.cell(r, 2).value or "").strip()
        status = str(ws_lines.cell(r, 12).value or "").strip()
        if catalog_skus and sku not in catalog_skus:
            errors.append(f"Lines row {r}: SKU '{sku}' not in catalog")
        if status == LineStatus.RED.value:
            errors.append(f"Lines row {r}: RED status present in exported workbook")

    ws_audit = wb["Audit"]
    a_headers = [ws_audit.cell(1, c).value for c in range(1, len(AUDIT_HEADERS) + 1)]
    if a_headers != AUDIT_HEADERS:
        errors.append(f"Audit sheet headers mismatch: {a_headers}")

    wb.close()
    return ExportValidationResult(valid=len(errors) == 0, errors=errors)
