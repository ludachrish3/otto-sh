"""The cut sweep runs only when its lane asks: no other run builds or runs its cases (#1387).

The sweep's ``stability`` marker keeps it out of the make lanes, but a run by
hand replaces every default with its own ``-m``: ``-m "not serial_timing"``
selected tens of thousands of fresh-shell cases, hours of them, twice on
2026-11-27. And every path-less lane built the cases in each xdist worker only
to deselect them. The sweep's module therefore enumerates only when
``CUT_SWEEP_SHARD`` is set, which ``make stability-cut-sweep`` always does.

Each test here starts a child, because the module reads the variable when it
is imported.
"""

import os
import re
import subprocess
import sys

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.cut_sweep.test_probe_line_cut_sweep import NOT_ASKED, SHARD_ENV

# Its subject is how the test lanes select, bound and collect their tests.
pytestmark = pytest.mark.interpreter_agnostic

_TREE = "tests/cut_sweep"
_CHILD = (sys.executable, "-m", "pytest", _TREE, "-n0", "--no-cov", "-p", "no:cacheprovider", "-q")

_PLACEHOLDERS = 100
"""More items than a module that enumerates nothing holds: a handful of placeholders,
under 40 on the dev VM's seven shells. A single line kind of the sweep is thousands."""


def _child(*args: str, shard: "str | None") -> "subprocess.CompletedProcess[str]":
    """Run pytest over the sweep's tree with ``CUT_SWEEP_SHARD`` set to *shard*, or unset."""
    # PYTEST_* is dropped so the child is not steered by this run's own options.
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("PYTEST_") and key != SHARD_ENV
    }
    if shard is not None:
        env[SHARD_ENV] = shard
    return subprocess.run(
        [*_CHILD, *args], cwd=CHECKOUT_ROOT, env=env, capture_output=True, text=True, check=False
    )


def _count(text: str, word: str) -> int:
    """The number before *word* in pytest's last summary line (0 when it is absent)."""
    found = re.search(rf"(\d+) {word}", text.strip().splitlines()[-1])
    return int(found.group(1)) if found else 0


@pytest.mark.parametrize("expression", ["not serial_timing", "stability"])
def test_a_run_that_is_not_the_lane_runs_no_sweep_case(expression: str) -> None:
    """A marker expression that selects the sweep, typed by hand: every test skips, naming the lane.

    The first expression is the trap itself. The second is the lane's own
    expression without the variable the lane sets.
    """
    ran = _child("-m", expression, "-rs", shard=None)
    assert ran.returncode == 0, ran.stdout[-2000:] + ran.stderr[-2000:]
    assert _count(ran.stdout, "passed") == 0, ran.stdout[-500:]
    assert _count(ran.stdout, "failed") == 0, ran.stdout[-500:]
    assert 0 < _count(ran.stdout, "skipped") < _PLACEHOLDERS, ran.stdout[-500:]
    assert NOT_ASKED in ran.stdout, ran.stdout[-2000:]


def test_an_empty_variable_asks_for_nothing() -> None:
    """``CUT_SWEEP_SHARD=`` is not a shard, so it is not the lane either."""
    collected = _child("--collect-only", shard="")
    assert collected.returncode == 0, collected.stdout[-2000:] + collected.stderr[-2000:]
    assert 0 < _count(collected.stdout, "tests? collected") < _PLACEHOLDERS, collected.stdout[-500:]


def test_the_lanes_variable_builds_the_cases() -> None:
    """With a shard named, the sweep's cases are collected: far more than the placeholders.

    One shard in forty keeps this child's collection small; every case is one
    shard in one (``tests/unit/host/test_cut_sweep_shards.py``).
    """
    collected = _child("--collect-only", shard="1/40")
    assert collected.returncode == 0, collected.stdout[-2000:] + collected.stderr[-2000:]
    tail = collected.stdout[-500:]
    assert _count(collected.stdout, "tests? collected") > 10 * _PLACEHOLDERS, tail


@pytest.mark.parametrize(
    ("given", "want"),
    [(None, "1/1"), ("", "1/1"), ("2/4", "2/4")],
    ids=["unset", "empty", "a-shard"],
)
def test_the_lane_always_asks(given: "str | None", want: str) -> None:
    """``make stability-cut-sweep`` sets the variable on its pytest line: every case by default.

    An empty value from the environment would otherwise turn the lane into a
    green run of skips.
    """
    env = {key: value for key, value in os.environ.items() if key != SHARD_ENV}
    if given is not None:
        env[SHARD_ENV] = given
    dry = subprocess.run(
        ["make", "-n", "--no-print-directory", "stability-cut-sweep"],
        cwd=CHECKOUT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry.returncode == 0, dry.stderr
    assert re.search(rf"^{SHARD_ENV}={want} .*\bpytest\b", dry.stdout, re.MULTILINE), dry.stdout
