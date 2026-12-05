"""Talking to the AI model.

Everything the pipeline asks an AI goes through the ``LLM`` class here. Pick
the provider with ``TF_LLM_BACKEND`` in .env:

- ``groq``: Groq's API. Settings: GROQ_API_KEY, TF_MODEL, TF_TPM_LIMIT
  (tokens per minute, 8000 on the free tier). If a model runs out of its daily
  quota, we move to the next one in TF_MODEL_FALLBACKS and log it.
- ``gemini``: Google Gemini through its OpenAI-compatible API. Settings:
  GEMINI_API_KEY, GEMINI_MODEL, GEMINI_TPM_LIMIT (from AI Studio; 0 = no limit).
- ``replay``: no AI at all. Answers are read from fixtures/llm/, which is how
  ``make demo`` runs without a key.

Every answer must be JSON in a fixed shape (see schemas.py). We ask the
provider to enforce that shape; if it can't, we fall back to plain JSON
mode. Either way we validate the answer ourselves and, if it's wrong, ask
again with the error message.

Keys only come from .env or the environment, never from the code. Every
request and answer is saved to runs/<run>/llm/ so you can see exactly what
the AI was asked and what it said.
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

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


# Settings for each provider. The older TF_* names only apply to Groq, so a
# Groq model name or limit can never be sent to Gemini by mistake.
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
        # Gemini's "thinking" uses up part of the answer limit, so give it room.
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
    """The JSON shape we send to the provider, cleaned up the way strict
    structured-output modes expect (every field required, no extra fields)."""
    schema = model.model_json_schema()

    def clean(node: Any, is_properties: bool = False) -> Any:
        if isinstance(node, dict):
            if is_properties:  # these keys are field names; a field may be called "title"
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
    """Get the JSON out of an AI answer, even if it's wrapped in ``` fences or text.

    We try a plain parse first, because a valid answer can contain ``` fences
    inside its text (for example a code example in a task description).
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
    """Rough token count: about one token per 3 characters (on the safe side)."""
    return len(text) // 3 + 1


def parse_reset(value: str | None) -> float:
    """Turn Groq's "wait this long" header (e.g. ``7.66s``, ``1m2.5s``) into seconds."""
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
        """With ``listing=True`` only the API key is needed. ``tf models`` uses
        this to show which models you can pick from."""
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
            self.model = "replay"  # no AI is called, so ignore model settings in .env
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
        # How many tokens per minute the account allows. Each request has to fit
        # inside that, so we size our prompts from it (see input_budget).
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

    # --- Request size limits ---
    @property
    def input_budget(self) -> int | None:
        """How big one request may be, or None if there's no limit. When there is
        a limit, the build step switches to several smaller requests."""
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

    # --- Asking the AI ---
    def structured(
        self,
        stage: str,
        key: str,
        prompt: str,
        schema: type[T],
        max_retries: int = 3,
        max_tokens: int | None = None,
    ) -> T:
        """Ask the AI and return its answer, checked against ``schema``."""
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
                    # Small size limit: resend the question with a short note about
                    # what was wrong, instead of the whole previous answer.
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

    # --- Providers ---
    def _call(self, stage, key, messages, schema, max_tokens, attempt):
        self.usage["calls"] += 1
        if self.backend == "replay":
            path = self._replay_path(stage, key)
            if not path.exists():
                raise LLMError(f"no recorded response for {stage}/{key} at {path}")
            return path.read_text(encoding="utf-8"), {"input_tokens": 0, "output_tokens": 0}
        return self._chat(messages, schema, max_tokens)

    def _make_client(self):
        retries = int(os.environ.get("TF_LLM_MAX_RETRIES", "5"))  # quick retries on busy/rate-limit errors
        if self.backend == "groq":
            from groq import APIStatusError, Groq

            return Groq(max_retries=retries), APIStatusError
        from openai import APIStatusError, OpenAI

        return (OpenAI(api_key=os.environ[self.cfg["key_env"]],
                       base_url=os.environ.get("GEMINI_BASE_URL", GEMINI_BASE_URL),
                       max_retries=retries), APIStatusError)

    def _switch_model(self, reason: str) -> bool:
        """Switch to the next backup model (after a quota or overload error)."""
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
        """Send one request to Groq or Gemini and return the answer text."""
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
            # Whatever the question doesn't use is left for the answer.
            max_tokens = max(1024, min(max_tokens, self.tpm - est - 200))
            # If the provider said we're close to the limit, wait before sending.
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
            # Ask the provider to enforce our JSON shape. If a model can't do that,
            # use plain JSON mode; we check the shape ourselves either way.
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
                    # The model is overloaded: wait a bit, then try a backup model.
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
        """List the models this API key can use."""
        if self._client is None:
            self._client, self._status_error = self._make_client()
        return sorted(m.id.removeprefix("models/") for m in self._client.models.list().data)

    # --- Helpers ---
    def _replay_path(self, stage: str, key: str) -> Path:
        return Path(self.replay_dir) / stage / f"{key}.json"

    def _log(self, stage: str, key: str, record: dict[str, Any]) -> None:
        self.seq += 1
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", key)
        path = self.log_dir / f"{self.seq:03d}_{stage}_{safe}.json"
        n = 2
        while path.exists():  # never overwrite an earlier log, even if a run name is reused
            path = self.log_dir / f"{self.seq:03d}_{stage}_{safe}.{n}.json"
            n += 1
        write_json(path, record)
