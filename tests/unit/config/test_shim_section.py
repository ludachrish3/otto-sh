"""The shim section: keys, inventory kind, ttl and tree — written with every cache write."""

import json
from pathlib import Path

import otto.config.project as config_project
from otto import bootstrap
from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, _completion_collectors, app
from otto.config import completion_cache as cc
from otto.config.cache_sections import SECTIONS, section_by_name, writer_key_paths
from otto.config.completion_tree import build_shim_payload, inventory_block, stat_triple
from tests._fixtures.generated_project import generate_project


def _projects(tmp_path, monkeypatch):
    project = generate_project(tmp_path, files=4, dirs=1, top_level=1)
    monkeypatch.setenv("OTTOPATH", str(project))
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    bootstrap.invalidate()
    return project, config_project.discover().projects


def test_stat_triple_records_a_file_and_a_missing_path(tmp_path: Path):
    f = tmp_path / "f"
    f.write_text("x")
    st = f.stat()
    assert stat_triple(f) == [str(f), st.st_mtime_ns, st.st_size]
    assert stat_triple(tmp_path / "nope") == [str(tmp_path / "nope"), None, None]


def test_payload_keys_are_the_names_key_set_plus_the_shim_only_keys(tmp_path, monkeypatch):
    project, projects = _projects(tmp_path, monkeypatch)
    payload = build_shim_payload(projects, app=app, pending_key=PENDING_SUBCMD_ARGS_KEY)
    names = section_by_name("names")
    keys = writer_key_paths(names, projects)
    from otto.config.user_settings import user_settings_path

    # The settings file and each .otto/ are shim-only (the shim cannot read TOML
    # and never discovers); see build_shim_payload.
    assert project / ".otto" not in keys
    expected = sorted({*keys, project / ".otto", user_settings_path()})
    assert payload["keys"] == [stat_triple(p) for p in expected]
    assert payload["tables"] == [str(project.root) for project in projects]
    assert "ttl_seconds" not in payload, "the writer stores the TTL on the entry (#744)"
    assert "tests_digest" not in payload
    assert payload["inventory"] == {"kind": "none"}
    assert payload["tree"]["name"] == "otto"
    assert "host_classes" in payload["tree"]


def test_shim_digest_is_derived_from_names_alone():
    """Two sections: test names live in the per-file table, which validates itself."""
    shim = section_by_name("shim")
    assert shim.derived_from == ["names"]
    assert shim.key_paths is None
    assert [s.name for s in SECTIONS] == ["names", "shim"]


def test_a_section_declares_exactly_one_key_source():
    import pytest

    from otto.config.cache_sections import Section

    with pytest.raises(ValueError, match="exactly one"):
        Section(name="x", collect=lambda projects: {})
    with pytest.raises(ValueError, match="exactly one"):
        Section(
            name="x", collect=lambda projects: {}, key_paths=lambda r: [], derived_from=["names"]
        )


def test_write_cache_stores_the_shim_section_when_given(tmp_path, monkeypatch):
    _, projects = _projects(tmp_path, monkeypatch)
    cc.write_cache(
        projects,
        [],
        [],
        shim=build_shim_payload(projects, app=app, pending_key=PENDING_SUBCMD_ARGS_KEY),
    )
    data = json.loads(cc._cache_path().read_text())
    assert data["schema"] == cc.SCHEMA_VERSION
    assert set(data["sections"]) == {"names", "shim"}
    assert data["sections"]["shim"]["tainted"] is False
    assert cc.cache_rebuild_is_worthwhile(projects) is False


def test_the_section_collects_exactly_what_the_writer_stores(tmp_path, monkeypatch):
    """`entry()`'s writer stores, for every section, what that section collects.

    The writer (``otto.cli.main.write_completion_cache``) is driven and the
    payloads it hands ``write_sections`` captured: a writer that built a
    payload by a call of its own (the shim tree without its leaves'
    candidates, the ``names`` keys restated one by one, another app, a
    different project list) would drift from the sections silently.
    """
    from otto.cli.main import write_completion_cache

    _, projects = _projects(tmp_path, monkeypatch)
    stored: "dict[str, dict]" = {}
    monkeypatch.setattr(
        cc, "write_sections", lambda projects, payloads, **kwargs: stored.update(payloads)
    )
    write_completion_cache(projects)
    cli = _completion_collectors(projects)
    collected = {section.name: section.collect(projects, cli) for section in SECTIONS}
    assert set(stored) == {"names", "shim"}
    assert stored == collected
    assert '"candidates"' in json.dumps(collected["shim"]["tree"])
    assert collected["names"]["option_candidates"]["uses"]


def test_a_missing_shim_section_makes_a_rebuild_worthwhile(tmp_path, monkeypatch):
    _, projects = _projects(tmp_path, monkeypatch)
    cc.write_cache(
        projects,
        [],
        [],
        shim=build_shim_payload(projects, app=app, pending_key=PENDING_SUBCMD_ARGS_KEY),
    )
    assert cc.cache_rebuild_is_worthwhile(projects) is False
    path = cc._cache_path()
    data = json.loads(path.read_text())
    del data["sections"]["shim"]
    path.write_text(json.dumps(data))
    assert cc.cache_rebuild_is_worthwhile(projects) is True, (
        "both siblings validate, but the shim entry is gone"
    )


def test_an_optional_section_is_served_when_fresh_and_never_makes_a_miss(tmp_path, monkeypatch):
    """``optional=`` serves the shim beside ``names`` from one read; a stale shim is left out."""
    _, projects = _projects(tmp_path, monkeypatch)
    cc.write_cache(
        projects,
        [],
        [],
        shim=build_shim_payload(projects, app=app, pending_key=PENDING_SUBCMD_ARGS_KEY),
    )
    both = cc.read_sections(projects, ["names"], optional=["shim"])
    assert both is not None
    assert set(both) == {"names", "shim"}
    assert "host_classes" in both["shim"]["tree"]
    path = cc._cache_path()
    data = json.loads(path.read_text())
    data["sections"]["shim"]["tainted"] = True
    path.write_text(json.dumps(data))
    alone = cc.read_sections(projects, ["names"], optional=["shim"])
    assert alone is not None
    assert set(alone) == {"names"}


def test_require_widens_validation_never_the_merged_view(tmp_path, monkeypatch):
    """`require` makes `read_cache` also validate an extra section, but never merges it in.

    Two properties, both load-bearing:

    1. With a real `shim` entry on disk, `require=(SHIM_SECTION,)` still
       returns a view carrying none of `shim`'s own keys (`ttl_seconds`,
       `tree`, `keys`, `tables`, `inventory`) — only `names` keys.
       On its own this is guaranteed by `read_cache`'s fixed-key return
       regardless of how the merge loop is written, so it cannot fail on its
       own — property 2 is the one that actually pins the loop.
    2. A required section whose payload happens to share a key name with the
       merged view (a `throwaway` section publishing `instructions`, exactly
       like the `names` payload does) must NOT be able to clobber the
       real value: `require` only widens which sections must VALIDATE, never
       which payloads get merged. `for payload in payloads.values(): ...`
       would merge `throwaway` last (dict insertion order) and let its
       injected value win; reading `payloads["names"]` alone never looks at
       `throwaway`'s payload at all.
    """
    from otto.config import cache_sections as cs
    from otto.config.completion_tree import SHIM_SECTION

    _, projects = _projects(tmp_path, monkeypatch)
    cc.write_cache(
        projects,
        [{"name": "real", "options": []}],
        [],
        shim=build_shim_payload(projects, app=app, pending_key=PENDING_SUBCMD_ARGS_KEY),
    )

    merged = cc.read_cache(projects, require=(SHIM_SECTION,))
    assert merged is not None
    assert not {"ttl_seconds", "tree", "keys", "tables", "inventory"} & set(merged)
    assert merged["instructions"] == [{"name": "real", "options": []}]

    throwaway = cs.Section(
        name="throwaway",
        key_paths=lambda projects: [],
        collect=lambda projects: {"instructions": ["INJECTED"]},
    )
    monkeypatch.setattr(cs, "SECTIONS", [*cs.SECTIONS, throwaway])
    cs.write_section(projects, "throwaway", {"instructions": ["INJECTED"]})

    merged = cc.read_cache(projects, require=("throwaway",))
    assert merged is not None
    assert merged["instructions"] == [{"name": "real", "options": []}], (
        "a required section's payload must never clobber the merged view"
    )


def test_inventory_block_kinds(tmp_path, monkeypatch):
    import otto.config.completion_tree as ct

    monkeypatch.setattr(ct, "_build_inventory", lambda projects: None)
    assert inventory_block([]) == {"kind": "none"}

    class Opaque:
        def fingerprint(self):
            return "h"

    monkeypatch.setattr(ct, "_build_inventory", lambda projects: Opaque())
    assert inventory_block([]) == {"kind": "opaque"}
    f = tmp_path / "inv.json"
    f.write_text("{}")

    class Stat:
        def fingerprint(self):
            return "x"

        def stat_paths(self):
            return [f]

    monkeypatch.setattr(ct, "_build_inventory", lambda projects: Stat())
    assert inventory_block([]) == {"kind": "stat", "files": [stat_triple(f)]}


def test_inventory_block_includes_the_creds_files_stat_triple(tmp_path, monkeypatch):
    """spec 2026-09-06 creds-store §7.2: a rotated password invalidates the shim by stat alone.

    ``test_creds_overlay_adds_its_creds_file`` (tests/unit/inventory/
    test_stat_paths.py) stops at the overlay's own ``stat_paths()``; this
    goes one layer further, through ``inventory_block`` itself — the shim's
    real read path — with a REAL ``CredsOverlay`` over a REAL json inventory
    and a REAL json creds store, not a stand-in.
    """
    import otto.config.completion_tree as ct
    from otto.creds.json_store import _JsonCredsStore
    from otto.inventory import CredsOverlay, JsonInventory

    inv_path = tmp_path / "inv.json"
    inv_path.write_text(json.dumps({"k": {"ip": "10.0.0.1"}}))
    creds_path = tmp_path / "creds.json"
    creds_path.write_text(json.dumps({"k": [{"login": "u", "password": "p"}]}))
    overlay = CredsOverlay(
        JsonInventory(inv_path, supplies=["ip"]), store=_JsonCredsStore(creds_path)
    )
    monkeypatch.setattr(ct, "_build_inventory", lambda projects: overlay)
    block = inventory_block([])
    assert block["kind"] == "stat"
    assert block["files"] == [stat_triple(inv_path), stat_triple(creds_path)]
