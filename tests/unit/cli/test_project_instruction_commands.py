"""Project-instruction commands: the derivation, the merge, the dispatch, the panel.

``otto run install`` and its five siblings are not hand-written wrappers.
:data:`~otto.instruction_catalog.INSTRUCTIONS` derives ONE command per name in
:data:`~otto.instruction_catalog.PROJECT_INSTRUCTIONS`, whose flags are the union of
every declared body's options class, and whose body forwards to
:func:`otto.project.orchestrator.run_project_instruction`. This file covers the
derivation (what ``INSTRUCTIONS`` holds), the merge (whose flags land on the
command, and what a cross-project field collision does), the dispatch (every flag
reaching the orchestrator as an options instance), ``status``' rendering and its
three exit codes, and the ``otto defaults`` panel.

Otto's seven are declared when ``otto.project.actions`` loads, which this module
imports, and the root conftest fills their table again after each test's
restore; the ``registered`` fixture only says a test relies on them.
The flag set is only known once every project's init has spoken, so a clash
between two bodies' options is found when ``otto run <name>`` builds that one
command, never at bootstrap: it stops that command and nothing else.

THE ORCHESTRATOR IS PATCHED AT ``orchestrator.<name>``, never at
``otto.project.<name>``: :data:`otto.project.orchestrator._ENTRIES` resolves the
seven public functions BY NAME on that module at call time, so the package's
re-exported objects are not what the dispatcher consults.

Real invocations use :class:`~tests._fixtures.dispatch.DispatchRunner` rather
than a bare ``CliRunner``: the published leaves are ``async def``, so they only
run under the leaf-invoke bridge the root dispatch installs. ``--help`` and
``--list-instructions`` exit during parse and use the plain runner.
"""

import io
import logging
import os
import re
import sys
from typing import Annotated

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from otto import options
from otto.cli.run import build_instruction_app, instruction, instruction_help, run_app
from otto.context import OttoContext
from otto.instruction_catalog import (
    FIRST_PARTY_INSTRUCTIONS,
    INSTRUCTIONS,
    STANDALONE_INSTRUCTIONS,
    InstructionEntry,
    ProjectInstructionError,
)
from otto.instructions import run_instruction
from otto.labs.loader import Lab
from otto.project import (
    Cleanliness,
    CleanlinessItem,
    CleanlinessKind,
    CleanlinessReport,
    CleanupOptions,
    GetLogsOptions,
    InstallOptions,
    InstallState,
    InstallToolsOptions,
    ProjectActions,
    ProjectScopeSummary,
    ProjectStatus,
    UninstallOptions,
    UninstallToolsOptions,
    orchestrator,
    register_project_actions,
)
from otto.registry import registering_project
from otto.result import Result
from otto.utils import Status
from tests._fixtures.bootstrap_seam import (
    fake_bootstrap_result,
    patch_bootstrap,
    seed_scope_verdicts,
)
from tests._fixtures.dispatch import DispatchRunner
from tests._fixtures.fake_project import fake_project
from tests._fixtures.project_scaffold import make_project

SEVEN = [
    "install",
    "uninstall",
    "cleanup",
    "get-logs",
    "install-tools",
    "uninstall-tools",
    "status",
]

ACTIONS_MODULE = "otto.project.actions"
"""The module every first-party entry is attributed to -- where the bodies live."""

runner = CliRunner()
dispatch = DispatchRunner()


async def _noop() -> None: ...


@pytest.fixture
def registered():
    """The seven, declared by ``otto.project.actions``: present whatever ran before."""
    assert set(SEVEN) <= set(INSTRUCTIONS.names())


def _render(renderable) -> str:
    """Render a Rich renderable to a plain string for assertion."""
    buf = io.StringIO()
    Console(file=buf, width=300, highlight=False).print(renderable)
    return buf.getvalue()


def _leaf(name: str):
    """The published command's callback for *name* -- what ``otto run <name>`` runs."""
    (command,) = build_instruction_app(INSTRUCTIONS.get(name)).registered_commands
    return command.callback


async def _run(name: str, **flags):
    """Await the published command's body for *name* with *flags*, and return its value.

    The CLI's own path minus click's parsing: the leaf takes the parsed flags
    as keywords and hands them to the orchestrator, so a flag the test omits
    defaults exactly where the real invocation's would -- in the options class
    the dispatcher builds, not in a signature this call had to restate.
    """
    return await _leaf(name)(**flags)


class _Recorder:
    """Async double for an orchestrator verb: records the ``OptionsSource`` it got.

    POSITIONAL, because that is the whole orchestrator signature now: every
    public verb takes ONE options instance (or an ``OptionsSource``), so a
    double that only accepted keywords would certify a dispatcher that still
    spelled the old flat flags.
    """

    def __init__(self, result=None):
        self.result = Result(status=Status.Success) if result is None else result
        self.calls: list = []

    async def __call__(self, *args, **kwargs):
        self.calls.append(
            kwargs["opts"]
            if set(kwargs) == {"opts"}
            else args[0]
            if args and not kwargs
            else kwargs
        )
        return self.result

    def built(self, opts_cls: type) -> list:
        """Every recorded source, built into *opts_cls* -- the instance the body sees."""
        return [source.build(opts_cls) for source in self.calls]


# ── Registration ─────────────────────────────────────────────────────────────


def test_the_seven_are_derived(registered):
    for name in SEVEN:
        assert name in INSTRUCTIONS, name
        entry = INSTRUCTIONS.get(name)
        assert entry.module == ACTIONS_MODULE
        # No owning project whoever declared a body: the dispatch gate refuses an
        # instruction whose OWNER is inactive, and a project instruction has a
        # body per project rather than one owner.
        assert INSTRUCTIONS.project(name=name) is None
    assert frozenset(SEVEN) == FIRST_PARTY_INSTRUCTIONS


def test_the_registered_set_is_exactly_the_declared_set(registered):
    """No drift between the frozenset the guard reads and what the tables derive.

    The guard refuses a project instruction by NAME, from
    ``FIRST_PARTY_INSTRUCTIONS`` — a name in that set with no instruction
    behind it forbids a project a name otto never took, and an instruction absent
    from it is one a project can still shadow.
    """
    registered_here = {
        name for name, entry in INSTRUCTIONS.items() if entry.module == ACTIONS_MODULE
    }
    assert registered_here == FIRST_PARTY_INSTRUCTIONS


def test_cleanup_help_says_it_cleans_the_whole_lab(registered):
    """`run cleanup --help` leads with its scope: the lab, not one project.

    Asserted on the registered help string; the rendered 80-column row may wrap.
    """
    (command,) = build_instruction_app(INSTRUCTIONS.get("cleanup")).registered_commands
    assert "whole lab" in command.help


# ── Collision policy ─────────────────────────────────────────────────────────


def test_project_defining_a_first_party_name_fails_loud_with_migration_message():
    # THE collision policy: fail loud, point at ProjectActions. Kills silent
    # shadowing (the CLI/fixture split-brain the design exists to prevent).
    with registering_project("acme"), pytest.raises(ValueError, match="project instruction"):

        @instruction()
        async def install() -> None: ...


def test_the_refusal_beats_the_registry_and_leaves_ottos_entry_intact(registered):
    """The table's guard names ProjectActions, and otto's own entry stays.

    The generic "already registered" error would say nothing about where the
    override belongs.
    """
    with registering_project("acme"), pytest.raises(ValueError, match="project instruction"):

        @instruction()
        async def cleanup() -> None: ...

    assert INSTRUCTIONS.get("cleanup").module == ACTIONS_MODULE


def test_project_instruction_with_novel_name_is_unaffected():
    with registering_project("acme"):

        @instruction()
        async def totally_custom() -> None: ...

    assert "totally-custom" in INSTRUCTIONS


# ── Bootstrap wiring ─────────────────────────────────────────────────────────


def test_bootstrap_declares_the_bodies_before_any_project_init_and_merges_no_options(
    tmp_path, monkeypatch, purge_tmp_imports
):
    """Bootstrap declares otto's BODIES first and merges no command's OPTIONS at all.

    ``otto.project.actions.declare`` runs before the project loop, so every
    project's actions class is checked against otto's own. The bodies' options
    are merged only when ``otto run <name>`` builds that command, so a clash
    stops that command and not every otto command at startup: bootstrap never
    calls ``otto.params.merge_option_params``.

    Observed as the CALLS, each read off its module when called, so a caller
    substituting either function is honoured: patching the module attribute is
    what this test does. The init module records its own run in a
    log the test owns, so the module must really run: ``purge_tmp_imports`` drops
    it from ``sys.modules`` after the test, or a second pass in one process
    (``--count=2 --repeat-scope=session``) would find it cached and never run it.
    """
    import types

    from otto import bootstrap as bs
    from otto.project import actions

    order_init = "import acme_order_log\nacme_order_log.seen.append('acme_init')\n"
    seen: list[str] = []
    real_declare = actions.declare

    def _declare_spy() -> None:
        seen.append("<declare>")
        real_declare()

    def _merge_spy(*_args: object, **_kwargs: object) -> list[object]:
        seen.append("<merge>")
        return []

    project = make_project(
        tmp_path / "acme",
        name="acme",
        extra='libs = ["lib"]\ninit = ["acme_order_init"]\n',
        files={"lib/acme_order_init.py": order_init},
    )
    monkeypatch.setitem(sys.modules, "acme_order_log", types.SimpleNamespace(seen=seen))
    monkeypatch.setenv("OTTOPATH", str(project))
    monkeypatch.setattr("otto.project.actions.declare", _declare_spy)
    monkeypatch.setattr("otto.params.merge_option_params", _merge_spy)
    bs._reset()
    try:
        result = bs.bootstrap()
    finally:
        bs._reset()

    assert result.errors == []
    assert seen == ["<declare>", "acme_init"]


def test_a_projects_collision_reaches_the_user_as_a_framed_error_not_a_crash(
    tmp_path, monkeypatch, registered
):
    """END TO END: the guard's ValueError is CONTAINED, and its advice survives.

    The two decorator tests above catch the raise at the decoration site, where
    ``pytest.raises`` sees the exception object directly. Nobody runs otto that
    way. On the real path the raise happens inside bootstrap's init-import
    loop, which frames ANY containable failure as a ``BootstrapError`` and
    keeps going — so what the user is actually told is bootstrap's framing of
    it, and a message that does not survive that framing is a message that does
    not exist.

    Kills a framing that drops the cause (``failed to load acme_init`` with no
    reason, which is the shape a caller reads when the project is skipped), and
    kills a containment seam that lets this one through and bricks the process
    over a project naming its instruction badly.
    """
    from otto import bootstrap as bs
    from otto.bootstrap import BootstrapError

    # A MODULE NAME OF ITS OWN: init modules are imported by bare name into the
    # one process-wide sys.modules, so reusing another test's name here would
    # hand this bootstrap that test's already-cached module and import nothing.
    project = make_project(
        tmp_path / "acme",
        name="acme",
        extra='libs = ["lib"]\ninit = ["acme_collision_init"]\n',
        files={
            "lib/acme_collision_init.py": (
                "from otto.cli.run import instruction\n\n\n"
                "@instruction()\n"
                "async def install() -> None: ...\n"
            )
        },
    )
    monkeypatch.setenv("OTTOPATH", str(project))
    bs._reset()
    try:
        result = bs.bootstrap()  # must NOT raise — that is half the claim
    finally:
        bs._reset()

    (err,) = result.errors
    assert isinstance(err, BootstrapError)
    assert isinstance(err.__cause__, ValueError)  # the guard's, framed — not re-typed
    assert "acme_collision_init" in str(err), "the framing still names the file that failed"
    # …and the guard's whole point survives it: WHERE to put the override.
    assert "ProjectActions" in str(err)
    assert "/cli/run/defaults.html#" in str(err)
    # otto keeps the name; the project did not shadow it on the way past.
    assert INSTRUCTIONS.get("install").module == ACTIONS_MODULE


# ── Dispatch: every flag reaches the orchestrator ────────────────────────────


def test_install_forwards_the_converge_flags(monkeypatch, registered):
    """``--ensure``/``--recover-partial`` are the orchestrator's, not the command's.

    The branch between a flat install and the converge lives in
    ``orchestrator.install`` so the ensure_* fixtures take the same one; a
    published command that re-decided it would be a second place to get it
    wrong. Asserted on the OPTIONS INSTANCE the source builds, which is what
    the body is handed.
    """
    rec = _Recorder()
    monkeypatch.setattr(orchestrator, "install", rec)

    first = dispatch.invoke(
        run_app,
        ["install", "--ensure", "--no-recover-partial"],
        async_leaves=True,
        accepts_options=True,
    )
    second = dispatch.invoke(run_app, ["install"], async_leaves=True, accepts_options=True)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert rec.built(InstallOptions) == [
        InstallOptions(ensure=True, recover_partial=False),
        InstallOptions(ensure=False, recover_partial=True),
    ]


def test_uninstall_forwards_both_log_flags(monkeypatch, registered):
    rec = _Recorder()
    monkeypatch.setattr(orchestrator, "uninstall", rec)

    result = dispatch.invoke(
        run_app,
        ["uninstall", "--no-product-logs", "--debug-logs"],
        async_leaves=True,
        accepts_options=True,
    )

    assert result.exit_code == 0, result.output
    assert rec.built(UninstallOptions) == [UninstallOptions(product_logs=False, debug_logs=True)]


def test_cleanup_forwards_all_four_flags(monkeypatch, registered):
    """Both log flags AND the two lab-infrastructure ones.

    Asserted as an exact mapping, defaults included: a flag the command accepts
    and drops is a `--no-remove-tunnels` that reaps the tunnels anyway, and it
    would pass any assertion that only checked the flags it bothered to pass.
    """
    rec = _Recorder()
    monkeypatch.setattr(orchestrator, "cleanup", rec)

    first = dispatch.invoke(
        run_app,
        ["cleanup", "--product-logs", "--no-debug-logs", "--no-remove-tunnels"],
        async_leaves=True,
        accepts_options=True,
    )
    second = dispatch.invoke(
        run_app, ["cleanup", "--no-reset-impairments"], async_leaves=True, accepts_options=True
    )

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert rec.built(CleanupOptions) == [
        CleanupOptions(
            product_logs=True,
            debug_logs=False,
            reset_impairments=True,
            remove_tunnels=False,
        ),
        CleanupOptions(
            product_logs=True,
            debug_logs=True,
            reset_impairments=False,
            remove_tunnels=True,
        ),
    ]


def test_get_logs_forwards_all_three_flags(monkeypatch, registered):
    rec = _Recorder()
    monkeypatch.setattr(orchestrator, "get_logs", rec)

    result = dispatch.invoke(
        run_app,
        ["get-logs", "--product-logs", "--no-debug-logs", "--require-product-logs"],
        async_leaves=True,
        accepts_options=True,
    )

    assert result.exit_code == 0, result.output
    assert rec.built(GetLogsOptions) == [
        GetLogsOptions(product_logs=True, debug_logs=False, require_product_logs=True)
    ]


def test_install_tools_forwards_dev_and_toolchain(monkeypatch, registered):
    rec = _Recorder()
    monkeypatch.setattr(orchestrator, "install_tools", rec)

    result = dispatch.invoke(
        run_app,
        ["install-tools", "--no-dev", "--toolchain"],
        async_leaves=True,
        accepts_options=True,
    )

    assert result.exit_code == 0, result.output
    assert rec.built(InstallToolsOptions) == [InstallToolsOptions(dev=False, toolchain=True)]


def test_uninstall_tools_forwards_dev_and_toolchain(monkeypatch, registered):
    rec = _Recorder()
    monkeypatch.setattr(orchestrator, "uninstall_tools", rec)

    result = dispatch.invoke(
        run_app,
        ["uninstall-tools", "--no-dev", "--toolchain"],
        async_leaves=True,
        accepts_options=True,
    )

    assert result.exit_code == 0, result.output
    assert rec.built(UninstallToolsOptions) == [UninstallToolsOptions(dev=False, toolchain=True)]


@pytest.mark.asyncio
async def test_the_orchestrators_result_is_returned_unchanged(monkeypatch, registered):
    """Including a ``Skipped`` one — the converge layer's no-op arm.

    ``Result.is_ok`` is true for Skipped, so the render seam exits 0; a
    dispatcher that repacked (or worse, tested ``is Status.Success``) would
    turn "already installed" into a failure.
    """
    skipped = Result(status=Status.Skipped, msg="already installed")
    monkeypatch.setattr(orchestrator, "install", _Recorder(skipped))

    returned = await _run("install", ensure=True)

    assert returned is skipped


def test_a_skipped_result_renders_as_success():
    """The exit-code half of the rule above, at the seam that decides it."""
    from otto.cli.invoke import render_leaf_value

    render_leaf_value(Result(status=Status.Skipped, msg="already installed"))  # must not raise


# ── status: the table and the three exit codes ───────────────────────────────


def _state_rows(out: str) -> dict[str, str]:
    """Parse the status table into ``{project: state}``, one entry per printed row.

    The table is ``project_name`` then the state, so the FIRST token names the
    project and the rest is its state ("partially installed" is two words).
    """
    rows = {}
    for line in out.splitlines():
        if not line.strip():
            continue
        name, _, state = line.strip().partition(" ")
        rows[name] = state.strip()
    return rows


@pytest.mark.parametrize(
    ("state", "code"),
    [(InstallState.INSTALLED, 0), (InstallState.UNINSTALLED, 1), (InstallState.PARTIAL, 2)],
)
@pytest.mark.asyncio
async def test_status_exit_code_is_the_answer(monkeypatch, registered, state, code):
    """Scripts branch on the code, so all three are distinct and pinned."""
    monkeypatch.setattr(
        orchestrator, "status", _Recorder(ProjectStatus(overall=state, projects={"acme": state}))
    )

    assert (await _run("status")).exit_code == code


@pytest.mark.parametrize(
    ("state", "code"), [(InstallState.UNINSTALLED, 1), (InstallState.PARTIAL, 2)]
)
def test_the_status_answer_reaches_the_process_exit_code(monkeypatch, registered, state, code):
    """The returned carrier is the WHOLE mechanism — nothing else sets the code.

    ``exit_code`` on the value proves the mapping; this proves the dispatch
    honors it, through the real command. A carrier the leaf bridge shrugged at
    (a bare int, a dataclass of otto's own) would pass the test above and still
    exit 0.
    """
    monkeypatch.setattr(
        orchestrator, "status", _Recorder(ProjectStatus(overall=state, projects={"acme": state}))
    )

    result = dispatch.invoke(run_app, ["status"], async_leaves=True, accepts_options=True)

    assert result.exit_code == code, result.output


@pytest.mark.asyncio
async def test_status_prints_every_projects_state(monkeypatch, registered, capsys):
    report = ProjectStatus(
        overall=InstallState.PARTIAL,
        projects={"acme": InstallState.INSTALLED, "widgets": InstallState.UNINSTALLED},
    )
    monkeypatch.setattr(orchestrator, "status", _Recorder(report))

    answer = await _run("status")

    # ROW-WISE, because "installed" is a SUBSTRING of "uninstalled": a renderer
    # that printed every project as uninstalled — or as installed — satisfies both
    # bare `in out` checks, and this table exists precisely to tell the two
    # apart per project. Pairing each name with its own cell is the only form that
    # can fail. Kills a row built from the wrong side of the mapping, a state
    # column read off the aggregate, and the substring accident itself.
    assert _state_rows(capsys.readouterr().out) == {
        "acme": "installed",
        "widgets": "uninstalled",
    }
    assert "partially installed" in answer.msg  # the lab-level aggregate the renderer prints


# ── status --full: the cleanliness axis ──────────────────────────────────────


def _report(*rows):
    """A cleanliness report of *rows*, in the order the orchestrator hands them over."""
    return CleanlinessReport(items=list(rows))


def _clean_row(kind, name, state, detail="", error=None):
    """One row; UNKNOWN rows must carry the error is_clean would have raised."""
    return CleanlinessItem(kind=kind, name=name, state=state, detail=detail, error=error)


def _wire_status(monkeypatch, overall, projects=None, report=None, scoping=None):
    """Point both orchestrator questions at doubles; return the cleanliness one."""
    monkeypatch.setattr(
        orchestrator,
        "status",
        _Recorder(ProjectStatus(overall=overall, projects=projects or {}, scoping=scoping or {})),
    )
    probe = _Recorder(_report() if report is None else report)
    monkeypatch.setattr(orchestrator, "cleanliness", probe)
    return probe


_SECTIONS = (
    "products, coverage data, dev tools, staged files & staging",
    "toolchain tools",
    "impairments",
    "tunnels",
)


def _row_line(out: str, name: str) -> str:
    """The one line of the CLEANLINESS section whose NAME column is *name*.

    Sliced from the first section heading down, because the install table
    prints first and names the same projects: a parser over the whole output finds
    two lines for one project and cannot say which axis it just read. Matched
    line-wise within that slice for the reason the install table's own parser
    is -- "clean" is a substring of the summary line below it, so a renderer
    that painted every row alike satisfies a bare ``in out`` check and fails
    the only assertion that matters, that THIS row says THIS.
    """
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(_SECTIONS))
    (row,) = [line for line in lines[start:] if name in line.split()]
    return row


@pytest.mark.asyncio
async def test_bare_status_asks_for_no_cleanliness_at_all(monkeypatch, registered):
    """`otto run status` stays exactly as cheap as it was: no new device reads.

    Asserted as "the probe was never CALLED", not as "the output has no
    cleanliness rows": a status that ran the link reads and the process scan
    and then printed none of it passes the output check and charges every
    caller the device work anyway.
    """
    probe = _wire_status(monkeypatch, InstallState.INSTALLED, {"acme": InstallState.INSTALLED})

    await _run("status")

    assert probe.calls == []


@pytest.mark.asyncio
async def test_status_full_leaves_the_exit_code_to_the_install_axis(monkeypatch, registered):
    """A fully installed but filthy lab still exits 0.

    THE CONTRACT SCRIPTS BRANCH ON: `--full` changes what is DISPLAYED, never
    what is returned. Dev tools left behind and a tunnel still up are real dirt
    and the rows below say so, while the code keeps meaning "are the products
    on?" -- fold cleanliness into it and every script that reads `otto run
    status` starts getting a different answer to the question it asked.
    """
    _wire_status(
        monkeypatch,
        InstallState.INSTALLED,
        {"acme": InstallState.INSTALLED},
        _report(
            _clean_row(CleanlinessKind.PROJECT, "acme", Cleanliness.DIRTY),
            _clean_row(CleanlinessKind.TUNNEL, "h0-h1-tcp-5201", Cleanliness.DIRTY),
        ),
    )

    answer = await _run("status", full=True)

    assert answer.exit_code == 0
    assert answer is await _run("status")  # the same carrier the bare run returns


def test_status_full_is_parsed_off_the_command_line(monkeypatch, registered):
    """THE FLAG ITSELF, through click: `--full` is a merged parameter, not a keyword.

    Every other `--full` test here calls the leaf with ``full=True``, which
    proves the renderer and skips the half this task owns -- that the flag is
    on the published signature at all and that its parsed value reaches the
    dispatcher. A leaf whose signature lost the parameter would fail to parse
    `--full` (exit 2) while every keyword-driven test stayed green.
    """
    probe = _wire_status(
        monkeypatch,
        InstallState.INSTALLED,
        {"acme": InstallState.INSTALLED},
        _report(_clean_row(CleanlinessKind.TUNNEL, "lab", Cleanliness.DIRTY)),
    )

    result = dispatch.invoke(run_app, ["status", "--full"], async_leaves=True, accepts_options=True)

    assert result.exit_code == 0, result.output
    assert len(probe.calls) == 1  # --full is what asks the cleanliness question
    assert "tunnels" in result.output
    assert "lab is dirty" in result.output


@pytest.mark.asyncio
async def test_status_full_prints_a_row_per_thing_and_heads_each_section_once(
    monkeypatch, registered, capsys
):
    _wire_status(
        monkeypatch,
        InstallState.INSTALLED,
        {"acme": InstallState.INSTALLED},
        _report(
            _clean_row(CleanlinessKind.PROJECT, "acme", Cleanliness.CLEAN),
            _clean_row(CleanlinessKind.PROJECT, "widgets", Cleanliness.DIRTY),
            _clean_row(CleanlinessKind.TUNNEL, "lab", Cleanliness.CLEAN),
        ),
    )

    await _run("status", full=True)
    out = capsys.readouterr().out

    # Row-wise, because "clean" is a substring of nothing here by luck alone:
    # a renderer reading the state off the report's AGGREGATE would paint both
    # project rows the same and still contain both words somewhere.
    assert "clean" in _row_line(out, "acme")
    assert "dirty" in _row_line(out, "widgets")
    assert (
        out.count("products, coverage data, dev tools, staged files & staging") == 1
    )  # heading on the row the kind changes
    assert out.count("tunnels") == 1
    assert "lab is dirty" in out  # the aggregate, which no exit code carries


@pytest.mark.asyncio
async def test_status_full_renders_a_cell_for_what_could_not_be_read(
    monkeypatch, registered, capsys
):
    """A DISPLAY'S DUTY ON A NON-FACT is the opposite of a converge's.

    `is_clean` raises on an unread state, deliberately -- a cleanup decided on
    something nobody measured is not a decision. A `--full` built on it would
    die on one unreachable host and show nothing about the hosts that answered,
    so the row is printed and marked instead.
    """
    _wire_status(
        monkeypatch,
        InstallState.UNINSTALLED,
        {"acme": InstallState.UNINSTALLED},
        _report(
            _clean_row(CleanlinessKind.TOOLCHAIN, "h0", Cleanliness.CLEAN),
            _clean_row(
                CleanlinessKind.TOOLCHAIN,
                "h9",
                Cleanliness.UNKNOWN,
                detail="host unreachable",
                error=RuntimeError("h9 never answered"),
            ),
        ),
    )

    answer = await _run("status", full=True)
    out = capsys.readouterr().out

    assert "clean" in _row_line(out, "h0")
    assert "unknown" in _row_line(out, "h9")
    assert "host unreachable" in _row_line(out, "h9")
    assert answer.exit_code == 1  # still the install axis, untouched


@pytest.mark.asyncio
async def test_status_full_does_not_read_a_device_message_as_markup(
    monkeypatch, registered, capsys
):
    """The detail column carries text off a device, not words otto wrote.

    A `tc` error or an exception repr can hold square brackets, and a cell
    built by markup interpolation would read `[no such file]` as a style tag --
    swallowing it and everything after it, or dying on the unknown tag.
    """
    detail = "read failed: [no such file]"
    _wire_status(
        monkeypatch,
        InstallState.INSTALLED,
        {"acme": InstallState.INSTALLED},
        _report(
            _clean_row(
                CleanlinessKind.IMPAIRMENT,
                "core",
                Cleanliness.UNKNOWN,
                detail=detail,
                error=RuntimeError(detail),
            )
        ),
    )

    await _run("status", full=True)

    assert detail in _row_line(capsys.readouterr().out, "core")


# ── status: the projects this run does not apply to ─────────────────────────────


def _cells(line: str) -> list[str]:
    """One table row split back into its cells (the columns are two spaces apart)."""
    return [cell.strip() for cell in re.split(r"\s{2,}", line.strip()) if cell.strip()]


def _fleet_line(out: str, name: str) -> str:
    """The one FLEET-OF-INTEREST line whose first cell is *name*.

    Sliced between its own heading and the first cleanliness heading, for the
    reason ``_row_line`` is sliced: the install table above names the same
    projects, so a parser over the whole output finds two lines for one project and
    cannot say which of them it just read.
    """
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("fleet of interest"))
    stop = next((i for i, line in enumerate(lines) if line.startswith(_SECTIONS)), len(lines))
    (row,) = [line for line in lines[start:stop] if _cells(line)[:1] == [name]]
    return row


@pytest.mark.asyncio
async def test_status_prints_a_not_applicable_row_for_the_project_the_walks_skipped(
    monkeypatch, registered, capsys
):
    """A project no loaded lab applies to gets a row that SAYS SO (D3).

    Whole-cell equality, never ``in``: "applicable" is a substring of "not
    applicable" exactly as "installed" is of "uninstalled", so a renderer that
    painted every scoped-out project as in-scope — or every in-scope project as
    skipped — passes a containment check and fails the only question the row
    is asked. The labs are IN the cell because "not applicable" without them
    reads as a bug in otto rather than as the wrong ``-l``.
    """
    monkeypatch.setattr(
        orchestrator,
        "status",
        _Recorder(
            ProjectStatus(
                overall=InstallState.INSTALLED,
                projects={"acme": InstallState.INSTALLED},
                scoping={
                    "acme": ProjectScopeSummary(
                        applicable=True,
                        loaded_labs=("bench", "floor"),
                        applicable_labs=("bench",),
                        universe=("h0",),
                    ),
                    "widgets": ProjectScopeSummary(
                        applicable=False, usable=False, loaded_labs=("bench", "floor")
                    ),
                },
            )
        ),
    )

    await _run("status")

    assert _state_rows(capsys.readouterr().out) == {
        "acme": "installed",
        "widgets": "not applicable (labs: bench, floor)",
    }


@pytest.mark.asyncio
async def test_status_prints_a_no_matching_hosts_row_for_the_host_starved_project(
    monkeypatch, registered, capsys
):
    """The OTHER skipped shape gets the OTHER text — the axis that actually failed.

    This project's labs DO apply; its ``host_patterns`` match nothing in them. The
    "not applicable (labs: ...)" cell would be a lie here and would send the
    reader to change ``-l``. Whole-cell equality for the reason its twin uses
    it: one text printed for both conditions passes every containment check.
    """
    _wire_status(
        monkeypatch,
        InstallState.INSTALLED,
        {"acme": InstallState.INSTALLED},
        scoping={
            "acme": ProjectScopeSummary(
                applicable=True,
                usable=True,
                loaded_labs=("bench", "floor"),
                applicable_labs=("bench",),
                universe=("h0",),
            ),
            "widgets": ProjectScopeSummary(
                applicable=True,
                usable=False,
                loaded_labs=("bench", "floor"),
                applicable_labs=("bench",),
                host_patterns=("sensor-.*",),
            ),
        },
    )

    await _run("status")

    assert _state_rows(capsys.readouterr().out) == {
        "acme": "installed",
        "widgets": "no matching hosts (host_patterns: sensor-.*)",
    }


@pytest.mark.asyncio
async def test_status_full_lists_each_projects_labs_and_hosts(monkeypatch, registered, capsys):
    """``--full`` shows the fleet each project actually resolved, cell for cell.

    Cells rather than substrings, because the two lab columns are prefixes of
    each other in the commonest lab: a section that printed the LOADED labs
    where it promised the APPLICABLE ones renders "labs: bench, floor" where
    "labs: bench" belongs, and every containment check passes.
    """
    _wire_status(
        monkeypatch,
        InstallState.INSTALLED,
        {"acme": InstallState.INSTALLED},
        scoping={
            "acme": ProjectScopeSummary(
                applicable=True,
                loaded_labs=("bench", "floor"),
                applicable_labs=("bench",),
                universe=("h0", "h1"),
            ),
            "widgets": ProjectScopeSummary(
                applicable=False, usable=False, loaded_labs=("bench", "floor")
            ),
        },
    )

    await _run("status", full=True)
    out = capsys.readouterr().out

    assert _cells(_fleet_line(out, "acme")) == ["acme", "labs: bench", "hosts: h0, h1"]
    assert _cells(_fleet_line(out, "widgets")) == ["widgets", "labs: (none)", "hosts: (none)"]


@pytest.mark.asyncio
async def test_status_full_prints_no_section_for_an_empty_scoping_mapping(
    monkeypatch, registered, capsys
):
    """An empty mapping renders no section — a heading over an empty table is worse.

    A RENDERER-LEVEL pin, and the title says which emptiness it is about. An
    empty ``scoping`` means nothing was RESOLVED — a library context, an
    unavailable bootstrap — and it is the only input that reaches the early
    return. It is emphatically NOT the whole-lab fallback: an undeclared project
    still gets a verdict, so a lab where nobody wrote ``[project]`` arrives
    here with a row per project and prints one. This test used to claim it proved
    that fallback case, while wiring the empty mapping by hand — pinning its
    own premise. ``test_status_full_renders_a_row_per_project_on_an_undeclared_lab``
    asks the real pipeline instead.
    """
    _wire_status(monkeypatch, InstallState.INSTALLED, {"acme": InstallState.INSTALLED})

    await _run("status", full=True)

    assert "fleet of interest" not in capsys.readouterr().out


@pytest.mark.asyncio
async def test_status_full_renders_a_row_per_project_on_an_undeclared_lab(
    monkeypatch, registered, capsys
):
    """The whole-lab fallback still gets a fleet-of-interest row per project.

    THE PIPELINE, NOT A HAND-WIRED REPORT. Every other test in this section
    hands the renderer a ``ProjectStatus`` it built itself, which can only ever
    prove what the renderer does with an input someone chose. The question here
    is which inputs ``orchestrator.status()`` actually PRODUCES, and the answer
    for a lab where no project declared ``[project]`` is a verdict per project — the
    fallback resolves to "applies to every loaded lab, targets every host",
    which is a fact about the run and not an absence of one. So the section
    renders, and each row names the whole lab.

    ``_counts`` is stubbed False so no project is asked for an install state:
    that keeps the test on the one thing it is about (what ``scoping`` gets
    filled with) instead of dragging in fleet walks that would need hosts.
    ``_lab`` is stubbed with a context carrying REAL verdicts from
    :func:`~otto.config.scope.resolve_scopes` — the fallback has to come out of
    the resolver, not out of the test, or the pin is worth nothing.

    Cell equality, matching this section's other assertions: a renderer that
    printed the applicable labs where the universe belongs, or "(none)" for a
    fallback project, passes any containment check.
    """
    import types

    from otto.config.scope import resolve_scopes

    projects = [
        fake_project("acme", root="/projects/acme", project_scope=None),
        fake_project("widgets", root="/projects/widgets", project_scope=None),
    ]
    hosts = {
        "h0": types.SimpleNamespace(id="h0", source_lab="bench"),
        "h1": types.SimpleNamespace(id="h1", source_lab="floor"),
    }
    # ``status`` asks ``otto.config.scope.active``, which reads the switch
    # tuples as well as the verdicts. Empty, as the real ``OttoContext``
    # defaults them: this lab is decided by declarations alone.
    ctx = OttoContext(lab=Lab(name="t"), bootstrap=fake_bootstrap_result(projects))
    seed_scope_verdicts(ctx, resolve_scopes(projects, ["bench", "floor"], hosts))
    monkeypatch.setattr(ctx, "for_project", lambda name: types.SimpleNamespace(_project=name))

    monkeypatch.setattr(orchestrator, "_lab", lambda: (ctx, projects))
    # The scoping rows cover every parsed project, read from the composition root.
    patch_bootstrap(monkeypatch, projects)
    monkeypatch.setattr(orchestrator, "_counts", lambda actions: False)
    monkeypatch.setattr(orchestrator, "cleanliness", _Recorder(_report()))

    await _run("status", full=True)
    out = capsys.readouterr().out

    # Asserted before the row parser runs: `_fleet_line` locates its slice with
    # a bare `next()`, so a missing section raises StopIteration out of this
    # coroutine and reports as a RuntimeError naming asyncio internals. The
    # regression this pins is exactly "the section is absent", and it has to say
    # so.
    assert "fleet of interest" in out
    assert _cells(_fleet_line(out, "acme")) == ["acme", "labs: bench, floor", "hosts: h0, h1"]
    assert _cells(_fleet_line(out, "widgets")) == [
        "widgets",
        "labs: bench, floor",
        "hosts: h0, h1",
    ]


@pytest.mark.asyncio
async def test_status_full_renders_both_rows_for_a_host_starved_project(
    monkeypatch, registered, capsys
):
    """THE PIPELINE, not a hand-built report: real verdicts, real ``status()``, real cells.

    The regression this pins crashed ``status()`` outright — a declared project
    whose labs apply while its ``host_patterns`` match nothing raised out of its
    own fleet walk — so the pin has to come from
    :func:`~otto.project.orchestrator.status` over verdicts
    :func:`~otto.config.scope.resolve_scopes` produced, not from a
    ``ProjectStatus`` the test wrote. A hand-wired renderer test hid exactly
    this kind of divergence once already (056b1032).

    BOTH surfaces, because they answer different questions: the status table
    says why the project has no state, and ``--full``'s fleet-of-interest row says
    what it resolved to (its labs DO apply; the host column is empty). Cell
    equality throughout.
    """
    import re as _re
    import types

    from otto.config.scope import ProjectScopeConfig, resolve_scopes

    projects = [
        fake_project("acme", root="/projects/acme", project_scope=None),
        fake_project(
            "widgets",
            root="/projects/widgets",
            project_scope=ProjectScopeConfig([_re.compile("bench")], [_re.compile("sensor-.*")]),
        ),
    ]
    hosts = {
        "h0": types.SimpleNamespace(id="h0", source_lab="bench"),
        "h1": types.SimpleNamespace(id="h1", source_lab="floor"),
    }
    # ``status`` asks ``otto.config.scope.active``, which reads the switch
    # tuples as well as the verdicts. Empty, as the real ``OttoContext``
    # defaults them: this lab is decided by declarations alone.
    ctx = OttoContext(lab=Lab(name="t"), bootstrap=fake_bootstrap_result(projects))
    seed_scope_verdicts(ctx, resolve_scopes(projects, ["bench", "floor"], hosts))
    monkeypatch.setattr(ctx, "for_project", lambda name: types.SimpleNamespace(_project=name))

    monkeypatch.setattr(orchestrator, "_lab", lambda: (ctx, projects))
    # The scoping rows cover every parsed project, read from the composition root.
    patch_bootstrap(monkeypatch, projects)
    monkeypatch.setattr(orchestrator, "_counts", lambda actions: False)
    monkeypatch.setattr(orchestrator, "cleanliness", _Recorder(_report()))

    await _run("status", full=True)
    out = capsys.readouterr().out

    assert "fleet of interest" in out
    assert _cells(_fleet_line(out, "widgets")) == ["widgets", "labs: bench", "hosts: (none)"]
    # The status table is everything ABOVE the fleet-of-interest heading: both
    # sections print a row per project, so a parser over the whole output finds
    # two lines for `widgets` and cannot say which one it just read.
    lines = out.splitlines()
    heading = next(i for i, line in enumerate(lines) if line.startswith("fleet of interest"))
    (row,) = [line for line in lines[:heading] if _cells(line)[:1] == ["widgets"]]
    assert _cells(row) == ["widgets", "no matching hosts (host_patterns: sensor-.*)"]


@pytest.mark.asyncio
async def test_bare_status_prints_no_fleet_of_interest_section(monkeypatch, registered, capsys):
    """The scoping detail is ``--full``'s, so a plain status stays one line per project."""
    _wire_status(
        monkeypatch,
        InstallState.INSTALLED,
        {"acme": InstallState.INSTALLED},
        scoping={
            "acme": ProjectScopeSummary(
                applicable=True,
                loaded_labs=("bench",),
                applicable_labs=("bench",),
                universe=("h0",),
            )
        },
    )

    await _run("status")

    assert "fleet of interest" not in capsys.readouterr().out


# ── --list-instructions: the first-party panel ───────────────────────────────


def test_first_party_panel_lists_the_seven(registered):
    from otto.cli.run import first_party_instructions_panel, listed_instructions
    from otto.config.scope import Participation

    listed = listed_instructions(Participation(kept=[], dropped=[], tier="pre_lab"), [])
    text = _render(first_party_instructions_panel(listed[None]))

    assert listed[None] == SEVEN
    assert "otto defaults" in text
    for name in SEVEN:
        assert name in text, name


def test_no_panel_when_otto_registered_nothing():
    """An empty panel is worse than none: it advertises a section with no content."""
    from otto.cli.run import first_party_instructions_panel

    assert first_party_instructions_panel([]) is None


def _all_participate(ctx, projects):
    """Stand-in for the listing preamble: every project takes part (its own tests pin the rest)."""
    from otto.config.scope import Participation

    return Participation(kept=list(projects), dropped=[], tier="pre_lab")


def test_list_instructions_shows_the_defaults_with_no_projects_configured(registered):
    from unittest.mock import patch

    with (
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.invoke.listing_participation", _all_participate),
    ):
        result = runner.invoke(run_app, ["--list-instructions"])

    assert result.exit_code == 0, result.output
    assert "otto defaults" in result.output
    assert "install-tools" in result.output


def _panel_project(title: str):
    """Project double for the listing: contributes one panel with a known title."""
    from rich.panel import Panel
    from rich.text import Text

    def panel(names):
        return Panel(Text("• deploy"), title=Text(title), expand=True)

    return fake_project(title.split(maxsplit=1)[0], get_instructions_panel=panel)


def test_list_instructions_puts_the_defaults_ahead_of_the_project_panels(registered):
    """The ``otto defaults`` panel is the FIRST column, before every project's.

    ORDERING NEEDS A REPO TO BE AHEAD OF. With ``get_projects`` patched to ``[]``
    the panel list has one element, so ``insert(0, …)`` and ``append(…)`` are
    the same program — and "ahead of the projects" is asserted by a test that
    configured no projects. Kills the append, which is the natural edit (the
    first-party panel is built last) and which buries the six verbs every lab
    has behind however many projects the lab happens to configure.

    The panels are columns of a single-row table, so both titles land on the
    same output line and their column order IS their character order there.
    """
    from unittest.mock import patch

    projects = [_panel_project("first-project 1.0"), _panel_project("second-project 1.0")]
    with (
        patch("otto.declared.get_projects", return_value=projects),
        patch("otto.cli.invoke.listing_participation", _all_participate),
    ):
        result = runner.invoke(run_app, ["--list-instructions"])

    assert result.exit_code == 0, result.output
    (titles,) = [ln for ln in result.output.splitlines() if "otto defaults" in ln]
    assert "first-project" in titles, "the project panels share the title line with otto's"
    assert (
        titles.index("otto defaults")
        < titles.index("first-project")
        < titles.index("second-project")
    )


# ── --list-instructions: only the participating projects ─────────────────────


@pytest.fixture
def two_projects(monkeypatch):
    """``alpha`` and ``beta``, both discovered; the bootstrap gate and the lab load stand aside."""
    projects = [fake_project("alpha"), fake_project("beta")]
    monkeypatch.setattr("otto.declared.get_projects", lambda: projects)
    monkeypatch.setattr(
        "otto.cli.invoke.fail_loud_on_bootstrap_errors", lambda selection=None, spec=None: None
    )
    monkeypatch.setattr("otto.cli.invoke.ensure_inline_lab", lambda ctx: None)
    # The switch check reads the real discovery, which does not know alpha and beta.
    monkeypatch.setattr(
        "otto.cli.invoke.validate_project_switches", lambda selection, spec=None: None
    )
    return projects


def _root(monkeypatch, **fields):
    """Stand in for the root's parse: the ``-l`` / ``-I`` / ``-E`` it read, and their record."""
    from otto.cli import invoke
    from otto.config.scope import ScopeSelection
    from tests._fixtures.rootoptions import make_root_options

    opts = make_root_options(**fields)
    selection = ScopeSelection(
        labs=tuple(opts.labs or ()), include=opts.include_projects, exclude=opts.exclude_projects
    )
    monkeypatch.setattr(invoke, "maybe_root_options", lambda ctx: opts)
    monkeypatch.setattr(invoke, "scope_selection", lambda ctx: selection)


def test_list_instructions_omits_inactive_project_panel(registered, two_projects, monkeypatch):
    _root(monkeypatch, exclude_projects=("beta",))

    result = runner.invoke(run_app, ["--list-instructions"])

    assert result.exit_code == 0, result.output
    assert "alpha" in result.output
    assert "beta" not in result.output


def test_list_instructions_first_party_panel_stays(registered, two_projects, monkeypatch):
    _root(monkeypatch, exclude_projects=("alpha", "beta"))

    result = runner.invoke(run_app, ["--list-instructions"])

    assert result.exit_code == 0, result.output
    assert "otto defaults" in result.output
    assert "alpha" not in result.output


def test_list_instructions_otto_lab_env_narrows(registered, two_projects, monkeypatch):
    """OTTO_LAB through the real root callback picks the lab tier and prints no cue."""
    from typer.testing import CliRunner

    from otto.cli.main import app
    from otto.config.scope import Participation

    seen = []

    def narrow(projects, *, ctx=None, selection=None):
        seen.append((ctx, selection))
        return Participation(
            kept=[p for p in projects if p.name == "alpha"], dropped=[], tier="lab"
        )

    monkeypatch.setattr("otto.config.scope.participating", narrow)
    monkeypatch.setenv("OTTO_LAB", "somelab")
    result = CliRunner().invoke(app, ["run", "--list-instructions"])

    assert result.exit_code == 0, result.output
    assert len(seen) == 1
    assert seen[0][1] is None, "the lab tier answered, not the pre-lab one"
    assert "no lab selected" not in result.output
    assert "alpha" in result.output
    assert "beta" not in result.output


def test_list_instructions_gates_the_switches_before_anything_else(registered, monkeypatch):
    """A typo'd ``-E`` with no projects is the switch refusal (exit 2)."""
    from otto.cli import invoke

    _root(monkeypatch, exclude_projects=("typo",))
    monkeypatch.setattr("otto.declared.get_projects", list)
    monkeypatch.setattr(invoke, "fail_loud_on_bootstrap_errors", lambda ctx=None: None)

    result = runner.invoke(run_app, ["--list-instructions"])

    assert result.exit_code == 2, result.output
    assert "no project 'typo'" in result.output


@pytest.mark.parametrize("labs", [None, ["somelab"]])
def test_list_instructions_no_lab_cue(registered, two_projects, monkeypatch, labs):
    _root(monkeypatch, labs=labs)
    monkeypatch.setattr("otto.run_context.get_context", lambda: None)
    monkeypatch.setattr(
        "otto.config.scope.participating",
        lambda projects, **_kw: _all_participate(None, projects),
    )
    cue = "no lab selected, showing every project; -l <lab> narrows"

    result = runner.invoke(run_app, ["--list-instructions"])

    assert result.exit_code == 0, result.output
    assert (cue in " ".join(result.output.split())) is (labs is None)


# ── --list-instructions: each panel lists what its project contributes ───────


@options
class _AlphaInstall(InstallOptions):
    """``alpha``'s ``install`` options: it overrides one of otto's seven."""


class _AlphaActions(ProjectActions):
    @instruction()
    async def deploy(self) -> None: ...

    @instruction(options=_AlphaInstall)
    async def install(self, opts: _AlphaInstall) -> None: ...


class _BetaActions(_AlphaActions):
    """Inherits ``alpha``'s ``deploy`` without redeclaring it, so ``beta`` contributes it too."""


class _FwActions(ProjectActions):
    @instruction()
    async def burn_fw(self) -> None: ...


def _panels(output: str) -> "dict[str, list[str]]":
    """Map each panel's first title word to the bullet names in its column.

    The panels are the columns of one table row, so each starts at a ``╭`` on
    the top border line and runs to the next one.
    """
    lines = output.splitlines()
    top = next(i for i, line in enumerate(lines) if "╭" in line)
    starts = [i for i, ch in enumerate(lines[top]) if ch == "╭"]
    panels: "dict[str, list[str]]" = {}
    for start, end in zip(starts, [*starts[1:], None], strict=True):
        title = lines[top][start:end].strip("╭╮─ ").split()[0]
        names: "list[str]" = []
        for line in lines[top + 1 :]:
            cell = line[start:end]
            if "╰" in cell:
                break
            found = re.search(r"• (\S+)", cell)
            if found:
                names.append(found.group(1))
        panels[title] = names
    return panels


def test_list_instructions_panels_follow_admission(registered, monkeypatch, tmp_path):
    """A panel lists the entries its project owns or contributes that are admitted.

    Under ``-l alpha`` (the lab tier): ``alpha`` and ``beta`` take part, and
    ``fw`` (gamma only) does not, but ``alpha`` requires it.

    - ``deploy`` is in ``beta``'s panel too: ``beta``'s class resolves
      ``alpha``'s body, so the walk runs it for ``beta``;
    - otto's seven are only in otto's panel, though ``alpha`` overrides ``install``;
    - ``fw``'s standalone ``flash-fw`` is listed, because a project taking part
      requires ``fw`` and so it runs; its project instruction ``burn-fw`` is not,
      because the walk visits no project that does not take part;
    - once ``alpha`` is host-starved, the lab tier drops it: its panel goes, and
      what it requires no longer counts, so ``flash-fw`` goes too.
    """
    from otto.cli.main import app as root_app
    from otto.config.dependencies import ResolvedDependency
    from otto.session.lab import BuiltLab
    from tests._fixtures.bootstrap_seam import install_composed
    from tests._fixtures.fleet import _lab, _project, add_builtin_local

    monkeypatch.setenv("COLUMNS", "300")
    alpha = _project(tmp_path, "alpha", labs=["alpha"], hosts=["a-dut.*"])
    beta = _project(tmp_path, "beta", labs=["alpha"], hosts=["a-dut.*"])
    fw = _project(tmp_path, "fw", labs=["gamma"], hosts=[".*"])
    alpha.dependencies = [
        ResolvedDependency(
            name="fw",
            normalized="fw",
            constraint="",
            required=True,
            status="satisfied",
            provider_version=None,
        )
    ]
    for name, cls in (("alpha", _AlphaActions), ("beta", _BetaActions), ("fw", _FwActions)):
        with registering_project(name):
            register_project_actions(cls)
    with registering_project("fw"):

        @instruction()
        async def flash_fw() -> None: ...

    lab = add_builtin_local(_lab(("a-dut", "alpha"), component_names=["alpha"]))
    install_composed(monkeypatch, patch_bootstrap(monkeypatch, [alpha, beta, fw]))
    monkeypatch.setattr(
        "otto.session.lab.build_lab_and_view",
        lambda _projects, **_kw: BuiltLab(lab=lab, view=None),  # ty: ignore[invalid-argument-type]
    )

    listed = runner.invoke(root_app, ["--lab", "alpha", "run", "--list-instructions"])

    assert listed.exit_code == 0, listed.output
    assert _panels(listed.output) == {
        "otto": SEVEN,
        "alpha": ["deploy"],
        "beta": ["deploy"],
        "fw": ["flash-fw"],
    }

    alpha.project_scope = _project(
        tmp_path / "starved", "alpha", labs=["alpha"], hosts=["nothing-matches"]
    ).project_scope
    starved = runner.invoke(root_app, ["--lab", "alpha", "run", "--list-instructions"])

    assert starved.exit_code == 0, starved.output
    assert _panels(starved.output) == {"otto": SEVEN, "beta": ["deploy"]}


def test_a_panel_asked_for_no_names_lists_what_its_project_owns_or_contributes(
    registered, tmp_path
):
    """``project.get_instructions_panel()``, the call 0.20.0 took: whatever the run selects.

    ``beta`` contributes ``alpha``'s inherited ``deploy``; ``fw`` owns its
    standalone ``flash-fw`` and contributes ``burn-fw``; otto's seven are in no
    project's panel, though ``alpha`` overrides ``install``.
    """
    import re

    from tests._fixtures.fleet import _project

    alpha = _project(tmp_path, "alpha", labs=["alpha"], hosts=[".*"])
    beta = _project(tmp_path, "beta", labs=["alpha"], hosts=[".*"])
    fw = _project(tmp_path, "fw", labs=["gamma"], hosts=[".*"])
    for name, cls in (("alpha", _AlphaActions), ("beta", _BetaActions), ("fw", _FwActions)):
        with registering_project(name):
            register_project_actions(cls)
    with registering_project("fw"):

        @instruction()
        async def flash_fw() -> None: ...

    def names(project) -> "list[str]":
        return re.findall(r"• (\S+)", _render(project.get_instructions_panel()))

    assert names(alpha) == ["deploy"]
    assert names(beta) == ["deploy"]
    assert names(fw) == ["burn-fw", "flash-fw"]


# ── The merge: one command, every body's flags ───────────────────────────────


@options
class _Shared:
    """A base two projects can agree on: one declaring class, so one flag."""

    lab_env: Annotated[str, typer.Option(help="Lab environment name.")] = "bench"


@options
class _DeployOptions:
    """A project-added instruction's own flags."""

    target: Annotated[str, typer.Option(help="Where to deploy.")] = "bench"


class TestMergedFlags:
    def test_a_projects_fields_join_the_first_party_flags(self, registered) -> None:
        @options
        class WidgetInstall(InstallOptions):
            variant: Annotated[str, typer.Option(help="Firmware variant.")] = "field"

        with registering_project("widget"):

            @register_project_actions
            class Widget(ProjectActions):
                @instruction(options=WidgetInstall)
                async def install(self, opts: WidgetInstall):
                    return await super().install(opts)

        out = dispatch.invoke(
            run_app, ["install", "--help"], async_leaves=True, accepts_options=True
        ).output

        assert "--ensure" in out
        assert "--recover-partial" in out
        assert "--variant" in out

    def test_two_projects_sharing_a_base_get_one_flag(self, registered) -> None:
        """One BASE CLASS, one flag — identity of the declaring class decides.

        Two projects that agree on a field by inheriting it from one class are
        describing one flag; merging by NAME instead would either refuse this
        (the collision below) or silently keep whichever copy came first.
        """

        @options
        class AInstall(_Shared, InstallOptions):
            pass

        @options
        class BInstall(_Shared, InstallOptions):
            pass

        with registering_project("a"):

            @register_project_actions
            class A(ProjectActions):
                @instruction(options=AInstall)
                async def install(self, opts: AInstall):
                    return await super().install(opts)

        with registering_project("b"):

            @register_project_actions
            class B(ProjectActions):
                @instruction(options=BInstall)
                async def install(self, opts: BInstall):
                    return await super().install(opts)

        out = dispatch.invoke(
            run_app, ["install", "--help"], async_leaves=True, accepts_options=True
        ).output

        assert out.count("--lab-env") == 1, out

    def test_a_project_added_instruction_is_published_under_its_module(self, registered) -> None:
        """A name otto never declared is derived too, attributed to ITS declarer.

        ``module`` is what ``--list-instructions`` attributes panels by, so a
        project's own project instruction has to carry the project's module or it
        lands in otto's panel.
        """
        with registering_project("widget"):

            @register_project_actions
            class Widget(ProjectActions):
                @instruction(options=_DeployOptions)
                async def deploy(self, opts: _DeployOptions) -> Result:
                    """Deploy this project's firmware."""
                    return Result(status=Status.Success, value=opts.target)

        entry = INSTRUCTIONS.get("deploy")
        assert INSTRUCTIONS.project(name="deploy") is None
        assert entry.module == Widget.__module__
        assert (
            "--target"
            in dispatch.invoke(
                run_app, ["deploy", "--help"], async_leaves=True, accepts_options=True
            ).output
        )

    def test_the_published_commands_body_flags_are_recorded_for_the_completion_cache(
        self, registered
    ) -> None:
        """TAB completion reads a project instruction's body classes as the cache's candidates.

        The command's own signature is empty: its body classes' flags are
        attached for each invocation, so the cache records each body as a use
        whose entry is the instruction, with the class's rows by name.
        """
        from otto.cli.registry import collect_option_candidates
        from otto.params import options_key

        found = collect_option_candidates()
        key = options_key(InstallOptions)
        assert {"key": key, "project": None, "entries": ["run install"]} in found["uses"]
        assert {row["name"] for row in found["rows"][key]} >= {"ensure", "recover_partial"}

    def test_the_published_help_is_the_lab_wide_summary(self, registered) -> None:
        """`--help` describes the command, which walks EVERY project.

        The bodies' docstrings are per-project ("this project's products"), so the
        published summary comes from each declaration's ``help=`` instead --
        and ``status`` keeps the exit-code contract a script branches on, which
        no other surface states.
        """
        install = dispatch.invoke(
            run_app, ["install", "--help"], async_leaves=True, accepts_options=True
        ).output
        status = dispatch.invoke(
            run_app, ["status", "--help"], async_leaves=True, accepts_options=True
        ).output

        assert "every project" in install
        assert "exit 0" in status

    def test_a_hand_built_entry_under_a_project_s_project_name_is_refused(self, registered) -> None:
        """The table refuses a standalone entry under a project's own project instruction.

        A project declares ``deploy`` on its actions class and hand-registers an
        ``InstructionEntry`` under the same name: the one table check refuses
        it at registration, whatever module either came from.
        """
        with registering_project("widget"):

            @register_project_actions
            class Widget(ProjectActions):
                @instruction(options=_DeployOptions, help="Deploy the lab's firmware.")
                async def deploy(self, opts: _DeployOptions) -> Result:
                    """Deploy this project's firmware."""
                    return Result(status=Status.Success, value=opts.target)

        entry = InstructionEntry(name="deploy", module=Widget.__module__, handler=_noop)
        with pytest.raises(ProjectInstructionError, match="rename one of them"):
            STANDALONE_INSTRUCTIONS.register(name="deploy", entry=entry)
        assert INSTRUCTIONS.get("deploy").project is not None

    def test_building_the_command_twice_is_harmless(self, registered) -> None:
        """Building ``otto run install`` reads the tables and writes nothing: a rebuild passes."""
        build_instruction_app(INSTRUCTIONS.get("install"))
        build_instruction_app(INSTRUCTIONS.get("install"))

        entry = INSTRUCTIONS.get("install")
        assert entry.module == ACTIONS_MODULE
        assert (
            "--ensure"
            in dispatch.invoke(
                run_app, ["install", "--help"], async_leaves=True, accepts_options=True
            ).output
        )

    def test_a_hand_built_first_party_entry_is_refused(self, registered) -> None:
        """A standalone entry under one of otto's names is refused at registration.

        From a project's init import it is the guard's ProjectActions advice; from
        anywhere else, the table's clash. Either way otto's command stays.
        """
        entry = InstructionEntry(name="install", module="project.init", handler=_noop)
        with registering_project("project"), pytest.raises(ValueError, match="ProjectActions"):
            STANDALONE_INSTRUCTIONS.register(name="install", entry=entry)
        with pytest.raises(ProjectInstructionError, match="rename one of them"):
            STANDALONE_INSTRUCTIONS.register(name="install", entry=entry)
        assert INSTRUCTIONS.get("install").module == ACTIONS_MODULE


# ── A clash between two bodies' options stops its own command ────────────────

_CLASHING_INSTALL_INIT = """\
from typing import Annotated

import typer

from otto import options
from otto.instructions import instruction
from otto.project import InstallOptions, ProjectActions, register_project_actions


@options
class {cls}Install(InstallOptions):
    lab_env: Annotated[str, typer.Option(help="{cls}'s lab environment.")] = "{default}"


@register_project_actions
class {cls}(ProjectActions):
    @instruction(options={cls}Install)
    async def install(self, opts: {cls}Install):
        return await super().install(opts)
"""


@pytest.fixture
def two_clashing_projects(tmp_path, monkeypatch, purge_tmp_imports, registered):
    """Projects ``a`` and ``b`` on ``OTTOPATH``, each declaring its own ``lab_env`` on install.

    The same field name from two unrelated classes: ``otto run install``
    cannot be built. Bootstrap is reset around the test, which bootstraps
    for itself.
    """
    from otto import bootstrap as bs

    dirs = [
        make_project(
            tmp_path / project,
            name=project,
            extra=f'libs = ["lib"]\ninit = ["clash_{project}_init"]\n',
            files={
                f"lib/clash_{project}_init.py": _CLASHING_INSTALL_INIT.format(
                    cls=project.upper(), default=default
                )
            },
        )
        for project, default in (("a", "bench"), ("b", "floor"))
    ]
    monkeypatch.setenv("OTTOPATH", os.pathsep.join(str(d) for d in dirs))
    bs._reset()
    try:
        yield dirs
    finally:
        bs._reset()


def test_two_projects_whose_install_classes_clash_do_not_fail_bootstrap(two_clashing_projects):
    from otto.bootstrap import bootstrap

    assert bootstrap().errors == []


def test_the_clash_stops_otto_run_install_naming_both_projects(
    two_clashing_projects, monkeypatch, capsys
):
    monkeypatch.setattr("sys.argv", ["otto", "run", "install"])
    monkeypatch.setenv("COLUMNS", "400")  # one line: rich would wrap the message
    wrapper = typer.Typer()

    @wrapper.command()
    def otto_entry() -> None:
        from otto.cli.main import entry

        entry()

    result = CliRunner().invoke(wrapper, [])
    out = result.output + capsys.readouterr().err
    assert result.exit_code == 1, (out, result.exception)
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1, out
    [message] = lines
    assert "otto run install" in message
    assert "'lab_env'" in message
    assert "project 'a'" in message
    assert "project 'b'" in message
    assert "share one base class" in message
    assert "Traceback" not in out


def test_the_clash_stops_nothing_else(two_clashing_projects, run_cli):
    from otto.bootstrap import bootstrap

    assert bootstrap().errors == []
    status = run_cli(["run", "status"])
    listing = run_cli(["run", "--help"])

    # status ran both projects' bodies: exit 1 is its "uninstalled" answer.
    assert status.exit_code == 1, status.output
    assert "lab is uninstalled" in status.output
    assert "lab_env" not in status.output
    assert listing.exit_code == 0, listing.output
    [install_row] = [line for line in listing.output.splitlines() if line.startswith("│ install ")]
    help_line = instruction_help(INSTRUCTIONS.get("install"))
    assert help_line is not None
    assert " ".join(help_line.split()[:4]) in install_row, listing.output


# ── Task 4b fix round 1, item A.3: a dry run validates the REAL published leaf ──


class TestDryRunOnAPublishedProjectInstruction:
    """``otto -n run install ...`` -- the real published leaf, not a standalone double.

    Critical 1 from the first review: a project instruction's leaf
    (``otto.cli.run._project_leaf``) is built on its OWN dispatch
    path, never through ``otto.cli.invoke._wrap_with_options`` -- so it never
    carried the seam's dry-run marker, and `-n` stopped the WHOLE invocation
    at the generic seam before the leaf's own ``bind_verb_options`` call ever
    ran. A bad value for a verb-registered class (the shape of the reported
    bug: ``otto -n run install --minimum 0``) exited 0 under `-n` and 2 for
    real. This class drives the SHIPPED ``install`` command, derived from
    otto's own bodies (the ``registered`` fixture), so it is the leaf a real
    invocation resolves.
    """

    def test_a_bad_verb_option_fails_the_dry_run_exactly_like_a_real_run(self, registered) -> None:
        from otto import options
        from otto.params import register_options
        from tests.conftest import active_context

        @options
        class Guard:
            minimum: int = 1

            def __post_init__(self) -> None:
                if self.minimum < 1:
                    raise ValueError("minimum must be >= 1")

        register_options(Guard, verbs=["run"])

        with active_context(dry_run=True):
            dry = dispatch.invoke(
                run_app, ["install", "--minimum", "0"], async_leaves=True, accepts_options=True
            )
        assert dry.exit_code == 2, dry.output
        assert "minimum must be >= 1" in dry.stderr

        # POSITIVE CONTROL, same command, same bad value: a real run fails
        # the identical way -- proving the dry run's exit code isn't just
        # "some" non-zero code, and the error rendering isn't just "some"
        # substring match, but BYTE-IDENTICAL to what a real run prints.
        real = dispatch.invoke(
            run_app, ["install", "--minimum", "0"], async_leaves=True, accepts_options=True
        )
        assert real.exit_code == dry.exit_code
        assert dry.stderr == real.stderr, "dry-run and real-run error rendering must be identical"

    def test_a_good_verb_option_shows_under_options_and_runs_no_body(
        self, monkeypatch, registered
    ) -> None:
        from otto import options
        from otto.params import register_options
        from tests.conftest import active_context

        @options
        class Guard2:
            minimum: int = 1

        register_options(Guard2, verbs=["run"])
        rec = _Recorder()
        monkeypatch.setattr(orchestrator, "install", rec)

        with active_context(dry_run=True):
            dry = dispatch.invoke(
                run_app, ["install", "--minimum", "3"], async_leaves=True, accepts_options=True
            )
        assert dry.exit_code == 0, dry.output
        assert "options:" in dry.output
        assert "Guard2: minimum=3" in dry.output
        assert rec.calls == [], "the dry run reached the orchestrator's install()"


# ── A bad value in a BODY's own options class ────────────────────────────────


class TestProjectInstructionOwnOptionValidation:
    """A bad value in a project instruction BODY's own options class -- not a
    verb-registered one -- fails the same way with or without ``-n``.

    Regression: ``bind_verb_options`` only validates the classes registered
    for the ``run`` verb; a body's own options class is built later, walked
    per project by ``orchestrator._run_bodies``/``project_instruction_body_options``.
    Before this fix the leaf called the body-options walk only under ``--dry-run``,
    so a bad value in a body's own class raised the untranslated
    ``OptionsValidationError`` straight through to ``main``'s generic
    ``OttoError`` boundary on a real run (exit 1), while the identical value
    under ``--dry-run`` (which already walked every body to print it) exited
    2 -- the same flag, two exit codes. The leaf now calls that walk
    unconditionally, before ``run_project_instruction``, so both paths fail
    identically before any body runs.
    """

    def _register_guarded_install(self) -> type:
        """Give ``install`` a project-owned body whose own class rejects ``minimum < 1``."""

        @options
        class GuardedInstall(InstallOptions):
            minimum: int = 1

            def __post_init__(self) -> None:
                if self.minimum < 1:
                    raise ValueError("minimum must be >= 1")

        with registering_project("guarded"):

            @register_project_actions
            class Guarded(ProjectActions):
                @instruction(options=GuardedInstall)
                async def install(self, opts: GuardedInstall):
                    return await super().install(opts)

        return GuardedInstall

    def _wire_one_project(self, monkeypatch) -> None:
        """Make ``guarded`` a walked project: undeclared, so it is always kept (§6).

        The patch feeds the run's projects, and with them the orchestrator's walk
        order (``ctx.ordered_projects``).
        ``project_scope=None`` is the documented undeclared shape
        (:func:`otto.config.scope.applies_to_lab`) -- the whole-lab fallback,
        never a narrowing -- so whatever verdicts the context resolves, this
        project's walk is never narrowed away.
        """
        patch_bootstrap(
            monkeypatch, [fake_project("guarded", project_scope=None, root="/tmp/guarded")]
        )

    def test_a_bad_own_option_exits_2_on_a_real_run(self, monkeypatch, registered) -> None:
        self._register_guarded_install()
        self._wire_one_project(monkeypatch)

        result = dispatch.invoke(
            run_app, ["install", "--minimum", "0"], async_leaves=True, accepts_options=True
        )
        assert result.exit_code == 2, result.output
        assert "minimum must be >= 1" in result.stderr

    def test_the_same_bad_own_option_exits_2_under_dry_run(self, monkeypatch, registered) -> None:
        from tests.conftest import active_context

        self._register_guarded_install()
        self._wire_one_project(monkeypatch)

        with active_context(dry_run=True):
            result = dispatch.invoke(
                run_app, ["install", "--minimum", "0"], async_leaves=True, accepts_options=True
            )
        assert result.exit_code == 2, result.output
        assert "minimum must be >= 1" in result.stderr


# ── One dispatch, one announcement per skipped project ──────────────────────────


def _wire_widget_lab(monkeypatch, seen: list, names=("widget", "dormant")) -> None:
    """A lab of *names* whose ``widget`` project carries a recording ``install`` body.

    The body appends the context it ran under to *seen* and touches no host.
    Every project is undeclared (``project_scope=None``, the whole-lab fallback),
    so a switch is the only thing that drops one: a test passes
    ``exclude_projects=("dormant",)`` to make the walk announce a skip.
    Needs the ``registered`` fixture first; this republishes over it.
    """
    from otto.context import try_get_context

    with registering_project("widget"):

        @register_project_actions
        class Widget(ProjectActions):
            @instruction(options=InstallOptions)
            async def install(self, opts: InstallOptions) -> Result:
                seen.append(try_get_context())
                return Result(status=Status.Success)

    projects = [fake_project(n, project_scope=None, root=f"/tmp/{n}") for n in names]
    patch_bootstrap(monkeypatch, projects)


def _install_skips(caplog) -> list[str]:
    """Every captured line announcing a project skipped for ``install``."""
    return [r.getMessage() for r in caplog.records if "skipping it for install" in r.getMessage()]


class TestTheOptionsWalkAnnouncesNothing:
    """The body-options walk before a real run validates; the run's own walk speaks.

    Both dispatch routes walk the bodies twice -- once to validate every
    applicable body's own options before any runs, once to run them -- and
    the warnings belong to the walk that acts. Announcing from both printed
    every skipped project twice.
    """

    def test_the_cli_leaf_announces_a_skipped_project_once(
        self, monkeypatch, registered, caplog
    ) -> None:
        from tests.conftest import active_context

        seen: list = []
        _wire_widget_lab(monkeypatch, seen)
        with (
            caplog.at_level(logging.WARNING, logger="otto.project.orchestrator"),
            active_context(exclude_projects=("dormant",)),
        ):
            result = dispatch.invoke(run_app, ["install"], async_leaves=True, accepts_options=True)

        assert result.exit_code == 0, result.output
        assert len(seen) == 1, "the widget body did not run exactly once"
        assert len(_install_skips(caplog)) == 1, _install_skips(caplog)

    def test_a_dry_run_still_announces_a_skipped_project(
        self, monkeypatch, registered, caplog
    ) -> None:
        """Under ``--dry-run`` the options walk is the only walk, so it speaks."""
        from tests.conftest import active_context

        seen: list = []
        _wire_widget_lab(monkeypatch, seen)
        with (
            caplog.at_level(logging.WARNING, logger="otto.project.orchestrator"),
            active_context(exclude_projects=("dormant",), dry_run=True),
        ):
            result = dispatch.invoke(run_app, ["install"], async_leaves=True, accepts_options=True)

        assert result.exit_code == 0, result.output
        assert seen == [], "the dry run ran a body"
        assert len(_install_skips(caplog)) == 1, _install_skips(caplog)

    @pytest.mark.asyncio
    async def test_run_instruction_announces_a_skipped_project_once(
        self, monkeypatch, registered, caplog
    ) -> None:
        seen: list = []
        _wire_widget_lab(monkeypatch, seen)
        ctx = OttoContext(lab=Lab(name="test"), exclude_projects=("dormant",))
        with caplog.at_level(logging.WARNING, logger="otto.project.orchestrator"):
            result = await run_instruction(ctx, name="install")

        assert result.is_ok
        assert len(seen) == 1, "the widget body did not run exactly once"
        assert len(_install_skips(caplog)) == 1, _install_skips(caplog)


@pytest.mark.asyncio
async def test_run_instruction_runs_a_first_party_body_through_the_real_orchestrator(
    monkeypatch, registered
) -> None:
    """No orchestrator double: the published walk reaches the project's body.

    The body runs under the context ``run_instruction`` installed, which is
    the one the caller passed -- the same ambient context ``otto run install``
    gives it.
    """
    seen: list = []
    _wire_widget_lab(monkeypatch, seen, names=("widget",))
    ctx = OttoContext(lab=Lab(name="test"))

    result = await run_instruction(ctx, name="install")

    assert result.is_ok
    assert seen == [ctx]


# ── #1331: one record per command; an unset flag reaches only the classes offered ──


def _wire_variant_project(monkeypatch, seen: dict, *, counter=None) -> None:
    """A one-project lab whose install class adds ``variant`` and whose status class has its own.

    The status body answers INSTALLED, so ``install --ensure`` stops after it.
    *counter* counts the install class's validator runs.
    """
    from otto.project import StatusOptions

    @options
    class VariantInstall(InstallOptions):
        variant: Annotated[str, typer.Option(help="Firmware variant.")] = "field"

        def __post_init__(self) -> None:
            if counter is not None:
                counter.append(1)

    @options
    class VariantStatus(StatusOptions):
        variant: str = "lab"

    with registering_project("widget"):

        @register_project_actions
        class Widget(ProjectActions):
            @instruction(options=VariantInstall)
            async def install(self, opts: VariantInstall) -> Result:
                seen["install"] = opts
                return Result(status=Status.Success)

            @instruction(options=VariantStatus)
            async def status(self, opts: VariantStatus) -> InstallState:
                seen["status"] = opts
                return InstallState.INSTALLED

    patch_bootstrap(monkeypatch, [fake_project("widget", project_scope=None, root="/tmp/widget")])


def test_install_ensure_passes_only_typed_flags_by_name(monkeypatch, registered) -> None:
    seen: dict = {}
    _wire_variant_project(monkeypatch, seen)

    typed = dispatch.invoke(
        run_app,
        ["install", "--ensure", "--variant", "debug"],
        async_leaves=True,
        accepts_options=True,
    )
    assert typed.exit_code == 0, typed.output
    assert seen["status"].variant == "debug"

    unset = dispatch.invoke(
        run_app, ["install", "--ensure"], async_leaves=True, accepts_options=True
    )
    assert unset.exit_code == 0, unset.output
    assert seen["status"].variant == "lab"


def test_a_body_class_validator_runs_once_per_command(monkeypatch, registered) -> None:
    seen: dict = {}
    counter: list = []
    _wire_variant_project(monkeypatch, seen, counter=counter)

    result = dispatch.invoke(run_app, ["install"], async_leaves=True, accepts_options=True)

    assert result.exit_code == 0, result.output
    assert seen["install"].variant == "field"
    assert len(counter) == 1


def test_the_dry_run_shows_body_options_before_the_run_classes(monkeypatch, registered) -> None:
    from otto.params import register_options
    from tests.conftest import active_context

    @options
    class RunWide:
        minimum: int = 1

    register_options(RunWide, verbs=["run"])
    seen: dict = {}
    _wire_variant_project(monkeypatch, seen)

    with active_context(dry_run=True):
        dry = dispatch.invoke(
            run_app, ["install", "--variant", "debug"], async_leaves=True, accepts_options=True
        )

    assert dry.exit_code == 0, dry.output
    assert "variant='debug'" in dry.output
    assert dry.output.index("VariantInstall:") < dry.output.index("RunWide: minimum=1")
    assert seen == {}, "the dry run ran a body"


# ── Activation: an instruction whose project an active one requires ──────────


def test_instruction_required_by_active_project_runs(monkeypatch, tmp_path) -> None:
    """Fail-first: ``otto run`` runs an instruction whose owner an active project requires.

    ``fw`` applies only to lab ``beta``, so with ``-l alpha`` it does not take
    part, and its instruction is refused. Once ``app``, which takes part,
    requires ``fw``, the same command runs: the rule load-error classification
    already applies, judged with the lab.
    """
    from otto.cli.main import app as root_app
    from otto.config.dependencies import ResolvedDependency
    from otto.session.lab import BuiltLab
    from tests._fixtures.bootstrap_seam import install_composed
    from tests._fixtures.fleet import _lab, _project, add_builtin_local

    monkeypatch.setenv("COLUMNS", "300")
    app_project = _project(tmp_path, "app", labs=["alpha"], hosts=["a-dut.*"])
    fw = _project(tmp_path, "fw", labs=["beta"], hosts=["b-dut.*"])
    lab = add_builtin_local(_lab(("a-dut", "alpha"), component_names=["alpha"]))
    ran: "list[str]" = []

    with registering_project("fw"):

        @instruction()
        async def flash_fw() -> None:
            ran.append("flash-fw")

    install_composed(monkeypatch, patch_bootstrap(monkeypatch, [app_project, fw]))
    monkeypatch.setattr(
        "otto.session.lab.build_lab_and_view",
        lambda _projects, **_kw: BuiltLab(lab=lab, view=None),  # ty: ignore[invalid-argument-type]
    )

    refused = runner.invoke(root_app, ["--lab", "alpha", "run", "flash-fw"])
    assert refused.exit_code == 1, refused.output
    assert "'flash-fw' belongs to project 'fw', which is inactive for the loaded" in (
        refused.output
    )
    assert ran == []

    app_project.dependencies = [
        ResolvedDependency(
            name="fw",
            normalized="fw",
            constraint="",
            required=True,
            status="satisfied",
            provider_version=None,
        )
    ]
    required = runner.invoke(root_app, ["--lab", "alpha", "run", "flash-fw"])
    assert required.exit_code == 0, required.output
    assert ran == ["flash-fw"]
