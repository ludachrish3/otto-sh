"""``otto host <id> <command>`` takes the flags of the options classes that cover it.

A host command goes through the one machinery every accepting command does:
``offered_options`` offers the covering classes by the command's path (``host
install``, never the host id), ``prepare_command_options`` validates and records
the values before the method runs, and the shared dry-run seam shows and masks
them. Each dispatch here goes through :func:`tests._fixtures.host_dispatch.invoke_host`,
over a real lab of the hosts it is handed, so an unknown id is refused and a
project host class gets its own menu, as on a user's line.
"""

import contextlib
import inspect
import sys
from collections.abc import Generator
from typing import Annotated, Any

import pydantic
import pytest
import typer

import otto
from otto.cli import invoke
from otto.host import Host, Product
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.params import register_options
from otto.registry import registering_project
from otto.result import Result
from otto.utils import Status, cli_exposed
from tests._fixtures.fake_project import fake_project
from tests._fixtures.host_dispatch import invoke_host
from tests._fixtures.scope_worlds import B_FLAGS, AFlags, Free, LibFlags
from tests.unit.cli.test_host import _make_host_with_session


@otto.options
class Acme:
    debug_level: Annotated[int, pydantic.Field(ge=0), typer.Option(help="Acme's level.")] = 0


@otto.options
class Token:
    token: Annotated[pydantic.SecretStr | None, typer.Option(help="A token.")] = None


@otto.options
class Blink:
    color: Annotated[str, typer.Option(help="The blink colour.")] = "red"


@otto.options
class I:  # noqa: E742 — the class registered for "host install", by the verb's initial
    i_level: Annotated[int, typer.Option(help="install's level.")] = 0


@otto.options
class E:
    e_level: Annotated[int, typer.Option(help="exec's level.")] = 0


@otto.options
class Twin:
    """Unrelated to :class:`Acme`, and spells its field."""

    debug_level: int = 0


class Agent(Product):
    """A product whose ``install`` hook records ``otto.get_options(Acme).debug_level``."""

    name = "agent"

    def __init__(self, seen: "list[int]") -> None:
        super().__init__()
        self.seen = seen

    async def stage(self, host: Host) -> Result:
        del host
        return Result(status=Status.Success)

    async def install(self, host: Host) -> Result:
        del host
        self.seen.append(otto.get_options(Acme).debug_level)
        return Result(status=Status.Success)

    async def uninstall(self, host: Host) -> Result:
        del host
        return Result(status=Status.Success)

    async def is_installed(self, host: Host) -> bool:
        del host
        return False


class MyHost(UnixHost):
    """A project's host class with a verb no built-in class has."""

    @cli_exposed()
    async def blink(self) -> str:
        """Blink the board's LED."""
        return "blinked"


def _r1(name: str = "r1") -> UnixHost:
    return _make_host_with_session([("", 0)], name=name)


def _my_host(name: str) -> MyHost:
    return MyHost(
        ip="10.0.0.2",
        element=Element(name=name),
        creds=[Cred(login="admin", password="secret")],
        log=LogMode.NORMAL,
        term="telnet",
    )


def _register(cls: "type | str", verbs: "list[str]", *, project: "str | None" = None) -> None:
    with registering_project(project) if project else contextlib.nullcontext():
        register_options(cls, verbs=verbs)


def _recording(host: Any, verb: str) -> "list[dict[str, Any]]":
    """Replace *host*'s *verb* with one taking ``**kwargs``; return what each call was handed."""
    calls: list[dict[str, Any]] = []

    async def recorded(*args: Any, **kwargs: Any) -> Any:
        calls.append({"args": args, "kwargs": kwargs, "debug_level": _level()})

    setattr(host, verb, recorded)
    return calls


def _level() -> int:
    return otto.get_options(Acme).debug_level


@pytest.fixture
def my_host_class() -> "Generator[None]":
    import otto.host.os_profile as op

    op.register_host_class("t1331-my-host", MyHost)
    try:
        yield
    finally:
        op.HOST_CLASSES.unregister(name="t1331-my-host")


def _ok(result: Any) -> Any:
    assert result.exit_code == 0, (result.output, result.exception)
    return result


def _no_such_option(result: Any) -> None:
    assert result.exit_code == 2, (result.output, result.exception)
    assert "No such option" in result.output, result.output


# --- offered, recorded, validated --------------------------------------------------


def test_a_host_class_flag_shows_in_the_verbs_help_and_reaches_the_hook(monkeypatch):
    _register(Acme, ["host"])
    seen: list[int] = []
    r1 = _r1()
    r1.products = [Agent(seen)]
    shown = _ok(invoke_host(monkeypatch, {"r1": r1}, ["host", "r1", "install", "--help"]))
    assert "--debug-level" in shown.output

    install = r1.install
    handed: list[dict[str, Any]] = []

    async def install_recorded(**kwargs: Any) -> Any:
        handed.append(kwargs)
        return await install(**kwargs)

    install_recorded.__signature__ = inspect.signature(install)  # ty: ignore[unresolved-attribute]
    r1.install = install_recorded  # type: ignore[method-assign]
    _ok(invoke_host(monkeypatch, {"r1": r1}, ["host", "r1", "install", "--debug-level", "3"]))
    assert seen == [3]
    [kwargs] = handed
    assert "debug_level" not in kwargs


def test_a_host_command_entry_reaches_that_command_only(monkeypatch):
    _register(Acme, ["host install"])
    r1 = _r1()
    calls = _recording(r1, "exec")
    _no_such_option(
        invoke_host(monkeypatch, {"r1": r1}, ["host", "r1", "exec", "ls", "--debug-level", "3"])
    )
    assert calls == []
    shown = _ok(invoke_host(monkeypatch, {"r1": r1}, ["host", "r1", "install", "--help"]))
    assert "--debug-level" in shown.output


def test_a_bad_value_is_a_usage_error_before_the_body(monkeypatch):
    _register(Acme, ["host"])
    r1 = _r1()
    calls = _recording(r1, "exec")
    result = invoke_host(
        monkeypatch, {"r1": r1}, ["host", "r1", "exec", "ls", "--debug-level", "-1"]
    )
    assert result.exit_code == 2, result.output
    assert calls == []


# --- the dry run (§6 item 9) ---------------------------------------------------------


def _lines(result: Any) -> "list[str]":
    return result.output.splitlines()


def test_the_dry_run_validates_shows_and_masks_a_covering_class(monkeypatch):
    _register(Acme, ["host"])
    _register(Token, ["host"])
    r1 = _r1()
    calls = _recording(r1, "exec")
    argv = ["-n", "host", "r1", "exec", "make install", "--debug-level", "3", "--token", "s3cret"]
    result = _ok(invoke_host(monkeypatch, {"r1": r1}, argv))
    lines = _lines(result)
    [would_run] = [line for line in lines if "would run:" in line]
    # The program name is the test runner's ("root"); the rest is the line the dry-run docs show.
    assert would_run.strip().split(" ", 3)[3] == (
        "host r1 exec 'make install' --debug-level 3 --token <hidden>"
    ), would_run
    assert any(line.strip() == "options:" for line in lines), result.output
    assert any("Acme: debug_level=3" in line for line in lines), result.output
    assert any("Token: token=<hidden>" in line for line in lines), result.output
    assert "s3cret" not in result.output
    assert calls == []

    bad = invoke_host(
        monkeypatch, {"r1": r1}, ["-n", "host", "r1", "exec", "x", "--debug-level", "-1"]
    )
    assert bad.exit_code == 2, bad.output
    assert "would run:" not in bad.output

    shown = _ok(invoke_host(monkeypatch, {"r1": r1}, ["host", "r1", "exec", "--help"]))
    assert "--token" in shown.output
    [token_row] = [line for line in shown.output.splitlines() if "--token" in line]
    assert "default" not in token_row.lower(), token_row


def test_a_dry_run_of_a_host_command_with_no_covering_class_is_unchanged(monkeypatch):
    r1 = _r1()
    calls = _recording(r1, "exec")
    result = _ok(invoke_host(monkeypatch, {"r1": r1}, ["-n", "host", "r1", "exec", "true"]))
    lines = _lines(result)
    assert not any(line.strip() == "options:" for line in lines), result.output
    [would_run] = [line for line in lines if "would run:" in line]
    assert would_run.rstrip().endswith("host r1 exec true"), would_run
    assert "references resolve: host 'r1'" in " ".join(result.output.split())
    assert calls == []


def test_a_dry_run_with_probe_and_a_previewing_verb_use_the_validated_values(
    monkeypatch, tmp_path
):  # Review Focus 4
    probed: list[object] = []
    monkeypatch.setattr("otto.cli.probe.run_probe", lambda refs: probed.append(refs) or [])
    _register(Acme, ["host"])
    r1 = _r1()
    calls = _recording(r1, "exec")

    argv = ["-n", "--probe", "host", "r1", "exec", "x", "--debug-level", "3"]
    probe = _ok(invoke_host(monkeypatch, {"r1": r1}, argv))
    assert probed, probe.output
    assert any("Acme: debug_level=3" in line for line in _lines(probe)), probe.output
    assert calls == []

    probed.clear()
    argv = ["-n", "--probe", "host", "r1", "exec", "x", "--debug-level", "-1"]
    assert invoke_host(monkeypatch, {"r1": r1}, argv).exit_code == 2
    assert probed == []

    # `get` previews: its body runs under -n, with the validated values.
    gets = _recording(r1, "get")
    argv = ["-n", "host", "r1", "get", "/etc/hosts", str(tmp_path), "--debug-level", "3"]
    _ok(invoke_host(monkeypatch, {"r1": r1}, argv))
    assert [call["debug_level"] for call in gets] == [3]
    assert "debug_level" not in gets[0]["kwargs"]
    gets.clear()
    argv = ["-n", "host", "r1", "get", "/etc/hosts", str(tmp_path), "--debug-level", "-1"]
    assert invoke_host(monkeypatch, {"r1": r1}, argv).exit_code == 2
    assert gets == []


def test_a_host_method_taking_kwargs_receives_only_its_own_parameters(monkeypatch):
    _register(Acme, ["host"])
    _register(Free, ["host"])
    r1 = _r1()
    calls = _recording(r1, "exec")
    argv = ["host", "r1", "exec", "ls", "--debug-level", "3", "--free", "2"]
    _ok(invoke_host(monkeypatch, {"r1": r1}, argv))
    [call] = calls
    assert call["debug_level"] == 3
    assert "debug_level" not in call["kwargs"]
    assert "free" not in call["kwargs"]


# --- the command's path decides, never the host -------------------------------------


def test_an_unknown_host_id_still_offers_the_flag_and_the_leaf_refuses_the_id(
    monkeypatch,
):  # Review Focus 2
    _register(Acme, ["host"])
    hosts = {"r1": _r1()}
    shown = _ok(invoke_host(monkeypatch, hosts, ["host", "ghost", "install", "--help"]))
    assert "--debug-level" in shown.output
    result = invoke_host(monkeypatch, hosts, ["host", "ghost", "install", "--debug-level", "3"])
    assert result.exit_code == 1, result.output
    assert "No host with ID 'ghost'" in result.output
    assert "No such option" not in result.output


def test_a_project_host_class_gets_its_own_menu_and_its_verbs_flags(monkeypatch, my_host_class):
    _register(Blink, ["host blink"])
    hosts = {"r1": _r1(), "s1": _my_host("s1")}
    shown = _ok(invoke_host(monkeypatch, hosts, ["host", "s1", "blink", "--help"]))
    assert "--color" in shown.output
    unknown = invoke_host(monkeypatch, hosts, ["host", "r1", "blink"])
    assert unknown.exit_code == 2, unknown.output
    assert "No such command 'blink'" in unknown.output


@pytest.mark.parametrize(
    ("host_id", "verb"), [("install", "exec"), ("exec", "install"), ("install", "install")]
)
def test_the_leaf_decides_coverage_never_the_host_id(host_id, verb, monkeypatch):
    _register(I, ["host install"])
    _register(E, ["host exec"])
    hosts = {host_id: _r1(host_id)}
    mine, other = ("--i-level", "--e-level") if verb == "install" else ("--e-level", "--i-level")
    shown = _ok(invoke_host(monkeypatch, hosts, ["host", host_id, verb, "--help"]))
    assert mine in shown.output
    assert other not in shown.output
    words = ["true"] if verb == "exec" else []
    _recording(hosts[host_id], verb)
    _ok(invoke_host(monkeypatch, hosts, ["host", host_id, verb, *words, mine, "1"]))
    _no_such_option(invoke_host(monkeypatch, hosts, ["host", host_id, verb, *words, other, "1"]))


# --- only the command being run (§5.4, §7, §9) -----------------------------------------


@pytest.fixture
def counting_merge(monkeypatch) -> "list[str]":
    """Every ``what=`` the offer's merge is called with."""
    asked: list[str] = []
    merge = invoke.merge_option_params

    def counted(*args: Any, **kwargs: Any) -> Any:
        asked.append(kwargs["what"])
        return merge(*args, **kwargs)

    monkeypatch.setattr(invoke, "merge_option_params", counted)
    return asked


def test_only_the_command_being_run_builds_flags(monkeypatch, counting_merge):
    _register(Acme, ["host install"])
    _register(Free, ["host ls"])
    hosts = {"r1": _r1()}
    _recording(hosts["r1"], "ls")
    _ok(invoke_host(monkeypatch, hosts, ["host", "r1", "ls"]))
    _ok(invoke_host(monkeypatch, hosts, ["host", "r1", "--help"]))
    assert counting_merge, "the test needs the merge to be watched"
    assert "otto host install" not in counting_merge


LAZY_MODULE = "t1331_lazy_host_mod"


def test_a_lazily_registered_class_for_another_host_command_is_not_imported(monkeypatch, tmp_path):
    (tmp_path / f"{LAZY_MODULE}.py").write_text(
        "import otto\n\n\n@otto.options\nclass Cls:\n    lazy_level: int = 0\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, LAZY_MODULE, raising=False)
    _register(f"{LAZY_MODULE}:Cls", ["host install"])
    hosts = {"r1": _r1()}
    _recording(hosts["r1"], "ls")
    _ok(invoke_host(monkeypatch, hosts, ["host", "r1", "ls"]))
    assert LAZY_MODULE not in sys.modules
    shown = _ok(invoke_host(monkeypatch, hosts, ["host", "r1", "install", "--help"]))
    assert "--lazy-level" in shown.output


def test_a_collision_stops_that_host_command_and_nothing_else(monkeypatch):
    _register(Acme, ["host install"], project="a")
    _register(Twin, ["host install"], project="b")
    projects = [fake_project("a"), fake_project("b")]
    hosts = {"r1": _r1()}
    argv = ["host", "r1", "install"]
    stopped = invoke_host(monkeypatch, hosts, argv, projects=projects, entry=True)
    assert stopped.exit_code == 1, stopped.output
    assert "Acme" in stopped.output
    assert "Twin" in stopped.output
    _recording(hosts["r1"], "ls")
    _ok(invoke_host(monkeypatch, hosts, ["host", "r1", "ls"], projects=projects))
    menu = _ok(invoke_host(monkeypatch, hosts, ["host", "r1", "--help"], projects=projects))
    assert any(line.split()[1:3] == ["install", "Stage,"] for line in _lines(menu)), menu.output


# --- the selection (§6 items 13 and 20) ------------------------------------------------


@pytest.fixture
def host_world(scope_world: Any) -> Any:
    """``tests/_fixtures/scope_worlds.py``'s world, its classes registered for ``host`` too."""
    for cls, project in ((AFlags, "a"), (B_FLAGS, "b"), (LibFlags, "lib"), (Free, None)):
        with registering_project(project) if project else contextlib.nullcontext():
            register_options(cls, verbs=["flash", "host"], overwrite=True)
    return scope_world


def test_a_host_command_follows_the_selection(monkeypatch, host_world):
    hosts = {"r1": _r1()}
    projects = host_world.projects
    _recording(hosts["r1"], "exec")

    def run(argv: "list[str]") -> Any:
        return invoke_host(monkeypatch, hosts, argv, projects=projects)

    alpha = ["-l", "alpha1"]
    _no_such_option(run([*alpha, "host", "r1", "exec", "true", "--b-level", "1"]))
    shown = _ok(run([*alpha, "host", "r1", "exec", "--help"])).output
    assert "--b-level" not in shown
    assert "--a-level" in shown
    _ok(run([*alpha, "host", "r1", "exec", "true", "--a-level", "1", "--free", "1"]))
    _ok(run([*alpha, "-I", "b", "host", "r1", "exec", "true", "--b-level", "1"]))
    _no_such_option(run([*alpha, "-E", "a", "host", "r1", "exec", "true", "--a-level", "1"]))


def test_an_unknown_include_name_stops_a_host_commands_help(monkeypatch, host_world):
    hosts = {"r1": _r1()}
    for argv in (
        ["-I", "acm", "host", "r1", "exec", "true", "--a-level", "1"],
        ["-I", "acm", "host", "r1", "exec", "--help"],
    ):
        run = invoke_host(monkeypatch, hosts, argv, projects=host_world.projects)
        assert run.exit_code == 2, (argv, run.output)
        assert "no project 'acm'" in run.output
        assert "--a-level" not in run.output


@otto.options
class ASecret:
    a_token: Annotated[pydantic.SecretStr, typer.Option(help="a's token.")] = pydantic.SecretStr("")


def test_three_host_dry_runs_in_one_process_each_see_their_own_flags(monkeypatch, host_world):
    with registering_project("a"):
        register_options(ASecret, verbs=["host"])
    hosts = {"r1": _r1()}
    calls = _recording(hosts["r1"], "exec")
    in_scope = ["host", "r1", "exec", "true", "--a-level", "3", "--a-token", "s3cret"]

    def run(argv: "list[str]") -> Any:
        return invoke_host(monkeypatch, hosts, argv, projects=host_world.projects)

    # Out of scope by the lab: under `-l alpha1 -E a` no project targets r1,
    # and a scoped host command refuses a run with no host in play.
    for excluded in (False, True, False):
        switches = ["-l", "beta1" if excluded else "alpha1"]
        if excluded:
            _no_such_option(run([*switches, "-n", *in_scope]))
            planned = _ok(run([*switches, "-n", "host", "r1", "exec", "true"])).output
            assert "AFlags" not in planned
            assert "<hidden>" not in planned
        else:
            planned = _ok(run([*switches, "-n", *in_scope])).output
            [would_run] = [line for line in planned.splitlines() if "would run:" in line]
            assert "--a-level 3" in would_run
            assert "--a-token <hidden>" in would_run
            assert "AFlags: a_level=3" in planned, planned
            assert "s3cret" not in planned
    assert calls == []


def test_a_host_verb_that_opts_out_of_scoping_offers_the_same_flags(monkeypatch, host_world):
    """``scoped`` is about the run's scope preamble, never about which flags a command offers."""
    hosts = {"r1": _r1()}
    _recording(hosts["r1"], "exec")
    monkeypatch.setattr(UnixHost.exec, invoke.SCOPED_ATTR, False, raising=False)

    def run(argv: "list[str]") -> Any:
        return invoke_host(monkeypatch, hosts, argv, projects=host_world.projects)

    alpha = ["-l", "alpha1"]
    _no_such_option(run([*alpha, "host", "r1", "exec", "true", "--b-level", "1"]))
    _ok(run([*alpha, "host", "r1", "exec", "true", "--a-level", "1"]))
    shown = _ok(run([*alpha, "host", "r1", "exec", "--help"])).output
    assert "--a-level" in shown
    assert "--b-level" not in shown


def test_ctx_verb_is_host_and_the_body_reads_the_value(monkeypatch):  # §6 item 8
    _register(Acme, ["host"])
    r1 = _r1()
    seen: list[object] = []

    async def exec_reading(*args: Any, **kwargs: Any) -> Any:
        seen.append(_level())
        seen.append(otto.get_context().verb)

    r1.exec = exec_reading  # type: ignore[method-assign]
    _ok(invoke_host(monkeypatch, {"r1": r1}, ["host", "r1", "exec", "ls", "--debug-level", "3"]))
    assert seen == [3, "host"]


# --- reserved names of a host command: the context parameter and the method's own ------


@otto.options
class Ctx:
    ctx: int = 0


@otto.options
class Timeout:
    timeout: float = 0


@otto.options
class Wait:
    wait_s: Annotated[float, typer.Option("--timeout")] = 0


@otto.options
class Term:
    term: Annotated[str, typer.Option(help="A class's own --term.")] = "none"


def test_a_covering_field_named_like_the_context_parameter_collides(monkeypatch, capsys):
    _register(Ctx, ["host exec"])
    hosts = {"r1": _r1()}
    stopped = invoke_host(monkeypatch, hosts, ["host", "r1", "exec", "ls"], entry=True)
    assert stopped.exit_code == 1, stopped.output
    said = " ".join(stopped.output.split())
    assert "collides with the context parameter 'ctx' of otto host exec" in said
    assert "Ctx" in said
    _recording(hosts["r1"], "ls")
    _ok(invoke_host(monkeypatch, hosts, ["host", "r1", "ls"]))


@pytest.mark.parametrize("cls", [Timeout, Wait], ids=["by-name", "by-spelling"])
def test_a_field_that_spells_a_host_method_parameter_collides_by_name_and_by_spelling(
    cls, monkeypatch, capsys
):
    _register(cls, ["host exec"])
    stopped = invoke_host(monkeypatch, {"r1": _r1()}, ["host", "r1", "exec", "ls"], entry=True)
    assert stopped.exit_code == 1, stopped.output
    said = " ".join(stopped.output.split())
    assert "collides with parameter 'timeout' of otto host exec" in said
    assert cls.__name__ in said


class FlashA(UnixHost):
    @cli_exposed()
    async def flash(self, force: bool = False) -> str:
        """Flash A."""
        return "a"


class FlashB(UnixHost):
    @cli_exposed()
    async def flash(self) -> str:
        """Flash B."""
        return "b"


@otto.options
class Force:
    force: bool = False


def test_one_verb_on_two_classes_is_judged_by_the_resolved_class(monkeypatch, capsys):
    import otto.host.os_profile as op

    op.register_host_class("t1331-flash-a", FlashA)
    op.register_host_class("t1331-flash-b", FlashB)
    try:
        _register(Force, ["host flash"])

        def host(cls: type, name: str) -> Any:
            return cls(
                ip="10.0.0.2",
                element=Element(name=name),
                creds=[Cred(login="admin", password="secret")],
                log=LogMode.NORMAL,
                term="telnet",
            )

        hosts = {"a1": host(FlashA, "a1"), "b1": host(FlashB, "b1")}
        seen: list[bool] = []

        async def flash(**kw: Any) -> str:
            seen.append(otto.get_options(Force).force)
            return "b"

        flash.__signature__ = inspect.signature(FlashB.flash)  # ty: ignore[unresolved-attribute]
        hosts["b1"].flash = flash
        stopped = invoke_host(monkeypatch, hosts, ["host", "a1", "flash"], entry=True)
        assert stopped.exit_code == 1, stopped.output
        said = " ".join(stopped.output.split())
        assert "collides with parameter 'force' of otto host flash" in said
        _ok(invoke_host(monkeypatch, hosts, ["host", "b1", "flash", "--force"]))
        assert seen == [True]
    finally:
        op.HOST_CLASSES.unregister(name="t1331-flash-a")
        op.HOST_CLASSES.unregister(name="t1331-flash-b")


def test_the_host_groups_own_options_are_not_reserved(monkeypatch):
    _register(Term, ["host exec"])
    argv = ["host", "--term", "ssh", "r1", "exec", "--term", "x", "--help"]
    shown = _ok(invoke_host(monkeypatch, {"r1": _r1()}, argv))
    assert "--term" in shown.output  # the class's flag, offered beside the group's
