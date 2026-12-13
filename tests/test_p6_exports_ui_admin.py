"""Tests for Phase P6: QBO/Xero/XLSX exporters & validators (Criterion #7), UI routes, /admin, hygiene (#9)."""

from __future__ import annotations

import base64
import csv
import io
from pathlib import Path

from fastapi.testclient import TestClient

from eval.catalogs import build_eval_catalog
from orderdesk.app import create_app, purge_expired_uploads
from orderdesk.config import Settings
from orderdesk.export.export_validators import (
    validate_generic_xlsx,
    validate_qbo_csv,
    validate_xero_csv,
)
from orderdesk.export.qbo_csv import QBO_OFFICIAL_HEADERS
from orderdesk.export.xero_csv import XERO_OFFICIAL_HEADERS
from orderdesk.onboard.runner import onboard_prospect


def _write_csv(path: Path) -> Path:
    items, _ = build_eval_catalog()
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["SKU", "Description", "Brand", "MPN", "GTIN", "UoM", "Pack Qty", "Price", "Category"])
        for it in items:
            w.writerow([
                it["sku"], it["description"], it.get("brand", ""), it.get("mpn", ""),
                it.get("gtin", ""), it.get("uom", "EA"), it.get("pack_qty", ""),
                it.get("price", ""), it.get("category", ""),
            ])
    return path


def _basic_auth(user: str, password: str) -> dict[str, str]:
    tok = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {tok}"}


def test_p6_sample_ui_confirm_unlock_exports_and_admin(tmp_path: Path) -> None:
    cfg = Settings(
        data_dir=tmp_path / "data",
        llm_provider="mock",
        enable_semantic_embeddings=True,
        enforce_rate_limits=False,
        admin_password="secret-admin-pass",
    )
    app = create_app(cfg)
    csv_path = _write_csv(tmp_path / "catalog.csv")
    onboard_prospect(
        db=app.state.db,
        settings=cfg,
        company_name="Acme Packaging Co",
        slug="acme-pkg",
        source=str(csv_path),
        locale="US",
        currency="USD",
    )
    catalog_skus = {it["sku"] for it in app.state.db.get_catalog_items("acme-pkg")}

    client = TestClient(app)

    # 1. GET /demo/acme-pkg renders noindex, catalog count, privacy notice, and ROI calculator
    r_demo = client.get("/demo/acme-pkg")
    assert r_demo.status_code == 200
    assert "noindex" in r_demo.text
    assert "24 hours" in r_demo.text
    assert "Order Desk ROI Calculator" in r_demo.text

    # 2. Sample PDF PO (has 1 intentional near-miss typo -> export must be LOCKED!)
    r_pdf = client.post("/demo/acme-pkg/sample/pdf")
    assert r_pdf.status_code == 200
    assert "export-locked-badge" in r_pdf.text
    assert "SKU_CODE_NEAR_MISS" in r_pdf.text
    assert "/page/1.png" in r_pdf.text

    # Extract upload_id from DB
    conn = app.state.db.connect()
    row = conn.execute("SELECT id, result_json FROM uploads WHERE demo_slug='acme-pkg' ORDER BY created_at DESC LIMIT 1").fetchone()
    conn.close()
    upload_id = row["id"]

    # Page 1 PNG image serves properly
    r_png = client.get(f"/demo/acme-pkg/uploads/{upload_id}/page/1.png")
    assert r_png.status_code == 200
    assert r_png.headers["content-type"] == "image/png"
    assert r_png.content[:8] == b"\x89PNG\r\n\x1a\n"

    # Attempting to download export while RED line exists MUST return 400!
    assert client.get(f"/demo/acme-pkg/uploads/{upload_id}/export/qbo").status_code == 400
    assert client.get(f"/demo/acme-pkg/uploads/{upload_id}/export/xero").status_code == 400
    assert client.get(f"/demo/acme-pkg/uploads/{upload_id}/export/xlsx").status_code == 400

    # Confirm the red line using its top suggested SKU
    order_before = client.get(f"/api/demos/acme-pkg/uploads/{upload_id}").json()
    red_line = next(ln for ln in order_before["lines"] if ln["status"] == "RED")
    sugg_sku = red_line["suggestions"][0]["sku"]

    r_conf = client.post(
        f"/demo/acme-pkg/uploads/{upload_id}/confirm-ui",
        data={"line_no": red_line["line_no"], "sku": sugg_sku, "save_xref": "true"},
    )
    assert r_conf.status_code == 200
    assert "export-unlocked-badge" in r_conf.text
    assert "cross-reference" in r_conf.text

    # 3. Criterion #7: All 3 ERP exports now succeed and pass column-for-column validators!
    r_qbo = client.get(f"/demo/acme-pkg/uploads/{upload_id}/export/qbo")
    assert r_qbo.status_code == 200
    qbo_rows = list(csv.reader(io.StringIO(r_qbo.text)))
    assert qbo_rows[0] == QBO_OFFICIAL_HEADERS
    assert validate_qbo_csv(r_qbo.text, catalog_skus, locale="US").valid is True

    r_xero = client.get(f"/demo/acme-pkg/uploads/{upload_id}/export/xero")
    assert r_xero.status_code == 200
    xero_rows = list(csv.reader(io.StringIO(r_xero.text)))
    assert xero_rows[0] == XERO_OFFICIAL_HEADERS
    assert validate_xero_csv(r_xero.text, catalog_skus, locale="US").valid is True

    r_xlsx = client.get(f"/demo/acme-pkg/uploads/{upload_id}/export/xlsx")
    assert r_xlsx.status_code == 200
    assert validate_generic_xlsx(r_xlsx.content, catalog_skus).valid is True

    # 4. Sample Excel renders sheet grid & Sample Email renders highlighted spans
    r_xls_ui = client.post("/demo/acme-pkg/sample/xlsx")
    assert r_xls_ui.status_code == 200
    assert "sheet-preview" in r_xls_ui.text
    assert "export-unlocked-badge" in r_xls_ui.text

    r_eml_ui = client.post("/demo/acme-pkg/sample/email")
    assert r_eml_ui.status_code == 200
    assert "email-preview" in r_eml_ui.text
    assert "od-email-hl" in r_eml_ui.text

    # 5. Client event endpoint + Password-protected /admin console
    assert client.post("/api/demos/acme-pkg/events", json={"event_type": "cta_clicked", "payload": {"src": "test"}}).status_code == 200
    assert client.get("/admin").status_code == 401
    assert client.get("/admin", headers=_basic_auth("admin", "wrong")).status_code == 401
    r_admin = client.get("/admin", headers=_basic_auth("admin", "secret-admin-pass"))
    assert r_admin.status_code == 200
    for ev_name in ("demo_opened", "sample_clicked", "upload", "line_confirmed", "export_clicked", "cta_clicked"):
        assert ev_name in r_admin.text

    # 6. Criterion #9: 24h deletion sweep removes page PNGs and DB records
    purged = purge_expired_uploads(app.state.db, ttl_hours_override=0)
    assert purged >= 3
    assert client.get(f"/demo/acme-pkg/uploads/{upload_id}/page/1.png").status_code == 404


def test_p6_uk_locale_xero_and_qbo_date_formatting(tmp_path: Path) -> None:
    cfg = Settings(
        data_dir=tmp_path / "data",
        llm_provider="mock",
        enable_semantic_embeddings=False,
        enforce_rate_limits=False,
    )
    app = create_app(cfg)
    csv_path = _write_csv(tmp_path / "uk_cat.csv")
    onboard_prospect(
        db=app.state.db,
        settings=cfg,
        company_name="Thames Wholesale UK",
        slug="thames-uk",
        source=str(csv_path),
        locale="UK",
        currency="GBP",
    )
    catalog_skus = {it["sku"] for it in app.state.db.get_catalog_items("thames-uk")}
    client = TestClient(app)

    r_xls = client.post("/demo/thames-uk/sample/xlsx")
    assert r_xls.status_code == 200
    assert "Download Xero CSV" in r_xls.text

    conn = app.state.db.connect()
    upload_id = conn.execute("SELECT id FROM uploads WHERE demo_slug='thames-uk' LIMIT 1").fetchone()["id"]
    conn.close()

    r_xero = client.get(f"/demo/thames-uk/uploads/{upload_id}/export/xero")
    assert r_xero.status_code == 200
    assert validate_xero_csv(r_xero.text, catalog_skus, locale="UK").valid is True
    assert "20% (VAT on Income)" in r_xero.text
    assert "GBP" in r_xero.text

    r_qbo = client.get(f"/demo/thames-uk/uploads/{upload_id}/export/qbo")
    assert r_qbo.status_code == 200
    assert validate_qbo_csv(r_qbo.text, catalog_skus, locale="UK").valid is True
