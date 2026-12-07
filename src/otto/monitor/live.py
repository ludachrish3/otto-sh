"""The lab-aware monitor layer: select hosts from the active lab and run a live session.

Its own tach module: the monitor engine (``otto.monitor``) reads no ambient
lab state and has tunnel discovery injected; this layer is where the active
lab, the projects, the driving project's scope and full-lab tunnel discovery are
read, and handed to the engine.
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from typing_extensions import final

from ..utils import compile_host_pattern, name_by_reason, run_length_text, validate_interval
from .errors import CollectionStoppedError, MonitorInputError, NoMonitorableHostsError

if TYPE_CHECKING:
    from ..host.remote_host import RemoteHost
    from .session import MonitorSession

logger = logging.getLogger(__name__)


@final
@dataclass(frozen=True)
class LiveReport:
    """What a finished live run did. No verdict field: a live run serves or raises."""

    session_id: str
    hosts: list[str]
    db: Path | None
    start: datetime
    end: datetime
    export: Path | None = None


def select_monitor_hosts(*, pattern: "str | re.Pattern[str] | None") -> "list[RemoteHost]":
    """Select the hosts to monitor from the active lab.

    Hosts otto cannot sample are dropped and named, with their reason, in
    one INFO line; nothing is logged when none is dropped.

    Args:
        pattern: Full-match regex over host ids; ``None`` or ``""`` selects
            the whole fleet of interest.

    Raises:
        MonitorInputError: *pattern* is not a valid regex (``field="hosts"``).
        EmptySelectionError: *pattern* matched no host.
        NoMonitorableHostsError: the selection holds no host otto can sample.
    """
    from ..fleet import all_hosts
    from ..host.remote_host import RemoteHost
    from .factory import partition_monitorable

    if isinstance(pattern, str):
        try:
            pattern = compile_host_pattern(pattern) if pattern else None
        except ValueError as exc:
            raise MonitorInputError(str(exc), field="hosts") from exc
    # The refusal is this caller's: the walk yields nothing on an empty
    # selection, and the pattern is one a person typed (otto monitor --hosts,
    # pytest --monitor-hosts), so it asks for it. Materialized inside the call:
    # all_hosts is a generator and raises that refusal at the first next(). Without
    # include_containers or include_local the walk yields only remote hosts, so the isinstance
    # narrows the type for the monitor and drops nothing.
    walked = [
        host
        for host in all_hosts(pattern=pattern, allow_empty=False)
        if isinstance(host, RemoteHost)
    ]
    selection = partition_monitorable(hosts=walked)
    if not selection.hosts:
        raise NoMonitorableHostsError([h.id for h in walked])
    if selection.dropped:
        logger.info(
            f"not monitoring {len(selection.dropped)} of {len(walked)} selected host(s): "
            f"{name_by_reason(selection.dropped)}"
        )
    return selection.hosts


def _enforce_driving_project_scope() -> None:
    """Raise when the DRIVING project's own fleet declaration cannot work (D3, spec §5).

    Spec §5 names the monitor fleet build as one of D3's project-layer entries,
    alongside the default instructions and a suite's ``ensure`` marker steps,
    and this is that entry. A single-project world fails loud without it — the union comes
    out empty and ``require_nonempty_fleet`` refuses at the walk — but a lab
    where a DEPENDENCY admits hosts has a healthy union, so the driving
    project's own "this lab is not my world" verdict would go unread and the
    dashboard would quietly monitor the dependency's machines.

    THE DRIVING PROJECT IS ``ctx.unscoped.projects[0]`` -- the first ``OTTOPATH``
    entry -- and NOT the head of ``ctx.ordered_projects``, which is a
    topological reorder whose first element is a dependency. Gating on that one
    would let a dependency's declaration veto this project's run, which is
    exactly the asymmetry D3 exists to prevent. The reading is
    :func:`otto.config.scope.require_driving_scope`'s, which the project
    orchestrator calls too.

    THE ONLY WORLD THE GUARD SKIPS IS THE ONE WITH NO CONTEXT. A library caller
    that installed no context has nothing to enforce D3 against, so
    ``get_context()``'s ``RuntimeError`` returns quietly. Everything else is
    read unguarded, the verdicts first: a project that failed to load refuses
    through :func:`~otto.config.scope.scopes_of`, whichever project broke,
    rather than skipping the check. A checkout with no ``OTTOPATH`` needs
    no guard at all: the context's ``unscoped.projects`` is ``[]`` there, so
    there is no current project to enforce.

    Raises:
        otto.bootstrap.ProjectScopeError: The driving project declared a
            ``[project]`` scope that admits no host here. The CLI frames it
            like the leaf's other refusals -- one line, no traceback.
        otto.session.ProjectLoadError: A project failed to load in a way that stops
            a run, so the verdicts cannot be known.
    """
    from ..config.scope import require_driving_scope
    from ..run_context import get_context

    try:
        ctx = get_context()
    except RuntimeError:  # no context: a library lab, nothing to enforce D3 against
        logger.debug("monitor: no active context; not enforcing D3")
        return
    require_driving_scope(ctx)  # a refusal propagates, whichever project broke


_NOTHING_KEPT = "Monitor: nothing from this run will be kept (no archive and no export)"
"""Warned when a run that ends by itself keeps neither an archive nor an export."""


def _announce_headless_start(
    *, hosts: int, interval: float, duration: float | None, db: Path | None, export: Path | None
) -> None:
    """Log what a run with no dashboard collects, for how long, and where it goes."""
    kept = [str(path) for path in (db, export) if path is not None]
    span = "until stopped" if duration is None else f"for {run_length_text(duration)}"
    logger.info(
        f"Monitor: collecting from {hosts} host(s) every {interval:g}s {span} → "
        f"{', '.join(kept) or 'nothing kept'}"
    )
    if not kept:
        logger.warning(_NOTHING_KEPT)


def _announce_completion(*, session: "MonitorSession", db: Path | None) -> None:
    """Log the one line naming what a finished run wrote; nothing when it kept nothing."""
    from .export import announce_written

    note = None
    if session.export_path is not None and not session.export_reads_archive:
        dropped = session.collector.get_dropped_points()
        if dropped:
            note = f"{dropped} oldest points dropped; keep a db for a complete export"
    announce_written(export=session.export_path, note=note, archive=db, session_id=session.frame.id)


async def run_live(
    *,
    hosts: "str | re.Pattern[str] | None" = None,
    interval: float = 5.0,
    db: Path | None = None,
    label: str | None = None,
    note: str | None = None,
    bind: str = "0.0.0.0",  # noqa: S104 — the dashboard is meant to be reachable on the LAN
    port: int = 0,
    duration: float | None = None,
    dashboard: bool = True,
    export: Path | None = None,
) -> LiveReport:
    """Collect from the active lab's hosts, serving the live dashboard, until the run ends.

    Every refusal comes before any file exists: the interval, the duration,
    the driving project's scope, the selection, the export destination, then
    the declared TLS (only with a dashboard). Only then is the ``db`` archive
    created.

    The run ends when the dashboard stops, when *duration* seconds have passed
    since collection and serving began, or, with no dashboard, when collection
    ends. Then the session finishes: the end is stamped, the archive finalized
    and *export* written, from the archive when there is one, else from
    memory, which keeps a bounded number of points per series. At expiry that
    is done before the teardown deadline is armed, so only the rest of the
    cleanup (stopping the dashboard, closing the archive and the hosts) is
    bounded by it. One line names what was written, also after a signal.

    Args:
        hosts: Full-match regex over host ids; ``None`` selects every host.
        interval: Collection interval in seconds.
        db: SQLite archive written while collecting; ``None`` keeps no archive.
        label: Human label stored with the session.
        note: Free-form note stored with the session.
        bind: Address the dashboard listens on.
        port: Dashboard port; ``0`` picks a free one.
        duration: Seconds to run before stopping; ``None`` runs until stopped.
            Setup before and cleanup after come on top of it. A short run may
            hold no point.
        dashboard: Serve the dashboard. ``False`` builds no server, opens no
            port and checks no TLS, and logs what it collects and keeps.
        export: format:1 JSON document written when the run ends.

    Raises:
        MonitorInputError: *interval* below the floor, an invalid *duration*,
            a bad *hosts* regex, or an *export* that cannot be written.
        ProjectScopeError: the driving project's scope admits no host here.
        EmptySelectionError: *hosts* matched nothing.
        NoMonitorableHostsError: nothing selected can be sampled.
        MonitorTlsError: the projects' declared TLS cannot be served.
        CollectionStoppedError: collection died (with a dashboard, serving
            went on to the end); raised after the session finished, so the
            archive and export are written.
    """
    from ..declared import unscoped_projects
    from ..fleet import get_lab
    from ..lifecycle import compensate
    from ..run_context import get_context
    from ..tunnel.records import discover_tunnel_records
    from . import runner
    from .export import check_export_destination
    from .server import MonitorServer
    from .session import MonitorSession
    from .tls import resolve_monitor_tls

    try:
        validate_interval(seconds=interval)
    except ValueError as exc:
        raise MonitorInputError(str(exc), field="interval") from exc
    runner.check_duration(duration)
    _enforce_driving_project_scope()
    selected = select_monitor_hosts(pattern=hosts)
    if export is not None:
        check_export_destination(export, archives=[db] if db is not None else [])
    tls = resolve_monitor_tls(projects=unscoped_projects()) if dashboard else None
    active_lab = get_lab()
    session = MonitorSession.build(
        hosts=selected,
        interval=interval,
        db_path=db,
        export_path=export,
        label=label,
        note=note,
        declared=active_lab.links,
        # The WHOLE lab, past the selection and the run's scope alike: tunnels
        # traverse hosts that metric collection was never pointed at, and hosts
        # no project targets. Read when the collector asks, from the context
        # the collection runs under.
        tunnel_source=lambda: discover_tunnel_records(get_context().unscoped.lab),
        owns_hosts=True,
    )
    serve = None
    if dashboard:
        serve = MonitorServer(
            session.collector,
            bind,
            port,
            mode="live",
            frame=session.frame,
            lab=session.lab,
            tls_cert=tls.tls_cert if tls else None,
            tls_key=tls.tls_key if tls else None,
        ).serve

    async def conclude() -> None:
        # At expiry, before the teardown deadline is armed: the export is
        # written outside that bound. A signal landing mid-way is held, as
        # the session's own finish holds one, so the export still completes.
        await compensate(session.conclude(), what="monitor session finish")

    try:
        async with session:
            # After the archive opened: a locked archive refuses before this line.
            if not dashboard:
                _announce_headless_start(
                    hosts=len(selected), interval=interval, duration=duration, db=db, export=export
                )
            elif duration is not None and db is None and export is None:
                # A timed run ends by itself: unlike an untimed one, nobody is
                # there to use the dashboard's Export before it stops.
                logger.warning(_NOTHING_KEPT)
            outcome = await runner.run_bounded(
                collection=session.spawn(), serve=serve, duration=duration, conclude=conclude
            )
            if isinstance(outcome.error, asyncio.CancelledError):
                # Cancelled, not dead: the stop is a signal's, and keeps its status.
                raise outcome.error
    finally:
        # Whenever the session concluded (end stamped, archive finalized,
        # export written), however the run ended: a signal's stop and a dead
        # collection still name what they wrote.
        if session.concluded:
            _announce_completion(session=session, db=db)
    if outcome.error is not None:
        # The collection died, with a dashboard (which served on to the end)
        # or without one: the run is a failure either way.
        raise CollectionStoppedError(f"collection stopped: {outcome.error!r}") from outcome.error
    assert session.frame.end is not None  # noqa: S101 — stamped by finish(); narrows the type
    return LiveReport(
        session_id=session.frame.id,
        hosts=[h.id for h in selected],
        db=db,
        start=session.frame.start,
        end=session.frame.end,
        export=export,
    )
