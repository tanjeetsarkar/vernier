---
name: variance-outlier-brief
description: Rank underperforming region-sector pairs by undisbursed budget gap and audit findings count.
allowed-tools: [SQL, Chart]
---
# Variance & Outlier Brief

1. Aggregate `SUM(allocated_usd_m - disbursed_usd_m)` and `SUM(audit_findings_count)` by `region, sector`.
2. Rank bottom 5 pairs and merge results into `regional_heatmap` and `source_lineage`.
