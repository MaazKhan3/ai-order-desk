"""Canonical deterministic reason codes and human-readable explanations."""

from __future__ import annotations

from enum import Enum


class ReasonCode(str, Enum):
    # 4a. Evidence verification (anti-hallucination)
    UNVERIFIED_VALUE = "UNVERIFIED_VALUE"
    OCR_DISAGREE = "OCR_DISAGREE"
    LLM_LOW_CONFIDENCE = "LLM_LOW_CONFIDENCE"

    # 4b. Money & math reconciliation
    MATH_MISMATCH = "MATH_MISMATCH"
    UNRECONCILED = "UNRECONCILED"
    DOC_TOTAL_MISMATCH = "DOC_TOTAL_MISMATCH"
    PRICE_DEVIATION = "PRICE_DEVIATION"
    AMBIGUOUS_NUMBER = "AMBIGUOUS_NUMBER"
    QTY_NOT_POSITIVE = "QTY_NOT_POSITIVE"

    # 4c. Required fields, dates, duplicates, vague references
    MISSING_PO_NUMBER = "MISSING_PO_NUMBER"
    MISSING_SHIP_TO = "MISSING_SHIP_TO"
    INCOMPLETE_SHIP_TO = "INCOMPLETE_SHIP_TO"
    MISSING_DATE = "MISSING_DATE"
    AMBIGUOUS_DATE = "AMBIGUOUS_DATE"
    DATE_OUT_OF_RANGE = "DATE_OUT_OF_RANGE"
    MISSING_QTY = "MISSING_QTY"
    MISSING_ITEM = "MISSING_ITEM"
    VAGUE_REFERENCE = "VAGUE_REFERENCE"
    DUPLICATE_LINE = "DUPLICATE_LINE"
    DUPLICATE_PO = "DUPLICATE_PO"

    # 4d. UoM normalization
    UOM_AMBIGUOUS = "UOM_AMBIGUOUS"
    UOM_NOT_SELLABLE = "UOM_NOT_SELLABLE"
    UOM_FRACTIONAL = "UOM_FRACTIONAL"
    UOM_UNKNOWN = "UOM_UNKNOWN"

    # 5. SKU matching
    SKU_CODE_NEAR_MISS = "SKU_CODE_NEAR_MISS"
    SKU_ATTR_CONFLICT = "SKU_ATTR_CONFLICT"
    SKU_UNMATCHED = "SKU_UNMATCHED"


REASON_LABELS: dict[str, str] = {
    ReasonCode.UNVERIFIED_VALUE.value: "Extracted value could not be verified verbatim in source document",
    ReasonCode.OCR_DISAGREE.value: "Numeric value disagrees with independent OCR read",
    ReasonCode.LLM_LOW_CONFIDENCE.value: "Extractor flagged low confidence on this line",
    ReasonCode.MATH_MISMATCH.value: "Line total does not match qty × unit price ÷ price basis (±$0.01)",
    ReasonCode.UNRECONCILED.value: "Missing line total cannot be reconciled against PO subtotal",
    ReasonCode.DOC_TOTAL_MISMATCH.value: "Document subtotal/tax/freight/total does not reconcile",
    ReasonCode.PRICE_DEVIATION.value: "PO unit price deviates >10% from catalog price",
    ReasonCode.AMBIGUOUS_NUMBER.value: "Number format is ambiguous or invalid",
    ReasonCode.QTY_NOT_POSITIVE.value: "Quantity must be greater than zero",
    ReasonCode.MISSING_PO_NUMBER.value: "PO number is missing",
    ReasonCode.MISSING_SHIP_TO.value: "Ship-to address is missing",
    ReasonCode.INCOMPLETE_SHIP_TO.value: "Ship-to address is missing street, city, or ZIP/postcode",
    ReasonCode.MISSING_DATE.value: "Order date / requested ship date is missing",
    ReasonCode.AMBIGUOUS_DATE.value: "Numeric date is ambiguous between MM/DD and DD/MM",
    ReasonCode.DATE_OUT_OF_RANGE.value: "Requested ship date is in the past or >365 days out",
    ReasonCode.MISSING_QTY.value: "Line quantity is missing",
    ReasonCode.MISSING_ITEM.value: "Line has neither part number nor description",
    ReasonCode.VAGUE_REFERENCE.value: "Line contains vague order phrasing (e.g. 'the usual')",
    ReasonCode.DUPLICATE_LINE.value: "Duplicate item and quantity within the same PO",
    ReasonCode.DUPLICATE_PO.value: "PO number has already been processed for this demo",
    ReasonCode.UOM_AMBIGUOUS.value: "Unit of measure is ambiguous (e.g. M or C)",
    ReasonCode.UOM_NOT_SELLABLE.value: "Ordered UoM is not sellable for this SKU and has no conversion",
    ReasonCode.UOM_FRACTIONAL.value: "UoM conversion results in a fractional sellable quantity",
    ReasonCode.UOM_UNKNOWN.value: "Unrecognized unit of measure",
    ReasonCode.SKU_CODE_NEAR_MISS.value: "Customer part code is a near-miss to a catalog code (never auto-accepted)",
    ReasonCode.SKU_ATTR_CONFLICT.value: "Item attribute conflicts with top catalog candidate (e.g. size/color/dims)",
    ReasonCode.SKU_UNMATCHED.value: "Item did not meet strict SKU matching thresholds",
}
