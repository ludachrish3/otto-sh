"""What a put leaves onto a file that exists: written in place, or replaced by a new file.

A put onto a name that is already a file can write the bytes into that file (its inode,
its owner, its mode and every other name it has stay; a symbolic link stays a link and
its target takes the bytes) or replace it with a new file under the same name (a new
inode with the owner and mode the new file is made with; another hard link keeps the old
bytes; a symbolic link is replaced by a regular file and its target is untouched). Which
one a put does today depends on who puts it, how otto reaches that account, and the
transfer backend: :data:`TODAY`, THE ONE TABLE, says it per measured row, and the item,
its control and the observable the cell records all read it. Both results are
observations of today, not two conforming results: which one is the promise for root and
for the ``shell`` transfer is not yet decided, so the page shows both, neither as broken.

The item asks each SUBJECT (:class:`Placed`) these named parts
(:class:`~tests.conformance._parts.Parts`), the place read as root before and after every
put (:func:`read_place`: each watched name's inode, owner, mode, link count, whether it
is a symbolic link and where to, a checksum of its bytes, and every directory's entries,
so a temporary file left beside the name or beside another name of the file fails the
part):

- ``<who>/own-file``: a put onto a file of the account :attr:`Placed.file_owner`, which
  has a second name in another directory: the name put onto;
- ``<who>/hard-link``: that put, read through the file's second name;
- ``<who>/link/placed``: a put onto a symbolic link to such a file;
- ``<who>/link/reported``: that put reports success;
- ``<who>/running-program``: a put onto a program that is running, started so it
  outlives the command that started it and proved to be that program (its process runs,
  is no zombie, and its executable is the placed file's inode) before and after the put.
  Where the table writes in place the put is refused: it fails, the file is unchanged,
  and once the program is stopped and proved gone the same put succeeds, written in
  place, so a failure that is not the refusal (a lost connection, a put that never ran)
  does not pass. Where the table replaces the file the put succeeds, a new file takes
  the name, and the program runs on from the old inode.

WHY "THE SAME FILE" HOLDS: an inode number is reused only once no name holds it. Every
file a part calls the same before and after has a second name the put does not touch
(the hard link of ``own-file`` and ``hard-link``, a witness name of a symbolic link's
target and of the program), so a put that unlinked the file and made a new one that
happened to get the old number reads as two inodes.

The subjects: on a cell whose login is not root, the login naming no user (``login``)
and, where the login may elevate and the transfer takes ``user=``, root reached by
elevation (``root``, onto a file another account owns; no running program); on a cell
whose login is root, root as its own login (``root``, onto a file owned by a bare uid
the fixture sets as root, :data:`OTHER_UID`: such a device declares no second account,
and none is created). A user's own file has mode 640, neither the mode a new file gets
nor the local source's, so a put that recreates the file or resets its mode shows.

Checked on no device: a named user other than root (measured by hand with
``user="test"`` on the GNU guests over ``scp``, ``sftp`` and ``nc``: the same results as
the login's), the legs, a sticky directory (measured: the same results), a symbolic link
that leads nowhere, and a put interrupted part way.

Every file, link, directory and program is placed, proved and removed as root through
the cell's setup road (``tests/conformance/_owned_files.py``), outside every part; no
fixture call passes ``user=``. Each part is judged before what it was asked of is
removed.

The domain is the bed's unix cells, whose file permissions are real
(:func:`applicable_cell`). Bed venue only (``tests/conformance/_venue.py``,
``BED_ONLY_MODULES``).
"""

import contextlib
import dataclasses
import re
import shlex
from collections.abc import AsyncIterator, Callable
from pathlib import Path, PurePath
from typing import Any

import pytest

from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.utils import WaitTimeoutError, wait_for_async
from tests._fixtures.witness_shell import running_program_template
from tests.conformance._entry import UNIX
from tests.conformance._framing import clean
from tests.conformance._halves import md5_of, md5sum_answer
from tests.conformance._identity import passing_directions, root_refused_on_console, root_target
from tests.conformance._known_failure import NC_LINK_SIZE_ISSUE, KnownFailure
from tests.conformance._options import described, fresh_token, proves_files
from tests.conformance._owned_files import (
    DIR_LISTING_TEMPLATE,
    OwnedFile,
    OwnedFileError,
    as_root,
    listed_names,
    owned_dir,
    owned_file,
    owned_link,
    owned_program,
    setup_host,
)
from tests.conformance._parts import Parts, parts_failed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._transfer import signs_in_for_itself
from tests.conformance._transferred import (
    FTP_PUT_REFUSAL,
    NC_PUT_REFUSAL,
    Got,
    entry_matches,
    entry_of,
    failed,
    failed_result,
    judge_transferred,
    refused_unchanged,
    shape_pattern,
    succeeded,
    token_source,
    transfer_call,
    transfer_text,
)
from tests.conformance._vocabulary import quoted
from tests.conformance._witness import (
    _START_WAIT_S,
    Witness,
    executable_inode,
    scratch_file,
    stop_witnessed,
    witness_through,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]


IN_PLACE, REPLACED = "in place", "replaced"
"""The two results of a put onto a file that exists."""

USER, ELEVATED, ROOT_SELF = "a user signed in as itself", "root by elevation", "root as login"
"""Who puts, and how otto reaches them: an account that is not root, signed in as itself;
root, reached by the login's elevation; root, the login itself."""


@dataclasses.dataclass(frozen=True)
class Today:
    """What a put does today on one row of :data:`TODAY`."""

    result: str
    """:data:`IN_PLACE` or :data:`REPLACED`."""

    link_report_issue: "int | None" = None
    """The filed defect that makes a put onto a symbolic link report a failure on this row,
    after it placed the bytes; ``None`` where it reports success."""


TODAY: "dict[tuple[str, str], Today]" = {
    (USER, "scp"): Today(IN_PLACE),
    (USER, "sftp"): Today(IN_PLACE),
    (USER, "ftp"): Today(IN_PLACE),
    (USER, "nc"): Today(IN_PLACE, link_report_issue=NC_LINK_SIZE_ISSUE),
    (ELEVATED, "scp"): Today(REPLACED),
    (ELEVATED, "sftp"): Today(REPLACED),
    (ELEVATED, "nc"): Today(REPLACED),
    (ROOT_SELF, "shell"): Today(REPLACED),
    (ROOT_SELF, "nc"): Today(IN_PLACE, link_report_issue=NC_LINK_SIZE_ISSUE),
}
"""THE ONE TABLE of what a put onto a file that exists does today, by who puts it and the
transfer backend, each row measured on the bed's GNU and BusyBox guests: a closed set, so
a backend nobody measured has no row and fails the item as itself, inheriting no other
backend's result or expected failure."""

ARM_USER_IN_PLACE_ELEVATED_REPLACES = "a user's put is written in place; root, reached by elevation, replaces the file with a new one of its own"  # noqa: E501 - one literal: the page's marker is found whole in this source
ARM_USER_IN_PLACE_ROOT_NOT_ASKED = (
    "a user's put is written in place; root is not asked: this transfer takes no `user=`"
)
ARM_ROOT_LOGIN_REPLACES = "root's put replaces the file with a new one"
ARM_ROOT_LOGIN_IN_PLACE = "root's put is written in place"
"""Each combination of results a measured cell asserts, whole, named by what it says: a
user's put in place and root by elevation replacing; a user's put in place and root not
asked; root as the login replacing; root as the login in place."""

ARMS = (
    ARM_USER_IN_PLACE_ELEVATED_REPLACES,
    ARM_USER_IN_PLACE_ROOT_NOT_ASKED,
    ARM_ROOT_LOGIN_REPLACES,
    ARM_ROOT_LOGIN_IN_PLACE,
)
"""Every combination of results a measured cell asserts: the arms the page shows
(``scripts/render_support_matrix.py``, the ``put-placement`` voice, whose markers are these
literals, found verbatim in this source). The per-subject words below are cut from the
named arms, never restated or picked by position. A cell whose rows combine otherwise fails
the item as itself, so a changed row cannot leave a stale arm on the page."""

_USER_SAID, _ELEVATED_SAID = ARM_USER_IN_PLACE_ELEVATED_REPLACES.split("; ")
_NO_USER_SAID = ARM_USER_IN_PLACE_ROOT_NOT_ASKED.split("; ")[1]

PHRASES: "dict[tuple[str, str], str]" = {
    (USER, IN_PLACE): _USER_SAID,
    (ELEVATED, REPLACED): _ELEVATED_SAID,
    (ROOT_SELF, REPLACED): ARM_ROOT_LOGIN_REPLACES,
    (ROOT_SELF, IN_PLACE): ARM_ROOT_LOGIN_IN_PLACE,
}
"""What the observable says of each subject's row, cut from :data:`ARMS`."""

NO_USER_ARG = _NO_USER_SAID
NO_ELEVATION = "root is not asked: the login may not elevate"
CONSOLE_REFUSES_ROOT = "root is not asked: the console refuses a transfer as root"
"""Why root is not asked where the login is not root, each as the observable says it (the
first cut from :data:`ARMS`; the other two show on no measured cell, so on no arm)."""

REPLACED_UID, REPLACED_MODE = 0, 0o644
"""The owner and mode of the new file a replacing put leaves: root's, 644. Every replacing
row is root's (measured on each)."""

OTHER_UID = "4321"
"""The bare uid that owns root's file on a cell whose login is root: no account of the
device is named for it."""

FILE_MODE, OTHER_FILE_MODE = 0o640, 0o666
"""The mode of a user's own file (neither what a new file gets under the guests' umask
nor the local source's), and of another account's file root puts onto."""

SOURCE_MODE = 0o664
"""The local source's mode, set explicitly so no runner's umask can make it 640 (a user's
own file's, :data:`FILE_MODE`), and a put that carried the source's mode onto the file it
writes shows. 664 is what the measured runs' sources had (the runner's umask 002), so the
replacing rows' 644 stays as measured."""

PLACE_DIR_MODE = 0o755
"""The mode of the directories a put is made in and its file's other names sit in."""

RUN_SECONDS = 600
"""How long the running program would run: longer than any item, which stops it."""


@dataclasses.dataclass(frozen=True)
class Placed:
    """Who a put onto a file that exists is made as."""

    prefix: str
    """Before each of its part names: ``login`` or ``root``."""

    user: "str | None"
    """The ``user=`` passed; ``None`` for a call naming no user."""

    reach: str
    """:data:`USER`, :data:`ELEVATED` or :data:`ROOT_SELF`."""

    file_owner: str
    """Who owns the file it is put onto: itself where it is not root, else another account
    (a bare uid where the device has none)."""

    file_mode: int
    """The mode that file is placed with."""

    runs_program: bool
    """Whether it is also asked ``running-program``."""


def root_not_asked(resolved: ResolvedCell) -> "str | None":
    """Why root is not asked on *resolved*, whose login is not root; ``None`` where it is."""
    if signs_in_for_itself(resolved.cell.transfer):
        return NO_USER_ARG
    if root_target(resolved) is None:
        return NO_ELEVATION
    if root_refused_on_console(resolved):
        return CONSOLE_REFUSES_ROOT
    return None


def placement_subjects(resolved: ResolvedCell) -> "list[Placed]":
    """The subjects asked on *resolved*, in order: THE ONE LIST the item, its parts and the
    observable read."""
    login = resolved.login
    if login == ROOT_LOGIN:
        return [Placed("root", None, ROOT_SELF, OTHER_UID, OTHER_FILE_MODE, runs_program=True)]
    assert login is not None
    asked = [Placed("login", None, USER, login, FILE_MODE, runs_program=True)]
    if root_not_asked(resolved) is None:
        other = resolved.switch_user or login
        asked.append(
            Placed("root", ROOT_LOGIN, ELEVATED, other, OTHER_FILE_MODE, runs_program=False)
        )
    return asked


def today(resolved: ResolvedCell, subject: Placed) -> "Today | None":
    """*subject*'s row of :data:`TODAY` on *resolved*, or ``None`` where the table has none."""
    return TODAY.get((subject.reach, resolved.cell.transfer))


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A bed unix cell whose file permissions are real, with somewhere to put a file and a
    known login."""
    return (
        resolved.family == UNIX
        and resolved.remote_scratch is not None
        and resolved.login is not None
        and proves_files(resolved)
        and bool(placement_subjects(resolved))
    )


_ITEM = "test_a_put_onto_a_file_that_exists_leaves_what_today_s_table_says"


def subject_parts(subject: Placed) -> "list[str]":
    """The parts one subject is asked."""
    names = [
        f"{subject.prefix}/{case}"
        for case in ("own-file", "hard-link", "link/placed", "link/reported")
    ]
    return names + ([f"{subject.prefix}/running-program"] if subject.runs_program else [])


def part_names(resolved: ResolvedCell) -> "list[str]":
    """Every part the item asks on *resolved*."""
    return [name for subject in placement_subjects(resolved) for name in subject_parts(subject)]


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """Where a row says a put onto a symbolic link reports a failure today, that subject's
    ``link/reported`` part, and only it."""
    if test_name != _ITEM:
        return None
    failing: "list[str]" = []
    issues: "set[int]" = set()
    for subject in placement_subjects(resolved):
        row = today(resolved, subject)
        if row is not None and row.link_report_issue is not None:
            failing.append(f"{subject.prefix}/link/reported")
            issues.add(row.link_report_issue)
    if not failing:
        return None
    said = ", ".join(f"#{issue}" for issue in sorted(issues))
    return KnownFailure(
        reason=(
            f"over {resolved.cell.transfer}, a put onto a symbolic link writes its target, then "
            f"reports a size mismatch ({said})"
        ),
        raises=parts_failed(*failing),
    )


def arm_of(resolved: ResolvedCell) -> "str | None":
    """The combination of results *resolved* asserts, from :data:`TODAY` for every subject
    (and why root is not asked, where it is not), or ``None`` where a subject has no row."""
    said = []
    for subject in placement_subjects(resolved):
        row = today(resolved, subject)
        if row is None:
            return None
        phrase = PHRASES.get((subject.reach, row.result))
        if phrase is None:
            return None
        said.append(phrase)
    if resolved.login != ROOT_LOGIN:
        reason = root_not_asked(resolved)
        if reason is not None:
            said.append(reason)
    return "; ".join(said)


def observable_of(resolved: ResolvedCell, arm: str) -> str:
    """What the cell's record says it watched, ending with its *arm*."""
    return (
        f"what a put over `{resolved.cell.transfer}` leaves onto a file that exists, a second "
        f"name of it, a symbolic link to it and a running program: {arm}"
    )


# --------------------------------------------------------------------------
# The place, as root reads it
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Node:
    """One name as root reads it, not following a symbolic link (its bytes do follow)."""

    inode: int
    uid: int
    mode: int
    links: int
    target: "str | None"
    """Where a symbolic link leads; ``None`` for a regular file."""

    digest: str
    """The MD5 of the bytes read through the name."""


@dataclasses.dataclass(frozen=True)
class Place:
    """The names a put is watched through, and the directories they sit in."""

    nodes: "tuple[Node | None, ...]"
    """Each watched name's :class:`Node`, in the order asked; ``None`` where nothing is."""

    entries: "tuple[tuple[str, ...], ...]"
    """Each directory's names, as root lists them, sorted, in the order asked."""


NODE_READ = (
    "echo @; if [ -L {path} ] || [ -e {path} ]; then "
    "stat -c '%i %u %a %h' {path} && "
    'if [ -L {path} ]; then echo "L $(readlink {path})"; else echo F; fi && '
    "{checksum}; else echo ABSENT; fi"
)
"""Reads one name: ``@``, then ``ABSENT``, or its inode, uid, mode in octal and link count
(``stat`` on the name itself), ``L <target>`` or ``F``, and the checksum of its bytes."""


async def read_place(
    setup: BaseHost,
    resolved: ResolvedCell,
    directories: "tuple[PurePath, ...]",
    paths: "tuple[PurePath, ...]",
) -> Place:
    """*paths* and *directories* as root reads them, in one elevated call: THE ONE READ of a
    place before and after a put.

    Raises:
        OwnedFileError: the answer is not one this read can account for.
    """
    words = resolved.vocabulary
    reads = [
        NODE_READ.format(
            path=quoted(words, path),
            checksum=words.file_checksum_template.format(path=quoted(words, path)),
        )
        for path in paths
    ]
    reads += [
        "echo @; " + DIR_LISTING_TEMPLATE.format(path=quoted(words, directory))
        for directory in directories
    ]
    command = f"sh -c {shlex.quote('; '.join(reads))}"
    answer = await as_root(setup, resolved, command)
    try:
        return parse_place(answer.output, len(paths), len(directories))
    except ValueError as unread:
        raise OwnedFileError(
            f"{cell_label(resolved)}: reading {list(directories)}: {unread}: {described(answer)}"
        ) from unread


def parse_place(output: str, count: int, directories: int) -> Place:
    """The :class:`Place` *output* of :func:`read_place` says, for *count* names and
    *directories* directories; ValueError for anything else."""
    groups: "list[list[str]]" = []
    for line in output.split("\n"):
        if line == "@":
            groups.append([])
        elif not groups:
            raise ValueError(f"a line before the first read: {line!r}")
        else:
            groups[-1].append(line)
    if len(groups) != count + directories:
        raise ValueError(f"{len(groups)} reads where {count + directories} were asked")
    nodes = tuple(_node(group) for group in groups[:count])
    listed = tuple(tuple(listed_names("\n".join(group))) for group in groups[count:])
    return Place(nodes, listed)


def _node(lines: "list[str]") -> "Node | None":
    if lines == ["ABSENT"]:
        return None
    if len(lines) != 3:
        raise ValueError(f"not a name's read: {lines!r}")
    fields = lines[0].split(" ")
    if len(fields) != 4 or not all(field.isdigit() for field in fields):
        raise ValueError(f"not a stat line: {lines[0]!r}")
    if lines[1] != "F" and not lines[1].startswith("L "):
        raise ValueError(f"not a kind line: {lines[1]!r}")
    digest = md5sum_answer(lines[2])
    if digest is None:
        raise ValueError(f"not a checksum line: {lines[2]!r}")
    inode, uid, mode, links = fields
    target = lines[1][2:] if lines[1].startswith("L ") else None
    return Node(int(inode), int(uid), int(mode, 8), int(links), target, digest)


# --------------------------------------------------------------------------
# The evidence each case gathers, which the item and its control both judge
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Case:
    """One put onto a name that exists, and the place as root read it before and after."""

    got: Got
    source: Path
    """The local file put, the key its result's per-file entry is under."""

    path: PurePath
    """The name put onto."""

    size: int
    """How many bytes were put."""

    digest: str
    """The MD5 of the bytes put."""

    before: Place
    after: Place


@dataclasses.dataclass(frozen=True)
class Ran:
    """A put onto a program that is running, what ran after it, and, where it failed and
    changed nothing, the same put once the program was stopped and proved gone."""

    case: Case
    running_after: bool
    """Whether the process still ran after the put, no zombie, from the old inode."""

    again: "Case | None" = None
    """The same put, of the same source, repeated once the program was stopped and proved
    gone, where the first failed and changed nothing."""

    refusal: "str | None" = None
    """The cell's transfer's own refusal of a running program's file
    (:data:`BUSY_REFUSALS`); ``None`` where none is measured."""


class Placer:
    """One host's evidence, gathered through *host* and read through *setup*: THE ONE
    SEQUENCE of each case, which the item judges as parts and the control offers wrong.
    Each case is a context: it yields its evidence while what it placed is still there."""

    def __init__(
        self, host: BaseHost, resolved: ResolvedCell, setup: BaseHost, scratch: Path, work: Path
    ) -> None:
        self.host, self.resolved, self.setup = host, resolved, setup
        self.scratch, self.work = scratch, work
        self.label = cell_label(resolved)

    def _dir(self, owner: str) -> Any:
        return owned_dir(self.setup, self.resolved, self.scratch, owner=owner, mode=PLACE_DIR_MODE)

    @contextlib.asynccontextmanager
    async def _boxes(self) -> AsyncIterator["tuple[Path, Path]"]:
        """The login's directory a put is made in, and root's a file's other names sit in."""
        login = self.resolved.login
        assert login is not None
        async with self._dir(login) as box, self._dir(ROOT_LOGIN) as side:
            yield box.path, side.path

    def _file(self, subject: Placed, place: Path) -> Any:
        return owned_file(
            self.setup, self.resolved, place, owner=subject.file_owner, mode=subject.file_mode
        )

    def _second_name(self, target: PurePath, place: Path) -> Any:
        return owned_link(self.setup, self.resolved, target, place, symbolic=False)

    async def _put(
        self,
        subject: Placed,
        path: PurePath,
        directories: "tuple[PurePath, ...]",
        watched: "tuple[PurePath, ...]",
        before: "Place | None" = None,
        *,
        source: "Path | None" = None,
    ) -> Case:
        """A put onto *path*'s name, as *subject*, of *source* (a fresh token's file where none
        is given), with *watched* and *directories* read before (unless given) and after."""
        if source is None:
            source = token_source(self.work, path.name, fresh_token())
            source.chmod(SOURCE_MODE)
        data = source.read_bytes()
        if before is None:
            before = await read_place(self.setup, self.resolved, directories, watched)
        got = await transfer_call(self.host, "put", source, Path(path.parent), subject.user)
        after = await read_place(self.setup, self.resolved, directories, watched)
        return Case(got, source, path, len(data), md5_of(data), before, after)

    @contextlib.asynccontextmanager
    async def named(self, subject: Placed) -> AsyncIterator[Case]:
        """A put onto a file of :attr:`Placed.file_owner` that has a second name in root's
        directory: nodes (the name, the second name)."""
        async with (
            self._boxes() as (box, side),
            self._file(subject, box) as file,
            self._second_name(file.path, side) as other,
        ):
            yield await self._put(subject, file.path, (box, side), (file.path, other))

    @contextlib.asynccontextmanager
    async def symlink(self, subject: Placed) -> AsyncIterator[Case]:
        """A put onto a symbolic link to such a file, the file and a second name of it in
        root's directory: nodes (the link, its target, the target's second name)."""
        async with (
            self._boxes() as (box, side),
            self._file(subject, side) as file,
            self._second_name(file.path, side) as other,
            owned_link(self.setup, self.resolved, file.path, box, symbolic=True) as link,
        ):
            yield await self._put(subject, link, (box, side), (link, file.path, other))

    @contextlib.asynccontextmanager
    async def running(self, subject: Placed) -> AsyncIterator[Ran]:
        """A put onto a program that is running, proved to be that program before it; then
        the program stopped and proved gone, and, where the put failed and changed nothing,
        the same put again: nodes (the program, its second name)."""
        login = self.resolved.login
        assert login is not None
        async with (
            self._boxes() as (box, side),
            owned_program(self.setup, self.resolved, box, owner=login) as program,
            self._second_name(program.path, side) as other,
            witness_through(self.resolved, self.setup, path=scratch_file("placement")) as witness,
        ):
            directories, watched = (box, side), (program.path, other)
            before = await read_place(self.setup, self.resolved, directories, watched)
            await self._launch(witness, program, before)
            case = await self._put(subject, program.path, directories, watched, before)
            running_after = await self._runs(witness, before)
            program_inode = before.nodes[0].inode if before.nodes[0] is not None else None
            try:
                await stop_witnessed(self.setup, witness, exe_inode=program_inode)
            except AssertionError as running:
                raise OwnedFileError(str(running)) from running
            again = None
            if refused_unchanged(case.got, before, case.after):
                again = await self._put(
                    subject, program.path, directories, watched, before, source=case.source
                )
            yield Ran(case, running_after, again, BUSY_REFUSALS.get(self.resolved.cell.transfer))

    async def _launch(self, witness: Witness, program: OwnedFile, before: Place) -> None:
        """Start *program* as the witnessed process and prove it is that program.

        The witnessed shell records itself before it ``exec``s the program, so the process
        is waited for (up to :data:`~tests.conformance._witness._START_WAIT_S`) until its
        executable is the placed file's inode; the read after the put is a single read.

        Raises:
            OwnedFileError: it does not run, or runs from another file.
        """
        command = running_program_template(witness.path, str(program.path), seconds=RUN_SECONDS)
        clean((await self.setup.run(command)).only, self.resolved, command)

        async def started() -> bool:
            return await self._runs(witness, before)

        try:
            await wait_for_async(started, _START_WAIT_S, interval=0.2, on_timeout="not started")
        except WaitTimeoutError:
            raise OwnedFileError(
                f"{self.label}: {program.path} did not start as the witnessed process"
            ) from None

    async def _runs(self, witness: Witness, before: Place) -> bool:
        """Whether the witnessed process runs, no zombie, from the program's inode as it was
        before the put.

        Raises:
            OwnedFileError: the witness cannot be observed (none was written, or the observer
                answered otherwise), as the fixture's own fault, not the put's.
        """
        program = before.nodes[0]
        assert program is not None
        try:
            if await witness.state() != "running":
                return False
        except AssertionError as unobserved:
            raise OwnedFileError(str(unobserved)) from unobserved
        return await executable_inode(self.setup, witness) == program.inode


# --------------------------------------------------------------------------
# The judges
# --------------------------------------------------------------------------


def judge_reported(got: Got, label: str, what: str) -> None:
    """*got* is a put that answered success."""
    judge_transferred(got, label, what)


SIZE_MISMATCH = (
    r"nc transfer to {path}: expected {size} bytes, got {length}"
    r"(?: \(two attempts were made\))?"
)
"""otto's whole report of a put onto a symbolic link over ``nc`` today
(:data:`~tests.conformance._known_failure.NC_LINK_SIZE_ISSUE`): the bytes put against the
link's own length, with the suffix its retry adds (``otto.host.transfer.nc``)."""


BUSY_REFUSALS: "dict[str, str]" = {
    # The remote scp's own error line.
    "scp": r"scp: {path}: Text file busy$",
    # sftp-server's status text, "Failure" alone: the whole message is the source and it.
    "sftp": r"^{source}: Failure\Z",
    # vsftpd refuses to create the file: its reply to the store, as a denial's is.
    "ftp": FTP_PUT_REFUSAL,
    # The listener's redirect onto the destination failing, as a denial's does.
    "nc": NC_PUT_REFUSAL,
}
"""THE ONE TABLE of each backend's own refusal of a put onto a running program's file, the
per-file message's shape (``{path}`` the escaped destination, ``{source}`` the escaped
local source), as measured on the bed's GNU
and BusyBox guests for every row that writes in place. A failure that is not its backend's
refusal (a lost connection, a put that never ran) is no refusal."""


def busy_refused(case: Case, refusal: "str | None") -> bool:
    """Whether *case*'s put failed with *refusal*, its backend's own refusal of a running
    program's file, in its per-file entry for its source."""
    entry = entry_of(case.got, case.source)
    if refusal is None or not failed(case.got) or entry is None or not failed(entry):
        return False
    return entry_matches(case.got, case.source, shape_pattern(refusal, case.path, case.source))


def known_size_mismatch(case: Case) -> bool:
    """Whether *case*'s put failed with :data:`SIZE_MISMATCH` and nothing else: its one
    per-file entry, for its source, is that whole sentence, the bytes put against the
    link's own length."""
    link = case.before.nodes[0]
    got = case.got
    if not failed(got) or link is None or link.target is None:
        return False
    if not isinstance(got.value, dict) or set(got.value) != {case.source}:
        return False
    entry = got.value[case.source]
    if not failed(entry):
        return False
    # A full match with two counts of its own, so not the shared search of a refusal's shape.
    pattern = SIZE_MISMATCH.format(
        path=re.escape(str(case.path)), size=case.size, length=len(link.target)
    )
    return re.fullmatch(pattern, entry.msg) is not None


def _seen(node: "Node | None") -> str:
    return "nothing" if node is None else repr(node)


def judge_written(
    before: "Node | None", after: "Node | None", digest: str, label: str, what: str
) -> None:
    """*after* is *before* written in place: the same inode, owner, mode, link count and
    link target, holding the bytes put."""
    assert before is not None, f"{label}: {what}: nothing was there before the put"
    kept = after is not None and (
        (after.inode, after.uid, after.mode, after.links, after.target)
        == (before.inode, before.uid, before.mode, before.links, before.target)
    )
    written = kept and after is not None and after.digest == digest
    assert written, (
        f"{label}: {what} was not written in place: {before!r} became {_seen(after)}, "
        f"expected the same file holding {digest}"
    )


def _roots_new_file(after: "Node | None", digest: str) -> bool:
    """Whether *after* is a regular file of root's, mode 644, one name, holding *digest*:
    what a replacing put leaves at the name, whatever stood there."""
    return after is not None and (
        (after.uid, after.mode, after.links, after.target, after.digest)
        == (REPLACED_UID, REPLACED_MODE, 1, None, digest)
    )


def judge_new_file(
    before: "Node | None", after: "Node | None", digest: str, label: str, what: str
) -> None:
    """*after* is a new regular file in *before*'s place, a file: another inode (the old one
    is pinned by a second name, so its number cannot come back), root's, mode 644, one name,
    holding the bytes put."""
    assert before is not None, f"{label}: {what}: nothing was there before the put"
    replaced = _roots_new_file(after, digest) and after is not None and after.inode != before.inode
    assert replaced, (
        f"{label}: {what} was not replaced by a new file: {before!r} became {_seen(after)}, "
        f"expected another inode of uid {REPLACED_UID}, mode {REPLACED_MODE:o}, holding {digest}"
    )


def judge_link_replaced(
    before: "Node | None", after: "Node | None", digest: str, label: str, what: str
) -> None:
    """*after* is a regular file in place of the symbolic link *before*: root's, mode 644,
    one name, holding the bytes put. Told by its kind, not its inode number: nothing pins a
    link's number, so the new file may be handed it back."""
    assert before is not None, f"{label}: {what}: nothing was there before the put"
    assert _roots_new_file(after, digest), (
        f"{label}: {what} was not replaced by a regular file: {before!r} became "
        f"{_seen(after)}, expected a file of uid {REPLACED_UID}, mode {REPLACED_MODE:o}, "
        f"holding {digest}"
    )


def judge_unchanged(before: "Node | None", after: "Node | None", label: str, what: str) -> None:
    """*after* is *before*, every field."""
    same = before is not None and after == before
    assert same, f"{label}: {what} changed: {_seen(before)} became {_seen(after)}"


def judge_one_file(first: "Node | None", second: "Node | None", label: str, what: str) -> None:
    """*first* and *second* are two names of one regular file, and only those two."""
    one = (
        first is not None
        and second is not None
        and first.inode == second.inode
        and (first.links, second.links) == (2, 2)
        and first.target is None
    )
    assert one, f"{label}: {what}: {_seen(first)} and {_seen(second)} are not one file's two names"


def judge_entries(before: Place, after: Place, label: str, what: str) -> None:
    """Every directory holds the names it held: no temporary file is left, none is lost."""
    assert after.entries == before.entries, (
        f"{label}: {what} left the directories holding {list(after.entries)}, "
        f"not {list(before.entries)}"
    )


def judge_own_file(case: Case, result: str, label: str, what: str) -> None:
    """A put onto a file with a second name, read through the name put onto: in place, the
    same file (its second name still its) with its owner and mode, holding the new bytes;
    replaced, a new file."""
    judge_reported(case.got, label, what)
    (before, other_before), (after, other_after) = case.before.nodes, case.after.nodes
    judge_one_file(before, other_before, label, f"{what}, before the put")
    if result == IN_PLACE:
        judge_written(before, after, case.digest, label, what)
        judge_one_file(after, other_after, label, f"{what}, after the put")
    else:
        judge_new_file(before, after, case.digest, label, what)
    judge_entries(case.before, case.after, label, what)


def judge_hard_link(case: Case, result: str, label: str, what: str) -> None:
    """The same put, read through the file's second name: in place, it holds the new bytes;
    replaced, it keeps the old file, now its only name."""
    judge_reported(case.got, label, what)
    (before, other_before), other_after = case.before.nodes, case.after.nodes[1]
    judge_one_file(before, other_before, label, f"{what}, before the put")
    if result == IN_PLACE:
        judge_written(other_before, other_after, case.digest, label, f"{what}, its other name")
    else:
        assert other_before is not None
        kept = dataclasses.replace(other_before, links=1)
        judge_unchanged(kept, other_after, label, f"{what}, its other name, now its only one")
    judge_entries(case.before, case.after, label, what)


def judge_link_placed(case: Case, result: str, label: str, what: str) -> None:
    """A put onto a symbolic link: in place, the link is still a link to the same target and
    the target, still the file its second name holds, holds the new bytes (a link removed and
    recreated identical is the same result, and is not told apart); replaced, a regular file
    of root's stands at the link's name (:func:`judge_link_replaced`) and the target is
    untouched."""
    (link_before, target_before, other_before) = case.before.nodes
    (link_after, target_after, other_after) = case.after.nodes
    unlinked = f"{label}: {what}: {_seen(link_before)} was no symbolic link before the put"
    assert link_before is not None, unlinked
    assert link_before.target is not None, unlinked
    judge_one_file(target_before, other_before, label, f"{what}, its target before the put")
    if result == IN_PLACE:
        kept = link_after is not None and link_after.target == link_before.target
        assert kept, (  # the link's own inode is not compared: a link recreated is the same
            f"{label}: {what}, the link: {_seen(link_before)} became {_seen(link_after)}, "
            f"expected still a symbolic link to {link_before.target}"
        )
        judge_written(target_before, target_after, case.digest, label, f"{what}, its target")
        judge_one_file(target_after, other_after, label, f"{what}, its target after the put")
    else:
        judge_link_replaced(link_before, link_after, case.digest, label, f"{what}, the link")
        judge_unchanged(target_before, target_after, label, f"{what}, its target")
        judge_unchanged(other_before, other_after, label, f"{what}, its target's second name")
    judge_entries(case.before, case.after, label, what)


def judge_running(ran: Ran, result: str, label: str, what: str) -> None:
    """A put onto a running program. In place: its backend's own refusal
    (:data:`BUSY_REFUSALS`), the file and its second name unchanged, and the same put, of
    the same source, once the program was stopped and proved
    gone, succeeded, written in place. Replaced: the put succeeded and a new file took the
    name. The program ran on, from the old inode, either way."""
    case = ran.case
    (before, other_before), (after, other_after) = case.before.nodes, case.after.nodes
    judge_one_file(before, other_before, label, f"{what}, before the put")
    if result == IN_PLACE:
        assert busy_refused(case, ran.refusal), (
            f"{label}: {what} was not refused as its transfer refuses a running program's "
            f"file: {transfer_text(case.got)}"
        )
        judge_unchanged(before, after, label, what)
        judge_unchanged(other_before, other_after, label, f"{what}, its second name")
        judge_entries(case.before, case.after, label, what)
        again = ran.again
        assert again is not None, f"{label}: {what}: the put was not repeated"
        repeated = f"{what}, repeated once the program stopped"
        judge_transferred(again.got, label, repeated)
        judge_written(before, again.after.nodes[0], again.digest, label, repeated)
        judge_entries(case.before, again.after, label, repeated)
    else:
        judge_reported(case.got, label, what)
        judge_new_file(before, after, case.digest, label, what)
        assert other_before is not None
        kept = dataclasses.replace(other_before, links=1)
        judge_unchanged(kept, other_after, label, f"{what}, its second name, now its only one")
        judge_entries(case.before, case.after, label, what)
    assert ran.running_after, (
        f"{label}: {what}: the program no longer runs from the file it was started from"
    )


# --------------------------------------------------------------------------
# The item
# --------------------------------------------------------------------------


async def ask(placer: Placer, subject: Placed, row: Today, part: "Callable[..., Any]") -> None:
    """Every part of *subject*, judged as *row* says, each before what it asked of is
    removed."""
    label, p, result = placer.label, subject.prefix, row.result
    what = f"a put as {p} onto"
    async with placer.named(subject) as named:
        with part(f"{p}/own-file"):
            judge_own_file(named, result, label, f"{what} a file")
        with part(f"{p}/hard-link"):
            judge_hard_link(named, result, label, f"{what} a file with a second name")
    async with placer.symlink(subject) as linked:
        with part(f"{p}/link/placed"):
            judge_link_placed(linked, result, label, f"{what} a symbolic link")
        name = f"{p}/link/reported"
        known = row.link_report_issue is None or succeeded(linked.got)
        known = known or known_size_mismatch(linked)
        with part(name, None if known else f"{name} (failed, but not with the known refusal)"):
            judge_reported(linked.got, label, f"{what} a symbolic link")
    if subject.runs_program:
        async with placer.running(subject) as ran:
            with part(f"{p}/running-program"):
                judge_running(ran, result, label, f"{what} a running program")


@pytest.mark.observable(
    "what a put over `{cell.transfer}` leaves onto a file that exists, a second name of it, a "
    "symbolic link to it and a running program, for the login and for root where the login "
    "may elevate: written in place, or replaced by a new file, as today's table says for who "
    "puts it and the transfer"
)
async def test_a_put_onto_a_file_that_exists_leaves_what_today_s_table_says(
    resolved_cell: ResolvedCell,
    remote_scratch: Path,
    transfer_work: Path,
    note_observable: "Callable[[str], None]",
) -> None:
    """Each subject's put onto a file with a second name, a symbolic link and a running
    program; a part each, judged by its row of :data:`TODAY`."""
    resolved = resolved_cell
    label = cell_label(resolved)
    parts = Parts(label)
    asked: "list[str]" = []

    def part(name: str, failed_as: "str | None" = None):
        asked.append(name)
        return parts.part(failed_as or name)

    rows = [(subject, today(resolved, subject)) for subject in placement_subjects(resolved)]
    missing = [subject.prefix for subject, row in rows if row is None]
    assert not missing, (
        f"{label}: today's table has no row for {missing} over {resolved.cell.transfer}"
    )
    arm = arm_of(resolved)
    assert arm in ARMS, f"{label}: the results {arm!r} are no arm the page shows"
    note_observable(observable_of(resolved, arm))
    async with resolved.open_host() as host, setup_host(host, resolved) as setup:
        placer = Placer(host, resolved, setup, remote_scratch, transfer_work)
        for subject, row in rows:
            assert row is not None
            await ask(placer, subject, row, part)
    assert asked == part_names(resolved), f"{label}: asked {asked}"
    parts.finish()


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


MOVED_LINK = {
    IN_PLACE: "replaced where its row keeps it",
    REPLACED: "kept where its row replaces it",
}
"""The control's link offered the other way than its row places it."""


def flipped(result: str) -> str:
    """The other result."""
    return REPLACED if result == IN_PLACE else IN_PLACE


@pytest.mark.positive_control("put-placement")
async def test_control_the_other_result_a_leftover_or_a_stopped_program_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path
) -> None:
    """The judges pass the cell's own answer for its first subject and refuse it judged as the
    other result, a leftover temporary file, the link replaced where its row keeps it (or
    kept where its row replaces it), a program that stopped, and, where the row expects
    success, a failed put offered as reported. No product is patched."""
    resolved = resolved_cell
    label = cell_label(resolved)
    subject = placement_subjects(resolved)[0]
    row = today(resolved, subject)
    assert row is not None, f"{label}: today's table has no row for {subject.prefix}"
    async with resolved.open_host() as host, setup_host(host, resolved) as setup:
        placer = Placer(host, resolved, setup, remote_scratch, transfer_work)
        async with placer.named(subject) as named:
            pass
        async with placer.symlink(subject) as linked:
            pass
        ran = None
        if subject.runs_program:
            async with placer.running(subject) as ran:
                pass
    wrong = control_offers(subject, row, label, named, linked, ran)
    passed = await passing_directions(wrong)
    assert not passed, f"{label}: the judges passed {passed}"


def control_offers(
    subject: Placed, row: Today, label: str, named: Case, linked: Case, ran: "Ran | None"
) -> "dict[str, Callable[[], None]]":
    """The cell's own answers judged honest, and the wrong offers the control makes of them:
    THE ONE TABLE of what the control proves can go red."""
    result, other, p = row.result, flipped(row.result), subject.prefix
    judge_own_file(named, result, label, "the honest put onto a file")
    judge_hard_link(named, result, label, "the honest put onto a second name")
    judge_link_placed(linked, result, label, "the honest put onto a link")
    if row.link_report_issue is None:
        judge_reported(linked.got, label, "the honest put onto a link")
    stray_entries = ((*named.after.entries[0], ".tmp-stray"), *named.after.entries[1:])
    stray = dataclasses.replace(
        named, after=dataclasses.replace(named.after, entries=stray_entries)
    )
    link_before, link_after = linked.before.nodes[0], linked.after.nodes[0]
    assert link_before is not None
    assert link_after is not None
    swapped = (
        dataclasses.replace(link_after, target=None)
        if result == IN_PLACE
        else dataclasses.replace(link_before, digest=linked.digest)
    )
    moved = dataclasses.replace(
        linked, after=dataclasses.replace(linked.after, nodes=(swapped, *linked.after.nodes[1:]))
    )
    offers = {
        f"{p}'s put onto a file judged as {other}": lambda: judge_own_file(
            named, other, label, "c"
        ),
        f"{p}'s put onto a second name judged as {other}": lambda: judge_hard_link(
            named, other, label, "c"
        ),
        f"{p}'s put onto a link judged as {other}": lambda: judge_link_placed(
            linked, other, label, "c"
        ),
        f"{p}'s put that left a temporary file": lambda: judge_own_file(stray, result, label, "c"),
        f"{p}'s link {MOVED_LINK[result]}": lambda: judge_link_placed(moved, result, label, "c"),
    }
    if row.link_report_issue is None:
        lost = failed_result(linked.source, f"{linked.source}: Connection lost")
        offers[f"{p}'s failed put onto a link offered as reported"] = lambda: judge_reported(
            lost, label, "c"
        )
    if ran is not None:
        judge_running(ran, result, label, "the honest put onto a running program")
        stopped = dataclasses.replace(ran, running_after=False)
        offers[f"{p}'s put onto a running program judged as {other}"] = lambda: judge_running(
            ran, other, label, "c"
        )
        offers[f"{p}'s put after which the program stopped"] = lambda: judge_running(
            stopped, result, label, "c"
        )
        if ran.again is not None:
            lost = failed_result(ran.again.source, f"{ran.again.source}: Connection lost")
            unrepeated = dataclasses.replace(ran, again=dataclasses.replace(ran.again, got=lost))
            offers[f"{p}'s refusal whose repeat also failed"] = lambda: judge_running(
                unrepeated, result, label, "c"
            )
            dropped = failed_result(ran.case.source, f"{ran.case.source}: Connection lost")
            not_refused = dataclasses.replace(ran, case=dataclasses.replace(ran.case, got=dropped))
            offers[f"{p}'s lost connection offered as the refusal"] = lambda: judge_running(
                not_refused, result, label, "c"
            )
    return offers
