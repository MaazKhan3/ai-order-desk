"""Email body and .eml ingestion: strips quoted replies, signatures, and disclaimers (PLAN.md §2)."""

from __future__ import annotations

import email
import re
from dataclasses import dataclass
from email import policy

from orderdesk.extract.schema import SourceHighlight
from orderdesk.ingest.detect import IngestedDocument, sha256_bytes

_QUOTE_HEADER_RE = re.compile(
    r"^(?:"
    r"On\s+.{5,120}\s+wrote:\s*$|"
    r"-{2,}\s*Original\s+Message\s*-{2,}|"
    r"-{2,}\s*Forwarded\s+message\s*-{2,}|"
    r"From:\s+.+\nSent:\s+.+"
    r")",
    re.IGNORECASE | re.MULTILINE,
)

_SIGNATURE_CUT_RE = re.compile(
    r"^(?:"
    r"--\s*$|"
    r"_{4,}\s*$|"
    r"Sent\s+from\s+my\s+(?:iPhone|iPad|Android|Galaxy|mobile)|"
    r"CONFIDENTIALITY\s+NOTICE|"
    r"This\s+email\s+and\s+any\s+(?:files|attachments)\s+transmitted|"
    r"(?:Best\s+regards|Kind\s+regards|Warm\s+regards|Regards|Thanks|Thank\s+you|Cheers|Sincerely),?\s*$"
    r")",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass
class EmailAttachment:
    filename: str
    content_type: str
    content: bytes


def strip_email_noise(body: str) -> str:
    """Strip quoted reply chains, email signatures, and legal disclaimers cleanly."""
    text = body.replace("\r\n", "\n").replace("\r", "\n")

    # 1. Cut at quoted thread separator ("On ... wrote:", "-----Original Message-----")
    m_quote = _QUOTE_HEADER_RE.search(text)
    if m_quote:
        text = text[: m_quote.start()]

    # 2. Remove individual '>' quoted lines
    kept_lines: list[str] = []
    for ln in text.split("\n"):
        if ln.lstrip().startswith(">"):
            continue
        kept_lines.append(ln)
    text = "\n".join(kept_lines)

    # 3. Cut signature / confidentiality disclaimer block (only after first 3 non-empty lines)
    m_sig = _SIGNATURE_CUT_RE.search(text)
    if m_sig:
        before = text[: m_sig.start()].strip()
        if len([l for l in before.splitlines() if l.strip()]) >= 2:
            text = before

    return text.strip()


def extract_eml_parts(raw_bytes: bytes) -> tuple[str, dict[str, str], list[EmailAttachment]]:
    """Parse an RFC822 .eml file into (body_text, headers, attachments)."""
    msg = email.message_from_bytes(raw_bytes, policy=policy.default)
    headers = {
        "subject": str(msg.get("Subject") or "").strip(),
        "from": str(msg.get("From") or "").strip(),
        "date": str(msg.get("Date") or "").strip(),
    }

    body_parts: list[str] = []
    attachments: list[EmailAttachment] = []

    if msg.is_multipart():
        for part in msg.walk():
            disp = str(part.get_content_disposition() or "").lower()
            ctype = str(part.get_content_type() or "").lower()
            fname = part.get_filename()
            if disp == "attachment" or (fname and ctype not in ("text/plain", "text/html")):
                payload = part.get_payload(decode=True) or b""
                if payload and fname:
                    attachments.append(EmailAttachment(filename=fname, content_type=ctype, content=payload))
            elif ctype == "text/plain" and disp != "attachment":
                try:
                    body_parts.append(part.get_content())
                except Exception:
                    payload = part.get_payload(decode=True) or b""
                    body_parts.append(payload.decode("utf-8", errors="replace"))
    else:
        try:
            body_parts.append(msg.get_content())
        except Exception:
            payload = msg.get_payload(decode=True) or b""
            body_parts.append(payload.decode("utf-8", errors="replace"))

    return "\n".join(body_parts), headers, attachments


def build_email_highlighter(clean_text: str):
    """Map an evidence snippet to exact character offsets [start, end] in the cleaned email text."""
    lower_text = clean_text.lower()

    def resolve(snippet: str) -> SourceHighlight | None:
        if not snippet:
            return None
        s = snippet.strip()
        idx = clean_text.find(s)
        if idx == -1:
            idx = lower_text.find(s.lower())
        if idx == -1:
            # Whitespace-collapsed search
            pat = re.escape(re.sub(r"\s+", " ", s)).replace(r"\ ", r"\s+")
            m = re.search(pat, clean_text, re.IGNORECASE)
            if m:
                return SourceHighlight(kind="email_span", start=m.start(), end=m.end(), snippet=snippet)
            return None
        return SourceHighlight(kind="email_span", start=idx, end=idx + len(s), snippet=snippet)

    return resolve


def ingest_email(
    content_bytes: bytes | None = None,
    raw_text: str | None = None,
    filename: str = "email.txt",
) -> tuple[IngestedDocument, list[EmailAttachment]]:
    """Ingest pasted email text or an .eml file, returning cleaned document + any attachments."""
    attachments: list[EmailAttachment] = []
    headers: dict[str, str] = {}

    if content_bytes is not None and (
        filename.lower().endswith(".eml")
        or re.search(rb"^(?:From|Subject|Date|MIME-Version):", content_bytes[:1024], re.MULTILINE)
    ):
        raw_body, headers, attachments = extract_eml_parts(content_bytes)
        raw_bytes = content_bytes
    else:
        raw_body = raw_text if raw_text is not None else (content_bytes or b"").decode("utf-8", errors="replace")
        raw_bytes = raw_body.encode("utf-8")

    cleaned = strip_email_noise(raw_body)
    prefix_lines: list[str] = []
    if headers.get("subject"):
        prefix_lines.append(f"Subject: {headers['subject']}")
    if headers.get("from"):
        prefix_lines.append(f"From: {headers['from']}")
    if headers.get("date"):
        prefix_lines.append(f"Date: {headers['date']}")
    if prefix_lines:
        full_text = "\n".join(prefix_lines) + "\n\n" + cleaned
    else:
        full_text = cleaned

    doc = IngestedDocument(
        input_type="email",
        filename=filename,
        content_hash=sha256_bytes(raw_bytes),
        source_text=full_text,
        needs_llm_for_lines=True,
        needs_llm_for_header=True,
        highlight_resolver=build_email_highlighter(full_text),
        metadata={"headers": headers, "attachment_count": len(attachments)},
    )
    return doc, attachments
