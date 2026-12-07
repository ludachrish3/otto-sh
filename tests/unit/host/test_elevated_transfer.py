"""``put``/``get --user`` that elevate rather than authenticate (issue #1634).

``--user root``, or a user with no direct cred, rides the login's connection
and reaches the user through ONE simple root command at a time, inside a
directory only root can write. These tests drive :class:`~otto.host.unix_host.UnixHost` with its two
command entries (``run_own`` for root work, ``exec_own`` for the login's own
commands) and the stage probe replaced by scripted fakes, and its shared
transfer backend replaced, so every command otto would type is visible.
"""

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
            tmp, *stage = paths
            found = {tmp: PathOwnership(kind="directory", uid=0, mode=self.tmp_mode)}
            if stage:
                assert create == stage[0]
                self.login_runs.append(f"mkdir -m 0700 {stage[0]}")
                found[stage[0]] = PathOwnership(kind="directory", uid=1000, mode=0o700)
            return OwnershipProbe(uid=self.probe_uid, paths=found, unreadable=[])

        monkeypatch.setattr(elevated_transfer, "run_own", run_own)
        monkeypatch.setattr(elevated_transfer, "exec_own", exec_own)
        monkeypatch.setattr("otto.host.docker_host.probe_ownership", probe_ownership)

    def roots(self) -> list[str]:
        """The root commands, the usability probes left out."""
        return [c for c, _, _ in self.root_runs if c not in ("true", "sudo -n true </dev/null")]

    def root_dir(self) -> str:
        """The directory root made for this call (``mkdir -m``, never ``-p``)."""
        [made] = [c for c in self.roots() if c.startswith("mkdir -m 0")]
        root_dir = made.split()[-1]
        assert root_dir.startswith("/tmp/otto-xfer-root-")
        return root_dir


def _mv(src: str, dst: str) -> str:
    """The root move otto types: onto *dst*, never into a directory already there."""
    return f"sh -c {shlex.quote(elevated_transfer._MOVE_ONTO)} sh {src} {dst}"


def _take(src: str, dst: str) -> str:
    """Root's rename out of the login's stage, keeping a regular file with one link only."""
    return f"sh -c {shlex.quote(elevated_transfer._TAKE_OWN_FILE)} sh {src} {dst}"


def _cp(src: str, dst: str) -> str:
    """The root copy otto types: a regular file only."""
    return f"sh -c {shlex.quote(elevated_transfer._COPY_REGULAR)} sh {src} {dst}"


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
    def test_root_elevates_even_with_a_direct_root_cred(self):
        """The issue's case: a root cred must not become an SSH login as root."""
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

    def test_refuses_an_unknown_mechanism(self):
        with (
            pytest.raises(ValueError, match=r"no elevation mechanism 'doas'"),
            elevating_with(_host(), "doas"),
        ):
            pass


# ---------------------------------------------------------------------------
# put
# ---------------------------------------------------------------------------


class TestElevatedPut:
    @pytest.mark.asyncio
    async def test_issue_1634_root_put_never_authenticates_as_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A root cred no longer opens an SSH connection as root: the login uploads, root moves."""
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)
        asked = _staged_put(monkeypatch, host)

        async def no_ssh_as(**_kw: Any) -> Any:
            raise AssertionError("put --user root authenticated as root")

        monkeypatch.setattr(host._connections, "ssh_as", no_ssh_as)
        src = _src(tmp_path)

        result = await host.put(src, Path("/usr/local"), user="root")

        assert result.status is Status.Success, result.msg
        assert result.value[src].value == Path("/usr/local/f.txt")
        assert host._user_transfers == {}
        [(files, stage)] = asked
        assert files == [src]
        assert str(stage).startswith(f"/tmp/otto-xfer-{LOGIN}-")
        rd = box.root_dir()
        assert box.roots() == [
            f"mkdir -m 0700 -- {rd}",
            _take(f"{stage}/f.txt", f"{rd}/f.txt"),
            f"chown -h 0:0 -- {rd}/f.txt",
            _mv(f"{rd}/f.txt", "/usr/local/f.txt"),
            f"rm -rf -- {rd}",
        ], "taken into root's own directory, owned there, then moved: nothing else is chowned"
        assert all(m == "sudo" for c, s, m in box.root_runs if s)
        assert box.login_runs[-1] == f"rm -rf {stage}"

    @pytest.mark.asyncio
    async def test_mode_is_set_after_the_chown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """chown clears setuid, so the mode is set after it; both on the staged copies."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        a, b = _src(tmp_path, "a"), _src(tmp_path, "b")

        result = await host.put([a, b], Path("/opt/bin"), user="alice", mode="4755")

        assert result.status is Status.Success, result.msg
        rd = box.root_dir()
        assert box.roots()[3:-1] == [
            f"chown -h 1001:1001 -- {rd}/a {rd}/b",
            f"chmod 4755 -- {rd}/a {rd}/b",
            _mv(f"{rd}/a", "/opt/bin/a"),
            _mv(f"{rd}/b", "/opt/bin/b"),
        ]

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
        box = Box()
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        a, b = _src(tmp_path, "a"), _src(tmp_path, "b")

        async def run_own(h: Any, cmd: str, *, sudo: bool = False, timeout: Any = None):
            box.root_runs.append((cmd, sudo, None))
            if "exec mv" in cmd and cmd.endswith("/a"):
                return Results.collect(items=[_ok(cmd, "mv: cannot move: No such file", 1)])
            return Results.collect(items=[_ok(cmd)])

        monkeypatch.setattr(elevated_transfer, "run_own", run_own)
        result = await host.put([a, b], Path("/nope"), user="root")

        assert result.value[a].status is Status.Error
        assert "moving it into /nope as root failed: mv: cannot move" in result.value[a].msg
        assert result.value[b].status is Status.Success
        assert any(c.endswith(" /nope/b") for c in box.roots())

    @pytest.mark.asyncio
    async def test_a_failed_chown_moves_nothing_and_skips_the_mode(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box(root_answers={"chown": ("chown: invalid group", 1)})
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        src = _src(tmp_path)

        result = await host.put(src, Path("/opt"), user="root", mode=0o755)

        assert result.status is Status.Error
        msg = result.value[src].msg
        assert "chown to 'root' (0:0) failed, so it was not moved into /opt" in msg
        assert not any(c.startswith("chmod") or "exec mv" in c for c in box.roots())

    @pytest.mark.asyncio
    async def test_a_failed_upload_keeps_its_verdict_and_the_stage_is_removed(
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
        assert box.roots() == [f"mkdir -m 0700 -- {rd}", f"rm -rf -- {rd}"]
        assert box.login_runs[-1].startswith("rm -rf /tmp/otto-xfer-")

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

    @pytest.mark.asyncio
    async def test_uploads_as_another_account_are_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The stage is the login's: a backend uploading as someone else could not write it."""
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
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        with active_context(dry_run=True):
            result = await host.put(_src(tmp_path), Path("rel"), user="root")
        assert result.status is Status.NotRun
        assert box.root_runs == []
        assert box.login_runs == []

    @pytest.mark.asyncio
    async def test_recursive_put_builds_the_skeleton_as_root_for_the_user(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        # The tree's root is already there (and keeps its owner); its sub is new.
        box = Box(root_answers={"sh -c 'for p": ("y\nn\n", 0)})
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        tree = tmp_path / "tree"
        (tree / "sub").mkdir(parents=True)
        (tree / "a").write_text("a")
        (tree / "sub" / "b").write_text("b")

        result = await host.put(tree, Path("app"), user="alice", recursive=True)

        assert result.status is Status.Success, result.msg
        roots = box.roots()
        assert roots[0].startswith("sh -c 'for p in")
        assert roots[0].endswith(" sh /home/alice/app/tree /home/alice/app/tree/sub")
        assert roots[1:3] == [
            "mkdir -p -- /home/alice/app/tree /home/alice/app/tree/sub",
            "chown -h 1001:1001 -- /home/alice/app/tree/sub",
        ], "only the directory otto created changes owner"
        assert any("exec mv" in c and c.endswith(" /home/alice/app/tree/sub/b") for c in roots)

    @pytest.mark.asyncio
    async def test_a_symlink_in_the_tree_is_refused_before_root_builds_through_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """bob's ``~bob/tree -> /etc`` must not make root chown /etc or build under it."""
        host = _host()
        box = Box(root_answers={"sh -c 'for p": ("l\n", 0)})
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a").write_text("a")

        result = await host.put(tree, Path("/home/alice"), user="alice", recursive=True)

        assert result.status is Status.Error
        assert "is a symbolic link" in result.value[tree].msg
        assert not any(c.startswith(("mkdir", "chown")) for c in box.roots())

    @pytest.mark.asyncio
    async def test_inside_as_user_is_refused_naming_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The stage would be the switched user's, which the login's upload cannot write."""
        host = _host()
        box = Box()
        box.install(monkeypatch, host)
        # An enclosing as_user("bob"): the session's commands run as bob.
        monkeypatch.setattr(UnixHost, "_acting_user", lambda _self, user: user or "bob")
        with pytest.raises(StagingRefusedError, match=r"as_user\(\)"):
            await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert box.login_runs == []

    @pytest.mark.asyncio
    async def test_a_refused_stage_is_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The probe made the stage before /tmp was judged: it does not stay behind."""
        host = _host()
        box = Box(tmp_mode=0o777)
        box.install(monkeypatch, host)
        with pytest.raises(StagingRefusedError):
            await host.put(_src(tmp_path), Path("/opt"), user="root")
        assert box.login_runs[-1].startswith("rm -rf /tmp/otto-xfer-")

    @pytest.mark.asyncio
    async def test_a_link_swapped_into_the_stage_is_refused_before_root_touches_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The stage is the login's: root keeps only a regular file with one link from it."""
        host = _host()
        box = Box(root_answers={"find": ("/tmp/s/f.txt is not a regular file with one link", 3)})
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)
        src = _src(tmp_path)

        result = await host.put(src, Path("/opt"), user="root", mode=0o644)

        assert result.status is Status.Error
        assert "root did not take it from the staging directory" in result.value[src].msg
        assert not any(c.startswith(("chown", "chmod")) or "exec mv" in c for c in box.roots())
        assert box.roots()[-1] == f"rm -rf -- {box.root_dir()}"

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

    @pytest.mark.asyncio
    async def test_sudo_without_a_password_never_waits_on_a_prompt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Measured usable by ``sudo -n``: every root command is ``sudo -n`` too."""
        host = _host(Cred(login=LOGIN))
        box = Box()
        box.install(monkeypatch, host)
        _staged_put(monkeypatch, host)

        result = await host.put(_src(tmp_path), Path("/opt"), user="root")

        assert result.status is Status.Success, result.msg
        assert box.roots()
        assert all(c.startswith("sudo -n ") and c.endswith(" </dev/null") for c in box.roots())
        assert not any(sudo for _, sudo, _ in box.root_runs)


# ---------------------------------------------------------------------------
# get
# ---------------------------------------------------------------------------


class TestElevatedGet:
    @pytest.mark.asyncio
    async def test_root_get_copies_as_root_and_fetches_as_the_login(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host(Cred(login=LOGIN, password="v"), Cred(login="root", password="r"))
        box = Box()
        box.install(monkeypatch, host)
        fetched: list[list[Path]] = []

        async def get_files(*, src_files, dest_dir, show_progress, concurrent=True):
            fetched.append(list(src_files))
            return Result(
                status=Status.Success,
                value={
                    f: Result(status=Status.Success, value=dest_dir / f.name) for f in src_files
                },
            )

        monkeypatch.setattr(host._file_transfer, "get_files", get_files)
        shadow, rel = Path("/etc/shadow"), Path(".bashrc")

        result = await host.get([shadow, rel], tmp_path, user="root")

        assert result.status is Status.Success, result.msg
        assert set(result.value) == {shadow, rel}, "keyed by the sources as passed"
        assert result.value[rel].value == tmp_path / ".bashrc"
        [staged] = fetched
        rd = box.root_dir()
        assert staged == [Path(rd) / "shadow", Path(rd) / ".bashrc"]
        assert box.roots() == [
            f"mkdir -m 0711 -- {rd}",
            _cp("/etc/shadow", f"{rd}/shadow"),
            _cp("/root/.bashrc", f"{rd}/.bashrc"),
            f"chown -h 1000 -- {rd}/shadow {rd}/.bashrc",
            f"chmod 600 -- {rd}/shadow {rd}/.bashrc",
            f"rm -rf -- {rd}",
        ], "the copy keeps the source's mode, so the login (by UID) is given read of it"
        assert not any(c.startswith(("rm", "mkdir")) for c in box.login_runs), (
            "the login fetches from root's directory: it stages nothing of its own"
        )

    @pytest.mark.asyncio
    async def test_a_failed_copy_is_that_files_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box(root_answers={"sh /nope ": ("/nope is not a regular file", 3)})
        box.install(monkeypatch, host)

        async def get_files(*, src_files, dest_dir, show_progress, concurrent=True):
            return Result(
                status=Status.Success,
                value={
                    f: Result(status=Status.Success, value=dest_dir / f.name) for f in src_files
                },
            )

        monkeypatch.setattr(host._file_transfer, "get_files", get_files)
        result = await host.get([Path("/nope"), Path("/etc/shadow")], tmp_path, user="root")

        assert (
            "copying it as root failed: /nope is not a regular file"
            in result.value[Path("/nope")].msg
        )
        assert result.value[Path("/etc/shadow")].status is Status.Success

    @pytest.mark.asyncio
    async def test_two_sources_with_one_name_are_refused_not_overwritten(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        host = _host()
        box = Box()
        box.install(monkeypatch, host)

        async def get_files(*, src_files, dest_dir, show_progress, concurrent=True):
            return Result(
                status=Status.Success,
                value={
                    f: Result(status=Status.Success, value=dest_dir / f.name) for f in src_files
                },
            )

        monkeypatch.setattr(host._file_transfer, "get_files", get_files)
        a, b = Path("/a/log"), Path("/b/log")
        result = await host.get([a, b], tmp_path, user="root")

        assert result.value[a].status is Status.Success
        assert "has the same name as /a/log" in result.value[b].msg
        assert [c for c in box.roots() if "exec cp" in c] == [
            _cp("/a/log", f"{box.root_dir()}/log")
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
        box = Box(
            root_answers={
                "sh -c": ("t d\nd /root/cfg/sub\nf /root/cfg/sub/k\nn 2\n", 0),
            }
        )
        box.install(monkeypatch, host)

        async def no_login_walk(_path: Any) -> Any:
            raise AssertionError("the tree was listed as the login")

        monkeypatch.setattr(host, "_walk_remote", no_login_walk)

        async def get_files(*, src_files, dest_dir, show_progress, concurrent=True):
            return Result(
                status=Status.Success,
                value={
                    f: Result(status=Status.Success, value=dest_dir / f.name) for f in src_files
                },
            )

        monkeypatch.setattr(host._file_transfer, "get_files", get_files)
        result = await host.get(Path("cfg"), tmp_path, user="root", recursive=True)

        assert result.status is Status.Success, result.msg
        assert set(result.value) == {Path("cfg")}
        assert result.value[Path("cfg")].value[Path("sub/k")].status is Status.Success
        assert box.roots()[0].startswith("sh -c ")
        assert any(" sh /root/cfg/sub/k " in c for c in box.roots()[1:])


class TestCapabilities:
    def test_put_and_get_user_are_chown(self):
        from otto.host.capability_grid import UserSupport

        assert UnixHost.capabilities.put_user is UserSupport.chown
        assert UnixHost.capabilities.get_user is UserSupport.chown
