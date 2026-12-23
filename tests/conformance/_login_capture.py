"""What a ``login`` puts in front of a person, read for otto's frame.

``otto host <id> login`` hands the person's terminal to a remote shell, so
what it writes goes to two places no sink of the test process sees: the
terminal itself and the run's ``session.log``. It runs in a child process on
a pseudo-terminal (``tests/e2e/host/_pty_driver.py``), and the marker ids it
mints are that child's, so the child is started through
``tests/conformance/_login_child.py``, which writes each id it mints to a file
this process reads back.

:class:`LoginCapture` drives the child and, when its block ends, whatever the
body did, judges every byte the terminal received and the ``session.log`` the
child wrote against those ids and hands what it found to the item's frame
verdict (``_framing.add_child_findings``). The judgement runs on the whole
stream once the child has ended, so a marker split across two reads of the
terminal is still one marker.
"""

from __future__ import annotations

import contextlib
import logging
import re
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from pathlib import Path

from typing_extensions import Self

from otto.layout import RunEntry, run_output_dir
from tests.conformance._framing import (
    Finding,
    add_child_findings,
    frame_hits,
    plain_text,
    unwrapped,
)
from tests.conformance._login_child import CLI
from tests.conformance._mints import SIZING_ID
from tests.e2e._otto_subprocess import login_run_dirs
from tests.e2e.host._pty_driver import InteractiveOttoSession

_LOG = logging.getLogger(__name__)

#: The person's terminal: every byte the child wrote to its pseudo-terminal.
TERMINAL = "terminal"

#: The transcript the login writes into its run's output directory.
SESSION_LOG = "session.log"

#: The places a ``login`` puts text in front of a person.
LOGIN_PLACES: "tuple[str, ...]" = (TERMINAL, SESSION_LOG)

#: How long a child still running when its block ends gets to finish on its own.
_EXIT_SECONDS = 10.0

#: How long a login may take to end once the person has left it: a console's
#: close logs out and waits for the login prompt (``console_options.login_timeout``),
#: measured at 11-14 s on the bed's consoles.
LOGIN_END_SECONDS = 30.0

#: How long a child that did not end on otto's escape gets after SIGTERM, which
#: otto handles by closing its hosts (a console's close logs out), before SIGKILL.
_TERM_SECONDS = 30.0

#: How long the terminal is read, once the child is stopped and before the PTY is
#: closed, for what the child wrote since the last read.
_FINAL_READ_SECONDS = 2.0

#: The terminal's width: wide, so the terminal itself rarely wraps a line, and
#: a marker it does wrap is still joined back (:func:`login_findings`).
_COLUMNS = 500

#: The run a ``login`` is filed under: ``otto host <id> login``'s, whichever form ran it.
_LOGIN_RUN = RunEntry("host", "login")


def _xdir_of(directory: Path) -> Path:
    """The child's ``xdir`` in a capture's *directory*."""
    return Path(directory) / "xdir"


def login_run_dir(directory: Path) -> Path:
    """A run directory for a ``login`` in a capture's *directory*, where the command line puts one.

    The output directory the container and library forms are given, so
    :meth:`LoginCapture.session_log` reads its ``session.log`` as it reads the command
    line's.
    """
    return run_output_dir(_xdir_of(directory), _LOGIN_RUN)


#: One output line of a login's ``session.log``: otto's timestamp and level, then the
#: ``@<host> > | `` preamble (``otto.logger.relay.host_output_prefix``), then the
#: line the shell printed. A typed command's echo is an output line too, whose body
#: starts with the shell's prompt. A host's label may hold spaces (``bb1350 qemu``)
#: but no ``|``, so the label ends at the first `` > | `` and the body may hold
#: that text itself; a command line's ``@<host>   | `` has a ``|`` first and is not
#: matched however its body reads.
_OUTPUT_LINE = re.compile(r"^\S+ \S+ \[INFO \] @[^|]+? > \| (?P<body>.*)$")


def session_log_output(text: str) -> "list[str]":
    """The bodies of the output lines of a ``session.log`` *text*, in order.

    What the login's shell printed, one entry per line, without otto's
    preamble; a command line otto logged (``@<host>   | ``) is not output.
    """
    bodies = []
    for line in text.splitlines():
        match = _OUTPUT_LINE.search(line)
        if match is not None:
            bodies.append(match.group("body").rstrip("\r"))
    return bodies


def read_mints(path: Path) -> "list[str]":
    """The ids the child recorded in *path*, in order, without the sizing id.

    Only complete lines count: the child writes an id and its newline in one
    flushed write, but a read can still land between the two, and a partial
    last line is neither an id nor a lost one (it is read whole next time). A
    file not yet written holds none.
    """
    try:
        text = path.read_text()
    except FileNotFoundError:
        return []
    complete = text.split("\n")[:-1]
    return [line for line in complete if line and line != SIZING_ID]


def login_findings(terminal: bytes, session_log: str, ids: "Iterable[str]") -> "list[Finding]":
    """Every marker of otto's on the terminal and in the session log, one finding per place.

    The terminal's bytes are decoded leniently (a stray byte is not a reason
    to read nothing) and judged as a person sees them, ANSI removed, twice:
    line by line, with every carriage return taken as a line break (the ANSI
    decoder keeps only the text after a line's last carriage return, and
    frame text a later redraw overwrote had still reached the terminal), and
    with every line break and carriage return removed, which joins a marker
    the terminal wrapped. A marker found either way is found once.
    """
    ids = frozenset(ids)
    text = terminal.decode("utf-8", errors="replace")
    by_line = plain_text(text.replace("\r\n", "\n").replace("\r", "\n"))
    joined = plain_text(unwrapped(text))
    hits = dict(frame_hits(by_line, ids))
    for marker, quote in frame_hits(joined, ids):
        hits.setdefault(marker, quote)
    found = [Finding(TERMINAL, marker, quote) for marker, quote in hits.items()]
    found += [Finding(SESSION_LOG, marker, quote) for marker, quote in frame_hits(session_log, ids)]
    return found


class LoginCapture:
    """An ``otto`` child on a pseudo-terminal, its mints recorded, judged for the frame at exit.

    *argv* is otto's own (``["-l", "unix", "host", "test1", "login"]``), or
    with *form* :data:`~tests.conformance._login_child.CONTAINER` or
    :data:`~tests.conformance._login_child.LIBRARY` that form's arguments
    (:func:`login_run_dir` is the output directory to name there). *directory*
    holds the child's ``xdir`` and the file its ids go to; one capture per directory, so
    a second capture there refuses to start. With *plant*, the child mints one
    marker of its own before otto starts (:attr:`planted`), for a control to make appear.
    *_program* replaces the wrapper that runs otto, for this instrument's own tests.

    On exit, whether or not the block raised: a child still running is given
    :data:`_EXIT_SECONDS` to end when the block passed; when it raised, or the
    child did not end in that time, the child is left as
    :meth:`_leave_after_raise` says, so a console it logged in to is logged
    out, and is then killed with its whole session if it is still running;
    the terminal is read once more for :data:`_FINAL_READ_SECONDS` before it
    is closed; then what was captured is judged (:func:`login_findings`) and
    handed to the item's frame verdict (:meth:`_deliver`). A child that does
    not end in time fails the block with what the terminal showed.
    """

    def __init__(
        self,
        argv: "list[str]",
        *,
        directory: Path,
        roots: "Path | None" = None,
        plant: bool = False,
        extra_env: "dict[str, str] | None" = None,
        form: str = CLI,
        _program: "Sequence[str] | None" = None,
    ) -> None:
        self._xdir = _xdir_of(directory)
        self._mints = Path(directory) / "mints"
        self._plant = plant
        self._terminal = bytearray()
        self._finished = False
        if _program is None:
            program = [sys.executable, "-m", "tests.conformance._login_child", "--mints"]
            program += [str(self._mints), *(["--plant"] if plant else []), form]
        else:
            program = list(_program)
        self._session = InteractiveOttoSession(
            argv,
            xdir=self._xdir,
            cols=_COLUMNS,
            roots=roots,
            extra_env=extra_env,
            program=program,
            tee=self._terminal.extend,
        )

    def __enter__(self) -> Self:
        if self._mints.exists():
            raise RuntimeError(
                f"{self._mints} already exists: one login capture per directory, so the "
                f"ids read back are this child's alone"
            )
        self._mints.parent.mkdir(parents=True, exist_ok=True)
        self._session.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        # Whether a failure is already on its way out: the body's, or the
        # unfinished child's below. A capture-file read failure then only logs.
        raising = exc_type is not None
        try:
            if not self._finished:
                if exc_type is None:
                    try:
                        self.finish(_EXIT_SECONDS)
                    except TimeoutError:
                        raising = True
                        self._leave_after_raise()
                        raise
                else:
                    self._leave_after_raise()
        finally:
            try:
                self._session.close(final_read_s=_FINAL_READ_SECONDS)
            finally:
                self._deliver(raising=raising)

    def _deliver(self, *, raising: bool) -> None:
        """Judge what was captured and hand it to the item's verdict, each source read alone.

        The terminal is in memory; the mint file and ``session.log`` are read
        here, and a read that fails costs only what it would have added: the
        rest is still judged and delivered. The failure is then raised, unless
        another is already on its way out (*raising*), which stays the one
        reported and the read failure is logged beside it.
        """
        problems: "list[str]" = []
        try:
            ids = self.mints()
        except OSError as error:
            ids = []
            problems.append(f"the mint file {self._mints}: {error!r}")
        try:
            log = self.session_log()
        except OSError as error:
            log = ""
            problems.append(f"session.log under {self._xdir}: {error!r}")
        add_child_findings(login_findings(self.terminal, log, ids))
        if not problems:
            return
        message = "the login capture could not read " + "; ".join(problems)
        if raising:
            _LOG.error("%s (after an earlier failure, which is the one raised)", message)
            return
        raise RuntimeError(message)

    def _leave_after_raise(self) -> None:
        """Leave a login whose block raised so its close runs: the escape, then SIGTERM.

        A login left by otto's escape closes its client, and a console's close
        logs out; a SIGKILLed child logs nothing out and leaves a console's
        shell for the next login on that line to refuse. So the escape is
        typed and the terminal read for :data:`LOGIN_END_SECONDS`; a child
        still running then gets SIGTERM, which otto handles by closing its
        hosts, and :data:`_TERM_SECONDS`; only then does the session's exit
        kill what is left. A failed write does not skip the reading.
        """
        with contextlib.suppress(OSError, ValueError):
            self.disconnect()
        with contextlib.suppress(OSError, ValueError, TimeoutError):
            self.finish(LOGIN_END_SECONDS)
            return
        with contextlib.suppress(OSError, ValueError, TimeoutError):
            self._session.terminate()
            self.finish(_TERM_SECONDS)

    def expect(self, pattern: "bytes | re.Pattern[bytes]", *, timeout: float) -> bytes:
        """Read until *pattern* (:meth:`InteractiveOttoSession.expect`), raising with the text."""
        return self._session.expect(pattern, timeout=timeout)

    def drain(self, duration: float) -> bytes:
        """What the terminal shows within *duration* seconds, not yet read by :meth:`expect`.

        Empty when the terminal stayed quiet (:meth:`InteractiveOttoSession.drain`).
        """
        return self._session.drain(duration)

    def sendline(self, line: str) -> None:
        """Type *line* and Enter."""
        self._session.sendline(line)

    def disconnect(self) -> None:
        """Type the escape that ends a ``login``."""
        self._session.disconnect()

    def finish(self, timeout: float) -> int:
        """Read the terminal to its end and reap the child, both within *timeout*; its exit code.

        Raises :class:`TimeoutError`, carrying everything the terminal showed,
        when the terminal is still open or the child still running at the
        deadline.
        """
        deadline = time.monotonic() + timeout
        try:
            self._session.read_to_eof(timeout)
            code = self._session.wait(max(0.0, deadline - time.monotonic()))
        except (TimeoutError, subprocess.TimeoutExpired) as error:
            raise TimeoutError(
                f"the child had not ended after {timeout}s; the terminal showed:\n{self.terminal!r}"
            ) from error
        self._finished = True
        return code

    @property
    def terminal(self) -> bytes:
        """Every byte read off the terminal so far."""
        return bytes(self._terminal)

    @property
    def pid(self) -> int:
        """The child's process id."""
        return self._session.pid

    def mints(self) -> "list[str]":
        """The ids the child minted so far (:func:`read_mints`)."""
        return read_mints(self._mints)

    def session_log(self) -> str:
        """Every ``session.log`` the child's runs wrote, joined; empty when none was written."""
        logs = [run / SESSION_LOG for run in login_run_dirs(self._xdir)]
        return "".join(log.read_text(errors="replace") for log in sorted(logs) if log.is_file())

    @property
    def planted(self) -> str:
        """The id the child minted for a control before otto started.

        Raises :class:`RuntimeError` without *plant*, or before the child has
        written it.
        """
        if not self._plant:
            raise RuntimeError("this capture was started without plant=True")
        minted = self.mints()
        if not minted:
            raise RuntimeError(f"the child has not recorded its planted id in {self._mints} yet")
        return minted[0]
