"""Step 4 - ``tf build <id>``: turn one feature idea into a working task.

The AI writes three things: the task description, the code change (as
"find this text, replace it with that" edits) and the tests. We never trust
that output; we check it:

1. Apply the edits to a fresh copy of click. Every "find" text must appear
   exactly once, and only files under src/click may be changed.
2. Run the new tests on the changed code. They must all pass.
3. Run click's own test suite on the changed code. Nothing may break.
4. Run the new tests on the original code. They must all fail (otherwise
   they don't test anything new).
5. Make sure the description doesn't give away the tests or the solution.

If any check fails, the AI gets the exact problem back and tries again
(up to MAX_REPAIR_LOOPS times).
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


# --- Scratch copies of click ---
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


# --- Applying the AI's code edits ---
def _looks_like_diff(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    marked = [ln for ln in lines if re.match(r"^[+-](?![+-=])", ln)]
    return bool(lines) and len(marked) >= max(1, len(lines) // 2)


_ADDED_MARK = re.compile(r"^\+(?=[ \t]|$)", re.M)


def strip_added_markers(text: str) -> str:
    """Remove stray "+" signs the AI sometimes leaves at the start of lines,
    copied from diff output. Real click code never starts a line with "+"."""
    return _ADDED_MARK.sub("", text)


# click's own tests compare the output of these methods exactly, so any
# change to them breaks existing tests. The AI is not allowed to edit them.
PROTECTED_METHODS = ("to_info_dict",)


def apply_edits(root: Path, edits: list[Any]) -> list[str]:
    touched = []
    for i, e in enumerate(edits):
        for name in PROTECTED_METHODS:
            # Only editing an existing method is blocked. A brand-new class is
            # allowed to define its own to_info_dict().
            m = re.search(rf"def {name}\b", e.search)
            # It's fine if the method only appears as unchanged surrounding text.
            if m and e.search[m.start():] not in e.replace:
                raise EditError(
                    f"edit {i}: do not modify {name}(): click's existing tests compare its "
                    "output exactly, so any change breaks them. Implement the feature "
                    "without touching it."
                )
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


# --- Checking the description doesn't give answers away ---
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


# --- Running the tests ---
def verify(state, p2p: list[str], patched: Path, pristine: Path, test_rel: str) -> dict[str, Any]:
    feat = run_pytest(state.image, patched, [test_rel], debug_output=True)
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


# --- Two ways of asking the AI: one big request, or several small ones ---
def summarize_failure(report: dict[str, Any], limit: int = 2500) -> str:
    """Turn a failed check into a short message the AI can act on."""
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
        click_out = click_output_sections(output)
        if click_out:
            parts.append("What the CLI printed in failing tests:\n" + click_out[:1500])
        keep = [ln for ln in output.splitlines()
                if ln.startswith(("E ", "FAILED", "ERROR", ">")) or "Error" in ln]
        parts.append("pytest output (excerpt):\n" + "\n".join(keep)[-limit:])
    return "\n".join(parts)[: limit + 1500]


def normalize_unit_name(name: str) -> str:
    """Accept both ``Group: add_command`` and ``Group.add_command`` spellings."""
    name = name.strip().strip("`")
    if ":" in name:
        head, _, method = name.partition(":")
        name = f"{head.strip()}.{method.strip()}" if method.strip() else head.strip()
    return name.removeprefix("click.")


def click_output_sections(output: str) -> str:
    """Pull out what the CLI printed in failing tests (added by tf_debug.py)."""
    blocks = re.findall(r"-+ click output -+\n(.*?)(?=\n_{3,} |\n=+ |\n-+ [A-Za-z]|\Z)",
                        output, re.S)
    seen, out = set(), []
    for b in blocks:
        b = b.strip()
        if b and b not in seen:
            seen.add(b)
            out.append(b)
    return "\n".join(out)


def units_matching_output(root: Path, files: list[str], output: str) -> list[str]:
    """Find the click functions that produced what the CLI printed (for example
    the code that raises "Error: Missing command."). Those are the places the
    AI should look at when fixing its code."""
    from .excerpts import units as all_units

    needles = {m.strip().rstrip(".") for m in re.findall(r"Error: ([^\n'\"]{6,80})", output)}
    needles = {n.split("{")[0][:40] for n in needles if n}
    if re.search(r"exit 2\b.*\n(Usage: )", output) or "NoArgsIsHelpError" in output:
        needles.add("NoArgsIsHelpError")
    found = []
    for rel in files:
        path = root / rel
        if not path.is_file():
            continue
        for u in all_units(path, rel):
            if "." in u.name and any(n and n in u.text for n in needles):
                found.append(u.name)
    return found[:5]


class FullBuilder:
    """Ask for everything in one request, with whole source files included.
    Used when the AI provider allows big requests."""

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
    """Ask in several small requests, for providers with tight size limits:
    first the description (plus which functions it needs to see), then the code
    change (shown only those functions), then the tests. On failure, only the
    broken part is asked for again."""

    MAX_UNITS = 10

    def __init__(self, rc: RunContext, p: Paths, prop: FeatureProposal, task_id: str):
        self.rc, self.p, self.prop, self.task_id = rc, p, prop, task_id
        self.files = sorted(set(prop.files_touched))
        if any(a.startswith("click.") and "." not in a[6:].split("(")[0] for a in prop.public_api):
            self.files = sorted(set(self.files) | {"src/click/__init__.py"})
        self.instruction = ""
        self.units: list[str] = []

    # --- What we ask the AI ---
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
        self.units = [normalize_unit_name(n) for n in out.needed_units][: self.MAX_UNITS]
        if "src/click/__init__.py" in self.files:
            # New public names get exported here, so always show the real import list.
            self.units = ["imports", *self.units]

    def edits(self, feedback: str = "", key: str = "edits",
              previous: list[FileEdit] | None = None) -> list[FileEdit]:
        from .excerpts import index, render
        from .llm import estimate_tokens

        llm = self.rc.llm
        prev_text = ""
        if previous:
            # Show the AI its previous attempt so it can fix it instead of starting
            # over. Each edit also contains the original code it replaced.
            blocks = [
                f"--- edit {i}: {e.path}\nSEARCH:\n{e.search}\nREPLACE:\n{e.replace}"
                for i, e in enumerate(previous)
            ]
            prev_text = ("\nYour previous edits (shown as plain text; output them again as "
                         "JSON with real newlines) - fix them:\n" + "\n".join(blocks)[:5000] + "\n")
            extra = units_matching_output(self.p.click, self.files, feedback)
            extra += self._extra_units_hint(feedback)
            if extra:
                # Code related to the failure goes first so it fits in the request,
                # right after the import list.
                pinned = ["imports"] if "imports" in self.units else []
                self.units = list(dict.fromkeys(pinned + extra + self.units))[: self.MAX_UNITS + 4]
                log.info("build %s: repair excerpts prioritise %s", self.task_id, extra)
        head = f"""Implement this click feature as search/replace edits of the source code.

Specification:
{self.instruction}

Rules for `edits` (list of {{path, search, replace}}):
- Plain Python source only: no diff markers (+/-), no "###" excerpt header lines.
- `search` must be copied VERBATIM from ONE excerpt below (exact indentation, consecutive
  lines), be 1-15 lines long and occur exactly once in its file - include a distinctive
  line such as a `def` line. `replace` is the complete new text for that span.
- To ADD new code (a class, a function, an import), use as `search` one or two complete
  lines copied from an excerpt as an anchor, and put the anchor plus the new code in
  `replace`. Never invent lines that are not in the excerpts.
- Only edit files under src/click/. Do not edit tests.
- Keep all existing behaviour unchanged except where the specification requires it:
  click's existing test suite must keep passing.
- Never modify any to_info_dict() method (click's tests compare its output exactly).
- Trace the whole call path the feature affects (e.g. parsing happens in parse_args
  before invoke) and edit every unit needed.
{feedback}{prev_text}
Source excerpts (unmodified base commit):
"""
        budget = (llm.input_budget or 10**6) - llm.overhead_tokens(EditsOutput) - estimate_tokens(head)
        if previous and budget * 3 < 1500:
            # Not enough room for both: keep the previous edits, skip the source code.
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
        """Functions named in an error (like ``Group.parse_args``) that the AI
        hasn't been shown yet."""
        from .excerpts import units as all_units

        names = set()
        for rel in self.files:
            path = self.p.click / rel
            if path.is_file():
                names |= {u.name for u in all_units(path, rel)}
        # Only count full names like ``Group.parse_args``. A bare name such as
        # ``__init__`` exists in every class and would pull in unrelated code.
        qualified = set(re.findall(r"\b([A-Z][A-Za-z0-9_]*\.[a-z_][A-Za-z0-9_]*)", feedback))
        return [n for n in sorted(names)
                if n in qualified and n not in self.units
                and n.split(".")[1] not in PROTECTED_METHODS][:4]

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

    # --- Used by the build loop ---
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


# --- Dropping a test the AI can't agree with ---
MAX_PRUNED = 2


def prune_candidates(report: dict[str, Any]) -> list[str]:
    """Tests we may drop: only a handful fail, nothing else is wrong, and
    enough tests would still be left."""
    ids = report.get("feature_test_ids") or []
    failing = [i for i in report.get("with_patch_failing") or [] if "::" in i]
    if (report.get("p2p_failing") or report.get("pass_without_patch")
            or report.get("too_few_tests") is not None or not failing
            or len(failing) != len(report.get("with_patch_failing") or [])):
        return []
    if len(failing) > min(MAX_PRUNED, max(1, len(ids) // 10)):
        return []
    if len(ids) - len(failing) < MIN_FEATURE_TESTS:
        return []
    return failing


def prune_tests(test_code: str, failing: list[str], ids: list[str]) -> tuple[str, list[str]]:
    """Delete test functions whose every case is failing."""
    import ast as _ast

    def func(node_id: str) -> str:
        return node_id.split("::")[-1].split("[")[0]

    failing_set = set(failing)
    by_func: dict[str, list[str]] = {}
    for i in ids:
        by_func.setdefault(func(i), []).append(i)
    doomed = {f for f, cases in by_func.items() if cases and all(c in failing_set for c in cases)}
    tree = _ast.parse(test_code)
    lines = test_code.splitlines(keepends=True)
    spans = []
    for node in tree.body:
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and node.name in doomed:
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            spans.append((start, node.end_lineno))
    for start, end in sorted(spans, reverse=True):
        del lines[start - 1 : end]
    return "".join(lines), sorted(doomed & {n for n in by_func})


def choose_builder(rc: RunContext, p: Paths, prop: FeatureProposal) -> type:
    """Use one big request when it fits the provider's size limit, otherwise
    several small ones."""
    from .llm import estimate_tokens

    budget = rc.llm.input_budget
    if budget is None:
        return FullBuilder
    need = estimate_tokens(build_prompt(p, prop)) + rc.llm.overhead_tokens(BuildOutput)
    return FullBuilder if need <= budget else StagedBuilder


# --- The build step itself ---
def build(rc: RunContext, task_id: str, initial: BuildOutput | None = None,
          extra_feedback: str | None = None, resume: bool = False,
          from_run: str | None = None) -> dict[str, Any]:
    p = rc.p
    state = load_prepare(p)
    p2p = load_pass_to_pass(p)
    prop, _, proposal_source = load_proposal(
        p, task_id, run=from_run, backend=getattr(rc.llm, "backend", None),
        current_run=getattr(rc, "run_dir", None))
    log.info("build %s: proposal from %s", task_id, proposal_source)
    out_dir = p.builds / task_id
    out_dir.mkdir(parents=True, exist_ok=True)

    builder_cls = choose_builder(rc, p, prop)
    builder = builder_cls(rc, p, prop, task_id)
    log.info("build %s: using %s", task_id, builder_cls.__name__)
    resumed_from = 0
    if resume:
        snap_path = out_dir / "last_attempt.json"
        if not snap_path.exists():
            raise SystemExit(f"no failed attempt to resume for {task_id}")
        snap = read_json(snap_path)
        initial = BuildOutput.model_validate(snap["build_output"])
        resumed_from = snap.get("loops", 0)
        if isinstance(builder, StagedBuilder):
            builder.instruction = initial.instruction_md
            builder.units = snap.get("units", [])
        log.info("build %s: resuming after %d earlier repair loops", task_id, resumed_from)
    if initial is not None:
        out = initial
    else:
        prev = None
        if extra_feedback and (out_dir / "build_output.json").exists():
            prev = BuildOutput.model_validate(read_json(out_dir / "build_output.json"))
        out = builder.initial(extra_feedback, prev)

    history = []
    loops = 0
    pruned: list[str] = []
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
        # After a couple of repair rounds, if only one or two tests still disagree
        # with the solution, drop them instead of spending more AI calls. Mutation
        # testing later checks that the remaining tests are still strong enough.
        candidates = prune_candidates(report) if failure.get("kind") == "verify" else []
        if candidates and (loops >= 2 or resumed_from) and len(pruned) < MAX_PRUNED:
            new_code, names = prune_tests(out.test_code, candidates, report["feature_test_ids"])
            if names and len(pruned) + len(names) <= MAX_PRUNED:
                pruned += names
                log.warning("build %s: pruning disputed tests %s", task_id, names)
                history[-1]["pruned"] = names
                out = out.model_copy(update={"test_code": new_code})
                for wt in (patched, pristine):
                    remove_worktree(p, wt)
                continue
        if loops >= MAX_REPAIR_LOOPS:
            rc.event("build", task_id, "failed", repair_loops=loops, problem=problem[:2000])
            write_json(out_dir / "last_attempt.json", {
                "build_output": out.model_dump(), "units": getattr(builder, "units", []),
                "loops": resumed_from + loops, "last_problem": problem[:12000]})
            write_json(out_dir / "build.json", {"task_id": task_id, "status": "failed",
                                                "repair_loops": loops, "history": history,
                                                "resumable": True})
            raise RuntimeError(f"build {task_id} failed after {loops} repair loops "
                               f"(resume with: tf build {task_id} --resume)")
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
        "proposal_source": str(proposal_source),
        "llm_backend": getattr(rc.llm, "backend", "unknown"),
        "llm_model": getattr(rc.llm, "model", "unknown"),
        "repair_loops": loops,
        "resumed_after_loops": resumed_from,
        "pruned_tests": pruned,
        "files_touched": touched,
        "test_file": Path(out.test_file_name).name,
        "fail_to_pass": report["fail_to_pass"],
        "pass_to_pass_count": len(p2p),
        "history": history,
    }
    write_json(out_dir / "build.json", result)
    rc.event("build", task_id, "ok", repair_loops=loops, f2p=len(report["fail_to_pass"]))
    return result
