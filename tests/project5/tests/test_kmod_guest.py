"""The demo driven on an old-kernel kmodcov guest through the kmod products.

Run by the kmodcov conformance suite (tests/e2e/cov/test_kmodcov_conformance_e2e.py)
in a lab that holds test1 and one booted guest. Every command goes through the
demo's ``cmd`` parameter, which needs no debugfs. The products are installed
(the demo loads otto_kmodcov on demand), the mix runs, and teardown uninstalls
the products and unloads the library, so the exit routine's dump is what the
post-run fetch collects. The guests log in as root: nothing here runs sudo.
"""

import re
import shlex

import pytest
import pytest_asyncio

from otto.fleet import all_hosts, do_for_all_hosts
from otto.host.unix_host import UnixHost

CMD = "/sys/module/otto_kmod_demo/parameters/cmd"
_GUESTS = re.compile(r"kg\d+-\d+-qemu")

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


async def _cmd(host: UnixHost, command: str) -> None:
    result = await host.run(f"echo {shlex.quote(command)} > {CMD}")
    if not result.is_ok:
        raise RuntimeError(f"{host.id}: `{command}` failed: {result.only.output}")


async def _install(host: UnixHost) -> None:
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
        failed = {
            h: r
            for h, r in (await do_for_all_hosts(_install, pattern=_GUESTS)).items()
            if isinstance(r, BaseException)
        }
        if failed:
            raise RuntimeError(f"module install failed on: {failed}")
        yield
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
            for command in MIX:
                await _cmd(host, command)

        results = await do_for_all_hosts(mix, pattern=_GUESTS)
        for host_id, result in results.items():
            assert not isinstance(result, BaseException), f"{host_id}: {result!r}"
