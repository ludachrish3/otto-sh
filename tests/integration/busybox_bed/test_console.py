"""bb1350's serial console: a BusyBox getty on ttyS1, served by QEMU on test1:2450.

The wiring proof (raw telnet through an SSH forward into test1, no otto
console code) and one login + run over otto's ``console`` term. Here rather
than under ``tests/e2e/console/`` so the rows join the BusyBox bed's xdist
group and its bed-down policy. Every test leaves the line at ``bb1350
login:``; the ``_line_left_at_login`` fixture checks, and resets with
``logout`` before failing a test that did not.
"""

import re
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from otto.host.host import exec_own
from tests._fixtures.labdata import host_data
from tests.e2e.console._raw import console_answer, ends_at_login, nudge, raw_console, server_cred
from tests.integration.busybox_bed.conftest import _build_guest, _require_guest

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(180)]

_NE = "bb1350"
HOP_ID = "test1"
"""The hop ``hop_on_this_loop`` (tests/integration/conftest.py) rebuilds per test and closes."""
_OPTS = host_data(_NE)["console_options"]


@pytest_asyncio.fixture(autouse=True)
async def _line_left_at_login() -> AsyncIterator[None]:
    _require_guest(_NE)
    yield
    answer = await console_answer(_OPTS["server"], _OPTS["port"])
    if ends_at_login(answer):
        return
    host, _version = _build_guest(_NE, term="console")
    try:
        restored = await host.logout()
    finally:
        await host.close()
    # Re-probe rather than trust the reset's own word for it.
    after = await console_answer(_OPTS["server"], _OPTS["port"])
    pytest.fail(
        f"the test left {_NE}'s console ({_OPTS['server']}:{_OPTS['port']}) off its login "
        f"prompt; it answered {answer!r}; `logout` then said {restored.value!r}, and the "
        f"line then answered {after!r}"
        + ("" if ends_at_login(after) else " (STILL NOT at login: reset it by hand)")
    )


async def test_bb1350_console_shows_its_getty():
    server = host_data(_OPTS["server"])
    cred = server_cred(_OPTS["server"])
    async with raw_console(server["ip"], cred.login, cred.password, _OPTS["port"]) as line:
        out = await nudge(line)
    assert re.search(rb"bb1350 login: ?$", out.rstrip(b"\r\n")), out


async def test_bb1350_console_login_and_run():
    host, _version = _build_guest(_NE, term="console")
    try:
        res = (await host.run("id -un")).only
        assert res.retcode == 0, res
        assert res.output == host_data(_NE)["creds"][0]["login"]
    finally:
        await host.close()


@pytest.mark.timeout(240)
@pytest.mark.parametrize("declared", [False, True], ids=["off", "wrongly-on"])
async def test_probe_sees_that_qemu_takes_more_than_the_command(hop_on_this_loop, declared: bool):
    """QEMU takes the character after telnet's no-operation command too, so the word is changed.

    With the setting on, otto's answers to output would eat what it types. The
    whole probe goes without them, and so does the close: its logout arrives
    whole, as the fixture sees at the line's login prompt.
    """
    options = {**_OPTS, "accepts_iac_nop": declared}
    host, _version = _build_guest(_NE, term="console", console_options=options)
    try:
        said = [str(line) for line in (await host.probe()).value]
    finally:
        await host.close()
    [line] = [line for line in said if line.startswith("console_options.accepts_iac_nop: on port")]
    assert f"was changed; the setting is {'on' if declared else 'off'}" in line


async def test_bb1350_console_rm_removes_with_an_alias():
    """``host.rm`` on a real serial terminal, the shared session carrying ``rm -i``.

    A console's exec types into the one session ``run`` uses, so the alias
    the user defines there is in the shell otto's own rm meets. The user's
    own ``exec`` of ``rm`` is the control: it meets the alias and keeps its
    file.
    """
    host, _version = _build_guest(_NE, term="console")
    f, g = "/tmp/otto-own-console-f", "/tmp/otto-own-console-g"
    try:
        alias = (await host.run("alias rm='rm -i'")).only
        assert alias.retcode == 0, alias
        assert (await exec_own(host, f": > {f} && : > {g}")).retcode == 0
        removed = await host.rm(f)
        assert removed.status.is_ok, removed
        left = await exec_own(host, f"test -e {f}")
        assert left.retcode == 1, (
            f"host.rm reported success and left {f}: the console session's `rm -i` alias "
            f"reached otto's own rm"
        )
        kept = await host.exec(f"rm {g}")
        assert kept.retcode == 0, f"the user's rm exited {kept.retcode}: {kept!r}"
        assert (await exec_own(host, f"test -e {g}")).retcode == 0, (
            f"the user's `rm {g}` removed the file, so the console session's `rm -i` alias "
            f"did not reach a command the user wrote ({kept.output!r})"
        )
    finally:
        await exec_own(host, f"rm -f {f} {g}")
        await host.run("unalias rm")
        await host.close()


async def test_bb1350_console_set_e_stops_an_own_exec_not_the_shell():
    """A parent ``set -e``, then ``set -eu``, stops an own exec at its failure; the shell lives.

    The console's exec types into the default session, so the shell the
    options are set in is the one the exec frame saves and restores them in.
    """
    host, _version = _build_guest(_NE, term="console")
    try:
        assert (await host.run("set -e")).only.retcode == 0
        stopped = await exec_own(host, "false; echo after")
        assert stopped.retcode != 0, f"set -e did not stop the own exec: {stopped!r}"
        assert "after" not in stopped.output, f"set -e did not stop the own exec: {stopped!r}"
        assert (await host.run("echo alive")).only.output == "alive"

        assert (await host.run("set -u")).only.retcode == 0
        unset = await exec_own(host, 'echo "$OTTO_UNSET_1405_VAR"; echo after')
        assert unset.retcode != 0, f"set -u did not stop the own exec: {unset!r}"
        assert "after" not in unset.output, f"set -u did not stop the own exec: {unset!r}"
        assert (await host.run("echo alive")).only.output == "alive"
    finally:
        await host.run("set +eu")
        await host.close()
