"""What a change of one interface sends, leaves and says, spelled out.

Each expectation is literal: the commands a host is sent, the signals its
expire timers get, the tree that is left, and the text. None is built from the
code under test, so a sequence that moves shows here.
"""

import itertools
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

import pytest

from otto.host.daemon import group_listing
from otto.link.hostio import LinkCommandFailedError
from otto.link.impairer import register_impairer
from otto.link.manage import impair_link, impairer_for, launch_timer, repair_all, repair_link
from otto.link.netem import NetEmImpairer
from otto.link.params import ImpairmentParams, Selector
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.link.site import Site, SiteOwner, Way
from otto.link.sitecore import SiteChange, clear_site, impair_site, impair_sites, undo_changes
from otto.result import CommandResult, Status
from tests._fixtures.fleet import DoubleLab

from ._receive_model import SECOND_FILTER, Ifb, ReceiveHost
from ._tc_render import LabKernelHost
from ._timer_host import install_clock, timer_line
from .test_netem_capable import LINK
from .test_receive_links import _bed, _leave
from .test_sitecore_receive import SendsOnly

imp = NetEmImpairer()
DEV = "eth1.100"
D50 = ImpairmentParams(delay_ms=50.0)
L5 = ImpairmentParams(loss_pct=5.0)
NOTHING = ImpairmentParams(delay_ms=0.0, loss_pct=0.0)
PORT = Selector(port=5201, proto="tcp")
FOREIGN = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _sent(host: LabKernelHost) -> list[str]:
    """Every command *host* was sent, each time it was sent.

    The listings of processes and a launch have a short name. How often the
    processes are polled is no part of the contract, so in a row their listing
    is there once. It is the only one.
    """
    names = {IMPAIR_PS_COMMAND: "<timers>", group_listing(): "<processes>"}
    named = (names.get(command, command) for command in host.commands)
    short = ("<launch>" if "exec -a" in command else command for command in named)
    return [
        command
        for command, row in itertools.groupby(short)
        for _ in (row if command != "<processes>" else [None])
    ]


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.strip().splitlines()]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


####################
#  The commands of the two verbs
####################

FIRST_IMPAIR = """
    ip -o addr show
    ip -o link show
    ip -o link show
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    ip link add ottotry2 address 02:6f:74:74:6f:01 type ifb
    ip link set dev ottotry2 up
    ip -o link show
    tc qdisc replace dev ottotry2 root handle 6f74: netem delay 1ms
    tc qdisc add dev ottotry2 handle ffff: ingress
    tc filter add dev ottotry2 parent ffff: pref 1 protocol all u32 match u32 0 0 \
action mirred egress redirect dev ottotry2
    tc filter show dev ottotry2 parent ffff:
    ip link del dev ottotry2
    ip -o link show
    <timers>
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent 1: 2>/dev/null || true
    tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent 1: 2>/dev/null || true
    <launch>
    <processes>
    <timers>
    ip -o link show
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    ip link add ottoifb2 address 02:6f:74:74:6f:01 type ifb
    ip link set dev ottoifb2 up
    ip -o link show
    tc qdisc replace dev ottoifb2 root handle 6f74: netem delay 50ms
    tc qdisc show dev ottoifb2
    tc qdisc add dev eth1.100 handle ffff: ingress
    tc filter add dev eth1.100 parent ffff: pref 1 protocol all u32 match u32 0 0 \
action mirred egress redirect dev ottoifb2
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    <launch>
    <processes>
"""

SECOND_IMPAIR = """
    ip -o addr show
    ip -o link show
    ip -o link show
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    <timers>
    <processes>
    kill -STOP -- -9000
    <processes>
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent 1: 2>/dev/null || true
    tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms loss 5%
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent 1: 2>/dev/null || true
    <launch>
    <processes>
    <timers>
    <processes>
    kill -STOP -- -9002
    <processes>
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc replace dev ottoifb2 root handle 6f74: netem delay 50ms loss 5%
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    <launch>
    <processes>
    kill -KILL -- -9000
    <processes>
    kill -KILL -- -9002
    <processes>
"""

IMPAIR_TO_NOTHING = """
    ip -o addr show
    ip -o link show
    ip -o link show
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    <timers>
    <processes>
    kill -STOP -- -9004
    <processes>
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent 1: 2>/dev/null || true
    tc qdisc del dev eth1.100 root
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent 1: 2>/dev/null || true
    <timers>
    <processes>
    kill -STOP -- -9006
    <processes>
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc del dev ottoifb2 root
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    kill -KILL -- -9004
    <processes>
    kill -KILL -- -9006
    <processes>
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc del dev eth1.100 ingress
    ip -o link show
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    ip link del dev ottoifb2
    ip -o link show
"""

REPAIR_OF_A_PORT = """
    ip -o link show
    <timers>
    <processes>
    kill -STOP -- -9008
    <processes>
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent 1:
    tc qdisc del dev eth1.100 root
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent 1: 2>/dev/null || true
    kill -KILL -- -9008
    <processes>
    <timers>
    <processes>
    kill -STOP -- -9010
    <processes>
    ip -o link show
    tc qdisc show dev ottoifb2
    tc filter show dev ottoifb2 parent 1:
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc del dev ottoifb2 root
    tc qdisc show dev ottoifb2
    kill -KILL -- -9010
    <processes>
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc del dev eth1.100 ingress
    ip -o link show
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    ip link del dev ottoifb2
    ip -o link show
"""


@pytest.mark.asyncio
async def test_the_command_log_of_a_link_with_one_marked_end() -> None:
    """That end sends one direction and receives the other, and each has its timer."""
    lab, host = _bed()
    for expected, params, expire in (
        (FIRST_IMPAIR, D50, 600),
        (SECOND_IMPAIR, L5, 600),
        (IMPAIR_TO_NOTHING, NOTHING, None),
    ):
        host.commands.clear()
        await impair_link(lab, ident="edge", params=params, expire=expire)
        assert _sent(host) == _lines(expected)
    await impair_link(lab, ident="edge", params=D50, expire=600, selector=PORT)
    host.commands.clear()
    await repair_link(lab, ident="edge", selector=PORT)
    assert _sent(host) == _lines(REPAIR_OF_A_PORT)


####################
#  The sweep
####################

SENT_SWEPT = """
    ip -o link show
    tc qdisc show
    tc qdisc show dev eth9
    <timers>
    <processes>
    kill -STOP -- -4242
    <processes>
    tc qdisc show dev eth9
    tc qdisc show dev eth9
    tc qdisc del dev eth9 root
    tc qdisc show dev eth9
    kill -KILL -- -4242
    <processes>
"""

SENT_REJECTED = """
    ip -o link show
    tc qdisc show
    tc qdisc show dev eth9
    <timers>
    <processes>
    tc qdisc show dev eth9
    tc qdisc show dev eth9
    tc qdisc del dev eth9 root
    tc qdisc show dev eth9
    <processes>
    tc qdisc show dev eth9
"""

RECEIVED_SWEPT = """
    ip -o link show
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    <timers>
    <processes>
    kill -STOP -- -9000
    <processes>
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc del dev ottoifb2 root
    tc qdisc show dev ottoifb2
    kill -KILL -- -9000
    <processes>
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc del dev eth1.100 ingress
    ip -o link show
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    ip link del dev ottoifb2
    ip -o link show
    tc qdisc show
"""

RECEIVED_REJECTED = """
    ip -o link show
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    <timers>
    <processes>
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc del dev ottoifb2 root
    tc qdisc show dev ottoifb2
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc del dev ottoifb2 root
    ip -o link show
    tc qdisc show dev ottoifb2
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc del dev eth1.100 ingress
    ip -o link show
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    ip link del dev ottoifb2
    ip -o link show
    <processes>
    ip -o link show
    tc qdisc show dev eth1.100
    tc filter show dev eth1.100 parent ffff:
    tc qdisc show
"""


async def _left_by_no_link(way: str) -> tuple[DoubleLab, ReceiveHost]:
    """A lab without a link, on whose host an impairment of *way* is left with its timer."""
    lab, host = _bed()
    lab.links.clear()
    if way == "sent":
        _leave(host, "eth9")
        host.timers.seed(timer_line(4242, "gone", "eth9"))
    else:
        linked = DoubleLab(hosts=lab.hosts, links=[LINK])
        await impair_link(linked, ident="edge", params=D50, expire=600, from_host="test2")
    host.commands.clear()
    return lab, host


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["sent", "received"])
async def test_the_sweeps_command_log_and_warnings(way: str, caplog) -> None:
    """What is sent is cleared by its mark alone, and nobody promises that a repair finds a timer.

    A device of otto's is found again by its name, so there the sweep is the advice.
    """
    where = "test1/eth9" if way == "sent" else "test1/eth1.100 (in)"
    device = "eth9" if way == "sent" else "ottoifb2"
    lab, host = await _left_by_no_link(way)
    report = await repair_all(lab=lab)
    assert _sent(host) == _lines(SENT_SWEPT if way == "sent" else RECEIVED_SWEPT)
    assert (report.interfaces, report.failures, report.skipped) == ([where], [], [])
    assert _warnings(caplog) == []

    lab, host = await _left_by_no_link(way)
    [group] = host.timers.alive()
    host.timers.answer(f"kill -STOP -- -{group}")
    host.broken = "root"
    report = await repair_all(lab=lab)
    assert _sent(host) == _lines(SENT_REJECTED if way == "sent" else RECEIVED_REJECTED)
    assert (report.interfaces, report.failures, report.skipped) == (
        [],
        [
            (
                f"{where}: repair failed on {where}: impairment still present; "
                f"'tc qdisc del dev {device} root' did not succeed: broken"
            )
        ],
        [],
    )
    assert _warnings(caplog) == [
        (
            "otto link: test1: expire timer(s) 4242 on test1 were already paused, and will not "
            "clear the impairment on eth9: 'sudo kill -KILL -- -4242' on test1 ends that"
        )
        if way == "sent"
        else (
            "otto link: test1: what otto redirects from test1/eth1.100 (in) was not wholly "
            "removed (test1: 'tc qdisc del dev ottoifb2 root' did not succeed: broken): run "
            "'otto link repair --all', which clears every port there; expire timer(s) 9000 "
            "on test1 were already paused, and will not clear the impairment on eth1.100: "
            "run 'otto link repair --all', which clears every port there"
        )
    ]


####################
#  What becomes of a paused timer
####################

REFUSED = ImpairmentParams(delay_ms=0.0, jitter_ms=5.0)
"""Parameters that merge to something nobody can build, which shows once the tree was read."""

ALL_OF_IT = "root, 2 filters, delay 50ms"
NONE_OF_IT = "nothing, 0 filters, no leaf"
_REPAIR = "run 'otto link repair edge --port 5201 --proto tcp' (both directions)"
_UNREAD = "'tc qdisc show dev eth1.100' failed on 'test1': no"

TIMERS = [
    # what the timer is doing or finds, the signals it gets, what it is then, the tree, what is said
    ("waiting", "STOP CONT", "running", ALL_OF_IT, ""),
    ("in its clear", "STOP CONT", "gone", NONE_OF_IT, ""),
    (
        "half gone",
        "STOP KILL",
        "gone",
        "root, 1 filters, delay 50ms",
        (
            "the clear of port 5201/tcp on test1/eth1.100 did not finish, and otto cannot read "
            "what is left of it: 'sudo tc qdisc del dev eth1.100 root' on test1 removes it, and "
            "every other impairment on eth1.100 with it"
        ),
    ),
    ("gone", "STOP KILL", "gone", NONE_OF_IT, ""),
    (
        "unknown script",
        "STOP KILL",
        "gone",
        ALL_OF_IT,
        "expire timer(s) 9000 on test1 were removed, because otto cannot read what they clear: "
        "an impairment they were to clear on eth1.100 stays until you " + _REPAIR,
    ),
    (
        "found stopped",
        "",
        "paused",
        ALL_OF_IT,
        "expire timer(s) 9000 on test1 were already paused, and will not clear the impairment on "
        "eth1.100: " + _REPAIR,
    ),
    ("unread once", "STOP CONT", "running", ALL_OF_IT, ""),
    ("unread", "STOP CONT", "running", ALL_OF_IT, ""),
    ("not to be paused", "STOP STOP CONT", "running", ALL_OF_IT, ""),
]


@dataclass(frozen=True)
class Failure:
    """The error that ends a change."""

    error: type[Exception]
    said: str


ENDINGS = {
    "refused once the tree was read": Failure(ValueError, "--jitter requires a delay"),
    "fails later": Failure(
        LinkCommandFailedError, "post-apply verify failed on test1/eth1.100: expected [5201/tcp"
    ),
}
SOONER = {
    "half gone": Failure(ValueError, "test1/eth1.100 has a foreign qdisc otto did not create"),
    "unread once": Failure(LinkCommandFailedError, _UNREAD),
    "unread": Failure(LinkCommandFailedError, _UNREAD),
    "not to be paused": Failure(
        LinkCommandFailedError, "the expire timer(s) 9000 on test1 could not be paused"
    ),
}
"""What ends the change before either of the two, by what the timer is doing."""


def _without_reads(host: LabKernelHost, *, times: int | None) -> None:
    """Make *host* fail the next *times* reads of its qdiscs, or every one."""
    read, left = host._read, itertools.repeat(0) if times is None else iter(range(times))

    def fails(command: str) -> CommandResult:
        if command.startswith("tc qdisc show") and next(left, None) is not None:
            return CommandResult(
                status=Status.Failed, output="", command=command, msg="no", retcode=1
            )
        return read(command)

    host._read = fails  # type: ignore[method-assign]


def _bring_about(host: LabKernelHost, group: int, state: str) -> None:
    """Bring the timer *group* of *host*, or the tree it clears, into *state*."""
    table = host.timers
    if state == "in its clear":
        table.fire(group, hold_at="tc filter del", nth=2)
    elif state == "half gone":
        assert host._tc(f"tc filter del dev {DEV} parent 1: pref 240 protocol ip u32")
    elif state == "gone":
        host.qdisc, host.filters = "", []
    elif state == "unknown script":
        [shell] = [proc for proc in table.procs if proc.pid == group]
        shell.args += "x"
    elif state == "found stopped":
        table.answer(f"kill -STOP -- -{group}")
        table.signals.clear()
    elif state.startswith("unread"):
        _without_reads(host, times=1 if state == "unread once" else None)
    elif state == "not to be paused":
        table.deaf["STOP"] = {group}


def _shape(host: LabKernelHost) -> str:
    """What is on the interface, in few words."""
    leaves = re.findall(r"netem \S+ parent \S+ limit 1000 (.*)", host.qdisc)
    root = "root" if host.qdisc else "nothing"
    return f"{root}, {len(host.filters)} filters, {', '.join(leaves) or 'no leaf'}"


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize(
    ("state", "signals", "timer", "tree", "said"), TIMERS, ids=[row[0] for row in TIMERS]
)
async def test_what_becomes_of_each_timer(
    ending: str, state: str, signals: str, timer: str, tree: str, said: str, caplog
) -> None:
    host = LabKernelHost(id="test1", ip="10.10.200.11", netdev=DEV)
    site, owner = Site("test1", DEV), SiteOwner("edge", "edge", "a->b")
    first = SiteChange(host, imp, site, owner, PORT)
    await impair_site(first, D50, expire=600, launch=launch_timer)
    [group] = host.timers.alive()
    _bring_about(host, group, state)
    params = REFUSED
    if ending == "fails later":
        params, host.broken = L5, "netem"
    change = SiteChange(host, imp, site, owner, PORT)
    failure = SOONER.get(state) or ENDINGS[ending]
    with pytest.raises(failure.error, match=re.escape(failure.said)):
        await impair_sites([change], params, expire=None, launch=launch_timer, made="done")

    sent = [re.sub(r"^kill -(\w+) -- -9000$", r"\1", line) for line in host.timers.signals]
    assert " ".join(sent) == signals
    now = "gone"
    if host.timers.alive():
        now = "paused" if host.timers.stopped(group) else "running"
    assert now == timer
    assert _shape(host) == tree
    assert _warnings(caplog) == ([f"otto link: test1: {said}"] if said else [])


@pytest.mark.asyncio
async def test_one_interface_is_changed_once() -> None:
    """Two changes of one tree would undo each other's work, so a caller joins them first."""
    host = LabKernelHost(id="test1", ip="10.10.200.11", netdev=DEV)
    owner = SiteOwner("edge", "edge", "a->b")
    twice = [SiteChange(host, imp, Site("test1", DEV), owner, port) for port in (PORT, None)]
    with pytest.raises(AssertionError, match="changed once"):
        await impair_sites(twice, D50, expire=None, launch=launch_timer, made="done")
    assert host.commands == []


####################
#  What a refused link says
####################


def _other_impairer(host: ReceiveHost) -> None:
    register_impairer("sends-only", SendsOnly, overwrite=True)
    host.impairer = "sends-only"


def _somebodys_device(host: ReceiveHost) -> None:
    host.rx.ifbs["ottoifb2"] = Ifb("02:00:00:00:00:09", index=50)


def _device_down(host: ReceiveHost) -> None:
    host.rx.install("ottoifb2", DEV)
    host.rx.ifbs["ottoifb2"].up = False


def _somebodys_hook(host: ReceiveHost) -> None:
    host.rx.hooks[DEV], host.rx.foreign[DEV] = [], SECOND_FILTER


def _ports(*selectors: Selector) -> Callable[[ReceiveHost], None]:
    """Impair each of *selectors* on what the interface sends."""

    def arrange(host: ReceiveHost) -> None:
        assert host._tc(imp.scoped_root_command(netdev=DEV))
        for band, selector in enumerate(selectors, start=4):
            for command in (
                imp.scoped_band_command(netdev=DEV, band=band, params=D50),
                *imp.scoped_filter_commands(netdev=DEV, band=band, selector=selector),
            ):
                assert host._tc(command)

    return arrange


def _whole(host: ReceiveHost) -> None:
    assert host._tc(imp.apply_command(DEV, params=D50))


_NOT_OTTOS = (
    "test1/eth1.100 has an ingress hook otto did not create — refusing to modify it; what test1 "
    "sends on eth1.100 can still be impaired with --from test1"
)
_REMOVES = "'sudo tc qdisc del dev eth1.100 ingress' on test1 removes it"
REFUSALS = {
    "an impairer that only sends": (
        _other_impairer,
        None,
        (
            "refusing to impair what 'test1' receives on 'eth1.100': the host's impairer "
            "'sends-only' can only impair what it sends; impair only that with --from test1"
        ),
    ),
    "a device of somebody's with the name": (
        _somebodys_device,
        None,
        (
            "test1 has a device ottoifb2 otto did not create — otto needs that name for what "
            "eth1.100 receives"
        ),
    ),
    "a device that is down": (
        _device_down,
        None,
        (
            "refusing to impair what test1 receives on eth1.100: otto's device ottoifb2 is down, "
            "so everything eth1.100 receives is lost; repair the link first"
        ),
    ),
    "a hook of somebody's": (_somebodys_hook, None, _NOT_OTTOS),
    "an empty hook": (
        lambda host: host.rx.hooks.update({DEV: []}),
        None,
        f"{_NOT_OTTOS}. It is empty, so an otto that was killed may have left it: {_REMOVES}",
    ),
    "a redirect to nothing": (
        lambda host: host.rx.hooks.update({DEV: ["*"]}),
        None,
        (
            f"{_NOT_OTTOS}. Its redirect points at a device that is gone, so it drops what "
            f"eth1.100 receives: {_REMOVES}"
        ),
    ),
    "a trial that is rejected": (
        lambda host: setattr(host, "fail_nth", 3),
        None,
        (
            "refusing to impair what 'test1' receives on 'eth1.100': 'tc qdisc replace dev "
            "ottotry2 root handle 6f74: netem delay 1ms' did not succeed: scripted; impair only "
            "the direction it sends with --from test1"
        ),
    ),
    "ports, and all is asked": (
        _ports(PORT),
        None,
        "link edge has port-scoped impairments — repair them first or impair with --port",
    ),
    "all, and a port is asked": (
        _whole,
        PORT,
        "link edge has a whole-link impairment — repair it first",
    ),
    "no band left": (
        _ports(*(Selector(port=6000 + n, proto="tcp") for n in range(8))),
        PORT,
        (
            "link edge already has 8 port-scoped impairments on test1/eth1.100 (limit 8) — repair "
            "one first"
        ),
    ),
    "ports that overlap": (
        _ports(PORT),
        Selector(port=5200, end=5205, proto="tcp"),
        (
            "5200:5205/tcp collides with 5201/tcp on edge a->b (test1/eth1.100): same scope, "
            "overlapping ports 5201. Clear it first (otto link repair edge --port 5201 --proto "
            "tcp), narrow it (--proto/--side on the CLI, proto/side on the API) so it nests inside "
            "5201/tcp, or choose a non-overlapping range."
        ),
    ),
    "a qdisc of somebody's": (
        lambda host: setattr(host, "qdisc", FOREIGN),
        None,
        (
            "test1/eth1.100 has a foreign qdisc otto did not create — refusing to modify it (clear "
            "it manually with tc if it is expendable)"
        ),
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(("arrange", "selector", "said"), REFUSALS.values(), ids=REFUSALS)
async def test_what_a_refused_impair_of_a_link_says(
    arrange: Callable[[ReceiveHost], None], selector: Selector | None, said: str
) -> None:
    lab, host = _bed()
    arrange(host)
    with pytest.raises(ValueError, match=re.escape(said)) as refused:
        await impair_link(lab, ident="edge", params=D50, selector=selector)
    assert str(refused.value) == said


@pytest.mark.asyncio
async def test_what_a_refused_repair_of_a_link_says() -> None:
    lab, host = _bed()
    _whole(host)
    said = "link edge has a whole-link impairment — repair it without --port"
    with pytest.raises(ValueError, match=said) as refused:
        await repair_link(lab, ident="edge", selector=PORT)
    assert str(refused.value) == said
    lab, host = _bed()
    host.rx.hooks[DEV] = ["*"]
    with pytest.raises(ValueError, match="everything it receives is lost") as refused:
        await repair_link(lab, ident="edge")
    assert str(refused.value) == (
        "test1/eth1.100 (in): everything it receives is lost, because the device its redirect "
        "points at is gone: 'sudo tc qdisc del dev eth1.100 ingress' on test1 ends that"
    )


####################
#  Whose words they are
####################


class _Door:
    """An owner that is no link, and has its own word for everything."""

    link_id, name, direction, finds_timers = "door", "door", "inwards", True
    whole, repairs = "whole-door", "the door"
    names_way, both_ways, look_line = False, " (both leaves)", "otto door look"

    def subject(self, site: Site) -> str:
        return f"the door at {site.describe()}"

    def place(self, site: Site) -> str:
        return f"door inwards ({site.describe()})"

    def on(self, site: Site) -> str:
        return f" on the frame at {site.describe()}"

    def unmarked(self, site: Site) -> str:
        return f"nobody signed the door at {site.describe()}"

    def in_part(self, device: str) -> str:
        return f"half a door hangs on {device}"

    def sends_only_hint(self, host_id: str) -> str:
        return f"--outwards of {host_id}"

    def repair_line(self, selector: Selector | None) -> str:
        return f"otto door shut {selector.port if selector else 'all'}"


def _names_a_link(said: str) -> bool:
    """Whether *said* speaks of a link anywhere but in a command of the host's own."""
    ours = said.replace("otto link: ", "", 1)  # what every warning of this code begins with
    return re.search(r"(?<!ip )\blink\b|--from", ours) is not None


async def _refused(host: ReceiveHost, way: Way, selector: Selector | None) -> str | None:
    """Impair *way* for the door, and return what the refusal says, if there is one."""
    impairer = impairer_for(host)
    change = SiteChange(host, impairer, Site("test1", DEV, way), _Door(), selector)  # type: ignore[arg-type]
    try:
        await impair_site(change, D50, expire=None, launch=launch_timer)
    except (ValueError, LinkCommandFailedError) as refused:
        return str(refused)
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize(("arrange", "selector", "links"), REFUSALS.values(), ids=REFUSALS)
async def test_no_refusal_names_a_link_by_itself(
    arrange: Callable[[ReceiveHost], None], selector: Selector | None, links: str
) -> None:
    """What a link's owner says there comes from the owner, and from nowhere else."""
    said = []
    for way in Way:
        _lab, host = _bed()
        arrange(host)
        said.append(await _refused(host, way, selector))
    refusals = [text for text in said if text is not None]
    assert refusals
    assert [text for text in refusals if _names_a_link(text)] == []
    if _names_a_link(links):
        assert any("door" in text or "--outwards of test1" in text for text in refusals)


@pytest.mark.asyncio
async def test_no_other_text_names_a_link_by_itself(caplog) -> None:
    _lab, host = _bed()
    _whole(host)
    site = Site("test1", DEV)
    with pytest.raises(ValueError, match="the door at") as refused:
        await clear_site(SiteChange(host, imp, site, _Door(), PORT))  # type: ignore[arg-type]
    assert str(refused.value) == (
        "the door at test1/eth1.100 has a whole-door impairment — repair it without --port"
    )
    for state in ("half gone", "unknown script", "found stopped", "unread"):
        bed = LabKernelHost(id="test1", ip="10.10.200.11", netdev=DEV)
        first = SiteChange(bed, imp, site, _Door(), PORT)  # type: ignore[arg-type]
        await impair_site(first, D50, expire=600, launch=launch_timer)
        _bring_about(bed, bed.timers.alive()[0], state)
        change = SiteChange(bed, imp, site, _Door(), PORT)  # type: ignore[arg-type]
        with pytest.raises((ValueError, LinkCommandFailedError)) as raised:
            await impair_site(change, REFUSED, expire=None, launch=launch_timer)
        await undo_changes([change], raised.value)
    warnings = _warnings(caplog)
    assert any("otto door shut 5201" in text for text in warnings)
    assert [text for text in warnings if _names_a_link(text)] == []
