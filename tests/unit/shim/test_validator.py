"""Spec §4.2: what the shim trusts, what it re-checks, and what makes it hand over."""

import json
import os
import time
from pathlib import Path

import pytest

import otto.config.project as config_project
from otto import _shim_complete as sc
from otto import bootstrap
from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, app
from otto.config import completion_cache as cc
from otto.config.completion_tree import build_shim_payload
from tests._fixtures.entry_runner import bash_tab
from tests._fixtures.generated_project import generate_project


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    project = generate_project(tmp_path, files=3, dirs=1, top_level=1)
    # Backdate every path under project by 2s BEFORE write_cache stat()s them: the
    # kernel's coarse mtime clock (measured 1ms granularity on this VM) can
    # otherwise land generate_project's writes and a later test write in the same
    # tick, so a directory's mtime would not visibly move (see obligation 2,
    # task-9 brief) and stat-pass pins that expect staleness would flake green.
    backdated = time.time_ns() - 2_000_000_000
    for dirpath, dirnames, filenames in os.walk(project):
        for name in dirnames + filenames:
            os.utime(Path(dirpath) / name, ns=(backdated, backdated))
    os.utime(project, ns=(backdated, backdated))
    home = tmp_path / "home"
    monkeypatch.setenv("OTTOPATH", str(project))
    monkeypatch.setenv("OTTO_HOME", str(home))
    bootstrap.invalidate()
    projects = config_project.discover().projects
    cc.write_cache(
        projects,
        [],
        ["local"],
        shim=build_shim_payload(projects, app=app, pending_key=PENDING_SUBCMD_ARGS_KEY),
    )
    cache = Path(sc.locate_cache(dict(os.environ)))
    assert cache == cc._cache_path()
    yield project, cache
    bootstrap.invalidate()


def _data(cache: Path) -> dict:
    return json.loads(cache.read_text())


def _own_stamp(marker: Path, cache: Path) -> float:
    """Date *marker* at a stamp the test owns, and return it in seconds.

    Probe the window from this stamp, never from a `now` taken before the stat
    pass touched the marker: the touch is on the real clock, so a runner stall
    during the pass dates the marker after that `now`, and a probe at `now + 1`
    reads as a marker from the future. Whole seconds make the boundary
    float-exact; 1000 s past the cache file catches a window measured from the
    cache instead of the marker.
    """
    stamp_ns = (cache.stat().st_mtime_ns // 10**9 + 1000) * 10**9
    os.utime(marker, ns=(stamp_ns, stamp_ns))
    return stamp_ns / 10**9


@pytest.mark.parametrize("ottopath", [None, "", os.pathsep], ids=["unset", "empty", "separator"])
def test_locate_finds_the_project_free_workspace_without_ottopath_roots(
    tmp_path, monkeypatch, ottopath
):
    """No root is the project-free workspace: the file the full path writes there."""
    home = str(tmp_path / "home")
    monkeypatch.setenv("OTTO_HOME", home)
    if ottopath is None:
        monkeypatch.delenv("OTTOPATH", raising=False)
    else:
        monkeypatch.setenv("OTTOPATH", ottopath)
    environ = {"OTTO_HOME": home, **({} if ottopath is None else {"OTTOPATH": ottopath})}
    assert sc.locate_cache(environ) == str(cc._cache_path())
    assert cc.keeps_entries([])


def test_roots_that_load_no_project_keep_no_entry_and_the_shim_hands_over(tmp_path, monkeypatch):
    """A root that loads no project is not the project-free workspace: nothing is kept for
    it, and the shim finds no file at its key, so the full path reports the root."""
    root = tmp_path / "not-a-project"
    root.mkdir()
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OTTOPATH", str(root))
    assert not cc.keeps_entries([])
    environ = {**bash_tab("otto "), "OTTO_HOME": str(tmp_path / "home"), "OTTOPATH": str(root)}
    out = sc.answer_or_reason(environ)
    assert (out.items, out.reason) == (None, "no cache file")


def test_locate_splits_ottopath_on_the_path_separator_only(tmp_path):
    """The shim keys the cache as the loader reads the list: a comma is part of a path."""
    a, b, home = str(tmp_path / "a"), str(tmp_path / "b"), str(tmp_path / "home")

    def located(roots: list[str]) -> str:
        install = sc.install_dirname(sc.install_identity())
        return str(Path(home) / sc.workspace_key(roots) / install / sc.CACHE_FILENAME)

    environ = {"OTTO_HOME": home, "OTTOPATH": f"{a}{os.pathsep}{b}"}
    assert sc.locate_cache(environ) == located([a, b])
    environ["OTTOPATH"] = f"{a},{b}"
    assert sc.locate_cache(environ) == located([f"{a},{b}"])


def test_a_cold_cache_file_hands_over_with_a_plain_reason(tmp_path, monkeypatch):
    # The common first-run case: OTTO_HOME has no completion_cache.json yet.
    monkeypatch.setenv("OTTOPATH", str(tmp_path / "proj"))
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("_OTTO_COMPLETE", "complete_bash")
    monkeypatch.setenv("COMP_WORDS", "otto ")
    monkeypatch.setenv("COMP_CWORD", "1")
    out = sc.answer_or_reason(dict(os.environ))
    assert out.items is None
    assert out.reason == "no cache file"


def test_inspect_shim_on_an_absent_cache_names_the_plain_reason(tmp_path):
    """``inspect_shim`` must not let ``open()``'s ``FileNotFoundError`` leak past the
    validator's own ``no cache file`` reason (Handover's ``except`` branch) into the
    catch-all ``except Exception`` branch, which would report ``error:
    FileNotFoundError: ...`` instead — the same carry-forward defect ``otto cache
    info`` surfaced (Task 13)."""
    assert sc.inspect_shim(tmp_path / "absent.json") == "handing over — no cache file"


def test_a_fresh_entry_validates_by_stat_then_by_marker(workspace):
    _, cache = workspace
    data = _data(cache)
    marker = cache.parent / sc.MARKER_FILENAMES["names"]
    assert not marker.exists()
    assert sc.validate_keys(cache, data, time.time()) == "stat"
    # The stat pass stamped the marker with the REAL clock, no earlier than the cache.
    cache_ns = cache.stat().st_mtime_ns
    assert marker.stat().st_mtime_ns >= cache_ns
    # The offsets are literals: the window is a spec'd minute, and probing at
    # `stamp + sc.WINDOW_SECONDS` would follow a wrong constant.
    stamp = _own_stamp(marker, cache)
    stamp_ns = int(stamp) * 10**9
    assert sc.validate_keys(cache, data, stamp + 30) == "marker"
    assert marker.stat().st_mtime_ns == stamp_ns  # a marker-path TAB does not renew the window
    assert sc.validate_keys(cache, data, stamp + 60) == "stat"  # one minute, exactly
    assert marker.stat().st_mtime_ns != stamp_ns  # the stat pass re-touched it


def test_a_marker_dated_in_the_future_is_not_trusted(workspace):
    """A backward clock step (a resume, an NTP correction) leaves the marker dated
    AFTER `now`. A negative age is not "under a minute old": trusting it would serve
    an unchecked key set for the size of the step plus the window, and `otto cache
    info` would report the marker as validated a negative number of seconds ago."""
    _, cache = workspace
    data = _data(cache)
    assert sc.validate_keys(cache, data, time.time()) == "stat"
    marker = cache.parent / sc.MARKER_FILENAMES["names"]
    stamp = _own_stamp(marker, cache)
    assert sc.validate_keys(cache, data, stamp) == "marker"  # age 0 is fresh
    assert sc.validate_keys(cache, data, stamp - 1) == "stat"
    assert _own_stamp(marker, cache) == stamp  # back to the same stamp after the re-touch
    assert sc.inspect_shim(cache, stamp - 1) == "served (validated now)"


def test_an_edited_key_file_fails_the_stat_pass_and_the_digest(workspace):
    project, cache = workspace
    (project / ".otto" / "settings.toml").write_text(  # scaffold-exempt: the edit under test
        'name = "genrepo"\nversion = "0.1.0"\n\n'
    )
    with pytest.raises(sc.Handover, match="stale"):
        sc.validate_keys(cache, _data(cache), time.time())
    assert cc.cache_rebuild_is_worthwhile(config_project.discover().projects) is True


def test_a_file_created_in_a_tests_directory_leaves_the_names_key_set_valid(workspace):
    """No test file registers anything, so no test directory keys the ``names`` section."""
    project, cache = workspace
    (project / "tests" / "test_added.py").write_text("def test_z():\n    pass\n")
    assert sc.validate_keys(cache, _data(cache), time.time()) == "stat"


def test_a_stored_missing_path_that_appears_fails(workspace, tmp_path):
    """A key stored as missing (``[path, None, None]``) fails the pass once it exists."""
    _project, cache = workspace
    data = _data(cache)
    later = tmp_path / "later.toml"
    data["sections"]["shim"]["payload"]["keys"].append([str(later), None, None])
    assert sc.validate_keys(cache, data, time.time()) == "stat"
    (cache.parent / sc.MARKER_FILENAMES["names"]).unlink()
    later.write_text("")
    with pytest.raises(sc.Handover, match="appeared"):
        sc.validate_keys(cache, data, time.time())


def _settings_triple(data: dict) -> list:
    from otto.config.user_settings import user_settings_path

    [triple] = [
        t for t in data["sections"]["shim"]["payload"]["keys"] if t[0] == str(user_settings_path())
    ]
    return triple


def test_a_settings_file_that_turns_into_a_self_loop_hands_over(workspace):
    """Only a MISSING file is absent: an ELOOP settings path is broken (cache off), not absent.

    The cache was written while settings.toml was absent, so its triple is stored as
    missing. Reading the loop as "still absent" would serve the old cache for as long
    as the entry lives, though the full path would find the cache off.
    """
    from otto.config.user_settings import user_settings_path

    _project, cache = workspace
    data = _data(cache)
    assert _settings_triple(data)[1:] == [None, None]
    path = user_settings_path()
    path.symlink_to(path)  # ELOOP on stat
    with pytest.raises(sc.Handover, match="stale") as ei:
        sc.validate_keys(cache, data, time.time())
    assert ei.value.stale


@pytest.mark.parametrize(
    ("stored", "served"),
    [("absent", False), ("unreadable", True)],
)
def test_a_key_that_cannot_be_stat_is_judged_by_its_stored_class(
    workspace, tmp_path, stored, served
):
    """EACCES now: unchanged for a key stored as unreadable, a change for one stored as absent."""
    from otto.config.completion_tree import UNREADABLE_SIZE

    if os.geteuid() == 0:
        pytest.skip("root ignores directory modes")
    _project, cache = workspace
    data = _data(cache)
    locked = tmp_path / "locked"
    locked.mkdir()
    size = UNREADABLE_SIZE if stored == "unreadable" else None
    data["sections"]["shim"]["payload"]["keys"].append([str(locked / "settings.toml"), None, size])
    locked.chmod(0)
    try:
        if served:
            assert sc.validate_keys(cache, data, time.time()) == "stat"
        else:
            with pytest.raises(sc.Handover, match="stale"):
                sc.validate_keys(cache, data, time.time())
    finally:
        locked.chmod(0o700)
    (cache.parent / sc.MARKER_FILENAMES["names"]).unlink(missing_ok=True)
    if stored == "unreadable":
        with pytest.raises(sc.Handover, match="gone"):  # unreadable -> absent is a change
            sc.validate_keys(cache, data, time.time())


def test_a_stored_missing_path_under_a_file_is_still_absent(workspace, tmp_path):
    """ENOTDIR, like ENOENT, is absent (``user_settings._stat_file``'s rule)."""
    _project, cache = workspace
    data = _data(cache)
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    data["sections"]["shim"]["payload"]["keys"].append([str(blocker / "settings.toml"), None, None])
    assert sc.validate_keys(cache, data, time.time()) == "stat"


def test_a_marker_older_than_the_cache_file_is_not_trusted(workspace):
    _, cache = workspace
    now = time.time()
    sc.validate_keys(cache, _data(cache), now)
    marker = cache.parent / sc.MARKER_FILENAMES["names"]
    os.utime(marker, ns=(cache.stat().st_mtime_ns - 1, cache.stat().st_mtime_ns - 1))
    assert sc.validate_keys(cache, _data(cache), now + 1) == "stat"


def test_a_deleted_marker_sends_the_next_tab_back_through_the_stat_pass(workspace):
    """`_marker_fresh` returns False when the marker is GONE, not just when it is old.

    The window is opened by a file, so deleting it (a cleaned cache dir, a `tmp`
    reaper) must close it: an OSError read as "fresh" would serve an unchecked key
    set for as long as the entry lives.
    """
    _, cache = workspace
    marker = cache.parent / sc.MARKER_FILENAMES["names"]
    assert sc.validate_keys(cache, _data(cache), time.time()) == "stat"
    stamp = _own_stamp(marker, cache)
    assert sc.validate_keys(cache, _data(cache), stamp + 1) == "marker"
    marker.unlink()
    assert sc.validate_keys(cache, _data(cache), stamp + 2) == "stat"
    assert marker.is_file()  # and the pass re-creates it


def test_a_marker_that_cannot_be_created_is_ignored(workspace, monkeypatch):
    """The other half of the failed-touch rule: `utime` raises FileNotFoundError and
    the CREATE that follows fails too (a read-only cache dir). Every TAB then pays
    the stat pass — slower, never wrong — instead of raising into the shell."""
    _, cache = workspace
    data = _data(cache)  # read before `open` is intercepted
    marker = cache.parent / sc.MARKER_FILENAMES["names"]
    assert not marker.exists()
    real_open = open

    def only_the_marker_fails(file, *args, **kwargs):
        if str(file) == str(marker):
            raise PermissionError("read-only cache dir")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", only_the_marker_fails)
    assert sc.validate_keys(cache, data, time.time()) == "stat"
    assert not marker.exists()


def test_a_failed_touch_is_ignored(workspace, monkeypatch):
    _, cache = workspace

    def boom(*a, **k):
        raise OSError("read-only")

    monkeypatch.setattr(sc.os, "utime", boom)
    assert sc.validate_keys(cache, _data(cache), time.time()) == "stat"


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda d: d.__setitem__("schema", 17), "schema"),
        (lambda d: d["sections"]["shim"].__setitem__("tainted", True), "tainted"),
        (lambda d: d["sections"]["shim"].__setitem__("generated_at", 0), "expired"),
        # The TTL must be a non-bool int, as ``cache_sections.stored_ttl_seconds`` reads it.
        (lambda d: d["sections"]["shim"].__setitem__("ttl_seconds", True), "expired"),
        (lambda d: d["sections"]["shim"].__setitem__("ttl_seconds", 86400.0), "expired"),
        (lambda d: d["sections"]["names"].__setitem__("ttl_seconds", True), "expired"),
        (lambda d: d["sections"]["names"].__setitem__("ttl_seconds", 86400.0), "expired"),
        (lambda d: d["sections"]["names"].__setitem__("generated_at", 0), "expired"),
        (lambda d: d["sections"]["names"].__setitem__("tainted", True), "tainted"),
        (lambda d: d["sections"].pop("names"), "names"),
        (
            lambda d: d["sections"]["shim"]["payload"].__setitem__("inventory", {"kind": "opaque"}),
            "opaque",
        ),
    ],
)
def test_servable_shim_hands_over(workspace, mutate, reason):
    _, cache = workspace
    data = _data(cache)
    mutate(data)
    with pytest.raises(sc.Handover, match=reason):  # noqa: PT012 — two calls: opaque only fails the 2nd
        sc.servable_shim(data, time.time())
        sc.validate_keys(cache, data, time.time())


PRE_SETTINGS_KEY_SCHEMA = 28
"""The last schema whose writer did not store the user settings file as a shim key."""


def test_an_entry_from_before_the_settings_key_is_not_served(workspace):
    """An entry written before the shim stored settings.toml cannot see ``cache.enabled``.

    Served, it would keep answering after ``otto cache disable`` (which deletes
    nothing) until some other key moved or the TTL ran out. Its schema stamp is
    the only thing that tells it apart, so the shim must refuse that stamp and
    hand over once, and the rebuild stores the key.
    """
    from otto.config.user_settings import user_settings_path

    _, cache = workspace
    data = _data(cache)
    settings = str(user_settings_path())
    payload = data["sections"]["shim"]["payload"]
    payload["keys"] = [t for t in payload["keys"] if t[0] != settings]
    data["schema"] = PRE_SETTINGS_KEY_SCHEMA
    with pytest.raises(sc.Handover, match="schema") as raised:
        sc.servable_shim(data, time.time())
    assert raised.value.stale
    assert sc.SCHEMA == cc.SCHEMA_VERSION > PRE_SETTINGS_KEY_SCHEMA


def test_answer_or_reason_end_to_end(workspace, monkeypatch):
    monkeypatch.setenv("_OTTO_COMPLETE", "complete_bash")
    monkeypatch.setenv("COMP_WORDS", "otto ho")
    monkeypatch.setenv("COMP_CWORD", "1")
    out = sc.answer_or_reason(dict(os.environ))
    assert out.items is not None and "host" in out.items and out.reason == ""  # noqa: PT018
    monkeypatch.setenv("_OTTO_COMPLETE", "complete_zsh")
    out = sc.answer_or_reason(dict(os.environ))
    assert out.items is None and out.reason == "not bash"  # noqa: PT018
    monkeypatch.setenv("_OTTO_COMPLETE", "complete_bash")
    monkeypatch.setenv("COMP_WORDS", "otto tunnel remove ")
    monkeypatch.setenv("COMP_CWORD", "3")
    out = sc.answer_or_reason(dict(os.environ))
    assert out.items is None and "live" in out.reason  # noqa: PT018


def test_a_node_missing_a_required_key_hands_over_rather_than_guessing(workspace, monkeypatch):
    """A Node without ``group`` is a payload the shim cannot read — not a leaf.

    ``SCHEMA`` does not move for a payload-shape change like this one, so an entry
    written by an earlier commit on this branch VALIDATES and yet has no ``group``
    key. Read with
    ``.get`` that would silently parse every group with leaf semantics (an
    option-looking word after a group's positional parsed as an option, which is
    exactly the mismatch the differential caught); indexed, it raises and
    ``answer_or_reason`` hands over. Same rule as ``params`` and ``commands``.
    """
    _, cache = workspace
    data = _data(cache)
    data["sections"]["shim"]["payload"]["tree"].pop("group")
    cache.write_text(json.dumps(data))
    monkeypatch.setenv("_OTTO_COMPLETE", "complete_bash")
    monkeypatch.setenv("COMP_WORDS", "otto host ")
    monkeypatch.setenv("COMP_CWORD", "2")
    out = sc.answer_or_reason(dict(os.environ))
    assert out.items is None
    assert out.reason.startswith("error: KeyError")


def test_answer_or_reason_never_raises(monkeypatch):
    monkeypatch.setenv("_OTTO_COMPLETE", "complete_bash")
    monkeypatch.setenv("COMP_WORDS", "otto ")
    monkeypatch.setenv("COMP_CWORD", "not-an-int")
    out = sc.answer_or_reason(dict(os.environ))
    assert out.items is None
    assert out.reason.startswith("error: ValueError")


def test_schema_constants_track_the_product():
    from otto.config import collected_tests as ct
    from otto.config.project import selectable_names
    from otto.config.scope import TOML_SETTINGS_PATH

    assert sc.SCHEMA == cc.SCHEMA_VERSION == 39
    assert sc.TABLE_SCHEMA == ct.RECORDS_SCHEMA_VERSION
    assert sc.TABLE_TTL_SECONDS == cc.CACHE_TTL_SECONDS
    assert sc.TABLES_KEY == cc.COLLECTED_TESTS_KEY
    assert sc.DOCKER_OBSERVED_KEY == cc.DOCKER_OBSERVED_KEY
    assert sc.DOCKER_OBSERVED_SCHEMA == cc.DOCKER_OBSERVED_SCHEMA_VERSION
    assert sc.DOCKER_OBSERVED_CONTAINERS_TTL_SECONDS == cc.DOCKER_OBSERVED_CONTAINERS_TTL_SECONDS
    assert sc.DOCKER_OBSERVED_IMAGES_TTL_SECONDS == cc.DOCKER_OBSERVED_IMAGES_TTL_SECONDS
    assert str(TOML_SETTINGS_PATH) == sc.SETTINGS_RELPATH
    assert sc.CACHE_FILENAME == cc.CACHE_FILENAME
    for classes, name in [([], "test_x"), (["TestA"], "test_y[1]"), (["TestA", "TestB"], "t")]:
        assert sc.selectable_names(classes, name) == selectable_names(classes, name)
    from otto.config import cache_maintenance as cmn
    from otto.home_root import MARKER_FILENAMES

    assert sc.MARKER_FILENAMES == MARKER_FILENAMES
    assert sc.WINDOW_SECONDS == cmn.SHIM_WINDOW_SECONDS
    assert sc.CHECK_WINDOW_SECONDS == cmn.CHECK_WINDOW_SECONDS
    for which in sc.MARKER_FILENAMES:
        assert str(cmn.marker_path(Path("/c"), which)) == sc.marker_path("/c", which), which


STALE_REASON_FRAGMENTS = [
    "no cache file",
    "schema mismatch",
    "another install's cache",
    "no sections",
    "no shim section",
    "no names section",
    "test-names cache",
    "expired",
    "stale: ",
    "malformed scope metadata",
]


def test_every_cache_state_raise_is_marked_stale_and_nothing_else_is():
    """Source-level pin: a new raise cannot silently pick the wrong side."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(sc))
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", None) == "Handover"
            and node.args
        ):
            continue
        text = ast.unparse(node.args[0])
        stale_kw = {k.arg: ast.unparse(k.value) for k in node.keywords}.get("stale")
        is_state = any(frag in text for frag in STALE_REASON_FRAGMENTS)
        assert (stale_kw == "True") is is_state, f"Handover({text}) stale={stale_kw}"


def test_tainted_handover_is_not_stale(workspace):
    """A tainted cache hands over but must never trigger a rebuild loop on every TAB."""
    _, cache = workspace
    data = _data(cache)
    data["sections"]["shim"]["tainted"] = True
    cache.write_text(json.dumps(data))
    environ = dict(os.environ)
    environ["_OTTO_COMPLETE"] = "complete_bash"
    environ["COMP_WORDS"] = "otto ho"
    environ["COMP_CWORD"] = "1"
    outcome = sc.answer_or_reason(environ)
    assert outcome.reason == "tainted"
    assert outcome.stale is False


@pytest.mark.parametrize(
    ("mutate", "reason_prefix", "expected_stale"),
    [
        (lambda d: d["sections"]["shim"].__setitem__("generated_at", 0), "expired", True),
        (lambda d: d.__setitem__("schema", 17), "schema mismatch", True),
        (lambda d: d.__setitem__("install", {}), "another install's cache", True),
        (
            lambda d: d["sections"]["shim"]["payload"].__setitem__("inventory", {"kind": "opaque"}),
            "opaque inventory",
            False,
        ),
    ],
)
def test_answer_or_reason_carries_the_stale_flag_a_real_tab_would_see(
    workspace, mutate, reason_prefix, expected_stale
):
    """Driven through ``answer_or_reason`` on a mutated ON-DISK cache, not a synthetic
    ``Handover(...)`` construction: proof the flag reaches a real TAB's outcome."""
    _, cache = workspace
    data = _data(cache)
    mutate(data)
    cache.write_text(json.dumps(data))
    environ = dict(os.environ)
    environ["_OTTO_COMPLETE"] = "complete_bash"
    environ["COMP_WORDS"] = "otto ho"
    environ["COMP_CWORD"] = "1"
    outcome = sc.answer_or_reason(environ)
    assert outcome.reason.startswith(reason_prefix)
    assert outcome.stale is expected_stale
