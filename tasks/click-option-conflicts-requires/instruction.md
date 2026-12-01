# Mutually exclusive and dependent options

The repository in `/app` is the Click command line library (`src/click`).
Add declarative constraints between the options of a command:
`conflicts_with` (options that may not be used together) and `requires`
(options that must be given together).

## Public API

`click.Option` (and therefore `@click.option`) accepts two new keyword
arguments:

- `conflicts_with: str | Sequence[str] | None = None`
- `requires: str | Sequence[str] | None = None`

Each value names other options of the **same command** by their parameter
name (the Python identifier the value is stored under, e.g. `as_yaml` for
`@click.option("--yaml", "as_yaml")`). A single string means one name.
The values are stored on the option as lists, in the given order:
`option.conflicts_with` and `option.requires` (both `[]` when not given).

## When an option counts as "provided"

An option is provided when its value came from the command line, from an
environment variable, or from an interactive prompt
(`ParameterSource.COMMANDLINE`, `ENVIRONMENT` or `PROMPT`). A value that
comes from the parameter's `default` or from `Context.default_map` does
**not** count.

## Rules

After all of a command's parameters have been processed (and before its
callback runs), for every option of the command, in declaration order:

1. If the option is provided and any option named in its `conflicts_with`
   is also provided, fail with a usage error (exit code 2):
   `Option '<this>' cannot be used together with option '<other>'.`
2. Otherwise, if the option is provided and any option named in its
   `requires` is not provided, fail with a usage error:
   `Option '<this>' requires option '<other>'.`

Only the first violation found in that order is reported. A conflict only
needs to be declared on one side to apply in both directions; the message
always names the option that declares the constraint first. Options that
are not provided impose no constraints. Group options are checked the same
way when the group's own arguments are parsed.

`<this>` and `<other>` are each option's *primary flag*: its first declared
flag that starts with `--`, or its first declared flag if it has none (so
`-j/--json` is `--json`, a `-q`-only option is `-q`).

The usage error is a normal `click.UsageError`, so the standard
`Usage: ...` / `Try '... --help' for help.` / `Error: ...` output is shown.

## Configuration errors

Every name in `conflicts_with` and `requires` must be the name of another
option of the same command. If a name is unknown, refers to an argument, or
refers to the option itself, a `TypeError` is raised when the command's
arguments are parsed (before any constraint is checked):

`Option '<this>' refers to unknown option '<name>' in 'conflicts_with'.`
(or `... in 'requires'.`)

## Other behaviour

- `--help` still works even if the given options would violate a constraint.
- The constraints are not enforced during shell completion (resilient
  parsing), so completion keeps working for partially typed command lines.
