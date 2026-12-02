"""The recorded replay fixtures must keep passing the build stage's edit checks."""

import json
import subprocess
import tarfile
from pathlib import Path

import pytest

from taskfactory.build import apply_edits
from taskfactory.schemas import BuildOutput, ProposalBatch

ROOT = Path(__file__).resolve().parents[1]
CLICK = ROOT / ".cache" / "click"
BASE = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"
BUILDS = sorted((ROOT / "fixtures" / "llm" / "build").glob("*.json"))


def test_proposal_fixture_validates():
    batch = ProposalBatch.model_validate_json(
        (ROOT / "fixtures/llm/propose/candidates.json").read_text())
    assert len(batch.proposals) >= 6


@pytest.mark.parametrize("fixture", BUILDS, ids=lambda f: f.stem)
def test_build_fixture_applies_cleanly(fixture, tmp_path):
    if not (CLICK / ".git").exists():
        pytest.skip("click clone not present (run tf prepare)")
    out = BuildOutput.model_validate(json.loads(fixture.read_text()))
    archive = tmp_path / "src.tar"
    with archive.open("wb") as f:
        subprocess.run(["git", "-C", str(CLICK), "archive", BASE, "src"], stdout=f, check=True)
    with tarfile.open(archive) as t:
        t.extractall(tmp_path, filter="data")
    assert apply_edits(tmp_path, out.edits)
