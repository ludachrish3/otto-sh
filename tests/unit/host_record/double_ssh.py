"""The ssh double: ``asyncssh.connect``, the connection and its processes.

Patched on the ``asyncssh`` module, beneath otto's one wrapper for it, so
otto's own connect code runs. A connection is let in only with the password
the world accepts for that account over ssh; each channel is a
:class:`~._shell.Shell` as that account.
"""

import asyncio
import posixpath
import sys
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ._files import DeniedError, Files, IsDirectoryError, MissingError, Who
from ._install import Patch
from ._ledger import Ledger
from ._record import GET, PUT, Recorder, carries, register_steps
from ._shell import Shell
from ._world import World
from .su_model import account_shell_refusal


class _Stdout:
    """A channel's output, read as asyncssh's stream is (bytes, ``b""`` at end of file)."""

    def __init__(self, shell: Shell) -> None:
        self.shell = shell
        self.ready = asyncio.Event()
        shell.on_output = self.ready.set

    async def read(self, n: int = -1) -> bytes:
        while True:
            out = self.shell.read_available()
            if out:
                return out
            if self.shell.ended:
                return b""
            self.ready.clear()
            await self.ready.wait()

    def __getattr__(self, name: str) -> Any:
        raise self.shell.ledger.fault("ssh stdout", f"{name} is not modelled")


CLOSED_FOR_SENDING = "Channel not open for sending"
"""asyncssh's ``SSHChannel.write`` on a channel not open for sending raises
``BrokenPipeError`` with this message; a read there returns ``b""`` (end of file)."""


class _Stdin:
    def __init__(self, process: "_Process") -> None:
        self.process = process

    def write(self, data: bytes | str) -> None:
        """Type into the shell; on a closed channel, what asyncssh's writer raises."""
        shell = self.process.shell
        with self.process.recorder.ledger.guarded("ssh write", (BrokenPipeError,)):
            if shell.ended:
                self.process.recorder.step("channel-write-refused", channel=shell.channel)
                raise BrokenPipeError(CLOSED_FOR_SENDING)
            shell.write(data.decode() if isinstance(data, bytes) else data)

    def close(self) -> None:
        pass

    def __getattr__(self, name: str) -> Any:
        raise self.process.recorder.ledger.fault("ssh stdin", f"{name} is not modelled")


class _Process:
    """One channel: a shell as the connection's account."""

    def __init__(self, shell: Shell, recorder: Recorder) -> None:
        self.shell = shell
        self.recorder = recorder
        self.stdin = _Stdin(self)
        self.stdout = _Stdout(shell)
        self.stderr = self.stdout

    @property
    def exit_status(self) -> int | None:
        """asyncssh's ``exit_status``: the status the far side sent, ``None`` when none came.

        Only a shell that exited sends one; a channel otto closed, or one the
        harness cut off, has none, as a real channel that closes without an
        exit-status message does.
        """
        return self.shell.exit_status if self.shell.ended_by == "shell" else None

    @property
    def returncode(self) -> int | None:
        """asyncssh's ``returncode``: the exit status (no exit signal is modelled)."""
        return self.exit_status

    def close(self) -> None:
        with self.recorder.ledger.guarded("ssh channel close"):
            self._close()

    def _close(self) -> None:
        if not self.shell.ended:
            self.recorder.step("channel-close", channel=self.shell.channel)
        self.shell.end()

    def send_signal(self, signal: object) -> None:
        self.recorder.step("channel-signal", channel=self.shell.channel, signal=str(signal))

    def get_extra_info(self, name: str, default: object = None) -> object:
        raise self.recorder.ledger.fault("ssh channel", f"get_extra_info({name!r}) is not modelled")

    async def wait_closed(self) -> None:
        """Modelled: every shutdown completes at once, so no timeout of otto's is waited out."""

    def __getattr__(self, name: str) -> Any:
        raise self.recorder.ledger.fault("ssh channel", f"{name} is not modelled")


class _Completed:
    """asyncssh's ``SSHCompletedProcess`` of a command that printed nothing and exited 0."""

    exit_status = 0
    returncode = 0
    stdout = ""
    stderr = ""


class _Connection:
    """One ssh connection, as *account*."""

    _transport = None
    """Modelled: no asyncio transport stands under the connection for otto's teardown to close."""

    def __init__(self, double: "SshDouble", number: int, account: str) -> None:
        self.double = double
        self.number = number
        self.account = account
        self.channels = 0
        self.closed = False
        self.lost = False
        """The far end is gone: every channel is ended and no new one opens."""
        self.shells: list[Shell] = []
        """The shells opened on this connection: closing it ends them."""

    def lose(self) -> None:
        """The far end died: each channel ends as the host's doing, and the connection is
        gone for any later work, which needs a fresh one."""
        self.lost = True
        for shell in self.shells:
            shell.lost = True
            shell._end("host")

    def _raise_lost(self) -> None:
        """Raise what asyncssh raises for work on a connection whose far end is gone."""
        if self.lost:
            (lost,) = _connection_lost()
            raise lost("the connection is gone")

    async def create_process(self, *args: Any, **kwargs: Any) -> _Process:
        with self.double.ledger.guarded("ssh create_process", _connection_lost()):
            return self._create_process(*args, **kwargs)

    def _create_process(self, *args: Any, **kwargs: Any) -> _Process:
        double = self.double
        if self.closed:
            raise double.ledger.fault("ssh", "a channel opened on a closed connection")
        self._raise_lost()
        allowed = {"command", "term_type", "term_size", "request_pty", "stderr", "encoding"}
        unknown = sorted(set(kwargs) - allowed)
        if unknown or len(args) > 1 or (args and "command" in kwargs):
            # Both forms at once is asyncssh's TypeError (command given twice): a fault here.
            raise double.ledger.fault("ssh", f"create_process with {args!r} {unknown!r}")
        if "command" in kwargs:
            # asyncssh passes it to create_session(command=...): a string, or () / None for
            # the login shell, as the positional form.
            command = kwargs.pop("command")
            if command not in ((), None) and not isinstance(command, str):
                raise double.ledger.fault("ssh", f"create_process command {command!r}")
            args = (command,) if isinstance(command, str) else ()
        self.channels += 1
        channel = f"c{self.number}.ch{self.channels}"
        terminal = "term_type" in kwargs and kwargs.get("request_pty") is not False
        size: dict[str, object] = {}
        if "term_size" in kwargs:
            # asyncssh: (width, height) in characters, optionally with (width, height) in pixels.
            given = kwargs["term_size"]
            if not (
                isinstance(given, tuple)
                and len(given) in (2, 4)
                and all(isinstance(n, int) for n in given)
            ):
                raise double.ledger.fault("ssh", f"create_process term_size {given!r}")
            size["term_size"] = list(given)
        double.recorder.step("channel-open", channel=channel, terminal=terminal, **size)
        shell = Shell(
            double.world, double.recorder, double.ledger, user=self.account, channel=channel
        )
        shell.terminal = terminal
        shell.connection = self
        self.shells.append(shell)
        refused = account_shell_refusal(
            shell, self.account, double.world.accounts[self.account].shell
        )
        if refused is not None:
            # sshd runs the account's shell: one that refuses the session ends the channel.
            shell.print(refused[0])
            shell.program_exited(refused[1])
            return _Process(shell, double.recorder)
        if args:
            shell.open_with(str(args[0]))  # $SHELL -c: never interactive, terminal or not
        elif terminal:
            shell.start_interactive()
        return _Process(shell, double.recorder)

    async def run(self, *args: Any, **kwargs: Any) -> Any:
        """Only otto's marked stop runs here: it ends each shell its token names.

        On a connection that is gone it raises what asyncssh raises for a lost one.
        """
        from otto.host.process_stop import SESSION_MARK, reap_marked_command

        self._raise_lost()
        command = args[0] if len(args) == 1 and isinstance(args[0], str) else ""
        token = command.rsplit(" ", 1)[-1]
        if not command or command != reap_marked_command(SESSION_MARK, token):
            raise self.double.ledger.fault("ssh", f"conn.run({args!r}) is not modelled")
        if set(kwargs) - {"check", "request_pty"}:
            raise self.double.ledger.fault("ssh", f"conn.run with {sorted(kwargs)!r}")
        for shell in self.shells:
            if shell.session_mark == token and not shell.ended:
                shell.end()
        return _Completed()

    async def start_sftp_client(self, *args: Any, **kwargs: Any) -> Any:
        with self.double.ledger.guarded("ssh start_sftp_client", _connection_lost()):
            self._raise_lost()
            return start_sftp_client(self, *args, **kwargs)

    async def open_connection(self, *args: Any, **kwargs: Any) -> Any:
        answers = (*_channel_open_error(), *_connection_lost())
        with self.double.ledger.guarded("ssh open_connection", answers):
            self._raise_lost()
            return open_connection(self, *args, **kwargs)

    def get_extra_info(self, name: str, default: object = None) -> object:
        if name not in EXTRA_INFO:
            raise self.double.ledger.fault("ssh", f"get_extra_info({name!r}) is not modelled")
        return EXTRA_INFO[name]

    def __getattr__(self, name: str) -> Any:
        raise self.double.ledger.fault("ssh", f"connection.{name} is not modelled")

    def close(self) -> None:
        with self.double.ledger.guarded("ssh close"):
            self._close()

    def _close(self) -> None:
        if not self.closed:
            self.closed = True
            for shell in self.shells:
                if not shell.ended:
                    shell.end()
            self.double.recorder.step("ssh-close", channel=f"c{self.number}")

    def abort(self) -> None:
        self.close()

    async def wait_closed(self) -> None:
        """Modelled: every shutdown completes at once, so no timeout of otto's is waited out."""

    def is_closed(self) -> bool:
        return self.closed or self.lost


EXTRA_INFO: dict[str, object] = {
    "server_version": "SSH-2.0-model",
    "send_cipher": "model",
    "recv_cipher": "model",
    "send_mac": "model",
    "recv_mac": "model",
    "send_compression": "none",
    "recv_compression": "none",
    "socket": None,
}
"""What the connection answers ``get_extra_info`` with; any other name is a fault."""

CONNECT_OPTIONS = frozenset(
    {
        "username",
        "tunnel",
        "port",
        "passphrase",
        "client_factory",
        "known_hosts",
        "host_key_alias",
        "server_host_key_algs",
    }
)
"""Connect options otto passes that do not bear on who the work is done as; any other faults.

``username`` and the password are read into the step; ``tunnel`` faults when set.
"""


class SshDouble:
    """Every ssh connection of one call."""

    def __init__(self, world: World, recorder: Recorder, ledger: Ledger) -> None:
        self.world = world
        self.recorder = recorder
        self.ledger = ledger
        self.attempts = 0

    async def connect(self, host: str, *, password: str | None = None, **kwargs: Any) -> Any:
        from otto.host._asyncssh import asyncssh

        with self.ledger.guarded("ssh connect", (asyncssh.PermissionDenied,)):
            return self._connect(host, password=password, **kwargs)

    def _connect(self, host: str, *, password: str | None = None, **kwargs: Any) -> Any:
        from otto.host._asyncssh import asyncssh

        account = kwargs.get("username")
        if not self.world.is_dialled_at(host):
            raise self.ledger.fault(
                "ssh", f"a connect to {host!r}, not the host's address {self.world.address!r}"
            )
        self.attempts += 1
        number = self.attempts
        channel = f"c{number}"
        credential = self.recorder.credential_of(password)
        if not isinstance(account, str):
            raise self.ledger.fault("ssh", f"a connect with no username: {sorted(kwargs)!r}")
        unknown = sorted(set(kwargs) - CONNECT_OPTIONS)
        if unknown:
            raise self.ledger.fault("ssh", f"connect options not modelled: {unknown!r}")
        if kwargs.get("tunnel") is not None:
            raise self.ledger.fault("ssh", "a tunnelled connect is not modelled")
        by = self.world.login_by(account, "ssh", password)
        if by is None:
            self.recorder.step(
                "ssh-refused", channel=channel, account=account, credential=credential
            )
            raise asyncssh.PermissionDenied("permission denied")
        self.recorder.step(
            "ssh-connect",
            channel=channel,
            account=account,
            credential=credential,
            by=by,
            tunnel=False,
        )
        return _Connection(self, number, account)

    async def scp(self, srcpaths: Any, dstpath: Any = None, **kwargs: Any) -> None:
        """``asyncssh.scp``: one transfer as the connection's account (see :func:`scp`)."""
        from otto.host._asyncssh import asyncssh

        with self.ledger.guarded("asyncssh.scp", (asyncssh.SFTPError,)):
            scp(self, srcpaths, dstpath, **kwargs)


def patches(world: World, recorder: Recorder, ledger: Ledger) -> list[Patch]:
    """Replace ``asyncssh.connect`` for the duration of ``installed()``."""
    from otto.host._asyncssh import asyncssh

    double = SshDouble(world, recorder, ledger)
    register_transfer_steps()
    return [
        Patch(asyncssh, "connect", double.connect),
        Patch(asyncssh, "scp", double.scp),
        Patch(sys.modules[__name__], "_CURRENT", double),
    ]


# --- transfers: the sftp client, ``asyncssh.scp`` and ``open_connection`` ---
#
# Each transfer reads and writes the file model as the account the connection
# logged in as: what lands is owned as the file model says, never as otto meant.
# The local side is real files in the call's own directory.

_CURRENT: "SshDouble | None" = None
"""The double of the call being made, patched in by :func:`patches` while installed: a
transfer recipe receives the host, not the world, and reads the world's file model through
:func:`current` to check what landed."""

SESSION_UMASK = 0o022
"""The umask of what sshd starts for a session (scp's sink, the sftp server).

Answer not verified: sshd's own umask on the modelled host; 022 is the shell model's too.
"""

SCP_OPTIONS = frozenset({"preserve", "recurse", "block_size", "progress_handler"})
"""The ``asyncssh.scp`` keywords otto passes (``ScpOptions._kwargs`` and a progress handler)."""

SFTP_OPTIONS = frozenset({"block_size", "progress_handler"})
"""The ``SFTPClient.put``/``get`` keywords otto passes; any other is a fault."""

SCP_REASONS = {
    MissingError: "No such file or directory",
    DeniedError: "Permission denied",
    IsDirectoryError: "Is a directory",
}
"""OpenSSH ``scp``'s ``strerror`` text for each refusal of the file model (observed locally:
``scp -t``/``scp -f`` print ``\\x01scp: <path>: <reason>``)."""


def register_transfer_steps() -> None:
    """The steps the transfer doubles record."""
    register_steps("scp", "sftp-open", "sftp-put", "sftp-get", "sftp-close", "ssh-forward")


def current() -> "SshDouble":
    """The ssh double of the call being made."""
    if _CURRENT is None:
        raise Ledger().fault("ssh", "no call is being made: there is no ssh double")
    return _CURRENT


def _connection_lost() -> tuple[type[BaseException], ...]:
    from otto.host._asyncssh import asyncssh

    return (asyncssh.ConnectionLost,)


def _channel_open_error() -> tuple[type[BaseException], ...]:
    from otto.host._asyncssh import asyncssh

    return (asyncssh.ChannelOpenError,)


def _remote(double: "SshDouble", account: str, path: str) -> str:
    """*path* as the session resolves it: a relative path is under the account's home."""
    if path.startswith("/"):
        return path
    home = double.world.accounts[account].home
    return home if path in ("", ".") else posixpath.join(home, path)


def _is_dir(files: Files, who: Who, path: str) -> bool:
    """``stat`` as *who*: a path it may not reach is not a directory to it."""
    try:
        return files.stat(who, path).kind == "d"
    except (MissingError, DeniedError):
        return False


def _open_channel(conn: _Connection) -> str:
    if conn.closed:
        raise conn.double.ledger.fault("ssh", "a transfer on a closed connection")
    conn.channels += 1
    return f"c{conn.number}.ch{conn.channels}"


def _local_file(double: "SshDouble", path: object) -> Path:
    local = Path(str(path))
    if not local.is_file():
        raise double.ledger.fault("ssh", f"a transfer of a local {local.name!r} that is no file")
    return local


def _progress(handler: Any, src: str, dst: str, size: int) -> None:
    """One call of asyncssh's progress handler: the whole file is one block of otto's size."""
    if handler is not None:
        handler(src.encode(), dst.encode(), size, size)


def _is_conn_path(value: object) -> bool:
    return isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], _Connection)


def scp(double: "SshDouble", srcpaths: Any, dstpath: Any = None, **kwargs: Any) -> None:
    """``asyncssh.scp``: a put (local path to ``(conn, path)``) or a get (the other way).

    asyncssh runs ``scp -t`` or ``scp -f`` on the connection
    (``asyncssh.scp._start_remote``) and raises the far ``scp``'s refusal as
    ``SFTPFailure`` with the reason it sent (``_SCPHandler.await_response``):
    ``scp: <path>: <strerror>``. A refused read is raised before the local
    file is opened (``_SCPSink._recv_files``), so
    nothing is written locally.
    """
    unknown = sorted(set(kwargs) - SCP_OPTIONS)
    if unknown:
        raise double.ledger.fault("ssh", f"asyncssh.scp options not modelled: {unknown!r}")
    if kwargs.get("preserve"):
        raise double.ledger.fault("ssh", "asyncssh.scp with preserve=True is not modelled")
    recurse = bool(kwargs.get("recurse", False))
    progress = kwargs.get("progress_handler")
    if isinstance(srcpaths, (str, Path)) and _is_conn_path(dstpath):
        conn, path = dstpath
        _scp_put(double, _local_file(double, srcpaths), conn, str(path), recurse, progress)
    elif _is_conn_path(srcpaths) and isinstance(dstpath, (str, Path)):
        conn, path = srcpaths
        _scp_get(double, conn, str(path), Path(dstpath), recurse, progress)
    else:
        raise double.ledger.fault("ssh", "an asyncssh.scp of a shape otto does not use")


def _scp_refused(exc: BaseException, typed: str) -> BaseException:
    from otto.host._asyncssh import asyncssh

    return asyncssh.SFTPFailure(f"scp: {typed}: {SCP_REASONS[type(exc)]}")


def _scp_step(
    double: "SshDouble",
    conn: _Connection,
    channel: str,
    command: str,
    answer: str,
    path: str,
    direction: str,
) -> None:
    double.recorder.step(
        "scp",
        channel=channel,
        command=command,
        answer=answer,
        **carries(path, direction),
        **{"as": conn.account},
    )


def _scp_put(
    double: "SshDouble", local: Path, conn: _Connection, typed: str, recurse: bool, progress: Any
) -> None:
    """``scp -t [-r] <path>``: a file named as the source's in a directory there, else at it.

    Observed locally (OpenSSH ``scp -t``): a new file gets the sent mode less
    the umask; a file already there keeps its owner and mode and is truncated.
    """
    channel = _open_channel(conn)
    command = f"scp -t {'-r ' if recurse else ''}{typed}"
    files, who = double.world.files, double.world.accounts[conn.account].who
    data = local.read_bytes()
    sent_mode = local.stat().st_mode & 0o7777
    target = _remote(double, conn.account, typed)
    into = _is_dir(files, who, target)
    landing = posixpath.join(target, local.name) if into else target
    named = posixpath.join(typed, local.name) if into else typed
    try:
        files.stat(who, landing)
        existed = True
    except (MissingError, DeniedError):
        existed = False
    try:
        # The sink opens O_WRONLY|O_CREAT (strace of `scp -t`): fs.protected_regular applies.
        files.write(who, landing, data, umask=SESSION_UMASK, creat=True)
        if not existed:
            files.chmod(who, landing, sent_mode & ~SESSION_UMASK)
    except (MissingError, DeniedError, IsDirectoryError) as exc:
        refused = _scp_refused(exc, named)
        _scp_step(double, conn, channel, command, str(refused), typed, PUT)
        raise refused from None
    _scp_step(double, conn, channel, command, "ok", typed, PUT)
    _progress(progress, str(local), named, len(data))


def _scp_get(
    double: "SshDouble", conn: _Connection, typed: str, into: Path, recurse: bool, progress: Any
) -> None:
    """``scp -f [-r] <path>``: the source's bytes into the local directory, or nothing."""
    channel = _open_channel(conn)
    command = f"scp -f {'-r ' if recurse else ''}{typed}"
    files, who = double.world.files, double.world.accounts[conn.account].who
    source = _remote(double, conn.account, typed)
    try:
        node = files.stat(who, source)
        if node.kind == "d":
            raise double.ledger.fault("ssh", f"an scp get of the directory {typed!r}")
        data = files.read(who, source)
    except (MissingError, DeniedError) as exc:
        refused = _scp_refused(exc, typed)
        _scp_step(double, conn, channel, command, str(refused), typed, GET)
        raise refused from None
    _scp_step(double, conn, channel, command, "ok", typed, GET)
    local = into / posixpath.basename(source) if into.is_dir() else into
    local.write_bytes(data)
    _progress(progress, typed, local.name, len(data))


def _sftp_refused(exc: BaseException) -> BaseException:
    """The sftp server's status for a refusal of the file model, as asyncssh raises it.

    OpenSSH ``sftp-server`` answers ``ENOENT`` with ``SSH2_FX_NO_SUCH_FILE``
    and ``EACCES`` with ``SSH2_FX_PERMISSION_DENIED``, each with its message
    (``No such file``, ``Permission denied``: strings of the local
    ``/usr/lib/openssh/sftp-server``); asyncssh raises ``SFTPNoSuchFile`` and
    ``SFTPPermissionDenied`` for those codes (``asyncssh.sftp`` maps them to those
    classes). EISDIR has no status of its own in protocol version 3, so it
    is ``SSH2_FX_FAILURE``, ``Failure``, raised as ``SFTPFailure``
    (``asyncssh.sftp.SFTPFailure``). Answer not verified: the errno-to-status
    mapping (OpenSSH ``sftp-server.c`` ``errno_to_portable``) is not read
    from source on this machine.
    """
    from otto.host._asyncssh import asyncssh

    if isinstance(exc, MissingError):
        return asyncssh.SFTPNoSuchFile("No such file")
    if isinstance(exc, IsDirectoryError):
        return asyncssh.SFTPFailure("Failure")
    return asyncssh.SFTPPermissionDenied("Permission denied")


class _SftpClient:
    """asyncssh's ``SFTPClient`` on one connection: ``put``, ``get`` and ``exit`` only."""

    def __init__(self, conn: _Connection, channel: str) -> None:
        self.conn = conn
        self.double = conn.double
        self.channel = channel
        self.exited = False

    @property
    def limits(self) -> Any:
        """``SFTPClient.limits``: what OpenSSH's sftp-server answers ``limits@openssh.com``.

        256 KiB packets and 255 KiB reads and writes (``SFTP_MAX_MSG_LENGTH`` and
        ``SFTP_MAX_READ_LENGTH``, sftp-common.h / sftp-server.c, 8.6 and later).
        Answer not verified: the open-handle count, which a transfer never reads.
        """
        from otto.host._asyncssh import asyncssh

        return asyncssh.SFTPLimits(262144, 261120, 261120, 0)

    def _options(self, kwargs: dict[str, Any]) -> Any:
        unknown = sorted(set(kwargs) - SFTP_OPTIONS)
        if unknown:
            raise self.double.ledger.fault("sftp", f"options not modelled: {unknown!r}")
        if self.exited or self.conn.closed:
            raise self.double.ledger.fault("sftp", "a transfer on a closed sftp client")
        self.conn._raise_lost()
        return kwargs.get("progress_handler")

    def _step(self, name: str, path: str, answer: str) -> None:
        direction = PUT if name == "sftp-put" else GET
        self.double.recorder.step(
            name,
            channel=self.channel,
            path=path,
            answer=answer,
            **carries(path, direction),
            **{"as": self.conn.account},
        )

    async def put(self, localpaths: Any, remotepath: Any = None, **kwargs: Any) -> None:
        from otto.host._asyncssh import asyncssh

        with self.double.ledger.guarded("sftp put", (asyncssh.SFTPError, *_connection_lost())):
            self._put(localpaths, remotepath, **kwargs)

    def _put(self, localpaths: Any, remotepath: Any = None, **kwargs: Any) -> None:
        """``SFTPClient.put`` of one file (``asyncssh.sftp.SFTPClient.put``).

        The remote file is opened ``wb`` with no attributes
        (``_SFTPFileCopier.run``): a new file gets the server's default
        mode less its umask, an existing one keeps its owner and mode.
        Answer not verified: OpenSSH ``sftp-server``'s default mode (0666).
        """
        progress = self._options(kwargs)
        double, account = self.double, self.conn.account
        local = _local_file(double, localpaths)
        typed = str(remotepath)
        files, who = double.world.files, double.world.accounts[account].who
        target = _remote(double, account, typed)
        if _is_dir(files, who, target):
            target = posixpath.join(target, local.name)
        data = local.read_bytes()
        try:
            # asyncssh opens ``wb``: FXF_WRITE|FXF_CREAT|FXF_TRUNC
            # (``asyncssh.sftp._mode_to_pflags``). Answer
            # not verified: that sftp-server opens FXF_CREAT as O_CREAT (``flags_from_portable``
            # in OpenSSH's sftp-server.c, not on this machine), so fs.protected_regular applies.
            files.write(who, target, data, umask=SESSION_UMASK, creat=True)
        except (MissingError, DeniedError, IsDirectoryError) as exc:
            refused = _sftp_refused(exc)
            self._step("sftp-put", typed, str(refused))
            raise refused from None
        self._step("sftp-put", typed, "ok")
        _progress(progress, str(local), typed, len(data))

    async def get(self, remotepaths: Any, localpath: Any = None, **kwargs: Any) -> None:
        from otto.host._asyncssh import asyncssh

        with self.double.ledger.guarded("sftp get", (asyncssh.SFTPError, *_connection_lost())):
            self._get(remotepaths, localpath, **kwargs)

    def _get(self, remotepaths: Any, localpath: Any = None, **kwargs: Any) -> None:
        """``SFTPClient.get`` of one file.

        The source is ``lstat``-ed, then opened ``rb``, before the local file
        is opened (``_SFTPFileCopier.run``): a refused read writes
        nothing locally. A directory without ``recurse`` is ``SFTPFailure``
        ``<path> is a directory`` on protocol version 3 (``SFTPClient._copy``).
        """
        from otto.host._asyncssh import asyncssh

        progress = self._options(kwargs)
        double, account = self.double, self.conn.account
        typed = str(remotepaths)
        files, who = double.world.files, double.world.accounts[account].who
        source = _remote(double, account, typed)
        try:
            if files.stat(who, source).kind == "d":
                refused: BaseException = asyncssh.SFTPFailure(f"{typed} is a directory")
                self._step("sftp-get", typed, str(refused))
                raise refused
            data = files.read(who, source)
        except (MissingError, DeniedError) as exc:
            refused = _sftp_refused(exc)
            self._step("sftp-get", typed, str(refused))
            raise refused from None
        self._step("sftp-get", typed, "ok")
        local = Path(str(localpath))
        if local.is_dir():
            local = local / posixpath.basename(source)
        local.write_bytes(data)
        _progress(progress, typed, local.name, len(data))

    def exit(self) -> None:
        with self.double.ledger.guarded("sftp exit"):
            if not self.exited:
                self.exited = True
                self.double.recorder.step("sftp-close", channel=self.channel)

    async def wait_closed(self) -> None:
        """Modelled: every shutdown completes at once, so no timeout of otto's is waited out."""

    def __getattr__(self, name: str) -> Any:
        raise self.double.ledger.fault("sftp", f"SFTPClient.{name} is not modelled")


def start_sftp_client(conn: _Connection, *args: Any, **kwargs: Any) -> _SftpClient:
    """``SSHClientConnection.start_sftp_client``.

    otto passes only ``SftpOptions._kwargs()``, empty unless ``env`` or
    ``send_env`` is set; neither is modelled.
    """
    if args or kwargs:
        raise conn.double.ledger.fault(
            "sftp", f"start_sftp_client with {args!r} {sorted(kwargs)!r}"
        )
    channel = _open_channel(conn)
    conn.double.recorder.step("sftp-open", channel=channel, **{"as": conn.account})
    return _SftpClient(conn, channel)


_FORWARDS: "weakref.WeakKeyDictionary[SshDouble, dict[tuple[str, int], Callable[[], Any]]]" = (
    weakref.WeakKeyDictionary()
)
"""The servers a double reaches through ``open_connection``, by (host, port): a tunnelled
ftp data connection (``connections.TunneledFtpClient``) goes through it, and the ftp double
registers its server here with :func:`serve_forward`. Empty until that double exists."""


def serve_forward(double: "SshDouble", host: str, port: int, opener: "Callable[[], Any]") -> None:
    """Let *double*'s connections reach *host*:*port*: *opener* answers with (reader, writer)."""
    _FORWARDS.setdefault(double, {})[(host, port)] = opener


def open_connection(conn: _Connection, *args: Any, **kwargs: Any) -> Any:
    """``SSHClientConnection.open_connection(host, port)``.

    Answered only for a server a double registered with :func:`serve_forward`;
    anything else is a fault. asyncssh's refusal (``ChannelOpenError``) is
    passed through as an answer but not produced: no scenario has a forward
    the far end refuses.
    """
    double = conn.double
    if kwargs or len(args) != 2 or not isinstance(args[1], int):
        raise double.ledger.fault("ssh", f"open_connection with {args!r} {sorted(kwargs)!r}")
    host, port = str(args[0]), args[1]
    channel = _open_channel(conn)
    double.recorder.step("ssh-forward", channel=channel, to=f"{host}:{port}")
    opener = _FORWARDS.get(double, {}).get((host, port))
    if opener is None:
        raise double.ledger.fault("ssh", f"no server is modelled at {host}:{port}")
    return opener()
