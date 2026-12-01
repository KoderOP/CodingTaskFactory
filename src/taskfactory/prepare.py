"""Stage 1 - ``tf prepare``.

Clone click, check out the latest stable release tag, build the pinned base
Docker image, collect the full existing test list and confirm it is green.
Results are cached in ``.cache/state``.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from .config import PYTHON_IMAGE, REPO_GIT, REPO_URL, TEMPLATES, TEST_PINS, Paths, base_image
from .docker import run_pytest
from .state import PrepareState
from .util import log, now_iso, run, write_json

STABLE_TAG = re.compile(r"^\d+\.\d+\.\d+$")


def latest_stable_tag(repo: Path) -> str:
    tags = run(["git", "tag", "--list"], cwd=repo).stdout.split()
    stable = [t for t in tags if STABLE_TAG.match(t)]
    if not stable:
        raise RuntimeError("no stable release tags found")
    return max(stable, key=lambda t: tuple(int(x) for x in t.split(".")))


def ensure_clone(p: Paths) -> None:
    if not (p.click / ".git").exists():
        log.info("cloning %s", REPO_GIT)
        run(["git", "clone", "-q", REPO_GIT, str(p.click)], timeout=600)
    else:
        run(["git", "fetch", "-q", "--tags", "origin"], cwd=p.click, timeout=600)


def check_pins(repo: Path) -> None:
    """Fail loudly if click's uv.lock no longer matches the pinned versions."""
    lock = tomllib.loads((repo / "uv.lock").read_text())
    versions = {pkg["name"].replace("-", "_"): pkg.get("version") for pkg in lock["package"]}
    for name, version in TEST_PINS.items():
        if name == "flit_core":
            continue  # build backend, not in uv.lock
        got = versions.get(name)
        if got != version:
            raise RuntimeError(f"uv.lock pins {name}=={got}, taskfactory expects {version}")


def render_dockerfile(base_commit: str) -> str:
    return (TEMPLATES / "Dockerfile.tmpl").read_text().replace("{base_commit}", base_commit)


def build_image(p: Paths, tag: str, base_commit: str) -> str:
    image = base_image(tag)
    ctx = p.cache / "base"
    ctx.mkdir(parents=True, exist_ok=True)
    (ctx / "Dockerfile").write_text(render_dockerfile(base_commit))
    log.info("building %s", image)
    run(["docker", "build", "-q", "-t", image, str(ctx)], timeout=1800)
    return image


def prepare(p: Paths, tag: str | None = None) -> PrepareState:
    p.ensure()
    ensure_clone(p)
    tag = tag or latest_stable_tag(p.click)
    run(["git", "checkout", "-q", "--detach", tag], cwd=p.click)
    base_commit = run(["git", "rev-parse", "HEAD"], cwd=p.click).stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{40}", base_commit)
    log.info("click %s = %s", tag, base_commit)
    check_pins(p.click)

    image = build_image(p, tag, base_commit)

    # Collect-only inside the image: the authoritative list of existing tests.
    collect = run(
        ["docker", "run", "--rm", "--network", "none", image,
         "python", "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q", "tests"],
        check=False, timeout=900,
    )
    collected = [ln for ln in collect.stdout.splitlines() if "::" in ln]
    write_json(p.state / "collected.json", collected)

    # Full run against the pristine checkout baked into the image.
    result = run_pytest(image, p.click)
    failed = sorted(k for k, v in result.outcomes.items() if v == "failed")
    passed = sorted(result.passed())
    skipped = [k for k, v in result.outcomes.items() if v == "skipped"]
    write_json(p.state / "base_results.json", result.outcomes)
    write_json(p.state / "pass_to_pass.json", passed)
    (p.state / "base_pytest.log").write_text(result.output)

    if failed or not passed:
        raise RuntimeError(f"base test suite is not green: {len(failed)} failed: {failed[:5]}")
    missing = set(collected) - set(result.outcomes)
    if missing:
        raise RuntimeError(f"{len(missing)} collected tests produced no outcome")

    state = PrepareState(
        repo_url=REPO_URL,
        tag=tag,
        base_commit=base_commit,
        image=image,
        python_image=PYTHON_IMAGE,
        collected=len(collected),
        passed=len(passed),
        skipped=len(skipped),
        failed=len(failed),
        pass_to_pass_file=str(p.state / "pass_to_pass.json"),
        prepared_at=now_iso(),
    )
    write_json(p.state / "prepare.json", state.model_dump())
    log.info("base suite green: %d passed, %d skipped", len(passed), len(skipped))
    return state
