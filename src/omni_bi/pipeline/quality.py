"""Pandera-backed data quality gate: normalization, null spikes, schema drift, and DLQ split."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

import pandas as pd
import pandera.pandas as pa
import pyarrow.parquet as pq

from omni_bi.models import ColumnProfile, SemanticEntry, new_id, utcnow
from omni_bi.pipeline.models import DlqRecord, QualityCheckResult, QualityReport

MAX_DLQ_ROWS_PER_RUN = 10_000
NULL_SPIKE_THRESHOLD = 0.50

_CAMEL_RE_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_RE_2 = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_IDENT_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?$")
_SQL_KEYWORDS = frozenset(
    {
        "select", "from", "where", "group", "by", "order", "limit", "as", "and", "or", "not",
        "sum", "avg", "min", "max", "count", "distinct", "case", "when", "then", "else", "end",
        "cast", "try_cast", "null", "is", "in", "between", "like", "with", "join", "left", "right",
        "inner", "outer", "on", "having", "round", "coalesce", "quarter", "year", "month", "day",
    }
)


def normalize_column_name(raw: str) -> str:
    """Convert an arbitrary header into a clean `snake_case` identifier."""
    s = _CAMEL_RE_1.sub(r"\1_\2", str(raw).strip())
    s = _CAMEL_RE_2.sub(r"\1_\2", s).lower()
    s = _NON_ALNUM_RE.sub("_", s).strip("_")
    if not s:
        return "col"
    if s[0].isdigit():
        return f"col_{s}"
    return s


def _normalize_columns(df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, str], list[str]]:
    mapping: dict[str, str] = {}
    used: set[str] = set()
    renamed: list[str] = []
    new_cols: list[str] = []
    for raw in df.columns:
        raw_str = str(raw)
        base = normalize_column_name(raw_str)
        candidate = base
        idx = 2
        while candidate in used:
            candidate = f"{base}_{idx}"
            idx += 1
        used.add(candidate)
        mapping[raw_str] = candidate
        new_cols.append(candidate)
        if candidate != raw_str:
            renamed.append(f"{raw_str}->{candidate}")
    out = df.copy()
    out.columns = pd.Index(new_cols)
    return out, mapping, renamed


def _canonical_type(dtype_str: str) -> str:
    lower = dtype_str.lower()
    if any(tok in lower for tok in ("int", "bigint", "smallint", "tinyint")):
        return "int"
    if any(tok in lower for tok in ("float", "double", "decimal", "numeric", "real")):
        return "float"
    if "bool" in lower:
        return "bool"
    if "date" in lower or "time" in lower:
        return "datetime"
    return "str"


def _pandera_type(canonical: str) -> Any:
    match canonical:
        case "int":
            return "Int64"
        case "float":
            return float
        case "bool":
            return "boolean"
        case "datetime":
            return "datetime64[ns]"
        case _:
            return str


def expected_schema_from_profiles(columns: list[ColumnProfile]) -> dict[str, str]:
    return {col.name: _canonical_type(col.dtype) for col in columns}


def null_rates_from_profiles(columns: list[ColumnProfile]) -> dict[str, float]:
    return {col.name: col.null_pct / 100.0 for col in columns}


def _series_canonical_type(series: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(series):
        return "bool"
    if pd.api.types.is_integer_dtype(series):
        return "int"
    if pd.api.types.is_float_dtype(series):
        return "float"
    if pd.api.types.is_datetime64_any_dtype(series):
        return "datetime"
    non_null = series.dropna()
    if non_null.empty:
        return "str"
    as_str = non_null.astype(str).str.strip()
    if as_str.empty:
        return "str"
    sample = as_str.head(200)
    if sample.map(lambda v: bool(_ISO_DATE_RE.match(v))).mean() >= 0.8:
        return "datetime"
    bool_vals = {"true", "false", "1", "0", "yes", "no"}
    if sample.str.lower().isin(bool_vals).mean() >= 1.0 and not sample.str.isdigit().all():
        return "bool"
    coerced = cast(pd.Series, pd.to_numeric(sample, errors="coerce"))
    if float(coerced.notna().mean()) >= 0.8:
        valid_nums = coerced.dropna()
        if not valid_nums.empty and bool((valid_nums % 1 == 0).all()) and not bool(sample.str.contains(r"\.").any()):
            return "int"
        return "float"
    return "str"


def _coercion_check_column(col_type: str) -> pa.Column:
    return pa.Column(_pandera_type(col_type), nullable=True, coerce=True)


def _compatible_types(prior: str, current: str) -> bool:
    if prior == current:
        return True
    return {prior, current} == {"int", "float"}


def _referenced_semantic_columns(
    entries: list[SemanticEntry], known_columns: set[str]
) -> set[str]:
    refs: set[str] = set()
    for entry in entries:
        expr = entry.sql_expression or ""
        for token in _IDENT_RE.findall(expr):
            low = token.lower()
            if low in _SQL_KEYWORDS:
                continue
            if low in known_columns:
                refs.add(low)
    return refs


def _row_to_json(row: pd.Series) -> str:
    payload: dict[str, Any] = {}
    for key, val in row.items():
        if pd.isna(val):
            payload[str(key)] = None
        elif isinstance(val, pd.Timestamp):
            payload[str(key)] = val.isoformat()
        elif hasattr(val, "item"):
            payload[str(key)] = val.item()
        else:
            payload[str(key)] = val
    return json.dumps(payload, default=str)


def _extract_failing_rows(err: pa.errors.SchemaErrors) -> dict[int, list[str]]:
    reasons: dict[int, list[str]] = {}
    cases = err.failure_cases
    if cases is None or cases.empty or "index" not in cases.columns:
        return reasons
    for _, row in cases.iterrows():
        idx = row.get("index")
        if idx is None or pd.isna(idx):
            continue
        try:
            row_idx = int(idx)
        except (TypeError, ValueError):
            continue
        col = str(row.get("column") or "")
        check = str(row.get("check") or "validation_error")
        bad_val = row.get("failure_case")
        msg = f"column '{col}' failed {check} (value={bad_val!r})"
        reasons.setdefault(row_idx, []).append(msg)
    return reasons


def _coerce_column_safe(series: pd.Series, target: str) -> tuple[pd.Series, set[int]]:
    """Coerce one column deterministically, returning failing positional indices."""
    bad: set[int] = set()
    if target == "str":
        return series.where(series.isna(), series.astype(str)), bad
    if target in {"int", "float"}:
        numeric = cast(pd.Series, pd.to_numeric(series, errors="coerce"))
        newly_null = series.notna() & numeric.isna()
        if target == "int":
            non_int = numeric.notna() & (numeric % 1 != 0)
            bad_mask = cast(pd.Series, newly_null | non_int)
            bad.update(int(i) for i in series.index[bad_mask.to_numpy(dtype=bool)].tolist())
            return cast(pd.Series, numeric.where(~bad_mask).astype("Int64")), bad
        bad.update(int(i) for i in series.index[newly_null.to_numpy(dtype=bool)].tolist())
        return cast(pd.Series, numeric.astype(float)), bad
    if target == "datetime":
        parsed = pd.to_datetime(series, errors="coerce", format="mixed")
        bad_mask = series.notna() & parsed.isna()
        bad.update(int(i) for i in series.index[bad_mask.to_numpy(dtype=bool)].tolist())
        return parsed, bad
    if target == "bool":
        truthy = {"true", "1", "yes", "t", "y"}
        falsy = {"false", "0", "no", "f", "n"}
        out: list[bool | None] = []
        for idx, val in series.items():
            if pd.isna(val):
                out.append(None)
                continue
            low = str(val).strip().lower()
            if low in truthy:
                out.append(True)
            elif low in falsy:
                out.append(False)
            else:
                out.append(None)
                bad.add(int(str(idx)))
        return pd.Series(out, index=series.index, dtype="boolean"), bad
    return series, bad


def load_raw_dataframe(path: Path, fmt: str, *, preserve_strings: bool = False) -> pd.DataFrame:
    """Load a raw Bronze dataset file (CSV/TSV/JSON/JSONL/NDJSON/Parquet) into a DataFrame."""
    suffix = path.suffix.lower()
    if fmt == "csv":
        sep = "\t" if suffix == ".tsv" else ","
        if preserve_strings:
            return pd.read_csv(path, sep=sep, dtype=str, keep_default_na=True)
        return pd.read_csv(path, sep=sep)
    if fmt == "json":
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            return pd.DataFrame()
        if suffix in {".jsonl", ".ndjson"} or not text.startswith(("[", "{")):
            if preserve_strings:
                return pd.read_json(path, lines=True, dtype=str)
            return pd.read_json(path, lines=True)
        raw = json.loads(text)
        if isinstance(raw, dict):
            return pd.DataFrame([raw])
        if isinstance(raw, list):
            return pd.DataFrame(raw)
        raise ValueError("JSON dataset must be an array of objects or a single object")
    if fmt == "parquet":
        return pq.read_table(path).to_pandas()
    raise ValueError(f"unsupported dataset format: {fmt}")


def validate_dataframe(
    df: pd.DataFrame,
    *,
    pipeline_run_id: str,
    source_id: str,
    expected_schema: dict[str, str] | None = None,
    prior_null_rates: dict[str, float] | None = None,
    prior_schema: dict[str, str] | None = None,
    semantic_entries: list[SemanticEntry] | None = None,
    max_dlq_rows: int = MAX_DLQ_ROWS_PER_RUN,
) -> tuple[pd.DataFrame, QualityReport]:
    """Run normalization, non-empty, schema drift, Pandera coercion/DLQ, and null-spike checks."""
    checks: list[QualityCheckResult] = []
    work_df, col_map, renamed = _normalize_columns(df.reset_index(drop=True))
    checks.append(
        QualityCheckResult(
            check_name="snake_case_columns",
            passed=True,
            severity="warning" if renamed else "info",
            affected_rows=0,
            details=f"renamed columns: {', '.join(renamed)}" if renamed else "all columns already snake_case",
        )
    )

    if len(work_df) == 0:
        checks.append(
            QualityCheckResult(
                check_name="non_empty",
                passed=False,
                severity="error",
                affected_rows=0,
                details="dataset contains 0 rows",
            )
        )
        return work_df, QualityReport(
            valid_rows=0,
            quarantined_rows=0,
            checks=checks,
            normalized_columns=col_map,
            dlq_records=[],
            has_errors=True,
        )

    checks.append(
        QualityCheckResult(
            check_name="non_empty",
            passed=True,
            severity="info",
            affected_rows=len(work_df),
            details=f"{len(work_df)} row(s) received",
        )
    )

    # Target schema: explicit expected_schema (normalized) or inferred dominant types.
    target_schema: dict[str, str] = {}
    if expected_schema:
        for col, dtype in expected_schema.items():
            norm_col = normalize_column_name(col)
            target_schema[norm_col] = _canonical_type(dtype)
    else:
        for col in work_df.columns:
            target_schema[str(col)] = _series_canonical_type(cast(pd.Series, work_df[col]))

    # Schema drift check against semantic_entries and prior schema.
    reference_schema = (
        {normalize_column_name(k): _canonical_type(v) for k, v in prior_schema.items()}
        if prior_schema
        else ({k: v for k, v in target_schema.items()} if expected_schema else {})
    )
    if reference_schema:
        semantic_refs = _referenced_semantic_columns(
            semantic_entries or [], set(reference_schema)
        )
        current_cols = set(work_df.columns)
        dropped_semantic = sorted(semantic_refs - current_cols)
        dropped_other = sorted((set(reference_schema) - current_cols) - semantic_refs)
        if dropped_semantic:
            checks.append(
                QualityCheckResult(
                    check_name="schema_drift",
                    passed=False,
                    severity="error",
                    affected_rows=len(work_df),
                    details=(
                        "dropped column(s) referenced by semantic_entries: "
                        + ", ".join(dropped_semantic)
                    ),
                )
            )
        elif dropped_other:
            checks.append(
                QualityCheckResult(
                    check_name="schema_drift",
                    passed=False,
                    severity="warning",
                    affected_rows=len(work_df),
                    details=f"dropped column(s): {', '.join(dropped_other)}",
                )
            )
        type_changes: list[str] = []
        for col, prev_type in reference_schema.items():
            if col not in current_cols:
                continue
            inferred = _series_canonical_type(cast(pd.Series, work_df[col]))
            if not _compatible_types(prev_type, inferred) and (
                col in semantic_refs or prior_schema is not None
            ):
                type_changes.append(f"{col}: {prev_type}->{inferred}")
        if type_changes:
            checks.append(
                QualityCheckResult(
                    check_name="schema_drift_types",
                    passed=False,
                    severity="warning",
                    affected_rows=len(work_df),
                    details=f"column type drift detected: {', '.join(type_changes)}",
                )
            )

    # Build Pandera schema for columns present in both work_df and target_schema.
    pa_columns = {
        col: _coercion_check_column(target_schema[col])
        for col in work_df.columns
        if col in target_schema
    }
    schema = pa.DataFrameSchema(pa_columns, coerce=True, strict=False)
    row_reasons: dict[int, list[str]] = {}
    coerced_df = work_df.copy()
    try:
        coerced_df = schema.validate(work_df, lazy=True)
    except pa.errors.SchemaErrors as err:
        row_reasons = _extract_failing_rows(err)
        # Re-run deterministic per-column coercion so all bad row indices are isolated reliably.
        for col, col_type in target_schema.items():
            if col not in work_df.columns:
                continue
            coerced_series, bad_indices = _coerce_column_safe(cast(pd.Series, work_df[col]), col_type)
            coerced_df[col] = coerced_series
            for idx in bad_indices:
                row_reasons.setdefault(idx, []).append(
                    f"column '{col}' could not coerce value {work_df.at[idx, col]!r} to {col_type}"
                )

    bad_indices_sorted = sorted(i for i in row_reasons if 0 <= i < len(work_df))
    dlq_records: list[DlqRecord] = []
    now = utcnow()
    for row_idx in bad_indices_sorted[:max_dlq_rows]:
        detail = "; ".join(dict.fromkeys(row_reasons[row_idx]))[:1000]
        dlq_records.append(
            DlqRecord(
                dlq_id=new_id("dlq"),
                pipeline_run_id=pipeline_run_id,
                source_id=source_id,
                row_index=row_idx,
                raw_payload_json=_row_to_json(work_df.iloc[row_idx]),
                error_code="TYPE_COERCION",
                error_detail=detail,
                replayed=False,
                created_at=now,
            )
        )

    quarantined_count = len(bad_indices_sorted)
    if bad_indices_sorted:
        clean_df = coerced_df.drop(index=bad_indices_sorted).reset_index(drop=True)
        # Re-finalize datetime/int/float dtypes cleanly on the surviving rows.
        for col, col_type in target_schema.items():
            if col not in clean_df.columns:
                continue
            final_col, _ = _coerce_column_safe(cast(pd.Series, clean_df[col]), col_type)
            clean_df[col] = final_col
        checks.append(
            QualityCheckResult(
                check_name="type_coercion",
                passed=False,
                severity="error" if len(clean_df) == 0 else "warning",
                affected_rows=quarantined_count,
                details=f"quarantined {quarantined_count} row(s) failing type coercion",
            )
        )
    else:
        clean_df = coerced_df.reset_index(drop=True)
        checks.append(
            QualityCheckResult(
                check_name="type_coercion",
                passed=True,
                severity="info",
                affected_rows=0,
                details="all rows passed schema coercion",
            )
        )

    # Null-rate spike detection vs prior snapshot (>50% jump emits warning).
    if prior_null_rates:
        spike_details: list[str] = []
        max_affected = 0
        for col, prev_rate in prior_null_rates.items():
            norm_col = normalize_column_name(col)
            if norm_col not in work_df.columns:
                continue
            col_series = cast(pd.Series, work_df[norm_col])
            curr_rate = float(col_series.isna().mean())
            if curr_rate - prev_rate > NULL_SPIKE_THRESHOLD:
                spike_details.append(
                    f"{norm_col}: {prev_rate * 100:.0f}%->{curr_rate * 100:.0f}%"
                )
                max_affected = max(max_affected, int(col_series.isna().sum()))
        if spike_details:
            checks.append(
                QualityCheckResult(
                    check_name="null_rate_spike",
                    passed=False,
                    severity="warning",
                    affected_rows=max_affected,
                    details=f"null rate spiked >50%: {', '.join(spike_details)}",
                )
            )

    has_errors = any((not c.passed) and c.severity == "error" for c in checks)
    report = QualityReport(
        valid_rows=len(clean_df),
        quarantined_rows=quarantined_count,
        checks=checks,
        normalized_columns=col_map,
        dlq_records=dlq_records,
        has_errors=has_errors,
    )
    return clean_df, report
