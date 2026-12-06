"""Unit tests for the per-worker coverage schema pre-init (race fix).

These pin the fix for coverage's ``no such table: context`` schema-init race,
which repeatedly broke ``make release`` on the newest-Python ``tests_all`` leg
(see :mod:`tests._fixtures._coverage_preinit` and the release-failure history).

No VM and no tracer: each test drives a real :class:`coverage.Coverage` over a
throwaway ``tmp_path`` data file. Coverage is deliberately never ``start()``-ed
so these tests can't nest a second tracer inside the suite's own coverage run —
the pre-init path exercises only the data-file/SQLite machinery, which needs no
collector. The one test that needs a measuring process runs it as a child
pytest, so its tracer never nests in this one.
"""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import coverage
import pytest

from tests._fixtures._coverage_preinit import (
    PREINIT_OUTCOME,
    PreinitOutcome,
    active_pytest_cov,
    force_coverage_schema_init,
    preinit_failure_message,
)
from tests._fixtures.paths import CHECKOUT_ROOT


def _fresh_cov(tmp_path: Path) -> coverage.Coverage:
    """A brand-new, never-started Coverage over a unique tmp data file."""
    return coverage.Coverage(data_file=str(tmp_path / ".coverage"))


def _context_table_usable(db_path: Path) -> bool:
    """True if ``db_path`` is a coverage DB whose ``context`` table exists."""
    # timeout > 0 so the read waits out any brief write lock when the DB is the
    # live worker file coverage is still writing to (the end-to-end test below).
    con = sqlite3.connect(db_path, timeout=5)
    try:
        con.execute("SELECT * FROM context").fetchall()
    except sqlite3.OperationalError:
        return False
    finally:
        con.close()
    return True


def test_data_file_absent_before_preinit(tmp_path: Path) -> None:
    """Baseline: a freshly-started coverage has not created its DB yet.

    This is exactly the window the race exploits — the schema (and its
    ``context`` table) does not exist until the first context write, and that
    lazy first write is what two threads can race.
    """
    cov = _fresh_cov(tmp_path)
    data = cov.get_data()
    assert not Path(data.data_filename()).exists()


def test_preinit_creates_context_table(tmp_path: Path) -> None:
    """After the pre-init, the data file exists with a usable ``context`` table."""
    cov = _fresh_cov(tmp_path)

    assert force_coverage_schema_init(cov) is None

    db_path = Path(cov.get_data().data_filename())
    assert db_path.exists()
    assert _context_table_usable(db_path)


def test_preinit_marks_data_used_so_first_write_wont_erase(tmp_path: Path) -> None:
    """Pre-init must mark the data "used" so the first write can't erase it.

    Coverage's ``_start_using`` runs a lazy ``erase()`` (drop + recreate the
    file) the first time it sees ``_have_used`` still False. If pre-init created
    the schema but left ``_have_used`` False, the first real write would erase
    and recreate the DB — re-opening exactly the init window this fix closes.
    Pre-init therefore has to flip ``_have_used`` itself; assert it did, then
    confirm a real write leaves the schema intact.
    """
    cov = _fresh_cov(tmp_path)
    force_coverage_schema_init(cov)

    data = cov.get_data()
    assert data._have_used is True

    data.set_context("t")
    data.add_lines({"otto/x.py": [1, 2, 3]})
    assert _context_table_usable(Path(data.data_filename()))


def test_active_pytest_cov_none_without_plugin() -> None:
    """With no ``_cov`` plugin registered, the accessor returns None (skip)."""

    class _Manager:
        def hasplugin(self, name: str) -> bool:
            return False

    class _Config:
        pluginmanager = _Manager()

    assert active_pytest_cov(_Config()) is None


def _fake_config(controller: object) -> object:
    """A config whose ``_cov`` plugin exposes ``controller`` as cov_controller."""

    class _Plugin:
        cov_controller = controller

    class _Manager:
        def hasplugin(self, name: str) -> bool:
            return name == "_cov"

        def getplugin(self, name: str) -> object:
            return _Plugin()

    class _Config:
        pluginmanager = _Manager()

    return _Config()


def test_active_pytest_cov_returns_the_controller_s_cov() -> None:
    """A controller yields its ``Coverage`` object.

    Pins the attribute walk (``cov_controller.cov``); a bad edit to it would
    silently disarm the pre-init, and this fails if the walk breaks.
    """
    sentinel = object()

    class _Controller:
        cov = sentinel

    assert active_pytest_cov(_fake_config(_Controller())) is sentinel


def test_active_pytest_cov_ignores_the_started_flag() -> None:
    """A controller that never set ``started`` still yields its ``Coverage`` (#1702).

    That is the ``-n0`` process of a serial ``--cov`` leg: the addopts'
    ``--dist loadgroup`` gives it pytest-cov's distributed-controller engine,
    which starts coverage without setting the flag, and it runs every test.
    """
    sentinel = object()

    class _Controller:
        started = False
        cov = sentinel

    assert active_pytest_cov(_fake_config(_Controller())) is sentinel


def test_active_pytest_cov_none_without_a_controller() -> None:
    """``--no-cov`` leaves the plugin registered with no controller: skip."""
    assert active_pytest_cov(_fake_config(None)) is None


def test_worker_data_file_preinited_under_real_coverage(request: pytest.FixtureRequest) -> None:
    """End-to-end: the root-conftest hook pre-inited THIS process's coverage DB.

    Skips when coverage is not measuring in this process (bare ``pytest`` /
    ``--no-cov``). Under the ``make release`` / ``make nox`` ``--cov`` run it
    proves ``pytest_collection_finish`` fired on this worker and left the schema
    — ``context`` table included — in place before any test ran. This is the
    piece the isolated helper tests above can't cover: the live hook wiring on a
    real xdist worker, which is exactly what kept breaking releases.
    """
    cov = active_pytest_cov(request.config)
    if cov is None:
        pytest.skip("coverage not active in this process")
    # Prove the hook itself ran and armed — not merely that a schema exists
    # (coverage would lazily build one by the first test regardless). A missing
    # outcome means the collection-finish hook was removed; a recorded error
    # means the force-init raised: each is the silent disarm this guards
    # against (and the one the loud session fixture would have failed on).
    outcome = request.config.stash.get(PREINIT_OUTCOME, None)
    assert outcome is not None, "pytest_collection_finish never stashed a PreinitOutcome"
    assert outcome.armed is True
    assert outcome.error is None, f"pre-init failed on this worker:\n{outcome.error}"
    db_path = Path(cov.get_data().data_filename())
    assert db_path.exists()
    assert _context_table_usable(db_path)


_PREINIT_PROBE = (
    f"{Path(__file__).resolve().relative_to(CHECKOUT_ROOT).as_posix()}"
    f"::{test_worker_data_file_preinited_under_real_coverage.__name__}"
)


def test_the_pre_init_arms_in_a_serial_cov_process(tmp_path: Path) -> None:
    """Under ``-n0 --cov`` the end-to-end test above runs and passes, not skips (#1702).

    The serial ``--cov`` legs run with ``-n0`` beside the addopts'
    ``--dist loadgroup``, which gives that one process pytest-cov's
    distributed-controller engine. A child pytest reproduces exactly that, with
    its data file under ``tmp_path`` so no fragment joins this run's own.
    """
    rc = tmp_path / "coveragerc"
    rc.write_text(
        f"[run]\nsource = otto\nbranch = true\nparallel = true\n"
        f"data_file = {tmp_path / '.coverage'}\n"
    )
    # This run's own xdist and coverage settings stay out of the child (a
    # COVERAGE_FILE would point its start-time erase at this run's data); the
    # per-process temp root the root conftest set stays in.
    env = {
        key: value
        for key, value in os.environ.items()
        if not (key.startswith("PYTEST_") and key != "PYTEST_DEBUG_TEMPROOT")
        and not key.startswith("COVERAGE_")
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            # The serial legs' options, spelled out: the addopts' report would
            # analyse every otto file, and their own "--cov-report=" does not
            # cancel it. "--dist loadgroup" is what picks the engine.
            "-o",
            "addopts=",
            "-p",
            "no:tach",
            "--cov=otto",
            "--dist",
            "loadgroup",
            "-n0",
            f"--cov-config={rc}",
            "--cov-report=",
            "--cov-fail-under=0",
            "-p",
            "no:cacheprovider",
            "-q",
            "-rs",
            _PREINIT_PROBE,
        ],
        cwd=CHECKOUT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "1 passed" in output, output


def test_force_reports_failure_detail_instead_of_raising() -> None:
    """A raising cov object yields the recorded traceback, never propagates.

    The collection hook must not raise (an exception from a post-sessionstart
    hook under xdist is a controller INTERNALERROR blaming an innocent item),
    but the failure is not allowed to degrade to a silent ``False`` either —
    the detail comes back for the loud session fixture to act on.
    """

    class _Broken:
        def get_data(self):
            raise RuntimeError("coverage internals moved")

    detail = force_coverage_schema_init(_Broken())
    assert detail is not None
    assert "RuntimeError" in detail
    assert "coverage internals moved" in detail


# ---------------------------------------------------------------------------
# Acting on the outcome (Wave 14): the decision helper's truth table, the
# collection hook's composition, and the loud fixture's reach.
# ---------------------------------------------------------------------------


def test_failure_message_fires_when_hook_never_ran() -> None:
    """A missing stash entry is the silent-disarm shape — it must fail."""
    message = preinit_failure_message(None)
    assert message is not None
    assert "never ran" in message


def test_failure_message_quiet_when_not_armed() -> None:
    """Bare ``pytest`` / ``--no-cov``: no context writes, no race, no failure."""
    assert preinit_failure_message(PreinitOutcome(armed=False)) is None


def test_failure_message_quiet_on_success() -> None:
    assert preinit_failure_message(PreinitOutcome(armed=True, error=None)) is None


def test_failure_message_carries_the_recorded_traceback() -> None:
    message = preinit_failure_message(
        PreinitOutcome(armed=True, error="Traceback ...\nRuntimeError: moved")
    )
    assert message is not None
    assert "no such table: context" in message
    assert "RuntimeError: moved" in message


class _StubSession:
    def __init__(self, config: object) -> None:
        self.config = config


def test_collection_hook_stashes_unarmed_without_cov() -> None:
    """The live hook composes ``PreinitOutcome(armed=False)`` when cov is absent."""
    from tests.conftest import pytest_collection_finish

    class _Manager:
        def hasplugin(self, name: str) -> bool:
            return False

    class _Config:
        pluginmanager = _Manager()
        stash = pytest.Stash()

    config = _Config()
    pytest_collection_finish(_StubSession(config))
    assert config.stash[PREINIT_OUTCOME] == PreinitOutcome(armed=False)


def test_collection_hook_stashes_armed_failure_with_detail() -> None:
    """A raising force-init lands in the stash as armed + traceback — the
    exact record the loud session fixture acts on."""
    from tests.conftest import pytest_collection_finish

    class _RaisingCov:
        def get_data(self):
            raise RuntimeError("stash-detail pin")

    class _Controller:
        cov = _RaisingCov()

    config = _fake_config(_Controller())
    config.stash = pytest.Stash()
    pytest_collection_finish(_StubSession(config))
    outcome = config.stash[PREINIT_OUTCOME]
    assert outcome.armed is True
    assert outcome.error is not None
    assert "stash-detail pin" in outcome.error


def test_loud_fixture_reaches_this_tree(request: pytest.FixtureRequest) -> None:
    """The loud session fixture is autouse from the ROOT conftest.

    ``tests/e2e/cli/test_registry_isolation_e2e.py`` pins its reach into the
    e2e tree via ``GLOBAL_GUARDS``; this is the same pin for the unit tree.
    """
    assert "_coverage_preinit_failure_is_loud" in request.fixturenames
