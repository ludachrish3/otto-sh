"""Help and the Python TAB paths hide what the run's projects do not contribute (#1337).

``otto.cli.invoke.offered_scope`` is the one Python answer: root help, ``otto run``'s
menu and their TABs filter through ``offered_names`` by it, and the flags a command
offers through ``kept_projects`` (its ``kept``). The world is
``tests/_fixtures/scope_worlds.py``'s -- ``a`` (``alpha.*``, requires ``lib``), ``b``
(``beta.*``) and ``lib`` (``gamma.*``) -- where each project also contributes a
project-only instruction (``a-flash``), registers a standalone instruction
(``a-tool``) and a root verb (``a-verb``).

A project instruction is offered when the walk visits one of its contributors
(``kept``); a standalone instruction or a root verb when its owner takes part or a
project taking part requires it (``visible``). Otto's seven are always offered.
"""

import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer

from otto.cli.registry import CLI_COMMANDS, register_cli_command
from otto.registry import registering_project, set_completion_names
from tests._fixtures.entry_runner import bash_tab, complete
from tests._fixtures.scope_worlds import ENV

PROJECTS = ("a", "b", "lib")

SEVEN = (
    "install",
    "uninstall",
    "cleanup",
    "get-logs",
    "install-tools",
    "uninstall-tools",
    "status",
)
"""Otto's own project instructions: no project contributes them, so they are always offered."""


def _listed(text: str, name: str) -> bool:
    """Whether *name* appears in *text* as a whole word (``b-flash`` is not in ``lib-flash``)."""
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) is not None


def _contribute(ran: "list[str]") -> None:
    """Register each project's ``<p>-flash``, ``<p>-tool`` and ``<p>-verb``; *ran* records runs."""
    from otto.instructions import instruction
    from otto.project import ProjectActions, register_project_actions

    class AActions(ProjectActions):
        @instruction(require_dependencies=False)
        async def a_flash(self) -> None:
            ran.append("a-flash")

    class BActions(ProjectActions):
        @instruction(require_dependencies=False)
        async def b_flash(self) -> None:
            ran.append("b-flash")

    class LibActions(ProjectActions):
        @instruction(require_dependencies=False)
        async def lib_flash(self) -> None:
            ran.append("lib-flash")

    def tool(name: str) -> "Callable[[], Any]":
        async def body() -> None:
            ran.append(name)

        body.__name__ = name.replace("-", "_")
        return body

    def verb(name: str) -> "Callable[[], None]":
        def body() -> None:
            ran.append(name)

        body.__name__ = name.replace("-", "_")
        return body

    for project, cls in (("a", AActions), ("b", BActions), ("lib", LibActions)):
        with registering_project(project):
            register_project_actions(cls)
            instruction(f"{project}-tool")(tool(f"{project}-tool"))
            register_cli_command(
                f"{project}-verb", verb(f"{project}-verb"), lab_free=True, help=f"{project}'s verb."
            )


@pytest.fixture
def ran(scope_world, monkeypatch) -> "list[str]":
    """The world's entries registered, the completion cache neither read nor written."""
    calls: "list[str]" = []
    _contribute(calls)
    monkeypatch.setattr("otto.cli.main._cached_names_payload", lambda projects: None)
    monkeypatch.setattr("otto.cli.main._cache_is_writable", lambda projects: False)
    return calls


@pytest.fixture
def run_app_restored():
    """Undo the cached instruction stubs a warm ``otto run`` attaches to the shared ``run_app``."""
    from otto.cli.run import run_app

    before = list(run_app.registered_groups)
    yield
    run_app.registered_groups[:] = before


def _names(projects: "list[Any]", monkeypatch) -> "dict[str, Any]":
    """Return the ``names`` payload a cache rebuild over *projects* writes."""
    from otto.cli.main import write_completion_cache

    stored: "list[dict[str, Any]]" = []
    monkeypatch.setattr(
        "otto.config.completion_cache.write_sections",
        lambda projects, payloads, **k: stored.append(payloads),
    )
    write_completion_cache(projects)
    return stored[-1]["names"]


def _forget_live_entries(*, verbs: "tuple[str, ...]" = ()) -> None:
    """Drop every project-owned entry from the live registries, as a warm path never has them."""
    from otto.instruction_catalog import PROJECT_ACTIONS, STANDALONE_INSTRUCTIONS

    for project in PROJECTS:
        CLI_COMMANDS.unregister(name=f"{project}-verb")
        STANDALONE_INSTRUCTIONS.unregister(name=f"{project}-tool")
        PROJECT_ACTIONS.unregister(name=project)
    for name in verbs:
        CLI_COMMANDS.unregister(name=name)


def _no_bootstrap(monkeypatch) -> "list[bool]":
    """Make bootstrap fail the test if anything calls it; return the record of calls."""
    calls: "list[bool]" = []

    def refuse(*_: Any, **__: Any) -> Any:
        calls.append(True)
        raise AssertionError("the warm path bootstrapped")

    monkeypatch.setattr("otto.bootstrap.bootstrap", refuse)
    return calls


def _install_warm(monkeypatch, names: "dict[str, Any]") -> None:
    """Make ``entry()``'s cache read serve *names*, as a warm cache does."""
    from otto.cli.main import CachedNames

    monkeypatch.setattr(
        "otto.cli.main._cached_names_payload", lambda projects: CachedNames(names, None)
    )
    monkeypatch.setattr(
        "otto.config.project.discover", lambda *a, **k: SimpleNamespace(projects=[])
    )


# --- otto run --help ------------------------------------------------------------------


def test_run_help_hides_a_dropped_projects_entries(ran, otto_cli):
    shown = otto_cli(["-l", "beta1", "run", "--help"])
    assert shown.code == 0, shown
    for name in ("b-flash", "b-tool", *SEVEN):
        assert _listed(shown.stdout, name), (name, shown.stdout)
    for name in ("a-flash", "a-tool"):
        assert not _listed(shown.stdout, name), (name, shown.stdout)


def test_required_owner_entries_follow_dispatch(ran, otto_cli):
    """``a`` requires ``lib``: under ``-l alpha1`` ``lib``'s own entries run; its walk does not."""
    shown = otto_cli(["-l", "alpha1", "run", "--help"])
    assert shown.code == 0, shown
    assert _listed(shown.stdout, "a-flash")
    assert _listed(shown.stdout, "lib-tool")
    assert not _listed(shown.stdout, "lib-flash")
    assert not _listed(shown.stdout, "b-tool")

    root = otto_cli(["-l", "alpha1", "--help"])
    assert root.code == 0, root
    assert _listed(root.stdout, "a-verb")
    assert _listed(root.stdout, "lib-verb")
    assert not _listed(root.stdout, "b-verb")


def test_run_help_reads_no_lab_source(ran, otto_cli, recording_repository):
    shown = otto_cli(["-l", "beta1", "run", "--help"])
    assert shown.code == 0, shown
    assert not _listed(shown.stdout, "a-tool")
    assert recording_repository.reads == []


# --- root help ---------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [["-l", "beta1", "--help"], ["--help", "-l", "beta1"]])
def test_root_help_hides_with_l(argv, ran, otto_cli):
    shown = otto_cli(argv)
    assert shown.code == 0, shown
    assert _listed(shown.stdout, "b-verb")
    assert not _listed(shown.stdout, "a-verb")
    assert not _listed(shown.stdout, "lib-verb")


@pytest.mark.parametrize(("argv", "code"), [(["--help"], 0), ([], 2)], ids=["help", "bare"])
def test_root_help_hides_with_otto_lab_from_the_cache(
    argv, code, ran, scope_world, otto_cli, monkeypatch
):
    """``OTTO_LAB`` root help is served from the cache, the plugin absent, nothing bootstrapped."""
    names = _names(scope_world.projects, monkeypatch)
    assert {"a-verb", "b-verb", "lib-verb"} <= {row["name"] for row in names["commands"]}
    _forget_live_entries()
    _install_warm(monkeypatch, names)
    loads = _no_bootstrap(monkeypatch)

    shown = otto_cli(argv, OTTO_LAB="beta1")
    assert shown.code == code, shown
    assert _listed(shown.stdout, "b-verb"), shown.stdout
    assert not _listed(shown.stdout, "a-verb")
    assert not _listed(shown.stdout, "lib-verb")
    assert loads == []

    unfiltered = otto_cli(argv)
    assert unfiltered.code == code, unfiltered
    assert all(_listed(unfiltered.stdout, f"{p}-verb") for p in PROJECTS), unfiltered.stdout
    assert loads == []


def test_root_help_keeps_todays_behaviour_for_other_params(ran, otto_cli):
    plain = otto_cli(["--help"])
    assert plain.code == 0, plain
    assert "Usage" in plain.stdout

    # The help prints before any other root option is processed.
    for argv, env in (
        (["--help", "--log-level", "x"], {}),
        (["--help"], {"OTTO_LOG_LEVEL": "bogus"}),
    ):
        run = otto_cli(argv, **env)
        assert (run.code, run.stdout) == (0, plain.stdout), (argv, run)

    # The eager options keep their order: the first one typed answers.
    assert otto_cli(["--help", "--list-labs"]).stdout == plain.stdout
    listed = otto_cli(["--list-labs"])
    assert otto_cli(["--list-labs", "--help"]) == listed

    # Bare otto: Rich prints the help to stdout and exits 2; asked for, help exits 0.
    bare = otto_cli([])
    assert bare.code == 2, bare
    assert "Usage" in bare.stdout

    # Every spelling the root grammar accepts reads the same selection as its `=` twin.
    for spaced, joined in (
        (
            ["--log-level", "INFO", "-l", "beta1", "--help"],
            ["--log-level=INFO", "--lab=beta1", "--help"],
        ),
        (
            ["--help", "--holder", "alice", "-E", "a"],
            ["--help", "--holder=alice", "--exclude-projects=a"],
        ),
        (["--help", "-x/tmp/Ia", "-l", "beta1"], ["--help", "--xdir=/tmp/Ia", "--lab=beta1"]),
    ):
        first, second = otto_cli(spaced), otto_cli(joined)
        assert first.code == second.code == 0, (first, second)
        assert first.stdout == second.stdout
        assert not _listed(first.stdout, "a-verb"), (spaced, first.stdout)
        assert _listed(first.stdout, "b-verb"), (spaced, first.stdout)

    # A malformed lab selection selects nothing: the help is printed, unfiltered.
    malformed = otto_cli(["--help"], OTTO_LAB="beta1+")
    assert malformed.code == 0, malformed
    assert all(_listed(malformed.stdout, f"{p}-verb") for p in PROJECTS), malformed.stdout


def test_root_help_never_prints_under_completion(ran, otto_cli):
    """``otto --help run <TAB>`` completes ``run``'s menu; it prints no help screen."""
    tab = otto_cli([], **bash_tab("otto --help run "))
    assert tab.code == 0, tab
    assert "Usage" not in tab.stdout
    assert "Usage" not in tab.stderr


# --- a hidden name still resolves -------------------------------------------------------


def test_hidden_name_still_dispatches_and_refuses(ran, otto_cli):
    for argv, owner in (
        (["-l", "beta1", "run", "a-tool"], "a"),
        (["-l", "beta1", "run", "a-flash"], "a"),
        (["-l", "beta1", "a-verb"], "a"),
    ):
        run = otto_cli(argv)
        assert run.code == 1, (argv, run)
        assert f"-I {owner}" in run.text, (argv, run.text)
        assert "No such command" not in run.text
    assert ran == []


def test_hidden_name_help_still_prints(ran, otto_cli):
    """P6: ``otto -l beta1 run <hidden> --help`` prints the hidden entry's own help."""
    for name in ("a-flash", "a-tool"):
        shown = otto_cli(["-l", "beta1", "run", name, "--help"])
        assert shown.code == 0, (name, shown)
        assert "Usage" in shown.stdout
        assert name in shown.stdout


def test_group_help_validates_switches(ran, otto_cli):
    """P12: an unknown ``-I``/``-E`` name exits 2 on group and root help; a TAB never exits."""
    for argv in (
        ["-I", "acm", "run", "--help"],
        ["-E", "acm", "run"],
        ["-I", "acm", "--help"],
    ):
        run = otto_cli(argv)
        assert run.code == 2, (argv, run)
        assert (run.stdout + run.stderr).splitlines() == ["no project 'acm'"], (argv, run)
    assert "a-flash" in complete("otto -I acm run ", ENV)
    assert "a-verb" in complete("otto -I acm ", ENV)
    assert "b-flash" in complete("otto -E acm -l beta1 run ", ENV)


def test_run_typo_suggestion_from_offered(ran, otto_cli):
    """P7: ``otto run <typo>`` suggests from the offered list, in Typer's own words."""
    run = otto_cli(["-l", "beta1", "run", "b-flsh"])
    assert run.code == 2, run
    assert "No such command 'b-flsh'. Did you mean 'b-flash'?" in run.text, run.text

    hidden = otto_cli(["-l", "beta1", "run", "a-flsh"])
    assert hidden.code == 2, hidden
    assert "No such command 'a-flsh'" in hidden.text
    assert "'a-flash'" not in hidden.text, hidden.text

    shown = otto_cli(["-l", "alpha1", "run", "a-flsh"])
    assert "Did you mean 'a-flash'" in shown.text, shown.text


# --- warm and live TABs agree -------------------------------------------------------------


@pytest.mark.parametrize("lab", ["beta1", "alpha1"])
def test_warm_tab_equals_live_tab(lab, ran, scope_world, monkeypatch, run_app_restored):
    lines = (f"otto -l {lab} ", f"otto -l {lab} run ", f"otto -E b -l {lab} run ")
    live = {line: complete(line, ENV) for line in lines}
    assert ("b-tool" in live[f"otto -l {lab} run "]) == (lab == "beta1")
    assert ("a-verb" in live[f"otto -l {lab} "]) == (lab == "alpha1")

    names = _names(scope_world.projects, monkeypatch)
    _forget_live_entries()
    loads = _no_bootstrap(monkeypatch)
    set_completion_names(names)
    warm = {line: complete(line, ENV) for line in lines}
    assert warm == live
    assert loads == []


# --- opt-outs -----------------------------------------------------------------------------


def _reporter(ctx: typer.Context, incomplete: str) -> "list[str]":
    """An argument completer that says what an owned payload's completer would be told."""
    from otto.cli.invoke import offered_scope, scoping_applies

    return ["filtered" if scoping_applies(ctx) and offered_scope(ctx).kept is not None else "all"]


wide = typer.Typer(name="wide", help="Unscoped (test plugin).")


@wide.command("x")
def _x(target: str = typer.Argument("", autocompletion=_reporter)) -> None:
    """One leaf."""


@wide.command("y")
def _y() -> None:
    """Another, so the group stays a group."""


narrow = typer.Typer(name="narrow", help="Scoped, with one unscoped leaf (test plugin).")


@narrow.command("free")
def _free(target: str = typer.Argument("", autocompletion=_reporter)) -> None:
    """Opts out by its own marker."""


@narrow.command("tight")
def _tight(target: str = typer.Argument("", autocompletion=_reporter)) -> None:
    """Scoped."""


@pytest.fixture
def unscoped(ran, monkeypatch):
    """``a`` registers ``wide`` (``scoped=False``) and ``narrow`` (one unscoped leaf)."""
    from otto.cli.invoke import SCOPED_ATTR

    monkeypatch.setattr(_free, SCOPED_ATTR, False, raising=False)
    with registering_project("a"):
        register_cli_command("wide", wide, lab_free=True, scoped=False)
        register_cli_command("narrow", narrow, lab_free=True)


def _scoping_at(line: "list[str]") -> bool:
    """Resolve the contexts a TAB on *line* descends into; ask ``scoping_applies`` of the last."""
    from otto.cli.invoke import scoping_applies
    from otto.cli.main import app
    from tests._fixtures.typer_internals import resolve_completion_context

    ctx = resolve_completion_context(typer.main.get_command(app), {}, "otto", line)
    return scoping_applies(ctx)


def test_unscoped_plugin_verb_and_leaf_warm_and_live(
    unscoped, scope_world, monkeypatch, run_app_restored
):
    """An owned payload completes unfiltered under an unscoped verb or leaf, live and warm."""
    switches = ["-E", "a,b,lib"]
    assert complete("otto -E a,b,lib wide x ", ENV) == ["all"]
    assert complete("otto -E a,b,lib narrow free ", ENV) == ["all"]
    assert complete("otto -E a,b,lib narrow tight ", ENV) == ["filtered"]
    # Ownership is not scoping: the unscoped verb of a project switched off is still hidden.
    assert "wide" not in complete("otto -E a ", ENV)

    paths = (("wide", "x"), ("narrow", "free"), ("narrow", "tight"))
    live = {path: _scoping_at([*switches, *path]) for path in paths}
    assert live == {("wide", "x"): False, ("narrow", "free"): False, ("narrow", "tight"): True}

    names = _names(scope_world.projects, monkeypatch)
    _forget_live_entries(verbs=("wide", "narrow"))
    set_completion_names(names)
    warm = {path: _scoping_at([*switches, *path]) for path in paths}
    assert warm == live
    assert "wide" not in complete("otto -E a ", ENV)


# --- the flags' answer and the menus' share one spelling ---------------------------------


def test_kept_projects_and_covering_agree_on_spelling(scope_world, monkeypatch, otto_cli):
    """``My_Proj`` registers; ``kept_projects`` holds ``my-proj``; ``covering`` meets it."""
    from otto.params import Registration, covering
    from tests._fixtures.bootstrap_seam import fake_bootstrap_result, install_composed
    from tests._fixtures.fake_project import fake_project
    from tests._fixtures.scope_worlds import _scope

    registration = Registration(key="k", entries=("flash",), project="My_Proj")
    assert covering(("flash",), kept=frozenset({"my-proj"}), among=[registration]) == [registration]
    assert covering(("flash",), kept=frozenset({"b"}), among=[registration]) == []

    import otto

    @otto.options
    class MyFlags:
        my_level: int = 0

    mine = fake_project("My_Proj", root=Path("/projects/my"), project_scope=_scope("beta.*"))
    install_composed(monkeypatch, fake_bootstrap_result([*scope_world.projects, mine]))
    scope_world.register(MyFlags, ["flash"], project="My_Proj")
    assert "--my-level" in otto_cli(["-l", "beta1", "flash", "erase", "--help"]).stdout
    assert "--my-level" not in otto_cli(["-l", "alpha1", "flash", "erase", "--help"]).stdout
    assert (
        "--my-level"
        in otto_cli(["-l", "alpha1", "-I", "my-proj", "flash", "erase", "--help"]).stdout
    )


def test_a_registration_no_discovered_project_owns_follows_whether_anything_is_dropped(
    scope_world, otto_cli
):
    """``ghost`` registers flags but discovery never found it: it takes part in nothing.

    The answer is ``kept_projects``': with nothing dropped (no ``-l``, ``OTTO_LAB``
    or ``-E``, so ``kept`` is ``None``) every registration applies, ``ghost``'s
    too; once something can be dropped, ``kept`` names the projects that take
    part, and ``ghost`` is not among them. Only a hand-built registration gets here.
    """
    import otto

    @otto.options
    class GhostFlags:
        ghost_level: int = 0

    scope_world.register(GhostFlags, ["flash"], project="ghost")
    assert "--ghost-level" in otto_cli(["flash", "erase", "--help"]).stdout
    assert "--ghost-level" not in otto_cli(["-l", "alpha1", "flash", "erase", "--help"]).stdout
    assert "--ghost-level" not in otto_cli(["-E", "b", "flash", "erase", "--help"]).stdout


def test_entry_judgement_is_unaffected_by_the_selection(ran, scope_world, otto_cli):
    """An options class for ``run a-tool`` names a command whatever ``-l``/``-I``/``-E`` hide.

    The group's resolution judges the entries beneath it over a context that lists
    every child (``otto.cli.registry``), so a hidden instruction still accepts.
    """
    import otto

    @otto.options
    class ToolFlags:
        tool_level: int = 0

    scope_world.register(ToolFlags, ["run a-tool"], project="a")
    for argv in (["-l", "beta1", "run", "b-tool"], ["-l", "beta1", "-E", "a", "run", "b-tool"]):
        run = otto_cli(argv)
        assert run.code == 0, (argv, run)
        assert "has no command" not in run.text, run.text
        assert "does not accept" not in run.text, run.text
    assert "--tool-level" in otto_cli(["-l", "alpha1", "run", "a-tool", "--help"]).stdout


def test_the_entry_judging_context_lists_every_child_inside_a_selecting_invocation(ran):
    """The context that judges entries is marked whole-universe, so no selection narrows it.

    Built today with no parent, its root is never otto's; the marker keeps it
    unfiltered even were it built inside an invocation that selects ``-l beta1``.
    """
    from otto.cli.invoke import offered_scope
    from otto.cli.main import app
    from otto.cli.registry import _whole_universe_context
    from otto.pre_lab_scope import OfferScope

    root_group: Any = typer.main.get_command(app)
    root = root_group.make_context("otto", ["-l", "beta1", "run"], resilient_parsing=True)
    run_group = root_group.get_command(root, "run")
    menu = run_group.make_context("run", [], parent=root, resilient_parsing=True)
    assert "a-tool" not in run_group.list_commands(menu)  # the invocation hides it

    judging = _whole_universe_context(run_group)
    judging.parent = root  # as if built inside the selecting invocation's chain
    assert judging.find_root() is root
    assert offered_scope(judging) == OfferScope(None, None)
    assert "a-tool" in run_group.list_commands(judging)


# --- the writer and the menus ask one owner reader ----------------------------------------


def test_the_cache_writer_and_the_live_menus_read_one_owner_answer(ran, scope_world):
    """The cache's node owners and the live menus' come from one reader per entry kind.

    The writer's seam (``CliCollectors.node_admission``) and each menu's live
    reader (``entry_admission`` with no cached stub) are driven with the same
    names: a project instruction, a standalone one, a required project's, otto's
    own, a plugin verb, otto's own verb and names nothing registered.
    """
    from otto.cli.invoke import entry_admission, registered_root_admission
    from otto.cli.main import _completion_collectors
    from otto.cli.run import instruction_entry_admission

    cli = _completion_collectors(scope_world.projects)
    for name in ("a-flash", "a-tool", "lib-tool", "install", "ghost"):
        assert cli.node_admission(("run", name)) == instruction_entry_admission(name, None), name
    for name in ("a-verb", "lib-verb", "flash", "run", "ghost"):
        live = entry_admission(name, None, live=registered_root_admission)
        assert cli.node_admission((name,)) == live, name
    assert cli.node_admission(("run", "a-flash")) == ("walk", ["a"])
    assert cli.node_admission(("run", "lib-tool")) == ("owner", ["lib"])
    assert cli.node_admission(("a-verb",)) == ("owner", ["a"])
    assert cli.node_admission(("run", "install")) == ("walk", [None])
    assert cli.node_admission(("run", "ghost")) is None
