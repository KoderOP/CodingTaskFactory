from taskfactory.propose import select, validate_claims
from taskfactory.schemas import FeatureProposal


def prop(id, area, summary, api, files=("src/click/core.py",)):
    return FeatureProposal(
        id=id, title=id, feature_area=area, kind="new-feature", summary=summary, rationale="r",
        behaviour_rules=[], public_api=list(api), files_touched=list(files), novelty_terms=[id],
        novelty_argument="n", difficulty="easy",
    )


def test_select_rejects_duplicates_and_prefers_area_diversity():
    props = [
        prop("size-type", "param-types", "parse human readable size strings with unit suffix",
             ["click.ByteSize"], ["src/click/types.py"]),
        prop("time-type", "param-types", "parse human readable time strings with unit suffix",
             ["click.Duration"], ["src/click/types.py"]),
        prop("help-groups", "help-formatting", "sectioned help output", ["Option.help_group"]),
        prop("aliases", "command-groups", "alternative command names", ["Command.aliases"]),
        prop("other-param", "param-types", "a colour type with hex validation", ["click.Color"],
             ["src/click/types.py"]),
    ]
    verdicts = {p.id: {"status": "ok"} for p in props}
    chosen = select(props, 3, verdicts)
    assert chosen == ["size-type", "help-groups", "aliases"]
    assert verdicts["time-type"]["status"] == "rejected"
    assert "near-duplicate of size-type" in verdicts["time-type"]["reason"]
    assert verdicts["other-param"]["status"] == "spare"


def test_select_fills_from_same_area_when_needed():
    props = [
        prop("a-one", "param-types", "alpha", ["click.A"], ["src/click/types.py"]),
        prop("b-two", "param-types", "completely different beta thing", ["click.B"],
             ["src/click/decorators.py"]),
    ]
    verdicts = {p.id: {"status": "ok"} for p in props}
    assert select(props, 2, verdicts) == ["a-one", "b-two"]


def test_validate_claims(tmp_path):
    (tmp_path / "src" / "click").mkdir(parents=True)
    p = prop("x-feat", "other", "s", ["click.echo"], ["src/click/core.py", "docs/x.rst"])
    problems = validate_claims(p, {"echo"}, tmp_path)
    assert any("outside src/click" in x for x in problems)
    assert any("already exported" in x for x in problems)


def test_request_proposals_batches_when_budget_is_small(monkeypatch):
    from types import SimpleNamespace

    from taskfactory import propose as propose_mod
    from taskfactory.schemas import ProposalBatch

    calls = []

    class SmallLLM:
        input_budget = 1000

        def overhead_tokens(self, schema):
            return 300

        def structured(self, stage, key, prompt, schema, **kw):
            calls.append((key, prompt))
            i = len(calls)
            return ProposalBatch(proposals=[
                prop(f"feat-{i}-{j}", "other", "s", [f"click.X{i}{j}"]) for j in range(3)
            ])

    monkeypatch.setattr(propose_mod, "compact_map", lambda m: {"big": "x" * 50_000})
    monkeypatch.setattr(propose_mod, "slim_map", lambda m: {"small": 1})
    batch = propose_mod.request_proposals(SimpleNamespace(llm=SmallLLM()),
                                          {"tag": "8.5.1", "base_commit": "c"}, 7)
    assert [k for k, _ in calls] == ["candidates-1", "candidates-2", "candidates-3"]
    assert len(batch.proposals) == 9
    assert "feat-1-0" in calls[1][1]  # later batches are told what was already proposed


def test_normalize_files(tmp_path):
    from taskfactory.propose import normalize_files

    (tmp_path / "src" / "click").mkdir(parents=True)
    (tmp_path / "src" / "click" / "core.py").write_text("")
    p = prop("norm-files", "other", "s", ["click.Y"],
             ["core.py", "click/core.py", "./src/click/core.py", "nope.py", "docs/x.rst"])
    normalize_files(p, tmp_path)
    assert p.files_touched == ["src/click/core.py", "nope.py", "docs/x.rst"]


def test_uncovered_areas_listed(monkeypatch):
    from taskfactory import propose as propose_mod

    monkeypatch.setattr(propose_mod, "slim_map", lambda m: {})
    text = propose_mod.build_prompt({"tag": "8.5.1", "base_commit": "c"}, 3, slim=True,
                                    avoid=["a: A (param-types)", "b: B (help-formatting)"])
    line = next(ln for ln in text.splitlines() if ln.startswith("Feature areas not covered"))
    assert "param-types" not in line and "help-formatting" not in line
    assert "option-constraints" in line and "shell-completion" in line
