"""
otto monitor — interactive performance dashboard.

Live mode (collects from lab hosts; explicit opt-in, never the default):
    otto monitor --live
    otto monitor --live --hosts '(router|switch).*'
    otto monitor --live --hosts router1 --interval 5
    otto monitor --live --db metrics.db --label "regression run" --note "pre-release smoke"

``--hosts`` is a FULL match against each host id, so the alternation above is
wrapped and wildcarded: bare ``router|switch`` selects the hosts named exactly
``router`` or ``switch`` and nothing else.

Review mode (serves a previously saved export; no live collection):
    otto monitor metrics.db
    otto monitor metrics.json

Timed (the run ends by itself), headless or with the dashboard:
    otto monitor --live --duration 600 --no-dashboard --export run.json
    otto monitor --live --duration 600 --db metrics.db

Convert a saved capture to the format:1 JSON document, no dashboard:
    otto monitor metrics.db --no-dashboard --export metrics.json
"""

from pathlib import Path
from typing import Annotated

import typer

from ..utils import MIN_INTERVAL_SECONDS

# The monitor library (otto.monitor.*: the collector, aiosqlite, uvicorn) is
# deliberately NOT imported here, matching this module's deferred-import
# convention: it would drag the whole runtime onto every `otto ... --help`
# path for no benefit, since only the command body ever touches it (import
# budget). The body imports what it needs.


_FLAGS = {
    "hosts": "--hosts",
    "interval": "--interval",
    "duration": "--duration",
    "dashboard": "--no-dashboard",
    "export": "--export",
    "source": "SOURCE",
}
"""The library's input fields, spelled as this command's flags (the exit-2 refusals)."""


monitor_app = typer.Typer(
    help="Launch an interactive performance dashboard.",
)


@monitor_app.command()
def monitor(  # noqa: PLR0913, PLR0917 — CLI command params
    ctx: typer.Context,
    # ── Live mode ─────────────────────────────────────────────────────────
    live: Annotated[
        bool,
        typer.Option(
            "--live",
            help="Collect from lab hosts (explicit opt-in; never the default).",
        ),
    ] = False,
    hosts: Annotated[
        str | None,
        typer.Option(
            "--hosts",
            metavar="REGEX",
            help=(
                "Regex matched against whole host IDs (fullmatch): 'sensor' does not "
                "select 'sensor-1' — write 'sensor.*'. Default: all hosts."
            ),
        ),
    ] = None,
    interval: Annotated[
        float,
        typer.Option(
            "--interval",
            "-i",
            metavar="SECONDS",
            help=f"Collection interval in seconds (at least {MIN_INTERVAL_SECONDS}s).",
        ),
    ] = 5.0,
    db: Annotated[
        Path | None,
        typer.Option(
            help="SQLite file to persist live metric data for later historical viewing.",
        ),
    ] = None,
    label: Annotated[
        str | None,
        typer.Option("--label", help="Human-readable label to store with this live session."),
    ] = None,
    note: Annotated[
        str | None,
        typer.Option("--note", help="Free-form note to store with this live session."),
    ] = None,
    duration: Annotated[
        float | None,
        typer.Option(
            "--duration",
            metavar="SECONDS",
            help="Stop the run after this many seconds (default: until stopped).",
        ),
    ] = None,
    dashboard: Annotated[
        bool,
        typer.Option(
            "--dashboard/--no-dashboard",
            help=(
                "Serve the dashboard (default on). With --no-dashboard a live run ends "
                "at --duration, when stopped, or when collection dies (exit 1); with the "
                "dashboard a run whose collection dies serves on, and a timed run then "
                "exits 1 at --duration."
            ),
        ),
    ] = True,
    export: Annotated[
        Path | None,
        typer.Option(
            "--export",
            metavar="PATH",
            help=(
                "Write the format:1 JSON document: when a live run ends, or converted "
                "from a saved capture before its dashboard starts."
            ),
        ),
    ] = None,
    # ── Review mode ───────────────────────────────────────────────────────
    source: Annotated[
        Path | None,
        typer.Argument(
            exists=True,
            help="Review a saved .json or .db monitor export instead of collecting live.",
        ),
    ] = None,
) -> None:
    """Launch an interactive performance monitoring dashboard, or review a saved export.

    Give exactly one of `--live` or `<source>`: never both, and never neither
    (bare `otto monitor` prints usage and exits 2). `--live` collects from lab
    hosts, so it needs a lab and is subject to the reservation check; reviewing
    a saved `<source>` reads a local file and needs neither.

    `--duration SECONDS` ends the run by itself, `--no-dashboard` serves no
    dashboard (a live run then ends at `--duration`, when stopped, or when
    collection dies (exit 1)), and `--export PATH` writes the format:1 JSON
    document: when a live run ends, or converted from a saved `<source>`
    before its dashboard starts. With the dashboard, a run whose collection
    dies serves on; a timed run then exits 1 at `--duration` (an untimed one
    ends only by a signal). A headless review with
    `--export` is a conversion: it composes no project for TLS, but still
    reads the projects' logging settings, as every command does.
    """
    # One command, two modes, and the leaf holds only the rules that are about
    # its own shape: exactly one of ``--live`` or ``<source>`` must be given.
    # Both together is a usage error; neither prints usage. Both exit 2.
    # Everything else is the monitor library's: the interval floor, the host
    # selection, the driving project's scope, the TLS declaration and the review
    # source are all checked by ``otto.monitor.live.run_live`` and
    # ``otto.monitor.review.serve_review``, which this body calls with the
    # parsed flags as they are.
    #
    # The preamble is per mode, because monitor's spec is ``lab_free`` (review
    # needs no lab) and ``gate=False`` (review touches no hardware), so the
    # shared :func:`~otto.cli.invoke.command_preamble` skips both modes. Review
    # runs :func:`~otto.cli.invoke.ensure_cli_session` only: the projects'
    # ``[logging.levels]`` and the console's host filter, with no lab loaded
    # and no output dir. ``--live`` runs
    # :func:`~otto.cli.invoke.open_live_lab`, the same live-lab opening every
    # other lab command runs (session, lab, the refusals, the reservation gate).
    #
    # The library's refusals are translated at one site. An input refusal
    # (``MonitorInputError``, ``ReviewSourceError``, both in
    # ``otto.monitor.errors``) goes through
    # :func:`~otto.cli.invoke.usage_error_from` and names the flag at fault:
    # exit 2. A selection, scope or TLS refusal is framed by
    # :func:`~otto.cli.invoke.fail`: one line, exit 1, no traceback.
    #
    # Output-dir creation lives in the shared leaf-invoke
    # :func:`~otto.cli.invoke.command_preamble` (monitor's spec declares
    # ``output_dir=True``), so a ``--help`` invocation can never create a
    # spurious dir.
    if ctx.resilient_parsing:
        return

    if live and source is not None:
        typer.echo("--live and a review source are mutually exclusive.", err=True)
        raise typer.Exit(2)

    if not live and source is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(2)

    from ..config.scope import EmptySelectionError, ProjectScopeError
    from ..lifecycle import run_command
    from ..monitor.errors import (
        CollectionStoppedError,
        MonitorInputError,
        MonitorTlsError,
        NoMonitorableHostsError,
        ReviewSourceError,
    )
    from .invoke import fail, usage_error_from

    try:
        if source is not None:
            # The composition root: importing it installs the initiator that composes
            # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
            from .. import bootstrap

            del bootstrap
            from ..monitor.review import serve_review
            from .invoke import ensure_cli_session

            # Session state only (the project's [logging.levels], the console's
            # _HostFilter): review reads a local file, so no lab is loaded.
            ensure_cli_session(ctx)
            # A headless review serves nothing, so it composes no project for
            # its TLS. The session above still read the projects' logging
            # settings, and settings that fail there stop a conversion too.
            if dashboard:
                from ..declared import get_projects

                projects = get_projects()
            else:
                projects = []
            run_command(
                serve_review(
                    path=source,
                    projects=projects,
                    duration=duration,
                    dashboard=dashboard,
                    export=export,
                )
            )
            return

        from ..monitor.live import run_live
        from .invoke import command_spec, open_live_lab

        # monitor's spec is lab_free and gate=False (review needs neither), so
        # the shared preamble skips the lab for both modes; --live opens it here.
        gate = open_live_lab(ctx, command_spec(ctx), gate=True)
        if duration is not None and gate is not None and gate.report is not None:
            # The warning is computed from the duration, so the duration is
            # judged first, by the library's own check: an invalid one is the
            # same usage error run_live would raise, before any warning.
            from ..monitor.runner import check_duration
            from ..reservations.check import announce_run_outlasts

            check_duration(duration)
            announce_run_outlasts(report=gate.report, run_seconds=duration)
        run_command(
            run_live(
                hosts=hosts,
                interval=interval,
                db=db,
                label=label,
                note=note,
                duration=duration,
                dashboard=dashboard,
                export=export,
            )
        )
    except (MonitorInputError, ReviewSourceError) as e:
        raise usage_error_from(e, flags=_FLAGS) from e
    except (EmptySelectionError, ProjectScopeError, NoMonitorableHostsError, MonitorTlsError) as e:
        # --hosts has no membership switch: the CLI wording names none.
        fail(e.cli_message() if isinstance(e, EmptySelectionError) else e)
    except CollectionStoppedError:
        # report_stopped_collection already logged the collection's error the
        # moment it died; this line adds only what is new: the run failed
        # (ended early without a dashboard, served on with one), and the exit
        # status says so.
        fail("collection stopped before the run ended (see the error above)")
