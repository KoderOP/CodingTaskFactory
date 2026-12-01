"""Check that a proposed feature does not already exist upstream.

For each novelty term (identifier) we search:
1. ``src/`` of every click release tag newer than the base tag, and
   ``origin/main`` (``git grep -w``);
2. GitHub pull requests of pallets/click whose title or body mentions the
   term (via ``gh`` when available, else the public REST search API).

Source hits reject the proposal. Open PRs whose *title* contains the term
also reject it; other PR hits are recorded for the audit trail.
"""

from __future__ import annotations

import json
import shutil
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .util import now_iso, run


def later_refs(repo: Path, base_tag: str) -> list[str]:
    tags = run(["git", "tag", "--list"], cwd=repo).stdout.split()
    base = tuple(int(x) for x in base_tag.split("."))
    later = []
    for t in tags:
        try:
            if tuple(int(x) for x in t.split(".")) > base:
                later.append(t)
        except ValueError:
            continue
    return later + ["origin/main"]


def grep_refs(repo: Path, term: str, refs: list[str]) -> list[str]:
    hits = []
    for ref in refs:
        proc = run(["git", "grep", "-w", "-l", "-F", term, ref, "--", "src"], cwd=repo, check=False)
        if proc.returncode == 0:
            hits += proc.stdout.split()
    return hits


def search_prs(term: str) -> list[dict[str, Any]]:
    query = f'repo:pallets/click is:pr "{term}"'
    if shutil.which("gh"):
        proc = run(["gh", "api", "-X", "GET", "search/issues", "-f", f"q={query}",
                    "-f", "per_page=20"], check=False, timeout=60)
        if proc.returncode == 0:
            items = json.loads(proc.stdout).get("items", [])
            return [{"number": i["number"], "title": i["title"], "state": i["state"]} for i in items]
    url = "https://api.github.com/search/issues?" + urllib.parse.urlencode({"q": query, "per_page": 20})
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "taskfactory"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        items = json.load(resp).get("items", [])
    return [{"number": i["number"], "title": i["title"], "state": i["state"]} for i in items]


def check_novelty(repo: Path, base_tag: str, terms: list[str], offline: bool = False) -> dict[str, Any]:
    """A term that already exists at the base commit cannot show that a feature is
    new (it is e.g. an existing class the feature builds on), so it is recorded but
    ignored. Only terms the feature *introduces* are searched in later refs/PRs."""
    run(["git", "fetch", "-q", "--tags", "origin"], cwd=repo, check=False, timeout=300)
    refs = later_refs(repo, base_tag)
    report: dict[str, Any] = {"checked_at": now_iso(), "refs_searched": refs, "terms": {}}
    novel = True
    distinctive = 0
    for term in terms:
        if grep_refs(repo, term, [base_tag]):
            report["terms"][term] = {"exists_at_base": True, "source_hits": [],
                                     "note": "already in click at the base commit; ignored"}
            continue
        distinctive += 1
        src_hits = grep_refs(repo, term, refs)
        entry: dict[str, Any] = {"source_hits": src_hits}
        if not offline:
            try:
                prs = search_prs(term)
            except Exception as e:  # network trouble is recorded, not fatal
                prs, entry["pr_search_error"] = [], str(e)
            entry["pr_hits"] = prs
            entry["blocking_open_prs"] = [
                p for p in prs if p["state"] == "open" and term.lower() in p["title"].lower()
            ]
        if src_hits or entry.get("blocking_open_prs"):
            novel = False
        report["terms"][term] = entry
    if distinctive == 0:
        novel = False
        report["reason"] = "no distinctive novelty terms (all already exist at the base commit)"
    report["novel"] = novel
    return report
