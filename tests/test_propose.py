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
