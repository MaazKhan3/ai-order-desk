"""Scanned PDF / image ingestion: pypdfium2 @ 200dpi + Tesseract 5 OCR (with RapidOCR fallback)."""

from __future__ import annotations

import io
import logging
import os
import re
import shutil
import threading
from dataclasses import dataclass
from typing import Any

import numpy as np
import pdfplumber
import pytesseract
from PIL import Image

from orderdesk.ingest.detect import IngestedDocument, WordBox, sha256_bytes
from orderdesk.ingest.pdf_digital import build_word_box_highlighter, render_pdf_pages_png

logger = logging.getLogger(__name__)

_RAPIDOCR_LOCK = threading.Lock()
_RAPIDOCR_INSTANCE: Any = None


@dataclass
class OcrPageResult:
    text: str
    word_boxes: list[WordBox]
    tokens: list[str]
    backend: str
    rotated_degrees: int = 0


def find_tesseract_binary(configured_cmd: str | None = None) -> str | None:
    """Locate Tesseract binary from config, PATH, or standard Windows install paths."""
    if configured_cmd and os.path.isfile(configured_cmd):
        return configured_cmd
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ):
        if os.path.isfile(candidate):
            return candidate
    return None


def _get_rapidocr() -> Any:
    global _RAPIDOCR_INSTANCE
    with _RAPIDOCR_LOCK:
        if _RAPIDOCR_INSTANCE is None:
            from rapidocr_onnxruntime import RapidOCR

            _RAPIDOCR_INSTANCE = RapidOCR()
        return _RAPIDOCR_INSTANCE


def _restore_rapidocr_english_spaces(text: str) -> str:
    """Restore ASCII word spaces dropped by PP-OCRv4 in dense English sans-serif spans,
    while preserving SKUs/codes (e.g. PO-2026-1007, HVC-4410, 32OZ, 18in, $74.00).
    """
    s = text
    # Comma or colon followed by non-space (do NOT split digits like 1,234 or 12:30)
    s = re.sub(r",(?=[A-Za-z])", ", ", s)
    s = re.sub(r":(?=[A-Za-z0-9$£€])", ": ", s)
    # Restore digit:digit? No, only label:value when preceding char is letter
    # Lowercase -> Uppercase (e.g. HarborviewCateringCo -> Harborview Catering Co)
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)
    # ALL-CAPS prefix (like CLR or PO) directly glued to TitleCase word (CLRClear -> CLR Clear)
    s = re.sub(r"(?<=[A-Z]{2})(?=[A-Z][a-z]{2,})", " ", s)
    # Two-letter US state glued to 5-digit ZIP (WA98101 -> WA 98101)
    s = re.sub(r"\b([A-Z]{2})(\d{5}(?:-\d{4})?)\b", r"\1 \2", s)
    # Street number glued to TitleCase street name (905Pier -> 905 Pier)
    s = re.sub(r"(?<=\d)(?=[A-Z][a-z]{2,})", " ", s)
    # Lowercase word glued to number (Cups12oz -> Cups 12oz, Lubricant11oz -> Lubricant 11oz)
    s = re.sub(r"(?<=[a-z])(?=\d)", " ", s)
    # Number glued to lowercase 'oz' (12oz -> 12 oz), never splitting uppercase SKU codes like 32OZ
    s = re.sub(r"(?<=\d)(?=oz\b)", " ", s)
    return re.sub(r"\s+", " ", s).strip()


class OcrEngine:
    """Primary Tesseract 5 OCR (with OSD orientation detection & word boxes).
    Falls back to RapidOCR (ONNX CPU, Apache 2.0) only if tesseract binary is absent locally.
    """

    def __init__(self, tesseract_cmd: str | None = None, allow_rapidocr_fallback: bool = True) -> None:
        self.tesseract_bin = find_tesseract_binary(tesseract_cmd)
        self.allow_rapidocr_fallback = allow_rapidocr_fallback
        if self.tesseract_bin:
            pytesseract.pytesseract.tesseract_cmd = self.tesseract_bin

    def ocr_image(self, image: Image.Image, page_num: int = 1) -> OcrPageResult:
        if self.tesseract_bin:
            return self._ocr_tesseract(image, page_num)
        if self.allow_rapidocr_fallback:
            return self._ocr_rapidocr(image, page_num)
        raise RuntimeError(
            "Tesseract binary not found and fallback disabled. Install tesseract-ocr or set ORDERDESK_TESSERACT_CMD."
        )

    def _ocr_tesseract(self, image: Image.Image, page_num: int) -> OcrPageResult:
        rotated = 0
        img = image.convert("RGB")
        # Orientation detection (OSD) — fail-safe on low-text/small images
        try:
            osd = pytesseract.image_to_osd(img)
            m = re.search(r"Rotate:\s+(\d+)", osd)
            if m:
                angle = int(m.group(1))
                if angle in (90, 180, 270):
                    img = img.rotate(-angle, expand=True)
                    rotated = angle
        except Exception:
            pass

        w, h = img.size
        data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT, config="--psm 6")
        word_boxes: list[WordBox] = []
        tokens: list[str] = []
        lines_map: dict[tuple[int, int, int], list[tuple[int, str]]] = {}

        n_items = len(data.get("text", []))
        for i in range(n_items):
            txt = str(data["text"][i]).strip()
            if not txt:
                continue
            try:
                conf = float(data["conf"][i])
            except (TypeError, ValueError):
                conf = -1.0
            if conf < 20.0:
                continue

            left = float(data["left"][i])
            top = float(data["top"][i])
            width = float(data["width"][i])
            height = float(data["height"][i])
            word_boxes.append(
                WordBox(
                    page=page_num,
                    text=txt,
                    bbox=[left / w, top / h, (left + width) / w, (top + height) / h],
                )
            )
            tokens.append(txt)
            key = (int(data["block_num"][i]), int(data["par_num"][i]), int(data["line_num"][i]))
            lines_map.setdefault(key, []).append((int(left), txt))

        ordered_lines: list[str] = []
        for key in sorted(lines_map.keys()):
            row_words = sorted(lines_map[key], key=lambda item: item[0])
            ordered_lines.append(" ".join(t for _, t in row_words))

        return OcrPageResult(
            text="\n".join(ordered_lines),
            word_boxes=word_boxes,
            tokens=tokens,
            backend="tesseract",
            rotated_degrees=rotated,
        )

    def _ocr_rapidocr(self, image: Image.Image, page_num: int) -> OcrPageResult:
        img = image.convert("RGB")
        w, h = img.size
        arr = np.asarray(img)
        engine = _get_rapidocr()
        result, _ = engine(arr)

        if not result:
            return OcrPageResult(text="", word_boxes=[], tokens=[], backend="rapidocr_fallback")

        # Group detected spans into visual horizontal lines by center-Y
        spans: list[tuple[float, float, float, float, str]] = []
        for box, txt, score in result:
            if not txt or float(score) < 0.35:
                continue
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
            spans.append((min(xs), min(ys), max(xs), max(ys), str(txt).strip()))

        # Sort top-to-bottom then left-to-right, bucketing spans within 18px vertically into the same line
        spans.sort(key=lambda s: (s[1], s[0]))
        visual_lines: list[list[tuple[float, float, float, float, str]]] = []
        for sp in spans:
            cy = (sp[1] + sp[3]) / 2.0
            placed = False
            for ln in visual_lines:
                ln_cy = sum((x[1] + x[3]) / 2.0 for x in ln) / len(ln)
                ln_h = max(12.0, sum((x[3] - x[1]) for x in ln) / len(ln))
                if abs(cy - ln_cy) <= ln_h * 0.65:
                    ln.append(sp)
                    placed = True
                    break
            if not placed:
                visual_lines.append([sp])

        word_boxes: list[WordBox] = []
        tokens: list[str] = []
        text_lines: list[str] = []

        for ln in visual_lines:
            ln.sort(key=lambda s: s[0])
            line_parts: list[str] = []
            for x0, y0, x1, y1, raw_txt in ln:
                txt = _restore_rapidocr_english_spaces(raw_txt)
                line_parts.append(txt)
                sub_words = txt.split()
                if not sub_words:
                    continue
                span_w = max(1.0, x1 - x0)
                total_chars = max(1, sum(len(sw) for sw in sub_words))
                cursor = x0
                for sw in sub_words:
                    sw_w = span_w * (len(sw) / total_chars)
                    word_boxes.append(
                        WordBox(
                            page=page_num,
                            text=sw,
                            bbox=[cursor / w, y0 / h, min(x1, cursor + sw_w) / w, y1 / h],
                        )
                    )
                    tokens.append(sw)
                    cursor += sw_w
            text_lines.append("  ".join(line_parts))

        return OcrPageResult(
            text="\n".join(text_lines),
            word_boxes=word_boxes,
            tokens=tokens,
            backend="rapidocr_fallback",
        )


def ingest_scanned_document(
    content_bytes: bytes,
    filename: str = "scan.pdf",
    digital_page_flags: list[bool] | None = None,
    ocr_engine: OcrEngine | None = None,
    dpi: int = 200,
) -> IngestedDocument:
    """Ingest a scanned PDF (supporting mixed digital+scanned pages) or raw PNG/JPG image."""
    engine = ocr_engine or OcrEngine()
    is_pdf = content_bytes[:5] == b"%PDF-"

    page_images: list[bytes] = []
    pil_pages: list[Image.Image] = []

    if is_pdf:
        page_images = render_pdf_pages_png(content_bytes, dpi=dpi)
        pil_pages = [Image.open(io.BytesIO(b)) for b in page_images]
    else:
        img = Image.open(io.BytesIO(content_bytes)).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        page_images = [buf.getvalue()]
        pil_pages = [img]

    flags = digital_page_flags or ([False] * len(pil_pages))
    all_word_boxes: list[WordBox] = []
    all_ocr_tokens: list[str] = []
    page_texts: list[str] = []
    backend_used: str | None = None

    pdf_ctx = pdfplumber.open(io.BytesIO(content_bytes)) if is_pdf else None
    try:
        for idx, pil_img in enumerate(pil_pages, start=1):
            is_digital_page = idx <= len(flags) and flags[idx - 1]
            if is_digital_page and pdf_ctx is not None:
                page = pdf_ctx.pages[idx - 1]
                pw, ph = float(page.width or 1.0), float(page.height or 1.0)
                words = page.extract_words() or []
                for w in words:
                    all_word_boxes.append(
                        WordBox(
                            page=idx,
                            text=str(w["text"]),
                            bbox=[float(w["x0"]) / pw, float(w["top"]) / ph, float(w["x1"]) / pw, float(w["bottom"]) / ph],
                        )
                    )
                    all_ocr_tokens.append(str(w["text"]))
                page_texts.append(page.extract_text() or "")
            else:
                res = engine.ocr_image(pil_img, page_num=idx)
                backend_used = res.backend
                all_word_boxes.extend(res.word_boxes)
                all_ocr_tokens.extend(res.tokens)
                page_texts.append(res.text)
    finally:
        if pdf_ctx is not None:
            pdf_ctx.close()

    return IngestedDocument(
        input_type="scanned_pdf",
        filename=filename,
        content_hash=sha256_bytes(content_bytes),
        source_text="\n\n".join(page_texts),
        page_images=page_images,
        word_boxes=all_word_boxes,
        ocr_tokens=all_ocr_tokens,
        ocr_backend=backend_used or "tesseract",
        needs_llm_for_lines=True,
        needs_llm_for_header=True,
        highlight_resolver=build_word_box_highlighter(all_word_boxes),
        metadata={"page_count": len(pil_pages), "ocr_backend": backend_used or "tesseract"},
    )
