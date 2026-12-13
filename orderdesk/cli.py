"""Typer CLI entrypoint (`uv run orderdesk ...`)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer

from orderdesk.config import Settings, get_settings
from orderdesk.db import Database
from orderdesk.extract.budget import SpendGuard

app = typer.Typer(name="orderdesk", help="AI Order Desk CLI (Stage 1 Demo MVP)")


@app.command("init-db")
def init_db() -> None:
    """Initialize SQLite schema."""
    settings = get_settings()
    Database(settings.db_path)
    typer.echo(f"Initialized SQLite database at {settings.db_path}")


@app.command("spend")
def show_spend() -> None:
    """Display cumulative LLM API spend vs hard cap."""
    settings = get_settings()
    db = Database(settings.db_path)
    guard = SpendGuard(db, settings)
    typer.echo(
        f"Spent: ${guard.total_spent_usd():.6f} / Cap: ${settings.spend_cap_usd:.2f} "
        f"(Remaining: ${guard.remaining_usd():.6f})"
    )


@app.command("serve")
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind host"),
    port: int = typer.Option(8000, help="Bind port"),
) -> None:
    """Run FastAPI server with 1 worker (Railway Free RAM-safe)."""
    import uvicorn

    uvicorn.run("orderdesk.app:app", host=host, port=port, workers=1)


@app.command("onboard")
def onboard(
    company: str = typer.Option(..., "--company", help="Prospect company display name"),
    slug: str = typer.Option(..., "--slug", help="URL slug for /demo/<slug>"),
    source: str = typer.Option(..., "--source", help="Local CSV/XLSX price list path or public storefront URL"),
    locale: str = typer.Option("US", "--locale", help="Default locale: US or UK"),
    currency: str = typer.Option("USD", "--currency", help="Default currency: USD or GBP"),
    logo_url: Optional[str] = typer.Option(None, "--logo-url", help="Optional explicit logo image URL"),
    delay: float = typer.Option(1.0, "--delay", help="Polite HTTP delay in seconds between requests"),
    max_pages: int = typer.Option(20, "--max-pages", help="Maximum pages to crawl on public storefronts"),
) -> None:
    """Onboard a prospect catalog and publish /demo/<slug> in under 15 minutes (PLAN.md §6)."""
    from orderdesk.onboard.runner import onboard_prospect

    settings = get_settings()
    db = Database(settings.db_path)
    report = onboard_prospect(
        db=db,
        settings=settings,
        company_name=company,
        slug=slug,
        source=source,
        locale=locale,
        currency=currency,
        logo_url=logo_url,
        delay_seconds=delay,
        max_pages=max_pages,
    )
    typer.echo(
        f"Onboarded '{report['company_name']}' -> {report['demo_url']} | "
        f"source={report['source_kind']} | SKUs={report['catalog_size']} | "
        f"auto_sec={report['automated_total_sec']}s | "
        f"with_2min_check={report['projected_total_with_2min_check_sec']}s | "
        f"15min_SLA={'PASS' if report['passed_15min_sla'] else 'FAIL'}"
    )
    typer.echo(f"Report: {report['report_path']}")
    if not report["passed_15min_sla"]:
        sys.exit(1)


@app.command("build-eval")
def build_eval(
    force: bool = typer.Option(False, "--force", help="Rebuild eval/dev (never overwrites frozen eval/po30 unless forced)"),
    force_po30: bool = typer.Option(False, "--force-po30", help="Allow rebuilding frozen eval/po30"),
) -> None:
    """Generate synthetic + degraded eval/dev (20 POs) and frozen eval/po30 (30 POs)."""
    from eval.build_set import build_all_eval_sets

    summary = build_all_eval_sets(base_dir=Path("eval"), force_dev=force, force_po30=force_po30)
    typer.echo(f"Eval sets built: dev={summary['dev_count']} POs, po30={summary['po30_count']} POs")


@app.command("eval")
def run_eval(
    eval_set: Path = typer.Option(Path("eval/dev"), "--set", help="Path to eval dataset (eval/dev or eval/po30)"),
    target: Optional[str] = typer.Option(None, "--target", help="Optional HTTP base URL (e.g. http://localhost:8000)"),
    provider: Optional[str] = typer.Option(None, "--provider", help="Override LLM provider: mock | gemini | openai"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Disable LLM response cache (Criterion #6)"),
    fuzzy_auto_accept: Optional[bool] = typer.Option(None, "--fuzzy-auto-accept/--no-fuzzy-auto-accept"),
    allow_stage1_partial: bool = typer.Option(False, "--allow-p4-only", help="Exit 0 if P0-P4 core criteria pass while P5-P7 checks are pending"),
) -> None:
    """Run the 10-criteria automated evaluation harness and write HTML + JSON report."""
    from eval.run import run_evaluation

    settings = Settings()
    if provider:
        settings.llm_provider = provider  # type: ignore[assignment]
    if fuzzy_auto_accept is not None:
        settings.fuzzy_auto_accept = fuzzy_auto_accept

    report, passed = run_evaluation(
        eval_dir=eval_set,
        settings=settings,
        target_url=target,
        bypass_cache=no_cache,
        p4_only_gate=allow_stage1_partial,
    )
    typer.echo(f"HTML report: {report['report_html']}")
    typer.echo(f"JSON report: {report['report_json']}")
    if not passed:
        sys.exit(1)


if __name__ == "__main__":
    app()
