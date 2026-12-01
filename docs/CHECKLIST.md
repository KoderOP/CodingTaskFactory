# Hard-requirement checklist

Each row points to the file or log that proves the requirement is met.

| # | Requirement | Evidence |
|---|---|---|
| 1a | Target repo is pallets/click only | `src/taskfactory/config.py` (`REPO_URL`); `tasks/*/task.toml` → `metadata.repo_url` |
| 1b | Latest stable release tag | `prepare.latest_stable_tag` picks the highest `X.Y.Z` tag, which is **8.5.1** (released 2026-11-09); recorded in `.cache/state/prepare.json` and `metadata.base_tag` |
| 1c | `pip install -e .` and `pytest` pass at that commit inside Docker | `src/taskfactory/templates/Dockerfile.tmpl` (editable install); `tf prepare` aborts unless the suite is green: 2434 passed, 0 failed (`runs/20261201T160417Z/report.md` header, `docs/HARBOR_NOTES.md` §Conflicts 5) |
| 1d | Full 40-character `base_commit` in every task.toml | `tasks/*/task.toml` → `metadata.base_commit = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"`; checked by `tests/test_task_packages.py::test_layout_and_metadata` |
| 2a | Harbor 0.25.x installed | `pyproject.toml` extra `harbor = ["harbor==0.25.*"]`; installed 0.25.0 (`harbor --version`) |
| 2b | Harbor inspected and documented; its layout followed exactly | `docs/HARBOR_NOTES.md` (sources read, layout, oracle/nop, reward path, verifier modes, lint, conflicts); every task passes `harbor lint` (enforced in `tf package`) |
| 3a | instruction.md: the only file the agent sees, precise, no hints, no mention of tests | `tasks/*/instruction.md`; leak lint in `build.leak_problems`; `tests/test_task_packages.py` |
| 3b | solution/: patch against base_commit plus the oracle script | `tasks/*/solution/solution.patch`, `tasks/*/solution/solve.sh` (`git apply`); `validation/*/oracle/agent__oracle.txt` shows the patch applied cleanly |
| 3c | tests/: feature tests, fail_to_pass.json, pass_to_pass.json, runner | `tasks/*/tests/{test_feature_*.py,fail_to_pass.json,pass_to_pass.json,test.sh,grade.py,tf_results.py}` |
| 3d | environment/Dockerfile: clones click, checks out base_commit, installs deps, pinned Python; no network at test time; no credentials | `tasks/*/environment/Dockerfile` (`python:3.12.12-slim-bookworm`, shallow fetch of `BASE_COMMIT` with a `HEAD` assertion, pinned deps); `task.toml` `[verifier] network_mode = "no-network"`; no secrets anywhere |
| 3e | task.toml: repo URL, base_commit, licence, difficulty, category and the fields Harbor needs | `tasks/*/task.toml`; validated with Harbor's own `TaskConfig` in `tests/test_task_packages.py::test_harbor_accepts_config` |
| 4 | Reward logic (p2p failure → 0; all f2p → 1; else the fraction), written where Harbor reads it | `src/taskfactory/templates/grade.py` → `/logs/verifier/reward.txt`; `tests/test_grade.py`; `validation/*/{nop,oracle}/verifier__grading.json` |
| 5 | nop = 0.0 and oracle = 1.0 for every task | `validation/<task>/validation.json` and `validation/<task>/{nop,oracle}/{verifier__reward.txt,result.json,harbor-cli.log}` for all 6 tasks; summary table in `runs/20261201T160417Z/report.md` |
| 6 | Features do not exist upstream (later releases, main, PRs); check recorded | `src/taskfactory/novelty.py`; `tasks/*/task.toml` → `[metadata.novelty_check]` (refs searched, source hits, PR hits); two candidates rejected for existing upstream (`runs/20261201T160417Z/report.md`, "Proposal decisions") |
| 7a | ≥ 5 tasks that differ in behaviour, across parts of click | 6 tasks: ParamType, option constraints, help formatting, command groups, value sources, shell completion (`README.md` table, `docs/TECHNICAL.md` §3) |
| 7b | Similarity check stored in the run report; near-duplicates rejected | `src/taskfactory/similarity.py`; `runs/20261201T160417Z/report.md` "Similarity check" matrix and "Proposal decisions" (`duration-type` and `default-subcommand` rejected as near-duplicates); fingerprint in each `task.toml` |

## Pipeline and deliverables

| Item | Evidence |
|---|---|
| Stages `tf prepare/mine/propose/build/package/validate/mutate/run`, each rerunnable | `src/taskfactory/cli.py` and one module per stage |
| Build: worktree, max 4 repair loops, tests pass with the patch and fail without | `src/taskfactory/build.py`; `tests/test_build.py` (repair and give-up paths) |
| Validate: nop/oracle logs and rewards in `validation/<task>/`; failures sent back to build | `src/taskfactory/validate.py`, `pipeline.process_task` |
| Mutate: ≥ 5 deliberate breakages, kill rate reported, tests regenerated below 80% | `src/taskfactory/mutate.py`; `validation/*/mutation.json` |
| `tf run --count N` with report.md/report.json (tasks, rewards, mutation scores, repair loops, tokens, wall time, failures) | `runs/20261201T160417Z/report.md`, `runs/20261201T160417Z/report.json` |
| LLM: Groq API (the user's choice; it replaces the Anthropic API named in the brief), `TF_MODEL` / `GROQ_API_KEY` from env or the gitignored `.env`, pydantic-validated JSON, retry on schema failure, prompts and responses logged | `src/taskfactory/llm.py`; `tests/test_llm.py`; `runs/20261201T160417Z/llm/` |
| LLM claims checked by code | `propose.validate_claims`, `novelty.py`, `build.apply_edits` / `verify` / `leak_problems`, `harbor lint` |
| README with `make setup` / `make demo`, prerequisites, how to reproduce | `README.md`, `Makefile` |
| docs/TECHNICAL.md incl. AI disclosure and manual fixes | `docs/TECHNICAL.md` §4 and §7 |
| Dockerfile for the pipeline (Docker socket mounted) | `Dockerfile`; `make docker-demo` |
| Pipeline unit tests and CI (unit tests plus validating one task) | `tests/`; `.github/workflows/ci.yml` |
| LICENSE (MIT) and NOTICE (click BSD-3-Clause, Harbor) | `LICENSE`, `NOTICE` |
| click's existing tests never modified; no network dependence | patches touch only `src/click/` (`build.apply_edits` rejects other paths); the verifier image keeps pristine tests (`artifacts = ["/app/src"]`); `network_mode = "no-network"` |
