"""A model of one host's receiving sides: otto's ``ifb`` devices, the hooks, and the redirects.

:class:`ReceiveModel` is the part a fake host holds beside its trees. It
applies the ``ip link`` and ingress commands and answers what the kernel prints
about them, in the shape the captures under ``data/receive`` have.
:class:`ReceiveHost` is a kernel-model host whose netdevs have both a sending
and a receiving side, and whose expire timers run their clears on both.
"""

import re
import shlex
from dataclasses import dataclass, field

from otto.link.receive import (
    ALL_QDISCS_COMMAND,
    IFB_ADDRESS,
    device_commands,
    device_removal_command,
    redirect_commands,
)
from otto.link.sandbox import SWEEP_LIST_COMMAND
from otto.result import CommandResult, Status
from tests._fixtures.ip_link import LINK_LO, link_line

from ._tc_render import (
    LabKernelHost,
    TcRejectedError,
    apply_tc,
    device_of,
    filter_show_text,
    with_device,
)

HOOK_LINE = "qdisc ingress ffff: parent ffff:fff1 ---------------- \n"
_PRESENCE_RE = re.compile(r"if \[ -e (?P<entry>.*?) \] ")
"""How otto's question whether an interface is there begins."""
_ADDRESS_RE = re.compile(r"cat /sys/class/net/(?P<dev>\S+)/address")


def trial_commands(device: str) -> list[str]:
    """Every privileged command of a trial on *device*, in order."""
    return [
        *device_commands(device),
        f"tc qdisc replace dev {device} root handle 6f74: netem delay 1ms",
        *redirect_commands(device, device),
        device_removal_command(device),
    ]


def redirect_text(device: str) -> str:
    """``tc filter show`` of a hook that holds otto's redirect to *device*, on iproute2 6.1."""
    head = "filter protocol all pref 1 u32 chain 0"
    return (
        f"{head} \n{head} fh 800: ht divisor 1 \n"
        f"{head} fh 800::800 order 2048 key ht 800 bkt 0 terminal flowid not_in_hw \n"
        "  match 00000000/00000000 at 0\n"
        f"\taction order 1: mirred (Egress Redirect to device {device}) stolen\n"
        "\tindex 1 ref 1 bind 1\n\n"
    )


SECOND_FILTER = (
    "filter protocol ip pref 7 u32 chain 0 \n"
    "filter protocol ip pref 7 u32 chain 0 fh 801: ht divisor 1 \n"
    "filter protocol ip pref 7 u32 chain 0 fh 801::800 order 2048 key ht 801 bkt 0 "
    "*flowid ffff:1 not_in_hw \n"
    "  match 00000050/0000ffff at 20\n"
)
"""A filter somebody else added to a hook, as ``tc filter show`` prints it."""


LEGACY_FW = "filter protocol ip pref 9 fw chain 0 \n"
"""All that ``tc filter show`` prints of an ``fw`` classifier made without a handle and options."""

LEGACY_ROUTE = "filter protocol ip pref 7 route chain 0 \n"
"""All that it prints of a ``route`` classifier made without options."""

ROUTE = f"{LEGACY_ROUTE}filter protocol ip pref 7 route chain 0 flowid 1:2 to 0 from 0 \n"
"""One made with ``route from 0 to 0 classid 1:2``, whose entry has a handle that is not printed."""

BPF = (
    "filter protocol all pref 1 bpf chain 0 \n"
    "filter protocol all pref 1 bpf chain 0 handle 0x1 pref 7 u32 u32.o:[tc] direct-action id 5\n"
)
"""A program whose file is called like another classifier."""


def bpf_redirect_text(device: str) -> str:
    """``tc filter show`` of a hook on which a program's action sends packets to *device*."""
    head = "filter protocol all pref 1 bpf chain 0"
    return (
        f"{head} \n{head} handle 0x1 u32.o:[tc] id 5 \n"
        f"\taction order 1: mirred (Egress Redirect to device {device}) stolen\n"
        "\tindex 1 ref 1 bind 1\n\n"
    )


def cuts(text: str) -> list[str]:
    """Everything a host can have printed of *text* when its answer was cut off, but nothing."""
    return [text[:at] for at in range(1, len(text))]


@dataclass
class Ifb:
    """One ``ifb`` device."""

    address: str = IFB_ADDRESS
    up: bool = False
    qlen: int = 32
    index: int = 0
    """The number the kernel gave it, which no later device gets again."""


@dataclass
class ReceiveModel:
    """The ``ifb`` devices and the ingress hooks of one host."""

    ifbs: dict[str, Ifb] = field(default_factory=dict)
    hooks: dict[str, list[str]] = field(default_factory=dict)
    """netdev -> the devices its hook redirects to; an empty list is a hook with no filter."""

    foreign: dict[str, str] = field(default_factory=dict)
    """netdev -> what ``tc filter show`` prints of filters somebody else put on its hook."""

    others: list[str] = field(default_factory=list)
    """The host's other interfaces, whose names are taken too."""

    last_index: int = 49

    def add(self, device: str, *, up: bool = True) -> None:
        """Put a device of otto's there. Its name says for which interface."""
        self._make(device, Ifb(up=up))

    def _make(self, device: str, ifb: Ifb) -> None:
        self.last_index += 1
        ifb.index = self.last_index
        self.ifbs[device] = ifb

    def install(self, device: str, netdev: str) -> None:
        """Put a device of otto's there with the redirect to it."""
        self.add(device)
        self.hooks[netdev] = [device]

    @property
    def clean(self) -> bool:
        """Whether nothing is there."""
        return not self.ifbs and not self.hooks and not self.foreign

    @staticmethod
    def handles(command: str) -> bool:
        """Whether *command* changes something this models."""
        words = command.split()
        return (
            command.startswith("ip link ") and ("ottoifb" in command or "ottotry" in command)
        ) or (
            command.startswith(("tc qdisc", "tc filter"))
            and words[2] in ("add", "del")
            and ("ffff:" in words or "ingress" in words)
        )

    def change(self, command: str) -> None:
        """Apply *command*, as the kernel does.

        Raises:
            TcRejectedError: the kernel refuses it. Nothing changed.
        """
        words = shlex.split(command)
        name = words[words.index("dev") + 1] if words[2] != "add" or words[0] == "tc" else words[3]
        if words[0] == "ip":
            self._change_device(words, name)
        elif words[:3] == ["tc", "qdisc", "add"]:
            if name in self.hooks:
                raise TcRejectedError("Error: Exclusivity flag on, cannot modify.")
            self.hooks[name] = []
        elif name not in self.hooks:
            raise TcRejectedError("Error: Cannot find specified qdisc on specified device.")
        elif words[1] == "qdisc":
            del self.hooks[name]
            self.foreign.pop(name, None)
        elif words[-1] not in (*self.ifbs, *self.others):
            raise TcRejectedError("Error: Failed to find device for the redirect.")
        else:
            self.hooks[name].append(words[-1])

    def _change_device(self, words: list[str], name: str) -> None:
        if words[2] == "add":
            if name in (*self.ifbs, *self.others):
                raise TcRejectedError("RTNETLINK answers: File exists")
            self._make(name, Ifb(words[words.index("address") + 1]))
            return
        if name not in self.ifbs:
            raise TcRejectedError(f'Cannot find device "{name}"')
        if words[2] == "del":
            del self.ifbs[name]
            self.hooks.pop(name, None)
            for netdev, devices in self.hooks.items():
                self.hooks[netdev] = ["*" if device == name else device for device in devices]
        else:
            self.ifbs[name].up = words[-1] == "up"

    def filters(self, netdev: str) -> str:
        """What ``tc filter show dev <netdev> parent ffff:`` prints."""
        redirects = "".join(map(redirect_text, self.hooks.get(netdev, [])))
        return redirects + self.foreign.get(netdev, "")

    def hook_line(self, netdev: str) -> str:
        """The hook's line of ``tc qdisc show dev <netdev>``."""
        return HOOK_LINE if netdev in self.hooks else ""

    def all_hook_lines(self) -> str:
        """The hooks' lines of a bare ``tc qdisc show``."""
        return "".join(
            HOOK_LINE.replace("ffff: parent", f"ffff: dev {netdev} parent") for netdev in self.hooks
        )

    def link_lines(self) -> str:
        """The devices' lines of ``ip -o link show``."""
        return "".join(
            link_line(
                ifb.index,
                name,
                flags="BROADCAST,NOARP,UP,LOWER_UP" if ifb.up else "BROADCAST,NOARP",
                qdisc="fq_codel" if ifb.up else "noop",
                state="UNKNOWN" if ifb.up else "DOWN",
                qlen=ifb.qlen,
                address=ifb.address,
            )
            for name, ifb in self.ifbs.items()
        )


@dataclass
class Tree:
    """The tree on one device."""

    qdisc: str = ""
    filters: list[str] = field(default_factory=list)


@dataclass
class ReceiveHost(LabKernelHost):
    """A :class:`LabKernelHost` whose netdevs also have a receiving side.

    ``qdisc`` and ``filters`` stay the tree on what the first of its netdevs
    sends; ``trees`` are the ones on every other device. ``failing`` holds
    texts: every read, and every command of a timer's clear, that contains one
    of them fails. ``refused`` maps a whole read to the exit status it fails
    with, and ``refusal`` is what such a read prints. ``fail_nth`` makes the
    host reject that privileged command, counted from 1.
    """

    netdevs: list[str] = field(default_factory=lambda: ["eth1.100"])
    rx: ReceiveModel = field(default_factory=ReceiveModel)
    trees: dict[str, Tree] = field(default_factory=dict)
    failing: list[str] = field(default_factory=list)
    refused: dict[str, int] = field(default_factory=dict)
    refusal: str = ""
    fail_nth: int | None = None
    changes: int = 0
    namespaces: str = "@now 9000\n"
    """The answer to the listing of the sandboxes of link checks."""

    altnames: dict[str, str] = field(default_factory=dict)
    """Another name of a netdev -> that netdev. ``ip`` takes either, and ``tc`` a short one."""

    hook_kind: dict[str, str] = field(default_factory=dict)
    """netdev -> the kind of the hook on it, where that is not ``ingress``."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.timers.leafless = self._leafless
        self.rx.others = self.netdevs

    def tree(self, device: str) -> Tree:
        """The tree on *device*, which is not the first netdev."""
        assert device not in self.netdevs[:1], "its tree is `qdisc` and `filters`"
        return self.trees.setdefault(device, Tree())

    async def exec(self, cmd: str, timeout: float | None = None, **kw: object) -> CommandResult:
        if cmd == "ip -o link show":
            self.commands.append(cmd)
            return await self.timers.play(cmd, lambda: self._read(cmd))
        return await super().exec(cmd, timeout, **kw)

    def _by_device(self, cmd: str) -> str:
        """Return *cmd* with the device that ``tc`` or ``ip`` takes its name for.

        Measured with iproute2 6.1.0: ``tc`` cuts a name after 15 characters, and it
        takes ``if<N>``, whatever follows, for the interface with that number when none has
        the name.
        """
        name = device_of(cmd)
        asked = name[:15] if cmd.startswith("tc ") else name
        device = self.altnames.get(asked, asked)
        if cmd.startswith("tc ") and not self._has(device):
            numbers = {number: dev for dev, number in self.numbers().items()}
            numbers |= {ifb.index: dev for dev, ifb in self.rx.ifbs.items()}
            number = re.match(r"if(\d+)", device)
            if number is not None:
                device = numbers.get(int(number[1]), device)
        return re.sub(rf"(?<=dev )'?{re.escape(name)}'?(?=\s|$)", device, cmd) if name else cmd

    def numbers(self) -> dict[str, int]:
        """Return the index that the kernel gave each netdev."""
        return {dev: number for number, dev in enumerate(self.netdevs, start=2)}

    def _link_line(self, number: int, dev: str) -> str:
        return link_line(number, dev)

    def _links(self, links: str) -> str:
        """Return *links* with each other name of a device at the end of its line."""
        return self._with_altnames(super()._links(links))

    def _with_altnames(self, listing: str) -> str:
        lines = listing.splitlines(keepends=True)
        for name, device in self.altnames.items():
            lines = [
                f"{line.rstrip()}\\    altname {name}\n" if f" {device}: " in line else line
                for line in lines
            ]
        return "".join(lines)

    def _read(self, cmd: str) -> CommandResult:
        cmd = self._by_device(cmd)
        if cmd in self.refused:
            return CommandResult(
                status=Status.Failed, output=self.refusal, command=cmd, retcode=self.refused[cmd]
            )
        if any(text in cmd for text in self.failing):
            hidden = cmd.endswith("2>/dev/null || true")  # by the shell, for whoever asked so
            return CommandResult(
                status=Status.Success if hidden else Status.Failed,
                output="",
                command=cmd,
                msg="scripted",
                retcode=int(not hidden),
            )
        if cmd == "ip -o link show":
            lines = "".join(self._link_line(n, dev) for dev, n in self.numbers().items())
            return self._ok(cmd, self._links(LINK_LO + lines + self.rx.link_lines()))
        looked_for = _PRESENCE_RE.match(cmd)
        if looked_for is not None:
            name = shlex.split(looked_for["entry"])[0].rpartition("/")[2]
            there = name == "lo" or self._has(name)
            return self._ok(cmd, "there\n" if there else "gone\n")
        address = _ADDRESS_RE.fullmatch(cmd)
        if address is not None:
            ifb = self.rx.ifbs.get(address["dev"])
            status = Status.Failed if ifb is None else Status.Success
            said = "" if ifb is None else f"{ifb.address}\n"
            return CommandResult(status=status, output=said, command=cmd, retcode=int(ifb is None))
        whole_host = {
            SWEEP_LIST_COMMAND: self.namespaces,
            ALL_QDISCS_COMMAND: "".join(
                with_device(self._qdiscs(dev), dev) for dev in ("lo", *self.netdevs, *self.rx.ifbs)
            ),
        }
        if cmd in whole_host:
            return self._ok(cmd, whole_host[cmd])
        words, dev = shlex.split(cmd), device_of(cmd)
        if words[0] == "tc" and not self._has(dev):
            return CommandResult(
                status=Status.Failed, output="Cannot find device", command=cmd, retcode=1
            )
        on_hook = "ffff:" in words
        if cmd.startswith("tc filter show") and (on_hook or self._has_own_tree(dev)):
            text = self.rx.filters(dev) if on_hook else filter_show_text(self.tree(dev).filters)
            return self._ok(cmd, text)
        if cmd.startswith("tc qdisc show"):
            return self._ok(cmd, self._qdiscs(dev))
        result = super()._read(cmd)
        listed = result.is_ok and cmd.startswith("ip -o link show dev")
        return self._ok(cmd, self._with_altnames(result.output)) if listed else result

    def _has(self, dev: str) -> bool:
        return dev in self.netdevs or dev in self.rx.ifbs

    def _has_own_tree(self, dev: str) -> bool:
        return dev not in self.netdevs[:1]

    def _qdiscs(self, dev: str) -> str:
        """What ``tc qdisc show dev <dev>`` prints."""
        hook = self.rx.hook_line(dev).replace("ingress", self.hook_kind.get(dev, "ingress"))
        return self._root(dev) + hook

    def _root(self, dev: str) -> str:
        """The tree on *dev* as ``tc qdisc show`` prints it, or the kernel's own root."""
        ifb = self.rx.ifbs.get(dev)
        tree = self.tree(dev).qdisc if self._has_own_tree(dev) else self.qdisc
        if ifb is None:
            return tree or "qdisc noqueue 0: root refcnt 2 \n"
        return tree or (
            "qdisc fq_codel 0: root refcnt 2 \n" if ifb.up else "qdisc noop 0: root refcnt 2 \n"
        )

    def _leafless(self, test: str) -> bool:
        """Answer the *test* before a root delete for the device it names."""
        test = self._by_device(test)
        return "parent 1:" not in self._qdiscs(device_of(test))

    def _tc(self, cmd: str) -> bool:
        """Apply one ``tc`` or ``ip link`` command; false when the kernel rejects it."""
        cmd = self._by_device(cmd)
        dev = device_of(cmd)
        if cmd.startswith("tc ") and not self._has(dev):
            return False
        try:
            if self.rx.handles(cmd):
                self.rx.change(cmd)
                there = (*self.rx.ifbs, *self.netdevs)
                self.trees = {dev: tree for dev, tree in self.trees.items() if dev in there}
                return True
            if not self._has_own_tree(dev):
                return super()._tc(cmd)
            tree = self.tree(dev)
            tree.qdisc = apply_tc(tree.qdisc, tree.filters, cmd)
        except TcRejectedError:
            return False
        return True

    def _change(self, cmd: str) -> CommandResult:
        self.changes += 1
        if self.changes == self.fail_nth:
            return CommandResult(
                status=Status.Failed, output="", command=cmd, msg="scripted", retcode=1
            )
        result = super()._change(cmd)
        if result.is_ok and cmd.startswith("ip link") and not self._tc(cmd):
            return CommandResult(status=Status.Failed, output="rejected", command=cmd, retcode=2)
        return result

    def _step(self, step: str) -> bool:
        return not any(text in step for text in self.failing) and super()._step(step)
