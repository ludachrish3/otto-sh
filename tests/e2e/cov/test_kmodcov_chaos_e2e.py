"""otto_kmodcov while something goes wrong: races, a full or missing directory, failed allocations.

    make kmodcov-nightly KMODCOV_GUESTS=kg54-64 KMODCOV_SCENARIOS=full,read-only

One test per guest and scenario (tests/e2e/cov/_kmodcov_lanes.py), each in a boot of its
own. Carries ``kmodcov``, so every default lane excludes it, and ``kmodcov_chaos``, which
``make kmodcov`` deselects.
"""

import pytest

from tests.e2e.cov._kmodcov_lanes import chaos_cases, timeout_s

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.kmodcov_chaos,
    pytest.mark.xdist_group("kmodcov_guests"),
]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(c, id=c.id, marks=pytest.mark.timeout(timeout_s(c.guest)))
        for c in chaos_cases()
    ],
)
def test_the_library_survives_and_keeps_its_counts(case):
    pytest.fail(f"{case.id}: not implemented")
