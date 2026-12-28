"""``otto link`` — inspect and impair the lab's static links (spec §9/§10).

Thin consumer of the ``otto.link`` library API. Reservation-group shaped
(Typer group + callback + command leaves), like ``otto tunnel``. Runs no
per-invocation output dir. Every decision (direction mapping, merge,
refusals) lives in the library — this module only parses CLI strings via the
``otto.link`` parsers, calls the library, and renders the result.
"""

from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich import get_console
from rich import print as rprint

from ..config.completion_cache import collect_link_ids
from ..link.model import Way
from ..link.params import ImpairmentParams, Selector, parse_percent, parse_rate, parse_time_ms
from ..link.placement import FlowDirection, seen_from_placed
from .completers import completion_source, lab_scoped_host_ids, selected_lab_names
from .invoke import EMPTY_SCOPE_ATTR, fail, print_check_dry_run, print_dry_run_plan, print_error

if TYPE_CHECKING:
    from rich.text import Text

    from ..link.check import LinkCheckReport
    from ..link.manage import DirectionState, ImpairReport, LinkState, RepairReport

link_app = typer.Typer(
    name="link",
    help="Inspect and impair the lab's static links.",
    no_args_is_help=True,
    context_settings={
        "help_option_names": ["-h", "--help"],
    },
)


@link_app.callback()
def link_callback(ctx: typer.Context) -> None:
    """Manage static links. Impair/repair touch hosts but create no output dir."""
    if ctx.resilient_parsing:
        return


@completion_source(kind="payload", key="links", lab_scoped=True, sort=True)
def _link_completer(ctx: typer.Context, incomplete: str) -> list[str]:
    """Offer the selected lab's declared links, matching what dispatch loads.

    Dispatch resolves through ``get_lab()``, which honours ``-l``/``--lab``/
    ``OTTO_LAB``, and a lab holds only the links touching its own hosts. So
    the completer scopes the same way — via the cached per-lab host map, the
    same source ``otto host <TAB>`` uses — rather than offering every lab
    file's links and letting ``find_link`` refuse most of them. A scoped
    source's link is offered only under a selected lab inside its scope: the
    one relevance decision, ``otto.link.derive.link_attaches``.
    """
    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..declared import get_projects

    try:
        labs = selected_lab_names(ctx)
        loaded_ids = set(lab_scoped_host_ids(ctx)) if labs else None
        selection = frozenset(labs) if labs else None
        ids = collect_link_ids(get_projects(), loaded_ids=loaded_ids, selection=selection)
    except Exception:  # noqa: BLE001 — completion never crashes the shell
        ids = []
    return sorted(i for i in ids if i.startswith(incomplete))


def _parse_params(given: dict[str, str | None]) -> ImpairmentParams:
    """Parse the given ``--<param>`` strings into :class:`ImpairmentParams`.

    Unset (``None``) options are simply omitted, so ``impair_link`` merges
    only what was actually given over whatever is already applied.
    """
    kwargs: dict[str, float | str] = {}
    if given["--delay"] is not None:
        kwargs["delay_ms"] = parse_time_ms(text=given["--delay"], option="--delay")
    if given["--jitter"] is not None:
        kwargs["jitter_ms"] = parse_time_ms(text=given["--jitter"], option="--jitter")
    if given["--loss"] is not None:
        kwargs["loss_pct"] = parse_percent(text=given["--loss"], option="--loss")
    if given["--corrupt"] is not None:
        kwargs["corrupt_pct"] = parse_percent(text=given["--corrupt"], option="--corrupt")
    if given["--duplicate"] is not None:
        kwargs["duplicate_pct"] = parse_percent(text=given["--duplicate"], option="--duplicate")
    if given["--reorder"] is not None:
        kwargs["reorder_pct"] = parse_percent(text=given["--reorder"], option="--reorder")
    if given["--rate"] is not None:
        kwargs["rate"] = parse_rate(text=given["--rate"])
    return ImpairmentParams(**kwargs)  # ty: ignore[invalid-argument-type]


def _row(text: "str | Text") -> None:
    """Print one detail row literally, through ``otto.console.print_literal``.

    Shared by ``list``'s rows and the ``--dry-run`` plan rows below: every
    field on them is user-supplied lab data (a link name, a host id, a netdev)
    or a shell command built from it.
    """
    from ..console import print_literal

    print_literal(text)


def _print_impair_report(report: "ImpairReport") -> None:
    from rich.text import Text

    if report.plan is not None:
        # A dry run applied nothing, so there is nothing for the loop below to
        # render — and `applied` being empty is exactly why the preview cannot
        # be left to it.
        print_dry_run_plan(report.link_id, report.plan.would, report.plan.unchecked)
        return
    for applied in report.applied:
        placement = applied.placement
        desc = applied.params.describe() or "cleared"
        if applied.selector is not None:
            desc = f"{applied.selector.describe()} {desc}"
        _row(
            Text.assemble(
                ("impaired", "green"),
                f" {report.link_id} {placement.direction.value} on {placement.describe()}: {desc}",
            )
        )
        if applied.exempt:
            _row(f"  exempt on {placement.describe()}: {', '.join(applied.exempt)}")


@link_app.command()
async def impair(  # noqa: PLR0913 — CLI command params
    link: str = typer.Argument(..., help="Link id or name.", autocompletion=_link_completer),
    *,
    delay: str | None = typer.Option(
        None, "--delay", help="Delay: bare number = ms, or an explicit us/ms/s suffix."
    ),
    jitter: str | None = typer.Option(
        None, "--jitter", help="Jitter (requires a delay, given now or already applied)."
    ),
    loss: str | None = typer.Option(
        None, "--loss", help="Packet loss: bare number = percent, or a % suffix."
    ),
    rate: str | None = typer.Option(
        None, "--rate", help="Rate limit; an explicit tc unit is required (e.g. 10mbit)."
    ),
    corrupt: str | None = typer.Option(
        None, "--corrupt", help="Corruption: bare number = percent, or a % suffix."
    ),
    duplicate: str | None = typer.Option(
        None, "--duplicate", help="Duplication: bare number = percent, or a % suffix."
    ),
    reorder: str | None = typer.Option(
        None, "--reorder", help="Reorder (requires a delay, given now or already applied)."
    ),
    from_host: str | None = typer.Option(
        None, "--from", help="Narrow to the direction originating at this host (both by default)."
    ),
    expire: int | None = typer.Option(
        None, "--expire", min=1, help="Auto-clear this impairment after N seconds."
    ),
    port: str | None = typer.Option(
        None,
        "--port",
        help=(
            "Scope to one port or a START:END range "
            "(matches source OR dest unless --side; see the guide)."
        ),
    ),
    proto: str | None = typer.Option(
        None, "--proto", help="With --port: narrow to tcp or udp (default: both)."
    ),
    side: str | None = typer.Option(
        None, "--side", help="With --port: match only the dst or src port (default: either)."
    ),
) -> None:
    """Impair a static link (merge-read-modify-replace, verified)."""
    from ..fleet import get_lab

    given: dict[str, str | None] = {
        "--delay": delay,
        "--jitter": jitter,
        "--loss": loss,
        "--rate": rate,
        "--corrupt": corrupt,
        "--duplicate": duplicate,
        "--reorder": reorder,
    }
    # Usage errors are deliberately kept OUT of the try/except below: typer's
    # vendored click fork makes `typer.Exit` a `RuntimeError` subclass, so
    # raising them inside a try guarded by `except (ValueError, RuntimeError)`
    # would get them re-wrapped as a spurious error message instead of exiting
    # clean.
    try:
        params = _parse_params(given)
    except ValueError as e:
        fail(e, 2)
    if all(v is None for v in given.values()):
        rprint("[red]impair needs at least one parameter option (--delay/--loss/--rate/...).[/red]")
        raise typer.Exit(2)
    for flag, value in (("--proto", proto), ("--side", side)):
        if value is not None and port is None:
            fail(f"{flag} needs --port.", 2)
    selector: Selector | None = None
    if port is not None:
        try:
            selector = Selector.parse(port_text=port, proto=proto, side=side)
        except ValueError as e:
            fail(e, 2)
    from ..link.manage import impair_link

    lab = get_lab()
    try:
        report = await impair_link(
            lab, ident=link, params=params, from_host=from_host, expire=expire, selector=selector
        )
    except (ValueError, RuntimeError) as e:
        # soft_wrap=True: a refusal can hold the exact `otto link repair` line to
        # paste. Folded after the link's name, its first line repairs the whole link.
        fail(e, soft_wrap=True)
    _print_impair_report(report)


def _print_repair_report(report: "RepairReport") -> None:
    from rich.text import Text

    if report.plan is not None:
        # Never the line below under a dry run: `cleared (nothing to clear),
        # timers cancelled 0` is three claims and none of them was measured.
        print_dry_run_plan(report.link_id, report.plan.would, report.plan.unchecked)
        return
    cleared = ", ".join(p.describe() for p in report.cleared)
    # "partially repaired", not a green "repaired" with a warning under it: the
    # headline is the part an operator reads, and a repair that could not look
    # at one end has not repaired the link.
    partial = report.unreachable or report.unresolved
    headline = ("partially repaired", "yellow") if partial else ("repaired", "green")
    _row(
        Text.assemble(
            headline,
            f" {report.link_id}: cleared {cleared or '(nothing to clear)'}, "
            f"timers cancelled {report.timers_cancelled}",
        )
    )
    for entry in report.unreachable:
        print_error(f"  could not reach {entry}", soft_wrap=True)
    for entry in report.unresolved:
        print_error(f"  not placed: {entry}", soft_wrap=True)


@link_app.command()
async def repair(
    link: str | None = typer.Argument(
        None, help="Link id or name.", autocompletion=_link_completer
    ),
    all_: bool = typer.Option(
        False,
        "--all",
        help=(
            "Repair every static link and clear every impairment with otto's mark on the lab's "
            "netem_capable hosts, also one no link places."
        ),
    ),
    port: str | None = typer.Option(
        None,
        "--port",
        help="Repair only this port/range's scoped impairment (single link only).",
    ),
    proto: str | None = typer.Option(
        None, "--proto", help="With --port: narrow to tcp or udp (default: both)."
    ),
    side: str | None = typer.Option(
        None, "--side", help="With --port: match only the dst or src port (default: either)."
    ),
) -> None:
    """Clear a link's impairments and cancel its timers, or every one of otto's with --all."""
    from rich.text import Text

    from ..run_context import get_context

    # This usage-error exit is deliberately kept OUT of the try/except below,
    # for the same typer.Exit-is-a-RuntimeError reason as `impair` above.
    if bool(link) == bool(all_):
        rprint("[red]give a link id/name, or --all (not both).[/red]")
        raise typer.Exit(2)
    for flag, value in (("--proto", proto), ("--side", side)):
        if value is not None and port is None:
            fail(f"{flag} needs --port.", 2)
    if all_ and port is not None:
        rprint("[red]--port repairs one selector on one link; it cannot combine with --all.[/red]")
        raise typer.Exit(2)
    selector: Selector | None = None
    if port is not None:
        try:
            selector = Selector.parse(port_text=port, proto=proto, side=side)
        except ValueError as e:
            fail(e, 2)
    # The whole lab: an impairment otto placed stays clearable from here after
    # its link's hosts leave the run's scope.
    from ..link.manage import describe_out_of_scope, repair_all, repair_link

    lab = get_context().unscoped.lab
    if all_:
        sweep = await repair_all(lab=lab)
        if sweep.dry_run:
            # On `sweep.dry_run`, NOT on `sweep.planned` being non-empty: a lab
            # whose links are all structurally refused (every hop edge to the
            # local host is)
            # previews nothing, and keying off the previews would print
            # `repaired 0 link(s)` — true, mute, and byte-identical to a real
            # sweep. `repaired` is empty here by construction.
            for planned in sweep.planned:
                _print_repair_report(planned)
            rprint(
                Text.assemble(
                    ("dry run", "cyan"),
                    f" — previewed {len(sweep.planned)} link(s); "
                    "nothing was read and nothing was changed",
                )
            )
        else:
            rprint(Text.assemble(("repaired", "green"), f" {len(sweep.repaired)} link(s)"))
            for interface in sweep.interfaces:
                _row(f"  removed what otto had left on {interface}")
        if sweep.skipped:
            # Named, and deliberately BEFORE the failures block so it prints
            # even on the success path: a skip used to be a silent `continue`,
            # so a link carrying a foreign qdisc made `repair --all` report
            # "repaired 0 link(s)" and exit 0 with nothing said about it.
            # Exit code unchanged — declining a link otto never impaired is
            # not a failure.
            # An interface the sweep left where no link places is among them,
            # and a host that cannot list its devices.
            skipped = f" {len(sweep.skipped)} link(s), interface(s) or host(s):"
            rprint(Text.assemble(("skipped", "yellow"), skipped))
            for skip in sweep.skipped:
                print_error(f"  {skip}", soft_wrap=True)
        if sweep.out_of_scope:
            # A decline, like a skip: the loaded ends were cleared, and the
            # other end is on a host this lab scope does not load.
            rprint(
                Text.assemble(
                    ("outside this lab scope", "yellow"), f" {len(sweep.out_of_scope)} link(s):"
                )
            )
            for entry in sweep.out_of_scope:
                print_error(f"  {describe_out_of_scope(entry)}", soft_wrap=True)
        if sweep.failures:
            rprint("[red]failures:[/red]")
            for failure in sweep.failures:
                print_error(f"  {failure}", soft_wrap=True)
            raise typer.Exit(1)
        return
    try:
        report = await repair_link(lab, ident=link or "", selector=selector)
    except (ValueError, RuntimeError) as e:
        # soft_wrap=True: as in `impair`, it can hold a repair line to paste.
        fail(e, soft_wrap=True)
    _print_repair_report(report)
    if report.unreachable or report.unresolved:
        # Outside the try above on purpose: `typer.Exit` subclasses
        # `RuntimeError` under typer's vendored click fork, so raising it inside
        # would be re-wrapped as a spurious error message instead of exiting.
        raise typer.Exit(1)


# A recovery verb: it clears impairments lab-wide, so it runs when no host is in play.
setattr(repair, EMPTY_SCOPE_ATTR, True)


def _dir_text(state: "LinkState", direction: FlowDirection) -> str:
    dstate: DirectionState | None = state.by_direction.get(direction)
    if dstate is None:
        # Four ways to have no shape, and they are not the same news:
        # "not read" nobody was ASKED (--dry-run), "!" this direction's host
        # answered and the read failed (the message is on its own row below),
        # "?" nobody answered, "-" never read.
        #
        # `not_measured` is consulted FIRST because it is the strongest claim
        # and the only one that is link-wide-by-construction; the other three
        # describe an attempt, and under it there was none. It is also spelled
        # in words rather than given a fourth glyph: "-" is already overloaded
        # (this branch's "never read" and, below, a CLEAN placement), and that
        # overload is exactly how a dry run used to report every endpoint-mode
        # link as unimpaired.
        #
        # read_errors is consulted before `unreachable` and per direction —
        # `unreachable` is link-wide, so on a link with one endpoint down and
        # the other's tc broken it would otherwise claim "?" for both cells.
        if state.not_measured:
            return "not read"
        if direction in state.unresolved:
            # Not "-": an end no route places is unknown, never clean.
            return "unknown"
        if direction in state.read_errors:
            return "!"
        return "?" if state.unreachable else "-"
    return _shape_text(dstate)


def _shape_text(dstate: "DirectionState") -> str:
    """Say what was read in one direction."""
    if dstate.unsupported:
        return "not supported by the host's impairer"
    if dstate.lost:
        return "everything is lost"
    if dstate.foreign and dstate.placement is not None and dstate.placement.way is Way.IN:
        return "foreign ingress hook or qdisc — not otto's"
    if dstate.foreign:
        return "foreign qdisc — not otto's"
    if dstate.scoped:
        return f"port-scoped ({len(dstate.scoped)})"
    if dstate.whole is not None:
        return dstate.whole.describe()
    if dstate.leftover:
        removes = "" if dstate.kept else " (repair removes it)"
        return f"not impaired, but an ifb device of otto's was left{removes}"
    return "-"


def _read_error_rows(state: "LinkState") -> list[str]:
    """One row per DISTINCT read failure, naming the directions it hit.

    Deduped by message, not printed per direction: the whole-link failure
    path (placement resolution itself failed, so neither direction has a
    shape) records the same message under both keys, and these are full
    sentences naming a host and a command — the `refusal` row above avoids
    printing one twice for exactly this reason.
    """
    by_message: dict[str, list[str]] = {}
    for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A):
        message = state.read_errors.get(direction)
        if message is not None:
            by_message.setdefault(message, []).append(direction.value)
    return [f"  read failed ({', '.join(dirs)}): {msg}" for msg, dirs in by_message.items()]


def _exempt_rows(state: "LinkState") -> list[str]:
    """One indented row per direction whose tree keeps traffic unimpaired, a->b first."""
    rows: list[str] = []
    for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A):
        dstate = state.by_direction.get(direction)
        if dstate is None or not dstate.exempt or dstate.placement is None:
            continue
        where = dstate.placement.describe()
        rows.append(f"  {direction.value} exempt on {where}: {', '.join(dstate.exempt)}")
    return rows


def _end_text(state: "LinkState", direction: FlowDirection) -> str:
    """Name *direction*'s origin end: ``host@interface``, its routed netdev, or ``host@-``.

    The routed netdev is on the end a direction is placed on, which is the
    other direction's origin when the end receives it.
    """
    end = state.link.a if direction is FlowDirection.A_TO_B else state.link.b
    if end.interface is not None:
        return f"{end.host}@{end.interface}"
    for placed, dstate in state.by_direction.items():
        placement = dstate.placement if dstate is not None else None
        if placement is None or not placement.resolved:
            continue
        if seen_from_placed(placed, placement.way) is direction:
            return f"{end.host}@{placement.netdev} (resolved)"
    return f"{end.host}@-"


def _received_rows(state: "LinkState") -> list[str]:
    """One row per direction impaired where it is received, naming the interface.

    With why otto's device has to stay there, or why all it receives is lost, when it is so.
    """
    rows: list[str] = []
    for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A):
        dstate = state.by_direction.get(direction)
        if dstate is not None and dstate.placement is not None and dstate.placement.way is Way.IN:
            why = f"; {dstate.lost}" if dstate.lost else ""
            if dstate.kept:  # it says a loss too
                why = f"; otto's ifb device stays there: {dstate.kept}"
            rows.append(f"  {direction.value} placed on {dstate.placement.describe()}{why}")
    return rows


def _unresolved_rows(state: "LinkState") -> list[str]:
    """One row per end no route places, a->b first."""
    return [
        f"  not placed ({direction.value}): {state.unresolved[direction]}"
        for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A)
        if direction in state.unresolved
    ]


def _selector_rows(state: "LinkState") -> list[str]:
    """One indented row per selector, a->b first, sorted by (port, last, proto, side)."""
    rows: list[str] = []
    for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A):
        dstate = state.by_direction.get(direction)
        if dstate is None or not dstate.scoped:
            continue
        rows.extend(
            f"  {direction.value}  {sel.describe()}  {params.describe()}"
            for sel, params in sorted(
                dstate.scoped.items(),
                key=lambda kv: (kv[0].port, kv[0].last, kv[0].proto or "", kv[0].side or ""),
            )
        )
    return rows


@link_app.command(name="list")
async def list_links() -> None:
    """List every static link's impairment state, and otto's impairments that no link places."""
    from rich.text import Text

    from ..fleet import get_lab
    from ..link.manage import read_link_states, unaccounted_sites

    lab = get_lab()
    states = await read_link_states(lab)
    for state in states:
        link = state.link
        via = link.impair or "-"
        if state.impairable:
            a_text = _dir_text(state, FlowDirection.A_TO_B)
            b_text = _dir_text(state, FlowDirection.B_TO_A)
        else:
            a_text = b_text = "n/a"
        # markup=False, not escape(): NOTHING on these rows is otto markup —
        # every field is a link name, a host id or a netdev, all user-supplied
        # and none validated against `[`. Rich would read `eth0[dataplane]` as
        # a style tag and print `eth0`, naming an interface that does not
        # exist. Same hazard as 1fbef92c, one column over; disabling the
        # parser is total where remembering to escape each field is not.
        # soft_wrap=True: rich's global console otherwise wraps at its
        # detected width (80 cols under CliRunner/no-tty, since COLUMNS isn't
        # set in CI) — long link ids/selector rows would get mangled
        # mid-line without it.
        _row(
            f"{link.id}  {_end_text(state, FlowDirection.A_TO_B)} <-> "
            f"{_end_text(state, FlowDirection.B_TO_A)}  via {via}  "
            f"a->b: {a_text}  b->a: {b_text}"
        )
        if state.refusal:
            # Once, on its own row, rather than in both direction cells: every
            # implicit link lands here, so on a lab that declares no links this
            # was the whole table saying only "n/a" — and the live refusals
            # (an in-path middlebox with no facing interface) are full
            # sentences that would be printed twice on one line.
            _row(f"  not impairable: {state.refusal}")
        for row in _received_rows(state):
            _row(row)
        for row in _unresolved_rows(state):
            _row(row)
        for row in _read_error_rows(state):
            # Same treatment as `refusal`, and for the same reason: each is a
            # full sentence naming a host and a command, not a table cell.
            _row(row)
        for row in _selector_rows(state):
            _row(row)
        for row in _exempt_rows(state):
            _row(row)
    for site in await unaccounted_sites(lab, states):
        # A route that moved since impair, an edited lab, or somebody else's
        # otto: what they leave only `repair --all` finds.
        _row(site.describe())
    unreachable_ids = sorted(state.link.id for state in states if state.unreachable)
    if unreachable_ids:
        # The emphasis is otto's own, so it is a styled span; the ids stay
        # literal (no markup, no emoji), like every `_row`.
        _row(
            Text.assemble(
                ("partial scan", "yellow bold"),
                " — could not fully read: ",
                ", ".join(unreachable_ids),
            )
        )
    read_failed_ids = sorted(state.link.id for state in states if state.read_failed)
    if read_failed_ids:
        # A SECOND summary line, not a widening of the one above: these hosts
        # answered. Folding them into "could not fully read" is what sent an
        # operator to check the network for a link whose host simply has no
        # working tc.
        _row(
            Text.assemble(
                ("read failed", "yellow bold"),
                " — host reachable, read command failed: ",
                ", ".join(read_failed_ids),
            )
        )
    if any(state.not_measured for state in states):
        # A THIRD summary line, and the one that has to say what the cells
        # cannot: the rest of every row above is lab data, which a dry run
        # reads perfectly well, so a reader skimming host/interface/via sees a
        # table that looks fully populated. Says the consequence, not just the
        # cause: the guard on each interface is the part an operator would
        # otherwise assume `list` had read for them.
        get_console().print(
            "[cyan bold]dry run[/cyan bold] — no device was contacted, so no link's "
            "impairment state was read; which traffic each interface keeps unimpaired "
            "was not worked out either",
            soft_wrap=True,
        )


def _parse_features(given: str | None) -> list[str] | None:
    """Split ``--feature``'s comma-separated text into a list, or ``None`` when unset.

    Stripped and emptied entries are dropped so ``--feature "delay, "`` does
    not hand ``check_link`` a spurious ``""`` to reject as an unknown feature.
    """
    if given is None:
        return None
    return [f.strip() for f in given.split(",") if f.strip()]


@link_app.command()
async def check(
    link: str = typer.Argument(..., help="Link id or name.", autocompletion=_link_completer),
    *,
    live: bool = typer.Option(
        False, "--live", help="Also run a short real impair/measure/repair cycle on the link."
    ),
    feature: str | None = typer.Option(
        None, "--feature", help="Comma-separated features to check (read-back always runs)."
    ),
    from_host: str | None = typer.Option(
        None, "--from", help="Check only the direction originating at this host."
    ),
    # `Path | None` isn't ruff B008-immutable like the options above; `Annotated`
    # is the established escape (see `otto.cli.init`'s `--path`).
    report: Annotated[
        Path | None,
        typer.Option("--report", help="Also write the full result as JSON to this path."),
    ] = None,
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show every probe's raw output."),
) -> None:
    """Survey this link's hosts' netem support (sandbox pass; --live adds the real link)."""
    # Deferred, not module-scope: `check_link` pulls in `otto.link.check`
    # (fingerprint/probe/judge/sandbox machinery) and, through it,
    # `otto.check.*`. A module-level import would make `otto.cli.link` —
    # and so every `otto --help` subcommand-group walk — pay for that whole
    # tree on every invocation, not just on `otto link check`. Same pattern
    # as `otto.cli.monitor`'s command bodies. `requested_features` lives in
    # the same module as `check_link`, so it is deferred for the same reason.
    from ..check.render import render_sections
    from ..check.report import report_to_json
    from ..fleet import get_lab
    from ..host.host import is_dry_run
    from ..link.check import check_link, link_sections, requested_features

    def write_report(result_: "LinkCheckReport") -> None:
        """``--report PATH`` → write the JSON *result_* there, or do nothing.

        Never under a dry run, whatever the result: a dry run measured
        nothing, and that includes a REFUSED link, whose result is built
        before the dry-run plan and so reaches the refusal branch below
        without one. It says why instead of going silent.
        """
        if report is None:
            return
        if result_.dry_run_plan or is_dry_run():
            _row("no report was written — a dry run measures nothing")
            return
        try:
            report.write_text(report_to_json(result_, kind="link"))
        except OSError as e:
            # soft_wrap=True: the path is a token the reader copies, same
            # reasoning as this module's `_row` helper.
            fail(f"cannot write report {report}: {e}", soft_wrap=True)
        _row(f"report: {report}")

    features = _parse_features(feature)
    if feature is not None and not features:
        fail("--feature named no features", 2)
    # `requested_features` (an unknown `--feature` name) is a usage error (2),
    # validated on its own and BEFORE calling `check_link` — never folded into
    # the broader try below. `check_link` itself still raises `ValueError` for
    # everything else it validates (an unknown link, `--from` host or lab
    # host): that is the command's own RESULT, not a usage error, exactly like
    # `impair`/`repair`'s `except (ValueError, RuntimeError) as e: fail(e)`.
    try:
        requested_features(features)
    except ValueError as e:
        fail(e, 2)
    lab = get_lab()
    try:
        result = await check_link(
            lab=lab, ident=link, live=live, features=features, from_host=from_host
        )
    except (ValueError, RuntimeError) as e:
        fail(e)
    if result.dry_run_plan:
        print_check_dry_run(result.link_id, result.dry_run_plan)
        write_report(result)
        raise typer.Exit(0)
    if result.refusal is not None:
        print_error(f"cannot check link {result.link_id}: {result.refusal}")
        if result.refusal_hint:
            print_error(result.refusal_hint)
        # A refusal IS the check's result (spec: every link gets a result),
        # so `--report` still gets one — the same shape `report_to_json`
        # already serialises for the success path, since `refusal`/
        # `refusal_hint` are ordinary fields on `LinkCheckReport`.
        write_report(result)
        raise typer.Exit(1)
    render_sections(get_console(), link_sections(result), verbose=verbose)
    write_report(result)
    raise typer.Exit(0 if result.ok else 1)
