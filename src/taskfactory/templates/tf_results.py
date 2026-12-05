"""Tiny pytest plugin that saves the result of every test to a JSON file.

Turned on with ``-p tf_results``. Writes ``{test name: passed/failed/skipped}``
to the file named in the TF_RESULTS environment variable. A test only counts
as passed if its setup, the test itself and its cleanup all worked.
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
