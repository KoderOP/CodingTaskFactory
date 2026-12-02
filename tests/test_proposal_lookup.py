"""Live builds must find their proposal in the run that created it, even after a
later replay demo rewrote the shared cache (.cache/state/proposals.json)."""

import json

import pytest

from taskfactory.config import Paths
from taskfactory.propose import load_proposal, proposals_meta


def _proposal(pid, title):
    return {
        "id": pid, "title": title, "feature_area": "other", "kind": "new-feature",
        "summary": "s", "rationale": "r", "behaviour_rules": [], "public_api": [],
        "files_touched": ["src/click/core.py"], "novelty_terms": ["x"],
        "novelty_argument": "n", "difficulty": "easy",
    }


def _write(path, backend, created, proposals):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"candidates": proposals, "verdicts": {p["id"]: {"status": "ok"} for p in proposals}}
    if backend:
        data.update(backend=backend, created_at=created)
    path.write_text(json.dumps(data))


@pytest.fixture
def p(tmp_path):
    p = Paths(tmp_path)
    p.ensure()
    # 1) live Groq run on day 1 (written before runs recorded their backend:
    #    it is inferred from the LLM audit log)
    live = p.runs / "live-day1"
    _write(live / "proposals.json", None, None,
           [_proposal("default-subcommand", "LIVE default"), _proposal("byte-size", "LIVE size")])
    (live / "llm").mkdir()
    (live / "llm" / "001_propose_candidates-1.json").write_text(
        json.dumps({"backend": "groq", "time": "2026-12-01T17:00:00+00:00"}))
    # 2) replay demo on day 2: newer, and it overwrote the shared cache
    _write(p.runs / "replay-day2" / "proposals.json", "replay", "2026-12-02T16:00:00+00:00",
           [_proposal("byte-size", "REPLAY size")])
    _write(p.state / "proposals.json", "replay", "2026-12-02T16:00:00+00:00",
           [_proposal("byte-size", "REPLAY size")])
    return p


def test_inferred_backend_for_older_runs(p):
    assert proposals_meta(p.runs / "live-day1") == ("groq", "2026-12-01T17:00:00+00:00")


def test_live_backend_finds_live_proposal_despite_newer_replay(p):
    prop, _, src = load_proposal(p, "default-subcommand", backend="gemini")
    assert prop.title == "LIVE default" and src.parent.name == "live-day1"
    prop, _, src = load_proposal(p, "byte-size", backend="gemini")  # id exists in both
    assert prop.title == "LIVE size"


def test_replay_backend_gets_replay_proposal(p):
    prop, _, src = load_proposal(p, "byte-size", backend="replay")
    assert prop.title == "REPLAY size" and src.parent.name == "replay-day2"


def test_current_run_and_explicit_run_win(p):
    current = p.runs / "current"
    _write(current / "proposals.json", "gemini", "2026-12-03T00:00:00+00:00",
           [_proposal("byte-size", "CURRENT size")])
    assert load_proposal(p, "byte-size", backend="replay", current_run=current)[0].title == \
        "CURRENT size"
    assert load_proposal(p, "byte-size", run="replay-day2")[0].title == "REPLAY size"
    with pytest.raises(SystemExit, match="has no proposals.json"):
        load_proposal(p, "byte-size", run="nope")


def test_unknown_id_and_explicit_source(p):
    with pytest.raises(SystemExit, match="unknown proposal id 'nope'"):
        load_proposal(p, "nope", backend="gemini")
    src = p.runs / "live-day1" / "proposals.json"
    assert load_proposal(p, "byte-size", source=src)[0].title == "LIVE size"
