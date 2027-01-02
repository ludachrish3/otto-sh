"""The guest cells' compiler check, and the in-place trees a cell leaves as it found them.

A 32-bit column's CC is a command with a flag (``gcc-4.7 -m32``); the check asks it
word by word, as kbuild runs it, and refuses a compiler of another version. A cell
builds in project5's own trees; whatever it changed there, files and directories
alike, reads back as it was once the cell is over, on a failure too.
"""

import dataclasses
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

import tests.e2e.cov._kmodcov_cells as cells
import tests.e2e.cov._project5_build as build
from tests.e2e.cov import _kmodcov_override as override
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
    check_compiler(cell("kg2625-32/gcc"), _column("2.6.25-i386"))
    assert seen == [["gcc-4.7", "-m32", "--version"]]


def test_a_gcc_of_another_version_is_refused(monkeypatch):
    banner = "gcc-4.8 (Ubuntu 4.8.5-4ubuntu8) 4.8.5\n"
    monkeypatch.setattr(build, "run_in_column", _fake_run([], banner))
    with pytest.raises(AssertionError, match=r"4\.8\.5"):
        check_compiler(cell("kg2625-32/gcc"), _column("2.6.25-i386"))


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
        (build_dir / "toolchain").write_text("kg2625-64/gcc\n")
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
            (build_dir / "toolchain").write_text("kg2625-64/gcc\n")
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


# Bounded tree staging: a guest's build tree is on the dev VM only while its cells run.


class _Trees:
    """Stub provision and clear: a set of present trees, and every call in order."""

    def __init__(self, monkeypatch, tmp_path, present=(), fail=None, clear_fails=0):
        monkeypatch.setattr(cells, "KERNELS_DIR", tmp_path / "kernels")
        self.present = set(present)
        self.calls: "list[tuple[str, str]]" = []
        self.peak: "list[set[str]]" = []
        self.fail = fail
        self.clear_fails = clear_fails
        monkeypatch.setenv("OTTO_KMODCOV_STAGE_TREES", "1")
        monkeypatch.setattr(cells, "_tree_present", lambda tree: tree in self.present)
        monkeypatch.setattr(cells, "_provision_tree", self.provision)
        monkeypatch.setattr(cells, "_clear_tree", self.clear)

    def provision(self, tree):
        self.calls.append(("provision", tree))
        # A failing script may leave a half-unpacked tree behind.
        self.present.add(tree)
        self.peak.append(set(self.present))
        if self.fail is not None:
            raise self.fail

    def clear(self, tree):
        self.calls.append(("clear", tree))
        if self.clear_fails:
            self.clear_fails -= 1
            raise AssertionError(f"could not clear {tree}")
        self.present.discard(tree)


def test_a_stage_provisions_an_absent_tree_and_clears_it_after(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path)
    with cells.kmodcov_tree_stage("2.6.25-x86_64"):
        assert trees.calls == [("provision", "2.6.25-x86_64")]
        assert trees.present == {"2.6.25-x86_64"}
    assert trees.calls == [("provision", "2.6.25-x86_64"), ("clear", "2.6.25-x86_64")]
    assert trees.present == set()


@pytest.mark.parametrize("raised", [AssertionError("a test failed"), KeyboardInterrupt()])
def test_a_stage_clears_what_it_provisioned_on_a_failure_and_an_interrupt(
    monkeypatch, tmp_path, raised
):
    trees = _Trees(monkeypatch, tmp_path)
    with pytest.raises(type(raised)), cells.kmodcov_tree_stage("3.13-x86_64"):
        raise raised
    assert trees.calls == [("provision", "3.13-x86_64"), ("clear", "3.13-x86_64")]
    assert trees.present == set()


def test_a_tree_present_on_entry_is_kept_as_found(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path, present={"2.6.32-guest"})
    with pytest.raises(AssertionError), cells.kmodcov_tree_stage("2.6.32-guest"):
        raise AssertionError("a test failed")
    assert trees.calls == []
    assert trees.present == {"2.6.32-guest"}


def test_staging_off_touches_nothing(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path)
    monkeypatch.delenv("OTTO_KMODCOV_STAGE_TREES")
    with cells.kmodcov_tree_stage("4.4-x86_64"):
        pass
    stager = cells.TreeStager()
    stager.hold(["4.4-x86_64", "4.4-x86_64-gcov"])
    stager.release()
    assert trees.calls == []


def test_a_failed_provision_clears_the_partial_tree_and_never_enters(monkeypatch, tmp_path):
    trees = _Trees(
        monkeypatch, tmp_path, fail=AssertionError("provisioning 5.4-x86_64 failed: no space")
    )
    entered = []
    with pytest.raises(AssertionError, match="no space"), cells.kmodcov_tree_stage("5.4-x86_64"):
        entered.append(True)
    assert entered == []
    assert trees.calls == [("provision", "5.4-x86_64"), ("clear", "5.4-x86_64")]
    assert trees.present == set()


def test_an_interrupted_provision_clears_the_partial_tree(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path, fail=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt), cells.kmodcov_tree_stage("5.4-x86_64"):
        pass
    assert trees.calls == [("provision", "5.4-x86_64"), ("clear", "5.4-x86_64")]


def test_a_pair_stage_holds_base_and_twin_and_clears_both(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path, present={"5.15-x86_64"})
    with cells.kmodcov_tree_stage("5.15-x86_64", "5.15-x86_64-gcov"):
        assert trees.present == {"5.15-x86_64", "5.15-x86_64-gcov"}
    # The base was there on entry: kept as found; only the twin goes.
    assert trees.calls == [("provision", "5.15-x86_64-gcov"), ("clear", "5.15-x86_64-gcov")]
    assert trees.present == {"5.15-x86_64"}


def _script(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "provision.sh"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(0o755)
    return script


def test_the_script_runs_for_the_one_tree_with_no_pull_honoured(monkeypatch, tmp_path):
    seen = tmp_path / "seen"
    monkeypatch.setattr(
        cells,
        "PROVISION_SCRIPT",
        _script(tmp_path, f'echo "$* $OTTO_KMODCOV_NO_PULL $OTTO_KMODCOV_KERNELS_DIR" >> {seen}\n'),
    )
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    cells._provision_tree("6.17-x86_64")
    cells._clear_tree("6.17-x86_64")
    assert seen.read_text().splitlines() == [
        f"6.17-x86_64 1 {cells.KERNELS_DIR}",
        f"--clear-trees 6.17-x86_64 1 {cells.KERNELS_DIR}",
    ]


def test_a_failing_script_surfaces_its_output(monkeypatch, tmp_path):
    monkeypatch.setattr(
        cells,
        "PROVISION_SCRIPT",
        _script(tmp_path, "echo fetching\necho 'no space left' >&2\nexit 3\n"),
    )
    with pytest.raises(AssertionError) as caught:
        cells._provision_tree("4.4-x86_64")
    message = str(caught.value)
    assert "exited 3" in message
    assert "fetching" in message
    assert "no space left" in message


def test_a_script_past_its_bound_is_stopped_and_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(
        cells, "PROVISION_SCRIPT", _script(tmp_path, "echo started\nsleep 30 &\nsleep 30\n")
    )
    monkeypatch.setattr(cells, "PROVISION_TIMEOUT_S", 0.5)
    began = time.monotonic()
    with pytest.raises(AssertionError, match=r"did not finish within 0\.5 s") as caught:
        cells._provision_tree("4.4-x86_64")
    # The script's children go with it: none holds its output open past the bound.
    assert time.monotonic() - began < 10
    assert "started" in str(caught.value)


def test_a_timed_out_provision_clears_the_partial_tree(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path, fail=AssertionError("did not finish within 1800 s"))
    with (
        pytest.raises(AssertionError, match="did not finish"),
        cells.kmodcov_tree_stage("4.4-x86_64"),
    ):
        pass
    assert trees.calls == [("provision", "4.4-x86_64"), ("clear", "4.4-x86_64")]


def test_a_stager_keeps_a_shared_tree_and_switches_the_rest(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path)
    stager = cells.TreeStager()
    stager.hold(["5.4-x86_64"])  # the gcc cell
    stager.hold(["5.4-x86_64"])  # the clang cell: the same staging
    stager.hold(["5.4-x86_64", "5.4-x86_64-gcov"])  # the methods pair
    stager.hold(["5.15-x86_64"])  # the next guest
    stager.release()
    assert trees.calls == [
        ("provision", "5.4-x86_64"),
        ("provision", "5.4-x86_64-gcov"),
        ("clear", "5.4-x86_64"),
        ("clear", "5.4-x86_64-gcov"),
        ("provision", "5.15-x86_64"),
        ("clear", "5.15-x86_64"),
    ]
    assert trees.present == set()


def test_a_stager_never_clears_a_tree_it_found(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path, present={"2.6.16-i386"})
    stager = cells.TreeStager()
    stager.hold(["2.6.16-i386"])
    stager.hold(["2.6.25-i386"])
    stager.release()
    assert trees.calls == [("provision", "2.6.25-i386"), ("clear", "2.6.25-i386")]
    assert trees.present == {"2.6.16-i386"}


def test_a_stager_clears_a_partial_tree_when_its_provision_is_interrupted(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path, fail=KeyboardInterrupt())
    stager = cells.TreeStager()
    with pytest.raises(KeyboardInterrupt):
        stager.hold(["3.13-x86_64"])
    stager.release()
    assert trees.calls == [("provision", "3.13-x86_64"), ("clear", "3.13-x86_64")]


def test_a_second_staging_lane_on_the_same_kernels_directory_is_refused(monkeypatch, tmp_path):
    _Trees(monkeypatch, tmp_path)
    first = cells.TreeStager()
    with pytest.raises(AssertionError, match="another staging lane") as caught:
        cells.TreeStager()
    assert str(tmp_path / "kernels" / ".kmodcov-stage.lock") in str(caught.value)
    first.release()
    cells.TreeStager().release()


def test_the_lock_is_released_after_a_failed_release(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path, clear_fails=1)
    first = cells.TreeStager()
    first.hold(["4.4-x86_64"])
    with pytest.raises(AssertionError, match="could not clear"):
        first.release()
    cells.TreeStager().release()
    assert trees.present == {"4.4-x86_64"}


def test_staging_off_takes_no_lock(monkeypatch, tmp_path):
    _Trees(monkeypatch, tmp_path)
    monkeypatch.delenv("OTTO_KMODCOV_STAGE_TREES")
    first = cells.TreeStager()
    cells.TreeStager()
    first.release()
    assert not (tmp_path / "kernels").exists()


def test_a_tree_whose_clear_failed_stays_held_and_release_retries_it(monkeypatch, tmp_path):
    trees = _Trees(monkeypatch, tmp_path, clear_fails=1)
    stager = cells.TreeStager()
    stager.hold(["5.4-x86_64"])
    with pytest.raises(AssertionError, match=r"could not clear 5\.4-x86_64"):
        stager.hold(["5.15-x86_64"])
    stager.release()
    assert trees.calls == [
        ("provision", "5.4-x86_64"),
        ("clear", "5.4-x86_64"),
        ("clear", "5.4-x86_64"),
    ]
    assert trees.present == set()


def test_an_interrupt_stays_an_interrupt_when_the_clear_fails(monkeypatch, tmp_path, capsys):
    trees = _Trees(monkeypatch, tmp_path, clear_fails=1)
    with pytest.raises(KeyboardInterrupt), cells.kmodcov_tree_stage("3.13-x86_64"):
        raise KeyboardInterrupt
    assert "could not clear 3.13-x86_64" in capsys.readouterr().err
    assert trees.calls == [("provision", "3.13-x86_64"), ("clear", "3.13-x86_64")]


def test_a_failed_provision_keeps_its_error_when_the_clear_fails(monkeypatch, tmp_path, capsys):
    _Trees(monkeypatch, tmp_path, fail=AssertionError("no space"), clear_fails=1)
    with pytest.raises(AssertionError, match="no space"), cells.kmodcov_tree_stage("3.13-x86_64"):
        pass
    assert "could not clear 3.13-x86_64" in capsys.readouterr().err


def test_a_clear_failure_after_a_passing_body_fails(monkeypatch, tmp_path):
    _Trees(monkeypatch, tmp_path, clear_fails=1)
    with (
        pytest.raises(AssertionError, match=r"could not clear 3\.13-x86_64"),
        cells.kmodcov_tree_stage("3.13-x86_64"),
    ):
        pass


@pytest.mark.parametrize("contents", ["unstamped", "stamped without modpost"])
def test_a_present_but_invalid_tree_is_refused_by_name_and_never_touched(
    monkeypatch, tmp_path, contents
):
    """A real directory the stager did not make: refused, its sentinel kept on every path."""
    real_present = cells._tree_present
    trees = _Trees(monkeypatch, tmp_path)
    monkeypatch.setattr(cells, "_tree_present", real_present)
    column = cells._tree_column("4.4-x86_64")
    column.tree.mkdir(parents=True)
    sentinel = column.tree / "sentinel"
    sentinel.write_text("mine")
    if contents == "stamped without modpost":
        (column.tree / "include" / "config").mkdir(parents=True)
        (column.tree / "include" / "config" / "kernel.release").write_text("4.4.0\n")
        column.stamp.write_text("4.4.0 guest abc\n")
    with (
        pytest.raises(AssertionError, match=re.escape(str(column.tree))),
        cells.kmodcov_tree_stage("4.4-x86_64"),
    ):
        pass
    stager = cells.TreeStager()
    with pytest.raises(AssertionError, match=re.escape(str(column.tree))):
        stager.hold(["4.4-x86_64"])
    stager.release()
    assert trees.calls == []
    assert sentinel.read_text() == "mine"


@pytest.mark.parametrize("staging", ["on", "off"])
def test_a_guest_tree_of_another_pin_is_refused_with_staging_on_or_off(
    monkeypatch, tmp_path, staging
):
    """A complete tree found in place is no shortcut past the pin: refused, never touched."""
    real_present = cells._tree_present
    trees = _Trees(monkeypatch, tmp_path)
    monkeypatch.setattr(cells, "_tree_present", real_present)
    column = cells._tree_column("4.4-x86_64")
    for name in ("include/config/kernel.release", "scripts/mod/modpost"):
        (column.tree / name).parent.mkdir(parents=True)
        (column.tree / name).write_text("4.4.302\n")
    column.stamp.write_text(f"4.4.302 guest {'0' * 64}\n")
    if staging == "off":
        monkeypatch.delenv("OTTO_KMODCOV_STAGE_TREES")

    stager = cells.TreeStager()

    def refused_at() -> None:
        # Staging, the stager itself refuses it; not staging, the stager looks at nothing
        # and the cell's own build column does.
        stager.hold(["4.4-x86_64"])
        assert staging == "off", "the stager took a tree of another pin as found"
        cells.guest_column("kg44-64")

    with pytest.raises(
        AssertionError, match=r"provision_kmodcov_kernels\.sh 4\.4-x86_64"
    ) as caught:
        refused_at()
    stager.release()
    message = str(caught.value)
    assert "0" * 64 in message
    # Cleared, the tree is staged from the pin: a way out only where trees are staged.
    clear = "scripts/provision_kmodcov_kernels.sh --clear-trees 4.4-x86_64"
    assert (clear in message) is (staging == "on")
    assert trees.calls == []
    assert column.tree.is_dir()


def test_an_absent_tree_with_staging_off_names_the_switch(monkeypatch):
    monkeypatch.delenv("OTTO_KMODCOV_STAGE_TREES", raising=False)
    monkeypatch.setattr(cells, "tree_prepared", lambda column: False)
    with pytest.raises(AssertionError, match="OTTO_KMODCOV_STAGE_TREES=1"):
        cells.guest_column("kg2625-64")


def test_a_stopped_script_is_termed_then_killed_and_its_containers_removed(monkeypatch, tmp_path):
    """On the bound: TERM to the group, a grace, KILL, the run's own containers removed, cleared."""
    real_provision = cells._provision_tree
    trees = _Trees(monkeypatch, tmp_path)
    monkeypatch.setattr(cells, "_provision_tree", real_provision)
    seen = tmp_path / "run-id"
    script = tmp_path / "provision.sh"
    script.write_text(f"#!/bin/sh\ntrap '' TERM\necho \"$OTTO_KMODCOV_RUN\" > {seen}\nsleep 30\n")
    script.chmod(0o755)
    monkeypatch.setattr(cells, "PROVISION_SCRIPT", script)
    monkeypatch.setattr(cells, "PROVISION_TIMEOUT_S", 0.5)
    monkeypatch.setattr(cells, "STOP_GRACE_S", 0.5)
    real_kill = cells._kill_group

    def kill(pid, sig):
        trees.calls.append(("signal", sig.name))
        real_kill(pid, sig)

    monkeypatch.setattr(cells, "_kill_group", kill)
    monkeypatch.setattr(
        cells, "_remove_run_containers", lambda run: trees.calls.append(("rm by run", run))
    )
    with (
        pytest.raises(AssertionError, match="did not finish"),
        cells.kmodcov_tree_stage("4.4-x86_64"),
    ):
        pass
    run = seen.read_text().strip()
    assert run
    assert trees.calls == [
        ("signal", "SIGTERM"),
        ("signal", "SIGKILL"),
        ("rm by run", run),
        ("clear", "4.4-x86_64"),
    ]


def test_a_tree_another_run_holds_is_never_recorded_or_cleared(monkeypatch, tmp_path):
    """The script gave up on the tree's lock: the tree is the other run's, whatever is there."""
    real_provision, real_clear = cells._provision_tree, cells._clear_tree
    _Trees(monkeypatch, tmp_path)
    monkeypatch.setattr(cells, "_provision_tree", real_provision)
    monkeypatch.setattr(cells, "_clear_tree", real_clear)
    calls = tmp_path / "calls"
    script = _script(tmp_path, f'echo "$*" >> {calls}\necho "could not lock it" >&2\nexit 75\n')
    monkeypatch.setattr(cells, "PROVISION_SCRIPT", script)
    lock = tmp_path / "kernels" / ".tree-4.4-x86_64.lock"
    stager = cells.TreeStager()
    with pytest.raises(cells.TreeLockedError, match=re.escape(str(lock))) as caught:
        stager.hold(["4.4-x86_64"])
    assert "could not lock it" in str(caught.value)
    assert stager._provisioned == []
    stager.release()
    assert calls.read_text().splitlines() == ["4.4-x86_64"], "no --clear-trees"


def test_the_run_containers_are_found_by_both_labels_only(monkeypatch, tmp_path):
    monkeypatch.setattr(cells, "KERNELS_DIR", tmp_path / "kernels")
    calls = tmp_path / "calls"
    (tmp_path / "docker").write_text(
        f'#!/bin/sh\necho "$@" >> {calls}\n[ "$1" = ps ] && echo c1 && echo c2\nexit 0\n'
    )
    (tmp_path / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    cells._remove_run_containers("r-1")
    digest = cells.kernels_digest()
    assert calls.read_text().splitlines() == [
        f"ps -aq --filter label=otto.kmodcov.kernels={digest} --filter label=otto.kmodcov.run=r-1",
        "rm -f c1 c2",
    ]


def test_the_prep_container_name_matches_the_scripts(monkeypatch, tmp_path):
    monkeypatch.setattr(cells, "KERNELS_DIR", tmp_path / "kernels")
    done = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; prep_container 4.4-x86_64',
            "bash",
            str(cells.PROVISION_SCRIPT),
        ],
        env={"PATH": "/usr/bin:/bin", "OTTO_KMODCOV_KERNELS_DIR": str(tmp_path / "kernels")},
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout == cells.prep_container("4.4-x86_64") + "\n"


def test_the_missing_tree_hint_names_the_switch_only_with_staging_off(monkeypatch):
    monkeypatch.delenv("OTTO_KMODCOV_STAGE_TREES", raising=False)
    assert "OTTO_KMODCOV_STAGE_TREES=1" in cells.missing_tree_hint()
    monkeypatch.setenv("OTTO_KMODCOV_STAGE_TREES", "1")
    assert cells.missing_tree_hint() == ""


@pytest.mark.parametrize("guest", ["kg54-64", "kg54-64-gcov"])
def test_a_custom_kernels_directory_moves_the_gcc_reader_in_the_overlay_and_the_cell(
    monkeypatch, tmp_path, guest
):
    kernels = tmp_path / "elsewhere" / "kernels"
    monkeypatch.setattr(cells, "KERNELS_DIR", kernels)
    from tests._fixtures.kmodcov_toolchain import gcov_wrapper_path

    reader = str(gcov_wrapper_path(guest, kernels))
    assert reader.startswith(str(kernels))
    cells.cell_overlay(tmp_path / "overlays", guest)
    lab = json.loads((tmp_path / "overlays" / "kmodcov_cell_lab.json").read_text())
    (element,) = [e for e in lab["elements"] if e["name"] == guest]
    assert {h["toolchain"]["gcov"] for h in element["hosts"]} == {reader}
    if guest == "kg54-64":
        assert cells.cell("kg54-64/gcc").gcov == [reader]


@pytest.mark.parametrize("tree", sorted(build.GUEST_TREES))
def test_a_module_built_without_a_makefile_names_its_compiler(tree, tmp_path):
    """The kernel's own Makefile assigns CC, so one in the environment changes nothing.

    The 2.6.16 container has no plain ``gcc`` at all.
    """
    column = build.kernel_column(tree, kernels_dir=tmp_path, cross_kdir=tmp_path)
    argv = cells._kbuild_argv(column, tmp_path / "module")
    assert f"CC={column.cc}" in argv
    assert column.kmakeflags in argv
    assert argv[-1] == "modules"


def test_a_lane_told_to_end_still_cleans_up():
    cleaned = []

    def lane() -> None:
        with cells.told_to_end_cleans_up():
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)
            finally:
                cleaned.append("the guest")

    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt):
        lane()
    assert cleaned == ["the guest"]
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.fixture
def scripted(monkeypatch, tmp_path):
    """A kernel tree with the fault injector, and every command a build would have run."""
    tree = tmp_path / "linux"
    (tree / "include" / "linux").mkdir(parents=True)
    (tree / "include" / "linux" / "vermagic.h").write_text('#define VERMAGIC_STRING "gcc-"\n')
    (tree / ".config").write_text("CONFIG_FAULT_INJECTION=y\n")
    column = dataclasses.replace(_column("2.6.16-i386"), tree=tree)
    ran: "list[list[str]]" = []

    def run(argv, **kwargs):
        ran.append(argv)
        said = "2.6.16.62 SMP\n" if argv[0] == "modinfo" else ""
        return subprocess.CompletedProcess(argv, 0, said, "")

    monkeypatch.setattr(cells, "_column", lambda c: column)
    monkeypatch.setattr(cells, "kernel_release", lambda tree: "2.6.16.62")
    monkeypatch.setattr(cells.subprocess, "run", run)
    monkeypatch.setattr(cells, "_run", lambda column, argv, **kwargs: ran.append(argv) or "")
    return ran


LOADED = cells.ResidentLibrary(Path("/cell/otto_kmodcov.ko"), None, "2.6.16.62 SMP gcc-4.7")


def _value(argv: "list[str]", option: str) -> str:
    return argv[argv.index(option) + 1]


def test_the_override_library_of_a_clang_cell_is_built_by_the_script(scripted, tmp_path):
    """The gcc-built one has none of the symbols a Clang-built module needs."""
    ko = cells.build_override_library(cell("kg2616-32/clang21"), LOADED, tmp_path)
    script, asked = scripted
    staged = tmp_path / "override"
    assert script[0] == str(cells.NOKBUILD)
    assert _value(script, "--lib") == str(staged)
    assert _value(script, "--vermagic") == LOADED.vermagic
    at = script.index("--local")
    assert script[at : at + 4] == override.nokbuild_options(staged)
    assert ko == Path(_value(script, "--out")) / "otto_kmodcov.ko"
    assert ko.is_relative_to(tmp_path)
    assert asked == ["modinfo", "-F", "vermagic", str(ko)]


def test_the_override_library_of_a_gcc_cell_is_built_by_kbuild_as_ever(scripted, tmp_path):
    ko = cells.build_override_library(cell("kg2616-32/gcc"), LOADED, tmp_path)
    script, _ = scripted
    out = tmp_path / "override_build"
    assert script == [str(tmp_path / "override" / "build.sh"), str(out), "2.6.16.62"]
    assert ko == out / "lib" / "otto_kmodcov.ko"


def test_a_clang_cells_demo_can_fail_its_registration_where_the_kernel_can(scripted, tmp_path):
    c = cell("kg2616-32/clang21")
    cells.build_consumer(c, LOADED, build.DEMO_SRC, out=tmp_path)
    cells.build_consumer(c, LOADED, build.DEMO2_SRC, out=tmp_path)
    demo, demo2 = scripted
    assert _value(demo, "--lib") == str(cells.KMODCOV)
    assert _value(demo, "--no-coverage").endswith("/fault_injection/demo_fail.c")
    assert _value(demo, "--cflag").startswith("demo_main.c:-D")
    assert not {"--no-coverage", "--cflag", "--local"} & set(demo2)


@pytest.mark.parametrize(
    ("has", "missing"),
    [
        ("cov_dir:charp\nfail_register:int\nfail_nth:uint\n", None),
        ("cov_dir:charp\nfail_register:int\n", "fail_nth"),
        ("cov_dir:charp\n", "fail_register, fail_nth"),
    ],
)
def test_a_module_without_a_parameter_the_scenario_sets_is_refused(monkeypatch, has, missing):
    """From 3.13 on, such a load passes with nothing made to fail."""
    monkeypatch.setattr(cells, "_modinfo", lambda field, ko: {"parmtype": has}[field])
    wanted = ("fail_register", "fail_nth")
    if missing is None:
        cells.check_parameters(Path("demo.ko"), wanted)
        return
    with pytest.raises(AssertionError, match=rf"demo\.ko has no parameter {missing}$"):
        cells.check_parameters(Path("demo.ko"), wanted)
    cells.check_parameters(Path("demo.ko"), ())


@pytest.mark.parametrize("compiler", ["gcc", "clang21"])
@pytest.mark.parametrize("route", ["kbuild", "nokbuild"])
def test_every_build_goes_the_way_the_routes_table_names(monkeypatch, tmp_path, route, compiler):
    """Whatever the compiler is: another one through kbuild would need no other change."""

    class Took(Exception):  # noqa: N818 -- no error, the way a build went
        pass

    def took(name: str):
        def stand_in(*args, **kwargs):
            raise Took(name)

        return stand_in

    monkeypatch.setattr(cells, "_column", lambda c: _column(c.kernel_id))
    monkeypatch.setattr(cells, "_vermagic_to_give", lambda column, library: library.vermagic)
    monkeypatch.setattr(cells, "kernel_release", lambda tree: "5.4.302")
    monkeypatch.setattr(cells, "check_compiler", lambda c, column: None)
    monkeypatch.setattr(cells, "NOKBUILD_OUT", tmp_path / "nokbuild")
    monkeypatch.setattr(cells, "BUILD", tmp_path / "build")
    monkeypatch.setattr(cells, "stage_override_library", lambda library, to: to)
    for name, way in {
        "_build_clang_cell": "nokbuild",
        "_nokbuild": "nokbuild",
        "_nokbuild_control": "nokbuild",
        "_gcc_demo": "kbuild",
        "_run": "kbuild",
    }.items():
        monkeypatch.setattr(cells, name, took(way))
    c = dataclasses.replace(cell(f"kg54-64/{compiler}"), route=route)
    library = cells.ResidentLibrary(tmp_path / "otto_kmodcov.ko", None, "5.4.302 SMP")
    other = {"kbuild": "nokbuild", "nokbuild": "kbuild"}[route]
    for build_it, way in (
        (lambda: cells.build_cell(c, tmp_path), route),
        (lambda: cells.build_override_library(c, library, tmp_path), route),
        (lambda: cells.build_consumer(c, library, build.DEMO_SRC, out=tmp_path / "o"), route),
        # A cell's control is the demo built the other way.
        (lambda: cells.control_demo(c, _column(c.kernel_id), tmp_path, vermagic="v"), other),
    ):
        with pytest.raises(Took, match=f"^{way}$"):
            build_it()
