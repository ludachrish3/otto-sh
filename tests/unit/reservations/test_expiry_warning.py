"""Unit tests for ``announce_expiring``, the five-minute reservation-expiry warning.

The nudge is :func:`~otto.reservations.check.announce_expiring`, reading the
``expiring`` rows of a :class:`~otto.reservations.report.ReservationReport`
rather than living inside ``check_reservations``, so each caller chooses the
moment and a lapsing lab-level booking is announced once however many call
sites see it.

Announcing never fetches: the report already holds the rows, behind
``build_report``'s own null-backend and empty-requirement short-circuits, which
is what keeps a lab needing no reservation usable while the scheduler is down.
"""

from datetime import datetime, timedelta, timezone

import pytest

from otto.labs.loader import Lab
from otto.reservations import Reservation, ReservationBackendBase
from otto.reservations.check import (
    EXPIRY_WARNING_WINDOW,
    _local_clock,
    announce_expiring,
    announce_run_outlasts,
    reset_expiry_warnings,
)
from otto.reservations.report import build_report
from tests._fixtures.env_guard import preserved_timezone, set_timezone

NOW = datetime(2026, 9, 7, 15, 0, tzinfo=timezone.utc)
NEEDED = {"rack3"}


class _Rows(ReservationBackendBase):
    def __init__(self, rows):
        super().__init__(username="alice")
        self.rows = rows

    def fetch_reservations(self, username, *, start=None, end=None):
        return self.rows

    def backend_name(self):
        return "rows"


def _announce(rows, needed, *, now):
    """Announce what a report built over *rows* and the *needed* resources says is expiring."""
    lab = Lab(name="lab1", resources=set(needed))
    announce_expiring(
        report=build_report(lab=lab, username="alice", backend=_Rows(rows), host_ids=[], now=now),
        now=now,
    )


def _rows(**kw):
    return [Reservation(user="alice", resource="rack3", **kw)]


def test_warns_at_four_minutes_fifty_nine(caplog):
    """Inside the window by one second: the boundary's near side."""
    with caplog.at_level("WARNING"):
        _announce(_rows(end=NOW + timedelta(minutes=4, seconds=59)), NEEDED, now=NOW)
    assert "rack3" in caplog.text
    assert "expires" in caplog.text.lower()


def test_does_not_warn_at_five_minutes_one_second(caplog):
    """Outside it by one second. Paired with the test above, this pins the threshold."""
    with caplog.at_level("WARNING"):
        _announce(_rows(end=NOW + timedelta(minutes=5, seconds=1)), NEEDED, now=NOW)
    assert caplog.text == ""


def test_does_not_warn_for_open_ended_reservation(caplog):
    """``end is None`` is a booking with nothing to lapse, not an imminent one."""
    with caplog.at_level("WARNING"):
        _announce(_rows(end=None), NEEDED, now=NOW)
    assert caplog.text == ""


def test_does_not_warn_for_a_resource_this_run_does_not_need(caplog):
    """Scope is the resources that would reject the next command."""
    rows = [
        Reservation(user="alice", resource="unrelated", end=NOW + timedelta(minutes=1)),
    ]
    with caplog.at_level("WARNING"):
        _announce(rows, NEEDED, now=NOW)
    assert caplog.text == ""


def test_already_expired_row_warns(caplog):
    """A booking whose end has passed is the most urgent case, not one to skip."""
    with caplog.at_level("WARNING"):
        _announce(_rows(end=NOW - timedelta(seconds=1)), NEEDED, now=NOW)
    assert "rack3" in caplog.text


def test_an_already_expired_row_reports_zero_minutes_not_a_negative_one(caplog):
    """The countdown floors at zero: "expires in -1 minute(s)" is nonsense to read."""
    with caplog.at_level("WARNING"):
        _announce(_rows(end=NOW - timedelta(minutes=3)), NEEDED, now=NOW)
    assert "expires in 0 minute(s)" in caplog.text


def test_window_is_five_minutes():
    assert timedelta(minutes=5) == EXPIRY_WARNING_WINDOW


def test_the_same_booking_is_announced_only_once(caplog):
    """The suppression set is what stops two call sites double-announcing one rack.

    Mutation: drop the ``_warned_expiring`` guard from the helper and the
    second call logs again, taking the count to 2.
    """
    rows = _rows(end=NOW + timedelta(minutes=1))
    with caplog.at_level("WARNING"):
        _announce(rows, NEEDED, now=NOW)
        _announce(rows, NEEDED, now=NOW)
    assert caplog.text.count("rack3") == 1


def test_a_different_end_for_the_same_resource_is_a_new_warning(caplog):
    """Suppression keys on ``(resource, end)``: a re-booked rack is news again."""
    with caplog.at_level("WARNING"):
        _announce(_rows(end=NOW + timedelta(minutes=1)), NEEDED, now=NOW)
        _announce(_rows(end=NOW + timedelta(minutes=2)), NEEDED, now=NOW)
    assert caplog.text.count("rack3") == 2


def test_reset_clears_the_suppression_set(caplog):
    """The fixture's own mechanism, exercised directly."""
    rows = _rows(end=NOW + timedelta(minutes=1))
    with caplog.at_level("WARNING"):
        _announce(rows, NEEDED, now=NOW)
        reset_expiry_warnings()
        _announce(rows, NEEDED, now=NOW)
    assert caplog.text.count("rack3") == 2


def test_warnings_are_ordered_by_soonest_end(caplog):
    """Sorted by ``(end, resource)`` so the most urgent line is read first."""
    rows = [
        Reservation(user="alice", resource="late", end=NOW + timedelta(minutes=4)),
        Reservation(user="alice", resource="soon", end=NOW + timedelta(minutes=1)),
    ]
    with caplog.at_level("WARNING"):
        _announce(rows, {"late", "soon"}, now=NOW)
    assert caplog.text.index("soon") < caplog.text.index("late")


def test_the_suppression_set_leaks_nothing_between_tests():
    """Guards the autouse fixture in ``tests/conftest.py``.

    Every test above warns about ``rack3``; without the fixture this one
    would see a set that is already populated.
    """
    from otto.reservations import check as check_mod

    assert check_mod._warned_expiring == set()


@pytest.mark.parametrize("needed", [set(), {"other"}])
def test_an_empty_or_disjoint_requirement_warns_about_nothing(caplog, needed):
    with caplog.at_level("WARNING"):
        _announce(_rows(end=NOW + timedelta(seconds=1)), needed, now=NOW)
    assert caplog.text == ""


@pytest.fixture
def far_east_timezone():
    """Run the test at UTC+14, where a local rendering can never equal a UTC one.

    Without this the local-time guard is VACUOUS on any machine whose clock is
    already UTC — CI's, and this VM's — because ``.astimezone()`` is then a
    no-op and dropping it changes nothing. Kiritimati is the largest offset
    there is and has no DST, so the rendered clock time is stable.

    ``preserved_timezone`` restores ``TZ`` and re-runs ``tzset()``, so the zone
    cannot leak.
    """
    with preserved_timezone():
        set_timezone("Pacific/Kiritimati")
        yield


def test_the_warning_renders_the_end_in_the_viewers_local_zone(caplog, far_east_timezone):
    """The clock time is the reader's, not the backend's.

    Every JSON ``expires`` is normalised to UTC and other schedulers answer in
    whatever zone they were configured with. ``%H:%M`` carries no offset, so an
    unconverted time reads as local and is simply wrong — the user hands the
    hardware back before their booking has actually lapsed.

    Mutation: drop ``.astimezone()`` from the warning and this reads 15:03.
    """
    end = NOW + timedelta(minutes=3)  # 15:03 UTC, 05:03 the next day at UTC+14
    with caplog.at_level("WARNING"):
        _announce(_rows(end=end), NEEDED, now=NOW)
    assert "at 05:03" in caplog.text, caplog.text


def _report(*expiring):
    from otto.reservations.report import ReservationReport

    return ReservationReport(
        lab="lab1",
        username="alice",
        in_play=[],
        rows=[],
        null_backend=False,
        expiring=list(expiring),
        missing=[],
    )


def test_announce_expiring_logs_one_warning_per_expiring_booking(caplog):
    from otto.reservations.check import announce_expiring

    report = _report(Reservation(user="alice", resource="rack1", end=NOW + timedelta(minutes=2)))
    with caplog.at_level("WARNING"):
        announce_expiring(report=report, now=NOW)
    assert len(caplog.records) == 1
    assert "'rack1'" in caplog.text
    assert "expires in 2 minute(s)" in caplog.text


def test_announce_expiring_announces_a_report_once(caplog):
    from otto.reservations.check import announce_expiring

    report = _report(Reservation(user="alice", resource="rack1", end=NOW + timedelta(minutes=2)))
    with caplog.at_level("WARNING"):
        announce_expiring(report=report, now=NOW)
        announce_expiring(report=report, now=NOW)
    assert len(caplog.records) == 1


def test_announce_expiring_with_nothing_expiring_logs_nothing(caplog):
    from otto.reservations.check import announce_expiring

    with caplog.at_level("WARNING"):
        announce_expiring(report=_report(), now=NOW)
    assert caplog.text == ""


# ── announce_run_outlasts: the run-end warning ──────────────────────────────


def _run_report(rows, needed=NEEDED, *, now=NOW):
    lab = Lab(name="lab1", resources=set(needed))
    return build_report(lab=lab, username="alice", backend=_Rows(rows), host_ids=[], now=now)


def test_announce_run_outlasts_warns_with_both_times(caplog):
    end = NOW + timedelta(minutes=30)
    with caplog.at_level("WARNING"):
        announce_run_outlasts(report=_run_report(_rows(end=end)), run_seconds=2 * 3600, now=NOW)
    assert "'rack3'" in caplog.text
    assert f"ends {_local_clock(end, NOW)};" in caplog.text
    assert f"until about {_local_clock(NOW + timedelta(hours=2), NOW)}." in caplog.text
    assert "Extend the booking to keep the hardware." in caplog.text
    assert caplog.text.count("rack3") == 1


def test_announce_run_outlasts_silent_when_booking_outlasts_run(caplog):
    with caplog.at_level("WARNING"):
        announce_run_outlasts(
            report=_run_report(_rows(end=NOW + timedelta(hours=3))), run_seconds=3600, now=NOW
        )
        announce_run_outlasts(report=_run_report(_rows(end=None)), run_seconds=3600, now=NOW)
    assert caplog.text == ""


def test_announce_run_outlasts_shows_date_when_not_today(caplog):
    end = NOW + timedelta(days=2)
    with caplog.at_level("WARNING"):
        announce_run_outlasts(report=_run_report(_rows(end=end)), run_seconds=4 * 86400, now=NOW)
    run_end = NOW + timedelta(days=4)
    assert f"ends {end.astimezone():%Y-%m-%d %H:%M};" in caplog.text
    assert f"until about {run_end.astimezone():%Y-%m-%d %H:%M}." in caplog.text


def test_announce_run_outlasts_repeats_and_is_not_suppressed(caplog):
    report = _run_report(_rows(end=NOW + timedelta(minutes=30)))
    with caplog.at_level("WARNING"):
        announce_run_outlasts(report=report, run_seconds=7200, now=NOW)
        announce_run_outlasts(report=report, run_seconds=7200, now=NOW)
    assert caplog.text.count("rack3") == 2


def test_both_nudge_and_run_warning_for_a_booking_inside_five_minutes(caplog):
    report = _run_report(_rows(end=NOW + timedelta(minutes=2)))
    with caplog.at_level("WARNING"):
        announce_expiring(report=report, now=NOW)
        announce_run_outlasts(report=report, run_seconds=3600, now=NOW)
    assert "expires in 2 minute(s)" in caplog.text
    assert "this 1h run will go on" in caplog.text


def test_local_clock_shared_by_expiry_nudge(caplog):
    end = NOW + timedelta(minutes=2)
    with caplog.at_level("WARNING"):
        announce_expiring(report=_run_report(_rows(end=end)), now=NOW)
    clock = f"{end.astimezone():%H:%M}"
    expected = f"\N{WARNING SIGN}  Reservation for 'rack3' expires in 2 minute(s) (at {clock})."
    assert caplog.messages == [expected]
    assert _local_clock(end, NOW) == f"{end.astimezone():%H:%M}"
    assert _local_clock(end + timedelta(days=1), NOW) == (
        f"{(end + timedelta(days=1)).astimezone():%Y-%m-%d %H:%M}"
    )


def test_a_resource_extended_by_a_later_row_gets_no_expiry_nudge(caplog):
    """A 1-minute row beside a 90-minute one is no lapse: latest end per resource."""
    rows = [
        Reservation(user="alice", resource="rack3", end=NOW + timedelta(minutes=1)),
        Reservation(user="alice", resource="rack3", end=NOW + timedelta(minutes=90)),
    ]
    with caplog.at_level("WARNING"):
        _announce(rows, NEEDED, now=NOW)
    assert caplog.text == ""
