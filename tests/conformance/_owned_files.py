"""A file only its owner may read, placed and removed as root, for the identity contracts.

A contract that proves a command ran as a user, and only as them, needs a
file that user must be refused: mode 600 and owned by someone else. This
module places one, proves it, and removes it; no call of it passes
``user=``, the road under test. A transfer contract also needs a file of
another mode (:func:`owned_file`'s *mode*: 666 is one another account owns
and any account may write, with no group fact needed) and a directory of a
given owner and mode (:func:`owned_dir`), and reads what lands as root
(:func:`file_state`, :func:`entries`).

Everything goes through a SETUP HOST (:func:`setup_host`): one opened for it
where the cell has one (a device that answers ``ssh``, judged over another
term; a leg, whose own login may be unable to elevate), else the judged host
itself. Every step is elevated (``sudo=True``), so the owner can be any account
and root's read is proved, not assumed. Through the judged host that elevation
is the login's own ``sudo=True``, the road a contract also judges: if it does
not reach root, root's read of the token fails as a fixture fault, before any
part is judged. What a contract owes of ``sudo=True`` it asks itself, on the
judged host: no placement here is evidence of it.

The judges of a read live here too, shared by every contract that reads such
a file (:func:`judge_refused`, :func:`judge_read`).

ONE ELEVATED CALL CREATES THE FILE OR DIRECTORY, EXCLUSIVELY, its body one
quoted ``sh -c`` word: an elevated ``run`` appends its command to ``sudo`` as
an argv tail (``otto.host.privilege``), so a bare ``umask 077; ... > path``
would elevate its first word and run the rest as the login. A name already
taken fails the fixture and removes nothing; only what this call created is
ever removed, so its removal is armed after that call and before the owner,
mode and read proofs.

THE PROOFS ARE FIXTURE FAULTS. Placement, the owner and mode read back, and
root's read of the token each raise :class:`OwnedFileError` if they fail, so
a broken fixture never reads as a product break, and none of them runs
inside a judged part.

REMOVAL RUNS IN ``finally``, elevated, with ``rm`` rather than ``rm -f`` (a
success says a file was there and is not now; ``tests/conformance/_controls.py``,
``remove_command``), and the path is read once more after it: a removal that
answers success and leaves the file is a failure. A caller that judges for itself
what became of its file has whatever is at the path removed instead
(:func:`owned_file`'s *removes_anything*). Judged only once the body
has passed; when the body failed, its exception is the one raised and a
cleanup failure is logged beside it, never in its place.

POSIX userlands only: the owner and mode are read with ``stat`` (no
vocabulary spells it, and no Zephyr board has accounts).
"""

import contextlib
import dataclasses
import logging
import re
import shlex
import weakref
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from pathlib import Path, PurePath, PurePosixPath
from typing import NoReturn

from otto.host.host import BaseHost
from otto.result import CommandResult
from otto.utils import WaitTimeoutError, wait_for_async
from tests.conformance._controls import (
    removal_answers,
    removal_succeeded,
    remove_command,
    remove_dir_command,
)
from tests.conformance._entry import closed_beside, on_console, opened
from tests.conformance._framing import clean, judge_removals
from tests.conformance._halves import (
    reads_nothing_there,
    regular_file_answer,
    regular_file_command,
)
from tests.conformance._options import (
    Got,
    answered,
    completed,
    described,
    fresh_token,
    login_answered,
)
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import Vocabulary, quoted

_LOG = logging.getLogger(__name__)

OWNER_AND_MODE_TEMPLATE = "stat -c '%U %a' {path}"
"""Reads a file's owner by name and its permission bits in octal, as one line: exactly
:func:`owner_and_mode`'s answer, e.g. ``vagrant 600`` (measured on the bed's GNU
guests, 2026-12-18)."""

UID_AND_MODE_TEMPLATE = "stat -c '%u %a' {path}"
"""The same read for an owner given as a bare uid, one no account of the device is named
for, whose name ``stat`` cannot print."""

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

    mode: int = OWNER_ONLY
    """The permission bits it is placed with."""


@dataclasses.dataclass(frozen=True)
class OwnedDir:
    """A directory placed by :func:`owned_dir`."""

    path: Path
    """Where it is, on the cell's device."""

    owner: str
    """The account that owns it."""

    mode: int
    """The permission bits it is placed with."""


@dataclasses.dataclass(frozen=True)
class FileState:
    """A file as root reads it: its owner, mode, size in bytes and whole content."""

    owner: str
    mode: int
    size: int
    content: str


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
    """The host files are placed through: *host*, the judged one, already open, or the cell's
    own setup host (:attr:`~tests.conformance._resolved.ResolvedCell.open_setup_host`)."""
    if resolved.placed_through_judged_host:
        yield host
        return
    async with setup_host_alone(resolved) as setup:
        yield setup


@contextlib.asynccontextmanager
async def setup_host_alone(resolved: ResolvedCell) -> AsyncIterator[BaseHost]:
    """:func:`setup_host` for a contract that has no judged host open, because it makes its
    connections in children: the cell's setup host, proved to be its login, and only where the
    cell has none the judged host, opened for it. A console that has a setup host is left
    alone."""
    if resolved.placed_through_judged_host:
        async with closed_beside(opened(resolved), cell_label(resolved)) as host:
            yield host
        return
    async with closed_beside(resolved.open_setup_host(), cell_label(resolved)) as setup:
        await _prove_setup_login(setup, resolved)
        yield setup


async def _prove_setup_login(setup: BaseHost, resolved: ResolvedCell) -> None:
    """*setup* answers as the cell's declared
    :attr:`~tests.conformance._resolved.ResolvedCell.setup_login` (:func:`prove_login`).

    Raises:
        OwnedFileError: the cell declares no setup login, or :func:`prove_login`'s.
    """
    declared = resolved.setup_login
    if declared is None:
        raise OwnedFileError(f"{cell_label(resolved)}: a setup road needs a declared login")
    await prove_login(setup, resolved, declared, "the setup road", label=placed_label(resolved))


async def prove_login(
    host: BaseHost, resolved: ResolvedCell, login: str, road: str, *, label: "str | None" = None
) -> None:
    """*host*, *road* in the failure's words, answers as *login*, asked through ``run``, the
    road every placement here takes. THE ONE PROOF of the account a road is, made before
    anything is asked of it. The failure begins with *label*, the cell's own name by default.

    Raises:
        OwnedFileError: the cell has no who-am-I command, or the road answered another
            account or nothing usable.
    """
    answered_as = await road_answer(host, resolved)
    if login_answered(answered_as) != login:
        raise _fault(label or cell_label(resolved), f"{road} must answer as {login!r}", answered_as)


async def road_answer(host: BaseHost, resolved: ResolvedCell) -> CommandResult:
    """*host*'s answer to the vocabulary's who-am-I, asked through ``run`` and judged clean
    of frame: THE ONE ASK of the account a road is, a setup road's and a judged host's alike;
    each caller reads it with :func:`~tests.conformance._options.login_answered`.

    Raises:
        OwnedFileError: the cell's vocabulary has no who-am-I command.
    """
    whoami = resolved.vocabulary.whoami_command
    if whoami is None:
        raise OwnedFileError(f"{cell_label(resolved)}: no who-am-I command to ask a road with")
    return clean((await host.run(whoami)).only, resolved, whoami)


async def as_root(setup: BaseHost, resolved: ResolvedCell, command: str) -> CommandResult:
    """*command*'s value through *setup*'s ``run``, elevated and judged clean of frame: THE
    ONE elevated call, for this module and for a contract that reads the place itself.

    A call that did not complete is a fixture fault here, whatever it printed: every
    placement, ownership, mode and root's-read check reads its value through this.
    """
    result = await _framed(setup, resolved, command)
    if not completed(result):
        _refuse(resolved, "the setup call did not complete", result)
    return result


async def _framed(setup: BaseHost, resolved: ResolvedCell, command: str) -> CommandResult:
    """*command* run elevated through *setup*, its value judged clean of frame: the one
    step every elevated call takes, before each decides what its answer means."""
    return clean((await setup.run(command, sudo=True)).only, resolved, command)


def placed_label(resolved: ResolvedCell) -> str:
    """The cell's name as a fault of placing, reading or removing its files says it: THE ONE
    SPELLING. Where that went through a host of its own, the name says so and over which term,
    since the cell's name alone says the judged host's."""
    label = cell_label(resolved)
    if resolved.placed_through_judged_host:
        return label
    over = f" over {resolved.setup_term}" if resolved.setup_term else ""
    return f"{label}, through its setup host{over}"


def _fault(label: str, what: str, result: CommandResult) -> OwnedFileError:
    return OwnedFileError(f"{label}: {what}: `{result.command}` {answered(result)}")


def _refuse(resolved: ResolvedCell, what: str, result: CommandResult) -> NoReturn:
    raise _fault(placed_label(resolved), what, result)


def owner_template(owner: str) -> str:
    """The read of *owner* and a mode: by uid where *owner* is a bare uid (all digits), else
    by name. THE ONE DECISION of how an owner is read back."""
    return UID_AND_MODE_TEMPLATE if owner.isdigit() else OWNER_AND_MODE_TEMPLATE


async def _assert_owner_and_mode(
    setup: BaseHost, resolved: ResolvedCell, file: "OwnedFile | OwnedDir", mode: int
) -> None:
    command = owner_template(file.owner).format(path=quoted(resolved.vocabulary, file.path))
    read = await as_root(setup, resolved, command)
    if (read.output, read.retcode) != (owner_and_mode(file.owner, mode), 0):
        _refuse(resolved, f"expected {owner_and_mode(file.owner, mode)!r}", read)


def file_bytes(token: str) -> bytes:
    """What a placed file holds, byte for byte: *token* and a newline, as ``echo`` writes it.

    THE ONE SPELLING of a payload, read by a contract that carries such a file and judges
    what came across.
    """
    return f"{token}\n".encode()


def left_as_placed(
    files: "Collection[OwnedFile]", there: "Mapping[PurePath, FileState | None]"
) -> bool:
    """Whether *there*, what root read at each path after a transfer, is *files*, each as it
    was placed, and nothing else: THE ONE TEST that a get left the host as it was."""
    placed = {PurePosixPath(file.path): file for file in files}
    seen = {PurePosixPath(path): state for path, state in there.items()}
    return seen.keys() == placed.keys() and all(
        holds_exactly(seen[path], file.owner, file.token, file.mode)
        for path, file in placed.items()
    )


def read_back(state: FileState) -> bytes:
    """The bytes root's read of *state* stands for, comparable with :func:`file_bytes`: a
    read's output drops the newline every placed payload ends with."""
    return file_bytes(state.content)


async def _created(setup: BaseHost, resolved: ResolvedCell, path: PurePath, body: str) -> None:
    """Run *body*, which creates *path* only where nothing is there yet, as one elevated call.

    Never removes what may not be ours: cleanup is armed only after this
    returns. A plain failure means the name was taken or could not be made;
    an ambiguous answer (a call that did not complete, or status 0 with
    output) may have created *path*, and it is left where it is for a person
    to look at, the error naming it.

    Raises:
        OwnedFileError: it answered anything but silent success.
    """
    command = f"sh -c {shlex.quote(body)}"
    created = await _framed(setup, resolved, command)
    if completed(created) and created.retcode != 0:
        _refuse(resolved, f"creating {path}, which must not exist yet", created)
    if not completed(created) or created.output != "":
        _refuse(resolved, f"creating {path} answered ambiguously; it may be left there", created)


async def _owned_and_moded(
    setup: BaseHost, resolved: ResolvedCell, place: "OwnedFile | OwnedDir"
) -> None:
    """Give *place* its owner and mode, elevated, and prove them."""
    path = quoted(resolved.vocabulary, place.path)
    body = f"chown {shlex.quote(place.owner)} {path} && chmod {place.mode:o} {path}"
    changed = await as_root(setup, resolved, f"sh -c {shlex.quote(body)}")
    if (changed.output, changed.retcode) != ("", 0):
        _refuse(resolved, "giving it its owner and mode", changed)
    await _assert_owner_and_mode(setup, resolved, place, place.mode)


async def _prove_read(setup: BaseHost, resolved: ResolvedCell, file: OwnedFile) -> None:
    """Root reads *file*'s token back."""
    read = await as_root(setup, resolved, read_command(resolved.vocabulary, file.path))
    if (read.output, read.retcode) != (file.token, 0):
        _refuse(resolved, f"root could not read back {file.token!r}", read)


async def opened_up(
    setup: BaseHost, resolved: ResolvedCell, place: "OwnedFile | OwnedDir", mode: int = READABLE
) -> None:
    """Give *place* *mode* (:data:`READABLE` by default), elevated, and prove the mode took."""
    path = quoted(resolved.vocabulary, place.path)
    changed = await as_root(setup, resolved, f"chmod {mode:o} {path}")
    if (changed.output, changed.retcode) != ("", 0):
        _refuse(resolved, "opening it up", changed)
    await _assert_owner_and_mode(setup, resolved, place, mode)


async def _removed(
    setup: BaseHost, resolved: ResolvedCell, path: PurePath, command: str
) -> "str | None":
    """Remove what is at *path* with *command*, elevated; why it is not cleanly gone, or
    ``None``. Never raises.

    What a success says of the path before it is *command*'s own: a plain ``rm`` or
    ``rm -r`` fails where nothing was there, and :data:`WHOLE_REMOVAL_TEMPLATE` does not.
    Either way the path is read once more after it (:func:`present`): a removal that
    answers success and leaves anything is a failure.

    Every removal of this module is this one, so none goes through a host whose session could
    not be left as found (:func:`unrecovered`, :func:`_removed_apart`).
    """
    if unrecovered(setup) is not None:
        return await _removed_apart(resolved, path, command)
    label = placed_label(resolved)
    try:
        got = (await removal_answers(setup, {path: command}, sudo=True))[path]
        if isinstance(got, CommandResult):
            judge_removals([(got, command)], label)
        if not removal_succeeded(got):
            return f"{label}: `{command}` {described(got)}"
        if await present(setup, resolved, path):
            return f"{label}: `{command}` answered success and {path} is still there"
    except Exception as failed:  # noqa: BLE001 - a cleanup reports, it does not raise here
        return f"{label}: removing {path} failed: {failed!r}"
    return None


@dataclasses.dataclass
class Unrecovered:
    """What is recorded of a host whose session could not be left as found."""

    fault: str
    """Why it could not."""

    outstanding: "list[str]" = dataclasses.field(default_factory=list)
    """Why what was placed is still there, for a person to remove."""


_UNRECOVERED: "dict[int, tuple[weakref.ref[BaseHost], Unrecovered]]" = {}
"""The hosts recorded (:func:`record_unrecovered`), by identity: a host is a dataclass, equal
to any built alike. Each goes with its host, which an item opens for itself, so nothing is left
to the next item; no value here holds the host or an error that would keep it."""


def record_unrecovered(host: BaseHost, fault: BaseException) -> Unrecovered:
    """Record that *host*'s session could not be left as found, for *fault*: THE ONE RECORD,
    made where the recovery fails, that every cleanup reads (:func:`unrecovered`) whatever
    error, or none, is on its way out by then."""
    key, state = id(host), unrecovered(host) or Unrecovered(repr(fault))
    _UNRECOVERED[key] = (weakref.ref(host, lambda _gone: _UNRECOVERED.pop(key, None)), state)
    return state


def unrecovered(host: BaseHost) -> "Unrecovered | None":
    """What is recorded of *host*, where nothing more may be asked through it; ``None`` of any
    other host."""
    recorded = _UNRECOVERED.get(id(host))
    return recorded[1] if recorded is not None and recorded[0]() is host else None


class UnrecoveredError(AssertionError):
    """What stops an item whose judged host's session could not be left as found. A report
    alone: what the cleanups do is decided by what is recorded of the host (*state*)."""

    def __init__(self, message: str, state: Unrecovered) -> None:
        super().__init__(message)
        self.state = state

    def __str__(self) -> str:
        return "\n".join([super().__str__(), *self.state.outstanding])


def name_what_is_left(
    setup: BaseHost, stopped: "Unrecovered | None", left: "Sequence[str]"
) -> None:
    """Keep *left*, why what was placed is still there, with the session that could not be left
    as found (:attr:`Unrecovered.outstanding`), so the :class:`UnrecoveredError` that stops the
    item names it; nothing where there is no such session. It is *setup*'s own, or, where files
    are placed through a host apart, the judged host's: *stopped*, the state of the error on its
    way out. THE ONE PLACE a cleanup does so."""
    state = unrecovered(setup) or stopped
    if state is not None:
        state.outstanding.extend(left)


@contextlib.asynccontextmanager
async def _removed_on_exit(
    setup: BaseHost, resolved: ResolvedCell, path: PurePath, command: str
) -> AsyncIterator[None]:
    """Run the body, then remove *path* with *command* (:func:`_removed`) in ``finally``: THE
    ONE CLEANUP RULE of this module.

    A failure to remove it is raised once the body passed, and logged beside the
    body's own failure otherwise, as is a removal that was itself cancelled. Entered only once
    this call has created *path*. What is still there once the judged session could not be left
    as found is also named in the error that stops the item (:func:`name_what_is_left`).
    """
    passed = False
    stopped: "Unrecovered | None" = None
    try:
        yield
        passed = True
    except UnrecoveredError as stop:
        stopped = stop.state
        raise
    finally:
        left: "str | None" = f"{placed_label(resolved)}: {path} may still be there: not removed"
        ended = False
        try:
            left = await _removed(setup, resolved, path, command)
            ended = True
        finally:
            if left is not None and not (passed and ended):
                _LOG.error("after a failure, %s was not cleanly removed: %s", path, left)
                name_what_is_left(setup, stopped, [left])
    if left is not None:
        raise OwnedFileError(left)


@contextlib.asynccontextmanager
async def opened_apart(resolved: ResolvedCell) -> AsyncIterator[BaseHost]:
    """A new connection to the judged host, proved to be the login: what a cleanup goes through
    where the host it would use could not be left as found (:func:`unrecovered`).

    Raises:
        OwnedFileError: it is not the login's, or the cell is over a console, which serves one
            client, that host: nothing is sent to it at all.
    """
    label = cell_label(resolved)
    if on_console(resolved):
        raise OwnedFileError(f"{label}: no other connection can reach a console")
    async with closed_beside(opened(resolved), label) as apart:
        await prove_login(apart, resolved, resolved.login or "", "the cleanup's connection")
        yield apart


async def _removed_apart(resolved: ResolvedCell, path: PurePath, command: str) -> "str | None":
    """:func:`_removed` where the host it would go through is the judged one, and its session
    could not be left as found: through a new connection (:func:`opened_apart`), and on a
    console not at all. A fault closing that
    connection once it removed the file is logged, since nothing is left. Never raises."""
    label = cell_label(resolved)
    if on_console(resolved):
        return f"{label}: {path} is still there, on a console no other connection can reach"
    asked, left = False, None
    try:
        async with opened_apart(resolved) as apart:
            left = await _removed(apart, resolved, path, command)
            asked = True
    except Exception as failed:  # noqa: BLE001 - a cleanup reports, it does not raise here
        if not asked:
            return f"{label}: {path} may still be there; removing it apart failed: {failed!r}"
        became = "was removed" if left is None else "was not cleanly removed"
        _LOG.error("%s: %s %s; closing its connection failed: %r", label, path, became, failed)
    return left


WHOLE_REMOVAL_TEMPLATE = "rm -rf {path}"
"""Removes whatever is at a path: a directory with everything in it, a symbolic link and
never what it leads to; nothing there is a success too. THE ONE SPELLING, for a path the
caller vouches is its own."""


@contextlib.asynccontextmanager
async def owned_file(
    setup: BaseHost,
    resolved: ResolvedCell,
    scratch: Path,
    *,
    owner: str,
    mode: int = OWNER_ONLY,
    name: "str | None" = None,
    removes_anything: bool = False,
) -> AsyncIterator[OwnedFile]:
    """A file under *scratch* owned by *owner* with *mode* (600 by default), proved, and
    removed on exit. Named *name* where one is given, else a fresh name of its own.

    Created exclusively (``set -C``): a name that is already taken fails the
    fixture and nothing is removed. Its removal is armed once this call made
    it, so a failed owner, mode or read proof still removes it. *setup* is the
    host from :func:`setup_host`. No call passes ``user=``.

    With *removes_anything* the exit removes whatever is at that exact path by then, a
    directory or a link put in the file's place included, and a file already gone is no
    failure: for a caller that judges in the body what became of the file.

    Raises:
        OwnedFileError: creating or proving the file failed (before the body
            runs), or the body passed and the file could not be removed.
    """
    file = OwnedFile(
        path=scratch / (name or f"{fresh_token()}.secret"),
        token=fresh_token(),
        owner=owner,
        mode=mode,
    )
    words = resolved.vocabulary
    path = quoted(words, file.path)
    await _created(setup, resolved, file.path, f"umask 077 && set -C && echo {file.token} > {path}")
    removal = (
        WHOLE_REMOVAL_TEMPLATE.format(path=path)
        if removes_anything
        else remove_command(words, file.path)
    )
    async with _removed_on_exit(setup, resolved, file.path, removal):
        await _owned_and_moded(setup, resolved, file)
        await _prove_read(setup, resolved, file)
        yield file


LISTED = "otto-cf-listed"
"""The line :data:`DIR_LISTING_TEMPLATE` ends with only where ``ls`` succeeded."""

DIR_LISTING_TEMPLATE = 'sh -c \'ls -1A "$0" && echo ' + LISTED + "' {path} | cat"
"""Lists every entry of a directory but ``.`` and ``..``, one name per line even on a
terminal, where a bare ``ls -A`` puts several on one line (as ``otto.host.file_ops`` lists),
through ``cat``: a BusyBox ``ls`` colours its names when it writes to a terminal (measured on
BusyBox 1.16.1). The pipe answers ``cat``'s status, not ``ls``'s, so ``ls``'s success is
carried as a last line, :data:`LISTED`, which :func:`listed_names` requires and drops. The
listing and that line are one ``sh -c`` and so one simple command: the setup road elevates
by putting ``sudo`` before the command, which a subshell in parentheses does not survive."""


def listed_names(output: str) -> "list[str]":
    """The names a :data:`DIR_LISTING_TEMPLATE` answer lists, sorted: THE ONE READING of a
    listing.

    Raises:
        ValueError: the answer does not end with :data:`LISTED`, so ``ls`` failed: a failed
            listing is never an empty directory.
    """
    lines = [line for line in output.split("\n") if line]
    if not lines or lines[-1] != LISTED:
        raise ValueError(f"the listing did not end with {LISTED!r}, so ls failed: {output!r}")
    return sorted(lines[:-1])


DIR_REMOVAL_TEMPLATE = "rm -r {path}"
"""Removes a directory and what is in it; a success says it was there."""

FILE_STATE_TEMPLATE = "stat -c '%U %a %s' {path}"
"""Reads a file's owner by name, its permission bits in octal and its size in bytes, as one
line (the GNU ``stat`` :data:`OWNER_AND_MODE_TEMPLATE` reads, one field more)."""


async def present(setup: BaseHost, resolved: ResolvedCell, path: PurePath) -> bool:
    """Whether anything is at *path*, as root asks with the vocabulary's
    ``anything_at_template``: THE ONE PRESENCE READ of this module, for files and
    directories, placing and removing alike.

    Absent only on the userland's own answer for nothing there
    (:func:`~tests.conformance._halves.reads_nothing_there`). A failed
    elevation that printed a line is not that answer.

    The read follows links: a dangling link reads as absent. No name this
    module places or reads is a link, so that answer never stands for one.

    Raises:
        OwnedFileError: the answer was neither yes nor that no.
    """
    words = resolved.vocabulary
    template = words.anything_at_template
    if template is None:
        raise OwnedFileError(f"{placed_label(resolved)}: the vocabulary cannot ask what is there")
    command = template.format(path=quoted(words, path))
    asked = await as_root(setup, resolved, command)
    if asked.retcode == 0:
        return True
    if not reads_nothing_there(words, asked):
        _refuse(resolved, f"asking whether {path} is there", asked)
    return False


NAME_TEST = "[ -L {path} ] || [ -e {path} ]"
"""Whether anything is at a name, a symbolic link that leads nowhere included, which
``test -e`` alone does not see: THE ONE TEST of a name rather than of what it leads to."""

FILE_KIND, DIR_KIND, LINK_KIND = "f", "d", "l"
"""What :func:`found_names` says is at a name: a regular file, a directory, a symbolic link
(not followed). Any other kind is another letter."""


@dataclasses.dataclass(frozen=True)
class FoundName:
    """Something at one of the names a search was made for."""

    path: PurePath
    kind: str
    """:data:`FILE_KIND`, :data:`DIR_KIND`, :data:`LINK_KIND`, or another letter."""


_FOUND_LINE = re.compile(r"([a-zA-Z]) (/.*)")

_SEARCH_WAIT_S = 10.0
"""How long :func:`found_names` goes on for a search nothing vanished under."""


_FIND_FAILED_STATUS = 1
"""The status GNU ``find`` ends with when it complained of something and went on to the end."""


def search_command(
    words: Vocabulary,
    names: "Sequence[str]",
    *,
    directories: "Sequence[PurePath]",
    under: PurePath,
) -> str:
    """The one command :func:`found_names` sends: a line ``<kind> <path>`` for each thing
    found, and :data:`LISTED` last only where ``find`` succeeded, whose status is its own."""
    within = " ".join(quoted(words, directory) for directory in directories)
    wanted = " ".join(shlex.quote(name) for name in names)
    either = " -o ".join(f"-name {shlex.quote(name)}" for name in names)
    body = (
        f"for d in {within}; do for n in {wanted}; do "
        'p="$d/$n"; ' + NAME_TEST.format(path='"$p"') + "; case $? in "
        '0) if [ -L "$p" ]; then k=l; elif [ -d "$p" ]; then k=d; '
        'elif [ -f "$p" ]; then k=f; else k=o; fi; echo "$k $p";; '
        f'{words.absent_exit_status}) ;; *) echo "unread $p";; esac; done; done; '
        f"find {quoted(words, under)} -ignore_readdir_race -mindepth 1 \\( {either} \\) "
        f"-printf '%y %p\\n' 2>&1 && echo {LISTED}"
    )
    return f"sh -c {shlex.quote(body)}"


async def found_names(
    setup: BaseHost,
    resolved: ResolvedCell,
    names: "Sequence[str]",
    *,
    directories: "Sequence[PurePath]",
    under: PurePath,
) -> "list[FoundName]":
    """Everything at one of *names*, as root sees it, in one elevated call: directly in one of
    *directories* (one that does not exist holds nothing), and at any depth below *under*.

    GNU userlands only (``find -printf``). Only a search ``find`` itself calls a success is
    read. Another process may remove things below *under* meanwhile:
    ``-ignore_readdir_race`` passes over a name gone before ``find`` looked at it, and a
    directory gone between that look and its listing, which the option does not promise to
    cover, makes ``find`` fail; where that is all it complains of, the whole search is made
    again. Only a directory that is gone is: one replaced by a file meanwhile ("Not a
    directory") is refused like any other complaint.

    Raises:
        OwnedFileError: the search failed otherwise, or something vanished under every one,
            or the answer holds anything it cannot account for: a test that answered neither
            yes nor no, another complaint of ``find``'s, or no end.
    """
    command = search_command(resolved.vocabulary, names, directories=directories, under=under)
    asked = await _searched_whole(setup, resolved, command, under)
    found: "dict[PurePath, FoundName]" = {}
    try:
        lines = listed_names(asked.output)
    except ValueError:
        _refuse(resolved, "searching for the names", asked)
    for line in lines:
        said = _FOUND_LINE.fullmatch(line)
        if said is not None:
            # A name in / is spelled with two slashes, which PurePosixPath keeps.
            path = PurePosixPath(re.sub("^/+", "/", said[2]))
            if path.name in names and (path.parent in directories or under in path.parents):
                found[path] = FoundName(path, said[1])
                continue
        _refuse(resolved, f"searching for the names answered {line!r}", asked)
    return sorted(found.values(), key=lambda one: str(one.path))


async def _searched_whole(
    setup: BaseHost, resolved: ResolvedCell, command: str, under: PurePath
) -> CommandResult:
    """The answer of the search *command*, status 0, made again while it ends with
    :data:`_FIND_FAILED_STATUS` and complains only of directories gone below *under*. Any
    other status, a killed search's included, is refused at once.

    Raises:
        OwnedFileError: it failed otherwise, or something vanished under every search.
    """
    vanished = re.compile(rf"find: \W?{re.escape(str(under))}/.+: No such file or directory")
    answers: "list[CommandResult]" = []

    async def whole() -> bool:
        asked = await as_root(setup, resolved, command)
        answers.append(asked)
        if asked.retcode == 0:
            return True
        lines = [line for line in asked.output.split("\n") if line]
        complaints = [line for line in lines if _FOUND_LINE.fullmatch(line) is None]
        only_gone = bool(complaints) and all(vanished.fullmatch(line) for line in complaints)
        if asked.retcode != _FIND_FAILED_STATUS or not only_gone:
            _refuse(resolved, "searching for the names failed", asked)
        return False

    try:
        await wait_for_async(whole, _SEARCH_WAIT_S, on_timeout="never whole")
    except WaitTimeoutError:
        _refuse(resolved, "something vanished under every search for the names", answers[-1])
    return answers[-1]


async def remove_empty_dir(setup: BaseHost, resolved: ResolvedCell, path: PurePath) -> "str | None":
    """Remove the directory at *path*, as root, where it is empty; why it is not cleanly gone,
    or ``None``. Never raises."""
    return await _removed(setup, resolved, path, remove_dir_command(resolved.vocabulary, path))


async def remove_found(
    setup: BaseHost, resolved: ResolvedCell, found: "Sequence[FoundName]"
) -> "list[str]":
    """Remove what is at each of *found*, as root, what is deepest first; why any is not
    cleanly gone, empty where all are. Never raises. A directory goes with everything in
    it. The caller vouches that each path is its own."""
    left: "list[str]" = []
    for one in sorted(found, key=lambda one: len(one.path.parts), reverse=True):
        if one.kind == DIR_KIND:
            removal = WHOLE_REMOVAL_TEMPLATE.format(path=quoted(resolved.vocabulary, one.path))
        else:
            removal = remove_command(resolved.vocabulary, Path(one.path))
        why = await _removed(setup, resolved, one.path, removal)
        if why is not None:
            left.append(why)
    return left


async def entries(setup: BaseHost, resolved: ResolvedCell, path: PurePath) -> "list[str] | None":
    """The names in the directory at *path*, as root lists them, sorted; ``None`` where
    nothing is there.

    Raises:
        OwnedFileError: root could not list what is there.
    """
    if not await present(setup, resolved, path):
        return None
    command = DIR_LISTING_TEMPLATE.format(path=quoted(resolved.vocabulary, path))
    listed = await as_root(setup, resolved, command)
    if listed.retcode != 0:
        _refuse(resolved, f"root could not list {path}", listed)
    try:
        return listed_names(listed.output)
    except ValueError:
        _refuse(resolved, f"root could not list {path}", listed)


def holds_exactly(
    state: "FileState | None", owner: str, token: str, mode: "int | None" = None
) -> bool:
    """Whether *state* is a file of *owner* holding exactly :func:`file_bytes` of *token*,
    its size included (a read's output drops a last newline, so its text alone does not show
    one that is missing), with *mode* where one is given: THE ONE TEST of a file's owner and
    bytes."""
    owed = file_bytes(token)
    return (
        state is not None
        and (state.owner, state.size) == (owner, len(owed))
        and read_back(state) == owed
        and (mode is None or state.mode == mode)
    )


async def file_state(setup: BaseHost, resolved: ResolvedCell, path: PurePath) -> "FileState | None":
    """The file at *path* as root reads it, or ``None`` where nothing is there.

    Raises:
        OwnedFileError: root could not read what is there.
    """
    words = resolved.vocabulary
    if not await present(setup, resolved, path):
        return None
    stat = await as_root(setup, resolved, FILE_STATE_TEMPLATE.format(path=quoted(words, path)))
    fields = stat.output.split(" ")
    if stat.retcode != 0 or len(fields) != 3 or not fields[2].isdigit():
        _refuse(resolved, f"reading the owner, mode and size of {path}", stat)
    read = await as_root(setup, resolved, read_command(words, path))
    if read.retcode != 0:
        _refuse(resolved, f"root could not read {path}", read)
    return FileState(
        owner=fields[0], mode=int(fields[1], 8), size=int(fields[2]), content=read.output
    )


@dataclasses.dataclass(frozen=True)
class PlaceState:
    """A directory as root reads it: its owner, its mode, and each entry's state (``None`` for
    an entry root cannot read as a file)."""

    owner: str
    mode: int
    entries: "tuple[tuple[str, FileState | None], ...]"


async def place_state(
    setup: BaseHost, resolved: ResolvedCell, path: PurePath
) -> "PlaceState | None":
    """The directory at *path* and everything in it, as root reads them; ``None`` where
    nothing is there. THE ONE READ of "nothing changed here" around a denial."""
    names = await entries(setup, resolved, path)
    if names is None:
        return None
    command = OWNER_AND_MODE_TEMPLATE.format(path=quoted(resolved.vocabulary, path))
    read = await as_root(setup, resolved, command)
    fields = read.output.split(" ")
    if read.retcode != 0 or len(fields) != 2:
        _refuse(resolved, f"reading the owner and mode of {path}", read)
    states: "list[tuple[str, FileState | None]]" = []
    for name in names:
        states.append((name, await _entry_state(setup, resolved, PurePath(path) / name)))
    return PlaceState(owner=fields[0], mode=int(fields[1], 8), entries=tuple(states))


async def _entry_state(
    setup: BaseHost, resolved: ResolvedCell, path: PurePath
) -> "FileState | None":
    """:func:`file_state` of a listed entry, or ``None`` where it is not a regular file.

    Only the userland's own "not a regular file" is ``None``; a read that did
    not complete or answered anything else is a fixture fault.

    Raises:
        OwnedFileError: root's read of the entry failed.
    """
    words = resolved.vocabulary
    asked = await as_root(setup, resolved, regular_file_command(words, path))
    answer = regular_file_answer(words, asked)
    if answer is None:
        _refuse(resolved, f"asking whether {path} is a regular file", asked)
    if not answer:
        return None
    state = await file_state(setup, resolved, path)
    if state is None:
        _refuse(resolved, f"{path} was listed and is a file, then read as not there", asked)
    return state


@contextlib.asynccontextmanager
async def owned_dir(
    setup: BaseHost, resolved: ResolvedCell, scratch: Path, *, owner: str, mode: int
) -> AsyncIterator[OwnedDir]:
    """An empty directory under *scratch* owned by *owner* with *mode*, proved, and removed
    with everything in it on exit.

    Created exclusively (``mkdir``): a name that is already taken fails the
    fixture and nothing is removed. *setup* is the host from
    :func:`setup_host`. No call passes ``user=``.

    Raises:
        OwnedFileError: creating or proving the directory failed (before the
            body runs), or the body passed and it could not be removed.
    """
    directory = OwnedDir(path=scratch / f"{fresh_token()}.d", owner=owner, mode=mode)
    words = resolved.vocabulary
    path = quoted(words, directory.path)
    await _created(setup, resolved, directory.path, f"umask 077 && mkdir {path}")
    removal = DIR_REMOVAL_TEMPLATE.format(path=path)
    async with _removed_on_exit(setup, resolved, directory.path, removal):
        await _owned_and_moded(setup, resolved, directory)
        if await entries(setup, resolved, directory.path) != []:
            raise OwnedFileError(
                f"{placed_label(resolved)}: {directory.path} is not empty as placed"
            )
        yield directory


@contextlib.asynccontextmanager
async def owned_link(
    setup: BaseHost, resolved: ResolvedCell, target: PurePath, place: Path, *, symbolic: bool
) -> AsyncIterator[Path]:
    """A new name under *place* for *target*: a symbolic link to it, or a hard link (a second
    name of the same file), placed as root and removed on exit.

    Created exclusively: ``ln`` refuses a name already taken, and nothing is removed then.
    The removal takes the name only (``rm``), never *target*, whatever is at the name by
    then. No call passes ``user=``.

    Raises:
        OwnedFileError: creating the name failed (before the body runs), or the body passed
            and the name could not be removed.
    """
    link = place / f"{fresh_token()}.link"
    words = resolved.vocabulary
    flag = "-s " if symbolic else ""
    body = f"ln {flag}{quoted(words, target)} {quoted(words, link)}"
    await _created(setup, resolved, link, body)
    removal = remove_command(words, link)
    async with _removed_on_exit(setup, resolved, link, removal):
        yield link


PROGRAM_SOURCE = PurePath("/bin/sleep")
"""The program :func:`owned_program` copies: one every bed userland has, which runs until a
number of seconds pass (a BusyBox applet runs by the name it is called as, so the copy keeps
the name ``sleep``)."""

PROGRAM_MODE = 0o755
"""The mode :func:`owned_program` places a program with: anyone may run it, its owner may
write it."""


@contextlib.asynccontextmanager
async def owned_program(
    setup: BaseHost, resolved: ResolvedCell, place: Path, *, owner: str
) -> AsyncIterator[OwnedFile]:
    """A copy of :data:`PROGRAM_SOURCE` in *place*, under its own name, owned by *owner* with
    mode 755, proved, and removed on exit. *place* is a directory of the caller's own, so the
    name is free. Its :attr:`OwnedFile.token` is empty: a program is not read back as text.

    Raises:
        OwnedFileError: as :func:`owned_file`.
    """
    program = OwnedFile(path=place / PROGRAM_SOURCE.name, token="", owner=owner, mode=PROGRAM_MODE)
    words = resolved.vocabulary
    path = quoted(words, program.path)
    source = quoted(words, PROGRAM_SOURCE)
    await _created(setup, resolved, program.path, f"umask 077 && set -C && cat {source} > {path}")
    removal = remove_command(words, program.path)
    async with _removed_on_exit(setup, resolved, program.path, removal):
        await _owned_and_moded(setup, resolved, program)
        yield program
