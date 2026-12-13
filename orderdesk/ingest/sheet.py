"""Deterministic-first Excel (.xlsx) and CSV ingestion with cell-reference evidence (PLAN.md §2)."""

from __future__ import annotations

import csv
import io
import re
from typing import Any

import charset_normalizer
import openpyxl
from openpyxl.utils import get_column_letter

from orderdesk.extract.schema import EvidenceField, RawLineItem, RawPOExtraction, SourceHighlight
from orderdesk.ingest.detect import IngestedDocument, sha256_bytes

# Deterministic column synonym sets
COLUMN_SYNONYMS: dict[str, set[str]] = {
    "line_no": {"line", "line #", "line no", "ln", "#", "item #", "no", "no."},
    "customer_part_number": {
        "sku", "item", "item code", "item number", "item no", "part", "part #",
        "part no", "part number", "part num", "product code", "code", "catalog #",
        "cust part", "customer part", "customer part #", "buyer part", "mpn", "upc", "gtin", "material",
    },
    "description": {
        "description", "desc", "item description", "product", "product description",
        "product name", "item name", "particulars", "details", "name",
    },
    "qty": {
        "qty", "quantity", "ord qty", "order qty", "ordered", "qty ordered",
        "order quantity", "units", "count", "qnty",
    },
    "uom": {"uom", "u/m", "unit", "unit of measure", "units/pack", "pack", "um"},
    "unit_price": {
        "unit price", "price", "rate", "unit cost", "cost", "net price",
        "each price", "unit rate", "price/unit",
    },
    "price_basis": {"basis", "price basis", "per", "pricing unit"},
    "line_total": {
        "total", "line total", "ext", "ext price", "ext. price", "extended",
        "extended price", "amount", "line amount", "net amount", "subtotal",
    },
}

HEADER_LABEL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("po_number", re.compile(r"^(?:p\.?o\.?\s*(?:#|no\.?|number)?|purchase\s+order(?:\s*(?:#|no\.?|number))?|order\s*(?:#|no\.?))[:\s]*$", re.I)),
    ("order_date", re.compile(r"^(?:order\s+date|po\s+date|date|issued)[:\s]*$", re.I)),
    ("requested_ship_date", re.compile(r"^(?:req(?:uested)?\.?\s*(?:ship|delivery)\s*date|ship\s*date|delivery\s*date|needed\s*by|due\s*date)[:\s]*$", re.I)),
    ("customer_name", re.compile(r"^(?:customer|buyer|company|sold\s+to|from|account)[:\s]*$", re.I)),
    ("ship_to", re.compile(r"^(?:ship\s*to|deliver\s*to|shipping\s+address|delivery\s+address)[:\s]*$", re.I)),
    ("bill_to", re.compile(r"^(?:bill\s*to|billing\s+address|invoice\s+to)[:\s]*$", re.I)),
    ("ship_via", re.compile(r"^(?:ship\s*via|carrier|shipping\s+method|freight\s+terms)[:\s]*$", re.I)),
    ("currency", re.compile(r"^(?:currency|curr)[:\s]*$", re.I)),
    ("notes", re.compile(r"^(?:notes|comments|special\s+instructions|instructions)[:\s]*$", re.I)),
]

TOTAL_LABEL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("subtotal", re.compile(r"\bsub[\s-]*total\b", re.I)),
    ("tax", re.compile(r"\b(?:sales\s+)?(?:tax|vat)\b", re.I)),
    ("freight", re.compile(r"\b(?:freight|shipping|delivery\s+fee|handling)\b", re.I)),
    ("total", re.compile(r"^(?:grand\s+|order\s+|po\s+)?total(?:\s+amount|\s+due)?[:\s]*$", re.I)),
]


def _cell_ref(sheet_name: str, row_idx_1: int, col_idx_1: int) -> str:
    return f"{sheet_name}!{get_column_letter(col_idx_1)}{row_idx_1}"


def _norm_header(val: str) -> str:
    return re.sub(r"\s+", " ", val.strip().lower()).rstrip(":")


def _match_column_role(header_val: str) -> str | None:
    norm = _norm_header(header_val)
    if not norm:
        return None
    for role, synonyms in COLUMN_SYNONYMS.items():
        if norm in synonyms:
            return role
    # Partial checks for compound headers like "Unit Price ($)" or "Qty Ordered"
    clean = re.sub(r"\([^)]*\)", "", norm).strip()
    for role, synonyms in COLUMN_SYNONYMS.items():
        if clean in synonyms:
            return role
    return None


def _load_xlsx_grid(content_bytes: bytes) -> tuple[str, list[list[str]]]:
    wb = openpyxl.load_workbook(io.BytesIO(content_bytes), data_only=True)
    ws = wb.active
    sheet_name = ws.title or "Sheet1"

    # Unmerge cells into a virtual grid, propagating top-left value across merged range
    max_r = min(ws.max_row or 0, 500)
    max_c = min(ws.max_column or 0, 40)
    grid: list[list[str]] = [["" for _ in range(max_c)] for _ in range(max_r)]

    for r in range(1, max_r + 1):
        for c in range(1, max_c + 1):
            v = ws.cell(r, c).value
            grid[r - 1][c - 1] = "" if v is None else str(v).strip()

    for mrange in ws.merged_cells.ranges:
        top_val = grid[mrange.min_row - 1][mrange.min_col - 1] if mrange.min_row <= max_r and mrange.min_col <= max_c else ""
        # Propagate only horizontally for header metadata or first row; keep top-left clean
        if top_val:
            for r in range(mrange.min_row, min(mrange.max_row, max_r) + 1):
                for c in range(mrange.min_col, min(mrange.max_col, max_c) + 1):
                    if not grid[r - 1][c - 1]:
                        grid[r - 1][c - 1] = top_val if r == mrange.min_row and c == mrange.min_col else ""

    return sheet_name, grid


def _load_csv_grid(content_bytes: bytes, filename: str) -> tuple[str, list[list[str]]]:
    detected = charset_normalizer.from_bytes(content_bytes).best()
    text = str(detected) if detected is not None else content_bytes.decode("utf-8", errors="replace")
    text = text.lstrip("\ufeff")

    # Sniff delimiter (supports ',', ';', '\t')
    sample = "\n".join(text.splitlines()[:25])
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        # Count occurrences across first 10 lines
        counts = {d: sample.count(d) for d in (",", ";", "\t")}
        best_d = max(counts, key=counts.get)
        if counts[best_d] > 0:
            delimiter = best_d

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows: list[list[str]] = []
    max_c = 0
    for idx, row in enumerate(reader):
        if idx >= 500:
            break
        cleaned = [cell.strip() for cell in row]
        max_c = max(max_c, len(cleaned))
        rows.append(cleaned)
    for row in rows:
        if len(row) < max_c:
            row.extend([""] * (max_c - len(row)))
    return "CSV", rows


def _find_header_row(grid: list[list[str]]) -> tuple[int | None, dict[str, int]]:
    """Scan the first 30 rows for the row with the highest number of recognized PO column names."""
    best_row: int | None = None
    best_map: dict[str, int] = {}

    for r_idx in range(min(30, len(grid))):
        col_map: dict[str, int] = {}
        for c_idx, cell in enumerate(grid[r_idx]):
            role = _match_column_role(cell)
            if role and role not in col_map:
                col_map[role] = c_idx
        if len(col_map) > len(best_map):
            best_row = r_idx
            best_map = col_map

    # Deterministic acceptance requires qty + (description or customer_part_number) + >= 3 mapped cols
    has_core = "qty" in best_map and ("description" in best_map or "customer_part_number" in best_map)
    if best_row is not None and has_core and len(best_map) >= 3:
        return best_row, best_map
    return None, {}


def _parse_header_kv_rows(
    sheet_name: str,
    grid: list[list[str]],
    end_row: int,
    cell_lookup: dict[str, str],
) -> dict[str, EvidenceField]:
    """Deterministically extract labeled header fields (PO #, Date, Ship To, etc.) above the table."""
    found: dict[str, EvidenceField] = {}
    for r in range(end_row):
        row = grid[r]
        for c, cell in enumerate(row):
            if not cell:
                continue
            # Inline "PO #: PO-1001" or "Ship To: 123 Main St..."
            if ":" in cell:
                left, right = cell.split(":", 1)
                left_s, right_s = left.strip(), right.strip()
                if right_s:
                    for field_name, pat in HEADER_LABEL_PATTERNS:
                        if field_name not in found and pat.match(left_s):
                            found[field_name] = EvidenceField(value=right_s, evidence=cell)
                            cell_lookup[cell] = _cell_ref(sheet_name, r + 1, c + 1)
                            break
                    continue

            # Adjacent cell "PO #" | "PO-1001"
            for field_name, pat in HEADER_LABEL_PATTERNS:
                if field_name in found:
                    continue
                if pat.match(cell):
                    # Take next non-empty cell to the right on same row
                    for c2 in range(c + 1, len(row)):
                        if row[c2]:
                            val = row[c2]
                            # For multi-line ship_to / bill_to, also inspect immediate next row same col if unlabeled
                            if field_name in ("ship_to", "bill_to") and (r + 1) < end_row:
                                next_left = grid[r + 1][c].strip()
                                next_val = grid[r + 1][c2].strip()
                                if not next_left and next_val and not any(
                                    p.match(next_val) for _, p in HEADER_LABEL_PATTERNS
                                ):
                                    val = f"{val}, {next_val}"
                            ev = f"{cell}: {val}" if val == row[c2] else val
                            found[field_name] = EvidenceField(value=val, evidence=row[c2])
                            cell_lookup[row[c2]] = _cell_ref(sheet_name, r + 1, c2 + 1)
                            break
                    break
    return found


def _extract_totals_below(
    sheet_name: str,
    grid: list[list[str]],
    start_row: int,
    cell_lookup: dict[str, str],
) -> dict[str, EvidenceField]:
    totals: dict[str, EvidenceField] = {}
    for r in range(start_row, len(grid)):
        row = grid[r]
        for c, cell in enumerate(row):
            if not cell:
                continue
            for field_name, pat in TOTAL_LABEL_PATTERNS:
                if field_name in totals:
                    continue
                if pat.search(cell):
                    # Value may be inline after ':' or in a cell to the right
                    if ":" in cell:
                        _, rhs = cell.split(":", 1)
                        if rhs.strip() and re.search(r"\d", rhs):
                            totals[field_name] = EvidenceField(value=rhs.strip(), evidence=cell)
                            cell_lookup[cell] = _cell_ref(sheet_name, r + 1, c + 1)
                            break
                    for c2 in range(c + 1, len(row)):
                        if row[c2] and re.search(r"\d", row[c2]):
                            totals[field_name] = EvidenceField(value=row[c2], evidence=row[c2])
                            cell_lookup[row[c2]] = _cell_ref(sheet_name, r + 1, c2 + 1)
                            break
    return totals


def _is_total_or_notes_row(row: list[str]) -> bool:
    joined = " ".join(c for c in row if c).strip()
    if not joined:
        return True
    first_non_empty = next((c for c in row if c), "")
    for _, pat in TOTAL_LABEL_PATTERNS:
        if pat.search(first_non_empty):
            return True
    if re.match(r"^(?:notes?|comments?|terms|special\s+instructions|thank\s+you)[:\s]", first_non_empty, re.I):
        return True
    return False


def ingest_sheet(content_bytes: bytes, filename: str = "po.xlsx", max_lines: int = 200) -> IngestedDocument:
    """Ingest XLSX or CSV deterministically first, building cell-reference highlights."""
    is_xlsx = content_bytes[:4] == b"PK\x03\x04" or filename.lower().endswith((".xlsx", ".xlsm"))
    if is_xlsx:
        sheet_name, grid = _load_xlsx_grid(content_bytes)
    else:
        sheet_name, grid = _load_csv_grid(content_bytes, filename)

    # Render full grid as clean text for evidence verification and optional LLM fallback
    text_lines: list[str] = []
    cell_lookup: dict[str, str] = {}
    for r_idx, row in enumerate(grid, start=1):
        non_empty = [(c_idx, val) for c_idx, val in enumerate(row, start=1) if val]
        if not non_empty:
            continue
        for c_idx, val in non_empty:
            cell_lookup.setdefault(val, _cell_ref(sheet_name, r_idx, c_idx))
        text_lines.append(" | ".join(val for _, val in non_empty))
    source_text = "\n".join(text_lines)

    header_row_idx, col_map = _find_header_row(grid)

    def resolve_cell_highlight(snippet: str) -> SourceHighlight | None:
        if not snippet:
            return None
        ref = cell_lookup.get(snippet)
        if not ref:
            s_low = snippet.strip().lower()
            for txt, cref in cell_lookup.items():
                if s_low in txt.lower():
                    ref = cref
                    break
        if not ref:
            return None
        return SourceHighlight(kind="sheet_cell", cell=ref, snippet=snippet)

    if header_row_idx is None:
        # Ambiguous table layout -> let LLM extract
        return IngestedDocument(
            input_type="sheet",
            filename=filename,
            content_hash=sha256_bytes(content_bytes),
            source_text=source_text,
            sheet_grid=grid,
            sheet_name=sheet_name,
            deterministic_extraction=None,
            needs_llm_for_lines=True,
            needs_llm_for_header=True,
            highlight_resolver=resolve_cell_highlight,
            metadata={"deterministic_table": False},
        )

    # Deterministic table extraction!
    header_fields = _parse_header_kv_rows(sheet_name, grid, header_row_idx, cell_lookup)
    lines: list[RawLineItem] = []
    totals_start_row = len(grid)

    for r_idx in range(header_row_idx + 1, len(grid)):
        row = grid[r_idx]
        if not any(row):
            continue
        if _is_total_or_notes_row(row):
            totals_start_row = min(totals_start_row, r_idx)
            continue

        def _get_col(role: str) -> EvidenceField:
            if role not in col_map:
                return EvidenceField()
            c_i = col_map[role]
            val = row[c_i].strip() if c_i < len(row) else ""
            if not val:
                return EvidenceField()
            cell_lookup[val] = _cell_ref(sheet_name, r_idx + 1, c_i + 1)
            return EvidenceField(value=val, evidence=val)

        part_f = _get_col("customer_part_number")
        desc_f = _get_col("description")
        qty_f = _get_col("qty")
        uom_f = _get_col("uom")
        price_f = _get_col("unit_price")
        basis_f = _get_col("price_basis")
        total_f = _get_col("line_total")
        line_no_f = _get_col("line_no")

        # Skip trailing footer/notes lines that have neither qty nor part nor price
        if not qty_f.value and not part_f.value and not price_f.value:
            # Could be a notes row below table
            if desc_f.value and len(lines) > 0:
                totals_start_row = min(totals_start_row, r_idx)
            continue

        parsed_lno: int | None = None
        if line_no_f.value and line_no_f.value.isdigit():
            parsed_lno = int(line_no_f.value)

        lines.append(
            RawLineItem(
                line_no=parsed_lno or (len(lines) + 1),
                customer_part_number=part_f,
                description=desc_f,
                qty=qty_f,
                uom=uom_f,
                unit_price=price_f,
                price_basis=basis_f,
                line_total=total_f,
            )
        )
        if len(lines) >= max_lines:
            break

    totals = _extract_totals_below(sheet_name, grid, min(totals_start_row, len(grid)), cell_lookup)
    # Also scan above header row if totals didn't catch currency
    header_fields.update(totals)

    # Detect currency symbol from price cells if not explicitly set
    if "currency" not in header_fields:
        if "€" in source_text:
            header_fields["currency"] = EvidenceField(value="EUR", evidence="€")
        elif "£" in source_text:
            header_fields["currency"] = EvidenceField(value="GBP", evidence="£")
        elif "$" in source_text:
            header_fields["currency"] = EvidenceField(value="USD", evidence="$")

    extraction = RawPOExtraction(
        po_number=header_fields.get("po_number", EvidenceField()),
        order_date=header_fields.get("order_date", EvidenceField()),
        requested_ship_date=header_fields.get("requested_ship_date", EvidenceField()),
        customer_name=header_fields.get("customer_name", EvidenceField()),
        bill_to=header_fields.get("bill_to", EvidenceField()),
        ship_to=header_fields.get("ship_to", EvidenceField()),
        ship_via=header_fields.get("ship_via", EvidenceField()),
        notes=header_fields.get("notes", EvidenceField()),
        subtotal=header_fields.get("subtotal", EvidenceField()),
        tax=header_fields.get("tax", EvidenceField()),
        freight=header_fields.get("freight", EvidenceField()),
        total=header_fields.get("total", EvidenceField()),
        currency=header_fields.get("currency", EvidenceField()),
        lines=lines,
    )

    # Header text above the table in case a small LLM call is needed for unlabeled header cells
    header_lines = [" | ".join(c for c in grid[r] if c) for r in range(header_row_idx) if any(grid[r])]
    has_key_headers = bool(extraction.po_number.value and extraction.ship_to.value)
    needs_header_llm = (not has_key_headers) and bool(header_lines)

    return IngestedDocument(
        input_type="sheet",
        filename=filename,
        content_hash=sha256_bytes(content_bytes),
        source_text=source_text,
        sheet_grid=grid,
        sheet_name=sheet_name,
        deterministic_extraction=extraction,
        needs_llm_for_lines=False,
        needs_llm_for_header=needs_header_llm,
        header_text_for_llm="\n".join(header_lines) if header_lines else None,
        highlight_resolver=resolve_cell_highlight,
        metadata={"deterministic_table": True, "header_row": header_row_idx + 1, "mapped_cols": col_map},
    )
