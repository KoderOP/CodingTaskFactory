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

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            node = {k: clean(v) for k, v in node.items() if k not in ("title", "default")}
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


class LLM:
    def __init__(self, log_dir: Path, backend: str | None = None, replay_dir: Path | None = None):
        self.backend = backend or os.environ.get("TF_LLM_BACKEND", "groq")
        self.log_dir = Path(log_dir)
        self.replay_dir = replay_dir
        self.model = os.environ.get("TF_MODEL", "")
        self.seq = 0
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0, "schema_retries": 0}
        self._client = None
        if self.backend == "groq":
            if not self.model:
                raise LLMError("TF_MODEL is not set (e.g. TF_MODEL=llama-3.3-70b-versatile in .env)")
            key = os.environ.get("GROQ_API_KEY", "")
            if not key or key == PLACEHOLDER_KEY:
                raise LLMError("GROQ_API_KEY is not set: put your key in .env (see .env.example)")
        elif self.backend == "replay":
            if replay_dir is None or not Path(replay_dir).is_dir():
                raise LLMError(f"replay directory not found: {replay_dir}")
            self.model = self.model or "replay"
        else:
            raise LLMError(f"unknown TF_LLM_BACKEND {self.backend!r}")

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
            raw, usage = self._call(stage, key, messages, schema, max_tokens, attempt)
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
        from groq import Groq

        if self._client is None:
            # The SDK retries 429/5xx/connection errors with backoff.
            self._client = Groq(max_retries=int(os.environ.get("TF_LLM_MAX_RETRIES", "5")))
        system = (
            SYSTEM_PROMPT
            + "\n\nReply with JSON only. The JSON object must validate against this JSON "
            "schema:\n" + json.dumps(strict_schema(schema), separators=(",", ":"))
        )
        resp = self._client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, *messages],
            response_format={"type": "json_object"},
            max_completion_tokens=max_tokens,
            temperature=float(os.environ.get("TF_TEMPERATURE", "0.2")),
        )
        choice = resp.choices[0]
        if choice.finish_reason == "length":
            raise LLMError("response truncated at max tokens (raise TF_MAX_TOKENS)")
        text = choice.message.content or ""
        usage = {
            "input_tokens": getattr(resp.usage, "prompt_tokens", 0) or 0,
            "output_tokens": getattr(resp.usage, "completion_tokens", 0) or 0,
        }
        self.usage["input_tokens"] += usage["input_tokens"]
        self.usage["output_tokens"] += usage["output_tokens"]
        return text, usage

    # -- helpers ----------------------------------------------------------------
    def _replay_path(self, stage: str, key: str) -> Path:
        return Path(self.replay_dir) / stage / f"{key}.json"

    def _log(self, stage: str, key: str, record: dict[str, Any]) -> None:
        self.seq += 1
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", key)
        write_json(self.log_dir / f"{self.seq:03d}_{stage}_{safe}.json", record)
