"""Reusable 5-run cold-browser Playwright Time-to-Wow benchmark (PLAN.md §8b Criterion #8).

Usage:
    uv run python scripts/benchmark_time_to_wow.py --url http://127.0.0.1:8000/demo/acme-supply --runs 5
    uv run python scripts/benchmark_time_to_wow.py --url https://<your-app>.up.railway.app/demo/acme-supply --runs 5
"""

from __future__ import annotations

import argparse
import sys
import time

from playwright.sync_api import sync_playwright


def benchmark(url: str, runs: int = 5, sample_id: str = "pdf", max_seconds: float = 60.0) -> int:
    times: list[float] = []
    errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for i in range(1, runs + 1):
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            page = context.new_page()
            run_errors: list[str] = []
            page.on("console", lambda m: run_errors.append(f"console: {m.text}") if m.type == "error" else None)
            page.on("pageerror", lambda e: run_errors.append(f"pageerror: {e}"))
            page.on("response", lambda r: run_errors.append(f"HTTP {r.status} {r.url}") if r.status >= 500 else None)

            t0 = time.perf_counter()
            page.goto(url, wait_until="networkidle", timeout=60_000)
            page.get_by_test_id(f"sample-btn-{sample_id}").click()
            page.get_by_test_id("kpi-bar").wait_for(state="visible", timeout=60_000)
            page.get_by_test_id("lines-table").wait_for(state="visible", timeout=15_000)
            elapsed = round(time.perf_counter() - t0, 2)
            times.append(elapsed)
            errors.extend(run_errors)
            print(f"Run {i}/{runs}: {elapsed:.2f}s | errors={len(run_errors)}")
            context.close()
        browser.close()

    worst = max(times) if times else 999.0
    avg = sum(times) / len(times) if times else 999.0
    passed = (worst <= max_seconds) and (len(errors) == 0)
    print(f"Summary: avg={avg:.2f}s | worst={worst:.2f}s (limit <= {max_seconds:.0f}s) | errors={len(errors)} | {'PASS' if passed else 'FAIL'}")
    if errors:
        for e in errors[:10]:
            print("  ERROR:", e)
    return 0 if passed else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Playwright Time-to-Wow 5-run cold-browser benchmark")
    parser.add_argument("--url", required=True, help="Full demo URL, e.g. http://127.0.0.1:8000/demo/acme-supply")
    parser.add_argument("--runs", type=int, default=5, help="Number of cold-browser runs (default 5)")
    parser.add_argument("--sample", default="pdf", help="Sample button id: pdf | email | xlsx")
    args = parser.parse_args()
    sys.exit(benchmark(args.url, runs=args.runs, sample_id=args.sample))


if __name__ == "__main__":
    main()
