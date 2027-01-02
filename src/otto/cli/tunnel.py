"""``otto tunnel`` — manage host-resident bidirectional tunnels (spec §6/§9/§10).

Thin consumer of the ``otto.tunnel`` library API. Reservation-group shaped
(Typer group + callback + command leaves). Runs no per-invocation output dir and
keeps internal host I/O quiet (only warnings/errors surface).
"""

from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich import get_console
from rich import print as rprint

from ..config.completion_cache import read_tunnel_ids, record_tunnel_ids
from ..tunnel.carrier import DEFAULT_CARRIER
from ..tunnel.discovery import discover_tunnels
from ..tunnel.manage import add_tunnels, remove_all_tunnels, remove_tunnel
from ..utils import complete_separated_list
from .completers import completion_source
from .invoke import EMPTY_SCOPE_ATTR, fail, print_check_dry_run, print_dry_run_plan, print_error

if TYPE_CHECKING:
    from rich.text import Text

    from ..config.project import Project
    from ..tunnel.check import TunnelCheckReport
    from ..tunnel.model import Tunnel

tunnel_app = typer.Typer(
    name="tunnel",
    help="Create, list, and remove host-resident bidirectional tunnels.",
    no_args_is_help=True,
    context_settings={
        "help_option_names": ["-h", "--help"],
    },
)


@tunnel_app.callback()
def tunnel_callback(ctx: typer.Context) -> None:
    """Tunnel management. Discovery/teardown touch hosts but create no output dir."""
    if ctx.resilient_parsing:
        return


def _parse_endpoint(token: str) -> tuple[str, str | None]:
    host, sep, iface = token.partition("@")
    if not host:
        raise ValueError(f"empty host in {token!r}")
    return (host, iface if sep else None)


_MAX_PORT = 65535
"""The highest TCP or UDP port."""


def _parse_ports(value: str) -> list[int]:
    """Read ``--port``: ports and inclusive ``LO-HI`` ranges, comma-separated, in order.

    ``8080`` -> ``[8080]``; ``8080,10000-10002`` -> ``[8080, 10000, 10001, 10002]``.
    The same list ``add_tunnels(ports=...)`` takes; a port named twice (two
    ranges that overlap, say) is refused there.
    """
    ports: list[int] = []
    for item in value.split(","):
        first, sep, last = item.strip().partition("-")
        try:
            lo = int(first)
            hi = int(last) if sep else lo
        except ValueError:
            raise ValueError(
                f"--port {value!r}: {item.strip()!r} is not a port or a LO-HI range "
                "(e.g. 8080, 10000-10010 or 8080,10000-10010)"
            ) from None
        if not 1 <= lo <= hi <= _MAX_PORT:
            raise ValueError(
                f"--port {value!r}: ports run from 1 to {_MAX_PORT}, and a range from low to "
                f"high ({item.strip()!r})"
            )
        ports += range(lo, hi + 1)
    return ports


def _parse_hosts(value: str) -> list[tuple[str, str | None]]:
    parts = [p for p in value.split(",") if p]
    if not parts:
        raise ValueError("--hosts must name at least one host")
    return [_parse_endpoint(p) for p in parts]


_IPV4_DOT_COUNT = 3  # "a.b.c.d" has exactly 3 dots


def _l2_reachable(host_id: str, ip_by_host: dict[str, str]) -> list[str]:
    """Simple-L2 heuristic (spec §11.3): hosts sharing the /24 of ``host_id``.

    Refined to true per-interface subnets in a later phase.
    """

    def net24(ip: str) -> str:
        return ip.rsplit(".", 1)[0] if ip.count(".") == _IPV4_DOT_COUNT else ""

    mine = net24(ip_by_host.get(host_id, ""))
    if not mine:
        return []
    return sorted(h for h, ip in ip_by_host.items() if h != host_id and net24(ip) == mine)


def _ip_by_host(projects: list["Project"]) -> dict[str, str]:
    """Best-effort ``{host_id: ip}`` map from each project's configured host source.

    Feeds :func:`_l2_reachable`'s completion narrowing. Goes through the same
    enumeration :func:`~otto.config.completion_cache.collect_host_ids` uses, so
    ids line up with what the base completer offers — and, unlike the old
    read-lab.json-directly path, a project with a custom host source narrows
    too. This runs on every TAB after a comma, so it deliberately avoids
    building hosts. Malformed entries are silently skipped: the caller falls
    back to the unnarrowed host list on any error, so this must never raise.
    """
    from ..config.completion_cache import project_host_summaries, resolve_process_inventory
    from ..host.os_profile import ProfileContext

    ip_by_host: dict[str, str] = {}
    resolution = resolve_process_inventory(projects)
    profiles = ProfileContext.from_projects(projects=projects)
    for project in projects:
        for summary in project_host_summaries(project, resolution, profiles=profiles):
            if summary.ip:
                ip_by_host[summary.id] = summary.ip
    return ip_by_host


@completion_source(
    kind="payload", key="hosts", lab_scoped=True, sort=True, sep=",", live_past_sep=True
)
def _hosts_completer(ctx: typer.Context, incomplete: str) -> list[str]:
    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..declared import get_projects
    from .completers import lab_scoped_host_ids

    try:
        ids = lab_scoped_host_ids(ctx)
    except Exception:  # noqa: BLE001 — completion never crashes the shell
        ids = []

    # Once at least one host is already typed (there's a comma), narrow the
    # candidate set to hosts sharing the last-entered host's /24 (simple-L2
    # reachability, spec §11.3), intersected with the lab-scoped candidates so
    # a neighbor from another lab is never offered (issue #138). Best-effort:
    # any failure here — bad lab data, an unparsable last token, whatever —
    # falls back to the full, un-narrowed host list rather than ever breaking
    # tab completion. An empty narrowing (last host has no known L2 neighbors
    # in the lab) falls back the same way: offering nothing would be worse
    # than offering everything.
    head, sep, _frag = incomplete.rpartition(",")
    if sep:
        candidates = set(ids)
        try:
            last_host, _iface = _parse_endpoint(head.rsplit(",", 1)[-1])
            narrowed = [
                h for h in _l2_reachable(last_host, _ip_by_host(get_projects())) if h in candidates
            ]
        except Exception:  # noqa: BLE001 — narrowing is best-effort only; fall back below
            narrowed = []
        if narrowed:
            ids = narrowed

    return complete_separated_list(sorted(ids), incomplete)


@completion_source(kind="live")
def _tunnel_id_completer(ctx: typer.Context, incomplete: str) -> list[str]:  # noqa: ARG001
    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..declared import get_projects

    try:
        ids = read_tunnel_ids(get_projects()) or []
    except Exception:  # noqa: BLE001
        ids = []
    return sorted(i for i in ids if i.startswith(incomplete))


_AGE_UNITS = ((86400, "d"), (3600, "h"), (60, "m"))


def _fmt_age(seconds: int) -> str:
    for div, unit in _AGE_UNITS:
        if seconds >= div:
            return f"{seconds // div}{unit}"
    return f"{seconds}s"


def _fmt_via(tunnel: "Tunnel") -> str:
    parts = [hop.host for hop in tunnel.path[1:-1]]
    if tunnel.dest:
        parts.append(f"→ {tunnel.dest}")
    return " ".join(parts) or "-"


def _row(text: "str | Text") -> None:
    """Print one detail row literally, through ``otto.console.print_literal``.

    Every field on these rows is user-supplied lab data (a host id, an
    interface) or a shell command built from it.
    """
    from ..console import print_literal

    print_literal(text)


@tunnel_app.command()
async def add(
    hosts: str = typer.Option(
        ...,
        "--hosts",
        help="Ordered host path h1\\[@if],h2\\[@if],...",
        autocompletion=_hosts_completer,
    ),
    port: str = typer.Option(
        ...,
        "--port",
        help="Service port (both ends). Several ports or inclusive LO-HI ranges, "
        "comma-separated (8080,10000-10010), add one tunnel per port.",
    ),
    protocol: str = typer.Option("tcp", "--protocol", help="tcp or udp."),
    dest: str | None = typer.Option(None, "--dest", help="Far-end delivery target host\\[@if]."),
    carrier: str = typer.Option(
        DEFAULT_CARRIER, "--carrier", help="Tunnel transport carrier (registered name)."
    ),
    idle_timeout: int | None = typer.Option(
        None,
        "--idle-timeout",
        min=1,
        help="Drop a connection or UDP flow idle this many seconds. Default: never.",
    ),
    exist_ok: bool = typer.Option(
        False,
        "--exist-ok",
        help="If this tunnel is already up, healthy and the same in every setting, "
        "say so and succeed instead of refusing.",
    ),
    ensure: bool = typer.Option(
        False,
        "--ensure",
        help="Like --exist-ok, and rebuild the tunnel if it is up but degraded.",
    ),
) -> None:
    """Create a bidirectional tunnel along an explicit host path."""
    from ..fleet import get_lab

    lab = get_lab()
    try:
        ports = _parse_ports(port)
        dest_spec = _parse_endpoint(dest) if dest else None
        added = await add_tunnels(
            lab,
            hosts=_parse_hosts(hosts),
            ports=ports,
            protocol=protocol,
            dest=dest_spec,
            carrier=carrier,
            idle_timeout=idle_timeout,
            exist_ok=exist_ok,
            ensure=ensure,
        )
    except (ValueError, RuntimeError) as e:
        # Known, expected failures (unknown host, ambiguous/empty interface,
        # an "already exists" conflict, missing carrier tools, a bad protocol):
        # a normal user outcome, never a traceback.
        fail(e)
    from rich.text import Text

    for one in added:
        t = one.tunnel
        if one.plan is not None:
            # A dry run launched nothing, so the `added …` line below would be
            # three claims — that it exists, that it came up, and which two ports
            # it holds — none of them measured. `carrier_fwd`/`carrier_rev` are
            # None here by construction; the provisional pair is in the plan,
            # marked as provisional.
            print_dry_run_plan(
                f"{t.path[0].host} <-> {t.path[-1].host}", one.plan.would, one.plan.unchecked
            )
            continue
        _row(
            Text.assemble(
                ("added", "green") if one.created else ("already up", "green"),
                f" {t.id} ({t.path[0].host} <-> {t.path[-1].host}, via {_fmt_via(t)}, "
                f"carriers {one.carrier_fwd}/{one.carrier_rev})",
            )
        )


@tunnel_app.command()
async def check(
    hosts: str = typer.Option(
        ...,
        "--hosts",
        help="Ordered host path h1\\[@if],h2\\[@if],...",
        autocompletion=_hosts_completer,
    ),
    port: int = typer.Option(
        ..., "--port", help="The service port you intend to tunnel (checked, never bound)."
    ),
    protocol: str = typer.Option("both", "--protocol", help="tcp, udp, or both."),
    dest: str | None = typer.Option(None, "--dest", help="Far-end delivery target host\\[@if]."),
    carrier: str = typer.Option(
        DEFAULT_CARRIER, "--carrier", help="Tunnel transport carrier (registered name)."
    ),
    report: Annotated[
        Path | None,
        typer.Option("--report", help="Also write the full result as JSON to this path."),
    ] = None,
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show every probe's raw output."),
) -> None:
    """Build a throwaway tunnel on this path and prove TCP/UDP payloads flow end to end."""
    # Deferred, not module-scope: `check_tunnel` pulls in `otto.tunnel.check`
    # (fingerprint/probe/sweep/echo machinery) and, through it, `otto.check.*`.
    # A module-level import would make `otto.cli.tunnel` — and so every
    # `otto --help` subcommand-group walk — pay for that whole tree on every
    # invocation, not just on `otto tunnel check`. Same pattern as
    # `otto.cli.link`'s `check` command. `requested_protocols`/`tunnel_sections`
    # live in the same module as `check_tunnel`, so they are deferred for the
    # same reason.
    from ..check.render import render_sections
    from ..check.report import report_to_json
    from ..fleet import get_lab
    from ..host.host import is_dry_run
    from ..tunnel.check import check_tunnel, requested_protocols, tunnel_sections

    def write_report(result_: "TunnelCheckReport") -> None:
        """``--report PATH`` → write the JSON *result_* there, or do nothing.

        Never under a dry run, whatever the result: a dry run measured
        nothing, and that includes a REFUSED path, whose result is built
        before the dry-run plan and so reaches the refusal branch below
        without one. It says why instead of going silent.
        """
        if report is None:
            return
        if result_.dry_run_plan or is_dry_run():
            _row("no report was written — a dry run measures nothing")
            return
        try:
            report.write_text(report_to_json(result_, kind="tunnel"))
        except OSError as e:
            # soft_wrap=True: the path is a token the reader copies, same
            # reasoning as this module's `_row` helper.
            fail(f"cannot write report {report}: {e}", soft_wrap=True)
        _row(f"report: {report}")

    # `requested_protocols` (an unknown `--protocol` name) and the `--hosts`/
    # `--dest` syntax parsers are usage errors (2), validated on their own and
    # BEFORE calling `check_tunnel` — never folded into the broader try below.
    # `check_tunnel` itself still raises `ValueError`/`RuntimeError` for
    # everything else it validates (an unknown host, a bad path): that is the
    # command's own RESULT, not a usage error, exactly like `add`/`remove`'s
    # `except (ValueError, RuntimeError) as e: fail(e)`.
    try:
        requested_protocols(protocol)
    except ValueError as e:
        fail(e, 2)
    try:
        host_specs = _parse_hosts(hosts)
        dest_spec = _parse_endpoint(dest) if dest else None
    except ValueError as e:
        fail(e, 2)
    lab = get_lab()
    try:
        result = await check_tunnel(
            lab=lab, hosts=host_specs, port=port, protocol=protocol, dest=dest_spec, carrier=carrier
        )
    except (ValueError, RuntimeError) as e:
        fail(e)
    path = " → ".join(result.path)
    if result.dry_run_plan:
        print_check_dry_run(path, result.dry_run_plan)
        write_report(result)
        raise typer.Exit(0)
    if result.refusal is not None:
        print_error(f"cannot check tunnel {path}: {result.refusal}")
        if result.refusal_hint:
            print_error(result.refusal_hint)
        # A refusal IS the check's result, so `--report` still gets one — the
        # same shape `report_to_json` already serialises for the success
        # path, since `refusal`/`refusal_hint` are ordinary fields on
        # `TunnelCheckReport`.
        write_report(result)
        raise typer.Exit(1)
    render_sections(get_console(), tunnel_sections(result), verbose=verbose)
    write_report(result)
    raise typer.Exit(0 if result.ok else 1)


@tunnel_app.command(name="list")
async def list_tunnels() -> None:
    """List the live tunnels, as observed on the hosts."""
    from rich.table import Table

    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..declared import get_projects
    from ..run_context import get_context

    # The whole lab: a tunnel stays visible from here after its hosts leave
    # the run's scope.
    lab = get_context().unscoped.lab
    discovery = await discover_tunnels(lab)
    if discovery.not_measured:
        # BEFORE `record_tunnel_ids`, which is the part that would otherwise
        # outlive the command: caching `[]` from a scan that never ran empties
        # the `remove <TAB>` completion set for the next REAL invocation, and
        # nothing repairs it until someone runs `list` again. A dry run must
        # not leave that behind — when it declined to look. On a lab with no
        # `has_bash` host there was nothing to look AT, `not_measured` is
        # False, and the cache write below happens and is correct: it stores
        # the same `[]` a real pass stores, from the same lab data.
        #
        # Says the consequence, not just the cause. The rest of this command's
        # output is a table of observed processes, so a dry run has literally
        # no row to hang a "not read" cell on — the whole answer has to be this
        # line, or the command is silently indistinguishable from a lab with no
        # tunnels running. It also does NOT print `partial scan — could not
        # reach: …`: nobody was unreachable, nobody was asked.
        get_console().print(
            "[cyan bold]dry run[/cyan bold] — no device was contacted, so no host was "
            "scanned; otto cannot say which tunnels are live, which are degraded, or "
            "which hosts are unreachable",
            soft_wrap=True,
        )
        return
    record_tunnel_ids(get_projects(), [d.tunnel.id for d in discovery.tunnels])
    if discovery.tunnels:
        from ..console import id_column, literal_cell

        # Borderless + single-space gaps, so the worst-case row (20-char id,
        # 22-char endpoints, "degraded (3/4)") fits an 80-column terminal. A
        # narrower one folds the id columns onto more lines rather than cutting
        # them — ids get copy-pasted into `otto tunnel remove`.
        table = Table(box=None, pad_edge=False, padding=(0, 1, 0, 0))
        for column in ("ID", "ENDPOINTS", "VIA"):
            id_column(table, column)
        for column in ("PORT", "PROTO", "AGE", "STATUS"):
            table.add_column(column)
        for d in discovery.tunnels:
            t = d.tunnel
            a, b = t.path[0], t.path[-1]
            table.add_row(
                literal_cell(t.id),
                literal_cell(f"{a.host}@{a.interface or '-'} <-> {b.host}@{b.interface or '-'}"),
                literal_cell(_fmt_via(t)),
                str(t.service_port),
                t.protocol,
                _fmt_age(d.age_seconds),
                d.status,
            )
        rprint(table)
    if discovery.unreachable:
        from rich.text import Text

        _row(
            Text.assemble(
                ("partial scan", "yellow bold"),
                " — could not reach: ",
                ", ".join(sorted(discovery.unreachable)),
            )
        )


# A recovery verb: it reads tunnels lab-wide, so it runs when no host is in play.
setattr(list_tunnels, EMPTY_SCOPE_ATTR, True)


@tunnel_app.command()
async def remove(
    tunnel_id: str | None = typer.Argument(None, autocompletion=_tunnel_id_completer),
    all_: bool = typer.Option(False, "--all", help="Reap every otto tunnel."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the --all confirmation."),
) -> None:
    """Remove a tunnel by id (all hops, both directions), or all tunnels."""
    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..declared import get_projects
    from ..lifecycle import interruptible_prompt
    from ..run_context import get_context

    # These two usage-error exits are deliberately kept OUT of the try/except
    # below: typer's vendored click fork makes ``typer.Exit`` a ``RuntimeError``
    # subclass, so raising them inside a ``try`` guarded by
    # ``except (ValueError, RuntimeError)`` would get them re-wrapped as a
    # spurious "[red]1[/red]" / "[red]2[/red]" message instead of exiting clean.
    if all_:
        if not yes:
            # The question holds the terminal, so it is on screen, after
            # everything printed before it, when input() waits; and a Ctrl+C
            # there ends the command before anything is reaped (#1003).
            confirmed = await interruptible_prompt(typer.confirm, "Reap ALL otto tunnels?")
            if not confirmed:
                raise typer.Exit(1)
    elif not tunnel_id:
        rprint("[red]give a tunnel id or --all[/red]")
        raise typer.Exit(2)

    # The whole lab, as `list` reads it: a tunnel whose hosts left the run's
    # scope is still reaped.
    lab = get_context().unscoped.lab
    try:
        if all_:
            report = await remove_all_tunnels(lab=lab)
        else:
            report = await remove_tunnel(lab, tunnel_id=tunnel_id or "")
    except (ValueError, RuntimeError) as e:
        fail(e)
    if report.plan is not None:
        # Never the line below under a dry run: `removed (none found)` is a
        # claim about live processes on hosts nobody scanned, and it exits 0
        # byte-identically to a real reap of a clean lab. The cache is left
        # alone for the same reason `list` leaves it alone — invalidating it
        # here would make a preview change state a real run changes.
        print_dry_run_plan(
            "--all" if all_ else (tunnel_id or ""), report.plan.would, report.plan.unchecked
        )
        return
    from rich.text import Text

    record_tunnel_ids(get_projects(), [])  # invalidate; next scan refreshes
    removed = ", ".join(report.removed_ids) if report.removed_ids else "(none found)"
    rprint(Text.assemble(("removed", "green"), " ", removed))
    if report.survivors:
        pretty = ", ".join(f"{h}/{pid}" for h, pid in report.survivors)
        print_error(f"still running after kill: {pretty}")
    if report.unreachable:
        _row(Text.assemble(("could not reach:", "yellow"), " ", ", ".join(report.unreachable)))
    if report.survivors or report.unreachable:
        raise typer.Exit(1)


# A recovery verb: it reaps tunnels lab-wide, so it runs when no host is in play.
setattr(remove, EMPTY_SCOPE_ATTR, True)
