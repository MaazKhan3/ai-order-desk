"""Unit tests for Phase P0: SQLite DB, SpendGuard ($3.00 cap), ResponseCache, FastAPI & hygiene."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from eval.catalogs import build_eval_catalog
from orderdesk.app import create_app, purge_expired_uploads
from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.extract.budget import FreeTierPolicyError, SpendCapExceededError, SpendGuard
from orderdesk.extract.cache import ResponseCache
from orderdesk.match.normalize import normalize_code


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = {
        "data_dir": tmp_path / "data",
        "llm_provider": "mock",
        "enable_semantic_embeddings": False,
        "enforce_rate_limits": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_spend_guard_enforces_hard_cap_and_records_decimal(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, spend_cap_usd=Decimal("0.01"))
    db = Database(cfg.db_path)
    guard = SpendGuard(db, cfg)

    # 10,000 input + 2,000 output on gemini-3.5-flash-lite ($0.30/1M in, $2.50/1M out)
    # = $0.003 + $0.005 = $0.008 <= $0.01 -> allowed
    est = guard.check_can_spend("gemini-3.5-flash-lite", 10_000, 2_000, tier="paid")
    assert est == Decimal("0.008000")

    spent = guard.record_usage(
        provider="gemini",
        model="gemini-3.5-flash-lite",
        tier="paid",
        purpose="test",
        input_tokens=10_000,
        output_tokens=2_000,
    )
    assert spent == Decimal("0.008000")
    assert guard.total_spent_usd() == Decimal("0.008000")
    assert guard.remaining_usd() == Decimal("0.002000")

    # Next call estimating $0.008 would push spend to $0.016 > $0.01 -> MUST RAISE!
    with pytest.raises(SpendCapExceededError):
        guard.check_can_spend("gemini-3.5-flash-lite", 10_000, 2_000, tier="paid")


def test_spend_guard_blocks_free_tier_for_prospect_data(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, llm_provider="gemini", gemini_tier="free")
    db = Database(cfg.db_path)
    guard = SpendGuard(db, cfg)

    # Synthetic/public eval allowed on free tier
    guard.enforce_data_policy("gemini", "free", is_prospect_data=False)

    # Real prospect PO MUST be refused on Gemini free tier
    with pytest.raises(FreeTierPolicyError):
        guard.enforce_data_policy("gemini", "free", is_prospect_data=True)

    # Paid tier allowed for real prospect PO
    guard.enforce_data_policy("gemini", "paid", is_prospect_data=True)


def test_response_cache_hit_and_bypass(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    db = Database(cfg.db_path)
    cache = ResponseCache(db)

    k = cache.make_key("abc123", "v1.0", "gemini-2.5-flash-lite")
    assert cache.get(k) is None

    cache.put(k, "v1.0", "gemini-2.5-flash-lite", {"po_number": {"value": "PO-1", "evidence": "PO-1"}}, 100, 50)
    hit = cache.get(k)
    assert hit is not None
    assert hit.payload["po_number"]["value"] == "PO-1"
    assert hit.input_tokens == 100

    # Criterion #6 requires cache bypass
    assert cache.get(k, bypass=True) is None


def test_fastapi_process_confirm_xref_and_purge(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    db: Database = app.state.db
    catalog, _ = build_eval_catalog()
    db.upsert_demo("acme", "Acme Supply", locale="US", currency="USD")
    db.replace_catalog("acme", catalog)

    client = TestClient(app)

    # Health check
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"
    assert h.json()["spend_cap_usd"] == "3.00"

    # Submit an email PO with a custom unknown buyer code -> RED line
    email_po = (
        "PO #: PO-9901\n"
        "Order Date: 2026-12-12\n"
        "Requested Ship Date: 2026-12-20\n"
        "Customer: Acme Buyer\n"
        "Ship To: 123 Main St, Austin, TX 78701\n\n"
        "- 3 CS BUYER-X100 Blue Nitrile Exam Gloves Large 4 mil\n"
    )
    resp = client.post(
        "/api/demos/acme/process",
        data={"raw_text": email_po, "check_duplicate_po": "false"},
    )
    assert resp.status_code == 200
    data = resp.json()
    upload_id = data["upload_id"]
    assert upload_id is not None

    # Confirm line 1 -> turns CONFIRMED (blue) and saves cross-ref for BUYER-X100 -> GLV-NIT-BLU-L
    c_resp = client.post(
        f"/api/demos/acme/uploads/{upload_id}/confirm",
        json={"line_no": 1, "sku": "GLV-NIT-BLU-L", "save_xref": True},
    )
    assert c_resp.status_code == 200
    confirmed = c_resp.json()
    assert confirmed["lines"][0]["status"] == "CONFIRMED"
    assert confirmed["lines"][0]["matched_sku"] == "GLV-NIT-BLU-L"
    assert confirmed["export_enabled"] is True

    # Next PO using BUYER-X100 now resolves directly via EXACT_XREF -> GREEN!
    resp2 = client.post(
        "/api/demos/acme/process",
        data={"raw_text": email_po.replace("PO-9901", "PO-9902"), "check_duplicate_po": "false"},
    )
    assert resp2.status_code == 200
    d2 = resp2.json()
    assert d2["lines"][0]["match_method"] == "EXACT_XREF"
    assert d2["lines"][0]["status"] == "GREEN"

    # Data hygiene: purge with TTL=0 deletes all uploads and files
    purged = purge_expired_uploads(db, ttl_hours_override=0)
    assert purged >= 2
    assert client.get(f"/api/demos/acme/uploads/{upload_id}").status_code == 404
