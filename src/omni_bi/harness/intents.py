"""Question analysis for routing: tokenization and keyword-based, explainable intent detection.

Intents are deliberately keyword-based: deterministic, cheap, testable, and easy to show in the
activity timeline. They only shape which sources are probed first; the model plans the details.
"""

from __future__ import annotations

import re

WORD_RE = re.compile(r"[a-z0-9]+")
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "in",
        "on",
        "at",
        "to",
        "for",
        "by",
        "with",
        "from",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "what",
        "which",
        "who",
        "how",
        "did",
        "does",
        "do",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "our",
        "we",
        "us",
        "me",
        "my",
        "i",
        "you",
        "your",
        "there",
        "their",
        "than",
        "then",
        "into",
        "over",
        "under",
        "about",
        "as",
        "if",
        "not",
        "no",
        "can",
        "could",
        "would",
        "should",
        "will",
        "may",
        "might",
        "per",
        "vs",
        "all",
        "any",
        "each",
        "between",
        "during",
    ]
)
INTENT_TERMS: dict[str, frozenset[str]] = {
    "quantitative": frozenset(
        [
            "revenue",
            "sales",
            "total",
            "sum",
            "average",
            "avg",
            "count",
            "many",
            "much",
            "trend",
            "growth",
            "decline",
            "drop",
            "dip",
            "dropped",
            "fell",
            "increase",
            "decrease",
            "compare",
            "percent",
            "share",
            "margin",
            "units",
            "volume",
            "q1",
            "q2",
            "q3",
            "q4",
            "month",
            "monthly",
            "quarter",
            "quarterly",
            "year",
            "yoy",
            "kpi",
            "metric",
            "top",
            "rank",
            "highest",
            "lowest",
            "cost",
            "costs",
            "profit",
            "price",
            "prices",
            "orders",
        ]
    ),
    "explanatory": frozenset(
        [
            "why",
            "cause",
            "caused",
            "causes",
            "reason",
            "reasons",
            "explain",
            "because",
            "impact",
            "driver",
            "drivers",
            "behind",
            "news",
            "event",
            "events",
            "happened",
            "affect",
            "affected",
        ]
    ),
    "external": frozenset(
        [
            "news",
            "market",
            "markets",
            "competitor",
            "competitors",
            "industry",
            "latest",
            "recent",
            "public",
            "regulation",
            "regulations",
            "economy",
            "macro",
            "today",
            "current",
            "outside",
            "external",
            "web",
            "internet",
            "online",
            "headlines",
        ]
    ),
    "decision": frozenset(
        [
            "should",
            "recommend",
            "recommendation",
            "decide",
            "decision",
            "action",
            "plan",
            "next",
            "options",
            "strategy",
            "mitigate",
            "mitigation",
        ]
    ),
}


def terms(text: str) -> list[str]:
    out: list[str] = []
    for word in WORD_RE.findall(text.lower()):
        if word in STOPWORDS or len(word) < 2:
            continue
        out.append(word[:-1] if len(word) > 3 and word.endswith("s") else word)
    return out


def detect_intents(prompt: str) -> list[str]:
    words = set(WORD_RE.findall(prompt.lower()))
    found = [name for name, vocab in INTENT_TERMS.items() if words & vocab]
    return found or ["lookup"]


def words(text: str) -> list[str]:
    """Lowercase content words without stemming, for literal value matching."""
    return [w for w in WORD_RE.findall(text.lower()) if w not in STOPWORDS and len(w) > 1]
