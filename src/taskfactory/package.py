"""Step 5 - ``tf package <id>``: write the finished task folder in Harbor's format.

What ends up in ``tasks/click-<id>/``::

    instruction.md          what the AI agent is asked to build (all it sees)
    task.toml               details: click version, licence, difficulty, novelty check
    environment/Dockerfile  how to build the starting point: click at the pinned commit
    solution/               the reference solution and the script that applies it
    tests/                  the hidden tests and the script that scores the agent

The layout follows what Harbor 0.25 expects (see docs/HARBOR_NOTES.md).
Every folder is checked with ``harbor lint`` before we accept it.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import tomli_w

from .config import LICENSE, MAX_REPAIR_LOOPS, TASK_ORG, TEMPLATES, harbor_bin
from .context import RunContext
from .prepare import render_dockerfile
from .propose import load_proposal, prop_fingerprint
from .state import load_pass_to_pass, load_prepare
from .util import now_iso, read_json, run, write_json

TIME_ESTIMATES = {"easy": (20, 60), "medium": (45, 120), "hard": (90, 240)}


def task_toml(task_id: str, prop, verdict, build, state) -> dict[str, Any]:
    expert, junior = TIME_ESTIMATES[prop.difficulty]
    novelty = verdict.get("novelty", {})
    return {
        "schema_version": "1.4",
        # The tests run in a fresh container that only receives the agent's
        # src/ folder, so the agent can't edit the tests it is graded on.
        "artifacts": ["/app/src"],
        "task": {
            "name": f"{TASK_ORG}/click-{task_id}",
            "version": "1.0.0",
            "description": prop.title,
            "authors": [{"name": "tracii-task-factory"}],
            "keywords": ["click", "python", prop.kind, prop.feature_area],
        },
        "metadata": {
            "repo_url": state.repo_url,
            "base_commit": state.base_commit,
            "base_tag": state.tag,
            "license": LICENSE,
            "difficulty": prop.difficulty,
            "category": prop.kind,
            "feature_area": prop.feature_area,
            "tags": ["click", prop.feature_area, prop.kind],
            "author_name": "tracii-task-factory",
            "author_email": "unknown",
            "expert_time_estimate_min": float(expert),
            "junior_time_estimate_min": float(junior),
            "public_api": prop.public_api,
            "files_touched": build["files_touched"],
            "fail_to_pass_count": len(build["fail_to_pass"]),
            "pass_to_pass_count": build["pass_to_pass_count"],
            "repair_loops": build["repair_loops"],
            "max_repair_loops": MAX_REPAIR_LOOPS,
            "fingerprint": prop_fingerprint(prop, build["files_touched"]),
            "novelty_check": {
                "novel": novelty.get("novel", False),
                "checked_at": novelty.get("checked_at", ""),
                "refs_searched": novelty.get("refs_searched", []),
                "terms": {
                    term: {
                        "source_hits": len(info.get("source_hits", [])),
                        "pr_hits": [f"#{h['number']} [{h['state']}] {h['title']}"
                                    for h in info.get("pr_hits", [])][:10],
                        "blocking_open_prs": len(info.get("blocking_open_prs", [])),
                    }
                    for term, info in novelty.get("terms", {}).items()
                },
                "argument": prop.novelty_argument,
            },
            "packaged_at": now_iso(),
        },
        "verifier": {
            "timeout_sec": 900.0,
            "environment_mode": "separate",
            "network_mode": "no-network",
        },
        "agent": {"timeout_sec": 3600.0, "user": "agent"},
        "environment": {"build_timeout_sec": 1200.0, "cpus": 1, "memory_mb": 2048},
    }


def package(rc: RunContext, task_id: str, lint: bool = True, name: str | None = None) -> Path:
    """Write the task folder. ``name`` lets you save a second version of the same
    idea (for example one made by a live AI) without overwriting the first."""
    p = rc.p
    state = load_prepare(p)
    bdir = p.builds / task_id
    build = read_json(bdir / "build.json")
    # Use the same feature idea the build step used.
    source = Path(build["proposal_source"]) if build.get("proposal_source") else None
    prop, verdict, _ = load_proposal(p, task_id, source=source)
    if build.get("status") != "ok":
        raise SystemExit(f"task {task_id} has no successful build")

    dest = p.tasks / f"click-{name or task_id}"
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "environment").mkdir(parents=True)
    (dest / "solution").mkdir()
    (dest / "tests").mkdir()

    shutil.copy(bdir / "instruction.md", dest / "instruction.md")
    (dest / "environment" / "Dockerfile").write_text(render_dockerfile(state.base_commit))
    shutil.copy(bdir / "solution.patch", dest / "solution" / "solution.patch")
    shutil.copy(TEMPLATES / "solve.sh", dest / "solution" / "solve.sh")
    for name in ("test.sh", "grade.py", "tf_results.py"):
        shutil.copy(TEMPLATES / name, dest / "tests" / name)
    shutil.copy(bdir / build["test_file"], dest / "tests" / build["test_file"])
    write_json(dest / "tests" / "fail_to_pass.json", build["fail_to_pass"])
    write_json(dest / "tests" / "pass_to_pass.json", load_pass_to_pass(p))
    for script in (dest / "solution" / "solve.sh", dest / "tests" / "test.sh"):
        script.chmod(0o755)
    config = task_toml(task_id, prop, verdict, build, state)
    if name:
        config["task"]["name"] = f"{TASK_ORG}/click-{name}"
    config["metadata"]["build_id"] = task_id
    config["metadata"]["generated_by"] = {
        "backend": build.get("llm_backend", "unknown"), "model": build.get("llm_model", "unknown"),
        "builder": build.get("builder", "unknown")}
    (dest / "task.toml").write_text(tomli_w.dumps(config))

    if lint:
        proc = run([harbor_bin(), "lint", "--json", str(dest)], check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"harbor lint failed for {dest}:\n{proc.stdout}{proc.stderr}")
    rc.event("package", task_id, "ok", path=str(dest))
    return dest
