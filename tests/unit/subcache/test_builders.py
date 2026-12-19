"""One builder per sub-cache: what each holds, what it was built from, and what rebuilds it.

The shim project and the scoped workspace are each bootstrapped once per
module (the ``world`` fixture), and every builder is run over them: together
the records hold every completion payload key, and the tree they
compose is the serialised one. The other tests build over small projects of
their own and drive :func:`otto.config.refresher.check_and_build` through an
edit, as the refresher would.
"""

import contextlib
import json
import os
import sys
import threading
import time
import types
import warnings
from pathlib import Path
from typing import Any

import pytest
import typer

import otto.config.completion_cache as cc
from otto import bootstrap as bs
from otto.cli import expose
from otto.cli.main import _completion_collectors
from otto.config import project as config_project
from otto.config import refresher
from otto.config.completion_tree import serialize_tree, split_tree, stat_triple
from otto.config.refresher import BuildContext, check_and_build
from otto.config.subcache_builders import (
    BUILDERS,
    build_builtin,
    build_docker_decl,
    build_holders,
    build_labs_hosts,
    build_projects,
    build_registered,
)
from otto.subcache import (
    DAY_TTL_SECONDS,
    LIVE_TTL_SECONDS,
    SPECS,
    compose_tree,
    key_readable,
    moved_input,
    read_inputs,
    read_record,
    record_path,
    spec_of,
    table_id,
)
from tests._fixtures.completion_deadline import expire_when
from tests._fixtures.fake_project import fake_project
from tests._fixtures.labdata import json_lab_sources, write_lab_json
from tests._fixtures.project_scaffold import make_project
from tests._fixtures.shim_project import make_scoped_shim_workspace, make_shim_project
from tests._fixtures.subcache_records import write_fake_record

FIXED = ("builtin", "registered", "host_views", "projects", "labs_hosts", "docker_decl", "holders")
"""Every sub-cache with a builder; ``tunnels`` and ``docker_observed`` have none."""

CREDS = [{"login": "u", "password": "p"}]


def _no_bootstrap() -> Any:
    raise AssertionError("this build must not bootstrap")


def _bootstrap() -> Any:
    """Bootstrap the projects on ``OTTOPATH``, muting only a foreign project's pytest markers."""
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=pytest.PytestUnknownMarkWarning)
        return bs.bootstrap()


@contextlib.contextmanager
def _workspace(mp: pytest.MonkeyPatch, ottopath: str, home: Path):
    """``OTTOPATH`` and ``OTTO_HOME`` set, and no bootstrap state in or out."""
    mp.setenv("OTTOPATH", ottopath)
    mp.setenv("OTTO_HOME", str(home))
    mp.delenv("OTTO_LAB", raising=False)
    mp.setattr(expose, "_discovered_host_classes", None)
    bs._reset()
    try:
        yield
    finally:
        bs._reset()


def _full_tree(cli) -> dict:
    return serialize_tree(
        typer.main.get_command(cli.app),
        pending_key=cli.pending_key,
        leaf_candidates=cli.leaf_candidates,
        entry_scope=cli.entry_scope,
    ).tree


def _built_world(root: Path, ottopath: str) -> dict:
    """Bootstrap *ottopath* once and return everything the world's tests read, as data.

    Module-scoped, so the per-test registry guard cannot undo what it
    registers: it snapshots and restores the registries and ``sys.path``
    itself, as those guards do (``tests/conftest.py``), and evicts the init
    modules it imported. A ``libs`` entry left on ``sys.path`` would resolve
    another test's ``a_init`` to this workspace's.
    """
    from tests.conftest import _restore_tables, _snapshot_tables

    snapshots, before, path = _snapshot_tables(), frozenset(sys.modules), list(sys.path)
    try:
        with pytest.MonkeyPatch.context() as mp, _workspace(mp, ottopath, root / "home"):
            unbooted = BuildContext(_no_bootstrap, _completion_collectors)
            builtin_before = build_builtin(unbooted)
            imported_before_bootstrap = set(sys.modules) - before
            result = _bootstrap()
            assert not result.errors, result.errors
            projects = result.projects
            cli = _completion_collectors(projects)
            ctx = BuildContext.ready(projects, [], cli)
            return {
                "builtin_before": builtin_before,
                "imported_before_bootstrap": imported_before_bootstrap,
                "built": {sub_id: BUILDERS[sub_id](ctx) for sub_id in FIXED},
                "tree": _full_tree(cli),
            }
    finally:
        _restore_tables(snapshots, before)
        sys.path[:] = path  # the bootstrap appended each project's libs
        for name in set(sys.modules) - before:  # the init modules, as purge_tmp_imports does
            if (getattr(sys.modules.get(name), "__file__", None) or "").startswith(str(root)):
                del sys.modules[name]


@pytest.fixture(scope="module", params=["shim", "scoped"])
def world(request, tmp_path_factory) -> dict:
    """The shim project, or the scoped workspace, bootstrapped and built once."""
    root = tmp_path_factory.mktemp(request.param)
    if request.param == "shim":
        ottopath = str(make_shim_project(root))
    else:
        ottopath = ":".join(str(p) for p in make_scoped_shim_workspace(root))
    return _built_world(root, ottopath)


def _names_view(built: "dict[str, Any]") -> dict:
    """The old ``names`` payload as the sub-caches' records hold it, ``owners`` composed per key."""
    merged: dict[str, Any] = {}
    owners: dict[str, Any] = {}
    for result in built.values():
        if result is None:
            continue
        for key, value in result.payload.items():
            if key.startswith("owners."):
                owners[key.removeprefix("owners.")] = value
            else:
                merged[key] = value
    merged["owners"] = owners
    merged.setdefault("usernames", [])  # no holders source: no holders record
    return merged


# --- the world -------------------------------------------------------------------------


def test_composing_the_split_tree_gives_back_the_serialised_tree(world):
    tree = world["tree"]
    assert compose_tree(world["builtin_before"].payload["tree"], split_tree(tree)[1]) == tree
    parts = {**world["built"]["registered"].payload, **world["built"]["host_views"].payload}
    assert compose_tree(world["built"]["builtin"].payload["tree"], parts) == tree


def test_the_builtin_tree_is_built_without_a_bootstrap(world):
    """``build_builtin`` over a context whose bootstrap raises: built, and no init module loaded."""
    built = world["builtin_before"]
    assert built.payload["tree"]["name"] == "otto"
    assert built.payload["builtin_markers"]
    assert not [m for m in world["imported_before_bootstrap"] if m.endswith("_init")]
    assert built.payload == world["built"]["builtin"].payload, "after a bootstrap, the same tree"


def test_the_builtin_tree_holds_no_project_node(world):
    def owned(node: dict) -> list[str]:
        found = [node["name"]] if "admission" in node else []
        for child in node["commands"].values():
            found.extend(owned(child))
        return found

    tree = world["builtin_before"].payload["tree"]
    assert owned(tree) == []
    assert "host_classes" not in tree
    assert world["built"]["registered"].payload["grafts"], "the projects' nodes are grafts"


def test_the_subcaches_together_hold_every_completion_key_and_each_passes_its_check(world):
    """Every ``NAMES_KEYS`` key is held by a sub-cache, and the value built passes its check.

    The records hold more than the payload keys (the tree's own parts), never fewer.
    """
    view = _names_view(world["built"])
    assert set(cc.NAMES_KEYS) <= set(view), set(cc.NAMES_KEYS) - set(view)
    for key in cc.NAMES_KEYS:
        assert key_readable(key, view[key]), key


def test_each_builder_writes_exactly_its_specs_keys(world):
    for sub_id, result in world["built"].items():
        if result is not None:
            assert set(result.payload) == set(spec_of(sub_id).keys), sub_id
    assert {s.id for s in SPECS if s.id in BUILDERS} == set(FIXED)


# --- holders ---------------------------------------------------------------------------


def test_the_json_reservation_backend_creates_no_holders_subcache(tmp_path, run_refresher):
    path = tmp_path / "reservations.json"
    path.write_text('{"version": 1, "reservations": []}')
    project = fake_project(
        "res",
        root=tmp_path,
        settings={"reservations": {"backend": "json", "json": {"path": str(path)}}},
    )
    ctx = BuildContext.ready([project], [], _completion_collectors([project]))
    assert cc.username_backend([project]) is None
    assert build_holders(ctx) is None

    loaded = types.SimpleNamespace(projects=[project], errors=[])
    run_refresher(["holders"], {}, load=lambda: loaded)

    directory = Path(refresher.schema_dir(str(tmp_path / "ws")))
    assert not Path(record_path(str(directory), "holders")).exists()


def test_registered_says_whether_holders_have_a_source(tmp_path):
    from otto.reservations import NoneReservationConfig, register_reservation_backend

    class Named:
        def fetch_reservations(self, username, *, start=None, end=None):
            return []

        def backend_name(self):
            return "named"

        def list_usernames(self):
            return ["bob", "alice"]

    register_reservation_backend(
        "named-test", config=NoneReservationConfig, factory=lambda c: Named()
    )
    project = fake_project(root=tmp_path, settings={"reservations": {"backend": "named-test"}})
    ctx = BuildContext.ready([project], [], _completion_collectors([project]))
    built = build_holders(ctx)
    assert built is not None
    assert built.payload == {"usernames": ["alice", "bob"]}
    assert built.ttl_for("holders") == LIVE_TTL_SECONDS
    assert cc.collect_reservation_usernames([project]) == ["alice", "bob"]


# --- the TTLs --------------------------------------------------------------------------


def _json_project(tmp_path: Path, name: str = "sut", *, backend: str = "json"):
    """A project stand-in with one lab source on *backend* over ``<name>/lab``."""
    from otto.labs.sources import PendingLabSource
    from otto.registry import FrozenMap

    root = tmp_path / name
    lab = root / "lab"
    lab.mkdir(parents=True, exist_ok=True)
    (root / ".otto").mkdir(exist_ok=True)
    settings = root / ".otto" / "settings.toml"
    settings.write_text(f'name = "{name}"\nversion = "1.0.0"\n')  # scaffold-exempt: raw file
    hosts = [{"ip": "10.0.0.9", "element": "dut-1", "creds": CREDS, "labs": ["bench"]}]
    write_lab_json(lab / "lab.json", hosts, declare_labs=True)
    if backend == "json":
        sources = json_lab_sources(root, [lab])
    else:
        sources = [
            PendingLabSource(
                backend=backend,
                label=f"{name}/{backend}#1",
                raw=FrozenMap.freeze_json(value={}),
                origin=str(root / ".otto" / "settings.toml"),
                project_root=root,
            )
        ]
    return fake_project(name, root=root, lab_sources=sources)


def test_a_non_file_host_source_puts_only_labs_hosts_on_the_live_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    projects = [_json_project(tmp_path, backend="cmdb")]
    ctx = BuildContext.ready(projects, [], _completion_collectors(projects))
    assert build_labs_hosts(ctx).ttl_for("labs_hosts") == LIVE_TTL_SECONDS
    assert build_registered(ctx).ttl_for("registered") == DAY_TTL_SECONDS
    assert build_projects(ctx).ttl_for("projects") == DAY_TTL_SECONDS
    assert build_docker_decl(ctx).ttl_for("docker_decl") == DAY_TTL_SECONDS
    json_ctx = BuildContext.ready([_json_project(tmp_path, "other")], [], ctx.cli)
    assert build_labs_hosts(json_ctx).ttl_for("labs_hosts") == DAY_TTL_SECONDS, "control"


def test_a_timed_out_host_source_puts_labs_hosts_on_the_live_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cc, "_SUMMARY_MEMO", {})
    projects = [_json_project(tmp_path)]
    real = cc._enumerate_host_summaries
    entered, never = threading.Event(), threading.Event()

    def stuck(*args, **kwargs):
        entered.set()
        never.wait(5)  # past the deadline; abandoned, released below
        return real(*args, **kwargs)

    expire_when(monkeypatch, entered)
    monkeypatch.setattr(cc, "_enumerate_host_summaries", stuck)
    try:
        built = build_labs_hosts(BuildContext.ready(projects, [], _completion_collectors([])))
    finally:
        never.set()
    assert any(drop.get("timed_out") for drop in built.payload["host_drops"])
    assert built.ttl_seconds == LIVE_TTL_SECONDS


# --- what rebuilds what ----------------------------------------------------------------


def _small_project(tmp_path: Path) -> Path:
    project = make_project(
        tmp_path / "small",
        name="small",
        extra='[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n',
    )
    hosts = [{"ip": "10.0.0.9", "element": "dut-1", "creds": CREDS, "labs": ["bench"]}]
    write_lab_json(project / "lab" / "lab.json", hosts, declare_labs=True)
    # Dated an hour ago: an input modified since a refresher began is stored as unknown
    # (or its build deferred), and a file written in the same clock tick counts as such.
    then = time.time_ns() - 3600 * 10**9
    for path in [project, *project.rglob("*")]:
        os.utime(path, ns=(then, then))
    return project


def _fresh_context() -> BuildContext:
    """A context that bootstraps on first read, as a new refresher's does."""
    bs._reset()
    return BuildContext(_bootstrap, _completion_collectors)


def _outcomes(directory: Path, ids: "tuple[str, ...]", now: float) -> dict[str, str]:
    ctx = _fresh_context()
    return {sub_id: check_and_build(directory, sub_id, ctx, now) for sub_id in ids}


def _bump(path: Path, text: str) -> None:
    """Edit *path*, dated a second after its old stamp: moved, and still before any run."""
    before = path.stat().st_mtime_ns
    path.write_text(path.read_text() + text)
    os.utime(path, ns=(before + 10**9, before + 10**9))


def test_a_settings_edit_rebuilds_projects_and_not_builtin(tmp_path, monkeypatch):
    project = _small_project(tmp_path)
    directory = tmp_path / "schema"
    ids = ("builtin", "projects")
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        now = time.time()
        assert _outcomes(directory, ids, now) == dict.fromkeys(ids, "rebuilt")
        _bump(project / ".otto" / "settings.toml", "\n# edited\n")
        assert _outcomes(directory, ids, now + 61) == {"builtin": "fresh", "projects": "rebuilt"}


def test_a_lab_file_edit_rebuilds_only_labs_hosts(tmp_path, monkeypatch):
    project = _small_project(tmp_path)
    directory = tmp_path / "schema"
    ids = ("builtin", "registered", "projects", "labs_hosts", "docker_decl")
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        now = time.time()
        assert _outcomes(directory, ids, now) == dict.fromkeys(ids, "rebuilt")
        _bump(project / "lab" / "lab.json", "\n")
        after = _outcomes(directory, ids, now + 61)
    assert after == {**dict.fromkeys(ids, "fresh"), "labs_hosts": "rebuilt"}


def test_the_inputs_written_are_the_triples_observed_before_the_bootstrap(tmp_path, monkeypatch):
    project = _small_project(tmp_path)
    settings = project / ".otto" / "settings.toml"
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        observed = {str(settings): stat_triple(settings)}
        projects = config_project.discover().projects
        ctx = BuildContext.ready(projects, [], _completion_collectors(projects), observed=observed)
        _bump(settings, "\n# edited during the build\n")
        built = build_projects(ctx)
    assert observed[str(settings)] in built.inputs
    assert moved_input(built.inputs) == f"{settings} changed", "the next check rebuilds"


def test_the_pre_bootstrap_snapshot_holds_the_settings_and_the_lab_files(tmp_path, monkeypatch):
    from otto.config.subcache_builders import known_inputs

    project = _small_project(tmp_path)
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        ctx = BuildContext(
            lambda: types.SimpleNamespace(projects=[], errors=[]),
            _completion_collectors,
            known_inputs,
        )
        assert ctx.projects == []
    assert str(project / ".otto" / "settings.toml") in ctx.observed
    assert str(project / "lab" / "lab.json") in ctx.observed


# --- contained errors ------------------------------------------------------------------

_BROKEN_INIT = 'raise RuntimeError("not yet")\n'
_FIXED_INIT = '''
from otto.instructions import instruction


@instruction("{name}-tool")
async def {name}_tool() -> None:
    """A standalone instruction."""
'''


def test_repairing_a_broken_init_module_reaches_tab_after_one_check(
    tmp_path, monkeypatch, purge_tmp_imports
):
    name = f"mend{abs(hash(str(tmp_path))) % 10**8}"
    project = make_project(
        tmp_path / name,
        name=name,
        extra=f'libs = ["pylib"]\ninit = ["{name}_init"]\n',
        files={f"pylib/{name}_init.py": _BROKEN_INIT},
    )
    module = project / "pylib" / f"{name}_init.py"
    directory = tmp_path / "schema"
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        now = time.time()
        assert check_and_build(directory, "registered", _fresh_context(), now) == "rebuilt"
        broken = read_record(record_path(str(directory), "registered"))
        assert broken is not None
        assert broken.retry
        assert str(module) in [path for path, *_ in _inputs(directory, "registered", broken)]

        module.write_text(_FIXED_INIT.format(name=name))
        assert check_and_build(directory, "registered", _fresh_context(), now + 61) == "rebuilt"
    mended = read_record(record_path(str(directory), "registered"))
    assert mended is not None
    assert not mended.retry
    assert f"{name}-tool" in [row["name"] for row in mended.payload["instructions"]]


def _inputs(directory: Path, sub_id: str, record: Any) -> "list[list[Any]]":
    """The stat triples of *record*'s build, from its sidecar."""
    found = read_inputs(str(directory), sub_id, record)
    assert found is not None, f"{sub_id} has no inputs sidecar of its build"
    return found


def test_repairing_an_unparsable_settings_file_reaches_tab_after_one_check(tmp_path, monkeypatch):
    good = make_project(tmp_path / "good", name="good")
    bad = make_project(tmp_path / "bad", name="bad")
    settings = bad / ".otto" / "settings.toml"
    text = settings.read_text()
    settings.write_text("this is = = not toml\n")  # scaffold-exempt: raw file
    directory = tmp_path / "schema"
    with _workspace(monkeypatch, f"{good}:{bad}", tmp_path / "home"):
        now = time.time()
        assert check_and_build(directory, "projects", _fresh_context(), now) == "rebuilt"
        broken = read_record(record_path(str(directory), "projects"))
        assert broken is not None
        assert broken.retry
        assert str(settings) in [path for path, *_ in _inputs(directory, "projects", broken)]
        assert broken.payload["projects"] == ["good"]

        settings.write_text(text)  # scaffold-exempt: raw file
        assert check_and_build(directory, "projects", _fresh_context(), now + 61) == "rebuilt"
    mended = read_record(record_path(str(directory), "projects"))
    assert mended is not None
    assert not mended.retry
    assert sorted(mended.payload["projects"]) == ["bad", "good"]


# --- the test tables -------------------------------------------------------------------


def test_a_table_whose_interpreter_moved_is_rebuilt_without_any_stat_moving(tmp_path, monkeypatch):
    from otto.suite import run as suite_run

    project = make_project(
        tmp_path / "tabled",
        name="tabled",
        tests=["tests"],
        files={"tests/test_one.py": "def test_one():\n    pass\n"},
    )
    directory = tmp_path / "schema"
    sub_id = table_id(str(project))
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        projects = config_project.discover().projects
        table = suite_run._refresh_tables(projects)[0]
        assert table is not None
        stored = table.to_json()
        stored["env"] = {**stored["env"], "prefix": "/another/interpreter"}
        now = time.time()
        write_fake_record(
            str(directory),
            sub_id,
            {"root": str(project), "table": stored},
            built_at=now - 3600,
            checked_at=now - 601,
        )
        calls: list[list] = []

        def spy(projects, **kwargs):
            calls.append(projects)
            return real(projects, **kwargs)

        real = suite_run._refresh_tables
        monkeypatch.setattr(suite_run, "_refresh_tables", spy)
        assert check_and_build(directory, sub_id, _fresh_context(), now) == "rebuilt"
    assert len(calls) == 1
    rebuilt = read_record(record_path(str(directory), sub_id))
    assert rebuilt is not None
    assert rebuilt.payload["table"]["env"]["prefix"] == sys.prefix


@pytest.mark.parametrize("prefix", [None, "/another/venv"], ids=["this-venv", "another-venv"])
def test_a_requested_table_inside_its_window_is_rebuilt_only_for_another_venv(
    tmp_path, monkeypatch, prefix
):
    """A TAB treats a table another venv wrote as missing, however fresh its stamps: a
    request for it rebuilds it (``FRESH_CHECKS``), and one for this venv's is left alone."""
    from otto.suite import run as suite_run

    project = make_project(
        tmp_path / "tabled",
        name="tabled",
        tests=["tests"],
        files={"tests/test_one.py": "def test_one():\n    pass\n"},
    )
    directory = tmp_path / "schema"
    sub_id = table_id(str(project))
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        table = suite_run._refresh_tables(config_project.discover().projects)[0]
        assert table is not None
        stored = table.to_json()
        if prefix is not None:
            stored["env"] = {**stored["env"], "prefix": prefix}
        now = time.time()
        write_fake_record(
            str(directory), sub_id, {"root": str(project), "table": stored}, built_at=now,
            checked_at=now,
        )  # fmt: skip
        outcome = check_and_build(directory, sub_id, _fresh_context(), now)
    assert outcome == ("fresh" if prefix is None else "rebuilt")
    record = read_record(record_path(str(directory), sub_id))
    assert record is not None
    assert record.payload["table"]["env"]["prefix"] == sys.prefix


# --- what labs_hosts and builtin are built from ----------------------------------------

_PROFILE_INIT = """
from otto.host.os_profile import register_os_profile

register_os_profile("{name}os", base="unix")
"""


def test_an_init_module_s_os_profile_is_a_labs_hosts_input(
    tmp_path, monkeypatch, purge_tmp_imports
):
    """A host's class comes from the profiles init registers: editing one moves labs_hosts."""
    project = make_project(
        tmp_path / "prof",
        name="prof",
        extra='libs = ["pylib"]\ninit = ["prof_init"]\n\n'
        '[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n',
        files={"pylib/prof_init.py": _PROFILE_INIT.format(name="prof")},
    )
    hosts = [{"ip": "10.0.0.9", "element": "dut-1", "creds": CREDS, "labs": ["bench"]}]
    write_lab_json(project / "lab" / "lab.json", hosts, declare_labs=True)
    module = project / "pylib" / "prof_init.py"
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        # The init module loaded, as the refresher's bootstrap loads it.
        projects = _bootstrap().projects
        built = build_labs_hosts(BuildContext.ready(projects, [], _completion_collectors(projects)))
    assert str(module) in [path for path, *_ in built.inputs]
    _bump(module, "\n# rebased\n")
    assert moved_input(built.inputs) == f"{module} changed"


def test_a_labs_hosts_build_decides_the_inventory_once(tmp_path, monkeypatch):
    """Its inputs and its TTL come from one decision, never two that could disagree."""
    project = _small_project(tmp_path)
    calls: list[int] = []
    real = cc.inventory_decision

    def counted(projects):
        calls.append(1)
        return real(projects)

    monkeypatch.setattr(cc, "inventory_decision", counted)
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        projects = config_project.discover().projects
        build_labs_hosts(BuildContext.ready(projects, [], _completion_collectors(projects)))
    assert len(calls) == 1


def test_editing_an_otto_module_file_moves_a_builtin_input(tmp_path, monkeypatch):
    """An editable install: otto's own loaded files are inputs, so an edit rebuilds ``builtin``."""
    import otto.config.subcache_builders as builders

    source = tmp_path / "zz_probe.py"
    source.write_text("X = 1\n")
    probe = types.ModuleType("otto.zz_probe")
    probe.__file__ = str(source)
    monkeypatch.setitem(sys.modules, "otto.zz_probe", probe)

    built = build_builtin(BuildContext(_no_bootstrap, _completion_collectors))
    paths = [path for path, *_ in built.inputs]
    assert str(Path(builders.__file__)) in paths, "this checkout is an editable install"
    assert str(source) in paths
    _bump(source, "X = 2\n")
    assert moved_input(built.inputs) == f"{source} changed"


def test_an_installed_otto_is_known_by_its_version_marker(tmp_path):
    """No otto file outside site-packages: the distribution's METADATA stands for the code."""
    from otto.config.subcache_builders import builtin_input_paths

    installed = types.ModuleType("otto")
    installed.__file__ = str(tmp_path / "site-packages" / "otto" / "__init__.py")

    paths = builtin_input_paths({"otto": installed})

    assert paths[0].name == "METADATA"
    assert len(paths) == 2, "the version marker, then Typer's directory"


@pytest.mark.parametrize(
    "change",
    ["none", "python", "prefix", "site_moved", "site_missing", "settings", "config", "pytest"],
)
def test_the_shims_env_check_and_current_env_agree_on_each_change(tmp_path, change):
    """The shim's mirror (``_shim_complete._env_moved``) against its owner
    (``collected_tests.current_env``), driven with one stored env each: they agree, except
    the two documented differences (the pytest configs are the record's inputs, checked by
    the refresher; the pytest and otto versions are seen through the site directory's stat)."""
    from otto import _shim_complete as sc
    from otto.config import collected_tests
    from otto.config.project import Project
    from tests._fixtures.project_scaffold import make_project

    root = tmp_path / "proj"
    make_project(root)
    project = Project(root=root)
    env = collected_tests.current_env(project)
    stored = json.loads(json.dumps(env))
    site = next(iter(stored["site_packages"]))
    if change == "python":
        stored["python"] = "2.7.18"
    elif change == "prefix":
        stored["prefix"] = "/another/venv"
    elif change == "site_moved":
        stored["site_packages"][site] = [1, 2]
    elif change == "site_missing":
        stored["site_packages"][str(tmp_path / "gone-site")] = [1, 2]
    elif change == "settings":
        stored["settings"] = [1, 2]
    elif change == "config":
        stored["configs"] = {str(root / "pytest.ini"): [1, 2]}
    elif change == "pytest":
        stored["pytest"] = "0.0.1"

    owner_moved = collected_tests.current_env(project) != stored
    mirror_moved = sc._env_moved(str(root), stored, sc._stat_pair) is not None

    if change in ("config", "pytest"):
        assert owner_moved, "the documented difference"
        assert not mirror_moved, "the documented difference"
    else:
        assert mirror_moved == owner_moved, change
