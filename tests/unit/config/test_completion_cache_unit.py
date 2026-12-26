"""Pure-unit tests for :mod:`otto.config.completion_cache`.

Focus on the small guards and the option-serialization code path — the
subprocess coverage in ``test_completion_cache.py`` exercises the full stack
but is heavy; these tests run in milliseconds and pinpoint regressions.

Note: this module intentionally does NOT use ``from __future__ import
annotations`` — ``serialize_options`` introspects ``Annotated[...]`` forms
at runtime, and PEP 563 would stringify them, making the serializer skip the
option entirely.
"""

import enum
import inspect
import json
import time
from pathlib import Path
from typing import Annotated
from unittest.mock import MagicMock

import pytest
import typer

import otto.cli.registry as cli_registry
from otto.config import completion_cache as cc
from otto.host.os_profile import ProfileContext
from otto.labs.json_repository import LAB_FILENAME
from otto.labs.sources import PendingLabSource
from otto.registry import FrozenMap
from tests._fixtures.completion_deadline import GENEROUS_DEADLINE, expire_when
from tests._fixtures.labdata import json_lab_sources, write_lab_json
from tests._fixtures.project_scaffold import touch_settings

# ── Effective TTL: a non-file host source has no invalidation signal ─────────


def _pending(label: str, backend: str, root: Path, **raw: object) -> PendingLabSource:
    """One declared ``[[lab.sources]]`` entry, as settings parsing leaves it."""
    return PendingLabSource(
        backend=backend,
        label=label,
        raw=FrozenMap.freeze_json(value=raw),
        origin=str(root / ".otto" / "settings.toml"),
        project_root=root,
    )


def _ttl_project(tmp_path: Path, backend: str | None = None) -> MagicMock:
    """A project declaring one [[lab.sources]] entry on *backend* (None = none)."""
    project = MagicMock()
    project.name = "sut"  # a scope record stores the name
    project.root = tmp_path / "sut"
    project.init = []
    project.libs = []
    project.tests = []
    options = {"paths": ["lab"]} if backend == "json" else {}
    project.lab_sources = (
        [] if backend is None else [_pending(f"ttl/{backend}#1", backend, project.root, **options)]
    )
    project.reservation_settings = {}
    # No inventory tables: a MagicMock auto-attribute is not a settings table.
    project.settings = {}
    return project


def test_json_backends_keep_the_long_ttl(tmp_path: Path) -> None:
    """No source at all, or an explicit json one, means lab files a stat can see."""
    assert not cc.lab_sources_unfingerprinted([])
    assert not cc.lab_sources_unfingerprinted([_ttl_project(tmp_path)])
    assert not cc.lab_sources_unfingerprinted([_ttl_project(tmp_path, "json")])


def test_a_custom_backend_shortens_the_ttl(tmp_path: Path) -> None:
    """A non-file host source moves no input, so the TTL is the only bound.

    ``labs_hosts`` takes the live TTL then
    (``otto.config.subcache_builders.labs_hosts_ttl_seconds``).
    """
    assert cc.lab_sources_unfingerprinted([_ttl_project(tmp_path, "cmdb")])

    # One custom project among json ones is enough — the record is shared.
    mixed = [_ttl_project(tmp_path), _ttl_project(tmp_path, "cmdb")]
    assert cc.lab_sources_unfingerprinted(mixed)


def test_a_project_double_without_lab_sources_reads_as_json(tmp_path: Path) -> None:
    """A double that declares no source must not be mistaken for a custom backend.

    Guards the getattr(...) default in ``lab_sources_unfingerprinted``: without
    it, every mock-based project double in the suite would silently take the
    short TTL.
    """
    # Each double pins `os_profiles`, which every project has: the profile
    # context reads it unguarded.
    bare = MagicMock(spec=["root", "os_profiles"])
    bare.os_profiles = {}
    assert not cc.lab_sources_unfingerprinted([bare])

    automocked = MagicMock()  # .lab_sources iterates empty; .reservation_settings is a Mock

    automocked.name = "sut"  # a scope record stores the name
    automocked.os_profiles = {}
    assert not cc.lab_sources_unfingerprinted([automocked])


# ── Fingerprint coverage of the [[lab.sources]] host data ────────────────────


def test_serialize_options_handles_supported_kinds() -> None:
    """Every kind in the type-map should produce a non-None schema."""

    def source(
        s: Annotated[str, typer.Option("--s")] = "",
        i: Annotated[int, typer.Option("--i")] = 0,
        f: Annotated[float, typer.Option("--f")] = 0.0,
        b: Annotated[bool, typer.Option("--b/--no-b")] = False,
        p: Annotated[Path, typer.Option("--p")] = Path(),
        l: Annotated[list[str] | None, typer.Option("--l")] = None,  # noqa: E741 — deliberate single-char CLI option name in type-map test
    ) -> None: ...

    schema = cc.serialize_options(source, command_name="source")
    assert schema is not None
    kinds = [entry["kind"] for entry in schema]
    assert kinds == ["str", "int", "float", "bool", "path", "str_list"]


def test_serialize_options_records_the_authored_flags_in_order() -> None:
    """The cache stores what the author wrote (``otto.params.authored_flags``), not Typer names."""

    def source(
        level: Annotated[int, typer.Option("--level", "-l")] = 0,
        cov: Annotated[bool, typer.Option("--cov/--no-cov")] = False,
        debug: bool = False,
    ) -> None: ...

    schema = cc.serialize_options(source, command_name="source")
    assert schema is not None
    assert [entry["flags"] for entry in schema] == [["--level", "-l"], ["--cov/--no-cov"], []]


def test_serialize_options_keeps_an_option_of_an_unsupported_type() -> None:
    """An option of a type no kind names keeps its record, opaque; the others are as before."""
    from decimal import Decimal

    def source(
        ok: Annotated[str, typer.Option("--ok")] = "",
        bad: Annotated[Decimal, typer.Option("--bad")] = Decimal(0),
    ) -> None: ...

    ok, bad = cc.serialize_options(source, command_name="source")
    assert ok == {"name": "ok", "flags": ["--ok"], "kind": "str", "default": "", "help": ""}
    assert (bad["name"], bad["flags"], bad["kind"]) == ("bad", ["--bad"], cc.OPAQUE_KIND)


class Mode(enum.Enum):
    fast = "fast"
    slow = "slow"


def test_a_command_with_an_option_the_cache_cannot_describe_keeps_every_flag() -> None:
    def cmd(mode: Mode = Mode.fast, level: int = 0) -> None: ...

    mode, level = cc.serialize_options(cmd, command_name="cmd")
    assert (mode["name"], mode["kind"]) == ("mode", cc.OPAQUE_KIND)
    assert mode["row"]["flags"] == ["--mode"]
    assert mode["row"]["takes_value"] is True
    assert mode["row"]["source"]["values"] == ["fast", "slow"]
    assert level["kind"] == "int"
    assert "row" not in level


def test_a_tuple_option_records_its_row() -> None:
    def cmd(size: Annotated[tuple[int, int], typer.Option(help="w h")] = (1, 1)) -> None: ...

    [size] = cc.serialize_options(cmd, command_name="cmd")
    assert size["kind"] == cc.OPAQUE_KIND
    assert (size["row"]["nargs"], size["row"]["takes_value"]) == (2, True)


def test_a_describable_own_option_is_recorded_as_today() -> None:
    """The record a v33 cache held for an option a kind describes, key for key."""

    def cmd(
        ctx: typer.Context,
        level: Annotated[int, typer.Option("--level", "-l", help="The level.")] = 3,
        hidden: Annotated[str, typer.Option(show_default=False)] = "unshown",
        tags: Annotated[list[str] | None, typer.Option("--tag")] = None,
        loud: bool = False,
    ) -> None: ...

    assert cc.serialize_options(cmd, command_name="cmd") == [
        {"name": "level", "flags": ["--level", "-l"], "kind": "int", "default": 3,
         "help": "The level."},
        {"name": "hidden", "flags": [], "kind": "str", "default": None, "help": ""},
        {"name": "tags", "flags": ["--tag"], "kind": "str_list", "default": None, "help": ""},
        {"name": "loud", "flags": [], "kind": "bool", "default": False, "help": ""},
    ]  # fmt: skip


def test_a_default_value_style_option_keeps_its_declarations_and_its_default() -> None:
    """``x: int = typer.Option(0, "--lvl", "-l")``: the flags written, the info's own default."""

    def cmd(x: int = typer.Option(0, "--lvl", "-l", help="A level.")) -> None: ...

    assert cc.serialize_options(cmd, command_name="cmd") == [
        {"name": "x", "flags": ["--lvl", "-l"], "kind": "int", "default": 0, "help": "A level."}
    ]


def test_a_default_value_style_argument_is_recorded_as_an_argument() -> None:
    def cmd(host: str = typer.Argument(..., help="The host.")) -> None: ...

    [host] = cc.serialize_options(cmd, command_name="cmd")
    assert (host["flags"], host["help"]) == ([], "The host.")
    assert host["row"]["flags"] == []


def test_a_default_value_style_tuple_records_its_spelling_in_record_and_row() -> None:
    def cmd(size: tuple[int, int] = typer.Option((1, 2), "--size")) -> None: ...

    [size] = cc.serialize_options(cmd, command_name="cmd")
    assert size["flags"] == ["--size"]
    assert size["row"]["flags"] == ["--size"]
    assert size["row"]["nargs"] == 2


def test_a_counting_option_records_that_it_takes_no_value() -> None:
    def cmd(verbose: Annotated[int, typer.Option("-v", count=True)] = 0) -> None: ...

    [verbose] = cc.serialize_options(cmd, command_name="cmd")
    assert verbose["kind"] == "int"
    assert verbose["row"]["takes_value"] is False


def test_the_two_schema_constants_move_together() -> None:
    import otto.subcache

    assert otto.subcache.SCHEMA == cc.SCHEMA_VERSION == 40


# ---------------------------------------------------------------------------
# collect_current_commands — reads otto.instruction_catalog.INSTRUCTIONS
# ---------------------------------------------------------------------------


class TestCollectCurrentCommands:
    """collect_current_commands() reads the live INSTRUCTIONS registry."""

    def test_nothing_registered_yields_empty_instructions(self, monkeypatch) -> None:
        """A run where no init module registered anything reports [], never an error.

        THE EMPTINESS IS INJECTED, not inherited: otto's six project
        instructions are declared when otto.project.actions loads, so the live table
        is not empty once anything has imported it.

        Replacing the registry with an empty one states the condition the test
        is actually about and holds under every seed.
        """
        import sys

        from otto.registry import ClassEntry, Registry

        # A module first imported under this patch would keep the empty table
        # for the rest of the process if it binds INSTRUCTIONS by name
        # (`otto.cli.run` does), and every later test that builds an
        # instruction app would find no instruction at all. So the call runs
        # once unpatched first, importing everything it needs, and the patched
        # call must import nothing new.
        cli_registry.collect_current_commands()
        before = set(sys.modules)
        monkeypatch.setattr(
            "otto.instruction_catalog.INSTRUCTIONS",
            Registry(
                "instruction", entry=ClassEntry, register_hint="@otto.instructions.instruction()"
            ),
        )
        assert cli_registry.collect_current_commands() == []
        first_imported = sorted(set(sys.modules) - before)
        assert first_imported == [], (
            f"{first_imported} first imported under the patched INSTRUCTIONS; a module "
            "that binds the table by name would keep the empty one for the whole process"
        )

    def test_collects_registered_instruction_with_options(self) -> None:
        from otto.instruction_catalog import STANDALONE_INSTRUCTIONS, InstructionEntry

        async def _probe_instr(name: Annotated[str, typer.Option("--name")] = "x") -> None: ...

        STANDALONE_INSTRUCTIONS.register(
            name="_cc_probe_instr",
            entry=InstructionEntry(name="_cc_probe_instr", module=__name__, handler=_probe_instr),
        )
        instructions = cli_registry.collect_current_commands()

        entry = next(e for e in instructions if e["name"] == "_cc_probe_instr")
        assert entry["options"]
        assert entry["options"][0]["kind"] == "str"

    def test_an_option_of_an_unsupported_type_keeps_the_commands_flags(self) -> None:
        """A command with an option no kind describes keeps that flag, opaque."""
        from decimal import Decimal

        from otto.instruction_catalog import STANDALONE_INSTRUCTIONS, InstructionEntry

        async def _probe_bad(
            bad: Annotated[Decimal, typer.Option("--bad")] = Decimal(0),
        ) -> None: ...

        STANDALONE_INSTRUCTIONS.register(
            name="_cc_probe_bad",
            entry=InstructionEntry(name="_cc_probe_bad", module=__name__, handler=_probe_bad),
        )
        instructions = cli_registry.collect_current_commands()

        entry = next(e for e in instructions if e["name"] == "_cc_probe_bad")
        assert [(o["name"], o["kind"]) for o in entry["options"]] == [("bad", cc.OPAQUE_KIND)]


def test_collect_backend_names_includes_builtins():
    from otto.config import completion_cache as cc

    snap = cc.collect_backend_names()
    assert "ssh" in snap["term_backends"]
    assert "telnet" in snap["term_backends"]
    by_name = {e["name"]: e["host_families"] for e in snap["transfer_backends"]}
    assert by_name["scp"] == ["unix"]
    assert by_name["console"] == ["embedded"]


# ---------------------------------------------------------------------------
# _json_safe_default — pure function table
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (inspect.Parameter.empty, None),
        ([1, 2, "x"], [1, 2, "x"]),
        (object(), None),
        ([{1, 2}], None),  # non-serializable list → json.dumps TypeError → None
    ],
)
def test_json_safe_default(value: object, expected: object) -> None:
    """_json_safe_default coerces each supported form correctly."""
    assert cc._json_safe_default(value) == expected


# ---------------------------------------------------------------------------
# serialize_options — skip-gate tests
# ---------------------------------------------------------------------------


def test_serialize_options_records_a_plain_positional_argument() -> None:
    """A parameter with no default and no ``typer.Option`` is the argument Typer makes of it."""

    def cb(x: int) -> None: ...

    [x] = cc.serialize_options(cb, command_name="cb")
    assert (x["name"], x["kind"], x["flags"]) == ("x", "int", [])
    assert (x["row"]["flags"], x["row"]["takes_value"]) == ([], True)


def test_serialize_options_records_an_annotated_argument_without_option_metadata() -> None:
    """``Annotated`` with no Typer metadata and no default is an argument too."""

    def cb(x: Annotated[int, "meta-but-not-typer-Option"]) -> None: ...

    [x] = cc.serialize_options(cb, command_name="cb")
    assert x["row"]["flags"] == []


def test_serialize_options_records_a_typer_argument_with_its_row() -> None:
    def cb(target: Annotated[str, typer.Argument(help="The target.")]) -> None: ...

    [target] = cc.serialize_options(cb, command_name="cb")
    assert (target["kind"], target["help"]) == ("str", "The target.")
    assert target["row"]["flags"] == []


# ---------------------------------------------------------------------------
# collect_cli_commands — CLI_COMMANDS registry snapshot (third-party only)
# ---------------------------------------------------------------------------


def test_cache_round_trips_third_party_commands(tmp_path: Path, monkeypatch) -> None:
    """collect_cli_commands surfaces third-party specs in the cache shape."""
    monkeypatch.setenv("OTTO_HOME", str(tmp_path))
    from otto.cli.registry import CLI_COMMANDS, register_cli_command

    register_cli_command("e2etool", typer.Typer(name="e2etool"), help="Tool.")
    try:
        from otto.cli.registry import collect_cli_commands

        commands = collect_cli_commands()
        assert {
            "name": "e2etool",
            "help": "Tool.",
            "lab_free": False,
            "accepts_options": True,
        } in commands
    finally:
        CLI_COMMANDS.unregister(name="e2etool")


def test_collect_cli_commands_includes_decorator_registered_leaves() -> None:
    """A third-party ``@cli_command`` leaf is cached like a direct registration.

    The decorator registers by CALLING ``register_cli_command`` from inside
    ``otto.cli.registry``, so a caller-frame origin capture attributes the
    leaf to otto itself — and the built-in filter then drops it from the
    ``commands`` payload. That is how warm root help silently lost every
    decorated plugin leaf while groups registered by direct call survived.
    The registered origin must therefore be the module that APPLIED the
    decorator, and the leaf must survive collection.
    """
    from otto.cli.registry import CLI_COMMANDS, cli_command, collect_cli_commands

    @cli_command(name="_cc_probe_leaf", help="Probe leaf.", lab_free=True)
    async def _probe() -> None: ...

    try:
        assert CLI_COMMANDS.origin(name="_cc_probe_leaf") == __name__
        commands = {c["name"]: c for c in collect_cli_commands()}
        assert "_cc_probe_leaf" in commands
        assert commands["_cc_probe_leaf"]["help"] == "Probe leaf."
        assert commands["_cc_probe_leaf"]["lab_free"] is True
    finally:
        CLI_COMMANDS.unregister(name="_cc_probe_leaf")


def test_a_decorated_third_party_command_is_not_classified_built_in() -> None:
    """Built-in means otto REGISTERED it, whatever the command's callable is.

    ``acme_cli`` re-exposes one of otto's own functions as its own command
    through ``@cli_command``. The engine credits the module that applied the
    decorator, so the command is acme's and is cached for warm root help; a
    classifier that read the module of ``spec.loader`` would call it otto's
    and drop it.
    """
    import types

    from otto.cli.registry import CLI_COMMANDS, collect_cli_commands

    acme = types.ModuleType("acme_cli")
    source = (
        "from otto.cli.registry import cli_command\n"
        "from otto.version import get_version\n"
        "cli_command(name='acme-version', help='Acme version.', lab_free=True)(get_version)\n"
    )
    exec(compile(source, "<acme_cli>", "exec"), acme.__dict__)  # noqa: S102 — a synthetic plugin

    assert CLI_COMMANDS.origin(name="acme-version") == "acme_cli"
    commands = {c["name"]: c for c in collect_cli_commands()}
    assert commands["acme-version"] == {
        "name": "acme-version",
        "help": "Acme version.",
        "lab_free": True,
        "accepts_options": False,
    }


def test_collect_cli_commands_skips_otto_builtins() -> None:
    """Builtin commands (origin starting with 'otto.') are never cached."""
    from otto.cli.registry import collect_cli_commands

    names = {c["name"] for c in collect_cli_commands()}
    # 'run' is a builtin top-level command registered from otto.* — must be
    # excluded since builtins re-register on every real invocation anyway.
    assert "run" not in names


class TestCollectCliCommandChildren:
    """Third-party GROUP children serialize into the cache (fast-path tab
    completion of `otto <plugin-group> <TAB>` rebuilds stubs from them)."""

    def _collect_entry(self, name: str) -> dict:
        from otto.cli.registry import collect_cli_commands

        return next(c for c in collect_cli_commands() if c["name"] == name)

    def test_group_children_serialize_names_help_options(self) -> None:
        from otto.cli.registry import CLI_COMMANDS, register_cli_command

        grp = typer.Typer(name="grptool")

        @grp.command()
        def ping() -> None:
            """Pong."""

        @grp.command(name="re-set")
        def reset_cmd(
            force: Annotated[bool, typer.Option("--force", help="Force it.")] = False,
        ) -> None:
            """Reset."""

        register_cli_command("grptool", grp, help="Group tool.")
        try:
            children = {c["name"]: c for c in self._collect_entry("grptool")["commands"]}
            assert set(children) == {"ping", "re-set"}
            assert children["ping"]["help"] == "Pong."
            assert ["--force"] in [o["flags"] for o in children["re-set"]["options"]]
        finally:
            CLI_COMMANDS.unregister(name="grptool")

    def test_nested_group_recurses(self) -> None:
        from otto.cli.registry import CLI_COMMANDS, register_cli_command

        inner = typer.Typer(name="inner", help="Inner group.")

        @inner.command()
        def alpha() -> None: ...

        @inner.command()
        def beta() -> None: ...

        outer = typer.Typer(name="outer")
        outer.add_typer(inner)

        @outer.command()
        def top() -> None: ...

        register_cli_command("outer", outer, help="Outer.")
        try:
            children = {c["name"]: c for c in self._collect_entry("outer")["commands"]}
            assert set(children) == {"top", "inner"}
            inner_children = {c["name"] for c in children["inner"]["commands"]}
            assert inner_children == {"alpha", "beta"}
        finally:
            CLI_COMMANDS.unregister(name="outer")

    def test_string_loader_group_imports_at_cache_write(self, monkeypatch) -> None:
        import sys
        import types

        from otto.cli.registry import CLI_COMMANDS, register_cli_command

        app = typer.Typer(name="fptool")

        @app.command()
        def x() -> None: ...

        @app.command()
        def y() -> None: ...

        mod = types.ModuleType("fake_plugin_mod")
        mod.app = app  # ty: ignore[missing-attribute]
        monkeypatch.setitem(sys.modules, "fake_plugin_mod", mod)
        register_cli_command("fptool", "fake_plugin_mod:app", help="FP.")
        try:
            names = {c["name"] for c in self._collect_entry("fptool")["commands"]}
            assert names == {"x", "y"}
        finally:
            CLI_COMMANDS.unregister(name="fptool")

    def test_broken_loader_degrades_to_name_only(self) -> None:
        from otto.cli.registry import CLI_COMMANDS, register_cli_command

        register_cli_command("brokentool", "nonexistent_module_xyz:app", help="Broken.")
        try:
            entry = self._collect_entry("brokentool")
            assert entry["help"] == "Broken."
            assert "commands" not in entry
            assert "options" not in entry
        finally:
            CLI_COMMANDS.unregister(name="brokentool")

    def test_flattened_leaf_app_serializes_options(self) -> None:
        from otto.cli.registry import CLI_COMMANDS, register_cli_command

        solo = typer.Typer(name="solo")

        @solo.command()
        def solo_cmd(
            count: Annotated[int, typer.Option("--count", help="How many.")] = 1,
        ) -> None:
            """Solo."""

        register_cli_command("solotool", solo)
        try:
            entry = self._collect_entry("solotool")
            assert "commands" not in entry  # flattens to a leaf, not a group
            assert ["--count"] in [o["flags"] for o in entry["options"]]
        finally:
            CLI_COMMANDS.unregister(name="solotool")

    def test_a_named_single_command_sub_app_stays_a_group_and_a_nameless_one_merges(self) -> None:
        """Typer flattens only the top-level app: ``tool nest leaf`` keeps its ``nest``.

        A sub-app added with no name has its commands merged into its parent's,
        as Typer merges them.
        """
        from otto.cli.registry import CLI_COMMANDS, register_cli_command

        tool, nest, nameless = typer.Typer(), typer.Typer(), typer.Typer()

        @nest.command("leaf")
        def leaf() -> None: ...

        @nameless.command("merged")
        def merged() -> None: ...

        @tool.command("top")
        def top() -> None: ...

        tool.add_typer(nest, name="nest")
        tool.add_typer(nameless)
        register_cli_command("nesttool", tool)
        try:
            children = self._collect_entry("nesttool")["commands"]
            assert [c["name"] for c in children] == ["top", "nest", "merged"]
            assert [c["name"] for c in children[1]["commands"]] == ["leaf"]
            live = typer.main.get_command(tool)
            assert set(live.commands) == {"top", "nest", "merged"}
        finally:
            CLI_COMMANDS.unregister(name="nesttool")

    def test_a_sub_app_named_by_its_callback_is_recorded_under_the_name_typer_builds(self) -> None:
        """Typer names a sub-app added with no name from its registered callback second.

        ``typer.main.solve_typer_info_defaults`` reads the ``add_typer`` call,
        then the sub-app's ``registered_callback``, then ``typer.Typer(...)``.
        Typer 0.29's ``@sub.callback()`` takes no ``name=``, so the callback
        record is set as Typer stores it.
        """
        from typer.models import TyperInfo

        from otto.cli.registry import CLI_COMMANDS, register_cli_command

        tool, sub = typer.Typer(), typer.Typer()

        def named() -> None: ...

        @sub.command("leaf")
        def leaf() -> None: ...

        @tool.command("top")
        def top() -> None: ...

        sub.registered_callback = TyperInfo(name="named", callback=named)
        tool.add_typer(sub)
        register_cli_command("cbtool", tool)
        try:
            children = self._collect_entry("cbtool")["commands"]
            live = typer.main.get_command(tool)
            assert set(live.commands) == {"top", "named"}
            assert [c["name"] for c in children] == ["top", "named"]
            assert [c["name"] for c in children[1]["commands"]] == ["leaf"]
        finally:
            CLI_COMMANDS.unregister(name="cbtool")


# ---------------------------------------------------------------------------
# collect_docker_capable_host_ids — lab.json reading + docker_capable filter
# ---------------------------------------------------------------------------

_DOCKER_HOST = {
    "ip": "10.0.0.1",
    "element": "b",
    "board": "seed",
    "os_type": "unix",
    "docker_capable": True,
    "creds": [{"login": "user", "password": "pass"}],
    "resources": ["b"],
    "labs": ["lab"],
}
_NON_DOCKER_HOST = {
    "ip": "10.0.0.2",
    "element": "a",
    "board": "seed",
    "os_type": "unix",
    "docker_capable": False,
    "creds": [{"login": "user", "password": "pass"}],
    "resources": ["a"],
    "labs": ["lab"],
}


def _make_fake_project(tmp_path: Path) -> MagicMock:
    """Build a minimal fake Project whose lab path is tmp_path."""
    fake_project = MagicMock()
    fake_project.name = "sut"  # a scope record stores the name
    fake_project.root = tmp_path / "sut"
    fake_project.root.mkdir(parents=True, exist_ok=True)
    touch_settings(fake_project.root)
    fake_project.init = []
    fake_project.libs = []
    fake_project.tests = []
    # Pinned rather than left to the auto-attribute: `build_inventory` reads
    # the inventory tables from it, and a MagicMock's is not a table, which
    # reads as a malformed settings file — that takes out both the host
    # enumeration and (since a broken declaration is ephemeral) every cache WRITE.
    fake_project.settings = {}
    # One json source over tmp_path/lab — the built-in backend, which is what
    # these tests exercise.
    fake_project.lab_sources = json_lab_sources(fake_project.root, [tmp_path / "lab"])
    return fake_project


def test_collect_returns_only_capable_sorted(tmp_path: Path) -> None:
    """Only docker_capable hosts are returned, sorted, and bad entries are skipped."""
    lab_path = tmp_path / "lab"
    lab_path.mkdir(parents=True)
    # docker_capable host "b-seed", non-docker host "a-seed", and a docker_capable
    # entry whose identity cannot resolve. v2 keeps that skip per RECORD; a
    # malformed ELEMENT takes its whole file out of enumeration instead (see
    # tests/unit/labs/test_json_repository.py), which is why the junk entry
    # here is a bad host field rather than a non-dict.
    write_lab_json(
        lab_path / LAB_FILENAME,
        [
            _DOCKER_HOST,
            _NON_DOCKER_HOST,
            {**_DOCKER_HOST, "element": "junk", "slot": "not-an-int"},
        ],
    )
    project = _make_fake_project(tmp_path)

    result = cc.collect_docker_capable_host_ids([project])

    assert result == ["b-seed"]


def test_collect_skips_missing_file(tmp_path: Path) -> None:
    """A project whose lab path has no lab.json yields an empty list."""
    lab_path = tmp_path / "lab"
    lab_path.mkdir(parents=True)
    # Deliberately do NOT write lab.json
    project = _make_fake_project(tmp_path)

    assert cc.collect_docker_capable_host_ids([project]) == []


def test_collect_skips_non_list_elements_section(tmp_path: Path) -> None:
    """A lab.json whose ``elements`` section is not a JSON array is skipped.

    ``elements``, not the v1 ``hosts``: a document carrying ``hosts`` at all
    is now the migration error, so this test would go on passing on the WRONG
    branch — never reaching the section-type check it exists to cover.
    """
    lab_path = tmp_path / "lab"
    lab_path.mkdir(parents=True)
    (lab_path / LAB_FILENAME).write_text(json.dumps({"elements": {"not": "a list"}}))
    project = _make_fake_project(tmp_path)

    assert cc.collect_docker_capable_host_ids([project]) == []


# ---------------------------------------------------------------------------
# The names digest — init-module resolution branches + determinism
# ---------------------------------------------------------------------------


def test_collect_skips_corrupt_json(tmp_path: Path) -> None:
    """A lab.json with invalid JSON (JSONDecodeError branch) is silently skipped."""
    lab_path = tmp_path / "lab"
    lab_path.mkdir(parents=True)
    (lab_path / LAB_FILENAME).write_text("not valid json }{")
    project = _make_fake_project(tmp_path)

    assert cc.collect_docker_capable_host_ids([project]) == []


def test_collect_skips_invalid_host_dict(tmp_path: Path) -> None:
    """A docker_capable host dict that fails validation is silently skipped.

    The bad entry sits INSIDE an otherwise valid element, so the document
    parses and the skip under test is the per-host one in
    ``list_host_summaries`` — not a whole-file rejection, which would make the
    empty result prove nothing about host-level resilience.
    """
    lab_path = tmp_path / "lab"
    lab_path.mkdir(parents=True)
    # docker_capable=True but missing required fields (no 'ip', invalid os_type, etc.)
    bad_host = {"docker_capable": True, "os_type": "nonexistent_profile"}
    (lab_path / LAB_FILENAME).write_text(
        json.dumps(
            {"labs": {"x": {}}, "elements": [{"name": "x", "labs": ["x"], "hosts": [bad_host]}]}
        )
    )
    project = _make_fake_project(tmp_path)

    assert cc.collect_docker_capable_host_ids([project]) == []


# ── A host source that STALLS must not wedge the shell ───────────────────────


def test_a_hanging_host_source_is_bounded_not_waited_on(monkeypatch, caplog) -> None:
    """Failing was already contained; stalling was not.

    A custom `[lab]` backend is allowed to be a networked CMDB — that is the
    documented reason this cache exists — but on a cold cache the enumeration
    really runs, and an unreachable service would otherwise hang the user's
    TAB with no feedback until they interrupt it.

    Checked by behaviour, not the runner's speed (#1655). The deadline fires
    once the backend has hung
    (:func:`tests._fixtures.completion_deadline.expire_when`), so the names
    step, which does not hang, always finishes first. The call must come back
    while the backend is still hung, having waited on it only through that
    deadline, with the configured value. Any other wait the main thread
    makes with a timeout (a fixed ``join(2)``, ``sleep``, ``Event.wait`` or
    ``Future.result``, which wait on a ``Condition``) is recorded and fails
    the test, however fast the runner. An unbounded wait would block until
    the backend gives up, so the backend would no longer be alive when the
    call returns. A bare ``Lock.acquire(timeout=...)`` cannot be recorded (a
    C type); the round 2.0 s of the failure this replaced was no such wait.
    """
    import logging
    import threading

    monkeypatch.setenv(cc.HOST_SUMMARY_DEADLINE_ENV_VAR, "0.05")
    entered = threading.Event()
    release = threading.Event()

    def _never_returns(_project, _inventory, _profiles, _abandoned=None):
        entered.set()
        release.wait(30)  # released below, once the call is back

    deadlines = expire_when(monkeypatch, entered)
    fire = cc._await_worker
    hung: list[threading.Thread] = []
    in_deadline = threading.Event()
    other_waits: list[str] = []
    real_join = threading.Thread.join
    real_sleep = time.sleep
    real_cond_wait = threading.Condition.wait

    def _outside_the_deadline(what: str, timeout: float | None) -> None:
        if threading.current_thread() is threading.main_thread() and not in_deadline.is_set():
            other_waits.append(f"{what}({timeout})")

    def _through_the_deadline(thread: threading.Thread, deadline: float) -> None:
        in_deadline.set()
        try:
            fire(thread, deadline)
        finally:
            in_deadline.clear()
        if thread.is_alive():
            hung.append(thread)

    def _join_recorded(thread: threading.Thread, timeout: float | None = None) -> None:
        _outside_the_deadline("join", timeout)
        real_join(thread, timeout)

    def _sleep_recorded(seconds: float) -> None:
        _outside_the_deadline("sleep", seconds)
        real_sleep(seconds)

    def _cond_wait_recorded(cond: threading.Condition, timeout: float | None = None) -> bool:
        if timeout is not None:  # Thread.start waits, unbounded, for its thread to start
            _outside_the_deadline("Condition.wait", timeout)
        return real_cond_wait(cond, timeout)

    monkeypatch.setattr(cc, "_enumerate_host_summaries", _never_returns)
    monkeypatch.setattr(cc, "_await_worker", _through_the_deadline)
    monkeypatch.setattr(threading.Thread, "join", _join_recorded)
    monkeypatch.setattr(time, "sleep", _sleep_recorded)
    monkeypatch.setattr(threading.Condition, "wait", _cond_wait_recorded)
    monkeypatch.setattr(cc, "_SUMMARY_MEMO", {})
    project = MagicMock()
    project.name = "sut"  # a scope record stores the name
    project.root = Path("/nowhere-hang")

    try:
        with caplog.at_level(logging.WARNING, logger="otto.config.completion_cache"):
            result = cc.project_host_summaries(
                project, cc.InventoryResolution(), profiles=ProfileContext.empty()
            )
        still_hung = [thread.is_alive() for thread in hung]
    finally:
        release.set()

    assert result == []
    assert entered.is_set(), "positive control: the enumeration must actually have started"
    assert still_hung == [True], "the call must return while the backend is still hung"
    assert other_waits == [], f"waited outside the deadline: {other_waits}"
    # The names step, then the summaries: each bounded by the configured deadline.
    assert deadlines == [0.05, 0.05]
    assert any("did not answer within 0.05s" in r.message for r in caplog.records), caplog.text


def test_the_deadline_drop_carries_a_structured_marker(monkeypatch) -> None:
    """The deadline's drop is marked ``timed_out`` (#744).

    The cache writer must tell a deadline (an incomplete answer: served for
    the short TTL only) from a skip or a failure (an answer, cached with its
    reason for the full TTL) without matching the reason text, which is
    worded for people. Every other drop keeps the default, ``False``.
    """
    import threading

    entered = threading.Event()
    release = threading.Event()

    def _slow(_project, _inventory, _profiles, _abandoned=None):
        entered.set()
        release.wait(30)  # released below, once the call is back
        return cc.ProjectEnumeration()  # pragma: no cover — abandoned before it returns

    expire_when(monkeypatch, entered)  # the deadline passes once the backend is slow (#1655)
    monkeypatch.setattr(cc, "_enumerate_host_summaries", _slow)
    monkeypatch.setattr(cc, "_SUMMARY_MEMO", {})
    project = MagicMock()
    project.name = "sut"  # a scope record stores the name
    project.root = Path("/nowhere-slow")
    try:
        [drop] = cc.project_host_drops(
            project, cc.InventoryResolution(), profiles=ProfileContext.empty()
        )
    finally:
        release.set()
    assert drop.timed_out is True


@pytest.fixture(scope="module")
def deadline_of_a_module_fixture() -> float:
    """The deadline a module-scoped fixture sees, set up before any function-scoped one."""
    return cc._host_summary_deadline()


def test_a_test_not_about_the_deadline_gets_a_generous_one(
    deadline_of_a_module_fixture: float,
) -> None:
    """The root conftest's ``_generous_completion_deadline`` reaches every test and fixture.

    Without it a test of what completion offers has the 2 s default to finish
    in, and fails on a loaded runner with no hosts offered.
    """
    assert cc._host_summary_deadline() == float(GENEROUS_DEADLINE)
    assert deadline_of_a_module_fixture == float(GENEROUS_DEADLINE)


def test_a_working_host_source_is_untouched_by_the_deadline(monkeypatch) -> None:
    """The bound must not cost the normal path its answer."""
    from otto.labs import HostSummary

    expected = cc.ProjectEnumeration(summaries=[HostSummary(id="test1", labs=["unix"])])
    monkeypatch.setattr(
        cc,
        "_enumerate_host_summaries",
        lambda _project, _inventory, _profiles, _abandoned=None: expected,
    )
    monkeypatch.setattr(cc, "_SUMMARY_MEMO", {})
    project = MagicMock()
    project.name = "sut"  # a scope record stores the name
    project.root = Path("/nowhere-ok")
    assert (
        cc.project_host_summaries(
            project, cc.InventoryResolution(), profiles=ProfileContext.empty()
        )
        == expected.summaries
    )


def test_one_enumeration_per_project_however_many_collectors_ask(monkeypatch) -> None:
    """Three collectors enumerate the same project on one cache-write pass.

    Un-memoized, a stalled backend cost three deadlines — and worse, could
    time out for one collector and not another, writing a cache where
    `otto host <TAB>` is full and `otto docker --parent <TAB>` is empty, served
    for the whole TTL.
    """
    from otto.labs import HostSummary

    calls = 0

    def _count(_project, _inventory, _profiles, _abandoned=None):
        nonlocal calls
        calls += 1
        return cc.ProjectEnumeration(summaries=[HostSummary(id="test1", labs=["unix"])])

    monkeypatch.setattr(cc, "_enumerate_host_summaries", _count)
    monkeypatch.setattr(cc, "_SUMMARY_MEMO", {})
    project = MagicMock()
    project.name = "sut"  # a scope record stores the name
    project.root = Path("/memo")

    for _ in range(3):
        assert [
            s.id
            for s in cc.project_host_summaries(
                project, cc.InventoryResolution(), profiles=ProfileContext.empty()
            )
        ] == ["test1"]
    assert calls == 1, f"enumerated {calls} times for one project"


def test_the_deadline_is_overridable_for_a_merely_slow_backend(monkeypatch) -> None:
    """Giving up costs the user ALL host completion until the backend speeds up.

    A module constant would leave an affected team no recourse, so the bound
    is an env var — otherwise the fix for "my CMDB takes 3s" is "patch otto".
    """
    monkeypatch.delenv(cc.HOST_SUMMARY_DEADLINE_ENV_VAR, raising=False)
    assert cc._host_summary_deadline() == cc.HOST_SUMMARY_DEADLINE_SECONDS

    monkeypatch.setenv(cc.HOST_SUMMARY_DEADLINE_ENV_VAR, "7.5")
    assert cc._host_summary_deadline() == 7.5

    # Garbage and non-positive values fall back rather than disabling the bound.
    for bad in ("", "soon", "0", "-1"):
        monkeypatch.setenv(cc.HOST_SUMMARY_DEADLINE_ENV_VAR, bad)
        assert cc._host_summary_deadline() == cc.HOST_SUMMARY_DEADLINE_SECONDS, bad


def test_a_backend_that_explodes_does_not_reach_the_terminal(monkeypatch, capsys) -> None:
    """`_bounded` runs `work` on a thread, so an escape hits threading.excepthook
    and prints a full traceback to the user's terminal mid-TAB — which is
    exactly what this function's "never crashes the shell" contract forbids."""

    def _explodes(_project, _inventory, _profiles, _abandoned=None):
        raise KeyboardInterrupt  # a BaseException: `except Exception` misses it

    monkeypatch.setattr(cc, "_enumerate_host_summaries", _explodes)
    monkeypatch.setattr(cc, "_SUMMARY_MEMO", {})
    project = MagicMock()
    project.name = "sut"  # a scope record stores the name
    project.root = Path("/boom")

    assert (
        cc.project_host_summaries(
            project, cc.InventoryResolution(), profiles=ProfileContext.empty()
        )
        == []
    )
    assert "Traceback" not in capsys.readouterr().err


def test_declining_loader_module_does_not_escape_collect_cli_commands(monkeypatch, tmp_path):
    """A third-party loader module that DECLINES to load must not brick every command.

    ``collect_cli_commands`` imports each non-otto command's ``"pkg.mod:attr"``
    loader. A module-level ``pytest.importorskip`` there raises ``Skipped`` —
    rooted at ``BaseException``, so an ``except Exception`` seam misses it. It
    would escape a sub-cache build (the ``registered`` builder collects the
    commands) and, on the full path, every command including ``otto --help``.
    """
    import sys

    from otto.cli.registry import CLI_COMMANDS, CommandSpec

    mod = tmp_path / "declining_loader.py"
    mod.write_text("import pytest\npytest.importorskip('otto_no_such_optional_dep')\napp = None\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "declining_loader", raising=False)

    spec = CommandSpec(name="probecmd", loader="declining_loader:app", help="probe")
    # Registered from a synthetic third-party module (attribution is by calling
    # frame), so `collect_cli_commands`, which skips anything whose origin starts
    # with "otto.", sees it; the root registry isolation removes it after the test.
    code = compile("CLI_COMMANDS.register(name='probecmd', entry=spec)", "<thirdparty.pkg>", "exec")
    exec(code, {"__name__": "thirdparty.pkg", "CLI_COMMANDS": CLI_COMMANDS, "spec": spec})  # noqa: S102
    assert CLI_COMMANDS.origin(name="probecmd") == "thirdparty.pkg"

    try:
        out = cli_registry.collect_cli_commands()
    except BaseException as exc:  # the escape IS the defect under test
        raise AssertionError(
            f"collect_cli_commands() let {type(exc).__name__} escape: {exc!r}"
        ) from exc
    # Contained: the command still appears, name-only, with no child metadata.
    entry = next(e for e in out if e["name"] == "probecmd")
    assert "commands" not in entry
    assert "options" not in entry


# ── docker use-case names: collected across projects ─────────────────────────


def _cache_project(tmp_path: Path, name: str = "sut") -> MagicMock:
    """A project double the collectors will actually read.

    ``settings = {}`` is not decoration: bootstrap reads a project's
    inventory tables from its raw ``settings`` through
    :func:`otto.inventory.config.inventory_declaration`, and a MagicMock
    auto-attribute there is not a table, which that reader refuses as a
    malformed settings file. An empty dict is a project that declares none.
    """
    project = MagicMock()
    project.name = "sut"  # a scope record stores the name
    project.root = tmp_path / name
    project.root.mkdir()
    touch_settings(project.root)
    project.init = []
    project.libs = []
    project.tests = []
    project.settings = {}
    return project


def _use_case(name: str):
    from otto.config.scope import DockerUseCase

    return DockerUseCase(name=name, composes=("core",))


def test_collect_docker_use_case_names_dedupes_across_projects(tmp_path: Path) -> None:
    """One name declared by three projects is ONE use-case — that sharing is the
    whole mechanism (spec §3.1), not three completions of the same word."""
    a = _cache_project(tmp_path, "a")
    a.docker_settings.use_cases = (_use_case("integration"), _use_case("soak"))
    b = _cache_project(tmp_path, "b")
    b.docker_settings.use_cases = (_use_case("integration"),)

    assert cc.collect_docker_use_case_names([a, b]) == ["integration", "soak"]


@pytest.mark.parametrize(
    ("key", "bad"),
    [("host_classes_by_id", ["not", "a", "dict"]), ("docker_use_cases", "integration")],
)
def test_a_malformed_value_fails_its_keys_check(key, bad):
    """A value every consumer indexes or iterates: anything else reads as invalid, not a crash.

    ``docker_use_cases`` as a string would be iterated one character at a time.
    """
    assert not cc.names_key_valid({key: bad}, key)


def test_the_workspace_cache_home_is_none_when_the_cache_is_off(cache_off, tmp_path):
    assert cc.workspace_cache_home() is None
    assert cc.workspace_cache_home(tmp_path) is None


def test_the_workspace_cache_home_is_the_given_home_when_on(tmp_path):
    assert cc.workspace_cache_home(tmp_path) == tmp_path
