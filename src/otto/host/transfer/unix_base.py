"""Shared unix scaffolding for SSH/Telnet-based file transfer backends.

:class:`UnixFileTransfer` holds the common ``__init__`` fields (connections,
exec_cmd), the :meth:`_warmup_for_transfer` helper, and a no-op default
:meth:`prepare`.  Protocol-specific subclasses
(:class:`~otto.host.transfer.ScpFileTransfer`,
:class:`~otto.host.transfer.SftpFileTransfer`,
the ``"ftp"`` kind's backend,
:class:`~otto.host.transfer.NcFileTransfer`) inherit from this and override
:meth:`prepare` when they need a real probe.
"""

import asyncio
import logging
from collections.abc import Callable, Coroutine, Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Literal

from typing_extensions import override

if TYPE_CHECKING:
    from ..connections import ConnectionManager

from ...result import CommandResult, Result
from ...utils import Status
from .base import BaseFileTransfer, chmod_command

_logger = logging.getLogger(__name__)


@contextmanager
def guarded_open(path: Path, mode: Literal["rb", "wb", "xb"]) -> Generator[BinaryIO, None, None]:
    """Open a transfer's local file; close it without hiding what is already raised.

    NOT ``with path.open(...)``, and the difference is a cancellation:
    ``close()`` can raise (a written file is FLUSHED by it: ENOSPC, EIO; a
    network filesystem can fail either way), and a ``with`` block raises that
    from its ``__exit__`` while an exception is already in flight, REPLACING
    it: an interrupted transfer reported as a failed one. So the normal close
    raises (a flush failure IS the transfer's error) and the close while
    unwinding is best-effort.
    """
    f = path.open(mode)
    try:
        yield f
        f.close()
    finally:
        # Idempotent: on the normal path the close above already ran and this
        # one is a no-op (a `close()` that raises still closes the file), so
        # this only ever does anything while unwinding.
        with suppress(OSError):
            f.close()


class UnixFileTransfer(BaseFileTransfer):
    """Common unix scaffolding shared by all SSH/Telnet transfer backends.

    Stores the two mandatory unix fields (``_connections``, ``_exec_cmd``),
    provides ``_warmup_for_transfer`` (concurrent strategy-probe + pool
    warming), and supplies a no-op :meth:`prepare` that subclasses override
    when they need a real probe.
    """

    host_families = frozenset({"unix"})

    supports_mode = True
    """Every unix backend ends with the file on a posix filesystem reachable
    through the host's shell, so one ``chmod`` serves scp, sftp, ftp and nc
    alike."""

    def __init__(
        self,
        *,
        connections: "ConnectionManager",
        name: str,
        exec_cmd: Callable[..., Coroutine[Any, Any, CommandResult]],
        max_filename_len: int = 255,
    ) -> None:
        super().__init__(name=name, max_filename_len=max_filename_len)
        self._connections = connections
        self._exec_cmd = exec_cmd

    def _cleanup_local_temp(self, temp: Path) -> None:
        """Best-effort removal of a get's staged LOCAL temp after any failed step.

        Fire-and-forget: the file this belongs to has already failed, and there
        is nothing more informative to report by raising a second time.
        ``Path.unlink(missing_ok=True)`` covers "never created".

        Used after a failure and after a cancellation alike, by every get that
        stages its file. This method does not await, so a cancellation cannot
        land inside it: there is no window for a second
        Ctrl+C to tear, no detached task to strand, and nothing for a timeout to
        bound. It cannot swallow or replace a cancellation either: the
        ``except`` below is ``OSError``, and ``CancelledError`` is not one.
        """
        try:
            temp.unlink(missing_ok=True)
        except OSError as e:
            _logger.debug(f"{self._name}: cleanup of local temp {temp} failed (ignored): {e}")

    async def prepare(self) -> None:
        """No-op default — subclasses override to run a strategy probe."""
        return

    @override
    async def apply_mode(self, dest_paths: list[Path], *, mode: int) -> Result:
        """Chmod the transferred files in one batched command over the host shell.

        Uses the same ``exec_cmd`` seam the backends already hold, so the cost
        is a single extra round trip regardless of file count.
        """
        result = await self._exec_cmd(chmod_command(mode=mode, paths=dest_paths))
        if result.status.is_ok:
            return Result(status=Status.Success)
        return Result(
            status=Status.Error,
            msg=result.output or f"chmod exited {result.retcode}",
        )

    async def _warmup_for_transfer(self, file_count: int) -> None:
        """Probe strategies and pre-open exec sessions for the upcoming transfer — all concurrently.

        Without this, the first transfer on a cold telnet host pays its
        handshakes serially: strategy-probe → (per-file) exec-session-open.
        By firing them together we collapse wall-clock cost from ~N
        handshakes to ~max(handshakes).

        ``file_count`` is the sessions the caller will actually spend AT
        ONCE, not one per file: that many are pre-opened on telnet so each
        concurrent ``nc -l`` can pull a warm session from the pool. A caller
        whose fan-out is capped, or which was asked not to fan out at all,
        passes the smaller number — warming past what can be in flight buys
        nothing and costs a real login handshake each.  On ssh the exec pool
        keeps one idle session, so sessions warmed past it would be closed
        again: each listener opens its own, and only :meth:`prepare` runs here.

        Safe to call multiple times; :meth:`prepare` is idempotent and
        extra ``_exec_cmd('true')`` calls are cheap on warm sessions.
        """
        tasks: list[Coroutine[Any, Any, Any]] = [self.prepare()]
        if self._connections.term == "telnet":
            tasks.extend(self._exec_cmd("true") for _ in range(max(file_count, 1)))
        await asyncio.gather(*tasks, return_exceptions=True)
