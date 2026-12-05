"""``BaseHost.install`` / ``uninstall`` run the wave runner over one host (#1612, task 3).

One real ``BaseHost`` subclass with fake products; the host's own check, stage
and per-product steps run, only the products record.
"""

import pytest

from otto.host.host import BaseHost
from otto.host.product import Product
from otto.host.toolchain import Toolchain
from otto.result import Result
from otto.utils import Status

pytestmark = pytest.mark.asyncio


class _P(Product):
    def __init__(self, name, order, log, *, installed=False, raises=None):
        self.name = name
        self.install_order = order
        self.owner = None
        self.log = log
        self.installed = installed
        self.raises = raises

    async def stage(self, host):
        self.log.append(f"stage:{self.name}")
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return self.installed

    async def is_current(self, host):
        return True

    async def install(self, host):
        self.log.append(f"install:{self.name}")
        if self.raises:
            raise self.raises
        return Result(status=Status.Success)

    async def uninstall(self, host):
        self.log.append(f"uninstall:{self.name}")
        if self.raises:
            raise self.raises
        return Result(status=Status.Success)


class _Host(BaseHost):
    def __init__(self, products):
        self.id = "h1"
        self.products = list(products)
        self.dev_tools = []
        self.debug_log_globs = []
        self.toolchain = Toolchain()
        self.lines: list[str] = []

    def _log_command(self, text, *a, **k):
        self.lines.append(text)

    async def _exec_one(self, *a, **k):  # pragma: no cover
        raise AssertionError("contacted the host")

    async def get(self, *a, **k):  # pragma: no cover
        raise NotImplementedError

    async def put(self, *a, **k):  # pragma: no cover
        raise NotImplementedError


def _three(log, **kw):
    return [_P("a", 1, log), _P("b", 0, log), _P("c", 0, log)]


async def test_host_install_orders_waves():
    """spec goal 3: stage everything, then waves by install_order, declaration order inside."""
    log: list[str] = []
    result = await _Host(_three(log)).install()
    assert result.is_ok
    assert log == [
        "stage:a", "stage:b", "stage:c",
        "install:b", "install:c", "install:a",
    ]  # fmt: skip


async def test_host_uninstall_reverse():
    """spec goal 7: uninstall runs highest order first, reverse declaration order in a wave."""
    log: list[str] = []
    result = await _Host(_three(log)).uninstall(get_product_logs=False, get_debug_logs=False)
    assert result.is_ok
    assert log == ["uninstall:a", "uninstall:c", "uninstall:b"]


async def test_host_install_stage_only_unchanged():
    """spec goal 3: stage_only stops after the stage layer."""
    log: list[str] = []
    result = await _Host(_three(log)).install(stage_only=True)
    assert result.is_ok
    assert log == ["stage:a", "stage:b", "stage:c"]


async def test_host_install_skips_current():
    """spec goal 3: a current installed product is passed over, with the skip line kept."""
    log: list[str] = []
    products = [_P("a", 0, log, installed=True), _P("b", 0, log)]
    host = _Host(products)
    assert (await host.install()).is_ok
    assert log == ["stage:b", "install:b"]
    assert "a: skipped — already installed" in host.lines


async def test_host_install_product_exception_is_error_result():
    """spec goal 6: a product's exception comes back as an Error result, not raised."""
    log: list[str] = []
    products = [_P("a", 0, log, raises=RuntimeError("boom")), _P("b", 1, log)]
    result = await _Host(products).install()
    assert result.status is Status.Error
    assert "install:b" not in log


async def test_host_install_probe_exception_is_error_result():
    """spec goal 6: a probe exception during install is the host's Error result."""
    log: list[str] = []
    p = _P("a", 0, log)

    async def probe(host):
        raise RuntimeError("probe")

    p.is_installed = probe  # type: ignore[method-assign]
    result = await _Host([p]).install()
    assert result.status is Status.Error
    assert log == []


async def test_host_uninstall_product_exception_is_error_result_and_best_effort():
    """spec goal 6: an uninstall exception is an Error result; the rest still run."""
    log: list[str] = []
    products = [_P("a", 0, log), _P("b", 0, log, raises=RuntimeError("x"))]
    result = await _Host(products).uninstall(get_product_logs=False, get_debug_logs=False)
    assert result.status is Status.Error
    assert log == ["uninstall:b", "uninstall:a"]
