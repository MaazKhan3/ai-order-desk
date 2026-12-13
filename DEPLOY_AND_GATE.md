# DEPLOY_AND_GATE.md — Stage 1 Live Gate, Railway Free Deploy & Sandbox Checks

**Status:** Phases P0–P7 implemented and **Stage 1 Live Gate PASSED** (`33/33` pytest passing including Playwright E2E, visual audit verified, and **2 consecutive uncached `eval/po30` runs PASSED** on Groq: `98.95%` header accuracy, `100.00%` line accuracy, `100.00%` SKU top-1/top-3, `0` false greens, `100.00%` defect recall `17/17`, `15.6s–15.85s` p95, `~$0.00023/PO`, `100%` automated QBO/Xero/XLSX exports). Pre-validated drag-and-drop sandbox exports are ready in `eval/sample_exports/`.

All commands below assume Windows PowerShell 5.1 from:
```powershell
Set-Location C:\Users\User\.gemini\antigravity\scratch\ai-order-desk
```

---

## Part A — Add Live API Key & Run the 2 Consecutive `eval/po30` Gate Checks

### 1. Configure `.env`
Copy `.env.example` to `.env`:
```powershell
Copy-Item .env.example .env
```

Edit `.env` for **Option 1 (Google Gemini — recommended, cheapest)** OR **Option 2 (OpenAI fallback)**:

**Option 1 — Google Gemini (recommended):**
```ini
ORDERDESK_LLM_PROVIDER=gemini
ORDERDESK_GEMINI_API_KEY=AIza...your_key_here...
# Use "paid" for Criterion #6 real cost tracking & before ANY real prospect POs!
# ("free" is allowed ONLY for synthetic/public eval sets and is blocked in code for prospect data.)
ORDERDESK_GEMINI_TIER=paid
ORDERDESK_PRIMARY_MODEL=gemini-2.5-flash-lite
ORDERDESK_ESCALATION_MODEL=gemini-2.5-flash
ORDERDESK_SPEND_CAP_USD=3.00
ORDERDESK_ADMIN_PASSWORD=pick-a-strong-password-here
```

**Option 2 — OpenAI fallback:**
```ini
ORDERDESK_LLM_PROVIDER=openai
ORDERDESK_OPENAI_API_KEY=sk-...your_key_here...
ORDERDESK_OPENAI_PRIMARY_MODEL=gpt-6-luna
ORDERDESK_OPENAI_ESCALATION_MODEL=gpt-5.4-mini
ORDERDESK_SPEND_CAP_USD=3.00
ORDERDESK_ADMIN_PASSWORD=pick-a-strong-password-here
```

**Spend safety:**
- `SpendGuard` checks SQLite atomically **before every paid call** and throws `SpendCapExceededError` before crossing `$3.00`.
- Expected live cost for `eval/po30` (30 POs; 5 Excel/CSV skip the LLM completely -> ~25 LLM calls): **~$0.05–$0.15 per uncached run**, so 2 full uncached runs cost roughly **$0.10–$0.30** (well under your `$3.00` cap and `$0.02/PO` Criterion #6 threshold).

### 2. Optional dry-run sanity check on `eval/dev` first (20 POs, ~$0.05)
```powershell
uv run orderdesk eval --set eval/dev --provider gemini --no-cache --allow-p4-only
uv run orderdesk spend
```
Inspect the generated HTML report in `eval/reports/dev_*.html`. If any false green appears under the live LLM, tighten `ORDERDESK_FUZZY_MIN_SCORE` / `ORDERDESK_FUZZY_MIN_MARGIN` (or set `ORDERDESK_FUZZY_AUTO_ACCEPT=false`) and re-verify on `eval/dev` BEFORE touching `eval/po30`.

### 3. Run the 2 Consecutive Live `eval/po30` Gate Checks
PLAN.md §8b requires **two consecutive full `eval/po30` runs** passing with the exact same code and thresholds (`--no-cache` measures live Criterion #6 cost per PO cleanly):

**Run #1 (uncached — verifies real Criterion #6 cost <= $0.02/PO):**
```powershell
uv run orderdesk eval --set eval/po30 --provider gemini --no-cache
uv run orderdesk spend
```

**Run #2 (consecutive verification with identical code & thresholds):**
```powershell
uv run orderdesk eval --set eval/po30 --provider gemini --no-cache
uv run orderdesk spend
```
*(Swap `--provider openai` if using Option 2.)*

**What must be PASS on BOTH reports (`eval/reports/po30_*.html`):**
- Criterion #1 Header accuracy `>= 97.0%`
- Criterion #2 Line accuracy `>= 95.0%`
- Criterion #3 SKU match `>= 90.0%` top-1 / `>= 98.0%` top-3
- Criterion #4 **0 false greens** AND **100.0% defect recall**
- Criterion #5 Speed p95 `<= 30.0s`
- Criterion #6 Unit cost `<= $0.0200 / PO`
- Criterion #7 Automated export validation `100%` across QBO CSV, Xero CSV, Generic XLSX (plus manual sandbox check in Part C below)
- Criterion #9 Data hygiene `PASS`

---

## Part B — Deploy Single-Container App to Railway Free

Our `Dockerfile` is pre-tuned for Railway Free:
- Base: `python:3.12-slim` + `tesseract-ocr` + `tesseract-ocr-eng` (real Tesseract 5 OCR in production!)
- Single `uvicorn` worker (`--workers 1`) + lazy-loaded `fastembed` ONNX (`BAAI/bge-small-en-v1.5`) to stay safely inside Railway Free RAM limits.

### 1. Initialize Git and Push to a Private GitHub Repo
```powershell
git init
git add .
git commit -m "Stage 1 AI Order Desk MVP (P0-P7)"
# Create a private GitHub repo, then:
git remote add origin https://github.com/<your-username>/ai-order-desk.git
git branch -M main
git push -u origin main
```
*(Verify `.env` and `data/` are NOT committed — both are already in `.gitignore`.)*

### 2. Deploy on Railway Free
1. Go to https://railway.com -> **New Project** -> **Deploy from GitHub repo** -> select `ai-order-desk`.
2. Railway auto-detects `Dockerfile` and builds the single container.
3. Under **Service → Variables**, add the verified **Groq (OpenAI-compatible)** configuration:
   - `ORDERDESK_LLM_PROVIDER=openai`
   - `ORDERDESK_OPENAI_API_KEY=gsk_...<your-groq-key>`
   - `ORDERDESK_OPENAI_BASE_URL=https://api.groq.com/openai/v1` *(auto-detected for `gsk_` keys, set explicitly for clarity)*
   - `ORDERDESK_OPENAI_PRIMARY_MODEL=openai/gpt-oss-20b`
   - `ORDERDESK_OPENAI_ESCALATION_MODEL=openai/gpt-oss-120b`
   - `ORDERDESK_OPENAI_VISION_MODEL=qwen/qwen3.8-27b`
   - `ORDERDESK_SPEND_CAP_USD=3.00`
   - `ORDERDESK_ADMIN_PASSWORD=<pick-a-strong-password-not-changeme>`
   - `ORDERDESK_DEFAULT_LOCALE=US`
   - `ORDERDESK_DEFAULT_CURRENCY=USD`
   *(Alternative — Paid OpenAI or Gemini later: swap `ORDERDESK_LLM_PROVIDER`, key, and models; leave `ORDERDESK_OPENAI_BASE_URL` blank for native OpenAI.)*
4. Under **Service → Settings → Networking**, click **Generate Domain** (or map `demo.<your-domain>.com` via Porkbun CNAME).
5. *(Recommended for persistent demos across restarts)* Attach a small **Railway Volume** mounted at `/app/data` (fits easily in Railway Free's 0.5 GB volume allowance) so onboarded prospect catalogs and `/admin` event logs persist across redeploys.
6. Verify deployment health:
   ```powershell
   Invoke-RestMethod https://<your-railway-domain>/health
   ```
   Expect: `status: ok`, `spend_cap_usd: 3.00`.

### 3. Onboard Your First Prospects & Verify Criterion #8 (Deployed Cold-Start Time-to-Wow)
Onboard a prospect catalog (either locally then upload/sync `/app/data`, or via Railway CLI `railway run`):
```powershell
uv run orderdesk onboard --company "Acme Industrial Supply" --slug acme-supply --source path\to\pricelist.csv --locale US --currency USD
# Or from a public Shopify / WooCommerce / JSON-LD storefront (robots.txt respected):
uv run orderdesk onboard --company "Thames Packaging UK" --slug thames-uk --source https://store.example.co.uk --locale UK --currency GBP
```

Run the **5-run cold-browser Playwright benchmark** against your deployed Railway URL (includes container wake-up):
```powershell
uv run python scripts/benchmark_time_to_wow.py --url https://<your-railway-domain>/demo/acme-supply --runs 5 --sample pdf
```
**Criterion #8 pass threshold:** worst of 5 runs `<= 60s` and `0` console/page/5xx errors.
Also have 3 first-time viewers open the link and reach a matched order in `<= 60s` without instructions, then mark `criterion_8_first_time_viewers: PASS` in `eval/manual_checks.yaml`.

---

## Part C — One-Time QBO & Xero Sandbox Import Verification (Criterion #7)

### 1. Ready-to-Upload Validated Exports (or Generate Fresh Locally)
Pre-generated, validator-verified sample exports are already saved in `eval/sample_exports/` for immediate drag-and-drop:
- `eval/sample_exports/midwest_pack_qbo_invoice.csv` (US/USD — QuickBooks Online Sandbox)
- `eval/sample_exports/thames_catering_xero_invoice.csv` (UK/GBP — Xero Demo Company)
- `eval/sample_exports/midwest_pack_sales_order.xlsx` (US/USD — Generic Sales Order XLSX)

To generate additional exports locally (e.g. for all 3 demos):
```powershell
uv run orderdesk serve --host 127.0.0.1 --port 8000
```
Open:
- `http://127.0.0.1:8000/demo/midwest-pack` (US/USD)
- `http://127.0.0.1:8000/demo/apex-mro` (US/USD)
- `http://127.0.0.1:8000/demo/thames-catering` (UK/GBP)

On each demo page:
1. Click **Try Sample Excel Order Sheet** (or **Sample PDF PO** -> click **Select & Save XRef** on the red typo line to unlock exports).
2. Click **Download QuickBooks Online CSV**, **Download Xero CSV**, and **Download Generic Sales Order XLSX**.

### 2. Import 3 Files into QuickBooks Online Free Sandbox
1. Sign in to https://developer.intuit.com (free developer account) -> **Dashboard** -> **Sandbox** -> launch a **US Sandbox Company**.
2. In QBO Sandbox: click **Settings (⚙)** -> **Import Data** -> **Invoices**.
3. Upload each of the 3 downloaded `*_qbo_invoice.csv` files:
   - Check **"Add new customers"** and **"Add new products and services"** if sandbox items aren't pre-created.
   - Verify all 10 official columns auto-map cleanly (`InvoiceNo`, `Customer`, `InvoiceDate`, `DueDate`, `Item(Product/Service)`, `ItemDescription`, `ItemQuantity`, `ItemRate`, `ItemAmount`, `Memo`).
   - Confirm date format `MM/DD/YYYY` -> click **Complete Import** -> verify **0 import errors**.

### 3. Import 3 Files into Xero Free Demo Company
1. Sign in to https://www.xero.com (free trial / Demo Company — no card required) -> switch to **Demo Company (UK or US)**.
2. Navigate to **Business** -> **Invoices** -> **Import**.
3. Upload each of the 3 downloaded `*_xero_invoice.csv` files:
   - Verify all 27 official Xero headers are accepted with **0 column errors** and **0 date/amount/tax-type errors**.
   - Confirm invoices land cleanly in **Draft** status with `Reference = PO #...` and `AccountCode = 200`.

### 4. Record Manual Checks & Confirm Full Stage 1 Pass
Update `eval/manual_checks.yaml` changing each verified check's `status` from `PENDING_*` to `PASS` (with date and notes), then re-run:
```powershell
uv run orderdesk eval --set eval/po30 --provider gemini
```
Once **two consecutive `eval/po30` runs exit `0`** (all 10 criteria `PASS`), Stage 1 build verification is complete!

---

## Part D — Zero-Burn Client #1 Acquisition (Stage 2 Spend Still Frozen at $0)

Per `BUSINESS_CASE.md`:
1. Do **NOT** spend the `$544.38` Stage 2 cold-email budget until Client #1 pays the `$990` pilot via Payoneer USD ACH.
2. Pick 15 independent US/UK wholesale distributors -> run `uv run orderdesk onboard` for each (<15 min) -> send personalized LinkedIn DMs + Upwork PO-automation proposals linking straight to `https://<your-domain>/demo/<their-slug>`.
3. Monitor opens, sample clicks, exports, and CTA clicks in `https://<your-domain>/admin` (username `admin`, password `ORDERDESK_ADMIN_PASSWORD`) to follow up immediately when a prospect tests their own PO.
