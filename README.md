# tracii-task-factory

**A pipeline that writes coding tasks for AI agents and proves every task is fair.**

Built for the **Innodata AI Hackathon, Track 1: Coding Task Factory**, by team **Mind Over Model**.

---

## What it does, in one minute

To test how good an AI coding agent is, you need tasks: "here's a real codebase, add this
feature." A good task needs a clear description, a correct reference solution, and tests that
pass only when the feature really works.

Writing those by hand is slow. This project automates it.

It takes **[pallets/click](https://github.com/pallets/click)** (Python's popular command-line
library), frozen at a real release, and:

1. **Reads the code** and builds a map of its public API.
2. **Asks an AI to suggest new features** that click doesn't have yet.
3. **Throws out bad ideas**: features that already exist upstream, or ones too similar to each other.
4. **Has the AI write** the task description, a reference solution and new tests.
5. **Checks all of it in Docker.** The tests must *fail* on plain click and *pass* once the
   solution is applied. If not, the AI gets up to 4 tries to fix it.
6. **Packages each task** in the official [Harbor](https://pypi.org/project/harbor/) 0.25 format.
7. **Runs Harbor's two official checks:** untouched code scores **0.0** and the reference solution scores **1.0**.
8. **Breaks the solution on purpose** (mutation testing) to prove the tests catch broken code.

The output is a set of ready-to-use tasks, each with logs that prove it works.

---

## Results at a glance

| | |
|---|---|
| Base repository | click **8.5.1** (latest stable release) |
| Base commit | `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` |
| click's own tests at that commit | **2,434 passed** in Docker |
| Validated tasks | **6** |
| Harbor nop check (code untouched) | **0.0** on every task ✅ |
| Harbor oracle check (reference solution) | **1.0** on every task ✅ |
| Mutation testing | each task's tests catch **all 12** deliberate breakages |
| Ideas rejected automatically | 2 already upstream, 2 near-duplicates |
| Pipeline unit tests | 72 passing |

---

## The six tasks

| Task | Area of click | What the AI agent has to build |
|---|---|---|
| [`click-byte-size-type`](tasks/click-byte-size-type) | Parameter types | `click.ByteSize`: turn `10K`, `1.5MiB` or `2 GB` into bytes, with limits and exact error messages |
| [`click-option-conflicts-requires`](tasks/click-option-conflicts-requires) | Option rules | `conflicts_with=` and `requires=` on options: "you can't use `--a` with `--b`" |
| [`click-option-help-groups`](tasks/click-option-help-groups) | Help output | `help_group=`: show options under custom headings in `--help` |
| [`click-command-aliases`](tasks/click-command-aliases) | Command groups | `aliases=`: let `rm` also run as `remove`, show it in help, catch clashes |
| [`click-envvar-file-source`](tasks/click-envvar-file-source) | Value sources | `envvar_file=`: read a secret from the file named in `*_FILE` (the Docker secrets convention) |
| [`click-complete-deprecated`](tasks/click-complete-deprecated) | Shell completion | *Behaviour change:* hide deprecated commands and options from tab-completion |

Each task touches a different part of click and asks for different behaviour, so the six are
genuinely different tasks, not reworded copies of one.

---

## Quick start

### You'll need

- **Docker**, running (`docker info` should work)
- **Python 3.12+** (Harbor 0.25 requires it)
- **git**
- Internet access for setup only. Tasks run with no network.
- *Optional:* the `gh` CLI (used for the upstream novelty search; falls back to GitHub's public API)

> Works on Linux and macOS. On Windows, use WSL2.

### Run the demo (no API key needed)

```bash
make setup   # creates a venv, installs Harbor 0.25, clones click 8.5.1,
             # builds the base Docker image and confirms click's tests are green
make demo    # runs the whole pipeline end to end and rebuilds the six tasks
```

The demo takes about **15–20 minutes** on 2 CPUs, mostly spent building Docker containers.
When it finishes, open the report:

```bash
cat runs/*/report.md
```

### Generate new tasks with a live AI model (Groq or Gemini)

All settings live in the **`.env` file at the repository root**. Create it from the template
with `cp .env.example .env` if it's missing. `.env` is gitignored, so keys are never committed,
and variables exported in your shell override it. Choose the backend with `TF_LLM_BACKEND`.

**Groq** (key: <https://console.groq.com/keys>)

```bash
GROQ_API_KEY=your-groq-api-key-here                      # <- your key
TF_MODEL=openai/gpt-oss-120b                             # a model id your key can use
TF_TPM_LIMIT=8000                                        # free tier: 8000 tokens/minute
TF_MODEL_FALLBACKS=qwen/qwen3.8-27b,openai/gpt-oss-20b   # used on daily-quota errors
```

**Gemini** (key: <https://aistudio.google.com/apikey>), via Gemini's OpenAI-compatible endpoint:

```bash
GEMINI_API_KEY=your-gemini-api-key-here    # <- your key
GEMINI_MODEL=...                           # pick one from: TF_LLM_BACKEND=gemini .venv/bin/tf models
GEMINI_TPM_LIMIT=...                       # your per-minute token limit from AI Studio (0 = none)
```

Then run:

```bash
TF_LLM_BACKEND=gemini make generate    # or groq; proposes 10 ideas, builds and validates 6 tasks
.venv/bin/tf models                    # list the models your key can use
```

**How the limits are used.** Each request gets at most 55% of the per-minute limit, leaving
the rest for the answer. A build uses the single-call, full-context path (whole source
files, about 45K tokens) whenever that fits. Otherwise it uses small staged calls on verbatim
code excerpts. Groq's free tier (8,000 tokens/minute, 200,000 tokens/day per model)
therefore always takes the staged path. On a daily-quota error the next model in
`TF_MODEL_FALLBACKS` takes over, and the switch is logged in the run report. A typical Gemini
AI Studio limit is large enough for the full-context path.

See [docs/TECHNICAL.md](docs/TECHNICAL.md) §6b for the live-run results.

### Run it all inside a container

```bash
make docker-demo
```

---

## Check any task yourself

You don't need our pipeline to verify a task. Harbor alone is enough:

```bash
# Code untouched: the new feature tests should fail, so the expected reward is 0.0
harbor run -p tasks/click-byte-size-type -a nop    -k 1 -o jobs/nop    --no-delete -y

# Reference solution applied: everything should pass, so the expected reward is 1.0
harbor run -p tasks/click-byte-size-type -a oracle -k 1 -o jobs/oracle --no-delete -y
```

Or use the pipeline, which saves every log to `validation/<task>/`:

```bash
.venv/bin/tf validate --all      # nop + oracle for every task
.venv/bin/tf mutate --all        # mutation testing
```

### How the score works

| Situation | Reward |
|---|---|
| Any of click's existing tests breaks | **0.0** |
| All new feature tests pass | **1.0** |
| Some new feature tests pass | the share that pass (for example 3 of 4 gives 0.75) |
| The environment crashed | `null` |

---

## What's inside each task

```
tasks/click-byte-size-type/
├── instruction.md          # the only file the AI agent sees: what to build
├── task.toml               # metadata: repo, base_commit, licence, difficulty
├── environment/
│   └── Dockerfile          # click 8.5.1 at the pinned commit, ready to work on
├── solution/               # the reference implementation (a patch) + apply script
└── tests/
    ├── fail_to_pass.json   # new tests: fail before the feature, pass after
    ├── pass_to_pass.json   # click's existing tests: must keep passing
    └── ...                 # the test files and the runner that computes the reward
```

**Fairness built in:** the tests run in a **fresh, separate container** that receives only the
agent's source code. The agent can't see or edit the tests it's graded on, and the network is
cut off while tests run.

---

## The pipeline, stage by stage

Each stage is its own command, so you can rerun any step on its own:

| Command | What happens |
|---|---|
| `tf prepare` | Clone click, check out 8.5.1, build the base image, run click's tests (they must be green) |
| `tf mine` | Read click's code and save an API map for the AI (`.cache/state/repo_map.json`) |
| `tf propose --count N` | AI suggests features; code checks they're new upstream and not duplicates |
| `tf build <id>` | AI writes the instruction, solution and tests; verified in Docker, with up to 4 repair loops. The proposal comes from the run that created it (`--from-run` to choose) |
| `tf package <id>` | Write the Harbor task folder and run `harbor lint` |
| `tf validate <id\|--all>` | Run Harbor's nop and oracle checks and save the logs |
| `tf mutate <id\|--all>` | Break the solution on purpose; tests must catch at least 80% of the breakages |
| `tf improve-tests <task>` | Below 80%: send the surviving breakages to the AI for stronger tests, then re-verify, re-run Harbor and mutation testing |
| `tf run --count N` | All of the above, plus a final `report.md` and `report.json` |

### Guardrails

- **AI output is never trusted blindly.** Every response must match a strict JSON schema, and
  every file path or test name the AI mentions is checked by code before it's used.
- **No reinventing existing features.** Each idea is searched against click's git history and
  GitHub pull requests.
- **No near-duplicates.** Ideas are compared by feature area, files touched and API surface.
- **Every AI prompt and response is logged** in `runs/<ts>/llm/` for auditing.

---

## How the sample tasks were made (honest disclosure)

The six committed tasks were authored by **Claude Code** (Anthropic) during development,
because no API key was available in the build environment. Its answers were recorded in the
exact JSON format the API returns (`fixtures/llm/`) and **replayed through the real pipeline**.
Everything after the AI step ran for real: schema checks, the novelty search, duplicate
filtering, Docker verification, `harbor lint`, the Harbor runs and mutation testing.

That's why `make demo` works without a key. `make generate` runs the same pipeline against a
live LLM.

### Live generation status

**The live backend is Google Gemini, not the Anthropic API named in the brief.** The project
owner chose Gemini (and Groq) as the live providers; the Anthropic backend was replaced. The
committed showcase tasks did not come from any live API (see above).

On 2026-12-02, `gemini-3.5-flash` generated two tasks end to end from live Groq proposals. No
recorded fixtures were involved, and every check ran for real:

| task | build | Harbor nop / oracle | mutation testing | verdict |
|---|---|---|---|---|
| ByteSize ParamType ([`live/`](live/README.md)) | passed after 1 repair loop | 0.0 / 1.0 | 11/12 caught (91.7%) | **accepted** |
| Group default subcommand ([`live/rejected/`](live/rejected/README.md)) | passed after 1 repair loop | 0.0 / 1.0 | 8/12 (66.7%), then 9/12 (**75%**) after automatic test regeneration | **rejected** (below 80%) |

The rejected task's tests let real breakages through. Nothing checks a subcommand followed by
extra arguments, and nothing checks that a group without a default still behaves as before. An
agent could pass with a sloppy solution, so the mutation gate rejected it without human
review. Groq's free tier proposes features well, but its 8,000 tokens/minute budget has not
yet produced a passing build (TECHNICAL.md §6b).

Full details: [docs/TECHNICAL.md](docs/TECHNICAL.md), sections 4 and 7.

---

## Where we differed from the brief (and why)

We followed what Harbor 0.25.0 actually expects. Details are in
[docs/HARBOR_NOTES.md](docs/HARBOR_NOTES.md).

- **Tests run in a separate container,** so the agent can't tamper with them. Harbor's linter
  requires this.
- **Network is off only while tests run.** A real coding agent still needs network to reach its model.
- **`less` is installed in the image.** 24 of click's own tests fail without it in slim Python images.

## Problems we hit and fixed

- **Parser bug:** the first full run accepted only 4 of 6 tasks because code fences inside
  instruction text confused the JSON parser. We fixed it, added a test and reran cleanly. The
  failed run is kept in `runs/` as evidence.
- **Authoring mistakes** in early patches and tests were caught by the pipeline's own checks
  before recording (listed in TECHNICAL.md §7).
- **No hand edits** were made to any committed task folder.

### Known limitations

- The duplicate filter is a little strict: it rejected a "default subcommand" idea that was
  arguably distinct.
- **Live generation (Gemini):** 1 accepted and 1 rejected task so far (see "Live generation
  status" above). Live-generated tests are the weak point: the mutation gate is what keeps them
  honest. Raise weak tests with `tf improve-tests <task>`.
- **Groq free tier:** the propose stage works live. Builds there are limited by the small
  per-minute budget and have not passed yet (best attempt: 9 of 12 feature tests). See
  TECHNICAL.md §6b. Builds can be continued with `tf build <id> --resume`.

---

## Repository layout

```
src/taskfactory/        the pipeline (CLI: `tf`); templates/ holds the Harbor scripts
fixtures/llm/           recorded AI responses for the replay demo
tasks/                  the six final task packages
live/                   tasks generated end to end by a live LLM (Gemini): one accepted,
                        one rejected by the mutation gate (live/rejected/), with evidence
validation/             per task: nop/ and oracle/ logs, rewards, mutation.json
runs/<ts>/              run reports, events and AI prompt/response logs
docs/                   TECHNICAL.md, HARBOR_NOTES.md, CHECKLIST.md
tests/                  the pipeline's own unit tests
tools/export_fixture.py helper for recording fixtures
```

[docs/CHECKLIST.md](docs/CHECKLIST.md) maps every hackathon requirement to the file or log that proves it.

---

## Tools and models used

- **Claude Code** (Anthropic): built the pipeline and authored the recorded sample tasks
- **Groq API** and **Gemini API** (OpenAI-compatible endpoint): the live generation backends,
  configured in `.env`
- **Harbor 0.25.x**: task format, linting and evaluation
- **Docker, pytest, git, gh CLI**

## Licence

MIT. See [LICENSE](LICENSE). Task packages contain patches and tests against click, which is
BSD-3-Clause licensed. Credits to click and Harbor are in [NOTICE](NOTICE).