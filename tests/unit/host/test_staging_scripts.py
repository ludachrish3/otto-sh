"""The elevated transfer's staging scripts, run by a real ``sh`` (issues #1777, #1780, #1783).

The unit tests in ``test_elevated_transfer.py`` check which commands otto
types; these run the scripts themselves on a local directory, as an
unprivileged user (``chown`` to one's own UID is allowed), so what each
script does to the filesystem is measured rather than read. BusyBox's own
applets are measured on the bed (``tests/integration/busybox_bed``).
"""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from otto.host import elevated_transfer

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


pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="runs the scripts in a Linux sh (GNU stat in the shadows)"
)
