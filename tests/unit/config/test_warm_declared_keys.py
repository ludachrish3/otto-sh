"""The names cache entry is stale once a declared list file, or a file it imports, changes.

A list that fails to load drops its project, and every name it registers, from
the ``names`` payload, so each list keys it. The key set has two halves. The static half, recomputed
on every warm read, is cheap: the file each seam's list is read from. A
reader has just discovered its projects, and discovery's one listing of
``.otto/`` makes every default list file present a source or refuses its
project, so a new, deleted or competing file changes the key set with no stat
of ``.otto/``. Only the shim, which never discovers, stats ``.otto/`` (its
mtime moves when a list file appears or goes).
The writer half is every file a ``.jsonnet`` list's render may read — the
project's ``.otto/lib`` and the ``[declared]`` import paths, walked — computed
once by the cache writer and stored beside the entry, so a warm read stats it
and never walks. The rest of ``.otto/`` is not walked: what otto writes into
the coverage store never makes the entry stale.

Every test drives the real stale check (:func:`completion_cache.read_sections`)
against an entry the real writer stored (#2118).
"""

import os
from pathlib import Path

import pytest

import otto.config.completion_cache as cc
from otto.config.cache_sections import write_section
from otto.config.project import Project
from tests._fixtures.project_scaffold import make_project

_PAYLOAD = {"instructions": [], "hosts": ["dut"]}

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


def _written(root: Path) -> None:
    """Store a fresh names entry for the project at *root*, and prove it is served."""
    write_section([Project(root=root)], "names", _PAYLOAD)
    assert cc.read_sections([Project(root=root)], ["names"]) == {"names": _PAYLOAD}


def _is_stale(root: Path, project: "Project | None" = None) -> bool:
    """Whether the real stale check refuses the stored entry, for a fresh process's project."""
    return cc.read_sections([project or Project(root=root)], ["names"]) is None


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


def test_a_competing_products_json_makes_the_entry_stale(tmp_path, monkeypatch):
    """Two declarations refuse the project: a fresh discovery drops it, so the entry is not served.

    Written and read through the real discovery, as a fresh process reads it:
    the reader needs no stat of ``.otto/`` to see the competing file.
    """
    from otto import bootstrap
    from otto.config.project import discover

    root = _project_root(tmp_path)
    monkeypatch.setenv("OTTOPATH", str(root))
    bootstrap.invalidate()
    write_section(discover().projects, "names", _PAYLOAD)
    bootstrap.invalidate()
    assert cc.read_sections(discover().projects, ["names"]) == {"names": _PAYLOAD}
    (root / ".otto" / "products.json").write_text("[]\n")
    bootstrap.invalidate()
    try:
        discovered = discover()
        assert discovered.projects == []
        assert "declared in both" in str(discovered.errors[0].__cause__)
        assert cc.read_sections(discovered.projects, ["names"]) is None
    finally:
        bootstrap.invalidate()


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


def test_the_shim_keys_add_dot_otto_to_the_writer_key_paths(tmp_path):
    """The names writer key set holds the declared files; the shim alone adds ``.otto/``.

    ``.otto/`` is a shim key (stat'ed, never walked) because the shim never
    discovers; the ``names`` digest leaves it out. Nothing in the coverage
    store keys either.
    """
    from otto.config.cache_sections import section_by_name, shim_only_key_paths, writer_key_paths

    root = _project_root(tmp_path)
    store = root / ".otto" / "coverage" / "manual"
    store.mkdir(parents=True)
    (store / "capture.gcda").write_bytes(b"gcda")
    project = Project(root=root)
    keys = set(writer_key_paths(section_by_name("names"), [project]))
    otto_dir = root / ".otto"
    assert {
        otto_dir / "products.jsonnet",
        otto_dir / "lib",
        otto_dir / "lib" / "boards.libsonnet",
        root / "jsonnet",
        root / "jsonnet" / "tag.libsonnet",
    } <= keys
    assert otto_dir not in keys
    assert shim_only_key_paths([project]) == [otto_dir]
    assert not [key for key in keys if key.is_relative_to(otto_dir / "coverage")]


def test_a_warm_read_never_stats_dot_otto(tmp_path, monkeypatch):
    """The reader's digest stats the list file, never the directory discovery already listed."""
    root = _project_root(tmp_path)
    _written(root)
    real = cc.hash_file
    hashed: list[Path] = []

    def counted(h, path):
        hashed.append(path)
        real(h, path)

    monkeypatch.setattr(cc, "hash_file", counted)
    assert cc.read_sections([Project(root=root)], ["names"]) == {"names": _PAYLOAD}
    assert root / ".otto" / "products.jsonnet" in hashed
    assert root / ".otto" not in hashed


def test_warm_read_does_not_walk(tmp_path, monkeypatch):
    root = _project_root(tmp_path)
    _written(root)

    def boom(*args, **kwargs):
        raise AssertionError("a warm read walked a directory")

    monkeypatch.setattr(os, "walk", boom)
    assert cc.read_sections([Project(root=root)], ["names"]) == {"names": _PAYLOAD}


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
