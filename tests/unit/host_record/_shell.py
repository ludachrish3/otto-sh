"""One strict model of a remote shell: lines in, named steps and answers out.

It is not a shell. It answers the handshake and the resync probe, reads a
frame with the readers in ``tests/_fixtures/fake_shell.py``, and recognises
each script otto types by its whole text (a :class:`Script`), applying that
script's effect to the world and to its own state: the user, the stack of
users a switch leaves, the working directory, the umask and the environment.

A line it does not know is a harness fault: the ledger records it, the
channel ends at once (its output reaches end of file, so no timeout of otto's
is waited out) and the write raises.

Rendered on a terminal channel: ONLCR (:func:`onlcr`), the prompt, ``logout`` /
``exit`` as an interactive bash leaves, and the not-found wording of the shell
reading the line. Not rendered (answer not verified, for the bed contract):

* terminal echo: otto's frame code turns it off (``stty -echo``) as its handshake's
  first act; before that a real terminal echoes every typed line, here none is.
* the ``N`` of ``line N`` beyond what the model counts: it counts the lines each shell
  level read (a nested shell restarts at 1). Rule: a chunk's command is on its first
  line (true of otto's frames), so it is worded with that line, and the chunk's other
  lines count after it is answered. Limit: a chunk whose command is on a later line,
  and a ``-c`` body past its first line.
* Ubuntu's ``command_not_found_handle`` (its "Command 'x' not found, did you mean").
* bracketed-paste bytes (``ESC [?2004h`` / ``l``) around a prompt when TERM is not dumb.
* a HOME of ``/`` in ``\\w``, and ``\\h`` cut at the hostname's first dot.
* which program ``/bin/sh`` is on an image: dash is assumed; any other name faults.

:data:`SCRIPTS`, ``_PATTERNS`` and ``_record.STEP_NAMES`` are process-global and only
grow (each script module registers once): a test that needs a script of its own
monkeypatches them rather than registering, so no other test sees it.
"""

import contextlib
import importlib
import posixpath
import re
import shlex
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from otto.host.command_frame import RECOVER_SUFFIX
from tests._fixtures.fake_shell import (
    BashFramed,
    end_record_for,
    parse_bash_frame,
    probe_marker,
    unquoted_body,
)
from tests.unit.host._session_feed import identity_handshake_reply

from ._files import Who
from ._ledger import HarnessFault, Ledger
from ._record import Recorder, carries
from ._world import GATED_TOOLS, ProgramFacts, World


def carriage(script: "Script", holes: dict[str, str]) -> dict[str, Any]:
    """The ``carries`` fields of *script*'s step (``_record.carries``), or none."""
    if script.carries is None:
        return {}
    hole, direction = script.carries
    words = shlex.split(holes[hole])
    return carries(words[0].removeprefix("if=") if words else "", direction)


INTERRUPT = "\x03"
"""The byte a terminal turns into SIGINT for its foreground: how otto stops a command."""


@dataclass(frozen=True)
class Script:
    """One script otto types, recognised by its whole text.

    *text* is the literal script with named holes written ``{name}`` (a
    lowercase name). *holes* declares what a hole must match at recognition
    (a regular expression, such as :data:`ACCOUNT_NAME`); a hole it does not
    name matches any text. *apply* changes the shell and the world as the
    script would, and returns what the script prints and its status.
    """

    step: str
    text: str
    apply: Callable[["Shell", dict[str, str]], tuple[str, int]]
    holes: Mapping[str, str] | None = None
    carries: tuple[str, str] | None = None
    """``(hole, direction)`` for a script that carries a payload: its step states
    ``carries`` with the path in *hole* (unquoted; a ``dd`` operand's ``if=`` dropped)."""

    def __post_init__(self) -> None:
        named = set(_HOLE.findall(self.text))
        undeclared = set(self.holes or {}) - named
        if undeclared:
            raise ValueError(f"script {self.text!r} declares holes it lacks: {sorted(undeclared)}")
        if self.holes is not None:
            object.__setattr__(self, "holes", MappingProxyType(dict(sorted(self.holes.items()))))

    def __hash__(self) -> int:
        return hash((self.step, self.text, self.apply, tuple((self.holes or {}).items())))

    @property
    def pattern(self) -> re.Pattern[str]:
        """Its whole-text pattern, each declared hole held to its own pattern."""
        return pattern_of(self.text, self.holes)


ACCOUNT_NAME = r"[a-z_](?:[a-z0-9_-]{0,31}|[a-z0-9_-]{0,30}\$)"
"""An account name as a hole matches it, and as :func:`is_account_name` checks it.

From useradd(8), CAVEATS: "Usernames may contain only lower and upper case letters,
digits, underscores, or dashes. They can end with a dollar sign. Dashes are not
allowed at the beginning of the username." and "Usernames may only be up to 32
characters long." (the ``$`` counted among the 32). Narrower in one
way: lower case only (the conservative ``NAME_REGEX`` default, and every account
a world declares). It leaves out upper-case letters, and does not refuse the
names useradd also refuses (all digits, ``.`` and ``..``), which no world uses.
"""


def is_account_name(text: str) -> bool:
    """Whether *text* is an account name (:data:`ACCOUNT_NAME`)."""
    return re.fullmatch(ACCOUNT_NAME, text) is not None


_HOLE = re.compile(r"\{([a-z_]+)\}")
SCRIPTS: list[Script] = []
_PATTERNS: dict[object, re.Pattern[str]] = {}

SCRIPT_MODULES: tuple[str, ...] = (
    "scripts_core",
    "scripts_elevation",
    "scripts_docker",
    "scripts_login",
    "scripts_transfer",
    "scripts_shell_backend",
    "scripts_nc",
)
"""The modules whose ``register()`` adds recognisers, in order."""
_LOADED: list[bool] = []


def register_scripts(*scripts: Script) -> None:
    """Add recognisers; the first whose text matches a line answers it."""
    SCRIPTS.extend(scripts)


def load_scripts() -> None:
    """Register every module's recognisers, once per process."""
    if _LOADED:
        return
    _LOADED.append(True)
    for name in SCRIPT_MODULES:
        importlib.import_module(f"{__package__}.{name}").register()


def pattern_of(text: str, holes: Mapping[str, str] | None = None) -> re.Pattern[str]:
    """The whole-text pattern of a script with holes; *holes* holds a named hole to its pattern."""
    key: object = text if not holes else (text, tuple(sorted(holes.items())))
    if key not in _PATTERNS:
        parts, last = [], 0
        for hole in _HOLE.finditer(text):
            parts.append(re.escape(text[last : hole.start()]))
            parts.append(f"(?P<{hole.group(1)}>{(holes or {}).get(hole.group(1), '.*?')})")
            last = hole.end()
        parts.append(re.escape(text[last:]))
        _PATTERNS[key] = re.compile("".join(parts), re.DOTALL)
    return _PATTERNS[key]


def recognise(text: str) -> tuple[Script, dict[str, str]] | None:
    """The recogniser whose whole text is *text*, and its holes."""
    for script in SCRIPTS:
        match = script.pattern.fullmatch(text)
        if match is not None:
            return script, match.groupdict()
    return None


@dataclass
class _Pending:
    """A prompt the shell printed and waits on an answer for."""

    prompt: str
    answer: Callable[[str], None]


OTTO_OWN_STEPS = frozenset({"userland-probe", "typed", "docker-exec", "terminal-restored"})
"""The steps of the scripts otto writes for itself inside a frame: its tool probes, the
elevation lines it types (``su - x``, ``exit``), the ``docker exec`` wrapper carrying a
command, the terminal restore. A frame entry of one of them is marked ``own``. The rule is
by the script, not by who typed: a user's command with the very text of one is marked
too (stated limit). Marked on a framed entry and on a typed line alike (otto types
``su - x`` at a login's prompt to reach the user); a marked entry a result matched is
checked as any other, so the mark only keeps leftovers off ``unmatched``."""


@dataclass
class _State:
    user: str
    cwd: str
    umask: int
    env: dict[str, str] = field(default_factory=dict)
    shell: str = "bash"
    """The name of the shell at this level (``bash``, ``sh``): it reads, prompts and words."""
    login: bool = True
    """Whether that shell is a login shell (argv0 ``-bash``)."""
    lines_read: int = 0
    """The lines that shell had read: a nested shell is a new process, counting from 1."""


def onlcr(text: str) -> str:
    """*text* as a terminal's output processing delivers it: ONLCR and nothing else.

    termios(3): "ONLCR (XSI) Map NL to CR-NL on output." Every ``\\n`` becomes CR LF; a
    ``\\r\\n`` a program wrote itself arrives as CR CR LF. The one mapping, for every
    double's terminal channel (an ssh pty, a telnet or console line).
    """
    return text.replace("\n", "\r\n")


PROMPTS = True
"""Whether an interactive shell on a terminal prints its prompt: the one switch for it."""


def default_prompt(world: World, user: str, cwd: str, shell: str | None = None) -> str:
    """The prompt an interactive *shell* of *user* prints in *cwd*, as a stock host sets it.

    *shell* is the name of the shell at that level (the pushed state's); by default the
    account's login shell. bash: Ubuntu 24.04's ``/etc/bash.bashrc`` line 21 and
    ``/etc/skel/.bashrc`` line 62 (the non-colour branch) set
    ``PS1='${debian_chroot:+($debian_chroot)}\\u@\\h:\\w\\$ '`` (no chroot here):
    ``alice@box:~$ ``, ``root@box:~# ``, the home directory written ``~``. Any other shell
    (``sh``, dash, BusyBox ash) with no PS1 set prints POSIX's default, ``$ `` (``# `` for
    root). Answer not verified for an image's ``/bin/sh``.
    """
    account = world.accounts[user]
    mark = "#" if account.uid == 0 else "$"
    if (shell or posixpath.basename(account.shell)) != "bash":
        return f"{mark} "
    home = account.home
    if cwd == home:
        where = "~"
    elif cwd.startswith(home.rstrip("/") + "/"):
        where = "~" + cwd[len(home.rstrip("/")) :]
    else:
        where = cwd
    return f"{user}@{world.hostname}:{where}{mark} "


class Shell:
    """The far end of one channel."""

    def __init__(
        self, world: World, recorder: Recorder, ledger: Ledger, *, user: str, channel: str
    ) -> None:
        self.world = world
        self.recorder = recorder
        self.ledger = ledger
        self.channel = channel
        account = world.accounts[user]
        self.user = user
        self.cwd = account.home
        self.umask = 0o022
        self.env = login_env(world, user)
        self.shell_name = posixpath.basename(account.shell)
        """The shell at the current level: it reads the line, prompts and words its errors."""
        self.login_shell = True
        """Whether it is a login shell: a session's first shell is (sshd, login(1))."""
        self.stack: list[_State] = []
        self.pending: _Pending | None = None
        self.ran: list[dict[str, object]] = []
        """Each command a frame ran: its text, who it ran as, where, and what it printed."""
        self._out = bytearray()
        self._answering: str | None = None
        """The line being answered, named in any fault raised while it is."""
        self._frame: BashFramed | None = None
        """The frame whose command is still running: its end record is not yet printed."""
        self._frame_entry: dict[str, object] | None = None
        self._transcript: list[str] = []
        """Everything printed inside the open frame before its command's own output: a
        prompt, the newline after its answer, what the asking program said, and all a
        foreground program printed. With that output, it is what otto read in the frame."""
        self._reader: Callable[[str], None] | None = None
        """The program in the foreground of the open frame, reading each next line."""
        self._typed = ""
        self.ended = False
        self.session_mark: str | None = None
        """The token the channel's opening command put in the shell's environment, if any:
        what otto's marked stop names to end this shell."""
        self.lost = False
        """The connection under this channel is gone: nothing more is read or answered."""
        self.connection: Any = None
        """The connection the channel is on, where the double has one."""
        self.terminal = False
        """The channel has a terminal; set by the double before :meth:`open_with`."""
        self._lines_read = 0
        """Lines this channel's shell has read itself (not answers read by a program)."""
        self._rest: tuple[int, int] = (0, 0)
        """The answered chunk's stack depth and its lines after the first, still to count."""
        self._read_by: list[str] = []
        """Shells a script says read the body it runs (:meth:`read_by`), innermost last."""
        self._status = 0
        """The status of the last line the shell itself executed: ``$?``."""
        self.interactive = False
        self._at_prompt = False
        self._prompt = ""
        """The last prompt this shell printed: the one the next typed line is typed at."""
        self._typed_entry: dict[str, object] | None = None
        """An interactive shell on a terminal: it prints its prompt each time it is ready for
        a line (:meth:`start_interactive`). A channel with no terminal never does."""
        self.ended_by: str | None = None
        """Who ended the channel: ``"shell"`` (its shell exited), ``"otto"`` (otto closed
        it) or ``"harness"`` (a fault cut the model off)."""
        self.exit_status: int | None = None
        """The status the shell exited with, as sshd sends it; ``None`` unless it exited."""
        self.on_output: Callable[[], None] | None = None
        recorder.shells.append(self)
        load_scripts()
        shadowed = shadowing(world, lambda line: named_script(recognise(line)))
        if shadowed is not None:
            raise self._fault(shadowed)

    # --- what a double calls ---

    def write(self, data: str) -> None:
        """Take one typed chunk; a whole line (ending in a newline) is answered."""
        if self.ended:
            raise self._fault(f"typed after the channel ended: {data!r}")
        self._typed += data
        if not self._typed.endswith("\n"):
            return
        text, self._typed = self._typed, ""
        self._answering = self._named(text)
        try:
            self._typed_entry = None
            self._answer(text)
            self._count_rest()
            self._ready()
            self._mark_typed()
        except HarnessFault:
            self._end("harness")
            raise
        except Exception as exc:
            self._end("harness")
            raise self._fault(f"{type(exc).__name__}: {exc}") from exc
        finally:
            self._answering = None

    def _named(self, text: str) -> str:
        """How a fault names *text*: the command a frame holds, the line, never a password."""
        if self.pending is not None:
            return "<the answer to a prompt>"
        framed = parse_bash_frame(text)
        return unquoted_body(framed.cmd) if framed is not None else text[:-1]

    def open_with(self, command: str) -> None:
        """The channel was opened with *command* in place of the login shell."""
        found = recognise(command)
        if found is None:
            raise self._fault(f"no recogniser for the opening command {command!r}")
        script, holes = found
        self.recorder.step(
            script.step,
            channel=self.channel,
            command=command,
            **carriage(script, holes),
            **{"as": self.user},
        )
        # sshd runs a channel's command as ``$SHELL -c <command>`` (sshd(8), LOGIN PROCESS:
        # "the command is run using the user's login shell"): that shell, started -c and not
        # a login shell, reads it, and is never interactive: no prompt, terminal or not.
        self.login_shell = False
        with self.read_by(self.shell_name):
            script.apply(self, holes)

    def read_available(self) -> bytes:
        """What the shell printed since the last read, through the terminal (:func:`onlcr`)
        when the channel has one."""
        out = bytes(self._out)
        self._out.clear()
        return onlcr(out.decode()).encode() if self.terminal else out

    def end(self) -> None:
        """The channel closed from otto's side."""
        self._end()

    def start_interactive(self) -> None:
        """The channel is a terminal and its shell interactive: it prints its prompt now
        and each time it is ready for the next line."""
        self.interactive = True
        self._ready()

    def _ready(self) -> None:
        """Print the prompt, where an interactive shell is back at reading a line.

        Not while a frame's command runs (a foreground program's prompt is its
        own), a prompt waits on an answer, or after the shell ended.
        """
        if not (PROMPTS and self.interactive) or self.ended:
            return
        if self._frame is not None or self.pending is not None or self._reader is not None:
            return
        if self.world.ps1 is not None:
            self._prompt = self.world.ps1(self.world, self.user, self.cwd)
        else:
            self._prompt = default_prompt(self.world, self.user, self.cwd, self.shell_name)
        self.print(self._prompt)
        self._at_prompt = True

    def _mark_typed(self) -> None:
        """Note on the typed line's entry where its answer ends on the terminal."""
        entry, self._typed_entry = self._typed_entry, None
        if entry is None:
            return
        if self.ended:
            entry["ended_shell"] = True
        elif PROMPTS and self.interactive:
            entry["prompt_after"] = self._prompt

    @property
    def prompt(self) -> str | None:
        """The prompt text this shell printed, as the terminal shows it (:func:`onlcr` on a
        terminal channel), while :attr:`at_prompt`; else ``None``."""
        if not self.at_prompt:
            return None
        return onlcr(self._prompt) if self.terminal else self._prompt

    @property
    def at_prompt(self) -> bool:
        """Whether this shell's last output is its prompt and it waits for a line.

        The model's own knowledge of what it printed: the one answer to "does the
        screen end with this shell's prompt" (any account, any directory, a
        container's shell included), for a scripted keyboard to ask in place of
        matching text.
        """
        return self._at_prompt and not self.ended

    @property
    def who(self) -> Who:
        """The current user as the file model checks it: the one answer for every script."""
        return self.world.accounts[self.user].who

    @property
    def stdin_at_eof(self) -> bool:
        """Whether a program reading its standard input now gets end of file.

        True while a frame runs whose command otto gave ``</dev/null``: an ``exec``
        gives its command no input unless the call answers prompts (``expects``), the product's
        ``ExecInput.stdin_eof``, read off the frame.
        A program that reads its input, such as ``sudo -S`` with no
        redirection of its own, then fails at once rather than waiting.
        """
        return self._frame is not None and self._frame.stdin_eof

    # --- what a recogniser calls ---

    def print(self, text: str) -> None:
        """Put *text* on the channel's output."""
        self._at_prompt = False
        if self._frame is not None:
            self._transcript.append(text)
        self._out += text.encode()
        if self.on_output is not None:
            self.on_output()

    def ask(self, prompt: str, answer: Callable[[str], None]) -> None:
        """Print *prompt* and give the next typed line to *answer*."""
        self.recorder.step("prompt", channel=self.channel, prompt=prompt, **{"as": self.user})
        self.pending = _Pending(prompt, answer)
        self.print(prompt)

    def take_next_line(self, handler: Callable[[str], None]) -> None:
        """Give the next whole line to *handler*, printing and recording nothing.

        For a far end that acts once otto has typed one more line, such as a
        channel whose refusal reaches otto after its first line. A line
        already waited on is a fault: the first answer would be lost.
        """
        if self.pending is not None:
            raise self._fault("a next line was taken while another wait was pending")
        self.pending = _Pending("", handler)

    def foreground(self, reader: Callable[[str], None]) -> None:
        """From a framed script: its command keeps running and reads each next line itself.

        A program in the foreground: every line otto types goes to *reader*
        (strict: it faults on a line it does not know) until the program
        calls :meth:`exit_foreground`, which ends the frame. A prompt the
        program asks with :meth:`ask` is answered first, as at any time.
        """
        if self._frame is None:
            raise self._fault("a program was put in the foreground outside a frame")
        if self._reader is not None:
            raise self._fault("a program was put in the foreground over another")
        self._reader = reader

    def exit_foreground(self, output: str, status: int) -> None:
        """The foreground program exited with *status*: the command's *output*, the frame's end."""
        if self._reader is None:
            raise self._fault("no program is in the foreground")
        self._reader = None
        entry = self.open_entry()
        entry["output"], entry["status"] = output, status
        self._close_frame()

    def open_entry(self) -> dict[str, object]:
        """The open frame's entry in :attr:`ran`, where a command that answers later sets
        its output and status. No open frame is a fault."""
        if self._frame_entry is None:
            raise self._fault("no framed command is running")
        return self._frame_entry

    @property
    def frame_open(self) -> bool:
        """Whether a framed command is still running (asking, or a program in the foreground)."""
        return self._frame is not None

    def mark_left_open(self) -> bool:
        """The call ended with this channel's frame still running: mark its entry.

        The entry gets ``open_at_call_end``: whatever ends it later, the call's
        outcome was read while it ran, so no check takes it as finished.
        ``False`` when no frame is open or the channel has ended.
        """
        if self._frame_entry is None or self.ended:
            return False
        self._frame_entry["open_at_call_end"] = True
        return True

    def push(self, user: str, *, login: bool, shell_path: str | None = None) -> None:
        """Become *user* in a nested shell, with the environment su(1) gives it.

        *shell_path* is the nested shell (``/bin/sh`` for ``su -s /bin/sh``); by default
        *user*'s login shell. It is the one that reads, prompts and words its errors until
        :meth:`pop`, and ``SHELL`` names it (util-linux su sets ``SHELL`` to the shell it
        runs); *login* also makes it a login shell.

        From ``man su`` on this machine (util-linux 2.39), DESCRIPTION lines
        16-18: without ``--login`` su "defaults to not change the current
        directory and to only set the environment variables HOME and SHELL
        (plus USER and LOGNAME if the target user is not root)". With *login*
        (``-``, ``-l``, ``--login``), OPTIONS: it clears the environment, sets
        HOME, SHELL, USER, LOGNAME and PATH, and changes to the home directory.

        Not modelled for a login switch: TERM kept and PATH reset, since the
        model's environment holds neither; nothing recorded reads them (the
        baseline command echoes HOME, USER, LOGNAME and SHELL). PAM's final
        changes (pam_getenvlist) are not modelled either.
        """
        self.stack.append(
            _State(
                self.user,
                self.cwd,
                self.umask,
                dict(self.env),
                self.shell_name,
                self.login_shell,
                self._lines_read,
            )
        )
        self._lines_read = 0
        self.user = user
        account = self.world.accounts[user]
        runs = shell_path or account.shell
        self.shell_name = posixpath.basename(runs)
        self.login_shell = login
        if login:
            self.cwd = account.home
            self.umask = 0o022
            self.env = {**login_env(self.world, user), "SHELL": runs}
        else:
            env = {**self.env, "HOME": account.home, "SHELL": runs}
            if user != "root":
                env.update(USER=user, LOGNAME=user)
            self.env = env

    def exec_interactive(self, shell_name: str) -> None:
        """The channel's command exec'd *shell_name* on the terminal, as its new process: a
        container's ``sh`` through ``docker exec -it``. Not a login shell; interactive
        when the channel has a terminal, so it prints its own prompt (its name decides
        the prompt and its wording), and its lines count from 1.
        """
        self.shell_name = shell_name
        self.login_shell = False
        self._lines_read = 0
        if self.terminal:
            self.start_interactive()

    def pop(self) -> bool:
        """Leave the nested shell; ``False`` when there is none, and the channel ends.

        The base shell exits as ``exit`` with no argument does: bash(1), SHELL
        BUILTIN COMMANDS, ``exit [n]``: "If n is omitted, the exit status is that
        of the last command executed" (0 when none ran). The far side ending the
        channel is the step ``channel-exit``, with that status.
        """
        if not self.stack:
            self.program_exited(self.last_status)
            return False
        state = self.stack.pop()
        self.user, self.cwd, self.umask, self.env = state.user, state.cwd, state.umask, state.env
        self.shell_name, self.login_shell = state.shell, state.login
        self._lines_read = state.lines_read
        return True

    def fault(self, detail: str) -> HarnessFault:
        """A fault on this channel, recorded; the caller raises it."""
        return self._fault(detail)

    # --- inside ---

    def _fault(self, detail: str) -> HarnessFault:
        if self._answering is not None and repr(self._answering) not in detail:
            detail = f"{detail} (answering {self._answering!r})"
        return self.ledger.fault(f"shell {self.channel}", detail)

    @property
    def last_status(self) -> int:
        """``$?``: the status of the last line the shell itself executed.

        bash(1), SHELL BUILTIN COMMANDS, ``exit [n]``: "If n is omitted, the exit
        status is that of the last command executed." After an otto frame that is
        the frame's own trailing ``echo "<end>$?__"`` (command_frame.py), so 0, not
        the framed command's; after a typed line, that line's; 0 before any line.
        """
        return self._status

    def program_exited(self, status: int) -> None:
        """The channel's program ended with *status*: sshd sends it as the exit status.

        The far side ends the channel (step ``channel-exit``), as a shell's ``exit``
        does, or a program the channel was opened with (``docker exec``'s refusal).
        """
        self.recorder.step("channel-exit", channel=self.channel, status=status)
        self.exit_status = status
        self._end("shell")

    @contextlib.contextmanager
    def read_by(self, shell_name: str) -> Iterator[None]:
        """The body a script is about to run is read by *shell_name*, started ``-c``.

        For ``sh -c <body>``, ``su -s /bin/sh -c``: inside, :meth:`line_reader` (and
        so :func:`not_found`) names that shell. Always unwinds.
        """
        self._read_by.append(shell_name)
        try:
            yield
        finally:
            self._read_by.pop()

    def line_reader(self) -> "LineReader":
        """The shell reading the current line: which, how it was started, and the line number.

        The current account's login shell, interactive on a terminal (after
        :meth:`start_interactive`) or reading its input otherwise; inside
        :meth:`read_by`, that shell started ``-c`` (its line 1).
        """
        if self._read_by:
            return LineReader(self._read_by[-1], "-c", 1)
        mode = "interactive" if self.interactive else "stdin"
        return LineReader(self.shell_name, mode, self._lines_read, self.login_shell)

    def line_number(self, reader: "LineReader") -> int:
        """*reader*'s line number as an error message words it; a fault when none is read yet."""
        if reader.line < 1:
            raise self.fault(f"{reader.shell} has read no line yet: its line number is unknown")
        return reader.line

    def leaving_words(self) -> str:
        """What the current shell prints as ``exit`` ends it: an interactive bash says
        ``logout`` when it is a login shell and ``exit`` when not; dash, nothing.

        bash(1), SHELL BUILTIN COMMANDS, ``logout``: "Exit a login shell." Observed on this
        machine under script(1): ``bash --login -i`` printed ``logout``, ``bash -i``
        printed ``exit``, ``sh -i`` (dash) printed nothing.
        """
        if not self.interactive or self.shell_name != "bash":
            return ""
        return "logout\n" if self.login_shell else "exit\n"

    def _count_rest(self) -> None:
        """Add the answered chunk's lines after its first to the shell that read it."""
        (depth, rest), self._rest = self._rest, (0, 0)
        if rest <= 0:
            return
        if depth == len(self.stack):
            self._lines_read += rest
        elif depth < len(self.stack):
            self.stack[depth].lines_read += rest  # the reader is now an outer level

    def _end(self, by: str = "otto") -> None:
        if not self.ended:
            self.ended = True
            self.ended_by = by
            if self._frame is not None and self._frame_entry is not None:
                # A fault inside the starting script ends the channel before its entry
                # exists; only a command already running is cut off.
                self._cut_off()
            if self.on_output is not None:
                self.on_output()

    def _answer(self, text: str) -> None:
        if self.pending is not None and self._frame is None and text.startswith(INTERRUPT):
            # Ctrl+C at a password prompt ends what asks: a new line, then the shell.
            # Measured: util-linux su 2.34, 2.37 and 2.41.
            self.pending, self._status = None, 130
            self.print("\n")
        if self.pending is not None:
            pending, self.pending = self.pending, None
            if self._frame is not None and pending.prompt:
                self._answer_in_frame(pending, text[:-1])
            else:
                pending.answer(text[:-1])
            return
        if self._reader is not None:
            self._reader(text[:-1])
            return
        # The command is read on the chunk's first line (otto's frames put it there): it
        # is that line while it runs; the chunk's other lines are counted once it is
        # answered (:meth:`_count_rest`), so the next chunk starts after them.
        if text.startswith(INTERRUPT):
            # Ctrl+C at a terminal: the line discipline signals the foreground and drops
            # nothing typed after it. At an idle prompt it interrupts nothing.
            if self._frame is not None:
                raise self._fault("an interrupt of a running command is not modelled")
            text = text[len(INTERRUPT) :]
        self._lines_read += 1
        self._rest = (len(self.stack), text.count("\n") - 1)
        framed = parse_bash_frame(text)
        marker = probe_marker(text) if framed is None else None
        if marker is not None:
            if marker.endswith(RECOVER_SUFFIX):
                self.recorder.step("resync", channel=self.channel, **{"as": self.user})
                self.print(f"{marker}0__{self.user}__\n")
            else:
                self.recorder.step("handshake", channel=self.channel, **{"as": self.user})
                self.print(identity_handshake_reply(marker))
            self._status = 0  # a probe's last command is an echo
            return
        if framed is not None:
            self._run_framed(framed)
            return
        line = text[:-1]
        found = recognise(line)
        if found is None:
            raise self._fault(f"no recogniser for the line {line!r}")
        script, holes = found
        self.recorder.step(
            script.step,
            channel=self.channel,
            line=line,
            **carriage(script, holes),
            **{"as": self.user},
        )
        ran_as = {"user": self.user, "cwd": self.cwd, "umask": self.umask, "env": dict(self.env)}
        prompt_before = self._prompt if PROMPTS and self.interactive else ""
        output, status = script.apply(self, holes)
        self._status = status
        # A typed line is checked as a framed command is; ``typed`` tells it apart: its
        # output is what the terminal showed, with no end record around it.
        entry: dict[str, object] = {
            "command": line,
            **ran_as,
            "output": output,
            "status": status,
            "typed": True,
            "prompt_before": prompt_before,
        }
        if script.step in OTTO_OWN_STEPS:
            entry["own"] = True
        self._typed_entry = entry
        self.ran.append(entry)
        self.recorder.ran.append(entry)
        if output:
            self.print(output)

    def _run_framed(self, framed: BashFramed) -> None:
        """Run a frame's command; its end record waits while it asks or holds the foreground."""
        self.print(f"{framed.begin}\n")
        command = unquoted_body(framed.cmd)
        found = recognise(command)
        if found is None and is_program(self.world, command):
            found = _START_PROGRAM, {"program": command}
        if found is None:
            raise self._fault(f"no recogniser for the command {command!r}")
        script, holes = found
        ran_as = {"user": self.user, "cwd": self.cwd, "umask": self.umask, "env": dict(self.env)}
        self.recorder.step(
            script.step,
            channel=self.channel,
            command=command,
            **carriage(script, holes),
            **{"as": self.user},
        )
        self._frame = framed
        output, status = script.apply(self, holes)
        # Kept after the script ran, so ``ran[-1]`` is this command's entry for
        # a script that answers later, as it always was.
        entry: dict[str, object] = {
            "command": command,
            **ran_as,
            "output": output,
            "status": status,
        }
        if script.step in OTTO_OWN_STEPS:
            entry["own"] = True
        self.ran.append(entry)
        self.recorder.ran.append(entry)
        self._frame_entry = entry
        if self.pending is None and self._reader is None:
            self._close_frame()

    def _close_frame(self) -> None:
        """Print the open frame's command output and end record.

        The entry's output is then what otto read inside the frame: the
        prefix already printed, then the command's own output.
        """
        framed, self._frame = self._frame, None
        entry, self._frame_entry = self._frame_entry, None
        shown, self._transcript = "".join(self._transcript), []
        assert framed is not None
        assert entry is not None
        self.print(str(entry["output"]) + end_record_for(framed, int(entry["status"])) + "\n")
        entry["output"] = f"{shown}{entry['output']}"
        self._status = 0  # the frame's last command is its trailing echo of the end record

    def _cut_off(self) -> None:
        """The channel ended while a framed command ran: the frame never ends.

        Not a fault: the far end ended it (otto closed the channel, or the
        command's host went away). The step says whether a program held the
        foreground or the command was waiting on an answer. The entry keeps
        what otto read so far and no status, marked cut off.
        """
        step = "ended-in-foreground" if self._reader is not None else "ended-while-asking"
        self.recorder.step(step, channel=self.channel, **{"as": self.user})
        entry, self._frame_entry = self._frame_entry, None
        assert entry is not None
        entry.pop("status", None)
        entry["output"] = "".join(self._transcript)
        entry["cut_off"] = True
        self._frame, self._reader, self.pending, self._transcript = None, None, None, []

    def _answer_in_frame(self, pending: _Pending, text: str) -> None:
        """A framed command asked a password: the answer, then, unless it asks again, its end.

        As a terminal shows it: the prompt, the newline the asking program
        prints once it has read the password (not echoed), whatever it says
        then, and the command's own output. That is the output otto reads.
        """
        self.print("\n")
        pending.answer(text)
        if self.pending is not None or self._reader is not None:
            return
        self._close_frame()


class _Program:
    """A program the world lists, in the foreground: it answers its table and exits on its quit."""

    def __init__(self, shell: Shell, name: str) -> None:
        self.shell = shell
        self.name = name
        self.facts = shell.world.programs[name]

    def line(self, text: str) -> None:
        shell, facts = self.shell, self.facts
        answer = answer_program_line(
            facts,
            self.name,
            text,
            user=shell.user,
            cwd=shell.cwd,
            umask=shell.umask,
            env=shell.env,
            fault=shell.fault,
        )
        if answer.quit:
            shell.recorder.step("program-quit", channel=shell.channel, **{"as": shell.user})
            shell.exit_foreground("", 0)
            return
        shell.recorder.step(
            "program-command", channel=shell.channel, command=text, **{"as": shell.user}
        )
        assert answer.ran is not None
        shell.recorder.ran.append(answer.ran)
        shell.print(answer.output + facts.prompt)


@dataclass(frozen=True)
class ProgramAnswer:
    """What a program of the world answers to one line (:func:`answer_program_line`)."""

    output: str
    status: int
    quit: bool
    """The line was the program's quit: it exits, answering nothing."""
    ran: dict[str, object] | None
    """The ``ran`` entry for the line (``program: True``, its user the one it runs as);
    ``None`` on quit."""


def is_program(world: World, line: str) -> bool:
    """Whether *line* starts a program the world states: the one rule, for every shell."""
    return line in world.programs


def answer_program_line(
    facts: ProgramFacts,
    name: str,
    line: str,
    *,
    user: str,
    cwd: str | None,
    umask: int | None,
    env: Mapping[str, str] | None,
    fault: Callable[[str], BaseException],
) -> ProgramAnswer:
    """The program *name*'s answer to *line*, by its table: quit, an answer, or a fault.

    A line its table does not hold raises ``fault(...)`` (the caller's, so the fault is
    recorded on its channel). The caller keeps only how it prints and records steps.
    A caller with no working directory, umask or environment (a device) passes ``None``;
    the ``ran`` entry says ``None`` for it.
    """
    if facts.quit is not None and line == facts.quit:
        return ProgramAnswer("", 0, True, None)
    answer = facts.commands.get(line)
    if answer is None:
        raise fault(f"{name} does not answer {line!r}")
    output, status = answer
    ran: dict[str, object] = {
        "command": line,
        "user": user,
        "cwd": cwd,
        "umask": umask,
        "env": None if env is None else dict(env),
        "output": output,
        "status": status,
        "program": True,
    }
    return ProgramAnswer(output, status, False, ran)


def shadowing(world: World, recognises: "Callable[[str], str | None]") -> str | None:
    """The fault text when a program the world states is shadowed by a recogniser, else None.

    *recognises* is the caller's own: the line's recognising script named (``text (step)``),
    or ``None``. A double with its own recognisers (a device's) passes them.
    """
    for program in world.programs:
        found = recognises(program)
        if found is not None:
            return f"the world's program {program!r} is shadowed by the script {found}"
    return None


def named_script(found: "tuple[Script, dict[str, str]] | None") -> str | None:
    """A recogniser's match named as :func:`shadowing` says it (``'text' (step)``), or None."""
    return None if found is None else f"{found[0].text!r} ({found[0].step})"


def _start_program(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    program = _Program(shell, holes["program"])
    shell.foreground(program.line)
    shell.print(program.facts.prompt)
    return "", 0


_START_PROGRAM = Script("program-started", "{program}", _start_program)
"""A framed command no script knows that names a program of the world: it starts that program.

Never in :data:`SCRIPTS`; the shell tries it only once no script matched, and only for a
name the world lists, so the model stays strict.
"""


NOT_FOUND_STATUS = 127
"""Every shell's status for a command it cannot find (POSIX, "Command Search and Execution")."""


@dataclass(frozen=True)
class LineReader:
    """The shell reading the current line (:meth:`Shell.line_reader`)."""

    shell: str
    """Its name: ``bash``, ``sh``, ``dash``..."""
    mode: str
    """``"interactive"`` (on a terminal), ``"-c"`` (started with a command) or ``"stdin"``."""
    line: int
    """The number of the line it is reading, as it counts lines: 1 for ``-c``."""
    login: bool = False
    """A login shell: argv0 ``-bash``, the name it words its errors with."""


def not_found(shell: "Shell", tool: str) -> tuple[str, int]:
    """What the shell reading the line prints, and its status, when *tool* is not there.

    Worded by :meth:`Shell.line_reader`. Observed on this machine (Ubuntu 24.04,
    bash 5.2.21, ``/bin/sh`` is dash):

    * bash, interactive: ``bash -i -c nosuchcmd_xyz </dev/null`` printed
      ``bash: nosuchcmd_xyz: command not found``. Answer not verified over a terminal.
    * bash ``-c``: ``bash -c nosuchcmd_xyz`` printed
      ``bash: line 1: nosuchcmd_xyz: command not found``.
    * bash reading its input: ``bash: line N: ...``, N the number of lines it has read
      (bash(1), LINENO). Answer not verified.
    * dash, ``-c``: ``sh -c nosuchcmd_xyz`` printed ``sh: 1: nosuchcmd_xyz: not found``;
      reading its input or interactive, ``sh: N: ...`` with N the lines read (answer not
      verified).

    A shell with no wording here, or a line number the model cannot know (no line
    read yet), is a fault.
    """
    reader_ = shell.line_reader()
    if reader_.shell == "bash":
        # A login shell's argv0 is ``-bash``: ``exec -a -bash bash -i`` printed
        # ``-bash: nosuchx_q: command not found`` on this machine.
        name = "-bash" if reader_.login else "bash"
        if reader_.mode == "interactive":
            text = f"{name}: {tool}: command not found\n"
        else:
            text = f"{name}: line {shell.line_number(reader_)}: {tool}: command not found\n"
    elif reader_.shell in ("sh", "dash"):
        text = f"sh: {shell.line_number(reader_)}: {tool}: not found\n"
    else:
        raise shell.fault(f"no not-found wording for the shell {reader_.shell!r} ({tool!r})")
    return text, NOT_FOUND_STATUS


BUILTINS = frozenset({"echo"})
"""Shell builtins otto asks about: always there; ``command -v`` prints the bare name
(bash(1), ``command -v``: "a ... builtin ... the name is printed"; dash the same)."""


def has_tool(shell: "Shell", name: str) -> bool:
    """Whether the host has the tool *name*: the one answer, from the world.

    A name the world does not speak about (not in :data:`_world.GATED_TOOLS`) is a
    harness fault: whoever asks needs to know, and the world has not said.
    """
    if name in BUILTINS:
        return True
    if name not in GATED_TOOLS:
        raise shell.fault(f"the world does not speak about the tool {name!r}")
    return name in shell.world.tools


def handed_tool_missing(shell: "Shell", name: str) -> bool:
    """Whether the first word *name* of a command handed to ``sudo`` or ``su`` is missing.

    A name the world speaks about is answered by :func:`has_tool`; any other is taken
    as present, and the recogniser that then reads the command answers it or faults.
    """
    return name in GATED_TOOLS and not has_tool(shell, name)


def login_env(world: World, user: str) -> dict[str, str]:
    """The environment a login shell of *user* starts with."""
    account = world.accounts[user]
    return {"HOME": account.home, "USER": user, "LOGNAME": user, "SHELL": account.shell}
