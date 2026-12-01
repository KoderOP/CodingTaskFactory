import pytest

import click


def make_cli(**kwargs):
    json_kw = kwargs.get("json", {})
    yaml_kw = kwargs.get("yaml", {})
    out_kw = kwargs.get("output", {})

    @click.command()
    @click.option("-j", "--json", "as_json", is_flag=True, **json_kw)
    @click.option("--yaml", "as_yaml", is_flag=True, **yaml_kw)
    @click.option("-o", "--output", **out_kw)
    def cli(as_json, as_yaml, output):
        click.echo(f"json={as_json} yaml={as_yaml} output={output}")

    return cli


def test_conflict_rejected(runner):
    cli = make_cli(json={"conflicts_with": ["as_yaml"]})
    result = runner.invoke(cli, ["--json", "--yaml"])
    assert result.exit_code == 2
    assert "Error: Option '--json' cannot be used together with option '--yaml'." in (
        result.output
    )
    assert "Usage:" in result.output


def test_conflict_is_symmetric_when_declared_once(runner):
    cli = make_cli(json={"conflicts_with": "as_yaml"})
    result = runner.invoke(cli, ["--yaml", "-j"])
    assert result.exit_code == 2
    # The option that declares the constraint is named first.
    assert "Option '--json' cannot be used together with option '--yaml'." in (
        result.output
    )


def test_conflicting_options_alone_are_fine(runner):
    cli = make_cli(json={"conflicts_with": ["as_yaml"]})
    assert runner.invoke(cli, ["--json"]).output == "json=True yaml=False output=None\n"
    assert runner.invoke(cli, ["--yaml"]).output == "json=False yaml=True output=None\n"
    assert runner.invoke(cli, []).output == "json=False yaml=False output=None\n"


def test_requires_missing(runner):
    cli = make_cli(json={"requires": ["output"]})
    result = runner.invoke(cli, ["--json"])
    assert result.exit_code == 2
    assert "Error: Option '--json' requires option '--output'." in result.output


def test_requires_satisfied(runner):
    cli = make_cli(json={"requires": "output"})
    result = runner.invoke(cli, ["--json", "-o", "x.txt"])
    assert result.exit_code == 0, result.output
    assert result.output == "json=True yaml=False output=x.txt\n"


def test_requires_not_checked_when_option_absent(runner):
    cli = make_cli(json={"requires": ["output"]})
    result = runner.invoke(cli, [])
    assert result.exit_code == 0, result.output


def test_default_does_not_count_as_provided(runner):
    cli = make_cli(
        json={"conflicts_with": ["output"]},
        output={"default": "out.txt"},
    )
    result = runner.invoke(cli, ["--json"])
    assert result.exit_code == 0, result.output
    assert result.output == "json=True yaml=False output=out.txt\n"


def test_default_does_not_satisfy_requires(runner):
    cli = make_cli(json={"requires": ["output"]}, output={"default": "out.txt"})
    result = runner.invoke(cli, ["--json"])
    assert result.exit_code == 2
    assert "Option '--json' requires option '--output'." in result.output


def test_default_map_does_not_count(runner):
    cli = make_cli(json={"conflicts_with": ["output"], "requires": []})
    result = runner.invoke(cli, ["--json"], default_map={"output": "from-map"})
    assert result.exit_code == 0, result.output
    assert result.output == "json=True yaml=False output=from-map\n"

    cli = make_cli(json={"requires": ["output"]})
    result = runner.invoke(cli, ["--json"], default_map={"output": "from-map"})
    assert result.exit_code == 2
    assert "requires option '--output'" in result.output


def test_environment_counts_as_provided(runner):
    cli = make_cli(
        json={"conflicts_with": ["output"]}, output={"envvar": "OUT_FILE"}
    )
    result = runner.invoke(cli, ["--json"], env={"OUT_FILE": "env.txt"})
    assert result.exit_code == 2
    assert "Option '--json' cannot be used together with option '--output'." in (
        result.output
    )

    cli = make_cli(json={"requires": ["output"]}, output={"envvar": "OUT_FILE"})
    result = runner.invoke(cli, ["--json"], env={"OUT_FILE": "env.txt"})
    assert result.exit_code == 0, result.output


def test_environment_on_declaring_option_triggers_check(runner):
    cli = make_cli(json={"requires": ["output"], "envvar": "AS_JSON"})
    result = runner.invoke(cli, [], env={"AS_JSON": "1"})
    assert result.exit_code == 2
    assert "Option '--json' requires option '--output'." in result.output


def test_prompt_counts_as_provided(runner):
    @click.command()
    @click.option("--name", prompt=True, conflicts_with=["nick"])
    @click.option("--nick")
    def cli(name, nick):
        click.echo(f"{name} {nick}")

    result = runner.invoke(cli, ["--nick", "bo"], input="alice\n")
    assert result.exit_code == 2
    assert "Option '--name' cannot be used together with option '--nick'." in (
        result.output
    )


def test_conflicts_checked_before_requires(runner):
    cli = make_cli(json={"conflicts_with": ["as_yaml"], "requires": ["output"]})
    result = runner.invoke(cli, ["--json", "--yaml"])
    assert result.exit_code == 2
    assert "cannot be used together with option '--yaml'" in result.output
    assert "requires" not in result.output


def test_first_violation_in_declaration_order(runner):
    @click.command()
    @click.option("--a", is_flag=True, requires=["c"])
    @click.option("--b", is_flag=True, conflicts_with=["a"])
    @click.option("--c")
    def cli(a, b, c):
        pass

    result = runner.invoke(cli, ["--b", "--a"])
    assert result.exit_code == 2
    assert "Option '--a' requires option '--c'." in result.output


def test_short_only_option_uses_short_flag(runner):
    @click.command()
    @click.option("-q", "quiet", is_flag=True, conflicts_with="verbose")
    @click.option("-v", "--verbose", "verbose", is_flag=True)
    def cli(quiet, verbose):
        pass

    result = runner.invoke(cli, ["-q", "-v"])
    assert result.exit_code == 2
    assert "Option '-q' cannot be used together with option '--verbose'." in (
        result.output
    )


def test_unknown_name_raises_type_error(runner):
    cli = make_cli(json={"conflicts_with": ["yml"]})
    result = runner.invoke(cli, [])
    assert isinstance(result.exception, TypeError)
    assert str(result.exception) == (
        "Option '--json' refers to unknown option 'yml' in 'conflicts_with'."
    )

    cli = make_cli(output={"requires": ["nothing"]})
    result = runner.invoke(cli, ["--json"])
    assert isinstance(result.exception, TypeError)
    assert str(result.exception) == (
        "Option '--output' refers to unknown option 'nothing' in 'requires'."
    )


def test_self_reference_raises_type_error(runner):
    cli = make_cli(json={"requires": ["as_json"]})
    result = runner.invoke(cli, [])
    assert isinstance(result.exception, TypeError)
    assert "refers to unknown option 'as_json' in 'requires'" in str(
        result.exception
    )


def test_argument_name_is_not_an_option(runner):
    @click.command()
    @click.option("--force", is_flag=True, requires=["path"])
    @click.argument("path", required=False)
    def cli(force, path):
        pass

    result = runner.invoke(cli, ["--force", "x"])
    assert isinstance(result.exception, TypeError)
    assert "refers to unknown option 'path' in 'requires'" in str(result.exception)


def test_attributes_normalised_to_lists():
    opt = click.Option(["--json"], is_flag=True, conflicts_with="yaml", requires=("a", "b"))
    assert opt.conflicts_with == ["yaml"]
    assert opt.requires == ["a", "b"]

    plain = click.Option(["--x"])
    assert plain.conflicts_with == []
    assert plain.requires == []


def test_group_options_are_checked(runner):
    @click.group()
    @click.option("--debug", is_flag=True, conflicts_with=["quiet"])
    @click.option("--quiet", is_flag=True)
    def cli(debug, quiet):
        pass

    @cli.command()
    def run():
        click.echo("ran")

    result = runner.invoke(cli, ["--debug", "--quiet", "run"])
    assert result.exit_code == 2
    assert "Option '--debug' cannot be used together with option '--quiet'." in (
        result.output
    )
    assert runner.invoke(cli, ["--debug", "run"]).output == "ran\n"


def test_help_is_not_blocked(runner):
    cli = make_cli(json={"requires": ["output"]})
    result = runner.invoke(cli, ["--json", "--help"])
    assert result.exit_code == 0
    assert "--json" in result.output


@pytest.mark.parametrize("args", [["--json", "--yaml"], ["--json"]])
def test_not_enforced_during_completion(args):
    from click.shell_completion import ShellComplete

    cli = make_cli(json={"conflicts_with": ["as_yaml"], "requires": ["output"]})
    comp = ShellComplete(cli, {}, "cli", "_CLI_COMPLETE")
    names = [c.value for c in comp.get_completions(args, "--o")]
    assert names == ["--output"]
