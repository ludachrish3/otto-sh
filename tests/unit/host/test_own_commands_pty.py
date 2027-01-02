"""An own command runs as written on a real terminal, aliases or not (#1405).

Every shell of the matrix runs otto's own handshake, frames and read loop on a
pty (``_pty_session``), after an rc that defines the aliases a person has:
``rm -i`` (the defect: it reads end of file and keeps the file), ``ls
--color=always`` (escape sequences in the listing), a trailing-space ``sudo``
alias and, in zsh, a global alias that rewrites a bare word.
"""

import asyncio
import contextlib
import os
import re
import shlex
import shutil
import socket
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from otto.host import daemon
from otto.host.command_frame import BashFrame, ExecInput, ExecRestore
from otto.host.connections import ConnectionManager
from otto.host.options import NcOptions
from otto.host.session import render_payload
from otto.host.survey.dial import _bounded as _dial_bounded
from otto.host.survey.dial import hop_dial_script
from otto.host.transfer.nc import NcFileTransfer
from otto.host.userland import bounded_command
from otto.result import CommandResult
from otto.utils import wait_for, wait_for_async
from scripts.process_group import process_state, session_members
from tests.unit.host._nc_listener_helpers import userland
from tests.unit.host._pty_session import (
    ARMED,
    PTY_SHELLS,
    PtySession,
    owned_run_expired,
    pty_session,
)
from tests.unit.host.test_exec_frame import _cancel_once_armed
from tests.unit.host.test_exec_stdin import _FD3_SHELLS
from tests.unit.host.test_frame_shell_portability import FRAME_EDGE_CASES

_RC = "alias rm='rm -i'; alias ls='printf \"\\033[1m\"; ls'; alias sudo='sudo '"
"""The person's aliases. ``ls`` prints an escape itself, rather than asking ``ls`` to colour:
whether an ``ls`` colours its listing depends on the host's ``ls`` and its environment (a
CI runner sets ``NO_COLOR``, and some ``ls`` honour it), and the control must not."""
_SHAPES = ["run", "exec"]


def _rc(name: str) -> str:
    return _RC + "; alias -g __otto_g='echo G'" if name == "zsh" else _RC


async def _go(
    s: PtySession,
    cmd: str,
    shape: str,
    owned: bool,
    *,
    timeout: float = 5,
    credential: bool = False,
    identity: "str | None" = None,
) -> CommandResult:
    """Run *cmd* through ``run_cmd`` as a ``run`` or an ``exec``, owned or not."""
    exec_input = None
    if shape == "exec":
        exec_input = ExecInput(
            stdin_eof=True, restore=ExecRestore.BASELINE, credential=credential, identity=identity
        )
    return await s.run_cmd(cmd=cmd, exec_input=exec_input, owned=owned, timeout=timeout)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_an_owned_rm_removes_the_file_and_the_users_rm_keeps_it(name, tmp_path: Path):
    files = {k: tmp_path / k for k in ("run", "exec", "kept_exec", "kept_run")}
    for f in files.values():
        f.write_text("x")
    async with pty_session(name, rc=_rc(name)) as s:
        assert (await _go(s, f"rm {files['run']}", "run", True)).retcode == 0
        assert (await _go(s, f"rm {files['exec']}", "exec", True)).retcode == 0
        # The user's `rm -i` reads end of file and answers no: the defect, as a control.
        assert (await _go(s, f"rm {files['kept_exec']}", "exec", False)).retcode == 0
        assert (await _go(s, f"rm {files['kept_run']} </dev/null", "run", False)).retcode == 0
        assert (await s.run_cmd(cmd="alias rm", timeout=5)).retcode == 0  # the parent kept it
    assert [f.exists() for f in files.values()] == [False, False, True, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_an_owned_listing_shows_no_escape(name, shape, tmp_path: Path):
    (tmp_path / "d").mkdir()
    async with pty_session(name, rc=_rc(name)) as s:
        unowned = await _go(s, f"ls {tmp_path}", shape, False)
        r = await _go(s, f"ls {tmp_path}", shape, True)
    assert "\x1b" in unowned.output  # the control: the user's `ls` alias ran
    assert (r.output, r.retcode) == ("d", 0)
    assert "\x1b" not in r.output


@pytest.mark.asyncio
@pytest.mark.skipif("zsh" not in PTY_SHELLS, reason="zsh is not installed")
async def test_zsh_does_not_rewrite_a_one_word_owned_payload():
    async with pty_session("zsh", rc=_rc("zsh")) as s:
        assert (await _go(s, "__otto_g", "run", False)).output == "G"
        for shape in _SHAPES:
            r = await _go(s, "__otto_g", shape, True)
            assert (r.output.endswith("G"), r.retcode) == (False, 127), (shape, r)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_a_quote_and_an_empty_command(name, shape):
    async with pty_session(name, rc=_rc(name)) as s:
        quoted = await _go(s, "echo 'a b'", shape, True)
        empty = await _go(s, "", shape, True)
    assert (quoted.output, quoted.retcode) == ("a b", 0)
    assert (empty.output, empty.retcode) == ("", 0)


_NESTED = [
    ("cat <<'EOF'\nit's\nEOF", "it's"),
    ("SUDO_PROMPT='p' env sh -c 'echo '\\''in'\\'''", "in"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_the_frame_edge_cases_and_nested_quoting_come_back_owned(name, shape):
    cases = [(c.text, c.expected, c.code) for c in FRAME_EDGE_CASES]
    cases += [(text, expected, 0) for text, expected in _NESTED]
    async with pty_session(name, rc=_rc(name)) as s:
        for text, expected, code in cases:
            r = await _go(s, text, shape, True)
            assert (r.timed_out, r.output, r.retcode) == (False, expected, code), text


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_exit_3_comes_back_and_the_session_survives(name, shape):
    async with pty_session(name, rc=_rc(name)) as s:
        r = await _go(s, "exit 3", shape, True)
        after = await _go(s, "echo next", "run", False)
    assert (r.timed_out, r.retcode) == (False, 3)
    assert (after.output, after.retcode) == ("next", 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _FD3_SHELLS)
async def test_fd3_reaches_an_owned_exec(name):
    probe = "if ( : <&3 ) 2>/dev/null; then echo fd3-open; else echo fd3-closed; fi"
    async with pty_session(name, rc=_rc(name)) as s:
        kept = await _go(s, probe, "exec", True, credential=True)
        closed = await _go(s, probe, "exec", True)
    assert (kept.output, closed.output) == ("fd3-open", "fd3-closed")


@pytest.mark.asyncio
@pytest.mark.parametrize("options", ["set -e", "set -eu"])
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_a_parent_set_e_and_set_eu_stop_an_owned_exec_not_the_shell(name, options):
    async with pty_session(name, rc=_rc(name)) as s:
        try:
            assert (await s.run_cmd(cmd=options, timeout=5)).retcode == 0
            failed = await _go(s, "false; echo after", "exec", True)
            unset = await _go(s, 'echo "$__otto_unset"; echo after', "exec", True)
            if options == "set -e":
                unset = failed
            alive = await s.run_cmd(cmd="echo alive", timeout=5)
        finally:
            await s.run_cmd(cmd="set +eu", timeout=5)
    assert "after" not in failed.output
    assert failed.retcode != 0
    if options == "set -eu":
        assert "after" not in unset.output
        assert unset.retcode != 0
    assert alive.output == "alive"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_an_owned_run_under_set_e_behaves_as_the_unowned_run(name):
    outcomes = []
    for owned in (False, True):
        async with pty_session(name, rc=_rc(name), setup="set -e") as s:
            r = await _go(s, "false", "run", owned, timeout=3)
            outcomes.append((r.retcode, r.timed_out, s.alive))
    assert outcomes[0] == outcomes[1], outcomes


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_aliases_of_the_wrapper_s_own_words_are_bypassed(name, shape):
    async with pty_session(name, rc=_rc(name)) as s:
        # Not in `rc`: zsh's handshake runs a bare `eval`.
        defined = await _go(
            s, "alias unalias='echo U'; alias eval='echo E'; alias trap='echo T'", "run", False
        )
        assert defined.retcode == 0, defined
        if name == "zsh":
            await _go(s, "alias -g INT=')' 2=')'", "run", False)
        r = await _go(s, "echo ok; exit 3", shape, True)
    assert (r.output, r.retcode) == ("ok", 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [n for n in ("bash", "dash", "busybox-sh") if n in PTY_SHELLS])
async def test_an_owned_run_resets_a_caught_signal_handler(name):
    cmd = "/bin/sh -c 'kill -USR1 \"$PPID\"'; echo SURVIVED"
    async with pty_session(name, rc=_rc(name) + "; trap 'echo caught' USR1") as s:
        unowned = await _go(s, cmd, "run", False)
        owned = await _go(s, cmd, "run", True)
    assert (unowned.output.endswith("SURVIVED"), unowned.retcode) == (True, 0)
    assert owned.retcode == 138
    # bash reports the signal with the command's text, which holds the word: only
    # the echo's own output line would prove the subshell went on.
    assert "SURVIVED" not in [line.strip() for line in owned.output.splitlines()]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_the_identity_mark_survives_an_owned_exec(name):
    mark = "0123abcd4567ef89"
    async with pty_session(name, rc=_rc(name)) as s:
        statement = BashFrame().identity_mark_statement(mark=mark)
        assert (await _go(s, statement, "run", False)).retcode == 0
        first = await _go(s, "echo ran", "exec", True, identity=mark)
        second = await _go(s, "echo ran", "exec", True, identity=mark)
        assert not s.identity_lost
    assert (first.output, second.output) == ("ran", "ran")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_a_timed_out_owned_run_leaves_the_session_usable(name):
    async with pty_session(name, rc=_rc(name)) as s:
        stopped = await owned_run_expired(s)
        owned = await _go(s, "echo ok", "run", True)
        unowned = await _go(s, "echo ok", "run", False)
        alias = await s.run_cmd(cmd="alias rm", timeout=5)
    assert stopped.timed_out
    assert ARMED in stopped.output
    assert (owned.output, unowned.output, alias.retcode) == ("ok", "ok", 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_a_signal_death_reports_the_same_status_owned_and_unowned(name, shape):
    cmd = f"sh -c {shlex.quote('kill -TERM $$')}"
    async with pty_session(name, rc=_rc(name)) as s:
        unowned = await _go(s, cmd, shape, False)
        owned = await _go(s, cmd, shape, True)
    assert (owned.timed_out, unowned.timed_out) == (False, False)
    assert owned.retcode == unowned.retcode


_ENDS = ["ctrl-c", "hang-up"]


def _gnu(command: str) -> str:
    return bounded_command(command, 40, timeout_style="coreutils")


_CAPS: "dict[str, tuple[Callable[[str], str], str]]" = {
    "none": (str, ""),
    "gnu": (_gnu, ""),
    "gnu-without-job-control": (_gnu, "set +m"),
    "busybox": (_gnu, ""),
    "no-timeout": (lambda command: _dial_bounded(command, 40, "absent"), ""),
}
"""Each time cap otto puts on a command of its own, and what the shell ran before it."""
_TWO_SHELLS = [name for name in ("bash", "ksh", "dash") if name in PTY_SHELLS][:2]
"""For the caps that never had the fault: ksh93 reports and forks unlike the others."""


def _shells(cap: str) -> "list[str]":
    """Every shell with GNU ``timeout``, which can hide a command from the terminal, or no cap."""
    return PTY_SHELLS if cap in ("none", "gnu", "coreutils") else _TWO_SHELLS


def _left(shell: int) -> "list[int]":
    """What still runs of the session the *shell* leads, the shell itself left out."""
    return [
        pid
        for pid in session_members(shell)
        if pid != shell and process_state(pid) not in (None, "Z")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", _ENDS)
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize(("name", "cap"), [(n, cap) for cap in _CAPS for n in _shells(cap)])
async def test_a_command_of_ottos_ends_with_its_terminal(name, shape, cap, how, tmp_path: Path):
    """Ctrl-C and a lost connection end it, and the shell answers after a Ctrl-C.

    The payload is a program that waits as a hung one does. Its first line says it runs.
    """
    capped, setup = _CAPS[cap]
    payload = capped("sh -c 'echo arm\"\"ed; exec sleep 300'")
    env = {}
    if cap == "busybox":
        busybox = shutil.which("busybox")
        if busybox is None:
            pytest.skip("busybox is not installed")
        (tmp_path / "timeout").symlink_to(busybox)
        env["PATH"] = f"{tmp_path}:{os.environ['PATH']}"
    exec_input = None
    if shape == "exec":
        exec_input = ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE)
    async with pty_session(name, setup=setup, env=env) as s:
        assert s._pty is not None
        shell = s._pty.proc.pid
        if how == "ctrl-c":
            await _cancel_once_armed(
                lambda cmd, sink: s.run_cmd(
                    cmd=cmd, exec_input=exec_input, owned=True, timeout=40, on_output=sink
                ),
                payload,
            )
            assert (await s.run_cmd(cmd="echo again", timeout=5)).output == "again"
        else:
            typed = render_payload(
                s._frame, payload, m=s._markers, exec_input=exec_input, terminal=True, owned=True
            )
            await s.write_transport(data=typed)
            await asyncio.wait_for(s.read_transport_until(pattern=re.compile(ARMED)), 5)
            s._pty.disconnect()
        wait_for(lambda: not _left(shell), 5, on_timeout=lambda: f"still runs: {_left(shell)}")


async def _end_it(
    s: PtySession, cmd: str, shape: str, how: str, running: "Callable[[], Awaitable[object]]"
) -> None:
    """Type *cmd*, await *running*, end it as *how* says; nothing of it may be left."""
    assert s._pty is not None
    shell = s._pty.proc.pid
    if how == "ctrl-c":
        task = asyncio.ensure_future(_go(s, cmd, shape, True, timeout=40))
        await asyncio.wait_for(running(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await s.run_cmd(cmd="echo again", timeout=5)).output == "again"
    else:
        exec_input = None
        if shape == "exec":
            exec_input = ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE)
        typed = render_payload(
            s._frame, cmd, m=s._markers, exec_input=exec_input, terminal=True, owned=True
        )
        await s.write_transport(data=typed)
        await asyncio.wait_for(running(), 5)
        s._pty.disconnect()
    await wait_for_async(
        lambda: not _left(shell), 5, on_timeout=lambda: f"still runs: {_left(shell)}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("how", _ENDS)
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize(
    ("name", "timeout_style"),
    [(name, style) for style in ("coreutils", "absent") for name in _shells(style)],
)
async def test_the_check_of_a_silent_port_ends_with_its_terminal(name, shape, timeout_style, how):
    """The dial as a hop runs it, its pipeline included: it runs once the port has its connect."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.setblocking(False)
        script = hop_dial_script(
            *server.getsockname(), timeout=40, userland=userland(timeout_style)
        )
        assert script is not None
        async with pty_session(name) as s:
            loop = asyncio.get_running_loop()
            held: list[socket.socket] = []

            async def connected() -> None:
                held.append((await loop.sock_accept(server))[0])

            try:
                await _end_it(s, script, shape, how, connected)
            finally:
                for conn in held:
                    conn.close()


_CATCHES = """\
case "$*" in *--version*) exit 0;; esac
shift 2
trap : INT
"$@"
exit $?"""
"""A ``timeout --foreground`` that outlives the Ctrl-C and exits with a status, its
command's, as the Rust one of Ubuntu 26.04 does. GNU's dies of the signal itself."""
_LAUNCHES = [
    *((name, "installed", "ctrl-c") for name in PTY_SHELLS),
    *((name, "installed", "hang-up") for name in _TWO_SHELLS),
    *((name, "catches", how) for name in _TWO_SHELLS for how in _ENDS),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize(("name", "timeout", "how"), _LAUNCHES)
async def test_a_launch_stopped_while_systemd_run_hangs_starts_nothing(
    name, timeout, how, shape, tmp_path: Path, monkeypatch
):
    """The end of the terminal's command ends the whole launch: its `else` must not run.

    The launch's own limit is far off, so only the terminal can end it in time.
    """
    monkeypatch.setattr(daemon, "_SYSTEMD_RUN_PROBE_TIMEOUT", 40)
    asked, fell = tmp_path / "asked", tmp_path / "fell"
    stubs = {
        "loginctl": "exit 0",
        "systemd-run": f": >{asked}; exec sleep 300",
        "setsid": f": >{fell}",
    }
    if timeout == "catches":
        stubs["timeout"] = _CATCHES
    for tool, script in stubs.items():
        stub = tmp_path / tool
        stub.write_text(f"#!/bin/sh\n{script}\n")
        stub.chmod(0o755)
    hangs = partial(wait_for_async, asked.exists, 5, on_timeout="systemd-run was never asked")
    async with pty_session(name, env={"PATH": f"{tmp_path}:{os.environ['PATH']}"}) as s:
        launch = daemon.launch_command("otto-test:v1:it", ["sleep", "300"])
        await _end_it(s, launch, shape, how, hangs)
    assert not fell.exists()


def _listens(shell: int, port: int) -> bool:
    """Whether a process of the session the *shell* leads listens on *port*.

    Read without connecting to it: the listening socket of the kernel's table
    is one that the process has open.
    """
    rows = [
        row.split()
        for table in ("/proc/net/tcp", "/proc/net/tcp6")  # BusyBox's netcat listens on IPv6
        if Path(table).exists()
        for row in Path(table).read_text().splitlines()[1:]
    ]
    listening = {
        f"socket:[{row[9]}]" for row in rows if row[1].endswith(f":{port:04X}") and row[3] == "0A"
    }
    for pid in _left(shell):
        with contextlib.suppress(OSError):  # the process, or a file of it, went meanwhile
            if any(str(fd.readlink()) in listening for fd in Path(f"/proc/{pid}/fd").iterdir()):
                return True
    return False


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("nc") is None, reason="netcat is not installed")
@pytest.mark.parametrize("how", _ENDS)
@pytest.mark.parametrize("name", PTY_SHELLS)
async def test_a_netcat_listener_ends_with_its_terminal(name, how, tmp_path: Path):
    """The listener of a put, as the backend spells it on a host with GNU ``timeout``."""
    backend = NcFileTransfer(
        connections=MagicMock(spec=ConnectionManager),
        name="box",
        transfer="nc",
        nc_options=NcOptions(),
        get_local_ip=lambda: "127.0.0.1",
        exec_cmd=AsyncMock(),
        userland=userland("coreutils"),
    )
    # Bound here and never listening, the port goes to no other process; a netcat
    # reuses an address, so it can still listen on it.
    with socket.socket() as held:
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
        line = backend._listener_command(port, f"< /dev/null > {tmp_path / 'dst'} 2>/dev/null")
        async with pty_session(name) as s:
            assert s._pty is not None
            shell = s._pty.proc.pid
            up = partial(
                wait_for_async,
                lambda: _listens(shell, port),
                5,
                on_timeout=lambda: f"no netcat listens, of {_left(shell)}",
            )
            await _end_it(s, line, "exec", how, up)
