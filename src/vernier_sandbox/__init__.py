"""Zero-secret ephemeral sandbox runner for Tier B plugin scripts, hooks, and workspace tools.

This package MUST NEVER import `omni_bi`, `vernier_harness`, `asyncpg`, `redis`, `boto3`, or
`duckdb`, and runs with zero credentials under default-deny egress.
"""

__version__ = "2.0.0"
