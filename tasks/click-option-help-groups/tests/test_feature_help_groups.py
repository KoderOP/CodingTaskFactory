import pytest

import click


def test_grouped_sections_after_options(runner):
    @click.command()
    @click.option("--host", help_group="Network", help="Server host.")
    @click.option("-v", "--verbose", is_flag=True, help="Be loud.")
    @click.option("--port", type=int, help_group="Network", help="Server port.")
    @click.option("--user", help_group="Auth", help="User name.")
    def cli(**kwargs):
        pass

    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert result.output == (
        "Usage: cli [OPTIONS]\n"
        "\n"
        "Options:\n"
        "  -v, --verbose  Be loud.\n"
        "  --help         Show this message and exit.\n"
        "\n"
        "Network:\n"
        "  --host TEXT     Server host.\n"
        "  --port INTEGER  Server port.\n"
        "\n"
        "Auth:\n"
        "  --user TEXT  User name.\n"
    )


def test_group_order_is_first_appearance(runner):
    @click.command()
    @click.option("--b1", help_group="Beta")
    @click.option("--a1", help_group="Alpha")
    @click.option("--b2", help_group="Beta")
    def cli(**kwargs):
        pass

    out = runner.invoke(cli, ["--help"]).output
    assert out.index("Beta:") < out.index("Alpha:")
    beta = out[out.index("Beta:") : out.index("Alpha:")]
    assert "--b1" in beta and "--b2" in beta
    assert "--a1" not in beta


def test_commands_section_comes_last_for_groups(runner):
    @click.group()
    @click.option("--host", help_group="Network")
    def cli(host):
        pass

    @cli.command()
    def run():
        """Run it."""

    out = runner.invoke(cli, ["--help"]).output
    assert out.index("Options:") < out.index("Network:") < out.index("Commands:")
    assert out.endswith("Commands:\n  run  Run it.\n")


def test_no_default_section_when_everything_is_grouped():
    @click.command(add_help_option=False)
    @click.option("--host", help_group="Network")
    def cli(host):
        pass

    ctx = click.Context(cli, info_name="cli")
    assert cli.get_help(ctx) == "Usage: cli [OPTIONS]\n\nNetwork:\n  --host TEXT"


def test_help_option_stays_in_default_section(runner):
    @click.command()
    @click.option("--host", help_group="Network")
    def cli(host):
        pass

    out = runner.invoke(cli, ["--help"]).output
    assert "Options:\n  --help  Show this message and exit.\n" in out
    assert out.index("Options:") < out.index("Network:")


def test_hidden_options_are_not_listed(runner):
    @click.command()
    @click.option("--secret", hidden=True, help_group="Auth")
    @click.option("--token", hidden=True, help_group="Tokens")
    @click.option("--user", help_group="Auth")
    def cli(**kwargs):
        pass

    out = runner.invoke(cli, ["--help"]).output
    assert "Auth:\n  --user TEXT\n" in out
    assert "--secret" not in out
    assert "Tokens:" not in out


def test_group_named_options_merges_into_default(runner):
    @click.command()
    @click.option("--a", help_group="Options", help="A.")
    @click.option("--b", help_group="Extra", help="B.")
    @click.option("--c", help="C.")
    def cli(**kwargs):
        pass

    out = runner.invoke(cli, ["--help"]).output
    assert out.count("Options:") == 1
    assert (
        "Options:\n"
        "  --a TEXT  A.\n"
        "  --c TEXT  C.\n"
        "  --help    Show this message and exit.\n"
    ) in out
    assert "Extra:\n  --b TEXT  B.\n" in out


def test_arguments_section_unaffected(runner):
    @click.command()
    @click.argument("src", help="Source.")
    @click.option("--force", is_flag=True, help_group="Danger", help="Overwrite.")
    def cli(src, force):
        pass

    out = runner.invoke(cli, ["--help"]).output
    assert out.index("Positional arguments:") < out.index("Options:")
    assert out.index("Options:") < out.index("Danger:")
    assert "Danger:\n  --force  Overwrite.\n" in out


def test_attribute_default_and_value():
    assert click.Option(["--x"]).help_group is None
    assert click.Option(["--x"], help_group="Net").help_group == "Net"


@pytest.mark.parametrize("bad", ["", "   ", 3])
def test_invalid_help_group(bad):
    with pytest.raises(ValueError, match=r"^'help_group' must be a non-empty string\.$"):
        click.Option(["--x"], help_group=bad)


def test_decorator_passes_help_group():
    @click.command()
    @click.option("--x", help_group="Net")
    def cli(x):
        pass

    assert cli.params[0].help_group == "Net"


def test_group_title_used_verbatim(runner):
    @click.command()
    @click.option("--x", help_group="Output formatting")
    def cli(x):
        pass

    out = runner.invoke(cli, ["--help"]).output
    assert "\nOutput formatting:\n  --x TEXT\n" in out


def test_parsing_is_unaffected(runner):
    @click.command()
    @click.option("--host", help_group="Network", default="localhost")
    @click.option("--port", type=int, help_group="Network", default=80)
    def cli(host, port):
        click.echo(f"{host}:{port}")

    result = runner.invoke(cli, ["--port", "8080"])
    assert result.output == "localhost:8080\n"
