"""End-to-end: kernel-module coverage through otto_kmodcov on the unix bed.

    otto -l unix test --cov TestKmodDemo      (project5)
    otto -l unix cov report <run> --dir <report>

and the same for ``TestKmodReload``: two loads of the demo in one session.

Prerequisites: the module hosts up (``tests/_fixtures/module_hosts.py`` says which: test1 and
test2 on the local bed, the two module guests when the view names their lab), the headers for
their kernel release on this machine, gcc and gcov. The modules are built by
``tests/project5/kmod/build.sh`` when missing. Pinned to one xdist worker: both
hosts' modules and /var/cov/otto_kmod_demo are shared bed state.
"""

import contextlib
import shutil
import subprocess
from collections.abc import Iterator

import pytest

from otto import layout
from otto.coverage.capture.model import Capture
from otto.coverage.store.model import CoverageStore
from tests._fixtures.module_hosts import DEMO_MODULES, module_hosts
from tests.e2e._otto_subprocess import PROJECT5, run_otto
from tests.e2e.cov._kmod_assertions import (
    DEMO,
    HOSTS,
    assert_exit_routine_lines_are_hit_once_per_host,
    assert_mid_suite_dump_does_not_double_count,
    assert_only_the_demo_is_fetched_from_the_two_hosts,
    assert_parse_hits_that_do_not_depend_on_folding,
    assert_policy_paths_have_the_expected_hits,
    assert_policy_switch_records_branches,
    assert_run_log_reports_the_library_loaded_on_demand,
    assert_store_has_the_three_demo_files,
    assert_three_gcda_per_host,
    capture_file,
    leave_guests_clean,
    require_module_hosts_on_the_built_kernel,
    settle_through_otto,
)
from tests.e2e.cov._project5_build import (
    BUILD,
    DEMO2_SRC,
    DEMO_SRC,
    _hits,
    _line_of,
    _record,
    ensure_kmod_artifacts,
)

RELOAD_CYCLES = 10
"""What tests/project5/tests/test_kmod_demo.py's RELOAD_CYCLES is: enqueues per load."""

# `bed_modules`: every test here builds, loads or unloads the demo modules (#1769).
pytestmark = pytest.mark.bed_modules


@pytest.fixture(scope="module")
def built_modules(tmp_path_factory):
    """Build the kernel-module artifact set when stale."""
    ensure_kmod_artifacts(tmp_path_factory)
    demo_ko = DEMO_SRC / f"{DEMO}.ko"
    release = module_hosts().kernel_release
    vermagic = subprocess.run(
        ["modinfo", "-F", "vermagic", str(demo_ko)], check=True, capture_output=True, text=True
    ).stdout
    assert vermagic.startswith(release + " "), (
        f"demo built for {vermagic!r}, the module hosts run {release}"
    )
    # Interface 2's structural proof: the control files are sysfs, so the
    # built library imports no debugfs symbol. No bed lacks debugfs, which is
    # why the proof is the import table rather than a run without it.
    undefined = subprocess.run(
        ["nm", "--undefined-only", str(BUILD / "lib" / "otto_kmodcov.ko")],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    debugfs = [line for line in undefined.splitlines() if "debugfs" in line]
    assert debugfs == [], f"otto_kmodcov.ko imports debugfs symbols: {debugfs}"


def _run_otto(argv, *, xdir, timeout):
    hosts = module_hosts()
    lab = hosts.report_lab if argv[:2] == ["cov", "report"] else hosts.lab
    result = run_otto(
        argv,
        xdir=xdir,
        roots=PROJECT5,
        lab=lab,
        extra_env=hosts.child_env(),
        timeout=timeout,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"otto --lab {lab} {' '.join(argv)} exited {result.returncode}\n"
            f"{result.stdout}\n{result.stderr}"
        )
    return result


@contextlib.contextmanager
def _guests_cleaned_after(xdir) -> Iterator[None]:
    """The run's counters are collected and read inside; the guests are cleaned on every path."""
    try:
        yield
    finally:
        _leave_guests_clean(xdir)


def _leave_guests_clean(xdir) -> None:
    """A guest keeps nothing of a run: called when the run's counters are collected and read."""
    leave_guests_clean(
        lambda host_id, argv: _run_on(host_id, argv, xdir=xdir, timeout=300), module_hosts()
    )


@pytest.fixture(scope="module")
def coverage_run(built_modules, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("kmod_e2e")
    xdir = tmp / "xdir"
    xdir.mkdir()
    report_dir = tmp / "report"
    # The guests are cleaned once the run has collected its counters, whatever happened.
    with _guests_cleaned_after(xdir):
        _run_otto(["test", "--cov", "--cov-clean", "TestKmodDemo"], xdir=xdir, timeout=900)
        (log_dir,) = sorted(layout.command_output_dir(xdir, "test").glob("*"))
        cov_dir = layout.cov_dir(log_dir)
        _run_otto(["cov", "report", str(log_dir), "--dir", str(report_dir)], xdir=xdir, timeout=120)
        store = CoverageStore.load(path=report_dir / "store.json")
        yield store, cov_dir, log_dir


@pytest.fixture(scope="module")
def reload_run(built_modules, tmp_path_factory):
    """``TestKmodReload``: two loads of the demo per host in one session, each unloaded."""
    tmp = tmp_path_factory.mktemp("kmod_reload_e2e")
    xdir = tmp / "xdir"
    xdir.mkdir()
    report_dir = tmp / "report"
    with _guests_cleaned_after(xdir):
        _run_otto(["test", "--cov", "--cov-clean", "TestKmodReload"], xdir=xdir, timeout=900)
        (log_dir,) = sorted(layout.command_output_dir(xdir, "test").glob("*"))
        _run_otto(["cov", "report", str(log_dir), "--dir", str(report_dir)], xdir=xdir, timeout=120)
        yield CoverageStore.load(path=report_dir / "store.json"), layout.cov_dir(log_dir)


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestKmodReload:
    """#670: a module unloaded and loaded again keeps the first load's counts.

    Each load enqueues RELOAD_CYCLES values (tests/project5/tests/test_kmod_demo.py),
    so per host the enqueue line reads two loads' worth, and the init and exit
    routines' lines read two — one per load. Before the fix the second load's
    first dump overwrote the first load's exit dump, and each read one load.
    """

    def test_each_hosts_capture_holds_both_loads(self, reload_run):
        _store, cov_dir = reload_run
        policy, main = DEMO_SRC / "demo_policy.c", DEMO_SRC / "demo_main.c"
        expected = {
            ("demo_policy.c", _line_of(policy, "q->enqueued++;")): 2 * RELOAD_CYCLES,
            ("demo_main.c", _line_of(main, 'pr_info("loaded, queue capacity')): 2,
            ("demo_main.c", _line_of(main, 'pr_info("unloaded after')): 2,
        }
        for host in HOSTS:
            capture = Capture.load(cov_dir / host / DEMO / "capture.json")
            for (name, lineno), hits in expected.items():
                cov = capture_file(capture, name)
                assert cov is not None, (host, list(capture.files))
                assert cov.lines.get(lineno) == hits, (host, name, lineno, cov.lines)

    def test_the_report_sums_both_loads_on_both_hosts(self, reload_run):
        store, _cov_dir = reload_run
        rec = _record(store, "demo_policy.c")
        lineno = _line_of(DEMO_SRC / "demo_policy.c", "q->enqueued++;")
        assert _hits(rec, lineno) == 2 * RELOAD_CYCLES * len(HOSTS)


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestKmodFetchTree:
    def test_only_the_demo_is_fetched_and_only_from_the_two_hosts(self, coverage_run):
        assert_only_the_demo_is_fetched_from_the_two_hosts(coverage_run[1])

    def test_three_gcda_per_host_one_per_translation_unit(self, coverage_run):
        assert_three_gcda_per_host(coverage_run[1])

    def test_the_run_log_says_the_library_was_loaded_for_the_demo(self, coverage_run):
        assert_run_log_reports_the_library_loaded_on_demand(coverage_run[2])


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestKmodLineAndBranchHits:
    """Exact counts: both hosts run COMMON; test1 adds TEST1_ONLY, test2 TEST2_ONLY.

    Both hosts' mixes end with one more ``enqueue`` (project5's suite), so the
    queue is non-empty when the suite's teardown unloads the module — the
    exit-time drain and its ``pr_info`` line run once per host, not zero.
    """

    def test_store_has_the_three_demo_files(self, coverage_run):
        assert_store_has_the_three_demo_files(coverage_run[0])

    def test_policy_paths_have_the_expected_hits(self, coverage_run):
        assert_policy_paths_have_the_expected_hits(coverage_run[0])

    def test_parse_errors_have_the_expected_hits(self, coverage_run):
        store, *_ = coverage_run
        rec = _record(store, "demo_parse.c")
        src = DEMO_SRC / "demo_parse.c"
        # `return -ERANGE;` is a single-statement body the compiler folds into
        # its guarding `if`, so "taken exactly once" (test1's `limit 999`) is
        # read off that condition line's branch data.
        erange_if = _line_of(src, 'if (!strcmp(cmd, "limit") && (v < 1 || v > 64))')
        assert erange_if in rec.lines, f"{rec.path}:{erange_if} carries no coverage data"
        erange_branches = rec.lines[erange_if].branches
        # gcc folds `v < 1 || v > 64` (in series with the `!strcmp` check) into
        # one 4-arc compare; if a future compiler changes that fold, this pin
        # fails loudly instead of the hit-count assertion below misreading it.
        # A gcc-shaped pin, which is why it stays here rather than in the
        # shared assertions the toolchain matrix runs for every compiler.
        assert len(erange_branches) == 4, erange_branches
        erange_hits = sorted(b.hits.for_tier("system") for b in erange_branches)
        assert erange_hits[0] == 1, f"demo_parse.c:{erange_if} branches: {erange_hits}"
        assert_parse_hits_that_do_not_depend_on_folding(store)

    def test_exit_routine_lines_are_hit_once_per_host(self, coverage_run):
        assert_exit_routine_lines_are_hit_once_per_host(coverage_run[0])

    def test_branches_are_recorded_for_the_policy_switch(self, coverage_run):
        assert_policy_switch_records_branches(coverage_run[0])

    def test_the_mid_suite_dump_does_not_double_count_against_the_exit_dump(self, coverage_run):
        assert_mid_suite_dump_does_not_double_count(coverage_run[1])


_PARAM_HOST = module_hosts().ids[0]
_DEBUGFS = "/sys/kernel/debug"


def _run_on(host_id: str, argv: list[str], *, xdir, timeout: int = 120):
    """``otto host <host_id> <argv>`` in project5, in the module hosts' lab."""
    return run_otto(
        ["host", host_id, *argv],
        xdir=xdir,
        roots=PROJECT5,
        lab=module_hosts().lab,
        timeout=timeout,
    )


def _host(argv: list[str], *, xdir, timeout: int = 120):
    return _run_on(_PARAM_HOST, argv, xdir=xdir, timeout=timeout)


@pytest.fixture(scope="module")
def host_kernel_checked(tmp_path_factory):
    """Before the first load of this file's direct cases: each module host runs the built kernel.

    ``otto test`` suites make the same check inside their own session
    (tests/project5/tests/test_kmod_demo.py).
    """
    xdir = tmp_path_factory.mktemp("kernel_check")
    require_module_hosts_on_the_built_kernel(
        lambda host_id, argv: _run_on(host_id, argv, xdir=xdir), module_hosts()
    )


def _settle(steps, modules, *, xdir) -> None:
    """Leave nothing of a direct case on its host: every step is tried, then it is asked.

    *modules* is what the case loads, and no more: that is what it answers for.
    """
    settle_through_otto(
        lambda host_id, argv: _run_on(host_id, argv, xdir=xdir, timeout=300),
        _PARAM_HOST,
        steps,
        modules,
        module_hosts(),
    )


def _host_ok(argv: list[str], *, xdir, timeout: int = 120) -> str:
    result = _host(argv, xdir=xdir, timeout=timeout)
    assert result.returncode == 0, f"host {_PARAM_HOST} {argv}: {result.stdout}\n{result.stderr}"
    return result.stdout


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
def test_the_demo_is_driven_through_its_parameter(built_modules, host_kernel_checked, tmp_path):
    """A kernel without debugfs still drives the demo: ``parameters/cmd`` takes ctl's commands.

    On the first module host, with debugfs unmounted for the test: one ``enqueue 1`` through
    the parameter and a dump leave the enqueue line counted once.
    """
    xdir = tmp_path / "xdir"
    xdir.mkdir()
    sh = ["exec", "--sudo", "--"]
    # The clean-up is in place before the first change to the host.
    try:
        _host_ok(["uninstall"], xdir=xdir)
        _host_ok(["uninstall-dev-tools"], xdir=xdir)
        _host_ok(["remove-coverage-dirs"], xdir=xdir)
        _host_ok([*sh, f"umount {_DEBUGFS}"], xdir=xdir)
        assert _host([*sh, f"test -e {_DEBUGFS}/otto_kmod_demo"], xdir=xdir).returncode != 0
        _host_ok(["install"], xdir=xdir, timeout=300)
        param = "/sys/module/otto_kmod_demo/parameters/cmd"
        _host_ok([*sh, f"sh -c 'echo enqueue 1 > {param}'"], xdir=xdir)
        _host_ok([*sh, "sh -c 'echo 1 > /sys/module/otto_kmod_demo/kmodcov/dump'"], xdir=xdir)
        gcda = f"/var/cov/otto_kmod_demo{DEMO_SRC}/demo_policy.gcda"
        work = tmp_path / "gcov"
        work.mkdir()
        _host_ok(["get", "--user", "root", gcda, str(work)], xdir=xdir)
        shutil.copy(DEMO_SRC / "demo_policy.gcno", work / "demo_policy.gcno")
        subprocess.run(
            ["gcov", "-o", str(work), str(DEMO_SRC / "demo_policy.c")],
            cwd=work,
            check=True,
            capture_output=True,
        )
        lineno = _line_of(DEMO_SRC / "demo_policy.c", "q->enqueued++;")
        rows = (work / "demo_policy.c.gcov").read_text().splitlines()
        counts = {int(p[1]): p[0].strip() for p in (row.split(":", 2) for row in rows)}
        assert counts[lineno] == "1", (lineno, counts[lineno])
    finally:
        # Restoring debugfs is the sweep's first step, so its status counts.
        _settle(
            [
                [*sh, f"mountpoint -q {_DEBUGFS} || mount -t debugfs none {_DEBUGFS}"],
                ["uninstall"],
                ["uninstall-dev-tools"],
                ["remove-coverage-dirs"],
            ],
            DEMO_MODULES,
            xdir=xdir,
        )


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
def test_two_products_build(built_modules):
    """kmod/build.sh builds both consumers, each depending on the library alone."""
    for ko in (DEMO_SRC / f"{DEMO}.ko", DEMO2_SRC / "otto_kmod_demo2.ko"):
        assert ko.is_file(), ko
        depends = subprocess.run(
            ["modinfo", "-F", "depends", str(ko)], check=True, capture_output=True, text=True
        ).stdout.strip()
        assert depends == "otto_kmodcov", (ko.name, depends)


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
@pytest.mark.parametrize(
    ("ko", "command"),
    [
        (DEMO_SRC / f"{DEMO}.ko", 'cmd="enqueue 1"'),
        (DEMO_SRC / f"{DEMO}.ko", "cmd"),
        (DEMO2_SRC / "otto_kmod_demo2.ko", 'cmd="tick 3"'),
        (DEMO2_SRC / "otto_kmod_demo2.ko", "cmd"),
    ],
    ids=["demo-command", "demo-bare", "demo2-command", "demo2-bare"],
)
def test_a_cmd_on_the_insmod_line_is_refused_cleanly(
    built_modules, host_kernel_checked, tmp_path, ko, command
):
    """A ``cmd`` on the insmod line runs before init: refused (-EBUSY; bare, -EINVAL), no oops."""
    xdir = tmp_path / "xdir"
    xdir.mkdir()
    sh = ["exec", "--sudo", "--"]
    try:
        _host_ok(["uninstall"], xdir=xdir)
        _host_ok(["install-dev-tools"], xdir=xdir)
        _host_ok([*sh, "dmesg -C"], xdir=xdir)
        params = f"cov_dir=/var/cov/{ko.stem} {command}"
        loaded = _host(["load", str(ko), "--params", params], xdir=xdir)
        assert loaded.returncode != 0, loaded.stdout
        assert _host([*sh, f"grep -q '^{ko.stem} ' /proc/modules"], xdir=xdir).returncode != 0
        log = _host_ok([*sh, "dmesg"], xdir=xdir)
        assert "invalid for parameter `cmd'" in log, log
        for marker in ("Oops", "BUG:", "general protection", "Call Trace"):
            assert marker not in log, log
    finally:
        _settle(
            [["unload", ko.stem], ["uninstall-dev-tools"], ["remove-coverage-dirs"]],
            (ko.stem, "otto_kmodcov"),
            xdir=xdir,
        )
