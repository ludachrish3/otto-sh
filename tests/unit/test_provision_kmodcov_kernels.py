"""scripts/provision_kmodcov_kernels.sh: the pin table the kmodcov build columns stand on.

Only the parts a machine with neither docker nor the network can check: the
usage text (``--help`` and an unknown flag), ``--list`` (its shape, that it
agrees with the Makefile default, and that it needs no tool), the refusal of
an unknown id, the refusal of a missing tool before anything is fetched, the
remedy named for a rotted pin, and the binfmt check 2.6.32 needs before any
network fetch. The provisioning itself is dev-VM work and is proven by
`make kmodcov` building against what it left behind.
"""

import hashlib
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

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


def test_list_prints_id_image_compiler_and_tree_per_line():
    for row in listed():
        kernel_id, image, cc, tree = row[:4]
        if kernel_id in GUEST_TREES:
            assert len(row) == 6, row
            assert image == "otto-kmodcov-kernel:2.6.32", row
        else:
            assert len(row) == 4, row
            assert image == f"otto-kmodcov-kernel:{kernel_id}", row
        assert cc.startswith("gcc"), row
        assert not tree.startswith("/"), f"{tree} is not relative to <id>/"


def test_list_names_the_guest_tree_ids():
    """Each guest tree's row: id, the 2.6.32 image, gcc 4.7, the tree, kbuild's ARCH, and
    where its bytes are pinned."""
    rows = {row[0]: row for row in listed()}
    for kernel_id, (gid, arch) in GUEST_TREES.items():
        assert rows[kernel_id] == [
            kernel_id,
            "otto-kmodcov-kernel:2.6.32",
            "gcc-4.7",
            f"{gid}-buildtree",
            arch,
            "kmodcov_guest_pins.json",
        ]


def test_list_ids_equal_the_makefile_default_minus_the_cross_build():
    assert [row[0] for row in listed()] == [k for k in makefile_kernel_ids() if k != CROSS]


def test_the_2_6_32_column_builds_with_gcc_4_7_and_the_headers_columns_with_the_release_gcc():
    by_id = {row[0]: row for row in listed()}
    assert by_id["2.6.32"][2] == "gcc-4.7"
    assert by_id["2.6.32"][3] == "src/linux-2.6.32.71"
    for kernel_id, row in by_id.items():
        if kernel_id != "2.6.32" and kernel_id not in GUEST_TREES:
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
    return bin_dir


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
    keep = kernels / "clang-21" / "usr"
    keep.mkdir(parents=True)
    result, _ = _guest_run(tmp_path, "--clear-trees", "2.6.16-i386", "2.6.32-guest")
    assert result.returncode == 0, result.stderr
    for kernel_id, (gid, _arch) in GUEST_TREES.items():
        gone = kernel_id in ("2.6.16-i386", "2.6.32-guest")
        assert (kernels / kernel_id / f"{gid}-buildtree").exists() is not gone, kernel_id
        assert (kernels / kernel_id / f".prepared-{gid}-buildtree").exists() is not gone
    assert keep.is_dir(), "clang 21 is tooling, never cleared with the trees"
    refused, _ = _guest_run(tmp_path, "--clear-trees", "3.13")
    assert refused.returncode == 1
    assert "3.13" in refused.stderr


def _clang_run(tmp_path: Path, *, clang_exit: int, libs: bool) -> subprocess.CompletedProcess:
    """Provision 2.6.25-x86_64 with every clang deb fetched and unpacked by a fake dpkg."""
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
        'mkdir -p "$3/usr/lib/aarch64-linux-gnu"\n'
        f"printf '#!/bin/sh\\nexit {clang_exit}\\n' > \"$3/usr/lib/llvm-21/bin/clang\"\n"
        + ('touch "$3/usr/lib/aarch64-linux-gnu/libLLVM.so.21.1"\n' if libs else "")
        + 'chmod 755 "$3/usr/lib/llvm-21/bin/clang"\n'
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


def test_an_unpacked_clang_that_does_not_run_is_refused(tmp_path: Path):
    result = _clang_run(tmp_path, clang_exit=127, libs=True)
    assert result.returncode == 1, result.stderr
    assert "the unpacked clang does not run" in result.stderr, result.stderr
    assert not (tmp_path / "kernels" / ".prepared-clang-21").exists()


def test_clang_packages_without_their_libraries_are_refused(tmp_path: Path):
    """No lib*.so.21.1 under the triplet directory: a clear refusal, never a dangling link."""
    result = _clang_run(tmp_path, clang_exit=0, libs=False)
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
}
AMD64 = ["3.13-amd64", "4.4-amd64", "5.4-amd64", "5.15-amd64", "6.17-amd64"]


def test_every_guest_build_column_is_mirrored():
    for column in AMD64:
        done = _sourced('column_ready "$1"', column)
        assert done.returncode == 0, done.stderr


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
        f'#!/bin/sh\necho "$@" >> {calls}\n'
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


_RUN = re.compile(
    r"run --name (otto-kmodcov-build-5\.4-amd64-\S+) --pull never --network none "
    r"--platform linux/amd64 -v /ctx:/ctx:ro (\S+) sh -c dpkg -i /ctx/\*\.deb"
)


def test_the_amd64_image_is_built_from_the_base_id_with_no_registry_access(tmp_path):
    _docker_stub(tmp_path, _BASE)
    done, lines = _build_amd64(tmp_path)
    assert done.returncode == 0, done.stderr
    (m,) = [m for m in map(_RUN.fullmatch, lines) if m]
    name = m.group(1)
    assert m.group(2) == _BASE
    assert (
        f"commit --change LABEL otto.kmodcov.recipe={'f' * 64} {name} otto-kmodcov-kernel:5.4-amd64"
    ) in lines
    assert lines[-1] == f"rm {name}"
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
        f'#!/bin/sh\necho "$@" >> {calls}\n[ "$1" = run ] && exit 3\nexit 0\n'
    )
    (tmp_path / "docker").chmod(0o755)
    done, lines = _build_amd64(tmp_path)
    assert done.returncode != 0
    assert not any(line.startswith("commit ") for line in lines)
    (m,) = [m for m in map(_RUN.fullmatch, lines) if m]
    assert lines[-1] == f"rm {m.group(1)}"


def _pull_stub(tmp_path: Path, pulled_id: str) -> Path:
    """A docker whose first `image inspect` finds nothing and whose later ones find *pulled_id*."""
    calls = tmp_path / "calls"
    (tmp_path / "docker").write_text(
        f'#!/bin/sh\necho "$@" >> {calls}\n'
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
    done = subprocess.run(
        ["/bin/bash", str(SCRIPT), "2.6.16-x86_64"],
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
    assert "install qemu-user-static" in done.stderr


def test_usage_names_the_guest_build_columns():
    out = _run(["--help"], path="/usr/bin:/bin").stdout
    assert "guest build columns: 3.13-amd64 4.4-amd64 5.4-amd64 5.15-amd64 6.17-amd64" in out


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
