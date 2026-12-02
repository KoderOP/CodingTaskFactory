# Demo script (about 10 minutes)

The demo story: **a pipeline that turns a real open-source repo (click 8.5.1)
into validated, Harbor-ready coding tasks for evaluating AI agents.** Every
task is checked by machines, not by hand.

## 0. Before you present (run once, about 15 min)

```bash
make setup   # only the first time
make demo    # end-to-end run; writes runs/<timestamp>/report.md
```

Keep a terminal and an editor open on the repository.

## 1. The problem (1 min)

Benchmarks for coding agents need tasks that are realistic, new (not
memorised from the internet), and gradable. Writing them by hand is slow and
error-prone. We automate it for click, a popular Python CLI library.

## 2. The pipeline (2 min)

Show the stage table in `README.md` ("The pipeline, stage by stage"):

```
prepare -> mine -> propose -> build -> package -> validate -> mutate -> run
```

Points to make:

- **Real base**: click 8.5.1 at a pinned commit. Its 2434 existing tests must
  be green in Docker before anything is generated.
- **AI proposes, code verifies**: every AI answer must match a JSON schema,
  and every file path or test name it gives is checked by code.
- **Novelty**: each idea is searched in click's later code and GitHub pull
  requests.
- **Diversity**: near-duplicate ideas are rejected with a similarity score.

## 3. The run report (2 min)

```bash
cat runs/20261202T155929Z/report.md   # or the newest run directory
```

Walk through:

- **Tasks table**: 6/6 accepted, nop 0.0, oracle 1.0, mutation kill rate.
- **Proposal decisions**:
  - `duration-type` and `default-subcommand` rejected as near-duplicates;
  - `runner-invoke-context-settings` rejected (it only uses names that
    already exist in click);
  - `custom-version-callback` rejected (already in click 8.5).

  This shows the filters working.
- **Similarity matrix**: the final six are far apart (all scores < 0.3).

## 4. One task up close (2 min)

```bash
ls -R tasks/click-command-aliases
cat tasks/click-command-aliases/instruction.md   # what the agent sees
```

- `instruction.md`: the precise spec with exact error messages, and no hints
  about tests or the solution.
- `solution/solution.patch`: the reference implementation.
- `tests/`: 24 new feature tests plus 2434 existing click tests that must
  keep passing.
- `task.toml`: base commit, licence, difficulty, and the recorded novelty
  check.

## 5. Proof it grades correctly (2 min, live)

```bash
.venv/bin/harbor run -p tasks/click-command-aliases -a nop    -k 1 -o jobs/nop    --no-delete -y
.venv/bin/harbor run -p tasks/click-command-aliases -a oracle -k 1 -o jobs/oracle --no-delete -y
```

- **nop** (agent does nothing): reward **0.0**.
- **oracle** (applies the reference solution): reward **1.0**.

Each takes about a minute. Recorded logs for every task are in
`validation/<task>/`. Fairness: tests run in a separate container that only
receives the agent's source code, with the network off.

## 6. Test quality: mutation testing (1 min)

```bash
cat validation/click-command-aliases/mutation.json | head -40
```

We break the reference solution on purpose: flip a condition, drop a branch,
change an error message, off-by-one. The tests must catch at least 80% of the
breakages; all six tasks catch 12/12.

## 7. Live AI generation (2-3 min)

Say it plainly: **the live backend is Google Gemini** (`gemini-3.5-flash`,
through its OpenAI-compatible endpoint), **not the Anthropic API** named in
the brief. Groq is used for proposals. The six showcase tasks were authored
with Claude Code and replayed through the same pipeline (disclosed in the
README).

Show the two live-generated tasks:

```bash
cat live/README.md            # accepted: ByteSize, nop 0.0 / oracle 1.0, 11/12 mutants (91.7%)
cat live/rejected/README.md   # rejected: default subcommand, 75% after test regeneration
```

The rejected one is the best moment of the demo. Gemini's solution was
correct (oracle 1.0), but its tests missed real cases: a subcommand followed
by extra arguments, and a group with no default. The mutation gate caught
this, asked Gemini for stronger tests twice, and still rejected the task at
75% (the bar is 80%). No human review was involved.

Optional live moment. A Gemini build plus Harbor checks takes 8-10 minutes,
so start it before the talk or use the logs in `runs/20261202-live-demo/`:

```bash
TF_LLM_BACKEND=gemini .venv/bin/tf build group-default-subcommand
.venv/bin/tf package group-default-subcommand --name gemini-group-default-subcommand
.venv/bin/tf validate click-gemini-group-default-subcommand
.venv/bin/tf mutate click-gemini-group-default-subcommand
TF_LLM_BACKEND=gemini .venv/bin/tf improve-tests click-gemini-group-default-subcommand
```

The build looks its proposal up in the live run that created it, so running
`make demo` before this does not interfere.

## Likely questions

- *Why click?* Popular, well-tested, pure Python, rich behaviour to specify.
- *Can an agent cheat?* Tests are hidden, run in a fresh container that only
  receives `/app/src`, and click's own suite is restored there.
- *Which AI generates tasks live?* Google Gemini (`gemini-3.5-flash`), with
  Groq for proposals. Not the Anthropic API named in the brief: that was the
  project owner's choice. Claude Code authored the showcase tasks.
- *Can live AI tasks be trusted?* Each one must pass Harbor nop/oracle and
  the 80% mutation bar. One live task did not, and it was rejected
  automatically.
- *How do you know tasks are new?* A code-based search of later click
  versions and GitHub PRs, recorded in each `task.toml`.
- *Requirements to evidence:* `docs/CHECKLIST.md`.
