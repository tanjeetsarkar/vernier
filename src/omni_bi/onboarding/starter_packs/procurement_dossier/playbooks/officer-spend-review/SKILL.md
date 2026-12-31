---
name: officer-spend-review
description: Rank approving officers by sole-source award concentration and flagged-vendor spend.
allowed-tools: [SQL, Chart]
---
# Approving Officer Spend Review

1. Compute award count, total spend, and single-bid ratio per `approving_officer_id`.
2. Identify officers exceeding 25% sole-source or simplified-quote share.
3. Merge findings into `spend_and_thresholds` and `flagged_vendors` without duplicating sections.
