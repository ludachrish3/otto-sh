"""The test suite must be hermetic against ambient otto configuration.

A developer shell with ``OTTOPATH`` exported (say, pointing at another
checkout's ``tests/project1``) leaks into every test that exercises a CLI path
whose callback calls ``bootstrap()`` without monkeypatching the env: the
ambient project's init modules load into the process-wide registries under
foreign file paths, where they once collided with the real ``tests/project1``
imports in ``test_project.py``'s bootstrap test (``already registered``
failures, worker-order dependent under xdist). ``tests/conftest.py``
therefore strips all ``OTTO_*`` variables (minus explicit harness toggles) at
import time; these tests pin that guard.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from otto.config.completion_cache import HOST_SUMMARY_DEADLINE_ENV_VAR
from otto.config.env import is_otto_env_var
from tests._ambient_env import AMBIENT_OPT_INS as AMBIENT_OPT_IN_NOTES
from tests._ambient_env import ambient, ambient_opt_ins
from tests._fixtures.completion_deadline import GENEROUS_DEADLINE
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

# Imported, never re-declared: a hand-copied second copy of the allowlist is
# what let issue #192 through — the copy here can agree with itself while the
# real strip in tests/conftest.py is missing an entry.
AMBIENT_OPT_INS = ambient_opt_ins()

# A distinct value per variable, so a probe assertion can't pass on a
# coincidental collision with some reader's default.
_PROBE_VALUES = {name: f"probe-{i}" for i, name in enumerate(sorted(AMBIENT_OPT_INS))}

# Deliberately NOT OTTO_-prefixed: the guard under test would strip it.
PROBE_FLAG = "_TEST_OTTO_HERMETICITY_PROBE"

# An ambient OTTO_HOME is product configuration like the others and must be
# stripped — but unlike the others it is then REPLACED: the root conftest's
# `_hermetic_otto_home` fixture gives every test a private home under
# basetemp (tests/unit/test_otto_home_hermeticity.py). So the probe asserts
# the ambient VALUE is gone and the hermetic one is in its place, rather
# than that the variable is absent. The completion deadline is replaced the
# same way (`_generous_completion_deadline`).
_AMBIENT_HOME = "/somewhere/else/otto-home"


@pytest.mark.skipif(PROBE_FLAG not in os.environ, reason="probe for the subprocess pin below")
def test_probe_ambient_otto_env_is_stripped(tmp_path_factory: pytest.TempPathFactory):
    """Runs only as the single test of the pin's inner session, where the
    process env is known exactly. In a full run this assertion would be
    order-fragile: any earlier in-worker test that exports an ``OTTO_*``
    variable without cleanup would fail it spuriously — the guard strips
    the *ambient* env once at conftest import, not between tests."""
    leaked = [
        k
        for k in os.environ
        if is_otto_env_var(k)
        and k not in AMBIENT_OPT_INS
        and k not in ("OTTO_HOME", HOST_SUMMARY_DEADLINE_ENV_VAR)
    ]
    assert leaked == [], (
        f"ambient otto configuration leaked into the test process: {leaked} "
        "(tests/conftest.py should have stripped these at import time)"
    )
    home = os.environ.get("OTTO_HOME")
    assert home, "OTTO_HOME is unset: the hermetic fixture did not run"
    assert home != _AMBIENT_HOME, f"OTTO_HOME={home!r}: the ambient value survived the strip"
    assert tmp_path_factory.getbasetemp().resolve() in Path(home).resolve().parents, (
        f"OTTO_HOME={home} is not the per-worker home under basetemp"
    )
    deadline = os.environ.get(HOST_SUMMARY_DEADLINE_ENV_VAR)
    assert deadline == GENEROUS_DEADLINE, (
        f"{HOST_SUMMARY_DEADLINE_ENV_VAR}={deadline!r} is not the suite's own: the ambient "
        "value survived, or _generous_completion_deadline did not run"
    )
    # Positive pin (the subprocess below sets every one of them): EVERY
    # declared harness opt-in must SURVIVE the strip. Each of these is read
    # from the ambient environment by harness code, and each fails SILENTLY
    # when stripped — the reader just sees its default and the run continues
    # green against the wrong venue/seed/depth. That is how issue #192
    # happened: OTTO_CHAOS_DOCKER was undeclared, so nightly's `loopback` job
    # silently targeted the bed host test3 instead.
    stripped = sorted(k for k in AMBIENT_OPT_INS if os.environ.get(k) != _PROBE_VALUES[k])
    assert stripped == [], (
        f"declared ambient opt-ins were stripped from the env: {stripped} — "
        "each reader would silently fall back to its default (see "
        "tests/_ambient_env.py for what each one drives)"
    )


def test_ambient_otto_env_cannot_leak_into_a_pytest_run():
    """End-to-end pin: a pytest run started from a polluted shell is hermetic."""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            f"{Path(__file__)}::test_probe_ambient_otto_env_is_stripped",
            "-n0",
            "-q",
            "--no-cov",
            "-p",
            "no:cacheprovider",
        ],
        env={
            **os.environ,
            PROBE_FLAG: "1",
            # Product configuration: must be stripped.
            "OTTOPATH": "/somewhere/else/tests/project1",
            "OTTO_XDIR": "/somewhere/else/xdir",
            # Stripped AND replaced by the per-worker hermetic home.
            "OTTO_HOME": _AMBIENT_HOME,
            # Stripped AND replaced by the suite's own deadline.
            HOST_SUMMARY_DEADLINE_ENV_VAR: "0.001",
            # Every declared harness opt-in: must survive.
            **_PROBE_VALUES,
        },
        cwd=str(CHECKOUT_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, (
        f"inner pytest saw ambient OTTO_* env (rc={result.returncode}):\n"
        f"{result.stdout}\n{result.stderr}"
    )
    # Guard against silently passing on a deselected/skipped probe.
    assert "1 passed" in result.stdout, f"probe did not run:\n{result.stdout}"


# WHOLE TREE ROOTS, not one file each: a conftest CHAIN is per-file (a
# single file's target imports only its own ancestors), while a TREE is a
# set of chains — the review's spy plugin showed a one-file target loading
# 3 of the suite's 14 conftests, leaving 11 deep conftests (unit/cli,
# e2e/chaos, integration/host, ...) outside every leg. Collecting the tree
# root imports every module and therefore every conftest in the tree
# (measured: unit 2.5s, integration 0.5s, e2e 0.8s — cheap enough).
# tests/integration's chain re-injected OTTOPATH for a year while the
# (unit-only) pin above certified "hermetic".
_TREE_COLLECT_TARGETS = {
    "unit": "tests/unit",
    "integration": "tests/integration",
    "e2e": "tests/e2e",
}


@pytest.mark.parametrize("tree", sorted(_TREE_COLLECT_TARGETS))
def test_conftest_chain_writes_no_ambient_env_at_collection(tree):
    """Import-time env writes are visible at collection; runtime writes are not.

    ``--collect-only`` imports every conftest in the tree but runs no
    session fixture — so integration's sanctioned runtime ``OTTOPATH``
    fixture stays invisible, while the banned import-time spelling (the
    pre-Wave-4 module-scope ``OTTOPATH`` write) trips the probe. The
    polluted vars in the env prove the root strip still runs first on every
    chain.
    """
    target = CHECKOUT_ROOT / _TREE_COLLECT_TARGETS[tree]
    assert target.exists(), f"collect target for {tree!r} moved — update _TREE_COLLECT_TARGETS"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            "-p",
            "tests._collect_env_probe",
            "-n0",
            str(target),
        ],
        env={
            **os.environ,
            "OTTOPATH": "/polluted/tests/project1",
            "OTTO_XDIR": "/polluted/xdir",
        },
        cwd=str(CHECKOUT_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert "collect-env-probe: checked" in result.stdout, (
        f"the collection probe never ran — vacuous pass:\n{result.stdout}\n{result.stderr}"
    )
    assert result.returncode != 7, (  # 7 = the probe's leak code, clear of pytest's own
        f"{tree} conftest chain leaked ambient otto env at collection:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    assert result.returncode == 0, (
        f"inner collect-only run broke (rc={result.returncode} — not a leak; "
        f"collection/internal/usage/no-tests):\n{result.stdout}\n{result.stderr}"
    )


def test_integration_ottopath_fixture_sets_scoped_and_restores(monkeypatch):
    """The sanctioned runtime replacement for the banned import-time write:
    set at fixture setup, gone (or restored) at teardown — the property that
    makes a fixture write hermetic where a module-scope write is not, and what
    lets the integration tree bracket the env per TEST rather than per session.
    Drives the impl generator directly (the ``_impl`` pattern)."""
    from tests.integration.conftest import _default_ottopath_env_impl

    monkeypatch.delenv("OTTOPATH", raising=False)
    gen = _default_ottopath_env_impl()
    next(gen)
    assert os.environ.get("OTTOPATH", "").endswith("project1"), "default not applied"
    with pytest.raises(StopIteration):
        next(gen)
    assert "OTTOPATH" not in os.environ, "teardown must remove what setup added"

    # A pre-set value (another harness layer) stays authoritative and survives.
    monkeypatch.setenv("OTTOPATH", "/pre-set/by/harness")
    gen = _default_ottopath_env_impl()
    next(gen)
    assert os.environ["OTTOPATH"] == "/pre-set/by/harness"
    with pytest.raises(StopIteration):
        next(gen)
    assert os.environ["OTTOPATH"] == "/pre-set/by/harness"


def test_reading_an_undeclared_opt_in_raises():
    """``ambient()`` must refuse a name the strip does not spare.

    This is the only loud moment available for the whole bug class. An
    undeclared opt-in is gone from ``os.environ`` before its reader runs, so
    every downstream symptom is a silent fallback to a default — a chaos run
    against the wrong venue, a "reproduce with this seed" that reseeds, a
    soak at the wrong depth. None of those fail anything. Raising here turns
    "forgot to declare it" into an immediate error at the first read.
    """
    with pytest.raises(KeyError, match="not a declared ambient harness opt-in"):
        ambient("OTTO_NOT_DECLARED")


def test_every_declared_opt_in_documents_what_it_drives():
    """A bare name in the registry is not enough to keep it honest.

    The note is what tells the next person touching the strip which lane
    breaks if they drop the entry — and what tells a reviewer whether a new
    entry is a genuine harness knob or otto product configuration that has
    no business surviving.
    """
    thin = sorted(name for name, note in AMBIENT_OPT_IN_NOTES.items() if len(note) < 40)
    assert thin == [], f"declared opt-ins with no usable note: {thin}"


def test_bootstrap_state_cannot_leak_between_tests():
    """Pin: a test that poisons ``otto.bootstrap``'s caches can't fail the next one.

    ``bootstrap()`` memoizes into module globals and folds the append-only
    ``_discovery_errors`` into every later result, so a test that drives the CLI
    with ``OTTOPATH`` pointed at a scratch project leaves a framed discovery
    error behind after ``monkeypatch`` restores the variable. Every later test
    on that worker then hits ``fail_loud_on_bootstrap_errors()`` and exits 1
    before Click reports the missing ``--lab`` — the "must exit 2" tests below
    fail with a bare ``SystemExit(1)``. ``tests/conftest.py``'s
    ``_restore_composition_state`` swaps the poisoned caches back out after each
    test (snapshot-restore); this runs the exact historical pair, in order, in
    one process to prove the isolation half still holds.

    Ordered pair, so ``-p no:randomly``: the leak is order-dependent by nature.
    """
    poisoner = (
        "tests/unit/cli/test_init_prompts.py::test_epilogue_skips_project_roots_when_already_set"
    )
    victim = (
        "tests/unit/cli/test_main.py::TestArgumentValidation"
        "::test_lab_needing_path_without_lab_reports_missing_option"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            poisoner,
            victim,
            "-n0",
            "-q",
            "--no-cov",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
        ],
        cwd=str(CHECKOUT_ROOT),
        # The ordered pair above is the whole experiment, so the child must be
        # driven by these argv and nothing else. An ambient PYTEST_ADDOPTS is
        # inherited otherwise, and it does not merely add noise: this run
        # disables pytest-randomly, which UNREGISTERS --randomly-seed, so an
        # outer `PYTEST_ADDOPTS=--randomly-seed=N` makes the child exit 4 on
        # "unrecognized arguments" and the assertion below reports it as a
        # bootstrap leak. Observed exactly that while sweeping seeds by hand,
        # which is how the nightly seed sweep would drive it too.
        env={**os.environ, "PYTEST_ADDOPTS": ""},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, (
        f"bootstrap state leaked between tests (rc={result.returncode}):\n"
        f"{result.stdout}\n{result.stderr}"
    )
    # A rename of either test would otherwise make this pass vacuously.
    assert "2 passed" in result.stdout, f"the ordered pair did not run:\n{result.stdout}"


def test_the_readiness_lever_reaches_the_otto_children(monkeypatch):
    """A slow machine's OTTO_INIT_TIMEOUT must reach the otto an e2e test runs (#732).

    Those children get an environment built from scratch, so a variable the
    builder does not name never arrives; the lab failures this lever exists
    for were mostly in such children.
    """
    from tests.e2e._otto_subprocess import otto_subprocess_env

    monkeypatch.delenv("OTTO_INIT_TIMEOUT", raising=False)
    assert "OTTO_INIT_TIMEOUT" not in otto_subprocess_env()
    monkeypatch.setenv("OTTO_INIT_TIMEOUT", "30")
    assert otto_subprocess_env()["OTTO_INIT_TIMEOUT"] == "30"
    assert otto_subprocess_env(extra_env={"OTTO_INIT_TIMEOUT": "5"})["OTTO_INIT_TIMEOUT"] == "5"
