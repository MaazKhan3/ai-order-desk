"""FastAPI application: Stage 1 side-by-side HTMX/Alpine demo UI, ERP exports, JSON API, and /admin."""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import secrets
import shutil
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from openpyxl.utils import get_column_letter
from pydantic import BaseModel

from orderdesk.config import Settings, get_settings
from orderdesk.db import Database
from orderdesk.export.export_validators import (
    validate_generic_xlsx,
    validate_order_ready_for_export,
    validate_qbo_csv,
    validate_xero_csv,
)
from orderdesk.export.generic_xlsx import export_generic_xlsx
from orderdesk.export.qbo_csv import export_qbo_csv, export_qbo_csv_batch
from orderdesk.export.xero_csv import export_xero_csv, export_xero_csv_batch
from orderdesk.extract.budget import FreeTierPolicyError, SpendCapExceededError, SpendGuard
from orderdesk.extract.schema import LineStatus, ValidatedOrder
from orderdesk.ingest.detect import InputLimitError
from orderdesk.match.normalize import normalize_code, normalize_shorthand_xref_key
from orderdesk.match.semantic import SemanticIndex
from orderdesk.pipeline import process_po
from orderdesk.validate.dates import parse_po_date
from orderdesk.validate.money import compute_line_total
from orderdesk.validate.reasons import REASON_LABELS

WEB_DIR = Path(__file__).parent / "web"
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"

security = HTTPBasic()


def purge_expired_uploads(db: Database, ttl_hours_override: int | None = None) -> int:
    """Delete expired upload files, rendered page PNGs, and DB rows (24h hygiene sweep)."""
    now = datetime.now(timezone.utc)
    conn = db.connect()
    try:
        if ttl_hours_override == 0:
            rows = conn.execute("SELECT id, storage_path FROM uploads").fetchall()
        else:
            cutoff = now.isoformat()
            rows = conn.execute("SELECT id, storage_path FROM uploads WHERE expires_at <= ?", (cutoff,)).fetchall()
    finally:
        conn.close()

    if not rows:
        return 0

    for r in rows:
        sp = r["storage_path"]
        if sp:
            p = Path(sp)
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)

    with db.transaction() as conn:
        ids = [r["id"] for r in rows]
        placeholders = ",".join("?" for _ in ids)
        conn.execute(f"DELETE FROM uploads WHERE id IN ({placeholders})", ids)
    return len(rows)


def _check_rate_limits(db: Database, settings: Settings, ip: str, demo_slug: str) -> None:
    if not settings.enforce_rate_limits:
        return
    now = datetime.now(timezone.utc)
    hour_ago = (now - timedelta(hours=1)).isoformat()
    day_ago = (now - timedelta(days=1)).isoformat()
    ip_key = f"ip:{ip}"
    demo_key = f"demo:{demo_slug}"

    with db.transaction(immediate=True) as conn:
        ip_cnt = conn.execute(
            "SELECT COUNT(*) AS c FROM rate_limits WHERE bucket_key = ? AND created_at >= ?",
            (ip_key, hour_ago),
        ).fetchone()["c"]
        if ip_cnt >= settings.rate_limit_ip_per_hour:
            raise HTTPException(status_code=429, detail="Hourly upload limit reached for this IP.")

        demo_cnt = conn.execute(
            "SELECT COUNT(*) AS c FROM rate_limits WHERE bucket_key = ? AND created_at >= ?",
            (demo_key, day_ago),
        ).fetchone()["c"]
        if demo_cnt >= settings.rate_limit_demo_per_day:
            raise HTTPException(status_code=429, detail="Daily upload limit reached for this demo page.")

        now_iso = now.isoformat()
        conn.execute("INSERT INTO rate_limits (bucket_key, created_at) VALUES (?, ?)", (ip_key, now_iso))
        conn.execute("INSERT INTO rate_limits (bucket_key, created_at) VALUES (?, ?)", (demo_key, now_iso))


def _load_demo_samples(settings: Settings, slug: str) -> list[dict[str, Any]]:
    manifest_path = settings.demos_dir / slug / "samples" / "samples_manifest.json"
    if not manifest_path.exists():
        return []
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return []


def _build_email_highlighted_html(source_text: str, spans: list[tuple[int, int, str]]) -> str:
    """Safely escape email text and wrap non-overlapping verified evidence spans in <mark>."""
    if not source_text:
        return ""
    valid = [(max(0, s), min(len(source_text), e), k) for s, e, k in spans if e > s]
    valid.sort(key=lambda x: (x[0], -(x[1] - x[0])))

    merged: list[tuple[int, int, str]] = []
    cursor = 0
    for s, e, k in valid:
        if s < cursor:
            continue
        merged.append((s, e, k))
        cursor = e

    out: list[str] = []
    pos = 0
    for s, e, k in merged:
        if s > pos:
            out.append(html_lib.escape(source_text[pos:s]))
        out.append(
            f'<mark class="od-email-hl" data-hl-key="{html_lib.escape(k)}">'
            f"{html_lib.escape(source_text[s:e])}</mark>"
        )
        pos = e
    if pos < len(source_text):
        out.append(html_lib.escape(source_text[pos:]))
    return "".join(out)


def _get_approved_orders(db: Database, slug: str) -> list[ValidatedOrder]:
    """Return all non-expired approved (`export_enabled == True`) orders for `slug`."""
    now_iso = datetime.now(timezone.utc).isoformat()
    catalog_skus = {it["sku"] for it in db.get_catalog_items(slug)}
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT result_json FROM uploads WHERE demo_slug = ? AND expires_at > ? ORDER BY created_at ASC",
            (slug, now_iso),
        ).fetchall()
    finally:
        conn.close()

    approved: list[ValidatedOrder] = []
    for r in rows:
        try:
            order = ValidatedOrder.model_validate_json(r["result_json"])
        except Exception:
            continue
        if order.export_enabled and validate_order_ready_for_export(order, catalog_skus).valid:
            approved.append(order)
    return approved


def _review_context(
    demo: dict[str, Any],
    order: ValidatedOrder,
    confirmed_banner: str | None = None,
    db: Database | None = None,
    include_oob_batch: bool = False,
    form_error: str | None = None,
) -> dict[str, Any]:
    """Prepare left-pane highlights (PDF bbox / Excel cells / Email spans) and KPI numbers."""
    meta = order.meta or {}
    page_count = int(meta.get("page_count") or 0)
    page_numbers = list(range(1, page_count + 1)) if page_count > 0 else []

    pdf_highlights: list[dict[str, Any]] = []
    sheet_hl_cells: dict[str, str] = {}
    header_cells: dict[str, str] = {}
    line_cells: dict[int, str] = {}
    email_spans: list[tuple[int, int, str]] = []

    def _register_hl(hl_key: str, label: str, hl: Any, is_header: bool = False, field_or_line: Any = None) -> None:
        if hl is None:
            return
        if hl.kind == "pdf_bbox" and hl.bbox and len(hl.bbox) == 4:
            x0, y0, x1, y1 = hl.bbox
            pdf_highlights.append({
                "key": hl_key,
                "label": label,
                "page": hl.page or 1,
                "left": round(max(0.0, x0 * 100.0), 2),
                "top": round(max(0.0, y0 * 100.0), 2),
                "width": round(max(1.5, (x1 - x0) * 100.0), 2),
                "height": round(max(1.2, (y1 - y0) * 100.0), 2),
                "snippet": hl.snippet or "",
            })
        elif hl.kind == "sheet_cell" and hl.cell:
            sheet_hl_cells[hl.cell] = hl_key
            if is_header and isinstance(field_or_line, str):
                header_cells[field_or_line] = hl.cell
            elif not is_header and isinstance(field_or_line, int):
                line_cells.setdefault(field_or_line, hl.cell)
        elif hl.kind == "email_span" and hl.start is not None and hl.end is not None:
            email_spans.append((hl.start, hl.end, hl_key))

    for fname, hl in order.header.highlights.items():
        _register_hl(f"hdr_{fname}", fname, hl, is_header=True, field_or_line=fname)

    for ln in order.lines:
        for fname, hl in ln.highlights.items():
            _register_hl(f"line_{ln.line_no}", f"Line {ln.line_no} {fname}", hl, is_header=False, field_or_line=ln.line_no)

    sheet_grid = meta.get("sheet_grid")
    sheet_name = meta.get("sheet_name") or "Sheet1"
    max_cols = max((len(r) for r in sheet_grid), default=0) if sheet_grid else 0
    sheet_col_letters = [get_column_letter(i) for i in range(1, max_cols + 1)]

    source_text = str(meta.get("source_text_preview") or "")
    email_highlighted_html = _build_email_highlighted_html(source_text, email_spans) if not page_numbers and not sheet_grid else ""

    # Estimated manual typing time saved: 4 min header + ~1.5 min per line (benchmark 8-15 min/order)
    est_minutes_saved = round(min(25.0, max(4.0, 4.0 + 1.5 * len(order.lines))), 1)
    slug = str(demo.get("slug") or order.demo_slug)
    catalog_items = db.get_catalog_items(slug) if db is not None else []
    approved_count = len(_get_approved_orders(db, slug)) if db is not None else (1 if order.export_enabled else 0)

    return {
        "demo": demo,
        "order": order,
        "page_numbers": page_numbers,
        "pdf_highlights": pdf_highlights,
        "sheet_grid": sheet_grid,
        "sheet_name": sheet_name,
        "sheet_col_letters": sheet_col_letters,
        "sheet_hl_cells": sheet_hl_cells,
        "header_cells": header_cells,
        "line_cells": line_cells,
        "email_highlighted_html": email_highlighted_html,
        "reason_labels": REASON_LABELS,
        "est_minutes_saved": est_minutes_saved,
        "confirmed_banner": confirmed_banner,
        "catalog_items": catalog_items,
        "approved_count": approved_count,
        "include_oob_batch": include_oob_batch,
        "today_iso": date.today().isoformat(),
        "form_error": form_error,
        "error_message": None,
    }


def _extract_sku_code(raw_sku: str) -> str:
    cleaned = (raw_sku or "").strip()
    if " — " in cleaned:
        cleaned = cleaned.split(" — ", 1)[0].strip()
    return cleaned


def _confirm_line_in_db(
    db: Database,
    slug: str,
    upload_id: str,
    line_no: int,
    sku: str,
    save_xref: bool = True,
    qty: str | None = None,
    unit_price: str | None = None,
) -> tuple[ValidatedOrder, str]:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT result_json FROM uploads WHERE id = ? AND demo_slug = ?",
            (upload_id, slug),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Upload not found or expired")
        order = ValidatedOrder.model_validate_json(row["result_json"])
    finally:
        conn.close()

    clean_sku = _extract_sku_code(sku)
    catalog_by_sku = {item["sku"]: item for item in db.get_catalog_items(slug)}
    if clean_sku not in catalog_by_sku:
        raise HTTPException(status_code=400, detail=f"SKU '{clean_sku}' not in catalog.")

    target_line = next((ln for ln in order.lines if ln.line_no == line_no), None)
    if not target_line:
        raise HTTPException(status_code=404, detail=f"Line {line_no} not found.")

    item = catalog_by_sku[clean_sku]

    # Resolve & strictly validate positive quantity (never fall back silently to '1')
    raw_qty_in = qty.strip() if (qty is not None and str(qty).strip() != "") else (target_line.qty or "")
    if not str(raw_qty_in).strip():
        raise HTTPException(
            status_code=400,
            detail=f"Line #{line_no} is missing quantity; enter a positive Qty before confirming.",
        )
    try:
        qty_dec = Decimal(str(raw_qty_in).strip())
    except InvalidOperation as exc:
        raise HTTPException(status_code=400, detail=f"Invalid quantity '{raw_qty_in}'.") from exc
    if qty_dec <= Decimal("0"):
        raise HTTPException(status_code=400, detail=f"Line #{line_no} quantity must be greater than 0.")

    # Resolve unit_price (explicit edit -> existing line price -> catalog price -> 0.00)
    price_source = target_line.price_source
    if unit_price is not None and str(unit_price).strip() != "":
        try:
            price_dec = Decimal(str(unit_price).strip())
        except InvalidOperation as exc:
            raise HTTPException(status_code=400, detail=f"Invalid unit price '{unit_price}'.") from exc
        if price_dec < Decimal("0"):
            raise HTTPException(status_code=400, detail="Unit price cannot be negative.")
        price_source = "po"
    elif target_line.unit_price is not None and str(target_line.unit_price).strip() != "":
        try:
            price_dec = Decimal(str(target_line.unit_price).strip())
        except InvalidOperation:
            price_dec = Decimal("0.00")
    elif item.get("price"):
        price_dec = Decimal(str(item["price"]))
        price_source = "catalog"
    else:
        price_dec = Decimal("0.00")
        price_source = "none"

    target_line.matched_sku = item["sku"]
    target_line.matched_description = item["description"]
    target_line.qty = str(qty_dec.normalize())
    target_line.uom = target_line.uom or item.get("uom") or "EA"
    target_line.unit_price = f"{price_dec:.2f}"
    target_line.price_source = price_source
    target_line.line_total = f"{compute_line_total(qty_dec, price_dec, price_basis=target_line.price_basis):.2f}"
    target_line.status = LineStatus.CONFIRMED
    target_line.reason_codes = []

    saved_msg = f"Line #{line_no} confirmed as {item['sku']} (Qty {target_line.qty} @ {target_line.unit_price})."
    if save_xref:
        cust = (order.header.customer_name or "*").strip()
        if target_line.customer_part_number and target_line.customer_part_number.strip():
            norm = normalize_code(target_line.customer_part_number)
            if norm:
                db.upsert_xref(slug, cust, norm, target_line.customer_part_number, item["sku"])
                saved_msg = (
                    f"Line #{line_no} confirmed as {item['sku']}. "
                    f"Saved '{target_line.customer_part_number}' → {item['sku']} to your cross-reference, "
                    "so next time this is an exact match!"
                )
        elif target_line.description and target_line.description.strip():
            desc_key = normalize_shorthand_xref_key(target_line.description)
            if desc_key:
                db.upsert_xref(slug, cust, desc_key, target_line.description.strip(), item["sku"])
                saved_msg = (
                    f"Line #{line_no} confirmed as {item['sku']}. "
                    f"Saved shorthand '{target_line.description.strip()}' → {item['sku']} to your cross-reference, "
                    "so next time this auto-matches!"
                )

    order.green_count = sum(1 for ln in order.lines if ln.status == LineStatus.GREEN)
    order.red_count = sum(1 for ln in order.lines if ln.status == LineStatus.RED)
    order.confirmed_count = sum(1 for ln in order.lines if ln.status == LineStatus.CONFIRMED)
    order.export_enabled = (order.red_count == 0) and (order.header.status != LineStatus.RED) and len(order.lines) > 0

    with db.transaction() as conn:
        conn.execute(
            "UPDATE uploads SET result_json = ?, status = ? WHERE id = ?",
            (order.model_dump_json(), "READY" if order.export_enabled else "NEEDS_REVIEW", upload_id),
        )
    db.log_event(
        slug,
        "line_confirmed",
        {
            "upload_id": upload_id,
            "line_no": line_no,
            "sku": item["sku"],
            "qty": target_line.qty,
            "unit_price": target_line.unit_price,
            "save_xref": save_xref,
        },
    )
    return order, saved_msg


def _normalize_confirm_date(raw_val: str | None, field_label: str, locale: str = "US", required: bool = True) -> str | None:
    val = (raw_val or "").strip()
    if not val:
        if required:
            raise HTTPException(status_code=400, detail=f"{field_label} is required.")
        return None
    try:
        return date.fromisoformat(val).isoformat()
    except ValueError:
        pass
    parsed = parse_po_date(val, locale=locale, is_requested_ship_date=False)
    if parsed.iso_date:
        return parsed.iso_date
    raise HTTPException(status_code=400, detail=f"Invalid {field_label} '{val}' (use YYYY-MM-DD).")


def _confirm_header_in_db(
    db: Database,
    upload_id: str,
    po_number: str,
    customer_name: str,
    ship_to: str,
    order_date: str,
    req_ship_date: str | None = None,
    slug_hint: str | None = None,
) -> tuple[dict[str, Any], ValidatedOrder, str]:
    conn = db.connect()
    try:
        if slug_hint:
            row = conn.execute(
                "SELECT demo_slug, result_json FROM uploads WHERE id = ? AND demo_slug = ?",
                (upload_id, slug_hint),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT demo_slug, result_json FROM uploads WHERE id = ?",
                (upload_id,),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Order upload not found or expired")
        slug = str(row["demo_slug"])
        order = ValidatedOrder.model_validate_json(row["result_json"])
    finally:
        conn.close()

    demo = db.get_demo(slug)
    if not demo:
        raise HTTPException(status_code=404, detail="Demo workspace not found")

    po_clean = (po_number or "").strip()
    cust_clean = (customer_name or "").strip()
    ship_clean = (ship_to or "").strip()
    if not po_clean:
        raise HTTPException(status_code=400, detail="PO Number is required to confirm header.")
    if not cust_clean:
        raise HTTPException(status_code=400, detail="Customer Name is required to confirm header.")
    if not ship_clean:
        raise HTTPException(status_code=400, detail="Ship To address is required to confirm header.")

    loc = str(demo.get("locale") or "US")
    ord_iso = _normalize_confirm_date(order_date, "Order Date", locale=loc, required=True)
    req_iso = _normalize_confirm_date(req_ship_date, "Requested Ship Date", locale=loc, required=False)

    order.header.po_number = po_clean
    order.header.customer_name = cust_clean
    order.header.ship_to = ship_clean
    order.header.order_date = ord_iso
    order.header.requested_ship_date = req_iso
    order.header.reason_codes = []
    order.header.status = LineStatus.GREEN

    order.green_count = sum(1 for ln in order.lines if ln.status == LineStatus.GREEN)
    order.red_count = sum(1 for ln in order.lines if ln.status == LineStatus.RED)
    order.confirmed_count = sum(1 for ln in order.lines if ln.status == LineStatus.CONFIRMED)
    order.export_enabled = (order.red_count == 0) and (order.header.status != LineStatus.RED) and len(order.lines) > 0

    with db.transaction() as conn:
        conn.execute(
            "UPDATE uploads SET po_number = ?, result_json = ?, status = ? WHERE id = ?",
            (po_clean, order.model_dump_json(), "READY" if order.export_enabled else "NEEDS_REVIEW", upload_id),
        )
    db.log_event(slug, "header_confirmed", {"upload_id": upload_id, "po_number": po_clean})
    banner = f"Header confirmed for PO #{po_clean} ({cust_clean})."
    return demo, order, banner


class ConfirmLineRequest(BaseModel):
    line_no: int
    sku: str
    save_xref: bool = True
    qty: str | None = None
    unit_price: str | None = None


class ConfirmHeaderRequest(BaseModel):
    po_number: str
    customer_name: str
    ship_to: str
    order_date: str
    req_ship_date: str | None = None


class ClientEventRequest(BaseModel):
    event_type: str
    payload: dict[str, Any] = {}


def _seed_starter_demos_if_empty(db: Database, cfg: Settings) -> None:
    """Seed the 3 built-in starter demos on first boot against an empty volume."""
    conn = db.connect()
    try:
        cnt = int(conn.execute("SELECT COUNT(*) AS c FROM demos").fetchone()["c"])
    finally:
        conn.close()
    if cnt > 0:
        return

    import csv
    import tempfile
    from eval.catalogs import build_eval_catalog
    from orderdesk.onboard.runner import onboard_prospect

    all_items, _ = build_eval_catalog()
    starters = [
        ("Midwest Pack & PPE", "midwest-pack", "US", "USD", {"PPE", "Packaging"}),
        ("Apex MRO & JanSan", "apex-mro", "US", "USD", {"JanSan", "MRO", "Fasteners"}),
        ("Thames Catering Disposables", "thames-catering", "UK", "GBP", {"PPE", "Food-Service"}),
    ]
    with tempfile.TemporaryDirectory(prefix="orderdesk_seed_") as tmpdir:
        tmp = Path(tmpdir)
        for company, slug, loc, cur, cats in starters:
            subset = [it for it in all_items if it.get("category") in cats] or all_items[:10]
            csv_path = tmp / f"{slug}.csv"
            with csv_path.open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["SKU", "Description", "Brand", "MPN", "GTIN", "UoM", "Pack Qty", "Price", "Category"])
                for it in subset:
                    w.writerow([
                        it["sku"], it["description"], it.get("brand", ""), it.get("mpn", ""),
                        it.get("gtin", ""), it.get("uom", "EA"), it.get("pack_qty", ""),
                        it.get("price", ""), it.get("category", ""),
                    ])
            onboard_prospect(
                db=db,
                settings=cfg,
                company_name=company,
                slug=slug,
                source=str(csv_path),
                locale=loc,
                currency=cur,
            )


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    db = Database(cfg.db_path)
    semantic_index = SemanticIndex(demos_dir=cfg.demos_dir, model_name=cfg.embedding_model)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        purge_expired_uploads(db)
        _seed_starter_demos_if_empty(db, cfg)

        async def _hourly_purge() -> None:
            while True:
                await asyncio.sleep(3600)
                purge_expired_uploads(db)

        task = asyncio.create_task(_hourly_purge())
        try:
            yield
        finally:
            task.cancel()

    app = FastAPI(title="AI Order Desk", version="0.1.0", lifespan=lifespan)
    app.state.settings = cfg
    app.state.db = db
    app.state.semantic_index = semantic_index

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def _require_admin(credentials: HTTPBasicCredentials = Depends(security)) -> str:
        ok_user = secrets.compare_digest(credentials.username.encode("utf-8"), b"admin")
        ok_pass = secrets.compare_digest(credentials.password.encode("utf-8"), cfg.admin_password.encode("utf-8"))
        if not (ok_user and ok_pass):
            raise HTTPException(
                status_code=401,
                detail="Unauthorized",
                headers={"WWW-Authenticate": 'Basic realm="AI Order Desk Admin"'},
            )
        return credentials.username

    @app.get("/health")
    def health() -> dict[str, Any]:
        guard = SpendGuard(db, cfg)
        return {
            "status": "ok",
            "spend_usd": f"{guard.total_spent_usd():.6f}",
            "spend_cap_usd": f"{cfg.spend_cap_usd:.2f}",
            "remaining_usd": f"{guard.remaining_usd():.6f}",
            "fuzzy_auto_accept": cfg.fuzzy_auto_accept,
            "default_locale": cfg.default_locale,
            "default_currency": cfg.default_currency,
        }

    @app.get("/", response_class=HTMLResponse)
    def root(request: Request) -> HTMLResponse:
        conn = db.connect()
        try:
            demos = [dict(r) for r in conn.execute("SELECT * FROM demos ORDER BY created_at DESC").fetchall()]
        finally:
            conn.close()
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={"demos": demos, "ttl_hours": cfg.ttl_hours},
        )

    @app.get("/demo/{slug}", response_class=HTMLResponse)
    def demo_page(request: Request, slug: str) -> HTMLResponse:
        demo = db.get_demo(slug)
        if not demo:
            raise HTTPException(status_code=404, detail="Demo not found")
        db.log_event(slug, "demo_opened", {})
        samples = _load_demo_samples(cfg, slug)
        approved_count = len(_get_approved_orders(db, slug))
        return templates.TemplateResponse(
            request=request,
            name="demo.html",
            context={
                "demo": demo,
                "samples": samples,
                "ttl_hours": cfg.ttl_hours,
                "approved_count": approved_count,
                "contact_email": cfg.contact_email.strip(),
            },
        )

    @app.post("/demo/{slug}/sample/{sample_id}", response_class=HTMLResponse)
    def demo_run_sample(request: Request, slug: str, sample_id: str) -> HTMLResponse:
        demo = db.get_demo(slug)
        if not demo:
            raise HTTPException(status_code=404, detail="Demo not found")
        samples = _load_demo_samples(cfg, slug)
        match = next((s for s in samples if s.get("id") == sample_id), None)
        if not match:
            raise HTTPException(status_code=404, detail="Sample not found")

        sample_path = cfg.demos_dir / slug / "samples" / match["filename"]
        if not sample_path.exists():
            raise HTTPException(status_code=404, detail="Sample file missing")

        db.log_event(slug, "sample_clicked", {"sample_id": sample_id, "filename": match["filename"]})
        client_ip = request.client.host if request.client else "unknown"

        try:
            order = process_po(
                db=db,
                settings=cfg,
                demo_slug=slug,
                content_bytes=sample_path.read_bytes(),
                filename=match["filename"],
                semantic_index=semantic_index,
                is_prospect_data=False,
                check_duplicate_po=False,
                ip_address=client_ip,
                render_digital_images=True,
            )
            ctx = _review_context(demo, order, db=db, include_oob_batch=True)
        except Exception as exc:
            ctx = {"demo": demo, "error_message": str(exc)}

        return templates.TemplateResponse(request=request, name="partials/review_panel.html", context=ctx)

    @app.post("/demo/{slug}/process-ui", response_class=HTMLResponse)
    async def demo_process_ui(
        request: Request,
        slug: str,
        file: UploadFile | None = File(default=None),
        raw_text: str | None = Form(default=None),
    ) -> HTMLResponse:
        demo = db.get_demo(slug)
        if not demo:
            raise HTTPException(status_code=404, detail="Demo not found")
        client_ip = request.client.host if request.client else "unknown"
        _check_rate_limits(db, cfg, client_ip, slug)

        content_bytes: bytes | None = None
        filename = "email.txt"
        if file is not None and file.filename:
            content_bytes = await file.read()
            filename = file.filename
        elif not raw_text or not raw_text.strip():
            return templates.TemplateResponse(
                request=request,
                name="partials/review_panel.html",
                context={"demo": demo, "error_message": "Please upload a PO file or paste email text."},
            )

        try:
            order = process_po(
                db=db,
                settings=cfg,
                demo_slug=slug,
                content_bytes=content_bytes,
                filename=filename,
                raw_text=raw_text,
                semantic_index=semantic_index,
                is_prospect_data=(cfg.strict_zdr or (cfg.llm_provider == "gemini" and cfg.gemini_tier == "paid")),
                check_duplicate_po=True,
                ip_address=client_ip,
                render_digital_images=True,
            )
            ctx = _review_context(demo, order, db=db, include_oob_batch=True)
        except (InputLimitError, SpendCapExceededError, FreeTierPolicyError, ValueError) as exc:
            ctx = {"demo": demo, "error_message": str(exc)}

        return templates.TemplateResponse(request=request, name="partials/review_panel.html", context=ctx)

    @app.post("/demo/{slug}/uploads/{upload_id}/confirm-ui", response_class=HTMLResponse)
    async def demo_confirm_ui(
        request: Request,
        slug: str,
        upload_id: str,
        line_no: int = Form(...),
        sku: str = Form(...),
        qty: str | None = Form(default=None),
        unit_price: str | None = Form(default=None),
        manual_form: str | None = Form(default=None),
        save_xref: bool | None = Form(default=None),
    ) -> HTMLResponse:
        demo = db.get_demo(slug)
        if not demo:
            raise HTTPException(status_code=404, detail="Demo not found")
        # In an HTML checkbox form, unchecked sends save_xref=None; Top-3 hx-vals sends save_xref=true
        if manual_form == "1":
            eff_save_xref = bool(save_xref)
        else:
            eff_save_xref = True if save_xref is None else bool(save_xref)
        try:
            order, banner = _confirm_line_in_db(
                db,
                slug,
                upload_id,
                line_no=line_no,
                sku=sku,
                save_xref=eff_save_xref,
                qty=qty,
                unit_price=unit_price,
            )
            ctx = _review_context(demo, order, confirmed_banner=banner, db=db, include_oob_batch=True)
        except HTTPException as exc:
            if exc.status_code == 400 and "hx-request" in request.headers:
                conn = db.connect()
                try:
                    r = conn.execute("SELECT result_json FROM uploads WHERE id = ?", (upload_id,)).fetchone()
                finally:
                    conn.close()
                if r:
                    cur_order = ValidatedOrder.model_validate_json(r["result_json"])
                    ctx = _review_context(demo, cur_order, db=db, include_oob_batch=True, form_error=str(exc.detail))
                    return templates.TemplateResponse(request=request, name="partials/review_panel.html", context=ctx)
            raise
        return templates.TemplateResponse(request=request, name="partials/review_panel.html", context=ctx)

    @app.post("/orders/{order_id}/confirm-header", response_model=None)
    async def confirm_header_route(request: Request, order_id: str) -> Response:
        ctype = (request.headers.get("content-type") or "").lower()
        is_json = "application/json" in ctype
        if is_json:
            payload = await request.json()
            body = ConfirmHeaderRequest.model_validate(payload)
            _demo, order, _banner = _confirm_header_in_db(
                db=db,
                upload_id=order_id,
                po_number=body.po_number,
                customer_name=body.customer_name,
                ship_to=body.ship_to,
                order_date=body.order_date,
                req_ship_date=body.req_ship_date,
            )
            return Response(content=order.model_dump_json(), media_type="application/json")

        form = await request.form()
        try:
            demo, order, banner = _confirm_header_in_db(
                db=db,
                upload_id=order_id,
                po_number=str(form.get("po_number") or ""),
                customer_name=str(form.get("customer_name") or ""),
                ship_to=str(form.get("ship_to") or ""),
                order_date=str(form.get("order_date") or ""),
                req_ship_date=str(form.get("req_ship_date") or "") or None,
            )
            ctx = _review_context(demo, order, confirmed_banner=banner, db=db, include_oob_batch=True)
            return templates.TemplateResponse(request=request, name="partials/review_panel.html", context=ctx)
        except HTTPException as exc:
            if exc.status_code == 400 and "hx-request" in request.headers:
                conn = db.connect()
                try:
                    r = conn.execute("SELECT demo_slug, result_json FROM uploads WHERE id = ?", (order_id,)).fetchone()
                finally:
                    conn.close()
                if r:
                    d = db.get_demo(str(r["demo_slug"])) or {"slug": r["demo_slug"], "currency": "USD", "locale": "US"}
                    cur_order = ValidatedOrder.model_validate_json(r["result_json"])
                    ctx = _review_context(d, cur_order, db=db, include_oob_batch=True, form_error=str(exc.detail))
                    return templates.TemplateResponse(request=request, name="partials/review_panel.html", context=ctx)
            raise

    @app.post("/demo/{slug}/uploads/{upload_id}/confirm-header-ui", response_class=HTMLResponse)
    def demo_confirm_header_ui(
        request: Request,
        slug: str,
        upload_id: str,
        po_number: str = Form(...),
        customer_name: str = Form(...),
        ship_to: str = Form(...),
        order_date: str = Form(...),
        req_ship_date: str | None = Form(default=None),
    ) -> HTMLResponse:
        demo, order, banner = _confirm_header_in_db(
            db=db,
            upload_id=upload_id,
            po_number=po_number,
            customer_name=customer_name,
            ship_to=ship_to,
            order_date=order_date,
            req_ship_date=req_ship_date,
            slug_hint=slug,
        )
        ctx = _review_context(demo, order, confirmed_banner=banner, db=db, include_oob_batch=True)
        return templates.TemplateResponse(request=request, name="partials/review_panel.html", context=ctx)

    @app.get("/demo/{slug}/export/batch/{fmt_file}")
    def export_batch_orders(slug: str, fmt_file: str) -> Response:
        demo = db.get_demo(slug)
        if not demo:
            raise HTTPException(status_code=404, detail="Demo not found")

        orders = _get_approved_orders(db, slug)
        if not orders:
            raise HTTPException(status_code=400, detail="No approved orders available for batch export.")

        catalog_skus = {it["sku"] for it in db.get_catalog_items(slug)}
        locale = demo.get("locale", "US")
        currency = demo.get("currency", "USD")
        fmt_clean = fmt_file.lower().removesuffix(".csv")

        if fmt_clean == "qbo":
            try:
                payload = export_qbo_csv_batch(orders, locale=locale)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            val = validate_qbo_csv(payload, catalog_skus, locale=locale)
            if not val.valid:
                raise HTTPException(status_code=422, detail="Batch QBO export failed validation: " + "; ".join(val.errors))
            db.log_event(slug, "batch_export_clicked", {"format": "qbo", "orders": len(orders)})
            return Response(
                content=payload.encode("utf-8"),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{slug}_batch_qbo_invoices.csv"'},
            )

        if fmt_clean == "xero":
            try:
                payload = export_xero_csv_batch(orders, locale=locale, currency=currency)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            val = validate_xero_csv(payload, catalog_skus, locale=locale)
            if not val.valid:
                raise HTTPException(status_code=422, detail="Batch Xero export failed validation: " + "; ".join(val.errors))
            db.log_event(slug, "batch_export_clicked", {"format": "xero", "orders": len(orders)})
            return Response(
                content=payload.encode("utf-8"),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{slug}_batch_xero_invoices.csv"'},
            )

        raise HTTPException(status_code=400, detail=f"Unsupported batch format '{fmt_file}'. Use qbo.csv or xero.csv.")

    @app.get("/demo/{slug}/uploads/{upload_id}/page/{page_num}.png")
    def get_page_image(slug: str, upload_id: str, page_num: int) -> FileResponse:
        conn = db.connect()
        try:
            row = conn.execute(
                "SELECT storage_path FROM uploads WHERE id = ? AND demo_slug = ?",
                (upload_id, slug),
            ).fetchone()
            if not row or not row["storage_path"]:
                raise HTTPException(status_code=404, detail="Page image not found")
            img_path = Path(row["storage_path"]) / f"page_{page_num}.png"
            if not img_path.exists():
                raise HTTPException(status_code=404, detail="Page image not found")
            return FileResponse(img_path, media_type="image/png")
        finally:
            conn.close()

    @app.get("/demo/{slug}/uploads/{upload_id}/export/{fmt}")
    def export_order_file(slug: str, upload_id: str, fmt: str) -> Response:
        demo = db.get_demo(slug)
        if not demo:
            raise HTTPException(status_code=404, detail="Demo not found")

        conn = db.connect()
        try:
            row = conn.execute(
                "SELECT result_json FROM uploads WHERE id = ? AND demo_slug = ?",
                (upload_id, slug),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Upload not found or expired")
            order = ValidatedOrder.model_validate_json(row["result_json"])
        finally:
            conn.close()

        catalog_skus = {it["sku"] for it in db.get_catalog_items(slug)}
        ready = validate_order_ready_for_export(order, catalog_skus)
        if not ready.valid:
            raise HTTPException(status_code=400, detail="Export blocked: " + "; ".join(ready.errors))

        po_safe = (order.header.po_number or upload_id[:8]).replace(" ", "_")
        locale = demo.get("locale", "US")
        currency = demo.get("currency", "USD")

        fmt_low = fmt.lower()
        if fmt_low == "qbo":
            payload = export_qbo_csv(order, locale=locale)
            val = validate_qbo_csv(payload, catalog_skus, locale=locale)
            if not val.valid:
                raise HTTPException(status_code=422, detail="QBO export failed validation: " + "; ".join(val.errors))
            db.log_event(slug, "export_clicked", {"upload_id": upload_id, "format": "qbo"})
            return Response(
                content=payload.encode("utf-8"),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{po_safe}_qbo_invoice.csv"'},
            )

        if fmt_low == "xero":
            payload = export_xero_csv(order, locale=locale, currency=currency)
            val = validate_xero_csv(payload, catalog_skus, locale=locale)
            if not val.valid:
                raise HTTPException(status_code=422, detail="Xero export failed validation: " + "; ".join(val.errors))
            db.log_event(slug, "export_clicked", {"upload_id": upload_id, "format": "xero"})
            return Response(
                content=payload.encode("utf-8"),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{po_safe}_xero_invoice.csv"'},
            )

        if fmt_low == "xlsx":
            xlsx_bytes = export_generic_xlsx(order)
            val = validate_generic_xlsx(xlsx_bytes, catalog_skus)
            if not val.valid:
                raise HTTPException(status_code=422, detail="XLSX export failed validation: " + "; ".join(val.errors))
            db.log_event(slug, "export_clicked", {"upload_id": upload_id, "format": "xlsx"})
            return Response(
                content=xlsx_bytes,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": f'attachment; filename="{po_safe}_sales_order.xlsx"'},
            )

        raise HTTPException(status_code=400, detail=f"Unsupported export format '{fmt}'. Use qbo, xero, or xlsx.")

    @app.get("/admin", response_class=HTMLResponse)
    def admin_dashboard(
        request: Request,
        slug: str | None = Query(default=None),
        _user: str = Depends(_require_admin),
    ) -> HTMLResponse:
        guard = SpendGuard(db, cfg)
        conn = db.connect()
        try:
            demos = [dict(r) for r in conn.execute("SELECT * FROM demos ORDER BY created_at DESC").fetchall()]
            if slug:
                events = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM events WHERE demo_slug = ? ORDER BY id DESC LIMIT 200",
                        (slug,),
                    ).fetchall()
                ]
            else:
                events = [
                    dict(r)
                    for r in conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 200").fetchall()
                ]
        finally:
            conn.close()

        return templates.TemplateResponse(
            request=request,
            name="admin.html",
            context={
                "demos": demos,
                "events": events,
                "filter_slug": slug,
                "spend_usd": f"{guard.total_spent_usd():.6f}",
                "spend_cap_usd": f"{cfg.spend_cap_usd:.2f}",
                "remaining_usd": f"{guard.remaining_usd():.6f}",
            },
        )

    # --- JSON API Endpoints ---

    @app.post("/api/demos/{slug}/events")
    def api_log_event(slug: str, body: ClientEventRequest) -> dict[str, str]:
        allowed = {
            "demo_opened",
            "sample_clicked",
            "upload",
            "line_confirmed",
            "header_confirmed",
            "export_clicked",
            "batch_export_clicked",
            "roi_changed",
            "cta_clicked",
        }
        if body.event_type not in allowed:
            raise HTTPException(status_code=400, detail="Unsupported event type")
        db.log_event(slug, body.event_type, body.payload)
        return {"status": "logged"}

    @app.post("/api/demos/{slug}/process", response_model=ValidatedOrder)
    async def api_process_po(
        request: Request,
        slug: str,
        file: UploadFile | None = File(default=None),
        raw_text: str | None = Form(default=None),
        bypass_cache: bool = Form(default=False),
        is_prospect_data: bool = Form(default=False),
        check_duplicate_po: bool = Form(default=True),
        locale_override: str | None = Form(default="USE_DEMO"),
    ) -> ValidatedOrder:
        demo = db.get_demo(slug)
        if not demo:
            raise HTTPException(status_code=404, detail=f"Demo '{slug}' not found")

        client_ip = request.client.host if request.client else "unknown"
        _check_rate_limits(db, cfg, client_ip, slug)

        content_bytes: bytes | None = None
        filename = "email.txt"
        if file is not None:
            content_bytes = await file.read()
            filename = file.filename or "upload.bin"
        elif raw_text is None or not raw_text.strip():
            raise HTTPException(status_code=400, detail="Provide either 'file' or 'raw_text'.")

        effective_locale_override = None if locale_override == "NONE" else locale_override

        try:
            order = process_po(
                db=db,
                settings=cfg,
                demo_slug=slug,
                content_bytes=content_bytes,
                filename=filename,
                raw_text=raw_text,
                semantic_index=semantic_index,
                is_prospect_data=is_prospect_data,
                bypass_cache=bypass_cache,
                check_duplicate_po=check_duplicate_po,
                demo_locale_override=effective_locale_override,
                ip_address=client_ip,
                render_digital_images=False,
            )
        except InputLimitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (SpendCapExceededError, FreeTierPolicyError) as exc:
            raise HTTPException(status_code=402, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return order

    @app.get("/api/demos/{slug}/uploads/{upload_id}", response_model=ValidatedOrder)
    def api_get_upload(slug: str, upload_id: str) -> ValidatedOrder:
        conn = db.connect()
        try:
            row = conn.execute(
                "SELECT result_json FROM uploads WHERE id = ? AND demo_slug = ?",
                (upload_id, slug),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Upload not found or expired")
            return ValidatedOrder.model_validate_json(row["result_json"])
        finally:
            conn.close()

    @app.post("/api/demos/{slug}/uploads/{upload_id}/confirm", response_model=ValidatedOrder)
    def api_confirm_line(slug: str, upload_id: str, body: ConfirmLineRequest) -> ValidatedOrder:
        order, _ = _confirm_line_in_db(
            db,
            slug,
            upload_id,
            body.line_no,
            body.sku,
            body.save_xref,
            qty=body.qty,
            unit_price=body.unit_price,
        )
        return order

    @app.post("/api/demos/{slug}/uploads/{upload_id}/confirm-header", response_model=ValidatedOrder)
    def api_confirm_header(slug: str, upload_id: str, body: ConfirmHeaderRequest) -> ValidatedOrder:
        _demo, order, _ = _confirm_header_in_db(
            db=db,
            upload_id=upload_id,
            po_number=body.po_number,
            customer_name=body.customer_name,
            ship_to=body.ship_to,
            order_date=body.order_date,
            req_ship_date=body.req_ship_date,
            slug_hint=slug,
        )
        return order

    return app


app = create_app()
