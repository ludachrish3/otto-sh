"""The per-product host steps: the seam a host class specialises (#1612).

``install_product`` and ``uninstall_product`` call the product's verb with the
host, log the outcome line, and return the product's result whole.
"""

import logging

import pytest

from otto.host.local_host import LocalHost
from otto.host.product import Product
from otto.result import Result
from otto.utils import Status


class _Product(Product):
    def __init__(self, name, **results):
        self.name = name
        self.results = results
        self.seen: list[tuple[str, object]] = []

    async def stage(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return False

    async def install(self, host):
        self.seen.append(("install", host))
        return self.results.get("install", Result(status=Status.Success))

    async def uninstall(self, host):
        self.seen.append(("uninstall", host))
        return self.results.get("uninstall", Result(status=Status.Success))


def _lines(caplog) -> list[tuple[int, str]]:
    return [
        (r.levelno, r.getMessage().split("| ", 1)[1])
        for r in caplog.records
        if r.name == "otto.host.host"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step", "verb", "done"),
    [
        ("install_product", "install", "installed"),
        ("uninstall_product", "uninstall", "uninstalled"),
    ],
)
async def test_step_calls_verb_logs_and_returns_result_whole(caplog, step, verb, done):
    host = LocalHost()
    ok = _Product("a")
    with caplog.at_level(logging.INFO, logger="otto.host.host"):
        result = await getattr(host, step)(ok)
    assert result.status is Status.Success
    assert ok.seen == [(verb, host)]
    assert _lines(caplog) == [(logging.INFO, f"a: {done}")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step", "verb"), [("install_product", "install"), ("uninstall_product", "uninstall")]
)
async def test_step_returns_failure_whole_and_logs_it(caplog, step, verb):
    host = LocalHost()
    bad = Result(status=Status.Failed, msg="boom")
    product = _Product("a", **{verb: bad})
    with caplog.at_level(logging.INFO, logger="otto.host.host"):
        result = await getattr(host, step)(product)
    assert result is bad
    assert _lines(caplog) == [(logging.WARNING, "a: failed — boom")]
