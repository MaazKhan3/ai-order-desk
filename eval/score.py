"""Automated 10-criteria scorer matching PLAN.md §8b (Hungarian line matching, 0 false greens, ablation)."""

from __future__ import annotations

import math
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from rapidfuzz import fuzz
from scipy.optimize import linear_sum_assignment

from orderdesk.export.export_validators import (
    validate_generic_xlsx,
    validate_order_ready_for_export,
    validate_qbo_csv,
    validate_xero_csv,
)
from orderdesk.export.generic_xlsx import export_generic_xlsx
from orderdesk.export.qbo_csv import export_qbo_csv
from orderdesk.export.xero_csv import export_xero_csv
from orderdesk.extract.schema import LineStatus, ValidatedLine, ValidatedOrder


def _norm_str(s: str | None) -> str:
    if not s:
        return ""
    return re.sub(r"\s+", " ", str(s).strip().lower())


def _norm_dec(v: str | None) -> Decimal | None:
    if v is None or not str(v).strip():
        return None
    try:
        return Decimal(str(v).strip().lstrip("$£€").replace(",", ""))
    except Exception:
        return None


def _dec_eq(a: str | None, b: str | None, tol: Decimal = Decimal("0.01")) -> bool:
    da, db = _norm_dec(a), _norm_dec(b)
    if da is None and db is None:
        return True
    if da is None or db is None:
        return False
    return abs(da - db) <= tol


def _match_lines_hungarian(
    pred_lines: list[ValidatedLine],
    truth_lines: list[dict[str, Any]],
) -> list[tuple[int | None, int | None]]:
    """Pair predicted lines with ground-truth lines via Hungarian matching on description + position."""
    n_pred = len(pred_lines)
    n_truth = len(truth_lines)
    if n_pred == 0 and n_truth == 0:
        return []
    if n_pred == 0:
        return [(None, j) for j in range(n_truth)]
    if n_truth == 0:
        return [(i, None) for i in range(n_pred)]

    cost = np.zeros((n_pred, n_truth), dtype=np.float64)
    for i, pl in enumerate(pred_lines):
        p_txt = _norm_str(f"{pl.customer_part_number or ''} {pl.description or ''}")
        for j, tl in enumerate(truth_lines):
            t_txt = _norm_str(f"{tl.get('customer_part_number') or ''} {tl.get('description') or ''}")
            sim = fuzz.token_set_ratio(p_txt, t_txt) / 100.0
            pos_penalty = abs(i - j) / max(n_pred, n_truth) * 0.15
            cost[i, j] = (1.0 - sim) + pos_penalty

    row_ind, col_ind = linear_sum_assignment(cost)
    pairs: list[tuple[int | None, int | None]] = []
    matched_p = set()
    matched_t = set()
    for r, c in zip(row_ind.tolist(), col_ind.tolist()):
        pairs.append((r, c))
        matched_p.add(r)
        matched_t.add(c)
    for i in range(n_pred):
        if i not in matched_p:
            pairs.append((i, None))
    for j in range(n_truth):
        if j not in matched_t:
            pairs.append((None, j))
    return pairs


def _header_field_matches(field_name: str, pred: str | None, truth: str | None) -> bool:
    if truth is None:
        return pred is None or pred == ""
    if pred is None:
        return False
    if field_name in ("subtotal", "tax", "freight", "total"):
        return _dec_eq(pred, truth)
    if field_name in ("order_date", "requested_ship_date"):
        return _norm_str(pred) == _norm_str(truth)
    if field_name == "ship_to":
        # Ignore trivial comma/period spacing differences in OCR addresses
        p_clean = re.sub(r"[^a-z0-9]+", " ", _norm_str(pred)).strip()
        t_clean = re.sub(r"[^a-z0-9]+", " ", _norm_str(truth)).strip()
        return p_clean == t_clean or fuzz.ratio(p_clean, t_clean) >= 95.0
    if field_name == "po_number":
        return _norm_str(pred) == _norm_str(truth)
    return _norm_str(pred) == _norm_str(truth)


def score_evaluation(
    results: list[tuple[dict[str, Any], ValidatedOrder]],
    total_spend_usd: Decimal,
    hygiene_passed: bool,
    hygiene_notes: str,
    settings_snapshot: dict[str, Any],
    manual_checks_path: Path | None = None,
    cache_disabled: bool = False,
    catalog_skus: set[str] | None = None,
) -> dict[str, Any]:
    """Compute all 10 PLAN.md §8b criteria + diagnostics (false greens, ablation, per-input stats)."""
    header_fields_checked = [
        "po_number", "order_date", "requested_ship_date", "customer_name", "ship_to",
        "subtotal", "tax", "freight", "total",
    ]
    header_correct = 0
    header_total = 0

    line_correct = 0
    line_total = 0

    sku_matchable = 0
    sku_top1_hits = 0
    sku_top3_hits = 0
    sku_exact_accepted = 0

    # Retriever ablation counters
    ablation = {"bm25": [0, 0], "code": [0, 0], "semantic": [0, 0], "exact": [0, 0]}

    false_greens: list[dict[str, Any]] = []
    expected_defects_total = 0
    recalled_defects_total = 0
    missing_defects: list[dict[str, Any]] = []

    latencies: list[float] = []
    per_input: dict[str, dict[str, int]] = {}
    po_summaries: list[dict[str, Any]] = []

    for truth, order in results:
        po_id = truth["po_id"]
        kind = truth["kind"]
        latencies.append(float(order.processing_seconds))
        bucket = per_input.setdefault(kind, {"pos": 0, "hdr_ok": 0, "hdr_tot": 0, "ln_ok": 0, "ln_tot": 0, "fg": 0})
        bucket["pos"] += 1

        # --- Criterion 1: Header accuracy ---
        t_hdr = truth.get("header", {})
        p_hdr = order.header.model_dump()
        po_hdr_mismatches: list[str] = []
        for f in header_fields_checked:
            if t_hdr.get(f) is None:
                continue
            header_total += 1
            bucket["hdr_tot"] += 1
            if _header_field_matches(f, p_hdr.get(f), t_hdr.get(f)):
                header_correct += 1
                bucket["hdr_ok"] += 1
            else:
                po_hdr_mismatches.append(f"{f}: pred={p_hdr.get(f)!r} vs truth={t_hdr.get(f)!r}")

        # --- Header expected defects ---
        raised_header_flags = set(order.header.reason_codes)
        for ef in truth.get("expected_header_flags", []):
            expected_defects_total += 1
            if ef in raised_header_flags:
                recalled_defects_total += 1
            else:
                missing_defects.append({
                    "po_id": po_id,
                    "scope": "header",
                    "expected_flag": ef,
                    "raised_flags": sorted(raised_header_flags),
                })

        # --- Criterion 2, 3, 4: Lines ---
        t_lines = truth.get("lines", [])
        pairs = _match_lines_hungarian(order.lines, t_lines)

        for p_idx, t_idx in pairs:
            if t_idx is None:
                # Extra spurious line predicted
                pl = order.lines[p_idx]  # type: ignore[index]
                if pl.status == LineStatus.GREEN:
                    bucket["fg"] += 1
                    false_greens.append({
                        "po_id": po_id,
                        "line_no": pl.line_no,
                        "reason": "Spurious extra line shown GREEN",
                        "pred": pl.model_dump(),
                        "truth": None,
                    })
                continue

            tl = t_lines[t_idx]
            line_total += 1
            bucket["ln_tot"] += 1

            if p_idx is None:
                # Missed ground truth line
                for ef in tl.get("expected_flags", []):
                    expected_defects_total += 1
                    missing_defects.append({
                        "po_id": po_id,
                        "scope": f"line_{tl['line_no']}",
                        "expected_flag": ef,
                        "raised_flags": ["LINE_MISSING"],
                    })
                continue

            pl = order.lines[p_idx]

            # Criterion 2: exact qty, UoM, unit_price, line_total, and desc token_set_ratio >= 90
            qty_ok = _dec_eq(pl.qty, tl.get("qty"), tol=Decimal("0.001")) or _dec_eq(pl.raw_qty, tl.get("raw_qty"), tol=Decimal("0.001"))
            uom_ok = _norm_str(pl.uom) == _norm_str(tl.get("uom")) or (tl.get("uom") is None)
            # If PO had no price (truth unit_price is None), catalog price backfill is valid!
            price_ok = True if tl.get("unit_price") is None else _dec_eq(pl.unit_price, tl.get("unit_price"))
            total_ok = True if tl.get("line_total") is None else _dec_eq(pl.line_total, tl.get("line_total"))
            desc_sim = fuzz.token_set_ratio(_norm_str(pl.description), _norm_str(tl.get("description")))
            desc_ok = desc_sim >= 90.0

            if qty_ok and uom_ok and price_ok and total_ok and desc_ok:
                line_correct += 1
                bucket["ln_ok"] += 1

            # Criterion 3: SKU match (over all matchable lines with expected_sku != None)
            exp_sku = tl.get("expected_sku")
            if exp_sku is not None:
                sku_matchable += 1
                top1_sku = pl.matched_sku or (pl.suggestions[0].sku if pl.suggestions else None)
                top3_set = {s.sku for s in pl.suggestions[:3]}
                if pl.matched_sku:
                    top3_set.add(pl.matched_sku)

                if top1_sku == exp_sku:
                    sku_top1_hits += 1
                if exp_sku in top3_set:
                    sku_top3_hits += 1
                if pl.matched_sku == exp_sku:
                    sku_exact_accepted += 1

                # Retriever ablation
                for rname in ("exact", "bm25", "code", "semantic"):
                    if rname in pl.retriever_ranks and pl.retriever_ranks[rname] is not None:
                        ablation[rname][1] += 1
                        if pl.retriever_ranks[rname] == exp_sku:
                            ablation[rname][0] += 1

            # Criterion 4b: Expected line defect recall
            raised_line_flags = set(pl.reason_codes)
            for ef in tl.get("expected_flags", []):
                expected_defects_total += 1
                if ef in raised_line_flags or ef in raised_header_flags:
                    recalled_defects_total += 1
                else:
                    missing_defects.append({
                        "po_id": po_id,
                        "scope": f"line_{tl['line_no']}",
                        "expected_flag": ef,
                        "raised_flags": sorted(raised_line_flags),
                    })

            # Criterion 4a: ZERO FALSE GREENS check
            if pl.status == LineStatus.GREEN:
                fg_issues: list[str] = []
                if tl.get("expected_flags"):
                    fg_issues.append(f"Expected flags {tl['expected_flags']} were NOT raised")
                if exp_sku is None:
                    fg_issues.append(f"Expected NO match (None) but auto-accepted {pl.matched_sku}")
                elif pl.matched_sku != exp_sku:
                    fg_issues.append(f"Wrong SKU: pred={pl.matched_sku} vs truth={exp_sku}")
                if not qty_ok:
                    fg_issues.append(f"Wrong qty: pred={pl.qty} vs truth={tl.get('qty')}")
                if not uom_ok:
                    fg_issues.append(f"Wrong UoM: pred={pl.uom} vs truth={tl.get('uom')}")
                if not price_ok:
                    fg_issues.append(f"Wrong unit_price: pred={pl.unit_price} vs truth={tl.get('unit_price')}")
                if not total_ok:
                    fg_issues.append(f"Wrong line_total: pred={pl.line_total} vs truth={tl.get('line_total')}")

                if fg_issues:
                    bucket["fg"] += 1
                    false_greens.append({
                        "po_id": po_id,
                        "line_no": pl.line_no,
                        "issues": fg_issues,
                        "pred": {
                            "sku": pl.matched_sku,
                            "method": pl.match_method.value,
                            "score": pl.match_score,
                            "qty": pl.qty,
                            "uom": pl.uom,
                            "unit_price": pl.unit_price,
                            "line_total": pl.line_total,
                            "desc": pl.description,
                        },
                        "truth": tl,
                    })

        po_summaries.append({
            "po_id": po_id,
            "kind": kind,
            "model_used": order.model_used,
            "ocr_backend": order.ocr_backend,
            "seconds": order.processing_seconds,
            "green": order.green_count,
            "red": order.red_count,
            "header_status": order.header.status.value,
            "header_flags": order.header.reason_codes,
            "header_mismatches": po_hdr_mismatches,
        })

    # Compute metrics
    c1_pct = (header_correct / header_total * 100.0) if header_total else 100.0
    c2_pct = (line_correct / line_total * 100.0) if line_total else 100.0
    c3_top1_pct = (sku_top1_hits / sku_matchable * 100.0) if sku_matchable else 100.0
    c3_top3_pct = (sku_top3_hits / sku_matchable * 100.0) if sku_matchable else 100.0
    c4_false_greens = len(false_greens)
    c4_recall_pct = (recalled_defects_total / expected_defects_total * 100.0) if expected_defects_total else 100.0

    sorted_lat = sorted(latencies)
    p95_idx = min(len(sorted_lat) - 1, max(0, math.ceil(0.95 * len(sorted_lat)) - 1)) if sorted_lat else 0
    c5_p95 = sorted_lat[p95_idx] if sorted_lat else 0.0

    c6_cost_per_po = float(total_spend_usd / Decimal(max(1, len(results))))

    manual_checks: dict[str, Any] = {}
    if manual_checks_path and manual_checks_path.exists():
        manual_checks = yaml.safe_load(manual_checks_path.read_text(encoding="utf-8")) or {}

    def _manual_status(key: str) -> str:
        val = manual_checks.get(key)
        if isinstance(val, dict):
            return str(val.get("status", "PENDING"))
        return str(val or "PENDING")

    # --- Criterion #7 Automated Export Validation (QBO CSV, Xero CSV, Generic XLSX) ---
    export_checked = 0
    export_passed = 0
    export_errors: list[str] = []
    skus_set = catalog_skus or set()
    for truth, order in results:
        if not order.export_enabled:
            continue
        export_checked += 1
        loc = truth.get("demo_locale_override") or "US"
        if loc == "USE_DEMO":
            loc = "US"
        cur = truth.get("header", {}).get("currency") or ("GBP" if loc == "UK" else "USD")

        r0 = validate_order_ready_for_export(order, skus_set)
        qbo_csv = export_qbo_csv(order, locale=loc)
        r1 = validate_qbo_csv(qbo_csv, skus_set, locale=loc)
        xero_csv = export_xero_csv(order, locale=loc, currency=cur)
        r2 = validate_xero_csv(xero_csv, skus_set, locale=loc)
        xlsx_b = export_generic_xlsx(order)
        r3 = validate_generic_xlsx(xlsx_b, skus_set)

        if r0.valid and r1.valid and r2.valid and r3.valid:
            export_passed += 1
        else:
            export_errors.append(f"{truth['po_id']}: {r0.errors + r1.errors + r2.errors + r3.errors}")

    auto_export_ok = (export_checked > 0) and (export_passed == export_checked)
    manual_c7_ok = (
        _manual_status("criterion_7_qbo_sandbox_import") == "PASS"
        and _manual_status("criterion_7_xero_demo_import") == "PASS"
    )
    if auto_export_ok and manual_c7_ok:
        c7_status = "PASS"
        c7_value = f"100% automated ({export_passed}/{export_checked} POs × 3 formats) + sandbox PASS"
    elif auto_export_ok:
        c7_status = "AUTO_PASS_MANUAL_PENDING"
        c7_value = f"Automated PASS ({export_passed}/{export_checked} POs × 3 formats); QBO/Xero sandbox manual check pending"
    else:
        c7_status = "FAIL"
        c7_value = f"Automated FAIL ({export_passed}/{export_checked}): {export_errors[:3]}"

    c8_status = "PASS" if _manual_status("criterion_8_first_time_viewers") == "PASS" else "PENDING_P7"
    c10_status = "PASS" if _manual_status("criterion_10_onboard_reports") == "PASS" else "PENDING_P5"

    criteria = [
        {
            "id": 1,
            "name": "Header accuracy",
            "threshold": ">= 97.0%",
            "value": f"{c1_pct:.2f}% ({header_correct}/{header_total})",
            "status": "PASS" if c1_pct >= 97.0 else "FAIL",
            "phase": "P2-P4",
        },
        {
            "id": 2,
            "name": "Line accuracy",
            "threshold": ">= 95.0%",
            "value": f"{c2_pct:.2f}% ({line_correct}/{line_total})",
            "status": "PASS" if c2_pct >= 95.0 else "FAIL",
            "phase": "P2-P4",
        },
        {
            "id": 3,
            "name": "SKU match (top-1 / top-3)",
            "threshold": ">= 90.0% / >= 98.0%",
            "value": f"{c3_top1_pct:.2f}% / {c3_top3_pct:.2f}% ({sku_top1_hits}/{sku_matchable}, {sku_top3_hits}/{sku_matchable})",
            "status": "PASS" if (c3_top1_pct >= 90.0 and c3_top3_pct >= 98.0) else "FAIL",
            "phase": "P4",
        },
        {
            "id": 4,
            "name": "Zero silent errors (false greens & defect recall)",
            "threshold": "0 false greens AND 100.0% defect recall",
            "value": f"{c4_false_greens} false greens | {c4_recall_pct:.2f}% recall ({recalled_defects_total}/{expected_defects_total})",
            "status": "PASS" if (c4_false_greens == 0 and c4_recall_pct >= 100.0) else "FAIL",
            "phase": "P3-P4",
        },
        {
            "id": 5,
            "name": "Speed (p95)",
            "threshold": "<= 30.0s",
            "value": f"{c5_p95:.2f}s (max {max(latencies) if latencies else 0.0:.2f}s)",
            "status": "PASS" if c5_p95 <= 30.0 else "FAIL",
            "phase": "P2-P4",
        },
        {
            "id": 6,
            "name": "Unit cost per PO",
            "threshold": "<= $0.0200 / PO",
            "value": f"${c6_cost_per_po:.6f} / PO (total ${total_spend_usd:.6f}, cache_disabled={cache_disabled})",
            "status": "PASS" if c6_cost_per_po <= 0.02 else "FAIL",
            "phase": "P0-P2",
        },
        {
            "id": 7,
            "name": "Import file validity (QBO / Xero / XLSX)",
            "threshold": "100% automated + sandbox manual pass",
            "value": c7_value,
            "status": c7_status,
            "phase": "P6-P7",
        },
        {
            "id": 8,
            "name": "Time-to-wow (deployed cold start)",
            "threshold": "<= 60s worst of 5",
            "value": c8_status,
            "status": c8_status,
            "phase": "P7",
        },
        {
            "id": 9,
            "name": "Data hygiene (24h sweep + notice)",
            "threshold": "Pass",
            "value": hygiene_notes,
            "status": "PASS" if hygiene_passed else "FAIL",
            "phase": "P0-P6",
        },
        {
            "id": 10,
            "name": "Personalization onboarding time",
            "threshold": "<= 15 min across 3 public catalogs",
            "value": c10_status,
            "status": c10_status,
            "phase": "P5",
        },
    ]

    p4_core_ids = {1, 2, 3, 4, 5, 6, 9}
    p4_passed = all(c["status"] == "PASS" for c in criteria if c["id"] in p4_core_ids)
    full_stage1_passed = all(c["status"] == "PASS" for c in criteria)

    ablation_summary = {
        k: {
            "hits": v[0],
            "total": v[1],
            "pct": round((v[0] / v[1] * 100.0) if v[1] else 0.0, 2),
        }
        for k, v in ablation.items()
    }

    return {
        "po_count": len(results),
        "criteria": criteria,
        "p4_core_passed": p4_passed,
        "full_stage1_passed": full_stage1_passed,
        "false_greens": false_greens,
        "missing_defects": missing_defects,
        "per_input_type": per_input,
        "retriever_ablation": ablation_summary,
        "thresholds": settings_snapshot,
        "po_summaries": po_summaries,
    }
