"""Run a batch 20-PO prospect accuracy audit and emit accuracy_audit.xlsx + batched QBO/Xero CSVs.

Usage:
    uv run python scripts/run_prospect_audit.py --slug midwest-pack --input-dir path/to/pos --output-dir out_audit
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font, PatternFill

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.export.export_validators import validate_order_ready_for_export
from orderdesk.export.qbo_csv import QBO_OFFICIAL_HEADERS, export_qbo_csv_batch
from orderdesk.export.xero_csv import XERO_OFFICIAL_HEADERS, export_xero_csv_batch
from orderdesk.extract.schema import LineStatus, ValidatedOrder
from orderdesk.match.semantic import SemanticIndex
from orderdesk.pipeline import process_po

SUPPORTED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".xlsx", ".csv", ".eml", ".txt"}


def _header_only_csv(headers: list[str]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(headers)
    return buf.getvalue()


def run_prospect_audit(
    slug: str,
    input_dir: Path,
    output_dir: Path,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Process all supported PO files in `input_dir` against `slug` and write 3 audit deliverables."""
    cfg = settings or Settings()
    in_dir = Path(input_dir)
    out_dir = Path(output_dir)
    if not in_dir.exists() or not in_dir.is_dir():
        raise FileNotFoundError(f"Input directory not found: {in_dir}")

    db = Database(cfg.db_path)
    demo = db.get_demo(slug)
    if demo is None:
        raise ValueError(f"Unknown tenant/demo slug '{slug}'. Onboard catalog first with `uv run orderdesk onboard`.")

    catalog_skus = {it["sku"] for it in db.get_catalog_items(slug)}
    semantic_index = SemanticIndex(demos_dir=cfg.demos_dir, model_name=cfg.embedding_model)

    po_files = sorted(
        p for p in in_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    if not po_files:
        raise ValueError(f"No supported PO files ({sorted(SUPPORTED_EXTENSIONS)}) found in {in_dir}")

    orders: list[ValidatedOrder] = []
    failed_files: list[tuple[str, str]] = []
    reason_counts: Counter[str] = Counter()

    for po_path in po_files:
        try:
            raw_bytes = po_path.read_bytes()
            is_text = po_path.suffix.lower() == ".txt"
            order = process_po(
                db=db,
                settings=cfg,
                demo_slug=slug,
                content_bytes=None if is_text else raw_bytes,
                filename=po_path.name,
                raw_text=raw_bytes.decode("utf-8", errors="replace") if is_text else None,
                semantic_index=semantic_index,
                is_prospect_data=(cfg.strict_zdr or (cfg.llm_provider == "gemini" and cfg.gemini_tier == "paid")),
                persist_upload=True,
                check_duplicate_po=True,
                render_digital_images=False,
            )
            orders.append(order)
            for rc in order.header.reason_codes:
                reason_counts[rc] += 1
            for ln in order.lines:
                for rc in ln.reason_codes:
                    reason_counts[rc] += 1
        except Exception as exc:
            failed_files.append((po_path.name, str(exc)))

    approved_orders = [
        o for o in orders if o.export_enabled and validate_order_ready_for_export(o, catalog_skus).valid
    ]

    total_pos = len(po_files)
    total_lines = sum(len(o.lines) for o in orders)
    green_lines = sum(o.green_count for o in orders)
    red_lines = sum(o.red_count for o in orders)
    avg_seconds = round(sum(o.processing_seconds for o in orders) / len(orders), 3) if orders else 0.0
    total_cost = sum((Decimal(o.cost_usd) for o in orders), Decimal("0.000000"))
    green_pct = round((green_lines / total_lines * 100.0), 2) if total_lines else 0.0

    out_dir.mkdir(parents=True, exist_ok=True)
    xlsx_path = out_dir / "accuracy_audit.xlsx"
    qbo_path = out_dir / "batch_qbo_approved.csv"
    xero_path = out_dir / "batch_xero_approved.csv"

    # --- 1. Build accuracy_audit.xlsx (Summary + Line_Audit) ---
    wb = openpyxl.Workbook()
    hdr_font = Font(bold=True)
    hdr_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    green_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    red_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")

    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum.append(["Metric", "Value"])
    for cell in ws_sum[1]:
        cell.font = hdr_font
        cell.fill = hdr_fill

    summary_rows = [
        ("Tenant Slug", slug),
        ("Company Name", demo.get("company_name", slug)),
        ("Total POs", total_pos),
        ("Approved POs (0 Red Flags)", len(approved_orders)),
        ("POs Needing Review", len(orders) - len(approved_orders)),
        ("Failed / Rejected Files", len(failed_files)),
        ("Total Lines", total_lines),
        ("Green Lines", green_lines),
        ("Red Lines", red_lines),
        ("Auto-Green Line Rate (%)", f"{green_pct:.2f}%"),
        ("Avg Seconds / PO", avg_seconds),
        ("Total LLM Cost (USD)", f"${total_cost:.6f}"),
    ]
    for metric, val in summary_rows:
        ws_sum.append([metric, val])

    ws_sum.append([])
    ws_sum.append(["Top Flag Reasons", "Count"])
    reason_hdr_row = ws_sum.max_row
    for cell in ws_sum[reason_hdr_row]:
        cell.font = hdr_font
        cell.fill = hdr_fill

    if reason_counts:
        for rc, cnt in reason_counts.most_common():
            ws_sum.append([rc, cnt])
    else:
        ws_sum.append(["NONE", 0])

    # Tab 2: Line_Audit
    ws_lines = wb.create_sheet("Line_Audit")
    line_headers = [
        "Filename",
        "PO #",
        "Customer",
        "Raw Text",
        "Matched SKU",
        "Qty",
        "UoM",
        "Unit Price",
        "Line Total",
        "Status",
        "Reason Codes",
        "Header Status",
        "Header Flags",
    ]
    ws_lines.append(line_headers)
    for cell in ws_lines[1]:
        cell.font = hdr_font
        cell.fill = hdr_fill

    for order in orders:
        po_no = order.header.po_number or ""
        cust = order.header.customer_name or ""
        h_stat = order.header.status.value
        h_flags = ", ".join(order.header.reason_codes)
        if not order.lines:
            ws_lines.append([
                order.filename, po_no, cust, "", "", "", "", "", "",
                "RED", "NO_LINES", h_stat, h_flags,
            ])
            ws_lines.cell(ws_lines.max_row, 10).fill = red_fill
            continue

        for ln in order.lines:
            raw_txt = " — ".join(p for p in (ln.customer_part_number, ln.description) if p)
            ws_lines.append([
                order.filename,
                po_no,
                cust,
                raw_txt,
                ln.matched_sku or "",
                ln.qty or ln.raw_qty or "",
                ln.uom or ln.raw_uom or "",
                ln.unit_price or "",
                ln.line_total or "",
                ln.status.value,
                ", ".join(ln.reason_codes),
                h_stat,
                h_flags,
            ])
            status_cell = ws_lines.cell(ws_lines.max_row, 10)
            status_cell.fill = green_fill if ln.status == LineStatus.GREEN else red_fill

    for fname, err_msg in failed_files:
        ws_lines.append([fname, "", "", "", "", "", "", "", "", "ERROR", err_msg, "ERROR", err_msg])
        ws_lines.cell(ws_lines.max_row, 10).fill = red_fill

    wb.save(xlsx_path)

    # --- 2. Batch QBO & Xero CSVs for all approved orders ---
    locale = str(demo.get("locale") or "US")
    currency = str(demo.get("currency") or "USD")
    if approved_orders:
        qbo_csv = export_qbo_csv_batch(approved_orders, locale=locale)
        xero_csv = export_xero_csv_batch(approved_orders, locale=locale, currency=currency)
    else:
        qbo_csv = _header_only_csv(QBO_OFFICIAL_HEADERS)
        xero_csv = _header_only_csv(XERO_OFFICIAL_HEADERS)

    qbo_path.write_text(qbo_csv, encoding="utf-8", newline="")
    xero_path.write_text(xero_csv, encoding="utf-8", newline="")

    return {
        "slug": slug,
        "total_pos": total_pos,
        "approved_pos": len(approved_orders),
        "total_lines": total_lines,
        "green_lines": green_lines,
        "red_lines": red_lines,
        "avg_seconds": avg_seconds,
        "xlsx_path": str(xlsx_path),
        "qbo_path": str(qbo_path),
        "xero_path": str(xero_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a batch 20-PO prospect accuracy audit.")
    parser.add_argument("--slug", required=True, help="Onboarded tenant/demo slug")
    parser.add_argument("--input-dir", required=True, type=Path, help="Folder of prospect PO files")
    parser.add_argument("--output-dir", required=True, type=Path, help="Output folder for XLSX + batched CSVs")
    parser.add_argument("--data-dir", default=None, type=Path, help="Optional ORDERDESK_DATA_DIR override")
    parser.add_argument("--provider", default=None, help="Optional LLM provider override (openai | gemini | mock)")
    args = parser.parse_args()

    cfg = Settings()
    if args.data_dir is not None:
        cfg.data_dir = args.data_dir
    if args.provider is not None:
        cfg.llm_provider = args.provider  # type: ignore[assignment]

    summary = run_prospect_audit(
        slug=args.slug,
        input_dir=args.input_dir,
        output_dir=args.output_dir,
        settings=cfg,
    )
    print(
        f"Audit complete for '{summary['slug']}': "
        f"POs={summary['total_pos']} (approved={summary['approved_pos']}) | "
        f"lines={summary['total_lines']} (green={summary['green_lines']}, red={summary['red_lines']}) | "
        f"avg={summary['avg_seconds']}s/PO"
    )
    print(f"  1. {summary['xlsx_path']}")
    print(f"  2. {summary['qbo_path']}")
    print(f"  3. {summary['xero_path']}")


if __name__ == "__main__":
    main()
