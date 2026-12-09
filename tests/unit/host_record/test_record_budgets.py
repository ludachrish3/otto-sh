"""The committed record stays inside its budgets: bytes on disk, rows, and the time otto asks for.

Each budget was proposed about a quarter above the first measurement, so growth is
noticed and an ordinary addition does not trip it. The tests hold the ceilings only;
``uv run python -m tests.unit.host_record`` prints the five measured figures after a
whole write or check. Time is bounded by virtual seconds (what a run on the real clock
would wait): the virtual clock stands still while code runs (``_install.VirtualTime``),
so the sum is a function of the code, to float rounding; its own test below holds two
generations of one scenario equal. Real seconds depend on the machine: no test times them.
"""

import pytest

from ._generate import RECORD_DIR, Timing, collect, collected, file_sizes
from ._install import FLOAT_ROUNDING
from ._marks import GENERATION, GENERATION_SECONDS
from .scenarios import scenarios

TOTAL_BYTES = 2_900_000
"""Every file of the record together."""
STEPS_FILE_BYTES = 540_000
"""The shared steps table."""
SCENARIO_FILE_BYTES = 340_000
"""The largest scenario file."""
ROWS = 5_500
"""Call rows generated over every scenario (a variant's whole set, before it is stored)."""
VIRTUAL_SECONDS = 2_100
"""Seconds the virtual clock jumped over every scenario: what the real clock would wait."""


def test_the_record_is_inside_its_size_budget():
    total, steps, largest = file_sizes(RECORD_DIR)
    assert total <= TOTAL_BYTES
    assert steps <= STEPS_FILE_BYTES
    assert largest <= SCENARIO_FILE_BYTES


@GENERATION
@pytest.mark.asyncio
async def test_the_generation_is_inside_its_row_and_time_budget():
    timings = [Timing.of(await collected(scenario_id)) for scenario_id in scenarios()]
    assert sum(t.rows for t in timings) <= ROWS
    assert sum(t.virtual_seconds for t in timings) <= VIRTUAL_SECONDS


@GENERATION
@pytest.mark.asyncio
async def test_two_generations_jump_the_same_virtual_seconds():
    """The scenario that waits longest: a fresh generation and the shared one agree to float
    rounding, however long the code took between the jumps."""
    scenario_id = "unix-ssh-no-elevation"
    fresh, shared = await collect(scenario_id), await collected(scenario_id)
    assert fresh.virtual_seconds > 0
    assert fresh.virtual_seconds == pytest.approx(shared.virtual_seconds, abs=FLOAT_ROUNDING)


@GENERATION
def test_a_test_of_the_generation_group_has_a_whole_generations_time(
    request: pytest.FixtureRequest,
):
    timeout = request.node.get_closest_marker("timeout")
    assert timeout is not None
    assert timeout.args == (GENERATION_SECONDS,)


def test_a_test_outside_the_group_keeps_the_projects_time(request: pytest.FixtureRequest):
    assert request.node.get_closest_marker("timeout") is None
