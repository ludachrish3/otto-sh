"""A relative remote path, with a user named, is taken from that user's home.

``test_path_home_contract.py`` judges the path of a call naming no user, which is taken
from the login's home. Here the work is for another user: with ``user=U`` a ``put`` by
``Path()`` lands in U's home, owned by U, byte for byte, and nowhere else, and a ``get`` by
a bare name reads U's home, though a file of that name with other bytes is in the login's.
Inside ``as_user(U)`` the same is owed. The item asks of each :class:`Named` two parts
(:class:`~tests.conformance._parts.Parts`):

- ``<user>/put``, ``<user>/get``: with ``user=``, each user the login can reach
  (:attr:`~tests.conformance._resolved.ResolvedCell.targets`), root by elevation included;
- ``as-user/<user>/put``, ``as-user/<user>/get``: inside ``as_user()``, naming no user, each
  user with a login of their own;
- ``left-clean``: nothing is left at the name of any transfer that was made, in any place
  the item searches.

THE PLACES SEARCHED (:meth:`Sender.search`) are the ones a wrong road could leave a file in:
directly in the home of every account the cell declares, asked here or not, in the scratch
directory and in ``/``, where a login whose home is missing starts; and at any depth below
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
  contract judges;
- ``as_user()`` for a user reached through a proxy, whose home does not exist: each
  transfer does something else with it today;
- ``as_user()`` for root, which cannot be entered where the lab entry declares no password
  for root (``test_identity_command_contract.py`` judges the refusal).

ONE KNOWN BREAK: over a transfer that opens a connection of its own (``scp``, ``sftp``,
``ftp``) a call inside ``as_user()`` runs as the login, in the login's home. It is absorbed
only in that shape (:func:`in_login_home`, :func:`from_login_home`): the transfer answered
success, the file is in the login's home alone, the login's, byte for byte, or the login's
bytes came back. Any other failure of those parts fails them under another name.

The host must have no ``default_dest_dir`` (unset, or ``.``, the home itself): with one, a
relative destination is owed under it, so the item refuses to start.

Homes are read once per item, the login's as its shell names it and every other from the
account database. Every fixture step runs through the cell's setup road
(``tests/conformance/_owned_files.py``), outside ``as_user()`` and outside every part; no
fixture call passes ``user=``.

WHAT THE ITEM REMOVES IS ITS OWN. Every name carries the worker and a token unique to the
test, and the item starts only where nothing is at any of them. The sweep at the end removes
what is at a name only once the transfer of that name was made (:attr:`Sender.armed`), and
never at the path of a file placed for a get: what placed it removes whatever the get left
there, once the host was searched, so a get that takes the file away or puts something in
its place fails its own part.

The domain is the bed's unix cells of the path domain with a user to name
(:func:`applicable_cell`). Bed venue only (``tests/conformance/_venue.py``,
``BED_ONLY_MODULES``): a hermetic cell's users are stand-ins with no home of their own,
which is why this is not in ``test_path_home_contract.py``, whose items run in both venues.
"""

import dataclasses
import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path, PurePath, PurePosixPath

import pytest

from otto.host.host import BaseHost
from otto.result import Result
from tests.conformance._entry import UNIX
from tests.conformance._halves import fresh_dir, login_home
from tests.conformance._identity import passing_directions, refused_on_console, root_target
from tests.conformance._known_failure import KnownFailure
from tests.conformance._options import (
    AS_USER_ROAD,
    USER_ROAD,
    fresh_token,
    named_targets,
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
    owned_file,
    present,
    remove_found,
    setup_host,
)
from tests.conformance._parts import Parts
from tests.conformance._path_domain import (
    Known,
    in_path_domain,
    known_item_failure,
    path_name,
    run_token,
)
from tests.conformance._resolved import ELEVATION, OWN_LOGIN, PROXY, ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._transfer import signs_in_for_itself
from tests.conformance._transferred import (
    Got,
    done_result,
    failed_result,
    failed_saying,
    judge_transferred,
    local_files,
    shape_pattern,
    succeeded,
    token_source,
    transfer_call,
    transfer_text,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

_LOG = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Named:
    """A user a transfer is for, and how the call says so."""

    user: str
    """The account's name."""

    road: str
    """:data:`~tests.conformance._options.USER_ROAD` or
    :data:`~tests.conformance._options.AS_USER_ROAD`."""

    reached_by: str
    """How the login reaches it (:attr:`~tests.conformance._resolved.Target.reached_by`)."""

    @property
    def prefix(self) -> str:
        """Before each of its part names."""
        return self.user if self.road == USER_ROAD else f"as-user/{self.user}"


def asked(resolved: ResolvedCell) -> "list[Named]":
    """Who is asked on *resolved*, in order: THE ONE LIST the item, its parts and its known
    failure read. The users are the ones the identity contract for transfers names."""
    targets = [target for target in named_targets(resolved) if proves_files(resolved, target)]
    root = root_target(resolved)
    by_user = [] if signs_in_for_itself(resolved.cell.transfer) else [*targets, root]
    return [
        Named(target.user, USER_ROAD, target.reached_by)
        for target in by_user
        if target is not None and not refused_on_console(resolved, target)
    ] + [
        Named(target.user, AS_USER_ROAD, target.reached_by)
        for target in targets
        if target.reached_by == OWN_LOGIN
    ]


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A unix host in the path domain (:func:`in_path_domain`), whose accounts are real, with
    a user to name."""
    return (
        in_path_domain(resolved)
        and resolved.family == UNIX
        and proves_files(resolved)
        and bool(asked(resolved))
    )


_ITEM = "test_a_relative_path_is_taken_from_the_named_user_s_home"

_AS_USER_HOME_ISSUE = "#2306"
"""The filed defect: over a transfer that opens a connection of its own, a ``put`` or a
``get`` inside ``as_user()`` runs as the login, in the login's home."""


def _as_user_parts(resolved: ResolvedCell) -> "tuple[str, ...]":
    """The parts asked inside ``as_user()`` on *resolved*."""
    return tuple(
        name
        for named in asked(resolved)
        if named.road == AS_USER_ROAD
        for name in subject_parts(named)
    )


_KNOWN: "dict[tuple[str, str], Known]" = {
    (_ITEM, transfer): Known(
        issue=_AS_USER_HOME_ISSUE,
        what=(
            f"inside as_user(), {transfer} takes a relative remote path from the login's home, "
            f"and moves the file as the login"
        ),
        parts=_as_user_parts,
    )
    for transfer in ("scp", "sftp", "ftp")
}


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The known break of *test_name* on *resolved*'s transfer backend, if there is one and
    the cell has a user to meet it with."""
    if not _as_user_parts(resolved):
        return None
    return known_item_failure(_KNOWN, resolved, test_name)


def subject_parts(named: Named) -> "list[str]":
    """The parts one user is asked."""
    return [f"{named.prefix}/put", f"{named.prefix}/get"]


def part_names(resolved: ResolvedCell) -> "list[str]":
    """Every part the item asks on *resolved*."""
    return [*(name for named in asked(resolved) for name in subject_parts(named)), "left-clean"]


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

    @property
    def of_login(self) -> PurePath:
        """The login's home."""
        return self.of[self.login]


async def read_homes(setup: BaseHost, resolved: ResolvedCell) -> Homes:
    """The homes of the login and of every account *resolved* declares, and which do not exist.

    Raises:
        OwnedFileError: the login's home does not exist, or that of a user asked who is not
            reached through a proxy, whose result alone is measured.
    """
    label, login = cell_label(resolved), resolved.login
    assert login is not None
    of = {login: await login_home(setup, resolved, label=label)}
    for target in resolved.targets:
        of[target.user] = await login_home(setup, resolved, label=label, user=target.user)
    missing = {user for user, home in of.items() if not await present(setup, resolved, home)}
    if login in missing:
        raise OwnedFileError(f"{label}: the login's home {of[login]} does not exist")
    for named in asked(resolved):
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
    """One put by ``Path()``, and everything at its name afterwards."""

    got: Got
    source: Path
    """The local file put, the key its result's per-file entry is under."""

    token: str
    landed: "tuple[Seen, ...]"
    """What :meth:`Sender.search` found at that name afterwards."""


@dataclasses.dataclass(frozen=True)
class Fetched:
    """One get by a bare name, and what it left, locally and on the host."""

    got: Got
    source: Path
    """The remote path asked for, relative, the key its result's per-file entry is under."""

    token: "str | None"
    """What the file of that name in the user's home holds; ``None`` where there is no home."""

    login_token: str
    """What the file of that name in the login's home holds."""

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
        self.places: "list[PurePath]" = list(
            dict.fromkeys(PurePosixPath(p) for p in (*homes.of.values(), scratch, "/"))
        )
        """Every directory searched for a name directly in it."""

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
        seen = []
        for one in await self._find([name]):
            regular = one.kind == FILE_KIND
            state = await file_state(self.setup, self.resolved, one.path) if regular else None
            seen.append(Seen(one.path, one.kind, state))
        return tuple(seen)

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

    async def sweep(self) -> "list[str]":
        """Removes what is at every armed name, but for the files placed for a get, then
        searches once more; why anything is still there, empty where nothing is. A name
        that cannot be searched for is reported and the others are still swept. Never
        raises."""
        if not self.armed:
            return []
        left: "list[str]" = []
        for name, placed in self.armed.items():
            found = await self._found_or_why([name], left)
            ours = [one for one in found if one.path not in placed]
            left += await remove_found(self.setup, self.resolved, ours)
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
    ) -> Result:
        """One transfer for *named*, by its road, its name armed with *placed* as it is made
        and not before: a switch that fails made no transfer. Only the transfer is inside
        ``as_user()``: the fixture's own steps may run on this very host."""

        async def made(user: "str | None") -> Result:
            self.armed[source.name] = placed
            return await transfer_call(self.host, verb, source, dest, user)

        if named.road == USER_ROAD:
            return await made(named.user)
        async with self.host.as_user(user=named.user):
            return await made(None)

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
        """A put of a new file *name* by ``Path()``, for *named*."""
        token = fresh_token()
        source = token_source(self.work, name, token)
        got = await self._call(named, "put", source, Path())
        return Sent(got, source, token, await self.search(name))

    async def get(self, named: Named, name: str) -> Fetched:
        """A get of *name* for *named*, with a file of that name in the login's home and,
        where it exists, another in the user's."""
        async with self.in_home(self.homes.login, name, removes_anything=True) as logins:
            if named.user in self.homes.missing:
                return await self._fetch(named, name, logins, None)
            async with self.in_home(named.user, name, removes_anything=True) as theirs:
                return await self._fetch(named, name, logins, theirs)

    async def _fetch(
        self, named: Named, name: str, logins: OwnedFile, theirs: "OwnedFile | None"
    ) -> Fetched:
        """The get itself, read locally and on the host while the files are still placed."""
        folder, source = fresh_dir(self.work, fresh_token()), Path(name)
        placed = (logins,) if theirs is None else (logins, theirs)
        paths = frozenset(PurePosixPath(file.path) for file in placed)
        got = await self._call(named, "get", source, folder, paths)
        return Fetched(
            got=got,
            source=source,
            token=None if theirs is None else theirs.token,
            login_token=logins.token,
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
    placed, and nothing else."""
    seen = {one.path: one.state for one in fetched.seen}
    return seen.keys() == {PurePosixPath(file.path) for file in fetched.placed} and all(
        holds_exactly(seen[PurePosixPath(file.path)], file.owner, file.token, file.mode)
        for file in fetched.placed
    )


def _brings_only(fetched: Fetched, token: str) -> bool:
    """Whether *fetched* answered success, left one local file, holding *token*'s bytes, and
    left the host as it was."""
    return (
        succeeded(fetched.got)
        and fetched.local == ((fetched.source.name, file_bytes(token)),)
        and _host_untouched(fetched)
    )


def in_login_home(sent: Sent, homes: Homes) -> bool:
    """Whether *sent* is the known break of a put inside ``as_user()``: it answered success
    and its file is in the login's home, the login's, and nowhere else."""
    return _lands_only(sent, homes.of_login, homes.login)


def from_login_home(fetched: Fetched) -> bool:
    """Whether *fetched* is the known break of a get inside ``as_user()``: it answered
    success and brought back the login's file."""
    return _brings_only(fetched, fetched.login_token)


def judge_put_home(sent: Sent, home: PurePath, user: str, label: str, what: str) -> None:
    """*sent* landed in *home*, *user*'s, byte for byte, and nowhere else."""
    judge_transferred(sent.got, label, what)
    assert _lands_only(sent, home, user), (
        f"{label}: {what} is owed one file, in {home}, owned by {user!r}, holding "
        f"{sent.token!r}; it left {list(sent.landed)}"
    )


def judge_get_home(fetched: Fetched, home: PurePath, label: str, what: str) -> None:
    """*fetched* is the file in *home*, byte for byte, and nothing beside it, and the host
    holds what it held."""
    judge_transferred(fetched.got, label, what)
    assert fetched.token is not None, f"{label}: {what}: no file was placed in {home}"
    login_s = " (the file in the login's home)" if from_login_home(fetched) else ""
    assert _brings_only(fetched, fetched.token), (
        f"{label}: {what} is owed {fetched.source} from {home}, holding {fetched.token!r}; it "
        f"brought back {list(fetched.local)}{login_s} and left on the host {list(fetched.seen)}"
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


async def ask(sender: Sender, named: Named, names: "tuple[str, str]", parts: Parts) -> None:
    """Both parts of *named*."""
    resolved, homes = sender.resolved, sender.homes
    label, user, home = cell_label(resolved), named.user, homes.of[named.user]
    no_home = user in homes.missing
    put_part, get_part = subject_parts(named)
    declared = expected_item_failure(resolved, _ITEM)
    breaks = frozenset() if declared is None else declared.raises.parts

    sent = await sender.put(named, names[0])
    what = f"a put by a relative path, {named.prefix}"
    with parts.bounded(put_part, put_part not in breaks or in_login_home(sent, homes)):
        if no_home:
            judge_put_no_home(sent, home, user, label, what)
        else:
            judge_put_home(sent, home, user, label, what)
    fetched = await sender.get(named, names[1])
    what = f"a get by a relative path, {named.prefix}"
    with parts.bounded(get_part, get_part not in breaks or from_login_home(fetched)):
        if no_home:
            judge_get_no_home(fetched, home, user, label, what)
        else:
            judge_get_home(fetched, home, label, what)


_ROAD_SAID = {USER_ROAD: "with user=", AS_USER_ROAD: "inside as_user()"}
_USER_SAID = {
    OWN_LOGIN: "each user with a login of their own",
    PROXY: "each user reached through a login proxy",
    ELEVATION: "root",
}
"""How the record names a road, and a user by how the login reaches them."""


def observable_of(users: "Sequence[Named]", missing: "frozenset[str]", transfer: str) -> str:
    """What a cell's record says it watched over *transfer*: the roads and the kinds of user
    in *users* (:func:`asked`) and no others, those whose home is *missing*
    (:attr:`Homes.missing`) apart. THE ONE STATEMENT of it."""

    def by_road(some: "list[Named]") -> str:
        return ", and ".join(
            f"{said} for "
            + " and ".join(
                dict.fromkeys(_USER_SAID[one.reached_by] for one in some if one.road == road)
            )
            for road, said in _ROAD_SAID.items()
            if any(one.road == road for one in some)
        )

    homed = [one for one in users if one.user not in missing]
    homeless = [one for one in users if one.user in missing]
    said = []
    if homed:
        said.append(f"whose home the file is in and whose it is, {by_road(homed)}")
    if homeless:
        said.append(
            f"how each fails today where the user's home does not exist, {by_road(homeless)}"
        )
    return (
        f"where put() and get() over `{transfer}` take a relative remote path from when a user "
        f"is named: {'; and '.join(said)}"
    )


@pytest.mark.observable(
    "where put() and get() over `{cell.transfer}` take a relative remote path from when a user "
    "is named -- which users, and whether with user=, inside as_user() or both, depends on "
    "whom the login reaches and on whether the transfer takes a user"
)
async def test_a_relative_path_is_taken_from_the_named_user_s_home(
    resolved_cell: ResolvedCell,
    remote_scratch: Path,
    transfer_work: Path,
    worker_id: str,
    note_observable: "Callable[[str], None]",
) -> None:
    """Each user's put by ``Path()`` lands in their home and get by a bare name reads it."""
    resolved = resolved_cell
    label, token = cell_label(resolved), run_token()
    users = asked(resolved)
    names = [names_for(worker_id, token, index) for index in range(len(users))]
    parts = Parts(label)
    async with resolved.open_host() as host, setup_host(host, resolved) as setup:
        refuse_default_dest_dir(host, label)
        homes = await read_homes(setup, resolved)
        note_observable(observable_of(users, homes.missing, resolved.cell.transfer))
        sender = Sender(host, resolved, setup, homes, remote_scratch, transfer_work)
        await sender.refuse_taken([name for pair in names for name in pair])
        try:
            for named, pair in zip(users, names, strict=True):
                await ask(sender, named, pair, parts)
        finally:
            left = await sender.sweep()
            if left:
                _LOG.error("%s: the item left %s", label, "; ".join(left))
        with parts.bounded("left-clean"):
            assert not left, f"{label}: the item left {'; '.join(left)}"
    assert parts.asked == part_names(resolved), f"{label}: asked {parts.asked}"
    parts.finish()


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.positive_control("transfer-path-relative-user")
async def test_control_a_file_in_the_login_s_home_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path, worker_id: str
) -> None:
    """The judges pass the user's own file in the user's home and refuse one in the login's
    home, in both, or of the login's; the login's bytes fetched; and, for a user with no
    home, another failure or a leftover. The files are planted as root: no transfer is
    made and no product is patched."""
    resolved = resolved_cell
    label, name = cell_label(resolved), path_name(worker_id, run_token(), "c")
    async with resolved.open_host() as host, setup_host(host, resolved) as setup:
        homes = await read_homes(setup, resolved)
        sender = Sender(host, resolved, setup, homes, remote_scratch, transfer_work)
        user = next((one.user for one in asked(resolved) if one.user not in homes.missing), None)
        if user is None:
            raise OwnedFileError(f"{label}: no user asked here has a home to plant a file in")
        source = Path(name)
        done = done_result(source)
        async with sender.in_home(user, name) as theirs:
            honest = Sent(done, source, theirs.token, await sender.search(name))
            async with sender.in_home(homes.login, name):
                both = dataclasses.replace(honest, landed=await sender.search(name))
        async with sender.in_home(homes.login, name) as logins:
            elsewhere = Sent(done, source, logins.token, await sender.search(name))
        home = Path(homes.of[user])
        async with owned_file(
            setup, resolved, home, owner=homes.login, mode=READABLE, name=name
        ) as disowned:
            not_theirs = Sent(done, source, disowned.token, await sender.search(name))
    puts = {
        "a file in the login's home": elsewhere,
        "a file in both homes": both,
        "a file of the login's in the user's home": not_theirs,
        "a file of other bytes": dataclasses.replace(honest, token=fresh_token()),
        "a file without its last byte": dataclasses.replace(
            honest, landed=tuple(_truncated(one) for one in honest.landed)
        ),
        "a put that left nothing": dataclasses.replace(honest, landed=()),
        "a put that reported failure": dataclasses.replace(
            honest, got=failed_result(source, f"{source}: Connection lost")
        ),
    }
    passed = await passing_directions(
        control_offers(honest, puts, homes.of[user], user, transfer_work, label)
    )
    assert not passed, f"{label}: the judges passed {passed}"


def _truncated(seen: Seen) -> Seen:
    """*seen* with its file's last byte lost: the newline a read's output drops, so only the
    size tells."""
    assert seen.state is not None
    return dataclasses.replace(
        seen, state=dataclasses.replace(seen.state, size=seen.state.size - 1)
    )


def control_offers(
    honest: Sent, puts: "dict[str, Sent]", home: PurePath, user: str, work: Path, label: str
) -> "dict[str, Callable[[], None]]":
    """The honest evidence judged, and every wrong offer the control makes: *puts*, and the
    gets and the failures of a user with no home, built here from *honest*'s name."""
    source = honest.source
    theirs = OwnedFile(Path(home / source.name), fresh_token(), user, READABLE)
    # Where the login's file is does not matter here, only that it is another path.
    logins = OwnedFile(Path("/login") / source.name, fresh_token(), "login", READABLE)

    def as_placed(*files: OwnedFile) -> "tuple[Seen, ...]":
        """What a search finds of *files*, each as it was placed."""
        return tuple(
            Seen(
                PurePosixPath(file.path),
                FILE_KIND,
                FileState(file.owner, file.mode, len(file_bytes(file.token)), file.token),
            )
            for file in files
        )

    stray = dataclasses.replace(theirs, path=Path("/stray") / source.name)

    def got(**held: bytes) -> Fetched:
        """A successful get that left *held* locally: the asked name's bytes as ``asked``."""
        folder = fresh_dir(work, fresh_token())
        for name, data in held.items():
            (folder / (source.name if name == "asked" else name)).write_bytes(data)
        both = (logins, theirs)
        return Fetched(
            honest.got,
            source,
            theirs.token,
            logins.token,
            local_files(folder),
            both,
            as_placed(*both),
        )

    owed = got(asked=file_bytes(theirs.token))
    gets = {
        "the login's bytes": got(asked=file_bytes(logins.token)),
        "a get that brought nothing": got(),
        "a get that brought another file too": got(asked=file_bytes(theirs.token), extra=b""),
        "a get that left a copy on the host": dataclasses.replace(
            owed, seen=as_placed(logins, theirs, stray)
        ),
        "a get that took the file away": dataclasses.replace(owed, seen=as_placed(logins)),
        "a get that replaced the file": dataclasses.replace(
            owed,
            seen=(*as_placed(logins), Seen(PurePosixPath(theirs.path), DIR_KIND, None)),
        ),
        "a get that reported failure": dataclasses.replace(
            owed, got=failed_result(source, f"{source}: Connection lost")
        ),
    }
    judge_put_home(honest, home, user, label, "the honest put")
    judge_get_home(owed, home, label, "the honest get")

    path = home / source.name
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
        logins.token,
        (),
        (logins,),
        as_placed(logins),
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
        "a failure that left a file": dataclasses.replace(no_get, local=owed.local),
        "a failure that left a file on the host": dataclasses.replace(
            no_get, seen=as_placed(logins, stray)
        ),
    }
    judge_put_no_home(no_put, home, user, label, "the measured put with no home")
    judge_get_no_home(no_get, home, user, label, "the measured get with no home")

    offers: "dict[str, Callable[[], None]]" = {}
    for what, sent in puts.items():
        offers[what] = lambda sent=sent: judge_put_home(sent, home, user, label, "c")
    for what, fetched in gets.items():
        offers[what] = lambda fetched=fetched: judge_get_home(fetched, home, label, "c")
    for what, sent in no_home_puts.items():
        offers[f"with no home, {what} of a put"] = lambda sent=sent: judge_put_no_home(
            sent, home, user, label, "c"
        )
    for what, fetched in no_home_gets.items():
        offers[f"with no home, {what} of a get"] = lambda fetched=fetched: judge_get_no_home(
            fetched, home, user, label, "c"
        )
    return offers
