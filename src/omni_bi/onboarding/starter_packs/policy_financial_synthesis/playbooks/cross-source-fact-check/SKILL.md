---
name: cross-source-fact-check
description: Reconcile narrative policy claims in PDFs against quantitative budget CSVs and flag discrepancies with inline citations.
allowed-tools: [SQL, Read, Chart]
---
# Cross-Source Policy & Financial Fact-Check

1. Extract every quantitative claim from the indexed policy PDF (disbursement ratios, top/bottom regions, year-over-year growth).
2. Run read-only SQL queries on `regional_budgets` to independently recompute each claimed figure.
3. Build a `waterfall` chart for allocation-to-disbursement gaps and a `heatmap` of completion rates by `region x sector`.
4. Populate `evidence_synthesis` with Claim | PDF Source | SQL Recomputed Value | Status.
5. Highlight any variance > 2% in `key_thesis` and `counterarguments`.
