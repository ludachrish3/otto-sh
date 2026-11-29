"""The click tree, serialised for the shim: every site classified, nothing left silently live."""

import typer

from otto.cli.main import PENDING_SUBCMD_ARGS_KEY
from otto.config.completion_tree import serialize_tree


def _cli():
    from otto.cli.main import app

    return typer.main.get_command(app)


def test_choice_values_are_spelled_as_typer_completes_them():
    """An Enum completes by its VALUE, a Literal by itself; case sensitivity is carried."""
    import enum
    from typing import Annotated, Literal

    class Mode(enum.Enum):
        FAST = "fast"
        SAFE = "Safe"

    app = typer.Typer()

    @app.callback()
    def root() -> None: ...

    @app.command()
    def go(
        mode: Annotated[Mode, typer.Argument()],
        level: Annotated[Literal["lo", "HI"], typer.Option(case_sensitive=False)] = "lo",
        modes: Annotated[list[Mode] | None, typer.Option()] = None,
    ) -> None: ...

    tree = serialize_tree(typer.main.get_command(app), pending_key=PENDING_SUBCMD_ARGS_KEY).tree
    sources = {p["name"]: p["source"] for p in tree["commands"]["go"]["params"]}
    assert sources["mode"] == {"kind": "static", "values": ["fast", "Safe"], "case_sensitive": True}
    assert sources["level"] == {"kind": "static", "values": ["lo", "HI"], "case_sensitive": False}
    assert sources["modes"] == sources["mode"]
    assert sources["help"] == {"kind": "none"}


def test_every_completer_in_the_cli_is_registered():
    """Spec §3.3: an unregistered completer would go live without anyone noticing."""
    result = serialize_tree(_cli(), pending_key=PENDING_SUBCMD_ARGS_KEY)
    assert result.unregistered == []


def test_root_options_and_commands_are_serialised_in_menu_order():
    cli = _cli()
    tree = serialize_tree(cli, pending_key=PENDING_SUBCMD_ARGS_KEY).tree
    ctx = type(cli).context_class(cli, info_name="otto", resilient_parsing=True)
    assert list(tree["commands"]) == [
        n for n in cli.list_commands(ctx) if not getattr(cli.get_command(ctx, n), "hidden", False)
    ]
    lab = next(p for p in tree["params"] if "--lab" in p["flags"])
    assert lab == {
        "flags": ["--lab", "-l"],
        "name": "labs",
        "takes_value": True,
        "multiple": True,
        "nargs": 1,
        "sep": "+",
        "source": {"kind": "payload", "key": "offered_labs", "sort": True, "sep": "+"},
    }
    pair = next(p for p in tree["params"] if "--field" in p["flags"])
    assert pair["flags"] == ["--field", "--debug"]
    assert pair["takes_value"] is False
    xdir = next(p for p in tree["params"] if "--xdir" in p["flags"])
    # a Path: Typer offers nothing for a path fragment
    assert xdir["source"] == {"kind": "none"}
    assert "--help" in {f for p in tree["params"] for f in p["flags"]}
    # Stub-proof: a `--pending-subcmd-args` mishap resolves every child as a
    # STUB (help-only, `--help` alone) instead of the real command — the
    # tree would still look plausible and `unregistered` would stay empty
    # (a stub has no completer sites to miss), so this pins that `run`'s own
    # option actually made it into the tree, not just its ever-present `--help`.
    run_flags = {f for p in tree["commands"]["run"]["params"] for f in p["flags"]}
    assert "--list-instructions" in run_flags


def test_host_node_carries_per_class_verb_views():
    from otto.cli.expose import exposed_cli_names
    from otto.host.embedded_host import ZephyrHost
    from otto.host.unix_host import UnixHost

    tree = serialize_tree(_cli(), pending_key=PENDING_SUBCMD_ARGS_KEY).tree
    host = tree["commands"]["host"]
    assert host["scoped_by"] == "host_id"
    host_id = host["params"][0]
    assert host_id["flags"] == []
    assert host_id["nargs"] == 1
    assert host_id["source"]["kind"] == "payload"
    assert host_id["source"]["always"] == ["local"]
    views = tree["host_classes"]
    assert set(views) >= {"unix", "embedded", "zephyr"}
    assert set(views["zephyr"]) <= set(host["commands"])
    unix_only = exposed_cli_names(UnixHost) - exposed_cli_names(ZephyrHost)
    assert unix_only <= set(host["commands"]) - set(views["zephyr"])
    put = views["unix"]["put"]
    files, dest = [p for p in put["params"] if not p["flags"]]
    assert files["nargs"] == -1
    assert files["source"] == {"kind": "none"}  # Paths, not Files
    assert dest["source"] == {"kind": "live"}


def test_the_serialiser_sees_typers_vendored_click():
    """Typer vendors click; a serialiser written against upstream `click` classifies NOTHING."""
    from typer.core import TyperGroup, TyperOption

    from otto.config._typer import Context

    cli = _cli()
    assert isinstance(cli, TyperGroup)
    ctx = type(cli).context_class(cli, info_name="otto", resilient_parsing=True)
    # The vendored base, exactly: the class otto.config._typer names for annotations.
    assert type(ctx) is Context
    assert all(isinstance(p, TyperOption) for p in cli.get_params(ctx))


def test_tests_and_markers_sites_are_classified():
    tree = serialize_tree(_cli(), pending_key=PENDING_SUBCMD_ARGS_KEY).tree
    test_node = tree["commands"]["test"]
    by_flag = {f: p for p in test_node["params"] for f in p["flags"]}
    (names,) = [p for p in test_node["params"] if p["name"] == "names"]
    assert names["flags"] == []
    assert names["nargs"] == -1
    assert names["source"] == {"kind": "tests"}
    assert not names["sep"]
    assert "--tests" not in by_flag
    assert by_flag["-m"]["source"] == {"kind": "markers"}
    assert test_node["commands"] == {}


def test_user_options_are_host_scoped_login_sources_per_verb_and_family():
    """Spec 2026-09-22 host-user-completion §3.3: the override's marker decides."""
    tree = serialize_tree(_cli(), pending_key=PENDING_SUBCMD_ARGS_KEY).tree
    views = tree["host_classes"]

    def source(view, verb):
        node = views[view][verb]
        return next(p for p in node["params"] if "--user" in p["flags"])["source"]

    any_ = {
        "kind": "payload",
        "key": "logins_by_host",
        "host_scoped": True,
        "term_scoped": True,
        "flavour": "any",
        "sort": True,
    }
    direct = {**any_, "flavour": "direct"}
    assert source("unix", "exec") == any_
    assert source("unix", "login") == any_
    assert source("unix", "probe") == any_
    assert source("unix", "get") == direct
    assert source("unix", "put") == direct
    assert source("embedded", "get") == {"kind": "none"}
    assert source("zephyr", "put") == {"kind": "none"}


def test_broken_instruction_fallback_node_keeps_its_owners(monkeypatch):
    """A child that cannot be built completes by name only, and keeps who owns it."""
    from otto.cli.main import _completion_collectors
    from otto.config import completion_tree
    from otto.errors import OttoError
    from otto.instructions import instruction
    from otto.registry import registering_project
    from tests._fixtures.bootstrap_seam import fake_bootstrap_result, install_composed
    from tests._fixtures.fake_project import fake_project

    projects = [fake_project("a")]
    install_composed(monkeypatch, fake_bootstrap_result(projects))
    with registering_project("a"):

        @instruction("a-tool")
        async def a_tool() -> None: ...  # pragma: no cover — never run

    real = completion_tree._child

    def broken(group, ctx, name, pending_key):
        if name == "a-tool":
            raise OttoError("a-tool cannot be built")
        return real(group, ctx, name, pending_key)

    monkeypatch.setattr(completion_tree, "_child", broken)
    cli = _completion_collectors(projects)
    tree = serialize_tree(
        _cli(), pending_key=PENDING_SUBCMD_ARGS_KEY, entry_scope=cli.entry_scope
    ).tree
    assert tree["commands"]["run"]["commands"]["a-tool"] == {
        "name": "a-tool",
        "params": [],
        "commands": {},
        "group": False,
        "admission": "owner",
        "owners": ["a"],
    }


def test_the_writers_contexts_carry_the_whole_universe_marker():
    """Every synthetic context the serialiser builds is marked, for the readers that filter."""
    from otto.config.completion_tree import _context
    from otto.pre_lab_scope import WHOLE_UNIVERSE_KEY

    cli = _cli()
    root = _context(cli, "otto", None)
    child = _context(cli, "otto", root)
    assert root.meta[WHOLE_UNIVERSE_KEY] is True
    assert child.meta[WHOLE_UNIVERSE_KEY] is True
