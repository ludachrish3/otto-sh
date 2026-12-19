"""``otto.subcache.poll`` mirrors ``otto.utils.wait_for``: the differential that pins them.

The completion leaves may not import ``otto.utils``, so they keep a mirror of
its poll loop. Each case drives both through the same inputs on a fake clock
and asserts the same outcome: the same probes at the same times, the same
sleeps, and expiry mapped one to one (``poll`` returns ``False`` exactly where
``wait_for`` raises ``WaitTimeoutError``). Refusals raise the same
``ValueError`` from both.
"""

import pytest

import otto.subcache as subcache_mod
import otto.utils as utils_mod
from otto.subcache import poll
from otto.utils import WaitTimeoutError, wait_for


class FakeClock:
    """Virtual monotonic clock: ``sleep`` advances ``now``; every sleep is logged."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, duration: float) -> None:
        self.sleeps.append(duration)
        self.now += duration


def _drive(monkeypatch, runner, make_predicate, timeout, **kwargs):
    """Run *runner* (``"poll"`` or ``"wait_for"``) on a fresh clock: ``(outcome, probes, sleeps)``.

    The outcome is ``True`` (met), ``False`` (the deadline passed) or the
    refusal's ``ValueError`` text.
    """
    clock = FakeClock()
    monkeypatch.setattr(subcache_mod, "time", clock)
    monkeypatch.setattr(utils_mod, "time", clock)
    probes: list[float] = []
    predicate = make_predicate(clock, probes)
    try:
        if runner == "poll":
            outcome: object = poll(predicate, timeout, **kwargs)
        else:
            try:
                wait_for(predicate, timeout, on_timeout="expired", **kwargs)
                outcome = True
            except WaitTimeoutError:
                outcome = False
    except ValueError as refused:
        outcome = str(refused)
    return outcome, probes, clock.sleeps


def _until(at):
    def make(clock, probes):
        def predicate() -> bool:
            probes.append(clock.now)
            return clock.now >= at - 1e-9

        return predicate

    return make


@pytest.mark.parametrize(
    ("make", "timeout", "kwargs", "outcome"),
    [
        pytest.param(_until(0.0), 5.0, {}, True, id="immediate"),
        pytest.param(_until(0.3), 5.0, {"interval": 0.1}, True, id="met-before-the-deadline"),
        pytest.param(_until(9.0), 0.25, {"interval": 0.1}, False, id="deadline-capped-final-sleep"),
        pytest.param(_until(0.25), 0.25, {"interval": 0.1}, True, id="edge-probe-wins"),
        pytest.param(_until(0.0), 5.0, {"probe_first": False}, True, id="sleep-first"),
        pytest.param(_until(9.0), 0.0, {}, False, id="spent-budget-one-probe"),
        pytest.param(_until(9.0), 0.0, {"probe_first": False}, False, id="spent-budget-unprobed"),
        pytest.param(
            _until(9.0), 1.0, {"interval": lambda i: 0.05 if i < 2 else 0.2}, False, id="ramp"
        ),
        pytest.param(_until(0.0), float("nan"), {}, "NaN", id="nan-timeout"),
        pytest.param(_until(9.0), 1.0, {"interval": -0.1}, "non-negative", id="negative-interval"),
        pytest.param(
            _until(9.0),
            10.0,
            {"interval": lambda i: 0.1 if i < 2 else -1},
            "got -1 (sleep 2)",
            id="negative-ramp-value",
        ),
    ],
)
def test_the_mirror_and_wait_for_agree(monkeypatch, make, timeout, kwargs, outcome):
    by_poll = _drive(monkeypatch, "poll", make, timeout, **kwargs)
    by_wait_for = _drive(monkeypatch, "wait_for", make, timeout, **kwargs)

    assert by_poll == by_wait_for
    if isinstance(outcome, str):
        assert outcome in by_poll[0]
    else:
        assert by_poll[0] is outcome
