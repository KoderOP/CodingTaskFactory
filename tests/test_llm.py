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


def test_groq_backend_requires_model_and_key(monkeypatch, tmp_path):
    monkeypatch.delenv("TF_MODEL", raising=False)
    with pytest.raises(LLMError, match="TF_MODEL"):
        LLM(tmp_path, backend="groq")
    monkeypatch.setenv("TF_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        LLM(tmp_path, backend="groq")
    monkeypatch.setenv("GROQ_API_KEY", "your-groq-api-key-here")
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        LLM(tmp_path, backend="groq")


def test_groq_is_default_backend(monkeypatch, tmp_path):
    monkeypatch.delenv("TF_LLM_BACKEND", raising=False)
    monkeypatch.setenv("TF_MODEL", "m")
    monkeypatch.setenv("GROQ_API_KEY", "k")
    assert LLM(tmp_path).backend == "groq"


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


class _FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kwargs):
        from types import SimpleNamespace as NS

        self.calls.append(kwargs)
        return NS(
            choices=[NS(finish_reason="stop", message=NS(content=self.replies.pop(0)))],
            usage=NS(prompt_tokens=10, completion_tokens=5),
        )


def test_groq_request_and_retry_on_schema_failure(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS

    monkeypatch.setenv("TF_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_API_KEY", "test")
    llm = LLM(tmp_path, backend="groq")
    completions = _FakeCompletions(['{"proposals": "bad"}', '{"proposals": []}'])
    llm._client = NS(chat=NS(completions=completions))

    out = llm.structured("propose", "c", "p", ProposalBatch)
    assert out.proposals == []
    assert llm.usage["schema_retries"] == 1
    assert llm.usage["input_tokens"] == 20 and llm.usage["output_tokens"] == 10

    first, second = completions.calls
    assert first["model"] == "llama-3.3-70b-versatile"
    assert first["response_format"] == {"type": "json_object"}
    system = first["messages"][0]
    assert system["role"] == "system" and '"proposals"' in system["content"]
    # The second request carries the validation error back to the model.
    assert "did not validate" in second["messages"][-1]["content"]


def test_groq_truncation_raises(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS

    monkeypatch.setenv("TF_MODEL", "m")
    monkeypatch.setenv("GROQ_API_KEY", "k")
    llm = LLM(tmp_path, backend="groq")
    resp = NS(choices=[NS(finish_reason="length", message=NS(content="{"))],
              usage=NS(prompt_tokens=1, completion_tokens=1))
    llm._client = NS(chat=NS(completions=NS(create=lambda **kw: resp)))
    with pytest.raises(LLMError, match="truncated"):
        llm.structured("propose", "c", "p", ProposalBatch)


def test_load_dotenv(tmp_path, monkeypatch):
    from taskfactory.util import load_dotenv

    env = tmp_path / ".env"
    env.write_text(
        "# comment\n\nGROQ_API_KEY='abc'\nexport TF_MODEL=\"m1\"\nALREADY=fromfile\nBROKEN\n"
    )
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("TF_MODEL", raising=False)
    monkeypatch.setenv("ALREADY", "shell")
    assert sorted(load_dotenv(env)) == ["GROQ_API_KEY", "TF_MODEL"]
    import os

    assert os.environ["GROQ_API_KEY"] == "abc"
    assert os.environ["TF_MODEL"] == "m1"
    assert os.environ["ALREADY"] == "shell"
    assert load_dotenv(tmp_path / "missing") == []
