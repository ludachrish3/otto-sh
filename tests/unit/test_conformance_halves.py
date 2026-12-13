"""The half-by-half transfer instrument and the failed-parts exception, with no host.

A scripted host answers the cell's own commands from a table, so each read
the instrument makes is checked for what it concludes from an answer: a
checksum, an absent file, or a malformed reply.
"""

from pathlib import Path, PurePosixPath

import pytest

from otto.result import CommandResult, Results, Status
from tests._fixtures.profiles import Cell
from tests.conformance._controls import remove_all
from tests.conformance._halves import (
    PLACED_MAX,
    InstrumentError,
    absent_on_host,
    assert_nothing_at,
    assert_put_landed,
    decode_hexdump,
    dir_at,
    host_checksum,
    md5_of,
    place_on_host,
    regular_file_at,
)
from tests.conformance._mints import watch_mints
from tests.conformance._parts import Parts, PartsFailed, parts_failed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._vocabulary import POSIX, ZEPHYR_SHELLS, Vocabulary, quoted

pytestmark = pytest.mark.interpreter_agnostic

# The framing check every read passes counts a marker only when its id was
# minted, so the mints are watched here as the conformance conftest does.
watch_mints()

_ZEPHYR = next(iter(ZEPHYR_SHELLS.values()))

_TWO_LINES = (
    "File size: 20\n"
    "00000000  41 42 43 44 45 46 47 48 49 4a 4b 4c 4d 4e 4f 50  ABCDEFGHIJKLMNOP\n"
    "00000010  51 52 53 54                                      QRST"
)


def test_decode_hexdump_reads_one_short_line() -> None:
    dump = "File size: 3\n00000000  41 42 43                                         ABC"
    assert decode_hexdump(dump) == b"ABC"


def test_decode_hexdump_reads_two_lines() -> None:
    assert decode_hexdump(_TWO_LINES) == b"ABCDEFGHIJKLMNOPQRST"


def test_decode_hexdump_reads_a_tab_before_the_ascii_column() -> None:
    assert decode_hexdump("00000000  41 42\tAB") == b"AB"


def test_decode_hexdump_reads_an_empty_file() -> None:
    assert decode_hexdump("File size: 0") == b""


def test_decode_hexdump_refuses_a_gap_in_the_offsets() -> None:
    gapped = _TWO_LINES.replace("00000010", "00000020")
    with pytest.raises(ValueError, match="offset"):
        decode_hexdump(gapped)


def test_decode_hexdump_refuses_a_size_mismatch() -> None:
    with pytest.raises(ValueError, match="File size"):
        decode_hexdump(_TWO_LINES.replace("File size: 20", "File size: 21"))


def _row(offset: int, data: bytes, separator: str) -> str:
    """One full row: the offset, the 16 hex bytes, *separator*, then *data* as ascii."""
    return f"{offset:08x}  {' '.join(f'{byte:02x}' for byte in data)}{separator}{data.decode()}"


_SIXTEEN = b"0123456789abcdef"
_THIRTY_TWO = b"0123456789abcdef41 42 43 44 4546"
_SEPARATORS = {"tab": "\t", "space then tab": " \t", "fixed width then one space": " "}


@pytest.mark.parametrize("separator", list(_SEPARATORS.values()), ids=list(_SEPARATORS))
@pytest.mark.parametrize("data", [_SIXTEEN, _THIRTY_TWO], ids=["one row", "two rows"])
def test_decode_hexdump_reads_full_rows(data: bytes, separator: str) -> None:
    rows = [_row(start, data[start : start + 16], separator) for start in range(0, len(data), 16)]
    assert decode_hexdump("\n".join([f"File size: {len(data)}", *rows])) == data


def test_decode_hexdump_never_reads_an_ascii_column_that_looks_like_hex() -> None:
    ascii_hex = b"41 42 43 44 4546"
    assert decode_hexdump(_row(0, ascii_hex, " ")) == ascii_hex
    short = "00000000  41 42 43 44 45  41 42 43 44 45"
    assert decode_hexdump(short) == b"ABCDE"


def test_decode_hexdump_refuses_a_seventeenth_token() -> None:
    with pytest.raises(ValueError, match="not a hexdump line"):
        decode_hexdump("00000000  " + " ".join(["41"] * 16) + "41  A")


def test_decode_hexdump_refuses_a_short_row_that_ends_on_a_token() -> None:
    with pytest.raises(ValueError, match="not a hexdump line"):
        decode_hexdump("00000000  41 42 AB")


def test_decode_hexdump_refuses_a_short_line_before_the_last() -> None:
    with pytest.raises(ValueError, match="short line"):
        decode_hexdump("00000000  41 42  AB\n00000002  43  C")


@pytest.mark.parametrize(
    ("name", "single", "double"),
    [
        ("plain", "/tmp/plain", "/tmp/plain"),
        ("a b", "'/tmp/a b'", '"/tmp/a b"'),
        ("a;b", "'/tmp/a;b'", "/tmp/a;b"),
    ],
)
def test_quoted_follows_the_vocabulary(name: str, single: str, double: str) -> None:
    path = PurePosixPath("/tmp") / name
    assert quoted(POSIX, path) == single
    assert quoted(_ZEPHYR, path) == double


def test_double_quoting_refuses_a_double_quote() -> None:
    with pytest.raises(ValueError, match="double quote"):
        quoted(_ZEPHYR, PurePosixPath('/lfs/a"b'))


def test_md5_of() -> None:
    assert md5_of(b"abc") == "900150983cd24fb0d6963f7d28e17f72"


def test_parts_failed_is_one_class_per_set() -> None:
    get = parts_failed("get")
    both = parts_failed("get", "put")
    assert get is parts_failed("get")
    assert both is parts_failed("put", "get")
    assert not issubclass(get, both)
    assert not issubclass(both, get)
    assert issubclass(get, PartsFailed)
    assert issubclass(both, PartsFailed)
    assert both.__name__ == "PartsFailed_get_put"
    assert both.parts == frozenset({"get", "put"})


def test_parts_failed_needs_a_name() -> None:
    with pytest.raises(ValueError, match="at least one"):
        parts_failed()


def test_parts_with_no_failure_returns() -> None:
    parts = Parts("cell")
    with parts.part("put"):
        pass
    parts.finish()


def test_parts_with_two_failures_raises_the_two_name_class() -> None:
    parts = Parts("cell")
    with parts.part("put"):
        raise AssertionError("put text")
    with parts.part("get"):
        raise AssertionError("get text")
    with pytest.raises(parts_failed("get", "put")) as raised:
        parts.finish()
    assert "put text" in str(raised.value)
    assert "get text" in str(raised.value)
    assert type(raised.value) is parts_failed("get", "put")


def test_parts_keeps_both_messages_of_a_name_that_fails_twice() -> None:
    parts = Parts("cell")
    with parts.part("put"):
        raise AssertionError("first put")
    with parts.part("put"):
        raise AssertionError("second put")
    with pytest.raises(parts_failed("put")) as raised:
        parts.finish()
    assert type(raised.value) is parts_failed("put")
    assert "first put" in str(raised.value)
    assert "second put" in str(raised.value)


def test_parts_lets_any_other_exception_through_at_once() -> None:
    parts = Parts("cell")
    with pytest.raises(KeyError), parts.part("put"):
        raise KeyError("boom")


class _TableHost:
    """Answers each command from a table; anything else raises.

    An answer is ``(status, output)``, exiting 0 on success and 1 on failure,
    or ``(status, output, exit status)``.
    """

    def __init__(self, answers: "dict[str, tuple[Status, str] | tuple[Status, str, int]]") -> None:
        self.answers = answers
        self.commands: "list[str]" = []

    async def run(self, command: str) -> Results:
        self.commands.append(command)
        status, output, *code = self.answers[command]
        retcode = code[0] if code else 0 if status.is_ok else 1
        entry = CommandResult(status=status, output=output, command=command, retcode=retcode)
        return Results(status=status, _entries=[entry])


def _cell(words: Vocabulary) -> ResolvedCell:
    return ResolvedCell(
        cell=Cell("scripted", "ssh", "scp"),
        kind="scripted",
        open_host=lambda: None,  # ty: ignore[invalid-argument-type]
        remote_scratch=None,
        vocabulary=words,
        family="unix",
    )


_PATH = PurePosixPath("/tmp/otto-halves")
_SUM = md5_of(b"ABC")


@pytest.mark.asyncio
async def test_host_checksum_reads_md5sum() -> None:
    host = _TableHost({f"md5sum {_PATH}": (Status.Success, f"{_SUM}  {_PATH}")})
    assert await host_checksum(host, _cell(POSIX), _PATH) == _SUM


@pytest.mark.asyncio
async def test_host_checksum_reads_a_zephyr_hexdump() -> None:
    dump = "File size: 3\n00000000  41 42 43                                         ABC"
    host = _TableHost({f"fs read {_PATH}": (Status.Success, dump)})
    assert await host_checksum(host, _cell(_ZEPHYR), _PATH) == _SUM


@pytest.mark.asyncio
async def test_host_checksum_answers_none_for_an_absent_file() -> None:
    host = _TableHost(
        {
            f"md5sum {_PATH}": (Status.Failed, "md5sum: no such file"),
            f"test -f {_PATH}": (Status.Failed, ""),
        }
    )
    assert await host_checksum(host, _cell(POSIX), _PATH) is None


@pytest.mark.asyncio
async def test_host_checksum_raises_when_a_file_that_is_there_cannot_be_read() -> None:
    host = _TableHost(
        {
            f"md5sum {_PATH}": (Status.Failed, f"md5sum: {_PATH}: Permission denied"),
            f"test -f {_PATH}": (Status.Success, ""),
        }
    )
    with pytest.raises(InstrumentError, match="Permission denied"):
        await host_checksum(host, _cell(POSIX), _PATH)


@pytest.mark.asyncio
async def test_host_checksum_raises_when_absence_is_not_confirmed() -> None:
    host = _TableHost(
        {
            f"md5sum {_PATH}": (Status.Failed, "", -1),
            f"test -f {_PATH}": (Status.Failed, "", -1),
        }
    )
    with pytest.raises(InstrumentError, match="-1"):
        await host_checksum(host, _cell(POSIX), _PATH)


@pytest.mark.asyncio
async def test_host_checksum_answers_none_for_a_zephyr_file_that_is_not_there() -> None:
    absent = f"Failed to obtain file {_PATH} (err: -2)"
    host = _TableHost({f"fs read {_PATH}": (Status.Failed, absent)})
    assert await host_checksum(host, _cell(_ZEPHYR), _PATH) is None


@pytest.mark.asyncio
async def test_host_checksum_reads_gnu_md5sum_s_escape_marker() -> None:
    host = _TableHost({f"md5sum {_PATH}": (Status.Success, f"\\{_SUM}  {_PATH}\\n")})
    assert await host_checksum(host, _cell(POSIX), _PATH) == _SUM


@pytest.mark.asyncio
async def test_host_checksum_raises_an_instrument_error_for_a_malformed_answer() -> None:
    host = _TableHost({f"md5sum {_PATH}": (Status.Success, "not-a-sum")})
    with pytest.raises(InstrumentError, match="no checksum"):
        await host_checksum(host, _cell(POSIX), _PATH)


@pytest.mark.asyncio
async def test_host_checksum_raises_an_instrument_error_for_an_unreadable_dump() -> None:
    host = _TableHost({f"fs read {_PATH}": (Status.Success, "garbage")})
    with pytest.raises(InstrumentError, match="no readable dump"):
        await host_checksum(host, _cell(_ZEPHYR), _PATH)


def test_an_instrument_error_inside_a_part_propagates() -> None:
    assert not issubclass(InstrumentError, AssertionError)
    parts = Parts("cell")
    with pytest.raises(InstrumentError), parts.part("put"):
        raise InstrumentError("unreadable")
    parts.finish()


_ABSENT_ANSWERS = {
    "POSIX": (POSIX, f"test -f {_PATH}", ""),
    "Zephyr": (_ZEPHYR, f"fs read {_PATH}", f"Failed to obtain file {_PATH} (err: -2)"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("userland", list(_ABSENT_ANSWERS))
async def test_absent_on_host_reads_absence_and_refuses_any_other_failure(userland: str) -> None:
    words, command, absent = _ABSENT_ANSWERS[userland]
    there = _TableHost({command: (Status.Success, "")})
    assert await absent_on_host(there, _cell(words), _PATH) is False
    gone = _TableHost({command: (Status.Failed, absent)})
    assert await absent_on_host(gone, _cell(words), _PATH) is True
    other = _TableHost({command: (Status.Failed, "Permission denied (err: -13)")})
    with pytest.raises(InstrumentError, match="Permission denied"):
        await absent_on_host(other, _cell(words), _PATH)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [f"Not a file {_PATH}", f"Note a file {_PATH}"])
async def test_a_zephyr_directory_reads_as_no_regular_file(answer: str) -> None:
    """A Zephyr ``fs read`` of a directory, in both measured spellings, is no file."""
    host = _TableHost({f"fs read {_PATH}": (Status.Failed, answer)})
    assert await regular_file_at(host, _cell(_ZEPHYR), _PATH) is False
    assert await absent_on_host(host, _cell(_ZEPHYR), _PATH) is True


@pytest.mark.asyncio
async def test_nothing_at_refuses_whatever_is_there_and_an_unreadable_answer() -> None:
    """``test -e`` succeeding is a leftover of any kind; a failure that is not absence raises."""
    command = f"test -e {_PATH}"
    gone = _TableHost({command: (Status.Failed, "", 1)})
    await assert_nothing_at(gone, _cell(POSIX), [_PATH], label="cell")
    there = _TableHost({command: (Status.Success, "")})
    with pytest.raises(AssertionError, match="the test left"):
        await assert_nothing_at(there, _cell(POSIX), [_PATH], label="cell")
    refused = _TableHost({command: (Status.Failed, "", 127)})
    with pytest.raises(InstrumentError):
        await assert_nothing_at(refused, _cell(POSIX), [_PATH], label="cell")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [-1, 2, 127])
async def test_a_posix_read_is_absence_only_with_exit_status_1(status: int) -> None:
    host = _TableHost({f"test -f {_PATH}": (Status.Failed, "", status)})
    with pytest.raises(InstrumentError, match=str(status)):
        await absent_on_host(host, _cell(POSIX), _PATH)


@pytest.mark.asyncio
async def test_dir_at_reads_a_directory_and_its_absence_and_refuses_any_other_failure() -> None:
    command = f"test -d {_PATH}"
    there = _TableHost({command: (Status.Success, "")})
    assert await dir_at(there, _cell(POSIX), _PATH, label="cell") is True
    gone = _TableHost({command: (Status.Failed, "")})
    assert await dir_at(gone, _cell(POSIX), _PATH, label="cell") is False
    for answer in [(Status.Failed, "", -1), (Status.Failed, "test: Permission denied", 1)]:
        other = _TableHost({command: answer})
        with pytest.raises(InstrumentError):
            await dir_at(other, _cell(POSIX), _PATH, label="cell")


@pytest.mark.asyncio
@pytest.mark.parametrize("userland", list(_ABSENT_ANSWERS))
async def test_regular_file_at_reads_a_file_and_its_absence_and_refuses_any_other_failure(
    userland: str,
) -> None:
    words, command, absent = _ABSENT_ANSWERS[userland]
    there = _TableHost({command: (Status.Success, "")})
    assert await regular_file_at(there, _cell(words), _PATH) is True
    gone = _TableHost({command: (Status.Failed, absent)})
    assert await regular_file_at(gone, _cell(words), _PATH) is False
    other = _TableHost({command: (Status.Failed, "Permission denied (err: -13)")})
    with pytest.raises(InstrumentError, match="Permission denied"):
        await regular_file_at(other, _cell(words), _PATH)


_LISTING = f"fs ls {_PATH.parent}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("listing", "there"),
    [
        (f"gw0_a.bin\n{_PATH.name}\n", True),
        (f"gw0_a.bin\n{_PATH.name}/\n", True),
        (f"      34 fanout.bin\n       0 {_PATH.name}\n", True),
        (f"      34 fanout.bin\n       0 {_PATH.name}/\n", True),
        ("gw0_a.bin\n", False),
        ("      34 fanout.bin\n", False),
        (f"{_PATH.name}-2/\n      34 x{_PATH.name}\n", False),
        ("", False),
    ],
    ids=[
        "a name per line",
        "a name per line with a trailing slash",
        "a size column",
        "a size column with a trailing slash",
        "a name per line without it",
        "a size column without it",
        "only names that hold it",
        "an empty directory",
    ],
)
async def test_dir_at_on_zephyr_reads_the_parent_s_listing(listing: str, there: bool) -> None:
    host = _TableHost({_LISTING: (Status.Success, listing)})
    assert await dir_at(host, _cell(_ZEPHYR), _PATH, label="cell") is there
    assert host.commands == [_LISTING]


@pytest.mark.asyncio
async def test_dir_at_on_zephyr_refuses_a_failed_listing() -> None:
    failed = f"Failed to open directory {_PATH.parent} (err: -2)"
    host = _TableHost({_LISTING: (Status.Failed, failed, -8)})
    with pytest.raises(InstrumentError, match="Failed to open"):
        await dir_at(host, _cell(_ZEPHYR), _PATH, label="cell")


class _RaisingHost(_TableHost):
    """Raises for the commands in *raising*, answers the rest from the table."""

    def __init__(self, answers: "dict[str, tuple[Status, str]]", raising: "set[str]") -> None:
        super().__init__(answers)
        self.raising = raising

    async def run(self, command: str) -> Results:
        if command in self.raising:
            self.commands.append(command)
            raise ConnectionError(command)
        return await super().run(command)


@pytest.mark.asyncio
async def test_remove_all_tries_every_path_and_answers_what_it_could_not_remove() -> None:
    paths = [_PATH / name for name in ("a", "b", "c")]
    host = _RaisingHost(
        {f"rm {paths[1]}": (Status.Failed, "no such file"), f"rm {paths[2]}": (Status.Success, "")},
        raising={f"rm {paths[0]}"},
    )
    assert await remove_all(host, _cell(POSIX), paths) == paths[:2]
    assert host.commands == [f"rm {path}" for path in paths]


@pytest.mark.asyncio
async def test_place_on_host_refuses_more_than_it_can_place() -> None:
    with pytest.raises(ValueError, match="more than one command"):
        await place_on_host(
            _TableHost({}), _cell(POSIX), _PATH, b"x" * (PLACED_MAX + 1), label="cell"
        )


@pytest.mark.asyncio
async def test_place_on_host_checks_what_landed() -> None:
    honest = _TableHost(
        {
            f"printf '\\101\\102\\103' > {_PATH}": (Status.Success, ""),
            f"md5sum {_PATH}": (Status.Success, f"{_SUM}  {_PATH}"),
        }
    )
    await place_on_host(honest, _cell(POSIX), _PATH, b"ABC", label="cell")
    other = md5_of(b"XYZ")
    lying = _TableHost(
        {
            f"printf '\\101\\102\\103' > {_PATH}": (Status.Success, ""),
            f"md5sum {_PATH}": (Status.Success, f"{other}  {_PATH}"),
        }
    )
    with pytest.raises(AssertionError):
        await place_on_host(lying, _cell(POSIX), _PATH, b"ABC", label="cell")


@pytest.mark.asyncio
async def test_place_on_host_writes_hex_on_a_zephyr_shell() -> None:
    dump = "File size: 3\n00000000  41 42 43                                         ABC"
    host = _TableHost(
        {
            f"fs write {_PATH} -o 0 41 42 43": (Status.Success, ""),
            f"fs read {_PATH}": (Status.Success, dump),
        }
    )
    await place_on_host(host, _cell(_ZEPHYR), _PATH, b"ABC", label="cell")


@pytest.mark.asyncio
async def test_assert_put_landed(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.write_bytes(b"ABC")
    match = _TableHost({f"md5sum {_PATH}": (Status.Success, f"{_SUM}  {_PATH}")})
    await assert_put_landed(match, _cell(POSIX), source=source, landed=_PATH, label="cell")

    other = md5_of(b"XYZ")
    mismatch = _TableHost({f"md5sum {_PATH}": (Status.Success, f"{other}  {_PATH}")})
    with pytest.raises(AssertionError, match=other):
        await assert_put_landed(mismatch, _cell(POSIX), source=source, landed=_PATH, label="cell")

    absent = _TableHost(
        {f"md5sum {_PATH}": (Status.Failed, ""), f"test -f {_PATH}": (Status.Failed, "")}
    )
    with pytest.raises(AssertionError, match="absent"):
        await assert_put_landed(absent, _cell(POSIX), source=source, landed=_PATH, label="cell")
