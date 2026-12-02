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


def test_strict_schema_keeps_fields_named_title():
    schema = strict_schema(ProposalBatch)
    proposal = schema["$defs"]["FeatureProposal"]
    assert "title" in proposal["properties"]
    assert "title" in proposal["required"]
    assert set(proposal["required"]) == set(proposal["properties"])


def test_groq_backend_requires_model_and_key(monkeypatch, tmp_path):
    for var in ("TF_MODEL", "GROQ_MODEL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "k")
    with pytest.raises(LLMError, match="GROQ_MODEL is not set"):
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


class _Raw:
    def __init__(self, content, finish="stop", headers=None, usage=(10, 5)):
        from types import SimpleNamespace as NS

        self.headers = headers or {}
        self._resp = NS(
            choices=[NS(finish_reason=finish, message=NS(content=content))],
            usage=NS(prompt_tokens=usage[0], completion_tokens=usage[1]),
        )

    def parse(self):
        return self._resp


class _FakeCompletions:
    def __init__(self, replies):
        from types import SimpleNamespace as NS

        self.replies = list(replies)
        self.calls = []
        self.with_raw_response = NS(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        return reply if isinstance(reply, _Raw) else _Raw(reply)


def _groq_llm(monkeypatch, tmp_path, replies, model="llama-x", tpm="0", fallbacks=""):
    from types import SimpleNamespace as NS

    for var in ("GROQ_MODEL", "GROQ_TPM_LIMIT", "GROQ_MODEL_FALLBACKS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("TF_MODEL_FALLBACKS", fallbacks)

    monkeypatch.setenv("TF_MODEL", model)
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setenv("TF_TPM_LIMIT", tpm)
    from groq import APIStatusError

    llm = LLM(tmp_path, backend="groq")
    completions = _FakeCompletions(replies)
    llm._client = NS(chat=NS(completions=completions))
    llm._status_error = APIStatusError
    return llm, completions


def test_groq_request_and_retry_on_schema_failure(monkeypatch, tmp_path):
    llm, completions = _groq_llm(monkeypatch, tmp_path, ['{"proposals": "bad"}', '{"proposals": []}'])
    out = llm.structured("propose", "c", "p", ProposalBatch)
    assert out.proposals == []
    assert llm.usage["schema_retries"] == 1
    assert llm.usage["input_tokens"] == 20 and llm.usage["output_tokens"] == 10

    first, second = completions.calls
    assert first["model"] == "llama-x"
    fmt = first["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["schema"]["required"] == ["proposals"]
    assert "reasoning_effort" not in first
    system = first["messages"][0]
    assert system["role"] == "system" and '"proposals"' in system["content"]
    # Unlimited context: the previous answer and the error are appended.
    assert second["messages"][-2]["role"] == "assistant"
    assert "did not validate" in second["messages"][-1]["content"]


def test_groq_budget_mode_compact_retry_and_reasoning(monkeypatch, tmp_path):
    llm, completions = _groq_llm(monkeypatch, tmp_path, ['{"proposals": "bad"}', '{"proposals": []}'],
                                 model="openai/gpt-oss-120b", tpm="8000")
    assert llm.input_budget == 4400
    llm.structured("propose", "c", "the prompt", ProposalBatch)
    first, second = completions.calls
    assert first["reasoning_effort"] == "low"
    assert first["max_completion_tokens"] <= 8000
    # Budget mode: no assistant message, original prompt + short note.
    assert [m["role"] for m in second["messages"]] == ["system", "user"]
    assert second["messages"][1]["content"].startswith("the prompt")
    assert "previous answer was rejected" in second["messages"][1]["content"]


def test_groq_prompt_too_large_fails_fast(monkeypatch, tmp_path):
    llm, completions = _groq_llm(monkeypatch, tmp_path, [], tpm="8000")
    with pytest.raises(LLMError, match="does not fit"):
        llm.structured("propose", "c", "x" * 30000, ProposalBatch)
    assert completions.calls == []


def test_groq_paces_on_rate_limit_headers(monkeypatch, tmp_path):
    import time

    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    headers = {"x-ratelimit-remaining-tokens": "100", "x-ratelimit-reset-tokens": "30s"}
    llm, _ = _groq_llm(monkeypatch, tmp_path,
                       [_Raw('{"proposals": []}', headers=headers), '{"proposals": []}'],
                       tpm="8000")
    llm.structured("propose", "a", "p", ProposalBatch)
    assert sleeps == []
    llm.structured("propose", "b", "p", ProposalBatch)
    assert len(sleeps) == 1 and 25 < sleeps[0] <= 30


def test_groq_truncation_is_retried_then_fails(monkeypatch, tmp_path):
    llm, completions = _groq_llm(monkeypatch, tmp_path,
                                 [_Raw("{", finish="length")] * 3, tpm="8000")
    with pytest.raises(LLMError, match="cut off"):
        llm.structured("propose", "c", "p", ProposalBatch)
    assert len(completions.calls) == 3


def test_groq_falls_back_to_json_mode(monkeypatch, tmp_path):
    import httpx
    from groq import BadRequestError

    llm, completions = _groq_llm(monkeypatch, tmp_path, ['{"proposals": []}', '{"proposals": []}'])
    real = completions._create

    def create(**kwargs):
        if kwargs["response_format"]["type"] == "json_schema":
            req = httpx.Request("POST", "https://api.groq.com")
            raise BadRequestError("json_schema not supported", response=httpx.Response(400, request=req),
                                  body=None)
        return real(**kwargs)

    completions.with_raw_response.create = create
    llm.structured("propose", "a", "p", ProposalBatch)
    llm.structured("propose", "b", "p", ProposalBatch)
    assert [c["response_format"]["type"] for c in completions.calls] == ["json_object"] * 2


def test_parse_reset():
    from taskfactory.llm import parse_reset

    assert parse_reset("7.66s") == 7.66
    assert parse_reset("1m2.5s") == 62.5
    assert parse_reset("250ms") == 0.25
    assert parse_reset(None) == 0.0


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


def test_groq_daily_quota_message(monkeypatch, tmp_path):
    import httpx
    from groq import RateLimitError

    llm, completions = _groq_llm(monkeypatch, tmp_path, [], tpm="8000")

    def create(**kwargs):
        req = httpx.Request("POST", "https://api.groq.com")
        raise RateLimitError("Rate limit reached ... on tokens per day (TPD): Limit 200000. "
                             "Please try again in 6m31.8s.",
                             response=httpx.Response(429, request=req), body=None)

    completions.with_raw_response.create = create
    with pytest.raises(LLMError, match=r"Groq daily token quota.*retry in 6m31.8s"):
        llm.structured("propose", "c", "p", ProposalBatch)


def _daily_quota_error():
    import httpx
    from groq import RateLimitError

    req = httpx.Request("POST", "https://api.groq.com")
    return RateLimitError("Rate limit reached ... on tokens per day (TPD): Limit 200000. "
                          "Please try again in 6m31.8s.",
                          response=httpx.Response(429, request=req), body=None)


def test_groq_switches_to_fallback_models_on_daily_quota(monkeypatch, tmp_path):
    llm, completions = _groq_llm(
        monkeypatch, tmp_path, [], model="openai/gpt-oss-120b", tpm="8000",
        fallbacks="qwen/qwen3.8-27b, openai/gpt-oss-20b")
    assert llm.fallbacks == ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
    seen = []

    def create(**kwargs):
        seen.append(kwargs["model"])
        if kwargs["model"] != "openai/gpt-oss-20b":
            raise _daily_quota_error()
        return _Raw('{"proposals": []}')

    completions.with_raw_response.create = create
    llm.structured("propose", "c", "p", ProposalBatch)
    assert seen == ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
    assert llm.model == "openai/gpt-oss-20b"
    assert [(s["from"], s["to"]) for s in llm.usage["model_switches"]] == [
        ("openai/gpt-oss-120b", "qwen/qwen3.8-27b"), ("qwen/qwen3.8-27b", "openai/gpt-oss-20b")]
    record = json.loads(next((tmp_path).glob("*.json")).read_text())
    assert record["model"] == "openai/gpt-oss-20b"  # the log names the model that answered


def test_groq_fallbacks_exhausted(monkeypatch, tmp_path):
    llm, completions = _groq_llm(monkeypatch, tmp_path, [], model="a", tpm="8000",
                                 fallbacks="b")

    def create(**kwargs):
        raise _daily_quota_error()

    completions.with_raw_response.create = create
    with pytest.raises(LLMError, match="daily token quota.*TF_MODEL_FALLBACKS|daily token quota"):
        llm.structured("propose", "c", "p", ProposalBatch)
    assert llm.model == "b"


def _gemini_env(monkeypatch, **overrides):
    env = {"GEMINI_API_KEY": "g-key", "GEMINI_MODEL": "gemini-test", "GEMINI_TPM_LIMIT": "250000",
           "TF_MODEL": "openai/gpt-oss-120b", "TF_TPM_LIMIT": "8000"}
    env.update(overrides)
    for k, v in env.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


def test_gemini_config_is_independent_of_groq_settings(monkeypatch, tmp_path):
    _gemini_env(monkeypatch)
    llm = LLM(tmp_path, backend="gemini")
    assert llm.model == "gemini-test"          # not TF_MODEL (a Groq model)
    assert llm.tpm == 250000                   # not TF_TPM_LIMIT (Groq's 8000)
    assert llm.input_budget == int(250000 * 0.55)


@pytest.mark.parametrize(("overrides", "message"), [
    ({"GEMINI_MODEL": None}, "GEMINI_MODEL is not set"),
    ({"GEMINI_API_KEY": "your-gemini-api-key-here"}, "GEMINI_API_KEY is not set"),
    ({"GEMINI_TPM_LIMIT": None}, "GEMINI_TPM_LIMIT is not set"),
    ({"GEMINI_TPM_LIMIT": "lots"}, "must be an integer"),
])
def test_gemini_config_errors(monkeypatch, tmp_path, overrides, message):
    _gemini_env(monkeypatch, **overrides)
    with pytest.raises(LLMError, match=message):
        LLM(tmp_path, backend="gemini")


def test_gemini_client_uses_openai_compatible_endpoint(monkeypatch, tmp_path):
    from openai import APIStatusError, OpenAI

    _gemini_env(monkeypatch, GEMINI_TPM_LIMIT="0")
    llm = LLM(tmp_path, backend="gemini")
    assert llm.input_budget is None
    client, err = llm._make_client()
    assert isinstance(client, OpenAI) and err is APIStatusError
    assert str(client.base_url) == "https://generativelanguage.googleapis.com/v1beta/openai/"
    assert client.api_key == "g-key"


def test_gemini_any_400_on_json_schema_falls_back(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS

    import httpx
    from openai import APIStatusError, BadRequestError

    _gemini_env(monkeypatch)
    llm = LLM(tmp_path, backend="gemini")
    completions = _FakeCompletions(['{"proposals": []}'])
    real = completions._create

    def create(**kwargs):
        if kwargs["response_format"]["type"] == "json_schema":
            req = httpx.Request("POST", "https://example.test")
            raise BadRequestError("Invalid JSON payload received.",
                                  response=httpx.Response(400, request=req), body=None)
        return real(**kwargs)

    completions.with_raw_response.create = create
    llm._client, llm._status_error = NS(chat=NS(completions=completions)), APIStatusError
    llm.structured("propose", "c", "p", ProposalBatch)
    assert completions.calls[0]["response_format"] == {"type": "json_object"}
    assert "reasoning_effort" not in completions.calls[0]
    assert "gemini-test" in llm._json_schema_unsupported


def test_unknown_backend(tmp_path):
    with pytest.raises(LLMError, match="choose from groq, gemini, replay"):
        LLM(tmp_path, backend="nope")


def test_logs_never_overwrite(tmp_path):
    d = tmp_path / "fixtures" / "propose"
    d.mkdir(parents=True)
    (d / "candidates.json").write_text('{"proposals": []}')
    for _ in range(2):  # two processes reusing the same run directory
        llm = LLM(tmp_path / "log", backend="replay", replay_dir=tmp_path / "fixtures")
        llm.structured("propose", "candidates", "p", ProposalBatch)
    assert len(list((tmp_path / "log").glob("*.json"))) == 2


def test_listing_only_needs_the_key(monkeypatch, tmp_path):
    _gemini_env(monkeypatch, GEMINI_MODEL=None, GEMINI_TPM_LIMIT=None)
    llm = LLM(tmp_path, backend="gemini", listing=True)
    assert llm.model == "" and llm.input_budget is None
    _gemini_env(monkeypatch, GEMINI_API_KEY="your-gemini-api-key-here")
    with pytest.raises(LLMError, match="GEMINI_API_KEY is not set"):
        LLM(tmp_path, backend="gemini", listing=True)


def test_gemini_overload_retries_then_switches(monkeypatch, tmp_path):
    import time
    from types import SimpleNamespace as NS

    import httpx
    from openai import APIStatusError, InternalServerError

    _gemini_env(monkeypatch, GEMINI_MODEL_FALLBACKS="gemini-backup")
    monkeypatch.setenv("TF_OVERLOAD_RETRIES", "2")
    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    llm = LLM(tmp_path, backend="gemini")
    completions = _FakeCompletions(['{"proposals": []}'])
    real = completions._create
    seen = []

    def create(**kwargs):
        seen.append(kwargs["model"])
        if kwargs["model"] == "gemini-test":
            req = httpx.Request("POST", "https://example.test")
            raise InternalServerError("high demand", response=httpx.Response(503, request=req),
                                      body=None)
        return real(**kwargs)

    completions.with_raw_response.create = create
    llm._client, llm._status_error = NS(chat=NS(completions=completions)), APIStatusError
    llm.structured("propose", "c", "p", ProposalBatch)
    assert seen == ["gemini-test"] * 3 + ["gemini-backup"]
    assert sleeps == [20.0, 40.0]
    assert llm.usage["model_switches"][0]["to"] == "gemini-backup"
    assert completions.calls[0]["max_completion_tokens"] > 16384  # gemini default 65536 (capped by TPM)
