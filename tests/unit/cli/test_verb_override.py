"""A host class that overrides a verb keeps it on the command line.

An override of a ``@cli_exposed`` verb stays a verb with no decorator of its
own. It inherits the verb's presentation field by field (CLI name, help,
success message, unfolded errors: a definition that states one wins over the
ones it overrides), but a replacement body makes none of the promises of the
body it replaces: it is gated, scoped, gets no dry-run preview and gets an
output directory unless the decorator on that very function says otherwise.
``@cli_hidden`` takes an inherited verb off a class's menu on purpose, and a
class below may expose it again.
"""

import json
from pathlib import Path
from typing import Annotated, Any

import pytest
import typer
from typer.testing import CliRunner

from otto.cli.expose import HostGroup, collect_exposed_methods, verb_command
from otto.cli.invoke import DRY_RUN_PREVIEW_ATTR, GATE_ATTR, OUTPUT_DIR_ATTR, SCOPED_ATTR
from otto.host.docker_host import DockerContainerHost
from otto.host.embedded_host import EmbeddedHost, ZephyrHost
from otto.host.local_host import LocalHost
from otto.host.remote_host import RemoteHost
from otto.host.unix_host import UnixHost
from otto.utils import Opt, cli_exposed
from tests._fixtures.dispatch import DispatchRunner
from tests.unit.templating import conftest as _templating

# The templating conftest's fixture: a private OTTO_HOME.
otto_home = _templating.otto_home

STOCK_CLASSES: tuple[type, ...] = (
    RemoteHost,
    UnixHost,
    EmbeddedHost,
    ZephyrHost,
    LocalHost,
    DockerContainerHost,
)

STOCK_MARKS_PATH = Path(__file__).with_name("stock_verb_marks.json")
"""Every stock class's verbs, their marks and options, as otto shipped them before this rule.

Recorded with the release before overrides kept their verbs, so a change here
is a change to what ``otto host`` offers for otto's own classes. Each distinct
record is stored once, with the ``"<class> <verb>"`` pairs that share it."""

_NOT_THE_VERBS_OWN = {"help", "install_completion", "show_completion"}
"""Parameters every synthesized command carries, whatever its verb."""


def _json_value(value: object) -> object:
    """*value* as JSON can hold it: a scalar as is, anything else by its ``repr``."""
    return value if value is None or isinstance(value, bool | int | float | str) else repr(value)


def verb_record(cmd: Any, success: object, unfolded: object, attr: str) -> dict[str, object]:
    """What ``otto host`` shows and does for one verb: its command's marks and options."""
    from otto.config._typer import built_spellings

    return {
        "attr": attr,
        "help": cmd.help,
        "success": success,
        "unfolded_errors": bool(unfolded),
        "output_dir": getattr(cmd.callback, OUTPUT_DIR_ATTR, None),
        "dry_run_preview": getattr(cmd.callback, DRY_RUN_PREVIEW_ATTR, None),
        "gate": getattr(cmd.callback, GATE_ATTR, None),
        "scoped": getattr(cmd.callback, SCOPED_ATTR, None),
        "options": [
            {
                "name": p.name,
                "kind": p.param_type_name,
                "spellings": built_spellings(p),
                "type": p.bare_type(),
                "nargs": p.nargs,
                "required": p.required,
                "default": _json_value(p.default),
            }
            for p in cmd.params
            if p.name not in _NOT_THE_VERBS_OWN
        ],
    }


def stock_records(classes: "list[type]") -> list[dict[str, object]]:
    """Group every verb of *classes* by its record: each distinct record once, with its pairs."""
    from otto.cli.expose import verb_marks

    records: dict[str, dict[str, object]] = {}
    pairs: dict[str, list[str]] = {}
    for cls in classes:
        for name, attr in sorted(collect_exposed_methods(cls).items()):
            marks = verb_marks(cls, attr)
            assert marks is not None
            cmd = verb_command(cls, name, attr)
            record = verb_record(cmd, marks.success, marks.unfolded_errors, attr)
            key = json.dumps(record, sort_keys=True)
            records[key] = record
            pairs.setdefault(key, []).append(f"{cls.__name__} {name}")
    grouped = [{**records[key], "verbs": pairs[key]} for key in records]
    return sorted(grouped, key=lambda r: json.dumps(r, sort_keys=True))


def test_the_verbs_of_every_stock_class_are_pinned() -> None:
    from otto.host.host import BaseHost

    pinned = json.loads(STOCK_MARKS_PATH.read_text(encoding="utf-8"))
    assert stock_records([BaseHost, *STOCK_CLASSES]) == pinned


def _entry(cls: type) -> object:
    """A host-class record for a class the CLI reads, never registered."""
    from otto.host.os_profile import HostClassEntry
    from otto.host.specs import UnixHostSpec

    return HostClassEntry(cls, UnixHostSpec)  # type: ignore[arg-type] — read by the CLI only


def _plain_override(base: type, attr: str, calls: list[dict[str, Any]]) -> type:
    """A subclass of *base* that overrides *attr* with no decorator and records each call.

    The override takes ``*args, **kwargs``, so its options come from the
    definition it overrides. ``close`` does nothing: the instance is never
    built, so nothing is open.
    """

    async def override(self: object, *args: object, **kwargs: Any) -> None:
        calls.append(kwargs)

    # Its own name, as a method written under it has: decorating it later
    # keeps the verb's spelling.
    override.__name__ = attr

    async def close(self: object) -> None:
        return None

    sub = type(f"Plain{base.__name__}", (base,), {attr: override, "close": close})
    sub.__abstractmethods__ = frozenset()  # ty: ignore[invalid-assignment]
    return sub


def _host_app(
    monkeypatch: pytest.MonkeyPatch, cls: type, host: object | None = None
) -> typer.Typer:
    """``otto host`` with *cls* the only class and the class of every host id."""
    import otto.host.os_profile as op

    monkeypatch.setattr(op, "HOST_CLASSES", {"stock": _entry(cls)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda host_id: cls)
    app = typer.Typer(name="host", cls=HostGroup)

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")) -> None:
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    return app


def _required_args(cmd: Any) -> list[str]:
    """A value for each required parameter of *cmd*, as typed on the command line."""
    args: list[str] = []
    for param in cmd.params:
        if not param.required:
            continue
        if param.param_type_name == "option":
            args.extend([param.opts[0], "x"])
        else:
            args.append("x")
    return args


def _command_marks(cmd: Any) -> dict[str, object]:
    """What the CLI shows of a verb's command: its help, options and callback marks."""
    return {
        "help": cmd.help,
        "params": [p.name for p in cmd.params],
        "output_dir": getattr(cmd.callback, OUTPUT_DIR_ATTR, None),
        "dry_run_preview": getattr(cmd.callback, DRY_RUN_PREVIEW_ATTR, None),
        "gate": getattr(cmd.callback, GATE_ATTR, None),
        "scoped": getattr(cmd.callback, SCOPED_ATTR, None),
    }


def _stock_verbs() -> list[Any]:
    return [
        pytest.param(cls, cli_name, attr, id=f"{cls.__name__}-{cli_name}")
        for cls in STOCK_CLASSES
        for cli_name, attr in sorted(collect_exposed_methods(cls).items())
    ]


@pytest.mark.parametrize(("base", "cli_name", "attr"), _stock_verbs())
def test_an_override_without_the_decorator_keeps_the_verb(
    base: type, cli_name: str, attr: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every stock verb, overridden with no decorator: same name, same marks, the override runs."""
    from otto.cli.expose import verb_marks

    calls: list[dict[str, Any]] = []
    sub = _plain_override(base, attr, calls)
    assert collect_exposed_methods(sub).get(cli_name) == attr

    base_cmd = verb_command(base, cli_name, attr)
    sub_cmd = verb_command(sub, cli_name, attr)
    # A replacement body defaults to gated, scoped, no preview and an output
    # directory; only presentation fields are inherited.
    base_marks = verb_marks(base, attr)
    assert base_marks is not None
    expected = {
        **_command_marks(base_cmd),
        "dry_run_preview": False,
        "gate": True,
        "scoped": True,
        "output_dir": True,
    }
    assert _command_marks(sub_cmd) == expected
    assert verb_marks(sub, attr).unfolded_errors == base_marks.unfolded_errors

    host = object.__new__(sub)
    app = _host_app(monkeypatch, sub, host)
    result = DispatchRunner().invoke(app, ["h1", cli_name, *_required_args(base_cmd)])
    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    success = verb_marks(base, attr).success
    assert (success or "done") in result.output


class _Mid(UnixHost):
    @cli_exposed(success="The board rebooted.")
    async def reboot(self, *, hard: bool = False) -> None: ...  # ty: ignore[invalid-method-override]


class _Leaf(_Mid):
    async def reboot(self, **kwargs: Any) -> None: ...  # ty: ignore[invalid-method-override]


class _Described(UnixHost):
    @cli_exposed(help_="Describe the board its own way.")
    async def describe(self, *args: Any, **kwargs: Any) -> Any: ...


def _without(marks: object, *fields: str) -> dict[str, object]:
    """*marks* as a dict without *fields*; leaving out a function leaves out where it is defined."""
    from dataclasses import asdict

    left_out = {*fields, *(f"{f}_name" for f in fields if f in ("body", "signature"))}
    return {k: v for k, v in asdict(marks).items() if k not in left_out}  # type: ignore[call-overload]


def test_a_field_an_override_states_changes_only_that_field() -> None:
    from otto.cli.expose import verb_marks

    base, described = verb_marks(UnixHost, "describe"), verb_marks(_Described, "describe")
    assert described.help == "Describe the board its own way."
    assert base.help != described.help
    body = ("help", "gate", "dry_run_preview", "output_dir", "scoped", "body")
    assert _without(described, *body) == _without(base, *body)
    # describe's body contacts no host, is safe under --dry-run and writes no
    # run tree; this replacement body has not said so.
    assert (base.gate, base.dry_run_preview, base.output_dir) == (False, True, False)
    assert (described.gate, described.dry_run_preview, described.output_dir) == (True, False, True)


def test_two_levels_of_subclass_inherit_field_by_field() -> None:
    from otto.cli.expose import verb_marks

    base, mid, leaf = (verb_marks(c, "reboot") for c in (UnixHost, _Mid, _Leaf))
    assert mid.success == leaf.success == "The board rebooted."
    assert base.success != mid.success
    shown = ("success", "signature", "body")
    assert _without(leaf, *shown) == _without(base, *shown)
    # The leaf names no parameter: its options are its parent's, which names one.
    assert leaf.signature is _Mid.__dict__["reboot"]


def test_an_override_naming_its_parameters_keeps_its_own_signature() -> None:
    from otto.cli.expose import verb_marks

    assert verb_marks(_Mid, "reboot").signature is _Mid.__dict__["reboot"]


def test_an_override_runs_with_the_options_it_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """A custom ``reboot`` with no decorator: on the menu, its own option, its body runs."""
    seen: list[bool] = []

    class Board(UnixHost):
        async def reboot(self, *, hard: bool = False) -> None:  # ty: ignore[invalid-method-override]
            seen.append(hard)

        async def close(self) -> None:
            return None

    app = _host_app(monkeypatch, Board, object.__new__(Board))
    menu = CliRunner().invoke(app, ["b1", "--help"])
    assert menu.exit_code == 0, menu.output
    assert "reboot" in menu.output
    verb_help = CliRunner().invoke(app, ["b1", "reboot", "--help"])
    assert verb_help.exit_code == 0, verb_help.output
    assert "--hard" in verb_help.output
    assert "--wait" not in verb_help.output  # the override's own signature, not the base's
    result = DispatchRunner().invoke(app, ["b1", "reboot", "--hard"])
    assert result.exit_code == 0, result.output
    assert seen == [True]


def _hidden_classes() -> "tuple[type, type]":
    from otto.utils import cli_hidden

    class Quiet(UnixHost):
        @cli_hidden
        async def reboot(self, **kwargs: Any) -> None: ...  # ty: ignore[invalid-method-override]

    class Loud(Quiet):
        @cli_exposed
        async def reboot(self, **kwargs: Any) -> None: ...  # ty: ignore[invalid-method-override]

    return Quiet, Loud


def test_cli_hidden_hides_and_a_class_below_exposes_again() -> None:
    from otto.cli.expose import verb_marks

    quiet, loud = _hidden_classes()
    assert "reboot" not in collect_exposed_methods(quiet)
    assert verb_marks(quiet, "reboot") is None
    assert collect_exposed_methods(loud)["reboot"] == "reboot"
    assert _without(verb_marks(loud, "reboot"), "signature", "body") == _without(
        verb_marks(UnixHost, "reboot"), "signature", "body"
    )


def test_cli_hidden_leaves_the_method_untouched() -> None:
    from otto.utils import cli_hidden

    async def verb(self: object) -> None: ...

    assert cli_hidden(verb) is verb


def test_a_hidden_verb_is_off_the_menu_and_no_such_command(monkeypatch: pytest.MonkeyPatch) -> None:
    quiet, _loud = _hidden_classes()
    app = _host_app(monkeypatch, quiet)
    menu = CliRunner().invoke(app, ["q1", "--help"])
    assert menu.exit_code == 0, menu.output
    assert "reboot" not in menu.output
    assert "shutdown" in menu.output
    typed = CliRunner().invoke(app, ["q1", "reboot"])
    assert typed.exit_code == 2
    assert "No such command 'reboot'" in typed.output


def test_tab_completion_lists_an_overridden_verb(monkeypatch: pytest.MonkeyPatch) -> None:
    """Completion scopes by the cached class map; the class's override is on its menu."""
    from types import SimpleNamespace

    from otto.host.os_profile import register_host_class

    class Board(UnixHost):
        async def reboot(self, *, hard: bool = False) -> None: ...  # ty: ignore[invalid-method-override]

    quiet, _loud = _hidden_classes()
    register_host_class("board", Board)  # undone by `_isolate_registries`
    register_host_class("quiet", quiet)
    classes = {"b1": Board, "q1": quiet}
    monkeypatch.setattr("otto.cli.expose.cached_host_class_for_id", classes.get)
    group = HostGroup(name="host")

    def tab(host_id: str) -> list[str]:
        ctx = SimpleNamespace(resilient_parsing=True, params={"host_id": host_id}, parent=None)
        return group.list_commands(ctx)

    assert "reboot" in tab("b1")
    assert "reboot" not in tab("q1")
    ctx = SimpleNamespace(resilient_parsing=True, params={"host_id": "b1"}, parent=None)
    names = {p.name for p in group.get_command(ctx, "reboot").params}
    assert "hard" in names
    assert "wait" not in names  # the override's own signature


def test_the_completion_cache_records_an_overridden_verb_from_its_rows() -> None:
    """The cache's view of a project class holds its override, rebuilt from its own rows."""
    from otto.cli.main import PENDING_SUBCMD_ARGS_KEY
    from otto.cli.main import app as otto_app
    from otto.config.completion_tree import serialize_tree
    from otto.host.os_profile import register_host_class
    from otto.subcache import full_row

    class Board(UnixHost):
        async def reboot(self, *, hard: bool = False) -> None: ...  # ty: ignore[invalid-method-override]

    quiet, _loud = _hidden_classes()
    register_host_class("board", Board)  # undone by `_isolate_registries`
    register_host_class("quiet", quiet)
    tree = serialize_tree(typer.main.get_command(otto_app), pending_key=PENDING_SUBCMD_ARGS_KEY)
    views = tree.tree["host_classes"]
    reboot = views["board"]["reboot"]
    assert "inherits" not in reboot
    names = {full_row(p)["name"] for p in reboot["params"]}
    assert "hard" in names
    assert "wait" not in names  # the override's own signature
    assert views["board"]["ls"].get("inherits") == "unix"
    assert "reboot" not in views["quiet"]


def _lab_board(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, describe: Any) -> type:
    """Register a class ``board`` whose ``describe`` is *describe*; lab ``bench`` holds it."""
    from otto.host.os_profile import register_host_class
    from tests.unit.cli.test_host_describe import _bench

    board = type("Board", (UnixHost,), {"describe": describe})
    register_host_class("board", board)  # undone by `_isolate_registries`
    _bench(tmp_path, monkeypatch, os_type="board")
    return board


def test_a_registered_class_from_lab_data_runs_its_override(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, otto_home: Any
) -> None:
    """``otto host <id> describe`` runs a registered class's undecorated override end to end."""
    from tests._fixtures.example_project import invoke_app

    ran: list[str] = []

    async def describe(self: Any, **kwargs: Any) -> str:
        ran.append(self.id)
        return "the board describes itself"

    _lab_board(tmp_path, monkeypatch, describe)
    result = invoke_app("-l", "bench", "host", "dut", "describe")
    assert result.exit_code == 0, result.output
    assert ran == ["dut"]
    assert "the board describes itself" in result.stdout
    listed = invoke_app("-l", "bench", "host", "dut", "--help")
    assert listed.exit_code == 0, listed.output
    assert "describe" in listed.stdout


def test_an_undecorated_describe_override_is_gated_and_stopped_under_dry_run(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, otto_home: Any
) -> None:
    """Its body has not said it contacts no host, nor that it is safe under ``--dry-run``."""
    from otto.utils import DRY_RUN_HEADLINE
    from tests._fixtures.example_project import invoke_app
    from tests.unit.cli.test_host_describe import _refusing_gate

    ran: list[str] = []

    async def describe(self: Any, **kwargs: Any) -> str:
        ran.append(self.id)
        return "the board describes itself"

    _lab_board(tmp_path, monkeypatch, describe)
    dry = invoke_app("-n", "-l", "bench", "host", "dut", "describe")
    assert dry.exit_code == 0, dry.output
    assert DRY_RUN_HEADLINE in dry.output
    assert ran == []
    asked = _refusing_gate(monkeypatch)
    gated = invoke_app("-l", "bench", "host", "dut", "describe")
    assert gated.exit_code != 0, gated.output
    assert asked == ["evaluate"]
    assert ran == []


def test_a_describe_override_that_states_both_promises_behaves_as_the_stock_verb(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, otto_home: Any
) -> None:
    from tests._fixtures.example_project import invoke_app
    from tests.unit.cli.test_host_describe import _refusing_gate

    ran: list[str] = []

    @cli_exposed(gate=False, dry_run_preview=True)
    async def describe(self: Any, **kwargs: Any) -> str:
        ran.append(self.id)
        return "the board describes itself"

    _lab_board(tmp_path, monkeypatch, describe)
    asked = _refusing_gate(monkeypatch)
    real = invoke_app("-l", "bench", "host", "dut", "describe")
    assert real.exit_code == 0, real.output
    dry = invoke_app("-n", "-l", "bench", "host", "dut", "describe")
    assert dry.exit_code == 0, dry.output
    assert "the board describes itself" in dry.stdout
    assert ran == ["dut", "dut"]
    assert asked == []


def _preview_verbs() -> list[Any]:
    from otto.cli.expose import verb_marks

    return [
        pytest.param(cls, cli_name, attr, id=f"{cls.__name__}-{cli_name}")
        for cls in STOCK_CLASSES
        for cli_name, attr in sorted(collect_exposed_methods(cls).items())
        if getattr(verb_marks(cls, attr), "dry_run_preview", False)
    ]


def _dry_run(monkeypatch: pytest.MonkeyPatch, sub: type, cli_name: str, args: list[str]) -> Any:
    """Run ``otto host h1 <cli_name> <args>`` for a host of *sub* under ``--dry-run``."""
    from types import SimpleNamespace

    from tests.conftest import active_context

    empty_lab = SimpleNamespace(lab=SimpleNamespace(hosts={}))
    monkeypatch.setattr("otto.run_context.get_context", lambda: empty_lab)
    app = _host_app(monkeypatch, sub, object.__new__(sub))
    with active_context(dry_run=True):
        return DispatchRunner().invoke(app, ["h1", cli_name, *args])


@pytest.mark.parametrize(("base", "cli_name", "attr"), _preview_verbs())
def test_an_undecorated_override_of_a_preview_verb_is_stopped_under_dry_run(
    base: type, cli_name: str, attr: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every stock verb whose body runs under ``--dry-run``: an override's body does not."""
    from otto.utils import DRY_RUN_HEADLINE

    calls: list[dict[str, Any]] = []
    sub = _plain_override(base, attr, calls)
    args = _required_args(verb_command(base, cli_name, attr))
    result = _dry_run(monkeypatch, sub, cli_name, args)
    assert result.exit_code == 0, result.output
    assert calls == []
    assert DRY_RUN_HEADLINE in result.output


@pytest.mark.parametrize(("base", "cli_name", "attr"), _preview_verbs())
def test_an_override_that_says_it_previews_runs_under_dry_run(
    base: type, cli_name: str, attr: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    sub = _plain_override(base, attr, calls)
    setattr(sub, attr, cli_exposed(dry_run_preview=True)(sub.__dict__[attr]))
    args = _required_args(verb_command(base, cli_name, attr))
    result = _dry_run(monkeypatch, sub, cli_name, args)
    assert result.exit_code == 0, result.output
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("cls", "attr"), [(UnixHost, "exists"), (UnixHost, "lsmod"), (UnixHost, "probe")]
)
def test_a_replacement_body_gets_an_output_directory_unless_it_says_otherwise(
    cls: type, attr: str
) -> None:
    from otto.cli.expose import verb_marks

    base = verb_marks(cls, attr)
    assert base is not None
    assert base.output_dir is False
    plain = _plain_override(cls, attr, [])
    marks = verb_marks(plain, attr)
    assert marks is not None
    assert marks.output_dir is True
    stated = _plain_override(cls, attr, [])
    setattr(stated, attr, cli_exposed(output_dir=False)(stated.__dict__[attr]))
    marks = verb_marks(stated, attr)
    assert marks is not None
    assert marks.output_dir is False
    cli_name = attr.replace("_", "-")
    assert getattr(verb_command(plain, cli_name, attr).callback, OUTPUT_DIR_ATTR) is True
    assert getattr(verb_command(stated, cli_name, attr).callback, OUTPUT_DIR_ATTR) is False


def test_repair_is_among_the_preview_verbs_tested() -> None:
    assert "UnixHost-repair" in {p.id for p in _preview_verbs()}


_SAFE_BODY = {"gate": True, "scoped": True, "dry_run_preview": False, "output_dir": True}
"""What a replacement body gets for the four promises it has not made itself."""


def _body_promises(marks: Any) -> dict[str, object]:
    return {field: getattr(marks, field) for field in _SAFE_BODY}


class _Unscoped(UnixHost):
    @cli_exposed(gate=False, dry_run_preview=True, output_dir=False)
    async def survey(self) -> None:
        """Survey the board."""

    setattr(survey, SCOPED_ATTR, False)


@pytest.mark.parametrize(
    ("cls", "attr"),
    [(UnixHost, "describe"), (UnixHost, "put"), (UnixHost, "exists"), (_Unscoped, "survey")],
)
def test_a_wrapped_replacement_body_makes_none_of_the_promises_it_copied(
    cls: type, attr: str
) -> None:
    """``functools.wraps`` copies the marks of the function it wraps; only presentation counts."""
    import functools
    import inspect

    from otto.cli.expose import verb_marks

    original = inspect.getattr_static(cls, attr)

    @functools.wraps(original)
    async def replacement(self: Any, *args: Any, **kwargs: Any) -> None: ...

    sub = type("Wrapped", (cls,), {attr: replacement})
    base, marks = verb_marks(cls, attr), verb_marks(sub, attr)
    assert base is not None
    assert marks is not None
    assert _body_promises(marks) == _SAFE_BODY
    assert (marks.cli_name, marks.success) == (base.cli_name, base.success)
    assert marks.help == base.help


def _first_load_fails(monkeypatch: pytest.MonkeyPatch, gate: Any) -> list[str]:
    """The first lab load meets a reservation backend that cannot answer; later ones build *gate*.

    Returns one ``"failed"`` or ``"built"`` per build, in order.
    """
    from otto.reservations.check import ReservationBackendError

    builds: list[str] = []

    def build(*args: Any, **kwargs: Any) -> Any:
        if not builds:
            builds.append("failed")
            raise ReservationBackendError("the scheduler is restarting")
        builds.append("built")
        return gate

    monkeypatch.setattr("otto.reservations.factory.build_reservation_gate", build)
    return builds


def _recording_gate(asked: list[str]) -> Any:
    """A reservation gate that admits every check and records each one."""
    from types import SimpleNamespace

    return SimpleNamespace(
        identity=None,
        evaluate=lambda: asked.append("evaluate"),
        check_hosts=lambda **_kw: asked.append("check_hosts"),
    )


@pytest.mark.parametrize(
    ("argv", "check"),
    [
        (["-l", "bench", "host", "dut", "describe"], "runs"),
        (["-n", "-l", "bench", "host", "dut", "describe"], "previews"),
        (["-n", "--probe", "-l", "bench", "host", "dut", "describe"], "no-dial"),
    ],
    ids=["plain", "dry-run", "probe"],
)
def test_after_a_failed_first_load_a_lab_of_otto_s_classes_behaves_as_on_main(
    argv: list[str], check: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, otto_home: Any
) -> None:
    """No reservation check, its preview under ``-n``, no dial under ``-n --probe``."""
    from tests._fixtures.example_project import invoke_app
    from tests.unit.cli.test_host_describe import _bench, _panel_body

    _bench(tmp_path, monkeypatch)
    dialed: list[Any] = []
    monkeypatch.setattr("otto.cli.probe.run_probe", dialed.append)
    asked: list[str] = []
    builds = _first_load_fails(monkeypatch, _recording_gate(asked))
    result = invoke_app(*argv)
    assert builds[0] == "failed"
    assert asked == []
    assert dialed == []
    if check == "no-dial":
        assert result.exit_code == 2, result.output
        assert "describe contacts no host; --probe has nothing to check" in result.output
        return
    assert result.exit_code == 0, result.output
    assert _panel_body(result.stdout)[0] == "dut  UnixHost"


def _shadowing(value: Any) -> type:
    return type("Shadowing", (UnixHost,), {"reboot": value, "__module__": __name__})


async def _async_body(*args: Any, **kwargs: Any) -> None: ...


def _sync_body(self: Any, **kwargs: Any) -> None: ...


@pytest.mark.parametrize(
    ("value", "what"),
    [
        (property(lambda self: None), "a property"),
        (3, "not callable"),
        (_sync_body, "not async"),
        (classmethod(_async_body), "a classmethod"),
        (staticmethod(_async_body), "a staticmethod"),
    ],
    ids=["property", "value", "sync", "classmethod", "staticmethod"],
)
def test_a_shadow_that_cannot_be_a_verb_is_off_the_menu_and_says_why(
    value: Any, what: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from otto.cli.expose import verb_marks

    cls = _shadowing(value)
    assert "reboot" not in collect_exposed_methods(cls)
    assert verb_marks(cls, "reboot") is None
    app = _host_app(monkeypatch, cls)
    menu = CliRunner().invoke(app, ["s1", "--help"])
    assert menu.exit_code == 0, menu.output
    assert "reboot" not in menu.output
    typed = CliRunner().invoke(app, ["s1", "reboot"])
    assert typed.exit_code == 2, typed.output
    flat = " ".join(typed.output.replace("│", " ").split())
    assert "Shadowing.reboot" in flat
    assert what in flat


def test_a_staticmethod_over_cli_hidden_is_hidden() -> None:
    from otto.cli.expose import verb_marks
    from otto.utils import cli_hidden

    async def hidden(*args: Any, **kwargs: Any) -> None: ...

    cls = _shadowing(staticmethod(cli_hidden(hidden)))
    assert "reboot" not in collect_exposed_methods(cls)
    assert verb_marks(cls, "reboot") is None


def test_an_override_with_only_star_args_keeps_the_refusal() -> None:
    """Dispatch passes keywords: ``(self, *args)`` cannot take the inherited options."""
    from otto.cli.expose import verb_marks

    class Positional(UnixHost):
        async def reboot(self, *args: Any) -> None: ...  # ty: ignore[invalid-method-override]

    marks = verb_marks(Positional, "reboot")
    assert marks is not None
    assert marks.signature is Positional.__dict__["reboot"]
    with pytest.raises(ValueError, match=r"\*args"):
        verb_command(Positional, "reboot", "reboot")


class _Renamed(UnixHost):
    @cli_exposed(name="restart")
    async def reboot(self, *args: Any, **kwargs: Any) -> None:  # ty: ignore[invalid-method-override]
        _RENAMED_CALLS.append(kwargs)

    async def close(self) -> None:
        return None


_RENAMED_CALLS: list[dict[str, Any]] = []


def test_a_renamed_override_takes_the_options_of_the_verb_it_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from otto.cli.expose import verb_marks

    marks = verb_marks(_Renamed, "reboot")
    assert marks is not None
    assert marks.cli_name == "restart"
    assert marks.signature is verb_marks(UnixHost, "reboot").signature
    app = _host_app(monkeypatch, _Renamed, object.__new__(_Renamed))
    shown = CliRunner().invoke(app, ["r1", "restart", "--help"])
    assert shown.exit_code == 0, shown.output
    assert "--hard" in shown.output
    monkeypatch.setattr("otto.cli.expose.cached_host_class_for_id", lambda host_id: _Renamed)
    group = HostGroup(name="host")
    tab = SimpleNamespace(resilient_parsing=True, params={"host_id": "r1"}, parent=None)
    assert "restart" in group.list_commands(tab)
    assert "hard" in {p.name for p in group.get_command(tab, "restart").params}
    _RENAMED_CALLS.clear()
    ran = DispatchRunner().invoke(app, ["r1", "restart", "--hard"])
    assert ran.exit_code == 0, ran.output
    assert len(_RENAMED_CALLS) == 1
    assert _RENAMED_CALLS[0]["hard"] is True


def test_a_copied_scope_opt_out_is_cleared_by_cli_exposed() -> None:
    """``@cli_exposed`` over ``@functools.wraps(unscoped)``: the copied opt-out does not count."""
    import functools

    from otto.cli.expose import verb_marks

    def unscoped_callback() -> None: ...

    setattr(unscoped_callback, SCOPED_ATTR, False)

    class Copied(UnixHost):
        @cli_exposed
        @functools.wraps(unscoped_callback)
        async def survey(self) -> None: ...

    marks = verb_marks(Copied, "survey")
    assert marks is not None
    assert marks.scoped is True
    assert SCOPED_ATTR not in vars(Copied.__dict__["survey"])


def test_a_scope_opt_out_set_after_cli_exposed_stays() -> None:
    from otto.cli.expose import verb_marks

    marks = verb_marks(_Unscoped, "survey")
    assert marks is not None
    assert marks.scoped is False
    again = cli_exposed(gate=False)(_Unscoped.__dict__["survey"])
    assert getattr(again, SCOPED_ATTR) is False


class _NamedBoard(UnixHost):
    @cli_exposed(name="reboot")
    async def board_reboot(self) -> None: ...


def test_a_stated_name_beats_one_that_is_only_the_method_s_name() -> None:
    class Board(_NamedBoard):
        async def reboot(self, **kwargs: Any) -> None:  # ty: ignore[invalid-method-override]
            ...

    assert collect_exposed_methods(_NamedBoard)["reboot"] == "board_reboot"
    assert collect_exposed_methods(Board)["reboot"] == "board_reboot"


def test_an_undecorated_override_keeps_the_stated_name_of_its_chain() -> None:
    class Child(_NamedBoard):
        async def board_reboot(self) -> None: ...

    assert collect_exposed_methods(Child)["reboot"] == "board_reboot"


class _Twice(UnixHost):
    @cli_exposed(name="kick")
    async def kick_once(self) -> None: ...

    @cli_exposed(name="kick")
    async def kick_twice(self) -> None: ...


def test_two_attributes_that_state_one_name_take_it_off_the_menu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from otto.cli.expose import verb_marks

    assert "kick" not in collect_exposed_methods(_Twice)
    assert verb_marks(_Twice, "kick_once") is None
    assert verb_marks(_Twice, "kick_twice") is None
    app = _host_app(monkeypatch, _Twice)
    typed = CliRunner().invoke(app, ["t1", "kick"])
    assert typed.exit_code == 2, typed.output
    flat = " ".join(typed.output.replace("│", " ").split())
    assert "_Twice.kick_once" in flat
    assert "_Twice.kick_twice" in flat


def test_a_wrapper_that_cannot_take_the_options_by_keyword_is_refused() -> None:
    """``@wraps(BaseHost.reboot)`` over ``(self, *args)``: the body cannot take ``--hard``."""
    import functools

    from otto.host.host import BaseHost

    class Positional(UnixHost):
        @functools.wraps(BaseHost.reboot)
        async def reboot(self, *args: Any) -> None:  # ty: ignore[invalid-method-override]
            ...

    with pytest.raises(
        ValueError,
        match=r"^Positional\.reboot: .* does not bind to Positional\.reboot as written: ",
    ):
        verb_command(Positional, "reboot", "reboot")


def test_a_replaced_write_file_keeps_its_data_masked_in_the_dry_run_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    sub = _plain_override(UnixHost, "write_file", calls)
    result = _dry_run(monkeypatch, sub, "write-file", ["/etc/motd", "--data", "hello there"])
    assert result.exit_code == 0, result.output
    assert calls == []
    assert "hello there" not in result.output
    assert "--data <hidden>" in result.output


def _broken_board() -> type:
    """A class whose own verbs cannot be built: a plain ``*args``, a ``partial``."""
    import functools

    async def _flash(self: Any, image: str, **kwargs: Any) -> None: ...

    class Broken(UnixHost):
        async def reboot(self, *args: Any) -> None: ...  # ty: ignore[invalid-method-override]

        flash = cli_exposed(functools.partial(_flash, image="fw.bin"))  # ty: ignore[invalid-argument-type]

        @cli_exposed
        async def fine(self) -> None: ...

    return Broken


def test_an_override_that_cannot_be_built_is_off_its_class_s_menu_with_its_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    broken = _broken_board()
    app = _host_app(monkeypatch, broken)
    group: Any = typer.main.get_command(app)
    real = SimpleNamespace(resilient_parsing=False, params={"host_id": "b1"}, parent=None, meta={})
    menu = group.scoped_names(real, broken)
    assert "fine" in menu
    assert not {"reboot", "flash"} & set(menu)
    typed = CliRunner().invoke(app, ["b1", "reboot"])
    assert typed.exit_code == 2, typed.output
    flat = " ".join(typed.output.replace("│", " ").split())
    # The class, the method and the reason.
    assert "No such command 'reboot': Broken.reboot: 'reboot': *args" in flat


def test_menu_building_never_raises_for_a_class_whose_verb_cannot_be_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import otto.host.os_profile as op

    broken = _broken_board()
    monkeypatch.setattr(op, "HOST_CLASSES", {"unix": _entry(UnixHost), "broken": _entry(broken)})
    group: Any = HostGroup(name="host")
    group._ensure_dynamic()
    assert "reboot" in group.commands
    assert "fine" in group.commands
    assert "flash" not in group.commands


class _Uploader(UnixHost):
    @cli_exposed(name="upload")
    async def write_file(  # ty: ignore[invalid-method-override]
        self, path: str, *, data: str, append: bool = False
    ) -> None: ...


class _Respelled(UnixHost):
    async def write_file(  # ty: ignore[invalid-method-override]
        self, path: str, *, payload: Annotated[str, Opt(name="--data")], append: bool = False
    ) -> None: ...


@pytest.mark.parametrize(
    ("cls", "cli_name"),
    [(_Uploader, "upload"), (_Respelled, "write-file")],
    ids=["renamed", "respelled"],
)
def test_the_mask_belongs_to_the_attribute_not_to_its_name_or_parameter_name(
    cls: type, cli_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _dry_run(monkeypatch, cls, cli_name, ["/etc/motd", "--data", "hello there"])
    assert result.exit_code == 0, result.output
    assert "hello there" not in result.output
    assert "--data <hidden>" in result.output


def test_an_override_whose_signature_a_call_with_the_options_cannot_bind_is_refused() -> None:
    import functools

    from otto.host.host import BaseHost

    class Needy(UnixHost):
        @functools.wraps(BaseHost.reboot)
        async def reboot(self, *, token: str, **kwargs: Any) -> None:  # ty: ignore[invalid-method-override]
            ...

    class PassesItOn(Needy):
        async def reboot(self, **kwargs: Any) -> None:  # ty: ignore[invalid-method-override]
            ...

    with pytest.raises(
        ValueError, match=r"^Needy\.reboot: .* does not bind to Needy\.reboot as written: "
    ):
        verb_command(Needy, "reboot", "reboot")
    with pytest.raises(
        ValueError, match=r"^PassesItOn\.reboot: .* does not bind to Needy\.reboot as written: "
    ):
        verb_command(PassesItOn, "reboot", "reboot")


def test_a_decorated_function_under_another_attribute_keeps_its_own_spelling() -> None:
    class Board(UnixHost):
        @cli_exposed
        async def flash_firmware(self) -> None: ...

        install = flash_firmware

    class Alone(UnixHost):
        @cli_exposed
        async def flash_firmware(self) -> None: ...

    class Other(UnixHost):
        install = Alone.__dict__["flash_firmware"]

    menu = collect_exposed_methods(Board)
    assert "flash-firmware" in menu
    assert "install" not in menu
    assert collect_exposed_methods(Other).get("flash-firmware") == "install"


def test_a_stated_other_name_is_another_verb_and_inherits_no_text() -> None:
    """``name="upload"`` on ``put``: neither put's help line nor "Transfer complete."."""
    from otto.cli.expose import verb_marks

    class Uploads(UnixHost):
        @cli_exposed(name="upload")
        async def put(self, *args: Any, **kwargs: Any) -> None:  # ty: ignore[invalid-method-override]
            """Upload through the board's own loader."""

    stock, renamed = verb_marks(UnixHost, "put"), verb_marks(Uploads, "put")
    assert stock is not None
    assert renamed is not None
    assert renamed.cli_name == "upload"
    assert renamed.success is None
    assert renamed.help == "Upload through the board's own loader."


def test_with_the_same_name_each_unstated_field_is_inherited_on_its_own() -> None:
    from otto.cli.expose import verb_marks

    class Restated(UnixHost):
        @cli_exposed(name="put", help_="Upload through the board's loader.")
        async def put(self, *args: Any, **kwargs: Any) -> None:  # ty: ignore[invalid-method-override]
            ...

    marks = verb_marks(Restated, "put")
    assert marks is not None
    assert marks.help == "Upload through the board's loader."
    assert marks.success == "Transfer complete."


class _Versioned(UnixHost):
    @staticmethod
    @cli_exposed(gate=False, output_dir=False)
    async def version() -> str:
        return "board 1.2"

    async def close(self) -> None:
        return None


def test_an_exposed_staticmethod_keeps_its_command_and_runs_without_a_receiver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert collect_exposed_methods(_Versioned)["version"] == "version"
    app = _host_app(monkeypatch, _Versioned, object.__new__(_Versioned))
    ran = DispatchRunner().invoke(app, ["v1", "version"])
    assert ran.exit_code == 0, ran.output
    assert "board 1.2" in ran.output


def test_a_hidden_stated_name_keeps_its_place_against_a_method_that_only_has_that_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from otto.utils import cli_hidden

    class Sealed(_NamedBoard):
        @cli_hidden
        async def board_reboot(self) -> None: ...

    assert "reboot" not in collect_exposed_methods(Sealed)
    app = _host_app(monkeypatch, Sealed)
    typed = CliRunner().invoke(app, ["s1", "reboot"])
    assert typed.exit_code == 2, typed.output
    flat = " ".join(typed.output.replace("│", " ").split())
    assert "hidden" in flat
    assert "Sealed.board_reboot" in flat


def test_an_alias_of_a_masked_verb_keeps_the_mask_whichever_attribute_sorts_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    class Aliased(UnixHost):
        @cli_exposed
        async def write_file(  # ty: ignore[invalid-method-override]
            self, path: str, *, data: str, append: bool = False
        ) -> None:
            calls.append({"data": data})

        write_payload = write_file

        async def close(self) -> None:
            return None

    assert collect_exposed_methods(Aliased)["write-file"] == "write_payload"
    result = _dry_run(monkeypatch, Aliased, "write-file", ["/etc/motd", "--data", "hello there"])
    assert result.exit_code == 0, result.output
    assert "hello there" not in result.output
    assert "--data <hidden>" in result.output


def test_a_wrapper_that_cannot_take_a_default_dispatch_supplies_is_refused() -> None:
    """``@wraps(UnixHost.put)`` without ``show_progress``: dispatch passes it, so it is refused."""
    import functools

    class Partial(UnixHost):
        @functools.wraps(UnixHost.put)
        async def put(  # ty: ignore[invalid-method-override]
            self,
            src_files: Any,
            dest_dir: Any,
            *,
            mode: Any = None,
            user: Any = None,
            recursive: bool = False,
            concurrent: bool = True,
        ) -> None: ...

    with pytest.raises(
        ValueError,
        match=r"^Partial\.put: .* does not bind to Partial\.put as written: .*show_progress",
    ):
        verb_command(Partial, "put", "put")


def test_an_alias_of_a_renamed_masked_verb_is_one_verb_that_keeps_its_name_and_mask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``write_payload = write_file`` below ``name="upload"``: one verb, ``upload``, masked."""

    class Aliased(_Uploader):
        @cli_exposed
        async def write_file(  # ty: ignore[invalid-method-override]
            self, path: str, *, data: str, append: bool = False
        ) -> None: ...

        write_payload = write_file

        async def close(self) -> None:
            return None

    menu = collect_exposed_methods(Aliased)
    assert "upload" in menu
    assert "write-file" not in menu
    result = _dry_run(monkeypatch, Aliased, "upload", ["/etc/motd", "--data", "hello there"])
    assert result.exit_code == 0, result.output
    assert "hello there" not in result.output
    assert "--data <hidden>" in result.output


def test_an_alias_of_a_pass_through_override_keeps_the_options_of_the_verb() -> None:
    class Restarts(UnixHost):
        @cli_exposed
        async def reboot(self, *args: Any, **kwargs: Any) -> None:  # ty: ignore[invalid-method-override]
            ...

        restart = reboot

    menu = collect_exposed_methods(Restarts)
    assert "reboot" in menu
    assert "restart" not in menu
    names = {p.name for p in verb_command(Restarts, "reboot", menu["reboot"]).params}
    assert "hard" in names


def test_a_stated_name_shadowed_by_a_value_keeps_its_place_with_the_shadow_s_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Shadowed(_NamedBoard):
        board_reboot = None

    assert "reboot" not in collect_exposed_methods(Shadowed)
    app = _host_app(monkeypatch, Shadowed)
    typed = CliRunner().invoke(app, ["s1", "reboot"])
    assert typed.exit_code == 2, typed.output
    flat = " ".join(typed.output.replace("│", " ").split())
    assert "Shadowed.board_reboot" in flat
    assert "not callable" in flat


@cli_exposed
async def validate_module(self: Any, path: str) -> Any:
    """Check a module file without loading it."""


def test_a_function_under_another_verb_s_attribute_is_its_own_verb_and_inherits_no_text() -> None:
    """``load = validate_module``: the command ``validate-module``, without load's text."""
    from otto.cli.expose import verb_marks

    class Validates(UnixHost):
        load = validate_module  # ty: ignore[invalid-assignment]

    marks = verb_marks(Validates, "load")
    assert marks is not None
    assert marks.cli_name == "validate-module"
    assert marks.success is None
    assert marks.help == "Check a module file without loading it."


def test_an_ordinary_override_of_a_static_verb_passes_its_options_through() -> None:
    class Bound(_Versioned):
        async def version(self, **kwargs: Any) -> str:  # ty: ignore[invalid-method-override]
            return "bound"

    params = verb_command(Bound, "version", "version").params
    assert [p.name for p in params if p.name not in _NOT_THE_VERBS_OWN] == []


class _Flasher(UnixHost):
    @cli_exposed
    async def flash(self, path: str, *, fast: bool = False) -> None: ...


def test_a_static_override_s_first_parameter_is_not_a_receiver() -> None:
    class Static(_Flasher):
        @staticmethod
        @cli_exposed
        async def flash(path: str, **kwargs: Any) -> None:  # ty: ignore[invalid-method-override]
            ...

    names = [p.name for p in verb_command(Static, "flash", "flash").params]
    assert "path" in names
    assert "fast" not in names


def test_the_docs_success_example_returns_a_result_that_prints_its_success_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A streamed ``Results`` prints no success line: the docs example returns a plain one."""
    import asyncio
    import re

    from otto.cli.invoke import _render_ok_result
    from otto.result import Results
    from otto.utils import Status
    from tests._fixtures.paths import CHECKOUT_ROOT

    page = CHECKOUT_ROOT / "docs" / "extend" / "cli-exposed-verbs.md"
    section = page.read_text().split("### Overriding a verb", 1)[1]
    code = re.search(r"```python\n(.*?)```", section, re.DOTALL)
    assert code is not None
    namespace: dict[str, Any] = {}
    exec(compile(code.group(1), str(page), "exec"), namespace)  # noqa: S102 — the page's own example
    board = object.__new__(namespace["MyBoard"])

    async def run(command: str) -> Results:
        return Results(status=Status.Success)

    board.run = run  # ty: ignore[invalid-assignment]
    returned = asyncio.run(board.reboot())
    _render_ok_result(returned, "The board rebooted.")
    assert "The board rebooted." in capsys.readouterr().out


def _logged(fn: Any) -> Any:
    """An ordinary decorator: a ``functools.wraps`` wrapper around the verb."""
    import functools

    @functools.wraps(fn)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        return await fn(self, *args, **kwargs)

    return wrapper


class _Temps(UnixHost):
    @_logged
    @cli_exposed(output_dir=False, gate=False, dry_run_preview=True, help_="Show board temperature")
    async def temp(self, *, unit: str = "C") -> str: ...

    temp.__cli_scoped__ = False  # ty: ignore[unresolved-attribute]


def test_a_decorator_above_cli_exposed_on_a_class_s_own_verb_keeps_every_mark() -> None:
    """Nothing is replaced: the class's own verb keeps what it states, as on main."""
    from otto.cli.expose import verb_marks

    marks = verb_marks(_Temps, "temp")
    assert marks is not None
    promises = (marks.output_dir, marks.dry_run_preview, marks.gate, marks.scoped)
    assert promises == (False, True, False, False)
    assert marks.help == "Show board temperature"


def test_a_class_is_read_once_until_a_host_class_is_registered() -> None:
    """A verb added to a class after it was read appears once a host class is registered."""
    from otto.host.os_profile import register_host_class

    class Late(UnixHost):
        pass

    assert "late-verb" not in collect_exposed_methods(Late)

    @cli_exposed
    async def late_verb(self: Any) -> None: ...

    Late.late_verb = late_verb  # ty: ignore[unresolved-attribute]
    assert "late-verb" not in collect_exposed_methods(Late)
    register_host_class("late", Late)
    assert "late-verb" in collect_exposed_methods(Late)


def test_an_empty_help_on_an_override_inherits_the_verb_s_help() -> None:
    """``help_=""`` states nothing: the nearest non-empty ``help_`` is the line, as on main."""
    from otto.cli.expose import verb_marks

    class Quiet(UnixHost):
        @cli_exposed(help_="")
        async def load(self, *args: Any, **kwargs: Any) -> None:  # ty: ignore[invalid-method-override]
            ...

    stock, marks = verb_marks(UnixHost, "load"), verb_marks(Quiet, "load")
    assert stock is not None
    assert marks is not None
    assert stock.help.startswith("Insert a kernel module")
    assert marks.help == stock.help
