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
from .schemas import (
    BuildOutput,
    Diagnosis,
    EditsOutput,
    FeatureProposal,
    FileEdit,
    SpecOutput,
    TestsOutput,
)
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
def _looks_like_diff(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    marked = [ln for ln in lines if re.match(r"^[+-](?![+-=])", ln)]
    return bool(lines) and len(marked) >= max(1, len(lines) // 2)


_ADDED_MARK = re.compile(r"^\+(?=[ \t]|$)", re.M)


def strip_added_markers(text: str) -> str:
    """Remove stray diff ``+`` markers from added lines (``+    code`` / ``+``).
    Such a line is never valid source in click (continuations are indented)."""
    return _ADDED_MARK.sub("", text)


def apply_edits(root: Path, edits: list[Any]) -> list[str]:
    touched = []
    for e in edits:
        for field in ("search", "replace"):
            value = getattr(e, field)
            if "\n" not in value and "\\n" in value:
                log.info("unescaping literal \\n in an edit of %s", e.path)
                setattr(e, field, value.replace("\\n", "\n").replace("\\t", "\t"))
        if _ADDED_MARK.search(e.replace) and not _ADDED_MARK.search(e.search):
            log.info("stripping stray '+' diff markers from an edit of %s", e.path)
            e.replace = strip_added_markers(e.replace)
    for i, e in enumerate(edits):
        if _looks_like_diff(e.replace) or (e.search and _looks_like_diff(e.search)):
            raise EditError(
                f"edit {i}: text looks like a unified diff (lines start with '+' or '-'). "
                "`search` and `replace` must be plain source code, not a diff."
            )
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
    for rel in sorted(set(touched)):
        if rel.endswith(".py"):
            source = (root / rel).read_text(encoding="utf-8")
            try:
                compile(source, rel, "exec")
            except SyntaxError as err:
                line = source.splitlines()[err.lineno - 1] if err.lineno else ""
                raise EditError(
                    f"after applying the edits {rel} has a syntax error at line {err.lineno}: "
                    f"{err.msg}: {line.strip()!r}"
                ) from None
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


# -- builders: full-context (one call) and staged (small-context mode) -----------
def summarize_failure(report: dict[str, Any], limit: int = 2500) -> str:
    """Short, model-friendly summary of a verification report."""
    parts = []
    if report.get("too_few_tests") is not None:
        parts.append(f"Only {report['too_few_tests']} feature tests were collected; at least "
                     f"{MIN_FEATURE_TESTS} are required.")
    if report.get("with_patch_failing"):
        parts.append("Feature tests failing WITH the reference implementation: "
                     + ", ".join(t.split("::")[-1] for t in report["with_patch_failing"][:12]))
    if report.get("p2p_failing"):
        parts.append("Existing click tests broken by the implementation: "
                     + ", ".join(report["p2p_failing"][:12]))
    if report.get("pass_without_patch"):
        parts.append("Feature tests that PASS WITHOUT the feature (they must fail on the "
                     "unmodified code; test only new behaviour): "
                     + ", ".join(t.split("::")[-1] for t in report["pass_without_patch"][:12]))
    output = report.get("feature_output") or report.get("full_output") or ""
    if output:
        keep = [ln for ln in output.splitlines()
                if ln.startswith(("E ", "FAILED", "ERROR", ">")) or "Error" in ln]
        parts.append("pytest output (excerpt):\n" + "\n".join(keep)[-limit:])
    return "\n".join(parts)[: limit + 1500]


class FullBuilder:
    """One call returns the whole BuildOutput; used when context is unlimited."""

    def __init__(self, rc: RunContext, p: Paths, prop: FeatureProposal, task_id: str):
        self.rc, self.p, self.prop, self.task_id = rc, p, prop, task_id

    def initial(self, extra_feedback: str | None, prev: BuildOutput | None) -> BuildOutput:
        llm = self.rc.llm
        if extra_feedback and prev is not None:
            return llm.structured("build", f"{self.task_id}-rebuild",
                                  feedback_prompt(self.prop, prev, extra_feedback), BuildOutput)
        return llm.structured("build", self.task_id, build_prompt(self.p, self.prop), BuildOutput)

    def repair(self, out: BuildOutput, failure: dict[str, Any], loop: int) -> BuildOutput:
        return self.rc.llm.structured("build", f"{self.task_id}-repair-{loop}",
                                      feedback_prompt(self.prop, out, failure["text"]),
                                      BuildOutput)


class StagedBuilder:
    """Several small calls, each within the per-request token budget:
    spec (+ which source units are needed) -> edits (from verbatim excerpts)
    -> tests; repairs regenerate only the part at fault."""

    MAX_UNITS = 10

    def __init__(self, rc: RunContext, p: Paths, prop: FeatureProposal, task_id: str):
        self.rc, self.p, self.prop, self.task_id = rc, p, prop, task_id
        self.files = sorted(set(prop.files_touched))
        if any(a.startswith("click.") and "." not in a[6:].split("(")[0] for a in prop.public_api):
            self.files = sorted(set(self.files) | {"src/click/__init__.py"})
        self.instruction = ""
        self.units: list[str] = []

    # prompts -------------------------------------------------------------------
    def _proposal_brief(self) -> str:
        d = self.prop.model_dump(include={"title", "kind", "summary", "behaviour_rules",
                                          "public_api", "files_touched"})
        return json.dumps(d, indent=1)

    def spec(self, feedback: str = "") -> None:
        from .excerpts import index

        prompt = f"""Write the task statement for this click feature and list the source code
units needed to implement it.

Feature proposal:
{self._proposal_brief()}

`instruction_md`: the ONLY text the evaluated coding agent sees. Markdown, under 450 words.
State the precise behaviour, the public API (names, signatures, defaults), edge cases and the
exact error messages. Do not describe how to implement it and never mention tests.
Only specify behaviour that click does not have yet, and do not change what existing
introspection such as to_info_dict() returns for existing classes.

`needed_units`: up to {self.MAX_UNITS} names from the index below (exactly as shown, e.g.
`Group.add_command` or a function name) whose code must be read or edited, most important
first.
{feedback}
Source index (click {load_prepare(self.p).tag}):
{index(self.p.click, self.files)}
"""
        out = self.rc.llm.structured("build", f"{self.task_id}-spec", prompt, SpecOutput)
        self.instruction = out.instruction_md
        self.units = out.needed_units[: self.MAX_UNITS]

    def edits(self, feedback: str = "", key: str = "edits",
              previous: list[FileEdit] | None = None) -> list[FileEdit]:
        from .excerpts import index, render
        from .llm import estimate_tokens

        llm = self.rc.llm
        prev_text = ""
        if previous:
            # Show the model its own last attempt so a repair can debug it rather
            # than start over; each edit carries the original code (search) too.
            blocks = [
                f"--- edit {i}: {e.path}\nSEARCH:\n{e.search}\nREPLACE:\n{e.replace}"
                for i, e in enumerate(previous)
            ]
            prev_text = ("\nYour previous edits (shown as plain text; output them again as "
                         "JSON with real newlines) - fix them:\n" + "\n".join(blocks)[:9000] + "\n")
            extra = self._extra_units_hint(feedback)
            if extra:
                self.units = list(dict.fromkeys(self.units + extra))[: self.MAX_UNITS + 4]
        head = f"""Implement this click feature as search/replace edits of the source code.

Specification:
{self.instruction}

Rules for `edits` (list of {{path, search, replace}}):
- Plain Python source only: no diff markers (+/-), no "###" excerpt header lines.
- `search` must be copied VERBATIM from the excerpts below (exact indentation), be 2-15
  lines long and occur exactly once in its file - include a distinctive line such as a
  `def` line. `replace` is the complete new text for that span.
- Only edit files under src/click/. Do not edit tests.
- Keep all existing behaviour unchanged except where the specification requires it:
  click's existing test suite must keep passing.
- Trace the whole call path the feature affects (e.g. parsing happens in parse_args
  before invoke) and edit every unit needed.
{feedback}{prev_text}
Source excerpts (unmodified base commit):
"""
        budget = (llm.input_budget or 10**6) - llm.overhead_tokens(EditsOutput) - estimate_tokens(head)
        if previous and budget * 3 < 1500:
            # Too little room for both: keep the previous edits, drop the excerpts.
            excerpt_index = index(self.p.click, self.files)[:1500]
            out = llm.structured("build", f"{self.task_id}-{key}",
                                 head + "(omitted for space; unit index:)\n" + excerpt_index,
                                 EditsOutput)
            return out.edits
        texts = [self.instruction, *self.prop.public_api, *self.prop.novelty_terms]
        excerpt, unknown = render(self.p.click, self.files, self.units, texts,
                                  max(1500, budget * 3))
        if unknown:
            log.info("build %s: unknown units ignored: %s", self.task_id, unknown)
        out = llm.structured("build", f"{self.task_id}-{key}", head + excerpt, EditsOutput)
        return out.edits

    def _extra_units_hint(self, feedback: str) -> list[str]:
        """Units mentioned in a failure (e.g. ``parse_args`` in a traceback) that
        exist in the touched files but were not shown yet."""
        from .excerpts import units as all_units

        names = set()
        for rel in self.files:
            path = self.p.click / rel
            if path.is_file():
                names |= {u.name for u in all_units(path, rel)}
        words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", feedback))
        return [n for n in sorted(names)
                if "." in n and n.split(".")[1] in words and n not in self.units][:4]

    def tests(self, feedback: str = "", key: str = "tests") -> TestsOutput:
        slug = self.task_id.replace("-", "_")
        prompt = f"""Write the hidden pytest file that grades this click feature.

Specification:
{self.instruction}

Requirements:
- test_file_name: tests/test_feature_{slug}.py
- 8-15 focused tests that pin down every rule and exact error message of the specification,
  so that deliberate breakages of an implementation (dropped branch, flipped condition,
  changed message, off-by-one) are caught.
- Every test must FAIL on current click (feature absent) and PASS on a correct
  implementation. Do not test behaviour click already has.
- Use the `runner` fixture (a click.testing.CliRunner) from click's tests/conftest.py, or
  call the API directly. Use the new API only inside test functions, never at import time.
  Warnings are errors in click's pytest configuration.
- Keep the file under 180 lines.
{feedback}"""
        return self.rc.llm.structured("build", f"{self.task_id}-{key}", prompt, TestsOutput)

    def diagnose(self, summary: str, loop: int) -> str:
        prompt = f"""A reference implementation and its tests for this click feature disagree.

Specification:
{self.instruction[:5000]}

Verification result:
{summary}

Decide which side contradicts the specification: the "implementation" or the "tests"."""
        out = self.rc.llm.structured("build", f"{self.task_id}-diag-{loop}", prompt, Diagnosis)
        log.info("build %s diagnosis: %s (%s)", self.task_id, out.culprit, out.reason[:120])
        return out.culprit

    # strategy interface ----------------------------------------------------------
    def _assemble(self, edits: list[FileEdit], tests: TestsOutput) -> BuildOutput:
        return BuildOutput(instruction_md=self.instruction, edits=edits,
                           test_file_name=tests.test_file_name, test_code=tests.test_code)

    def initial(self, extra_feedback: str | None, prev: BuildOutput | None) -> BuildOutput:
        note = f"\nA previous attempt failed: {extra_feedback}\n" if extra_feedback else ""
        self.spec(note)
        return self._assemble(self.edits(note), self.tests(note))

    def repair(self, out: BuildOutput, failure: dict[str, Any], loop: int) -> BuildOutput:
        kind, report = failure["kind"], failure.get("report") or {}
        tests = TestsOutput(test_file_name=out.test_file_name, test_code=out.test_code)
        edits = out.edits
        fb = lambda text: f"\nYour previous attempt failed verification:\n{text}\n"  # noqa: E731
        if kind == "edit":
            edits = self.edits(fb(failure["text"]), key=f"edits-r{loop}", previous=out.edits)
        elif kind == "leak":
            if "test function" in failure["text"]:
                tests = self.tests(fb(failure["text"] + " Use different test names."),
                                   key=f"tests-r{loop}")
            else:
                self.spec(fb(failure["text"]))
                edits, tests = self.edits(key=f"edits-r{loop}"), self.tests(key=f"tests-r{loop}")
        else:
            summary = summarize_failure(report)
            output = report.get("feature_output") or ""
            broken_src = ("ImportError while loading conftest" in output
                          or "/app/src/click/" in output and "Error" in output
                          and not report.get("feature_test_ids"))
            if report.get("p2p_failing") or broken_src:
                edits = self.edits(fb(summary), key=f"edits-r{loop}", previous=out.edits)
            elif report.get("too_few_tests") is not None or report.get("pass_without_patch"):
                tests = self.tests(fb(summary), key=f"tests-r{loop}")
            elif self.diagnose(summary, loop) == "implementation":
                edits = self.edits(fb(summary), key=f"edits-r{loop}", previous=out.edits)
            else:
                tests = self.tests(fb(summary), key=f"tests-r{loop}")
        return self._assemble(edits, tests)


# -- stage entry point ---------------------------------------------------------------
def build(rc: RunContext, task_id: str, initial: BuildOutput | None = None,
          extra_feedback: str | None = None) -> dict[str, Any]:
    p = rc.p
    state = load_prepare(p)
    p2p = load_pass_to_pass(p)
    prop, _ = load_proposal(p, task_id)
    out_dir = p.builds / task_id
    out_dir.mkdir(parents=True, exist_ok=True)

    builder_cls = FullBuilder if rc.llm.input_budget is None else StagedBuilder
    builder = builder_cls(rc, p, prop, task_id)
    if initial is not None:
        out = initial
    else:
        prev = None
        if extra_feedback and (out_dir / "build_output.json").exists():
            prev = BuildOutput.model_validate(read_json(out_dir / "build_output.json"))
        out = builder.initial(extra_feedback, prev)

    history = []
    loops = 0
    while True:
        patched = make_worktree(p, state.base_commit, f"{task_id}-patched")
        pristine = make_worktree(p, state.base_commit, f"{task_id}-pristine")
        problem = ""
        failure: dict[str, Any] = {}
        report: dict[str, Any] = {}
        try:
            touched = apply_edits(patched, out.edits)
            (patched / out.test_file_name).write_text(out.test_code, encoding="utf-8")
            leaks = leak_problems(out)
            if leaks:
                problem = "Instruction problems: " + "; ".join(leaks)
                failure = {"kind": "leak", "text": problem}
            else:
                report = verify(state, p2p, patched, pristine, out.test_file_name)
                if not report["ok"]:
                    problem = json.dumps(report, indent=1)[:12000]
                    failure = {"kind": "verify", "text": problem, "report": report}
        except EditError as e:
            problem = f"Edit could not be applied: {e}"
            failure = {"kind": "edit", "text": problem}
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
        out = builder.repair(out, failure, loops)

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
        "builder": builder_cls.__name__,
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
