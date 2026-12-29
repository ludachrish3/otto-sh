"""Tests driving otto_kmod_demo on the unix bed through the kmod products.

Both hosts run the common mix; test1 adds the drop-oldest policy, a parse
error and a range error, and a mid-suite dump; test2 adds the stop-marker
drain and a limit change. Both hosts' mixes end with one more ``enqueue`` so
the queue is non-empty when teardown unloads the module — otherwise
``demo_exit``'s ``if (queue.len)`` drain branch is never taken and the exit
dump only proves a free. Two paths stay uncovered on purpose (``drain`` with
an argument; ``limit`` below the queue length) so the report has something to
show as missed. Teardown UNINSTALLS the products and unloads the library —
that is what makes the exit routine's coverage reach the post-run fetch.
``TestKmodReload`` is a separate session's suite: two loads of the demo, each
exercised and unloaded, whose counts must both reach the report.

The common mix runs once per host inside the class-scoped ``_modules``
fixture, right after install, rather than as its own test — the two ONLY
mixes assume the queue state (and the "limit 4" cap) it leaves behind, so it
must run before either regardless of the order pytest-randomly picks for the
test methods below. ``test_common_mix`` only asserts against the read-back
line the fixture already captured. The two ONLY tests target different
hosts, so they stay independent of each other under any ordering.
"""

import os
import shlex

import pytest
import pytest_asyncio

from otto.fleet import all_hosts, do_for_all_hosts
from otto.host.unix_host import UnixHost
from tests._fixtures.module_hosts import (
    DEMO_MODULES,
    Sweep,
    module_hosts,
    require_kernel_release,
)

CTL = "/sys/kernel/debug/otto_kmod_demo/ctl"
DUMP = "/sys/module/otto_kmod_demo/kmodcov/dump"
_DEFINITION = module_hosts(os.environ)
"""The module hosts this run drives: the parent's choice arrives in the environment."""
_HOSTS = _DEFINITION.pattern
_FIRST, _SECOND = _DEFINITION.ids
"""The host that takes the drop-oldest mix, and the one that takes the stop-marker mix."""

COMMON = [
    "limit 4",
    "enqueue 1",
    "enqueue 2",
    "enqueue 3",
    "enqueue 4",
    "enqueue 5",
    "drain",
    "policy lifo",
    "enqueue 7",
    "enqueue 8",
    "drain",
]
TEST1_FILL = [
    "policy drop-oldest",
    "enqueue 1",
    "enqueue 2",
    "enqueue 3",
    "enqueue 4",
    "enqueue 5",
    "drain",
]
TEST1_ERRORS = ["bogus", "limit 999"]  # -EINVAL, then -ERANGE
TEST1_EXIT_ENQUEUE = "enqueue 6"  # leaves the queue non-empty for the exit-time drain
TEST1_ONLY = [*TEST1_FILL, *TEST1_ERRORS, TEST1_EXIT_ENQUEUE]

TEST2_FILL = ["policy fifo", "enqueue -1", "enqueue 9", "drain", "drain", "limit 2"]
TEST2_EXIT_ENQUEUE = "enqueue 3"  # leaves the queue non-empty for the exit-time drain
TEST2_ONLY = [*TEST2_FILL, TEST2_EXIT_ENQUEUE]


async def _ctl(host: UnixHost, command: str) -> str:
    """Write one command to the demo's control file and return the read-back line."""
    write = f"sh -c {shlex.quote(f'echo {shlex.quote(command)} > {CTL}')}"
    result = await host.run(write, sudo=True)
    if not result.is_ok:
        raise RuntimeError(f"{host.id}: `{command}` failed: {result.only.output}")
    read = await host.run(f"cat {CTL}", sudo=True)
    return read.only.output


async def _install(host: UnixHost) -> None:
    # The demo, then the second consumer (declaration order): the demo's
    # install loads the library, demo2 finds it resident. Host.install passes
    # over a resident module, so a second call does not insmod it again.
    result = await host.install()
    if not result.is_ok:
        raise RuntimeError(f"{host.id}: installing the products failed: {result.msg}")


async def _uninstall_products(host: UnixHost) -> None:
    for product in reversed(host.products):
        result = await product.uninstall(host)
        if not result.is_ok:
            raise RuntimeError(f"{host.id}: uninstalling {product.name} failed: {result.msg}")


async def _succeeded(step, what: str) -> None:
    """Await *step*, a host call that returns a Result, and raise when it did not succeed."""
    result = await step
    if not result.is_ok:
        raise RuntimeError(f"{what} failed: {result.msg}")


async def _listing(host: UnixHost) -> str:
    result = await host.run("cat /proc/modules")
    if not result.is_ok:
        raise RuntimeError(f"/proc/modules: {result.only.output}")
    return result.only.output


async def _settle(host: UnixHost) -> None:
    """Unload what this suite loaded from *host*: every removal is tried, then the host is asked.

    ``Host.uninstall`` is the one step for the products: it hauls the product logs while the
    products still exist (otto test never calls it itself, so a suite that hand-rolls its own
    teardown must re-honour that contract, matching test_cov_container.py), then uninstalls every
    product best-effort in reverse declaration order, one failure never skipping the rest. The
    debug logs are left alone, as before. The library is a dev tool the demo loaded on demand, so
    it is unloaded too, after the demo that depends on it: left resident, the NEXT run's demo
    (built by another compiler under `make kmodcov`) would load against a library it cannot use.

    Nothing here removes counters or staged files: ``otto test`` collects the counters after this
    session has ended, so on a runner's guests the suite that started the run cleans up once it
    has them (``leave_guests_clean`` in tests/e2e/cov/_kmod_assertions.py).
    """
    sweep = Sweep()
    await sweep.attempt_async(
        f"{host.id}: uninstalling the products",
        _succeeded(host.uninstall(get_debug_logs=False), "uninstalling the products"),
    )
    await sweep.attempt_async(
        f"{host.id}: unloading otto_kmodcov",
        _succeeded(host.uninstall_dev_tools(), "unloading otto_kmodcov"),
    )
    await sweep.expect_unloaded_async(host.id, DEMO_MODULES, lambda: _listing(host))
    sweep.finish()


async def _settle_all() -> None:
    failed = {
        h: r
        for h, r in (await do_for_all_hosts(_settle, pattern=_HOSTS)).items()
        if isinstance(r, BaseException)
    }
    if failed:
        raise RuntimeError(f"module clean-up failed on: {failed}")


RELOAD_CYCLES = 10
"""Each load of TestKmodReload enqueues and drains this many values: ``q->enqueued++`` once each."""


class TestKmodReload:
    """Load, exercise, unload, load, exercise, unload — one session, both hosts (#670).

    Every load's counts must reach the same ``.gcda`` files: the first load's
    exit dump writes them, and the second load adds its own on top. The
    teardown's uninstall is the second unload, and it unloads the library too,
    as TestKmodDemo's does.
    """

    @pytest_asyncio.fixture(autouse=True, scope="class")
    @classmethod
    async def _teardown(cls):
        await require_kernel_release(_DEFINITION, all_hosts(pattern=_HOSTS))
        try:
            yield
        finally:
            await _settle_all()

    @pytest.mark.integration
    async def test_two_loads(self) -> None:
        async def exercise(host: UnixHost) -> str:
            line = ""
            for value in range(RELOAD_CYCLES):
                await _ctl(host, f"enqueue {value}")
                line = await _ctl(host, "drain")
            return line

        async def two_loads(host: UnixHost) -> list[str]:
            await _install(host)
            first = await exercise(host)
            await _uninstall_products(host)  # the first unload: its exit dump writes the files
            await _install(host)
            # #367: a second install over the resident module passes it over
            # (an insmod would fail with "File exists") and loads nothing.
            again = await host.install()
            assert again.is_ok, again.msg
            return [first, await exercise(host)]

        lines = await do_for_all_hosts(two_loads, pattern=_HOSTS)
        for host_id, result in lines.items():
            assert not isinstance(result, BaseException), f"{host_id}: {result!r}"
            for line in result:  # each load starts from a fresh queue
                assert f"enqueued={RELOAD_CYCLES} " in line, f"{host_id}: {line}"


class TestKmodDemo:
    @pytest_asyncio.fixture(autouse=True, scope="class")
    @classmethod
    async def _modules(cls):
        cls._hosts = list(all_hosts(pattern=_HOSTS))
        await require_kernel_release(_DEFINITION, cls._hosts)
        # The clean-up is in place before the first install: a setup that fails after one host
        # loaded its modules must still leave both hosts without them.
        try:
            failed = {
                h: r
                for h, r in (await do_for_all_hosts(_install, pattern=_HOSTS)).items()
                if isinstance(r, BaseException)
            }
            if failed:
                raise RuntimeError(f"module install failed on: {failed}")

            async def run_common(host: UnixHost) -> str:
                last = ""
                for command in COMMON:
                    last = await _ctl(host, command)
                return last

            # Run once per host, here rather than in a test: the ONLY mixes below
            # assume the queue state (and the "limit 4" cap) this leaves behind,
            # so it must precede both of them regardless of pytest-randomly's
            # chosen order for the test methods in this class.
            cls._common_lines = await do_for_all_hosts(run_common, pattern=_HOSTS)
            failed = {h: r for h, r in cls._common_lines.items() if isinstance(r, BaseException)}
            if failed:
                raise RuntimeError(f"common mix failed on: {failed}")
            yield
        finally:
            await _settle_all()

    @pytest.mark.integration
    async def test_common_mix(self) -> None:
        for host_id, line in self._common_lines.items():
            assert "enqueued=6 dropped=1 drained=6 sum=15 err=0" in line, f"{host_id}: {line}"

    @pytest.mark.integration
    async def test_test1_mix_and_a_mid_suite_dump(self) -> None:
        host = next(h for h in self._hosts if h.id == _FIRST)
        for command in TEST1_FILL:
            await _ctl(host, command)
        assert "err=-22" in await _ctl(host, TEST1_ERRORS[0])  # bogus -> -EINVAL
        assert "err=-34" in await _ctl(host, TEST1_ERRORS[1])  # limit 999 -> -ERANGE
        await _ctl(host, TEST1_EXIT_ENQUEUE)
        dumped = await host.run(f"sh -c {shlex.quote(f'echo 1 > {DUMP}')}", sudo=True)
        assert dumped.is_ok, dumped.only.output

    @pytest.mark.integration
    async def test_test2_stop_marker_and_limit(self) -> None:
        host = next(h for h in self._hosts if h.id == _SECOND)
        line = ""
        for command in TEST2_FILL:
            line = await _ctl(host, command)
        assert "len=0 cap=2" in line, line
        assert "err=0" in line, line
        line = await _ctl(host, TEST2_EXIT_ENQUEUE)
        assert "len=1 cap=2" in line, line
        assert "err=0" in line, line
