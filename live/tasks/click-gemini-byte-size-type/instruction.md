Add a new public `ParamType` subclass `ByteSize` to `click` (and `click.types`) along with a default singleton instance `BYTESIZE` (`click.BYTESIZE` and `click.types.BYTESIZE`).

### API & Class Definition

- Class name: `click.ByteSize` (subclasses `ParamType[int, t.Any]`).
- Signature: `click.ByteSize(min: int | None = None, max: int | None = None, binary: bool = False)`
- Default singleton: `click.BYTESIZE = click.ByteSize()`
- Class attribute `name`: `'byte size'`
- Method `get_metavar(param, ctx)` returns `'SIZE'`.
- Method `to_info_dict()` returns a dictionary matching `ParamTypeInfoDict` extended with `min`, `max`, and `binary`:
  `{"param_type": "ByteSize", "name": "byte size", "min": self.min, "max": self.max, "binary": self.binary}`

### Input Types & Conversion Rules

1. **Integer Inputs**:
   - Python `int` values are accepted directly (except `bool` instances, which are rejected).
   - Checked against `min` and `max` bounds.
2. **String Inputs**:
   - Leading and trailing whitespace is stripped.
   - Case-insensitive parsing of numbers and optional unit suffixes.
   - Base units (no multiplier): `""`, `"b"`, `"byte"`, `"bytes"` -> multiplier 1.
   - Standard SI / Metric unit prefixes: `K`, `M`, `G`, `T`, `P`, `E`, `Z`, `Y` (with optional trailing `B`, `byte`, or `bytes`, e.g., `K`, `KB`, `Kbyte`, `Kbytes`).
     - If `binary=False` (default): multipliers are powers of 1000 ($1000^1$ for K, $1000^2$ for M, $1000^3$ for G, $1000^4$ for T, etc.).
     - If `binary=True`: multipliers are powers of 1024 ($1024^1$ for K, $1024^2$ for M, $1024^3$ for G, etc.).
   - IEC Binary unit prefixes: `Ki`, `Mi`, `Gi`, `Ti`, `Pi`, `Ei`, `Zi`, `Yi` (with optional trailing `B`, `byte`, or `bytes`, e.g., `Ki`, `KiB`, `Kibyte`, `Kibytes`).
     - Always powers of 1024 ($1024^1$ for Ki, $1024^2$ for Mi, etc.), regardless of the `binary` parameter.
3. **Fractional Values**:
   - Decimals or floating point strings in inputs (e.g. `'1.5 MiB'`) are evaluated using exact fractional arithmetic.
   - A value is valid if and only if the calculated byte count evaluates to a whole integer.
4. **Bounds (`min` / `max`)**:
   - Limits are inclusive.
   - Checked for both string and integer inputs.

### Exact Error Messages (`BadParameter`)

- **Syntax / Type error** (unparseable input or `bool` input):
  `"{value!r} is not a valid byte size."`
- **Unknown unit error** (valid number but unknown unit suffix):
  `"{value!r} has an unknown unit '{unit}'."` (where `{unit}` is the unit portion of the input string).
- **Non-whole byte count error** (fractional byte calculation):
  `"{value!r} does not result in a whole number of bytes."`
- **Range / Bounds error** (calculated byte count is out of bounds):
  `"{bytes_val} is not in the range {range_str}."`
  Where `{range_str}` is:
  - `"{min}<=x<={max}"` if both `min` and `max` are set.
  - `"x>={min}"` if only `min` is set.
  - `"x<={max}"` if only `max` is set.
