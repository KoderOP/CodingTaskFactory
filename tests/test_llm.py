import json

import pytest

from taskfactory.llm import LLM, LLMError, extract_json, strict_schema
from taskfactory.schemas import BuildOutput, ProposalBatch


def test_extract_json_plain_and_fenced():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('Here:\n```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('prefix {"a": 3} suffix') == {"a": 3}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_extract_json_with_fences_inside_strings():
    doc = {"instruction_md": "Example:\n```python\nprint(1)\n```\n", "n": 1}
    assert extract_json(json.dumps(doc)) == doc
    assert extract_json("```json\n" + json.dumps(doc) + "\n```") == doc


def test_strict_schema_closes_objects():
    schema = strict_schema(BuildOutput)

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            assert "title" not in node
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)


def test_anthropic_backend_requires_model(monkeypatch, tmp_path):
    monkeypatch.delenv("TF_MODEL", raising=False)
    with pytest.raises(LLMError, match="TF_MODEL"):
        LLM(tmp_path, backend="anthropic")
    monkeypatch.setenv("TF_MODEL", "claude-opus-5-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        LLM(tmp_path, backend="anthropic")


def _replay(tmp_path, stage, key, payload):
    d = tmp_path / "fixtures" / stage
    d.mkdir(parents=True)
    (d / f"{key}.json").write_text(payload)
    return LLM(tmp_path / "log", backend="replay", replay_dir=tmp_path / "fixtures")


def test_replay_valid_response_is_logged(tmp_path):
    llm = _replay(tmp_path, "propose", "candidates", json.dumps({"proposals": []}))
    out = llm.structured("propose", "candidates", "prompt text", ProposalBatch)
    assert out.proposals == []
    logs = list((tmp_path / "log").glob("*.json"))
    assert len(logs) == 1
    record = json.loads(logs[0].read_text())
    assert record["prompt"] == "prompt text"
    assert record["stage"] == "propose"


def test_replay_schema_failure_raises(tmp_path):
    llm = _replay(tmp_path, "propose", "candidates", json.dumps({"proposals": [{"id": "X"}]}))
    with pytest.raises(LLMError, match="no schema-valid response"):
        llm.structured("propose", "candidates", "p", ProposalBatch)
    record = json.loads(next((tmp_path / "log").glob("*.json")).read_text())
    assert "validation_error" in record


def test_replay_missing_fixture(tmp_path):
    llm = _replay(tmp_path, "propose", "other", "{}")
    with pytest.raises(LLMError, match="no recorded response"):
        llm.structured("propose", "candidates", "p", ProposalBatch)


def test_anthropic_retry_on_schema_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("TF_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    llm = LLM(tmp_path, backend="anthropic")
    replies = iter(['{"proposals": "bad"}', '{"proposals": []}'])
    seen = []

    def fake(messages, schema, max_tokens):
        seen.append(messages)
        return next(replies), {"input_tokens": 10, "output_tokens": 5}

    monkeypatch.setattr(llm, "_anthropic", fake)
    out = llm.structured("propose", "c", "p", ProposalBatch)
    assert out.proposals == []
    assert llm.usage["schema_retries"] == 1
    # The second request carries the validation error back to the model.
    assert "did not validate" in seen[1][-1]["content"]
