"""The completion cache records each project's scope and each entry's owners, validated.

The ``names`` payload's ``project_scopes`` holds one
:data:`~otto.pre_lab_scope.ScopeRecord` per project, from
``otto.config.scope.scope_record``. Instruction rows, command rows and the
shim tree's nodes carry ``admission`` / ``owners`` (absent: unowned) and
``"scoped": false`` (absent: scoped), all from the CLI's two seams
(``CliCollectors.node_admission`` / ``node_scoped``). Malformed metadata is
never installed: both fast paths fall back to the live load.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest
import typer

import otto.config.project as config_project
from otto import bootstrap
from tests._fixtures.bootstrap_seam import fake_bootstrap_result, install_composed
from tests._fixtures.entry_runner import (
    bash_tab,
    otto_cli,  # noqa: F401 — fixture
)
from tests._fixtures.fake_project import fake_project
from tests._fixtures.generated_project import generate_project


def _dependency(name: str, *, required: bool, status: str) -> Any:
    from otto.config.dependencies import ResolvedDependency
    from otto.config.version import Version

    return ResolvedDependency(
        name=name,
        normalized=name,
        constraint="",
        required=required,
        status=status,  # ty: ignore[invalid-argument-type] — a DepStatus literal
        provider_version=None if status == "missing" else Version("1.0.0"),
    )


def _scope(*patterns: str) -> Any:
    from otto.config.scope import ProjectScopeConfig

    return ProjectScopeConfig(
        lab_patterns=[re.compile(p) for p in patterns], host_patterns=[re.compile(".*")]
    )


def _stored_records(monkeypatch, projects: "list[Any]") -> "list[dict[str, Any]]":
    """What the ``names`` section collects as ``project_scopes``, through JSON and the wall."""
    from otto.cli.main import _completion_collectors
    from otto.config.cache_sections import section_by_name
    from otto.config.completion_cache import NAMES_KEYS

    install_composed(monkeypatch, fake_bootstrap_result(projects))
    names = section_by_name("names").collect(projects, _completion_collectors(projects))
    records = json.loads(json.dumps(names["project_scopes"]))
    assert NAMES_KEYS["project_scopes"].valid(records)
    return records


def test_records_keep_undeclared_none_and_empty_list_apart(monkeypatch):
    undeclared = fake_project("open", root=Path("/projects/open"))
    nowhere = fake_project("nowhere", root=Path("/projects/nowhere"), project_scope=_scope())
    alpha = fake_project("alpha", root=Path("/projects/alpha"), project_scope=_scope("alpha.*"))

    records = _stored_records(monkeypatch, [undeclared, nowhere, alpha])

    assert records == [
        {"name": "open", "root": "/projects/open", "lab_patterns": None, "requires": []},
        {"name": "nowhere", "root": "/projects/nowhere", "lab_patterns": [], "requires": []},
        {"name": "alpha", "root": "/projects/alpha", "lab_patterns": ["alpha.*"], "requires": []},
    ]


def test_records_carry_satisfied_required_edges_only(monkeypatch):
    project = fake_project(
        "app",
        dependencies=[
            _dependency("lib", required=True, status="satisfied"),
            _dependency("extra", required=False, status="satisfied"),
            _dependency("gone", required=True, status="missing"),
        ],
    )
    lib = fake_project("lib")

    records = _stored_records(monkeypatch, [project, lib])

    assert [(r["name"], r["requires"]) for r in records] == [("app", ["lib"]), ("lib", [])]


# --- scoped=False on rows and nodes ---------------------------------------------------


wide = typer.Typer(name="wide", help="Sees every project (test plugin).")


@wide.command("x")
def _x() -> None:
    """One leaf."""


@wide.command("y")
def _y() -> None:
    """Another, so the group stays a group."""


narrow = typer.Typer(name="narrow", help="Scoped, with one unscoped leaf (test plugin).")


@narrow.command("free")
def _free() -> None:
    """Opts out by its own marker."""


@narrow.command("tight")
def _tight() -> None:
    """Scoped."""


@pytest.fixture
def unscoped_plugins(monkeypatch):
    """``a`` registers ``wide`` (``scoped=False``) and ``narrow`` (one unscoped leaf)."""
    from otto.cli.invoke import SCOPED_ATTR
    from otto.cli.registry import CLI_COMMANDS, register_cli_command
    from otto.registry import registering_project

    monkeypatch.setattr(_free, SCOPED_ATTR, False, raising=False)
    projects = [fake_project("a")]
    install_composed(monkeypatch, fake_bootstrap_result(projects))
    with registering_project("a"):
        register_cli_command("wide", wide, lab_free=True, scoped=False)
        register_cli_command("narrow", narrow, lab_free=True)
    try:
        yield projects
    finally:
        CLI_COMMANDS.unregister(name="wide")
        CLI_COMMANDS.unregister(name="narrow")


def _scope_fields(entry: "dict[str, Any]") -> "dict[str, Any]":
    """*entry*'s scope fields, and its children's by name (rows' list, nodes' mapping)."""
    children = entry.get("commands", [])
    listed = children.values() if isinstance(children, dict) else children
    fields = {k: entry[k] for k in ("admission", "owners", "scoped") if k in entry}
    return {**fields, "children": {c["name"]: _scope_fields(c) for c in listed}}


EXPECTED_UNSCOPED = {
    "wide": {
        "admission": "owner",
        "owners": ["a"],
        "scoped": False,
        "children": {
            "x": {"scoped": False, "children": {}},
            "y": {"scoped": False, "children": {}},
        },
    },
    "narrow": {
        "admission": "owner",
        "owners": ["a"],
        "children": {"free": {"scoped": False, "children": {}}, "tight": {"children": {}}},
    },
}


def test_unscoped_command_and_leaf_are_marked(unscoped_plugins):
    from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, _completion_collectors, app
    from otto.config.completion_tree import serialize_tree

    cli = _completion_collectors(unscoped_plugins)
    rows = {row["name"]: row for row in cli.commands(cli.entry_scope)}
    tree = serialize_tree(
        typer.main.get_command(app),
        pending_key=PENDING_SUBCMD_ARGS_KEY,
        entry_scope=cli.entry_scope,
    ).tree

    for name, expected in EXPECTED_UNSCOPED.items():
        assert _scope_fields(rows[name]) == expected, f"row {name}"
        assert _scope_fields(tree["commands"][name]) == expected, f"node {name}"
    assert "scoped" not in tree["commands"]["run"]
    assert "owners" not in tree["commands"]["run"]


# --- malformed metadata is not installed ----------------------------------------------


@pytest.fixture
def written(tmp_path, monkeypatch):
    """A generated workspace with a valid cache written; returns its env and projects."""
    from otto.config import completion_cache as cc

    project = generate_project(tmp_path, files=2, dirs=1)
    env = {"OTTOPATH": str(project), "OTTO_HOME": str(tmp_path / "home")}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    bootstrap.invalidate()
    discovered = config_project.discover().projects
    cc.write_cache(discovered, [{"name": "zz-tool", "options": [], "owners": ["p"]}], [])
    yield env, discovered
    bootstrap.invalidate()


def _corrupt(how: str) -> None:
    from otto.config import completion_cache as cc

    path = cc._cache_path()
    data = json.loads(path.read_text())
    names = data["sections"]["names"]["payload"]
    if how == "bad regex":
        names["project_scopes"][0]["lab_patterns"] = ["("]
    elif how == "missing key":
        del names["project_scopes"][0]["requires"]
    elif how == "non-list owners":
        names["instructions"][0]["owners"] = "p"
    path.write_text(json.dumps(data))


@pytest.mark.parametrize("how", ["bad regex", "missing key", "non-list owners"])
def test_malformed_scope_metadata_is_not_installed(how, otto_cli, written, monkeypatch):  # noqa: F811
    from otto.cli.main import _cached_names_payload
    from otto.config import completion_cache as cc

    env, discovered = written
    assert _cached_names_payload(discovered) is not None, "the control cache is installed"
    _corrupt(how)
    assert _cached_names_payload(discovered) is None
    assert cc.read_cache(discovered) is None

    loads: "list[bool]" = []
    real = bootstrap.bootstrap

    def counted(*args: Any, **kwargs: Any) -> Any:
        loads.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(bootstrap, "bootstrap", counted)
    monkeypatch.setattr("otto.config.completion_cache.write_sections", lambda *a, **k: None)
    helped = otto_cli(["--help"], **env)
    assert helped.code == 0, helped
    assert loads, "root help installed a malformed cache instead of loading"
    loads.clear()
    otto_cli([], **env, **bash_tab("otto ho"))
    assert loads, "a Python TAB installed a malformed cache instead of loading"


def test_a_malformed_tree_node_makes_a_rebuild_worthwhile(written):
    """The wall reads the shim tree's nodes too: a bad ``owners`` there is a stale cache."""
    from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, _completion_collectors, app
    from otto.config import completion_cache as cc
    from otto.config.completion_tree import build_shim_payload

    _, discovered = written
    cli = _completion_collectors(discovered)
    shim = build_shim_payload(
        discovered, app=app, pending_key=PENDING_SUBCMD_ARGS_KEY, entry_scope=cli.entry_scope
    )
    cc.write_cache(discovered, [], [], shim=shim)
    assert cc.cache_is_stale(discovered) is False
    path = cc._cache_path()
    data = json.loads(path.read_text())
    data["sections"]["shim"]["payload"]["tree"]["commands"]["run"]["admission"] = "sideways"
    path.write_text(json.dumps(data))
    assert cc.cache_is_stale(discovered) is True
