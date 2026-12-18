"""A proxied ``otto login --user`` proves its landing shell before the first hop (#2080).

The telnet login writes the password and returns: nothing on the bridge
path waits for the shell the login starts. While ``login(1)`` is still
opening that session (PAM, the message of the day) the terminal is not yet
the shell's, and a line typed into it is thrown away unechoed. A ``su`` typed
then never runs, so the hop's resync probe, sent after its settle, is
answered by the LANDING shell, and the identity check reports "after becoming
'mysql' the shell answered as 'vagrant'" quoting the message of the day.

The double below is that login: it prints the message of the day, discards
every line written before its shell starts, then runs a :class:`ShellModel`.
"""

from __future__ import annotations

import asyncio

import pytest

from otto.host import login_proxy
from otto.host.interact import _replay_proxy_hops
from otto.host.login_proxy import Cred
from otto.host.secret_wire import reveal_bytes
from tests._fixtures.fake_shell import ShellModel, is_resync

_MOTD = (
    "Welcome to Ubuntu 24.04.2 LTS (GNU/Linux 6.8.0-86-generic x86_64)\r\n"
    "\r\n * Documentation:  https://help.ubuntu.com\r\n"
)


class _StartingLogin:
    """A telnet login whose shell starts *starts_in* seconds after the password.

    Until then every line written is discarded, as ``login(1)`` does with
    typeahead while it opens the session; from then on a :class:`ShellModel`
    runs each line in order and says what it has to say.
    """

    def __init__(self, *, user: str, starts_in: float) -> None:
        self.shell = ShellModel(user=user, challenges=True)
        self.discarded: list[str] = []
        self.ran: list[str] = []
        self._out: asyncio.Queue[bytes] = asyncio.Queue()
        self._out.put_nowait(_MOTD.encode())
        self._starts_at = asyncio.get_running_loop().time() + starts_in

    async def write_remote(self, data: bytes) -> None:
        text = reveal_bytes(data).decode()
        if asyncio.get_running_loop().time() < self._starts_at:
            self.discarded.append(text)
            return
        self.ran.append(text)
        self.shell.wrote(text)
        said = self.shell.reply()
        if said is not None:
            self._out.put_nowait(f"\r\n{said}\r\n".encode())

    async def read_remote(self) -> bytes:
        return await self._out.get()


@pytest.mark.asyncio
@pytest.mark.usefixtures("virtual_clock")
async def test_the_first_hop_is_typed_only_once_the_landing_shell_answers(monkeypatch) -> None:
    """The switch lands in the shell, so the hop's proof is answered by ``mysql``.

    Fails before #2080's fix with ``after becoming 'mysql' the shell answered
    as 'vagrant'``: the ``su`` went into the starting login and was thrown away.
    """
    # Only how long a hop watches for `su`'s prompt: before the fix the
    # discarded `su` raises none, and the watch would run its full 5 s.
    monkeypatch.setattr(login_proxy, "_PROMPT_WATCH", 1.0)
    login = _StartingLogin(user="vagrant", starts_in=0.2)

    await _replay_proxy_hops(
        write_remote=login.write_remote,
        read_remote=login.read_remote,
        newline=b"\r",
        proxy_hops=[Cred(login="mysql", password="pw", proxy="su")],
        via_login="vagrant",
        host_id="test1",
    )

    assert login.shell.user == "mysql"
    assert all(is_resync(text) for text in login.discarded), login.discarded
    assert [t for t in login.ran if not is_resync(t)] == ["su - mysql\r", "pw\r"]


@pytest.mark.asyncio
async def test_a_landing_shell_that_is_someone_else_is_refused_before_the_switch() -> None:
    """The landing proof checks who answered, so no hop is typed into the wrong account."""
    login = _StartingLogin(user="intruder", starts_in=0.0)

    with pytest.raises(login_proxy.LoginProxyError, match="answered as 'intruder', not 'vagrant'"):
        await _replay_proxy_hops(
            write_remote=login.write_remote,
            read_remote=login.read_remote,
            newline=b"\r",
            proxy_hops=[Cred(login="mysql", password="pw", proxy="su")],
            via_login="vagrant",
            host_id="test1",
        )
    assert all(is_resync(text) for text in login.ran), login.ran
