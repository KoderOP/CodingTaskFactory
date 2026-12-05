"""The exact JSON shapes the AI must answer in. Anything else is rejected."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

FeatureArea = Literal[
    "param-types",
    "option-constraints",
    "help-formatting",
    "command-groups",
    "value-sources",
    "shell-completion",
    "context",
    "testing-utilities",
    "other",
]

_SLUG = re.compile(r"^[a-z][a-z0-9-]{2,48}$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FeatureProposal(Strict):
    id: str = Field(description="kebab-case slug, e.g. 'byte-size-type'")
    title: str
    feature_area: FeatureArea
    kind: Literal["new-feature", "behaviour-change"]
    summary: str
    rationale: str
    behaviour_rules: list[str] = Field(description="Observable rules the tests will pin down")
    public_api: list[str] = Field(description="New/changed public names, e.g. 'click.ByteSize'")
    files_touched: list[str] = Field(description="Repo-relative paths under src/click")
    novelty_terms: list[str] = Field(
        description="Identifiers to grep for in later click releases/PRs to prove novelty"
    )
    novelty_argument: str
    difficulty: Literal["easy", "medium", "hard"]

    @field_validator("id")
    @classmethod
    def _slug(cls, v: str) -> str:
        if not _SLUG.match(v):
            raise ValueError("id must be a kebab-case slug of 3-49 chars")
        return v


class ProposalBatch(Strict):
    proposals: list[FeatureProposal]


class FileEdit(Strict):
    path: str = Field(description="Repo-relative path under src/click/")
    search: str = Field(description="Exact text that occurs once in the base file ('' = new file)")
    replace: str


class BuildOutput(Strict):
    instruction_md: str = Field(description="Full task statement shown to the agent")
    edits: list[FileEdit] = Field(description="Reference solution as search/replace edits")
    test_file_name: str = Field(description="tests/test_feature_<slug>.py")
    test_code: str
    notes: str = ""

    @field_validator("test_file_name")
    @classmethod
    def _test_name(cls, v: str) -> str:
        if not re.fullmatch(r"tests/test_feature_[a-z0-9_]+\.py", v):
            raise ValueError("test_file_name must match tests/test_feature_<slug>.py")
        return v


class TestRegen(Strict):
    test_code: str
    notes: str = ""


# --- Shapes for the step-by-step build (small request limits) ---
class SpecOutput(Strict):
    instruction_md: str = Field(description="Full task statement shown to the agent")
    needed_units: list[str] = Field(
        description="Names from the source index (e.g. 'Group.add_command') whose code is "
        "needed to implement the feature, most important first"
    )


class EditsOutput(Strict):
    edits: list[FileEdit]


class TestsOutput(Strict):
    test_file_name: str = Field(description="tests/test_feature_<slug>.py")
    test_code: str

    @field_validator("test_file_name")
    @classmethod
    def _test_name(cls, v: str) -> str:
        return BuildOutput._test_name(v)


class Diagnosis(Strict):
    culprit: Literal["implementation", "tests"]
    reason: str
