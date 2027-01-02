"""scripts/provision_kmodcov_kernels.sh: the pin table the kmodcov build columns stand on.

Only the parts a machine with neither docker nor the network can check: the
usage text (``--help`` and an unknown flag), ``--list`` (its shape, that it
agrees with the Makefile default, and that it needs no tool), the refusal of
an unknown id, the refusal of a missing tool before anything is fetched, the
remedy named for a rotted pin, and the binfmt check 2.6.32 needs before any
network fetch. The provisioning itself is dev-VM work and is proven by
`make kmodcov` building against what it left behind.
"""

import contextlib
import fcntl
import hashlib
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests._fixtures.kmodcov_guests import guest_ids, load_guest_recipe, load_pins
from tests._fixtures.kmodcov_toolchain import (
    TODAYS_KERNEL_IDS,
    default_build_trees,
    guest_toolchain,
    tree_inventory,
)
from tests._fixtures.kmodcov_unmirrored import unmirrored_script
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

SCRIPT = CHECKOUT_ROOT / "scripts" / "provision_kmodcov_kernels.sh"
CROSS = "x86_64-cross"


def _run(args, *, path: str, cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/bash", str(SCRIPT), *args],
        env={"PATH": path, "OTTO_KMODCOV_KERNELS_DIR": "/nonexistent/kmodcov-kernels"},
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def makefile_kernel_ids() -> list[str]:
    text = (CHECKOUT_ROOT / "Makefile").read_text(encoding="utf-8")
    m = re.search(r"^KMODCOV_KERNELS \?= (.+)$", text, re.MULTILINE)
    assert m, "the Makefile declares no `KMODCOV_KERNELS ?= …` line"
    return [k.strip() for k in m.group(1).split(",") if k.strip()]


def listed(path: str = "") -> list[list[str]]:
    result = _run(["--list"], path=path)
    assert result.returncode == 0, result.stderr
    return [line.split() for line in result.stdout.splitlines() if line.strip()]


def test_the_script_is_executable():
    assert SCRIPT.stat().st_mode & stat.S_IXUSR


def test_list_needs_neither_the_network_nor_docker(tmp_path: Path):
    """An empty PATH: every external command would fail, so a green here is a pure-bash list."""
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    rows = listed(path=str(empty))
    assert rows, "--list printed nothing"


GUEST_TREES = {
    "2.6.16-x86_64": ("kg2616-64", "x86_64"),
    "2.6.16-i386": ("kg2616-32", "i386"),
    "2.6.25-x86_64": ("kg2625-64", "x86_64"),
    "2.6.25-i386": ("kg2625-32", "i386"),
    "2.6.32-guest": ("kg2632-64", "x86_64"),
}


TOOLCHAINS = {tc.tree_id: tc for tc in (guest_toolchain(g) for g in guest_ids(load_guest_recipe()))}
"""Every guest tree the script knows, published or not: tree id -> its toolchain."""


def test_list_prints_id_image_compiler_and_tree_per_line():
    for row in listed():
        kernel_id, image, cc, tree = row[:4]
        if kernel_id in TOOLCHAINS:
            assert len(row) == 6, row
            assert image == TOOLCHAINS[kernel_id].image, row
        else:
            assert len(row) == 4, row
            assert image == f"otto-kmodcov-kernel:{kernel_id}", row
        assert cc.startswith("gcc"), row
        assert not tree.startswith("/"), f"{tree} is not relative to <id>/"


def test_list_names_the_guest_tree_ids():
    """Each guest tree's row: id, its column's image, its compiler, the tree, kbuild's ARCH,
    and where its bytes are pinned; the 2.6 trees' rows are the 2.6.32 image and gcc 4.7."""
    rows = {row[0]: row for row in listed()}
    for kernel_id, tc in TOOLCHAINS.items():
        assert rows[kernel_id] == [
            kernel_id,
            tc.image,
            tc.cc.split()[0],
            f"{tc.guest}-buildtree",
            tc.isa,
            "kmodcov_guest_pins.json",
        ]
    for kernel_id, (gid, arch) in GUEST_TREES.items():
        assert rows[kernel_id] == [
            kernel_id,
            "otto-kmodcov-kernel:2.6.32",
            "gcc-4.7",
            f"{gid}-buildtree",
            arch,
            "kmodcov_guest_pins.json",
        ]


def test_list_ids_are_the_tree_inventory_and_the_default_build_is_in_the_makefile_default():
    assert [row[0] for row in listed()] == tree_inventory()
    assert set(default_build_trees()) <= set(makefile_kernel_ids())
    assert [k for k in makefile_kernel_ids() if k != CROSS] == list(TODAYS_KERNEL_IDS)


def test_the_2_6_32_column_builds_with_gcc_4_7_and_the_headers_columns_with_the_release_gcc():
    by_id = {row[0]: row for row in listed()}
    assert by_id["2.6.32"][2] == "gcc-4.7"
    assert by_id["2.6.32"][3] == "src/linux-2.6.32.71"
    for kernel_id, row in by_id.items():
        if kernel_id != "2.6.32" and kernel_id not in TOOLCHAINS:
            assert row[2] == "gcc", row
            assert re.fullmatch(r"root/usr/src/linux-headers-\d+\.\d+\.\d+-\d+-generic", row[3]), (
                row
            )


def test_an_unknown_id_is_refused_naming_the_known_ones(tmp_path: Path):
    # Hermetic PATH, not the ambient one: the refusal text is built with `tr`, but /bin:/usr/bin
    # also carries a real curl and docker, which no test in this file should see.
    bin_dir = _bin_dir_with_real_tools(tmp_path, ("tr",))
    result = _run(["5.10"], path=str(bin_dir))
    assert result.returncode == 1
    assert "5.10" in result.stderr
    for kernel_id in [row[0] for row in listed()]:
        assert kernel_id in result.stderr


def test_a_missing_tool_is_refused_before_anything_is_fetched(tmp_path: Path):
    """PATH with every tool but docker: the refusal names docker and its package, and no
    download directory appears."""
    bin_dir = _bin_dir_with_real_tools(
        tmp_path, ("sha256sum", "dpkg", "tar", "xz", "mkdir", "cat", "sed", "cp", "rm")
    )
    _stub_tool(bin_dir, "curl")
    result = subprocess.run(
        ["/bin/bash", str(SCRIPT), "3.13"],
        env={"PATH": str(bin_dir), "OTTO_KMODCOV_KERNELS_DIR": str(tmp_path / "kernels")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    assert "docker" in result.stderr, result.stderr
    assert "docker.io" in result.stderr, result.stderr
    assert not (tmp_path / "kernels").exists()


def test_a_bad_flag_prints_usage(tmp_path: Path):
    # Hermetic PATH, not the ambient one: usage_text builds the id list with `tr`, so a missing
    # `tr` must fail this test rather than pass on the bare "usage:" text.
    bin_dir = _bin_dir_with_real_tools(tmp_path, ("tr",))
    result = _run(["--frobnicate"], path=str(bin_dir))
    assert result.returncode == 2
    assert "usage:" in result.stderr
    assert any(kernel_id in result.stderr for kernel_id in makefile_kernel_ids())


def test_help_prints_usage_to_stdout_and_exits_0(tmp_path: Path):
    bin_dir = _bin_dir_with_real_tools(tmp_path, ("tr",))
    result = _run(["--help"], path=str(bin_dir))
    assert result.returncode == 0
    assert "usage:" in result.stdout
    assert any(kernel_id in result.stdout for kernel_id in makefile_kernel_ids())


def _bin_dir_with_real_tools(tmp_path: Path, tools: tuple[str, ...]) -> Path:
    """Symlink *tools* off the plain coreutils path (``os.defpath``), never the test's own
    ambient PATH: this file's own hermeticity proof runs it with PATH pointed nowhere.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in tools:
        real = shutil.which(tool, path=os.defpath)
        assert real, f"{tool} is not on {os.defpath}"
        (bin_dir / tool).symlink_to(real)
    _machine(bin_dir, "aarch64")
    return bin_dir


def _machine(bin_dir: Path, machine: str) -> None:
    """Make the script's machine *machine*, whatever runs the test: the dev VM is ``aarch64``,
    a runner ``x86_64``."""
    (bin_dir / "uname").write_text(f'#!/bin/sh\n[ "$*" = -m ] && echo {machine}\n')
    (bin_dir / "uname").chmod(0o755)


def _stub_tool(bin_dir: Path, name: str) -> None:
    """A fake *name* on *bin_dir*'s PATH: `require` only checks presence, never runs it, and the
    tests below never reach a point that runs it either."""
    stub = bin_dir / name
    stub.write_text("#!/bin/sh\nexit 1\n")
    stub.chmod(0o755)


def test_a_rotted_pin_names_the_re_pin_remedy(tmp_path: Path):
    """A pin whose file Ubuntu's pool has since dropped gets curl's own 404, but the script
    must say what to do about it, not just relay curl's message."""
    bin_dir = _bin_dir_with_real_tools(
        tmp_path,
        ("sha256sum", "dpkg", "tar", "xz", "mkdir", "cat", "sed", "cp", "rm", "basename"),
    )
    _stub_tool(bin_dir, "docker")
    fake_curl = bin_dir / "curl"
    fake_curl.write_text("#!/bin/sh\nexit 22\n")
    fake_curl.chmod(0o755)
    result = subprocess.run(
        ["/bin/bash", str(SCRIPT), "3.13"],
        env={"PATH": str(bin_dir), "OTTO_KMODCOV_KERNELS_DIR": str(tmp_path / "kernels")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    assert "could not fetch" in result.stderr, result.stderr
    assert "re-pin in" in result.stderr, result.stderr
    assert "never skip" in result.stderr, result.stderr


def test_2_6_32_without_the_binfmt_registered_is_refused_before_any_docker_work(tmp_path: Path):
    """2.6.32 builds amd64 under emulation; docker is stubbed present here, so this proves only
    that the check runs before fetching, not before requiring docker, and that it names the
    packages that register the binfmt."""
    bin_dir = _bin_dir_with_real_tools(
        tmp_path,
        ("sha256sum", "dpkg", "tar", "xz", "mkdir", "cat", "sed", "cp", "rm"),
    )
    _stub_tool(bin_dir, "docker")
    _stub_tool(bin_dir, "curl")
    result = subprocess.run(
        ["/bin/bash", str(SCRIPT), "2.6.32"],
        env={
            "PATH": str(bin_dir),
            "OTTO_KMODCOV_KERNELS_DIR": str(tmp_path / "kernels"),
            "OTTO_KMODCOV_BINFMT_CHECK": str(tmp_path / "no-such-binfmt"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    assert "qemu-user-static" in result.stderr, result.stderr
    assert "binfmt-support" in result.stderr, result.stderr
    assert not (tmp_path / "kernels").exists()


def test_2_6_32_with_the_binfmt_registered_proceeds_past_the_check(tmp_path: Path):
    """A present binfmt path does not block 2.6.32: the run reaches the network fetch (and fails
    there, on the fake curl) instead of the binfmt refusal."""
    bin_dir = _bin_dir_with_real_tools(
        tmp_path,
        ("sha256sum", "dpkg", "tar", "xz", "mkdir", "cat", "sed", "cp", "rm", "basename"),
    )
    _stub_tool(bin_dir, "docker")
    fake_curl = bin_dir / "curl"
    fake_curl.write_text("#!/bin/sh\nexit 22\n")
    fake_curl.chmod(0o755)
    present_binfmt = tmp_path / "present-binfmt"
    present_binfmt.write_text("")
    result = subprocess.run(
        ["/bin/bash", str(SCRIPT), "2.6.32"],
        env={
            "PATH": str(bin_dir),
            "OTTO_KMODCOV_KERNELS_DIR": str(tmp_path / "kernels"),
            "OTTO_KMODCOV_BINFMT_CHECK": str(present_binfmt),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    assert "could not fetch" in result.stderr, result.stderr
    assert "qemu-user-static" not in result.stderr, result.stderr


def test_list_agrees_with_the_kernel_column_table_id_by_id():
    """The script's pin table and the lane's KernelColumn table cannot drift apart."""
    from tests.e2e.cov._project5_build import KERNEL_IDS, kernel_column

    assert [row[0] for row in listed()] == KERNEL_IDS[1:]
    kernels = Path("/k")
    for row in listed():
        kernel_id, image, cc, tree = row[:4]
        column = kernel_column(kernel_id, kernels_dir=kernels, cross_kdir=Path("/x"))
        assert column.image == image, kernel_id
        assert (column.cc or "gcc").split()[0] == cc, kernel_id
        assert column.tree == kernels / kernel_id / tree, kernel_id
        if len(row) == 6:
            assert column.arch == row[4], kernel_id


def _guest_run(tmp_path: Path, *args: str) -> "tuple[subprocess.CompletedProcess, Path]":
    """The script on a guest id with docker present and a fetch helper that always fails."""
    run_dir = tmp_path / f"run-{len(list(tmp_path.glob('run-*')))}"
    run_dir.mkdir()
    bin_dir = _bin_dir_with_real_tools(
        run_dir,
        (
            "sha256sum",
            "dpkg",
            "tar",
            "xz",
            "mkdir",
            "cat",
            "sed",
            "cp",
            "rm",
            "mv",
            "chmod",
            "basename",
            "dirname",
            "tr",
            "grep",
            "tail",
            "flock",
        ),
    )
    _stub_tool(bin_dir, "docker")
    _stub_tool(bin_dir, "curl")
    _stub_tool(bin_dir, "python3")
    kernels = tmp_path / "kernels"
    result = subprocess.run(
        ["/bin/bash", str(SCRIPT), *args],
        env={
            "PATH": str(bin_dir),
            "OTTO_KMODCOV_KERNELS_DIR": str(kernels),
            "HOME": str(tmp_path),
            "OTTO_KMODCOV_BINFMT_CHECK": str(SCRIPT),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return result, kernels


def test_the_gcov47_wrapper_is_written(tmp_path: Path):
    result, kernels = _guest_run(tmp_path, "2.6.25-i386")
    assert result.returncode == 1, result.stderr  # the stubbed fetch fails after the wrapper
    wrapper = kernels / "gcov-4.7-wrapper"
    assert wrapper.is_file(), result.stderr
    assert stat.S_IMODE(wrapper.stat().st_mode) == 0o755
    text = wrapper.read_text()
    assert "otto-kmodcov-kernel:2.6.32" in text
    assert 'gcov-4.7 "$@"' in text
    assert 'mounts="-v $PWD:$PWD"' in text


def _wrapper_args(tmp_path: Path, argv: "list[str]", cwd: Path) -> "list[str]":
    """The arguments the generated gcov 4.7 wrapper hands docker (a stub that prints them)."""
    _result, kernels = _guest_run(tmp_path, "2.6.25-i386")
    stub = tmp_path / "stub"
    stub.mkdir(exist_ok=True)
    (stub / "docker").write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
    (stub / "docker").chmod(0o755)
    run = subprocess.run(
        [str(kernels / "gcov-4.7-wrapper"), *argv],
        cwd=cwd,
        env={**os.environ, "PATH": f"{stub}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=True,
    )
    return run.stdout.splitlines()


def _mounts(args: "list[str]") -> "list[str]":
    return [args[i + 1] for i, a in enumerate(args) if a == "-v"]


def test_the_gcov47_wrapper_mounts_the_directory_of_each_absolute_file(tmp_path: Path):
    """otto runs gcov from a work directory on a ``.gcda`` it names by absolute path
    elsewhere, beside a ``.gcno`` it links to the build's own: both directories are
    mounted, read-only, since gcov writes only in its working directory."""
    work = tmp_path / "work"
    work.mkdir()
    gcda = tmp_path / "stage" / "deep" / "demo_main.gcda"
    gcda.parent.mkdir(parents=True)
    build = tmp_path / "build"
    build.mkdir()
    (build / "demo_main.gcno").write_bytes(b"oncg")
    (gcda.parent / "demo_main.gcno").symlink_to(build / "demo_main.gcno")
    args = _wrapper_args(tmp_path, ["-b", "-p", str(gcda)], work)
    assert _mounts(args) == [
        f"{work}:{work}",
        f"{gcda.parent}:{gcda.parent}:ro",
        f"{build}:{build}:ro",
    ]
    assert args[-3:] == ["-b", "-p", str(gcda)]


def test_the_gcov47_wrapper_mounts_each_directory_once_and_never_one_that_is_absent(
    tmp_path: Path,
):
    """Two files of one directory, a file in the working directory and a directory that
    does not exist (docker would create it, owned by root) add no mount of their own."""
    work = tmp_path / "work"
    work.mkdir()
    stage = tmp_path / "stage"
    stage.mkdir()
    argv = [
        str(stage / "a.gcda"),
        str(stage / "b.gcda"),
        str(work / "c.gcda"),
        str(tmp_path / "absent" / "d.gcda"),
    ]
    args = _wrapper_args(tmp_path, argv, work)
    assert _mounts(args) == [f"{work}:{work}", f"{stage}:{stage}:ro"]
    assert args[-4:] == argv


def test_clear_trees_removes_tree_and_stamp(tmp_path: Path):
    kernels = tmp_path / "kernels"
    for kernel_id, (gid, _arch) in GUEST_TREES.items():
        (kernels / kernel_id / f"{gid}-buildtree" / "scripts").mkdir(parents=True)
        (kernels / kernel_id / f".prepared-{gid}-buildtree").write_text("x\n")
        # What a killed run leaves of its private archive copy.
        (kernels / kernel_id / f".{gid}-buildtree.tar.xz.Ab12Cd").write_text("x")
    keep = kernels / "clang-21" / "usr"
    keep.mkdir(parents=True)
    result, _ = _guest_run(tmp_path, "--clear-trees", "2.6.16-i386", "2.6.32-guest")
    assert result.returncode == 0, result.stderr
    for kernel_id, (gid, _arch) in GUEST_TREES.items():
        gone = kernel_id in ("2.6.16-i386", "2.6.32-guest")
        assert (kernels / kernel_id / f"{gid}-buildtree").exists() is not gone, kernel_id
        assert (kernels / kernel_id / f".prepared-{gid}-buildtree").exists() is not gone
        copy = kernels / kernel_id / f".{gid}-buildtree.tar.xz.Ab12Cd"
        assert copy.exists() is not gone, kernel_id
    assert keep.is_dir(), "clang 21 is tooling, never cleared with the trees"
    refused, _ = _guest_run(tmp_path, "--clear-trees", "3.13")
    assert refused.returncode == 1
    assert "3.13" in refused.stderr


def _build_tree_archive(tmp_path: Path, name: str, marker: str) -> Path:
    """A ``kg54-64`` build tree archive whose ``modpost`` holds *marker*."""
    tree = tmp_path / f"{name}-src" / "kg54-64-buildtree"
    for path, text in (
        ("include/config/kernel.release", "5.4.302\n"),
        ("scripts/mod/modpost", marker),
    ):
        (tree / path).parent.mkdir(parents=True)
        (tree / path).write_text(text)
    archive = tmp_path / f"{name}.tar.xz"
    subprocess.run(["tar", "-cJf", str(archive), "-C", str(tree.parent), tree.name], check=True)
    return archive


class _GuestTree:
    """``provision_guest 5.4-x86_64`` with a fetch helper that answers *cached* and *pin*."""

    def __init__(self, tmp_path: Path, cached: Path, pin: str) -> None:
        self.root = tmp_path / "kernels"
        self.dir = self.root / "5.4-x86_64"
        self.tree = self.dir / "kg54-64-buildtree"
        self.stamp = self.dir / ".prepared-kg54-64-buildtree"
        self.fetched = tmp_path / "fetched"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        # argv: -I <helper> asset|pin <name>
        self.tool(
            "python3",
            f'[ "$3" = pin ] && echo {pin} && exit\necho "$4" >> {self.fetched}; echo {cached}',
        )

    def tool(self, name: str, body: str) -> None:
        (self.bin / name).write_text(f"#!/bin/sh\n{body}\n")
        (self.bin / name).chmod(0o755)

    def provision(self, *, lock_seconds: str = "10") -> subprocess.CompletedProcess:
        return self.run('provision_guest "$1"', lock_seconds)

    def clear(self, *, lock_seconds: str = "10") -> subprocess.CompletedProcess:
        return self.run('clear_trees "$1"', lock_seconds)

    def run(self, program: str, lock_seconds: str) -> subprocess.CompletedProcess:
        return _sourced(
            program,
            "5.4-x86_64",
            path=f"{self.bin}:/usr/bin:/bin",
            env={
                "OTTO_KMODCOV_KERNELS_DIR": str(self.root),
                "PROVISION_LOCK_SECONDS": lock_seconds,
            },
        )

    def marker(self) -> str:
        return (self.tree / "scripts" / "mod" / "modpost").read_text()

    def left_over(self) -> "set[str]":
        return {p.name for p in self.dir.iterdir()} - {self.tree.name, self.stamp.name}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_guest_tree_is_unpacked_and_stamped_with_its_pin(tmp_path: Path):
    archive = _build_tree_archive(tmp_path, "pinned", "pinned")
    guest = _GuestTree(tmp_path, archive, _sha256(archive))
    done = guest.provision()
    assert done.returncode == 0, done.stderr
    assert guest.marker() == "pinned"
    assert guest.stamp.read_text() == f"5.4.302 guest {_sha256(archive)}\n"
    assert guest.left_over() == set()
    assert archive.exists(), "the cached file is shared: only the private copy goes"


def test_a_fetched_archive_that_is_not_the_pin_is_refused_and_unpacks_nothing(tmp_path: Path):
    archive = _build_tree_archive(tmp_path, "other", "other")
    guest = _GuestTree(tmp_path, archive, "1" * 64)
    guest.tree.mkdir(parents=True)
    (guest.tree / "sentinel").write_text("the tree in place")
    done = guest.provision()
    assert done.returncode == 1, done.stdout
    for named in ("kg54-64", _sha256(archive), "1" * 64):
        assert named in done.stderr
    assert "scripts/provision_kmodcov_kernels.sh 5.4-x86_64" in done.stderr
    assert [p.name for p in guest.tree.iterdir()] == ["sentinel"]
    assert not guest.stamp.exists()
    assert guest.left_over() == set()


def test_a_cached_archive_replaced_after_the_hash_is_not_what_is_unpacked(tmp_path: Path):
    """The cache is shared by every checkout: another one may replace the file at any moment."""
    archive = _build_tree_archive(tmp_path, "pinned", "pinned")
    other = _build_tree_archive(tmp_path, "other", "other")
    pin = _sha256(archive)
    guest = _GuestTree(tmp_path, archive, pin)
    guest.tool("sha256sum", f'/usr/bin/sha256sum "$@" || exit; cp {other} {archive}')
    done = guest.provision()
    assert done.returncode == 0, done.stderr
    assert _sha256(archive) != pin, "the stand-in did not replace the cached file"
    assert guest.marker() == "pinned"
    assert guest.stamp.read_text().split()[2] == pin


@pytest.mark.parametrize(
    ("stamp", "kept"),
    [
        pytest.param("5.4.302 guest {pin}", True, id="the pin"),
        pytest.param("5.4.302 guest " + "0" * 64, False, id="another digest"),
        pytest.param("5.4.1 guest {pin}", False, id="another release"),
        # The suite compares the whole stamp, so the script must not keep what the suite refuses.
        pytest.param("5.4.302 guest {pin}\nmore", False, id="a line after it"),
    ],
)
def test_a_guest_tree_in_place_is_kept_only_when_its_stamp_is_the_pin(tmp_path: Path, stamp, kept):
    archive = _build_tree_archive(tmp_path, "pinned", "pinned")
    pin = _sha256(archive)
    guest = _GuestTree(tmp_path, archive, pin)
    shutil.copytree(tmp_path / "pinned-src" / guest.tree.name, guest.tree)
    (guest.tree / "scripts" / "mod" / "modpost").write_text("in place")
    guest.stamp.write_text(stamp.format(pin=pin) + "\n")
    done = guest.provision()
    assert done.returncode == 0, done.stderr
    assert guest.marker() == ("in place" if kept else "pinned")
    assert guest.stamp.read_text() == f"5.4.302 guest {pin}\n"
    assert guest.fetched.exists() is not kept, "a kept tree needs no archive"


@contextlib.contextmanager
def _held(lock: Path) -> Iterator[None]:
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


@pytest.mark.parametrize("action", ["provision", "clear"])
def test_a_tree_another_run_holds_is_left_alone_and_its_lock_named(tmp_path: Path, action: str):
    from tests.e2e.cov._kmodcov_cells import TREE_LOCKED_EXIT

    archive = _build_tree_archive(tmp_path, "pinned", "pinned")
    guest = _GuestTree(tmp_path, archive, _sha256(archive))
    guest.tree.mkdir(parents=True)
    (guest.tree / "sentinel").write_text("the other run's")
    guest.stamp.write_text("the other run's\n")
    lock = guest.root / ".tree-5.4-x86_64.lock"
    with _held(lock):
        done = getattr(guest, action)(lock_seconds="1")
    # A status of its own: the stager must not clear a tree this run never had.
    assert done.returncode == 75 == TREE_LOCKED_EXIT, done.stdout
    assert f"5.4-x86_64: could not lock {lock} within 1s" in done.stderr
    assert [p.name for p in guest.tree.iterdir()] == ["sentinel"]
    assert guest.stamp.read_text() == "the other run's\n"
    assert not guest.fetched.exists()
    # Released, the same call goes through.
    done = getattr(guest, action)()
    assert done.returncode == 0, done.stderr
    assert guest.stamp.exists() is (action == "provision")


def test_the_stagers_own_lock_does_not_block_the_script_it_runs(tmp_path: Path):
    from tests.e2e.cov._kmodcov_cells import STAGE_LOCK_NAME

    archive = _build_tree_archive(tmp_path, "pinned", "pinned")
    guest = _GuestTree(tmp_path, archive, _sha256(archive))
    with _held(guest.root / STAGE_LOCK_NAME):
        done = guest.provision(lock_seconds="1")
        assert done.returncode == 0, done.stderr
        done = guest.clear(lock_seconds="1")
        assert done.returncode == 0, done.stderr


def test_a_run_holds_one_tree_lock_at_a_time(tmp_path: Path):
    done = _sourced(
        'with_tree_lock a true; flock -n "$OTTO_KMODCOV_KERNELS_DIR/.tree-a.lock" echo released',
        env={"OTTO_KMODCOV_KERNELS_DIR": str(tmp_path)},
    )
    assert (done.returncode, done.stdout) == (0, "released\n"), done.stderr


def test_a_command_that_fails_under_the_tree_lock_fails_the_run(tmp_path: Path):
    done = _sourced(
        "with_tree_lock a false; echo went on",
        env={"OTTO_KMODCOV_KERNELS_DIR": str(tmp_path)},
    )
    assert (done.returncode, done.stdout) == (1, ""), done.stderr


def test_a_column_s_tree_is_prepared_under_its_lock():
    text = SCRIPT.read_text(encoding="utf-8")
    assert re.findall(r'.*\bprepare_tree "\$id".*', text) == [
        (
            '  if [ "$(column_field "$id" 5)" != - ]; then '
            'with_tree_lock "$id" prepare_tree "$id" "$recipe"; fi'
        )
    ]


def _clang_run(
    tmp_path: Path, *, fails: str = "", libs: bool, machine: str = "aarch64"
) -> subprocess.CompletedProcess:
    """Provision 2.6.25-x86_64 with every clang deb fetched and unpacked by a fake dpkg.

    *fails* is the unpacked program that does not start, as one that lacks a library.
    """
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    bin_dir = _bin_dir_with_real_tools(
        run_dir,
        (
            "sha256sum",
            "tar",
            "xz",
            "mkdir",
            "cat",
            "sed",
            "cp",
            "rm",
            "mv",
            "chmod",
            "ln",
            "basename",
            "dirname",
            "tr",
            "grep",
            "tail",
            "touch",
        ),
    )
    _machine(bin_dir, machine)
    _stub_tool(bin_dir, "docker")
    _stub_tool(bin_dir, "curl")
    fetched = tmp_path / "fetched"
    fetched.mkdir()
    fake_fetch = bin_dir / "python3"
    fake_fetch.write_text(f'#!/bin/sh\ntouch "{fetched}/$4"\necho "{fetched}/$4"\n')
    fake_fetch.chmod(0o755)
    fake_dpkg = bin_dir / "dpkg"
    fake_dpkg.write_text(
        "#!/bin/sh\n"
        'mkdir -p "$3/usr/lib/llvm-21/bin" "$3/usr/lib/llvm-21/lib"\n'
        f'mkdir -p "$3/usr/lib/{machine}-linux-gnu"\n'
        'cd "$3/usr/lib/llvm-21/bin"\n'
        "for tool in clang ld.lld llvm-cov; do\n"
        f'  [ "$tool" = "{fails}" ] && code=127 || code=0\n'
        "  printf '#!/bin/sh\\nexit %s\\n' $code > $tool; chmod 755 $tool\n"
        "done\n" + (f'touch "$3/usr/lib/{machine}-linux-gnu/libLLVM.so.21.1"\n' if libs else "")
    )
    fake_dpkg.chmod(0o755)
    kernels = tmp_path / "kernels"
    return subprocess.run(
        ["/bin/bash", str(SCRIPT), "2.6.25-x86_64"],
        env={
            "PATH": str(bin_dir),
            "OTTO_KMODCOV_KERNELS_DIR": str(kernels),
            "HOME": str(tmp_path),
            "OTTO_KMODCOV_BINFMT_CHECK": str(SCRIPT),
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("tool", ["clang", "ld.lld", "llvm-cov"])
def test_an_unpacked_tool_that_does_not_run_is_refused_by_name(tmp_path: Path, tool: str):
    """Each needs libraries of the machine's own, and not the same ones."""
    result = _clang_run(tmp_path, fails=tool, libs=True)
    assert result.returncode == 1, result.stderr
    assert f"the unpacked {tool} does not run" in result.stderr, result.stderr
    assert not (tmp_path / "kernels" / ".prepared-clang-21").exists()


def test_clang_packages_without_their_libraries_are_refused(tmp_path: Path):
    """No lib*.so.21.1 under the triplet directory: a clear refusal, never a dangling link."""
    result = _clang_run(tmp_path, libs=False)
    assert result.returncode == 1, result.stderr
    assert "no lib*.so.21.1" in result.stderr, result.stderr
    lib_dir = tmp_path / "kernels" / "clang-21" / "usr" / "lib" / "llvm-21" / "lib"
    assert [p for p in lib_dir.iterdir() if p.is_symlink()] == []
    assert not (tmp_path / "kernels" / ".prepared-clang-21").exists()


RECIPE_HASHES = {
    "2.6.32": "11a91afc2fc620efeb2716fe1ceabc52d0ceac14550aff2bff9e69ae18126c6b",
    "3.13": "695f3530db461596d7d3006333700214d327b16a383989abacc71255357b7360",
    "4.4": "bf283d972f17d1f6910fcad657a07d88a6f9fe0dfa9a5727483a8ab6505a6bc8",
    "5.4": "d510a930f2745553ed722917824b858c3cf6eb368507845239ac62b37bb356dd",
    "5.15": "c03d39cccab745127c04c3f7616e320dd6223ae6cbe42920319a3e0d78bd8375",
    "6.17": "bcfd69106834fdeb99e4bc13f040611f6132dbf58848917e388b67d0f2d360ba",
    "3.13-amd64": "15236826912768d837aae08e482c752a91a1c476b696a6db7517b635227cfa35",
    "4.4-amd64": "db877074f056030a248a6c764217130beb471f69f8ae3a4f76e4a8884ebbfd60",
    "5.4-amd64": "418be78f23a9e432e3beb9cd16269086980e4dddddcf3242b7a8db26be4526fc",
    "5.15-amd64": "39ab424a0e7ec8842e3a5ffbc40e01f26d21e5817e704dd853ccc27bfe03ee6a",
    # The published 6.17 guests' source records name this recipe: it never changes.
    "6.17-amd64": "faa799d8cea4072d20b234fd226a6be851375a782078654ba0102bde84912bb1",
}
AMD64 = ["3.13-amd64", "4.4-amd64", "5.4-amd64", "5.15-amd64", "6.17-amd64"]


def test_every_guest_build_column_is_mirrored():
    for column in AMD64:
        done = _sourced('column_ready "$1"', column)
        assert done.returncode == 0, done.stderr


def _track(calls: Path, *, commit_signal: str = "") -> str:
    """A docker stub's head: log every call, and keep the temporary tags it holds.

    ``image inspect`` of a ``-tmp-`` tag answers from that record and is not logged;
    ``commit`` and a successful ``build -t`` create the tag, ``rmi`` removes it.
    *commit_signal*, when given, is sent to the stub's parent just before ``commit``
    returns success.
    """
    tags = f"{calls}.tags"
    return (
        'case "$1 $2" in "image inspect") case "$3" in *-tmp-*)\n'
        f'  grep -qxF "$3" {tags} 2>/dev/null; exit $? ;; esac ;; esac\n'
        f'echo "$@" >> {calls}\n'
        'case "$1" in\n'
        f'  commit) for a in "$@"; do last=$a; done; echo "$last" >> {tags}\n'
        + (f"    kill -{commit_signal} $PPID\n" if commit_signal else "")
        + "    ;;\n"
        f'  rmi) grep -vxF "$2" {tags} > {tags}.n 2>/dev/null; mv {tags}.n {tags} ;;\n'
        "esac\n"
    )


def _sourced(
    program: str, *args: str, path: str = "/usr/bin:/bin", env: "dict[str, str] | None" = None
) -> subprocess.CompletedProcess:
    # provision_recipe()'s mechanism: the script is $1, never $0, so its main() never runs
    return subprocess.run(
        ["bash", "-c", f'source "$1"; shift; {program}', "bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env={"PATH": path, **(env or {})},
        check=False,
    )


@pytest.mark.parametrize("column", list(RECIPE_HASHES))
def test_the_existing_columns_keep_their_recipe(column):
    assert _sourced('recipe_for "$1"', column).stdout.strip() == RECIPE_HASHES[column]


@pytest.mark.parametrize("column", AMD64)
def test_an_amd64_column_is_an_image_only_amd64_row_on_a_local_base(column):
    assert _sourced('column_field "$1" 2', column).stdout.strip() == "linux/amd64"
    assert _sourced('column_field "$1" 5', column).stdout.strip() == "-"
    text = _sourced('dockerfile_for "$1" ignored', column).stdout
    assert "FROM" not in text
    assert "apt-get" not in text
    assert "dpkg -i /ctx/*.deb" in text
    assert re.fullmatch(r"[0-9a-f]{64}", _sourced('recipe_for "$1"', column).stdout.strip())


@pytest.mark.parametrize("column", AMD64)
@pytest.mark.parametrize("fn", ["downloads_for", "context_pins_for", "tree_pins_for"])
def test_the_pin_sets_succeed_under_errexit(column, fn):
    done = _sourced(f'set -euo pipefail; out=$({fn} "$1"); printf "[%s]" "$out"', column)
    assert done.returncode == 0, done.stderr
    if fn == "tree_pins_for":
        assert done.stdout == "[]"  # image only: no tree
        return
    lines = done.stdout[1:-1].splitlines()
    debs = (SCRIPT.parent / "kmodcov_guests" / "toolchains" / f"{column}.debs").read_text()
    assert lines == [line for line in debs.splitlines() if line and not line.startswith("#")]
    assert all(re.fullmatch(r"https://\S+\.deb [0-9a-f]{64}", line) for line in lines)


def test_the_amd64_columns_are_not_make_kmodcov_columns():
    assert not {row[0] for row in listed()} & set(AMD64)


@pytest.mark.parametrize(
    ("column", "extra"),
    [
        ("3.13-amd64", False),
        ("4.4-amd64", False),
        ("5.4-amd64", True),
        ("5.15-amd64", True),
        ("6.17-amd64", True),
    ],
)
def test_each_column_names_the_packages_its_kernel_needs(column, extra):
    got = set(_sourced('packages_for "$1"', column).stdout.split())
    assert {"gcc", "make", "binutils", "libc6-dev", "bc", "kmod"} <= got
    assert ({"flex", "bison", "libelf-dev"} <= got) is extra


def _recording(bin_dir: Path, tool: str, calls: Path) -> None:
    (bin_dir / tool).write_text(f'#!/bin/sh\necho {tool} "$@" >> {calls}\nexit 1\n')
    (bin_dir / tool).chmod(0o755)


@pytest.mark.parametrize("column", AMD64)
def test_an_unmirrored_column_is_refused_before_any_fetch_or_docker(tmp_path, column):
    calls = tmp_path / "calls"
    bin_dir = _bin_dir_with_real_tools(
        tmp_path, ("sha256sum", "dpkg", "tar", "xz", "mkdir", "cat", "grep", "tr", "basename")
    )
    for tool in ("docker", "curl"):
        _recording(bin_dir, tool, calls)
    done = subprocess.run(
        ["/bin/bash", str(unmirrored_script(tmp_path, column)), column],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": str(bin_dir),
            "OTTO_KMODCOV_KERNELS_DIR": str(tmp_path / "k"),
            "OTTO_KMODCOV_BINFMT_CHECK": str(SCRIPT),
        },
    )
    assert done.returncode == 1
    assert f"{column}: its toolchain is not mirrored yet" in done.stderr
    assert not calls.exists()


_BASE = "sha256:" + "ab" * 32  # the manifest digest: the image ID on the containerd store
_CONFIG = "sha256:" + "cf" * 32  # the config digest: the image ID on the classic store
_OTHER = "sha256:" + "cd" * 32


def _docker_stub(tmp_path: Path, inspect_id: "str | dict[str, str] | None") -> Path:
    """A docker that records every call and answers `image inspect <ref>` with *inspect_id*.

    A dict answers per ref (a ref it does not name is not found); a string answers every ref;
    None: no image is found.
    """
    calls = tmp_path / "calls"
    if isinstance(inspect_id, dict):
        cases = "".join(f'  "{ref}") echo "{got}"; exit 0 ;;\n' for ref, got in inspect_id.items())
        answer = f'case "$5" in\n{cases}  *) exit 1 ;;\nesac'
    else:
        answer = f'echo "{inspect_id}"; exit 0' if inspect_id else "exit 1"
    (tmp_path / "docker").write_text(
        "#!/bin/sh\n" + _track(calls) + f""
        f'case "$1 $2" in "image inspect")\n{answer} ;; esac\nexit 0\n'
    )
    (tmp_path / "docker").chmod(0o755)
    return calls


def _with_base(cmd: str) -> str:
    # the test pins BASE_IDS for 5.4-amd64 in the sourced shell; nothing on disk changes
    return f'BASE_IDS=("5.4-amd64|{_BASE}|{_CONFIG}"); {cmd}'


def _inspect(ref: str) -> str:
    return f"image inspect --format {{{{.Id}}}} {ref}"


def _ensure(tmp_path: Path) -> subprocess.CompletedProcess:
    return _sourced(
        _with_base('ensure_base "$1"'),
        "5.4-amd64",
        path=f"{tmp_path}:/usr/bin:/bin",
        env={"OTTO_KMODCOV_NO_PULL": "1"},
    )


def test_the_pinned_base_id_is_accepted(tmp_path):
    calls = _docker_stub(tmp_path, _BASE)
    done = _ensure(tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == _BASE
    assert calls.read_text().splitlines() == [_inspect(_BASE)]


def test_a_containerd_store_id_is_accepted(tmp_path):
    calls = _docker_stub(tmp_path, {_BASE: _BASE})
    done = _ensure(tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == _BASE
    assert calls.read_text().splitlines() == [_inspect(_BASE)]


def test_a_classic_store_id_is_accepted(tmp_path):
    calls = _docker_stub(tmp_path, {_CONFIG: _CONFIG})
    done = _ensure(tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == _CONFIG
    assert calls.read_text().splitlines() == [_inspect(_BASE), _inspect(_CONFIG)]


def test_a_wrong_base_id_is_refused(tmp_path):
    _docker_stub(tmp_path, _OTHER)
    done = _ensure(tmp_path)
    assert done.returncode == 1
    assert done.stdout == ""
    assert f"not the pinned {_BASE} or {_CONFIG}" in done.stderr
    assert _OTHER in done.stderr


def test_a_missing_base_with_pulling_off_is_refused_without_a_pull(tmp_path):
    calls = _docker_stub(tmp_path, None)
    done = _ensure(tmp_path)
    assert done.returncode == 1
    assert "pulling is off" in done.stderr
    assert f"{_BASE} or {_CONFIG}" in done.stderr
    assert calls.read_text().splitlines() == [_inspect(_BASE), _inspect(_CONFIG)]


def test_the_recipe_names_both_pinned_ids_and_reads_no_docker(tmp_path):
    calls = _docker_stub(tmp_path, _CONFIG)
    done = _sourced(
        _with_base('dockerfile_for "$1" ignored'), "5.4-amd64", path=f"{tmp_path}:/usr/bin:/bin"
    )
    assert done.stdout.splitlines()[0] == f"BASE_ID {_BASE} {_CONFIG}"
    assert not calls.exists()


def _build_amd64(
    tmp_path: Path, base: str = _BASE
) -> "tuple[subprocess.CompletedProcess, list[str]]":
    done = _sourced(
        _with_base('build_amd64_image "$1" "$2" /ctx "$3"'),
        "5.4-amd64",
        "f" * 64,
        base,
        path=f"{tmp_path}:/usr/bin:/bin",
        env={"OTTO_KMODCOV_NO_PULL": "1"},
    )
    return done, (tmp_path / "calls").read_text().splitlines()


_LABELS = r"--label otto\.kmodcov\.kernels=[0-9a-f]{12} --label otto\.kmodcov\.run=\S+ "


def _tmp_tag(lines: "list[str]", column: str) -> str:
    """The run's own temporary tag, as its commit names it."""
    (commit,) = [line for line in lines if line.startswith("commit ")]
    tag = commit.split()[-1]
    assert re.fullmatch(rf"otto-kmodcov-kernel:{re.escape(column)}-tmp-[0-9a-f-]+", tag), tag
    return tag


_RUN = re.compile(
    r"run --name (otto-kmodcov-build-5\.4-amd64-\S+) " + _LABELS + r"--pull never --network none "
    r"--platform linux/amd64 -v /ctx:/ctx:ro (\S+) sh -c dpkg -i /ctx/\*\.deb"
)


def test_the_amd64_image_is_built_from_the_base_id_with_no_registry_access(tmp_path):
    _docker_stub(tmp_path, _BASE)
    done, lines = _build_amd64(tmp_path)
    assert done.returncode == 0, done.stderr
    (m,) = [m for m in map(_RUN.fullmatch, lines) if m]
    name = m.group(1)
    assert m.group(2) == _BASE
    tmp = _tmp_tag(lines, "5.4-amd64")
    assert (
        f"commit --change LABEL otto.kmodcov.recipe={'f' * 64} "
        f"--change LABEL otto.kmodcov.run= otto.kmodcov.kernels= {name} {tmp}"
    ) in lines
    # Promoted only after it passed; only the run's own temporary tag is removed.
    assert lines[-3:] == [f"rm {name}", f"tag {tmp} otto-kmodcov-kernel:5.4-amd64", f"rmi {tmp}"]
    assert not any(line.split()[0] in ("pull", "build", "buildx") for line in lines)


def test_the_amd64_image_is_built_from_the_resolved_classic_id(tmp_path):
    _docker_stub(tmp_path, _CONFIG)
    done, lines = _build_amd64(tmp_path, _CONFIG)
    assert done.returncode == 0, done.stderr
    (m,) = [m for m in map(_RUN.fullmatch, lines) if m]
    assert m.group(2) == _CONFIG


def test_build_image_runs_the_base_ensure_base_resolved(tmp_path):
    _docker_stub(tmp_path, {_CONFIG: _CONFIG})
    root = tmp_path / "k"
    (root / "5.4-amd64" / "_downloads").mkdir(parents=True)
    done = _sourced(
        _with_base(f'ROOT={root}; context_pins_for() {{ :; }}; build_image "$1" "$2"'),
        "5.4-amd64",
        "f" * 64,
        path=f"{tmp_path}:/usr/bin:/bin",
        env={"OTTO_KMODCOV_NO_PULL": "1"},
    )
    assert done.returncode == 0, done.stderr
    lines = (tmp_path / "calls").read_text().splitlines()
    (m,) = [
        m
        for m in map(
            _RUN.fullmatch,
            [line.replace(str(root / "5.4-amd64" / "image"), "/ctx") for line in lines],
        )
        if m
    ]
    assert m.group(2) == _CONFIG


def test_each_build_names_its_own_container(tmp_path):
    names = []
    for run in ("a", "b"):
        (tmp_path / run).mkdir()
        _docker_stub(tmp_path / run, _BASE)
        _, lines = _build_amd64(tmp_path / run)
        names += [m.group(1) for m in map(_RUN.fullmatch, lines) if m]
    assert len(set(names)) == 2


def test_a_failing_run_commits_nothing_and_still_removes_its_container(tmp_path):
    calls = tmp_path / "calls"
    (tmp_path / "docker").write_text(
        "#!/bin/sh\n" + _track(calls) + '[ "$1" = run ] && exit 3\nexit 0\n'
    )
    (tmp_path / "docker").chmod(0o755)
    done, lines = _build_amd64(tmp_path)
    assert done.returncode != 0
    assert not any(line.startswith("commit ") for line in lines)
    (m,) = [m for m in map(_RUN.fullmatch, lines) if m]
    # The commit never happened, so no temporary tag of this run's exists to remove.
    assert lines[-1] == f"rm {m.group(1)}"
    assert not any(line.startswith(("tag ", "rmi ")) for line in lines)


def _pull_stub(tmp_path: Path, pulled_id: str) -> Path:
    """A docker whose first `image inspect` finds nothing and whose later ones find *pulled_id*."""
    calls = tmp_path / "calls"
    (tmp_path / "docker").write_text(
        "#!/bin/sh\n" + _track(calls) + f""
        'case "$1 $2" in "image inspect")\n'
        f'  [ -e {tmp_path}/pulled ] || exit 1; echo "{pulled_id}"; exit 0 ;;\n'
        f'"pull "*) touch {tmp_path}/pulled ;;\nesac\nexit 0\n'
    )
    (tmp_path / "docker").chmod(0o755)
    return calls


def _ensure_with_pull(tmp_path: Path) -> subprocess.CompletedProcess:
    program = _with_base(
        'COLUMNS=("5.4-amd64|linux/amd64|ubuntu@sha256:12ef|gcc|-"); ensure_base "$1"'
    )
    return _sourced(program, "5.4-amd64", path=f"{tmp_path}:/usr/bin:/bin")


def test_a_missing_base_is_pulled_by_digest_for_its_platform_then_checked(tmp_path):
    calls = _pull_stub(tmp_path, _BASE)
    done = _ensure_with_pull(tmp_path)
    assert done.returncode == 0, done.stderr
    assert calls.read_text().splitlines() == [
        _inspect(_BASE),
        _inspect(_CONFIG),
        "pull --platform linux/amd64 ubuntu@sha256:12ef",
        _inspect(_BASE),
    ]


def test_a_pulled_base_with_another_id_is_refused(tmp_path):
    _pull_stub(tmp_path, _OTHER)
    done = _ensure_with_pull(tmp_path)
    assert done.returncode == 1
    assert f"not the pinned {_BASE} or {_CONFIG}" in done.stderr


def test_a_grep_error_in_tree_pins_for_still_fails(tmp_path):
    real = shutil.which("grep", path=os.defpath)
    (tmp_path / "grep").write_text(f'#!/bin/sh\n[ "$1" = -vFxf ] && exit 2\nexec {real} "$@"\n')
    (tmp_path / "grep").chmod(0o755)
    done = _sourced(
        'set -euo pipefail; out=$(tree_pins_for "$1"); echo reached',
        "2.6.32",
        path=f"{tmp_path}:/usr/bin:/bin",
    )
    assert done.returncode != 0
    assert "reached" not in done.stdout


@pytest.mark.parametrize("column", AMD64)
def test_an_unmirrored_column_is_refused_before_the_binfmt_check(tmp_path, column):
    done = subprocess.run(
        ["/bin/bash", str(unmirrored_script(tmp_path, column)), column],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": "/usr/bin:/bin",
            "OTTO_KMODCOV_KERNELS_DIR": str(tmp_path / "k"),
            "OTTO_KMODCOV_BINFMT_CHECK": str(tmp_path / "absent"),
        },
    )
    assert done.returncode == 1
    assert f"{column}: its toolchain is not mirrored yet" in done.stderr
    assert "qemu-user-static" not in done.stderr


_DIGEST = "ubuntu@sha256:" + "12" * 32
_DEB = "https://example.invalid/gcc.deb " + "ab" * 32


@pytest.mark.parametrize(
    ("debs", "digest", "base_ids", "ready"),
    [
        (_DEB, _DIGEST, f"{_BASE}|{_CONFIG}", True),
        ("https://example.invalid/gcc.deb TO-FETCH", _DIGEST, f"{_BASE}|{_CONFIG}", False),
        ("", _DIGEST, f"{_BASE}|{_CONFIG}", False),  # a comment-only .debs file
        (_DEB, "ubuntu@sha256:TO-FETCH", f"{_BASE}|{_CONFIG}", False),
        (_DEB, "ubuntu@sha256:12ef", f"{_BASE}|{_CONFIG}", False),
        (_DEB, "ubuntu", f"{_BASE}|{_CONFIG}", False),
        (_DEB, _DIGEST, "TO-FETCH|TO-FETCH", False),
        (_DEB, _DIGEST, f"{_BASE}|", False),
        (_DEB, _DIGEST, f"|{_CONFIG}", False),
        (_DEB, _DIGEST, f"{_BASE}|sha256:12ef", False),
        (_DEB, _DIGEST, _BASE, False),
    ],
)
def test_column_ready_needs_every_pin(tmp_path, debs, digest, base_ids, ready):
    (tmp_path / "5.4-amd64.debs").write_text(f"# header\n{debs}\n")
    program = (
        f'BASE_IDS=("5.4-amd64|{base_ids}"); '
        f'COLUMNS=("5.4-amd64|linux/amd64|{digest}|gcc|-"); '
        f'TOOLCHAINS_DIR={tmp_path}; column_ready "$1"'
    )
    done = _sourced(program, "5.4-amd64")
    assert (done.returncode == 0) is ready, done.stderr
    assert ("its toolchain is not mirrored yet" in done.stderr) is not ready


@pytest.mark.parametrize("fn", ["downloads_for", "context_pins_for"])
def test_a_comment_only_debs_file_gives_an_empty_pin_set(tmp_path, fn):
    (tmp_path / "5.4-amd64.debs").write_text("# header\n\n# packages: gcc\n")
    done = _sourced(
        f'set -euo pipefail; TOOLCHAINS_DIR={tmp_path}; out=$({fn} "$1"); printf "[%s]" "$out"',
        "5.4-amd64",
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == "[]"


def test_a_guest_tree_id_without_binfmt_is_refused(tmp_path):
    _machine(tmp_path, "aarch64")
    done = subprocess.run(
        ["/bin/bash", str(SCRIPT), "2.6.16-x86_64"],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "OTTO_KMODCOV_KERNELS_DIR": str(tmp_path / "k"),
            "OTTO_KMODCOV_BINFMT_CHECK": str(tmp_path / "absent"),
        },
    )
    assert done.returncode == 1
    assert "install qemu-user-static" in done.stderr


# --- what this machine is, and what follows from it ------------------------------------------


def _on(tmp_path: Path, machine: str, program: str, *args: str, binfmt: bool = False, **env: str):
    """*program* with the script sourced, on a *machine* that has an emulator or has none."""
    bin_dir = tmp_path / f"bin-{machine}"
    bin_dir.mkdir(exist_ok=True)
    _machine(bin_dir, machine)
    check = SCRIPT if binfmt else tmp_path / "no-emulator"
    return _sourced(
        program,
        *args,
        path=f"{bin_dir}:/usr/bin:/bin",
        env={"OTTO_KMODCOV_BINFMT_CHECK": str(check), **env},
    )


@pytest.mark.parametrize(
    ("machine", "platform", "binfmt", "runs"),
    [
        ("x86_64", "linux/amd64", False, True),
        ("aarch64", "linux/amd64", False, False),
        ("aarch64", "linux/amd64", True, True),
        ("aarch64", "linux/arm64", False, True),
        ("x86_64", "linux/arm64", False, False),
    ],
)
def test_a_platform_needs_an_emulator_only_where_the_machine_is_another(
    tmp_path, machine, platform, binfmt, runs
):
    done = _on(tmp_path, machine, 'need_platform "$1" it', platform, binfmt=binfmt)
    assert (done.returncode == 0) is runs, done.stderr
    if not runs:
        other = platform.removeprefix("linux/")
        assert f"it runs {other} under emulation: install qemu-user-static" in done.stderr
        assert "binfmt-support" in done.stderr


@pytest.mark.parametrize("binfmt", [False, True])
def test_a_platform_the_script_does_not_know_is_refused_whatever_is_registered(tmp_path, binfmt):
    done = _on(tmp_path, "x86_64", 'need_platform "$1" it', "linux/riscv64", binfmt=binfmt)
    assert done.returncode == 1
    assert "it runs riscv64, and only amd64 and arm64 are known" in done.stderr


def test_every_id_of_a_run_is_asked_whether_it_needs_an_emulator(tmp_path):
    """3.13 is an arm64 machine's own: the amd64 column after it must still be refused."""
    program = 'require() { :; }; provision() { echo "ran $1"; }; main "$@"'
    for ids in (("3.13", "5.4-amd64"), ("5.4-amd64", "3.13")):
        done = _on(tmp_path, "aarch64", program, *ids)
        assert done.returncode == 1
        assert "5.4-amd64 runs amd64 under emulation" in done.stderr
        assert done.stdout == ""


@pytest.mark.parametrize("args", [("3.13",), ("--inputs", "5.4-x86_64"), ("--clear-trees", "3.13")])
def test_a_relative_directory_of_the_trees_is_refused(tmp_path, args):
    """docker takes a relative source of ``-v`` as the name of a volume, which is then empty."""
    done = subprocess.run(
        ["/bin/bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "OTTO_KMODCOV_KERNELS_DIR": "kernels"},
    )
    assert done.returncode == 1
    assert "OTTO_KMODCOV_KERNELS_DIR is kernels: give an absolute path" in done.stderr
    assert list(tmp_path.iterdir()) == []


def test_a_machine_that_is_neither_is_refused_by_name(tmp_path):
    done = _on(tmp_path, "riscv64", 'need_platform "$1" it', "linux/amd64", binfmt=True)
    assert done.returncode == 1
    assert "riscv64" in done.stderr


@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
@pytest.mark.parametrize(
    "program",
    [
        # Provisioning itself, and the probe of a column's grep: the two places that run a column.
        'require() { :; }; provision() { :; }; main "$1"',
        (
            "image_present() { :; }; check_grep_shim() { :; }; shim_run() { :; }; "
            'install_grep_shim "$1"'
        ),
    ],
    ids=["provision", "grep-probe"],
)
def test_both_places_that_run_a_column_agree_on_whether_it_needs_an_emulator(
    tmp_path, machine, program
):
    """No emulator is there: x86_64 runs the amd64 column itself, and arm64 refuses it."""
    done = _on(tmp_path, machine, program, "5.4-amd64")
    assert done.returncode == (0 if machine == "x86_64" else 1), done.stderr
    assert ("install qemu-user-static" in done.stderr) is (machine == "aarch64")


CLANG_21 = {
    "clang-21",
    "libclang-common-21-dev",
    "libclang-cpp21",
    "libclang1-21",
    "libllvm21",
    "lld-21",
    "llvm-21-linker-tools",
    "llvm-21-runtime",
    "llvm-21",
}
"""clang 21's package and those it needs, as the inputs release holds them for either machine."""


@pytest.mark.parametrize(("machine", "arch"), [("x86_64", "amd64"), ("aarch64", "arm64")])
def test_clang_21_is_the_machines_own_and_its_libraries_are_linked_from_there(
    tmp_path, machine, arch
):
    result = _clang_run(tmp_path, libs=True, machine=machine)
    clang = tmp_path / "kernels" / "clang-21"
    lib = clang / "usr" / "lib" / "llvm-21" / "lib" / "libLLVM.so.21.1"
    assert f"{clang}: unpacked" in result.stdout, result.stderr
    assert str(lib.readlink()) == f"../../{machine}-linux-gnu/libLLVM.so.21.1"
    assert lib.exists()
    fetched = {path.name for path in (tmp_path / "fetched").iterdir()}
    clang_debs = {name for name in fetched if "_21.1.8" in name}
    assert {name.split("_")[0] for name in clang_debs} == CLANG_21
    assert {name.rpartition("_")[2] for name in clang_debs} == {f"{arch}.deb"}
    assert clang_debs <= set(load_pins()["inputs"])


# --- the files a run reads, said without reading them -----------------------------------------


def _inputs_of(tmp_path: Path, machine: str, *trees: str) -> "list[str]":
    done = _on(tmp_path, machine, 'main --inputs "$@"', *trees)
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


@pytest.mark.parametrize(("machine", "arch"), [("x86_64", "amd64"), ("aarch64", "arm64")])
def test_the_inputs_of_trees_are_each_tree_the_machines_clang_and_their_columns_toolchain(
    tmp_path, machine, arch
):
    lines = _inputs_of(tmp_path, machine, "6.17-x86_64", "6.17-x86_64-gcov")
    assert len(lines) == len(set(lines)), "two trees of one column name its files once"
    assert [line for line in lines if line.startswith("asset ")] == [
        "asset kg617-64-buildtree.tar.xz",
        "asset kg617-64-gcov-buildtree.tar.xz",
    ]
    named = [line.removeprefix("input ") for line in lines if line.startswith("input ")]
    assert "ubuntu-25.10-amd64.docker.tar.xz" in named
    assert {n.split("_")[0] for n in named if n.endswith(f"_{arch}.deb")} == CLANG_21
    assert len(named) == len(CLANG_21) + 1
    debs = (SCRIPT.parent / "kmodcov_guests/toolchains/6.17-amd64.debs").read_text().splitlines()
    sums = [line.split()[1] for line in debs if line and not line.startswith("#")]
    told = [line.split() for line in lines if line.startswith("sha256 ")]
    assert [sum_ for _, sum_, _, _ in told] == sums
    assert {column for _, _, column, _ in told} == {"6.17-amd64-gnu"}, "where its debs go"
    urls = [line.split()[0] for line in debs if line and not line.startswith("#")]
    assert [name for *_, name in told] == [url.rpartition("/")[2] for url in urls]


def test_the_2_6_32_column_has_its_nine_debs_and_no_mirrored_base_or_source(tmp_path):
    """Its base is pulled by the image's own build, and a guest's tree is not made from the
    kernel's source."""
    lines = _inputs_of(tmp_path, "x86_64", "2.6.16-i386")
    assert len([line for line in lines if line.startswith("sha256 ")]) == 9
    assert not [line for line in lines if "docker.tar" in line]
    source = "60a5ffe0206a0ea8997c29ccc595aa7dae55f6cb20c7d92aab88029ca4fef598"
    assert source not in " ".join(lines)


def test_every_base_named_for_a_column_is_a_pinned_input():
    bases = _sourced('for c in "${BASE_IDS[@]}"; do base_tarball "${c%%|*}"; done').stdout.split()
    assert len(bases) == len(AMD64) + 1
    assert set(bases) <= set(load_pins()["inputs"])


def test_the_inputs_of_a_column_that_is_not_mirrored_are_refused(tmp_path):
    """A list with a placeholder in it would fail later, at the fetch, naming no cause."""
    copy = unmirrored_script(tmp_path, "5.4-amd64")
    done = subprocess.run(
        ["/bin/bash", str(copy), "--inputs", "5.4-x86_64"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert "5.4-amd64: its toolchain is not mirrored yet" in done.stderr
    assert done.stdout == ""


@pytest.mark.parametrize("args", [(), ("5.4-amd64",), ("2.6.32",), ("no-such-tree",)])
def test_inputs_takes_guest_trees_only(tmp_path, args):
    done = _on(tmp_path, "x86_64", 'main --inputs "$@"', *args)
    assert done.returncode != 0
    assert done.stdout == ""


def test_usage_names_the_guest_build_columns():
    out = _run(["--help"], path="/usr/bin:/bin").stdout
    assert "guest build columns: 3.13-amd64 4.4-amd64 5.4-amd64 5.15-amd64 6.17-amd64" in out
    assert "module-build columns: 6.17-amd64-gnu" in out


def _fetch_without_pulling(tmp_path: Path, body: "bytes | None", sum_of: bytes):
    """Run fetch() under OTTO_KMODCOV_NO_PULL=1 with a curl that records being called."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "curl-calls"
    curl = bin_dir / "curl"
    curl.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\nexit 0\n')
    curl.chmod(0o755)
    dl = tmp_path / "dl"
    dl.mkdir()
    if body is not None:
        (dl / "x.deb").write_bytes(body)
    done = _sourced(
        'fetch "$1" "$2" "$3"',
        str(dl),
        "https://example.invalid/pool/x.deb",
        hashlib.sha256(sum_of).hexdigest(),
        path=f"{bin_dir}:/usr/bin:/bin",
        env={"OTTO_KMODCOV_NO_PULL": "1"},
    )
    return done, calls.exists()


def test_without_pulling_a_present_file_with_its_pin_is_used_and_nothing_is_downloaded(tmp_path):
    done, curled = _fetch_without_pulling(tmp_path, b"pinned", b"pinned")
    assert done.returncode == 0, done.stderr
    assert not curled


def test_without_pulling_an_absent_file_is_refused_and_nothing_is_downloaded(tmp_path):
    done, curled = _fetch_without_pulling(tmp_path, None, b"pinned")
    assert done.returncode != 0
    assert "x.deb" in done.stderr
    assert "OTTO_KMODCOV_NO_PULL" in done.stderr
    assert not curled


def test_without_pulling_a_present_file_that_is_not_its_pin_is_refused(tmp_path):
    done, curled = _fetch_without_pulling(tmp_path, b"other", b"pinned")
    assert done.returncode != 0
    assert "x.deb" in done.stderr
    assert not curled


# ---- 6.17-amd64-gnu: the 6.17 guests' module-build column -------------------------

GNU = "6.17-amd64-gnu"


def test_the_gnu_column_is_6_17_amd64_s_base_and_debs():
    for n in (2, 3, 4, 5):
        got = _sourced(f'column_field "$1" {n}', GNU).stdout
        assert got == _sourced(f'column_field "$1" {n}', "6.17-amd64").stdout, n
    ids = _sourced('base_ids_for "$1"', GNU).stdout
    assert ids == _sourced('base_ids_for "$1"', "6.17-amd64").stdout
    for fn in ("downloads_for", "context_pins_for", "packages_for"):
        got = _sourced(f'set -euo pipefail; {fn} "$1"', GNU)
        assert got.returncode == 0, got.stderr
        assert got.stdout, fn
        assert got.stdout == _sourced(f'{fn} "$1"', "6.17-amd64").stdout, fn
    tree = _sourced('set -euo pipefail; out=$(tree_pins_for "$1"); printf "[%s]" "$out"', GNU)
    assert tree.stdout == "[]"
    assert not (SCRIPT.parent / "kmodcov_guests" / "toolchains" / f"{GNU}.debs").exists()
    done = _sourced('column_ready "$1"', GNU)
    assert done.returncode == 0, done.stderr


def test_the_gnu_column_s_recipe_puts_the_gnu_layer_before_dpkg():
    text = _sourced('dockerfile_for "$1" ignored', GNU).stdout
    lines = text.splitlines()
    plain = _sourced('dockerfile_for "$1" ignored', "6.17-amd64").stdout.splitlines()
    assert lines[0] == plain[0]
    assert "FROM" not in text
    assert "apt-get" not in text
    layer = next(i for i, line in enumerate(lines) if "/usr/bin/gnuln" in line)
    assert "/usr/local/gnubin" in lines[layer]
    # absolute /usr/bin/<tool> paths (a `#!/usr/bin/env` line) bypass PATH: those links move too
    assert '/usr/lib/cargo/*) /usr/bin/gnuln -sf "$g" "/usr/bin/$t"' in lines[layer]
    assert any(line.startswith("ENV PATH=/usr/local/gnubin:") for line in lines[:layer])
    assert lines.index("dpkg -i /ctx/*.deb") > layer
    recipe = _sourced('recipe_for "$1"', GNU).stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{64}", recipe)
    assert recipe not in RECIPE_HASHES.values()


def test_the_gnu_column_is_not_a_make_kmodcov_column():
    assert GNU not in {row[0] for row in listed()}


def _gnu_docker(tmp_path: Path, smoke: str, previous: str = "") -> Path:
    """A docker that records every call; `docker wait` on the smoke container does *smoke*.

    ok: prints 0; fail: prints 1; hang: sleeps past any bound the test gives the smoke;
    nostart: the detached smoke run itself fails. `image inspect` prints *previous*.
    """
    calls = tmp_path / "calls"
    wait = {"ok": "echo 0", "fail": "echo 1", "hang": "sleep 30", "nostart": "echo 0"}[smoke]
    start = "exit 1" if smoke == "nostart" else "echo cid"
    (tmp_path / "docker").write_text(
        "#!/bin/sh\n" + _track(calls) + f""
        f'case "$1 $2" in "image inspect") echo "{previous}"; exit 0 ;; esac\n'
        f'case "$*" in *"/usr/bin/env true") {start}; exit 0 ;; esac\n'
        f'case "$1" in wait) {wait}; exit 0 ;; esac\nexit 0\n'
    )
    (tmp_path / "docker").chmod(0o755)
    return calls


def _build_gnu(tmp_path: Path, smoke: str, seconds: int = 5, previous: str = ""):
    calls = _gnu_docker(tmp_path, smoke, previous)
    done = _sourced(
        f'BASE_IDS=("{GNU}|{_BASE}|{_CONFIG}"); GNU_SMOKE_SECONDS={seconds}; '
        'build_amd64_image "$1" "$2" /ctx "$3"',
        GNU,
        "f" * 64,
        _BASE,
        path=f"{tmp_path}:/usr/bin:/bin",
        env={"OTTO_KMODCOV_NO_PULL": "1"},
    )
    return done, calls.read_text().splitlines()


_GNU_PATH = "/usr/local/gnubin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def _smoke_name(lines: "list[str]") -> str:
    (smoke,) = [line for line in lines if line.endswith("/usr/bin/env true")]
    assert re.fullmatch(
        r"run -d --name otto-kmodcov-smoke-\S+ " + _LABELS + r"--pull never --network none "
        rf"--platform linux/amd64 otto-kmodcov-kernel:{re.escape(GNU)}-tmp-[0-9a-f-]+ "
        r"/usr/bin/env true",
        smoke,
    ), smoke
    return smoke.split()[3]


def test_the_gnu_image_runs_the_layer_then_dpkg_then_the_check_with_no_registry_access(
    tmp_path,
):
    done, lines = _build_gnu(tmp_path, "ok")
    assert done.returncode == 0, done.stderr
    (run,) = [line for line in lines if line.startswith("run --name otto-kmodcov-build-")]
    head = (
        f"--pull never --network none --platform linux/amd64 -e PATH={_GNU_PATH} "
        f"-v /ctx:/ctx:ro {_BASE} sh -c "
    )
    assert head in run
    script = run.split(" sh -c ", 1)[1]
    gnuln = script.index("/usr/bin/gnuln")
    dpkg = script.index("dpkg -i /ctx/*.deb")
    check = script.index("still links to")
    assert gnuln < dpkg < check
    name = run.split()[2]
    (commit,) = [line for line in lines if line.startswith("commit ")]
    assert f"--change ENV PATH={_GNU_PATH} " in commit
    assert "--change LABEL otto.kmodcov.recipe=" + "f" * 64 in commit
    tmp = _tmp_tag(lines, GNU)
    assert commit.endswith(f"{name} {tmp}")
    smoke = _smoke_name(lines)
    after = lines[lines.index(f"rm {name}") + 1 :]
    assert after[1:] == [
        f"wait {smoke}",
        f"rm -f {smoke}",
        f"tag {tmp} otto-kmodcov-kernel:{GNU}",
        f"rmi {tmp}",
    ]
    assert not any(line.split()[0] in ("pull", "build", "buildx", "kill") for line in lines)


def test_a_gnu_image_whose_env_fails_is_not_kept(tmp_path):
    done, lines = _build_gnu(tmp_path, "fail")
    assert done.returncode == 1
    assert "/usr/bin/env true failed (exit 1)" in done.stderr
    smoke = _smoke_name(lines)
    tmp = _tmp_tag(lines, GNU)
    assert lines[-3:] == [f"wait {smoke}", f"rm -f {smoke}", f"rmi {tmp}"]
    assert not any(line.startswith("tag ") for line in lines)


def test_a_gnu_image_that_hangs_is_killed_by_name_and_not_kept(tmp_path):
    done, lines = _build_gnu(tmp_path, "hang", seconds=1)
    assert done.returncode == 1
    assert "the image hangs under emulation" in done.stderr
    smoke = _smoke_name(lines)
    assert lines[-4:] == [
        f"wait {smoke}",
        f"kill {smoke}",
        f"rm -f {smoke}",
        f"rmi {_tmp_tag(lines, GNU)}",
    ]


def test_a_smoke_that_cannot_start_is_removed_and_not_kept(tmp_path):
    done, lines = _build_gnu(tmp_path, "nostart")
    assert done.returncode == 1
    assert "could not start /usr/bin/env true" in done.stderr
    smoke = _smoke_name(lines)
    assert lines[-2:] == [f"rm -f {smoke}", f"rmi {_tmp_tag(lines, GNU)}"]
    assert not any(line.startswith("wait ") for line in lines)


def test_a_failed_smoke_leaves_the_shared_tag_and_its_image_alone(tmp_path):
    previous = "sha256:" + "9" * 64
    done, lines = _build_gnu(tmp_path, "fail", previous=previous)
    assert done.returncode == 1
    tmp = _tmp_tag(lines, GNU)
    assert [line for line in lines if line.startswith(("rmi ", "tag "))] == [f"rmi {tmp}"]


def test_a_failed_gnu_build_runs_no_smoke(tmp_path):
    calls = tmp_path / "calls"
    (tmp_path / "docker").write_text(
        "#!/bin/sh\n" + _track(calls) + 'case "$1" in run) exit 1 ;; esac\nexit 0\n'
    )
    (tmp_path / "docker").chmod(0o755)
    done = _sourced(
        f'BASE_IDS=("{GNU}|{_BASE}|{_CONFIG}"); build_amd64_image "$1" "$2" /ctx "$3"',
        GNU,
        "f" * 64,
        _BASE,
        path=f"{tmp_path}:/usr/bin:/bin",
    )
    assert done.returncode == 1
    lines = calls.read_text().splitlines()
    # No smoke, nothing tagged, nothing removed: the run never created its temporary tag.
    assert [line.split()[0] for line in lines] == ["run", "rm"]


# The layer and the check, run for real by sh on a stand-in root: every absolute path they
# name is moved under *root*, and gnu<tool>/Rust tools are stand-in files. What this cannot
# show is how the real tools behave under qemu-user; the real build measures that.


def _in_root(text: str, root: Path) -> str:
    return text.replace("/usr/", f"{root}/usr/")


def _stand_in_root(tmp_path: Path, *, gnu: bool = True, readlink: bool = True) -> Path:
    root = tmp_path / "root"
    usr_bin = root / "usr" / "bin"
    cargo = root / "usr" / "lib" / "cargo" / "bin" / "coreutils"
    usr_bin.mkdir(parents=True)
    cargo.mkdir(parents=True)
    for tool, real in (("gnumkdir", "mkdir"), ("gnuln", "ln")) + (
        (("gnureadlink", "readlink"),) if readlink else ()
    ):
        # A wrapper, not a link: a multi-call coreutils binary picks its tool by the
        # name it is run under and refuses one it does not know.
        (usr_bin / tool).write_text(
            f'#!/bin/sh\nexec {shutil.which(real, path="/usr/bin:/bin")} "$@"\n'
        )
        (usr_bin / tool).chmod(0o755)
    usr_sbin = root / "usr" / "sbin"
    usr_sbin.mkdir()
    for tool in ("ls", "env", "chroot", "b3sum"):  # b3sum has no GNU program
        (cargo / tool).write_text("rust\n")
        (usr_bin / tool).symlink_to(cargo / tool)
    if gnu:
        for tool in ("ls", "env"):
            (usr_bin / f"gnu{tool}").write_text("gnu\n")
        (usr_sbin / "gnuchroot").write_text("gnu\n")
    (usr_bin / "perl").write_text("not a link\n")
    return root


def _shell_var(name: str) -> str:
    return _sourced(f'printf %s "${name}"').stdout


def _run_sh(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin"},
    )


def test_the_layer_repoints_every_rust_link_and_the_check_then_passes(tmp_path):
    root = _stand_in_root(tmp_path)
    layer = _run_sh(_in_root(_shell_var("GNU_LAYER"), root))
    assert layer.returncode == 0, layer.stderr
    usr_bin = root / "usr" / "bin"
    for tool in ("ls", "env"):
        assert str((usr_bin / tool).readlink()) == str(usr_bin / f"gnu{tool}")
        assert str((root / "usr" / "local" / "gnubin" / tool).readlink()) == str(
            usr_bin / f"gnu{tool}"
        )
    sbin = root / "usr" / "sbin" / "gnuchroot"
    assert str((usr_bin / "chroot").readlink()) == str(sbin)
    assert str((root / "usr" / "local" / "gnubin" / "chroot").readlink()) == str(sbin)
    assert str((usr_bin / "b3sum").readlink()).startswith(f"{root}/usr/lib/cargo/")
    check = _run_sh(_in_root(_shell_var("GNU_CHECK"), root))
    assert check.returncode == 0, check.stderr


def test_the_check_names_a_rust_link_left_behind(tmp_path):
    root = _stand_in_root(tmp_path)
    check = _run_sh(_in_root(_shell_var("GNU_CHECK"), root))
    assert check.returncode == 1
    # the first Rust link not on the list; b3sum, listed, passes
    cargo = f"{root}/usr/lib/cargo/bin/coreutils"
    assert check.stderr == (
        f"{root}/usr/bin/chroot still links to {cargo}/chroot,"
        " a Rust tool that crashes or hangs under qemu-user and is not in GNU_RUST_ONLY\n"
    )


def test_the_check_refuses_a_rust_tool_neither_replaced_nor_listed(tmp_path):
    root = _stand_in_root(tmp_path)
    assert _run_sh(_in_root(_shell_var("GNU_LAYER"), root)).returncode == 0
    cargo = root / "usr" / "lib" / "cargo" / "bin" / "coreutils"
    (cargo / "relpath").write_text("rust\n")
    (root / "usr" / "bin" / "relpath").symlink_to(cargo / "relpath")
    check = _run_sh(_in_root(_shell_var("GNU_CHECK"), root))
    assert check.returncode == 1
    assert check.stderr == (
        f"{root}/usr/bin/relpath still links to {cargo}/relpath, a Rust tool that crashes or"
        " hangs under qemu-user and is not in GNU_RUST_ONLY\n"
    )


def test_the_rust_only_list_is_the_measured_one():
    assert _shell_var("GNU_RUST_ONLY").split() == [
        "b3sum",
        "hashsum",
        "sha3-224sum",
        "sha3-256sum",
        "sha3-384sum",
        "sha3-512sum",
        "sha3sum",
        "shake128sum",
        "shake256sum",
    ]


def test_the_layer_refuses_a_base_without_gnu_tools(tmp_path):
    root = _stand_in_root(tmp_path, gnu=False)
    for tool in ("gnumkdir", "gnuln", "gnureadlink"):  # its own helpers, out of its glob
        (root / "usr" / "bin" / tool).rename(root / "usr" / "bin" / tool.replace("gnu", "x"))
    layer = _run_sh(
        _in_root(_shell_var("GNU_LAYER"), root)
        .replace(f"{root}/usr/bin/gnumkdir", f"{root}/usr/bin/xmkdir")
        .replace(f"{root}/usr/bin/gnuln", f"{root}/usr/bin/xln")
        .replace(f"{root}/usr/bin/gnureadlink", f"{root}/usr/bin/xreadlink")
    )
    assert layer.returncode == 1
    assert f"no {root}/usr/bin/gnu<tool> or {root}/usr/sbin/gnu<tool> in the base" in (layer.stderr)
    assert not (root / "usr" / "local" / "gnubin" / "*").exists()


def test_the_layer_refuses_a_link_gnureadlink_cannot_read(tmp_path):
    root = _stand_in_root(tmp_path, readlink=False)
    layer = _run_sh(_in_root(_shell_var("GNU_LAYER"), root))
    assert layer.returncode == 1
    assert "gnureadlink failed on" in layer.stderr
    assert str((root / "usr" / "bin" / "env").readlink()).startswith(f"{root}/usr/lib/cargo/")


def _docker_recorder(bin_dir: Path, log: Path, inspect_rc: int) -> None:
    """A docker that logs its arguments; `container inspect` answers *inspect_rc*."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(
        f'#!/bin/sh\necho "$*" >> {log}\n'
        f'[ "$1 $2" = "container inspect" ] && exit {inspect_rc}\nexit 0\n'
    )
    stub.chmod(0o755)


def test_the_container_name_is_scoped_by_the_kernels_directory():
    names = []
    for root in ("/a/kernels", "/b/kernels"):
        done = _sourced('prep_container "$1"', "2.6.32", env={"OTTO_KMODCOV_KERNELS_DIR": root})
        assert done.returncode == 0, done.stderr
        digest = hashlib.sha256(root.encode()).hexdigest()[:12]
        assert done.stdout == f"otto-kmodcov-prep-{digest}-2.6.32\n"
        names.append(done.stdout)
    assert names[0] != names[1]


@pytest.mark.parametrize("left_over", [True, False])
def test_a_stale_prep_container_is_removed_before_the_run(tmp_path: Path, left_over: bool):
    log = tmp_path / "docker.log"
    _docker_recorder(tmp_path / "bin", log, 0 if left_over else 1)
    done = _sourced(
        'remove_stale_container "$1"',
        "otto-kmodcov-prep-x-2.6.32",
        path=f"{tmp_path / 'bin'}:/usr/bin:/bin",
    )
    assert done.returncode == 0, done.stderr
    calls = log.read_text().splitlines()
    assert calls[0] == "container inspect otto-kmodcov-prep-x-2.6.32"
    if left_over:
        assert calls[1:] == ["rm -f otto-kmodcov-prep-x-2.6.32"]
        assert "otto-kmodcov-prep-x-2.6.32" in done.stderr
        assert "stale" in done.stderr
    else:
        assert calls[1:] == []
        assert done.stderr == ""


def test_prepare_tree_removes_a_stale_container_just_before_its_run():
    text = SCRIPT.read_text(encoding="utf-8")
    body = text[text.index("prepare_tree() {") : text.index("\nfetch_pinned() {")]
    lines = body.splitlines()
    (run,) = [i for i, line in enumerate(lines) if "docker run" in line]
    assert 'remove_stale_container "$name"' in lines[run - 2]
    assert "mapfile -t labels < <(container_labels)" in lines[run - 1]
    assert '--name "$name"' in lines[run]


def _build_stub(tmp_path: Path, *, current: str, build_rc: int) -> Path:
    """A docker for build_image's `docker build` path: the shared tag carries recipe *current*.

    `image inspect` answers the label read with *current*, the id read with ``old-id`` before
    a tag and ``new-id`` after one; `build` exits *build_rc*.
    """
    calls = tmp_path / "calls"
    (tmp_path / "docker").write_text(
        "#!/bin/sh\n" + _track(calls) + ""
        'case "$*" in\n'
        "  build*)\n"
        + (
            f'    for a in "$@"; do [ "$prev" = -t ] && echo "$a" >> {calls}.tags; prev=$a; done\n'
            if build_rc == 0
            else ""
        )
        + f"    exit {build_rc} ;;\n"
        f'  *"otto.kmodcov.recipe"*) echo "{current}"; exit 0 ;;\n'
        f'  "image inspect"*) [ -e {tmp_path}/tagged ] && echo new-id || echo old-id; exit 0 ;;\n'
        f"  tag*) touch {tmp_path}/tagged ;;\n"
        "esac\nexit 0\n"
    )
    (tmp_path / "docker").chmod(0o755)
    return calls


def _docker_build_image(tmp_path: Path, *, build_rc: int):
    calls = _build_stub(tmp_path, current="stale", build_rc=build_rc)
    root = tmp_path / "k"
    (root / "5.4" / "_downloads").mkdir(parents=True)
    done = _sourced(
        f'ROOT={root}; context_pins_for() {{ :; }}; build_image "$1" "$2"',
        "5.4",
        "f" * 64,
        path=f"{tmp_path}:/usr/bin:/bin",
    )
    lines = calls.read_text().splitlines()
    (build,) = [line for line in lines if line.startswith("build ")]
    tmp = build.split(" -t ", 1)[1].split()[0]
    assert re.fullmatch(r"otto-kmodcov-kernel:5\.4-tmp-[0-9a-f-]+", tmp), tmp
    return done, lines, tmp


def test_a_failed_docker_build_removes_nothing_it_did_not_create(tmp_path):
    done, lines, _ = _docker_build_image(tmp_path, build_rc=1)
    assert done.returncode == 1
    assert [line for line in lines if line.startswith(("rmi ", "tag "))] == []


def test_an_interrupt_after_the_commit_removes_the_temporary_tag_this_run_created(tmp_path):
    calls = tmp_path / "calls"
    (tmp_path / "docker").write_text("#!/bin/sh\n" + _track(calls) + "exit 0\n")
    (tmp_path / "docker").chmod(0o755)
    done = _sourced(
        'begin_temp_tag 5.4; docker commit c "$TEMP_TAG"; echo "$TEMP_TAG"; kill -INT $$; '
        "echo survived",
        path=f"{tmp_path}:/usr/bin:/bin",
    )
    tag = done.stdout.splitlines()[0]
    assert "survived" not in done.stdout
    assert calls.read_text().splitlines() == [f"commit c {tag}", f"rmi {tag}"]


@pytest.mark.parametrize("signal", ["TERM", "INT"])
def test_a_signal_racing_the_commit_still_removes_the_temporary_tag(tmp_path, signal):
    """The stub signals its parent just before the commit returns success."""
    calls = tmp_path / "calls"
    (tmp_path / "docker").write_text(
        "#!/bin/sh\n" + _track(calls, commit_signal=signal) + "exit 0\n"
    )
    (tmp_path / "docker").chmod(0o755)
    done = _sourced(
        _with_base('build_amd64_image "$1" "$2" /ctx "$3"'),
        "5.4-amd64",
        "f" * 64,
        _BASE,
        path=f"{tmp_path}:/usr/bin:/bin",
        env={"OTTO_KMODCOV_NO_PULL": "1"},
    )
    assert done.returncode == 130
    lines = calls.read_text().splitlines()
    tmp = _tmp_tag(lines, "5.4-amd64")
    assert lines[-1] == f"rmi {tmp}"
    assert not (tmp_path / "calls.tags").read_text().strip()


def test_an_interrupt_before_anything_was_created_removes_nothing(tmp_path):
    calls = tmp_path / "calls"
    (tmp_path / "docker").write_text("#!/bin/sh\n" + _track(calls) + "exit 0\n")
    (tmp_path / "docker").chmod(0o755)
    _sourced("begin_temp_tag 5.4; kill -INT $$", path=f"{tmp_path}:/usr/bin:/bin")
    assert not calls.exists()


def test_temporary_tags_are_unique_per_call():
    done = _sourced('begin_temp_tag 5.4; a=$TEMP_TAG; begin_temp_tag 5.4; echo "$a $TEMP_TAG"')
    first, second = done.stdout.split()
    assert first != second


def test_an_image_s_inherited_run_labels_never_match_a_stop_filter(monkeypatch, tmp_path):
    """The commit empties both labels; the stop path filters on key=<non-empty value>."""
    import tests.e2e.cov._kmodcov_cells as cells

    monkeypatch.setattr(cells, "KERNELS_DIR", tmp_path / "kernels")
    neutral = _sourced('echo "$NEUTRAL_LABELS"').stdout.strip()
    assert neutral == "LABEL otto.kmodcov.run= otto.kmodcov.kernels="
    inherited = dict(kv.split("=", 1) for kv in neutral.split()[1:])
    for wanted in cells.run_labels("r-1"):
        key, value = wanted.split("=", 1)
        assert value
        assert inherited[key] != value


def test_a_stale_recipe_rebuild_promotes_then_retires_exactly_the_id_it_replaced(tmp_path):
    done, lines, tmp = _docker_build_image(tmp_path, build_rc=0)
    assert done.returncode == 0, done.stderr
    assert [line for line in lines if line.startswith(("rmi ", "tag "))] == [
        f"tag {tmp} otto-kmodcov-kernel:5.4",
        f"rmi {tmp}",
        "rmi old-id",
    ]


def test_every_container_carries_the_kernels_digest_and_the_callers_run(tmp_path):
    root = str(tmp_path / "kernels")
    done = _sourced(
        "container_labels", env={"OTTO_KMODCOV_KERNELS_DIR": root, "OTTO_KMODCOV_RUN": "r-1"}
    )
    digest = hashlib.sha256(root.encode()).hexdigest()[:12]
    assert done.stdout.splitlines() == [
        "--label",
        f"otto.kmodcov.kernels={digest}",
        "--label",
        "otto.kmodcov.run=r-1",
    ]
    text = SCRIPT.read_text(encoding="utf-8")
    # The script's own runs; the generated wrapper's `exec docker run` runs later, elsewhere.
    runs = [
        line
        for line in text.splitlines()
        if line.strip().startswith(("docker run", "if ! docker run"))
    ]
    assert len(runs) == 3, runs
    assert all('"${labels[@]}"' in line for line in runs), runs
