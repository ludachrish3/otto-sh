"""``run`` and ``cmd`` log the same lines for the same output.

A shell command and an application's line are read by one engine
(``ShellSession._read_reply``) and logged through one ``OutputLog``. Each test
here prints one text once as a framed command's output to ``run`` and once as
an application's reply to ``cmd``, on the same kind of stream fake, and holds
the two host logs to the same list of lines, whatever the terminal does to
line endings and whether the session reads a terminal or a pipe.
"""

import pytest

from otto.host.app_shell import _ANSI_RE
from otto.host.terminal_mapping import IDENTITY, ONLCR, UNMEASURED, Measurement
from tests._fixtures.dialect_shell import DialectShell
from tests._fixtures.fake_shell import end_record_for, parse_bash_frame
from tests.unit.host._sessions import app_session
from tests.unit.host.test_app_shell import DemoShell, _app, _texts


class _Printing(DialectShell):
    """A shell whose every framed command prints *printed*, its lines ended by *ending*."""

    def __init__(self, printed: str, ending: str) -> None:
        super().__init__()
        self.printed = printed
        self.ending = ending

    def _bash_reply(self, text: str) -> str | None:
        framed = parse_bash_frame(text)
        if framed is None:
            return super()._bash_reply(text)
        self.commands.append(("bash", framed.cmd))
        # The text is the program's, then the frame's END record on the line
        # the output ended on, as a shell prints it.
        reply = f"{self._prompt()}{framed.begin}\n{self.printed}{end_record_for(framed, 0)}\n"
        return reply.replace("\n", self.ending)


_TERMINALS = {
    "onlcr": (Measurement(ONLCR, calibrated=True), "\r\n", "\n"),
    "identity": (Measurement(IDENTITY, calibrated=True), "\n", "\n"),
    "unmeasured": (Measurement(UNMEASURED, calibrated=False), "\r\n", "\r\n"),
}
"""Each mapping the session may hold, the line ending its terminal sends, and the
one the output shows: a measured mapping is undone, an unmeasured one is left."""

_SESSIONS = [
    pytest.param(True, "onlcr", id="terminal-onlcr"),
    pytest.param(True, "identity", id="terminal-identity"),
    pytest.param(True, "unmeasured", id="terminal-unmeasured-crlf"),
    pytest.param(False, "identity", id="pipe"),
]
"""Whether the session reads a terminal, and the mapping it holds; a pipe adds no CR."""

_OUTPUTS = [
    pytest.param("one\ntwo\nthree\n", id="plain-lines"),
    pytest.param("\nafter\n", id="blank-first-line"),
    pytest.param("one\ntwo", id="unfinished-last-line"),
    pytest.param("\x1b[31mred\x1b[0m\nplain\n", id="ansi-colour"),
]
"""What the program prints, its lines ended by ``\\n``."""


@pytest.mark.asyncio
@pytest.mark.parametrize("printed", _OUTPUTS)
@pytest.mark.parametrize(("terminal", "mapping"), _SESSIONS)
async def test_run_and_cmd_log_the_same_lines_for_the_same_output(
    terminal: bool, mapping: str, printed: str
):
    measurement, ending, shown = _TERMINALS[mapping]

    run_handle, run_inner, _commands, run_outputs = await app_session(
        _Printing(printed, ending), terminal=terminal
    )
    run_inner._terminal = measurement
    run_result = (await run_handle.run("show")).only
    run_logged = _texts(run_outputs)

    session, inner, _commands, outputs = await _app(terminal=terminal)
    # A terminal echoes the typed line first; a pipe echoes nothing.
    reply = ("show\n" if terminal else "") + printed
    inner.shell.app_replies["show\n"] = reply.replace("\n", ending)
    async with DemoShell.attach(session) as shell:
        inner._terminal = measurement
        before = len(outputs)
        cmd_result = await shell.cmd("show")
        cmd_logged = _texts(outputs[before:])

    assert run_logged, "the run logged nothing: the comparison would hold for any engine"
    assert cmd_logged == run_logged
    # Two differences in output, both until cmd gets the command's output
    # contract, and nothing else may differ: cmd's output keeps its final line
    # ending (a command's has one removed), and cmd's output has ANSI sequences
    # removed (a command's keeps them).
    kept = shown if printed.endswith("\n") else ""
    assert cmd_result.output == _ANSI_RE.sub("", run_result.output) + kept
