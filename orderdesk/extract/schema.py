"""Pydantic contracts for LLM transcription and validated order output."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class EvidenceField(BaseModel):
    """Every extracted field is a {value, evidence} pair. Missing = null, never guessed."""

    value: str | None = None
    evidence: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_null_and_primitives(cls, data: Any) -> Any:
        if data is None:
            return {}
        if isinstance(data, (str, int, float)) and not isinstance(data, bool):
            # Never invent evidence for a bare scalar; downstream evidence verifier will
            # deterministically flag MISSING_EVIDENCE on any audited field.
            s = str(data).strip()
            return {"value": s or None, "evidence": None}
        if isinstance(data, dict):
            out = dict(data)
            for k in ("value", "evidence"):
                v = out.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    out[k] = str(v)
            return out
        return data


class RawLineItem(BaseModel):
    """Raw transcribed line item directly from the LLM (no math or SKU guessing)."""

    line_no: int | None = None
    customer_part_number: EvidenceField = Field(default_factory=EvidenceField)
    description: EvidenceField = Field(default_factory=EvidenceField)
    qty: EvidenceField = Field(default_factory=EvidenceField)
    uom: EvidenceField = Field(default_factory=EvidenceField)
    unit_price: EvidenceField = Field(default_factory=EvidenceField)
    price_basis: EvidenceField = Field(default_factory=EvidenceField)
    line_total: EvidenceField = Field(default_factory=EvidenceField)
    # LLM self-reported flag can ONLY push a line to RED, never pull it to GREEN
    llm_low_confidence: bool = False

    @model_validator(mode="before")
    @classmethod
    def _normalize_line_nulls(cls, data: Any) -> Any:
        if isinstance(data, dict):
            out = dict(data)
            if out.get("llm_low_confidence") is None:
                out["llm_low_confidence"] = False
            return out
        return data


class RawPOExtraction(BaseModel):
    """Structured LLM transcription schema (PLAN.md §3)."""

    po_number: EvidenceField = Field(default_factory=EvidenceField)
    order_date: EvidenceField = Field(default_factory=EvidenceField)
    requested_ship_date: EvidenceField = Field(default_factory=EvidenceField)
    customer_name: EvidenceField = Field(default_factory=EvidenceField)
    bill_to: EvidenceField = Field(default_factory=EvidenceField)
    ship_to: EvidenceField = Field(default_factory=EvidenceField)
    ship_via: EvidenceField = Field(default_factory=EvidenceField)
    notes: EvidenceField = Field(default_factory=EvidenceField)
    subtotal: EvidenceField = Field(default_factory=EvidenceField)
    tax: EvidenceField = Field(default_factory=EvidenceField)
    freight: EvidenceField = Field(default_factory=EvidenceField)
    total: EvidenceField = Field(default_factory=EvidenceField)
    currency: EvidenceField = Field(default_factory=EvidenceField)
    lines: list[RawLineItem] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_root_nulls(cls, data: Any) -> Any:
        if isinstance(data, dict):
            out = dict(data)
            if out.get("lines") is None:
                out["lines"] = []
            return out
        return data


class LineStatus(str, Enum):
    GREEN = "GREEN"
    RED = "RED"
    CONFIRMED = "CONFIRMED"


class MatchMethod(str, Enum):
    EXACT_XREF = "EXACT_XREF"
    EXACT_ID = "EXACT_ID"
    FUZZY_STRICT = "FUZZY_STRICT"
    UNMATCHED = "UNMATCHED"


class SourceHighlight(BaseModel):
    """Location of an evidence snippet in the source document for side-by-side UI."""

    kind: Literal["pdf_bbox", "sheet_cell", "email_span"]
    page: int | None = None
    bbox: list[float] | None = None  # [x0, y0, x1, y1] normalized 0..1 or pixels
    cell: str | None = None          # e.g. "Sheet1!C14"
    start: int | None = None         # character start for email
    end: int | None = None           # character end for email
    snippet: str | None = None


class SkuSuggestion(BaseModel):
    """Top-3 suggested SKU shown on red lines with deterministic explanation chips."""

    sku: str
    description: str
    uom: str
    price: str | None = None
    fused_score: float
    bm25_rank: int | None = None
    code_rank: int | None = None
    semantic_rank: int | None = None
    matched_attributes: list[str] = Field(default_factory=list)
    conflicting_attributes: list[str] = Field(default_factory=list)
    missing_attributes: list[str] = Field(default_factory=list)
    why_chips: list[str] = Field(default_factory=list)


class ValidatedHeader(BaseModel):
    po_number: str | None = None
    order_date: str | None = None          # ISO YYYY-MM-DD when resolved
    requested_ship_date: str | None = None  # ISO YYYY-MM-DD when resolved
    customer_name: str | None = None
    bill_to: str | None = None
    ship_to: str | None = None
    ship_via: str | None = None
    notes: str | None = None
    subtotal: str | None = None            # Decimal string
    tax: str | None = None
    freight: str | None = None
    total: str | None = None
    currency: str | None = None
    status: LineStatus = LineStatus.GREEN
    reason_codes: list[str] = Field(default_factory=list)
    highlights: dict[str, SourceHighlight] = Field(default_factory=dict)


class ValidatedLine(BaseModel):
    line_no: int
    customer_part_number: str | None = None
    description: str | None = None
    qty: str | None = None                 # Decimal string (converted if applicable)
    raw_qty: str | None = None
    uom: str | None = None                 # Canonical / converted UoM
    raw_uom: str | None = None
    uom_conversion_note: str | None = None  # e.g. "24 EA -> 2 CS"
    unit_price: str | None = None          # Decimal string
    price_source: Literal["po", "catalog", "none"] = "none"
    price_basis: int = 1
    line_total: str | None = None          # Decimal string
    matched_sku: str | None = None
    matched_description: str | None = None
    match_method: MatchMethod = MatchMethod.UNMATCHED
    match_score: float | None = None
    status: LineStatus = LineStatus.RED
    reason_codes: list[str] = Field(default_factory=list)
    suggestions: list[SkuSuggestion] = Field(default_factory=list)
    highlights: dict[str, SourceHighlight] = Field(default_factory=dict)
    raw_evidence: dict[str, str | None] = Field(default_factory=dict)
    retriever_ranks: dict[str, str | None] = Field(default_factory=dict)  # top-1 SKU per retriever for ablation


class ValidatedOrder(BaseModel):
    upload_id: str | None = None
    demo_slug: str
    input_type: Literal["digital_pdf", "scanned_pdf", "sheet", "email"]
    filename: str
    content_hash: str
    model_used: str
    escalated: bool = False
    ocr_backend: str | None = None
    processing_seconds: float = 0.0
    cost_usd: str = "0.000000"
    header: ValidatedHeader
    lines: list[ValidatedLine] = Field(default_factory=list)
    green_count: int = 0
    red_count: int = 0
    confirmed_count: int = 0
    export_enabled: bool = False
    warnings: list[str] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)
