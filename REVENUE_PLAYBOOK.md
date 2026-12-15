# REVENUE_PLAYBOOK.md — Zero-Burn Client #1 Acquisition & Closing Playbook

**Offer:** Done-For-You AI Order Desk for Independent US & UK Wholesale Distributors (10–150 staff, 150–1,500 emailed POs/mo)
**Pricing:** **Proof First:** Free 20-PO Accuracy Test (`$0`) on your own real or redacted POs before paying anything → **30-Day Setup & Shadow Pilot (`$990` one-time):** includes full catalog & SKU cross-reference build, validated ERP export formatting, and ongoing rule/mapping tuning during the 30 days until live accuracy clears 95%+, with zero obligation to continue afterward → **Optional Monthly Retainer (`$499/mo` up to 600 POs/mo; `$799/mo` up to 1,500 POs/mo):** month-to-month, cancel anytime.
**Zero-Burn Rule:** Keep Stage 2 cold-email spend (`$544.38`) frozen at `$0` until Client #1 pays the `$990` pilot via Payoneer USD ACH.
**Verified Benchmark Proof (`eval/po30`, 2 consecutive uncached runs):** `98.95%` header accuracy · `100.00%` line accuracy · `100.00%` SKU top-1/top-3 · **`0` false greens** · **`100.00%` defect recall (`17/17`)** · `15.6s` p95 turnaround · `100%` automated QBO/Xero/XLSX export validity.
**Companion Asset:** Attach `marketing/roi_card.png` (LinkedIn DMs) or `marketing/roi_card.pdf` (email / Upwork / GM forward).

---

## 1. 90-Second Loom Demo Script (`/demo/midwest-pack`)

### 30-Second Pre-Recording Setup
1. Open your deployed Railway URL (or `http://127.0.0.1:8000/demo/midwest-pack`) in a clean Chrome window at `1366×900` (hide bookmarks bar and notifications).
2. Confirm `PKG-TAPE-4-KRF` is **not** already saved in `midwest-pack`'s cross-reference so Line #4 triggers the live red `SKU_CODE_NEAR_MISS` guardrail on camera. *(If you previously confirmed it locally, delete that row or click Sample PDF on `/demo/apex-mro` instead.)*
3. Set Loom to **Screen + Camera bubble (bottom-left)** so the buyer sees a real human founder, and keep the pace calm and factual.

### Second-by-Second Script

| Time | On-Screen Action | Spoken Script (Word-for-Word) |
|---|---|---|
| **0:00–0:15** *(Hook)* | Start on `/demo/midwest-pack`. Hover briefly over the company title, the **"12 SKUs pre-loaded from your catalog"** subhead, and the **"auto-delete within 24 hours"** privacy banner. | *"Quick 90-second walkthrough for your order desk. Most wholesale distributors I talk to spend 8 to 15 minutes per emailed PO re-keying PDFs and translating buyer part numbers into their own SKUs. I pre-loaded a live distributor catalog here — no logins, and uploads auto-delete in 24 hours."* |
| **0:15–0:32** *(Live Extraction + Visual Proof)* | Click **"Try Sample PDF PO (with 1 part-number typo guardrail)"**. As the split screen renders, point to the dark KPI bar (`4 lines · 3 green · 1 need review · Est. 10.0 min of typing saved`), then click **Line #1** (`GLV-NIT-BLU-M`) so the yellow bounding box pulses on the PDF on the left. | *"Watch what happens when a messy customer PO drops in. In a few seconds, it reads the header, matches every line to your internal SKU, and links every single field back to the exact spot on the original PDF — click any line and the source pulses on the left so your rep never hunts through pages."* |
| **0:32–0:55** *(Zero-Silent-Error Guardrail + Click-to-Confirm)* | Point to the red **"Export locked — resolve 1 red line(s) first"** badge, then scroll slightly to **Line #4** (`PKG-TAPE-4-KRF`). Hover over the red `SKU_CODE_NEAR_MISS` banner, then click **"Select & Save XRef"** on the top suggestion (`PKG-TAPE-3-KRF`). Pause 1 second as the blue confirmation toast appears and the export bar unlocks in green. | *"Here is the part operations managers care about most: we never let AI guess silently. Line 4 has a one-digit buyer typo — `PKG-TAPE-4-KRF` instead of `3-KRF`. Our deterministic code checks catch the near-miss, flag it red, and hard-lock export so a wrong SKU can never slip into your warehouse. Your CSR clicks once to confirm `PKG-TAPE-3-KRF`, it saves that customer cross-reference permanently for next time, and export unlocks."* |
| **0:55–1:15** *(1-Click ERP Export + Zero Logins)* | Click **"Download QuickBooks Online CSV"** so the download bar pops up, then sweep cursor over **"Download Xero CSV"** and **"Download Generic Sales Order XLSX"**. | *"One click downloads a pre-validated QuickBooks Online CSV, Xero draft invoice CSV, or Generic Sales Order Excel file — zero ERP logins required on Day 1. Your CSR stays 100% in control and just clicks import."* |
| **1:15–1:30** *(ROI Anchor + Free Test CTA)* | Scroll down to the **Order Desk ROI Calculator** (`300 POs/mo` showing `50+ hrs reclaimed`, `+$1,301/mo` net gain vs `$499/mo` flat, `17 days` payback on the `$990` pilot). Hover over **"Start Free 20-PO Accuracy Test"**. | *"At 300 POs a month, that replaces over `$1,600` in manual re-keying for `$499/mo` flat, month-to-month. If you want to test it on your real orders, send me 20 recent POs and your item list — I'll send back a line-by-line accuracy report in 48 hours at zero cost."* |

---

## 2. First 15 LinkedIn Prospects SOP (Zero-Burn Client #1)

### Target Profile & Disqualification Filter
- **Include:** Independent US or UK wholesale distributors with **10–150 employees** in **packaging supplies, industrial/MRO, jan-san (janitorial/sanitation), or food-service disposables**.
- **Best buying signal:** Public product catalog or downloadable PDF price list, **no self-serve Amazon-style checkout** (or a site that says *"Email PO to orders@..."*, *"Request a Quote"*, or *"Net 30 Accounts"*).
- **Decision-makers to contact:**
  - **Champion:** Operations Manager, Customer Service Manager, Inside Sales Manager, Order Desk / Order Entry Supervisor
  - **Signer:** Owner, President, General Manager, COO, VP of Operations
- **Hard Disqualifiers (skip immediately):**
  - Pure EDI wholesalers or single-layout portal-only sellers
  - Over 30% handwritten orders or legacy fax-only intake
  - Regulated medical/pharma with patient data (HIPAA) or defense/aerospace (ITAR)

### Step A — Copy-Paste Google & LinkedIn Search Queries

**1. Google X-Ray queries to find 15 target distributors with public catalogs (US & UK):**
```text
"email your purchase order" OR "send PO to" ("packaging" OR "janitorial" OR "MRO" OR "foodservice") distributor
```
```text
site:.com ("stretch wrap" OR "nitrile gloves" OR "corrugated boxes") "request a quote" "wholesale distributor" -amazon -uline -grainger
```
```text
site:.co.uk ("catering disposables" OR "janitorial supplies" OR "packaging supplies") ("trade account" OR "purchase order") -amazon
```
```text
inurl:/collections/all ("nitrile gloves" OR "trash liners" OR "kraft tape" OR "deli containers") "wholesale" OR "case"
```

**2. LinkedIn People search queries (run inside LinkedIn Search → People → Filter by United States or United Kingdom):**
```text
("Operations Manager" OR "Customer Service Manager" OR "Inside Sales Manager") AND ("Wholesale" OR "Distribution" OR "Packaging" OR "Janitorial" OR "Industrial Supply")
```
```text
("Owner" OR "General Manager" OR "COO") AND ("Packaging Supplies" OR "Jan-San" OR "MRO" OR "Foodservice Disposables")
```
```text
("Order Entry Manager" OR "Order Desk" OR "Sales Operations Manager") AND ("Distributor" OR "Supply Co" OR "Industrial")
```

### Step B — Spin Up Each Prospect's Personalized `/demo/<slug>` in Under 15 Minutes

Run from `C:\Users\User\.gemini\antigravity\scratch\ai-order-desk` (or via `railway run` once deployed):

**Option 1 — Public Shopify / WooCommerce / JSON-LD distributor site (`robots.txt` respected automatically):**
```powershell
# US prospect (USD, QuickBooks Online first)
uv run orderdesk onboard --company "Midwest Industrial Supply" --slug midwest-industrial --source https://www.midwestindustrial.example.com --locale US --currency USD

# UK prospect (GBP, Xero first)
uv run orderdesk onboard --company "Thames Packaging UK" --slug thames-packaging --source https://www.thamespackaging.example.co.uk --locale UK --currency GBP
```

**Option 2 — Local CSV/XLSX catalog export (if their site has no public e-commerce feed, copy 15–50 SKUs from their public catalog PDF into a CSV):**
```powershell
uv run orderdesk onboard --company "Heartland JanSan Supply" --slug heartland-jansan --source C:\path\to\heartland_catalog.csv --locale US --currency USD
```

**2-Minute Pre-Send Check:**
1. Open `https://ai-order-desk-production.up.railway.app/demo/<slug>`.
2. Click **Try Sample PDF PO** and confirm their real SKUs render cleanly and the red typo line unlocks export in 1 click.
3. Keep `https://ai-order-desk-production.up.railway.app/admin` open in a pinned tab — the moment you see `demo_opened`, `sample_clicked`, or `upload` for their slug, send a fast, helpful follow-up.

### Step C — Copy-Paste LinkedIn Outreach Sequence (Free LinkedIn Account Safe)

> **Rule for free LinkedIn accounts:** Free accounts get very few monthly personalized connection notes. **Always send a blank connection request first** (higher acceptance rate and unlimited within weekly caps), then send DM #1 right after they accept.

**DM #1 — Sent immediately after they accept your connection (text + personalized demo link):**
> Hey [First Name] — thanks for connecting.
>
> Quick question: does your inside sales team still re-key emailed PDF/Excel purchase orders into your ERP by hand?
>
> I built a working 2-minute sandbox pre-loaded with [Company Name]'s actual catalog so you can see how it matches buyer part numbers to your SKUs and flags typos/math errors red before export (zero logins, uploads auto-delete in 24 hrs):
> https://ai-order-desk-production.up.railway.app/demo/company-slug
>
> Click "Try Sample PDF PO" or drop a real redacted PO in. Worth a 90-second look?

**DM #2 — Day 3 Follow-Up (attach `marketing/roi_card.png`):**
> Hey [First Name] — quick visual summary in case order-entry load ever comes up with your GM/owner (attached).
>
> The short version: at ~300 emailed POs/month, manual entry burns ~55 CSR hours (~$1,650/mo) with a 1–3% typo rate. We run it done-for-you for $499/mo flat (month-to-month, zero ERP logins needed on Day 1).
>
> Happy to run a free 20-PO accuracy test against your real item list and send back a line-by-line report in 48 hours — zero cost, zero obligation. Want me to send over the 1-page NDA + upload link?

**DM #3 — Day 7 Polite Close (leaves the door open without nagging):**
> Hey [First Name] — I'll stop nudging after this. I'll leave your [Company Name] sandbox live for another week if your team wants to test a messy customer PO on it:
> https://ai-order-desk-production.up.railway.app/demo/company-slug
>
> If manual PO entry becomes a headache during a busy month or when a CSR is out, just reply "TEST" here anytime and we'll run 20 real POs for free.

**Live Trigger DM — Send within 15 minutes when `/admin` shows `sample_clicked` or `upload`:**
> Saw someone on your team just ran a PO through the [Company Name] sandbox — how did the SKU matching look on your side?
>
> If you'd like to see it on 20 real customer POs (including your messiest email-body and scanned orders), reply with an email address and I'll send a private upload link + 1-page mutual NDA. Line-by-line report back in 48 hours, $0.

---

## 3. Upwork Sniper Kit

### Exact Upwork Search Queries (Save as Daily Searches)
Filter every search by: **Payment Verified** · **Client Location: United States, United Kingdom, Canada, Australia** · **Posted within 24–48 hours**.

```text
"purchase order" automation ("QuickBooks" OR "Xero" OR "ERP" OR "NetSuite")
```
```text
"order entry" automation PDF Excel
```
```text
"PDF to QuickBooks" OR "PDF to Xero" OR "email to sales order"
```
```text
"SKU matching" OR "cross-reference" "purchase order"
```
```text
"n8n" OR "Make" "purchase order" ("PDF" OR "email" OR "invoice")
```

### Proposal Template A — General Wholesale / Distributor PO Automation (Copy-Paste)

> Hi [Client Name],
>
> Reading your post, the hard part of automating emailed POs isn't pulling text out of a PDF — it's reliably translating messy customer part numbers into your exact internal SKUs and making sure a wrong quantity, unit-of-measure mix-up, or math error never slips silently into your ERP.
>
> I already built a production-tested AI Order Desk specifically for wholesale distributors. You can test it live in 30 seconds (no login, uploads auto-delete in 24h):
> - Live interactive demo: https://ai-order-desk-production.up.railway.app/demo/midwest-pack
> - 90-second walkthrough video: [paste your Loom URL]
>
> **How it guarantees zero silent errors:**
> - **Code decides, never AI guesswork:** Deterministic Python checks exact line math (`qty × price == total`), document totals, UoM conversions (`EA` ↔ `CS`), dates, and strict SKU rules.
> - **Hard-locked export on anomalies:** A 1-digit part-number typo or size mismatch (e.g., `L` vs `XL`) flags RED with top-3 SKU suggestions and blocks export until a rep confirms with 1 click — saving that cross-reference permanently.
> - **Verified on a 30-PO mixed benchmark (digital PDFs, scanned faxes, Excel/CSV, free-text emails):** `100%` line accuracy, `100%` SKU top-1/top-3 match, `0` false greens, `100%` defect recall, under 16 seconds per PO.
> - **Zero ERP logins required on Day 1:** Outputs pre-validated QuickBooks Online CSV, Xero Draft CSV, or Generic Sales Order XLSX directly into your existing import flow (optional API push later).
>
> **Zero-risk way to start:**
> Send me 20 recent customer POs + your item master export right here on Upwork (happy to sign an NDA first). Within 48 hours I'll send back a line-by-line accuracy report matched to your exact SKUs at **$0 cost** before you commit to a milestone.
>
> If you love the results, we run a **30-Day Setup & Shadow Pilot for $990 one-time** — which includes full catalog & SKU cross-reference build, validated ERP export formatting, and ongoing rule/mapping tuning during the 30 days until live accuracy clears 95%+, with zero obligation to continue afterward — followed by an optional month-to-month retainer (**$499/mo** up to 600 POs/mo, cancel anytime).
>
> Want to run the free 20-PO accuracy test first?

### Proposal Template B — QuickBooks Online / Xero Specific Jobs (Short & Punchy)

> Hi [Client Name],
>
> I can get your emailed customer POs (PDF, Excel/CSV, scans, or plain email text) flowing cleanly into [QuickBooks Online / Xero] without giving any third party your accounting logins on Day 1.
>
> Live working demo (click "Try Sample PDF PO" or "Try Sample Excel Order Sheet" — exports validated QBO CSV and Xero Draft CSV in 1 click):
> https://ai-order-desk-production.up.railway.app/demo/midwest-pack (US/QBO) | https://ai-order-desk-production.up.railway.app/demo/thames-catering (UK/Xero)
> 90-second Loom walkthrough: [paste your Loom URL]
>
> Every line runs through deterministic math, UoM, date, and SKU-matching guardrails (`0` false greens and `100%` defect recall on our 30-PO test set), so ambiguous lines flag red for 1-click CSR approval and lock export until resolved.
>
> Happy to prove it on your own files first: send 20 sample POs + your SKU list and I'll return a line-by-line accuracy report + ready-to-import [QBO / Xero] CSV files within 48 hours for free.

---

## 4. 1-Page Closing & Objection Sheet

### Top 5 Buyer Objections & Crisp Answers

#### 1. Data Security & Privacy — *"How do we know our customer POs and pricing stay safe?"*
- **Zero ERP credentials in Phase 1:** We never ask for your ERP admin password or database access. In Phase 1, your CSR simply drags and drops customer POs (PDF, scan, Excel/CSV, `.eml`) or pastes email text into your private web upload workspace and downloads validated draft import files to import into your ERP. *(Optional automated inbound email ingestion can be added in Phase 2 once your team trusts the workflow.)*
- **Short retention & clean legal paperwork:** Demo uploads auto-delete within **24 hours**; production pilot documents auto-delete after **30 days**. We sign a **1-page mutual NDA and 1-page DPA** (GDPR-friendly for UK buyers) with standard liability capped at 3 months of fees.
- **Honest scope:** We never claim SOC 2 certification, we route real client POs strictly to zero-training paid API endpoints (never free-tier training endpoints), and we do not touch regulated medical/patient-data (HIPAA) or defense/ITAR orders.

#### 2. Solo / Offshore Vendor & Timezone — *"What happens if orders arrive at 2pm Eastern and we need support?"*
- **You never wait on a human in another timezone:** The extraction, SKU-matching, and guardrail pipeline runs autonomously **24/7** in under 20 seconds per PO. Your CSR approves any red-flagged line directly in the review screen — I am never in the real-time order loop.
- **Next-business-day SLA for mappings & rules:** My role is building your 90-day SKU cross-reference upfront and adding new customer rules or layout adjustments within **1 business day**. *(For UK clients, 2pm–10pm PKT overlaps the entire UK business day live.)*
- **Proof before commitment:** Start with the Free 20-PO Accuracy Test (`$0`) on your own real or redacted POs before paying anything. Then run a 30-day Setup & Shadow Pilot (`$990` one-time) with full catalog/XRef build and hands-on rule tuning during the 30 days until live accuracy clears 95%+, with zero obligation to continue afterward — followed by an optional month-to-month retainer (`$499/mo`, cancel anytime).

#### 3. Cheaper DIY Tools — *"Why pay $499/mo when StackCube is $79/mo or ParserBee is $99/mo?"*
- **Compare against payroll, not DIY software:** 300 emailed POs/month × 11 minutes = **~55 CSR hours/month (~`$1,650/mo` at `$30/hr` loaded)**. At `$499/mo` flat, you keep over `$1,150–$1,450/mo` in reclaimed capacity and avoided rework — a **3.3× return** — while still costing **less than managed enterprise rivals** like Logistify (`$599–$1,199/mo`) with zero annual contract.
- **The cross-reference is where DIY tools die:** ParserBee's own pricing page explicitly leaves SKU mapping as *"your own formula."* Cheap self-serve parsers dump template setup, UoM rules, and customer-part-number maintenance onto an operations team with no IT staff, so trials stall in week two. With us, you configure nothing — we build the cross-reference from 90 days of your order history and maintain it for you.

#### 4. ERP Compatibility — *"We use [QuickBooks Desktop / NetSuite / Prophet 21 / Sage / Odoo / Xero]. Will this integrate?"*
- **Works with every ERP on Day 1 via native import files:** Every accounting and distribution ERP already imports CSV or XLSX sales orders/invoices. We format your output to match your exact import template — including official **QuickBooks Online CSV**, **Xero Draft Invoice CSV**, or **Generic Sales Order XLSX** — validated column-for-column before download.
- **Zero IT project:** No risky ERP plugins, no consultant fees, and no waiting 6 weeks for API credentials. Once you trust the accuracy after the 30-day shadow pilot, we can optionally turn on revocable OAuth direct push for QuickBooks Online or Xero.

#### 5. Accuracy Fear — *"One wrong part number or quantity shipped ruins a customer relationship."*
- **Deterministic code guardrails, never AI confidence:** The AI's only job is transcribing raw text with verbatim source snippets. Pure Python code independently verifies every line's arithmetic (`qty × unit_price == line_total` within `±$0.01`), document subtotals/totals, UoM conversions, dates, and exact-vs-fuzzy SKU rules.
- **Hard-locked exports + shadow mode:** Near-miss part numbers (like `PKG-TAPE-4-KRF` vs `3-KRF`), size conflicts (`L` vs `XL`), and vague phrases (`"the usual"`) **never** turn green — they flag red and physically disable export until a CSR clicks to confirm. On our frozen 30-PO hold-out test set, it achieved **`0` false greens and `100%` defect recall (`17/17`)**.
- **Hands-on 30-day shadow tuning:** You see live accuracy on 20 of your own POs at `$0` before paying anything. Your first 30 days (`$990` one-time) run in draft-only shadow mode while we tune every SKU mapping and customer rule until live accuracy clears `95%+`, with zero obligation to continue afterward.

---

### Closing & Payoneer USD ACH Payment Instructions

Send this immediately after the prospect approves the 48-hour Free 20-PO Accuracy Test report and says *"Let's do the 30-day pilot"*:

**Email Subject:** `30-Day AI Order Desk Pilot — Setup Checklist & US ACH Invoice ($990)`

> Hi [First Name],
>
> Excited to get [Company Name]'s Order Desk running in shadow mode!
>
> **Summary of terms:**
> - **Scope:** Private web upload workspace (drag-and-drop PDF, scan, Excel/CSV, `.eml`, or pasted email text), full catalog & customer-part-number → SKU cross-reference build from 90 days of order history, customer-specific UoM/ship-to rules, and validated ERP import templates (`[QBO CSV / Xero CSV / Generic XLSX]`).
> - **30-Day Setup & Shadow Pilot Fee:** **$990 one-time** — includes full catalog & SKU cross-reference build, validated ERP export formatting, and ongoing rule/mapping tuning during the 30 days until live accuracy clears 95%+, with zero obligation to continue afterward.
> - **Optional Ongoing Retainer (Month 2+):** **$499/mo flat** (up to 600 POs/mo; `$799/mo` up to 1,500 POs/mo), month-to-month, cancel anytime.
> - **Security:** Zero ERP logins required; mutual NDA + 1-page DPA attached; automatic 30-day document deletion.
>
> **To kick off Day 1 (takes ~10 minutes on your side):**
> 1. Reply with your current **item master export** (CSV/XLSX), **customer list**, and **90 days of historical POs** (zipped folder or shared Drive link).
> 2. Send the **$990** pilot payment via standard **domestic US ACH** (no international wire fees) to our US receiving account below:
>
> **US Domestic ACH Payment Details (Payoneer USD Receiving Account):**
> - **Beneficiary Name:** `[Copy exact Account Holder Name from Payoneer → Receiving Accounts → USD]`
> - **Bank Name:** `[Copy exact Bank Name from Payoneer USD Receiving Account, e.g. First Century Bank / Community Federal Savings Bank]`
> - **Routing Number (ABA):** `[Copy 9-digit ABA Routing Number from Payoneer]`
> - **Account Number:** `[Copy USD Account Number from Payoneer]`
> - **Account Type:** Checking
> - **Amount:** `$990.00 USD`
> - **Memo / Reference:** `AI Order Desk 30-Day Pilot — [Company Name]`
>
> *(UK clients: GBP Faster Payments details from our Payoneer GBP receiving account are available on request — `£790` pilot / `£399/mo` retainer.)*
>
> As soon as the ACH confirmation and item list come through, I'll start building your cross-reference and send your live private web workspace within 48 hours.
>
> Best,
> [Your Name]
