"""What ``tf prepare`` found: the click commit, the Docker image and the list of tests."""

from __future__ import annotations

from pydantic import BaseModel

from .config import Paths
from .util import read_json


class PrepareState(BaseModel):
    repo_url: str
    tag: str
    base_commit: str
    image: str
    python_image: str
    collected: int
    passed: int
    skipped: int
    failed: int
    pass_to_pass_file: str
    prepared_at: str


def load_prepare(p: Paths) -> PrepareState:
    path = p.state / "prepare.json"
    if not path.exists():
        raise SystemExit("No prepare state found: run `tf prepare` first.")
    return PrepareState.model_validate(read_json(path))


def load_pass_to_pass(p: Paths) -> list[str]:
    return read_json(p.state / "pass_to_pass.json")
