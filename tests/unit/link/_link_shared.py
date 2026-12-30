"""What several test modules of the link code share: qdiscs, and what puts them on a host."""

import itertools
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import ClassVar

import pytest

from otto.link.manage import LinkState
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, LinkImpairer, Selector
from otto.link.sentinel import timer_sentinel
from otto.result import CommandResult
from otto.utils import Status

from ._receive_model import ReceiveHost
from ._tc_render import ROOT_LINE
from ._timer_host import timer_line

imp = NetEmImpairer()
PORT = Selector(port=5201, proto="tcp")
D50 = ImpairmentParams(delay_ms=50.0)
IP_LINKS = "ip -o link show"
MARKED = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
UNMARKED = MARKED.replace("6f74:", "8001:")
FOREIGN = "qdisc htb 1: root refcnt 2 r2q 10 default 0 direct_packets_stat 0\n"
LEAF_4 = "qdisc netem 40: parent 1:4 limit 1000 delay 50ms\n"
HALF = ROOT_LINE + LEAF_4
"""A port's impairment without its filters, as a build that was killed leaves it."""
ELSEWHERE = ROOT_LINE.replace("bands 11", "bands 5")
NOT_OTTOS = {
    "another root": FOREIGN,
    "prio 1: with other bands": ELSEWHERE,
    "a netem root without the mark": UNMARKED,
    "a qdisc under otto's root": MARKED + "qdisc fq 8003: parent 6f74:1 limit 10000p\n",
    "a qdisc under the kernel's root": (
        "qdisc mq 0: root \nqdisc fq 8003: parent :1 limit 10000p\n"
    ),
}


def _leave(host: ReceiveHost, netdev: str, shape: str = "whole") -> None:
    """Put a tree of otto's on what *netdev* sends, as an ``impair`` nobody undid left it."""
    if netdev not in (*host.netdevs, *host.rx.ifbs):
        host.netdevs.append(netdev)
    guards = imp.guard_filter_commands(netdev=netdev, guard=Guard(source_ports=frozenset({22})))
    commands = {
        "whole": [imp.apply_command(netdev, params=D50)],
        "scoped": [
            imp.scoped_root_command(netdev=netdev),
            imp.scoped_band_command(netdev=netdev, band=4, params=D50),
            *imp.scoped_filter_commands(netdev=netdev, band=4, selector=PORT),
        ],
        "guarded": [
            imp.guarded_root_command(netdev=netdev, shape="whole"),
            *guards,
            imp.guarded_leaf_command(netdev=netdev, params=D50),
        ],
        "guard alone": [imp.guarded_root_command(netdev=netdev, shape="whole"), *guards],
    }[shape]
    host.tree(netdev)
    for command in commands:
        assert host._tc(command), command


def _timer(host: ReceiveHost, netdev: str, way: Way, selector: Selector | None = None) -> None:
    """Have *host* list a process with the tag of such a timer."""
    line = timer_line(4242 + len(host.timers.procs), "gone", netdev, selector)
    ours, tag = (timer_sentinel("gone", netdev, selector, w) for w in (Way.OUT, way))
    host.timers.seed(line.replace(ours, tag))


def _printing(
    host: ReceiveHost, command: str, change: Callable[[str], str], *, nth: int | None = None
) -> None:
    """Have *host* answer *command*, or its *nth* one, with what *change* makes of the answer."""
    real, asked = host._read, itertools.count(1)

    def read(cmd: str) -> CommandResult:
        result = real(cmd)
        if cmd != command or nth not in (None, next(asked)):
            return result
        return host._ok(cmd, change(result.output))

    host._read = read  # type: ignore[method-assign]


def _lost(host: ReceiveHost, command: str, error: Exception) -> None:
    """Have the connection of *host* end with *error* when *command* is sent."""

    def end() -> None:
        raise error

    host.timers.when(command, end)


@dataclass
class SilentHost:
    """A host otto must never contact: every command fails the test."""

    id: str
    ip: str
    netem_capable: bool = False
    impairer: str = "netem"
    has_bash: bool = True
    source_lab: str = ""
    contacted: list[str] = field(default_factory=list)

    def _refuse(self, cmd: str) -> None:
        self.contacted.append(cmd)
        raise AssertionError(f"otto sent {cmd!r} to {self.id!r}, which is not netem_capable")

    async def exec(self, cmd: str, *_: object, **__: object) -> object:
        self._refuse(cmd)

    async def run(self, cmd: str, *_: object, **__: object) -> object:
        self._refuse(cmd)

    async def close(self) -> None:
        return None


class SendsOnly(LinkImpairer):
    """What a project's own impairer is until it says otherwise."""

    host_families: ClassVar[frozenset[str]] = frozenset({"unix"})

    def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str:
        return f"shape {netdev} {params.describe()}"

    def read_command(self, netdev: str) -> str:
        return f"show {netdev}"

    def clear_command(self, netdev: str) -> str:
        return f"clear {netdev}"

    def parse_read(self, output: str) -> ImpairmentParams | None:
        return None


def _without_tc(host: ReceiveHost) -> None:
    """Have the shell of *host* find no ``tc``."""
    real = host._read

    def read(cmd: str) -> CommandResult:
        if not cmd.startswith("tc "):
            return real(cmd)
        said = "bash: line 1: tc: command not found"
        return CommandResult(status=Status.Failed, output=said, command=cmd, retcode=127)

    host._read = read  # type: ignore[method-assign]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the text of every warning and error that was logged."""
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def not_listed(states: list[LinkState]) -> list[LinkState]:
    """Return *states* without the lists of devices they came with, so that each host is asked."""
    return [
        replace(state, resolved=state.resolved and replace(state.resolved, links={}))
        for state in states
    ]
