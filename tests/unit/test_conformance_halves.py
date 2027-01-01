"""The half-by-half transfer instrument and the failed-parts exception, with no host.

A scripted host answers the cell's own commands from a table, so each read
the instrument makes is checked for what it concludes from an answer: a
checksum, an absent file, or a malformed reply.
"""

import asyncio
import contextlib
import dataclasses
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from otto.host import ZephyrHost
from otto.host.element import Element
from otto.host.embedded_filesystem import (
    EmbeddedFileSystem,
    FatRamFileSystem,
    LittleFsFileSystem,
)
from otto.host.errors import PasswordRefusedError
from otto.logger.mode import LogMode
from otto.result import CommandResult, Result, Results, Status
from tests._fixtures.profiles import Cell
from tests.conformance import _options
from tests.conformance import test_frame_app_shell_contract as app_shell
from tests.conformance import test_frame_identity_contract as frame_identity
from tests.conformance._controls import assert_bed_left_clean, remove_all, remove_landed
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
from tests.conformance._parts import (
    KnownFailure,
    Parts,
    PartsFailed,
    parts_failed,
)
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
    with parts.bounded("put"):
        pass
    parts.finish()


def test_parts_with_two_failures_raises_the_two_name_class() -> None:
    parts = Parts("cell")
    with parts.bounded("put"):
        raise AssertionError("put text")
    with parts.bounded("get"):
        raise AssertionError("get text")
    with pytest.raises(parts_failed("get", "put")) as raised:
        parts.finish()
    assert "put text" in str(raised.value)
    assert "get text" in str(raised.value)
    assert type(raised.value) is parts_failed("get", "put")


def test_parts_keeps_both_messages_of_a_name_that_fails_twice() -> None:
    parts = Parts("cell")
    with parts.bounded("put"):
        raise AssertionError("first put")
    with parts.bounded("put"):
        raise AssertionError("second put")
    with pytest.raises(parts_failed("put")) as raised:
        parts.finish()
    assert type(raised.value) is parts_failed("put")
    assert "first put" in str(raised.value)
    assert "second put" in str(raised.value)


def test_a_part_its_module_does_not_list_is_refused_and_not_run():
    """A known failure is declared from that list, so the list has to be what is asked."""
    parts = Parts("cell", ["put"])
    ran = []
    with (
        pytest.raises(AssertionError, match="asks 'get', which its module does not list") as raised,
        parts.bounded("get"),
    ):
        ran.append("get")
    assert not isinstance(raised.value, PartsFailed)
    assert not ran


def test_a_listed_part_never_asked_fails_an_item_with_no_failure():
    parts = Parts("cell", ["put", "get"])
    with parts.bounded("put"):
        pass
    with pytest.raises(PartsFailed, match=r"without asking \['get'\]") as raised:
        parts.finish()
    assert (raised.value.parts, raised.value.left) == (set(), {"get": []})
    with parts.bounded("get", known=False):
        pass
    parts.finish()


@pytest.mark.parametrize("known", [True, False])
def test_a_part_left_because_another_failed_is_named_beside_it(known):
    parts = Parts("cell", ["put", "get"])
    with parts.bounded("put", known):
        raise AssertionError("broken")
    parts.leave("get", after=["put"])
    with pytest.raises(PartsFailed, match=r"not asked after that: \['get'\]") as raised:
        parts.finish()
    assert (raised.value.parts == {"put"}) is known


@pytest.mark.parametrize(
    ("hides", "absorbed"), [({"get"}, True), (set(), False), ({"get", "after"}, False)]
)
def test_a_known_failure_hides_exactly_the_parts_it_is_said_to(hides, absorbed):
    """One part more or fewer left unasked is an error of its own, never the known failure."""
    known = KnownFailure("the defect", parts_failed("put"), hides=frozenset(hides))
    parts = Parts("cell", ["put", "get"], known)
    with parts.bounded("put"):
        raise AssertionError("broken")
    parts.leave("get", after=["put"])
    with pytest.raises(PartsFailed) as raised:
        parts.finish()
    assert isinstance(raised.value, known.raises) is absorbed
    assert (raised.value.parts, raised.value.left) == ({"put"}, {"get": ["put"]})


def test_a_failure_excuses_no_part_that_was_not_left_for_it():
    """Else a known failure would hide that the item stopped asking what comes after it."""
    parts = Parts("cell", ["put", "get", "after"])
    with parts.bounded("put"):
        raise AssertionError("broken")
    parts.leave("get", after=["put"])
    with pytest.raises(PartsFailed, match=r"without asking \['after'\]\n\[put\] broken") as raised:
        parts.finish()
    assert not isinstance(raised.value, parts_failed("put"))
    assert (raised.value.parts, raised.value.left) == ({"put"}, {"get": ["put"], "after": []})


def test_a_part_is_not_left_for_one_that_did_not_fail():
    parts = Parts("cell", ["put", "get"])
    with parts.bounded("put"):
        pass
    with pytest.raises(AssertionError, match="left unasked, and none of"):
        parts.leave("get", after=["put"])


@pytest.mark.parametrize("asked_first", [True, False])
def test_a_part_that_was_asked_is_never_left_too(asked_first):
    """Else the known failure would hide a part that could be asked after all."""
    parts = Parts("cell", ["put", "get"])
    if asked_first:
        with parts.bounded("get"):
            pass
    with parts.bounded("put"):
        raise AssertionError("broken")
    if not asked_first:
        parts.leave("get", after=["put"])
    with pytest.raises(AssertionError, match="both asked and left unasked"):
        parts.leave("get", after=["put"]) if asked_first else parts.bounded("get")


def test_parts_lets_any_other_exception_through_at_once() -> None:
    parts = Parts("cell")
    with pytest.raises(KeyError), parts.bounded("put"):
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
    with pytest.raises(InstrumentError), parts.bounded("put"):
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


_MOUNT = "fs mount fat /RAM:"
_PLACED = PurePosixPath("/RAM:/placed.bin")


class _ZephyrGuest:
    """A guest shell that answers ``-2`` to ``fs`` until its FAT disk is mounted.

    The host's own transfer backend and the suite's ``run`` share its one
    console, as on the bed, so a mount either of them issues is counted once.
    """

    def __init__(self, filesystem: EmbeddedFileSystem, *, mounted: bool) -> None:
        self.filesystem = filesystem
        self.mounted = mounted
        self.commands: "list[str]" = []
        self.store: "dict[str, bytes]" = {}

    @property
    def mounts(self) -> int:
        return self.commands.count(_MOUNT)

    async def exec_cmd(self, command: str, timeout: "float | None" = None) -> CommandResult:
        self.commands.append(command)
        words = command.split()
        status, output, code = Status.Success, "", 0
        if command == "fs ls /":
            output = "RAM:/" if self.mounted else ""
        elif command == _MOUNT:
            if self.mounted:
                status, output, code = Status.Failed, "Error mounting FAT fs [-16]", -16
            self.mounted = True
        elif not self.mounted:
            status, output, code = Status.Failed, f"Failed to open {words[2]} (-2)", -2
        elif words[:2] == ["fs", "write"]:
            self.store[words[2]] = bytes(int(token, 16) for token in words[5:])
        elif words[:2] == ["fs", "read"]:
            data = self.store[words[2]]
            hexed = " ".join(f"{byte:02x}" for byte in data)
            output = f"File size: {len(data)}\n00000000  {hexed:<48} {data.decode()}"
        return CommandResult(status=status, output=output, command=command, retcode=code)


def _zephyr_host(guest: _ZephyrGuest) -> ZephyrHost:
    """A real ``ZephyrHost`` of the guest's filesystem whose console session is the guest.

    ``run`` and the transfer backend's own commands both reach it through the host's
    session manager, as on the bed, so the mount otto sends is the one counted.
    """
    host = ZephyrHost(
        ip="192.0.2.1",
        element=Element(name="scripted"),
        log=LogMode.QUIET,
        filesystem=guest.filesystem,
    )

    async def run_cmd(*, cmd: str, **_: object) -> CommandResult:
        return await guest.exec_cmd(cmd)

    host._session_mgr = AsyncMock()
    host._session_mgr.ambient_user = None
    host._session_mgr.run_cmd.side_effect = run_cmd
    host._connections = None  # type: ignore[assignment]  # nothing to close at collection
    return host


@pytest.mark.asyncio
async def test_an_unmounted_fat_guest_is_mounted_once_before_the_first_placement() -> None:
    guest = _ZephyrGuest(FatRamFileSystem(), mounted=False)
    host = _zephyr_host(guest)
    await place_on_host(host, _cell(_ZEPHYR), _PLACED, b"ABC", label="cell")
    await place_on_host(host, _cell(_ZEPHYR), _PLACED, b"XYZ", label="cell")
    assert guest.mounts == 1
    first_write = next(i for i, c in enumerate(guest.commands) if c.startswith("fs write"))
    assert guest.commands.index(_MOUNT) < first_write


@pytest.mark.asyncio
async def test_an_already_mounted_fat_guest_gets_no_mount() -> None:
    guest = _ZephyrGuest(FatRamFileSystem(), mounted=True)
    host = _zephyr_host(guest)
    await place_on_host(host, _cell(_ZEPHYR), _PLACED, b"ABC", label="cell")
    assert guest.mounts == 0


@pytest.mark.asyncio
async def test_a_fat_guest_with_a_transfer_that_cannot_mount_it_is_refused() -> None:
    guest = _ZephyrGuest(FatRamFileSystem(), mounted=False)
    host = _zephyr_host(guest)
    host._file_transfer = AsyncMock()
    with pytest.raises(InstrumentError, match=r"fs mount fat /RAM:.*transfer 'console'"):
        await place_on_host(host, _cell(_ZEPHYR), _PLACED, b"ABC", label="cell")
    assert guest.commands == []


@pytest.mark.asyncio
async def test_a_guest_with_no_mount_command_and_another_transfer_is_left_alone() -> None:
    guest = _ZephyrGuest(LittleFsFileSystem(), mounted=True)
    host = _zephyr_host(guest)
    host._file_transfer = AsyncMock()
    await place_on_host(host, _cell(_ZEPHYR), _PLACED, b"ABC", label="cell")
    assert guest.mounts == 0


@pytest.mark.asyncio
async def test_a_filesystem_with_no_mount_command_gets_none() -> None:
    guest = _ZephyrGuest(LittleFsFileSystem(), mounted=True)
    host = _zephyr_host(guest)
    await place_on_host(host, _cell(_ZEPHYR), _PLACED, b"ABC", label="cell")
    assert guest.mounts == 0
    assert "fs ls /" not in guest.commands


def _first_mount_precedes_every_removal(guest: _ZephyrGuest) -> None:
    removals = [i for i, c in enumerate(guest.commands) if c.startswith("fs rm")]
    assert removals, guest.commands
    assert guest.mounts == 1
    assert guest.commands.index(_MOUNT) < removals[0], guest.commands


@pytest.mark.asyncio
async def test_remove_all_mounts_a_fresh_fat_guest_before_its_first_removal() -> None:
    guest = _ZephyrGuest(FatRamFileSystem(), mounted=False)
    await remove_all(_zephyr_host(guest), _cell(_ZEPHYR), [_PLACED])
    _first_mount_precedes_every_removal(guest)


@pytest.mark.asyncio
async def test_remove_landed_mounts_a_fresh_fat_guest_before_its_removal() -> None:
    guest = _ZephyrGuest(FatRamFileSystem(), mounted=False)
    await remove_landed(_zephyr_host(guest), _ZEPHYR, Path(_PLACED))
    _first_mount_precedes_every_removal(guest)


@pytest.mark.asyncio
async def test_the_missing_directory_clean_up_mounts_a_fresh_fat_guest_before_its_rm() -> None:
    from tests.conformance.test_transfer_contract import _clear_missing_dir

    guest = _ZephyrGuest(FatRamFileSystem(), mounted=False)
    await _clear_missing_dir(_zephyr_host(guest), Path("/RAM:/gone"), "f.bin")
    assert guest.commands == ["fs ls /", _MOUNT, "fs rm /RAM:/gone/f.bin", "fs rm /RAM:/gone"]


class _FailingRunHost(_TableHost):
    """Raises *error* for every command: a console that is gone."""

    def __init__(self, error: BaseException) -> None:
        super().__init__({})
        self.error = error

    async def run(self, command: str) -> Results:
        self.commands.append(command)
        raise self.error


@pytest.mark.asyncio
async def test_a_removal_that_raises_is_answered_as_a_failed_result_and_the_next_still_runs() -> (
    None
):
    host = _FailingRunHost(ConnectionError("console gone"))
    first = await remove_landed(host, POSIX, _PATH / "a")
    second = await remove_landed(host, POSIX, _PATH / "b")
    assert [first.is_ok, second.is_ok] == [False, False]
    assert host.commands == [f"rm {_PATH / 'a'}", f"rm {_PATH / 'b'}"]
    assert "ConnectionError: console gone" in first.output


@pytest.mark.asyncio
async def test_a_body_that_failed_keeps_its_own_failure_through_a_removal_that_raises() -> None:
    host = _FailingRunHost(ConnectionError("console gone"))

    async def body_then_cleanup() -> None:
        try:
            raise ValueError("the transfer failed")
        finally:
            await remove_landed(host, POSIX, _PATH / "a")

    with pytest.raises(ValueError, match="the transfer failed"):
        await body_then_cleanup()


@pytest.mark.asyncio
async def test_a_removal_that_raised_fails_the_check_of_a_body_that_passed() -> None:
    host = _FailingRunHost(ConnectionError("console gone"))
    removed = await remove_landed(host, POSIX, _PATH / "a")
    with pytest.raises(AssertionError, match=r"could not remove .*ConnectionError: console gone"):
        assert_bed_left_clean(removed, _PATH / "a", _cell(POSIX).cell, POSIX)


@pytest.mark.asyncio
async def test_cancellation_is_not_swallowed_by_a_removal() -> None:
    host = _FailingRunHost(asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await remove_landed(host, POSIX, _PATH / "a")
    with pytest.raises(asyncio.CancelledError):
        await remove_all(host, _cell(POSIX), [_PATH / "a"])


@pytest.mark.asyncio
async def test_a_mount_step_that_cannot_reach_the_backend_is_an_instrument_error() -> None:
    host = _zephyr_host(_ZephyrGuest(FatRamFileSystem(), mounted=False))
    host._file_transfer = None  # type: ignore[assignment]
    with pytest.raises(InstrumentError, match="exposes no `_file_transfer`"):
        await place_on_host(host, _cell(_ZEPHYR), _PLACED, b"ABC", label="cell")


@pytest.mark.asyncio
async def test_a_mount_step_that_raises_is_a_failed_removal_not_a_raise() -> None:
    host = _zephyr_host(_ZephyrGuest(FatRamFileSystem(), mounted=False))
    host._file_transfer = None  # type: ignore[assignment]
    removed = await remove_landed(host, _ZEPHYR, Path(_PLACED))
    assert not removed.is_ok
    assert "InstrumentError" in removed.output


class _ContractHost:
    """A host the two transfer contracts can run on, whose transfers succeed (or are refused,
    for a missing directory) and whose removals raise for one command, when told to.

    ``get`` of a batch writes each file's own bytes, as the contract reads them back.
    """

    def __init__(self, *, raising_removal: int | None = None, put_ok: bool = True) -> None:
        self.removals: "list[str]" = []
        self.raised: "list[str]" = []
        self.raising_removal = raising_removal
        self.put_ok = put_ok
        self._file_transfer = SimpleNamespace(concurrency_limit=1)

    def _result(self, sources: "list[Path]", ok: bool) -> Result:
        status = Status.Success if ok else Status.Failed
        return Result(
            status=status, value={s: Result(status=status, msg="scripted") for s in sources}
        )

    async def put(self, src, dest, **_: object) -> Result:
        sources = list(src) if isinstance(src, list) else [src]
        # Into a directory that is not there the guest refuses; into the scratch directory, not.
        return self._result(sources, self.put_ok and "nodir" not in Path(dest).name)

    async def get(self, src, dest, **_: object) -> Result:
        from tests.conformance.test_transfer_contract import _indexed_payload

        sources = list(src) if isinstance(src, list) else [src]
        landing = Path(dest).name != "absent"
        if landing:
            for index, path in enumerate(sources):
                (Path(dest) / Path(path).name).write_bytes(_indexed_payload(index))
        return self._result(sources, landing)

    async def rm(self, *_: object, **__: object) -> None:
        return None

    async def run(self, command: str) -> Results:
        if command.startswith("rm "):
            self.removals.append(command)
            if len(self.removals) == self.raising_removal:
                self.raised.append(command)
                raise ConnectionError("console gone")
        if command.startswith("test -f"):
            entry = CommandResult(status=Status.Failed, output="", command=command, retcode=1)
        else:
            entry = CommandResult(status=Status.Success, output="", command=command, retcode=0)
        return Results(status=entry.status, _entries=[entry])


def _contract_cell(host: _ContractHost) -> ResolvedCell:
    @contextlib.asynccontextmanager
    async def open_host():
        yield host

    return dataclasses.replace(_cell(POSIX), open_host=open_host)


@pytest.mark.asyncio
async def test_the_batch_contract_fails_naming_the_file_whose_removal_raised(tmp_path) -> None:
    from tests.conformance.test_transfer_contract import (
        test_put_get_batch_lands_every_file_in_both_modes as batch,
    )

    host = _ContractHost(raising_removal=2)
    with pytest.raises(AssertionError, match="could not remove") as failed:
        await batch(_contract_cell(host), Path("/tmp/scratch"), tmp_path, "gw0")
    [named] = host.raised
    assert named.removeprefix("rm ") in str(failed.value)
    assert len(host.removals) == 4, "the removals after the raised one still ran"


@pytest.mark.asyncio
async def test_the_batch_contract_with_every_removal_answering_passes(tmp_path) -> None:
    from tests.conformance.test_transfer_contract import (
        test_put_get_batch_lands_every_file_in_both_modes as batch,
    )

    host = _ContractHost()
    await batch(_contract_cell(host), Path("/tmp/scratch"), tmp_path, "gw0")
    assert len(host.removals) == 8


@pytest.mark.asyncio
async def test_the_missing_directory_contract_fails_naming_the_file_whose_removal_raised(
    tmp_path,
) -> None:
    from tests.conformance.test_transfer_contract import (
        test_put_and_get_into_a_missing_directory_tell_the_truth as missing,
    )

    host = _ContractHost(raising_removal=1)
    with pytest.raises(AssertionError, match="could not remove") as failed:
        await missing(_contract_cell(host), Path("/tmp/scratch"), tmp_path, "gw0")
    [named] = host.raised
    assert named.removeprefix("rm ") in str(failed.value)


@pytest.mark.asyncio
async def test_the_missing_directory_contract_with_the_removal_answering_passes(tmp_path) -> None:
    from tests.conformance.test_transfer_contract import (
        test_put_and_get_into_a_missing_directory_tell_the_truth as missing,
    )

    await missing(_contract_cell(_ContractHost()), Path("/tmp/scratch"), tmp_path, "gw0")


@pytest.mark.asyncio
async def test_a_failed_body_is_the_error_reported_when_the_removal_raises_too(tmp_path) -> None:
    from tests.conformance.test_transfer_contract import (
        test_put_get_batch_lands_every_file_in_both_modes as batch,
    )

    host = _ContractHost(raising_removal=1, put_ok=False)
    with pytest.raises(AssertionError, match=r"put\(concurrent=True\) of 4 files reported"):
        await batch(_contract_cell(host), Path("/tmp/scratch"), tmp_path, "gw0")
    assert host.raised, "the removal did raise, and did not replace the body's failure"


# --- two controls whose own calls need a bed, their judges offered values -----------------------


_MYSQL_REPLY = """\
+--------+
| word   |
+--------+
| abcdef |
+--------+
1 row in set (0.00 sec)
"""


@pytest.mark.asyncio
async def test_the_mysql_control_refuses_each_thing_its_judge_reads(monkeypatch):
    await app_shell.assert_the_mysql_judge_refuses(_MYSQL_REPLY, "abcdef", "cell")
    honest = app_shell.mysql_mismatch
    for what, seen_as in (
        ("another column", lambda text: text.replace("| work ", "| word ")),
        ("a line after its last", lambda text: "\n".join(text.split("\n")[:7])),
    ):
        monkeypatch.setattr(
            app_shell,
            "mysql_mismatch",
            lambda text, *said, seen_as=seen_as: honest(seen_as(text), *said),
        )
        with pytest.raises(AssertionError, match=what):
            await app_shell.assert_the_mysql_judge_refuses(_MYSQL_REPLY, "abcdef", "cell")


@pytest.mark.asyncio
async def test_the_judge_of_a_road_owed_a_refusal_is_proved_on_values(monkeypatch):
    refusal = _options.owed_refusal(_options.Denied("someone", raises=PasswordRefusedError))
    assert refusal is not None
    await frame_identity.assert_a_road_owed_a_refusal_is_judged(refusal, "cell")

    async def takes_every_refusal(refusal, call):
        try:
            await call
        except refusal.raises:
            return None
        return "answered"

    monkeypatch.setattr(frame_identity, "raised_instead", takes_every_refusal)
    with pytest.raises(AssertionError, match="another account's was taken"):
        await frame_identity.assert_a_road_owed_a_refusal_is_judged(refusal, "cell")

    async def takes_everything(refusal, call):
        with contextlib.suppress(refusal.raises):
            await call

    monkeypatch.setattr(frame_identity, "raised_instead", takes_everything)
    with pytest.raises(AssertionError, match="an answer was taken"):
        await frame_identity.assert_a_road_owed_a_refusal_is_judged(refusal, "cell")
