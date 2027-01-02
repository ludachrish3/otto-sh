"""The telnet double: telnetlib3's opener, and the far end of each line it opens.

Patched on the ``telnetlib3`` module, where otto's opener reaches it at
connect time, so otto's own option negotiation, NVT decoding and
single-client registration run on the protocol it builds. The double keeps
the library opener's signature, builds the protocol from the
``client_factory`` otto supplies, makes it with a socketless transport and
returns the protocol's own reader and writer once its negotiation ends.

The far end of a line is one of three, chosen by the port dialled:

- a telnet daemon: ``login:``, ``Password:``, then a shell as the account;
  three refused passwords close the connection;
- a console server's getty: the same dialogue, a bare line end reprints the
  prompt, a refused password returns to ``login:``, and Ctrl-D at the
  shell's top logs out back to ``login:``;
- a device shell with no login: a shell from the first byte.

A password is let in only where the world accepts it for that account over
``telnet``. After the login the line is a :class:`~._shell.Shell`. Every
telnet command the double does not model, and every transport call it does
not answer, is a fault.
"""

import asyncio
import inspect
import re
from typing import Any

from otto.host.command_frame import READY_SUFFIX, RECOVER_SUFFIX, SessionMarkers, ZephyrFrame

from . import device_fs
from ._install import Patch
from ._ledger import Ledger
from ._record import Recorder, register_steps
from ._shell import (
    INTERRUPT,
    Shell,
    answer_program_line,
    carriage,
    is_program,
    named_script,
    onlcr,
    shadowing,
)
from ._world import DeviceFacts, Line, World
from .su_model import account_shell_refusal

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
ECHO = 1


def login_prompt(world: World) -> str:
    """The login prompt a line of *world* shows: the host's name, then ``login:``."""
    return f"{world.hostname} login: "


PROMPT_PASSWORD = "Password: "
REFUSED = "\nLogin incorrect\n"
"""login(1)'s words, as the program writes them; the terminal makes each ``\\n`` CR LF."""
TELNETD_TRIES = 3
"""How many refused passwords a telnet daemon takes before it closes the connection."""

OPEN_OPTIONS = frozenset({"port", "encoding", "cols", "rows", "connect_timeout", "client_factory"})
"""What otto passes the opener; any other keyword is a fault."""

FACTORY_KEYWORDS = (
    "encoding",
    "encoding_errors",
    "force_binary",
    "term",
    "cols",
    "rows",
    "tspeed",
    "xdisploc",
    "shell",
    "connect_minwait",
    "connect_maxwait",
    "compression",
    "waiter_closed",
    "_waiter_connected",
    "limit",
    "send_environ",
)
"""The keywords the library's opener builds its protocol with."""

STEPS = (
    "line-connect",
    "line-login-prompt",
    "line-login",
    "line-login-refused",
    "line-logout",
    "line-close",
)


PROTOCOL_OF = {"telnetd": "telnet", "getty": "console"}
"""The ``World.passwords`` protocol a login on each kind of line is checked against."""


def _marker_pattern() -> "re.Pattern[str]":
    """otto's session marker tokens, whole: built from the product's own markers."""
    hole = "0SESSIONID0"
    m = SessionMarkers.for_session(session_id=hole)
    tokens = (m.ready, m.begin, m.end_prefix, m.recover)
    alternatives = "|".join(re.escape(t).replace(hole, "[0-9a-f]+") for t in tokens)
    return re.compile(f"(?:{alternatives})")


class _DeviceShell:
    """A Zephyr shell, line by line: otto's marker tokens rejected, ``retval``, the listed commands.

    It prints nothing when a client connects. After every executed line it
    starts a new line, prints the answer and then its prompt, as the recorded
    Zephyr UART shell does. It has no accounts. The line that hands the shell
    to a person at a ``login`` prints nothing; what is typed is never shown, as
    on the shell model's terminals (``_shell``'s stated limit).
    """

    interactive = True
    """It prompts for every line, so a person can be typing at it."""

    def __init__(self, far: "_FarEnd", facts: DeviceFacts) -> None:
        self.far = far
        self.facts = facts
        self.markers = _marker_pattern()
        m = SessionMarkers.for_session(session_id="0")
        self.begins = m.begin.removeprefix(m.prefix)
        """How the marker that opens a frame ends."""
        self.hand_back = ZephyrFrame().restore_interactive()
        """The line that hands the shell to a person, taken from the product, never restated."""
        self.status = 0
        self.program: str | None = None
        """The world's program holding the device shell's foreground, or ``None``."""
        self.prompt: str | None = None
        """The prompt the screen ends with while the shell waits for a line; else ``None``."""
        self._framed = False
        """Whether a frame of otto's is open: its BEGIN marker taken, its END not yet."""
        self._typed = ""
        far.recorder.shells.append(self)
        shadowed = shadowing(far.world, lambda line: named_script(device_fs.recognise(line)))
        if shadowed is not None:
            raise far.ledger.fault(f"device {far.channel}", shadowed)

    def write(self, text: str) -> None:
        self._typed += text
        *lines, self._typed = self._typed.split("\n")
        for line in lines:
            self._line(line)

    def mark_left_open(self) -> bool:
        """No framed command is ever left running: each line is answered as it is taken."""
        return False

    def _answer(self, text: str = "") -> None:
        """Start a new line, print *text*, then the prompt."""
        self.far.say(f"\n{text}{self.facts.prompt}")
        self.prompt = self.facts.prompt

    def _start(self, name: str) -> None:
        """Start a program the world lists, as the shell model does for a line no script knows.

        The device's shell hands it the line; it holds the foreground until its quit line.
        """
        far = self.far
        self.program = name
        far.recorder.step(
            "program-started", channel=far.channel, command=name, **{"as": self.facts.identity}
        )
        far.say(far.world.programs[name].prompt)

    def _to_program(self, line: str) -> None:
        """A line for the program in the foreground: the shared rule answers, the device prints."""
        far, name, who = self.far, self.program, self.facts.identity
        assert name is not None
        program = far.world.programs[name]
        answer = answer_program_line(
            program,
            name,
            line,
            user=who,
            cwd=None,
            umask=None,
            env=None,
            fault=lambda text: far.ledger.fault(f"device {far.channel}", text),
        )
        if answer.quit:
            far.recorder.step("program-quit", channel=far.channel, **{"as": who})
            self.program = None
            self.status = 0
            self._answer()
            return
        far.recorder.step("program-command", channel=far.channel, command=line, **{"as": who})
        assert answer.ran is not None
        far.recorder.ran.append({**answer.ran, "device": True})
        far.say(answer.output + program.prompt)

    def _line(self, line: str) -> None:
        far, recorder = self.far, self.far.recorder
        facts = self.facts
        self.prompt = None
        if self.program is not None:
            self._to_program(line)
            return
        if self.markers.fullmatch(line) is not None:
            if line.endswith((READY_SUFFIX, RECOVER_SUFFIX)):
                name = "handshake" if line.endswith(READY_SUFFIX) else "resync"
                recorder.step(name, channel=far.channel, **{"as": facts.identity})
            else:
                self._framed = line.endswith(self.begins)
            self.status = 1
            self._answer(f"{line}: command not found\n")
            return
        if line == "retval":
            self._answer(f"{self.status}\n")
            return
        if line == self.hand_back:
            recorder.step(
                "terminal-restored", channel=far.channel, line=line, **{"as": facts.identity}
            )
            self.status = 0
            self._answer()
            return
        found = device_fs.recognise(line)
        if found is not None:
            script, holes = found
            recorder.step(
                script.step,
                channel=far.channel,
                command=line,
                **carriage(script, holes),
                **{"as": facts.identity},
            )
            output, self.status = script.apply(far.world, holes)  # type: ignore[arg-type]
            self._answer(output)
            return
        if is_program(far.world, line):
            self._start(line)
            return
        if line not in facts.commands:
            raise far.ledger.fault(f"device {far.channel}", f"no device command {line!r}")
        output, self.status = facts.commands[line]
        recorder.step("ran", channel=far.channel, command=line, **{"as": facts.identity})
        entry = {
            "command": line,
            "user": facts.identity,
            "device": True,
            "cwd": None,
            "umask": None,
            "env": None,
            "output": output,
            "status": self.status,
        }
        if not self._framed:  # a person's line, at the prompt a login handed them
            entry |= {"typed": True, "prompt_before": facts.prompt, "prompt_after": facts.prompt}
        recorder.ran.append(entry)
        self._answer(f"{output}\n")


class _Transport:
    """The socketless transport the protocol is made with; it hands every write to the far end."""

    def __init__(self, far: "_FarEnd") -> None:
        self.far = far
        self.closing = False

    def write(self, data: bytes) -> None:
        with self.far.ledger.guarded("telnet write"):
            self.far.receive(bytes(data))

    def is_closing(self) -> bool:
        return self.closing

    def close(self) -> None:
        with self.far.ledger.guarded("telnet close"):
            self.far.closed_by_otto()

    def abort(self) -> None:
        self.close()

    def get_write_buffer_size(self) -> int:
        """Modelled: every write reaches the far end at once."""
        return 0

    def get_extra_info(self, name: str, default: object = None) -> object:
        if name not in self.far.extra:
            raise self.far.ledger.fault("telnet", f"get_extra_info({name!r}) is not modelled")
        return self.far.extra[name]

    def __getattr__(self, name: str) -> Any:
        raise self.far.ledger.fault("telnet", f"transport.{name} is not modelled")


class _FarEnd:
    """The far end of one line: its login dialogue, then a shell."""

    def __init__(
        self, double: "TelnetDouble", number: int, line: Line, host: str, port: int
    ) -> None:
        self.double = double
        self.world = double.world
        self.recorder = double.recorder
        self.ledger = double.ledger
        self.line = line
        self.channel = f"t{number}"
        self.port = port
        self.extra: dict[str, object] = {
            "peername": (host, port),
            "sockname": (self.world.local_ip, 40000 + number),
            "socket": None,
            "ssl_object": None,
            "sslcontext": None,
        }
        self.protocol: Any = None
        self.transport = _Transport(self)
        self.state = "login"
        self.account = ""
        self.refusals = 0
        self.shell: Shell | None = None
        self.device: _DeviceShell | None = None
        self._pending = bytearray()
        self._after_cr = False
        self._line = ""

    # --- the far end speaking ---

    def say(self, text: str) -> None:
        """Send *text*, as the program wrote it, to otto through the line's terminal.

        The terminal's output processing is ONLCR and nothing else: termios(3), "ONLCR
        (XSI) Map NL to CR-NL on output." Every ``\\n`` becomes CR LF; a ``\\r\\n`` the
        program wrote itself arrives as CR CR LF. Then telnet doubles 0xFF.
        """
        self._send_data(onlcr(text).encode())

    def _send_data(self, data: bytes) -> None:
        """Data bytes to otto, 0xFF doubled as telnet escapes it."""
        self.send(data.replace(b"\xff", b"\xff\xff"))

    def send(self, data: bytes) -> None:
        if data and self.protocol is not None and not self.transport.closing:
            self.protocol.data_received(data)

    def start(self) -> None:
        """The connection is made: greet as the line's kind does."""
        if self.line.kind == "device":
            assert self.line.device is not None  # the world's Line refuses a device without facts
            self.device = _DeviceShell(self, self.line.device)
            self.state = "device"
            return
        self._prompt_login()

    def _prompt_login(self) -> None:
        self.state = "login"
        self.recorder.step("line-login-prompt", channel=self.channel)
        self.say(login_prompt(self.world))

    def _shell_as(self, account: str) -> None:
        shell = Shell(self.world, self.recorder, self.ledger, user=account, channel=self.channel)
        refused = account_shell_refusal(shell, account, self.world.accounts[account].shell)
        if refused is not None:
            # login(1) runs the account's shell as sshd does: nologin prints and the session
            # ends; a getty asks for a login again, telnetd hangs up.
            self.say(refused[0])
            if self.line.kind == "getty":
                self._prompt_login()
            else:
                self._hang_up()
            return
        shell.on_output = self._pump
        self.shell = shell
        self.state = "shell"
        shell.terminal = True
        shell.start_interactive()  # a telnet or console line is a terminal

    def _pump(self) -> None:
        shell = self.shell
        if shell is None:
            return
        out = shell.read_available()  # through the terminal already (shell.terminal)
        if out:
            self._send_data(out)

    # --- otto typing ---

    def receive(self, data: bytes) -> None:
        """Bytes otto wrote: telnet commands answered, data read as a terminal line."""
        if self.state == "closed":
            raise self.ledger.fault(f"telnet {self.channel}", f"written after close: {data!r}")
        self._pending += data
        text = bytearray()
        buf = self._pending
        i = 0
        while i < len(buf):
            byte = buf[i]
            if byte != IAC:
                text.append(byte)
                i += 1
                continue
            if i + 1 >= len(buf):
                break
            command = buf[i + 1]
            if command == IAC:
                text.append(IAC)
                i += 2
                continue
            if command in (DO, DONT, WILL, WONT):
                if i + 2 >= len(buf):
                    break
                self._option(command, buf[i + 2])
                i += 3
                continue
            raise self.ledger.fault(
                f"telnet {self.channel}", f"telnet command {bytes(buf[i : i + 3])!r} not modelled"
            )
        del buf[:i]
        self._typed(text.decode("utf-8", "replace"))

    def _option(self, command: int, option: int) -> None:
        if command == DONT and option == ECHO:
            self.send(bytes((IAC, WONT, ECHO)))
            return
        raise self.ledger.fault(
            f"telnet {self.channel}", f"telnet option {command} {option} not modelled"
        )

    def _typed(self, text: str) -> None:
        """The terminal: CR, CR LF and CR NUL end a line; ^D on an empty line is end of input.

        Before a shell runs, the login dialogue reads line by line. A shell
        gets each write whole, its line ends made newlines, as the core's
        shell model takes a channel's chunks.
        """
        out = []
        for char in text:
            if self._after_cr:
                self._after_cr = False
                if char in "\n\x00":
                    continue
            if char == INTERRUPT and self.state != "shell":
                raise self.ledger.fault(f"telnet {self.channel}", "an interrupt is not modelled")
            self._after_cr = char == "\r"
            out.append("\n" if self._after_cr else char)
        typed = "".join(out)
        if self.state == "device":
            assert self.device is not None
            self.device.write(typed)
            return
        if self.state == "shell":
            self._to_shell(typed)
            return
        for char in typed:
            if self.state in ("closed", "shell"):
                raise self.ledger.fault(
                    f"telnet {self.channel}", f"typed ahead of the {self.state}: {typed!r}"
                )
            if char == "\n":
                self._end_line()
            elif char == "\x04":
                self._end_of_input_at_login()
            else:
                self._line += char

    def _end_of_input_at_login(self) -> None:
        """Ctrl-D before any shell: on a getty with nothing typed, a fresh getty and ``login:``.

        termios(3), VEOF: the first character of a line makes the reader's
        read(2) return 0, end of file. A getty that reads end of file at its
        login prompt exits and init starts a new one, which prints the issue
        text and a fresh prompt. Answer not verified: agetty(8) does not state
        what it does on a zero-length read (agetty reads the name itself, not
        through a canonical line, so it may treat the byte on its own), nor
        does it state the respawn; the respawn is init's. The issue text is
        modelled as an empty line.

        Not modelled, a fault: Ctrl-D after part of a name (termios says a
        canonical line hands the pending characters to the reader without a
        newline; what agetty does with them is not verified), Ctrl-D at the
        password prompt, and Ctrl-D at a telnet daemon's ``login:`` (login
        exits and the daemon closes the connection; no recipe reaches it).
        """
        if self.line.kind != "getty" or self.state != "login" or self._line:
            raise self.ledger.fault(
                f"telnet {self.channel}",
                f"end of input at the {self.line.kind}'s {self.state} after {self._line!r}",
            )
        self.say("\n")
        self._prompt_login()

    def _to_shell(self, typed: str) -> None:
        if typed == "\x04":
            self._end_of_input()
            return
        if "\x04" in typed:
            raise self.ledger.fault(f"telnet {self.channel}", f"an end of input inside {typed!r}")
        assert self.shell is not None
        self.shell.write(typed)
        self._after_shell()

    def _end_line(self) -> None:
        line, self._line = self._line, ""
        if self.state == "login":
            if not line:
                if self.line.kind == "getty":
                    self._prompt_login()
                    return
                raise self.ledger.fault(f"telnet {self.channel}", "an empty login name")
            self.account = line
            self.state = "password"
            self.say(PROMPT_PASSWORD)
            return
        if self.state == "password":
            self._password(line)
            return
        raise self.ledger.fault(f"telnet {self.channel}", f"a line at {self.state}: {line!r}")

    def _password(self, password: str) -> None:
        credential = self.recorder.credential_of(password)
        account = self.account
        if self.world.accepts(account, PROTOCOL_OF[self.line.kind], password):
            self.recorder.step(
                "line-login", channel=self.channel, account=account, credential=credential
            )
            self._shell_as(account)
            return
        self.recorder.step(
            "line-login-refused", channel=self.channel, account=account, credential=credential
        )
        self.refusals += 1
        self.say(REFUSED)
        if self.line.kind == "telnetd" and self.refusals >= TELNETD_TRIES:
            self._hang_up()
            return
        self._prompt_login()

    def _end_of_input(self) -> None:
        if self.state != "shell":
            raise self.ledger.fault(f"telnet {self.channel}", f"end of input at {self.state}")
        assert self.shell is not None
        if self.shell.pop():
            self.recorder.step("returned", channel=self.channel, **{"as": self.shell.user})
            return
        self._after_shell()

    def _after_shell(self) -> None:
        """The shell's top level exited: a getty logs out to ``login:``, anything else hangs up."""
        shell = self.shell
        if shell is None or not shell.ended:
            return
        self.shell = None
        self.recorder.step("line-logout", channel=self.channel, account=shell.user)
        if self.line.kind == "getty":
            if shell.ran and shell.ran[-1].get("typed"):
                # What the line shows after the shell is getty's, not the shell's: the
                # line that ended the shell has its answer cut there (``typed_answer``).
                shell.ran[-1]["followed_by"] = login_prompt(self.world)
            self.say("\n")
            self._prompt_login()
            return
        self._hang_up()

    def _hang_up(self) -> None:
        """The far end closes the connection: otto's reader reaches end of file."""
        self.state = "closed"
        self._lose()

    def closed_by_otto(self) -> None:
        if self.transport.closing:
            return
        if self.state != "closed":
            self.recorder.step("line-close", channel=self.channel)
        self.state = "closed"
        if self.shell is not None:
            self.shell.end()
        self._lose()

    def _lose(self) -> None:
        """Close the transport and tell the protocol once, on the next loop turn."""
        if self.transport.closing:
            return
        self.transport.closing = True
        asyncio.get_running_loop().call_soon(self.protocol.connection_lost, None)


class TelnetDouble:
    """Every telnet line of one call."""

    def __init__(self, world: World, recorder: Recorder, ledger: Ledger, real: Any) -> None:
        self.world = world
        self.recorder = recorder
        self.ledger = ledger
        self.signature = inspect.signature(real)
        self.ends: list[_FarEnd] = []

    def opener(self) -> Any:
        """The stand-in for ``telnetlib3.open_connection``, with the library's own signature."""

        async def open_connection(*args: Any, **kwargs: Any) -> Any:
            with self.ledger.guarded("telnet open"):
                far = self._open(*args, **kwargs)
            await far.protocol._waiter_connected
            return far.protocol.reader, far.protocol.writer

        open_connection.__signature__ = self.signature  # type: ignore[attr-defined]
        return open_connection

    def _open(self, *args: Any, **kwargs: Any) -> _FarEnd:
        unknown = sorted(set(kwargs) - OPEN_OPTIONS)
        if unknown or len(args) != 1:
            raise self.ledger.fault("telnet", f"open_connection with {args!r} {unknown!r}")
        bound = self.signature.bind(*args, **kwargs)
        bound.apply_defaults()
        given = bound.arguments
        host, port = str(given["host"]), int(given["port"])
        line = self.world_line(port)
        expected = line.address or self.world.address
        if not self.world.is_dialled_at(given["host"], line=line):
            raise self.ledger.fault(
                "telnet", f"an open of {host!r}:{port}, not the line's address {expected!r}"
            )
        if line.single_client and any(
            e.port == port and not e.transport.closing for e in self.ends
        ):
            raise self.ledger.fault("telnet", f"a second client on single-client port {port}")
        far = _FarEnd(self, len(self.ends) + 1, line, host, port)
        self.ends.append(far)
        self.recorder.step(
            "line-connect", channel=far.channel, host=host, port=port, line=line.kind
        )
        factory = given["client_factory"]
        if factory is None:
            raise self.ledger.fault("telnet", "an open with no client_factory")
        protocol = factory(**{name: given[name] for name in FACTORY_KEYWORDS})
        far.protocol = protocol
        protocol.connection_made(far.transport)
        far.start()
        return far

    def world_line(self, port: int) -> Line:
        if port not in self.world.lines:
            raise self.ledger.fault("telnet", f"nothing listens on port {port} in this world")
        return self.world.lines[port]


def patches(world: World, recorder: Recorder, ledger: Ledger) -> list[Patch]:
    """Replace ``telnetlib3.open_connection`` for the duration of ``installed()``."""
    import telnetlib3

    register_steps(*STEPS, *device_fs.STEPS)
    double = TelnetDouble(world, recorder, ledger, telnetlib3.open_connection)
    return [Patch(telnetlib3, "open_connection", double.opener())]
