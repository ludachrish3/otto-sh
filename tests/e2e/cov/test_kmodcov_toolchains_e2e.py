"""otto_kmodcov toolchain matrix: the kmod coverage e2e once per compiler, in the module guests.

    make kmodcov KMODCOV_TOOLCHAINS=gcc-9,gcc-10,gcc-11,gcc-12,gcc-13,gcc-14,clang

or this file alone, in a shell that holds the bed and has started the guests:

    make bed-lease PURPOSE="toolchains"
    make module-guests
    OTTO_KMODCOV_TOOLCHAINS=gcc-9,gcc-10,gcc-11,gcc-12,gcc-13,gcc-14,clang \\
        uv run pytest tests/e2e/cov/test_kmodcov_toolchains_e2e.py -n0 --no-cov

(`make kmodcov` sets the variable from KMODCOV_TOOLCHAINS and runs this together
with the cross build, after it started the module guests.) For each compiler the
kernel-module fixture is rebuilt for the kernel of the module guests
(``tests/_fixtures/module_hosts.py``: the headers of its release, not this
machine's own kernel) — CC=<name> for a gcc, with the older-gcc overrides
when the kernel was configured for a newer one; LLVM=1 with the gcc-kernel
overrides for clang (tests/e2e/cov/_project5_build.py has both) — the demo's
.init_array bracket is checked in the .ko, and the routine kmod e2e's
compiler-independent assertions run through the shared helpers on a real
``otto test --cov`` run. otto reads each host's counters with the gcov the
counters' own stamp names (``gcov-N`` for a gcc, ``llvm-cov`` for clang, from
PATH), so the module guests are left unconfigured for every compiler, clang
included, and the run's green is that discovery's proof. Unset or empty, the
variable means the system's default compiler, so this module never collects
an empty, skipped parameter set; a compiler that is not installed FAILS the
run naming it — a release must be able to trust a green here, so nothing skips. Carries `kmodcov`:
excluded from every default lane, selected by `make kmodcov`, which
`make release` invokes. Pinned to one xdist worker like the routine e2e:
both guests' modules and /var/cov/otto_kmod_demo are shared bed state.

The module guests never run beside an old-kernel guest (the lane's other tests each boot one),
so this module runs first (``tests/e2e/cov/conftest.py`` orders it), holds the lease and finds
both guests ready before its first test, and stops them after its last
(:func:`~tests.e2e.cov._kmodcov_guests.module_guests_of_this_process`): a guest that was lost
meanwhile or a stop that did not take is an error of this module.
"""

import asyncio
import contextlib
import re
import subprocess
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from otto import layout
from otto.context import OttoContext, set_context
from otto.coverage.store.model import CoverageStore
from tests._ambient_env import ambient
from tests._fixtures.labdata import load_tech_lab, register_custom_hosts
from tests._fixtures.module_hosts import (
    DEMO_MODULES,
    MODULE_TEST_TIMEOUT_S,
    Sweep,
    module_hosts,
    require_kernel_release,
)
from tests._fixtures.run_state import preserved_run_state
from tests.e2e.cov._kmod_assertions import (
    assert_exit_routine_lines_are_hit_once_per_host,
    assert_mid_suite_dump_does_not_double_count,
    assert_only_the_demo_is_fetched_from_the_two_hosts,
    assert_parse_hits_that_do_not_depend_on_folding,
    assert_policy_paths_have_the_expected_hits,
    assert_policy_switch_records_branches,
    assert_run_log_reports_the_library_loaded_on_demand,
    assert_store_has_the_three_demo_files,
    assert_three_gcda_per_host,
    guests_cleaned_after,
    run_demo_suite,
)
from tests.e2e.cov._kmodcov_guests import module_guests_of_this_process
from tests.e2e.cov._project5_build import (
    BUILD,
    DEMO2_SRC,
    DEMO_SRC,
    build_foreign_demo,
    ensure_kmod_artifacts,
    foreign_toolchain,
    init_array_symbols,
    note_toolchain,
    toolchain,
)

# `bed_modules`: every test here builds, loads or unloads the demo modules in the module guests.
pytestmark = [
    pytest.mark.integration,
    pytest.mark.bed_modules,
    pytest.mark.kmodcov,
    pytest.mark.timeout(MODULE_TEST_TIMEOUT_S),
    pytest.mark.xdist_group("coverage_e2e"),
]

_HOSTS = module_hosts()
_NAMES = [n.strip() for n in ambient("OTTO_KMODCOV_TOOLCHAINS", "").split(",") if n.strip()] or [
    "default"
]
_GCOV_CONSTRUCTORS = {"_sub_I_00100_0", "__llvm_gcov_init"}

_LIBRARY = "otto_kmodcov"
_DEMO = "otto_kmod_demo"
_DEMO2 = "otto_kmod_demo2"
# The runtime symbol a library of the OTHER family does not export, one name
# per family: what the loader's own refusal has to be about under the family
# rule (kmodcov-reference.md, "Another kernel, ISA or compiler").
_FAMILY_SYMBOLS = ("__gcov_init", "llvm_gcov_init")


@pytest.fixture(scope="module", autouse=True)
def _module_guests():
    """The module guests for this module's tests; stopped after the last, whatever it did."""
    with module_guests_of_this_process():
        yield


@pytest.fixture(scope="module", params=_NAMES, ids=_NAMES)
def built_with(request, tmp_path_factory):
    """The kernel-module artifact set, rebuilt with this parameter's compiler."""
    tc = toolchain(request.param)
    note_toolchain(request.config, tc)
    ensure_kmod_artifacts(tmp_path_factory, tc)
    return tc


def _assert_the_log_refused_this_demo(log: str, built_with, foreign) -> None:
    """Fail unless a line of *log* refuses THIS demo for the reason this column's rule names.

    Only lines naming the demo module count. Both refusals carry that name:
    the library prefixes its own with the consumer's module name
    (``otto_kmodcov: otto_kmod_demo: a unit … was compiled by gcc 13,
    otto_kmodcov by gcc 12; …``) and so does the loader's
    (``otto_kmod_demo: Unknown symbol __gcov_init (err -2)``) — measured on
    test1. A bare ``Unknown symbol`` is a generic loader complaint about any
    module, and would otherwise let some unrelated line stand in for the
    refusal this control exists to observe.

    Which sentence is demanded follows the rule the column exercises:

    - gcc against another gcc major — the library's own refusal, naming BOTH
      majors IN ORDER (the consumer's, then its own), so the same sentence
      left by the other direction's column does not satisfy this one.
    - across the families — ``KMODCOV_INIT()`` is never reached, so the line has
      to name the runtime symbol the other family's library does not export.
    """
    lines = [line for line in log.splitlines() if _DEMO in line]
    if "clang" in (built_with.name, foreign.name):
        wanted = [
            line
            for line in lines
            if "Unknown symbol" in line and any(sym in line for sym in _FAMILY_SYMBOLS)
        ]
        assert wanted, (
            f"no line refusing {_DEMO} over {' or '.join(_FAMILY_SYMBOLS)}; "
            f"lines naming it: {lines}"
        )
        return
    sentence = re.compile(
        rf"compiled by gcc {foreign.compiler_version.split('.')[0]}, "
        rf"otto_kmodcov by gcc {built_with.compiler_version.split('.')[0]}\b"
    )
    assert [line for line in lines if sentence.search(line)], (
        f"no line refusing {_DEMO} with {sentence.pattern!r}; lines naming it: {lines}"
    )


@contextlib.contextmanager
def _module_guests_of_the_lab() -> Iterator[list[Any]]:
    """Both module guests, in the order of the definition, built from the lab ``modules``.

    A guest is reached through its hop, which resolves through the active lab, so the lab is
    loaded whole and installed for the block.
    """
    register_custom_hosts()  # the lab's hosts name frames and proxies the shared package registers
    lab = load_tech_lab(_HOSTS.lab)
    with preserved_run_state():
        set_context(OttoContext(lab=lab))
        yield [lab.hosts[host_id] for host_id in _HOSTS.ids]


async def _refusal_on_the_bed(foreign_ko) -> "tuple[bool, str, list[str]]":
    """Run the refusal control on the first module guest of the lab, after asking both."""
    with _module_guests_of_the_lab() as machines:
        return await _refusal_in(machines, foreign_ko)


async def _refusal_in(machines: "list[Any]", foreign_ko) -> "tuple[bool, str, list[str]]":
    """Load this column's library in ``machines[0]``, try the foreign demo, read its log.

    Both guests must run the kernel the modules were built for before anything is loaded
    (:func:`~tests._fixtures.module_hosts.require_kernel_release` asks every host of the
    definition). Answers ``(demo_load_ok, kernel log after the marker, lsmod names)``.
    The modules are removed before and after the control (:func:`_settle`), and no staged file
    stays: the coverage run that follows loads a library of its own.
    """
    host = machines[0]
    async with contextlib.AsyncExitStack() as stack:
        for machine in machines:
            await stack.enter_async_context(machine)
            await machine.verify_connection()
        await require_kernel_release(_HOSTS, machines)
        await _settle(host)
        try:
            return await _try_the_foreign_demo(host, foreign_ko)
        finally:
            await _settle(host)


async def _settle(host) -> None:
    """Remove the demo's modules from *host*; a failed removal or a resident module is an error.

    Every removal is tried and the listing read whatever failed before
    (:class:`~tests._fixtures.module_hosts.Sweep`).
    """
    sweep = Sweep()
    for name in DEMO_MODULES:
        await sweep.attempt_async(f"unload {name}", _removed(host, name))
    await sweep.expect_unloaded_async(host.id, DEMO_MODULES, lambda: _modules_of(host))
    sweep.finish()


async def _removed(host, name: str) -> None:
    unload = await host.unload(name)
    assert unload.is_ok, f"{name}: {unload.msg}"


async def _modules_of(host) -> str:
    listing = await host.run("cat /proc/modules")
    assert listing.is_ok, listing.only.output
    return listing.only.output


async def _try_the_foreign_demo(host, foreign_ko) -> "tuple[bool, str, list[str]]":
    library = await host.load(BUILD / "lib" / "otto_kmodcov.ko", name=_LIBRARY, delete=True)
    assert library.is_ok, f"this column's library did not load: {library.msg}"
    marker = f"kmodcov-control {uuid.uuid4().hex}"
    stamped = await host.run(f"sh -c 'echo {marker} > /dev/kmsg'", sudo=True)
    assert stamped.is_ok, stamped.only.output
    demo = await host.load(
        foreign_ko, name=_DEMO, params="cov_dir=/var/cov/otto_kmod_demo", delete=True
    )
    # Slice on the host. The whole ring buffer is thousands of lines the
    # host layer logs at INFO, once per column; only the window this
    # column stamped is evidence. The marker is a literal plus a uuid
    # hex, so it carries no sed address or shell metacharacter.
    log = await host.run(f"sh -c \"dmesg | sed -n '/{marker}/,\\$p'\"", sudo=True)
    assert log.is_ok, log.only.output
    text = log.only.output
    # No fallback to the whole buffer: the ring buffer still holds the
    # previous column's refusal (the lane runs several columns in one
    # session), so a lost marker must fail here rather than hand the
    # caller a window a stale line can satisfy.
    assert marker in text, (
        f"the marker never reached the kernel log; the slice returned:\n{text[-3000:]}"
    )
    after = text[text.index(marker) :]
    listing = await host.lsmod()
    assert listing.is_ok, listing.msg
    return demo.is_ok, after, list(listing.value)


@pytest.fixture(scope="module")
def coverage_run(built_with, tmp_path_factory):
    tmp = tmp_path_factory.mktemp(f"kmodcov_{built_with.name}")
    xdir = tmp / "xdir"
    xdir.mkdir()
    report_dir = tmp / "report"
    # The guests are cleaned once the run has collected its counters, whatever happened: the next
    # compiler's run starts on guests that hold nothing of this one.
    with guests_cleaned_after(xdir):
        log_dir = run_demo_suite("TestKmodDemo", xdir=xdir, report_dir=report_dir)
        store = CoverageStore.load(path=report_dir / "store.json")
        yield store, layout.cov_dir(log_dir), log_dir


def _comment(ko) -> str:
    return subprocess.run(
        ["readelf", "-p", ".comment", str(ko)], check=True, capture_output=True, text=True
    ).stdout


class TestBuild:
    def test_both_modules_name_the_requested_compiler(self, built_with):
        for ko in (
            BUILD / "lib" / "otto_kmodcov.ko",
            DEMO_SRC / "otto_kmod_demo.ko",
            DEMO2_SRC / "otto_kmod_demo2.ko",
        ):
            comment = _comment(ko)
            if built_with.name == "clang":
                assert "clang version" in comment, comment
            elif built_with.name.startswith("gcc-"):
                major = built_with.name.split("-", 1)[1]
                assert re.search(rf"GCC: \([^)]*\) {major}\.", comment), comment
            else:
                assert "GCC" in comment or "clang version" in comment, comment

    def test_the_init_array_is_bracketed_by_the_sentinels(self, built_with):
        syms = init_array_symbols(DEMO_SRC / "otto_kmod_demo.ko")
        assert syms[0] == "__kmodcov_begin_marker", syms
        assert syms[-1] == "__kmodcov_end_marker", syms
        # Three instrumented units, one gcov constructor each, all from the
        # same compiler family.
        assert len(syms[1:-1]) == 3, syms
        assert len(set(syms[1:-1])) == 1, syms
        assert syms[1] in _GCOV_CONSTRUCTORS, syms

    def test_a_demo_from_another_compiler_is_refused_at_load(self, built_with, tmp_path):
        """The column's positive control: the library can say no.

        A green coverage row is evidence only if the instrument could have
        failed. This builds the demo with the compiler kmodcov-reference.md says
        this column's library must refuse — the nearest other gcc major for a
        gcc column (the same-major rule), the system gcc for clang (the family
        rule) — loads THIS column's library in one module guest, tries the foreign
        demo, and asserts the load fails, the module is not resident, and the
        kernel log carries the documented refusal.

        Order-independent, and it must stay that way: test order here is
        randomised, so this runs before or after the coverage run as the seed
        decides. Both modules are unloaded before and after this control, and
        the coverage run stands up a library and a demo of its own, so no
        counter this control could touch outlives it. Anything added here that
        leaves bed state behind — a resident library, a file under the demo's
        gcov directory — breaks that and needs its own ordering, not this
        docstring.
        """
        foreign = foreign_toolchain(built_with.name, _NAMES)
        ko = build_foreign_demo(foreign, tmp_path)
        loaded, log, resident = asyncio.run(_refusal_on_the_bed(ko))
        assert not loaded, f"{foreign.name}'s demo loaded against {built_with.name}'s library"
        assert _DEMO not in resident, resident
        _assert_the_log_refused_this_demo(log, built_with, foreign)


class TestCoverage:
    def test_only_the_demo_is_fetched_from_the_two_hosts(self, coverage_run):
        assert_only_the_demo_is_fetched_from_the_two_hosts(coverage_run[1])

    def test_three_gcda_per_host(self, coverage_run):
        assert_three_gcda_per_host(coverage_run[1])

    def test_the_run_log_says_the_library_was_loaded_for_the_demo(self, coverage_run):
        assert_run_log_reports_the_library_loaded_on_demand(coverage_run[2])

    def test_store_has_the_three_demo_files(self, coverage_run):
        assert_store_has_the_three_demo_files(coverage_run[0])

    def test_policy_paths_have_the_expected_hits(self, coverage_run):
        assert_policy_paths_have_the_expected_hits(coverage_run[0])

    def test_parse_hits(self, coverage_run):
        assert_parse_hits_that_do_not_depend_on_folding(coverage_run[0])

    def test_exit_routine_lines_are_hit_once_per_host(self, coverage_run):
        assert_exit_routine_lines_are_hit_once_per_host(coverage_run[0])

    def test_branches_are_recorded_for_the_policy_switch(self, coverage_run):
        assert_policy_switch_records_branches(coverage_run[0])

    def test_the_mid_suite_dump_does_not_double_count(self, coverage_run):
        assert_mid_suite_dump_does_not_double_count(coverage_run[1])
