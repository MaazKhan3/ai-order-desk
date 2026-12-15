# BUSINESS_CASE.md — "Done-For-You AI Order Desk" for Independent Wholesale Distributors

**Research date:** 2026-12-09 (live browser sessions + web search)
**Evidence labels:** **[verified live]** = read on the vendor's own page today by browser · **[secondary]** = search-engine/third-party source, re-check at purchase · **[estimate]** = my assumption, conservative by design

---

## 1. The Winning Side Hustle

**Niche:** A done-for-you AI order-entry service, sold as a hybrid of productized service and software, for **independent wholesale distributors in the US and UK** with 10–150 staff that receive **150–1,500 emailed purchase orders per month**. Target verticals are industrial/MRO, packaging, jan-san, and food-service disposables. Their POs arrive as PDFs, Excel files, and plain email text in many different layouts.

**Buyers:** **Operations Manager / Customer Service (Inside Sales) Manager** is the champion. **Owner / GM / COO** signs.

**The problem in one sentence:** Every day their customer-service reps spend 8–15 minutes per order re-keying messy customer POs and translating the customer's own part numbers into the distributor's SKUs, at a cost of **$8–$15+ per order** and a 1–3% error rate. We turn each PO email into a validated, SKU-matched, ERP-ready sales order in under 30 seconds. We charge a flat monthly fee, with no annual contract and no software for the client to configure. *(Cost and error benchmarks [secondary]: APQC / Conexiom / OrderSync industry figures.)*

**Offer (patched by the Red-Team in §3):**
| Step | What the client gets | Price |
|---|---|---|
| Free accuracy test | They send 20 real POs. Within 48h they get a line-by-line accuracy report against their own item master. | $0 |
| Paid 30-day Setup & Shadow Pilot (includes setup) | Private web upload workspace, full catalog & SKU cross-reference built from 90 days of order history, customer rules, validated ERP import templates, shadow mode + ongoing tuning until live accuracy clears 95%+ | **$990 one-time** (zero obligation to continue afterward) |
| Retainer | Up to 600 orders/mo, rule and mapping changes within 1 business day, monthly accuracy and hours-saved report | **$499/mo**, month-to-month |
| Retainer (Growth) | Up to 1,500 orders/mo | $799/mo |

---

## 2. Live Proof of Demand

### 2a. Competitors prove distributors pay, and show where the gap is
| Vendor | URL | Live Dec-2026 pricing | Segment | SKU matching? | Status |
|---|---|---|---|---|---|
| **Logistify AI** | https://logistify.ai/pricing/ | Core **$599/mo** (500 tasks, ~25 orders/day); Business **$1,199/mo** (~70 orders/day); annual $499 / $999. **Paid pilot "$1,000 for 30 days"** | SMB–mid distributors (QB Desktop/Online, NetSuite, BC, Odoo, Cin7, Unleashed) | Yes | [verified live] |
| **Evolio.ai** | https://evolio.ai/pricing | e.g. 250 orders/mo = **$270** ($1.08/order); free 20-order pilot, "no subscription until 80% accuracy" | SMB–mid (QBO, QB Enterprise, Sage 50, Xero, Zoho, NetSuite, P21…) | Yes | [verified live] |
| **StackCube** | https://www.stackcube.io/pricing | Starter **from $79/mo** (500 orders), Growth $239, Scale $479; 30-day trial | SMB distributors | Yes ("AI SKU matching") | [verified live] |
| **Lido** | https://www.lido.app/pricing | $29 / $119 / $199 per mo (100–1,000 pages); Enterprise **from $35,000/yr** | SMB → enterprise | Fuzzy SKU match | [verified live] |
| **Nanonets** | https://nanonets.com/pricing | $100/mo for 100 credits after $50 free; $0.02–$0.30 per block | Developer/SMB → enterprise | Yes (Order Mgmt) | [verified live] |
| **ParserBee** | https://parserbee.com/pricing/ | $29 / $99 / $249 per mo | SMB self-serve | **No.** Their own page says SKU mapping "is your own formula" | [verified live] |
| **Parseur / Docparser / PurchaseOrders.io** | parseur.com/pricing · docparser.com/pricing · purchaseorders.io/pricing | Free–$499/mo, $39–$159/mo, $49–$499/mo | Self-serve extraction | No (raw extraction only) | [verified live] |
| **Conexiom, Mercura, Cloudsquid, Qvery** | conexiom.com · mercura.ai · cloudsquid.io · qvery.ai | **No public pricing, demo only**, enterprise/annual contracts (Graybar, Fastenal, SAP, Dynamics) | Enterprise | Yes | [verified live] |

### 2b. Freelance and agency benchmarks (buyers already pay humans for this)
- **Upwork, "Invoice & PO Processing Automation Specialist": $4,750 fixed**, posted ~3 weeks ago. [verified live, upwork.com/nx/search/jobs/?q=order%20entry%20automation]
- **Upwork, "n8n expert to take over our Shopify order admin": $600 fixed.** The client does 300–400 orders/mo and spends **~15 hrs/week** copy-pasting. [verified live]
- **Upwork, "Claude AI + QuickBooks Online Integration (80–90 clients + check OCR)": $2,000 fixed.** [verified live]
- **Upwork, "Agentic AI Developer: email PDF, Xero, QuickBooks invoice parsing": $10–$25/hr.** This shows the price floor for one-off freelance builds, and why we sell a retainer instead. [verified live]
- **Agency rate card (BetOnAI, Nov 2026):** "Care & Feeding" automation retainers **$650–$1,200/mo**; e-commerce order-ops builds **$2,400–$5,500 + $800 AI layer**. [secondary: betonai.net]
- **Upwork X-Ray (Oct 2026):** median offered AI-agent rate $30/hr, n8n $25/hr. One-off gig work is a race to the bottom, so we don't sell hours. [secondary]

### 2c. The exact unmet gap we exploit
The market has split into two camps, and a large group of buyers sits between them:
1. **Self-serve tools at $29–$270/mo** (ParserBee, Parseur, Docparser, StackCube, Evolio, Lido). The distributor still has to configure templates, build and maintain the customer-part-number → SKU cross-reference, and wire up the ERP import. A 25-person distributor has **no ops or IT person to do that**, so trials stall.
2. **Enterprise and managed AI at $599–$1,199/mo and up, mostly annual** (Logistify, Conexiom, Mercura, Cloudsquid, Lido Enterprise from $35k/yr). These need a demo and a contract, and are built for big ERPs.

**Our wedge:** done for you, month-to-month, **$499/mo, below Logistify's $599 Core tier and with no annual lock-in**. We build the cross-reference ourselves from the client's order history. The cross-reference is the hard part, and self-serve tools push it back onto the buyer. Our $990 paid pilot matches Logistify's verified $1,000 pilot, so the price point is already accepted in this market.

### 2d. Why the other 4 candidates were eliminated
| Candidate | Live evidence | Verdict |
|---|---|---|
| Recruitment CV reformatting | CVReady $49/mo (100 CVs), RefineCV **free tier** + $50/mo, Allsorter from $16/mo [verified live] | **Killed.** Cheap self-serve tools already serve this. Candidate personal data adds GDPR risk. |
| Bookkeeper receipt/invoice capture | Hubdoc / Smart Document Capture **included free in every Xero plan**; AutoEntry $13/mo; Dext from $17.70/client [verified live] | **Killed.** The free bundled tool sets the price. |
| Clay / GTM-engineering retainers | Agencies charge $5,000–$24,000/mo (advancedclient.io, revpartners.io), but Clay has a **free plan** and a $50 Flex tier [verified live] | **Killed.** Heavily saturated with freelancers (including in Pakistan). Results depend on meetings booked, which invites billing disputes. |
| AI RFP / tender response | AutoRFP $833–$1,299/mo (annual); DeepRFP self-serve $89/user/mo [verified live] | **Killed.** Self-serve already undercuts us. The service is project-based (lumpy revenue), and win rates depend on domain expertise and native-language polish, which is a trust wall. |
| **Distributor AI order entry** | Logistify $599–$1,199/mo + $1,000 pilot; Upwork $4,750 PO job; $8–$15/order manual cost | **Winner.** Recurring daily pain, hard ROI math, async demo, no certification needed. |

---

## 3. Red-Team Audit & Patches

### Risk 1: "Why pay you $499 when StackCube is $79 and Evolio gives a free pilot?"
*Attack:* Cheap and free-trial competitors with SKU matching exist [verified live]. Evolio supports 10 ERPs and charges ~$1.08/order. A procurement-minded owner will price-shop.
**Patches baked into the offer:**
- **Anchor against payroll, not software.** 300 orders × 11 min ≈ 55 hrs/mo of CSR time, worth ~$1,650/mo at $30/hr loaded cost [secondary benchmark]. $499 is about 30% of the labor it replaces, and every proposal opens with the client's own ROI number.
- **Sell the work that self-serve tools leave to the buyer.** We build the cross-reference from 90 days of order history, maintain customer-specific rules (UoM, ship-to, "the usual"), and apply rule changes within 1 business day. The buyer configures nothing.
- **Proof first, zero lock-in.** The Free 20-PO Accuracy Test ($0 on real or redacted POs) proves accuracy before the buyer pays anything. The $990 30-day Setup & Shadow Pilot includes full catalog/XRef build, validated ERP export formatting, and ongoing rule tuning during the 30 days until live accuracy clears 95%+ with **zero obligation to continue afterward** and **no annual contract**, unlike Logistify's annual-discount pricing.
- **Qualify for messy inputs.** Target distributors with many PO layouts, email-body orders, and customer part numbers that differ from their own SKUs, which is where template tools fail. Disqualify shops that are mostly EDI or have a single PO layout.

### Risk 2: Trust and data fear of an offshore solo vendor, plus payment friction
*Attack:* "A one-person shop in Pakistan wants access to our ERP and customer data?" UK buyers will also ask about GDPR. And how does a US AP clerk pay you?
**Patches baked into the offer:**
- **No ERP credentials in Phase 1.** The client's CSR drops customer POs (PDF, scan, Excel/CSV, `.eml`, or email text) into their private web upload workspace and downloads a validated draft import file in their exact ERP template. **Their own CSR clicks import.** Automated `orders@` email forwarding and native API push (via revocable OAuth for QuickBooks Online / Xero) come later in Phase 2.
- **Lightweight paperwork, no certification claims.** A one-page DPA and mutual NDA, auto-deletion of documents after 30 days, and liability capped at 3 months of fees. We never claim SOC 2. We **refuse regulated verticals** (medical/pharma with patient data, ITAR/defense distributors).
- **Payment rails that work from Pakistan today:** Clients pay into a **Payoneer USD receiving account by ACH, so it looks like a domestic US transfer. Fee: 1%** [verified live, payoneer.com/pricing]. Withdrawal to a PKR bank costs **1.2%–4%** [verified live]. Paddle **supports Pakistan sellers** at **5% + 50¢** [verified live]; keep it as a secondary rail for a future self-serve software tier, since Paddle approves only software products [estimate: confirm at Paddle onboarding].
- **Rails ruled out:** **Wise cannot issue USD account details to Pakistan addresses** [verified live, wise.com help 2810318]. **Stripe does not support Pakistan** [verified live, stripe.com/global]. **Lemon Squeezy closed new sign-ups on Nov 16, 2026** and shuts down Mar 31, 2027 [secondary].

### Risk 3: Delivery bottlenecks, timezone, and one bad order destroying trust
*Attack:* Every distributor runs a different ERP. Some POs are scanned faxes. US orders arrive between 7pm and 3am Pakistan time. One wrong quantity shipped and the client churns.
**Patches baked into the offer:**
- **30 days of shadow mode, drafts only.** Nothing auto-posts. Deterministic code guardrails, not LLM self-reported confidence, flag any line that fails math reconciliation, a required-field check, evidence verification, or the strict SKU match rules (see §5 criterion #4). The pipeline runs 24/7 on its own, and the **client's CSR approves flagged lines**, so the founder is never in the real-time loop. Our SLA covers next-business-day rule and mapping fixes only, which also removes the timezone problem.
- **Narrow Day-1 output scope.** We deliver an import file (CSV/XLSX) in the client's exact template, since every ERP accepts one. Native push comes later and only for documented APIs (QBO, Xero). Disqualify clients with more than 30% handwritten or fax POs.
- **Standard onboarding kit.** The client sends an item-master export, a customer list, and 90 days of POs, which keeps setup to about 10 hrs [estimate]. Capacity is capped at **8 clients** while this is a side hustle (~2–3 hrs/client/mo [estimate]).
- **Timezone bonus:** UK business hours are 2pm–10pm PKT, so UK distributors get live overlap and make a strong secondary market.

---

## 4. Exact Staged Investment Table & Unit Economics

### Stage 1: Build & Verify (hard cap: under $25)
| Item | Live price | Cost | Pakistan payment | Label |
|---|---|---|---|---|
| Primary .com domain (Porkbun) | $11.81/yr (renews at $11.81) | $11.81 | Card / PayPal [estimate] | [verified live] |
| Google Workspace Business Starter, 1 user, monthly flexible | $8.40/user/mo ($7.56 promo) | $8.40 | Intl.-enabled debit card or Payoneer card [estimate] | [verified live] |
| LLM API for dev on public/synthetic sample POs: Gemini free tier | $0 (fallback: OpenAI gpt-6-luna $0.10 in / $0.50 out per 1M tokens) | $0 | n/a | [secondary] / [verified live] |
| Hosting for the demo: Vercel Hobby or Railway Free ($5 credit) | $0 | $0 | n/a | [verified live] |
| Loom Starter (5-min cap is fine for a 2-min demo); Cal.com free | $0 | $0 | n/a | [verified live] |
| **Stage 1 total** | | **$20.21** (buffer $4.79) | | |

Notes: Vercel Hobby is non-commercial, so client-facing production moves to Railway in Stage 2. Gemini's free tier may use submitted data, so prospect POs are processed only on the paid API in Stage 2.

**Stage-1 gate (all must pass before spending another cent):** (a) the demo passes every criterion in §5 on a 30-PO test set, and (b) at least 3 of 15 free, manual LinkedIn DMs to distributor ops managers accept the free 20-PO accuracy test.

### Zero-Burn Acquisition Strategy (added 2026-12-12)
**Rule: Stage 2 cold-email spend ($544.38) stays frozen until Client #1 has paid the $990 pilot.** Client #1 comes only from zero-cost channels:
- **Manual LinkedIn DMs.** Personalized messages to Ops / Customer Service Managers at distributors, each with a link to their personalized `/demo/<company>` page or a 90-second Loom of it. Free LinkedIn accounts get very few personalized connection notes per month [estimate], so the default is: connect without a note, then DM after they accept, and comment on their posts.
- **Upwork PO-automation jobs.** Apply to live postings like the $4,750 "Invoice & PO Processing Automation Specialist" job, with a 2-minute demo link in every proposal. Use the free monthly Connects first. Any Connects purchased [estimate ~$0.15/Connect] come out of the Stage-1 buffer, and the API spend cap is lowered by the same amount, so Stage 1 stays under $25.
- **Effect:** maximum out-of-pocket cash before revenue is **$20.21**. The pilot's ~$950 net then pays for all of Stage 2, so cold email is self-funded. The month numbers in the path-to-profit table below now start in the month Client #1 pays.

### Stage 2: Outbound launch (first 90 days, released only after Client #1 pays the $990 pilot, see Zero-Burn rule)
| Item | Live price | 90-day cost | Label |
|---|---|---|---|
| 3 outreach domains (protect the primary domain) | $11.81/yr each | $35.43 | [verified live] |
| 6 cold-email inboxes (2 per domain), Workspace monthly | $8.40/inbox/mo | $151.20 | [verified live] |
| Primary inbox, months 2–3 | $8.40/mo | $16.80 | [verified live] |
| Smartlead Base (2k contacts, 6k sends/mo; warmup included [estimate]) | $39/mo | $117.00 | [verified live] |
| Apollo Basic, months 2–3 (month 1 on the Free plan) | $65/seat/mo (2,500 credits) | $130.00 | [verified live] |
| Email verification: MillionVerifier 10k credits (fallback: ZeroBounce 10k at $129 [verified live]) | $39 | $39.00 | [secondary] |
| Production hosting: Railway Hobby | $5/mo minimum usage | $15.00 | [verified live] |
| LLM API prepaid (Gemini 3.5 Flash-Lite $0.30 / $2.50 per 1M tokens ≈ $0.004/order) | | $10.00 | [secondary] + [estimate] |
| Payoneer annual fee (charged only if <$6k received in 12 months) | $29.95 | $29.95 | [secondary] |
| **Stage 2 total** | | **$544.38** | |
| **All-in program (Stage 1 + 2)** | | **$564.59**, leaving ~$435 contingency within the $1,000 cap | |

**Monthly run-rate after day 90** [estimate, built from verified prices]: 7 inboxes $58.80 + Smartlead $39 + Apollo $65 + hosting/LLM ~$20 + domains ~$3 ≈ **$200/mo**.

### Funnel math (conservative)
- Warmup: weeks 1–4 send nothing (3–4 week warmup). Sending starts in month 2.
- Capacity: 6 inboxes × 30 sends/day × 22 days ≈ **3,960 sends/mo**, or about **1,300 new contacts/mo** on a 3-step sequence [estimate; stays under Smartlead's verified caps].

| Metric | Conservative | Base |
|---|---|---|
| Positive reply rate | 1.0% → 13/mo | 1.25% → 16/mo |
| Reply → free accuracy test or call [estimate] | 50% → 6.5 | 50% → 8 |
| Close to $990 paid pilot | 15% → **~1.0/mo** | 20% → **~1.6/mo** |
| Pilot → retainer [estimate] | 80% → 0.8 new retained/mo | 80% → 1.3/mo |

### Unit economics per client
- Retainer: $499 − ~4% payment fees (Payoneer 1% in + ~3% PKR withdrawal) − ~$3 LLM (600 orders × $0.004) − ~$5 hosting share ≈ **$471/mo contribution, about 94% margin**.
- Pilot: $990 − 4% ≈ **$950**. **The first pilot alone repays the full $564.59 investment**, so break-even comes at client #1, expected in month 3.
- Client ROI: 300 orders × 11 min × $30/hr ≈ $1,650/mo of labor replaced, which is **3.3× the fee** [estimate on secondary benchmarks].

### Path to $2,000+/month net profit (conservative case)
| Month | Retained clients | Pilots | Gross | Net after fees & ~$200 tools |
|---|---|---|---|---|
| 1 | 0 | 0 | $0 | −$200 (warmup) |
| 2 | 0 | 0 | $0 | −$200 |
| 3 | 0 | 1 | $990 | **+$750 (break-even reached)** |
| 4 | 0.8 | 1 | $1,389 | ~$1,133 |
| 5 | 1.6 | 1 | $1,788 | ~$1,516 |
| 6 | 2.4 | 1 | $2,188 | ~$1,900 |
| 7 | 3.2 | 1 | $2,587 | **~$2,283: $2k+ net including pilot fees** |
| ~10 | 5.6 | 1 | — | **~$2,480 from retainers alone** ($2k recurring-only needs 5 clients) |

In the **base case**, recurring-only $2k net arrives around **month 7**. **Free upside channels** that are not in the math: Upwork inbound (the $4,750 PO job shows buyers post there), referral partnerships with QuickBooks ProAdvisors and Xero partners, and LinkedIn DMs.

---

## 5. The 2-Minute Proof-of-Value Deliverable

**What we build next: "Your PO → Your Order" instant demo.** This is a personalized, no-login web page for each prospect, plus a 90-second Loom version to embed in cold emails.

**The 2-minute flow:**
1. **0:00–0:20.** The prospect opens `demo.<brand>.com/<their-company>`. It is pre-loaded with **their own catalog**, scraped from their public website or product PDF, so they see their own SKUs immediately.
2. **0:20–0:50.** They drag in one real PO (PDF, Excel, or pasted email text), or click "Try a sample PO" written in *their customer's* language (e.g. "2 cs blue nitrile L, 10 rolls 18in stretch wrap").
3. **0:50–1:20.** A side-by-side view appears: the original PO with highlighted source fields | the extracted order header (PO #, ship-to, dates) and line items, **each matched to their SKU** with a confidence badge. Unmatched or ambiguous lines are flagged red with the top-3 suggested SKUs.
4. **1:20–1:45.** One click on **"Download ERP import file"** produces a CSV/XLSX in QuickBooks / Xero / generic sales-order import format.
5. **1:45–2:00.** A built-in ROI calculator (orders/month × minutes saved × loaded wage) and a button that starts the free 20-PO accuracy test.

**Strict pass/fail quality criteria. Every item must PASS on a 30-PO test set (10 digital PDFs, 5 scanned PDFs, 5 Excel/CSV, 10 email-body orders) before Stage 2 is released:**
| # | Criterion | Pass threshold |
|---|---|---|
| 1 | Header accuracy (PO #, customer, ship-to, requested date) | ≥ 97% of fields exactly correct |
| 2 | Line-level accuracy (qty, UoM, unit price, description) | ≥ 95% of lines fully correct |
| 3 | SKU match (top-1) against the provided catalog | ≥ 90% correct; ≥ 98% correct within the top-3 suggestions |
| 4 | **Zero silent errors**, enforced by **deterministic code guardrails, not LLM self-reported confidence**: (a) math reconciliation `qty × unit_price == line_total` (±$0.01, exact decimal math) and Σ lines == subtotal; (b) required-field checks (PO #, ship-to, date, item, qty); (c) strict exact-vs-fuzzy SKU tiers: only an exact identifier match (customer cross-ref, own SKU, MPN, GTIN) or a fuzzy match that clears every strict threshold can be green, and anything else is red with top-3 suggestions; (d) every extracted value must appear in the source document. LLM confidence can only push a line to red, never pull it to green. | 0 wrong lines shown green **and** 100% of deliberately injected defects flagged red |
| 5 | Speed | ≤ 30 sec per PO end-to-end (p95) |
| 6 | Unit cost | ≤ $0.02 per PO in LLM + hosting |
| 7 | Import file validity | Imports with 0 errors into a QuickBooks Online / Xero sandbox and a generic CSV template |
| 8 | Time-to-wow | A first-time user gets a matched order on screen in ≤ 60 sec, with no login and no instructions |
| 9 | Data hygiene | Demo uploads auto-delete within 24 hrs; this is stated on the page |
| 10 | Personalization | A new prospect's catalog demo page goes live in ≤ 15 min of founder time |

**Kill / pivot rule:** If criteria 2–4 cannot be passed after 2 weeks of iteration, or fewer than 3 of 15 prospects accept the free accuracy test, **stop before Stage 2** and re-evaluate. At that point the maximum loss is about $20.

---

### Source URLs (visited 2026-12-09)
logistify.ai/pricing · evolio.ai/pricing · stackcube.io/pricing · lido.app/pricing · nanonets.com/pricing · parserbee.com/pricing · parseur.com/pricing · docparser.com/pricing · purchaseorders.io/pricing · conexiom.com · mercura.ai · cloudsquid.io · qvery.ai · allsorter.com/pricing · cvready.co/pricing · refine-cv.com/pricing · autorfp.ai/pricing · deeprfp.com/pricing · dext.com/en/partner/pricing · hubdoc.com/pricing · xero.com/pricing-plans · autoentry.com/pricing · clay.com/pricing · advancedclient.io/pricing · revpartners.io/pricing · upwork.com job search (4 queries) · paddle.com/pricing · paddle.com/help (supported countries) · payoneer.com/pricing · wise.com/help/articles/2810318 · stripe.com/global · workspace.google.com/pricing · porkbun.com · namecheap.com · instantly.ai/pricing · smartlead.ai/pricing · zerobounce.net · apollo.io/pricing · vercel.com/pricing · railway.com/pricing · openai.com/api/pricing · loom.com/pricing · cal.com/pricing
**Not verified live (blocked or secondary):** Gemini API pricing page (auth redirect), MillionVerifier (load error), Zoho Mail (timeout), Loopio (load error), Lemon Squeezy (timeout; status from search snippets).
