"""Bound matching to candidates sharing an informative name token and compatible country."""

import asyncio

import duckdb

from omni_bi.investigation.resolver import NameBlock


async def block_entity_names(
    tokens: list[str], country: str | None, candidates: list[NameBlock]
) -> set[str]:
    if not tokens or not candidates:
        return set()

    def query() -> set[str]:
        records = [candidate._asdict() for candidate in candidates]
        with duckdb.connect(
            ":memory:", config={"threads": 1, "enable_external_access": "false"}
        ) as conn:
            rows = conn.execute(
                """
                SELECT candidate.entity_id FROM UNNEST(?) AS t(candidate)
                WHERE (candidate.country IS NULL OR ? IS NULL OR candidate.country = ?)
                  AND list_has_any(candidate.tokens, ?)
                """,
                [records, country, country, tokens],
            ).fetchall()
        return {row[0] for row in rows}

    return await asyncio.to_thread(query)
