"""The ftp double: ``aioftp.Client._open_connection``, answered with protocol streams.

Patched on ``aioftp.Client`` beneath otto's wrappers, so otto's
``ConnectionManager.ftp()``, its ``TunneledFtpClient`` and its passive-data
sequence (``transfer/ftp.py`` ``_open_transfer_stream``) run for real, and so
does aioftp's own client code, against this server's replies. A tunnelled
data connection reaches the server through the ssh double's
``open_connection`` (``double_ssh.serve_forward``).

The server is a model of a unix ftp daemon with local accounts: it lets an
account in with the password the world accepts for it over ``ftp``
(``World.passwords``), and every file it reads or writes goes through the file
model as that account. Where it lands a login, whether it confines it and the
umask it creates with are fields of ``World.ftp``.

What aioftp and otto read, and its source:

- Reply codes: RFC 959 section 5.4 (command-reply sequences): 220 greeting;
  USER 331, PASS 230 or 530; TYPE 200; RETR 150 then 226, refused 550;
  STOR 150 then 226, refused 553 (550 is not among STOR's replies there);
  SIZE 213 or 550 (RFC 3659 section 4); QUIT 221; any command before a
  login 530; a transfer command with no data connection 425.
- EPSV: RFC 2428 section 3, ``229 ... (|||port|)``, parsed by aioftp's
  ``Client.parse_epsv_response``; the address is the
  control connection's (aioftp: ``ip is None`` -> ``server_host``,
  ``Client.get_passive_connection``). PASV is never reached (aioftp tries it only after an
  EPSV ``50x``, ``Client.get_passive_connection``) and is a fault here.
- The order around a data connection: the client opens it, then sends the
  command (otto's ``_open_transfer_stream``); the server answers 150, moves
  the bytes, and answers 226 once the data connection is closed; aioftp's
  ``DataConnectionThrottleStreamIO.finish`` closes its writer and then reads that reply.

Not rendered (pass-through, answer not verified): the free text after each
reply code. One plain wording is used per reply; vsftpd's own words, its 553
for a refused STOR and its 530 for an unknown user after 331 are from memory,
not from a source on this machine (no vsftpd or its man page is installed).
"""

import asyncio
import posixpath
import sys
from collections.abc import Callable
from typing import Any

from ._files import DeniedError, IsDirectoryError, MissingError, Node, NotDirectoryError, Who
from ._install import Patch
from ._ledger import Ledger
from ._record import GET, PUT, Recorder, register_steps
from ._world import FtpServer, World

FTP_PORT = 21
"""The control port otto dials by default (``FtpOptions.port``)."""

DATA_PORTS = 40000
"""The first passive port the server hands out; each EPSV takes the next."""

FORWARD_PORTS = 50000
"""The first local port a forward to the server is given (see :meth:`FtpDouble.forward`)."""


STEPS = ("ftp-connect", "ftp", "ftp-data", "ftp-close")


def register_ftp_steps() -> None:
    """The steps the ftp double records."""
    register_steps(*STEPS)


class _Reader:
    """What the client reads: bytes the server fed, ``b""`` at end of file."""

    def __init__(self, ledger: Ledger, where: str) -> None:
        self.ledger = ledger
        self.where = where
        self.buffer = bytearray()
        self.eof = False
        self.ready = asyncio.Event()

    def feed(self, data: bytes) -> None:
        self.buffer += data
        self.ready.set()

    def feed_eof(self) -> None:
        self.eof = True
        self.ready.set()

    async def _wait(self, enough: Callable[[], bool]) -> None:
        while not enough() and not self.eof:
            self.ready.clear()
            await self.ready.wait()

    async def readline(self) -> bytes:
        with self.ledger.guarded(f"{self.where} readline"):
            await self._wait(lambda: b"\n" in self.buffer)
            end = self.buffer.find(b"\n") + 1 or len(self.buffer)
            line = bytes(self.buffer[:end])
            del self.buffer[:end]
            return line

    async def read(self, count: int = -1) -> bytes:
        with self.ledger.guarded(f"{self.where} read"):
            await self._wait(lambda: bool(self.buffer))
            end = len(self.buffer) if count < 0 else min(count, len(self.buffer))
            out = bytes(self.buffer[:end])
            del self.buffer[:end]
            return out

    def __getattr__(self, name: str) -> Any:
        raise self.ledger.fault(self.where, f"StreamReader.{name} is not modelled")


class _Writer:
    """What the client writes into; *on_write* and *on_close* are the server's."""

    def __init__(
        self,
        ledger: Ledger,
        where: str,
        on_write: Callable[[bytes], None],
        on_close: Callable[[], None],
    ) -> None:
        self.ledger = ledger
        self.where = where
        self.on_write = on_write
        self.on_close = on_close
        self.closed = False

    def write(self, data: bytes) -> None:
        with self.ledger.guarded(f"{self.where} write"):
            if self.closed:
                raise self.ledger.fault(self.where, "a write after close")
            self.on_write(bytes(data))

    async def drain(self) -> None:
        """Modelled: the server takes every byte at once."""

    def close(self) -> None:
        with self.ledger.guarded(f"{self.where} close"):
            if not self.closed:
                self.closed = True
                self.on_close()

    def is_closing(self) -> bool:
        return self.closed

    async def wait_closed(self) -> None:
        """Modelled: every shutdown completes at once."""

    def __getattr__(self, name: str) -> Any:
        raise self.ledger.fault(self.where, f"StreamWriter.{name} is not modelled")


class _Data:
    """One passive data connection: the client's streams and what moved over them."""

    def __init__(self, control: "_Control", port: int, channel: str) -> None:
        self.control = control
        self.port = port
        self.channel = channel
        self.received = bytearray()
        self.opened = False
        self.row: dict[str, Any] = {}
        """The data step, told what it carries once a STOR or RETR names it."""
        ledger = control.double.ledger
        self.reader = _Reader(ledger, "ftp data")
        self.writer = _Writer(ledger, "ftp data", self.received.extend, self._closed)

    def open(self) -> tuple[_Reader, _Writer]:
        if self.opened:
            raise self.control.double.ledger.fault("ftp", f"data port {self.port} opened twice")
        self.opened = True
        self.row = self.control.double.recorder.step(
            "ftp-data", channel=self.channel, port=self.port, **{"as": self.control.account}
        )
        return self.reader, self.writer

    def _closed(self) -> None:
        self.control.data_closed(self)


class _Control:
    """One control connection: the server's half of the dialogue."""

    def __init__(self, double: "FtpDouble", number: int, address: str) -> None:
        self.double = double
        self.channel = f"f{number}"
        self.address = address
        """The server's address the client reached, as the server knows it."""
        self.pending = bytearray()
        self.user: str | None = None
        self.account: str | None = None
        self.cwd = "/"
        self.data: _Data | None = None
        self.transfer: tuple[str, str] | None = None
        """(command, typed path) of the transfer the open data connection is for."""
        self.opened: Node | None = None
        """The file a STOR opened: its bytes are written through it, as through a descriptor."""
        self.datas = 0
        self.reader = _Reader(double.ledger, "ftp control")
        self.writer = _Writer(double.ledger, "ftp control", self._received, self._closed)
        self._reply("220", "(model ftpd)")

    # --- the wire ---

    def _reply(self, code: str, text: str) -> None:
        self.reader.feed(f"{code} {text}\r\n".encode())

    def _step(self, command: str, reply: str, **fields: object) -> None:
        self.double.recorder.step(
            "ftp", channel=self.channel, command=command, reply=reply, **fields
        )

    def _received(self, data: bytes) -> None:
        self.pending += data
        while b"\r\n" in self.pending:
            end = self.pending.find(b"\r\n")
            line = self.pending[:end].decode()
            del self.pending[: end + 2]
            self._command(line)

    def _closed(self) -> None:
        self.double.recorder.step("ftp-close", channel=self.channel)
        self.reader.feed_eof()

    # --- commands ---

    def _command(self, line: str) -> None:
        verb, _, arg = line.partition(" ")
        handler = {
            "USER": self._user,
            "PASS": self._pass,
            "TYPE": self._type,
            "EPSV": self._epsv,
            "STOR": self._stor,
            "RETR": self._retr,
            "SIZE": self._size,
            "QUIT": self._quit,
        }.get(verb)
        if handler is None:
            raise self.double.ledger.fault("ftp", f"command not modelled: {verb!r}")
        if self.account is None and verb not in ("USER", "PASS", "QUIT"):
            self._step(verb, "530")
            self._reply("530", "Please login with USER and PASS.")
            return
        handler(arg)

    def _user(self, arg: str) -> None:
        self.user, self.account = arg, None
        self._step(f"USER {arg}", "331")
        self._reply("331", "Please specify the password.")

    def _pass(self, arg: str) -> None:
        world, recorder = self.double.world, self.double.recorder
        credential = recorder.credential_of(arg)
        user, self.user = self.user, None
        if user is None:
            raise self.double.ledger.fault("ftp", "PASS with no USER before it")
        if world.login_by(user, "ftp", arg) != "password":
            self._step("PASS", "530", account=user, credential=credential)
            self._reply("530", "Login incorrect.")
            return
        self.account = user
        self.cwd = self.double.login_dir(user)
        self._step("PASS", "230", account=user, credential=credential)
        self._reply("230", "Login successful.")

    def _type(self, arg: str) -> None:
        if arg != "I":
            raise self.double.ledger.fault("ftp", f"TYPE {arg!r} is not modelled")
        self._step(f"TYPE {arg}", "200")
        self._reply("200", "Switching to Binary mode.")

    def _epsv(self, arg: str) -> None:
        if arg:
            raise self.double.ledger.fault("ftp", f"EPSV {arg!r} is not modelled")
        if self.data is not None and not self.data.writer.closed:
            raise self.double.ledger.fault("ftp", "EPSV while a data connection is open")
        self.datas += 1
        port = self.double.listen(self)
        self.data = _Data(self, port, f"{self.channel}.d{self.datas}")
        self._step("EPSV", "229", port=port)
        self._reply("229", f"Entering Extended Passive Mode (|||{port}|)")

    def _need_data(self, verb: str) -> _Data | None:
        data = self.data
        if data is None or not data.opened or data.writer.closed:
            self._step(verb, "425")
            self._reply("425", "Use PORT or PASV first.")
            return None
        return data

    def _stor(self, typed: str) -> None:
        data = self._need_data("STOR")
        if data is None:
            return
        double = self.double
        double.recorder.carried(data.row, typed, PUT)
        path = double.host_path(self.cwd, typed)
        try:
            # Answer not verified: the daemon's open of a STOR is O_CREAT|O_WRONLY with
            # truncation (vsftpd: O_CREAT then ftruncate); so fs.protected_regular applies.
            files, who = double.world.files, double.who(self.account)
            files.write(who, path, b"", creat=True, umask=double.server().umask)
            self.opened = files.stat(who, path)
        except (MissingError, DeniedError, IsDirectoryError, NotDirectoryError):
            self._step(f"STOR {typed}", "553", **{"as": self.account})
            self._reply("553", "Could not create file.")
            return
        self.transfer = ("STOR", typed)
        self._step(f"STOR {typed}", "150", **{"as": self.account})
        self._reply("150", "Ok to send data.")

    def _retr(self, typed: str) -> None:
        data = self._need_data("RETR")
        if data is None:
            return
        double = self.double
        double.recorder.carried(data.row, typed, GET)
        path = double.host_path(self.cwd, typed)
        try:
            body = double.world.files.read(double.who(self.account), path)
        except (MissingError, DeniedError, IsDirectoryError, NotDirectoryError):
            self._step(f"RETR {typed}", "550", **{"as": self.account})
            self._reply("550", "Failed to open file.")
            return
        self.transfer = ("RETR", typed)
        self._step(f"RETR {typed}", "150", **{"as": self.account})
        self._reply("150", "Opening BINARY mode data connection.")
        data.reader.feed(body)
        data.reader.feed_eof()

    def _size(self, typed: str) -> None:
        double = self.double
        path = double.host_path(self.cwd, typed)
        try:
            node = double.world.files.stat(double.who(self.account), path)
        except (MissingError, DeniedError, NotDirectoryError):
            node = None
        if node is None or node.kind != "f":
            self._step(f"SIZE {typed}", "550")
            self._reply("550", "Could not get file size.")
            return
        self._step(f"SIZE {typed}", "213")
        self._reply("213", str(len(node.data)))

    def _quit(self, arg: str) -> None:
        self._step("QUIT", "221")
        self._reply("221", "Goodbye.")
        self.reader.feed_eof()

    def data_closed(self, data: _Data) -> None:
        """The client closed a data connection: a transfer on it ends with 226."""
        transfer = self.transfer
        if data is not self.data or transfer is None:
            return  # a refused command's data connection: nothing moved, no reply
        self.transfer = None
        verb, typed = transfer
        if verb == "STOR":
            # The file was opened (and permission checked) at STOR; the bytes go through
            # that open file, with no second check, as a write(2) on its descriptor does.
            opened, self.opened = self.opened, None
            assert opened is not None
            opened.data = bytes(data.received)
        elif data.received:
            raise self.double.ledger.fault("ftp", "bytes written on a RETR data connection")
        self._step(f"{verb} {typed}", "226", **{"as": self.account})
        self._reply("226", "Transfer complete.")


class FtpDouble:
    """The ftp server of one call, and every connection to it."""

    def __init__(self, world: World, recorder: Recorder, ledger: Ledger) -> None:
        self.world = world
        self.recorder = recorder
        self.ledger = ledger
        self.connections = 0
        self.listening: dict[int, _Control] = {}
        self.forwards: dict[int, str] = {}
        """Local port to the server address a forward reaches (see :meth:`forward`)."""

    # --- the server's facts ---

    def who(self, account: str | None) -> Who:
        if account is None:
            raise self.ledger.fault("ftp", "a file operation with no login")
        return self.world.accounts[account].who

    def server(self) -> FtpServer:
        """The world's ftp server (a connection is refused before this is asked without one)."""
        if self.world.ftp is None:
            raise self.ledger.fault("ftp", "the world has no ftp server")
        return self.world.ftp

    def login_dir(self, account: str) -> str:
        """Where *account* lands, as the server names it (``FtpServer.login_dir``)."""
        root, home = self.server().root, self.world.accounts[account].home
        if self.server().login_dir == "root":
            return "/"
        if root == "/":
            return home
        inside = posixpath.relpath(home, root)
        return "/" if inside.startswith("..") else posixpath.normpath("/" + inside)

    def host_path(self, cwd: str, typed: str) -> str:
        """*typed* as the server resolves it (against *cwd*, within its root), on the host."""
        seen = posixpath.normpath(posixpath.join(cwd, typed))
        seen = "/" + seen.lstrip("/")  # ".." never climbs above the server's "/"
        server = self.server()
        if not server.chroot:
            return seen
        return posixpath.normpath(server.root + seen)

    # --- connections ---

    def forward(self, address: str, port: int) -> int:
        """A local port that reaches *address*:*port* (a hop's forward of the control port)."""
        if port != FTP_PORT:
            raise self.ledger.fault("ftp", f"a forward to port {port} is not the ftp server")
        if not self.world.is_dialled_at(address):
            raise self.ledger.fault("ftp", f"a forward to {address}, not the host's address")
        local = FORWARD_PORTS + len(self.forwards)
        self.forwards[local] = address
        return local

    def listen(self, control: _Control) -> int:
        """A passive port for *control*'s next data connection.

        Contract: the port is reachable through the ssh double's ``open_connection``
        (a tunnelled data connection) only when *control* came in through a local port
        :meth:`forward` handed out; a control connection dialled directly gets a port
        reachable only by dialling it directly.
        """
        port = DATA_PORTS + len(self.listening)
        self.listening[port] = control
        if control.address in self.forwarded_addresses():
            from .double_ssh import current, serve_forward

            serve_forward(current(), control.address, port, lambda: self._data(port))
        return port

    def forwarded_addresses(self) -> set[str]:
        return set(self.forwards.values())

    def _data(self, port: int) -> tuple[_Reader, _Writer]:
        control = self.listening.get(port)
        if control is None or control.data is None or control.data.port != port:
            raise self.ledger.fault("ftp", f"nothing listens on data port {port}")
        return control.data.open()

    async def open_connection(self, client: Any, host: str, port: int) -> Any:
        with self.ledger.guarded("ftp open_connection", (ConnectionRefusedError,)):
            return self._open(host, port)

    def _open(self, host: str, port: int) -> tuple[_Reader, _Writer]:
        if port in self.listening:
            control = self.listening[port]
            if host != control.address:
                raise self.ledger.fault("ftp", f"a data connection to {host}:{port}")
            return self._data(port)
        if host in ("localhost", "127.0.0.1") and port in self.forwards:
            address = self.forwards[port]
        elif port == FTP_PORT:
            if not self.world.is_dialled_at(host):
                raise self.ledger.fault("ftp", f"a dial to {host}, not the host's address")
            address = host
        else:
            raise self.ledger.fault("ftp", f"no server is modelled at {host}:{port}")
        if self.world.ftp is None:
            self.recorder.step("ftp-connect", channel="f-", answer="refused")
            # connect(2) to a port nothing listens on: ECONNREFUSED.
            raise ConnectionRefusedError(111, "Connection refused")
        self.connections += 1
        control = _Control(self, self.connections, address)
        self.recorder.step("ftp-connect", channel=control.channel, answer="ok")
        return control.reader, control.writer


_CURRENT: "FtpDouble | None" = None
"""The double of the call being made, patched in by :func:`patches` while installed."""


def current() -> FtpDouble:
    """The ftp double of the call being made."""
    if _CURRENT is None:
        raise Ledger().fault("ftp", "no call is being made: there is no ftp double")
    return _CURRENT


def patches(world: World, recorder: Recorder, ledger: Ledger) -> list[Patch]:
    """Replace ``aioftp.Client._open_connection`` for the duration of ``installed()``."""
    import aioftp

    double = FtpDouble(world, recorder, ledger)
    register_ftp_steps()

    async def _open_connection(client: Any, host: str, port: int) -> Any:
        return await double.open_connection(client, host, port)

    return [
        Patch(aioftp.Client, "_open_connection", _open_connection),
        Patch(sys.modules[__name__], "_CURRENT", double),
    ]
