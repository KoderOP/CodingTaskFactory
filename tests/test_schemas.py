import pytest
from pydantic import ValidationError

from taskfactory.schemas import BuildOutput, FeatureProposal

BASE = dict(
    id="good-slug", title="t", feature_area="param-types", kind="new-feature", summary="s",
    rationale="r", behaviour_rules=["x"], public_api=["click.X"], files_touched=["src/click/types.py"],
    novelty_terms=["X"], novelty_argument="n", difficulty="easy",
)


def test_proposal_ok():
    assert FeatureProposal(**BASE).id == "good-slug"


@pytest.mark.parametrize("bad", ["Bad", "a", "has space", "x" * 60])
def test_proposal_bad_slug(bad):
    with pytest.raises(ValidationError):
        FeatureProposal(**{**BASE, "id": bad})


def test_proposal_rejects_unknown_area_and_extra_keys():
    with pytest.raises(ValidationError):
        FeatureProposal(**{**BASE, "feature_area": "nonsense"})
    with pytest.raises(ValidationError):
        FeatureProposal(**{**BASE, "extra": 1})


@pytest.mark.parametrize("name", ["tests/test_x.py", "test_feature_x.py", "tests/test_feature_X.py"])
def test_build_output_test_file_name(name):
    with pytest.raises(ValidationError):
        BuildOutput(instruction_md="i", edits=[], test_file_name=name, test_code="")
