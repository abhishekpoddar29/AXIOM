---
name: financial-research
description: Perform institutional-grade equity and financial statement research with primary filing/PDF verification, accounting reconciliation, peer multiples, cash-flow sustainability checks, SOTP/scenario valuation math, and optional sandbox quantitative modeling (Yahoo Finance/Python). Use for company analysis, stock verdicts, earnings reviews, and financial comparisons.
---

# Financial Research (Buy-Side Standard)

Produce concise, verifiable, decision-ready investment analysis (not personalized investment advice). Every figure must reconcile cleanly, every accounting distortion must be exposed, and every unverified gap must be flagged honestly.

## 1. Identity, Primary Filings & Market Data

1. **Resolve exact identity first:** Confirm issuer name, exchange, ticker (e.g., `HXL`, `ITC.NS`), regulator ID (CIK/CIN), reporting currency, scale (`$M`, `₹ crore`), and fiscal calendar (e.g., Indian FY ends Mar 31: FY27 = Apr 2026–Mar 2027).
2. **Read primary filings directly (including PDFs):** Use `web_search_tool` to find official NSE/BSE/issuer investor-relations PDFs, earnings releases, and filings, and read them directly with `web_scraper_tool` (supports public HTML, plain text, and PDF documents up to 8 MiB / 40 pages with `offset` paging).
3. **US SEC EDGAR:** For US issuers when `AXIOM_SEC_USER_AGENT` is configured, use `web_scraper_tool(mode="edgar_annual")` with verified CIK, standard XBRL tag, currency, and exact fiscal year-end dates. If EDGAR is unavailable, disclose that explicitly and cite the exact secondary sources used.
4. **Yahoo Finance & Python Quantitative Modeling (Sandbox):** When a writable project and Docker Sandbox (`run_candidate_check`) are available and network access for data (`network_mode="deps"`) is permitted by the user's task, run a small Python script in the sandbox (using `yfinance` or Yahoo Finance public JSON endpoints + Python arithmetic) to pull timestamped share prices, 50/200-DMA, market cap, diluted share count, peer multiples, and verify all valuation math (EV, ROIC, FCF coverage, Bear/Base/Bull IRR, and SOTP) programmatically rather than by mental arithmetic. If sandbox/Yahoo Finance is unavailable, compute every ratio explicitly and verify all formulas before answering.
5. **Reconcile conflicts:** If two sources disagree (e.g., guidance top-end or revenue figures), state the exact conflict, pick the most authoritative source, and explain why. Never blend incompatible periods, currencies, or standalone vs. consolidated statements.

## 2. Accounting & Quality-of-Earnings Audit (Non-Negotiable)

Check these five traps on **every** company:

1. **Net Cash vs. Reserves (Never Confuse Equity With Cash):**
   * Shareholders' reserves / retained earnings are **equity, NOT cash**.
   * Always compute Net Debt / Net Cash strictly from **Cash & Cash Equivalents + Current/Marketable Treasury Investments − Total Borrowings** (noting lease liabilities when material). If exact cash/investments aren't verified, state that explicitly.
2. **Tax & Accounting Regime Breaks:**
   * Flag distortions that break headline comparability: Ind-AS GST-vs.-Excise gross revenue shifts (GST is excluded from revenue; Excise Duty is included in gross revenue), demergers, divestitures, acquisitions, and one-off other income.
   * Strip one-off gains/losses explicitly to show **underlying** EPS and growth, and pivot to Operating Profit / Segment PBIT when headline revenue is distorted.
3. **GAAP vs. Adjusted EPS Reconciliation:**
   * Never just note a gap — identify **what drove the gap** (recurring stock-based compensation vs. genuinely one-time restructuring, amortization, or asset impairments).
4. **Cash-Flow & Payout Sustainability (Avoid Aggregator Yield Traps):**
   * Never present trailing **debt-funded buyback yield** as sustainable ongoing shareholder yield.
   * Always compute **annual dividend cash outflow (`DPS × diluted shares`) + net buybacks** and compare directly against **actual Free Cash Flow (FCF)**.
   * Report **both** full-year and **TTM payout ratios** (especially when TTM earnings are declining).
5. **Return on Capital vs. Cost of Capital:**
   * Compare **ROIC / ROCE** against estimated **WACC** (or cost of equity) and explain whether the multiple assumes the spread widens or holds.

## 3. Mandatory Valuation & Structural Risk Pillars

A complete equity verdict must include all four:

1. **Peer Comparison Table (No Valuation in a Vacuum):**
   * Benchmark the issuer against **3–4 actual sector peers** on forward/trailing P/E, EV/EBITDA, ROE/ROIC, and revenue/EPS growth. State clearly whether any discount/premium is mispricing or a justified risk adjustment.
2. **Explicit Bear / Base / Bull Endpoint Math (2–4 Year Horizon):**
   * Show the concrete 3-line math behind your verdict: `Projected Revenue × Operating Margin → EBIT / Net Income / Diluted EPS × Exit Multiple = Implied Target Price → Implied Price CAGR + Dividend Yield`.
   * **Conglomerates / Multi-Segment Businesses:** Always include a concise **Sum-of-the-Parts (SOTP)** table valuing major segments + net cash separately to expose the **implied multiple** on the core legacy engine.
3. **Customer Concentration & Structural Overhangs:**
   * Quantify top-customer or OEM concentration (e.g., % of sales tied to Airbus/Boeing or a single platform/regulator).
   * Audit **shareholder supply overhangs**: FII/DII flow trends, short interest, AND **remaining parent/promoter/anchor stakes** (not only subsidiary exits).
   * Name upcoming dated catalysts (next earnings date, Union Budget / regulatory hearings, rate decisions, debt-target milestones).
4. **Actionable Verdict & Falsification Triggers:**
   * Lead with a clear stance (*Strong Buy / Moderate Buy / Staged Accumulate / Hold / Avoid*) and exact portfolio role (compounder, cyclical recovery, defensive income).
   * End with concrete numeric **Upgrade Triggers** (`→ Stronger buy if...`) and **Invalidation / Exit Triggers** (`→ Sell / avoid if...`).

## 4. Pre-Publish Self-Audit

Before delivering the final answer, verify:
* **Arithmetic:** `EV = Market Cap + Total Debt − Cash & Marketable Investments`; `P/E = Price / EPS`; `Dividend Yield = Annual DPS / Price`; `Annual Dividend Outflow = DPS × Diluted Shares`; `P/FCF = Market Cap / FCF`.
* **Calendar dates:** Verify exact day/month intervals between cited news events (never miscount days between dates).
* **Epistemic transparency:** Include a brief **"What I Could Not Verify & Source Notes"** section listing primary filings read vs. unavailable, any source discrepancies, and timestamp of market price data.
