"""Unit tests for Phase P2: 4 ingestion paths, Tesseract/RapidOCR dual-read, and escalation ladder."""

from __future__ import annotations

import csv
import io
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pytest
from PIL import Image

from eval.build_set import POSpec, SpecLine, _render_pdf
from eval.degrade import degrade_pdf_to_scan
from orderdesk.config import Settings
from orderdesk.db import Database
from orderdesk.extract.budget import SpendGuard
from orderdesk.extract.cache import ResponseCache
from orderdesk.extract.llm import MockLLMClient, transcribe_with_escalation
from orderdesk.ingest.detect import InputLimitError, detect_input_type
from orderdesk.ingest.email import ingest_email, strip_email_noise
from orderdesk.ingest.pdf_digital import ingest_digital_pdf
from orderdesk.ingest.pdf_scanned import OcrEngine, _restore_rapidocr_english_spaces, ingest_scanned_document
from orderdesk.ingest.sheet import ingest_sheet
from orderdesk.pipeline import ingest_any


def _sample_spec() -> POSpec:
    return POSpec(
        po_id="unit_pdf",
        kind="digital_pdf",
        po_number="PO-UNIT-101",
        order_date="2026-12-12",
        requested_ship_date="2026-12-20",
        customer_name="Midwest Logistics LLC",
        ship_to="420 Industrial Pkwy, Columbus, OH 43228",
        subtotal="274.00",
        total="274.00",
        lines=[
            SpecLine("GLV-NIT-BLU-L", "Blue Nitrile Exam Gloves Large 4 mil", "4", "CS", "68.50", "274.00", "GLV-NIT-BLU-L"),
        ],
    )


def test_detect_and_ingest_digital_pdf_with_highlights() -> None:
    pdf_bytes = _render_pdf(_sample_spec())
    in_type, flags = detect_input_type(pdf_bytes, "po.pdf")
    assert in_type == "digital_pdf"
    assert flags == [True]

    doc = ingest_digital_pdf(pdf_bytes, "po.pdf")
    assert "PO-UNIT-101" in doc.source_text
    assert len(doc.word_boxes) > 10
    assert doc.highlight_resolver is not None
    hl = doc.highlight_resolver("PO-UNIT-101")
    assert hl is not None
    assert hl.kind == "pdf_bbox"
    assert hl.page == 1


def test_detect_and_ingest_scanned_pdf_with_real_ocr() -> None:
    digital = _render_pdf(_sample_spec())
    scanned = degrade_pdf_to_scan(digital, seed=7, angle_deg=1.0, blur_radius=0.3, jpeg_quality=75, noise_sigma=2.0)

    in_type, flags = detect_input_type(scanned, "scan.pdf")
    assert in_type == "scanned_pdf"
    assert flags == [False]

    doc = ingest_scanned_document(scanned, "scan.pdf", digital_page_flags=flags)
    assert doc.ocr_tokens is not None
    assert len(doc.ocr_tokens) > 10
    assert "274.00" in doc.source_text or any("274" in t for t in doc.ocr_tokens)


def test_tesseract_osd_and_word_boxes_path_mocked() -> None:
    """Verify the Tesseract 5 primary path (OSD rotation + image_to_data parsing) explicitly."""
    img = Image.new("RGB", (400, 200), color=(255, 255, 255))
    engine = OcrEngine()
    engine.tesseract_bin = "/usr/bin/tesseract"

    fake_data = {
        "text": ["PO-555", "Qty", "12", ""],
        "conf": ["95", "91", "88", "-1"],
        "left": [10, 100, 150, 0],
        "top": [20, 20, 20, 0],
        "width": [60, 30, 25, 0],
        "height": [15, 15, 15, 0],
        "block_num": [1, 1, 1, 1],
        "par_num": [1, 1, 1, 1],
        "line_num": [1, 1, 1, 1],
    }
    with (
        patch("orderdesk.ingest.pdf_scanned.pytesseract.image_to_osd", return_value="Rotate: 90\nOrientation in degrees: 90"),
        patch("orderdesk.ingest.pdf_scanned.pytesseract.image_to_data", return_value=fake_data),
    ):
        res = engine.ocr_image(img, page_num=1)
        assert res.backend == "tesseract"
        assert res.rotated_degrees == 90
        assert res.tokens == ["PO-555", "Qty", "12"]
        assert len(res.word_boxes) == 3


def test_ingest_xlsx_offset_headers_merged_and_cell_highlights() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PO_Sheet"
    ws.merge_cells("A1:F1")
    ws["A1"] = "BUYER PURCHASE ORDER"
    ws["A3"], ws["B3"] = "PO Number", "PO-XLS-88"
    ws["A4"], ws["B4"] = "Order Date", "2026-12-12"
    ws["A5"], ws["B5"] = "Ship To", "100 Dock Rd, Dallas, TX 75247"
    ws["A7"] = "Notes: Call warehouse first"
    # Table starts at row 9 with alternative header names!
    for c, h in enumerate(["Item Code", "Product Description", "Ord Qty", "Unit", "Rate", "Ext Price"], start=1):
        ws.cell(9, c, h)
    ws.cell(10, 1, "GLV-NIT-BLU-L")
    ws.cell(10, 2, "Blue Nitrile Gloves Large")
    ws.cell(10, 3, "5")
    ws.cell(10, 4, "CS")
    ws.cell(10, 5, "$68.50")
    ws.cell(10, 6, "$342.50")
    ws.cell(12, 5, "Subtotal")
    ws.cell(12, 6, "$342.50")

    buf = io.BytesIO()
    wb.save(buf)
    doc = ingest_sheet(buf.getvalue(), "order.xlsx")

    assert doc.needs_llm_for_lines is False
    assert doc.needs_llm_for_header is False
    assert doc.deterministic_extraction is not None
    ex = doc.deterministic_extraction
    assert ex.po_number.value == "PO-XLS-88"
    assert len(ex.lines) == 1
    assert ex.lines[0].qty.value == "5"
    assert ex.lines[0].line_total.value == "$342.50"

    assert doc.highlight_resolver is not None
    hl = doc.highlight_resolver("$342.50")
    assert hl is not None and hl.kind == "sheet_cell" and hl.cell.startswith("PO_Sheet!")


def test_ingest_csv_semicolon_eu_format() -> None:
    raw_csv = (
        "PO Number;PO-EU-77;;;;\n"
        "Order Date;2026-12-12;;;;\n"
        "Ship To;14 Wharf Rd, Boston, MA 02110;;;;\n"
        ";;;;;\n"
        "Part #;Description;Qty;UoM;Unit Price;Line Total\n"
        "PKG-WRP-20-80;Stretch Wrap 20in;2;RL;€54,00;€108,00\n"
    ).encode("utf-8")
    in_type, _ = detect_input_type(raw_csv, "order.csv")
    assert in_type == "sheet"
    doc = ingest_sheet(raw_csv, "order.csv")
    assert doc.deterministic_extraction is not None
    assert doc.deterministic_extraction.currency.value == "EUR"
    assert doc.deterministic_extraction.lines[0].unit_price.value == "€54,00"


def test_email_strip_quotes_signatures_and_eml_attachment_routing(tmp_path: Path) -> None:
    raw = (
        "Hi team,\n"
        "PO #: PO-EML-1\n"
        "- 2 cs blue nitrile L\n\n"
        "Best regards,\n"
        "Alex Buyer\n"
        "CONFIDENTIALITY NOTICE: secret\n\n"
        "On Mon, Dec 7, 2026 at 10:00 AM Vendor wrote:\n"
        "> Old PO #: PO-OLD-999\n"
        "> 99 cs old stuff\n"
    )
    cleaned = strip_email_noise(raw)
    assert "PO-EML-1" in cleaned
    assert "2 cs blue nitrile L" in cleaned
    assert "PO-OLD-999" not in cleaned
    assert "CONFIDENTIALITY" not in cleaned

    # Build .eml with digital PDF attachment -> ingest_any must route the attachment!
    msg = EmailMessage()
    msg["Subject"] = "Attached PO"
    msg["From"] = "buyer@example.com"
    msg.set_content("Please see attached PO.")
    pdf_bytes = _render_pdf(_sample_spec())
    msg.add_attachment(pdf_bytes, maintype="application", subtype="pdf", filename="po.pdf")

    cfg = Settings(data_dir=tmp_path / "data")
    doc = ingest_any(msg.as_bytes(), "order.eml", cfg)
    assert doc.input_type == "digital_pdf"
    assert doc.metadata.get("from_email_attachment") is True
    assert "PO-UNIT-101" in doc.source_text


def test_input_limits_reject_oversized_and_unknown_formats() -> None:
    with pytest.raises(InputLimitError):
        detect_input_type(b"x" * 2048, "big.txt", max_upload_bytes=1024)
    with pytest.raises(InputLimitError):
        detect_input_type(b"PK\x03\x04not_an_xlsx", "archive.zip")


def test_escalation_ladder_runs_once_on_structural_failure(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path / "data", llm_provider="mock")
    db = Database(cfg.db_path)
    cache = ResponseCache(db)
    guard = SpendGuard(db, cfg)

    doc, _ = ingest_email(raw_text="PO #: PO-ESC-1\n- 2 cs blue nitrile L\n")
    mock_llm = MockLLMClient(fail_primary_once=True)

    res = transcribe_with_escalation(doc, cfg, cache, guard, llm_client=mock_llm)
    assert res.escalated is True
    assert res.model_used == "mock-flash"
    assert len(res.extraction.lines) == 1


def test_rapidocr_spacing_restoration_and_po_title_boundary() -> None:
    assert _restore_rapidocr_english_spaces("Customer:HarborviewCateringCo") == "Customer: Harborview Catering Co"
    assert _restore_rapidocr_english_spaces("ShipTo:905PierAve,Seattle,WA98101") == "Ship To: 905 Pier Ave, Seattle, WA 98101"
    assert _restore_rapidocr_english_spaces("FDS-CONT-32OZ-CLRClearDeliFoodContainers32oz") == "FDS-CONT-32OZ-CLR Clear Deli Food Containers 32 oz"

    # Title "PURCHASE ORDER" followed by newline must NOT capture "Purchase" as PO number
    client = MockLLMClient()
    doc, _ = ingest_email(raw_text="SUMMIT PACKAGING INC - PURCHASE ORDER\nPurchase Order #: PO-2026-1002\n")
    ex, _, _ = client.transcribe(doc, model="mock-flash-lite")
    assert ex.po_number.value == "PO-2026-1002"


def test_openai_client_groq_base_url_autodetect_and_override() -> None:
    from orderdesk.extract.llm import GROQ_DEFAULT_BASE_URL, OpenAILLMClient, build_llm_client

    # gsk_ key automatically defaults to Groq base_url & vision model
    cfg_groq = Settings(llm_provider="openai", openai_api_key="gsk_test_fake_key_12345")
    assert cfg_groq.resolved_openai_base_url == GROQ_DEFAULT_BASE_URL
    assert cfg_groq.resolved_openai_vision_model == "qwen/qwen3.8-27b"
    client_groq = build_llm_client(cfg_groq)
    assert isinstance(client_groq, OpenAILLMClient)
    assert client_groq.is_groq is True
    assert client_groq.base_url == GROQ_DEFAULT_BASE_URL

    # Explicit base_url override takes precedence
    cfg_custom = Settings(
        llm_provider="openai",
        openai_api_key="sk-test-12345",
        openai_base_url="https://custom.example.com/v1",
        openai_vision_model="custom-vl",
    )
    assert cfg_custom.resolved_openai_base_url == "https://custom.example.com/v1"
    client_custom = build_llm_client(cfg_custom)
    assert isinstance(client_custom, OpenAILLMClient)
    assert client_custom.is_groq is False
    assert client_custom.base_url == "https://custom.example.com/v1"
    assert client_custom.vision_model == "custom-vl"
