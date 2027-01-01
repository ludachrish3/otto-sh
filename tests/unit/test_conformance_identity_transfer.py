"""The transfer identity contract's table, judges, fixture and control, on a modelled device.

The contract itself runs only on the bed (``tests/conformance/_venue.py``).
Here a device kept in memory answers the fixture's elevated commands and
carries ``put`` and ``get`` with unix permissions: honest, the item and its
control pass; a device that ignores ``user=``, replaces a file it should
write in place, or leaves a file after a refused get fails the parts that
judge it; and each judge made lax lets the control's wrong offer through.
"""

import asyncio
import contextlib
import dataclasses
import logging
import re
from pathlib import Path, PurePosixPath
from typing import Any, cast

import asyncssh
import pytest

from otto.host.errors import (
    ConsoleError,
    StagingRefusedError,
    UnsupportedOnUserlandError,
)
from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import LoginProxyError
from otto.host.transfer.base import aggregate_transfer
from otto.result import CommandResult, Result, Results
from otto.utils import Status
from tests._fixtures.leg_cells import (
    control_each,
    items_of_rows,
    known_of_each,
    modelled_leg,
    on_leg,
    run_each,
)
from tests._fixtures.profiles import Cell
from tests._fixtures.stranded_device import OWN_ROAD, ROADS, STRANGER, stranded_by
from tests.conformance import _identity, _owned_files, _transferred
from tests.conformance import test_identity_transfer_console_contract as console_contract
from tests.conformance import test_identity_transfer_contract as contract
from tests.conformance._entry import leg_of
from tests.conformance._expected import ExpectedError
from tests.conformance._mints import watch_mints
from tests.conformance._options import NO_PASSWORD_SENTENCE, SwitchAnswered, as_user_targets
from tests.conformance._owned_files import (
    FileState,
    OwnedFile,
    OwnedFileError,
    PlaceState,
    entries,
    file_bytes,
    file_state,
    owned_dir,
    owned_file,
    place_state,
)
from tests.conformance._parts import NOT_THE_KNOWN, KnownFailure, PartsFailed, parts_failed
from tests.conformance._resolved import ProxyUser, ResolvedCell, SudoFact
from tests.conformance._vocabulary import POSIX

# Its subject is the conformance suite's own plan and judges; the suite runs on one Python.
pytestmark = pytest.mark.interpreter_agnostic

_LOGIN, _OTHER, _PROXY = "modelled", "modelled-other", "modelled-proxy"
_BARE = "modelled-bare"
_SCRATCH = PurePosixPath("/modelled-scratch")
_LABEL = "l"


@pytest.fixture(autouse=True)
def _watched() -> None:
    watch_mints()


@dataclasses.dataclass(frozen=True)
class Lies:
    """How a :class:`Device` departs from an honest one (each is described there)."""

    ignores_user: bool = False
    replaces: bool = False
    leaves_empty: bool = False
    rm_fails: bool = False
    no_user_as: "str | None" = None
    carrier: str = "scp"
    elevated: "frozenset[str]" = frozenset()
    unrelated: bool = False
    times_out: "str | None" = None
    wrong_path: bool = False
    transport: bool = False
    refuses: "frozenset[str]" = frozenset()
    raises: "frozenset[str]" = frozenset()
    may_sudo: bool = True
    elevation_refused: "frozenset[str]" = frozenset()
    refusal_names: "str | None" = None
    refusal_wording: str = "refused"
    fails_for: "frozenset[str]" = frozenset()
    raises_on_get: bool = False
    repeat_fails: "frozenset[str]" = frozenset()
    own_sign_in_said: "str | None" = None
    loses_get: "tuple[str, int] | None" = None
    leaves_stray: bool = False
    repeat_writes_nothing: bool = False
    block_as_login: "bool | None" = None
    odd_one: "str | None" = None
    takes_away: bool = False
    unreachable: "BaseException | None" = None
    no_account: "frozenset[str]" = frozenset()


class Device:
    """A unix device in memory: directories and files with an owner, a mode and content.

    ``run`` answers the fixture's commands, as root where elevated and as the
    login otherwise. ``put`` and ``get`` carry a file as the user named, else
    the login, with the permissions a unix kernel applies, unless told to lie:
    *ignores_user* carries every file as the login, *replaces* writes a new
    file in place of one it may write (a move, which takes the owner), and
    *leaves_empty* writes an empty local file when a get is refused. A denial
    is worded as *carrier* words one, or as an elevated write or copy does for
    a user in *elevated*, after the local source as otto prefixes every
    file's message; *wrong_path* names another remote path, *unrelated*
    answers every denial with a failure of another kind (a staging step, a
    listener, a lost connection) whose repeat is honest, and *transport*
    fails every transfer with a lost connection. *times_out* is a command
    prefix whose calls run out of time. *refuses* raises otto's console
    refusal for those users, and *raises* raises an unowed error from those
    verbs. *elevation_refused* raises otto's refusal of those users as it does on
    a leg today: the staging refusal where the login *may_sudo*, else the
    elevation refusal (its probe refused; timed out where *refusal_wording*
    is ``timeout``; found no sudo, exit status 127, where it is ``127``),
    naming *refusal_names* in place of the login where given.
    *fails_for* answers a failed result for every transfer as those users, and
    *raises_on_get* fails every get naming no user. *repeat_fails* answers a
    failed result for a transfer as those users of a source already asked,
    before any refusal. Over ``ftp`` every ``user=`` raises otto's
    ``NotImplementedError`` first, as the product does today, worded
    *own_sign_in_said* where given. *loses_get* loses the connection on a get
    of a file of that ``(owner, mode)``. *leaves_stray* leaves a partial file of
    another name locally when a get is refused. *repeat_writes_nothing* answers a
    second successful get of one file success without writing it. ``ls -A``
    puts every name on one line, as on a terminal.

    A call naming no user inside ``as_user()`` moves its files as the block's user, or
    as the login where *block_as_login*, which over ``ftp`` it does unless told otherwise,
    as the product does today. Inside a block for a user in *refuses* it is refused as one
    naming them is, unless it moves as the login. *odd_one* is what becomes of the last file
    of several in one call there: ``login`` (moved as the login), ``user`` (moved as the
    block's user), ``lost`` (a lost connection), ``changed`` (moved with other bytes) or
    ``skipped`` (not moved, though it answered success). *takes_away* removes the last file
    of a get of several from the device, whatever the get answered. *unreachable* is raised by
    every transfer naming :data:`_BARE`, and *no_account* names accounts its account database
    does not hold.
    """

    name = "modelled"

    def __init__(self, *, login: str = _LOGIN, shares: "Device | None" = None, **lies: Any) -> None:
        told = Lies(**lies)
        self.ignores_user, self.replaces, self.leaves_empty = (
            told.ignores_user,
            told.replaces,
            told.leaves_empty,
        )
        self.rm_fails, self.no_user_as = told.rm_fails, told.no_user_as
        self.carrier, self.elevated, self.unrelated = told.carrier, told.elevated, told.unrelated
        self.times_out, self.wrong_path, self.transport = (
            told.times_out,
            told.wrong_path,
            told.transport,
        )
        self.refuses, self.raises = told.refuses, told.raises
        self.may_sudo, self.elevation_refused = told.may_sudo, told.elevation_refused
        self.refusal_names, self.refusal_wording = told.refusal_names, told.refusal_wording
        self.fails_for, self.raises_on_get = told.fails_for, told.raises_on_get
        self.repeat_fails = told.repeat_fails
        self.own_sign_in_said = told.own_sign_in_said
        self.loses_get = told.loses_get
        self.leaves_stray = told.leaves_stray
        self.repeat_writes_nothing = told.repeat_writes_nothing
        self.block_as_login = (
            told.carrier == "ftp" if told.block_as_login is None else told.block_as_login
        )
        self.odd_one, self.takes_away = told.odd_one, told.takes_away
        self.unreachable, self.no_account = told.unreachable, told.no_account
        self.block: "str | None" = None
        self.fetched: "set[tuple[str | None, str]]" = set()
        self.asked: "set[tuple[str, str | None, str]]" = set()
        self.dirs: "dict[str, tuple[str, int]]" = (
            shares.dirs if shares is not None else {str(_SCRATCH): (ROOT_LOGIN, 0o1777)}
        )
        self.files: "dict[str, list]" = shares.files if shares is not None else {}
        self.login = login
        self.commands: "list[tuple[str, dict]]" = []
        self.transfers: "list[tuple[str, str | None]]" = []

    # --- permissions -------------------------------------------------------

    @staticmethod
    def _may(account: str, owner: str, mode: int, bit: int) -> bool:
        if account == ROOT_LOGIN:
            return True
        return bool(mode & (bit << 6)) if owner == account else bool(mode & bit)

    def _parent_ok(self, account: str, path: str, bit: int) -> bool:
        parent = str(PurePosixPath(path).parent)
        if parent not in self.dirs:
            return False
        owner, mode = self.dirs[parent]
        return self._may(account, owner, mode, 0o1) and self._may(account, owner, mode, bit)

    # --- the fixture's commands --------------------------------------------

    async def run(self, command: str, **kwargs) -> Results:
        self.commands.append((command, kwargs))
        account = ROOT_LOGIN if kwargs.get("sudo") else self.login
        output, retcode = (
            (account, 0) if command == POSIX.whoami_command else self._answer(command, account)
        )
        result = CommandResult(
            status=Status.Success if retcode == 0 else Status.Failed,
            output=output,
            command=command,
            retcode=retcode,
            timed_out=self.times_out is not None and command.startswith(self.times_out),
        )
        return Results.collect(items=[result])

    def _answer(self, command: str, account: str) -> "tuple[str, int]":
        if created := re.fullmatch(r"sh -c 'umask 077 && set -C && echo (\S+) > (\S+)'", command):
            assert account == ROOT_LOGIN
            if created[2] in self.files or created[2] in self.dirs:
                return f"sh: {created[2]}: cannot overwrite existing file", 2
            self.files[created[2]] = [ROOT_LOGIN, 0o600, created[1]]
            return "", 0
        if made := re.fullmatch(r"sh -c 'umask 077 && mkdir (\S+)'", command):
            assert account == ROOT_LOGIN
            if made[1] in self.files or made[1] in self.dirs:
                return f"mkdir: cannot create directory '{made[1]}': File exists", 1
            self.dirs[made[1]] = (ROOT_LOGIN, 0o700)
            return "", 0
        if owned := re.fullmatch(r"sh -c 'chown (\S+) (\S+) && chmod (\d+) \S+'", command):
            assert account == ROOT_LOGIN
            self._chmod(owned[2], int(owned[3], 8), owned[1])
            return "", 0
        if changed := re.fullmatch(r"chmod (\d+) (\S+)", command):
            assert account == ROOT_LOGIN
            self._chmod(changed[2], int(changed[1], 8))
            return "", 0
        return self._read(command)

    def _read(self, command: str) -> "tuple[str, int]":
        if stat := re.fullmatch(r"stat -c '%U %a( %s)?' (\S+)", command):
            path = stat[2]
            if path in self.files:
                owner, mode, content = self.files[path]
                size = f" {len(content) + 1}" if stat[1] else ""
                return f"{owner} {mode:o}{size}", 0
            owner, mode = self.dirs[path]
            return f"{owner} {mode:o}", 0
        if account := re.fullmatch(r"getent passwd (\S+)", command):
            known = account[1] not in self.no_account
            return (f"{account[1]}:x:1:1::/home/{account[1]}:/bin/sh", 0) if known else ("", 2)
        if read := re.fullmatch(r"cat (\S+)", command):
            return self.files[read[1]][2], 0
        if listed := re.fullmatch(_LISTING, command):
            prefix = listed[1] + "/"
            names = [p[len(prefix) :] for p in [*self.files, *self.dirs] if p.startswith(prefix)]
            return "\n".join([*sorted(n for n in names if "/" not in n), _owned_files.LISTED]), 0
        if there := re.fullmatch(r"test -([ef]) (\S+)", command):
            found = there[2] in self.files or (there[1] == "e" and there[2] in self.dirs)
            return "", 0 if found else 1
        if removed := re.fullmatch(r"rm (-rf? )?(\S+)", command):
            if self.rm_fails:
                return "", 0
            path = removed[2]
            if removed[1]:
                gone = [
                    p for p in [*self.files, *self.dirs] if p == path or p.startswith(path + "/")
                ]
                for p in gone:
                    self.files.pop(p, None)
                    self.dirs.pop(p, None)
                return ("", 0) if gone or removed[1] == "-rf " else ("rm: cannot remove", 1)
            return ("", 0) if self.files.pop(path, None) else ("rm: cannot remove", 1)
        raise AssertionError(f"a command the device does not model: {command!r}")

    def _chmod(self, path: str, mode: int, owner: "str | None" = None) -> None:
        if path in self.files:
            self.files[path][1] = mode
            if owner is not None:
                self.files[path][0] = owner
            return
        was_owner, _ = self.dirs[path]
        self.dirs[path] = (owner or was_owner, mode)

    # --- the transfers -----------------------------------------------------

    def _enter(self, verb: str, user: "str | None", src: Path) -> "Result | None":
        self.transfers.append((verb, user))
        if user == _BARE and self.unreachable is not None:
            raise self.unreachable
        if user is not None and self.carrier == "ftp":
            raise NotImplementedError(
                self.own_sign_in_said
                or f"modelled: {verb}(user=...) over ftp — the ftp backend authenticates "
                f"separately with its own creds"
            )
        asked = (verb, user, str(src))
        if user in self.repeat_fails and asked in self.asked:
            return _transferred.failed_result(src, f"{src}: Connection lost")
        self.asked.add(asked)
        whose = self.block if user is None and not self.block_as_login else user
        if whose in self.refuses:
            raise ConsoleError(
                f"modelled: console is single-client; a transfer runs on its one session as "
                f"{self.login!r}, so it cannot run as {whose!r}"
            )
        if user in self.elevation_refused:
            named = self.refusal_names or self.login
            if self.may_sudo:
                raise StagingRefusedError(
                    f"modelled: an elevated transfer stages files as the login, but its commands "
                    f"run as {named!r} while {self.carrier} uploads as {_LOGIN!r}"
                )
            probe = {
                "timeout": "it did not answer in time",
                "127": "it exited 127: -bash: sudo: command not found",
            }.get(self.refusal_wording, "it exited 1: otto-sudo-x: test is not in the sudoers file")
            raise UnsupportedOnUserlandError(
                f"modelled: {named!r} cannot reach root to transfer as another user: sudo is not "
                f"usable (`sudo true` {probe}), and su is not usable (no root cred with a "
                f"password to answer su)"
            )
        if verb in self.raises:
            raise RuntimeError(f"{verb}: an error no part is owed")
        return None

    def _denied(self, src: Path, path: str, verb: str, user: "str | None") -> Result:
        if self.wrong_path:
            path = f"/elsewhere/{PurePosixPath(path).name}"
        route = "elevated" if user in self.elevated else self.carrier
        if self.unrelated:
            return _transferred.failed_result(
                src, f"{src}: {_UNRELATED[route][verb].format(path=path)}"
            )
        return _transferred.failed_result(src, f"{src}: {_DENIALS[route][verb].format(path=path)}")

    def _as(self, user: "str | None") -> str:
        if user is None:
            if self.block is not None and not self.block_as_login:
                return self.block
            return self.no_user_as or self.login
        return self.login if self.ignores_user else user

    @contextlib.asynccontextmanager
    async def as_user(self, *, user: str):
        assert self.block is None
        self.block = user
        try:
            yield
        finally:
            self.block = None

    async def _several(self, one, sources: "list[Path]", dest: Path, user, others) -> Result:
        """Each of *sources* moved by *one*, the last as *odd_one* says inside a block; one
        result, an error where any file's is, each file's own under its source."""
        entries: "dict[Path, Result]" = {}
        said = self.block_as_login
        for source in sources:
            odd = self.odd_one if self.block is not None and source is sources[-1] else None
            if odd == "lost":
                lost = _transferred.failed_result(source, f"{source}: Connection lost")
                entries[source] = lost.value[source]
                continue
            if odd == "skipped":
                entries[source] = _transferred.done_result(source).value[source]
                continue
            if odd in ("login", "user"):
                self.block_as_login = odd == "login"
            moved = await one(source, dest, user=user)
            self.block_as_login = said
            entries[source] = moved.value[source]
            if odd == "changed":
                others(source, dest)
        return aggregate_transfer(per_file=entries)

    async def put(self, src: "Path | list[Path]", dest: Path, *, user=None, show_progress=True):
        def change(source: Path, dest: Path) -> None:
            file = self.files[f"{dest}/{source.name}"]
            file[2] = _transferred.first_byte_changed(file[2].encode()).decode()

        if isinstance(src, list):
            return await self._several(self._put, src, dest, user, change)
        return await self._put(src, dest, user=user)

    async def get(self, src: "Path | list[Path]", dest: Path, *, user=None, show_progress=True):
        def change(source: Path, dest: Path) -> None:
            local = dest / source.name
            local.write_bytes(_transferred.first_byte_changed(local.read_bytes()))

        if isinstance(src, list):
            try:
                return await self._several(self._get, src, dest, user, change)
            finally:
                if self.takes_away:
                    self.files.pop(str(src[-1]), None)
        return await self._get(src, dest, user=user)

    async def _put(self, src: Path, dest: Path, *, user=None) -> Result:
        repeat = self._enter("put", user, src)
        if repeat is not None:
            return repeat
        if self.transport or user in self.fails_for:
            return _transferred.failed_result(src, f"{src}: Connection lost")
        account = self._as(user)
        path = str(PurePosixPath(dest) / src.name)
        content = src.read_text().rstrip("\n")
        if str(dest) not in self.dirs:
            return _transferred.failed_result(src, f"{dest}: No such file or directory")
        if path in self.files and not self.replaces:
            owner, mode, _ = self.files[path]
            if not (self._parent_ok(account, path, 0o1) and self._may(account, owner, mode, 0o2)):
                return self._denied(src, path, "put", user)
            self.files[path][2] = content
        else:
            if not self._parent_ok(account, path, 0o2):
                return self._denied(src, path, "put", user)
            self.files[path] = [account, 0o644, content]
        return _transferred.done_result(src)

    async def _get(self, src: Path, dest: Path, *, user=None) -> Result:
        repeat = self._enter("get", user, src)
        if repeat is not None:
            return repeat
        held = self.files.get(str(src))
        lost = held is not None and (held[0], held[1]) == self.loses_get
        if (
            lost
            or self.transport
            or user in self.fails_for
            or (self.raises_on_get and user is None)
        ):
            return _transferred.failed_result(src, f"{src}: Connection lost")
        account = self._as(user)
        path = str(src)
        local = dest / PurePosixPath(path).name
        refused = path not in self.files or not (
            self._parent_ok(account, path, 0o1)
            and self._may(account, self.files[path][0], self.files[path][1], 0o4)
        )
        if refused:
            if self.leaves_empty:
                local.write_bytes(b"")
            if self.leaves_stray:
                (dest / "stray.part").write_bytes(b"")
            if path not in self.files:
                return _transferred.failed_result(src, f"{src}: No such file")
            return self._denied(src, path, "get", user)
        if self.repeat_writes_nothing and (user, path) in self.fetched:
            return _transferred.done_result(src)
        self.fetched.add((user, path))
        local.write_text(f"{self.files[path][2]}\n")
        return _transferred.done_result(src)


_DENIALS = {
    "scp": {"put": "scp: {path}: Permission denied", "get": "scp: {path}: Permission denied"},
    "sftp": {"put": "Permission denied", "get": "Permission denied"},
    "nc": {
        "put": "nc put to {path}: the listener on modelled port 1 ended before the transfer "
        "started: the listener command exited with status 2 (two attempts were made)",
        "get": "nc get of {path}: the sender on modelled ended without connecting to "
        "127.0.0.1 port 1: the sender command exited with status 1",
    },
    "shell": {"put": "the transfer failed", "get": "the transfer failed"},
    "ftp": {
        "put": "cannot write {path}: Waiting for ('1xx',) but got 553 [' Could not create file.']",
        "get": "the server refused to send it: Waiting for ('1xx',) but got 550 "
        "[' Failed to open file.']",
    },
    "elevated": {
        "put": "uploaded, but writing it as 'u' failed: sh: 1: cannot create {path}: "
        "Permission denied",
        "get": "copying it as 'u' failed: cp: cannot open '{path}' for reading: Permission denied",
    },
}
"""Each route's denial, as the product words it after the local source."""

_LOST = {"put": "Connection lost", "get": "Connection lost"}

_UNRELATED = {
    "scp": _LOST,
    "sftp": _LOST,
    "nc": {
        # A readiness timeout and a failed stat prefetch, in nc.py's words.
        "put": "nc put to {path}: remote readiness: not ready within 5.0s (nc listener on "
        "modelled port 1; listener check 'ss', set nc_options.listener_check to pin another; "
        "the listener process was still running)",
        "get": "nc get of {path}: could not stat the remote file (stat -L -c '%s %F' answered "
        "rc=1); a size is required to bound the transfer",
    },
    "shell": {"put": "the transfer failed", "get": "the transfer failed"},
    "ftp": _LOST,
    "elevated": {
        "put": "uploaded, but root did not take it from the staging directory: mv: failed",
        "get": "copied as 'u', but root did not take the copy: mv: failed",
    },
}
"""Each route's failure of another kind than a denial."""


_LISTING = re.escape(_owned_files.DIR_LISTING_TEMPLATE).replace(re.escape("{path}"), r"(\S+)")
"""The fixture's listing command, its path captured: derived, never re-spelled."""


def _cell(device: "Device | None" = None, **facts) -> ResolvedCell:
    """A bed unix ``ssh`` cell over ``scp`` whose login reaches a second user and root by
    sudo, opened on *device*; *facts* replaced."""

    @contextlib.asynccontextmanager
    async def opener():
        assert device is not None, "a table test opens no host"
        yield device

    base = ResolvedCell(
        cell=Cell("modelled", "ssh", "scp"),
        kind="bed-unix",
        open_host=opener,
        remote_scratch=lambda _tmp: Path(_SCRATCH),
        vocabulary=POSIX,
        family="unix",
        login=_LOGIN,
        switch_user=_OTHER,
        switch_user_direct=True,
        switch_user_sudo=SudoFact(False, True, True),
        login_sudo=SudoFact(False, True, True),
    )
    return dataclasses.replace(base, **facts)


def _issues(known: KnownFailure) -> "set[int]":
    """The issues *known*'s reason names."""
    return {int(issue) for issue in re.findall(r"#(\d+)", known.reason)}


_ITEMS = {
    "identity-transfer": (
        contract.test_a_transfer_runs_as_the_user_it_names,
        contract.test_control_a_wrong_owner_wrong_bytes_or_a_false_denial_is_refused,
    ),
    "identity-transfer-console-refused": (
        console_contract.test_a_console_refuses_a_transfer_as_a_user_it_would_sign_in_as,
        console_contract.test_control_a_moved_file_or_another_accounts_refusal_is_refused,
    ),
}


def _at(leg: str, *parts: str) -> "list[str]":
    """*parts* asked on *leg*, as :func:`_every_item` names them."""
    return on_leg("identity-transfer", leg, *parts)


def _known(resolved: ResolvedCell) -> "KnownFailure | None":
    """What the items of *resolved* are expected to fail by, together."""
    return known_of_each(_ITEMS, resolved)


def _part_names(resolved: ResolvedCell) -> "list[str]":
    """Every part the items of *resolved* ask."""
    refused = contract.console_refused_subjects(resolved)
    return [
        *(
            name
            for _, cell in items_of_rows(["identity-transfer"], resolved)
            for name in contract.asked_parts(cell)
        ),
        *(name for subject in refused for name in contract.subject_parts(subject)),
    ]


async def _every_item(resolved: ResolvedCell, tmp_path: Path) -> None:
    """Every item of *resolved*."""
    await run_each(_ITEMS, resolved, Path(_SCRATCH), tmp_path)


async def _every_control(resolved: ResolvedCell, tmp_path: Path) -> None:
    """Every control of *resolved*, each beside its item."""
    await control_each(_ITEMS, resolved, Path(_SCRATCH), tmp_path)


async def _item(device: Device, tmp_path: Path, **facts) -> None:
    await _every_item(_cell(device, **facts), tmp_path)


async def _control(device: Device, tmp_path: Path, **facts) -> None:
    await _every_control(_cell(device, **facts), tmp_path)


# --------------------------------------------------------------------------
# The table
# --------------------------------------------------------------------------


def test_the_subjects_are_each_named_user_then_root_each_denied_by_the_login():
    resolved = _cell(proxy_users=(ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),))
    assert [(s.prefix, s.user, s.account, s.denier) for s in contract.subjects(resolved)] == [
        ("named", _OTHER, _OTHER, _LOGIN),
        ("elevated", _PROXY, _PROXY, _LOGIN),
        ("elevated", ROOT_LOGIN, ROOT_LOGIN, _LOGIN),
    ]
    assert all(s.refusal is None for s in contract.subjects(resolved))


def test_on_a_console_a_user_with_a_credential_of_their_own_is_refused_and_a_proxy_user_is_not():
    resolved = _cell(
        cell=Cell("modelled", "console", "scp"),
        proxy_users=(ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),),
    )
    other, proxy, _ = contract.subjects(resolved)
    assert other.refusal is not None
    assert proxy.refusal is None
    assert contract.subject_parts(other) == ["named/put/refused", "named/get/refused"]


def test_the_console_refusal_matches_otto_s_own_sentence_and_no_other_account():
    refusal = _identity.console_refusal(_cell(), _OTHER)
    said = (
        f"modelled: console is single-client; a transfer runs on its one session as "
        f"{_LOGIN!r}, so it cannot run as {_OTHER!r}"
    )
    assert refusal.matches(ConsoleError(said))
    assert not refusal.matches(ConsoleError(said.replace(_OTHER, "someone")))
    assert not refusal.matches(RuntimeError(said))


def test_the_parts_name_role_verb_and_case():
    names = _part_names(_cell())
    assert names == [
        "named/put/lands",
        "named/put/keeps-owner",
        "named/put/denied-file",
        "named/put/denied-dir",
        "named/get/fetched",
        "named/get/denied",
        "elevated/put/reached",
        "elevated/get/reached",
        "block/put/several",
        "block/get/several",
        "login/put/keeps-owner",
        "login/put/denied-file",
    ]


@pytest.mark.parametrize(
    ("facts", "applies"),
    [
        ({}, True),
        ({"cell": Cell("modelled", "ssh", "ftp")}, True),
        ({"login": ROOT_LOGIN, "switch_user": None, "login_sudo": None}, False),
        ({"family": "embedded"}, False),
        ({"kind": "local"}, False),
        ({"remote_scratch": None}, False),
    ],
    ids=["unix", "ftp", "root login", "embedded", "runner", "no scratch"],
)
def test_the_domain_is_bed_unix_cells_with_a_login_that_is_not_root(facts, applies):
    assert contract.applicable_cell(_cell(**facts)) is applies


# --------------------------------------------------------------------------
# The judges
# --------------------------------------------------------------------------

_OK = Result(status=Status.Success)
_SOURCE = Path("/local/a.bin")
_DEST = PurePosixPath("/remote/a.bin")
_DENIED = _transferred.failed_result(_SOURCE, f"{_SOURCE}: scp: {_DEST}: Permission denied")
_SCP, _SFTP, _NC = (contract.CARRIER_DIAGNOSES[name] for name in ("scp", "sftp", "nc"))
_STATE = FileState(owner="u", mode=0o644, size=4, content="abc")
_PLACE = PlaceState(owner="o", mode=0o755, entries=(("k", _STATE),))


def _denied_put(**changed) -> "contract.DeniedPut":
    honest = contract.DeniedPut(
        got=_DENIED,
        source=_SOURCE,
        dest=_DEST,
        before=_PLACE,
        after=_PLACE,
        again=_OK,
        landed=_STATE,
        token="abc",
        owner="u",
    )
    return dataclasses.replace(honest, **changed)


def _denied_get(local: Path, **changed) -> "contract.DeniedGet":
    local.write_bytes(b"abc\n")
    honest = contract.DeniedGet(
        got=_transferred.failed_result(Path("/remote/a.bin"), "/remote/a.bin: Permission denied"),
        source=Path("/remote/a.bin"),
        present=_STATE,
        left=[],
        again=_OK,
        local=local,
        token="abc",
    )
    return dataclasses.replace(honest, **changed)


def test_the_landing_judge_passes_the_owner_bytes_and_mode_and_nothing_else():
    contract.judge_landed(contract.Landed(_OK, "abc", _STATE), "u", _LABEL, "w")
    contract.judge_landed(contract.Landed(_OK, "abc", _STATE), "u", _LABEL, "w", 0o644)
    for wrong, got, mode in [
        (dataclasses.replace(_STATE, owner="v"), _OK, None),
        (dataclasses.replace(_STATE, content="abd"), _OK, None),
        (dataclasses.replace(_STATE, size=5), _OK, None),
        (None, _OK, None),
        (_STATE, _DENIED, None),
        (_STATE, _OK, 0o666),
    ]:
        with pytest.raises(AssertionError):
            contract.judge_landed(contract.Landed(got, "abc", wrong), "u", _LABEL, "w", mode)


@pytest.mark.parametrize("diagnosed", [_SCP, contract.UNDIAGNOSED], ids=["scp", "undiagnosed"])
def test_the_put_denial_judge_needs_a_permission_failure_no_change_and_a_working_repeat(
    diagnosed,
):
    contract.judge_put_denied(_denied_put(), diagnosed, _LABEL, "w")
    grown = dataclasses.replace(_PLACE, entries=(*_PLACE.entries, ("b", None)))
    wrong = [
        _denied_put(got=_OK),
        _denied_put(before=None, after=None),
        _denied_put(after=grown),
        _denied_put(again=_DENIED, landed=None),
        _denied_put(landed=dataclasses.replace(_STATE, owner="v")),
    ]
    for denied in wrong:
        with pytest.raises(AssertionError):
            contract.judge_put_denied(denied, diagnosed, _LABEL, "w")


_ELEVATED = contract.ELEVATED_DIAGNOSIS


@pytest.mark.parametrize(
    ("said", "refused_by"),
    [
        (f"{_SOURCE}: scp: /elsewhere/a.bin: Permission denied", (_SCP, _NC, _ELEVATED)),
        (f"{_SOURCE}: scp: {_DEST}.part: Permission denied", (_SCP, _NC, _ELEVATED)),
        (f"{_SOURCE}: Connection lost", (_SCP, _SFTP, _NC, _ELEVATED)),
        (f"{_SOURCE}: Permission denied", (_SCP, _NC, _ELEVATED)),
        (
            (
                f"{_SOURCE}: nc put to {_DEST}: the listener on m port 1 ended before the transfer "
                "started: the listener command exited with status 2"
            ),
            (_SCP, _SFTP, _ELEVATED),
        ),
        (
            (
                f"{_SOURCE}: nc put to {_DEST}: remote readiness: not ready within 5.0s "
                "(nc listener on m port 1; listener check 'ss', "
                "set nc_options.listener_check to pin another; "
                "the listener process was still running)"
            ),
            (_SCP, _SFTP, _NC, _ELEVATED),
        ),
        (
            (
                f"{_SOURCE}: nc put to {_DEST}: connect: refused "
                "(nc listener on m port 1; listener check 'ss', "
                "set nc_options.listener_check to pin another; the listener process "
                "had already exited: the listener command exited with status 2)"
            ),
            (_SCP, _SFTP, _NC, _ELEVATED),
        ),
        (
            (
                f"{_SOURCE}: nc put to {_DEST}: the listener on m port 1 ended before the transfer "
                "started: the listener command exited with status 0"
            ),
            (_SCP, _SFTP, _NC, _ELEVATED),
        ),
    ],
    ids=[
        "another remote path",
        "a longer remote path",
        "transport",
        "no path",
        "nc's denial shape",
        "nc readiness timeout",
        "nc connect failure",
        "nc status 0",
    ],
)
def test_a_denial_s_message_carries_what_its_route_says_and_the_source_proves_nothing(
    said, refused_by
):
    """The local source starts every message, so only the remote path and the permission
    word, where the route carries each, tell a denial from another failure."""
    denied = _denied_put(got=_transferred.failed_result(_SOURCE, said))
    for route in (_SCP, _SFTP, _NC, _ELEVATED, contract.UNDIAGNOSED):
        if route in refused_by:
            with pytest.raises(AssertionError, match="another reason"):
                contract.judge_put_denied(denied, route, _LABEL, "w")
        else:
            contract.judge_put_denied(denied, route, _LABEL, "w")


def test_each_route_s_diagnosis_is_decided_in_one_place():
    assert contract.diagnosis("scp", elevated=False) == _SCP
    assert contract.diagnosis("nc", elevated=True) == _ELEVATED
    assert contract.diagnosis("shell", elevated=False) == contract.UNDIAGNOSED
    resolved = _cell(proxy_users=(ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),))
    by_account = {s.account: s for s in contract.subjects(resolved)}
    assert (by_account[_OTHER].elevated, by_account[_OTHER].diagnosis) == (False, _SCP)
    assert (by_account[_PROXY].elevated, by_account[_PROXY].diagnosis) == (True, _ELEVATED)


def test_the_get_denial_judge_needs_a_failure_a_source_nothing_left_and_a_working_repeat(
    tmp_path,
):
    local = tmp_path / "a.bin"
    contract.judge_get_denied(_denied_get(local), _SCP, _LABEL, "w")
    for changed in [
        {"got": _OK},
        {"present": None},
        {"left": ["a.bin"]},
        {"again": _DENIED},
        {"token": "abd"},
    ]:
        with pytest.raises(AssertionError):
            contract.judge_get_denied(_denied_get(local, **changed), _SCP, _LABEL, "w")


def test_the_fetch_judge_reads_the_local_bytes_exactly(tmp_path):
    local = tmp_path / "f"
    local.write_bytes(b"abc\n")
    contract.judge_fetched(contract.Fetched(_OK, local, "abc"), _LABEL, "w")
    for token, got in [("abd", _OK), ("abc", _DENIED)]:
        with pytest.raises(AssertionError):
            contract.judge_fetched(contract.Fetched(got, local, token), _LABEL, "w")
    local.write_bytes(b"abc")
    with pytest.raises(AssertionError):
        contract.judge_fetched(contract.Fetched(_OK, local, "abc"), _LABEL, "w")


# --------------------------------------------------------------------------
# The fixture's directories, modes and reads
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_directory_is_placed_proved_empty_and_removed_with_what_landed_in_it():
    device = Device()
    resolved = _cell(device)
    host = cast("BaseHost", device)
    async with owned_dir(host, resolved, Path(_SCRATCH), owner=_OTHER, mode=0o700) as made:
        assert device.dirs[str(made.path)] == (_OTHER, 0o700)
        assert await entries(host, resolved, made.path) == []
        device.files[f"{made.path}/x"] = [_OTHER, 0o644, "t"]
    assert str(made.path) not in device.dirs
    assert f"{made.path}/x" not in device.files
    assert all(kwargs == {"sudo": True} for _, kwargs in device.commands)


@pytest.mark.asyncio
async def test_a_directory_left_behind_fails_once_the_body_passed():
    device = Device(rm_fails=True)
    with pytest.raises(OwnedFileError, match=r"still|answered"):
        async with owned_dir(
            cast("BaseHost", device), _cell(device), Path(_SCRATCH), owner=_OTHER, mode=0o700
        ):
            pass


@pytest.mark.asyncio
async def test_a_directory_left_behind_after_a_failed_body_is_logged(caplog):
    device = Device(rm_fails=True)
    with caplog.at_level(logging.ERROR), pytest.raises(ValueError, match="the body"):
        async with owned_dir(
            cast("BaseHost", device), _cell(device), Path(_SCRATCH), owner=_OTHER, mode=0o700
        ):
            raise ValueError("the body")
    assert any("not cleanly removed" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_directory_already_there_fails_the_fixture_and_survives_with_its_sentinel(
    monkeypatch,
):
    device = Device()
    taken = f"{_SCRATCH}/otto-cf-taken.d"
    device.dirs[taken] = (_OTHER, 0o755)
    device.files[f"{taken}/sentinel"] = [_OTHER, 0o644, "sentinel"]
    monkeypatch.setattr(_owned_files, "fresh_token", lambda: "otto-cf-taken")
    with pytest.raises(OwnedFileError, match="must not exist yet"):
        async with owned_dir(
            cast("BaseHost", device), _cell(device), Path(_SCRATCH), owner=_LOGIN, mode=0o700
        ):
            pytest.fail("the body ran in a directory that was already there")
    assert device.dirs[taken] == (_OTHER, 0o755)
    assert device.files[f"{taken}/sentinel"] == [_OTHER, 0o644, "sentinel"]
    assert not any(command.startswith("rm") for command, _ in device.commands)


@pytest.mark.asyncio
async def test_a_file_of_another_mode_is_placed_and_proved_with_that_mode():
    device = Device()
    resolved = _cell(device)
    host = cast("BaseHost", device)
    async with owned_file(host, resolved, Path(_SCRATCH), owner=_LOGIN, mode=0o666) as file:
        assert device.files[str(file.path)][:2] == [_LOGIN, 0o666]
        state = await file_state(host, resolved, file.path)
    assert state == FileState(_LOGIN, 0o666, len(file.token) + 1, file.token)
    assert await file_state(host, resolved, file.path) is None
    assert await entries(host, resolved, file.path) is None


# --------------------------------------------------------------------------
# The item and its control on the modelled device
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_honest_device_passes_every_part(tmp_path):
    device = Device()
    await _item(device, tmp_path)
    assert {user for verb, user in device.transfers} == {_OTHER, ROOT_LOGIN, None}
    assert device.files == {}
    assert set(device.dirs) == {str(_SCRATCH)}


@pytest.mark.asyncio
async def test_a_device_that_ignores_user_fails_the_parts_that_judge_whose_the_file_is(tmp_path):
    device = Device(ignores_user=True)
    with pytest.raises(AssertionError) as failed:
        await _item(device, tmp_path)
    # The put that wrongly landed in the closed directory was removed with it.
    assert device.files == {}
    assert set(device.dirs) == {str(_SCRATCH)}
    assert isinstance(
        failed.value,
        parts_failed(
            "named/put/lands",
            "named/put/denied-dir",
            "named/put/denied-file",
            "named/get/fetched",
            "named/get/denied",
            "elevated/put/reached",
            "elevated/get/reached",
        ),
    )


@pytest.mark.asyncio
async def test_a_device_that_moves_a_file_into_place_fails_keeps_owner(tmp_path):
    with pytest.raises(AssertionError) as failed:
        await _item(Device(replaces=True), tmp_path)
    names = str(failed.value)
    assert "[named/put/keeps-owner]" in names
    assert "[login/put/keeps-owner]" in names


@pytest.mark.asyncio
async def test_a_device_that_leaves_an_empty_file_after_a_refused_get_fails_get_denied(tmp_path):
    with pytest.raises(AssertionError) as failed:
        await _item(Device(leaves_empty=True), tmp_path)
    assert isinstance(failed.value, parts_failed("named/get/denied"))


@pytest.mark.asyncio
async def test_the_control_passes_on_an_honest_device(tmp_path):
    await _control(Device(), tmp_path)


_CONSOLE = {"cell": Cell("modelled", "console", "scp")}


@pytest.mark.parametrize(
    ("judge", "facts", "directions"),
    [
        (
            "judge_state",
            {},
            [
                f"named ({_OTHER})'s landed file with another owner",
                f"named ({_OTHER})'s landed file with one byte changed",
                f"named ({_OTHER})'s 666 file that came back 644",
                "elevated (root)'s landed file with another owner",
                "the login's put onto another's file, offered owned by the login",
                "the login's 666 file that came back 644",
            ],
        ),
        ("judge_fetched", {}, [f"named ({_OTHER})'s fetched file offered as another"]),
        (
            "judge_put_denied",
            {},
            [
                f"named ({_OTHER})'s landed put offered as a denial",
                f"named ({_OTHER})'s put into a directory that was never there",
                f"named ({_OTHER})'s failed put that left an entry",
                f"named ({_OTHER})'s failure whose repeat also failed",
                f"named ({_OTHER})'s transport error offered as a denial",
                f"named ({_OTHER})'s denial naming another path",
                "the login's failure whose repeat also failed",
            ],
        ),
        (
            "judge_nothing_left",
            _CONSOLE,
            [
                f"block ({_OTHER})'s refused put of several whose files are there",
                f"block ({_OTHER})'s refused get of several whose files are there",
            ],
        ),
        (
            "judge_get_denied",
            {},
            [
                f"named ({_OTHER})'s get of a file that was never there",
                f"named ({_OTHER})'s refused get that left a file locally",
                f"named ({_OTHER})'s successful get offered as a denial",
            ],
        ),
        (
            "judge_diagnosed",
            {},
            [
                f"named ({_OTHER})'s denial naming another path",
                f"named ({_OTHER})'s transport error offered as a denial",
                "the login's transport error offered as a denial",
            ],
        ),
        (
            "judge_failed",
            {"cell": Cell("modelled", "ssh", "shell")},
            [
                f"named ({_OTHER})'s successful get offered as a denial",
                f"named ({_OTHER})'s landed put offered as a denial",
            ],
        ),
        (
            "judge_refusal",
            _CONSOLE,
            [
                f"a success offered as the refusal of named ({_OTHER})",
                f"a get success offered as the refusal of named ({_OTHER})",
                f"the refusal of named ({_OTHER}) naming another account",
                f"block ({_OTHER})'s put of several answered success where a refusal is owed",
                f"block ({_OTHER})'s get of several answered success where a refusal is owed",
                f"block ({_OTHER})'s put of several refused as another account",
                f"block ({_OTHER})'s get of several refused as another account",
            ],
        ),
    ],
)
@pytest.mark.asyncio
async def test_each_judge_made_lax_lets_its_wrong_offers_through_the_control(
    judge, facts, directions, tmp_path, monkeypatch
):
    for module in (contract, _identity):
        if hasattr(module, judge):
            monkeypatch.setattr(module, judge, lambda *args, **kwargs: None)
    console = facts == _CONSOLE
    lies: "dict[str, Any]" = {"refuses": frozenset({_OTHER})} if console else {}
    if "cell" in facts and not console:
        lies["carrier"] = facts["cell"].transfer
    with pytest.raises(AssertionError) as failed:
        await _control(Device(**lies), tmp_path, **facts)
    for direction in directions:
        assert direction in str(failed.value)


@pytest.mark.parametrize("account", [_PROXY, ROOT_LOGIN])
@pytest.mark.asyncio
async def test_a_judge_made_lax_for_one_elevated_account_is_caught_by_its_name(
    account, tmp_path, monkeypatch
):
    """A proxied user and root have one role: neither's honest offers replace the other's."""
    honest = contract.judge_state

    def judge_state(state, owner, *args, **kwargs):
        if owner != account:
            honest(state, owner, *args, **kwargs)

    monkeypatch.setattr(contract, "judge_state", judge_state)
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _control(Device(elevated=frozenset({_PROXY})), tmp_path, **_ELEVATED_CELL)
    other = ROOT_LOGIN if account == _PROXY else _PROXY
    assert f"elevated ({account})" in str(failed.value)
    assert f"elevated ({other})" not in str(failed.value)


@pytest.mark.parametrize("account", [_PROXY, ROOT_LOGIN])
@pytest.mark.asyncio
async def test_a_known_refusal_made_lax_for_one_elevated_account_is_caught_by_its_name(
    account, tmp_path, monkeypatch
):
    """The same of the offers that bound what each is known to be refused by."""
    honest = contract._defect_offers

    def defect_offers(subject, label):
        offers = honest(subject, label)
        return dict.fromkeys(offers, lambda: None) if subject.account == account else offers

    monkeypatch.setattr(contract, "_defect_offers", defect_offers)
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _every_control(_leg_today("proxied", "nc"), tmp_path)
    other = ROOT_LOGIN if account == _PROXY else _PROXY
    assert f"elevated ({account})" in str(failed.value)
    assert f"elevated ({other})" not in str(failed.value)


def test_two_offers_of_one_name_are_refused():
    def offer() -> None:
        return None

    assert _identity.merge_offers({"a": offer}, {"b": offer}) == {"a": offer, "b": offer}
    with pytest.raises(ValueError, match=r"one would be lost: \['a'\]"):
        _identity.merge_offers({"a": offer}, {"a": offer, "b": offer})


def test_the_control_asks_one_subject_of_each_kind_the_item_asks():
    proxy = (ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),)

    def of(resolved: ResolvedCell) -> "list[contract.Subject]":
        return contract.control_subjects(contract.asked_subjects(resolved))

    on_console = _cell(proxy_users=proxy, **_CONSOLE)
    assert [s.account for s in of(on_console)] == [_PROXY, ROOT_LOGIN]
    refused = contract.console_refused_subjects(on_console)
    assert [(s.prefix, s.account) for s in refused] == [("named", _OTHER), ("block", _OTHER)]
    plain = of(_cell(proxy_users=proxy))
    assert [s.account for s in plain] == [_OTHER, _PROXY, ROOT_LOGIN]
    assert [s.elevated for s in plain[:2]] == [False, True]
    assert [s.account for s in of(_cell())] == [_OTHER, ROOT_LOGIN]


@pytest.mark.asyncio
async def test_on_a_console_the_user_with_a_credential_is_refused_and_nothing_lands(tmp_path):
    device = Device(refuses=frozenset({_OTHER}))
    await _item(device, tmp_path, **_CONSOLE)
    await _control(Device(refuses=frozenset({_OTHER})), tmp_path, **_CONSOLE)
    assert device.files == {}
    assert set(device.dirs) == {str(_SCRATCH)}


@pytest.mark.asyncio
async def test_on_a_console_a_refusal_that_is_not_raised_fails_the_refused_parts(tmp_path):
    with pytest.raises(AssertionError) as failed:
        await _item(Device(block_as_login=True), tmp_path, **_CONSOLE)
    assert isinstance(
        failed.value,
        parts_failed("named/put/refused", "named/get/refused", *_BLOCK_REFUSED),
    )


@pytest.mark.parametrize(
    ("root_by_name", "root_refused"), [(True, True), (False, False)], ids=["declared", "none"]
)
def test_root_on_a_console_is_refused_only_where_the_cell_declares_root_s_credential(
    root_by_name, root_refused
):
    resolved = _cell(root_by_name=root_by_name, **_CONSOLE)
    root = next(s for s in contract.subjects(resolved) if s.account == ROOT_LOGIN)
    assert (root.refusal is not None) is root_refused
    assert (root.refusal is not None) is (
        contract.subject_parts(root) == ["elevated/put/refused", "elevated/get/refused"]
    )


@pytest.mark.asyncio
async def test_root_refused_on_a_console_passes_where_otto_refuses_it(tmp_path):
    device = Device(refuses=frozenset({_OTHER, ROOT_LOGIN}))
    await _item(device, tmp_path, root_by_name=True, **_CONSOLE)


@pytest.mark.parametrize(
    ("lie", "verbs"), [("wrong_path", ("put",)), ("transport", ("put", "get"))]
)
@pytest.mark.asyncio
async def test_a_denial_for_another_reason_fails_the_denial_parts(lie, verbs, tmp_path):
    """A denial at another remote path fails the put denials (a get's message starts with
    its own remote source, so only the put's path is judged); a lost connection fails all."""
    with pytest.raises(AssertionError) as failed:
        await _item(Device(**{lie: True}), tmp_path)
    names = {
        "put": ("named/put/denied-file", "named/put/denied-dir"),
        "get": ("named/get/denied",),
    }
    for name in (name for verb in verbs for name in names[verb]):
        assert f"[{name}]" in str(failed.value)


@pytest.mark.parametrize("carrier", ["nc", "shell", "sftp"])
@pytest.mark.asyncio
async def test_each_carrier_s_own_denial_passes_the_item_and_its_control(carrier, tmp_path):
    cell = Cell("modelled", "ssh", carrier)
    await _item(Device(carrier=carrier), tmp_path, cell=cell)
    await _control(Device(carrier=carrier), tmp_path, cell=cell)


_ELEVATED_CELL = {
    "proxy_users": (ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),),
}


@pytest.mark.asyncio
async def test_a_user_reached_by_elevation_passes_with_the_elevated_denial(tmp_path):
    await _item(Device(elevated=frozenset({_PROXY})), tmp_path, **_ELEVATED_CELL)
    await _control(Device(elevated=frozenset({_PROXY})), tmp_path, **_ELEVATED_CELL)


_BARE_CELL = {"server_refused_users": (_BARE,), "cell": Cell("test2", "ssh", "scp")}
_BARE_REFUSED = {"refused/put/refused", "refused/get/refused"}
_BARE_AFTER = {"refused/put/then-answers", "refused/get/then-answers"}
_BARE_DENIED = asyncssh.PermissionDenied(f"Permission denied for user {_BARE} on host 192.0.2.7")


@pytest.mark.parametrize("term", ["ssh", "console"])
@pytest.mark.parametrize("may", [True, False])
def test_a_login_the_server_refuses_owes_the_refusal_whatever_the_login_may_sudo(term, may):
    """On a console too, whose session cannot be anyone but its login."""
    cell = Cell("test2", term, "scp")
    facts = {**_BARE_CELL, "cell": cell, "login_sudo": SudoFact(True, may, True)}
    names = [name for name in _part_names(_cell(**facts)) if name.startswith("refused")]
    verbs = ("put", "get")
    assert names == [
        f"refused/{verb}/{case}" for verb in verbs for case in ("refused", "then-answers")
    ]
    assert set(names) == _BARE_REFUSED | _BARE_AFTER


@pytest.mark.asyncio
async def test_a_denial_that_names_the_login_passes_and_moves_nothing(tmp_path):
    device = Device(unreachable=_BARE_DENIED)
    await _item(device, tmp_path, **_BARE_CELL)
    assert ("put", _BARE) in device.transfers
    assert ("get", _BARE) in device.transfers
    assert device.files == {}


@pytest.mark.parametrize(
    "error",
    [
        LoginProxyError(f"becoming '{_BARE}' asked for a password and this cred has none"),
        NotImplementedError("put(user=...) over ftp"),
        ConnectionError(f"{_BARE}: Connection lost"),
        LoginProxyError(f"modelled: {_BARE!r} asked for a password again after one was sent"),
        asyncssh.PermissionDenied(f"Permission denied for user other on host {_BARE}"),
        ConsoleError(f"modelled: its one session is 'x', so it cannot run as {_BARE!r}"),
    ],
    ids=["su", "names-no-one", "transport", "again", "another", "another-route"],
)
@pytest.mark.asyncio
async def test_any_other_error_fails_the_refusals_and_no_other_part(error, tmp_path):
    """Whatever the call raises is the parts' answer, so the other subjects are still judged."""
    with pytest.raises(PartsFailed) as failed:
        await _item(Device(unreachable=error), tmp_path, **_BARE_CELL)
    assert failed.value.parts == _BARE_REFUSED, failed.value
    assert str(error) in str(failed.value)


@pytest.mark.parametrize("carried_as", [_BARE, None], ids=["root", "login"])
@pytest.mark.asyncio
async def test_a_transfer_carried_through_root_or_as_the_login_fails(
    carried_as, tmp_path, monkeypatch
):
    honest = Device._as
    monkeypatch.setattr(
        Device, "_as", lambda self, user: honest(self, carried_as if user == _BARE else user)
    )
    with pytest.raises(PartsFailed) as failed:
        await _item(Device(elevated=frozenset({_BARE})), tmp_path, **_BARE_CELL)
    assert "refused/put/refused" in failed.value.parts
    assert failed.value.parts <= _BARE_REFUSED, failed.value


def _put_answers(monkeypatch, said: str) -> None:
    """A put as :data:`_BARE` answers a failed result saying *said* of its file, as ``nc``'s
    does; a get raises as told."""
    honest = Device.put

    async def put(self, src, dest, **kwargs):
        if kwargs.get("user") == _BARE:
            self.transfers.append(("put", _BARE))
            return _transferred.failed_result(src, f"{src}: {said}")
        return await honest(self, src, dest, **kwargs)

    monkeypatch.setattr(Device, "put", put)


@pytest.mark.asyncio
async def test_a_put_that_answers_the_server_s_denial_for_its_file_passes(tmp_path, monkeypatch):
    """nc's put alone: it meets the denial while it moves the file. scp opens its connection
    before any file, so there an answered denial is another failure's shape."""
    _put_answers(monkeypatch, str(_BARE_DENIED))
    await _item(Device(carrier="nc", unreachable=_BARE_DENIED), tmp_path, **_bare_on("ssh", "nc"))
    with pytest.raises(PartsFailed) as failed:
        await _item(Device(unreachable=_BARE_DENIED), tmp_path, **_BARE_CELL)
    assert failed.value.parts == {"refused/put/refused"}


@pytest.mark.asyncio
async def test_an_nc_put_that_raises_the_denial_fails(tmp_path):
    with pytest.raises(PartsFailed) as failed:
        await _item(
            Device(carrier="nc", unreachable=_BARE_DENIED), tmp_path, **_bare_on("ssh", "nc")
        )
    assert failed.value.parts == {"refused/put/refused"}


def _console_denial() -> ConsoleError:
    """What a console answers a transfer as the login the server refuses."""
    return ConsoleError(
        f"h: console is single-client; a transfer runs on its one session as {_LOGIN!r}, "
        f"so it cannot run as {_BARE!r}"
    )


def _bare_on(term: str, transfer: str) -> "dict[str, object]":
    """The facts of a cell on *term* over *transfer* declaring a login the server refuses."""
    return _BARE_CELL | {"cell": Cell("test2", term, transfer)}


@pytest.mark.parametrize(
    ("term", "transfer", "issue"),
    [
        ("ssh", "nc", None),
        ("telnet", "nc", 1823),
        ("telnet", "scp", None),
        ("telnet", "sftp", None),
        ("console", "scp", None),
        ("ssh", "ftp", 2284),
        ("telnet", "ftp", 2284),
        ("console", "ftp", 2284),
    ],
)
def test_a_refused_login_is_expected_to_fail_where_a_known_defect_answers(term, transfer, issue):
    """Its two refusals and never the next command's answer."""
    known = _known(_cell(**_bare_on(term, transfer)))
    declared = set() if known is None else known.raises.parts
    assert {part for part in declared if part.startswith("refused")} == (
        set() if issue is None else _BARE_REFUSED
    )
    if known is not None:
        issues = {2284, 1823} & _issues(known)
        assert issues == (set() if issue is None else {issue})


_SU_ASKED = LoginProxyError(f"h{NO_PASSWORD_SENTENCE.format(account=_BARE)}")


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.asyncio
async def test_only_a_typed_su_is_absorbed_over_nc_on_telnet(known, tmp_path, monkeypatch):
    """The put answers it for its file and the get raises it, as measured."""
    error = _SU_ASKED if known else ConnectionError(f"{_BARE}: Connection lost")
    _put_answers(monkeypatch, str(error))
    facts = _bare_on("telnet", "nc")
    declared = _known(_cell(**facts))
    assert declared is not None
    with pytest.raises(PartsFailed) as failed:
        await _item(Device(carrier="nc", unreachable=error), tmp_path, **facts)
    suffix = "" if known else NOT_THE_KNOWN
    assert failed.value.parts == {part + suffix for part in _BARE_REFUSED}
    assert isinstance(failed.value, declared.raises) is known


@pytest.mark.asyncio
async def test_the_transfer_control_offers_the_refused_login_s_judge_wrong_answers(
    tmp_path, monkeypatch
):
    await _control(Device(), tmp_path, **_BARE_CELL)
    monkeypatch.setattr(contract, "wrong_server_refusals", lambda *_args: {"lax": lambda: None})
    with pytest.raises(AssertionError, match="lax"):
        await _control(Device(), tmp_path, **_BARE_CELL)


@pytest.mark.parametrize("carrier", ["scp", "nc"])
@pytest.mark.asyncio
async def test_the_transfer_control_catches_a_lax_judge_of_the_next_call(
    carrier, tmp_path, monkeypatch
):
    """The call after the refused one passes answered by the login, and neither as another
    account nor timed out, where the refusal is owed as otto gives it and where a known defect
    answers in its place."""
    facts = _BARE_CELL if carrier == "scp" else _bare_on("telnet", "nc")
    await _control(Device(carrier=carrier), tmp_path, **facts)
    monkeypatch.setattr(contract, "judge_login_after", lambda *_args: None)
    with pytest.raises(AssertionError) as failed:
        await _control(Device(carrier=carrier), tmp_path, **facts)
    for offer in ("a next call that timed out", "a next call answered as them"):
        assert offer in str(failed.value)


def test_the_known_su_is_answered_by_the_verbs_that_answer_a_denial(monkeypatch):
    """One table says which verb answers for its file, for the denial and the defect alike."""
    resolved = _cell(**_bare_on("telnet", "nc"))
    for answering in (("put",), ("get",), ()):
        monkeypatch.setattr(contract, "answers_for_its_file", lambda _t, a=answering: frozenset(a))
        (subject,) = contract.server_refused_subjects(resolved)
        known = subject.defect
        assert known is not None
        verbs = {"put": known.put, "get": known.get}
        assert {v for v, one in verbs.items() if isinstance(one, SwitchAnswered)} == set(answering)


@pytest.mark.asyncio
async def test_the_control_offers_the_known_defect_s_bound_a_leftover_beside_the_error(
    tmp_path, monkeypatch
):
    facts = _bare_on("telnet", "nc")
    await _control(Device(carrier="nc"), tmp_path, **facts)
    monkeypatch.setattr(contract.Refused, "untouched", lambda *_args: True)
    with pytest.raises(AssertionError, match="a put beside a file it placed, taken for the known"):
        await _control(Device(carrier="nc"), tmp_path, **facts)


@pytest.mark.asyncio
async def test_a_session_left_at_a_prompt_by_the_refusal_fails_the_next_answer(
    tmp_path, monkeypatch
):
    """The next command times out, and the device is left as found before anything else."""
    left: "list[Device]" = []
    honest = Device.run

    async def run(self, command, **kwargs):
        stuck = any(user == _BARE for _verb, user in self.transfers) and not left
        if stuck and command == POSIX.whoami_command and not kwargs.get("sudo"):
            return Results.collect(items=[_identity.timed_out_follow_up(command)])
        return await honest(self, command, **kwargs)

    async def recover(host, _resolved):
        left.append(host)

    monkeypatch.setattr(Device, "run", run)
    monkeypatch.setattr(_identity, "leave_as_found", recover)
    with pytest.raises(PartsFailed) as failed:
        await _item(Device(unreachable=_BARE_DENIED), tmp_path, **_BARE_CELL)
    assert failed.value.parts == {"refused/put/then-answers"}
    assert len(left) == 1


@pytest.mark.parametrize("how", ["ssh", "refused", "console"])
@pytest.mark.asyncio
async def test_a_device_that_could_not_be_left_as_found_is_asked_nothing_more(
    how, tmp_path, monkeypatch
):
    """The put left the session at a prompt and the recovery failed: that fault is the item's
    failure, at once, with the timeout in it, and never a part's. What was placed goes over a
    new connection to the host, one for each thing; where none opens, or the host is on a
    console, which serves one client, the failure names what is still there."""
    honest, device = Device.run, Device(unreachable=_BARE_DENIED)
    device.stuck, sent, opens = False, [], []
    term = "console" if how == "console" else "ssh"
    if how == "console":
        device.unreachable = _console_denial()

    class Apart:
        """A new connection to the same host."""

        async def run(self, command, **kwargs):
            return await honest(device, command, **kwargs)

    @contextlib.asynccontextmanager
    async def opener():
        opens.append(how)
        if len(opens) > 1 and how == "refused":
            raise ConnectionError("no second connection")
        yield device if len(opens) == 1 else Apart()

    async def run(self, command, **kwargs):
        if self.stuck:
            sent.append(command)
        bare = any(user == _BARE for _verb, user in self.transfers)
        if bare and command == POSIX.whoami_command and not kwargs.get("sudo"):
            return Results.collect(items=[_identity.timed_out_follow_up(command)])
        return await honest(self, command, **kwargs)

    async def recover(*_args):
        device.stuck = True
        raise ConnectionError("closing the host failed")

    monkeypatch.setattr(Device, "run", run)
    monkeypatch.setattr(_identity, "leave_as_found", recover)
    facts = _bare_on(term, "scp") | {"open_host": opener}
    with pytest.raises(AssertionError, match="closing the host failed") as failed:
        await _item(device, tmp_path, **facts)
    assert not isinstance(failed.value, PartsFailed)
    assert "timed out" in str(failed.value)
    assert [one for one in device.transfers if one[1] == _BARE] == [("put", _BARE)]
    assert sent == [], "sent through the session that could not be recovered"
    assert len(opens) == {"ssh": 3, "refused": 3, "console": 1}[how]
    assert bool(device.files) is (how != "ssh")
    assert ("still be there" in str(failed.value)) is (how == "refused")
    assert ("no other connection can reach" in str(failed.value)) is (how == "console")


@pytest.mark.parametrize("on_a_leg", [False, True])
@pytest.mark.parametrize("term", ["ssh", "console"])
@pytest.mark.asyncio
async def test_a_cancelled_transfer_stays_itself_whatever_the_cleanup_and_the_close_do(
    term, on_a_leg, tmp_path, monkeypatch, caplog
):
    """The recovery fails, and so does closing the host: the cancellation is what propagates,
    the same one, and nothing more is sent through the session."""
    honest, cancelled, sent = Device.run, asyncio.CancelledError("first"), []
    device = Device(unreachable=cancelled)
    device.stuck = False

    class Apart:
        async def run(self, command, **kwargs):
            return await honest(device, command, **kwargs)

    opens = []

    @contextlib.asynccontextmanager
    async def opener():
        opens.append(term)
        if len(opens) > 1:
            yield Apart()
            return
        try:
            yield device
        finally:
            raise ConnectionError("closing on exit failed")

    async def run(self, command, **kwargs):
        if self.stuck:
            sent.append(command)
        return await honest(self, command, **kwargs)

    async def recover(*_args):
        device.stuck = True
        raise ConnectionError("closing the host failed")

    monkeypatch.setattr(Device, "run", run)
    monkeypatch.setattr(_identity, "leave_as_found", recover)
    facts = _bare_on(term, "scp") | {"open_host": opener}
    if on_a_leg:

        async def ask_there(asker_leg, asked, scratch, work, part):
            async with contract.opened_leg(asker_leg) as (host, setup):
                asker = contract.Asker(host, asker_leg, setup, scratch, work)
                (bare,) = contract.server_refused_subjects(asker_leg)
                await asker.refused(bare)

        leg = _cell(device, **facts)
        running = ask_there(leg, [], Path(_SCRATCH), tmp_path, None)
    else:
        running = _item(device, tmp_path, **facts)
    with caplog.at_level("ERROR"), pytest.raises(asyncio.CancelledError) as failed:
        await running
    assert failed.value is cancelled
    assert sent == [], "sent through the session that could not be recovered"
    assert "closing on exit failed" in caplog.text
    assert "closing the host failed" in caplog.text
    assert bool(device.files) is (term == "console")


@pytest.mark.asyncio
async def test_a_put_that_leaves_the_wrong_identity_fails_though_the_get_restores_it(
    tmp_path, monkeypatch
):
    """The next command is asked straight after each verb."""
    honest = Device.run

    async def run(self, command, **kwargs):
        after = self.transfers and self.transfers[-1] == ("put", _BARE)
        if after and command == POSIX.whoami_command and not kwargs.get("sudo"):
            answered = CommandResult(
                status=Status.Success, output=_BARE, command=command, retcode=0
            )
            return Results.collect(items=[answered])
        return await honest(self, command, **kwargs)

    async def recover(*_args):
        return None

    monkeypatch.setattr(Device, "run", run)
    monkeypatch.setattr(_identity, "leave_as_found", recover)
    with pytest.raises(PartsFailed) as failed:
        await _item(Device(unreachable=_BARE_DENIED), tmp_path, **_BARE_CELL)
    assert failed.value.parts == {"refused/put/then-answers"}


@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.asyncio
async def test_a_file_moved_beside_the_expected_error_is_not_absorbed(verb, tmp_path, monkeypatch):
    """The known defect's own answer, and a real leftover: the part fails under another name."""
    _put_answers(monkeypatch, str(_SU_ASKED))
    honest = getattr(Device, verb)

    async def leaves(self, src, dest, **kwargs):
        if kwargs.get("user") == _BARE:
            if verb == "put":
                self.files[f"{dest}/{src.name}"] = [_BARE, 0o644, "x"]
            else:
                (dest / src.name).write_bytes(b"")
        return await honest(self, src, dest, **kwargs)

    monkeypatch.setattr(Device, verb, leaves)
    facts = _bare_on("telnet", "nc")
    declared = _known(_cell(**facts))
    assert declared is not None
    with pytest.raises(PartsFailed) as failed:
        await _item(Device(carrier="nc", unreachable=_SU_ASKED), tmp_path, **facts)
    left = f"refused/{verb}/refused"
    assert failed.value.parts == _BARE_REFUSED - {left} | {left + NOT_THE_KNOWN}
    assert not isinstance(failed.value, declared.raises)


@pytest.mark.asyncio
async def test_a_missing_account_fails_the_transfer_item_naming_the_command(tmp_path):
    """Raised as the fixture's fault, before any transfer."""
    device = Device(no_account=frozenset({_BARE}))
    with pytest.raises(OwnedFileError, match='vagrant provision test2 --provision-with "common'):
        await _item(device, tmp_path, **_BARE_CELL)
    assert device.transfers == []


@pytest.mark.parametrize(
    ("carrier", "elevated"),
    [
        ("scp", False),
        ("sftp", False),
        ("nc", False),
        ("nc", True),
        ("scp", True),
    ],
    ids=["scp", "sftp", "nc", "elevated over nc", "elevated over scp"],
)
@pytest.mark.asyncio
async def test_an_unrelated_first_failure_with_a_good_repeat_is_no_denial(
    carrier, elevated, tmp_path
):
    """A staging, listener or connection failure, then a repeat that lands, fails every
    denial part on a route whose message carries a permission word."""
    device = Device(
        carrier=carrier, elevated=frozenset({_PROXY}) if elevated else frozenset(), unrelated=True
    )
    with pytest.raises(AssertionError) as failed:
        await _item(device, tmp_path, cell=Cell("modelled", "ssh", carrier), **_ELEVATED_CELL)
    role = "elevated" if elevated else "named"
    for name in (f"{role}/put/denied-file", f"{role}/put/denied-dir", f"{role}/get/denied"):
        assert f"[{name}]" in str(failed.value)


def test_the_local_work_directory_s_failed_removal_raises(tmp_path, monkeypatch):
    def refuse(path):
        raise OSError(f"cannot remove {path}")

    monkeypatch.setattr(_transferred.shutil, "rmtree", refuse)
    made = _transferred.local_work(tmp_path)
    next(made)
    with pytest.raises(OSError, match="cannot remove"):
        next(made)


@pytest.mark.asyncio
async def test_a_failed_part_is_the_item_s_verdict_whatever_the_cleanup_does(tmp_path, monkeypatch):
    """The item never removes its local directory itself (its fixture's teardown does, as an
    error of its own), so a removal that would fail cannot replace a failed part."""

    def refuse(path):
        raise OSError(f"cannot remove {path}")

    monkeypatch.setattr(_transferred.shutil, "rmtree", refuse)
    with pytest.raises(AssertionError) as failed:
        await _item(Device(leaves_empty=True), tmp_path)
    assert isinstance(failed.value, parts_failed("named/get/denied"))


@pytest.mark.asyncio
async def test_a_snapshot_reads_one_name_per_line_where_ls_alone_would_join_them():
    """Two entries in a directory are read as two, each with its own state."""
    device = Device()
    resolved = _cell(device)
    host = cast("BaseHost", device)
    async with owned_dir(host, resolved, Path(_SCRATCH), owner=_OTHER, mode=0o755) as made:
        device.files[f"{made.path}/a"] = [_OTHER, 0o644, "a"]
        device.files[f"{made.path}/b"] = [_OTHER, 0o644, "b"]
        device.dirs[f"{made.path}/d"] = (_OTHER, 0o755)
        state = await place_state(host, resolved, made.path)
        assert state is not None
        assert [(name, None if s is None else s.content) for name, s in state.entries] == [
            ("a", "a"),
            ("b", "b"),
            ("d", None),
        ]


@pytest.mark.asyncio
async def test_a_snapshot_whose_entry_read_did_not_complete_is_a_fixture_fault():
    device = Device()
    resolved = _cell(device)
    host = cast("BaseHost", device)
    async with owned_dir(host, resolved, Path(_SCRATCH), owner=_OTHER, mode=0o755) as made:
        device.files[f"{made.path}/a"] = [_OTHER, 0o644, "a"]
        device.times_out = "test -f"
        with pytest.raises(OwnedFileError, match="did not complete"):
            await place_state(host, resolved, made.path)
        device.times_out = None


# --------------------------------------------------------------------------
# The legs, and the known defects on them
# --------------------------------------------------------------------------

_LEG = "modelled-leg"
_MIDDLE = "modelled-middle"
_AS_CONNECTED_ISSUE = "#2275"


def _with_legs(
    transfer: str,
    *,
    as_via: "bool | frozenset[str]",
    legs: "tuple[str, ...]" = ("proxied",),
    breaks_another: bool = False,
    may_sudo: bool = False,
    proxy_user: bool = False,
    leg_model: "type[Device]" = Device,
    **leg_lies: Any,
) -> ResolvedCell:
    """A cell over *transfer* with each of *legs*, its login reached from the cell's login, its
    second user one with a credential of their own.

    *as_via* models a leg's transfer naming no user running as the account the
    leg connected as: on every leg, or on the legs it names, each leg's device
    behaving on its own. *breaks_another* also leaves a file after a refused get,
    which fails a part that defect does not. Where any leg has that defect over a
    transfer other than nc, the cell's own device moves files inside ``as_user()`` as its
    login, as the product does today. *may_sudo* lets the leg's login
    sudo, so root is a subject of the proxied leg; *proxy_user* declares a user
    the leg reaches through a proxy (:data:`_PROXY`, by elevation). Each leg's device is a
    *leg_model*, and *leg_lies* are its own departures (:class:`Lies`).
    """
    base = Device(
        leaves_empty=breaks_another,
        carrier=transfer,
        block_as_login=bool(as_via) and transfer != "nc",
    )

    @contextlib.asynccontextmanager
    async def open_base():
        yield base

    cell = _cell(cell=Cell("modelled", "ssh", transfer), open_host=open_base)
    built: "dict[str, ResolvedCell]" = {}
    for leg in legs:
        device = leg_model(
            login=_LEG,
            shares=base,
            no_user_as=_LOGIN if (as_via if isinstance(as_via, bool) else leg in as_via) else None,
            carrier=transfer,
            may_sudo=may_sudo,
            **leg_lies,
        )

        def open_leg(device: Device = device):
            @contextlib.asynccontextmanager
            async def opener():
                yield device

            return opener()

        built[leg] = modelled_leg(
            cell,
            leg,
            open_leg,
            login=_LEG,
            middle=_MIDDLE,
            login_sudo=SudoFact(False, may_sudo, True),
            proxy_users=(
                (ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),) if proxy_user else ()
            ),
        )
    return dataclasses.replace(cell, **built)


def _six(prefix: str) -> "list[str]":
    """The six parts of a subject asked denials, spelled here, not by the contract."""
    return [
        f"{prefix}/put/lands",
        f"{prefix}/put/keeps-owner",
        f"{prefix}/put/denied-file",
        f"{prefix}/put/denied-dir",
        f"{prefix}/get/fetched",
        f"{prefix}/get/denied",
    ]


def _as_connected(prefix: str) -> "list[str]":
    """A leg login's parts a transfer run as the connected account fails: all but
    ``keeps-owner`` and ``readable``."""
    return [name for name in _six(prefix) if not name.endswith("keeps-owner")]


_ROOT_TWO = ["elevated/put/reached", "elevated/get/reached"]

_BLOCK = ["block/put/several", "block/get/several"]
"""The parts asked inside ``as_user()``, declared over scp, sftp and ftp."""

_BLOCK_REFUSED = [f"{part}/refused" for part in _BLOCK]
"""The same on a console that serves one client, where the calls owe a refusal."""


def _both_legs(transfer: str, sudo: bool, **lies: Any) -> ResolvedCell:
    """Both legs and a declared proxy user, on a device that behaves as the product does
    today: a leg's transfer naming no user runs as the connected account over scp and sftp,
    and otto refuses the proxy user and root on the proxied leg."""
    refused = frozenset({_PROXY, ROOT_LOGIN})
    lies = dict(lies)
    return _with_legs(
        transfer,
        as_via=transfer != "nc",
        legs=("proxied", "chained"),
        may_sudo=sudo,
        proxy_user=True,
        elevation_refused=lies.pop("elevation_refused", refused),
        elevated=frozenset({_PROXY}),
        **lies,
    )


@pytest.mark.parametrize("sudo", [True, False], ids=["staging refusal", "no-sudo refusal"])
@pytest.mark.parametrize("transfer", ["scp", "sftp", "nc"])
@pytest.mark.asyncio
async def test_the_product_as_it_is_fails_exactly_as_declared(transfer, sudo, tmp_path):
    resolved = _both_legs(transfer, sudo)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(known.raises):
        await _every_item(resolved, tmp_path)


@pytest.mark.parametrize(
    ("fixed", "lies"),
    [
        ("the connected-account defect on both legs", {"as_via": False}),
        ("the proxy user alone", {"elevation_refused": frozenset({ROOT_LOGIN})}),
        ("root alone", {"elevation_refused": frozenset({_PROXY})}),
    ],
)
@pytest.mark.asyncio
async def test_fixing_one_leg_or_one_subject_alone_is_not_the_declared_failure(
    fixed, lies, tmp_path
):
    """Strict both ways: a fix that removes some declared parts changes the failed set, so
    the item fails as another class, which a strict expected failure reports."""
    resolved = _with_legs(
        "scp",
        as_via=lies.get("as_via", True),
        legs=("proxied", "chained"),
        may_sudo=True,
        proxy_user=True,
        elevation_refused=lies.get("elevation_refused", frozenset({_PROXY, ROOT_LOGIN})),
        elevated=frozenset({_PROXY}),
    )
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _every_item(resolved, tmp_path)
    assert not isinstance(failed.value, known.raises), fixed


@pytest.mark.parametrize(
    ("fixed", "broken"),
    [("proxied", "chained"), ("chained", "proxied")],
    ids=["proxied fixed, chained broken", "chained fixed, proxied broken"],
)
@pytest.mark.asyncio
async def test_one_leg_fixed_alone_fails_exactly_the_other_leg_s_share(fixed, broken, tmp_path):
    """Each leg's device behaves on its own: the fixed leg's parts pass, the item fails with
    exactly what is left of the declaration, which is another class."""
    resolved = _with_legs(
        "scp",
        as_via=frozenset({broken}),
        legs=("proxied", "chained"),
        may_sudo=True,
        proxy_user=True,
        elevation_refused=frozenset({_PROXY, ROOT_LOGIN}),
        elevated=frozenset({_PROXY}),
    )
    known = _known(resolved)
    assert known is not None
    left = [
        *_at(broken, *_as_connected("login")),
        *_at("proxied", *_six("elevated"), *_ROOT_TWO),
        *_BLOCK,
    ]
    with pytest.raises(AssertionError) as failed:
        await _every_item(resolved, tmp_path)
    assert getattr(failed.value, "parts", None) == frozenset(left)
    assert not isinstance(failed.value, known.raises)


@pytest.mark.asyncio
async def test_a_matched_refusal_whose_repeat_fails_another_way_is_not_the_declared_failure(
    tmp_path,
):
    """The proxy user's first call of each denied case raises the known refusal and its
    repeat once opened up answers a failed result: the denied parts fail under another
    name, outside the declaration."""
    resolved = _both_legs("nc", True, repeat_fails=frozenset({_PROXY}))
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _every_item(resolved, tmp_path)
    assert not isinstance(failed.value, known.raises)
    other = " (failed, but not with the known refusal)"
    assert _at("proxied", f"elevated/get/denied{other}")[0] in getattr(failed.value, "parts", set())


@pytest.mark.asyncio
async def test_a_refused_subject_that_fails_another_way_is_not_the_declared_failure(tmp_path):
    """The proxy user's transfers answer a failed result rather than the known refusal: each
    of its parts fails under another name, outside the declaration."""
    resolved = _both_legs(
        "nc", True, elevation_refused=frozenset({ROOT_LOGIN}), fails_for=frozenset({_PROXY})
    )
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _every_item(resolved, tmp_path)
    assert not isinstance(failed.value, known.raises)
    assert "not with the known refusal" in str(failed.value)


@pytest.mark.asyncio
async def test_a_refused_subject_reached_after_all_turns_the_strict_declaration_red(tmp_path):
    """Root and the proxy user reached on the leg pass their parts: the failed set shrinks
    and the item fails as another class (on nc, it passes: an XPASS)."""
    resolved = _both_legs("nc", True, elevation_refused=frozenset())
    assert _known(resolved) is not None
    await _every_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_a_no_sudo_refusal_that_is_a_probe_timeout_escapes_as_itself(tmp_path):
    """The product's timeout wording shares the refusal's prefix; it is no part's answer."""
    resolved = _both_legs("nc", False, refusal_wording="timeout")
    with pytest.raises(UnsupportedOnUserlandError, match="did not answer in time"):
        await _every_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_a_no_sudo_refusal_with_another_exit_status_escapes_as_itself(tmp_path):
    """A login with no sudo at all (status 127) shares the status's leading digit; it is no
    part's answer."""
    resolved = _both_legs("nc", False, refusal_wording="127")
    with pytest.raises(UnsupportedOnUserlandError, match="exited 127"):
        await _every_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_a_staging_refusal_naming_another_account_escapes_as_itself(tmp_path):
    """Only the refusal naming the leg's own accounts is the defect's answer."""
    resolved = _both_legs("nc", True, refusal_names="someone")
    with pytest.raises(StagingRefusedError, match="someone"):
        await _every_item(resolved, tmp_path)


@pytest.mark.parametrize("transfer", ["scp", "sftp", "nc"])
@pytest.mark.asyncio
async def test_an_honest_leg_is_not_set_up_to_fail_for_another_reason(transfer, tmp_path):
    """The leg's route decides its diagnosis as any other subject's: on a correct product
    each carrier's own denial passes the leg's parts."""
    resolved = _with_legs(transfer, as_via=False)
    assert resolved.proxied is not None
    own, named = contract.leg_subjects(resolved.proxied)
    assert own.diagnosis == contract.diagnosis(transfer, elevated=False)
    assert (own.prefix, named.prefix, named.denier) == ("login", "named", _LEG)
    assert (own.readable, named.readable, named.defect) == (True, False, None)
    await _every_item(resolved, tmp_path)


def test_the_connected_account_defect_is_declared_only_where_the_carrier_opens_its_own_ssh():
    for transfer in ("scp", "sftp"):
        known = _known(_with_legs(transfer, as_via=True))
        assert known is not None
        assert _AS_CONNECTED_ISSUE in known.reason
        assert known.raises is parts_failed(*_at("proxied", *_as_connected("login")), *_BLOCK)
    assert _known(_with_legs("nc", as_via=True)) is None
    on_nc = _cell(cell=Cell("modelled", "ssh", "nc"))
    assert _known(on_nc) is None


@pytest.mark.asyncio
async def test_a_leg_transfer_run_as_the_via_account_fails_as_declared(tmp_path):
    resolved = _with_legs("scp", as_via=True)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(known.raises):
        await _every_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_an_honest_leg_passes_so_the_strict_declaration_would_go_red(tmp_path):
    """The item passes; a strict expected failure on it reports XPASS, which fails the lane."""
    resolved = _with_legs("scp", as_via=False)
    assert _known(resolved) is not None
    await _every_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_a_sixth_part_failing_beside_the_defect_is_not_absorbed(tmp_path):
    resolved = _with_legs("scp", as_via=True, breaks_another=True)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _every_item(resolved, tmp_path)
    assert not isinstance(failed.value, known.raises)


@pytest.mark.asyncio
async def test_a_leg_whose_get_does_not_work_fails_the_readable_part_outside_the_declaration(
    tmp_path,
):
    """A leg login whose every get fails: ``get/readable`` fails beside the declared parts,
    so the item is not the declared class."""
    resolved = _with_legs("scp", as_via=True, raises_on_get=True)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _every_item(resolved, tmp_path)
    assert "[login/get/readable]" in str(failed.value)
    assert not isinstance(failed.value, known.raises)


@pytest.mark.asyncio
async def test_on_an_nc_cell_the_same_defect_fails_plainly(tmp_path):
    resolved = _with_legs("nc", as_via=True)
    assert _known(resolved) is None
    with pytest.raises(AssertionError) as failed:
        await _every_item(resolved, tmp_path)
    assert isinstance(failed.value, parts_failed(*_at("proxied", *_as_connected("login"))))


@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.asyncio
async def test_an_error_no_part_is_owed_escapes_rather_than_pass_as_the_defect(verb, tmp_path):
    """On a cell that declares the defect, a leg transfer that raises is not an expected
    failure: the error is raised as itself, not judged as a part."""
    resolved = _with_legs("scp", as_via=True, raises=frozenset({verb}))
    known = _known(resolved)
    assert known is not None
    with pytest.raises(RuntimeError, match="an error no part is owed"):
        await _every_item(resolved, tmp_path)


@pytest.mark.parametrize("transfer", ["scp", "sftp", "nc"])
@pytest.mark.asyncio
async def test_the_chained_leg_asks_its_login_alone_and_declares_where_the_carrier_ssh_s(
    transfer, tmp_path
):
    resolved = _with_legs(transfer, as_via=True, legs=("chained",))
    assert resolved.chained is not None
    (own,) = contract.leg_subjects(resolved.chained)
    assert (resolved.chained.leg, own.prefix, own.denier, own.readable) == (
        "chained",
        "login",
        _LOGIN,
        True,
    )
    known = _known(resolved)
    if transfer == "nc":
        assert known is None
        with pytest.raises(AssertionError) as failed:
            await _every_item(resolved, tmp_path)
        assert isinstance(failed.value, parts_failed(*_at("chained", *_as_connected("login"))))
        return
    assert known is not None
    assert known.raises is parts_failed(*_at("chained", *_as_connected("login")), *_BLOCK)
    with pytest.raises(known.raises):
        await _every_item(resolved, tmp_path)


# --------------------------------------------------------------------------
# A transfer that signs in for itself (ftp), and the own-credential leg
# --------------------------------------------------------------------------

_FTP = Cell("modelled", "ssh", "ftp")
_OWN_SIGN_IN_ISSUE = "#2284"
_OWN_CREDENTIAL_ISSUE = "#2283"


@pytest.mark.parametrize("verb", ["put", "get"])
def test_the_own_sign_in_refusal_matches_otto_s_sentence_and_no_other_error(verb):
    known = contract.subjects(_cell(cell=_FTP))[0].defect
    assert known is not None
    other_verb = "get" if verb == "put" else "put"

    def said(named: str) -> str:
        return (
            f"modelled: {named}(user=...) over ftp — the ftp backend authenticates separately "
            f"with its own creds"
        )

    refusal = known.refusal(verb)
    assert refusal.matches(NotImplementedError(said(verb)))
    assert not refusal.matches(NotImplementedError(f"{said(verb)}; closing failed"))
    assert not refusal.matches(NotImplementedError(said(other_verb))), "the sentences swapped"
    assert not refusal.matches(RuntimeError(said(verb)))
    embedded = "modelled: transfer ownership follows the connection's own identity"
    assert not refusal.matches(NotImplementedError(embedded))
    assert contract.subjects(_cell())[0].defect is None


def test_over_ftp_every_named_user_is_owed_and_declared_refused_and_the_login_s_parts_are_not():
    resolved = _cell(cell=_FTP)
    known = _known(resolved)
    assert known is not None
    assert known.raises is parts_failed(*_six("named"), *_ROOT_TWO, *_BLOCK)
    assert _OWN_SIGN_IN_ISSUE in known.reason
    assert {"login/put/keeps-owner", "login/put/denied-file"} <= set(_part_names(resolved))


def test_on_an_ftp_console_the_refused_parts_are_declared_since_otto_refuses_ftp_first():
    resolved = _cell(cell=Cell("modelled", "console", "ftp"))
    known = _known(resolved)
    assert known is not None
    assert known.raises is parts_failed(
        "named/put/refused", "named/get/refused", *_ROOT_TWO, *_BLOCK_REFUSED
    )


@pytest.mark.parametrize("term", ["ssh", "console"])
@pytest.mark.asyncio
async def test_the_product_over_ftp_fails_exactly_as_declared(term, tmp_path):
    resolved = _cell(Device(carrier="ftp"), cell=Cell("modelled", term, "ftp"))
    known = _known(resolved)
    assert known is not None
    with pytest.raises(known.raises):
        await _every_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_the_control_passes_over_ftp_on_the_login_alone(tmp_path):
    """A subject with a known defect gives the control no honest answer, so over ftp the
    control asks the host the login's own parts, and passes."""
    await _control(Device(carrier="ftp"), tmp_path, cell=_FTP)
    asked = contract.asked_subjects(_cell(cell=_FTP))
    assert contract.control_subjects(asked) == []


@pytest.mark.asyncio
async def test_another_not_implemented_error_over_ftp_escapes_as_itself(tmp_path):
    said = "modelled: put over ftp is not built yet"
    with pytest.raises(NotImplementedError, match="not built yet"):
        await _item(Device(carrier="ftp", own_sign_in_said=said), tmp_path, cell=_FTP)


@pytest.mark.asyncio
async def test_a_login_s_ftp_part_that_fails_is_not_absorbed(tmp_path):
    """Every ftp transfer failing (a lost connection) fails the login's own parts too, which
    no declaration holds."""
    resolved = _cell(Device(carrier="ftp", transport=True), cell=_FTP)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _every_item(resolved, tmp_path)
    assert not isinstance(failed.value, known.raises)


def _own_credential(*, signs_in_as: "str | None", terminal_as: str = _LOGIN) -> ResolvedCell:
    """An ftp cell with its own-credential leg: the same login, its transfer signed in as
    *signs_in_as* (the second user, as the product does today; ``None``: the login), its
    terminal answering as *terminal_as*."""
    base = Device(carrier="ftp")

    @contextlib.asynccontextmanager
    async def open_base():
        yield base

    leg_device = Device(login=terminal_as, shares=base, carrier="ftp", no_user_as=signs_in_as)

    @contextlib.asynccontextmanager
    async def open_leg():
        yield leg_device

    cell = _cell(cell=_FTP, open_host=open_base)
    leg = modelled_leg(cell, "own-credential", open_leg)
    return dataclasses.replace(cell, own_credential=leg)


def test_the_own_credential_leg_asks_its_login_denied_by_the_transfer_s_account():
    leg = _own_credential(signs_in_as=_OTHER).own_credential
    assert leg is not None
    asked = contract.leg_subjects(leg)
    login = asked[0]
    assert (login.prefix, login.user, login.account, login.denier) == (
        "login",
        None,
        _LOGIN,
        _OTHER,
    )
    assert [(s.prefix, s.account) for s in asked[1:]] == [
        ("named", _OTHER),
        ("elevated", ROOT_LOGIN),
    ]
    assert all(s.defect is not None for s in asked[1:])


def test_the_own_credential_union_is_the_login_s_five_and_every_user_s_parts():
    known = _known(_own_credential(signs_in_as=_OTHER))
    assert known is not None
    assert known.raises is parts_failed(
        *_six("named"),
        *_ROOT_TWO,
        *_at("own-credential", *_as_connected("login"), *_six("named"), *_ROOT_TWO),
        *_BLOCK,
    )
    assert _OWN_CREDENTIAL_ISSUE in known.reason
    assert _OWN_SIGN_IN_ISSUE in known.reason


@pytest.mark.asyncio
async def test_the_own_credential_leg_as_the_product_is_fails_exactly_as_declared(tmp_path):
    resolved = _own_credential(signs_in_as=_OTHER)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(known.raises):
        await _every_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_an_honest_own_credential_leg_turns_the_strict_declaration_red(tmp_path):
    """The leg's transfer signing in as the login passes its five parts: the failed set
    shrinks, another class."""
    resolved = _own_credential(signs_in_as=None)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _every_item(resolved, tmp_path)
    assert not isinstance(failed.value, known.raises)


def test_a_leg_s_login_is_bounded_as_another_account_s_where_a_part_of_it_is_claimed():
    """Whichever defect of the two it is, over ftp a path leg's or the own-credential leg's."""
    leg = _with_legs("ftp", as_via=True).proxied
    own = _own_credential(signs_in_as=_OTHER).own_credential
    on_nc = _with_legs("nc", as_via=False).proxied
    assert leg is not None
    assert own is not None
    assert on_nc is not None
    assert [contract.leg_subjects(one)[0].wrong_account for one in (leg, own, on_nc)] == [
        True,
        True,
        False,
    ]


def test_an_ftp_leg_that_signs_in_as_its_own_login_has_no_wrong_account(own_entries):
    """A route does not say whom a leg's ftp signs in as, so the entry for the two that sign in
    as another account is taken away here: with it, the same leg is bounded as they are."""
    leg = _cell(cell=_FTP, leg="proxied", login=_LEG, setup_login=_LOGIN, transfer_login=_LEG)
    assert contract.leg_subjects(leg)[0].wrong_account
    own_entries("")
    own = contract.leg_subjects(leg)[0]
    assert (own.account, own.wrong_account, own.defect) == (_LEG, False, None)


@pytest.mark.parametrize("part", ["keeps-owner", "denied-file"])
def test_a_defect_of_the_access_account_has_no_shape_yet(own_entries, part):
    """Nothing bounds what its checks may fail with, so an entry for one is an error."""
    own_entries(_entry(2275, f"login/put/{part}"))
    with pytest.raises(ExpectedError, match="no shape for made up"):
        contract.access_subject(_cell())


@pytest.mark.asyncio
async def test_an_own_credential_leg_whose_terminal_took_the_ftp_credential_fails_as_itself(
    tmp_path,
):
    """The leg's own host must answer as its login before any part: a terminal signed in as
    the transfer's account fails the item as itself, never as the declared five."""
    resolved = _own_credential(signs_in_as=_OTHER, terminal_as=_OTHER)
    with pytest.raises(OwnedFileError, match="the leg's own terminal must answer as"):
        await _every_item(resolved, tmp_path)


def test_the_own_credential_leg_is_predicted_no_proxied_chain_refusal():
    """A leg with no hops has no proxied chain to refuse: its users' known refusal is ftp's
    alone, so it goes once that is fixed."""
    leg = _own_credential(signs_in_as=_OTHER).own_credential
    assert leg is not None
    root = contract.leg_subjects(leg)[-1]
    assert root.account == ROOT_LOGIN
    assert root.defect is not None
    assert root.defect.put.raises is NotImplementedError


def _entry(issue: int, *fails: str) -> str:
    """An entry of the transfer row for every route."""
    listed = ", ".join(f'"{part}"' for part in fails)
    return (
        f'[[identity-transfer.known_failure]]\nissue = {issue}\nsays = "made up"\n'
        f"where = {{}}\nfails = [{listed}]\n"
    )


def test_an_entry_on_a_later_part_alone_gives_the_subject_its_defect(own_entries):
    """Else any refusal would pass for the known one on a subject whose first part has none."""
    own_entries(_entry(2284, "named/get/denied") + _entry(2275, "login/get/denied"))
    (named, _root) = contract.subjects(_cell())
    assert named.defect is not None
    leg = _with_legs("scp", as_via=True).proxied
    assert leg is not None
    assert contract.leg_subjects(leg)[0].wrong_account


@pytest.mark.parametrize(
    ("entries", "said"),
    [
        (_entry(2284, "named/put/*") + _entry(1823, "named/get/*"), "two issues"),
        (_entry(2290, "named/put/lands"), "no shape for what #2290 does"),
        (_entry(2306, "named/put/lands"), "no shape for what #2306 does"),
    ],
    ids=["two issues", "an unknown issue", "another role's issue"],
)
def test_a_subject_whose_defect_has_no_one_shape_is_an_error(own_entries, entries, said):
    own_entries(entries)
    with pytest.raises(ExpectedError, match=said):
        contract.subjects(_cell())


@pytest.mark.asyncio
async def test_with_no_entry_a_refusal_in_the_known_shape_fails_the_item(own_entries, tmp_path):
    """Nobody expects it then: it escapes as itself, and is no part's answer."""
    resolved = _cell(Device(carrier="ftp"), cell=_FTP)
    own_entries("")
    assert _known(resolved) is None
    with pytest.raises(NotImplementedError, match="authenticates separately"):
        await _every_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_a_refusal_that_left_a_file_fails_the_item_as_itself(tmp_path, monkeypatch):
    """A known refusal is a part's answer only where it changed nothing: one that left a
    file where the put was asked fails the item as itself."""
    device = Device(carrier="ftp")
    real = device.put

    async def put_and_leave(src, dest, *, user=None, show_progress=True):
        if user is not None:
            device.files[f"{dest}/left-behind"] = [_LOGIN, 0o644, "x"]
        return await real(src, dest, user=user, show_progress=show_progress)

    monkeypatch.setattr(device, "put", put_and_leave)
    resolved = _cell(device, cell=_FTP)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError, match="changed") as failed:
        await _every_item(resolved, tmp_path)
    assert not isinstance(failed.value, known.raises)


@pytest.mark.parametrize(
    ("shape", "failed", "block"),
    [
        ("get_shape", {"login/get/denied"}, _BLOCK[1]),
        ("put_shape", {"login/put/denied-file", "login/put/denied-dir"}, _BLOCK[0]),
    ],
)
@pytest.mark.asyncio
async def test_a_broken_ftp_denial_shape_turns_the_login_s_parts_red(
    shape, failed, block, tmp_path, monkeypatch
):
    """On an ftp cell the login, which ftp signs in as, is asked a denied get and a denied
    directory beside its denied file: a shape that no longer reads the server's 550 or 553
    fails exactly those parts beside the declared ones, and the block's part of that verb,
    whose bound reads the same shape, is no longer the known one."""
    broken = dataclasses.replace(contract.CARRIER_DIAGNOSES["ftp"], **{shape: r"never {path}"})
    monkeypatch.setitem(contract.CARRIER_DIAGNOSES, "ftp", broken)
    resolved = _cell(Device(carrier="ftp"), cell=_FTP)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as raised:
        await _every_item(resolved, tmp_path)
    unbounded = known.raises.parts - {block} | {f"{block}{NOT_THE_KNOWN}"}
    assert getattr(raised.value, "parts", None) == unbounded | failed


def test_over_ftp_the_login_is_asked_a_denied_directory_and_get_and_over_scp_not():
    assert {"login/put/denied-dir", "login/get/denied"} <= set(_part_names(_cell(cell=_FTP)))
    assert "login/get/denied" not in _part_names(_cell())


@pytest.mark.asyncio
async def test_a_wrong_account_lands_that_fails_another_way_is_not_absorbed(tmp_path):
    """A leg login's ``put/lands`` counts toward the wrong-account declaration only when the
    put was refused for permission: refused by a lost connection, it fails under another
    name."""
    resolved = _with_legs("scp", as_via=True, unrelated=True)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as raised:
        await _every_item(resolved, tmp_path)
    parts = getattr(raised.value, "parts", frozenset())
    assert _at("proxied", "login/put/lands (failed, but not with the known refusal)")[0] in parts
    assert not isinstance(raised.value, known.raises)


@pytest.mark.asyncio
async def test_a_wrong_account_denial_part_lost_alone_is_not_absorbed(tmp_path):
    """On a wrong-account leg login, ``get/denied`` counts toward the declaration only where
    the get succeeded as the other account: a lost connection on that get alone is named as
    not the known failure, and the rest stays declared."""
    resolved = _with_legs("scp", as_via=True, loses_get=(_LOGIN, 0o600))
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as raised:
        await _every_item(resolved, tmp_path)
    parts = getattr(raised.value, "parts", frozenset())
    other = " (failed, but not with the known refusal)"
    assert parts == (known.raises.parts - set(_at("proxied", "login/get/denied"))) | set(
        _at("proxied", f"login/get/denied{other}")
    )


@pytest.mark.asyncio
async def test_a_wrong_account_refused_get_that_left_an_empty_file_is_not_absorbed(tmp_path):
    """``get/fetched`` refused for permission counts toward the declaration only where it
    left nothing locally."""
    resolved = _with_legs("scp", as_via=True, leaves_empty=True)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as raised:
        await _every_item(resolved, tmp_path)
    parts = getattr(raised.value, "parts", frozenset())
    assert _at("proxied", "login/get/fetched (failed, but not with the known refusal)")[0] in parts
    assert not isinstance(raised.value, known.raises)


@pytest.mark.parametrize(
    ("facts", "asks"),
    [
        ({"cell": _FTP}, True),
        ({"cell": Cell("modelled", "console", "scp")}, True),
        (
            {
                "switch_user": None,
                "proxy_users": (ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),),
            },
            True,
        ),
        ({"switch_user": None, "proxy_users": ()}, True),
        ({}, False),
    ],
    ids=["ftp", "console", "elevated only", "root only", "a user with a credential"],
)
def test_the_login_is_asked_denials_where_no_named_user_answers_one_over_the_carrier(facts, asks):
    resolved = _cell(**facts)
    assert contract.login_asks_denials(resolved) is asks
    names = set(_part_names(resolved))
    assert ({"login/put/denied-dir", "login/get/denied"} <= names) is asks


@pytest.mark.asyncio
async def test_a_wrong_account_denied_get_whose_repeat_is_lost_is_not_absorbed(tmp_path):
    """``get/denied`` counts toward the wrong-account declaration only with the whole ask
    working: its unexpected success, then a repeat once opened that comes back byte for
    byte. A repeat that loses the connection is named as not the known failure."""
    resolved = _with_legs("scp", as_via=True, repeat_fails=frozenset({None}))
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as raised:
        await _every_item(resolved, tmp_path)
    other = " (failed, but not with the known refusal)"
    assert getattr(raised.value, "parts", None) == (
        known.raises.parts - set(_at("proxied", "login/get/denied"))
    ) | set(_at("proxied", f"login/get/denied{other}"))


@pytest.mark.asyncio
async def test_a_wrong_account_denied_get_whose_repeat_writes_nothing_is_not_absorbed(tmp_path):
    """The repeat of a wrong-account ``get/denied`` fetches into a fresh destination: a repeat
    that answers success without writing cannot pass off the first get's copy, so the part is
    named as not the known failure."""
    resolved = _with_legs("scp", as_via=True, repeat_writes_nothing=True)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as raised:
        await _every_item(resolved, tmp_path)
    other = " (failed, but not with the known refusal)"
    assert getattr(raised.value, "parts", None) == (
        known.raises.parts - set(_at("proxied", "login/get/denied"))
    ) | set(_at("proxied", f"login/get/denied{other}"))


def test_a_skipped_transfer_is_no_success():
    assert contract.succeeded(Result(status=Status.Success))
    assert not contract.succeeded(Result(status=Status.Skipped))
    assert not contract.succeeded(RuntimeError("raised"))


@pytest.mark.asyncio
async def test_a_wrong_account_refused_get_that_left_another_file_is_not_absorbed(tmp_path):
    """ "Left nothing" is judged on the whole fresh destination: a partial file of another
    name fails ``get/fetched`` under another name."""
    resolved = _with_legs("scp", as_via=True, leaves_stray=True)
    known = _known(resolved)
    assert known is not None
    with pytest.raises(AssertionError) as raised:
        await _every_item(resolved, tmp_path)
    parts = getattr(raised.value, "parts", frozenset())
    assert _at("proxied", "login/get/fetched (failed, but not with the known refusal)")[0] in parts


# --------------------------------------------------------------------------
# Several files in one call, inside as_user()
# --------------------------------------------------------------------------

_NC_CELL = Cell("modelled", "ssh", "nc")


async def _failed_in_the_block(device: Device, tmp_path: Path) -> "frozenset[str]":
    """The parts the item fails on *device*, a cell with no leg over its carrier."""
    cell = Cell("modelled", "ssh", device.carrier)
    try:
        await _item(device, tmp_path, cell=cell)
    except PartsFailed as failed:
        return failed.parts
    return frozenset()


def test_a_block_is_asked_for_each_user_with_a_login_of_their_own_and_no_other():
    proxy = (ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),)
    (block,) = contract.block_subjects(_cell(proxy_users=proxy))
    assert (block.prefix, block.user, block.account, block.denier, block.block) == (
        "block",
        None,
        _OTHER,
        _LOGIN,
        _OTHER,
    )
    assert contract.subject_parts(block) == _BLOCK
    assert contract.block_subjects(_cell(switch_user=None, proxy_users=proxy)) == []


@pytest.mark.parametrize("carrier", ["scp", "sftp", "ftp"])
def test_on_a_console_a_block_owes_the_refusal_a_transfer_naming_its_user_does(carrier):
    resolved = _cell(cell=Cell("modelled", "console", carrier))
    (block,) = contract.block_subjects(resolved)
    named = next(one for one in contract.subjects(resolved) if one.user == _OTHER)
    assert block.refusal is not None
    assert block.refusal == named.refusal
    assert contract.subject_parts(block) == _BLOCK_REFUSED
    known = _known(resolved)
    assert known is not None
    assert set(_BLOCK_REFUSED) <= known.raises.parts
    assert "#2306" in known.reason
    assert contract.block_subjects(_cell())[0].refusal is None


async def _failed_on_a_console(tmp_path: Path, carrier: str = "scp", **lies) -> "frozenset[str]":
    """The parts the item fails on a console over *carrier* whose device refuses ``user=``."""
    device = Device(carrier=carrier, refuses=frozenset({_OTHER}), **lies)
    try:
        await _item(device, tmp_path, cell=Cell("modelled", "console", carrier))
    except PartsFailed as failed:
        assert device.files == {}
        return failed.parts
    return frozenset()


@pytest.mark.parametrize("carrier", ["scp", "sftp", "ftp"])
@pytest.mark.asyncio
async def test_on_a_console_a_block_whose_files_go_as_the_login_fails_as_declared(
    carrier, tmp_path
):
    known = _known(_cell(cell=Cell("modelled", "console", carrier)))
    assert known is not None
    failed = await _failed_on_a_console(tmp_path, carrier, block_as_login=True)
    assert failed == known.raises.parts


@pytest.mark.parametrize("carrier", ["scp", "sftp"])
@pytest.mark.asyncio
async def test_on_a_console_a_block_that_refuses_passes(carrier, tmp_path):
    assert await _failed_on_a_console(tmp_path, carrier) == frozenset()


@pytest.mark.parametrize("odd_one", ["lost", "skipped"])
@pytest.mark.asyncio
async def test_on_a_console_one_file_apart_is_not_absorbed(odd_one, tmp_path):
    failed = await _failed_on_a_console(tmp_path, block_as_login=True, odd_one=odd_one)
    assert failed == {f"{part}{NOT_THE_KNOWN}" for part in _BLOCK_REFUSED}


@pytest.mark.parametrize(
    "lies", [{}, {"block_as_login": True, "odd_one": "user"}], ids=["every file", "one file"]
)
@pytest.mark.asyncio
async def test_on_a_console_a_block_whose_files_go_as_its_user_is_not_absorbed(lies, tmp_path):
    """Moved as the user the block names, a refusal is owed all the same."""
    device = Device(**lies)
    with pytest.raises(PartsFailed) as failed:
        await _item(device, tmp_path, **_CONSOLE)
    assert {f"{part}{NOT_THE_KNOWN}" for part in _BLOCK_REFUSED} <= failed.value.parts


@pytest.mark.parametrize("block_as_login", [True, False], ids=["today", "fixed"])
@pytest.mark.parametrize("carrier", ["scp", "sftp", "ftp"])
@pytest.mark.asyncio
async def test_the_console_control_passes_whether_the_block_is_broken_or_not(
    carrier, block_as_login, tmp_path
):
    refused = frozenset({_OTHER})
    device = Device(carrier=carrier, refuses=refused, block_as_login=block_as_login)
    await _control(device, tmp_path, cell=Cell("modelled", "console", carrier))
    assert device.files == {}


@pytest.mark.parametrize(
    "facts",
    [{"kind": "local"}, {"login_stand_in": True}, {"login": None}],
    ids=["on the runner", "a stand-in login", "an unknown login"],
)
def test_a_cell_whose_file_permissions_are_not_real_is_not_asked(facts):
    """Though it names a user with a login of their own, whom a block may be entered for."""
    resolved = _cell(**facts)
    assert [target.user for target in as_user_targets(resolved)] == [_OTHER]
    assert not contract.applicable_cell(resolved)
    assert contract.applicable_cell(_cell())


@pytest.mark.parametrize("carrier", ["scp", "sftp", "ftp"])
@pytest.mark.asyncio
async def test_a_block_whose_every_file_is_refused_as_the_login_fails_as_declared(
    carrier, tmp_path
):
    device = Device(carrier=carrier, block_as_login=True)
    known = _known(_cell(cell=Cell("modelled", "ssh", carrier)))
    assert known is not None
    assert "#2306" in known.reason
    failed = await _failed_in_the_block(device, tmp_path)
    assert failed == known.raises.parts
    assert set(_BLOCK) <= failed


@pytest.mark.parametrize("carrier", ["scp", "sftp", "nc"])
@pytest.mark.parametrize("odd_one", ["login", "lost", "changed", "skipped"])
@pytest.mark.asyncio
async def test_one_file_of_several_not_the_user_s_fails_outside_the_declaration(
    odd_one, carrier, tmp_path
):
    """The rest are the block's user's, so the call is not the known break where the carrier
    has it, and a plain failure where it has not."""
    failed = await _failed_in_the_block(Device(carrier=carrier, odd_one=odd_one), tmp_path)
    suffix = "" if carrier == "nc" else NOT_THE_KNOWN
    assert failed == {f"{part}{suffix}" for part in _BLOCK}


@pytest.mark.parametrize("odd_one", ["user", "lost", "skipped"])
@pytest.mark.asyncio
async def test_the_known_break_with_one_file_apart_is_not_absorbed(odd_one, tmp_path):
    """Every file but one is refused as the login's: the one moved as the user, lost another
    way, or answered as moved, takes the call outside the declaration."""
    device = Device(block_as_login=True, odd_one=odd_one)
    failed = await _failed_in_the_block(device, tmp_path)
    assert failed == {f"{part}{NOT_THE_KNOWN}" for part in _BLOCK}


@pytest.mark.asyncio
async def test_a_refused_get_of_several_that_left_a_file_is_not_absorbed(tmp_path):
    device = Device(block_as_login=True, leaves_stray=True)
    failed = await _failed_in_the_block(device, tmp_path)
    assert f"{_BLOCK[1]}{NOT_THE_KNOWN}" in failed
    assert _BLOCK[0] in failed


@pytest.mark.asyncio
async def test_the_block_holds_the_calls_and_none_of_the_fixture_s_steps(tmp_path):
    device = Device(carrier="nc")
    inside: "list[str]" = []
    run = device.run

    async def noted(command, **kwargs):
        if device.block is not None:
            inside.append(command)
        return await run(command, **kwargs)

    device.run = noted  # type: ignore[method-assign]
    await _item(device, tmp_path, cell=_NC_CELL)
    assert inside == []
    assert device.files == {}
    assert set(device.dirs) == {str(_SCRATCH)}


@pytest.mark.parametrize("road", ROADS)
@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.parametrize("carrier", ["scp", "nc"])
@pytest.mark.asyncio
async def test_a_transfer_that_leaves_the_session_another_user_s_fails_the_item(
    carrier, verb, road, tmp_path
):
    """The file moved as it should, and nothing but a plain call on that session shows it. It
    is no part's failure, so no declared one absorbs it, and the session is given back."""
    device = stranded_by(Device, road, verb)(carrier=carrier)
    with pytest.raises(AssertionError, match=rf"naming no user after a {verb}.*{_OTHER}") as failed:
        await _item(device, tmp_path, cell=Cell("modelled", "ssh", carrier))
    assert not isinstance(failed.value, PartsFailed)
    assert (device.closes, device.stays, device.files) == (1, None, {})


@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.asyncio
async def test_a_failed_transfer_of_the_login_s_own_that_strands_the_session_fails_the_item(
    verb, tmp_path
):
    """It names nobody and is denied as it should be, so its part passes; the next call says so,
    and what the transfer itself said stands beside it."""
    device = stranded_by(Device, OWN_ROAD, verb)(carrier="ftp", block_as_login=False)
    with pytest.raises(AssertionError, match=f"after a {verb} naming no user") as failed:
        await _item(device, tmp_path, cell=Cell("modelled", "ssh", "ftp"))
    assert not isinstance(failed.value, PartsFailed)
    assert STRANGER in str(failed.value)
    assert "did not transfer: " in str(failed.value)
    assert (device.closes, device.stays, device.files) == (1, None, {})


@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.parametrize("term", ["ssh", "console"])
@pytest.mark.asyncio
async def test_a_known_refusal_over_ftp_that_leaves_the_session_another_user_s_fails_the_item(
    term, verb, tmp_path
):
    """otto raises it instead of the owed transfer, which the parts are expected to fail by: the
    session it leaves is asked all the same, and what is found is no expected failure."""
    device = stranded_by(Device, "user", verb, user=_OTHER)(carrier="ftp")

    async def logout():
        await device.close()
        return _OK

    device.logout = logout
    with pytest.raises(AssertionError, match=f"after a {verb} as {_OTHER}") as failed:
        await _item(device, tmp_path, cell=Cell("modelled", term, "ftp"))
    assert not isinstance(failed.value, PartsFailed)
    assert (device.closes, device.stays, device.files) == (1, None, {})


@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.parametrize("sudo", [True, False], ids=["staging refusal", "no-sudo refusal"])
@pytest.mark.asyncio
async def test_a_known_refusal_on_a_leg_that_leaves_the_session_another_user_s_fails_the_item(
    sudo, verb, tmp_path
):
    """The same of the refusals an elevated transfer on a proxied login is expected to raise."""
    resolved = _both_legs("nc", sudo, leg_model=stranded_by(Device, "user", verb, user=_PROXY))
    with pytest.raises(AssertionError, match=f"after a {verb} as {_PROXY}") as failed:
        await _every_item(resolved, tmp_path)
    assert not isinstance(failed.value, PartsFailed)


@pytest.mark.asyncio
async def test_a_transfer_a_console_refuses_leaves_the_session_its_login_s_too(tmp_path):
    """Inside the block the refusal is owed, and so is the login after it."""
    device = stranded_by(Device, "as_user", "put")(refuses=frozenset({_OTHER}))
    resets = []

    async def logout():
        resets.append(device.stays)
        await device.close()
        return _OK

    device.logout = logout
    with pytest.raises(AssertionError, match="naming no user after a put") as failed:
        await _item(device, tmp_path, **_CONSOLE)
    assert not isinstance(failed.value, PartsFailed)
    assert resets == [_OTHER]


_SENT = tuple((Path(f"/local/{n}.bin"), f"t{n}") for n in range(contract.SEVERAL))
_ALL_DONE = Result(status=Status.Success, value={path: _OK for path, _ in _SENT})
_SURPLUS = dataclasses.replace(_ALL_DONE, value={**_ALL_DONE.value, Path("/local/x.bin"): _OK})
"""Every file moved, and an entry for one that was not in the call."""


def _state(owner: str, token: str) -> FileState:
    return FileState(owner=owner, mode=0o644, size=len(file_bytes(token)), content=token)


def _got(**changed) -> "contract.SeveralGot":
    """Every file of :data:`_SENT` fetched, and still on the host as it was placed."""
    placed = tuple(OwnedFile(path, token, "u") for path, token in _SENT)
    whole = contract.SeveralGot(
        _ALL_DONE,
        tuple((file.path.name, file_bytes(file.token)) for file in placed),
        placed,
        {file.path: _as_placed(file) for file in placed},
    )
    return dataclasses.replace(whole, **changed)


def _as_placed(file: OwnedFile) -> FileState:
    return dataclasses.replace(_state(file.owner, file.token), mode=file.mode)


def _several(**changed) -> "contract.SeveralPut":
    entries = tuple((path.name, _state("u", token)) for path, token in _SENT)
    whole = contract.SeveralPut(
        _ALL_DONE, _SENT, Path("/remote"), PlaceState("u", contract.OWN_DIR_MODE, entries)
    )
    return dataclasses.replace(whole, **changed)


def _with(*entries) -> "contract.SeveralPut":
    whole = _several()
    assert whole.after is not None
    kept = tuple(whole.after.entries)
    return _several(after=dataclasses.replace(whole.after, entries=(*entries, *kept[1:])))


def test_the_put_of_several_is_judged_file_by_file():
    contract.judge_several_put(_several(), "u", _LABEL, "w")
    one_failed = {**_ALL_DONE.value, _SENT[0][0]: Result(status=Status.Error)}
    wrong = {
        "one file the login's": _with(("0.bin", _state("login", "t0"))),
        "all the login's": _several(
            after=PlaceState("u", 0o700, tuple((p.name, _state("login", t)) for p, t in _SENT))
        ),
        "one file's bytes another's": _with(("0.bin", _state("u", "t1"))),
        "one file missing": _with(),
        "one entry no file": _with(("0.bin", None)),
        "a file no one sent": _with(("0.bin", _state("u", "t0")), ("x", _state("u", "x"))),
        "no directory": _several(after=None),
        "a failed call": _several(got=dataclasses.replace(_ALL_DONE, status=Status.Error)),
        "a file's own failure": _several(got=dataclasses.replace(_ALL_DONE, value=one_failed)),
        "an entry for a file no one sent": _several(got=_SURPLUS),
        "a success that names no file": _several(got=Result(status=Status.Success, value="done")),
    }
    for name, seen in wrong.items():
        with pytest.raises(AssertionError):
            contract.judge_several_put(seen, "u", _LABEL, name)


def test_a_mixed_put_names_the_file_that_is_not_the_user_s_and_no_other():
    with pytest.raises(AssertionError) as failed:
        contract.judge_several_put(_with(("0.bin", _state("login", "t0"))), "u", _LABEL, "w")
    assert "0.bin" in str(failed.value)
    assert "1.bin" not in str(failed.value)


def test_the_get_of_several_is_judged_file_by_file():
    whole = _got()
    held = whole.held
    first = _SENT[0][0]
    contract.judge_several_got(whole, _LABEL, "w")
    one_failed = {**_ALL_DONE.value, _SENT[0][0]: Result(status=Status.Error)}
    for changed in (
        {"held": held[1:]},
        {"held": (("0.bin", held[1][1]), *held[1:])},
        {"held": (*held, ("x", b""))},
        {"got": dataclasses.replace(_ALL_DONE, status=Status.Error)},
        {"got": dataclasses.replace(_ALL_DONE, value=one_failed)},
        {"got": Result(status=Status.Success)},
        {"got": Result(status=Status.Success, value="done")},
        {"got": _SURPLUS},
        {"there": {**whole.there, first: None}},
        {"there": {**whole.there, first: _state("u", "t0")}},
    ):
        with pytest.raises(AssertionError):
            contract.judge_several_got(dataclasses.replace(whole, **changed), _LABEL, "w")


def _refused(diagnosed: str, verb: str) -> Result:
    """Every file of :data:`_SENT` refused by *diagnosed*'s own measured denial."""
    entries = {}
    for path, _ in _SENT:
        remote = path if verb == "get" else Path("/remote") / path.name
        said = _DENIALS[diagnosed][verb].format(path=remote)
        entries[path] = Result(status=Status.Error, msg=f"{path}: {said}")
    return aggregate_transfer(per_file=entries)


@pytest.mark.parametrize("carrier", ["scp", "sftp", "ftp"])
def test_the_bound_takes_the_measured_refusal_of_every_file_and_nothing_else(carrier):
    (block,) = contract.block_subjects(_cell(cell=Cell("modelled", "ssh", carrier)))
    empty = PlaceState(_OTHER, contract.OWN_DIR_MODE, ())
    first = _SENT[0][0]
    stray = ((first.name, _state(_OTHER, "t0")),)
    for verb in ("put", "get"):
        refused = _refused(carrier, verb)

        def known(got: Result, *, verb: str = verb, left: tuple = ()) -> bool:
            if verb == "put":
                after = dataclasses.replace(empty, entries=left)
                seen = contract.SeveralPut(got, _SENT, Path("/remote"), after)
                return contract.put_all_refused(seen, block)
            held = tuple((name, b"x") for name, _ in left)
            return contract.get_none_fetched(_got(got=got, held=held), block)

        def one(entry: Result, *, refused: Result = refused) -> Result:
            return dataclasses.replace(refused, value={**refused.value, first: entry})

        assert known(refused)
        assert not known(refused, left=stray)
        assert not known(one(_OK))
        assert not known(one(_OK), left=stray)
        assert not known(one(Result(status=Status.Error, msg=f"{first}: Connection lost")))
        assert not known(one(dataclasses.replace(refused.value[first], status=Status.Success)))
        assert not known(dataclasses.replace(refused, status=Status.Success))
        assert not known(dataclasses.replace(refused, status=Status.Failed))
        assert not known(one(dataclasses.replace(refused.value[first], status=Status.Failed)))
        fewer = {path: entry for path, entry in refused.value.items() if path != first}
        assert not known(dataclasses.replace(refused, value=fewer))
        assert not known(_ALL_DONE)
        for value in (None, "refused", dict.fromkeys(refused.value, "refused")):
            assert not known(dataclasses.replace(refused, value=value))
        surplus = {**refused.value, Path("/local/x.bin"): refused.value[first]}
        assert not known(dataclasses.replace(refused, value=surplus))


@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.parametrize("carrier", ["scp", "sftp", "ftp"])
def test_the_bound_takes_each_file_s_own_denial_and_no_other(carrier, verb):
    """An entry about another path, two files' entries swapped, and an error of the runner's
    own file system are each not the carrier's denial of that entry's file."""
    (block,) = contract.block_subjects(_cell(cell=Cell("modelled", "ssh", carrier)))
    refused = _refused(carrier, verb)
    (first, _), (second, _) = _SENT[:2]
    said = refused.value[first].msg
    folder = "/remote/" if "/remote/" in said else "/local/"
    entries = {
        "another remote path": {first: said.replace(first.name, "x.bin")},
        "another directory": {first: said.replace(folder, "/elsewhere/")},
        "swapped": {first: refused.value[second].msg, second: said},
        "the runner's own": {first: f"{first}: [Errno 13] Permission denied: '{first}'"},
        "more than the denial": {first: f"{first}: Connection lost; {said}"},
        "the denial, then more": {first: f"{said}; Connection lost"},
        "the denial, then a line": {first: f"{said}\n"},
    }
    if carrier == "ftp":
        code = "553" if verb == "put" else "550"
        entries["another reply"] = {first: said.replace(f"got {code}", "got 452")}
        entries["the code elsewhere"] = {
            first: said.replace(f"got {code}", "got 452") + f" ({code})"
        }

    def known(got: Result) -> bool:
        if verb == "get":
            return contract.get_none_fetched(_got(got=got, held=()), block)
        after = PlaceState(_OTHER, contract.OWN_DIR_MODE, ())
        return contract.put_all_refused(
            contract.SeveralPut(got, _SENT, Path("/remote"), after), block
        )

    assert known(refused)
    for name, changed in entries.items():
        said_so = {path: Result(status=Status.Error, msg=msg) for path, msg in changed.items()}
        assert said_so != {path: refused.value[path] for path in said_so}, name
        got = aggregate_transfer(per_file={**refused.value, **said_so})
        assert not known(got), name


def test_a_refused_get_of_several_that_took_a_file_away_is_not_the_known_break():
    (block,) = contract.block_subjects(_cell())
    whole = _got(got=_refused("scp", "get"), held=())
    assert contract.get_none_fetched(whole, block)
    gone = {**whole.there, _SENT[0][0]: None}
    assert not contract.get_none_fetched(dataclasses.replace(whole, there=gone), block)


@pytest.mark.parametrize("lies", [{"carrier": "nc"}, {"block_as_login": True}], ids=["nc", "scp"])
@pytest.mark.asyncio
async def test_a_get_of_several_that_takes_a_remote_file_away_fails_its_part(lies, tmp_path):
    device = Device(takes_away=True, **lies)
    failed = await _failed_in_the_block(device, tmp_path)
    suffix = "" if device.carrier == "nc" else NOT_THE_KNOWN
    assert f"{_BLOCK[1]}{suffix}" in failed
    assert device.files == {}


@pytest.mark.asyncio
async def test_on_a_console_a_refused_get_that_takes_a_remote_file_away_fails_its_part(tmp_path):
    failed = await _failed_on_a_console(tmp_path, takes_away=True)
    assert failed == {f"{_BLOCK_REFUSED[1]}{NOT_THE_KNOWN}"}


@pytest.mark.parametrize("carrier", ["scp", "sftp", "ftp"])
@pytest.mark.parametrize("verb", ["put", "get"])
def test_a_single_file_s_denial_is_its_failed_entry_s(verb, carrier):
    """An entry that answered success, or has none, is no denial, whatever the text says."""
    key = _SENT[0][0]
    path = key if verb == "get" else Path("/remote") / key.name
    denial = _transferred.failed_result(key, f"{key}: {_DENIALS[carrier][verb].format(path=path)}")
    route = contract.diagnosis(carrier, elevated=False)
    assert contract.carrier_denied(denial, route, verb, key, path)
    done = dataclasses.replace(denial.value[key], status=Status.Success)
    for value in ({key: done}, {}, None):
        got = dataclasses.replace(denial, value=value)
        assert not contract.carrier_denied(got, route, verb, key, path)


class _Returns(Device):
    """A device whose transfers return the refusal they should raise."""

    async def put(self, *args, **kwargs):
        try:
            return await super().put(*args, **kwargs)
        except ConsoleError as refused:
            return refused


@pytest.mark.asyncio
async def test_a_refusal_returned_and_not_raised_fails_the_item_as_itself(tmp_path):
    device = _Returns(refuses=frozenset({_OTHER}))
    with pytest.raises(TypeError, match="returned ConsoleError"):
        await _item(device, tmp_path, **_CONSOLE)


@pytest.mark.asyncio
async def test_the_bounds_read_each_entry_s_own_status(tmp_path, monkeypatch):
    """The control's entry answered as moved keeps its denial's words, and nothing is there:
    only its status tells."""
    monkeypatch.setattr(contract, "entry_failed", lambda *_args: True)
    monkeypatch.setattr(contract, "entry_errored", lambda *_args: True)
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _control(Device(), tmp_path)
    said = str(failed.value)
    for verb in ("put", "get"):
        assert f"{verb} with one file answered as moved, taken for the known break" in said
    assert "one file lost" not in said
    assert "though refused" not in said


def test_a_put_of_several_refused_at_another_directory_is_not_the_known_break():
    """The directory must still be the one placed, the user's and closed to the login."""
    (block,) = contract.block_subjects(_cell())
    refused = _refused("scp", "put")
    for after in (
        None,
        PlaceState(_LOGIN, contract.OWN_DIR_MODE, ()),
        PlaceState(_OTHER, 0o755, ()),
    ):
        seen = contract.SeveralPut(refused, _SENT, Path("/remote"), after)
        assert not contract.put_all_refused(seen, block)


@pytest.mark.parametrize("block_as_login", [True, False], ids=["today", "fixed"])
@pytest.mark.parametrize("carrier", ["scp", "sftp", "nc", "ftp"])
@pytest.mark.asyncio
async def test_the_control_passes_whether_the_block_is_broken_or_not(
    carrier, block_as_login, tmp_path
):
    device = Device(carrier=carrier, block_as_login=block_as_login)
    await _control(device, tmp_path, cell=Cell("modelled", "ssh", carrier))
    assert device.files == {}


@pytest.mark.parametrize(
    ("judge", "lax", "offers"),
    [
        (
            "judge_several_put",
            None,
            [
                "put with one file of several the login's",
                "put with one file's bytes wrong",
                "put with one file missing",
            ],
        ),
        (
            "judge_several_got",
            None,
            [
                "get with one file's bytes wrong",
                "get with one file missing",
                "get with one file gone from the host",
            ],
        ),
        (
            "put_all_refused",
            True,
            [
                "put with one file there though refused, taken for the known break",
                "put with one file answered as moved, taken for the known break",
                "put with one file lost, taken for the known break",
            ],
        ),
        (
            "get_none_fetched",
            True,
            [
                "get with one file there though refused, taken for the known break",
                "get with one file answered as moved, taken for the known break",
                "get with one file lost, taken for the known break",
            ],
        ),
    ],
)
@pytest.mark.asyncio
async def test_each_judge_of_several_made_lax_is_caught_by_the_control(
    judge, lax, offers, tmp_path, monkeypatch
):
    monkeypatch.setattr(contract, judge, lambda *_args: lax)
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _control(Device(), tmp_path)
    for offer in offers:
        assert f"block ({_OTHER})'s {offer}" in str(failed.value)


# --------------------------------------------------------------------------
# Each leg's own control
# --------------------------------------------------------------------------


def _leg_today(leg: str, transfer: str) -> ResolvedCell:
    """That leg as the product answers it today."""
    own = leg == "own-credential"
    whole = _own_credential(signs_in_as=_OTHER) if own else _both_legs(transfer, True)
    found = leg_of(whole, leg)
    assert found is not None
    return found


_EACH_LEG = [
    *((leg, transfer) for leg in ("proxied", "chained") for transfer in ("scp", "sftp", "nc")),
    ("own-credential", "ftp"),
]


@pytest.mark.parametrize(("leg", "transfer"), _EACH_LEG)
@pytest.mark.asyncio
async def test_each_leg_s_control_passes_on_the_product_as_it_is(leg, transfer, tmp_path):
    await _every_control(_leg_today(leg, transfer), tmp_path)


@pytest.mark.parametrize("transfer", ["scp", "sftp", "ftp"])
@pytest.mark.parametrize("leg", ["proxied", "chained"])
@pytest.mark.asyncio
async def test_a_leg_whose_defect_is_fixed_needs_its_facts_changed_too(leg, transfer, tmp_path):
    """The declaration and the control read one fact, so the fix changes both at once: with
    today's fact the control of a right leg fails."""
    whole = _with_legs(transfer, as_via=False, legs=(leg,))
    found = leg_of(whole, leg)
    assert found is not None
    with pytest.raises(AssertionError):
        await _every_control(found, tmp_path)


@pytest.mark.parametrize(
    ("leg", "transfer", "judge", "lax", "offers"),
    [
        ("proxied", "scp", "judge_state", None, ["with one byte changed", "with another owner"]),
        ("chained", "nc", "judge_state", None, ["with one byte changed", "with another owner"]),
        ("chained", "scp", "judge_fetched", None, ["get of a 644 file, offered as other bytes"]),
        (
            "chained",
            "scp",
            "carrier_denied",
            True,
            ["put lost, taken for the known break", "get answered as moved, taken for the known"],
        ),
        ("own-credential", "ftp", "judge_put_denied", None, ["a directory that was never there"]),
        ("own-credential", "ftp", "judge_get_denied", None, ["a file that was never there"]),
    ],
)
@pytest.mark.asyncio
async def test_a_judge_made_lax_is_caught_on_the_leg_s_own_control(
    leg, transfer, judge, lax, offers, tmp_path, monkeypatch
):
    monkeypatch.setattr(contract, judge, lambda *_args, **_kwargs: lax)
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _every_control(_leg_today(leg, transfer), tmp_path)
    for offer in offers:
        assert "login (" in str(failed.value)
        assert offer in str(failed.value)


@pytest.mark.parametrize(
    ("leg", "transfer", "subject"),
    [
        ("proxied", "nc", f"elevated ({_PROXY})"),
        ("proxied", "nc", "elevated (root)"),
        ("own-credential", "ftp", f"named ({_OTHER})"),
    ],
)
@pytest.mark.asyncio
async def test_a_known_refusal_that_takes_any_error_is_caught_on_the_leg_s_own_control(
    leg, transfer, subject, tmp_path, monkeypatch
):
    monkeypatch.setattr(_identity.Refusal, "matches", lambda *_args: True)
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _every_control(_leg_today(leg, transfer), tmp_path)
    for verb in ("put", "get"):
        for offer in ("a success", "its words in another error"):
            said = f"{offer}, taken for the known defect of a {verb} as {subject}"
            assert said in str(failed.value)
