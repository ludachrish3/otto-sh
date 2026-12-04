"""One exit-status rule: a signal death is 128+N, and one reader of "no exit status".

The ssh exec channel used to report a command killed by a signal as ``0``
(``exit_status or 0``) and local ``exec`` as ``-N`` (asyncio's convention);
a shell reports the same death as ``128 + N``, and so does
:func:`~otto.host.exit_status.exit_status_of`, which the interactive ssh bridge
reads its status through. ``run`` is not translated at all: its status is
what the shell printed, and a shell can print 256+N for a function's own
return, so a magnitude rule there would rewrite a real status.
"""

import signal
import subprocess

import pytest
import pytest_asyncio

from otto.host.command_frame import BashFrame
from otto.host.exit_status import (
    exit_status_of,
    gave_no_exit_status,
    ran_to_its_end,
)
from otto.host.local_host import LocalHost
from otto.result import CommandResult, NotRunResult
from otto.utils import Status
from tests.unit.host.test_frame_shell_portability import M


@pytest.mark.parametrize(
    ("rc", "expected"),
    [
        (0, 0),
        (42, 42),
        (-15, 143),
        (-9, 137),
        (-35, 163),  # a real-time signal: no Signals member, still a signal (before: None)
        (-(signal.NSIG - 1), 128 + signal.NSIG - 1),
        (-signal.NSIG, None),
        (-99, None),
        (None, None),
    ],
)
def test_exit_status_of_maps_a_signal_to_128_plus_n(rc: "int | None", expected: "int | None"):
    assert exit_status_of(rc) == expected


@pytest.mark.parametrize("sig", ["TERM", "35"], ids=["term", "real-time"])
@pytest.mark.asyncio
async def test_a_local_exec_that_kills_its_own_shell_ends_the_session(sig: str):
    """``$$`` is the session's shell: killing it ends the session, not the command alone.

    A child the command starts and a signal kills still reports 128+N:
    ``test_local_host.py::test_a_command_killed_by_a_signal_reports_128_plus_it_and_exec_goes_on``.
    """
    host = LocalHost()
    try:
        r = await host.exec(f"kill -{sig} $$")
        assert (r.status, r.retcode) == (Status.Error, -1)
        assert r.output.startswith("Session died unexpectedly"), r.output
        assert (await host.exec("echo ok")).output == "ok", "the next exec has a shell of its own"
    finally:
        await host.close()


def test_run_s_brace_frame_status_is_what_the_shell_reports():
    # dash, ksh and zsh report a genuine 271 from a function; run must not rewrite it.
    framed = BashFrame().frame("f() { return 271; }; f", m=M)
    out = subprocess.run(["dash"], check=False, input=framed, capture_output=True, text=True).stdout
    assert BashFrame().extract_retcode(out, m=M) == 271


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param(
            CommandResult(command="c", output="", status=Status.Success, retcode=0),
            False,
            id="exit-0",
        ),
        pytest.param(
            CommandResult(command="c", output="no", status=Status.Failed, retcode=1),
            False,
            id="exit-1",
        ),
        pytest.param(
            CommandResult(command="c", output="", status=Status.Failed, retcode=137),
            False,
            id="killed-by-a-signal",
        ),
        pytest.param(
            CommandResult(command="c", output="", status=Status.Error, retcode=-1),
            True,
            id="never-ran",
        ),
        pytest.param(
            CommandResult(command="c", output="", status=Status.Error, retcode=124, timed_out=True),
            True,
            id="timed-out",
        ),
    ],
)
def test_gave_no_exit_status(result: CommandResult, expected: bool):
    assert gave_no_exit_status(result) is expected


@pytest_asyncio.fixture(params=["ssh", "local"])
async def piped_exec_host(request, piped):
    """A host whose ``exec`` types into a shell that reads a pipe: an ssh host's, the local one."""
    if request.param == "ssh":
        yield piped[0]
        return
    host = LocalHost()
    yield host
    await host.close()


@pytest.mark.asyncio
async def test_an_exec_that_kills_its_own_shell_ends_the_session_on_either_host(piped_exec_host):
    r = await piped_exec_host.exec("kill $$")
    assert (r.status, r.retcode) == (Status.Error, -1)
    assert r.output.startswith("Session died unexpectedly"), r.output
    assert (await piped_exec_host.exec("echo ok")).output == "ok", "the next exec gets a new shell"


@pytest.mark.asyncio
async def test_an_invalid_command_gives_the_shells_verdict_and_runs_nothing(piped_exec_host):
    # The command reaches the shell as one quoted word, so the shell parses it
    # whole before running any of it, and its syntax error is the command's own
    # status, with the shell's diagnostic: the session's shell lives on.
    r = await piped_exec_host.exec("echo a; echo )", terminal=False)
    assert r.status is Status.Failed
    assert r.retcode not in (0, -1)
    assert not r.timed_out
    assert "a" not in [line.strip() for line in r.output.splitlines()], "nothing ran"
    assert ")" in r.output, f"the shell's diagnostic is the value: {r.output!r}"
    assert (await piped_exec_host.exec("echo ok")).output == "ok"


@pytest.mark.parametrize(
    "cmd",
    ["echo 'oops", "cat <<EOF\nhi", "if true; then echo in"],
    ids=["open-quote", "open-here-document", "open-if"],
)
@pytest.mark.asyncio
async def test_an_incomplete_command_gives_the_shells_verdict_at_once(piped_exec_host, cmd: str):
    # The open construct is closed by the quoted word's own end, so it cannot
    # take in otto's frame: the call answers at once, with the shell's verdict
    # (bash runs a here-document its end of input closes, and says so).
    r = await piped_exec_host.exec(cmd, terminal=False, timeout=10)
    assert not r.timed_out
    assert r.retcode != -1, r.output
    assert r.output, "the shell's diagnostic is the value"
    assert (await piped_exec_host.exec("echo ok")).output == "ok"


def _result(status, retcode, **more):
    return CommandResult(command="c", output="1 ann", status=status, retcode=retcode, **more)


@pytest.mark.parametrize(
    ("result", "ended"),
    [
        pytest.param(
            _result(Status.Failed, -1, _ended=True),
            True,
            id="the-session-saw-its-end-and-it-returned-minus-one",
        ),
        pytest.param(
            _result(Status.Failed, -1, _ended=False), False, id="the-session-saw-no-begin"
        ),
        pytest.param(
            _result(Status.Failed, 1, _ended=False),
            False,
            id="otto-built-it-for-a-command-that-never-ran",
        ),
        pytest.param(
            _result(Status.Error, -1, _ended=True, timed_out=True), False, id="timed-out-wins"
        ),
        pytest.param(_result(Status.Failed, 1), True, id="no-fact-and-an-exit-status"),
        pytest.param(_result(Status.Failed, -1), False, id="no-fact-and-minus-one"),
        pytest.param(_result(Status.Error, -1, timed_out=True), False, id="no-fact-and-timed-out"),
        pytest.param(
            NotRunResult(status=Status.NotRun, command="c", retcode=-1, host_name="h"),
            False,
            id="declined",
        ),
    ],
)
def test_ran_to_its_end(result, ended):
    assert ran_to_its_end(result) is ended


def test_the_end_fact_changes_no_answer_of_the_old_predicate():
    for fact in (None, True, False):
        assert gave_no_exit_status(_result(Status.Failed, -1, _ended=fact)) is True
        assert gave_no_exit_status(_result(Status.Failed, 1, _ended=fact)) is False
