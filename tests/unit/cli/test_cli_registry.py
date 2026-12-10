"""CLI command registry: spec storage, lazy loaders, collision policy."""

import contextlib
import dataclasses
import io
import sys

import pytest
import typer

from otto.cli.registry import (
    CLI_COMMANDS,
    CommandSpec,
    cli_command,
    register_cli_command,
    resolve_spec_command,
)
from otto.registry import DuplicateRegistration
from tests._fixtures.bootstrapstub import bootstrap_stub
from tests._fixtures.registrant import from_module


@pytest.fixture(autouse=True)
def _clean_registry():
    before = set(CLI_COMMANDS.names())
    yield
    for name in list(CLI_COMMANDS.names()):
        if name not in before:
            CLI_COMMANDS.unregister(name=name)


def test_register_multi_command_typer_app_resolves_to_group():
    sub = typer.Typer(name="mytool")

    @sub.command()
    def status() -> None:
        """Show status."""
        typer.echo("ok")

    @sub.command()
    def reset() -> None:
        """Reset."""
        typer.echo("reset")

    register_cli_command("mytool", sub, help="My tool.")
    spec = CLI_COMMANDS.get("mytool")
    assert spec.help == "My tool."
    cmd = resolve_spec_command(spec)
    assert "status" in cmd.commands  # a multi-command app stays a group
    assert "reset" in cmd.commands


def test_single_command_typer_app_flattens_like_typer_native():
    # Mirrors Typer's native rule: a one-command, callback-free, subgroup-free
    # app collapses into a bare leaf under the spec name (the `monitor` shape),
    # NOT a group with a nested same-named subcommand.
    sub = typer.Typer(name="solo")

    @sub.command()
    def go(count: int = 1) -> None:
        """Go."""
        typer.echo(str(count))

    register_cli_command("solo", sub, help="Solo.")
    cmd = resolve_spec_command(CLI_COMMANDS.get("solo"))
    assert not hasattr(cmd, "commands"), "single-command app must flatten to a leaf"
    assert cmd.name == "solo"
    param_names = {p.name for p in cmd.params}
    assert "count" in param_names  # the leaf's own option, surfaced directly
    # completion belongs to the root app, not the flattened leaf
    assert "install_completion" not in param_names
    assert "show_completion" not in param_names


def test_flattened_leaf_keeps_its_own_option_named_like_typers_completion_pair():
    # Only the pair Typer appends goes: an app's own option that happens to be
    # named show_completion is the app's, and still parses.
    sub = typer.Typer(name="solo_display", add_completion=False)

    @sub.command()
    def go(show_completion: str = typer.Option("default", "--display")) -> None:
        """Go."""
        typer.echo(show_completion)

    register_cli_command("solo_display", sub, help="Solo display.")
    cmd = resolve_spec_command(CLI_COMMANDS.get("solo_display"))
    assert [p.name for p in cmd.params] == ["show_completion"]
    assert cmd.main(["--display", "shown"], standalone_mode=False) is None


def test_register_function_resolves_to_command():
    async def hello(name: str = "world") -> None:
        """Say hello."""
        typer.echo(f"hi {name}")

    register_cli_command("hello", hello, help="Say hello.")
    cmd = resolve_spec_command(CLI_COMMANDS.get("hello"))
    assert not hasattr(cmd, "commands")  # a leaf command, not a group


def test_lazy_module_attr_loader_imports_only_on_resolve(tmp_path, monkeypatch, purge_tmp_imports):
    mod_dir = tmp_path / "fake_pkg"
    mod_dir.mkdir()
    (mod_dir / "__init__.py").write_text("")
    (mod_dir / "cmds.py").write_text(
        "import typer\n"
        "lazy_app = typer.Typer(name='lazy')\n"
        "@lazy_app.command()\n"
        "def go() -> None:\n"
        "    '''Go.'''\n"
        "    typer.echo('went')\n"
        "@lazy_app.command()\n"  # two commands keep it a group (not flattened)
        "def stop() -> None:\n"
        "    '''Stop.'''\n"
        "    typer.echo('stopped')\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    register_cli_command("lazy", "fake_pkg.cmds:lazy_app", help="Lazy.")
    assert "fake_pkg.cmds" not in sys.modules  # registration alone imports nothing
    cmd = resolve_spec_command(CLI_COMMANDS.get("lazy"))
    assert "fake_pkg.cmds" in sys.modules
    assert "go" in cmd.commands


class TestLiveAppHelpFallback:
    """``help=`` omitted for a LIVE Typer app → the app's own help flows into
    the spec (the single source of truth for root help + the completion cache).
    Lazy string loaders have nothing to read without importing — they keep
    ``help=None`` and render the placeholder."""

    def test_app_help_flows_into_spec(self):
        app = typer.Typer(name="mytool", help="My tool does things.")

        @app.command()
        def one() -> None: ...

        @app.command()
        def two() -> None: ...

        register_cli_command("mytool", app)
        assert CLI_COMMANDS.get("mytool").help == "My tool does things."

    def test_group_callback_docstring_flows_into_spec(self):
        app = typer.Typer(name="cbtool")

        @app.callback()
        def main() -> None:
            """Callback-doc help."""

        @app.command()
        def sub() -> None: ...

        register_cli_command("cbtool", app)
        assert CLI_COMMANDS.get("cbtool").help == "Callback-doc help."

    def test_flattened_single_command_app_uses_its_commands_help(self):
        # The monitor shape: the flattened leaf IS the command, so its help
        # (here the function docstring) is what native add_typer would show.
        app = typer.Typer(name="solo")

        @app.command()
        def solo() -> None:
            """Run the solo thing."""

        register_cli_command("solo", app)
        assert CLI_COMMANDS.get("solo").help == "Run the solo thing."

    def test_explicit_help_wins_over_app_help(self):
        app = typer.Typer(help="App help.")

        @app.command()
        def c() -> None: ...

        register_cli_command("expl", app, help="Explicit help.")
        assert CLI_COMMANDS.get("expl").help == "Explicit help."

    def test_string_loader_without_help_stays_none(self):
        register_cli_command("lazystr", "fake_pkg.nonexistent:app")
        assert CLI_COMMANDS.get("lazystr").help is None

    def test_helpless_app_stays_none(self):
        app = typer.Typer(name="bare")

        @app.command()
        def x() -> None: ...

        @app.command()
        def y() -> None: ...

        register_cli_command("bare", app)
        assert CLI_COMMANDS.get("bare").help is None


def test_prepare_command_target_is_idempotent_by_contract():
    """Double preparation must be identity, not a lucky no-op.

    The dispatch path prepares @cli_command targets twice (decoration +
    resolve_spec_command's function-loader branch). The sentinel guarantees
    the second pass returns the SAME object even if the wrappers ever stop
    erasing their own triggers (e.g. _inject_ctx preserving annotations).
    """
    from otto.cli.invoke import prepare_command_target
    from otto.context import OttoContext

    async def cmd(ctx: OttoContext, who: str = "x") -> None: ...

    prepared = prepare_command_target(cmd)
    assert prepared is not cmd  # ctx injection actually wrapped it
    assert prepare_command_target(prepared) is prepared


def test_collision_is_loud_and_names_both_origins():
    from_module("acme.cli", register_cli_command, "clash", typer.Typer(name="clash"))
    with pytest.raises(DuplicateRegistration) as ei:
        from_module("acme.other", register_cli_command, "clash", typer.Typer(name="clash"))
    assert str(ei.value) == (
        "CLI command 'clash' is already registered by 'acme.cli'; second registration "
        "from 'acme.other'. Pass overwrite=True to replace it deliberately."
    )


def test_cli_command_decorator_registers_and_runs(monkeypatch):
    @cli_command(name="greet", help="Greet.", lab_free=True)
    async def greet(who: str = "world") -> None:
        """Greet someone."""
        typer.echo(f"hello {who}")

    spec = CLI_COMMANDS.get("greet")
    # Drive the PRODUCTION dispatch shape: resolve + wrap_leaf_callbacks. An
    # async leaf is deliberately inert outside the wrapper since the wave-2
    # lifecycle bridge (resolve_spec_command no longer self-wraps loaders) —
    # tests/unit/cli/test_lifecycle_bridge.py pins that loud-failure contract.

    from otto import bootstrap as bootstrap_mod
    from otto.cli.invoke import wrap_leaf_callbacks

    monkeypatch.setattr(bootstrap_mod, "bootstrap", bootstrap_stub)
    cmd = wrap_leaf_callbacks(resolve_spec_command(spec), spec)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), pytest.raises(SystemExit) as ei:
        cmd.main(args=["--who", "bob"], prog_name="greet", standalone_mode=True)
    assert ei.value.code == 0
    assert "hello bob" in buf.getvalue()


def test_spec_defaults():
    register_cli_command("d", typer.Typer(name="d"))
    spec = CLI_COMMANDS.get("d")
    assert spec.lab_free is False
    assert spec.output_dir is True
    assert spec.gate is True
    assert spec.accepts_options is None
    assert CLI_COMMANDS.origin(name="d") == __name__


@pytest.mark.parametrize("accepts", [True, False, None])
def test_both_registration_paths_record_accepts_options(accepts):
    register_cli_command("plain", typer.Typer(name="plain"), accepts_options=accepts)

    @cli_command(name="decorated", lab_free=True, accepts_options=accepts)
    def decorated() -> None:  # pragma: no cover — only registered
        pass

    assert CLI_COMMANDS.get("plain").accepts_options is accepts
    assert CLI_COMMANDS.get("decorated").accepts_options is accepts


def test_link_and_tunnel_say_they_do_not_accept_and_monitor_says_nothing():
    from otto.cli.builtin_commands import register_builtin_commands

    register_builtin_commands()
    assert CLI_COMMANDS.get("link").accepts_options is False
    assert CLI_COMMANDS.get("tunnel").accepts_options is False
    assert CLI_COMMANDS.get("monitor").accepts_options is None


def test_command_spec_is_frozen():
    spec = CommandSpec(name="x", loader=None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.name = "y"  # ty: ignore[invalid-assignment]


# ── The lab-bound-must-be-async rule ─────────────────────────────────────────


def test_lab_bound_cli_command_rejects_a_sync_handler():
    """The same hole `@instruction` closed, one decorator over.

    A sync `@cli_command` that calls `ctx.all_hosts()` registers every host
    into a scope that is never entered, so nothing sweeps them — and the
    guide's own canonical example is a lab-touching `ping`.
    """
    with pytest.raises(TypeError, match=r"lab-bound command.*async def"):

        @cli_command(name="_unit_sync_labbound")
        def _unit_sync_labbound() -> None:  # pragma: no cover — never registered
            pass

    assert "_unit_sync_labbound" not in CLI_COMMANDS


def test_lab_free_cli_command_may_be_sync():
    """The other side of the line, and the reason it is `lab_free` and not
    "which decorator": a command that touches no hosts has nothing to sweep,
    so sync is exactly right for it."""

    @cli_command(name="_unit_sync_labfree", lab_free=True)
    def _unit_sync_labfree() -> None:
        pass

    assert "_unit_sync_labfree" in CLI_COMMANDS


def test_run_is_registered_with_async_leaves_and_test_is_not():
    """The flag on the REAL registration, which the seam tests cannot see.

    They build a local lane app and pass `async_leaves=True` themselves, so
    dropping it from `builtin_commands.py` left the entire suite green while
    `otto run` silently stopped enforcing anything.

    `test` deliberately does NOT carry it: every `otto test <Suite>` leaf is
    sync because `pytest.main` is.
    """
    from otto.cli.builtin_commands import register_builtin_commands

    register_builtin_commands()
    assert CLI_COMMANDS.get("run").async_leaves is True
    assert CLI_COMMANDS.get("test").async_leaves is False


# ── The scope switch: scoped by default, opted out by name ───────────────────
# The new names are imported inside each test, so every other test in this
# module still runs where they do not exist yet.


def test_command_spec_scoped_defaults_true():
    """A command is scoped unless its registration says otherwise."""
    register_cli_command("d-scoped", typer.Typer(name="d-scoped"))
    assert CLI_COMMANDS.get("d-scoped").scoped is True
    assert CommandSpec(name="x", loader=None).scoped is True


def test_register_cli_command_scoped_false():
    register_cli_command("d-unscoped", typer.Typer(name="d-unscoped"), scoped=False)
    assert CLI_COMMANDS.get("d-unscoped").scoped is False


def test_cli_command_forwards_scoped():
    """``@cli_command`` hands ``scoped`` to the registration it makes, as it does ``gate``."""

    @cli_command(name="_unit_unscoped", lab_free=True, scoped=False)
    def _unit_unscoped() -> None:  # pragma: no cover — registered, never run
        pass

    @cli_command(name="_unit_scoped", lab_free=True)
    def _unit_scoped() -> None:  # pragma: no cover — registered, never run
        pass

    assert CLI_COMMANDS.get("_unit_unscoped").scoped is False
    assert CLI_COMMANDS.get("_unit_scoped").scoped is True


def test_leaf_attr_opts_out_one_leaf():
    """``__cli_scoped__ = False`` opts one leaf out under a scoped group, and only it.

    A leaf cannot opt back in under an unscoped group (the shape of
    ``__cli_gate__``), and no spec at all reads as scoped.
    """
    from otto.cli.invoke import SCOPED_ATTR, leaf_is_scoped

    def plain() -> None:  # pragma: no cover — read, never run
        pass

    def opted_out() -> None:  # pragma: no cover — read, never run
        pass

    setattr(opted_out, SCOPED_ATTR, False)
    scoped = CommandSpec(name="s", loader=None)
    unscoped = CommandSpec(name="u", loader=None, scoped=False)

    assert SCOPED_ATTR == "__cli_scoped__"
    assert leaf_is_scoped(scoped, plain) is True
    assert leaf_is_scoped(scoped, opted_out) is False
    assert leaf_is_scoped(scoped, None) is True
    assert leaf_is_scoped(unscoped, plain) is False
    assert leaf_is_scoped(None, None) is True
    assert leaf_is_scoped(None, opted_out) is False


def test_builtin_opt_outs_are_exactly_init_env_cache_lab_skill_log():
    """The six first-party commands that act on no project's scope opt out; no other does."""
    from otto.cli.builtin_commands import builtin_command_names

    names = builtin_command_names()
    assert {name for name in names if not CLI_COMMANDS.get(name).scoped} == {
        "init",
        "env",
        "cache",
        "lab",
        "skill",
        "log",
    }


def test_every_builtin_registration_but_the_six_scoped_by_omission():
    """Every first-party registration but the six opt-outs says nothing about scope.

    Scoped by omission, as a plugin's is: a built-in that wrote ``scoped=True``
    would be relying on a keyword a plugin never writes. Read from the source,
    so it holds whether or not the keyword exists.
    """
    import ast
    import inspect

    from otto.cli import builtin_commands

    tree = ast.parse(inspect.getsource(builtin_commands))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "register_cli_command"
    ]
    names = [call.args[0].value for call in calls if isinstance(call.args[0], ast.Constant)]
    assert len(names) == len(calls) == 17, names
    saying = {
        call.args[0].value
        for call in calls
        if isinstance(call.args[0], ast.Constant)
        and any(keyword.arg == "scoped" for keyword in call.keywords)
    }
    assert saying <= {"init", "env", "cache", "lab", "skill", "log"}, saying
