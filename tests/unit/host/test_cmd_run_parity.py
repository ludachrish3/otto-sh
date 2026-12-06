"""``run`` and ``cmd`` give the same ``output`` and log the same lines for the same text.

A shell command and an application's line are read by one engine
(``ShellSession._read_reply``), logged through one ``OutputLog``, and made
into their ``output`` by one function
(:meth:`~otto.host.command_frame.CommandFrame.output_of`, the command output
contract). Each test here prints one text once as a framed command's output
to ``run`` and once as an application's reply to ``cmd``, on the same kind of
stream fake, and holds both results to one stated ``output`` and both host
logs to one stated list of lines, whatever the terminal does to line endings
and whether the session reads a terminal or a pipe.
"""

import pytest

from otto.host.command_frame import ZephyrFrame
from otto.host.terminal_mapping import IDENTITY, ONLCR, UNMEASURED, Measurement
from tests._fixtures.dialect_shell import DialectShell
from tests._fixtures.fake_shell import end_record_for, parse_bash_frame
from tests.unit.host._sessions import Unbracketed, app_session
from tests.unit.host.test_app_shell import DemoShell, _texts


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


class _AppPrinting(DialectShell):
    """A mysql-like app whose launch and replies reach the session with lines ended by *ending*.

    The launch's BEGIN line comes through the same terminal as the replies,
    so it shows the same ending, as on a real terminal.
    """

    def __init__(self, ending: str) -> None:
        super().__init__(
            app_launch="mysql\n",
            app_prompt="mysql> ",
            app_quit="quit\n",
            app_dies_on_interrupt=True,
        )
        self.ending = ending

    def reply(self) -> str | None:
        # What answers a write in app mode, and what ``_launch_reply`` holds:
        # the launch's reply, and the END record a quit or an exit prints,
        # which reaches the session with the same ending (END matching
        # allows a CR before its line end).
        launching = self._launch_reply is not None
        text = super().reply()
        if text is None or not (launching or self.mode == "app"):
            return text
        return text.replace("\n", self.ending)


_ZEPHYR_PROMPT = "\x1b[1;32muart:~$ \x1b[m"
_ZEPHYR_ERROR, _ZEPHYR_RESET = "\x1b[1;31m", "\x1b[m"


class _ZephyrPrinting(DialectShell):
    """A Zephyr shell whose every framed command prints *printed*, and an app it launches bare.

    *printed* is sent as the Zephyr UART shell sends it (``\\r\\n`` line
    ends, as in ``_zephyr_reply``), and so is each app reply. Leaving the
    app returns to the Zephyr shell, not to bash.
    """

    def __init__(self, printed: str) -> None:
        super().__init__(
            app_launch="mysql\n",
            app_prompt="mysql> ",
            app_quit="quit\n",
            app_dies_on_interrupt=True,
        )
        self.mode = "zephyr"
        self.printed = printed

    def wrote(self, text: str) -> None:
        super().wrote(text)
        if self.mode == "bash":
            self.mode = "zephyr"

    def _zephyr_reply(self, text: str) -> str | None:
        reply = super()._zephyr_reply(text)
        if reply is None or not self.commands or self.commands[-1][0] != "zephyr":
            return reply
        # The recorded shape, with the command's own text in place of
        # ``zephyr:<cmd>\\r\\n``.
        command = self.commands[-1][1]
        return reply.replace(f"zephyr:{command}\r\n", self.printed.replace("\n", "\r\n"), 1)

    def _app_reply(self, text: str) -> str | None:
        answer = super()._app_reply(text)
        return None if answer is None else answer.replace("\n", "\r\n")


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
    pytest.param("one\ntwo\nthree\n", "one\ntwo\nthree", ["one", "two", "three"], id="plain-lines"),
    pytest.param("\nafter\n", "\nafter", ["", "after"], id="blank-first-line"),
    pytest.param("one\ntwo", "one\ntwo", ["one", "two"], id="unfinished-last-line"),
    pytest.param(
        "\x1b[31mred\x1b[0m\nplain\n",
        "\x1b[31mred\x1b[0m\nplain",
        ["\x1b[31mred\x1b[0m", "plain"],
        id="ansi-colour",
    ),
    pytest.param("\n", "", [], id="one-line-end"),
    pytest.param("", "", [], id="empty"),
]
"""What the program prints, its lines ended by ``\\n``; the ``output`` it gives,
in ``\\n`` terms; and the lines the host log shows."""


async def _run_and_cmd(printed: str, *, terminal: bool, mapping: str):
    """Print *printed* to ``run`` and to ``cmd``; return each result and the lines each logged."""
    measurement, ending, _shown = _TERMINALS[mapping]

    run_handle, run_inner, _commands, run_outputs = await app_session(
        _Printing(printed, ending), terminal=terminal
    )
    run_inner._terminal = measurement
    run_result = (await run_handle.run("show")).only
    run_logged = _texts(run_outputs)

    session, inner, _commands, outputs = await app_session(_AppPrinting(ending), terminal=terminal)
    # Measured before the launch: the launch's BEGIN line decides the line
    # ending each reply's output loses, as a run's BEGIN line does.
    inner._terminal = measurement
    # A terminal echoes the typed line first; a pipe echoes nothing.
    inner.shell.app_replies["show\n"] = ("show\n" if terminal else "") + printed
    async with DemoShell(session) as shell:
        before = len(outputs)
        cmd_result = await shell.cmd("show")
        cmd_logged = _texts(outputs[before:])
    return run_result, run_logged, cmd_result, cmd_logged


@pytest.mark.asyncio
@pytest.mark.parametrize(("printed", "expected", "lines"), _OUTPUTS)
@pytest.mark.parametrize(("terminal", "mapping"), _SESSIONS)
async def test_run_and_cmd_give_the_same_output_and_lines_for_the_same_text(
    terminal: bool, mapping: str, printed: str, expected: str, lines: list[str]
):
    _measurement, _ending, shown = _TERMINALS[mapping]
    run_result, run_logged, cmd_result, cmd_logged = await _run_and_cmd(
        printed, terminal=terminal, mapping=mapping
    )

    assert cmd_result.output == run_result.output == expected.replace("\n", shown)
    # The log splits the output on "\n" only: where the output keeps the
    # terminal's CR, every line but the last keeps it too.
    if shown == "\r\n":
        lines = [line + "\r" for line in lines[:-1]] + lines[-1:]
    assert cmd_logged == run_logged == lines


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("terminal", "mapping"),
    [
        pytest.param(True, "onlcr", id="terminal-onlcr"),
        pytest.param(True, "identity", id="terminal-identity"),
        pytest.param(False, "identity", id="pipe"),
    ],
)
async def test_a_carriage_return_the_program_wrote_is_kept_by_run_and_cmd(
    terminal: bool, mapping: str
):
    """On a measured terminal a CR the program wrote before its line end is output."""
    run_result, run_logged, cmd_result, cmd_logged = await _run_and_cmd(
        "x\r\n", terminal=terminal, mapping=mapping
    )

    assert cmd_result.output == run_result.output == "x\r"
    assert cmd_logged == run_logged == ["x\r"]


@pytest.mark.asyncio
async def test_an_unbracketed_launch_on_a_crlf_terminal_loses_the_terminal_s_line_end():
    """With no BEGIN line, cmd removes the line end the session's terminal leaves, CR included."""
    session, inner, _commands, _outputs = await app_session(
        _AppPrinting("\r\n"), terminal=True, command_frame=Unbracketed()
    )
    inner._terminal = _TERMINALS["unmeasured"][0]
    inner.shell.app_replies["show\n"] = "show\none\ntwo\n"
    async with DemoShell(session) as shell:
        result = await shell.cmd("show")
    assert result.output == "one\r\ntwo"


@pytest.mark.asyncio
async def test_run_and_cmd_give_the_same_output_on_a_zephyr_session():
    """The Zephyr frame's cleanup (level colours, each line end's CR) runs for cmd as for run."""
    printed = f"{_ZEPHYR_ERROR}bad\n{_ZEPHYR_RESET}\x1b[17Cmoved\n"
    expected = "bad\n\x1b[17Cmoved"

    run_handle, _inner, _commands, _outputs = await app_session(
        _ZephyrPrinting(printed), command_frame=ZephyrFrame(), terminal=True
    )
    run_result = (await run_handle.run("show")).only

    session, inner, _commands, _outputs = await app_session(
        _ZephyrPrinting(""), command_frame=ZephyrFrame(), terminal=True
    )
    assert session._brackets_launch is False
    inner.shell.app_replies["show\n"] = "show\n" + printed
    async with DemoShell(session) as shell:
        cmd_result = await shell.cmd("show")

    assert cmd_result.output == run_result.output == expected
