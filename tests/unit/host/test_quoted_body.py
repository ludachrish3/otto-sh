"""A user's command on a pipe reaches the shell as one quoted word (#1325).

A shell that reads a pipe parses a line as it runs it. Typed bare into a frame,
an incomplete command (an unclosed quote, here-document or ``if``) took in the
frame's tail and the call waited out its timeout, and an invalid one ran what
came before its error and then ended the shell.
:meth:`~otto.host.command_frame.CommandFrame.quoted_body` hands the shell the
command as one word, which ``eval`` parses whole, and
:func:`~otto.host.session.render_payload` places it for every user command on a
pipe. :meth:`~otto.host.command_frame.CommandFrame.own_body` builds on the same
word.
"""

import re

import pytest

from otto.host.command_frame import OWN_INT_REARM, AshFrame, BashFrame, RawFrame, ZephyrFrame
from otto.host.session import render_payload
from tests.unit.host.test_frame_shell_portability import FRAME_EDGE_CASES
from tests.unit.host.test_own_body import _EXEC, _NAMES, M, _frame_for, _piped, _result


@pytest.mark.parametrize("frame", [BashFrame(), AshFrame()], ids=["bash", "ash"])
@pytest.mark.parametrize(
    ("cmd", "body"),
    [
        ("ls", "ls"),
        ("", ":"),
        ("echo 'a b'", "echo '\\''a b'\\''"),
        ("echo a \\", "echo a \\\n"),
    ],
)
def test_the_bash_frames_quote_the_body_as_one_eval_word(frame, cmd, body):
    assert frame.quoted_body(cmd=cmd) == f"\\eval '{body}'"


@pytest.mark.parametrize("frame", [ZephyrFrame(), RawFrame()])
def test_the_default_quoted_body_is_the_identity(frame):
    assert frame.quoted_body(cmd="kernel reboot cold") == "kernel reboot cold"


def test_the_own_body_is_the_quoted_body_with_the_aliases_cleared():
    f = BashFrame()
    for cmd in ("ls", "echo 'a'", ""):
        assert (
            f.own_body(cmd=cmd)
            == f"( \\unalias -a 2>&- || :; {OWN_INT_REARM}{f.quoted_body(cmd=cmd)} )"
        )


@pytest.mark.parametrize("exec_input", [None, _EXEC], ids=["run", "exec"])
def test_a_user_command_is_quoted_on_a_pipe_and_typed_as_written_at_a_terminal(exec_input):
    f = BashFrame()
    piped = render_payload(f, "echo 'x", m=M, exec_input=exec_input, terminal=False)
    typed = render_payload(f, "echo 'x", m=M, exec_input=exec_input, terminal=True)
    assert f.quoted_body(cmd="echo 'x") in piped
    assert "\\eval" not in typed
    assert "echo 'x" in typed


def test_an_owned_command_on_a_pipe_is_quoted_once():
    payload = render_payload(BashFrame(), "ls", m=M, exec_input=_EXEC, terminal=False, owned=True)
    assert payload.count("\\eval") == 1


# --- the same text, run by every piped shell ----------------------------------


def _user_payload(name: str, cmd: str, *, exec_: bool) -> str:
    return render_payload(
        _frame_for(name), cmd, m=M, exec_input=_EXEC if exec_ else None, terminal=False
    )


@pytest.mark.parametrize("exec_", [False, True], ids=["run", "exec"])
@pytest.mark.parametrize("case", FRAME_EDGE_CASES, ids=lambda c: repr(c.text)[:30])
@pytest.mark.parametrize("name", _NAMES)
def test_the_frame_edge_cases_come_back_quoted_on_run_and_exec(name, case, exec_, tmp_path):
    out = _piped(name, tmp_path, _user_payload(name, case.text, exec_=exec_), first="")
    value, code = _result(_frame_for(name), out, exec_=exec_)
    assert (re.sub(r"\A\[\d+\] \d+(\n|\Z)", "", value), code) == (case.expected, case.code)


_BROKEN = ["echo a; echo )", "echo 'oops", "if true; then echo in"]
_BROKEN_IDS = ["invalid", "open-quote", "open-if"]


@pytest.mark.parametrize("cmd", _BROKEN, ids=_BROKEN_IDS)
@pytest.mark.parametrize("name", _NAMES)
def test_a_broken_exec_gives_the_shells_status_runs_nothing_and_the_shell_lives_on(
    name, cmd, tmp_path
):
    after = render_payload(_frame_for(name), "echo ALIVE", m=M, exec_input=_EXEC, terminal=False)
    out = _piped(name, tmp_path, _user_payload(name, cmd, exec_=True), after, first="")
    value, code = _result(_frame_for(name), out, exec_=True)
    assert code not in (0, -1), out
    assert not {"a", "in"} & {line.strip() for line in value.splitlines()}, "nothing ran"
    assert "ALIVE" in out[out.index(M.end_prefix) :], "the shell read the next command"


_EXITS_ON_AN_EVAL_SYNTAX_ERROR = {"sh", "dash", "busybox-sh", "mksh"}
"""The POSIX shells that exit on a syntax error inside ``eval``, a special builtin."""


@pytest.mark.parametrize("cmd", _BROKEN, ids=_BROKEN_IDS)
@pytest.mark.parametrize("name", _NAMES)
def test_a_broken_run_runs_nothing_and_never_takes_in_the_frame(name, cmd, tmp_path):
    # A run's eval is in the session's own shell. bash, ksh and zsh report the
    # error and read on. dash, BusyBox ash and mksh exit on it, after the frame's
    # BEGIN ran: typed bare, the open construct would have swallowed the frame,
    # BEGIN included, so BEGIN is what proves the frame was read as otto's.
    out = _piped(name, tmp_path, _user_payload(name, cmd, exec_=False), "echo ALIVE\n", first="")
    assert not {"a", "in"} & {line.strip() for line in out.splitlines()}, out
    assert M.begin in out, out
    end = _frame_for(name).end_pattern(M).search(out)
    if name in _EXITS_ON_AN_EVAL_SYNTAX_ERROR:
        assert end is None, out
        assert "ALIVE" not in out, "the shell has exited"
    else:
        assert end is not None, out
        assert _result(_frame_for(name), out)[1] != 0
        assert "ALIVE" in out[end.end() :]
