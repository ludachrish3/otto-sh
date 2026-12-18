"""Unit tests for dynamic host-method CLI exposure."""

import asyncio
import inspect
from pathlib import Path
from typing import Annotated, ClassVar
from unittest.mock import AsyncMock

import pytest
import typer
from typer.testing import CliRunner

from otto.cli.expose import (
    HostGroup,
    collect_exposed_methods,
    exposed_cli_names,
    make_method_command,
)
from otto.host.element import Element
from otto.host.host import DEFAULT_COMMAND_TIMEOUT
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.result import CommandResult, Result
from otto.utils import Arg, Opt, Status, cli_exposed
from tests._fixtures.dispatch import DispatchRunner


def _entry(cls: type) -> object:
    """A host-class record for a test double the CLI reads, never registered."""
    from otto.host.os_profile import HostClassEntry
    from otto.host.specs import UnixHostSpec

    return HostClassEntry(cls, UnixHostSpec)  # type: ignore[arg-type] — a double, not a RemoteHost


def test_cli_exposed_sets_markers_with_dashed_default_name():
    @cli_exposed
    async def soft_reboot(self): ...

    assert soft_reboot.__cli_exposed__ is True
    assert soft_reboot.__cli_name__ == "soft-reboot"
    assert soft_reboot.__cli_help__ is None


def test_cli_exposed_accepts_explicit_name_and_help():
    @cli_exposed(name="pwr", help_="power it")
    async def power(self, state=None): ...

    assert power.__cli_name__ == "pwr"
    assert power.__cli_help__ == "power it"


class _Sample:
    @cli_exposed
    async def reboot(self, *, hard: bool = False): ...
    @cli_exposed(name="pwr")
    async def power(self, state: str): ...
    async def not_exposed(self): ...


def test_collect_finds_only_exposed_methods():
    found = collect_exposed_methods(_Sample)
    assert found == {"reboot": "reboot", "pwr": "power"}


def _count_member_walks(monkeypatch) -> "list[type]":
    """Record the class of every member walk a discovery makes; return the record."""
    from otto.cli import expose

    walked: list[type] = []
    real = expose.inspect.getmembers

    def counting(cls, predicate=None):
        walked.append(cls)
        return real(cls, predicate)

    monkeypatch.setattr(expose.inspect, "getmembers", counting)
    return walked


def test_a_class_is_discovered_on_every_call_outside_the_block(monkeypatch):
    """The default stays live: a verb exposed between two calls is found by the second."""

    class Host:
        async def ping(self): ...

    walked = _count_member_walks(monkeypatch)
    assert collect_exposed_methods(Host) == {}
    cli_exposed(Host.ping)
    assert collect_exposed_methods(Host) == {"ping": "ping"}
    assert walked == [Host, Host]


def test_the_block_discovers_each_class_once_and_hands_out_separate_dicts(monkeypatch):
    from otto.cli.expose import one_discovery_per_class

    class Other:
        @cli_exposed
        async def blink(self): ...

    live = collect_exposed_methods(_Sample)
    walked = _count_member_walks(monkeypatch)
    with one_discovery_per_class():
        first = collect_exposed_methods(_Sample)
        assert list(first.items()) == list(live.items())  # the same verbs, in the same order
        first["mine"] = "a caller's own edit"
        assert list(collect_exposed_methods(_Sample).items()) == list(live.items())
        assert collect_exposed_methods(Other) == {"blink": "blink"}  # first asked inside
        assert exposed_cli_names(_Sample) == {"reboot", "pwr"}  # every reader shares it
    assert walked.count(_Sample) == 1
    assert walked.count(Other) == 1


def test_the_block_ends_with_discovery_live_again_even_after_an_error(monkeypatch):
    """Nothing is kept past the block: the next call walks the class and sees its edit."""
    from otto.cli.expose import one_discovery_per_class

    class Host:
        async def ping(self): ...

    def expose_inside_the_block_then_fail() -> None:
        with one_discovery_per_class():
            assert collect_exposed_methods(Host) == {}
            cli_exposed(Host.ping)
            assert collect_exposed_methods(Host) == {}  # held: the block's documented cost
            raise RuntimeError("inside")

    with pytest.raises(RuntimeError, match="inside"):
        expose_inside_the_block_then_fail()
    walked = _count_member_walks(monkeypatch)
    assert collect_exposed_methods(Host) == {"ping": "ping"}
    assert walked == [Host]


def test_a_block_inside_a_block_shares_the_outer_one_and_does_not_end_it(monkeypatch):
    from otto.cli.expose import one_discovery_per_class

    walked = _count_member_walks(monkeypatch)
    with one_discovery_per_class():
        collect_exposed_methods(_Sample)
        with one_discovery_per_class():
            collect_exposed_methods(_Sample)
        collect_exposed_methods(_Sample)  # the inner block's end kept the outer one's
    assert walked == [_Sample]
    collect_exposed_methods(_Sample)
    assert walked == [_Sample, _Sample]


# ---------------------------------------------------------------------------
# make_method_command — new two-arg form
# ---------------------------------------------------------------------------


def test_make_method_command_signature_has_real_params():
    @cli_exposed
    async def reboot(self, *, hard: bool = False) -> tuple: ...

    cmd = make_method_command("reboot", reboot)
    params = inspect.signature(cmd).parameters
    assert "ctx" in params
    assert "hard" in params
    assert params["hard"].annotation.__args__[0] is bool  # Annotated[bool, Option()]


@pytest.mark.asyncio
async def test_make_method_command_dispatches_kwargs_and_closes():
    seen = {}

    class _Host:
        id = "h1"
        close = AsyncMock()

        async def reboot(self, *, hard: bool = False):
            seen["hard"] = hard
            return Result(status=Status.Success)

    host = _Host()

    class _Ctx:
        obj = host
        meta: ClassVar[dict] = {}  # real typer.Context always carries .meta

    @cli_exposed
    async def reboot(self, *, hard: bool = False): ...

    cmd = make_method_command("reboot", reboot)
    await cmd(_Ctx(), hard=True)
    assert seen["hard"] is True
    host.close.assert_awaited_once()
    # The verb body installs the wrapper's render policy on ctx.meta — the
    # direct pin of the expose-side default (no __cli_success__ → "done").
    from otto.cli.invoke import RENDER_POLICY_KEY, RenderPolicy

    assert _Ctx.meta[RENDER_POLICY_KEY] == RenderPolicy(
        success=None, none_message="done", literal=True
    )


def test_make_method_command_failure_result_exits_nonzero(monkeypatch):
    """A host verb returning a failing Result exits non-zero (and still closes).

    Through the real dispatch seam: the verb body installs a RenderPolicy and
    returns the raw Result; the leaf-invoke wrapper's render derives the exit
    code from it.
    """
    close_calls: list[None] = []

    class _Host:
        id = "h1"

        @cli_exposed
        async def reboot(self, *, hard: bool = False):
            return Result(status=Status.Failed, msg="did not come back")

        async def close(self):
            close_calls.append(None)

    import otto.host.os_profile as op

    # Not a RemoteHost, so not registrable: the table is replaced by a
    # mapping of the one record the CLI reads.
    monkeypatch.setattr(op, "HOST_CLASSES", {"h": _entry(_Host)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: _Host)
    app = typer.Typer(name="host", cls=HostGroup)
    host = _Host()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    r = DispatchRunner().invoke(app, ["h1", "reboot"])
    assert r.exit_code == 1, r.output
    assert "did not come back" in r.output
    assert close_calls == [None]


@pytest.mark.asyncio
async def test_make_method_command_unsupported_method_errors():
    host = AsyncMock(spec=["close", "id"])  # no 'flash_firmware' attr
    host.close = AsyncMock()

    class _Ctx:
        obj = host
        meta: ClassVar[dict] = {}  # real typer.Context always carries .meta

    @cli_exposed
    async def flash_firmware(self, path: str): ...

    cmd = make_method_command("flash_firmware", flash_firmware)
    with pytest.raises(typer.Exit) as excinfo:
        await cmd(_Ctx(), path="/some/file")
    assert excinfo.value.exit_code == 1  # fail()'s default user-facing error code


# ---------------------------------------------------------------------------
# Positional-argument end-to-end smoke tests (Refinement #3)
# ---------------------------------------------------------------------------


def test_positional_scalar_arg_routes_correctly():
    """A no-default positional param becomes a CLI Argument and parses correctly."""

    @cli_exposed
    async def greet(self, name: str) -> tuple: ...

    seen: dict = {}

    class _Host:
        id = "h1"

        async def greet(self, name: str):
            seen["name"] = name
            return (Status.Success, "")

        async def close(self):
            pass

    host = _Host()

    app = typer.Typer()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context):
        ctx.obj = host

    cmd_fn = make_method_command("greet", greet)
    app.command("greet")(cmd_fn)

    r = DispatchRunner().invoke(app, ["greet", "Alice"], spec_name="host")
    assert r.exit_code == 0, r.output
    assert seen["name"] == "Alice"


def test_variadic_then_scalar_routes_correctly():
    """Variadic list arg followed by a no-default scalar routes positionals correctly."""

    @cli_exposed
    async def transfer(
        self,
        sources: str | list[str],
        dest: str,
    ) -> tuple: ...

    seen: dict = {}

    class _Host:
        id = "h1"

        async def transfer(self, sources: list, dest: str):
            seen["sources"] = sources
            seen["dest"] = dest
            return (Status.Success, "")

        async def close(self):
            pass

    host = _Host()

    app = typer.Typer()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context):
        ctx.obj = host

    cmd_fn = make_method_command("transfer", transfer)
    app.command("transfer")(cmd_fn)

    r = DispatchRunner().invoke(app, ["transfer", "A", "B", "DEST"], spec_name="host")
    assert r.exit_code == 0, r.output
    assert seen["sources"] == ["A", "B"]
    assert seen["dest"] == "DEST"


# ---------------------------------------------------------------------------
# Class scoping and HostGroup tests
# ---------------------------------------------------------------------------


class _FakeUnix:
    id = "u1"

    @cli_exposed
    async def reboot(self): ...

    @cli_exposed
    async def mkdir(self, path: str): ...


class _FakeEmbedded:
    id = "e1"

    @cli_exposed
    async def reboot(self): ...

    # no mkdir


def _make_app(monkeypatch, hosts: dict[str, type]):
    import otto.host.os_profile as op

    monkeypatch.setattr(op, "HOST_CLASSES", {c.__name__: _entry(c) for c in set(hosts.values())})
    monkeypatch.setattr(
        "otto.cli.expose.host_class_for_id",
        hosts.get,
    )
    app = typer.Typer(name="host", cls=HostGroup)

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return

    return app


def test_exposed_cli_names_per_class():
    assert exposed_cli_names(_FakeUnix) == {"reboot", "mkdir"}
    assert exposed_cli_names(_FakeEmbedded) == {"reboot"}


def test_menu_scoped_to_resolved_class(monkeypatch):
    app = _make_app(monkeypatch, {"u1": _FakeUnix, "e1": _FakeEmbedded})
    r = CliRunner()
    out_u = r.invoke(app, ["u1", "--help"]).stdout
    out_e = r.invoke(app, ["e1", "--help"]).stdout
    assert "mkdir" in out_u
    assert "reboot" in out_u
    assert "reboot" in out_e
    assert "mkdir" not in out_e


def test_out_of_class_verb_is_no_such_command(monkeypatch):
    app = _make_app(monkeypatch, {"e1": _FakeEmbedded})
    r = CliRunner()
    res = r.invoke(app, ["e1", "mkdir", "/x"])
    assert res.exit_code == 2


def test_lifecycle_and_fileops_verbs_are_exposed():
    from otto.host.embedded_host import EmbeddedHost
    from otto.host.file_ops import PosixFileOps
    from otto.host.host import BaseHost

    base = collect_exposed_methods(BaseHost)
    assert {"reboot", "power", "shutdown", "install"} <= set(base)

    fileops = collect_exposed_methods(PosixFileOps)
    assert {"exists", "ls", "mkdir", "cp", "mv", "read-file", "write-file", "rm"} <= set(fileops)

    emb = collect_exposed_methods(EmbeddedHost)
    assert {"exists", "ls", "rm"} <= set(emb)
    # _no_fileop overrides stay hidden for embedded:
    assert "mkdir" not in emb
    assert "cp" not in emb
    assert "write-file" not in emb

    # Production scoping resolves the CONCRETE class (type(get_host(id))), so the
    # concrete UnixHost must expose the full lifecycle + file-op set — including
    # UnixHost's own `shutdown` override.
    unix = set(collect_exposed_methods(UnixHost))
    assert {
        "reboot",
        "power",
        "shutdown",
        "install",
        "uninstall",
        "stage",
        "is-installed",
        "is-uninstalled",
        "exists",
        "ls",
        "mkdir",
        "cp",
        "mv",
        "read-file",
        "write-file",
        "rm",
    } <= unix


def test_exec_and_login_exposed_on_base_host():
    """login and exec appear in collect_exposed_methods(BaseHost)."""
    from otto.host.host import BaseHost

    base = collect_exposed_methods(BaseHost)
    # login maps to the 'login' attribute; exec maps to 'exec'
    assert "login" in base
    assert base["login"] == "login"
    assert "exec" in base
    assert base["exec"] == "exec"


def test_logout_exposed_on_base_host_without_an_output_dir():
    """``otto host <id> logout`` is synthesized from BaseHost.logout; it only
    resets a console, so it creates no per-invocation output directory."""
    from otto.host.host import BaseHost

    base = collect_exposed_methods(BaseHost)
    assert base["logout"] == "logout"
    assert BaseHost.logout.__cli_output_dir__ is False


def test_login_force_and_logout_render_in_help(monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    app = _make_app(monkeypatch, {"u1": UnixHost})
    r = CliRunner().invoke(app, ["u1", "--help"])
    assert r.exit_code == 0, r.output
    assert "logout" in r.output
    r = CliRunner().invoke(app, ["u1", "login", "--help"])
    assert r.exit_code == 0, r.output
    assert "--force" in r.output
    r = CliRunner().invoke(app, ["u1", "logout", "--help"])
    assert r.exit_code == 0, r.output
    assert "login prompt" in r.output


def test_logout_renders_its_returned_outcome_once(monkeypatch):
    """The verb RETURNS its outcome and the CLI renders it: the message is
    printed once, with no trailing ``done`` from the None rendering."""
    from otto.result import Result
    from otto.utils import Status

    class _Host:
        id = "h1"

        @cli_exposed(output_dir=False)
        async def logout(self) -> Result:
            return Result(status=Status.Success, value="h1: console s:1 already at login prompt")

        async def close(self) -> None:
            pass

    import otto.host.os_profile as op

    # Not a RemoteHost, so not registrable: the table is replaced by a
    # mapping of the one record the CLI reads.
    monkeypatch.setattr(op, "HOST_CLASSES", {"h": _entry(_Host)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: _Host)
    app = typer.Typer(name="host", cls=HostGroup)
    host = _Host()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    r = DispatchRunner().invoke(app, ["h1", "logout"])
    assert r.exit_code == 0, r.output
    assert r.output.count("h1: console s:1 already at login prompt") == 1
    assert "done" not in r.output


# ---------------------------------------------------------------------------
# Task 9: `otto host <id> login --user <target>`
# ---------------------------------------------------------------------------


def test_login_user_flag_renders_in_help(monkeypatch):
    """A bare `user: str | None = None` param (no Opt/Annotated overlay,
    matching the `timeout`/`state` precedent elsewhere in host.py) is enough
    for the synthesizer to render a `--user` option."""
    app = _make_app(monkeypatch, {"u1": UnixHost})
    r = CliRunner().invoke(app, ["u1", "login", "--help"])
    assert r.exit_code == 0, r.output
    assert "--user" in r.output


def test_login_user_flag_dispatches_end_to_end(monkeypatch):
    """The parsed --user value reaches the bound host method unchanged,
    and omitting the flag defaults cleanly to None (existing behavior)."""
    captured: dict = {}

    class _Host:
        id = "h1"

        @cli_exposed
        async def login(self, *, user: str | None = None) -> None:
            captured["user"] = user

        async def close(self) -> None:
            pass

    import otto.host.os_profile as op

    # Not a RemoteHost, so not registrable: the table is replaced by a
    # mapping of the one record the CLI reads.
    monkeypatch.setattr(op, "HOST_CLASSES", {"h": _entry(_Host)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: _Host)
    app = typer.Typer(name="host", cls=HostGroup)
    host = _Host()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    r = DispatchRunner().invoke(app, ["h1", "login", "--user", "mysql"])
    assert r.exit_code == 0, r.output
    assert captured["user"] == "mysql"

    r2 = DispatchRunner().invoke(app, ["h1", "login"])
    assert r2.exit_code == 0, r2.output
    assert captured["user"] is None


@pytest.mark.parametrize(
    ("flags", "terminal"),
    [([], None), (["--terminal"], True), (["--no-terminal"], False)],
    ids=["unset", "terminal", "no-terminal"],
)
def test_exec_terminal_flag_reaches_the_method_and_is_unset_by_default(
    monkeypatch, flags, terminal
):
    """``--terminal/--no-terminal`` is a three-state option: omitted, the method sees ``None``."""
    captured: dict = {}

    async def exec_(self, cmd, **kwargs):
        captured.update(kwargs)
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

    monkeypatch.setattr(UnixHost, "_exec_in_turn", exec_)
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: UnixHost)
    app = typer.Typer(name="host", cls=HostGroup)
    host = UnixHost(
        ip="10.0.0.1", element=Element(name="u1"), creds=[Cred(login="u", password="p")]
    )

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    r = DispatchRunner().invoke(app, ["u1", "exec", *flags, "true"])
    assert r.exit_code == 0, r.output
    assert captured.get("terminal") is terminal


def test_host_verbs_synthesize_user_flag(monkeypatch):
    """Task 8 pin: every host verb Tasks 1-7 threaded `user=` through
    (login/exec/put/get) synthesizes a `--user` CLI option, and none of them
    resurrect the old `--as-user` spelling the login proxy retired in Task 1.

    Two real (not fake) host classes, deliberately: UnixHost's put/get accept
    `user=` and authenticate as that user (local/embedded still refuse with a
    loud NotImplementedError at call time) — the flag still has to render in
    `--help` since the synthesizer works off the signature, not the runtime
    behavior — while DockerContainerHost is the family where `--user` also
    works end to end (chown, not authentication), so the negative half of
    this pin (``--as-user`` gone) is checked on surfaces a real regression
    would most plausibly resurface on, not just on a host that always
    refuses it.

    COLUMNS is pinned wide: under CliRunner (non-tty) rich resolves width
    from COLUMNS, defaulting to 80, and at the default width a long option
    can be truncated for display (e.g. to ``--as-us…``, GH issue #89's
    failure mode) — which would make the ``"--as-user" not in r.output``
    half of this pin pass vacuously against a truncated resurrection instead
    of a real absence.
    """
    from otto.host.docker_host import DockerContainerHost

    monkeypatch.setenv("COLUMNS", "300")
    app = _make_app(monkeypatch, {"u1": UnixHost, "d1": DockerContainerHost})
    for host_id in ("u1", "d1"):
        for verb in ("login", "exec", "put", "get"):
            r = CliRunner().invoke(app, [host_id, verb, "--help"])
            assert r.exit_code == 0, (host_id, verb, r.output)
            assert "--user" in r.output, (host_id, verb)
            assert "--as-user" not in r.output, (host_id, verb)


def test_docker_exec_override_mirrors_the_base_hosts_cli_overlays(monkeypatch):
    """``DockerContainerHost.exec`` is its OWN function object (it rewrites
    ``sudo`` -> ``user="root"`` and delegates), so ``@cli_exposed`` and the
    ``Annotated`` overlays on ``BaseHost.exec`` do not carry over through the
    override — CLI synthesis reads the marker off whichever function object
    the resolved class actually holds (see ``collect_exposed_methods``). This
    pins that the container family mirrors them exactly, so ``otto host <id>
    exec`` renders the identical surface on both families.
    """
    from otto.host.docker_host import DockerContainerHost

    monkeypatch.setenv("COLUMNS", "300")
    app = _make_app(monkeypatch, {"u1": UnixHost, "d1": DockerContainerHost})

    unix_help = CliRunner().invoke(app, ["u1", "exec", "--help"]).output
    docker_help = CliRunner().invoke(app, ["d1", "exec", "--help"]).output

    for flat in (unix_help, docker_help):
        assert "COMMAND" in flat
        assert "--timeout" in flat
        assert "--sudo" in flat
        assert "--no-sudo" in flat
        assert "--user" in flat
        assert "--terminal" in flat
        assert "--no-terminal" in flat


def test_probe_renders_user_and_scan_ports_options(monkeypatch):
    """The two bare params synthesise as options on every family that carries the verb.

    Spec 2026-09-14 host-probe-protocol-survey §9. ``EmbeddedHost`` is the
    interesting half: it inherits the verb from the userland mixin now, so a
    regression that dropped the mixin from its bases would show here as a
    missing subcommand rather than as a silently narrower survey.

    COLUMNS is pinned wide for the reason given on the test above: at the
    default 80 a long option can be truncated for display, which would make
    an ``in`` check fail against an option that really is there.
    """
    from otto.host.embedded_host import EmbeddedHost

    monkeypatch.setenv("COLUMNS", "300")
    app = _make_app(monkeypatch, {"u1": UnixHost, "z1": EmbeddedHost})
    for host_id in ("u1", "z1"):
        r = CliRunner().invoke(app, [host_id, "probe", "--help"])
        assert r.exit_code == 0, (host_id, r.output)
        assert "--user" in r.output, (host_id, r.output)
        assert "--scan-ports" in r.output, (host_id, r.output)


def test_exec_cli_binding_markers():
    """build_cli_binding resolves the @cli_exposed markers on BaseHost.exec.

    Validates:
    - cmd is a positional scalar (union normalises to str)
    - timeout is an option
    - sudo is an option (flag-style, bool default False)
    - expects and log are in binding.excluded
    """
    import typer

    from otto.cli.param_synth import build_cli_binding
    from otto.host.host import BaseHost

    binding = build_cli_binding(BaseHost.exec)

    param_names = [p.name for p in binding.params]
    by_name = {p.name: p for p in binding.params}

    # cmd: scalar positional, union normalised to str
    assert "cmd" in param_names
    cmd_p = by_name["cmd"]
    # Annotated[str, typer.Argument(...)] — origin is str or annotation is Annotated
    ann_args = getattr(cmd_p.annotation, "__args__", ())
    assert ann_args, f"Expected str base, got {ann_args}"
    assert ann_args[0] is str, f"Expected str base, got {ann_args}"
    meta = getattr(cmd_p.annotation, "__metadata__", ())
    assert any(isinstance(m, typer.models.ArgumentInfo) for m in meta), (
        "cmd must be a positional Argument"
    )

    # timeout: option  # noqa: ERA001 — structural assertion label, not code
    assert "timeout" in param_names
    timeout_p = by_name["timeout"]
    timeout_meta = getattr(timeout_p.annotation, "__metadata__", ())
    assert any(isinstance(m, typer.models.OptionInfo) for m in timeout_meta), (
        "timeout must be an Option"
    )

    # sudo: option (bool with default False — synthesised as a flag)
    assert "sudo" in param_names
    sudo_p = by_name["sudo"]
    assert sudo_p.default is False
    sudo_meta = getattr(sudo_p.annotation, "__metadata__", ())
    assert any(isinstance(m, typer.models.OptionInfo) for m in sudo_meta), "sudo must be an Option"

    # expects and log are excluded
    from otto.logger.mode import LogMode

    assert "expects" in binding.excluded, "expects must be excluded"
    assert "log" in binding.excluded, "log must be excluded"
    assert binding.excluded["log"] is LogMode.NORMAL  # default value preserved
    assert binding.excluded["expects"] is None  # default value preserved


def test_end_to_end_dispatch_through_host_group(monkeypatch):
    reboot_calls: list[bool] = []
    close_calls: list[None] = []

    class _FakeUnixLocal:
        id = "u1"

        # Deliberately returns a raw (Status, str) tuple rather than a
        # otto.result.Result — first-party host verbs no longer do this, but
        # @cli_exposed must still dispatch a third-party/legacy verb that
        # returns a plain value. This is intentional fallback-path coverage,
        # not a stale pre-unification shape.
        @cli_exposed
        async def reboot(self, *, hard: bool = False) -> tuple[Status, str]:
            reboot_calls.append(hard)
            return (Status.Success, "ok")

        async def close(self) -> None:
            close_calls.append(None)

    import otto.host.os_profile as op

    # Not a RemoteHost, so not registrable: the table is replaced by a
    # mapping of the one record the CLI reads.
    monkeypatch.setattr(op, "HOST_CLASSES", {"unix": _entry(_FakeUnixLocal)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: _FakeUnixLocal)

    app = typer.Typer(name="host", cls=HostGroup)
    host = _FakeUnixLocal()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    # hard: bool = False → Annotated[bool, typer.Option()] → --hard/--no-hard flag
    res = DispatchRunner().invoke(app, ["u1", "reboot", "--hard"])
    assert res.exit_code == 0, res.output
    assert reboot_calls == [True]
    assert close_calls == [None]


# ---------------------------------------------------------------------------
# Task 7: concrete put/get @cli_exposed decoration
# ---------------------------------------------------------------------------


def test_put_get_success_markers():
    """UnixHost.put/__cli_success__ == 'Transfer complete.' and get == 'Download complete.'"""
    from otto.host.unix_host import UnixHost

    assert getattr(UnixHost.put, "__cli_success__", None) == "Transfer complete."
    assert getattr(UnixHost.get, "__cli_success__", None) == "Download complete."


def test_put_get_in_collect_exposed_all_four():
    """put and get appear in collect_exposed_methods for all four concrete host classes."""
    from otto.host.docker_host import DockerContainerHost
    from otto.host.embedded_host import EmbeddedHost
    from otto.host.local_host import LocalHost
    from otto.host.unix_host import UnixHost

    for cls in (UnixHost, LocalHost, DockerContainerHost, EmbeddedHost):
        exposed = set(collect_exposed_methods(cls))
        assert "put" in exposed, f"{cls.__name__} missing 'put'"
        assert "get" in exposed, f"{cls.__name__} missing 'get'"


def test_build_cli_binding_unix_put():
    """build_cli_binding(UnixHost.put) produces correct positional variadic + excluded show_progress."""  # noqa: E501 — descriptive docstring
    from otto.cli.param_synth import build_cli_binding
    from otto.host.unix_host import UnixHost

    binding = build_cli_binding(UnixHost.put)
    param_names = [p.name for p in binding.params]

    # src_files: variadic positional list[Path]
    assert "src_files" in param_names
    src_p = next(p for p in binding.params if p.name == "src_files")
    ann_args = getattr(src_p.annotation, "__args__", ())
    assert ann_args, f"Expected list[Path] base, got {ann_args}"
    assert ann_args[0] == list[Path], f"Expected list[Path] base, got {ann_args}"

    # dest_dir: plain positional (no default → Argument)
    assert "dest_dir" in param_names

    # show_progress: excluded  # noqa: ERA001 — structural assertion label, not code
    assert "show_progress" in binding.excluded
    assert binding.excluded["show_progress"] is True


def test_build_cli_binding_unix_get():
    """build_cli_binding(UnixHost.get) produces correct positional variadic + excluded show_progress."""  # noqa: E501 — descriptive docstring
    from otto.cli.param_synth import build_cli_binding
    from otto.host.unix_host import UnixHost

    binding = build_cli_binding(UnixHost.get)
    param_names = [p.name for p in binding.params]

    assert "src_files" in param_names
    src_p = next(p for p in binding.params if p.name == "src_files")
    ann_args = getattr(src_p.annotation, "__args__", ())
    assert ann_args, f"Expected list[Path] base, got {ann_args}"
    assert ann_args[0] == list[Path], f"Expected list[Path] base, got {ann_args}"

    assert "dest_dir" in param_names
    assert "show_progress" in binding.excluded


def test_build_cli_binding_embedded_put():
    """build_cli_binding(EmbeddedHost.put) resolves type hints correctly via __future__ annotations."""  # noqa: E501 — descriptive docstring
    from otto.cli.param_synth import build_cli_binding
    from otto.host.embedded_host import EmbeddedHost

    binding = build_cli_binding(EmbeddedHost.put)
    param_names = [p.name for p in binding.params]

    assert "src_files" in param_names
    src_p = next(p for p in binding.params if p.name == "src_files")
    ann_args = getattr(src_p.annotation, "__args__", ())
    assert ann_args, f"Expected list[Path] base, got {ann_args}"
    assert ann_args[0] == list[Path], f"Expected list[Path] base, got {ann_args}"

    assert "dest_dir" in param_names
    assert "show_progress" in binding.excluded


def test_build_cli_binding_docker_put_excludes_show_progress_like_unix():
    """build_cli_binding(DockerContainerHost.put) treats show_progress exactly as unix's does.

    Until 2026-09-03 this test pinned the OPPOSITE — that docker's put had no
    show_progress at all — which was the signature non-uniformity behind the
    coverage fetcher's TypeError on containers (the Host protocol declared
    the keyword's absence nowhere, and one family lacked it). Docker now
    accepts the keyword (forwarding it to its staging leg), so the CLI binding hides it the
    same way it hides unix's: an Exclude'd internal, never a CLI option.
    """
    from otto.cli.param_synth import build_cli_binding
    from otto.host.docker_host import DockerContainerHost

    binding = build_cli_binding(DockerContainerHost.put)
    param_names = [p.name for p in binding.params]

    assert "src_files" in param_names
    assert "dest_dir" in param_names
    assert "show_progress" in binding.excluded
    assert "show_progress" not in param_names


# ---------------------------------------------------------------------------
# Task 8: ls path and power state stay positional
# ---------------------------------------------------------------------------


def test_ls_path_and_power_state_real_binding():
    """build_cli_binding on the REAL PosixFileOps.ls / BaseHost.power proves Arg() markers."""
    import typer

    from otto.cli.param_synth import build_cli_binding
    from otto.host.file_ops import PosixFileOps
    from otto.host.host import BaseHost

    # PosixFileOps.ls — path must be a positional Argument with default "."
    ls_binding = build_cli_binding(PosixFileOps.ls)
    ls_by_name = {p.name: p for p in ls_binding.params}
    assert "path" in ls_by_name, "path must be in ls binding params"
    path_p = ls_by_name["path"]
    path_meta = getattr(path_p.annotation, "__metadata__", ())
    assert any(isinstance(m, typer.models.ArgumentInfo) for m in path_meta), (
        "ls path must carry ArgumentInfo (positional), not OptionInfo"
    )
    assert path_p.default == ".", f"ls path default must be '.', got {path_p.default!r}"

    # BaseHost.power — state must be a positional Argument with default None
    power_binding = build_cli_binding(BaseHost.power)
    power_by_name = {p.name: p for p in power_binding.params}
    assert "state" in power_by_name, "state must be in power binding params"
    state_p = power_by_name["state"]
    state_meta = getattr(state_p.annotation, "__metadata__", ())
    assert any(isinstance(m, typer.models.ArgumentInfo) for m in state_meta), (
        "power state must carry ArgumentInfo (positional), not OptionInfo"
    )
    assert state_p.default is None, f"power state default must be None, got {state_p.default!r}"


def test_ls_path_stays_positional_and_power_state_positional(monkeypatch):
    """End-to-end: ls /var/log --all and power on route correctly through HostGroup."""
    captured: dict = {}

    class _H:
        id = "h1"

        @cli_exposed
        async def ls(self, path: "Annotated[str, Arg()]" = ".", *, all: bool = False):  # noqa: A002 — CLI-exposed param name, maps to --all flag
            captured["ls"] = (path, all)
            return ["x"]

        @cli_exposed
        async def power(self, state: "Annotated[str | None, Arg()]" = None):
            captured["power"] = state
            return (Status.Success, "")

        async def close(self):
            pass

    import otto.host.os_profile as op

    # Not a RemoteHost, so not registrable: the table is replaced by a
    # mapping of the one record the CLI reads.
    monkeypatch.setattr(op, "HOST_CLASSES", {"h": _entry(_H)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: _H)
    app = typer.Typer(name="host", cls=HostGroup)
    host = _H()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    res_ls = DispatchRunner().invoke(app, ["h1", "ls", "/var/log", "--all"])
    assert res_ls.exit_code == 0, res_ls.output
    assert captured["ls"] == ("/var/log", True)

    res_power = DispatchRunner().invoke(app, ["h1", "power", "on"])
    assert res_power.exit_code == 0, res_power.output
    assert captured["power"] == "on"


def test_class_for_never_builds_a_host_during_completion(monkeypatch):
    """During shell completion (``ctx.resilient_parsing``), verb scoping must NOT
    read the lab: ``_class_for`` never calls ``host_class_for_id`` (which probes
    the lab for the host's class), and defers instead to the cached class map.
    """
    from otto.cli import expose as expose_mod

    calls: list[str | None] = []
    monkeypatch.setattr(expose_mod, "host_class_for_id", lambda hid: calls.append(hid) or None)
    monkeypatch.setattr(expose_mod, "cached_host_class_for_id", lambda hid: None)
    grp = HostGroup(name="host")

    class _CompletionCtx:
        resilient_parsing = True
        params: ClassVar = {"host_id": "u1"}

    assert grp._class_for(_CompletionCtx()) is None
    assert calls == []  # host not resolved/built while completing

    class _DispatchCtx:
        resilient_parsing = False
        params: ClassVar = {"host_id": "u1"}

    grp._class_for(_DispatchCtx())
    assert calls == ["u1"]  # real dispatch still resolves the class for scoping


def test_class_for_skips_lab_probe_without_host_id(monkeypatch):
    """With no host id (e.g. ``otto host --help``), ``_class_for`` returns None and
    never probes the lab: probing with no id can only return None anyway, and doing
    it on a help path used to spam the "no lab selected" error once per verb.
    """
    from otto.cli import expose as expose_mod

    probes: list[object] = []
    monkeypatch.setattr("otto.cli.invoke.try_ensure_lab", lambda ctx: probes.append(ctx) or None)
    resolves: list[str | None] = []
    monkeypatch.setattr(expose_mod, "host_class_for_id", lambda hid: resolves.append(hid) or None)
    grp = HostGroup(name="host")

    class _NoIdCtx:
        resilient_parsing = False
        params: ClassVar = {}  # no host_id (group-level --help / bare `otto host`)

    assert grp._class_for(_NoIdCtx()) is None
    assert probes == [], "lab must not be probed when there is no host id to scope"
    assert resolves == [], "class resolution must not run when there is no host id"


# ---------------------------------------------------------------------------
# Task 1: Per-class CLI parsers
# ---------------------------------------------------------------------------


def test_class_command_builds_parser_from_the_given_class():
    """The same verb name on two classes yields parsers shaped by each class."""
    from typing import Annotated

    from otto.cli.expose import HostGroup
    from otto.utils import Arg, Opt, cli_exposed

    class HostX:
        @cli_exposed
        async def frob(self, target: Annotated[str, Arg()]) -> None: ...

    class HostY:
        @cli_exposed
        async def frob(self, *, target: Annotated[str | None, Opt()] = None) -> None: ...

    g = HostGroup(name="host")
    cmd_x = g._class_command(HostX, "frob", "frob")
    cmd_y = g._class_command(HostY, "frob", "frob")
    px = {p.name: p for p in cmd_x.params}
    py = {p.name: p for p in cmd_y.params}
    assert px["target"].param_type_name == "argument"  # required positional
    assert py["target"].param_type_name == "option"  # --target


def test_class_command_caches_per_class_and_verb():
    from typing import Annotated

    from otto.cli.expose import HostGroup
    from otto.utils import Arg, cli_exposed

    class HostX:
        @cli_exposed
        async def frob(self, target: Annotated[str, Arg()]) -> None: ...

    g = HostGroup(name="host")
    first = g._class_command(HostX, "frob", "frob")
    second = g._class_command(HostX, "frob", "frob")
    assert first is second  # cached, not rebuilt


def test_get_command_uses_resolved_class_parser(monkeypatch):
    from typing import Annotated
    from unittest.mock import MagicMock

    from otto.cli.expose import HostGroup
    from otto.utils import Opt, cli_exposed

    class HostY:
        @cli_exposed
        async def frob(self, *, target: Annotated[str | None, Opt()] = None) -> None: ...

    g = HostGroup(name="host")
    monkeypatch.setattr(g, "_class_for", lambda ctx: HostY)
    cmd = g.get_command(MagicMock(), "frob")
    params = {p.name: p for p in cmd.params}
    assert params["target"].param_type_name == "option"


# ---------------------------------------------------------------------------
# Task 5: Embedded load/unload CLI retrofit
# ---------------------------------------------------------------------------


def test_embedded_and_unix_load_have_per_class_signatures():
    """Same verb name, divergent signatures: both take `name` as `--name`
    (keyword-only); embedded requires it, unix defaults it to the file stem."""
    from otto.cli.expose import HostGroup
    from otto.host.embedded_host import ZephyrHost
    from otto.host.unix_host import UnixHost

    g = HostGroup(name="host")
    emb = {p.name: p for p in g._class_command(ZephyrHost, "load", "load").params}
    unix = {p.name: p for p in g._class_command(UnixHost, "load", "load").params}
    assert emb["name"].param_type_name == "option"  # embedded: required --name
    assert emb["name"].required is True
    assert unix["name"].required is False
    assert unix["name"].param_type_name == "option"  # unix: --name
    assert unix["params"].param_type_name == "option"  # unix: --params "k=v ..."
    assert unix["params"].required is False


def test_embedded_load_unload_are_cli_exposed():
    from otto.cli.expose import collect_exposed_methods
    from otto.host.embedded_host import ZephyrHost

    verbs = collect_exposed_methods(ZephyrHost)
    assert "load" in verbs
    assert "unload" in verbs


# ---------------------------------------------------------------------------
# Task 2.7: NotImplementedError exits cleanly (no traceback)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_make_method_command_not_implemented_exits_cleanly(capsys):
    """A host method that raises NotImplementedError must exit code 1 cleanly.

    The error message must mention 'does not support' and the verb name, and
    no NotImplementedError must escape — only typer.Exit(1).
    host.close() must still be called (finally block preserved).
    """

    class _Host:
        id = "local"
        close = AsyncMock()

        async def login(self):
            raise NotImplementedError("The 'LocalHost' class does not support interactive sessions")

    host = _Host()

    class _Ctx:
        obj = host
        meta: ClassVar[dict] = {}  # real typer.Context always carries .meta

    @cli_exposed
    async def login(self): ...

    cmd = make_method_command("login", login)

    with pytest.raises(typer.Exit) as ei:
        await cmd(_Ctx())

    assert ei.value.exit_code == 1
    # close() must still be called (finally preserved)
    host.close.assert_awaited_once()
    # output must mention "does not support" and the attr_name
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "does not support" in combined
    assert "login" in combined


# ---------------------------------------------------------------------------
# Task 10: F5 — Opt(name=...) / Arg(name=...) end-to-end through _synthesize_command
# ---------------------------------------------------------------------------


def test_opt_name_rename_dispatches_end_to_end(monkeypatch):
    """A verb's Opt(name="--dest") flag parses through HostGroup (built on
    _synthesize_command) and binds to the Python param's original name."""
    from otto.utils import Opt

    captured: dict = {}

    class _Host:
        id = "h1"

        @cli_exposed
        async def frob(
            self, *, dest_dir: Annotated[str, Opt(name="--dest", help="Target.")] = "/tmp"
        ):
            captured["dest_dir"] = dest_dir

        async def close(self):
            pass

    import otto.host.os_profile as op

    # Not a RemoteHost, so not registrable: the table is replaced by a
    # mapping of the one record the CLI reads.
    monkeypatch.setattr(op, "HOST_CLASSES", {"h": _entry(_Host)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: _Host)
    app = typer.Typer(name="host", cls=HostGroup)
    host = _Host()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    r = DispatchRunner().invoke(app, ["h1", "frob", "--dest", "/other"])
    assert r.exit_code == 0, r.output
    assert captured["dest_dir"] == "/other"

    # The auto-derived --dest-dir flag must no longer be recognized: Opt(name=...)
    # fully replaces (not appends to) the synthesized decl.
    r_old = DispatchRunner().invoke(app, ["h1", "frob", "--dest-dir", "/other"])
    assert r_old.exit_code != 0


def test_cli_mode_755_is_octal_not_decimal():
    """`--mode 755` must mean 0o755 (493), never decimal 755 (0o1363).

    Drives the REAL synthesized parameter through Typer's parser. If `mode`
    were annotated `int`, Typer would hand over the integer 755 and the
    string assertion below would fail — which is what makes this a guard
    rather than a restatement of parse_file_mode's own unit test.
    """
    from otto.cli.param_synth import build_cli_binding
    from otto.host.transfer.base import parse_file_mode

    mode_param = next(p for p in build_cli_binding(UnixHost.put).params if p.name == "mode")
    captured = {}

    def cmd(mode=None):
        captured["raw"] = mode

    cmd.__signature__ = inspect.Signature([mode_param])
    app = typer.Typer()
    app.command()(cmd)

    result = CliRunner().invoke(app, ["--mode", "755"])
    assert result.exit_code == 0, result.output
    assert captured["raw"] == "755"  # a STRING leaves the CLI...
    assert parse_file_mode(value=captured["raw"]).value == 0o755  # ...read base-8
    assert parse_file_mode(value=captured["raw"]).value != 755  # ...never decimal


def test_cli_bad_octal_mode_exits_nonzero_with_the_parse_message(monkeypatch):
    """`--mode 789` must fail the command, not transfer with a default mode."""
    close_calls: list[None] = []

    class _Host:
        id = "h1"

        @cli_exposed
        async def put(
            self,
            src_files: str | list[str],
            dest_dir: str,
            *,
            mode: str | None = None,
        ):
            from otto.host.transfer.base import aggregate_transfer, parse_file_mode

            check = parse_file_mode(value=mode)
            return aggregate_transfer(
                per_file={f: Result(status=check.status, msg=check.msg) for f in src_files}
            )

        async def close(self):
            close_calls.append(None)

    import otto.host.os_profile as op

    # Not a RemoteHost, so not registrable: the table is replaced by a
    # mapping of the one record the CLI reads.
    monkeypatch.setattr(op, "HOST_CLASSES", {"h": _entry(_Host)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: _Host)
    app = typer.Typer(name="host", cls=HostGroup)
    host = _Host()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    r = DispatchRunner().invoke(app, ["h1", "put", "a.bin", "/opt", "--mode", "789"])
    assert r.exit_code == 2, r.output  # Status.Error
    assert "invalid octal mode" in r.output  # the parse message reaches the user
    assert close_calls == [None]


# ---------------------------------------------------------------------------
# Task 10: `otto host <id> exec --timeout` bound + advertised default
# ---------------------------------------------------------------------------


def test_exec_timeout_advertises_default_and_range(monkeypatch):
    """The synthesized --timeout carries BaseHost.exec's default and a >=0 bound."""
    app = _make_app(monkeypatch, {"u1": UnixHost})
    r = CliRunner().invoke(app, ["u1", "exec", "--help"])
    assert r.exit_code == 0, r.output
    assert "30.0" in r.output, "the default must be advertised in help"
    assert "x>=0" in r.output, "the range bound must be advertised in help"


def test_exec_rejects_a_negative_timeout(monkeypatch):
    """A negative --timeout is a clean click usage error, not a traceback."""
    app = _make_app(monkeypatch, {"u1": UnixHost})
    r = CliRunner().invoke(app, ["u1", "exec", "--timeout", "-5", "echo hi"])
    assert r.exit_code == 2, r.output
    # Typer's own bound check (pydantic-worded since typer 0.29); the panel may wrap it.
    assert "greater than or equal to 0" in " ".join(r.output.replace("│", " ").split())


def test_run_accepts_infinite_timeout(monkeypatch):
    """`--timeout inf` is the documented unbounded escape hatch: it clears the
    `min=0.0` click range bound and reaches the bound host method unchanged."""
    captured: dict = {}

    class _Host:
        id = "h1"

        @cli_exposed
        async def run(
            self,
            cmds: str,
            *,
            timeout: Annotated[float, Opt(help="Timeout.", min=0.0)] = DEFAULT_COMMAND_TIMEOUT,
        ) -> None:
            captured["timeout"] = timeout

        async def close(self) -> None:
            pass

    import otto.host.os_profile as op

    # Not a RemoteHost, so not registrable: the table is replaced by a
    # mapping of the one record the CLI reads.
    monkeypatch.setattr(op, "HOST_CLASSES", {"h": _entry(_Host)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: _Host)
    app = typer.Typer(name="host", cls=HostGroup)
    host = _Host()

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    r = DispatchRunner().invoke(app, ["h1", "run", "--timeout", "inf", "echo hi"])
    assert r.exit_code == 0, r.output
    assert captured["timeout"] == float("inf")


# ---------------------------------------------------------------------------
# A host that cannot be reached exits with one line, never a traceback (#482)
# ---------------------------------------------------------------------------


@pytest.fixture
def _not_debugging(monkeypatch):
    """No DEBUG from the developer's shell: at DEBUG the leg prints the traceback too."""
    monkeypatch.delenv("OTTO_LOG_LEVEL", raising=False)


def _raising_host_command(exc: BaseException):
    """A ``login`` command whose host raises *exc*, plus the host to inspect afterwards."""

    class _Host:
        id = "budget-ssh"
        close = AsyncMock()

        async def login(self):
            raise exc

    host = _Host()

    class _Ctx:
        obj = host
        meta: ClassVar[dict] = {}

    @cli_exposed
    async def login(self): ...

    return make_method_command("login", login), _Ctx(), host


@pytest.mark.asyncio
@pytest.mark.usefixtures("_not_debugging")
@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        pytest.param(
            ConnectionRefusedError(111, "Connect call failed ('127.0.0.1', 43677)"),
            "Connect call failed ('127.0.0.1', 43677)",
            id="refused",
        ),
        pytest.param(
            FileNotFoundError(2, "No such file or directory", "payload.txt"),
            "No such file or directory: 'payload.txt'",
            id="missing-local-file",
        ),
        # A timeout carries no message; the line must still say what failed.
        # On 3.10 asyncio's TimeoutError is not an OSError, so it is named too.
        pytest.param(asyncio.TimeoutError(), "TimeoutError", id="timeout"),
    ],
)
async def test_an_unreachable_host_exits_with_one_line_naming_it(capsys, exc, expected):
    cmd, ctx, host = _raising_host_command(exc)

    with pytest.raises(typer.Exit) as ei:
        await cmd(ctx)

    assert ei.value.exit_code == 1
    host.close.assert_awaited_once()
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "'budget-ssh'" in combined
    assert "login" in combined
    assert expected in combined
    assert "Traceback" not in combined


@pytest.mark.asyncio
@pytest.mark.usefixtures("_not_debugging")
async def test_an_ssh_protocol_error_exits_with_one_line(capsys):
    import asyncssh

    cmd, ctx, _host = _raising_host_command(asyncssh.PermissionDenied("Permission denied"))

    with pytest.raises(typer.Exit) as ei:
        await cmd(ctx)

    assert ei.value.exit_code == 1
    combined = "".join(capsys.readouterr())
    assert "'budget-ssh'" in combined
    assert "Permission denied" in combined


@pytest.mark.asyncio
async def test_a_bug_in_a_host_verb_still_raises():
    """Only the host being unreachable is framed: a bug keeps its traceback."""
    cmd, ctx, host = _raising_host_command(ValueError("a bug"))

    with pytest.raises(ValueError, match="a bug"):
        await cmd(ctx)

    host.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_debug_log_level_prints_the_unreachable_hosts_traceback(capsys, monkeypatch):
    monkeypatch.setenv("OTTO_LOG_LEVEL", "debug")
    cmd, ctx, _host = _raising_host_command(ConnectionRefusedError(111, "Connect call failed"))

    with pytest.raises(typer.Exit) as ei:
        await cmd(ctx)

    assert ei.value.exit_code == 1
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert "ConnectionRefusedError" in err


@pytest.mark.asyncio
async def test_ottos_own_connection_errors_pass_through_to_the_boundary():
    """otto's named errors already read as a sentence; ``entry()`` renders them.

    Several are ``ConnectionError`` and so ``OSError``: this leg must not
    re-frame their message with a second host label.
    """
    from otto.host.errors import SessionSetupError

    cmd, ctx, host = _raising_host_command(SessionSetupError("budget-ssh: setup hook failed"))

    with pytest.raises(SessionSetupError, match="setup hook failed"):
        await cmd(ctx)

    host.close.assert_awaited_once()


def test_synthesized_verb_carries_its_scope_opt_out():
    """Fail-first: a verb's ``__cli_scoped__`` reaches its command's callback, like its markers.

    The preamble and help admission read the leaf's verdict off
    ``ctx.command.callback``; a verb that says nothing stays scoped.
    """
    from otto.cli.expose import _synthesize_command
    from otto.cli.invoke import SCOPED_ATTR, leaf_is_scoped

    @cli_exposed
    async def opted_out(self) -> None: ...

    setattr(opted_out, SCOPED_ATTR, False)

    @cli_exposed
    async def ordinary(self) -> None: ...

    out = _synthesize_command("opted-out", "opted_out", "", opted_out, gate=True)
    plain = _synthesize_command("ordinary", "ordinary", "", ordinary, gate=True)

    assert leaf_is_scoped(None, out.callback) is False
    assert leaf_is_scoped(None, plain.callback) is True
