"""The put placement contract's table, judges and control, on a modelled device.

The contract itself runs only on the bed (``tests/conformance/_venue.py``). Here a device
kept in memory, with inodes, hard and symbolic links and running programs, answers the
fixture's elevated commands and carries ``put`` either writing in place or replacing the
file, by account: an honest device of each row passes the item and its control; a device
whose put does the other thing, leaves a temporary file, replaces a link it should keep,
stops a running program or fails another way than the known one fails the parts that judge
it.
"""

import contextlib
import dataclasses
import hashlib
import re
import shlex
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from otto.host.command_frame import command_value
from otto.host.identity import ROOT_LOGIN
from otto.result import CommandResult, Result, Results
from otto.utils import Status
from scripts.render_support_matrix import VOICE
from tests._fixtures import witness_shell
from tests._fixtures.profiles import Cell
from tests.conformance import _file_results, _transferred
from tests.conformance import test_put_placement_contract as contract
from tests.conformance._known_failure import NC_LINK_SIZE_ISSUE
from tests.conformance._mints import watch_mints
from tests.conformance._owned_files import (
    DIR_LISTING_TEMPLATE,
    LISTED,
    OwnedFileError,
    listed_names,
)
from tests.conformance._parts import PartsFailed
from tests.conformance._resolved import ResolvedCell, SudoFact
from tests.conformance._transferred import done_result
from tests.conformance._vocabulary import POSIX

_LOGIN, _OTHER = "modelled", "modelled-other"
_SCRATCH = PurePosixPath("/modelled-scratch")
_UIDS = {ROOT_LOGIN: 0, _LOGIN: 1000, _OTHER: 1001}


@pytest.fixture(autouse=True)
def _watched() -> None:
    watch_mints()


@dataclasses.dataclass
class Inode:
    """A file's inode: its number, owner, mode and bytes."""

    number: int
    owner: str
    mode: int
    content: bytes


@dataclasses.dataclass(frozen=True)
class Symlink:
    target: str


@dataclasses.dataclass(frozen=True)
class Lies:
    """How a :class:`Device` departs from an honest one (each is described there)."""

    replaces_for: "frozenset[str]" = frozenset({ROOT_LOGIN})
    size_on_link: bool = False
    leaves_temp: bool = False
    replaces_link: bool = False
    stops_program: bool = False
    link_fails: bool = False
    resets_mode: bool = False
    recreates_same_number: bool = False
    fails_otherwise: bool = False
    busy_lost: bool = False


class Device:
    """A unix device in memory: directories, inodes with one or more names, symbolic links
    and running programs.

    ``put`` as an account in *replaces_for* replaces the file with a new one of that
    account's, mode 644; as any other it writes the file in place, refused where a program
    runs from it. Lies: *size_on_link* writes a link's target and then reports otto's size
    mismatch, as ``nc`` does today; *leaves_temp* leaves a temporary file beside each put;
    *replaces_link* replaces a symbolic link with a file where it should write its target;
    *stops_program* stops every running program at a put; *link_fails* fails a put onto a
    link with a lost connection after writing its target; *resets_mode* writes in place but
    gives the file mode 644; *recreates_same_number* unlinks the file and makes a new one
    under the same inode number (the second name keeps the old one); *fails_otherwise* fails
    every put onto a program with a lost connection, running or not; *busy_lost* refuses a
    put onto a running program with a lost connection instead of its transfer's own refusal.

    A program runs as the witnessed process (``tests/_fixtures/witness_shell.py``): the
    launch records it under its witness path, the observer answers running or stopped, the
    executable read answers the inode it was started from, and the stop ends it.
    """

    name = "modelled"

    def __init__(self, *, login: str = _LOGIN, **lies: Any) -> None:
        told = Lies(**lies)
        self.lies = told
        self.login = login
        self.dirs: "dict[str, tuple[str, int]]" = {str(_SCRATCH): (ROOT_LOGIN, 0o1777)}
        self.names: "dict[str, Inode | Symlink]" = {}
        self.next_inode = 100
        self.running: "dict[int, bool]" = {}
        self.runs_from: "dict[int, int]" = {}
        self.witnesses: "dict[str, int]" = {}
        self.puts: "list[str | None]" = []
        self.transfer = "scp"
        """The backend whose own refusal a put onto a running program says (``_cell`` sets it)."""

    def _inode(self, owner: str, mode: int, content: bytes) -> Inode:
        self.next_inode += 1
        return Inode(self.next_inode, owner, mode, content)

    def _resolve(self, path: str) -> "Inode | None":
        found = self.names.get(path)
        if isinstance(found, Symlink):
            found = self.names.get(found.target)
        return found if isinstance(found, Inode) else None

    def _links(self, inode: Inode) -> int:
        return sum(1 for node in self.names.values() if node is inode)

    @staticmethod
    def _uid(owner: str) -> int:
        return int(owner) if owner.isdigit() else _UIDS[owner]

    # --- the fixture's commands --------------------------------------------

    async def run(self, command: str, **kwargs) -> Results:
        output, retcode = self._answer(command, bool(kwargs.get("sudo")))
        result = CommandResult(
            status=Status.Success if retcode == 0 else Status.Failed,
            output=output,
            command=command,
            retcode=retcode,
        )
        return Results.collect(items=[result])

    def _answer(self, command: str, elevated: bool) -> "tuple[str, int]":
        if started := re.search(
            r">(\S+) \|\| exit 1; trap \"\" HUP; exec (\S+) " + str(contract.RUN_SECONDS) + "'",
            command,
        ):
            inode = self._resolve(started[2])
            assert inode is not None
            pid = 4000 + len(self.running)
            self.running[pid] = True
            self.runs_from[pid] = inode.number
            self.witnesses[started[1]] = pid
            return "", 0
        if watched := re.search(r"w=\$\(cat (\S+) 2>/dev/null\)", command):
            return self._witness(command, watched[1]), 0
        assert elevated, f"an unelevated fixture command: {command!r}"
        if command.startswith("sh -c 'echo @;"):
            # The script as the guest's shell receives it: one layer of quoting off.
            return self._place(shlex.split(command)[2]), 0
        return self._place_command(command)

    def _witness(self, command: str, path: str) -> str:
        pid = self.witnesses.get(path)
        if pid is None:
            return witness_shell.NO_WITNESS
        running = self.running[pid]
        answer = witness_shell.RUNNING if running else witness_shell.STOPPED
        if "/proc/$p/exe" in command and "kill -9 $p" not in command:
            return str(self.runs_from[pid]) if running else answer
        if "kill -9 $p" in command:
            only = re.search(r'\)" = (\d+) \]; then kill', command)
            if only is None or int(only[1]) == self.runs_from[pid]:
                self.running[pid] = False
            if "rm -f" in command:
                del self.witnesses[path]
        return answer

    def _place_command(self, command: str) -> "tuple[str, int]":
        if created := re.fullmatch(r"sh -c 'umask 077 && set -C && echo (\S+) > (\S+)'", command):
            if created[2] in self.names or created[2] in self.dirs:
                return f"sh: {created[2]}: cannot overwrite existing file", 2
            self.names[created[2]] = self._inode(ROOT_LOGIN, 0o600, f"{created[1]}\n".encode())
            return "", 0
        if copied := re.fullmatch(
            r"sh -c 'umask 077 && set -C && cat /bin/sleep > (\S+)'", command
        ):
            self.names[copied[1]] = self._inode(ROOT_LOGIN, 0o600, b"\x7fELF program")
            return "", 0
        if made := re.fullmatch(r"sh -c 'umask 077 && mkdir (\S+)'", command):
            self.dirs[made[1]] = (ROOT_LOGIN, 0o700)
            return "", 0
        if linked := re.fullmatch(r"sh -c 'ln (-s )?(\S+) (\S+)'", command):
            if linked[3] in self.names:
                return "ln: File exists", 1
            if linked[1]:
                self.names[linked[3]] = Symlink(linked[2])
            else:
                inode = self.names[linked[2]]
                assert isinstance(inode, Inode)
                self.names[linked[3]] = inode
            return "", 0
        if owned := re.fullmatch(r"sh -c 'chown (\S+) (\S+) && chmod (\d+) \S+'", command):
            self._chmod(owned[2], int(owned[3], 8), owned[1])
            return "", 0
        return self._read(command)

    def _read(self, command: str) -> "tuple[str, int]":
        if stat := re.fullmatch(r"stat -c '%([Uu]) %a' (\S+)", command):
            path = stat[2]
            inode = self._resolve(path)
            owner, mode = (inode.owner, inode.mode) if inode else self.dirs[path]
            shown = str(self._uid(owner)) if stat[1] == "u" else owner
            return f"{shown} {mode:o}", 0
        if read := re.fullmatch(r"cat (\S+)", command):
            inode = self._resolve(read[1])
            assert inode is not None
            return command_value(inode.content.decode()), 0
        if listed := re.fullmatch(_LISTING, command):
            return "\n".join([*self._entries(listed[1]), LISTED]), 0
        if there := re.fullmatch(r"test -e (\S+)", command):
            found = self._resolve(there[1]) is not None or there[1] in self.dirs
            return "", 0 if found else 1
        if removed := re.fullmatch(r"rm (-r )?(\S+)", command):
            path = removed[2]
            if removed[1]:
                gone = [
                    p for p in [*self.names, *self.dirs] if p == path or p.startswith(path + "/")
                ]
                for p in gone:
                    self.names.pop(p, None)
                    self.dirs.pop(p, None)
                return ("", 0) if gone else ("rm: cannot remove", 1)
            return ("", 0) if self.names.pop(path, None) else ("rm: cannot remove", 1)
        raise AssertionError(f"a command the device does not model: {command!r}")

    def _entries(self, directory: str) -> "list[str]":
        prefix = directory + "/"
        names = [p[len(prefix) :] for p in [*self.names, *self.dirs] if p.startswith(prefix)]
        return sorted(n for n in names if "/" not in n)

    def _place(self, command: str) -> str:
        lines: "list[str]" = []
        for path in re.findall(r"if \[ -L (\S+) \] \|\|", command):
            lines.append("@")
            node = self.names.get(path)
            inode = self._resolve(path)
            if node is None:
                lines.append("ABSENT")
                continue
            assert inode is not None
            if isinstance(node, Symlink):
                lines += [f"{9000 + len(path)} 0 777 1", f"L {node.target}"]
            else:
                uid = self._uid(inode.owner)
                lines += [f"{inode.number} {uid} {inode.mode:o} {self._links(inode)}", "F"]
            lines.append(f"{hashlib.md5(inode.content).hexdigest()}  {path}")  # noqa: S324
        directories = re.findall(r"echo @; " + _LISTING, command)
        assert directories
        for directory in directories:
            lines += ["@", *self._entries(directory), LISTED]
        return "\n".join(lines)

    def _chmod(self, path: str, mode: int, owner: str) -> None:
        inode = self._resolve(path)
        if inode is not None:
            inode.mode, inode.owner = mode, owner
            return
        self.dirs[path] = (owner, mode)

    # --- the transfer --------------------------------------------------------

    async def put(self, src: Path, dest: Path, *, user=None, show_progress=True) -> Result:
        self.puts.append(user)
        account = user or self.login
        name = str(PurePosixPath(dest) / src.name)
        data = src.read_bytes()
        node = self.names.get(name)
        on_link = isinstance(node, Symlink)
        if self.lies.leaves_temp:
            self.names[f"{dest}/.{src.name}.tmp"] = self._inode(account, 0o600, data)
        if self.lies.stops_program:
            self.running = dict.fromkeys(self.running, False)
        if account in self.lies.replaces_for or (on_link and self.lies.replaces_link):
            self.names[name] = self._inode(account, 0o644, data)
            return done_result(src)
        inode = self._resolve(name)
        assert inode is not None
        if self.lies.fails_otherwise and inode.content.startswith(b"\x7fELF"):
            return _transferred.failed_result(src, f"{src}: Connection lost")
        busy = any(
            alive and self.runs_from[pid] == inode.number for pid, alive in self.running.items()
        )
        if busy:
            said = "Connection lost" if self.lies.busy_lost else _BUSY[self.transfer]
            return _transferred.failed_result(src, f"{src}: {said.format(path=name)}")
        if self.lies.recreates_same_number:
            fresh = Inode(inode.number, inode.owner, inode.mode, data)
            resolved = node.target if isinstance(node, Symlink) else name
            self.names[resolved] = fresh
            return done_result(src)
        inode.content = data
        if self.lies.resets_mode:
            inode.mode = 0o644
        if on_link and self.lies.size_on_link:
            assert isinstance(node, Symlink)
            said = f"nc transfer to {name}: expected {len(data)} bytes, got {len(node.target)}"
            return _transferred.failed_result(src, f"{said} (two attempts were made)")
        if on_link and self.lies.link_fails:
            return _transferred.failed_result(src, f"{src}: Connection lost")
        return done_result(src)


_LISTING = re.escape(DIR_LISTING_TEMPLATE).replace(re.escape("{path}"), r"(\S+)")
"""The fixture's listing command, its path captured: derived, never re-spelled."""

_BUSY = {
    "scp": "scp: {path}: Text file busy",
    "sftp": "Failure",
    "ftp": "cannot write {path}: Waiting for ('1xx',) but got 553 [' Could not create file.']",
    "nc": (
        "nc put to {path}: the listener on modelled port 9589 ended before the transfer "
        "started: the listener command exited with status 1 (two attempts were made)"
    ),
    "shell": "sh: can't create {path}: Text file busy",
}
"""Each backend's refusal of a put onto a running program's file, as the bed measured it
(``shell``'s is no row's: its row replaces)."""


def _cell(device: "Device | None" = None, transfer: str = "scp", **facts) -> ResolvedCell:
    """A bed GNU ``ssh`` cell over *transfer* whose login may elevate, opened on *device*;
    *facts* replaced."""
    if device is not None:
        device.transfer = transfer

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
        switch_user_sudo=SudoFact(False, True, True),
        login_sudo=SudoFact(False, True, True),
    )
    return dataclasses.replace(base, **facts)


def _busybox(device: "Device | None" = None, transfer: str = "shell") -> ResolvedCell:
    """A bed BusyBox cell over *transfer* whose login is root and which has no second user."""
    return _cell(
        device,
        transfer,
        kind="bed-busybox",
        login=ROOT_LOGIN,
        switch_user=None,
        switch_user_direct=False,
        switch_user_sudo=None,
        login_sudo=None,
    )


async def _item(resolved: ResolvedCell, tmp_path: Path) -> "list[str]":
    """The item on *resolved*; the observables it noted."""
    noted: "list[str]" = []
    await contract.test_a_put_onto_a_file_that_exists_leaves_what_today_s_table_says(
        resolved, Path(_SCRATCH), tmp_path, noted.append
    )
    return noted


async def _control(resolved: ResolvedCell, tmp_path: Path) -> None:
    await contract.test_control_the_other_result_a_leftover_or_a_stopped_program_is_refused(
        resolved, Path(_SCRATCH), tmp_path
    )


async def _failed_parts(resolved: ResolvedCell, tmp_path: Path) -> "frozenset[str]":
    with pytest.raises(PartsFailed) as failed:
        await _item(resolved, tmp_path)
    return failed.value.parts


def _honest() -> "list[tuple[str, Callable[[], ResolvedCell]]]":
    """One honest device of each row the bed shows, on its cell."""
    return [
        ("gnu-scp", lambda: _cell(Device())),
        ("gnu-ftp", lambda: _cell(Device(), "ftp")),
        ("busybox-shell", lambda: _busybox(Device(login=ROOT_LOGIN))),
    ]


# --------------------------------------------------------------------------
# The table
# --------------------------------------------------------------------------


def test_the_subjects_are_the_login_then_root_by_elevation_where_the_transfer_takes_user():
    assert [(s.prefix, s.user, s.reach) for s in contract.placement_subjects(_cell())] == [
        ("login", None, contract.USER),
        ("root", ROOT_LOGIN, contract.ELEVATED),
    ]
    assert [s.prefix for s in contract.placement_subjects(_cell(transfer="ftp"))] == ["login"]
    console = _cell(cell=Cell("modelled", "console", "scp"), root_by_name=True)
    assert [s.prefix for s in contract.placement_subjects(console)] == ["login"]
    assert [
        (s.prefix, s.user, s.reach, s.file_owner) for s in contract.placement_subjects(_busybox())
    ] == [("root", None, contract.ROOT_SELF, contract.OTHER_UID)]


@pytest.mark.parametrize(
    ("resolved", "results"),
    [
        (_cell(), [contract.IN_PLACE, contract.REPLACED]),
        (_cell(transfer="nc"), [contract.IN_PLACE, contract.REPLACED]),
        (_cell(transfer="ftp"), [contract.IN_PLACE]),
        (_busybox(), [contract.REPLACED]),
        (_busybox(transfer="nc"), [contract.IN_PLACE]),
    ],
    ids=["gnu-scp", "gnu-nc", "gnu-ftp", "busybox-shell", "busybox-nc"],
)
def test_today_s_table_reads_each_row_off_the_cell_s_facts(resolved, results):
    rows = [contract.today(resolved, s) for s in contract.placement_subjects(resolved)]
    assert [row.result if row else None for row in rows] == results


def test_only_a_link_s_report_over_nc_is_expected_to_fail_and_only_that_part():
    assert contract.expected_item_failure(_cell(), contract._ITEM) is None
    known = contract.expected_item_failure(_cell(transfer="nc"), contract._ITEM)
    assert known is not None
    assert known.raises.parts == {"login/link/reported"}
    assert f"#{NC_LINK_SIZE_ISSUE}" in known.reason
    busybox = contract.expected_item_failure(_busybox(transfer="nc"), contract._ITEM)
    assert busybox is not None
    assert busybox.raises.parts == {"root/link/reported"}
    assert contract.expected_item_failure(_cell(transfer="nc"), "test_control_x") is None


def test_the_page_s_arms_are_exactly_the_contract_s():
    assert [b.marker for b in VOICE["put-placement"].branches] == list(contract.ARMS)


@pytest.mark.parametrize(
    ("name", "says", "denies"),
    [
        (
            "ARM_USER_IN_PLACE_ELEVATED_REPLACES",
            ["a user's put is written in place", "root, reached by elevation, replaces"],
            ["not asked", "root's put"],
        ),
        (
            "ARM_USER_IN_PLACE_ROOT_NOT_ASKED",
            ["a user's put is written in place", "root is not asked"],
            ["replaces", "elevation"],
        ),
        ("ARM_ROOT_LOGIN_REPLACES", ["root's put replaces"], ["in place", "elevation", "user"]),
        ("ARM_ROOT_LOGIN_IN_PLACE", ["root's put is written in place"], ["replaces", "user"]),
    ],
)
def test_each_named_arm_says_what_its_name_means(name, says, denies):
    """Bound by meaning, not position: reordering the arms and the voice together cannot swap
    two descriptions unseen."""
    text = getattr(contract, name)
    assert text in contract.ARMS
    assert all(words in text for words in says), text
    assert not any(words in text for words in denies), text


@pytest.mark.parametrize(
    ("resolved", "arm"),
    [
        (_cell(), "ARM_USER_IN_PLACE_ELEVATED_REPLACES"),
        (_cell(transfer="nc"), "ARM_USER_IN_PLACE_ELEVATED_REPLACES"),
        (_cell(transfer="ftp"), "ARM_USER_IN_PLACE_ROOT_NOT_ASKED"),
        (_busybox(), "ARM_ROOT_LOGIN_REPLACES"),
        (_busybox(transfer="nc"), "ARM_ROOT_LOGIN_IN_PLACE"),
    ],
    ids=["gnu-scp", "gnu-nc", "gnu-ftp", "busybox-shell", "busybox-nc"],
)
def test_each_cell_s_observable_carries_exactly_its_own_arm(resolved, arm):
    found = contract.arm_of(resolved)
    assert found == getattr(contract, arm)
    observable = contract.observable_of(resolved, found)
    carried = [b.marker for b in VOICE["put-placement"].branches if b.marker in observable]
    assert carried == [getattr(contract, arm)]


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        ({"login_sudo": None, "switch_user_sudo": None}, contract.NO_ELEVATION),
        (
            {"cell": Cell("modelled", "console", "scp"), "root_by_name": True},
            contract.CONSOLE_REFUSES_ROOT,
        ),
    ],
    ids=["may-not-elevate", "console"],
)
def test_each_reason_root_is_not_asked_is_its_own_combination(facts, reason):
    """A combination no measured cell shows is no arm, so such a cell fails as itself."""
    found = contract.arm_of(_cell(**facts))
    assert found is not None
    assert found.endswith(reason)
    assert found not in contract.ARMS


@pytest.mark.asyncio
async def test_changing_one_subject_s_row_invalidates_the_arm(tmp_path, monkeypatch):
    monkeypatch.setitem(
        contract.TODAY, (contract.ELEVATED, "scp"), contract.Today(contract.IN_PLACE)
    )
    assert contract.arm_of(_cell()) is None
    monkeypatch.setitem(
        contract.PHRASES, (contract.ELEVATED, contract.IN_PLACE), "root writes in place"
    )
    assert contract.arm_of(_cell()) not in contract.ARMS
    with pytest.raises(AssertionError, match="no arm the page shows") as failed:
        await _item(_cell(Device()), tmp_path)
    assert not isinstance(failed.value, PartsFailed)


@pytest.mark.asyncio
async def test_a_subject_the_table_has_no_row_for_fails_the_item_as_itself(tmp_path):
    with pytest.raises(AssertionError, match="today's table has no row") as failed:
        await _item(_cell(Device(), "shell"), tmp_path)
    assert not isinstance(failed.value, PartsFailed)


def test_a_place_read_that_cannot_be_accounted_for_is_refused():
    assert contract.parse_place(
        f"@\nABSENT\n@\na\nb\n{LISTED}\n@\nc\n{LISTED}", 1, 2
    ) == contract.Place((None,), (("a", "b"), ("c",)))
    unread = (
        "@\nABSENT",
        f"x\n@\nABSENT\n@\n{LISTED}",
        f"@\n1 2 3\nF\nabc\n@\n{LISTED}",
        "@\n1 2 644 1\nQ\n" + "0" * 32 + f"\n@\n{LISTED}",
    )
    for wrong in unread:
        with pytest.raises(ValueError, match=r"read|line"):
            contract.parse_place(wrong, 1, 1)


# --------------------------------------------------------------------------
# The item, on modelled devices
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "build"), _honest(), ids=[name for name, _ in _honest()])
@pytest.mark.asyncio
async def test_the_item_passes_on_each_honest_device_and_notes_its_arm(name, build, tmp_path):
    resolved = build()
    arm = contract.arm_of(resolved)
    assert arm is not None
    assert await _item(resolved, tmp_path) == [contract.observable_of(resolved, arm)], name


@pytest.mark.parametrize("busybox", [False, True], ids=["gnu-nc", "busybox-nc"])
@pytest.mark.asyncio
async def test_the_nc_size_mismatch_on_a_link_is_the_one_failure_its_declaration_absorbs(
    busybox, tmp_path
):
    resolved = _busybox_nc() if busybox else _cell(Device(size_on_link=True), "nc")
    known = contract.expected_item_failure(resolved, contract._ITEM)
    assert known is not None
    with pytest.raises(known.raises):
        await _item(resolved, tmp_path)


@pytest.mark.asyncio
async def test_another_failure_of_the_link_s_report_over_nc_is_not_absorbed(tmp_path):
    resolved = _cell(Device(link_fails=True), "nc")
    known = contract.expected_item_failure(resolved, contract._ITEM)
    assert known is not None
    parts = await _failed_parts(resolved, tmp_path)
    assert parts == {"login/link/reported (failed, but not with the known refusal)"}


@pytest.mark.asyncio
async def test_a_device_that_writes_in_place_fails_the_rows_that_replace(tmp_path):
    parts = await _failed_parts(_cell(Device(replaces_for=frozenset())), tmp_path)
    assert parts == {"root/own-file", "root/hard-link", "root/link/placed"}


@pytest.mark.asyncio
async def test_a_device_that_replaces_fails_the_rows_written_in_place(tmp_path):
    device = Device(replaces_for=frozenset({ROOT_LOGIN, _LOGIN}))
    parts = await _failed_parts(_cell(device), tmp_path)
    assert parts == {
        "login/own-file",
        "login/hard-link",
        "login/link/placed",
        "login/running-program",
    }


@pytest.mark.asyncio
async def test_busybox_in_place_where_the_shell_row_replaces_fails_its_parts(tmp_path):
    device = Device(login=ROOT_LOGIN, replaces_for=frozenset())
    parts = await _failed_parts(_busybox(device), tmp_path)
    assert parts == {
        "root/own-file",
        "root/hard-link",
        "root/link/placed",
        "root/running-program",
    }


@pytest.mark.asyncio
async def test_a_device_that_leaves_a_temporary_file_fails_every_part_that_reads_the_place(
    tmp_path,
):
    parts = await _failed_parts(_cell(Device(leaves_temp=True)), tmp_path)
    assert parts == {
        f"{who}/{case}"
        for who in ("login", "root")
        for case in ("own-file", "hard-link", "link/placed")
    } | {"login/running-program"}


@pytest.mark.asyncio
async def test_a_device_that_replaces_a_link_the_table_keeps_fails_link_placed(tmp_path):
    parts = await _failed_parts(_cell(Device(replaces_link=True)), tmp_path)
    assert parts == {"login/link/placed"}


@pytest.mark.asyncio
async def test_a_device_whose_put_stops_a_running_program_fails_running_program(tmp_path):
    parts = await _failed_parts(_cell(Device(stops_program=True)), tmp_path)
    assert parts == {"login/running-program"}


@pytest.mark.asyncio
async def test_a_program_that_does_not_stay_running_is_a_fixture_fault(tmp_path, monkeypatch):
    device = Device()
    real = device._answer

    def dies(command: str, elevated: bool):
        answer = real(command, elevated)
        device.running = dict.fromkeys(device.running, False)
        return answer

    monkeypatch.setattr(device, "_answer", dies)
    with pytest.raises(OwnedFileError, match="did not start as the witnessed process"):
        await _item(_cell(device), tmp_path)


# --------------------------------------------------------------------------
# The control
# --------------------------------------------------------------------------


def _busybox_nc() -> ResolvedCell:
    device = Device(login=ROOT_LOGIN, replaces_for=frozenset(), size_on_link=True)
    return _busybox(device, "nc")


@pytest.mark.parametrize(
    ("name", "build"),
    [*_honest(), ("busybox-nc", _busybox_nc)],
    ids=[*(name for name, _ in _honest()), "busybox-nc"],
)
@pytest.mark.asyncio
async def test_the_control_passes_on_each_honest_device(name, build, tmp_path):
    await _control(build(), tmp_path)


def _gnu() -> ResolvedCell:
    return _cell(Device())


def _busybox_shell() -> ResolvedCell:
    return _busybox(Device(login=ROOT_LOGIN))


@pytest.mark.parametrize(
    ("lax", "build", "offer"),
    [
        ("judge_entries", _gnu, "left a temporary file"),
        ("judge_reported", _gnu, "offered as reported"),
        ("judge_new_file", _gnu, "judged as replaced"),
        ("judge_written", _busybox_shell, "judged as in place"),
        ("judge_link_placed", _gnu, "link replaced where its row keeps it"),
        ("judge_link_placed", _busybox_shell, "link kept where its row replaces it"),
        ("judge_running", _gnu, "after which the program stopped"),
    ],
)
@pytest.mark.asyncio
async def test_each_wrong_offer_is_refused_by_the_judge_it_names(
    lax, build, offer, tmp_path, monkeypatch
):
    """Each judge made lax lets its wrong offer through, so the control fails naming it."""
    monkeypatch.setattr(contract, lax, lambda *_args, **_kwargs: None)
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _control(build(), tmp_path)
    assert offer in str(failed.value)


@pytest.mark.parametrize(
    ("lie", "failing"),
    [
        ("resets_mode", "login/own-file"),
        ("recreates_same_number", "login/own-file"),
    ],
)
@pytest.mark.asyncio
async def test_a_device_that_does_not_keep_the_same_file_fails_own_file(lie, failing, tmp_path):
    parts = await _failed_parts(_cell(Device(**{lie: True})), tmp_path)
    assert failing in parts


@pytest.mark.asyncio
async def test_a_put_onto_a_program_that_fails_for_another_reason_is_no_refusal(tmp_path):
    parts = await _failed_parts(_cell(Device(fails_otherwise=True)), tmp_path)
    assert parts == {"login/running-program"}


def _link_case(msg: "str | None", *, source: Path = Path("/local/f"), size: int = 17) -> Any:
    """A put onto a link whose result says *msg* for *source* (success where ``None``)."""
    link = contract.Node(9, 0, 0o777, 1, "/s/target-of-22-chars!", "0" * 32)
    place = contract.Place((link, None, None), ((), ()))
    got = done_result(source) if msg is None else _transferred.failed_result(source, msg)
    return contract.Case(
        got, Path("/local/f"), PurePosixPath("/box/l"), size, "0" * 32, place, place
    )


@pytest.mark.parametrize(
    ("msg", "known"),
    [
        ("nc transfer to /box/l: expected 17 bytes, got 22 (two attempts were made)", True),
        ("nc transfer to /box/l: expected 17 bytes, got 22", True),
        ("nc transfer to /box/l: expected 17 bytes, got 23", False),
        ("nc transfer to /box/l: expected 18 bytes, got 22", False),
        ("nc transfer to /box/other: expected 17 bytes, got 22", False),
        ("Connection lost; nc transfer to /box/l: expected 17 bytes, got 22", False),
        ("nc transfer to /box/l: expected 17 bytes, got 22 and then the link was gone", False),
        (None, False),
    ],
    ids=[
        "retried",
        "once",
        "wrong-got",
        "wrong-expected",
        "other-path",
        "inside-another",
        "trailing",
        "success",
    ],
)
def test_the_size_mismatch_is_known_only_whole_and_with_the_right_counts(msg, known):
    assert contract.known_size_mismatch(_link_case(msg)) is known


def test_a_mixed_result_is_not_the_known_size_mismatch():
    said = "nc transfer to /box/l: expected 17 bytes, got 22"
    mixed = _link_case(said)
    other = Path("/local/g")
    both = dict(mixed.got.value) | {other: Result(status=Status.Error, msg=said)}
    assert not contract.known_size_mismatch(
        dataclasses.replace(mixed, got=dataclasses.replace(mixed.got, value=both))
    )
    elsewhere = _link_case(said, source=other)
    assert not contract.known_size_mismatch(elsewhere)


@pytest.mark.asyncio
async def test_a_lost_connection_then_a_successful_repeat_is_no_refusal(tmp_path):
    """The first put must carry its transfer's own refusal of a running program's file: a
    connection failure that a repeat then gets past does not pass."""
    parts = await _failed_parts(_cell(Device(busy_lost=True)), tmp_path)
    assert parts == {"login/running-program"}


@pytest.mark.parametrize("transfer", ["scp", "sftp", "ftp", "nc"])
def test_each_measured_refusal_of_a_running_program_is_its_transfer_s_own(transfer):
    path, source = PurePosixPath("/box/sleep"), Path("/local/sleep")
    place = contract.Place((), ())
    said = _BUSY[transfer].format(path=path)
    case = contract.Case(
        _transferred.failed_result(source, f"{source}: {said}"),
        source,
        path,
        1,
        "0" * 32,
        place,
        place,
    )
    assert contract.busy_refused(case, contract.BUSY_REFUSALS[transfer])
    others = [shape for name, shape in contract.BUSY_REFUSALS.items() if name != transfer]
    assert not any(contract.busy_refused(case, shape) for shape in others)
    lost = dataclasses.replace(
        case, got=_transferred.failed_result(source, f"{source}: Connection lost")
    )
    assert not contract.busy_refused(lost, contract.BUSY_REFUSALS[transfer])


@pytest.mark.parametrize("output", ["", "a\nb", f"a\n{LISTED}\nb"])
def test_a_failed_listing_is_an_error_not_an_empty_directory(output):
    with pytest.raises(ValueError, match="ls failed"):
        listed_names(output)
    with pytest.raises(ValueError, match="ls failed"):
        contract.parse_place(f"@\n{output}", 0, 1)


def test_a_listing_that_ended_with_its_sentinel_lists_its_names():
    assert listed_names(f"b\na\n{LISTED}\n") == ["a", "b"]
    assert listed_names(LISTED) == []


@pytest.mark.parametrize(
    ("status", "is_failure"),
    [
        (Status.Failed, True),
        (Status.Error, True),
        (Status.NotRun, False),
        (Status.Unstable, False),
        (Status.Skipped, False),
        (Status.Success, False),
    ],
)
def test_only_a_transfer_that_ran_and_failed_reads_as_failed(status, is_failure):
    assert _file_results.failed(Result(status=status)) is is_failure


def test_a_refusal_whose_own_entry_did_not_fail_is_no_refusal():
    path, source = PurePosixPath("/box/sleep"), Path("/local/sleep")
    said = f"{source}: " + _BUSY["scp"].format(path=path)
    got = Result(
        status=Status.Error, msg=said, value={source: Result(status=Status.NotRun, msg=said)}
    )
    place = contract.Place((), ())
    case = contract.Case(got, source, path, 1, "0" * 32, place, place)
    assert not contract.busy_refused(case, contract.BUSY_REFUSALS["scp"])
