# PLAN.md: Stage 1 "Your PO → Your Order" 2-Minute Demo MVP

**Status:** APPROVED (5 decisions locked 2026-12-12). Phases P0–P4 in execution.
**Date:** 2026-12-12 · **Scope:** Stage 1 only (demo + 30-PO evaluation harness). **Budget:** under $25 all-in.

---

## 0. Design principles (non-negotiable)

1. **The LLM transcribes; code decides.** The LLM only reads documents and returns raw fields plus the exact source snippet for each one. **SKU matching, arithmetic, unit (UoM) conversion, date parsing, and the green/red decision are all deterministic Python.** The LLM never does maths and never picks a final SKU.
2. **Green has to be earned.** A line is green only if every guardrail passes. Any failure, missing data, or disagreement makes it red. LLM confidence can only push a line toward red, never toward green.
3. **$0 by default.** Local development, open-source libraries, a local embedding model, cached LLM responses, and a hard spend cap written into the code.
4. **One process, one container.** No microservices, queues, or managed databases. SQLite plus the local filesystem.
5. **Avoid licence traps.** No AGPL libraries (e.g. PyMuPDF) inside a network service. PDF handling uses permissively licensed alternatives.

---

## 1. Architecture at a glance

```mermaid
flowchart LR
    A["Upload or sample PO"] --> B["Type detector"]
    B -->|"digital PDF"| C1["pdfplumber: text + word boxes"]
    B -->|"scanned PDF / image"| C2["pypdfium2 render + Tesseract OCR"]
    B -->|"XLSX / CSV"| C3["openpyxl / csv: deterministic header map"]
    B -->|"email text / .eml"| C4["Quote and signature stripper"]
    C1 --> D["LLM transcription with evidence snippets"]
    C2 --> D
    C3 -->|"only if header map is ambiguous"| D
    C4 --> D
    D --> E["Evidence verifier: every value must exist in source"]
    E --> F["Normalizers: money, qty, UoM, dates"]
    F --> G["SKU matcher: exact, then hybrid fuzzy/semantic"]
    G --> H["Rule engine: math, required fields, attributes"]
    H --> I["Line status GREEN / RED + reason codes + top-3"]
    I --> J["Side-by-side review UI"]
    J --> K["Exports: QBO CSV, Xero CSV, Generic XLSX"]
    J --> L["ROI calculator + CTA"]
```

### Stack (all free / open source)
| Layer | Choice | Why |
|---|---|---|
| Language / runtime | Python 3.12, `uv` for environment and packages | Best ecosystem for PDF, OCR, Excel and fuzzy matching |
| Web | FastAPI + Uvicorn + Jinja2 templates + **HTMX** + **Alpine.js** (CDN) + Pico.css | No JS build step, server-rendered, fast first paint |
| Digital PDF | `pdfplumber` (MIT), with word-level bounding boxes | Highlights and evidence checks, no AGPL |
| PDF → image | `pypdfium2` (Apache/BSD) | Page rendering for the viewer and for OCR |
| OCR | Tesseract 5 via `pytesseract` (Apache 2.0) | $0. Gives a second, independent reading to check the LLM against |
| Excel / CSV | `openpyxl`, stdlib `csv`, `charset-normalizer` | Deterministic; cell references serve as evidence |
| LLM | Google Gemini via `google-genai` (Flash-Lite tier, escalating to Flash). Fallback: OpenAI small model behind the same interface | Cheapest multimodal option with structured JSON output. Model names are config values |
| Lexical search | SQLite **FTS5** (BM25) | Built in, $0 |
| Code fuzzy match | `rapidfuzz` (MIT) | Fast character-level similarity on part numbers |
| Semantic search | `fastembed` + `BAAI/bge-small-en-v1.5` (ONNX, CPU, MIT). Vectors in NumPy, brute-force cosine | $0. Catalogs under 50k SKUs search in milliseconds |
| Dates | `python-dateutil` + explicit locale rules | Flags ambiguous US vs UK dates |
| Money | Python `Decimal` (never floats) | Exact math checks |
| Synthetic POs | `fpdf2` (LGPL, used unmodified) + Pillow for scan degradation | Generates eval data with known ground truth |
| Testing | `pytest`, Playwright (time-to-wow) | $0 |
| Storage | SQLite (WAL) + `./data/` folders with a 24h deletion sweep | One file, easy backup |

### Planned repository layout
```
ai-order-desk/
├─ BUSINESS_CASE.md · PLAN.md · pyproject.toml · Dockerfile · .env.example
├─ orderdesk/
│  ├─ app.py                # FastAPI routes
│  ├─ config.py             # thresholds, model names, price table, spend cap
│  ├─ ingest/               # detect.py, pdf_digital.py, pdf_scanned.py, sheet.py, email.py
│  ├─ extract/              # llm.py (provider interface), schema.py, prompts/, cache.py, budget.py
│  ├─ validate/             # evidence.py, money.py, uom.py, dates.py, rules.py, reasons.py
│  ├─ match/                # normalize.py, crossref.py, lexical.py, codes.py, semantic.py, attributes.py, fuse.py, decide.py
│  ├─ export/               # qbo_csv.py, xero_csv.py, generic_xlsx.py, export_validators.py
│  ├─ onboard/              # cli.py, sources/{file,shopify,woocommerce,jsonld}.py, samples.py
│  ├─ purge.py              # 24h deletion sweep
│  └─ web/{templates,static}/
├─ eval/                    # build_set.py, degrade.py, run.py, score.py, report.html.j2, dev/, po30/
└─ tests/                   # unit tests for every guardrail
```

---

## 2. Ingestion: all 4 real PO input types

| Input | Detection | Extraction path | Evidence / highlights |
|---|---|---|---|
| **Digital PDF** | pdfplumber finds at least 50 meaningful characters per page | Layout-preserving text (words sorted by line) → text-only LLM call (cheapest) | Word bounding boxes → yellow highlight boxes over the rendered page image |
| **Scanned / image PDF, JPG/PNG** | Too little or garbled text per page (decided page by page, so mixed PDFs work) | pypdfium2 renders at 200 dpi → Tesseract (orientation detect + word boxes) → multimodal LLM call with **page image + OCR text** | Tesseract word boxes. **Dual-read check:** every number the LLM returns must match an OCR token, otherwise the line is flagged `OCR_DISAGREE` |
| **Excel / CSV** | File extension + content sniffing | **Deterministic first:** scan the first 30 rows for the header row with the most matching column names (qty, quantity, item, part, sku, description, uom, price, amount) and map columns. Header fields above the table (PO #, ship-to) → small LLM call on just those cells. LLM maps the columns only if the deterministic map is ambiguous | Cell references (e.g. `Sheet1!C14`) → highlighted cells in an HTML grid preview |
| **Email body / .eml** | Pasted text or `.eml` upload | Strip quoted replies (`>`, "On … wrote:"), signatures, and disclaimers → text LLM call. Attachments are routed back through this table | Character ranges → highlighted spans in the email preview |

**Escalation ladder (keeps costs tiny):** Flash-Lite first. If a document fails structural validation (no lines found, math broken on more than half the lines, evidence missing), it is re-run **once** on the stronger Flash model. If it still fails, the lines go red. Only hard documents pay for the stronger model.

**Input limits for the demo:** 10 MB, 10 pages, 200 lines, file types checked by content, 10 uploads per IP per hour, 50 per demo page per day. This protects the API budget.

---

## 3. LLM transcription contract

- **Output schema** (Pydantic, enforced through Gemini structured output):
  - Header fields: `po_number`, `order_date`, `requested_ship_date`, `customer_name`, `bill_to`, `ship_to`, `ship_via`, `notes`, `subtotal`, `tax`, `freight`, `total`, `currency`.
  - Each line: `line_no`, `customer_part_number`, `description`, `qty`, `uom`, `unit_price`, `price_basis` (e.g. "per 100"), `line_total`.
- **Every field is a pair `{value, evidence}`.** `evidence` is the shortest verbatim snippet copied from the source. Missing means `null`, never a guess. The prompt forbids calculating, inferring, or correcting values.
- **Temperature 0**, and the prompt version is recorded with every result.
- **Response cache** keyed by `sha256(file) + prompt_version + model`. Re-running the eval on unchanged prompts costs $0.
- **Spend guard:** every call's tokens × the configured price is logged to SQLite. Calls are **refused once the hard cap is reached** (default `$3.00` for all of Stage 1).
- **Data policy:** the free tier is used only for synthetic and public sample POs. Real prospect POs go only to the paid tier.

---

## 4. Deterministic validation rules (the guardrails behind criterion #4)

Every rule is a pure function with unit tests. A rule outputs a **reason code**. Any reason code makes the line or header **RED**.

### 4a. Evidence verification (anti-hallucination)
| Rule | Logic | Reason code |
|---|---|---|
| Snippet exists | The `evidence` must be found in the source text after whitespace and case normalization (PDF text / OCR text / cells / email) | `UNVERIFIED_VALUE` |
| Value inside snippet | The parsed value must appear inside its own snippet (e.g. qty `24` inside "24 CS") | `UNVERIFIED_VALUE` |
| OCR agreement (scans) | Each numeric value must match a Tesseract token (allowing for `,` and `.` separators) | `OCR_DISAGREE` |

### 4b. Money and math reconciliation (`Decimal`, never float)
| Rule | Logic | Reason code |
|---|---|---|
| Line math | `qty × unit_price ÷ price_basis == line_total` within ±$0.01 (price basis: 1 by default, C = 100, M = 1000) | `MATH_MISMATCH` |
| No total to check against | If `line_total` is missing, the line can only be green if the PO's subtotal reconciles all lines | `UNRECONCILED` |
| Document math | Σ line_totals == subtotal (±$0.01 × number of lines); subtotal + tax + freight == total | `DOC_TOTAL_MISMATCH` (flags the header and every line that can't be checked) |
| Price vs catalog | If the catalog has prices: \|PO price − catalog price\| ÷ catalog price > 10% | `PRICE_DEVIATION` |
| No price on PO (common in email orders) | Use the catalog price, shown with a "catalog price" badge. Not an error | (no code) |
| Number formats | Parse `$1,234.50`, `1.234,50`, `(12.00)`. Ambiguous separators, negative qty, or zero qty | `AMBIGUOUS_NUMBER`, `QTY_NOT_POSITIVE` |

### 4c. Required fields and dates
| Field | Rule | Reason code |
|---|---|---|
| PO number | Present and verified | `MISSING_PO_NUMBER` |
| Ship-to | Present with at least street, city and postcode/ZIP (regex for US ZIP / UK postcode) | `MISSING_SHIP_TO`, `INCOMPLETE_SHIP_TO` |
| Order or requested date | Present and parseable | `MISSING_DATE` |
| Date ambiguity | e.g. `03/04/2027` when both day and month are 12 or less, and the prospect's locale isn't set | `AMBIGUOUS_DATE` |
| Date sanity | Requested date in the past, or more than 365 days out | `DATE_OUT_OF_RANGE` |
| Line item | Each line needs qty and (part number or description) | `MISSING_QTY`, `MISSING_ITEM` |
| Vague references | Phrases like "the usual", "same as last time", "as before" | `VAGUE_REFERENCE` |
| Duplicates | Same SKU + qty twice in one PO; PO number already seen for this demo | `DUPLICATE_LINE`, `DUPLICATE_PO` |

### 4d. UoM normalization
- **Alias table** (editable YAML) maps variants to canonical units:
  - `EA, EACH, PC, PCS, PIECE → EA`
  - `CS, CASE, CTN, CARTON → CS`
  - `BX, BOX → BX`; `PK, PACK, PKG → PK`; `RL, ROLL → RL`; `DZ, DOZ, DOZEN → DZ`
  - `BG, BAG → BG`; `PR, PAIR → PR`; `GAL → GAL`; `FT → FT`
- **Ambiguous units are always red:** `M` (thousand vs metre) and `C` (100 vs case) → `UOM_AMBIGUOUS`, unless the catalog clears it up.
- **Per-SKU sellable units and conversion factors** come from the catalog (e.g. SKU sold as CS of 12, or EA).
  - PO unit not sellable for that SKU and no conversion exists → `UOM_NOT_SELLABLE`.
  - Conversion gives a fractional quantity (e.g. 30 EA → 2.5 CS) → `UOM_FRACTIONAL`.
  - A valid conversion is shown explicitly ("30 EA → 30 EA" or "24 EA → 2 CS").
  - Unknown unit → `UOM_UNKNOWN`.

---

## 5. SKU matching pipeline (exact first, then hybrid, then top-3)

```mermaid
flowchart TD
    S["PO line: customer part #, description, UoM"] --> N["Normalize: uppercase, strip spaces, dashes, dots, leading zeros"]
    N --> X1{"Tier 1: exact lookup"}
    X1 -->|"customer cross-ref hit"| G1["EXACT_XREF"]
    X1 -->|"own SKU / MPN / GTIN exact hit"| G2["EXACT_ID"]
    X1 -->|"no exact hit"| C["Tier 2: candidate generation"]
    C --> C1["BM25 over descriptions and attributes (SQLite FTS5)"]
    C --> C2["Character fuzzy on codes (rapidfuzz)"]
    C --> C3["Semantic cosine (bge-small)"]
    C1 --> F["Reciprocal-rank fusion: top 20"]
    C2 --> F
    C3 --> F
    F --> A["Tier 3: attribute gate (size, colour, dimensions, mil/gauge, pack qty, material)"]
    A --> D{"Tier 4: strict decision rules"}
    D -->|"all strict thresholds met"| G3["FUZZY_STRICT (green-eligible)"]
    D -->|"otherwise"| R["RED + top-3 suggestions with match explanations"]
    G1 --> V["Validation rules (section 4)"]
    G2 --> V
    G3 --> V
```

**Tier 1, exact identifier lookup (green-eligible).** Checked in this order:
1. Customer cross-reference table: `(customer_id, normalized customer_part_number) → SKU`.
2. Our own SKU.
3. Manufacturer part number (MPN).
4. GTIN/UPC with check digit validated.

**Identifiers must match exactly after normalization.** A near-miss code (e.g. `ABC-1001` vs `ABC-1007`) is **never** green. It becomes a red line with suggestions (`SKU_CODE_NEAR_MISS`), because one wrong digit means the wrong product ships.

**Tier 2, candidate generation.** Three retrievers run in parallel, each returning its top 20:
- BM25 (FTS5) over description, brand and attributes.
- `rapidfuzz` token-set and partial ratio on codes.
- Cosine similarity of `bge-small` embeddings. The catalog is embedded once at onboarding; each PO line is embedded at query time, which takes milliseconds on CPU.

The three lists are fused with Reciprocal Rank Fusion (k = 60) into a single score scaled to 0–1.

**Tier 3, attribute gate.** Regex extractors read the same attributes from the PO text and from catalog rows:
- Size (XS–3XL, S/M/L), dimensions (`18in`, `18"`, `457mm`, converted to one unit), thickness (mil/gauge), colour (with a synonym list), pack count (`100/cs`, `case of 12`), material (nitrile, vinyl, poly, kraft…), and capacity (oz, gal, L).
- Any **conflict** (PO says "L", candidate is "XL") removes that candidate from green eligibility and is shown as a red explanation chip.

**Tier 4, strict decision rules (thresholds live in `config.py`).** `FUZZY_STRICT` is assigned only when **all** of these hold:
| Condition | Starting threshold (calibrated on the dev set) |
|---|---|
| Fused score of top-1 | ≥ 0.85 |
| Margin over #2 | ≥ 0.15 |
| Attribute conflicts | 0 |
| Positively matched attributes | ≥ 2, when the PO line has 2 or more attributes |
| Independent agreement | Top-1 is the same in at least 2 of the 3 retrievers |

**Calibration rule:** thresholds are tightened on the **dev set** until there are 0 false greens. The frozen 30-PO set then verifies the result. If any false green remains, the kill switch `FUZZY_AUTO_ACCEPT=false` makes **only exact identifier matches** green-eligible.

**Red-line suggestions (top 3).** Drawn from the fused ranking after the attribute gate. Each suggestion shows SKU, description, catalog unit, price, and "why" chips (e.g. ✓ nitrile ✓ L ✓ 100/bx ✗ colour unknown). Clicking a suggestion turns the line **blue (human-confirmed)** and shows "Saved to your cross-reference, so next time this is an exact match". This previews how the pilot learns over time.

**Line statuses:** 🟢 GREEN (passed every guardrail) · 🔴 RED (one or more reason codes) · 🔵 CONFIRMED (a person accepted it). **Export is enabled only when no red lines remain.**

---

## 6. Prospect onboarding: `/demo/<company>` live in under 15 minutes

**Command:** `uv run orderdesk onboard --company "Acme Supply" --slug acme-supply --source <url-or-file> [--locale US|UK] [--currency USD|GBP]`

| Step | What happens | Target time |
|---|---|---|
| 1. Source catalog (first option that works) | (a) A CSV/XLSX price list the founder already has. (b) **Shopify** public `/products.json` (paginated). (c) **WooCommerce** Store API `/wp-json/wc/store/products`. (d) `sitemap.xml` + schema.org `Product` JSON-LD on product pages (sku, mpn, gtin, name, offers). Respects robots.txt, about 1 request per second, **public pages only, never bypasses bot protection**. If blocked, the founder pastes a CSV instead | 2–6 min (automated) |
| 2. Normalize | Map source columns onto the standard schema `sku, description, brand, mpn, gtin, uom, pack_qty, price?, category, url`. Deterministic synonyms first, then a one-shot LLM header map only if needed | under 30 s |
| 3. Enrich | Attribute extraction with regexes, UoM aliasing, duplicate SKU merge, GTIN check-digit validation, data-quality report (missing UoM %, missing price %) | under 30 s |
| 4. Index | Build FTS5 index + `bge-small` embeddings (about 5k SKUs in 1–2 min on a laptop CPU) | 1–2 min |
| 5. Sample POs in their customers' language | Pick 8 real SKUs. Generate customer-style shorthand (one free-tier LLM call, e.g. "2 cs blue nitrile L"). Render **1 PDF PO + 1 email order + 1 XLSX order**. Ground truth is known, so these double as extra eval data | about 1 min |
| 6. Brand and publish | Logo (`og:image`/favicon), company name, locale, currency, ROI defaults. Page is `noindex`. Prints the URL and a timing report | under 30 s |
| 7. Founder check | Open the page, click the sample PO, confirm it renders | 2 min |

Every run writes `onboard_report.json` with the timing for each step. That timing feeds criterion #10.

---

## 7. Demo page UX (the 2-minute flow)

```mermaid
sequenceDiagram
    participant P as Prospect
    participant W as /demo/acme-supply
    participant S as Server
    P->>W: Opens link from DM / Upwork proposal
    W-->>P: Branded hero showing their catalog size + "Try a sample PO" + drop zone
    P->>W: Clicks sample or drops a real PO
    W->>S: Upload (HTMX)
    S-->>W: Live progress (reading, matching, validating)
    S-->>W: Side-by-side review in under 30 s
    P->>W: Clicks a red line, picks 1 of top-3, line turns blue
    P->>W: Clicks Export (QBO / Xero / XLSX)
    P->>W: Adjusts ROI sliders
    P->>W: Clicks "Start free 20-PO accuracy test" (Cal.com / mailto)
```

### 7a. Side-by-side review screen
- **Left pane, source viewer:**
  - PDFs and scans: page images with highlight boxes.
  - Excel: grid with highlighted cells.
  - Email: text with highlighted spans.
  - Clicking any extracted field or line scrolls to and pulses its source highlight.
- **Right pane, extracted order:**
  - Header card (PO #, dates, customer, ship-to) with status badges.
  - Lines table: customer text → **matched SKU**, qty, UoM (with any conversion shown), unit price, total, and a status pill.
  - Red lines expand to show the reason chips and the top-3 suggestions.
- **Top bar:** "14 lines · 12 green · 2 need review · read in 11.4 s · est. 9 min of typing saved".
- **Export bar:** disabled until there are 0 red lines, with a tooltip explaining why. This shows prospects the "no silent errors" promise.

### 7b. One-click ERP exports
| Format | Content | Notes |
|---|---|---|
| **QuickBooks Online CSV** | QBO's native **invoice import** layout: invoice number (= draft number), customer, invoice date, due date, product/service (= our SKU / QBO item name), description, quantity, rate, amount, PO number in the memo field | QBO's native CSV import handles invoices, not sales orders. Columns must be copied **exactly from Intuit's downloadable sample file** during the build. US date format by default |
| **Xero CSV** | Xero's **sales invoice import** template: contact name, invoice number, reference (= PO #), invoice date, due date, inventory item code, description, quantity, unit amount, account code, tax type | Imports as **draft** invoices. Columns must be copied **exactly from Xero's downloadable template** during the build. Date format follows the prospect's locale |
| **Generic Sales Order XLSX** | Sheet `Order` (header fields), sheet `Lines` (SKU, customer part #, description, qty, UoM, price, total, match method, status), sheet `Audit` (reason codes, evidence snippets, human confirmations) | Works with any ERP's import mapper |

Before download, every export goes through `export_validators.py`: required columns present, dates in the right format, numbers with 2 decimals, every SKU exists in the catalog, no red lines.

### 7c. Interactive ROI calculator (Alpine.js, runs in the browser)
- **Inputs (sliders, pre-filled):**
  - Orders per month: 300.
  - Minutes per order: 11.
  - Loaded hourly wage: $30 (US) / £22 (UK) [estimate].
  - Manual error rate: 2%.
  - Cost per error: $50 [estimate, editable].
- **Outputs:**
  - Hours saved per month.
  - Labor $ saved per month.
  - Error cost avoided.
  - **Net monthly gain vs the $499 plan.**
  - **Days to pay back the $990 pilot.**
  - The "minutes saved" figure from the PO they just processed is fed in.
- A USD/GBP toggle, a "these are estimates" disclaimer, and the CTA button.

### 7d. Tracking that helps sales follow-up (first-party, SQLite)
- Events logged: `demo_opened`, `sample_clicked`, `upload`, `line_confirmed`, `export_clicked`, `roi_changed`, `cta_clicked`.
- A password-protected `/admin` page shows them for each prospect, so you know when to follow up. No third-party trackers.

### 7e. Data hygiene
- Uploads, page images and extraction rows are deleted after **24 h** by a sweep that runs at startup and every hour.
- The page says so above the drop zone.
- Catalogs persist until the founder deletes the demo.

---

## 8. 30-PO automated evaluation harness

### 8a. Test sets
- **`eval/dev/`** (about 20 POs). Used freely for tuning.
- **`eval/po30/`** (frozen hold-out). Run only for gate checks, and each run is logged.

**Composition of `po30`, exactly as the business case requires:**
| Type | Count | How it is produced |
|---|---|---|
| Digital PDF | 10 | 5 different layout templates generated by `fpdf2` from 2–3 **public catalogs**, plus about 3 hand-labelled real public sample POs |
| Scanned PDF | 5 | Digital POs rasterized by `degrade.py`: 150–200 dpi, ±2° rotation, blur, JPEG artefacts, noise, one fax-style 1-bit page |
| Excel / CSV | 5 | Varied header names, header row not on row 1, merged cells, extra notes rows, one CSV with `;` separators and EU number format |
| Email body | 10 | Free-text orders, including shorthand ("2 cs blue nitrile L"), quoted reply chains, signatures, and one order with no prices |

**Injected defects (needed to test criterion #4):** at least 15 defects spread across the set:
- Wrong line totals.
- A broken document total.
- Missing ship-to; ambiguous date.
- Unknown SKU; a near-miss part number.
- Attribute conflict (L vs XL).
- `M` UoM ambiguity; fractional case conversion.
- "The usual"; a duplicate line.

Each defect is recorded in the ground truth as `expected_flags`.

**Ground truth format:** `po30/<id>/truth.json`, containing header fields, lines (expected SKU, qty, UoM, unit price, line total, normalized description), and `expected_flags`.

### 8b. Automatic scoring of all 10 criteria
Run with `uv run orderdesk eval --set eval/po30 --target http://localhost:8000` (or the deployed URL). The run produces `eval/reports/<timestamp>.html` + `.json`, and **exits non-zero on any FAIL**.

| # | Criterion | How it is measured automatically | Pass |
|---|---|---|---|
| 1 | Header accuracy | Field-by-field exact match after normalization (ISO dates, case/whitespace-normalized addresses, trimmed PO #) | ≥ 97% |
| 2 | Line accuracy | Predicted lines paired with expected lines (Hungarian matching on description similarity + position). A line is correct only if qty, UoM, unit price and line total are exact and the description token-set similarity is ≥ 90 | ≥ 95% of lines |
| 3 | SKU match | Top-1 == expected SKU; expected SKU appears in {top-1 ∪ top-3 suggestions} | ≥ 90% / ≥ 98% |
| 4 | **Zero silent errors** | (a) **False greens** = lines shown GREEN that have any wrong field or SKU → must be **0**. (b) **Defect recall** = every `expected_flags` item raised as the matching reason code → must be **100%** | 0 and 100% |
| 5 | Speed | Wall-clock time from HTTP upload to fully rendered result, per PO; take the p95 | ≤ 30 s |
| 6 | Unit cost | Σ (tokens × price table) from the spend log ÷ number of POs, with **cache disabled** for this measurement | ≤ $0.02 / PO |
| 7 | Import validity | **Automated:** every PO's QBO/Xero/XLSX export passes `export_validators.py` and a column-for-column comparison with the official sample templates. **One-time manual step (recorded in `eval/manual_checks.yaml`):** import 3 files each into a free QBO sandbox (Intuit Developer) and the free Xero demo company with 0 errors | 100% automated and manual pass recorded |
| 8 | Time-to-wow | Playwright script: cold browser → open `/demo/<slug>` → click sample → wait for the matched order to render. Measured 5 times against the **deployed** URL, including server wake-up. *Plus a manual check: 3 first-time viewers succeed without instructions* | ≤ 60 s (worst of 5) |
| 9 | Data hygiene | Integration test: upload → run the sweep with TTL set to 0 → assert files, images and DB rows are gone. Assert the deletion notice text is on the page | Pass/fail |
| 10 | Personalization | Run `onboard` on 3 public catalogs; read the timings in `onboard_report.json` + 2 minutes of founder checking | ≤ 15 min each |

**The report also lists:** every false green with a side-by-side diff, per-input-type accuracy, a cost breakdown, retriever ablation (BM25 / fuzzy / semantic contribution), and the current thresholds. This makes tuning an evidence-driven loop.

**Gate rule:** Stage 1 passes when **two consecutive** full `po30` runs pass all 10 criteria with the same code and thresholds.

---

## 9. Stage 1 cost plan (hard cap: under $25)

| Item | Cost | Label |
|---|---|---|
| Primary domain (Porkbun .com) | $11.81 | [verified live 2026-12-09] |
| Google Workspace Business Starter, 1 user, 1 month | $8.40 | [verified live 2026-12-09] |
| Local development: Python, uv, Tesseract, Playwright, VS Code, bge-small model | $0 | open source |
| Gemini free tier for synthetic and public eval documents (with response cache) | $0 | [secondary] free tier exists |
| Gemini paid tier for real prospect POs and the cache-disabled cost run (criterion 6), **hard-capped in code at $3.00**; expected about $0.50 (30 POs × a few runs × ~$0.004) | ≤ $3.00 | [estimate] |
| Hosting the shareable demo: Railway Free ($5 monthly credit, sleeps when idle; criterion 8 includes wake-up time). Fallback: local server + free Cloudflare quick tunnel | $0 | [verified live] |
| Upwork Connects, only if the free allotment runs out (paid from the leftover buffer) | ≤ $1.79 | [estimate] |
| **Stage 1 maximum** | **≤ $25.00** | |

**Cost-control mechanisms:** response cache · free tier for non-sensitive documents · Flash-Lite first, escalate only on failure · spend cap enforced in code · upload rate limits · Excel files skip the LLM when the deterministic header map succeeds.

---

## 10. Build sequence (after approval)

| Phase | Deliverable | Exit check |
|---|---|---|
| P0 Skeleton | uv project, FastAPI app, SQLite schema, config, spend guard, cache | `pytest` green; spend guard blocks calls at the cap |
| P1 Eval-first | `build_set.py`, `degrade.py`, dev set + frozen `po30` with ground truth, scorer stub | Harness runs end-to-end (everything FAIL is expected at this point) |
| P2 Ingestion + transcription | 4 input paths, evidence model, escalation ladder | Criterion 1 and line-field extraction measured on dev |
| P3 Guardrails | Evidence verifier, money/math, UoM, dates, required fields, reason codes, with unit tests per rule | Defect recall 100% on dev |
| P4 Matching | Normalizer, Tier 1 exact, Tier 2 retrievers + fusion, attribute gate, strict decision, threshold calibration | 0 false greens on dev; criterion 3 numbers |
| P5 Onboarding | CLI + Shopify/Woo/JSON-LD/file sources + sample PO generator | Criterion 10 on 3 public catalogs |
| P6 UI + exports + ROI | Review UI, highlights, top-3 confirm, 3 exporters + validators, ROI, events, deletion sweep | Criteria 7 (automated part) and 9 |
| P7 Deploy + gate | Dockerfile (with Tesseract), Railway Free deploy, Playwright time-to-wow, manual sandbox imports | **Two consecutive full `po30` passes** |

**Out of scope for Stage 1 (deliberately):** user accounts, inbox monitoring and forwarding aliases, ERP API push, payments, multi-user cross-reference persistence, mobile layout polish. These belong to the paid pilot build.

---

## 11. Locked Decisions (approved 2026-12-12)

1. **Stack:** Python 3.12 + FastAPI + Jinja2 + HTMX + Alpine.js + Pico.css.
2. **Description-match greens:** Allow calibrated `FUZZY_STRICT` with the `FUZZY_AUTO_ACCEPT` kill switch.
3. **Catalog sourcing:** Approved for public product pages (Shopify/Woo/JSON-LD, `robots.txt` respected, CSV fallback).
4. **Hosting:** Railway Free (single container, lazy-load `fastembed` ONNX and run `uvicorn` with 1 worker to stay safely inside free-tier RAM limits).
5. **Market defaults:** US first (USD, MM/DD, QBO first), keeping CLI `--locale UK --currency GBP` and UI USD/GBP toggle for UK/Xero prospects.
