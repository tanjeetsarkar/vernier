"""Static validation for LLM-authored analytical SQL (defense in depth before a read-only run)."""

from __future__ import annotations

import re

import duckdb

from omni_bi.store.base import SqlSecurityError

FORBIDDEN_KEYWORDS = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "COPY",
    "ATTACH",
    "DETACH",
    "INSTALL",
    "LOAD",
    "PRAGMA",
    "CALL",
    "EXPORT",
    "IMPORT",
    "SET",
    "RESET",
    "VACUUM",
    "CHECKPOINT",
    "TRUNCATE",
    "MERGE",
    "GRANT",
    "USE",
)
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(FORBIDDEN_KEYWORDS) + r")\b", re.IGNORECASE)
_LITERAL_RE = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")
_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_PATH_SCAN_RE = re.compile(r"\b(FROM|JOIN)\s*\(?\s*'", re.IGNORECASE)
_FILE_FUNCS_RE = re.compile(
    r"\b(read_\w+|glob|sniff_csv|parquet_\w+|query_table|query)\s*\(", re.IGNORECASE
)


def strip_literals_and_comments(sql: str) -> str:
    return _LITERAL_RE.sub("''", _COMMENT_RE.sub(" ", sql))


def validate_readonly_sql(sql: str) -> str:
    """Return the single SELECT statement text, or raise `SqlSecurityError`."""
    if not sql or not sql.strip():
        raise SqlSecurityError("empty SQL")
    bare = strip_literals_and_comments(sql)
    if ";" in bare.strip().rstrip(";"):
        raise SqlSecurityError("multiple statements are not allowed")
    if match := _FORBIDDEN_RE.search(bare):
        raise SqlSecurityError(f"forbidden keyword: {match.group(1).upper()}")
    if _PATH_SCAN_RE.search(_COMMENT_RE.sub(" ", sql)):
        raise SqlSecurityError("string-literal table sources (file paths) are not allowed")
    if match := _FILE_FUNCS_RE.search(bare):
        raise SqlSecurityError(f"file/table functions are not allowed: {match.group(1)}")
    parser = duckdb.connect(":memory:")
    try:
        statements = parser.extract_statements(sql)
    except duckdb.Error as exc:
        raise SqlSecurityError(f"SQL could not be parsed: {exc}") from exc
    finally:
        parser.close()
    if len(statements) != 1:
        raise SqlSecurityError("exactly one statement is required")
    if statements[0].type != duckdb.StatementType.SELECT:
        raise SqlSecurityError("only SELECT queries are allowed")
    return statements[0].query.strip().rstrip(";")
