import click
import pytest


def test_default_subcommand_attribute_access():
    group = click.Group("cli", default_command="status")
    assert group.default_command == "status"

    group_default_none = click.Group("cli")
    assert group_default_none.default_command is None

    @click.group(default_command="run")
    def decorated_cli():
        pass

    assert decorated_cli.default_command == "run"


def test_default_subcommand_invoked_without_args(runner):
    @click.group(default_command="status")
    def cli():
        pass

    @cli.command()
    def status():
        click.echo("status ok")

    result = runner.invoke(cli, [])
    assert result.exit_code == 0
    assert result.output.strip() == "status ok"


def test_default_subcommand_with_group_options_and_no_subcommand_arg(runner):
    group_flag_value = False

    @click.group(default_command="status")
    @click.option("--verbose/--no-verbose", default=False)
    def cli(verbose):
        nonlocal group_flag_value
        group_flag_value = verbose

    @cli.command()
    def status():
        click.echo("status ok")

    result = runner.invoke(cli, ["--verbose"])
    assert result.exit_code == 0
    assert group_flag_value is True
    assert result.output.strip() == "status ok"


def test_default_subcommand_with_arguments(runner):
    @click.group(default_command="greet")
    def cli():
        pass

    @cli.command()
    @click.argument("name")
    def greet(name):
        click.echo(f"Hello {name}")

    result = runner.invoke(cli, ["Alice"])
    assert result.exit_code == 0
    assert result.output.strip() == "Hello Alice"


def test_default_subcommand_with_multiple_args_and_options(runner):
    @click.group(default_command="calc")
    def cli():
        pass

    @cli.command()
    @click.argument("x", type=int)
    @click.argument("y", type=int)
    @click.option("--multiply", is_flag=True)
    def calc(x, y, multiply):
        if multiply:
            click.echo(str(x * y))
        else:
            click.echo(str(x + y))

    res1 = runner.invoke(cli, ["10", "20"])
    assert res1.exit_code == 0
    assert res1.output.strip() == "30"

    res2 = runner.invoke(cli, ["10", "20", "--multiply"])
    assert res2.exit_code == 0
    assert res2.output.strip() == "200"


def test_explicit_subcommand_overrides_default(runner):
    @click.group(default_command="status")
    def cli():
        pass

    @cli.command()
    def status():
        click.echo("status command")

    @cli.command()
    def version():
        click.echo("v1.0")

    result_explicit = runner.invoke(cli, ["version"])
    assert result_explicit.exit_code == 0
    assert result_explicit.output.strip() == "v1.0"

    result_typed_default = runner.invoke(cli, ["status"])
    assert result_typed_default.exit_code == 0
    assert result_typed_default.output.strip() == "status command"


def test_default_subcommand_context_attributes(runner):
    ctx_command_name = None
    parent_invoked_subcommand = None

    @click.group(default_command="run")
    def cli():
        pass

    @cli.command()
    @click.pass_context
    def run(ctx):
        nonlocal ctx_command_name, parent_invoked_subcommand
        ctx_command_name = ctx.command.name
        parent_invoked_subcommand = ctx.parent.invoked_subcommand
        click.echo("running")

    result = runner.invoke(cli, [])
    assert result.exit_code == 0
    assert ctx_command_name == "run"
    assert parent_invoked_subcommand == "run"
    assert result.output.strip() == "running"


def test_missing_default_subcommand_raises_exception(runner):
    cli = click.Group("mygroup", default_command="nonexistent")

    @cli.command()
    def existing():
        pass

    result_empty = runner.invoke(cli, [])
    assert result_empty.exit_code != 0
    assert "Default command 'nonexistent' not found in group 'mygroup'" in result_empty.output

    result_arg = runner.invoke(cli, ["somearg"])
    assert result_arg.exit_code != 0
    assert "Default command 'nonexistent' not found in group 'mygroup'" in result_arg.output


def test_no_default_command_preserves_existing_behaviour(runner):
    @click.group()
    def cli():
        pass

    assert cli.default_command is None

    @cli.command()
    def status():
        click.echo("status ok")

    result_no_args = runner.invoke(cli, [])
    assert result_no_args.exit_code == 2
    assert "Usage:" in result_no_args.output
    assert "Commands:" in result_no_args.output

    result_unknown = runner.invoke(cli, ["unknown"])
    assert result_unknown.exit_code == 2
    assert "No such command 'unknown'" in result_unknown.output
