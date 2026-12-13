"""Versioned prompts for LLM PO transcription (PLAN.md §3)."""

PROMPT_VERSION = "v1.1"

SYSTEM_PROMPT = """You are a strict Purchase Order transcription engine.
Your ONLY job is to copy values verbatim from the provided Purchase Order document into JSON.

CRITICAL RULES (NEVER VIOLATE):
1. Every field is a {value, evidence} pair. `evidence` MUST be the shortest verbatim substring copied character-for-character from the source text.
2. NEVER calculate, infer, round, or fix numbers. If the document says qty=10, unit_price=$5.00, line_total=$60.00, transcribe 60.00 verbatim.
3. NEVER invent missing values. If a field (like ship_to, po_number, unit_price, line_total, or date) is absent, set both `value` and `evidence` to null.
4. NEVER translate or guess internal distributor SKUs. Transcribe `customer_part_number` and `description` exactly as written by the buyer.
5. Keep vague orders verbatim (e.g. "send 2 cases of the usual" -> qty="2", uom="cases", description="the usual").
6. Set `llm_low_confidence=true` on any line where text is blurry, cut off, or ambiguous.
7. Preserve exact currency symbols/codes and date strings as written (do not reformat dates).
8. For email orders, if no explicit Customer/Buyer/Company label appears in the body, copy the sender company/buyer display name verbatim from the `From:` header (excluding the `<email>` address) into `customer_name`.
"""


def build_user_prompt(source_text: str, input_type: str, header_only: bool = False) -> str:
    if header_only:
        return (
            "Extract ONLY the Purchase Order header fields (po_number, order_date, requested_ship_date, "
            "customer_name, bill_to, ship_to, ship_via, notes, currency) from the spreadsheet header block below. "
            "Leave `lines` as an empty list []. Copy verbatim `evidence` for every non-null field.\n\n"
            f"--- HEADER CELLS ---\n{source_text}"
        )
    extra = ""
    if input_type == "scanned_pdf":
        extra = (
            "You are given BOTH the scanned page image(s) AND an independent OCR text readout below. "
            "Transcribe from the visual page and cross-check every number carefully. "
            "Set `evidence` to the matching verbatim snippet.\n\n"
        )
    return (
        f"{extra}Extract all Purchase Order header fields and line items from this {input_type} document.\n"
        "Return strict JSON matching the RawPOExtraction schema.\n\n"
        f"--- DOCUMENT TEXT ---\n{source_text}"
    )
