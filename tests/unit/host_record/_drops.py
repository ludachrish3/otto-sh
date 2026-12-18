"""A connection that drops in the middle of one command, on the ssh double.

The double's channel raises an armed fault at the first read that carries
the BEGIN record of one named command's frame: the command was typed and
started, and its answer never comes. Each read is counted with the frames
it carried, so :func:`assert_raised_once` proves where the fault was
delivered before any judge reads what otto made of it. Once the fault is
raised the far end is dead (reads end, writes are refused, otto's marked
stop cannot run) or, where a test asks, still a live shell.
"""

import dataclasses
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from tests._fixtures.fake_shell import unquoted_body

from . import _shell, double_ssh
from ._install import installed
from ._ledger import HarnessFault, Ledger
from ._record import Recorder
from ._shell import Script, load_scripts
from .scenarios_ssh import build_host, build_world


@dataclasses.dataclass(frozen=True)
class Delivered:
    """One fault raised: the commands whose frames the read carried, the read, the exception."""

    commands: "tuple[str, ...]"
    read: int
    raised: BaseException


@dataclasses.dataclass
class Drop:
    """The armed fault for *command*, and what the channel delivered."""

    command: str
    fault: "BaseException | None"
    after: str = "dead"
    """What the far end is once the fault is raised: ``dead`` (the connection is gone: reads
    end, writes are refused) or ``live`` (the shell still answers what is typed)."""
    begins: "dict[bytes, str]" = dataclasses.field(default_factory=dict)
    """Every frame's BEGIN record the shell printed, with the command it frames."""
    first_read: "dict[str, int]" = dataclasses.field(default_factory=dict)
    """For each command, the first read that carried its BEGIN record."""
    delivered: "list[Delivered]" = dataclasses.field(default_factory=list)
    reads: int = 0
    """How many reads the channels delivered."""


AFTER = ("dead", "live")


def dropping(
    monkeypatch: pytest.MonkeyPatch, command: str, fault: BaseException, after: str = "dead"
) -> Drop:
    """Raise *fault* once, at the read that carries *command*'s BEGIN record."""
    if after not in AFTER:
        raise ValueError(f"after is one of {AFTER}, not {after!r}")
    drop = Drop(command, fault, after)
    run_framed = _shell.Shell._run_framed
    read = double_ssh._Stdout.read

    def framed(self, frame) -> None:
        drop.begins[frame.begin.encode()] = unquoted_body(frame.cmd)
        run_framed(self, frame)

    async def reading(self, n: int = -1) -> bytes:
        out = await read(self, n)
        here = tuple(cmd for begin, cmd in drop.begins.items() if begin in out)
        index, drop.reads = drop.reads, drop.reads + 1
        for cmd in here:
            drop.first_read.setdefault(cmd, index)
        if drop.fault is None or command not in here:
            return out
        armed, drop.fault = drop.fault, None
        drop.delivered.append(Delivered(here, index, armed))
        if after == "dead":
            self.shell.connection.lose()
        raise armed

    monkeypatch.setattr(_shell.Shell, "_run_framed", framed)
    monkeypatch.setattr(double_ssh._Stdout, "read", reading)
    return drop


def assert_raised_once(drop: Drop, command: str, fault: type) -> None:
    """*fault* was raised exactly once, at the first read that carried *command*'s frame."""
    assert len(drop.delivered) == 1, f"the fault was raised other than once: {drop.delivered}"
    (got,) = drop.delivered
    assert command in got.commands, f"the fault was raised at a read framing {got.commands}"
    assert got.read == drop.first_read.get(command), (
        f"the fault was raised at read {got.read}; the read that framed it: "
        f"{drop.first_read.get(command)}"
    )
    assert type(got.raised) is fault, (
        f"{type(got.raised).__name__} was raised, not {fault.__name__}"
    )


async def on_the_double(
    monkeypatch: pytest.MonkeyPatch,
    scripts: "list[Script]",
    call: "Callable[[Any], Awaitable[Any]]",
    where: str,
) -> Any:
    """What *call* gives over a fresh ``unix-ssh`` host whose shell also knows *scripts*.

    A raised exception is the answer, returned; a fault the harness recorded is
    raised as :class:`HarnessFault`, never judged.
    """
    load_scripts()
    monkeypatch.setattr(_shell, "SCRIPTS", [*scripts, *_shell.SCRIPTS])
    world = build_world("base")
    ledger = Ledger()
    with installed(world, Recorder(ledger), ledger, where=where):
        host = build_host(world, "base", None)
        try:
            try:
                got = await call(host)
            except Exception as exc:  # noqa: BLE001 - what the call raised is its answer
                got = exc
        finally:
            await host.close()
    if ledger.faults:
        raise HarnessFault(f"{where}: {ledger.faults}")
    return getattr(got, "only", got)
