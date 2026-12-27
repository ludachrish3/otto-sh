"""A Zephyr board's one shell on a loopback telnet port, for the tests of who holds its line.

The board serves one client at a time and closes any other the moment it
connects, as ``shell_telnet`` does. It keeps what the client typed into the
shell apart from the telnet protocol bytes around it, so a test can say
exactly what was typed on the board, and by when.
"""

import asyncio
import contextlib
import re
import shlex
import sys
from collections.abc import AsyncIterator

PROMPT = b"~$ "

_IAC, _SB, _SE = 0xFF, 0xFA, 0xF0
_WONT, _DO, _DONT, _ECHO, _NAWS = 0xFC, 0xFD, 0xFE, 0x01, 0x1F
_NEGOTIATES = range(0xFB, 0xFF)  # WILL, WONT, DO, DONT: each names one option


class ZephyrBoard:
    """One shell, one client, scripted commands.

    ``kernel version`` prints a version; ``wait`` prints ``waited`` once
    :attr:`release` is set; ``shell echo on`` and ``shell echo off`` switch
    :attr:`echo`; ``retval`` prints the last command's code; ``reboot`` drops
    the client; ``fs write``, ``fs read``, ``fs rm`` and ``fs trunc`` act on
    :attr:`files`; anything else is unknown, and is printed back without its
    quotes, as the shell's own parser hands it on.
    """

    def __init__(self) -> None:
        self.echo = False
        self.coloured = False
        """Whether the prompt and an error are coloured, as on a stock board."""
        self.busy = False
        """Whether some other client holds the shell: every connection is turned away."""
        self.chatty = False
        """Whether the shell prints without end while a client is on it."""
        self.greeting = b""
        """What the shell prints as a client connects; a stock board prints nothing."""
        self.hangs_up = False
        """Whether the board takes the client, prints its greeting and closes."""
        self.deaf = False
        """Whether ``shell echo on`` is answered and changes nothing."""
        self.asks_window_size = False
        """Whether the board asks a client that connects for its window size."""
        self.waits_on = ""
        """The start of a line that waits for :attr:`release` before it runs; empty is none."""
        self.prints_codes = False
        """Whether each line run is followed by its ``retCode = <n>``, as on the 2.7 boards."""
        self.pauses_after = b""
        """Bytes after which an answer breaks off for a moment, so a client reads it in two."""
        self.files: dict[str, bytearray] = {}
        self.release = asyncio.Event()
        self.lines: list[str] = []
        """Every line run on the shell, in order, over all clients."""
        self.keys = bytearray()
        """Every byte typed into the shell, telnet protocol bytes removed."""
        self.window_sizes = 0
        self.window_size_refusals = 0
        """How many times a client said it will not send its window size."""
        self.clients = 0
        """How many clients the shell has served."""
        self.turned_away = 0
        """How many connections were closed before a byte was sent."""
        self.held = False
        """Whether a client is on the shell now."""
        self._retval = 0
        self._line = bytearray()
        self._pending = b""

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Serve one connection."""
        for _ in range(5):  # the client before may have let go: let its end of stream arrive
            if not self.held:
                break
            await asyncio.sleep(0)
        if self.busy or self.held:
            self.turned_away += 1
            writer.close()
            return
        self.held = True
        self.clients += 1
        self._line.clear()
        self._pending = b""
        writer.write(self.greeting)
        if self.asks_window_size:
            writer.write(bytes([_IAC, _DO, _NAWS]))
        if self.hangs_up:
            self.held = False
            writer.close()
            return
        chatter = asyncio.create_task(self._chatter(writer)) if self.chatty else None
        try:
            while data := await reader.read(4096):
                for key in self._shell_bytes(data):
                    await self._key(key, writer)
                await writer.drain()
        finally:
            if chatter is not None:
                chatter.cancel()
            self.held = False
            writer.close()

    async def _chatter(self, writer: asyncio.StreamWriter) -> None:
        while True:
            writer.write(b"tick\r\n")
            await writer.drain()
            await asyncio.sleep(0.01)

    def _shell_bytes(self, data: bytes) -> bytes:
        """Return what *data* types into the shell, acting on the protocol bytes in it."""
        data = self._pending + data
        self._pending = b""
        shell = bytearray()
        i = 0
        while i < len(data):
            if data[i] != _IAC:
                shell.append(data[i])
                i += 1
                continue
            size = self._protocol_command(data[i:])
            if size == 0:  # not whole yet
                self._pending = data[i:]
                break
            i += size
        return bytes(shell)

    def _protocol_command(self, data: bytes) -> int:
        """Act on the telnet command *data* starts with; return its length, 0 when cut short."""
        if len(data) < 2:
            return 0
        if data[1] == _SB:
            end = data.find(bytes([_IAC, _SE]))
            if end == -1:
                return 0
            self.window_sizes += data[2] == _NAWS
            return end + 2
        if data[1] not in _NEGOTIATES:
            return 2
        if len(data) < 3:
            return 0
        if data[1:3] == bytes([_DONT, _ECHO]):
            self.echo = False
        self.window_size_refusals += data[1:3] == bytes([_WONT, _NAWS])
        return 3

    async def _key(self, key: int, writer: asyncio.StreamWriter) -> None:
        self.keys.append(key)
        if key not in b"\r\n":
            self._line.append(key)
            if self.echo:
                writer.write(bytes([key]))
            return
        line, self._line = self._line.decode(), bytearray()
        if line:
            self.lines.append(line)
            if line == "reboot":
                writer.close()
                return
            answer = await self._run(line)
            if self.prints_codes:
                answer += f"retCode = {self._retval}\r\n".encode()
            await self._say(b"\r\n" + answer, writer)
        writer.write(b"\x1b[1;32m" + PROMPT + b"\x1b[m" if self.coloured else PROMPT)

    async def _say(self, answer: bytes, writer: asyncio.StreamWriter) -> None:
        cut = answer.find(self.pauses_after) + len(self.pauses_after)
        if self.pauses_after and self.pauses_after in answer:
            writer.write(answer[:cut])
            await writer.drain()
            await asyncio.sleep(0.02)
            answer = answer[cut:]
        writer.write(answer)

    async def _run(self, line: str) -> bytes:
        if line == "retval":
            return f"{self._retval}\r\n".encode()
        self._retval = 0
        if self.waits_on and line.startswith(self.waits_on):
            await self.release.wait()
        if line in ("shell echo on", "shell echo off"):
            self.echo = line.endswith("on") and not self.deaf
            return b""
        if line.startswith("fs "):
            return self._fs(*line.split()[1:])
        if line == "kernel version":
            return b"Zephyr version 3.7.2\r\n"
        if line == "wait":
            await self.release.wait()
            return b"waited\r\n"
        self._retval = -8
        words = shlex.split(line)
        answer = f"{words[0]}: command not found\r\n"
        return (f"\x1b[1;31m{answer}\x1b[m" if self.coloured else answer).encode()

    def _fs(self, verb: str, path: str, *args: str) -> bytes:
        if verb == "write":
            offset, data = int(args[1]), bytes.fromhex("".join(args[2:]))
            self.files.setdefault(path, bytearray())[offset : offset + len(data)] = data
        elif verb == "trunc":
            del self.files[path][int(args[0]) :]
        elif verb == "rm":
            del self.files[path]
        elif verb == "read":
            data = bytes(self.files[path])
            return b"".join(
                f"{at:08X}  {data[at : at + 16].hex(' ')}\t.\r\n".encode()
                for at in range(0, len(data), 16)
            )
        return b""

    @property
    def typed(self) -> str:
        """What was typed on the shell, with every otto marker as ``<mark>``."""
        return re.sub(r"__OTTO_[0-9a-f]+_[A-Z]+__", "<mark>", self.keys.decode())


@contextlib.asynccontextmanager
async def zephyr_board() -> AsyncIterator[tuple[int, ZephyrBoard]]:
    """A :class:`ZephyrBoard` on loopback: yields its port and the board."""
    from tests._fixtures.loopback_servers import _StreamServer

    board = ZephyrBoard()
    server = _StreamServer()
    try:
        yield await server.start(board.handle), board
    finally:
        board.release.set()
        await server.close()


async def _serve() -> None:
    """Serve one coloured board, its port the first line printed, until the process is ended.

    With ``deaf`` as an argument, a board that never turns its echo on.
    """
    async with zephyr_board() as (port, board):
        board.coloured = True
        board.deaf = "deaf" in sys.argv[1:]
        sys.stdout.write(f"{port}\n")
        sys.stdout.flush()
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_serve())
