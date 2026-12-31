"""The relative path contract for a named user and for a leg's login: its parts, judges and
control, on a modelled device.

The contract itself runs only on the bed (``tests/conformance/_venue.py``). Here a device
kept in memory, with accounts, their homes and one account whose home does not exist,
answers the fixture's commands and carries ``put`` and ``get``: an honest device passes the
item and its control, and a device that lands a file or reads one somewhere else, as
someone else, or fails another way than the known one fails the parts that judge it.
"""

import contextlib
import dataclasses
import functools
import itertools
import re
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path, PurePath, PurePosixPath
from typing import Any

import pytest

from otto.host import elevated_transfer
from otto.host.command_frame import command_value
from otto.host.errors import ConsoleError
from otto.host.identity import ROOT_LOGIN
from otto.result import CommandResult, Result, Results
from otto.utils import Status
from scripts.render_support_matrix import VOICE
from tests._fixtures.leg_cells import control_each, known_of_each, modelled_leg, run_each
from tests._fixtures.profiles import Cell
from tests.conformance import _halves, _identity, _owned_files, _transferred
from tests.conformance import test_path_home_user_console_contract as console_contract
from tests.conformance import test_path_home_user_contract as contract
from tests.conformance._entry import ALL_LEGS, leg_of
from tests.conformance._known_failure import (
    AS_USER_HOME_ISSUE,
    OWN_CREDENTIAL_TRANSFER_ISSUE,
    PROXIED_TRANSFER_ISSUE,
    TILDE_ISSUE,
)
from tests.conformance._mints import watch_mints
from tests.conformance._obligations import items_of, row_of
from tests.conformance._owned_files import LISTED, OwnedFileError
from tests.conformance._parts import NOT_THE_KNOWN, Parts, PartsFailed
from tests.conformance._resolved import ProxyUser, ResolvedCell, SudoFact
from tests.conformance._transferred import done_result, first_byte_changed
from tests.conformance._vocabulary import POSIX

# Its subject is the conformance suite's own plan and judges; the suite runs on one Python.
pytestmark = pytest.mark.interpreter_agnostic

_LOGIN, _OTHER, _PROXIED = "modelled", "modelled-other", "modelled-proxied"
_SCRATCH = "/modelled-scratch"
_NO_HOME = "/modelled-nonexistent"
_HOMES = {
    _LOGIN: "/home/modelled",
    _OTHER: "/home/modelled-other",
    _PROXIED: _NO_HOME,
    ROOT_LOGIN: "/root",
}
_AS_OTHER = f"as-user/{_OTHER}"
_STAGING = "/tmp/otto-xfer-x/hold"


@pytest.fixture(autouse=True)
def _watched() -> None:
    watch_mints()


@dataclasses.dataclass
class File:
    owner: str
    mode: int
    content: bytes


class Device:
    """A unix device in memory: accounts, their homes, and files by path.

    An honest ``put`` lands in the acting user's home, owned by them, and a ``get`` reads
    it there; for a user whose home does not exist both fail with the messages the bed
    measured. *lies* names, by part, how that transfer departs from it instead. A put's
    (:meth:`_copies` says where each leaves its files):

    - ``other-home``, and with ``-wrong-owner``, ``-wrong-bytes``, ``-truncated`` or
      ``-and-staging`` after it: it lands in the wrong account's home (the login's, or a
      :class:`LegHost`'s ``wrong``), as that account, or nearly so;
    - ``both``, ``scratch``, ``staging``, ``root-dir``, ``root-home``: it lands where owed
      and somewhere else too;
    - ``wrong-owner``, ``wrong-bytes``, ``truncated`` (its last byte lost), ``nothing``;
    - ``directory``, ``dangling``: a directory, or a link that leads nowhere, is at the name;
    - ``raises-after``: it lands, then raises.

    A get's: ``other-home``, with ``-extra-local`` or ``-leaves-copy``; ``wrong-bytes``,
    ``nothing``, ``extra`` (another file arrives too); ``leaves-copy`` (it also leaves the
    name in the scratch directory, whatever it answers), ``leaves-copy-raises`` (then it
    raises). To the file it read: ``rewrites``; and, with ``other-home-`` before them too,
    ``chowns``, ``chmods``, ``takes-away``, ``replaces-with-directory`` and
    ``replaces-with-link``. Of either: ``lost`` (a lost connection), ``raises``, and for a
    user with no home ``lands-anyway``, which fails as measured and leaves a file; ``refused``
    (otto's refusal on a console, raised), and ``refused-after``, raised once the transfer was
    made as the login.

    A path under ``~`` is its user's home too, honest, and a lie of the parts ``put-tilde``
    and ``get-tilde`` is any above; or ``bare-tilde`` (the put's bytes land in a file named
    ``~`` in the user's home), ``tilde-directory`` (the put makes a directory of that name
    there and lands in it), ``empty-tilde`` and ``cut-tilde`` (the call fails as for
    ``unexpanded``, with an empty file of that name left, or one short of a byte) and
    ``unexpanded`` (the ``~`` is sent as written and is not there:
    the call fails as :data:`_UNEXPANDED_SAID` words it for :attr:`carrier`).

    A fixture command sent inside ``as_user()`` is refused: the item's setup road must not
    be the switched session. *keeps* makes ``rm`` of a path holding it fail,
    :attr:`unsearchable` a search for that name alone, and :attr:`refuses_switch` the
    ``as_user()`` of that number, from 1.
    """

    name = "modelled"

    def __init__(self, lies: "dict[str, str] | None" = None, *, keeps: str = "") -> None:
        self.lies = lies or {}
        self.keeps = keeps
        self.carrier = "nc"
        self.homes = dict(_HOMES)
        self.files: "dict[str, File]" = {}
        self.made_dirs: "set[str]" = set()
        self.links: "set[str]" = set()
        self.removals: "list[str]" = []
        self.default_dest_dir = Path()
        self.unsearchable = ""
        self.refuses_switch = 0
        self.switches = 0
        self.scope: "str | None" = None
        self.asked: "list[str]" = []
        self.home_reads: "list[str]" = []

    # --- the fixture's commands --------------------------------------------

    async def run(self, command: str, **kwargs) -> Results:
        assert self.scope is None, f"a fixture command inside as_user(): {command!r}"
        if command == POSIX.whoami_command:
            assert not kwargs, f"the login asked who it is as another: {kwargs!r}"
            return Results.collect(items=[_answered(command, _LOGIN)])
        assert "user" not in kwargs, f"a fixture command naming a user: {command!r}"
        output, retcode = self._answer(command, bool(kwargs.get("sudo")))
        result = CommandResult(
            status=Status.Success if retcode == 0 else Status.Failed,
            output=output,
            command=command,
            retcode=retcode,
        )
        return Results.collect(items=[result])

    def _dirs(self) -> "set[str]":
        return {home for home in self.homes.values() if home != _NO_HOME} | {_SCRATCH, "/"}

    def _answer(self, command: str, elevated: bool) -> "tuple[str, int]":
        if entry := re.fullmatch(r"getent passwd (\S+)", command):
            self.home_reads.append(entry[1])
            home = self.homes.get(entry[1])
            return (f"{entry[1]}:x:7:7:A Name:{home}:/bin/sh", 0) if home else ("", 2)
        if command == POSIX.login_home_command:
            self.home_reads.append(_LOGIN)
            return self.homes[_LOGIN], 0
        assert elevated, f"an unelevated fixture command: {command!r}"
        words = shlex.split(command)
        if words[:2] == ["sh", "-c"]:
            return self._script(words[2])
        if there := re.fullmatch(r"test -e (\S+)", command):
            path = shlex.split(there[1])[0]
            return "", 0 if path in self.files or path in {*self._dirs(), *self.made_dirs} else 1
        if removed := re.fullmatch(r"rm (-rf )?(\S+)", command):
            return self._removed(shlex.split(removed[2])[0], whole=removed[1] is not None)
        if read := re.fullmatch(r"cat (\S+)", command):
            return command_value(self.files[shlex.split(read[1])[0]].content.decode()), 0
        if emptied := re.fullmatch(r"rmdir (\S+)", command):
            return self._emptied(shlex.split(emptied[1])[0])
        if stat := re.fullmatch(r"stat -c '%U %a( %s)?' (\S+)", command):
            file = self.files[shlex.split(stat[2])[0]]
            size = f" {len(file.content)}" if stat[1] else ""
            return f"{file.owner} {file.mode:o}{size}", 0
        raise AssertionError(f"a command the device does not model: {command!r}")

    def left(self) -> "list[str]":
        """Every path something is at, beyond the homes and the scratch directory."""
        return sorted([*self.files, *self.made_dirs, *self.links])

    def _removed(self, path: str, *, whole: bool) -> "tuple[str, int]":
        self.removals.append(path)
        refused = ("rm: cannot remove", 1)
        if self.keeps and self.keeps in path:
            return refused
        if path in self.made_dirs:
            if not whole:
                return refused
            self.made_dirs.remove(path)
            return "", 0
        if path in self.links:
            self.links.remove(path)
            return "", 0
        return ("", 0) if self.files.pop(path, None) or whole else refused

    def _emptied(self, path: str) -> "tuple[str, int]":
        self.removals.append(path)
        if path not in self.made_dirs or any(held.startswith(f"{path}/") for held in self.files):
            return "rmdir: failed to remove", 1
        self.made_dirs.remove(path)
        return "", 0

    def _found(self, directories: "list[str]", names: "list[str]") -> "list[str]":
        """What the search answers: ``<kind> <path>`` for each name in one of
        *directories*, as they are spelled, and at any depth under ``/tmp``."""
        spelled = {f"{d}/{n}".replace("//", "/"): f"{d}/{n}" for d in directories for n in names}
        lines = []
        for kind, paths in (("f", self.files), ("d", self.made_dirs), ("l", self.links)):
            for path in paths:
                if path in spelled:
                    lines.append(f"{kind} {spelled[path]}")
                if path.startswith("/tmp/") and PurePosixPath(path).name in names:
                    lines.append(f"{kind} {path}")
        return lines

    def _script(self, script: str) -> "tuple[str, int]":
        if created := re.fullmatch(r"umask 077 && set -C && echo (\S+) > (\S+)", script):
            if created[2] in self.files:
                return f"sh: {created[2]}: cannot overwrite existing file", 2
            self.files[created[2]] = File(ROOT_LOGIN, 0o600, f"{created[1]}\n".encode())
            return "", 0
        if owned := re.fullmatch(r"chown (\S+) (\S+) && chmod (\d+) \S+", script):
            file = self.files[owned[2]]
            file.owner, file.mode = owned[1], int(owned[3], 8)
            return "", 0
        if asked := re.match(r"for d in (.+?); do for n in (.+?); do ", script):
            directories, names = shlex.split(asked[1]), shlex.split(asked[2])
            if names == [self.unsearchable]:
                return "find: modelled fault", 1
            found = self._found(directories, names)
            return "\n".join([*found, LISTED]), 0
        raise AssertionError(f"a script the device does not model: {script!r}")

    # --- the product -------------------------------------------------------

    @contextlib.asynccontextmanager
    async def as_user(self, *, user: str):
        assert self.scope is None
        self.switches += 1
        if self.switches == self.refuses_switch:
            raise RuntimeError("modelled refused switch")
        self.scope = user
        try:
            yield self
        finally:
            self.scope = None

    def _acting(
        self, verb: str, user: "str | None", leg: "LegHost | None", *, tilde: bool = False
    ) -> "tuple[str, str, str]":
        """Who the call is as, whom a wrong road makes it, and how it departs from honest."""
        prefix = user if user is not None else f"as-user/{self.scope}"
        if leg is not None:
            assert user is None, "a leg is asked naming no user"
            assert self.scope is None, "a leg is asked outside as_user()"
            prefix = f"{leg.leg}/login"
            verb += "-tilde" if tilde else ""
        self.asked.append(f"{prefix}/{verb}")
        lie = self.lies.get(f"{prefix}/{verb}", "")
        if lie == "raises":
            raise RuntimeError("modelled fault")
        if lie == "refused":
            raise _refusal(user or self.scope)
        self.attempted()
        if leg is not None:
            return leg.login, leg.wrong, lie
        account = user or self.scope
        assert account is not None, "the item names a user in every transfer of the cell's host"
        return account, _LOGIN, lie

    def attempted(self) -> None:
        """Called at each transfer; a test makes something happen on the device then."""

    def _copies(
        self, account: str, wrong: str, lie: str, data: bytes
    ) -> "list[tuple[str, str, bytes]]":
        """Each file a put told *lie* leaves: its directory, owner and bytes."""
        owed = (self.homes[account], account, data)
        others = (self.homes[wrong], wrong, data)
        return {
            "": [owed],
            "raises-after": [owed],
            "other-home": [others],
            "refused-after": [others],
            "other-home-wrong-owner": [(others[0], account, data)],
            "other-home-wrong-bytes": [(*others[:2], first_byte_changed(data))],
            "other-home-truncated": [(*others[:2], data[:-1])],
            "other-home-and-staging": [others, (_STAGING, _LOGIN, data)],
            "both": [owed, others],
            "scratch": [owed, (_SCRATCH, account, data)],
            "staging": [owed, (_STAGING, _LOGIN, data)],
            "root-dir": [owed, ("", account, data)],
            "root-home": [owed, (self.homes[ROOT_LOGIN], account, data)],
            "wrong-owner": [(owed[0], wrong, data)],
            "wrong-bytes": [(*owed[:2], first_byte_changed(data))],
            "truncated": [(*owed[:2], data[:-1])],
            "nothing": [],
            "tilde-directory": [(f"{owed[0]}/~", account, data)],
        }[lie]

    async def put(
        self, src: Path, dest: Path, *, user=None, show_progress=True, leg=None
    ) -> Result:
        assert dest == Path() or (dest == Path("~") and leg is not None)
        account, wrong, lie = self._acting("put", user, leg, tilde=dest == Path("~"))
        data, home = src.read_bytes(), self.homes[account]
        if lie in ("unexpanded", "empty-tilde", "cut-tilde"):
            if lie != "unexpanded":
                held = b"" if lie == "empty-tilde" else data[:-1]
                self.files[f"{home}/~"] = File(account, 0o644, held)
            said = _UNEXPANDED_SAID[self.carrier, "put"].format(source=src, path=dest / src.name)
            return _transferred.failed_result(src, said)
        if lie == "lost":
            return _transferred.failed_result(src, f"{src}: Connection lost")
        if home == _NO_HOME:
            if lie:
                left = _STAGING if lie == "staging" else _SCRATCH
                self.files[f"{left}/{src.name}"] = File(_LOGIN, 0o644, data)
            if lie == "scratch":
                return done_result(src)
            return _transferred.failed_result(
                src,
                f"{src}: uploaded, but writing it into {home} as '{account}' failed: "
                f"sh: 1: cannot create {home}/{src.name}: Directory nonexistent",
            )
        if lie in ("directory", "dangling"):
            (self.made_dirs if lie == "directory" else self.links).add(f"{home}/{src.name}")
            return done_result(src)
        if lie == "bare-tilde":
            self.files[f"{home}/~"] = File(account, 0o644, data)
            return done_result(src)
        if lie == "tilde-directory":
            self.made_dirs.add(f"{home}/~")
        for directory, owner, held in self._copies(account, wrong, lie, data):
            self.files[f"{directory}/{src.name}"] = File(owner, 0o644, held)
        if lie == "raises-after":
            raise RuntimeError("modelled fault")
        if lie == "refused-after":
            raise _refusal(account)
        return done_result(src)

    async def get(
        self, src: Path, dest: Path, *, user=None, show_progress=True, leg=None
    ) -> Result:
        assert not src.is_absolute()
        account, wrong, lie = self._acting("get", user, leg, tilde=src.parent == Path("~"))
        if lie == "unexpanded":
            said = _UNEXPANDED_SAID[self.carrier, "get"].format(path=src)
            return _transferred.failed_result(src, said)
        home = self.homes[wrong if lie.startswith("other-home") else account]
        if lie == "lost":
            return _transferred.failed_result(src, f"{src}: Connection lost")
        if "leaves-copy" in lie:
            self.files[f"{_SCRATCH}/{src.name}"] = File(account, 0o644, b"")
        if lie == "leaves-copy-raises":
            raise RuntimeError("modelled fault")
        if lie == "nothing":
            return done_result(src)
        if home == _NO_HOME:
            if lie == "lands-anyway":
                (dest / src.name).write_bytes(b"")
            path = f"{home}/{src.name}"
            return _transferred.failed_result(
                src, f"{path}: copying it as '{account}' failed: {path} is not a regular file"
            )
        read = self.files[f"{home}/{src.name}"]
        (dest / src.name).write_bytes(
            first_byte_changed(read.content) if lie == "wrong-bytes" else read.content
        )
        if lie in ("extra", "other-home-extra-local"):
            (dest / "extra").write_bytes(b"")
        self._altered(f"{home}/{src.name}", lie)
        if lie == "refused-after":
            raise _refusal(account)
        return done_result(src)

    def _altered(self, path: str, lie: str) -> None:
        """Does to the file at *path*, which a get has read, what *lie* says."""
        file = self.files[path]
        if lie == "rewrites":
            file.content = first_byte_changed(file.content)
        if lie.endswith("chowns"):
            file.owner = _PROXIED
        if lie.endswith("chmods"):
            file.mode = 0o600
        became = lie.removeprefix("other-home-")
        if became == "takes-away" or became.startswith("replaces-with-"):
            del self.files[path]
        if became == "replaces-with-directory":
            self.made_dirs.add(path)
        if became == "replaces-with-link":
            self.links.add(path)


def _refusal(user: "str | None") -> ConsoleError:
    """otto's refusal of a transfer as *user* on a console."""
    return ConsoleError(
        f"modelled: console is single-client; a transfer runs on its one session as "
        f"{_LOGIN!r}, so it cannot run as {user!r}"
    )


def _answered(command: str, output: str) -> CommandResult:
    return CommandResult(status=Status.Success, output=output, command=command, retcode=0)


class LegHost:
    """One leg's own host on *device*: its terminal is *login*'s, and a transfer naming no
    user is theirs, or where a lie says so *wrong*'s. It carries nothing else: every fixture
    command but who-am-I, answered as *terminal_as*, belongs on the setup road."""

    name = "modelled-leg"

    def __init__(self, device: Device, leg: str, login: str, wrong: str) -> None:
        self.device, self.leg, self.login, self.wrong = device, leg, login, wrong
        self.terminal_as = login
        self.default_dest_dir = Path()

    async def run(self, command: str, **kwargs) -> Results:
        assert (command, kwargs) == (POSIX.whoami_command, {}), f"on a leg: {command!r}"
        return Results.collect(items=[_answered(command, self.terminal_as)])

    async def put(self, src: Path, dest: Path, **kwargs) -> Result:
        return await self.device.put(src, dest, leg=self, **kwargs)

    async def get(self, src: Path, dest: Path, **kwargs) -> Result:
        return await self.device.get(src, dest, leg=self, **kwargs)


def _with_legs(
    device: "Device | None" = None,
    transfer: str = "nc",
    prepared: "Callable[[LegHost], None]" = lambda _host: None,
) -> ResolvedCell:
    """:func:`_cell` with the legs the bed gives such a cell: the second user's login reached
    through the login and through two accounts, and, over ``ftp``, the login whose transfer
    signs in as the second user. *prepared* is given each leg's host as it is opened."""
    base = _cell(device, transfer)
    if device is not None:
        device.carrier = transfer

    def leg(name: str, login: str, wrong: str) -> ResolvedCell:
        @contextlib.asynccontextmanager
        async def opener():
            assert device is not None, "a table test opens no host"
            host = LegHost(device, name, login, wrong)
            prepared(host)
            yield host

        return modelled_leg(base, name, opener, middle=_PROXIED)

    return dataclasses.replace(
        base,
        proxied=leg("proxied", _OTHER, _LOGIN),
        chained=leg("chained", _OTHER, _LOGIN),
        own_credential=leg("own-credential", _LOGIN, _OTHER) if transfer == "ftp" else None,
    )


def _leg(device: Device, name: str, transfer: str = "nc", **options: Any) -> ResolvedCell:
    """That leg of :func:`_with_legs`, the cell of an item of its own."""
    found = leg_of(_with_legs(device, transfer, **options), name)
    assert found is not None
    return found


def _cell(device: "Device | None" = None, transfer: str = "nc", **facts) -> ResolvedCell:
    """A bed GNU ``ssh`` cell over *transfer* whose login may elevate, with a user of its own
    login and one reached through a proxy, opened on *device*; *facts* replaced."""

    @contextlib.asynccontextmanager
    async def opener():
        assert device is not None, "a table test opens no host"
        yield device

    base = ResolvedCell(
        cell=Cell("modelled", "ssh", transfer),
        kind="bed-unix",
        open_host=opener,
        remote_scratch=lambda _tmp: Path(_SCRATCH),
        vocabulary=POSIX,
        family="unix",
        login=_LOGIN,
        switch_user=_OTHER,
        switch_user_direct=True,
        switch_user_sudo=SudoFact(True, False, True),
        proxy_users=(ProxyUser(login=_PROXIED, proxy="modelled-proxy", via=_LOGIN),),
        login_sudo=SudoFact(False, True, True),
    )
    return dataclasses.replace(base, **facts)


def _items(resolved: ResolvedCell) -> "list[tuple[Any, ResolvedCell]]":
    """The items of *resolved*, each by its contract: the relative path row's, and the console's
    refusals'."""
    named = "transfer-path-relative-user"
    rows = ((contract, named), (console_contract, f"{named}-console-refused"))
    return [(module, cell) for module, row in rows for cell in items_of(row_of(row), [resolved])]


def _part_names(resolved: ResolvedCell) -> "list[str]":
    """Every part the items of *resolved* ask."""
    names: "list[str]" = []
    for module, cell in _items(resolved):
        asked = contract.console_refused(cell) if module is console_contract else None
        names += contract.part_names(contract.asked(cell) if asked is None else asked)[:-1]
    return [*names, "left-clean"]


def _known(resolved: ResolvedCell):
    """What the items of *resolved* are expected to fail by, together."""
    return known_of_each(
        module.expected_item_failure(cell, module._ITEM) for module, cell in _items(resolved)
    )


async def _item(
    resolved: ResolvedCell, work: Path, noted: "Callable[[str], None]" = lambda _said: None
) -> None:
    """Every item of *resolved* (:func:`_items`), or the one of a leg."""
    run = {
        contract: contract.test_a_relative_path_is_taken_from_the_named_user_s_home,
        console_contract: (
            console_contract.test_a_console_refuses_a_relative_path_inside_a_users_block
        ),
    }
    scratch = Path(_SCRATCH)
    items = _items(resolved)
    assert items, "the cell has no item"
    await run_each(
        functools.partial(run[module], cell, scratch, work, "master", noted)
        for module, cell in items
    )


async def _control(resolved: ResolvedCell, work: Path) -> None:
    """Every control of *resolved*, each beside its item (:func:`_items`)."""
    run = {
        contract: contract.test_control_a_file_in_the_login_s_home_is_refused,
        console_contract: (
            console_contract.test_control_a_placed_file_or_another_accounts_refusal_is_refused
        ),
    }
    await control_each(
        functools.partial(run[module], cell, Path(_SCRATCH), work, "master")
        for module, cell in _items(resolved)
    )


async def _failed_parts(resolved: ResolvedCell, work: Path) -> "frozenset[str]":
    with pytest.raises(PartsFailed) as failed:
        await _item(resolved, work)
    return failed.value.parts


def _today() -> "dict[str, str]":
    """What scp, sftp and ftp do today inside ``as_user()``."""
    return dict.fromkeys(_AS_USER_PARTS, "other-home")


def _today_on_legs(transfer: str) -> "dict[str, str]":
    """What *transfer* does today on a cell with legs."""
    by_tilde = {
        part: "unexpanded" if part in _unexpanded(transfer) else "other-home"
        for part in _by_tilde(transfer)
    }
    if transfer == "nc":
        return by_tilde
    return {**_today(), **dict.fromkeys(_leg_parts(transfer), "other-home"), **by_tilde}


_UNEXPANDED_SAID = contract.UNEXPANDED_SAID


def _unexpanded(transfer: str) -> "list[str]":
    """The parts by ``~`` that fail so over *transfer*; the others land in the other home."""
    return [
        part
        for part in _by_tilde(transfer)
        if (transfer, part.rsplit("/", 1)[1].removesuffix("-tilde")) in _UNEXPANDED_SAID
    ]


# --------------------------------------------------------------------------
# What is asked, and what is expected to fail
# --------------------------------------------------------------------------

_USER_PARTS = [
    f"{user}/{verb}" for user in (_OTHER, _PROXIED, ROOT_LOGIN) for verb in ("put", "get")
]
_AS_USER_PARTS = [f"{_AS_OTHER}/put", f"{_AS_OTHER}/get"]
_REFUSED_PARTS = [f"{part}/refused" for part in _AS_USER_PARTS]
"""The same on a console, where the calls owe a refusal."""


def _leg_parts(transfer: str) -> "list[str]":
    legs = ["proxied", "chained", *(["own-credential"] if transfer == "ftp" else [])]
    return [f"{leg}/login/{verb}" for leg in legs for verb in ("put", "get")]


def _all_leg_parts(transfer: str) -> "list[str]":
    """:func:`_leg_parts` with each leg's parts by ``~`` after its own."""
    legs = [part.removesuffix("/put") for part in _leg_parts(transfer) if part.endswith("/put")]
    verbs = ("put", "get", "put-tilde", "get-tilde")
    return [f"{leg}/{verb}" for leg in legs for verb in verbs]


def test_each_target_is_asked_by_user_and_an_own_login_inside_as_user_too():
    assert _part_names(_cell()) == [*_USER_PARTS, *_AS_USER_PARTS, "left-clean"]


def test_a_transfer_that_signs_in_for_itself_is_asked_inside_as_user_only():
    assert _part_names(_cell(transfer="ftp")) == [*_AS_USER_PARTS, "left-clean"]


@pytest.mark.parametrize("transfer", ["scp", "sftp", "nc", "ftp"])
def test_each_leg_s_login_is_asked_naming_no_user(transfer):
    named = [] if transfer == "ftp" else _USER_PARTS
    resolved = _with_legs(transfer=transfer)
    assert _part_names(resolved) == [
        *named,
        *_AS_USER_PARTS,
        *_all_leg_parts(transfer),
        "left-clean",
    ]
    legs = ["proxied", "chained", *(["own-credential"] if transfer == "ftp" else [])]
    for (_module, item), leg in zip(_items(resolved), ["", *legs], strict=True):
        assert item.leg == leg
        assert all(one.prefix == f"{leg}/login" for one in contract.asked(item) if leg)


@pytest.mark.parametrize("transfer", ["scp", "sftp", "nc", "ftp"])
def test_each_leg_s_login_is_expected_to_fail_by_its_own_defect(transfer):
    known = _known(_with_legs(transfer=transfer))
    assert known is not None
    # nc runs on the leg's own session, so only its paths by ~ fail.
    connects = [] if transfer == "nc" else [*_AS_USER_PARTS, *_leg_parts(transfer)]
    assert known.raises.parts == {*connects, *_by_tilde(transfer)}
    of_a_leg = [] if transfer == "nc" else [PROXIED_TRANSFER_ISSUE]
    of_a_leg += [] if transfer == "ftp" else [TILDE_ISSUE]
    own = [OWN_CREDENTIAL_TRANSFER_ISSUE] if transfer == "ftp" else []
    issues = [*([] if transfer == "nc" else [AS_USER_HOME_ISSUE]), *of_a_leg, *of_a_leg, *own]
    assert re.findall(r"#(\d+)", known.reason) == [str(issue) for issue in issues]


def test_the_page_names_the_defects_the_contract_declares():
    declared: "set[str]" = set()
    for transfer in ("scp", "sftp", "nc", "ftp"):
        known = _known(_with_legs(transfer=transfer))
        assert known is not None
        declared |= set(re.findall(r"#(\d+)", known.reason))
    defects = VOICE["transfer-path-relative-user"].defects
    assert {str(defect.issue) for defect in defects} == declared


def test_a_console_is_not_asked_by_user_what_it_refuses_and_owes_the_refusal_inside_as_user():
    console = _cell(cell=Cell("modelled", "console", "scp"))
    assert _part_names(console) == [*_USER_PARTS[2:], *_REFUSED_PARTS, "left-clean"]
    named = dataclasses.replace(console, root_by_name=True)
    assert _part_names(named) == [*_USER_PARTS[2:4], *_REFUSED_PARTS, "left-clean"]
    (block,) = contract.console_refused(console)
    assert block.prefix == _AS_OTHER
    assert block.refusal == _identity.console_refusal(console, _OTHER)


@pytest.mark.parametrize("transfer", ["scp", "sftp", "ftp"])
@pytest.mark.asyncio
async def test_on_a_console_today_s_result_inside_as_user_is_what_the_declaration_absorbs(
    transfer, tmp_path
):
    device = Device(_today())
    resolved = _cell(device, transfer, cell=Cell("modelled", "console", transfer))
    known = _known(resolved)
    assert known is not None
    assert known.raises.parts == set(_REFUSED_PARTS)
    with pytest.raises(known.raises):
        await _item(resolved, tmp_path)
    assert device.left() == []


@pytest.mark.parametrize("transfer", ["scp", "sftp", "ftp"])
@pytest.mark.asyncio
async def test_on_a_console_a_refusal_inside_as_user_passes(transfer, tmp_path):
    device = Device(dict.fromkeys(_AS_USER_PARTS, "refused"))
    await _item(_cell(device, transfer, cell=Cell("modelled", "console", transfer)), tmp_path)
    assert device.left() == []


@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.parametrize("lie", ["", "refused-after", "lost", "wrong-bytes", "nothing"])
@pytest.mark.asyncio
async def test_on_a_console_another_result_inside_as_user_is_not_absorbed(lie, verb, tmp_path):
    """The user's own home (what any other term owes), a refusal of a call that moved the
    file, a lost connection, and a call that moved something else."""
    device = Device({**_today(), f"{_AS_OTHER}/{verb}": lie})
    failed = await _failed_parts(_cell(device, "scp", cell=_CONSOLE), tmp_path)
    part = f"{_AS_OTHER}/{verb}/refused"
    assert failed == {*_REFUSED_PARTS} - {part} | {f"{part}{NOT_THE_KNOWN}"}
    assert device.left() == []


class _Entries(Device):
    """A device whose transfers inside ``as_user()`` answer success and move the file, their
    per-file entries *entries*: ``missing``, ``failed``, ``skipped`` or ``surplus``."""

    def __init__(self, entries: str) -> None:
        super().__init__(_today())
        self.entries = entries

    def _told(self, src: Path, got: Result) -> Result:
        if self.scope is None:
            return got
        entry = got.value[src]
        changed = {
            "missing": {},
            "failed": {src: dataclasses.replace(entry, status=Status.Error)},
            "skipped": {src: dataclasses.replace(entry, status=Status.Skipped)},
            "surplus": {src: entry, Path("another"): entry},
        }[self.entries]
        return dataclasses.replace(got, value=changed)

    async def put(self, src: Path, dest: Path, **kwargs) -> Result:
        return self._told(src, await super().put(src, dest, **kwargs))

    async def get(self, src: Path, dest: Path, **kwargs) -> Result:
        return self._told(src, await super().get(src, dest, **kwargs))


@pytest.mark.parametrize("term", ["ssh", "console"])
@pytest.mark.parametrize("entries", ["missing", "failed", "skipped", "surplus"])
@pytest.mark.asyncio
async def test_a_file_moved_as_the_login_with_another_entry_is_not_absorbed(
    entries, term, tmp_path
):
    device = _Entries(entries)
    resolved = _cell(device, "scp", cell=Cell("modelled", term, "scp"))
    failed = await _failed_parts(resolved, tmp_path)
    parts = _REFUSED_PARTS if term == "console" else _AS_USER_PARTS
    assert failed == {f"{part}{NOT_THE_KNOWN}" for part in parts}
    assert device.left() == []


@pytest.mark.asyncio
async def test_a_refusal_returned_and_not_raised_fails_the_item_as_itself(tmp_path):
    class Returns(Device):
        async def put(self, src: Path, dest: Path, **kwargs) -> Any:
            try:
                return await super().put(src, dest, **kwargs)
            except ConsoleError as refused:
                return refused

    device = Returns(dict.fromkeys(_AS_USER_PARTS, "refused"))
    with pytest.raises(TypeError, match="returned ConsoleError"):
        await _item(_cell(device, "scp", cell=_CONSOLE), tmp_path)
    assert device.left() == []


@pytest.mark.asyncio
async def test_a_refusal_no_part_owes_fails_the_item_as_itself(tmp_path):
    device = Device({f"{_AS_OTHER}/put": "refused"})
    with pytest.raises(ConsoleError):
        await _item(_cell(device), tmp_path)
    assert device.left() == []


@pytest.mark.parametrize("transfer", ["scp", "ftp"])
@pytest.mark.asyncio
async def test_the_control_plants_the_refused_form_on_a_console(transfer, tmp_path, monkeypatch):
    cell = Cell("modelled", "console", transfer)
    device = Device()
    await _control(_cell(device, transfer, cell=cell), tmp_path)
    assert (device.asked, device.left()) == ([], [])
    for judge, offer in (
        ("judge_refusal", "that answered success where a refusal is owed"),
        ("judge_nothing_left", "refused, whose file is there"),
    ):
        with monkeypatch.context() as lax:
            lax.setattr(_identity, judge, lambda *_args, **_kwargs: None)
            with pytest.raises(AssertionError, match="the judges passed") as failed:
                await _control(_cell(Device(), transfer, cell=cell), tmp_path)
        for verb in ("put", "get"):
            assert f"'a {verb} {offer}'" in str(failed.value)


def test_the_domain_is_the_path_domain_s_unix_cells_with_a_user_to_ask(monkeypatch):
    monkeypatch.setattr(contract, "in_path_domain", lambda resolved: True)
    assert contract.applicable_cell(_cell())
    console = _cell(cell=_CONSOLE)
    assert console_contract.applicable_cell(console)
    assert not console_contract.applicable_cell(_cell())
    assert not console_contract.applicable_cell(dataclasses.replace(console, switch_user=None))
    legs = _with_legs()
    assert legs.proxied is not None
    assert contract.applicable_cell(legs.proxied)
    assert not console_contract.applicable_cell(dataclasses.replace(legs.proxied, cell=_CONSOLE))
    alone = {"switch_user": None, "proxy_users": (), "login_sudo": None}
    assert not contract.applicable_cell(_cell(**alone))
    assert not contract.applicable_cell(_cell(family="embedded"))
    assert not contract.applicable_cell(_cell(login_stand_in=True))
    monkeypatch.setattr(contract, "in_path_domain", lambda resolved: False)
    assert not contract.applicable_cell(_cell())


@pytest.mark.parametrize("transfer", ["scp", "sftp", "ftp"])
def test_only_the_as_user_parts_are_expected_to_fail_and_only_over_these(transfer):
    known = contract.expected_item_failure(_cell(transfer=transfer), contract._ITEM)
    assert known is not None
    assert known.raises.parts == set(_AS_USER_PARTS)
    assert f"#{AS_USER_HOME_ISSUE}" in known.reason


def test_nothing_else_is_expected_to_fail():
    assert contract.expected_item_failure(_cell(), contract._ITEM) is None
    assert contract.expected_item_failure(_cell(transfer="scp"), "test_control_x") is None
    alone = _cell(transfer="scp", switch_user=None)
    assert contract.expected_item_failure(alone, contract._ITEM) is None


# --------------------------------------------------------------------------
# What the item's record says it watched
# --------------------------------------------------------------------------

_CONSOLE = Cell("modelled", "console", "scp")


@pytest.mark.parametrize(
    ("transfer", "facts", "proxied_home"),
    [
        ("scp", {}, _NO_HOME),
        ("sftp", {}, _NO_HOME),
        ("nc", {}, _NO_HOME),
        ("ftp", {}, _NO_HOME),
        ("nc", {}, "/home/modelled-proxied"),
        ("nc", {"proxy_users": ()}, _NO_HOME),
        ("nc", {"login_sudo": None}, _NO_HOME),
        ("nc", {"switch_user": None}, _NO_HOME),
        ("nc", {"switch_user": None, "login_sudo": None}, _NO_HOME),
        ("scp", {"cell": _CONSOLE}, _NO_HOME),
    ],
)
@pytest.mark.asyncio
async def test_the_record_names_each_road_and_case_judged_and_no_other(
    transfer, facts, proxied_home, tmp_path, monkeypatch
):
    """Held against the parts the item itself judged on the cell."""
    kept: "list[Parts]" = []

    class Kept(Parts):
        def __init__(self, label: str) -> None:
            super().__init__(label)
            kept.append(self)

    monkeypatch.setattr(contract, "Parts", Kept)
    on_console = facts.get("cell") == _CONSOLE
    device = Device(dict.fromkeys(_AS_USER_PARTS, "refused") if on_console else None)
    device.homes[_PROXIED] = proxied_home
    noted: "list[str]" = []
    await _item(_cell(device, transfer, **facts), tmp_path, noted.append)
    said = "; ".join(noted)
    judged = [name for parts in kept for name in parts.asked]
    puts = {name.partition("/put")[0] for name in judged if name.endswith(("/put", "/put/refused"))}
    named = {
        "is refused": on_console,
        "with user=": bool(puts - {_AS_OTHER}),
        "inside as_user()": _AS_OTHER in puts,
        "a login of their own": bool(puts & {_OTHER, _AS_OTHER}),
        "a login proxy": _PROXIED in puts,
        "root": ROOT_LOGIN in puts,
        "does not exist": _PROXIED in puts and proxied_home == _NO_HOME,
        "whose home the file is in": bool(puts - {_PROXIED}) or proxied_home != _NO_HOME,
    }
    assert {phrase: phrase in said for phrase in named} == named, said
    assert f"`{transfer}`" in said


@pytest.mark.parametrize("transfer", ["scp", "nc", "ftp"])
@pytest.mark.asyncio
async def test_the_record_names_each_leg_judged_and_no_other(transfer, tmp_path):
    noted: "list[str]" = []
    await _item(_with_legs(Device(), transfer), tmp_path, noted.append)
    plain, *of_legs = noted
    assert len(of_legs) == (3 if transfer == "ftp" else 2)
    said = "; ".join(of_legs)
    assert plain == contract.observable_of(
        contract.asked(_cell(transfer=transfer)), frozenset({_PROXIED}), transfer
    )
    for phrase, asked_here in {
        "naming no user for a login reached through another account": True,
        "naming no user for a login reached through two other accounts": True,
        "naming no user for a login whose transfer signs in as another account": transfer == "ftp",
    }.items():
        assert (phrase in said) is asked_here, said
        assert phrase not in plain


def _said(transfer: str) -> str:
    resolved = _cell(transfer=transfer)
    return contract.observable_of(contract.asked(resolved), frozenset({_PROXIED}), transfer)


@pytest.mark.parametrize("transfer", ["scp", "sftp", "nc"])
def test_the_record_of_a_cell_asked_everything(transfer):
    assert _said(transfer) == (
        f"where put() and get() over `{transfer}` take a relative remote path from: "
        "whose home the file is in and whose it is, with user= for each user with a "
        "login of their own and root, and inside as_user() for each user with a login of their "
        "own; and how each fails today where the user's home does not exist, with user= for each "
        "user reached through a login proxy"
    )


def test_the_record_of_an_ftp_cell_names_as_user_alone():
    assert _said("ftp") == (
        "where put() and get() over `ftp` take a relative remote path from: "
        "whose home the file is in and whose it is, inside as_user() for each user with "
        "a login of their own"
    )


# --------------------------------------------------------------------------
# The item, on modelled devices
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_item_passes_on_an_honest_device_and_leaves_nothing(tmp_path):
    device = Device()
    await _item(_cell(device), tmp_path)
    assert device.asked == [*_USER_PARTS, *_AS_USER_PARTS]
    assert device.left() == []


@pytest.mark.parametrize("transfer", ["scp", "nc", "ftp"])
@pytest.mark.asyncio
async def test_the_item_passes_with_its_legs_on_an_honest_device(transfer, tmp_path):
    device = Device()
    resolved = _with_legs(device, transfer)
    await _item(resolved, tmp_path)
    assert [*device.asked, "left-clean"] == _part_names(resolved)
    assert device.left() == []


@pytest.mark.parametrize("leg", ["", *ALL_LEGS])
@pytest.mark.asyncio
async def test_each_item_reads_every_home_once(leg, tmp_path):
    """Root's too on a leg that does not reach it, and a leg's login's from the database: the
    road its files are placed by is another account's shell."""
    device = Device()
    resolved = _with_legs(device, "ftp")
    if leg:
        found = leg_of(resolved, leg)
        assert found is not None
        resolved = dataclasses.replace(found, login_sudo=None)
        assert ROOT_LOGIN not in {target.user for target in resolved.targets}
    else:
        resolved = _cell(device)
    await _item(resolved, tmp_path)
    assert sorted(device.home_reads) == sorted(_HOMES)


@pytest.mark.parametrize("transfer", ["scp", "sftp", "ftp"])
@pytest.mark.asyncio
async def test_today_s_result_inside_as_user_is_what_the_declaration_absorbs(transfer, tmp_path):
    device = Device(_today())
    resolved = _cell(device, transfer)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(known.raises):
        await _item(resolved, tmp_path)
    assert device.left() == []


@pytest.mark.parametrize("transfer", ["scp", "sftp", "nc", "ftp"])
@pytest.mark.asyncio
async def test_today_s_result_on_the_legs_is_what_the_declaration_absorbs(transfer, tmp_path):
    device = Device(_today_on_legs(transfer))
    resolved = _with_legs(device, transfer)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(known.raises):
        await _item(resolved, tmp_path)
    assert device.left() == []


def _by_tilde(transfer: str) -> "list[str]":
    return [part for part in _all_leg_parts(transfer) if part.endswith("-tilde")]


@pytest.mark.parametrize(
    ("transfer", "verb", "lie"),
    [
        *itertools.product(("scp", "sftp", "nc", "ftp"), ("put", "get"), ("nothing", "lost")),
        *((transfer, verb, "other-home") for transfer, verb in _UNEXPANDED_SAID),
    ],
)
@pytest.mark.asyncio
async def test_another_failure_of_a_path_under_tilde_is_not_absorbed(transfer, verb, lie, tmp_path):
    """Nor is the other defect's: a file in the other account's home where the ``~`` is sent as
    written."""
    part = f"proxied/login/{verb}-tilde"
    today = _today_on_legs(transfer)
    device = Device({**today, part: lie})
    failed = await _failed_parts(_with_legs(device, transfer), tmp_path)
    assert failed == set(today) - {part} | {part + NOT_THE_KNOWN}
    assert device.left() == []


@pytest.mark.parametrize("lie", ["bare-tilde", "tilde-directory", "empty-tilde", "cut-tilde"])
@pytest.mark.asyncio
async def test_a_tilde_no_shell_expanded_fails_the_put_and_what_it_left_is_removed(lie, tmp_path):
    device = Device({"proxied/login/put-tilde": lie})
    with pytest.raises(PartsFailed) as failed:
        await _item(_with_legs(device), tmp_path)
    assert failed.value.parts == {"proxied/login/put-tilde" + NOT_THE_KNOWN}
    assert "/home/modelled-other/~" in str(failed.value)
    assert device.left() == []


@pytest.mark.asyncio
async def test_a_get_of_a_tilde_no_shell_expanded_fails_its_part(tmp_path):
    device = Device({"chained/login/get-tilde": "unexpanded"})
    assert await _failed_parts(_with_legs(device), tmp_path) == {"chained/login/get-tilde"}
    assert device.left() == []


@pytest.mark.parametrize("held", ["file", "directory"])
@pytest.mark.asyncio
async def test_what_is_already_named_tilde_is_refused_before_anything_is_sent(held, tmp_path):
    """An unexpanded put would write over a file of that name, or land in a directory of it:
    the item asks no put at all, and what was there is as it was."""
    device = Device({"proxied/login/put-tilde": "bare-tilde"})
    there = "/home/modelled-other/~"
    if held == "file":
        device.files[there] = File(_OTHER, 0o644, b"theirs\n")
    else:
        device.made_dirs.add(there)
    with pytest.raises(OwnedFileError, match=r"/~'\] already there, where a put by an unexpanded"):
        await _item(_leg(device, "proxied"), tmp_path)
    assert device.asked == []
    assert device.left() == [there]
    assert there not in device.removals
    if held == "file":
        assert device.files[there] == File(_OTHER, 0o644, b"theirs\n")


@pytest.mark.asyncio
async def test_what_is_named_tilde_by_the_time_of_the_put_stops_it(tmp_path):
    """It came after the item looked and before the put: nothing says whose it is, so the put
    is not made, and it stays."""
    there = "/home/modelled-other/~"

    class Shared(Device):
        def attempted(self) -> None:
            if self.asked[-1] == "proxied/login/get":
                self.files[there] = File(_OTHER, 0o644, b"another\n")

    device = Shared()
    with pytest.raises(OwnedFileError, match=r"/~'\] already there"):
        await _item(_with_legs(device), tmp_path)
    assert "proxied/login/put-tilde" not in device.asked
    assert device.left() == [there]


@pytest.mark.asyncio
async def test_what_is_named_tilde_does_not_stop_an_item_that_asks_no_put_by_it(tmp_path):
    device = Device()
    device.files["/home/modelled-other/~"] = File(_OTHER, 0o644, b"theirs\n")
    await _item(_cell(device), tmp_path)


@pytest.mark.parametrize(
    ("transfer", "verb", "said"),
    [
        ("nc", "put", ("status 1", "status 2")),
        ("nc", "put", (" (two attempts were made)", "")),
        ("nc", "put", ("attempts were made)", "attempts were made); and more")),
        ("nc", "get", ("rc=1", "rc=2")),
        ("nc", "get", ("bound the transfer", "bound the transfer; and more")),
        ("scp", "put", ("No such file or directory", "No such file or directory (else)")),
        ("sftp", "get", ("No such file", "No such file or access")),
    ],
)
def test_an_unexpanded_path_is_known_by_the_whole_measured_message_alone(transfer, verb, said):
    key, name = Path("/there/n") if verb == "put" else Path("~/n"), "n"
    measured = _UNEXPANDED_SAID[transfer, verb].format(source=key, path=f"~/{name}")
    old, new = said
    assert old in measured

    def known(text: str) -> bool:
        return contract.sent_unexpanded(
            _transferred.failed_result(key, text), transfer, verb, key, name
        )

    assert known(measured)
    assert not known(measured.replace(old, new))
    beside = _transferred.failed_result(key, measured)
    beside.value[Path("beside")] = beside.value[key]
    assert not contract.sent_unexpanded(beside, transfer, verb, key, name)
    whole = _transferred.failed_result(key, measured)
    for text in ("", f"{measured}; and closing the session failed", "closing the session failed"):
        more = dataclasses.replace(whole, msg=text)
        assert not contract.sent_unexpanded(more, transfer, verb, key, name), text


@pytest.mark.parametrize("held", ["file", "directory"])
@pytest.mark.asyncio
async def test_what_another_item_named_tilde_meanwhile_is_left_alone(held, tmp_path):
    """Another item on the host shares the name: its file has other bytes, and its file keeps
    the directory from being empty, which is reported."""
    there = "/home/modelled-other/~"

    class Shared(Device):
        def attempted(self) -> None:
            if self.asked[-1] != "chained/login/get-tilde":
                return
            path = there if held == "file" else f"{there}/another"
            self.files[path] = File(_OTHER, 0o644, b"another\n")

    lies = {} if held == "file" else {"chained/login/put-tilde": "tilde-directory"}
    device = Shared(lies)
    resolved = _with_legs(device)
    if lies:
        broken = {part + NOT_THE_KNOWN for part in lies}
        assert await _failed_parts(resolved, tmp_path) == {*broken, "left-clean"}
        assert device.left() == sorted([there, f"{there}/another"])
    else:
        await _item(resolved, tmp_path)
        assert device.left() == [there]


@pytest.mark.asyncio
async def test_a_missing_account_fails_naming_the_command(tmp_path):
    device = Device()
    resolved = dataclasses.replace(
        _cell(device), server_refused_users=("modelled-bare",), cell=Cell("test1", "ssh", "nc")
    )
    with pytest.raises(OwnedFileError, match='vagrant provision test1 --provision-with "common'):
        await _item(resolved, tmp_path)
    assert device.asked == []


@pytest.mark.asyncio
async def test_the_home_of_a_user_the_server_refuses_is_searched_and_never_asked(tmp_path):
    device = Device()
    device.homes["modelled-bare"] = "/home/modelled-bare"
    resolved = dataclasses.replace(_cell(device), server_refused_users=("modelled-bare",))
    assert _part_names(resolved) == _part_names(_cell())
    await _item(resolved, tmp_path)
    assert "modelled-bare" in device.home_reads


@pytest.mark.parametrize("fixed", _all_leg_parts("ftp"))
@pytest.mark.asyncio
async def test_one_leg_s_half_fixed_is_no_longer_the_expected_failure(fixed, tmp_path):
    lies = _today_on_legs("ftp")
    del lies[fixed]
    failed = await _failed_parts(_with_legs(Device(lies), "ftp"), tmp_path)
    assert failed == {*_AS_USER_PARTS, *_all_leg_parts("ftp")} - {fixed}


@pytest.mark.asyncio
async def test_a_transfer_with_no_declaration_fails_the_same_parts_as_itself(tmp_path):
    assert await _failed_parts(_cell(Device(_today())), tmp_path) == set(_AS_USER_PARTS)


@pytest.mark.parametrize(
    "prefix", [_AS_OTHER, "proxied/login", "chained/login", "own-credential/login"]
)
@pytest.mark.parametrize(
    ("verb", "lie"),
    [
        ("put", "both"),
        ("put", "scratch"),
        ("put", "root-home"),
        ("put", "wrong-owner"),
        ("put", "wrong-bytes"),
        ("put", "nothing"),
        ("put", "lost"),
        ("put", "other-home-wrong-owner"),
        ("put", "other-home-wrong-bytes"),
        ("put", "other-home-truncated"),
        ("put", "other-home-and-staging"),
        ("get", "other-home-extra-local"),
        ("get", "other-home-leaves-copy"),
        ("get", "other-home-chowns"),
        ("get", "other-home-chmods"),
        ("get", "other-home-takes-away"),
        ("get", "other-home-replaces-with-directory"),
        ("get", "other-home-replaces-with-link"),
        ("get", "wrong-bytes"),
        ("get", "nothing"),
        ("get", "extra"),
        ("get", "lost"),
    ],
)
@pytest.mark.asyncio
async def test_another_failure_of_a_declared_part_is_not_absorbed(prefix, verb, lie, tmp_path):
    part = f"{prefix}/{verb}"
    device = Device({**_today_on_legs("ftp"), part: lie})
    resolved = _with_legs(device, "ftp")
    known = _known(resolved)
    assert known is not None
    failed = await _failed_parts(resolved, tmp_path)
    assert failed == known.raises.parts - {part} | {part + NOT_THE_KNOWN}
    assert device.left() == []


@pytest.mark.asyncio
async def test_one_half_fixed_is_no_longer_the_expected_failure(tmp_path):
    resolved = _cell(Device({f"{_AS_OTHER}/put": "other-home"}), "scp")
    assert await _failed_parts(resolved, tmp_path) == {f"{_AS_OTHER}/put"}


_WRONG_PUTS = [
    "other-home",
    "both",
    "scratch",
    "staging",
    "root-dir",
    "wrong-owner",
    "wrong-bytes",
    "truncated",
    "nothing",
    "directory",
    "dangling",
    "lost",
]
_WRONG_GETS = [
    "other-home",
    "wrong-bytes",
    "nothing",
    "extra",
    "leaves-copy",
    "rewrites",
    "chowns",
    "chmods",
    "takes-away",
    "replaces-with-directory",
    "replaces-with-link",
    "lost",
]


@pytest.mark.parametrize(
    "prefix", [_OTHER, ROOT_LOGIN, _AS_OTHER, "proxied/login", "chained/login"]
)
@pytest.mark.parametrize(
    ("verb", "lie"),
    [*(("put", lie) for lie in _WRONG_PUTS), *(("get", lie) for lie in _WRONG_GETS)],
)
@pytest.mark.asyncio
async def test_each_wrong_transfer_fails_its_own_part_and_no_other(prefix, verb, lie, tmp_path):
    device = Device({f"{prefix}/{verb}": lie})
    assert await _failed_parts(_with_legs(device), tmp_path) == {f"{prefix}/{verb}"}
    assert device.left() == []


@pytest.mark.parametrize(
    ("verb", "lie"),
    [
        ("put", "lands-anyway"),
        ("put", "staging"),
        ("put", "lost"),
        ("put", "scratch"),
        ("get", "leaves-copy"),
        ("get", "lands-anyway"),
        ("get", "lost"),
        ("get", "nothing"),
        ("get", "other-home"),
    ],
)
@pytest.mark.asyncio
async def test_a_user_with_no_home_fails_as_measured_and_leaves_nothing(verb, lie, tmp_path):
    device = Device({f"{_PROXIED}/{verb}": lie})
    assert await _failed_parts(_cell(device), tmp_path) == {f"{_PROXIED}/{verb}"}
    assert device.left() == []


@pytest.mark.asyncio
async def test_a_proxied_user_whose_home_exists_is_owed_it(tmp_path):
    device = Device()
    device.homes[_PROXIED] = "/home/modelled-proxied"
    await _item(_cell(device), tmp_path)
    device = Device({f"{_PROXIED}/put": "other-home"})
    device.homes[_PROXIED] = "/home/modelled-proxied"
    (tmp_path / "again").mkdir()
    assert await _failed_parts(_cell(device), tmp_path / "again") == {f"{_PROXIED}/put"}


@pytest.mark.asyncio
async def test_no_result_is_assumed_for_another_user_with_no_home(tmp_path):
    device = Device()
    device.homes[_OTHER] = _NO_HOME
    with pytest.raises(OwnedFileError, match="no result is measured"):
        await _item(_cell(device), tmp_path)
    assert device.asked == []


@pytest.mark.asyncio
async def test_what_cannot_be_removed_fails_left_clean_beside_the_other_parts(tmp_path):
    device = Device({f"{_OTHER}/put": "scratch"}, keeps=_SCRATCH)
    parts = await _failed_parts(_cell(device), tmp_path)
    assert parts == {f"{_OTHER}/put", "left-clean"}


@pytest.mark.parametrize("wheres", [["proxied/login"], [_OTHER, "chained/login"]])
@pytest.mark.asyncio
async def test_what_a_leg_leaves_fails_left_clean_beside_what_the_cell_s_host_left(
    wheres, tmp_path
):
    device = Device({f"{where}/put": "scratch" for where in wheres}, keeps=_SCRATCH)
    with pytest.raises(PartsFailed) as failed:
        await _item(_with_legs(device), tmp_path)
    assert failed.value.parts == {*(f"{where}/put" for where in wheres), "left-clean"}
    assert len(device.left()) == len(wheres)
    for path in device.left():
        assert f"{path} is still there" in str(failed.value)


@pytest.mark.asyncio
async def test_a_copy_in_an_unasked_account_s_home_is_found_and_removed(tmp_path):
    """Over ``ftp`` root is asked nothing, and its home is searched all the same."""
    device = Device({**_today(), f"{_AS_OTHER}/put": "root-home"})
    parts = await _failed_parts(_cell(device, "ftp"), tmp_path)
    assert parts == {f"{_AS_OTHER}/put{NOT_THE_KNOWN}", f"{_AS_OTHER}/get"}
    assert device.left() == []


@pytest.mark.asyncio
async def test_a_put_that_lands_and_then_raises_is_swept(tmp_path):
    device = Device({f"{_OTHER}/put": "raises-after"})
    with pytest.raises(RuntimeError, match="modelled fault"):
        await _item(_cell(device), tmp_path)
    assert device.removals == [f"{_HOMES[_OTHER]}/{_one_name(device)}"]
    assert device.left() == []


@pytest.mark.parametrize(
    "part",
    [
        *(f"{prefix}/get" for prefix in (_OTHER, _AS_OTHER, "proxied/login", "chained/login")),
        "proxied/login/put",
    ],
)
@pytest.mark.asyncio
async def test_a_transfer_that_leaves_a_copy_and_then_raises_is_swept(part, tmp_path):
    device = Device({part: "leaves-copy-raises" if part.endswith("/get") else "raises-after"})
    with pytest.raises(RuntimeError, match="modelled fault"):
        await _item(_with_legs(device), tmp_path)
    assert device.asked[-1] == part
    assert device.left() == []


def _before_the_sweep(monkeypatch, happens: "Callable[[contract.Sender], None]") -> None:
    """Has *happens* called with the item's sender as its sweep starts."""
    sweep = contract.Sender.sweep

    async def swept(sender: contract.Sender) -> "list[str]":
        happens(sender)
        return await sweep(sender)

    monkeypatch.setattr(contract.Sender, "sweep", swept)


@pytest.mark.parametrize(("switch", "verb"), [(1, "put"), (2, "get")])
@pytest.mark.asyncio
async def test_a_switch_that_fails_arms_no_name(switch, verb, tmp_path, monkeypatch):
    """The transfer inside it was never made, so a file another put at its name since the item
    started is not the item's to remove."""
    monkeypatch.setattr(contract, "run_token", lambda: "0a1b2c")
    names = dict(zip(("put", "get"), contract.names_for("master", "0a1b2c", 3), strict=True))
    device = Device()
    device.refuses_switch = switch
    others = f"{_HOMES[ROOT_LOGIN]}/{names[verb]}"
    device.attempted = lambda: device.files.update({others: File(ROOT_LOGIN, 0o600, b"theirs\n")})
    armed: "list[str]" = []
    _before_the_sweep(monkeypatch, lambda sender: armed.extend(sender.armed))
    with pytest.raises(RuntimeError, match="modelled refused switch"):
        await _item(_cell(device), tmp_path)
    assert armed, "the transfers made before it are armed"
    assert names[verb] not in armed
    assert device.left() == [others]


@pytest.mark.asyncio
async def test_a_name_the_sweep_cannot_search_for_does_not_stop_it(tmp_path, monkeypatch):
    monkeypatch.setattr(contract, "run_token", lambda: "0a1b2c")
    first = contract.names_for("master", "0a1b2c", 0)[0]
    device = Device({f"{_OTHER}/put": "scratch", f"{ROOT_LOGIN}/put": "scratch"})
    _before_the_sweep(monkeypatch, lambda _sender: setattr(device, "unsearchable", first))
    with pytest.raises(PartsFailed) as failed:
        await _item(_cell(device), tmp_path)
    assert failed.value.parts == {f"{_OTHER}/put", f"{ROOT_LOGIN}/put", "left-clean"}
    assert f"could not search for ['{first}']" in str(failed.value)
    assert f"{_SCRATCH}/{first} is still there" in str(failed.value)
    assert device.left() == sorted(f"{home}/{first}" for home in (_HOMES[_OTHER], _SCRATCH))


def _one_name(device: Device) -> str:
    return PurePosixPath(device.removals[0]).name


@pytest.mark.asyncio
async def test_a_file_at_a_name_never_attempted_is_not_removed(tmp_path, monkeypatch):
    """Another's file, there since the item started, at the name of a transfer that was never
    made: the first one raised."""
    monkeypatch.setattr(contract, "run_token", lambda: "0a1b2c")
    device = Device({f"{_OTHER}/put": "raises-after"})
    others = f"{_HOMES[ROOT_LOGIN]}/{contract.names_for('master', '0a1b2c', 2)[0]}"
    device.attempted = lambda: device.files.update({others: File(ROOT_LOGIN, 0o600, b"theirs\n")})
    with pytest.raises(RuntimeError, match="modelled fault"):
        await _item(_cell(device), tmp_path)
    assert device.left() == [others]


@pytest.mark.asyncio
async def test_a_get_s_own_file_is_removed_by_what_placed_it_and_never_by_the_sweep(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(contract, "run_token", lambda: "0a1b2c")
    placed = f"{_HOMES[_LOGIN]}/{contract.names_for('master', '0a1b2c', 0)[1]}"
    device = Device(keeps=placed)
    with pytest.raises(OwnedFileError):
        await _item(_cell(device), tmp_path)
    assert device.removals.count(placed) == 1
    assert device.left() == [placed]


@pytest.mark.parametrize("destination", ["/srv", "sub", "~"])
@pytest.mark.asyncio
async def test_a_host_with_a_default_dest_dir_is_refused_before_anything_is_sent(
    destination, tmp_path
):
    device = Device()
    device.default_dest_dir = Path(destination)
    with pytest.raises(OwnedFileError, match="default_dest_dir"):
        await _item(_cell(device), tmp_path)
    assert device.asked == []


@pytest.mark.asyncio
async def test_a_leg_s_host_with_a_default_dest_dir_is_refused_before_it_is_asked(tmp_path):
    def prepared(host: LegHost) -> None:
        host.default_dest_dir = Path("/srv")

    device = Device()
    with pytest.raises(OwnedFileError, match="default_dest_dir"):
        await _item(_leg(device, "proxied", prepared=prepared), tmp_path)
    assert device.asked == []
    assert device.left() == []


@pytest.mark.asyncio
async def test_an_own_credential_leg_whose_terminal_took_the_credential_fails_as_itself(tmp_path):
    """Its transfer and its terminal would be one account's, so the leg would prove nothing."""

    def prepared(host: LegHost) -> None:
        if host.leg == "own-credential":
            host.terminal_as = _OTHER

    device = Device(_today_on_legs("ftp"))
    with pytest.raises(OwnedFileError, match="the leg's own terminal must answer as"):
        await _item(_with_legs(device, "ftp", prepared), tmp_path)
    assert not any(part.startswith("own-credential") for part in device.asked)
    assert device.left() == []


@pytest.mark.parametrize("transfer", ["scp", "nc", "ftp"])
@pytest.mark.parametrize("leg", ["proxied", "chained"])
@pytest.mark.asyncio
async def test_a_path_leg_whose_proxy_was_skipped_fails_as_itself(leg, transfer, tmp_path):
    """Its terminal is the account it connected as, and so are its transfers: the result the
    declaration holds, from a login that was never the leg's."""

    def prepared(host: LegHost) -> None:
        if host.leg == leg:
            host.terminal_as = _LOGIN

    lies = {
        **_today_on_legs(transfer),
        **{f"{leg}/login/{v}": "other-home" for v in ("put", "get")},
    }
    device = Device(lies)
    with pytest.raises(OwnedFileError, match="the leg's own terminal must answer as"):
        await _item(_with_legs(device, transfer, prepared), tmp_path)
    assert not any(part.startswith(leg) for part in device.asked)
    assert device.left() == []


@pytest.mark.parametrize(
    ("leg", "facts", "part"),
    [
        ("proxied", {"transfer_login": "modelled-stranger"}, "proxied/login"),
        ("own_credential", {"transfer_login": "modelled-stranger"}, "own-credential/login"),
    ],
)
@pytest.mark.asyncio
async def test_an_account_whose_home_was_not_read_is_refused_before_anything_is_sent(
    leg, facts, part, tmp_path
):
    """The one a wrong road would take the path from."""
    device = Device()
    resolved = _with_legs(device, "ftp")
    stranger = dataclasses.replace(getattr(resolved, leg), **facts)
    resolved = dataclasses.replace(resolved, **{leg: stranger})
    with pytest.raises(OwnedFileError, match=rf"{part} is about \['modelled-stranger'\]"):
        await _item(getattr(resolved, leg), tmp_path)
    assert device.asked == []
    assert device.left() == []


@pytest.mark.asyncio
async def test_a_name_a_leg_would_use_is_refused_before_anything_is_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(contract, "run_token", lambda: "0a1b2c")
    device = Device()
    resolved = _leg(device, "chained")
    last = len(contract.asked(resolved)) - 1
    taken = f"{_HOMES[_OTHER]}/{contract.names_for('master', '0a1b2c', last)[1]}"
    device.files[taken] = File(ROOT_LOGIN, 0o600, b"not ours\n")
    with pytest.raises(OwnedFileError, match="already there"):
        await _item(resolved, tmp_path)
    assert device.asked == []
    assert device.left() == [taken]


@pytest.mark.asyncio
async def test_a_transfer_that_raises_fails_the_item_as_itself_and_is_swept(tmp_path):
    device = Device({f"{ROOT_LOGIN}/get": "raises"})
    with pytest.raises(RuntimeError, match="modelled fault"):
        await _item(_cell(device), tmp_path)
    assert device.left() == []


@pytest.mark.parametrize("kind", ["file", "directory", "dangling link"])
@pytest.mark.parametrize("where", [_HOMES[ROOT_LOGIN], "", _SCRATCH, _STAGING])
@pytest.mark.asyncio
async def test_a_name_already_taken_is_refused_and_never_removed(
    where, kind, tmp_path, monkeypatch
):
    """The item refuses to start on it: a path it did not create is not its to remove."""
    monkeypatch.setattr(contract, "run_token", lambda: "0a1b2c")
    device = Device()
    taken = f"{where}/{contract.names_for('master', '0a1b2c', 1)[0]}"
    if kind == "file":
        device.files[taken] = File(ROOT_LOGIN, 0o600, b"not ours\n")
    else:
        (device.made_dirs if kind == "directory" else device.links).add(taken)
    with pytest.raises(OwnedFileError, match="already there"):
        await _item(_cell(device), tmp_path)
    assert device.asked == []
    assert device.left() == [taken]


# --------------------------------------------------------------------------
# The control
# --------------------------------------------------------------------------


@pytest.mark.parametrize("built", [_cell, _with_legs])
@pytest.mark.parametrize("transfer", ["nc", "ftp"])
@pytest.mark.asyncio
async def test_the_control_passes_on_an_honest_device(transfer, built, tmp_path):
    device = Device()
    await _control(built(device, transfer), tmp_path)
    assert device.asked == [], "the control plants its files and makes no transfer"
    assert device.left() == []


@pytest.mark.parametrize(
    ("transfer", "cases"),
    [
        ("nc", [(_OTHER, _LOGIN)] * 3),
        ("ftp", [(_OTHER, _LOGIN)] * 3 + [(_LOGIN, _OTHER)]),
    ],
)
def test_each_item_s_control_plants_its_own_user_s_files(transfer, cases):
    """The cell's, the proxied leg's and the chained leg's alike, though the accounts are the
    same: a leg's control stands for no other's."""
    planted = [
        contract.control_case(contract.asked(cell), frozenset({_PROXIED}))
        for _module, cell in _items(_with_legs(transfer=transfer))
    ]
    assert [(one.user, one.instead) for one in planted if one is not None] == cases


@pytest.mark.parametrize("leg", ["", *ALL_LEGS])
@pytest.mark.asyncio
async def test_each_item_s_control_can_fail(leg, tmp_path, monkeypatch):
    monkeypatch.setattr(contract, "judge_get_home", lambda *args, **kwargs: None)
    device = Device()
    resolved = _leg(device, leg, "ftp") if leg else _cell(device, "ftp")
    with pytest.raises(AssertionError, match="the other account's bytes"):
        await _control(resolved, tmp_path)


@pytest.mark.parametrize(
    ("leg", "transfer", "bound", "offer"),
    [
        ("", "scp", "in_other_home", "a put in both homes, taken for the known break"),
        ("", "scp", "from_other_home", "a get of the user's bytes, taken for the known break"),
        ("proxied", "scp", "in_other_home", "a put in the user's home, taken for"),
        ("proxied", "scp", "sent_unexpanded", "a success, taken for a put of a ~ sent as written"),
        ("chained", "nc", "sent_unexpanded", "the same and more, taken for a get of a ~"),
    ],
)
@pytest.mark.asyncio
async def test_a_known_break_s_bound_made_lax_is_caught_by_the_control(
    leg, transfer, bound, offer, tmp_path, monkeypatch
):
    monkeypatch.setattr(contract, bound, lambda *args, **kwargs: True)
    device = Device()
    resolved = _leg(device, leg, transfer) if leg else _cell(device, transfer)
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _control(resolved, tmp_path)
    assert offer in str(failed.value)


@pytest.mark.asyncio
async def test_a_planted_file_that_vanishes_under_the_control_fails_it(tmp_path, monkeypatch):
    """The control makes no transfer, so nothing it plants may be gone at its removal."""
    device = Device()
    search = contract.Sender.search

    async def searched(sender: contract.Sender, name: str) -> "tuple[contract.Seen, ...]":
        seen = await search(sender, name)
        device.files.clear()
        return seen

    monkeypatch.setattr(contract.Sender, "search", searched)
    with pytest.raises(OwnedFileError, match="answered 1"):
        await _control(_cell(device), tmp_path)


@pytest.mark.asyncio
async def test_the_control_says_so_where_no_asked_user_has_a_home(tmp_path):
    alone = _cell(Device(), switch_user=None, login_sudo=None)
    assert _part_names(alone) == [*_USER_PARTS[2:4], "left-clean"]
    with pytest.raises(OwnedFileError, match="no user asked here has a home"):
        await _control(alone, tmp_path)


@pytest.mark.parametrize(
    "judge",
    ["judge_put_home", "judge_get_home", "judge_put_no_home", "judge_get_no_home"],
)
@pytest.mark.asyncio
async def test_each_judge_made_lax_lets_its_wrong_offers_through_the_control(
    judge, monkeypatch, tmp_path
):
    def lax(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(contract, judge, lax)
    with pytest.raises(AssertionError, match="the judges passed"):
        await _control(_cell(Device()), tmp_path)


# --------------------------------------------------------------------------
# What the shared fixtures gained
# --------------------------------------------------------------------------


class _Answers:
    """A host that answers every command with one output and status."""

    def __init__(self, output: str, retcode: int = 0) -> None:
        self.output, self.retcode = output, retcode

    async def run(self, command: str, **kwargs) -> Results:
        status = Status.Success if self.retcode == 0 else Status.Failed
        return Results.collect(
            items=[
                CommandResult(
                    status=status, output=self.output, command=command, retcode=self.retcode
                )
            ]
        )


@pytest.mark.asyncio
async def test_a_user_s_home_is_the_account_database_s_sixth_field():
    host: Any = _Answers("mysql:x:114:119:MySQL Server,,,:/nonexistent:/bin/false")
    home = await _halves.login_home(host, _cell(), label="c", user="mysql")
    assert home == PurePosixPath("/nonexistent")


@pytest.mark.parametrize(
    ("output", "retcode"),
    [
        ("", 2),
        ("", 0),
        ("other:x:1:1::/home/other:/bin/sh", 0),
        ("mysql:x:1:1::/home/mysql", 0),
        ("mysql:x:1:1::relative:/bin/sh", 0),
        ("mysql:x:1:1:::/bin/sh", 0),
    ],
)
@pytest.mark.asyncio
async def test_any_other_answer_names_no_home(output, retcode):
    host: Any = _Answers(output, retcode)
    with pytest.raises(AssertionError):
        await _halves.login_home(host, _cell(), label="c", user="mysql")


class _Shell:
    """A host whose elevated ``run`` is a real ``sh`` on this machine."""

    async def run(self, command: str, **kwargs) -> Results:
        assert kwargs == {"sudo": True}
        ran = subprocess.run(  # noqa: ASYNC221 - a unit test's own short command
            ["sh", "-c", command], capture_output=True, text=True, check=False
        )
        status = Status.Success if ran.returncode == 0 else Status.Failed
        result = CommandResult(
            status=status, output=command_value(ran.stdout), command=command, retcode=ran.returncode
        )
        return Results.collect(items=[result])


def _search(host: Any, names: "list[str]", places: "list[PurePath]", under: PurePath) -> Any:
    return _owned_files.found_names(host, _cell(), names, directories=places, under=under)


@pytest.mark.asyncio
async def test_a_real_shell_finds_every_kind_at_the_names_and_removes_only_that(tmp_path):
    shell: Any = _Shell()
    one, two, missing = tmp_path / "one", tmp_path / "a home", tmp_path / "missing"
    under, deep = tmp_path / "staging", tmp_path / "staging" / "x" / "hold"
    for directory in (one, two, deep):
        directory.mkdir(parents=True)
    for kept in (two / "b", two / "other", deep / "a", under / "ab"):
        kept.write_text("x")
    (one / "a").symlink_to(tmp_path / "gone")
    (one / "b").mkdir()
    (one / "b" / "within").write_text("x")
    names, places = ["a", "b"], [one, missing, two, under]
    found = await _search(shell, names, places, under)
    assert [(one.path, one.kind) for one in found] == [
        (two / "b", "f"),
        (one / "a", "l"),
        (one / "b", "d"),
        (deep / "a", "f"),
    ]
    assert await _owned_files.remove_found(shell, _cell(), found) == []
    assert await _search(shell, names, places, under) == []
    assert (two / "other").exists()
    assert (under / "ab").exists()


def _listed(*lines: str) -> str:
    return "\n".join([*lines, LISTED])


@pytest.mark.parametrize(
    "output",
    [
        "",
        "f /one/a",
        _listed("f /elsewhere/a"),
        _listed("f /one/b"),
        _listed("unread /one/a"),
        _listed("find: \u2018/tmp/x\u2019: Permission denied"),
        _listed("find: \u2018/tmp\u2019: No such file or directory"),
        _listed("sh: 1: find: not found"),
    ],
)
@pytest.mark.asyncio
async def test_a_search_that_cannot_be_accounted_for_is_a_fixture_fault(output):
    with pytest.raises(OwnedFileError):
        await _search(_Answers(output), ["a"], [PurePosixPath("/one")], PurePosixPath("/tmp"))


_VANISHED = "find: \u2018/tmp/otto-xfer-root-1\u2019: No such file or directory"


@pytest.mark.parametrize(
    "output",
    [
        _listed("f /one/a"),
        "f /one/a",
        "",
        "find: \u2018/tmp/x\u2019: Permission denied",
        f"{_VANISHED}\nfind: \u2018/tmp/x\u2019: Permission denied",
    ],
)
@pytest.mark.asyncio
async def test_a_search_that_failed_is_a_fixture_fault_whatever_it_answered(output):
    with pytest.raises(OwnedFileError, match="searching for the names failed"):
        await _search(_Answers(output, 1), ["a"], [PurePosixPath("/one")], PurePosixPath("/tmp"))


class _InTurn(_Answers):
    """A host that answers each command with the next of *answers*, the last one for good."""

    def __init__(self, *answers: "tuple[str, int]") -> None:
        super().__init__(*answers[0])
        self.answers = list(answers)

    async def run(self, command: str, **kwargs) -> Results:
        self.output, self.retcode = self.answers[0]
        if len(self.answers) > 1:
            self.answers.pop(0)
        return await super().run(command, **kwargs)


@pytest.mark.asyncio
async def test_a_search_a_directory_vanished_under_is_made_again_whole():
    """What the failed search listed is not read: only the whole one's answer is."""
    host = _InTurn(
        (f"{_VANISHED}\nf /tmp/gone/a", 1), (_listed("f //a", "f /tmp/x/a", "f /tmp/x/a"), 0)
    )
    found = await _search(host, ["a"], [PurePosixPath("/")], PurePosixPath("/tmp"))
    assert [str(one.path) for one in found] == ["/a", "/tmp/x/a"]


@pytest.mark.asyncio
async def test_a_killed_search_is_refused_and_not_made_again():
    """A whole search would follow, so reading it would answer and not raise."""
    host = _InTurn((_VANISHED, 137), (_listed("f /tmp/x/a"), 0))
    with pytest.raises(OwnedFileError, match="searching for the names failed"):
        await _search(host, ["a"], [PurePosixPath("/")], PurePosixPath("/tmp"))
    assert host.retcode == 137, "a second search was made"


def test_a_real_search_ends_with_its_last_line_only_where_find_succeeded(tmp_path):
    def searched(under: Path) -> "subprocess.CompletedProcess[str]":
        command = _owned_files.search_command(POSIX, ["a"], directories=[tmp_path], under=under)
        return subprocess.run(["sh", "-c", command], capture_output=True, text=True, check=False)

    failed = searched(tmp_path / "missing")
    assert failed.returncode == _owned_files._FIND_FAILED_STATUS
    assert LISTED not in failed.stdout
    (tmp_path / "empty").mkdir()
    whole = searched(tmp_path / "empty")
    assert (whole.returncode, command_value(whole.stdout)) == (0, LISTED)


@pytest.mark.asyncio
async def test_a_search_something_vanishes_under_every_time_is_a_fixture_fault(monkeypatch):
    monkeypatch.setattr(_owned_files, "_SEARCH_WAIT_S", 0.01)
    with pytest.raises(OwnedFileError, match="vanished under every search"):
        await _search(_Answers(_VANISHED, 1), ["a"], [PurePosixPath("/one")], PurePosixPath("/tmp"))


def test_the_product_stages_an_elevated_transfer_below_the_place_searched_at_any_depth():
    """The contract names that place itself; this holds it to where the product stages."""
    assert contract.STAGING in PurePosixPath(elevated_transfer._ROOT_DIR_PREFIX).parents


@pytest.mark.parametrize("became", ["file", "missing", "directory", "link"])
@pytest.mark.asyncio
async def test_a_file_its_caller_judges_is_removed_whatever_became_of_it(became, tmp_path):
    device: Any = Device()
    async with _owned_files.owned_file(
        device, _cell(), Path(_SCRATCH), owner=_LOGIN, name="a", removes_anything=True
    ) as file:
        path = str(file.path)
        if became != "file":
            del device.files[path]
        if became == "directory":
            device.made_dirs.add(path)
        if became == "link":
            device.links.add(path)
    assert device.removals == [path]
    assert device.left() == []


@pytest.mark.asyncio
async def test_any_other_owned_file_gone_at_its_removal_is_a_fixture_fault():
    device: Any = Device()
    with pytest.raises(OwnedFileError, match="answered 1"):
        async with _owned_files.owned_file(
            device, _cell(), Path(_SCRATCH), owner=_LOGIN, name="a"
        ) as file:
            del device.files[str(file.path)]


@pytest.mark.asyncio
async def test_a_file_without_its_last_byte_is_not_the_file():
    state = _owned_files.FileState("u", 0o644, 4, "abc")
    assert _owned_files.holds_exactly(state, "u", "abc")
    assert _owned_files.holds_exactly(state, "u", "abc", 0o644)
    assert not _owned_files.holds_exactly(state, "u", "abc", 0o600)
    assert not _owned_files.holds_exactly(dataclasses.replace(state, size=3), "u", "abc")
    assert not _owned_files.holds_exactly(state, "v", "abc")
    assert not _owned_files.holds_exactly(None, "u", "abc")
