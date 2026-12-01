# Add a `click.ByteSize` parameter type

The repository in `/app` is the Click command line library (`src/click`).
Add a new public parameter type, `click.ByteSize`, that converts human
readable sizes such as `10K`, `1.5MiB` or `2 GB` into an integer number of
bytes.

## Public API

- `click.ByteSize(min=None, max=None, binary=False)`, importable as
  `click.ByteSize` and from `click.types`. It is a `click.ParamType` subclass.
- `ByteSize.name` is `"byte size"`; `repr(click.ByteSize())` is `"BYTESIZE"`.
- `convert(value, param, ctx)` returns an `int`.

## Parsing rules

- A string value is stripped of surrounding whitespace and must consist of a
  non-negative decimal number (digits, optionally followed by `.` and more
  digits), optional whitespace, then an optional unit made of ASCII letters.
  Examples: `512`, `1.5k`, `2 GB`, `64 kib`.
- Units are case-insensitive. Any unit may end with an optional `B`.
  - no unit or `B`: bytes (multiplier 1)
  - `K`, `M`, `G`, `T` (also `KB`, `MB`, ...): powers of 1000 (`K` = 1000,
    `M` = 1000², `G` = 1000³, `T` = 1000⁴). When the type was created with
    `binary=True` they are powers of 1024 instead.
  - `Ki`, `Mi`, `Gi`, `Ti` (also `KiB`, `MiB`, ...): always powers of 1024,
    whatever `binary` is.
- The number times the multiplier must be a whole number of bytes, computed
  exactly (no floating point rounding): `1.5K` is `1500`, `0.25KiB` is `256`,
  `1.5B` is an error.
- A Python `int` (but not a `bool`) is accepted as-is as a number of bytes.
  Any other non-string value is invalid.

## Bounds

`min` and `max` are inclusive limits in bytes and are checked after
conversion, for both string and `int` input. `None` means unbounded.

## Errors

All errors are raised with `self.fail(...)`, so they surface as
`click.BadParameter` (exit code 2, `Invalid value for '--opt': ...` on the
command line). The messages must be exactly:

| Situation | Message |
| --- | --- |
| value does not match the syntax above, or is not a `str`/`int` | `{value!r} is not a valid byte size.` |
| unit letters are not a recognised unit | `{value!r} has an unknown size unit {unit!r}.` (`unit` as typed by the user) |
| result is not a whole number of bytes | `{value!r} is not a whole number of bytes.` |
| below `min` | `{size} bytes is smaller than the minimum of {min} bytes.` |
| above `max` | `{size} bytes is larger than the maximum of {max} bytes.` |

`{value!r}` is the original value given to `convert`; `{size}` is the
converted integer.

## Help and introspection

- In help output an option of this type shows the metavar `SIZE`
  (for example `--limit SIZE`).
- `to_info_dict()` returns the usual `param_type` and `name` keys plus
  `min`, `max` and `binary`.

The type must work for options (including `multiple=True` and values read
from an `envvar`) and for arguments.
