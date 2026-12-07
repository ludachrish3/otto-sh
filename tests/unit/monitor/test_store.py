"""MetricStore — in-memory series/chart-map/event bookkeeping."""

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
    store.append_point("host1/Overall CPU", _point(1.0), label="Overall CPU", chart="CPU")
    store.append_point("host1/Overall CPU", _point(2.0), label="Overall CPU", chart="CPU")
    assert [p.value for p in store.snapshot_series()["host1/Overall CPU"]] == [1.0, 2.0]
    assert store.snapshot_chart_map() == {"Overall CPU": "CPU"}


def test_snapshot_is_a_copy() -> None:
    store = MetricStore()
    store.append_point("h/x", _point(1.0), label="x", chart="X")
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
    store.append_point("host2/CPU", _point(1.0), label="CPU", chart="CPU")
    store.append_point("host1/CPU", _point(1.0), label="CPU", chart="CPU")
    store.append_point("bare-label", _point(1.0), label="bare-label", chart="X")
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
        store.append_point("host1/CPU", _point(1.0), label="CPU", chart="CPU")
        store.append_log_event("host2", "syslog", _ev(1))
        store.append_log_event("host1", "syslog", _ev(2))  # already in series hosts
        assert store.hosts_from_series() == ["host1", "host2"]


class TestSeriesBound:
    """Per-series points are capped (memory backstop; the DB keeps everything)."""

    def test_series_drops_oldest_at_cap(self):
        from datetime import datetime, timedelta, timezone

        from otto.models import MetricPoint
        from otto.monitor.store import _SERIES_POINTS_MAX, MetricStore

        t0 = datetime(2026, 8, 3, tzinfo=timezone.utc)
        store = MetricStore()
        for i in range(_SERIES_POINTS_MAX + 10):
            point = MetricPoint(ts=t0 + timedelta(seconds=i), value=float(i))
            store.append_point("h/x", point, label="x", chart="c")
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
        store.append_point("h/x", _point(float(value)), label="x", chart="X")
    store.append_point("h/y", _point(1.0), label="y", chart="Y")
    assert store.dropped_points == 3
    assert [p.value for p in store.snapshot_series()["h/x"]] == [3.0, 4.0]
