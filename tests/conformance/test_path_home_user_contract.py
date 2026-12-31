"""A relative remote path is taken from the home of the user the transfer is for.

``test_path_home_contract.py`` judges a call naming no user whose login is the account the
host was connected to as, and whose transfer signs in as it too: there is one home it could
be. Here there are two. With ``user=U`` a ``put`` by
``Path()`` lands in U's home, owned by U, byte for byte, and nowhere else, and a ``get`` by
a bare name reads U's home, though a file of that name with other bytes is in the login's.
Inside ``as_user(U)`` the same is owed. On a leg, naming no user, it is owed to the leg's
login, the user its terminal is, though the host was connected to as another account, or
the transfer signs in as another; a get's other file is in that account's home. Each leg is
an item of its own beside the cell's, and an item asks of each :class:`Named` two parts
(:class:`~tests.conformance._parts.Parts`):

- ``<user>/put``, ``<user>/get``: with ``user=``, each user the login can reach
  (:attr:`~tests.conformance._resolved.ResolvedCell.targets`), root by elevation included;
- ``as-user/<user>/put``, ``as-user/<user>/get``: inside ``as_user()``, naming no user, each
  user with a login of their own. On a console that serves one client a transfer inside
  their block is refused as one naming them is
  (:func:`~tests.conformance._identity.owed_console_refusal`): that is a row of its own
  (``test_path_home_user_console_contract.py``, by the functions here), whose parts are
  ``as-user/<user>/put/refused`` and ``as-user/<user>/get/refused``: the call raises that
  refusal, and nothing is placed or fetched;
- ``<leg>/login/put``, ``<leg>/login/get``: on a leg (``proxied``,
  ``chained``, ``own-credential``), through the leg's own host, naming no user;
- ``<leg>/login/put-tilde``, ``<leg>/login/get-tilde``: the same with the home spelled
  ``~``, a put by ``~`` and a get of ``~/<name>``: the home meant is the leg's login's, and a
  ``~`` that no shell expanded names no home at all;
- ``left-clean``: nothing is left at the name of any transfer that was made, in any place
  the item searches.

THE PLACES SEARCHED (:meth:`Sender.search`) are the ones a wrong road could leave a file in:
directly in the home of every account the cell declares, asked here or not, in the scratch
directory and in ``/``, where a login whose home is missing starts; in a directory named ``~``
in each of those, where an unexpanded one leads; and at any depth below
``/tmp``, where an elevated transfer stages its files. Anything there counts: a file, a
directory, a symbolic link, one that leads nowhere too. "Nowhere else" and ``left-clean``
say this much and no more: a file under another name, or in another place, is not looked for.
After a put the one thing found must be the owed file. After a get, whatever it answered,
what is found must be the files the item placed for it, unchanged.

A USER WHOSE HOME DOES NOT EXIST, reached through a login proxy (the bed's ``mysql``), is
judged by what otto does today, MEASURED AND NOT RULED ON: with ``user=`` the put and the
get fail, each with its measured message naming the home (:data:`NO_HOME_PUT`,
:data:`NO_HOME_GET`), and nothing is left on the host or locally. Whether the home exists
is read on the host, so on a host where it does the user is owed it like any other. A user
reached another way whose home does not exist was measured nowhere, and fails the item as
itself.

Not asked here:

- ``user=`` over a transfer that signs in for itself (``ftp``): otto refuses it for every
  user, which the identity contract for transfers already counts
  (``test_identity_transfer_contract.py``). Inside ``as_user()`` it is asked;
- ``user=`` on a console for an account otto signs in as: refused by design, as the same
  contract judges. Inside ``as_user()`` the refusal is the console row's;
- ``as_user()`` for a user reached through a proxy, whose home does not exist: each
  transfer does something else with it today;
- ``as_user()`` for root, which cannot be entered where the lab entry declares no password
  for root (``test_identity_command_contract.py`` judges the refusal);
- a user named on a leg: the identity contract for transfers asks whose the file is there;
- ``~`` for a user named with ``user=`` or by ``as_user()``: ``test_path_home_contract.py``
  asks it naming no user, on a login that is the account connected as;
- a login the lab declares and the server refuses, though the home of each is read and searched.

KNOWN BREAKS, each the wrong account's home for the right one's. Over a transfer that opens
a connection of its own (``scp``, ``sftp``, ``ftp``) a call inside ``as_user()`` runs as the
login, in the login's home (on a console too, where it owes the refusal), and one naming no
user on a proxied or chained leg as the account the leg connected as, in that account's. On
the own-credential leg it runs as the account the transfer signs in as, in that one's.
Each is absorbed only in that shape (:func:`in_other_home`, :func:`from_other_home`, of the
account :attr:`Named.instead`): the transfer answered success, the file is in that account's
home alone, that account's, byte for byte, or that account's bytes came back. A path under
``~`` breaks on a leg in the same way where the transfer expands it, and else, sent as written,
as a path that is not there: the call fails saying so (:func:`sent_unexpanded`), and nothing is
placed or fetched. Any other failure of those parts fails them under another name.

The host must have no ``default_dest_dir`` (unset, or ``.``, the home itself): with one, a
relative destination is owed under it, so the item refuses to start.

Homes are read once per item, a cell's login's as its shell names it and every other, a
leg's login's too, from the account database; a leg is the same host, so its accounts are the
cell's. Every
fixture step runs through the setup road of the cell or the leg
(``tests/conformance/_owned_files.py``), outside ``as_user()`` and outside every part; no
fixture call passes ``user=``.

WHAT THE ITEM REMOVES IS ITS OWN. Every name carries the worker and a token unique to the
test, and the item starts only where nothing is at any of them. The sweep at the end removes
what is at a name only once the transfer of that name was made (:attr:`Sender.armed`), and
never at the path of a file placed for a get: what placed it removes whatever the get left
there, once the host was searched, so a get that takes the file away or puts something in
its place fails its own part. A put by ``~`` can also leave its bytes in a file named ``~``,
which carries no token in its name, so an item that asks one refuses to start where anything
is at that name already, in any directory an unexpanded ``~`` could lead from
(:meth:`Sender.refuse_tildes`): such a put would write over it. That is asked again right
before each such put, and what is there right after it is taken for the put's, whatever it
holds, even nothing: it fails the part and is swept. TAKEN FOR, not proved: the homes are the
host's, and every cell on it shares them, run at once by other workers. Something another
cell leaves named ``~`` between the two looks fails this item's part, and the sweep removes
it; nothing serializes the cells against that. A directory named ``~`` goes only once it is empty,
and one that is not fails ``left-clean``.

The domain is the bed's unix cells of the path domain with a user to name
(:func:`applicable_cell`). Bed venue only (``tests/conformance/_venue.py``,
``BED_ONLY_MODULES``): a hermetic cell's users are stand-ins with no home of their own,
which is why this is not in ``test_path_home_contract.py``, whose items run in both venues.
"""

import contextlib
import dataclasses
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path, PurePath, PurePosixPath

import pytest

from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from tests.conformance._entry import (
    CHAINED,
    OWN_CREDENTIAL,
    PROXIED,
    UNIX,
    closed_beside,
    is_leg,
)
from tests.conformance._file_results import Got, failed_saying, only_failed_saying, shape_pattern
from tests.conformance._halves import fresh_dir, login_home
from tests.conformance._identity import (
    WRONG_ACCOUNT_SAID,
    block_prefix,
    broken_road,
    judge_transfer_refused,
    login_prefix,
    on_the_logins,
    opened_leg,
    owed_console_refusal,
    passing_directions,
    prove_accounts,
    refused_on_console,
    root_target,
    wrong_account_issue,
)
from tests.conformance._known_failure import (
    AS_USER_HOME_ISSUE,
    AS_USER_HOME_TRANSFERS,
    TILDE_ISSUE,
    KnownFailure,
)
from tests.conformance._options import (
    AS_USER_ROAD,
    USER_ROAD,
    Refusal,
    as_user_targets,
    fresh_token,
    named_targets,
    naming_another,
    proves_files,
)
from tests.conformance._owned_files import (
    DIR_KIND,
    FILE_KIND,
    READABLE,
    FileState,
    FoundName,
    OwnedFile,
    OwnedFileError,
    file_bytes,
    file_state,
    found_names,
    holds_exactly,
    left_as_placed,
    owned_file,
    present,
    remove_empty_dir,
    remove_found,
    setup_host,
)
from tests.conformance._parts import Parts, parts_failed
from tests.conformance._path_domain import (
    in_path_domain,
    path_applies,
    path_draw,
    path_name,
    run_token,
)
from tests.conformance._resolved import ELEVATION, OWN_LOGIN, PROXY, ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._transfer import signs_in_for_itself
from tests.conformance._transferred import (
    done_result,
    failed_result,
    judge_transferred,
    local_files,
    moved_exactly,
    nc_listener_ended,
    not_transferred,
    succeeded,
    token_source,
    transfer_for,
    transfer_text,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

_LOG = logging.getLogger(__name__)


TILDE = Path("~")
"""The home, as a person spells it."""

LOGIN_ROAD = "login"
"""The road of a call naming no user, on a leg: it is for the leg's login."""


@dataclasses.dataclass(frozen=True)
class Named:
    """A user a transfer is for, and how the call says so."""

    user: str
    """The account's name."""

    road: str
    """:data:`~tests.conformance._options.USER_ROAD`,
    :data:`~tests.conformance._options.AS_USER_ROAD` or :data:`LOGIN_ROAD`."""

    reached_by: str
    """How the login reaches it (:attr:`~tests.conformance._resolved.Target.reached_by`); by
    :data:`LOGIN_ROAD`, the leg whose login it is
    (:attr:`~tests.conformance._resolved.ResolvedCell.leg`)."""

    instead: str
    """The account whose home a wrong road would take the path from, and as whom it would move
    the file: the cell's login, and on a leg the account the connection or the transfer signed
    in as (:func:`~tests.conformance._identity.broken_road`)."""

    prefix: str
    """Before each of its part names."""

    refusal: "Refusal | None" = None
    """otto's refusal, where the call owes one and no file."""

    tilde: bool = False
    """Whether the paths spell the home ``~`` (:data:`TILDE`) and are not relative to it."""

    @property
    def spelled(self) -> str:
        """How a failure message says the path."""
        return "by a path under ~" if self.tilde else "by a relative path"


def asked(resolved: ResolvedCell) -> "list[Named]":
    """Who is asked on *resolved*, in order: THE ONE LIST the item, its parts and its known
    failure read. On a leg its login, by a relative path and then by ``~``; else the users the
    identity contract for transfers names, but for a block a console refuses
    (:func:`console_refused`)."""
    login = resolved.login
    assert login is not None
    if is_leg(resolved):
        if resolved.setup_login is None:
            return []
        leg = resolved.leg or ""
        named = Named(login, LOGIN_ROAD, leg, broken_road(resolved), login_prefix(resolved))
        return [named, dataclasses.replace(named, tilde=True)]
    targets = [target for target in named_targets(resolved) if proves_files(resolved, target)]
    root = root_target(resolved)
    by_user = [] if signs_in_for_itself(resolved.cell.transfer) else [*targets, root]
    return [
        *(
            Named(target.user, USER_ROAD, target.reached_by, login, target.user)
            for target in by_user
            if target is not None and not refused_on_console(resolved, target)
        ),
        *(one for one in _in_blocks(resolved) if one.refusal is None),
    ]


def _in_blocks(resolved: ResolvedCell) -> "list[Named]":
    """Each user with a login of their own, inside ``as_user()`` on *resolved*, with the refusal
    the call owes, if any."""
    assert resolved.login is not None
    return [
        Named(
            target.user,
            AS_USER_ROAD,
            target.reached_by,
            resolved.login,
            block_prefix(target.user),
            owed_console_refusal(resolved, target),
        )
        for target in as_user_targets(resolved)
    ]


def console_refused(resolved: ResolvedCell) -> "list[Named]":
    """Each user inside whose ``as_user()`` block *resolved*'s console owes a refusal."""
    return [one for one in _in_blocks(resolved) if one.refusal is not None]


def _blocks_refused(resolved: ResolvedCell) -> "list[Named]":
    """:func:`console_refused` on a cell, and none on a leg, which no block is asked on."""
    return [] if is_leg(resolved) else console_refused(resolved)


def _has_homes(resolved: ResolvedCell) -> bool:
    """A unix host with somewhere to put a file (:func:`path_applies`), whose accounts are
    real."""
    return (
        path_applies(resolved)
        and resolved.family == UNIX
        and resolved.login is not None
        and proves_files(resolved)
    )


def applies(resolved: ResolvedCell) -> bool:
    """A unix host with somewhere to put a file and real accounts (:func:`_has_homes`), with a
    user to name, or on a leg."""
    return _has_homes(resolved) and bool(asked(resolved))


drawn = path_draw
"""The cells the draw keeps of a space, of those :func:`applies` takes."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A unix host in the path domain (:func:`in_path_domain`) with a user to name, or on a
    leg."""
    return in_path_domain(resolved) and applies(resolved)


def owes_a_block_refusal(resolved: ResolvedCell) -> bool:
    """A unix host reached as its own login (``is_leg``), with real accounts, whose console owes
    a user of ``as_user()`` a refusal (:func:`console_refused`)."""
    return _has_homes(resolved) and not is_leg(resolved) and bool(console_refused(resolved))


def refused_in_a_block(resolved: ResolvedCell) -> bool:
    """A unix host in the path domain (:func:`in_path_domain`) whose console owes a user of
    ``as_user()`` a refusal (:func:`owes_a_block_refusal`)."""
    return in_path_domain(resolved) and owes_a_block_refusal(resolved)


_ITEM = "test_a_relative_path_is_taken_from_the_named_user_s_home"


def known_block_failure(resolved: ResolvedCell, users: "Sequence[Named]") -> "KnownFailure | None":
    """The known break of a transfer inside ``as_user()`` over *resolved*'s backend: the parts of
    those of *users*, whom the item asks, that are asked in a block; ``None`` where none is."""
    transfer = resolved.cell.transfer
    parts = [part for one in users if one.road == AS_USER_ROAD for part in subject_parts(one)]
    if not parts or transfer not in AS_USER_HOME_TRANSFERS:
        return None
    return KnownFailure(
        reason=(
            f"inside as_user(), {transfer} takes a relative remote path from the login's home, "
            f"and moves the file as the login (#{AS_USER_HOME_ISSUE})"
        ),
        raises=parts_failed(*parts),
    )


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return part_names(asked(resolved))


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The known breaks of *test_name* on *resolved*: on a cell that of its transfer backend
    (:func:`known_block_failure`); on a leg, as one failure of the union of the parts each
    fails, that of a transfer that runs as another account than the login
    (:func:`~tests.conformance._identity.wrong_account_issue`), and the parts by ``~`` its
    transfer sends as written (:data:`UNEXPANDED`)."""
    if test_name != _ITEM or not applies(resolved):
        return None
    if not is_leg(resolved):
        return known_block_failure(resolved, asked(resolved))
    transfer, on = resolved.cell.transfer, on_the_logins([resolved])
    verbs = [verb for verb in ("put", "get") if (transfer, verb) in UNEXPANDED]
    by_tilde = [
        f"{one.prefix}/{verb}-tilde" for one in asked(resolved) if one.tilde for verb in verbs
    ]
    said: "list[str]" = []
    failing: "list[str]" = []
    issue = wrong_account_issue(resolved)
    if issue is not None:
        said.append(
            f"{on}, {transfer} naming no user takes a relative "
            f"remote path from the home of {WRONG_ACCOUNT_SAID[issue]}, and moves the file as "
            f"that account (#{issue})"
        )
        every = [part for named in asked(resolved) for part in subject_parts(named)]
        failing += [part for part in every if part not in by_tilde]
    if by_tilde:
        said.append(
            f"{on}, {transfer}'s {' and '.join(verbs)} by a path "
            f"under ~ sends the ~ as written, and fails (#{TILDE_ISSUE})"
        )
        failing += by_tilde
    if not failing:
        return None
    return KnownFailure(reason="; ".join(said), raises=parts_failed(*failing))


UNEXPANDED: "dict[tuple[str, str], str]" = {
    ("scp", "put"): r"^{source}: scp: {path}: No such file or directory\Z",
    ("sftp", "put"): r"^{source}: No such file\Z",
    ("sftp", "get"): r"^{path}: No such file\Z",
    ("nc", "put"): (
        "^" + nc_listener_ended("1", r"\S+ port \d+") + r" \(two attempts were made\)\Z"
    ),
    ("nc", "get"): (
        r"^nc get of {path}: could not stat the remote file \(stat -L -c '%s %F' answered "
        r"rc=1\); a size is required to bound the transfer\Z"
    ),
}
"""The whole of what a file's entry says where its transfer sent the ``~`` of a path as
written and nothing expanded it, by transfer and verb, as measured on the bed's legs. A
transfer and verb not here expand it, in the home of the account they run as: scp's get, and
ftp's put and get."""

UNEXPANDED_SAID: "dict[tuple[str, str], str]" = {
    ("scp", "put"): "{source}: scp: {path}: No such file or directory",
    ("sftp", "put"): "{source}: No such file",
    ("sftp", "get"): "{path}: No such file",
    ("nc", "put"): (
        "nc put to {path}: the listener on test2 port 10443 ended before the transfer started: "
        "the listener command exited with status 1 (two attempts were made)"
    ),
    ("nc", "get"): (
        "nc get of {path}: could not stat the remote file (stat -L -c '%s %F' answered rc=1); "
        "a size is required to bound the transfer"
    ),
}
"""What each of :data:`UNEXPANDED` said on the bed, as measured: what the control makes a known
break of."""


def sent_unexpanded(got: Got, transfer: str, verb: str, key: Path, name: str) -> bool:
    """Whether *got* failed because *transfer* sent the ``~`` as written (:data:`UNEXPANDED`):
    its entry for *key* says so of *name* under ``~``, it has no other, and the whole result
    says nothing else (:func:`~tests.conformance._file_results.only_failed_saying`)."""
    said = shape_pattern(UNEXPANDED[transfer, verb], TILDE / name, key)
    return only_failed_saying(got, {key: said})


def subject_parts(named: Named) -> "list[str]":
    """The parts one user is asked."""
    owed = "-tilde" if named.tilde else "" if named.refusal is None else "/refused"
    return [f"{named.prefix}/put{owed}", f"{named.prefix}/get{owed}"]


def part_names(users: "Sequence[Named]") -> "list[str]":
    """Every part an item asks of *users*."""
    return [*(name for named in users for name in subject_parts(named)), "left-clean"]


def names_for(worker_id: str, token: str, index: int) -> "tuple[str, str]":
    """The put's name and the get's, for the user at *index* of :func:`asked`."""
    return path_name(worker_id, token, f"p{index}"), path_name(worker_id, token, f"g{index}")


# --------------------------------------------------------------------------
# The evidence each case gathers, which the item and its control both judge
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Homes:
    """The home of the login and of every other account the cell declares, asked or not."""

    login: str
    of: "dict[str, PurePath]"
    missing: "frozenset[str]"
    """The accounts whose home does not exist."""


async def read_homes(setup: BaseHost, resolved: ResolvedCell) -> Homes:
    """The homes of the login and of every account *resolved* declares, and which do not exist.

    Raises:
        OwnedFileError: an account asked, or one a wrong road would take a path from, is
            none *resolved* declares, so its home is not known; or the login's home does not
            exist, or that of an account a wrong road would take a path from, or that of a
            user asked who is not reached through a proxy, whose result alone is measured;
            or an account declared as a login the server refuses is not on the host
            (:func:`~tests.conformance._identity.prove_accounts`).
    """
    label, login = cell_label(resolved), resolved.login
    assert login is not None
    await prove_accounts(setup, resolved)
    leg = is_leg(resolved)
    # A leg's setup road is another account's shell, so its login's home is the database's.
    of = {login: await login_home(setup, resolved, label=label, user=login if leg else None)}
    others = [target.user for target in resolved.targets]
    if leg:
        # Not every leg reaches root, whose home the cell's own items search.
        others += [resolved.setup_login or login, ROOT_LOGIN]
    for user in dict.fromkeys(others):
        if user not in of:
            of[user] = await login_home(setup, resolved, label=label, user=user)
    missing = {user for user, home in of.items() if not await present(setup, resolved, home)}
    if login in missing:
        raise OwnedFileError(f"{label}: the login's home {of[login]} does not exist")
    for named in [*asked(resolved), *_blocks_refused(resolved)]:
        unread = [account for account in (named.user, named.instead) if account not in of]
        if unread:
            raise OwnedFileError(
                f"{label}: {named.prefix} is about {unread}, whose home was not read: the cell "
                f"declares {sorted(of)}"
            )
        if named.instead in missing:
            raise OwnedFileError(
                f"{label}: {named.instead!r}'s home {of[named.instead]} does not exist, so no "
                f"file there tells a wrong road of {named.prefix}"
            )
        if named.user in missing and named.reached_by != PROXY:
            raise OwnedFileError(
                f"{label}: {named.user!r}'s home {of[named.user]} does not exist, and no result "
                f"is measured for a user reached by {named.reached_by} without one"
            )
    return Homes(login, of, frozenset(missing))


def refuse_default_dest_dir(host: BaseHost, label: str) -> None:
    """A relative destination on *host* is taken from a home: it has no ``default_dest_dir``.

    Raises:
        OwnedFileError: it has one.
    """
    set_to = getattr(host, "default_dest_dir", None)
    if set_to is not None and Path(set_to) != Path():
        raise OwnedFileError(
            f"{label}: the host's default_dest_dir is {set_to}, so a relative destination is "
            f"owed there and not in a home"
        )


@dataclasses.dataclass(frozen=True)
class Seen:
    """Something found on the host at the name of a transfer."""

    path: PurePath
    kind: str
    """Its :attr:`~tests.conformance._owned_files.FoundName.kind`."""

    state: "FileState | None"
    """A regular file's owner, mode and bytes, as root reads them; ``None`` for any other."""


@dataclasses.dataclass(frozen=True)
class Sent:
    """One put by ``Path()`` or by ``~``, and everything at its name afterwards."""

    got: Got
    source: Path
    """The local file put, the key its result's per-file entry is under."""

    token: str
    landed: "tuple[Seen, ...]"
    """What :meth:`Sender.search` found at that name afterwards, and for a put by ``~`` whatever
    it left named ``~`` itself (:attr:`Sender.appeared`)."""


@dataclasses.dataclass(frozen=True)
class Fetched:
    """One get by a bare name, or by one under ``~``, and what it left, locally and on the host."""

    got: Got
    source: Path
    """The remote path asked for, relative or under ``~``, the key its result's per-file entry
    is under."""

    token: "str | None"
    """What the file of that name in the user's home holds; ``None`` where there is no home."""

    other_token: str
    """What the file of that name in the other account's home holds (:attr:`Named.instead`)."""

    local: "tuple[tuple[str, bytes | None], ...]"
    """What :func:`~tests.conformance._transferred.local_files` says of the local directory
    afterwards."""

    placed: "tuple[OwnedFile, ...]"
    """The files of that name placed on the host for it."""

    seen: "tuple[Seen, ...]"
    """What :meth:`Sender.search` found at that name afterwards, those files still placed."""


STAGING = PurePosixPath("/tmp")
"""Searched at any depth: an elevated transfer's staging directory is made below it."""


class Sender:
    """One host's evidence, gathered through *host* and read through *setup*."""

    def __init__(
        self,
        host: BaseHost,
        resolved: ResolvedCell,
        setup: BaseHost,
        homes: Homes,
        scratch: Path,
        work: Path,
    ) -> None:
        self.host, self.resolved, self.setup = host, resolved, setup
        self.homes, self.work = homes, work
        bases = dict.fromkeys(PurePosixPath(p) for p in (*homes.of.values(), scratch, "/"))
        self.tildes: "list[PurePath]" = [base / TILDE for base in bases]
        """Where an unexpanded ``~`` leads from each of them."""

        self.places: "list[PurePath]" = [*bases, *self.tildes]
        """Every directory searched for a name directly in it."""

        self.appeared: "dict[PurePath, FoundName]" = {}
        """What was at one of :attr:`tildes` right after a put by ``~``, where nothing was right
        before it: taken for the put's."""

        self.armed: "dict[str, frozenset[PurePath]]" = {}
        """Each name a transfer was made of, so what is at it is the item's, with the paths
        among them that are not the sweep's to remove: the files placed for a get."""

    async def _find(self, names: "Sequence[str]") -> "list[FoundName]":
        return await found_names(
            self.setup, self.resolved, names, directories=self.places, under=STAGING
        )

    async def search(self, name: str) -> "tuple[Seen, ...]":
        """Everything at *name* in every place searched, a regular file with what root reads
        in it: THE ONE SEARCH after a transfer."""
        return tuple([await self._seen(one) for one in await self._find([name])])

    async def _seen(self, one: FoundName) -> Seen:
        """*one*, a regular file with what root reads in it."""
        regular = one.kind == FILE_KIND
        state = await file_state(self.setup, self.resolved, one.path) if regular else None
        return Seen(one.path, one.kind, state)

    async def refuse_taken(self, names: "Sequence[str]") -> None:
        """Nothing is at any of *names* yet.

        Raises:
            OwnedFileError: something is, and it is not the item's.
        """
        taken = await self._find(names)
        if taken:
            raise OwnedFileError(
                f"{cell_label(self.resolved)}: {[str(one.path) for one in taken]} already there"
            )

    async def _at_tildes(self) -> "list[FoundName]":
        """What is at each of :attr:`tildes`."""
        return [one for one in await self._find([str(TILDE)]) if one.path in self.tildes]

    async def refuse_tildes(self) -> None:
        """Nothing is at any of :attr:`tildes`, so a put by a ``~`` that nothing expands
        writes over nothing, and what is there after it is the put's.

        Raises:
            OwnedFileError: something is, and it is not the item's.
        """
        taken = [str(one.path) for one in await self._at_tildes()]
        if taken:
            raise OwnedFileError(
                f"{cell_label(self.resolved)}: {taken} already there, where a put by an "
                f"unexpanded ~ would write; remove it by hand"
            )

    async def _sweep_tildes(self) -> "list[str]":
        """Removes what is taken for the item's own named ``~`` (:attr:`appeared`): a directory only
        where it is empty once the item's own names in it are gone, since anything else in it is
        not this item's; why any of it is still there. Never raises."""
        ours = [*self.appeared.values()]
        files = [one for one in ours if one.kind != DIR_KIND]
        left = await remove_found(self.setup, self.resolved, files)
        for one in (one for one in ours if one.kind == DIR_KIND):
            why = await remove_empty_dir(self.setup, self.resolved, one.path)
            if why is not None:
                left.append(why)
        return left

    async def sweep(self) -> "list[str]":
        """Removes what is at every armed name, but for the files placed for a get, then
        searches once more; why anything is still there, empty where nothing is. A name
        that cannot be searched for is reported and the others are still swept. What the
        item left named ``~`` goes too (:meth:`_sweep_tildes`). Never raises."""
        if not self.armed:
            return []
        left: "list[str]" = []
        for name, placed in self.armed.items():
            found = await self._found_or_why([name], left)
            ours = [one for one in found if one.path not in placed]
            left += await remove_found(self.setup, self.resolved, ours)
        left += await self._sweep_tildes()
        remaining = await self._found_or_why([*self.armed], left)
        return [*left, *(f"{one.path} is still there" for one in remaining)]

    async def _found_or_why(self, names: "Sequence[str]", left: "list[str]") -> "list[FoundName]":
        """What the sweep finds at *names*; where the search fails, nothing, and why is added
        to *left*."""
        try:
            return await self._find(names)
        except Exception as unsearched:  # noqa: BLE001 - a cleanup reports, it does not raise here
            left.append(f"the sweep could not search for {list(names)}: {unsearched!r}")
            return []

    async def _call(
        self,
        named: Named,
        verb: str,
        source: Path,
        dest: Path,
        placed: "frozenset[PurePath]" = frozenset(),
    ) -> Got:
        """One transfer for *named*, by its road, its name armed with *placed* as it is made
        and not before: a switch that fails made no transfer. Its value is the error where
        that is of the class *named* owes; any other is raised (:func:`transfer_for`)."""

        def arm() -> None:
            self.armed[source.name] = placed

        return await transfer_for(
            self.host,
            verb,
            source,
            dest,
            user=named.user if named.road == USER_ROAD else None,
            block=named.user if named.road == AS_USER_ROAD else None,
            refusal=named.refusal,
            making=arm,
        )

    def in_home(
        self, user: str, name: str, *, removes_anything: bool = False
    ) -> "AbstractAsyncContextManager[OwnedFile]":
        """A file *name* in *user*'s home, theirs, which anyone may read, for the block.
        *removes_anything* is :func:`owned_file`'s, for a block whose transfer may take the
        file away or replace it, and whose judge says so."""
        return owned_file(
            self.setup,
            self.resolved,
            Path(self.homes.of[user]),
            owner=user,
            mode=READABLE,
            name=name,
            removes_anything=removes_anything,
        )

    async def put(self, named: Named, name: str) -> Sent:
        """A put of a new file *name* by ``Path()``, or by ``~``, for *named*. By ``~``, nothing
        is at any of :attr:`tildes` right before it (:meth:`refuse_tildes`), and what is there
        right after it, however it ended, is taken for the put's (:attr:`appeared`): another
        worker's cell on the host could have left it meanwhile, as the module's text says."""
        token = fresh_token()
        source = token_source(self.work, name, token)
        if not named.tilde:
            got = await self._call(named, "put", source, Path())
            return Sent(got, source, token, await self.search(name))
        await self.refuse_tildes()
        try:
            got = await self._call(named, "put", source, TILDE)
        finally:
            bare = await self._at_tildes()
            self.appeared |= {one.path: one for one in bare}
        seen = [await self._seen(one) for one in bare]
        return Sent(got, source, token, (*await self.search(name), *seen))

    async def get(self, named: Named, name: str) -> Fetched:
        """A get of *name* for *named*, with a file of that name in the home of
        :attr:`Named.instead` and, where it exists, another in the user's."""
        async with self.in_home(named.instead, name, removes_anything=True) as others:
            if named.user in self.homes.missing:
                return await self._fetch(named, name, others, None)
            async with self.in_home(named.user, name, removes_anything=True) as theirs:
                return await self._fetch(named, name, others, theirs)

    async def _fetch(
        self, named: Named, name: str, others: OwnedFile, theirs: "OwnedFile | None"
    ) -> Fetched:
        """The get itself, read locally and on the host while the files are still placed."""
        folder = fresh_dir(self.work, fresh_token())
        source = TILDE / name if named.tilde else Path(name)
        placed = (others,) if theirs is None else (others, theirs)
        paths = frozenset(PurePosixPath(file.path) for file in placed)
        got = await self._call(named, "get", source, folder, paths)
        return Fetched(
            got=got,
            source=source,
            token=None if theirs is None else theirs.token,
            other_token=others.token,
            local=local_files(folder),
            placed=placed,
            seen=await self.search(name),
        )


# --------------------------------------------------------------------------
# The judges
# --------------------------------------------------------------------------


def _lands_only(sent: Sent, home: PurePath, owner: str) -> bool:
    """Whether *sent* answered success and left one file, in *home*, *owner*'s, holding the
    bytes put."""
    if not succeeded(sent.got) or len(sent.landed) != 1:
        return False
    (seen,) = sent.landed
    return seen.path == home / sent.source.name and holds_exactly(seen.state, owner, sent.token)


def _host_untouched(fetched: Fetched) -> bool:
    """Whether the host holds at the get's name the files placed for it, each as it was
    placed, and nothing else (:func:`left_as_placed`)."""
    return left_as_placed(fetched.placed, {one.path: one.state for one in fetched.seen})


def _brings_only(fetched: Fetched, token: str) -> bool:
    """Whether *fetched* answered success, left one local file, holding *token*'s bytes, and
    left the host as it was."""
    return (
        succeeded(fetched.got)
        and fetched.local == ((fetched.source.name, file_bytes(token)),)
        and _host_untouched(fetched)
    )


def in_other_home(sent: Sent, home: PurePath, account: str) -> bool:
    """Whether *sent* is a known break of a put: it answered success, for its file and no
    other (:func:`moved_exactly`), and that is in *home*, that of *account*
    (:attr:`Named.instead`), *account*'s, and nowhere else."""
    return moved_exactly(sent.got, [sent.source]) and _lands_only(sent, home, account)


def from_other_home(fetched: Fetched) -> bool:
    """Whether *fetched* is a known break of a get: it answered success, for the file asked
    and no other (:func:`moved_exactly`), and brought back that of the other account
    (:attr:`Named.instead`)."""
    return moved_exactly(fetched.got, [fetched.source]) and _brings_only(
        fetched, fetched.other_token
    )


def judge_put_home(sent: Sent, home: PurePath, user: str, label: str, what: str) -> None:
    """*sent* landed in *home*, *user*'s, byte for byte, and nowhere else."""
    left = f"; it left {[str(seen.path) for seen in sent.landed]}" if sent.landed else ""
    assert succeeded(sent.got), f"{label}: {what} {not_transferred(sent.got)}{left}"
    assert _lands_only(sent, home, user), (
        f"{label}: {what} is owed one file, in {home}, owned by {user!r}, holding "
        f"{sent.token!r}; it left {list(sent.landed)}"
    )


def judge_get_home(fetched: Fetched, home: PurePath, label: str, what: str) -> None:
    """*fetched* is the file in *home*, byte for byte, and nothing beside it, and the host
    holds what it held."""
    judge_transferred(fetched.got, label, what)
    assert fetched.token is not None, f"{label}: {what}: no file was placed in {home}"
    others = " (the file in the other account's home)" if from_other_home(fetched) else ""
    assert _brings_only(fetched, fetched.token), (
        f"{label}: {what} is owed {fetched.source} from {home}, holding {fetched.token!r}; it "
        f"brought back {list(fetched.local)}{others} and left on the host {list(fetched.seen)}"
    )


def judge_put_refused(sent: Sent, refusal: Refusal, label: str, what: str) -> None:
    """otto refused *sent* as *refusal* names, and nothing is at its name anywhere searched."""
    landed = [str(seen.path) for seen in sent.landed]
    judge_transfer_refused("put", sent.got, landed, refusal, label, what)


def judge_get_refused(fetched: Fetched, refusal: Refusal, label: str, what: str) -> None:
    """otto refused *fetched* as *refusal* names, nothing was written locally, and the host
    holds what it held."""
    left = [name for name, _ in fetched.local]
    judge_transfer_refused("get", fetched.got, left, refusal, label, what)
    assert _host_untouched(fetched), (
        f"{label}: the refused get {what} left on the host {list(fetched.seen)}, where only "
        f"{list(fetched.placed)} was placed"
    )


NO_HOME_PUT = (
    r"^{source}: uploaded, but writing it into {home} as '{user}' failed: "
    r"sh: \d+: cannot create {path}: Directory nonexistent\Z"
)
NO_HOME_GET = r"^{path}: copying it as '{user}' failed: {path} is not a regular file\Z"
"""The whole per-file message of a put and of a get for a user reached through a login
proxy whose home does not exist, as measured on a bed GNU guest over ``scp``, ``sftp`` and
``nc`` alike: today's results, not promises."""

TODAY = "(as measured today for a user whose home does not exist; not ruled on)"


def _failed_as(got: Got, key: Path, shape: str, home: PurePath, user: str) -> bool:
    """Whether *got* answered failure and its entry for *key* says *shape* of the path under
    *home*."""
    pattern = shape_pattern(shape, home / key.name, key, home=home, user=user)
    return failed_saying(got, key, pattern)


def judge_put_no_home(sent: Sent, home: PurePath, user: str, label: str, what: str) -> None:
    """*sent* failed with :data:`NO_HOME_PUT`, and left nothing anywhere."""
    assert _failed_as(sent.got, sent.source, NO_HOME_PUT, home, user), (
        f"{label}: {what} did not fail naming {home} {TODAY}: {transfer_text(sent.got)}"
    )
    assert not sent.landed, f"{label}: {what} failed and left {list(sent.landed)} {TODAY}"


def judge_get_no_home(fetched: Fetched, home: PurePath, user: str, label: str, what: str) -> None:
    """*fetched* failed with :data:`NO_HOME_GET`, and left nothing, locally or on the host."""
    assert _failed_as(fetched.got, fetched.source, NO_HOME_GET, home, user), (
        f"{label}: {what} did not fail naming {home} {TODAY}: {transfer_text(fetched.got)}"
    )
    assert not fetched.local, f"{label}: {what} failed and left {list(fetched.local)} {TODAY}"
    assert _host_untouched(fetched), (
        f"{label}: {what} failed and left on the host {list(fetched.seen)}, where only "
        f"{list(fetched.placed)} was placed {TODAY}"
    )


# --------------------------------------------------------------------------
# The item
# --------------------------------------------------------------------------


async def ask(
    sender: Sender,
    named: Named,
    names: "tuple[str, str]",
    parts: Parts,
    breaks: "frozenset[str]",
) -> None:
    """Both parts of *named*; *breaks* are the parts a known break fails."""
    homes = sender.homes
    label, user, home = cell_label(sender.resolved), named.user, homes.of[named.user]
    no_home, refusal = user in homes.missing, named.refusal
    put_part, get_part = subject_parts(named)
    transfer, by_tilde = sender.resolved.cell.transfer, named.tilde

    sent = await sender.put(named, names[0])
    what = f"a put {named.spelled}, {named.prefix}"
    if by_tilde and (transfer, "put") in UNEXPANDED:
        broken = not sent.landed and sent_unexpanded(
            sent.got, transfer, "put", sent.source, sent.source.name
        )
    else:
        broken = in_other_home(sent, homes.of[named.instead], named.instead)
    with parts.bounded(put_part, put_part not in breaks or broken):
        if refusal is not None:
            judge_put_refused(sent, refusal, label, f"{named.spelled}, {named.prefix}")
        elif no_home:
            judge_put_no_home(sent, home, user, label, what)
        else:
            judge_put_home(sent, home, user, label, what)
    fetched = await sender.get(named, names[1])
    what = f"a get {named.spelled}, {named.prefix}"
    if by_tilde and (transfer, "get") in UNEXPANDED:
        broken = (
            not fetched.local
            and _host_untouched(fetched)
            and sent_unexpanded(fetched.got, transfer, "get", fetched.source, fetched.source.name)
        )
    else:
        broken = from_other_home(fetched)
    with parts.bounded(get_part, get_part not in breaks or broken):
        if refusal is not None:
            judge_get_refused(fetched, refusal, label, f"{named.spelled}, {named.prefix}")
        elif no_home:
            judge_get_no_home(fetched, home, user, label, what)
        else:
            judge_get_home(fetched, home, label, what)


async def ask_all(
    sender: Sender,
    asked_here: "Sequence[tuple[Named, tuple[str, str]]]",
    parts: Parts,
    breaks: "frozenset[str]",
) -> "list[str]":
    """Every part of each user of *asked_here* with the names it is asked by, through one
    host, which is swept whatever came of them; what the sweep could not remove."""
    try:
        for named, names in asked_here:
            await ask(sender, named, names, parts, breaks)
    finally:
        left = await sender.sweep()
        if left:
            _LOG.error("%s: the item left %s", cell_label(sender.resolved), "; ".join(left))
    return left


_ROAD_SAID = {
    USER_ROAD: "with user=",
    AS_USER_ROAD: "inside as_user()",
    LOGIN_ROAD: "naming no user",
}
_USER_SAID = {
    OWN_LOGIN: "each user with a login of their own",
    PROXY: "each user reached through a login proxy",
    ELEVATION: "root",
    PROXIED: "a login reached through another account",
    CHAINED: "a login reached through two other accounts",
    OWN_CREDENTIAL: "a login whose transfer signs in as another account",
}
"""How the record names a road, and a user by :attr:`Named.reached_by`."""


def observable_of(users: "Sequence[Named]", missing: "frozenset[str]", transfer: str) -> str:
    """What a cell's record says it watched over *transfer*: the roads and the kinds of user
    in *users* (:func:`asked`) and no others, those whose home is *missing*
    (:attr:`Homes.missing`) and those whose call is refused apart. THE ONE STATEMENT of it."""

    def by_road(some: "list[Named]") -> str:
        return ", and ".join(
            f"{said} for "
            + " and ".join(
                dict.fromkeys(_USER_SAID[one.reached_by] for one in some if one.road == road)
            )
            for road, said in _ROAD_SAID.items()
            if any(one.road == road for one in some)
        )

    refused = [one for one in users if one.refusal is not None]
    homed = [one for one in users if one not in refused and one.user not in missing]
    homeless = [one for one in users if one not in refused and one.user in missing]
    said = []
    if homed:
        said.append(f"whose home the file is in and whose it is, {by_road(homed)}")
    if homeless:
        said.append(
            f"how each fails today where the user's home does not exist, {by_road(homeless)}"
        )
    if refused:
        said.append(f"how each is refused on a console that serves one client, {by_road(refused)}")
    if any(one.tilde for one in users):
        said.append("naming no user, the same of a path under ~")
    return (
        f"where put() and get() over `{transfer}` take a relative remote path from: "
        f"{'; and '.join(said)}"
    )


@pytest.mark.legs("proxied", "chained", "own-credential")
@pytest.mark.observable(
    "where put() and get() over `{cell.transfer}` take a relative remote path from -- with "
    "user=, inside as_user(), or, naming no user, for a login reached through other accounts or "
    "whose transfer signs in as another, a path under ~ too; which of them a host "
    "is asked depends on the users its login reaches and on the transfer"
)
async def test_a_relative_path_is_taken_from_the_named_user_s_home(
    resolved_cell: ResolvedCell,
    remote_scratch: Path,
    transfer_work: Path,
    worker_id: str,
    note_observable: "Callable[[str], None]",
) -> None:
    """Each user's put by ``Path()`` lands in their home and get by a bare name reads it; on a
    leg its login's, and by ``~`` too."""
    await ask_item(
        resolved_cell,
        asked(resolved_cell),
        expected_item_failure(resolved_cell, _ITEM),
        remote_scratch,
        transfer_work,
        worker_id,
        note_observable,
    )


async def ask_item(
    resolved: ResolvedCell,
    users: "Sequence[Named]",
    declared: "KnownFailure | None",
    scratch: Path,
    work: Path,
    worker_id: str,
    note_observable: "Callable[[str], None]",
) -> None:
    """THE BODY of an item: every part of each of *users* through *resolved*'s own host, those
    of *declared* failing by their known break alone, and nothing left."""
    label, token = cell_label(resolved), run_token()
    names = {named: names_for(worker_id, token, index) for index, named in enumerate(users)}
    parts = Parts(label)
    breaks = frozenset() if declared is None else declared.raises.parts
    async with opened(resolved) as (host, setup):
        refuse_default_dest_dir(host, label)
        homes = await read_homes(setup, resolved)
        note_observable(observable_of(users, homes.missing, resolved.cell.transfer))
        sender = Sender(host, resolved, setup, homes, scratch, work)
        await sender.refuse_taken([name for pair in names.values() for name in pair])
        if any(named.tilde for named in users):
            await sender.refuse_tildes()
        left = await ask_all(sender, [*names.items()], parts, breaks)
    with parts.bounded("left-clean"):
        assert not left, f"{label}: the item left {'; '.join(left)}"
    assert parts.asked == part_names(users), f"{label}: asked {parts.asked}"
    parts.finish()


@contextlib.asynccontextmanager
async def opened(resolved: ResolvedCell) -> "AsyncIterator[tuple[BaseHost, BaseHost]]":
    """*resolved*'s host and its setup road, open: a leg's as
    :func:`~tests.conformance._identity.opened_leg` opens it."""
    if is_leg(resolved):
        async with opened_leg(resolved) as roads:
            yield roads
        return
    async with (
        closed_beside(resolved.open_host(), cell_label(resolved)) as host,
        setup_host(host, resolved) as setup,
    ):
        yield host, setup


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


def control_case(users: "Sequence[Named]", missing: "frozenset[str]") -> "Named | None":
    """Whose files the control plants: the first of *users* with a home. The judges are the
    same for each user of an item; what differs between items is which account is owed the file
    and which is the wrong one, so each item's control plants its own."""
    return next((one for one in users if one.user not in missing), None)


@pytest.mark.legs("proxied", "chained", "own-credential")
@pytest.mark.positive_control("transfer-path-relative-user")
async def test_control_a_file_in_the_login_s_home_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path, worker_id: str
) -> None:
    """The judges pass the user's own file in the user's home and refuse one in the other
    account's home, in both, or of the other account's; the other account's bytes fetched;
    and, where a user asked has no home, another failure or a leftover. The other account is the
    login, and for a leg's login the one a wrong road runs as (:func:`control_case`). What
    bounds each known break takes that break and refuses another (:func:`bound_offers`). The
    files are planted as root: no transfer is made and no product is patched."""
    users = asked(resolved_cell)
    await control_item(resolved_cell, users, remote_scratch, transfer_work, worker_id)


async def control_item(
    resolved: ResolvedCell, users: "Sequence[Named]", scratch: Path, work: Path, worker_id: str
) -> None:
    """THE BODY of a control, for an item asking *users*."""
    label, token = cell_label(resolved), run_token()
    async with opened(resolved) as (host, setup):
        homes = await read_homes(setup, resolved)
        sender = Sender(host, resolved, setup, homes, scratch, work)
        named = control_case(users, homes.missing)
        if named is None:
            raise OwnedFileError(f"{label}: no user asked here has a home to plant a file in")
        honest, puts = await plant(sender, named, path_name(worker_id, token, "c0"))
    offers = control_offers(honest, puts, homes.of[named.user], named, work, label)
    offers |= bound_offers(honest, puts, homes.of[named.instead], named, work, label)
    for homeless in [one for one in users if one.user in homes.missing][:1]:
        home = homes.of[homeless.user]
        offers |= no_home_offers(honest, home, homeless.user, f"{label}, {homeless.prefix}")
    if any(one.tilde for one in users):
        offers |= unexpanded_offers(resolved.cell.transfer, label)
    passed = await passing_directions(offers)
    assert not passed, f"{label}: the judges passed {passed}"


async def plant(sender: Sender, named: Named, name: str) -> "tuple[Sent, dict[str, Sent]]":
    """What a put of *name* for *named* leaves where it is right, and in each wrong way: each
    planted as root, searched for, and removed."""
    source = Path(name)
    done = done_result(source)
    async with sender.in_home(named.user, name) as theirs:
        honest = Sent(done, source, theirs.token, await sender.search(name))
        async with sender.in_home(named.instead, name):
            both = dataclasses.replace(honest, landed=await sender.search(name))
    async with sender.in_home(named.instead, name) as others:
        elsewhere = Sent(done, source, others.token, await sender.search(name))
    async with owned_file(
        sender.setup,
        sender.resolved,
        Path(sender.homes.of[named.user]),
        owner=named.instead,
        mode=READABLE,
        name=name,
    ) as disowned:
        not_theirs = Sent(done, source, disowned.token, await sender.search(name))
    return honest, {
        "a file in the other account's home": elsewhere,
        "a file in both homes": both,
        "a file in both homes, found the other way round": dataclasses.replace(
            both, landed=both.landed[::-1]
        ),
        "a file of the other account's in the user's home": not_theirs,
        "a file under a directory named ~": dataclasses.replace(
            honest,
            landed=tuple(
                dataclasses.replace(one, path=one.path.parent / TILDE / name)
                for one in honest.landed
            ),
        ),
        "a file of other bytes": dataclasses.replace(honest, token=fresh_token()),
        "a file without its last byte": dataclasses.replace(
            honest, landed=tuple(_truncated(one) for one in honest.landed)
        ),
        "a put that left nothing": dataclasses.replace(honest, landed=()),
        "a put that reported failure": dataclasses.replace(
            honest, got=failed_result(source, f"{source}: Connection lost")
        ),
    }


def _truncated(seen: Seen) -> Seen:
    """*seen* with its file's last byte lost: the newline a read's output drops, so only the
    size tells."""
    assert seen.state is not None
    return dataclasses.replace(
        seen, state=dataclasses.replace(seen.state, size=seen.state.size - 1)
    )


def _as_placed(*files: OwnedFile) -> "tuple[Seen, ...]":
    """What a search finds of *files*, each as it was placed."""
    return tuple(
        Seen(
            PurePosixPath(file.path),
            FILE_KIND,
            FileState(file.owner, file.mode, len(file_bytes(file.token)), file.token),
        )
        for file in files
    )


@dataclasses.dataclass(frozen=True)
class _MadeGets:
    """Gets made by hand, of the name of a put, with a file of it in each of the two homes."""

    done: Got
    source: Path
    theirs: OwnedFile
    others: OwnedFile
    work: Path

    @classmethod
    def of(cls, honest: Sent, home: PurePath, user: str, work: Path) -> "_MadeGets":
        """Those of *honest*'s name for *user*, whose home is *home*."""
        name = honest.source.name
        theirs = OwnedFile(Path(home / name), fresh_token(), user, READABLE)
        # Where the other account's file is does not matter here, only that it is another path.
        others = OwnedFile(Path("/other") / name, fresh_token(), "other", READABLE)
        return cls(honest.got, honest.source, theirs, others, work)

    @property
    def stray(self) -> OwnedFile:
        """A copy of the user's file where none was placed."""
        return dataclasses.replace(self.theirs, path=Path("/stray") / self.source.name)

    def got(self, **held: bytes) -> Fetched:
        """A successful get that left *held* locally: the asked name's bytes as ``asked``."""
        folder = fresh_dir(self.work, fresh_token())
        for name, data in held.items():
            (folder / (self.source.name if name == "asked" else name)).write_bytes(data)
        both = (self.others, self.theirs)
        return Fetched(
            self.done,
            self.source,
            self.theirs.token,
            self.others.token,
            local_files(folder),
            both,
            _as_placed(*both),
        )


def control_offers(
    honest: Sent, puts: "dict[str, Sent]", home: PurePath, named: Named, work: Path, label: str
) -> "dict[str, Callable[[], None]]":
    """The honest evidence judged, and every wrong offer of a user with a home: *puts*, and the
    gets, built here from *honest*'s name; where *named* owes a refusal, those of it alone
    (:func:`refusal_offers`)."""
    user, made = named.user, _MadeGets.of(honest, home, named.user, work)
    theirs, others, stray = made.theirs, made.others, made.stray
    data = file_bytes(theirs.token)
    owed = made.got(asked=data)
    copied = dataclasses.replace(owed, seen=_as_placed(others, theirs, stray))
    if named.refusal is not None:
        return refusal_offers(honest, owed, copied, named.refusal, label)
    replaced = Seen(PurePosixPath(theirs.path), DIR_KIND, None)
    gets = {
        "the other account's bytes": made.got(asked=file_bytes(others.token)),
        "a get that brought nothing": made.got(),
        "a get that brought another file too": made.got(asked=data, extra=b""),
        "a get that brought a file named after it too": made.got(asked=data, zzz=b""),
        "a get that left a copy on the host": copied,
        "a get that took the file away": dataclasses.replace(owed, seen=_as_placed(others)),
        "a get that took the other account's away": dataclasses.replace(
            owed, seen=_as_placed(theirs)
        ),
        "a get that replaced the file": dataclasses.replace(
            owed, seen=(*_as_placed(others), replaced)
        ),
        "a get that reported failure": dataclasses.replace(
            owed, got=failed_result(made.source, f"{made.source}: Connection lost")
        ),
    }
    judge_put_home(honest, home, user, label, "the honest put")
    judge_get_home(owed, home, label, "the honest get")
    offers: "dict[str, Callable[[], None]]" = {}
    for what, sent in puts.items():
        offers[what] = lambda sent=sent: judge_put_home(sent, home, user, label, "c")
    for what, fetched in gets.items():
        offers[what] = lambda fetched=fetched: judge_get_home(fetched, home, label, "c")
    return offers


def bound_offers(
    honest: Sent, puts: "dict[str, Sent]", other: PurePath, named: Named, work: Path, label: str
) -> "dict[str, Callable[[], None]]":
    """What bounds the known breaks that take the other account's home, *other*, for the user's
    (:func:`in_other_home`, :func:`from_other_home`): each takes that break here, and what must
    not be taken for it is returned."""
    broken = puts["a file in the other account's home"]
    made = _MadeGets.of(honest, other, named.user, work)
    fetched = made.got(asked=file_bytes(made.others.token))

    def put_bounded(sent: Sent) -> None:
        assert in_other_home(sent, other, named.instead), f"{label}: a put not the known break"

    def get_bounded(one: Fetched) -> None:
        assert from_other_home(one), f"{label}: a get not the known break"

    put_bounded(broken)
    get_bounded(fetched)
    source = honest.source
    lost = failed_result(source, f"{source}: Connection lost")
    done = done_result(source)
    beside = dataclasses.replace(
        done, value={**done.value, source.with_name("beside"): done.value[source]}
    )
    wrong_puts = {
        "in the user's home": honest,
        "in both homes": puts["a file in both homes"],
        "in both homes, found the other way round": dataclasses.replace(
            broken, landed=puts["a file in both homes"].landed[::-1]
        ),
        "of other bytes": dataclasses.replace(broken, token=fresh_token()),
        "that left nothing": dataclasses.replace(broken, landed=()),
        "that reported failure": dataclasses.replace(broken, got=lost),
        "answered for another file too": dataclasses.replace(broken, got=beside),
    }
    wrong_gets = {
        "of the user's bytes": made.got(asked=file_bytes(made.theirs.token)),
        "that brought nothing": made.got(),
        "that left a copy on the host": dataclasses.replace(
            fetched, seen=_as_placed(made.others, made.theirs, made.stray)
        ),
        "that reported failure": dataclasses.replace(fetched, got=lost),
        "answered for another file too": dataclasses.replace(fetched, got=beside),
    }
    offers: "dict[str, Callable[[], None]]" = {}
    for what, sent in wrong_puts.items():
        offers[f"a put {what}, taken for the known break"] = lambda sent=sent: put_bounded(sent)
    for what, one in wrong_gets.items():
        offers[f"a get {what}, taken for the known break"] = lambda one=one: get_bounded(one)
    return offers


def unexpanded_offers(transfer: str, label: str) -> "dict[str, Callable[[], None]]":
    """What bounds a ``~`` sent as written over *transfer* (:func:`sent_unexpanded`): it takes
    the measured message (:data:`UNEXPANDED_SAID`), and must refuse another failure, that one of
    another file beside it, and one that says more."""
    offers: "dict[str, Callable[[], None]]" = {}
    for verb in [verb for verb in ("put", "get") if (transfer, verb) in UNEXPANDED]:
        name = "asked"
        key = Path("/sent") / name if verb == "put" else TILDE / name
        said = UNEXPANDED_SAID[transfer, verb].format(source=key, path=TILDE / name)

        def bounded(got: Got, verb: str = verb, key: Path = key) -> None:
            assert sent_unexpanded(got, transfer, verb, key, "asked"), (
                f"{label}: a {verb} not the known break of a ~: {transfer_text(got)}"
            )

        known = failed_result(key, said)
        bounded(known)
        entry = known.value[key]
        beside = dataclasses.replace(known, value={**known.value, key.with_name("beside"): entry})
        wrong = {
            "a lost connection": failed_result(key, f"{key}: Connection lost"),
            "a success": done_result(key),
            "the same of a file beside it": beside,
            "the same and more": dataclasses.replace(known, msg=f"{said}; and closing failed"),
        }
        offers |= {
            f"{what}, taken for a {verb} of a ~ sent as written": lambda got=got, b=bounded: b(got)
            for what, got in wrong.items()
        }
    return offers


def no_home_offers(
    honest: Sent, home: PurePath, user: str, label: str
) -> "dict[str, Callable[[], None]]":
    """The measured failures of *user*, whose *home* does not exist, judged, and the wrong
    offers in their place, built from *honest*'s name."""
    source, path = honest.source, home / honest.source.name
    others = OwnedFile(Path("/other") / source.name, fresh_token(), "other", READABLE)
    stray = dataclasses.replace(others, path=Path("/stray") / source.name)
    put_said = (
        f"{source}: uploaded, but writing it into {home} as '{user}' failed: "
        f"sh: 1: cannot create {path}: Directory nonexistent"
    )
    get_said = f"{path}: copying it as '{user}' failed: {path} is not a regular file"
    no_put = Sent(failed_result(source, put_said), source, honest.token, ())
    no_get = Fetched(
        failed_result(source, get_said),
        source,
        None,
        others.token,
        (),
        (others,),
        _as_placed(others),
    )
    lost = failed_result(source, f"{source}: Connection lost")
    no_home_puts = {
        "another failure": dataclasses.replace(no_put, got=lost),
        "a success": dataclasses.replace(no_put, got=honest.got),
        "a failure that left a file": dataclasses.replace(no_put, landed=honest.landed),
    }
    no_home_gets = {
        "another failure": dataclasses.replace(no_get, got=lost),
        "a success": dataclasses.replace(no_get, got=honest.got),
        "a failure that left a file": dataclasses.replace(no_get, local=((source.name, b"x"),)),
        "a failure that left a file on the host": dataclasses.replace(
            no_get, seen=_as_placed(others, stray)
        ),
    }
    judge_put_no_home(no_put, home, user, label, "the measured put with no home")
    judge_get_no_home(no_get, home, user, label, "the measured get with no home")
    offers: "dict[str, Callable[[], None]]" = {}
    for what, sent in no_home_puts.items():
        offers[f"with no home, {what} of a put"] = lambda sent=sent: judge_put_no_home(
            sent, home, user, label, "c"
        )
    for what, fetched in no_home_gets.items():
        offers[f"with no home, {what} of a get"] = lambda fetched=fetched: judge_get_no_home(
            fetched, home, user, label, "c"
        )
    return offers


def refusal_offers(
    sent: Sent, fetched: Fetched, copied: Fetched, refusal: Refusal, label: str
) -> "dict[str, Callable[[], None]]":
    """The refusal *refusal* names judged honest, with nothing left, and each wrong one:
    *sent*'s and *fetched*'s success, the refusal of another account, and the refusal with the
    file there, locally, or beside those placed (*copied*)."""
    refused = refusal.raises(refusal.spoken("host"))
    another = refusal.raises(naming_another(str(refused), refusal.account))
    no_put = dataclasses.replace(sent, got=refused, landed=())
    no_get = dataclasses.replace(fetched, got=refused, local=())
    judge_put_refused(no_put, refusal, label, "refused")
    judge_get_refused(no_get, refusal, label, "refused")
    puts = {
        "that answered success where a refusal is owed": dataclasses.replace(no_put, got=sent.got),
        "refused as another account": dataclasses.replace(no_put, got=another),
        "refused, whose file is there": dataclasses.replace(no_put, landed=sent.landed),
    }
    gets = {
        "that answered success where a refusal is owed": dataclasses.replace(
            no_get, got=fetched.got
        ),
        "refused as another account": dataclasses.replace(no_get, got=another),
        "refused, whose file is there": dataclasses.replace(no_get, local=fetched.local),
        "refused, that left a copy on the host": dataclasses.replace(no_get, seen=copied.seen),
    }
    offers: "dict[str, Callable[[], None]]" = {}
    for what, one in puts.items():
        offers[f"a put {what}"] = lambda one=one: judge_put_refused(one, refusal, label, "c")
    for what, one in gets.items():
        offers[f"a get {what}"] = lambda one=one: judge_get_refused(one, refusal, label, "c")
    return offers
