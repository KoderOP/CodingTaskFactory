"""Spot ideas that are basically the same task in different words.

Each idea gets a "fingerprint": its area of click, the files it changes, the
words in its new names, and the words describing its behaviour. Two
fingerprints are compared like this (overlap = shared items / all items)::

    0.3 if same area + 0.2 x file overlap + 0.2 x name overlap + 0.3 x description overlap

A score of 0.6 or more means "near-duplicate", and the later idea is dropped.
The description part catches look-alikes such as two "parse a number with a
unit" types (ByteSize vs Duration).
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
