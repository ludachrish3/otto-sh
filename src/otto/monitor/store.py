"""MetricStore — the monitor's in-memory time-series and event state.

Series are keyed ``"hostname/label"`` (bare ``label`` for historical imports
without a host column). Extracted from MetricCollector; the event-id counter
stays ahead of every assigned id (see test_store.py).

A series is held as columns (:class:`SeriesColumns`), not as one
:class:`~otto.models.monitor.MetricPoint` per sample: a live run stores every
sample of every series of every host for as long as it runs, and a pydantic
model per sample cost about 600 bytes before its hover meta. The columns cost
three pointers a sample plus the value; the timestamp is the tick's own object,
shared by every series that tick fed, and a meta equal to the series' previous
one is that same object again. :meth:`MetricStore.snapshot_series` still hands
out ``MetricPoint`` objects, built when asked.
"""

from collections import deque
from collections.abc import Iterator
from copy import deepcopy
from datetime import datetime
from typing import Any

from ..models.monitor import MetricPoint
from .event_ops import EventIdCounter
from .events import MonitorEvent
from .parsers import LogEvent

# Rows kept in memory per (host, tab) table — the DB keeps everything.
_LOG_RING_MAX = 1000

# Points kept in memory per series — the DB keeps everything, so only the
# LIVE view and live exports age out (a ~27h horizon at 2 s ticks); a review
# opened from the DB archive is always complete. Memory backstop for
# multi-day live runs, which previously grew without bound.
_SERIES_POINTS_MAX = 50_000

MetricRow = tuple[datetime, float, "dict[str, Any] | None"]
"""One stored sample as ``(ts, value, meta)``, the fields of a ``MetricPoint``."""


class SeriesColumns:
    """One series' newest samples, at most *maxlen* of them, oldest first.

    Three parallel rings, one per ``MetricPoint`` field, so a sample costs a
    slot in each rather than an object of its own. A meta equal to the newest
    sample's is stored as that same dict: a series whose hover text does not
    change from tick to tick (an idle interface's packet counts, a disk's
    total) holds one dict for the whole run of equal ticks, not one per tick.
    Readers therefore get dicts that several samples share, exactly as the
    timestamp is shared across series; nothing in otto writes to a stored
    sample's meta, and nothing may.
    """

    __slots__ = ("_metas", "_ts", "_values")

    def __init__(self, maxlen: int) -> None:
        self._ts: deque[datetime] = deque(maxlen=maxlen)
        self._values: deque[float] = deque(maxlen=maxlen)
        self._metas: deque[dict[str, Any] | None] = deque(maxlen=maxlen)

    def __len__(self) -> int:
        return len(self._values)

    def append(self, ts: datetime, value: float, meta: "dict[str, Any] | None") -> bool:
        """Store one sample; return whether a full series pushed its oldest out to take it."""
        if meta is not None and self._metas:
            newest = self._metas[-1]
            if newest is not None and newest == meta:
                meta = newest
        dropped = len(self._values) == self._values.maxlen
        self._ts.append(ts)
        self._values.append(value)
        self._metas.append(meta)
        return dropped

    def rows(self) -> Iterator[MetricRow]:
        """Yield every stored sample as ``(ts, value, meta)``, oldest first.

        A live view of the rings: consume it before the next append (no
        ``await`` in between), or take ``list(...)`` of it first.
        """
        return zip(self._ts, self._values, self._metas, strict=True)


class MetricStore:
    """In-memory series, chart map, and events for one collector."""

    def __init__(self) -> None:
        self.series: dict[str, SeriesColumns] = {}
        self.chart_map: dict[str, str] = {}
        self._events: list[MonitorEvent] = []
        self._ids = EventIdCounter()
        self.log_events: dict[tuple[str, str], deque[LogEvent]] = {}
        self.dropped_points = 0
        """Points pushed out of a full series since this store was made."""

    def append_point(
        self,
        key: str,
        ts: datetime,
        value: float,
        meta: "dict[str, Any] | None" = None,
        *,
        label: str,
        chart: str,
    ) -> None:
        """Store one sample, creating the series lazily, and record its chart group.

        A full series drops its oldest sample to take the new one, and
        :attr:`dropped_points` counts it.
        """
        ring = self.series.get(key)
        if ring is None:
            ring = self.series[key] = SeriesColumns(_SERIES_POINTS_MAX)
        if ring.append(ts, value, meta):
            self.dropped_points += 1
        self.chart_map[label] = chart

    def append_log_event(self, host: str, tab: str, event: LogEvent) -> None:
        """Store one log-event row in the per-(host, tab) ring (oldest drop at capacity)."""
        ring = self.log_events.setdefault((host, tab), deque(maxlen=_LOG_RING_MAX))
        ring.append(event)

    def snapshot_log_events(self) -> list[tuple[str, str, LogEvent]]:
        """Return every ring's rows as (host, tab, event) triples, insertion-ordered per ring."""
        return [
            (host, tab, event) for (host, tab), ring in self.log_events.items() for event in ring
        ]

    def snapshot_series(self) -> dict[str, list[MetricPoint]]:
        """Return a copy of every series as ``MetricPoint`` lists, safe for a caller to mutate.

        The points are built here, one per stored sample; a reader that only
        walks the samples once (an export) reads :meth:`series_rows` instead.
        """
        construct = MetricPoint.model_construct
        return {
            key: [
                construct(ts=ts, value=value, meta=deepcopy(meta) if meta is not None else None)
                for ts, value, meta in ring.rows()
            ]
            for key, ring in self.series.items()
        }

    def series_rows(self) -> Iterator[tuple[str, Iterator[MetricRow]]]:
        """Yield ``(key, rows)`` for every series, its rows ``(ts, value, meta)`` oldest first.

        Live views (see :meth:`SeriesColumns.rows`): walk them without an
        ``await`` in between, so no sample lands mid-walk.
        """
        for key, ring in self.series.items():
            yield key, ring.rows()

    def snapshot_chart_map(self) -> dict[str, str]:
        """Return a copy of the series-label → chart-key map."""
        return dict(self.chart_map)

    def events(self) -> list[MonitorEvent]:
        """Return a copy of all recorded events in insertion order."""
        return list(self._events)

    def find_event(self, event_id: int) -> MonitorEvent | None:
        """Return the event with this id, or ``None`` if it is not tracked."""
        return next((e for e in self._events if e.id == event_id), None)

    def add_event(self, event: MonitorEvent, rowid: int) -> MonitorEvent:
        """Assign the id (DB rowid wins, else the counter) and store; the counter stays ahead."""
        if rowid:
            self._ids.note(rowid)
            event.id = rowid
        else:
            event.id = self._ids.take()
        self._track(event)
        return event

    def note_imported_event(self, event: MonitorEvent) -> None:
        """Track an event loaded from a file, keeping the id counter ahead of it."""
        self._track(event)

    def _track(self, event: MonitorEvent) -> None:
        """Store ``event`` and keep the counter ahead of its id (never lowered)."""
        self._ids.note(event.id)
        self._events.append(event)

    def allocated(self, event_id: int) -> bool:
        """Report whether ``event_id`` was handed out or imported (``EventIdCounter.allocated``)."""
        return self._ids.allocated(event_id)

    def remove_event(self, event_id: int) -> bool:
        """Remove the event with this id. Returns True if found and removed."""
        for i, ev in enumerate(self._events):
            if ev.id == event_id:
                self._events.pop(i)
                return True
        return False

    def hosts_from_series(self) -> list[str]:
        """Return sorted unique hostnames from series keys and log-event rings."""
        hosts = {key.split("/")[0] for key in self.series if "/" in key}
        hosts.update(host for host, _tab in self.log_events)
        return sorted(hosts)
