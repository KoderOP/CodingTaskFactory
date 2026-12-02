"""Build-time pytest plugin (not shipped in tasks): attach what click printed.

Wraps ``click.testing.CliRunner.invoke`` so that, when a test fails, its
report gets a "click output" section with the exit code, exception and output
of the CLI invocations it made. The task factory feeds this back to the LLM
so it can see e.g. ``Error: Missing command.`` instead of ``SystemExit: 2``.
"""

import pytest

_calls = []


@pytest.fixture(autouse=True)
def _tf_record_click_output(monkeypatch):
    import click.testing

    real = click.testing.CliRunner.invoke
    _calls.clear()

    def invoke(self, *args, **kwargs):
        result = real(self, *args, **kwargs)
        argv = args[1] if len(args) > 1 else kwargs.get("args")
        _calls.append(
            f"$ cli {argv!r} -> exit {result.exit_code}, "
            f"exception {type(result.exception).__name__ if result.exception else None}\n"
            f"{result.output[-800:]}"
        )
        return result

    monkeypatch.setattr(click.testing.CliRunner, "invoke", invoke)
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call" and report.failed and _calls:
        report.sections.append(("click output", "\n".join(_calls[-3:])))
