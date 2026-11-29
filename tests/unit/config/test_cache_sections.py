"""The section registry: per-section digests, taint, and digest reuse (Task 6).

The storage layout these tests pin is::

    {"schema": N, "sections": {"<name>": {"fingerprint", "generated_at",
                                          "tainted", "payload"}, ...}}

Two sections, ``names`` and ``shim`` (derived from ``names``). No test file
keys either: test names live in the per-file test tables, which validate
themselves.
"""

import inspect
import json

import pytest

import otto.config.project as config_project
from otto import bootstrap
from tests._fixtures.fake_project import fake_project
from tests._fixtures.generated_project import generate_project


@pytest.fixture
def projects(tmp_path, monkeypatch):
    """Discovered projects for a generated tree.

    discover() caches module-globally (bootstrap.py:192-224), so every fixture
    must invalidate or it silently returns the previous test's projects and the
    assertions pass against the wrong tree.
    """
    project = generate_project(tmp_path, files=20, dirs=2, top_level=2)
    monkeypatch.setenv("OTTOPATH", str(project))
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    bootstrap.invalidate()
    yield project, config_project.discover().projects
    bootstrap.invalidate()


def test_names_digest_ignores_nested_test_edits(projects):
    """Nested files cannot register, so they must not key the names section."""
    from otto.config.cache_sections import section_by_name, section_digest

    project, discovered = projects
    names = section_by_name("names")
    before = section_digest(names, discovered)

    nested = next(project.rglob("sub*/test_*.py"))
    nested.write_text("def test_x():\n    pass\n# edited\n")

    assert section_digest(names, discovered) == before


def test_no_section_digest_moves_on_a_top_level_test_edit(projects):
    """No test file can register anything, so none keys any section."""
    from otto.config.cache_sections import SECTIONS, section_digests

    project, discovered = projects
    before = section_digests(discovered, SECTIONS)

    top = project / "tests" / "test_top0.py"
    top.write_text("def test_y():\n    pass\n# edited\n")

    assert section_digests(discovered, SECTIONS) == before


@pytest.mark.parametrize(
    ("config", "body"),
    [
        ("pyproject.toml", "[tool.pytest.ini_options]\nmarkers = ['slow']\n"),
        ("pytest.ini", "[pytest]\nmarkers =\n    slow\n"),
    ],
)
def test_no_section_digest_moves_on_a_pytest_config_edit(projects, config, body):
    """A pytest config decides which files are tests; no section reads one.

    The per-file test tables watch the pytest configs themselves (their ``env``).
    """
    from otto.config.cache_sections import SECTIONS, section_digests

    project, discovered = projects
    before = section_digests(discovered, SECTIONS)

    (project / config).write_text(body)

    assert section_digests(discovered, SECTIONS) == before


def test_names_digest_moves_on_settings_edit(projects):
    """settings.toml decides init list, libs and tests dirs — it keys every section."""
    from otto.config.cache_sections import section_by_name, section_digest

    project, discovered = projects
    names = section_by_name("names")
    before = section_digest(names, discovered)

    settings = project / ".otto" / "settings.toml"
    edited = settings.read_text() + "\n# edited\n"
    settings.write_text(edited)  # scaffold-exempt: edits a scaffolded file to move a digest

    assert section_digest(names, discovered) != before


def test_tainted_section_is_not_served(projects):
    """A section written while bootstrap reported errors must force a full load.

    Otherwise help goes silently and permanently partial: the broken file's
    hash is stable until edited, so the digest never moves.
    """
    from otto.config.cache_sections import read_section, write_section

    _, discovered = projects
    write_section(discovered, "names", {"commands": []}, tainted=True)
    assert read_section(discovered, "names") is None


def test_write_section_round_trips_and_leaves_others_cold(projects):
    """The untainted positive control, and per-section independence.

    One written section serves back exactly its payload; a section nobody
    wrote stays a miss without poisoning the written one.
    """
    from otto.config.cache_sections import read_section, write_section

    _, discovered = projects
    payload = {"commands": [{"name": "x", "help": None, "lab_free": True}]}
    write_section(discovered, "names", payload)
    assert read_section(discovered, "names") == payload
    assert read_section(discovered, "shim") is None


def test_unknown_section_names_raise_key_error(projects):
    """An unregistered name is a caller bug and must raise, never read as a miss."""
    from otto.config import completion_cache as cc
    from otto.config.cache_sections import section_by_name, write_section

    _, discovered = projects
    with pytest.raises(KeyError):
        section_by_name("no_such_section")
    with pytest.raises(KeyError):
        write_section(discovered, "no_such_section", {})
    with pytest.raises(KeyError):
        cc.read_sections(discovered, ["no_such_section"])


def test_a_miss_then_write_hashes_each_section_key_set_at_most_once(projects, monkeypatch):
    """The spec's never-compute-the-fingerprint-twice, as an executable claim — two halves.

    Seed a valid entry, invalidate the names section by editing the init
    module, then run the exact slow-path cycle entry() runs, inside the
    ``corpus_snapshot()`` scope entry() opens around it.

    1. HASHING: the validity check computes each section's digest once, and
       write_cache stores those digests instead of hashing every key set
       again: once PER OWNING SECTION.
    2. STAT SYSCALLS: the scope collapses those hashes, and the shim's stored
       triples, onto ONE ``os.stat`` per key path for the whole cycle.
    """
    from collections import Counter

    from otto.config import completion_cache as cc
    from otto.config import corpus_snapshot as cs
    from otto.config.cache_sections import SECTIONS

    project, discovered = projects
    cc.write_cache(discovered, [], [])
    init = project / "pylib" / "genproject_instructions.py"
    init.write_text(init.read_text() + "\n# edited\n")

    counts: Counter = Counter()
    real_hash_file = cc.hash_file

    def counting(h, path):
        counts[path] += 1
        real_hash_file(h, path)

    monkeypatch.setattr(cc, "hash_file", counting)

    stats: Counter = Counter()
    real_os = cs.os

    class _CountingOs:
        """The snapshot module's view of ``os``: ``stat`` counted, the rest passed through."""

        def __getattr__(self, name):
            return getattr(real_os, name)

        def stat(self, path, *args, **kwargs):
            stats[str(path)] += 1
            return real_os.stat(path, *args, **kwargs)

    monkeypatch.setattr(cs, "os", _CountingOs())

    with cs.corpus_snapshot():
        digests: dict[str, str] = {}
        assert cc.cache_rebuild_is_worthwhile(discovered, digests=digests) is True
        cc.write_cache(discovered, [], [], digests=digests)

    assert counts, "no hashing observed at all — the validity check never ran"
    budget: Counter = Counter()
    for section in SECTIONS:
        if section.key_paths is None:
            continue
        for path in set(section.key_paths(discovered)):
            budget[path] += 1
    over = {str(p): (counts[p], budget[p]) for p in counts if counts[p] > budget[p]}
    assert not over, f"paths hashed more often than once per owning section (got, allowed): {over}"

    restated = {str(p): stats[str(p)] for p in budget if stats[str(p)] != 1}
    assert not restated, f"key paths not stat'd exactly once inside the scope: {restated}"


def test_shim_digest_moves_iff_the_names_digest_moves(projects):
    from otto.config.cache_sections import SECTIONS, section_digests

    project, discovered = projects
    before = section_digests(discovered, SECTIONS)
    nested = next(project.rglob("sub*/test_*.py"))
    nested.write_text("def test_x():\n    pass\n\ndef test_moved():\n    pass\n")
    assert section_digests(discovered, SECTIONS) == before, "a test edit moves neither"
    init = project / "pylib" / "genproject_instructions.py"
    init.write_text(init.read_text() + "\n# edit\n")
    after_init = section_digests(discovered, SECTIONS)
    assert after_init["names"] != before["names"]
    assert after_init["shim"] != before["shim"]
    assert section_digests(discovered, SECTIONS) == after_init  # stable when nothing moves


def test_a_derived_digest_alone_computes_its_children(projects):
    """`section_digests(projects, [shim])` asks for the shim alone; its children compute inside."""
    from otto.config.cache_sections import SECTIONS, section_by_name, section_digests

    _project, discovered = projects
    alone = section_digests(discovered, [section_by_name("shim")])
    assert alone["shim"] == section_digests(discovered, SECTIONS)["shim"]


def test_a_third_registered_section_does_not_break_read_cache(projects, monkeypatch):
    """Registering a Section must not turn every read_cache into a permanent miss.

    read_cache/write_cache are the LEGACY pair over a FIXED membership
    (``names``, plus ``shim`` required). If the reader validated every
    registered section while the writer wrote only those, appending a Section
    would make cache_rebuild_is_worthwhile True forever — entry() would pay
    the full collect and write on every invocation, with no test failing.
    """
    from otto.config import cache_sections as cs
    from otto.config import completion_cache as cc

    _, discovered = projects
    throwaway = cs.Section(
        name="throwaway",
        key_paths=lambda projects: [],
        collect=lambda projects: {},
    )
    monkeypatch.setattr(cs, "SECTIONS", [*cs.SECTIONS, throwaway])

    # `shim` too: it is a REAL registered section `cache_rebuild_is_worthwhile`
    # requires (unlike `throwaway`, which registering alone must not affect
    # the verdict) — a call site that omits it here would be pinning the
    # wrong thing.
    cc.write_cache(discovered, [], [], shim={})
    assert cc.cache_rebuild_is_worthwhile(discovered) is False, (
        "a freshly written cache reads as a permanent miss once a 3rd section is registered"
    )


def test_lab_file_edits_move_the_names_digest(tmp_path, monkeypatch):
    """The declared widening of the names key set: lab files belong to it.

    Hosts/labs payloads are served from the names section, so a lab.json
    edit must invalidate it. The edit APPENDS (size change), so this cannot
    pass or fail on a same-clock-tick mtime coincidence.
    """

    from otto.config.cache_sections import section_by_name, section_digest
    from tests._fixtures.labdata import json_lab_sources, write_lab_json
    from tests._fixtures.project_scaffold import touch_settings

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    sut = tmp_path / "sut"
    lab = sut / "lab"
    lab.mkdir(parents=True)
    touch_settings(sut)
    lab_file = lab / "lab.json"
    write_lab_json(lab_file, [], declare_labs=True)
    project = fake_project(root=sut, lab_sources=json_lab_sources(sut, [lab]))
    names = section_by_name("names")
    names_before = section_digest(names, [project])

    lab_file.write_text(lab_file.read_text() + "\n")

    assert section_digest(names, [project]) != names_before, (
        "a lab.json edit must invalidate the names section (hosts are served from it)"
    )


def test_write_cache_preserves_reserved_namespaces_and_drops_old_entries(projects):
    """Reserved ``__*__`` namespaces survive a sections write; pre-v15
    fingerprint-keyed entries do not — they can never be served again and
    would otherwise be parsed by every TAB forever."""
    from otto.config import completion_cache as cc

    _, discovered = projects
    cache_path = cc._cache_path()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    dead_key = "a" * 64
    cache_path.write_text(
        json.dumps(
            {
                dead_key: {"schema_version": 14, "generated_at": 0},
                cc.COLLECTED_TESTS_KEY: {
                    "fp": {"schema_version": 1, "generated_at": 0, "names": ["test_kept"]}
                },
            }
        )
    )

    cc.write_cache(discovered, [], [])

    data = json.loads(cache_path.read_text())
    assert cc.COLLECTED_TESTS_KEY in data, "reserved namespace clobbered by the sections writer"
    assert dead_key not in data, "dead pre-sections entry carried forward forever"
    assert data["schema"] == cc.SCHEMA_VERSION


def test_key_table_drives_every_names_site(projects):
    """``NAMES_KEYS`` is the one list of ``names`` keys; every other site agrees with it.

    The collector writes exactly its keys, in its order. The keyword writer
    takes one keyword per key and stores the table's default for one it is
    not given (a required key it derives is present and valid). The wall
    serves exactly its keys, an absent optional key as its default and an
    absent required one as a miss. ``_cached_names_payload``'s two key sets
    split it with no key in both. Adding a key fails here, by name, until
    every site has it.
    """
    from otto.cli.main import DELEGATED_NAMES_KEYS, RAW_ITERATED_NAMES_KEYS, _completion_collectors
    from otto.config import completion_cache as cc
    from otto.config.cache_sections import section_by_name

    _, discovered = projects
    table = cc.NAMES_KEYS
    collected = section_by_name("names").collect(discovered, _completion_collectors(discovered))
    assert list(collected) == list(table)

    writer = inspect.signature(cc.write_cache).parameters
    assert set(table) <= set(writer)
    for key, spec in table.items():
        given = writer[key].default
        if spec.default is None:
            assert given is inspect.Parameter.empty or given is None, key
        else:
            assert given is None, key
    cc.write_cache(discovered, [], [])
    data = json.loads(cc._cache_path().read_text())
    stored = data["sections"]["names"]["payload"]
    assert list(stored) == list(table)
    for key, spec in table.items():
        assert spec.valid(stored[key]), key
        if spec.default is not None:
            assert stored[key] == spec.default(), key

    served = cc.read_cache(discovered)
    assert served is not None
    assert list(served) == list(table)
    cache = cc._cache_path()
    for key, spec in table.items():
        trimmed = json.loads(json.dumps(data))
        del trimmed["sections"]["names"]["payload"][key]
        cache.write_text(json.dumps(trimmed))
        view = cc.read_cache(discovered)
        if spec.default is None:
            assert view is None, key
        else:
            assert view is not None, key
            assert view[key] == spec.default(), key

    raw, delegated = set(RAW_ITERATED_NAMES_KEYS), DELEGATED_NAMES_KEYS
    assert raw | delegated == set(table)
    assert not raw & delegated


def test_a_wholly_tainted_rewrite_of_an_identical_entry_is_skipped(projects):
    """A tainted entry is never served, so re-storing it byte-for-byte is cost.

    Task 5's skip exists because a write on a network filesystem needs a
    commit and invalidates client cache; without this arm a workspace with a
    broken init module would pay that on EVERY invocation, forever, since the
    entry it refuses to serve is exactly the entry it would write back.
    """
    from otto.config import completion_cache as cc

    _, discovered = projects
    cc.write_cache(discovered, [], [], tainted=True)
    cache = cc._cache_path()
    first = cache.stat().st_mtime_ns

    cc.write_cache(discovered, [], [], tainted=True)
    assert cache.stat().st_mtime_ns == first, "an identical tainted entry was rewritten"


def test_a_tainted_write_still_replaces_an_untainted_entry(projects):
    """THE OTHER HALF of the skip's condition, and it cannot be dropped.

    Stored-clean + writing-tainted + matching digest: the workspace was
    servable and no longer is. Skipping here would leave the CLEAN entry in
    place — and clean entries ARE served, so every later ``--help`` and TAB
    would answer from a snapshot of a workspace that no longer loads.
    Digest-matching is reachable without a file edit (a dependency or
    inventory that stops resolving), which is why the taint of the STORED
    entry is checked rather than inferred from the digest.
    """
    from otto.config import completion_cache as cc

    _, discovered = projects
    cc.write_cache(discovered, [], [])  # clean
    cache = cc._cache_path()
    before = json.loads(cache.read_text())["sections"]
    assert before["names"]["tainted"] is False

    cc.write_cache(discovered, [], [], tainted=True)
    after = json.loads(cache.read_text())["sections"]
    assert after["names"]["fingerprint"] == before["names"]["fingerprint"], (
        "the digests must MATCH, or this proves nothing about the taint arm"
    )
    assert after["names"]["tainted"] is True, "a clean entry survived a tainted write"


def test_the_user_settings_file_is_a_shim_key_only(projects):
    """Warm ``otto -h`` must not stat it; the shim's stored triples carry it once."""
    from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, app
    from otto.config.cache_sections import _names_static_key_paths
    from otto.config.completion_tree import build_shim_payload
    from otto.config.user_settings import user_settings_path

    _project, discovered = projects
    path = user_settings_path()
    assert path not in _names_static_key_paths(discovered)
    payload = build_shim_payload(discovered, app=app, pending_key=PENDING_SUBCMD_ARGS_KEY)
    keys = [triple[0] for triple in payload["keys"]]
    assert keys.count(str(path)) == 1
    assert keys == sorted(keys)


def test_every_candidate_names_a_project_the_cache_describes_or_none(scope_world):
    from otto.cli.main import _completion_collectors
    from otto.config.cache_sections import section_by_name
    from otto.pre_lab_scope import known_names, normalize

    projects = scope_world.projects
    names = section_by_name("names").collect(projects, _completion_collectors(projects))
    known = known_names(r["name"] for r in names["project_scopes"])
    owners = [use["project"] for use in names["option_candidates"]["uses"]]
    assert any(owner is not None for owner in owners)
    assert all(owner is None or normalize(owner) in known for owner in owners)
