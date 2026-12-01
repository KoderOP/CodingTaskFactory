"""Stage 4 - ``tf build <id>``: instruction, reference patch and feature tests.

The LLM returns a :class:`BuildOutput` (instruction + search/replace edits +
test file). Code then:

1. applies the edits in a fresh git worktree at ``base_commit`` (every
   ``search`` must match exactly once, paths must stay under ``src/click``);
2. runs the feature tests WITH the patch (all must pass);
3. runs click's existing suite WITH the patch (every pass_to_pass ID must pass);
4. runs the feature tests WITHOUT the patch (every test must fail);
5. checks the instruction does not leak tests or solution internals.

Failures are fed back to the LLM for up to ``MAX_REPAIR_LOOPS`` repairs.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from .config import MAX_REPAIR_LOOPS, Paths
from .context import RunContext
from .docker import run_pytest
from .propose import load_proposal
from .schemas import BuildOutput, FeatureProposal
from .state import load_pass_to_pass, load_prepare
from .util import log, read_json, run, write_json

MIN_FEATURE_TESTS = 5


class EditError(ValueError):
    pass


# -- worktrees -------------------------------------------------------------------
def make_worktree(p: Paths, base_commit: str, name: str) -> Path:
    wt = p.work / name
    if wt.exists():
        run(["git", "worktree", "remove", "--force", str(wt)], cwd=p.click, check=False)
        shutil.rmtree(wt, ignore_errors=True)
    run(["git", "worktree", "prune"], cwd=p.click, check=False)
    run(["git", "worktree", "add", "-q", "--detach", str(wt), base_commit], cwd=p.click)
    return wt


def remove_worktree(p: Paths, wt: Path) -> None:
    run(["git", "worktree", "remove", "--force", str(wt)], cwd=p.click, check=False)


# -- edits -----------------------------------------------------------------------
def apply_edits(root: Path, edits: list[Any]) -> list[str]:
    touched = []
    for i, e in enumerate(edits):
        rel = Path(e.path)
        if rel.is_absolute() or ".." in rel.parts or not str(rel).startswith("src/click/"):
            raise EditError(f"edit {i}: path must be under src/click/: {e.path}")
        target = root / rel
        if e.search == "":
            if target.exists():
                raise EditError(f"edit {i}: empty search but {e.path} already exists")
            target.write_text(e.replace, encoding="utf-8")
        else:
            if not target.exists():
                raise EditError(f"edit {i}: file does not exist: {e.path}")
            text = target.read_text(encoding="utf-8")
            n = text.count(e.search)
            if n != 1:
                raise EditError(
                    f"edit {i}: search text occurs {n} times in {e.path} (must be exactly once):\n"
                    f"{e.search[:300]}"
                )
            target.write_text(text.replace(e.search, e.replace, 1), encoding="utf-8")
        touched.append(str(rel))
    return sorted(set(touched))


def make_patch(wt: Path) -> str:
    run(["git", "add", "-A", "src"], cwd=wt)
    patch = run(["git", "diff", "--cached", "--no-color", "--", "src"], cwd=wt).stdout
    run(["git", "reset", "-q"], cwd=wt)
    return patch


# -- leak checks -----------------------------------------------------------------
def leak_problems(out: BuildOutput) -> list[str]:
    text = out.instruction_md
    problems = []
    for word in ("test_feature", "fail_to_pass", "pass_to_pass", "hidden test", "solution.patch"):
        if word in text:
            problems.append(f"instruction mentions {word!r}")
    for name in re.findall(r"^def (test_\w+)", out.test_code, re.MULTILINE):
        if name in text:
            problems.append(f"instruction mentions test function {name}")
    if len(text) < 400:
        problems.append("instruction is too short to be a precise specification")
    return problems


# -- verification ----------------------------------------------------------------
def verify(state, p2p: list[str], patched: Path, pristine: Path, test_rel: str) -> dict[str, Any]:
    feat = run_pytest(state.image, patched, [test_rel])
    ids = sorted(k for k in feat.outcomes if k.startswith(test_rel + "::"))
    collect_errors = [k for k in feat.outcomes if k.startswith("<collect>")]
    report: dict[str, Any] = {
        "feature_test_ids": ids,
        "with_patch_failing": [i for i in ids if feat.outcomes[i] != "passed"] + collect_errors,
    }
    if report["with_patch_failing"] or len(ids) < MIN_FEATURE_TESTS:
        report["ok"] = False
        report["feature_output"] = feat.output[-6000:]
        if len(ids) < MIN_FEATURE_TESTS:
            report["too_few_tests"] = len(ids)
        return report

    full = run_pytest(state.image, patched)
    report["p2p_failing"] = full.not_passed(p2p)
    if report["p2p_failing"]:
        report["ok"] = False
        report["full_output"] = full.output[-6000:]
        return report

    (pristine / test_rel).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(patched / test_rel, pristine / test_rel)
    base = run_pytest(state.image, pristine, [test_rel])
    report["pass_without_patch"] = sorted(i for i in ids if base.outcomes.get(i) == "passed")
    (pristine / test_rel).unlink()
    report["ok"] = not report["pass_without_patch"]
    report["fail_to_pass"] = ids
    return report


def feedback_prompt(prop: FeatureProposal, prev: BuildOutput, problem: str) -> str:
    return f"""Your previous build for task `{prop.id}` failed automatic verification.

Problem report:
{problem}

Previous response (JSON):
{prev.model_dump_json()}

Return a corrected complete response with the same schema. Requirements recap: every
search string must occur exactly once in the base file; all feature tests must pass with
the patch, every feature test must FAIL without the patch, and click's existing tests must
keep passing. The instruction must not mention the tests."""


def build_prompt(p: Paths, prop: FeatureProposal) -> str:
    files = []
    for f in sorted(set(prop.files_touched) | {"src/click/__init__.py"}):
        path = p.click / f
        if path.exists():
            files.append(f"### {f}\n```python\n{path.read_text(encoding='utf-8')}\n```")
    conftest = (p.click / "tests" / "conftest.py").read_text(encoding="utf-8")
    return f"""Write the complete task package for this click feature.

Feature proposal (JSON):
{prop.model_dump_json(indent=1)}

Produce:
1. `instruction_md`: the ONLY text the evaluated agent sees. State the precise behaviour,
   the public API (names, signatures, defaults), every edge case and the exact error
   messages. Do not describe how to implement it and never mention tests.
2. `edits`: the reference implementation as search/replace edits against the files
   below. Each `search` must be copied verbatim and occur exactly once in its file.
3. `test_file_name` (tests/test_feature_<slug>.py) and `test_code`: at least 8 pytest
   tests that pin down every rule and error message in the instruction, so that
   deliberate breakages of the implementation (dropped branch, flipped condition,
   changed message, off-by-one) are caught. Use the `runner` fixture from click's
   tests/conftest.py. Use the new API only inside test functions (not at import
   time). Warnings are errors in click's pytest configuration.

click's tests/conftest.py:
```python
{conftest}
```

Source files at the base commit:
{chr(10).join(files)}
"""


# -- stage entry point ---------------------------------------------------------------
def build(rc: RunContext, task_id: str, initial: BuildOutput | None = None,
          extra_feedback: str | None = None) -> dict[str, Any]:
    p = rc.p
    state = load_prepare(p)
    p2p = load_pass_to_pass(p)
    prop, _ = load_proposal(p, task_id)
    out_dir = p.builds / task_id
    out_dir.mkdir(parents=True, exist_ok=True)

    llm = rc.llm
    if initial is not None:
        out = initial
    elif extra_feedback:
        prev = BuildOutput.model_validate(read_json(out_dir / "build_output.json"))
        out = llm.structured("build", f"{task_id}-rebuild",
                             feedback_prompt(prop, prev, extra_feedback), BuildOutput)
    else:
        out = llm.structured("build", task_id, build_prompt(p, prop), BuildOutput)

    history = []
    loops = 0
    while True:
        patched = make_worktree(p, state.base_commit, f"{task_id}-patched")
        pristine = make_worktree(p, state.base_commit, f"{task_id}-pristine")
        problem = ""
        report: dict[str, Any] = {}
        try:
            touched = apply_edits(patched, out.edits)
            (patched / out.test_file_name).write_text(out.test_code, encoding="utf-8")
            leaks = leak_problems(out)
            if leaks:
                problem = "Instruction problems: " + "; ".join(leaks)
            else:
                report = verify(state, p2p, patched, pristine, out.test_file_name)
                if not report["ok"]:
                    problem = json.dumps(report, indent=1)[:12000]
        except EditError as e:
            problem = f"Edit could not be applied: {e}"
            touched = []
        history.append({"loop": loops, "ok": not problem, "problem": problem[:4000]})
        log.info("build %s loop %d: %s", task_id, loops, "ok" if not problem else "FAILED")

        if not problem:
            patch = make_patch(patched)
            break
        if loops >= MAX_REPAIR_LOOPS:
            rc.event("build", task_id, "failed", repair_loops=loops, problem=problem[:2000])
            write_json(out_dir / "build.json", {"task_id": task_id, "status": "failed",
                                                "repair_loops": loops, "history": history})
            raise RuntimeError(f"build {task_id} failed after {loops} repair loops")
        loops += 1
        out = llm.structured("build", f"{task_id}-repair-{loops}",
                             feedback_prompt(prop, out, problem), BuildOutput)

    for wt in (patched, pristine):
        remove_worktree(p, wt)
    write_json(out_dir / "build_output.json", out.model_dump())
    (out_dir / "solution.patch").write_text(patch, encoding="utf-8")
    (out_dir / "instruction.md").write_text(out.instruction_md.rstrip() + "\n", encoding="utf-8")
    (out_dir / Path(out.test_file_name).name).write_text(out.test_code, encoding="utf-8")
    result = {
        "task_id": task_id,
        "status": "ok",
        "base_commit": state.base_commit,
        "repair_loops": loops,
        "files_touched": touched,
        "test_file": Path(out.test_file_name).name,
        "fail_to_pass": report["fail_to_pass"],
        "pass_to_pass_count": len(p2p),
        "history": history,
    }
    write_json(out_dir / "build.json", result)
    rc.event("build", task_id, "ok", repair_loops=loops, f2p=len(report["fail_to_pass"]))
    return result
