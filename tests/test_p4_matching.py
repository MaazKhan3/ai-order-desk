"""Unit tests for Phase P4: 4-tier SKU matching, attribute gate, near-miss blocking, kill switch."""

from __future__ import annotations

from pathlib import Path

from eval.catalogs import build_eval_catalog
from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.extract.schema import MatchMethod
from orderdesk.match.attributes import compare_attributes, extract_attributes
from orderdesk.match.decide import SkuMatcher
from orderdesk.match.normalize import normalize_code, validate_gtin
from orderdesk.match.semantic import SemanticIndex
from orderdesk.validate.reasons import ReasonCode


def _setup_p4(tmp_path: Path, enable_semantic: bool = True, fuzzy_auto_accept: bool = True):
    cfg = Settings(
        data_dir=tmp_path / "data",
        enable_semantic_embeddings=enable_semantic,
        fuzzy_auto_accept=fuzzy_auto_accept,
    )
    db = Database(cfg.db_path)
    catalog, xrefs = build_eval_catalog()
    db.upsert_demo("p4", "P4 Dist", locale="US", currency="USD")
    db.replace_catalog("p4", catalog)
    for xr in xrefs:
        db.upsert_xref("p4", xr["customer_id"], normalize_code(xr["customer_part_raw"]), xr["customer_part_raw"], xr["sku"])

    sem_index = SemanticIndex(demos_dir=cfg.demos_dir, model_name=cfg.embedding_model)
    if enable_semantic:
        sem_index.build_index("p4", db.get_catalog_items("p4"))

    return cfg, db, SkuMatcher(db, cfg, semantic_index=sem_index)


def test_normalize_code_and_gtin_validation() -> None:
    assert normalize_code("00-ABC.1001 ") == "ABC1001"
    assert normalize_code("0000") == "0"
    assert validate_gtin("810045100039") is False  # bad check digit
    # Check real generated GTIN from catalog
    catalog, _ = build_eval_catalog()
    for item in catalog:
        assert validate_gtin(item["gtin"]) is True


def test_attribute_extraction_and_unit_conversions() -> None:
    a1 = extract_attributes('Clear Hand Stretch Wrap 18" x 1500\' 80 gauge 4/cs')
    a2 = extract_attributes("Clear Hand Stretch Wrap 457mm 0.8 mil case of 4")
    assert a1["color"] == "clear"
    assert a1["dim_in"] == 18.0
    assert a2["dim_in"] == 17.99  # 457mm / 25.4
    assert a1["thickness_mil"] == 0.8
    assert a2["thickness_mil"] == 0.8
    assert a1["pack_count"] == 4
    assert a2["pack_count"] == 4

    comp = compare_attributes(a1, a2)
    assert len(comp.conflicts) == 0
    assert len(comp.matched) >= 4

    # Size conflict L vs XL
    g_po = extract_attributes("blue nitrile exam gloves XL 4 mil")
    g_cat = extract_attributes("Blue Nitrile Exam Gloves Large 4 mil")
    comp_bad = compare_attributes(g_po, g_cat)
    assert any("size" in c for c in comp_bad.conflicts)


def test_tier1_exact_priority_order(tmp_path: Path) -> None:
    _, _, matcher = _setup_p4(tmp_path, enable_semantic=False)

    # 1. Customer cross-ref
    d_xref = matcher.match_line("p4", "MWL-9001", "some gloves", customer_id="Midwest Logistics LLC")
    assert d_xref.method == MatchMethod.EXACT_XREF
    assert d_xref.matched_sku == "GLV-NIT-BLU-L"

    # 2. Own SKU (with formatting differences & leading zeros)
    d_sku = matcher.match_line("p4", "glv nit blu m", "gloves")
    assert d_sku.method == MatchMethod.EXACT_ID
    assert d_sku.matched_sku == "GLV-NIT-BLU-M"

    # 3. MPN
    d_mpn = matcher.match_line("p4", "SF-WAT3450", "kraft tape")
    assert d_mpn.method == MatchMethod.EXACT_ID
    assert d_mpn.matched_sku == "PKG-TAPE-3-KRF"

    # 4. GTIN (valid check digit)
    catalog, _ = build_eval_catalog()
    gtin = next(it["gtin"] for it in catalog if it["sku"] == "PKG-BUB-12-316")
    d_gtin = matcher.match_line("p4", gtin, "bubble wrap")
    assert d_gtin.method == MatchMethod.EXACT_ID
    assert d_gtin.matched_sku == "PKG-BUB-12-316"


def test_near_miss_code_never_auto_accepts(tmp_path: Path) -> None:
    _, _, matcher = _setup_p4(tmp_path, enable_semantic=False)
    # Real SKU is MRO-BLT-1420-1; PO mistyped MRO-BLT-1420-2 -> MUST flag SKU_CODE_NEAR_MISS!
    d = matcher.match_line("p4", "MRO-BLT-1420-2", "Stainless Steel Hex Head Bolt 1/4-20 x 1in 100/Box")
    assert d.matched_sku is None
    assert d.method == MatchMethod.UNMATCHED
    assert ReasonCode.SKU_CODE_NEAR_MISS in d.reason_codes
    assert len(d.suggestions) >= 1
    assert d.suggestions[0].sku == "MRO-BLT-1420-1"


def test_tier2_to_tier4_hybrid_semantic_and_kill_switch(tmp_path: Path) -> None:
    _, _, matcher = _setup_p4(tmp_path, enable_semantic=True, fuzzy_auto_accept=True)

    # Unambiguous shorthand with size -> FUZZY_STRICT green!
    d_ok = matcher.match_line("p4", None, "blue nitrile exam gloves large 4 mil")
    assert d_ok.method == MatchMethod.FUZZY_STRICT
    assert d_ok.matched_sku == "GLV-NIT-BLU-L"
    assert d_ok.reason_codes == []

    # Conflicting size XL (not in catalog) -> SKU_ATTR_CONFLICT, RED with top-3 suggestions!
    d_conflict = matcher.match_line("p4", None, "blue nitrile exam gloves XL 4 mil")
    assert d_conflict.matched_sku is None
    assert ReasonCode.SKU_ATTR_CONFLICT in d_conflict.reason_codes
    assert len(d_conflict.suggestions) == 3

    # Ambiguous shorthand missing size (S/M/L tie) -> low margin -> RED with top-3 suggestions!
    d_amb = matcher.match_line("p4", None, "blue nitrile exam gloves 4 mil")
    assert d_amb.matched_sku is None
    assert ReasonCode.SKU_UNMATCHED in d_amb.reason_codes
    assert len(d_amb.suggestions) == 3

    # Kill switch FUZZY_AUTO_ACCEPT=False -> same clean shorthand becomes RED!
    _, _, matcher_off = _setup_p4(tmp_path / "off", enable_semantic=True, fuzzy_auto_accept=False)
    d_off = matcher_off.match_line("p4", None, "blue nitrile exam gloves large 4 mil")
    assert d_off.matched_sku is None
    assert d_off.method == MatchMethod.UNMATCHED
    assert ReasonCode.SKU_UNMATCHED in d_off.reason_codes
    assert d_off.suggestions[0].sku == "GLV-NIT-BLU-L"
