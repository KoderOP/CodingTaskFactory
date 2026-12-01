"""Minimal pytest plugin: record the outcome of every test node ID as JSON.

Loaded with ``-p tf_results``. Writes ``{node_id: outcome}`` to the path in
the ``TF_RESULTS`` environment variable. A test counts as ``passed`` only if
setup, call and teardown all succeeded.
"""

import json
import os

_outcomes: dict[str, str] = {}


def pytest_runtest_logreport(report):
    current = _outcomes.get(report.nodeid)

    if report.failed:
        _outcomes[report.nodeid] = "failed"
    elif report.skipped:
        if current != "failed":
            _outcomes[report.nodeid] = "skipped"
    elif report.when == "call" and current is None:
        _outcomes[report.nodeid] = "passed"


def pytest_collectreport(report):
    if report.failed:
        _outcomes[f"<collect>::{report.nodeid}"] = "failed"


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("TF_RESULTS")

    if path:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(_outcomes, f, indent=0, sort_keys=True)
