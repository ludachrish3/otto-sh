"""``otto init`` — scaffold a new otto project, or check an existing one.

The doctor and the scaffolder are the :mod:`otto.init` library; this leaf
parses the flags, asks its questions before anything is written, renders the
library's reports, and prints the Next steps panel. See :doc:`/cli/init`.
"""

import dataclasses
import os
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from ..init.area_dirs import DEFAULT_EMBEDDED_GCOV_DIR, DEFAULT_KMODCOV_DIR

if TYPE_CHECKING:
    # Annotation-only: ``otto.cli.init`` sits on a budgeted CLI surface
    # (scripts/import_budget.py), so every real ``otto.init`` use below is a
    # function-local import, except the import-free ``area_dirs`` leaf above.
    from rich.console import RenderableType

    from ..config.declared_migrate import MigrationReport
    from ..config.user_settings import UserLabSourceWrite
    from ..init.config import InitConfig
    from ..init.doctor import DoctorReport
    from ..init.scaffolder import ScaffoldReport
    from ..inventory.view import InventoryView

_FLAGS = {
    "root": "--path",
    "name": "--name",
    "kmodcov_dir": "--kmodcov-dir",
    "embedded_gcov_dir": "--embedded-gcov-dir",
    "lab_source": "--lab-source",
}
"""Field-to-flag spelling for usage_error_from. No "areas": every area flag names a fixed area."""


async def init_command(  # noqa: PLR0913, PLR0917 — one parameter per init flag, by design
    ctx: typer.Context,
    all_areas: Annotated[
        bool, typer.Option("--all", help="Scaffold every missing area without prompting.")
    ] = False,
    schemas: Annotated[
        bool,
        typer.Option(
            "--schemas",
            help=(
                "Scaffold (or refresh, if present) the schemas area: .otto/schemas + editor wiring."
            ),
        ),
    ] = False,
    lab: Annotated[
        bool,
        typer.Option(
            "--lab", help="Scaffold the lab area (lab_data/lab.json + inventory.json + creds.json)."
        ),
    ] = False,
    inline_hosts: Annotated[
        bool,
        typer.Option(
            "--inline-hosts",
            help=(
                "Scaffold the lab area as one lab_data/lab.json (mode 0600) whose hosts carry "
                "their own address and creds: no inventory.json or creds.json, and the "
                "settings' \\[inventory] and \\[creds] tables commented out. Separate files "
                "are the preferred layout."
            ),
        ),
    ] = False,
    lab_source: Annotated[
        str,
        typer.Option(
            "--lab-source",
            metavar="NAME=PATH",
            help=(
                "Reference the user lab source NAME from ~/.otto/settings.toml instead of "
                "scaffolding example lab files, declaring it there as a json source reading "
                "PATH when the user file has no source NAME. A relative PATH is taken from "
                "the current directory."
            ),
        ),
    ] = "",
    tests: Annotated[
        bool,
        typer.Option(
            "--tests",
            help=(
                "Scaffold the tests area (example tests + conftest), plus the "
                "instructions area when missing: its init module declares the "
                "options the tests read."
            ),
        ),
    ] = False,
    instructions: Annotated[
        bool,
        typer.Option(
            "--instructions",
            help="Scaffold the instructions area (the init module, under the first libs dir).",
        ),
    ] = False,
    kmodcov: Annotated[
        bool,
        typer.Option(
            "--kmodcov",
            help=(
                "Scaffold (or refresh, if present) the kmodcov area: vendor the otto_kmodcov "
                "library, a comment showing its dev-tool entry, and a consumer starter."
            ),
        ),
    ] = False,
    kmodcov_dir: Annotated[
        str,
        typer.Option(
            "--kmodcov-dir",
            help="Where --kmodcov vendors the library (relative to the project root).",
        ),
    ] = DEFAULT_KMODCOV_DIR,
    embedded_gcov: Annotated[
        bool,
        typer.Option(
            "--embedded-gcov",
            help=(
                "Scaffold (or refresh, if present) the embedded-gcov area: write otto's "
                "embedded-gcov runtime patch, a consumer starter, and a commented "
                "\\[coverage.embedded] block."
            ),
        ),
    ] = False,
    embedded_gcov_dir: Annotated[
        str,
        typer.Option(
            "--embedded-gcov-dir",
            help="Where --embedded-gcov writes the patch (relative to the project root).",
        ),
    ] = DEFAULT_EMBEDDED_GCOV_DIR,
    name: Annotated[
        str,
        typer.Option("--name", help="Product name for settings.toml (default: directory name)."),
    ] = "",
    version: Annotated[
        str, typer.Option("--version", help="Product version for settings.toml.")
    ] = "0.1.0",
    path: Annotated[
        Path, typer.Option("--path", file_okay=False, help="Project root to operate on.")
    ] = Path(),
    migrate_declared: Annotated[
        bool,
        typer.Option(
            "--migrate-declared",
            help=(
                "Move \\[\\[products]] / \\[\\[dev_tools]] from .otto/settings.toml into "
                ".otto/products.jsonnet / dev_tools.jsonnet (.json where no Jsonnet binding is "
                "installed). Removed in otto 0.26.0."
            ),
        ),
    ] = False,
) -> None:
    """Scaffold a new otto project, or validate an existing one's setup.

    Registered as a bare-function loader (``"otto.cli.init:init_command"``);
    as a plain ``async def`` it runs under the full command lifecycle via the
    leaf-invoke wrapper's coroutine bridge (``cli/invoke._wrap_invoke``) —
    registration is the only opt-in.

    Registered ``dry_run_preview=True`` so ``-n --migrate-declared`` can show
    what it would write; every other ``-n`` run stops here, before anything
    is scaffolded or checked, as the dry-run seam stops a command that did
    not opt in (:func:`~otto.cli.invoke.stop_dry_run`).
    """
    from .invoke import dry_run_requested, stop_dry_run

    if migrate_declared:
        _migrate(ctx, path)
        return
    if dry_run_requested(ctx):
        # A plain `otto init -n` writes, prompts and checks nothing: it ends
        # as the seam ends a command that did not opt in, with the seam's own
        # --probe outcome.
        stop_dry_run(ctx)
    from ..init.doctor import check_project
    from ..init.errors import InitInputError
    from ..init.scaffolder import scaffold, scaffold_candidates
    from .invoke import usage_error_from

    requested = [
        area
        for area, on in (
            ("schemas", schemas),
            ("lab", lab),
            ("tests", tests),
            ("instructions", instructions),
            ("kmodcov", kmodcov),
            ("embedded-gcov", embedded_gcov),
        )
        if on
    ]
    interactive = not (all_areas or requested or inline_hosts)
    try:
        config = _config(
            path,
            inline_hosts=inline_hosts,
            lab_source=lab_source,
            name=name,
            version=version,
            kmodcov_dir=kmodcov_dir,
            embedded_gcov_dir=embedded_gcov_dir,
        )
        candidates = scaffold_candidates(
            config.root,
            requested=requested,
            all_areas=all_areas or interactive,
            inline_hosts=inline_hosts,
            user_lab_source=config.lab_source is not None,
        )
        if interactive:
            answers = await _ask(config, candidates, name_given=bool(name))
            config, candidates = answers.config, answers.areas
        user_entry = _declare_user_lab_source(config)
        report = scaffold(config, areas=candidates)
        catalog = _active_catalog(config.root)
        doctor = check_project(config.root, catalog=catalog)
    except InitInputError as e:
        raise usage_error_from(e, flags=_FLAGS) from e
    _print_lab_source(config, user_entry, settings_written="settings" in report.areas)
    _print_report(report, config.root)
    _print_doctor(doctor, config.root, scaffolded=set(report.areas))
    from rich import get_console

    console = get_console()
    steps = next_steps_panel(
        config.root,
        roots=os.environ.get(_ottopath_var(), ""),
        width=console.width,
        kmodcov_dir=config.kmodcov_dir,
        embedded_gcov_dir=config.embedded_gcov_dir,
        view=catalog,
        option_prefix=config.option_prefix,
    )
    console.print(steps.renderable, soft_wrap=steps.soft_wrap)
    if not doctor.ok:
        raise typer.Exit(code=1)


def _migrate(ctx: typer.Context, path: Path) -> None:
    """Run ``--migrate-declared`` on the project at *path*; under ``-n``, print what it would do.

    Every other flag but ``--path`` scaffolds, so one given beside it is a
    usage error. A refused or failed migration exits 1 naming the file
    (:func:`otto.config.declared_migrate.migrate` leaves ``settings.toml``
    as it was).
    """
    from ..config._typer import UsageError, given_names
    from ..config.declared_migrate import migrate
    from ..errors import OttoError
    from .invoke import dry_run_requested

    flags = {param.name: param.opts[0] for param in ctx.command.params if param.name}
    others = given_names(ctx, [n for n in flags if n not in ("path", "migrate_declared")])
    if others:
        given = ", ".join(sorted(flags[n] for n in others))
        raise UsageError(f"{flags['migrate_declared']} cannot be combined with {given}", ctx=ctx)

    dry_run = dry_run_requested(ctx)
    try:
        report = migrate(path, dry_run=dry_run)
    except (ValueError, OSError, OttoError) as e:
        from ..models.base import failure_reason
        from .invoke import fail

        fail(failure_reason(e), soft_wrap=True)
    _print_migration(report, dry_run=dry_run)


def _print_migration(report: "MigrationReport", *, dry_run: bool) -> None:
    """Say what the migration wrote, or under ``-n`` show each file and the settings diff.

    Echoed, not rendered: the file texts and the diff print exactly as they
    are, unwrapped, for a user to read or copy. A project with no array to
    move (already migrated) says so: nothing to do is not a failure.
    """
    if not report.written:
        typer.echo(f"nothing to migrate: {report.settings} has no [[products]] or [[dev_tools]]")
        return
    kind = "Jsonnet" if report.format == "jsonnet" else "JSON: no Jsonnet binding is installed"
    for seam, written in report.written.items():
        if dry_run:
            typer.echo(f"would write {written} ({kind}):")
            typer.echo(report.shown[seam], nl=False)
        else:
            typer.echo(f"wrote {written} ({kind})")
    if dry_run:
        typer.echo(f"would change {report.settings}:")
        typer.echo(report.settings_diff, nl=False)
        typer.echo("dry run: nothing was written")
    else:
        typer.echo(f"removed the arrays from {report.settings}")


def _active_catalog(root: Path) -> "InventoryView | None":
    """Return the active projects' inventory view when *root* is one of them, else ``None``.

    Membership is :func:`~otto.config.project.project_at`'s, the one
    predicate the doctor's templating rows use too. The doctor takes every
    name the project references but does not declare from this view
    (:func:`~otto.init.check_project`), lists and loads its templated labs
    through it, and the Next steps panel asks it which labs the project
    declares, so the whole command is one operation over one view. It is
    deferred (:func:`~otto.inventory.deferred_inventory_view`): building it
    reads and constructs nothing, so whatever a name's build raises is the
    doctor's to report.
    """
    from ..config.project import project_at
    from ..declared import get_projects
    from ..inventory.config import deferred_inventory_view

    projects = get_projects()
    if project_at(projects, root=root) is None:
        return None
    return deferred_inventory_view(projects=projects)


def _config(path: Path, *, inline_hosts: bool, lab_source: str, **kwargs: str) -> "InitConfig":
    from ..init.config import InitConfig, LabSourceArg

    return InitConfig.for_project(
        path,
        inline_hosts=inline_hosts,
        lab_source=LabSourceArg.parse(lab_source, cwd=Path.cwd()) if lab_source else None,
        **kwargs,
    )


def _declare_user_lab_source(config: "InitConfig") -> "UserLabSourceWrite | None":
    """Declare ``--lab-source``'s NAME in the user file unless it is; ``None`` without the flag.

    The user file's one editor refuses a file it cannot read, or a malformed
    ``[lab]`` table, with a :class:`ValueError` naming the file: the flag's
    usage error, raised before the project is scaffolded.
    """
    if config.lab_source is None:
        return None
    from ..config.user_settings import add_user_lab_source
    from ..init.errors import InitInputError

    try:
        return add_user_lab_source(name=config.lab_source.name, path=config.lab_source.path)
    except ValueError as e:
        raise InitInputError(str(e), field="lab_source") from e


def _print_lab_source(
    config: "InitConfig", entry: "UserLabSourceWrite | None", *, settings_written: bool
) -> None:
    """Say what ``--lab-source`` did to the user file, and the reference a kept settings needs."""
    if entry is None:
        return
    import json

    from rich import print as rprint
    from rich.text import Text

    from ..init.areas import lab_source_reference
    from ..init.settings_file import settings_path

    # Text, not markup: the paths and the TOML are printed literally.
    if entry.written:
        rprint(Text(f'wrote [[lab.sources]] name = "{entry.name}" to {entry.path}'))
    else:
        kept = f'{entry.path} already declares lab source "{entry.name}"'
        if entry.differs:
            rprint(
                Text(
                    f"{kept} reading {json.dumps(entry.declared_paths)}, "
                    f"not {json.dumps(entry.requested_paths)}; "
                    f"left alone: edit {entry.path} to change it"
                )
            )
        else:
            rprint(Text(f"{kept}; left alone"))
    settings = settings_path(config.root)
    if not settings_written and settings.is_file():
        rprint(Text(f"{settings} already exists; add this reference to it:"))
        rprint(Text(lab_source_reference(entry.name).rstrip("\n")))


@dataclasses.dataclass(frozen=True)
class _Answers:
    """The interactive run's answers: the config to scaffold with, and the chosen areas."""

    config: "InitConfig"
    areas: list[str]


async def _ask(config: "InitConfig", candidates: list[str], *, name_given: bool) -> _Answers:
    """Ask every question before anything is written.

    The product name and version only when settings will be scaffolded; then
    one confirmation per candidate, skipping an area a chosen one already
    pulls in (the library scaffolds it as a prerequisite). Each question goes
    through :func:`~otto.lifecycle.interruptible_prompt`, so it is on screen,
    after everything printed before it, when ``input()`` waits, and a Ctrl+C
    there ends the command before anything is written (#1003).
    """
    from ..init.scaffolder import scaffold_prerequisites
    from ..lifecycle import interruptible_prompt

    if "settings" in candidates:
        if name_given:
            name = config.name
        else:
            # str() pins what click already guarantees: with a str default and
            # no ``type=``, prompt returns str — but its declared return type is Any.
            name = str(
                await interruptible_prompt(typer.prompt, "Product name", default=config.root.name)
            )
        version = str(await interruptible_prompt(typer.prompt, "Version", default=config.version))
        config = dataclasses.replace(config, name=name, version=version)
    chosen: list[str] = []
    for area in candidates:
        if area in scaffold_prerequisites(root=config.root, areas=chosen):
            continue
        wanted = await interruptible_prompt(
            typer.confirm, f"Scaffold the {area} area?", default=True
        )
        if wanted:
            chosen.append(area)
    return _Answers(config, chosen)


def _shown(path: Path, root: Path) -> str:
    """*path* relative to *root* when inside it (a ``libs`` dir may not be)."""
    return str(path.relative_to(root)) if path.is_relative_to(root) else str(path)


def _print_report(report: "ScaffoldReport", root: Path) -> None:
    """Print each file the scaffolder touched, then its notices, verbatim."""
    for write in report.writes:
        typer.echo(f"{write.outcome} {_shown(write.path, root)}")
    for notice in report.notices:
        typer.echo(notice)


_STATUS = {
    "ok": "[green]✓[/green]",
    "failed": "[red]✗[/red]",
    "absent": "[yellow]not present[/yellow]",
    "blocked": "[yellow]blocked[/yellow]",
}
"""The verdict table's status cell for each doctor verdict state."""


def _print_doctor(doctor: "DoctorReport", root: Path, *, scaffolded: set[str]) -> None:
    """Render the verdict table, the inventory and creds labels, and the warnings.

    ``default``'s labels print as ``inventory:`` and ``creds:``, as before
    named inventories; each other inventory the doctor resolved gets its
    own ``inventory <name>:`` row, and a ``creds <name>:`` row when it has a
    store.
    """
    from rich import print as rprint
    from rich.markup import escape
    from rich.table import Table
    from rich.text import Text

    from ..host.inventory_ref import DEFAULT_INVENTORY

    table = Table(title=f"otto init — {root}", show_header=True)
    table.add_column("area")
    table.add_column("status")
    table.add_column("detail", overflow="fold")
    for verdict in doctor.verdicts:
        status = (
            "[green]scaffolded[/green]"
            if verdict.name in scaffolded and verdict.state == "ok"
            else _STATUS[verdict.state]
        )
        # escape(): a problem quotes pydantic (`[type=extra_forbidden, …]`) and
        # the author's own regexes — both tag-shaped, and both silently
        # swallowed by rich markup if handed over raw.
        table.add_row(verdict.name, status, escape("\n".join(verdict.problems) or verdict.detail))
    rprint(table)
    if doctor.inventory_label is not None:
        rprint(Text.assemble("inventory: ", doctor.inventory_label))
    if doctor.creds_label is not None:
        rprint(Text.assemble("creds:     ", doctor.creds_label))
    for named in doctor.inventories:
        if named.name == DEFAULT_INVENTORY:
            continue  # the two rows above
        heading = f"inventory {named.name}: "
        rprint(Text.assemble(heading, named.label))
        if named.creds_label is not None:
            # Padded to the inventory row's width, as "creds:" is under "inventory:".
            rprint(Text.assemble(f"creds {named.name}:".ljust(len(heading)), named.creds_label))
    if doctor.warnings:
        # Advisory only — printed after the verdict table, never folded into
        # it, and never part of the exit code.
        rprint("\n[bold yellow]Warnings[/bold yellow]")
        for warning in doctor.warnings:
            rprint(Text.assemble("  ", ("•", "yellow"), f" {warning}"))


_COMPLETION_SCRIPT = "~/.bash_completions/otto.sh"
"""Where typer's bash installer (``otto --install-completion``) writes the completion script."""

_BOX_PAD = 2
"""The boxed panel's horizontal padding, each side."""

_BOX_OVERHEAD = 2 * (1 + _BOX_PAD)
"""Columns the box takes from a line: a border and the padding, each side."""

_COMMAND_INDENT = 8
"""How far the copyable commands are indented under their heading."""

_PROSE_INDENT = 6
"""How far the panel's prose lines are indented under their heading."""

_PROSE_WIDTH = 80 - _BOX_OVERHEAD - _PROSE_INDENT
"""The widest wrapped prose line: what a boxed 80-column panel leaves after the prose indent."""


def _ottopath_var() -> str:
    from ..config.env import OTTOPATH_ENV_VAR

    return OTTOPATH_ENV_VAR


def _already_active(root: Path, roots: str) -> bool:
    """Return True when *roots* (an ``OTTOPATH`` value) already names *root*.

    Reads the value exactly as the loader does (:func:`~otto.utils.ottopath_entries`:
    ``~`` expanded, a relative entry joined to the cwd) and compares by
    :func:`~otto.utils.root_key`, so ``~/proj`` names ``$HOME/proj`` here too.
    """
    from ..utils import ottopath_entries, root_key

    key = root_key(str(root))
    return any(root_key(entry) == key for entry in ottopath_entries(roots))


@dataclasses.dataclass(frozen=True)
class _Line:
    """One line of the Next steps content; ``command`` marks a line a user copies."""

    text: str = ""
    style: str = ""
    indent: int = 0
    command: bool = False


@dataclasses.dataclass(frozen=True)
class NextSteps:
    """The Next steps block, ready to print: ``console.print(renderable, soft_wrap=soft_wrap)``.

    ``soft_wrap`` is True for the unboxed fallback, whose command lines must
    reach the terminal whole; the boxed panel prints with it off, so its
    prose wraps inside the box.
    """

    renderable: "RenderableType"
    soft_wrap: bool


def _next_steps_lines(
    root: Path,
    roots: str,
    kmodcov_dir: str,
    embedded_gcov_dir: str,
    *,
    view: "InventoryView | None",
    option_prefix: str,
) -> list[_Line]:
    export = [] if _already_active(root, roots) else [f"export {_ottopath_var()}={root}"]
    source = f"source {_COMPLETION_SCRIPT}"
    blank = _Line()

    def heading(text: str) -> _Line:
        return _Line(text, "bold")

    def sub(text: str) -> _Line:
        return _Line(text, "bold cyan", 3)

    def prose(*lines: str, style: str = "") -> list[_Line]:
        return [_Line(line, style, _PROSE_INDENT) for line in lines]

    def commands(*lines: str) -> list[_Line]:
        return [_Line(line, "green", _COMMAND_INDENT, command=True) for line in lines]

    import textwrap

    from ..init.next_steps import (
        PROBE_STEP_LEAD,
        USER_LAB_SOURCE_HINT,
        probe_step_command,
        references_user_lab_source,
        try_it_commands,
    )

    tried = try_it_commands(
        root,
        kmodcov_dir,
        embedded_gcov_dir,
        cwd=Path.cwd(),
        view=view,
        option_prefix=option_prefix,
    )
    try_it = [blank, heading("3. Try it:"), blank, *commands(*tried)] if tried else []
    probe = probe_step_command(root, view=view)
    probe_step = (
        [
            blank,
            heading(f"{4 if tried else 3}. Probe your hosts:"),
            blank,
            *prose(*textwrap.wrap(PROBE_STEP_LEAD, _PROSE_WIDTH)),
            blank,
            *commands(probe),
        ]
        if probe
        else []
    )
    bashrc = [
        "Step 1's `otto --install-completion` adds the `source` line to",
        "~/.bashrc, so completion needs nothing more there." + (" Add only:" if export else ""),
    ]
    return [
        heading("1. Activate otto in this shell:"),
        blank,
        *commands(*export, "otto --install-completion", source),
        blank,
        heading("2. Activate otto in future shells:"),
        blank,
        sub("~/.bashrc"),
        *prose(*bashrc),
        *([blank, *commands(*export)] if export else []),
        blank,
        sub("~/.profile  (if your login shell reads it instead of ~/.bashrc)"),
        *prose("Add both lines yourself:" if export else "Add this line yourself:"),
        blank,
        *commands(*export, source),
        blank,
        *prose(
            "Never put `otto --install-completion` itself in a startup file: it",
            "rewrites ~/.bashrc every time it runs.",
            style="yellow",
        ),
        # Before the numbered steps that follow, so each step's commands stay
        # together and a copyable command stays the panel's last line.
        *([] if references_user_lab_source(root) else [blank, *prose(USER_LAB_SOURCE_HINT)]),
        *try_it,
        *probe_step,
    ]


def next_steps_panel(
    root: Path,
    *,
    roots: str,
    width: int,
    kmodcov_dir: str | None = None,
    embedded_gcov_dir: str | None = None,
    view: "InventoryView | None" = None,
    option_prefix: str,
) -> NextSteps:
    """Build the Next steps block ``otto init`` prints last, for a *width*-column console.

    typer's bash installer writes ``~/.bash_completions/otto.sh`` and appends
    ``source '<that path>'`` to ``~/.bashrc`` once, so only the current shell
    needs a manual ``source``; it also rewrites ``~/.bashrc`` every time it
    runs, so it must never go in a startup file. The ``export`` lines are
    omitted when *roots* already names *root*. The "Try it" step lists only
    the commands *root* can run (:func:`otto.init.next_steps.try_it_commands`), and is left out
    when there are none; *kmodcov_dir* is where ``--kmodcov`` vendored the
    library and *embedded_gcov_dir* where ``--embedded-gcov`` wrote the patch
    (``None``: the default directory for each). When *root* declares the
    example lab, a last step asks for a probe of each Unix host once the lab
    names real ones (:func:`otto.init.next_steps.probe_step_command`).
    *view* is the active catalog ``otto init`` checked *root* with, through
    which a templated lab counts as declared; ``None`` outside one.
    *option_prefix* is the scaffold's prefix of this run's config, which
    names the sample instruction offered (``try_it_commands``).

    Boxed when every command fits inside the box. Otherwise the same lines
    print unboxed under a rule, soft-wrapped: rich folds or crops a line that
    is too long for a box, and a folded ``export`` line pasted line by line
    runs without error and sets the wrong value.
    """
    from rich.console import Group
    from rich.padding import Padding
    from rich.panel import Panel
    from rich.rule import Rule
    from rich.text import Text

    lines = _next_steps_lines(
        root,
        roots,
        DEFAULT_KMODCOV_DIR if kmodcov_dir is None else kmodcov_dir,
        DEFAULT_EMBEDDED_GCOV_DIR if embedded_gcov_dir is None else embedded_gcov_dir,
        view=view,
        option_prefix=option_prefix,
    )
    widest = max(len(line.text) for line in lines if line.command)
    if widest + _COMMAND_INDENT + _BOX_OVERHEAD <= width:
        body = [
            Padding(Text(line.text, style=line.style), (0, 0, 0, line.indent))
            if line.text
            else Text("")
            for line in lines
        ]
        panel = Panel(
            Group(*body),
            title="[bold]Next steps[/bold]",
            title_align="left",
            padding=(1, _BOX_PAD),
            expand=False,
        )
        return NextSteps(panel, soft_wrap=False)
    # Literal-space indents, no Padding: anything that lays a line out in a
    # fixed width crops it, soft_wrap or not.
    unboxed = [Text.assemble(" " * line.indent, (line.text, line.style)) for line in lines]
    rule = Rule("[bold]Next steps[/bold]", align="left")
    return NextSteps(Group(rule, Text(""), *unboxed), soft_wrap=True)
