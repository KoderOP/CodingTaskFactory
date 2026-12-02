import pytest
import click


def test_byte_size_basic_parsing():
    bs = click.ByteSize()
    assert bs.convert("500", None, None) == 500
    assert bs.convert("500 B", None, None) == 500
    assert bs.convert("500bytes", None, None) == 500
    assert bs.convert("10K", None, None) == 10000
    assert bs.convert("10KB", None, None) == 10000
    assert bs.convert("10kbytes", None, None) == 10000
    assert bs.convert("2 GB", None, None) == 2000000000
    assert bs.convert("1.5MiB", None, None) == 1572864
    assert bs.convert("1GiB", None, None) == 1073741824


def test_byte_size_binary_option():
    bs_decimal = click.ByteSize(binary=False)
    bs_binary = click.ByteSize(binary=True)

    assert bs_decimal.convert("1K", None, None) == 1000
    assert bs_binary.convert("1K", None, None) == 1024

    assert bs_decimal.convert("1MB", None, None) == 1000000
    assert bs_binary.convert("1MB", None, None) == 1048576

    assert bs_decimal.convert("1KiB", None, None) == 1024
    assert bs_binary.convert("1KiB", None, None) == 1024


def test_byte_size_int_and_bool():
    bs = click.ByteSize()
    assert bs.convert(1024, None, None) == 1024
    assert bs.convert(0, None, None) == 0

    with pytest.raises(click.BadParameter) as exc_info:
        bs.convert(True, None, None)
    assert "True is not a valid byte size." in str(exc_info.value)

    with pytest.raises(click.BadParameter) as exc_info:
        bs.convert(False, None, None)
    assert "False is not a valid byte size." in str(exc_info.value)


def test_byte_size_fractional():
    bs = click.ByteSize()
    assert bs.convert("1.5 KiB", None, None) == 1536
    assert bs.convert("0.5 MB", None, None) == 500000

    with pytest.raises(click.BadParameter) as exc_info:
        bs.convert("1.5 B", None, None)
    assert "'1.5 B' does not result in a whole number of bytes." in str(
        exc_info.value
    )

    with pytest.raises(click.BadParameter) as exc_info:
        bs.convert("0.1 KiB", None, None)
    assert "'0.1 KiB' does not result in a whole number of bytes." in str(
        exc_info.value
    )


def test_byte_size_bounds():
    bs_min = click.ByteSize(min=1000)
    assert bs_min.convert(1000, None, None) == 1000
    assert bs_min.convert("1 KB", None, None) == 1000
    with pytest.raises(click.BadParameter) as exc_info:
        bs_min.convert(999, None, None)
    assert "999 is not in the range x>=1000." in str(exc_info.value)

    bs_max = click.ByteSize(max=2000)
    assert bs_max.convert(2000, None, None) == 2000
    with pytest.raises(click.BadParameter) as exc_info:
        bs_max.convert(2001, None, None)
    assert "2001 is not in the range x<=2000." in str(exc_info.value)

    bs_range = click.ByteSize(min=1000, max=2000)
    assert bs_range.convert("1.5 KB", None, None) == 1500
    with pytest.raises(click.BadParameter) as exc_info:
        bs_range.convert("500 B", None, None)
    assert "500 is not in the range 1000<=x<=2000." in str(exc_info.value)


def test_byte_size_errors():
    bs = click.ByteSize()
    with pytest.raises(click.BadParameter) as exc_info:
        bs.convert("invalid", None, None)
    assert "'invalid' is not a valid byte size." in str(exc_info.value)

    with pytest.raises(click.BadParameter) as exc_info:
        bs.convert("100 XYZ", None, None)
    assert "'100 XYZ' has an unknown unit 'XYZ'." in str(exc_info.value)

    with pytest.raises(click.BadParameter) as exc_info:
        bs.convert("100KKB", None, None)
    assert "'100KKB' has an unknown unit 'KKB'." in str(exc_info.value)


def test_byte_size_cli(runner):
    @click.command()
    @click.option("--limit", type=click.ByteSize(min=100))
    def cli(limit):
        click.echo(f"limit={limit}")

    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "--limit SIZE" in result.output

    result = runner.invoke(cli, ["--limit", "2K"])
    assert result.exit_code == 0
    assert "limit=2000" in result.output

    result = runner.invoke(cli, ["--limit", "50 B"])
    assert result.exit_code != 0
    assert "50 is not in the range x>=100." in result.output


def test_byte_size_info_dict_and_metavar():
    bs = click.ByteSize(min=10, max=100, binary=True)
    info = bs.to_info_dict()
    assert info == {
        "param_type": "ByteSize",
        "name": "byte size",
        "min": 10,
        "max": 100,
        "binary": True,
    }
    assert click.BYTESIZE.to_info_dict() == {
        "param_type": "ByteSize",
        "name": "byte size",
        "min": None,
        "max": None,
        "binary": False,
    }
