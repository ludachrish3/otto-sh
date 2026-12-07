"""
MetricCollector — collects metrics from multiple UnixHosts via asyncio.gather().

On each tick all hosts are polled simultaneously so results share one timestamp.

Live collection only: a collector polls hosts via ``asyncio.gather()`` per
tick, optionally persisting to a session-bound :class:`~otto.monitor.db.MetricDB`
(schema v2). Review (historical) data is a separate concern — see
:mod:`otto.monitor.export` (``build_db_export``/``build_live_export``) for the
format:1 producer that reads/wraps collected data, and :mod:`otto.monitor.review`
for how a saved export is loaded back for review. A bare ``MetricCollector``
with no live targets (e.g. ``MetricCollector(targets=[])``) still declares its
parser catalog so ``get_meta_model()`` remains well-formed.
"""

import asyncio
import copy
import json
import logging
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Protocol

from typing_extensions import final

from ..logger.mode import LogMode
from ..models.formats import MONITOR_STREAM_WRITE_VERSIONS
from ..models.monitor import (
    DEFAULT_EVENT_COLOR,
    DEFAULT_EVENT_DASH,
    DEFAULT_MAX_SERIES_PER_CHART,
    ChartSpec,
    EventRecord,
    MetricPoint,
    MonitorMeta,
    TabSpec,
    TunnelRecord,
)
from ..result import CommandResult, Results
from . import event_ops
from .broadcast import Broadcaster
from .db import MetricDB
from .events import MonitorEvent
from .parsers import (
    DEFAULT_PARSERS,
    LogEvent,
    MetricDataPoint,
    MetricParser,
    ParseContext,
    TickResult,
    default_catalog,
)
from .snmp import SnmpMetric, SnmpSource, process_snmp_values, resolve_snmp_metric
from .store import MetricStore

if TYPE_CHECKING:
    from ..host.remote_host import RemoteHost

[STREAM_FORMAT] = MONITOR_STREAM_WRITE_VERSIONS
"""The ``format`` every live-stream fragment this collector publishes is stamped with.

It is the one declared ``monitor-live-stream`` write version, a format of its
own and not the export document's. Every session fragment published through
:meth:`MetricCollector.publish` carries it.
"""


def observed_now() -> str:
    """Return the server's current time as the UTC ISO string the live channels carry.

    The ONE stamp for server-observed time (#866): every published fragment
    (:meth:`MetricCollector.publish`), every event-mutation response
    header, and the live snapshot's per-session ``observed_at`` all read it
    here. It formats ``event_ops.utc_now()``, the one clock.
    """
    return event_ops.utc_now().isoformat()


class MetricView(Protocol):
    """The presentation surface a series needs to be charted.

    Both :class:`~otto.monitor.parsers.MetricParser` and
    :class:`~otto.monitor.snmp.SnmpMetric` satisfy this structurally, so the
    record/publish path is identical whether a point came from a shell command
    or an SNMP OID.

    The members are read-only properties, not plain attributes: the collector
    only ever reads them, and a mutable attribute member would demand writes
    that :class:`~otto.monitor.snmp.SnmpMetric` (``frozen=True``) cannot accept.
    """

    @property
    def chart(self) -> str:
        """Title of the chart this series is drawn on."""
        ...

    @property
    def y_title(self) -> str:
        """Label for the chart's y-axis."""
        ...

    @property
    def unit(self) -> str:
        """Unit the values are expressed in (e.g. ``%``, ``MiB``)."""
        ...

    @property
    def tab(self) -> str:
        """Id of the dashboard tab the chart belongs to."""
        ...

    @property
    def tab_label(self) -> str:
        """Human-readable name of that dashboard tab."""
        ...


logger = logging.getLogger(__name__)

# Ticks a parser may produce nothing before the "silent parser" warning fires.
# Deliberately "never produced by tick K", not "K consecutive empties": rate
# parsers legitimately return {} on their baseline tick and sparse log-sourced
# parsers go quiet between writes — only a source that has NEVER produced is
# suspect. K=3 clears the baseline tick with margin.
_SILENT_PARSER_TICKS = 3


@final
@dataclass(kw_only=True)
class MonitorTarget:
    """Pairs a UnixHost with the parser dict to use when collecting from it.

    By default all hosts use DEFAULT_PARSERS.  Pass a custom dict to add new
    metrics or override built-in commands for a specific host::

        MonitorTarget(
            host=gpu_host,
            parsers={
                **DEFAULT_PARSERS,
                "nvidia-smi --query-gpu=utilization.gpu ...": NvidiaGpuParser(),
            },
        )

    In most cases you do not construct these directly — use
    :func:`~otto.monitor.parsers.register_host_parsers` from an init module and
    let the CLI build targets automatically.

    Set ``snmp`` to collect from this host over SNMP instead of by running shell
    commands — the host then needs no shell parsers, and ``parsers`` is ignored.
    This is what lets otto monitor a host (embedded or Unix) over a channel
    separate from command execution.
    """

    host: "RemoteHost"
    parsers: dict[str, MetricParser] = field(default_factory=lambda: copy.deepcopy(DEFAULT_PARSERS))
    snmp: SnmpSource | None = field(default=None)


async def _gather_cancelling_siblings(coros: "Sequence[Coroutine[Any, Any, None]]") -> None:
    """Run *coros* concurrently; the first escape cancels every sibling.

    ``asyncio.gather`` alone re-raises the first exception while leaving the
    other tasks running (orphaned — nothing holds a handle to cancel them).
    This wrapper owns the task handles: on any exit path (a child exception,
    cancellation from outside, or normal completion) every still-running
    sibling is cancelled and awaited before control leaves, so no loop can
    outlive its supervisor. The original failure still propagates.
    """
    tasks = [asyncio.create_task(c) for c in coros]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@final
class MetricCollector:
    """
    Collects numeric metrics from multiple UnixHosts and stores time-series data.

    On each tick, all hosts are polled simultaneously via asyncio.gather() so that
    results from every host share the same timestamp.

    Series keys have the form ``"hostname/metric_label"`` (e.g. ``"router1/CPU %"``).

    Args:
        hosts: Remote hosts to monitor. Pass ``None`` (or omit) when loading historical data.
        parsers: Metric parser instances. Defaults to DEFAULT_PARSERS (cpu, mem, disk, load).
        db: Optional session-bound :class:`~otto.monitor.db.MetricDB` for persistence
            (unopened — this collector opens it lazily via :meth:`init_db`). ``None``
            means in-memory only. The collector itself stays session-blind: framing
            (choosing the label/note and constructing the ``MetricDB``) is the
            caller's job, not the collector's — one process run is one live session.
    """

    def __init__(
        self,
        hosts: "Sequence[RemoteHost] | None" = None,
        parsers: list[MetricParser] | None = None,
        db: MetricDB | None = None,
        targets: "list[MonitorTarget] | None" = None,
        tunnel_source: "Callable[[], Awaitable[list[TunnelRecord]]] | None" = None,
    ) -> None:
        parser_dict: dict[str, MetricParser] = {}
        if targets is not None:
            self._targets = targets
        else:
            parser_dict = (
                {p.command: p for p in parsers} if parsers is not None else default_catalog()
            )
            self._targets = [MonitorTarget(host=h, parsers=parser_dict) for h in (hosts or [])]

        # Unified presentation metadata for the dashboard, drawn from both
        # collection modes: shell parsers (deduped by command) and SNMP OID
        # descriptors (deduped by OID). SNMP targets contribute no shell
        # parsers — their ``parsers`` default is never consulted.
        seen_commands: set[str] = set()
        unified: list[MetricParser] = []
        seen_oids: set[str] = set()
        snmp_views: list[SnmpMetric] = []
        for t in self._targets:
            if t.snmp is not None:
                for oid in t.snmp.oids:
                    if oid not in seen_oids:
                        seen_oids.add(oid)
                        view = resolve_snmp_metric(oid)
                        if view.meta_of is None:
                            snmp_views.append(view)
            else:
                for p in t.parsers.values():
                    if p.command not in seen_commands:
                        seen_commands.add(p.command)
                        unified.append(p)
        self._parsers: dict[str, MetricParser] = {p.command: p for p in unified}

        # A collector built via `hosts=[]` with no live targets (e.g. a
        # scripted test collector) still declares its parser CATALOG: the
        # typed meta model must describe tabs/charts even with nothing
        # collected yet, since it feeds every session's SessionMeta on the
        # monitor_sessions/SSE wire. This does NOT fire for review mode's
        # `MetricCollector(targets=[])` (targets is explicitly `[]`, not
        # `None`) — that collector intentionally serves empty meta, since
        # review mode renders from the loaded `document` (see
        # otto.monitor.export/otto.monitor.review), not from get_meta_model().
        if not self._targets and targets is None:
            unified = list(parser_dict.values())
            self._parsers = dict(parser_dict)

        # list[MetricView] is invariant, so build by extending from the
        # concrete lists (Iterable[T] is covariant) rather than splatting.
        self._views: list[MetricView] = []
        self._views.extend(unified)
        self._views.extend(snmp_views)

        self._hosts = [t.host for t in self._targets]
        self._pending_db = db

        # All series keyed by "hostname/label" — e.g. "router1/CPU %" for regular
        # metrics or "router1/core 3" for a per-core CPU series.  Each point is a
        # ``MetricPoint`` so that every series shares exactly one data structure
        # regardless of its type.
        # Series are created lazily in _process_host_results() as data arrives,
        # so multi-series parsers (which produce labels not known until parse() runs)
        # are handled naturally without upfront enumeration.
        # In-memory series/chart-map/event bookkeeping — see MetricStore.
        self._store = MetricStore()
        # The lock that serialises every event mutation (see mutate_event),
        # with the loop it belongs to; read only through mutation_lock().
        self._event_lock: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None

        # SSE fan-out to subscriber queues
        self._broadcast = Broadcaster()

        # Persistent DB store — opened by init_db(), closed by close_db().
        self._db: MetricDB | None = None

        # Global collection interval in seconds, recorded by run() before the
        # collection loop starts. None until a live run happens — a review
        # collector (targets=[], see otto.monitor.review) and scripted test
        # collectors that never call run() report it as None via
        # get_meta_model().
        self._global_interval: float | None = None

        # Stamped by MonitorServer from the SessionFrame (the collector has no
        # notion of sessions). Empty in the no-server paths (unit tests, the
        # pytest plugin's file export), where nothing consumes the stream.
        self.session_id: str = ""

        # Tunnel layer (spec 2026-07-16): an injected full-lab discovery
        # callable — the monitor package never imports otto.tunnel. None
        # (suite, plugin, scripted collectors) means no tunnel loop at all.
        self._tunnel_source = tunnel_source
        # Last known tunnel set, sorted by id. NEVER blanked by a failed
        # scan — only a successful scan may change it (guard what you emit).
        self._tunnels: list[TunnelRecord] = []
        # Edge-triggered failure logging: warn on the 0->1 transition and on
        # recovery, debug in between (mirrors the parser-health pattern).
        self._tunnel_scan_failing = False

        # Parser-health state, keyed (host_name, command) — or (host_name, oid)
        # for the SNMP layer. Command failures are edge-triggered: _failing
        # counts consecutive failed ticks per key; the 0->1 transition warns,
        # the pop-on-success warns the recovery with the outage length. The
        # never-produced backstop below stays warn-once per run.
        self._failing: dict[tuple[str, str], int] = {}
        # A parser that raises, keyed the same way and edge-triggered the same
        # way, but apart from _failing: a command can exit 0 while its parser
        # raises, and sharing the counter would log a false recovery.
        self._parse_failing: dict[tuple[str, str], int] = {}
        self._warned_silent: set[tuple[str, str]] = set()
        self._health_ticks: dict[tuple[str, str], int] = {}
        self._health_produced: set[tuple[str, str]] = set()

    # ------------------------------------------------------------------
    # Database helpers
    # ------------------------------------------------------------------

    async def init_db(self) -> None:
        """Open the persistent DB (no-op without a ``db`` at construction). See MetricDB.

        Must be awaited before any DB writes — and must have COMPLETED before
        :meth:`run` starts (run() checks and raises rather than opening
        lazily in-task; see :meth:`spawn_collection`). Callers that skip
        ``run()`` (e.g. tests) call this explicitly.
        """
        if self._db is not None or self._pending_db is None:
            return
        await self._pending_db.open()
        self._db = self._pending_db

    async def spawn_collection(
        self, *, interval: timedelta, duration: "timedelta | None" = None
    ) -> "asyncio.Task[None]":
        """Open the session archive, THEN spawn collection — the owning seam.

        The open must complete before the collection task exists: an in-task
        open can be cancelled mid-schema by a prompt stop, leaving a
        partially-initialized DB that ``finalize()`` silently no-ops on
        (the #136/#137/#142-#144 flake wave), and a locked/unsupported db
        file dies inside the task, where supervising
        ``gather(return_exceptions=True)`` patterns swallow it. This method
        replaces the "open the DB before spawning" comment convention that
        was previously replicated at every call site; :meth:`run` enforces
        the ordering with a loud precondition, so a site that bypasses this
        seam fails immediately instead of racing.
        """
        await self.init_db()
        return asyncio.create_task(self.run(interval=interval, duration=duration))

    async def close_db(self) -> None:
        """Close the persistent DB connection and release the file lock."""
        if self._db is not None:
            await self._db.close()
            self._db = None

    async def close(self) -> None:
        """Close the DB connection and all live host sessions.

        Must be awaited before the surrounding event loop exits — otherwise
        subprocess transports owned by LocalSession are GC'd after the loop
        is closed and raise "Event loop is closed" from __del__.

        The archive is closed even when the host closes are cancelled. Its
        connection runs on a thread that is not a daemon, so an archive left
        open keeps the process from exiting (#1435).
        """
        try:
            await asyncio.gather(
                *(t.host.close() for t in self._targets),
                return_exceptions=True,
            )
        finally:
            await self.close_db()

    # ------------------------------------------------------------------
    # Live collection
    # ------------------------------------------------------------------

    async def _collect_one(
        self,
        target: MonitorTarget,
        timeout: float,
        commands: "list[str] | None" = None,
    ) -> "Results | dict[str, float | None] | None":
        """Collect metrics from a single host with a per-tick timeout.

        SNMP targets GET their OIDs (bounded by ``timeout`` so a stuck relay is
        skipped for the tick, mirroring the shell path) and return the raw
        ``{oid: value}`` dict — descriptor resolution, rate conversion, and
        ``meta_of`` routing happen downstream in :meth:`_process_snmp_results`,
        which needs the target for its per-target ``RateTracker``. Shell
        targets pass *timeout* to :meth:`~otto.host.host.BaseHost.run` as a
        deadline-based budget shared across all parser commands, through
        :func:`~otto.host.host.run_own`: a parser's command must print text
        the parser can read, so no alias of the user's reaches it. When a
        command exceeds it, ``run``'s own ``wait_for`` fires and triggers
        Ctrl+C session recovery (see :meth:`ShellSession._recover_session`) so
        the session stays healthy.

        *commands* restricts the batch to a subset of the target's parser
        commands — used by :meth:`run` when a parser's own ``interval`` puts
        its command on a different bucket than the rest of the target's
        commands. ``None`` collects every one of the target's commands, as
        before (SNMP targets ignore it — they have no per-command intervals).

        Collection is silenced per call (``log=LogMode.NEVER``; the most
        restrictive mode wins in ``BaseHost._effective_log``), never by
        mutating ``host.log``, because a monitored host may be the same object
        a test is driving.
        """
        if target.snmp is not None:
            return await asyncio.wait_for(
                target.snmp.client.get(target.snmp.oids),
                timeout,
            )
        from ..host.host import run_own  # function-local: off the monitor import path

        return await run_own(
            target.host,
            commands if commands is not None else list(target.parsers.keys()),
            timeout=timeout,
            log=LogMode.NEVER,
        )

    async def _collect_bucket(
        self,
        entries: "list[tuple[MonitorTarget, list[str] | None]]",
        timeout: float,
    ) -> None:
        """Collect and process one tick for a single interval bucket.

        Shared tick body for every bucket loop spawned by :meth:`run` —
        parameterized by *entries* (the ``(target, commands)`` pairs riding
        this bucket) so a parser's faster or slower ``interval`` only affects
        its own bucket's cadence.
        """
        results = await asyncio.gather(
            *(self._collect_one(target, timeout, commands) for target, commands in entries),
            return_exceptions=True,
        )
        ts = event_ops.utc_now()
        for (target, _commands), result in zip(entries, results, strict=True):
            match result:
                case Results() as res:
                    await self._process_host_results(
                        target.host.id,
                        ts,
                        list(res),
                        target.parsers,
                        ctx=ParseContext(ts=ts),
                    )
                case dict() as values:
                    await self._process_snmp_results(target, ts, values)
                case BaseException():
                    logger.warning(
                        "Monitor: error collecting from %s: %s", target.host.name, result
                    )
                case _:
                    continue

    async def run(
        self,
        *,
        interval: timedelta = timedelta(seconds=5),
        duration: timedelta | None = None,
    ) -> None:
        """
        Collect metrics from all hosts on each tick.

        Each host's collection is bounded by the interval — if a host does not
        respond in time, it is skipped for that tick and the session is
        recovered automatically.  This prevents a single slow host from
        blocking collection on all other hosts.

        Commands are bucketed by effective interval (``parser.interval or
        interval``) and each bucket runs its own collection loop concurrently,
        so a parser that declares a faster interval ticks more often without
        speeding up the rest of that host's commands. SNMP targets always ride
        the global (*interval*) bucket. With no per-parser intervals set,
        there is exactly one bucket and behavior is identical to a single
        global loop.

        Runs inside the caller's event loop.  Cancel the task wrapping this
        coroutine (or cancel it directly) to stop collection gracefully.

        Args:
            interval: Collection interval as a timedelta.
            duration: Optional total run time.  ``None`` means run forever.
        """
        if not self._targets:
            raise RuntimeError("Cannot start live collection: no hosts provided")

        # Loud precondition, not a lazy in-task open: opening here would race
        # cancellation (partial DB, silently no-op'd finalize — the
        # #136/#137/#142-#144 class) and hide open() errors inside whatever
        # supervises this task. Callers open through MonitorSession.open() (or
        # spawn_collection()). The one caller that opens on one loop and drives
        # run() on others is `otto test --monitor`'s session fixture (the
        # per-class tasks run on their own loops, and aiosqlite delivers on the
        # calling loop), which is why open() and spawn() are separate.
        if self._db is None and self._pending_db is not None:
            raise RuntimeError(
                "Collector.run() started before its DB was opened — spawn via "
                "spawn_collection() (or await init_db() first); an in-task "
                "open races cancellation and can leave a partial archive"
            )

        secs = interval.total_seconds()
        self._global_interval = secs
        start = datetime.now(tz=timezone.utc)

        # Bucket each target's commands by effective interval. SNMP targets
        # ride the global bucket (their source has no per-command intervals).
        buckets: dict[float, list[tuple[MonitorTarget, list[str] | None]]] = {}
        for target in self._targets:
            if target.snmp is not None:
                buckets.setdefault(secs, []).append((target, None))
                continue
            by_interval: dict[float, list[str]] = {}
            for cmd, parser in target.parsers.items():
                by_interval.setdefault(parser.interval or secs, []).append(cmd)
            for bucket_secs, cmds in by_interval.items():
                buckets.setdefault(bucket_secs, []).append((target, cmds))

        async def _bucket_loop(
            bucket_secs: float, entries: "list[tuple[MonitorTarget, list[str] | None]]"
        ) -> None:
            # Initial collection: no sleep, publish as soon as commands return.
            await self._collect_bucket(entries, bucket_secs)
            while duration is None or datetime.now(tz=timezone.utc) - start < duration:
                # Sleep and collect concurrently (as the pre-bucket loop did):
                # the tick period is max(interval, collect_time), not their sum.
                # Supervised: a cancel lands on the sleep at once, and a bare
                # gather would return then, leaving the collect still stopping
                # its in-flight command after collection was cancelled.
                await _gather_cancelling_siblings(
                    [asyncio.sleep(bucket_secs), self._collect_bucket(entries, bucket_secs)]
                )

        # Supervised, not bare-gathered: if any loop escapes with a
        # processing exception (a DB write raising -- collection errors are
        # contained per-tick inside _collect_bucket and _tunnel_pass alike, and
        # a parser's raise per command in _parse_contained), every sibling loop is cancelled before
        # the failure propagates. A bare gather() re-raises WITHOUT
        # cancelling siblings, and the CLI's collection_task.cancel() is a
        # no-op on the already-failed task — the orphaned loop(s) kept
        # polling until process exit. Symmetric either direction: a bucket
        # escape orphans the tunnel loop and vice versa.
        loops = [_bucket_loop(s, e) for s, e in buckets.items()]
        if self._tunnel_source is not None:
            loops.append(self._tunnel_loop(secs, start, duration))
        await _gather_cancelling_siblings(loops)

    async def _tunnel_pass(self) -> None:
        """One discovery pass: scan, diff, persist-then-publish on change."""
        assert self._tunnel_source is not None  # noqa: S101 — loop only spawns with a source
        try:
            records = sorted(await self._tunnel_source(), key=lambda r: r.id)
        except Exception as err:  # noqa: BLE001 — any scan failure keeps last state
            if not self._tunnel_scan_failing:
                logger.warning("Monitor: tunnel scan failed (keeping last known set): %s", err)
                self._tunnel_scan_failing = True
            else:
                logger.debug("Monitor: tunnel scan still failing: %s", err)
            return
        if self._tunnel_scan_failing:
            logger.warning("Monitor: tunnel scan recovered")
            self._tunnel_scan_failing = False
        if records == self._tunnels:
            return
        self._tunnels = records
        payload = [r.model_dump(mode="json") for r in records]
        # DB first, then broadcast: a crash between the two can only make
        # hydrate FRESHER than the stream, never staler (spec §2).
        if self._db:
            await self._db.write_tunnels(json.dumps(payload))
        self.publish({"format": STREAM_FORMAT, "session": self.session_id, "tunnels": payload})

    async def _tunnel_loop(
        self, secs: float, start: datetime, duration: "timedelta | None"
    ) -> None:
        await self._tunnel_pass()
        while duration is None or datetime.now(tz=timezone.utc) - start < duration:
            await _gather_cancelling_siblings([asyncio.sleep(secs), self._tunnel_pass()])

    async def _record_point(
        self,
        host_name: str,
        ts: datetime,
        label: str,
        dp: MetricDataPoint,
        view: MetricView,
    ) -> None:
        """Store one data point, persist it, and publish it to dashboards.

        Shared by the shell and SNMP collection paths — *view* supplies the
        chart/unit/title presentation regardless of where the point came from.
        """
        key = f"{host_name}/{label}"
        # Hot path: model_construct skips validation (the values are otto's own).
        point = MetricPoint.model_construct(ts=ts, value=dp.value, meta=dp.meta)
        # The store's chart_map only learns a label when its first point lands
        # (append_point), which is strictly AFTER the DB's session row was
        # INSERTed by open() — so the map can never be seeded at construction
        # and must be written out here instead. Fire only on the transition
        # (new label, or a label re-charted), never per point: that is a
        # handful of UPDATEs per run, and it means a session that CRASHES
        # (end left NULL) still carries its grouping. Writing it at finalize
        # instead would lose exactly that case.
        map_changed = self._store.chart_map.get(label) != view.chart
        self._store.append_point(key, point, label=label, chart=view.chart)
        if self._db:
            await self._db.write_point(ts, host_name, label, dp.value)
            if map_changed:
                await self._db.write_chart_map(json.dumps(self._store.chart_map))
        # A fragment IS a partial SessionRecord — same field names as the payload
        # it appends to, so the client appends instead of translating. Its
        # ``format`` is the declared ``monitor-live-stream`` version, STREAM_FORMAT.
        record: dict[str, Any] = {
            "timestamp": ts.isoformat(),
            "host": host_name,
            "label": label,
            "value": dp.value,
        }
        if dp.meta is not None:
            record["meta"] = dp.meta
        frag: dict[str, Any] = {
            "format": STREAM_FORMAT,
            "session": self.session_id,
            "metrics": [record],
        }
        if map_changed:
            # A label seen for the first time: ship the chart specs with it so the
            # client can render a brand-new chart without re-fetching. Deferred
            # import — otto.monitor.export imports this module.
            from .export import session_meta

            frag["chart_map"] = dict(self._store.chart_map)
            frag["meta"] = session_meta(self, interval=self._global_interval).model_dump(
                mode="json"
            )
        self.publish(frag)

    async def _record_log_events(self, host_name: str, tab: str, events: "list[LogEvent]") -> None:
        """Store, persist, and publish one tick's log-event rows.

        SSE is batched: one ``log_event`` message per (host, parser, tick),
        not one per row — a ``tail -n 200`` backfill is one frame.
        """
        for ev in events:
            self._store.append_log_event(host_name, tab, ev)
            if self._db:
                await self._db.write_log_event(ev.ts, host_name, tab, ev.fields)
        self.publish(
            {
                "format": STREAM_FORMAT,
                "session": self.session_id,
                "log_events": [
                    {
                        "timestamp": ev.ts.isoformat(),
                        "host": host_name,
                        "tab": tab,
                        "fields": dict(ev.fields),
                    }
                    for ev in events
                ],
            }
        )

    async def _process_host_results(
        self,
        host_name: str,
        ts: datetime,
        cmd_results: "list[CommandResult]",
        parsers: dict[str, MetricParser],
        *,
        ctx: ParseContext,
    ) -> None:
        for cmd_result in cmd_results:
            parser = parsers.get(cmd_result.command)
            if parser is None:
                continue
            key = (host_name, cmd_result.command)
            if cmd_result.retcode != 0:
                # Edge-triggered: warn on each ok->failed transition so
                # transient failures stay visible whenever they happen; a
                # sustained outage logs once (plus its recovery below).
                failed_ticks = self._failing.get(key, 0)
                if failed_ticks == 0:
                    first_line = cmd_result.output.strip().splitlines()[:1]
                    logger.warning(
                        "Monitor: '%s' failed on %s (exit %d): %s — %s metrics will be missing",
                        cmd_result.command,
                        host_name,
                        cmd_result.retcode,
                        (first_line[0] if first_line else ""),
                        parser.chart,
                    )
                self._failing[key] = failed_ticks + 1
            else:
                failed_ticks = self._failing.pop(key, 0)
                if failed_ticks:
                    logger.warning(
                        "Monitor: '%s' recovered on %s after %d failed tick(s)",
                        cmd_result.command,
                        host_name,
                        failed_ticks,
                    )
            # Parsing is NOT success-gated: grep-style commands legitimately
            # exit nonzero while their (partial) output still carries series.
            tick = self._parse_contained(parser, key, cmd_result.output, ctx=ctx)
            if tick is None:
                continue
            # The never-produced backstop only counts SUCCEEDING ticks — a
            # failing command is layer 1's job above; double-warning one root
            # cause helps nobody. Samples OR events count as production, so
            # table-only parsers don't false-positive the silent warning.
            if cmd_result.retcode == 0:
                self._note_health(
                    key,
                    produced=bool(tick.samples or tick.events),
                    what=type(parser).__name__,
                )
            for sample in tick.samples:
                sample_ts = sample.ts or ts
                for label, dp in sample.series.items():
                    await self._record_point(host_name, sample_ts, label, dp, parser)
            if tick.events:
                await self._record_log_events(host_name, parser.tab, tick.events)

    def _parse_contained(
        self, parser: MetricParser, key: tuple[str, str], output: str, *, ctx: ParseContext
    ) -> "TickResult | None":
        """Parse one command's output; a parser that raises loses this tick's series only.

        Contained here rather than left to the loop supervisor, which cancels
        every sibling loop on an escape: one parser that cannot read one host's
        output would otherwise stop collection on every host. Edge-triggered
        like a failing command: warn when it starts raising, debug while it
        keeps raising, warn its recovery.
        """
        host_name, command = key
        try:
            tick = parser.parse_tick(output, ctx=ctx)
        except Exception as exc:  # noqa: BLE001 — any parser bug is contained to its own series
            raised_ticks = self._parse_failing.get(key, 0)
            if raised_ticks == 0:
                logger.warning(
                    "Monitor: parser %s ('%s') raised on %s: %r — %s metrics will be missing",
                    type(parser).__name__,
                    command,
                    host_name,
                    exc,
                    parser.chart,
                )
            else:
                logger.debug(
                    "Monitor: parser %s still raising on %s: %r",
                    type(parser).__name__,
                    host_name,
                    exc,
                )
            self._parse_failing[key] = raised_ticks + 1
            return None
        raised_ticks = self._parse_failing.pop(key, 0)
        if raised_ticks:
            logger.warning(
                "Monitor: parser %s ('%s') recovered on %s after %d raising tick(s)",
                type(parser).__name__,
                command,
                host_name,
                raised_ticks,
            )
        return tick

    def _note_health(self, key: tuple[str, str], *, produced: bool, what: str) -> None:
        """Track never-produced-by-tick-K per (host, command/oid); warn once."""
        if produced:
            self._health_produced.add(key)
            return
        if key in self._health_produced or key in self._warned_silent:
            return
        ticks = self._health_ticks.get(key, 0) + 1
        self._health_ticks[key] = ticks
        if ticks >= _SILENT_PARSER_TICKS:
            self._warned_silent.add(key)
            logger.warning(
                "Monitor: parser %s ('%s') has produced no data on %s after %d ticks",
                what,
                key[1],
                key[0],
                _SILENT_PARSER_TICKS,
            )

    async def _process_snmp_results(
        self,
        target: MonitorTarget,
        ts: datetime,
        values: dict[str, float | None],
    ) -> None:
        if target.snmp is None:  # routing invariant from _collect_bucket; keeps ty narrow
            return
        host_name = target.host.id
        for oid, raw in values.items():
            # Not success-gated by design (unlike the shell path above): SNMP
            # has no retcode concept, and transport/PDU failures already warn
            # per batch inside SnmpClient.get, so there is no separate
            # failure layer to avoid double-warning here.
            self._note_health((host_name, oid), produced=raw is not None, what="SNMP OID")
        triples = process_snmp_values(values, rates=target.snmp.rates, ts=ts)
        for label, dp, view in triples:
            await self._record_point(host_name, ts, label, dp, view)

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def mutation_lock(self) -> asyncio.Lock:
        """Return the lock serialising event mutations, for the running loop.

        One per collector, as events change at human rate. But a suite keeps
        one session collector while tests mark on narrower loops
        (suite/plugin.py's class monitor task), and an ``asyncio.Lock`` binds
        to the first loop it is contended on. So the lock is per loop: a
        fresh one replaces it when the running loop differs. That replacement
        is safe only because every caller awaits its mutation to completion on
        the loop it started on before another loop runs: the suite's loops are
        sequential runners, never nested, and no background task keeps a
        mutation suspended across a loop switch. A stopped loop holding a
        half-finished mutation would break that, so keep event mutations
        awaited where they are started.

        Public for one other holder: a review server (``otto monitor`` on an
        archive builds this collector with no targets) takes it around every
        event write it makes to the archive, so its writes share this one
        serial order rather than a second lock.
        """
        loop = asyncio.get_running_loop()
        if self._event_lock is None or self._event_lock[0] is not loop:
            self._event_lock = (loop, asyncio.Lock())
        return self._event_lock[1]

    async def add_event(
        self,
        *,
        label: str,
        timestamp: datetime | None = None,
        color: str = DEFAULT_EVENT_COLOR,
        dash: str = DEFAULT_EVENT_DASH,
        source: str = "manual",
        end_timestamp: datetime | None = None,
    ) -> MonitorEvent:
        """Record a labeled event and push it to all dashboard subscribers.

        *color* is ``#rrggbb`` or ``#rgb`` (stored as lowercase ``#rrggbb``);
        a named colour, an unknown *dash*, a blank *label* or an *end_timestamp*
        not after the start raises ``ValueError`` before anything is stored or
        published (``event_ops.check_event_write``).
        """
        event = MonitorEvent(
            timestamp=timestamp or event_ops.utc_now(),
            label=label,
            source=source,
            color=color,
            dash=dash,
            end_timestamp=end_timestamp,
        )
        event_ops.check_event_write(
            None, label=event.label, timestamp=event.timestamp, end_timestamp=event.end_timestamp
        )
        # Under the same lock as every other event mutation (mutate_event),
        # and in the same order: DB write, then memory and publish together,
        # never parted by a cancelled caller (event_ops.run_locked).

        async def commit() -> MonitorEvent:
            rowid = await self._db.write_event(event) if self._db else 0
            added = self._store.add_event(event, rowid)
            self.publish(
                {"format": STREAM_FORMAT, "session": self.session_id, "events": [added.to_dict()]}
            )
            return added

        return await event_ops.run_locked(self.mutation_lock(), commit)

    async def mutate_event(
        self, *, event_id: int, resolve: "Callable[[MonitorEvent], MonitorEvent | None]"
    ) -> "MonitorEvent | None":
        """Change or delete a stored event: the ONE entry point for both (#868).

        The sequence is ``event_ops.mutate_under_lock``'s, under
        :meth:`mutation_lock`: read the current event, ``resolve`` it
        (current, as a copy, to the new full record, or ``None`` to delete
        it), await the DB write, then change memory and publish in one
        synchronous step. ``resolve`` is where a caller's merge lives (a
        PATCH's omitted fields, an end's "already ended" refusal), so it
        always reads the latest state; an exception it raises propagates, as
        does a DB failure, with memory unchanged. A resolved label that
        differs from the current one must not be blank, and a span that
        differs from it must end after it starts
        (``event_ops.check_event_write``: ``EventValidationError``, a
        ``ValueError``), checked by that sequence for every change, so
        ``update_event`` and a revert's update leg share it. A change that
        keeps the label and the span as they are passes, even for a legacy
        blank label or backward span. The resolved record keeps the event's
        own ``id`` and ``source``.

        The DB write comes first so that the memory change and its publish
        (which stamps ``observed_at``) are one step: no snapshot sees a change
        with an earlier stamp. Releasing the lock does not yield to the loop,
        so the route's response stamp (server.py's ``_observed``) is read
        before any other mutation runs. A caller cancelled during the DB write
        still gets its memory change and publish before the lock is released
        (``event_ops.run_locked_in_phases``), so memory never falls behind
        the DB.

        Returns the stored event after the change, the removed event for a
        delete, or ``None`` if no event has this id.
        """

        def resolve_pinned(current: MonitorEvent) -> "MonitorEvent | None":
            resolved = resolve(replace(current))
            if resolved is None:
                return None
            return replace(resolved, id=current.id, source=current.source)

        async def write(_current: MonitorEvent, edited: "MonitorEvent | None") -> bool:
            if self._db:
                if edited is None:
                    await self._db.delete_event(event_id)
                else:
                    await self._db.update_event(edited)
            return True

        def apply(current: MonitorEvent, edited: "MonitorEvent | None") -> MonitorEvent:
            if edited is None:
                self._store.remove_event(event_id)
                self.publish(
                    {
                        "format": STREAM_FORMAT,
                        "session": self.session_id,
                        "deleted_event_ids": [event_id],
                    }
                )
                return current
            for name, value in event_ops.editable_fields(edited).items():
                setattr(current, name, value)
            # No separate "updated" kind: the client upserts events by id, so
            # an edited event is just an event. One merge rule, not two.
            self.publish(
                {"format": STREAM_FORMAT, "session": self.session_id, "events": [current.to_dict()]}
            )
            return current

        async def read() -> "MonitorEvent | None":
            return self._store.find_event(event_id)

        return await event_ops.mutate_under_lock(
            self.mutation_lock(),
            read=read,
            resolve=resolve_pinned,
            write=write,
            apply=apply,
        )

    async def delete_event(self, *, event_id: int) -> "MonitorEvent | None":
        """Remove an event by id. Returns the removed event, or ``None`` if no event has this id.

        The removed event is the one read under the mutation lock, so a caller
        that records it (the dashboard's undo) records what was really deleted.
        """
        return await self.mutate_event(event_id=event_id, resolve=lambda _current: None)

    async def restore_event(self, *, event_id: int, write: EventRecord) -> MonitorEvent:
        """Put a deleted event back under its own id (the undo of a delete).

        Under the mutation lock, like every other event mutation, and in the
        same order: DB write, then memory and publish together. Refused with
        ``event_ops.EventChanged`` when an event already
        has the id (carrying it), when the id was never handed out (the
        store's counter is the high-water mark), or when another session in
        a reused ``--db`` holds it (``current`` None: not this session's
        event), so a restore can neither overwrite an event nor claim an id
        a later create would collide with.
        ``write`` is validated strictly, as every live write is: a legacy
        colour or dash, a blank label or a span not ending after its start (a
        restore introduces both), raises ``event_ops.EventValidationError``
        (the route's 422) before anything is written.
        ``source`` is kept from ``write``: a restored ``auto`` event stays
        ``auto``.
        """
        restored = MonitorEvent(
            timestamp=write.timestamp,
            label=write.label,
            source=write.source,
            color=write.color,
            dash=write.dash,
            id=event_id,
            end_timestamp=write.end_timestamp,
        )
        event_ops.check_event_write(
            None,
            label=restored.label,
            timestamp=restored.timestamp,
            end_timestamp=restored.end_timestamp,
        )

        async def prepare() -> MonitorEvent:
            present = self._store.find_event(event_id)
            if present is not None:
                raise event_ops.EventChanged(EventRecord.model_validate(present.to_dict()))
            if not self._store.allocated(event_id):
                raise event_ops.EventChanged(None)
            # A reused --db holds earlier sessions' ids inside this range.
            if self._db and await self._db.event_id_taken(event_id):
                raise event_ops.EventChanged(None)
            return restored

        async def commit(event: MonitorEvent) -> MonitorEvent:
            if self._db:
                await self._db.restore_event_row(event)
            self._store.note_imported_event(event)
            self.publish(
                {"format": STREAM_FORMAT, "session": self.session_id, "events": [event.to_dict()]}
            )
            return event

        return await event_ops.run_locked_in_phases(
            self.mutation_lock(), prepare=prepare, commit=commit
        )

    async def revert_event(
        self, *, event_id: int, expect: EventRecord | None, write: EventRecord | None
    ) -> MonitorEvent:
        """Move an event from ``expect`` to ``write``, only if it is still ``expect`` (#929).

        The dashboard's undo and redo: ``expect`` is the state the step left
        behind, ``write`` the state to return to, and ``None`` on either side
        means "no event" (``event_ops.revert_leg``). The
        update and delete legs run through :meth:`mutate_event`, whose
        resolver compares the event as it stands under the lock with
        ``event_ops.same_event``; the restore leg is
        :meth:`restore_event`. Any mismatch raises
        ``event_ops.EventChanged`` carrying the actual
        state, with nothing written or published. ``source`` is compared,
        never written, on the update leg. A blank new label raises
        ``event_ops.EventValidationError``, likewise with nothing written.

        Returns the stored event after an update or restore, or the removed
        event after a delete.
        """

        async def mutate(
            resolver: Callable[[EventRecord], EventRecord | None],
        ) -> MonitorEvent | None:
            def resolve(current: MonitorEvent) -> "MonitorEvent | None":
                resolved = resolver(EventRecord.model_validate(current.to_dict()))
                if resolved is None:
                    return None
                return replace(current, **event_ops.editable_fields(resolved))

            return await self.mutate_event(event_id=event_id, resolve=resolve)

        async def restore(record: EventRecord) -> MonitorEvent:
            return await self.restore_event(event_id=event_id, write=record)

        return await event_ops.revert_via(expect, write, restore=restore, mutate=mutate)

    async def update_event(
        self,
        *,
        event_id: int,
        label: str,
        color: str,
        dash: str,
        timestamp: datetime,
        end_timestamp: datetime | None = None,
    ) -> "MonitorEvent | None":
        """Overwrite an event's editable fields. Returns the updated event or None.

        Full-set semantics: this method never guesses. A caller that merges
        onto the CURRENT fields (a partial PATCH, an end) does so in a
        :meth:`mutate_event` resolver instead, so it reads them under the
        lock. ``timestamp`` is REQUIRED so a call site cannot silently keep
        passing the old start while believing it edited it (the 5a
        `interval=None` trap, made structural). A blank *label*, or a span, that
        differs from the event's own and is not valid raises
        ``event_ops.EventValidationError`` (``event_ops.check_event_write``).
        """
        # No check here: replace() runs MonitorEvent.__post_init__, which
        # normalises the colour and refuses a bad colour or dash inside the
        # resolver, and mutate_event's sequence runs event_ops.check_event_write
        # on the result -- both before anything is written.
        written = event_ops.ResolvedEventFields(
            label=label, color=color, dash=dash, timestamp=timestamp, end_timestamp=end_timestamp
        )
        return await self.mutate_event(
            event_id=event_id,
            resolve=lambda current: replace(current, **event_ops.editable_fields(written)),
        )

    # ------------------------------------------------------------------
    # Data access
    # ------------------------------------------------------------------

    def get_series(self) -> dict[str, list[MetricPoint]]:
        """Return a snapshot of all series (metrics and per-process).

        Format: ``{"hostname/label": [MetricPoint(ts, value, meta), ...]}``
        """
        return self._store.snapshot_series()

    def get_chart_map(self) -> dict[str, str]:
        """Return a mapping of series label → chart group key.

        Used by the dashboard to assign historical series (loaded from the
        ``monitor_sessions``/SSE wire) to their correct chart containers
        without requiring ``series_labels()`` on each parser.  The map is
        built lazily as data arrives in ``_process_host_results()``.
        """
        return self._store.snapshot_chart_map()

    def get_dropped_points(self) -> int:
        """How many points the in-memory series have dropped to stay within their cap.

        A memory-only export lacks exactly these; an archive keeps every point.
        """
        return self._store.dropped_points

    def get_events(self) -> list[MonitorEvent]:
        """Return all recorded events in chronological order."""
        return self._store.events()

    def get_tunnel_records(self) -> list[TunnelRecord]:
        """Last known tunnel set (sorted by id) — the export producer's input."""
        return list(self._tunnels)

    def get_log_events(self) -> "list[dict[str, Any]]":
        """JSON-safe log-event rows for the ``monitor_sessions``/SSE wire and export.

        Shape per row: ``{"timestamp", "host", "tab", "fields"}`` —
        the ``LogEventRecord`` spelling, insertion-ordered per (host, tab) ring.
        """
        return [
            {"timestamp": ev.ts.isoformat(), "host": host, "tab": tab, "fields": dict(ev.fields)}
            for host, tab, ev in self._store.snapshot_log_events()
        ]

    def get_meta_model(self) -> MonitorMeta:
        """Return the typed internal meta model (see get_meta for the dict form).

        Not served at any endpoint directly — see :class:`~otto.models.monitor.MonitorMeta`.
        """
        # Derive host names from series keys (all series, including proc)
        hosts = self._store.hosts_from_series()
        # Fall back to the list of live hosts if no data has arrived yet
        if not hosts and self._hosts:
            hosts = [h.name for h in self._hosts]

        # Build ordered tabs list from all views (shell parsers + SNMP
        # descriptors), preserving first-encountered tab order. A table
        # parser (table_columns set) contributes a kind="table" tab and no
        # ChartSpec; tables own their tab outright, so an id collision with
        # any other view is a config bug worth failing loudly on.
        tabs: dict[str, TabSpec] = {}
        for v in self._views:
            tab_id = getattr(v, "tab", "metrics")
            tab_label = getattr(v, "tab_label", "Metrics")
            table_columns = getattr(v, "table_columns", None)
            if table_columns is not None:
                if tab_id in tabs:
                    raise ValueError(
                        f"table parser tab {tab_id!r} collides with another tab; "
                        "table parsers must declare their own tab id"
                    )
                tabs[tab_id] = TabSpec(
                    id=tab_id,
                    label=tab_label,
                    metrics=[],
                    kind="table",
                    columns=list(table_columns),
                )
                continue
            if tab_id not in tabs:
                tabs[tab_id] = TabSpec(id=tab_id, label=tab_label, metrics=[])
            elif tabs[tab_id].kind == "table":
                raise ValueError(
                    f"chart parser tab {tab_id!r} collides with a table tab; "
                    "table parsers must have their own tab id"
                )
            tabs[tab_id].metrics.append(v.chart)

        metrics = [
            ChartSpec(
                label=v.chart,
                y_title=v.y_title,
                unit=v.unit,
                # Shell views key off the command; SNMP views off the OID.
                command=getattr(v, "command", None) or getattr(v, "oid", ""),
                chart=v.chart,
                interval=getattr(v, "interval", None),
                max_series=getattr(v, "max_series", DEFAULT_MAX_SERIES_PER_CHART),
            )
            for v in self._views
            if getattr(v, "table_columns", None) is None
        ]
        return MonitorMeta(
            hosts=hosts,
            live=bool(self._hosts),  # False for a review/scripted collector (no live hosts)
            metrics=metrics,
            tabs=list(tabs.values()),
            interval=self._global_interval,
        )

    def get_meta(self) -> dict[str, Any]:
        """Return metadata for the dashboard (host names, metric labels/units, tabs)."""
        return self.get_meta_model().model_dump(mode="json")

    # ------------------------------------------------------------------
    # SSE pub/sub
    # ------------------------------------------------------------------

    def subscribe(self) -> "asyncio.Queue[dict[str, Any]]":
        """Register a new SSE subscriber and return its queue."""
        return self._broadcast.subscribe()

    def unsubscribe(self, *, q: "asyncio.Queue[dict[str, Any]]") -> None:
        """Remove ``q`` from the SSE subscriber list so it receives no further pushes."""
        self._broadcast.unsubscribe(q)

    def publish(self, payload: dict[str, Any], *, observed_at: str | None = None) -> str:
        """Push *payload* to every SSE subscriber, stamped: the ONE publish.

        Every frame goes out through here, live and review alike, so no
        publish site can forget the stamp. ``observed_at`` defaults to
        :func:`observed_now`; a caller passes its own when the payload
        already carries the same stamp inside it (a review source frame's
        state), so the two are one read. Returns the stamp.
        """
        stamp = observed_now() if observed_at is None else observed_at
        self._broadcast.publish({**payload, "observed_at": stamp})
        return stamp
