---
name: pricing-positioning-check
description: Calculate effective 50-seat total annual cost including SSO and AI add-ons across competitors.
allowed-tools: [SQL, Chart]
---
# 50-Seat Effective Cost Check

1. Query Enterprise and Pro tiers in `saas_pricing` for `2025-Q4`.
2. Compute `50 * 12 * (monthly_price_usd + ai_addon_usd)` and flag SSO inclusion.
3. Merge results into `pricing_positioning` and highlight the lowest total cost option.
