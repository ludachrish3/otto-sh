"""project1's product tree is built in a private copy, never where it is checked in (#1924).

The failure these pin was a bed one: ``TestPollutedBuildTree`` ran ``make
clean all`` in ``tests/project1/product`` while another xdist group's ``otto
test`` scanned that tree's artifact, and the other run's counter clear then
refused a product it had just collected from. What is shown here, without a
lab, is the half that decides it: a build through
:mod:`tests._fixtures.product_tree` leaves the checked-in tree's files and
their modification times as they were, the copy is a project otto reads its
product from, and a build in a watched tree is reported by the session guard.
"""

import subprocess
from pathlib import Path

import pytest
import tomli

from otto.config.project import Project
from otto.host.product import scan_for_instrumentation
from otto.models.settings import DeclaredEntrySpec
from tests import conftest as root_conftest
from tests._fixtures import product_tree
from tests._fixtures.paths import BED_LAB_DIR, CUSTOM_HOSTS_DIR
from tests._fixtures.product_tree import (
    SHARED_PRODUCT_DIR,
    SHARED_PRODUCT_PROJECT,
    declared_product,
    make_product,
    private_product_project,
    product_artifact,
    product_build_dir,
    tree_change,
    tree_fingerprint,
)
from tests._fixtures.project_scaffold import copy_sample_project, make_project


def _times(root: Path) -> dict[str, int]:
    """The modification time of *root* and of everything under it, by relative path."""
    return {
        str(path.relative_to(root)): path.stat().st_mtime_ns for path in (root, *root.rglob("*"))
    }


def test_a_rebuild_in_the_copy_leaves_the_checked_in_tree_untouched(tmp_path):
    """The polluted-tree fixture's own steps: build, then ``clean all``, in a copy."""
    bytes_before = tree_fingerprint(SHARED_PRODUCT_DIR)
    times_before = _times(SHARED_PRODUCT_DIR)

    project = private_product_project(tmp_path / "project1")
    first = make_product(project, "all").read_bytes()
    rebuilt = make_product(project, "clean", "all").read_bytes()

    # The rebuild is a real one: a new build carries a new gcov stamp.
    assert rebuilt != first
    assert tree_fingerprint(SHARED_PRODUCT_DIR) == bytes_before
    # The directory's own time is in the map, so a file made and removed shows too.
    assert _times(SHARED_PRODUCT_DIR) == times_before


def test_the_copy_is_the_tree_otto_reads_the_product_from(tmp_path):
    """The report finds the build tree through the entry, relative to the project root."""
    project = private_product_project(tmp_path / "project1")
    artifact = make_product(project, "all")

    entry = DeclaredEntrySpec.model_validate(declared_product(project)).to_runtime(
        owner="project1", base_dir=project, seam="products"
    )
    assert entry.base_dir / entry.params["artifact"] == artifact
    assert entry.base_dir / entry.params["build_root"] == product_build_dir(project)
    assert artifact.is_relative_to(tmp_path)
    assert scan_for_instrumentation(artifact) is True
    # The counters are named by the directory of the build, which is the copy's.
    built = artifact.read_bytes()
    assert str(product_build_dir(project)).encode() in built
    assert str(SHARED_PRODUCT_DIR).encode() not in built


def test_the_copy_is_project1_with_its_outside_paths_made_absolute(tmp_path):
    project = private_product_project(tmp_path / "project1")
    ours = Project(root=project).settings
    theirs = tomli.loads((SHARED_PRODUCT_PROJECT / ".otto" / "settings.toml").read_text())

    assert ours["libs"] == ["pylib", str(CUSTOM_HOSTS_DIR)]
    assert ours["lab"]["sources"][0]["paths"] == [str(BED_LAB_DIR)]
    for key in ("name", "tests", "init", "products", "coverage", "docker"):
        assert ours[key] == theirs[key], key
    # The suite that deploys the product finds the tree beside itself.
    assert (project / "tests" / "test_coverage_product.py").is_file()


def test_the_copy_starts_unbuilt_when_its_source_carries_a_build(tmp_path, monkeypatch):
    """A binary copied across would name its counters by the tree it was built in."""
    built_source = private_product_project(tmp_path / "source" / "project1")
    make_product(built_source, "all")
    monkeypatch.setattr(product_tree, "SHARED_PRODUCT_PROJECT", built_source)

    project = private_product_project(tmp_path / "copy" / "project1")

    assert sorted(p.name for p in product_build_dir(project).iterdir()) == [
        "Makefile",
        "main.c",
        "math_ops.c",
        "math_ops.h",
    ]
    assert not product_artifact(project).exists()


def test_a_build_in_the_checked_in_tree_is_refused():
    before = tree_fingerprint(SHARED_PRODUCT_DIR)
    with pytest.raises(ValueError, match="checked-in product tree"):
        make_product(SHARED_PRODUCT_PROJECT, "clean", "all")
    assert tree_fingerprint(SHARED_PRODUCT_DIR) == before


def test_an_outside_path_that_is_not_on_disk_is_refused(tmp_path):
    source = make_project(tmp_path / "source", extra='libs = ["../nowhere"]\n')
    with pytest.raises(ValueError, match="nowhere"):
        copy_sample_project(source, tmp_path / "copy", absolute_outside_paths=True)


def test_a_copy_keeps_its_outside_paths_unless_asked(tmp_path):
    (tmp_path / "beside").mkdir()
    source = make_project(tmp_path / "source", extra='libs = ["../beside", "inside"]\n')

    kept = copy_sample_project(source, tmp_path / "kept")
    moved = copy_sample_project(source, tmp_path / "deep" / "moved", absolute_outside_paths=True)

    assert Project(root=kept).settings["libs"] == ["../beside", "inside"]
    assert Project(root=moved).settings["libs"] == [str(tmp_path / "beside"), "inside"]


# ---------------------------------------------------------------------------
# The session guard
# ---------------------------------------------------------------------------


def test_an_untouched_tree_reports_no_change(tmp_path):
    project = private_product_project(tmp_path / "project1")
    tree = product_build_dir(project)
    assert tree_change(tree_fingerprint(tree), tree_fingerprint(tree), root=tree) is None


def test_the_guard_names_what_a_build_and_a_rebuild_did(tmp_path):
    """The defect's own command, ``make clean all`` in a tree a reader watches."""
    project = private_product_project(tmp_path / "project1")
    tree = product_build_dir(project)
    unbuilt = tree_fingerprint(tree)

    make_product(project, "all")
    built = tree_fingerprint(tree)
    first_build = tree_change(unbuilt, built, root=tree)
    assert first_build is not None
    assert "added: product" in first_build
    assert str(tree) in first_build
    assert "private_product_project" in first_build  # the remedy

    make_product(project, "clean", "all")
    rebuild = tree_change(built, tree_fingerprint(tree), root=tree)
    assert rebuild is not None
    assert "rewritten: product" in rebuild

    make_product(project, "clean")
    cleaned = tree_change(built, tree_fingerprint(tree), root=tree)
    assert cleaned is not None
    assert "removed: product" in cleaned


def _guard(monkeypatch, tree: Path):
    """The root conftest's session guard as a generator, watching *tree*."""
    monkeypatch.setattr(product_tree, "SHARED_PRODUCT_DIR", tree)
    return root_conftest._shared_product_tree_is_left_as_found._get_wrapped_function()()


def test_the_session_guard_fails_the_worker_when_the_watched_tree_is_built_in(
    tmp_path, monkeypatch
):
    tree = product_build_dir(private_product_project(tmp_path / "project1"))
    guard = _guard(monkeypatch, tree)
    next(guard)

    # The spelling the defect had: a bare make in the tree the session watches
    # (make_product refuses that tree, so it cannot be the writer here).
    subprocess.run(["make", "-C", str(tree), "clean", "all"], check=True, capture_output=True)

    with pytest.raises(pytest.fail.Exception, match="changed while this worker ran"):
        next(guard)


def test_the_session_guard_passes_when_the_watched_tree_is_only_read(tmp_path, monkeypatch):
    project = private_product_project(tmp_path / "project1")
    make_product(project, "all")
    guard = _guard(monkeypatch, product_build_dir(project))
    next(guard)

    assert scan_for_instrumentation(product_artifact(project)) is True

    with pytest.raises(StopIteration):
        next(guard)
