"""``otto reservation`` — helpers over the configured reservation backend.

Subcommands:

- ``otto reservation whoami`` — show the resolved identity and backend. Needs
  no lab: identity and backend come from project settings + root options.
- ``otto --lab LAB reservation check`` — run the reservation check and print a
  human-readable report. Useful as a pre-flight before a long ``otto test``.
  Loads the lab (which defines the required resources) lazily; never contacts
  a host.
- ``otto reservation release`` — give back the invoking identity's bookings
  (``--all``, ``--resource ID``, or the selected lab's requirement) through the
  backend's optional ``SupportsRelease`` capability.

The group is registered ``lab_free`` — ``check`` and the lab form of
``release`` are the subcommands that need lab *data*, and they pull the lab in
themselves via ``ensure_lab_context``.
"""

from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich import print as rprint
from rich.text import Text

from ..reservations.check import (
    MissingReservationError,
    ReservationBackendError,
    ReservationGate,
    announce_expiring,
)
from ..reservations.factory import build_reservation_gate
from .invoke import fail, reservation_unavailable_text

if TYPE_CHECKING:
    from ..reservations.protocol import Reservation

reservation_app = typer.Typer(
    name="reservation",
    no_args_is_help=True,
    help="Inspect, verify and release lab reservations.",
    context_settings={
        "help_option_names": ["-h", "--help"],
    },
)


@reservation_app.callback()
def reservation_callback(ctx: typer.Context) -> None:
    """Inspect, verify and release lab reservations.

    Reservation queries are informational and touch no remote host, so this
    command creates no per-invocation output directory.
    """
    if ctx.resilient_parsing:
        return


def _reservation_gate(ctx: typer.Context) -> ReservationGate | None:
    """Return the per-invocation reservation gate, resolving it lab-free if needed.

    Commands that already went through ``ensure_lab_context`` find the gate in
    ``ctx.meta``; the lab-free path (``whoami`` without ``--lab``) builds it
    here from project settings + root options — identity and backend never depend
    on the lab.
    """
    res = ctx.meta.get("otto_reservation")
    if res is not None:
        return res

    from .invoke import maybe_root_options

    opts = maybe_root_options(ctx)
    if opts is None:
        return None

    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..declared import get_projects

    try:
        gate = build_reservation_gate(
            projects=get_projects(),
            holder=opts.holder,
            skip_reservation_check=opts.skip_reservation_check,
            cwd_fallback=Path.cwd(),
        )
    except ReservationBackendError as e:
        rprint(reservation_unavailable_text(e, skip_hint=False))
        raise typer.Exit(1) from e
    ctx.meta["otto_reservation"] = gate
    return gate


@reservation_app.command()
def whoami(ctx: typer.Context) -> None:
    """Show the resolved reservation identity and backend (no lab required)."""
    res = _reservation_gate(ctx)
    if res is None or res.identity is None:
        rprint("[yellow]No identity resolved (did the top-level callback run?)[/yellow]")
        raise typer.Exit(1)
    info = res.identity_report()

    from ..labs.loader import LAB_SEPARATOR
    from .invoke import maybe_root_options

    opts = maybe_root_options(ctx)
    labs = LAB_SEPARATOR.join(opts.labs) if opts is not None and opts.labs else "<none>"
    rprint(
        Text.assemble(
            "username: ",
            (info.username, "bold"),
            f"\nsource:   {info.source}\nbackend:  {info.backend_name}\nlab:      {labs}",
        )
    )


@reservation_app.command()
def check(ctx: typer.Context) -> None:
    """Check the reservations the selected lab requires, and report.

    The lab is the one chosen with `otto --lab LAB reservation check` (or
    `OTTO_LAB`). The table lists every required resource with where it is
    declared (its level and owner) over the hosts in play, whose count the title
    states, and shows whether you hold each one.

    The backend is consulted only when something is actually required, so a
    backend outage cannot fail this check when nothing is required. The `none`
    backend is never queried; its rows read `n/a`.
    """
    # Developer note: the table lists every requirement with its origin -- the
    # slot, not just the string -- over the hosts in play (spec 2026-08-28
    # three-level-reservations §5). A `[project]` declaration that admits no
    # host in the loaded lab is `0 host(s) in play`: the table then holds the
    # lab-level rows and only those, and this command still reports rather than
    # refusing -- the fleet-shaped abort is a fleet WALK's, and this walks
    # nothing. The `"none"` backend answers no `held` verdict, so its rows read
    # `n/a`.
    # The group is lab_free (whoami needs no lab); check is the one subcommand
    # that does — the lab defines the required-resource list — so load it here,
    # the same loud way the preamble would. Still touches no remote host.
    if "otto_reservation" not in ctx.meta:
        from .invoke import ensure_lab_context, lab_context_refusals

        with lab_context_refusals():
            ensure_lab_context(ctx)

    res = ctx.meta.get("otto_reservation")
    if res is None or res.identity is None or (res.backend is None and res.backend_factory is None):
        rprint("[red]Reservation backend or identity not configured.[/red]")
        raise typer.Exit(1)

    from ..reservations.check import requirement_lab
    from ..run_context import get_context

    # The lab the gate itself reads: the hosts in play below already carry the
    # scope, so the requirement is read over them without judging it again.
    lab = requirement_lab(get_context())

    from rich import box
    from rich.table import Table

    from ..console import id_column, literal_cell

    # Function-scope: ``otto.cli.reservation`` is a budgeted import surface, and
    # the fleet accessor and rich's table machinery would otherwise be charged
    # to every ``otto reservation`` invocation, ``--help`` included.
    from ..fleet import get_hosts_in_play

    # The shared reservation reader, not ``admissible_ids`` directly: an empty
    # declared fleet is 0 hosts in play (a verdict, not a refusal), and the
    # built-in ``local`` host is never in play.
    in_play = get_hosts_in_play()
    report = res.report(lab, host_ids=in_play)

    if not report.rows:
        # No table: an empty bordered box says nothing. And no query was made.
        rprint("(this lab requires no reservation for the hosts in play)")
    else:
        table = Table(
            title=(
                f"reservations required by lab {lab.name} for {report.username} "
                f"({len(in_play)} host(s) in play)"
            ),
            box=box.ROUNDED,
        )
        id_column(table, "resource")
        table.add_column("level")
        id_column(table, "owner")
        table.add_column("held")
        for row in report.rows:
            # literal_cell(): identifiers are opaque to otto, and rich would read
            # 'rack[a]' as a style tag and drop it. "n/a" is the `none`
            # backend's absence of a verdict.
            if row.held is None:
                held_cell = "n/a"
            else:
                held_cell = "[green]yes[/green]" if row.held else "[red]no[/red]"
            table.add_row(literal_cell(row.resource), row.level, literal_cell(row.owner), held_cell)
        rprint(table)
        # After the table, before the verdict: a status report says everything
        # it knows. Not suppressed by -R, because this command's whole job is
        # reporting.
        announce_expiring(report=report)

    if not report.covered:
        fail(MissingReservationError.from_report(report))

    rprint("[green]OK — all required resources are reserved.[/green]")


@reservation_app.command()
def release(
    ctx: typer.Context,
    release_all: bool = typer.Option(
        False, "--all", help="Release every reservation you hold, in any lab."
    ),
    resource: list[str] | None = typer.Option(  # noqa: B008 — typer's option declaration
        None,
        "--resource",
        "-r",
        help="Release this resource identifier (repeatable).",
    ),
) -> None:
    """Release reservations you hold, through the configured backend.

    Name what to release in one of three ways: `--all` for everything you hold;
    `--resource ID` (repeatable) for exact identifiers; or neither, with a lab
    selected (`otto --lab LAB reservation release`), for the resources that lab
    requires over the hosts in play — the rows `check` lists.

    Only your own bookings are touched: the identity is the one `whoami` shows.
    A backend that cannot release says so and changes nothing.
    """
    from ..reservations.capability import UnsupportedCapabilityError
    from .invoke import maybe_root_options

    if release_all and resource:
        fail("--all and --resource name different things to release; give one of them.")

    wanted: set[str] | None
    if release_all:
        wanted = None
    elif resource:
        wanted = set(resource)
    else:
        opts = maybe_root_options(ctx)
        if opts is None or not opts.labs:
            fail(
                "Name what to release: --all, --resource ID, or a lab "
                "(otto --lab LAB reservation release)."
            )
        wanted = _lab_requirement(ctx)
        if not wanted:
            rprint("(this lab requires no reservation for the hosts in play; nothing to release)")
            return

    res = _reservation_gate(ctx)
    if res is None or res.identity is None:
        fail("Reservation backend or identity not configured.")

    try:
        released = res.release_reservations(resources=wanted)
    except UnsupportedCapabilityError as e:
        fail(e)
    except ReservationBackendError as e:
        rprint(reservation_unavailable_text(e, skip_hint=False))
        raise typer.Exit(1) from e

    _print_released(res.identity.username, released, wanted)


def _lab_requirement(ctx: typer.Context) -> set[str]:
    """Return the identifiers the selected lab requires over the hosts in play — `check`'s rows."""
    if "otto_reservation" not in ctx.meta:
        from .invoke import ensure_lab_context, lab_context_refusals

        with lab_context_refusals():
            ensure_lab_context(ctx)

    from ..fleet import get_hosts_in_play
    from ..reservations.check import required_resources, requirement_lab
    from ..run_context import get_context

    return required_resources(lab=requirement_lab(get_context()), host_ids=get_hosts_in_play())


def _print_released(username: str, released: "list[Reservation]", wanted: set[str] | None) -> None:
    """Report what was released for *username*, and what was asked for but not held."""
    from ..console import print_literal

    for resource in sorted({r.resource for r in released}):
        print_literal(f"released {resource} (held by {username})")
    unheld = sorted((wanted or set()) - {r.resource for r in released})
    for resource in unheld:
        print_literal(f"not held by {username}: {resource}")
    if not released:
        print_literal(f"Nothing released: {username} held none of it.")
    else:
        count = len({r.resource for r in released})
        print_literal(Text(f"Released {count} reservation(s) for {username}.", style="green"))
