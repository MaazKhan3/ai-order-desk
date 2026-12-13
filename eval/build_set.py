"""Deterministic generator for eval/dev (20 POs) and frozen eval/po30 (30 POs, 16+ injected defects)."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import yaml
from fpdf import FPDF
from fpdf.enums import XPos, YPos

from eval.catalogs import _make_gtin12, build_eval_catalog
from eval.degrade import degrade_pdf_to_scan

EVAL_REFERENCE_DATE = "2026-12-12"


@dataclass
class SpecLine:
    part: str | None
    desc: str
    qty: str | None
    uom: str | None
    unit_price: str | None
    line_total: str | None
    expected_sku: str | None
    expected_final_qty: str | None = None
    expected_final_uom: str | None = None
    expected_flags: list[str] = field(default_factory=list)
    price_basis: str | None = None


@dataclass
class POSpec:
    po_id: str
    kind: str  # digital_pdf | scanned_pdf | xlsx | csv | email
    po_number: str | None
    order_date: str | None
    requested_ship_date: str | None
    customer_name: str
    ship_to: str | None
    lines: list[SpecLine]
    currency: str = "USD"
    subtotal: str | None = None
    tax: str | None = None
    freight: str | None = None
    total: str | None = None
    expected_header_flags: list[str] = field(default_factory=list)
    template_id: int = 1
    scan_opts: dict[str, Any] = field(default_factory=dict)
    sheet_opts: dict[str, Any] = field(default_factory=dict)
    email_opts: dict[str, Any] = field(default_factory=dict)
    demo_locale_override: str | None = "USE_DEMO"  # None means unset locale (tests AMBIGUOUS_DATE)
    truth_order_date_iso: str | None = None
    truth_req_date_iso: str | None = None


def _render_pdf(spec: POSpec) -> bytes:
    """Render 5 distinct realistic distributor PO layouts via fpdf2 (LGPL, unmodified)."""
    pdf = FPDF(unit="pt", format="letter")
    pdf.set_auto_page_break(True, margin=36)
    pdf.add_page()

    tpl = spec.template_id
    cur = "$" if spec.currency == "USD" else ("£" if spec.currency == "GBP" else "€")

    # Header styling varies across templates 1..5
    font_family = "Helvetica" if tpl in (1, 2, 4) else ("Courier" if tpl == 3 else "Times")
    pdf.set_font(font_family, "B", 16 if tpl != 3 else 13)
    title_map = {
        1: "PURCHASE ORDER",
        2: f"{spec.customer_name.upper()} - PURCHASE ORDER",
        3: "STANDARD BUYER ORDER FORM",
        4: "MATERIAL REQUISITION / PURCHASE ORDER",
        5: "OFFICIAL PURCHASE ORDER",
    }
    pdf.cell(0, 22, title_map.get(tpl, "PURCHASE ORDER"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(4)

    pdf.set_font(font_family, "", 10)
    meta_rows: list[str] = []
    if spec.po_number:
        label = "PO Number:" if tpl in (1, 3) else ("Purchase Order #:" if tpl == 2 else "PO #:")
        meta_rows.append(f"{label} {spec.po_number}")
    if spec.order_date:
        meta_rows.append(f"Order Date: {spec.order_date}")
    if spec.requested_ship_date:
        meta_rows.append(f"Requested Ship Date: {spec.requested_ship_date}")
    meta_rows.append(f"Customer: {spec.customer_name}")
    if spec.ship_to:
        meta_rows.append(f"Ship To: {spec.ship_to}")
    if spec.currency != "USD":
        meta_rows.append(f"Currency: {spec.currency}")

    for mrow in meta_rows:
        pdf.cell(0, 15, mrow, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.ln(10)

    # Table header
    pdf.set_font(font_family, "B", 9.5)
    has_prices = any(ln.unit_price is not None or ln.line_total is not None for ln in spec.lines)
    if has_prices:
        col_widths = [24, 108, 212, 36, 36, 62, 62]
        headers = ["Ln", "Part #", "Description", "Qty", "UoM", "Unit Price", "Line Total"]
    else:
        col_widths = [28, 118, 296, 48, 50]
        headers = ["Ln", "Part #", "Description", "Qty", "UoM"]

    if tpl in (2, 4):
        pdf.set_fill_color(230, 235, 242)
        for w, h in zip(col_widths, headers):
            pdf.cell(w, 18, h, border=1, fill=True)
        pdf.ln()
    else:
        for w, h in zip(col_widths, headers):
            pdf.cell(w, 16, h, border="B")
        pdf.ln()

    pdf.set_font(font_family, "", 9)
    for idx, ln in enumerate(spec.lines, start=1):
        part_txt = ln.part or ""
        desc_txt = ln.desc[:46]
        qty_txt = ln.qty or ""
        uom_txt = ln.uom or ""
        if has_prices:
            up_txt = f"{cur}{ln.unit_price}" if ln.unit_price is not None else ""
            if up_txt and ln.price_basis:
                up_txt = f"{up_txt}/{ln.price_basis}"
            lt_txt = f"{cur}{ln.line_total}" if ln.line_total is not None else ""
            vals = [str(idx), part_txt, desc_txt, qty_txt, uom_txt, up_txt, lt_txt]
        else:
            vals = [str(idx), part_txt, desc_txt, qty_txt, uom_txt]

        border = 1 if tpl in (2, 4) else 0
        for w, val in zip(col_widths, vals):
            pdf.cell(w, 16, val, border=border)
        pdf.ln()

    pdf.ln(10)
    pdf.set_font(font_family, "B", 10)
    if spec.subtotal is not None:
        pdf.cell(0, 15, f"Subtotal: {cur}{spec.subtotal}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if spec.tax is not None:
        pdf.cell(0, 15, f"Tax: {cur}{spec.tax}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if spec.freight is not None:
        pdf.cell(0, 15, f"Freight: {cur}{spec.freight}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if spec.total is not None:
        pdf.cell(0, 16, f"Total: {cur}{spec.total}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    return bytes(pdf.output())


def _render_xlsx(spec: POSpec) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = spec.sheet_opts.get("sheet_name", "PurchaseOrder")
    cur = "$" if spec.currency == "USD" else ("£" if spec.currency == "GBP" else "€")

    row_cursor = 1
    if spec.sheet_opts.get("merged_title"):
        ws.merge_cells("A1:F1")
        ws["A1"] = f"{spec.customer_name} - PURCHASE ORDER SHEET"
        row_cursor = 3

    # Optional extra spacer/notes rows before table (tests non-row-1 header discovery!)
    if spec.po_number:
        ws.cell(row_cursor, 1, "PO Number")
        ws.cell(row_cursor, 2, spec.po_number)
        row_cursor += 1
    if spec.order_date:
        ws.cell(row_cursor, 1, "Order Date")
        ws.cell(row_cursor, 2, spec.order_date)
        row_cursor += 1
    if spec.requested_ship_date:
        ws.cell(row_cursor, 1, "Requested Ship Date")
        ws.cell(row_cursor, 2, spec.requested_ship_date)
        row_cursor += 1
    ws.cell(row_cursor, 1, "Customer")
    ws.cell(row_cursor, 2, spec.customer_name)
    row_cursor += 1
    if spec.ship_to:
        ws.cell(row_cursor, 1, "Ship To")
        ws.cell(row_cursor, 2, spec.ship_to)
        row_cursor += 1

    if spec.sheet_opts.get("extra_notes"):
        row_cursor += 1
        ws.cell(row_cursor, 1, "Note: Dock hours 7am-3pm Mon-Fri. Call receiver on arrival.")
        row_cursor += 2
    else:
        row_cursor += 1

    # Varied column header names
    hdr_style = spec.sheet_opts.get("header_style", "standard")
    if hdr_style == "alt":
        headers = ["Item Code", "Product Description", "Ord Qty", "Unit", "Rate", "Ext Price"]
    else:
        headers = ["Part #", "Description", "Qty", "UoM", "Unit Price", "Line Total"]

    for c, h in enumerate(headers, start=1):
        ws.cell(row_cursor, c, h)
    row_cursor += 1

    for ln in spec.lines:
        ws.cell(row_cursor, 1, ln.part or "")
        ws.cell(row_cursor, 2, ln.desc)
        ws.cell(row_cursor, 3, ln.qty or "")
        ws.cell(row_cursor, 4, ln.uom or "")
        ws.cell(row_cursor, 5, f"{cur}{ln.unit_price}" if ln.unit_price is not None else "")
        ws.cell(row_cursor, 6, f"{cur}{ln.line_total}" if ln.line_total is not None else "")
        row_cursor += 1

    row_cursor += 1
    if spec.subtotal is not None:
        ws.cell(row_cursor, 5, "Subtotal")
        ws.cell(row_cursor, 6, f"{cur}{spec.subtotal}")
        row_cursor += 1
    if spec.tax is not None:
        ws.cell(row_cursor, 5, "Tax")
        ws.cell(row_cursor, 6, f"{cur}{spec.tax}")
        row_cursor += 1
    if spec.freight is not None:
        ws.cell(row_cursor, 5, "Freight")
        ws.cell(row_cursor, 6, f"{cur}{spec.freight}")
        row_cursor += 1
    if spec.total is not None:
        ws.cell(row_cursor, 5, "Total")
        ws.cell(row_cursor, 6, f"{cur}{spec.total}")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _render_csv(spec: POSpec) -> bytes:
    delim = spec.sheet_opts.get("delimiter", ",")
    eu_fmt = bool(spec.sheet_opts.get("eu_numbers", False))
    cur = "€" if eu_fmt else ("$" if spec.currency == "USD" else "£")

    def _fmt_num(val: str | None) -> str:
        if val is None:
            return ""
        if not eu_fmt:
            return f"{cur}{val}"
        # Convert "1234.50" -> "€1.234,50"
        d = Decimal(val)
        s = f"{d:,.2f}"
        s = s.replace(",", "_").replace(".", ",").replace("_", ".")
        return f"{cur}{s}"

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delim)
    if spec.po_number:
        writer.writerow(["PO Number", spec.po_number, "", "", "", ""])
    if spec.order_date:
        writer.writerow(["Order Date", spec.order_date, "", "", "", ""])
    if spec.requested_ship_date:
        writer.writerow(["Requested Ship Date", spec.requested_ship_date, "", "", "", ""])
    writer.writerow(["Customer", spec.customer_name, "", "", "", ""])
    if spec.ship_to:
        writer.writerow(["Ship To", spec.ship_to, "", "", "", ""])
    writer.writerow([])
    writer.writerow(["Part #", "Description", "Qty", "UoM", "Unit Price", "Line Total"])
    for ln in spec.lines:
        writer.writerow([
            ln.part or "",
            ln.desc,
            ln.qty or "",
            ln.uom or "",
            _fmt_num(ln.unit_price),
            _fmt_num(ln.line_total),
        ])
    writer.writerow([])
    if spec.subtotal is not None:
        writer.writerow(["", "", "", "", "Subtotal", _fmt_num(spec.subtotal)])
    if spec.total is not None:
        writer.writerow(["", "", "", "", "Total", _fmt_num(spec.total)])

    return buf.getvalue().encode("utf-8")


def _render_email(spec: POSpec) -> bytes:
    cur = "$" if spec.currency == "USD" else ("£" if spec.currency == "GBP" else "€")
    parts: list[str] = []
    if spec.email_opts.get("with_headers", True):
        parts.append(f"Subject: Purchase Order {spec.po_number or 'Request'} - {spec.customer_name}")
        parts.append(f"From: {spec.customer_name} <purchasing@buyer.example.com>")
        parts.append("")

    parts.append("Hi Order Desk,")
    parts.append("")
    if spec.po_number:
        parts.append(f"PO #: {spec.po_number}")
    if spec.order_date:
        parts.append(f"Order Date: {spec.order_date}")
    if spec.requested_ship_date:
        parts.append(f"Requested Ship Date: {spec.requested_ship_date}")
    if spec.ship_to:
        parts.append(f"Ship To: {spec.ship_to}")
    parts.append("")
    parts.append("Please enter the following order:")

    for ln in spec.lines:
        prefix = f"{ln.part} " if ln.part else ""
        price_part = ""
        if ln.unit_price is not None:
            price_part = f" @ {cur}{ln.unit_price}"
            if ln.line_total is not None:
                price_part += f" = {cur}{ln.line_total}"
        qty_str = f"{ln.qty} " if ln.qty else ""
        uom_str = f"{ln.uom} " if ln.uom else ""
        parts.append(f"- {qty_str}{uom_str}{prefix}{ln.desc}{price_part}".strip())

    if spec.subtotal is not None:
        parts.append("")
        parts.append(f"Subtotal: {cur}{spec.subtotal}")
    if spec.total is not None:
        parts.append(f"Total: {cur}{spec.total}")

    if spec.email_opts.get("with_signature", True):
        parts.extend([
            "",
            "Best regards,",
            "Jordan Mills",
            f"Purchasing Lead | {spec.customer_name}",
            "CONFIDENTIALITY NOTICE: This message is intended solely for the recipient.",
        ])

    if spec.email_opts.get("with_quoted_reply", False):
        parts.extend([
            "",
            "On Mon, Dec 7, 2026 at 10:15 AM Sales Desk <orders@vendor.example.com> wrote:",
            "> Hi Jordan,",
            "> Just checking if you need a restock of 50 CS black nitrile gloves or anything else?",
            "> Old PO #: PO-OLD-9999",
        ])

    return "\n".join(parts).encode("utf-8")


def _spec_to_truth(spec: POSpec, filename: str) -> dict[str, Any]:
    return {
        "po_id": spec.po_id,
        "filename": filename,
        "kind": spec.kind,
        "reference_date": EVAL_REFERENCE_DATE,
        "demo_locale_override": spec.demo_locale_override,
        "header": {
            "po_number": spec.po_number,
            "order_date": spec.truth_order_date_iso,
            "requested_ship_date": spec.truth_req_date_iso,
            "customer_name": spec.customer_name,
            "ship_to": spec.ship_to,
            "subtotal": spec.subtotal,
            "tax": spec.tax,
            "freight": spec.freight,
            "total": spec.total,
            "currency": spec.currency,
        },
        "expected_header_flags": list(spec.expected_header_flags),
        "lines": [
            {
                "line_no": i,
                "customer_part_number": ln.part,
                "description": ln.desc,
                "qty": ln.expected_final_qty if ln.expected_final_qty is not None else ln.qty,
                "raw_qty": ln.qty,
                "uom": ln.expected_final_uom if ln.expected_final_uom is not None else ln.uom,
                "unit_price": ln.unit_price,
                "line_total": ln.line_total,
                "expected_sku": ln.expected_sku,
                "expected_flags": list(ln.expected_flags),
            }
            for i, ln in enumerate(spec.lines, start=1)
        ],
    }


def _build_dev_specs() -> list[POSpec]:
    """20 POs for eval/dev (6 digital PDF, 4 scanned PDF, 4 Excel/CSV, 6 email) covering all defect classes."""
    return [
        # --- 6 DIGITAL PDFs ---
        POSpec(
            po_id="dev_01_pdf_clean_xref",
            kind="digital_pdf",
            template_id=1,
            po_number="PO-2026-1001",
            order_date="2026-12-10",
            requested_ship_date="2026-12-18",
            truth_order_date_iso="2026-12-10",
            truth_req_date_iso="2026-12-18",
            customer_name="Midwest Logistics LLC",
            ship_to="420 Industrial Pkwy, Columbus, OH 43228",
            subtotal="426.00",
            total="426.00",
            lines=[
                SpecLine("MWL-9001", "Blue Nitrile Exam Gloves Large 4 mil", "4", "CS", "68.50", "274.00", "GLV-NIT-BLU-L"),
                SpecLine("MWL-9002", "Clear Hand Stretch Wrap 18in 80ga", "4", "RL", "14.50", "58.00", "PKG-WRP-18-80"),
                SpecLine("PKG-TAPE-2-CLR", "Clear Acrylic Carton Tape 2in", "2", "CS", "47.00", "94.00", "PKG-TAPE-2-CLR"),
            ],
        ),
        POSpec(
            po_id="dev_02_pdf_clean_mpn_gtin",
            kind="digital_pdf",
            template_id=2,
            po_number="PO-2026-1002",
            order_date="12/11/2026",
            requested_ship_date="12/20/2026",
            truth_order_date_iso="2026-12-11",
            truth_req_date_iso="2026-12-20",
            customer_name="Summit Packaging Inc",
            ship_to="880 Commerce Blvd, Dallas, TX 75247",
            subtotal="232.00",
            tax="18.56",
            total="250.56",
            lines=[
                SpecLine("SF-WAT3450", "Reinforced Kraft Gummed Tape 3in", "2", "CS", "64.00", "128.00", "PKG-TAPE-3-KRF"),
                SpecLine(_make_gtin12("81004520008"), "Clear Small Bubble Cushioning Wrap 12in", "4", "RL", "26.00", "104.00", "PKG-BUB-12-316"),
            ],
        ),
        POSpec(
            po_id="dev_03_pdf_math_mismatch",
            kind="digital_pdf",
            template_id=3,
            po_number="PO-2026-1003",
            order_date="2026-12-11",
            requested_ship_date="2026-12-22",
            truth_order_date_iso="2026-12-11",
            truth_req_date_iso="2026-12-22",
            customer_name="Apex Warehousing",
            ship_to="1500 Freight Way, Newark, NJ 07114",
            subtotal="255.00",
            total="255.00",
            lines=[
                # DEFECT #1: Wrong line total (3 * 39.00 = 117.00, PO says 127.00!)
                SpecLine("JAN-LIN-55-BLK", "Black Trash Can Liner 55 Gallon 2 mil", "3", "CS", "39.00", "127.00", "JAN-LIN-55-BLK", expected_flags=["MATH_MISMATCH"]),
                SpecLine("PKG-TAPE-3-KRF", "Kraft Gummed Tape 3in", "2", "CS", "64.00", "128.00", "PKG-TAPE-3-KRF"),
            ],
        ),
        POSpec(
            po_id="dev_04_pdf_doc_total_missing_shipto",
            kind="digital_pdf",
            template_id=4,
            po_number="PO-2026-1004",
            order_date="2026-12-12",
            requested_ship_date="2026-12-24",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-24",
            customer_name="Beacon Facilities",
            ship_to=None,  # DEFECT #2: MISSING_SHIP_TO
            subtotal="210.00",  # DEFECT #3: DOC_TOTAL_MISMATCH (lines sum to 180.00!)
            total="210.00",
            expected_header_flags=["MISSING_SHIP_TO", "DOC_TOTAL_MISMATCH"],
            lines=[
                SpecLine("JAN-CLH-MFB-16", "Blue Microfiber Cleaning Cloths 16in", "4", "PK", "15.00", "60.00", "JAN-CLH-MFB-16"),
                SpecLine("MRO-EAR-ORG-200", "Orange Foam Earplugs 200 Pairs/Box", "5", "BX", "24.00", "120.00", "MRO-EAR-ORG-200"),
            ],
        ),
        POSpec(
            po_id="dev_05_pdf_nearmiss_and_unknown",
            kind="digital_pdf",
            template_id=5,
            po_number="PO-2026-1005",
            order_date="2026-12-12",
            requested_ship_date="2026-12-28",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-28",
            customer_name="Northstar Maintenance",
            ship_to="700 Harbor Rd, Baltimore, MD 21224",
            subtotal="194.50",
            total="194.50",
            lines=[
                # DEFECT #4: Near-miss code (MRO-BLT-1420-2 vs MRO-BLT-1420-1 -> NEVER green!)
                SpecLine("MRO-BLT-1420-2", "Stainless Hex Bolt 1/4-20 x 1in", "3", "BX", "18.50", "55.50", None, expected_flags=["SKU_CODE_NEAR_MISS"]),
                # DEFECT #5: Completely unknown SKU not in catalog
                SpecLine("CUSTOM-TITAN-99", "Custom Titanium Hydraulic Flange 42mm", "2", "EA", "69.50", "139.00", None, expected_flags=["SKU_UNMATCHED"]),
            ],
        ),
        POSpec(
            po_id="dev_06_pdf_uom_fractional_and_M",
            kind="digital_pdf",
            template_id=1,
            po_number="PO-2026-1006",
            order_date="2026-12-12",
            requested_ship_date="2026-12-26",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-26",
            customer_name="Tri-State Janitorial",
            ship_to="210 Oak St, Pittsburgh, PA 15222",
            subtotal="191.50",
            total="191.50",
            lines=[
                # DEFECT #6: Fractional UoM conversion (30 EA on 12 EA/CS -> 2.5 CS -> UOM_FRACTIONAL)
                SpecLine("MRO-LUB-11OZ", "Industrial Penetrating Lubricant 11 oz", "30", "EA", "6.00", "180.00", "MRO-LUB-11OZ", expected_final_qty="2.5", expected_final_uom="CS", expected_flags=["UOM_FRACTIONAL"]),
                # DEFECT #7: Ambiguous 'M' UoM -> UOM_AMBIGUOUS
                SpecLine("MRO-ZIP-8-BLK", "Black Nylon Cable Zip Ties 8in", "2", "M", "5.75", "11.50", "MRO-ZIP-8-BLK", expected_flags=["UOM_AMBIGUOUS"]),
            ],
        ),
        # --- 4 SCANNED PDFs (real degraded images -> OCR dual-read) ---
        POSpec(
            po_id="dev_07_scan_clean_1",
            kind="scanned_pdf",
            template_id=1,
            po_number="PO-2026-1007",
            order_date="2026-12-10",
            requested_ship_date="2026-12-19",
            truth_order_date_iso="2026-12-10",
            truth_req_date_iso="2026-12-19",
            customer_name="Harborview Catering Co",
            ship_to="905 Pier Ave, Seattle, WA 98101",
            subtotal="231.00",
            total="231.00",
            scan_opts={"seed": 101, "angle_deg": 1.2, "blur_radius": 0.35, "jpeg_quality": 75, "noise_sigma": 3.0},
            lines=[
                SpecLine("HVC-4410", "White Paper Hot Coffee Cups 12 oz", "2", "CS", "74.00", "148.00", "FDS-CUP-12OZ-WHT"),
                SpecLine("HVC-4412", "Black Dome Hot Cup Lids 12-16 oz", "2", "CS", "41.50", "83.00", "FDS-LID-1216-BLK"),
            ],
        ),
        POSpec(
            po_id="dev_08_scan_clean_2",
            kind="scanned_pdf",
            template_id=2,
            po_number="PO-2026-1008",
            order_date="2026-12-11",
            requested_ship_date="2026-12-21",
            truth_order_date_iso="2026-12-11",
            truth_req_date_iso="2026-12-21",
            customer_name="Cascade Food Supply",
            ship_to="310 River Rd, Portland, OR 97209",
            subtotal="194.00",
            total="194.00",
            scan_opts={"seed": 102, "angle_deg": -1.3, "blur_radius": 0.35, "jpeg_quality": 72, "noise_sigma": 3.0},
            lines=[
                SpecLine("FDS-FOIL-18-HD", "Heavy Duty Aluminum Foil Roll 18in", "2", "RL", "38.00", "76.00", "FDS-FOIL-18-HD"),
                SpecLine("FDS-CONT-32OZ-CLR", "Clear Deli Food Containers 32 oz", "2", "CS", "59.00", "118.00", "FDS-CONT-32OZ-CLR"),
            ],
        ),
        POSpec(
            po_id="dev_09_scan_fax_1bit",
            kind="scanned_pdf",
            template_id=3,
            po_number="PO-2026-1009",
            order_date="2026-12-11",
            requested_ship_date="2026-12-23",
            truth_order_date_iso="2026-12-11",
            truth_req_date_iso="2026-12-23",
            customer_name="Metro Builders Supply",
            ship_to="55 Mill St, Chicago, IL 60607",
            subtotal="162.00",
            total="162.00",
            scan_opts={"seed": 103, "angle_deg": 0.9, "blur_radius": 0.25, "noise_sigma": 2.0, "fax_1bit": True},
            lines=[
                SpecLine("MRO-GLS-CLR-SAF", "Clear Anti-Fog Safety Glasses 12/Box", "2", "BX", "33.00", "66.00", "MRO-GLS-CLR-SAF"),
                SpecLine("JAN-DEG-1GAL", "Citrus Industrial Degreaser 1 Gallon", "2", "CS", "48.00", "96.00", "JAN-DEG-1GAL"),
            ],
        ),
        POSpec(
            po_id="dev_10_scan_ambiguous_date",
            kind="scanned_pdf",
            template_id=4,
            po_number="PO-2026-1010",
            order_date="03/04/2027",  # DEFECT #8: AMBIGUOUS_DATE (locale unset)
            requested_ship_date=None,
            truth_order_date_iso=None,
            truth_req_date_iso=None,
            demo_locale_override=None,
            customer_name="Atlantic Distribution",
            ship_to="1200 Dockside Ave, Savannah, GA 31401",
            subtotal="144.00",
            total="144.00",
            expected_header_flags=["AMBIGUOUS_DATE"],
            scan_opts={"seed": 104, "angle_deg": -1.1, "blur_radius": 0.35, "jpeg_quality": 74, "noise_sigma": 3.0},
            lines=[
                SpecLine("MRO-LUB-11OZ", "Industrial Penetrating Lubricant 11 oz", "2", "CS", "72.00", "144.00", "MRO-LUB-11OZ"),
            ],
        ),
        # --- 4 EXCEL / CSV ---
        POSpec(
            po_id="dev_11_xlsx_merged_offset",
            kind="xlsx",
            po_number="PO-2026-1011",
            order_date="2026-12-12",
            requested_ship_date="2026-12-20",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-20",
            customer_name="Heartland Foods",
            ship_to="610 Prairie Rd, Des Moines, IA 50309",
            subtotal="217.50",
            total="217.50",
            sheet_opts={"merged_title": True, "extra_notes": True, "header_style": "alt"},
            lines=[
                SpecLine("PKG-BOX-121212", "Corrugated Kraft Box 12x12x12", "4", "BDL", "24.75", "99.00", "PKG-BOX-121212"),
                SpecLine("PKG-BOX-181212", "Corrugated Kraft Box 18x12x12", "2", "BDL", "31.50", "63.00", "PKG-BOX-181212"),
                SpecLine("MRO-BLT-1420-1", "Stainless Hex Bolt 1/4-20 x 1in", "3", "BX", "18.50", "55.50", "MRO-BLT-1420-1"),
            ],
        ),
        POSpec(
            po_id="dev_12_xlsx_uom_conversion_clean",
            kind="xlsx",
            po_number="PO-2026-1012",
            order_date="2026-12-12",
            requested_ship_date="2026-12-21",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-21",
            customer_name="Great Lakes Supply",
            ship_to="92 Lakeview Dr, Milwaukee, WI 53202",
            subtotal="139.20",
            total="139.20",
            lines=[
                # Clean exact conversion: 12 EA -> 2 CS (6/cs) at $4.60/EA ($27.60/CS)
                SpecLine("JAN-BLC-1GAL", "Commercial Germicidal Bleach 1 Gallon", "12", "EA", "4.60", "55.20", "JAN-BLC-1GAL", expected_final_qty="2", expected_final_uom="CS"),
                SpecLine("GLV-VIN-CLR-L", "Clear Vinyl Foodservice Gloves Large", "2", "CS", "42.00", "84.00", "GLV-VIN-CLR-L"),
            ],
        ),
        POSpec(
            po_id="dev_13_csv_semicolon_eu",
            kind="csv",
            po_number="PO-2026-1013",
            order_date="2026-12-12",
            requested_ship_date="2026-12-27",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-27",
            customer_name="EuroPack Imports",
            ship_to="14 Wharf Rd, Boston, MA 02110",
            currency="EUR",
            subtotal="175.00",
            total="175.00",
            sheet_opts={"delimiter": ";", "eu_numbers": True},
            lines=[
                SpecLine("PKG-WRP-20-80", "Clear Machine Stretch Wrap 20in 80ga", "2", "RL", "54.00", "108.00", "PKG-WRP-20-80"),
                SpecLine("JAN-TWL-KRF-RL", "Brown Kraft Hardwound Paper Towels 8in", "1", "CS", "44.50", "44.50", "JAN-TWL-KRF-RL"),
                SpecLine("MRO-ZIP-14-WHT", "White Nylon Cable Zip Ties 14in", "2", "BG", "11.25", "22.50", "MRO-ZIP-14-WHT"),
            ],
        ),
        POSpec(
            po_id="dev_14_xlsx_duplicate_line",
            kind="xlsx",
            po_number="PO-2026-1014",
            order_date="2026-12-12",
            requested_ship_date="2026-12-22",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-22",
            customer_name="Riverbend Services",
            ship_to="400 Main St, Nashville, TN 37201",
            subtotal="137.00",
            total="137.00",
            lines=[
                SpecLine("GLV-NIT-BLU-M", "Blue Nitrile Exam Gloves Medium 4 mil", "1", "CS", "68.50", "68.50", "GLV-NIT-BLU-M"),
                # DEFECT #9: DUPLICATE_LINE (same SKU + same qty)
                SpecLine("GLV-NIT-BLU-M", "Blue Nitrile Exam Gloves Medium 4 mil", "1", "CS", "68.50", "68.50", "GLV-NIT-BLU-M", expected_flags=["DUPLICATE_LINE"]),
            ],
        ),
        # --- 6 EMAIL BODIES ---
        POSpec(
            po_id="dev_15_email_shorthand_noprice",
            kind="email",
            po_number="PO-2026-1015",
            order_date="2026-12-12",
            requested_ship_date="2026-12-19",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-19",
            customer_name="Bayshore Warehouse",
            ship_to="780 Port Ave, Tampa, FL 33605",
            email_opts={"with_quoted_reply": True, "with_signature": True},
            lines=[
                # Clean fuzzy-strict shorthand (no price on PO -> catalog price badge, no error!)
                SpecLine(None, "blue nitrile exam gloves large 4 mil", "2", "CS", None, None, "GLV-NIT-BLU-L"),
                SpecLine(None, "clear hand stretch wrap film 18in 80 gauge", "10", "RL", None, None, "PKG-WRP-18-80"),
            ],
        ),
        POSpec(
            po_id="dev_16_email_attr_conflict_xl",
            kind="email",
            po_number="PO-2026-1016",
            order_date="2026-12-12",
            requested_ship_date="2026-12-20",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-20",
            customer_name="Coastal Med Supply",
            ship_to="222 Ocean Blvd, Miami, FL 33131",
            lines=[
                # DEFECT #10: Attribute conflict (Blue Nitrile XL not in catalog -> SKU_ATTR_CONFLICT)
                SpecLine(None, "blue nitrile exam gloves XL 4 mil", "3", "CS", None, None, None, expected_flags=["SKU_ATTR_CONFLICT"]),
                SpecLine("GLV-NIT-BLK-L", "Black Nitrile Gloves Large 6 mil", "4", "BX", None, None, "GLV-NIT-BLK-L"),
            ],
        ),
        POSpec(
            po_id="dev_17_email_vague_usual",
            kind="email",
            po_number="PO-2026-1017",
            order_date="2026-12-12",
            requested_ship_date="2026-12-18",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-18",
            customer_name="Cornerstone Bistro",
            ship_to="55 Market St, Denver, CO 80202",
            lines=[
                # DEFECT #11: VAGUE_REFERENCE ("the usual")
                SpecLine(None, "the usual", "2", "CS", None, None, None, expected_flags=["VAGUE_REFERENCE"]),
                SpecLine("FDS-CUP-16OZ-WHT", "White Paper Hot Coffee Cups 16 oz", "1", "CS", None, None, "FDS-CUP-16OZ-WHT"),
            ],
        ),
        POSpec(
            po_id="dev_18_email_uk_gbp_clean",
            kind="email",
            po_number="PO-UK-2018",
            order_date="15/12/2026",
            requested_ship_date="22/12/2026",
            truth_order_date_iso="2026-12-15",
            truth_req_date_iso="2026-12-22",
            demo_locale_override="UK",
            currency="GBP",
            customer_name="Thames Logistics Ltd",
            ship_to="14 Docklands Road, London, E14 5AB",
            lines=[
                SpecLine("PKG-TAPE-2-CLR", "Clear Acrylic Carton Sealing Tape 2in", "3", "CS", None, None, "PKG-TAPE-2-CLR"),
                SpecLine("JAN-TWL-WHT-MF", "White Multifold Paper Hand Towels", "2", "CS", None, None, "JAN-TWL-WHT-MF"),
            ],
        ),
        POSpec(
            po_id="dev_19_email_past_ship_date",
            kind="email",
            po_number="PO-2026-1019",
            order_date="2026-12-10",
            requested_ship_date="2026-11-01",  # DEFECT #12: DATE_OUT_OF_RANGE (in past vs 2026-12-12)
            truth_order_date_iso="2026-12-10",
            truth_req_date_iso="2026-11-01",
            customer_name="Valley Packaging",
            ship_to="900 Valley Way, Phoenix, AZ 85004",
            expected_header_flags=["DATE_OUT_OF_RANGE"],
            lines=[
                SpecLine("PKG-BUB-12-316", "Clear Small Bubble Wrap 12in", "5", "RL", None, None, "PKG-BUB-12-316"),
            ],
        ),
        POSpec(
            po_id="dev_20_email_price_deviation",
            kind="email",
            po_number="PO-2026-1020",
            order_date="2026-12-12",
            requested_ship_date="2026-12-21",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-21",
            customer_name="Redwood Industrial",
            ship_to="305 Pine Ave, Sacramento, CA 95814",
            lines=[
                # DEFECT #13: PRICE_DEVIATION (PO says $45.00 vs catalog $68.50 -> >10% off)
                SpecLine("GLV-NIT-BLU-S", "Blue Nitrile Exam Gloves Small 4 mil", "2", "CS", "45.00", "90.00", "GLV-NIT-BLU-S", expected_flags=["PRICE_DEVIATION"]),
            ],
        ),
    ]


def _build_po30_specs() -> list[POSpec]:
    """Frozen hold-out eval/po30: exact PLAN.md §8a composition:
    10 digital PDFs (5 templates), 5 scanned PDFs (incl. 1-bit fax), 5 Excel/CSV (incl. ; EU),
    10 email bodies, with 16+ injected defects covering all 11+ PLAN.md defect classes.
    """
    specs: list[POSpec] = [
        # === 10 DIGITAL PDFs (templates 1..5) ===
        POSpec(
            po_id="po30_01_pdf_t1_clean",
            kind="digital_pdf",
            template_id=1,
            po_number="PO-30-0001",
            order_date="2026-12-10",
            requested_ship_date="2026-12-20",
            truth_order_date_iso="2026-12-10",
            truth_req_date_iso="2026-12-20",
            customer_name="Midwest Logistics LLC",
            ship_to="420 Industrial Pkwy, Columbus, OH 43228",
            subtotal="346.50",
            total="346.50",
            lines=[
                SpecLine("MWL-9001", "Blue Nitrile Exam Gloves Large 4 mil", "3", "CS", "68.50", "205.50", "GLV-NIT-BLU-L"),
                SpecLine("MWL-9002", "Clear Hand Stretch Wrap 18in 80ga", "6", "RL", "14.50", "87.00", "PKG-WRP-18-80"),
                SpecLine("PKG-WRP-20-80", "Clear Machine Stretch Wrap 20in 80ga", "1", "RL", "54.00", "54.00", "PKG-WRP-20-80"),
            ],
        ),
        POSpec(
            po_id="po30_02_pdf_t2_clean",
            kind="digital_pdf",
            template_id=2,
            po_number="PO-30-0002",
            order_date="12/11/2026",
            requested_ship_date="12/22/2026",
            truth_order_date_iso="2026-12-11",
            truth_req_date_iso="2026-12-22",
            customer_name="Harborview Catering Co",
            ship_to="905 Pier Ave, Seattle, WA 98101",
            subtotal="335.50",
            tax="26.84",
            total="362.34",
            lines=[
                SpecLine("HVC-4410", "White Paper Hot Coffee Cups 12 oz", "2", "CS", "74.00", "148.00", "FDS-CUP-12OZ-WHT"),
                SpecLine("HVC-4412", "Black Dome Hot Cup Lids 12-16 oz", "2", "CS", "41.50", "83.00", "FDS-LID-1216-BLK"),
                SpecLine("HVC-4420", "Heavy Duty Aluminum Foil Roll 18in", "2", "RL", "38.00", "76.00", "FDS-FOIL-18-HD"),
                SpecLine("MRO-ZIP-8-BLK", "Black Nylon Cable Zip Ties 8in", "4", "BG", "7.125", "28.50", "MRO-ZIP-8-BLK"),
            ],
        ),
        POSpec(
            po_id="po30_03_pdf_t3_clean",
            kind="digital_pdf",
            template_id=3,
            po_number="PO-30-0003",
            order_date="2026-12-11",
            requested_ship_date="2026-12-24",
            truth_order_date_iso="2026-12-11",
            truth_req_date_iso="2026-12-24",
            customer_name="Keystone Janitorial",
            ship_to="115 Liberty Ave, Philadelphia, PA 19106",
            subtotal="232.30",
            total="232.30",
            lines=[
                SpecLine("CL-55BLK2", "Black Trash Can Liner 55 Gallon 2 mil", "2", "CS", "39.00", "78.00", "JAN-LIN-55-BLK"),
                SpecLine("CL-33CLR12", "Clear Poly Trash Can Liner 33 Gallon", "2", "CS", "34.25", "68.50", "JAN-LIN-33-CLR"),
                SpecLine("FDS-CUP-16OZ-WHT", "White Paper Hot Coffee Cups 16 oz", "1", "CS", "85.80", "85.80", "FDS-CUP-16OZ-WHT"),
            ],
        ),
        POSpec(
            po_id="po30_04_pdf_t4_clean_gtin",
            kind="digital_pdf",
            template_id=4,
            po_number="PO-30-0004",
            order_date="Dec 12, 2026",
            requested_ship_date="Dec 29, 2026",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-29",
            customer_name="Frontier Tool & Safety",
            ship_to="820 Factory Ln, Detroit, MI 48207",
            subtotal="245.50",
            freight="15.00",
            total="260.50",
            lines=[
                SpecLine(_make_gtin12("81004550001"), "Stainless Hex Head Bolt 1/4-20 x 1in", "3", "BX", "18.50", "55.50", "MRO-BLT-1420-1"),
                SpecLine(_make_gtin12("81004550002"), "Stainless Hex Head Bolt 3/8-16 x 2in", "2", "BX", "29.00", "58.00", "MRO-BLT-3816-2"),
                SpecLine("MRO-GLS-CLR-SAF", "Clear Anti-Fog Safety Glasses 12/Box", "4", "BX", "33.00", "132.00", "MRO-GLS-CLR-SAF"),
            ],
        ),
        POSpec(
            po_id="po30_05_pdf_t5_clean",
            kind="digital_pdf",
            template_id=5,
            po_number="PO-30-0005",
            order_date="2026-12-12",
            requested_ship_date="2026-12-30",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-30",
            customer_name="Pacific Packaging Group",
            ship_to="1400 Harbor Blvd, Long Beach, CA 90802",
            subtotal="222.50",
            total="222.50",
            lines=[
                SpecLine("CUST-BOX12", "Corrugated Kraft Box 12x12x12", "4", "BDL", "24.75", "99.00", "PKG-BOX-121212"),
                SpecLine("PKG-BOX-181212", "Corrugated Kraft Box 18x12x12", "3", "BDL", "31.50", "94.50", "PKG-BOX-181212"),
                SpecLine("MRO-BLT-3816-2", "Stainless Hex Head Bolt 3/8-16 x 2in", "1", "BX", "29.00", "29.00", "MRO-BLT-3816-2"),
            ],
        ),
        POSpec(
            po_id="po30_06_pdf_defect_line_math",
            kind="digital_pdf",
            template_id=1,
            po_number="PO-30-0006",
            order_date="2026-12-12",
            requested_ship_date="2026-12-23",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-23",
            customer_name="Ironclad Supply",
            ship_to="330 Steel Dr, Cleveland, OH 44114",
            subtotal="214.00",
            total="214.00",
            lines=[
                # DEFECT 1: Wrong line total (4 * 38.00 = 152.00, PO says 162.00)
                SpecLine("FDS-FOIL-18-HD", "Heavy Duty Aluminum Foil Roll 18in", "4", "RL", "38.00", "162.00", "FDS-FOIL-18-HD", expected_flags=["MATH_MISMATCH"]),
                SpecLine("PKG-TAPE-2-CLR", "Clear Acrylic Carton Tape 2in", "1", "CS", "52.00", "52.00", "PKG-TAPE-2-CLR"),
            ],
        ),
        POSpec(
            po_id="po30_07_pdf_defect_doc_total",
            kind="digital_pdf",
            template_id=2,
            po_number="PO-30-0007",
            order_date="2026-12-12",
            requested_ship_date="2026-12-24",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-24",
            customer_name="Heartland JanSan",
            ship_to="480 Commerce Rd, Omaha, NE 68102",
            subtotal="195.00",  # DEFECT 2: DOC_TOTAL_MISMATCH (actual sum 157.00)
            total="195.00",
            expected_header_flags=["DOC_TOTAL_MISMATCH"],
            lines=[
                SpecLine("JAN-TWL-KRF-RL", "Brown Kraft Roll Paper Towels 8in", "2", "CS", "44.50", "89.00", "JAN-TWL-KRF-RL"),
                SpecLine("JAN-LIN-33-CLR", "Clear Trash Can Liner 33 Gallon", "2", "CS", "34.00", "68.00", "JAN-LIN-33-CLR"),
            ],
        ),
        POSpec(
            po_id="po30_08_pdf_defect_missing_shipto",
            kind="digital_pdf",
            template_id=3,
            po_number="PO-30-0008",
            order_date="2026-12-12",
            requested_ship_date="2026-12-26",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-26",
            customer_name="Silverline Distribution",
            ship_to=None,  # DEFECT 3: MISSING_SHIP_TO
            subtotal="118.00",
            total="118.00",
            expected_header_flags=["MISSING_SHIP_TO"],
            lines=[
                SpecLine("FDS-CONT-32OZ-CLR", "Clear Deli Food Containers 32 oz", "2", "CS", "59.00", "118.00", "FDS-CONT-32OZ-CLR"),
            ],
        ),
        POSpec(
            po_id="po30_09_pdf_defect_nearmiss_unknown",
            kind="digital_pdf",
            template_id=4,
            po_number="PO-30-0009",
            order_date="2026-12-12",
            requested_ship_date="2026-12-27",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-27",
            customer_name="Granite Industrial",
            ship_to="245 Quarry Rd, Austin, TX 78701",
            subtotal="210.00",
            total="210.00",
            lines=[
                # DEFECT 4: Near-miss code (PKG-WRP-18-88 vs PKG-WRP-18-80)
                SpecLine("PKG-WRP-18-88", "Clear Hand Stretch Wrap 18in 80ga", "4", "RL", "14.50", "58.00", None, expected_flags=["SKU_CODE_NEAR_MISS"]),
                # DEFECT 5: Unknown SKU
                SpecLine("ZXY-UNKN-881", "Custom Ceramic Valve Gasket 75mm", "2", "EA", "76.00", "152.00", None, expected_flags=["SKU_UNMATCHED"]),
            ],
        ),
        POSpec(
            po_id="po30_10_pdf_defect_uom_M_and_frac",
            kind="digital_pdf",
            template_id=5,
            po_number="PO-30-0010",
            order_date="2026-12-12",
            requested_ship_date="2026-12-28",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-28",
            customer_name="Precision Fasteners Inc",
            ship_to="612 Bolt Way, Indianapolis, IN 46204",
            subtotal="139.00",
            total="139.00",
            lines=[
                # DEFECT 6: Ambiguous M UoM
                SpecLine("MRO-ZIP-8-BLK", "Black Nylon Cable Zip Ties 8in", "4", "M", "6.50", "26.00", "MRO-ZIP-8-BLK", expected_flags=["UOM_AMBIGUOUS"]),
                # DEFECT 7: Fractional case conversion (15 EA / 6 EA per CS = 2.5 CS)
                SpecLine("JAN-BLC-1GAL", "Commercial Germicidal Bleach 1 Gallon", "15", "EA", "4.60", "69.00", "JAN-BLC-1GAL", expected_final_qty="2.5", expected_final_uom="CS", expected_flags=["UOM_FRACTIONAL"]),
                SpecLine("MRO-ZIP-14-WHT", "White Nylon Cable Zip Ties 14in", "4", "BG", "11.00", "44.00", "MRO-ZIP-14-WHT"),
            ],
        ),
        # === 5 SCANNED PDFs (incl. 1 fax-style 1-bit page) ===
        POSpec(
            po_id="po30_11_scan_clean_1",
            kind="scanned_pdf",
            template_id=1,
            po_number="PO-30-0011",
            order_date="2026-12-10",
            requested_ship_date="2026-12-19",
            truth_order_date_iso="2026-12-10",
            truth_req_date_iso="2026-12-19",
            customer_name="Delta Cold Storage",
            ship_to="700 Icehouse Rd, Minneapolis, MN 55401",
            subtotal="205.50",
            total="205.50",
            scan_opts={"seed": 301, "angle_deg": 1.3, "blur_radius": 0.35, "jpeg_quality": 74, "noise_sigma": 3.0},
            lines=[
                SpecLine("GLV-NIT-BLU-L", "Blue Nitrile Exam Gloves Large 4 mil", "3", "CS", "68.50", "205.50", "GLV-NIT-BLU-L"),
            ],
        ),
        POSpec(
            po_id="po30_12_scan_clean_2",
            kind="scanned_pdf",
            template_id=2,
            po_number="PO-30-0012",
            order_date="2026-12-11",
            requested_ship_date="2026-12-21",
            truth_order_date_iso="2026-12-11",
            truth_req_date_iso="2026-12-21",
            customer_name="Sunbelt Wholesale",
            ship_to="520 Peach St, Atlanta, GA 30303",
            subtotal="192.00",
            total="192.00",
            scan_opts={"seed": 302, "angle_deg": -1.4, "blur_radius": 0.35, "jpeg_quality": 70, "noise_sigma": 3.2},
            lines=[
                SpecLine("PKG-TAPE-3-KRF", "Reinforced Kraft Gummed Tape 3in", "3", "CS", "64.00", "192.00", "PKG-TAPE-3-KRF"),
            ],
        ),
        POSpec(
            po_id="po30_13_scan_fax_1bit",
            kind="scanned_pdf",
            template_id=3,
            po_number="PO-30-0013",
            order_date="2026-12-11",
            requested_ship_date="2026-12-22",
            truth_order_date_iso="2026-12-11",
            truth_req_date_iso="2026-12-22",
            customer_name="Old Mill Paper Co",
            ship_to="88 Mill Rd, Richmond, VA 23219",
            subtotal="168.00",
            total="168.00",
            scan_opts={"seed": 303, "angle_deg": 0.8, "blur_radius": 0.25, "noise_sigma": 2.0, "fax_1bit": True},
            lines=[
                SpecLine("GLV-VIN-CLR-L", "Clear Vinyl Foodservice Gloves Large", "4", "CS", "42.00", "168.00", "GLV-VIN-CLR-L"),
            ],
        ),
        POSpec(
            po_id="po30_14_scan_defect_ambiguous_date",
            kind="scanned_pdf",
            template_id=4,
            po_number="PO-30-0014",
            order_date="04/05/2027",  # DEFECT 8: AMBIGUOUS_DATE
            requested_ship_date=None,
            truth_order_date_iso=None,
            truth_req_date_iso=None,
            demo_locale_override=None,
            customer_name="Harbor Packaging",
            ship_to="90 Dock St, Charleston, SC 29401",
            subtotal="144.00",
            total="144.00",
            expected_header_flags=["AMBIGUOUS_DATE"],
            scan_opts={"seed": 304, "angle_deg": -1.0, "blur_radius": 0.35, "jpeg_quality": 72, "noise_sigma": 3.0},
            lines=[
                SpecLine("MRO-LUB-11OZ", "Industrial Penetrating Lubricant 11 oz", "2", "CS", "72.00", "144.00", "MRO-LUB-11OZ"),
            ],
        ),
        POSpec(
            po_id="po30_15_scan_defect_math",
            kind="scanned_pdf",
            template_id=5,
            po_number="PO-30-0015",
            order_date="2026-12-12",
            requested_ship_date="2026-12-25",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-25",
            customer_name="Canyon Supply Co",
            ship_to="400 Mesa Blvd, Tucson, AZ 85701",
            subtotal="130.00",
            total="130.00",
            scan_opts={"seed": 305, "angle_deg": 1.1, "blur_radius": 0.3, "jpeg_quality": 72, "noise_sigma": 3.0},
            lines=[
                # DEFECT 9: MATH_MISMATCH on scanned PO (5 * 24.00 = 120.00, PO says 130.00)
                SpecLine("MRO-EAR-ORG-200", "Orange Foam Earplugs 200 Pairs/Box", "5", "BX", "24.00", "130.00", "MRO-EAR-ORG-200", expected_flags=["MATH_MISMATCH"]),
            ],
        ),
        # === 5 EXCEL / CSV ===
        POSpec(
            po_id="po30_16_xlsx_merged_notes",
            kind="xlsx",
            po_number="PO-30-0016",
            order_date="2026-12-12",
            requested_ship_date="2026-12-20",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-20",
            customer_name="Midwest Logistics LLC",
            ship_to="420 Industrial Pkwy, Columbus, OH 43228",
            subtotal="194.25",
            total="194.25",
            sheet_opts={"merged_title": True, "extra_notes": True, "header_style": "alt"},
            lines=[
                SpecLine("MWL-9003", "Clear Acrylic Carton Tape 2in", "2", "CS", "52.00", "104.00", "PKG-TAPE-2-CLR"),
                SpecLine("PKG-WRP-18-63", "Black Opaque Hand Stretch Wrap 18in 63ga", "3", "RL", "17.25", "51.75", "PKG-WRP-18-63"),
                SpecLine("JAN-LIN-55-BLK", "Black Trash Can Liner 55 Gallon", "1", "CS", "38.50", "38.50", "JAN-LIN-55-BLK"),
            ],
        ),
        POSpec(
            po_id="po30_17_xlsx_clean_uom_conv",
            kind="xlsx",
            po_number="PO-30-0017",
            order_date="2026-12-12",
            requested_ship_date="2026-12-22",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-22",
            customer_name="Clearwater Facility",
            ship_to="102 Spring St, Orlando, FL 32801",
            subtotal="147.60",
            total="147.60",
            lines=[
                # Clean exact conversion: 24 EA -> 2 CS (12/cs) at $6.00/EA -> $144? Let's use JAN-BLC-1GAL 12 EA -> 2 CS ($55.20)
                SpecLine("CUST-BLEACH-01", "Commercial Germicidal Bleach 1 Gallon", "12", "EA", "4.60", "55.20", "JAN-BLC-1GAL", expected_final_qty="2", expected_final_uom="CS"),
                SpecLine("JAN-DEG-1GAL", "Citrus Industrial Degreaser 1 Gallon", "8", "EA", "11.55", "92.40", "JAN-DEG-1GAL", expected_final_qty="2", expected_final_uom="CS"),
            ],
        ),
        POSpec(
            po_id="po30_18_csv_semicolon_eu",
            kind="csv",
            po_number="PO-30-0018",
            order_date="2026-12-12",
            requested_ship_date="2026-12-28",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-28",
            customer_name="Nordic Pack GmbH",
            ship_to="75 Port Way, Newark, NJ 07105",
            currency="EUR",
            subtotal="214.00",
            total="214.00",
            sheet_opts={"delimiter": ";", "eu_numbers": True},
            lines=[
                SpecLine("PKG-BUB-12-316", "Clear Small Bubble Wrap 12in", "4", "RL", "26.00", "104.00", "PKG-BUB-12-316"),
                SpecLine("MRO-ZIP-14-WHT", "White Nylon Cable Zip Ties 14in", "10", "BG", "11.00", "110.00", "MRO-ZIP-14-WHT"),
            ],
        ),
        POSpec(
            po_id="po30_19_xlsx_defect_duplicate_line",
            kind="xlsx",
            po_number="PO-30-0019",
            order_date="2026-12-12",
            requested_ship_date="2026-12-23",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-23",
            customer_name="Liberty Warehousing",
            ship_to="501 Independence Way, Kansas City, MO 64106",
            subtotal="137.00",
            total="137.00",
            lines=[
                SpecLine("GLV-NIT-BLU-S", "Blue Nitrile Exam Gloves Small 4 mil", "1", "CS", "68.50", "68.50", "GLV-NIT-BLU-S"),
                # DEFECT 10: DUPLICATE_LINE
                SpecLine("GLV-NIT-BLU-S", "Blue Nitrile Exam Gloves Small 4 mil", "1", "CS", "68.50", "68.50", "GLV-NIT-BLU-S", expected_flags=["DUPLICATE_LINE"]),
            ],
        ),
        POSpec(
            po_id="po30_20_csv_defect_price_dev",
            kind="csv",
            po_number="PO-30-0020",
            order_date="2026-12-12",
            requested_ship_date="2026-12-24",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-24",
            customer_name="Summit Packaging Inc",
            ship_to="880 Commerce Blvd, Dallas, TX 75247",
            subtotal="110.00",
            total="110.00",
            lines=[
                # DEFECT 11: PRICE_DEVIATION ($55.00 vs catalog $74.00)
                SpecLine("FDS-CUP-12OZ-WHT", "White Paper Hot Coffee Cups 12 oz", "2", "CS", "55.00", "110.00", "FDS-CUP-12OZ-WHT", expected_flags=["PRICE_DEVIATION"]),
            ],
        ),
        # === 10 EMAIL BODIES ===
        POSpec(
            po_id="po30_21_email_shorthand_clean_noprice",
            kind="email",
            po_number="PO-30-0021",
            order_date="2026-12-12",
            requested_ship_date="2026-12-19",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-19",
            customer_name="Eastside Distributors",
            ship_to="312 East St, Charlotte, NC 28202",
            email_opts={"with_quoted_reply": True, "with_signature": True},
            lines=[
                SpecLine(None, "blue nitrile exam gloves large 4 mil", "2", "CS", None, None, "GLV-NIT-BLU-L"),
                SpecLine(None, "clear hand stretch wrap film 18in 80 gauge", "10", "RL", None, None, "PKG-WRP-18-80"),
            ],
        ),
        POSpec(
            po_id="po30_22_email_shorthand_clean_2",
            kind="email",
            po_number="PO-30-0022",
            order_date="2026-12-12",
            requested_ship_date="2026-12-20",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-20",
            customer_name="Greenleaf Janitorial",
            ship_to="78 Elm St, Hartford, CT 06103",
            lines=[
                SpecLine(None, "black heavy duty trash can liner 55 gallon 2 mil", "4", "CS", None, None, "JAN-LIN-55-BLK"),
                SpecLine(None, "blue microfiber cleaning cloths 16in", "5", "PK", None, None, "JAN-CLH-MFB-16"),
            ],
        ),
        POSpec(
            po_id="po30_23_email_clean_with_codes",
            kind="email",
            po_number="PO-30-0023",
            order_date="2026-12-12",
            requested_ship_date="2026-12-21",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-21",
            customer_name="Beacon Facilities",
            ship_to="400 Harbor Rd, Norfolk, VA 23510",
            email_opts={"with_quoted_reply": True},
            lines=[
                SpecLine("JAN-TWL-WHT-MF", "White Multifold Paper Hand Towels", "5", "CS", "36.80", "184.00", "JAN-TWL-WHT-MF"),
                SpecLine("JAN-DEG-1GAL", "Citrus Industrial Degreaser 1 Gallon", "2", "CS", "48.00", "96.00", "JAN-DEG-1GAL"),
            ],
            subtotal="280.00",
            total="280.00",
        ),
        POSpec(
            po_id="po30_24_email_uk_clean",
            kind="email",
            po_number="PO-UK-3024",
            order_date="14/12/2026",
            requested_ship_date="21/12/2026",
            truth_order_date_iso="2026-12-14",
            truth_req_date_iso="2026-12-21",
            demo_locale_override="UK",
            currency="GBP",
            customer_name="Midlands Pack Ltd",
            ship_to="22 Aston Rd, Birmingham, B6 4UH",
            lines=[
                SpecLine("PKG-TAPE-2-CLR", "Clear Acrylic Carton Tape 2in", "4", "CS", None, None, "PKG-TAPE-2-CLR"),
                SpecLine("GLV-NIT-BLK-L", "Black Nitrile Industrial Gloves Large 6 mil", "6", "BX", None, None, "GLV-NIT-BLK-L"),
            ],
        ),
        POSpec(
            po_id="po30_25_email_clean_foodservice",
            kind="email",
            po_number="PO-30-0025",
            order_date="2026-12-12",
            requested_ship_date="2026-12-22",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-22",
            customer_name="Metro Coffee Roasters",
            ship_to="910 Brew Ave, Austin, TX 78704",
            lines=[
                SpecLine(None, "white paper hot coffee cups 16 oz 1000/case", "3", "CS", None, None, "FDS-CUP-16OZ-WHT"),
                SpecLine(None, "black dome sip-through hot cup lids 12-16 oz", "3", "CS", None, None, "FDS-LID-1216-BLK"),
            ],
        ),
        POSpec(
            po_id="po30_26_email_defect_attr_conflict",
            kind="email",
            po_number="PO-30-0026",
            order_date="2026-12-12",
            requested_ship_date="2026-12-23",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-23",
            customer_name="Coastal Med Supply",
            ship_to="222 Ocean Blvd, Miami, FL 33131",
            lines=[
                # DEFECT 12: SKU_ATTR_CONFLICT (XL not in catalog)
                SpecLine(None, "blue nitrile exam gloves XL 4 mil", "5", "CS", None, None, None, expected_flags=["SKU_ATTR_CONFLICT"]),
            ],
        ),
        POSpec(
            po_id="po30_27_email_defect_vague_usual",
            kind="email",
            po_number="PO-30-0027",
            order_date="2026-12-12",
            requested_ship_date="2026-12-19",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-19",
            customer_name="Cornerstone Bistro",
            ship_to="55 Market St, Denver, CO 80202",
            lines=[
                # DEFECT 13: VAGUE_REFERENCE ("the usual")
                SpecLine(None, "the usual", "3", "CS", None, None, None, expected_flags=["VAGUE_REFERENCE"]),
                SpecLine("FDS-FOIL-18-HD", "Heavy Duty Aluminum Foil Roll 18in", "2", "RL", None, None, "FDS-FOIL-18-HD"),
            ],
        ),
        POSpec(
            po_id="po30_28_email_defect_missing_po_incomplete_addr",
            kind="email",
            po_number=None,  # DEFECT 14: MISSING_PO_NUMBER
            order_date="2026-12-12",
            requested_ship_date="2026-12-21",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-21",
            customer_name="QuickStop Market",
            ship_to="Warehouse Back Dock",  # DEFECT 15: INCOMPLETE_SHIP_TO
            expected_header_flags=["MISSING_PO_NUMBER", "INCOMPLETE_SHIP_TO"],
            lines=[
                SpecLine("JAN-TWL-KRF-RL", "Brown Kraft Hardwound Roll Paper Towels", "3", "CS", None, None, "JAN-TWL-KRF-RL"),
            ],
        ),
        POSpec(
            po_id="po30_29_email_defect_date_past",
            kind="email",
            po_number="PO-30-0029",
            order_date="2026-12-12",
            requested_ship_date="2026-10-15",  # DEFECT 16: DATE_OUT_OF_RANGE
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-10-15",
            customer_name="Valley Packaging",
            ship_to="900 Valley Way, Phoenix, AZ 85004",
            expected_header_flags=["DATE_OUT_OF_RANGE"],
            lines=[
                SpecLine("PKG-BOX-121212", "Corrugated Kraft Shipping Box 12x12x12", "6", "BDL", None, None, "PKG-BOX-121212"),
            ],
        ),
        POSpec(
            po_id="po30_30_email_defect_ambiguous_size_missing",
            kind="email",
            po_number="PO-30-0030",
            order_date="2026-12-12",
            requested_ship_date="2026-12-23",
            truth_order_date_iso="2026-12-12",
            truth_req_date_iso="2026-12-23",
            customer_name="Northstar Maintenance",
            ship_to="700 Harbor Rd, Baltimore, MD 21224",
            lines=[
                # DEFECT 17: Ambiguous description missing size (S/M/L tie -> low margin -> SKU_UNMATCHED!)
                SpecLine(None, "blue nitrile exam gloves 4 mil", "2", "CS", None, None, None, expected_flags=["SKU_UNMATCHED"]),
                SpecLine("MRO-EAR-ORG-200", "Orange Foam Earplugs 200 Pairs/Box", "3", "BX", None, None, "MRO-EAR-ORG-200"),
            ],
        ),
    ]
    assert len(specs) == 30
    return specs


def _write_dataset(target_dir: Path, specs: list[POSpec], catalog: list[dict[str, Any]], xrefs: list[dict[str, str]]) -> int:
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "catalog.json").write_text(json.dumps(catalog, indent=2), encoding="utf-8")
    (target_dir / "xrefs.json").write_text(json.dumps(xrefs, indent=2), encoding="utf-8")

    for spec in specs:
        po_dir = target_dir / spec.po_id
        po_dir.mkdir(parents=True, exist_ok=True)

        if spec.kind == "digital_pdf":
            filename = "po.pdf"
            data = _render_pdf(spec)
        elif spec.kind == "scanned_pdf":
            filename = "po_scan.pdf"
            digital_bytes = _render_pdf(spec)
            data = degrade_pdf_to_scan(digital_bytes, **spec.scan_opts)
        elif spec.kind == "xlsx":
            filename = "po.xlsx"
            data = _render_xlsx(spec)
        elif spec.kind == "csv":
            filename = "po.csv"
            data = _render_csv(spec)
        elif spec.kind == "email":
            filename = "po.txt"
            data = _render_email(spec)
        else:
            raise ValueError(f"Unknown spec kind: {spec.kind}")

        (po_dir / filename).write_bytes(data)
        truth = _spec_to_truth(spec, filename)
        (po_dir / "truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8")

    return len(specs)


def build_all_eval_sets(
    base_dir: Path = Path("eval"),
    force_dev: bool = False,
    force_po30: bool = False,
) -> dict[str, int]:
    """Build eval/dev (20 POs) and frozen eval/po30 (30 POs) + eval/manual_checks.yaml."""
    catalog, xrefs = build_eval_catalog()
    dev_dir = base_dir / "dev"
    po30_dir = base_dir / "po30"
    freeze_marker = po30_dir / "FROZEN.marker"

    dev_specs = _build_dev_specs()
    if force_dev or not (dev_dir / "catalog.json").exists():
        dev_count = _write_dataset(dev_dir, dev_specs, catalog, xrefs)
    else:
        dev_count = len([p for p in dev_dir.iterdir() if p.is_dir() and (p / "truth.json").exists()])

    po30_specs = _build_po30_specs()
    if force_po30 or not freeze_marker.exists():
        po30_count = _write_dataset(po30_dir, po30_specs, catalog, xrefs)
        freeze_marker.write_text(
            f"FROZEN eval/po30 hold-out set created on {EVAL_REFERENCE_DATE}. Do not edit without --force-po30.\n",
            encoding="utf-8",
        )
    else:
        po30_count = len([p for p in po30_dir.iterdir() if p.is_dir() and (p / "truth.json").exists()])

    manual_path = base_dir / "manual_checks.yaml"
    if not manual_path.exists():
        manual_checks = {
            "criterion_7_qbo_sandbox_import": {"status": "PENDING_P6", "notes": "Run 3 QBO CSV exports in free Intuit Developer sandbox in P6/P7"},
            "criterion_7_xero_demo_import": {"status": "PENDING_P6", "notes": "Run 3 Xero CSV exports in free Xero demo company in P6/P7"},
            "criterion_8_first_time_viewers": {"status": "PENDING_P7", "notes": "Verify 3 first-time viewers reach matched order <= 60s without instructions"},
            "criterion_10_onboard_reports": {"status": "PENDING_P5", "notes": "Run `orderdesk onboard` on 3 public catalogs in P5"},
        }
        manual_path.write_text(yaml.safe_dump(manual_checks, sort_keys=False), encoding="utf-8")

    return {"dev_count": dev_count, "po30_count": po30_count}


if __name__ == "__main__":
    print(build_all_eval_sets(force_dev=True))
