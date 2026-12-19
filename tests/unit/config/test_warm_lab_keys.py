"""The lab key paths, and the readers that keep them, never prepare a lab source or glob.

A builder runs after init: from each source's prepared facts it computes the
lab key paths (:func:`otto.config.cache_sections.lab_key_paths`: the files,
then the directories they were found in) and records them as inputs. The
dynamic tunnel ids store them with their entry and re-stat them
(``read_tunnel_ids``), never calling ``prepared_lab_sources``, a config model
or ``expand_lab_files``. A new file matching a glob still invalidates, because
it moves its directory's mtime, and that directory is one of the stored key
paths. ``otto cache info`` names each source's files (``describe_lab_sources``).
"""

import os
from pathlib import Path

import pytest

import otto.config.completion_cache as cc
from otto.config.cache_sections import lab_key_paths
from otto.config.project import Project
from otto.host.os_profile import ProfileContext
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project
from tests._fixtures.subcache_records import rewrite_record


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    """A private OTTO_HOME, so the cache file is this test's own."""
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))


def _glob_project(tmp_path: Path) -> Project:
    """A real Project whose one json source reads ``labs/*.json``."""
    root = tmp_path / "sut"
    make_project(root, extra='[[lab.sources]]\nbackend = "json"\npaths = ["labs/*.json"]\n')
    write_lab_json(root / "labs" / "a.json", [], declare_labs=True)
    return Project(root=root)


def _poison(monkeypatch) -> None:
    """Make every route to preparing a source or globbing its files raise."""

    def boom(*args, **kwargs):
        raise AssertionError("a warm reader prepared a lab source or globbed its files")

    from otto.labs import documents, json_repository, sources

    monkeypatch.setattr(documents, "expand_lab_files", boom)
    monkeypatch.setattr(json_repository.JsonLabSourceConfig, "model_validate", classmethod(boom))
    monkeypatch.setattr(sources, "prepared_lab_sources", boom)


def _new_match(project: Project) -> None:
    """Add a file the glob matches, and make sure its directory's mtime moves."""
    labs = project.root / "labs"
    before = labs.stat().st_mtime_ns
    write_lab_json(labs / "b.json", [], declare_labs=False)
    os.utime(labs, ns=(before + 2_000_000_000, before + 2_000_000_000))


def test_the_lab_key_paths_are_the_files_then_their_directories(tmp_path):
    project = _glob_project(tmp_path)
    labs = project.root / "labs"
    assert lab_key_paths([project]) == [labs / "a.json", labs]


def test_cache_info_describes_each_source_by_what_it_reads(tmp_path):
    from otto.config.cache_sections import describe_lab_sources
    from otto.labs.registry import register_lab_repository
    from otto.models.base import OttoModel

    class NoFilesConfig(OttoModel):
        """A custom source's config: no prepared facts."""

    register_lab_repository("no-files", config=NoFilesConfig, factory=lambda c: None)
    root = tmp_path / "sut"
    make_project(
        root,
        name="r",
        extra='[[lab.sources]]\nbackend = "json"\npaths = ["labs/*.json"]\n'
        '[[lab.sources]]\nbackend = "no-files"\n'
        '[[lab.sources]]\nbackend = "later"\n',
    )
    write_lab_json(root / "labs" / "a.json", [], declare_labs=True)
    assert describe_lab_sources(Project(root=root), profiles=ProfileContext.empty()) == [
        ("r/json#1", str(root / "labs" / "a.json")),
        ("r/no-files#2", "not file-backed (no-files)"),
        ("r/later#3", "unprepared — backend 'later' is not registered before init"),
    ]


def test_cache_info_names_a_source_that_does_not_prepare(tmp_path):
    from otto.config.cache_sections import describe_lab_sources

    root = tmp_path / "sut"
    make_project(root, name="r", extra='[[lab.sources]]\nbackend = "json"\n')
    ((label, text),) = describe_lab_sources(Project(root=root), profiles=ProfileContext.empty())
    assert label == "r/json#1"
    assert text.startswith("cannot prepare — ")
    assert "parse" in text


def test_the_tunnel_id_reader_never_prepares_or_globs(tmp_path, monkeypatch):
    project = _glob_project(tmp_path)
    cc.record_tunnel_ids([project], ["tun-abc123def456-22"])
    _poison(monkeypatch)
    assert cc.read_tunnel_ids([project]) == ["tun-abc123def456-22"]


def test_a_new_glob_match_invalidates_tunnel_ids(tmp_path):
    project = _glob_project(tmp_path)
    cc.record_tunnel_ids([project], ["tun-abc123def456-22"])
    assert cc.read_tunnel_ids([project]) == ["tun-abc123def456-22"]
    _new_match(project)
    assert cc.read_tunnel_ids([project]) is None


def test_registering_an_unknown_source_s_backend_moves_the_tunnel_key(tmp_path):
    """A source on an unregistered backend keys as ``unknown:<label>``; registering it misses."""
    from otto.labs.registry import register_lab_repository
    from otto.models.base import OttoModel

    root = tmp_path / "sut"
    make_project(root, name="r", extra='[[lab.sources]]\nbackend = "later"\n')
    project = Project(root=root)
    cc.record_tunnel_ids([project], ["tun-abc123def456-22"])
    assert cc.read_tunnel_ids([project]) == ["tun-abc123def456-22"]

    class LaterConfig(OttoModel):
        """A backend registered after the ids were recorded."""

    register_lab_repository("later", config=LaterConfig, factory=lambda c: None)
    assert cc.read_tunnel_ids([project]) is None


@pytest.mark.parametrize("dropped", ["lab_key_paths", "lab_digest"])
def test_a_tunnel_entry_without_stored_lab_keys_is_a_miss(tmp_path, dropped):
    project = _glob_project(tmp_path)
    cc.record_tunnel_ids([project], ["tun-abc123def456-22"])
    rewrite_record("tunnels", lambda p: _only_entry(p).pop(dropped))
    assert cc.read_tunnel_ids([project]) is None


def test_a_tunnel_entry_at_the_previous_schema_is_a_miss(tmp_path):
    project = _glob_project(tmp_path)
    cc.record_tunnel_ids([project], ["tun-abc123def456-22"])
    rewrite_record(
        "tunnels",
        lambda p: _only_entry(p).__setitem__(
            "schema_version", cc.DYNAMIC_TUNNELS_SCHEMA_VERSION - 1
        ),
    )
    assert cc.read_tunnel_ids([project]) is None


def _only_entry(payload: dict) -> dict:
    """The one tunnel entry the ``tunnels`` record's namespace holds."""
    (entry,) = payload[cc.DYNAMIC_TUNNELS_KEY].values()
    return entry
