"""
Unit tests for the ``otto monitor`` leaf: the rules that are about the
command's own shape, and its per-mode preamble.

What the leaf hands the library and how it reports the library's refusals is
pinned by ``test_monitor_differential.py``; the behaviour behind those calls
(selection, scope, TLS, review sources, the live run) is the monitor
library's and is tested under ``tests/unit/monitor/``. Every test here goes
through :class:`~tests._fixtures.dispatch.DispatchRunner` with the library
calls faked, so the leaf runs under the same dispatch seam as on the real CLI.
"""

import logging
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import typer

from otto.cli.monitor import monitor_app
from otto.monitor.errors import CollectionStoppedError
from otto.monitor.live import LiveReport
from otto.reservations import ReservationGateResult
from tests._fixtures.dispatch import DispatchRunner
from tests.unit.cli.conftest import _flat

_NOW = datetime.now(tz=timezone.utc)


def _report(db=None) -> LiveReport:
    return LiveReport(session_id="sess-1", hosts=["h"], db=db, start=_NOW, end=_NOW)


def _invoke(argv, **kwargs):
    return DispatchRunner().invoke(monitor_app, argv, spec_name="monitor", **kwargs)


@pytest.fixture(autouse=True)
def preamble(monkeypatch):
    """Stub the preamble's session and lab slices, recording which ones the leaf calls."""
    calls = []
    monkeypatch.setattr(
        "otto.cli.invoke.ensure_lab_session", lambda *a, **k: calls.append("lab_session")
    )
    monkeypatch.setattr(
        "otto.cli.invoke.ensure_cli_session", lambda *a, **k: calls.append("cli_session")
    )
    monkeypatch.setattr(
        "otto.cli.invoke.refuse_unsatisfied_dependencies", lambda: calls.append("dependencies")
    )
    monkeypatch.setattr("otto.declared.get_projects", list)
    return calls


@pytest.fixture
def run_live():
    fake = AsyncMock(return_value=_report())
    with patch("otto.monitor.live.run_live", fake):
        yield fake


@pytest.fixture
def serve_review():
    fake = AsyncMock(return_value=None)
    with patch("otto.monitor.review.serve_review", fake):
        yield fake


# ── Help ──────────────────────────────────────────────────────────────────────


class TestMonitorHelp:
    def test_help_flag(self):
        result = _invoke(["--help"])
        assert result.exit_code == 0

    def test_help_mentions_interval(self):
        result = _invoke(["--help"])
        assert "--interval" in result.output

    def test_help_states_the_interval_floor(self):
        """The floor is the library's rule, but the help still tells the user what it is."""
        result = _invoke(["--help"], env={"COLUMNS": "300"})
        assert "(at least 1.0s)" in _flat(result.output)

    def test_help_states_fullmatch_semantics(self):
        """The rendered help says how ``--hosts`` matches — asserted on the OUTPUT.

        Grepping the source would pass on a help string typer never renders
        (an option in a table too narrow for it, a leaf whose help is
        overridden). ``COLUMNS`` is widened so a truncated cell cannot read as
        a missing phrase.
        """
        result = _invoke(["--help"], env={"COLUMNS": "300"})
        assert "(fullmatch)" in _flat(result.output)


# ── The command's shape: one mode per invocation ─────────────────────────────


class TestOneModePerInvocation:
    def test_live_and_a_source_together_is_a_usage_error(self, tmp_path, run_live, serve_review):
        src = tmp_path / "m.json"
        src.write_text("{}")
        result = _invoke(["--live", str(src)])
        assert result.exit_code == 2
        assert "mutually exclusive" in result.output
        run_live.assert_not_awaited()
        serve_review.assert_not_awaited()

    def test_neither_mode_prints_usage(self, run_live, serve_review):
        result = _invoke([])
        assert result.exit_code == 2
        assert "--live" in result.output
        run_live.assert_not_awaited()
        serve_review.assert_not_awaited()


# ── The preamble: one slice per mode ─────────────────────────────────────────


class TestPreamblePerMode:
    """Review reads a local file, so it gets the CLI session only; --live loads the lab."""

    def test_review_runs_only_the_cli_session_slice(self, tmp_path, preamble, serve_review):
        src = tmp_path / "m.json"
        src.write_text("{}")
        result = _invoke([str(src)])
        assert result.exit_code == 0, result.output
        assert preamble == ["cli_session"]

    def test_live_runs_the_lab_session_slice(self, preamble, run_live):
        result = _invoke(["--live"])
        assert result.exit_code == 0, result.output
        assert preamble == ["lab_session", "dependencies"]


# ── Parsing that reaches the library ─────────────────────────────────────────


class TestIntervalOption:
    def test_short_flag(self, run_live):
        result = _invoke(["--live", "-i", "3"])
        assert result.exit_code == 0, result.output
        assert run_live.await_args.kwargs["interval"] == 3.0

    def test_below_the_floor_is_not_refused_by_the_parser(self, run_live):
        """The floor is enforced once, in the library: the parser passes 0.5 through."""
        result = _invoke(["--live", "--interval", "0.5"])
        assert result.exit_code == 0, result.output
        assert run_live.await_args.kwargs["interval"] == 0.5


# ── The completion line ──────────────────────────────────────────────────────


class TestCompletionLine:
    def test_the_cli_logs_no_completion_line_of_its_own(self, tmp_path, run_live, caplog):
        """``run_live`` is the one owner of the line naming what a run wrote."""
        db = tmp_path / "m.db"
        run_live.return_value = _report(db)
        with caplog.at_level(logging.INFO, logger="otto.cli.monitor"):
            result = _invoke(["--live", "--db", str(db)])
        assert result.exit_code == 0, result.output
        assert "archived" not in caplog.text


class TestEmptySelection:
    def test_a_container_only_hosts_pattern_prints_the_cli_wording(self, run_live):
        """``--hosts`` matching only containers: the command does not walk them, no keyword."""
        from otto.config.scope import EmptySelectionError

        run_live.side_effect = EmptySelectionError(
            r".*\.r1\.api", base_size=3, excluded_by=["include_containers"], matched_size=1
        )
        result = _invoke(["--live", "--hosts", r".*\.r1\.api"])
        assert result.exit_code == 1, result.output
        out = _flat(result.output)
        assert "this command does not walk container hosts" in out
        assert "The regex is correct" in out
        assert "include_containers" not in out
        assert "Traceback" not in out


# ── Reservation gate: per mode, not uniform ──────────────────────────────────
#
# monitor registers gate=False (see builtin_commands.py) and gates itself:
# reviewing a saved <source> reads a local file and never touches live
# hardware, so it is gate-exempt by design; --live collection still gates.
# The reservation state is what the lab slice stashes in production, so the
# stubbed lab slice seeds it here.


@pytest.fixture
def reservation(monkeypatch):
    res = MagicMock()
    res.evaluate.return_value = ReservationGateResult(checked=True, skipped=False, warning=None)

    def lab_session(ctx, spec):
        del spec
        ctx.meta["otto_reservation"] = res

    monkeypatch.setattr("otto.cli.invoke.ensure_lab_session", lab_session)
    return res


class TestGatePerMode:
    def test_review_does_not_evaluate_the_gate(self, tmp_path, reservation, serve_review):
        src = tmp_path / "m.json"
        src.write_text("{}")
        result = _invoke([str(src)])
        assert result.exit_code == 0, result.output
        serve_review.assert_awaited_once()
        reservation.evaluate.assert_not_called()

    def test_live_evaluates_the_gate_before_the_run(self, reservation, run_live):
        order = []
        reservation.evaluate.side_effect = lambda: (
            order.append("gate"),
            ReservationGateResult(checked=True, skipped=False, warning=None),
        )[1]
        run_live.side_effect = lambda **_: order.append("run") or _report()
        result = _invoke(["--live"])
        assert result.exit_code == 0, result.output
        assert order == ["gate", "run"]

    def test_live_prints_the_gate_warning(self, reservation, run_live):
        warning = (
            "\N{WARNING SIGN}  Reservation check SKIPPED for user 'alice' "
            "on lab 'x'. Required resources: []"
        )
        reservation.evaluate.return_value = ReservationGateResult(
            checked=False, skipped=True, warning=warning
        )
        result = _invoke(["--live"])
        assert result.exit_code == 0, result.output
        # rich strips the [bold red] markup and may word-wrap at the console
        # width, so compare with whitespace normalized.
        assert _flat(warning) in _flat(result.output)

    def test_live_without_reservation_state_is_a_no_op(self, run_live):
        result = _invoke(["--live"])
        assert result.exit_code == 0, result.output
        assert result.output == ""


class TestLiveOpensTheLabLikeEveryLiveCommand:
    """``--live`` runs the shared live-lab opening, so a refusal there stops it too."""

    def test_an_unsatisfied_dependency_refuses_before_the_gate_and_the_run(
        self, monkeypatch, reservation, run_live
    ):
        def refuse():
            raise typer.Exit(1)

        monkeypatch.setattr("otto.cli.invoke.refuse_unsatisfied_dependencies", refuse)
        result = _invoke(["--live"])
        assert result.exit_code == 1
        reservation.evaluate.assert_not_called()
        run_live.assert_not_awaited()

    def test_review_loads_no_lab_and_runs_no_refusal_or_gate(
        self, tmp_path, preamble, reservation, serve_review
    ):
        src = tmp_path / "m.json"
        src.write_text("{}")
        result = _invoke([str(src)])
        assert result.exit_code == 0, result.output
        assert preamble == ["cli_session"]
        reservation.evaluate.assert_not_called()


# ── --duration, --no-dashboard, --export ─────────────────────────────────────


class TestTimedHeadlessExport:
    def test_duration_flag_reaches_run_live(self, run_live):
        result = _invoke(["--live", "--duration", "30"])
        assert result.exit_code == 0, result.output
        assert run_live.await_args.kwargs["duration"] == 30.0

    def test_no_dashboard_and_export_reach_run_live(self, tmp_path, run_live):
        out = tmp_path / "m.json"
        result = _invoke(["--live", "--no-dashboard", "--export", str(out)])
        assert result.exit_code == 0, result.output
        assert run_live.await_args.kwargs["dashboard"] is False
        assert run_live.await_args.kwargs["export"] == out

    @pytest.mark.parametrize("value", ["0", "nan"])
    def test_invalid_duration_exits_2_naming_flag(self, value):
        result = _invoke(["--live", "--duration", value])
        assert result.exit_code == 2, result.output
        assert "Invalid value for --duration" in _flat(result.output)

    def test_export_db_suffix_exits_2_naming_export(self, tmp_path, run_live):
        """The library refuses the name (after its lab checks); the leaf spells it ``--export``."""
        from otto.monitor.errors import MonitorInputError

        run_live.side_effect = MonitorInputError(
            "m.db has an archive name; the export is JSON", field="export"
        )
        result = _invoke(["--live", "--export", str(tmp_path / "m.db")])
        assert result.exit_code == 2, result.output
        assert "Invalid value for --export" in _flat(result.output)
        assert "the export is JSON" in _flat(result.output)

    def test_collection_stopped_exits_1_without_repeating_the_error(self, run_live):
        run_live.side_effect = CollectionStoppedError("collection stopped: OSError('boom')")
        result = _invoke(["--live", "--no-dashboard"])
        assert result.exit_code == 1, result.output
        assert not isinstance(result.exception, CollectionStoppedError)
        out = _flat(result.output)
        assert out == "collection stopped before the run ended (see the error above)"
        assert "boom" not in out

    def test_review_conversion_headless_skips_projects(self, tmp_path, monkeypatch, serve_review):
        src = tmp_path / "m.json"
        src.write_text("{}")
        out = tmp_path / "o.json"

        def boom():
            raise AssertionError("get_projects must not run")

        monkeypatch.setattr("otto.declared.get_projects", boom)
        result = _invoke([str(src), "--no-dashboard", "--export", str(out), "--duration", "5"])
        assert result.exit_code == 0, result.output
        assert serve_review.await_args.kwargs == {
            "path": src,
            "projects": [],
            "dashboard": False,
            "export": out,
            "duration": 5.0,
        }


class TestReservationRunWarning:
    @pytest.fixture
    def gate_report(self, monkeypatch):
        report = MagicMock()
        res = MagicMock()
        res.evaluate.return_value = ReservationGateResult(
            checked=True, skipped=False, warning=None, report=report
        )

        def lab_session(ctx, spec):
            del spec
            ctx.meta["otto_reservation"] = res

        monkeypatch.setattr("otto.cli.invoke.ensure_lab_session", lab_session)
        return report

    def test_reservation_run_warning_called_with_duration(self, gate_report, run_live):
        order = []
        run_live.side_effect = lambda **_: order.append("run") or _report()

        def warn(**kw):
            order.append("warn")
            assert kw == {"report": gate_report, "run_seconds": 90.0}

        with patch("otto.reservations.check.announce_run_outlasts", warn):
            result = _invoke(["--live", "--duration", "90"])
        assert result.exit_code == 0, result.output
        assert order == ["warn", "run"]

    def test_no_reservation_warning_without_duration(self, gate_report, run_live):
        warn = MagicMock()
        with patch("otto.reservations.check.announce_run_outlasts", warn):
            result = _invoke(["--live"])
        assert result.exit_code == 0, result.output
        warn.assert_not_called()

    def test_invalid_duration_is_refused_before_the_warning(self, gate_report, run_live):
        warn = MagicMock()
        with patch("otto.reservations.check.announce_run_outlasts", warn):
            result = _invoke(["--live", "--duration", "-1"])
        assert result.exit_code == 2, result.output
        assert "Invalid value for --duration" in _flat(result.output)
        warn.assert_not_called()
        run_live.assert_not_awaited()
