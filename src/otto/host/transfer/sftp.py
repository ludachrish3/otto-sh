"""SFTP file transfer backend for UnixHost.

``otto.host.transfer.registry`` registers it as ``sftp``, by reference.

THE ONE GAPPED SURFACE OTTO DOES NOT PRE-CHECK, and the absence is a decision
rather than an omission. ``sftp-transfer`` in
:data:`~otto.host.userland.GAPS` is ``measured-broken`` like ``scp-transfer``
beside it, and the two are wired completely differently:
:func:`~otto.host.transfer.scp.refuse_if_scp_is_absent` declines before opening
a connection, while :func:`open_sftp_or_attribute` below opens the subsystem,
lets it fail, and translates the failure.

The reason is that there is nothing here to ask. Whether a device serves sftp
is a property of its SSH SERVER's subsystem configuration, and every fact otto
could read instead answers wrongly in the expensive direction: ``sftp-server``
is not on ``PATH`` even on a healthy Debian host, its absolute path differs
across distros and is compiled into dropbear rather than configured, and the
daemon is not the authority either -- packaged dropbear serves sftp perfectly
well on a machine that provides the binary. A pre-check built on any of them
refuses hosts that work, which is the one mistake the gap registry is ordered
to avoid. The definitive test is opening the subsystem, and that is the
operation.
"""

from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from asyncssh import SFTPClient

    from ..connections import ConnectionManager
    from ..options import SftpOptions

import logging

from typing_extensions import final, override

from ...result import CommandResult, Result
from ...utils import Status
from ..userland import refuse_if_gapped
from .base import (
    DEFAULT_SESSION_TRANSFER_LIMIT,
    ProgressGranularity,
    TransferContext,
    TransferProgressFactory,
    resolve_concurrency_limit,
)
from .progress import _make_sftp_progress
from .unix_base import UnixFileTransfer

_logger = logging.getLogger(__name__)


async def open_sftp_or_attribute(
    connections: "ConnectionManager", *, host: str = "", attempted: str = ""
) -> "SFTPClient":
    """Open the SFTP subsystem, or fail in the gap registry's words instead of asyncssh's.

    **The gap registry's sixth product call site, and the first that does not
    prevent anything.** Every other consumer of
    :func:`~otto.host.userland.refuse_if_gapped` decides in advance that a
    device cannot do the thing and declines before emitting it. This one cannot:
    see the module docstring for why no pre-check exists that does not refuse
    working hosts. So the subsystem is opened, and what the registry supplies is
    the SENTENCE the caller gets when it does not start.

    WHAT AN OPERATOR GOT BEFORE THIS EXISTED, measured on 2026-08-14 against the
    since-retired rig -- a BusyBox root served over dropbear:
    ``asyncssh.sftp.SFTPConnectionLost: 0 bytes read on a total of 4 expected
    bytes``, out of ``UnixHost.put``, in 22ms. Prompt, residue-free and
    correctly not blamed on any file -- and naming nothing an operator can act
    on. It does not say sftp, it does not say the device, and
    it reads like a truncated connection, so the diagnosis it invites is that
    the link is unreliable. What it costs is a debugging session on a host whose
    fix is one line of lab config.

    WHY IT IS SAFE TO ATTRIBUTE, which is the whole argument for doing this
    after the fact rather than before. This arm runs only when the subsystem has
    ALREADY failed to start, so there is no host it can turn away: a device with
    an sftp-server serves the handshake, this function returns the client, and
    nothing here is reached. The ``busybox`` profile lists ``sftp`` in
    ``valid_transfers`` deliberately for exactly that device, and this guard
    keys on nothing about the profile, the ``os_type`` or the userland.

    WHAT IT CATCHES, AND WHAT IT DELIBERATELY DOES NOT. Only
    :exc:`~asyncssh.sftp.SFTPConnectionLost`, which is what asyncssh raises when
    the subsystem channel opens and then closes before the SFTP version
    exchange -- the measured shape, produced by dropbear execing an
    ``sftp-server`` that is not there (exit 127) and equally by one that is not
    executable (exit 126).

    :exc:`~asyncssh.misc.ChannelOpenError` is NOT caught, and that is the
    interesting half. It is the other way an sftp session fails to start --
    measured 2026-08-14 against an in-process asyncssh server that refuses the
    session, giving ``asyncssh.misc.ChannelOpenError: Session refused`` -- and
    it is also exactly what an sshd at its ``MaxSessions`` ceiling answers, on
    any host, sftp-server or not. Attributing it to a missing subsystem would
    reintroduce the false-absent mistake in message form: an operator whose
    device serves sftp fine would be told their userland cannot. So the narrower
    catch is the honest one, and a device whose daemon refuses the session
    keeps getting asyncssh's error.

    THE TABLE STILL DECIDES. The verdict and the message come from
    :func:`~otto.host.userland.refuse_if_gapped`, so downgrading the record to
    ``untested`` does not merely soften this -- it puts asyncssh's own exception
    back in the caller's hands, unwrapped, via the bare ``raise`` below. That is
    the same downgrade behaviour every other consumer has, and it is what makes
    the record the authority here rather than this function.

    Args:
        connections: the host's manager, whose ``sftp()`` opens (and caches) the
            client.
        host: the host id, for the message. Decoration only.
        attempted: what the caller was doing, for the message. Decoration only.

    Returns:
        The live :class:`~asyncssh.SFTPClient`, on any host whose subsystem
        starts.

    Raises:
        ~otto.host.errors.UnsupportedOnUserlandError: the subsystem closed
            before the SFTP handshake and ``sftp-transfer`` is declared
            measured-broken. It is raised from inside the ``except`` block, so
            asyncssh's own exception stays attached as ``__context__`` and the
            traceback prints both -- the record's sentence for the operator, the
            byte count underneath it for whoever has to read asyncssh.
        asyncssh.sftp.SFTPConnectionLost: the same failure, re-raised untouched,
            when the record does not refuse.
    """
    # DEFERRED, and not for speed. `tests/unit/host/test_lazy_network_imports.py`
    # holds asyncssh out of the import graph that merely DISCOVERING host classes
    # walks -- it is a runtime dependency, and this module is imported by the
    # transfer registry on every `otto --help`. A module-level import of
    # asyncssh reds that guard. By the time control is here the library is
    # loaded anyway: `connections.sftp()` cannot have raised this without it.
    from .._asyncssh import asyncssh

    try:
        return await connections.sftp()
    except asyncssh.sftp.SFTPConnectionLost as exc:
        refuse_if_gapped(
            "sftp-transfer",
            host=host,
            observed=(
                f"the sftp subsystem was opened and the device closed it before the SFTP "
                f"handshake{f' ({attempted})' if attempted else ''}, giving "
                f"`{type(exc).__name__}: {exc}`"
            ),
        )
        raise


# The LARGEST block otto asks asyncssh to read and write in, and therefore the
# most a progress event can advance: the declared stride. asyncssh's own default
# is `-1`, which lets the SERVER choose, so the stride would be unknowable and
# no promise could be made about it; a fixed ceiling keeps it knowable.
#
# 64 KiB, because every server otto's lab runs takes it (#455): OpenSSH's
# sftp-server and internal-sftp drop a client only past a 256 KiB message
# (`SFTP_MAX_MSG_LENGTH`, sftp-common.h, unchanged from 7.4 through 9.6), serve
# reads of 64 KiB (7.4) or 255 KiB (8.6+), and from 8.6 advertise 255 KiB both
# ways through `limits@openssh.com`; asyncssh's own server advertises 4 MiB.
# BusyBox ships no sftp server, and dropbear serves sftp only by running such
# an sftp-server binary. 16 KiB, the old value, cost 2-3x the CPU of a 100 MB
# transfer on loopback.
#
# The ceiling is not what every transfer uses: `_sftp_block_size` takes the
# smaller of it and what the session says the server accepts. A server that
# states no limits keeps asyncssh's 16 KiB safe size, because the SFTP draft
# promises only 34000-byte packets and an unnamed device may hold to that.
_SFTP_BLOCK_SIZE = 65536


def _sftp_block_size(server_limit: int) -> int:
    """Answer the block one transfer direction uses: the ceiling, or less if the server says so.

    *server_limit* is the session's ``max_read_len`` for a get or
    ``max_write_len`` for a put, from asyncssh's public ``SFTPClient.limits``:
    the server's ``limits@openssh.com`` answer, or asyncssh's 16 KiB safe default
    when the server sends none. Never above :data:`_SFTP_BLOCK_SIZE`, so a
    transfer cannot step past the stride the backend declares.
    """
    return min(_SFTP_BLOCK_SIZE, server_limit)


@final
class SftpFileTransfer(UnixFileTransfer):
    """SFTP file transfer backend for UnixHost.

    Inherits ``put_files`` / ``get_files`` from
    :class:`~otto.host.transfer.base.BaseFileTransfer` and unix scaffolding
    (``_connections``, ``_exec_cmd``, ``_warmup_for_transfer``) from
    :class:`~otto.host.transfer.unix_base.UnixFileTransfer`; hands one
    ``sftp_conn.put``/``get`` call per file to the base dispatcher, bounded by
    ``sftp_options.max_concurrent_transfers``.
    """

    host_families = frozenset({"unix"})

    # True by CONSTRUCTION rather than by observation: this declaration and the
    # two `block_size=` arguments `_get_files_sftp` / `_put_files_sftp` hand to
    # asyncssh all read ONE module constant, so they cannot drift.
    #
    # The calls read `_SFTP_BLOCK_SIZE` rather than this attribute,
    # and that is a TYPE constraint, not a style choice: a `ProgressGranularity`
    # arm is `int | None` because a `None` arm is legal for backends that emit one
    # event at completion, and asyncssh declares `block_size: int`. Reading the
    # declaration at the call site hands it an `int | None` and fails typecheck.
    # The calls go through `_sftp_block_size`, which never exceeds the constant,
    # so a transfer steps at most the declared stride; it steps exactly it on a
    # server that accepts it. `test_sftp_hands_its_declared_stride_to_asyncssh`
    # and its neighbours in tests/unit/host/test_transfer_registry.py assert the
    # kwarg against this declaration, so the agreement is measured rather than
    # assumed.
    progress_granularity = ProgressGranularity(
        put=_SFTP_BLOCK_SIZE,
        get=_SFTP_BLOCK_SIZE,
        note=(
            f"at most {_SFTP_BLOCK_SIZE}; less on a server whose `limits@openssh.com` "
            "answer is smaller, and 16384 on one that sends none (asyncssh's safe size)"
        ),
    )

    def __init__(
        self,
        connections: "ConnectionManager",
        name: str,
        exec_cmd: Callable[..., Coroutine[Any, Any, CommandResult]],
        # Keyword-only from here: `sftp_options` was inserted ahead of
        # `max_filename_len`, which would silently move the fourth positional
        # of an exported class. Nothing in-tree passes these positionally.
        *,
        sftp_options: "SftpOptions | None" = None,
        max_filename_len: int = 255,
    ) -> None:
        from ..options import SftpOptions

        super().__init__(
            connections=connections,
            name=name,
            exec_cmd=exec_cmd,
            max_filename_len=max_filename_len,
        )
        self._sftp_options = SftpOptions() if sftp_options is None else sftp_options
        self._max_concurrent_transfers = resolve_concurrency_limit(
            self._sftp_options.max_concurrent_transfers,
            derived=DEFAULT_SESSION_TRANSFER_LIMIT,
            option="sftp_options.max_concurrent_transfers",
        )

    @property
    @override
    def concurrency_limit(self) -> int:
        return self._max_concurrent_transfers

    @override
    @classmethod
    def create(cls, ctx: TransferContext) -> "SftpFileTransfer":
        """Build the backend from *ctx*, rejecting what this protocol cannot do without.

        Two fields are required and ``userland`` deliberately is not: nothing
        here reads a probe, because this surface has no fact to probe for -- see
        :func:`~otto.host.transfer.sftp.open_sftp_or_attribute`.

        The annotation is the live class rather than the quoted name, and it is
        not interchangeable: the API reference renders this
        method under ``nitpicky``, where the quoted form arrived as a bare
        ``TransferContext`` that resolved to no target and failed the ``-W``
        build. The class is imported at runtime here anyway, so evaluating it
        costs nothing.
        """
        if ctx.connections is None:
            raise ValueError(
                "SftpFileTransfer requires a connections manager on the transfer context"
            )
        if ctx.exec_cmd is None:
            raise ValueError("SftpFileTransfer requires exec_cmd on the transfer context")
        return cls(
            connections=ctx.connections,
            name=ctx.host_name,
            exec_cmd=ctx.exec_cmd,
            sftp_options=ctx.sftp_options,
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
        sftp_conn = await open_sftp_or_attribute(
            self._connections, host=self._name, attempted=f"GET {len(src_files)} file(s)"
        )
        return await self._get_files_sftp(
            sftp_conn, src_files, dest_dir, progress_factory, concurrent=concurrent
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
        sftp_conn = await open_sftp_or_attribute(
            self._connections, host=self._name, attempted=f"PUT {len(src_files)} file(s)"
        )
        return await self._put_files_sftp(
            sftp_conn, src_files, dest_dir, progress_factory, concurrent=concurrent
        )

    async def _get_files_sftp(
        self,
        sftp_conn: "SFTPClient",
        src_files: list[Path],
        dest_dir: Path,
        progress_factory: TransferProgressFactory | None = None,
        *,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        async def _get_one(src: Path) -> Result:
            _progress = (
                _make_sftp_progress(progress_factory()) if progress_factory is not None else None
            )
            _logger.debug(f"{self._name}: SFTP get {src} -> {dest_dir}")
            await sftp_conn.get(
                str(src),
                str(dest_dir / src.name),
                progress_handler=_progress,
                block_size=_sftp_block_size(sftp_conn.limits.max_read_len),
            )
            return Result(status=Status.Success, value=dest_dir / src.name)

        return await self.dispatch_per_file(src_files, transfer_one=_get_one, concurrent=concurrent)

    async def _put_files_sftp(
        self,
        sftp_conn: "SFTPClient",
        src_files: list[Path],
        dest_dir: Path,
        progress_factory: TransferProgressFactory | None = None,
        *,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        async def _put_one(src: Path) -> Result:
            _progress = (
                _make_sftp_progress(progress_factory()) if progress_factory is not None else None
            )
            _logger.debug(f"{self._name}: SFTP put {src} -> {dest_dir}")
            await sftp_conn.put(
                str(src),
                str(dest_dir / src.name),
                progress_handler=_progress,
                block_size=_sftp_block_size(sftp_conn.limits.max_write_len),
            )
            return Result(status=Status.Success, value=dest_dir / src.name)

        return await self.dispatch_per_file(src_files, transfer_one=_put_one, concurrent=concurrent)
