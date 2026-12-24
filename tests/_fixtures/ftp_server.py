"""A real in-process ftp server for unit tests of the ftp transfer backend.

``aioftp.Server`` over a temporary directory on loopback, with an ephemeral
port: the replies and the sockets are the library's own, so a test that drives
otto's backend through it observes what a real server does (a refused STOR, a
final reply, a data connection) and not what a fake was written to do.
"""

import gc
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aioftp


@asynccontextmanager
async def ftp_server(root: Path) -> AsyncIterator[aioftp.Server]:
    """Serve *root* over ftp to any login, on ``server_port`` of the server yielded."""
    server = aioftp.Server(users=[aioftp.User(base_path=root)])
    await server.start("127.0.0.1", 0)
    try:
        yield server
    finally:
        await server.close()


@asynccontextmanager
async def served_ftp(root: Path) -> AsyncIterator[aioftp.Client]:
    """Serve *root* over ftp and yield a logged-in client; both are closed on exit."""
    async with ftp_server(root) as server:
        client = aioftp.Client()
        try:
            await client.connect("127.0.0.1", server.server_port)
            await client.login()
            yield client
        finally:
            client.close()


class OneFtpClient:
    """The connection-manager surface the ftp backend uses, over one client a test chose."""

    _generation = 0

    def __init__(self, client: Any) -> None:
        self._client = client
        self.abandoned: list[Any] = []

    async def ftp(self) -> Any:
        return self._client

    def abandon_ftp(self, *, client: Any) -> None:
        self.abandoned.append(client)

    def _check_generation(self, *, generation: int) -> None:
        assert generation == self._generation


def leaked_sockets(caught: list[warnings.WarningMessage]) -> list[str]:
    """Return the messages in *caught* that say a socket or transport was never closed."""
    return [
        str(w.message)
        for w in caught
        if issubclass(w.category, ResourceWarning)
        and ("socket" in str(w.message).lower() or "transport" in str(w.message).lower())
    ]


def collect_garbage() -> None:
    """Finalize what nothing references, so an unclosed socket warns now and not later."""
    for _ in range(3):
        gc.collect()
