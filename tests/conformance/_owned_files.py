"""A file only its owner may read, placed and removed as root, for the identity contracts.

A contract that proves a command ran as a user, and only as them, needs a
file that user must be refused: mode 600 and owned by someone else. This
module places one, proves it, and removes it; no call of it passes
``user=``, the road under test.

Everything goes through a SETUP HOST (:func:`setup_host`): the judged host
itself on a base cell, the base cell's login on a leg, whose own login may be
unable to elevate. Every step is elevated (``sudo=True``), so the owner can
be any account and root's read is proved, not assumed. On a base cell that
elevation is the login's own ``sudo=True``, the road a contract also judges:
if it does not reach root, root's read of the token fails as a fixture
fault, before any part is judged.

The judges of a read live here too, shared by every contract that reads such
a file (:func:`judge_refused`, :func:`judge_read`).

ONE ELEVATED CALL PLACES THE FILE, its body one quoted ``sh -c`` word. An
elevated ``run`` appends its command to ``sudo`` as an argv tail
(``otto.host.privilege``), so a bare ``umask 077; ... > path`` would elevate
its first word and run the rest as the login.

THE PROOFS ARE FIXTURE FAULTS. Placement, the owner and mode read back, and
root's read of the token each raise :class:`OwnedFileError` if they fail, so
a broken fixture never reads as a product break, and none of them runs
inside a judged part.

REMOVAL RUNS IN ``finally``, elevated, with ``rm`` rather than ``rm -f`` (a
success says a file was there and is not now; ``tests/conformance/_controls.py``,
``remove_command``), and the path is read once more after it: a removal that
answers success and leaves the file is a failure. Judged only once the body
has passed; when the body failed, its exception is the one raised and a
cleanup failure is logged beside it, never in its place.

POSIX userlands only: the owner and mode are read with ``stat`` (no
vocabulary spells it, and no Zephyr board has accounts).
"""

import contextlib
import dataclasses
import logging
import shlex
from collections.abc import AsyncIterator
from pathlib import Path, PurePath

from otto.host.host import BaseHost
from otto.result import CommandResult
from tests.conformance._controls import removal_answers, removal_succeeded, remove_command
from tests.conformance._framing import clean, judge_removals
from tests.conformance._halves import absent_on_host
from tests.conformance._options import Got, answered, completed, described, fresh_token
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import Vocabulary, quoted

_LOG = logging.getLogger(__name__)

OWNER_AND_MODE_TEMPLATE = "stat -c '%U %a' {path}"
"""Reads a file's owner by name and its permission bits in octal, as one line: exactly
:func:`owner_and_mode`'s answer, e.g. ``vagrant 600`` (measured on the bed's GNU
guests, 2026-12-18)."""

READ_REFUSED_TEMPLATE = "cat: {path}: Permission denied"
"""The line ``cat`` prints when the mode refuses the reader *path*, with
:data:`READ_REFUSED_STATUS` (measured on the bed's GNU guests, 2026-12-18)."""

READ_REFUSED_STATUS = 1
"""The status ``cat`` exits with when the mode refuses the reader (measured, as above)."""

OWNER_ONLY, READABLE = 0o600, 0o644
"""The mode a placed file has, and the mode :func:`opened_up` gives it."""


class OwnedFileError(Exception):
    """The fixture could not place, prove or remove its file: a fault of the fixture."""


@dataclasses.dataclass(frozen=True)
class OwnedFile:
    """A file placed by :func:`owned_file`."""

    path: Path
    """Where it is, on the cell's device."""

    token: str
    """Its whole content, one line."""

    owner: str
    """The account that owns it."""


def read_command(words: Vocabulary, path: PurePath) -> str:
    """The command that prints the file at *path*: what every road reads a file with."""
    return f"cat {quoted(words, path)}"


def read_refusal(path: PurePath) -> str:
    """The line the reader prints when the mode refuses it the file at *path*."""
    return READ_REFUSED_TEMPLATE.format(path=path)


def judge_refused(got: Got, file: OwnedFile, label: str, what: str) -> None:
    """*got* is the reader's own refusal of *file*: completed, its status, the line naming
    *file*'s path, and no token.

    THE ONE DENIAL JUDGE: a timeout, a call that never ran, a missing file or
    a refusal of another path is not a denial.
    """
    assert isinstance(got, CommandResult), f"{label}: {what}: {described(got)}"
    diagnostic = read_refusal(file.path)
    refused = (
        not got.timed_out
        and got.retcode == READ_REFUSED_STATUS
        and diagnostic in got.output.split("\n")
        and file.token not in got.output
    )
    assert refused, (
        f"{label}: {what} read what it should not: {described(got)}; a refusal is status "
        f"{READ_REFUSED_STATUS} with the line {diagnostic!r} and no {file.token!r}"
    )


def judge_read(got: Got, file: OwnedFile, label: str, what: str) -> None:
    """*got* is *file*'s token exactly, status 0: the read once the file is open to all."""
    ok = (
        isinstance(got, CommandResult)
        and not got.timed_out
        and (got.output, got.retcode) == (file.token, 0)
    )
    assert ok, f"{label}: {what} could not read {file.token!r}: {described(got)}"


def owner_and_mode(owner: str, mode: int) -> str:
    """What :data:`OWNER_AND_MODE_TEMPLATE` answers for a file of *owner* with *mode*."""
    return f"{owner} {mode:o}"


@contextlib.asynccontextmanager
async def setup_host(host: BaseHost, resolved: ResolvedCell) -> AsyncIterator[BaseHost]:
    """The host files are placed through: *host* itself, or the cell's setup road.

    *host* is the judged host, already open
    (:attr:`~tests.conformance._resolved.ResolvedCell.open_setup_host`).
    """
    if resolved.open_setup_host is None:
        yield host
        return
    async with resolved.open_setup_host() as setup:
        yield setup


async def _elevated(setup: BaseHost, resolved: ResolvedCell, command: str) -> CommandResult:
    """*command*'s value through *setup*'s ``run``, elevated and judged clean of frame.

    A call that did not complete is a fixture fault here, whatever it printed: every
    placement, ownership, mode and root's-read check reads its value through this.
    """
    result = clean((await setup.run(command, sudo=True)).only, resolved, command)
    if not completed(result):
        _refuse(resolved, "the setup call did not complete", result)
    return result


def _refuse(resolved: ResolvedCell, what: str, result: CommandResult) -> None:
    raise OwnedFileError(f"{cell_label(resolved)}: {what}: `{result.command}` {answered(result)}")


async def _assert_owner_and_mode(
    setup: BaseHost, resolved: ResolvedCell, file: OwnedFile, mode: int
) -> None:
    command = OWNER_AND_MODE_TEMPLATE.format(path=quoted(resolved.vocabulary, file.path))
    read = await _elevated(setup, resolved, command)
    if (read.output, read.retcode) != (owner_and_mode(file.owner, mode), 0):
        _refuse(resolved, f"expected {owner_and_mode(file.owner, mode)!r}", read)


async def _place(setup: BaseHost, resolved: ResolvedCell, file: OwnedFile) -> None:
    """Place *file* with one elevated call, then prove its owner, mode and root's read."""
    path = quoted(resolved.vocabulary, file.path)
    owner = shlex.quote(file.owner)
    body = f"umask 077 && echo {file.token} > {path} && chown {owner} {path}"
    placed = await _elevated(setup, resolved, f"sh -c {shlex.quote(body)}")
    if (placed.output, placed.retcode) != ("", 0):
        _refuse(resolved, "placing the file", placed)
    await _assert_owner_and_mode(setup, resolved, file, OWNER_ONLY)
    read = await _elevated(setup, resolved, read_command(resolved.vocabulary, file.path))
    if (read.output, read.retcode) != (file.token, 0):
        _refuse(resolved, f"root could not read back {file.token!r}", read)


async def opened_up(setup: BaseHost, resolved: ResolvedCell, file: OwnedFile) -> None:
    """Give *file* mode :data:`READABLE`, elevated, and prove the mode took."""
    path = quoted(resolved.vocabulary, file.path)
    changed = await _elevated(setup, resolved, f"chmod {READABLE:o} {path}")
    if (changed.output, changed.retcode) != ("", 0):
        _refuse(resolved, "opening the file up", changed)
    await _assert_owner_and_mode(setup, resolved, file, READABLE)


async def _removed(setup: BaseHost, resolved: ResolvedCell, file: OwnedFile) -> "str | None":
    """Remove *file*, elevated; why it is not cleanly gone, or ``None``. Never raises."""
    label = cell_label(resolved)
    try:
        command = remove_command(resolved.vocabulary, file.path)
        got = (await removal_answers(setup, {file.path: command}, sudo=True))[file.path]
        if isinstance(got, CommandResult):
            judge_removals([(got, command)], label)
        if not removal_succeeded(got):
            return f"{label}: `{command}` {described(got)}"
        if not await absent_on_host(setup, resolved, file.path):
            return f"{label}: `{command}` answered success and {file.path} is still there"
    except Exception as failed:  # noqa: BLE001 - a cleanup reports, it does not raise here
        return f"{label}: removing {file.path} failed: {failed!r}"
    return None


@contextlib.asynccontextmanager
async def owned_file(
    setup: BaseHost, resolved: ResolvedCell, scratch: Path, *, owner: str
) -> AsyncIterator[OwnedFile]:
    """A mode-600 file under *scratch* owned by *owner*, proved, and removed on exit.

    *setup* is the host from :func:`setup_host`. No call passes ``user=``.

    Raises:
        OwnedFileError: placing or proving the file failed (before the body
            runs), or the body passed and the file could not be removed.
    """
    file = OwnedFile(path=scratch / f"{fresh_token()}.secret", token=fresh_token(), owner=owner)
    passed = False
    try:
        await _place(setup, resolved, file)
        yield file
        passed = True
    finally:
        left = await _removed(setup, resolved, file)
        if left is not None and not passed:
            _LOG.error("after a failure, the owned file was not cleanly removed: %s", left)
    if left is not None:
        raise OwnedFileError(left)
