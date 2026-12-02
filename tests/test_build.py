import json
from types import SimpleNamespace

import pytest

from taskfactory import build as build_mod
from taskfactory.build import EditError, apply_edits, leak_problems
from taskfactory.config import MAX_REPAIR_LOOPS, Paths
from taskfactory.schemas import BuildOutput, FeatureProposal, FileEdit


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "src" / "click").mkdir(parents=True)
    (tmp_path / "src" / "click" / "a.py").write_text("x = 1\ny = 2\nx = 1\n")
    return tmp_path


def test_apply_unique_edit(tree):
    apply_edits(tree, [FileEdit(path="src/click/a.py", search="y = 2\n", replace="y = 3\n")])
    assert (tree / "src/click/a.py").read_text() == "x = 1\ny = 3\nx = 1\n"


def test_apply_ambiguous_edit(tree):
    with pytest.raises(EditError, match="occurs 2 times"):
        apply_edits(tree, [FileEdit(path="src/click/a.py", search="x = 1\n", replace="")])


def test_apply_missing_search(tree):
    with pytest.raises(EditError, match="occurs 0 times"):
        apply_edits(tree, [FileEdit(path="src/click/a.py", search="zzz", replace="")])


def test_apply_new_file_and_refuse_overwrite(tree):
    apply_edits(tree, [FileEdit(path="src/click/new.py", search="", replace="z = 0\n")])
    assert (tree / "src/click/new.py").read_text() == "z = 0\n"
    with pytest.raises(EditError, match="already exists"):
        apply_edits(tree, [FileEdit(path="src/click/a.py", search="", replace="")])


@pytest.mark.parametrize("path", ["../evil.py", "/etc/passwd", "tests/test_x.py", "src/click/../../x"])
def test_apply_rejects_paths_outside_src(tree, path):
    with pytest.raises(EditError, match="must be under src/click"):
        apply_edits(tree, [FileEdit(path=path, search="", replace="")])


def _out(instruction, test_code="def test_alpha():\n    pass\n"):
    return BuildOutput(instruction_md=instruction, edits=[],
                       test_file_name="tests/test_feature_x.py", test_code=test_code)


def test_leak_problems():
    long = "Implement the feature precisely. " * 20
    assert leak_problems(_out(long)) == []
    assert any("test_feature" in p for p in leak_problems(_out(long + " see test_feature_x")))
    assert any("test_alpha" in p for p in leak_problems(_out(long + " test_alpha")))
    assert any("too short" in p for p in leak_problems(_out("short")))


PROP = FeatureProposal(
    id="demo-feature", title="t", feature_area="other", kind="new-feature", summary="s",
    rationale="r", behaviour_rules=[], public_api=[], files_touched=["src/click/a.py"],
    novelty_terms=["x"], novelty_argument="n", difficulty="easy",
)
GOOD = BuildOutput(
    instruction_md="Spec. " * 100,
    edits=[FileEdit(path="src/click/a.py", search="y = 2\n", replace="y = 3\n")],
    test_file_name="tests/test_feature_demo.py",
    test_code="def test_one():\n    pass\n",
)
BAD = GOOD.model_copy(update={"edits": [FileEdit(path="src/click/a.py", search="nope", replace="")]})


class FakeLLM:
    input_budget = None

    def __init__(self, replies):
        self.replies = list(replies)
        self.keys = []

    def structured(self, stage, key, prompt, schema, **kw):
        self.keys.append((stage, key, prompt))
        return self.replies.pop(0)


@pytest.fixture
def fake_env(tmp_path, monkeypatch):
    p = Paths(tmp_path)
    p.ensure()

    def make_worktree(p_, base, name):
        wt = tmp_path / "wt" / name
        (wt / "src" / "click").mkdir(parents=True, exist_ok=True)
        (wt / "tests").mkdir(exist_ok=True)
        (wt / "src" / "click" / "a.py").write_text("x = 1\ny = 2\n")
        return wt

    monkeypatch.setattr(build_mod, "load_prepare",
                        lambda p_: SimpleNamespace(base_commit="0" * 40, image="img"))
    monkeypatch.setattr(build_mod, "load_pass_to_pass", lambda p_: ["old::t"])
    monkeypatch.setattr(build_mod, "load_proposal",
                        lambda p_, i, **kw: (PROP, {}, tmp_path / "proposals.json"))
    monkeypatch.setattr(build_mod, "make_worktree", make_worktree)
    monkeypatch.setattr(build_mod, "build_prompt", lambda p_, prop: "initial prompt")
    monkeypatch.setattr(build_mod, "remove_worktree", lambda p_, wt: None)
    monkeypatch.setattr(build_mod, "make_patch", lambda wt: "diff --git a/x b/x\n")
    monkeypatch.setattr(build_mod, "verify", lambda *a: {
        "ok": True, "fail_to_pass": ["tests/test_feature_demo.py::test_one"]})
    return p


def _rc(p, llm):
    return SimpleNamespace(p=p, llm=llm, event=lambda *a, **k: None)


def test_build_repairs_then_succeeds(fake_env):
    llm = FakeLLM([BAD, GOOD])
    result = build_mod.build(_rc(fake_env, llm), "demo-feature")
    assert result["status"] == "ok"
    assert result["repair_loops"] == 1
    assert [k for _, k, _ in llm.keys] == ["demo-feature", "demo-feature-repair-1"]
    assert "Edit could not be applied" in llm.keys[1][2]
    saved = json.loads((fake_env.builds / "demo-feature" / "build.json").read_text())
    assert saved["fail_to_pass"] == ["tests/test_feature_demo.py::test_one"]
    assert (fake_env.builds / "demo-feature" / "solution.patch").exists()


def test_build_gives_up_after_max_loops(fake_env):
    llm = FakeLLM([BAD] * (MAX_REPAIR_LOOPS + 1))
    with pytest.raises(RuntimeError, match=f"after {MAX_REPAIR_LOOPS} repair loops"):
        build_mod.build(_rc(fake_env, llm), "demo-feature")
    assert len(llm.keys) == MAX_REPAIR_LOOPS + 1
    saved = json.loads((fake_env.builds / "demo-feature" / "build.json").read_text())
    assert saved["status"] == "failed"


def test_build_verification_failure_is_fed_back(fake_env, monkeypatch):
    reports = iter([{"ok": False, "pass_without_patch": ["t::x"]},
                    {"ok": True, "fail_to_pass": ["t::x"]}])
    monkeypatch.setattr(build_mod, "verify", lambda *a: next(reports))
    llm = FakeLLM([GOOD, GOOD])
    result = build_mod.build(_rc(fake_env, llm), "demo-feature")
    assert result["repair_loops"] == 1
    assert "pass_without_patch" in llm.keys[1][2]


class BudgetLLM(FakeLLM):
    input_budget = 4400

    def __init__(self, replies):
        super().__init__([])
        self.by_key = replies

    def overhead_tokens(self, schema):
        return 300

    def structured(self, stage, key, prompt, schema, **kw):
        self.keys.append((stage, key, prompt))
        kind = key.split(f"{PROP.id}-", 1)[1].split("-")[0]
        return self.by_key[kind].pop(0)


def test_staged_build_routes_repairs(fake_env, monkeypatch):
    from taskfactory.schemas import Diagnosis, EditsOutput, SpecOutput, TestsOutput

    monkeypatch.setattr(build_mod, "build_prompt", lambda p_, prop: "x" * 60_000)  # too big

    monkeypatch.setattr(build_mod, "load_prepare",
                        lambda p_: SimpleNamespace(base_commit="0" * 40, image="img", tag="8.5.1"))
    reports = iter([
        {"ok": False, "pass_without_patch": ["t::a"]},            # -> tests regenerated
        {"ok": False, "with_patch_failing": ["t::b"], "feature_output": "E  boom"},  # -> diagnose
        {"ok": False, "p2p_failing": ["tests/test_basic.py::x"]},  # -> edits regenerated
        {"ok": True, "fail_to_pass": ["t::a", "t::b"]},
    ])
    monkeypatch.setattr(build_mod, "verify", lambda *a: next(reports))
    tests = TestsOutput(test_file_name="tests/test_feature_demo.py", test_code="def test_a(): pass\n")
    edits = EditsOutput(edits=GOOD.edits)
    llm = BudgetLLM({
        "spec": [SpecOutput(instruction_md=GOOD.instruction_md, needed_units=["f"])],
        "edits": [edits, edits],
        "tests": [tests, tests, tests],
        "diag": [Diagnosis(culprit="tests", reason="test expects wrong message")],
    })
    result = build_mod.build(_rc(fake_env, llm), "demo-feature")
    assert result["builder"] == "StagedBuilder"
    assert result["repair_loops"] == 3
    keys = [k for _, k, _ in llm.keys]
    assert keys == ["demo-feature-spec", "demo-feature-edits", "demo-feature-tests",
                    "demo-feature-tests-r1", "demo-feature-diag-2", "demo-feature-tests-r2",
                    "demo-feature-edits-r3"]
    assert "PASS WITHOUT the feature" in llm.keys[3][2]
    assert "Existing click tests broken" in llm.keys[6][2]


def test_staged_build_edit_error_regenerates_edits(fake_env, monkeypatch):
    from taskfactory.schemas import EditsOutput, SpecOutput, TestsOutput

    monkeypatch.setattr(build_mod, "build_prompt", lambda p_, prop: "x" * 60_000)  # too big

    monkeypatch.setattr(build_mod, "load_prepare",
                        lambda p_: SimpleNamespace(base_commit="0" * 40, image="img", tag="8.5.1"))
    tests = TestsOutput(test_file_name="tests/test_feature_demo.py", test_code="def test_a(): pass\n")
    llm = BudgetLLM({
        "spec": [SpecOutput(instruction_md=GOOD.instruction_md, needed_units=[])],
        "edits": [EditsOutput(edits=BAD.edits), EditsOutput(edits=GOOD.edits)],
        "tests": [tests],
    })
    result = build_mod.build(_rc(fake_env, llm), "demo-feature")
    assert result["repair_loops"] == 1
    assert llm.keys[-1][1] == "demo-feature-edits-r1"
    assert "occurs 0 times" in llm.keys[-1][2]


def test_apply_rejects_diff_style_text(tree):
    edit = FileEdit(path="src/click/a.py", search="y = 2\n", replace="+y = 3\n+z = 4\n")
    with pytest.raises(EditError, match="looks like a unified diff"):
        apply_edits(tree, [edit])


def test_apply_reports_syntax_errors(tree):
    edit = FileEdit(path="src/click/a.py", search="y = 2\n", replace="y = (\n")
    with pytest.raises(EditError, match="syntax error at line"):
        apply_edits(tree, [edit])


def test_apply_strips_stray_added_markers(tree):
    edit = FileEdit(path="src/click/a.py", search="y = 2\n",
                    replace="y = 2\ndef f():\n+    return 1\n+\n")
    apply_edits(tree, [edit])
    assert (tree / "src/click/a.py").read_text() == (
        "x = 1\ny = 2\ndef f():\n    return 1\n\nx = 1\n")


def test_apply_unescapes_literal_newlines(tree):
    edit = FileEdit(path="src/click/a.py", search="x = 1\\ny = 2\\n", replace="x = 1\\ny = 3\\n")
    apply_edits(tree, [edit])
    assert (tree / "src/click/a.py").read_text() == "x = 1\ny = 3\nx = 1\n"


CLICK_OUT = """tests/test_x.py:11: AssertionError
--------------------------------- click output ---------------------------------
$ cli [] -> exit 2, exception SystemExit
Usage: cli [OPTIONS] COMMAND [ARGS]...

Options:
  --help  Show this message and exit.
______________________________ test_two ______________________________
--------------------------------- click output ---------------------------------
$ cli [] -> exit 2, exception SystemExit
Usage: cli [OPTIONS] COMMAND [ARGS]...

Error: Missing command.
=========================== short test summary info ============================
"""


def test_click_output_sections():
    from taskfactory.build import click_output_sections

    text = click_output_sections(CLICK_OUT)
    assert text.count("$ cli []") == 2
    assert "Error: Missing command." in text
    assert "short test summary" not in text


def test_units_matching_output(tmp_path):
    from taskfactory.build import units_matching_output

    (tmp_path / "src" / "click").mkdir(parents=True)
    (tmp_path / "src" / "click" / "core.py").write_text(
        "class Group:\n"
        "    def parse_args(self, ctx, args):\n"
        "        raise NoArgsIsHelpError(ctx)\n"
        "    def invoke(self, ctx):\n"
        "        ctx.fail(_('Missing command.'))\n"
        "    def other(self):\n"
        "        pass\n"
    )
    found = units_matching_output(tmp_path, ["src/click/core.py"], CLICK_OUT)
    assert found == ["Group.parse_args", "Group.invoke"]


def test_apply_rejects_editing_existing_protected_method(tree):
    (tree / "src/click/a.py").write_text("class A:\n    def to_info_dict(self):\n        return {}\n")
    edit = FileEdit(path="src/click/a.py", search="    def to_info_dict(self):\n        return {}\n",
                    replace="    def to_info_dict(self):\n        return {'x': 1}\n")
    with pytest.raises(EditError, match="do not modify to_info_dict"):
        apply_edits(tree, [edit])


def test_apply_allows_unchanged_to_info_dict_as_context(tree):
    (tree / "src/click/a.py").write_text("x = 1\n\ndef to_info_dict(self):\n    return {}\n")
    edit = FileEdit(path="src/click/a.py", search="x = 1\n\ndef to_info_dict(self):\n",
                    replace="x = 2\n\ndef to_info_dict(self):\n")
    apply_edits(tree, [edit])
    assert (tree / "src/click/a.py").read_text().startswith("x = 2")


def test_apply_allows_new_class_with_to_info_dict(tree):
    edit = FileEdit(path="src/click/a.py", search="y = 2\n",
                    replace="y = 2\nclass New:\n    def to_info_dict(self):\n        return {}\n")
    apply_edits(tree, [edit])
    assert "class New" in (tree / "src/click/a.py").read_text()


@pytest.mark.parametrize(("raw", "expected"), [
    ("ParamType: convert", "ParamType.convert"), ("Group.add_command", "Group.add_command"),
    ("`Option`", "Option"), ("click.Context.invoke", "Context.invoke"), ("Group:", "Group"),
])
def test_normalize_unit_name(raw, expected):
    from taskfactory.build import normalize_unit_name

    assert normalize_unit_name(raw) == expected


TESTS = '''import pytest


def test_a():
    pass


@pytest.mark.parametrize("x", [1, 2])
def test_b(x):
    pass


def test_c():
    pass
'''
IDS = [f"tests/test_feature_x.py::{n}" for n in
       ("test_a", "test_b[1]", "test_b[2]", "test_c", "test_d", "test_e", "test_f", "test_g",
        "test_h", "test_i", "test_j")]


def test_prune_candidates_rules():
    from taskfactory.build import prune_candidates

    ok = {"feature_test_ids": IDS, "with_patch_failing": [IDS[0]]}
    assert prune_candidates(ok) == [IDS[0]]
    assert prune_candidates({**ok, "p2p_failing": ["x"]}) == []
    assert prune_candidates({**ok, "pass_without_patch": ["x"]}) == []
    assert prune_candidates({**ok, "with_patch_failing": [IDS[0], "<collect>::f"]}) == []
    assert prune_candidates({**ok, "with_patch_failing": IDS[:3]}) == []  # more than 10%
    few = {"feature_test_ids": IDS[:5], "with_patch_failing": [IDS[0]]}
    assert prune_candidates(few) == []  # fewer than 5 would remain


def test_prune_tests_removes_whole_functions_only():
    from taskfactory.build import prune_tests

    code, names = prune_tests(TESTS, [IDS[0], IDS[1]], IDS)
    assert names == ["test_a"]  # test_b[2] still passes, so test_b stays
    assert "def test_a" not in code and "def test_b" in code and "def test_c" in code
    code, names = prune_tests(TESTS, [IDS[1], IDS[2]], IDS)
    assert names == ["test_b"]
    assert "parametrize" not in code and "def test_b" not in code
    compile(code, "t.py", "exec")


def test_build_prunes_disputed_test_after_two_loops(fake_env, monkeypatch):
    many = [f"tests/test_feature_demo.py::test_{i}" for i in range(10)]
    code = "".join(f"def test_{i}():\n    pass\n\n\n" for i in range(10))
    good = GOOD.model_copy(update={"test_code": code})
    calls = {"n": 0}

    def verify(state, p2p, patched, pristine, test_rel):
        calls["n"] += 1
        text = (patched / test_rel).read_text()
        if "def test_3" in text:
            return {"ok": False, "feature_test_ids": many, "with_patch_failing": [many[3]]}
        return {"ok": True, "fail_to_pass": [m for m in many if m != many[3]]}

    monkeypatch.setattr(build_mod, "verify", verify)
    llm = FakeLLM([good, good, good])
    result = build_mod.build(_rc(fake_env, llm), "demo-feature")
    assert result["pruned_tests"] == ["test_3"]
    assert result["repair_loops"] == 2  # pruning only after two real repairs
    assert len(result["fail_to_pass"]) == 9


def test_build_failure_snapshot_and_resume(fake_env, monkeypatch):
    monkeypatch.setattr(build_mod, "verify", lambda *a: {"ok": False, "pass_without_patch": ["t"]})
    with pytest.raises(RuntimeError, match="--resume"):
        build_mod.build(_rc(fake_env, FakeLLM([GOOD] * 5)), "demo-feature")
    snap = json.loads((fake_env.builds / "demo-feature" / "last_attempt.json").read_text())
    assert snap["loops"] == MAX_REPAIR_LOOPS

    monkeypatch.setattr(build_mod, "verify", lambda *a: {"ok": True, "fail_to_pass": ["t::x"]})
    llm = FakeLLM([])
    result = build_mod.build(_rc(fake_env, llm), "demo-feature", resume=True)
    assert result["status"] == "ok" and result["resumed_after_loops"] == MAX_REPAIR_LOOPS
    assert llm.keys == []  # resumed from the snapshot, no new generation


def test_choose_builder(fake_env, monkeypatch):
    from types import SimpleNamespace as NS

    rc = lambda budget: NS(llm=NS(input_budget=budget, overhead_tokens=lambda s: 300))  # noqa: E731
    monkeypatch.setattr(build_mod, "build_prompt", lambda p_, prop: "x" * 30_000)  # ~10K tokens
    assert build_mod.choose_builder(rc(None), fake_env, PROP) is build_mod.FullBuilder
    assert build_mod.choose_builder(rc(137_500), fake_env, PROP) is build_mod.FullBuilder
    assert build_mod.choose_builder(rc(4_400), fake_env, PROP) is build_mod.StagedBuilder
