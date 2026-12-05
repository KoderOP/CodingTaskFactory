"""Step 8 - ``tf run --count N``: run every step in order and write the final report."""

from __future__ import annotations

import time
import traceback
from pathlib import Path
from typing import Any

from .build import build
from .config import MUTATION_THRESHOLD
from .context import RunContext
from .mine import mine
from .mutate import regenerate_tests, run_mutation
from .package import package
from .prepare import prepare
from .propose import prop_fingerprint, propose
from .similarity import THRESHOLD, matrix
from .state import load_prepare
from .util import log, now_iso, read_json, write_json
from .validate import validate_task

MAX_REVALIDATE = 1
MAX_TEST_REGEN = 2


def process_task(rc: RunContext, task_id: str, skip_validate: bool = False) -> dict[str, Any]:
    started = time.monotonic()
    rec: dict[str, Any] = {"task_id": task_id, "status": "failed", "failures": []}
    try:
        b = build(rc, task_id)
        task_dir = package(rc, task_id)
        v = None
        if not skip_validate:
            for attempt in range(MAX_REVALIDATE + 1):
                v = validate_task(rc, task_dir)
                if v["passed"]:
                    break
                rec["failures"].append(f"validation attempt {attempt}: nop={v['nop_reward']} "
                                       f"oracle={v['oracle_reward']}")
                if attempt < MAX_REVALIDATE:
                    log.warning("sending %s back to build after failed validation", task_id)
                    feedback = (f"Harbor validation failed: nop reward {v['nop_reward']} "
                                f"(expected 0.0), oracle reward {v['oracle_reward']} (expected 1.0).")
                    b = build(rc, task_id, extra_feedback=feedback)
                    task_dir = package(rc, task_id)
        m = run_mutation(rc, task_dir)
        regen = 0
        while not m["passed"] and regen < MAX_TEST_REGEN:
            regen += 1
            rec["failures"].append(f"mutation kill rate {m['kill_rate']} < {MUTATION_THRESHOLD}; "
                                   f"regenerating tests ({regen})")
            if regenerate_tests(rc, task_id, m, regen):
                task_dir = package(rc, task_id)
                if not skip_validate:
                    v = validate_task(rc, task_dir)
                m = run_mutation(rc, task_dir)
        b = read_json(rc.p.builds / task_id / "build.json")
        rec.update(
            task_dir=str(task_dir.relative_to(rc.p.root)),
            repair_loops=b["repair_loops"],
            test_regenerations=b.get("test_regenerations", 0),
            fail_to_pass=len(b["fail_to_pass"]),
            files_touched=b["files_touched"],
            nop_reward=v["nop_reward"] if v else None,
            oracle_reward=v["oracle_reward"] if v else None,
            validation_passed=bool(v and v["passed"]),
            mutation_kill_rate=m["kill_rate"],
            mutants=m["total"],
            mutation_passed=m["passed"],
        )
        ok = rec["mutation_passed"] and (skip_validate or rec["validation_passed"])
        rec["status"] = "accepted" if ok else "rejected"
    except Exception as e:  # one broken task shouldn't stop the run; it goes in the report
        rec["failures"].append(f"{type(e).__name__}: {e}")
        rec["traceback"] = traceback.format_exc()[-4000:]
        log.error("task %s failed: %s", task_id, e)
    rec["wall_time_sec"] = round(time.monotonic() - started, 1)
    return rec


def improve_tests(rc: RunContext, task_dir: Path, attempts: int = MAX_TEST_REGEN,
                  build_id: str | None = None, skip_validate: bool = False) -> dict[str, Any]:
    """``tf improve-tests``: if a task's tests are too weak (under 80% of the
    deliberate breakages caught), ask the AI for better ones, check them, then
    re-run Harbor and the breakage check. Same loop that ``tf run`` uses."""
    import tomllib

    meta = tomllib.loads((task_dir / "task.toml").read_text()).get("metadata", {})
    build_id = build_id or meta.get("build_id") or task_dir.name.removeprefix("click-")
    if not (rc.p.builds / build_id / "build_output.json").exists():
        raise SystemExit(f"no build artefacts for {build_id!r}; pass --build-id")
    name = task_dir.name.removeprefix("click-")
    name = None if name == build_id else name
    mpath = rc.p.validation / task_dir.name / "mutation.json"
    mutation = read_json(mpath) if mpath.exists() else run_mutation(rc, task_dir)
    validation = None
    history = []
    for attempt in range(1, attempts + 1):
        if mutation["passed"]:
            break
        before = mutation["kill_rate"]
        if not regenerate_tests(rc, build_id, mutation, attempt):
            history.append({"attempt": attempt, "result": "new tests failed verification"})
            continue
        task_dir = package(rc, build_id, name=name)
        if not skip_validate:
            validation = validate_task(rc, task_dir)
        mutation = run_mutation(rc, task_dir)
        history.append({"attempt": attempt, "kill_rate_before": before,
                        "kill_rate_after": mutation["kill_rate"],
                        "nop": validation and validation["nop_reward"],
                        "oracle": validation and validation["oracle_reward"]})
    passed = mutation["passed"] and (validation is None or validation["passed"])
    rc.event("improve-tests", task_dir.name, "ok" if passed else "rejected",
             kill_rate=mutation["kill_rate"], attempts=history)
    return {"task": task_dir.name, "build_id": build_id, "kill_rate": mutation["kill_rate"],
            "passed": passed, "attempts": history}


def write_report(rc: RunContext, report: dict[str, Any]) -> None:
    write_json(rc.run_dir / "report.json", report)
    lines = [
        f"# Task factory run {rc.run_dir.name}",
        "",
        f"- base: `{report['repo']}` @ `{report['base_commit']}` ({report['tag']})",
        f"- LLM backend: `{report['llm']['backend']}`, model `{report['llm']['model']}`",
        f"- tokens: {report['llm']['input_tokens']} in / {report['llm']['output_tokens']} out, "
        f"{report['llm']['calls']} calls, {report['llm']['schema_retries']} schema retries",
        f"- wall time: {report['wall_time_sec']} s",
        f"- accepted: {report['accepted']} / requested {report['count']}",
        "",
        "## Tasks",
        "",
        "| task | status | nop | oracle | F2P | repair loops | test regen | mutation kill | time (s) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for t in report["tasks"]:
        lines.append(
            f"| {t['task_id']} | {t['status']} | {t.get('nop_reward')} | {t.get('oracle_reward')} "
            f"| {t.get('fail_to_pass', '-')} | {t.get('repair_loops', '-')} "
            f"| {t.get('test_regenerations', '-')} "
            f"| {t.get('mutation_kill_rate', '-')} ({t.get('mutants', '-')} mutants) "
            f"| {t['wall_time_sec']} |"
        )
    lines += ["", "## Proposal decisions", "", "| candidate | area | decision | reason |",
              "|---|---|---|---|"]
    for c in report["proposals"]:
        status = "selected" if c["status"] == "ok" else c["status"]
        lines.append(f"| {c['id']} | {c['area']} | {status} | {c['reason']} |")
    lines += ["", "## Similarity check (final tasks)", "",
              ("Score = 0.3·same area + 0.2·J(files) + 0.2·J(API tokens) + 0.3·J(behaviour text); "
               f"near-duplicate at >= {THRESHOLD}."), "",
              "| a | b | score | near-duplicate |", "|---|---|---|---|"]
    for row in report["similarity"]:
        lines.append(f"| {row['a']} | {row['b']} | {row['score']} | {row['near_duplicate']} |")
    lines += ["", "## Failures", ""]
    failures = [(t["task_id"], f) for t in report["tasks"] for f in t["failures"]]
    lines += [f"- `{tid}`: {f}" for tid, f in failures] or ["- none"]
    (rc.run_dir / "report.md").write_text("\n".join(lines) + "\n")


def run_all(rc: RunContext, count: int, candidates: int | None = None, reuse: bool = True,
            skip_validate: bool = False, offline: bool = False) -> dict[str, Any]:
    started = time.monotonic()
    p = rc.p
    if reuse and (p.state / "prepare.json").exists():
        log.info("reusing cached prepare state")
    else:
        prepare(p)
    state = load_prepare(p)
    mine(p)
    props = propose(rc, count=count, candidates=candidates, offline=offline)
    tasks = [process_task(rc, tid, skip_validate=skip_validate) for tid in props["selected"]]

    # If some tasks were rejected, try the spare ideas until we have enough.
    spares = [c["id"] for c in props["candidates"] if props["verdicts"][c["id"]]["status"] == "spare"]
    while sum(t["status"] == "accepted" for t in tasks) < count and spares:
        tasks.append(process_task(rc, spares.pop(0), skip_validate=skip_validate))

    accepted = [t for t in tasks if t["status"] == "accepted"]
    fps = {}
    by_id = {c["id"]: c for c in props["candidates"]}
    for t in accepted:
        c = by_id[t["task_id"]]
        fps[t["task_id"]] = prop_fingerprint(c, t["files_touched"])
    report = {
        "run_id": rc.run_dir.name,
        "finished_at": now_iso(),
        "repo": state.repo_url,
        "tag": state.tag,
        "base_commit": state.base_commit,
        "count": count,
        "accepted": len(accepted),
        "tasks": tasks,
        "proposals": [
            {"id": c["id"], "area": c["feature_area"],
             "status": props["verdicts"][c["id"]]["status"],
             "reason": props["verdicts"][c["id"]].get("reason", "")}
            for c in props["candidates"]
        ],
        "fingerprints": fps,
        "similarity": matrix(fps),
        "llm": {"backend": rc.llm.backend, "model": rc.llm.model, **rc.llm.usage},
        "wall_time_sec": round(time.monotonic() - started, 1),
        "events": rc.events,
    }
    write_report(rc, report)
    return report
