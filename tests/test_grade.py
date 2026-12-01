import json
import subprocess
import sys

from conftest import TEMPLATES

F2P = ["t::a", "t::b", "t::c", "t::d"]
P2P = ["old::x", "old::y"]


def test_all_pass_gives_one(grade_module):
    results = {t: "passed" for t in F2P + P2P}
    reward, details = grade_module.compute_reward(results, F2P, P2P)
    assert reward == 1.0
    assert details["fail_to_pass_passed"] == 4


def test_p2p_failure_gives_zero(grade_module):
    results = {t: "passed" for t in F2P + P2P}
    results["old::y"] = "failed"
    assert grade_module.compute_reward(results, F2P, P2P)[0] == 0.0


def test_missing_p2p_counts_as_failure(grade_module):
    results = {t: "passed" for t in F2P + ["old::x"]}
    assert grade_module.compute_reward(results, F2P, P2P)[0] == 0.0


def test_partial_credit(grade_module):
    results = {t: "passed" for t in P2P + ["t::a"]}
    results["t::b"] = "failed"
    results["t::c"] = "skipped"
    reward, details = grade_module.compute_reward(results, F2P, P2P)
    assert reward == 0.25
    assert details["fail_to_pass_failing"] == ["t::b", "t::c", "t::d"]


def test_nothing_passing_is_zero(grade_module):
    results = {t: "passed" for t in P2P}
    assert grade_module.compute_reward(results, F2P, P2P)[0] == 0.0


def test_empty_f2p_is_zero(grade_module):
    assert grade_module.compute_reward({}, [], [])[0] == 0.0


def test_cli_writes_reward_file(tmp_path):
    (tmp_path / "r.json").write_text(json.dumps({"t::a": "passed", "old::x": "passed",
                                                 "t::b": "failed"}))
    (tmp_path / "f.json").write_text(json.dumps(["t::a", "t::b"]))
    (tmp_path / "p.json").write_text(json.dumps(["old::x"]))
    subprocess.run(
        [sys.executable, str(TEMPLATES / "grade.py"), "--results", str(tmp_path / "r.json"),
         "--fail-to-pass", str(tmp_path / "f.json"), "--pass-to-pass", str(tmp_path / "p.json"),
         "--reward", str(tmp_path / "reward.txt"), "--details", str(tmp_path / "d.json")],
        check=True, capture_output=True,
    )
    assert (tmp_path / "reward.txt").read_text() == "0.5\n"


def test_cli_missing_results_gives_zero(tmp_path):
    (tmp_path / "f.json").write_text(json.dumps(["t::a"]))
    (tmp_path / "p.json").write_text(json.dumps([]))
    subprocess.run(
        [sys.executable, str(TEMPLATES / "grade.py"), "--results", str(tmp_path / "nope.json"),
         "--fail-to-pass", str(tmp_path / "f.json"), "--pass-to-pass", str(tmp_path / "p.json"),
         "--reward", str(tmp_path / "reward.txt"), "--details", str(tmp_path / "d.json")],
        check=True, capture_output=True,
    )
    assert (tmp_path / "reward.txt").read_text() == "0.0\n"


def test_results_plugin_records_outcomes(tmp_path):
    (tmp_path / "test_x.py").write_text(
        "import pytest\n"
        "def test_ok(): pass\n"
        "def test_bad(): assert 0\n"
        "@pytest.mark.skip\n"
        "def test_skip(): pass\n"
        "@pytest.fixture\n"
        "def broken():\n    yield\n    raise RuntimeError\n"
        "def test_teardown_error(broken): pass\n"
    )
    out = tmp_path / "out.json"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tf_results", "-p", "no:cacheprovider",
         str(tmp_path / "test_x.py")],
        env={"PYTHONPATH": str(TEMPLATES), "TF_RESULTS": str(out), "PATH": "/usr/bin:/bin"},
        cwd=tmp_path, capture_output=True,
    )
    data = json.loads(out.read_text())
    assert data["test_x.py::test_ok"] == "passed"
    assert data["test_x.py::test_bad"] == "failed"
    assert data["test_x.py::test_skip"] == "skipped"
    assert data["test_x.py::test_teardown_error"] == "failed"
