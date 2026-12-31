---
name: monthly-competitor-refresh
description: Refresh competitor pricing deltas, AI add-on packaging, and sentiment shifts in place inside the Competitive Intelligence Brief.
allowed-tools: [SQL, WebSearch, WebFetch, Chart]
---
# Monthly Competitor Refresh Playbook

1. Compute quarter-over-quarter effective seat price (`monthly_price_usd + ai_addon_usd`) per vendor and tier via SQL.
2. Identify the largest price increases, newly paywalled features (e.g., SSO), and rating movements.
3. Update `pricing_positioning` in place with a stacked or grouped bar chart.
4. Upsert changed vendor rows in `feature_matrix` without duplicating existing vendors.
5. Cite exact rows and announcements so the Version Diff highlights only what changed.
