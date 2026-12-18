"""Pre-launch hardening sprint tests (P8):
1. Red header escape hatch unlocks export_enabled
2. Manual SKU picker + qty/unit_price editing & no silent qty='1' fallback in QBO/Xero/XLSX
3. Shorthand email without customer_part_number saves to customer_xref & auto-matches GREEN
4. Batch QBO & Xero CSV exports combine multiple approved orders cleanly
5. Configurable ORDERDESK_CONTACT_EMAIL & ORDERDESK_STRICT_ZDR blocks Groq free tier
6. scripts/run_prospect_audit.py generates accuracy_audit.xlsx + batched QBO/Xero CSVs
"""

from __future__ import annotations

import csv
import io
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from eval.catalogs import build_eval_catalog
from orderdesk.app import create_app
from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.export.export_validators import validate_qbo_csv, validate_xero_csv
from orderdesk.export.generic_xlsx import export_generic_xlsx
from orderdesk.export.qbo_csv import export_qbo_csv
from orderdesk.export.xero_csv import export_xero_csv
from orderdesk.extract.budget import FreeTierPolicyError, SpendGuard
from orderdesk.extract.schema import (
    LineStatus,
    MatchMethod,
    ValidatedHeader,
    ValidatedLine,
    ValidatedOrder,
)
from orderdesk.onboard.runner import onboard_prospect
from scripts.run_prospect_audit import run_prospect_audit


def _setup_workspace(tmp_path: Path, **cfg_overrides) -> tuple[Settings, TestClient, set[str]]:
    defaults = {
        "data_dir": tmp_path / "data",
        "llm_provider": "mock",
        "enable_semantic_embeddings": False,
        "enforce_rate_limits": False,
    }
    defaults.update(cfg_overrides)
    cfg = Settings(**defaults)
    app = create_app(cfg)
    items, _ = build_eval_catalog()
    app.state.db.upsert_demo("acme", "Acme Wholesale Supply", locale="US", currency="USD")
    app.state.db.replace_catalog("acme", items)
    skus = {it["sku"] for it in items}
    return cfg, TestClient(app), skus


def test_red_header_escape_hatch_unlocks_export(tmp_path: Path) -> None:
    _cfg, client, catalog_skus = _setup_workspace(tmp_path)

    # Email PO missing Ship To -> Line 1 is GREEN (exact SKU), Header is RED (MISSING_SHIP_TO)
    po_missing_ship = (
        "PO #: PO-HDR-101\n"
        "Order Date: 2026-12-18\n"
        "Customer: Harbor Catering\n\n"
        "- 4 CS GLV-NIT-BLU-L Blue Nitrile Exam Gloves Large 4 mil\n"
    )
    r_ui = client.post("/demo/acme/process-ui", data={"raw_text": po_missing_ship})
    assert r_ui.status_code == 200
    assert "header-edit-form" in r_ui.text
    assert "MISSING_SHIP_TO" in r_ui.text
    assert "export-locked-badge" in r_ui.text

    conn = client.app.state.db.connect()
    upload_id = conn.execute("SELECT id FROM uploads WHERE demo_slug='acme' ORDER BY created_at DESC LIMIT 1").fetchone()["id"]
    conn.close()

    # Empty ship_to must be rejected with 400
    r_bad = client.post(
        f"/orders/{upload_id}/confirm-header",
        data={
            "po_number": "PO-HDR-101",
            "customer_name": "Harbor Catering",
            "ship_to": "   ",
            "order_date": "2026-12-18",
        },
    )
    assert r_bad.status_code == 400

    # Confirm header with valid Ship To -> clears header RED flags and unlocks export!
    r_ok = client.post(
        f"/orders/{upload_id}/confirm-header",
        data={
            "po_number": "PO-HDR-101-REV",
            "customer_name": "Harbor Catering LLC",
            "ship_to": "500 Dockside Way, Seattle, WA 98101",
            "order_date": "2026-12-18",
            "req_ship_date": "2026-12-24",
        },
    )
    assert r_ok.status_code == 200
    assert "export-unlocked-badge" in r_ok.text
    assert "Header: 🟢 GREEN" in r_ok.text

    updated = client.get(f"/api/demos/acme/uploads/{upload_id}").json()
    assert updated["header"]["status"] == "GREEN"
    assert updated["header"]["reason_codes"] == []
    assert updated["header"]["po_number"] == "PO-HDR-101-REV"
    assert updated["header"]["ship_to"] == "500 Dockside Way, Seattle, WA 98101"
    assert updated["export_enabled"] is True

    r_qbo = client.get(f"/demo/acme/uploads/{upload_id}/export/qbo")
    assert r_qbo.status_code == 200
    assert validate_qbo_csv(r_qbo.text, catalog_skus, locale="US").valid is True


def test_manual_sku_picker_qty_price_edit_and_no_silent_qty_1_fallback(tmp_path: Path) -> None:
    _cfg, client, catalog_skus = _setup_workspace(tmp_path)

    # 1. Verify exporters strictly refuse missing or non-positive qty instead of silently defaulting to "1"
    for bad_qty in (None, "", "0", "-3"):
        bad_order = ValidatedOrder(
            upload_id="u1",
            demo_slug="acme",
            input_type="email",
            filename="po.txt",
            content_hash="h1",
            model_used="mock",
            header=ValidatedHeader(
                po_number="PO-BAD-QTY",
                order_date="2026-12-18",
                customer_name="Buyer",
                ship_to="100 Main St, Dallas, TX 75201",
                status=LineStatus.GREEN,
            ),
            lines=[
                ValidatedLine(
                    line_no=1,
                    description="Gloves",
                    qty=bad_qty,
                    raw_qty=None,
                    uom="CS",
                    unit_price="68.50",
                    matched_sku="GLV-NIT-BLU-L",
                    match_method=MatchMethod.EXACT_ID,
                    status=LineStatus.CONFIRMED,
                )
            ],
            confirmed_count=1,
            export_enabled=True,
        )
        with pytest.raises(ValueError, match="quantity"):
            export_qbo_csv(bad_order)
        with pytest.raises(ValueError, match="quantity"):
            export_xero_csv(bad_order)
        with pytest.raises(ValueError, match="quantity"):
            export_generic_xlsx(bad_order)

    # 2. Submit a PO with a math mismatch + manually pick an arbitrary catalog SKU (with datalist label) and edit qty & price
    po_broken_math = (
        "PO #: PO-MATH-55\n"
        "Order Date: 2026-12-18\n"
        "Customer: Summit Logistics\n"
        "Ship To: 420 Industrial Pkwy, Columbus, OH 43228\n\n"
        "- 2 CS UNKNOWN-999 Mystery Shipping Supplies @ $10.00 = $99.00\n"
    )
    r_proc = client.post("/demo/acme/process-ui", data={"raw_text": po_broken_math})
    assert r_proc.status_code == 200
    assert "tenant-skus-" in r_proc.text
    assert "manual-sku-input-1" in r_proc.text

    conn = client.app.state.db.connect()
    upload_id = conn.execute("SELECT id FROM uploads WHERE demo_slug='acme' ORDER BY created_at DESC LIMIT 1").fetchone()["id"]
    conn.close()

    # Non-positive qty on confirm must be rejected with 400
    assert (
        client.post(
            f"/demo/acme/uploads/{upload_id}/confirm-ui",
            data={"line_no": 1, "sku": "PKG-BOX-121212", "qty": "0", "unit_price": "24.75", "manual_form": "1"},
        ).status_code
        == 400
    )

    # Manual confirm with datalist-formatted SKU + corrected qty=7 and unit_price=22.50
    r_conf = client.post(
        f"/demo/acme/uploads/{upload_id}/confirm-ui",
        data={
            "line_no": 1,
            "sku": "PKG-BOX-121212 — Corrugated Kraft Shipping Box 12in x 12in x 12in",
            "qty": "7",
            "unit_price": "22.50",
            "manual_form": "1",
            "save_xref": "true",
        },
    )
    assert r_conf.status_code == 200
    assert "export-unlocked-badge" in r_conf.text

    updated = client.get(f"/api/demos/acme/uploads/{upload_id}").json()
    ln = updated["lines"][0]
    assert ln["matched_sku"] == "PKG-BOX-121212"
    assert ln["qty"] == "7"
    assert ln["unit_price"] == "22.50"
    assert ln["line_total"] == "157.50"
    assert updated["export_enabled"] is True

    r_qbo = client.get(f"/demo/acme/uploads/{upload_id}/export/qbo")
    assert r_qbo.status_code == 200
    assert validate_qbo_csv(r_qbo.text, catalog_skus, locale="US").valid is True
    rows = list(csv.reader(io.StringIO(r_qbo.text)))
    assert rows[1][4] == "PKG-BOX-121212"
    assert rows[1][6] == "7"
    assert rows[1][7] == "22.50"
    assert rows[1][8] == "157.50"


def test_shorthand_email_without_part_number_saves_xref_and_automatches_green(tmp_path: Path) -> None:
    _cfg, client, _skus = _setup_workspace(tmp_path)

    # First email: shorthand description with NO customer_part_number -> initially RED (SKU_UNMATCHED)
    email_1 = (
        "PO #: PO-SHORT-1\n"
        "Order Date: 2026-12-18\n"
        "Customer: Bayshore Bistro\n"
        "Ship To: 780 Port Ave, Tampa, FL 33605\n\n"
        "- 3 CS house brown sealing tape\n"
    )
    r1 = client.post("/api/demos/acme/process", data={"raw_text": email_1, "check_duplicate_po": "false"}).json()
    assert r1["lines"][0]["customer_part_number"] is None
    assert r1["lines"][0]["status"] == "RED"
    assert r1["export_enabled"] is False

    # Confirm line 1 -> saves normalized shorthand description XRef for Bayshore Bistro
    r_conf = client.post(
        f"/api/demos/acme/uploads/{r1['upload_id']}/confirm",
        json={"line_no": 1, "sku": "PKG-TAPE-3-KRF", "save_xref": True},
    )
    assert r_conf.status_code == 200
    assert r_conf.json()["export_enabled"] is True

    # Second email from same customer with same shorthand description (different qty!) -> auto-matches GREEN!
    email_2 = (
        "PO #: PO-SHORT-2\n"
        "Order Date: 2026-12-18\n"
        "Customer: Bayshore Bistro\n"
        "Ship To: 780 Port Ave, Tampa, FL 33605\n\n"
        "- 8 CS house brown sealing tape!\n"
    )
    r2 = client.post("/api/demos/acme/process", data={"raw_text": email_2, "check_duplicate_po": "false"}).json()
    assert r2["lines"][0]["matched_sku"] == "PKG-TAPE-3-KRF"
    assert r2["lines"][0]["match_method"] == "EXACT_XREF"
    assert r2["lines"][0]["qty"] == "8"
    assert r2["lines"][0]["status"] == "GREEN"
    assert r2["export_enabled"] is True


def test_batch_qbo_and_xero_csv_exports_combine_multiple_approved_orders(tmp_path: Path) -> None:
    _cfg, client, catalog_skus = _setup_workspace(tmp_path)

    # With 0 approved orders, batch export returns 400 and workspace shows disabled batch buttons
    assert client.get("/demo/acme/export/batch/qbo.csv").status_code == 400
    assert client.get("/demo/acme/export/batch/xero.csv").status_code == 400
    r_page0 = client.get("/demo/acme")
    assert "0 Approved" in r_page0.text
    assert "batch-export-qbo-disabled" in r_page0.text

    # Upload 2 distinct clean orders (using catalog SKUs containing digits so MockLLMClient splits part #)
    for po_no, sku, qty, uom in [
        ("PO-B101", "PKG-WRP-18-80", "3", "RL"),
        ("PO-B102", "PKG-TAPE-3-KRF", "5", "CS"),
    ]:
        txt = (
            f"PO #: {po_no}\n"
            "Order Date: 2026-12-18\n"
            "Customer: Midwest Buyer\n"
            "Ship To: 420 Industrial Pkwy, Columbus, OH 43228\n\n"
            f"- {qty} {uom} {sku} Wholesale Item\n"
        )
        res = client.post("/api/demos/acme/process", data={"raw_text": txt}).json()
        assert res["export_enabled"] is True

    r_page2 = client.get("/demo/acme")
    assert "2 Approved" in r_page2.text
    assert "/demo/acme/export/batch/qbo.csv" in r_page2.text

    r_qbo = client.get("/demo/acme/export/batch/qbo.csv")
    assert r_qbo.status_code == 200
    assert validate_qbo_csv(r_qbo.text, catalog_skus, locale="US").valid is True
    qbo_rows = list(csv.reader(io.StringIO(r_qbo.text)))
    assert len(qbo_rows) == 3  # 1 header + 2 orders
    assert {qbo_rows[1][0], qbo_rows[2][0]} == {"SO-PO-B101", "SO-PO-B102"}

    r_xero = client.get("/demo/acme/export/batch/xero.csv")
    assert r_xero.status_code == 200
    assert validate_xero_csv(r_xero.text, catalog_skus, locale="US").valid is True
    xero_rows = list(csv.reader(io.StringIO(r_xero.text)))
    assert len(xero_rows) == 3
    assert {xero_rows[1][10], xero_rows[2][10]} == {"SO-PO-B101", "SO-PO-B102"}


def test_configurable_contact_email_and_strict_zdr_blocks_groq_free_tier(tmp_path: Path) -> None:
    # 1. Contact email unset -> dev warning rendered, zero hardcoded orders@aiorderdesk.example
    _cfg_dev, client_dev, _ = _setup_workspace(tmp_path / "dev_ws", contact_email="")
    html_dev = client_dev.get("/demo/acme").text
    assert "orders@aiorderdesk.example" not in html_dev
    assert "contact-email-dev-warning" in html_dev

    # Contact email set -> clean mailto rendered
    _cfg_live, client_live, _ = _setup_workspace(tmp_path / "live_ws", contact_email="ops@myorderdesk.com")
    html_live = client_live.get("/demo/acme").text
    assert "mailto:ops@myorderdesk.com?subject=" in html_live
    assert "contact-email-dev-warning" not in html_live

    # 2. STRICT_ZDR=True blocks Groq free tier, Gemini free tier, and mock, while allowing paid OpenAI ZDR
    cfg_groq = Settings(
        data_dir=tmp_path / "zdr_groq",
        llm_provider="openai",
        openai_api_key="gsk_fake_free_groq_key_12345",
        strict_zdr=True,
    )
    guard_groq = SpendGuard(Database(cfg_groq.db_path), cfg_groq)
    with pytest.raises(FreeTierPolicyError, match="STRICT_ZDR"):
        guard_groq.enforce_data_policy("openai", "paid", is_prospect_data=True)
    with pytest.raises(FreeTierPolicyError, match="STRICT_ZDR"):
        guard_groq.enforce_data_policy("gemini", "free", is_prospect_data=False)
    with pytest.raises(FreeTierPolicyError, match="STRICT_ZDR"):
        guard_groq.enforce_data_policy("mock", "free", is_prospect_data=False)

    cfg_openai_zdr = Settings(
        data_dir=tmp_path / "zdr_openai",
        llm_provider="openai",
        openai_api_key="sk-proj-paid-openai-zdr-key",
        openai_base_url=None,
        strict_zdr=True,
    )
    guard_openai = SpendGuard(Database(cfg_openai_zdr.db_path), cfg_openai_zdr)
    # Must NOT raise for paid OpenAI ZDR
    guard_openai.enforce_data_policy("openai", "paid", is_prospect_data=True)


def test_prospect_audit_cli_generates_xlsx_and_batched_csvs(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    cfg = Settings(
        data_dir=data_dir,
        llm_provider="mock",
        enable_semantic_embeddings=False,
        enforce_rate_limits=False,
    )
    db = Database(cfg.db_path)
    items, _ = build_eval_catalog()
    cat_csv = tmp_path / "cat.csv"
    with cat_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["SKU", "Description", "UoM", "Price", "Category"])
        for it in items:
            w.writerow([it["sku"], it["description"], it.get("uom", "CS"), it.get("price", "50.00"), it.get("category", "")])

    onboard_prospect(db=db, settings=cfg, company_name="Audit Prospect Co", slug="audit-co", source=str(cat_csv))

    in_dir = tmp_path / "in_pos"
    in_dir.mkdir()
    # PO 1: clean & approved
    (in_dir / "po1_clean.txt").write_text(
        "PO #: PO-AUD-1\nOrder Date: 2026-12-18\nCustomer: Buyer One\nShip To: 100 Main St, Austin, TX 78701\n- 2 CS PKG-TAPE-3-KRF Reinforced Kraft Tape\n",
        encoding="utf-8",
    )
    # PO 2: red line (unknown item)
    (in_dir / "po2_red.txt").write_text(
        "PO #: PO-AUD-2\nOrder Date: 2026-12-18\nCustomer: Buyer Two\nShip To: 200 Oak Ave, Dallas, TX 75201\n- 5 CS TOTALLY-UNKNOWN-999 Mystery Item\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "out_audit"
    res = subprocess.run(
        [
            sys.executable,
            "scripts/run_prospect_audit.py",
            "--slug", "audit-co",
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--data-dir", str(data_dir),
            "--provider", "mock",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "POs=2 (approved=1)" in res.stdout

    xlsx_p = out_dir / "accuracy_audit.xlsx"
    qbo_p = out_dir / "batch_qbo_approved.csv"
    xero_p = out_dir / "batch_xero_approved.csv"
    assert xlsx_p.exists() and qbo_p.exists() and xero_p.exists()

    wb = openpyxl.load_workbook(xlsx_p)
    assert wb.sheetnames == ["Summary", "Line_Audit"]
    assert wb["Line_Audit"].max_row == 3  # 1 header + 2 PO lines
    wb.close()

    qbo_rows = list(csv.reader(io.StringIO(qbo_p.read_text(encoding="utf-8"))))
    assert len(qbo_rows) == 2  # header + 1 approved PO
    assert qbo_rows[1][0] == "SO-PO-AUD-1"
