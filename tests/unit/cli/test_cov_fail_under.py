"""``[coverage.report] fail_under``: ``otto cov report`` fails below the floor."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from otto.cli.cov import cov_app
from otto.coverage import reporter as reporter_module
from otto.coverage.report_inputs import ReportInputs

runner = CliRunner()


@pytest.fixture
def cov_tree(tmp_path):
    host_dir = tmp_path / "cov" / "host1"
    host_dir.mkdir(parents=True)
    (host_dir / "main.gcda").write_bytes(b"\x00")
    return tmp_path


def _report(
    cov_tree,
    *,
    pct: float,
    fail_under: float | None,
    caplog,
    args: tuple[str, ...] = (),
    inputs: ReportInputs | None = None,
):
    """Run ``otto cov report`` over a store whose total is *pct*, with the floor *fail_under*."""
    store = MagicMock()
    store.overall_pct.return_value = pct
    store.file_count.return_value = 3
    run = AsyncMock(return_value=store)
    resolved = inputs if inputs is not None else ReportInputs(fail_under=fail_under)
    with (
        patch.object(reporter_module, "run_coverage_report", run),
        patch("otto.coverage.report_inputs.resolve_report_inputs", return_value=resolved),
        caplog.at_level(logging.INFO),
    ):
        result = runner.invoke(
            cov_app, ["report", str(cov_tree), *args, "--dir", str(cov_tree / "report")]
        )
    run.assert_called_once()  # the report is written whether or not the floor holds
    return result


def test_a_total_below_the_floor_fails_the_run(cov_tree, caplog):
    result = _report(cov_tree, pct=72.04, fail_under=80, caplog=caplog)
    assert result.exit_code == 1
    assert "coverage 72.0% is below the floor of 80% ([coverage.report] fail_under)" in caplog.text
    assert "Report: " in caplog.text  # the report's path is still printed, for CI to keep


def test_a_total_at_the_floor_passes(cov_tree, caplog):
    assert _report(cov_tree, pct=80.0, fail_under=80, caplog=caplog).exit_code == 0


def test_the_floor_judges_the_total_as_printed(cov_tree, caplog):
    # 79.96 prints as 80.0%; a run that reads "80.0%" never fails a floor of 80.
    result = _report(cov_tree, pct=79.96, fail_under=80, caplog=caplog)
    assert result.exit_code == 0
    assert "Coverage: 80.0% overall" in caplog.text


def test_a_fractional_floor_is_named_as_written(cov_tree, caplog):
    result = _report(cov_tree, pct=72.4, fail_under=72.5, caplog=caplog)
    assert result.exit_code == 1
    assert "below the floor of 72.5%" in caplog.text


def test_no_floor_never_fails(cov_tree, caplog):
    assert _report(cov_tree, pct=1.0, fail_under=None, caplog=caplog).exit_code == 0


def test_a_tier_report_reads_no_floor(cov_tree, caplog):
    # --tier never resolves settings, so the project's floor cannot reach it.
    args = ("--tier", "u=/u.info")
    result = _report(cov_tree, pct=1.0, fail_under=99, caplog=caplog, args=args)
    assert result.exit_code == 0


def test_the_ticket_export_is_written_before_the_floor_fails(cov_tree, caplog, tmp_path):
    from otto.coverage.tickets import build_ticket_spec

    inputs = ReportInputs(
        project_root=tmp_path / "sut",
        ticket_spec=build_ticket_spec(r"[A-Z]{2,10}-[0-9]+", None),
        fail_under=80,
    )
    target = cov_tree / "tickets.json"
    with patch("otto.coverage.ticket_export.write_ticket_export") as write:
        result = _report(
            cov_tree,
            pct=50.0,
            fail_under=80,
            caplog=caplog,
            args=("--tickets-json", str(target)),
            inputs=inputs,
        )
    assert result.exit_code == 1
    write.assert_called_once()
    assert "below the floor of 80%" in caplog.text
