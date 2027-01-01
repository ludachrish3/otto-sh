#!/usr/bin/env bash
# Throwaway: the ordinary tests of one kernel, then its stability and chaos lanes with GCC.
#   scripts/kmodcov_container_lane.sh <kernel> <guest,guest>
set -uo pipefail
export OTTO_KMODCOV_BINFMT_CHECK=/dev/null OTTO_KMODCOV_STAGE_TREES=0
export OTTO_KMODCOV_KERNELS_DIR=/home/vagrant/build/kmodcov-kernels
rc=0
uv run --no-sync pytest tests/e2e/cov/test_kmodcov_conformance_e2e.py tests/e2e/cov/test_kmodcov_versions_e2e.py tests/e2e/cov/test_kmodcov_methods_e2e.py tests/e2e/cov/test_kmodcov_debug_round_trip_e2e.py tests/e2e/cov/test_kmodcov_guest_access_e2e.py -m kmodcov -k "$1" -n0 --no-cov --durations=0 --junitxml=reports/junit/ordinary.xml || rc=1
export OTTO_KMODCOV_LANE_GUESTS=$2
uv run --no-sync pytest tests/e2e/cov/test_kmodcov_stability_e2e.py -m "kmodcov and kmodcov_stability" -n0 --randomly-dont-reorganize --no-cov --durations=0 --junitxml=reports/junit/stability.xml || rc=1
uv run --no-sync pytest tests/e2e/cov/test_kmodcov_chaos_e2e.py -m "kmodcov and kmodcov_chaos" -n0 --randomly-dont-reorganize --no-cov --durations=0 --junitxml=reports/junit/chaos.xml || rc=1
exit $rc
