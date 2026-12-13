"""Evaluation harness runner supporting in-process execution and HTTP --target mode (PLAN.md §8b)."""

from __future__ import annotations

import json
import tempfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from jinja2 import Environment, FileSystemLoader

from eval.score import score_evaluation
from orderdesk.app import create_app, purge_expired_uploads
from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.extract.budget import SpendGuard
from orderdesk.extract.schema import ValidatedOrder
from orderdesk.match.normalize import normalize_code
from orderdesk.match.semantic import SemanticIndex
from orderdesk.pipeline import process_po


def _seed_eval_demo(db: Database, semantic_index: SemanticIndex, eval_dir: Path, slug: str, enable_semantic: bool) -> None:
    catalog = json.loads((eval_dir / "catalog.json").read_text(encoding="utf-8"))
    xrefs = json.loads((eval_dir / "xrefs.json").read_text(encoding="utf-8"))

    db.upsert_demo(slug=slug, company_name="Eval Distributor Inc", locale="US", currency="USD")
    db.replace_catalog(slug, catalog)
    for xr in xrefs:
        db.upsert_xref(
            demo_slug=slug,
            customer_id=xr["customer_id"],
            customer_part_norm=normalize_code(xr["customer_part_raw"]),
            customer_part_raw=xr["customer_part_raw"],
            sku=xr["sku"],
        )
    if enable_semantic:
        semantic_index.build_index(slug, db.get_catalog_items(slug))


def _check_data_hygiene(settings: Settings, db: Database, demo_slug: str) -> tuple[bool, str]:
    """Criterion #9: verify TTL=0 purge deletes files & DB rows and deletion notice renders on demo page."""
    # Insert a test upload record + file, purge with TTL=0, assert gone
    test_dir = settings.uploads_dir / "hygiene_probe"
    test_dir.mkdir(parents=True, exist_ok=True)
    probe_file = test_dir / "probe.txt"
    probe_file.write_text("temporary po", encoding="utf-8")

    now_iso = datetime.now(timezone.utc).isoformat()
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO uploads (
                id, demo_slug, filename, content_hash, input_type, po_number,
                status, result_json, storage_path, ip_address, created_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("hygiene_probe", demo_slug, "probe.txt", "hash", "email", "PO-PROBE", "READY", "{}", str(test_dir), "127.0.0.1", now_iso, now_iso),
        )

    purged = purge_expired_uploads(db, ttl_hours_override=0)
    conn = db.connect()
    try:
        remaining = conn.execute("SELECT COUNT(*) AS c FROM uploads WHERE id = 'hygiene_probe'").fetchone()["c"]
    finally:
        conn.close()

    file_gone = not probe_file.exists() and not test_dir.exists()

    # Check page notice text via FastAPI TestClient
    from fastapi.testclient import TestClient

    app = create_app(settings)
    client = TestClient(app)
    resp = client.get(f"/demo/{demo_slug}")
    has_notice = resp.status_code == 200 and "24 hours" in resp.text.lower() and "delete" in resp.text.lower()

    passed = (purged >= 1) and (remaining == 0) and file_gone and has_notice
    notes = f"purged={purged}, file_gone={file_gone}, db_gone={remaining == 0}, page_notice={has_notice}"
    return passed, notes


def run_evaluation(
    eval_dir: Path,
    settings: Settings | None = None,
    target_url: str | None = None,
    bypass_cache: bool = False,
    p4_only_gate: bool = False,
    reports_dir: Path = Path("eval/reports"),
) -> tuple[dict[str, Any], bool]:
    """Run all POs in `eval_dir`, score all 10 criteria, and write HTML + JSON reports."""
    cfg = settings or Settings()
    eval_dir = Path(eval_dir)
    if not (eval_dir / "catalog.json").exists():
        raise FileNotFoundError(f"Eval dataset not found at {eval_dir}. Run `uv run orderdesk build-eval` first.")

    demo_slug = f"eval-{eval_dir.name}"
    po_dirs = sorted(p for p in eval_dir.iterdir() if p.is_dir() and (p / "truth.json").exists())

    # Use isolated eval data directory unless targeting an external running server
    with tempfile.TemporaryDirectory(prefix="orderdesk_eval_") as tmpdir:
        eval_cfg = cfg.model_copy(deep=True)
        eval_cfg.data_dir = Path(tmpdir)
        eval_cfg.enforce_rate_limits = False

        db = Database(eval_cfg.db_path)
        semantic_index = SemanticIndex(demos_dir=eval_cfg.demos_dir, model_name=eval_cfg.embedding_model)
        _seed_eval_demo(db, semantic_index, eval_dir, demo_slug, enable_semantic=eval_cfg.enable_semantic_embeddings)

        spend_before = SpendGuard(db, eval_cfg).total_spent_usd()
        results: list[tuple[dict[str, Any], ValidatedOrder]] = []

        for po_dir in po_dirs:
            truth = json.loads((po_dir / "truth.json").read_text(encoding="utf-8"))
            po_file = po_dir / truth["filename"]
            content = po_file.read_bytes()
            ref_date = date.fromisoformat(truth.get("reference_date", "2026-12-12"))
            locale_override = truth.get("demo_locale_override", "USE_DEMO")

            if target_url:
                loc_form = "NONE" if locale_override is None else str(locale_override)
                with httpx.Client(timeout=60.0) as client:
                    resp = client.post(
                        f"{target_url.rstrip('/')}/api/demos/{demo_slug}/process",
                        files={"file": (po_file.name, content)},
                        data={
                            "bypass_cache": str(bypass_cache).lower(),
                            "check_duplicate_po": "false",
                            "locale_override": loc_form,
                        },
                    )
                    resp.raise_for_status()
                    order = ValidatedOrder.model_validate(resp.json())
            else:
                order = process_po(
                    db=db,
                    settings=eval_cfg,
                    demo_slug=demo_slug,
                    content_bytes=content,
                    filename=po_file.name,
                    semantic_index=semantic_index,
                    is_prospect_data=False,
                    bypass_cache=bypass_cache,
                    persist_upload=False,
                    check_duplicate_po=False,
                    demo_locale_override=locale_override,
                    reference_date=ref_date,
                )

            results.append((truth, order))

        spend_after = SpendGuard(db, eval_cfg).total_spent_usd()
        total_spend = max(Decimal("0.000000"), spend_after - spend_before)

        hygiene_ok, hygiene_notes = _check_data_hygiene(eval_cfg, db, demo_slug)

    settings_snapshot = {
        "llm_provider": cfg.llm_provider,
        "openai_base_url": cfg.resolved_openai_base_url if cfg.llm_provider == "openai" else None,
        "primary_model": cfg.openai_primary_model if cfg.llm_provider == "openai" else cfg.primary_model,
        "escalation_model": cfg.openai_escalation_model if cfg.llm_provider == "openai" else cfg.escalation_model,
        "vision_model": cfg.resolved_openai_vision_model if cfg.llm_provider == "openai" else None,
        "fuzzy_auto_accept": cfg.fuzzy_auto_accept,
        "fuzzy_min_score": cfg.fuzzy_min_score,
        "fuzzy_min_margin": cfg.fuzzy_min_margin,
        "fuzzy_min_attr_matches": cfg.fuzzy_min_attr_matches,
        "fuzzy_min_retriever_agreement": cfg.fuzzy_min_retriever_agreement,
        "rrf_k": cfg.rrf_k,
        "enable_semantic_embeddings": cfg.enable_semantic_embeddings,
        "spend_cap_usd": str(cfg.spend_cap_usd),
    }

    catalog_data = json.loads((eval_dir / "catalog.json").read_text(encoding="utf-8"))
    catalog_skus = {item["sku"] for item in catalog_data}

    manual_checks_path = eval_dir.parent / "manual_checks.yaml"
    report = score_evaluation(
        results=results,
        total_spend_usd=total_spend,
        hygiene_passed=hygiene_ok,
        hygiene_notes=hygiene_notes,
        settings_snapshot=settings_snapshot,
        manual_checks_path=manual_checks_path,
        cache_disabled=bypass_cache,
        catalog_skus=catalog_skus,
    )

    # Write JSON & HTML reports
    reports_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    json_path = reports_dir / f"{eval_dir.name}_{ts}.json"
    html_path = reports_dir / f"{eval_dir.name}_{ts}.html"

    report["eval_set"] = str(eval_dir)
    report["timestamp"] = ts
    report["report_json"] = str(json_path)
    report["report_html"] = str(html_path)

    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    env = Environment(loader=FileSystemLoader(str(Path(__file__).parent)))
    tpl = env.get_template("report.html.j2")
    html_rendered = tpl.render(eval_set=str(eval_dir), timestamp=ts, report=report)
    html_path.write_text(html_rendered, encoding="utf-8")

    gate_passed = report["p4_core_passed"] if p4_only_gate else report["full_stage1_passed"]
    return report, gate_passed
