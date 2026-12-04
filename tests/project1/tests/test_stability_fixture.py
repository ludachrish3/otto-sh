"""Tests that exercise class-scoped async fixture survival across
stability iterations using real SSH connections.

These tests catch the bug where stability iterations tear down and
rebuild class-scoped fixtures, causing SSH connections (which cache
event loop references internally) to fail with "Future attached to a
different loop" on subsequent iterations.

The class-scoped fixture establishes an SSH connection to a real host
once.  Each test iteration reuses that connection.  If the stability
implementation incorrectly tears down the fixture between iterations,
the connection breaks.

Usage::

    otto test --iterations 3 TestStabilityFixture
"""

import logging
from typing import ClassVar

import pytest
import pytest_asyncio
from project1_common.options import ProjectOptions

from otto.host.unix_host import UnixHost
from otto.lab import all_hosts
from otto.utils import Status

logger = logging.getLogger(__name__)


class TestStabilityFixture:
    """Verify SSH connections survive across stability iterations."""

    _host: ClassVar[UnixHost]

    @pytest_asyncio.fixture(autouse=True, scope="class")
    @classmethod
    async def _establish_connection(cls):
        """Open an SSH connection to the first host and keep it for all iterations.

        A classmethod on the run's session loop (no ``loop_scope`` pin) — the
        connection it opens is bound to the loop every iteration runs on.
        """
        hosts = list(all_hosts())
        assert hosts, "No hosts configured"
        host = hosts[0]

        # Run a command to force the SSH connection open
        result = await host.exec("echo stability_setup_ok", timeout=10)
        assert result.status.is_ok, f"Failed to establish connection during setup: {result.output}"

        cls._host = host
        yield

    @pytest.mark.integration
    async def test_connection_alive(self, ctx) -> None:
        """The SSH connection from class setup must still work on each iteration."""

        logger.info(f"{ctx.options(ProjectOptions)=}")

        result = await self._host.exec("echo iteration_ok", timeout=10)
        assert result.status == Status.Success, (
            f"SSH connection failed (likely torn down between iterations): {result.output}"
        )
        assert "iteration_ok" in result.output
