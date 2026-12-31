"""What otto puts on an interface to impair what it receives, and how it knows that again.

``tc`` impairs only what leaves a device. So the traffic an interface receives
is redirected to an ``ifb`` device of otto's own, and the impairment's tree
sits on that device's sending side. This module owns the two things around the
tree: the device, and the redirect in the interface's receive hook. The tree
itself is :mod:`otto.link.sitecore`'s, built by the same builders as on any
other device.

**A device says by itself whose it is.** Its name holds the index of the
interface it serves, and it is created with otto's address. Both are there
from the first moment, so there is no device without an owner. A device whose
index no interface has is an orphan. A device with such a name and another
address is somebody else's.

**The hook is otto's only when it holds exactly otto's redirect.** The shape
is spelled once, in :func:`redirect_pattern`, for the parser here and for the
shell text an expire timer runs (:func:`removal_script`), so both judge alike.
"""

import contextlib
import enum
import functools
import io
import logging
import re
import shlex
from collections.abc import AsyncGenerator, Collection, Generator
from dataclasses import dataclass, field
from typing import Any, TypeGuard

from typing_extensions import final

from ..host.exit_status import ran_to_its_end
from ..host.shell_quote import path_operand, shell_operand
from ..result import CommandResult
from .hostio import (
    NO_SUCH_COMMAND,
    ImpairmentRefusedError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
    exec_read,
    exec_result,
    root_run,
    said_by,
    without_tc,
)
from .netem import dev_arg, is_receive_hook
from .params import ImpairmentParams, LinkImpairer
from .placement import (
    INTERRUPTED,
    LINK_SHOW_COMMAND,
    MAX_NAME,
    LinkInfo,
    device_named,
    ensure_not_interrupted,
    may_be_a_number,
    parse_ip_link,
)
from .route import LOOPBACK_NETDEV
from .site import Owner, Site, TargetId, Way, site_on
from .target import by_hand, enters_network

logger = logging.getLogger(__name__)

IFB_ADDRESS = "02:6f:74:74:6f:01"
"""The address of every device otto makes, set in the command that creates it."""

_SERVING = "ottoifb"
_TRIAL = "ottotry"
_OWN_NAME_RE = re.compile(rf"(?P<kind>{_SERVING}|{_TRIAL})(?P<index>[1-9]\d{{0,7}})")
_MAX_INDEX = 99_999_999
"""The largest interface index that still fits a device's name."""

HOOK = "hook"
"""The receive hook, among the names of what one call created."""

CHECK_VETH_PREFIX = "ock"
"""What the root-side veth of a link check's sandbox is called, before the sandbox's token."""
_CHECK_VETH_RE = re.compile(rf"{CHECK_VETH_PREFIX}[0-9a-f]{{6}}")


####################
#  Names and commands
####################


def is_check_veth(netdev: str | None) -> bool:
    """Whether *netdev* has the name of the root-side veth of a link check's sandbox."""
    return netdev is not None and _CHECK_VETH_RE.fullmatch(netdev) is not None


def is_reserved_name(name: str) -> bool:
    """Whether no interface called *name* is looked at for an impairment of what it sends.

    Those are loopback and the names otto gives what it makes itself: its
    ``ifb`` devices and the veth of a link check. The name alone decides, so
    one that a check makes while otto looks is passed over as well. A name like
    ``if17`` is another: once that interface is gone, ``tc`` takes the name for
    the interface with index 17, which may be a running check's.
    """
    return why_reserved(name) != ""


def why_reserved(name: str) -> str:
    """Return the refusal of the reserved *name* (:func:`is_reserved_name`), or ``""``."""
    if name == LOOPBACK_NETDEV:
        return f"{name!r} is the loopback interface, which otto does not impair"
    if _OWN_NAME_RE.fullmatch(name) is not None:
        return f"{name!r} is a name otto gives its own devices; name the interface it serves"
    if is_check_veth(name):
        return f"{name!r} is a name otto gives the interfaces of 'otto link check'"
    return why_a_number(name)


def why_a_number(name: str) -> str:
    """Return the refusal of a *name* that ``tc`` can take for the index of a device, or ``""``."""
    if not may_be_a_number(name):
        return ""
    return (
        f"{name!r} is a name that tc can take for the number of another interface, "
        "so otto does not use it"
    )


def why_not_listed_alone(name: str) -> str:
    """Return why a listing of devices does not show whether *name* is there, or ``""``.

    ``ip`` writes ``data@blue`` for an interface of that name, and also for
    ``data`` on top of ``blue``. :func:`~otto.link.placement.parse_ip_link`
    takes the second.
    """
    listed, at, lower = name.partition("@")
    if not at:
        return ""
    return (
        f"{name!r} reads in a listing like {listed!r} on top of {lower!r}, "
        "so otto cannot tell which interface it is"
    )


def ifb_name(index: int, kind: str = _SERVING) -> str:
    """Return the name of otto's device for the interface with this *index*."""
    if not 0 < index <= _MAX_INDEX:
        raise ValueError(f"interface index {index} does not fit the name of otto's device for it")
    return f"{kind}{index}"


def device_commands(device: str) -> list[str]:
    """Return the commands that create *device* and bring it up."""
    ifb = shell_operand(device)
    return [f"ip link add {ifb} address {IFB_ADDRESS} type ifb", device_up_command(device)]


def device_up_command(device: str) -> str:
    """Return the command that brings *device* up."""
    return f"ip link set dev {shell_operand(device)} up"


def redirect_commands(netdev: str, device: str) -> list[str]:
    """Return the commands that send everything *netdev* receives to *device*: hook, then filter."""
    dev = dev_arg(netdev)
    return [
        f"tc qdisc add {dev} handle ffff: ingress",
        (
            f"tc filter add {dev} parent ffff: pref 1 protocol all u32 match u32 0 0 "
            f"action mirred egress redirect {dev_arg(device)}"
        ),
    ]


def hook_removal_command(netdev: str) -> str:
    """Return the command that removes *netdev*'s ingress hook, its filters included."""
    return f"tc qdisc del {dev_arg(netdev)} ingress"


def device_removal_command(device: str) -> str:
    """Return the command that removes *device*, the tree on it included."""
    return f"ip link del {dev_arg(device)}"


ALL_QDISCS_COMMAND = "tc qdisc show"
"""The read of the qdiscs of every interface; :func:`qdiscs_by_device` takes it apart."""


def qdisc_command(device: str) -> str:
    """Return the read of *device*'s qdiscs."""
    return f"tc qdisc show {dev_arg(device)}"


def filter_command(device: str, parent: str | None = "ffff:") -> str:
    """Return the read of *device*'s filters under *parent*, its receive hook by default.

    With ``None`` for *parent*, those of its root.
    """
    under = f" parent {parent}" if parent is not None else ""
    return f"tc filter show {dev_arg(device)}{under}"


####################
#  Reading a host's answers
####################


@final
@dataclass(frozen=True, slots=True)
class OwnDevice:
    """One device otto made, by its name and address."""

    name: str

    netdev: str | None
    """The interface with the index in :attr:`name`; ``None`` when there is none any more."""

    trial: bool
    """It was made only to try out what the host can do."""

    index: int = field(default=0, compare=False)
    """The device's own index, which no later device gets; 0 when it is not from a listing."""


def is_own(info: LinkInfo | None) -> TypeGuard[LinkInfo]:
    """Whether the device *info* is there and has the address otto gives its own."""
    return info is not None and info.address == IFB_ADDRESS


def own_devices(links: dict[str, LinkInfo]) -> list[OwnDevice]:
    """Return the devices of *links* that otto made."""
    names = {info.index: name for name, info in links.items()}
    found = ((_OWN_NAME_RE.fullmatch(name), info) for name, info in links.items())
    return [
        OwnDevice(info.name, names.get(int(own["index"])), own["kind"] == _TRIAL, info.index)
        for own, info in found
        if own is not None and is_own(info)
    ]


class HookKind(enum.Enum):
    """What an interface's receive hook is to otto."""

    NONE = "none"
    """There is no hook."""

    EMPTY = "empty"
    """The hook holds nothing. Whose it is does not show, because an install of otto's that was
    killed can have left it, and so can anybody else."""

    OURS = "ours"
    """The hook holds exactly otto's redirect, to otto's device for this interface."""

    FOREIGN = "foreign"
    """The hook holds something otto did not put there."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ReceiveSide:
    """What one interface has on its receiving side, as read."""

    hook: HookKind

    device: str
    """The name of otto's device for this interface, whether it is there or not."""

    info: LinkInfo | None = None
    """Otto's device, or ``None`` when it is not there."""

    taken: bool = False
    """Somebody else has a device with that name."""

    feeds: bool = False
    """A filter of the hook sends packets to :attr:`device`, otto's own or somebody else's."""

    takes_all: bool = False
    """The first filter of the hook is otto's redirect, so everything received goes to
    :attr:`device`, whatever other filters there are. A copy sent there is not enough."""

    gone: bool = False
    """The first filter redirects everything to a device that no longer exists."""

    clsact: bool = False
    """The hook is a ``clsact``. The read of the filters shows none of its own."""

    @property
    def detached(self) -> bool:
        """Whether the read proved that nothing is sent to :attr:`device`.

        Only no hook, or an empty one, proves it. Otto cannot read every filter of
        somebody else's, so that it sees no redirect in such a hook proves nothing.
        """
        return self.hook in (HookKind.NONE, HookKind.EMPTY)


_FILTER = "filter protocol all pref 1 u32( chain 0)?"


def redirect_pattern(device: str) -> str:
    """Return the pattern of ``tc filter show`` for otto's redirect to *device* and nothing else.

    It matches the whole output with each run of white space made one space.
    It is an extended regular expression that ``grep -E`` and :mod:`re` read
    alike.
    """
    return (
        f"{_FILTER} {_FILTER} fh [0-9a-f]+: ht divisor 1 "
        f"{_FILTER} fh [0-9a-f]+::[0-9a-f]+ order [0-9]+ key ht [0-9a-f]+ bkt 0 "
        "terminal flowid( [?][?][?])?( not_in_hw)? match 00000000/00000000 at 0 "
        f"action order 1: mirred [(]Egress Redirect to device {device}[)] stolen "
        "index [0-9]+ ref [0-9]+ bind [0-9]+"
    )


_TARGET_RE = re.compile(r"(?:Redirect|Mirror) to device ([^ ()]+)")


def hook_kinds(qdisc_output: str) -> list[str]:
    """Return the kind of each receive hook in *qdisc_output*: none, or one."""
    lines = (line.split() for line in qdisc_output.splitlines() if line.strip())
    return [words[1] for words in lines if is_receive_hook(words)]


def hook_kind(qdisc_output: str, filter_output: str, target: str | None) -> HookKind:
    """Say what a receive hook is to otto, whose redirect there goes to the device *target*.

    With ``None`` for *target* there is no device that a redirect of otto's could name.
    What is neither nothing, nor empty, nor exactly otto's redirect is foreign, also
    filters without a hook, and a listing that broke off.
    """
    hooks, filters = hook_kinds(qdisc_output), " ".join(filter_output.split())
    if not hooks and not filters:
        return HookKind.NONE
    if hooks == ["ingress"]:
        if not filters:
            return HookKind.EMPTY
        if target is not None and re.fullmatch(redirect_pattern(target), filters):
            return HookKind.OURS
    return HookKind.FOREIGN


def parse_receive_side(
    device: str, links: dict[str, LinkInfo], *, qdisc_output: str, filter_output: str
) -> ReceiveSide:
    """Read what an interface has on its receiving side: its qdiscs, its hook's filters, *links*.

    *device* is the name of otto's device for it, there or not.
    """
    info = links.get(device)
    taken = info is not None and not is_own(info)
    if taken:
        info = None
    hooks, filters = hook_kinds(qdisc_output), " ".join(filter_output.split())
    targets = _TARGET_RE.findall(filters)
    redirect = re.match(redirect_pattern(device) + "( |$)", filters) if info else None
    gone = re.match(redirect_pattern("[*]") + "( |$)", filters)
    return ReceiveSide(
        hook=hook_kind(qdisc_output, filter_output, device if info else None),
        device=device,
        info=info,
        taken=taken,
        feeds=info is not None and device in targets,
        takes_all=redirect is not None,
        gone=gone is not None,
        clsact="clsact" in hooks,
    )


def hook_advice(host: Any, netdev: str, does: str) -> str:
    """Say what a person runs about *netdev*'s receive hook, which may not be otto's.

    On most hosts that is the command that removes the hook, which *does* what it says. Where
    the interfaces are changed from the host's parent
    (:func:`~otto.link.target.enters_network`) it is only how to look into the hook: otto
    names no command that removes what nothing shows to be its own.
    """
    if enters_network(host):
        return f"{by_hand(host, filter_command(netdev), root=False)} shows what is in it"
    return f"{by_hand(host, hook_removal_command(netdev))} {does}"


def loss(host: Any, netdev: str, side: ReceiveSide) -> str:
    """Say that all *netdev* receives is lost, because the device it goes to is down or gone."""
    if side.gone:
        return (
            "everything it receives is lost, because the device its redirect points at is gone: "
            f"{hook_advice(host, netdev, 'ends that')}"
        )
    if side.takes_all and side.info is not None and not side.info.up:
        return f"everything it receives is lost, because otto's device {side.device} is down"
    return ""


_DEV_RE = re.compile(r" dev (\S+) ?", re.ASCII)


def qdiscs_by_device(output: str, *, strict: bool = False) -> dict[str, str]:
    """Return each interface in *output*, :data:`ALL_QDISCS_COMMAND`'s, with its own lines.

    ``tc`` puts ``dev <name>`` in every line there, and nowhere when it is
    asked for one interface. Without it a line is what :func:`qdisc_command`
    prints. A line that is not the start of a qdisc goes on with the one above.

    A qdisc without a device is passed over, with the lines that go on with it.

    Raises:
        ValueError: *strict* was given, and there is such a qdisc, or *output*
            is not :func:`ensure_qdiscs_readable`.
    """
    if strict:
        ensure_qdiscs_readable(output)
    lines: dict[str, str] = {}
    device: str | None = None
    # Only a newline ends a line here. ``splitlines`` also cuts at characters a name may hold.
    for line in io.StringIO(output):
        if line.startswith("qdisc "):
            named = _DEV_RE.search(line)
            device = None if named is None else str(named[1])
            if strict and device is None:
                raise ValueError(f"cannot read the line {line.rstrip()!r}")
            line = _DEV_RE.sub(" ", line, count=1)  # noqa: PLW2901 - the line, as one interface has it
        if device is not None:
            lines[device] = lines.get(device, "") + line
    return lines


_PLACE_RE = re.compile(r" (root|parent \S+)( |$)", re.ASCII)


def ensure_qdiscs_readable(output: str) -> None:
    """Refuse a ``tc qdisc show`` answer that does not say what is there.

    For a caller that takes what is not in *output* for not there. No answer at
    all is one: a kernel does not list the built-in qdisc of a device, so there
    may be none to show.

    Raises:
        ValueError: *output* is some text and no qdisc, or a qdisc or a receive
            hook in it ends before it says where it hangs, or ``tc`` says that it
            was interrupted.
    """
    _ensure_holds(output, "qdisc")
    for line in io.StringIO(output):
        said = line.rstrip()
        # Without its device, whose name can be `root`.
        words = _DEV_RE.sub(" ", said, count=1)
        hangs = _PLACE_RE.search(words) is not None
        if words.startswith(("qdisc ingress ", "qdisc clsact ")):
            hangs = is_receive_hook(words.split())
        begins = said.startswith("qdisc") or (said != "" and "qdisc".startswith(said))
        if begins and not hangs:
            raise ValueError(f"cannot read the line {said!r}")


def ensure_filters_readable(output: str) -> None:
    """Refuse a ``tc filter show`` answer that does not say what is there, with a ``ValueError``.

    That is one that is some text and no filter, one in which ``tc`` says that
    it was interrupted, and one with something whose entry it does not show
    (``_without_entry``). A header of ``fw`` or ``route`` can be all there is of
    it: made without a handle and options, it has no entry.
    """
    _ensure_holds(output, "filter")
    if set(_without_entry(output).values()) - {"fw", "route"}:
        raise ValueError("the listing does not say what a filter does")


_FILTER_RE = re.compile(
    r"filter (?:.*? )?protocol (?P<protocol>\S+) pref (?P<pref>\d+) (?P<kind>\S+)"
    r"(?: chain (?P<chain>\d+))?(?: (?P<own>.*))?"
)
_HANDLE_RE = re.compile(r"(?:^| )(?:fh|handle) \S")
_U32_HANDLE_RE = re.compile(r"fh (?P<table>[0-9a-f]+):(?P<entry>[0-9a-f]*:[0-9a-f]+)?(?: .*)?")


def _without_entry(output: str) -> dict[str, str]:
    """Return what *output*, of ``tc filter show``, begins and gives no entry for, with its kind.

    ``tc`` prints a header for each classifier at a preference, and then its
    entries. For ``u32`` it also prints a line for each table, before the
    entries in it. An entry has a handle, which ``tc`` leaves out for a ``route`` entry
    that has 0. A header or a table without an entry is where the listing was cut
    off, or one that somebody left empty.

    Raises:
        ValueError: a line of a filter is none of these, so it was cut off.
    """
    open_ones: dict[str, str] = {}
    for line in io.StringIO(output):
        said = " ".join(line.split())
        cut_off = said != "" and "filter".startswith(line.rstrip())
        if not (line.startswith("filter ") or cut_off):
            continue  # what an entry goes on with
        record = _FILTER_RE.fullmatch(said)
        if record is None:
            raise ValueError(f"cannot read the line {said!r}")
        kind, own = record["kind"], record["own"] or ""
        header = f"{record['protocol']} {record['pref']} {record['chain']}"
        handle = _U32_HANDLE_RE.fullmatch(own) if kind == "u32" else None
        table = f"{header} {handle['table']}" if handle else ""
        if not own:
            open_ones[header] = kind
        elif handle and not handle["entry"]:
            open_ones[table] = kind
        elif handle or kind == "route" or (kind != "u32" and _HANDLE_RE.search(own)):
            open_ones.pop(header, None)
            open_ones.pop(table, None)
        else:
            raise ValueError(f"cannot read the line {said!r}")
    return open_ones


def _ensure_holds(output: str, word: str) -> None:
    """Raise unless *output* is blank or has a line that starts with *word*, as a record does.

    Also raise when the listing says that it may lack some.
    """
    ensure_not_interrupted(output)
    lines = [line.rstrip() for line in io.StringIO(output) if line.strip()]
    if lines and not any(line.startswith(word) for line in lines):
        raise ValueError(f"cannot read the line {lines[0]!r}")


_NO_TREE = " 0: root"
"""In ``tc qdisc show``, what only a root the kernel put there by itself has."""


def owns_root(impairer: LinkImpairer, qdisc_output: str) -> bool:
    """Whether the root in *qdisc_output* is of a kind and handle *impairer* writes."""
    return any(root in qdisc_output for root in impairer.own_roots)


def has_root(qdisc_output: str) -> bool:
    """Whether *qdisc_output* has a root that the kernel did not put there by itself."""
    return " root" in qdisc_output and _NO_TREE not in qdisc_output


def is_foreign_root(impairer: LinkImpairer, qdisc_output: str) -> bool:
    """Whether *qdisc_output* has a root that neither the kernel nor *impairer* put there."""
    return has_root(qdisc_output) and not owns_root(impairer, qdisc_output)


def is_lone_root(qdisc_output: str) -> bool:
    """Whether *qdisc_output* has one qdisc, not counting the hook for received packets.

    That hook stands beside the root. Anything else hangs under it, and goes with it.
    """
    lines = [line.split() for line in qdisc_output.splitlines() if line.startswith("qdisc ")]
    return len([tokens for tokens in lines if not is_receive_hook(tokens)]) == 1


def foreign_part(
    impairer: LinkImpairer, device: str, qdisc_output: str, *, own_hook: bool = False
) -> str:
    """Return why *device* has to stay: what somebody else put on it, or ``""``.

    A device goes with everything on it, so nothing foreign may be there.
    *own_hook* says that a receive hook on it is otto's (:func:`has_own_hook`).
    """
    if hook_kinds(qdisc_output) and not own_hook:
        return f"{device} has an ingress hook of its own, which {NOT_CREATED}"
    if is_foreign_root(impairer, qdisc_output):
        return foreign_qdisc(device)
    return ""


NOT_CREATED = "otto did not create"
"""How every reason why otto's device has to stay says whose the thing in the way is."""


def foreign_qdisc(device: str) -> str:
    """Say that *device* has to stay for the qdisc on it."""
    return f"{device} has a qdisc {NOT_CREATED}"


####################
#  The same judgements as shell text, for an expire timer
####################


def _shell_read(
    command: str, *, refused: Collection[str] = (), wanted: Collection[str] | None = None
) -> str:
    """Return a shell list that is true when *command* succeeds and its output is as asked.

    The output, with what the command says of its errors, must hold none of the
    texts *refused*, and one of *wanted* if that is given. An empty text stands
    for no output at all. A listing that says it was cut off is never as asked.
    The output is in ``q`` after it.

    A timer's script is quoted twice or more on the line that launches it, and
    each single quote grows to many there. Text of otto's own has double ones.
    """

    def alternatives(texts: Collection[str]) -> str:
        return "|".join(f"*{shlex.quote(text)}*" if text else "''" for text in texts)

    asked = "" if wanted is None else f" {alternatives(wanted)}) ;; *) false;;"
    no = "|".join([f'*"{INTERRUPTED}"*', *filter(None, [alternatives(refused)])])
    return f'q=$({command} 2>&1) && case "$q" in {no}) false;;{asked} esac'


def _line_test(options: str, pattern: str) -> str:
    """Return a shell test of ``q``, on one line with each run of white space made one space."""
    return f'printf %s "$q" | tr -s "[:space:]" " " | grep -{options} {shlex.quote(pattern)}'


def _on_one_line(output: str) -> str:
    """Return *output* as :func:`_line_test` sees it: a blank at its end stays, a newline goes."""
    return re.sub(r"[ \t\n\r\f\v]+", " ", output.rstrip("\n"))


_ERE_SPECIAL = re.compile(r"([\\.\[\]{}()*+?^$|])")


def roots_pattern(impairer: LinkImpairer, *, port: bool | None) -> str | None:
    """Return the pattern of the roots that the clear of a port or of a whole link ends.

    With ``None`` for *port* it is any root of *impairer*'s. An impairer without
    a pattern for what is asked has :attr:`~otto.link.params.LinkImpairer.own_roots`.
    ``None`` is one that cannot tell such a root at all.
    """
    if port is None:
        either = [roots_pattern(impairer, port=one) for one in (False, True)]
        said = [pattern for pattern in either if pattern is not None]
        return "|".join(dict.fromkeys(said)) if len(said) == len(either) else None
    pattern = impairer.root_pattern(port=port)
    if pattern is not None:
        return pattern
    texts = [" ".join(root.split()) for root in impairer.own_roots]
    return "|".join(_ERE_SPECIAL.sub(r"\\\1", text) for text in texts) or None


def clears_root(impairer: LinkImpairer, qdisc_output: str, *, port: bool) -> bool:
    """Whether a timer's clear of a port, or of a whole link, takes the root in *qdisc_output*.

    That is what ``tc qdisc show`` printed. An impairer that cannot tell such a
    root has a script that takes any.
    """
    pattern = roots_pattern(impairer, port=port)
    return pattern is None or has_root_like(pattern, qdisc_output)


def has_root_like(pattern: str, qdisc_output: str) -> bool:
    """Whether *pattern* finds in *qdisc_output* what it finds in a timer's script."""
    return re.search(pattern, _on_one_line(qdisc_output)) is not None


def root_condition(
    impairer: LinkImpairer, device: str, *, port: bool | None, refused: Collection[str] = ()
) -> str | None:
    """Return a shell test that is true while *device* has the root that a clear is for.

    That is the root of a port impairment or of a whole one, as *port* says,
    and with ``None`` any of otto's. The tree must hold none of the texts
    *refused*. ``None`` when *impairer* cannot tell such a root.
    """
    pattern = roots_pattern(impairer, port=port)
    if pattern is None:
        return None
    return f"{_shell_read(qdisc_command(device), refused=refused)} && {_line_test('Eq', pattern)}"


def own_device_condition(device: str) -> str:
    """Return a shell test that is true while the ``ifb`` device *device* is otto's."""
    return f'q=$(cat /sys/class/net/{shell_operand(device)}/address) && [ "$q" = {IFB_ADDRESS} ]'


def removal_script(netdev: str, device: str) -> str:
    """Return the shell text that removes the redirect and then *device*, once its tree is gone.

    It goes on only while every read succeeds and shows what it must: no tree
    and no hook on the device, and exactly otto's redirect on *netdev*.
    """
    return " && ".join(
        [
            _shell_read(
                qdisc_command(device),
                refused=["qdisc ingress", "qdisc clsact"],
                wanted=["", _NO_TREE],
            ),
            _shell_read(qdisc_command(netdev), wanted=["qdisc ingress ffff: parent ffff:fff1"]),
            _shell_read(filter_command(netdev)),
            _line_test("Eqx", redirect_pattern(device) + " ?"),
            hook_removal_command(netdev),
            device_removal_command(device),
        ]
    )


####################
#  On a host
####################


_LACKING_RE = re.compile(
    "^(RTNETLINK answers|Error): .*(not supported|unknown|no such file|failed to load|not found)",
    re.IGNORECASE | re.MULTILINE,
)
"""What ``tc`` or ``ip`` prints for something the kernel does not know. A denial by ``sudo`` can
hold such a word too, in a host's name for instance."""


class CommandRejectedError(LinkCommandFailedError):
    """A host answered that one command did not work."""

    def __init__(
        self,
        host: Any,
        command: str,
        said: str,
        *,
        unsupported: bool = False,
        no_such_command: bool = False,
        no_tc: str = "",
    ) -> None:
        self.what = no_tc or f"'{command}' did not succeed: {said}"
        self.unsupported = unsupported
        """The host does not know what was asked, so asking again cannot help."""
        self.no_such_command = no_such_command
        """The account cannot run the command at all, by its exit status and not by its words."""
        super().__init__(no_tc or f"{host.id}: {self.what}")


class ReceiveUnsupportedError(ImpairmentRefusedError):
    """The host, or its impairer, lacks what it takes to impair what an interface receives."""


def _checked(host: Any, command: str, result: CommandResult) -> CommandResult:
    """Return the *result* of *command*, or raise what tells a no from no answer.

    Raises:
        CommandRejectedError: the command ran to its end and did not work.
        LinkHostUnreachableError: it did not, so nothing is known.
    """
    if result.is_ok:
        return result
    said = said_by(result)
    if not ran_to_its_end(result):
        raise LinkHostUnreachableError(
            f"host {host.id!r} did not say whether {command!r} worked: {said}"
        )
    missing = result.retcode == NO_SUCH_COMMAND
    lacking = missing or _LACKING_RE.search(said) is not None
    raise CommandRejectedError(
        host,
        command,
        said,
        unsupported=lacking,
        no_such_command=missing,
        no_tc=without_tc(host, result),
    )


async def run_checked(host: Any, command: str) -> None:
    """Run one privileged *command* on *host*; raise when it did not work or did not answer."""
    _checked(host, command, await root_run(host, command))


def not_made(what: str) -> str:
    """Return what says, among the things a call created, that the host rejected *what*.

    One that is there after that is not this call's, whatever it looks like.
    """
    return f"no {what}"


async def _create(host: Any, created: set[str], what: str, command: str) -> None:
    """Run the *command* that creates *what*, and add it to *created* once the host says so.

    An interrupt waits for the answer, because what is there does not always
    show who made it. For the same reason *created* also holds that the host
    rejected it (:func:`not_made`).
    """
    from ..lifecycle import compensate

    async def ask() -> None:
        try:
            await run_checked(host, command)
        except CommandRejectedError:
            created.add(not_made(what))
            raise
        created.add(what)
        created.discard(not_made(what))

    await compensate(ask(), what=command)


@contextlib.contextmanager
def parsing_answer(host: Any, command: str, *, strict: bool) -> Generator[None]:
    """With *strict*, make an answer to *command* that cannot be parsed a failure of *host*'s."""
    try:
        yield
    except ValueError as e:
        if not strict:
            raise
        raise LinkCommandFailedError(f"{host.id}: {command!r} gave no usable answer: {e}") from e


async def read_listing(host: Any, command: str) -> str:
    """Return what the listing *command* prints on *host*.

    One that says that it was interrupted is a failed read, also for a caller
    that takes any other answer: what it lacks would pass for not there.
    """
    output = (await exec_read(host, command)).output
    with parsing_answer(host, command, strict=True):
        ensure_not_interrupted(output)
    return output


async def read_links(host: Any, *, strict: bool = False) -> dict[str, LinkInfo]:
    """Read which devices *host* has; a host that cannot say and one that was lost differ.

    With *strict* an answer with a line :func:`parse_ip_link` cannot read is no
    answer, for a caller to whom a device that is not in it is not there. One
    that was interrupted never is (:func:`read_listing`).
    """
    result = _checked(host, LINK_SHOW_COMMAND, await exec_result(host, LINK_SHOW_COMMAND))
    if not strict:  # with it, the parser says so
        with parsing_answer(host, LINK_SHOW_COMMAND, strict=True):
            ensure_not_interrupted(result.output)
    with parsing_answer(host, LINK_SHOW_COMMAND, strict=strict):
        return parse_ip_link(result.output, strict=strict)


async def read_all_qdiscs(host: Any, *, strict: bool = False) -> dict[str, str]:
    """Read the qdiscs of every interface of *host*, as :func:`qdiscs_by_device` gives them.

    *strict* is :func:`read_links`'s.

    Raises:
        LinkCommandFailedError: *strict* was given, and the answer does not say what is there.
        CommandRejectedError: *host* answered that it does not say.
        LinkHostUnreachableError: it did not answer to the end, so nothing is known.
    """
    result = _checked(host, ALL_QDISCS_COMMAND, await exec_result(host, ALL_QDISCS_COMMAND))
    with parsing_answer(host, ALL_QDISCS_COMMAND, strict=strict):
        return qdiscs_by_device(result.output, strict=strict)


def site_named(
    host: Any, named: str, way: Way, links: dict[str, LinkInfo] | None, *, why: object = ""
) -> Site:
    """Return the site of the interface *named* on *host*, by its own name among *links*.

    ``tc`` cuts a name after 15 characters, and takes ``if2`` for the interface with
    that number when none has the name. So another name of an interface can reach
    a third one. This is where a name that somebody gave becomes the one that otto
    uses for every command and every comparison.

    *links* is ``None`` when *host* could not list its devices, and *why* says why not.
    Then *named* is taken as it is, if ``tc`` can only take it for a device of that name.

    Raises:
        ImpairmentRefusedError: ``tc`` could take the name for another interface.
        LinkCommandFailedError: nothing shows which interface a long name is.
    """
    device = named if links is None else device_named(named, links)
    refusal = why_a_number(named) or why_a_number(device)
    if refusal:
        raise ImpairmentRefusedError(refusal)
    if len(device) > MAX_NAME:
        if links is not None:
            raise not_there(host, named)
        raise cannot_tell(host, named, f"{why}. tc would take it for {device[:MAX_NAME]!r}")
    return site_on(host, device, way, typed="" if named == device else named, links=links)


def interface_index(host: Any, netdev: str, links: dict[str, LinkInfo]) -> int:
    """Return the index of *netdev* among *host*'s *links*; raise when it is not there."""
    device = links.get(device_named(netdev, links))
    if device is None:
        raise not_there(host, netdev)
    return device.index


def serving_device(
    host: Any, netdev: str, links: dict[str, LinkInfo], target: TargetId | None = None
) -> str:
    """Return the name of otto's device for *netdev*, which is among *host*'s *links*.

    For the interface *target* of a container it is by the index that it has there, whatever
    has the name *netdev* by now.
    """
    index = interface_index(host, netdev, links) if target is None else target.index
    return ifb_name(index)


def not_there(host: Any, netdev: str) -> LinkCommandFailedError:
    """Return the error that says that *host* has no interface *netdev*."""
    return LinkCommandFailedError(f"there is no interface {netdev!r} on {host.id}")


def cannot_tell(host: Any, netdev: str, why: str) -> LinkCommandFailedError:
    """Return the error that says that *host* did not show whether it has *netdev*."""
    return LinkCommandFailedError(
        f"{host.id} did not say whether it has an interface {netdev!r}: {why}"
    )


SYS_CLASS_NET = "/sys/class/net"
"""Where the kernel has one entry for each interface."""


def presence_command(netdev: str, *, directory: str = SYS_CLASS_NET) -> str:
    """Return the command that prints whether *netdev* is there, in one word.

    ``gone`` is only said when loopback has its entry, which shows that the
    *directory* can be read. No wording of ``ip`` is needed, and a listing of
    all interfaces proves no absence, because one that was cut off can end
    after a whole line.
    """
    entry, loopback = (path_operand(f"{directory}/{name}") for name in (netdev, LOOPBACK_NETDEV))
    return (
        f"if [ -e {entry} ] || [ -L {entry} ]; then echo there; "
        f"elif [ -e {loopback} ]; then echo gone; else echo unknown; fi"
    )


async def names_by(host: Any, listed: dict[str, dict[str, LinkInfo] | Exception]) -> None:
    """Read *host*'s devices into *listed* by its id, once; the failure when it cannot say.

    Raises:
        LinkHostUnreachableError: *host* did not answer.
    """
    if host.id not in listed:
        try:
            listed[host.id] = await read_links(host, strict=True)
        except LinkCommandFailedError as e:
            listed[host.id] = e


_LISTED = "listed all"
"""What follows a listing that ran to its end."""

_WHOLE_LISTING = f"{LINK_SHOW_COMMAND} && echo {_LISTED}"


async def is_index_there(host: Any, index: int) -> bool:
    """Return whether the network of a container, which is the target *host*, has *index*.

    Raises:
        LinkCommandFailedError: the listing did not come to its end.
        LinkHostUnreachableError: the docker host did not answer.
    """
    return index in await indexes_there(host, f"if{index}")


async def indexes_there(host: Any, about: str) -> set[int]:
    """Return the index of each interface of the network of a container, the target *host*.

    ``nsenter`` gives no view of the container's ``/sys``, and ``ip`` finds no interface by
    its index when it is asked for one. So all of them are listed, with a word after the
    last one: a listing that was cut off shows nothing, nor does one with a line that is none.
    *about* names the interfaces that the caller asks about, for the error.

    Raises:
        LinkCommandFailedError: the listing did not come to its end.
        LinkHostUnreachableError: the docker host did not answer.
    """
    links, listed, after = (await read_listing(host, _WHOLE_LISTING)).rpartition(f"\n{_LISTED}")
    if not listed or after.strip():
        raise cannot_tell(host, about, "the listing of its interfaces was cut off")
    with parsing_answer(host, _WHOLE_LISTING, strict=True):
        return {info.index for info in parse_ip_link(links, strict=True).values()}


def is_own_name(name: str) -> bool:
    """Whether *name* is one that otto gives a device of its own."""
    return _OWN_NAME_RE.fullmatch(name) is not None


async def is_there(host: Any, netdev: str, *, unlisted: Exception | None = None) -> bool:
    """Return whether *host* has the interface *netdev*.

    The kernel's entries have the interfaces' own names only. So when
    the host could not list its devices, and *unlisted* says why, a name without an
    entry can be another name of one.

    Raises:
        LinkCommandFailedError: the host did not say.
        LinkHostUnreachableError: it did not answer.
    """
    result = await exec_result(host, presence_command(netdev))
    said = result.output.split()
    if result.is_ok and said in (["there"], ["gone"]):
        if said == ["there"] or unlisted is None:
            return said == ["there"]
        raise cannot_tell(host, netdev, str(unlisted))
    if not result.is_ok:
        why = result.msg or f"the command that looks ended with exit status {result.retcode}"
    elif said == ["unknown"]:
        why = f"it does not show its interfaces in {SYS_CLASS_NET}"
    else:
        why = f"it answered {result.output!r}"
    raise cannot_tell(host, netdev, why)


async def _hook_filters(host: Any, netdev: str, *, strict: bool) -> str:
    """Read the filters of the receive hook on *netdev*.

    With *strict*, an answer that is not :func:`ensure_filters_readable` is a failure of *host*'s.
    """
    command = filter_command(netdev)
    filters = await read_listing(host, command)
    if strict:
        with parsing_answer(host, command, strict=True):
            ensure_filters_readable(filters)
    return filters


async def read_receive_side(
    host: Any,
    netdev: str,
    *,
    links: dict[str, LinkInfo] | None = None,
    strict: bool = False,
    target: TargetId | None = None,
) -> ReceiveSide:
    """Read what *netdev* has on its receiving side on *host*, whose *links* may be given.

    The hook's filters are read last. Whoever deletes the hook on this
    answer runs no other command before that.

    With *strict* an answer that does not say what is there is a failure
    (:func:`ensure_qdiscs_readable`, :func:`ensure_filters_readable`). *target* is the interface
    of a container, which the commands name in place of *netdev*.
    """
    if links is None:
        links = await read_links(host, strict=strict)
    device = serving_device(host, netdev, links, target)
    address = netdev if target is None else target.address
    qdiscs = await read_listing(host, qdisc_command(address))
    if strict:
        ensure_qdiscs_readable(qdiscs)
    filters = await _hook_filters(host, address, strict=strict)
    return parse_receive_side(device, links, qdisc_output=qdiscs, filter_output=filters)


async def has_own_hook(host: Any, own: OwnDevice, qdisc_output: str) -> bool:
    """Whether the receive hook on *own* is one that a trial of otto's puts there.

    *qdisc_output* is the listing of the device. A trial redirects what its
    device receives to the device itself, and one that was killed can leave the
    hook without that filter. No other device of otto's gets a hook.

    Raises:
        ValueError: an answer does not say what is there.
    """
    if not (own.trial and hook_kinds(qdisc_output)):
        return False
    filters = await _hook_filters(host, own.name, strict=True)
    return hook_kind(qdisc_output, filters, own.name) in (HookKind.EMPTY, HookKind.OURS)


async def make_device(
    host: Any,
    device: str,
    created: set[str],
    *,
    complete: bool = False,
) -> LinkInfo:
    """Create *device*, bring it up, and return it as it reads back; leave nothing on a failure.

    With *complete*, every listing has to be one that was not cut off.

    A create that the host did not confirm leaves this call with no device: one
    of that name was there before and may be in use, or the caller finds it.

    Raises:
        LinkCommandFailedError: a command failed, or the device is not what
            was asked for. Something on the host may have changed its address.
    """
    # Imported in the calls that change a host: at module scope it would load for every --help.
    from ..lifecycle import compensate, held_cancellation

    add, set_up = device_commands(device)
    try:
        await _create(host, created, device, add)
        await run_checked(host, set_up)
        info = await _read_back(host, device, complete=complete)
    except BaseException as exc:
        if device in created:
            with contextlib.suppress(Exception):  # it is in a warning, and *exc* says why
                await compensate(
                    discard_device(host, device, created, complete=complete),
                    what=f"the removal of {device} on {host.id}",
                    held=held_cancellation(exc),
                )
        raise
    return info


async def _read_back(host: Any, device: str, *, complete: bool) -> LinkInfo:
    """Return *device* as *host* has it, once it is up and still carries otto's address."""
    links = await read_links(host, strict=complete)
    info = links.get(device)
    if not is_own(info) or not info.up:
        raise LinkCommandFailedError(f"{device} on {host.id} is not there as otto made it: {info}")
    return info


async def discard_device(
    host: Any, device: str, created: set[str], *, complete: bool = False
) -> None:
    """Remove *device*, whose create the host confirmed to this call, and forget it.

    With *complete*, a listing that was cut off does not show that it is gone.
    """
    async with _naming_what_may_be_left(host, device):
        await remove_device(host, device, complete=complete)
        created.discard(device)


def _removes(host: Any, device: str) -> str:
    """Return how a person removes *device*, where the host is named before it already."""
    command = device_removal_command(device)
    return by_hand(host, command) if enters_network(host) else f"'sudo {command}'"


@contextlib.asynccontextmanager
async def _naming_what_may_be_left(
    host: Any, device: str, *, ours: bool = True
) -> AsyncGenerator[None, None]:
    """Name *device* in a warning when its removal fails.

    The error alone could be lost behind an interrupt. One in a container's network that is gone
    went with it. Unless it is *ours*, the warning says only how to look at it: in a network
    that is changed from the host's parent, a trial's device may be anybody's.
    """
    try:
        yield
    except Exception:
        if enters_network(host):
            from .container import Presence, presence  # which only a container needs

            if await presence(host) is Presence.GONE:
                raise
        if ours:
            said = f"otto's device {device} may still be there: {_removes(host, device)} removes it"
        else:
            said = (
                f"a device {device} may still be there, and otto cannot tell whose it is: "
                f"{_shows(host, device)} shows it"
            )
        logger.warning(f"otto link: {host.id}: {said}")
        raise


async def attach(host: Any, netdev: str, device: str, created: set[str]) -> None:
    """Redirect what *netdev*, by the name that commands call it, receives to *device*.

    The hook is created exclusively: somebody else's, an empty one included,
    makes the host reject the command and stays as it is. With the redirect
    in it, the hook shows itself whose it is, so *created* forgets it then.
    """
    add_hook, add_redirect = redirect_commands(netdev, device)
    await _create(host, created, HOOK, add_hook)
    await run_checked(host, add_redirect)
    created.discard(HOOK)


async def remove_device(host: Any, device: str, *, complete: bool = False) -> None:
    """Remove *device*, and see that it went, with *complete* in a listing that was not cut off."""
    await run_checked(host, device_removal_command(device))
    if device in await read_links(host, strict=complete):
        raise LinkCommandFailedError(f"{device} on {host.id} did not go away")


####################
#  Before anything changes
####################


def ensure_usable(host: Any, netdev: str, side: ReceiveSide, owner: Owner) -> None:
    """Refuse a device or a hook that is not otto's, or may not be."""
    host_id = host.id
    if side.taken:
        raise ImpairmentRefusedError(
            f"{host_id} has a device {side.device} otto did not create — otto needs that name for "
            f"what {netdev} receives"
        )
    if side.hook is HookKind.OURS and side.info is not None and not side.info.up:
        raise ImpairmentRefusedError(
            f"refusing to impair what {host_id} receives on {netdev}: otto's device {side.device} "
            f"is down, so everything {netdev} receives is lost; repair {owner.repairs} first"
        )
    if side.hook in (HookKind.NONE, HookKind.OURS):
        return
    said = (
        f"{host_id}/{netdev} has an ingress hook otto did not create — refusing to modify it; "
        f"what {host_id} sends on {netdev} can still be impaired with "
        f"{owner.sends_only_hint(host_id)}"
    )
    advice = hook_advice(host, netdev, "removes it")
    if side.hook is HookKind.EMPTY:
        anybody = ", or anybody" if enters_network(host) else ""
        said += f". It is empty, so an otto that was killed may have left it{anybody}: {advice}"
    elif side.gone:
        said += (
            f". Its redirect points at a device that is gone, so it drops what {netdev} "
            f"receives: {advice}"
        )
    raise ImpairmentRefusedError(said)


async def _discard_trial(
    host: Any, impairer: LinkImpairer, device: str, links: dict[str, LinkInfo]
) -> str:
    """Remove the trial's *device* when *links* has it as otto's, or return why it stays."""
    from .sitecore import discard_unused  # it imports this module

    for own in own_devices(links):
        if own.name == device:
            return await discard_unused(host, impairer, own)
    return ""


def _shows(host: Any, device: str) -> str:
    """Return how a person looks at *device*, where the host is named before it already."""
    command = f"ip link show dev {device}"
    return by_hand(host, command) if enters_network(host) else f"'{command}'"


async def _end_trial(
    host: Any,
    impairer: LinkImpairer,
    device: str,
    created: set[str],
    *,
    complete: bool,
) -> None:
    """Remove the *device* of this call's trial.

    *created* says whether the host confirmed its create, or rejected it, and
    then it made nothing. A create that lost its answer shows nothing. What is
    there may then be from before, so it goes only as an earlier trial's would.
    One without otto's address can be anybody's, and this call's too when
    something on the host changed that, so it stays and is named.
    """
    if device in created:
        await discard_device(host, device, created, complete=complete)
    elif not_made(device) not in created:
        async with _naming_what_may_be_left(host, device, ours=not enters_network(host)):
            links = await read_links(host, strict=True)
            why = await _discard_trial(host, impairer, device, links)
        if device in links and not is_own(links[device]):
            logger.warning(
                f"otto link: {host.id}: otto cannot tell whose the device {device} is, so it "
                f"stays: {_shows(host, device)} shows it"
            )
        elif why:
            logger.warning(f"otto link: {host.id}: otto's device {device} stays: {why}")


async def ensure_receive_works(
    host: Any,
    netdev: str,
    links: dict[str, LinkInfo],
    impairer: LinkImpairer,
    owner: Owner,
    *,
    complete: bool = False,
    target: TargetId | None = None,
) -> None:
    """Prove on a device of its own that otto can impair what *host* receives; change nothing else.

    It loads the modules, and shows that *impairer*'s root and the ``mirred``
    action work, that otto may run every command an install and its removal need, and that
    ``tc`` prints the redirect in the form otto knows its own by. The device
    redirects what it receives to itself. It is taken away again, also when
    this is interrupted, and so is one that a killed trial left, unless
    somebody else put something on it. A device that *links* does not have is not
    there, so they are from a strict read. With *complete*, a listing that was cut
    off is a failed read and no refusal. *target* is :func:`read_receive_side`'s.

    Raises:
        ReceiveUnsupportedError: the host does not know a command or what it
            asks for. The sentence names it.
        ImpairmentRefusedError: the host rejected a command for another reason, prints the
            redirect in a form otto does not know, has somebody else's device
            with the trial's name, or one of an earlier trial that has to stay.
        LinkCommandFailedError: the trial's device could not be removed, one of
            an earlier trial could not be read, or *netdev* is not there.
    """
    # Imported in the calls that change a host: at module scope it would load for every --help.
    from ..lifecycle import undone_after

    index = interface_index(host, netdev, links) if target is None else target.index
    device = ifb_name(index, _TRIAL)
    created: set[str] = set()
    refused, lacks = "", True
    if device in links:
        if not is_own(links[device]):
            raise ImpairmentRefusedError(f"{host.id} has a device {device} otto did not create")
        why = await _discard_trial(host, impairer, device, links)
        if why:
            raise ImpairmentRefusedError(
                f"{host.id} has a device {device} of an earlier trial, which has to stay: {why}"
            )
    ending = functools.partial(_end_trial, host, impairer, device, created, complete=complete)
    async with undone_after(ending, what=f"otto's trial device {device} on {host.id}"):
        try:
            info = await make_device(host, device, created, complete=complete)
            delay = ImpairmentParams(delay_ms=1.0)
            await run_checked(host, impairer.apply_command(device, params=delay))
            await attach(host, device, device, created)
            shown = " ".join((await _hook_filters(host, device, strict=complete)).split())
        except CommandRejectedError as why:
            refused, lacks = why.what, why.unsupported
        else:
            if info.qlen == 0:
                refused = "an ifb device has a transmit queue length of 0 there"
            elif not re.fullmatch(redirect_pattern(device), shown):
                lacks = False
                refused = f"its tc prints a redirect in a form otto does not know: {shown!r}"
    if refused:
        raise (ReceiveUnsupportedError if lacks else ImpairmentRefusedError)(
            f"refusing to impair what {host.id!r} receives on {netdev!r}: {refused}; "
            f"impair only the direction it sends with {owner.sends_only_hint(host.id)}"
        )
