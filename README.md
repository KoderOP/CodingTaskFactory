# Tracii Task Factory

**A pipeline that writes coding tasks for AI agents, and proves every task is fair.**

Built for the **Innodata AI Hackathon, Track 1: Coding Task Factory**, by team **Mind Over Model**.

---

## What it does, in one minute

To find out how good an AI coding agent is, you give it tasks like "here's a real codebase,
add this feature" and check its work. A good task needs three things:

- a clear description of what to build,
- a correct reference solution (proof that the task can be done),
- hidden tests that pass **only** when the feature really works.

Writing these by hand is slow and easy to get wrong. This project automates it. Point it at a
real open-source project and it produces finished, checked tasks in the standard format that
evaluation tools understand.

It works like a small factory line:

1. **Read** the project's code and make a summary of it.
2. **Ask an AI for ideas**: new features the project doesn't have yet.
3. **Filter the ideas**: drop anything that already exists, or that's a copy of another idea.
4. **Ask the AI to build each task**: the description, the solution and the tests.
5. **Check everything for real, in Docker.** The tests must fail on the original code and pass
   with the solution, and the project's own tests must keep passing. If not, the AI gets the
   exact error and tries again.
6. **Package** each task in the [Harbor](https://pypi.org/project/harbor/) format.
7. **Prove it grades correctly** with Harbor: an agent that does nothing scores **0.0**, and our
   reference solution scores **1.0**.
8. **Prove the tests are strong**: we break the solution on purpose in small ways (flip a
   condition, change a number) and check that the tests notice.

---

## The GitHub repos we use, and how

| Repo | What it is | How we use it |
|---|---|---|
| **[pallets/click](https://github.com/pallets/click)** | Python's popular library for building command-line apps | **The codebase every task is about.** We download it, freeze it at its latest stable release (8.5.1, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`), and the AI invents new features for it. Its 2,434 existing tests act as a safety net: a solution that breaks any of them scores 0. We also search click's newer code and its **pull requests on GitHub** to make sure a "new" feature isn't already there or in progress. |
| **[Harbor](https://pypi.org/project/harbor/)** (Python package, v0.25) | An open framework for evaluating AI agents | **The task format and the grader.** Every task folder follows Harbor's layout. We use Harbor's command line to check each task: its `nop` agent (does nothing) must score 0.0 and its `oracle` agent (applies our solution) must score 1.0. `harbor lint` checks every folder. |
| *(this repo)* | The factory itself | Python package `taskfactory` with a `tf` command, plus the finished tasks and all the evidence. |

We never change click's own code or tests in this repo. Each task only contains *instructions*
for changing it, a reference patch, and extra tests.

---

## Results at a glance

| | |
|---|---|
| Base project | click **8.5.1** (latest stable release) |
| click's own tests at that commit | **2,434 pass** in Docker |
| Finished tasks in [`tasks/`](tasks/) | **6** |
| Harbor check, agent does nothing | **0.0** on every task ✅ |
| Harbor check, reference solution | **1.0** on every task ✅ |
| Tests catch deliberate bugs | **12 out of 12** on every task |
| Ideas rejected automatically | 2 already existed in click, 2 near-duplicates |
| Live AI run (Gemini) | 1 task accepted, 1 rejected by the quality check ([`live/`](live/README.md)) |
| Pipeline's own unit tests | 138 passing |

---

## The six tasks

| Task | Area of click | What the AI agent has to build |
|---|---|---|
| [`click-byte-size-type`](tasks/click-byte-size-type) | Parameter types | `click.ByteSize`: turn `10K`, `1.5MiB` or `2 GB` into bytes, with limits and exact error messages |
| [`click-option-conflicts-requires`](tasks/click-option-conflicts-requires) | Option rules | `conflicts_with=` and `requires=` on options: "you can't use `--a` with `--b`" |
| [`click-option-help-groups`](tasks/click-option-help-groups) | Help output | `help_group=`: show options under custom headings in `--help` |
| [`click-command-aliases`](tasks/click-command-aliases) | Command groups | `aliases=`: let `rm` also run `remove`, show it in help, catch name clashes |
| [`click-envvar-file-source`](tasks/click-envvar-file-source) | Value sources | `envvar_file=`: read a secret from a file named in `*_FILE` (the Docker secrets pattern) |
| [`click-complete-deprecated`](tasks/click-complete-deprecated) | Shell completion | *Behaviour change:* hide deprecated commands and options from tab-completion |

Each task touches a different part of click and asks for different behaviour, so they are six
genuinely different tasks, not reworded copies.

---

## How it works (backend overview)

Think of it as a **batch job made of 8 small steps**, run from the command line. Each step
reads files written by the step before and writes its own, so you can rerun any step on its
own. There is no database and no server: state lives in folders.

```
 tf prepare ─► tf mine ─► tf propose ─► tf build ─► tf package ─► tf validate ─► tf mutate
  (click +     (code      (AI ideas,    (AI writes   (Harbor       (Harbor        (break the
   Docker)      summary)   filtered)     + we test)   folder)       0.0 / 1.0)     solution)
                                                                                     │
 tf run = all of the above, in order, plus a report  ◄──────────────────────────────┘
```

| Folder | What's in it |
|---|---|
| `.cache/` | Working files: the click download, scratch copies of click, build results (not committed) |
| `runs/<run>/` | One folder per run: the report, an event log, and **every AI request and answer** |
| `tasks/` | The finished tasks |
| `validation/` | Proof for each task: Harbor logs, scores and the deliberate-bug results |

### Step by step

**1. `tf prepare`: get click ready.** Downloads click, switches to release 8.5.1 and builds a
Docker image with a fixed Python version (3.12.12) and fixed test tool versions (taken from
click's own lock file). Then it runs click's entire test suite inside that image. If a single
test fails we stop, because every task has to start from a clean, all-green base. The list
of the 2,434 passing tests is saved; it becomes the "must keep passing" list for every task.

**2. `tf mine`: summarise the code.** Reads click's source with Python's built-in parser and
writes a map: public names, classes and their methods, the options each class takes, and the
existing tests. This map is what the AI reads before suggesting features.

**3. `tf propose`: get ideas, then filter them.** The AI returns ideas as JSON in a fixed
shape (title, what changes, which files, which new names). Code then checks each one:

- Do the files it wants to change actually exist?
- Is the new name already part of click?
- **Is it already upstream?** We search click's newer code (`git grep`) and its GitHub pull
  requests for the new names.
- **Is it a near-copy of another idea?** Each idea gets a similarity score based on its area,
  files, names and description. Too similar means it's dropped.

Finally we pick a spread of ideas, one per area of click first.

**4. `tf build`: make the task, and test it.** The AI writes the task description, the code
change and the tests. The code change comes back as "find this exact text, replace it with
that" edits, which are much more reliable than asking an AI for a diff. Then, in a scratch
copy of click:

1. apply the edits (each "find" text must appear exactly once);
2. run the new tests on the changed code: they must **all pass**;
3. run click's 2,434 tests on the changed code: **none may break**;
4. run the new tests on the original code: they must **all fail** (or they test nothing new);
5. check the description doesn't leak test names or the solution.

All tests run inside the Docker image from step 1. If something fails, the AI gets the precise
problem back, including what the command-line app actually printed, and tries again, up to
4 times.

**5. `tf package`: write the task folder** in Harbor's layout and run `harbor lint` on it.

**6. `tf validate`: prove the grading is right.** Runs Harbor twice per task: an agent that
does nothing must score **0.0**, and an agent that applies our solution must score **1.0**.
Logs go to `validation/<task>/`.

**7. `tf mutate`: prove the tests are strong.** Makes 12 small, deliberate bugs in the
solution: flipped comparisons, swapped `and`/`or`, a removed `if` branch, a changed error
message, a number off by one, and so on. The tests must catch at least **80%** of them. If
they don't, `tf improve-tests` shows the AI the bugs its tests missed and asks for better
tests. Tasks that still fall short are rejected.

**8. `tf run`: everything in order**, with a final `runs/<run>/report.md` covering each task's
scores, retries, rejected ideas, similarity scores, tokens used and time taken.

### The AI layer

- **Providers:** Google **Gemini** or **Groq** for live runs, or **replay** (recorded answers,
  no key needed) for the demo. You choose with `TF_LLM_BACKEND` in `.env`.
- **Strict answers:** every request says exactly which JSON shape to answer in, and the
  provider is asked to enforce it. We check the answer against that shape ourselves. If it
  doesn't match, the AI gets the error and tries again.
- **Never trusted blindly:** file paths, names and test results the AI mentions are all
  checked by code before they're used.
- **Rate limits handled:** the pipeline keeps each request under your plan's tokens-per-minute
  limit and waits when the provider says it's busy. If a model runs out of its daily quota or
  is overloaded, it switches to a backup model. On small plans it asks in several small
  requests, sending only the relevant parts of click's code.
- **Fully logged:** every request and answer is saved in `runs/<run>/llm/`.
- **Keys stay private:** they only come from `.env` (never committed) or your shell.

### How a task scores an agent

When an AI agent attempts a task, Harbor starts a **fresh container** that receives only the
agent's changed `src/` folder. The agent can't touch the tests it's graded on, and there's
no network. Then the task's `test.sh` runs click's full test suite plus the hidden tests, and
`grade.py` works out the score:

| Situation | Score |
|---|---|
| Any of click's existing tests broke | **0.0** |
| All new feature tests pass | **1.0** |
| Some new feature tests pass | the share that pass (3 of 4 gives 0.75) |
| The environment crashed | no score (reported as an error) |

---

## Quick start

### You'll need

- **Docker**, running (`docker info` should work)
- **Python 3.12+** (Harbor 0.25 needs it)
- **git**
- Internet access during setup only. Tasks run without network.
- *Optional:* the `gh` CLI for the GitHub pull-request search (otherwise GitHub's public API is used)

> Works on Linux and macOS. On Windows, use WSL2.

### Run the demo (no API key needed)

```bash
make setup   # install everything, download click 8.5.1, build the Docker image, run click's tests
make demo    # run the whole pipeline and rebuild the six tasks (about 15 minutes)
cat runs/*/report.md
```

The demo replays recorded AI answers (see "How the sample tasks were made" below), so it needs
no key. Everything else runs for real.

### Make new tasks with a live AI

Put your settings in the **`.env` file at the repo root** (`cp .env.example .env` creates it).
It's in `.gitignore`, so keys never get committed.

**Gemini** (key from <https://aistudio.google.com/apikey>):

```bash
GEMINI_API_KEY=your-gemini-api-key-here
GEMINI_MODEL=gemini-3.5-flash        # see what your key can use: TF_LLM_BACKEND=gemini .venv/bin/tf models
GEMINI_TPM_LIMIT=250000              # your tokens-per-minute limit from AI Studio
```

**Groq** (key from <https://console.groq.com/keys>):

```bash
GROQ_API_KEY=your-groq-api-key-here
TF_MODEL=openai/gpt-oss-120b
TF_TPM_LIMIT=8000                                        # free tier
TF_MODEL_FALLBACKS=qwen/qwen3.8-27b,openai/gpt-oss-20b   # backups when a model's daily quota runs out
```

Then:

```bash
TF_LLM_BACKEND=gemini make generate      # suggest 10 ideas, build and check 6 tasks
```

A note on limits: with a large limit (Gemini, 250K/minute) the AI sees whole source files in
one request, which works best. Groq's free tier (8K/minute, 200K/day per model) only allows
small requests, so tasks there are built in pieces. That's slower and, so far, less
successful (see `docs/TECHNICAL.md` §6b).

### Run it inside a container

```bash
make docker-demo
```

---

## Check any task yourself

You don't need our pipeline to verify a task. Harbor alone is enough:

```bash
# Agent does nothing: the new tests fail, so the score must be 0.0
harbor run -p tasks/click-byte-size-type -a nop    -k 1 -o jobs/nop    --no-delete -y

# Agent applies the reference solution: the score must be 1.0
harbor run -p tasks/click-byte-size-type -a oracle -k 1 -o jobs/oracle --no-delete -y
```

Or with the pipeline, which saves all logs to `validation/<task>/`:

```bash
.venv/bin/tf validate --all      # Harbor checks for every task
.venv/bin/tf mutate --all        # deliberate-bug checks for every task
```

---

## What's inside each task

```
tasks/click-byte-size-type/
├── instruction.md          # what the agent must build: the only file it sees
├── task.toml               # details: click version and commit, licence, difficulty, novelty check
├── environment/
│   └── Dockerfile          # the starting point: click 8.5.1 at the exact commit
├── solution/               # our reference solution (a patch) and the script that applies it
└── tests/
    ├── test_feature_*.py   # the hidden tests for the new feature
    ├── fail_to_pass.json   # those tests: they fail before the feature and pass after
    ├── pass_to_pass.json   # click's 2,434 existing tests: must keep passing
    └── test.sh, grade.py   # runs the tests and works out the score
```

---

## All commands

| Command | What it does |
|---|---|
| `tf prepare` | Download click 8.5.1, build the Docker image, check click's tests all pass |
| `tf mine` | Summarise click's code for the AI |
| `tf propose --count N` | Get feature ideas from the AI and filter them |
| `tf build <id>` | Have the AI build one task, and test it (up to 4 repair rounds; `--resume` continues a failed build) |
| `tf package <id>` | Write the Harbor task folder |
| `tf validate <task\|--all>` | Harbor checks: 0.0 for "do nothing", 1.0 for our solution |
| `tf mutate <task\|--all>` | Break the solution on purpose; tests must catch 80% |
| `tf improve-tests <task>` | Ask the AI for stronger tests when a task falls below 80% |
| `tf run --count N` | Everything above, in order, with a final report |
| `tf models` | List the AI models your key can use |

---

## How the sample tasks were made (honest disclosure)

The six tasks in `tasks/` were written with **Claude Code** (Anthropic's coding assistant)
while we built this project, because we had no API key at the time. Its answers were saved in
exactly the JSON the pipeline expects (`fixtures/llm/`) and **replayed through the real
pipeline**. Every check after the AI step ran for real: the upstream search, duplicate
filtering, Docker test runs, `harbor lint`, the Harbor scores and the deliberate-bug checks.
That's why `make demo` works without a key.

### Live AI results

**The live AI is Google Gemini, not the Anthropic API mentioned in the hackathon brief.** We
chose Gemini (with Groq for ideas). On 2026-12-02, `gemini-3.5-flash` built two tasks end to
end from live ideas, with no recorded answers involved:

| Task | Harbor (nothing / solution) | Deliberate bugs caught | Result |
|---|---|---|---|
| ByteSize type ([`live/`](live/README.md)) | 0.0 / 1.0 | 11 of 12 (91.7%) | **accepted** |
| Group default subcommand ([`live/rejected/`](live/rejected/README.md)) | 0.0 / 1.0 | 9 of 12 (75%) after one round of better tests | **rejected** |

The rejected task is a good example of the quality check working. Gemini's solution was
correct, but its tests missed real cases: a subcommand followed by extra arguments, and a group
with no default. A sloppy agent could have passed, so the pipeline turned the task down
without any human review.

---

## Where can this run? (deployment)

This is a **batch pipeline, not a web app**. It needs:

- a **Docker daemon** it can control, because it builds images and starts containers for
  every test run and every Harbor check;
- a few GB of disk and 2+ CPUs (a full run takes about 15 minutes);
- outbound internet for setup, the AI provider and the GitHub search.

So it runs well on a laptop, a Linux VM (any cloud), a self-hosted CI runner, or GitHub
Actions (this repo's CI already runs the unit tests and a Harbor check there).

**Render is not a good fit for running the pipeline itself.** Render's web services, background
workers and cron jobs run your code inside a container but don't give it a Docker daemon, so
`docker build`, `docker run` and Harbor can't work there. Render could host a **static site**
that shows the reports and tasks this pipeline produces; the pipeline itself needs a machine
with Docker.

---

## Where we differed from the brief (and why)

- **Live AI provider:** Gemini (and Groq), not the Anthropic API. This was our choice.
- **Tests run in a separate container** that only receives the agent's code, as Harbor 0.25
  recommends. The agent can't tamper with the tests.
- **Network is off only while tests run.** A real coding agent needs network to reach its own AI.
- **`less` is installed in the image.** 24 of click's own tests need it.

Details: [docs/HARBOR_NOTES.md](docs/HARBOR_NOTES.md).

## Known limitations

- The duplicate filter is strict: it also rejected a "default subcommand" idea that was
  arguably different from "command aliases".
- AI-written tests are the weak point. The deliberate-bug check is what keeps them honest, and
  1 of 2 live tasks failed it.
- On Groq's free tier, ideas work but building tasks hasn't succeeded yet (requests are too small).

---

## Repository layout

```
src/taskfactory/        the pipeline (the `tf` command); templates/ holds the files copied into each task
tasks/                  the six finished tasks
validation/             proof for each task: Harbor logs and scores, deliberate-bug results
live/                   tasks built end to end by a live AI (Gemini): one accepted, one rejected
runs/<run>/             run reports and every AI request and answer
fixtures/llm/           the recorded AI answers used by the demo
docs/                   TECHNICAL.md (design details), HARBOR_NOTES.md, CHECKLIST.md, DEMO.md
tests/                  the pipeline's own unit tests
tools/export_fixture.py turns a hand-written solution into a recorded AI answer
```

[docs/CHECKLIST.md](docs/CHECKLIST.md) maps every hackathon requirement to the file that proves it.

## Tools and models used

- **Claude Code** (Anthropic): helped build the pipeline and wrote the six showcase tasks
- **Google Gemini** and **Groq**: the live AI providers
- **Harbor 0.25**: task format, lint and grading
- **Docker, pytest, git, gh CLI**

## Licence

MIT, see [LICENSE](LICENSE). The tasks contain patches and tests for click, which is
BSD-3-Clause. See [NOTICE](NOTICE) for credits to click and Harbor.
