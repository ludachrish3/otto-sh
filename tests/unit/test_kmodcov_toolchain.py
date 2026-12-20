"""Each guest tree's toolchain and gcov reader, and the ordered guest-tree inventory.

The toolchain comes from the guest build recipe and its build column's pinned
compiler; the inventory's projections follow the pin file. The shell side of the
provisioning script is held to both here, with neither docker nor the network.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests._fixtures.kmodcov_guests import (
    AWAITING_RELEASE,
    guest_ids,
    load_guest_recipe,
)
from tests._fixtures.kmodcov_guests import tree_id as tree_of
from tests._fixtures.kmodcov_published_all import (  # noqa: F401 -- fixtures
    published_all,
    published_five,
)
from tests._fixtures.kmodcov_toolchain import (
    default_build_trees,
    guest_toolchain,
    provisionable_trees,
    supported_trees,
    tree_inventory,
)
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

SCRIPT = CHECKOUT_ROOT / "scripts" / "provision_kmodcov_kernels.sh"
GOLDEN_WRAPPER = CHECKOUT_ROOT / "tests" / "_fixtures" / "goldens" / "gcov-4.7-wrapper.golden"

EXPECTED = {
    "kg2616-64": ("2.6.16-x86_64", "2.6.32", "4.7.3", "gcov-4.7"),
    "kg2632-64": ("2.6.32-guest", "2.6.32", "4.7.3", "gcov-4.7"),
    "kg313-64": ("3.13-x86_64", "3.13-amd64", "4.8.4", "gcov-4.8"),
    "kg44-64-gcov": ("4.4-x86_64-gcov", "4.4-amd64", "5.4.0", "gcov-5"),
    "kg54-64": ("5.4-x86_64", "5.4-amd64", "9.4.0", "gcov-9"),
    "kg515-32-gcov": ("5.15-i386-gcov", "5.15-amd64", "11.4.0", "gcov-11"),
    "kg617-64": ("6.17-x86_64", "6.17-amd64", "15.2.0", "gcov-15"),
    "kg617-64-gcov": ("6.17-x86_64-gcov", "6.17-amd64", "15.2.0", "gcov-15"),
    "kg2632-64-plain": ("2.6.32-x86_64-plain", "2.6.32", "4.7.3", "gcov-4.7"),
    "kg515-32-plain": ("5.15-i386-plain", "5.15-amd64", "11.4.0", "gcov-11"),
    "kg617-64-plain": ("6.17-x86_64-plain", "6.17-amd64", "15.2.0", "gcov-15"),
}
MODULE_COLUMN = {
    "kg617-64": "6.17-amd64-gnu",
    "kg617-64-gcov": "6.17-amd64-gnu",
    "kg617-64-plain": "6.17-amd64-gnu",
}
"""The guests whose modules build in another column than the one their kernel built in."""

FIVE = ["2.6.16-x86_64", "2.6.16-i386", "2.6.25-x86_64", "2.6.25-i386", "2.6.32-guest"]
TWELVE = [
    "3.13-x86_64",
    "3.13-x86_64-gcov",
    "4.4-x86_64",
    "4.4-x86_64-gcov",
    "5.4-x86_64",
    "5.4-x86_64-gcov",
    "5.15-x86_64",
    "5.15-x86_64-gcov",
    "5.15-i386",
    "5.15-i386-gcov",
    "6.17-x86_64",
    "6.17-x86_64-gcov",
]
PLAIN_FIVE = [
    "2.6.16-x86_64-plain",
    "2.6.16-i386-plain",
    "2.6.25-x86_64-plain",
    "2.6.25-i386-plain",
    "2.6.32-x86_64-plain",
]
NEWER = [
    *PLAIN_FIVE,
    *(t for i in range(0, len(TWELVE), 2) for t in (*TWELVE[i : i + 2], f"{TWELVE[i]}-plain")),
]
"""Every guest tree after today's ids, in recipe order: each base, its gcov, its plain."""
PLAIN = [t for t in NEWER if t.endswith("-plain")]
TODAYS_ORDER = [
    "2.6.16-x86_64",
    "2.6.16-i386",
    "2.6.25-x86_64",
    "2.6.25-i386",
    "2.6.32",
    "2.6.32-guest",
    "3.13",
    "4.4",
    "5.4",
    "5.15",
    "6.17",
]


@pytest.mark.parametrize("gid", list(EXPECTED))
def test_each_guest_toolchain_comes_from_the_recipe_and_its_column(gid):
    tree_id, column, gcc_version, gcov_tool = EXPECTED[gid]
    tc = guest_toolchain(gid)
    assert (tc.guest, tc.tree_id, tc.column, tc.gcc_version, tc.gcov_tool) == (
        gid,
        tree_id,
        column,
        gcc_version,
        gcov_tool,
    )
    assert tc.module_column == MODULE_COLUMN.get(gid, column)
    assert tc.image == f"otto-kmodcov-kernel:{tc.module_column}"
    assert tc.wrapper == f"{gcov_tool}-wrapper"


def test_only_the_6_17_guests_build_their_modules_in_another_column():
    recipe = load_guest_recipe()
    toolchains = [guest_toolchain(g, recipe) for g in guest_ids(recipe)]
    moved = {tc.guest: tc.module_column for tc in toolchains if tc.module_column != tc.column}
    assert moved == MODULE_COLUMN
    for gid in MODULE_COLUMN:
        tc = guest_toolchain(gid, recipe)
        assert (tc.column, tc.gcc_version) == ("6.17-amd64", "15.2.0")
        assert tc.wrapper == "gcov-15-wrapper"


def test_the_2_6_columns_are_todays():
    tc = guest_toolchain("kg2625-32")
    assert (tc.image, tc.cc, tc.hostcc, tc.isa) == (
        "otto-kmodcov-kernel:2.6.32",
        "gcc-4.7 -m32",
        "gcc-4.7",
        "i386",
    )


def test_the_inventory_is_todays_order_then_the_new_trees():
    assert tree_inventory() == [*TODAYS_ORDER, *NEWER]
    assert len(PLAIN) == 11


@pytest.mark.usefixtures("published_five")
def test_projections_with_five_published():
    assert provisionable_trees() == default_build_trees() == FIVE
    assert len(supported_trees()) == 28
    assert supported_trees() == [*FIVE, *NEWER]


@pytest.mark.usefixtures("published_all")
def test_projections_with_all_published():
    assert provisionable_trees() == [*FIVE, *NEWER]
    # The newer guests' trees are built by their cells, never as compile-only columns.
    assert default_build_trees() == FIVE


def test_projections_as_pinned_leave_out_exactly_the_trees_awaiting_release():
    provisionable = provisionable_trees()
    assert provisionable == [t for t in supported_trees() if t in provisionable]
    awaiting = {tree_of(g) for g in AWAITING_RELEASE}
    assert {t for t in supported_trees() if t not in provisionable} == awaiting
    assert default_build_trees() == FIVE


# ---- the shell side -------------------------------------------------------------


def _sourced(program: str, *args: str, env: "dict[str, str] | None" = None):
    return subprocess.run(
        ["bash", "-c", f'source "$1"; shift; {program}', "bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **(env or {})},
        check=False,
    )


def test_the_shell_guest_rows_name_each_tree_s_column_and_gcov():
    recipe = load_guest_recipe()
    for gid in guest_ids(recipe):
        tc = guest_toolchain(gid, recipe)
        row = _sourced('for n in 2 3 4 5; do guest_field "$1" "$n"; done', tc.tree_id)
        assert row.returncode == 0, (gid, row.stderr)
        assert row.stdout.split() == [gid, tc.isa, tc.module_column, tc.gcov_tool], gid


def test_list_rows_show_each_supported_tree_s_column_image():
    done = subprocess.run(
        ["/bin/bash", str(SCRIPT), "--list"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    rows = {line.split()[0]: line.split() for line in done.stdout.splitlines() if line.strip()}
    assert list(rows) == tree_inventory()
    recipe = load_guest_recipe()
    by_tree = {
        guest_toolchain(g, recipe).tree_id: guest_toolchain(g, recipe) for g in guest_ids(recipe)
    }
    for tree_id in supported_trees():
        tc = by_tree[tree_id]
        assert rows[tree_id][1] == tc.image, rows[tree_id]
        assert rows[tree_id][2] == tc.cc.split()[0], rows[tree_id]


def test_a_no_argument_run_resolves_the_published_trees_and_the_columns():
    python3 = shutil.which("python3", path=os.defpath)
    assert python3, f"no python3 on {os.defpath}"
    done = subprocess.run(
        ["/bin/bash", str(SCRIPT)],
        env={"PATH": os.defpath, "PROVISION_DRY_IDS": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [*TODAYS_ORDER, *TWELVE]


def test_the_gcov_wrapper_of_a_column_runs_its_gcov_in_its_image(tmp_path: Path):
    done = _sourced(
        'write_gcov_wrapper "$1" "$2"',
        "5.4-amd64",
        "gcov-9",
        env={"OTTO_KMODCOV_KERNELS_DIR": str(tmp_path)},
    )
    assert done.returncode == 0, done.stderr
    wrapper = tmp_path / "gcov-9-wrapper"
    assert os.access(wrapper, os.X_OK)
    exec_line = [line for line in wrapper.read_text().splitlines() if line.startswith("exec ")]
    assert len(exec_line) == 1
    assert exec_line[0].endswith('otto-kmodcov-kernel:5.4-amd64 gcov-9 "$@"'), exec_line


def test_the_gcov_4_7_wrapper_is_byte_for_byte_today_s(tmp_path: Path):
    """Sourced, the script's $0 is ``bash``: the one place the golden names its writer."""
    done = _sourced(
        "write_gcov_wrapper 2.6.32 gcov-4.7", env={"OTTO_KMODCOV_KERNELS_DIR": str(tmp_path)}
    )
    assert done.returncode == 0, done.stderr
    golden = GOLDEN_WRAPPER.read_text().replace("@SCRIPT@", "bash")
    assert (tmp_path / "gcov-4.7-wrapper").read_text() == golden


def test_a_mixed_request_sets_up_each_column_once(tmp_path: Path):
    """Two trees on two columns: each column's image is built, and its wrapper written, once."""
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    for tool in ("docker", "curl"):
        (stub_bin / tool).write_text("#!/bin/sh\nexit 0\n")
        (stub_bin / tool).chmod(0o755)
    log = tmp_path / "images.log"
    kernels = tmp_path / "kernels"
    program = (
        f'build_image() {{ echo "$1" >> "{log}"; }}; '
        "fetch() { :; }; provision_clang() { :; }; provision_guest() { :; }; "
        'main "$@"'
    )
    done = _sourced(
        program,
        "2.6.16-x86_64",
        "5.4-x86_64",
        env={
            "PATH": f"{stub_bin}:/usr/bin:/bin",
            "OTTO_KMODCOV_KERNELS_DIR": str(kernels),
            "OTTO_KMODCOV_BINFMT_CHECK": str(SCRIPT),
        },
    )
    assert done.returncode == 0, done.stderr
    assert log.read_text().splitlines() == ["2.6.32", "5.4-amd64"]
    assert (kernels / "gcov-4.7-wrapper").is_file()
    assert (kernels / "gcov-9-wrapper").is_file()
    assert done.stdout.count("gcov-4.7-wrapper: written") == 1
    assert done.stdout.count("gcov-9-wrapper: written") == 1


def test_a_6_17_request_sets_up_the_gnu_column_only(tmp_path: Path):
    """The 6.17 trees build modules in 6.17-amd64-gnu: its image and wrapper, never 6.17-amd64."""
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    for tool in ("docker", "curl"):
        (stub_bin / tool).write_text("#!/bin/sh\nexit 0\n")
        (stub_bin / tool).chmod(0o755)
    log = tmp_path / "images.log"
    fetched = tmp_path / "fetch.log"
    kernels = tmp_path / "kernels"
    program = (
        f'build_image() {{ echo "$1" >> "{log}"; }}; '
        f'fetch() {{ echo "$1 $2 $3" >> "{fetched}"; }}; '
        "provision_clang() { :; }; provision_guest() { :; }; "
        'main "$@"'
    )
    done = _sourced(
        program,
        "6.17-x86_64",
        "6.17-x86_64-gcov",
        env={
            "PATH": f"{stub_bin}:/usr/bin:/bin",
            "OTTO_KMODCOV_KERNELS_DIR": str(kernels),
            "OTTO_KMODCOV_BINFMT_CHECK": str(SCRIPT),
        },
    )
    assert done.returncode == 0, done.stderr
    assert log.read_text().splitlines() == ["6.17-amd64-gnu"]
    # The shared 6.17-amd64.debs pins, each staged once, into the gnu column's own _downloads;
    # nothing is staged for 6.17-amd64 as a column of its own.
    debs = (SCRIPT.parent / "kmodcov_guests" / "toolchains" / "6.17-amd64.debs").read_text()
    pins = [line for line in debs.splitlines() if line and not line.startswith("#")]
    downloads = kernels / "6.17-amd64-gnu" / "_downloads"
    assert fetched.read_text().splitlines() == [f"{downloads} {pin}" for pin in pins]
    assert not (kernels / "6.17-amd64").exists()
    wrapper = (kernels / "gcov-15-wrapper").read_text()
    assert 'otto-kmodcov-kernel:6.17-amd64-gnu gcov-15 "$@"' in wrapper
    assert "otto-kmodcov-kernel:6.17-amd64 " not in wrapper
    assert done.stdout.count("gcov-15-wrapper: written") == 1
