---
name: shell-company-audit
description: Detect threshold-splitting, single-bid clustering, and shared-director vendor networks across procurement CSVs and registry PDFs.
allowed-tools: [SQL, Read, Grep, Chart]
---
# Shell-Company & Threshold-Splitting Audit

1. Query `municipal_contracts` for awards within 10% below statutory bidding thresholds ($90,000–$99,999) and single-bid awards (`bid_count = 1`).
2. Group total spend by `vendor_name`, `approving_officer_id`, and `agency`; rank top outliers.
3. Cross-reference flagged vendor names against indexed corporate registry PDFs to extract shared directors, registered agents, or addresses.
4. Generate a `bar` or `scatter` visualization near the threshold and update `entity_network` with verified director-to-vendor triples.
5. Cite every figure with full dataset/document IDs and list unverified links under `fact_check_gaps`.
