# Rejected by the mutation gate (live-generated)

`tasks/click-gemini-group-default-subcommand` was generated end to end on
2026-12-02 by **Google Gemini** (`gemini-3.5-flash`, OpenAI-compatible
endpoint) from a live Groq proposal (`runs/20261201-groq-live-attempt/`).
The pipeline **rejected** it, and it is kept here as an example of the
quality gate working without human review.

| check | result |
|---|---|
| build (`FullBuilder`) | passed after 1 repair loop |
| Harbor nop / oracle | **0.0 / 1.0** (`validation/click-gemini-group-default-subcommand/`) |
| mutation testing | 8/12 (66.7%) |
| automatic test regeneration | attempt 1: Gemini's new tests failed verification and were discarded; attempt 2: **9/12 (75%)** |
| verdict | **rejected**: below the 80% bar |

Why the tests are too weak. These surviving deliberate breakages still pass
every test:

| mutant | change | what no test checks |
|---|---|---|
| M06 off_by_one | `rest[:1], rest[1:]` -> `rest[:2], rest[2:]` | an explicit subcommand followed by extra arguments |
| M03 drop_not | `if not rest and self.default_command is not None` loses its `not` | that the default only applies when no subcommand is given |
| M09 drop_branch | the guarding `if` body is replaced by `pass` | that a group without a default keeps click's existing behaviour |

An agent could pass this task with a solution that breaks those cases, so the
task is not fit for evaluation.

Logs: `runs/20261202-live-demo/` (prompts, responses and token usage for the
build and both regeneration attempts).

To retry with stronger tests (needs a Gemini key in `.env`), copy the task
back into `tasks/` and run:

```bash
TF_LLM_BACKEND=gemini .venv/bin/tf improve-tests click-gemini-group-default-subcommand --build-id group-default-subcommand
```
