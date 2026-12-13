"""End-to-end PO processing pipeline: ingest -> transcribe -> match -> validate -> store."""

from __future__ import annotations

import json
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from orderdesk.config import Settings
from orderdesk.db import Database, utc_now_iso
from orderdesk.extract.budget import SpendGuard
from orderdesk.extract.cache import ResponseCache
from orderdesk.extract.llm import BaseLLMClient, transcribe_with_escalation
from orderdesk.extract.schema import (
    EvidenceField,
    LineStatus,
    RawPOExtraction,
    ValidatedOrder,
)
from orderdesk.ingest.detect import IngestedDocument, InputLimitError, detect_input_type
from orderdesk.ingest.email import ingest_email
from orderdesk.ingest.pdf_digital import ingest_digital_pdf
from orderdesk.ingest.pdf_scanned import OcrEngine, ingest_scanned_document
from orderdesk.ingest.sheet import ingest_sheet
from orderdesk.match.decide import SkuMatcher
from orderdesk.match.semantic import SemanticIndex
from orderdesk.validate.rules import validate_extraction


def _merge_header_fields(base: RawPOExtraction, supplemental: RawPOExtraction) -> RawPOExtraction:
    """Fill missing header fields on deterministic spreadsheet extraction from a small header LLM call."""
    merged = base.model_copy(deep=True)
    for fname in (
        "po_number", "order_date", "requested_ship_date", "customer_name",
        "bill_to", "ship_to", "ship_via", "notes", "currency",
    ):
        cur: EvidenceField = getattr(merged, fname)
        sup: EvidenceField = getattr(supplemental, fname)
        if not cur.value and sup.value:
            setattr(merged, fname, sup)
    return merged


def ingest_any(
    content_bytes: bytes | None,
    filename: str,
    settings: Settings,
    raw_text: str | None = None,
    ocr_engine: OcrEngine | None = None,
    render_digital_images: bool = False,
) -> IngestedDocument:
    """Detect and ingest any of the 4 supported PO input types, routing .eml attachments cleanly."""
    input_type, page_flags = detect_input_type(
        content=content_bytes,
        filename=filename,
        raw_text=raw_text,
        max_upload_bytes=settings.max_upload_bytes,
        max_pages=settings.max_pages,
    )

    if input_type == "digital_pdf":
        assert content_bytes is not None
        return ingest_digital_pdf(content_bytes, filename=filename, render_images=render_digital_images)

    if input_type == "scanned_pdf":
        assert content_bytes is not None
        engine = ocr_engine or OcrEngine(tesseract_cmd=settings.tesseract_cmd)
        return ingest_scanned_document(
            content_bytes,
            filename=filename,
            digital_page_flags=page_flags,
            ocr_engine=engine,
            dpi=settings.ocr_render_dpi,
        )

    if input_type == "sheet":
        assert content_bytes is not None
        return ingest_sheet(content_bytes, filename=filename, max_lines=settings.max_lines)

    # Email body / .eml
    doc, attachments = ingest_email(content_bytes=content_bytes, raw_text=raw_text, filename=filename)
    # If .eml carried a PO attachment (PDF/XLSX/CSV/image), route the first PO attachment through ingest_any!
    if attachments:
        for att in attachments:
            try:
                att_doc = ingest_any(
                    content_bytes=att.content,
                    filename=att.filename,
                    settings=settings,
                    ocr_engine=ocr_engine,
                    render_digital_images=render_digital_images,
                )
                att_doc.metadata["from_email_attachment"] = True
                att_doc.metadata["email_headers"] = doc.metadata.get("headers", {})
                return att_doc
            except InputLimitError:
                continue
    return doc


def process_po(
    db: Database,
    settings: Settings,
    demo_slug: str,
    content_bytes: bytes | None = None,
    filename: str = "po.txt",
    raw_text: str | None = None,
    llm_client: BaseLLMClient | None = None,
    ocr_engine: OcrEngine | None = None,
    semantic_index: SemanticIndex | None = None,
    is_prospect_data: bool = False,
    bypass_cache: bool = False,
    persist_upload: bool = True,
    check_duplicate_po: bool = True,
    demo_locale_override: str | None = "USE_DEMO",
    reference_date: date | None = None,
    ip_address: str | None = None,
    render_digital_images: bool = False,
) -> ValidatedOrder:
    """Full Stage 1 pipeline: ingest -> LLM transcribe (or deterministic sheet) -> match -> validate."""
    t0 = time.perf_counter()

    demo = db.get_demo(demo_slug)
    if demo is None:
        raise ValueError(f"Unknown demo slug '{demo_slug}'.")

    catalog_items = db.get_catalog_items(demo_slug)
    if demo_locale_override == "USE_DEMO":
        demo_locale: str | None = demo.get("locale")
    else:
        demo_locale = demo_locale_override

    # 1. Ingest document
    doc = ingest_any(
        content_bytes=content_bytes,
        filename=filename,
        settings=settings,
        raw_text=raw_text,
        ocr_engine=ocr_engine,
        render_digital_images=render_digital_images,
    )

    cache = ResponseCache(db)
    spend_guard = SpendGuard(db, settings)
    model_used = "deterministic-sheet"
    escalated = False
    cost_usd = Decimal("0.000000")

    # 2. Extract raw fields (skip LLM entirely when deterministic sheet extraction got everything!)
    if doc.deterministic_extraction is not None and not doc.needs_llm_for_lines:
        raw_extraction = doc.deterministic_extraction
        if doc.needs_llm_for_header and doc.header_text_for_llm:
            tr = transcribe_with_escalation(
                doc=doc,
                settings=settings,
                cache=cache,
                spend_guard=spend_guard,
                llm_client=llm_client,
                demo_slug=demo_slug,
                is_prospect_data=is_prospect_data,
                bypass_cache=bypass_cache,
                header_only=True,
            )
            raw_extraction = _merge_header_fields(raw_extraction, tr.extraction)
            model_used = f"deterministic-sheet+{tr.model_used}"
            cost_usd = tr.cost_usd
    else:
        tr = transcribe_with_escalation(
            doc=doc,
            settings=settings,
            cache=cache,
            spend_guard=spend_guard,
            llm_client=llm_client,
            demo_slug=demo_slug,
            is_prospect_data=is_prospect_data,
            bypass_cache=bypass_cache,
            header_only=False,
        )
        raw_extraction = tr.extraction
        model_used = tr.model_used
        escalated = tr.escalated
        cost_usd = tr.cost_usd

    if len(raw_extraction.lines) > settings.max_lines:
        raise InputLimitError(f"PO has {len(raw_extraction.lines)} lines; demo limit is {settings.max_lines}.")

    # 3. Gather previously seen PO numbers for DUPLICATE_PO check
    seen_pos: set[str] = set()
    if check_duplicate_po:
        conn = db.connect()
        try:
            rows = conn.execute(
                "SELECT po_number FROM uploads WHERE demo_slug = ? AND po_number IS NOT NULL AND content_hash != ?",
                (demo_slug, doc.content_hash),
            ).fetchall()
            seen_pos = {str(r["po_number"]) for r in rows if r["po_number"]}
        finally:
            conn.close()

    # 4. Run 4-tier SKU matching + all deterministic §4 validation guardrails
    matcher = SkuMatcher(db=db, settings=settings, semantic_index=semantic_index)
    header, lines = validate_extraction(
        raw=raw_extraction,
        source_text=doc.source_text,
        demo_slug=demo_slug,
        settings=settings,
        matcher=matcher,
        catalog_items=catalog_items,
        demo_locale=demo_locale,
        ocr_tokens=doc.ocr_tokens,
        seen_po_numbers=seen_pos,
        reference_date=reference_date,
        highlight_resolver=doc.highlight_resolver,
    )

    green_count = sum(1 for ln in lines if ln.status == LineStatus.GREEN)
    red_count = sum(1 for ln in lines if ln.status == LineStatus.RED)
    confirmed_count = sum(1 for ln in lines if ln.status == LineStatus.CONFIRMED)
    export_enabled = (red_count == 0) and (header.status != LineStatus.RED) and (len(lines) > 0)

    elapsed = round(time.perf_counter() - t0, 3)
    upload_id = str(uuid.uuid4()) if persist_upload else None

    order = ValidatedOrder(
        upload_id=upload_id,
        demo_slug=demo_slug,
        input_type=doc.input_type,
        filename=doc.filename,
        content_hash=doc.content_hash,
        model_used=model_used,
        escalated=escalated,
        ocr_backend=doc.ocr_backend,
        processing_seconds=elapsed,
        cost_usd=f"{cost_usd:.6f}",
        header=header,
        lines=lines,
        green_count=green_count,
        red_count=red_count,
        confirmed_count=confirmed_count,
        export_enabled=export_enabled,
        meta={
            "source_text_preview": doc.source_text[:32000],
            "page_count": len(doc.page_images),
            "sheet_name": doc.sheet_name,
            "sheet_grid": doc.sheet_grid[:80] if doc.sheet_grid else None,
            "ingest_meta": doc.metadata,
        },
    )

    if persist_upload and upload_id:
        storage_dir = settings.uploads_dir / upload_id
        storage_dir.mkdir(parents=True, exist_ok=True)
        if content_bytes is not None:
            (storage_dir / Path(filename).name).write_bytes(content_bytes)
        for i, img in enumerate(doc.page_images, start=1):
            (storage_dir / f"page_{i}.png").write_bytes(img)

        now = datetime.now(timezone.utc)
        expires = now + timedelta(hours=settings.ttl_hours)
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO uploads (
                    id, demo_slug, filename, content_hash, input_type, po_number,
                    status, result_json, storage_path, ip_address, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    upload_id,
                    demo_slug,
                    doc.filename,
                    doc.content_hash,
                    doc.input_type,
                    header.po_number,
                    "READY" if export_enabled else "NEEDS_REVIEW",
                    order.model_dump_json(),
                    str(storage_dir),
                    ip_address,
                    now.isoformat(),
                    expires.isoformat(),
                ),
            )
        db.log_event(
            demo_slug,
            "upload",
            {
                "upload_id": upload_id,
                "input_type": doc.input_type,
                "green": green_count,
                "red": red_count,
                "seconds": elapsed,
            },
        )

    return order
