"""The ``registered`` sub-cache is due a rebuild once a declared list, or a file it imports, moves.

A list that fails to load drops its project, and every name it registers, so
each list is one of ``registered``'s inputs
(:func:`otto.config.subcache_builders.registered_input_paths`): the file each
seam's list is read from, each project's ``.otto/`` (its mtime moves when a
default list file appears or goes), and every file a ``.jsonnet`` list's
render may read — the project's ``.otto/lib`` and the ``[declared]`` import
paths, walked, so a file added under a root moves its directory's mtime.
``.otto/`` itself is not an import root, so the coverage store is never
walked, and a write there moves no input.

Every test records the inputs as the builder does (their stat triples) and
asks the refresher's own check (:func:`otto.subcache.moved_input`) (#2118).
"""

import os
from pathlib import Path

import pytest

from otto.config.completion_tree import stat_triple
from otto.config.project import Project
from otto.config.subcache_builders import registered_input_paths
from otto.subcache import moved_input
from tests._fixtures.project_scaffold import make_project

_PRODUCTS = (
    "local boards = import 'boards.libsonnet';\n"
    "local tag = import 'tag.libsonnet';\n"
    "[{name: 'fw', kind: 'shell', variant: b + tag} for b in boards]\n"
)


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    """A private OTTO_HOME, so the cache file is this test's own."""
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))


def _project_root(tmp_path: Path, *, products: str | None = _PRODUCTS) -> Path:
    """A products list importing ``boards`` from ``.otto/lib`` and ``tag`` from ``jsonnet``."""
    root = tmp_path / "sut"
    make_project(
        root,
        extra='[declared]\nimport_paths = ["jsonnet"]\n',
        files={
            ".otto/lib/boards.libsonnet": "['rev1', 'rev2']\n",
            "jsonnet/tag.libsonnet": "''\n",
        },
    )
    if products is not None:
        (root / ".otto" / "products.jsonnet").write_text(products)
    return root


def _rewrite(path: Path, text: str) -> None:
    """Write *text* to *path* and move its mtime well past the stored one."""
    before = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(text)
    os.utime(path, ns=(before + 2_000_000_000, before + 2_000_000_000))


_STORED: "dict[Path, list]" = {}
"""Each project root's recorded inputs, as the builder recorded them."""


def _written(root: Path) -> None:
    """Record ``registered``'s inputs for the project at *root*, and prove none moved yet."""
    _STORED[root] = [stat_triple(path) for path in registered_input_paths([Project(root=root)])]
    assert moved_input(_STORED[root]) is None


def _is_stale(root: Path) -> bool:
    """Whether the refresher's check finds a recorded input moved."""
    return moved_input(_STORED.pop(root)) is not None


def test_the_inputs_hold_the_declared_files_and_dot_otto_and_nothing_in_the_store(tmp_path):
    root = _project_root(tmp_path)
    store = root / ".otto" / "coverage" / "manual"
    store.mkdir(parents=True)
    (store / "capture.gcda").write_bytes(b"gcda")
    inputs = set(registered_input_paths([Project(root=root)]))
    otto_dir = root / ".otto"
    assert {
        otto_dir,
        otto_dir / "products.jsonnet",
        otto_dir / "lib",
        otto_dir / "lib" / "boards.libsonnet",
        root / "jsonnet",
        root / "jsonnet" / "tag.libsonnet",
    } <= inputs
    assert not [path for path in inputs if path.is_relative_to(otto_dir / "coverage")]


def test_a_competing_products_json_moves_dot_otto(tmp_path):
    """Two declarations refuse the project; the new file moves ``.otto/``'s mtime."""
    root = _project_root(tmp_path)
    _written(root)
    otto_dir = root / ".otto"
    before = otto_dir.stat().st_mtime_ns
    (otto_dir / "products.json").write_text("[]\n")
    os.utime(otto_dir, ns=(before + 2_000_000_000, before + 2_000_000_000))
    assert _is_stale(root)


def test_editing_the_products_list_makes_the_entry_stale(tmp_path):
    root = _project_root(tmp_path)
    _written(root)
    _rewrite(root / ".otto" / "products.jsonnet", _PRODUCTS + "// edited\n")
    assert _is_stale(root)


@pytest.mark.parametrize("imported", [".otto/lib/boards.libsonnet", "jsonnet/tag.libsonnet"])
def test_editing_an_imported_libsonnet_makes_the_entry_stale(tmp_path, imported):
    """Both import roots key the entry: the default ``.otto/lib`` and a ``[declared]`` path."""
    root = _project_root(tmp_path)
    _written(root)
    _rewrite(root / imported, "['rev3']\n")
    assert _is_stale(root)


def test_a_coverage_write_under_dot_otto_leaves_the_entry_fresh(tmp_path):
    """``.otto/`` itself is not an import root, so the coverage store is never walked.

    The store exists when the entry is written, as it does after a first
    capture.
    """
    root = _project_root(tmp_path)
    store = root / ".otto" / "coverage" / "manual"
    store.mkdir(parents=True)
    _written(root)
    (store / "capture.gcda").write_bytes(b"gcda")
    coverage = root / ".otto" / "coverage"
    for directory in (store, coverage):
        before = directory.stat().st_mtime_ns
        os.utime(directory, ns=(before + 2_000_000_000, before + 2_000_000_000))
    assert not _is_stale(root)


def test_creating_dot_otto_lib_makes_the_entry_stale(tmp_path):
    """The default import root appearing after the write is seen: it was stored as missing."""
    root = tmp_path / "sut"
    make_project(root)
    (root / ".otto" / "products.jsonnet").write_text("[]\n")
    _written(root)
    otto_dir = root / ".otto"
    before = otto_dir.stat().st_mtime_ns
    (otto_dir / "lib").mkdir()
    os.utime(otto_dir, ns=(before + 2_000_000_000, before + 2_000_000_000))
    assert _is_stale(root)


def test_adding_an_import_candidate_makes_the_entry_stale(tmp_path):
    """A new file under an import root may shadow a served one: its directory's mtime moves."""
    root = _project_root(tmp_path)
    _written(root)
    jsonnet = root / "jsonnet"
    before = jsonnet.stat().st_mtime_ns
    (jsonnet / "extra.libsonnet").write_text("{}\n")
    os.utime(jsonnet, ns=(before + 2_000_000_000, before + 2_000_000_000))
    assert _is_stale(root)


def test_creating_the_products_list_makes_the_entry_stale(tmp_path):
    root = _project_root(tmp_path, products=None)
    _written(root)
    _rewrite(root / ".otto" / "products.jsonnet", _PRODUCTS)
    assert _is_stale(root)


def test_deleting_the_products_list_makes_the_entry_stale(tmp_path):
    root = _project_root(tmp_path)
    _written(root)
    (root / ".otto" / "products.jsonnet").unlink()
    assert _is_stale(root)


def test_an_override_list_keys_the_entry(tmp_path):
    """A ``[declared]`` override path is a static key: editing it makes the entry stale."""
    root = tmp_path / "sut"
    make_project(
        root,
        extra='[declared]\ndev_tools = "lists/tools.json"\n',
        files={"lists/tools.json": "[]\n"},
    )
    _written(root)
    _rewrite(root / "lists" / "tools.json", '[{"name": "gdb", "kind": "shell"}]\n')
    assert _is_stale(root)


def test_two_jsonnet_lists_walk_the_import_roots_once(tmp_path, monkeypatch):
    """The writer walks a project's roots once, for both of its ``.jsonnet`` lists."""
    from otto.config.cache_sections import declared_dependency_paths
    from otto.templating import freshness

    root = _project_root(tmp_path)
    (root / ".otto" / "dev_tools.jsonnet").write_text("[]\n")
    real = freshness.rendering_dependencies
    walked: list[list[Path]] = []

    def counted(*, entries, roots):
        walked.append(list(entries))
        return real(entries=entries, roots=roots)

    monkeypatch.setattr(freshness, "rendering_dependencies", counted)
    paths = declared_dependency_paths([Project(root=root)])
    lists = [root / ".otto" / "products.jsonnet", root / ".otto" / "dev_tools.jsonnet"]
    assert walked == [lists]
    assert paths[:2] == lists
    assert root / ".otto" / "lib" / "boards.libsonnet" in paths


@pytest.mark.parametrize("builder", ["build_projects", "build_docker_decl", "build_labs_hosts"])
def test_every_record_over_the_loaded_projects_observes_what_decides_them(
    tmp_path, monkeypatch, builder
):
    """A list edited in place to fail drops its project: each such record must see the edit,
    and the ``.otto/`` directory whose entries decide a default list (#2171)."""
    from types import SimpleNamespace

    from otto.config import subcache_builders

    root = _project_root(tmp_path)
    project = Project(root=root)
    observed: list[Path] = []
    monkeypatch.setattr(
        subcache_builders, "_observed", lambda _ctx, paths: observed.extend(paths) or []
    )
    ctx = SimpleNamespace(projects=[project], errors=[])

    getattr(subcache_builders, builder)(ctx)

    assert set(subcache_builders.discovery_paths([project])) <= set(observed)
    assert {root / ".otto", root / ".otto" / "products.jsonnet"} <= set(observed)


def test_a_failed_list_names_the_settings_that_select_it(tmp_path):
    from types import SimpleNamespace

    from otto.config.subcache_builders import failure_inputs

    root = _project_root(tmp_path)
    error = SimpleNamespace(root=str(root), source=".otto/products.jsonnet")
    ctx = SimpleNamespace(projects=[Project(root=root)], errors=[error])
    assert set(failure_inputs(ctx)) == {
        root / ".otto" / "products.jsonnet",
        root / ".otto" / "settings.toml",
    }
