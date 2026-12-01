# Command aliases for groups

The repository in `/app` is the Click command line library (`src/click`).
Allow a subcommand to be invoked by alternative names (aliases), e.g.
`cli ls` for `cli list`.

## Public API

- `click.Command` (and therefore `click.Group`, `@click.command`,
  `@group.command`, `@group.group`) accepts a new keyword argument
  `aliases: str | Sequence[str] | None = None`.
- It is stored as `command.aliases`, a list in the given order (`[]` when
  not given; a single string means one alias).
- Every alias must be a non-empty string, otherwise the constructor raises
  `ValueError("Command aliases must be non-empty strings.")`.

## Resolution

- `Group.get_command(ctx, name)` returns the command registered under
  `name` if there is one. Otherwise it returns a registered command that has
  `name` among its aliases, or `None`. A registered name therefore always
  takes precedence over an alias.
- When a command is invoked through an alias, it behaves exactly as if it
  had been invoked by the name it is registered under in the group:
  `Group.resolve_command` returns that registered name, the parent's
  `ctx.invoked_subcommand` is that name, the sub-context's `info_name` is
  that name, and the subcommand's usage line uses it
  (`cli ls --help` shows `Usage: cli list [OPTIONS]`). If a command is
  registered under a different name than its own (`add_command(cmd,
  "switch")`), the registered name is used.
- Aliases work in chained groups, for nested groups, for hidden commands,
  and together with `token_normalize_func` (the normalized token is looked
  up as a name, then as an alias).
- `Group.list_commands` is unchanged: it lists registered names only.
  Shell completion does not suggest aliases. The "No such command" error for
  unknown names is unchanged.

## Registration conflicts

`Group.add_command(cmd, name=None)` raises `ValueError` when an alias of
`cmd` is already used in the group by a *different* registered command,
either as that command's registered name or as one of its aliases:

`Alias '<alias>' of command '<name>' is already used by command '<other>'.`

where `<name>` is the name `cmd` is being registered under and `<other>` is
the registered name of the existing command. In that case `cmd` is not
registered. Replacing a command by registering another one under the same
name is not a conflict, and registering the same command object again under
a new name is not a conflict either. A new command whose *name* equals an
existing alias is allowed (the name wins, see above).

## Help output

In the group's `Commands:` section, a command with aliases is shown as its
registered name followed by the aliases in parentheses, separated by
`, `, for example:

```
Commands:
  list (ls, l)  List things.
  remove (rm)   Remove things.
  show          Plain command.
```

Hidden commands remain hidden (and so do their aliases).
