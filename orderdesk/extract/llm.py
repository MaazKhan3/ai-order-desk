"""LLM transcription provider interface (Gemini, OpenAI, Mock) + escalation ladder (PLAN.md §2–3)."""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from orderdesk.config import Settings
from orderdesk.extract.budget import SpendGuard
from orderdesk.extract.cache import ResponseCache
from orderdesk.extract.prompts import PROMPT_VERSION, SYSTEM_PROMPT, build_user_prompt
from orderdesk.extract.schema import EvidenceField, RawLineItem, RawPOExtraction
from orderdesk.ingest.detect import IngestedDocument
from orderdesk.validate.evidence import verify_evidence_in_source
from orderdesk.validate.money import check_line_math, parse_number, parse_price_basis

logger = logging.getLogger(__name__)


@dataclass
class TranscriptionResult:
    extraction: RawPOExtraction
    model_used: str
    escalated: bool = False
    from_cache: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal("0.000000")


class BaseLLMClient(ABC):
    provider_name: str = "base"

    @abstractmethod
    def transcribe(
        self,
        doc: IngestedDocument,
        model: str,
        header_only: bool = False,
    ) -> tuple[RawPOExtraction, int, int]:
        """Return (RawPOExtraction, input_tokens, output_tokens)."""


class GeminiLLMClient(BaseLLMClient):
    """Google Gemini structured output client using google-genai (text + multimodal PNG)."""

    provider_name = "gemini"

    def __init__(self, api_key: str) -> None:
        from google import genai

        self.client = genai.Client(api_key=api_key)

    def transcribe(
        self,
        doc: IngestedDocument,
        model: str,
        header_only: bool = False,
    ) -> tuple[RawPOExtraction, int, int]:
        from google.genai import types

        text_payload = doc.header_text_for_llm if (header_only and doc.header_text_for_llm) else doc.source_text
        user_prompt = build_user_prompt(text_payload, doc.input_type, header_only=header_only)

        contents: list[Any] = [user_prompt]
        if not header_only and doc.input_type == "scanned_pdf" and doc.page_images:
            for img_bytes in doc.page_images:
                contents.append(types.Part.from_bytes(data=img_bytes, mime_type="image/png"))

        resp = self.client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.0,
                response_mime_type="application/json",
                response_schema=RawPOExtraction,
            ),
        )

        usage = getattr(resp, "usage_metadata", None)
        in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
        out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)

        parsed = getattr(resp, "parsed", None)
        if isinstance(parsed, RawPOExtraction):
            return parsed, in_tok, out_tok
        return RawPOExtraction.model_validate_json(resp.text), in_tok, out_tok


GROQ_DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"

_COMPACT_JSON_SCHEMA_HINT = (
    "\nReturn ONLY a compact JSON object (omit absent fields or set them to null). "
    "Every populated field EXCEPT `line_no` (int) and `llm_low_confidence` (bool) MUST be an object "
    '{"value": "<verbatim string>", "evidence": "<shortest verbatim substring from document>"} — '
    'NEVER a bare string (e.g. `"currency": {"value": "USD", "evidence": "$"}`). '
    "Top-level keys: po_number, order_date, requested_ship_date, customer_name, bill_to, "
    "ship_to, ship_via, notes, subtotal, tax, freight, total, currency, lines. "
    "Each item in `lines`: line_no, customer_part_number, description, qty, uom, "
    "unit_price, price_basis, line_total, llm_low_confidence."
)


def _is_groq_text_only_model(model: str) -> bool:
    low = model.lower()
    return "gpt-oss" in low or "allam" in low


def _parse_retry_after_seconds(exc: Exception) -> float:
    msg = str(exc)
    m = re.search(r"try again in\s+(\d+(?:\.\d+)?)\s*(ms|s)\b", msg, re.IGNORECASE)
    if m:
        val = float(m.group(1))
        return (val / 1000.0) if m.group(2).lower() == "ms" else val
    return 4.0


class OpenAILLMClient(BaseLLMClient):
    """OpenAI & OpenAI-compatible (e.g. Groq) structured output client (text + multimodal PNG)."""

    provider_name = "openai"

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        vision_model: str | None = None,
    ) -> None:
        from openai import OpenAI

        clean_key = api_key.strip()
        resolved_base = (base_url or "").strip() or (
            GROQ_DEFAULT_BASE_URL if clean_key.startswith("gsk_") else None
        )
        self.base_url = resolved_base
        self.is_groq = bool(resolved_base and "groq.com" in resolved_base.lower())
        self.vision_model = (vision_model or "").strip() or (
            "qwen/qwen3.8-27b" if self.is_groq else None
        )
        client_kwargs: dict[str, Any] = {"api_key": clean_key, "max_retries": 0}
        if resolved_base:
            client_kwargs["base_url"] = resolved_base
        self.client = OpenAI(**client_kwargs)

    def _call_with_rate_limit_retry(self, fn: Any) -> Any:
        from openai import RateLimitError

        last_exc: Exception | None = None
        for attempt in range(4):
            try:
                return fn()
            except RateLimitError as exc:
                last_exc = exc
                if attempt == 3:
                    raise
                wait = min(max(_parse_retry_after_seconds(exc) + 0.5, 1.5), 25.0)
                logger.warning("Rate limited on %s (attempt %d/4); sleeping %.1fs", self.base_url or "openai", attempt + 1, wait)
                time.sleep(wait)
        assert last_exc is not None
        raise last_exc

    def _run_groq_json_call(
        self,
        model: str,
        user_content: str | list[dict[str, Any]],
        retry_on_rate_limit: bool = True,
    ) -> tuple[RawPOExtraction, int, int]:
        kwargs: dict[str, Any] = {
            "model": model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT + _COMPACT_JSON_SCHEMA_HINT},
                {"role": "user", "content": user_content},
            ],
            "response_format": {"type": "json_object"},
        }
        low = model.lower()
        if "qwen" in low:
            kwargs["extra_body"] = {"reasoning_effort": "none"}
            kwargs["max_completion_tokens"] = 950
        elif "gpt-oss" in low:
            kwargs["extra_body"] = {"reasoning_effort": "low"}

        if retry_on_rate_limit:
            completion = self._call_with_rate_limit_retry(
                lambda: self.client.chat.completions.create(**kwargs)
            )
        else:
            completion = self.client.chat.completions.create(**kwargs)
        usage = getattr(completion, "usage", None)
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        raw_content = completion.choices[0].message.content or "{}"
        return RawPOExtraction.model_validate_json(raw_content), in_tok, out_tok

    def transcribe(
        self,
        doc: IngestedDocument,
        model: str,
        header_only: bool = False,
    ) -> tuple[RawPOExtraction, int, int]:
        text_payload = doc.header_text_for_llm if (header_only and doc.header_text_for_llm) else doc.source_text
        user_prompt = build_user_prompt(text_payload, doc.input_type, header_only=header_only)
        wants_vision = (not header_only) and doc.input_type == "scanned_pdf" and bool(doc.page_images)

        if self.is_groq:
            if wants_vision and self.vision_model and not _is_groq_text_only_model(self.vision_model):
                vision_content: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
                for img_bytes in doc.page_images:
                    b64 = base64.b64encode(img_bytes).decode("ascii")
                    vision_content.append(
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
                    )
                try:
                    return self._run_groq_json_call(
                        self.vision_model,
                        vision_content,
                        retry_on_rate_limit=False,
                    )
                except Exception as exc:
                    logger.warning(
                        "Groq vision model %s failed on %s (%s); falling back to OCR text via %s",
                        self.vision_model,
                        doc.filename,
                        exc,
                        model,
                    )
            return self._run_groq_json_call(model, user_prompt)

        if wants_vision:
            user_content: str | list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
            for img_bytes in doc.page_images:
                b64 = base64.b64encode(img_bytes).decode("ascii")
                user_content.append(
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
                )
        else:
            user_content = user_prompt

        completion = self._call_with_rate_limit_retry(
            lambda: self.client.beta.chat.completions.parse(
                model=model,
                temperature=0.0,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                response_format=RawPOExtraction,
            )
        )
        usage = getattr(completion, "usage", None)
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        msg = completion.choices[0].message
        if msg.parsed is not None:
            return msg.parsed, in_tok, out_tok
        return RawPOExtraction.model_validate_json(msg.content or "{}"), in_tok, out_tok


# --- Offline Deterministic Mock Transcriber (reads ONLY doc.source_text, never truth.json!) ---

_MONEY_VAL_RE = r"[\$£€]?\(?-?\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{2})?\)?|[\$£€]?\d+(?:[.,]\d{1,4})?"
_UOM_WORDS = (
    r"CASES|CASE|CTNS|CTN|CARTONS|CARTON|BOXES|BOX|BX|CS|EACH|EA|PCS|PC|PIECES|PIECE|"
    r"ROLLS|ROLL|RL|PACKS|PACK|PKGS|PKG|PK|BAGS|BAG|BG|PAIRS|PAIR|PR|DOZENS|DOZEN|DOZ|DZ|"
    r"GALLONS|GALLON|GAL|FEET|FOOT|FT|PALLETS|PALLET|PLT|PL|BUNDLES|BUNDLE|BDL|TUBES|TUBE|"
    r"BOTTLES|BOTTLE|BTL|DRUMS|DRUM|PAILS|PAIL|UNITS|UNIT|M|C"
)
_EMAIL_LINE_RE = re.compile(
    rf"^(?:[-*•]\s*|\d+[.)]\s*)?"
    rf"(?:(?:send|order|need|please\s+send|add|plus)\s+)?"
    rf"(?P<qty>\d+(?:\.\d+)?)\s*"
    rf"(?P<uom>{_UOM_WORDS})\b\.?\s*"
    rf"(?:of\s+)?"
    rf"(?P<rest>.+)$",
    re.IGNORECASE,
)
_CODE_PREFIX_RE = re.compile(
    r"^(?:(?:SKU|PN|P/N|PART|ITEM)[:#\s]*)?([A-Z]{2,6}[-_]?[A-Z0-9]{2,10}(?:-[A-Z0-9]{1,6}){0,3}|\d{12,14})(?:\s*[-–—:,]?\s+|\s*$)(.*)$"
)
_AT_PRICE_RE = re.compile(
    r"(?:@|at)\s*([\$£€]?\d+(?:[.,]\d{2,4})?)(?:\s*/\s*(?:1000|100|M|C|[A-Za-z]+))?(?:\s*(?:=|total[:\s]*)\s*([\$£€]?\d[\d.,]*))?",
    re.IGNORECASE,
)


def _ev(val: str | None, snippet: str | None = None) -> EvidenceField:
    if val is None or not str(val).strip():
        return EvidenceField()
    v = str(val).strip()
    return EvidenceField(value=v, evidence=(snippet or v).strip())


class MockLLMClient(BaseLLMClient):
    """Honest local transcriber for zero-cost offline dev/eval before a paid API key is added.

    Reads ONLY `doc.source_text` (never peeks at ground truth) and produces verbatim `{value, evidence}`
    pairs. Intentionally does NOT fix math, does NOT invent missing fields, and does NOT map SKUs.
    """

    provider_name = "mock"

    def __init__(self, fail_primary_once: bool = False) -> None:
        self.fail_primary_once = fail_primary_once
        self._failed_hashes: set[str] = set()

    def transcribe(
        self,
        doc: IngestedDocument,
        model: str,
        header_only: bool = False,
    ) -> tuple[RawPOExtraction, int, int]:
        # Optional simulation hook for unit-testing escalation ladder
        if self.fail_primary_once and "lite" in model and doc.content_hash not in self._failed_hashes:
            self._failed_hashes.add(doc.content_hash)
            return RawPOExtraction(), 120, 15

        text = doc.header_text_for_llm if (header_only and doc.header_text_for_llm) else doc.source_text
        extraction = self._parse_document_text(text, doc.input_type, header_only=header_only)
        # Estimate realistic token counts for reporting
        in_tokens = max(50, len(text) // 4)
        out_tokens = max(40, len(extraction.model_dump_json()) // 4)
        return extraction, in_tokens, out_tokens

    def _parse_document_text(self, text: str, input_type: str, header_only: bool = False) -> RawPOExtraction:
        lines_raw = [ln.rstrip() for ln in text.splitlines()]
        ex = RawPOExtraction()

        # 1. Header extraction (verbatim snippets)
        self._extract_headers(lines_raw, text, ex)
        if header_only:
            return ex

        # 2. Line extraction depending on document layout
        if input_type == "email":
            ex.lines = self._extract_email_lines(lines_raw)
        else:
            parsed_table = self._extract_tabular_lines(lines_raw)
            if parsed_table:
                ex.lines = parsed_table
            else:
                ex.lines = self._extract_email_lines(lines_raw)

        # 3. Document totals (Subtotal / Tax / Freight / Total)
        self._extract_totals(lines_raw, ex)
        return ex

    def _extract_headers(self, lines: list[str], full_text: str, ex: RawPOExtraction) -> None:
        def _first_match(pattern: str, flags: int = re.IGNORECASE) -> re.Match[str] | None:
            return re.search(pattern, full_text, flags)

        # PO Number (horizontal whitespace only so title "PURCHASE ORDER\n..." never captures next line)
        m = _first_match(
            r"(?:P\.?O\.?[ \t]*(?:Number|No\.?|#)|Purchase[ \t]+Order[ \t]*(?:Number|No\.?|#|:)|Order[ \t]*(?:No\.?|#))"
            r"[ \t]*[:#]?[ \t]*((?=[A-Z0-9\-/_]*\d)[A-Z0-9][A-Z0-9\-/_]{2,24})"
        )
        if m:
            ex.po_number = _ev(m.group(1), m.group(0))

        # Order Date
        m = _first_match(r"(?:Order[ \t]*Date|P\.?O\.?[ \t]*Date|Date[ \t]+Issued|Date)[ \t]*:[ \t]*([A-Za-z0-9,/\-. ]{6,22}?)(?:[ \t]{2,}|\n|\||$)")
        if m:
            ex.order_date = _ev(m.group(1).strip(), m.group(0).strip())

        # Requested Ship Date
        m = _first_match(r"(?:Req(?:uested)?\.?[ \t]*(?:Ship|Delivery)[ \t]*Date|Ship[ \t]*Date|Delivery[ \t]*Date|Need(?:ed)?[ \t]*By|Deliver[ \t]*By)[ \t]*:[ \t]*([A-Za-z0-9,/\-. ]{6,22}?)(?:[ \t]{2,}|\n|\||$)")
        if m:
            ex.requested_ship_date = _ev(m.group(1).strip(), m.group(0).strip())

        # Customer / Buyer
        m = _first_match(r"(?:Customer|Buyer|Company|Sold[ \t]+To|Account)[ \t]*:[ \t]*([^\n|]{2,70}?)(?:[ \t]{2,}|\n|\||$)")
        if m:
            ex.customer_name = _ev(m.group(1).strip(), m.group(0).strip())
        else:
            m_from = _first_match(r"^From[ \t]*:[ \t]*([^<\n]{2,60})", re.IGNORECASE | re.MULTILINE)
            if m_from:
                ex.customer_name = _ev(m_from.group(1).strip(), m_from.group(0).strip())

        # Ship Via
        m = _first_match(r"(?:Ship[ \t]+Via|Carrier|Shipping[ \t]+Method)[ \t]*:[ \t]*([^\n|]{2,45}?)(?:[ \t]{2,}|\n|\||$)")
        if m:
            ex.ship_via = _ev(m.group(1).strip(), m.group(0).strip())

        # Ship To (inline OR multi-line address block)
        m = _first_match(r"(?:Ship[ \t]*To|Deliver[ \t]*To|Shipping[ \t]+Address)[ \t]*:[ \t]*([^\n|]+)")
        if m:
            first_part = m.group(1).strip()
            # Avoid accidentally swallowing a side-by-side column separated by wide spacing
            first_part = re.split(r"\s{3,}(?:Bill\s*To|P\.?O\.?|Date|Ship\s+Via|Order\s+Date)", first_part, flags=re.I)[0].strip()
            if first_part and first_part.lower() not in ("n/a", "tbd", "none"):
                # Check if next line is continuation of address (city/state/zip)
                idx_line = None
                for i, ln in enumerate(lines):
                    if first_part in ln:
                        idx_line = i
                        break
                addr_parts = [first_part]
                ev_parts = [m.group(0).strip()]
                if idx_line is not None and idx_line + 1 < len(lines):
                    nxt = lines[idx_line + 1].strip()
                    nxt_clean = re.split(r"\s{3,}", nxt)[0].strip()
                    if (
                        nxt_clean
                        and not re.match(r"^(?:Line|Item|Qty|Part|SKU|Description|Bill\s*To|P\.?O\.?|Order\s+Date|Ship\s+Via|Notes|---)", nxt_clean, re.I)
                        and (re.search(r"\b\d{5}\b", nxt_clean) or re.search(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", nxt_clean, re.I) or "," in nxt_clean)
                    ):
                        addr_parts.append(nxt_clean)
                        ev_parts.append(nxt_clean)
                full_addr = ", ".join(addr_parts) if len(addr_parts) > 1 and not addr_parts[0].endswith(",") else " ".join(addr_parts)
                # Use first_part as evidence if multiline broke verbatim continuity, else full snippet
                if len(addr_parts) == 1:
                    ex.ship_to = _ev(first_part, first_part)
                else:
                    # Verify verbatim substring in normalized source text
                    joined_space = " ".join(addr_parts)
                    if joined_space.lower() in re.sub(r"\s+", " ", full_text).lower():
                        ex.ship_to = _ev(joined_space, joined_space)
                    else:
                        ex.ship_to = _ev(first_part, first_part)
        else:
            # Check standalone "Ship To:" line with address starting on next line
            for i, ln in enumerate(lines):
                if re.match(r"^\s*(?:Ship\s*To|Deliver\s*To)\s*:?\s*$", ln, re.I):
                    collected: list[str] = []
                    for j in range(i + 1, min(len(lines), i + 4)):
                        cand = lines[j].strip()
                        if not cand or re.match(r"^(?:Line|Item|Part|Qty|SKU|Description|Bill\s*To|Notes|---)", cand, re.I):
                            break
                        collected.append(cand)
                    if collected:
                        joined = " ".join(collected)
                        ex.ship_to = _ev(joined, joined)
                    break

        # Currency
        if "GBP" in full_text or "£" in full_text:
            ex.currency = _ev("GBP", "GBP" if "GBP" in full_text else "£")
        elif "EUR" in full_text or "€" in full_text:
            ex.currency = _ev("EUR", "EUR" if "EUR" in full_text else "€")
        elif "USD" in full_text or "$" in full_text:
            ex.currency = _ev("USD", "USD" if "USD" in full_text else "$")

    def _extract_totals(self, lines: list[str], ex: RawPOExtraction) -> None:
        for ln in lines:
            s = ln.strip()
            if not s:
                continue
            m = re.search(rf"\bSub[\s-]*total\s*[: ]+\s*({_MONEY_VAL_RE})\b", s, re.I)
            if m and not ex.subtotal.value:
                ex.subtotal = _ev(m.group(1), m.group(0))
                continue
            m = re.search(rf"\b(?:Sales\s+)?(?:Tax|VAT)\s*[: ]+\s*({_MONEY_VAL_RE})\b", s, re.I)
            if m and not ex.tax.value:
                ex.tax = _ev(m.group(1), m.group(0))
                continue
            m = re.search(rf"\b(?:Freight|Shipping)\s*[: ]+\s*({_MONEY_VAL_RE})\b", s, re.I)
            if m and not ex.freight.value:
                ex.freight = _ev(m.group(1), m.group(0))
                continue
            m = re.search(rf"(?:^|\s)(?:Grand\s+|Order\s+|PO\s+)?Total(?:\s+Due|\s+Amount)?\s*[: ]+\s*({_MONEY_VAL_RE})\b", s, re.I)
            if m and not ex.total.value and "sub" not in s.lower().split("total")[0][-6:]:
                ex.total = _ev(m.group(1), m.group(0))

    def _extract_tabular_lines(self, lines: list[str]) -> list[RawLineItem]:
        """Parse tabular PO rows from digital PDFs and OCR'd scanned PDFs."""
        header_idx: int | None = None
        for i, ln in enumerate(lines):
            low = ln.lower()
            has_qty = any(k in low for k in ("qty", "quantity", "ord"))
            has_item = any(k in low for k in ("description", "item", "part", "sku", "product"))
            if has_qty and has_item:
                header_idx = i
                break

        if header_idx is None:
            return []

        items: list[RawLineItem] = []
        # Detect whether table header has explicit Part/SKU column and Basis column
        hdr_low = lines[header_idx].lower()
        has_basis_col = any(k in hdr_low for k in ("basis", "per"))

        for ln in lines[header_idx + 1 :]:
            s = ln.strip()
            if not s:
                continue
            if re.match(r"^(?:sub[\s-]*total|tax|vat|freight|shipping|grand\s+total|order\s+total|total\b|notes?:|special\s+instructions|terms|authorized|thank\s+you)", s, re.I):
                break
            if set(s) <= {"-", "_", "=", "|", " "}:
                continue

            # Split columns by pipe or 2+ spaces first
            cols = [c.strip() for c in re.split(r"\s*\|\s*|\s{2,}", s) if c.strip()]
            parsed_line = self._parse_table_row(s, cols, len(items) + 1, has_basis_col)
            if parsed_line is not None:
                items.append(parsed_line)

        return items

    def _parse_table_row(
        self,
        raw_row: str,
        cols: list[str],
        default_line_no: int,
        has_basis_col: bool,
    ) -> RawLineItem | None:
        # Try structured column parse when >= 4 columns separated cleanly
        # Pattern of rightmost numeric/UoM columns: ... [qty] [uom] [unit_price] ([basis]) [line_total]
        # Works even when OCR merges adjacent cells into fewer spaces by regex-matching from the right!
        row = raw_row.strip()

        # Optional leading line number (1, 2, 01, 1.)
        line_no = default_line_no
        m_lno = re.match(r"^(\d{1,2})\.?\s+(.*)$", row)
        body = row
        if m_lno and len(cols) >= 4:
            # Make sure leading number isn't the qty itself (check if another qty appears later)
            cand_rest = m_lno.group(2).strip()
            if re.search(rf"\b\d+(?:\.\d+)?\s+(?:{_UOM_WORDS})\b", cand_rest, re.I):
                line_no = int(m_lno.group(1))
                body = cand_rest

        # Match right-hand numeric tail: qty + uom + unit_price + optional basis + line_total
        tail_priced = re.search(
            rf"(?P<qty>-?\d+(?:[.,]\d+)?)\s+"
            rf"(?P<uom>[A-Za-z]{{1,8}})\s+"
            rf"(?P<price>[\$£€]?\d[\d.,]*)"
            rf"(?:\s*/\s*(?P<basis_slash>1000|100|M|C)|\s+(?P<basis_col>per\s+\d+|/1000|/100|C|M))?"
            rf"\s+(?P<total>[\$£€]?\d[\d.,]*)\s*$",
            body,
            re.IGNORECASE,
        )
        if tail_priced:
            left = body[: tail_priced.start()].strip(" |-")
            part_no, desc = self._split_part_and_desc(left)
            basis_val = tail_priced.group("basis_slash") or tail_priced.group("basis_col")
            return RawLineItem(
                line_no=line_no,
                customer_part_number=_ev(part_no) if part_no else EvidenceField(),
                description=_ev(desc) if desc else EvidenceField(),
                qty=_ev(tail_priced.group("qty"), tail_priced.group(0)),
                uom=_ev(tail_priced.group("uom"), tail_priced.group(0)),
                unit_price=_ev(tail_priced.group("price"), tail_priced.group(0)),
                price_basis=_ev(basis_val, tail_priced.group(0)) if basis_val else EvidenceField(),
                line_total=_ev(tail_priced.group("total"), tail_priced.group(0)),
            )

        # Match priced tail missing line_total: qty + uom + unit_price
        tail_unit_only = re.search(
            r"(?P<qty>-?\d+(?:[.,]\d+)?)\s+(?P<uom>[A-Za-z]{1,8})\s+(?P<price>[\$£€]\d[\d.,]*)\s*$",
            body,
            re.IGNORECASE,
        )
        if tail_unit_only:
            left = body[: tail_unit_only.start()].strip(" |-")
            part_no, desc = self._split_part_and_desc(left)
            return RawLineItem(
                line_no=line_no,
                customer_part_number=_ev(part_no) if part_no else EvidenceField(),
                description=_ev(desc) if desc else EvidenceField(),
                qty=_ev(tail_unit_only.group("qty"), tail_unit_only.group(0)),
                uom=_ev(tail_unit_only.group("uom"), tail_unit_only.group(0)),
                unit_price=_ev(tail_unit_only.group("price"), tail_unit_only.group(0)),
            )

        # Match unpriced tail: qty + uom at end
        tail_unpriced = re.search(
            rf"(?P<qty>-?\d+(?:[.,]\d+)?)\s+(?P<uom>{_UOM_WORDS})\s*$",
            body,
            re.IGNORECASE,
        )
        if tail_unpriced:
            left = body[: tail_unpriced.start()].strip(" |-")
            part_no, desc = self._split_part_and_desc(left)
            return RawLineItem(
                line_no=line_no,
                customer_part_number=_ev(part_no) if part_no else EvidenceField(),
                description=_ev(desc) if desc else EvidenceField(),
                qty=_ev(tail_unpriced.group("qty"), tail_unpriced.group(0)),
                uom=_ev(tail_unpriced.group("uom"), tail_unpriced.group(0)),
            )

        # Missing qty row (e.g. "PART-100  Widget Description  CS  $10.00  $100.00")
        if len(cols) >= 3 and re.search(r"[\$£€]\d", cols[-1]):
            part_no, desc = self._split_part_and_desc(cols[0] + (" " + cols[1] if len(cols) > 3 else ""))
            return RawLineItem(
                line_no=line_no,
                customer_part_number=_ev(part_no) if part_no else EvidenceField(),
                description=_ev(desc) if desc else EvidenceField(),
                line_total=_ev(cols[-1]),
            )

        return None

    def _split_part_and_desc(self, left: str) -> tuple[str | None, str | None]:
        left = left.strip()
        if not left:
            return None, None
        # Split on double space or pipe first
        parts = [p.strip() for p in re.split(r"\s*\|\s*|\s{2,}", left) if p.strip()]
        if len(parts) >= 2:
            cand_code = parts[0]
            if re.match(r"^[A-Z0-9][A-Z0-9\-_/.]{2,24}$", cand_code) and any(ch.isdigit() for ch in cand_code):
                return cand_code, " ".join(parts[1:])
        m = _CODE_PREFIX_RE.match(left)
        if m and any(ch.isdigit() for ch in m.group(1)):
            return m.group(1).strip(), (m.group(2).strip() or None)
        return None, left

    def _extract_email_lines(self, lines: list[str]) -> list[RawLineItem]:
        items: list[RawLineItem] = []
        for ln in lines:
            s = ln.strip()
            if not s:
                continue
            if re.match(r"^(?:Subject|From|To|Date|PO|P\.?O\.?|Order\s*#|Ship\s*To|Deliver\s*To|Bill\s*To|Ship\s*Via|Req(?:uested)?|Subtotal|Tax|Freight|Total|Hi\b|Hello\b|Hey\b)", s, re.I):
                continue

            m = _EMAIL_LINE_RE.match(s)
            if m:
                qty_s = m.group("qty")
                uom_s = m.group("uom")
                rest = m.group("rest").strip()

                unit_price_f = EvidenceField()
                line_total_f = EvidenceField()
                m_pr = _AT_PRICE_RE.search(rest)
                if m_pr:
                    unit_price_f = _ev(m_pr.group(1), m_pr.group(0))
                    if m_pr.group(2):
                        line_total_f = _ev(m_pr.group(2), m_pr.group(0))
                    rest = rest[: m_pr.start()].strip(" -–—,;")

                part_no, desc = self._split_part_and_desc(rest)
                items.append(
                    RawLineItem(
                        line_no=len(items) + 1,
                        customer_part_number=_ev(part_no) if part_no else EvidenceField(),
                        description=_ev(desc) if desc else EvidenceField(),
                        qty=_ev(qty_s, s),
                        uom=_ev(uom_s, s),
                        unit_price=unit_price_f,
                        line_total=line_total_f,
                    )
                )
                continue

            # Also support "SKU-1001 x 5 CS" or "Part ABC-123: 10 boxes"
            m_alt = re.match(
                rf"^(?:[-*•]\s*|\d+[.)]\s*)?([A-Z0-9][A-Z0-9\-_]{{3,20}})\s*(?:x|qty[:\s]+|:)\s*(\d+)\s*({_UOM_WORDS})?(?:\s*[-–—]\s*(.+))?$",
                s,
                re.I,
            )
            if m_alt and any(ch.isdigit() for ch in m_alt.group(1)):
                items.append(
                    RawLineItem(
                        line_no=len(items) + 1,
                        customer_part_number=_ev(m_alt.group(1), s),
                        description=_ev(m_alt.group(4), s) if m_alt.group(4) else EvidenceField(),
                        qty=_ev(m_alt.group(2), s),
                        uom=_ev(m_alt.group(3), s) if m_alt.group(3) else EvidenceField(),
                    )
                )

        return items


def build_llm_client(settings: Settings) -> BaseLLMClient:
    """Instantiate configured LLM client (gemini, openai, or offline mock)."""
    if settings.llm_provider == "gemini":
        if not settings.gemini_api_key:
            raise RuntimeError("ORDERDESK_LLM_PROVIDER=gemini requires ORDERDESK_GEMINI_API_KEY.")
        return GeminiLLMClient(api_key=settings.gemini_api_key)
    if settings.llm_provider == "openai":
        if not settings.openai_api_key:
            raise RuntimeError("ORDERDESK_LLM_PROVIDER=openai requires ORDERDESK_OPENAI_API_KEY.")
        return OpenAILLMClient(
            api_key=settings.openai_api_key,
            base_url=settings.resolved_openai_base_url,
            vision_model=settings.resolved_openai_vision_model,
        )
    return MockLLMClient()


def _needs_escalation(extraction: RawPOExtraction, source_text: str) -> bool:
    """PLAN.md §2 Escalation ladder structural checks:
    Escalate once from Flash-Lite to Flash if:
    1. No lines found, OR
    2. Evidence missing/unverified on >50% of lines, OR
    3. Math broken on >50% of priced lines (and >= 2 priced lines, or 1 broken line on OCR/scan).
    """
    if len(extraction.lines) == 0:
        return True

    unverified_lines = 0
    priced_lines = 0
    broken_math_lines = 0

    for ln in extraction.lines:
        # Check core fields for verbatim evidence
        ev_fail = False
        for fld in (ln.customer_part_number, ln.description, ln.qty, ln.unit_price, ln.line_total):
            if fld.value and verify_evidence_in_source(fld.value, fld.evidence, source_text) is not None:
                ev_fail = True
                break
        if ev_fail:
            unverified_lines += 1

        if ln.qty.value and ln.unit_price.value and ln.line_total.value:
            priced_lines += 1
            q = parse_number(ln.qty.value).value
            p = parse_number(ln.unit_price.value).value
            t = parse_number(ln.line_total.value).value
            b = parse_price_basis(ln.price_basis.value)
            if q is not None and p is not None and t is not None and q > 0:
                if not check_line_math(q, p, t, price_basis=b):
                    broken_math_lines += 1

    if unverified_lines > len(extraction.lines) / 2.0:
        return True
    if priced_lines > 0 and broken_math_lines > priced_lines / 2.0:
        return True
    return False


def transcribe_with_escalation(
    doc: IngestedDocument,
    settings: Settings,
    cache: ResponseCache,
    spend_guard: SpendGuard,
    llm_client: BaseLLMClient | None = None,
    demo_slug: str = "default",
    is_prospect_data: bool = False,
    bypass_cache: bool = False,
    header_only: bool = False,
) -> TranscriptionResult:
    """Run LLM transcription with response caching, spend guard, data policy, and 1-step escalation."""
    client = llm_client or build_llm_client(settings)

    if client.provider_name == "openai":
        is_groq = bool(getattr(client, "is_groq", False))
        primary_model = settings.openai_primary_model
        escalation_model = settings.openai_escalation_model
        if is_groq and primary_model == "gpt-6-luna":
            primary_model = "openai/gpt-oss-20b"
        elif settings.strict_zdr and not is_groq and primary_model == "gpt-6-luna":
            primary_model = "gpt-4o-mini"
        if is_groq and escalation_model == "gpt-5.4-mini":
            escalation_model = "openai/gpt-oss-120b"
        tier = "free" if is_groq and settings.strict_zdr else "paid"
    elif client.provider_name == "gemini":
        primary_model = settings.primary_model
        escalation_model = settings.escalation_model
        tier = settings.gemini_tier
    else:
        primary_model = "mock-flash-lite"
        escalation_model = "mock-flash"
        tier = "free"

    # Enforce data policy before ANY API call
    spend_guard.enforce_data_policy(
        client.provider_name,
        tier,
        is_prospect_data=is_prospect_data,
        base_url=getattr(client, "base_url", None),
    )

    scope = "header" if header_only else "po"
    total_cost = Decimal("0.000000")
    total_in = 0
    total_out = 0

    def _run_model(model: str, purpose: str) -> tuple[RawPOExtraction, bool, int, int, Decimal]:
        key = cache.make_key(doc.content_hash, PROMPT_VERSION, model, scope=scope)
        cached = cache.get(key, bypass=bypass_cache)
        if cached is not None:
            return (
                RawPOExtraction.model_validate(cached.payload),
                True,
                cached.input_tokens,
                cached.output_tokens,
                Decimal("0.000000"),
            )

        # Estimate input tokens conservatively for pre-call budget check
        est_in = max(500, len(doc.source_text) // 3 + (1500 * len(doc.page_images)))
        spend_guard.check_can_spend(model=model, estimated_input_tokens=est_in, estimated_output_tokens=1000, tier=tier)

        extraction, in_tok, out_tok = client.transcribe(doc, model=model, header_only=header_only)
        cost = spend_guard.record_usage(
            provider=client.provider_name,
            model=model,
            tier=tier,
            purpose=purpose,
            input_tokens=in_tok,
            output_tokens=out_tok,
            demo_slug=demo_slug,
            doc_hash=doc.content_hash,
        )
        cache.put(
            cache_key=key,
            prompt_version=PROMPT_VERSION,
            model=model,
            payload=extraction.model_dump(),
            input_tokens=in_tok,
            output_tokens=out_tok,
        )
        return extraction, False, in_tok, out_tok, cost

    # Step 1: Primary (Flash-Lite)
    ext1, from_cache1, in1, out1, cost1 = _run_model(primary_model, purpose=f"transcribe_{scope}_primary")
    total_cost += cost1
    total_in += in1
    total_out += out1

    # Step 2: Escalate ONCE to Flash if structural checks fail (skip for header-only sheet call)
    if not header_only and escalation_model != primary_model and _needs_escalation(ext1, doc.source_text):
        logger.info("Escalating %s from %s -> %s after structural failure", doc.filename, primary_model, escalation_model)
        ext2, from_cache2, in2, out2, cost2 = _run_model(escalation_model, purpose=f"transcribe_{scope}_escalated")
        total_cost += cost2
        total_in += in2
        total_out += out2
        # Prefer escalated result if it found at least as many lines
        best = ext2 if len(ext2.lines) >= len(ext1.lines) else ext1
        return TranscriptionResult(
            extraction=best,
            model_used=escalation_model,
            escalated=True,
            from_cache=(from_cache1 and from_cache2),
            input_tokens=total_in,
            output_tokens=total_out,
            cost_usd=total_cost,
        )

    return TranscriptionResult(
        extraction=ext1,
        model_used=primary_model,
        escalated=False,
        from_cache=from_cache1,
        input_tokens=total_in,
        output_tokens=total_out,
        cost_usd=total_cost,
    )
