"""``otto --list-products`` / ``--list-tools``: render the listing library's answer.

A thin layer: :mod:`otto.host.listing` decides what the rows are; this module
builds the Rich table and prints. Without ``--lab`` it shows what the projects
declare; with ``--lab`` it loads the lab the way ``otto lab show`` does (no
reservation gate, no output directory) and shows what each host gets. Neither
view contacts a host.

Imported function-scope from the root callback, so ``otto --help`` and every
other invocation never pay for it.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import typer

_TITLES = {"products": "products", "dev_tools": "dev tools"}


def _print_line(text: str) -> None:
    """Print one line literally, through ``otto.console.print_literal``."""
    from ..console import print_literal

    print_literal(text)


def print_no_lab_cue() -> None:
    """Say, dim on stderr, that no lab narrowed the listing."""
    from rich.console import Console
    from rich.text import Text

    Console(stderr=True).print(
        Text("no lab selected, showing every project; -l <lab> narrows", style="dim"),
        soft_wrap=True,
    )


def show_listing(ctx: "typer.Context", seam: str) -> None:
    """Print the *seam* listing (``"products"`` or ``"dev_tools"``) for this invocation.

    The lab view is chosen exactly when ``--lab`` was given; the declared view
    never demands one. Which projects show is
    :func:`otto.cli.invoke.listing_participation`'s answer in both views.
    """
    from rich import box
    from rich import print as rprint
    from rich.markup import escape
    from rich.table import Table

    from ..console import id_column, literal_cell
    from ..declared import get_projects
    from ..host import listing
    from .invoke import (
        fail_without_projects,
        listing_participation,
        scope_selection,
    )

    title = _TITLES[seam]
    # The install wave, as the install preview prints it.
    waved = listing.has_waves(seam)
    # The preamble gates the switches and the bootstrap world first.
    participation = listing_participation(ctx, get_projects())
    projects = participation.kept
    if scope_selection(ctx).labs:
        from ..run_context import get_context

        lab = get_context().lab
        result = listing.lab_rows(lab, projects, seam)
        table = Table(title=f"{title} in lab {escape(lab.name)}", box=box.ROUNDED)
        id_column(table, "name")
        table.add_column("kind")
        if waved:
            table.add_column("wave", justify="right")
        id_column(table, "variant")
        table.add_column("instrumented")
        install_dirs = listing.has_install_dirs(result.rows)
        for column in ("project", "hosts", "artifact", "stage dir"):
            id_column(table, column)
        if install_dirs:
            id_column(table, "install dir")
        for row in result.rows:
            table.add_row(
                literal_cell(row.name),
                escape(row.kind),
                *([row.wave] if waved else []),
                literal_cell(row.variant),
                escape(row.instrumented),
                literal_cell(row.project),
                literal_cell(", ".join(row.hosts)),
                literal_cell(row.artifact),
                literal_cell(row.stage_dir),
                *([literal_cell(row.install_dir)] if install_dirs else []),
            )
        rprint(table)
        if result.unused:
            _print_line("not used in this lab:")
            for entry in result.unused:
                _print_line(f"  {entry.name} ({entry.kind}, {entry.project}): {entry.reason}")
        return

    fail_without_projects(get_projects())
    table = Table(title=title, box=box.ROUNDED)
    id_column(table, "name")
    table.add_column("kind")
    if waved:
        table.add_column("wave", justify="right")
    id_column(table, "variant")
    table.add_column("instrumented")
    declared_rows = listing.declared_rows(projects, seam)
    install_dirs = listing.has_install_dirs(declared_rows)
    for column in ("project", "match", "artifact"):
        id_column(table, column)
    if install_dirs:
        id_column(table, "install dir")
    for declared in declared_rows:
        table.add_row(
            literal_cell(declared.name),
            escape(declared.kind),
            *([declared.wave] if waved else []),
            literal_cell(declared.variant),
            escape(declared.instrumented),
            literal_cell(declared.project),
            literal_cell(declared.match),
            literal_cell(declared.artifact),
            *([literal_cell(declared.install_dir)] if install_dirs else []),
        )
    rprint(table)
    for note in listing.provider_notes(projects, seam):
        _print_line(note)
