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


pytestmark = pytest.mark.skipif(os.name != "posix", reason="runs the scripts in a POSIX sh")
