import pytest

import click


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0", 0),
        ("512", 512),
        ("512B", 512),
        ("10K", 10_000),
        ("10kb", 10_000),
        ("10KB", 10_000),
        ("3M", 3_000_000),
        ("2G", 2_000_000_000),
        ("1T", 1_000_000_000_000),
        ("1.5k", 1_500),
        ("1KiB", 1_024),
        ("1ki", 1_024),
        ("1.5MiB", 1_572_864),
        ("2Gi", 2 * 1024**3),
        ("1TiB", 1024**4),
        ("2 GB", 2_000_000_000),
        ("  64 kib  ", 65_536),
    ],
)
def test_byte_size_parses_units(value, expected):
    assert click.ByteSize().convert(value, None, None) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1K", 1024),
        ("1kb", 1024),
        ("2M", 2 * 1024**2),
        ("1G", 1024**3),
        ("1T", 1024**4),
        ("5", 5),
        ("1KiB", 1024),
        ("1MiB", 1024**2),
    ],
)
def test_byte_size_binary_mode(value, expected):
    assert click.ByteSize(binary=True).convert(value, None, None) == expected


def test_byte_size_accepts_int_values():
    size = click.ByteSize()
    assert size.convert(4096, None, None) == 4096
    assert size.convert(0, None, None) == 0


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("abc", "'abc' is not a valid byte size."),
        ("-5", "'-5' is not a valid byte size."),
        ("", "'' is not a valid byte size."),
        ("1.", "'1.' is not a valid byte size."),
        ("K", "'K' is not a valid byte size."),
        ("1 0K", "'1 0K' is not a valid byte size."),
        ("7X", "'7X' has an unknown size unit 'X'."),
        ("1PB", "'1PB' has an unknown size unit 'PB'."),
        ("1bk", "'1bk' has an unknown size unit 'bk'."),
        ("1iB", "'1iB' has an unknown size unit 'iB'."),
        ("1.5B", "'1.5B' is not a whole number of bytes."),
        ("0.1", "'0.1' is not a whole number of bytes."),
        ("1.0001K", "'1.0001K' is not a whole number of bytes."),
    ],
)
def test_byte_size_invalid_values(value, message):
    with pytest.raises(click.BadParameter) as exc_info:
        click.ByteSize().convert(value, None, None)

    assert exc_info.value.message == message


@pytest.mark.parametrize("value", [True, False, 1.5, None, [1]])
def test_byte_size_rejects_non_string_non_int(value):
    with pytest.raises(click.BadParameter) as exc_info:
        click.ByteSize().convert(value, None, None)

    assert exc_info.value.message == f"{value!r} is not a valid byte size."


def test_byte_size_fractional_values_that_are_whole():
    size = click.ByteSize()
    assert size.convert("0.5K", None, None) == 500
    assert size.convert("0.25KiB", None, None) == 256
    assert size.convert("1.000", None, None) == 1


def test_byte_size_min_max_inclusive():
    size = click.ByteSize(min=1024, max=2048)
    assert size.convert("1KiB", None, None) == 1024
    assert size.convert("2KiB", None, None) == 2048
    assert size.convert(1500, None, None) == 1500

    with pytest.raises(click.BadParameter) as exc_info:
        size.convert("1023", None, None)

    assert exc_info.value.message == (
        "1023 bytes is smaller than the minimum of 1024 bytes."
    )

    with pytest.raises(click.BadParameter) as exc_info:
        size.convert(2049, None, None)

    assert exc_info.value.message == (
        "2049 bytes is larger than the maximum of 2048 bytes."
    )


def test_byte_size_only_min_or_only_max():
    assert click.ByteSize(min=0).convert("1T", None, None) == 10**12
    assert click.ByteSize(max=10).convert("0", None, None) == 0

    with pytest.raises(click.BadParameter):
        click.ByteSize(max=10).convert("11", None, None)

    with pytest.raises(click.BadParameter):
        click.ByteSize(min=10).convert(9, None, None)


def test_byte_size_command_line(runner):
    @click.command()
    @click.option("--limit", type=click.ByteSize(max=10**6), default="1K")
    def cli(limit):
        click.echo(repr(limit))

    result = runner.invoke(cli, ["--limit", "250kb"])
    assert result.exit_code == 0, result.output
    assert result.output == "250000\n"

    result = runner.invoke(cli, [])
    assert result.exit_code == 0, result.output
    assert result.output == "1000\n"

    result = runner.invoke(cli, ["--limit", "2M"])
    assert result.exit_code == 2
    assert (
        "Invalid value for '--limit': "
        "2000000 bytes is larger than the maximum of 1000000 bytes." in result.output
    )

    result = runner.invoke(cli, ["--limit", "lots"])
    assert result.exit_code == 2
    assert "Invalid value for '--limit': 'lots' is not a valid byte size." in (
        result.output
    )


def test_byte_size_envvar_and_multiple(runner):
    @click.command()
    @click.option("--chunk", type=click.ByteSize(binary=True), multiple=True)
    def cli(chunk):
        click.echo(repr(chunk))

    result = runner.invoke(cli, [])
    assert result.output == "()\n"

    result = runner.invoke(cli, ["--chunk", "1K", "--chunk", "2MiB"])
    assert result.output == "(1024, 2097152)\n"

    @click.command()
    @click.option("--chunk", type=click.ByteSize(binary=True), envvar="CHUNK")
    def cli2(chunk):
        click.echo(repr(chunk))

    result = runner.invoke(cli2, env={"CHUNK": "4k"})
    assert result.output == "4096\n"


def test_byte_size_argument(runner):
    @click.command()
    @click.argument("size", type=click.ByteSize())
    def cli(size):
        click.echo(size * 2)

    result = runner.invoke(cli, ["3 KB"])
    assert result.output == "6000\n"


def test_byte_size_metavar_in_help(runner):
    @click.command()
    @click.option("--limit", type=click.ByteSize(), help="Upload limit.")
    def cli(limit):
        pass

    result = runner.invoke(cli, ["--help"])
    assert "--limit SIZE" in result.output
    assert "Upload limit." in result.output


def test_byte_size_info_dict():
    info = click.ByteSize(min=1, max=99, binary=True).to_info_dict()
    assert info == {
        "param_type": "ByteSize",
        "name": "byte size",
        "min": 1,
        "max": 99,
        "binary": True,
    }

    info = click.ByteSize().to_info_dict()
    assert info["min"] is None
    assert info["max"] is None
    assert info["binary"] is False


def test_byte_size_name_and_repr():
    assert click.ByteSize.name == "byte size"
    assert repr(click.ByteSize()) == "BYTESIZE"
