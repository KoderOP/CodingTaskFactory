"""Step 6 - ``tf validate <id|--all>``: prove each task grades correctly, using Harbor.

Two test runs per task:

- "nop": an agent that does nothing. The score must be 0.0 (the tests really
  need the new feature).
- "oracle": an agent that applies our reference solution. The score must be
  1.0 (the task is solvable and the tests agree with the solution).

The commands are the ones from the hackathon brief::

    harbor run -p tasks/<task> -a nop    -k 1 -o <out> --no-delete -y
    harbor run -p tasks/<task> -a oracle -k 1 -o <out> --no-delete -y

Logs and scores are copied to validation/<task>/. No score at all means the
environment crashed, and we report that separately.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from .config import harbor_bin
from .context import RunContext
from .util import Timer, log, now_iso, read_json, run, write_json

EXPECTED = {"nop": 0.0, "oracle": 1.0}
KEEP = [
    "result.json",
    "trial.log",
    "verifier/reward.txt",
    "verifier/grading.json",
    "verifier/test-stdout.txt",
    "agent/oracle.txt",
    "agent/exit-code.txt",
]


def _latest_trial(out: Path) -> Path | None:
    trials = sorted(out.glob("*/*/result.json"), key=lambda f: f.stat().st_mtime)
    return trials[-1].parent if trials else None


def run_agent(rc: RunContext, task_dir: Path, agent: str) -> dict[str, Any]:
    name = task_dir.name
    out = rc.p.jobs / name / agent
    if out.exists():
        shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    cmd = [harbor_bin(), "run", "-p", str(task_dir), "-a", agent, "-k", "1",
           "-o", str(out), "--no-delete", "-y", "-q"]
    with Timer() as t:
        proc = run(cmd, check=False, timeout=3600)

    vdir = rc.p.validation / name / agent
    if vdir.exists():
        shutil.rmtree(vdir)
    vdir.mkdir(parents=True)
    (vdir / "harbor-cli.log").write_text(
        "$ " + " ".join(cmd) + "\n" + (proc.stdout or "") + (proc.stderr or ""))

    reward = None
    exception = None
    trial = _latest_trial(out)
    if trial is not None:
        for rel in KEEP:
            src = trial / rel
            if src.exists():
                dst = vdir / rel.replace("/", "__")
                shutil.copy(src, dst)
        result = read_json(trial / "result.json")
        rewards = (result.get("verifier_result") or {}).get("rewards") or {}
        reward = rewards.get("reward")
        exception = result.get("exception_info")
    status = "ok" if reward is not None and float(reward) == EXPECTED[agent] else "fail"
    if reward is None:
        status = "crash"
    return {
        "agent": agent,
        "command": " ".join(cmd),
        "exit_code": proc.returncode,
        "reward": reward,
        "expected": EXPECTED[agent],
        "status": status,
        "exception": exception,
        "wall_time_sec": round(t.elapsed, 1),
        "trial_dir": str(trial) if trial else None,
    }


def validate_task(rc: RunContext, task_dir: Path) -> dict[str, Any]:
    results = {agent: run_agent(rc, task_dir, agent) for agent in ("nop", "oracle")}
    summary = {
        "task": task_dir.name,
        "validated_at": now_iso(),
        "nop_reward": results["nop"]["reward"],
        "oracle_reward": results["oracle"]["reward"],
        "passed": all(r["status"] == "ok" for r in results.values()),
        "runs": results,
    }
    write_json(rc.p.validation / task_dir.name / "validation.json", summary)
    log.info("validate %s: nop=%s oracle=%s -> %s", task_dir.name, summary["nop_reward"],
             summary["oracle_reward"], "PASS" if summary["passed"] else "FAIL")
    rc.event("validate", task_dir.name, "ok" if summary["passed"] else "failed",
             nop=summary["nop_reward"], oracle=summary["oracle_reward"])
    return summary


def task_dirs(rc: RunContext, target: str | None, all_: bool) -> list[Path]:
    if all_:
        return sorted(d for d in rc.p.tasks.iterdir() if (d / "task.toml").exists())
    assert target
    d = rc.p.tasks / target
    if not d.exists():
        d = rc.p.tasks / f"click-{target}"
    if not (d / "task.toml").exists():
        raise SystemExit(f"no task folder for {target!r}")
    return [d]
