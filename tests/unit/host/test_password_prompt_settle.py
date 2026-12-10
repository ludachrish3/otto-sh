"""A password is typed after the input flush that may follow its prompt (#1898).

BusyBox 1.21 and 1.22 ``su`` print ``Password:`` and only then discard the
terminal's pending input, so a password typed the instant the prompt is read
can be thrown away: an elevated command then waits on a prompt nobody answers,
and a switch has its first probe read as the password. BusyBox ``login`` of
those releases does the same. Every answer otto types at a prompt it matched
waits the same settle first
(:func:`otto.host.secret_wire.settle_before_password`). The ``su`` answers are
driven here against a ``su`` that flushes after its prompt: the elevated
command's through a real shell on a pty and the stand-in ``su``
(:mod:`tests._fixtures.fake_elevation`), the switch's through the shell model.
The two logins are held to the order: the settle after the prompt, the
password after the settle.

The flush follows the prompt by a third of the settle, so the settle as
shipped is what the ``su`` cases need.
"""

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from otto.host import console, secret_wire, telnet
from otto.host.command_frame import ExecInput
from otto.host.login_proxy import Cred, run_proxy
from otto.host.telnet import TelnetClient
from tests._fixtures.fake_elevation import install_fake_elevation
from tests._fixtures.fake_shell import ModelIO, ShellModel
from tests.unit.host._pty_session import pty_session
from tests.unit.host.test_console_client import _client as console_client
from tests.unit.host.test_privilege import _host_with_userland

_PASSWORD = "secret"
# The acting login is admin; su answers with root's password.
_SU_LOGIN = [Cred(login="admin", password=_PASSWORD), Cred(login="root", password=_PASSWORD)]
_FLUSH_GAP = secret_wire._PASSWORD_PROMPT_SETTLE / 3


@pytest.fixture
def flushing_su_on_path(tmp_path: Path) -> dict[str, str]:
    """An environment overlay whose ``su -c`` discards input for a moment after its prompt."""
    return install_fake_elevation(
        tmp_path / "elevation",
        password=_PASSWORD,
        keeps_timestamp=True,
        su_flush_gap=_FLUSH_GAP,
    )


@pytest.mark.asyncio
async def test_a_run_elevated_by_su_is_answered_after_the_flush(flushing_su_on_path):
    host = await _host_with_userland("su", _SU_LOGIN)
    e = host._elevate("echo otto-ran")
    async with pty_session("bash", env=flushing_su_on_path) as s:
        r = await s.run_cmd(cmd=e.command, timeout=5, expects=e.expects)
    assert (r.timed_out, r.retcode, r.output.endswith("otto-ran")) == (False, 0, True), r


@pytest.mark.asyncio
async def test_an_exec_elevated_by_su_is_answered_after_the_flush(flushing_su_on_path):
    host = await _host_with_userland("su", _SU_LOGIN)
    e = host._elevate("echo otto-ran", exec_input=ExecInput(stdin_eof=True))
    async with pty_session("bash", env=flushing_su_on_path) as s:
        r = await s.exec_(e.command, timeout=5, expects=e.expects, credential=e.reads_credential_fd)
    assert (r.timed_out, r.retcode, r.output.endswith("otto-ran")) == (False, 0, True), r


@pytest.mark.asyncio
async def test_the_stand_in_su_flushes_one_gap_after_its_prompt_however_slow_it_starts(
    flushing_su_on_path, tmp_path: Path
):
    """The flush follows the prompt by the gap, not by the flushing program's start-up too.

    A busy runner starts an interpreter slowly. Where the stand-in ``su``
    started its flusher after the prompt, that start-up sat between the prompt
    and the flush, and a slow one pushed the flush past otto's settle, onto the
    answer it then discarded. Here the interpreter takes a whole settle longer
    to start than it does.
    """
    slow = tmp_path / "slow-python"
    slow.write_text(
        f'#!/bin/sh\nsleep {secret_wire._PASSWORD_PROMPT_SETTLE}\nexec {sys.executable} "$@"\n'
    )
    slow.chmod(0o755)
    (Path(flushing_su_on_path["FAKE_SUDO_DIR"]) / "python").write_text(f"{slow}\n")
    await test_an_exec_elevated_by_su_is_answered_after_the_flush(flushing_su_on_path)


@pytest.mark.asyncio
async def test_a_switch_by_su_is_answered_after_the_flush():
    shell = ShellModel(
        user="admin", password="sqlpw", challenges=True, flushes_after_prompt=_FLUSH_GAP
    )
    mysql = Cred(login="mysql", password="sqlpw", proxy="su", via="admin")
    await run_proxy(ModelIO(shell), mysql, via=Cred(login="admin", password="x"), host_id="h1")
    assert (shell.discarded, shell.auth_failures, shell.user) == (0, 0, "mysql")


@pytest.mark.asyncio
async def test_a_telnet_login_settles_between_the_prompt_and_the_password(monkeypatch):
    c = TelnetClient(host="10.0.0.1", user="u", password="p")
    c.reader = asyncio.StreamReader()
    c.writer = MagicMock()
    c.reader.feed_data(b"login:Password:")
    written_at_settle: list[bytes] = []

    async def settle() -> None:
        written_at_settle.append(b"".join(w.args[0] for w in c.writer.write.call_args_list))

    monkeypatch.setattr(telnet, "settle_before_password", settle)
    await asyncio.wait_for(c.login(), timeout=2)
    written = b"".join(w.args[0] for w in c.writer.write.call_args_list)
    assert (written_at_settle, written) == ([b"u\r\n"], b"u\r\np\r\n")


@pytest.mark.asyncio
async def test_a_console_login_settles_between_the_prompt_and_the_password(monkeypatch):
    c = console_client([(b"\r", b"\r\ntest2 login: "), (b"test\r", b"Password: ")])
    written_at_settle: list[bytes] = []

    async def settle() -> None:
        written_at_settle.append(bytes(c.reader.written))

    monkeypatch.setattr(console, "settle_before_password", settle)
    await c.login_sequence()
    assert (written_at_settle, c.reader.written) == ([b"\rtest\r"], b"\rtest\rPassword1\r")


def test_only_the_matched_su_prompt_waits_for_the_flush():
    """sudo's prompt is otto's own and sudo sets the terminal first: its answer is typed at once."""

    async def answers(elevation: str, creds: list[Cred]) -> list[bool]:
        host = await _host_with_userland(elevation, creds)
        return [a.settles for a in host._elevate("true").expects]

    assert asyncio.run(answers("su", _SU_LOGIN)) == [True]
    assert asyncio.run(answers("sudo", [Cred(login="admin", password=_PASSWORD)])) == [False]
