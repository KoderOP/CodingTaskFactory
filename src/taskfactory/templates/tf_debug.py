"""Helper used only while building tasks (not included in them).

When a test fails, this adds what the command-line app actually printed to
the failure report: its exit code and its output. We pass that back to the
AI, so instead of a bare "exit code 2" it sees the real message, such as
"Error: Missing command.", and knows where to look.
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
