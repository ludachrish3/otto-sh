"""The elevated transfer's staging scripts, run by a real ``sh`` (issues #1777, #1780, #1783).

The unit tests in ``test_elevated_transfer.py`` check which commands otto
types; these run the scripts themselves on a local directory, as an
unprivileged user (``chown`` to one's own UID is allowed), so what each
script does to the filesystem is measured rather than read. BusyBox's own
applets are measured on the bed (``tests/integration/busybox_bed``).
"""

import os
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from otto.host import elevated_transfer
from otto.utils import WaitTimeoutError, wait_for

_BUSYBOX_MKDIR = (
    # BusyBox's order: create with 0777 & ~umask, record that mode, and only
    # then apply -m.
    'mkdir() { m=; if [ "$1" = -m ]; then m=$2; shift 2; fi; [ "$1" = -- ] && shift; '
    'command mkdir -- "$1" || return; stat -c "%a" "$1" >> "$LOG"; '
    '[ -z "$m" ] || chmod "$m" "$1"; }; '
)


def _sh(
    script: str, *args: str, env: "dict[str, str] | None" = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", "-c", script, "sh", *args],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **(env or {})},
    )


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


class TestMakeRootDir:
    def test_the_layout_is_root_dir_0711_with_three_private_directories(self, tmp_path: Path):
        root_dir = tmp_path / "otto-xfer-root-x"
        made = _sh(elevated_transfer._MAKE_ROOT_DIR, str(root_dir), str(os.getuid()))
        assert made.returncode == 0, made.stderr
        assert _mode(root_dir) == 0o711
        for part in ("in", "hold", "new"):
            assert _mode(root_dir / part) == 0o700, part

    def test_no_directory_is_ever_open_to_others_under_a_permissive_umask(self, tmp_path: Path):
        """Issue #1777: with umask 000, BusyBox's ``mkdir -m`` left each directory 0777 at first."""
        log = tmp_path / "modes"
        root_dir = tmp_path / "otto-xfer-root-x"
        made = _sh(
            "umask 000; " + _BUSYBOX_MKDIR + elevated_transfer._MAKE_ROOT_DIR,
            str(root_dir),
            str(os.getuid()),
            env={"LOG": str(log)},
        )
        assert made.returncode == 0, made.stderr
        created = [int(m, 8) for m in log.read_text().split()]
        assert len(created) == 4, created
        assert all(m & 0o077 == 0 for m in created), [oct(m) for m in created]

    def test_a_directory_another_account_wrote_into_is_refused_and_not_emptied(
        self, tmp_path: Path
    ):
        """Something planted while the directory was being made: refused, and nothing removed."""
        root_dir = tmp_path / "otto-xfer-root-x"
        planting = (
            'mkdir() { [ "$1" = -- ] && shift; command mkdir -- "$1" || return; '
            '[ "$1" = "$ROOT" ] && : > "$1/in"; return 0; }; '
        )
        made = _sh(
            planting + elevated_transfer._MAKE_ROOT_DIR,
            str(root_dir),
            str(os.getuid()),
            env={"ROOT": str(root_dir)},
        )
        assert made.returncode != 0
        assert "could not be made private" in made.stderr
        assert (root_dir / "in").is_file(), "what was planted was removed"
        assert _mode(root_dir) == 0o700

    def test_a_path_already_there_is_refused_and_left_alone(self, tmp_path: Path):
        root_dir = tmp_path / "otto-xfer-root-x"
        (root_dir / "in").mkdir(parents=True)
        (root_dir / "in" / "keep").write_text("keep")
        made = _sh(elevated_transfer._MAKE_ROOT_DIR, str(root_dir), str(os.getuid()))
        assert made.returncode != 0
        assert (root_dir / "in" / "keep").read_text() == "keep"


class TestTakeOwnFile:
    """Root's rename out of the inbox: a regular file with one link is kept, nothing else."""

    @staticmethod
    def _dirs(tmp_path: Path) -> "tuple[Path, Path]":
        inbox, hold = tmp_path / "in", tmp_path / "hold"
        inbox.mkdir()
        hold.mkdir()
        return inbox, hold

    def _take(self, inbox: Path, hold: Path, name: str) -> subprocess.CompletedProcess:
        return _sh(elevated_transfer._TAKE_OWN_FILE, str(inbox / name), str(hold / name))

    def test_a_regular_file_is_taken(self, tmp_path: Path):
        inbox, hold = self._dirs(tmp_path)
        (inbox / "f").write_text("x")
        taken = self._take(inbox, hold, "f")
        assert taken.returncode == 0, taken.stderr
        assert (hold / "f").read_text() == "x"
        assert not (inbox / "f").exists()

    def test_a_symbolic_link_is_refused_and_unlinked_never_followed(self, tmp_path: Path):
        inbox, hold = self._dirs(tmp_path)
        target = tmp_path / "passwd"
        target.write_text("keep")
        (inbox / "f").symlink_to(target)
        taken = self._take(inbox, hold, "f")
        assert taken.returncode == 3
        assert "not a regular file with one link" in taken.stderr
        assert not (hold / "f").is_symlink()
        assert not (inbox / "f").is_symlink(), "a refused entry was renamed back"
        assert target.read_text() == "keep"

    def test_a_hard_link_is_refused_and_only_the_link_is_removed(self, tmp_path: Path):
        inbox, hold = self._dirs(tmp_path)
        target = tmp_path / "shadow"
        target.write_text("keep")
        os.link(target, inbox / "f")
        taken = self._take(inbox, hold, "f")
        assert taken.returncode == 3
        assert not (hold / "f").exists()
        assert target.read_text() == "keep"

    def test_a_refused_entry_never_lands_in_a_directory_link_put_at_its_name(self, tmp_path: Path):
        """Issue #1783: the old rename-back followed ``in/<name> -> <a directory>`` as root."""
        inbox, hold = self._dirs(tmp_path)
        elsewhere = tmp_path / "profile.d"
        elsewhere.mkdir()
        (inbox / "f").symlink_to(tmp_path / "nothing")
        swap = (
            # After root's rename, and before its check: the inbox's owner puts
            # a link to a directory at the name the old script renamed back to.
            f'mv() {{ command mv "$@" && ln -s {elsewhere} {inbox / "f"}; }}; '
        )
        taken = _sh(swap + elevated_transfer._TAKE_OWN_FILE, str(inbox / "f"), str(hold / "f"))
        assert taken.returncode == 3
        assert list(elsewhere.iterdir()) == [], "root moved the refused entry out of its tree"

    def test_a_directory_is_refused_and_left_for_the_removal_to_name(self, tmp_path: Path):
        inbox, hold = self._dirs(tmp_path)
        (inbox / "d").mkdir()
        taken = self._take(inbox, hold, "d")
        assert taken.returncode == 3
        assert (hold / "d").is_dir()


class TestRemoveRootDir:
    """Root's removal, run here as its owner: the UID check is pointed at this account."""

    @staticmethod
    def _remove(root_dir: Path) -> subprocess.CompletedProcess:
        script = elevated_transfer._REMOVE_ROOT_DIR.replace(
            '[ "$2" = 0 ]', f'[ "$2" = {os.getuid()} ]'
        )
        assert script != elevated_transfer._REMOVE_ROOT_DIR
        return _sh(script, str(root_dir))

    @staticmethod
    def _layout(tmp_path: Path) -> Path:
        root_dir = tmp_path / "otto-xfer-root-x"
        made = _sh(elevated_transfer._MAKE_ROOT_DIR, str(root_dir), str(os.getuid()))
        assert made.returncode == 0, made.stderr
        return root_dir

    def test_a_directory_that_is_not_there_is_nothing_to_do(self, tmp_path: Path):
        assert self._remove(tmp_path / "gone").returncode == 0

    def test_files_and_links_are_unlinked_and_the_directory_removed(self, tmp_path: Path):
        root_dir = self._layout(tmp_path)
        target = tmp_path / "keep"
        target.write_text("keep")
        (root_dir / "in" / ".hidden").write_text("x")
        (root_dir / "hold" / "f").write_text("x")
        (root_dir / "new" / "l").symlink_to(target)
        removed = self._remove(root_dir)
        assert removed.returncode == 0, removed.stderr
        assert not root_dir.exists()
        assert target.read_text() == "keep"

    def test_a_directory_inside_is_named_not_walked(self, tmp_path: Path):
        root_dir = self._layout(tmp_path)
        (root_dir / "in" / "sub").mkdir()
        (root_dir / "in" / "sub" / "k").write_text("x")
        removed = self._remove(root_dir)
        assert removed.returncode == 1
        assert f"left behind: {root_dir}/in/sub" in removed.stderr
        assert (root_dir / "in" / "sub" / "k").exists()

    def test_a_directory_owned_by_another_uid_is_left_and_said_so(self, tmp_path: Path):
        """Issue #1783: the old ``find -user`` check exited 0 silently when it could not tell."""
        root_dir = self._layout(tmp_path)
        removed = _sh(elevated_transfer._REMOVE_ROOT_DIR, str(root_dir))
        if os.getuid() == 0:
            pytest.skip("run as root, this directory IS root's")
        assert removed.returncode == 1
        assert "is not a directory owned by root" in removed.stderr
        assert root_dir.is_dir()

    def test_a_link_to_a_directory_is_not_root_s_directory(self, tmp_path: Path):
        root_dir = self._layout(tmp_path)
        link = tmp_path / "link"
        link.symlink_to(root_dir)
        removed = self._remove(link)
        assert removed.returncode == 1
        assert root_dir.is_dir()


class TestWriteWithMode:
    """The user's write with ``--mode`` (issue #1778), run here by the file's owner."""

    _LOG_MODES = (
        # The target's mode after each chmod and as cat writes: every mode it has.
        'chmod() { command chmod "$@" || return; stat -c %a "$TARGET" >> "$LOG"; }; '
        'cat() { stat -c %a "$TARGET" >> "$LOG"; command cat "$@"; }; '
    )

    def _write(self, tmp_path: Path, target: Path, mode: int) -> subprocess.CompletedProcess:
        """The write put types for *mode*, its interim mode as put derives it."""
        src = tmp_path / "upload"
        src.write_text("secret")
        return _sh(
            self._LOG_MODES + elevated_transfer._WRITE_WITH_MODE,
            str(src),
            str(target),
            f"{elevated_transfer._mode_while_written(mode):o}",
            f"{mode:o}",
            env={"TARGET": str(target), "LOG": str(tmp_path / "log")},
        )

    @staticmethod
    def _modes(tmp_path: Path) -> "list[str]":
        return (tmp_path / "log").read_text().split()

    def test_a_new_file_is_never_more_open_than_its_mode_while_written(self, tmp_path: Path):
        target = tmp_path / "key"
        done = self._write(tmp_path, target, 0o600)
        assert done.returncode == 0, done.stderr
        assert self._modes(tmp_path) == ["600", "600", "600"]
        assert target.read_text() == "secret"
        assert _mode(target) == 0o600

    def test_an_existing_0644_file_is_closed_before_it_is_rewritten(self, tmp_path: Path):
        target = tmp_path / "key"
        target.write_text("old")
        target.chmod(0o644)
        done = self._write(tmp_path, target, 0o600)
        assert done.returncode == 0, done.stderr
        assert self._modes(tmp_path)[0] == "600", "closed before it was opened"
        assert target.read_text() == "secret"

    def test_an_existing_0600_file_is_not_opened_up_before_its_old_bytes_go(self, tmp_path: Path):
        """``--mode 644`` onto a private file: 0644 only once the new bytes are in."""
        target = tmp_path / "conf"
        target.write_text("old secret")
        target.chmod(0o600)
        done = self._write(tmp_path, target, 0o644)
        assert done.returncode == 0, done.stderr
        *before, last = self._modes(tmp_path)
        assert before == ["600", "600", "600"], "opened up before the bytes were replaced"
        assert last == "644"
        assert target.read_text() == "secret"

    def test_a_mode_without_owner_write_still_takes_the_bytes(self, tmp_path: Path):
        target = tmp_path / "ro"
        done = self._write(tmp_path, target, 0o400)
        assert done.returncode == 0, done.stderr
        assert target.read_text() == "secret"
        assert _mode(target) == 0o400

    def test_setuid_survives_the_write(self, tmp_path: Path):
        target = tmp_path / "tool"
        done = self._write(tmp_path, target, 0o4755)
        assert done.returncode == 0, done.stderr
        assert self._modes(tmp_path) == ["700", "700", "4755"]
        assert _mode(target) == 0o4755

    def test_a_file_whose_mode_cannot_be_set_is_refused_untouched(self, tmp_path: Path):
        """Writable but someone else's: chmod fails before it is opened, so nothing is lost."""
        target = tmp_path / "shared"
        target.write_text("old")
        shim = 'chmod() { echo "chmod: Operation not permitted" >&2; return 1; }; '
        src = tmp_path / "upload"
        src.write_text("secret")
        done = _sh(shim + elevated_transfer._WRITE_WITH_MODE, str(src), str(target), "600", "600")
        assert done.returncode != 0
        assert target.read_text() == "old"


def test_sizes_reads_the_staging_space_then_each_size(tmp_path: Path):
    """``_SIZES``: KiB free where the copy lands, then each source's apparent size, or ``-``."""
    sparse = tmp_path / "sparse"
    with sparse.open("wb") as f:
        f.truncate(1 << 40)
    done = _sh(elevated_transfer._SIZES, str(tmp_path), str(sparse), str(tmp_path / "absent"))
    assert done.returncode == 0, done.stderr
    free, size, absent = done.stdout.split()
    assert free.isdigit(), done.stdout
    assert (size, absent) == (str(1 << 40), "-")


@pytest.mark.parametrize(
    ("script", "modes"),
    [(elevated_transfer._WRITE_ONTO, ()), (elevated_transfer._WRITE_WITH_MODE, ("600", "600"))],
)
def test_a_fifo_at_the_destination_is_refused_before_it_is_opened(
    script: str, modes: "tuple[str, ...]", tmp_path: Path
):
    """Issue #1779: opening a FIFO for writing blocks until a reader comes, which may be never."""
    src = tmp_path / "upload"
    src.write_text("x")
    fifo = tmp_path / "dest"
    os.mkfifo(fifo)
    done = subprocess.run(
        ["sh", "-c", script, "sh", str(src), str(fifo), *modes],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert done.returncode == 3
    assert "is not a regular file" in done.stderr


class TestCopyRegular:
    """A ``get --user <account>`` copy is never readable by others, not even before its chmod.

    Issue #1780: the bed test stats the copy after the step's own ``chmod
    600``, so only running the step without that ``chmod`` shows the mode
    ``cp`` itself gave it.
    """

    _TRAILING_CHMOD = 'exec chmod 600 -- "$2"'

    def test_the_copy_is_0600_from_the_moment_cp_makes_it(self, tmp_path: Path):
        script = elevated_transfer._COPY_REGULAR
        assert script.count(self._TRAILING_CHMOD) == 1
        src = tmp_path / "src"
        src.write_text("x")
        src.chmod(0o644)
        dst = tmp_path / "copy"
        done = _sh("umask 000; " + script.replace(self._TRAILING_CHMOD, ":"), str(src), str(dst))
        assert done.returncode == 0, done.stderr
        assert stat.S_IMODE(dst.stat().st_mode) == 0o600

    def test_the_whole_step_leaves_it_0600(self, tmp_path: Path):
        src = tmp_path / "src"
        src.write_text("x")
        src.chmod(0o644)
        dst = tmp_path / "copy"
        done = _sh("umask 000; " + elevated_transfer._COPY_REGULAR, str(src), str(dst))
        assert done.returncode == 0, done.stderr
        assert stat.S_IMODE(dst.stat().st_mode) == 0o600
        assert dst.read_text() == "x"


_FAKE_SU = """#!/bin/sh
[ "$1 $2 $4" = "-s /bin/sh -c" ] || exit 99
exec /bin/sh -c "$5"
"""
"""``su -s /bin/sh USER -c CMD`` run by the current account: the wrapper is what is tested."""

_FAKE_SETSID_SU = """#!/bin/sh
[ "$1 $2 $4" = "-s /bin/sh -c" ] || exit 99
setsid /bin/sh -c "$5" &
wait $!
"""
"""Like util-linux and shadow ``su``: the shell runs in a child that leads its own session."""


def _gone(pid: int) -> bool:
    """Whether *pid* has ended: no such process, or a zombie no init has reaped yet."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return True
    return state == "Z"


def _on_a_pty(script: str, *args: str, path: str, on_start=None) -> "tuple[int, str]":
    """Run ``sh -c script`` as the session leader of a fresh pty, as otto's login shell is."""
    import pty
    import select

    pid, master = pty.fork()
    if pid == 0:  # pragma: no cover - the child execs
        os.environ["PATH"] = path
        os.execvp("sh", ["sh", "-c", script, "sh", *args])  # noqa: S606 — the sh under test
    out = b""
    if on_start is not None:
        on_start(pid)
    while True:
        ready, _, _ = select.select([master], [], [], 30)
        if not ready:
            os.kill(pid, signal.SIGKILL)
            break
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    os.close(master)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), out.decode(errors="replace")


class TestDetachedAs:
    """``run_as``'s wrapper (issue #1776): the other account's step gets no terminal."""

    @staticmethod
    def _path(tmp_path: Path, su_script: str = _FAKE_SU) -> str:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        su = bin_dir / "su"
        su.write_text(su_script)
        su.chmod(0o755)
        return f"{bin_dir}:{os.environ['PATH']}"

    def test_the_step_has_no_terminal_and_its_status_and_output_come_back(self, tmp_path: Path):
        probe = (
            "cut -d' ' -f7 /proc/$$/stat; "
            "for fd in 0 1 2; do [ -t $fd ] && echo tty$fd; done; "
            "[ \"$(cut -d' ' -f6 /proc/$$/stat)\" = $$ ] || echo not-session-leader; "
            "exit 7"
        )
        code, out = _on_a_pty(
            "[ -t 1 ] || exit 98; " + elevated_transfer._DETACHED_AS,
            "alice",
            probe,
            "60",
            path=self._path(tmp_path),
        )
        lines = out.split()
        assert code == 7, out
        assert lines == ["0"], f"the step saw a terminal: {out!r}"

    @pytest.mark.parametrize(
        "su_script", [_FAKE_SU, _FAKE_SETSID_SU], ids=["in-place", "setsid-child"]
    )
    def test_an_interrupt_kills_the_steps_whole_process_group(self, tmp_path: Path, su_script: str):
        pids = tmp_path / "pids"
        step = f"sleep 300 & echo $! > {pids}; wait"

        def interrupt(pid: int) -> None:
            wait_for(
                lambda: pids.exists() and bool(pids.read_text().strip()),
                5,
                interval=0.05,
                on_timeout="the step never started",
            )
            os.kill(pid, signal.SIGINT)

        code, out = _on_a_pty(
            elevated_transfer._DETACHED_AS,
            "alice",
            step,
            "60",
            path=self._path(tmp_path, su_script),
            on_start=interrupt,
        )
        assert code == 130, out
        sleeper = int(pids.read_text())

        try:
            wait_for(
                lambda: _gone(sleeper),
                2.5,
                interval=0.05,
                on_timeout="the step's child outlived the interrupt",
            )
        except WaitTimeoutError:
            os.kill(sleeper, signal.SIGKILL)
            raise

    @pytest.mark.parametrize(
        "su_script", [_FAKE_SU, _FAKE_SETSID_SU], ids=["in-place", "setsid-child"]
    )
    def test_the_watchdog_kills_a_step_nothing_interrupts(self, tmp_path: Path, su_script: str):
        """No ^C reaches root's shell (a shell between it and su, a dropped link): $3 ends it."""
        pids = tmp_path / "pids"
        done = subprocess.run(
            [
                "sh",
                "-c",
                elevated_transfer._DETACHED_AS,
                "sh",
                "alice",
                f"sleep 300 & echo $! > {pids}; wait",
                "1",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env={**os.environ, "PATH": self._path(tmp_path, su_script)},
        )
        assert done.returncode == 137, done  # 128 + SIGKILL: the watchdog killed it
        sleeper = int(pids.read_text())

        try:
            wait_for(
                lambda: _gone(sleeper),
                2.5,
                interval=0.05,
                on_timeout="the step outlived its watchdog",
            )
        except WaitTimeoutError:
            os.kill(sleeper, signal.SIGKILL)
            raise

    def test_a_step_that_ends_leaves_no_watchdog_behind(self, tmp_path: Path):
        done = subprocess.run(
            ["sh", "-c", elevated_transfer._DETACHED_AS, "sh", "alice", "echo hi", "7781"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env={**os.environ, "PATH": self._path(tmp_path)},
        )
        assert (done.returncode, done.stdout) == (0, "hi\n"), done

        def argv(cmdline: Path) -> "list[bytes]":
            try:
                return cmdline.read_bytes().split(b"\0")
            except OSError:  # gone since the glob
                return []

        def sleepers() -> "list[str]":
            return [
                c.parent.name
                for c in Path("/proc").glob("[0-9]*/cmdline")
                if argv(c)[-2:] == [b"7781", b""]
            ]

        wait_for(
            lambda: not sleepers(),
            2.5,
            interval=0.05,
            on_timeout=lambda: f"the watchdog's sleep outlived the step: {sleepers()}",
        )

    def test_no_setsid_is_refused_with_a_reason(self, tmp_path: Path):
        empty = tmp_path / "nothing"
        empty.mkdir()
        done = subprocess.run(
            ["/bin/sh", "-c", elevated_transfer._DETACHED_AS, "sh", "alice", "true", "0"],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "PATH": str(empty)},
        )
        assert done.returncode == 127
        assert "setsid is not installed" in done.stderr


pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="runs the scripts in a Linux sh (GNU stat in the shadows)"
)
