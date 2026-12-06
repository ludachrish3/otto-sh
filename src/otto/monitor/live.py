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

from ..utils import compile_host_pattern, name_by_reason, validate_interval
from .errors import MonitorInputError, NoMonitorableHostsError

if TYPE_CHECKING:
    from ..host.remote_host import RemoteHost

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


async def run_live(
    *,
    hosts: "str | re.Pattern[str] | None" = None,
    interval: float = 5.0,
    db: Path | None = None,
    label: str | None = None,
    note: str | None = None,
    bind: str = "0.0.0.0",  # noqa: S104 — the dashboard is meant to be reachable on the LAN
    port: int = 0,
) -> LiveReport:
    """Collect from the active lab's hosts and serve the live dashboard until stopped.

    Every refusal comes before any file exists: the interval, the driving
    project's scope, the selection, then the declared TLS. Only then is the
    ``db`` archive created.

    Raises:
        MonitorInputError: *interval* below the floor, or a bad *hosts* regex.
        ProjectScopeError: the driving project's scope admits no host here.
        EmptySelectionError: *hosts* matched nothing.
        NoMonitorableHostsError: nothing selected can be sampled.
        MonitorTlsError: the projects' declared TLS cannot be served.
    """
    from ..declared import unscoped_projects
    from ..fleet import get_lab
    from ..run_context import get_context
    from ..tunnel.records import discover_tunnel_records
    from .server import MonitorServer
    from .session import MonitorSession
    from .tls import resolve_monitor_tls

    try:
        validate_interval(seconds=interval)
    except ValueError as exc:
        raise MonitorInputError(str(exc), field="interval") from exc
    _enforce_driving_project_scope()
    selected = select_monitor_hosts(pattern=hosts)
    tls = resolve_monitor_tls(projects=unscoped_projects())
    active_lab = get_lab()
    session = MonitorSession.build(
        hosts=selected,
        interval=interval,
        db_path=db,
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
    server = MonitorServer(
        session.collector,
        bind,
        port,
        mode="live",
        frame=session.frame,
        lab=session.lab,
        tls_cert=tls.tls_cert if tls else None,
        tls_key=tls.tls_key if tls else None,
    )
    async with session:
        task = session.spawn()
        try:
            await server.serve()
        finally:
            logger.info("Server exiting...")
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert session.frame.end is not None  # noqa: S101 — stamped by finish(); narrows the type
    return LiveReport(
        session_id=session.frame.id,
        hosts=[h.id for h in selected],
        db=db,
        start=session.frame.start,
        end=session.frame.end,
    )
