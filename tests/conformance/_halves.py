"""Each half of a transfer checked alone, with the cell's own commands.

A put is read back on the host by a checksum the host computes, never by a
get; a get fetches a file the host's own shell placed, never one a put
landed. So a break in one half cannot hide behind, or be blamed on, the
other. Every command of the instrument reaches the host through ``run`` and every value
read passes :func:`~tests.conformance._framing.clean`; the one command of otto's own,
the mount of a Zephyr FAT disk, goes through the host's transfer backend (see
:func:`ensure_mounted`). Removals are not here: they go through
:mod:`tests.conformance._controls`, which mounts the disk the same way.

A read the instrument cannot make sense of raises :class:`InstrumentError`,
which is not an ``AssertionError``: no part absorbs it and no expected
failure is bounded by it.
"""

import hashlib
import re
import shlex
from collections.abc import Awaitable, Callable, Collection, Sequence
from pathlib import Path, PurePath, PurePosixPath

from otto.host.embedded_host import EmbeddedHost
from otto.host.host import BaseHost
from otto.host.transfer.console import ConsoleFileTransfer
from otto.result import CommandResult, Result
from tests.conformance._framing import clean
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._transfer import transfer_backend_of
from tests.conformance._vocabulary import Vocabulary, quoted

PLACED_MAX = 24
"""The most bytes :func:`place_on_host` places: one ``fs write`` command on a Zephyr shell."""

_HEXDUMP_COLS = 16
_SIZE_RE = re.compile(r"^File size:\s*(\d+)\s*$")
_OFFSET_RE = re.compile(r"^([0-9A-Fa-f]{8})  (.*)$")
_HEX_TOKEN_RE = re.compile(r"[0-9A-Fa-f]{2}")
_MD5_RE = re.compile(r"^\\?([0-9a-f]{32})$")


class InstrumentError(Exception):
    """A read of the host that answers nothing the instrument can judge."""


def md5_of(data: bytes) -> str:
    """The MD5 of *data*, as lowercase hex."""
    return hashlib.md5(data).hexdigest()  # noqa: S324 - a checksum, not security


def _hex_field(rest: str, line: str) -> "list[str]":
    """The hex tokens at the start of *rest*: at most 16, single-spaced.

    A full field ends after the 16th token, at a separator or the end of the
    line. A short field ends at a tab or at two or more spaces, a space before
    a tab is taken, and it ends at the line's end only after one space: a
    short row that ends on a token could be ending on its ascii column.
    """
    tokens: "list[str]" = []
    pos = 0
    while True:
        if not _HEX_TOKEN_RE.fullmatch(rest[pos : pos + 2]):
            raise ValueError(f"not a hexdump line: {line!r}")
        tokens.append(rest[pos : pos + 2])
        pos += 2
        after = rest[pos : pos + 2]
        if len(tokens) == _HEXDUMP_COLS:
            if after[:1] not in ("", " ", "\t"):
                raise ValueError(f"not a hexdump line: {line!r}")
            return tokens
        if after[:1] == "\t" or after in (" ", "  ", " \t"):
            return tokens
        if after[:1] != " ":
            raise ValueError(f"not a hexdump line: {line!r}")
        pos += 1


def decode_hexdump(output: str) -> bytes:
    """The bytes an ``fs read`` dump holds; ValueError for any line it cannot account for.

    An optional ``File size: N`` line, then lines of an eight-digit offset, two
    spaces, the hex bytes and the ascii column, which is never read. Offsets
    run contiguous from 0, every line but the last holds 16 bytes, and the
    total equals N when N is given.
    """
    size: "int | None" = None
    data = bytearray()
    full = True
    for raw in output.splitlines():
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        sized = _SIZE_RE.match(line.strip())
        if sized:
            if size is not None or data:
                raise ValueError(f"a size line out of place: {line!r}")
            size = int(sized.group(1))
            continue
        row = _OFFSET_RE.match(line)
        if row is None:
            raise ValueError(f"not a hexdump line: {line!r}")
        if not full:
            raise ValueError(f"a line follows a short line: {line!r}")
        offset = int(row.group(1), 16)
        if offset != len(data):
            raise ValueError(f"offset {offset:#x} where {len(data):#x} was due: {line!r}")
        chunk = bytes.fromhex("".join(_hex_field(row.group(2), line)))
        full = len(chunk) == _HEXDUMP_COLS
        data += chunk
    if size is not None and size != len(data):
        raise ValueError(f"the dump holds {len(data)} bytes but says File size: {size}")
    return bytes(data)


def _octal(data: bytes) -> str:
    return "".join(f"\\{byte:03o}" for byte in data)


def _hex(data: bytes) -> str:
    return " ".join(f"{byte:02x}" for byte in data)


def _bytes_command(template: str, words: Vocabulary, path: PurePath, data: bytes) -> str:
    return template.format(path=quoted(words, path), octal=_octal(data), hex=_hex(data))


async def ensure_mounted(host: BaseHost) -> None:
    """Have *host* mount its filesystem, by otto's own rule, before the suite touches it.

    A Zephyr FAT disk is mounted by the host's first transfer, not at boot, so
    a read or write the suite makes with the guest's own shell before any
    transfer answers ``-2``. The host's transfer backend already decides whether
    a mount is due (a read-only probe first, never a mount that may fail, and
    no mount for a filesystem that has none); this asks it, and states nothing
    of the probe or the command. A host that is not an embedded one (every unix cell) has
    nothing to mount. An embedded host whose transfer backend is not a console one cannot
    be asked: if its filesystem has a mount command that is an :class:`InstrumentError`
    naming the transfer, and if it has none there is nothing to mount.
    """
    if not isinstance(host, EmbeddedHost):
        return
    try:
        transfer = transfer_backend_of(
            host, str(host.name), refusal_tail="the suite cannot ask it to mount the filesystem"
        )
    except AssertionError as unreadable:
        raise InstrumentError(str(unreadable)) from unreadable
    if isinstance(transfer, ConsoleFileTransfer):
        await transfer._ensure_mounted()
    elif host.filesystem.mount_cmd is not None:
        raise InstrumentError(
            f"{host.name}: its filesystem needs {host.filesystem.mount_cmd!r} but its transfer "
            f"{host.transfer!r} is not the console's, so nothing here can mount it"
        )


async def _read(host: BaseHost, resolved: ResolvedCell, command: str) -> CommandResult:
    """*command*'s answer on *host*, once judged clean.

    Every read and write this module makes of a host's filesystem passes here
    (:func:`_run` calls it), so the filesystem is mounted first. Removals mount it the
    same way (:func:`tests.conformance._controls.removal_answers`).
    """
    await ensure_mounted(host)
    try:
        return clean((await host.run(command)).only, resolved, command)
    except AssertionError as unclean:
        raise InstrumentError(str(unclean)) from unclean


async def _run(host: BaseHost, resolved: ResolvedCell, command: str) -> "tuple[bool, str]":
    """Whether *command* succeeded on *host*, and its output, once judged clean."""
    result = await _read(host, resolved, command)
    return result.is_ok, result.output


def reads_nothing_there(words: Vocabulary, result: CommandResult) -> bool:
    """Whether a failed read of a path is the userland's answer for nothing there.

    The output matches :attr:`~tests.conformance._vocabulary.Vocabulary.absent_answer_pattern`
    and, where the vocabulary names one, the exit status is
    :attr:`~tests.conformance._vocabulary.Vocabulary.absent_exit_status`.
    """
    if not re.search(words.absent_answer_pattern, result.output):
        return False
    return words.absent_exit_status is None or result.retcode == words.absent_exit_status


async def _there(host: BaseHost, resolved: ResolvedCell, command: str, what: str) -> bool:
    """Whether *command*, a read of whether *what*, answers yes.

    A failure is a no only when it is the answer for nothing there; any other
    failure raises :class:`InstrumentError`.
    """
    result = await _read(host, resolved, command)
    if result.is_ok:
        return True
    if reads_nothing_there(resolved.vocabulary, result):
        return False
    raise InstrumentError(
        f"{cell_label(resolved)}: reading whether {what} failed with "
        f"{result.retcode} {result.output!r}"
    )


def md5sum_answer(output: str) -> "str | None":
    """The checksum an ``md5sum`` line answers (its first field, a leading ``\\`` for an
    escaped name dropped), or ``None`` where it answers none: THE ONE READING of it."""
    fields = output.split()
    found = _MD5_RE.match(fields[0] if fields else "")
    return None if found is None else found.group(1)


async def host_checksum(host: BaseHost, resolved: ResolvedCell, path: PurePath) -> "str | None":
    """The MD5 of the file at *path*, computed on the host; None when no file is there.

    A failed read is None only when :func:`absent_on_host` confirms nothing is
    there; any other failure raises :class:`InstrumentError`.
    """
    words = resolved.vocabulary
    command = words.file_checksum_template.format(path=quoted(words, path))
    ok, output = await _run(host, resolved, command)
    label = cell_label(resolved)
    if not ok:
        if await absent_on_host(host, resolved, path):
            return None
        raise InstrumentError(f"{label}: {command!r} failed on a file that is there: {output!r}")
    if words.file_checksum_reading == "md5sum":
        found = md5sum_answer(output)
        if found is None:
            raise InstrumentError(f"{label}: {command!r} answered no checksum: {output!r}")
        return found
    if words.file_checksum_reading == "zephyr-hexdump":
        try:
            return md5_of(decode_hexdump(output))
        except ValueError as unread:
            raise InstrumentError(
                f"{label}: {command!r} answered no readable dump: {unread}"
            ) from unread
    raise ValueError(f"unknown checksum reading {words.file_checksum_reading!r}")


async def place_on_host(
    host: BaseHost, resolved: ResolvedCell, path: PurePath, data: bytes, *, label: str
) -> None:
    """Writes *data* to *path* with the host's own shell, then checks the host holds it."""
    if len(data) > PLACED_MAX:
        raise ValueError(f"{len(data)} bytes is more than one command places ({PLACED_MAX})")
    words = resolved.vocabulary
    command = _bytes_command(words.place_file_template, words, path, data)
    ok, output = await _run(host, resolved, command)
    assert ok, f"{label}: placing {path} failed: {command!r} answered {output!r}"
    held = await host_checksum(host, resolved, path)
    assert held == md5_of(data), (
        f"{label}: placed {path} but the host holds {held or 'absent'}, not {md5_of(data)}"
    )


async def place_empty_file(
    host: BaseHost, resolved: ResolvedCell, path: PurePath, *, label: str
) -> None:
    """Creates an empty file at *path* with the host's own shell, then checks it is there."""
    words = resolved.vocabulary
    template = words.place_empty_file_template
    assert template is not None, f"{label}: {cell_label(resolved)} has no empty-file command"
    command = template.format(path=quoted(words, path))
    ok, output = await _run(host, resolved, command)
    assert ok, f"{label}: creating the empty file {path} failed: {output!r}"
    held = await host_checksum(host, resolved, path)
    assert held == md5_of(b""), f"{label}: {path} holds {held or 'absent'}, not an empty file"


async def overwrite_first_byte(
    host: BaseHost, resolved: ResolvedCell, path: PurePath, byte: int, *, label: str
) -> None:
    """Overwrites the first byte of the file at *path* with *byte*, on the host."""
    words = resolved.vocabulary
    command = _bytes_command(words.overwrite_first_byte_template, words, path, bytes([byte]))
    ok, output = await _run(host, resolved, command)
    assert ok, f"{label}: overwriting the first byte of {path} failed: {output!r}"


async def make_dir(host: BaseHost, resolved: ResolvedCell, path: PurePath, *, label: str) -> None:
    """Creates the directory *path* on the host."""
    words = resolved.vocabulary
    command = words.make_dir_template.format(path=quoted(words, path))
    ok, output = await _run(host, resolved, command)
    assert ok, f"{label}: creating the directory {path} failed: {output!r}"


async def dir_at(host: BaseHost, resolved: ResolvedCell, path: PurePath, *, label: str) -> bool:
    """Whether a directory is at *path*; a failed read is judged as in :func:`absent_on_host`.

    Where the userland has no directory read (Zephyr), the parent's listing is
    read: yes when it holds an entry of *path*'s name, and a failed listing
    raises :class:`InstrumentError`.
    """
    words = resolved.vocabulary
    if words.dir_at_template is not None:
        command = words.dir_at_template.format(path=quoted(words, path))
        return await _there(host, resolved, command, f"a directory is at {path}")
    template = words.dir_listing_template
    assert template is not None, f"{label}: {cell_label(resolved)} has no directory read"
    command = template.format(path=quoted(words, path.parent))
    result = await _read(host, resolved, command)
    if not result.is_ok:
        raise InstrumentError(
            f"{cell_label(resolved)}: listing {path.parent} failed with "
            f"{result.retcode} {result.output!r}"
        )
    names = (line.split()[-1].rstrip("/") for line in result.output.splitlines() if line.strip())
    return path.name in names


async def assert_dirs_gone(
    host: BaseHost, resolved: ResolvedCell, paths: "Sequence[PurePath]", *, label: str
) -> None:
    """None of the directories *paths* is on the host after their removal."""
    left = [path for path in paths if await dir_at(host, resolved, path, label=label)]
    assert not left, f"{label}: the test left the directories {[str(p) for p in left]}"


ACCOUNT_TEMPLATE = "getent passwd {user}"
"""Prints one account's entry in the account database, seven fields between colons, the
sixth its home; fails for an account the database does not hold. GNU userlands only (no
BusyBox cell declares a second user to ask about)."""

_ACCOUNT_FIELDS, _HOME_FIELD = 7, 5


def _account_home(output: str, user: str) -> str:
    """The home *user*'s entry in the account database names; empty for any other answer."""
    fields = output.strip().split(":")
    return fields[_HOME_FIELD] if (len(fields), fields[0]) == (_ACCOUNT_FIELDS, user) else ""


async def login_home(
    host: BaseHost, resolved: ResolvedCell, *, label: str, user: "str | None" = None
) -> PurePath:
    """The login's home directory, as the host's shell names it; with *user*, that
    account's, as the account database names it, whether or not the directory exists."""
    command = (
        resolved.vocabulary.login_home_command
        if user is None
        else ACCOUNT_TEMPLATE.format(user=shlex.quote(user))
    )
    assert command is not None, f"{label}: {cell_label(resolved)} has no login home to ask for"
    ok, output = await _run(host, resolved, command)
    home = PurePosixPath(output.strip() if user is None else _account_home(output, user))
    assert ok, f"{label}: {command!r} failed on {cell_label(resolved)}: {output!r}"
    assert home.is_absolute(), (
        f"{label}: {command!r} named no absolute home on {cell_label(resolved)}: {output!r}"
    )
    return home


async def assert_put_landed(
    host: BaseHost, resolved: ResolvedCell, *, source: Path, landed: PurePath, label: str
) -> None:
    """The file at *landed* on the host holds exactly *source*'s bytes."""
    expected = md5_of(source.read_bytes())
    held = await host_checksum(host, resolved, landed)
    assert held == expected, (
        f"{label}: {landed} holds {held or 'absent'} on the host; {source.name} is {expected}"
    )


def assert_got(*, local: Path, placed: bytes, label: str) -> None:
    """*local* is a file holding exactly *placed*."""
    assert local.is_file(), f"{label}: nothing was fetched to {local}"
    held = md5_of(local.read_bytes())
    assert held == md5_of(placed), (
        f"{label}: {local} holds {held}; the host's file is {md5_of(placed)}"
    )


def regular_file_command(words: Vocabulary, path: PurePath) -> str:
    """The userland's read of whether a regular file is at *path*."""
    return words.regular_file_at_template.format(path=quoted(words, path))


def regular_file_answer(words: Vocabulary, result: CommandResult) -> "bool | None":
    """What :func:`regular_file_command`'s *result* says: a regular file is there, it is
    not (the userland's answer for nothing there, or for something that is not a file), or
    ``None`` for an answer that is neither."""
    if result.is_ok:
        return True
    not_a_file = words.not_a_file_answer_pattern
    if not_a_file is not None and re.search(not_a_file, result.output):
        return False
    if reads_nothing_there(words, result):
        return False
    return None


async def regular_file_at(host: BaseHost, resolved: ResolvedCell, path: PurePath) -> bool:
    """Whether a regular file is at *path* on the host.

    A failed read is a no when it is the userland's answer for nothing there
    (:attr:`~tests.conformance._vocabulary.Vocabulary.absent_answer_pattern`, with
    :attr:`~tests.conformance._vocabulary.Vocabulary.absent_exit_status` where one is
    named) or for something there that is not a file
    (:attr:`~tests.conformance._vocabulary.Vocabulary.not_a_file_answer_pattern`).
    Any other failure raises :class:`InstrumentError`.
    """
    words = resolved.vocabulary
    result = await _read(host, resolved, regular_file_command(words, path))
    answer = regular_file_answer(words, result)
    if answer is not None:
        return answer
    raise InstrumentError(
        f"{cell_label(resolved)}: reading whether a file is at {path} failed with "
        f"{result.retcode} {result.output!r}"
    )


async def absent_on_host(host: BaseHost, resolved: ResolvedCell, path: PurePath) -> bool:
    """Whether no regular file is at *path* on the host, read as :func:`regular_file_at` reads."""
    return not await regular_file_at(host, resolved, path)


async def files_left(
    host: BaseHost, resolved: ResolvedCell, paths: "Sequence[PurePath]"
) -> "list[PurePath]":
    """Which of *paths* still hold a regular file on the host."""
    return [path for path in paths if not await absent_on_host(host, resolved, path)]


async def assert_all_absent(
    host: BaseHost, resolved: ResolvedCell, paths: "Sequence[PurePath]", *, label: str
) -> None:
    """No file is left at any of *paths*: what a test created is gone."""
    left = await files_left(host, resolved, paths)
    assert not left, f"{label}: the test left {[str(path) for path in left]} on the host"


async def assert_nothing_at(
    host: BaseHost, resolved: ResolvedCell, paths: "Sequence[PurePath]", *, label: str
) -> None:
    """Nothing of any kind, file or directory, is left at any of *paths*."""
    words = resolved.vocabulary
    template = words.anything_at_template
    assert template is not None, (
        f"{label}: {cell_label(resolved)} cannot read whether a path exists"
    )
    left = [
        path
        for path in paths
        if await _there(
            host, resolved, template.format(path=quoted(words, path)), f"anything is at {path}"
        )
    ]
    assert not left, f"{label}: the test left {[str(path) for path in left]} on the host"


async def assert_landed_only_here(
    host: BaseHost,
    resolved: ResolvedCell,
    *,
    here: PurePath,
    absent: "Sequence[PurePath]",
    source_md5: str,
    label: str,
) -> None:
    """The file at *here* holds the source, and no file is at any of *absent*."""
    held = await host_checksum(host, resolved, here)
    assert held == source_md5, (
        f"{label}: {here} holds {held or 'absent'} on the host; the source is {source_md5}"
    )
    for there in absent:
        assert await absent_on_host(host, resolved, there), (
            f"{label}: a file sits at {there} as well as at {here}"
        )


def assert_holds_only(directory: Path, names: "Collection[str]", label: str) -> None:
    """The local *directory* holds no name outside *names*."""
    held = {path.name for path in directory.iterdir()}
    extra = sorted(held - set(names))
    assert not extra, f"{label}: the get left {extra} in {directory}, beside {sorted(names)}"


def placed_bytes(token: str, tag: bytes = b"g") -> bytes:
    """A source the host's shell places: line endings, a NUL and non-UTF-8 bytes, at most 24."""
    return tag + b"\r\n\x00\xff\xfe-" + token.encode() + b"\n"


def local_source(directory: Path, name: str, data: bytes) -> Path:
    """A file named *name* holding *data* in *directory*, which is created if needed."""
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / name
    source.write_bytes(data)
    return source


def fresh_dir(tmp_path: Path, name: str) -> Path:
    """A new empty directory *name* under *tmp_path*."""
    directory = tmp_path / name
    directory.mkdir()
    return directory


def assert_ok(result: Result, what: str, label: str) -> None:
    """*result* reports success."""
    assert result.is_ok, f"{label}: {what} reported {result.status!r} -- {result.msg!r}"


async def refuses(judge: "Callable[[], Awaitable[None] | None]") -> bool:
    """Whether *judge* fails with an AssertionError; a judge that reads nothing may be plain."""
    try:
        pending = judge()
        if pending is not None:
            await pending
    except AssertionError:
        return True
    return False
