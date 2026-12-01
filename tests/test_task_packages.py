"""Structural checks on the committed task packages (no Docker needed)."""

import json
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TASKS = sorted(d for d in (ROOT / "tasks").glob("*") if (d / "task.toml").exists())


def test_at_least_five_tasks():
    assert len(TASKS) >= 5


@pytest.mark.parametrize("task", TASKS, ids=lambda d: d.name)
def test_layout_and_metadata(task):
    for rel in ("instruction.md", "environment/Dockerfile", "solution/solve.sh",
                "solution/solution.patch", "tests/test.sh", "tests/grade.py",
                "tests/tf_results.py", "tests/fail_to_pass.json", "tests/pass_to_pass.json"):
        assert (task / rel).is_file(), rel
    cfg = tomllib.loads((task / "task.toml").read_text())
    md = cfg["metadata"]
    assert re.fullmatch(r"[0-9a-f]{40}", md["base_commit"])
    assert md["repo_url"] == "https://github.com/pallets/click"
    assert md["license"] == "BSD-3-Clause"
    assert md["novelty_check"]["novel"] is True
    assert cfg["verifier"]["environment_mode"] == "separate"
    assert md["base_commit"] in (task / "environment" / "Dockerfile").read_text()
    f2p = json.loads((task / "tests" / "fail_to_pass.json").read_text())
    p2p = json.loads((task / "tests" / "pass_to_pass.json").read_text())
    assert len(f2p) >= 5 and len(p2p) > 1000
    assert not set(f2p) & set(p2p)
    test_file = next((task / "tests").glob("test_feature_*.py"))
    assert all(t.startswith(f"tests/{test_file.name}::") for t in f2p)
    instruction = (task / "instruction.md").read_text()
    assert "test_feature" not in instruction and "fail_to_pass" not in instruction


@pytest.mark.parametrize("task", TASKS, ids=lambda d: d.name)
def test_harbor_accepts_config(task):
    harbor = pytest.importorskip("harbor.models.task.config")
    cfg = harbor.TaskConfig.model_validate(tomllib.loads((task / "task.toml").read_text()))
    assert cfg.verifier.environment_mode.value == "separate"
    assert cfg.agent.user == "agent"


@pytest.mark.parametrize("task", TASKS, ids=lambda d: d.name)
def test_validation_recorded(task):
    v = ROOT / "validation" / task.name / "validation.json"
    m = ROOT / "validation" / task.name / "mutation.json"
    assert v.exists() and m.exists()
    data = json.loads(v.read_text())
    assert data["nop_reward"] == 0.0 and data["oracle_reward"] == 1.0
    assert json.loads(m.read_text())["kill_rate"] >= 0.8
