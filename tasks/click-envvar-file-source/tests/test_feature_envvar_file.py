import pytest

import click
from click.core import ParameterSource


def token_cli(**kwargs):
    @click.command()
    @click.option("--token", **kwargs)
    @click.pass_context
    def cli(ctx, token):
        click.echo(repr(token))
        click.echo(ctx.get_parameter_source("token").name)

    return cli


def test_reads_value_from_file(runner, tmp_path):
    secret = tmp_path / "token"
    secret.write_text("s3cr3t\n", encoding="utf-8")
    cli = token_cli(envvar_file="TOKEN_FILE")
    result = runner.invoke(cli, [], env={"TOKEN_FILE": str(secret)})
    assert result.exit_code == 0, result.output
    assert result.output == "'s3cr3t'\nENVIRONMENT\n"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("abc", "abc"),
        ("abc\n", "abc"),
        ("abc\r\n", "abc"),
        ("abc\n\n", "abc\n"),
        ("  abc  \n", "  abc  "),
        ("a b\nc\n", "a b\nc"),
        ("abc\r", "abc\r"),
    ],
)
def test_only_one_trailing_line_ending_removed(runner, tmp_path, content, expected):
    f = tmp_path / "value"
    f.write_bytes(content.encode("utf-8"))
    cli = token_cli(envvar_file="TOKEN_FILE")
    result = runner.invoke(cli, [], env={"TOKEN_FILE": str(f)})
    assert result.output.splitlines()[0] == repr(expected)


def test_command_line_wins(runner, tmp_path):
    f = tmp_path / "t"
    f.write_text("from-file")
    cli = token_cli(envvar="TOKEN", envvar_file="TOKEN_FILE")
    result = runner.invoke(cli, ["--token", "cli"], env={"TOKEN_FILE": str(f)})
    assert result.output == "'cli'\nCOMMANDLINE\n"


def test_envvar_wins_over_file(runner, tmp_path):
    f = tmp_path / "t"
    f.write_text("from-file")
    cli = token_cli(envvar="TOKEN", envvar_file="TOKEN_FILE")
    env = {"TOKEN": "from-env", "TOKEN_FILE": str(f)}
    assert runner.invoke(cli, [], env=env).output == "'from-env'\nENVIRONMENT\n"

    env = {"TOKEN": "", "TOKEN_FILE": str(f)}
    assert runner.invoke(cli, [], env=env).output == "'from-file'\nENVIRONMENT\n"


def test_auto_envvar_wins_over_file(runner, tmp_path):
    f = tmp_path / "t"
    f.write_text("from-file")
    cli = token_cli(envvar_file="TOKEN_FILE")
    result = runner.invoke(
        cli, [], auto_envvar_prefix="APP",
        env={"APP_TOKEN": "auto", "TOKEN_FILE": str(f)},
    )
    assert result.output == "'auto'\nENVIRONMENT\n"


def test_file_wins_over_default_map_and_default(runner, tmp_path):
    f = tmp_path / "t"
    f.write_text("from-file")
    cli = token_cli(envvar_file="TOKEN_FILE", default="dflt")
    result = runner.invoke(
        cli, [], env={"TOKEN_FILE": str(f)}, default_map={"token": "mapped"}
    )
    assert result.output == "'from-file'\nENVIRONMENT\n"


def test_unset_or_empty_variable_falls_through(runner):
    cli = token_cli(envvar_file="TOKEN_FILE", default="dflt")
    assert runner.invoke(cli, []).output == "'dflt'\nDEFAULT\n"
    result = runner.invoke(cli, [], env={"TOKEN_FILE": ""})
    assert result.output == "'dflt'\nDEFAULT\n"


def test_empty_file_falls_through(runner, tmp_path):
    for content in ("", "\n", "\r\n"):
        f = tmp_path / "empty"
        f.write_bytes(content.encode())
        cli = token_cli(envvar_file="TOKEN_FILE", default="dflt")
        result = runner.invoke(cli, [], env={"TOKEN_FILE": str(f)},
                               default_map=None)
        assert result.output == "'dflt'\nDEFAULT\n", repr(content)


def test_empty_file_falls_through_to_default_map(runner, tmp_path):
    f = tmp_path / "empty"
    f.write_text("")
    cli = token_cli(envvar_file="TOKEN_FILE")
    result = runner.invoke(cli, [], env={"TOKEN_FILE": str(f)},
                           default_map={"token": "mapped"})
    assert result.output == "'mapped'\nDEFAULT_MAP\n"


def test_sequence_first_non_empty_variable_wins(runner, tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.write_text("A")
    b.write_text("B")
    cli = token_cli(envvar_file=["FIRST_FILE", "SECOND_FILE"])
    env = {"FIRST_FILE": "", "SECOND_FILE": str(b)}
    assert runner.invoke(cli, [], env=env).output.startswith("'B'\n")
    env = {"FIRST_FILE": str(a), "SECOND_FILE": str(b)}
    assert runner.invoke(cli, [], env=env).output.startswith("'A'\n")


def test_missing_file_is_an_error(runner, tmp_path):
    missing = tmp_path / "nope"
    cli = token_cli(envvar_file="TOKEN_FILE")
    result = runner.invoke(cli, [], env={"TOKEN_FILE": str(missing)})
    assert result.exit_code == 2
    assert (
        f"Error: Invalid value for '--token': Could not read file '{missing}' given"
        " by environment variable 'TOKEN_FILE'." in result.output
    )


def test_directory_is_an_error(runner, tmp_path):
    cli = token_cli(envvar_file=("A_FILE", "TOKEN_FILE"))
    result = runner.invoke(cli, [], env={"TOKEN_FILE": str(tmp_path)})
    assert result.exit_code == 2
    assert f"Could not read file '{tmp_path}' given by environment variable" \
        " 'TOKEN_FILE'." in result.output


def test_invalid_utf8_is_an_error(runner, tmp_path):
    f = tmp_path / "bin"
    f.write_bytes(b"\xff\xfe\xfa")
    cli = token_cli(envvar_file="TOKEN_FILE")
    result = runner.invoke(cli, [], env={"TOKEN_FILE": str(f)})
    assert result.exit_code == 2
    assert "Could not read file" in result.output


def test_error_not_raised_when_value_given(runner, tmp_path):
    cli = token_cli(envvar_file="TOKEN_FILE")
    result = runner.invoke(cli, ["--token", "x"], env={"TOKEN_FILE": str(tmp_path / "no")})
    assert result.exit_code == 0
    assert result.output == "'x'\nCOMMANDLINE\n"


def test_type_conversion_applies(runner, tmp_path):
    f = tmp_path / "port"
    f.write_text("8080\n")

    @click.command()
    @click.option("--port", type=int, envvar_file="PORT_FILE")
    def cli(port):
        click.echo(repr(port))

    assert runner.invoke(cli, [], env={"PORT_FILE": str(f)}).output == "8080\n"
    f.write_text("abc")
    result = runner.invoke(cli, [], env={"PORT_FILE": str(f)})
    assert result.exit_code == 2
    assert "Invalid value for '--port': 'abc' is not a valid integer." in result.output


def test_multiple_values_are_split(runner, tmp_path):
    f = tmp_path / "tags"
    f.write_text("a b\tc\n")

    @click.command()
    @click.option("--tag", multiple=True, envvar_file="TAGS_FILE")
    def cli(tag):
        click.echo(repr(tag))

    assert runner.invoke(cli, [], env={"TAGS_FILE": str(f)}).output == "('a', 'b', 'c')\n"


def test_nargs_values_are_split(runner, tmp_path):
    f = tmp_path / "pt"
    f.write_text("1 2\n")

    @click.command()
    @click.option("--point", nargs=2, type=int, envvar_file="PT_FILE")
    def cli(point):
        click.echo(repr(point))

    assert runner.invoke(cli, [], env={"PT_FILE": str(f)}).output == "(1, 2)\n"


@pytest.mark.parametrize(("content", "expected"), [("1\n", True), ("false\n", False)])
def test_flag_from_file(runner, tmp_path, content, expected):
    f = tmp_path / "flag"
    f.write_text(content)

    @click.command()
    @click.option("--debug", is_flag=True, envvar_file="DEBUG_FILE")
    def cli(debug):
        click.echo(repr(debug))

    assert runner.invoke(cli, [], env={"DEBUG_FILE": str(f)}).output == f"{expected!r}\n"


def test_argument_supports_envvar_file(runner, tmp_path):
    f = tmp_path / "name"
    f.write_text("world\n")

    @click.command()
    @click.argument("name", envvar_file="NAME_FILE")
    def cli(name):
        click.echo(f"hello {name}")

    assert runner.invoke(cli, [], env={"NAME_FILE": str(f)}).output == "hello world\n"


def test_attribute_and_resolver(tmp_path, monkeypatch):
    assert click.Option(["--x"]).envvar_file is None
    opt = click.Option(["--x"], envvar_file="X_FILE")
    assert opt.envvar_file == "X_FILE"

    f = tmp_path / "x"
    f.write_text("v\n")
    monkeypatch.setenv("X_FILE", str(f))
    ctx = click.Context(click.Command("c", params=[opt]))
    assert opt.resolve_envvar_file_value(ctx) == "v"
    assert ParameterSource.ENVIRONMENT.name == "ENVIRONMENT"


def test_unreadable_file_ignored_during_completion(tmp_path, monkeypatch):
    from click.shell_completion import ShellComplete

    @click.command()
    @click.option("--token", envvar_file="TOKEN_FILE")
    @click.option("--other")
    def cli(token, other):
        pass

    monkeypatch.setenv("TOKEN_FILE", str(tmp_path / "missing"))
    comp = ShellComplete(cli, {}, "cli", "_CLI_COMPLETE")
    assert [c.value for c in comp.get_completions([], "--o")] == ["--other"]
