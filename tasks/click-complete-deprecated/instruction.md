# Hide deprecated commands and options from shell completion

The repository in `/app` is the Click command line library (`src/click`).
Change shell completion so that it no longer suggests deprecated
subcommands and options, with a context setting to restore the old
behaviour.

## Behaviour change

By default, shell completion (`click.shell_completion`, used by every
`*_COMPLETE` completion script and by `ShellComplete.get_completions`) no
longer suggests:

- subcommands of a group whose `deprecated` is truthy (`True` or a
  message string), both when completing a group's subcommands and when
  completing sibling commands of a chained group;
- options whose `deprecated` is truthy, when completing option names (none
  of the option's flags, including secondary flags such as `--no-x`, are
  suggested).

Hidden commands and options remain excluded as before. Deprecated
commands and options still work when typed in full; only the suggestions
change. Completion of option *values* (e.g. `Choice` values) is unchanged.

## Opting back in

`click.Context` accepts a new argument
`complete_deprecated: bool | None = None`, stored as
`ctx.complete_deprecated`:

- `None` inherits the parent context's value; a context without a parent
  uses `False`.
- When it is `True` for the context being completed, deprecated
  subcommands and options are suggested again, exactly as before this
  change (in their normal order).

Like other context settings it can be given through a command's
`context_settings` (a subcommand's own setting overrides the inherited
value) or through the `ctx_args` passed to `ShellComplete`.

Example: with a group that has subcommands `start`, `stop`
(`deprecated=True`) and `shutdown` (`deprecated="use stop"`), completing
`s` suggests only `start`; with `complete_deprecated=True` it suggests
`shutdown`, `start` and `stop`.
