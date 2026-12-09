"""The nc double: the sockets nc's transfers open, and the names nc and its routing lookup hold.

Patched on the names the product modules hold, never on the real modules:

- ``otto.host.transfer.nc.asyncio``: a facade that is ``asyncio`` for every name nc uses
  (looked up at call time, so the core's counted waits apply) except
  ``open_connection`` and ``start_server``, answered here. Any other name is a fault.
- ``otto.host.unix_host.socket``: the routing lookup of ``_get_local_ip``
  (``socket.socket(AF_INET, SOCK_DGRAM)``, ``connect``, ``getsockname``), answered with
  the world's ``local_ip``; a dialled address is compared with ``World.address``.
- ``otto.host.transfer.nc.random``: the scan's start offset
  (``random.randrange``): 0, so a record does not change from run to run.

The remote side of a socket is a listener or a sender the shell model started
(``scripts_nc``): a put's ``nc -l`` writes what reaches it into the file its
redirection opened, as the user its shell runs as, and ends when otto closes
the connection; a get's sender connects to the local server otto started, hands it
the file its redirection read and ends when otto closes. No real socket is made.

Sources: OpenBSD netcat 1.226 on this machine (observed with a harmless local check):
``nc -l -p P < /dev/null > f`` binds IPv4 only, writes what a client sends and exits 0
when the client closes; ``nc <ip> <port> < f`` sends the file, stays until the receiver
closes, then exits 0; a refused connect exits 1. asyncio's refused connect is
``ConnectionRefusedError`` ``[Errno 111] Connect call failed ('<ip>', <port>)``
(``asyncio/selector_events.py``, ``_sock_connect_cb``). The local server's port is
chosen by the kernel; the model counts up from :data:`FIRST_LOCAL_PORT` (answer not
verified: any free ephemeral port is as good).
"""

import asyncio
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from typing_extensions import Self

from ._install import Patch
from ._ledger import Ledger
from ._record import GET, PUT, Recorder, carries, register_steps
from ._shell import Shell
from ._world import World

FIRST_LOCAL_PORT = 40001
"""The first port the model's kernel hands a local server bound to port 0."""

STEPS = ("nc-connect", "nc-refused", "nc-closed", "nc-serve", "nc-sender-connect")

NC_ASYNCIO_NAMES = frozenset(
    {
        "CancelledError",
        "Future",
        "Lock",
        "StreamReader",
        "StreamWriter",
        "Task",
        "TimeoutError",
        "TimerHandle",
        "create_task",
        "gather",
        "get_running_loop",
        "wait",
        "wait_for",
    }
)
"""The names ``transfer/nc.py`` reaches through ``asyncio.`` that are asyncio's own."""


@dataclass
class Listener:
    """A remote ``nc -l -p <port>`` in the foreground of *shell*, writing into *path*."""

    shell: Shell
    port: int
    path: str
    connected: bool = False
    received: bytearray = field(default_factory=bytearray)


@dataclass
class _Server:
    """A local ``asyncio.start_server`` on *port*: *callback* takes each connection."""

    double: "NcDouble"
    port: int
    callback: Callable[[Any, Any], Awaitable[None]]
    closed: bool = False

    @property
    def sockets(self) -> list["_BoundSocket"]:
        return [_BoundSocket(self.port)]

    def close(self) -> None:
        with self.double.ledger.guarded("nc server close"):
            self.closed = True
            self.double.servers.pop(self.port, None)

    async def wait_closed(self) -> None:
        """Modelled: every shutdown completes at once."""

    def __getattr__(self, name: str) -> Any:
        raise self.double.ledger.fault("nc", f"Server.{name} is not modelled")


@dataclass
class _BoundSocket:
    port: int

    def getsockname(self) -> tuple[str, int]:
        return ("0.0.0.0", self.port)


class _Transport:
    def __init__(self, writer: "_Writer") -> None:
        self.writer = writer

    def get_write_buffer_size(self) -> int:
        return 0

    def abort(self) -> None:
        self.writer.close()

    def __getattr__(self, name: str) -> Any:
        raise self.writer.double.ledger.fault("nc", f"transport.{name} is not modelled")


class _Writer:
    """otto's end of one connection: what it writes reaches *on_data*; its close, *on_close*."""

    def __init__(
        self,
        double: "NcDouble",
        channel: str,
        on_data: Callable[[bytes], None],
        on_close: Callable[[], None],
    ) -> None:
        self.double = double
        self.channel = channel
        self.on_data = on_data
        self.on_close = on_close
        self.closed = False
        self.transport = _Transport(self)

    def write(self, data: bytes) -> None:
        with self.double.ledger.guarded("nc write"):
            if self.closed:
                raise self.double.ledger.fault("nc", "a write after the close")
            self.on_data(bytes(data))

    async def drain(self) -> None:
        """Modelled: the far end takes every byte at once."""

    def close(self) -> None:
        with self.double.ledger.guarded("nc close"):
            if not self.closed:
                self.closed = True
                self.double.recorder.step("nc-closed", channel=self.channel)
                self.on_close()

    def is_closing(self) -> bool:
        return self.closed

    async def wait_closed(self) -> None:
        """Modelled: every shutdown completes at once."""

    def __getattr__(self, name: str) -> Any:
        raise self.double.ledger.fault("nc", f"StreamWriter.{name} is not modelled")


class NcDouble:
    """The sockets of one call: the remote listeners and the local servers."""

    def __init__(self, world: World, recorder: Recorder, ledger: Ledger) -> None:
        self.world = world
        self.recorder = recorder
        self.ledger = ledger
        self.listeners: dict[int, Listener] = {}
        self.servers: dict[int, _Server] = {}
        self.local_ports = FIRST_LOCAL_PORT
        self.connections = 0

    def _channel(self) -> str:
        self.connections += 1
        return f"nc{self.connections}"

    # --- the remote side, as the shell model starts it ---

    def listen(self, shell: Shell, port: int, path: str) -> None:
        """A listener is up on *port*, in the foreground of *shell*: no typed line reaches it."""
        if port in self.listeners:
            raise self.ledger.fault("nc", f"a second listener on port {port}: not modelled")
        listener = Listener(shell, port, path)
        self.listeners[port] = listener

        def typed(line: str) -> None:
            raise shell.fault(f"a line typed to the foreground nc listener: {line!r}")

        shell.foreground(typed)

    def listening(self, port: int) -> int:
        """How many listeners hold *port* (IPv4; nc binds no IPv6 socket here)."""
        return 1 if port in self.listeners else 0

    def _listener_takes(self, listener: Listener, data: bytes) -> None:
        """Bytes reached the listener: nc writes them as they arrive, through the descriptor
        its shell's redirection opened (no second open), so a put cut off midway leaves what
        arrived. The model decides permission again on each chunk, where a real descriptor
        keeps the decision made at open: the two differ only if a scenario changed the file's
        mode or owner mid-transfer, which none does."""
        listener.received.extend(data)
        shell = listener.shell
        shell.world.files.write(shell.who, listener.path, bytes(listener.received), creat=False)

    def _listener_ends(self, listener: Listener) -> None:
        """The client closed: nc exits 0."""
        self.listeners.pop(listener.port, None)
        if not listener.shell.ended:
            listener.shell.exit_foreground("", 0)

    def sender(self, shell: Shell, ip: str, port: int, src: str, data: bytes) -> int | None:
        """A remote ``nc <ip> <port> < src``: ``None`` once connected, else nc's status."""
        server = self.servers.get(port)
        channel = self._channel()
        if ip != self.world.local_ip or server is None or server.closed:
            self.recorder.step("nc-refused", channel=channel, to=f"{ip}:{port}", by="host")
            return 1
        self.recorder.step(
            "nc-sender-connect",
            channel=channel,
            to=f"{ip}:{port}",
            **carries(src, GET),
            **{"as": shell.user},
        )

        def typed(line: str) -> None:
            raise shell.fault(f"a line typed to the foreground nc sender: {line!r}")

        shell.foreground(typed)
        reader = asyncio.StreamReader()
        reader.feed_data(data)  # no end of file: nc keeps the socket until the receiver closes

        def ended() -> None:
            if not shell.ended:
                shell.exit_foreground("", 0)

        writer = _Writer(self, channel, lambda _data: None, ended)
        asyncio.get_running_loop().create_task(server.callback(reader, writer))
        return None

    # --- otto's side ---

    async def open_connection(self, *args: Any, **kwargs: Any) -> tuple[Any, Any]:
        with self.ledger.guarded("nc open_connection", (ConnectionRefusedError,)):
            return self._open_connection(*args, **kwargs)

    def _open_connection(self, *args: Any, **kwargs: Any) -> tuple[Any, Any]:
        if kwargs or len(args) != 2 or not isinstance(args[1], int):
            raise self.ledger.fault("nc", f"open_connection with {args!r} {sorted(kwargs)!r}")
        if not self.world.is_dialled_at(args[0]):
            raise self.ledger.fault(
                "nc", f"a connect to {args[0]}:{args[1]}, not the host's address"
            )
        host, port = args
        channel = self._channel()
        listener = self.listeners.get(port)
        if listener is None or listener.connected:
            self.recorder.step("nc-refused", channel=channel, to=f"{host}:{port}", by="otto")
            raise ConnectionRefusedError(111, f"Connect call failed ({host!r}, {port})")
        listener.connected = True
        self.recorder.step(
            "nc-connect",
            channel=channel,
            to=f"{host}:{port}",
            **carries(listener.path, PUT),
            **{"as": listener.shell.user},
        )
        reader = asyncio.StreamReader()
        writer = _Writer(
            self,
            channel,
            lambda data: self._listener_takes(listener, data),
            lambda: self._listener_ends(listener),
        )
        return reader, writer

    async def start_server(self, *args: Any, **kwargs: Any) -> _Server:
        with self.ledger.guarded("nc start_server"):
            return self._start_server(*args, **kwargs)

    def _start_server(self, *args: Any, **kwargs: Any) -> _Server:
        if kwargs or len(args) != 3 or args[1:] != ("0.0.0.0", 0):
            raise self.ledger.fault("nc", f"start_server with {args[1:]!r} {sorted(kwargs)!r}")
        port = self.local_ports
        self.local_ports += 1
        server = _Server(self, port, args[0])
        self.servers[port] = server
        self.recorder.step("nc-serve", channel=f"local:{port}")
        return server


class _AsyncioFacade:
    """``asyncio`` as ``transfer/nc.py`` holds it: its own names, the double's two sockets."""

    def __init__(self, double: NcDouble) -> None:
        self._double = double

    def __getattr__(self, name: str) -> Any:
        if name == "open_connection":
            return self._double.open_connection
        if name == "start_server":
            return self._double.start_server
        if name in NC_ASYNCIO_NAMES:
            return getattr(asyncio, name)
        raise self._double.ledger.fault("nc", f"asyncio.{name} is not modelled")


class _RandomFacade:
    def __init__(self, double: NcDouble) -> None:
        self._double = double

    def randrange(self, *args: Any, **kwargs: Any) -> int:
        """The scan's start offset, ``randrange(stop)``: 0 (the spread only keeps two otto
        processes apart, and the model has one)."""
        with self._double.ledger.guarded("nc random"):
            if kwargs or len(args) != 1 or not isinstance(args[0], int):
                raise self._double.ledger.fault("nc", f"random.randrange{args!r} {kwargs!r}")
            return 0

    def __getattr__(self, name: str) -> Any:
        raise self._double.ledger.fault("nc", f"random.{name} is not modelled")


class _RouteSocket:
    """``socket.socket(AF_INET, SOCK_DGRAM)`` as ``_get_local_ip`` uses it: no socket is made."""

    def __init__(self, double: NcDouble) -> None:
        self._double = double

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def connect(self, *args: Any, **kwargs: Any) -> None:
        """A datagram socket's connect sends nothing: it only chooses the route to the host."""
        with self._double.ledger.guarded("route connect"):
            if kwargs or len(args) != 1 or not isinstance(args[0], tuple):
                raise self._double.ledger.fault("route", f"connect{args!r} {kwargs!r}")
            if not self._double.world.is_dialled_at(args[0][0]):
                raise self._double.ledger.fault("route", f"a route to {args[0][0]}: no such host")

    def getsockname(self, *args: Any, **kwargs: Any) -> tuple[str, int]:
        with self._double.ledger.guarded("route getsockname"):
            if args or kwargs:
                raise self._double.ledger.fault("route", f"getsockname{args!r} {kwargs!r}")
            return (self._double.world.local_ip, 0)

    def __getattr__(self, name: str) -> Any:
        raise self._double.ledger.fault("route", f"socket.{name} is not modelled")


class _SocketFacade:
    def __init__(self, double: NcDouble) -> None:
        self._double = double
        import socket

        self.AF_INET = socket.AF_INET
        self.SOCK_DGRAM = socket.SOCK_DGRAM

    def socket(self, *args: Any, **kwargs: Any) -> _RouteSocket:
        """``socket(AF_INET, SOCK_DGRAM)``, as ``_get_local_ip`` calls it; nothing else."""
        with self._double.ledger.guarded("route socket"):
            if kwargs or args != (self.AF_INET, self.SOCK_DGRAM):
                raise self._double.ledger.fault("route", f"socket{args!r} {kwargs!r}")
            return _RouteSocket(self._double)

    def __getattr__(self, name: str) -> Any:
        raise self._double.ledger.fault("route", f"socket.{name} is not modelled")


_CURRENT: "NcDouble | None" = None
"""The double of the call being made, for the recognisers in ``scripts_nc``."""


def current() -> NcDouble:
    """The nc double of the call being made."""
    if _CURRENT is None:
        raise Ledger().fault("nc", "no call is being made: there is no nc double")
    return _CURRENT


def patches(world: World, recorder: Recorder, ledger: Ledger) -> list[Patch]:
    """Replace the names nc and its routing lookup hold (``_get_local_ip`` is reached only
    through ``TransferContext.get_local_ip``, which only ``transfer/nc.py`` reads)."""
    from otto.host import unix_host
    from otto.host.transfer import nc

    register_steps(*STEPS)
    double = NcDouble(world, recorder, ledger)
    return [
        Patch(nc, "asyncio", _AsyncioFacade(double)),
        Patch(nc, "random", _RandomFacade(double)),
        Patch(unix_host, "socket", _SocketFacade(double)),
        Patch(sys.modules[__name__], "_CURRENT", double),
    ]
