---
name: financial-research
description: Compare reported company results, verify figures in filings, and explain financial changes with source and period reconciliation. Use for filing-based company or financial statement research.
---

# Financial research

1. Resolve the issuer, exchange and ticker or regulator ID before comparing figures. Use `web_search_tool` to find regulator filings or issuer reports and `web_scraper_tool` to read the actual statement and reporting dates. Prefer annual filings for fiscal-year comparisons.
2. For every figure, capture the statement line or XBRL tag, consolidation scope, period start and end, currency, scale, and filing link. Match units, currency, and duration. Check comparatives and amended filings for restatements. If evidence disagrees, identify the exact conflict before using a figure.
3. For one monetary fact across two consecutive full fiscal years in US SEC filings, use the scraper's `mode="edgar_annual"` with the verified CIK, standard XBRL tag, currency, and both fiscal year-end dates. Match the returned issuer to the request. Check each filing link. Use the tool's calculated change and source periods. The tool picks the latest filed comparable observation for each period and surfaces conflicting values on the latest filing date.
4. For other comparisons, report the observed inputs and formula. If evidence is missing, incomparable, or lacks a validated calculation, describe the limitation and present the supported figures. For a current market figure, require a timestamped source and distinguish it from reported financials.
5. Present a compact table with the period, exact figure, units, and source. Explain changes the filings explicitly attribute to specific causes, and label your inferences.
