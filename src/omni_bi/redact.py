"""Redaction for anything shown in the public activity stream, replay, or logs."""

from __future__ import annotations

import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@"), r"\1[redacted]@"),
    (
        re.compile(
            r"(?i)\b(bearer|token|api[_-]?key|secret|password|passwd|authorization)"
            r"(\s*[:=]\s*|\s+)['\"]?[^\s'\",;]{4,}"
        ),
        r"\1\2[redacted]",
    ),
    (re.compile(r"\bfernet:v1:[A-Za-z0-9+/_=-]+"), "[redacted-secret]"),
    (re.compile(r"\bgAAAAA[A-Za-z0-9+/_=-]{16,}"), "[redacted-secret]"),
    (re.compile(r"\b(sk|pk|rk|ghp|gho|xox[abp])[-_][A-Za-z0-9_-]{8,}\b"), "[redacted-key]"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "[redacted-email]"),
]


_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9+/_-]{32,}={0,2}")
_ENTITY_ID_RE = re.compile(r"^(doc|ds|viz|dec|apr|run|thr|ent|edg)_[0-9a-f]{32}$")


def _mask_token(match: re.Match[str]) -> str:
    token = match.group(0)
    return token if _ENTITY_ID_RE.match(token) else "[redacted-token]"


def redact_text(text: str, limit: int = 400) -> str:
    """Mask credentials, keys, emails, and long opaque tokens; cap length."""
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    text = _LONG_TOKEN_RE.sub(_mask_token, text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
