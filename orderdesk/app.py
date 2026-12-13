"""FastAPI application: Stage 1 side-by-side HTMX/Alpine demo UI, ERP exports, JSON API, and /admin."""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import secrets
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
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
from orderdesk.export.qbo_csv import export_qbo_csv
from orderdesk.export.xero_csv import export_xero_csv
from orderdesk.extract.budget import FreeTierPolicyError, SpendCapExceededError, SpendGuard
from orderdesk.extract.schema import LineStatus, ValidatedOrder
from orderdesk.ingest.detect import InputLimitError
from orderdesk.match.normalize import normalize_code
from orderdesk.match.semantic import SemanticIndex
from orderdesk.pipeline import process_po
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


def _review_context(
    demo: dict[str, Any],
    order: ValidatedOrder,
    confirmed_banner: str | None = None,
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
        "error_message": None,
    }


def _confirm_line_in_db(
    db: Database,
    slug: str,
    upload_id: str,
    line_no: int,
    sku: str,
    save_xref: bool = True,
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

    catalog_by_sku = {item["sku"]: item for item in db.get_catalog_items(slug)}
    if sku not in catalog_by_sku:
        raise HTTPException(status_code=400, detail=f"SKU '{sku}' not in catalog.")

    target_line = next((ln for ln in order.lines if ln.line_no == line_no), None)
    if not target_line:
        raise HTTPException(status_code=404, detail=f"Line {line_no} not found.")

    item = catalog_by_sku[sku]
    target_line.matched_sku = item["sku"]
    target_line.matched_description = item["description"]
    target_line.status = LineStatus.CONFIRMED
    target_line.reason_codes = []
    if not target_line.unit_price and item.get("price"):
        target_line.unit_price = item["price"]
        target_line.price_source = "catalog"

    saved_msg = f"Line #{line_no} confirmed as {item['sku']}."
    if save_xref and target_line.customer_part_number:
        norm = normalize_code(target_line.customer_part_number)
        if norm:
            cust = (order.header.customer_name or "*").strip()
            db.upsert_xref(slug, cust, norm, target_line.customer_part_number, item["sku"])
            saved_msg = (
                f"Line #{line_no} confirmed as {item['sku']}. "
                f"Saved '{target_line.customer_part_number}' → {item['sku']} to your cross-reference, "
                "so next time this is an exact match!"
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
    db.log_event(slug, "line_confirmed", {"upload_id": upload_id, "line_no": line_no, "sku": sku, "save_xref": save_xref})
    return order, saved_msg


class ConfirmLineRequest(BaseModel):
    line_no: int
    sku: str
    save_xref: bool = True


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
        return templates.TemplateResponse(
            request=request,
            name="demo.html",
            context={"demo": demo, "samples": samples, "ttl_hours": cfg.ttl_hours},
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
            ctx = _review_context(demo, order)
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
                is_prospect_data=(cfg.llm_provider == "gemini" and cfg.gemini_tier == "paid"),
                check_duplicate_po=True,
                ip_address=client_ip,
                render_digital_images=True,
            )
            ctx = _review_context(demo, order)
        except (InputLimitError, SpendCapExceededError, FreeTierPolicyError, ValueError) as exc:
            ctx = {"demo": demo, "error_message": str(exc)}

        return templates.TemplateResponse(request=request, name="partials/review_panel.html", context=ctx)

    @app.post("/demo/{slug}/uploads/{upload_id}/confirm-ui", response_class=HTMLResponse)
    def demo_confirm_ui(
        request: Request,
        slug: str,
        upload_id: str,
        line_no: int = Form(...),
        sku: str = Form(...),
        save_xref: bool = Form(default=True),
    ) -> HTMLResponse:
        demo = db.get_demo(slug)
        if not demo:
            raise HTTPException(status_code=404, detail="Demo not found")
        order, banner = _confirm_line_in_db(db, slug, upload_id, line_no=line_no, sku=sku, save_xref=save_xref)
        ctx = _review_context(demo, order, confirmed_banner=banner)
        return templates.TemplateResponse(request=request, name="partials/review_panel.html", context=ctx)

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
        allowed = {"demo_opened", "sample_clicked", "upload", "line_confirmed", "export_clicked", "roi_changed", "cta_clicked"}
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
        order, _ = _confirm_line_in_db(db, slug, upload_id, body.line_no, body.sku, body.save_xref)
        return order

    return app


app = create_app()
