"""MetricStore — in-memory series/chart-map/event bookkeeping."""

import tracemalloc
from datetime import datetime, timedelta, timezone

import pytest

from otto.models import MetricPoint
from otto.monitor.event_ops import MAX_SAFE_EVENT_ID, IdsExhausted
from otto.monitor.events import MonitorEvent
from otto.monitor.parsers import LogEvent
from otto.monitor.store import MetricStore

TS = datetime(2026, 7, 2, 12, 0, 0, tzinfo=timezone.utc)


def _point(value: float) -> MetricPoint:
    return MetricPoint.model_construct(ts=TS, value=value, meta=None)


def test_append_point_creates_series_and_chart_map() -> None:
    store = MetricStore()
    store.append_point("host1/Overall CPU", TS, 1.0, label="Overall CPU", chart="CPU")
    store.append_point("host1/Overall CPU", TS, 2.0, label="Overall CPU", chart="CPU")
    assert [p.value for p in store.snapshot_series()["host1/Overall CPU"]] == [1.0, 2.0]
    assert store.snapshot_chart_map() == {"Overall CPU": "CPU"}


def test_snapshot_is_a_copy() -> None:
    store = MetricStore()
    store.append_point("h/x", TS, 1.0, label="x", chart="X")
    snap = store.snapshot_series()
    snap["h/x"].append(_point(9.9))
    assert len(store.snapshot_series()["h/x"]) == 1


def test_counter_stays_ahead_of_every_assigned_id() -> None:
    store = MetricStore()
    e1 = store.add_event(MonitorEvent(timestamp=TS, label="a"), rowid=0)
    e2 = store.add_event(MonitorEvent(timestamp=TS, label="b"), rowid=7)
    e3 = store.add_event(MonitorEvent(timestamp=TS, label="c"), rowid=0)
    assert (e1.id, e2.id, e3.id) == (1, 7, 8)
    assert store.allocated(8)
    assert not store.allocated(9)


def test_restoring_an_old_id_never_raises_the_ceiling() -> None:
    store = MetricStore()
    e1 = store.add_event(MonitorEvent(timestamp=TS, label="a"), rowid=0)
    store.remove_event(e1.id)
    store.note_imported_event(MonitorEvent(timestamp=TS, label="a", id=1))
    assert not store.allocated(2)


def test_hosts_from_series_ignores_bare_labels() -> None:
    store = MetricStore()
    store.append_point("host2/CPU", TS, 1.0, label="CPU", chart="CPU")
    store.append_point("host1/CPU", TS, 1.0, label="CPU", chart="CPU")
    store.append_point("bare-label", TS, 1.0, label="bare-label", chart="X")
    assert store.hosts_from_series() == ["host1", "host2"]


def test_remove_and_find_event() -> None:
    store = MetricStore()
    ev = store.add_event(MonitorEvent(timestamp=TS, label="a"), rowid=0)
    assert store.find_event(ev.id) is ev
    assert store.remove_event(ev.id) is True
    assert store.remove_event(ev.id) is False
    assert store.find_event(ev.id) is None


def _ev(second: int) -> LogEvent:
    return LogEvent(
        ts=datetime(2026, 7, 4, 12, 0, second, tzinfo=timezone.utc),
        fields={"message": f"row {second}"},
    )


class TestLogEventRing:
    def test_append_and_snapshot_roundtrip(self) -> None:
        store = MetricStore()
        store.append_log_event("host1", "syslog", _ev(1))
        store.append_log_event("host1", "syslog", _ev(2))
        store.append_log_event("host2", "syslog", _ev(3))
        assert store.snapshot_log_events() == [
            ("host1", "syslog", _ev(1)),
            ("host1", "syslog", _ev(2)),
            ("host2", "syslog", _ev(3)),
        ]

    def test_ring_caps_at_1000_dropping_oldest(self) -> None:
        store = MetricStore()
        for i in range(1001):
            store.append_log_event(
                "h",
                "t",
                LogEvent(
                    ts=datetime(2026, 7, 4, tzinfo=timezone.utc) + timedelta(seconds=i),
                    fields={"i": str(i)},
                ),
            )
        rows = [ev for _, _, ev in store.snapshot_log_events()]
        assert len(rows) == 1000
        assert rows[0].fields["i"] == "1"  # row 0 dropped

    def test_hosts_from_series_includes_log_events_only_host(self) -> None:
        """A host that produced only log events (no chart series) is still visible."""
        store = MetricStore()
        store.append_log_event("host9", "syslog", _ev(1))
        assert store.hosts_from_series() == ["host9"]

    def test_hosts_from_series_unions_series_and_log_event_hosts(self) -> None:
        store = MetricStore()
        store.append_point("host1/CPU", TS, 1.0, label="CPU", chart="CPU")
        store.append_log_event("host2", "syslog", _ev(1))
        store.append_log_event("host1", "syslog", _ev(2))  # already in series hosts
        assert store.hosts_from_series() == ["host1", "host2"]


class TestSeriesBound:
    """Per-series points are capped (memory backstop; the DB keeps everything)."""

    def test_series_drops_oldest_at_cap(self):
        from datetime import datetime, timedelta, timezone

        from otto.monitor.store import _SERIES_POINTS_MAX, MetricStore

        t0 = datetime(2026, 8, 3, tzinfo=timezone.utc)
        store = MetricStore()
        for i in range(_SERIES_POINTS_MAX + 10):
            store.append_point("h/x", t0 + timedelta(seconds=i), float(i), label="x", chart="c")
        pts = store.snapshot_series()["h/x"]
        assert len(pts) == _SERIES_POINTS_MAX
        assert pts[0].value == 10.0, "oldest ten aged out"
        assert pts[-1].value == float(_SERIES_POINTS_MAX + 9)


def test_add_event_refuses_once_ids_are_exhausted() -> None:
    store = MetricStore()
    store.add_event(MonitorEvent(timestamp=TS, label="a"), rowid=MAX_SAFE_EVENT_ID)
    with pytest.raises(IdsExhausted):
        store.add_event(MonitorEvent(timestamp=TS, label="b"), rowid=0)
    assert [e.label for e in store.events()] == ["a"]


def test_dropped_points_counts_overflow(monkeypatch) -> None:
    """Each point pushed out of a full series counts once; a series with room drops none."""
    monkeypatch.setattr("otto.monitor.store._SERIES_POINTS_MAX", 2)
    store = MetricStore()
    for value in range(5):
        store.append_point("h/x", TS, float(value), label="x", chart="X")
    store.append_point("h/y", TS, 1.0, label="y", chart="Y")
    assert store.dropped_points == 3
    assert [p.value for p in store.snapshot_series()["h/x"]] == [3.0, 4.0]


def test_snapshot_returns_each_sample_as_appended() -> None:
    """Columns in, ``MetricPoint`` out: every field of every sample, in order."""
    store = MetricStore()
    later = TS + timedelta(seconds=1)
    store.append_point("h/x", TS, 1.0, {"Used": "1 G"}, label="x", chart="X")
    store.append_point("h/x", later, 2.5, None, label="x", chart="X")
    points = store.snapshot_series()["h/x"]
    assert [(p.ts, p.value, p.meta) for p in points] == [
        (TS, 1.0, {"Used": "1 G"}),
        (later, 2.5, None),
    ]
    assert all(isinstance(p, MetricPoint) for p in points)


def test_an_unchanged_meta_is_stored_once() -> None:
    """A meta equal to the series' newest is that dict again; a changed one is its own."""
    store = MetricStore()
    for meta in ({"Drops": "0"}, {"Drops": "0"}, {"Drops": "0"}, {"Drops": "1"}, None):
        store.append_point("h/eth0", TS, 1.0, meta, label="eth0", chart="Net")
    metas = [meta for _ts, _value, meta in store.series["h/eth0"].rows()]
    assert metas == [{"Drops": "0"}] * 3 + [{"Drops": "1"}, None]
    assert metas[0] is metas[1] is metas[2]
    assert metas[3] is not metas[2]


def test_a_stored_sample_costs_a_few_slots_not_an_object() -> None:
    """Memory per sample is bounded: about three slots and the value, not ~600 bytes.

    A live run keeps every sample of every series until the per-series cap,
    so this is the cost that multiplies by hosts x series x hours. Samples
    arrive as the collector sends them: one timestamp object per tick, shared
    by every series that tick fed, and a meta that repeats until it changes.
    """
    series, ticks = 20, 1000
    started = not tracemalloc.is_tracing()
    if started:
        tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        store = MetricStore()
        for tick in range(ticks):
            ts = TS + timedelta(seconds=tick)
            meta = {"Packets": str(tick // 10)}  # a new value every tenth tick
            for n in range(series):
                store.append_point(f"h/s{n}", ts, float(tick), meta, label=f"s{n}", chart="C")
        per_sample = (tracemalloc.get_traced_memory()[0] - before) / (series * ticks)
    finally:
        if started:
            tracemalloc.stop()
    assert len(store.series) == series
    # Three ring slots (~8 B each), the float (24 B), the tick's timestamp
    # shared across the series, and a tenth of a small dict: ~80 B. A
    # MetricPoint per sample was ~600 B before any meta.
    assert per_sample < 120, f"{per_sample:.0f} B per stored sample"


def test_snapshot_metadata_is_independent_for_each_sample() -> None:
    store = MetricStore()
    for value in (1.0, 2.0):
        store.append_point("h/x", TS, value, {"counts": [1]}, label="x", chart="X")
    first, second = store.snapshot_series()["h/x"]
    assert first.meta is not None
    first.meta["counts"].append(2)
    assert second.meta == {"counts": [1]}
    assert store.snapshot_series()["h/x"][0].meta == {"counts": [1]}
