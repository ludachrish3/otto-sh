"""A bash shell that runs ``sudo -S`` and ``su -c`` the way the real ones prompt.

It reads ``run``'s elevation lines and an ``exec``'s (the password on fd 3), and the
``su - <user>`` and ``exit`` of a user switch.

The elevation tests need the other end of a pty that behaves like sudo and su
around a password: the prompt arrives after the BEGIN marker (bash runs the
``echo BEGIN`` before it runs sudo), a wrong password makes sudo prompt again
(three tries) while su reports and exits, a cached sudo credential prompts for
nothing, and root is never asked by su. Ctrl+C abandons the command line, so
no END marker follows, and the recover probe is answered unless the shell is
told to stay wedged.

Writes are recorded as the wire carries them (``secret_wire.reveal``), so a
test can count how many times the password was typed. Replies are fed into a
stream the session reads one byte at a time, so the chunks the session sees
are the ones its combined pattern cuts, as on a real transport.
"""

import asyncio
import re
import shlex
from typing import Any

from pydantic import SecretStr

from otto.host.command_frame import RECOVER_SUFFIX
from otto.host.secret_wire import reveal
from otto.host.session import ShellSession
from tests._fixtures.fake_shell import BashFramed, end_record_for, parse_bash_frame, probe_marker

# `run`'s forms, and an exec's, which read the password on fd 3: sudo
# validates (`-v`) and then runs `sudo -n`; su may lead its command with
# `exec </dev/null; ` (privilege.PosixPrivilege._elevate).
_SUDO_RE = re.compile(
    r"\A(?:<&3 )?SUDO_PROMPT='([^']*)' sudo -S (?:-v \|\| exit; exec 3<&-; sudo -n )?(.*)\Z",
    re.DOTALL,
)
_SU_RE = re.compile(r"\A(?:<&3 3<&- )?su -c (.*)\Z", re.DOTALL)
_SU_EOF = "exec </dev/null; "
_SUDO_TRIES = 3
_SWITCH_RE = re.compile(r"\Asu - (\S+)\n\Z")


def mask(password: str) -> str:
    """Return what sudo 1.8.9 prints for a typed *password* with ``pwfeedback``, as recorded."""
    return "*" * len(password) + "\b \b" * len(password)


class ElevationShell:
    """The shell's state: who it is, what sudo has cached, what a command prints.

    Args:
        user: who the shell runs as; ``root`` is never prompted by su.
        password: the password sudo (for *user*) and su (for root) accept.
        cached: sudo has a cached credential, so it prompts for nothing.
        echo: the terminal echoes each typed line before running it.
        outputs: what a command prints, keyed by the command sudo or su runs;
            ``{prompt}`` in it becomes the prompt the sudo line set, which is
            what a command that reads sudo's environment could print.
        wedged: the recover probe is never answered.
        terminal: the shell has one, so sudo and su end the line of the prompt
            once the password is typed. On a pipe the output follows the prompt.
        feedback: sudo has ``pwfeedback`` on and is old enough to show it under
            ``-S``, which takes a terminal: a ``*`` for each byte of the password,
            then each of them erased (:func:`mask`).
        accounts: who ``su - <user>`` can become, with the password each asks for.
        asks_again: that ``su`` asks again after a wrong password (another PAM stack).
        ignores_interrupt: that ``su`` takes no Ctrl+C at its prompt, as shadow-utils' does.
    """

    def __init__(  # noqa: PLR0913 — one keyword per behaviour of the shell it stands in for
        self,
        *,
        user: str = "admin",
        password: str = "right-password",  # noqa: S107 — a test shell's accepted password
        cached: bool = False,
        echo: bool = False,
        outputs: dict[str, str] | None = None,
        wedged: bool = False,
        terminal: bool = True,
        feedback: bool = False,
        accounts: dict[str, str] | None = None,
        asks_again: bool = False,
        ignores_interrupt: bool = False,
    ) -> None:
        self.user = user
        self.password = password
        self.cached = cached
        self.echo = echo
        self.outputs = outputs or {}
        self.wedged = wedged
        self.terminal = terminal
        self.feedback = feedback
        self.accounts = accounts or {}
        self.asks_again = asks_again
        self.ignores_interrupt = ignores_interrupt
        self.names_user = True
        """That the host has ``id``, so an identity probe is answered with a name."""
        self.becoming: str | None = None
        self.tried: list[str] = []
        """Each line ``su - <user>`` read as a password."""
        self._callers: list[str] = []
        self.writes: list[str] = []
        self._pending: tuple[str, str, str, BashFramed] | None = None  # kind, prompt, cmd, end
        self._tries = 0
        self.prompt = ""

    def writes_of(self, text: str) -> int:
        """How many writes were exactly *text* and a newline: a password typed, and how often."""
        return self.writes.count(f"{text}\n")

    def wrote(self, text: str) -> str:
        """Record one write and return what the terminal prints in answer.

        An empty write puts nothing on the wire, so the shell never sees it.
        """
        if not text:
            return ""
        self.writes.append(text)
        if self._pending is not None:
            return self._answer_prompt(text)
        if self.becoming is not None:
            return self._answer_switch(text)
        if (switch := _SWITCH_RE.match(text)) is not None:
            self.becoming = switch.group(1)
            return "Password: "
        if text == "exit\n" and self._callers:
            self.user = self._callers.pop()
            return ""
        if (marker := probe_marker(text)) is not None and marker.endswith(RECOVER_SUFFIX):
            named = self.user if self.names_user else ""
            who = f"{named}__" if "$(id -un)" in text else ""
            return "" if self.wedged else f"{marker}0__{who}\n"
        if (framed := parse_bash_frame(text)) is not None:
            typed = text if self.echo else ""
            return f"{typed}{framed.begin}\n{self._start(framed.cmd, framed)}"
        return ""

    def _answer_switch(self, text: str) -> str:
        """What ``su - <user>`` says to *text*, typed at its prompt."""
        if text == "\x03":
            if self.ignores_interrupt:
                return ""
            self.becoming = None
            return "\n"
        self.tried.append(text.removesuffix("\n"))
        target, self.becoming = self.becoming or "", None
        if self.tried[-1] == self.accounts[target]:
            self._callers.append(self.user)
            self.user = target
            return "\n"
        if self.asks_again:
            self.becoming = target
            return "\nPassword: "
        return "\nsu: Authentication failure\n"

    def _start(self, body: str, end: BashFramed) -> str:
        if (m := _SUDO_RE.match(body)) is not None:
            self.prompt = m.group(1)
            if self.cached or self.user == "root":
                return self._finish(m.group(2), end)
            self._pending, self._tries = ("sudo", m.group(1), m.group(2), end), 0
            return m.group(1)
        if (m := _SU_RE.match(body)) is not None:
            inner = shlex.split(m.group(1))[0].removeprefix(_SU_EOF)
            if self.user == "root":
                return self._finish(inner, end)
            self._pending = ("su", "Password: ", inner, end)
            return "Password: "
        return self._finish(body, end)

    def _finish(self, cmd: str, end: BashFramed, code: int = 0) -> str:
        said = f"{self.user}\n" if cmd == "id -un" and cmd not in self.outputs else ""
        out = self.outputs.get(cmd, said).replace("{prompt}", self.prompt)
        return f"{out}{end_record_for(end, code)}\n"

    def _answer_prompt(self, text: str) -> str:
        assert self._pending is not None
        kind, prompt, cmd, end = self._pending
        if text == "\x03":
            self._pending = None
            return "^C\n"
        if text == f"{self.password}\n":
            self._pending = None
            shown = mask(self.password) if self.feedback and kind == "sudo" else ""
            return shown + ("\n" if self.terminal else "") + self._finish(cmd, end)
        if kind == "su":
            self._pending = None
            return "\nsu: Authentication failure\n" + f"{end_record_for(end, 1)}\n"
        self._tries += 1
        if self._tries < _SUDO_TRIES:
            return f"\nSorry, try again.\n{prompt}"
        self._pending = None
        return f"\nsudo: {_SUDO_TRIES} incorrect password attempts\n{end_record_for(end, 1)}\n"


class ElevationSession(ShellSession):
    """A ready :class:`ShellSession` over an :class:`ElevationShell`."""

    def __init__(self, shell: ElevationShell, **kw: Any) -> None:
        super().__init__(**kw)
        self.shell = shell
        self.current_user = shell.user
        self._stream = asyncio.StreamReader()
        self._initialized = True
        self._alive = True

    async def open_transport(self) -> None:
        return None

    async def write_transport(self, data: str | SecretStr) -> None:
        reply = self.shell.wrote(reveal(data))  # what the transport writes
        if reply:
            self._stream.feed_data(reply.encode())

    async def _take_unread(self) -> str:
        return ""

    async def read_transport_until(self, pattern: re.Pattern[str]) -> str:
        buf = ""
        while True:
            chunk = await self._stream.read(1)
            if not chunk:
                raise asyncio.IncompleteReadError(buf.encode(), None)
            buf += chunk.decode()
            if pattern.search(buf):
                return buf

    async def close(self) -> None:
        self._alive = False
        self._initialized = False


def attach(host: Any, session: ElevationSession) -> ElevationSession:
    """Make *session* *host*'s default shell, so ``host.run`` drives it as it would a real one."""
    host._live_session_mgr()._session = session
    return session


def attach_next(host: Any, session: ElevationSession) -> ElevationSession:
    """Make *session* the one *host* opens next, once its default shell is dead; return it."""

    async def confirmed(*_: Any, **__: Any) -> ElevationSession:
        return session

    host._live_session_mgr()._open_confirmed = confirmed
    return session
