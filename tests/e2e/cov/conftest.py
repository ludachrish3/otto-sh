"""Coverage e2e tree conftest: the kmodcov observation hook, and the nightly lanes' records.

One wrapper over the report hook, the way ``tests/conformance/conftest.py``
wires its own: the outcome is read off pytest's report after it exists.
Every other item in this tree — the routine coverage e2es — measures no
matrix column and writes nothing (``profile_of_item`` answers None).

Not guarded by ``suppress``. An emitter that failed quietly would leave a
run looking measured while it recorded nothing — worse than the loud
INTERNALERROR a raise here produces, and this hook does raise: a placed
item whose venue disagrees with its own row in the surface table, or a
write attempted from an xdist worker, are both hook faults and both surface
rather than swallow.
"""

import pytest

from tests._fixtures.kmodcov_nightly_plan import JOB_VARIABLE, Job, Leg, asked_job
from tests.e2e.cov._kmodcov_cells import (
    CellBuildCache,
    TreeStager,
    cells_from_env,
    told_to_end_cleans_up,
    tree_grouped_order,
)
from tests.e2e.cov._kmodcov_lane_records import record_lane_phase, records_dir
from tests.e2e.cov._kmodcov_observation import observations_dir, record_phase


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    _fail_a_skip_in_a_job(report)
    record_phase(item, report, observations_dir())
    record_lane_phase(item, report, records_dir())
    return report


def _fail_a_skip_in_a_job(report) -> None:
    """Make a skipped test of a GitHub job a failed one: nobody looks for skips in a green night."""
    job = asked_job()
    if job is None or not report.skipped or hasattr(report, "wasxfail"):
        return
    why = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longreprtext
    report.outcome = "failed"
    report.longrepr = (
        f"{JOB_VARIABLE} {job.selector} runs all its tests, and this one was skipped: {why}"
    )


TAKE_SOME = {
    "keyword": "-k",
    "deselect": "--deselect",
    "lf": "--last-failed",
    "failedfirst": "--failed-first",
    "newfirst": "--new-first",
    "stepwise": "--stepwise",
}
"""pytest's options, by the name it keeps each under, that leave out tests of a module by what they
are called or by how the last run of them ended."""


def _refuse_some_tests(job: Job, config) -> None:
    """Raise ValueError when the command line asks for some tests of *job*'s modules only."""
    given = [option for name, option in TAKE_SOME.items() if config.getoption(name, None)]
    if any("::" in argument for argument in config.args):
        given.append("a test's id")
    if given:
        raise ValueError(
            f"{JOB_VARIABLE} {job.selector}: {', '.join(given)} asks for some of its tests, and a "
            "job runs them all"
        )


def _refuse_other_markers(job: Job, leg: Leg, config) -> None:
    """Raise ValueError when the run selects by other markers than *leg* of *job* does."""
    given = config.getoption("markexpr")
    if given != leg.markers:
        raise ValueError(
            f"{JOB_VARIABLE} {job.selector}: -m {given!r} is not how its {leg.name} tests are "
            f"selected, which is {leg.markers!r}"
        )


def _loads_in_module_guests(item) -> bool:
    """Whether *item* of the kmodcov lane loads its modules in the module guests (``bed_modules``).

    The compiler tests: every other kmodcov item starts an old-kernel guest of its own.
    """
    return (
        item.get_closest_marker("kmodcov") is not None
        and item.get_closest_marker("bed_modules") is not None
    )


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items):
    """Order the lane's items: the compiler tests first, then each guest build tree together.

    The compiler tests load in the module guests, which never run beside an old-kernel guest;
    they run first and stop the guests at their end. The conformance cells and the version
    controls of a cell share its tree; grouped by tree (``tree_grouped_order``), one staging of
    it serves both modules. Within a tree the conformance cells run first, so the version
    controls reuse their builds whatever order pytest-randomly collected the modules in (this
    hook runs last). Items of no cell keep their order.
    """
    columns = [
        item.callspec.params.get("kmodcov_guest") if hasattr(item, "callspec") else None
        for item in items
    ]
    tree_of = {c.column: c.kernel_id for c in cells_from_env()} if any(columns) else {}
    order = tree_grouped_order(
        [
            (tree_of.get(c) if c else None, item.path.name, _loads_in_module_guests(item))
            for c, item in zip(columns, items, strict=True)
        ]
    )
    items[:] = [items[i] for i in order]


def pytest_collection_finish(session):
    """Refuse a run that a GitHub job started with other tests than one of its legs has.

    A command that names too few modules, or asks for some of their tests, would end green with
    tests missing. Asked after every selection, so a marker expression that leaves a module no test
    is seen too. A module that failed to collect fails the run by itself, with its own reason.
    """
    if session.testsfailed:
        return
    try:
        job = asked_job()
        if job is not None:
            _refuse_some_tests(job, session.config)
            leg = job.leg_of(item.nodeid.partition("::")[0] for item in session.items)
            _refuse_other_markers(job, leg, session.config)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


@pytest.fixture(scope="session")
def kmodcov_cell_builds():
    """Each cell's build by column, so a second module on a cell does not build it again."""
    return CellBuildCache()


@pytest.fixture(scope="session")
def kmodcov_tree_stager():
    """The guest build trees the kmodcov cells and methods pairs hold, one cell's at a time.

    Session-wide so a tree shared by consecutive cells (a guest's gcc and clang
    cells, its methods pair) is staged once; what it provisioned is cleared at
    the end of the run, an interrupted one too. Does nothing unless
    ``OTTO_KMODCOV_STAGE_TREES=1``.
    """
    with told_to_end_cleans_up():
        stager = TreeStager()
        try:
            yield stager
        finally:
            stager.release()
