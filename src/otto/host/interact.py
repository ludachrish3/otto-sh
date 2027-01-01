"""
Interactive shell bridging for remote hosts.

Every host family's ``run_login`` uses this module for ``otto host <id>
login``: an interactive SSH, telnet or console shell whose stdin/stdout are
bridged to the user's terminal and whose output is also recorded to
``session.log`` in the active output directory.

The bridge is structured around three coroutines:

- a thread-backed stdin reader (``_spawn_stdin_reader``) that pushes chunks
  onto an :class:`asyncio.Queue` so the event loop never blocks on
  ``os.read``;
- ``_pump_stdin_to_remote``, which forwards those chunks verbatim to the
  remote side, intercepting the local escape byte (``Ctrl+]``, the same
  escape character used by the classic ``telnet(1)`` binary);
- ``_pump_remote_to_stdout``, which writes remote bytes directly to
  ``fd 1`` for full terminal fidelity and also feeds them to a line buffer
  that strips ANSI escape sequences and appends clean lines to
  ``session.log``.

Only the remote-read stream is logged. The user's keystrokes reach the log
transcript naturally via the remote PTY's echo — the same trick
``script(1)`` uses — so there is no need to differentiate stdin from stdout
on a telnet connection that has no directional labelling.

Window-size changes are forwarded to the remote PTY on ``SIGWINCH``. Without
this, remote TUIs keep drawing at their original dimensions when the local
terminal is resized: SSH and telnet both need an out-of-band resize
message because the remote kernel has no link to the local terminal. A client
whose far end cannot take a size sends none.
"""

import asyncio
import contextlib
import logging
import os
import re
import signal
import sys
import threading
from collections.abc import Awaitable, Callable, Generator, Sequence
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import SecretBytes, SecretStr
from typing_extensions import override

from .._terminal import interactive_terminal_size
from ..logger.formatters import display_text
from ..logger.mode import LogMode
from ..logger.relay import host_command_prefix, host_output_prefix
from ..models.base import Cred
from ..utils import strip_escape_sequences
from .command_frame import CommandFrame
from .errors import SessionSetupError
from .exit_status import exit_status_of
from .host import DEFAULT_COMMAND_TIMEOUT
from .login_proxy import prove_landing, run_proxy
from .output_codec import OUTPUT_ENCODING, OUTPUT_ERRORS, PatternReader, ReadMatch
from .secret_wire import reveal, reveal_bytes
from .session import (
    BridgeSetup,
    HostSession,
    ShellSession,
    _PatternReaderTransport,
    _SessionProxyIO,
    identity_fold,
    write_paced,
)
from .telnet import TELNET_EOL, renew_answers, telnet_line_ends

if TYPE_CHECKING:
    from .console import ConsoleClient

logger = logging.getLogger(__name__)

_TELNET_NEWLINE = TELNET_EOL.encode()
"""The telnet bridge's line end, as the bytes its ``write_remote`` takes."""

_WriteRemote = Callable[[bytes | SecretBytes], Awaitable[None]]
"""A bridge's raw write to the remote. A password arrives as ``SecretBytes``
and is unwrapped (:func:`~otto.host.secret_wire.reveal_bytes`) only inside
the transport's own write call."""


def _secret_line(secret: SecretStr, newline: bytes) -> SecretBytes:
    """Return *secret* as the bytes of one answered line, still wrapped."""
    return SecretBytes(reveal(secret, newline.decode()).encode())


# Ctrl+] — the classic telnet(1) escape character. Single byte, no common
# shell/editor binding, leaves Ctrl+D free to act as the normal remote EOT.
_ESCAPE_BYTE = 0x1D


class _LineBuffer:
    r"""Accumulate bytes and emit completed lines through a callback.

    Carriage returns and ANSI escape sequences are stripped before
    emission so log output stays readable for sessions that touch TUIs.

    >>> emitted: list[str] = []
    >>> buf = _LineBuffer(emitted.append)
    >>> buf.feed(b"hello\nworld")
    >>> emitted
    ['hello']
    >>> buf.flush()
    >>> emitted
    ['hello', 'world']
    """

    def __init__(self, on_line: Callable[[str], None]) -> None:
        self._buf = bytearray()
        # How much of ``_buf`` is known to hold no newline: a feed searches
        # only what arrived since, so a long line is scanned once.
        self._scanned = 0
        self._on_line = on_line

    def feed(self, data: bytes) -> None:
        """Append ``data`` to the buffer and emit any completed lines."""
        self._buf.extend(data)
        while True:
            idx = self._buf.find(b"\n", self._scanned)
            if idx < 0:
                self._scanned = len(self._buf)
                return
            line = bytes(self._buf[:idx])
            del self._buf[: idx + 1]
            self._scanned = 0
            self._emit(line)

    def flush(self) -> None:
        """Emit any residual bytes as a final (unterminated) line."""
        if self._buf:
            self._emit(bytes(self._buf))
            self._buf.clear()
        self._scanned = 0

    def _emit(self, line: bytes) -> None:
        cleaned = strip_escape_sequences(line).decode(OUTPUT_ENCODING, OUTPUT_ERRORS).rstrip("\r")
        if cleaned:
            self._on_line(cleaned)


class _SessionLogFile:
    r"""Append interactive session lines to ``session.log`` in the active output dir.

    Bypasses the Python logging machinery deliberately: interactive I/O
    is not an otto-issued command, so ``_HostFilter`` and the console
    ``RichHandler`` aren't the right path for it. Writing directly to
    the file keeps the terminal clean (only raw bytes reach the user's
    stdout) while still preserving the transcript in ``session.log``.

    Each line is formatted to match the style produced by the normal
    logger's ``RichFormatter`` so a reader scanning ``session.log`` doesn't
    see two different layouts, and is shown as every sink shows it
    (:func:`~otto.logger.formatters.display_text`): each ``\r``-separated
    segment on a prefixed line of its own, plain text.
    """

    def __init__(self, log_path: Path, host_name: str) -> None:
        self._file: Any | None = None
        self._host_name = host_name
        try:
            self._file = log_path.open("a", encoding="utf-8")
        except OSError as exc:
            logger.debug(f"Interactive session log unavailable ({log_path}): {exc}")

    def write_line(self, line: str) -> None:
        if self._file is None:
            return
        timestamp = (
            datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S.")
            + f"{datetime.now(tz=timezone.utc).microsecond // 1000:03d}"
        )
        prefix = f"{timestamp} [INFO ] {host_output_prefix(self._host_name)}"
        record = "".join(f"{prefix}{shown}\n" for shown in display_text(line).split("\n"))
        try:
            self._file.write(record)
            self._file.flush()
        except OSError:
            pass

    def write_marker(self, text: str) -> None:
        """Write a bookend line without the ``@host > |`` output preamble."""
        if self._file is None:
            return
        timestamp = (
            datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S.")
            + f"{datetime.now(tz=timezone.utc).microsecond // 1000:03d}"
        )
        record = f"{timestamp} [INFO ] {host_command_prefix(self._host_name)}{text}\n"
        try:
            self._file.write(record)
            self._file.flush()
        except OSError:
            pass

    def close(self) -> None:
        if self._file is not None:
            with contextlib.suppress(OSError):
                self._file.close()
            self._file = None


def _session_log_path() -> Path | None:
    """Return the path to the current invocation's ``session.log``, if any."""
    from ..invocation import current_policy

    output_dir = current_policy().output_dir
    if output_dir is None:
        return None
    return Path(output_dir) / "session.log"


async def _pump_stdin_to_remote(
    stdin_queue: "asyncio.Queue[bytes | None]",
    write_remote: _WriteRemote,
) -> None:
    """Forward stdin chunks to the remote side until EOF or ``Ctrl+]``.

    Returns normally on either end condition. Any bytes before the
    escape byte are forwarded; the escape byte and anything after it
    are discarded.
    """
    while True:
        chunk = await stdin_queue.get()
        if chunk is None:
            return
        idx = chunk.find(bytes([_ESCAPE_BYTE]))
        if idx >= 0:
            if idx > 0:
                await write_remote(chunk[:idx])
            return
        await write_remote(chunk)


async def _pump_remote_to_stdout(
    read_remote: Callable[[], Awaitable[bytes]],
    line_buffer: _LineBuffer,
) -> None:
    """Forward remote bytes to fd 1 and the line buffer until EOF.

    Each chunk goes to the descriptor itself, past ``sys.stdout``, so the text
    otto queued before it (the session's own ``[otto]`` notices, log lines) is
    drained onto the terminal first. With nothing queued that costs nothing.
    The drain blocks the event loop, so once one gives up (a sink stuck on a
    write) the session stops draining: a stuck sink costs one bounded wait,
    not one per keystroke echoed back.
    """
    from ..logger.management import drain_log_queue

    draining = True
    try:
        while True:
            data = await read_remote()
            if not data:
                return
            # Feed the log buffer first so a broken terminal pipe doesn't
            # drop bytes from the transcript.
            line_buffer.feed(data)
            if draining:
                draining = drain_log_queue()
            try:
                os.write(1, data)
            except BrokenPipeError:
                return
    finally:
        line_buffer.flush()


def _spawn_stdin_reader(
    loop: asyncio.AbstractEventLoop,
    stdin_queue: "asyncio.Queue[bytes | None]",
    shutdown: threading.Event,
) -> "asyncio.Future[None]":
    """Spawn a worker thread that feeds stdin chunks into ``stdin_queue``.

    The thread polls ``select`` on fd 0 with a short timeout so it can
    notice the shutdown flag without needing a stdin sentinel write.
    On EOF or shutdown, a ``None`` sentinel is pushed onto the queue so
    consumers can unblock.
    """
    import select

    def _run() -> None:
        try:
            while not shutdown.is_set():
                try:
                    r, _, _ = select.select([0], [], [], 0.1)
                except (OSError, ValueError):
                    break
                if not r:
                    continue
                try:
                    data = os.read(0, 4096)
                except OSError:
                    break
                if not data:
                    break
                loop.call_soon_threadsafe(stdin_queue.put_nowait, data)
        finally:
            loop.call_soon_threadsafe(stdin_queue.put_nowait, None)

    return loop.run_in_executor(None, _run)


def _setup_raw_mode(fd: int) -> Any:
    """Put ``fd`` into raw mode. Returns saved attrs, or ``None`` on no-op."""
    if sys.platform == "win32":
        return None
    try:
        import termios
        import tty
    except ImportError:
        return None
    try:
        saved = termios.tcgetattr(fd)
    except termios.error:
        return None
    try:
        tty.setraw(fd)
    except termios.error:
        return None
    return saved


def _restore_terminal(fd: int, saved: Any) -> None:
    """Restore ``fd`` to the attrs returned by :func:`_setup_raw_mode`."""
    if saved is None or sys.platform == "win32":
        return
    try:
        import termios
    except ImportError:
        return
    with contextlib.suppress(termios.error):
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


@contextlib.contextmanager
def _force_restore_guard(stdin_fd: int, saved_attrs: "Any") -> "Generator[None, None, None]":
    """Keep the terminal recoverable across a forced exit while raw mode is live.

    ``_run_bridge``'s ``finally`` restores termios on every graceful path; a
    forced exit (second interrupt / teardown-deadline expiry) abandons that
    unwind, so the same restore is registered as a lifecycle force-exit hook
    for exactly the raw-mode window. ``saved_attrs is None`` (stdin not a
    tty — raw mode never engaged) registers nothing.
    """
    if saved_attrs is None:
        yield
        return
    from ..lifecycle import register_force_exit_hook

    unregister = register_force_exit_hook(lambda: _restore_terminal(stdin_fd, saved_attrs))
    try:
        yield
    except BaseException:  # noqa: TRY203 — needed so `else` below only unregisters on a CLEAN exit; `try/else` is a SyntaxError without an `except`
        # On a FORCED exit, asyncio.run's finalization re-cancels the
        # abandoned bridge task once ``_main`` returns — that CancelledError
        # unwinds this generator *before* run_command calls
        # _run_force_exit_hooks() (which only happens after asyncio.run
        # returns). If we unregistered here, the hook we just registered
        # would never fire. So: deliberately leave the hook registered on
        # any exceptional unwind — it survives to fire post-loop, and
        # _restore_terminal is idempotent so a later graceful call (there
        # won't be one; the process exits right after) would be harmless.
        #
        # Trade-off: on an exceptional unwind where the process does NOT
        # force-exit (e.g. a command whose login raised but run_command
        # completes normally without a force), this hook leaks — it never
        # fires (hooks only run on forced exits) and sits inert for the rest
        # of the process. Harmless but sloppy; the alternative (unregistering
        # unconditionally) is the bug this fixes, so we accept the leak.
        raise
    else:
        unregister()


def _print_stderr(msg: str) -> None:
    try:
        sys.stderr.write(msg + "\n")
        sys.stderr.flush()
    except OSError:
        pass


class _BridgeProxyIO:
    r"""Adapts a login driver's ``write_remote``/``read_remote`` closures.

    Satisfies :class:`~otto.host.login_proxy.ProxyIO`. Used by
    :func:`run_ssh_login`/:func:`run_telnet_login` to replay ``--user``
    login-proxy hops after the transport/login is ready but *before*
    :func:`_run_bridge` starts the stdin/stdout pumps, so the human lands on
    an already-proxied terminal rather than seeing the hop exchange race the
    pumps.

    *newline* is the transport-appropriate line terminator substituted for a
    trailing ``"\n"`` in text passed to :meth:`send` (SSH PTYs want
    ``b"\n"``; telnet wants ``b"\r"``).
    """

    def __init__(
        self,
        write_remote: _WriteRemote,
        read_remote: Callable[[], Awaitable[bytes]],
        newline: bytes,
    ) -> None:
        self._write_remote = write_remote
        self._newline = newline
        self.reader = PatternReader(read_remote)

    async def send(self, text: str | SecretStr, *, log: LogMode = LogMode.NORMAL) -> None:  # noqa: ARG002 — `log` is part of the ProxyIO protocol; this adapter has no sink to leak a password to either way
        r"""Send *text*, translating a trailing ``"\n"`` to the transport newline.

        Never logs or echoes anything itself — ``log`` is accepted only to
        satisfy :class:`~otto.host.login_proxy.ProxyIO`; a password hop sends
        with ``log=LogMode.NEVER`` and this adapter has no sink to leak it to.
        A ``SecretStr`` is sent as its value and the transport newline, still
        wrapped until ``write_remote`` hands it to the transport.
        """
        if isinstance(text, SecretStr):
            await self._write_remote(_secret_line(text, self._newline))
            return
        if text.endswith("\n"):
            data = text[:-1].encode("utf-8") + self._newline
        else:
            data = text.encode("utf-8")
        await self._write_remote(data)

    async def expect(
        self,
        pattern: "str | re.Pattern[str]",
        *,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        log: LogMode = LogMode.NORMAL,  # noqa: ARG002 — part of the ProxyIO protocol; this adapter logs nothing
    ) -> str:
        """Accumulate ``read_remote()`` chunks until *pattern* matches.

        Raises ``asyncio.TimeoutError`` if *timeout* elapses first (surfaced
        by :func:`~otto.host.login_proxy.run_proxy` as a
        :class:`~otto.host.login_proxy.LoginProxyError` with host/proxy
        context), or ``ConnectionError`` if the remote closes before the
        pattern arrives.
        """
        regex = re.compile(pattern) if isinstance(pattern, str) else pattern

        async def _until_match() -> str:
            # The reader consumes the match, so hop N+1 cannot re-match hop
            # N's leftover prompt and send its password blind.
            matched = await self.reader.read_until(regex)
            if matched is None:
                raise ConnectionError("remote closed before the expected pattern arrived")
            return matched

        return await asyncio.wait_for(_until_match(), timeout)


class _BridgeShellSession(_PatternReaderTransport, ShellSession):
    r"""A framed ShellSession over the bridge's own ``write_remote``/``read_remote``.

    Built only for a host with a session-setup hook: the hook needs
    ``run()``, and ``run()`` needs a frame. The bridge owns the PTY, so
    :meth:`open_transport` and :meth:`close` touch nothing. On the telnet bridge every
    newline becomes ``\r`` (mirroring :class:`~otto.host.session.TelnetSession`),
    not only a trailing one, so a multi-line payload is right. Whatever the
    last framed read left unconsumed is the *residual* — a prompt, a banner —
    and is handed to the human before the pumps start.

    History suppression is never applied here, whatever the host's
    ``shell_history`` field says: this session's payloads are typed into the
    shell a PERSON is about to be handed, and ``set +o history`` would cost
    them the recall of everything they type for the rest of the session. The
    hook's commands land in the human's history, the same trade the shell
    history docs already accept for a ``--user`` login's resync probe.

    On a console host the bridge's streams are a
    :class:`~otto.host.console.ConsoleClient`'s, passed as *console_client*,
    so a raw-landing hook's :meth:`console_login` runs that client's login
    sequence exactly as it would on the session otto drives. The session
    never closes it: the host's login verb owns the client and closes it
    (logout, then release) when the bridge ends.

    For the same reason the handshake does not make the shell read a typed
    line as a script line (:meth:`~otto.host.command_frame.CommandFrame.script_parsing`):
    a session otto opens for a person gets none of those statements, so the
    person keeps their shell's ``!`` history expansion, its reading of ``#``
    and TAB completion. Nor does it start a work shell where the shell
    outlives the session
    (:attr:`~otto.host.session.ShellSession.shell_outlives_session`), because
    it types no script lines: the shell it hands over is the console's own,
    which otto's bash-family sessions leave as they found it, since they run
    in a work shell of their own.
    """

    _script_lines = False

    def __init__(
        self,
        write_remote: _WriteRemote,
        read_remote: Callable[[], Awaitable[bytes]],
        *,
        newline: bytes,
        command_frame: "CommandFrame | None",
        console_client: "ConsoleClient | None" = None,
        init_timeout: float | None = None,
    ) -> None:
        super().__init__(
            command_frame=command_frame,
            init_timeout=init_timeout,
            shell_history=True,
            console_client=console_client,
        )
        self._write_remote = write_remote
        self._newline = newline
        self._reader = PatternReader(read_remote)

    @override
    async def open_transport(self) -> None:
        return None

    @override
    async def write_transport(self, *, data: str | SecretStr) -> None:
        if isinstance(data, SecretStr):
            await self._write_remote(_secret_line(data, self._newline))
            return
        if self._newline == _TELNET_NEWLINE:
            data = telnet_line_ends(data)
        await self._write_remote(data.encode("utf-8"))

    @override
    async def read_transport_match(self, *, pattern: re.Pattern[str]) -> ReadMatch:
        assert self._reader is not None  # noqa: S101 — internal invariant: the reader is built in __init__
        return await self._reader.read_transport_match(pattern)

    @override
    async def console_login(self) -> None:
        """Run the console login sequence on the bridge's own console client.

        The bridge-side twin of
        :meth:`TelnetSession.console_login <otto.host.session.TelnetSession.console_login>`:
        refused with :class:`~otto.host.errors.ConsoleError` when the bridge
        is not over a console.
        """
        if self.console_client is None:
            await super().console_login()
            return
        await self.console_client.login_sequence()

    @override
    async def close(self) -> None:
        self._alive = False
        self._initialized = False

    def take_residual(self) -> bytes:
        """Return and clear whatever was read past the last match.

        See :meth:`~otto.host.output_codec.PatternReader.take_residual`.
        """
        assert self._reader is not None  # noqa: S101 — internal invariant: the reader is built in __init__
        return self._reader.take_residual()


async def _run_session_setup_on_bridge(  # noqa: PLR0913 — wide bridge entry point: the byte closures plus every field the hook's session needs
    *,
    write_remote: _WriteRemote,
    read_remote: Callable[[], Awaitable[bytes]],
    newline: bytes,
    host_name: str,
    host_id: str,
    bridge: "BridgeSetup",
    proxy_hops: Sequence[Cred],
    via_login: str,
    log_line: Callable[[str], None],
    term: str | None = None,
    console_client: "ConsoleClient | None" = None,
    last_line: str | None = None,
) -> bytes:
    """Land, hop, run the hook, enter the frame, restore the terminal; return the residual.

    The spec's bridge order for a hook host: landing handshake (bash: echo
    off); proxy hops over the framed session; the session's restore step in
    the LANDING frame's dialect so a hook that leaves the landing shell does
    not strand the pty echo-off for the human; the hook; frame entry; the
    restore step in the TARGET frame's dialect; and whatever the last read
    left unconsumed, returned so the bridge can show the human the prompt
    they are at. A raw landing sends nothing before the hook. The restore
    step (``ShellSession._restore_line``) is the frame's
    ``restore_interactive()``, or on a console, whose line outlives the
    bridge, its ``restore_terminal()`` of the settings the landing handshake
    saved (:mod:`otto.host.terminal_mapping`).

    The host's ``shell_history`` field is deliberately not read here. It
    governs the sessions otto drives; this one ends in a human's hands, and
    ``otto login`` keeps its promise to leave their history — and their
    up-arrow recall — alone, on a hooked host exactly as on an unhooked one.

    *term* is the transport the bridge runs over (``ssh``, ``telnet`` or
    ``console``), named in the hook handle's refusals. *console_client* is the
    console bridge's client, so the hook's ``console_login()`` can run it;
    ``None`` on every other transport. *bridge* carries the hook and the
    host's session fields, as the host's own session manager holds them.

    With *last_line* (see :func:`run_telnet_login`) the final restore step is
    typed as it is and its reply left for the pumps, and a landing frame whose
    restore step is that same line skips it: the hook's commands, framed for a
    shell that does not echo, still have to run.
    """
    # Local, like SessionManager._apply_session_setup's: `otto.host.session_setup`
    # is off the CLI startup import graph and this module is on it, so a host
    # without a hook must not pull it in (pinned in test_import_contracts.py).
    from .session_setup import SetupContext, apply_session_setup

    setup, target_frame, creds = bridge.setup, bridge.target_frame, bridge.creds
    session = _BridgeShellSession(
        write_remote,
        read_remote,
        newline=newline,
        command_frame=bridge.landing_frame or target_frame,
        console_client=console_client,
        init_timeout=bridge.init_timeout,
    )
    await session._ensure_initialized()  # noqa: SLF001 — the bridge is this session's manager
    # Empty, always: nothing this function writes may suppress the history of the shell
    # it is about to hand over, nor change how it reads `!` and `#`. The hops' resync
    # probes take it from here; the hook's handle asks the session, which gives the
    # same empty prefix (_BridgeShellSession sets none of the statements).
    prefix = ""
    # Seed the identity before the hops and stamp it after them, mirroring
    # SessionManager._seed_user / _apply_login_proxy. A hand copy of that
    # sequence, and it already differs: each hop's via is a bare
    # Cred(login=via) where the manager resolves the via account's full cred.
    # Folding both into one SessionManager entry point is issue #736. Without it a hook calling
    # as_user() reads `current_user == ""`, and perform_switch inserts a
    # spurious hop to the via account that the unwind then over-pops.
    session.current_user = via_login
    via = via_login
    io = _SessionProxyIO(
        session,
        lambda text, _mode: log_line(text),
        lambda text, _mode: log_line(text),
        fold_log=identity_fold,
    )
    if proxy_hops:
        _print_stderr(f"[otto] proxying to {proxy_hops[-1].login}...")
    for hop in proxy_hops:
        await run_proxy(io, hop, via=Cred(login=via), host_id=host_id, shell_prefix=prefix)
        via = hop.login
    session.current_user = via
    # The session's one restore step, in the landing frame's dialect: on a
    # console, the settings the landing handshake saved; elsewhere echo.
    restore = session._restore_line()  # noqa: SLF001 — the bridge is this session's manager
    if restore is not None and restore != last_line:
        await session.run_cmd(cmd=restore)
    handle = HostSession(
        name="login",
        session=session,
        log_command=lambda text, _mode: log_line(text),
        log_output=lambda text, _mode: log_line(text),
        # The identity, by choice: the bridge's session log is the record of
        # what the user's login did, so it keeps every line it is handed, a
        # `log=never` host's setup-hook commands included; a password is
        # never among them (a hop sends it with `log=NEVER`, which no fold
        # turns into a logged mode).
        fold_log=identity_fold,
        deregister=lambda _n: None,
        creds=creds,
        host_id=host_id,
        target_frame=target_frame,
        establishing=True,
        term=term,
        host=bridge.host,
    )
    ctx = SetupContext(
        host_id=host_id,
        host_name=host_name,
        user=via,
        params=dict(setup.params),
        kind="bridge",
    )
    _print_stderr(f"[otto] running session setup {setup.name!r}...")
    await apply_session_setup(session, handle, ctx, setup, target_frame)
    restore = session._restore_line(target_frame)  # noqa: SLF001 — the bridge is this session's manager
    if restore is not None:
        if last_line is None:
            await session.run_cmd(cmd=restore)
        else:
            await session.write_transport(data=restore + "\n")
    return session.take_residual()


async def _replay_proxy_hops(
    *,
    write_remote: _WriteRemote,
    read_remote: Callable[[], Awaitable[bytes]],
    newline: bytes,
    proxy_hops: Sequence[Cred],
    via_login: str,
    host_id: str,
) -> bytes:
    """Replay *proxy_hops* over a fresh :class:`_BridgeProxyIO`; return the residual.

    The hops run outermost first. Each hop's ``via`` is the previous hop's
    login — or, for the first hop, *via_login* (the direct cred the transport
    actually authenticated as).
    Mirrors :meth:`~otto.host.session.SessionManager._apply_login_proxy`'s
    via-sourcing. No-ops when *proxy_hops* is empty.

    The first hop waits for the landing shell
    (:func:`~otto.host.login_proxy.prove_landing`): the transport's login
    returns at the password, and a hop typed while the session is still
    opening is thrown away.

    The residual is what the last hop's read left past its match (typically
    the prompt the human lands at), for the bridge to show as its *prelude*,
    as :func:`_run_session_setup_on_bridge` returns its own.
    """
    if not proxy_hops:
        return b""
    _print_stderr(f"[otto] proxying to {proxy_hops[-1].login}...")
    bridge_io = _BridgeProxyIO(write_remote, read_remote, newline)
    # The transport's login returned at the password: the first hop waits for
    # the shell it starts, as a session's handshake does (#2080).
    await prove_landing(bridge_io, host_id=host_id, user=via_login)
    via = via_login
    # A third copy of the hop replay, with the same bare via cred (#736).
    for hop in proxy_hops:
        await run_proxy(bridge_io, hop, via=Cred(login=via), host_id=host_id)
        via = hop.login
    return bridge_io.reader.take_residual()


async def _run_bridge(
    *,
    write_remote: _WriteRemote,
    read_remote: Callable[[], Awaitable[bytes]],
    install_sigwinch: "Callable[[], Callable[[], None]] | None",
    on_output_line: Callable[[str], None],
    banner: str | None = None,
    prelude: bytes | None = None,
) -> bool:
    """Shared interactive bridge loop used by SSH and telnet login paths.

    Sets up raw mode, the threaded stdin reader, the SIGWINCH forwarder,
    and runs the two pump coroutines until one finishes. Guaranteed to
    restore the local terminal state on exit, even on exception.

    Returns:
        ``True`` when the remote side's pump finished (the remote ended the
        session), ``False`` when the user ended it (the escape byte or stdin
        EOF).

    *install_sigwinch* has local resizes forwarded for as long as the bridge
    runs; ``None`` for a far end that is never told the size.

    If *banner* is provided, it is written to stderr **after** raw mode is
    applied. Printing the banner before raw mode opens a window where a
    test harness (or a real user on a slow box) can type a line between
    the banner and raw mode taking effect — the kernel PTY then echoes
    those bytes back on the master before otto's stdin reader has a
    chance to read them, confusing ``expect``-style drivers and leaving
    the remote shell with no chance to round-trip the command into the
    session log before ``Ctrl+]`` races ahead.

    *prelude* is bytes already read off the remote before the pumps existed —
    the residual the last automation read (a session-setup hook's, or the last
    proxy hop's) left past its match, which is typically the prompt the human
    is about to type at. It is written to fd 1
    and to the session log after the banner, because the pumps never saw it
    and nothing else will ever re-send it.
    """
    from ..logger.management import drain_log_queue

    loop = asyncio.get_running_loop()
    stdin_is_tty = sys.stdin.isatty() and sys.platform != "win32"
    stdin_fd = sys.stdin.fileno()

    saved_attrs = _setup_raw_mode(stdin_fd) if stdin_is_tty else None

    with _force_restore_guard(stdin_fd, saved_attrs):
        if banner is not None:
            _print_stderr(banner)

        if prelude:
            line_buffer_prelude = _LineBuffer(on_output_line)
            line_buffer_prelude.feed(prelude)
            line_buffer_prelude.flush()
            # Straight to the descriptor, so the banner queued above goes first.
            drain_log_queue()
            with contextlib.suppress(BrokenPipeError):
                os.write(1, prelude)

        def _noop_uninstall() -> None:
            return None

        uninstall_sigwinch: Callable[[], None] = _noop_uninstall
        if stdin_is_tty and install_sigwinch is not None:
            try:
                uninstall_sigwinch = install_sigwinch()
            except (NotImplementedError, RuntimeError) as exc:
                logger.debug(f"SIGWINCH forwarding unavailable: {exc}")

        stdin_queue: "asyncio.Queue[bytes | None]" = asyncio.Queue()
        shutdown = threading.Event()
        reader_future = _spawn_stdin_reader(loop, stdin_queue, shutdown)

        line_buffer = _LineBuffer(on_output_line)

        stdin_task: "asyncio.Task[None] | None" = None
        remote_task: "asyncio.Task[None] | None" = None
        try:
            stdin_task = asyncio.create_task(_pump_stdin_to_remote(stdin_queue, write_remote))
            remote_task = asyncio.create_task(_pump_remote_to_stdout(read_remote, line_buffer))

            _, pending = await asyncio.wait(
                [stdin_task, remote_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            remote_ended = remote_task not in pending
            if not remote_ended:
                # stdin finished first (user hit the escape byte). Give the remote
                # pump a bounded window to drain any bytes still in flight — e.g.
                # the echoed response to a command the user just sent — so they
                # reach `line_buffer` and get flushed to the session log. Without
                # this, cancelling immediately forfeits the read-buffer contents.
                await asyncio.wait([remote_task], timeout=0.2)
        finally:
            shutdown.set()
            try:
                # The caller closes the client once this returns, and closing
                # a single-client console reads the same stream to drain it.
                # A remote pump still parked in its read would collide with
                # that drain, so both pumps are cancelled and awaited on every
                # exit, a cancellation of the bridge included. Cancel both
                # before joining either, so neither outlives the other's join.
                #
                # The join is asyncio.wait, which never raises a pump's own
                # outcome, so a CancelledError out of it is the caller's and
                # propagates. It is re-raised only once the pumps have ended:
                # a cancelled pump still unwinding holds the reader's waiter.
                pumps = [task for task in (stdin_task, remote_task) if task is not None]
                for task in pumps:
                    task.cancel()
                if pumps:
                    try:
                        await asyncio.wait(pumps)
                    except asyncio.CancelledError:
                        await asyncio.wait(pumps)
                        raise
                    finally:
                        for task in pumps:
                            if task.done() and not task.cancelled():
                                task.exception()  # retrieved: a pump's error is not the bridge's
            finally:
                try:
                    # asyncio.wait_for cancels its own internal waiter under a
                    # CancelledError raised while THIS await is suspended (e.g.
                    # a forced-exit re-cancel from asyncio.run's finalization) —
                    # that CancelledError is a BaseException, not an Exception,
                    # so it would escape a bare contextlib.suppress(...) here and
                    # skip _restore_terminal below. Keep the drain best-effort
                    # (suppress its own outcomes) but guarantee the restore runs
                    # regardless via the inner finally.
                    with contextlib.suppress(asyncio.TimeoutError, Exception):
                        await asyncio.wait_for(asyncio.shield(reader_future), timeout=0.5)
                    with contextlib.suppress(Exception):
                        uninstall_sigwinch()
                finally:
                    _restore_terminal(stdin_fd, saved_attrs)
    return remote_ended


_STATUS_WAIT_S = 5.0
"""How long a remote-ended bridge waits for the exit status, which precedes the close."""


async def run_ssh_login(
    *,
    conn: Any,
    host_name: str,
    command: str | None = None,
    proxy_hops: Sequence[Cred] = (),
    via_login: str = "",
    host_id: str = "",
    bridge_setup: "BridgeSetup | None" = None,
) -> int | None:
    """Open a PTY-backed SSH shell on ``conn`` and bridge it to the terminal.

    Returns the remote process's own exit status when it ended on its own (a
    *command* that finished, a shell that exited); ``128 + signal`` when it
    died by a signal, as a shell reports it (Ctrl-C reaches the remote PTY as
    SIGINT, so a bridged ``docker logs -f`` ended by Ctrl-C returns 130); and
    ``None`` when the bridge ended without either: the user disconnected with
    Ctrl+], stdin hit EOF, or the channel closed with no status. When the
    remote ended the session the status is waited for (up to five seconds: it
    always precedes the channel close); when the user did, only 0.2 s. Callers that
    only want the human at a shell ignore it; a caller bridging one command
    (``otto docker logs -f``) exits with it.

    The process requests ``term_type`` from ``$TERM`` so remote TUIs
    recognize the terminal capabilities. On local ``SIGWINCH`` the new
    size is forwarded to the remote PTY via
    ``SSHClientProcess.change_terminal_size`` — without this, the remote
    has no way to know the local terminal was resized.

    When *command* is supplied, the SSH side runs that command instead of
    the default login shell — used by container hosts to wrap
    ``docker exec -it <container> /bin/sh`` over the parent's existing
    SSH connection.

    When *proxy_hops* is non-empty (the ``--user`` path), each hop is
    replayed over the bridge (via ``_replay_proxy_hops``) after the PTY
    shell is ready but before ``_run_bridge`` starts the pumps, so the
    human lands directly on the proxied account. *via_login* is the login
    ``conn`` actually authenticated as (the first hop's ``via``); *host_id*
    is passed through to :func:`~otto.host.login_proxy.run_proxy` for error
    context.

    With *bridge_setup* the hops are replayed over a framed bridge session
    and the hook runs before the pumps (see
    ``_run_session_setup_on_bridge()``); without it, today's path is taken
    byte for byte. *bridge_setup* comes from the host's own session manager
    (``SessionManager._bridge_setup()``) and is read only on
    that path. The host's ``shell_history`` is
    NOT among them: ``login`` never suppresses a human's shell history.
    """
    from ._asyncssh import asyncssh

    term_type = os.environ.get("TERM") or "xterm"
    cols, rows = interactive_terminal_size()

    process_kwargs: dict[str, Any] = {
        "request_pty": "force",
        "term_type": term_type,
        "term_size": (cols, rows),
        "stderr": asyncssh.STDOUT,
        "encoding": None,
    }
    if command is not None:
        process_kwargs["command"] = command
    process = await conn.create_process(**process_kwargs)

    async def write_remote(data: bytes | SecretBytes) -> None:
        process.stdin.write(reveal_bytes(data))

    async def read_remote() -> bytes:
        try:
            return await process.stdout.read(4096)
        except (asyncssh.misc.ConnectionLost, asyncio.IncompleteReadError):
            return b""

    def install_sigwinch() -> Callable[[], None]:
        loop = asyncio.get_running_loop()

        def handler() -> None:
            try:
                c, r = interactive_terminal_size()
                process.change_terminal_size(c, r)
            except Exception as exc:  # noqa: BLE001 — SIGWINCH handler, best-effort resize
                logger.debug(f"SSH window-change forward failed: {exc}")

        loop.add_signal_handler(signal.SIGWINCH, handler)

        def remove() -> None:
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(signal.SIGWINCH)

        return remove

    _log_path = _session_log_path()
    log_file = _SessionLogFile(_log_path, host_name) if _log_path is not None else None
    log_file_effective = (
        log_file if log_file is not None else _SessionLogFile(Path(os.devnull), host_name)
    )
    log_file_effective.write_marker("Entering interactive session")

    try:
        prelude: bytes | None = None
        if bridge_setup is None:
            prelude = await _replay_proxy_hops(
                write_remote=write_remote,
                read_remote=read_remote,
                newline=b"\n",
                proxy_hops=proxy_hops,
                via_login=via_login,
                host_id=host_id,
            )
        else:
            prelude = await _run_session_setup_on_bridge(
                write_remote=write_remote,
                read_remote=read_remote,
                newline=b"\n",
                host_name=host_name,
                host_id=host_id,
                bridge=bridge_setup,
                proxy_hops=proxy_hops,
                via_login=via_login,
                log_line=log_file_effective.write_line,
                term="ssh",
            )
        remote_ended = await _run_bridge(
            write_remote=write_remote,
            read_remote=read_remote,
            install_sigwinch=install_sigwinch,
            on_output_line=log_file_effective.write_line,
            banner=f"[otto] interactive session with {host_name} (ssh). Press Ctrl+] to disconnect.",  # noqa: E501 — long banner string
            prelude=prelude,
        )
        # The exit-status message follows the stream's EOF and precedes the
        # channel close; a remote that just ended can still be short of it
        # on a slow link, and the close is guaranteed to come after it, so
        # wait for the close, generously. A user-ended bridge (Ctrl+], stdin
        # EOF) has no status coming and pays only a short bound.
        if process.returncode is None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    process.wait_closed(), timeout=_STATUS_WAIT_S if remote_ended else 0.2
                )
        return exit_status_of(process.returncode)
    finally:
        with contextlib.suppress(Exception):
            process.close()
        log_file_effective.write_marker("Interactive session ended")
        log_file_effective.close()
        _print_stderr(f"[otto] disconnected from {host_name}.")


async def run_telnet_login(
    *,
    client: Any,
    host_name: str,
    proxy_hops: Sequence[Cred] = (),
    via_login: str = "",
    host_id: str = "",
    bridge_setup: "BridgeSetup | None" = None,
    transport_label: str = "telnet",
    notice: str | None = None,
    last_line: str | None = None,
    said_nothing: Exception | None = None,
) -> None:
    r"""Bridge an already-connected interactive telnet or console client to the terminal.

    The client must have been opened with ``interactive=True`` so the
    remote is left in its default echo mode (otto's non-interactive
    connect flow sends ``DONT ECHO`` to silence command echo — not
    what we want here). The one exception is a login with a hook and a
    *last_line* that turns the echo on: the hook's commands need it off, so
    that client is opened without ``interactive``. Local ``SIGWINCH`` is
    forwarded as a NAWS
    subnegotiation via the client's ``_send_naws``, and left alone for a far
    end that cannot take one.

    *said_nothing* is raised when the far end closes the connection before it
    ever printed anything, however the login finds out: the user's own reads
    end, the first line otto types cannot be written, or a hook's first
    handshake meets the end of the stream. The caller words it, since on a line
    that serves one client it means another client holds it. ``None`` leaves
    each of those as it is: a session that ended, or its own error. A hook's own
    failure and a cancellation are never replaced.

    *transport_label* is ``"telnet"`` for a :class:`~otto.host.telnet.TelnetClient`
    or ``"console"`` for a :class:`~otto.host.console.ConsoleClient`; it names
    the transport in the banner, and on ``"console"`` the client is handed to
    a session-setup hook's bridge session so its ``console_login()`` works.

    *notice* is a line reported to the human (as ``[otto] <notice>`` on
    stderr, like the bridge's other status lines) before anything else runs
    on the bridge — e.g. what ``login --force``'s console reset found.

    *last_line* is typed as it is, the last thing otto types before the
    user's first key: the line that makes the shell show what is typed, on a
    device whose framed commands need its echo off
    (:meth:`~otto.host.command_frame.CommandFrame.restore_interactive`). Its
    reply, a prompt, is the first thing the user sees. ``None`` types nothing.

    *proxy_hops*/*via_login*/*host_id* mirror :func:`run_ssh_login` (the
    ``--user`` path): non-empty hops are replayed over the bridge after login
    but before ``_run_bridge`` starts the pumps, using ``b"\\r"`` as the
    line terminator (telnet's convention, vs. SSH PTY's ``b"\\n"``).

    With *bridge_setup* the hops are replayed over a framed bridge session
    and the hook runs before the pumps (see
    ``_run_session_setup_on_bridge()``); without it, today's path is taken
    byte for byte. *bridge_setup* comes from the host's own session manager
    (``SessionManager._bridge_setup()``) and is read only on
    that path. The host's ``shell_history`` is
    NOT among them: ``login`` never suppresses a human's shell history.
    """
    reader = client.reader
    writer = client.writer
    # What is typed from here on goes past the client.
    client.forget_command()
    ended = False

    async def write_remote(data: bytes | SecretBytes) -> None:
        renew_answers(reader)
        writer.write(reveal_bytes(data))

    async def write_paced_remote(data: bytes | SecretBytes) -> None:
        # What otto types itself, paced as the term's options say.
        nonlocal ended
        try:
            await write_paced(
                writer.write,
                data,
                chunk_size=client.options.write_chunk_size,
                chunk_delay=client.options.write_chunk_delay,
                check=partial(renew_answers, reader),
            )
        except ConnectionError:
            ended = True
            raise

    async def read_remote() -> bytes:
        nonlocal ended
        try:
            data = await reader.read(4096)
        except Exception:  # noqa: BLE001 — I/O bridge reader, return empty on any stream error
            data = b""
        ended = ended or not data
        return data

    def closed_without_a_word() -> bool:
        # The reader's own record, so what the console client read before this
        # login did, and what nobody has read yet, count. A reader that keeps
        # none (a client_factory otto could not extend) is taken to have heard.
        return ended and not getattr(reader, "heard", True)

    def install_sigwinch() -> Callable[[], None]:
        loop = asyncio.get_running_loop()

        def handler() -> None:
            try:
                c, r = interactive_terminal_size()
                client._send_naws(c, r)  # noqa: SLF001 — intra-package access to TelnetClient._send_naws for SIGWINCH handler
            except Exception as exc:  # noqa: BLE001 — SIGWINCH handler, best-effort NAWS push
                logger.debug(f"NAWS push failed: {exc}")

        loop.add_signal_handler(signal.SIGWINCH, handler)
        try:
            c, r = interactive_terminal_size()
            client._send_naws(c, r)  # noqa: SLF001 — intra-package access to TelnetClient._send_naws for initial window size
        except Exception as exc:  # noqa: BLE001 — best-effort initial NAWS, signal handler will retry
            logger.debug(f"Initial NAWS push failed (non-fatal, signal handler will retry): {exc}")

        def remove() -> None:
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(signal.SIGWINCH)

        return remove

    log_path = _session_log_path()
    log_file = (
        _SessionLogFile(log_path, host_name)
        if log_path
        else _SessionLogFile(Path(os.devnull), host_name)
    )
    log_file.write_marker("Entering interactive session")

    try:
        if notice is not None:
            _print_stderr(f"[otto] {notice}")
            log_file.write_line(f"[otto] {notice}")
        prelude: bytes | None = None
        if bridge_setup is None:
            prelude = await _replay_proxy_hops(
                write_remote=write_paced_remote,
                read_remote=read_remote,
                newline=_TELNET_NEWLINE,
                proxy_hops=proxy_hops,
                via_login=via_login,
                host_id=host_id,
            )
            if last_line is not None:
                await write_paced_remote(last_line.encode() + _TELNET_NEWLINE)
        else:
            prelude = await _run_session_setup_on_bridge(
                write_remote=write_paced_remote,
                read_remote=read_remote,
                newline=_TELNET_NEWLINE,
                host_name=host_name,
                host_id=host_id,
                bridge=bridge_setup,
                proxy_hops=proxy_hops,
                via_login=via_login,
                log_line=log_file.write_line,
                term=transport_label,
                console_client=client if transport_label == "console" else None,
                last_line=last_line,
            )
        remote_ended = await _run_bridge(
            write_remote=write_remote,
            read_remote=read_remote,
            install_sigwinch=install_sigwinch if client._sends_window_size else None,  # noqa: SLF001 — intra-package: the client's one switch
            on_output_line=log_file.write_line,
            banner=f"[otto] interactive session with {host_name} ({transport_label}). Press Ctrl+] to disconnect.",  # noqa: E501 — long banner string
            prelude=prelude,
        )
        if said_nothing is not None and remote_ended and closed_without_a_word():
            raise said_nothing
    except SessionSetupError:
        raise  # a hook's own failure, though it is a ConnectionError too
    except ConnectionError as exc:
        if said_nothing is None or exc is said_nothing or not closed_without_a_word():
            raise
        raise said_nothing from exc
    finally:
        log_file.write_marker("Interactive session ended")
        log_file.close()
        _print_stderr(f"[otto] disconnected from {host_name}.")
