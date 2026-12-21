"""The demo driven on an old-kernel kmodcov guest through the kmod products.

Run by the kmodcov conformance suite (tests/e2e/cov/test_kmodcov_conformance_e2e.py)
in a lab that holds test1 and one booted guest. Every command goes through the
demo's ``cmd`` parameter, which needs no debugfs. The products are installed
(the demo loads otto_kmodcov on demand), the mix runs, and teardown uninstalls
the products and unloads the library, so the exit routine's dump is what the
post-run fetch collects. The guests log in as root: nothing here runs sudo.

On a kernel-gcov twin (``kg54-64-gcov-qemu``) the one product that matches is
the demo built for the kernel's own gcov (the coverage-method comparison's
overlay declares it). debugfs is mounted first, the kernel's counters cleared
through its global reset file, the product installed, and the mix run
(``install_steps``); debugfs stays mounted after the uninstall, since the post-run fetch reads
the kernel's gcov tree there, and the comparison unmounts it after its report.

``OTTO_KMODCOV_METHODS_PHASE`` selects the coverage-method comparison's longer
workload, one phase per ``otto test --cov`` run, each fetched by that run:
``first`` installs and runs the mix, leaving the module loaded; ``after_reset``
runs the second sequence, still loaded, on counters the first run's after-fetch
clean reset; ``final`` uninstalls, so the fetch reads the counters at unload. Unset,
the one run installs, runs the mix and uninstalls, as the conformance suite and
test1/test2 always have.
"""

import os
import re
import shlex

import pytest
import pytest_asyncio

from otto.fleet import all_hosts, do_for_all_hosts
from otto.host.unix_host import UnixHost

CMD = "/sys/module/otto_kmod_demo/parameters/cmd"
_GUESTS = re.compile(r"kg\d+-\d+(?:-gcov|-plain)?-qemu")
_TWINS = re.compile(r"kg\d+-\d+-gcov-qemu")
DEBUGFS = "/sys/kernel/debug"

MIX = [
    "limit 3",
    "enqueue 1",
    "enqueue 2",
    "enqueue 3",
    "enqueue 4",
    "enqueue 5",
    "enqueue 6",
    "drain",
]
"""Six enqueues into a queue of three (three refused full), then one drain."""

SECOND = ["limit 2", "enqueue 7", "drain"]
"""After the first fetch: one enqueue into the emptied queue, then one drain."""

PHASES = ("first", "after_reset", "final")


def phase_steps(phase: str) -> "tuple[bool, list[str], bool]":
    """``(install, steps, uninstall)`` for *phase*; the empty phase is the one-run mix."""
    plan = {
        "": (True, list(MIX), True),
        "first": (True, list(MIX), False),
        "after_reset": (False, list(SECOND), False),
        "final": (False, [], True),
    }
    if phase not in plan:
        raise ValueError(f"OTTO_KMODCOV_METHODS_PHASE is one of {', '.join(PHASES)}, not {phase!r}")
    return plan[phase]


PHASE = os.environ.get("OTTO_KMODCOV_METHODS_PHASE", "")


async def _cmd(host: UnixHost, command: str) -> None:
    result = await host.run(f"echo {shlex.quote(command)} > {CMD}")
    if not result.is_ok:
        raise RuntimeError(f"{host.id}: `{command}` failed: {result.only.output}")


async def _mount_debugfs(host: UnixHost) -> None:
    result = await host.run(
        f"grep -q ' {DEBUGFS} debugfs ' /proc/mounts || mount -t debugfs none {DEBUGFS}"
    )
    if not result.is_ok:
        raise RuntimeError(f"{host.id}: mounting debugfs failed: {result.only.output}")


GCOV_RESET = f"{DEBUGFS}/gcov/reset"
"""The kernel gcov's global reset: there once debugfs is mounted, loaded module or not."""


def install_steps(twin: bool) -> "list[str]":
    """What installing does, in order, on a twin or on any other host.

    A twin clears the kernel's counters BEFORE the install, through the global
    reset file: debugfs is mounted only here, after the run's pre-run clean, so
    that clean cannot do it; the global reset also drops counters the kernel kept
    from an earlier, unloaded instance, and needs nothing that exists only once
    the module is loaded. No
    reset follows the load, so the init routine's counts survive into the first
    fetch, as the module method's do; the product's own reset runs in each
    run's after-fetch clean, with the module loaded until the last.
    """
    return ["mount debugfs", "clear kernel gcov", "install"] if twin else ["install"]


async def _install(host: UnixHost) -> None:
    for step in install_steps(_TWINS.fullmatch(host.id) is not None):
        if step == "mount debugfs":
            await _mount_debugfs(host)
        elif step == "clear kernel gcov":
            cleared = await host.run(f"echo 1 > {GCOV_RESET}")
            if not cleared.is_ok:
                raise RuntimeError(f"{host.id}: clearing kernel gcov failed: {cleared.only.output}")
        else:
            result = await host.install()
            if not result.is_ok:
                raise RuntimeError(f"{host.id}: installing the products failed: {result.msg}")


async def _uninstall(host: UnixHost) -> None:
    hauled = await host.get_product_logs()
    if not hauled.is_ok:
        raise RuntimeError(f"{host.id}: hauling product logs failed: {hauled.msg}")
    for product in reversed(host.products):
        result = await product.uninstall(host)
        if not result.is_ok:
            raise RuntimeError(f"{host.id}: uninstalling {product.name} failed: {result.msg}")
    removed = await host.uninstall_dev_tools()
    if not removed.is_ok:
        raise RuntimeError(f"{host.id}: unloading otto_kmodcov failed: {removed.msg}")


class TestKmodGuest:
    @pytest_asyncio.fixture(autouse=True, scope="class")
    @classmethod
    async def _modules(cls):
        hosts = list(all_hosts(pattern=_GUESTS))
        if len(hosts) != 1:
            raise RuntimeError(
                f"TestKmodGuest drives one kmodcov guest; this lab has {[h.id for h in hosts]}"
            )
        install, _steps, uninstall = phase_steps(PHASE)
        if install:
            failed = {
                h: r
                for h, r in (await do_for_all_hosts(_install, pattern=_GUESTS)).items()
                if isinstance(r, BaseException)
            }
            if failed:
                raise RuntimeError(f"module install failed on: {failed}")
        yield
        if not uninstall:
            return
        failed = {
            h: r
            for h, r in (await do_for_all_hosts(_uninstall, pattern=_GUESTS)).items()
            if isinstance(r, BaseException)
        }
        if failed:
            raise RuntimeError(f"module uninstall failed on: {failed}")

    @pytest.mark.integration
    async def test_the_mix_runs(self) -> None:
        async def mix(host: UnixHost) -> None:
            for step in phase_steps(PHASE)[1]:
                await _cmd(host, step)

        results = await do_for_all_hosts(mix, pattern=_GUESTS)
        for host_id, result in results.items():
            assert not isinstance(result, BaseException), f"{host_id}: {result!r}"
