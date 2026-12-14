"""scripts/provision_kmodcov_kernels.sh: the pin table the kmodcov build columns stand on.

Only the parts a machine with neither docker nor the network can check: the
usage text (``--help`` and an unknown flag), ``--list`` (its shape, that it
agrees with the Makefile default, and that it needs no tool), the refusal of
an unknown id, the refusal of a missing tool before anything is fetched, the
remedy named for a rotted pin, and the binfmt check 2.6.32 needs before any
network fetch. The provisioning itself is dev-VM work and is proven by
`make kmodcov` building against what it left behind.
"""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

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
