"""A project that does not take part in an invocation offers none of its registered flags.

:func:`~otto.cli.invoke.offered_scope` is the one answer to which projects take
part in what an invocation offers: the invocation's ``-l`` names and ``-I``/``-E``
switches (``otto.config.scope.offer_scope_of`` over every project's scope record),
never a loaded lab, asked once per invocation. A command's flags follow its
``kept`` (:func:`~otto.cli.invoke.kept_projects`):
:func:`~otto.cli.invoke.offered_options` passes it to ``otto.params.covering``
and keeps a body class only when its project is kept, so a project out of scope
has nothing imported and nothing offered: on a plugin's command, and on
``otto run`` and ``otto test`` alike. The world is
``tests/_fixtures/scope_worlds.py``'s.
"""

import dataclasses
import inspect
import sys
from typing import Annotated, Any

import pydantic
import pytest
import typer
from typer.testing import CliRunner

import otto
from otto.cli import invoke
from otto.cli.invoke import OWN_OPTIONS_ATTR, OwnOptions
from otto.cli.main import app
from otto.cli.registry import CLI_COMMANDS, register_cli_command
from otto.params import OptionsOrigin
from otto.project import InstallOptions
from tests._fixtures import plugin_commands
from tests._fixtures.entry_runner import complete
from tests._fixtures.scope_worlds import B_FLAGS_MODULE, ENV, LibFlags

runner = CliRunner()


def _otto(argv: "list[str]", **env: "str | None") -> Any:
    return runner.invoke(app, argv, env={**ENV, **env}, prog_name="otto")


def _ok(argv: "list[str]", **env: "str | None") -> Any:
    result = _otto(argv, **env)
    assert result.exit_code == 0, (argv, result.output, result.exception)
    return result


def _no_such_option(argv: "list[str]") -> Any:
    result = _otto(argv)
    assert result.exit_code == 2, (argv, result.output, result.exception)
    assert "No such option" in result.output, result.output
    return result


def _calls(monkeypatch, name: str) -> "list[Any]":
    """Record each call of ``otto.cli.invoke.<name>``, which still answers."""
    calls: "list[Any]" = []
    function = getattr(invoke, name)

    def watched(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return function(*args, **kwargs)

    monkeypatch.setattr(invoke, name, watched)
    return calls


# --- out of scope: no flag ----------------------------------------------------------


def test_the_out_of_scope_projects_flag_is_no_such_option_and_absent_from_help(
    scope_world, otto_cli
):
    run = otto_cli(["-l", "alpha1", "flash", "erase", "--b-level", "1"])
    assert run.code == 2, run
    assert "No such option" in run.text
    assert "'b'" not in run.text
    assert "project" not in run.text
    assert "-I" not in run.text
    assert "--include-projects" not in run.text
    assert plugin_commands.RECEIVED == []

    shown = otto_cli(["-l", "alpha1", "flash", "erase", "--help"])
    assert shown.code == 0, shown
    assert "--a-level" in shown.stdout
    assert "--free" in shown.stdout
    assert "--b-level" not in shown.stdout
    assert "--lib-level" not in shown.stdout


@pytest.mark.parametrize(
    "argv",
    [["-l", "beta1"], ["-l", "alpha1", "-I", "b"], []],
    ids=["matching_lab", "inclusion", "no_lab"],
)
def test_a_matching_lab_an_inclusion_or_no_lab_brings_the_flag_back(argv, scope_world):
    seen = scope_world.reads(scope_world.b_flags)
    _ok([*argv, "flash", "erase", "--b-level", "1"])
    assert [r.command for r in plugin_commands.RECEIVED] == ["flash erase"]
    assert [read["BFlags"].b_level for read in seen] == [1]
    assert "--b-level" in _ok([*argv, "flash", "erase", "--help"]).output


def test_an_exclusion_wins_over_a_lab_whose_patterns_match(scope_world):
    _no_such_option(["-l", "alpha1", "-E", "a", "flash", "erase", "--a-level", "1"])
    _ok(["-l", "alpha1", "flash", "erase", "--a-level", "1"])
    assert [r.command for r in plugin_commands.RECEIVED] == ["flash erase"]


def test_a_name_in_both_switches_is_refused_before_the_flag_is_read(
    monkeypatch, scope_world, otto_cli
):
    asked = _calls(monkeypatch, "kept_projects")
    run = otto_cli(["-I", "b", "-E", "b", "flash", "erase", "--b-level", "1"])
    assert run.code == 2, run
    assert "appear in both --include-projects and --exclude-projects" in run.text
    assert "No such option" not in run.text
    assert asked == []
    assert plugin_commands.RECEIVED == []


def test_a_filtered_class_is_never_imported(scope_world):
    _ok(["-l", "alpha1", "flash", "erase"])
    _ok(["-l", "alpha1", "flash", "erase", "--help"])
    assert [r.command for r in plugin_commands.RECEIVED] == ["flash erase"]
    assert B_FLAGS_MODULE not in sys.modules

    _ok(["-l", "beta1", "flash", "erase"])
    assert B_FLAGS_MODULE in sys.modules  # the probe sees an import when one happens


# --- a failure of an out-of-scope project stays out ----------------------------------


def test_an_import_error_in_scope_stops_the_command_and_out_of_scope_does_not(
    scope_world, otto_cli
):
    scope_world.register("scope_world_nowhere:Missing", ["flash"], project="b")
    assert otto_cli(["-l", "alpha1", "flash", "erase"]).code == 0
    assert [r.command for r in plugin_commands.RECEIVED] == ["flash erase"]

    run = otto_cli(["-l", "beta1", "flash", "erase"])
    assert run.code == 1, run
    assert run.text.startswith("error: "), run.text
    assert run.text.count("error:") == 1, run.text
    assert "scope_world_nowhere:Missing" in run.text
    assert "Traceback" not in run.text
    assert [r.command for r in plugin_commands.RECEIVED] == ["flash erase"]


@otto.options
class ALevel:
    level: Annotated[int, typer.Option(help="a's shared level.")] = 0


@otto.options
class BLevel:
    level: Annotated[int, typer.Option(help="b's shared level.")] = 0


def test_two_projects_that_collide_stop_the_command_only_when_both_take_part(scope_world, otto_cli):
    scope_world.register(ALevel, ["flash"], project="a")
    scope_world.register(BLevel, ["flash"], project="b")

    run = otto_cli(["flash", "erase"])
    assert run.code == 1, run
    assert run.text.startswith("error: "), run.text
    assert "project 'a'" in run.text
    assert "project 'b'" in run.text
    assert plugin_commands.RECEIVED == []

    assert otto_cli(["-E", "b", "flash", "erase"]).code == 0
    assert [r.command for r in plugin_commands.RECEIVED] == ["flash erase"]

    from otto.bootstrap import bootstrap

    assert [p.name for p in bootstrap().projects] == ["a", "b", "lib"]
    for switches in ([], ["-E", "b"]):
        for argv in (["--help"], ["run", "--list-instructions"], ["link", "--help"]):
            ran = otto_cli([*switches, *argv])
            assert ran.code == 0, (switches, argv, ran)
        ran = otto_cli([*switches, "schema", "--help"])
        assert ran.code == 0, (switches, ran)


def test_a_hook_reads_the_out_of_scope_class_as_defaults_even_with_its_envvar_set(scope_world):
    seen = scope_world.reads(scope_world.b_flags)
    _ok(["-l", "alpha1", "flash", "erase"], B_LEVEL="7")
    assert [read["BFlags"].b_level for read in seen] == [0]

    _ok(["-l", "beta1", "flash", "erase"], B_LEVEL="7")
    assert [read["BFlags"].b_level for read in seen] == [0, 7]


# --- a library project ------------------------------------------------------------------


@pytest.mark.parametrize("argv", [["-E", "lib"], ["-l", "alpha1"]], ids=["excluded", "lab"])
def test_a_required_library_project_is_judged_like_any_other(argv, scope_world, otto_cli):
    _no_such_option([*argv, "flash", "erase", "--lib-level", "1"])
    seen = scope_world.reads(LibFlags)
    _ok([*argv, "flash", "erase", "--a-level", "1"], LIB_LEVEL="4")
    assert [read["LibFlags"].lib_level for read in seen] == [0]

    scope_world.fail_to_load(scope_world.lib)
    run = otto_cli([*argv, "flash", "erase"])
    assert run.code == 1, run
    assert "project 'lib' failed to load and is inactive for this run" in run.text
    assert "active project 'a' requires it" in run.text


# --- the selection is validated early, and never by a TAB ----------------------------


def test_an_unknown_include_name_is_reported_before_the_flag_and_by_help(scope_world, otto_cli):
    for argv in (
        ["-I", "acm", "flash", "erase", "--a-level", "1"],
        ["-I", "acm", "flash", "erase", "--help"],
    ):
        run = otto_cli(argv)
        assert run.code == 2, (argv, run)
        # Today's usage error, word for word, and nothing else: no help, no option error.
        assert (run.stdout + run.stderr).splitlines() == ["no project 'acm'"], run
    assert plugin_commands.RECEIVED == []


def test_a_completion_parse_validates_nothing_and_never_raises(monkeypatch, scope_world):
    validated = _calls(monkeypatch, "validate_project_switches")
    words = complete("otto -I acm flash erase --", ENV)
    # ``-I`` alone drops nothing: every project's flag is still offered.
    assert {"--a-level", "--b-level", "--lib-level", "--free"} <= set(words)
    assert validated == []


# --- a TAB offers the flags of the projects that take part ---------------------------


PROJECT_FLAGS = {"--a-level", "--b-level", "--lib-level"}
"""The flash flags the world's projects register; ``--free`` is no project's."""


@pytest.mark.parametrize(
    ("selection", "offered"),
    [
        ([], PROJECT_FLAGS),
        (["-l", "alpha1"], {"--a-level"}),
        (["-l", "beta1"], {"--b-level"}),
        (["-I", "b"], PROJECT_FLAGS),
        (["-E", "a"], {"--b-level", "--lib-level"}),
    ],
    ids=["no_selection", "lab_alpha", "lab_beta", "inclusion", "exclusion"],
)
def test_the_completion_offers_the_kept_projects_flags(selection, offered, scope_world):
    words = set(complete(" ".join(["otto", *selection, "flash", "erase", "--"]), ENV))
    assert "--free" in words  # no project owns it: every selection offers it
    assert PROJECT_FLAGS & words == offered, (selection, words)


@pytest.mark.parametrize("argv", [["-E", "lib"], ["-l", "alpha1"]], ids=["excluded", "lab"])
def test_a_required_library_out_of_scope_offers_no_flag_under_tab(argv, scope_world):
    scope_world.register(LibRun, ["run"], project="lib")
    scope_world.override_install(LibInstall, project="lib")
    everything = set(complete("otto run install --", ENV))
    assert {"--lib-run", "--lib-variant"} <= everything  # what the selection takes away

    flash = set(complete(" ".join(["otto", *argv, "flash", "erase", "--"]), ENV))
    assert "--lib-level" not in flash
    assert "--a-level" in flash
    install = set(complete(" ".join(["otto", *argv, "run", "install", "--"]), ENV))
    assert "--lib-run" not in install
    assert "--lib-variant" not in install
    assert "--ensure" in install  # otto's own body class is always offered


def test_a_recorded_use_whose_project_is_not_a_name_gives_a_warm_tab_no_candidate():
    """A malformed cache costs the TAB its recorded candidates, never a traceback."""
    uses = [{"key": "k:K", "entries": ["flash"], "project": 7}]
    with pytest.raises(TypeError, match="project 7"):
        invoke.recorded_registrations(uses)
    recorded = {"rows": {"k:K": []}, "uses": uses}
    path = ["flash", "erase"]
    assert invoke._cached_candidates(path, recorded, None, covered=True, kept={"a"}) == []


@pytest.mark.parametrize(
    "selection", [[], ["-I", "b"], ["-E", "b"]], ids=["no_selection", "inclusion", "exclusion"]
)
def test_two_kept_classes_that_share_a_spelling_offer_it_once(selection, scope_world, otto_cli):
    """``a`` and ``b`` both spell ``--level``: the live command stops, a TAB offers it once.

    With ``b`` excluded nothing collides, and the TAB still offers ``--level`` once.
    """
    scope_world.register(ALevel, ["flash"], project="a")
    scope_world.register(BLevel, ["flash"], project="b")
    live = otto_cli([*selection, "flash", "erase"])
    assert live.code == (0 if "-E" in selection else 1), live
    words = complete(" ".join(["otto", *selection, "flash", "erase", "--"]), ENV)
    assert words.count("--level") == 1, words


def test_the_flags_follow_the_lab_names_not_the_loaded_lab(
    monkeypatch, scope_world, recording_repository
):
    reads_at_offer: "list[list[str]]" = []
    offer = invoke.offered_options

    def watched(ctx: Any, spec: Any) -> Any:
        reads_at_offer.append(list(recording_repository.reads))
        return offer(ctx, spec)

    monkeypatch.setattr(invoke, "offered_options", watched)

    assert "--b-level" not in _ok(["-l", "alpha1", "flash", "erase", "--help"]).output
    assert reads_at_offer
    assert recording_repository.reads == []

    # ``flash`` uses the lab from here on, so its preamble reads the lab source.
    CLI_COMMANDS.unregister(name="flash")
    register_cli_command("flash", plugin_commands.flash_app, lab_free=False, accepts_options=True)
    reads_at_offer.clear()
    refused = _otto(["-l", "alpha1", "flash", "erase", "--b-level", "1"])
    assert refused.exit_code == 2, refused.output
    assert "No such option" in refused.output
    # The failed parse alone asks whether the lab exists (§6 item 22): one load, after
    # every offer, and the lab is declared, so the parser's error stands.
    assert recording_repository.reads == ["build", "load_lab alpha1"]
    assert all(reads == [] for reads in reads_at_offer), reads_at_offer
    recording_repository.reads.clear()

    reads_at_offer.clear()
    parsed = _otto(["-l", "alpha1", "flash", "erase", "--a-level", "1"])
    assert "No such option" not in parsed.output, parsed.output
    # The declared lab loads, so the preamble goes on to prepare the options: that
    # last offer comes after the load, and every offer the parse made came before it.
    *parsing, preparing = reads_at_offer
    assert parsing
    assert all(reads == [] for reads in parsing), reads_at_offer
    assert preparing == ["build", "load_lab alpha1"]
    assert recording_repository.reads, "the preamble never read the lab source"


@pytest.mark.parametrize("how", ["registered_scoped", "registered_unscoped", "leaf_unscoped"])
def test_a_scoped_false_plugin_command_offers_the_same_flags(how, monkeypatch, scope_world):
    """``scoped`` is about the run's scope preamble, never about which flags a command offers.

    A command registered ``scoped=False`` and a leaf marked ``__cli_scoped__ = False``
    offer, refuse and complete exactly what a scoped one does under ``-l alpha1``.
    """
    if how == "registered_unscoped":
        CLI_COMMANDS.unregister(name="flash")
        register_cli_command(
            "flash", plugin_commands.flash_app, lab_free=True, accepts_options=True, scoped=False
        )
    elif how == "leaf_unscoped":
        monkeypatch.setattr(plugin_commands.erase, invoke.SCOPED_ATTR, False, raising=False)

    _no_such_option(["-l", "alpha1", "flash", "erase", "--b-level", "1"])
    _ok(["-l", "alpha1", "flash", "erase", "--a-level", "1"])
    assert [r.command for r in plugin_commands.RECEIVED] == ["flash erase"]

    shown = _ok(["-l", "alpha1", "flash", "erase", "--help"]).output
    assert "--a-level" in shown
    assert "--b-level" not in shown

    words = set(complete("otto -l alpha1 flash erase --", ENV))
    assert PROJECT_FLAGS & words == {"--a-level"}, words
    assert "--free" in words


# --- one process, three invocations (§6 item 19) ------------------------------------


@otto.options
class ASecret:
    a_token: Annotated[pydantic.SecretStr, typer.Option(help="a's token.")] = pydantic.SecretStr("")


def test_three_invocations_in_one_process_each_see_their_own_flags(scope_world):
    scope_world.register(ASecret, ["flash"], project="a")
    in_scope = ["-n", "flash", "erase", "--a-level", "3", "--a-token", "s3cret"]

    for excluded in (False, True, False):
        switches = ["-E", "a"] if excluded else []
        shown = _ok([*switches, "flash", "erase", "--help"]).output
        if excluded:
            _no_such_option([*switches, *in_scope])
            _no_such_option([*switches, "flash", "erase", "--a-level", "3"])
            planned = _ok([*switches, "-n", "flash", "erase"]).output
            assert "--a-level" not in shown
            assert "AFlags" not in planned
            assert "ASecret" not in planned
            assert "<hidden>" not in planned
        else:
            planned = _ok([*switches, *in_scope]).output
            assert "--a-level" in shown
            [would_run] = [line for line in planned.splitlines() if "would run:" in line]
            assert "--a-level 3" in would_run
            assert "--a-token <hidden>" in would_run
            assert "AFlags: a_level=3" in planned, planned
            assert "ASecret: a_token=<hidden>" in planned, planned
            assert "s3cret" not in planned
        ran = _ok([*switches, "flash", "erase"])
        assert ran.exit_code == 0
    assert [r.command for r in plugin_commands.RECEIVED] == ["flash erase"] * 3


# --- what a command says is its own ----------------------------------------------------


@otto.options
class BodyB:
    body_level: Annotated[int, typer.Option(help="b's body level.")] = 0


@otto.options
class BBoard:
    b_board: Annotated[int, typer.Option(help="b's board level.")] = 0


def _rig(own: OwnOptions) -> typer.Typer:
    """A ``rig go`` command carrying *own*, with a ``rig stop`` beside it."""
    rig = typer.Typer(name="rig")

    def go(ctx: typer.Context) -> None:
        plugin_commands.CONTEXTS.append(ctx)
        plugin_commands.RECEIVED.append(plugin_commands.Received("rig go", {}, 0))

    go.__signature__ = inspect.Signature(  # ty: ignore[unresolved-attribute] — Typer reads it
        [
            inspect.Parameter(
                "ctx", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=typer.Context
            )
        ]
    )
    setattr(go, OWN_OPTIONS_ATTR, own)
    rig.command("go")(go)

    @rig.command("stop")
    def stop() -> None:  # pragma: no cover — only listed
        """Stop."""

    return rig


@pytest.fixture
def rig(scope_world):
    """``rig_with(own, accepts_options=...)`` registers ``rig`` lab-free for the test."""

    def rig_with(own: OwnOptions, *, accepts_options: "bool | None" = None) -> None:
        register_cli_command("rig", _rig(own), lab_free=True, accepts_options=accepts_options)

    try:
        yield rig_with
    finally:
        CLI_COMMANDS.unregister(name="rig")


def test_a_body_whose_project_is_out_of_scope_has_no_flag_on_a_command_that_declares_bodies(rig):
    rig(OwnOptions(bodies=lambda: [OptionsOrigin(BodyB, "b")]))
    _no_such_option(["-l", "alpha1", "rig", "go", "--body-level", "1"])
    assert "--body-level" not in _ok(["-l", "alpha1", "rig", "go", "--help"]).output
    _ok(["-l", "beta1", "rig", "go", "--body-level", "1"])
    assert "--body-level" in _ok(["-l", "beta1", "rig", "go", "--help"]).output
    assert [r.command for r in plugin_commands.RECEIVED] == ["rig go"]


def test_a_leaf_that_says_what_is_its_own_follows_the_selection(monkeypatch, scope_world, rig):
    """No :class:`OwnOptions` keeps every project: its leaf asks :func:`kept_projects` too."""
    rig(OwnOptions(), accepts_options=True)
    scope_world.register(BBoard, ["rig"], project="b")
    asked = _calls(monkeypatch, "kept_projects")
    _no_such_option(["-l", "alpha1", "rig", "go", "--b-board", "1"])
    assert "--b-board" not in _ok(["-l", "alpha1", "rig", "go", "--help"]).output
    assert asked
    _ok(["-l", "beta1", "rig", "go", "--b-board", "1"])
    assert [r.command for r in plugin_commands.RECEIVED] == ["rig go"]
    assert "every_project" not in {f.name for f in dataclasses.fields(OwnOptions)}


# --- otto run and otto test follow the selection too (§6 items 13, 18, 19, 20) ---------


@otto.options
class BRunTest:
    b_run: Annotated[int, typer.Option(help="b's run and test level.")] = 0


@otto.options
class BInstall(InstallOptions):
    b_variant: Annotated[str, typer.Option(help="b's install variant.")] = "field"


@otto.options
class LibRun:
    lib_run: Annotated[int, typer.Option(envvar="LIB_RUN", help="lib's run level.")] = 0


@otto.options
class LibInstall(InstallOptions):
    lib_variant: Annotated[str, typer.Option(help="lib's install variant.")] = "field"


@otto.options
class ARun:
    a_run: Annotated[int, typer.Option(help="a's install level.")] = 0


@otto.options
class AVariant(InstallOptions):
    variant: Annotated[str, typer.Option(help="a's variant.")] = "a"


@otto.options
class BVariant(InstallOptions):
    variant: Annotated[str, typer.Option(help="b's variant.")] = "b"


@pytest.fixture
def run_world(scope_world):
    """The world, with ``b`` giving ``otto run`` and ``otto test`` flags of its own.

    ``b`` registers :class:`BRunTest` for ``run`` and ``test`` and overrides
    ``install`` with :class:`BInstall`; ``otto run show`` is a standalone
    instruction no project owns.
    """
    from otto.instructions import instruction

    scope_world.register(BRunTest, ["run", "test"], project="b")
    scope_world.override_install(BInstall, project="b")

    @instruction()
    async def show() -> None:  # pragma: no cover — only parsed
        """Show."""

    return scope_world


OUT_OF_SCOPE = [["-l", "alpha1"], ["-l", "beta1", "-E", "b"]]
"""Selections that leave ``b`` out: a lab its patterns do not match, and an exclusion."""

IN_SCOPE = [["-l", "alpha1", "-I", "b"], ["-l", "beta1"]]
"""Selections that bring ``b`` back: an inclusion, and a lab its patterns match."""


@pytest.mark.parametrize(
    "argv", [["run", "show"], ["run", "install"], ["test"]], ids=["standalone", "install", "test"]
)
def test_run_and_test_follow_the_selection(argv, run_world):
    """Each line ends in ``--help``: a flag that did not parse stops it with ``No such option``."""
    for selection in OUT_OF_SCOPE:
        _no_such_option([*selection, *argv, "--b-run", "1", "--help"])
        assert "--b-run" not in _ok([*selection, *argv, "--help"]).output, selection
    for selection in IN_SCOPE:
        _ok([*selection, *argv, "--b-run", "1", "--help"])
        assert "--b-run" in _ok([*selection, *argv, "--help"]).output, selection


def test_an_out_of_scope_projects_install_flag_is_not_on_otto_run_install(run_world):
    """§6 item 13, the body half: ``b``'s ``install`` body class follows ``b``."""
    for selection in OUT_OF_SCOPE:
        _no_such_option([*selection, "run", "install", "--b-variant", "x", "--help"])
        shown = _ok([*selection, "run", "install", "--help"]).output
        assert "--b-variant" not in shown, selection
        assert "--ensure" in shown, selection  # otto's own body class is always offered
    for selection in IN_SCOPE:
        _ok([*selection, "run", "install", "--b-variant", "x", "--help"])
        assert "--b-variant" in _ok([*selection, "run", "install", "--help"]).output


@pytest.mark.parametrize("argv", [["-E", "lib"], ["-l", "alpha1"]], ids=["excluded", "lab"])
def test_a_required_librarys_registered_flag_and_body_flag_leave_otto_run_install(
    argv, scope_world, otto_cli
):
    scope_world.register(LibRun, ["run"], project="lib")
    scope_world.override_install(LibInstall, project="lib")
    _no_such_option([*argv, "run", "install", "--lib-run", "1"])
    _no_such_option([*argv, "run", "install", "--lib-variant", "x"])
    shown = _ok([*argv, "run", "install", "--help"]).output
    assert "--lib-run" not in shown
    assert "--lib-variant" not in shown

    # ``otto run install`` uses the lab: a dispatch selects one, and ``lib`` stays out.
    line = argv if "-l" in argv else ["-l", "alpha1", *argv]
    scope_world.skip_install_bodies()
    seen = scope_world.install_reads(LibRun, LibInstall)
    ran = otto_cli([*line, "run", "install"], LIB_RUN="4")
    assert ran.code == 0, ran
    assert seen == [{"LibRun": LibRun(), "LibInstall": LibInstall()}]

    scope_world.fail_to_load(scope_world.lib)
    run = otto_cli([*line, "run", "install"])
    assert run.code == 1, run
    assert "project 'lib' failed to load and is inactive for this run" in run.text
    assert "active project 'a' requires it" in run.text


def test_two_clashing_install_classes_stop_nothing_when_one_project_is_out_of_scope(
    scope_world, otto_cli
):
    """§6 item 18 on ``otto run install``: only the projects that take part are compared."""
    scope_world.override_install(AVariant, project="a")
    scope_world.override_install(BVariant, project="b")

    for words in (["run", "install"], ["run", "install", "--help"]):
        stopped = otto_cli(words)
        assert stopped.code == 1, stopped
        assert stopped.text.startswith("error: "), stopped.text
        assert "project 'a'" in stopped.text
        assert "project 'b'" in stopped.text

    for selection, variant in ((["-E", "b"], "a's variant"), (["-l", "beta1"], "b's variant")):
        shown = otto_cli([*selection, "run", "install", "--help"])
        assert shown.code == 0, (selection, shown)
        assert shown.stdout.count("--variant") == 1, shown.stdout
        assert variant in shown.text, shown.text
    assert otto_cli(["-E", "b", "run", "--help"]).code == 0


def test_a_host_starved_projects_body_has_its_flags_offered_and_is_not_built(
    monkeypatch, run_world, otto_cli
):
    """``b`` takes part under ``beta1``, which gives it no host: its flag parses, nothing builds.

    A characterization of docs/cli/run/defaults.md's line: a project that takes
    part with no host in the loaded lab still offers its flags, and a value
    passed for it is accepted and unused. The real body walk runs, watched.
    ``lib`` also applies to ``beta1`` here and targets its host, so a host is in
    play and the run is not refused as an empty scope.
    """
    from otto.project import orchestrator
    from tests._fixtures.scope_worlds import _scope

    object.__setattr__(run_world.lib, "project_scope", _scope("gamma.*", "beta.*"))
    object.__setattr__(run_world.b, "project_scope", _scope("beta.*", hosts=()))
    run_world.install()

    real = orchestrator.project_instruction_body_options
    built: "list[list[str]]" = []

    def body_options(*args: Any, **kwargs: Any) -> "list[Any]":
        instances = real(*args, **kwargs)
        built.append([type(instance).__name__ for instance in instances])
        return instances

    monkeypatch.setattr(orchestrator, "project_instruction_body_options", body_options)
    runs = run_world.install_reads()

    assert "--b-variant" in _ok(["-l", "beta1", "run", "install", "--help"]).output
    ran = otto_cli(["-l", "beta1", "run", "install", "--b-variant", "x"])
    assert ran.code == 0, ran
    assert runs == [{}], "the run never reached its walk"
    assert built, "the body walk never ran"
    assert all("BInstall" not in names for names in built), built


def test_an_annotated_parameter_receives_defaults_when_its_class_is_out_of_scope(
    run_world, otto_cli
):
    """In, out, in: the instance has the value, then defaults, then the value again."""
    from otto.instructions import instruction

    seen: "list[int]" = []

    @instruction()
    async def peek(board: BRunTest) -> None:
        seen.append(board.b_run)

    for selection in (["-l", "beta1"], ["-l", "alpha1"], ["-l", "beta1"]):
        shown = _ok([*selection, "run", "peek", "--help"]).output
        assert "--board" not in shown, shown
        if selection == ["-l", "alpha1"]:
            _no_such_option([*selection, "run", "peek", "--b-run", "5"])
            ran = otto_cli([*selection, "run", "peek"])
        else:
            ran = otto_cli([*selection, "run", "peek", "--b-run", "5"])
        assert ran.code == 0, (selection, ran)
    assert seen == [5, 0, 5]


def test_an_unknown_include_name_is_reported_by_run_install_and_its_help(run_world, otto_cli):
    """§6 item 20 on ``otto run`` and ``otto test``: the name, before any flag is read."""
    for words in (
        ["run", "install", "--b-variant", "x"],
        ["run", "install", "--help"],
        ["run", "show", "--help"],
        ["test", "--b-run", "1"],
        ["test", "--help"],
    ):
        run = otto_cli(["-I", "acm", *words])
        assert run.code == 2, (words, run)
        assert (run.stdout + run.stderr).splitlines() == ["no project 'acm'"], (words, run)


def test_three_invocations_of_otto_run_install_each_see_their_own_flags(scope_world, otto_cli):
    """§6 item 19 on ``otto run``: in, out, in, in one process.

    ``lib`` also applies to ``alpha1`` here, so with ``a`` switched off a host
    is still in play and the run is not refused as an empty scope.
    """
    from tests._fixtures.scope_worlds import _scope

    object.__setattr__(scope_world.lib, "project_scope", _scope("gamma.*", "alpha.*"))
    scope_world.install()
    scope_world.register(ARun, ["run install"], project="a")
    scope_world.skip_install_bodies()
    seen = scope_world.install_reads(ARun)

    for excluded in (False, True, False):
        selection = ["-l", "alpha1", *(["-E", "a"] if excluded else [])]
        shown = _ok([*selection, "run", "install", "--help"]).output
        if excluded:
            assert "--a-run" not in shown
            _no_such_option([*selection, "run", "install", "--a-run", "3"])
            ran = otto_cli([*selection, "run", "install"])
        else:
            assert "--a-run" in shown
            ran = otto_cli([*selection, "run", "install", "--a-run", "3"])
        assert ran.code == 0, (selection, ran)
    assert [read["ARun"].a_run for read in seen] == [3, 0, 3]
