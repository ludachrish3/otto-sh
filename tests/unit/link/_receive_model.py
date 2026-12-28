"""A model of one host's receiving sides: otto's ``ifb`` devices, the hooks, and the redirects.

:class:`ReceiveModel` is the part a fake host holds beside its trees. It
applies the ``ip link`` and ingress commands and answers what the kernel prints
about them, in the shape the captures under ``data/receive`` have.
:class:`ReceiveHost` is a kernel-model host whose netdevs have both a sending
and a receiving side, and whose expire timers run their clears on both.
"""

import os
import re
import shlex
import subprocess
from dataclasses import dataclass, field

from otto.link.receive import (
    IFB_ADDRESS,
    device_commands,
    device_removal_command,
    redirect_commands,
)
from otto.link.sandbox import SWEEP_LIST_COMMAND
from otto.result import CommandResult, Status
from tests._fixtures.ip_link import LINK_LO, link_line

from ._tc_render import LabKernelHost, TcRejectedError, apply_tc, filter_show_text

HOOK_LINE = "qdisc ingress ffff: parent ffff:fff1 ---------------- \n"
_ADDRESS_RE = re.compile(r"cat /sys/class/net/(?P<dev>\S+)/address")
_READ_STEP_RE = re.compile(r"q=\$\((?P<command>.+)\)")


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
    """The tree on one ``ifb`` device."""

    qdisc: str = ""
    filters: list[str] = field(default_factory=list)


@dataclass
class ReceiveHost(LabKernelHost):
    """A :class:`LabKernelHost` whose netdevs also have a receiving side.

    ``qdisc`` and ``filters`` stay the tree on what its netdevs send; ``trees``
    are the ones on otto's devices. ``failing`` holds texts: every read, and
    every command of a timer's clear, that contains one of them fails.
    ``fail_nth`` makes the host reject that privileged command, counted from 1.
    """

    netdevs: list[str] = field(default_factory=lambda: ["eth1.100"])
    rx: ReceiveModel = field(default_factory=ReceiveModel)
    trees: dict[str, Tree] = field(default_factory=dict)
    failing: list[str] = field(default_factory=list)
    fail_nth: int | None = None
    changes: int = 0
    namespaces: str = "@now 9000\n"
    """The answer to the listing of the sandboxes of link checks."""

    hook_kind: dict[str, str] = field(default_factory=dict)
    """netdev -> the kind of the hook on it, where that is not ``ingress``."""

    shown: dict[int, str] = field(default_factory=dict)
    """What the ``q`` of each timer's shell holds, by the timer's group."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.timers.clear = self._step
        self.rx.others = self.netdevs

    def tree(self, device: str) -> Tree:
        """The tree on the ``ifb`` device *device*."""
        return self.trees.setdefault(device, Tree())

    async def exec(self, cmd: str, timeout: float | None = None, **kw: object) -> CommandResult:
        if cmd == "ip -o link show":
            self.commands.append(cmd)
            return await self.timers.play(cmd, lambda: self._read(cmd))
        return await super().exec(cmd, timeout, **kw)

    def _read(self, cmd: str) -> CommandResult:
        if any(text in cmd for text in self.failing):
            return CommandResult(
                status=Status.Failed, output="", command=cmd, msg="scripted", retcode=1
            )
        if cmd == "ip -o link show":
            lines = "".join(link_line(n, dev) for n, dev in enumerate(self.netdevs, start=2))
            return self._ok(cmd, LINK_LO + lines + self.rx.link_lines())
        address = _ADDRESS_RE.fullmatch(cmd)
        if address is not None:
            ifb = self.rx.ifbs.get(address["dev"])
            status = Status.Failed if ifb is None else Status.Success
            said = "" if ifb is None else f"{ifb.address}\n"
            return CommandResult(status=status, output=said, command=cmd, retcode=int(ifb is None))
        whole_host = {
            SWEEP_LIST_COMMAND: self.namespaces,
            "tc qdisc show": self.rx.all_hook_lines(),
        }
        if cmd in whole_host:
            return self._ok(cmd, whole_host[cmd])
        words = cmd.split()
        dev = words[words.index("dev") + 1] if "dev" in words else ""
        if words[0] == "tc" and not self._has(dev):
            return CommandResult(
                status=Status.Failed, output="Cannot find device", command=cmd, retcode=1
            )
        if cmd.startswith("tc filter show") and "ffff:" in words:
            return self._ok(cmd, self.rx.filters(dev))
        if cmd.startswith("tc filter show") and dev in self.rx.ifbs:
            return self._ok(cmd, filter_show_text(self.tree(dev).filters))
        if cmd.startswith("tc qdisc show"):
            hook = self.rx.hook_line(dev).replace("ingress", self.hook_kind.get(dev, "ingress"))
            return self._ok(cmd, self._root(dev) + hook)
        return super()._read(cmd)

    def _has(self, dev: str) -> bool:
        return dev in self.netdevs or dev in self.rx.ifbs

    def _root(self, dev: str) -> str:
        """The tree on *dev* as ``tc qdisc show`` prints it, or the kernel's own root."""
        ifb = self.rx.ifbs.get(dev)
        if ifb is None:
            return self.qdisc or "qdisc noqueue 0: root refcnt 2 \n"
        return self.tree(dev).qdisc or (
            "qdisc fq_codel 0: root refcnt 2 \n" if ifb.up else "qdisc noop 0: root refcnt 2 \n"
        )

    def _tc(self, cmd: str) -> bool:
        """Apply one ``tc`` or ``ip link`` command; false when the kernel rejects it."""
        words = cmd.split()
        if words[0] == "tc" and not self._has(words[words.index("dev") + 1]):
            return False
        try:
            if self.rx.handles(cmd):
                self.rx.change(cmd)
                self.trees = {dev: tree for dev, tree in self.trees.items() if dev in self.rx.ifbs}
                return True
            dev = words[words.index("dev") + 1]
            if dev not in self.rx.ifbs:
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
        """Run one command of an expire timer's clear script; true when the script goes on."""
        if any(text in step for text in self.failing):
            return False
        if step.startswith(("tc ", "ip link")):
            return self._tc(step)
        read = _READ_STEP_RE.fullmatch(step)
        if read is not None:
            result = self._read(read["command"])
            # ast-grep-ignore: no-stripped-command-value -- the shell's own $(...) drops the newline
            self.shown[self.timers.clearing] = result.output.rstrip("\n")
            return result.is_ok
        # What is left only looks at `q`, so a real shell judges it.
        env = {**os.environ, "q": self.shown.get(self.timers.clearing, "")}
        ran = subprocess.run(["sh", "-c", step], env=env, check=False)
        return ran.returncode == 0
