"""[coverage.report] runtime resolution — render thresholds."""

import json
import math

import pytest

from otto.coverage.report_config import (
    load_fail_under,
    load_report_thresholds,
    printed_pct,
    resolve_breakdown,
)
from otto.coverage.report_inputs import ReportInputs
from otto.coverage.reporter import run_coverage_report
from otto.coverage.store.model import Breakdown, Thresholds
from otto.coverage.tiers import load_tiers


def test_defaults_when_absent() -> None:
    assert load_report_thresholds({}) == Thresholds(high=80.0, medium=70.0)


def test_reads_report_block() -> None:
    cfg = {"report": {"high": 90, "medium": 75}}
    assert load_report_thresholds(cfg) == Thresholds(high=90.0, medium=75.0)


def test_partial_block_keeps_other_default() -> None:
    assert load_report_thresholds({"report": {"high": 95}}) == Thresholds(high=95.0, medium=70.0)


def test_no_floor_when_absent() -> None:
    assert load_fail_under({}) is None
    assert load_fail_under({"report": {"high": 90}}) is None


def test_reads_the_floor() -> None:
    assert load_fail_under({"report": {"fail_under": 75}}) == 75.0


@pytest.mark.parametrize(
    ("hit", "total", "printed"),
    [(289, 400, 72.3), (2889, 4000, 72.2), (7996, 10000, 80.0), (0, 1, 0.0), (1, 1, 100.0)],
)
def test_printed_pct_rounds_half_up_like_the_html_report(hit, total, printed) -> None:
    # 289/400 is exactly 72.25%: the HTML report's fmtPct shows 72.3, and so must the CLI.
    assert printed_pct(hit / total * 100) == printed


def test_printed_pct_does_not_round_the_last_double_below_a_half_up() -> None:
    # 0.49999999999999994 + 0.5 is 1.0 in floating point; Math.round gives 0.
    assert printed_pct(math.nextafter(0.05, 0)) == 0.0


@pytest.mark.asyncio
async def test_run_coverage_report_stamps_thresholds_into_store_json(tmp_path) -> None:
    out = tmp_path / "report"
    tier_configs = load_tiers(
        {"tiers": {"nightly": {"kind": "e2e", "precedence": 1}}}, root=tmp_path
    )
    store = await run_coverage_report(
        [],
        output_dir=out,
        inputs=ReportInputs(
            tier_configs=tier_configs, thresholds=Thresholds(high=90.0, medium=75.0)
        ),
    )
    assert store is not None
    raw = json.loads((out / "store.json").read_text())
    assert raw["thresholds"] == {"high": 90.0, "medium": 75.0}


def test_resolve_breakdown_defaults_on() -> None:
    assert resolve_breakdown({}) == Breakdown(True, True)


def test_resolve_breakdown_reads_settings() -> None:
    cfg = {"report": {"contexts": False, "products": False}}
    assert resolve_breakdown(cfg) == Breakdown(False, False)


@pytest.mark.parametrize("key", ["contexts", "products"])
@pytest.mark.parametrize(
    ("setting", "flag", "expected"),
    [(False, True, True), (True, False, False), (False, None, False)],
)
def test_resolve_breakdown_flag_wins_both_directions(key, setting, expected, flag) -> None:
    got = resolve_breakdown({"report": {key: setting}}, **{key: flag})
    assert getattr(got, key) is expected
    other = "products" if key == "contexts" else "contexts"
    assert getattr(got, other) is True
