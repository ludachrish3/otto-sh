"""Log-sourced parsers: timestamp parsing, high-water dedup, CSV metrics."""

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from otto.monitor import log_sourced
from otto.monitor.log_sourced import (
    CsvMetricParser,
    HighWaterMark,
    ProvisionalTail,
    RegexLogEventParser,
    parse_timestamp,
)
from otto.monitor.parsers import LogEvent, ParseContext

T0 = datetime(2026, 7, 4, 12, 0, 0, tzinfo=timezone.utc)


def _utc(*fields: int) -> datetime:
    return datetime(*fields, tzinfo=timezone.utc)


def _at(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    """Let the parsers run at *now*: a date without a year gets one from the clock."""

    class _FixedClock(datetime):
        @classmethod
        def now(cls, tz: "tzinfo | None" = None) -> "_FixedClock":
            return cls.fromtimestamp(now.timestamp(), tz=tz)

    monkeypatch.setattr(log_sourced, "datetime", _FixedClock)


class TestParseTimestamp:
    def test_auto_epoch(self) -> None:
        assert parse_timestamp("1751630400") == datetime.fromtimestamp(1751630400, tz=timezone.utc)

    def test_auto_iso_aware(self) -> None:
        assert parse_timestamp("2026-07-04T12:00:00+00:00") == T0

    def test_auto_iso_naive_is_utc(self) -> None:
        assert parse_timestamp("2026-07-04 12:00:00") == T0

    def test_iso_z_suffix(self) -> None:
        assert parse_timestamp("2026-07-04T12:00:00Z", "iso") == T0

    def test_epoch_mode_rejects_iso(self) -> None:
        assert parse_timestamp("2026-07-04T12:00:00", "epoch") is None

    def test_strptime_format(self) -> None:
        assert parse_timestamp("2026/07/04 12:00:00", "%Y/%m/%d %H:%M:%S") == T0

    @pytest.mark.parametrize(
        ("now", "text", "expected"),
        [
            (_utc(2026, 8, 1), "Jul  4 12:00:00", T0),
            (T0, "Jul  4 12:00:00", T0),
            # up to two days ahead is a clock that differs, more is a line of the year before
            (T0 - timedelta(days=2), "Jul  4 12:00:00", T0),
            (T0 - timedelta(days=2, seconds=1), "Jul  4 12:00:00", _utc(2025, 7, 4, 12)),
            (_utc(2027, 1, 1), "Jul  4 12:00:00", T0),
            (_utc(2027, 1, 1, 0, 10), "Dec 31 23:59:00", _utc(2026, 12, 31, 23, 59)),
            # a leap day only in a year that has one
            (_utc(2028, 3, 1), "Feb 29 06:00:00", _utc(2028, 2, 29, 6)),
            (_utc(2027, 3, 1), "Feb 29 06:00:00", None),
            (_utc(2028, 1, 1), "Feb 29 06:00:00", None),
        ],
    )
    def test_a_date_without_a_year_is_the_latest_one_that_is_not_in_the_future(
        self, monkeypatch: pytest.MonkeyPatch, now: datetime, text: str, expected: "datetime | None"
    ) -> None:
        _at(monkeypatch, now)
        assert parse_timestamp(text, "%b %d %H:%M:%S") == expected

    def test_garbage_is_none(self) -> None:
        assert parse_timestamp("not a time") is None

    def test_composite_year_directive_returns_none_not_raise(self) -> None:
        # %c carries its own year, colliding with the injected %Y at
        # regex-compile time — must degrade to None, never raise.
        assert parse_timestamp("Sun Jul  4 12:00:00 2026", "%c") is None


class TestHighWaterMark:
    def test_first_pass_emits_all_sorted(self) -> None:
        hwm: HighWaterMark = HighWaterMark()
        rows = [(T0 + timedelta(seconds=2), "b"), (T0, "a")]
        assert hwm.advance(rows) == [(T0, "a"), (T0 + timedelta(seconds=2), "b")]

    def test_reread_of_same_window_emits_nothing(self) -> None:
        hwm: HighWaterMark = HighWaterMark()
        rows = [(T0, "a"), (T0 + timedelta(seconds=2), "b")]
        hwm.advance(rows)
        assert hwm.advance(rows) == []

    def test_overlapping_window_emits_only_newer(self) -> None:
        hwm: HighWaterMark = HighWaterMark()
        hwm.advance([(T0, "a"), (T0 + timedelta(seconds=2), "b")])
        third = (T0 + timedelta(seconds=4), "c")
        assert hwm.advance([(T0 + timedelta(seconds=2), "b"), third]) == [third]

    def test_rotation_new_rows_still_newer(self) -> None:
        """Rotation/truncation: the mark keys on timestamps, not offsets."""
        hwm: HighWaterMark = HighWaterMark()
        hwm.advance([(T0, "old")])
        fresh = (T0 + timedelta(seconds=1), "post-rotate")
        assert hwm.advance([fresh]) == [fresh]


class TestProvisionalTail:
    """Direct unit tests of the hold-until-confirmed mechanism, independent of
    any parser's line format."""

    def test_trailing_newline_emits_final_line_immediately(self) -> None:
        tail = ProvisionalTail()
        assert tail.lines("A\nB\n") == ["A", "B"]

    def test_no_trailing_newline_holds_final_line(self) -> None:
        tail = ProvisionalTail()
        assert tail.lines("A\nB") == ["A"]

    def test_unchanged_reread_emits_the_pending_line(self) -> None:
        # Every read carries the whole window (like a real `tail -n N`), so
        # already-confirmed lines like "A" reappear on every read; only the
        # final line's hold status is at issue.
        tail = ProvisionalTail()
        assert tail.lines("A\nB") == ["A"]  # B held
        assert tail.lines("A\nB") == ["A", "B"]  # unchanged — B confirmed, emits

    def test_changed_reread_holds_the_new_pending_and_drops_the_old(self) -> None:
        tail = ProvisionalTail()
        assert tail.lines("A\nB") == ["A"]  # B held
        assert tail.lines("A\nBX") == ["A"]  # "BX" != pending "B" — held, "B" never emits
        assert tail.lines("A\nBX") == ["A", "BX"]  # confirmed unchanged this time

    def test_new_lines_after_pending_emit_and_pending_advances(self) -> None:
        tail = ProvisionalTail()
        assert tail.lines("A\nB") == ["A"]  # B held
        assert tail.lines("A\nB\nC") == ["A", "B"]  # B confirmed unchanged; C is the new pending


SYSLOG_PATTERN = r"^(?P<ts>\S+) (?P<loghost>\S+) (?P<proc>[^:\[]+)(?:\[\d+\])?: (?P<message>.*)$"


def _syslog() -> RegexLogEventParser:
    return RegexLogEventParser(
        "tail -n 200 /var/log/syslog",
        pattern=SYSLOG_PATTERN,
        tab="syslog",
        tab_label="Syslog",
    )


class TestRegexLogEventParser:
    def test_declares_table_columns_in_pattern_order(self) -> None:
        p = _syslog()
        assert p.table_columns == ["loghost", "proc", "message"]
        assert p.tab == "syslog"
        assert p.chart == "Syslog"
        assert p.parse("anything", ctx=ParseContext()) == {}

    def test_named_groups_become_fields(self) -> None:
        line = "2026-07-04T12:00:00+00:00 vm1 sshd[142]: session opened\n"
        tick = _syslog().parse_tick(line, ctx=ParseContext())
        assert tick.samples == []
        assert tick.events == [
            LogEvent(
                ts=T0,
                fields={"loghost": "vm1", "proc": "sshd", "message": "session opened"},
            )
        ]

    def test_nonmatching_lines_skipped(self) -> None:
        out = "not a syslog line\n2026-07-04T12:00:00Z vm1 cron: job ran\n"
        tick = _syslog().parse_tick(out, ctx=ParseContext())
        assert len(tick.events) == 1
        assert tick.events[0].fields["proc"] == "cron"

    def test_events_sorted_ascending_and_hwm_dedups_rereads(self) -> None:
        p = _syslog()
        out = "2026-07-04T12:00:05Z vm1 a: second\n2026-07-04T12:00:00Z vm1 a: first\n"
        first = p.parse_tick(out, ctx=ParseContext()).events
        assert [e.fields["message"] for e in first] == ["first", "second"]
        assert p.parse_tick(out, ctx=ParseContext()).events == []
        grown = out + "2026-07-04T12:00:10Z vm1 a: third\n"
        assert [e.fields["message"] for e in p.parse_tick(grown, ctx=ParseContext()).events] == [
            "third"
        ]

    def test_strptime_ts_format(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _at(monkeypatch, _utc(2026, 8, 1))
        p = RegexLogEventParser(
            "tail -n 200 /var/log/messages",
            pattern=r"^(?P<ts>\w+ +\d+ [\d:]+) (?P<message>.*)$",
            tab="messages",
            tab_label="Messages",
            ts_format="%b %d %H:%M:%S",
        )
        tick = p.parse_tick("Jul  4 12:00:00 classic syslog body\n", ctx=ParseContext())
        assert len(tick.events) == 1
        assert tick.events[0].ts == T0

    def test_unparsable_timestamp_skips_line(self) -> None:
        tick = _syslog().parse_tick("garbage vm1 a: hi\n", ctx=ParseContext())
        assert tick.events == []

    def test_final_line_held_until_reread_confirms_it_unchanged(self) -> None:
        """No trailing newline: the final line is provisional, not dropped — it
        emits once a subsequent read shows it byte-identical (worst case one poll
        interval of latency for the newest row)."""
        p = _syslog()
        line = "2026-07-04T12:00:00Z vm1 sshd[142]: session opened"  # no trailing \n
        first = p.parse_tick(line, ctx=ParseContext())
        assert first.events == []
        second = p.parse_tick(line, ctx=ParseContext())
        assert [e.fields["message"] for e in second.events] == ["session opened"]

    def test_torn_then_completed_emits_once_with_the_correct_message(self) -> None:
        """A mid-write read can torn-truncate the greedy message group and still
        match. The torn line is held; its completed successor (also without a
        trailing newline) differs and is held in turn; only the stabilized,
        correct line ever emits."""
        p = _syslog()
        torn = "2026-07-04T12:00:00Z vm1 sshd[142]: session op"  # no trailing \n
        assert p.parse_tick(torn, ctx=ParseContext()).events == []
        completed = "2026-07-04T12:00:00Z vm1 sshd[142]: session opened"  # still no \n
        second = p.parse_tick(completed, ctx=ParseContext())
        assert second.events == []  # differs from the torn pending — held again
        third = p.parse_tick(completed, ctx=ParseContext())
        assert [e.fields["message"] for e in third.events] == ["session opened"]

    def test_ts_group_must_exist(self) -> None:
        with pytest.raises(ValueError, match="no named group 'ts'"):
            RegexLogEventParser("tail x", pattern=r"(?P<message>.*)", tab="t", tab_label="T")

    def test_needs_a_column_besides_the_timestamp(self) -> None:
        with pytest.raises(ValueError, match="at least one named group besides"):
            RegexLogEventParser("tail x", pattern=r"(?P<ts>\S+)", tab="t", tab_label="T")


def _csv() -> CsvMetricParser:
    return CsvMetricParser(
        "cat /var/log/perf/net.csv",
        columns=["rx_kbps", "tx_kbps"],
        chart="Cron net digest",
        tab="network",
        tab_label="Network",
        unit="kb/s",
        interval=60,
    )


class TestCsvMetricParser:
    def test_declares_its_registry_metadata(self) -> None:
        p = _csv()
        assert p.command == "cat /var/log/perf/net.csv"
        assert p.chart == "Cron net digest"
        assert p.interval == 60
        assert p.table_columns is None  # a CHART parser, not a table parser
        assert p.parse("anything", ctx=ParseContext()) == {}

    def test_epoch_and_iso_rows_become_timed_samples(self) -> None:
        out = "1751630400,10,20\n2026-07-04T12:00:05+00:00,11,21\n"
        tick = _csv().parse_tick(out, ctx=ParseContext())
        assert tick.events == []
        assert [s.ts for s in tick.samples] == [
            datetime.fromtimestamp(1751630400, tz=timezone.utc),
            datetime(2026, 7, 4, 12, 0, 5, tzinfo=timezone.utc),
        ]
        assert tick.samples[0].series["rx_kbps"].value == 10.0
        assert tick.samples[0].series["tx_kbps"].value == 20.0

    def test_samples_sorted_ascending(self) -> None:
        out = "2026-07-04T12:00:05,11,21\n2026-07-04T12:00:00,10,20\n"
        tick = _csv().parse_tick(out, ctx=ParseContext())
        assert [s.ts for s in tick.samples] == sorted(s.ts for s in tick.samples)

    def test_high_water_dedup_across_rereads(self) -> None:
        p = _csv()
        out = "2026-07-04T12:00:00,10,20\n2026-07-04T12:00:05,11,21\n"
        assert len(p.parse_tick(out, ctx=ParseContext()).samples) == 2
        # Same window re-read: nothing new.
        assert p.parse_tick(out, ctx=ParseContext()).samples == []
        # One new line appended: only it emits.
        grown = out + "2026-07-04T12:00:10,12,22\n"
        fresh = p.parse_tick(grown, ctx=ParseContext()).samples
        assert [s.ts for s in fresh] == [datetime(2026, 7, 4, 12, 0, 10, tzinfo=timezone.utc)]

    def test_restart_backfills_full_window(self) -> None:
        """A fresh parser instance (monitor restart) re-emits the whole file."""
        out = "".join(f"2026-07-04T12:00:{s:02d},1,2\n" for s in range(10))
        assert len(_csv().parse_tick(out, ctx=ParseContext()).samples) == 10

    def test_header_torn_and_malformed_lines_skipped(self) -> None:
        out = (
            "timestamp,rx_kbps,tx_kbps\n"  # header: first col not a timestamp
            "2026-07-04T12:00:00,10,20\n"  # good
            "2026-07-04T12:00:05,11\n"  # column mismatch (torn/partial)
            "2026-07-04T12:00:10,eleven,21\n"  # non-numeric value
            "garbage\n"
        )
        tick = _csv().parse_tick(out, ctx=ParseContext())
        assert len(tick.samples) == 1
        assert tick.samples[0].ts == datetime(2026, 7, 4, 12, 0, 0, tzinfo=timezone.utc)

    def test_torn_line_reemits_whole_next_tick(self) -> None:
        """The mark never passes a skipped line, so its completed form emits later."""
        p = _csv()
        p.parse_tick("2026-07-04T12:00:00,10,20\n2026-07-04T12:00:05,11\n", ctx=ParseContext())
        fresh = p.parse_tick(
            "2026-07-04T12:00:00,10,20\n2026-07-04T12:00:05,11,21\n", ctx=ParseContext()
        ).samples
        assert [s.ts for s in fresh] == [datetime(2026, 7, 4, 12, 0, 5, tzinfo=timezone.utc)]

    def test_final_line_held_until_reread_confirms_it_unchanged(self) -> None:
        """No trailing newline: the final line is provisional, not dropped — it
        emits once a subsequent read shows it byte-identical."""
        p = _csv()
        out = "2026-07-04T12:00:00,10,20\n2026-07-04T12:00:05,11,21"  # no trailing \n
        first = p.parse_tick(out, ctx=ParseContext())
        assert [s.ts for s in first.samples] == [
            datetime(2026, 7, 4, 12, 0, 0, tzinfo=timezone.utc)
        ]
        second = p.parse_tick(out, ctx=ParseContext())
        assert [s.ts for s in second.samples] == [
            datetime(2026, 7, 4, 12, 0, 5, tzinfo=timezone.utc)
        ]

    def test_torn_then_completed_emits_once_with_the_correct_value(self) -> None:
        """A mid-write read can torn-truncate the last value and still parse (right
        column count, valid float). The torn line is held; its completed successor
        (also without a trailing newline) differs and is held in turn; only the
        stabilized, correct value ever emits."""
        p = _csv()
        torn = "2026-07-04T12:00:00,10,20\n2026-07-04T12:00:05,11,2"  # no trailing \n
        first = p.parse_tick(torn, ctx=ParseContext())
        assert [s.ts for s in first.samples] == [
            datetime(2026, 7, 4, 12, 0, 0, tzinfo=timezone.utc)
        ]
        completed = "2026-07-04T12:00:00,10,20\n2026-07-04T12:00:05,11,21"  # still no \n
        second = p.parse_tick(completed, ctx=ParseContext())
        assert second.samples == []  # differs from the torn pending — held again
        third = p.parse_tick(completed, ctx=ParseContext())
        assert [s.ts for s in third.samples] == [
            datetime(2026, 7, 4, 12, 0, 5, tzinfo=timezone.utc)
        ]
        assert third.samples[0].series["tx_kbps"].value == 21.0

    def test_requires_at_least_one_column(self) -> None:
        with pytest.raises(ValueError, match="at least one value column"):
            CsvMetricParser("cat x.csv", columns=[], chart="X")
