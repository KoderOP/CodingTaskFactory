"""LLM access with schema-validated JSON output, retries and audit logging.

Backends
--------
``groq`` (default)
    Calls the Groq chat completions API through the official ``groq`` SDK.
    Model from ``TF_MODEL``, key from ``GROQ_API_KEY`` (never hard-coded; put
    it in ``.env`` at the repository root, see ``.env.example``). The request
    uses JSON mode (``response_format={"type": "json_object"}``) and carries
    the target JSON schema in the prompt; the reply is then validated with
    pydantic, and on a validation failure the error is fed back and the call
    retried.
``replay``
    Reads recorded responses from ``fixtures/llm/<stage>/<key>.json``. Used for
    reproducing the committed tasks without network/API access and in CI. The
    recorded JSON goes through exactly the same pydantic validation.

Every exchange (prompt, raw response, validation errors, token usage) is
written to ``runs/<ts>/llm/NNN_<stage>_<key>.json``.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from .util import log, now_iso, write_json

T = TypeVar("T", bound=BaseModel)

PLACEHOLDER_KEY = "your-groq-api-key-here"

SYSTEM_PROMPT = (
    "You are a senior Python engineer generating evaluation tasks for AI coding agents "
    "from the pallets/click code base. Answer with a single JSON object that matches the "
    "requested schema exactly. Never invent file paths, names or test IDs: everything you "
    "reference is checked by code."
)


class LLMError(RuntimeError):
    pass


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema for structured outputs: no titles/defaults, closed objects."""
    schema = model.model_json_schema()

    def clean(node: Any, is_properties: bool = False) -> Any:
        if isinstance(node, dict):
            if is_properties:  # keys are field names (a field may be called "title")
                return {k: clean(v) for k, v in node.items()}
            node = {
                k: clean(v, is_properties=(k in ("properties", "$defs")))
                for k, v in node.items()
                if k not in ("title", "default")
            }
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            return node
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    return clean(schema)


def extract_json(text: str) -> Any:
    """Parse JSON from a model reply, tolerating code fences or prose around it.

    A direct parse is tried first: a valid JSON document may itself contain
    Markdown code fences inside its strings (e.g. examples in instruction_md).
    """
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    if text.startswith("```"):
        inner = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        try:
            return json.loads(inner)
        except json.JSONDecodeError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise json.JSONDecodeError("no JSON object found", text, 0)
    return json.loads(text[start : end + 1])


def estimate_tokens(text: str) -> int:
    """Conservative token estimate (code tokenizes at roughly 3.5-4 chars/token)."""
    return len(text) // 3 + 1


def parse_reset(value: str | None) -> float:
    """Parse Groq's ``x-ratelimit-reset-tokens`` (e.g. ``7.66s``, ``1m2.5s``, ``250ms``)."""
    if not value:
        return 0.0
    total = 0.0
    for num, unit in re.findall(r"([0-9.]+)(ms|h|m|s)", value):
        total += float(num) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
    return total


class _Truncated(Exception):
    pass


class LLM:
    def __init__(self, log_dir: Path, backend: str | None = None, replay_dir: Path | None = None):
        self.backend = backend or os.environ.get("TF_LLM_BACKEND", "groq")
        self.log_dir = Path(log_dir)
        self.replay_dir = replay_dir
        self.model = os.environ.get("TF_MODEL", "")
        self.seq = 0
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0, "schema_retries": 0}
        self._client = None
        # Tokens-per-minute limit of the account/model. Every request must fit
        # inside it, so prompts are sized from it (see ``input_budget``).
        self.tpm = int(os.environ.get("TF_TPM_LIMIT", "8000"))
        self._remaining: int | None = None
        self._json_schema_unsupported = False
        self._reset_at = 0.0
        if self.backend == "groq":
            if not self.model:
                raise LLMError("TF_MODEL is not set (e.g. TF_MODEL=openai/gpt-oss-120b in .env)")
            key = os.environ.get("GROQ_API_KEY", "")
            if not key or key == PLACEHOLDER_KEY:
                raise LLMError("GROQ_API_KEY is not set: put your key in .env (see .env.example)")
        elif self.backend == "replay":
            if replay_dir is None or not Path(replay_dir).is_dir():
                raise LLMError(f"replay directory not found: {replay_dir}")
            self.model = "replay"  # no model is called; ignore TF_MODEL from .env
        else:
            raise LLMError(f"unknown TF_LLM_BACKEND {self.backend!r}")

    # -- budgets ----------------------------------------------------------------
    @property
    def input_budget(self) -> int | None:
        """Max prompt tokens per request, or ``None`` when unlimited (replay, or
        ``TF_TPM_LIMIT=0``). Stages use it to choose compact, staged prompts."""
        if self.backend == "replay" or self.tpm <= 0:
            return None
        return int(self.tpm * float(os.environ.get("TF_INPUT_SHARE", "0.55")))

    def overhead_tokens(self, schema: type[BaseModel]) -> int:
        return estimate_tokens(self._system(schema)) + 50

    def _system(self, schema: type[BaseModel]) -> str:
        return (
            SYSTEM_PROMPT
            + "\n\nReply with JSON only. The JSON object must validate against this JSON "
            "schema:\n" + json.dumps(strict_schema(schema), separators=(",", ":"))
        )

    # -- public -----------------------------------------------------------------
    def structured(
        self,
        stage: str,
        key: str,
        prompt: str,
        schema: type[T],
        max_retries: int = 3,
        max_tokens: int | None = None,
    ) -> T:
        """Return a validated ``schema`` instance for ``prompt``."""
        max_tokens = max_tokens or int(os.environ.get("TF_MAX_TOKENS", "16384"))
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        last_error = ""
        for attempt in range(1, max_retries + 1):
            truncated = False
            try:
                raw, usage = self._call(stage, key, messages, schema, max_tokens, attempt)
            except _Truncated as t:
                raw, usage, truncated = str(t), {}, True
            record = {
                "stage": stage,
                "key": key,
                "attempt": attempt,
                "backend": self.backend,
                "model": self.model,
                "time": now_iso(),
                "prompt": messages[-1]["content"],
                "response": raw,
                "usage": usage,
            }
            try:
                if truncated:
                    raise ValueError("The reply was cut off at the output token limit. "
                                     "Produce a shorter, complete answer.")
                value = schema.model_validate(extract_json(raw))
            except (ValidationError, json.JSONDecodeError, ValueError) as e:
                last_error = str(e)
                record["validation_error"] = last_error
                self._log(stage, key, record)
                self.usage["schema_retries"] += 1
                log.warning("LLM %s/%s schema failure (attempt %d): %s", stage, key, attempt,
                            last_error.splitlines()[0])
                if self.backend == "replay":
                    break
                if self.input_budget is not None:
                    # Tight budget: resend the original prompt with a short note
                    # instead of the whole previous answer.
                    messages = [{"role": "user", "content": (
                        prompt + "\n\nNOTE: a previous answer was rejected: "
                        + last_error[:600] + "\nReturn a corrected JSON object only."
                    )}]
                else:
                    messages = messages + [
                        {"role": "assistant", "content": raw},
                        {"role": "user", "content": (
                            "That reply did not validate against the schema:\n"
                            f"{last_error}\nReturn the corrected JSON object only."
                        )},
                    ]
                continue
            self._log(stage, key, record)
            return value
        raise LLMError(f"{stage}/{key}: no schema-valid response: {last_error}")

    def has_replay(self, stage: str, key: str) -> bool:
        return self.backend != "replay" or self._replay_path(stage, key).exists()

    # -- backends -----------------------------------------------------------------
    def _call(self, stage, key, messages, schema, max_tokens, attempt):
        self.usage["calls"] += 1
        if self.backend == "replay":
            path = self._replay_path(stage, key)
            if not path.exists():
                raise LLMError(f"no recorded response for {stage}/{key} at {path}")
            return path.read_text(encoding="utf-8"), {"input_tokens": 0, "output_tokens": 0}
        return self._groq(messages, schema, max_tokens)

    def _groq(self, messages, schema, max_tokens):
        import time

        from groq import APIStatusError, Groq

        if self._client is None:
            # The SDK retries 429/5xx/connection errors with backoff.
            self._client = Groq(max_retries=int(os.environ.get("TF_LLM_MAX_RETRIES", "5")))
        system = self._system(schema)
        est = estimate_tokens(system) + sum(estimate_tokens(m["content"]) for m in messages)
        if self.tpm > 0:
            if est > self.tpm * 0.9:
                raise LLMError(
                    f"prompt of ~{est} tokens does not fit the {self.tpm} tokens/minute limit "
                    "(TF_TPM_LIMIT); raise the limit on a higher Groq tier"
                )
            # Leave the rest of the per-minute window for the answer.
            max_tokens = max(1024, min(max_tokens, self.tpm - est - 200))
            # Pace: wait for the window to refill if the last response said so.
            if self._remaining is not None and self._remaining < est + max_tokens // 2:
                wait = max(0.0, self._reset_at - time.monotonic())
                if wait > 0:
                    log.info("rate limit pacing: waiting %.1fs for the token window", wait)
                    time.sleep(wait)
        kwargs: dict[str, Any] = {}
        effort = os.environ.get("TF_REASONING_EFFORT", "low" if "gpt-oss" in self.model else "")
        if effort:
            kwargs["reasoning_effort"] = effort
        # Strict structured outputs make the server enforce the schema; models
        # without support fall back to plain JSON mode (pydantic still validates).
        mode = os.environ.get("TF_JSON_MODE", "schema")
        if self._json_schema_unsupported:
            mode = "object"
        response_format: dict[str, Any] = {"type": "json_object"}
        if mode == "schema":
            response_format = {"type": "json_schema", "json_schema": {
                "name": schema.__name__, "strict": True, "schema": strict_schema(schema)}}

        def send(fmt: dict[str, Any]):
            return self._client.chat.completions.with_raw_response.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, *messages],
                response_format=fmt,
                max_completion_tokens=max_tokens,
                temperature=float(os.environ.get("TF_TEMPERATURE", "0.2")),
                **kwargs,
            )

        try:
            try:
                raw_resp = send(response_format)
            except APIStatusError as e:
                if e.status_code == 400 and response_format["type"] == "json_schema" and (
                    "json_schema" in str(e) or "response_format" in str(e)
                ):
                    log.warning("model rejected strict json_schema output; using JSON mode: %s",
                                str(e)[:200])
                    self._json_schema_unsupported = True
                    raw_resp = send({"type": "json_object"})
                else:
                    raise
        except APIStatusError as e:
            if e.status_code == 413:
                raise LLMError(f"request too large for the Groq tokens/minute limit: {e}") from e
            if e.status_code == 429 and "per day" in str(e):
                wait = re.search(r"try again in ([0-9hms.]+)", str(e))
                raise LLMError(
                    "Groq daily token quota (tokens per day) for this model is used up; "
                    f"retry in {wait.group(1) if wait else 'a while'}, switch TF_MODEL, or "
                    "upgrade the Groq tier"
                ) from e
            raise
        headers = raw_resp.headers
        resp = raw_resp.parse()
        try:
            self._remaining = int(headers.get("x-ratelimit-remaining-tokens"))
            self._reset_at = time.monotonic() + parse_reset(headers.get("x-ratelimit-reset-tokens"))
        except (TypeError, ValueError):
            self._remaining = None
        usage = {
            "input_tokens": getattr(resp.usage, "prompt_tokens", 0) or 0,
            "output_tokens": getattr(resp.usage, "completion_tokens", 0) or 0,
        }
        self.usage["input_tokens"] += usage["input_tokens"]
        self.usage["output_tokens"] += usage["output_tokens"]
        choice = resp.choices[0]
        if choice.finish_reason == "length":
            raise _Truncated(choice.message.content or "")
        return choice.message.content or "", usage

    # -- helpers ----------------------------------------------------------------
    def _replay_path(self, stage: str, key: str) -> Path:
        return Path(self.replay_dir) / stage / f"{key}.json"

    def _log(self, stage: str, key: str, record: dict[str, Any]) -> None:
        self.seq += 1
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", key)
        path = self.log_dir / f"{self.seq:03d}_{stage}_{safe}.json"
        n = 2
        while path.exists():  # a reused run id must never overwrite audit logs
            path = self.log_dir / f"{self.seq:03d}_{stage}_{safe}.{n}.json"
            n += 1
        write_json(path, record)
