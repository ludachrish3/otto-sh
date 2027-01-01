"""Nox sessions for otto-sh.

Run all default sessions:
    uv run nox

Run a single Python version's tests:
    uv run nox -s tests_unit-3.10

List available sessions:
    uv run nox --list
"""

import atexit
import hashlib
import os
import platform
import re
import shutil
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import nox
import nox_uv
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name

PYTHON_VERSIONS = ["3.10", "3.11", "3.12", "3.13", "3.14"]

# The single-interpreter ("pinned") Python for sessions that don't span the
# matrix. 3.10 — the oldest supported interpreter — deliberately: it is what
# the dev venv and the release/build CI jobs run, so single-version lanes
# exercise the floor rather than silently requiring something newer. The
# Makefile's NOX_PRIMARY mirrors this value (hand-kept pair — see
# DASHBOARD_MARKER_EXPR below for why Make can't read a Python constant).
PRIMARY_PYTHON = "3.10"

# The newest supported interpreter: the warning canary. With pytest's
# filterwarnings=error a warning only fails on versions that actually run the
# affected code, and the newest emits them first. The Makefile's NOX_CANARY
# mirrors this value (hand-kept, like PRIMARY_PYTHON).
CANARY_PYTHON = "3.14"

# The floor and the ceiling. The floor runs everything, instrumented (the
# HOSTLESS_UNIT, HOSTLESS_E2E and HOSTLESS_GUARDS bundles below); the ceiling
# runs the unit and e2e tiers with coverage off (HOSTLESS_MIDDLE_*_ARGS and
# HOSTLESS_E2E_CANARY_*_ARGS); the versions between run the unit tier only
# (HOSTLESS_MIDDLE_*_ARGS). Pinned to be exactly min/max of PYTHON_VERSIONS by
# tests/unit/test_python_matrix_tiering.py.
BOOKEND_PYTHONS = (PRIMARY_PYTHON, CANARY_PYTHON)

# JUnit XML is written into a per-target subdirectory of reports/junit/ named
# after the `make` target that drives the session (nox-unit, nox-unix,
# nox-embedded, nox), matching the layout the standalone Makefile test targets
# use. Each Python version is a separate pytest process, so the file inside the
# subdir keeps the full session name (e.g. reports/junit/nox-unit/tests_unit-3.10.xml)
# to avoid clobbering. With `--count=N` the repeats land in the same file, so a
# multi-run stability pass collects every failure for a given Python in one place.
JUNIT_DIR = Path("reports/junit")
# Where failed browser tests leave their Playwright artifacts. MUST match the
# Makefile's `--output reports/playwright` (`dashboard`, `dashboard-soak`) and
# the path CI's and nightly's `dashboard` jobs upload on failure; the Makefile
# can't read a Python constant, the same gap as DASHBOARD_MARKER_EXPR below.
PLAYWRIGHT_OUTPUT_DIR = Path("reports/playwright")


def _junitxml(session: nox.Session, group: str) -> str:
    """Return a `--junitxml=` arg pointing at reports/junit/<group>/<session>.xml."""
    return f"--junitxml={JUNIT_DIR / group / f'{session.name}.xml'}"


# The bed cell's lab file: the Makefile's LAB_FILE, which reaches a session through the
# environment only when it is named on the command line (`make LAB_FILE=... nox-unix`).
# Pinned equal to the Makefile's by tests/unit/test_lane_invariants.py.
DEFAULT_LAB_FILE = "tests/_fixtures/lab_data/tech1/lab.jsonnet"


def _module_guests_argv(pid: int, environ: "Mapping[str, str]") -> "list[str]":
    """Return the command that starts the module guests for the run of *pid*.

    The Makefile's ``module_guests`` macro, spelled for a session: the lab file and the view
    (``BED_LABS``) are the run's own, read from *environ*, where ``make`` leaves them.
    """
    labs = environ.get("BED_LABS", "")
    return [
        "python",
        "-m",
        "scripts.bed.module_guests",
        "start",
        "--lab",
        environ.get("LAB_FILE") or DEFAULT_LAB_FILE,
        *([f"--labs={labs}"] if labs else []),
        "--pid",
        str(pid),
    ]


def _start_module_guests(session: nox.Session) -> None:
    """Start the module guests before the first leg of *session* that loads a module.

    The run is this nox process: a descendant of the lane's ``make``, which holds the lease, so
    both are one run for it, and every session of one nox run asks for the same starts (the
    second finds the guests up and only checks them).
    """
    session.run(*_module_guests_argv(os.getpid(), os.environ))


nox.options.default_venv_backend = "uv"
# `lint` runs ruff check + format --check; it is part of the default gate now
# that the strict config (select=ALL minus the deny-list) is green.
# `tests_hostless_unit` stays the default and runs the whole unit tier in one
# session; `tests_hostless_unit_heavy` and `tests_hostless_unit_rest` are the
# same selection in two parts, which only CI runs on the primary Python.
# Listing them here would run the primary's unit tests twice.
nox.options.sessions = [
    "lint",
    "tests_hostless_unit",
    "tests_hostless_e2e",
    "tests_hostless_guards",
    "typecheck",
    "docs",
]

# Coverage floors: no floor lives in the noxfile. The hostless selection is
# three sessions (one per tier, below), the unit one run as two parts on the
# primary, whose three instrumented legs (the unit parts and e2e) each write a
# partial report with `--cov-fail-under=0`. The hostless floor is the Makefile's
# CI_COVERAGE_THRESHOLD, judged by `make coverage-hostless-fold` on the fold of
# those three, never on any one session's slice. The guards session records none
# (HOSTLESS_GUARDS_ARGS).
# Every other leg runs with coverage OFF: the canary's job is "does otto
# still work on the newest
# interpreter", the interior's trimmed selection cannot meet a floor, and
# tests_all's primary leg is the selection `make coverage` already gates on
# the same tree — the release runs `make coverage` itself, and that run is
# the evidence. Instrumenting a leg whose report nothing
# reads costs it ~14 % of wall time (the canary session measured 552 s with
# coverage, 473 s without) for no reader.

# `not busybox and not conformance` rides every catch-all selector below, for
# reasons unrelated to the bed and spelled out in full above the Makefile's
# M_HOSTLESS: the BusyBox artifact tier fetches ~5 MB from busybox.net and
# raises rather than skipping when it cannot, and the host-contract conformance
# suite stands up a throwaway loopback sshd and runs those artifacts as
# subprocesses. Both trees are in `testpaths` (they have to be — their lanes
# are path-less `-m` invocations) and neither carries a marker any `not X`
# clause here would otherwise catch, so without these clauses every default nox
# session selects them. `make busybox` and `make conformance` are their opt-in
# lanes.
# `not kmodcov` rides them too, and the positive `tests_unix`/`tests_embedded`
# selectors besides: the otto_kmodcov toolchain tier carries a resource marker
# of its own (`integration` for the bed matrix, `hostless` for the cross
# build), so no catch-all's other clauses deselect it — see the Makefile's
# `make kmodcov`, its opt-in lane.

# Arms the asyncio transport-leak detector's REPORTING on every hostless leg —
# the same token the Makefile's gate targets use, and deliberately the same
# value, so "which lanes are armed" stays one grep across both files.
#
# Reporting is all this buys, and that is the point. The registry itself
# (tests/_fixtures/_transport_leaks.py) is installed UNCONDITIONALLY by
# tests/conftest.py's pytest_configure, so every lane already pays to record
# transports at __init__ whether or not anyone reads the result. Armed, the
# per-test check iterates the live tracked transports — normally zero — and on
# the leak path only, prints the CREATING test and forces the gc that lands the
# ResourceWarning on it. Unarmed, that check returns before doing anything, and
# a leak instead surfaces as an unraisable warning on whichever unrelated test
# is running when the collector next fires.
#
# EVERY leg, not just the bookends, for two reasons. The cost is not
# measurable: tests/unit/host (2878 tests, the densest asyncio tree and where
# the exec-timeout transport leak fixed in dab13a7b lived) ran 20.65 s / 21.21 s
# unarmed against 20.29 s / 20.94 s armed on 2026-09-12 — armed was faster in
# both pairs, i.e. inside the noise. And "bookend-only" is a property of the
# current lane shape, not of the bug: the same leak class this is for was seen
# on tests_hostless_unit-3.11 (see _dashboard_harness._reap_orphaned_transports and
# its sibling regression test) back when the interior legs still ran tests/e2e.
#
# This can redden an interior leg that is green today, on a latent leak whose
# warning currently fires outside any test's unraisable window. That is the
# instrument working. Read the registry module's docstring before trusting a
# green either way: an UNREFERENCED transport is collected before the boundary
# and is attributed to nobody, so this flag catches a half, not the whole.
_LEAK_ENV = {"OTTO_DETECT_ASYNCIO_LEAKS": "1"}

# browser (Playwright) tests always run as their own pytest process — sync
# Playwright keeps an event loop running in the worker main thread for the
# whole session, which breaks pytest-asyncio tests that share the process.
# `dashboard` (below) is that dedicated process; every other session whose
# paths/markers could otherwise co-select browser + async tests in one
# pytest invocation (the hostless sessions, tests_all) excludes `browser`
# instead.
#
# serial_timing (wall-clock discriminators — sibling xdist workers can
# counterfeit their slow arm as a false red) is excluded from every parallel
# invocation and re-appended by a paired `-n0` leg in the same session —
# exclusion alone would make the tests CI-invisible. An instrumented serial
# leg folds into its parallel twin's report via --cov-append, so each
# session's report covers its whole run.
#
# HOSTLESS_CLAUSES is the ONE home of the hostless exclusion list: every
# hostless bundle below composes from it, so a resource exclusion added here
# reaches every leg, serial twins included — `not busybox and not conformance`
# on a serial leg is pinned for every paired leg in this file and the Makefile
# by tests/unit/test_lane_invariants.py (a serial leg that dropped them would
# fetch artifacts in a lane whose parallel half excludes them). The Makefile's
# M_HOSTLESS is the same text, held equal by that module's partition pin.
HOSTLESS_CLAUSES = (
    "not integration and not embedded and not stability and not browser "
    "and not busybox and not conformance and not kmodcov and not release_proof "
    "and not host_record_generation"
)

# BED_CLAUSES is the bed half of `make coverage`'s selection: the Makefile's
# M_COVERAGE_BED with $(M_COVERAGE) expanded, held equal to it by
# tests/unit/test_lane_invariants.py (the Makefile is the one site). The
# release's canary bed leg (tests_bed) composes from it.
BED_CLAUSES = (
    "(integration or embedded) and not stability and not browser and not busybox "
    "and not conformance and not kmodcov and not release_proof and not host_record_generation"
)
TESTS_BED_TEST_ARGS = (
    "-m",
    BED_CLAUSES + " and not serial_timing and not interpreter_agnostic",
    "--no-cov",
)
TESTS_BED_SERIAL_ARGS = (
    "-m",
    "serial_timing and " + BED_CLAUSES + " and not interpreter_agnostic",
    "-n0",
    "--no-cov",
)

# The hostless selection is three sessions, one per tier, so CI runs them as
# parallel jobs: tests_hostless_unit (tests/unit, every interpreter),
# tests_hostless_e2e (tests/e2e, the bookends) and tests_hostless_guards (the
# `interpreter_agnostic` family, the primary only). On the primary the three
# together select exactly what one session over `tests/unit tests/e2e` did —
# tests/unit/test_lane_invariants.py pins that against a literal baseline. CI
# runs the primary's unit session as two parts (HOSTLESS_HEAVY_DIRS, below), so
# its primary matrix has four rows; the pin covers the parts too.
# Each instrumented leg writes a partial report (`--cov-fail-under=0`); no
# floor judges a slice.
#
# The UNIT pair: tests/unit less the family (the guards session runs it).
HOSTLESS_UNIT_TEST_ARGS = (
    "tests/unit",
    "-m",
    HOSTLESS_CLAUSES + " and not serial_timing and not interpreter_agnostic",
    "--cov-fail-under=0",
)
HOSTLESS_UNIT_SERIAL_ARGS = (
    "tests/unit",
    "-m",
    "serial_timing and " + HOSTLESS_CLAUSES + " and not interpreter_agnostic",
    "-n0",
    "--cov-append",
    "--cov-fail-under=0",
)

# The UNIT pair in two parts, which ci.yml runs as two jobs on the primary
# Python so that neither comes near its time limit (#2408). The heavy part is
# these directories; the rest part is every other test under tests/unit, and
# derives its `--ignore=` flags from the same tuple, so a directory moves
# between the parts in one edit. Measured on a green run (worker-seconds, 9856
# in all): tests/unit/shim 1890, host 1568, suite 687 and import_budget 597,
# 48 % of the leg. To re-balance, re-measure with `--durations` over a whole
# run, move a directory that is large and self-contained into this tuple (or
# out of it), and keep the two parts within a few minutes of each other.
# Directories rather than a deselection because collecting everything costs
# about four minutes, which a part that skips most of it should not pay.
#
# Each part is an ordinary pair, a parallel leg and its `-n0` twin over the same
# paths. Each part needs at least one `serial_timing` test in its paths, because
# pytest exits 5 on an empty selection: the heavy part has them in host and
# suite, the rest part in monitor and tests/unit/*.py. The two parts together
# select exactly what HOSTLESS_UNIT_TEST_ARGS and HOSTLESS_UNIT_SERIAL_ARGS
# select, and spell the same marker expression; tests/unit/test_lane_invariants.py
# and test_python_matrix_tiering.py pin both.
HOSTLESS_HEAVY_DIRS = (
    "tests/unit/shim",
    "tests/unit/host",
    "tests/unit/suite",
    "tests/unit/import_budget",
)
HOSTLESS_REST_IGNORE_ARGS = tuple(f"--ignore={path}" for path in HOSTLESS_HEAVY_DIRS)
HOSTLESS_HEAVY_TEST_ARGS = (
    *HOSTLESS_HEAVY_DIRS,
    "-m",
    HOSTLESS_CLAUSES + " and not serial_timing and not interpreter_agnostic",
    "--cov-fail-under=0",
)
HOSTLESS_REST_TEST_ARGS = (
    "tests/unit",
    *HOSTLESS_REST_IGNORE_ARGS,
    "-m",
    HOSTLESS_CLAUSES + " and not serial_timing and not interpreter_agnostic",
    "--cov-fail-under=0",
)
HOSTLESS_HEAVY_SERIAL_ARGS = (
    *HOSTLESS_HEAVY_DIRS,
    "-m",
    "serial_timing and " + HOSTLESS_CLAUSES + " and not interpreter_agnostic",
    "-n0",
    "--cov-append",
    "--cov-fail-under=0",
)
HOSTLESS_REST_SERIAL_ARGS = (
    "tests/unit",
    *HOSTLESS_REST_IGNORE_ARGS,
    "-m",
    "serial_timing and " + HOSTLESS_CLAUSES + " and not interpreter_agnostic",
    "-n0",
    "--cov-append",
    "--cov-fail-under=0",
)

# The E2E pair: tests/e2e on the bookends. No family clause — the marker is
# declared under tests/unit only, so no e2e test carries it.
HOSTLESS_E2E_TEST_ARGS = (
    "tests/e2e",
    "-m",
    HOSTLESS_CLAUSES + " and not serial_timing",
    "--cov-fail-under=0",
)
HOSTLESS_E2E_SERIAL_ARGS = (
    "tests/e2e",
    "-m",
    "serial_timing and " + HOSTLESS_CLAUSES,
    "-n0",
    "--cov-append",
    "--cov-fail-under=0",
)

# The CANARY Python's e2e pair: the E2E pair with `--no-cov` in place of every
# coverage flag — the newest interpreter runs every product e2e test the
# primary does, uninstrumented. tests/unit/test_python_matrix_tiering.py pins
# that this pair is the E2E pair minus exactly the coverage flags.
HOSTLESS_E2E_CANARY_TEST_ARGS = (
    "tests/e2e",
    "-m",
    HOSTLESS_CLAUSES + " and not serial_timing",
    "--no-cov",
)
HOSTLESS_E2E_CANARY_SERIAL_ARGS = (
    "tests/e2e",
    "-m",
    "serial_timing and " + HOSTLESS_CLAUSES,
    "-n0",
    "--no-cov",
)

# The GUARDS leg: the `interpreter_agnostic` family, on the primary only — it
# proves the same thing on every Python (#566 Q2). One parallel leg, no
# serial_timing clause and no -n0 twin: tests/unit/test_make_quick.py pins
# that no family test is `serial_timing` (the `quick-guards` shape). Coverage is
# off: the family's subject is the checkout, not otto. Recording it took a quarter
# of the leg's time or more, for 3 lines and 13 branches of otto that no other
# primary leg reached (2027-01-01, #2530).
HOSTLESS_GUARDS_ARGS = (
    "tests/unit",
    "-m",
    HOSTLESS_CLAUSES + " and interpreter_agnostic",
    "--no-cov",
)

# The INTERIOR Pythons' pair (every PYTHON_VERSIONS entry not in
# BOOKEND_PYTHONS). Measured 2026-09-11: a full hostless leg was ~1,420 s of
# CPU per interior Python, and 65 % of it was work whose subject is not otto
# under THIS interpreter — the tests/e2e tier (real `otto` subprocesses, real
# `pip` venv builds) and the repo-policy guards that re-collect the whole tree
# in a subprocess. The interior legs run tests_hostless_unit only (no e2e
# session there), so this pair is the UNIT pair with coverage off: the same
# roots and marker expressions, `--no-cov` in place of the coverage flags —
# pinned by tests/unit/test_python_matrix_tiering.py, and the constant pairing
# itself by tests/unit/test_lane_invariants.py's serial-leg scanner.
HOSTLESS_MIDDLE_TEST_ARGS = (
    "tests/unit",
    "-m",
    HOSTLESS_CLAUSES + " and not serial_timing and not interpreter_agnostic",
    "--no-cov",
)
HOSTLESS_MIDDLE_SERIAL_ARGS = (
    "tests/unit",
    "-m",
    "serial_timing and " + HOSTLESS_CLAUSES + " and not interpreter_agnostic",
    "-n0",
    "--no-cov",
)

# The per-push browser lane's marker expression. MUST match the Makefile's
# `dashboard` target (`-m "browser and not soak"`) — `soak` is the heavy,
# minutes-long replay stress test (tests/e2e/monitor/dashboard/test_replay_soak.py),
# gated to run only on demand (`make dashboard-soak`, chromium-only; see that
# test's module docstring), never on every push. There is no single source
# these two can share: this Makefile target is invoked directly (CI's
# `dashboard-e2e` job runs `uv run nox -k <browser>`, not `make dashboard`),
# so Make has no natural way to read a Python constant here without shelling
# out to a second interpreter for one string. That gap is exactly how this
# shipped once already: nox's `dashboard` session selected bare `browser`
# (no `not soak`), so the soak test ran on every push, on every engine,
# timing out on WebKit. If either expression changes, change both.
DASHBOARD_MARKER_EXPR = "browser and not soak"

# The two browser suites the `dashboard` session runs: the monitor dashboard
# and the coverage-report SPA. Also the roots the changed-test repeat's browser
# lane looks under.
DASHBOARD_PATHS = (
    "tests/e2e/monitor/dashboard",
    "tests/e2e/cov/report_browser",
)

# A failed browser test keeps its Playwright trace (actions, DOM snapshots,
# console, network) and a screenshot, which the CI jobs upload on failure. A
# rare browser failure (#1006: a confirm dialog that never opened, no repro)
# leaves nothing else behind; a passing test keeps nothing. Each job runs one
# engine, and the per-test directory name already carries it, so no per-engine
# subdirectory.
DASHBOARD_ARTIFACT_ARGS = (
    "--tracing",
    "retain-on-failure",
    "--screenshot",
    "only-on-failure",
    "--output",
    str(PLAYWRIGHT_OUTPUT_DIR),
)

# ── The changed-test repeat (#1044): a pull request repeats the test files its
# diff adds or modifies, so a test that fails only sometimes is caught where
# it is introduced. docs/contributing.md describes it under "The changed-test
# repeat". One bundle per lane, each the lane's own marker expression and
# `-n0` with coverage off and a count. They are spelled out, like the canary
# pair above, because the lane scanners (tests/unit/test_tier_marker_invariants.py)
# read a session's bundles as literal tuples and could not see the `-m` of a
# computed one; tests/unit/test_changed_repeat_lanes.py holds each equal to its
# lane's bundle, so the two cannot drift. The FILES come from the diff
# (scripts/changed_tests.py), so these carry no path. `--count` makes N items of each test, and
# in a parallel leg xdist spreads them over the workers, as nightly's
# `--count` lanes do: a test's repeats can run at the same time as each other
# unless an xdist group holds them on one worker. It finds a test that fails
# only sometimes, not state leaking from one test into the next in one
# process (that is `tests_unit_repeat`'s job).
CHANGED_REPEAT_COUNT = 20
CHANGED_REPEAT_GUARDS_COUNT = 5
CHANGED_REPEAT_BROWSER_COUNT = 10
CHANGED_REPEAT_UNIT_ROOTS = ("tests/unit",)
CHANGED_REPEAT_E2E_ROOTS = ("tests/e2e",)
CHANGED_REPEAT_UNIT_TEST_ARGS = (
    "-m",
    HOSTLESS_CLAUSES + " and not serial_timing and not interpreter_agnostic",
    "--no-cov",
    f"--count={CHANGED_REPEAT_COUNT}",
)
CHANGED_REPEAT_UNIT_SERIAL_ARGS = (
    "-m",
    "serial_timing and " + HOSTLESS_CLAUSES + " and not interpreter_agnostic",
    "-n0",
    "--no-cov",
    f"--count={CHANGED_REPEAT_COUNT}",
)
CHANGED_REPEAT_GUARDS_ARGS = (
    "-m",
    HOSTLESS_CLAUSES + " and interpreter_agnostic",
    "--no-cov",
    f"--count={CHANGED_REPEAT_GUARDS_COUNT}",
)
CHANGED_REPEAT_E2E_TEST_ARGS = (
    "-m",
    HOSTLESS_CLAUSES + " and not serial_timing",
    "--no-cov",
    f"--count={CHANGED_REPEAT_COUNT}",
)
CHANGED_REPEAT_E2E_SERIAL_ARGS = (
    "-m",
    "serial_timing and " + HOSTLESS_CLAUSES,
    "-n0",
    "--no-cov",
    f"--count={CHANGED_REPEAT_COUNT}",
)
CHANGED_REPEAT_BROWSER_ARGS = (
    "-m",
    DASHBOARD_MARKER_EXPR,
    "--no-cov",
    f"--count={CHANGED_REPEAT_BROWSER_COUNT}",
)

# The diff the changed-test repeat reads. In a pull request's CI the checkout
# is the merge commit, whose first parent is `main`: HEAD^1..HEAD is the pull
# request. Locally, name the range: CHANGED_TESTS_RANGE=origin/main...HEAD.
CHANGED_TESTS_RANGE_ENV = "CHANGED_TESTS_RANGE"
CHANGED_TESTS_DEFAULT_RANGE = "HEAD^1..HEAD"

# pytest's "no tests collected": every test in the changed files belongs to
# another lane (a bed-only test, a browser test in a hostless lane). That is
# nothing to repeat here, so it is green for the repeat's COLLECTION only
# (`_repeated_files`). A repeat run starts after its collection found a test,
# so exit 5 from a run is a disagreement and stays red.
NO_TESTS_COLLECTED = 5


# ── The catch-all sessions' bundles. The `interpreter_agnostic` family (tests
# whose subject is the repository, its build files or a generated corpus) runs
# on PRIMARY_PYTHON only: it proves the same thing on every Python and already
# runs, instrumented, in `make coverage` (#566 Q2). Every non-primary bundle
# deselects it and runs with coverage off. Each `*_TEST_ARGS` has a
# `*_SERIAL_ARGS` twin carrying the same clauses with `serial_timing` flipped
# (tests/unit/test_lane_invariants.py's serial-leg scanner); the per-session
# branching and the trim are pinned by tests/unit/test_python_matrix_tiering.py.
UNIT_TEST_ARGS = (
    "tests/unit",
    "-m",
    (
        "not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation and not serial_timing"
    ),
)
UNIT_SERIAL_ARGS = (
    "tests/unit",
    "-m",
    (
        "serial_timing and not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation"
    ),
    "-n0",
    "--cov-append",
)
UNIT_NONPRIMARY_TEST_ARGS = (
    "tests/unit",
    "-m",
    (
        "not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation and not serial_timing "
        "and not interpreter_agnostic"
    ),
    "--no-cov",
)
UNIT_NONPRIMARY_SERIAL_ARGS = (
    "tests/unit",
    "-m",
    (
        "serial_timing and not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation "
        "and not interpreter_agnostic"
    ),
    "-n0",
    "--no-cov",
)
INTEGRATION_TEST_ARGS = (
    "tests/unit",
    "tests/integration",
    "-m",
    (
        "not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation and not serial_timing"
    ),
)
INTEGRATION_SERIAL_ARGS = (
    "tests/unit",
    "tests/integration",
    "-m",
    (
        "serial_timing and not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation"
    ),
    "-n0",
    "--cov-append",
)
INTEGRATION_NONPRIMARY_TEST_ARGS = (
    "tests/unit",
    "tests/integration",
    "-m",
    (
        "not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation and not serial_timing "
        "and not interpreter_agnostic"
    ),
    "--no-cov",
)
INTEGRATION_NONPRIMARY_SERIAL_ARGS = (
    "tests/unit",
    "tests/integration",
    "-m",
    (
        "serial_timing and not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation "
        "and not interpreter_agnostic"
    ),
    "-n0",
    "--no-cov",
)
TESTS_ALL_TEST_ARGS = (
    "-m",
    (
        "not browser and not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation "
        "and not serial_timing"
    ),
    "--no-cov",
)
TESTS_ALL_SERIAL_ARGS = (
    "-m",
    (
        "serial_timing and not browser and not stability and not busybox and not conformance "
        "and not kmodcov and not release_proof and not host_record_generation"
    ),
    "-n0",
    "--no-cov",
)
TESTS_ALL_NONPRIMARY_TEST_ARGS = (
    "-m",
    (
        "not browser and not stability and not busybox and not conformance and not kmodcov "
        "and not release_proof and not host_record_generation "
        "and not serial_timing and not interpreter_agnostic"
    ),
    "--no-cov",
)
TESTS_ALL_NONPRIMARY_SERIAL_ARGS = (
    "-m",
    (
        "serial_timing and not browser and not stability and not busybox and not conformance "
        "and not kmodcov and not release_proof and not host_record_generation "
        "and not interpreter_agnostic"
    ),
    "-n0",
    "--no-cov",
)


@nox_uv.session(python=PYTHON_VERSIONS, uv_groups=["dev"])
def tests_unit(session: nox.Session) -> None:
    """Run the unit *level* tier (tests/unit only; no testbed) under each Python.

    The PRIMARY_PYTHON runs the full pair; every other interpreter runs the
    pair with the `interpreter_agnostic` family deselected and coverage off
    (see the bundle comment above). Bundles are named so the lane scanners
    read them.
    """
    parallel_junit = _junitxml(session, "nox-unit")
    serial_junit = _junitxml(session, "nox-unit-serial")
    if session.python == PRIMARY_PYTHON:
        session.run("pytest", *UNIT_TEST_ARGS, parallel_junit, *session.posargs)
        session.run("pytest", *UNIT_SERIAL_ARGS, serial_junit, *session.posargs)
    else:
        session.run("pytest", *UNIT_NONPRIMARY_TEST_ARGS, parallel_junit, *session.posargs)
        session.run("pytest", *UNIT_NONPRIMARY_SERIAL_ARGS, serial_junit, *session.posargs)


@nox_uv.session(python=PYTHON_VERSIONS, uv_groups=["dev"])
def tests_integration(session: nox.Session) -> None:
    """Run the unit + integration *level* tiers (tests/unit + tests/integration).

    Cumulative directory-based level: needs the full lab (the integration tier
    includes the Linux-VM, Zephyr, and Docker tests). No coverage gate — a single
    environment exercises only a slice of otto. The PRIMARY_PYTHON runs the
    full pair; every other interpreter deselects the `interpreter_agnostic`
    family and runs coverage off (see the bundle comment above).
    """
    parallel_junit = _junitxml(session, "nox-integration")
    serial_junit = _junitxml(session, "nox-integration-serial")
    if session.python == PRIMARY_PYTHON:
        session.run("pytest", *INTEGRATION_TEST_ARGS, parallel_junit, *session.posargs)
        session.run("pytest", *INTEGRATION_SERIAL_ARGS, serial_junit, *session.posargs)
    else:
        session.run("pytest", *INTEGRATION_NONPRIMARY_TEST_ARGS, parallel_junit, *session.posargs)
        session.run("pytest", *INTEGRATION_NONPRIMARY_SERIAL_ARGS, serial_junit, *session.posargs)


@nox_uv.session(python=PYTHON_VERSIONS, uv_groups=["dev"])
def tests_hostless_unit(session: nox.Session) -> None:
    """Run the no-testbed ``tests/unit`` tier, less the guards family, on every Python.

    The PRIMARY_PYTHON runs the instrumented UNIT pair; every other
    interpreter the HOSTLESS_MIDDLE pair (the same selection, coverage off).
    One of the three hostless sessions (with ``tests_hostless_e2e`` and
    ``tests_hostless_guards``) that ``nox.options.sessions`` defaults to.
    The nightly run, the interior and canary legs and a run by hand use this
    session as it is; ``.github/workflows/ci.yml`` runs the primary's
    selection as its two parts, ``tests_hostless_unit_heavy`` and
    ``tests_hostless_unit_rest``, in two jobs. The junit group names are
    shared, so reports/junit/nox-hostless/<session>.xml is one file per
    session.
    """
    # Each branch spells its bundles by NAME: the lane scanners in
    # tests/unit/test_tier_marker_invariants.py expand `*MODULE_CONSTANT` and
    # drop anything else, so a bundle passed through a local would read as a
    # path-less, marker-less `pytest` — and be judged as reaching every tier.
    parallel_junit = _junitxml(session, "nox-hostless")
    serial_junit = _junitxml(session, "nox-hostless-serial")
    if session.python == PRIMARY_PYTHON:
        session.run(
            "pytest", *HOSTLESS_UNIT_TEST_ARGS, parallel_junit, *session.posargs, env=_LEAK_ENV
        )
        session.run(
            "pytest", *HOSTLESS_UNIT_SERIAL_ARGS, serial_junit, *session.posargs, env=_LEAK_ENV
        )
    else:
        session.run(
            "pytest", *HOSTLESS_MIDDLE_TEST_ARGS, parallel_junit, *session.posargs, env=_LEAK_ENV
        )
        session.run(
            "pytest", *HOSTLESS_MIDDLE_SERIAL_ARGS, serial_junit, *session.posargs, env=_LEAK_ENV
        )


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
def tests_hostless_unit_heavy(session: nox.Session) -> None:
    """Run the heaviest directories of ``tests/unit`` (HOSTLESS_HEAVY_DIRS), instrumented.

    The first of two parts of ``tests_hostless_unit``'s primary selection, run
    by ``ci.yml`` and ``nightly.yml`` beside ``tests_hostless_unit_rest``. A
    parallel leg and its ``-n0`` serial twin over the same directories. Its
    coverage data is one of the files ``make coverage-hostless-fold`` combines;
    the floor is judged on the fold, never on this part.
    """
    parallel_junit = _junitxml(session, "nox-hostless")
    serial_junit = _junitxml(session, "nox-hostless-serial")
    # each leg spells its bundle by NAME, as the lane scanners read it
    session.run(
        "pytest", *HOSTLESS_HEAVY_TEST_ARGS, parallel_junit, *session.posargs, env=_LEAK_ENV
    )
    session.run(
        "pytest", *HOSTLESS_HEAVY_SERIAL_ARGS, serial_junit, *session.posargs, env=_LEAK_ENV
    )


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
def tests_hostless_unit_rest(session: nox.Session) -> None:
    """Run the rest of ``tests/unit`` (all but HOSTLESS_HEAVY_DIRS), instrumented.

    The second of two parts of ``tests_hostless_unit``'s primary selection, run
    by ``ci.yml`` and ``nightly.yml`` beside ``tests_hostless_unit_heavy``. A
    parallel leg and its ``-n0`` serial twin, both ignoring the heavy
    directories. The floor is judged on the fold of the primary's three
    instrumented sessions' data (both parts and e2e).
    """
    parallel_junit = _junitxml(session, "nox-hostless")
    serial_junit = _junitxml(session, "nox-hostless-serial")
    session.run("pytest", *HOSTLESS_REST_TEST_ARGS, parallel_junit, *session.posargs, env=_LEAK_ENV)
    session.run("pytest", *HOSTLESS_REST_SERIAL_ARGS, serial_junit, *session.posargs, env=_LEAK_ENV)


@nox_uv.session(python=PYTHON_VERSIONS, uv_groups=["dev"])
def tests_bed(session: nox.Session) -> None:
    """Run the bed half of ``make coverage``'s selection, uninstrumented, pass/fail.

    ``make nox-release`` runs it on the CANARY_PYTHON only: the release's
    cross-version bed leg. The hostless half on every non-primary Python is
    CI's (``tests_hostless_unit``, ``tests_hostless_e2e``). The
    ``interpreter_agnostic`` family is deselected (it runs on the primary
    only). Requires the dev VM with Vagrant hosts up; not run in CI. The bed's lease must be
    held (`make bed-lease`): the session starts the module guests under it.
    """
    # Bundles spelled by NAME, as in tests_hostless_unit: the lane scanners
    # expand `*MODULE_CONSTANT` only.
    parallel_junit = _junitxml(session, "nox-bed")
    serial_junit = _junitxml(session, "nox-bed-serial")
    _start_module_guests(session)
    session.run("pytest", *TESTS_BED_TEST_ARGS, parallel_junit, *session.posargs, env=_LEAK_ENV)
    session.run("pytest", *TESTS_BED_SERIAL_ARGS, serial_junit, *session.posargs, env=_LEAK_ENV)


@nox_uv.session(python=list(BOOKEND_PYTHONS), uv_groups=["dev"])
def tests_hostless_e2e(session: nox.Session) -> None:
    """Run the no-testbed ``tests/e2e`` tier on the bookend Pythons.

    The PRIMARY_PYTHON runs the instrumented E2E pair, the CANARY_PYTHON the
    same selection with coverage off. The interior versions run no e2e: its
    subject (real ``otto`` subprocesses, real ``pip`` venv builds) is the same
    on every Python.
    """
    parallel_junit = _junitxml(session, "nox-hostless")
    serial_junit = _junitxml(session, "nox-hostless-serial")
    if session.python == PRIMARY_PYTHON:
        session.run(
            "pytest", *HOSTLESS_E2E_TEST_ARGS, parallel_junit, *session.posargs, env=_LEAK_ENV
        )
        session.run(
            "pytest", *HOSTLESS_E2E_SERIAL_ARGS, serial_junit, *session.posargs, env=_LEAK_ENV
        )
    else:
        session.run(
            "pytest",
            *HOSTLESS_E2E_CANARY_TEST_ARGS,
            parallel_junit,
            *session.posargs,
            env=_LEAK_ENV,
        )
        session.run(
            "pytest",
            *HOSTLESS_E2E_CANARY_SERIAL_ARGS,
            serial_junit,
            *session.posargs,
            env=_LEAK_ENV,
        )


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
def tests_hostless_guards(session: nox.Session) -> None:
    """Run the ``interpreter_agnostic`` guards family, on the primary Python only, coverage off.

    One parallel leg: the family has no ``serial_timing`` member (see
    HOSTLESS_GUARDS_ARGS).
    """
    session.run(
        "pytest",
        *HOSTLESS_GUARDS_ARGS,
        _junitxml(session, "nox-hostless"),
        *session.posargs,
        env=_LEAK_ENV,
    )


# The host record's generation tests (`host_record_generation`, applied by
# tests/unit/host_record/conftest.py): they run otto's verbs against in-memory
# stand-ins and compare what happened with the record committed under
# tests/unit/host_record/record/. Every unit lane reads that committed record and
# deselects them (`not host_record_generation` in HOSTLESS_CLAUSES and the bundles
# above): generating costs minutes, so it runs here, once, uninstrumented.
HOST_RECORD_ARGS = (
    "tests/unit/host_record",
    "-m",
    "host_record_generation",
    "--no-cov",
)


@nox_uv.session(python=PYTHON_VERSIONS, uv_groups=["dev"])
def tests_host_record(session: nox.Session) -> None:
    """Regenerate the host record and compare it with the committed one, coverage off.

    CI runs it on the PRIMARY_PYTHON when a pull request's diff reaches the
    record (``.github/workflows/ci.yml``'s ``host-record`` job); nightly runs it
    on every Python, and ``make host-record`` (which ``make release-campaign``
    invokes) on every Python too.
    """
    session.run(
        "pytest",
        *HOST_RECORD_ARGS,
        _junitxml(session, "host-record"),
        *session.posargs,
        env=_LEAK_ENV,
    )


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
def tests_unit_repeat(session: nox.Session) -> None:
    """Repeat the whole ``tests/unit`` tree in one process to catch state leaks.

    Many unit tests mutate process-global state and rely on it being pristine:
    they register into the ``otto.registry.Registry`` singletons (``INSTRUCTIONS``,
    ``LOADER_CLASSES``, ``CLI_COMMANDS``, ``OPTIONS`` …) via ``@instruction`` /
    ``register_*`` / ``register_options``, import packages/projects from
    a ``tmp_path``, or ``monkeypatch.delitem`` an ``otto.cli.*`` submodule from
    ``sys.modules``. A test that leaves any of that behind is invisible to a
    single CI pass but breaks the second time it runs in the same process —
    which is why such leaks only ever surfaced in the nightly ``--count`` matrix,
    several nights after landing (issue #108, and the earlier SUITES leak).

    Running the whole no-VM ``tests/unit`` tree twice in one process — less the
    ``busybox`` tier, which fetches from the network (see the ``-m`` below) —
    (``--count=2 --repeat-scope=session``, single-process via a cleared
    ``addopts``) trips any such regression. It is nightly's ``unit-repeat`` job
    (#795): at ~60 min it was CI's longest job by a factor of two and set every
    pull request's wall clock, while the registry class above is now restored
    per test by the root conftest's ``_isolate_registries`` and the tmp-import
    class by ``purge_tmp_imports``; what the repeat still catches is the class
    nobody has named yet. The ``interpreter_agnostic`` modules are left out:
    their subject is not otto in this process, whose state is what leaks, and
    repeating them is most of the job's wall clock
    (see the ``-m`` comment below). Single-process is deliberate: under
    ``-n auto`` the repeated items scatter across workers, so within-module
    collisions become probabilistic and cross-module leaks (a later test
    broken by an earlier one) are masked entirely — exactly how the nightly
    missed the ``test_root_group`` → ``test_listing`` desync. One Python is
    sufficient (isolation leakage is interpreter-version-independent — the
    primary, 3.10); clearing ``addopts`` drops the repo-wide ``-n auto`` and
    coverage so the repeat is single-process (strictest accumulation) and
    quick. Supersedes the former
    ``tests_suite_repeat`` (``tests/unit/suite`` ⊂ ``tests/unit``).

    Nightly runs it as four parallel jobs, each over every fourth file of the
    tree (``-- --unit-repeat-shard=i/4``, an option ``tests/unit/conftest.py``
    adds): whole, the job ran past its two-hour bound (#1442). Without it, it
    runs every file.
    """
    session.run(
        "pytest",
        "tests/unit",
        # `not busybox`, on a lane that selects by PATH. Every other default
        # lane carries this clause because it selects by marker; this one had
        # no `-m` at all, so it selected `tests/unit/host/test_busybox_artifacts.py`'s
        # five artifact tests whole — a ~5 MB busybox.net fetch, and a fixture
        # that RAISES rather than skips when upstream is down, inside a job
        # that runs on every push and every PR and gates `report-failure`.
        # Measured before the clause: 5 of 5483 collected items were the
        # `busybox` tier, and the lane's exact invocation against an empty
        # cache fetched all five artifacts. The whole G8 guard family reasons
        # over `-m` expressions and so could not see a path-only lane;
        # tests/unit/test_tier_marker_invariants.py's G8f now covers that
        # shape, and reds if this clause goes away.
        #
        # `not stability` rides along because an all-negation expression is a
        # catch-all by G4's rule whatever path scopes it, and this is the
        # spelling every other tests/unit lane uses. It deselects nothing today
        # (measured: `-m stability` over tests/unit collects 0 of 5484), so the
        # isolation guard's coverage is unchanged. `serial_timing` is
        # deliberately NOT excluded, unlike the sibling lanes: those exclude it
        # because they run under `-n auto` and re-append it in a paired `-n0`
        # leg, and this session is single-process already.
        #
        # `not conformance` rides along for the same reason `not stability`
        # does: this is an all-negation expression and so a catch-all by G4's
        # rule whatever path scopes it. It deselects nothing today — the lane
        # names `tests/unit`, and every conformance test lives under
        # `tests/conformance` — which makes it the clause that stays correct if
        # a conformance-marked module ever lands under `tests/unit`.
        #
        # `not interpreter_agnostic`: this session hunts state that leaks from
        # one test into the next, and the interpreter-agnostic guards hold no
        # registry state to leak — they read build files and spawn child
        # pytests. Repeating them doubles the subprocess collections, the most
        # expensive shape left in the family, for a question they cannot answer.
        # CI measured the job at 56-63 min (2026-11-01), the longest in the
        # workflow by a factor of two. Pinned by tests/unit/test_python_matrix_tiering.py.
        "-m",
        "not stability and not busybox and not conformance and not kmodcov and not release_proof "
        "and not host_record_generation and not interpreter_agnostic",
        # The shim differential is interpreter-DEPENDENT (it runs the
        # completion shim the user's Python executes against Typer in-process),
        # so it is not in the family and runs on every Python in the matrix.
        # It is still one test of ~4 min single-process: this session keeps it
        # out by path. Pinned by tests/unit/test_python_matrix_tiering.py.
        "--ignore=tests/unit/shim/test_differential.py",
        # Clearing addopts must still re-state `-p no:tach`: the override drops
        # pyproject's entry whole, and that flag is the only thing protecting
        # plugin LOAD from issue #193 (the conftest stub seeds too late).
        # Pinned by tests/unit/test_lane_invariants.py.
        "-o",
        "addopts=-p no:tach",
        "--count=2",
        "--repeat-scope=session",
        _junitxml(session, "nox-unit-repeat"),
        *session.posargs,
    )


@nox_uv.session(python=PYTHON_VERSIONS, uv_groups=["dev"])
def tests_unix(session: nox.Session) -> None:
    """Run the Unix-VM integration suite (incl. multi-hop) under each Python.

    Requires the dev VM with Vagrant hosts up; not run in CI. The bed's lease must be held
    (`make bed-lease`): the session starts the module guests under it. No coverage gate
    is enforced — a single environment exercises only a slice of otto. Bare
    positive selector, so `not stability and not chaos` are both required
    here rather than riding a catch-all's exclusion: tests/e2e/chaos/ shares
    the `integration` marker with this slice, so without the exclusion this
    session would co-select chaos scenarios that soft-reboot the leased host
    and blackhole SSH mid-suite (mirrors the Makefile's `M_UNIX`).
    """
    _start_module_guests(session)
    session.run(
        "pytest",
        "-m",
        "integration and not embedded and not stability and not chaos and not kmodcov "
        "and not release_proof "
        "and not serial_timing",
        _junitxml(session, "nox-unix"),
        *session.posargs,
    )
    session.run(
        "pytest",
        "-m",
        "serial_timing and integration and not embedded and not stability and not chaos "
        "and not kmodcov and not release_proof",
        "-n0",
        "--cov-append",
        _junitxml(session, "nox-unix-serial"),
        *session.posargs,
    )


@nox_uv.session(python=PYTHON_VERSIONS, uv_groups=["dev"])
def tests_embedded(session: nox.Session) -> None:
    """Run the embedded (Zephyr) suite under each supported Python.

    Requires the Vagrant lab (zephyr VM) up; not run in CI. Serialization is
    handled by the per-device xdist_group + console lock in
    tests/integration/host/conftest.py, so no -n0 is forced. No coverage
    gate. Bare positive selector, so `not stability and not chaos` are both
    required here rather than riding a catch-all's exclusion:
    tests/e2e/chaos/ shares the `embedded` marker with this slice (the
    console-client-death scenario), so without the exclusion this session
    would co-select it (mirrors the Makefile's `M_EMBEDDED`).
    """
    session.run(
        "pytest",
        "-m",
        "embedded and not stability and not chaos and not kmodcov and not release_proof",
        _junitxml(session, "nox-embedded"),
        *session.posargs,
    )


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
def chaos(session: nox.Session) -> None:
    """Tier-3 chaos lane, unix legs (opt-in; run via `make chaos`).

    Bed-hostile by design: scenarios interrupt/SIGKILL real otto subprocesses
    mid-flight on a leased unix host, blackhole SSH over the data-plane
    link, and soft-reboot the leased host. Requires the lab VMs and EXCLUSIVE
    bed use — never co-run with any other bed lane. No coverage: these runs
    exist to hunt teardown leaks, not to measure lines.
    """
    session.run(
        "pytest",
        "tests/e2e/chaos",
        "-m",
        "chaos and not embedded",
        "--no-cov",
        "-p",
        "no:cacheprovider",
        _junitxml(session, "nox-chaos"),
        *session.posargs,
    )


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
def chaos_embedded(session: nox.Session) -> None:
    """Tier-3 chaos lane, zephyr console leg (opt-in; run via `make chaos-embedded`).

    Separate from `chaos` on purpose: the console-client-death scenario
    reproduces the trigger class of the 2026-08-01 fat-board wedge, and a
    failure can require a manual zephyr bed restart. Run it deliberately,
    never as a rider.
    """
    session.run(
        "pytest",
        "tests/e2e/chaos",
        "-m",
        "chaos and embedded",
        "--no-cov",
        "-p",
        "no:cacheprovider",
        _junitxml(session, "nox-chaos-embedded"),
        *session.posargs,
    )


@nox_uv.session(python=PYTHON_VERSIONS, uv_groups=["dev"])
def tests_all(session: nox.Session) -> None:
    """Run the full suite — unit + integration + hops — under each supported Python.

    Requires the dev VM with Vagrant hosts up; not run in CI. The bed's lease must be held
    (`make bed-lease`): the session starts the module guests under it. Pytest's
    default ``testpaths`` (from pyproject.toml) covers the full tree, so no
    path filter is passed here. `browser` is excluded (see module-level
    comment above) — run it via `nox -s dashboard` / `make dashboard`
    instead. `stability` is excluded because those tests are bed-hostile
    (the SIGSTOP-wedge test stops test2's sshd; any other worker's fresh
    ssh to test2 then times out) — they own the bed only in the dedicated
    `make stability-tunnel` lane.

    Uninstrumented on every interpreter (`--no-cov`): the primary leg's
    selection is what ``make coverage`` gates at 95.5 % on the same tree,
    and a second floor here was a lower reading of the same run that only
    the release read (owner ruling 5, #566: deleted). Every other
    interpreter also deselects the `interpreter_agnostic` family — it runs
    on the primary only.
    """
    parallel_junit = _junitxml(session, "nox")
    serial_junit = _junitxml(session, "nox-all-serial")
    _start_module_guests(session)
    if session.python == PRIMARY_PYTHON:
        session.run("pytest", *TESTS_ALL_TEST_ARGS, parallel_junit, *session.posargs)
        session.run("pytest", *TESTS_ALL_SERIAL_ARGS, serial_junit, *session.posargs)
    else:
        session.run("pytest", *TESTS_ALL_NONPRIMARY_TEST_ARGS, parallel_junit, *session.posargs)
        session.run("pytest", *TESTS_ALL_NONPRIMARY_SERIAL_ARGS, serial_junit, *session.posargs)


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
@nox.parametrize("browser", ["chromium", "firefox", "webkit"])
def dashboard(session: nox.Session, browser: str) -> None:
    """Run the monitor-dashboard + coverage-report browser e2e suites for one engine.

    Parametrized over Chromium (Blink), Firefox (Gecko), and WebKit (Safari):
    `nox -s dashboard` runs all three (serially — nox has no in-process
    session parallelism), while CI's `dashboard` matrix runs each variant in
    its OWN parallel job (see `.github/workflows/ci.yml`), so wall-clock is one
    engine's runtime, not three. Select one locally with `nox -k <browser>`.
    The one Safari-specific test is `@only_browser("webkit")`, so it runs only
    in the webkit variant and skips (not silently) in the others. Kept out of
    the hostless gate (and its 5-Python CI matrix) so only this session needs a
    browser binary; installs just this variant's engine.

    Uses `DASHBOARD_MARKER_EXPR` (`browser and not soak`), matching `make
    dashboard` exactly: this is the per-push lane, and the `soak` replay
    stress test (test_replay_soak.py) is on-demand only (`make
    dashboard-soak`) — see `DASHBOARD_MARKER_EXPR`'s comment for why this
    string is a hand-kept duplicate rather than a shared constant, and why
    that duplication is exactly what let the soak run on every push here
    before this comment existed.

    Runs both suites in one pytest invocation: `tests/e2e/monitor/dashboard`
    (the monitor dashboard, through a real `MonitorServer`) and
    `tests/e2e/cov/report_browser` (the coverage-report SPA — both its
    `file://` lane and, since it landed, the served-CSP lane against a real
    HTTP server; see `tests/_fixtures/_csp_server.py`). This is what puts the
    coverage-report suite's browser matrix into CI: this session is what
    `.github/workflows/ci.yml`'s `dashboard` job runs per engine.

    Both suites drive a BUILT React bundle (`src/otto/_webassets/monitor/dist/`
    and `src/otto/_webassets/covapp/dist/` respectively) —
    there's no legacy static fallback since the React cutover, so both
    `dist/` dirs must already exist before this session runs. Building them
    needs Node/npm (`make web`, which installs web/'s dependencies itself),
    which nox-uv's per-session venvs (Python-only, one per `PYTHON_VERSIONS`
    entry) have no way to provision. Rather than bolt a Node toolchain onto a
    nox session, that step lives directly in `.github/workflows/ci.yml`'s
    `dashboard` job, ahead of the nox call; `make dashboard` (the local/dev
    entrypoint) carries the same prerequisite —
    and, unlike this session, rebuilds a dist that has gone stale against
    web/src/ rather than only one that is missing.
    That job runs in Playwright's image (tagged from uv.lock), which already
    carries each engine and its system libraries, so the `playwright install`
    below finds the engine in place; locally it downloads the engine.
    """
    session.run("playwright", "install", browser)
    session.run(
        "pytest",
        *DASHBOARD_PATHS,
        "-m",
        DASHBOARD_MARKER_EXPR,
        "--browser",
        browser,
        # CI-only lane: unlike `make dashboard` (which writes coverage data for
        # `make coverage` to fold in via --cov-append), this job stands alone
        # with nothing to combine into, so coverage stays off entirely.
        "--no-cov",
        *DASHBOARD_ARTIFACT_ARGS,
        _junitxml(session, f"dashboard-{browser}"),
        *session.posargs,
    )


def _changed_test_files(session: nox.Session, roots: "tuple[str, ...]") -> "list[str]":
    """Return the test files the diff adds or modifies under *roots* (scripts/changed_tests.py)."""
    rev_range = os.environ.get(CHANGED_TESTS_RANGE_ENV, CHANGED_TESTS_DEFAULT_RANGE)
    # stderr=None: nox folds stderr into the captured output by default, and
    # a warning printed there would be handed to pytest as a path.
    listing = session.run(
        "python",
        "scripts/changed_tests.py",
        "--range",
        rev_range,
        *roots,
        silent=True,
        stderr=None,
    )
    return (listing or "").split()


def _selected_files(listing: str, files: "list[str]") -> "list[str]":
    """Return the *files* that ``pytest --collect-only -qq`` lists with a selected test.

    ``-qq`` prints one ``path: count`` line per file that keeps an item after
    ``-m`` and ``-k``. Every other line (a warning, a summary, a blank) is
    ignored; the result keeps *files*' order.
    """
    counts: "dict[str, int]" = {}
    for line in listing.splitlines():
        path, sep, count = line.rpartition(": ")
        if sep and count.strip().isdigit():
            counts[path.strip()] = int(count)
    return [path for path in files if counts.get(path, 0) > 0]


def _repeated_files(
    session: nox.Session,
    files: "list[str]",
    bundle: "tuple[str, ...]",
    env: "dict[str, str] | None" = None,
) -> "list[str]":
    """Return the *files* in which *bundle*'s marker expression selects at least one test.

    The repeat plugin multiplies a file's items while it generates them, before
    ``-m`` deselects any, so a file no lane runs (the stability-only line-cut
    sweep) would still be built ``--count`` times over in every worker (#1394).
    One collection at count 1, with the run's own selection, tells which files
    to hand the repeat. A collection error still fails the session, and so does
    a listing that names no kept file yet is not blank: pytest prints only blank
    lines when nothing is selected, so anything else is a listing this parser
    cannot read (a verbosity setting, say) and a silent empty selection would
    repeat nothing and pass.
    """
    selection = [token for token in bundle if not token.startswith("--count=")]
    # stderr=None for the same reason as `_changed_test_files`.
    listing = session.run(
        "pytest",
        "--collect-only",
        "-qq",
        "-n0",
        *files,
        *selection,
        *session.posargs,
        silent=True,
        stderr=None,
        env=env,
        success_codes=[0, NO_TESTS_COLLECTED],
    )
    listing = listing or ""
    selected = _selected_files(listing, files)
    if not selected and listing.strip():
        head = "\n".join([line for line in listing.splitlines() if line.strip()][:5])
        session.error(
            "the repeat's collection listing could not be read (expected `path: count` lines); "
            f"its first lines:\n{head}"
        )
    dropped = [path for path in files if path not in selected]
    session.log(f"repeat keeps {selected or 'no file'}; drops {dropped or 'no file'}")
    return selected


@nox_uv.session(python=PYTHON_VERSIONS, uv_groups=["dev"])
def tests_changed_repeat_unit(session: nox.Session) -> None:
    """Repeat the ``tests/unit`` files the diff adds or modifies (less the guards family).

    The changed-test repeat (#1044): the lane ``tests_hostless_unit`` runs,
    over the diff's files only, ``CHANGED_REPEAT_COUNT`` times each. One
    failure in any repeat fails the session; nothing is retried. CI runs that
    lane as two parts (``tests_hostless_unit_heavy`` and
    ``tests_hostless_unit_rest``) but repeats it once: the parts together
    select what ``tests_hostless_unit`` does, so this one session covers both.
    """
    files = _changed_test_files(session, CHANGED_REPEAT_UNIT_ROOTS)
    if not files:
        session.skip("the diff adds or modifies no test file under tests/unit")
    if kept := _repeated_files(session, files, CHANGED_REPEAT_UNIT_TEST_ARGS, env=_LEAK_ENV):
        session.run(
            "pytest",
            *kept,
            *CHANGED_REPEAT_UNIT_TEST_ARGS,
            _junitxml(session, "changed-repeat"),
            *session.posargs,
            env=_LEAK_ENV,
            success_codes=[0],
        )
    if kept := _repeated_files(session, files, CHANGED_REPEAT_UNIT_SERIAL_ARGS, env=_LEAK_ENV):
        session.run(
            "pytest",
            *kept,
            *CHANGED_REPEAT_UNIT_SERIAL_ARGS,
            _junitxml(session, "changed-repeat-serial"),
            *session.posargs,
            env=_LEAK_ENV,
            success_codes=[0],
        )


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
def tests_changed_repeat_guards(session: nox.Session) -> None:
    """Repeat the ``interpreter_agnostic`` guards in the files the diff adds or modifies.

    The changed-test repeat's guards lane: what ``tests_hostless_guards``
    runs, over the diff's files only, on the primary Python only.
    """
    files = _changed_test_files(session, CHANGED_REPEAT_UNIT_ROOTS)
    if not files:
        session.skip("the diff adds or modifies no test file under tests/unit")
    if kept := _repeated_files(session, files, CHANGED_REPEAT_GUARDS_ARGS, env=_LEAK_ENV):
        session.run(
            "pytest",
            *kept,
            *CHANGED_REPEAT_GUARDS_ARGS,
            _junitxml(session, "changed-repeat"),
            *session.posargs,
            env=_LEAK_ENV,
            success_codes=[0],
        )


@nox_uv.session(python=list(BOOKEND_PYTHONS), uv_groups=["dev"])
def tests_changed_repeat_e2e(session: nox.Session) -> None:
    """Repeat the hostless tests in the ``tests/e2e`` files the diff adds or modifies.

    The changed-test repeat's e2e lane: what ``tests_hostless_e2e`` runs, over
    the diff's files only, on the bookend Pythons. A browser test in one of
    those files is deselected here and repeated by
    ``tests_changed_repeat_browser``.
    """
    files = _changed_test_files(session, CHANGED_REPEAT_E2E_ROOTS)
    if not files:
        session.skip("the diff adds or modifies no test file under tests/e2e")
    if kept := _repeated_files(session, files, CHANGED_REPEAT_E2E_TEST_ARGS, env=_LEAK_ENV):
        session.run(
            "pytest",
            *kept,
            *CHANGED_REPEAT_E2E_TEST_ARGS,
            _junitxml(session, "changed-repeat"),
            *session.posargs,
            env=_LEAK_ENV,
            success_codes=[0],
        )
    if kept := _repeated_files(session, files, CHANGED_REPEAT_E2E_SERIAL_ARGS, env=_LEAK_ENV):
        session.run(
            "pytest",
            *kept,
            *CHANGED_REPEAT_E2E_SERIAL_ARGS,
            _junitxml(session, "changed-repeat-serial"),
            *session.posargs,
            env=_LEAK_ENV,
            success_codes=[0],
        )


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
def tests_changed_repeat_browser(session: nox.Session) -> None:
    """Repeat the browser tests in the dashboard files the diff adds or modifies.

    The changed-test repeat's browser lane: what ``dashboard`` runs, over the
    diff's files only. NOT parametrized by engine, unlike ``dashboard``: CI and
    nightly select that session with ``nox -k <engine>``, which must keep
    matching it alone. The engine comes in the posargs, as pytest takes it::

        nox -s tests_changed_repeat_browser -- --browser chromium

    Like ``dashboard``, it needs the built dashboard (``make web``) and the
    engine installed (``playwright install <engine>``; CI's image carries all
    three).
    """
    files = _changed_test_files(session, DASHBOARD_PATHS)
    if not files:
        session.skip("the diff adds or modifies no test file under the browser suites")
    if kept := _repeated_files(session, files, CHANGED_REPEAT_BROWSER_ARGS, env=None):
        session.run(
            "pytest",
            *kept,
            *CHANGED_REPEAT_BROWSER_ARGS,
            *DASHBOARD_ARTIFACT_ARGS,
            _junitxml(session, "changed-repeat"),
            *session.posargs,
            env=None,
            success_codes=[0],
        )


def _scratch(session: nox.Session, name: str) -> Path:
    """Return a fresh scratch directory *name* for *session*, outside the checkout.

    Every nox scratch directory comes from here, never ``session.create_tmp()``.
    ``create_tmp``'s directory lives under ``.nox/`` in the checkout and
    points the session's TMPDIR there, so a pytest or pytester run from it
    reads the checkout's pyproject.toml (its addopts and ``pythonpath``) and
    git work tree: about 110 of the first floor nightly's 203 failures, and
    the wheel smoke could see the checkout's code. Each session of each nox invocation has a
    private root (``mkdtemp``), so concurrent runs, of another worktree or the
    same one, never share or delete each other's files. The *name*
    subdirectory is emptied on each call, and the root goes when nox exits.
    """
    root = _SCRATCH_ROOTS.get(session.name)
    if root is None:
        root = Path(tempfile.mkdtemp(prefix=f"otto-nox-{session.name}-"))
        _SCRATCH_ROOTS[session.name] = root
        atexit.register(shutil.rmtree, root, ignore_errors=True)
    path = root / name
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir()
    return path


_SCRATCH_ROOTS: "dict[str, Path]" = {}
"""Each session's scratch root in this nox invocation (:func:`_scratch`)."""


def _built_wheel(session: nox.Session) -> Path:
    """Return the one built wheel, ``dist/*.whl``, resolved; any other count is an error.

    The one wheel selection, for every session that installs the build
    (:func:`_smoke_wheel`, :func:`packaging_offline`), so no two proofs can
    pick different files. ``make wheel-check`` builds it.
    """
    wheels = sorted(Path("dist").glob("*.whl"))
    if len(wheels) != 1:
        session.error(
            f"expected one wheel in dist/, found {len(wheels)}: build it with `make wheel-check`"
        )
    return wheels[0].resolve()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True, kw_only=True)
class OfflineCell:
    """One platform the offline install is proved on: how its host looks, what Step 1 fetches.

    A host is the cell whose *sys_platform*, *machine* (``platform.machine()``,
    as the dependency markers spell it) and C library match its own.
    *target* is the uv ``--python-platform`` target Step 1's ``uv pip compile``
    resolves for, and the one ``scripts/check_jsonnet_markers.py`` pins the
    binding of (``BOUND``).
    *platforms* are the ``pip download --platform`` tags docs/installation.md's
    Step 1 names for the platform, in order; pip takes any of them.
    """

    sys_platform: str
    machine: str
    musl: bool
    target: str
    platforms: "tuple[str, ...]"

    @property
    def environment(self) -> str:
        """The ``[tool.uv] environments`` entry an air-gapped project here locks for.

        docs/installation.md, "Creating the project inside the gap". musl and
        glibc share it: the markers do not name the C library.
        """
        return f"sys_platform == '{self.sys_platform}' and platform_machine == '{self.machine}'"


# The platforms the offline install is proved on, each by nightly's
# `packaging-offline` jobs (one runner per cell) and the docs' Step 1 platform
# tags (docs/installation.md, "Common platform tags"). A new platform is one
# row here, one runner there and one tag line in the docs. Windows is no row:
# otto does not run there (#1754), but people download the wheels on it, which
# STAGING_ONLY_HOSTS proves.
OFFLINE_CELLS: "tuple[OfflineCell, ...]" = (
    OfflineCell(
        sys_platform="linux",
        machine="x86_64",
        musl=False,
        target="x86_64-manylinux_2_28",
        platforms=("manylinux_2_28_x86_64", "manylinux2014_x86_64"),
    ),
    OfflineCell(
        sys_platform="linux",
        machine="aarch64",
        musl=False,
        target="aarch64-manylinux2014",
        platforms=("manylinux2014_aarch64",),
    ),
)


def _host_cell(session: nox.Session) -> OfflineCell:
    """Return the :data:`OFFLINE_CELLS` row this host is; a host none describes is an error."""
    musl = any(tag.platform.startswith("musllinux") for tag in sys_tags())
    machine = platform.machine()
    found = [
        cell
        for cell in OFFLINE_CELLS
        if cell.sys_platform == sys.platform and cell.machine == machine and cell.musl == musl
    ]
    if len(found) != 1:
        libc = "musl" if musl else "not musl"
        session.error(
            f"{len(found)} OFFLINE_CELLS rows describe this host ({sys.platform}, {machine}, "
            f"{libc}): otto proves an installed wheel only on the platforms it lists, once each"
        )
    return found[0]


# The one host-to-target decision: which cell a host stages for, and whether
# it also installs. A host that is an OFFLINE_CELLS row stages for itself and
# installs what it staged. A host in this table is no platform otto runs on,
# but people download the air-gap wheels on it (#1754), so it stages the
# named cell's target, resolves the air-gapped project for it, and installs
# and renders nothing. sys_platform -> that cell's `target`.
STAGING_ONLY_HOSTS: "dict[str, str]" = {"win32": "x86_64-manylinux_2_28"}


def _staging_plan(session: nox.Session) -> "tuple[OfflineCell, bool]":
    """Return the cell this host stages for and whether it installs, per STAGING_ONLY_HOSTS."""
    target = STAGING_ONLY_HOSTS.get(sys.platform)
    if target is None:
        return _host_cell(session), True
    (cell,) = [c for c in OFFLINE_CELLS if c.target == target]
    return cell, False


def pin_argv(cell: OfflineCell, python: str, source: str, pins: str) -> "list[str]":
    """Spell Step 1's ``uv pip compile`` (after ``uv pip compile``) for *cell* and *python*.

    docs/installation.md's recipe, and the one spelling of it:
    ``tests/unit/test_packaging_offline_cells.py`` reads the page's loop
    against this. It resolves *source* for the cell's target, so every marker
    is settled for the hosts in the gap, not for the machine that runs it.
    """
    return [
        source,
        "--python-platform",
        cell.target,
        "--python-version",
        python,
        "--upgrade",
        "--only-binary",
        ":all:",
        "--no-header",
        "--no-annotate",
        "-o",
        pins,
    ]


def download_argv(cell: OfflineCell, python: str, pins: str, wheels: str) -> "list[str]":
    """Spell Step 1's ``pip download`` (after ``pip download``) for *cell* and *python*."""
    return [
        "--no-deps",
        "-r",
        pins,
        "--dest",
        wheels,
        "--python-version",
        python,
        *(f"--platform={tag}" for tag in cell.platforms),
        "--only-binary",
        ":all:",
    ]


def _stage_wheels(
    session: nox.Session, cell: OfflineCell, wheel: Path, wheels: Path, scratch: Path
) -> None:
    """Run Step 1 for *cell* and this session's Python, with *wheel* as the one requirement.

    ``uv pip compile`` resolves the built wheel for the cell's target into a
    pins file; ``pip download`` fetches exactly those wheels. pip never looks
    on the index for the pathname, so *wheels* holds this build, and the copy
    pip placed there must have the built wheel's sha256.
    """
    python = str(session.python)
    source = scratch / "otto.in"
    source.write_text(f"{wheel}\n", encoding="utf-8")
    pins = scratch / f"pins-{python}.txt"
    session.run(
        "uv", "pip", "compile", *pin_argv(cell, python, str(source), str(pins)), external=True
    )
    session.install("pip")
    session.run(
        "python",
        "-m",
        "pip",
        "download",
        *download_argv(cell, python, str(pins), str(wheels)),
        env=_PIP_ENV,
    )
    staged = wheels / wheel.name
    digest = _sha256(wheel)
    if not staged.is_file() or _sha256(staged) != digest:
        found = _sha256(staged) if staged.is_file() else "no file"
        session.error(f"pip download staged {staged} as {found}, not the built wheel's {digest}")


WHEEL_SMOKE = Path(__file__).resolve().parent / "scripts" / "wheel_smoke.py"
"""The installed-otto smoke; anchored to this file, since sessions change directory."""


def _smoke_wheel(session: nox.Session, runtime: Path) -> None:
    """Install the built wheel with ``--no-deps`` over the *runtime* requirements, then smoke it.

    The one installed-otto smoke (scripts/wheel_smoke.py), for each runtime
    resolution a session hands it, including the identity check against the
    wheel and the installed ``otto.libsonnet`` render under ``gojsonnet``. It runs from a
    scratch directory, so neither ``src/`` nor the checkout's tests are importable.
    """
    wheel = _built_wheel(session)
    session.install("-r", str(runtime))
    session.install("--no-deps", str(wheel))
    session.chdir(_scratch(session, "smoke"))
    session.run("python", str(WHEEL_SMOKE), str(wheel))


@nox.session(python=[PRIMARY_PYTHON])
def wheel_smoke(session: nox.Session) -> None:
    """Smoke the built wheel in a venv of runtime dependencies only (scripts/wheel_smoke.py).

    Every other session installs the `dev` group into an editable otto, so a
    development dependency or an auto-loaded plugin can hide what an
    installed otto lacks (#593: pytest-cov's `--no-cov`). This one installs
    `dist/*.whl` with `--no-deps` over the locked runtime dependencies
    (`uv export --no-dev`) — what `pip install otto-sh` resolves, pinned.
    :func:`wheel_smoke_floors` is the same smoke over the declared floors.

    It needs a built wheel. Building one needs the web assets (the build
    backend refuses an asset-less wheel), so the Node step stays outside
    this Python-only session, as for `dashboard`: `make wheel-smoke` builds
    first, and so does CI's `wheel-smoke` job.
    """
    runtime = _scratch(session, "locked") / "runtime-requirements.txt"
    session.run_install(
        "uv",
        "export",
        "--frozen",
        "--no-dev",
        "--no-emit-project",
        "--no-hashes",
        f"--output-file={runtime}",
        external=True,
    )
    _smoke_wheel(session, runtime)


def _floor_requirements(session: nox.Session) -> Path:
    """Resolve otto's runtime with every direct dependency pinned to its declared floor.

    The one floor resolution, for :func:`wheel_smoke_floors` and
    :func:`tests_unit_floors`. Each direct dependency is constrained to
    ``name==floor`` (``scripts/check_docs_dependency_table.py --constraints``,
    the floors' one reader), and the rest resolve for this session's Python.
    A floor no resolution can install (another dependency needs more of it)
    fails here, naming both, and so does a floor its index has yanked (a
    release withdrawn as broken is no floor to promise). Returns the pinned
    requirements file.
    """
    tmp = _scratch(session, "floors")
    # Read by the interpreter running nox (the dev venv): this session's venv is
    # empty until the floors it is about to read are installed.
    constraints_argv = (sys.executable, "scripts/check_docs_dependency_table.py", "--constraints")
    # run_install, so the floors are also read under `--install-only`; it returns
    # None under `--no-install`/`-R`, where `run` reads them instead.
    floors = session.run_install(*constraints_argv, silent=True, external=True) or session.run(
        *constraints_argv, silent=True, external=True
    )
    if not isinstance(floors, str) or not floors.strip():
        session.error("scripts/check_docs_dependency_table.py --constraints printed no floors")
    constraints = tmp / "floor-constraints.txt"
    constraints.write_text(floors)
    runtime = tmp / "floor-requirements.txt"
    said = session.run_install(
        "uv",
        "pip",
        "compile",
        "pyproject.toml",
        f"--constraints={constraints}",
        f"--python-version={session.python}",
        "--no-header",
        f"--output-file={runtime}",
        silent=True,
        external=True,
    )
    # Keyed on uv's warning wording ("`name==version` is yanked (reason: ...)");
    # a reworded warning would silence this refusal, not fail it.
    yanked = [line for line in (said or "").splitlines() if "is yanked" in line]
    if yanked:
        session.error("a declared floor is a yanked release:\n" + "\n".join(yanked))
    return runtime


@nox.session(python=[PRIMARY_PYTHON])
def wheel_smoke_floors(session: nox.Session) -> None:
    """Smoke the built wheel with every direct dependency at its declared floor (#1181).

    A declared floor is a promise: a user whose resolver lands on it gets an
    otto that works. ``pydantic>=2.6`` was not one: otto crashed at import
    below 2.10.4, and nothing ran it there. This session installs the floor
    resolution (:func:`_floor_requirements`) on the oldest Python otto
    supports and runs the same smoke as :func:`wheel_smoke`, so a floor below
    what otto needs fails here, at release and on every push.
    :func:`tests_unit_floors` runs the unit suite there nightly.
    """
    _smoke_wheel(session, _floor_requirements(session))


# pip run by these sessions reads no pip configuration file, so a developer's
# index or find-links setting can neither feed nor starve the offline proof.
_PIP_ENV = {"PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1"}


@nox.session(python=PYTHON_VERSIONS)
def packaging_offline(session: nox.Session) -> None:
    """Prove the documented air-gapped install of the built wheel on this host and Python.

    docs/installation.md's Step 1, run as it is documented
    (:func:`_stage_wheels`), for the cell this host stages for
    (:func:`_staging_plan`): ``uv pip compile`` of the built wheel for the
    cell's target and this session's Python, then ``pip download`` of that list
    with the cell's ``--platform`` tags and ``--only-binary :all:`` into a
    wheel directory, whose copy of the built wheel must have its sha256.

    A host that is a cell then installs: a fresh venv of this Python installs
    the wheel by pathname with ``--no-index --find-links`` that directory,
    and, from a scratch directory outside the checkout,
    ``scripts/wheel_smoke.py --installed-only`` checks that the installed
    otto is the wheel, file for file, and that the installed
    ``otto.libsonnet`` renders under ``gojsonnet``.
    The fresh venv's ``site-packages`` size is printed. Then the page's
    project flow ("Creating the project inside the gap", :func:`_air_gap_project`)
    runs over the same directory, with no index and no network, and the
    project's ``.venv`` gets the same check.

    A host in :data:`STAGING_ONLY_HOSTS` (Windows) stages the Linux x86-64
    cell and resolves the page's project for that target with ``uv lock``,
    offline from the wheel directory; it installs and renders nothing.

    Nightly's `packaging-offline` jobs run it for every Python, one job for each
    platform. Like
    :func:`wheel_smoke`, it needs a built wheel (``make wheel-check``).
    """
    wheel = _built_wheel(session)
    cell, installs = _staging_plan(session)
    session.log(f"cell {cell.target}: {wheel.name} sha256 {_sha256(wheel)}")
    root = _scratch(session, "offline")
    wheels = root / "wheels"
    _stage_wheels(session, cell, wheel, wheels, root)
    if not installs:
        _lock_air_gap_project(session, cell, wheels, root / "project")
        return
    venv = root / "venv"
    session.run("python", "-m", "venv", str(venv))
    # The interpreter otto itself finds in a venv, on either layout; the
    # process running nox has otto (the dev venv, or the nightly job's tool env).
    from otto.env.backends import venv_python

    python = venv_python(venv)
    session.run(
        str(python),
        "-m",
        "pip",
        "install",
        "--no-index",
        "--find-links",
        str(wheels),
        str(wheel),
        env=_PIP_ENV,
        external=True,
    )
    purelib = session.run(
        str(python),
        "-c",
        "import sysconfig; print(sysconfig.get_paths()['purelib'])",
        silent=True,
        external=True,
    )
    if isinstance(purelib, str):
        site = Path(purelib.strip())
        size = sum(f.stat().st_size for f in site.rglob("*") if f.is_file())
        session.log(f"fresh venv site-packages: {size} bytes ({size / 2**20:.1f} MiB) in {site}")
    _smoke_installed(session, python, wheel, "installed")
    project = _air_gap_project(session, cell, wheels, python, root / "project")
    _smoke_installed(session, venv_python(project / ".venv"), wheel, "project")


def _smoke_installed(session: nox.Session, python: Path, wheel: Path, scratch: str) -> None:
    """Run ``scripts/wheel_smoke.py --installed-only`` under *python*, from a scratch directory.

    The installed-otto check for every venv :func:`packaging_offline` builds:
    otto is the wheel, file for file, and ``otto.libsonnet`` renders under
    ``gojsonnet``. The scratch directory keeps the checkout off ``sys.path``.
    """
    session.chdir(_scratch(session, scratch))
    session.run(
        str(python),
        str(WHEEL_SMOKE),
        str(wheel),
        "--installed-only",
        external=True,
    )


def _write_air_gap_project(
    session: nox.Session, cell: OfflineCell, project: Path, dependencies: str = ""
) -> dict[str, str]:
    """Write the air-gapped project's ``pyproject.toml`` docs/installation.md describes.

    The page's file for this cell: ``environments`` is the cell's entry, and
    ``requires-python`` names exactly the Python Step 1 staged (this
    session's), as the page requires of a bundle trimmed to fewer Pythons.
    An open-ended ``requires-python`` makes uv lock for Pythons the bundle
    has no wheels for, and fail (#1588). A scratch cache and ``UV_NO_CONFIG``
    keep a developer's cache or ``uv.toml`` out of the resolve. *dependencies*
    is the TOML list body (``"otto-sh"``) for a project that locks without
    ``uv add``. Returns the environment uv runs under.
    """
    project.mkdir()
    (project / "pyproject.toml").write_text(
        "[project]\n"
        'name = "my-project-tests"\n'
        'version = "0.1.0"\n'
        f'requires-python = "=={session.python}.*"\n'
        f"dependencies = [{dependencies}]\n"
        "\n"
        "[tool.uv]\n"
        "package = false\n"
        f'environments = ["{cell.environment}"]\n',
        encoding="utf-8",
    )
    return {
        # nox points uv at the session's venv; the page's project syncs its own.
        "UV_PROJECT_ENVIRONMENT": str(project / ".venv"),
        "UV_CACHE_DIR": str(project.parent / "uv-cache"),
        "UV_NO_CONFIG": "1",
        "UV_PYTHON_DOWNLOADS": "never",
    }


def _air_gap_project(
    session: nox.Session, cell: OfflineCell, wheels: Path, python: Path, project: Path
) -> Path:
    """Create the air-gapped project (:func:`_write_air_gap_project`) and ``uv add otto-sh`` to it.

    The page's index is the wheels directory itself, read through
    ``--no-index --find-links``, which offers uv the same files a Tier 2
    index serving that directory does; ``--offline`` keeps uv off the
    network. Returns *project*.
    """
    env = _write_air_gap_project(session, cell, project)
    _uv_offline(session, "add", project, wheels, python, env, "otto-sh")
    return project


def _uv_offline(
    session: nox.Session,
    verb: str,
    project: Path,
    wheels: Path,
    python: "Path | str",
    env: "dict[str, str]",
    *requirements: str,
) -> None:
    """Run ``uv <verb>`` on the air-gapped *project* from the *wheels* directory alone.

    The one spelling of the page's offline flags: no index and no network,
    the wheel directory read through ``--find-links``, under *python*.
    """
    session.run(
        "uv",
        verb,
        f"--directory={project}",
        "--offline",
        "--no-index",
        "--find-links",
        str(wheels),
        "--python",
        str(python),
        *requirements,
        env=env,
        external=True,
    )


def _lock_air_gap_project(
    session: nox.Session, cell: OfflineCell, wheels: Path, project: Path
) -> None:
    """Resolve the air-gapped project for *cell*'s platform with ``uv lock``, offline.

    The proof of a host that installs nothing (:data:`STAGING_ONLY_HOSTS`):
    the wheel directory it staged for another platform locks the page's
    project, so the bundle holds every wheel that platform needs.
    """
    env = _write_air_gap_project(session, cell, project, '"otto-sh"')
    _uv_offline(session, "lock", project, wheels, session.python, env)


@nox.session(python=[PRIMARY_PYTHON])
def tests_unit_floors(session: nox.Session) -> None:
    """Run the hostless unit suite with every runtime dependency at its declared floor (#1181).

    The floor smoke (:func:`wheel_smoke_floors`) proves otto imports and runs
    at the floors; most floor breaks are behaviour on a path the smoke never
    takes (an SNMP GET's cleanup, a TLS context urllib3 1.x rejects), and
    only the suite reaches them. Nightly, not per push: the suite is the
    slowest hostless leg.

    The runtime is the floor resolution; the ``dev`` group is the lock's,
    installed ``--no-deps`` less every package the floors pin (its docs
    tooling needs newer versions than otto's floors, and the tests do not
    need it to agree); otto is the editable checkout. The selection is
    ``tests_hostless_unit``'s uninstrumented pair, by name.
    """
    runtime = _floor_requirements(session)
    tmp = _scratch(session, "dev")
    locked_dev = tmp / "dev-requirements.txt"
    session.run_install(
        "uv",
        "export",
        "--frozen",
        "--only-group",
        "dev",
        "--no-emit-project",
        "--no-hashes",
        "--quiet",
        f"--output-file={locked_dev}",
        external=True,
    )
    # Under `-R`/`--no-install` the compile and the export do not run, so the
    # files they write are absent; the installs below would be no-ops anyway.
    if runtime.exists():
        _install_floor_suite(session, runtime, locked_dev, tmp / "dev-extra-requirements.txt")
    session.run(
        "pytest",
        *HOSTLESS_MIDDLE_TEST_ARGS,
        _junitxml(session, "nox-unit-floors"),
        *session.posargs,
        env=_LEAK_ENV,
    )
    session.run(
        "pytest",
        *HOSTLESS_MIDDLE_SERIAL_ARGS,
        _junitxml(session, "nox-unit-floors-serial"),
        *session.posargs,
        env=_LEAK_ENV,
    )


def _install_floor_suite(
    session: nox.Session, runtime: Path, locked_dev: Path, dev_extra: Path
) -> None:
    """Install tests_unit_floors's venv: the floors, the lock's dev group less them, otto."""
    pin = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==")

    def pinned(path: Path) -> "list[tuple[str, str]]":
        """Each ``name==version`` line of *path*, with its canonical name."""
        return [
            (canonicalize_name(m.group(1)), line)
            for line in path.read_text().splitlines()
            if (m := pin.match(line))
        ]

    floor_names = {name for name, _ in pinned(runtime)}
    dev_extra.write_text(
        "".join(f"{line}\n" for name, line in pinned(locked_dev) if name not in floor_names)
    )
    session.install("-r", str(runtime))
    session.install("--no-deps", "-r", str(dev_extra))
    session.install("--no-deps", "-e", ".")


@nox_uv.session(uv_groups=["dev", "lint"])
def lint(session: nox.Session) -> None:
    """Run ruff lint + format checks, then the architecture gates.

    The architecture legs mirror `make lint-arch`'s tach and ast-grep steps:
    tach validates the module dependency contracts in tach.toml (a ratchet
    baseline — see its header); ast-grep enforces the scope-sensitive pattern
    rules in .ast-grep/rules/ and `ast-grep test` checks those rules against
    the pinned snippets in .ast-grep/rule-tests/ (a rule that stops matching
    its own motivating example is a silent gate loss); the duplicate-code
    ratchet (scripts/check_duplicate_code.py) refuses a clone pair pylint's
    similarities checker reports that scripts/duplicate_code_baseline.txt
    does not list, and a listed pair that no longer reports; check-api-keywords
    (scripts/check_api_keywords.py) refuses a public positional parameter
    api/public.toml does not list; the shrinking-rules check
    (scripts/check_shrinking_rules.py) refuses a check of a host's, frame's or
    connection's kind (found by scripts/kind_checks.py) that
    scripts/shrinking_rules_baseline.txt does not count, and a counted place
    that has gone.
    The tach layer canary runs the installed tach on a throwaway project and
    fails if tach.toml's layer switch stops meaning what tach.toml assumes; the
    monitor boundary canary runs the monitor boundary test's fixtures through
    it and fails if the test no longer counts every import tach counts. Both
    need tach, so they ride here and in lint-arch, not in a pytest lane.
    `check-breaking` (scripts/check_breaking_marks.py) is a live goal of its
    own, not part of `make lint-arch`: it needs a resolved commit range, which
    this session has no opinion about; CI's lint-python job runs it as its
    own step, after this session, with the range computed from the
    workflow's push/pull_request event; the shrinking-rules list's
    comparison with the landing's base (`--against`) rides in that step for
    the same reason. Its parse-only pytest legs — the
    layer test, the import-string audit and the
    lazy-export import rules — are not repeated here either: they are
    ordinary unit tests, so the hostless sessions already run them.
    """
    session.run("ruff", "check", ".")
    session.run("ruff", "format", "--check", ".")
    session.run("tach", "check", "--exact")
    session.run("python", "scripts/tach_layer_canary.py")
    session.run("python", "scripts/monitor_boundary_tach_canary.py")
    session.run("ast-grep", "scan", "src/otto", "web/src", "tests", "scripts")
    session.run("ast-grep", "test", "--skip-snapshot-tests")
    session.run("python", "scripts/check_duplicate_code.py")
    session.run("python", "scripts/check_api_keywords.py", "--manifest", "api/public.toml")
    session.run("python", "scripts/check_shrinking_rules.py")


@nox.session(venv_backend="none")
def typecheck(session: nox.Session) -> None:
    """Run `make typecheck-python`.

    The Makefile target, so CI checks the registry typing fixtures as the local gate does.
    """
    session.run("make", "typecheck-python", external=True)


@nox_uv.session(python=PYTHON_VERSIONS, uv_no_install_project=True)
def api_dump_invariance(session: nox.Session) -> None:
    """Regenerate the API dump under this Python and compare it with the golden (dump spec §6).

    One leg per interpreter, each under its own PYTHONHASHSEED (the version's
    digits, so never the gate's fixed 0): the committed golden must be
    byte-identical to every one. Runtime dependencies only, and otto is not
    installed, as `check-breaking` regenerates a commit (dump spec §5.2): the
    dump child puts `src` first on its own path.
    """
    seed = str(session.python).replace(".", "")
    session.run(
        "python",
        "scripts/api_snapshot.py",
        "--manifest",
        "api/public.toml",
        "--check",
        "--hash-seed",
        seed,
    )


# Run by `tests_uv_floor` under the pinned interpreter: the package metadata, the
# floor the script printed and the binary `uv_bin()` locates must all agree.
UV_FLOOR_CHECK = """
import importlib.metadata
import sys

from packaging.version import Version

from otto.env.backends import uv_bin, uv_version

floor = Version(sys.argv[1])
package = Version(importlib.metadata.version("uv"))
binary = Version(uv_version(uv_bin()))
print(f"floor {floor}, uv package {package}, uv binary {binary}")
assert package == floor == binary, "the pinned uv is not the declared floor"
"""


@nox_uv.session(python=[PRIMARY_PYTHON], uv_groups=["dev"])
def tests_uv_floor(session: nox.Session) -> None:
    """Run otto's env tests against the oldest uv otto declares support for.

    ``uv`` is a runtime dependency, so the declared uv floor in pyproject.toml
    is an obligation: the Python package API, both missing-installation legs, the
    version probe and the argv otto builds must all hold at the minimum, not
    only at whatever the lock resolved. The floor is read from
    ``scripts/check_docs_dependency_table.py --floor uv``, its one owner, and
    pinned with ``--no-deps``. The check then proves the package and the binary
    ``uv_bin()`` finds both report it (``0.11`` equals ``0.11.0``).

    The tests run through ``pytest`` directly, never ``uv run pytest``: that
    would re-sync the project and undo the pin. ``-p no:tach`` stays in force
    from pyproject's addopts; ``--no-cov`` only drops instrumentation.
    """
    # run_install, so the floor is also read under `--install-only`; it returns
    # None under `--no-install`/`-R`, where `run` reads it instead.
    floor_argv = ("python", "scripts/check_docs_dependency_table.py", "--floor", "uv")
    floor = session.run_install(*floor_argv, silent=True) or session.run(*floor_argv, silent=True)
    if not isinstance(floor, str) or not floor.strip():
        session.error("scripts/check_docs_dependency_table.py --floor uv printed no floor")
    floor = floor.strip()
    session.install("--no-deps", f"uv=={floor}")
    session.run("python", "-c", UV_FLOOR_CHECK, floor)
    session.run(
        "pytest",
        "tests/unit/env",
        "tests/e2e/cli/test_env_e2e.py",
        "--no-cov",
        _junitxml(session, "nox-uv-floor"),
        *session.posargs,
    )


@nox_uv.session(uv_groups=["dev"])
def docs(session: nox.Session) -> None:
    """Build HTML docs (warnings as errors) and run Sphinx doctests."""
    # Fast RST structural pre-check (title/underline, etc.) before the slow build.
    session.run("doc8", "docs/")
    session.run("python", "scripts/lint_markdown_doctests.py", "docs/")
    session.run("python", "scripts/lint_docs_versions.py", "docs/")
    session.run("python", "scripts/lint_docs_citations.py")
    session.run("python", "scripts/check_docs_dependency_table.py")
    session.run("python", "scripts/check_docs_wheel_matrix.py")
    session.run("python", "scripts/refresh_docs_captures.py", "--check", "--labless")
    session.run("python", "scripts/check_docs_examples.py")
    # -E (fresh env) + -a (write all) so the build matches a clean checkout.
    # -a deletes no page, so the tree goes first: a page a moved .rst left
    # behind would reach the built-site check below.
    shutil.rmtree("docs/_build/html", ignore_errors=True)
    session.run("sphinx-build", "-E", "-a", "-W", "-b", "html", "docs/", "docs/_build/html")
    # The built site's stability marks and pre-1.0 notice, read from the HTML
    # and objects.inv rather than from the hooks that wrote them.
    session.run("python", "scripts/check_docs_api_marks.py", "docs/_build/html")
    # The built site's search, from every directory depth, in headless Chromium.
    session.run("python", "scripts/check_docs_search.py", "docs/_build/html")
    # Each agent-skill fragment shown on the page that includes it.
    session.run("python", "scripts/check_docs_fragments.py", "docs/_build/html")
    session.run("sphinx-build", "-E", "-b", "doctest", "docs/", "docs/_build/doctest")
    # `-p no:tach` re-stated: the override drops pyproject's addopts whole, and
    # only an addopts/CLI `-p` protects plugin load (issue #193). Pinned by
    # tests/unit/test_lane_invariants.py.
    #
    # Hermetic and without live logging, for the reasons at the Makefile's
    # `doctest-src` twin: a `None` value makes nox unset the variable.
    session.run(
        "pytest",
        "-p",
        "no:cacheprovider",
        "-o",
        "addopts=--doctest-modules -p no:tach",
        "-o",
        "log_cli=false",
        "src/otto",
        env={name: None for name in os.environ if name.startswith("OTTO_") or name == "OTTOPATH"},
    )


@nox_uv.session(uv_groups=["dev"])
def docs_captures(session: nox.Session) -> None:
    """Refresh or --check the Getting Started command captures (args pass through).

    ``nox -s docs_captures -- --check --labless`` is what the docs gate runs;
    without ``--labless`` the bed must be reachable and its lease held (`make bed-lease`):
    the session starts the module guests the captures reach, as ``make docs-captures`` does.
    ``--list`` and ``--labless`` reach no bed and start nothing; a labless ``--only ID`` needs
    ``--labless`` beside it, or the session starts the guests (and wants the lease).
    """
    if not {"--labless", "--list"} & set(session.posargs):
        _start_module_guests(session)
    session.run("python", "scripts/refresh_docs_captures.py", *session.posargs)
