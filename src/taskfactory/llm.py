"""LLM access with schema-validated JSON output, retries and audit logging.

Backends
--------
``anthropic`` (default)
    Calls the Anthropic Messages API. Model from ``TF_MODEL``, key from
    ``ANTHROPIC_API_KEY`` (never hard-coded). The response is constrained with
    ``output_config.format`` (JSON schema) and then validated with pydantic;
    on a validation failure the error is fed back and the call retried.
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
        self.backend = backend or os.environ.get("TF_LLM_BACKEND", "anthropic")
        self.log_dir = Path(log_dir)
        self.replay_dir = replay_dir
        self.model = os.environ.get("TF_MODEL", "")
        self.seq = 0
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0, "schema_retries": 0}
        self._client = None
        if self.backend == "anthropic":
            if not self.model:
                raise LLMError("TF_MODEL is not set (e.g. export TF_MODEL=claude-opus-5-5)")
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise LLMError("ANTHROPIC_API_KEY is not set")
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
        max_tokens: int = 64000,
    ) -> T:
        """Return a validated ``schema`` instance for ``prompt``."""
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
        return self._anthropic(messages, schema, max_tokens)

    def _anthropic(self, messages, schema, max_tokens):
        import anthropic

        if self._client is None:
            self._client = anthropic.Anthropic()
        with self._client.messages.stream(
            model=self.model,
            max_tokens=max_tokens,
            system=SYSTEM_PROMPT,
            messages=messages,
            output_config={
                "effort": os.environ.get("TF_EFFORT", "high"),
                "format": {"type": "json_schema", "schema": strict_schema(schema)},
            },
        ) as stream:
            msg = stream.get_final_message()
        if msg.stop_reason == "refusal":
            raise LLMError(f"model refused the request: {getattr(msg, 'stop_details', None)}")
        if msg.stop_reason == "max_tokens":
            raise LLMError("response truncated at max_tokens")
        text = "".join(b.text for b in msg.content if b.type == "text")
        usage = {"input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens}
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
