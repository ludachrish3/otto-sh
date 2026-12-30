"""A loopback telnet server that answers as a Zephyr shell does, at the pace a test sets.

Every line typed to it is answered as the recorded guests answer: a line end,
the output, then the prompt. A test says what a command prints and when, and
in which pieces the answer to otto's END line arrives. The peer keeps every
byte it was sent, and whether otto's connection ended before the peer had said
everything (the close that wedges a real console).
"""

import asyncio
import re
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from contextlib import suppress

from typing_extensions import Self

RED, RESET = b"\x1b[1;31m", b"\x1b[m"
PROMPT = b"\x1b[1;32m~$ \x1b[m"
AFTER_END = b": command not found\r\n" + RESET + PROMPT
"""What the shell still sends after the END token."""

_TELNET_COMMAND = re.compile(rb"\xff(?:\xfa.*?\xff\xf0|[\xfb-\xfe].|[^\xfa-\xff])", re.DOTALL)

Pieces = Callable[[], AsyncIterator[bytes]]


def at_once(*pieces: bytes, every: float = 0.0, after: float = 0.0) -> Pieces:
    """Return a script that sends *pieces*, waiting *after* first and *every* before the others."""

    async def send() -> AsyncIterator[bytes]:
        await asyncio.sleep(after)
        for n, piece in enumerate(pieces):
            if n:
                await asyncio.sleep(every)
            yield piece

    return send


class ZephyrPeer:
    """One listening shell; ``outputs`` and ``after_end`` are its script."""

    def __init__(self) -> None:
        self.outputs: dict[bytes, Pieces] = {}
        """What a command prints, line ends included, by the command's text."""
        self.after_end = at_once(AFTER_END)
        """How the rest of the END line's answer arrives."""
        self.before_a_line = 0.0
        """How long the peer takes to begin with each line it was typed."""
        self.begun: dict[bytes, asyncio.Event] = defaultdict(asyncio.Event)
        """Set once the peer has sent the first output of a command, by the command's text."""
        self.typed = bytearray()
        self.silent = asyncio.Event()
        """Set while the peer has said everything it has to say."""
        self.closed = asyncio.Event()
        self.closed_in_silence: bool | None = None
        self.reset = False
        self.end_connection = asyncio.Event()
        """A test sets it to have the peer hang up."""
        self._server: asyncio.AbstractServer | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        self._server.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.sockets[0].getsockname()[1]

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        lines: asyncio.Queue[bytes] = asyncio.Queue()
        answering = asyncio.create_task(self._answer(lines, writer))
        hanging_up = asyncio.create_task(self._hang_up(writer))
        self._tasks |= {asyncio.current_task(), answering, hanging_up}  # type: ignore[arg-type]
        self.silent.set()
        raw = b""
        try:
            while data := await reader.read(4096):
                raw = _TELNET_COMMAND.sub(b"", raw + data)
                self.typed += raw
                *whole, raw = re.split(rb"\r\n|\r\x00|\r|\n", raw)
                self.typed = self.typed[: len(self.typed) - len(raw)]
                for line in whole:
                    if line:
                        self.silent.clear()
                        lines.put_nowait(line)
        except ConnectionError:
            self.reset = True
        finally:
            self.closed_in_silence = self.silent.is_set()
            self.closed.set()
            answering.cancel()
            hanging_up.cancel()
            writer.close()

    async def _hang_up(self, writer: asyncio.StreamWriter) -> None:
        await self.end_connection.wait()
        writer.close()

    async def _answer(self, lines: "asyncio.Queue[bytes]", writer: asyncio.StreamWriter) -> None:
        with suppress(ConnectionError):
            while True:
                line = await lines.get()
                await asyncio.sleep(self.before_a_line)
                writer.write(b"\r\n")
                if line.startswith(b"__OTTO_"):
                    writer.write(RED + line)
                    is_end = line.endswith(b"_END__")
                    script = self.after_end if is_end else at_once(AFTER_END)
                    async for piece in script():
                        writer.write(piece)
                elif line == b"retval":
                    writer.write(b"0\r\n" + PROMPT)
                else:
                    async for piece in self.outputs.get(line, at_once())():
                        writer.write(piece)
                        self.begun[line].set()
                    writer.write(PROMPT)
                await writer.drain()
                if lines.empty():
                    self.silent.set()
