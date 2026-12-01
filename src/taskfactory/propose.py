"""Stage 3 - ``tf propose``: LLM proposes candidate features; code filters them.

Every LLM claim is checked before use:
- ``files_touched`` must exist in click at the base commit (or be a new file
  under ``src/click``);
- ``public_api`` names of the form ``click.X`` must not already be exported;
- novelty terms are searched in later releases, ``main`` and PRs;
- near-duplicates (see ``similarity``) are rejected, and selection prefers one
  task per feature area.
"""

from __future__ import annotations

import json
from typing import Any

from .context import RunContext
from .mine import compact_map
from .novelty import check_novelty
from .schemas import FeatureProposal, ProposalBatch
from .similarity import THRESHOLD, fingerprint, similarity
from .state import load_prepare
from .util import log, read_json, write_json

AREAS_HINT = """Spread proposals across different parts of click, for example:
- a new ParamType with validation (types.py)
- mutually exclusive or dependent option constraints (core.py Option/Command)
- a help/usage formatting feature (core.py format_*, formatting.py)
- a command-group behaviour such as aliases or a default subcommand (core.py Group)
- envvar/config value sources (core.py Parameter value resolution)
- shell-completion behaviour (shell_completion.py, *.shell_complete)"""


def build_prompt(repo_map: dict[str, Any], count: int) -> str:
    return f"""Propose {count} candidate NEW FEATURE (or deliberate behaviour-change) tasks for the
click library at release {repo_map['tag']} (commit {repo_map['base_commit']}).

Rules:
- No bug fixes. Each task starts from the unmodified upstream commit.
- The feature must not exist in click at this commit, in later releases, on main, or in
  open pull requests. Give `novelty_terms`: the distinctive identifiers (class, parameter
  or attribute names) a maintainer would have used, so code can search for them.
- Each feature must be testable offline with pytest and click.testing.CliRunner,
  need no new dependencies, and be implementable in roughly 50-250 lines.
- Behaviour must be precise enough to specify exact error messages and edge cases.
- Proposals must differ in behaviour, rules or interactions, not just in wording.
- `files_touched` are repo-relative paths that exist (see the map) under src/click.

{AREAS_HINT}

Repository map (JSON):
{json.dumps(compact_map(repo_map), separators=(",", ":"))}
"""


def validate_claims(prop: FeatureProposal, exports: set[str], click_dir) -> list[str]:
    problems = []
    for f in prop.files_touched:
        if not f.startswith("src/click/"):
            problems.append(f"file outside src/click: {f}")
        elif not (click_dir / f).exists() and not f.endswith(".py"):
            problems.append(f"file does not exist: {f}")
    for name in prop.public_api:
        if name.startswith("click.") and "." not in name[6:]:
            short = name[6:].split("(")[0]
            if short in exports:
                problems.append(f"{name} is already exported by click")
    if not prop.novelty_terms:
        problems.append("no novelty_terms given")
    return problems


def prop_fingerprint(prop: FeatureProposal | dict[str, Any],
                     files: list[str] | None = None) -> dict[str, Any]:
    d = prop.model_dump() if isinstance(prop, FeatureProposal) else prop
    text = d["summary"] + " " + " ".join(d["behaviour_rules"])
    return fingerprint(d["feature_area"], files or d["files_touched"], d["public_api"], text)


def select(
    proposals: list[FeatureProposal], count: int, verdicts: dict[str, dict[str, Any]]
) -> list[str]:
    """Reject near-duplicates, then pick ``count`` tasks, one per area first."""
    fps = {p.id: prop_fingerprint(p) for p in proposals}
    kept: list[str] = []
    for p in proposals:
        v = verdicts[p.id]
        if v["status"] != "ok":
            continue
        dup = max(((k, similarity(fps[p.id], fps[k])) for k in kept),
                  key=lambda x: x[1], default=None)
        if dup and dup[1] >= THRESHOLD:
            v["status"] = "rejected"
            v["reason"] = f"near-duplicate of {dup[0]} (similarity {dup[1]})"
            continue
        kept.append(p.id)

    chosen: list[str] = []
    areas: set[str] = set()
    by_id = {p.id: p for p in proposals}
    for allow_same_area in (False, True):
        for pid in kept:
            if pid in chosen or len(chosen) >= count:
                continue
            if not allow_same_area and by_id[pid].feature_area in areas:
                continue
            chosen.append(pid)
            areas.add(by_id[pid].feature_area)
    for pid in kept:
        if pid not in chosen:
            verdicts[pid]["status"] = "spare"
            verdicts[pid]["reason"] = "valid, not needed for the requested count"
    return chosen


def propose(rc: RunContext, count: int = 5, candidates: int | None = None,
            offline: bool = False) -> dict[str, Any]:
    p = rc.p
    state = load_prepare(p)
    repo_map = read_json(p.state / "repo_map.json")
    n = candidates or max(count + 3, 8)
    batch = rc.llm.structured("propose", "candidates", build_prompt(repo_map, n), ProposalBatch)

    exports = set(repo_map["public_exports"])
    verdicts: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    proposals = []
    for prop in batch.proposals:
        if prop.id in seen:
            continue
        seen.add(prop.id)
        proposals.append(prop)
        problems = validate_claims(prop, exports, p.click)
        novelty = check_novelty(p.click, state.tag, prop.novelty_terms, offline=offline)
        status = "ok"
        reason = ""
        if problems:
            status, reason = "rejected", "; ".join(problems)
        elif not novelty["novel"]:
            status, reason = "rejected", "already exists upstream (see novelty report)"
        verdicts[prop.id] = {"status": status, "reason": reason, "novelty": novelty}
        log.info("proposal %-28s %s %s", prop.id, status, reason)

    chosen = select(proposals, count, verdicts)
    fps = {pr.id: prop_fingerprint(pr) for pr in proposals}
    result = {
        "count_requested": count,
        "candidates": [pr.model_dump() for pr in proposals],
        "verdicts": verdicts,
        "fingerprints": fps,
        "selected": chosen,
    }
    write_json(p.state / "proposals.json", result)
    write_json(rc.run_dir / "proposals.json", result)
    rc.event("propose", None, "ok", selected=chosen, candidates=len(proposals))
    return result


def load_proposal(p, task_id: str) -> tuple[FeatureProposal, dict[str, Any]]:
    data = read_json(p.state / "proposals.json")
    for c in data["candidates"]:
        if c["id"] == task_id:
            return FeatureProposal.model_validate(c), data["verdicts"][task_id]
    raise SystemExit(f"unknown proposal id {task_id!r}")
