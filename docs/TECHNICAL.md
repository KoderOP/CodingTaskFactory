# Technical notes

## 1. What the system does

`taskfactory` (CLI `tf`) turns a pinned release of
[pallets/click](https://github.com/pallets/click) into Harbor 0.25 task
packages. Each package asks a coding agent to implement a new feature or a
deliberate behaviour change. The pipeline has eight stages, each a separate
module that can be rerun on its own:

| stage | module | what it does | cached output |
|---|---|---|---|
| `tf prepare` | `prepare.py` | clone click, choose the latest stable tag, verify the pins against `uv.lock`, build the base image, run `--collect-only` and the full suite, require green | `.cache/state/{prepare,collected,pass_to_pass,base_results}.json` |
| `tf mine` | `mine.py` | AST analysis: public exports, classes, methods, `__init__` signatures of Context/Command/Group/Parameter/Option, ParamTypes, decorators, formatting, shell completion, test index | `.cache/state/repo_map.json` |
| `tf propose` | `propose.py` | LLM proposes N candidates; code validates claims, checks novelty upstream, rejects near-duplicates, then picks diverse tasks | `.cache/state/proposals.json` |
| `tf build <id>` | `build.py` | LLM writes instruction, solution edits and tests; apply in a scratch git worktree; verify; up to 4 repair loops | `.cache/builds/<id>/` |
| `tf package <id>` | `package.py` | emit the Harbor folder, then `harbor lint` | `tasks/click-<id>/` |
| `tf validate <id\|--all>` | `validate.py` | `harbor run` with nop and oracle; copy logs and rewards | `validation/<task>/{nop,oracle}/`, `validation.json` |
| `tf mutate <id\|--all>` | `mutate.py` | mechanical mutants of the reference patch, run the feature tests, compute kill rate, regenerate tests below 80% | `validation/<task>/mutation.json` |
| `tf run --count N` | `pipeline.py` | all of the above end to end, with feedback loops | `runs/<ts>/report.{md,json}`, `runs/<ts>/llm/` |

## 2. Design decisions

**Base commit.** click **8.5.1**, `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`.
`prepare` picks the highest `X.Y.Z` tag and records the full `git rev-parse`
hash. That hash appears in every `task.toml` (`metadata.base_commit`), in
every `environment/Dockerfile` (`ARG BASE_COMMIT`), and in the build
assertion `HEAD == BASE_COMMIT`.

**Environment.** The image is `python:3.12.12-slim-bookworm`, pinned to a
patch version. On top of it:

- `git`, `patch` and `less` are installed (`less` is needed by click's pager
  tests).
- click is fetched shallowly at exactly the base commit, so no later history
  exists in the image.
- `flit_core`, `pytest`, `iniconfig`, `pluggy`, `packaging` and `pygments` are
  pinned to click's `uv.lock`; `prepare` re-checks those pins.
- click is installed with `pip install --no-build-isolation --no-deps -e /app`.
- There is a non-root `agent` user (uid 1000) that owns `/app`.

The same Dockerfile is the base image used by `build` and `mutate`. So the
tests verified during generation run in exactly the environment Harbor later
uses.

**Verifier.** The verifier runs in a separate container (Harbor's
recommendation, see HARBOR_NOTES.md), with `artifacts = ["/app/src"]` and no
network. `tests/test.sh` copies the hidden feature test file into
`/app/tests/`, so click's `conftest.py` fixtures apply. It then runs click's
**whole** suite plus the feature tests once. Per-node-ID outcomes are recorded
by a 30-line pytest plugin (`tf_results.py`, no extra dependency), and
`grade.py` applies the reward rule:

- any pass_to_pass test not `passed` gives **0.0** (a missing test counts as
  not passed);
- all fail_to_pass tests `passed` gives **1.0**;
- otherwise the reward is passing fail_to_pass divided by total fail_to_pass.

The reward goes to `/logs/verifier/reward.txt`, and the per-test breakdown to
`/logs/verifier/grading.json`.

**pass_to_pass.** All 2434 tests that pass at the base commit, collected and
run in the image. Skipped and xfail tests (25) are excluded. click's 31000
`stress` tests are deselected by click's own `addopts`.

**fail_to_pass.** Never taken from the LLM. `build` runs the new test file
with the patch applied and takes every collected node ID. It then requires
that each one passes with the patch and **fails without it**, and that every
pass_to_pass test still passes with the patch. A test that also passes
without the patch sends the build back for repair.

**Structured LLM output.** Every LLM response is a pydantic model
(`schemas.py`): `ProposalBatch`, `BuildOutput` and `TestRegen`.

- The Groq backend uses JSON mode (`response_format={"type": "json_object"}`)
  and puts the JSON schema generated from the pydantic model in the system
  prompt. JSON mode guarantees syntactically valid JSON but not schema
  conformance, so every reply is then validated with pydantic.
- On a validation error, the error text is sent back and the call is retried
  (3 attempts).
- Every prompt, raw response, validation error and token count is written to
  `runs/<ts>/llm/NNN_<stage>_<key>.json`.

**The solution format is search/replace edits, not raw diffs.** LLM-written
unified diffs are fragile. Instead `BuildOutput.edits` holds
`{path, search, replace}` blocks. Code checks that each path is under
`src/click/` and that each `search` occurs exactly once. `git diff` then
produces `solution.patch`, so the patch is always well-formed and applies
with `git apply`.

**Every LLM claim is checked by code:**

- `files_touched` must exist under `src/click`;
- `click.X` names must not already be exported;
- novelty terms are searched upstream (see below);
- test IDs come from pytest, never from the LLM;
- edits must match exactly once;
- the instruction is linted for leaks (test names, `test_feature`,
  `fail_to_pass`, etc.);
- the packaged task must pass `harbor lint`.

**Novelty check** (`novelty.py`). For each proposal's `novelty_terms`, the
pipeline runs `git grep -w` over `src/` in every release tag newer than the
base tag and in `origin/main`. It also searches GitHub PRs of pallets/click,
using `gh api search/issues` or the public REST API. A hit in source code
rejects the proposal, as does an open PR whose title contains the term. All
hits are recorded in `task.toml` under `[metadata.novelty_check]`. At
generation time 8.5.1 was the newest tag, so `origin/main` (8.6.0 unreleased)
was the only later ref. The check rejected two candidates:

- `CliRunner.invoke(context_settings=...)`, which is on `main` (8.6.0);
- `custom_version_option`, which is exported since 8.5.0.

**Mutation testing** (`mutate.py`). Mutants are generated mechanically from
the reference patch. Only AST nodes on lines the patch adds are mutated, with
8 operators: flip comparison, swap and/or, negate an if-condition, drop an
if-branch, drop `not`, alter a user-facing message, off-by-one on integer
literals, and return `None`.

Up to 12 mutants are sampled per task, round-robin over operators with a
seeded RNG, so runs are reproducible. A mutant is *killed* when any
fail_to_pass test stops passing. The patched file is first round-tripped
through `ast.unparse`, and that baseline must pass. Formatting differences
can therefore never count as kills. Below an 80% kill rate (or with fewer
than 5 mutants), `tf run` asks the LLM for stronger tests, sending it the
surviving mutants. The new tests are re-verified and the task is repackaged
and re-validated, up to 2 times.

**Feedback loops in `tf run`.** If build verification fails, the specific
problem goes back to the LLM, up to 4 repair loops. If Harbor validation
fails (nop ≠ 0.0 or oracle ≠ 1.0), the task goes back to `build` once with
the rewards as feedback, then is rejected. If mutation scores below 80%, the
tests are regenerated as above. If a selected task is rejected, spare
proposals are tried next.

## 3. Variation strategy and similarity check

The proposal prompt asks for features spread across the parts of click named
in the brief. Selection then takes **one task per feature area first** and
fills further slots only from areas already used. Each candidate gets a
fingerprint (`similarity.py`):

```
similarity = 0.3·same_area + 0.2·J(files touched) + 0.2·J(API-surface tokens)
           + 0.3·J(behaviour-text tokens)          (J = Jaccard index)
```

Any candidate scoring ≥ 0.6 against an earlier accepted candidate is
rejected as a near-duplicate. The pairwise matrix for the final tasks is in
`runs/<ts>/report.md`. The behaviour-text component catches tasks that
differ only in wording. In this run, *Duration ParamType* scored 0.72
against *ByteSize ParamType* and was rejected.

**Known limitation.** The metric is conservative. *Default subcommand*
scored 0.625 against *command aliases* (same area, same file, overlapping
vocabulary) and was rejected, although its behaviour differs. I kept the
threshold because the brief prefers rejecting near-duplicates, and the
area-diversity rule would not have selected it anyway.

The six final tasks differ in kind:

| task | area | kind | shape of the work |
|---|---|---|---|
| click-byte-size-type | param-types | new ParamType | parsing, exact arithmetic, bounds, messages |
| click-option-conflicts-requires | option-constraints | new option settings | cross-parameter rules over `ParameterSource` |
| click-option-help-groups | help-formatting | help layout | HelpFormatter section ordering |
| click-command-aliases | command-groups | group behaviour | resolution precedence, registration conflicts, help listing |
| click-envvar-file-source | value-sources | new value source | precedence chain, file IO, newline rules |
| click-complete-deprecated | shell-completion | **behaviour change** | filtering plus an inherited Context setting |

## 4. Models and tools used (AI disclosure)

- **Claude Code**, running Claude **Opus 5.5** (`claude-opus-5-5`) in an
  interactive VS Code session. It wrote this repository: the pipeline code,
  templates, unit tests and docs. It also wrote the content of all committed
  tasks (proposals, instructions, reference implementations and feature
  tests).
- **Pipeline LLM backend.** `llm.py` calls the **Groq** chat completions API
  (official `groq` SDK) with the model from `TF_MODEL` and the key from
  `GROQ_API_KEY`; neither is hard-coded. The `tf` CLI also reads these from a
  gitignored `.env` file at the repository root (template: `.env.example`).
  The brief named the Anthropic API; the project owner chose to use Groq
  instead, and the Anthropic backend was replaced. A second live backend,
  **Gemini**, uses Google's OpenAI-compatible endpoint through the `openai`
  SDK (`GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_TPM_LIMIT`). Both share one
  code path: strict `json_schema` output with a JSON-mode fallback, then
  pydantic validation. Groq can switch to the models in `TF_MODEL_FALLBACKS`
  when a model's daily quota runs out; switches are logged in the run report
  (`llm.model_switches`). **No LLM API key was
  available in the environment where the committed tasks were produced.** The pipeline was therefore run with
  the `replay` backend. The LLM role was played by Claude Code (same model,
  Opus 5.5), and its answers were recorded in `fixtures/llm/` in exactly the
  JSON schemas the API backend requests:
  - `fixtures/llm/propose/candidates.json` holds the proposal batch, including
    the candidates the filters later rejected;
  - `fixtures/llm/build/<id>.json` holds the `BuildOutput` for each task.
    These were authored by implementing each feature in a git worktree of
    click 8.5.1 and converting the diff into search/replace edits with
    `tools/export_fixture.py`.
- **Everything downstream ran for real** on those recorded responses:
  - pydantic validation;
  - the novelty search (git and the GitHub API);
  - the similarity filter;
  - applying edits in worktrees;
  - the f2p/p2p verification in Docker;
  - packaging plus `harbor lint`;
  - Harbor nop/oracle runs;
  - mutation testing.
- **What has not been exercised.** The `groq` backend code path has not
  been run against the live API yet. It is covered by unit tests with a
  stubbed client (request shape, schema retry and feedback, truncation), and
  its SDK calls were checked against the installed `groq` 1.7.0 signatures. `make generate` uses it once a
  key is provided. Because the replay run made no API calls, the token counts
  in the run report are 0.
- **Other tools:**
  - Harbor 0.25.0 (task format, runner, nop/oracle agents, lint);
  - Docker 29;
  - git, `gh`;
  - pytest 9.0.2 (inside task images);
  - ruff;
  - pydantic 2;
  - tomli-w.
- No other AI tools were used.

## 5. Reused components

- Harbor's task layout, oracle/nop agents, verifier and lint, used as they
  are.
- The `harbor init` template shapes `test.sh`, `solve.sh` and `task.toml`.
  I replaced its `uvx` runtime installs with pinned in-image dependencies,
  because Harbor's own lint flags runtime installs in verifiers.
- click's own test fixtures (`tests/conftest.py`, the `runner` fixture),
  reused by the feature tests.

## 6. Assumptions

- "Latest stable release" means the highest `X.Y.Z` tag: 8.5.1, released
  2026-11-09.
- The agent phase keeps Harbor's default network baseline, because real
  agents need model API access. "No network at test time" is enforced on the
  verifier phase.
- Features that would change `to_info_dict()` of existing core classes are
  avoided, because click's own tests compare those dicts exactly (so they are
  pass_to_pass tests).
- A behaviour change is allowed to change existing default behaviour, as
  long as all existing click tests still pass. For `complete-deprecated` they
  do: no existing test covers completion of deprecated items.

## 6b. Small-context mode for the Groq free tier

Groq's free (on-demand) tier allows **8,000 tokens per minute** and **200,000
tokens per day** per model. Groq rejects any request whose input estimate
exceeds the per-minute cap (HTTP 413). The full-context design sends click's
`core.py` (~37K tokens) in one build prompt, so it cannot run there. When the
live backend has a finite budget (`TF_TPM_LIMIT`, default 8000), the pipeline
switches to a small-context mode. The replay backend and `TF_TPM_LIMIT=0`
keep the original single-call path, so the committed tasks are reproduced
unchanged.

- **Budget and pacing** (`llm.py`): each prompt gets at most 55% of the
  per-minute cap (`TF_INPUT_SHARE`); the rest of the window is left for the
  answer. Oversized prompts fail fast with a clear message. Groq's
  `x-ratelimit-remaining-tokens` / `x-ratelimit-reset-tokens` headers drive
  the pauses between calls. gpt-oss models run with `reasoning_effort=low`.
  A schema retry resends the original prompt plus a short note instead of the
  whole previous answer. Truncated answers are retried as "be shorter". The
  daily-quota error is turned into a one-line message.
- **Strict structured outputs**: `response_format` uses `json_schema` with
  `strict: true` (server-enforced). It falls back to JSON mode if a model
  rejects that, and pydantic validation is unchanged either way.
- **Batched proposals** (`propose.request_proposals`): 3 per call against a
  slim repo map (~1.4K tokens). Each later batch is told what was already
  proposed and which feature areas are still uncovered.
- **Staged build** (`build.StagedBuilder`): instead of one call, four kinds:
  1. *spec*: the instruction, plus the names of the source units it needs,
     chosen from a compact AST index of the touched files (~750 tokens for
     `core.py`). Unknown names are dropped by code.
  2. *edits*: search/replace edits written against **verbatim** excerpts of
     those units. `excerpts.py` packs them into the budget, splitting class
     headers around their docstrings so nothing invented is shown.
  3. *tests*.
  4. *diagnose*: when the feature tests fail with the patch, it decides
     whether the implementation or the tests are wrong.

  Repairs regenerate only the faulty part. An edits repair shows the model
  its previous edits as plain text, plus any units named in the failure.
- **Deterministic edit hygiene** (`build.apply_edits`): stray diff `+`
  markers are stripped; whole diffs are rejected; literal `\n` in a
  newline-free search string is unescaped. Every edited file is compiled
  before Docker runs, so syntax errors come back with the exact line.
- **Novelty terms**: a term that already exists at the base commit (e.g.
  `BadParameter`) cannot prove novelty. It is recorded but ignored, and a
  proposal with no new identifiers is rejected with that reason.

### Live Groq attempt on 2026-12-01 (free tier, `openai/gpt-oss-120b`)

Logs: `runs/20261201-groq-live-attempt/llm/`.

- **Propose: working.** After two fixes (below), Groq produced 12 schema-valid
  proposals. The filters selected six, one per feature area: byte-size
  type, `conflicts_with`, group default subcommand, rich help section,
  envvar priority order and a completion prefix. They rejected one proposal
  with no new identifiers and one near-duplicate (similarity 0.602).
- **Build: not yet successful.** `group-default-subcommand` was built 5 times
  (4 repair loops each). Every run surfaced a different failure mode, each
  now handled in code:
  1. a copied docstring marker;
  2. diff `+` markers causing syntax errors;
  3. escaped `\n` in search strings;
  4. a misrouted import error;
  5. repairs that couldn't see their own previous edits.

  The last complete run failed semantically: the model changed
  `Group.invoke` but not the no-argument exit in `parse_args`. Edit repairs
  can now include extra units such as `parse_args`, but that fix could not be
  tested live: the run stopped at the **200K tokens/day** quota (195,168
  used).
- **Two pipeline bugs found by the live run and fixed:**
  - `strict_schema()` removed every `"title"` key, including the
    `FeatureProposal.title` field, so models were sent a schema without that
    field;
  - existing identifiers were counted as novelty terms.
- **Assessment.** The free tier can run propose. A full 6-task build needs
  roughly 300-500K tokens, which is more than one day's quota for one model.
  It will need several days, the other models' separate quotas
  (`openai/gpt-oss-20b`, `qwen/qwen3.8-27b`), or a paid Groq tier. On the
  evidence so far, a 120B model with ~4K-token prompts also needs more repair
  loops on click's core than a full-context model would.

### Live Groq session on 2026-12-02 (`openai/gpt-oss-120b`, ~150K tokens)

Logs: `runs/20261202-groq-live/llm/`. The default-subcommand build was
retried, then the self-contained `byte-size-type` proposal from Groq's own
batch. Each failure mode found was handled in code (unit-tested):

| failure seen | fix |
|---|---|
| the model only saw `Group.__init__`/`get_command`; feedback was just `SystemExit: 2` | build-only pytest plugin `tf_debug.py` attaches what the CLI printed. Units containing those messages, or raising `NoArgsIsHelpError` when the help page was printed, are put first in repair excerpts. This now finds `Group.parse_args`/`Group.invoke`. |
| the model kept editing `to_info_dict()`, which always breaks click's info-dict tests | edits touching `to_info_dict` are rejected with an explanation, and are never suggested as context |
| unit names returned as `ParamType: convert` (index display form) were all discarded | `normalize_unit_name` accepts both forms |
| invented anchors such as `__all__ = [` (click has no `__all__`) | the verbatim `__init__.py` import block is always shown when exporting; prompt rule "insert via a 1-2 line verbatim anchor" |
| bare method names (`__init__`, `convert`) pulled in every class as "related" units | only qualified `Class.method` mentions count |
| a reused run id overwrote audit logs | log files are never overwritten |
| a near-success had to be regenerated from scratch | failed builds snapshot their last attempt (`last_attempt.json`); `tf build <id> --resume` continues from it. The 12-02 byte-size attempt predates this, so its snapshot was rebuilt once from the audit logs. |
| one or two disputed tests block an otherwise passing build | after ≥ 2 repairs, ≤ 10% (max 2) failing tests are pruned (recorded as `pruned_tests`); mutation testing still guards test strength |

**Outcome.** No live task passed verification yet. The best `byte-size-type`
attempt applied and compiled cleanly, with 9 of 12 feature tests passing.
The remaining failures were flawed tests: one passes `-3.5Gb` on the command
line, which click parses as an option. The diagnose step did not reliably
tell test bugs from implementation bugs. Edit mechanics now hold up, so the
remaining gap is the model's correctness on click's semantics within ~4K-token
prompts. A larger per-minute budget (paid tier, `TF_TPM_LIMIT`) gives the
model whole methods and its own previous attempt at once, and is the most
likely way to close it.

### Live Gemini session on 2026-12-02 (`gemini-3.5-flash`)

Logs: `runs/20261202-gemini-live/llm/`. Model probing with this key found:

- `gemini-pro-latest`: free-tier quota 0, unusable;
- `gemini-flash-latest`: temporarily 503 "high demand";
- `gemini-2.5-flash`: retired for new users;
- `gemini-3.5-flash`: works.

Strict `json_schema` output was accepted. Two fixes were needed:

1. The first full-context build was truncated at 16,384 output tokens,
   because thinking tokens count against that budget. Gemini now defaults
   to 65,536.
2. A 503 then exhausted the SDK's quick retries. Overloads now wait
   20/40/60 s, then switch to a fallback model.

The rerun **passed**: `FullBuilder`, 1 repair loop, 8 feature tests, nop 0.0,
oracle 1.0, and mutation 11/12 (91.7%). It is the first task in this project
generated entirely by a live LLM. Because it is the same feature as the
showcase task `click-byte-size-type`, it is kept in `live/` as evidence
rather than in `tasks/` (see `live/README.md`).

**Second live task: rejected by the mutation gate.** `group-default-subcommand`
was the feature the Groq free tier failed on. Logs are in
`runs/20261202-live-demo/`; the per-minute limit was set to 250K, so
`FullBuilder` was used.

- **Build:** passed after 1 repair loop. Harbor gave nop 0.0 and oracle 1.0.
- **Mutation testing:** 8/12 (66.7%).
- **Automatic test regeneration** (`tf improve-tests`, the same loop as
  `tf run`):
  - attempt 1: Gemini's new tests failed verification and were discarded;
  - attempt 2: 9/12 (**75%**), still below 80%, so the task was
    **rejected**.

The survivors are real test gaps, not equivalent mutants:

- **M06** `rest[:1]` → `rest[:2]`: no test runs an explicit subcommand
  followed by extra arguments.
- **M03/M09**: nothing checks that the default applies only when no
  subcommand is given, or that a group without a default is unchanged.

The task is kept in `live/rejected/` as evidence of the gate working.

**Summary of live generation.** The live backend is **Google Gemini**
(through its OpenAI-compatible endpoint), not the Anthropic API named in the
brief. Groq is used for proposals. Gemini produced **1 accepted** task
(ByteSize, 91.7%) and **1 rejected** task (default subcommand, 75%). In both
cases the implementation was correct and the weak point was test strength,
which is exactly what the mutation gate measures.

**Two more fixes from this session:**

- **Proposal lookup.** A replay demo rewrote `.cache/state/proposals.json`,
  after which live builds could not find their Groq proposals. `propose` now
  records `run_id`/`backend`/`created_at`. `build` looks a proposal up in,
  in order:
  1. `--from-run`;
  2. the current run;
  3. the newest run of the same kind (live: groq/gemini, or replay);
  4. then the cache.

  Older runs' backends are inferred from their LLM logs. `build.json`
  records the file used, and `package` reuses it
  (`tests/test_proposal_lookup.py`).
- **`tf improve-tests <task>`** replaces an ad-hoc script that had not
  loaded `.env`. It runs the pipeline's own test-regeneration loop and
  re-runs Harbor and mutation testing.

## 7. Failure cases and manual fixes (honest list)

During authoring, the following problems were caught by the pipeline's
checks or by my local pre-checks, and fixed before the fixtures were
recorded:

| task | what failed | caught by | fix |
|---|---|---|---|
| (environment) | 24 pager tests fail at base on slim images | prepare: base suite not green | install `less` in the image |
| option-conflicts-requires | added `conflicts_with`/`requires` to `Option.to_info_dict`, which broke 6 click info-dict tests | p2p check | dropped the info-dict change from the feature |
| option-help-groups | one test asserted a trailing newline that `get_help()` does not emit; one test passed without the patch | f2p checks | fixed the assertion; removed the regression-only test |
| envvar-file-source | text-mode reading turned a lone `\r` into `\n`, contradicting the spec | feature test | open with `newline=""` |
| complete-deprecated | two regression-guard tests passed without the patch | "must fail without patch" check | removed them |

**Pipeline bug found by the first full run.** The first end-to-end run
(`runs/20261201T155355Z/`, kept for the record) accepted **4 of 6** tasks.
`option-help-groups` and `command-aliases` failed in `build` with
`no schema-valid response`. The cause was `llm.extract_json`: it searched
for a Markdown code fence *before* trying a plain JSON parse. Both of those
instructions contain fenced examples inside their JSON strings, so the parser
picked up the fence contents instead of the JSON document. I fixed it by
trying a direct parse first (regression test:
`tests/test_llm.py::test_extract_json_with_fences_inside_strings`) and
re-ran the whole pipeline. The final run is the other directory in `runs/`.
Neither the fixtures nor the task contents were changed.

The authoring iterations in the table above happened interactively, before
the replay fixtures were recorded. The recorded `tf run` therefore shows **0 repair loops**. That
reflects the fixtures, not the general case. The repair loop, test
regeneration and failure handling are exercised in `tests/test_build.py`
with a fake LLM.

**Manual fixes to generated task packages: none.** Every file in `tasks/` is
written by `tf package` from the build artefacts and templates. The run
report and `validation/` come from `tf run`, `tf validate` and `tf mutate`.
