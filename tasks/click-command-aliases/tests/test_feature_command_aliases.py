import pytest

import click


def make_cli():
    @click.group()
    @click.pass_context
    def cli(ctx):
        pass

    @cli.command("list", aliases=["ls", "l"], help="List things.")
    @click.option("--all", "show_all", is_flag=True)
    @click.pass_context
    def list_cmd(ctx, show_all):
        click.echo(f"list info_name={ctx.info_name} all={show_all}")
        click.echo(f"parent invoked={ctx.parent.invoked_subcommand}")

    @cli.command(aliases=("rm",), help="Remove things.")
    def remove():
        click.echo("remove")

    @cli.command(help="Plain command.")
    def show():
        click.echo("show")

    return cli


def test_invoke_by_alias(runner):
    cli = make_cli()
    result = runner.invoke(cli, ["ls", "--all"])
    assert result.exit_code == 0, result.output
    assert result.output == "list info_name=list all=True\nparent invoked=list\n"

    result = runner.invoke(cli, ["l"])
    assert result.output == "list info_name=list all=False\nparent invoked=list\n"

    assert runner.invoke(cli, ["rm"]).output == "remove\n"


def test_invoke_by_name_still_works(runner):
    cli = make_cli()
    assert runner.invoke(cli, ["list"]).output.startswith("list info_name=list")
    assert runner.invoke(cli, ["remove"]).output == "remove\n"


def test_get_command_resolves_alias():
    cli = make_cli()
    ctx = click.Context(cli)
    assert cli.get_command(ctx, "ls") is cli.commands["list"]
    assert cli.get_command(ctx, "rm") is cli.commands["remove"]
    assert cli.get_command(ctx, "nope") is None


def test_resolve_command_returns_registered_name():
    cli = make_cli()
    ctx = click.Context(cli)
    name, cmd, rest = cli.resolve_command(ctx, ["ls", "--all"])
    assert name == "list"
    assert cmd is cli.commands["list"]
    assert rest == ["--all"]


def test_list_commands_has_no_aliases():
    cli = make_cli()
    assert cli.list_commands(click.Context(cli)) == ["list", "remove", "show"]


def test_help_lists_aliases(runner):
    cli = make_cli()
    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert result.output.endswith(
        "Commands:\n"
        "  list (ls, l)  List things.\n"
        "  remove (rm)   Remove things.\n"
        "  show          Plain command.\n"
    )


def test_subcommand_usage_uses_registered_name(runner):
    cli = make_cli()
    result = runner.invoke(cli, ["ls", "--help"])
    assert result.exit_code == 0
    assert result.output.startswith("Usage: cli list [OPTIONS]\n")


def test_name_takes_precedence_over_alias(runner):
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["st"])
    def status():
        click.echo("status")

    @cli.command("st")
    def st():
        click.echo("st")

    assert runner.invoke(cli, ["st"]).output == "st\n"
    assert runner.invoke(cli, ["status"]).output == "status\n"


def test_alias_clashing_with_existing_name_raises():
    @click.group()
    def cli():
        pass

    @cli.command()
    def stop():
        pass

    with pytest.raises(ValueError) as exc_info:

        @cli.command(aliases=["stop"])
        def halt():
            pass

    assert str(exc_info.value) == (
        "Alias 'stop' of command 'halt' is already used by command 'stop'."
    )
    assert "halt" not in cli.commands


def test_alias_clashing_with_existing_alias_raises():
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["x", "rm"])
    def remove():
        pass

    with pytest.raises(ValueError) as exc_info:
        cli.add_command(click.Command("erase", aliases=["rm"]))

    assert str(exc_info.value) == (
        "Alias 'rm' of command 'erase' is already used by command 'remove'."
    )


def test_reregistering_same_name_is_not_a_clash():
    @click.group()
    def cli():
        pass

    cli.add_command(click.Command("sync", aliases=["s"]))
    replacement = click.Command("sync", aliases=["s"])
    cli.add_command(replacement)
    assert cli.commands["sync"] is replacement
    assert cli.get_command(click.Context(cli), "s") is replacement


def test_same_command_registered_twice_under_new_name():
    @click.group()
    def cli():
        pass

    cmd = click.Command("sync", aliases=["s"])
    cli.add_command(cmd)
    cli.add_command(cmd, "synchronise")
    assert cli.commands["synchronise"] is cmd


def test_add_command_with_explicit_name(runner):
    @click.group()
    def cli():
        pass

    @click.command(aliases=["co"])
    @click.pass_context
    def checkout(ctx):
        click.echo(ctx.info_name)

    cli.add_command(checkout, "switch")
    result = runner.invoke(cli, ["co"])
    assert result.output == "switch\n"
    assert "switch (co)" in runner.invoke(cli, ["--help"]).output


def test_aliases_attribute():
    assert click.Command("a").aliases == []
    assert click.Command("a", aliases=("b", "c")).aliases == ["b", "c"]
    assert click.Command("a", aliases="b").aliases == ["b"]
    assert click.Group("g", aliases=["gg"]).aliases == ["gg"]


@pytest.mark.parametrize("bad", [[""], ["ok", ""], [None], [3]])
def test_invalid_aliases(bad):
    with pytest.raises(ValueError, match=r"^Command aliases must be non-empty strings\.$"):
        click.Command("a", aliases=bad)


def test_nested_group_alias(runner):
    @click.group()
    def cli():
        pass

    @cli.group(aliases=["cfg"])
    def config():
        pass

    @config.command(aliases=["g"])
    def get():
        click.echo("got")

    assert runner.invoke(cli, ["cfg", "g"]).output == "got\n"


def test_chained_group_aliases(runner):
    @click.group(chain=True)
    def cli():
        pass

    @cli.command(aliases=["b"])
    def build():
        click.echo("build")

    @cli.command(aliases=["t"])
    def test():
        click.echo("test")

    assert runner.invoke(cli, ["b", "t"]).output == "build\ntest\n"


def test_hidden_command_alias_still_resolves(runner):
    @click.group()
    def cli():
        pass

    @cli.command(hidden=True, aliases=["sec"])
    def secret():
        click.echo("secret")

    assert runner.invoke(cli, ["sec"]).output == "secret\n"
    assert "sec" not in runner.invoke(cli, ["--help"]).output


def test_token_normalize_applies_to_aliases(runner):
    @click.group(context_settings={"token_normalize_func": str.lower})
    def cli():
        pass

    @cli.command(aliases=["ls"])
    def listing():
        click.echo("listing")

    assert runner.invoke(cli, ["LS"]).output == "listing\n"


def test_unknown_command_error_unchanged(runner):
    cli = make_cli()
    result = runner.invoke(cli, ["lx"])
    assert result.exit_code == 2
    assert "No such command 'lx'." in result.output


def test_completion_does_not_offer_aliases():
    from click.shell_completion import ShellComplete

    cli = make_cli()
    comp = ShellComplete(cli, {}, "cli", "_CLI_COMPLETE")
    assert [c.value for c in comp.get_completions([], "l")] == ["list"]
    assert [c.value for c in comp.get_completions([], "r")] == ["remove"]
