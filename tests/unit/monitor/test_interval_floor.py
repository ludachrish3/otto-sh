"""A collection interval below 1s is not meaningful — a host must have time to answer."""

import asyncio
from contextlib import suppress
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from otto.logger.mode import LogMode
from otto.models import MIN_INTERVAL_SECONDS, validate_interval
from otto.monitor.collector import MetricCollector, MonitorTarget
from otto.monitor.errors import MonitorInputError
from otto.monitor.parsers import MetricDataPoint, MetricParser, ParseContext
from otto.result import CommandResult, Results
from otto.suite.monitor_fixture import MonitorHandle
from otto.utils import (
    MAX_DURATION_SECONDS,
    Status,
    run_length_text,
    validate_duration,
    wait_for_async,
)


class TestValidator:
    def test_accepts_the_floor_and_above(self) -> None:
        assert validate_interval(seconds=1.0) == 1.0
        assert validate_interval(seconds=5.0) == 5.0

    def test_rejects_below_the_floor_naming_the_value_and_the_reason(self) -> None:
        with pytest.raises(
            ValueError, match=r"^interval must be at least 1\.0s, got 0\.5s — a host needs time"
        ):
            validate_interval(seconds=0.5)

    def test_floor_is_one_second(self) -> None:
        assert MIN_INTERVAL_SECONDS == 1.0


class TestDurationValidator:
    @pytest.mark.parametrize(
        "bad",
        [0, -1, float("nan"), float("inf"), float("-inf"), 366 * 24 * 3600 + 1, 1e12],
    )
    def test_refuses(self, bad: float) -> None:
        with pytest.raises(ValueError, match="duration"):
            validate_duration(seconds=bad)

    @pytest.mark.parametrize("ok", [0.01, 0.5, 600, 366 * 24 * 3600])
    def test_accepts(self, ok: float) -> None:
        assert validate_duration(seconds=ok) == ok

    def test_ceiling_is_a_leap_year(self) -> None:
        assert MAX_DURATION_SECONDS == 366 * 24 * 3600


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0.5, "0.5s"),
        (45, "45s"),
        (60, "1m"),
        (600, "10m"),
        (90, "1m30s"),
        (3600, "1h"),
        (5400, "1h30m"),
        (366 * 24 * 3600, "8784h"),
    ],
)
def test_a_run_length_reads_the_same_everywhere(seconds: float, text: str) -> None:
    """The one rendering of a run length: the monitor's start line and the reservation warning."""
    assert run_length_text(seconds) == text


class TestLibraryBoundary:
    @pytest.mark.asyncio
    async def test_monitor_start_rejects_a_sub_second_interval(self, monkeypatch) -> None:
        """The floor holds at the fixture boundary, refused as a field error.

        The interval is checked before the empty host list is, so ``hosts=[]``
        still reaches the interval refusal. The lab is stubbed because the
        fixture only ever starts inside a run that has one loaded.
        """
        monkeypatch.setattr("otto.fleet.get_lab", lambda: SimpleNamespace(links=[]))
        handle = MonitorHandle(plugin=None)
        with pytest.raises(MonitorInputError, match="interval") as excinfo:
            await handle.start(hosts=[], interval=0.1)
        assert excinfo.value.field == "interval"


class _StubParser(MetricParser):
    """Minimal parser: one data point per tick, no host-specific parsing needed."""

    chart = "Test"
    y_title = "Value"
    unit = ""
    command = "echo 42"

    def parse(self, output: str, *, ctx: ParseContext) -> dict[str, MetricDataPoint] | None:
        return {"value": MetricDataPoint(value=42.0)}


def _make_instant_host(name: str) -> MagicMock:
    """A mock host whose run() returns immediately — a FAKE host, never a real one."""
    host = MagicMock()
    host.name = name
    host.id = name
    host.log = LogMode.QUIET

    async def _run_cmds(
        cmds: list[str], timeout: float | None = None, log: object = None
    ) -> Results:
        results = [
            CommandResult(status=Status.Success, output="42\n", command=cmd, retcode=0)
            for cmd in cmds
        ]
        return Results.collect(items=results)

    host.run = AsyncMock(side_effect=_run_cmds)
    return host


class TestEngineIsExempt:
    @pytest.mark.serial_timing
    @pytest.mark.asyncio
    async def test_metric_collector_ticks_faster_than_the_human_floor(self) -> None:
        """The engine is a mechanism, not a human-facing knob.

        Monitor tests drive it at 0.01-0.2s against FAKE hosts; flooring it would
        cost real seconds per tick and protect nobody — no real host is polled on
        that path. This asserts the BEHAVIOUR, not source text: a real
        ``MetricCollector.run()`` loop, driven at a sub-second interval against an
        instant-responding fake host, must reach several ticks in far less time
        than the floor would allow. A collector that silently clamped the
        interval to the floor would need over a second just to complete its
        *second* tick, and could not reach WANTED_TICKS inside the budget below.

        The budget bounds how long the ticks may TAKE; it is not a window the
        ticks are counted inside. Counting inside a fixed window is what this
        test used to do (``duration=0.3s``, then assert on the tally), and a
        single scheduling stall on a loaded runner made it fail with one tick:
        ``run()``'s loop re-checks ``now - start < duration`` before every tick
        after the first, so a stall of a third of a second anywhere in the
        first collection ended the run there, whatever the interval (#407).
        """
        host = _make_instant_host("h1")
        target = MonitorTarget(host=host, parsers={_StubParser.command: _StubParser()})
        collector = MetricCollector(targets=[target])

        requested_interval = 0.05
        wanted_ticks = 5
        budget = 2.0
        # The budget has to sit between the two verdicts with room on each
        # side: honouring the interval reaches wanted_ticks in ~0.2s, clamping
        # to the floor cannot get there in under 4s. Anything in between is a
        # pass for the right reason and a timeout for the right reason.
        floored_cost = (wanted_ticks - 1) * MIN_INTERVAL_SECONDS
        assert requested_interval < MIN_INTERVAL_SECONDS, "the point is staying under the floor"
        assert (wanted_ticks - 1) * requested_interval < budget < floored_cost, (
            f"budget {budget}s no longer discriminates: honouring the interval needs "
            f"{(wanted_ticks - 1) * requested_interval}s, flooring needs {floored_cost}s"
        )

        def ticks() -> int:
            return len(collector.get_series().get("h1/value", []))

        run = asyncio.create_task(collector.run(interval=timedelta(seconds=requested_interval)))
        try:
            await wait_for_async(
                lambda: ticks() >= wanted_ticks,
                budget,
                interval=0.01,
                on_timeout=lambda: (
                    f"expected {wanted_ticks} ticks at a {requested_interval}s interval "
                    f"within {budget}s, got {ticks()} — looks like the interval was "
                    f"floored to MIN_INTERVAL_SECONDS somewhere"
                ),
            )
        finally:
            run.cancel()
            with suppress(asyncio.CancelledError):
                await run
        # The effective interval reported on the wire must be what was asked
        # for, not silently raised.
        assert collector.get_meta_model().interval == requested_interval
