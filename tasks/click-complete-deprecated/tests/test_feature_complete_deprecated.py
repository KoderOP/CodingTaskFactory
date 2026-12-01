import pytest

import click
from click.shell_completion import ShellComplete


def complete(cli, args, incomplete, ctx_args=None):
    comp = ShellComplete(cli, ctx_args or {}, cli.name, "_CLI_COMPLETE")
    return [c.value for c in comp.get_completions(args, incomplete)]


def make_group(**settings):
    @click.group(context_settings=settings)
    @click.option("--verbose", is_flag=True)
    @click.option("--legacy", is_flag=True, deprecated=True)
    @click.option("--old-mode/--new-mode", deprecated="use --mode")
    def cli(**kwargs):
        pass

    @cli.command()
    @click.option("--name")
    @click.option("--nick", deprecated=True)
    def start():
        pass

    @cli.command(deprecated=True)
    def stop():
        pass

    @cli.command(deprecated="use stop")
    def shutdown():
        pass

    @cli.command(hidden=True)
    def secret():
        pass

    return cli


def test_deprecated_commands_not_suggested():
    cli = make_group()
    assert complete(cli, [], "") == ["start"]
    assert complete(cli, [], "s") == ["start"]
    assert complete(cli, [], "st") == ["start"]


def test_exact_prefix_of_deprecated_command_gives_nothing():
    cli = make_group()
    assert complete(cli, [], "sto") == []
    assert complete(cli, [], "shut") == []


def test_deprecated_options_not_suggested():
    cli = make_group()
    assert complete(cli, [], "--") == ["--verbose", "--help"]
    assert complete(cli, [], "--l") == []
    assert complete(cli, [], "--o") == []
    assert complete(cli, [], "--n") == []


def test_deprecated_subcommand_option_not_suggested():
    cli = make_group()
    assert complete(cli, ["start"], "--n") == ["--name"]


def test_opt_in_via_context_settings():
    cli = make_group(complete_deprecated=True)
    assert complete(cli, [], "s") == ["shutdown", "start", "stop"]
    assert complete(cli, [], "--") == [
        "--verbose", "--legacy", "--old-mode", "--new-mode", "--help"
    ]


def test_opt_in_inherited_by_subcontexts():
    cli = make_group(complete_deprecated=True)
    assert complete(cli, ["start"], "--n") == ["--name", "--nick"]


def test_opt_in_via_ctx_args():
    cli = make_group()
    assert complete(cli, [], "s", {"complete_deprecated": True}) == [
        "shutdown", "start", "stop"
    ]


def test_subcommand_can_override_parent():
    @click.group(context_settings={"complete_deprecated": True})
    def cli():
        pass

    @cli.command(context_settings={"complete_deprecated": False})
    @click.option("--a")
    @click.option("--b", deprecated=True)
    def sub(**kwargs):
        pass

    @cli.command(deprecated=True)
    def old():
        pass

    assert complete(cli, ["sub"], "--") == ["--a", "--help"]
    assert complete(cli, [], "") == ["old", "sub"]


def test_hidden_still_excluded_when_opted_in():
    cli = make_group(complete_deprecated=True)
    assert "secret" not in complete(cli, [], "")


def test_chained_siblings_exclude_deprecated():
    @click.group(chain=True)
    def cli():
        pass

    @cli.command()
    def build():
        pass

    @cli.command(deprecated=True)
    def bundle():
        pass

    @cli.command()
    def bump():
        pass

    assert complete(cli, ["build"], "b") == ["bump"]


def test_context_attribute_defaults():
    cmd = click.Command("c")
    ctx = click.Context(cmd)
    assert ctx.complete_deprecated is False
    child = click.Context(cmd, parent=ctx)
    assert child.complete_deprecated is False

    parent = click.Context(cmd, complete_deprecated=True)
    assert click.Context(cmd, parent=parent).complete_deprecated is True
    assert click.Context(
        cmd, parent=parent, complete_deprecated=False
    ).complete_deprecated is False


@pytest.mark.parametrize("value", [True, "use --new"])
def test_option_deprecated_values(value):
    @click.command()
    @click.option("--old", deprecated=value)
    @click.option("--other")
    def cli(old, other):
        pass

    assert complete(cli, [], "--o") == ["--other"]
