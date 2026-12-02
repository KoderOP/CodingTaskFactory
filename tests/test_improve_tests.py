from types import SimpleNamespace

import pytest

from taskfactory import pipeline
from taskfactory.config import Paths


@pytest.fixture
def setup(tmp_path, monkeypatch):
    p = Paths(tmp_path)
    p.ensure()
    task = p.tasks / "click-live-feature"
    task.mkdir(parents=True)
    (task / "task.toml").write_text('[metadata]\nbuild_id = "feature"\n')
    (p.builds / "feature").mkdir(parents=True)
    (p.builds / "feature" / "build_output.json").write_text("{}")
    (p.validation / task.name).mkdir(parents=True)
    (p.validation / task.name / "mutation.json").write_text(
        '{"passed": false, "kill_rate": 0.667, "mutants": []}')
    calls = []
    regen = iter([False, True])  # attempt 1: new tests rejected, attempt 2: accepted
    monkeypatch.setattr(pipeline, "regenerate_tests",
                        lambda rc, bid, m, attempt: calls.append(("regen", bid, attempt)) or next(regen))
    monkeypatch.setattr(pipeline, "package",
                        lambda rc, bid, name=None: calls.append(("package", bid, name)) or task)
    monkeypatch.setattr(pipeline, "validate_task", lambda rc, d: {
        "passed": True, "nop_reward": 0.0, "oracle_reward": 1.0})
    monkeypatch.setattr(pipeline, "run_mutation",
                        lambda rc, d: {"passed": True, "kill_rate": 0.917})
    rc = SimpleNamespace(p=p, event=lambda *a, **k: None)
    return rc, task, calls


def test_improve_tests_loop(setup):
    rc, task, calls = setup
    result = pipeline.improve_tests(rc, task, attempts=3)
    assert result["passed"] is True and result["kill_rate"] == 0.917
    assert result["build_id"] == "feature"
    # attempt 1 discarded, attempt 2 accepted, no third attempt once passing;
    # packaged under its own folder name, not the build id
    assert calls == [("regen", "feature", 1), ("regen", "feature", 2),
                     ("package", "feature", "live-feature")]
    assert result["attempts"][0]["result"] == "new tests failed verification"
    assert result["attempts"][1]["kill_rate_before"] == 0.667


def test_improve_tests_needs_build(setup):
    rc, task, _ = setup
    with pytest.raises(SystemExit, match="no build artefacts"):
        pipeline.improve_tests(rc, task, build_id="missing")
