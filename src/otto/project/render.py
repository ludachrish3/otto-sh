"""How ``otto run status`` prints: the per-project table, the --full sections, the exit code."""

from typing import TYPE_CHECKING

from ..result import Result
from ..utils import Status
from .state import Cleanliness, CleanlinessKind, InstallState

if TYPE_CHECKING:
    from rich.table import Table

    from ..params import OptionsSource
    from .plan import ProductPlanEntry, ProjectPlan, TailStep
    from .state import CleanlinessReport, ProjectScopeSummary, ProjectStatus

STATE_ANSWERS: "dict[InstallState, Result]" = {
    InstallState.INSTALLED: Result(status=Status.Success, value="lab is installed"),
    InstallState.UNINSTALLED: Result(status=Status.Failed, msg="lab is uninstalled"),
    InstallState.PARTIAL: Result(
        status=Status.Error,
        msg="lab is partially installed; otto run install --ensure recovers it",
    ),
}
"""``otto run status``' answer, as a value the leaf renderer can exit on.

RETURNED, never raised: ``typer.Exit`` outside ``otto.cli`` would couple the
project layer to the CLI framework (the suite runner's ``CommandResult`` is the
same call), and a returned value is also what lets a caller who imports this
instruction READ the answer instead of catching it. The three codes come from
the Result family's own mapping (:attr:`otto.result.Result.exit_code` is
``status.value`` when the result is not ok), which is why the states are
spelled as statuses here rather than as bare integers: Success exits 0, Failed
1, Error 2.

Frozen dataclasses, so sharing one instance per state is safe.
"""

_STATE_STYLES: "dict[InstallState, str]" = {
    InstallState.INSTALLED: "green",
    InstallState.UNINSTALLED: "dim",
    InstallState.PARTIAL: "yellow",
}

_CLEANLINESS_STYLES: "dict[Cleanliness, str]" = {
    Cleanliness.CLEAN: "green",
    Cleanliness.DIRTY: "yellow",
    Cleanliness.UNKNOWN: "red",
}
"""UNKNOWN is the loud one, not DIRTY.

A dirty lab is an ordinary lab with a command that fixes it; a row nobody could
read is the one an operator has to go and do something about before any of this
means anything.
"""

_CLEANLINESS_LABELS: "dict[CleanlinessKind, str]" = {
    CleanlinessKind.PROJECT: "products, coverage data, dev tools, staged files & staging",
    CleanlinessKind.TOOLCHAIN: "toolchain tools",
    CleanlinessKind.IMPAIRMENT: "impairments",
    CleanlinessKind.TUNNEL: "tunnels",
}
"""Section headings, in ``cleanup``'s own step order (the report's row order)."""

_CLEANLINESS_SUMMARY: "dict[Cleanliness, str]" = {
    Cleanliness.CLEAN: "lab is clean",
    Cleanliness.DIRTY: "lab is dirty — otto run cleanup takes it off",
    Cleanliness.UNKNOWN: "lab cleanliness is unknown — see the unknown rows above",
}
"""The aggregate, which has nowhere else to go.

The install aggregate rides out on the returned :class:`~otto.result.Result`
and the leaf renderer prints it; the cleanliness axis has no such carrier,
because it deliberately does not touch the exit code.
"""


async def render_status(report: "ProjectStatus", source: "OptionsSource") -> Result:
    """Print *report* and return the Result whose exit code IS the answer.

    THE EXIT CODE IS THE ANSWER, so a script branches on it without parsing
    the table: 0 fully installed, 1 fully uninstalled, 2 partial. ``--full``
    adds the lab's other axis -- what cleanup would still find -- and never
    touches the exit code, which keeps meaning install state alone.
    """
    from rich import print as rprint
    from rich.table import Table
    from rich.text import Text

    from ..console import id_column, literal_cell
    from . import orchestrator  # function-scope: the orchestrator imports this module's caller
    from .options import StatusOptions

    full = source.build(StatusOptions).full
    # A dependency-skipped project appears only in --full's scoping table.
    unusable = [
        (name, row) for name, row in report.scoping.items() if not row.usable and not row.skipped
    ]
    if report.projects or unusable:
        table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
        id_column(table, "project")
        table.add_column("state")
        for project_name, state in report.projects.items():
            table.add_row(literal_cell(project_name), f"[{_STATE_STYLES[state]}]{state.value}[/]")
        for project_name, row in unusable:
            # A ``Text``, not a markup string like the states above, because the
            # lab names and the patterns in this cell come from a settings file:
            # a '[' in one -- and a host_patterns entry like `[a-z]+` is a
            # character class -- would be read as markup and swallow the rest of
            # the row.
            table.add_row(literal_cell(project_name), Text(_skipped_cell(row), style="dim"))
        rprint(table)
    _print_out_of_date(report)
    if full:
        _print_scoping(report.scoping)
        _print_cleanliness(await orchestrator.cleanliness())
    return STATE_ANSWERS[report.overall]


def _print_out_of_date(report: "ProjectStatus") -> None:
    """Print one line per installed product that is out of date, in project order.

    A ``Text``, not markup, because host ids and product names come from the
    lab and the project. Prints nothing when no product is out of date, so the
    display of a current lab is unchanged.
    """
    from rich import print as rprint
    from rich.text import Text

    for stale in report.out_of_date.values():
        for entry in stale:
            rprint(Text(f"  {entry}: installed, out of date (run install to update)"))


def _skipped_cell(row: "ProjectScopeSummary") -> str:
    """Say why the walks left this project out, in the terms of the axis that failed.

    The display twin of the orchestrator's skip WARNING and of D3's abort
    message, and it splits on the same flag both of those do. A project the walks
    skipped is either EXCLUDED -- it declared labs and none of them was loaded,
    so the loaded labs are what it needs to see -- or applicable to a loaded
    lab and matching no host in it, where naming the labs would blame the one
    thing that is already right and hide the ``host_patterns`` that are not.

    Args:
        row: A skipped project's row (``usable`` False).

    Returns:
        The cell text, patterns and all.
    """
    if not row.applicable:
        return f"not applicable (labs: {_joined(row.loaded_labs)})"
    return f"no matching hosts (host_patterns: {_joined(row.host_patterns)})"


def _joined(names: "tuple[str, ...]") -> str:
    """Render a name list for a cell, spelling emptiness out rather than leaving a blank.

    An empty cell reads as a renderer that lost the value; ``(none)`` is the
    same phrasing the scoping errors use for the same fact.
    """
    return ", ".join(names) or "(none)"


def _print_scoping(scoping: "dict[str, ProjectScopeSummary]") -> None:
    """Print each project's fleet of interest -- the labs it applies to, the hosts it targets.

    ``--full`` only, and for the reason the cleanliness rows are: the answer a
    bare ``otto run status`` is asked is "are the products on?", and the
    resolved fleet is a second axis, not part of it.

    ONE ROW PER RESOLVED PROJECT, declared or not. An undeclared project is not
    skipped here: its verdict is the whole-lab fallback, so its row says every
    loaded lab and every host, which is the true answer to "which hosts does
    this project even mean" and the only way an operator can tell a project that
    narrowed nothing from a project that narrowed to everything by writing
    ``[".*"]``. A project the dependency pass skipped gets its row too, marked
    in a fourth cell: its declaration narrows the fleet even though no walk
    acts on it. The early return below is NOT a fallback rule -- it covers a
    genuinely empty mapping, which means nothing was RESOLVED (a library
    context, a run with no project roots), and an announced heading over an empty
    table reads as a renderer that lost its data.

    The hosts are the resolve-time universe. It is display data by
    construction (a walk re-derives membership live), which is exactly what
    makes it safe to print: this is the operator's answer to "which hosts does
    this project even mean", not a walk's answer to "which host next".
    """
    if not scoping:
        return
    from rich import print as rprint
    from rich.table import Table
    from rich.text import Text

    from ..console import id_column, literal_cell

    table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
    for column in ("project", "labs", "hosts"):
        id_column(table, column)
    table.add_column("skipped")
    for project_name, row in scoping.items():
        table.add_row(
            literal_cell(project_name),
            literal_cell(f"labs: {_joined(row.applicable_labs)}"),
            literal_cell(f"hosts: {_joined(row.universe)}"),
            Text("skipped (unmet dependencies)" if row.skipped else ""),
        )
    rprint("[bold]fleet of interest[/]")
    rprint(table)


def _print_cleanliness(report: "CleanlinessReport") -> None:
    """Print the cleanliness rows and their aggregate, in the status table's style."""
    from rich import print as rprint

    rprint(_cleanliness_table(report))
    rprint(f"[{_CLEANLINESS_STYLES[report.overall]}]{_CLEANLINESS_SUMMARY[report.overall]}[/]")


def _cleanliness_table(report: "CleanlinessReport") -> "Table":
    """Render the report as section / name / state rows.

    The section heading is printed on the row where the kind CHANGES, which
    needs no sorting: the report hands its rows back in cleanup's own step
    order and grouped by kind, and that grouping is part of its contract.

    THE STATE CELL IS A ``Text``, NOT A MARKUP STRING like the install table's
    above, and the difference is where the words come from. That table renders
    an enum otto owns; this one appends details that came off a device -- a
    ``tc`` error, an exception's repr -- and any ``[`` in one of those would be
    read as markup by the console and swallow the rest of the cell.
    """
    from rich.table import Table
    from rich.text import Text

    from ..console import id_column, literal_cell

    table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
    table.add_column("section")
    id_column(table, "name")
    table.add_column("state")
    heading = ""
    for item in report.items:
        label = _CLEANLINESS_LABELS[item.kind]
        cell = Text(item.state.value, style=_CLEANLINESS_STYLES[item.state])
        if item.detail:
            cell.append(f" — {item.detail}", style="dim")
        table.add_row("" if label == heading else label, literal_cell(item.name), cell)
        heading = label
    return table


_PHASES: dict[str, list[tuple[str, str, str]]] = {
    "install": [("stage", "stage", "products"), ("install", "install", "products")],
    "uninstall": [("uninstall", "uninstall", "products")],
    "install-tools": [("stage", "stage", "products"), ("install", "install", "products")],
    "uninstall-tools": [("remove tool", "uninstall", "dev_tools")],
    "cleanup": [("uninstall", "uninstall", "products"), ("remove tool", "uninstall", "dev_tools")],
}
"""The phases each previewed instruction prints, in the order its steps are listed.

Each phase is ``(label, plan attribute, HostPlan list)``: the label printed in
the step column, the :class:`~otto.host.product.ProductPlan` list its lines
come from, and the :class:`~otto.project.plan.HostPlan` list whose entries it
walks.
"""


def _step_rows(indent: str, columns: str, lines: "list[str]") -> list[str]:
    """Return one step's rows: *columns* heads the first, blanks of its width the rest.

    *lines* are the step's commands; a multi-line command keeps its extra
    lines in the blank columns.
    """
    pad = " " * len(columns)
    out: list[str] = []
    for line in lines:
        for physical in line.splitlines() or [""]:
            out.append(f"{indent}{pad if out else columns}  {physical}")
    return out


def _wave_lines(entries: "list[tuple[str, ProductPlanEntry]]", attr: str, indent: str) -> list[str]:
    """Return one step's lines: a row per ``(host id, entry)`` command line."""
    hosts = max((len(host_id) for host_id, _ in entries), default=0)
    names = max((len(entry.name) for _, entry in entries), default=0)
    out: list[str] = []
    for host_id, entry in entries:
        columns = f"{host_id:<{hosts}}  {entry.name:<{names}}"
        out += _step_rows(indent, columns, getattr(entry.plan, attr))
    return out


def _render_phases(name: str, project: "ProjectPlan", *, tools: bool = False) -> list[str]:
    """Render ``install`` and the product half of ``uninstall`` / ``cleanup`` as phases, with waves.

    The waves and their order are ``otto.host.waves.wave_sequence``'s,
    the one the wave runner walks. An install phase prints its stage step
    (every wave's products) before its first wave. A refusal
    (``ProjectPlan.refusal``) is the walk's own decision, made for the whole walk
    before any host is touched, so it is the only line printed: no phase, stage
    step, wave or dev-tool removal runs. *tools* (cleanup) adds each phase's ``remove tool`` step
    after its waves, inside the phase, the order ``_cleanup_hosts`` runs them.
    """
    from ..host.waves import wave_sequence

    install = name == "install"
    by_id = {host.host_id: host for host in project.hosts}
    out: list[str] = []
    if project.refusal is not None:
        index, sentence = project.refusal
        return [f"  refused (phase {index + 1}: {', '.join(project.phases[index])}): {sentence}"]
    for number, ids in enumerate(project.phases, 1):
        phase = [by_id[host_id] for host_id in ids]
        out.append(f"  phase {number}: {', '.join(ids)}")
        if install:
            everything = [(host.host_id, entry) for host in phase for entry in host.products]
            staged = _wave_lines(everything, "stage", "      ")
            if staged:
                out += ["    stage (every wave)", *staged]
        sequence = wave_sequence({host.host_id: host.products for host in phase}, install=install)
        for order, members in sequence:
            wave = [
                (host.host_id, entry)
                for host in phase
                for _, entry in members.get(host.host_id, [])
            ]
            verb = "install" if install else "uninstall"
            lines = _wave_lines(wave, verb, "      ")
            note = " (the only wave)" if len(sequence) == 1 else ""
            # A stage-only product (a copied binary) has no step here: say so, not a bare heading.
            empty = "" if lines else f": no {verb} step"
            out += [f"    wave {order}{note}{empty}", *lines]
        if tools:
            # Cleanup runs a phase whole: its products, then its dev tools, then the next phase.
            removals = [(host.host_id, entry) for host in phase for entry in host.dev_tools]
            if removals:
                out += ["    remove tool", *_wave_lines(removals, "uninstall", "      ")]
    return out


def render_plan(name: str, plans: "list[ProjectPlan]", tail: "list[TailStep] | None" = None) -> str:
    """Render :func:`~otto.project.plan.plan_instruction`'s answer as indented plain text.

    A plan is a step list, not a table. ``install`` and ``uninstall`` print
    each phase of the host walk (``phase N: hosts``) and, inside it, its waves
    (``otto.host.waves.wave_sequence``): ``install`` prints the phase's
    ``stage`` step for every wave's products before its first wave, and
    ``uninstall`` prints its waves highest order first. A walk the project's
    host classes refuse prints one ``refused`` line, naming its phase, and nothing else.
    ``cleanup`` prints each phase like ``uninstall`` and, still inside the
    phase, its hosts' dev tools (``remove tool``), as the run does.
    ``install-tools`` and ``uninstall-tools`` keep the
    per-host layout, each tool's two phases together for ``install-tools``, as
    :meth:`~otto.host.host.BaseHost.install_dev_tools` does. A project whose
    body is overridden has no phases and prints the per-host layout. Gaps
    close each project under ``not checked:``, project-level ones first. A gap
    that is true of the whole lab arrives under every project, so each fully
    rendered gap line prints once, at its first occurrence, and a project left
    with none prints no block. *tail*,
    :func:`~otto.project.plan.plan_lab_tail`'s steps, closes the plan under
    ``after every project``: per host, then the lab-wide steps.
    """
    phases = _PHASES[name]
    width = max(len(label) for label, _, _ in phases)
    seen: set[str] = set()
    out: list[str] = []
    for project in plans:
        out.append(project.project)
        wave_name = "install" if name == "install" else "uninstall"
        if project.phases:
            out += _render_phases(wave_name, project, tools=name == "cleanup")
        for host in () if project.phases else project.hosts:
            out.append(f"  {host.host_id}")
            names = max((len(entry.name) for entry in [*host.products, *host.dev_tools]), default=0)
            steps = (
                [(phase, entry) for entry in host.products for phase in phases]
                if name == "install-tools"
                else [(phase, entry) for phase in phases for entry in getattr(host, phase[2])]
            )
            for (label, attr, _), entry in steps:
                columns = f"{label:<{width}}  {entry.name:<{names}}"
                out += _step_rows("    ", columns, getattr(entry.plan, attr))
        gaps = list(project.gaps) + [
            f"{host.host_id}: {gap}" for host in project.hosts for gap in host.gaps
        ]
        fresh = [gap for gap in dict.fromkeys(gaps) if gap not in seen]
        seen.update(fresh)
        if fresh:
            out.append("  not checked:")
            out.extend(f"    {gap}" for gap in fresh)
    if tail:
        out += _render_tail(tail)
    return "\n".join(out)


def _render_tail(tail: "list[TailStep]") -> list[str]:
    """Render the lab-wide steps under one heading, grouped by host, the lab's own last."""
    width = max(len(step.label) for step in tail)
    out = ["after every project"]
    scope: object = object()  # matches no host id and not None, so the first step heads
    for step in tail:
        if step.host_id != scope:
            scope = step.host_id
            out.append(f"  {'lab' if scope is None else scope}")
        out.append(f"    {step.label:<{width}}  {step.line}")
    return out
