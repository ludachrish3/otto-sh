"""Render NetEm builder output as ``tc … show`` text — the shape read-back parses.

Tests use this to stage a fake host's reads for any selector mapping without
hand-writing u32 hex. It renders the no-``parent``-token, plain-``flowid``
form the old-userland capture showed by default, and the modern ``*flowid``
form on request; the live captures in ``test_netem.py`` pin both.
"""

import re
from dataclasses import dataclass, field

from otto.link.netem import NetEmImpairer, netem_args
from otto.link.params import ImpairmentParams, Selector
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.result import CommandResult, Results, Status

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


def filter_show_text(add_commands: list[str], *, modern: bool = False) -> str:
    """``tc filter show`` text for the u32 ``tc filter add`` commands NetEm built.

    The default is the old userland's form (plain ``flowid``); *modern* gives
    iproute2 6.x's (``chain 0``, ``*flowid``, ``not_in_hw``). Both print two
    header lines the first time a pref appears, and a second filter under a
    pref reads back as a further ``fh`` entry of that pref's table.
    """
    chain = " chain 0" if modern else ""
    star = "*" if modern else ""
    tail = " not_in_hw" if modern else ""
    tables: dict[int, int] = {}
    entries: dict[int, int] = {}
    out: list[str] = []
    for cmd in add_commands:
        m = _ADD_RE.search(cmd)
        assert m is not None, cmd
        pref = int(m["pref"])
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
    return "".join(out)


def apply_tc(qdisc: str, filters: list[str], command: str) -> str:
    """Return the ``tc qdisc show`` text after *command*, keeping *filters* (add commands) in step.

    A small model of the kernel for ordering tests: a root ``replace`` of
    another kind or band count, or a root ``del``, drops every leaf and
    filter; a leaf ``replace`` sets that leaf; ``filter add``/``del`` edit the
    list in place. Mutates *filters*.
    """
    words = command.split()
    lines = [line for line in qdisc.splitlines() if line]
    root = next((line for line in lines if " root " in line), None)
    is_root = "root" in words and "parent" not in words
    if command.startswith("tc qdisc del") and is_root:
        assert root is not None, "deleting a root that is not there fails"
        filters.clear()
        return ""
    if command.startswith("tc qdisc del"):
        parent = words[words.index("parent") + 1]
        return "".join(f"{line}\n" for line in lines if f"parent {parent} " not in line)
    if command.startswith("tc qdisc replace") and is_root:
        handle = words[words.index("handle") + 1]
        kind = words[words.index("handle") + 2]
        if kind == "netem":
            args = " ".join(words[words.index("netem") + 1 :])
            new_root = f"qdisc netem {handle} root refcnt 2 limit 1000 {args}"
        else:
            bands = words[words.index("bands") + 1]
            priomap = " ".join(words[words.index("priomap") + 1 :])
            new_root = f"qdisc prio {handle} root refcnt 2 bands {bands} priomap {priomap}"
        if root is not None and root.split()[2] == handle:
            # The same handle is a change of the live root: never another
            # kind (the kernel refuses it) and never another band count.
            assert root == new_root, f"{command!r} would tune the live root {root!r}"
            return qdisc
        filters.clear()
        return new_root + "\n"
    assert root is not None, f"{command!r} needs a root"
    assert " prio " in root, f"{command!r} needs a prio root"
    if command.startswith("tc qdisc replace"):
        parent = words[words.index("parent") + 1]
        handle = words[words.index("handle") + 1]
        args = " ".join(words[words.index("netem") + 1 :])
        kept = [line for line in lines if f"parent {parent} " not in line]
        return "".join(
            f"{line}\n"
            for line in [*kept, f"qdisc netem {handle} parent {parent} limit 1000 {args}"]
        )
    if command.startswith("tc filter add"):
        filters.append(command)
        return qdisc
    if command.startswith("tc filter del"):
        pref = words[words.index("pref") + 1]
        filters[:] = [f for f in filters if f" pref {pref} " not in f]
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
    changing anything. ``watch`` lists guard commands: after every command
    the host asserts that no netem leaf sits under a prio root unless each
    of them is in place. ``qlen`` is the queue length the link read reports.
    """

    id: str = "test1"
    ip: str = "10.0.0.1"
    qdisc: str = ""
    filters: list[str] = field(default_factory=list)
    qlen: int = 1000
    ps_text: str = ""
    fail_on: str | None = None
    watch: list[str] = field(default_factory=list)
    impairer: str = "netem"
    current_user: str = "vagrant"
    has_bash: bool = True
    sudo_commands: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)

    def _ok(self, cmd: str, output: str = "") -> CommandResult:
        return CommandResult(status=Status.Success, output=output, command=cmd)

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.commands.append(cmd)
        if cmd.startswith("tc qdisc show"):
            return self._ok(cmd, self.qdisc)
        if cmd.startswith("tc filter show"):
            return self._ok(cmd, filter_show_text(self.filters))
        if cmd.startswith("ip -o link show"):
            dev = cmd.rsplit(maxsplit=1)[-1]
            qlen = f" qlen {self.qlen}" if self.qlen else ""
            return self._ok(cmd, f"3: {dev}: <UP> mtu 1500 qdisc prio state UP{qlen}\\    x\n")
        if cmd == IMPAIR_PS_COMMAND:
            return self._ok(cmd, self.ps_text)
        return self._ok(cmd)

    async def run(self, cmd: str, sudo: bool = False, **_: object) -> Results:
        self.commands.append(cmd)
        if sudo:
            self.sudo_commands.append(cmd)
        if self.fail_on is not None and self.fail_on in cmd:
            self.fail_on = None
            failed = CommandResult(status=Status.Failed, output="", command=cmd, msg="scripted")
            return Results.collect(items=[failed])
        if cmd.startswith("tc "):
            self.qdisc = apply_tc(self.qdisc, self.filters, cmd)
            assert not guarded_leaf_unguarded(self.qdisc, self.filters, self.watch), (
                f"an impaired leaf without its guards after {cmd!r}"
            )
        return Results.collect(items=[self._ok(cmd)])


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
    link_text: str = ""
    """What ``ip -o link show`` answers, the devices and what they are stacked on."""

    def dial_port(self, term: str | None = None) -> int | None:
        return self.port

    def session_dials(self) -> list[object]:
        return list(self.dials)

    async def exec(self, cmd: str, timeout: float | None = None, **kw: object) -> CommandResult:
        if cmd == "ip -o addr show":
            self.commands.append(cmd)
            return self._ok(cmd, self.addr_text)
        if cmd == "ip -o link show":
            self.commands.append(cmd)
            return self._ok(cmd, self.link_text)
        if cmd.startswith("ip route get "):
            self.commands.append(cmd)
            dev = self.routes.get(cmd.split()[3])
            if dev is None:
                return CommandResult(status=Status.Failed, output="", command=cmd, msg="no route")
            return self._ok(cmd, f"{cmd.split()[3]} dev {dev} src {self.ip} uid 0\n    cache\n")
        return await super().exec(cmd, timeout, **kw)
