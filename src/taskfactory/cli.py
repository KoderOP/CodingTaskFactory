"""The ``tf`` command. Each step of the pipeline is its own subcommand."""

from __future__ import annotations

import argparse
import json
import sys

from .config import paths
from .context import RunContext
from .util import load_dotenv, setup_logging


def main(argv: list[str] | None = None) -> int:
    from .llm import LLMError

    try:
        return _main(argv)
    except LLMError as e:
        print(f"tf: LLM error: {e}", file=sys.stderr)
        return 2


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tf", description="Coding Task Factory for pallets/click")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--run-id", help="reuse/name the runs/<id> directory")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("prepare", help="clone click, build base image, collect tests")
    s.add_argument("--tag", help="release tag (default: latest stable)")
    sub.add_parser("mine", help="static analysis -> repo map JSON")
    sub.add_parser("models", help="list model ids the configured LLM key can use")
    s = sub.add_parser("propose", help="LLM proposes candidate features")
    s.add_argument("--count", type=int, default=5)
    s.add_argument("--candidates", type=int)
    s.add_argument("--offline", action="store_true", help="skip GitHub PR search")
    s = sub.add_parser("build", help="LLM writes instruction, patch, tests; verify + repair")
    s.add_argument("id")
    s.add_argument("--resume", action="store_true",
                   help="continue repairing the last failed attempt (fresh loop budget)")
    s.add_argument("--from-run", help="take the proposal from runs/<id>/proposals.json "
                   "(default: current run, then newest run of the same kind)")
    s = sub.add_parser("package", help="emit the Harbor task folder")
    s.add_argument("id")
    s.add_argument("--no-lint", action="store_true")
    s.add_argument("--name", help="task folder suffix (default: the proposal id)")
    s = sub.add_parser("validate", help="harbor nop/oracle runs")
    s.add_argument("id", nargs="?")
    s.add_argument("--all", action="store_true")
    s = sub.add_parser("mutate", help="mutation testing of the feature tests")
    s.add_argument("id", nargs="?")
    s.add_argument("--all", action="store_true")
    s = sub.add_parser("improve-tests",
                       help="regenerate tests of a task whose mutation score is below the bar")
    s.add_argument("id", help="task folder in tasks/ (e.g. click-byte-size-type)")
    s.add_argument("--attempts", type=int, default=2)
    s.add_argument("--build-id", help="build id if it differs from the folder name")
    s.add_argument("--skip-validate", action="store_true")
    s = sub.add_parser("run", help="end to end")
    s.add_argument("--count", type=int, default=5)
    s.add_argument("--candidates", type=int)
    s.add_argument("--fresh", action="store_true", help="re-run prepare even if cached")
    s.add_argument("--skip-validate", action="store_true")
    s.add_argument("--offline", action="store_true")

    a = ap.parse_args(argv)
    setup_logging(a.verbose)
    # API keys live in the .env file at the repo root (never committed).
    load_dotenv(paths().root / ".env")
    rc = RunContext.create(a.run_id)

    if a.cmd == "prepare":
        from .prepare import prepare
        out = prepare(rc.p, a.tag).model_dump()
    elif a.cmd == "models":
        from .llm import LLM

        llm = LLM(rc.run_dir / "llm", listing=True)
        out = {"backend": llm.backend, "configured_model": llm.model or None,
               "models": llm.list_models()}
    elif a.cmd == "mine":
        from .mine import mine
        m = mine(rc.p)
        out = {k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in m.items()}
    elif a.cmd == "propose":
        from .propose import propose
        r = propose(rc, a.count, a.candidates, offline=a.offline)
        out = {"selected": r["selected"],
               "verdicts": {k: v["status"] for k, v in r["verdicts"].items()}}
    elif a.cmd == "build":
        from .build import build
        out = build(rc, a.id, resume=a.resume, from_run=a.from_run)
        out.pop("history", None)
    elif a.cmd == "package":
        from .package import package
        out = {"task_dir": str(package(rc, a.id, lint=not a.no_lint, name=a.name))}
    elif a.cmd in ("validate", "mutate"):
        from .mutate import run_mutation
        from .validate import task_dirs, validate_task
        if not a.id and not a.all:
            ap.error(f"{a.cmd}: give a task id or --all")
        fn = validate_task if a.cmd == "validate" else run_mutation
        results = [fn(rc, d) for d in task_dirs(rc, a.id, a.all)]
        key = "passed"
        out = {r["task"]: {k: r[k] for k in r if k in (key, "nop_reward", "oracle_reward",
                                                       "kill_rate", "total")} for r in results}
        print(json.dumps(out, indent=2))
        return 0 if all(r[key] for r in results) else 1
    elif a.cmd == "improve-tests":
        from .pipeline import improve_tests
        from .validate import task_dirs

        r = improve_tests(rc, task_dirs(rc, a.id, False)[0], a.attempts, a.build_id,
                          a.skip_validate)
        print(json.dumps(r, indent=2, default=str))
        return 0 if r["passed"] else 1
    elif a.cmd == "run":
        from .pipeline import run_all
        r = run_all(rc, a.count, a.candidates, reuse=not a.fresh,
                    skip_validate=a.skip_validate, offline=a.offline)
        print(f"report: {rc.run_dir / 'report.md'}")
        return 0 if r["accepted"] >= a.count else 1
    else:  # pragma: no cover
        ap.error(a.cmd)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
