"""Each guest tree's toolchain and gcov reader, and the ordered guest-tree inventory.

The toolchain comes from the guest build recipe and its build column's pinned
compiler; the inventory's projections follow the pin file. The shell side of the
provisioning script is held to both here, with neither docker nor the network.
"""

import contextlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests._fixtures.kmodcov_guests import (
    AWAITING_RELEASE,
    guest_ids,
    load_guest_recipe,
)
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
from tests.e2e.cov._project5_build import GREP_SHIM_FILES, grep_shim_dir, grep_shim_mounts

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


def test_projections_as_pinned_cover_every_supported_tree():
    provisionable = provisionable_trees()
    assert provisionable == supported_trees()
    assert not AWAITING_RELEASE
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
    assert done.stdout.split() == [*TODAYS_ORDER, *NEWER]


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
    assert exec_line[0].startswith("exec docker run --rm --pull never ")
    assert exec_line[0].endswith('otto-kmodcov-kernel:5.4-amd64 gcov-9 "$@"'), exec_line


def test_the_gcov_4_7_wrapper_is_byte_for_byte_today_s(tmp_path: Path):
    """Sourced, the script's $0 is ``bash``: the one place the golden names its writer."""
    done = _sourced(
        "write_gcov_wrapper 2.6.32 gcov-4.7", env={"OTTO_KMODCOV_KERNELS_DIR": str(tmp_path)}
    )
    assert done.returncode == 0, done.stderr
    golden = GOLDEN_WRAPPER.read_text().replace("@SCRIPT@", "bash").replace("@ROOT@", str(tmp_path))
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


# ---- the grep shim ----------------------------------------------------------------
#
# A stub docker (python3, on PATH) logs each argv as one JSON line and plays the containers
# install_grep_shim starts: the probe (`sh -c 'grep --version >/dev/null'`, exit
# STUB_PROBE_RC, 139 being qemu-user's SIGSEGV through the shell; STUB_PROBE_HANG=1 sleeps
# past the bound), the copy out of the 5.4-amd64 image (writes each named file under the
# /out mount) and the check with the mounts (exit 1 when STUB_CHECK_FAIL=1). `image inspect`
# fails as docker does for the images in STUB_MISSING, and for every image when the daemon
# is down (STUB_DAEMON_DOWN=1).

_STUB_DOCKER = """#!/usr/bin/python3
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a") as fh:
    fh.write(json.dumps(args) + "\\n")
if args[:2] == ["image", "inspect"]:
    if os.environ.get("STUB_DAEMON_DOWN") == "1":
        sys.exit("Cannot connect to the Docker daemon at unix:///var/run/docker.sock.")
    if args[2] in os.environ.get("STUB_MISSING", "").split():
        sys.exit("Error response from daemon: No such image: " + args[2])
    sys.exit(0)
if args[0] != "run":
    sys.exit(0)
if args[-1] == "grep --version >/dev/null":
    if os.environ.get("STUB_PROBE_HANG") == "1":
        time.sleep(30)
    sys.exit(int(os.environ.get("STUB_PROBE_RC", "0")))
if "__ksymtab" in args[-1]:
    sys.exit(1 if os.environ.get("STUB_CHECK_FAIL") == "1" else 0)
out = [a.split(":")[0] for a in args if a.endswith(":/out")]
if out:
    for f in args[args.index("sh", args.index("-c") + 2) + 1 :]:
        os.makedirs(out[0] + os.path.dirname(f), exist_ok=True)
        with open(out[0] + f, "w") as fh:
            fh.write("x")
        os.chmod(out[0] + f, 0o755)
sys.exit(0)
"""


def _stub(tmp_path: Path, **extra: str) -> "tuple[dict[str, str], Path]":
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir(exist_ok=True)
    (stub_bin / "docker").write_text(_STUB_DOCKER)
    (stub_bin / "docker").chmod(0o755)
    # The dev VM, whatever runs the test: there an amd64 column needs the emulator.
    (stub_bin / "uname").write_text("#!/bin/sh\necho aarch64\n")
    (stub_bin / "uname").chmod(0o755)
    log = tmp_path / "docker.log"
    env = {
        "PATH": f"{stub_bin}:/usr/bin:/bin",
        "OTTO_KMODCOV_KERNELS_DIR": str(tmp_path / "kernels"),
        "OTTO_KMODCOV_BINFMT_CHECK": str(SCRIPT),
        "STUB_LOG": str(log),
        **extra,
    }
    return env, log


def _calls(log: Path) -> "list[list[str]]":
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


MARK = "made by scripts/provision_kmodcov_kernels.sh as {}\n"


def _make_generation(shim: Path, name: str, *, skip: str = "", empty: str = "") -> Path:
    """A generation beside *shim*, as provisioning makes one: the files and the ownership mark."""
    made = shim.with_name(name)
    for path in GREP_SHIM_FILES:
        if path == skip:
            continue
        file = made / path.lstrip("/")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"" if path == empty else b"x")
        file.chmod(0o755)
    (made / ".generation").write_text(MARK.format(name))
    return made


def _make_shim(kernels: Path, column: str, *, skip: str = "", empty: str = "") -> Path:
    """An installed shim: the link, to a generation of its own."""
    shim = kernels / column / "grep-shim"
    made = _make_generation(shim, "grep-shim.made", skip=skip, empty=empty)
    if not shim.is_symlink():
        shim.symlink_to(made.name)
    return shim


def _shim_files(shim: Path) -> "list[str]":
    """The files in *shim*, but not the script's own records there."""
    files = (p.relative_to(shim).as_posix() for p in shim.rglob("*") if p.is_file())
    return sorted(f"/{f}" for f in files if f not in (".generation", "previous"))


def _staging(shim: Path) -> "list[str]":
    """What a run left beside *shim*, other than its generation and the one before that."""
    kept: "set[str]" = set()
    if shim.is_symlink():
        kept.add(shim.readlink().name)
        if (shim / "previous").is_file():
            kept.add((shim / "previous").read_text().strip())
    return sorted(p.name for p in shim.parent.glob("grep-shim.*") if p.name not in kept)


def _break(shim: Path, how: str) -> None:
    """Damage a complete shim in a way that leaves something at the damaged path."""
    grep, lib = (Path(f"{shim}{path}") for path in GREP_SHIM_FILES)
    if how == "grep not executable":
        grep.chmod(0o644)
        return
    file = grep if how.startswith("grep") else lib
    file.unlink()
    if how.endswith("a directory"):
        file.mkdir()
    elif how.endswith("a dangling link"):
        file.symlink_to("nowhere")
    else:
        copy = shim / "copy"
        copy.write_bytes(b"x")
        copy.chmod(0o755)
        file.symlink_to(copy)


DAMAGE = [
    "grep not executable",
    "grep a directory",
    "library a directory",
    "library a dangling link",
    "library a link to the same bytes",
]


def _install(tmp_path: Path, column: str, **extra: str):
    env, log = _stub(tmp_path, **extra)
    return _sourced('install_grep_shim "$1"', column, env=env), log


def test_the_shell_and_python_name_the_same_shim_files():
    done = _sourced("echo $GREP_SHIM_FILES")
    assert done.returncode == 0, done.stderr
    assert tuple(done.stdout.split()) == GREP_SHIM_FILES


def test_the_shell_and_python_mount_a_complete_shim_alike(tmp_path: Path):
    kernels = tmp_path / "kernels"
    shim = _make_shim(kernels, "5.15-amd64")
    (shim / "stray").write_text("x")  # never mounted: only the named files are
    env = {"OTTO_KMODCOV_KERNELS_DIR": str(kernels)}
    done = _sourced('grep_shim_mounts "$(grep_shim_dir "$1")"', "5.15-amd64", env=env)
    assert done.returncode == 0, done.stderr
    assert grep_shim_dir(kernels, "otto-kmodcov-kernel:5.15-amd64") == shim
    assert done.stdout.splitlines() == grep_shim_mounts(shim)
    assert grep_shim_mounts(shim) == [
        "-v", f"{shim}{GREP_SHIM_FILES[0]}:{GREP_SHIM_FILES[0]}:ro",
        "-v", f"{shim}{GREP_SHIM_FILES[1]}:{GREP_SHIM_FILES[1]}:ro",
    ]  # fmt: skip


def test_an_absent_shim_mounts_nothing(tmp_path: Path):
    kernels = tmp_path / "kernels"
    env = {"OTTO_KMODCOV_KERNELS_DIR": str(kernels)}
    none = _sourced('grep_shim_mounts "$(grep_shim_dir "$1")"', "5.4-amd64", env=env)
    assert (none.returncode, none.stdout) == (0, "")
    assert grep_shim_mounts(kernels / "5.4-amd64" / "grep-shim") == []
    assert grep_shim_dir(kernels, "arm64v8/ubuntu:22.04") is None


@pytest.mark.parametrize(
    "broken",
    [{"skip": GREP_SHIM_FILES[1]}, {"empty": GREP_SHIM_FILES[1]}, {"skip": GREP_SHIM_FILES[0]}],
)
def test_an_incomplete_shim_is_refused_naming_the_remedy_never_mounted_in_part(
    tmp_path: Path, broken
):
    kernels = tmp_path / "kernels"
    shim = _make_shim(kernels, "5.15-amd64", **broken)
    env = {"OTTO_KMODCOV_KERNELS_DIR": str(kernels)}
    done = _sourced('grep_shim_mounts "$(grep_shim_dir "$1")"', "5.15-amd64", env=env)
    assert done.returncode != 0
    assert done.stdout == ""
    assert "--grep-shims 5.15-amd64" in done.stderr
    with pytest.raises(RuntimeError, match=r"--grep-shims 5\.15-amd64"):
        grep_shim_mounts(shim)
    # The script's own containers stop there too.
    args = _sourced(
        'a=(); grep_shim_args "$(grep_shim_dir "$1")" a; echo ran', "5.15-amd64", env=env
    )
    assert args.returncode != 0
    assert "ran" not in args.stdout


@pytest.mark.parametrize("how", DAMAGE)
def test_a_shim_file_of_the_wrong_kind_is_an_incomplete_shim(tmp_path: Path, how: str):
    kernels = tmp_path / "kernels"
    shim = _make_shim(kernels, "5.15-amd64")
    _break(shim, how)
    env = {"OTTO_KMODCOV_KERNELS_DIR": str(kernels)}
    done = _sourced('grep_shim_mounts "$(grep_shim_dir "$1")"', "5.15-amd64", env=env)
    assert (done.returncode, done.stdout) == (1, "")
    assert "incomplete grep shim" in done.stderr
    assert "--grep-shims 5.15-amd64" in done.stderr
    with pytest.raises(RuntimeError, match=r"incomplete grep shim.*--grep-shims 5\.15-amd64"):
        grep_shim_mounts(shim)


@pytest.mark.parametrize("how", DAMAGE)
def test_the_remedy_repairs_what_the_launchers_refuse(tmp_path: Path, how: str):
    """The same bytes are not enough to keep a shim: the launchers must accept it too."""
    shim = _make_shim(tmp_path / "kernels", "5.15-amd64")
    _break(shim, how)
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert done.returncode == 0, done.stderr
    assert f"{shim}: installed" in done.stdout
    assert len(grep_shim_mounts(shim)) == 4
    assert _staging(shim) == []


def test_a_plain_directory_is_no_shim_to_the_launchers_either(tmp_path: Path):
    kernels = tmp_path / "kernels"
    shim = _make_shim(kernels, "5.15-amd64")
    made = shim.resolve()
    shim.unlink()
    made.rename(shim)
    env = {"OTTO_KMODCOV_KERNELS_DIR": str(kernels)}
    done = _sourced('grep_shim_mounts "$(grep_shim_dir "$1")"', "5.15-amd64", env=env)
    assert (done.returncode, done.stdout) == (1, "")
    said = f"{shim}: not a grep shim (it is not a link); remove it by hand, then run"
    assert said in done.stderr
    assert "--grep-shims 5.15-amd64" in done.stderr
    with pytest.raises(RuntimeError, match=re.escape(said)):
        grep_shim_mounts(shim)


def test_a_column_whose_grep_runs_gets_no_shim_and_loses_a_stale_one(tmp_path: Path):
    _make_shim(tmp_path / "kernels", "5.15-amd64")
    done, log = _install(tmp_path, "5.15-amd64")
    assert done.returncode == 0, done.stderr
    shim = tmp_path / "kernels" / "5.15-amd64" / "grep-shim"
    assert not shim.exists()
    assert _staging(shim) == []
    runs = [c for c in _calls(log) if c[0] == "run"]
    assert len(runs) == 1
    assert runs[0][-4:] == [
        "otto-kmodcov-kernel:5.15-amd64", "sh", "-c", "grep --version >/dev/null"
    ]  # fmt: skip


def test_a_column_whose_grep_crashes_gets_5_4_s_grep_mounted_over_it(tmp_path: Path):
    shim = tmp_path / "kernels" / "6.17-amd64-gnu" / "grep-shim"
    for _ in range(2):  # idempotent: a second run leaves the same shim
        done, log = _install(tmp_path, "6.17-amd64-gnu", STUB_PROBE_RC="139")
        assert done.returncode == 0, done.stderr
        assert _shim_files(shim) == sorted(GREP_SHIM_FILES)
        assert _staging(shim) == []
    copy = [c for c in _calls(log) if any(a.endswith(":/out") for a in c)]
    assert "otto-kmodcov-kernel:5.4-amd64" in copy[-1]
    check = _calls(log)[-1]  # checked with the copied files before they are put in place
    (mount,) = [a for a in check if a.endswith(":/usr/bin/grep:ro")]
    assert mount.startswith(f"{shim}.")
    assert "otto-kmodcov-kernel:6.17-amd64-gnu" in check


@pytest.mark.parametrize(
    ("extra", "said"),
    [
        ({"STUB_PROBE_RC": "125"}, "docker exit 125"),
        ({"STUB_PROBE_RC": "127"}, "docker exit 127"),
        ({"STUB_PROBE_RC": "1"}, "docker exit 1"),
        *(
            ({"STUB_PROBE_RC": str(rc)}, f"docker exit {rc}")
            for rc in (129, 130, 131, 132, 133, 134, 135, 136, 138, 140, 143)
        ),
        ({"STUB_PROBE_RC": "124"}, "did not finish"),
        ({"STUB_PROBE_RC": "137"}, "did not finish"),
        ({"STUB_MISSING": "otto-kmodcov-kernel:5.15-amd64"}, "not present"),
        ({"STUB_DAEMON_DOWN": "1"}, "Cannot connect to the Docker daemon"),
        ({"OTTO_KMODCOV_BINFMT_CHECK": "/nonexistent"}, "qemu-user-static"),
    ],
)
def test_a_probe_that_is_not_a_grep_crash_is_refused_and_changes_nothing(
    tmp_path: Path, extra, said
):
    shim = _make_shim(tmp_path / "kernels", "5.15-amd64")
    done, log = _install(tmp_path, "5.15-amd64", **extra)
    assert done.returncode != 0
    assert said in done.stderr
    assert _shim_files(shim) == sorted(GREP_SHIM_FILES)  # the existing shim stays
    assert not any(any(a.endswith(":/out") for a in c) for c in _calls(log))


def test_a_probe_that_times_out_is_refused_and_its_container_removed(tmp_path: Path):
    env, log = _stub(tmp_path, STUB_PROBE_HANG="1")
    done = _sourced('GREP_PROBE_SECONDS=1; install_grep_shim "$1"', "5.15-amd64", env=env)
    assert done.returncode != 0
    assert "did not finish" in done.stderr
    assert not (tmp_path / "kernels" / "5.15-amd64" / "grep-shim").exists()
    probe = next(c for c in _calls(log) if c[0] == "run")
    name = probe[probe.index("--name") + 1]
    assert ["rm", "-f", name] in _calls(log)


def test_a_failed_check_installs_nothing_and_drops_the_part(tmp_path: Path):
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139", STUB_CHECK_FAIL="1")
    assert done.returncode != 0
    assert "nothing installed" in done.stderr
    shim = tmp_path / "kernels" / "5.15-amd64" / "grep-shim"
    assert not shim.exists()
    assert _staging(shim) == []


def test_the_shim_source_column_itself_crashing_is_refused(tmp_path: Path):
    done, _ = _install(tmp_path, "5.4-amd64", STUB_PROBE_RC="139")
    assert done.returncode != 0
    assert "grep shim's own source" in done.stderr
    assert not (tmp_path / "kernels" / "5.4-amd64" / "grep-shim").exists()


def test_grep_shims_entry_point_does_the_shim_alone(tmp_path: Path):
    env, log = _stub(tmp_path, STUB_PROBE_RC="139")
    done = subprocess.run(
        ["/bin/bash", str(SCRIPT), "--grep-shims", "5.15-amd64"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert _shim_files(tmp_path / "kernels" / "5.15-amd64" / "grep-shim") == sorted(GREP_SHIM_FILES)
    # Only the shim's containers: no image build, no tree, no download.
    assert all(c[0] == "run" or c[1] == "inspect" for c in _calls(log))


def _all_shims(tmp_path: Path, **extra: str):
    env, log = _stub(tmp_path, **extra)
    return _sourced("grep_shims", env=env), log


def test_grep_shims_with_no_column_skips_only_the_absent_images(tmp_path: Path):
    done, log = _all_shims(tmp_path, STUB_MISSING="otto-kmodcov-kernel:4.4-amd64")
    assert done.returncode == 0, done.stderr
    probed = {c[-4] for c in _calls(log) if c[0] == "run"}
    assert "otto-kmodcov-kernel:5.15-amd64" in probed
    assert "otto-kmodcov-kernel:4.4-amd64" not in probed


def test_grep_shims_with_no_column_fails_when_docker_is_unreachable(tmp_path: Path):
    """Every image then looks absent: skipping them all would report success for nothing."""
    done, log = _all_shims(tmp_path, STUB_DAEMON_DOWN="1")
    assert done.returncode != 0
    assert "Cannot connect to the Docker daemon" in done.stderr
    assert not any(c[0] == "run" for c in _calls(log))


def test_an_unreachable_docker_never_starts_building_the_shim_s_source_image(tmp_path: Path):
    env, _ = _stub(tmp_path)
    program = (
        'image_present() { [ "$1" != otto-kmodcov-kernel:5.4-amd64 ] || exit 7; }; '
        "ensure_column_image() { echo BUILT; }; "
        'install_grep_shim "$1"'
    )
    done = _sourced(program, "5.15-amd64", env={**env, "STUB_PROBE_RC": "139"})
    assert done.returncode == 7
    assert "BUILT" not in done.stdout


def test_grep_shims_after_another_argument_is_a_usage_error(tmp_path: Path):
    env, _ = _stub(tmp_path)
    done = subprocess.run(
        ["/bin/bash", str(SCRIPT), "5.15-x86_64", "--grep-shims"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 2
    assert "--grep-shims must come first" in done.stderr


def test_the_gcov_wrapper_mounts_its_column_s_grep_shim_only_when_complete(tmp_path: Path):
    env, log = _stub(tmp_path)
    done = _sourced('write_gcov_wrapper "$1" "$2"', "5.15-amd64", "gcov-11", env=env)
    assert done.returncode == 0, done.stderr
    wrapper = tmp_path / "kernels" / "gcov-11-wrapper"
    work = tmp_path / "work"
    work.mkdir()

    def wrapped() -> "subprocess.CompletedProcess[str]":
        return subprocess.run(
            [str(wrapper), "--version"],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert wrapped().returncode == 0
    assert not any("grep-shim" in a for a in _calls(log)[-1])
    shim = _make_shim(tmp_path / "kernels", "5.15-amd64", empty=GREP_SHIM_FILES[1])
    before = len(_calls(log))
    broken = wrapped()
    assert broken.returncode != 0
    assert "--grep-shims 5.15-amd64" in broken.stderr
    assert len(_calls(log)) == before  # docker never ran
    _make_shim(tmp_path / "kernels", "5.15-amd64")
    assert wrapped().returncode == 0
    argv = _calls(log)[-1]
    for path in GREP_SHIM_FILES:
        assert f"{shim}{path}:{path}:ro" in argv
    assert argv[-2:] == ["gcov-11", "--version"]


def test_no_run_can_name_or_remove_another_run_s_container(tmp_path: Path):
    """Two provisioners of one column share the daemon: each names, and removes, only its own."""
    names: "list[set[str]]" = []
    for _ in range(2):
        env, log = _stub(tmp_path, STUB_PROBE_RC="139")
        log.unlink(missing_ok=True)
        done = _sourced('install_grep_shim "$1"', "5.15-amd64", env=env)
        assert done.returncode == 0, done.stderr
        runs = [c for c in _calls(log) if c[0] == "run"]
        assert len(runs) == 3  # the probe, the copy and the check
        names.append({c[c.index("--name") + 1] for c in runs})
        assert len(names[-1]) == 3
        assert not any(c[0] == "rm" for c in _calls(log))
    assert names[0].isdisjoint(names[1])


def _stats(shim: Path) -> "list[tuple[int, int]]":
    return [(shim.stat().st_ino, shim.stat().st_mtime_ns)] + [
        (Path(f"{shim}{p}").stat().st_ino, Path(f"{shim}{p}").stat().st_mtime_ns)
        for p in GREP_SHIM_FILES
    ]


def test_a_rerun_with_the_same_bytes_leaves_the_shim_untouched(tmp_path: Path):
    shim = tmp_path / "kernels" / "5.15-amd64" / "grep-shim"
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert done.returncode == 0, done.stderr
    before = _stats(shim)
    again, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert again.returncode == 0, again.stderr
    assert f"{shim}: unchanged" in again.stdout
    assert _stats(shim) == before
    assert _staging(shim) == []


def test_a_rerun_replaces_a_shim_whose_bytes_differ(tmp_path: Path):
    shim = _make_shim(tmp_path / "kernels", "5.15-amd64")
    Path(f"{shim}{GREP_SHIM_FILES[0]}").write_text("old")
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert done.returncode == 0, done.stderr
    assert f"{shim}: installed" in done.stdout
    assert Path(f"{shim}{GREP_SHIM_FILES[0]}").read_text() == "x"


def _wrapped(tmp_path: Path, tool: str, before: str = "", after: str = ""):
    """Install 5.15's shim with *tool* on PATH running *before*, the real tool, then *after*."""
    env, _ = _stub(tmp_path, STUB_PROBE_RC="139")
    stub = tmp_path / "bin" / tool
    stub.write_text(f'#!/bin/bash\n{before}\n/usr/bin/{tool} "$@"; rc=$?\n{after}\nexit $rc\n')
    stub.chmod(0o755)
    return _sourced('install_grep_shim "$1"', "5.15-amd64", env=env)


def _linked_shim(tmp_path: Path, grep: str = "old") -> Path:
    """An installed shim (a link to its generation) whose grep holds *grep*."""
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert done.returncode == 0, done.stderr
    shim = tmp_path / "kernels" / "5.15-amd64" / "grep-shim"
    assert shim.is_symlink()
    Path(f"{shim}{GREP_SHIM_FILES[0]}").write_text(grep)
    return shim


def _grep_of(shim: Path, *, linked: bool = True) -> str:
    """The grep of *shim*, or of a generation itself (*linked* False), which must be complete."""
    if linked:
        assert len(grep_shim_mounts(shim)) == 4  # as the launchers judge it
    else:
        assert _shim_files(shim) == sorted(GREP_SHIM_FILES)
    return Path(f"{shim}{GREP_SHIM_FILES[0]}").read_text()


_PUBLISH_LOOP = """
shim=$(grep_shim_dir 5.15-amd64)
for i in $(seq 1 60); do
  read -r _
  begin_generation "$shim"
  for f in $GREP_SHIM_FILES; do
    mkdir -p "$SHIM_STAGE${f%/*}"; echo "$i" > "$SHIM_STAGE$f"; chmod 755 "$SHIM_STAGE$f"
  done
  publish_grep_shim "$shim"
done
"""


PUBLISH_WAIT_S = 30
"""A publish takes milliseconds: this long without one is a stuck publisher, not a slow one."""


def test_a_reader_never_finds_the_shim_absent_or_in_part(tmp_path: Path):
    """The launchers' own check, repeated through sixty publishes.

    The next publish is let go once the last one is seen, and only between two reads, so no
    read spans two of them: that is the limit the script states. Every publish still runs
    beside the reads.
    """
    kernels = tmp_path / "kernels"
    shim = _make_shim(kernels, "5.15-amd64")
    publisher = subprocess.Popen(
        ["bash", "-c", f'source "$1"; {_PUBLISH_LOOP}', "bash", str(SCRIPT)],
        env={"PATH": "/usr/bin:/bin", "OTTO_KMODCOV_KERNELS_DIR": str(kernels)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert publisher.stdin is not None

    def target() -> str:
        return shim.readlink().name if shim.is_symlink() else "not a link"

    seen: "set[str]" = set()
    reads, bad = 0, []
    progress = time.monotonic()
    while publisher.poll() is None:
        reads += 1
        before = target()
        if before not in seen:
            seen.add(before)
            progress = time.monotonic()
            if len(seen) <= 60:
                # One that has died says why on stderr, read below.
                with contextlib.suppress(BrokenPipeError):
                    publisher.stdin.write("\n")
                    publisher.stdin.flush()
        elif time.monotonic() - progress > PUBLISH_WAIT_S:
            publisher.kill()
            out, err = publisher.communicate()
            pytest.fail(
                f"the publisher made no progress for {PUBLISH_WAIT_S} s after {len(seen)} "
                f"states:\n{out}{err}"
            )
        try:
            what = "" if grep_shim_mounts(shim) else "absent"
        except (RuntimeError, OSError) as exc:
            what = repr(exc)
        if what:
            # The same target twice: that generation is incomplete. Two: it was replaced meanwhile.
            bad.append(f"{what}; link target before: {before}, after: {target()}")
    _, stderr = publisher.communicate()
    assert publisher.returncode == 0, stderr
    assert not bad, f"{len(bad)} of {reads} reads found no complete shim, the first: {bad[0]}"
    assert len(seen) >= 60  # the first shim and each generation; the last may end the loop unseen
    assert _grep_of(shim) == "60\n"
    assert _staging(shim) == []


def test_the_shim_link_is_replaced_by_one_rename_over_it(tmp_path: Path):
    shim = _linked_shim(tmp_path)
    old = shim.readlink()
    seen = tmp_path / "seen"
    look = (
        f'cat "{shim}{GREP_SHIM_FILES[0]}" >> "{seen}" || echo ABSENT >> "{seen}"; echo >> "{seen}"'
    )
    done = _wrapped(tmp_path, "mv", look, look)
    assert done.returncode == 0, done.stderr
    # One mv in all: the old generation just before it, the new one just after it.
    assert seen.read_text().split() == ["old", "x"]
    assert _grep_of(shim) == "x"
    assert shim.readlink() != old
    assert _staging(shim) == []


def test_the_replaced_generation_stays_until_the_next_publish(tmp_path: Path):
    """A container still starting may have followed the link before the rename."""
    shim = _linked_shim(tmp_path)
    first = shim.resolve()
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert done.returncode == 0, done.stderr
    assert (shim / "previous").read_text().strip() == first.name
    assert _grep_of(shim.with_name(first.name), linked=False) == "old"
    Path(f"{shim}{GREP_SHIM_FILES[0]}").write_text("older")
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert done.returncode == 0, done.stderr
    assert not first.exists()
    assert _staging(shim) == []


def test_removing_a_shim_removes_both_its_generations(tmp_path: Path):
    shim = _linked_shim(tmp_path)
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert (shim / "previous").is_file(), done.stderr
    done, _ = _install(tmp_path, "5.15-amd64")
    assert done.returncode == 0, done.stderr
    assert list(shim.parent.iterdir()) == []


@pytest.mark.parametrize("before", [True, False], ids=["before the rename", "after it"])
def test_an_interrupted_publish_leaves_a_complete_shim(tmp_path: Path, before: bool):
    shim = _linked_shim(tmp_path)
    stop = 'kill -TERM "$PPID"'
    done = _wrapped(tmp_path, "mv", f"{stop}; exit 1" if before else "", stop)
    assert done.returncode == 130
    assert _grep_of(shim) == ("old" if before else "x")


def test_an_interrupt_never_removes_a_generation_another_run_has_replaced(tmp_path: Path):
    """Ours was published, then replaced, before the signal: a reader may be in it."""
    shim = _linked_shim(tmp_path)
    other = _make_generation(shim, "grep-shim.other")
    done = _wrapped(
        tmp_path,
        "mv",
        after=f'readlink "{shim}" > "{tmp_path}/ours"; ln -sfn {other.name} "{shim}"; '
        'kill -TERM "$PPID"',
    )
    assert done.returncode == 130
    ours = shim.with_name((tmp_path / "ours").read_text().strip())
    assert _grep_of(ours, linked=False) == "x"
    assert _grep_of(shim) == "x"


def _tree(root: Path) -> "dict[str, tuple[int, int, int, bytes]]":
    """Everything under *root* as it stands: inode, mode, mtime, and content or link target."""
    found = {}
    for path in [root, *root.rglob("*")]:
        st = path.lstat()
        body = b""
        if path.is_symlink():
            body = str(path.readlink()).encode()
        elif path.is_file():
            body = path.read_bytes()
        found[str(path)] = (st.st_ino, st.st_mode, st.st_mtime_ns, body)
    return found


def _plain_directory(shim: Path, outside: Path) -> Path:
    made = shim.resolve()
    shim.unlink()
    made.rename(shim)
    return shim


def _plain_file(shim: Path, outside: Path) -> Path:
    shim.unlink()
    shim.write_text("mine")
    return shim


def _unmarked_target(shim: Path, outside: Path) -> Path:
    (shim / ".generation").unlink()
    return shim


def _copied_target(shim: Path, outside: Path) -> Path:
    backup = shim.with_name("grep-shim.backup")
    shutil.copytree(shim.resolve(), backup)
    shim.unlink()
    shim.symlink_to(backup.name)
    return shim


def _missing_target(shim: Path, outside: Path) -> Path:
    shim.unlink()
    shim.symlink_to("grep-shim.gone")
    return shim


def _target_elsewhere(shim: Path, outside: Path) -> Path:
    made = shim.resolve()
    shim.unlink()
    shim.symlink_to(made)  # the right directory, but not by its name beside the shim
    return shim


def _mark_is_a_link(shim: Path, outside: Path) -> Path:
    mark = shim / ".generation"
    outside.write_text(mark.read_text())  # even the right words, read through a link
    mark.unlink()
    mark.symlink_to(outside)
    return shim


def _previous_unmarked(shim: Path, outside: Path) -> Path:
    backup = _make_generation(shim, "grep-shim.backup")
    (backup / ".generation").unlink()
    (shim / "previous").write_text(f"{backup.name}\n")
    return backup


def _previous_elsewhere(shim: Path, outside: Path) -> Path:
    (shim / "previous").write_text(f"{outside}\n")
    return shim / "previous"


def _previous_is_a_link(shim: Path, outside: Path) -> Path:
    outside.write_text(f"{_make_generation(shim, 'grep-shim.old').name}\n")
    (shim / "previous").symlink_to(outside)
    return shim / "previous"


@pytest.mark.parametrize("probe", ["0", "139"], ids=["grep runs", "grep crashes"])
@pytest.mark.parametrize(
    "arrange",
    [
        _plain_directory,
        _plain_file,
        _unmarked_target,
        _copied_target,
        _missing_target,
        _target_elsewhere,
        _mark_is_a_link,
        _previous_unmarked,
        _previous_elsewhere,
        _previous_is_a_link,
    ],
)
def test_what_provisioning_did_not_make_is_refused_and_nothing_changes(
    tmp_path: Path, arrange, probe: str
):
    shim = _make_shim(tmp_path / "kernels", "5.15-amd64")
    outside = tmp_path / "outside"
    outside.write_text("mine")
    named = arrange(shim, outside)
    before = (_tree(tmp_path / "kernels"), outside.lstat().st_mtime_ns, outside.read_text())
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC=probe)
    assert done.returncode == 1
    assert str(named) in done.stderr
    assert "nothing was changed" in done.stderr
    assert "by hand" in done.stderr
    after = (_tree(tmp_path / "kernels"), outside.lstat().st_mtime_ns, outside.read_text())
    assert after == before


@pytest.mark.parametrize("said", ["", MARK.format("grep-shim.made")], ids=["empty", "the mark"])
def test_a_mark_that_cannot_be_read_is_no_mark(tmp_path: Path, said: str):
    """The reading fails, whatever it printed first."""
    shim = _make_shim(tmp_path / "kernels", "5.15-amd64")
    before = _tree(tmp_path / "kernels")
    done = _wrapped(tmp_path, "cat", f"printf '%s' '{said}'; exit 1")
    assert done.returncode == 1
    assert f"{shim}: not a grep shim" in done.stderr
    assert _tree(tmp_path / "kernels") == before


def test_a_previous_generation_already_gone_is_no_error(tmp_path: Path):
    """Another provisioner may have removed it."""
    shim = _linked_shim(tmp_path)
    (shim / "previous").write_text("grep-shim.gone\n")
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert done.returncode == 0, done.stderr
    assert _grep_of(shim) == "x"


def test_a_failed_rename_keeps_the_old_shim(tmp_path: Path):
    shim = _linked_shim(tmp_path)
    done = _wrapped(tmp_path, "mv", "exit 1")
    assert done.returncode != 0
    assert "could not publish" in done.stderr
    assert _grep_of(shim) == "old"
    assert _staging(shim) == []


def test_a_step_that_fails_before_the_publish_leaves_the_shim_alone(tmp_path: Path):
    shim = _linked_shim(tmp_path)
    done = _wrapped(tmp_path, "ln", "exit 1")
    assert done.returncode == 1
    assert _grep_of(shim) == "old"
    assert _staging(shim) == []


def test_two_provisioners_never_share_a_staging_directory(tmp_path: Path):
    shim = tmp_path / "kernels" / "5.15-amd64" / "grep-shim"
    other = shim.with_name("grep-shim.others")
    other.mkdir(parents=True)
    done, _ = _install(tmp_path, "5.15-amd64", STUB_PROBE_RC="139")
    assert done.returncode == 0, done.stderr
    assert _staging(shim) == ["grep-shim.others"]
