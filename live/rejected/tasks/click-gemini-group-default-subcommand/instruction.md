Support a default subcommand for `Group` so that invoking the group without a subcommand name automatically resolves and executes a designated default subcommand.

### Requirements

1. **Group Keyword Argument & Attribute**:
   - `click.Group` accept a new optional parameter `default_command: str | None = None`.
   - Store `default_command` as a public attribute `default_command` on the `Group` instance.

2. **Subcommand Resolution & Execution**:
   - If a group configured with `default_command` is invoked without specifying any subcommand name (e.g. `cli()`, or `cli("arg1", "--opt")` where `"arg1"` is not a registered subcommand of the group), Click automatically resolves the subcommand named by `default_command` and executes it as if it had been typed on the command line.
   - Any positional arguments or unparsed options passed to the group invocation are forwarded to the resolved default subcommand.
   - If a subcommand name is explicitly specified on the command line (matching a registered subcommand in the group), that specified subcommand executes normally.
   - When executing the default subcommand, the `Context` object's `command` attribute inside the subcommand callback is set to the subcommand object, and `invoked_subcommand` on the parent context reflects the default subcommand name.

3. **Default Command Not Set**:
   - If `default_command` is `None` (the default), existing `Group` behaviour (showing help or raising missing command errors) is completely unchanged.

4. **Missing Default Subcommand Error**:
   - If `default_command` is set but the name does not exist in the group's registered subcommands mapping when invoked, Click raises a `click.ClickException` with the exact message:
     `Default command '{name}' not found in group '{group_name}'`
     where `{name}` is `self.default_command` and `{group_name}` is `self.name`.
