"""Phase P7 verification: Real headless Chromium Playwright Time-to-Wow (Criterion #8)
and single-worker uvicorn + Dockerfile structural check.
"""

from __future__ import annotations

import csv
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import sync_playwright

from eval.catalogs import build_eval_catalog
from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.onboard.runner import onboard_prospect


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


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


def test_dockerfile_single_worker_and_tesseract_requirements() -> None:
    """Verify Dockerfile meets Railway Free & OCR constraints and every COPY source exists."""
    root = Path(__file__).resolve().parent.parent
    df = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim" in df
    assert "tesseract-ocr" in df
    assert "--workers 1" in df
    assert "uvicorn orderdesk.app:app" in df
    assert (root / "pyproject.toml").exists()
    assert (root / "orderdesk" / "app.py").exists()
    assert (root / "eval" / "__init__.py").exists()


def test_playwright_e2e_time_to_wow_and_zero_errors(tmp_path: Path) -> None:
    """Launch real single-worker uvicorn server and verify full 2-minute demo flow in Chromium:
    - Criterion #8: cold browser -> /demo/<slug> -> click sample -> matched order renders in <= 60s
    - Side-by-side PDF image + highlight pulse, Excel grid, Email spans
    - Red line confirmation unlocks Export bar
    - ROI calculator USD <-> GBP toggle works live
    - Zero browser console errors, zero uncaught page errors, zero 5xx responses
    """
    data_dir = tmp_path / "data"
    cfg = Settings(
        data_dir=data_dir,
        llm_provider="mock",
        enable_semantic_embeddings=True,
        enforce_rate_limits=False,
    )
    db = Database(cfg.db_path)
    csv_path = _write_csv(tmp_path / "acme.csv")
    onboard_prospect(
        db=db,
        settings=cfg,
        company_name="Acme Supply Co",
        slug="acme-supply",
        source=str(csv_path),
        locale="US",
        currency="USD",
    )

    port = _free_port()
    env = os.environ.copy()
    env["ORDERDESK_DATA_DIR"] = str(data_dir)
    env["ORDERDESK_LLM_PROVIDER"] = "mock"
    env["ORDERDESK_ENFORCE_RATE_LIMITS"] = "false"
    env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "orderdesk.app:app",
            "--host", "127.0.0.1", "--port", str(port), "--workers", "1",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    base_url = f"http://127.0.0.1:{port}"

    try:
        # Wait for single-worker uvicorn to become healthy
        healthy = False
        for _ in range(60):
            try:
                r = httpx.get(f"{base_url}/health", timeout=2.0)
                if r.status_code == 200 and r.json().get("status") == "ok":
                    healthy = True
                    break
            except Exception:
                pass
            time.sleep(0.25)
        assert healthy, "Single-worker uvicorn server failed to start cleanly."

        console_errors: list[str] = []
        page_errors: list[str] = []
        server_5xx: list[str] = []

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            page = context.new_page()

            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on("response", lambda resp: server_5xx.append(f"{resp.status} {resp.url}") if resp.status >= 500 else None)

            # 1. Cold open -> click Sample PDF -> wait for matched order (Criterion #8: <= 60s!)
            t0 = time.perf_counter()
            page.goto(f"{base_url}/demo/acme-supply", wait_until="networkidle")
            assert "Acme Supply Co" in page.title()
            assert "24 hours" in page.get_by_test_id("privacy-notice").inner_text()

            page.get_by_test_id("sample-btn-pdf").click()
            page.get_by_test_id("kpi-bar").wait_for(state="visible", timeout=30_000)
            page.get_by_test_id("lines-table").wait_for(state="visible", timeout=10_000)
            time_to_wow_sec = round(time.perf_counter() - t0, 2)
            assert time_to_wow_sec <= 60.0, f"Time-to-wow {time_to_wow_sec}s exceeded 60s cap!"

            # Verify rendered PDF page PNG loaded with real pixel dimensions
            pdf_img = page.locator(".od-pdf-page img").first
            pdf_img.wait_for(state="visible", timeout=10_000)
            natural_w = pdf_img.evaluate("img => img.naturalWidth")
            assert natural_w > 100

            # Click line 1 -> verify highlight pulse activates on left pane
            page.get_by_test_id("line-row-1").click()
            assert page.locator(".hl-active").count() >= 1

            # Export starts LOCKED because of intentional near-miss typo line
            assert page.get_by_test_id("export-locked-badge").is_visible()

            # Click first suggestion button in red drawer -> turns blue CONFIRMED & UNLOCKS export!
            first_confirm = page.locator('[data-testid^="confirm-sugg-"]').first
            first_confirm.click()
            page.get_by_test_id("confirm-toast").wait_for(state="visible", timeout=15_000)
            page.get_by_test_id("export-unlocked-badge").wait_for(state="visible", timeout=15_000)
            assert page.get_by_test_id("export-qbo").is_visible()
            assert page.get_by_test_id("export-xero").is_visible()
            assert page.get_by_test_id("export-xlsx").is_visible()

            # 2. Click Sample Excel -> verify HTML grid preview & unlocked exports
            page.get_by_test_id("sample-btn-xlsx").click()
            page.get_by_test_id("sheet-preview").wait_for(state="visible", timeout=15_000)
            page.get_by_test_id("line-row-1").click()
            assert page.locator("td.hl-active").count() >= 1

            # 3. Click Sample Email -> verify email highlight spans render
            page.get_by_test_id("sample-btn-email").click()
            page.get_by_test_id("email-preview").wait_for(state="visible", timeout=15_000)
            assert page.locator("mark.od-email-hl").count() >= 1

            # 4. ROI calculator USD <-> GBP toggle works live via Alpine.js
            net_usd = page.get_by_test_id("roi-net-gain").inner_text()
            assert "$" in net_usd
            page.get_by_test_id("roi-gbp-btn").click()
            page.wait_for_timeout(150)
            net_gbp = page.get_by_test_id("roi-net-gain").inner_text()
            assert "£" in net_gbp

            browser.close()

        assert console_errors == [], f"Browser console errors: {console_errors}"
        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert server_5xx == [], f"HTTP 5xx server responses: {server_5xx}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
