"""project1's product build tree: read-only where it is checked in, built in a private copy.

``tests/project1/product`` is one directory that every xdist worker reads.
Whether its product is instrumented is decided on the otto machine, by a scan
of the built artifact in that directory, and the artifact is the file a suite
deploys. A test that builds there changes what every other worker's
``otto test`` reads: a ``make clean all`` under another group's run takes the
artifact away between that run's two scans, and its counter clear after the
run then refuses a product it collected from a moment before (#1924).

So no test builds in the checked-in tree:

- :func:`private_product_project` hands a test its own copy of the project,
  and :func:`make_product` builds in it. The copy is a whole project, so the
  suite that deploys the product (``tests/test_coverage_product.py``, which
  finds the tree beside itself) and otto's report (which finds it through the
  ``[[products]]`` entry, relative to the project root) both read the copy.
- :func:`tree_fingerprint` and :func:`tree_change` are the session guard
  (``tests/conftest.py``, ``_shared_product_tree_is_left_as_found``): the
  checked-in tree's files hold the same bytes when a worker ends as when it
  started. It reads the files and asks nothing of how a writer was spelled,
  so it also catches an ``otto`` child that builds through the suite.

This module imports nothing from otto, as :mod:`tests._fixtures.project_scaffold`
does not, so the root conftest can import it before the product.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import tomli

from tests._fixtures.gitrepo import TmpGitRepo
from tests._fixtures.paths import default_project_root
from tests._fixtures.project_scaffold import copy_sample_project

SHARED_PRODUCT_PROJECT = Path(default_project_root())
"""The checked-in ``tests/project1``: its product tree is never built in by a test."""

PRODUCT_NAME = "product"
"""project1's ``[[products]]`` entry for the sample C product."""


def declared_product(project: Path) -> dict[str, str]:
    """*project*'s ``[[products]]`` entry for :data:`PRODUCT_NAME`, as its settings write it."""
    settings = tomli.loads((project / ".otto" / "settings.toml").read_text())
    return next(e for e in settings["products"] if e["name"] == PRODUCT_NAME)


def product_build_dir(project: Path) -> Path:
    """Where *project* builds its product: the ``build_root`` its entry declares.

    Read from the project's own ``settings.toml``, the declaration otto's
    report and ``GCOV_PREFIX_STRIP`` count from, and not restated here.
    """
    return project / declared_product(project)["build_root"]


def product_artifact(project: Path) -> Path:
    """The built file *project*'s entry declares: what the scan reads and a suite deploys."""
    return project / declared_product(project)["artifact"]


SHARED_PRODUCT_DIR = product_build_dir(SHARED_PRODUCT_PROJECT)
"""The checked-in product tree, ``tests/project1/product``."""


def make_product(project: Path, *goals: str) -> Path:
    """Run ``make GOALS`` in *project*'s product tree and return the artifact's path.

    THE way a test builds the product. *project* is a copy from
    :func:`private_product_project`; the checked-in project is refused, since
    a build there is what this module exists to prevent.
    """
    build_dir = product_build_dir(project)
    if build_dir.resolve() == SHARED_PRODUCT_DIR.resolve():
        raise ValueError(
            f"{build_dir} is the checked-in product tree, which every xdist worker reads: "
            "build a copy (tests._fixtures.product_tree.private_product_project)"
        )
    subprocess.run(["make", "-C", str(build_dir), *goals], check=True, capture_output=True)
    return product_artifact(project)


def private_product_project(dst: Path) -> Path:
    """Copy project1 to *dst*, with its product tree unbuilt, and return *dst*.

    The copy is the whole project under the same name, so it has the same
    products, suites, instructions and lab as ``tests/project1``; the two
    paths its settings name outside the project are made absolute
    (:func:`~tests._fixtures.project_scaffold.copy_sample_project`).

    Its tree starts with no build outputs, whatever a hand-run build left in
    the checked-in one: a compiled product names its counter files by the
    directory it was built in, so a copied binary would write them under the
    checked-in tree's path, not the one otto counts ``GCOV_PREFIX_STRIP`` from
    for the copy. ``make clean`` is the Makefile's own list of what a build
    writes.

    The copy is its own git repository with one commit, and clean after a
    build. ``otto test --cov`` records the commit the counters were collected
    at (``git rev-parse HEAD`` in the project root) before it writes any
    ``capture.json``, and anchors each capture to the sources' blobs there;
    ``tests/project1`` gets both from otto's own checkout, and a bare copy
    under the temporary directory has neither, so its collection fails with
    the counters fetched and nothing captured (lab ticket 359). The build's
    outputs are excluded as the checkout's ``.gitignore`` excludes them
    there, so a built copy is not a tree with uncommitted changes.
    """
    project = copy_sample_project(SHARED_PRODUCT_PROJECT, dst, absolute_outside_paths=True)
    make_product(project, "clean")
    git_repo = TmpGitRepo(project)
    artifact = product_artifact(project).relative_to(project).as_posix()
    exclude = project / ".git" / "info" / "exclude"
    exclude.write_text("".join(f"{line}\n" for line in (f"/{artifact}", *_UNTRACKED)))
    git_repo.commit("project1, as checked in")
    return project


_UNTRACKED = ("*.gcno", "*.gcda", "__pycache__/")
"""What a build and a run leave in the copy besides the artifact: gcov's notes
and counter files, and Python's bytecode. Ignored in otto's checkout too."""


def tree_fingerprint(root: Path) -> dict[str, str]:
    """Each file under *root*, by path relative to it, with the SHA-256 of its bytes.

    A file that goes away between the listing and the read (a build running
    under the reader) is left out, so it shows as removed in :func:`tree_change`.
    """
    fingerprint: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        digest = _digest(path)
        if digest is not None:
            fingerprint[str(path.relative_to(root))] = digest
    return fingerprint


def _digest(path: Path) -> str | None:
    """The SHA-256 of *path*'s bytes, or ``None`` when it is not a file that can be read."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except OSError:
        return None


def tree_change(before: dict[str, str], after: dict[str, str], *, root: Path) -> str | None:
    """What changed under *root* between two fingerprints, as a failure message, or ``None``."""
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    rewritten = sorted(name for name in before.keys() & after.keys() if before[name] != after[name])
    if not (added or removed or rewritten):
        return None
    changes = [
        f"{label}: {', '.join(names)}"
        for label, names in (("added", added), ("removed", removed), ("rewritten", rewritten))
        if names
    ]
    return (
        f"{root} changed while this worker ran ({'; '.join(changes)}). Every xdist worker "
        "reads that tree, and `otto test` decides from its built artifact whether the product "
        "is instrumented, so a test that builds there breaks runs in other groups (#1924). "
        "Build a copy instead: tests._fixtures.product_tree.private_product_project(tmp) "
        "and make_product(project, ...). The writer may be a test on another worker."
    )
