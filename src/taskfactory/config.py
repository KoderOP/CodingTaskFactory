"""Paths and constants shared by every pipeline stage."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_URL = "https://github.com/pallets/click"
REPO_GIT = REPO_URL + ".git"
LICENSE = "BSD-3-Clause"
TASK_ORG = "tracii"
PYTHON_IMAGE = "python:3.12.12-slim-bookworm"
# Exact test dependency versions from click's uv.lock at 8.5.1. ``prepare``
# re-reads uv.lock and refuses to continue if they changed.
TEST_PINS = {
    "flit_core": "3.12.0",
    "pytest": "9.0.2",
    "iniconfig": "2.3.0",
    "pluggy": "1.6.0",
    "packaging": "26.0",
    "pygments": "2.20.0",
}
FEATURE_TEST_GLOB = "test_feature_*.py"
MAX_REPAIR_LOOPS = 4
MUTATION_THRESHOLD = 0.8
MIN_MUTANTS = 5
MAX_MUTANTS = 12

TEMPLATES = Path(__file__).parent / "templates"
PROMPTS = Path(__file__).parent / "prompts"


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def cache(self) -> Path:
        return self.root / ".cache"

    @property
    def click(self) -> Path:
        return self.cache / "click"

    @property
    def work(self) -> Path:
        return self.cache / "work"

    @property
    def state(self) -> Path:
        return self.cache / "state"

    @property
    def builds(self) -> Path:
        return self.cache / "builds"

    @property
    def jobs(self) -> Path:
        return self.cache / "harbor-jobs"

    @property
    def tasks(self) -> Path:
        return self.root / "tasks"

    @property
    def validation(self) -> Path:
        return self.root / "validation"

    @property
    def runs(self) -> Path:
        return self.root / "runs"

    @property
    def fixtures(self) -> Path:
        return Path(os.environ.get("TF_REPLAY_DIR", self.root / "fixtures" / "llm"))

    def ensure(self) -> None:
        for p in (self.cache, self.work, self.state, self.builds, self.jobs):
            p.mkdir(parents=True, exist_ok=True)


def paths() -> Paths:
    return Paths(Path(os.environ.get("TF_HOME", Path.cwd())).resolve())


def base_image(tag: str) -> str:
    return f"tracii/click-base:{tag}"


def harbor_bin() -> str:
    explicit = os.environ.get("TF_HARBOR")
    if explicit:
        return explicit
    local = paths().root / ".venv" / "bin" / "harbor"
    return str(local) if local.exists() else "harbor"
