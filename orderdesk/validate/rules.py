"""Complete deterministic validation engine uniting §4a–4d guardrails and §5 SKU matching."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any

from orderdesk.config import Settings
from orderdesk.extract.schema import (
    EvidenceField,
    LineStatus,
    MatchMethod,
    RawPOExtraction,
    SourceHighlight,
    ValidatedHeader,
    ValidatedLine,
)
from orderdesk.match.decide import MatchDecision, SkuMatcher
from orderdesk.match.normalize import normalize_description
from orderdesk.validate.dates import parse_po_date
from orderdesk.validate.evidence import verify_evidence_in_source, verify_ocr_numeric_agreement
from orderdesk.validate.money import (
    check_document_totals,
    check_line_math,
    check_price_deviation,
    compute_line_total,
    parse_number,
    parse_price_basis,
)
from orderdesk.validate.reasons import ReasonCode
from orderdesk.validate.uom import resolve_uom

# US 5-digit (or ZIP+4) and UK postcode regexes (PLAN.md §4c)
_US_ZIP_RE = re.compile(r"\b\d{5}(?:-\d{4})?\b")
_UK_POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.IGNORECASE)
_STREET_RE = re.compile(
    r"\b\d{1,6}\s+[A-Za-z0-9.\-]+\b|"
    r"\b(st|street|ave|avenue|rd|road|blvd|boulevard|dr|drive|ln|lane|way|ct|court|"
    r"pkwy|parkway|hwy|highway|suite|ste|unit|bldg|building|ind|industrial|park|close|crescent|plaza)\b",
    re.IGNORECASE,
)

# Vague order reference patterns (PLAN.md §4c)
_VAGUE_RE = re.compile(
    r"\b("
    r"the\s+usual|our\s+usual|my\s+usual|usual\s+order|usual\s+stuff|"
    r"same\s+as\s+last(?:\s+time|\s+month|\s+week|\s+order)?|"
    r"as\s+before|like\s+last\s+time|same\s+as\s+previous|what\s+we\s+(?:always|normally|usually)\s+(?:get|order)"
    r")\b",
    re.IGNORECASE,
)


def _add_reason(reasons: list[str], code: ReasonCode | None) -> None:
    if code is not None and code.value not in reasons:
        reasons.append(code.value)


def check_ship_to_address(ship_to: str | None) -> tuple[ReasonCode | None, str | None]:
    """Validate ship-to address has street, city, and US ZIP or UK postcode.

    Returns (reason_code, detected_country 'US'|'UK'|None).
    """
    if not ship_to or not str(ship_to).strip():
        return ReasonCode.MISSING_SHIP_TO, None

    text = str(ship_to).strip()
    has_uk = bool(_UK_POSTCODE_RE.search(text))
    has_us = bool(_US_ZIP_RE.search(text))
    country = "UK" if has_uk else ("US" if has_us else None)

    has_street = bool(_STREET_RE.search(text))
    # Require at least 2 distinct address segments (comma/newline separated or >= 4 words) to cover city + street
    segments = [seg.strip() for seg in re.split(r"[,\n]+", text) if seg.strip()]
    words = re.findall(r"[A-Za-z]{2,}", text)
    has_city = len(segments) >= 2 or len(words) >= 4

    if not (has_street and has_city and (has_us or has_uk)):
        return ReasonCode.INCOMPLETE_SHIP_TO, country
    return None, country


def is_vague_reference(text: str | None) -> bool:
    if not text:
        return False
    return bool(_VAGUE_RE.search(str(text)))


def _detect_doc_number_locale(raw: RawPOExtraction, source_text: str) -> str | None:
    """Detect European decimal format if EUR currency or unmistakable EU money formatting appears."""
    if raw.currency.value and raw.currency.value.strip().upper() == "EUR":
        return "EU"
    if "€" in source_text or re.search(r"\d+\.\d{3},\d{2}", source_text):
        return "EU"
    return None


def validate_extraction(
    raw: RawPOExtraction,
    source_text: str,
    demo_slug: str,
    settings: Settings,
    matcher: SkuMatcher,
    catalog_items: list[dict[str, Any]],
    demo_locale: str | None = "US",
    ocr_tokens: list[str] | None = None,
    seen_po_numbers: set[str] | None = None,
    reference_date: date | None = None,
    highlight_resolver: Any | None = None,
) -> tuple[ValidatedHeader, list[ValidatedLine]]:
    """Run all deterministic validation rules (PLAN.md §4a–4d) and SKU matching (§5).

    Pure orchestration except DB/index reads inside `matcher`. Never trusts LLM self-confidence
    to turn a line GREEN; green is earned strictly by passing every guardrail.
    """
    catalog_by_sku = {item["sku"]: item for item in catalog_items}
    ref_date = reference_date or date.today()
    num_locale = _detect_doc_number_locale(raw, source_text)

    header_reasons: list[str] = []
    header_highlights: dict[str, SourceHighlight] = {}

    def _check_header_field(name: str, field: EvidenceField, numeric: bool = False) -> str | None:
        val = field.value.strip() if field.value and str(field.value).strip() else None
        if val is None:
            return None
        ev_err = verify_evidence_in_source(val, field.evidence, source_text)
        _add_reason(header_reasons, ev_err)
        if numeric and ocr_tokens is not None:
            ocr_err = verify_ocr_numeric_agreement(val, ocr_tokens)
            _add_reason(header_reasons, ocr_err)
        if highlight_resolver and field.evidence:
            hl = highlight_resolver(field.evidence)
            if hl is not None:
                header_highlights[name] = hl
        return val

    po_number = _check_header_field("po_number", raw.po_number)
    order_date_raw = _check_header_field("order_date", raw.order_date)
    req_date_raw = _check_header_field("requested_ship_date", raw.requested_ship_date)
    customer_name = _check_header_field("customer_name", raw.customer_name)
    bill_to = _check_header_field("bill_to", raw.bill_to)
    ship_to = _check_header_field("ship_to", raw.ship_to)
    ship_via = _check_header_field("ship_via", raw.ship_via)
    notes = _check_header_field("notes", raw.notes)
    subtotal_raw = _check_header_field("subtotal", raw.subtotal, numeric=True)
    tax_raw = _check_header_field("tax", raw.tax, numeric=True)
    freight_raw = _check_header_field("freight", raw.freight, numeric=True)
    total_raw = _check_header_field("total", raw.total, numeric=True)
    currency = _check_header_field("currency", raw.currency)

    # Required PO number & duplicate PO check
    if not po_number:
        _add_reason(header_reasons, ReasonCode.MISSING_PO_NUMBER)
    elif seen_po_numbers and po_number.strip().upper() in {p.strip().upper() for p in seen_po_numbers}:
        _add_reason(header_reasons, ReasonCode.DUPLICATE_PO)

    # Ship-to validation & country hint for date locale conflict detection
    ship_to_err, ship_country = check_ship_to_address(ship_to)
    _add_reason(header_reasons, ship_to_err)

    # Effective date locale:
    # - If demo_locale is None -> unset (ambiguous numeric dates flag AMBIGUOUS_DATE)
    # - If ship_to country contradicts demo_locale (e.g. UK ship-to on US demo) -> unset -> flags AMBIGUOUS_DATE
    effective_date_locale: str | None = demo_locale
    if demo_locale and ship_country and ship_country != demo_locale.upper():
        effective_date_locale = None

    parsed_order_date = parse_po_date(
        order_date_raw,
        locale=effective_date_locale,
        is_requested_ship_date=False,
        reference_date=ref_date,
        max_future_days=settings.max_future_ship_days,
    )
    parsed_req_date = parse_po_date(
        req_date_raw,
        locale=effective_date_locale,
        is_requested_ship_date=True,
        reference_date=ref_date,
        max_future_days=settings.max_future_ship_days,
    )

    _add_reason(header_reasons, parsed_order_date.reason)
    _add_reason(header_reasons, parsed_req_date.reason)
    if (
        order_date_raw is None
        and req_date_raw is None
        and parsed_order_date.reason is None
        and parsed_req_date.reason is None
    ):
        _add_reason(header_reasons, ReasonCode.MISSING_DATE)

    # Parse header money fields
    subtotal_p = parse_number(subtotal_raw, locale_hint=num_locale)
    tax_p = parse_number(tax_raw, locale_hint=num_locale)
    freight_p = parse_number(freight_raw, locale_hint=num_locale)
    total_p = parse_number(total_raw, locale_hint=num_locale)
    for p in (subtotal_p, tax_p, freight_p, total_p):
        _add_reason(header_reasons, p.reason)

    # --- LINE-LEVEL VALIDATION & SKU MATCHING ---
    validated_lines: list[ValidatedLine] = []
    # Keep track for document reconciliation & duplicate line detection
    priced_line_totals: list[Decimal] = []
    unreconciled_line_indices: list[int] = []
    seen_line_keys: dict[tuple[str, str], int] = {}

    for idx, raw_line in enumerate(raw.lines, start=1):
        line_no = raw_line.line_no if raw_line.line_no is not None else idx
        line_reasons: list[str] = []
        line_highlights: dict[str, SourceHighlight] = {}
        raw_evidence: dict[str, str | None] = {}

        def _check_line_field(fname: str, field: EvidenceField, numeric: bool = False) -> str | None:
            raw_evidence[fname] = field.evidence
            val = field.value.strip() if field.value and str(field.value).strip() else None
            if val is None:
                return None
            ev_err = verify_evidence_in_source(val, field.evidence, source_text)
            _add_reason(line_reasons, ev_err)
            if numeric and ocr_tokens is not None:
                ocr_err = verify_ocr_numeric_agreement(val, ocr_tokens)
                _add_reason(line_reasons, ocr_err)
            if highlight_resolver and field.evidence:
                hl = highlight_resolver(field.evidence)
                if hl is not None:
                    line_highlights[fname] = hl
            return val

        cust_part = _check_line_field("customer_part_number", raw_line.customer_part_number)
        desc = _check_line_field("description", raw_line.description)
        qty_raw = _check_line_field("qty", raw_line.qty, numeric=True)
        uom_raw = _check_line_field("uom", raw_line.uom)
        price_raw = _check_line_field("unit_price", raw_line.unit_price, numeric=True)
        basis_raw = _check_line_field("price_basis", raw_line.price_basis)
        line_total_raw = _check_line_field("line_total", raw_line.line_total, numeric=True)

        # LLM self-reported low confidence can ONLY push to RED
        if raw_line.llm_low_confidence:
            _add_reason(line_reasons, ReasonCode.LLM_LOW_CONFIDENCE)

        # Required item & qty checks
        if not cust_part and not desc:
            _add_reason(line_reasons, ReasonCode.MISSING_ITEM)
        if not qty_raw:
            _add_reason(line_reasons, ReasonCode.MISSING_QTY)

        # Vague reference check ("the usual", "same as last time", etc.)
        vague = is_vague_reference(desc) or is_vague_reference(cust_part)
        if vague:
            _add_reason(line_reasons, ReasonCode.VAGUE_REFERENCE)

        # Parse numeric fields with Decimal
        qty_p = parse_number(qty_raw, locale_hint=num_locale)
        price_p = parse_number(price_raw, locale_hint=num_locale)
        total_line_p = parse_number(line_total_raw, locale_hint=num_locale)
        price_basis = parse_price_basis(basis_raw)

        for p in (qty_p, price_p, total_line_p):
            _add_reason(line_reasons, p.reason)

        if qty_p.value is not None and qty_p.value <= Decimal("0"):
            _add_reason(line_reasons, ReasonCode.QTY_NOT_POSITIVE)

        # --- Tier 1–4 SKU Matching ---
        if vague or (not cust_part and not desc):
            match_dec = MatchDecision(
                reason_codes=[] if vague else [ReasonCode.SKU_UNMATCHED],
            )
        else:
            match_dec = matcher.match_line(
                demo_slug=demo_slug,
                customer_part_number=cust_part,
                description=desc,
                customer_id=customer_name,
                catalog_items=catalog_items,
                catalog_by_sku=catalog_by_sku,
            )
        for rc in match_dec.reason_codes:
            _add_reason(line_reasons, rc)

        # --- UoM Normalization & Conversion ---
        uom_res = resolve_uom(uom_raw, qty_p.value, match_dec.matched_item)
        _add_reason(line_reasons, uom_res.reason)

        final_qty = uom_res.final_qty if uom_res.final_qty is not None else qty_p.value
        final_uom = uom_res.final_uom

        # --- Money, Line Math, and Price vs Catalog ---
        price_source = "none"
        final_unit_price = price_p.value
        final_line_total = total_line_p.value

        if price_p.value is None and total_line_p.value is None:
            # No price on PO (common in email orders): use catalog price with badge, NOT an error!
            if match_dec.matched_item and match_dec.matched_item.get("price") is not None:
                cat_price = Decimal(str(match_dec.matched_item["price"]))
                final_unit_price = cat_price
                price_source = "catalog"
                if final_qty is not None and final_qty > 0:
                    final_line_total = compute_line_total(final_qty, cat_price, price_basis=1)
        elif price_p.value is not None:
            price_source = "po"
            if total_line_p.value is not None:
                priced_line_totals.append(total_line_p.value)
                if qty_p.value is not None and qty_p.value > 0:
                    if not check_line_math(
                        qty=qty_p.value,
                        unit_price=price_p.value,
                        line_total=total_line_p.value,
                        price_basis=price_basis,
                        tolerance=settings.math_tolerance_usd,
                    ):
                        _add_reason(line_reasons, ReasonCode.MATH_MISMATCH)
            else:
                # Line total missing while PO unit price is present -> must reconcile via subtotal
                if qty_p.value is not None and qty_p.value > 0:
                    computed = compute_line_total(qty_p.value, price_p.value, price_basis=price_basis)
                    final_line_total = computed
                    priced_line_totals.append(computed)
                unreconciled_line_indices.append(len(validated_lines))

            # Price vs catalog (>10% deviation flags PRICE_DEVIATION)
            if match_dec.matched_item and match_dec.matched_item.get("price") is not None:
                cat_price = Decimal(str(match_dec.matched_item["price"]))
                # Adjust PO price to catalog UoM if a unit conversion happened (e.g. EA -> CS)
                eff_po_price = price_p.value / Decimal(price_basis)
                if (
                    qty_p.value is not None
                    and final_qty is not None
                    and final_qty > 0
                    and qty_p.value != final_qty
                ):
                    eff_po_price = eff_po_price * (qty_p.value / final_qty)
                if check_price_deviation(eff_po_price, cat_price, settings.price_deviation_pct):
                    _add_reason(line_reasons, ReasonCode.PRICE_DEVIATION)
        elif total_line_p.value is not None:
            # Line total without unit price
            price_source = "po"
            priced_line_totals.append(total_line_p.value)
            unreconciled_line_indices.append(len(validated_lines))

        # --- Duplicate line check (same SKU/item + same qty within one PO) ---
        dup_item_key = match_dec.matched_sku or normalize_description(desc or cust_part or "")
        dup_qty_key = str(final_qty.normalize()) if final_qty is not None else ""
        if dup_item_key and dup_qty_key:
            key = (dup_item_key, dup_qty_key)
            if key in seen_line_keys:
                _add_reason(line_reasons, ReasonCode.DUPLICATE_LINE)
            else:
                seen_line_keys[key] = len(validated_lines)

        v_line = ValidatedLine(
            line_no=line_no,
            customer_part_number=cust_part,
            description=desc,
            qty=str(final_qty.normalize()) if final_qty is not None else None,
            raw_qty=str(qty_p.value.normalize()) if qty_p.value is not None else None,
            uom=final_uom,
            raw_uom=uom_raw,
            uom_conversion_note=uom_res.conversion_note,
            unit_price=f"{final_unit_price:.2f}" if final_unit_price is not None else None,
            price_source=price_source,
            price_basis=price_basis,
            line_total=f"{final_line_total:.2f}" if final_line_total is not None else None,
            matched_sku=match_dec.matched_sku,
            matched_description=match_dec.matched_item.get("description") if match_dec.matched_item else None,
            match_method=match_dec.method,
            match_score=match_dec.score,
            status=LineStatus.RED,  # Computed after doc-level reconciliation below
            reason_codes=line_reasons,
            suggestions=match_dec.suggestions,
            highlights=line_highlights,
            raw_evidence=raw_evidence,
            retriever_ranks=match_dec.retriever_top1,
        )
        validated_lines.append(v_line)

    # --- Document-level math reconciliation ---
    doc_math_ok = True
    if priced_line_totals and (subtotal_p.value is not None or total_p.value is not None):
        doc_math_ok = check_document_totals(
            line_totals=priced_line_totals,
            subtotal=subtotal_p.value,
            tax=tax_p.value,
            freight=freight_p.value,
            total=total_p.value,
            per_line_tolerance=settings.math_tolerance_usd,
        )
        if not doc_math_ok:
            _add_reason(header_reasons, ReasonCode.DOC_TOTAL_MISMATCH)

    # Reconcile lines with missing line_total:
    # PLAN.md §4b: "If line_total is missing, the line can only be green if the PO's subtotal reconciles all lines"
    for line_idx in unreconciled_line_indices:
        line = validated_lines[line_idx]
        if subtotal_p.value is None or not doc_math_ok:
            _add_reason(line.reason_codes, ReasonCode.UNRECONCILED)
            if not doc_math_ok:
                _add_reason(line.reason_codes, ReasonCode.DOC_TOTAL_MISMATCH)

    # --- Final GREEN / RED statuses ---
    for line in validated_lines:
        if (
            len(line.reason_codes) == 0
            and line.matched_sku is not None
            and line.match_method != MatchMethod.UNMATCHED
        ):
            line.status = LineStatus.GREEN
        else:
            line.status = LineStatus.RED

    header = ValidatedHeader(
        po_number=po_number,
        order_date=parsed_order_date.iso_date,
        requested_ship_date=parsed_req_date.iso_date,
        customer_name=customer_name,
        bill_to=bill_to,
        ship_to=ship_to,
        ship_via=ship_via,
        notes=notes,
        subtotal=f"{subtotal_p.value:.2f}" if subtotal_p.value is not None else None,
        tax=f"{tax_p.value:.2f}" if tax_p.value is not None else None,
        freight=f"{freight_p.value:.2f}" if freight_p.value is not None else None,
        total=f"{total_p.value:.2f}" if total_p.value is not None else None,
        currency=currency,
        status=LineStatus.GREEN if len(header_reasons) == 0 else LineStatus.RED,
        reason_codes=header_reasons,
        highlights=header_highlights,
    )

    return header, validated_lines
