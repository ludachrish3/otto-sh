"""The transfer identity contract's table, judges, fixture and control, on a modelled device.

The contract itself runs only on the bed (``tests/conformance/_venue.py``).
Here a device kept in memory answers the fixture's elevated commands and
carries ``put`` and ``get`` with unix permissions: honest, the item and its
control pass; a device that ignores ``user=``, replaces a file it should
write in place, or leaves a file after a refused get fails the parts that
judge it; and each judge made lax lets the control's wrong offer through.
"""

import contextlib
import dataclasses
import logging
import re
from pathlib import Path, PurePosixPath
from typing import Any, cast

import pytest

from otto.host.errors import ConsoleError
from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.result import CommandResult, Result, Results
from otto.utils import Status
from tests._fixtures.profiles import Cell
from tests.conformance import _owned_files
from tests.conformance import test_identity_transfer_contract as contract
from tests.conformance._mints import watch_mints
from tests.conformance._owned_files import (
    FileState,
    OwnedFileError,
    PlaceState,
    entries,
    file_state,
    owned_dir,
    owned_file,
    place_state,
)
from tests.conformance._parts import parts_failed
from tests.conformance._resolved import ProxyUser, ResolvedCell, SudoFact
from tests.conformance._vocabulary import POSIX

_LOGIN, _OTHER, _PROXY = "modelled", "modelled-other", "modelled-proxy"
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
    verbs. ``ls -A`` puts every name on one line, as on a terminal.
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
        if read := re.fullmatch(r"cat (\S+)", command):
            return self.files[read[1]][2], 0
        if listed := re.fullmatch(r"ls -(1?)A (\S+)", command):
            prefix = listed[2] + "/"
            names = [p[len(prefix) :] for p in [*self.files, *self.dirs] if p.startswith(prefix)]
            between = "\n" if listed[1] else " "
            return between.join(sorted(n for n in names if "/" not in n)), 0
        if there := re.fullmatch(r"test -([ef]) (\S+)", command):
            found = there[2] in self.files or (there[1] == "e" and there[2] in self.dirs)
            return "", 0 if found else 1
        if removed := re.fullmatch(r"rm (-r )?(\S+)", command):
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
                return ("", 0) if gone else ("rm: cannot remove", 1)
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

    def _enter(self, verb: str, user: "str | None") -> None:
        self.transfers.append((verb, user))
        if user in self.refuses:
            raise ConsoleError(
                f"modelled: console is single-client; a transfer runs on its one session as "
                f"{self.login!r}, so it cannot run as {user!r}"
            )
        if verb in self.raises:
            raise RuntimeError(f"{verb}: an error no part is owed")

    def _denied(self, src: Path, path: str, verb: str, user: "str | None") -> Result:
        if self.wrong_path:
            path = f"/elsewhere/{PurePosixPath(path).name}"
        route = "elevated" if user in self.elevated else self.carrier
        if self.unrelated:
            return _failed(src, f"{src}: {_UNRELATED[route][verb].format(path=path)}")
        return _failed(src, f"{src}: {_DENIALS[route][verb].format(path=path)}")

    def _as(self, user: "str | None") -> str:
        if user is None:
            return self.no_user_as or self.login
        return self.login if self.ignores_user else user

    async def put(self, src: Path, dest: Path, *, user=None, show_progress=True) -> Result:
        self._enter("put", user)
        if self.transport:
            return _failed(src, f"{src}: Connection lost")
        account = self._as(user)
        path = str(PurePosixPath(dest) / src.name)
        content = src.read_text().rstrip("\n")
        if str(dest) not in self.dirs:
            return _failed(src, f"{dest}: No such file or directory")
        if path in self.files and not self.replaces:
            owner, mode, _ = self.files[path]
            if not (self._parent_ok(account, path, 0o1) and self._may(account, owner, mode, 0o2)):
                return self._denied(src, path, "put", user)
            self.files[path][2] = content
        else:
            if not self._parent_ok(account, path, 0o2):
                return self._denied(src, path, "put", user)
            self.files[path] = [account, 0o644, content]
        return Result(status=Status.Success, value={src: Result(status=Status.Success)})

    async def get(self, src: Path, dest: Path, *, user=None, show_progress=True) -> Result:
        self._enter("get", user)
        if self.transport:
            return _failed(src, f"{src}: Connection lost")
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
            if path not in self.files:
                return _failed(src, f"{src}: No such file")
            return self._denied(src, path, "get", user)
        local.write_text(f"{self.files[path][2]}\n")
        return Result(status=Status.Success, value={src: Result(status=Status.Success)})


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
    "elevated": {
        "put": "uploaded, but root did not take it from the staging directory: mv: failed",
        "get": "copied as 'u', but root did not take the copy: mv: failed",
    },
}
"""Each route's failure of another kind than a denial."""


def _failed(src: Path, msg: str) -> Result:
    return Result(status=Status.Error, msg=msg, value={src: Result(status=Status.Error, msg=msg)})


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


async def _item(device: Device, tmp_path: Path, **facts) -> None:
    await contract.test_a_transfer_runs_as_the_user_it_names(
        _cell(device, **facts), Path(_SCRATCH), tmp_path
    )


async def _control(device: Device, tmp_path: Path, **facts) -> None:
    await contract.test_control_a_wrong_owner_wrong_bytes_or_a_false_denial_is_refused(
        _cell(device, **facts), Path(_SCRATCH), tmp_path
    )


# --------------------------------------------------------------------------
# The table
# --------------------------------------------------------------------------


def test_the_subjects_are_each_named_user_then_root_each_denied_by_the_login():
    resolved = _cell(proxy_users=(ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),))
    assert [(s.prefix, s.user, s.account, s.denier) for s in contract.subjects(resolved)] == [
        (_OTHER, _OTHER, _OTHER, _LOGIN),
        (_PROXY, _PROXY, _PROXY, _LOGIN),
        (ROOT_LOGIN, ROOT_LOGIN, ROOT_LOGIN, _LOGIN),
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
    assert contract.subject_parts(other) == [f"{_OTHER}/put/refused", f"{_OTHER}/get/refused"]


def test_the_console_refusal_matches_otto_s_own_sentence_and_no_other_account():
    refusal = contract.console_refusal(_cell(), _OTHER)
    said = (
        f"modelled: console is single-client; a transfer runs on its one session as "
        f"{_LOGIN!r}, so it cannot run as {_OTHER!r}"
    )
    assert refusal.matches(ConsoleError(said))
    assert not refusal.matches(ConsoleError(said.replace(_OTHER, "someone")))
    assert not refusal.matches(RuntimeError(said))


def test_the_parts_name_user_verb_and_case():
    names = contract.part_names(_cell())
    assert names == [
        f"{_OTHER}/put/lands",
        f"{_OTHER}/put/keeps-owner",
        f"{_OTHER}/put/denied-file",
        f"{_OTHER}/put/denied-dir",
        f"{_OTHER}/get/fetched",
        f"{_OTHER}/get/denied",
        "root/put/reached",
        "root/get/reached",
        "login/put/keeps-owner",
        "login/put/denied-file",
    ]


@pytest.mark.parametrize(
    ("facts", "applies"),
    [
        ({}, True),
        ({"cell": Cell("modelled", "ssh", "ftp")}, False),
        ({"login": ROOT_LOGIN, "switch_user": None, "login_sudo": None}, False),
        ({"family": "embedded"}, False),
        ({"kind": "local"}, False),
        ({"remote_scratch": None}, False),
    ],
    ids=["unix", "ftp", "root login", "embedded", "runner", "no scratch"],
)
def test_the_domain_is_bed_unix_cells_off_ftp_with_a_login_that_is_not_root(facts, applies):
    assert contract.applicable_cell(_cell(**facts)) is applies


# --------------------------------------------------------------------------
# The judges
# --------------------------------------------------------------------------

_OK = Result(status=Status.Success)
_SOURCE = Path("/local/a.bin")
_DEST = PurePosixPath("/remote/a.bin")
_DENIED = _failed(_SOURCE, f"{_SOURCE}: scp: {_DEST}: Permission denied")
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
        got=_failed(Path("/remote/a.bin"), "/remote/a.bin: Permission denied"),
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
    denied = _denied_put(got=_failed(_SOURCE, said))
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
    by_prefix = {s.prefix: s for s in contract.subjects(resolved)}
    assert (by_prefix[_OTHER].elevated, by_prefix[_OTHER].diagnosis) == (False, _SCP)
    assert (by_prefix[_PROXY].elevated, by_prefix[_PROXY].diagnosis) == (True, _ELEVATED)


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
            f"{_OTHER}/put/lands",
            f"{_OTHER}/put/denied-dir",
            f"{_OTHER}/put/denied-file",
            f"{_OTHER}/get/fetched",
            f"{_OTHER}/get/denied",
            "root/put/reached",
            "root/get/reached",
        ),
    )


@pytest.mark.asyncio
async def test_a_device_that_moves_a_file_into_place_fails_keeps_owner(tmp_path):
    with pytest.raises(AssertionError) as failed:
        await _item(Device(replaces=True), tmp_path)
    names = str(failed.value)
    assert f"[{_OTHER}/put/keeps-owner]" in names
    assert "[login/put/keeps-owner]" in names


@pytest.mark.asyncio
async def test_a_device_that_leaves_an_empty_file_after_a_refused_get_fails_get_denied(tmp_path):
    with pytest.raises(AssertionError) as failed:
        await _item(Device(leaves_empty=True), tmp_path)
    assert isinstance(failed.value, parts_failed(f"{_OTHER}/get/denied"))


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
                f"{_OTHER}'s landed file with another owner",
                f"{_OTHER}'s landed file with one byte changed",
                f"{_OTHER}'s 666 file that came back 644",
                "root's landed file with another owner",
                "the login's put onto another's file, offered owned by the login",
            ],
        ),
        ("judge_fetched", {}, [f"{_OTHER}'s fetched file offered as another"]),
        (
            "judge_put_denied",
            {},
            [
                f"{_OTHER}'s landed put offered as a denial",
                f"{_OTHER}'s put into a directory that was never there",
                f"{_OTHER}'s failed put that left an entry",
                f"{_OTHER}'s failure whose repeat also failed",
                f"{_OTHER}'s transport error offered as a denial",
                f"{_OTHER}'s denial naming another path",
                "the login's failure whose repeat also failed",
            ],
        ),
        (
            "judge_nothing_left",
            _CONSOLE,
            [
                f"the refused put of {_OTHER} that left a file",
                f"the refused get of {_OTHER} that left a file",
            ],
        ),
        (
            "judge_get_denied",
            {},
            [
                f"{_OTHER}'s get of a file that was never there",
                f"{_OTHER}'s refused get that left a file locally",
                f"{_OTHER}'s successful get offered as a denial",
            ],
        ),
        (
            "judge_diagnosed",
            {},
            [
                f"{_OTHER}'s denial naming another path",
                f"{_OTHER}'s transport error offered as a denial",
                "the login's transport error offered as a denial",
            ],
        ),
        (
            "judge_failed",
            {"cell": Cell("modelled", "ssh", "shell")},
            [
                f"{_OTHER}'s successful get offered as a denial",
                f"{_OTHER}'s landed put offered as a denial",
            ],
        ),
        (
            "judge_refusal",
            _CONSOLE,
            [
                f"a success offered as the refusal of {_OTHER}",
                f"a get success offered as the refusal of {_OTHER}",
                f"the refusal of {_OTHER} naming another account",
            ],
        ),
    ],
)
@pytest.mark.asyncio
async def test_each_judge_made_lax_lets_its_wrong_offers_through_the_control(
    judge, facts, directions, tmp_path, monkeypatch
):
    monkeypatch.setattr(contract, judge, lambda *args, **kwargs: None)
    console = facts == _CONSOLE
    lies: "dict[str, Any]" = {"refuses": frozenset({_OTHER})} if console else {}
    if "cell" in facts and not console:
        lies["carrier"] = facts["cell"].transfer
    with pytest.raises(AssertionError) as failed:
        await _control(Device(**lies), tmp_path, **facts)
    for direction in directions:
        assert direction in str(failed.value)


def test_the_control_asks_one_subject_of_each_kind_the_item_asks():
    proxy = (ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),)
    on_console = contract.control_subjects(_cell(proxy_users=proxy, **_CONSOLE))
    assert [s.prefix for s in on_console] == [_OTHER, _PROXY, ROOT_LOGIN, "login"]
    assert on_console[0].refusal is not None
    plain = contract.control_subjects(_cell(proxy_users=proxy))
    assert [s.prefix for s in plain] == [_OTHER, _PROXY, ROOT_LOGIN, "login"]
    assert [s.elevated for s in plain[:2]] == [False, True]
    alone = contract.control_subjects(_cell())
    assert [s.prefix for s in alone] == [_OTHER, ROOT_LOGIN, "login"]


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
        await _item(Device(), tmp_path, **_CONSOLE)
    assert isinstance(failed.value, parts_failed(f"{_OTHER}/put/refused", f"{_OTHER}/get/refused"))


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
        contract.subject_parts(root) == ["root/put/refused", "root/get/refused"]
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
        "put": (f"{_OTHER}/put/denied-file", f"{_OTHER}/put/denied-dir"),
        "get": (f"{_OTHER}/get/denied",),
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


@pytest.mark.parametrize(
    ("carrier", "elevated", "who"),
    [
        ("scp", False, _OTHER),
        ("sftp", False, _OTHER),
        ("nc", False, _OTHER),
        ("nc", True, _PROXY),
        ("scp", True, _PROXY),
    ],
    ids=["scp", "sftp", "nc", "elevated over nc", "elevated over scp"],
)
@pytest.mark.asyncio
async def test_an_unrelated_first_failure_with_a_good_repeat_is_no_denial(
    carrier, elevated, who, tmp_path
):
    """A staging, listener or connection failure, then a repeat that lands, fails every
    denial part on a route whose message carries a permission word."""
    device = Device(
        carrier=carrier, elevated=frozenset({_PROXY}) if elevated else frozenset(), unrelated=True
    )
    with pytest.raises(AssertionError) as failed:
        await _item(device, tmp_path, cell=Cell("modelled", "ssh", carrier), **_ELEVATED_CELL)
    for name in (f"{who}/put/denied-file", f"{who}/put/denied-dir", f"{who}/get/denied"):
        assert f"[{name}]" in str(failed.value)


def test_the_local_work_directory_s_failed_removal_raises(tmp_path, monkeypatch):
    def refuse(path):
        raise OSError(f"cannot remove {path}")

    monkeypatch.setattr(contract.shutil, "rmtree", refuse)
    made = contract.local_work(tmp_path)
    next(made)
    with pytest.raises(OSError, match="cannot remove"):
        next(made)


@pytest.mark.asyncio
async def test_a_failed_part_is_the_item_s_verdict_whatever_the_cleanup_does(tmp_path, monkeypatch):
    """The item never removes its local directory itself (its fixture's teardown does, as an
    error of its own), so a removal that would fail cannot replace a failed part."""

    def refuse(path):
        raise OSError(f"cannot remove {path}")

    monkeypatch.setattr(contract.shutil, "rmtree", refuse)
    with pytest.raises(AssertionError) as failed:
        await _item(Device(leaves_empty=True), tmp_path)
    assert isinstance(failed.value, parts_failed(f"{_OTHER}/get/denied"))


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
# The proxied leg, and the filed defect on it
# --------------------------------------------------------------------------

_LEG = "modelled-leg"


def _with_leg(
    transfer: str, *, as_via: bool, breaks_another: bool = False, **leg_lies: Any
) -> ResolvedCell:
    """A cell over *transfer* with a proxied leg whose login is reached from the cell's login.

    *as_via* models the defect: the leg's transfer naming no user runs as the
    via account. *breaks_another* also leaves a file after a refused get, which
    fails a part the defect does not.
    """
    base = Device(leaves_empty=breaks_another, carrier=transfer)
    leg_device = Device(
        login=_LEG,
        shares=base,
        no_user_as=_LOGIN if as_via else None,
        carrier=transfer,
        **leg_lies,
    )

    @contextlib.asynccontextmanager
    async def open_base():
        yield base

    @contextlib.asynccontextmanager
    async def open_leg():
        yield leg_device

    cell = Cell("modelled", "ssh", transfer)
    leg = _cell(
        cell=cell,
        open_host=open_leg,
        login=_LEG,
        leg="proxied",
        open_setup_host=open_base,
        setup_login=_LOGIN,
    )
    return _cell(cell=cell, open_host=open_base, proxied=leg)


async def _leg_item(resolved: ResolvedCell, tmp_path: Path) -> None:
    await contract.test_a_transfer_runs_as_the_user_it_names(resolved, Path(_SCRATCH), tmp_path)


@pytest.mark.parametrize("transfer", ["scp", "sftp", "nc"])
@pytest.mark.asyncio
async def test_an_honest_leg_is_not_set_up_to_fail_for_another_reason(transfer, tmp_path):
    """The leg's route decides its diagnosis as any other subject's: on a correct product
    each carrier's own denial passes the leg's parts."""
    resolved = _with_leg(transfer, as_via=False)
    leg = contract.leg_subject(resolved)
    assert leg is not None
    assert leg.diagnosis == contract.diagnosis(transfer, elevated=False)
    await _leg_item(resolved, tmp_path)


def test_the_defect_is_declared_only_where_the_carrier_opens_its_own_ssh_and_a_leg_exists():
    for transfer in ("scp", "sftp"):
        known = contract.expected_item_failure(_with_leg(transfer, as_via=True), contract._ITEM)
        assert known is not None
        assert "#2275" in known.reason
        assert known.raises is parts_failed(*contract.PROXIED_AS_VIA)
    assert contract.expected_item_failure(_with_leg("nc", as_via=True), contract._ITEM) is None
    assert contract.expected_item_failure(_cell(), contract._ITEM) is None
    other = "test_control_a_wrong_owner_wrong_bytes_or_a_false_denial_is_refused"
    assert contract.expected_item_failure(_with_leg("scp", as_via=True), other) is None


@pytest.mark.asyncio
async def test_a_leg_transfer_run_as_the_via_account_fails_as_declared(tmp_path):
    resolved = _with_leg("scp", as_via=True)
    known = contract.expected_item_failure(resolved, contract._ITEM)
    assert known is not None
    with pytest.raises(known.raises):
        await _leg_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_an_honest_leg_passes_so_the_strict_declaration_would_go_red(tmp_path):
    """The item passes; a strict expected failure on it reports XPASS, which fails the lane."""
    resolved = _with_leg("scp", as_via=False)
    assert contract.expected_item_failure(resolved, contract._ITEM) is not None
    await _leg_item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_a_sixth_part_failing_beside_the_defect_is_not_absorbed(tmp_path):
    resolved = _with_leg("scp", as_via=True, breaks_another=True)
    known = contract.expected_item_failure(resolved, contract._ITEM)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _leg_item(resolved, tmp_path)
    assert not isinstance(failed.value, known.raises)


@pytest.mark.asyncio
async def test_on_an_nc_cell_the_same_defect_fails_plainly(tmp_path):
    resolved = _with_leg("nc", as_via=True)
    assert contract.expected_item_failure(resolved, contract._ITEM) is None
    with pytest.raises(AssertionError) as failed:
        await _leg_item(resolved, tmp_path)
    assert isinstance(failed.value, parts_failed(*contract.PROXIED_AS_VIA))


@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.asyncio
async def test_an_error_no_part_is_owed_escapes_rather_than_pass_as_the_defect(verb, tmp_path):
    """On a cell that declares the defect, a leg transfer that raises is not an expected
    failure: the error is raised as itself, not judged as a part."""
    resolved = _with_leg("scp", as_via=True, raises=frozenset({verb}))
    known = contract.expected_item_failure(resolved, contract._ITEM)
    assert known is not None
    with pytest.raises(RuntimeError, match="an error no part is owed"):
        await _leg_item(resolved, tmp_path)
