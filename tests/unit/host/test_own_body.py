"""An own command's body: the pure renders, and the same render run by every piped shell (#1405).

otto's own commands (``rm``, ``ls``, ``test``) are written by otto and must run
as written, whatever aliases the person's shell defines.
:meth:`~otto.host.command_frame.CommandFrame.own_body` is the dialect's one
hook that guarantees it; ``render_payload`` hands it to the frame. The ptys of
``test_own_commands_pty.py`` run the same text typed at a terminal.
"""

import re
import subprocess
from pathlib import Path

import pytest

from otto.host.command_frame import (
    AshFrame,
    BashFrame,
    CommandFrame,
    ExecInput,
    ExecRestore,
    RawFrame,
    SessionMarkers,
    ZephyrFrame,
)
from otto.host.session import render_payload
from tests._fixtures.interactive_shell import SHELLS
from tests.unit.host.test_frame_shell_portability import FRAME_EDGE_CASES

M = SessionMarkers.for_session(session_id="0" * 12)
W = (
    r"( \unalias -a 2>&- || :; "
    r"case ${BASH_VERSION-}${ZSH_VERSION-}${KSH_VERSION-} in '') \trap 'exit 130' \2;; esac; "
    r"\eval '{}' )"
)
"""The own-command wrapper, spelled out; ``{}`` is the quoted body (filled by ``replace``)."""
_W_EXEC = W.removeprefix("( ").removesuffix(" )")
"""The same words without the subshell, which an exec frame has around them already."""

_ALIASES = "alias rm='rm -i'; alias ls='LS_COLORS=di=1 ls --color=always'\n"
_EXEC = ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE)


@pytest.mark.parametrize("frame", [BashFrame(), AshFrame()], ids=["bash", "ash"])
@pytest.mark.parametrize(
    ("cmd", "body"),
    [
        ("test -e /tmp/x", "test -e /tmp/x"),
        ("ls", "ls"),  # one word: still quoted
        ("", ":"),
        ("# only a comment", ":"),  # _frame_body's `:`
        ("echo 'a b'", "echo '\\''a b'\\''"),
        ("echo a \\", "echo a \\\n"),  # a continuation is ended inside the quotes
    ],
)
def test_the_bash_frames_wrap_an_own_command_in_a_quoted_eval(frame, cmd, body):
    assert frame.own_body(cmd=cmd) == W.replace("{}", body)


def test_the_wrapper_costs_122_plus_3_per_quote():
    for cmd in ("x", "a'b", "''", "it's 'q'"):
        assert len(BashFrame().own_body(cmd=cmd)) - len(cmd) == 122 + 3 * cmd.count("'")
        assert len(BashFrame()._own_exec_body(cmd=cmd)) - len(cmd) == 118 + 3 * cmd.count("'")


@pytest.mark.parametrize("frame", [ZephyrFrame(), RawFrame()])
def test_the_default_hook_is_the_identity(frame):
    assert frame.own_body(cmd="kernel reboot cold") == "kernel reboot cold"


def test_render_payload_hands_the_wrapped_body_to_the_unchanged_frames():
    f = BashFrame()
    assert render_payload(f, "c", m=M, exec_input=None, terminal=False, owned=True) == f.frame(
        f.own_body(cmd="c"), m=M
    )
    assert render_payload(
        f, "c", m=M, exec_input=_EXEC, terminal=False, owned=True
    ) == f.frame_exec(
        _W_EXEC.replace("{}", "c"),
        m=M,
        stdin_eof=True,
        restore=ExecRestore.BASELINE,
        credential=False,
    )
    for xi in (None, _EXEC):
        assert render_payload(f, "c", m=M, exec_input=xi, terminal=True) == render_payload(
            f, "c", m=M, exec_input=xi, terminal=True, owned=False
        )  # unowned is byte-identical


class _LoudBody(BashFrame):
    """A project's own wrapper around otto's commands, built on the stock one."""

    def own_body(self, *, cmd):
        return f"true; {super().own_body(cmd=cmd)}"


class _LoudExec(BashFrame):
    """A project's own exec frame, which may need a single compound command."""

    def frame_exec(self, cmd, *, m, stdin_eof, restore, credential=False):
        return f"time {cmd}\n"


def test_a_frame_with_its_own_wrapper_or_exec_frame_gets_own_body_whole():
    stock = BashFrame().own_body(cmd="c")
    loud = render_payload(_LoudBody(), "c", m=M, exec_input=_EXEC, terminal=True, owned=True)
    assert f"true; {stock}" in loud
    timed = render_payload(_LoudExec(), "c", m=M, exec_input=_EXEC, terminal=True, owned=True)
    assert timed == f"time {stock}\n"


def test_the_identity_guard_stays_outermost():
    x = ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE, identity="m1")
    payload = render_payload(BashFrame(), "c", m=M, exec_input=x, terminal=False, owned=True)
    assert payload.startswith("if alias ")


def test_zephyr_payloads_are_byte_identical_and_raw_refuses_alike_owned_or_not():
    z, x = ZephyrFrame(), ExecInput(stdin_eof=True, restore=ExecRestore.START)
    for xi in (None, x):
        assert render_payload(
            z, "kernel reboot cold", m=M, exec_input=xi, terminal=True, owned=True
        ) == render_payload(z, "kernel reboot cold", m=M, exec_input=xi, terminal=True, owned=False)
    raised = []
    for owned in (False, True):  # RawFrame.frame refuses
        with pytest.raises(Exception) as err:  # noqa: PT011 — only that both arms refuse alike
            render_payload(RawFrame(), "c", m=M, exec_input=None, terminal=True, owned=owned)
        raised.append((type(err.value), str(err.value)))
    assert raised[0] == raised[1]


class _ThirdPartyFrame(CommandFrame):
    """Today's signatures, no own_body."""

    def handshake(self, m, *, prefix=""):
        return f"{prefix}echo {m.ready}\n"

    def frame(self, cmd, *, m):
        return f"echo {m.begin}; {cmd}; echo {m.end_prefix}$?__\n"

    def frame_exec(self, cmd, *, m, stdin_eof, restore, credential=False):
        return f"({cmd})\n"

    def recover(self, m):
        return f"echo {m.end_prefix}0__\n"

    def end_pattern(self, m):
        return re.compile(re.escape(m.end_prefix) + r"(\d+)__")

    def marks_begin(self, data, *, m):
        return m.begin in data

    def parse_output(self, buffer, *, cmd, m):
        return buffer

    def extract_retcode(self, buffer, *, m):
        return 0


def test_a_third_party_frame_with_todays_signatures_types_todays_bytes():
    f = _ThirdPartyFrame()
    assert (
        render_payload(f, "ls", m=M, exec_input=None, terminal=True, owned=True)
        == f"echo {M.begin}; ls; echo {M.end_prefix}$?__\n"
    )
    assert render_payload(f, "ls", m=M, exec_input=_EXEC, terminal=True, owned=True) == "(ls)\n"


def test_otto_frames_never_form_double_paren_and_a_custom_paren_frame_does():
    for f in (BashFrame(), AshFrame()):
        for xi in (None, ExecInput(stdin_eof=True, restore=ExecRestore.START)):
            payload = render_payload(f, "c", m=M, exec_input=xi, terminal=True, owned=True)
            assert "((" not in payload

    class _ParenFrame(BashFrame):
        def frame(self, cmd, *, m):
            return f'echo "{m.begin}"; ({cmd}\n); echo "{m.end_prefix}$?__"\n'

    wrapped = render_payload(_ParenFrame(), "c", m=M, exec_input=None, terminal=False, owned=True)
    assert "(( \\unalias" in wrapped


def test_session_control_is_never_wrapped():
    f = BashFrame()
    lines = [
        f.handshake(M),
        f.recover(M),
        f.restore_line(ExecRestore.BASELINE, M) or "",
        f.restore_line(ExecRestore.START, M) or "",
    ]
    work = f.work_shell(prefix="")
    lines += [str(line) for line in vars(work).values()]
    for line in lines:
        assert "\\unalias" not in line
        assert "\\eval" not in line


# --- the same text, run by every piped shell ----------------------------------

_SHELL_ARGV = dict(SHELLS)


def _frame_for(name: str) -> CommandFrame:
    return AshFrame() if name == "busybox-sh" else BashFrame()


def _piped(name: str, home: Path, *payloads: str, first: str = _ALIASES) -> str:
    """Pipe *first*, then each payload, into shell *name* (no ``-i``); return its stdout+stderr."""
    argv = list(_SHELL_ARGV[name])
    if name == "bash":
        argv = ["bash", "--norc", "--noprofile"]
    elif argv[-1] == "-i":
        argv = argv[:-1]
    if name == "bash":
        first = "shopt -s expand_aliases\n" + first
    script = first + "".join(payloads)
    done = subprocess.run(
        argv,
        input=script,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=20,
        env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
        check=False,
    )
    return done.stdout


def _result(frame: CommandFrame, out: str, *, exec_: bool = False) -> "tuple[str, int]":
    end = frame.end_pattern(M).search(out)
    assert end is not None, f"no END marker in:\n{out}"
    chunk = out[: end.end()]
    code = frame.extract_exec_retcode(chunk, m=M) if exec_ else frame.extract_retcode(chunk, m=M)
    return frame.parse_output(chunk, cmd="", m=M), code


def _payload(frame: CommandFrame, cmd: str, *, exec_: bool, owned: bool) -> str:
    return render_payload(
        frame, cmd, m=M, exec_input=_EXEC if exec_ else None, terminal=False, owned=owned
    )


_NAMES = [name for name, _ in SHELLS]


@pytest.mark.parametrize("exec_", [False, True], ids=["run", "exec"])
@pytest.mark.parametrize("case", FRAME_EDGE_CASES, ids=lambda c: repr(c.text)[:30])
@pytest.mark.parametrize("name", _NAMES)
def test_the_frame_edge_cases_come_back_owned_on_run_and_exec(name, case, exec_, tmp_path):
    frame = _frame_for(name)
    out = _piped(name, tmp_path, _payload(frame, case.text, exec_=exec_, owned=True))
    value, code = _result(frame, out, exec_=exec_)
    assert (re.sub(r"\A\[\d+\] \d+(\n|\Z)", "", value), code) == (case.expected, case.code)


@pytest.mark.parametrize("name", _NAMES)
def test_a_piped_shell_removes_the_file_with_an_owned_exec(name, tmp_path):
    target = tmp_path / "f"
    target.write_text("x")
    frame = _frame_for(name)
    out = _piped(name, tmp_path, _payload(frame, f"rm {target}", exec_=True, owned=True))
    assert _result(frame, out, exec_=True)[1] == 0
    assert not target.exists()


@pytest.mark.parametrize("name", [n for n in _NAMES if n != "bash"])
def test_a_piped_non_bash_shell_keeps_the_file_with_an_unowned_exec(name, tmp_path):
    target = tmp_path / "f"
    target.write_text("x")
    frame = _frame_for(name)
    _piped(name, tmp_path, _payload(frame, f"rm {target}", exec_=True, owned=False))
    assert target.exists()  # the defect: the user's `rm -i` ran and read end of file


@pytest.mark.parametrize("name", _NAMES)
def test_an_owned_listing_has_no_escape(name, tmp_path):
    (tmp_path / "d").mkdir()  # `di=1` colours a directory, whatever TERM says
    frame = _frame_for(name)
    cmd = f"ls {tmp_path}"
    unowned = _piped(name, tmp_path, _payload(frame, cmd, exec_=False, owned=False))
    assert "\x1b" in unowned  # the control: the user's `ls --color=always` ran
    out = _piped(name, tmp_path, _payload(frame, cmd, exec_=False, owned=True))
    assert "\x1b" not in out
    assert _result(frame, out) == ("d", 0)


@pytest.mark.parametrize("name", _NAMES)
def test_a_shell_whose_unalias_fails_carries_on(name, tmp_path):
    # A function stands in for a shell without `unalias` (a backslash stops aliases, not functions).
    frame = _frame_for(name)
    out = _piped(
        name,
        tmp_path,
        _payload(frame, "echo ok", exec_=False, owned=True),
        first="unalias() { return 127; }\n",
    )
    assert _result(frame, out) == ("ok", 0)


_GETS_THE_TRAP = {
    "dash": True,
    "ash": True,
    "busybox-sh": True,
    "bash": False,
    "zsh": False,
    "ksh": False,
    "mksh": False,
}
"""Whether the wrapper's subshell has otto's INT trap (``sh`` can be any of these)."""


@pytest.mark.parametrize("exec_", [False, True], ids=["run", "exec"])
@pytest.mark.parametrize("name", [n for n in _NAMES if n != "sh"])
def test_only_dash_and_ash_get_the_int_trap_and_the_session_never_does(name, exec_, tmp_path):
    """``trap`` lists it inside the wrapper; the session's next command lists none."""
    frame = _frame_for(name)
    out = _piped(
        name,
        tmp_path,
        _payload(frame, "trap", exec_=exec_, owned=True),
        _payload(frame, "trap", exec_=exec_, owned=False),
    )
    inside, code = _result(frame, out, exec_=exec_)
    assert code == 0
    assert ("exit 130" in inside) is _GETS_THE_TRAP[name], inside
    after = out[frame.end_pattern(M).search(out).end() :]
    assert "exit 130" not in after, after
