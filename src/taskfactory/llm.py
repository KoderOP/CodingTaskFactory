"""LLM access with schema-validated JSON output, retries and audit logging.

Backends (``TF_LLM_BACKEND``)
------------------------------
``groq`` (default)
    Groq chat completions via the official ``groq`` SDK. Key ``GROQ_API_KEY``,
    model ``GROQ_MODEL`` (or ``TF_MODEL``), per-minute limit ``GROQ_TPM_LIMIT``
    (or ``TF_TPM_LIMIT``, default 8000). On a daily-quota 429 the next model of
    ``TF_MODEL_FALLBACKS`` is used and the switch is logged.
``gemini``
    Google Gemini through its OpenAI-compatible endpoint (``openai`` SDK,
    ``base_url`` = ``GEMINI_BASE_URL``). Key ``GEMINI_API_KEY``, model
    ``GEMINI_MODEL``, per-minute limit ``GEMINI_TPM_LIMIT`` (from AI Studio;
    ``0`` = unlimited), optional ``GEMINI_MODEL_FALLBACKS``.
``replay``
    Recorded responses from ``fixtures/llm/<stage>/<key>.json`` (no network).

Live backends request strict structured output (``json_schema`` with
``strict: true``) and fall back to JSON mode if a model rejects it; the JSON
schema is also in the system prompt, and every reply is validated with
pydantic (schema failures are retried with the error fed back). Keys are read
from the environment or the gitignored ``.env``; they are never hard-coded.

Every exchange (prompt, raw response, validation errors, token usage, model)
is written to ``runs/<ts>/llm/NNN_<stage>_<key>.json``.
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
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


# Per-backend settings. ``legacy`` env names (TF_*) are honoured for groq only,
# so a Groq model or limit in .env is never sent to Gemini by accident.
BACKENDS: dict[str, dict[str, Any]] = {
    "groq": {
        "label": "Groq", "key_env": "GROQ_API_KEY", "placeholder": "your-groq-api-key-here",
        "model_env": "GROQ_MODEL", "tpm_env": "GROQ_TPM_LIMIT", "default_tpm": 8000,
        "fallbacks_env": "GROQ_MODEL_FALLBACKS", "legacy": True, "max_tokens": 16384,
        "example_model": "openai/gpt-oss-120b",
    },
    "gemini": {
        "label": "Gemini", "key_env": "GEMINI_API_KEY", "placeholder": "your-gemini-api-key-here",
        "model_env": "GEMINI_MODEL", "tpm_env": "GEMINI_TPM_LIMIT", "default_tpm": None,
        "fallbacks_env": "GEMINI_MODEL_FALLBACKS", "legacy": False,
        # Thinking tokens count against the output budget; Gemini allows 64K.
        "max_tokens": 65536,
        "example_model": "a model id from `tf models`",
    },
}


def _daily_quota(message: str) -> bool:
    return re.search(r"per ?day|PerDay|daily", message, re.I) is not None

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
    def __init__(self, log_dir: Path, backend: str | None = None, replay_dir: Path | None = None,
                 listing: bool = False):
        """``listing=True`` only needs the API key (used by ``tf models`` to help
        choose the model and limit settings)."""
        self.backend = backend or os.environ.get("TF_LLM_BACKEND", "groq")
        self.log_dir = Path(log_dir)
        self.replay_dir = replay_dir
        self.seq = 0
        self.usage: dict[str, Any] = {"input_tokens": 0, "output_tokens": 0, "calls": 0,
                                      "schema_retries": 0, "model_switches": []}
        self._client = None
        self._remaining: int | None = None
        self._reset_at = 0.0
        self._json_schema_unsupported: set[str] = set()
        self.fallbacks: list[str] = []
        if self.backend == "replay":
            if replay_dir is None or not Path(replay_dir).is_dir():
                raise LLMError(f"replay directory not found: {replay_dir}")
            self.model = "replay"  # no model is called; ignore model settings from .env
            self.tpm = 0
            return
        if self.backend not in BACKENDS:
            raise LLMError(f"unknown TF_LLM_BACKEND {self.backend!r} "
                           f"(choose from {', '.join([*BACKENDS, 'replay'])})")
        cfg = self.cfg = BACKENDS[self.backend]

        def setting(name: str, legacy: str) -> str:
            value = os.environ.get(cfg[name], "")
            if not value and cfg["legacy"]:
                value = os.environ.get(legacy, "")
            return value.strip()

        self.model = setting("model_env", "TF_MODEL")
        key = os.environ.get(cfg["key_env"], "")
        if not key or key == cfg["placeholder"]:
            raise LLMError(f"{cfg['key_env']} is not set: put your key in .env "
                           "(see .env.example)")
        if listing:
            self.tpm = 0
            return
        if not self.model:
            raise LLMError(f"{cfg['model_env']} is not set (e.g. {cfg['model_env']}="
                           f"{cfg['example_model']} in .env)")
        # Tokens-per-minute limit of the account/model. Every request must fit
        # inside it, so prompts are sized from it (see ``input_budget``).
        tpm = setting("tpm_env", "TF_TPM_LIMIT")
        if not tpm:
            if cfg["default_tpm"] is None:
                raise LLMError(f"{cfg['tpm_env']} is not set: use your per-minute token limit "
                               "from the provider console (0 = no limit)")
            tpm = str(cfg["default_tpm"])
        try:
            self.tpm = int(tpm)
        except ValueError:
            raise LLMError(f"{cfg['tpm_env']} must be an integer, got {tpm!r}") from None
        fallbacks = setting("fallbacks_env", "TF_MODEL_FALLBACKS")
        self.fallbacks = [m.strip() for m in fallbacks.split(",")
                          if m.strip() and m.strip() != self.model]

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
        default_max = getattr(self, "cfg", {}).get("max_tokens", 16384)
        max_tokens = max_tokens or int(
            os.environ.get(f"{self.backend.upper()}_MAX_TOKENS")
            or os.environ.get("TF_MAX_TOKENS") or default_max)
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
        return self._chat(messages, schema, max_tokens)

    def _make_client(self):
        retries = int(os.environ.get("TF_LLM_MAX_RETRIES", "5"))  # SDK retries 429/5xx
        if self.backend == "groq":
            from groq import APIStatusError, Groq

            return Groq(max_retries=retries), APIStatusError
        from openai import APIStatusError, OpenAI

        return (OpenAI(api_key=os.environ[self.cfg["key_env"]],
                       base_url=os.environ.get("GEMINI_BASE_URL", GEMINI_BASE_URL),
                       max_retries=retries), APIStatusError)

    def _switch_model(self, reason: str) -> bool:
        """Move to the next fallback model after a daily-quota error."""
        if not self.fallbacks:
            return False
        old, self.model = self.model, self.fallbacks.pop(0)
        self._remaining = None
        self.usage["model_switches"].append({"time": now_iso(), "from": old, "to": self.model,
                                             "reason": reason[:300]})
        log.warning("%s unavailable (%s); switching to fallback model %s", old,
                    reason.split(":")[0][:60], self.model)
        return True

    def _chat(self, messages, schema, max_tokens):
        """One chat-completions request (Groq or Gemini's OpenAI-compatible API)."""
        import time

        if self._client is None:
            self._client, self._status_error = self._make_client()
        api_error = self._status_error
        label = self.cfg["label"]
        system = self._system(schema)
        est = estimate_tokens(system) + sum(estimate_tokens(m["content"]) for m in messages)
        if self.tpm > 0:
            if est > self.tpm * 0.9:
                raise LLMError(
                    f"prompt of ~{est} tokens does not fit the {self.tpm} tokens/minute limit "
                    f"({self.cfg['tpm_env']}); raise the limit on a higher {label} tier"
                )
            # Leave the rest of the per-minute window for the answer.
            max_tokens = max(1024, min(max_tokens, self.tpm - est - 200))
            # Pace: wait for the window to refill if the last response said so.
            if self._remaining is not None and self._remaining < est + max_tokens // 2:
                wait = max(0.0, self._reset_at - time.monotonic())
                if wait > 0:
                    log.info("rate limit pacing: waiting %.1fs for the token window", wait)
                    time.sleep(wait)

        def send(fmt: dict[str, Any]):
            kwargs: dict[str, Any] = {}
            effort = os.environ.get("TF_REASONING_EFFORT",
                                    "low" if "gpt-oss" in self.model else "")
            if effort:
                kwargs["reasoning_effort"] = effort
            return self._client.chat.completions.with_raw_response.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, *messages],
                response_format=fmt,
                max_completion_tokens=max_tokens,
                temperature=float(os.environ.get("TF_TEMPERATURE", "0.2")),
                **kwargs,
            )

        overloaded = 0
        while True:
            # Strict structured outputs make the server enforce the schema; models
            # without support fall back to plain JSON mode (pydantic still validates).
            fmt: dict[str, Any] = {"type": "json_object"}
            if (os.environ.get("TF_JSON_MODE", "schema") == "schema"
                    and self.model not in self._json_schema_unsupported):
                fmt = {"type": "json_schema", "json_schema": {
                    "name": schema.__name__, "strict": True, "schema": strict_schema(schema)}}
            try:
                try:
                    raw_resp = send(fmt)
                except api_error as e:
                    if e.status_code == 400 and fmt["type"] == "json_schema":
                        log.warning("%s rejected strict json_schema output; using JSON mode: %s",
                                    self.model, str(e)[:200])
                        self._json_schema_unsupported.add(self.model)
                        raw_resp = send({"type": "json_object"})
                    else:
                        raise
                break
            except api_error as e:
                if e.status_code == 413:
                    raise LLMError(
                        f"request too large for the {label} tokens/minute limit: {e}") from e
                if e.status_code == 503:
                    # "Model overloaded": wait patiently, then try a fallback model.
                    overloaded += 1
                    if overloaded <= int(os.environ.get("TF_OVERLOAD_RETRIES", "3")):
                        wait = 20.0 * overloaded
                        log.warning("%s is overloaded (503); retrying in %.0fs", self.model, wait)
                        time.sleep(wait)
                        continue
                    if self._switch_model(f"503 overloaded: {e}"):
                        overloaded = 0
                        continue
                    raise LLMError(f"{label} model {self.model} stayed overloaded (503); try "
                                   "again later or set a fallback model") from e
                if e.status_code == 429 and _daily_quota(str(e)):
                    if self._switch_model(str(e)):
                        continue
                    wait = re.search(r"try again in ([0-9hms.]+)", str(e))
                    raise LLMError(
                        f"{label} daily token quota (tokens per day) for this model is used up; "
                        f"retry in {wait.group(1) if wait else 'a while'}, add fallback models "
                        f"({self.cfg['fallbacks_env']}), or upgrade the {label} tier"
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

    def list_models(self) -> list[str]:
        """Model ids the configured key can use (for choosing GEMINI_MODEL etc.)."""
        if self._client is None:
            self._client, self._status_error = self._make_client()
        return sorted(m.id.removeprefix("models/") for m in self._client.models.list().data)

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
