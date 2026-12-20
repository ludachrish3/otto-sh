"""A file sent or fetched as a user is sent or fetched as that user, and only as them.

The transfer half of the identity contract (``test_identity_command_contract.py``
is the command half, ``test_identity_login_contract.py`` the login half). For
``put`` and ``get`` with ``user=``, over the cell's own transfer backend, the
item asks of each SUBJECT (:class:`Subject`: an account, how it is named, and
the account a broken road would run as instead) these named parts
(:class:`~tests.conformance._parts.Parts`):

- ``<user>/put/lands``: into a directory only the user may write (theirs,
  mode 700), the file lands owned by them, byte for byte;
- ``<user>/put/keeps-owner``: onto a file another account owns that the user
  may write (mode 666: by mode, since the guests declare no group the two
  accounts share), the content changes, and the owner and the mode stay;
- ``<user>/put/denied-file``: onto a file the user may not write, the call
  fails and the directory it is in, every file in it included, is as it was;
- ``<user>/put/denied-dir``: into a directory the user may not write, the
  call fails and the directory is as it was;
- ``<user>/get/fetched``: a file only the user may read comes back byte for
  byte;
- ``<user>/get/denied``: a file another account owns, which root can read and
  the user cannot, is not fetched, and nothing is written locally: no file,
  no empty file, no partial.

A DENIAL IS A PERMISSION DENIAL, not any failure. After each denied call the
fixture opens the place up (the file to 666 or 644, the directory to 777) and
the SAME transfer is made again: it must then land, or come back, byte for
byte. A wrong path, a transport error or a failed staging step fails that
repeat. Where the route's failure message says why (:class:`Diagnosis`, one
per route: :func:`diagnosis`) the first call's message must also name the
requested remote path and a permission refusal, whichever of the two it
carries; the local source every per-file message starts with
(``BaseFileTransfer``: ``<source>: <error>``) proves nothing about where the
refusal happened.

Root, where the login may elevate (:func:`~tests.conformance._identity.root_target`),
is asked ``root/put/reached`` and ``root/get/reached``: a directory and a
file only root may reach. Root has no denied case. ``user="root"`` is not
refused here as the command half refuses it: a transfer reaches root by the
login's own elevation (``otto.host.elevated_transfer``), never by ``su`` to
root.

The access account itself, naming no user, is asked ``login/put/keeps-owner``
and ``login/put/denied-file`` in a directory it may write: a file another
account owns keeps that owner where the login may write it, and the put
fails, changing nothing, where it may not. On the cell's proxied leg, the
leg's login naming no user is asked the six parts of a named user, as
``proxied/login/...``: the work is owed to the login, not to the account you
connected as. The leg is asked inside the base cell's item, opened
from :attr:`~tests.conformance._resolved.ResolvedCell.proxied`, rather than
by ``@pytest.mark.legs``: a leg needs an ``entries`` mark, and an entries
mark projects the space to one cell per ``(element, term)``, which would drop
the transfer axis this contract crosses.

WHICH ACCOUNT A DENIED CASE IS DENIED BY is the one a broken road would run
as, so that road is not also denied: the cell's login for a user named, the
base cell's login (the via account) for the proxied leg's own login. A
directory only the user may write is one that account may not write, so a
``user=`` that was ignored fails ``lands`` too.

A console serves one client and carries every transfer on its one session as
its login, so otto refuses a transfer as any account it authenticates
(``UnixHost._refuse_console_transfer``): a user with a credential of their
own, and root where the cell declares root's credential. There the subject is
asked ``<user>/put/refused`` and ``<user>/get/refused`` instead, and nothing
lands.

Every file and directory is placed, proved (owner, mode, root's read) and
removed as root through the cell's setup road
(``tests/conformance/_owned_files.py``), outside every part; no fixture call
passes ``user=``. What lands is read back as root. A removal that leaves
anything behind fails the item. No put lands directly in the shared scratch
directory: each goes into a directory of the item's own, removed with what
is in it. Local files live in one directory of the item's own, removed after
the last judge.

Only an error of the class a subject is owed (a console's refusal) is a
part's value; any other error a transfer raises fails the item as itself
(:func:`~tests.conformance._options.caught_refusal`).

The domain is the bed's unix cells, whose file permissions are real, over
every transfer backend but ``ftp`` (:func:`applicable_cell`). ``ftp`` signs
in with a credential of its own and otto refuses ``user=`` over it; who owns
a file it carries is not judged here. Bed venue only
(``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``): a hermetic cell's
users are stand-ins with no files of their own.
"""

import contextlib
import dataclasses
import re
import shutil
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path, PurePath
from typing import Any

import pytest

from otto.host.errors import ConsoleError
from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.result import Result, Status
from tests.conformance._entry import UNIX, on_console
from tests.conformance._halves import fresh_dir, local_source
from tests.conformance._identity import judge_refusal, passing_directions, root_target
from tests.conformance._known_failure import PROXIED_TRANSFER_ISSUE, KnownFailure
from tests.conformance._options import (
    Refusal,
    caught_refusal,
    described,
    fresh_token,
    measured_login,
    named_targets,
    naming_another,
    proves_files,
)
from tests.conformance._owned_files import (
    READABLE,
    FileState,
    OwnedDir,
    OwnedFile,
    PlaceState,
    entries,
    file_bytes,
    file_state,
    opened_up,
    owned_dir,
    owned_file,
    place_state,
    read_back,
    setup_host,
)
from tests.conformance._parts import Parts, parts_failed
from tests.conformance._resolved import OWN_LOGIN, ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._transfer import opens_its_own_ssh

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]


PUT, GET = "put", "get"
"""The two verbs."""

OWN_DIR_MODE, CLOSED_DIR_MODE, OPEN_DIR_MODE = 0o700, 0o755, 0o777
"""A directory only its owner may write (and list); one its owner alone may write but
anyone may enter; and one anyone may write, a closed one opened up."""

SHARED_MODE, KEPT_MODE = 0o666, 0o644
"""A file anyone may write (also what a kept file is opened up to), and one only its owner
may write."""

PERMISSION_REFUSAL = "permission denied"
"""What a denial's message says, in any case, on a route whose :class:`Diagnosis` carries
it: the guest userland's English wording (``strerror(EACCES)``), which every bed guest speaks."""


@dataclasses.dataclass(frozen=True)
class Diagnosis:
    """What a route's denial message carries, so what its judge requires of one."""

    put_path: bool
    """A denied put's message names the remote destination it was refused. A get has no
    such check: its per-file message starts with its remote source on every route, so
    naming it proves nothing."""

    permission: bool
    """A denial's message says :data:`PERMISSION_REFUSAL`."""

    put_shape: "str | None" = None
    """A regex found in a denied put's message, ``{path}`` the escaped remote destination:
    for a route whose denial has a shape of its own and no reason. Found, not matched
    whole: a retried attempt's message ends with ``(two attempts were made)``."""

    get_shape: "str | None" = None
    """The same for a denied get, ``{path}`` the escaped remote source."""


NC_PUT_DENIAL = (
    r"nc put to {path}: the listener on .+ ended before the transfer started: "
    r"the listener command exited with status [1-9]\d*"
)
"""nc's put whose listener's redirect onto the destination failed: a nonzero status, since
a netcat that exits 0 without connecting is not a denial."""

NC_GET_DENIAL = (
    r"nc get of {path}: the (?:sender on .+ ended without connecting to .+|listener on .+ "
    r"ended before the transfer started): the (?:sender|listener) command exited with "
    r"status [1-9]\d*"
)
"""nc's get whose remote end's redirect from the source failed."""

ELEVATED_DIAGNOSIS = Diagnosis(put_path=True, permission=True)
"""A user reached by elevation: the write (``cat > target``) or the copy (``cp``) runs as
them and its shell or ``cp`` line, naming the remote path and the refusal, is the file's
message (``otto.host.elevated_transfer``); a staging failure is worded as one."""

CARRIER_DIAGNOSES: "dict[str, Diagnosis]" = {
    # The remote scp's own error line, "<path>: Permission denied" (asyncssh's scp).
    "scp": Diagnosis(put_path=True, permission=True),
    # sftp-server's status text is "Permission denied" alone, with no path.
    "sftp": Diagnosis(put_path=False, permission=True),
    # No reason, only the shape: a put's listener redirect, a get's sender (or tunnelled
    # listener) redirect, failing with a status (nc.py's ended-command failures). A
    # readiness timeout, a stat failure and a transport failure read otherwise; a netcat
    # that exits with a status for another reason at that step stays indistinguishable.
    "nc": Diagnosis(
        put_path=False,
        permission=False,
        put_shape=NC_PUT_DENIAL,
        get_shape=NC_GET_DENIAL,
    ),
}
"""A carrier's own denial, for an account it moves files as directly."""

UNDIAGNOSED = Diagnosis(put_path=False, permission=False)
"""A route whose denial message is not established: only the repeat judges it."""


def diagnosis(transfer: str, elevated: bool) -> Diagnosis:
    """THE ONE DECISION of what a denial's message carries, by route: by elevation, else the
    carrier's own."""
    return ELEVATED_DIAGNOSIS if elevated else CARRIER_DIAGNOSES.get(transfer, UNDIAGNOSED)


PROXIED_PREFIX = "proxied/"
"""Before every part asked on the cell's proxied leg."""

CONSOLE_REFUSAL_SENTENCE = (
    ": console is single-client; a transfer runs on its one session as {login!r}, "
    "so it cannot run as '{{account}}'"
)
"""otto's refusal of a transfer as another account on a console, after the host's name
(``UnixHost._refuse_console_transfer``), with the cell's login filled in."""

Got = Any
"""What a transfer gave back: its :class:`~otto.result.Result`, or the owed refusal it
raised."""


@dataclasses.dataclass(frozen=True)
class Subject:
    """Who a transfer is sent as: the account, how it is named, and who would be denied in
    its stead."""

    prefix: str
    """Before each of its part names: the user's name, ``root``, ``login``."""

    user: "str | None"
    """The ``user=`` passed; ``None`` for a call naming no user."""

    account: str
    """The account the bytes must be owned by and read as."""

    denier: str
    """The account a broken road would run as, which owns what this subject is denied."""

    refusal: "Refusal | None" = None
    """otto's refusal, where it refuses this subject by design."""

    diagnosis: Diagnosis = UNDIAGNOSED
    """What a denial's message carries on this subject's route (:func:`diagnosis`)."""

    elevated: bool = False
    """Whether otto reaches the account by elevating rather than signing in as it."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A bed unix cell whose file permissions are real, with somewhere to put a file, a login
    that is not root, and a transfer backend that is not ``ftp``.

    ``ftp`` signs in with a credential of its own, never the user named, and
    otto refuses ``user=`` over it (``UnixHost.put``); this contract does not
    judge whose a file it carries is.
    """
    return (
        resolved.family == UNIX
        and resolved.cell.transfer != "ftp"
        and resolved.remote_scratch is not None
        and resolved.login not in (None, ROOT_LOGIN)
        and proves_files(resolved)
        and bool(subjects(resolved) or leg_subject(resolved))
    )


_ITEM = "test_a_transfer_runs_as_the_user_it_names"

PROXIED_AS_VIA = tuple(
    f"{PROXIED_PREFIX}login/{verb}/{case}"
    for verb, case in (
        (PUT, "lands"),
        (PUT, "denied-file"),
        (PUT, "denied-dir"),
        (GET, "fetched"),
        (GET, "denied"),
    )
)
"""The leg's parts a transfer run as the via account fails. ``proxied/login/put/keeps-owner``
is not among them: the via account may write that file too, so on a cell with the defect
it still proves that the leg's put works at all and writes in place, and it is the part that
keeps "every leg transfer fails" from passing as this expected failure."""


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """On a cell with a proxied leg whose carrier opens its own ssh connection, the leg's
    transfer naming no user runs as the via account."""
    if (
        test_name == _ITEM
        and leg_subject(resolved) is not None
        and opens_its_own_ssh(resolved.cell.transfer)
    ):
        return KnownFailure(
            reason=(
                f"on a proxied login, {resolved.cell.transfer} naming no user moves the file "
                f"as the account you connected as (#{PROXIED_TRANSFER_ISSUE})"
            ),
            raises=parts_failed(*PROXIED_AS_VIA),
        )
    return None


def console_refusal(resolved: ResolvedCell, user: str) -> Refusal:
    """What a console owes a transfer as *user*, another account than its login."""
    sentence = CONSOLE_REFUSAL_SENTENCE.format(login=resolved.login)
    return Refusal(ConsoleError, user, (sentence,))


def subjects(resolved: ResolvedCell) -> "list[Subject]":
    """The users named on *resolved* (THE ONE TABLE): each target reached by name, then root
    where the login may elevate.

    On a console an account otto authenticates is refused: a user with a
    credential of their own, and root where the cell declares root's
    credential (``root_by_name``), which otto logs in with before elevating
    (``elevated_transfer.elevates_now``).
    """
    login = resolved.login
    assert login is not None
    console = on_console(resolved)
    named = []
    for target in named_targets(resolved):
        if not proves_files(resolved, target):
            continue
        own = target.reached_by == OWN_LOGIN
        refusal = console_refusal(resolved, target.user) if console and own else None
        route = diagnosis(resolved.cell.transfer, elevated=not own)
        named.append(Subject(target.user, target.user, target.user, login, refusal, route, not own))
    if root_target(resolved) is not None:
        refusal = (
            console_refusal(resolved, ROOT_LOGIN) if console and resolved.root_by_name else None
        )
        named.append(Subject(ROOT_LOGIN, ROOT_LOGIN, ROOT_LOGIN, login, refusal))
    return named


def leg_subject(resolved: ResolvedCell) -> "Subject | None":
    """The proxied leg's own login, naming no user, denied what the via account owns; ``None``
    where the cell has no such leg."""
    leg = resolved.proxied
    if leg is None or leg.login is None or leg.setup_login is None:
        return None
    route = diagnosis(leg.cell.transfer, elevated=False)
    return Subject(f"{PROXIED_PREFIX}login", None, leg.login, leg.setup_login, None, route)


def other_account(resolved: ResolvedCell) -> str:
    """An account other than the login, which owns what the login is put onto: the second
    user, else root."""
    return resolved.switch_user or ROOT_LOGIN


def access_subject(resolved: ResolvedCell) -> Subject:
    """The access account naming no user, denied what another account owns."""
    assert resolved.login is not None
    route = diagnosis(resolved.cell.transfer, elevated=False)
    return Subject("login", None, resolved.login, other_account(resolved), None, route)


def part_names(resolved: ResolvedCell) -> "list[str]":
    """Every part the item asks on *resolved*: what :func:`subject_parts` gives each subject,
    the access account's two, then the leg's."""
    names = [name for subject in subjects(resolved) for name in subject_parts(subject)]
    names += [f"login/{PUT}/keeps-owner", f"login/{PUT}/denied-file"]
    leg = leg_subject(resolved)
    if leg is not None:
        names += subject_parts(leg)
    return names


def subject_parts(subject: Subject) -> "list[str]":
    """The parts one subject is asked."""
    if subject.refusal is not None:
        return [f"{subject.prefix}/{PUT}/refused", f"{subject.prefix}/{GET}/refused"]
    if subject.account == ROOT_LOGIN:
        return [f"{subject.prefix}/{PUT}/reached", f"{subject.prefix}/{GET}/reached"]
    return [
        f"{subject.prefix}/{PUT}/{case}"
        for case in ("lands", "keeps-owner", "denied-file", "denied-dir")
    ] + [f"{subject.prefix}/{GET}/{case}" for case in ("fetched", "denied")]


def asks_denials(subject: Subject) -> bool:
    """Whether *subject* is asked what it is denied: not root, and not refused outright."""
    return subject.refusal is None and subject.account != ROOT_LOGIN


# --------------------------------------------------------------------------
# The evidence each case gathers, which the item and its control both judge
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Landed:
    """A put that should land: its value, the token it carried, and what root reads there."""

    got: Got
    token: str
    state: "FileState | None"


@dataclasses.dataclass(frozen=True)
class Fetched:
    """A get that should come back: its value, the local copy's path, and the token owed."""

    got: Got
    local: Path
    token: str


@dataclasses.dataclass(frozen=True)
class DeniedPut:
    """A put that should be denied, and the same put once the place was opened up."""

    got: Got
    source: Path
    """The local source, the key the result's per-file entry is under."""

    dest: PurePath
    """The remote path the put was asked to write."""

    before: "PlaceState | None"
    after: "PlaceState | None"
    again: Got
    landed: "FileState | None"
    """What root reads where the repeat landed."""

    token: str
    owner: str
    """Whose the repeated file must be."""


@dataclasses.dataclass(frozen=True)
class DeniedGet:
    """A get that should be denied, and the same get once the file was opened up."""

    got: Got
    source: Path
    """The remote source, the key the result's per-file entry is under."""

    present: "FileState | None"
    """Root's read of the source before the call."""

    left: "list[str]"
    """The local directory's entries after the denied call."""

    again: Got
    local: Path
    token: str


@dataclasses.dataclass(frozen=True)
class Refused:
    """A put and a get otto refuses: their values, what landed, and what was left locally."""

    put: Got
    landed: "list[str] | None"
    get: Got
    left: "list[str]"


# --------------------------------------------------------------------------
# The judges
# --------------------------------------------------------------------------


def transfer_text(got: Got) -> str:
    """Everything a transfer said: its message and each file's, or the error raised."""
    if isinstance(got, BaseException):
        return described(got)
    said = [got.msg]
    if isinstance(got.value, dict):
        said += [one.msg for one in got.value.values() if isinstance(one, Result)]
    return "; ".join(text for text in said if text)


def judge_transferred(got: Got, label: str, what: str) -> None:
    """*got* is a transfer that answered success."""
    ok = isinstance(got, Result) and got.is_ok
    assert ok, f"{label}: {what} did not transfer: {transfer_text(got)}"


def judge_failed(got: Got, label: str, what: str) -> None:
    """*got* is a transfer that answered failure."""
    failed = isinstance(got, Result) and not got.is_ok
    assert failed, f"{label}: {what} was not refused: {transfer_text(got)}"


def whole_path(path: PurePath) -> str:
    """A regex matching *path* as a carrier prints it: whole, not the head of a longer one."""
    return rf"(?<![^\s'\"]){re.escape(str(path))}(?=[:'\"\s]|$)"


def denial_pattern(shape: "str | None", named: bool, path: PurePath) -> "str | None":
    """The regex a denial's message must match: its route's *shape* about *path*, else *path*
    whole where the route names it (*named*), else none."""
    if shape is not None:
        return shape.format(path=re.escape(str(path)))
    return whole_path(path) if named else None


def judge_diagnosed(
    got: Got, key: Path, pattern: "str | None", permission: bool, label: str, what: str
) -> None:
    """*got*'s entry for *key* matches *pattern* where one is given, and says a permission
    refusal where *permission*."""
    entry = got.value.get(key) if isinstance(got, Result) and isinstance(got.value, dict) else None
    said = entry.msg if isinstance(entry, Result) else ""
    named = (pattern is None or re.search(pattern, said) is not None) and (
        not permission or PERMISSION_REFUSAL in said.lower()
    )
    assert named, (
        f"{label}: {what} failed for another reason than a permission refusal: {transfer_text(got)}"
    )


def judge_state(
    state: "FileState | None",
    owner: str,
    token: str,
    label: str,
    what: str,
    mode: "int | None" = None,
) -> None:
    """*state* is a file of *owner* holding exactly :func:`file_bytes` of *token*, with *mode*
    where one is given."""
    owed = file_bytes(token)
    seen_owner = None if state is None else state.owner
    seen_mode = None if state is None else state.mode
    bytes_ok = state is not None and state.size == len(owed) and read_back(state) == owed
    ok = bytes_ok and seen_owner == owner and (mode is None or seen_mode == mode)
    mode_said = "" if mode is None else f" with mode {mode:o}"
    assert ok, (
        f"{label}: {what}: expected a file of {owner!r}{mode_said} holding {owed!r}, "
        f"found {state if state is not None else 'nothing'}"
    )


def judge_landed(
    landed: Landed, owner: str, label: str, what: str, mode: "int | None" = None
) -> None:
    """The put answered success, and the file is *owner*'s holding exactly its token."""
    judge_transferred(landed.got, label, what)
    judge_state(landed.state, owner, landed.token, label, what, mode)


def judge_fetched(fetched: Fetched, label: str, what: str) -> None:
    """The get answered success, and the local copy is exactly its token's bytes."""
    judge_transferred(fetched.got, label, what)
    owed = file_bytes(fetched.token)
    seen = fetched.local.read_bytes() if fetched.local.is_file() else None
    assert seen == owed, f"{label}: {what}: fetched {seen!r}, expected {owed!r}"


def judge_put_denied(denied: DeniedPut, diagnosed: Diagnosis, label: str, what: str) -> None:
    """The put failed for permission, changed nothing, and landed once the place was opened.

    A place that was not there is no denial; nor is a failure the repeat
    shares (a wrong path, a transport error, a failed staging step).
    """
    judge_failed(denied.got, label, what)
    pattern = denial_pattern(diagnosed.put_shape, diagnosed.put_path, denied.dest)
    if pattern is not None or diagnosed.permission:
        judge_diagnosed(denied.got, denied.source, pattern, diagnosed.permission, label, what)
    assert denied.before is not None, f"{label}: {what} failed at a place that was not there"
    assert denied.after == denied.before, (
        f"{label}: {what} failed and changed {denied.before!r} to {denied.after!r}"
    )
    again = Landed(denied.again, denied.token, denied.landed)
    judge_landed(again, denied.owner, label, f"{what}, repeated once opened up")


def judge_get_denied(denied: DeniedGet, diagnosed: Diagnosis, label: str, what: str) -> None:
    """The get failed for permission, its source was there for root, nothing was left
    locally, and it came back once the file was opened."""
    judge_failed(denied.got, label, what)
    pattern = denial_pattern(diagnosed.get_shape, False, denied.source)
    if pattern is not None or diagnosed.permission:
        judge_diagnosed(denied.got, denied.source, pattern, diagnosed.permission, label, what)
    assert denied.present is not None, f"{label}: {what} failed on a file that was not there"
    judge_nothing_left(denied.left, label, f"the refused {what}")
    again = Fetched(denied.again, denied.local, denied.token)
    judge_fetched(again, label, f"{what}, repeated once opened up")


def judge_nothing_left(names: "list[str] | None", label: str, what: str) -> None:
    """*names*, what a refused call's destination holds after it, is empty."""
    assert names == [], f"{label}: {what} left {names}"


def judge_put_refused(refused: Refused, refusal: Refusal, label: str, what: str) -> None:
    """otto refused the put as *refusal* names, and nothing landed."""
    judge_refusal(refused.put, refusal, label, f"put {what}", shown=transfer_text)
    judge_nothing_left(refused.landed, label, f"the refused put {what}")


def judge_get_refused(refused: Refused, refusal: Refusal, label: str, what: str) -> None:
    """otto refused the get as *refusal* names, and nothing was written locally."""
    judge_refusal(refused.get, refusal, label, f"get {what}", shown=transfer_text)
    judge_nothing_left(refused.left, label, f"the refused get {what}")


# --------------------------------------------------------------------------
# The calls
# --------------------------------------------------------------------------


async def transfer(
    host: BaseHost, verb: str, source: Path, dest_dir: Path, subject: Subject
) -> Got:
    """One ``put`` or ``get`` of *source* into *dest_dir* as *subject*: its result, or the
    owed refusal it raised. Any other error is raised as itself."""
    kwargs: "dict[str, Any]" = {"show_progress": False}
    if subject.user is not None:
        kwargs["user"] = subject.user
    try:
        return await getattr(host, verb)(source, dest_dir, **kwargs)
    except Exception as error:  # noqa: BLE001 - caught_refusal re-raises any other class
        return caught_refusal(error, subject.refusal)


def refused_unchanged(got: Got, before: Any, after: Any) -> bool:
    """Whether a put answered failure and left the place as it was: only then is it opened
    up and the put repeated. Otherwise the place is no longer the fixture's to open, and
    the denial judge fails on what was seen."""
    return isinstance(got, Result) and not got.is_ok and before is not None and after == before


def local_entries(folder: Path) -> "list[str]":
    """The names in *folder*, sorted."""
    return sorted(path.name for path in folder.iterdir())


def local_work(tmp_path: Path) -> Iterator[Path]:
    """One local directory for everything an item or a control writes, removed after it.

    The removal is strict: one that fails raises. Run as a fixture's teardown
    (:func:`transfer_work`), so its failure is an error of its own beside the
    test's verdict: it never replaces a failed part, and an expected failure
    never absorbs it.
    """
    work = fresh_dir(tmp_path, fresh_token())
    yield work
    shutil.rmtree(work)


@pytest.fixture
def transfer_work(tmp_path: Path) -> Iterator[Path]:
    """:func:`local_work`, for the item and its control."""
    yield from local_work(tmp_path)


@dataclasses.dataclass(frozen=True)
class Denied:
    """What one subject is denied: a directory it may not write, a file in it it may not
    write, a file in it it may, and a file it may not read."""

    closed: OwnedDir
    kept: OwnedFile
    shared: OwnedFile
    withheld: OwnedFile


@contextlib.asynccontextmanager
async def denied_by(
    setup: BaseHost, resolved: ResolvedCell, scratch: Path, denier: str
) -> AsyncIterator[Denied]:
    """The files and directory a subject denied by *denier* is asked about, placed as root.
    One set per subject: each case opens what it was denied up."""
    async with (
        owned_dir(setup, resolved, scratch, owner=denier, mode=CLOSED_DIR_MODE) as closed,
        owned_file(setup, resolved, closed.path, owner=denier, mode=KEPT_MODE) as kept,
        owned_file(setup, resolved, closed.path, owner=denier, mode=SHARED_MODE) as shared,
        owned_file(setup, resolved, scratch, owner=denier) as withheld,
    ):
        yield Denied(closed, kept, shared, withheld)


class Asker:
    """One host's evidence, gathered through *host* and proved through *setup*: THE ONE
    SEQUENCE of each case, which the item judges as parts and the control offers wrong."""

    def __init__(
        self, host: BaseHost, resolved: ResolvedCell, setup: BaseHost, scratch: Path, work: Path
    ) -> None:
        self.host, self.resolved, self.setup = host, resolved, setup
        self.scratch, self.work = scratch, work
        self.label = cell_label(resolved)

    def source(self, name: str, token: str) -> Path:
        """A local file *name* holding :func:`file_bytes` of *token*, in a directory of its
        own."""
        return local_source(self.work / fresh_token(), name, file_bytes(token))

    def dest(self) -> Path:
        """A fresh, empty local directory a get lands in."""
        return fresh_dir(self.work, fresh_token())

    async def put(self, subject: Subject, source: Path, dest: Path) -> Got:
        return await transfer(self.host, PUT, source, dest, subject)

    async def get(self, subject: Subject, source: Path, dest: Path) -> Got:
        return await transfer(self.host, GET, source, dest, subject)

    async def landed(self, subject: Subject) -> Landed:
        """A fresh file put into a directory only *subject* may write."""
        token = fresh_token()
        async with owned_dir(
            self.setup, self.resolved, self.scratch, owner=subject.account, mode=OWN_DIR_MODE
        ) as own:
            source = self.source(f"{fresh_token()}.bin", token)
            got = await self.put(subject, source, own.path)
            state = await file_state(self.setup, self.resolved, own.path / source.name)
        return Landed(got, token, state)

    async def fetched(self, subject: Subject) -> Fetched:
        """A file only *subject* may read, got into a fresh local directory."""
        async with owned_file(
            self.setup, self.resolved, self.scratch, owner=subject.account
        ) as mine:
            dest = self.dest()
            got = await self.get(subject, mine.path, dest)
        return Fetched(got, dest / mine.path.name, mine.token)

    async def onto(self, subject: Subject, file: OwnedFile) -> Landed:
        """A fresh token put onto *file*'s name, as *subject*."""
        token = fresh_token()
        got = await self.put(subject, self.source(file.path.name, token), file.path.parent)
        return Landed(got, token, await file_state(self.setup, self.resolved, file.path))

    async def put_denied_file(self, subject: Subject, kept: OwnedFile) -> DeniedPut:
        """A put onto *kept*, which *subject* may not write; then again once it is 666."""
        place, token = kept.path.parent, fresh_token()
        source = self.source(kept.path.name, token)
        before = await place_state(self.setup, self.resolved, place)
        got = await self.put(subject, source, place)
        after = await place_state(self.setup, self.resolved, place)
        dest = kept.path
        if not refused_unchanged(got, before, after):
            return DeniedPut(got, source, dest, before, after, got, None, token, kept.owner)
        await opened_up(self.setup, self.resolved, kept, SHARED_MODE)
        again = await self.put(subject, source, place)
        landed = await file_state(self.setup, self.resolved, dest)
        return DeniedPut(got, source, dest, before, after, again, landed, token, kept.owner)

    async def put_denied_dir(self, subject: Subject, closed: OwnedDir) -> DeniedPut:
        """A put into *closed*, which *subject* may not write; then again once it is 777."""
        token = fresh_token()
        source = self.source(f"{fresh_token()}.bin", token)
        before = await place_state(self.setup, self.resolved, closed.path)
        got = await self.put(subject, source, closed.path)
        after = await place_state(self.setup, self.resolved, closed.path)
        dest, owner = closed.path / source.name, subject.account
        if not refused_unchanged(got, before, after):
            return DeniedPut(got, source, dest, before, after, got, None, token, owner)
        await opened_up(self.setup, self.resolved, closed, OPEN_DIR_MODE)
        again = await self.put(subject, source, closed.path)
        landed = await file_state(self.setup, self.resolved, dest)
        return DeniedPut(got, source, dest, before, after, again, landed, token, owner)

    async def get_denied(self, subject: Subject, withheld: OwnedFile) -> DeniedGet:
        """A get of *withheld*, which *subject* may not read; then again once it is 644."""
        present = await file_state(self.setup, self.resolved, withheld.path)
        dest = self.dest()
        got = await self.get(subject, withheld.path, dest)
        left = local_entries(dest)
        await opened_up(self.setup, self.resolved, withheld, READABLE)
        again = await self.get(subject, withheld.path, dest)
        local = dest / withheld.path.name
        return DeniedGet(got, withheld.path, present, left, again, local, withheld.token)

    async def refused(self, subject: Subject) -> Refused:
        """A put and a get as a subject otto refuses, the put into a disposable directory."""
        async with (
            owned_dir(
                self.setup, self.resolved, self.scratch, owner=subject.account, mode=OWN_DIR_MODE
            ) as box,
            owned_file(self.setup, self.resolved, box.path, owner=subject.account) as mine,
        ):
            put = await self.put(subject, self.source(f"{fresh_token()}.bin", "x"), box.path)
            landed = await entries(self.setup, self.resolved, box.path)
            dest = self.dest()
            get = await self.get(subject, mine.path, dest)
        landed = None if landed is None else [name for name in landed if name != mine.path.name]
        return Refused(put, landed, get, local_entries(dest))


# --------------------------------------------------------------------------
# The item
# --------------------------------------------------------------------------


async def ask(asker: Asker, subject: Subject, part: "Callable[[str], Any]") -> None:
    """Every part of *subject*."""
    label, what = asker.label, f"as {subject.prefix}"
    if subject.refusal is not None:
        refused = await asker.refused(subject)
        with part(f"{subject.prefix}/{PUT}/refused"):
            judge_put_refused(refused, subject.refusal, label, what)
        with part(f"{subject.prefix}/{GET}/refused"):
            judge_get_refused(refused, subject.refusal, label, what)
        return
    put_case, get_case = (
        ("reached", "reached") if subject.account == ROOT_LOGIN else ("lands", "fetched")
    )
    landed = await asker.landed(subject)
    with part(f"{subject.prefix}/{PUT}/{put_case}"):
        judge_landed(landed, subject.account, label, f"put {what}")
    fetched = await asker.fetched(subject)
    with part(f"{subject.prefix}/{GET}/{get_case}"):
        judge_fetched(fetched, label, f"get {what}")
    if not asks_denials(subject):
        return
    async with denied_by(asker.setup, asker.resolved, asker.scratch, subject.denier) as given:
        kept = await asker.onto(subject, given.shared)
        with part(f"{subject.prefix}/{PUT}/keeps-owner"):
            judge_landed(kept, subject.denier, label, f"put onto a 666 file {what}", SHARED_MODE)
        denied_file = await asker.put_denied_file(subject, given.kept)
        with part(f"{subject.prefix}/{PUT}/denied-file"):
            judge_put_denied(denied_file, subject.diagnosis, label, f"put onto a 644 file {what}")
        denied_dir = await asker.put_denied_dir(subject, given.closed)
        with part(f"{subject.prefix}/{PUT}/denied-dir"):
            judge_put_denied(denied_dir, subject.diagnosis, label, f"put into a 755 dir {what}")
        denied_get = await asker.get_denied(subject, given.withheld)
        with part(f"{subject.prefix}/{GET}/denied"):
            judge_get_denied(denied_get, subject.diagnosis, label, f"get {what}")


@contextlib.asynccontextmanager
async def access_places(
    asker: Asker, subject: Subject
) -> AsyncIterator["tuple[OwnedFile, OwnedFile]"]:
    """The access account's two files, another account's 666 and 644 ones, in a directory
    only the login may write: THE ONE PLACEMENT the item and its control ask them in."""
    setup, resolved = asker.setup, asker.resolved
    login, other = subject.account, subject.denier
    async with (
        owned_dir(setup, resolved, asker.scratch, owner=login, mode=OWN_DIR_MODE) as own,
        owned_file(setup, resolved, own.path, owner=other, mode=SHARED_MODE) as shared,
        owned_file(setup, resolved, own.path, owner=other, mode=KEPT_MODE) as kept,
    ):
        yield shared, kept


async def ask_access_account(asker: Asker, part: "Callable[[str], Any]") -> None:
    """``login/put/keeps-owner`` and ``login/put/denied-file``, in the login's directory."""
    subject = access_subject(asker.resolved)
    other, label = subject.denier, asker.label
    async with access_places(asker, subject) as (shared, kept):
        landed = await asker.onto(subject, shared)
        with part(f"login/{PUT}/keeps-owner"):
            judge_landed(
                landed, other, label, f"the login's put onto {other}'s 666 file", SHARED_MODE
            )
        denied = await asker.put_denied_file(subject, kept)
        with part(f"login/{PUT}/denied-file"):
            judge_put_denied(
                denied, subject.diagnosis, label, f"the login's put onto {other}'s 644 file"
            )


@pytest.mark.observable(
    "over `{cell.transfer}`, for each user the cell reaches by name and for root where the "
    "login may elevate: put(user=) lands a file owned by that user, byte for byte, in a "
    "directory only they may write; a put by a user other than root onto a file another "
    "account owns and the user may write keeps its owner and mode; a put into a directory "
    "or onto a file the user may not write fails for permission, changes nothing, and "
    "lands once the place is opened up; "
    "get(user=) fetches a file only that user may read, byte for byte, and is refused a file "
    "another account owns, writing nothing locally, until it is opened up. Root reaches a "
    "directory and a file only root may. The login's own put onto another account's file "
    "keeps its owner where the login may write it and fails where it may not; on a console, "
    "an account otto would authenticate is refused; on the proxied leg, a put and a get "
    "naming no user are the leg's login's"
)
async def test_a_transfer_runs_as_the_user_it_names(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path
) -> None:
    """Each subject's put and get, and only theirs; a part each."""
    resolved = resolved_cell
    parts = Parts(cell_label(resolved))
    asked: "list[str]" = []

    def part(name: str):
        asked.append(name)
        return parts.part(name)

    work = transfer_work
    async with resolved.open_host() as host, setup_host(host, resolved) as setup:
        asker = Asker(host, resolved, setup, remote_scratch, work)
        for subject in subjects(resolved):
            await ask(asker, subject, part)
        await ask_access_account(asker, part)
    leg = leg_subject(resolved)
    if leg is not None:
        await _ask_leg(resolved, leg, remote_scratch, work, part)
    # Judged as a set: the order follows the files placed, the table the subjects.
    assert sorted(asked) == sorted(part_names(resolved)), f"{cell_label(resolved)}: asked {asked}"
    parts.finish()


async def _ask_leg(
    resolved: ResolvedCell,
    subject: Subject,
    scratch: Path,
    work: Path,
    part: "Callable[[str], Any]",
) -> None:
    """The proxied leg's login, naming no user, through the leg's own host; its files placed
    through the base cell's login, proved to be the one the leg declares."""
    leg = resolved.proxied
    assert leg is not None
    async with leg.open_host() as host, setup_host(host, leg) as setup:
        measured = await measured_login(setup, leg)
        assert measured == subject.denier, (
            f"{cell_label(leg)}: the setup road answers {measured!r}, not {subject.denier!r}"
        )
        await ask(Asker(host, leg, setup, scratch, work), subject, part)


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


def control_subjects(resolved: ResolvedCell) -> "list[Subject]":
    """One subject of each kind the item asks: refused outright, root, a user otto signs in
    as, a user reached by elevation (two routes with their own denial messages), and the
    access account."""
    kinds: "dict[str, Subject]" = {}
    for subject in [*subjects(resolved), access_subject(resolved)]:
        if subject.refusal is not None:
            kind = "refused"
        elif subject.account == ROOT_LOGIN:
            kind = "root"
        elif subject.user is None:
            kind = "login"
        else:
            kind = "elevated" if subject.elevated else "signed-in"
        kinds.setdefault(kind, subject)
    return list(kinds.values())


@pytest.mark.positive_control("identity-transfer")
async def test_control_a_wrong_owner_wrong_bytes_or_a_false_denial_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path
) -> None:
    """Each judge the item uses passes the cell's own answer and refuses a wrong one, for one
    subject of each kind the item asks (:func:`control_subjects`).

    A subject that lands and fetches: the judges pass it, and refuse the file
    offered with another owner, with one byte changed, and a fetch offered as
    another token. A subject asked denials: the denial judges pass its denied
    put and get, and refuse a put into a directory that was never there and a
    get of a file that was never there (a denial that is really a missing
    file), a refused get that left a file locally, a successful get and a
    landed put offered as denials, a failed put that left an entry, a failure
    whose repeat also failed (a wrong path, a transport error), and, where the
    carrier diagnoses a denial, the diagnostic naming another path and a
    transport error's words; a 666 file that came back 644 fails keeps-owner.
    A subject otto refuses: the refusal judge passes the refusal and refuses a
    success and the refusal naming another account. No product is patched.
    """
    resolved = resolved_cell
    label = cell_label(resolved)
    wrong: "dict[str, Callable[[], None]]" = {}
    work = transfer_work
    async with resolved.open_host() as host, setup_host(host, resolved) as setup:
        asker = Asker(host, resolved, setup, remote_scratch, work)
        for subject in control_subjects(resolved):
            if subject.refusal is not None:
                wrong |= await _control_refused(asker, subject)
            elif subject.user is None:
                wrong |= await _control_access(asker, subject)
            else:
                wrong |= await _control_lands(asker, subject)
                if asks_denials(subject):
                    wrong |= await _control_denials(asker, subject)
    passed = await passing_directions(wrong)
    assert not passed, f"{label}: the judges passed {passed}"


async def _control_refused(asker: Asker, subject: Subject) -> "dict[str, Callable[[], None]]":
    label, refusal = asker.label, subject.refusal
    assert refusal is not None
    refused = await asker.refused(subject)
    judge_put_refused(refused, refusal, label, "the honest refusal")
    judge_get_refused(refused, refusal, label, "the honest refusal")
    success = dataclasses.replace(refused, put=Result(status=Status.Success))
    error = refused.put
    assert isinstance(error, BaseException)
    other = dataclasses.replace(
        refused, put=type(error)(naming_another(str(error), refusal.account))
    )
    got_ok = dataclasses.replace(refused, get=Result(status=Status.Success))
    landed = dataclasses.replace(refused, landed=["x"])
    left = dataclasses.replace(refused, left=["x"])
    return {
        f"a success offered as the refusal of {subject.prefix}": lambda: judge_put_refused(
            success, refusal, label, "c"
        ),
        f"a get success offered as the refusal of {subject.prefix}": lambda: judge_get_refused(
            got_ok, refusal, label, "c"
        ),
        f"the refused put of {subject.prefix} that left a file": lambda: judge_put_refused(
            landed, refusal, label, "c"
        ),
        f"the refused get of {subject.prefix} that left a file": lambda: judge_get_refused(
            left, refusal, label, "c"
        ),
        f"the refusal of {subject.prefix} naming another account": lambda: judge_put_refused(
            other, refusal, label, "c"
        ),
    }


async def _control_lands(asker: Asker, subject: Subject) -> "dict[str, Callable[[], None]]":
    label = asker.label
    landed = await asker.landed(subject)
    judge_landed(landed, subject.account, label, "the honest put")
    fetched = await asker.fetched(subject)
    judge_fetched(fetched, label, "the honest get")
    state = landed.state
    assert state is not None
    other_owner = dataclasses.replace(
        landed, state=dataclasses.replace(state, owner=subject.denier)
    )
    flipped = f"{state.content[:-1]}{chr(ord(state.content[-1]) ^ 1)}"
    changed = dataclasses.replace(landed, state=dataclasses.replace(state, content=flipped))
    another = dataclasses.replace(fetched, token=fresh_token())
    p = subject.prefix
    return {
        f"{p}'s landed file with another owner": lambda: judge_landed(
            other_owner, subject.account, label, "c"
        ),
        f"{p}'s landed file with one byte changed": lambda: judge_landed(
            changed, subject.account, label, "c"
        ),
        f"{p}'s fetched file offered as another": lambda: judge_fetched(another, label, "c"),
    }


def _failed(source: Path, msg: str) -> Result:
    """A failed transfer of *source* saying *msg*, as a carrier reports one."""
    return Result(
        status=Status.Error, msg=msg, value={source: Result(status=Status.Error, msg=msg)}
    )


def _wrong_denials(
    put: DeniedPut, diagnosed: Diagnosis, label: str, prefix: str
) -> "dict[str, Callable[[], None]]":
    """A denied put's wrong look-alikes: a failure its repeat shares, a transport error, and,
    where the route names the remote path, a diagnostic naming another one.

    Where the route's message is judged, the transport error's repeat stays the honest one,
    so the words alone must refuse it."""
    shared = dataclasses.replace(put, again=put.got, landed=None)
    names_dest = diagnosed.put_path or diagnosed.put_shape is not None
    worded = names_dest or diagnosed.permission
    transport = dataclasses.replace(put, got=_failed(put.source, f"{put.source}: Connection lost"))
    if not worded:
        transport = dataclasses.replace(transport, again=_failed(put.source, "x"))
    offers = {
        f"{prefix}'s failure whose repeat also failed": lambda: judge_put_denied(
            shared, diagnosed, label, "c"
        ),
        f"{prefix}'s transport error offered as a denial": lambda: judge_put_denied(
            transport, diagnosed, label, "c"
        ),
    }
    if names_dest:
        elsewhere = put.dest.with_name(f"{fresh_token()}.bin")
        entry = put.got.value[put.source] if isinstance(put.got, Result) else None
        said = entry.msg if isinstance(entry, Result) else ""
        text = said.replace(str(put.dest), str(elsewhere))
        wrong_path = dataclasses.replace(put, got=_failed(put.source, text))
        offers[f"{prefix}'s denial naming another path"] = lambda: judge_put_denied(
            wrong_path, diagnosed, label, "c"
        )
    return offers


async def _control_denials(asker: Asker, subject: Subject) -> "dict[str, Callable[[], None]]":
    label, setup, resolved, p = asker.label, asker.setup, asker.resolved, subject.prefix
    diagnosed = subject.diagnosis
    async with denied_by(setup, resolved, asker.scratch, subject.denier) as given:
        kept = await asker.onto(subject, given.shared)
        denied_file = await asker.put_denied_file(subject, given.kept)
        denied_dir = await asker.put_denied_dir(subject, given.closed)
        denied_get = await asker.get_denied(subject, given.withheld)
    judge_landed(kept, subject.denier, label, "the honest keeps-owner", SHARED_MODE)
    judge_put_denied(denied_file, diagnosed, label, "the honest denied put onto a file")
    judge_put_denied(denied_dir, diagnosed, label, "the honest denied put into a directory")
    judge_get_denied(denied_get, diagnosed, label, "the honest denied get")
    async with owned_dir(
        setup, resolved, asker.scratch, owner=subject.account, mode=OWN_DIR_MODE
    ) as box:
        never = box.path / f"{fresh_token()}.d"
        absent = await place_state(setup, resolved, never)
        token = fresh_token()
        source = asker.source(f"{fresh_token()}.bin", token)
        missing = await asker.put(subject, source, never)
        ghost = box.path / f"{fresh_token()}.secret"
        nothing = await file_state(setup, resolved, ghost)
        dest = asker.dest()
        unfound = await asker.get(subject, ghost, dest)
        unfound_left = local_entries(dest)
    never_put = DeniedPut(
        missing, source, never / source.name, absent, absent, missing, None, token, subject.account
    )
    never_get = DeniedGet(unfound, ghost, nothing, unfound_left, unfound, dest / ghost.name, "")
    assert kept.state is not None
    narrowed = dataclasses.replace(kept, state=dataclasses.replace(kept.state, mode=KEPT_MODE))
    after = denied_dir.after
    assert after is not None
    grown = dataclasses.replace(
        denied_dir, after=dataclasses.replace(after, entries=(*after.entries, ("stray", None)))
    )
    left = dataclasses.replace(denied_get, left=[given.withheld.path.name])
    got_ok = dataclasses.replace(denied_get, got=denied_get.again)
    put_ok = dataclasses.replace(denied_dir, got=denied_dir.again)
    return {
        f"{p}'s 666 file that came back 644": lambda: judge_landed(
            narrowed, subject.denier, label, "c", SHARED_MODE
        ),
        f"{p}'s put into a directory that was never there": lambda: judge_put_denied(
            never_put, diagnosed, label, "c"
        ),
        f"{p}'s get of a file that was never there": lambda: judge_get_denied(
            never_get, diagnosed, label, "c"
        ),
        f"{p}'s refused get that left a file locally": lambda: judge_get_denied(
            left, diagnosed, label, "c"
        ),
        f"{p}'s successful get offered as a denial": lambda: judge_get_denied(
            got_ok, diagnosed, label, "c"
        ),
        f"{p}'s landed put offered as a denial": lambda: judge_put_denied(
            put_ok, diagnosed, label, "c"
        ),
        f"{p}'s failed put that left an entry": lambda: judge_put_denied(
            grown, diagnosed, label, "c"
        ),
        **_wrong_denials(denied_dir, diagnosed, label, p),
    }


async def _control_access(asker: Asker, subject: Subject) -> "dict[str, Callable[[], None]]":
    label, other = asker.label, subject.denier
    async with access_places(asker, subject) as (shared, kept):
        landed = await asker.onto(subject, shared)
        denied = await asker.put_denied_file(subject, kept)
    judge_landed(landed, other, label, "the login's honest keeps-owner", SHARED_MODE)
    judge_put_denied(denied, subject.diagnosis, label, "the login's honest denied put")
    assert landed.state is not None
    owned = dataclasses.replace(
        landed, state=dataclasses.replace(landed.state, owner=subject.account)
    )
    return {
        "the login's put onto another's file, offered owned by the login": lambda: judge_landed(
            owned, other, label, "c", SHARED_MODE
        ),
        **_wrong_denials(denied, subject.diagnosis, label, "the login"),
    }
