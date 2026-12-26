"""The click tree, serialised for the shim: every site classified, nothing left silently live."""

import json
from pathlib import Path

import pytest
import typer

from otto.cli.main import PENDING_SUBCMD_ARGS_KEY
from otto.config.completion_tree import serialize_tree
from otto.subcache import full_row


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
    sources = {p["name"]: p["source"] for p in map(full_row, tree["commands"]["go"]["params"])}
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
    lab = next(p for p in map(full_row, tree["params"]) if "--lab" in p["flags"])
    assert lab == {
        "flags": ["--lab", "-l"],
        "name": "labs",
        "takes_value": True,
        "multiple": True,
        "nargs": 1,
        "sep": "+",
        "source": {"kind": "payload", "key": "offered_labs", "sort": True, "sep": "+"},
    }
    pair = next(p for p in map(full_row, tree["params"]) if "--field" in p["flags"])
    assert pair["flags"] == ["--field", "--debug"]
    assert pair["takes_value"] is False
    xdir = next(p for p in map(full_row, tree["params"]) if "--xdir" in p["flags"])
    # a Path: Typer offers nothing for a path fragment
    assert xdir["source"] == {"kind": "none"}
    assert "--help" in {f for p in map(full_row, tree["params"]) for f in p["flags"]}
    # Stub-proof: a `--pending-subcmd-args` mishap resolves every child as a
    # STUB (help-only, `--help` alone) instead of the real command — the
    # tree would still look plausible and `unregistered` would stay empty
    # (a stub has no completer sites to miss), so this pins that `run`'s own
    # option actually made it into the tree, not just its ever-present `--help`.
    run_flags = {f for p in map(full_row, tree["commands"]["run"]["params"]) for f in p["flags"]}
    assert "--list-instructions" in run_flags


def test_host_node_carries_per_class_verb_views():
    from otto.cli.expose import exposed_cli_names
    from otto.host.embedded_host import ZephyrHost
    from otto.host.unix_host import UnixHost

    tree = serialize_tree(_cli(), pending_key=PENDING_SUBCMD_ARGS_KEY).tree
    host = tree["commands"]["host"]
    assert host["scoped_by"] == "host_id"
    host_id = full_row(host["params"][0])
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
    files, dest = [p for p in map(full_row, put["params"]) if not p["flags"]]
    assert files["nargs"] == -1
    assert files["source"] == {"kind": "none"}  # Paths, not Files
    assert dest["source"] == {"kind": "live"}


def test_the_host_class_views_discover_each_class_once(monkeypatch):
    """The views ask every class for its verbs per verb of every menu: one walk each answers all.

    Counted on the walk itself, and compared with the tree the same
    serialiser builds with the block taken away: the block changes how often
    a class is walked, never what is written.
    """
    import contextlib

    from otto.cli import expose
    from otto.host.os_profile import HOST_CLASSES
    from otto.registry import resolved

    walked: list[type] = []
    real = expose._discover_exposed_methods

    def counting(cls: type) -> "dict[str, str]":
        walked.append(cls)
        return real(cls)

    monkeypatch.setattr(expose, "_discover_exposed_methods", counting)
    in_views: list[type] = []

    @contextlib.contextmanager
    def recording_the_block():
        start = len(walked)
        with expose.one_discovery_per_class():
            yield
        in_views.extend(walked[start:])

    group = expose.HostGroup
    monkeypatch.setattr(group, "verbs_discovered_once", staticmethod(recording_the_block))
    held = serialize_tree(_cli(), pending_key=PENDING_SUBCMD_ARGS_KEY).tree

    classes = {resolved(entry.cls) for _name, entry in HOST_CLASSES.items()}
    assert set(in_views) == classes, "the views walked a class no menu is built for, or missed one"
    assert len(in_views) == len(classes), "a class was walked twice inside the views"

    monkeypatch.setattr(group, "verbs_discovered_once", staticmethod(contextlib.nullcontext))
    walked.clear()
    live = serialize_tree(_cli(), pending_key=PENDING_SUBCMD_ARGS_KEY).tree
    assert len(walked) > 10 * len(classes), "control: without the block every question walks"
    assert json.dumps(held) == json.dumps(live)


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
    by_flag = {f: p for p in map(full_row, test_node["params"]) for f in p["flags"]}
    (names,) = [p for p in map(full_row, test_node["params"]) if p["name"] == "names"]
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
        return next(p for p in map(full_row, node["params"]) if "--user" in p["flags"])["source"]

    any_ = {
        "kind": "payload",
        "key": "logins_by_host",
        "host_scoped": True,
        "term_scoped": True,
        "flavour": "any",
        "sort": True,
    }
    assert source("unix", "exec") == any_
    assert source("unix", "login") == any_
    assert source("unix", "probe") == any_
    # get/put reach root, or a login with no direct cred, by elevating (#1634).
    assert source("unix", "get") == any_
    assert source("unix", "put") == any_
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


# --- the host-class views carry their candidates ---------------------------------------


def _built_records(root: Path) -> "tuple[dict, dict[str, str]]":
    """The shim project under *root*, its sub-caches built by the real refresher.

    Returns the composed command tree and the option candidates' uses, as the
    records hold them, and the environment that built them.
    """
    from otto import subcache
    from tests._fixtures.shim_project import make_shim_project
    from tests._fixtures.subcache_records import warm_subcaches
    from tests._fixtures.warm_tab import cli_env

    env = cli_env(make_shim_project(root), root / "home")
    warm_subcaches(env, tables=False)
    directory = subcache.schema_dir(subcache.locate_workspace_dir(env))

    def payload(sub_id: str) -> dict:
        record = subcache.read_record(subcache.record_path(directory, sub_id))
        assert record is not None, sub_id
        return record.payload

    registered = payload("registered")
    tree = subcache.compose_tree(
        payload("builtin")["tree"], {**registered, **payload("host_views")}
    )
    candidates = registered["option_candidates"]
    return {"tree": tree, "uses": candidates["uses"], "rows": candidates["rows"]}, env


@pytest.fixture(scope="module")
def shim_cache(tmp_path_factory):
    """The shim project's records, composed (read only)."""
    data, _env = _built_records(tmp_path_factory.mktemp("shim"))
    return data


def _classes_of(node: dict, data: dict) -> "set[str]":
    """The class names of the candidate uses *node* names."""
    uses = data["uses"]
    return {uses[i]["key"].rpartition(":")[2] for i in node.get("candidates", [])}


def test_a_host_class_views_verb_names_the_uses_that_cover_it(shim_cache):
    """A view's verb names the uses covering ``host`` and ``host <verb>``, as the union does."""
    tree = shim_cache["tree"]
    views = tree["host_classes"]
    assert _classes_of(views["shimos"]["blink"], shim_cache) == {"_HostOpts", "_BlinkOpts"}
    assert _classes_of(views["unix"]["exec"], shim_cache) == {"_HostOpts", "_HostExec"}
    assert _classes_of(views["unix"]["install"], shim_cache) == {"_HostOpts", "_HostInstall"}
    assert _classes_of(views["unix"]["put"], shim_cache) == {"_HostOpts"}
    assert [name for name, verbs in views.items() if "blink" in verbs] == ["shimos"]
    for verbs in views.values():  # every verb of every view is a host command: each is covered
        for verb, node in verbs.items():
            assert "_HostOpts" in _classes_of(node, shim_cache), verb
            assert isinstance(node["candidates_at"], int), verb
    union = tree["commands"]["host"]["commands"]
    assert _classes_of(union["blink"], shim_cache) == {"_HostOpts", "_BlinkOpts"}


def test_a_view_names_the_built_in_class_a_verb_is_inherited_from(shim_cache):
    """``shimos`` inherits ``ls`` unchanged, overrides ``exec`` and adds ``blink``."""
    views = shim_cache["tree"]["host_classes"]
    assert isinstance(views["shimos"]["ls"].get("inherits"), str)
    assert "inherits" not in views["shimos"]["exec"]
    assert "inherits" not in views["shimos"]["blink"]
    assert all("inherits" not in node for node in views["unix"].values())  # a built-in class


def test_the_inheritance_decision_is_identity_on_the_live_classes():
    """Inherited, overridden and project-only verbs, decided on classes never registered."""
    import inspect

    from otto.cli.expose import builtin_verb_provider, collect_exposed_methods
    from otto.host.os_profile import get_host_class
    from otto.host.unix_host import UnixHost
    from otto.utils import cli_exposed

    class Project(UnixHost):
        @cli_exposed(help_="Only this class has it.")
        async def blink(self) -> None: ...

        @cli_exposed(help_="An override.")
        async def exec(self, cmd: str) -> None: ...  # ty: ignore[invalid-method-override]

    provider = builtin_verb_provider(Project, "ls")
    assert provider is not None
    live = get_host_class(name=provider)
    attr = collect_exposed_methods(Project)["ls"]
    assert inspect.getattr_static(live, attr) is inspect.getattr_static(Project, attr)
    assert builtin_verb_provider(Project, "exec") is None
    assert builtin_verb_provider(Project, "blink") is None
    assert builtin_verb_provider(Project, "no-such-verb") is None


def test_a_built_in_name_a_project_replaced_is_never_named():
    """``unix`` re-registered with a project's subclass is not otto's ``unix`` any more.

    A warm TAB resolves ``unix`` to otto's own class, so a verb a class
    inherits from the project's replacement (here its ``exec`` override)
    must not be recorded as inherited from ``unix``: it is rebuilt from its
    rows. Nor is a verb the replacement itself inherits from otto's class:
    the name no longer holds otto's class, whatever the verb.
    """
    from otto.cli.expose import builtin_verb_provider
    from otto.host.os_profile import register_host_class
    from otto.host.unix_host import UnixHost
    from otto.utils import cli_exposed

    class MyUnix(UnixHost):
        @cli_exposed(help_="An override.")
        async def exec(self, cmd: str) -> None: ...  # ty: ignore[invalid-method-override]

    class Child(MyUnix):
        pass

    assert builtin_verb_provider(Child, "ls") == "unix"  # otto's class still holds the name
    register_host_class("unix", MyUnix, overwrite=True)  # undone by `_isolate_registries`
    assert builtin_verb_provider(Child, "exec") is None
    assert builtin_verb_provider(Child, "ls") != "unix"


def test_a_view_holds_no_candidate_row(shim_cache):
    """The rows live in ``names["option_candidates"]`` only: a view's verb names them by index."""
    blink = shim_cache["tree"]["host_classes"]["shimos"]["blink"]
    flags = {f for p in map(full_row, blink["params"]) for f in p["flags"]}
    assert not {"--trace", "--color"} & flags
    assert blink["candidates"]
    assert all(isinstance(i, int) for i in blink["candidates"])
    rows = shim_cache["rows"]
    assert any(row["name"] == "trace" for row in rows["shimsut_init:_HostOpts"])


def test_an_old_layout_cache_file_is_never_read_by_a_tab(tmp_path):
    """A v35 ``completion_cache.json`` beside the sub-caches: the TAB reads only its records.

    The schema bump carries nothing over (migration: the old file is ignored), so a
    stale old file can neither answer a TAB nor stop the sub-caches answering it.
    """
    from otto.config.cache_maintenance import LEGACY_FILE_NAMES
    from otto.subcache import locate_workspace_dir
    from tests._fixtures.warm_tab import shim_answer

    _data, env = _built_records(tmp_path)
    path = Path(locate_workspace_dir(env)) / LEGACY_FILE_NAMES[0]  # completion_cache.json
    path.write_text(json.dumps({"schema": 35, "sections": {}}))
    assert "--trace" in (shim_answer(env, "otto host dut2 blink --").items or [])
    assert json.loads(path.read_text())["schema"] == 35, "the TAB never wrote the old file"


# --- split_tree / compose_tree -----------------------------------------------------------


def _node(name: str, *children: dict, **fields) -> dict:
    return {
        "name": name,
        "params": [],
        "commands": {child["name"]: child for child in children},
        "group": bool(children),
        **fields,
    }


def _tree() -> dict:
    """otto with built-in ``run`` and ``host``, a project verb, an instruction and a host verb."""
    flash = _node("flash", admission="owner", owners=["proj"])
    verb = _node("proj-verb", _node("sub"), admission="owner", owners=["proj"])
    blink = _node("blink")
    tree = _node(
        "otto",
        _node("cache", candidates=[0], candidates_at=1),
        _node("run", flash),
        verb,
        _node("host", blink, scoped_by="host_id"),
    )
    tree["host_classes"] = {"Lamp": {"blink": blink}}
    return tree


def test_split_keeps_otto_s_own_nodes_and_hands_the_rest_to_registered():
    from otto.config.completion_tree import split_tree

    builtin, registered = split_tree(_tree())

    assert list(builtin["commands"]) == ["cache", "run", "host"]
    assert builtin["commands"]["run"]["commands"] == {}
    assert builtin["commands"]["host"]["commands"] == {}
    assert "candidates" not in builtin["commands"]["cache"]
    assert "host_classes" not in builtin
    assert registered["grafts"] == {
        "": {"order": ["cache", "run", "proj-verb", "host"], "nodes": {"proj-verb": ANY_NODE}},
        "run": {"order": ["flash"], "nodes": {"flash": ANY_NODE}},
        "host": {"order": ["blink"], "nodes": {"blink": ANY_NODE}},
    }
    assert registered["node_candidates"] == {"cache": {"candidates": [0], "candidates_at": 1}}
    assert registered["host_class_views"] == {"Lamp": {"blink": _node("blink")}}


class _AnyNode:
    def __eq__(self, other: object) -> bool:
        return isinstance(other, dict) and "name" in other

    __hash__ = None  # type: ignore[assignment]  # equal to many dicts: unhashable, as they are

    def __repr__(self) -> str:
        return "<any node>"


ANY_NODE = _AnyNode()


def test_compose_gives_back_the_split_tree_in_its_order():
    from otto.config.completion_tree import split_tree
    from otto.subcache import compose_tree

    tree = _tree()
    builtin, registered = split_tree(tree)
    composed = compose_tree(builtin, json.loads(json.dumps(registered)))

    assert composed == tree
    assert list(composed["commands"]) == list(tree["commands"])


def test_compose_copies_only_the_nodes_on_a_path_to_a_change():
    from otto.config.completion_tree import split_tree
    from otto.subcache import compose_tree

    builtin, registered = split_tree(_tree())
    before = json.dumps(builtin, sort_keys=True)
    composed = compose_tree(builtin, registered)

    assert json.dumps(builtin, sort_keys=True) == before, "builtin is never mutated"
    untouched = _node("other")
    builtin["commands"]["other"] = untouched
    assert compose_tree(builtin, registered)["commands"]["other"] is untouched
    assert composed is not builtin


def test_a_built_in_command_the_stored_order_does_not_name_is_kept_last():
    """A newer ``builtin`` beside an older ``registered``: its new command is not lost."""
    from otto.config.completion_tree import split_tree
    from otto.subcache import compose_tree

    builtin, registered = split_tree(_tree())
    builtin["commands"]["new"] = _node("new")

    composed = compose_tree(builtin, registered)

    assert list(composed["commands"]) == ["cache", "run", "proj-verb", "host", "new"]


def test_a_stored_row_leaves_its_default_fields_out_and_a_reader_puts_them_back():
    """Every TAB reads whole tree records: a row stores only what differs from the defaults."""
    from otto.subcache import PARAM_ROW_DEFAULTS

    tree = serialize_tree(_cli(), pending_key=PENDING_SUBCMD_ARGS_KEY).tree
    (help_row,) = [p for p in tree["params"] if "--help" in p["flags"]]
    assert set(help_row) == {"flags", "name", "takes_value"}
    assert full_row(help_row) == {**help_row, **PARAM_ROW_DEFAULTS}
    lab = next(p for p in tree["params"] if "--lab" in p["flags"])
    assert "nargs" not in lab, "the default nargs is left out"
    assert lab["multiple"] is True, "a value that differs is kept"
