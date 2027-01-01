"""
Unit-tree conftest.

The parametrized host fixtures (``host1`` / ``host2`` / ``host3`` /
``hop_host`` / ``transfer_host``) and the ``host_data`` / ``make_host``
helpers used to live here. They moved to ``tests/conftest.py`` so the
``tests/integration/host/`` tree can use them too without import gymnastics.
The unit tests inherit them transparently through the conftest hierarchy —
no changes needed at the call sites.

The OttoContext ContextVar reset (``_reset_otto_context``) likewise lives in
the root ``tests/conftest.py`` now, so it applies to the integration tree as
well. That matters under ``make coverage``, which runs unit and integration
tests in one process: a module-scoped context an integration fixture installs
(e.g. the integration host lab) must not leak across an xdist worker into a
unit test that asserts a pristine ``try_get_context() is None``.

``_isolate_registries`` (the guard against global-registry state leaking between
tests) and ``_clirunner_live_log_capture_guard`` (the issue-#110 CliRunner
shield) used to live here too. Both moved to the root ``tests/conftest.py`` for
the same reason: the state they guard is process-global, so a guard confined to
one tree leaves every other tree exposed — the defect behind issues #132 and
#133. Anything guarding process-global state belongs at the root; only genuinely
tree-local setup belongs here.

``_no_ambient_webassets`` below is the mirror-image case: the *fixture itself*
(``neutralized_webassets``) is a root-conftest process-global guard per #132,
but its ACTIVATION — making it autouse — is deliberately scoped to this tree
only. The unit lane must default to blind (issue #175: a real ``make web``
build on a dev box must never make a unit test pass by accident), but
``tests/e2e`` must default to seeing the real bundle (the Playwright dashboard
lane serves and screenshots it) and ``tests/integration`` has no opinion
either way. Autouse-ing the same fixture at the root would flip the e2e
default too, so the fixture lives at the root (shareable, #132-compliant) and
only its autouse wiring is tree-local, matching this file's established
root-fixture-vs-local-activation split.
"""

import itertools
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from otto.context import OttoContext
from otto.labs.loader import Lab
from tests._fixtures.bed_locks import BED_LOCK_ROOT_ENV
from tests._fixtures.expected_entries import own_entries  # noqa: F401 — fixture, for the conformance tests
from tests._fixtures.shard import shard_by_file
from tests._fixtures.user_lab import user_file  # noqa: F401 — fixture, for the user lab source tests

UNIT_REPEAT_SHARD_OPTION = "--unit-repeat-shard"
"""The option selecting one shard of the test-isolation guard: ``i/n``.

Nightly's ``unit-repeat`` runs the ``tests_unit_repeat`` session as ``n``
parallel jobs (``nox -s tests_unit_repeat -- --unit-repeat-shard=i/n``), each
over every ``n``-th file of ``tests/unit``, so each fits its job's bound.
Without it (``make nox-unit-repeat`` by hand), the run keeps every file.

An option and not an environment variable, so it reaches xdist workers but
no child pytest a test starts: a child that collects under ``tests/unit``
(``tests/unit/test_conftest_doctest_collection.py``) would otherwise shard its
own collection and miss the files it asked for."""

_UNIT_TREE = Path(__file__).parent


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register :data:`UNIT_REPEAT_SHARD_OPTION` (initial conftest of ``pytest tests/unit``)."""
    parser.addoption(
        UNIT_REPEAT_SHARD_OPTION,
        default=None,
        metavar="I/N",
        help="Keep only every N-th file of tests/unit, from the I-th (nightly's unit-repeat).",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: "list[pytest.Item]") -> None:
    """Keep only the ``tests/unit`` files of shard :data:`UNIT_REPEAT_SHARD_OPTION`, when given.

    Whole files, so a file's tests still run twice in one process, in their
    order, and a leak from one test into a later one in the same file, or
    into a later file of the same shard, still shows. What a shard cannot see
    is a leak into a file another shard runs. An item outside ``tests/unit``
    is never dropped.
    """
    spec = config.getoption(UNIT_REPEAT_SHARD_OPTION)
    if not spec:
        return
    unit = [item for item in items if item.path.is_relative_to(_UNIT_TREE)]
    try:
        _, dropped = shard_by_file(unit, spec, UNIT_REPEAT_SHARD_OPTION)
    except ValueError as refused:
        raise pytest.UsageError(str(refused)) from None
    gone = set(dropped)
    config.hook.pytest_deselected(items=dropped)
    items[:] = [item for item in items if item not in gone]


@pytest.fixture(autouse=True)
def _no_ambient_webassets(neutralized_webassets: object) -> None:
    """Every tests/unit test starts blind to real build artifacts (#175).

    Activates the root ``neutralized_webassets`` fixture for every test
    collected under ``tests/unit`` so a missing monkeypatch fails identically
    on a bare-checkout CI runner and on a dev box that happens to have run
    ``make web`` — see ``neutralized_webassets``'s docstring in the root
    conftest for the full mechanism and the #132 rationale for keeping the
    fixture itself there.

    Ordering with package-level hermetic-dist fixtures (e.g.
    ``tests/unit/monitor/conftest.py``'s autouse ``_hermetic_static_dir``,
    which stands in a throwaway React dist so most of that package's tests
    can boot a ``MonitorServer`` without needing a real build): pytest sets up
    autouse fixtures shallowest-conftest-first, so THIS fixture (declared in
    the shallower ``tests/unit/conftest.py``) runs and neutralizes first, and
    the deeper package's autouse fixture then re-patches the same attribute
    over it — verified empirically for this pair (``pytest tests/unit/monitor``
    green: the package's hermetic dist wins, unaffected by the neutralizer
    running first). A test that needs the real present-bundle path instead
    (outside that package) requests ``hermetic_covapp_bundle`` /
    ``hermetic_monitor_dist`` directly — an in-body request always wins over
    any autouse fixture, ordering aside.
    """


@pytest.fixture(autouse=True)
def _no_off_loopback_dials(refuse_off_loopback_dials: list[str]) -> None:
    """Every tests/unit test refuses in-process asyncio dials off loopback (root fixture).

    A hostless test that opens a socket to a routable address is measuring
    the network, not the code:
    ``test_power.py::test_unix_shutdown_issues_shutdown_sudo`` spent 30 s on
    three real SSH dials to 10.0.0.1 because the code under test resolved
    its userland before the mocked ``run`` — a fixed 30 s on every run, x2 in
    unit-repeat, x5 per Python in nightly's unit-matrix, and (by inference
    from a fixed cost, not measured) a tail that lands on whichever xdist
    worker drew it. Activation is tree-local for the same reason
    ``_no_ambient_webassets``'s is: ``tests/integration`` dials the lab by
    design, and ``tests/e2e`` holds subprocess tests this in-process patch
    cannot reach anyway. See the root fixture for the mechanism and scope.
    """


@pytest.fixture(autouse=True)
def _one_tab_per_test() -> Iterator[None]:
    """Each test is its own TAB: what a TAB's process keeps for its one TAB is reset after it.

    A real TAB is a process of its own, so the completion modules keep a
    TAB's state per process: the refresher it started and that refresher's
    readiness pipe (``otto.subcache_refresh``), the view the shim handed over
    (``otto._shim_complete``) and a setting found unknown (``otto.home_root``).
    In-process tests run many TABs in one process, so each test settles them:
    a refresher a test started in a real process is stopped and reaped (no
    ``ResourceWarning`` for it at exit), and the rest is put back. Only a
    module a test loaded is touched; none is imported here.
    """
    yield
    refresh = sys.modules.get("otto.subcache_refresh")
    if refresh is not None:
        refresh._set_readiness(None)
        for child in refresh._started:
            if isinstance(child, subprocess.Popen):
                if child.poll() is None:
                    child.kill()
                child.wait()
        refresh._started.clear()
    shim = sys.modules.get("otto._shim_complete")
    if shim is not None:
        shim._handed.clear()
    root = sys.modules.get("otto.home_root")
    if root is not None:
        root.setting_resolved()


@pytest.fixture(scope="session")
def _bed_lock_base(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One parent per pytest process for the unit tests' bed-lock roots, under basetemp."""
    return tmp_path_factory.mktemp("bed-locks")


_BED_LOCK_SERIAL = itertools.count()


@pytest.fixture(autouse=True)
def _hermetic_bed_lock_root(_bed_lock_base: Path) -> Iterator[None]:
    """Point every tests/unit test's bed locks at its own directory, never the real root.

    A unit test, or a pytest subprocess it starts from ``os.environ``, that
    takes a host lease or a console lock with the default directory would
    otherwise contend with live lab sessions on the real
    :func:`~tests._fixtures.bed_locks.bed_lock_root`. Each test gets a fresh
    name under one per-process parent; ``bed_lock_root()`` makes it only if
    the test takes a lock, so the cost is nothing for the rest. A private
    ``MonkeyPatch``, for the reason the root ``_hermetic_otto_home`` gives.
    A test that needs the real default unsets ``BED_LOCK_ROOT`` itself.
    """
    with pytest.MonkeyPatch.context() as private:
        private.setenv(BED_LOCK_ROOT_ENV, str(_bed_lock_base / str(next(_BED_LOCK_SERIAL))))
        yield


@pytest.fixture
def purge_tmp_imports(tmp_path_factory):
    """Drop modules a test imported from its tmp dir, so they don't leak onward.

    Tests that write a package or project into ``tmp_path`` and import it leave those
    modules in ``sys.modules``. On the nightly ``--repeat-scope=session`` repeat
    the second pass re-imports the same module *name* and gets pass 1's cached
    copy: a stale valid module shadows a freshly-written broken one
    (``bootstrap()`` reports 0 discovery errors instead of 1), and
    ``assert "fake_pkg.cmds" not in sys.modules`` right after a fresh registration
    fails because pass 1 already cached it (issue #108). A single CI pass imports
    each name once and never trips this.

    This is **opt-in**, requested by the tests/dirs that import tmp artifacts —
    ``tests/unit/bootstrap`` (dir-wide) and the lazy-loader test in
    ``tests/unit/cli`` — rather than a unit-tree-wide autouse. A blanket purge
    also drops tmp modules that *other* tests legitimately keep imported across
    calls within one test (e.g. ``test_listing``'s instruction-panel matching),
    so scoping it to the leak sites keeps the fix surgical. The PR repeat-guard
    (see the ``tests_unit_repeat`` nox session) catches any new leak site so it
    can opt in too.

    Only modules whose file lives under pytest's base temp dir are removed;
    production/stdlib/site-packages imports are left untouched.
    """
    base = str(tmp_path_factory.getbasetemp())
    before = frozenset(sys.modules)

    yield

    for name in set(sys.modules) - before:
        module = sys.modules.get(name)
        if module is None:
            continue
        origin = getattr(module, "__file__", None) or ""
        if origin.startswith(base):
            del sys.modules[name]


def _lab_with(*ne_names: str) -> Lab:
    """Build a Lab with real UnixHosts from available NE names in the test lab data."""
    from tests.conftest import make_host

    lab = Lab(name="t")
    for ne in ne_names:
        lab.add_host(make_host(ne))
    return lab


@pytest.fixture
def make_otto_context():
    """Factory fixture building a plain ``OttoContext`` over a throwaway Lab.

    A factory (not a built context) so a test can ask for one or more real
    hosts by NE name when it needs them, the same way
    ``tests/unit/test_context.py`` builds its contexts. The context is NOT
    installed; a test that needs it active calls ``set_context`` itself.
    """

    def _make(*ne_names: str) -> OttoContext:
        return OttoContext(lab=_lab_with(*ne_names))

    return _make
