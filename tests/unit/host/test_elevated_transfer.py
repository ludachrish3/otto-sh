"""``put``/``get --user`` that elevate rather than authenticate (issue #1634).

``--user root`` whose own login is refused, or a user with no direct cred,
rides the login's connection and reaches the user by elevating: root's part
as root, another user's part as them, inside a directory only root can write.
These tests drive :class:`~otto.host.unix_host.UnixHost` with its two
command entries (``run_own`` for root work, ``exec_own`` for the login's own
commands) and the ``/tmp`` probe replaced by scripted fakes, and its shared
transfer backend replaced, so every command otto would type is visible.
"""

import asyncio
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from otto.host import elevated_transfer
from otto.host.docker_host import OwnershipProbe, PathOwnership
from otto.host.element import Element
from otto.host.errors import PasswordRefusedError, StagingRefusedError, UnsupportedOnUserlandError
from otto.host.login_proxy import Cred
from otto.host.options import UserlandOptions
from otto.host.privilege import _FORCED_ELEVATION, elevating_with
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandResult, Result, Results
from otto.utils import Status
from tests.conftest import active_context

LOGIN = "vagrant"


def _host(*creds: Cred, **kw: Any) -> UnixHost:
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=list(creds) or [Cred(login=LOGIN, password="vagrant")],
        log=LogMode.QUIET,
        **kw,
    )


def _ok(cmd: str, output: str = "", retcode: int = 0) -> CommandResult:
    return CommandResult(
        status=Status.Success if retcode == 0 else Status.Failed,
        command=cmd,
        output=output,
        retcode=retcode,
    )


@dataclass
class Box:
    """Scripted answers for one host: what each root and login command returns."""

    root_answers: "dict[str, tuple[str, int]]" = field(default_factory=dict)
    """Text inside a root (``run_own``) command → its output and exit status."""
    homes: "dict[str, tuple[int, int, str]]" = field(
        default_factory=lambda: {"root": (0, 0, "/root"), "alice": (1001, 1001, "/home/alice")}
    )
    """Each account's UID, primary GID and home."""
    root_runs: "list[tuple[str, bool, str | None]]" = field(default_factory=list)
    """Each ``run_own``: the command, whether ``sudo=True``, the forced mechanism."""
    login_runs: "list[str]" = field(default_factory=list)
    probe_uid: int = 1000
    tmp_mode: int = 0o1777

    def install(self, monkeypatch: pytest.MonkeyPatch, host: UnixHost) -> None:
        async def run_own(h: Any, cmd: str, *, sudo: bool = False, timeout: Any = None) -> Results:
            assert h is host
            forced = _FORCED_ELEVATION.get()
            self.root_runs.append((cmd, sudo, forced[1] if forced else None))
            for prefix, (out, rc) in self.root_answers.items():
                if prefix in cmd:
                    return Results.collect(items=[_ok(cmd, out, rc)])
            return Results.collect(items=[_ok(cmd)])

        async def exec_own(h: Any, cmd: str, **_kw: Any) -> CommandResult:
            assert h is host
            self.login_runs.append(cmd)
            if cmd.startswith("id -u "):
                user = cmd.split()[2]
                if user not in self.homes:
                    return _ok(cmd, f"id: '{user}': no such user", 1)
                uid, gid, home = self.homes[user]
                return _ok(cmd, f"{uid}\n{gid}\n{home}\n")
            return _ok(cmd)

        async def probe_ownership(
            h: Any, paths: list[Path], *, create: Any = None
        ) -> OwnershipProbe:
            assert create is None, "the login makes no stage of its own"
            [tmp] = paths
            found = {tmp: PathOwnership(kind="directory", uid=0, mode=self.tmp_mode)}
            return OwnershipProbe(uid=self.probe_uid, paths=found, unreadable=[])

        monkeypatch.setattr(elevated_transfer, "run_own", run_own)
        monkeypatch.setattr(elevated_transfer, "exec_own", exec_own)
        monkeypatch.setattr("otto.host.docker_host.probe_ownership", probe_ownership)

    def roots(self) -> list[str]:
        """The root commands, the usability probes left out."""
        return [c for c, _, _ in self.root_runs if c not in ("true", "sudo -n true </dev/null")]

    def root_dir(self) -> str:
        """The directory root made for this call (``mkdir -m``, never ``-p``)."""
        [made] = [c for c in self.roots() if c.startswith(_MAKE)]
        root_dir = made.split()[-2]
        assert root_dir.startswith("/tmp/otto-xfer-root-")
        return root_dir


_MAKE = f"sh -c {shlex.quote(elevated_transfer._MAKE_ROOT_DIR)} sh "


def _make(root_dir: str, inbox_owner: int) -> str:
    """Root making its directory and an inbox owned by *inbox_owner*."""
    return f"{_MAKE}{root_dir} {inbox_owner}"


def _mv(src: str, dst: str) -> str:
    """The root move otto types for --user root: onto *dst*, never into a directory there."""
    return f"mv -f -T -- {src} {dst}"


def _take(root_dir: str, name: str) -> str:
    """Root's rename out of the inbox, keeping a regular file with one link only."""
    return (
        f"sh -c {shlex.quote(elevated_transfer._TAKE_OWN_FILE)} sh "
        f"{root_dir}/in/{name} {root_dir}/hold/{name}"
    )


def _as(user: str, command: str, timeout: float = elevated_transfer._METADATA_TIMEOUT_S) -> str:
    """*command* run as *user*: root's ``su`` to them, in a session of its own with no terminal."""
    wrapper = shlex.quote(elevated_transfer._DETACHED_AS)
    bound = elevated_transfer._watchdog_s(timeout)
    return f"sh -c {wrapper} sh {user} {shlex.quote(command)} {bound}"


def _cp(src: str, dst: str) -> str:
    """The copy otto types (as the named user): a regular file only, under umask 077."""
    return f"sh -c {shlex.quote(elevated_transfer._COPY_REGULAR)} sh {src} {dst}"


def _fresh(root_dir: str, name: str) -> str:
    """--user root's fresh copy: a file the login never had a handle on."""
    return (
        f"sh -c {shlex.quote(elevated_transfer._FRESH_COPY)} sh "
        f"{root_dir}/hold/{name} {root_dir}/new/{name}"
    )


def _mv_t_probe(root_dir: str) -> str:
    """Root asking, in its own empty ``new``, whether this host's ``mv`` has ``-T``."""
    return f"sh -c {shlex.quote(elevated_transfer._MV_T_PROBE)} sh {root_dir}/new"


def _rm(root_dir: str) -> str:
    """Root's removal of its directory: never recursing into another account's."""
    return f"sh -c {shlex.quote(elevated_transfer._REMOVE_ROOT_DIR)} sh {root_dir}"


def _empty(root_dir: str) -> str:
    """The inbox's owner emptying it, with their own permissions."""
    return f"sh -c {shlex.quote(elevated_transfer._EMPTY_DIR)} sh {root_dir}/in"


def _write(src: str, dst: str) -> str:
    """The user's write of a handed file onto its destination."""
    return f"sh -c {shlex.quote(elevated_transfer._WRITE_ONTO)} sh {src} {dst}"


_AS_ALICE = f"sh -c {shlex.quote(elevated_transfer._DETACHED_AS)} sh alice "
"""How every command run as alice begins."""


def _write_mode(src: str, dst: str, before: str, mode: str) -> str:
    """The user's write with ``--mode``: *before* set ahead of the bytes, *mode* after them."""
    return f"sh -c {shlex.quote(elevated_transfer._WRITE_WITH_MODE)} sh {src} {dst} {before} {mode}"


def _sizes(rd: str, *paths: str) -> str:
    """Root reading the staging space and each get source's size, to bound the user's copy."""
    return f"sh -c {shlex.quote(elevated_transfer._SIZES)} sh {rd} {' '.join(paths)}"


def _staged_put(monkeypatch: pytest.MonkeyPatch, host: UnixHost) -> list[tuple[list[Path], Path]]:
    """Make the login's own upload succeed for every file; return what it was asked."""
    asked: list[tuple[list[Path], Path]] = []

    async def put_files(*, src_files, dest_dir, show_progress, mode, concurrent=True):
        asked.append((list(src_files), dest_dir))
        assert mode is None, "the stage copy carries no mode: it is set after the chown"
        return Result(
            status=Status.Success,
            value={f: Result(status=Status.Success, value=dest_dir / f.name) for f in src_files},
        )

    monkeypatch.setattr(host._file_transfer, "put_files", put_files)
    return asked


def _src(tmp_path: Path, name: str = "f.txt") -> Path:
    p = tmp_path / name
    p.write_text("x")
    return p


# ---------------------------------------------------------------------------
# Who elevates
# ---------------------------------------------------------------------------


class TestElevates:
    def test_root_may_elevate_even_with_a_direct_root_cred(self):
        """Whether it does is measured: root's own login is tried first."""
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        assert elevated_transfer.elevates(host, "root")

    def test_a_user_with_no_cred_elevates(self):
        assert elevated_transfer.elevates(_host(), "alice")

    def test_a_proxied_user_elevates(self):
        host = _host(
            Cred(login=LOGIN, password="v"),
            Cred(login="alice", password="a", proxy="su", via=LOGIN),
        )
        assert elevated_transfer.elevates(host, "alice")

    def test_a_direct_cred_user_authenticates(self):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="alice", password="a"))
        assert not elevated_transfer.elevates(host, "alice")
        assert not elevated_transfer.elevates(host, None)

    @pytest.mark.parametrize("user", ["1000", "1000:1000", "alice:staff", "a$(id)"])
    @pytest.mark.asyncio
    async def test_a_non_login_name_is_refused_before_anything_runs(
        self, user: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        with pytest.raises(ValueError, match=r"needs a login name"):
            await host.put(_src(tmp_path), Path("/opt"), user=user)
        assert box.root_runs == []
        assert box.login_runs == []


# ---------------------------------------------------------------------------
# sudo or su
# ---------------------------------------------------------------------------


class TestTransferElevation:
    @pytest.mark.asyncio
    async def test_sudo_that_works_is_used(self, monkeypatch: pytest.MonkeyPatch):
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        assert await elevated_transfer.transfer_elevation(host) == "sudo"
        assert box.root_runs == [("true", True, "sudo")]

    @pytest.mark.asyncio
    async def test_passwordless_login_asks_sudo_non_interactively(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """No password to answer with: ``sudo -n``, which fails rather than prompting."""
        host = _host(Cred(login=LOGIN))
        box = Box()
        box.install(monkeypatch, host)
        assert await elevated_transfer.transfer_elevation(host) == "sudo"
        assert box.root_runs == [("sudo -n true </dev/null", False, None)]

    @pytest.mark.asyncio
    async def test_falls_back_to_su_with_roots_password(self, monkeypatch: pytest.MonkeyPatch):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)
        calls = iter([("vagrant is not in the sudoers file", 1), ("", 0)])

        async def run_own(h: Any, cmd: str, *, sudo: bool = False, timeout: Any = None):
            forced = _FORCED_ELEVATION.get()
            box.root_runs.append((cmd, sudo, forced[1] if forced else None))
            out, rc = next(calls)
            return Results.collect(items=[_ok(cmd, out, rc)])

        monkeypatch.setattr(elevated_transfer, "run_own", run_own)
        assert await elevated_transfer.transfer_elevation(host) == "su"
        assert box.root_runs == [("true", True, "sudo"), ("true", True, "su")]

    @pytest.mark.asyncio
    async def test_a_refused_sudo_password_falls_back_to_su(self, monkeypatch: pytest.MonkeyPatch):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        seen: list[str | None] = []

        async def run_own(h: Any, cmd: str, *, sudo: bool = False, timeout: Any = None):
            forced = _FORCED_ELEVATION.get()
            seen.append(forced[1] if forced else None)
            if forced and forced[1] == "sudo":
                raise PasswordRefusedError("refused")
            return Results.collect(items=[_ok(cmd)])

        monkeypatch.setattr(elevated_transfer, "run_own", run_own)
        assert await elevated_transfer.transfer_elevation(host) == "su"
        assert seen == ["sudo", "su"]

    @pytest.mark.asyncio
    async def test_neither_refuses_up_front_saying_why(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """No sudo rights and no root password: refused before any stage or upload."""
        host = _host()
        box = Box(root_answers={"true": ("vagrant is not in the sudoers file", 1)})
        box.install(monkeypatch, host)
        asked = _staged_put(monkeypatch, host)
        with pytest.raises(UnsupportedOnUserlandError) as caught:
            await host.put(_src(tmp_path), Path("/usr/local"), user="root")
        msg = str(caught.value)
        assert "sudo is not usable" in msg
        assert "not in the sudoers file" in msg
        assert "no root cred with a password to answer su" in msg
        assert asked == []
        assert box.login_runs == []

    @pytest.mark.asyncio
    async def test_declared_elevation_is_the_only_one_asked(self, monkeypatch: pytest.MonkeyPatch):
        """Declared picks the mechanism: sudo is never tried, su is checked once, bounded."""
        host = _host(
            Cred(login=LOGIN, password="v"),
            Cred(login="root", password="r"),
            userland_options=UserlandOptions(elevation="su"),
        )
        box = Box()
        box.install(monkeypatch, host)
        assert await elevated_transfer.transfer_elevation(host) == "su"
        assert box.root_runs == [("true", True, "su")]

    @pytest.mark.asyncio
    async def test_declared_su_without_a_root_password_refuses_rather_than_hangs(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """No answer for su's prompt: refused up front, never an unbounded root command."""
        host = _host(userland_options=UserlandOptions(elevation="su"))
        box = Box()
        box.install(monkeypatch, host)
        with pytest.raises(UnsupportedOnUserlandError, match=r"no root cred with a password"):
            await elevated_transfer.transfer_elevation(host)
        assert box.root_runs == []

    @pytest.mark.asyncio
    async def test_declared_none_is_refused(self, monkeypatch: pytest.MonkeyPatch):
        host = _host(userland_options=UserlandOptions(elevation="none"))
        Box().install(monkeypatch, host)
        with pytest.raises(UnsupportedOnUserlandError, match=r"elevation is 'none'"):
            await elevated_transfer.transfer_elevation(host)

    @pytest.mark.asyncio
    async def test_measured_once_per_login(self, monkeypatch: pytest.MonkeyPatch):
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        await elevated_transfer.transfer_elevation(host)
        await elevated_transfer.transfer_elevation(host)
        assert len(box.root_runs) == 1
        host.rebuild_connections()
        assert host._elevated_via == {}

    @pytest.mark.asyncio
    async def test_a_root_login_elevates_with_nothing(self, monkeypatch: pytest.MonkeyPatch):
        host = _host(Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)
        assert await elevated_transfer.transfer_elevation(host) == "root"
        await elevated_transfer.run_elevated(host, "root", "mv -f a b")
        assert box.root_runs == [("mv -f a b", False, None)]


class TestElevatingWith:
    """The forced mechanism reaches ``_elevate`` on that host alone, inside the block alone."""

    def test_forces_su_on_this_host_only(self):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        other = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        host._live_session_mgr()._set_current_user(LOGIN)
        other._live_session_mgr()._set_current_user(LOGIN)
        host._userland()._resolved = {"elevation": "sudo"}
        other._userland()._resolved = {"elevation": "sudo"}
        with elevating_with(host, "su"):
            assert host._elevate("mv a b").command == "su -c 'mv a b'"
            assert other._elevate("mv a b").command.endswith("sudo -S mv a b")
        assert host._elevate("mv a b").command.endswith("sudo -S mv a b")

    def test_holds_the_host_itself_not_its_id(self):
        """An ``id`` can be reused once a host is collected; the object cannot."""
        host = _host()
        with elevating_with(host, "su"):
            forced = _FORCED_ELEVATION.get()
            assert forced is not None
            assert forced[0] is host
        assert _FORCED_ELEVATION.get() is None

    def test_refuses_an_unknown_mechanism(self):
        with (
            pytest.raises(ValueError, match=r"no elevation mechanism 'doas'"),
            elevating_with(_host(), "doas"),
        ):
            pass


# ---------------------------------------------------------------------------
# --user root: root's own login first
# ---------------------------------------------------------------------------


def _refused_root_login(monkeypatch: pytest.MonkeyPatch, host: UnixHost) -> list[str]:
    """Make root's own SSH login refused, as stock sshd refuses a root password."""
    from otto.host._asyncssh import asyncssh

    tried: list[str] = []

    async def ssh_as(*, user: str) -> Any:
        tried.append(user)
        raise asyncssh.PermissionDenied("Permission denied")

    monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
    return tried


class TestRootLogin:
    @pytest.mark.asyncio
    async def test_a_working_root_login_is_used_as_it_is(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A key-only root cred and a login with no sudo: root's own login carries it."""
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)
        direct: list[tuple[list[Path], Path]] = []

        async def ssh_as(*, user: str) -> Any:
            assert user == "root"
            return object()

        class Direct:
            async def put_files(self, *, src_files, dest_dir, show_progress, mode, concurrent):
                direct.append((list(src_files), dest_dir))
                return Result(status=Status.Success)

        monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
        monkeypatch.setattr(host, "_transfer_for", lambda user: Direct())
        src = _src(tmp_path)

        result = await host.put(src, Path("/usr/local"), user="root")

        assert result.status is Status.Success, result.msg
        assert direct == [([src], Path("/usr/local"))]
        assert box.root_runs == []
        assert host._root_login_works is True

    @pytest.mark.asyncio
    async def test_a_refused_root_login_elevates_and_is_asked_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        Box().install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        tried = _refused_root_login(monkeypatch, host)

        first = await host.put(_src(tmp_path), Path("/opt"), user="root")
        second = await host.put(_src(tmp_path), Path("/opt"), user="root")

        assert first.status is Status.Success, first.msg
        assert second.status is Status.Success, second.msg
        assert tried == ["root"]
        assert host._root_login_works is False
        host.rebuild_connections()
        assert host._root_login_works is None

    @pytest.mark.asyncio
    async def test_an_unreachable_host_is_not_read_as_a_refused_root_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)

        async def ssh_as(*, user: str) -> Any:
            raise ConnectionRefusedError("connection refused")

        monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
        with pytest.raises(ConnectionRefusedError):
            await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert box.root_runs == []
        assert host._root_login_works is None

    @pytest.mark.asyncio
    async def test_a_wrapped_refusal_is_still_a_refused_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The connection layer re-raises asyncssh's refusal wrapped: it is found in the chain."""
        from otto.host._asyncssh import asyncssh
        from otto.host.errors import SessionSetupError

        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        Box().install(monkeypatch, host)
        _staged_put(monkeypatch, host)

        refused = asyncssh.PermissionDenied("Permission denied")

        async def ssh_as(*, user: str) -> Any:
            raise SessionSetupError("box: ssh as 'root' failed") from refused

        monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
        result = await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert result.status is Status.Success, result.msg
        assert host._root_login_works is False

    @pytest.mark.asyncio
    async def test_a_refusal_suppressed_with_from_none_is_not_a_refused_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A timeout raised ``from None`` while a refusal was being handled: the timeout speaks."""
        from otto.host._asyncssh import asyncssh

        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)

        def refuse() -> None:
            raise asyncssh.PermissionDenied("an unrelated refusal")

        async def ssh_as(*, user: str) -> Any:
            try:
                refuse()
            except asyncssh.PermissionDenied:
                raise TimeoutError("root's login timed out") from None

        monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
        with pytest.raises(TimeoutError):
            await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert box.root_runs == []
        assert host._root_login_works is None

    @pytest.mark.asyncio
    async def test_a_hop_refusing_its_own_login_is_raised_not_read_as_roots(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The hop is opened before root's login is tried: its refusal is the hop's."""
        from otto.host._asyncssh import asyncssh

        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)
        tried: list[str] = []

        async def open_tunnel() -> None:
            raise asyncssh.PermissionDenied("the hop refused its login")

        async def ssh_as(*, user: str) -> Any:
            tried.append(user)
            return object()

        monkeypatch.setattr(host._connections, "open_tunnel", open_tunnel)
        monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
        with pytest.raises(asyncssh.PermissionDenied, match="hop"):
            await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert tried == [], "root's login was tried before the hop was up"
        assert box.root_runs == []
        assert host._root_login_works is None

    @pytest.mark.parametrize(
        "failure",
        [ConnectionResetError("reset by peer"), RuntimeError("unexpected"), TimeoutError()],
    )
    @pytest.mark.asyncio
    async def test_a_failure_that_is_not_a_refusal_is_raised_and_not_remembered(
        self, failure: BaseException, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)

        async def ssh_as(*, user: str) -> Any:
            raise failure

        monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
        with pytest.raises(type(failure)):
            await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert box.root_runs == []
        assert host._root_login_works is None

    @pytest.mark.asyncio
    async def test_a_recursive_get_on_roots_own_login_lists_as_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The tree is listed on root's connection, not the login's, so root's tree is walked."""
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        Box().install(monkeypatch, host)
        walked: list[tuple[str, Any]] = []

        async def ssh_as(*, user: str) -> Any:
            return object()

        async def exec_own(h: Any, cmd: str, **kw: Any) -> CommandResult:
            walked.append((cmd, kw.get("user")))
            return _ok(cmd, "t d\nf /root/cfg/k\nn 1\n")

        async def no_login_walk(_path: Any) -> Any:
            raise AssertionError("the tree was listed as the login")

        class Direct:
            async def get_files(self, *, src_files, dest_dir, show_progress, concurrent):
                return Result(
                    status=Status.Success,
                    value={
                        f: Result(status=Status.Success, value=dest_dir / f.name) for f in src_files
                    },
                )

        monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
        monkeypatch.setattr("otto.host.unix_host.exec_own", exec_own)
        monkeypatch.setattr(host, "_walk_remote", no_login_walk)
        monkeypatch.setattr(host, "_transfer_for", lambda user: Direct())

        result = await host.get(Path("/root/cfg"), tmp_path, user="root", recursive=True)

        assert result.status is Status.Success, result.msg
        assert walked
        assert all(user == "root" for _, user in walked)

    @pytest.mark.asyncio
    async def test_no_root_cred_elevates_without_asking(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        Box().install(monkeypatch, host)
        _staged_put(monkeypatch, host)

        async def ssh_as(**_kw: Any) -> Any:
            raise AssertionError("no root cred: nothing to log in with")

        monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
        result = await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert result.status is Status.Success, result.msg


# ---------------------------------------------------------------------------
# put
# ---------------------------------------------------------------------------


class TestElevatedPut:
    @pytest.mark.asyncio
    async def test_issue_1634_root_put_with_a_refused_root_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The login uploads into root's inbox; root takes, owns and moves it."""
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)
        asked = _staged_put(monkeypatch, host)
        _refused_root_login(monkeypatch, host)
        src = _src(tmp_path)

        result = await host.put(src, Path("/usr/local"), user="root")

        assert result.status is Status.Success, result.msg
        assert result.value[src].value == Path("/usr/local/f.txt")
        assert host._user_transfers == {}
        rd = box.root_dir()
        assert asked == [([src], Path(rd) / "in")]
        assert box.roots() == [
            _make(rd, 1000),
            _take(rd, "f.txt"),
            _mv_t_probe(rd),
            _fresh(rd, "f.txt"),
            f"chown -h 0:0 -- {rd}/new/f.txt",
            _mv(f"{rd}/new/f.txt", "/usr/local/f.txt"),
            _rm(rd),
        ], "taken into root's own directory, owned there, then moved: nothing else is chowned"
        assert all(m == "sudo" for c, s, m in box.root_runs if s)
        assert box.login_runs[-1] == _empty(rd), (
            "the login makes no stage of its own: it only empties the inbox it was given"
        )

    @pytest.mark.asyncio
    async def test_mode_is_set_after_the_chown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """chown clears setuid, so the mode is set after it; both in root's directory."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        a, b = _src(tmp_path, "a"), _src(tmp_path, "b")

        result = await host.put([a, b], Path("/opt/bin"), user="root", mode="4755")

        assert result.status is Status.Success, result.msg
        rd = box.root_dir()
        assert box.roots()[5:-1] == [
            _fresh(rd, "b"),
            f"chown -h 0:0 -- {rd}/new/a {rd}/new/b",
            f"chmod 4755 -- {rd}/new/a {rd}/new/b",
            _mv(f"{rd}/new/a", "/opt/bin/a"),
            _mv(f"{rd}/new/b", "/opt/bin/b"),
        ]

    @pytest.mark.asyncio
    async def test_another_user_writes_the_file_into_place_as_themselves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Root only hands the file over; where it lands is up to alice's permissions."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        src = _src(tmp_path, "a")

        result = await host.put(src, Path("/opt/bin"), user="alice", mode="4750")

        assert result.status is Status.Success, result.msg
        assert result.value[src].value == Path("/opt/bin/a")
        rd = box.root_dir()
        assert box.roots() == [
            _make(rd, 1000),
            _take(rd, "a"),
            f"chmod 600 -- {rd}/hold/a",
            f"chown -h 1001:1001 -- {rd}/hold/a",
            f"chmod 0711 -- {rd}/hold",
            _as(
                "alice",
                _write_mode(f"{rd}/hold/a", "/opt/bin/a", "700", "4750"),
                elevated_transfer._bound_for(src.stat().st_size),
            ),
            _rm(rd),
        ], "no root command names a path outside root's own directory"

    @pytest.mark.asyncio
    async def test_a_write_alice_may_not_make_is_that_files_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """``~alice/conf -> /etc/profile.d``: the write is alice's, so it is refused."""
        host = _host()
        box = Box(root_answers={"/home/alice/conf/a": ("sh: can't create: Permission denied", 1)})
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        a, b = _src(tmp_path, "a"), _src(tmp_path, "b")

        result = await host.put([a, b], Path("conf"), user="alice", mode=0o644)

        assert "writing it into /home/alice/conf as 'alice' failed" in result.value[a].msg
        assert result.value[b].status is Status.Success
        assert box.roots()[-2] == _as(
            "alice",
            _write_mode(f"{box.root_dir()}/hold/b", "/home/alice/conf/b", "600", "644"),
            elevated_transfer._bound_for(b.stat().st_size),
        ), "each file gets its mode in its own write, not in a batch after the last"

    @pytest.mark.asyncio
    async def test_relative_destination_lands_in_the_users_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        src = _src(tmp_path)

        here = await host.put(src, Path(), user="alice")
        sub = await host.put(src, Path("drop"), user="root")

        assert here.value[src].value == Path("/home/alice/f.txt")
        assert sub.value[src].value == Path("/root/drop/f.txt")

    @pytest.mark.asyncio
    async def test_relative_destination_under_default_dest_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host(default_dest_dir=Path("/srv/drop"))
        Box().install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        src = _src(tmp_path)

        result = await host.put(src, Path("x"), user="root")

        assert result.value[src].value == Path("/srv/drop/x/f.txt")

    @pytest.mark.asyncio
    async def test_unknown_account_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        Box().install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        with pytest.raises(ValueError, match=r"no account 'bob'"):
            await host.put(_src(tmp_path), Path("/opt"), user="bob")

    @pytest.mark.asyncio
    async def test_a_failed_move_is_that_files_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box(root_answers={" /nope/a": ("mv: cannot overwrite directory", 1)})
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        a, b = _src(tmp_path, "a"), _src(tmp_path, "b")

        result = await host.put([a, b], Path("/nope"), user="root")

        assert result.value[a].status is Status.Error
        assert "moving it into /nope as root failed: mv: cannot overwrite" in result.value[a].msg
        assert result.value[b].status is Status.Success
        assert any(c.endswith(" /nope/b") for c in box.roots())

    @pytest.mark.asyncio
    async def test_a_failed_chown_moves_nothing_and_skips_the_mode(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box(root_answers={"chown -h 0:0": ("chown: invalid group", 1)})
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        src = _src(tmp_path)

        result = await host.put(src, Path("/opt"), user="root", mode=0o755)

        assert result.status is Status.Error
        msg = result.value[src].msg
        assert "chown to 'root' (0:0) failed, so it was not moved into /opt" in msg
        assert not any(c.startswith(("chmod", "mv ")) for c in box.roots())

    @pytest.mark.asyncio
    async def test_a_failed_upload_keeps_its_verdict_and_roots_directory_is_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        src = _src(tmp_path)

        async def put_files(*, src_files, dest_dir, show_progress, mode, concurrent=True):
            return Result(
                status=Status.Error,
                value={src: Result(status=Status.Error, msg="scp: write failed")},
            )

        monkeypatch.setattr(host._file_transfer, "put_files", put_files)
        result = await host.put(src, Path("/opt"), user="root")

        assert result.value[src].msg == "scp: write failed"
        rd = box.root_dir()
        assert box.roots() == [_make(rd, 1000), _rm(rd)]
        assert box.login_runs[-1] == _empty(rd)

    @pytest.mark.asyncio
    async def test_an_interrupted_put_still_removes_roots_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The removal is held through the interrupt, then the interrupt goes on."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)

        async def put_files(**_kw: Any) -> Result:
            raise asyncio.CancelledError

        monkeypatch.setattr(host._file_transfer, "put_files", put_files)
        with pytest.raises(asyncio.CancelledError):
            await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert box.roots()[-1] == _rm(box.root_dir())

    @pytest.mark.asyncio
    async def test_an_untrusted_tmp_stages_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box(tmp_mode=0o777)
        box.install(monkeypatch, host)
        asked = _staged_put(monkeypatch, host)
        with pytest.raises(StagingRefusedError, match=r"sticky bit"):
            await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert asked == []
        assert box.roots() == []

    @pytest.mark.asyncio
    async def test_uploads_as_another_account_are_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The inbox is the login's: a backend uploading as someone else could not write it."""
        host = _host(
            Cred(login=LOGIN, password="v", protocols=["telnet"]),
            Cred(login="sshuser", password="s", protocols=["ssh"]),
            term="telnet",
            transfer="scp",
        )
        Box().install(monkeypatch, host)
        with pytest.raises(StagingRefusedError, match=r"scp uploads as 'sshuser'"):
            await host.put(_src(tmp_path), Path("/opt"), user="root")

    @pytest.mark.asyncio
    async def test_dry_run_contacts_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)

        async def ssh_as(**_kw: Any) -> Any:
            raise AssertionError("a dry run logs in as nobody")

        monkeypatch.setattr(host._connections, "ssh_as", ssh_as)
        with active_context(dry_run=True):
            result = await host.put(_src(tmp_path), Path("rel"), user="root")
        assert result.status is Status.NotRun
        assert box.root_runs == []
        assert box.login_runs == []

    @pytest.mark.asyncio
    async def test_recursive_put_builds_the_skeleton_as_the_user(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """``mkdir -p`` as alice: what it creates is hers, missing parents included."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        tree = tmp_path / "tree"
        (tree / "sub").mkdir(parents=True)
        (tree / "a").write_text("a")
        (tree / "sub" / "b").write_text("b")

        result = await host.put(tree, Path("app"), user="alice", recursive=True)

        assert result.status is Status.Success, result.msg
        roots = box.roots()
        assert roots[0] == _as("alice", "mkdir -p -- /home/alice/app/tree /home/alice/app/tree/sub")
        assert not any(c.startswith("chown") and "/home/alice" in c for c in roots)
        assert any(c.startswith(_AS_ALICE) and "/home/alice/app/tree/sub/b" in c for c in roots)

    @pytest.mark.asyncio
    async def test_inside_as_user_is_refused_naming_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The commands would run as the switched user while the login uploads."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        # An enclosing as_user("bob"): the session's commands run as bob.
        monkeypatch.setattr(UnixHost, "_acting_user", lambda _self, user: user or "bob")
        with pytest.raises(StagingRefusedError, match=r"as_user\(\)"):
            await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert box.login_runs == []

    @pytest.mark.asyncio
    async def test_a_link_put_in_the_inbox_is_refused_before_root_touches_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The inbox is the login's: root keeps only a regular file with one link from it."""
        host = _host()
        box = Box(
            root_answers={
                "with one link": ("/tmp/r/in/f.txt is not a regular file with one link", 3)
            }
        )
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        src = _src(tmp_path)

        result = await host.put(src, Path("/opt"), user="root", mode=0o644)

        assert result.status is Status.Error
        assert "root did not take it from the staging directory" in result.value[src].msg
        assert not any(c.startswith(("chown", "chmod", "mv ")) for c in box.roots())
        assert box.roots()[-1] == _rm(box.root_dir())

    @pytest.mark.asyncio
    async def test_two_uploads_with_one_name_are_refused_not_overwritten(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        asked = _staged_put(monkeypatch, host)
        a = _src(tmp_path, "f.txt")
        (tmp_path / "b").mkdir()
        b = _src(tmp_path / "b", "f.txt")

        result = await host.put([a, b], Path("/opt"), user="root")

        assert result.value[a].status is Status.Success
        assert f"has the same name as {a}" in result.value[b].msg
        [(files, _)] = asked
        assert files == [a]

    @pytest.mark.parametrize("user", ["root", "alice"])
    @pytest.mark.asyncio
    async def test_a_file_named_like_roots_own_directories_lands(
        self, user: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """``in``, ``hold`` and ``new`` are directories of root's, never a held file's name."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        files = [_src(tmp_path, name) for name in ("in", "hold", "new")]

        result = await host.put(files, Path("/opt"), user=user)

        assert result.status is Status.Success, result.msg
        rd = box.root_dir()
        assert _take(rd, "in") in box.roots()
        assert f"{rd}/in/in {rd}/hold/in" in _take(rd, "in")

    def test_root_never_removes_recursively(self):
        """A recursive rm as root can be steered by whoever owns the tree; root unlinks only."""
        assert "rm -r" not in elevated_transfer._REMOVE_ROOT_DIR
        assert 'rm -f -- "$e"' in elevated_transfer._REMOVE_ROOT_DIR
        assert 'chmod 0700 -- "$1/in"' in elevated_transfer._REMOVE_ROOT_DIR

    @pytest.mark.asyncio
    async def test_sudo_without_a_password_never_waits_on_a_prompt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Measured usable by ``sudo -n``: every root command is ``sudo -n`` too."""
        host = _host(Cred(login=LOGIN))
        box = Box()
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)

        result = await host.put(_src(tmp_path), Path("/opt"), user="alice")

        assert result.status is Status.Success, result.msg
        assert box.roots()
        assert all(c.startswith("sudo -n ") and c.endswith(" </dev/null") for c in box.roots())
        assert not any(sudo for _, sudo, _ in box.root_runs)


# ---------------------------------------------------------------------------
# get
# ---------------------------------------------------------------------------


def _fetch_all(monkeypatch: pytest.MonkeyPatch, host: UnixHost) -> list[list[Path]]:
    """Make the login's own fetch succeed for every file; return what it was asked."""
    fetched: list[list[Path]] = []

    async def get_files(*, src_files, dest_dir, show_progress, concurrent=True):
        fetched.append(list(src_files))
        return Result(
            status=Status.Success,
            value={f: Result(status=Status.Success, value=dest_dir / f.name) for f in src_files},
        )

    monkeypatch.setattr(host._file_transfer, "get_files", get_files)
    return fetched


class TestElevatedGet:
    @pytest.mark.asyncio
    async def test_root_get_copies_as_root_and_fetches_as_the_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)
        _refused_root_login(monkeypatch, host)
        fetched = _fetch_all(monkeypatch, host)
        shadow, rel = Path("/etc/shadow"), Path(".bashrc")

        result = await host.get([shadow, rel], tmp_path, user="root")

        assert result.status is Status.Success, result.msg
        assert set(result.value) == {shadow, rel}, "keyed by the sources as passed"
        assert result.value[rel].value == tmp_path / ".bashrc"
        [staged] = fetched
        rd = box.root_dir()
        assert staged == [Path(rd) / "hold" / "shadow", Path(rd) / "hold" / ".bashrc"]
        assert box.roots() == [
            _make(rd, 0),
            _sizes(rd, "/etc/shadow", "/root/.bashrc"),
            _cp("/etc/shadow", f"{rd}/in/shadow"),
            _take(rd, "shadow"),
            _cp("/root/.bashrc", f"{rd}/in/.bashrc"),
            _take(rd, ".bashrc"),
            f"chmod 600 -- {rd}/hold/shadow {rd}/hold/.bashrc",
            f"chown -h 1000 -- {rd}/hold/shadow {rd}/hold/.bashrc",
            f"chmod 0711 -- {rd}/hold",
            _empty(rd),
            _rm(rd),
        ], "the copy keeps the source's mode, so the login (by UID) is given read of it"
        assert not any(c.startswith(("rm", "mkdir")) for c in box.login_runs), (
            "the login fetches from root's directory: it stages nothing of its own"
        )

    def test_the_copy_is_never_readable_by_others(self):
        """``cp`` keeps a 0644 source's mode: under umask 077 the copy is 0600 at most."""
        assert elevated_transfer._COPY_REGULAR.startswith("umask 077; ")
        assert elevated_transfer._COPY_REGULAR.endswith('exec chmod 600 -- "$2"'), (
            "a default ACL makes umask moot: the explicit chmod also sets the ACL mask"
        )

    @pytest.mark.asyncio
    async def test_another_user_reads_with_their_own_permissions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """``get --user alice /etc/shadow`` is alice's read, not root's."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        _fetch_all(monkeypatch, host)

        result = await host.get(Path("/etc/hosts"), tmp_path, user="alice")

        assert result.status is Status.Success, result.msg
        rd = box.root_dir()
        assert box.roots() == [
            _make(rd, 1001),
            _sizes(rd, "/etc/hosts"),
            _as("alice", _cp("/etc/hosts", f"{rd}/in/hosts")),
            _take(rd, "hosts"),
            f"chmod 600 -- {rd}/hold/hosts",
            f"chown -h 1000 -- {rd}/hold/hosts",
            f"chmod 0711 -- {rd}/hold",
            _as("alice", _empty(rd)),
            _rm(rd),
        ]

    @pytest.mark.asyncio
    async def test_a_failed_copy_is_that_files_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box(root_answers={"sh /nope ": ("/nope is not a regular file", 3)})
        box.install(monkeypatch, host)
        _fetch_all(monkeypatch, host)

        result = await host.get([Path("/nope"), Path("/etc/shadow")], tmp_path, user="root")

        assert (
            "copying it as 'root' failed: /nope is not a regular file"
            in result.value[Path("/nope")].msg
        )
        assert result.value[Path("/etc/shadow")].status is Status.Success

    @pytest.mark.asyncio
    async def test_a_copy_root_will_not_take_is_that_files_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """alice swapped a link into her inbox: root refuses it, and hands nothing over."""
        host = _host()
        box = Box(root_answers={"with one link": ("is not a regular file with one link", 3)})
        box.install(monkeypatch, host)
        fetched = _fetch_all(monkeypatch, host)

        result = await host.get(Path("/etc/hosts"), tmp_path, user="alice")

        assert "root did not take the copy" in result.value[Path("/etc/hosts")].msg
        assert fetched == []
        assert not any(c.startswith(("chmod", "chown")) for c in box.roots())

    @pytest.mark.asyncio
    async def test_two_sources_with_one_name_are_refused_not_overwritten(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        _fetch_all(monkeypatch, host)
        a, b = Path("/a/log"), Path("/b/log")
        result = await host.get([a, b], tmp_path, user="root")

        assert result.value[a].status is Status.Success
        assert "has the same name as /a/log" in result.value[b].msg
        assert [c for c in box.roots() if c.startswith(_cp("", "").split(" sh ")[0])] == [
            _cp("/a/log", f"{box.root_dir()}/in/log")
        ]

    @pytest.mark.asyncio
    async def test_an_unknown_account_is_refused_for_an_absolute_source(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A typo'd --user is refused even though no home is needed to find the source."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        with pytest.raises(ValueError, match=r"no account 'bob'"):
            await host.get(Path("/etc/hosts"), tmp_path, user="bob")
        assert box.roots() == []

    @pytest.mark.asyncio
    async def test_an_untrusted_tmp_copies_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box(tmp_mode=0o777)
        box.install(monkeypatch, host)
        with pytest.raises(StagingRefusedError, match=r"sticky bit"):
            await host.get(Path("/etc/shadow"), tmp_path, user="root")
        assert box.roots() == []

    @pytest.mark.asyncio
    async def test_recursive_get_lists_as_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box(root_answers={"sh -c": ("t d\nd /root/cfg/sub\nf /root/cfg/sub/k\nn 2\n", 0)})
        box.install(monkeypatch, host)

        async def no_login_walk(_path: Any) -> Any:
            raise AssertionError("the tree was listed as the login")

        monkeypatch.setattr(host, "_walk_remote", no_login_walk)
        _fetch_all(monkeypatch, host)
        result = await host.get(Path("cfg"), tmp_path, user="root", recursive=True)

        assert result.status is Status.Success, result.msg
        assert set(result.value) == {Path("cfg")}
        assert result.value[Path("cfg")].value[Path("sub/k")].status is Status.Success
        assert box.roots()[0].startswith("sh -c "), "the tree was listed as root"
        assert any(" sh /root/cfg/sub/k " in c for c in box.roots())

    @pytest.mark.asyncio
    async def test_recursive_get_lists_as_the_user(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box(
            root_answers={
                "su -s": ("t d\nd /home/alice/cfg/sub\nf /home/alice/cfg/sub/k\nn 2\n", 0)
            }
        )
        box.install(monkeypatch, host)
        _fetch_all(monkeypatch, host)

        result = await host.get(Path("cfg"), tmp_path, user="alice", recursive=True)

        assert result.status is Status.Success, result.msg
        assert box.roots()[0].startswith(_AS_ALICE)
        assert "/home/alice/cfg" in box.roots()[0]


class TestCapabilities:
    def test_put_and_get_user_are_chown(self):
        from otto.host.capability_grid import UserSupport

        assert UnixHost.capabilities.put_user is UserSupport.chown
        assert UnixHost.capabilities.get_user is UserSupport.chown


# ---------------------------------------------------------------------------
# Removing root's directory
# ---------------------------------------------------------------------------


class TestStagingCleanup:
    @pytest.mark.parametrize("verb", ["put", "get"])
    @pytest.mark.asyncio
    async def test_a_directory_root_did_not_make_is_never_cleaned_up(
        self, verb: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Issue #1775: another account planted the name first, holding ``in -> /etc``.

        ``mkdir`` fails, and nothing more runs: no inbox emptying (as root, for
        ``--user root``) and no removal.
        """
        host = _host()
        box = Box(root_answers={_MAKE: ("mkdir: can't create directory: File exists", 1)})
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        sentinel = tmp_path / "etc"
        sentinel.mkdir()
        (sentinel / "passwd").write_text("keep")

        transfer = (
            host.put(_src(tmp_path), Path("/opt"), user="root")
            if verb == "put"
            else host.get([Path("/etc/shadow")], tmp_path / "back", user="root")
        )
        with pytest.raises(StagingRefusedError, match="File exists"):
            await transfer

        root_dir = box.root_dir()
        ran = [c for c, _, _ in box.root_runs] + box.login_runs
        assert not any(_EMPTY_MARK in c for c in ran), ran
        assert not any(_REMOVE_MARK in c for c in ran), ran
        owner = box.probe_uid if verb == "put" else 0
        assert [c for c in box.roots() if root_dir in c] == [_make(root_dir, owner)]
        assert (sentinel / "passwd").read_text() == "keep"


_EMPTY_MARK = shlex.quote(elevated_transfer._EMPTY_DIR)
_REMOVE_MARK = shlex.quote(elevated_transfer._REMOVE_ROOT_DIR)


@pytest.mark.asyncio
async def test_an_inbox_that_cannot_be_emptied_still_has_roots_removal_attempted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Issue #1781: the inbox step raising does not skip root's removal of its directory."""
    host = _host()
    box = Box()
    box.install(monkeypatch, host)
    _staged_put(monkeypatch, host)
    login_exec = elevated_transfer.exec_own

    async def exec_own(h: Any, cmd: str, **kw: Any) -> CommandResult:
        if _EMPTY_MARK in cmd:
            raise PasswordRefusedError("su refused the password")
        return await login_exec(h, cmd, **kw)

    monkeypatch.setattr(elevated_transfer, "exec_own", exec_own)
    result = await host.put(_src(tmp_path), Path("/root"), user="root")

    assert result.status is Status.Success, result.msg
    assert box.roots()[-1] == _rm(box.root_dir()), box.roots()


@pytest.mark.asyncio
async def test_a_root_put_where_mv_has_no_dash_t_is_refused_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Issue #1783: BusyBox before 1.33 has no ``mv -T``; nothing is copied or moved."""
    host = _host()
    box = Box(root_answers={'mv -f -T -- "$1/a"': ("", 1)})
    box.install(monkeypatch, host)
    _staged_put(monkeypatch, host)
    src = _src(tmp_path)

    result = await host.put(src, Path("/opt"), user="root")

    assert result.status is Status.Error
    assert "no -T (BusyBox before 1.33)" in result.value[src].msg
    rd = box.root_dir()
    assert box.roots() == [_make(rd, 1000), _take(rd, "f.txt"), _mv_t_probe(rd), _rm(rd)]


@pytest.mark.asyncio
async def test_a_root_put_whose_probe_file_cannot_be_made_does_not_blame_mv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A full or read-only ``/tmp`` fails the probe before ``mv`` is asked: say that, not -T."""
    host = _host()
    box = Box(root_answers={'mv -f -T -- "$1/a"': ("sh: can't create: No space left on device", 2)})
    box.install(monkeypatch, host)
    _staged_put(monkeypatch, host)
    src = _src(tmp_path)

    result = await host.put(src, Path("/opt"), user="root")

    assert result.status is Status.Error
    msg = result.value[src].msg
    assert "No space left on device" in msg, msg
    assert "no -T" not in msg, msg


@pytest.mark.asyncio
async def test_a_get_and_a_put_as_another_user_never_ask_for_mv_dash_t(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Only ``--user root``'s landing needs ``mv -T``: elsewhere it is not even asked."""
    host = _host()
    box = Box()
    box.install(monkeypatch, host)
    _staged_put(monkeypatch, host)
    await host.put(_src(tmp_path), Path("/home/alice"), user="alice")
    assert not any("mv -f -T" in c for c in box.roots()), box.roots()


@pytest.mark.asyncio
async def test_each_step_as_the_user_is_bounded_by_the_size_it_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Issue #1779: the account cannot hold a put or a get forever; the bound scales with size."""
    host = _host()
    big = 100 * 1024 * 1024
    box = Box(root_answers={elevated_transfer._SIZES[:20]: (f"{1 << 30}\n{big}\n", 0)})
    box.install(monkeypatch, host)
    _staged_put(monkeypatch, host)
    _fetch_all(monkeypatch, host)
    bounds: dict[str, float] = {}
    run_elevated = elevated_transfer.run_elevated

    async def recording(h: Any, how: str, command: str, *, timeout: float = 120.0) -> Any:
        if "setsid su" in command and "cp -- " in command:
            bounds["copy"] = timeout
        elif "setsid su" in command and "nothing is written onto it" in command:
            bounds["write"] = timeout
        return await run_elevated(h, how, command, timeout=timeout)

    monkeypatch.setattr(elevated_transfer, "run_elevated", recording)
    src = tmp_path / "small"
    src.write_bytes(b"x" * 1024)
    await host.put(src, Path("/home/alice"), user="alice")
    await host.get(Path("/srv/big"), tmp_path, user="alice")

    per_byte = 1 / elevated_transfer._SLOWEST_COPY_BPS
    assert bounds["write"] == pytest.approx(elevated_transfer._METADATA_TIMEOUT_S + 1024 * per_byte)
    assert bounds["copy"] == pytest.approx(elevated_transfer._METADATA_TIMEOUT_S + big * per_byte)
    assert all(b != float("inf") for b in bounds.values()), bounds


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "counted"),
    [
        # A sparse 1 TiB file on a filesystem with 1 MiB free: the copy can
        # write no more than that, so the bound counts no more.
        (f"1024\n{1 << 40}\n", 1 << 20),
        # The free space unread: the size as it is.
        (f"-\n{1 << 20}\n", 1 << 20),
        # Nothing read at all: the metadata bound alone.
        ("", 0),
    ],
)
async def test_a_get_bound_never_counts_more_than_the_staging_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str, counted: int
):
    """Issue #1779: the account's own sparse file does not buy its copy weeks."""
    host = _host()
    box = Box(root_answers={elevated_transfer._SIZES[:20]: (answer, 0)})
    box.install(monkeypatch, host)
    _fetch_all(monkeypatch, host)
    bounds: list[float] = []
    run_elevated = elevated_transfer.run_elevated

    async def recording(h: Any, how: str, command: str, *, timeout: float = 120.0) -> Any:
        if "setsid su" in command and "cp -- " in command:
            bounds.append(timeout)
        return await run_elevated(h, how, command, timeout=timeout)

    monkeypatch.setattr(elevated_transfer, "run_elevated", recording)
    await host.get(Path("/home/alice/sparse"), tmp_path, user="alice")

    expected = elevated_transfer._METADATA_TIMEOUT_S + counted / elevated_transfer._SLOWEST_COPY_BPS
    assert bounds == [pytest.approx(expected)]


@pytest.mark.asyncio
async def test_root_s_get_copy_is_bounded_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A source root reads can sit in another account's directory, which can swap a FIFO in."""
    host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
    box = Box(root_answers={elevated_transfer._SIZES[:20]: ("1048576 2097152", 0)})
    box.install(monkeypatch, host)
    _refused_root_login(monkeypatch, host)
    _fetch_all(monkeypatch, host)
    bounds: list[float] = []
    run_elevated = elevated_transfer.run_elevated

    async def recording(h: Any, how: str, command: str, *, timeout: float = 120.0) -> Any:
        if "cp -- " in command:
            bounds.append(timeout)
        return await run_elevated(h, how, command, timeout=timeout)

    monkeypatch.setattr(elevated_transfer, "run_elevated", recording)
    await host.get(Path("/home/alice/f"), tmp_path, user="root")

    expected = elevated_transfer._bound_for(2097152)
    assert bounds == [pytest.approx(expected)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("output", "kept"),
    [
        ("Password: \n4096\n17", "4096\n17"),
        ("Password:\r\nt f\nf /srv/x", "t f\nf /srv/x"),
        ("4096\nPassword: is a word here", "4096\nPassword: is a word here"),
    ],
)
async def test_su_s_answered_prompt_is_not_read_as_output(
    monkeypatch: pytest.MonkeyPatch, output: str, kept: str
):
    """BusyBox ``su`` prints ``Password:`` to the terminal: a size or a listing must not see it."""
    host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))

    async def run_own(h: Any, cmd: str, *, sudo: bool = False, timeout: Any = None):
        return Results.collect(items=[_ok(cmd, output)])

    monkeypatch.setattr(elevated_transfer, "run_own", run_own)
    ran = await elevated_transfer.run_elevated(host, "su", "ls -lnLd -- /srv/x")
    assert ran.output == kept
    assert ran.status is Status.Success
