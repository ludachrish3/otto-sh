"""``otto.EVERY_VERB`` registers an options class for every command that accepts registered options.

The constant is the entry ``"*"``: stored, cached and judged as any other
entry, with ``otto.params.entry_covers`` the one place that knows it covers
every command path. A command that does not accept registered options is
passed over, a command registered after the class is covered as well, and a
collision with one command's own parameter stops that command alone, with the
shared merge's message naming the way out.

The registered classes and commands are removed again after each test by the
root conftest's registry isolation (and each command a test registers is
unregistered by the test itself).
"""

import sys
from typing import Annotated, Any

import pytest
import typer
from typer.testing import CliRunner

import otto
import otto.params
from otto.cli.registry import CLI_COMMANDS, check_option_entries, register_cli_command
from otto.params import (
    OptionsRegistrationError,
    covering,
    register_options,
    registrations,
    verbs_for,
)
from otto.registry import registering_project
from tests._fixtures import plugin_commands
from tests._fixtures.bootstrap_seam import fake_bootstrap_result
from tests._fixtures.fake_project import fake_project
from tests._fixtures.host_dispatch import invoke_host
from tests._fixtures.run_projects import (  # noqa: F401 — fixtures
    _generated_modules_evicted,
    inner_pytest_env,
    one_project,
    project_root,
)
from tests.unit.options.test_every_entry_point import (  # the §9 entry points' own rig
    _ENSURED_TEST,
    Acme,
    _host_install,
    _otto_test,
    _register_project,
    _wire_project,
    acme,  # noqa: F401 — fixture
    dispatch,
)

FEWER_COMMANDS = (
    "or name fewer commands in its verbs= "
    "(a class registered with otto.EVERY_VERB then gives up the commands added later)"
)
"""The shared merge's last words for a field a command's own parameter spells."""


def _said(text: str) -> str:
    """*text* with the terminal's wrapping undone."""
    return " ".join(text.split())


# --- the constant and its form -------------------------------------------------------


def test_the_constant_is_exported_from_otto_and_otto_params():
    assert otto.EVERY_VERB is otto.params.EVERY_VERB
    assert otto.EVERY_VERB == "*"
    assert "EVERY_VERB" in otto.__all__
    assert "EVERY_VERB" in otto.params.__all__


@pytest.mark.parametrize("verbs", [otto.EVERY_VERB, [otto.EVERY_VERB], "*"])
def test_both_forms_register_the_same_thing(verbs):
    @otto.options(verbs=verbs)
    class C:
        x: int = 0

    assert verbs_for(C) == [otto.EVERY_VERB]

    class D:
        x: int = 0

    register_options(D, verbs=verbs)
    assert verbs_for(D) == [otto.EVERY_VERB]


@pytest.mark.parametrize(
    "verbs",
    [
        [otto.EVERY_VERB, "run"],
        ["run", otto.EVERY_VERB],
        [otto.EVERY_VERB, otto.EVERY_VERB],
        (otto.EVERY_VERB,),
        ["* run"],
        ["run *"],
    ],
)
def test_every_verb_stands_alone(verbs):
    with pytest.raises(OptionsRegistrationError, match=r"otto\.EVERY_VERB") as raised:
        otto.options(verbs=verbs)(type("C", (), {}))
    assert "*" not in str(raised.value)
    with pytest.raises(OptionsRegistrationError, match=r"otto\.EVERY_VERB") as again:
        register_options(type("D", (), {}), verbs=verbs)
    assert str(again.value) == str(raised.value)
    assert [r for r in registrations() if r.key.endswith((":C", ":D"))] == []


@pytest.mark.parametrize(
    ("verbs", "said"),
    [
        (
            (otto.EVERY_VERB,),
            (
                'verbs must be a list of entries, such as ["run", "run install"]; got '
                "(otto.EVERY_VERB,) (otto.EVERY_VERB, given alone, names every command)"
            ),
        ),
        (
            ["* run"],
            (
                "verbs entry otto.EVERY_VERB + ' run' is not one or two command names joined by "
                'one space, such as "run" or "run install"; otto.EVERY_VERB names every command '
                "and stands alone, as verbs=otto.EVERY_VERB"
            ),
        ),
        (
            ["run *"],
            (
                "verbs entry 'run ' + otto.EVERY_VERB is not one or two command names joined by "
                'one space, such as "run" or "run install"; otto.EVERY_VERB names every command '
                "and stands alone, as verbs=otto.EVERY_VERB"
            ),
        ),
    ],
)
def test_a_refusal_names_the_constant_wherever_it_was_given(verbs, said):
    """The whole message, the constant by its name, never ``*``."""
    with pytest.raises(OptionsRegistrationError) as raised:
        register_options(type("C", (), {}), verbs=verbs)
    assert str(raised.value) == said


def test_beside_another_entry_it_says_what_to_drop():
    with pytest.raises(OptionsRegistrationError) as raised:
        register_options(type("C", (), {}), verbs=[otto.EVERY_VERB, "run"])
    assert str(raised.value) == ("otto.EVERY_VERB names every command and stands alone; drop 'run'")


def test_a_string_that_is_not_the_constant_is_still_not_a_list():
    with pytest.raises(OptionsRegistrationError) as raised:
        register_options(type("C", (), {}), verbs="run")
    said = str(raised.value)
    assert said.startswith('verbs must be a list of entries, such as ["run", "run install"]')
    assert "otto.EVERY_VERB" in said


def test_it_covers_every_path_and_resolves_nothing():
    register_options("every_mod:Cls", verbs=otto.EVERY_VERB)
    for path in [("test",), ("run", "x"), ("host", "exec"), ("flash", "erase"), ("cov", "get")]:
        assert [r.key for r in covering(path)] == ["every_mod:Cls"], path
    assert "every_mod" not in sys.modules


def test_a_registration_that_cannot_be_imported_names_the_constant():
    from otto.params import resolve_registration

    with registering_project("a"):
        register_options("every_verb_nowhere:Cls", verbs=otto.EVERY_VERB)
    [registration] = [r for r in registrations() if r.key == "every_verb_nowhere:Cls"]
    with pytest.raises(OptionsRegistrationError) as raised:
        resolve_registration(registration)
    said = str(raised.value)
    assert "registered for otto.EVERY_VERB by project 'a'" in said, said
    assert "'*'" not in said, said


def test_the_startup_check_judges_nothing_for_it(tmp_path):
    with registering_project("a"):
        register_options("every_mod:Cls", verbs=otto.EVERY_VERB)
    result = fake_bootstrap_result([fake_project("a", root=tmp_path / "a")])
    check_option_entries(result)
    assert [e for e in result.errors if getattr(e, "source", None) == "options"] == []


def test_plain_options_still_registers_nothing():
    @otto.options
    class C:
        x: int = 0

    assert verbs_for(C) is None


# --- one class, every accepting command -----------------------------------------------


@pytest.mark.parametrize(
    "entry", ["otto test", "otto run install", "otto host <id> install", "otto flash erase"]
)
def test_one_class_reaches_test_run_host_and_a_plugin_command_through_one_input(
    entry, monkeypatch, request, tmp_path
):
    """§9 "Every command": ``--debug-level 3`` reaches each body or hook as 3.

    The rig is ``test_every_entry_point``'s, its ``acme`` fixture included.
    """
    from otto.cli.run import run_app
    from otto.run_context import reset_context, set_context

    ctx, seen = request.getfixturevalue("acme")
    register_options(Acme, verbs=otto.EVERY_VERB, overwrite=True)
    _register_project()
    if entry == "otto test":
        request.getfixturevalue("one_project")(files={"tests/test_agent.py": _ENSURED_TEST})
        result = _otto_test(ctx, tmp_path, ["TestAgent", "--debug-level", "3"])
        assert result.exit_code == 0, result.output
        assert seen == [3]
    elif entry == "otto run install":
        _wire_project(monkeypatch)
        token = set_context(ctx)
        try:
            result = dispatch.invoke(
                run_app, ["install", "--debug-level", "3"], async_leaves=True, accepts_options=True
            )
        finally:
            reset_context(token)
        assert result.exit_code == 0, result.output
        assert seen == [3]
    elif entry == "otto host <id> install":
        result = _host_install(seen, monkeypatch, ["--debug-level", "3"])
        assert result.exit_code == 0, result.output
        assert seen == [3]
    else:
        _wire_project(monkeypatch)
        monkeypatch.setattr(plugin_commands, "Acme", Acme)  # the body reads this class
        with plugin_commands.registered(accepts_options=True):
            result = CliRunner().invoke(
                otto.app, ["flash", "erase", "--debug-level", "3"], env={"OTTO_LAB": ""}
            )
            assert result.exit_code == 0, (result.output, result.exception)
            assert [(r.command, r.debug_level) for r in plugin_commands.RECEIVED] == [
                ("flash erase", 3)
            ]


@otto.options
class Level:
    debug_level: Annotated[int, typer.Option(help="Every command's level.")] = 0


@pytest.mark.parametrize(
    "argv",
    [["link", "list"], ["tunnel", "list"], ["monitor"], ["cov", "check-stamp"], ["schema"]],
)
def test_it_passes_over_the_commands_that_do_not_accept(argv, scope_world, otto_cli):
    register_options(Level, verbs=otto.EVERY_VERB)
    shown = otto_cli([*argv, "--help"])
    assert shown.code == 0, shown
    assert "--debug-level" not in shown.stdout
    assert "error" not in shown.text
    assert "warning" not in shown.text
    assert "--debug-level" in otto_cli(["flash", "erase", "--help"]).stdout


def test_a_command_registered_after_the_class_is_covered(scope_world, otto_cli):
    register_options(Level, verbs=otto.EVERY_VERB)

    def late(ctx: typer.Context) -> None:  # pragma: no cover — only its help is shown
        """A command registered after the class."""

    register_cli_command("late", late, lab_free=True, accepts_options=True)
    try:
        shown = otto_cli(["late", "--help"])
        assert shown.code == 0, shown
        assert "--debug-level" in shown.stdout
    finally:
        CLI_COMMANDS.unregister(name="late")


# --- collisions --------------------------------------------------------------------------


@otto.options
class Force:
    force: Annotated[bool, typer.Option(help="Force it.")] = False


@otto.options
class ForceSpelled:
    overwrite: Annotated[bool, typer.Option("--force", help="Force it, by another name.")] = False


@pytest.mark.parametrize(
    ("cls", "verbs", "remedy"),
    [
        (Force, otto.EVERY_VERB, "rename the field"),
        (Force, ["flash"], "rename the field"),
        (ForceSpelled, otto.EVERY_VERB, "respell the flag"),
    ],
    ids=["every-verb", "named", "by-spelling"],
)
def test_a_collision_with_one_commands_own_parameter_stops_that_command_only(
    cls, verbs, remedy, scope_world, otto_cli
):
    """``flash image write`` has its own ``--force``: it stops; its siblings and the rest run.

    One shared way out whatever the class's entries (D10), after the remedy
    of its kind: a name is renamed, a hand-written spelling respelled.
    """
    with registering_project("a"):
        register_options(cls, verbs=verbs)
    stopped = otto_cli(["flash", "image", "write"])
    assert stopped.code == 1, stopped
    said = _said(stopped.text)
    assert said.startswith("error: "), said
    assert "collides with parameter 'force' of otto flash image write" in said
    assert cls.__qualname__ in said
    assert said.endswith(f"{remedy}, {FEWER_COMMANDS}"), said
    for argv in (["flash", "erase"], ["flash", "verify"]):
        assert otto_cli(argv).code == 0, argv
    assert [r.command for r in plugin_commands.RECEIVED] == ["flash erase", "flash verify"]
    for argv in (["run", "--help"], ["test", "--help"]):
        ran = otto_cli(argv)
        assert ran.code == 0, (argv, ran)


@otto.options
class ALevel:
    level: Annotated[int, typer.Option(help="a's shared level.")] = 0


@otto.options
class BLevel:
    level: Annotated[int, typer.Option(help="b's shared level.")] = 0


def test_two_every_command_classes_that_share_a_name_stop_each_accepting_command_and_nothing_else(
    scope_world, otto_cli, monkeypatch
):
    from otto.instructions import instruction
    from tests.unit.cli.test_host import _make_host_with_session

    @instruction()
    async def show() -> None:  # pragma: no cover — stopped before it runs, or only parsed
        """Show."""

    scope_world.register(ALevel, otto.EVERY_VERB, project="a")
    scope_world.register(BLevel, otto.EVERY_VERB, project="b")

    def stops(run: Any, argv: "list[str]") -> None:
        assert run.code == 1, (argv, run)
        said = _said(run.text)
        assert "project 'a'" in said, (argv, said)
        assert "project 'b'" in said, (argv, said)

    for argv in (["run", "show"], ["test"], ["flash", "erase"]):
        stops(otto_cli(argv), argv)
    assert plugin_commands.RECEIVED == []

    from otto.bootstrap import bootstrap

    assert [p.name for p in bootstrap().projects] == ["a", "b", "lib"]
    helps = (["--help"], ["run", "--list-instructions"], ["link", "--help"], ["schema", "--help"])
    for argv in helps:
        ran = otto_cli(argv)
        assert ran.code == 0, (argv, ran)

    for switches in (["-E", "b"], ["-l", "alpha1"]):
        for argv in (["run", "show", "--help"], ["test", "--help"], ["flash", "erase"]):
            ran = otto_cli([*switches, *argv])
            assert ran.code == 0, (switches, argv, ran)

    # A host command, over a lab both projects apply to (no lab patterns: every lab).
    hosts = {"r1": _make_host_with_session([("", 0)])}
    projects = [fake_project(name, project_scope=None, root=f"/p/{name}") for name in "ab"]
    stopped = invoke_host(
        monkeypatch, hosts, ["host", "r1", "exec", "ls"], projects=projects, entry=True
    )
    assert stopped.exit_code == 1, stopped.output
    said = _said(stopped.output)
    assert "project 'a'" in said, said
    assert "project 'b'" in said, said
    shown = invoke_host(
        monkeypatch, hosts, ["-E", "b", "host", "r1", "exec", "--help"], projects=projects
    )
    assert shown.exit_code == 0, shown.output
    assert "--level" in shown.output
