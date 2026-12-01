# Read parameter values from files named by environment variables

The repository in `/app` is the Click command line library (`src/click`).
Support the common "`*_FILE`" convention (used for Docker secrets): an
environment variable holds the *path* of a file, and the file's contents
are the parameter's value.

## Public API

- `click.Parameter` - and therefore `click.Option`, `click.Argument`,
  `@click.option` and `@click.argument` - accepts a new keyword argument
  `envvar_file: str | Sequence[str] | None = None`, stored unchanged as
  `param.envvar_file`.
- `Parameter.resolve_envvar_file_value(ctx) -> str | None` returns the value
  read through `envvar_file` as described below (`None` if there is none).

## Precedence

A parameter's value is taken from the first of these that provides one:

1. the command line;
2. `envvar` (including the variable derived from
   `Context.auto_envvar_prefix` for options);
3. **`envvar_file`** (new);
4. `Context.default_map`;
5. the parameter's `default`.

A value obtained from `envvar_file` has the parameter source
`ParameterSource.ENVIRONMENT`.

## Reading the file

- If `envvar_file` is a sequence, the variables are tried in order and the
  first one that is set to a non-empty value is used; later variables are
  ignored. Unset or empty variables are skipped. If none is set,
  `envvar_file` provides no value.
- The file is read as UTF-8 text with no newline translation (bytes such as
  `\r` are preserved). Exactly one trailing line ending is removed: a final
  `\r\n`, or else a final `\n`. Nothing else is stripped.
- If the resulting text is empty, `envvar_file` provides no value and
  resolution continues with `default_map` / `default`.
- The text is then treated exactly like a value read from `envvar`: it is
  converted by the parameter's type, split on whitespace (or the type's
  splitter) for `multiple=True` or `nargs != 1`, and interpreted as a
  boolean string for flags (`"1"`, `"true"`, `"false"`, ...).

## Errors

If the file cannot be read (missing, a directory, not permitted, or not
valid UTF-8), a `click.BadParameter` is raised for the parameter, so the
command exits with code 2 and prints, for an option `--token`:

`Error: Invalid value for '--token': Could not read file '<path>' given by environment variable '<NAME>'.`

`<path>` is the variable's value and `<NAME>` the variable's name. The file
is only read when a value is actually needed from it (no error when the
value comes from the command line or `envvar`). During shell completion
(resilient parsing) an unreadable file is ignored instead and provides no
value.
