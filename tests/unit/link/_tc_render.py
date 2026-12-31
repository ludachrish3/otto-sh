"""Render NetEm builder output as ``tc … show`` text — the shape read-back parses.

Tests use this to stage a fake host's reads for any selector mapping without
hand-writing u32 hex. It renders the no-``parent``-token, plain-``flowid``
form the old-userland capture showed by default, and the modern ``*flowid``
form on request; the live captures in ``test_netem.py`` pin both.
"""

import functools
import os
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from typing import Protocol

from otto.link.netem import NetEmImpairer, netem_args
from otto.link.params import ImpairmentParams, ScopedState, Selector
from otto.link.receive import ALL_QDISCS_COMMAND
from otto.result import CommandResult, Results, Status
from tests._fixtures.ip_link import LINK_LO, link_line, links_with

from ._timer_host import TimerTable, read_in

ROOT_LINE = "qdisc prio 1: root refcnt 2 bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"
GUARDED_ROOT_LINE = "qdisc prio 1: root refcnt 2 bands 3 priomap 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1\n"
GUARDED_ROOT_LINE_OLD = (
    "qdisc prio 1: root refcnt 3 bands 3 priomap  1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1\n"
)

_ADD_RE = re.compile(
    r"tc filter add dev \S+ parent 1: pref (?P<pref>\d+) protocol (?P<protocol>ip|arp) u32 "
    r"(?P<matches>.*) flowid 1:(?P<band>[0-9a-f]+)$"
)
_CLAUSE_RE = re.compile(r"match (?:u32 0 0|ip \S+ \d+ 0x[0-9a-f]+)")


def _u32_line(clause: str) -> str:
    """The read-back ``match VAL/MASK at OFF`` line of one ``match …`` clause."""
    if clause == "match u32 0 0":
        return "match 00000000/00000000 at 0"
    _match, _ip, field, value_text, mask_text = clause.split()
    value, mask = int(value_text), int(mask_text, 16)
    word, word_mask, offset = {
        "ihl": (value << 24, mask << 24, 0),
        "protocol": (value << 16, mask << 16, 8),
        "icmp_type": (value << 24, mask << 24, 20),
        "sport": (value << 16, mask << 16, 20),
        "dport": (value, mask, 20),
    }[field]
    return f"match {word:08x}/{word_mask:08x} at {offset}"


@dataclass(frozen=True)
class ScopedTree:
    """The two read-back outputs for one netdev."""

    qdisc: str
    filters: str


def render_scoped_tree(mapping: dict[Selector, tuple[int, ImpairmentParams]]) -> ScopedTree:
    """``tc qdisc show`` + ``tc filter show`` text for *mapping* (selector -> band, params)."""
    imp = NetEmImpairer()
    leaves = sorted(mapping.values(), key=lambda band_params: band_params[0])
    qdisc = ROOT_LINE + "".join(
        f"qdisc netem {band:x}0: parent 1:{band:x} limit 1000 {netem_args(params)}\n"
        for band, params in leaves
    )
    cmds = [
        cmd
        for selector, (band, _params) in mapping.items()
        for cmd in imp.scoped_filter_commands(netdev="eth1.100", band=band, selector=selector)
    ]
    return ScopedTree(qdisc, filter_show_text(cmds))


class _Tree(Protocol):
    qdisc: str
    filters: list[str]


def tree_state(tree: _Tree) -> ScopedState:
    """What otto reads of a model tree, or of the one that a model host has at its root."""
    return NetEmImpairer().parse_scoped(
        qdisc_output=tree.qdisc, filter_output=filter_show_text(tree.filters)
    )


def filter_show_text(add_commands: list[str], *, modern: bool = False) -> str:
    """``tc filter show`` text for the u32 ``tc filter add`` commands NetEm built.

    The default is the old userland's form (plain ``flowid``); *modern* gives
    iproute2 6.x's (``chain 0``, ``*flowid``, ``not_in_hw``). Both print two
    header lines the first time a pref appears, and a second filter under a
    pref reads back as a further ``fh`` entry of that pref's table. The kernel lists
    them by pref, whenever they were added.
    """
    chain = " chain 0" if modern else ""
    star = "*" if modern else ""
    tail = " not_in_hw" if modern else ""
    tables: dict[int, int] = {}
    entries: dict[int, int] = {}
    shown: dict[int, str] = {}
    for cmd in add_commands:
        m = _ADD_RE.search(cmd)
        assert m is not None, cmd
        pref = int(m["pref"])
        out: list[str] = []
        head = f"filter protocol {m['protocol']} pref {pref} u32{chain}"
        if pref not in tables:
            tables[pref] = 0x800 + len(tables)
            entries[pref] = 0
            out.append(f"{head} \n{head} fh {tables[pref]:x}: ht divisor 1 \n")
        table, entry = tables[pref], 0x800 + entries[pref]
        entries[pref] += 1
        out.append(
            f"{head} fh {table:x}::{entry:x} order {entry} key ht {table:x} bkt 0 "
            f"{star}flowid 1:{m['band']}{tail} \n"
        )
        out.extend(f"  {_u32_line(clause)}\n" for clause in _CLAUSE_RE.findall(m["matches"]))
        shown[pref] = shown.get(pref, "") + "".join(out)
    return "".join(shown[pref] for pref in sorted(shown))


def with_device(qdisc: str, device: str) -> str:
    """*device*'s own ``tc qdisc show`` lines as a bare ``tc qdisc show`` prints them."""
    return re.sub(r"(?m)^(qdisc \S+ \S+) ", lambda head: f"{head[1]} dev {device} ", qdisc)


@functools.cache
def device_of(command: str) -> str:
    """The interface *command* names after ``dev``, as the shell reads it; ``""`` without one."""
    words = shlex.split(command)
    return words[words.index("dev") + 1] if "dev" in words else ""


_KEPT_BY_THE_KERNEL = ("reorder", "corrupt", "rate")
"""What a netem keeps when a ``replace`` with its handle leaves it out. The rest is reset."""

_NETEM_ORDER = ("delay", "loss", "duplicate", "reorder", "corrupt", "rate")
_UNIT_US = {"us": 1, "ms": 1000, "s": 1_000_000}


def _printed_time(text: str) -> str:
    """How iproute2 6.1 prints the time it was given as *text*: three digits, or whole us.

    netem keeps it in steps of 64 ns, rounded down.
    """
    number = re.fullmatch(r"([0-9.e+-]+?)(us|ms|s)", text)
    assert number is not None, text
    us = int(float(number[1]) * _UNIT_US[number[2]])  # iproute2 6.1 takes whole ones only
    us = us * 1000 // 64 * 64 // 1000
    if us >= 1_000_000:
        return f"{us / 1_000_000:.3g}s"
    return f"{us / 1000:.3g}ms" if us >= 1000 else f"{us}us"


def _netem_words(args: str) -> dict[str, str]:
    """Return the parameters in *args*, as a command or a listing has them, by their names."""
    found: dict[str, str] = {}
    words, i = args.split(), 0
    while i < len(words):
        word, i = words[i], i + 1
        if word not in _NETEM_ORDER:
            continue
        values = [words[i]]
        if word == "delay" and re.match(r"[0-9.]+", "".join(words[i + 1 : i + 2])):
            values.append(words[i + 1])
        i += len(values)
        found[word] = " ".join(values)
    return found


def netem_shown(args: str, live: str = "") -> str:
    """What ``tc qdisc show`` prints of a netem after a ``replace`` with *args*.

    *live* is the line of the netem that has the same handle, if there is one.
    Measured on Linux 6.8 with iproute2 6.1.0: the kernel changes that one in place.
    """
    asked, had = _netem_words(args), _netem_words(live)
    now = {**{word: had[word] for word in _KEPT_BY_THE_KERNEL if word in had}, **asked}
    if "delay" in asked:
        now["delay"] = " ".join(map(_printed_time, asked["delay"].split()))
    now = {word: value for word, value in now.items() if value not in ("0", "0%", "0us", "0bit")}
    shown = [f"{word} {now[word]}" for word in _NETEM_ORDER if word in now]
    return " ".join(["limit 1000", *shown])


class TcRejectedError(Exception):
    """The kernel refuses the command, as it refuses to delete what is not there."""


def apply_tc(qdisc: str, filters: list[str], command: str) -> str:
    """Return the ``tc qdisc show`` text after *command*, keeping *filters* (add commands) in step.

    A small model of the kernel for ordering tests: a root ``replace`` of
    another kind or band count, or a root ``del``, drops every leaf and
    filter; a leaf ``replace`` sets that leaf; ``filter add``/``del`` edit the
    list in place. Mutates *filters*.

    Raises:
        TcRejectedError: the command deletes something that is not there, or
            needs a prio root that is not there. The tree is unchanged.
    """
    words = command.split()
    lines = [line for line in qdisc.splitlines() if line]
    root = next((line for line in lines if " root " in line), None)
    is_root = "root" in words and "parent" not in words
    if command.startswith("tc qdisc del") and is_root:
        if root is None:
            raise TcRejectedError("Error: Cannot delete qdisc with handle of zero.")
        filters.clear()
        return ""
    if command.startswith("tc qdisc del"):
        parent = words[words.index("parent") + 1]
        kept = [line for line in lines if f"parent {parent} " not in line]
        if len(kept) == len(lines):
            raise TcRejectedError("RTNETLINK answers: No such file or directory")
        return "".join(f"{line}\n" for line in kept)
    if command.startswith("tc qdisc replace") and is_root:
        handle = words[words.index("handle") + 1]
        kind = words[words.index("handle") + 2]
        if kind == "netem":
            args = " ".join(words[words.index("netem") + 1 :])
            live = root if root is not None and root.split()[1:3] == ["netem", handle] else ""
            new_root = f"qdisc netem {handle} root refcnt 2 {netem_shown(args, live)}"
        else:
            bands = words[words.index("bands") + 1]
            priomap = " ".join(words[words.index("priomap") + 1 :])
            new_root = f"qdisc prio {handle} root refcnt 2 bands {bands} priomap {priomap}"
        if root is not None and root.split()[2] == handle:
            # The same handle is a change of the live root. A netem root takes
            # new parameters; a prio root keeps its leaves. Never another kind
            # (the kernel refuses it) and never another band count.
            assert root == new_root or root.split()[1] == kind == "netem", (
                f"{command!r} would tune the live root {root!r}"
            )
            return qdisc if root == new_root else new_root + "\n"
        filters.clear()
        return new_root + "\n"
    if root is None or " prio " not in root:
        raise TcRejectedError("Error: Parent Qdisc doesn't exists.")
    if command.startswith("tc qdisc replace"):
        parent = words[words.index("parent") + 1]
        handle = words[words.index("handle") + 1]
        args = " ".join(words[words.index("netem") + 1 :])
        kept = [line for line in lines if f"parent {parent} " not in line]
        place = f"qdisc netem {handle} parent {parent} "
        live = next((line for line in lines if line.startswith(place)), "")
        return "".join(f"{line}\n" for line in [*kept, place + netem_shown(args, live)])
    if command.startswith("tc filter add"):
        filters.append(command)
        return qdisc
    if command.startswith("tc filter del"):
        pref = words[words.index("pref") + 1]
        left = [f for f in filters if f" pref {pref} " not in f]
        if len(left) == len(filters):
            raise TcRejectedError("Error: Filter with specified priority/protocol not found.")
        filters[:] = left
        return qdisc
    raise AssertionError(f"unmodelled command {command!r}")


def guarded_leaf_unguarded(qdisc: str, filters: list[str], guard_commands: list[str]) -> bool:
    """Whether *qdisc* holds a netem leaf under a prio root while a guard entry is missing."""
    has_leaf = any(" parent 1:" in line for line in qdisc.splitlines() if "netem" in line)
    return has_leaf and any(command not in filters for command in guard_commands)


@dataclass
class KernelHost:
    """A fake host whose tc reads answer from :func:`apply_tc`'s model of the kernel.

    Every sudo command is applied in order and recorded in ``sudo_commands``.
    ``fail_on`` makes the first sudo command containing it fail without
    changing anything, and ``broken`` every one. ``timers`` are the host's
    expire timers: what their clears run changes the same tree. ``watch`` lists
    guard commands: after every command the host asserts that no netem leaf
    sits under a prio root unless each of them is in place. ``qlen`` is the
    queue length the link read reports. ``netdev`` is the interface the tree is
    on in a bare ``tc qdisc show``, which shows nothing while it is empty.
    """

    id: str = "test1"
    ip: str = "10.0.0.1"
    qdisc: str = ""
    filters: list[str] = field(default_factory=list)
    qlen: int = 1000
    timers: TimerTable = field(default_factory=TimerTable)
    fail_on: str | None = None
    broken: str | None = None
    watch: list[str] = field(default_factory=list)
    impairer: str = "netem"
    current_user: str = "vagrant"
    has_bash: bool = True
    sudo_commands: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    netdev: str = ""
    shown: dict[int, str] = field(default_factory=dict)
    """What the ``q`` of each timer's shell holds, by the timer's group."""

    def __post_init__(self) -> None:
        self.timers.clear = self._step
        self.timers.leafless = lambda _test: "parent 1:" not in self.qdisc

    def _step(self, step: str) -> bool:
        """Run one step of an expire timer's clear script; true when the script goes on."""
        read = read_in(step)
        if read is not None:
            result = self._read(read)
            # ast-grep-ignore: no-stripped-command-value -- the shell's own $(...) drops the newline
            self.shown[self.timers.clearing] = result.output.rstrip("\n")
            return result.is_ok
        if step.startswith(("tc ", "ip link")):
            return self._tc(step)
        # What is left only looks at `q`, so a real shell judges it.
        env = {**os.environ, "q": self.shown.get(self.timers.clearing, "")}
        return subprocess.run(["sh", "-c", step], env=env, check=False).returncode == 0

    def _tc(self, cmd: str) -> bool:
        """Apply one ``tc`` command to the tree; false when the kernel rejects it."""
        try:
            self.qdisc = apply_tc(self.qdisc, self.filters, cmd)
        except TcRejectedError:
            return False
        return True

    def _ok(self, cmd: str, output: str = "") -> CommandResult:
        return CommandResult(status=Status.Success, output=output, command=cmd)

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.commands.append(cmd)
        return await self.timers.play(cmd, lambda: self._read(cmd))

    def _read(self, cmd: str) -> CommandResult:
        if cmd == ALL_QDISCS_COMMAND:
            return self._ok(cmd, with_device(self.qdisc, self.netdev) if self.netdev else "")
        if cmd.startswith("tc qdisc show"):
            return self._ok(cmd, self.qdisc)
        if cmd.startswith("tc filter show"):
            return self._ok(cmd, filter_show_text(self.filters))
        if cmd.startswith("ip -o link show"):
            dev = cmd.rsplit(maxsplit=1)[-1]
            return self._ok(cmd, link_line(3, dev, qdisc="prio", qlen=self.qlen))
        found = self.timers.answer(cmd)
        return self._ok(cmd) if found is None else found

    async def run(self, cmd: str, sudo: bool = False, **_: object) -> Results:
        self.commands.append(cmd)
        if sudo:
            self.sudo_commands.append(cmd)
        return Results.collect(items=[await self.timers.play(cmd, lambda: self._change(cmd))])

    def _change(self, cmd: str) -> CommandResult:
        if self.fail_on is not None and self.fail_on in cmd:
            self.fail_on = None
            return CommandResult(
                status=Status.Failed, output="", command=cmd, msg="scripted", retcode=1
            )
        if self.broken is not None and self.broken in cmd:
            return CommandResult(
                status=Status.Failed, output="", command=cmd, msg="broken", retcode=1
            )
        if cmd.startswith("tc "):
            if not self._tc(cmd):
                return CommandResult(status=Status.Failed, output="", command=cmd, retcode=2)
            assert not guarded_leaf_unguarded(self.qdisc, self.filters, self.watch), (
                f"an impaired leaf without its guards after {cmd!r}"
            )
        found = self.timers.answer(cmd)
        return self._ok(cmd) if found is None else found


@dataclass
class LabKernelHost(KernelHost):
    """A :class:`KernelHost` that also answers the reads otto makes to judge its own traffic.

    ``addr_text`` answers ``ip -o addr show``; ``routes`` maps a destination
    of ``ip route get`` to the device it leaves by (an unknown destination
    fails the lookup); ``dials`` is what :meth:`session_dials` returns, as
    ``RemoteHost`` would; ``port`` is the login port :meth:`dial_port`
    gives. Like a lab host on the ``ssh`` term, but reporting no session
    ends, so the lab's ``ip`` is the management address.
    """

    addr_text: str = ""
    routes: dict[str, str] = field(default_factory=dict)
    dials: list[object] = field(default_factory=list)
    port: int = 22
    hop: str | None = None
    netem_capable: bool = True
    link_text: str = LINK_LO
    """What ``ip -o link show`` answers, the devices and what they are stacked on."""

    def dial_port(self, term: str | None = None) -> int | None:
        return self.port

    def session_dials(self) -> list[object]:
        return list(self.dials)

    def _links(self, links: str) -> str:
        """Return *links* with every other device that has an address or a route."""
        if not links:
            return links
        return links_with(links, addresses=self.addr_text, routed=self.routes.values())

    async def exec(self, cmd: str, timeout: float | None = None, **kw: object) -> CommandResult:
        if cmd == "ip -o addr show":
            self.commands.append(cmd)
            return self._ok(cmd, self.addr_text)
        if cmd == "ip -o link show":
            self.commands.append(cmd)
            return await self.timers.play(cmd, lambda: self._ok(cmd, self._links(self.link_text)))
        if cmd.startswith("ip route get "):
            self.commands.append(cmd)
            dev = self.routes.get(cmd.split()[3])
            if dev is None:
                return CommandResult(status=Status.Failed, output="", command=cmd, msg="no route")
            return self._ok(cmd, f"{cmd.split()[3]} dev {dev} src {self.ip} uid 0\n    cache\n")
        return await super().exec(cmd, timeout, **kw)
