"""Step 3 - ``tf propose``: the AI suggests new features, our code filters them.

Nothing the AI says is taken on trust:

- the files it wants to change must really exist in click;
- the new names it wants to add (``click.X``) must not exist already;
- the idea must not exist in newer click versions or open pull requests;
- ideas too similar to one we already picked are dropped.

We then pick a spread of ideas: one per area of click first (types, options,
help output, groups, value sources, shell completion).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .context import RunContext
from .mine import compact_map, slim_map
from .novelty import check_novelty
from .schemas import FeatureProposal, ProposalBatch
from .similarity import THRESHOLD, fingerprint, similarity
from .state import load_prepare
from .util import log, now_iso, read_json, write_json

TARGET_AREAS = ["param-types", "option-constraints", "help-formatting", "command-groups",
                "value-sources", "shell-completion"]

AREAS_HINT = """Spread proposals across different parts of click, for example:
- a new ParamType with validation (types.py)
- mutually exclusive or dependent option constraints (core.py Option/Command)
- a help/usage formatting feature (core.py format_*, formatting.py)
- a command-group behaviour such as aliases or a default subcommand (core.py Group)
- envvar/config value sources (core.py Parameter value resolution)
- shell-completion behaviour (shell_completion.py, *.shell_complete)"""


def build_prompt(repo_map: dict[str, Any], count: int, slim: bool = False,
                 avoid: list[str] | None = None) -> str:
    view = slim_map(repo_map) if slim else compact_map(repo_map)
    avoid_text = ""
    if avoid:
        covered = {a.rsplit("(", 1)[-1].rstrip(")") for a in avoid}
        todo = [a for a in TARGET_AREAS if a not in covered]
        avoid_text = ("\nAlready proposed (propose DIFFERENT features):\n- " + "\n- ".join(avoid)
                      + "\n")
        if todo:
            avoid_text += ("Feature areas not covered yet - propose features in these areas "
                           "first: " + ", ".join(todo) + "\n")
    return f"""Propose {count} candidate NEW FEATURE (or deliberate behaviour-change) tasks for the
click library at release {repo_map['tag']} (commit {repo_map['base_commit']}).

Rules:
- No bug fixes. Each task starts from the unmodified upstream commit.
- The feature must not exist in click at this commit, in later releases, on main, or in
  open pull requests. Give `novelty_terms`: 1-3 NEW identifiers the feature would introduce
  (new class, parameter or attribute names, e.g. `ByteSize`, `conflicts_with`), as a
  maintainer would name them. Never list identifiers that already exist in click (such as
  BadParameter, UsageError, Option); code greps later click versions for these terms.
- Each feature must be testable offline with pytest and click.testing.CliRunner,
  need no new dependencies, and be implementable in roughly 50-250 lines.
- Behaviour must be precise enough to specify exact error messages and edge cases.
- Proposals must differ in behaviour, rules or interactions, not just in wording.
- `files_touched` are repo-relative paths such as `src/click/core.py` or
  `src/click/types.py` (modules of the map live under src/click/).

{AREAS_HINT}
{avoid_text}
Repository map (JSON):
{json.dumps(view, separators=(",", ":"))}
"""


def normalize_files(prop: FeatureProposal, click_dir) -> None:
    """Fix short file names (``core.py`` -> ``src/click/core.py``) when the file exists."""
    fixed = []
    for f in prop.files_touched:
        f = f.strip().lstrip("./")
        if not f.startswith("src/click/") and "/" not in f and (click_dir / "src/click" / f).is_file():
            f = f"src/click/{f}"
        elif f.startswith("click/") and (click_dir / "src" / f).is_file():
            f = f"src/{f}"
        fixed.append(f)
    prop.files_touched = list(dict.fromkeys(fixed))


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
    """Drop near-duplicates, then pick ``count`` ideas, one per area first."""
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


def request_proposals(rc: RunContext, repo_map: dict[str, Any], n: int) -> ProposalBatch:
    """Ask for all ideas at once if it fits, otherwise a few at a time."""
    from .llm import estimate_tokens

    llm = rc.llm
    budget = llm.input_budget
    full = build_prompt(repo_map, n)
    if budget is None or estimate_tokens(full) + llm.overhead_tokens(ProposalBatch) <= budget:
        return llm.structured("propose", "candidates", full, ProposalBatch)

    per_call = int(os.environ.get("TF_PROPOSALS_PER_CALL", "3"))
    proposals: list[FeatureProposal] = []
    for i in range(1, -(-n // per_call) + 1):
        avoid = [f"{p.id}: {p.title} ({p.feature_area})" for p in proposals]
        prompt = build_prompt(repo_map, min(per_call, n - len(proposals)), slim=True, avoid=avoid)
        part = llm.structured("propose", f"candidates-{i}", prompt, ProposalBatch)
        proposals += part.proposals
    return ProposalBatch(proposals=proposals)


def propose(rc: RunContext, count: int = 5, candidates: int | None = None,
            offline: bool = False) -> dict[str, Any]:
    p = rc.p
    state = load_prepare(p)
    repo_map = read_json(p.state / "repo_map.json")
    n = candidates or max(count + 3, 8)
    batch = request_proposals(rc, repo_map, n)

    exports = set(repo_map["public_exports"])
    verdicts: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    proposals = []
    for prop in batch.proposals:
        if prop.id in seen:
            continue
        seen.add(prop.id)
        proposals.append(prop)
        normalize_files(prop, p.click)
        problems = validate_claims(prop, exports, p.click)
        novelty = check_novelty(p.click, state.tag, prop.novelty_terms, offline=offline)
        status = "ok"
        reason = ""
        if problems:
            status, reason = "rejected", "; ".join(problems)
        elif not novelty["novel"]:
            status, reason = "rejected", novelty.get(
                "reason", "already exists upstream (see novelty report)")
        verdicts[prop.id] = {"status": status, "reason": reason, "novelty": novelty}
        log.info("proposal %-28s %s %s", prop.id, status, reason)

    chosen = select(proposals, count, verdicts)
    fps = {pr.id: prop_fingerprint(pr) for pr in proposals}
    result = {
        "run_id": rc.run_dir.name,
        "backend": rc.llm.backend,
        "model": rc.llm.model,
        "created_at": now_iso(),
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


def _kind(backend: str | None) -> str | None:
    """Ideas from a live AI (Groq or Gemini) can be built by either live AI.
    Recorded demo ideas only go with the recorded demo."""
    if not backend:
        return None
    return "replay" if backend == "replay" else "live"


def proposals_meta(run_dir: Path) -> tuple[str | None, str]:
    """Which AI made a run's ideas, and when. For older runs we read it from
    their saved AI logs."""
    data = read_json(run_dir / "proposals.json")
    backend, created = data.get("backend"), data.get("created_at", "")
    if backend is None or not created:
        for log_file in sorted((run_dir / "llm").glob("*_propose_*.json")):
            record = read_json(log_file)
            backend = backend or record.get("backend")
            created = created or record.get("time", "")
            break
    return backend, created


def proposal_sources(p, run: str | None = None, backend: str | None = None,
                     current_run: Path | None = None) -> list[Path]:
    """The idea files to search, best match first."""
    if run:
        path = p.runs / run / "proposals.json"
        if not path.exists():
            raise SystemExit(f"run {run!r} has no proposals.json")
        return [path]
    sources: list[Path] = []
    if current_run is not None and (current_run / "proposals.json").exists():
        sources.append(current_run / "proposals.json")
    runs = []
    if p.runs.is_dir():
        for d in p.runs.iterdir():
            if (d / "proposals.json").exists() and d != current_run:
                run_backend, created = proposals_meta(d)
                if _kind(backend) is None or _kind(run_backend) == _kind(backend):
                    runs.append((created, d.name, d / "proposals.json"))
    sources += [path for _, _, path in sorted(runs, reverse=True)]
    sources.append(p.state / "proposals.json")  # last resort: the shared cache
    return sources


def load_proposal(p, task_id: str, run: str | None = None, backend: str | None = None,
                  current_run: Path | None = None, source: Path | None = None,
                  ) -> tuple[FeatureProposal, dict[str, Any], Path]:
    """Find a feature idea by id, in the run that created it.

    Search order: the run you name (``--from-run``), the current run, the
    newest run made by the same kind of AI, and finally the shared cache. This
    stops a later demo run from hiding ideas made by a live AI."""
    for path in [source] if source else proposal_sources(p, run, backend, current_run):
        if not path or not path.exists():
            continue
        data = read_json(path)
        for c in data["candidates"]:
            if c["id"] == task_id:
                return FeatureProposal.model_validate(c), data["verdicts"][task_id], path
    where = f"run {run!r}" if run else f"any {_kind(backend) or ''} run".replace("  ", " ")
    raise SystemExit(f"unknown proposal id {task_id!r} (searched {where})")
