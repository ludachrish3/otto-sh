"""``otto.bootstrap``'s declared surface, and the project accessors folded into it.

Spec ``docs/superpowers/specs/2026-10-06-repo-and-scope-inputs-design.md``
§2 and §2.1, and appendix F of the 2026-10-04 manifest spec: twelve names
are declared, and ``discover_only`` joined them with init-free commands
(#455); ``discover`` and ``DiscoveryResult`` stay phase-1 plumbing; the
accessors keep their semantics. ``get_completion_names`` is defined in
``otto.registry``, which holds the CLI's completion-cache snapshot below the
root, and re-exported here; its writer, ``set_completion_names``, is the CLI's
and never passes through this module.
"""

from types import SimpleNamespace

import pytest

from otto import bootstrap as bs
from otto import registry
from tests._fixtures.project_scaffold import make_project

APPENDIX_F = [
    "BootstrapError",
    "BootstrapResult",
    "BootstrapWarning",
    "DependencyError",
    "ProjectScopeError",
    "bootstrap",
    "discover_only",
    "get_completion_names",
    "get_env",
    "get_ordered_projects",
    "get_projects",
    "invalidate",
    "is_bootstrapped",
]


@pytest.fixture(autouse=True)
def _fresh_bootstrap():
    bs.invalidate()
    yield
    bs.invalidate()


def test_otto_bootstrap_declares_exactly_appendix_f():
    assert sorted(bs.__all__) == sorted(APPENDIX_F)
    assert {"discover", "DiscoveryResult"}.isdisjoint(bs.__all__)
    namespace: dict[str, object] = {}
    exec("from otto.bootstrap import *", namespace)  # noqa: S102 — a star import needs a statement
    assert sorted(set(namespace) - {"__builtins__"}) == sorted(APPENDIX_F)


def test_the_accessors_read_the_composition_root(tmp_path, monkeypatch):
    project = make_project(tmp_path / "r", name="r")
    monkeypatch.setenv("OTTOPATH", str(project))
    monkeypatch.setenv("OTTO_TEARDOWN_DEADLINE", "7.5")

    assert bs.get_env().teardown_deadline == 7.5
    assert not bs.is_bootstrapped()  # get_env runs discovery, never bootstrap
    assert [r.name for r in bs.get_projects()] == ["r"]
    assert bs.is_bootstrapped()
    assert bs.get_projects() is bs.bootstrap().projects
    assert bs.get_ordered_projects() is bs.bootstrap().ordered_projects


def test_the_accessors_follow_a_patched_bootstrap(monkeypatch):
    """They look ``bootstrap`` up when called, so a test's patch of it reaches them."""
    fake = SimpleNamespace(projects=["x"], ordered_projects=["y"])
    monkeypatch.setattr("otto.bootstrap.bootstrap", lambda: fake)
    assert bs.get_projects() == ["x"]
    assert bs.get_ordered_projects() == ["y"]


def test_get_completion_names_documents_the_snapshot_keys():
    """The fold kept the docstring that documents the snapshot's keys (spec §2.1)."""
    doc = bs.get_completion_names.__doc__ or ""
    for key in (
        "instructions",
        "suites",
        "hosts",
        "term_backends",
        "transfer_backends",
    ):
        assert f"``{key}``" in doc, key


def test_get_completion_names_is_the_registry_s_own():
    """The public name is the owner's function, so both read one snapshot."""
    assert bs.get_completion_names is registry.get_completion_names
    snapshot = {"commands": []}
    registry.set_completion_names(snapshot)
    assert bs.get_completion_names() is snapshot


def test_invalidate_clears_the_completion_snapshot():
    registry.set_completion_names({"commands": []})
    bs.invalidate()
    assert registry.get_completion_names() is None
