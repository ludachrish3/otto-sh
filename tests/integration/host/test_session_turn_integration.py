"""One command at a time on a session, on the bed's transports (#1901).

The hostless pins (``tests/unit/host/test_session_turn.py``) drive a
``LocalHost`` shell; these drive the same gathers over a real ssh and telnet
session on ``test1``, where the issue measured each caller handed another
command's output as ``Success``, or failed as never run. Each concurrent
caller waits its turn, in the order it asked, and gets exactly its own
command's output and status: ``host.run`` on the host's default session,
``run`` on one named session, and ``cmd`` on one application.

The order is read from the shell: each command bumps a variable the session
keeps between commands and prints it.

Carries no ``stability`` marker, so it rides the ordinary Unix lab lanes.
"""

import asyncio

import pytest

from otto.examples.app_shell import PyRepl
from otto.host.host import Host

pytestmark = pytest.mark.timeout(120)

_CALLERS = 6
_BACKENDS = pytest.mark.parametrize("host1", ["ssh", "telnet"], indirect=True)


def _bumping(n: int) -> str:
    """A command that sleeps a little, then prints its caller's tag and the turn it ran in."""
    return f"sleep 0.{n % 3}; __turn=$((${{__turn:-0}} + 1)); echo run{n}:$__turn"


@_BACKENDS
@pytest.mark.asyncio
async def test_concurrent_host_runs_each_get_their_own_output_in_order(host1: Host) -> None:
    outs = await asyncio.gather(*(host1.run(_bumping(n), timeout=30) for n in range(_CALLERS)))
    got = [(o.only.status.name, o.only.output) for o in outs]
    assert got == [("Success", f"run{n}:{n + 1}") for n in range(_CALLERS)]


@_BACKENDS
@pytest.mark.asyncio
async def test_concurrent_runs_on_one_named_session_each_get_their_own_output(
    host1: Host,
) -> None:
    async with await host1.open_session("session_turn") as session:
        outs = await asyncio.gather(
            *(session.run(_bumping(n), timeout=30) for n in range(_CALLERS))
        )
    got = [(o.only.status.name, o.only.output) for o in outs]
    assert got == [("Success", f"run{n}:{n + 1}") for n in range(_CALLERS)]


@_BACKENDS
@pytest.mark.asyncio
async def test_concurrent_app_shell_cmds_each_get_their_own_output(host1: Host) -> None:
    async with PyRepl(host1) as py:
        await py.cmd("import time; t = 0")
        outs = await asyncio.gather(
            *(
                py.cmd(f"time.sleep(0.{n % 3}); t += 1; print(f'o{n}:{{t}}')", timeout=30)
                for n in range(_CALLERS)
            )
        )
    assert [o.output for o in outs] == [f"o{n}:{n + 1}" for n in range(_CALLERS)]
