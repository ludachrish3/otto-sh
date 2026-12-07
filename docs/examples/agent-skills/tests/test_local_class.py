"""Setup and teardown as fixtures: one class-scoped fixture on `local`, shared by the class."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest_asyncio

from otto.host import UnixHost
from otto.lab import get_host
from otto.suite import ExpectCollector


class TestLocal:
    """Every test in the class shares one host fixture, set up once."""

    @pytest_asyncio.fixture(scope="class", autouse=True)
    @classmethod
    async def host(cls, module_dir: Path) -> AsyncIterator[UnixHost]:
        """Once per class: record that `local` answers, then hand it to the tests."""
        host = get_host("local")
        (module_dir / "ready.txt").write_text((await host.run("echo ready")).only.output)
        yield host

    async def test_shell_answers(self, host: UnixHost, expect: ExpectCollector) -> None:
        """`expect` is a soft check: the test goes on, and fails at the end if it failed."""
        expect(await host.run("true"), msg="true failed")
