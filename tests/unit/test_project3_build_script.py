"""``tests/project3/product/build.sh``: it names the otto whose shipped files it consumes."""

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from tests._fixtures.gitrepo import git_env
from tests._fixtures.paths import CHECKOUT_ROOT

BUILD_SH = CHECKOUT_ROOT / "tests" / "project3" / "product" / "build.sh"


def test_build_refuses_without_an_otto_rather_than_falling_back_to_path(tmp_path: Path):
    """An unset OTTO stops the script before any build step, naming the variable."""
    env = git_env(tmp_path)
    done = subprocess.run(
        ["bash", str(BUILD_SH), str(tmp_path / "build")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0
    assert "OTTO" in done.stderr
    assert "west build" not in done.stdout


def _build(tmp_path: Path, **env: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        ["bash", str(BUILD_SH), str(tmp_path / "build")],
        env={**git_env(tmp_path), **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_refusal_does_not_suggest_path_resolution(tmp_path: Path):
    """The hint names the otto beside the interpreter, never whichever `otto` PATH finds."""
    done = _build(tmp_path)
    assert "command -v otto" not in done.stderr
    assert ".venv/bin/otto" in done.stderr


def test_an_otto_that_is_not_executable_is_refused_by_name(tmp_path: Path):
    done = _build(tmp_path, OTTO=str(tmp_path / "no-such-otto"))
    assert done.returncode != 0
    assert "no-such-otto" in done.stderr
    assert "not executable" in done.stderr


def test_an_otto_with_no_python_beside_it_is_refused_by_name(tmp_path: Path):
    """The starter is located through the otto's own interpreter; a bare symlink has none."""
    bare = tmp_path / "bin" / "otto"
    bare.parent.mkdir()
    bare.symlink_to("/bin/true")
    done = _build(tmp_path, OTTO=str(bare))
    assert done.returncode == 1
    assert "no python beside" in done.stderr
    assert str(bare) in done.stderr


def _fake_otto(tmp_path: Path) -> str:
    """An otto with an interpreter beside it: all the script checks before it needs the SDK."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name in ("otto", "python"):
        (bin_dir / name).write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / name).chmod(0o755)
    return str(bin_dir / "otto")


class Scratch(NamedTuple):
    """A checkout of build.sh and what it reads, whose guest table names an install root that is
    an empty directory of the test's own: no SDK, workspace or venv is in it, whatever a machine's
    own `/home/...` holds."""

    script: Path
    root: Path


def _scratch(tmp_path: Path, edit: "Callable[[dict], None] | None" = None) -> Scratch:
    """Make the scratch checkout; *edit* may change its table first."""
    checkout = tmp_path / "checkout"
    for relative in (
        "tests/project3/product/build.sh",
        "scripts/bed/zephyr_guests.py",
        "scripts/bed/hosts.py",
        "scripts/bed/zephyr_guests.json",
    ):
        (checkout / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(CHECKOUT_ROOT / relative, checkout / relative)
    subprocess.run(["git", "init", "-q", str(checkout)], check=True, env=git_env(tmp_path))
    root = tmp_path / "install-root"
    root.mkdir()
    path = checkout / "scripts/bed/zephyr_guests.json"
    table = json.loads(path.read_text())
    table["install_root"] = str(root)
    if edit is not None:
        edit(table)
    path.write_text(json.dumps(table))
    return Scratch(checkout / "tests/project3/product/build.sh", root)


def _run(
    tmp_path: Path, scratch: Scratch, zver: str, **env: str
) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        ["bash", str(scratch.script), str(tmp_path / "build"), zver],
        env={**git_env(tmp_path), "OTTO": _fake_otto(tmp_path), **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _sdk_it_looks_in(tmp_path: Path, scratch: Scratch, zver: str, **env: str) -> str:
    """Run the script up to the first thing that needs the SDK and return the SDK directory it
    names there: the install root is empty, so it stops there and says where it looked."""
    done = _run(tmp_path, scratch, zver, **env)
    assert done.returncode == 1, done.stderr
    assert "arm-zephyr-eabi-objcopy not found under " in done.stderr, done.stderr
    return done.stderr.split(" under ")[1].split()[0]


@pytest.mark.parametrize("zver", ["v2_7", "v3_7", "v4_4"])
def test_each_versions_sdk_is_the_one_the_guest_table_names(tmp_path: Path, zver):
    table = json.loads((CHECKOUT_ROOT / "scripts" / "bed" / "zephyr_guests.json").read_text())
    sdk = table["versions"][zver]["sdk"]
    scratch = _scratch(tmp_path)
    # a board is given, so that 2.7 (no ARM guest) gets as far as the SDK
    found = _sdk_it_looks_in(tmp_path, scratch, zver, BOARD="mps2_an385")
    assert found == f"{scratch.root}/zephyr-sdk-{sdk}"


def test_a_release_moved_in_the_table_is_the_sdk_this_script_uses(tmp_path: Path):
    """The script restates no version map: it reads the table in the checkout it is part of."""
    scratch = _scratch(tmp_path, lambda table: table["versions"]["v3_7"].update(sdk="1.0.1"))
    found = _sdk_it_looks_in(tmp_path, scratch, "v3_7")
    assert found == f"{scratch.root}/zephyr-sdk-1.0.1"


def test_with_home_elsewhere_the_script_looks_under_the_tables_install_root(tmp_path: Path):
    """The user's home is not where the workspaces, venvs and SDKs are: the table's install root
    is, as the lab file's toolchains name it, so a user other than the bed's finds the same ones."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    scratch = _scratch(tmp_path)
    found = _sdk_it_looks_in(tmp_path, scratch, "v3_7", HOME=str(elsewhere))
    assert found == f"{scratch.root}/zephyr-sdk-0.16.8"
    assert str(elsewhere) not in found


def test_the_script_spells_no_home_of_its_own_for_what_the_table_places():
    """Every default location is the install root's; the existing overrides are the way to move
    one, and `$HOME` is read nowhere in the code."""
    code = [line for line in BUILD_SH.read_text().splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if "$HOME" in line or "~/" in line], code


def test_a_version_the_table_does_not_know_is_refused_naming_it(tmp_path: Path):
    done = subprocess.run(
        ["bash", str(BUILD_SH), str(tmp_path / "build"), "v9_9"],
        env={**git_env(tmp_path), "OTTO": _fake_otto(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert "v9_9" in done.stderr


def test_an_sdk_named_in_the_environment_still_wins(tmp_path: Path):
    scratch = _scratch(tmp_path)
    found = _sdk_it_looks_in(tmp_path, scratch, "v3_7", ZSDK="9.9.9")
    assert found == f"{scratch.root}/zephyr-sdk-9.9.9"


def _starter_configured(build_dir: Path, starter: str) -> bool:
    """Run build.sh's own ``starter_configured`` function (cut out of the script) on a dir."""
    text = BUILD_SH.read_text()
    function = text[
        text.index("starter_configured() {") : text.index(
            "\n}\n", text.index("starter_configured() {")
        )
        + 3
    ]
    done = subprocess.run(
        ["bash", "-c", f'{function}\nstarter_configured "$1" "$2"', "_", str(build_dir), starter],
        capture_output=True,
        check=False,
    )
    return done.returncode == 0


@pytest.mark.parametrize("cache_type", ["UNINITIALIZED", "PATH", "STRING"])
def test_a_dir_configured_for_this_starter_is_not_reconfigured(tmp_path: Path, cache_type: str):
    (tmp_path / "CMakeCache.txt").write_text(
        f"A:STRING=1\nCOV_STARTER_DIR:{cache_type}=/otto/starter\n"
    )
    assert _starter_configured(tmp_path, "/otto/starter")


def test_a_dir_configured_for_another_starter_or_none_is_configured(tmp_path: Path):
    assert not _starter_configured(tmp_path, "/otto/starter")  # no CMakeCache.txt yet
    (tmp_path / "CMakeCache.txt").write_text("COV_STARTER_DIR:UNINITIALIZED=/other/starter\n")
    assert not _starter_configured(tmp_path, "/otto/starter")
    (tmp_path / "CMakeCache.txt").write_text("COV_STARTER_DIR:UNINITIALIZED=/otto/starter2\n")
    assert not _starter_configured(tmp_path, "/otto/starter")
    (tmp_path / "CMakeCache.txt").write_text("OTHER_COV_STARTER_DIR:PATH=/otto/starter\n")
    assert not _starter_configured(tmp_path, "/otto/starter")


def test_a_version_with_no_arm_guest_is_refused_for_want_of_a_board_unless_one_is_given(
    tmp_path: Path,
):
    """2.7 predates LLEXT and has no ARM guest, so the table has no board to name for it."""
    scratch = _scratch(tmp_path)
    refused = _run(tmp_path, scratch, "v2_7")
    assert refused.returncode == 1
    assert "v2_7" in refused.stderr
    assert "BOARD" in refused.stderr
    assert " under " not in refused.stderr, "refused before it looked for the SDK"
    found = _sdk_it_looks_in(tmp_path, scratch, "v2_7", BOARD="mps2_an385")
    assert found.startswith(str(scratch.root)), "with a board given the script goes on to the SDK"


def test_the_arm_board_is_the_one_the_guest_table_names_not_a_second_case(tmp_path: Path):
    """The board of the base image the extension loads into is the table's row, so the script
    asks the reader: a table whose v3_7 ARM guests disagree is refused, which a case on the version
    inside the script could never notice."""

    def other_board(table: dict) -> None:
        next(g for g in table["guests"] if g["unit"] == "no_fs_arm")["board"] = "other_board"

    scratch = _scratch(tmp_path, other_board)
    done = _run(tmp_path, scratch, "v3_7")
    assert done.returncode == 1
    assert "other_board" in done.stderr
    assert "mps2_an385" in done.stderr
    assert " under " not in done.stderr


def test_the_script_spells_no_board_of_its_own():
    code = [
        line
        for line in BUILD_SH.read_text().splitlines()
        if not line.lstrip().startswith("#") and "mps2" in line
    ]
    assert code == [], code
