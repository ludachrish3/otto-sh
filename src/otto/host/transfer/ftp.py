"""FTP file transfer backend for UnixHost.

``otto.host.transfer.registry`` registers it as ``ftp``, by reference.
"""

import asyncio
import os
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import aioftp

    from ..connections import ConnectionManager

import logging

from typing_extensions import final, override

from ...cancel_safe import result_within
from ...result import CommandResult, Result
from ...utils import Status
from .base import (
    ProgressGranularity,
    TransferContext,
    TransferProgressFactory,
)
from .shell import staged_temp_name
from .unix_base import UnixFileTransfer, guarded_open

_logger = logging.getLogger(__name__)

# aioftp's own block size, mirrored rather than imported. Both directions use it:
# PUT reads `f.read(aioftp.DEFAULT_BLOCK_SIZE)` per `stream.write`, and
# GET's `stream.iter_by_block()` defaults to `count=DEFAULT_BLOCK_SIZE`.
# `aioftp` is imported LAZILY inside the transfer methods, and host-class
# discovery must never load it (a row in tests/unit/test_import_contracts.py),
# so reading the constant at class-body time would pull the package into every
# `otto host` invocation. The pin
# against the real constant lives in the unit tests instead
# (`test_transfer_registry.py::test_the_ftp_stride_is_aioftps_own_block_size`).
_FTP_BLOCK_SIZE = 8192


# The replies after which nothing more can be asked on the connection.
_SESSION_OVER = frozenset({"421", "530"})


def _keeps_session(exc: BaseException) -> bool:
    """Whether *exc* is a reply read to its end that leaves the ftp session usable.

    Some of aioftp's status errors are not. ``421`` says the server is closing
    the control connection, and ``530`` that it holds nobody logged in on it, so
    every later command would be refused too. And a reply of several lines whose
    last code is not its first is abandoned where the codes part, with the rest
    of it unread: that error expects the first line's own code, where one for a
    complete reply expects what the command asked for. Every command otto writes
    asks for a class (``1xx``, ``2xx``), which no line carries; for those aioftp
    writes (``TYPE``, ``EPSV``, ``PASV``) a refusal of several lines cannot be
    told apart, and counts as unread.
    """
    import aioftp

    if not isinstance(exc, aioftp.StatusCodeError):
        return False
    if any(code in _SESSION_OVER for code in exc.received_codes):
        return False
    return len(exc.info) == 1 or all(code.endswith("xx") for code in exc.expected_codes)


async def _ftp_size(ftp_conn: "aioftp.Client", path: str) -> int:
    """Return remote file size via the SIZE command, or 0 if the server gives none.

    Only a complete answer counts as "none": a refusal, or text that is not a
    number. A failure to read the answer (a socket timeout, a lost connection,
    a line that is too long or does not decode) is raised, since the next
    command would read what is left of it as its own.

    Avoids `aioftp.Client.stat()`, whose MLST→LIST fallback leaks a passive
    StreamWriter on servers that 500 MLSD (e.g. vsftpd).
    """
    import aioftp

    try:
        _code, info = await ftp_conn.command(f"SIZE {path}", "2xx")
    except aioftp.StatusCodeError as exc:
        if _keeps_session(exc):
            return 0
        raise
    try:
        return int(info[0])
    except ValueError:
        return 0


# How long a refused transfer waits for its data connection to finish closing.
_FTP_DATA_CLOSE_WAIT = 1.0


async def _open_transfer_stream(
    ftp_conn: "aioftp.Client", command: str
) -> "aioftp.DataConnectionThrottleStreamIO":
    """Open the data connection, send ``command`` (STOR/RETR), return the stream.

    Mirrors aioftp 0.28's ``Client.get_stream`` step for step (passive
    connection of type ``I``, the command expecting ``1xx``, the same stream
    class over the client's throttle and socket timeout; ``upload_stream`` and
    ``download_stream`` are that function with a fixed command) with the one
    thing it lacks: ``get_stream`` opens the data connection BEFORE sending the
    command, so a refused STOR/RETR raises with the connection already open and
    unreferenced, and only the garbage collector closes it (a ``ResourceWarning``
    that pytest escalates into the next test's failure). aioftp offers no option
    or public sequence that closes it. Here any exception, cancellation
    included, closes the data writer first, the way aioftp closes its own
    (``writer.close()``), then waits a bounded time for it to finish. Delete
    this when aioftp's ``get_stream`` closes its connection on a refused command.
    """
    import aioftp

    reader, writer = await ftp_conn.get_passive_connection("I")
    try:
        await ftp_conn.command(command, "1xx")
        return aioftp.DataConnectionThrottleStreamIO(
            ftp_conn,
            reader,
            writer,
            throttles={"_": ftp_conn.throttle},
            timeout=ftp_conn.socket_timeout,
        )
    except BaseException:
        writer.close()
        with suppress(Exception):
            await result_within(writer.wait_closed(), _FTP_DATA_CLOSE_WAIT)
        raise


@contextmanager
def _name_refusal(what: str) -> Generator[None, None, None]:
    """Re-raise a server refusal as an ``OSError`` that says what was refused.

    The server's status line names no path, so ``what`` supplies the words in
    front of it. The dispatcher already prefixes every per-file failure with the
    source path, so a get's ``what`` does not repeat it; a put's names the
    destination, which the dispatcher does not print.
    """
    import aioftp

    try:
        yield
    except aioftp.StatusCodeError as exc:
        raise OSError(f"{what}: {exc}") from exc


@contextmanager
def _moving_blocks() -> Generator[None, None, None]:
    """Keep a status error raised while blocks move from passing for the server's answer.

    The server's answer to the transfer is read after the last block. One raised
    before it comes from elsewhere (a progress handler using aioftp itself), and
    the answer is still unread.
    """
    import aioftp

    try:
        yield
    except aioftp.StatusCodeError as exc:
        raise OSError(f"the transfer broke off while moving blocks: {exc}") from exc


class _CallConnection:
    """The ftp connection one put or get call moves its files over, one file at a time.

    Made when the call starts, so it belongs to that generation of the
    manager's connections: once they are closed, no later file of the call opens
    a new one.
    """

    def __init__(self, connections: "ConnectionManager", lock: asyncio.Lock) -> None:
        self._connections = connections
        self._lock = lock
        self._generation = connections._generation  # noqa: SLF001 — intra-package access to the manager's generation
        self._lost: Exception | None = None

    async def open(self) -> None:
        """Connect before any file is tried.

        The way scp and sftp do: a failure to connect is a failure of the whole
        transfer, not of one file, and it must reach the caller as the exception
        it is. Raised for a file it would land in the dispatcher's per-file
        `except Exception` and be reported as N file errors with no way to raise.
        """
        await self._connections.ftp()

    @asynccontextmanager
    async def turn(self) -> "AsyncGenerator[aioftp.Client, None]":
        """Hold the lock for one file and hand it the client.

        The same client as the file before it, unless a transfer broke off and
        abandoned that one (``_FtpFileTransfer._exchange``): then a new one. A
        reconnect that fails IS that file's failure, since the files before it
        have results a raise would throw away, and it is the failure of every
        later file of the call too: a host that has gone costs one connect
        timeout, not one per file left. Those files all report the reconnect,
        also one that would have failed locally (a missing source, say).
        """
        async with self._lock:
            if self._lost is not None:
                # One exception object for every later file; its traceback is
                # cleared so it does not grow by a raise per file.
                raise self._lost.with_traceback(None)
            self._connections._check_generation(generation=self._generation)  # noqa: SLF001 — intra-package access to the manager's generation
            try:
                client = await self._connections.ftp()
            except Exception as exc:
                self._lost = exc
                raise
            yield client


@final
class _FtpFileTransfer(UnixFileTransfer):
    """FTP file transfer backend for UnixHost.

    Inherits ``put_files`` / ``get_files`` from :class:`BaseFileTransfer` and
    unix scaffolding (``_connections``, ``_exec_cmd``, ``_warmup_for_transfer``)
    from :class:`UnixFileTransfer`; implements ``run_put`` / ``run_get``
    directly for the FTP protocol.
    """

    host_families = frozenset({"unix"})

    authenticates = True

    progress_granularity = ProgressGranularity(put=_FTP_BLOCK_SIZE, get=_FTP_BLOCK_SIZE)

    def __init__(
        self,
        connections: "ConnectionManager",
        name: str,
        exec_cmd: Callable[..., Coroutine[Any, Any, CommandResult]],
        max_filename_len: int = 255,
    ) -> None:
        super().__init__(
            connections=connections,
            name=name,
            exec_cmd=exec_cmd,
            max_filename_len=max_filename_len,
        )
        # One file at a time on the shared aioftp.Client: it has one control
        # connection with one data channel per transfer, so two STOR/RETR
        # exchanges on it would read each other's replies. The base's per-object
        # semaphore (`concurrency_limit` 1) already runs this object's files in
        # turn, overlapping calls included; the lock states the client's own
        # need where the client is used, whatever that limit becomes. Two
        # DIFFERENT backend objects sharing one client are covered by neither.
        self._ftp_lock = asyncio.Lock()

    @override
    @classmethod
    def create(cls, ctx: "TransferContext") -> "_FtpFileTransfer":
        if ctx.connections is None:
            raise ValueError(
                "_FtpFileTransfer requires a connections manager on the transfer context"
            )
        if ctx.exec_cmd is None:
            raise ValueError("_FtpFileTransfer requires exec_cmd on the transfer context")
        return cls(
            connections=ctx.connections,
            name=ctx.host_name,
            exec_cmd=ctx.exec_cmd,
            max_filename_len=ctx.max_filename_len,
        )

    @override
    async def run_get(
        self,
        src_files: list[Path],
        dest_dir: Path,
        *,
        progress_factory: TransferProgressFactory | None,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        return await self._get_files_ftp(
            src_files, dest_dir, progress_factory, concurrent=concurrent
        )

    @override
    async def run_put(
        self,
        src_files: list[Path],
        dest_dir: Path,
        *,
        progress_factory: TransferProgressFactory | None,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        return await self._put_files_ftp(
            src_files, dest_dir, progress_factory, concurrent=concurrent
        )

    @contextmanager
    def _exchange(self, ftp_conn: "aioftp.Client", refusal: str) -> Generator[None, None, None]:
        """Hold one file's commands and stream; abandon the connection if they break off.

        aioftp reads a command's reply, and a transfer's final one, only when
        nothing interrupts it. An exception from the exchange (a cancellation, a
        local read or write failing while blocks move, a socket timeout) can
        leave a reply unread, and every later command on that connection would
        then read the reply of the one before it. Reading it here would need an
        await inside a cancellation, and a server that answers an ABOR, so the
        connection is replaced instead, whenever it can be out of step: a login
        is the price of the few cases where it is not.

        A refused transfer and a final reply that is an error keep the
        connection where the reply leaves the session usable
        (:func:`_keeps_session`). Every status error is re-raised
        with *refusal* in front (:func:`_name_refusal`).
        """
        with _name_refusal(refusal):
            try:
                yield
            except BaseException as exc:
                if not _keeps_session(exc):
                    self._connections.abandon_ftp(client=ftp_conn)
                raise

    async def _get_files_ftp(
        self,
        src_files: list[Path],
        dest_dir: Path,
        progress_factory: TransferProgressFactory | None = None,
        *,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        # FTP moves one file at a time: aioftp.Client uses a single control
        # connection with one data channel per transfer, so concurrent ops on
        # the same client are not supported -- `concurrency_limit` stays one,
        # and `concurrent=True` is a documented no-op here. Every file is
        # attempted whatever its siblings do; a failure is that file's entry.
        connection = _CallConnection(self._connections, self._ftp_lock)
        await connection.open()

        async def _get_one(src: Path) -> Result:
            dst = dest_dir / src.name
            _logger.debug(f"{self._name}: FTP get {src} -> {dst}")
            # One path whether or not a progress handler exists: the stream
            # calls write exactly `dst`, create no directory and do not recurse,
            # so a missing local directory or a remote directory source fails
            # this file -- creating directories is the recursive transfer's job.
            async with connection.turn() as ftp_conn:
                # EVERY local decision is made BEFORE the server is asked to start
                # the transfer: a failure after that costs the connection
                # (`_exchange`), one before it costs nothing. So the destination is
                # checked, and a temporary sibling is opened, before RETR, and the
                # bytes reach `dst` only by `Path.replace` once the transfer
                # completed.
                if dst.is_dir():
                    raise IsADirectoryError(f"cannot write {dst}: it is an existing directory")
                if not dst.parent.is_dir():
                    why = "is not a directory" if dst.parent.exists() else "does not exist"
                    raise FileNotFoundError(
                        f"cannot write {dst}: destination directory {dst.parent} {why}"
                    )
                temp = dst.parent / staged_temp_name(dst.name, self._max_filename_len)
                handler = progress_factory() if progress_factory is not None else None
                bytes_done = 0
                try:
                    with (
                        guarded_open(temp, "xb") as f,
                        self._exchange(ftp_conn, "the server refused to send it"),
                    ):
                        # Use SIZE rather than aioftp's `stat()`: stat() falls back
                        # to LIST when MLST is unsupported (e.g. vsftpd returns 500),
                        # but `Client.get_stream` opens the passive data connection
                        # *before* sending MLSD — when MLSD then 500s, the suppressed
                        # StatusCodeError leaves the data StreamWriter unreferenced.
                        # Python 3.11+ surfaces that as a ResourceWarning that pytest's
                        # unraisable plugin escalates into a test failure. Only asked
                        # for when a handler will use it.
                        total = await _ftp_size(ftp_conn, str(src)) if handler is not None else 0
                        async with await _open_transfer_stream(ftp_conn, f"RETR {src}") as stream:  # ty: ignore[invalid-context-manager]
                            with _moving_blocks():
                                async for block in stream.iter_by_block():
                                    f.write(block)
                                    bytes_done += len(block)
                                    if handler is not None:
                                        handler(str(src), str(dst), bytes_done, total)
                    temp.replace(dst)
                except BaseException:
                    self._cleanup_local_temp(temp)
                    raise
            return Result(status=Status.Success, value=dst)

        return await self.dispatch_per_file(src_files, transfer_one=_get_one, concurrent=concurrent)

    async def _put_files_ftp(
        self,
        src_files: list[Path],
        dest_dir: Path,
        progress_factory: TransferProgressFactory | None = None,
        *,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        import aioftp

        # One file at a time and every file attempted, as in _get_files_ftp.
        connection = _CallConnection(self._connections, self._ftp_lock)
        await connection.open()

        async def _put_one(src: Path) -> Result:
            dst = dest_dir / src.name
            _logger.debug(f"{self._name}: FTP put {src} -> {dst}")
            # The one path runs with or without a progress handler, for the
            # reason given in _get_files_ftp.
            async with connection.turn() as ftp_conn:
                handler = progress_factory() if progress_factory is not None else None
                bytes_done = 0
                # The source is opened BEFORE STOR: STOR has already created or
                # truncated the remote file when it is accepted, and a failure
                # after it costs the connection (`_exchange`).
                with guarded_open(src, "rb") as f:
                    total = os.fstat(f.fileno()).st_size if handler is not None else 0
                    with self._exchange(ftp_conn, f"cannot write {dst}"):
                        async with await _open_transfer_stream(ftp_conn, f"STOR {dst}") as stream:  # ty: ignore[invalid-context-manager]
                            with _moving_blocks():
                                while True:
                                    block = f.read(aioftp.DEFAULT_BLOCK_SIZE)
                                    if not block:
                                        break
                                    await stream.write(block)
                                    bytes_done += len(block)
                                    if handler is not None:
                                        handler(str(src), str(dst), bytes_done, total)
            return Result(status=Status.Success, value=dst)

        return await self.dispatch_per_file(src_files, transfer_one=_put_one, concurrent=concurrent)
