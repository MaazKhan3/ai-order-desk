"""Digital PDF ingestion via pdfplumber (MIT) + pypdfium2 page rendering (PLAN.md §2)."""

from __future__ import annotations

import io
import re

import pdfplumber
import pypdfium2 as pdfium

from orderdesk.extract.schema import SourceHighlight
from orderdesk.ingest.detect import IngestedDocument, WordBox, sha256_bytes


def render_pdf_pages_png(pdf_bytes: bytes, dpi: int = 150) -> list[bytes]:
    """Render each PDF page to PNG bytes using pypdfium2 (Apache/BSD, no AGPL)."""
    doc = pdfium.PdfDocument(pdf_bytes)
    scale = dpi / 72.0
    images: list[bytes] = []
    try:
        for idx in range(len(doc)):
            page = doc[idx]
            bitmap = page.render(scale=scale)
            pil_img = bitmap.to_pil()
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            images.append(buf.getvalue())
            page.close()
    finally:
        doc.close()
    return images


def build_word_box_highlighter(word_boxes: list[WordBox]):
    """Build a highlight resolver that locates an evidence snippet's word bounding-box union."""
    norm_tokens = [re.sub(r"[^a-z0-9]+", "", wb.text.lower()) for wb in word_boxes]

    def resolve(snippet: str) -> SourceHighlight | None:
        if not snippet or not word_boxes:
            return None
        q_tokens = [re.sub(r"[^a-z0-9]+", "", tok.lower()) for tok in snippet.split()]
        q_tokens = [t for t in q_tokens if t]
        if not q_tokens:
            return None

        n = len(q_tokens)
        best_span: list[WordBox] | None = None

        # Exact contiguous token sequence search first
        for i in range(len(norm_tokens) - n + 1):
            if norm_tokens[i : i + n] == q_tokens:
                best_span = word_boxes[i : i + n]
                break

        # Substring fallback on single or multi-token snippet
        if best_span is None:
            joined_q = "".join(q_tokens)
            for i in range(len(norm_tokens)):
                acc = ""
                for j in range(i, min(len(norm_tokens), i + n + 3)):
                    acc += norm_tokens[j]
                    if joined_q in acc:
                        best_span = word_boxes[i : j + 1]
                        break
                if best_span is not None:
                    break

        if not best_span:
            return None

        page = best_span[0].page
        same_page = [wb for wb in best_span if wb.page == page]
        x0 = min(wb.bbox[0] for wb in same_page)
        y0 = min(wb.bbox[1] for wb in same_page)
        x1 = max(wb.bbox[2] for wb in same_page)
        y1 = max(wb.bbox[3] for wb in same_page)
        return SourceHighlight(
            kind="pdf_bbox",
            page=page,
            bbox=[round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
            snippet=snippet,
        )

    return resolve


def ingest_digital_pdf(
    pdf_bytes: bytes,
    filename: str = "po.pdf",
    render_images: bool = False,
) -> IngestedDocument:
    """Extract layout-preserving lines and normalized word bounding boxes from a digital PDF."""
    word_boxes: list[WordBox] = []
    page_texts: list[str] = []

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page_idx, page in enumerate(pdf.pages, start=1):
            pw = float(page.width or 1.0)
            ph = float(page.height or 1.0)
            words = page.extract_words(
                x_tolerance=3,
                y_tolerance=3,
                keep_blank_chars=False,
                use_text_flow=False,
            ) or []
            # Sort by line bucket (top rounded to 4pt) then x0 for clean layout-preserving text
            words.sort(key=lambda w: (round(float(w["top"]) / 4.0), float(w["x0"])))

            lines_by_y: list[list[dict]] = []
            for w in words:
                word_boxes.append(
                    WordBox(
                        page=page_idx,
                        text=str(w["text"]),
                        bbox=[
                            float(w["x0"]) / pw,
                            float(w["top"]) / ph,
                            float(w["x1"]) / pw,
                            float(w["bottom"]) / ph,
                        ],
                    )
                )
                if not lines_by_y or abs(float(w["top"]) - float(lines_by_y[-1][0]["top"])) > 5.0:
                    lines_by_y.append([w])
                else:
                    lines_by_y[-1].append(w)

            rendered_lines: list[str] = []
            for ln_words in lines_by_y:
                ln_words.sort(key=lambda w: float(w["x0"]))
                # Preserve visual column gaps with double spaces
                parts = [str(ln_words[0]["text"])]
                for prev, curr in zip(ln_words, ln_words[1:]):
                    gap = float(curr["x0"]) - float(prev["x1"])
                    parts.append("  " if gap > 14.0 else " ")
                    parts.append(str(curr["text"]))
                rendered_lines.append("".join(parts))

            page_texts.append("\n".join(rendered_lines))

    full_text = "\n\n".join(page_texts)
    page_images = render_pdf_pages_png(pdf_bytes, dpi=150) if render_images else []

    return IngestedDocument(
        input_type="digital_pdf",
        filename=filename,
        content_hash=sha256_bytes(pdf_bytes),
        source_text=full_text,
        page_images=page_images,
        word_boxes=word_boxes,
        ocr_tokens=None,
        ocr_backend=None,
        needs_llm_for_lines=True,
        needs_llm_for_header=True,
        highlight_resolver=build_word_box_highlighter(word_boxes),
        metadata={"page_count": len(page_texts)},
    )
