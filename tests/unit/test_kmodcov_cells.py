"""The guest cells' compiler check, and the in-place trees a cell leaves as it found them.

A 32-bit column's CC is a command with a flag (``gcc-4.7 -m32``); the check asks it
word by word, as kbuild runs it, and refuses a compiler of another version. A cell
builds in project5's own trees; whatever it changed there, files and directories
alike, reads back as it was once the cell is over, on a failure too.
"""

import os
import shutil
from pathlib import Path

import pytest

import tests.e2e.cov._kmodcov_cells as cells
import tests.e2e.cov._project5_build as build
from tests.e2e.cov._kmodcov_cells import cell, check_compiler, trees_kept_as_found
from tests.e2e.cov._project5_build import snapshot_tree

pytestmark = pytest.mark.interpreter_agnostic

KERNELS = Path("/nonexistent-kernels")


def _fake_run(seen: "list[list[str]]", banner: str):
    def run(column, argv, **kwargs):
        seen.append(argv)

        class Done:
            stdout = banner

        return Done()

    return run


def _column(kernel_id: str) -> build.KernelColumn:
    return build.kernel_column(kernel_id, kernels_dir=KERNELS, cross_kdir=Path("/nonexistent"))


def test_a_32_bit_gcc_cell_asks_its_cc_with_flags_word_by_word(monkeypatch):
    seen: "list[list[str]]" = []
    banner = "gcc-4.7 (Ubuntu/Linaro 4.7.3-2ubuntu1~12.04) 4.7.3\n"
    monkeypatch.setattr(build, "run_in_column", _fake_run(seen, banner))
    check_compiler(cell("kg2625-32/gcc47"), _column("2.6.25-i386"))
    assert seen == [["gcc-4.7", "-m32", "--version"]]


def test_a_gcc_of_another_version_is_refused(monkeypatch):
    banner = "gcc-4.8 (Ubuntu 4.8.5-4ubuntu8) 4.8.5\n"
    monkeypatch.setattr(build, "run_in_column", _fake_run([], banner))
    with pytest.raises(AssertionError, match=r"4\.8\.5"):
        check_compiler(cell("kg2625-32/gcc47"), _column("2.6.25-i386"))


def _tree(root: Path) -> Path:
    """A small in-place tree: a source, a stale build output, an empty and a nested directory."""
    (root / "lib").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "demo.c").write_text("int demo;\n")
    (root / "lib" / "otto_kmodcov.ko").write_bytes(b"\x7fELF aarch64")
    (root / ".tmp_versions").mkdir()
    (root / ".tmp_versions" / "demo.mod").write_text("demo.ko\n")
    return root


def test_trees_read_back_as_found_after_a_cell_changed_them(tmp_path):
    trees = [_tree(tmp_path / "demo"), tmp_path / "build"]  # the second absent at first
    before = [snapshot_tree(t) for t in trees[:1]]
    with trees_kept_as_found(trees, tmp_path / "backup"):
        demo, build_dir = trees
        (demo / "lib" / "otto_kmodcov.ko").write_bytes(b"\x7fELF x86_64, a longer one")
        (demo / "demo.o").write_bytes(b"object")  # a file that did not exist before
        shutil.rmtree(demo / ".tmp_versions")  # a directory that did
        (demo / "nokbuild" / "otto_kmod_demo").mkdir(parents=True)  # one that did not
        (demo / "nokbuild" / "otto_kmod_demo" / "demo_main.gcno").write_bytes(b"notes")
        (demo / "empty").rmdir()
        build_dir.mkdir()
        (build_dir / "toolchain").write_text("kg2625-64/gcc47\n")
    assert [snapshot_tree(t) for t in trees[:1]] == before
    assert (trees[0] / "empty").is_dir()
    assert (trees[0] / "lib" / "otto_kmodcov.ko").read_bytes() == b"\x7fELF aarch64"
    assert not trees[1].exists()


def _a_cell_whose_build_fails(demo: Path, backup: Path) -> None:
    with trees_kept_as_found([demo], backup):
        (demo / "demo.c").write_text("int demo; /* touched */\n")
        (demo / "otto_kmod_demo.ko").write_bytes(b"\x7fELF x86_64")
        raise AssertionError("the build failed")


def test_trees_read_back_as_found_when_the_cell_fails(tmp_path):
    demo = _tree(tmp_path / "demo")
    before = snapshot_tree(demo)
    with pytest.raises(AssertionError, match="the build failed"):
        _a_cell_whose_build_fails(demo, tmp_path / "backup")
    assert snapshot_tree(demo) == before
    assert (demo / "demo.c").read_text() == "int demo;\n"


def test_a_file_rewritten_with_its_old_size_and_mtime_is_still_restored(tmp_path):
    demo = _tree(tmp_path / "demo")
    ko = demo / "lib" / "otto_kmodcov.ko"
    found = ko.stat()
    with trees_kept_as_found([demo], tmp_path / "backup"):
        ko.write_bytes(b"\x7fELF x86_64!")  # the same length
        os.utime(ko, ns=(found.st_atime_ns, found.st_mtime_ns))
    assert ko.read_bytes() == b"\x7fELF aarch64"


def _a_cell_that_writes(trees: "list[Path]", path: Path, backup: Path) -> None:
    with trees_kept_as_found(trees, backup):
        path.write_bytes(b"\x7fELF x86_64")


def test_a_failed_restore_of_one_tree_still_restores_the_others(tmp_path, monkeypatch):
    first, second = _tree(tmp_path / "first"), _tree(tmp_path / "second")
    before = snapshot_tree(second)
    real = cells._put_back

    def put_back(tree: Path, copy: Path) -> None:
        if tree == first:
            raise OSError("the first tree could not be restored")
        real(tree, copy)

    monkeypatch.setattr(cells, "_put_back", put_back)
    with pytest.raises(OSError, match="the first tree could not be restored"):
        _a_cell_that_writes([first, second], second / "otto_kmod_demo.ko", tmp_path / "backup")
    assert snapshot_tree(second) == before


def test_a_tree_absent_at_first_that_cannot_be_removed_is_reported(tmp_path, monkeypatch):
    build_dir = tmp_path / "build"

    def rmtree(path, *args, ignore_errors=False, **kwargs):
        # As shutil.rmtree does when asked to: an error it may ignore, it ignores.
        if not ignore_errors:
            raise PermissionError(f"cannot remove {path}")

    def a_cell_that_builds() -> None:
        with trees_kept_as_found([build_dir], tmp_path / "backup"):
            build_dir.mkdir()
            (build_dir / "toolchain").write_text("kg2625-64/gcc47\n")
            monkeypatch.setattr(cells.shutil, "rmtree", rmtree)

    with pytest.raises(PermissionError, match="cannot remove"):
        a_cell_that_builds()


def test_a_tree_root_that_became_a_link_is_refused_and_its_target_left_alone(tmp_path):
    demo = _tree(tmp_path / "demo")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("not the cell's\n")

    def a_cell_that_swaps_the_root() -> None:
        with trees_kept_as_found([demo], tmp_path / "backup"):
            shutil.rmtree(demo)
            demo.symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(AssertionError, match="is a link"):
        a_cell_that_swaps_the_root()
    assert (elsewhere / "keep.txt").read_text() == "not the cell's\n"
