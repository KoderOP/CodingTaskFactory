# Live-generated task (proof of the live LLM path)

`tasks/` holds the six showcase tasks. They were authored with Claude Code and
replayed through the pipeline (see `docs/TECHNICAL.md` §4). This folder holds
a task generated **end to end by a live LLM**, with no recorded fixtures, to
show that the live path works:

| | |
|---|---|
| task | [`tasks/click-gemini-byte-size-type`](tasks/click-gemini-byte-size-type) (accepted) |
| generated | 2026-12-02 by `gemini-3.5-flash` (Google Gemini, OpenAI-compatible endpoint) |
| proposal | from the live Groq propose run (`runs/20261201-groq-live-attempt/proposals.json`) |
| build | `FullBuilder` (single full-context call), passed after 1 repair loop |
| Harbor | nop **0.0**, oracle **1.0** ([`validation/click-gemini-byte-size-type/`](validation/click-gemini-byte-size-type)) |
| mutation testing | **11/12** mutants killed (91.7%; the bar is 80%) |
| LLM audit log | `runs/20261202-gemini-live/llm/` (prompts, raw responses, token usage) |

It implements the same feature as the showcase task `tasks/click-byte-size-type`
(a `ByteSize` ParamType). Placing both in `tasks/` would break our own
near-duplicate rule, so it is kept here as evidence rather than as a seventh task.

Reproduce the checks:

```bash
.venv/bin/harbor run -p live/tasks/click-gemini-byte-size-type -a nop    -k 1 -o jobs/nop    --no-delete -y
.venv/bin/harbor run -p live/tasks/click-gemini-byte-size-type -a oracle -k 1 -o jobs/oracle --no-delete -y
```

Regenerate it (needs `GEMINI_API_KEY` and `GEMINI_MODEL` in `.env`):

```bash
TF_LLM_BACKEND=gemini .venv/bin/tf build byte-size-type
.venv/bin/tf package byte-size-type --name gemini-byte-size-type
```

A second live-generated task, *group default subcommand*, was **rejected** by
the mutation gate (75% after automatic test regeneration). See
[`rejected/README.md`](rejected/README.md).
