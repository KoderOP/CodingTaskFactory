"""Step 7 - ``tf mutate <id>``: check that a task's tests are actually strong.

We break the reference solution on purpose, in small realistic ways, and
check that the tests notice. A "mutant" is one such broken copy. Only lines
the solution added are touched. The kinds of breakage:

- flip a comparison (``==`` <-> ``!=``, ``<`` <-> ``>=`` ...)
- swap ``and`` / ``or``
- negate an ``if`` condition, or skip its body
- remove a ``not``
- change an error message
- change a number by one (``n`` -> ``n + 1``)
- return ``None`` instead of the real value

A mutant is "killed" when at least one of the task's tests fails on it. If
fewer than 80% are killed, the tests are too weak and the task is rejected
(or the AI is asked for better tests).

Before we start, we check that the unbroken solution still passes after our
code rewriting, so a formatting difference is never mistaken for a catch.
"""

from __future__ import annotations

import ast
import copy
import random
import re
import shutil
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .build import make_worktree, remove_worktree, verify
from .config import MAX_MUTANTS, MIN_MUTANTS, MUTATION_THRESHOLD
from .context import RunContext
from .docker import run_pytest
from .schemas import TestRegen
from .state import load_pass_to_pass, load_prepare
from .util import log, now_iso, read_json, run, write_json

FLIP = {
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.GtE, ast.GtE: ast.Lt,
    ast.LtE: ast.Gt, ast.Gt: ast.LtE, ast.In: ast.NotIn, ast.NotIn: ast.In,
    ast.Is: ast.IsNot, ast.IsNot: ast.Is,
}


@dataclass
class Mutant:
    id: str
    operator: str
    file: str
    line: int
    description: str
    index: int  # which spot in the code this mutant changes
    killed: bool | None = None
    failing_tests: int = 0
    source: str = ""  # the original line of code, before it was broken


def added_lines(patch: str) -> dict[str, set[int]]:
    """For each file in the patch, the line numbers the patch added."""
    out: dict[str, set[int]] = {}
    current = None
    lineno = 0
    for line in patch.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip()
            current = path[2:] if path.startswith("b/") else None
            if current:
                out.setdefault(current, set())
        elif line.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line)
            lineno = int(m.group(1)) if m else 0
        elif current is None:
            continue
        elif line.startswith("+"):
            out[current].add(lineno)
            lineno += 1
        elif line.startswith("-"):
            continue
        else:
            lineno += 1
    return {k: v for k, v in out.items() if k.endswith(".py") and v}


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            ids.add(id(node.value))
    return ids


def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    return {id(c): n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}


def candidates(tree: ast.Module, lines: set[int], file: str) -> list[Mutant]:
    docs = _docstring_ids(tree)
    parents = _parents(tree)
    out = []
    for i, node in enumerate(ast.walk(tree)):
        ln = getattr(node, "lineno", None)
        if ln not in lines:
            continue
        found: list[tuple[str, str]] = []
        if isinstance(node, ast.Compare) and type(node.ops[0]) in FLIP:
            found.append(("flip_compare", f"{type(node.ops[0]).__name__} -> "
                          f"{FLIP[type(node.ops[0])].__name__}"))
        elif isinstance(node, ast.BoolOp):
            found.append(("swap_boolop", "and <-> or"))
        elif isinstance(node, ast.If):
            found.append(("negate_if", "negate if-condition"))
            if not (len(node.body) == 1 and isinstance(node.body[0], ast.Pass)):
                found.append(("drop_branch", "replace if-body with pass"))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            found.append(("drop_not", "remove `not`"))
        elif isinstance(node, ast.Return) and node.value is not None and not (
            isinstance(node.value, ast.Constant) and node.value.value is None
        ):
            found.append(("return_none", "return None instead of value"))
        elif isinstance(node, ast.Constant) and id(node) not in docs:
            parent = parents.get(id(node))
            if isinstance(node.value, bool):
                pass
            elif isinstance(node.value, int) and not isinstance(parent, ast.Subscript):
                found.append(("off_by_one", f"{node.value} -> {node.value + 1}"))
            elif isinstance(node.value, str) and " " in node.value and len(node.value) >= 8:
                found.append(("change_message", f"alter string {node.value[:40]!r}"))
        for op, desc in found:
            out.append(Mutant(id="", operator=op, file=file, line=ln, description=desc, index=i))
    return out


def apply_mutant(tree: ast.Module, m: Mutant) -> ast.Module:
    tree = copy.deepcopy(tree)
    node = list(ast.walk(tree))[m.index]
    actions: dict[str, Callable[[], None]] = {
        "flip_compare": lambda: node.ops.__setitem__(0, FLIP[type(node.ops[0])]()),
        "swap_boolop": lambda: setattr(node, "op", ast.Or() if isinstance(node.op, ast.And)
                                       else ast.And()),
        "negate_if": lambda: setattr(node, "test", ast.UnaryOp(op=ast.Not(), operand=node.test)),
        "drop_branch": lambda: setattr(node, "body", [ast.Pass()]),
        "off_by_one": lambda: setattr(node, "value", node.value + 1),
        "change_message": lambda: setattr(node, "value", node.value.replace(" ", "  ", 1)
                                          .replace("  ", " MUTATED ", 1)),
        "return_none": lambda: setattr(node, "value", ast.Constant(None)),
    }
    if m.operator == "drop_not":
        parent = _parents(tree)[id(node)]
        for field, value in ast.iter_fields(parent):
            if value is node:
                setattr(parent, field, node.operand)
            elif isinstance(value, list) and node in value:
                value[value.index(node)] = node.operand
    else:
        actions[m.operator]()
    return ast.fix_missing_locations(tree)


def pick(cands: list[Mutant], seed: str, limit: int) -> list[Mutant]:
    """Pick mutants of as many different kinds as possible, the same way every run."""
    rng = random.Random(seed)
    by_op: dict[str, list[Mutant]] = {}
    for c in cands:
        by_op.setdefault(c.operator, []).append(c)
    for v in by_op.values():
        rng.shuffle(v)
    chosen: list[Mutant] = []
    while len(chosen) < limit and any(by_op.values()):
        for op in sorted(by_op):
            if by_op[op] and len(chosen) < limit:
                chosen.append(by_op[op].pop())
    for n, m in enumerate(chosen, 1):
        m.id = f"M{n:02d}"
    return chosen


def run_mutation(rc: RunContext, task_dir: Path) -> dict[str, Any]:
    p = rc.p
    state = load_prepare(p)
    tests_dir = task_dir / "tests"
    f2p = read_json(tests_dir / "fail_to_pass.json")
    test_file = next(tests_dir.glob("test_feature_*.py"))
    test_rel = f"tests/{test_file.name}"
    patch = (task_dir / "solution" / "solution.patch").read_text()

    wt = make_worktree(p, state.base_commit, f"{task_dir.name}-mutate")
    try:
        run(["git", "apply", "-"], cwd=wt, input=patch)
        shutil.copy(test_file, wt / test_rel)
        lines = added_lines(patch)
        trees = {f: ast.parse((wt / f).read_text()) for f in lines}
        originals = {f: (wt / f).read_text() for f in lines}

        # Sanity check: the unbroken solution must still pass after reformatting.
        for f, tree in trees.items():
            (wt / f).write_text(ast.unparse(tree) + "\n")
        base = run_pytest(state.image, wt, [test_rel])
        if base.not_passed(f2p):
            raise RuntimeError("mutation baseline (ast.unparse round trip) fails the tests")

        cands = [c for f, tree in trees.items() for c in candidates(tree, lines[f], f)]
        mutants = pick(cands, task_dir.name, MAX_MUTANTS)
        for m in mutants:
            src_lines = originals[m.file].splitlines()
            m.source = src_lines[m.line - 1].strip() if m.line <= len(src_lines) else ""
            mutated = apply_mutant(trees[m.file], m)
            source = ast.unparse(mutated) + "\n"
            compile(source, m.file, "exec")
            (wt / m.file).write_text(source)
            res = run_pytest(state.image, wt, [test_rel])
            failing = res.not_passed(f2p)
            m.killed = bool(failing)
            m.failing_tests = len(failing)
            (wt / m.file).write_text(ast.unparse(trees[m.file]) + "\n")
            log.info("mutant %s %-14s %s:%d %s", m.id, m.operator, m.file, m.line,
                     "killed" if m.killed else "SURVIVED")
        for f, text in originals.items():
            (wt / f).write_text(text)
    finally:
        remove_worktree(p, wt)

    killed = sum(1 for m in mutants if m.killed)
    total = len(mutants)
    result = {
        "task": task_dir.name,
        "mutated_at": now_iso(),
        "candidates": len(cands),
        "mutants": [asdict(m) for m in mutants],
        "killed": killed,
        "total": total,
        "kill_rate": round(killed / total, 3) if total else 0.0,
        "threshold": MUTATION_THRESHOLD,
        "enough_mutants": total >= MIN_MUTANTS,
    }
    result["passed"] = result["enough_mutants"] and result["kill_rate"] >= MUTATION_THRESHOLD
    write_json(p.validation / task_dir.name / "mutation.json", result)
    rc.event("mutate", task_dir.name, "ok" if result["passed"] else "failed",
             kill_rate=result["kill_rate"], total=total)
    return result


def regenerate_tests(rc: RunContext, task_id: str, mutation: dict[str, Any], attempt: int) -> bool:
    """Ask the AI for stronger tests, showing it the breakages the old tests missed.
    The new tests go through the same checks as in the build step."""
    from .schemas import BuildOutput

    p = rc.p
    state = load_prepare(p)
    bdir = p.builds / task_id
    out = BuildOutput.model_validate(read_json(bdir / "build_output.json"))
    survivors = [
        f"- {m['operator']} at {m['file']}:{m['line']}: {m['description']} | line: {m.get('source', '')}"
        for m in mutation["mutants"] if not m["killed"]
    ]
    head = (
        f"The feature tests for task `{task_id}` let these deliberate breakages of the "
        "reference implementation survive:\n" + "\n".join(survivors)
        + f"\n\nSpecification:\n{out.instruction_md}\n\n"
    )
    tail = ("Return an improved complete test file that still passes against the reference "
            "implementation, fails without it, and kills these mutants. Use the `runner` "
            "fixture or the API directly; warnings are errors; keep it under 200 lines.")
    current = f"Current tests:\n```python\n{out.test_code}\n```\n\n"
    budget = rc.llm.input_budget
    from .llm import estimate_tokens

    if budget is not None and (estimate_tokens(head + current + tail)
                               + rc.llm.overhead_tokens(TestRegen)) > budget:
        current = ""  # no room for the old tests: write new ones from the description
    prompt = head + current + tail
    regen = rc.llm.structured("tests", f"{task_id}-regen-{attempt}", prompt, TestRegen)
    patched = make_worktree(p, state.base_commit, f"{task_id}-regen")
    pristine = make_worktree(p, state.base_commit, f"{task_id}-regen-base")
    try:
        run(["git", "apply", "-"], cwd=patched, input=(bdir / "solution.patch").read_text())
        (patched / out.test_file_name).write_text(regen.test_code)
        report = verify(state, load_pass_to_pass(p), patched, pristine, out.test_file_name)
    finally:
        remove_worktree(p, patched)
        remove_worktree(p, pristine)
    if not report["ok"]:
        log.warning("regenerated tests for %s failed verification", task_id)
        return False
    out.test_code = regen.test_code
    write_json(bdir / "build_output.json", out.model_dump())
    (bdir / Path(out.test_file_name).name).write_text(regen.test_code)
    build = read_json(bdir / "build.json")
    build["fail_to_pass"] = report["fail_to_pass"]
    build.setdefault("test_regenerations", 0)
    build["test_regenerations"] += 1
    write_json(bdir / "build.json", build)
    return True
