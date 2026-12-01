# Harbor 0.25.x notes

What the installed Harbor actually expects, established by reading the
package before generating anything. Every task in `tasks/` follows this.

- Installed: `pip install "harbor==0.25.*"` gives **harbor 0.25.0**. I tested it
  on Python 3.14 in `.venv`; the pipeline image uses Python 3.12.
- Sources read: `harbor/models/task/{paths,config,verifier_mode}.py`,
  `harbor/agents/{oracle,nop}.py`, `harbor/verifier/verifier.py`,
  `harbor/models/trial/paths.py`, `harbor/trial/{single_step,trial,artifact_handler}.py`,
  `harbor/lint/{models,task}.py`, and the `harbor init` templates
  (`harbor/cli/template-task/`).
- CLI checked: `harbor --help`, `harbor run --help`, `harbor init --help`,
  `harbor task init --help`, `harbor lint --help`.

## Task layout (`harbor/models/task/paths.py`)

```
<task>/
  instruction.md          # given to the agent
  task.toml               # TaskConfig, schema_version "1.4"
  environment/Dockerfile  # (or docker-compose.yaml) agent environment
  solution/solve.sh       # oracle entrypoint (solve.sh > solve.bat)
  tests/test.sh           # verifier entrypoint (test.sh > test.bat)
```

`harbor init <org/name> --task` scaffolds exactly these files. With the
default `--verifier-mode separate` it also adds `tests/Dockerfile`.

## Oracle and nop agents

- `OracleAgent` (`agents/oracle.py`) uploads the whole `solution/` directory
  to **`/solution`** in the agent container. It then runs `solve.sh` (chmod'ed
  if needed), with stdout going to `/logs/agent/oracle.txt`. Our `solve.sh` runs
  `git apply /solution/solution.patch` in `/app`.
- `NopAgent` (`agents/nop.py`) does nothing, so it measures the unmodified
  base commit.

## Verifier and reward (`verifier/verifier.py`, `models/trial/paths.py`)

- `tests/` is uploaded to **`/tests`** and `/tests/test.sh` is executed. Its
  stdout is saved as `/logs/verifier/test-stdout.txt`.
- The reward is read from **`/logs/verifier/reward.txt`**, a single float
  (`{"reward": value}`), or from `/logs/verifier/reward.json`, a dict of
  numbers. JSON takes precedence. Empty, non-numeric or non-finite values are
  errors, and so is a missing file ("No reward file found"). Harbor shows that
  case as a null reward.
- Stale reward files are deleted before the verifier runs.
- **What we do:** `tests/grade.py` writes `reward.txt` containing e.g. `1.0`,
  plus a `grading.json` with per-test details (not a reward file).
  `test.sh` always exits 0, and falls back to writing `0.0` if grading
  itself crashes, so a missing reward can only come from an
  infrastructure failure.

## Verifier environment modes (`models/task/verifier_mode.py`, `trial/*.py`)

- `[verifier] environment_mode` is `shared` or `separate`. If omitted,
  Harbor resolves to `separate` when `[verifier.environment]` is given, else
  `shared`.
- **shared:** tests run inside the agent's container after the agent finishes.
- **separate:** the agent container is stopped and a fresh verifier container
  is built, from `tests/Dockerfile` if present, otherwise from
  `environment/`. Only the paths listed in the top-level `artifacts = [...]`
  are copied over from the agent container, and they land at the same paths
  (`ArtifactHandler`).
- `harbor lint` enables the `shared-verifier` rule by default and recommends
  `separate`. `harbor init` also defaults to `separate`.
- **What we do:** `environment_mode = "separate"` with
  `artifacts = ["/app/src"]` and no `tests/Dockerfile`. The verifier is
  therefore rebuilt from the same `environment/Dockerfile`, so click's own
  tests there are pristine. Only the agent's source tree (`/app/src`) is
  carried over, and the agent cannot weaken the grading tests.

## task.toml (`models/task/config.py`)

- Top level: `schema_version`, `artifacts`, `[task]` (name `org/name`,
  version, description, authors, keywords), `[metadata]`, `[verifier]`,
  `[agent]`, `[environment]`, `[solution]`, `steps`, `source`.
- **`[metadata]` is a free-form `dict[str, Any]`.** `repo_url`, `base_commit`,
  `license`, `difficulty`, `category`, the novelty check and the similarity
  fingerprint all live there.
- `--include-standard-metadata` adds `author_name`, `author_email`,
  `difficulty`, `category`, `tags`, `expert_time_estimate_min` and
  `junior_time_estimate_min`. We fill all of them.
- `network_mode` is one of `public`, `no-network` or `allowlist`. It is set
  on `[environment]` as the baseline, and `[agent]` / `[verifier]` can
  override it per phase. Harbor enforces it with an egress-control sidecar
  container.
- `[agent] user` / `[verifier] user`: `None` means the image's default user,
  which is root. The `root-agent` lint rule exists but is not in the default
  set.

## Lint

`harbor lint <task>` runs the default rule set: invalid-task-config,
unknown-config-field, invalid-task-files, shared-verifier, artifact rules,
compose safety rules, unpinned-python-dependency, verifier-runtime-install,
verifier-network-download and agent-image-test-leak. `tf package` runs it on
every task and fails on any finding. All committed tasks lint clean.

## `harbor run` flags used

`harbor run -p <task_dir> -a nop|oracle -k 1 -o <jobs_dir> --no-delete -y`.
All of these flags exist in 0.25.0:

- `-p/--path` is a task or dataset dir;
- `-a/--agent` is the agent;
- `-k/--n-attempts` is the number of attempts;
- `-o/--jobs-dir` is the job output directory;
- `--delete/--no-delete` controls removing the environment after the run;
- `-y/--yes` auto-confirms.

We add `-q` to quiet the progress display.

Per trial, Harbor writes `<jobs>/<timestamp>/<task>__<id>/result.json`.
`verifier_result.rewards.reward` holds the reward and `exception_info` holds
any crash.

## Conflicts between the brief and Harbor, and how they were resolved

1. **Where the tests run.** The brief implies the test runner runs in the
   agent's environment. Harbor 0.25 lints that pattern (`shared-verifier`)
   and recommends a separate verifier. I followed Harbor: separate verifier
   plus `artifacts = ["/app/src"]`. The reward semantics are unchanged.
2. **"Dockerfile clones click".** The Dockerfile does a shallow
   `git fetch --depth 1 <repo> <base_commit>`, which is a clone of exactly one
   commit. That way no later upstream history (which could leak future
   features) exists in the image. The build asserts `HEAD == base_commit`.
3. **"No network at test time".** `[verifier] network_mode = "no-network"`.
   The agent phase keeps Harbor's default `public` baseline, because real
   coding agents (claude-code, codex, ...) must reach their model APIs. Nop
   and oracle never use the network at run time.
4. **"`pip install -e .`".** I used `pip install --no-build-isolation --no-deps -e /app`,
   with the build backend (`flit_core==3.12.0`) and the test dependencies
   pinned to the versions in click's `uv.lock`. Build isolation would fetch
   an unpinned `flit_core` at build time.
5. **click's suite needs `less`.** 24 parametrised pager tests in
   `tests/test_utils/test_echo_via_pager.py` fail on `python:*-slim` images
   without `less`, so the image installs `less`. After that the base suite is
   green: 2434 passed, 25 skipped/xfailed (8.5.1). The 31000 `stress` tests
   are deselected by click's own `addopts`.
6. **`to_info_dict`.** Not a Harbor issue, but a constraint found
   while validating. click's `tests/test_info_dict.py` compares full dicts,
   so adding keys to `Option`/`Command` info dicts breaks pass-to-pass tests.
   Core-class features therefore do not extend `to_info_dict`.
