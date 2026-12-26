"""otto_kmodcov over hundreds of loads: the same counts every round, and nothing left behind.

    make kmodcov-nightly KMODCOV_GUESTS=kg54-64 KMODCOV_ROUNDS=20

One test per guest and boot (tests/e2e/cov/_kmodcov_lanes.py), on every plain and debug
guest behind test1. Carries ``kmodcov``, so every default lane excludes it, and
``kmodcov_stability``, which ``make kmodcov`` deselects.
"""

import pytest

from tests.e2e.cov._kmodcov_lanes import stability_cases, timeout_s

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.kmodcov_stability,
    pytest.mark.xdist_group("kmodcov_guests"),
]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(c, id=c.id, marks=pytest.mark.timeout(timeout_s(c.guest)))
        for c in stability_cases()
    ],
)
def test_every_round_counts_the_same_and_leaves_nothing_behind(case):
    pytest.fail(f"{case.id}: not implemented")
