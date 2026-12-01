# tracii-task-factory: a coding task factory for pallets/click

This is an automated pipeline that reads a local clone of
[pallets/click](https://github.com/pallets/click) at a pinned release and
produces **Harbor 0.25 task packages**. Each package is a realistic
new-feature or behaviour-change task for evaluating AI coding agents. It is a
submission for the Innodata AI Hackathon, Track 1.

- Base: click **8.5.1** at `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`. It is
  the latest stable release, and its suite is green in Docker: 2434 passed.
- Six validated tasks in [`tasks/`](tasks/). Each scores **nop = 0.0** and
  **oracle = 1.0** under Harbor, and its feature tests kill at least 80% of
  mutants.
- Design, assumptions and AI disclosure: [docs/TECHNICAL.md](docs/TECHNICAL.md).
  What Harbor actually expects: [docs/HARBOR_NOTES.md](docs/HARBOR_NOTES.md).

## Prerequisites

- **Docker** running, with access to the daemon (`docker info` works).
- **Python ≥ 3.12** (Harbor 0.25 needs it; the pipeline itself supports 3.11+).
- **git**. The `gh` CLI is optional: the novelty check uses it for GitHub PR
  search and falls back to the public REST API.
- **Harbor 0.25.x**, installed by `make setup` (`pip install "harbor==0.25.*"`).
- Network access for `make setup` (clone click, pull the Python image, pip).
  Tasks need no network at test time.
- Only for *generating new* tasks with the API: `ANTHROPIC_API_KEY` and
  `TF_MODEL` (for example `claude-opus-5-5`).

## One-command setup and demo

```bash
make setup   # venv + taskfactory + harbor 0.25.x; tf prepare: clone click 8.5.1,
             # build the base image, collect and run click's suite (must be green)
make demo    # tf run --count 6 with the replay LLM backend: reproduces the six
             # committed tasks end to end (propose -> build -> package -> Harbor
             # nop/oracle -> mutation testing) and writes runs/<ts>/report.md
```

`make demo` needs no API key. It replays the recorded LLM responses in
[`fixtures/llm/`](fixtures/llm/) (see TECHNICAL.md §4) through the real
pipeline. It takes about 20 minutes on 2 CPUs, mostly Harbor container builds.

To generate **new** tasks with the Anthropic API:

```bash
export ANTHROPIC_API_KEY=...  TF_MODEL=claude-opus-5-5
make generate                 # tf run --count 6 --candidates 10
```

The same pipeline in a container, with the Docker socket mounted:

```bash
make docker-demo
# or, explicitly:
docker build -t tracii-task-factory .
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD":"$PWD" -w "$PWD" tracii-task-factory sh -c "tf prepare && tf validate --all"
```

## Reproducing each sample task

Every task can be checked directly with Harbor, with no pipeline needed:

```bash
harbor run -p tasks/click-byte-size-type -a nop    -k 1 -o jobs/nop    --no-delete -y   # reward 0.0
harbor run -p tasks/click-byte-size-type -a oracle -k 1 -o jobs/oracle --no-delete -y   # reward 1.0
```

Or with the pipeline, which saves logs and rewards into `validation/<task>/`:

```bash
.venv/bin/tf validate --all          # nop + oracle for every task in tasks/
.venv/bin/tf mutate --all            # mutation testing -> validation/<task>/mutation.json
.venv/bin/tf validate click-command-aliases   # a single task
```

| task | area | what the agent must build |
|---|---|---|
| [click-byte-size-type](tasks/click-byte-size-type) | ParamType | `click.ByteSize`: `10K`, `1.5MiB`, `2 GB` → bytes, with bounds and exact errors |
| [click-option-conflicts-requires](tasks/click-option-conflicts-requires) | option constraints | `Option(conflicts_with=..., requires=...)` driven by parameter source |
| [click-option-help-groups](tasks/click-option-help-groups) | help formatting | `Option(help_group=...)`: custom help sections |
| [click-command-aliases](tasks/click-command-aliases) | command groups | `Command(aliases=...)`: resolution, help listing, conflicts |
| [click-envvar-file-source](tasks/click-envvar-file-source) | value sources | `Parameter(envvar_file=...)`: the `*_FILE` secrets convention |
| [click-complete-deprecated](tasks/click-complete-deprecated) | shell completion | behaviour change: hide deprecated items, `Context(complete_deprecated=...)` |

## Pipeline stages

Each stage is a separate module and can be rerun on its own:

```
tf prepare            clone click, check out the tag, build the base image, collect tests, require green
tf mine               AST repo map -> .cache/state/repo_map.json (LLM context)
tf propose --count N  LLM candidates -> claim checks, upstream novelty search, near-duplicate rejection
tf build <id>         LLM instruction + edits + tests -> verified in a worktree (max 4 repair loops)
tf package <id>       Harbor task folder + harbor lint
tf validate <id|--all>  harbor nop / oracle -> validation/<task>/
tf mutate <id|--all>  mutants of the reference patch -> kill rate (tests regenerated below 80%)
tf run --count N      all stages + runs/<ts>/report.md and report.json
```

## Repository layout

```
src/taskfactory/        pipeline package (CLI `tf`); templates/ holds the Harbor scripts
fixtures/llm/           recorded LLM responses for the replay backend
tasks/                  final task packages (each task.toml carries base_commit)
validation/             per task: nop/ and oracle/ logs + rewards, validation.json, mutation.json
runs/<ts>/              run report (report.md/json), events, LLM prompt/response logs
docs/                   TECHNICAL.md, HARBOR_NOTES.md, CHECKLIST.md
tests/                  pipeline unit tests (pytest)
tools/export_fixture.py authoring helper (worktree diff -> BuildOutput JSON)
```

## Licence

MIT, see [LICENSE](LICENSE). The task packages contain patches and tests
against click, which is BSD-3-Clause. See [NOTICE](NOTICE) for credits to
click and Harbor.
