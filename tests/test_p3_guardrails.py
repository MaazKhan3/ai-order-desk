"""Unit tests for Phase P3: every deterministic guardrail rule (PLAN.md §4a–4d)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from eval.catalogs import build_eval_catalog
from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.extract.schema import EvidenceField, LineStatus, RawLineItem, RawPOExtraction
from orderdesk.match.decide import SkuMatcher
from orderdesk.validate.dates import parse_po_date
from orderdesk.validate.evidence import verify_evidence_in_source, verify_ocr_numeric_agreement
from orderdesk.validate.money import (
    check_document_totals,
    check_line_math,
    check_price_deviation,
    parse_number,
    parse_price_basis,
)
from orderdesk.validate.reasons import ReasonCode
from orderdesk.validate.rules import check_ship_to_address, is_vague_reference, validate_extraction
from orderdesk.validate.uom import resolve_uom


def _setup_matcher(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path / "data", enable_semantic_embeddings=False)
    db = Database(cfg.db_path)
    catalog, _ = build_eval_catalog()
    db.upsert_demo("test", "Test Dist", locale="US", currency="USD")
    db.replace_catalog("test", catalog)
    return cfg, db, SkuMatcher(db, cfg), db.get_catalog_items("test")


# --- 4a. Evidence & OCR dual-read ---

def test_evidence_verification_catches_hallucination() -> None:
    src = "PO #: PO-1001\nQty: 24 CS  Unit Price: $68.50  Total: $1,644.00"
    assert verify_evidence_in_source("24", "Qty: 24 CS", src) is None
    assert verify_evidence_in_source("1644.00", "$1,644.00", src) is None
    # Hallucinated snippet not in source
    assert verify_evidence_in_source("99", "Qty: 99 CS", src) == ReasonCode.UNVERIFIED_VALUE
    # Value not inside its own snippet
    assert verify_evidence_in_source("99", "Qty: 24 CS", src) == ReasonCode.UNVERIFIED_VALUE
    # Missing evidence for non-null value
    assert verify_evidence_in_source("24", None, src) == ReasonCode.UNVERIFIED_VALUE
    # Canonical currency symbol <-> ISO code equivalence
    assert verify_evidence_in_source("USD", "$", src) is None
    assert verify_evidence_in_source("GBP", "£", "Total £99.00") is None
    assert verify_evidence_in_source("EUR", "€", "Total €99,00") is None


def test_ocr_dual_read_flags_disagreement() -> None:
    tokens = ["PO-1001", "24", "CS", "$68.50", "$1,644.00"]
    assert verify_ocr_numeric_agreement("24", tokens) is None
    assert verify_ocr_numeric_agreement("1644.00", tokens) is None
    # LLM hallucinated 25 instead of OCR's 24 -> OCR_DISAGREE!
    assert verify_ocr_numeric_agreement("25", tokens) == ReasonCode.OCR_DISAGREE


# --- 4b. Decimal Money & Math ---

def test_parse_number_formats_and_ambiguous() -> None:
    assert parse_number("$1,234.50").value == Decimal("1234.50")
    assert parse_number("1.234,50").value == Decimal("1234.50")
    assert parse_number("(12.00)").value == Decimal("-12.00")
    assert parse_number("€54,00", locale_hint="EU").value == Decimal("54.00")
    assert parse_number("12.34.56").reason == ReasonCode.AMBIGUOUS_NUMBER
    assert parse_number("1.250", locale_hint="EU").reason == ReasonCode.AMBIGUOUS_NUMBER


def test_line_math_price_basis_and_doc_totals() -> None:
    assert check_line_math(Decimal("4"), Decimal("68.50"), Decimal("274.00")) is True
    assert check_line_math(Decimal("4"), Decimal("68.50"), Decimal("274.01")) is True   # ±$0.01 tol
    assert check_line_math(Decimal("4"), Decimal("68.50"), Decimal("275.00")) is False  # broken!
    # Price basis C (per 100) and M (per 1000)
    assert parse_price_basis("C") == 100
    assert parse_price_basis("per 1000") == 1000
    assert check_line_math(Decimal("500"), Decimal("12.00"), Decimal("60.00"), price_basis=100) is True
    assert check_line_math(Decimal("2000"), Decimal("15.00"), Decimal("30.00"), price_basis=1000) is True
    # Price deviation >10%
    assert check_price_deviation(Decimal("62.00"), Decimal("68.50")) is False  # ~9.5%
    assert check_price_deviation(Decimal("60.00"), Decimal("68.50")) is True   # ~12.4%
    # Document totals
    assert check_document_totals([Decimal("100.00"), Decimal("50.00")], Decimal("150.00"), Decimal("12.00"), Decimal("8.00"), Decimal("170.00")) is True
    assert check_document_totals([Decimal("100.00"), Decimal("50.00")], Decimal("160.00"), None, None, Decimal("160.00")) is False


# --- 4c. Dates, Ship-To, Vague References ---

def test_date_parsing_ambiguity_and_range() -> None:
    ref = date(2026, 12, 12)
    # Unambiguous ISO & named month
    assert parse_po_date("2026-12-20", locale=None, reference_date=ref).iso_date == "2026-12-20"
    assert parse_po_date("Dec 20, 2026", locale=None, reference_date=ref).iso_date == "2026-12-20"
    assert parse_po_date("15/04/2027", locale=None, reference_date=ref).iso_date == "2027-04-15"
    # Ambiguous slash date with unset locale -> AMBIGUOUS_DATE
    amb = parse_po_date("03/04/2027", locale=None, reference_date=ref)
    assert amb.reason == ReasonCode.AMBIGUOUS_DATE
    # Same date WITH explicit US vs UK locale resolves cleanly
    assert parse_po_date("03/04/2027", locale="US", reference_date=ref).iso_date == "2027-03-04"
    assert parse_po_date("03/04/2027", locale="UK", reference_date=ref).iso_date == "2027-04-03"
    # Requested ship date in past or >365 days out -> DATE_OUT_OF_RANGE
    assert parse_po_date("2026-11-01", locale="US", is_requested_ship_date=True, reference_date=ref).reason == ReasonCode.DATE_OUT_OF_RANGE
    assert parse_po_date("2028-02-01", locale="US", is_requested_ship_date=True, reference_date=ref).reason == ReasonCode.DATE_OUT_OF_RANGE


def test_ship_to_and_vague_references() -> None:
    assert check_ship_to_address(None)[0] == ReasonCode.MISSING_SHIP_TO
    assert check_ship_to_address("Back Dock")[0] == ReasonCode.INCOMPLETE_SHIP_TO
    assert check_ship_to_address("420 Industrial Pkwy, Columbus, OH 43228") == (None, "US")
    assert check_ship_to_address("14 Docklands Road, London, E14 5AB") == (None, "UK")

    assert is_vague_reference("send 2 cs of the usual") is True
    assert is_vague_reference("same as last time") is True
    assert is_vague_reference("Blue Nitrile Exam Gloves Large") is False


# --- 4d. UoM Normalization & Conversions ---

def test_uom_aliases_ambiguous_conversion_and_fractional() -> None:
    sku_cs12 = {"uom": "CS", "pack_qty": 12, "sellable_uoms": ["CS"], "conversions": {"EA": {"to": "CS", "divide_by": 12}}}

    # Alias normalization
    res_alias = resolve_uom("CARTONS", Decimal("3"), sku_cs12)
    assert res_alias.reason is None and res_alias.final_uom == "CS" and res_alias.final_qty == Decimal("3")

    # Clean exact conversion: 24 EA -> 2 CS
    res_conv = resolve_uom("PCS", Decimal("24"), sku_cs12)
    assert res_conv.reason is None and res_conv.final_uom == "CS" and res_conv.final_qty == Decimal("2")
    assert res_conv.conversion_note == "24 EA -> 2 CS"

    # Fractional conversion: 30 EA -> 2.5 CS -> UOM_FRACTIONAL!
    res_frac = resolve_uom("EA", Decimal("30"), sku_cs12)
    assert res_frac.reason == ReasonCode.UOM_FRACTIONAL

    # Ambiguous M and C -> UOM_AMBIGUOUS
    assert resolve_uom("M", Decimal("10"), sku_cs12).reason == ReasonCode.UOM_AMBIGUOUS
    assert resolve_uom("C", Decimal("10"), sku_cs12).reason == ReasonCode.UOM_AMBIGUOUS

    # Not sellable & unknown
    assert resolve_uom("RL", Decimal("2"), sku_cs12).reason == ReasonCode.UOM_NOT_SELLABLE
    assert resolve_uom("ZORG", Decimal("2"), sku_cs12).reason == ReasonCode.UOM_UNKNOWN


# --- Full Rule Engine Integration ---

def test_rules_llm_low_confidence_forces_red_and_unreconciled_logic(tmp_path: Path) -> None:
    cfg, db, matcher, catalog = _setup_matcher(tmp_path)
    src = (
        "PO-500 2026-12-12 2026-12-20 100 Main St, Dallas, TX 75247 "
        "GLV-NIT-BLU-L 2 CS $68.50 $137.00 "
        "PKG-WRP-18-80 4 RL $14.50 "
        "Subtotal $195.00"
    )
    raw = RawPOExtraction(
        po_number=EvidenceField(value="PO-500", evidence="PO-500"),
        order_date=EvidenceField(value="2026-12-12", evidence="2026-12-12"),
        requested_ship_date=EvidenceField(value="2026-12-20", evidence="2026-12-20"),
        ship_to=EvidenceField(value="100 Main St, Dallas, TX 75247", evidence="100 Main St, Dallas, TX 75247"),
        subtotal=EvidenceField(value="195.00", evidence="$195.00"),
        lines=[
            # Clean line EXCEPT llm_low_confidence=True -> MUST be RED!
            RawLineItem(
                line_no=1,
                customer_part_number=EvidenceField(value="GLV-NIT-BLU-L", evidence="GLV-NIT-BLU-L"),
                qty=EvidenceField(value="2", evidence="2"),
                uom=EvidenceField(value="CS", evidence="CS"),
                unit_price=EvidenceField(value="68.50", evidence="$68.50"),
                line_total=EvidenceField(value="137.00", evidence="$137.00"),
                llm_low_confidence=True,
            ),
            # Missing line_total BUT subtotal ($195.00 == $137.00 + 4*$14.50) reconciles it -> GREEN!
            RawLineItem(
                line_no=2,
                customer_part_number=EvidenceField(value="PKG-WRP-18-80", evidence="PKG-WRP-18-80"),
                qty=EvidenceField(value="4", evidence="4"),
                uom=EvidenceField(value="RL", evidence="RL"),
                unit_price=EvidenceField(value="14.50", evidence="$14.50"),
            ),
        ],
    )

    header, lines = validate_extraction(
        raw=raw,
        source_text=src,
        demo_slug="test",
        settings=cfg,
        matcher=matcher,
        catalog_items=catalog,
        reference_date=date(2026, 12, 12),
    )
    assert header.status == LineStatus.GREEN
    assert lines[0].status == LineStatus.RED
    assert ReasonCode.LLM_LOW_CONFIDENCE.value in lines[0].reason_codes
    # Line 2 reconciled via subtotal -> GREEN
    assert lines[1].status == LineStatus.GREEN

    # Now remove subtotal -> line 2 becomes UNRECONCILED (RED)!
    raw_no_sub = raw.model_copy(deep=True)
    raw_no_sub.subtotal = EvidenceField()
    _, lines2 = validate_extraction(
        raw=raw_no_sub,
        source_text=src,
        demo_slug="test",
        settings=cfg,
        matcher=matcher,
        catalog_items=catalog,
        reference_date=date(2026, 12, 12),
    )
    assert lines2[1].status == LineStatus.RED
    assert ReasonCode.UNRECONCILED.value in lines2[1].reason_codes
