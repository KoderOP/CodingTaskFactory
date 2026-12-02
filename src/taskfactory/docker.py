"""Run click's pytest inside the pinned base image against a host checkout."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import TEMPLATES
from .util import read_json, run


@dataclass
class PytestRun:
    returncode: int
    outcomes: dict[str, str]
    output: str

    def passed(self) -> set[str]:
        return {k for k, v in self.outcomes.items() if v == "passed"}

    def not_passed(self, ids: list[str]) -> list[str]:
        return [i for i in ids if self.outcomes.get(i) != "passed"]


def run_pytest(
    image: str,
    checkout: Path,
    targets: list[str] | None = None,
    extra_args: list[str] | None = None,
    timeout: float = 900,
    debug_output: bool = False,
) -> PytestRun:
    """Run pytest in ``image`` with ``checkout`` mounted at /app.

    The image has click installed in editable mode from /app, so mounting a
    different checkout over /app tests that checkout. Outcomes per node ID
    are recorded by the ``tf_results`` plugin shipped in the templates.
    """
    with tempfile.TemporaryDirectory(prefix="tf-pytest-") as out:
        os.chmod(out, 0o777)
        cmd = [
            "docker", "run", "--rm", "--network", "none",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "-e", "HOME=/tmp",
            "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-e", "PYTHONPATH=/tf",
            "-e", "TF_RESULTS=/out/results.json",
            "-v", f"{TEMPLATES}:/tf:ro",
            "-v", f"{out}:/out",
            "-v", f"{Path(checkout).resolve()}:/app",
            "-w", "/app",
            image,
            "python", "-m", "pytest", "-p", "no:cacheprovider", "-p", "tf_results",
            *(["-p", "tf_debug"] if debug_output else []),
            "-q", "-rfE", *(extra_args or []), *(targets or ["tests"]),
        ]
        proc = run(cmd, check=False, timeout=timeout)
        results = Path(out) / "results.json"
        outcomes = read_json(results) if results.exists() else {}
    return PytestRun(proc.returncode, outcomes, (proc.stdout or "") + (proc.stderr or ""))
