import os
import time
from collections import Counter

import otto.config.completion_cache as cc
from otto.config.project import Project
from tests._fixtures.fake_project import fake_project
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project, touch_settings


def _projects(tmp_path):
    # one project whose fingerprint sources exist under tmp_path/.otto
    touch_settings(tmp_path)
    return [fake_project(root=tmp_path)]


def _project_with_corpus_and_lab(tmp_path):
    """A real ``Project`` with nested test files AND a json ``[[lab.sources]]``.

    Built (not a ``SimpleNamespace``) so ``lab_sources`` is compiled the same
    way a real project's is, and ``tests`` resolves through settings — the shape
    both the corpus-walk-avoidance test and the lab-vs-test invalidation test
    need in one project.
    """
    root = tmp_path / "sut"
    make_project(
        root,
        tests=["tests"],
        extra='[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n',
        files={
            "tests/test_top.py": "def test_x():\n    pass\n",
            "tests/sub/test_nested.py": "def test_y():\n    pass\n",
        },
    )
    write_lab_json(root / "lab" / "lab.json", [], declare_labs=True)
    return Project(root=root)


def test_record_and_read_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "_cache_path", lambda: tmp_path / ".otto" / "completion_cache.json")
    projects = _projects(tmp_path)
    cc.record_tunnel_ids(projects, ["tun-abc123def456-161", "tun-def456abc123-53"])
    assert cc.read_tunnel_ids(projects) == ["tun-abc123def456-161", "tun-def456abc123-53"]


def test_read_expired_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "_cache_path", lambda: tmp_path / ".otto" / "completion_cache.json")
    projects = _projects(tmp_path)
    cc.record_tunnel_ids(projects, ["tun-abc123def456-161"])
    # Capture the frozen "future" timestamp before patching: cc.time is the
    # same module object as this file's `import time` (modules are process-
    # wide singletons), so a lambda that calls time.time() at *call* time
    # would recurse into its own patched self. Freezing the value up front
    # avoids that self-reference while still jumping the clock past the TTL.
    frozen = time.time() + cc.DYNAMIC_TUNNELS_TTL_SECONDS + 1
    monkeypatch.setattr(cc.time, "time", lambda: frozen)
    assert cc.read_tunnel_ids(projects) is None


def test_record_and_read_never_hash_a_test_source(tmp_path, monkeypatch):
    """Tunnel ids depend on the lab and inventory, never on the test corpus.

    Keying by ``compute_fingerprint`` (the old behavior) would hash every
    test source under ``project.tests`` on every ``otto tunnel list``/``remove``
    — exactly the corpus-proportional cost ordinary commands must not pay
    (spec 2026-09-25-dispatch-startup-cost-design.md §4.2). Counting
    ``hash_file`` calls by path and asserting none falls under the project's
    ``tests`` dir proves the new tunnel-scope digest never walks it, whether
    or not a rebuild ever ran.
    """
    monkeypatch.setattr(cc, "_cache_path", lambda: tmp_path / ".otto" / "completion_cache.json")
    project = _project_with_corpus_and_lab(tmp_path)

    counts: Counter = Counter()
    real_hash_file = cc.hash_file

    def counting(h, path):
        counts[path] += 1
        real_hash_file(h, path)

    monkeypatch.setattr(cc, "hash_file", counting)

    cc.record_tunnel_ids([project], ["tun-abc123def456-161"])
    assert cc.read_tunnel_ids([project]) == ["tun-abc123def456-161"]

    tests_dir = project.root / "tests"
    hashed_test_paths = [p for p in counts if tests_dir in p.parents]
    assert not hashed_test_paths, f"tunnel-id keying hashed test sources: {hashed_test_paths}"


def test_editing_a_nested_test_file_does_not_invalidate_cached_tunnel_ids(tmp_path, monkeypatch):
    """A test edit must not move the tunnel-scope digest — only the lab and inventory do.

    Migrated from the old ``compute_fingerprint``-keyed premise: tunnel ids
    never depended on tests conceptually, but keying by the SAME digest as
    the corpus-aware namespaces meant a test edit invalidated them anyway.
    The new tunnel-scope digest (settings + lab files + inventory) must not
    move on this edit, while :func:`test_editing_a_lab_file_invalidates_cached_tunnel_ids`
    shows a lab edit still does.
    """
    monkeypatch.setattr(cc, "_cache_path", lambda: tmp_path / ".otto" / "completion_cache.json")
    project = _project_with_corpus_and_lab(tmp_path)

    cc.record_tunnel_ids([project], ["tun-abc123def456-161"])
    nested = project.root / "tests" / "sub" / "test_nested.py"
    nested.write_text("def test_y():\n    pass\n\ndef test_z():\n    pass\n")

    assert cc.read_tunnel_ids([project]) == ["tun-abc123def456-161"]


def test_editing_a_lab_file_invalidates_cached_tunnel_ids(tmp_path, monkeypatch):
    """The counterpart to the nested-test-edit test: lab files DO scope tunnel ids."""
    monkeypatch.setattr(cc, "_cache_path", lambda: tmp_path / ".otto" / "completion_cache.json")
    project = _project_with_corpus_and_lab(tmp_path)

    cc.record_tunnel_ids([project], ["tun-abc123def456-161"])
    lab_json = project.root / "lab" / "lab.json"
    write_lab_json(lab_json, [], declare_labs=True)
    # write_lab_json re-serializes the same (empty) document, so the byte
    # length is identical; force the mtime forward so hash_file's stat triple
    # actually moves regardless of filesystem timestamp granularity.
    st = lab_json.stat()
    os.utime(lab_json, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    assert cc.read_tunnel_ids([project]) is None


def _user_source_reading(user_file, where: str) -> None:
    user_file(f'[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["{where}"]\n')


def _parsed(root, *, lab: str) -> Project:
    project = Project(root=make_project(root, name=root.name, extra=lab))
    project.parse_settings()
    return project


def test_tunnel_scope_key_moves_with_the_user_file(tmp_path, user_file):
    """A referenced source's options live in the user file, so the key follows its identity."""
    p = _parsed(tmp_path / "p", lab='[[lab.sources]]\nkey = "s"\n')
    _user_source_reading(user_file, "a")
    k1 = cc._tunnel_scope_key([p])
    _user_source_reading(user_file, "bb")
    assert cc._tunnel_scope_key([p]) != k1


def test_tunnel_scope_key_without_reference_ignores_the_user_file(tmp_path, user_file):
    p = _parsed(tmp_path / "p", lab='[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n')
    _user_source_reading(user_file, "a")
    k1 = cc._tunnel_scope_key([p])
    _user_source_reading(user_file, "bb")
    assert cc._tunnel_scope_key([p]) == k1


def test_tunnel_scope_key_names_a_referenced_unregistered_backend(tmp_path, user_file):
    """A referenced user entry's backend counts: registering it moves the key."""
    from otto.labs import register_lab_repository
    from otto.labs.registry import LAB_REPOSITORIES
    from otto.models.base import OttoModel

    p = _parsed(tmp_path / "p", lab='[[lab.sources]]\nkey = "s"\n')
    user_file('[[lab.sources]]\nname = "s"\nbackend = "later"\n')
    unknown = cc._tunnel_scope_key([p])
    register_lab_repository("later", config=OttoModel, factory=lambda c: None)
    try:
        assert cc._tunnel_scope_key([p]) != unknown
    finally:
        LAB_REPOSITORIES.unregister(name="later")
