"""The shell model's user stack: ``su`` asks, a wrong password changes nothing, ``exit`` undoes."""

import pytest

from ._generate import name_world_secrets
from ._ledger import Ledger
from ._record import Recorder
from ._shell import Shell, load_scripts
from .scenarios_ssh import LOGIN, OWN, build_world


def _shell() -> tuple[Shell, Recorder, Ledger]:
    load_scripts()
    world = build_world("base")
    ledger = Ledger()
    recorder = Recorder(ledger)
    name_world_secrets(recorder, world)
    return Shell(world, recorder, ledger, user=LOGIN, channel="c1.ch1"), recorder, ledger


@pytest.mark.asyncio
async def test_su_asks_and_the_wrong_password_leaves_the_user_unchanged():
    shell, recorder, ledger = _shell()
    shell.write(f"su - {OWN}\n")
    assert shell.read_available() == b"Password: "
    shell.write(shell.world.passwords[(LOGIN, "su")] + "\n")
    assert b"Authentication failure" in shell.read_available()
    assert (shell.user, shell.cwd, shell.stack) == (LOGIN, "/home/alice", [])
    answered = [s for s in recorder.outside if s["step"] == "prompt-answered"]
    assert answered == [{"step": "prompt-answered", "channel": "c1.ch1", "credential": LOGIN}]
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_exit_returns_to_the_user_before_the_switch():
    shell, _recorder, ledger = _shell()
    shell.write(f"su - {OWN}\n")
    shell.write(shell.world.passwords[(OWN, "su")] + "\n")
    assert (shell.user, shell.cwd, shell.env["HOME"]) == (OWN, "/home/bob", "/home/bob")
    shell.write("exit\n")
    assert (shell.user, shell.cwd, shell.env["HOME"]) == (LOGIN, "/home/alice", "/home/alice")
    assert not shell.ended
    shell.write("exit\n")
    assert shell.ended
    assert ledger.faults == []
