"""Near-duplicate detection between candidate tasks.

A task fingerprint is (feature area, files touched, API surface tokens,
behaviour text tokens). Similarity is a weighted sum::

    0.3 * same_area + 0.2 * J(files) + 0.2 * J(api tokens) + 0.3 * J(text tokens)

where J is the Jaccard index (J of two empty sets is 0 for the token sets).
Pairs at or above ``THRESHOLD`` are near-duplicates; the lower-ranked one is
rejected. The text component catches tasks that differ mainly in wording
(e.g. two "parse a number with a unit suffix" ParamTypes).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from itertools import combinations
from typing import Any

THRESHOLD = 0.6
_STOP = {
    "click", "self", "ctx", "param", "the", "a", "an", "of", "to", "none", "true", "false",
    "and", "or", "is", "are", "be", "in", "on", "for", "with", "when", "it", "its", "as",
    "by", "that", "this", "not", "no", "if", "into", "from", "at", "each", "any", "all",
    "new", "add", "value", "values", "must", "can", "only", "also", "than", "then", "same",
}


def _words(text: str) -> set[str]:
    out = set()
    for word in re.findall(r"[A-Za-z][a-z0-9]*|[A-Z]+(?![a-z])", text.replace("_", " ")):
        w = word.lower()
        if w not in _STOP and len(w) > 2:
            out.add(w)
    return out


def api_tokens(api: Iterable[str]) -> set[str]:
    return set().union(*(_words(x) for x in api)) if api else set()


def jaccard(a: set[str], b: set[str], empty: float = 1.0) -> float:
    if not a and not b:
        return empty
    return len(a & b) / len(a | b)


def fingerprint(area: str, files: Iterable[str], api: Iterable[str], text: str = "") -> dict[str, Any]:
    return {
        "area": area,
        "files": sorted(set(files)),
        "api_tokens": sorted(api_tokens(list(api))),
        "text_tokens": sorted(_words(text)),
    }


def similarity(a: dict[str, Any], b: dict[str, Any]) -> float:
    score = 0.3 * (a["area"] == b["area"])
    score += 0.2 * jaccard(set(a["files"]), set(b["files"]))
    score += 0.2 * jaccard(set(a["api_tokens"]), set(b["api_tokens"]), empty=0.0)
    score += 0.3 * jaccard(set(a.get("text_tokens", [])), set(b.get("text_tokens", [])), empty=0.0)
    return round(score, 3)


def matrix(fps: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for (ia, a), (ib, b) in combinations(fps.items(), 2):
        s = similarity(a, b)
        rows.append({"a": ia, "b": ib, "score": s, "near_duplicate": s >= THRESHOLD})
    return rows
