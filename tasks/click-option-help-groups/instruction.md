# Group options under custom help sections

The repository in `/app` is the Click command line library (`src/click`).
Let a command's options be listed under custom headings in `--help`
output instead of all under `Options:`.

## Public API

`click.Option` (and therefore `@click.option`) accepts a new keyword
argument `help_group: str | None = None`, stored as `option.help_group`.

- `None` (the default) keeps the option in the default `Options` section.
- Any other value must be a string containing at least one non-whitespace
  character; otherwise `click.Option(...)` raises
  `ValueError("'help_group' must be a non-empty string.")` (this includes
  non-string values such as `3`).

## Help output

`Command.format_options` (used by `--help` for commands and groups) lays out
the options as follows:

1. The default `Options:` section comes first. It contains, in declaration
   order, every option that has no `help_group` **or** whose `help_group`
   is exactly `"Options"`. The automatic `--help` option always belongs
   here.
2. Then one section per distinct `help_group` value, in the order in which
   each group first appears among the command's parameters. The section
   heading is the group string used verbatim followed by `:` (for example
   `Output formatting:`), and it lists that group's options in declaration
   order.
3. Each section is rendered exactly like the existing `Options` section
   (a definition list indented by two spaces, columns aligned within the
   section, sections separated by a blank line).
4. A section with no visible options is not shown at all: hidden options
   are never listed, and if there are no ungrouped visible options the
   `Options:` heading is omitted.

For a `click.Group`, the `Commands:` section still comes after all option
sections. The `Positional arguments:` section (if any) is unchanged and
still comes before the option sections.

Example:

```python
@click.command()
@click.option("--host", help_group="Network", help="Server host.")
@click.option("-v", "--verbose", is_flag=True, help="Be loud.")
@click.option("--port", type=int, help_group="Network", help="Server port.")
@click.option("--user", help_group="Auth", help="User name.")
def cli(**kwargs): ...
```

```
Usage: cli [OPTIONS]

Options:
  -v, --verbose  Be loud.
  --help         Show this message and exit.

Network:
  --host TEXT     Server host.
  --port INTEGER  Server port.

Auth:
  --user TEXT  User name.
```

Parsing and invocation are not affected by `help_group`.
