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

from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any

from typing_extensions import override

if TYPE_CHECKING:
    from ..connections import ConnectionManager

from ...result import CommandResult, Result
from ...utils import Status
from .base import BaseFileTransfer, chmod_command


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

    async def _warmup_for_transfer(self, file_count: int, *, concurrency: bool) -> None:
        """Probe strategies and pre-open exec sessions for the upcoming transfer — all concurrently.

        *concurrency* is the transfer's own resolved answer, the one its
        files run under. The warm-up must follow it, not the run's setting:
        warm-ups run one after another each return their session to the pool
        before the next starts, so they all warm the same one, and a transfer
        that then moves its files together finds the rest cold.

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
        from ...fan_out import fan_out  # at the call: only a run that fans out loads it

        await fan_out(tasks, return_exceptions=True, concurrency=concurrency)
