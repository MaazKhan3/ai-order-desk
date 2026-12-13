"""Common ingested document model and content-based file type detector (PLAN.md §2)."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

import pdfplumber

from orderdesk.extract.schema import RawPOExtraction, SourceHighlight

InputType = Literal["digital_pdf", "scanned_pdf", "sheet", "email"]


class InputLimitError(ValueError):
    """Raised when an uploaded file violates demo size, page, line, or format limits."""


@dataclass
class WordBox:
    page: int
    text: str
    bbox: list[float]  # normalized [x0, y0, x1, y1] in 0..1


@dataclass
class IngestedDocument:
    input_type: InputType
    filename: str
    content_hash: str
    source_text: str
    page_images: list[bytes] = field(default_factory=list)
    word_boxes: list[WordBox] = field(default_factory=list)
    ocr_tokens: list[str] | None = None
    ocr_backend: str | None = None
    sheet_grid: list[list[str]] | None = None
    sheet_name: str | None = None
    deterministic_extraction: RawPOExtraction | None = None
    needs_llm_for_lines: bool = True
    needs_llm_for_header: bool = True
    header_text_for_llm: str | None = None
    highlight_resolver: Callable[[str], SourceHighlight | None] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_meaningful_text(text: str) -> bool:
    """PLAN.md §2: >= 50 meaningful characters per page and not garbled replacement noise."""
    if not text:
        return False
    alnum = re.findall(r"[A-Za-z0-9]", text)
    if len(alnum) < 50:
        return False
    # Reject CID/garbled PDFs where replacement chars or weird symbols dominate
    cid_count = len(re.findall(r"\(cid:\d+\)|\ufffd", text))
    if cid_count > 5 and cid_count / max(1, len(alnum)) > 0.15:
        return False
    return True


def detect_input_type(
    content: bytes | None,
    filename: str = "",
    raw_text: str | None = None,
    max_upload_bytes: int = 10 * 1024 * 1024,
    max_pages: int = 10,
) -> tuple[InputType, list[bool]]:
    """Detect input type by content magic bytes (never blindly trust filename).

    Returns (input_type, digital_page_flags) where digital_page_flags has one bool per PDF page.
    """
    if raw_text is not None and (content is None or len(content) == 0):
        encoded = raw_text.encode("utf-8")
        if len(encoded) > max_upload_bytes:
            raise InputLimitError(f"Input exceeds {max_upload_bytes // (1024 * 1024)} MB limit.")
        return "email", []

    if not content:
        raise InputLimitError("Empty file uploaded.")

    if len(content) > max_upload_bytes:
        raise InputLimitError(f"File exceeds {max_upload_bytes // (1024 * 1024)} MB limit.")

    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""

    # 1. PDF magic bytes
    if content[:5] == b"%PDF-":
        try:
            with pdfplumber.open(io.BytesIO(content)) as pdf:
                if len(pdf.pages) == 0:
                    raise InputLimitError("PDF has 0 pages.")
                if len(pdf.pages) > max_pages:
                    raise InputLimitError(f"PDF has {len(pdf.pages)} pages; demo limit is {max_pages} pages.")
                page_flags = [_is_meaningful_text(page.extract_text() or "") for page in pdf.pages]
        except InputLimitError:
            raise
        except Exception as exc:
            raise InputLimitError(f"Unreadable PDF file: {exc}") from exc

        if all(page_flags):
            return "digital_pdf", page_flags
        return "scanned_pdf", page_flags

    # 2. Image magic bytes (PNG / JPEG / TIFF / BMP / WEBP)
    if (
        content[:8] == b"\x89PNG\r\n\x1a\n"
        or content[:3] == b"\xff\xd8\xff"
        or content[:4] in (b"II*\x00", b"MM\x00*")
        or (content[:4] == b"RIFF" and content[8:12] == b"WEBP")
    ):
        return "scanned_pdf", [False]

    # 3. XLSX (ZIP container with xl/ entries)
    if content[:4] == b"PK\x03\x04":
        if ext in ("xlsx", "xlsm") or b"xl/workbook.xml" in content or b"xl/worksheets/" in content:
            return "sheet", []
        raise InputLimitError("Unsupported ZIP archive; upload a PDF, image, XLSX, CSV, or EML file.")

    # 4. Text-based: EML vs CSV vs plain email text
    if ext == "eml":
        return "email", []
    if ext in ("csv", "tsv"):
        return "sheet", []

    # Sniff text content
    sample = content[:4096].decode("utf-8", errors="ignore")
    # RFC822 email headers
    if re.search(r"^(?:From|Subject|Date|To):\s+.+", sample, re.MULTILINE):
        return "email", []
    # CSV heuristic: >=2 non-empty lines with consistent comma/semicolon/tab column counts >= 3
    lines = [ln for ln in sample.splitlines() if ln.strip()][:10]
    if len(lines) >= 2:
        for delim in (",", ";", "\t"):
            counts = [ln.count(delim) for ln in lines]
            if min(counts) >= 2 and max(counts) - min(counts) <= 2:
                return "sheet", []

    # Default text payload -> email body
    if ext in ("", "txt", "msg", "eml"):
        return "email", []

    raise InputLimitError(f"Unsupported file format '.{ext}'. Upload PDF, PNG/JPG, XLSX, CSV, or email text.")
