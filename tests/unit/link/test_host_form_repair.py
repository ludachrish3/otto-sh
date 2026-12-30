"""``host.repair()``: what of otto's it finds, what it clears or leaves, and what it reports."""

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from otto.errors import InvalidOptionError
from otto.link import host_form
from otto.link.host_slot import HostRepairRecord, HostRepairReport
from otto.link.hostio import (
    HostRepairError,
    ImpairmentRefusedError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
)
from otto.link.impairer import register_impairer
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import Selector
from otto.link.receive import is_there, presence_command
from otto.link.sentinel import IMPAIR_PS_COMMAND
from tests.conftest import active_context

from ._link_shared import (
    D50,
    FOREIGN,
    HALF,
    IP_LINKS,
    NOT_OTTOS,
    PORT,
    UNMARKED,
    SendsOnly,
    _leave,
    _lost,
    _printing,
    _timer,
    _without_tc,
)
from ._receive_model import ALL_QDISCS_COMMAND, SECOND_FILTER, ReceiveHost, link_line
from ._tc_render import ROOT_LINE
from ._timer_host import install_clock
from ._wired_host import cli, logged_in, wired

IFB = "ottoifb3"
"""Otto's device for ``eth1``."""
UNUSED = "ottoifb77"
"""One whose interface no longer exists."""
VETH = "ockaabbcc"
OTHER = Selector(port=80, proto="tcp")
DEL_OUT = "tc qdisc del dev eth1 root"
DEL_IN = [
    f"tc qdisc del dev {IFB} root",
    "tc qdisc del dev eth1 ingress",
    f"ip link del dev {IFB}",
]
CLEAR = "tc qdisc del"
NOTHING = "repaired test1: cleared (nothing to clear), timers cancelled 0"
"""What begins a report that names something, though nothing was cleared."""
NOT_FOUND = "nothing of otto's was found on test1"
FOREIGN_TEXT = (
    "has a foreign qdisc otto did not create — refusing to modify it "
    "(clear it manually with tc if it is expendable)"
)


def _in_part(device: str) -> str:
    way = "in" if device == IFB else "out"
    return (
        f"test1/{device} has part of a tree with otto's mark, and otto cannot tell whether the "
        f"rest is somebody else's, so it does not touch it. 'tc qdisc show dev {device}' and "
        f"'tc filter show dev {device}' show what is there. If all of it can go, run "
        f"'tc qdisc del dev {device} root' as root, and then "
        f"'otto host test1 repair -i eth1 --direction {way}', which ends the expire timers"
    )


AT_SIGN = (
    "'data@blue' reads in a listing like 'data' on top of 'blue', so otto cannot tell which "
    "interface it is; '--direction out' repairs what it sends"
)
STAYS = "otto's device stays"


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _host(*more: str, **kw: Any) -> ReceiveHost:
    return ReceiveHost(id="test1", netdevs=["eth0", "eth1", *more], **kw)


async def _repair(host: ReceiveHost, **options: Any) -> HostRepairReport:
    """Repair *host* with *options*, all others left out; only its changes are in the log after."""
    host.sudo_commands.clear()
    asked = {"interface": None, "direction": None, "selector": None, **options}
    return await host_form.repair(host, **asked)


@dataclass
class Answer:
    """What a repair said, and as which error if as one."""

    said: str
    error: type[Exception] | None = None


async def _answer(host: ReceiveHost, **options: Any) -> Answer:
    try:
        return Answer(str(await _repair(host, **options)))
    except Exception as e:  # noqa: BLE001 - the class is what is asserted
        return Answer(str(e), type(e))


def _receiving(host: ReceiveHost, tree: str = "") -> None:
    """Send what ``eth1`` receives to otto's device, with the root *tree* on that."""
    host.rx.install(IFB, "eth1")
    host.tree(IFB).qdisc = tree


def _whole_in(host: ReceiveHost) -> None:
    _receiving(host)
    _leave(host, IFB)


####################
#  One interface
####################


def _detached(tree: str) -> Callable[[ReceiveHost], None]:
    def arrange(host: ReceiveHost) -> None:
        host.rx.add(IFB)
        host.tree(IFB).qdisc = tree

    return arrange


def _sent(tree: str) -> Callable[[ReceiveHost], None]:
    def arrange(host: ReceiveHost) -> None:
        host.tree("eth1").qdisc = tree

    return arrange


def _dressed(host: ReceiveHost) -> None:
    host.rx.hooks["eth1"] = []
    host.rx.foreign["eth1"] = SECOND_FILTER


@dataclass(frozen=True)
class Case:
    """What is on ``eth1``, and what a repair of it says and changes."""

    said: str
    arrange: Callable[[ReceiveHost], object] = lambda _host: None
    interface: str = "eth1"
    error: type[Exception] | None = None
    changed: list[str] = field(default_factory=list)


ONE = {
    "missing": Case(
        "there is no interface 'eth9' on test1", interface="eth9", error=LinkCommandFailedError
    ),
    "clean": Case(f"{NOT_FOUND}/eth1"),
    "unmarked": Case(
        "test1/eth1 has a netem qdisc without otto's mark, so otto does not touch it from the "
        "host. An earlier release of otto may have placed it. If so, 'otto link repair <link>' "
        "clears it when a link places on eth1. That also removes every qdisc under it, whoever "
        "made it: 'tc qdisc show dev eth1' on test1 shows them",
        _sent(UNMARKED),
        error=ImpairmentRefusedError,
    ),
    "foreign": Case(f"test1/eth1 {FOREIGN_TEXT}", _sent(FOREIGN), error=ImpairmentRefusedError),
    "foreign, on what is received": Case(
        f"test1/{IFB} {FOREIGN_TEXT}",
        lambda host: _receiving(host, FOREIGN),
        error=ImpairmentRefusedError,
    ),
    "foreign and detached": Case(
        f"{NOTHING}\n  test1/eth1 (in): {STAYS}: {IFB} has a qdisc otto did not create",
        _detached(FOREIGN),
    ),
    "marked": Case(
        "repaired test1: cleared test1/eth1, timers cancelled 0",
        lambda host: _leave(host, "eth1"),
        changed=[DEL_OUT],
    ),
    "marked, on what is received": Case(
        "repaired test1: cleared test1/eth1 (in), timers cancelled 0", _whole_in, changed=DEL_IN
    ),
    "a guard alone": Case(
        "repaired test1: cleared test1/eth1, timers cancelled 0",
        lambda host: _leave(host, "eth1", "guard alone"),
        changed=[DEL_OUT],
    ),
    "a person's own hook": Case(f"{NOT_FOUND}/eth1", _dressed),
    "-x": Case(
        "repaired test1: cleared test1/-x, timers cancelled 0",
        lambda host: _leave(host, "-x"),
        "-x",
        changed=["tc qdisc del dev -x root"],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ONE.values(), ids=ONE)
async def test_what_a_repair_with_an_interface_answers(case: Case) -> None:
    host = _host()
    case.arrange(host)
    assert await _answer(host, interface=case.interface) == Answer(case.said, case.error)
    assert host.sudo_commands == case.changed


@pytest.mark.asyncio
async def test_a_direction_leaves_the_other_way() -> None:
    host = _host()
    _leave(host, "eth1")
    _whole_in(host)
    assert str(await _repair(host, interface="eth1", direction="in")) == (
        "repaired test1: cleared test1/eth1 (in), timers cancelled 0"
    )
    assert host.sudo_commands == DEL_IN
    assert (await _repair(host, direction="out")).records == (
        HostRepairRecord(netdev="eth1", way=Way.OUT, cleared=True),
    )


BEFORE = {
    "a reserved name": (
        {"interface": IFB},
        f"{IFB!r} is a name otto gives its own devices; name the interface it serves",
        ImpairmentRefusedError,
    ),
    "a check's": (
        {"interface": VETH},
        f"{VETH!r} is a name otto gives the interfaces of 'otto link check'",
        ImpairmentRefusedError,
    ),
    "loopback": (
        {"interface": "lo"},
        "'lo' is the loopback interface, which otto does not impair",
        ImpairmentRefusedError,
    ),
    "with an at sign": ({"interface": "data@blue"}, AT_SIGN, ImpairmentRefusedError),
    "a direction": (
        {"direction": "up"},
        "--direction 'up' must be in or out",
        InvalidOptionError,
    ),
    "no name at all": (
        {"interface": "a/b"},
        "--interface 'a/b' cannot be the name of an interface",
        InvalidOptionError,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(("options", "said", "error"), BEFORE.values(), ids=BEFORE)
@pytest.mark.parametrize("dry", [False, True], ids=["real", "dry"])
async def test_what_is_refused_before_the_host_is_asked(
    options: dict[str, Any], said: str, error: type[Exception], dry: bool
) -> None:
    host = _host()
    with active_context(dry_run=dry):
        answer = await _answer(host, **options)
    assert answer.error is error
    assert said in answer.said
    assert host.commands == []


####################
#  Whether an interface is there
####################


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "status", "said"),
    [
        ("there\n", 0, True),
        ("gone\n", 0, False),
        ("unknown\n", 0, "it does not show its interfaces in /sys/class/net"),
        ("", 0, "it answered ''"),
        ("there\ngone\n", 0, r"it answered 'there\ngone\n'"),
        ("gone\n", 127, "the command that looks ended with exit status 127"),
    ],
    ids=["there", "gone", "unknown", "empty", "two words", "a failed command"],
)
async def test_what_the_host_says_of_an_interface(
    answer: str, status: int, said: bool | str
) -> None:
    host = _host()
    if status:
        host.refused[presence_command("eth9")], host.refusal = status, answer
    else:
        _printing(host, presence_command("eth9"), lambda _said: answer)
    if isinstance(said, bool):
        assert await is_there(host, "eth9") is said
        return
    with pytest.raises(LinkCommandFailedError) as refused:
        await is_there(host, "eth9")
    assert str(refused.value) == f"test1 did not say whether it has an interface 'eth9': {said}"


def test_the_question_itself_in_a_shell(tmp_path: Path) -> None:
    """Also for a name with a dash or a blank, an entry that is a dangling link, and no loopback."""
    shown = tmp_path / "net"
    shown.mkdir()

    def ask(name: str) -> str:
        command = presence_command(name, directory=str(shown))
        return subprocess.check_output(["sh", "-c", command], text=True)

    assert ask("eth1") == "unknown\n"
    for name in ("lo", "-x", "a b"):
        (shown / name).mkdir()
    (shown / "dangling").symlink_to("nowhere")
    assert [ask(name) for name in ("lo", "-x", "a b", "dangling")] == ["there\n"] * 4
    assert [ask(name) for name in ("eth1", "-y", "a")] == ["gone\n"] * 3


####################
#  The whole host
####################


@pytest.mark.asyncio
async def test_a_bare_repair_clears_the_union_of_trees_and_timers() -> None:
    """In the order of ``impairments``: by interface, what it sends first."""
    host = _host("eth2", "eth3")
    _whole_in(host)
    _leave(host, "eth1")
    _leave(host, "eth3", "scoped")
    _timer(host, "eth2", Way.IN)
    _timer(host, "eth1", Way.OUT)
    _timer(host, "eth1", Way.IN)
    host.tree("eth2").qdisc = FOREIGN
    report = await _repair(host)
    assert str(report) == (
        "repaired test1: cleared test1/eth1, test1/eth1 (in), test1/eth3, timers cancelled 3"
    )
    assert report.records == (
        HostRepairRecord(netdev="eth1", way=Way.OUT, cleared=True, timers_cancelled=1),
        HostRepairRecord(netdev="eth1", way=Way.IN, cleared=True, timers_cancelled=1),
        HostRepairRecord(netdev="eth2", way=Way.IN, timers_cancelled=1),
        HostRepairRecord(netdev="eth3", way=Way.OUT, cleared=True),
    )
    assert host.timers.alive() == []
    assert str(await _repair(host)) == NOT_FOUND


@pytest.mark.asyncio
async def test_narrowing_happens_before_the_first_change() -> None:
    host = _host("eth2")
    _leave(host, "eth1", "scoped")
    _leave(host, "eth2")
    _whole_in(host)
    _timer(host, "eth2", Way.OUT)
    _timer(host, "eth1", Way.IN)
    report = await _repair(host, direction="out", selector=PORT)
    assert str(report) == "repaired test1: cleared test1/eth1 5201/tcp, timers cancelled 0"
    assert host.sudo_commands == [DEL_OUT]
    assert host.timers.signals == []


@pytest.mark.asyncio
@pytest.mark.parametrize("interface", ["eth1", None], ids=["named", "bare"])
async def test_only_the_matching_timer_goes_with_a_port(interface: str | None) -> None:
    host = _host()
    _leave(host, "eth1", "scoped")
    _timer(host, "eth1", Way.OUT, PORT)
    _timer(host, "eth1", Way.OUT, OTHER)
    mine, sibling = host.timers.alive()
    report = await _repair(host, interface=interface, selector=PORT)
    assert str(report) == "repaired test1: cleared test1/eth1 5201/tcp, timers cancelled 1"
    assert host.timers.running() == [sibling]
    assert not host.timers.signalled(sibling)
    assert host.timers.signalled(mine)


def _down(host: ReceiveHost) -> None:
    _receiving(host)
    host.rx.ifbs[IFB].up = False


def _behind_a_strange_hook(host: ReceiveHost) -> None:
    _whole_in(host)
    host.rx.foreign["eth1"] = SECOND_FILTER


CLEARED_IN = "repaired test1: cleared test1/eth1 (in), timers cancelled 0"
LEFTOVERS = {
    "empty": Case(CLEARED_IN, _receiving, changed=DEL_IN[1:]),
    "a detached whole tree": Case(
        CLEARED_IN,
        lambda host: (host.rx.add(IFB), _leave(host, IFB)),
        changed=[DEL_IN[0], DEL_IN[2]],
    ),
    "down with its redirect": Case(CLEARED_IN, _down, changed=DEL_IN[1:]),
    "an empty marked root": Case(
        CLEARED_IN, lambda host: _receiving(host, ROOT_LINE), changed=DEL_IN
    ),
    "a qdisc under otto's root": Case(
        f"test1/{IFB} {FOREIGN_TEXT}",
        lambda host: _receiving(host, NOT_OTTOS["a qdisc under otto's root"]),
        error=ImpairmentRefusedError,
    ),
    "a strange hook": Case(
        f"{CLEARED_IN}\n  test1/eth1 (in): {STAYS}: its ingress hook holds something otto did "
        "not create",
        _behind_a_strange_hook,
        changed=DEL_IN[:1],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", LEFTOVERS.values(), ids=LEFTOVERS)
@pytest.mark.parametrize("interface", ["eth1", None], ids=["named", "bare"])
async def test_each_leftover_of_a_receiving_side_is_found(
    case: Case, interface: str | None
) -> None:
    """No timer tells of it. The interface receives again, or the answer says why not."""
    host = _host()
    case.arrange(host)
    assert await _answer(host, interface=interface) == Answer(case.said, case.error)
    assert host.sudo_commands == case.changed
    assert host.rx.clean or "test1/" in case.said.removeprefix(CLEARED_IN)


WHOLE_ONLY = f"{NOTHING}\n  test1/eth1 (in) 5201/tcp: {STAYS}: a repair without --port removes it"


@pytest.mark.asyncio
@pytest.mark.parametrize("interface", ["eth1", None], ids=["named", "bare"])
@pytest.mark.parametrize("selector", [None, PORT], ids=["everything", "a port"])
@pytest.mark.parametrize(
    ("arrange", "place"),
    [
        (_sent(HALF), "eth1"),
        (lambda host: _receiving(host, HALF), IFB),
        (_detached(HALF), None),
    ],
    ids=["sent", "received", "detached"],
)
async def test_half_a_tree_of_ottos(
    arrange: Callable[[ReceiveHost], object],
    place: str | None,
    selector: Selector | None,
    interface: str | None,
) -> None:
    host = _host()
    arrange(host)
    answer = await _answer(host, interface=interface, selector=selector)
    if place is not None:
        assert answer == Answer(_in_part(place), ImpairmentRefusedError)
        assert host.sudo_commands == []
    elif selector is None:
        assert answer == Answer(CLEARED_IN)
        assert host.rx.clean
    else:
        assert answer == Answer(WHOLE_ONLY)


@pytest.mark.parametrize(("way", "device"), [(Way.OUT, "eth1"), (Way.IN, IFB)])
def test_what_the_refusal_of_half_a_tree_says_to_run_leaves_nothing(way: Way, device: str) -> None:
    """The port beside the half built one is whole, and its timer runs."""
    host = _host()
    if way is Way.IN:
        host.rx.install(IFB, "eth1")
    _leave(host, device, "scoped")
    build = NetEmImpairer().scoped_band_command(netdev=device, band=5, params=D50)
    assert host._tc(build), build
    _timer(host, "eth1", way, PORT)
    asked = ["impair", "--delay", "20", "-i", "eth1", "--direction", way.value]
    refused = cli(logged_in(host), *asked, exits=1)
    assert refused == f"{_in_part(device)}\n"
    assert len(host.timers.running()) == 1
    *shown, delete, repair = re.findall(r"'((?:tc|otto) [^']+)'", refused)
    assert shown == [f"tc qdisc show dev {device}", f"tc filter show dev {device}"]
    assert host._tc(delete)
    cli(wired(host), *repair.split()[3:])
    assert host.timers.alive() == []
    assert host.tree(device).qdisc == "" if way is Way.OUT else host.rx.clean


@pytest.mark.asyncio
@pytest.mark.parametrize("interface", ["eth1", None], ids=["with -i", "without"])
@pytest.mark.parametrize("selector", [None, PORT], ids=["everything", "a port"])
async def test_a_foreign_root_behind_a_detached_device(
    interface: str | None, selector: Selector | None
) -> None:
    """A repair of everything leaves it too, so nothing says to run one."""
    host = _host()
    _detached(FOREIGN)(host)
    answer = await _answer(host, interface=interface, selector=selector)
    assert answer.error is None
    assert answer.said.endswith(f"{STAYS}: {IFB} has a qdisc otto did not create")
    assert host.sudo_commands == []


@pytest.mark.asyncio
async def test_a_bare_port_passes_over_a_tree_that_does_not_have_it() -> None:
    host = _host()
    _leave(host, "eth1")
    _receiving(host)
    _leave(host, IFB, "scoped")
    assert str(await _repair(host, selector=OTHER)) == f"{NOT_FOUND} for 80/tcp"
    named = await _answer(host, interface="eth1", direction="out", selector=OTHER)
    assert named.said == ("test1/eth1 has a whole-interface impairment — repair it without --port")


####################
#  Timers
####################


def _busy(host: ReceiveHost) -> None:
    host.netdevs.append(VETH)
    host.namespaces = (
        "otto-check-aabbcc (id: 0)\n@now 9000\n@mtime 8990 /run/netns/otto-check-aabbcc\n"
    )


def _unlisted_checks(host: ReceiveHost) -> None:
    host.netdevs.append(VETH)
    host.namespaces = "@unlisted\n"


@dataclass(frozen=True)
class Beside:
    """What is there where a timer is found, and what a repair says about it."""

    arrange: Callable[[ReceiveHost], object]
    said: str
    netdev: str = "eth1"
    way: Way = Way.OUT
    exact: type[Exception] | None = LinkCommandFailedError
    ends: bool = False
    """Whether the timer ends all the same, because nothing is left that it could clear."""


SIDE_BY_SIDE = {
    "a foreign root": Beside(
        _sent(FOREIGN), f"  test1/eth1 {FOREIGN_TEXT}", exact=HostRepairError, ends=True
    ),
    "an unread tree": Beside(
        lambda host: (
            _leave(host, "eth1", "scoped"),
            host.failing.append("tc filter show dev eth1"),
        ),
        "'tc filter show dev eth1 parent 1:' failed on 'test1'",
    ),
    "a failed listing of its way": Beside(
        lambda host: host.refused.update({ALL_QDISCS_COMMAND: 1}),
        "\n  test1/eth1: its expire timers were left as they are\n",
        exact=HostRepairError,
    ),
    "a reserved name": Beside(
        lambda _host: None,
        f"{IFB!r} is a name otto gives its own devices",
        IFB,
        exact=ImpairmentRefusedError,
    ),
    "a busy check": Beside(
        _busy,
        f"{NOTHING}\n  test1/{VETH}: otto's tree stays: an 'otto link check' that may still be "
        "running uses it",
        VETH,
        exact=None,
    ),
    "an unreadable list of checks": Beside(
        _unlisted_checks, "otto could not read it: the host could not list its network", VETH
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", SIDE_BY_SIDE.values(), ids=SIDE_BY_SIDE)
async def test_a_timer_beside(case: Beside) -> None:
    """Where otto cannot tell what the timer clears, or may not touch it, the timer runs on."""
    host = _host()
    case.arrange(host)
    _timer(host, case.netdev, case.way)
    [timer] = host.timers.alive()
    answer = await _answer(host)
    assert case.said in answer.said
    assert answer.error is case.exact
    if case.ends:
        assert host.timers.alive() == []
        return
    assert host.timers.running() == [timer]
    assert not host.timers.signalled(timer)


@pytest.mark.asyncio
async def test_a_failed_listing_is_said_once() -> None:
    host = _host("eth2")
    host.refused[ALL_QDISCS_COMMAND] = 1
    for netdev in ("eth1", "eth2"):
        _timer(host, netdev, Way.OUT)
    answer = await _answer(host)
    assert answer.error is HostRepairError
    assert answer.said.splitlines()[1:3] == [
        "  test1/eth1: its expire timers were left as they are",
        "  test1/eth2: its expire timers were left as they are",
    ]
    assert answer.said.count("could not say which interfaces send") == 1
    assert answer.said.count(ALL_QDISCS_COMMAND) == 1


@pytest.mark.asyncio
async def test_a_check_that_ended_leaves_its_interface_to_the_repair() -> None:
    host = _host(VETH)
    device = "ottoifb4"
    host.rx.install(device, VETH)
    _timer(host, VETH, Way.IN)
    assert str(await _repair(host)) == (
        f"repaired test1: cleared test1/{VETH} (in), timers cancelled 1"
    )


@pytest.mark.asyncio
async def test_a_name_with_an_at_sign() -> None:
    host = _host("data", "data@blue")
    _leave(host, "data@blue")
    _timer(host, "data@blue", Way.OUT)
    _timer(host, "data@blue", Way.IN)
    sent, received = host.timers.alive()
    answer = await _answer(host)
    assert answer == Answer(
        "partially repaired test1: cleared test1/data@blue, timers cancelled 1\n"
        f"  test1/data@blue (in): {AT_SIGN}\n"
        "  test1 could not list otto's devices for what its interfaces receive: "
        "'ip -o link show' gave no usable answer: it lists two devices that read as 'data'",
        HostRepairError,
    )
    assert host.timers.running() == [received]
    assert not host.timers.signalled(received)
    assert host.timers.signalled(sent)


def _after_loopback(said: str) -> str:
    return said.splitlines(keepends=True)[0]


def _with_a_twin(said: str) -> str:
    """The listing of a host that also has ``data@blue``, which reads as ``data``."""
    return said + link_line(9, "data@blue")


UNPLACED = {
    "data beside data@blue": (_with_a_twin, "it lists two devices that read as 'data'"),
    "ends after lo": (_after_loopback, "there is no interface 'data' on test1"),
    "fails": (None, "'ip -o link show' did not succeed"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(("listing", "said"), UNPLACED.values(), ids=UNPLACED)
@pytest.mark.parametrize("how", ["with -i", "timer only", "came back"])
async def test_a_listing_that_cannot_place_it_leaves_the_timer_running(
    listing: Callable[[str], str] | None, said: str, how: str
) -> None:
    """The clear reads that listing once its timer is paused, and changes nothing without it."""
    host = _host("data")
    _timer(host, "data", Way.IN)
    [timer] = host.timers.alive()
    back = {"with -i": ["there\n"], "timer only": ["there\n"], "came back": ["gone\n", "there\n"]}
    answers = iter(back[how])
    _printing(host, presence_command("data"), lambda _said: next(answers))

    def spoil() -> None:
        if listing is None:
            host.refused[IP_LINKS] = 1
        else:
            _printing(host, IP_LINKS, listing)

    # A bare repair reads the listing first, and this is about the one of the clear.
    host.timers.when(presence_command("data"), spoil)
    answer = await _answer(host, interface=None if how == "timer only" else "data", direction="in")
    assert answer.error is not None
    assert issubclass(answer.error, LinkCommandFailedError)
    assert said in answer.said
    assert host.timers.running() == [timer]


GONE_LINE = "test1/eth9 is gone; only its expire timers were left to end"
DISCARDED = f"{NOTHING[:-1]}1\n  {GONE_LINE}"
ENDED = f"{NOTHING}\n  {GONE_LINE}"


@pytest.mark.asyncio
@pytest.mark.parametrize("interface", ["eth9", None], ids=["named", "bare"])
class TestATimerOfAnInterfaceThatIsNotListed:
    """Whether it is gone is asked again once its timers are known: that can take a while."""

    @staticmethod
    def _bed() -> ReceiveHost:
        host = _host()
        _timer(host, "eth9", Way.OUT)
        return host

    async def test_gone(self, interface: str | None) -> None:
        host = self._bed()
        assert await _answer(host, interface=interface) == Answer(DISCARDED)
        assert host.timers.alive() == []

    async def test_gone_with_a_timer_for_each_way(self, interface: str | None) -> None:
        """It is one interface, so it is said once."""
        host = self._bed()
        _timer(host, "eth9", Way.IN)
        assert await _answer(host, interface=interface) == Answer(f"{NOTHING[:-1]}2\n  {GONE_LINE}")

    async def test_came_back_while_the_timers_were_identified(self, interface: str | None) -> None:
        host = self._bed()
        host.timers.when(presence_command("eth9"), lambda: _leave(host, "eth9"), after=True)
        answer = await _answer(host, interface=interface)
        assert answer == Answer("repaired test1: cleared test1/eth9, timers cancelled 1")
        assert "tc qdisc del dev eth9 root" in host.sudo_commands

    async def test_came_back_and_the_timer_ended(self, interface: str | None) -> None:
        host = self._bed()
        [timer] = host.timers.alive()

        def back() -> None:
            host.timers.end(timer)
            _leave(host, "eth9")

        # Bare: after the look at the whole host. Named: after the scan for its timers alone.
        after = presence_command("eth9") if interface is None else IMPAIR_PS_COMMAND
        host.timers.when(after, back, after=True)
        answer = await _answer(host, interface=interface)
        assert answer == Answer("repaired test1: cleared test1/eth9, timers cancelled 0")

    async def test_gone_and_the_timer_ended(self, interface: str | None) -> None:
        host = self._bed()
        [timer] = host.timers.alive()
        host.timers.when(IMPAIR_PS_COMMAND, lambda: host.timers.end(timer), after=True)
        assert await _answer(host, interface=interface) == Answer(ENDED)
        assert host.timers.signals == []

    @pytest.mark.parametrize("nth", [1, 2], ids=["at first", "once the timers are known"])
    async def test_unknown_answer(self, interface: str | None, nth: int) -> None:
        host = self._bed()
        _printing(host, presence_command("eth9"), lambda _said: "unknown\n", nth=nth)
        answer = await _answer(host, interface=interface)
        assert "did not say whether it has an interface 'eth9'" in answer.said
        assert answer.error is (LinkCommandFailedError if nth == 1 else HostRepairError)
        assert host.timers.signals == []

    async def test_other_way_only(self, interface: str | None) -> None:
        host = self._bed()
        answer = await _answer(host, interface=interface, direction="in")
        missing = Answer("there is no interface 'eth9' on test1", LinkCommandFailedError)
        assert answer == (
            Answer(f"{NOT_FOUND}, in what it receives") if interface is None else missing
        )
        assert host.timers.signals == []


@pytest.mark.asyncio
async def test_some_timers_of_a_gone_interface_survive_their_kill() -> None:
    host = _host()
    for selector in (None, PORT):
        _timer(host, "eth9", Way.OUT, selector)
    _first, second = host.timers.alive()
    host.timers.deaf["KILL"] = {second}
    answer = await _answer(host, interface="eth9")
    assert answer == Answer(
        "partially repaired test1: cleared nothing, timers cancelled 1\n"
        f"  {GONE_LINE}\n"
        f"  test1/eth9: expire timer(s) {second} may still run",
        HostRepairError,
    )


@pytest.mark.asyncio
async def test_the_listing_after_the_kill_of_a_gone_interfaces_timers_fails() -> None:
    host = _host()
    for selector in (None, PORT):
        _timer(host, "eth9", Way.OUT, selector)
    first, second = host.timers.alive()

    def blind() -> None:
        host.timers.ps_fails = True

    host.timers.when("kill -KILL", blind, after=True)
    answer = await _answer(host, interface="eth9")
    assert answer.error is HostRepairError
    assert answer.said == (
        "could not repair test1: cleared nothing, timers cancelled 0\n"
        f"  {GONE_LINE}\n"
        f"  test1/eth9: expire timer(s) {first}, {second} may still run"
    )


####################
#  Devices that serve no interface
####################


@pytest.mark.asyncio
class TestAnUnusedDevice:
    async def test_it_goes_last(self) -> None:
        host = _host()
        host.rx.add(UNUSED)
        _leave(host, "eth1")
        report = await _repair(host)
        assert str(report) == (
            f"repaired test1: cleared test1/eth1, test1/{UNUSED}, timers cancelled 0"
        )
        assert report.records[-1] == HostRepairRecord(netdev=UNUSED, way=None, cleared=True)
        assert host.sudo_commands == [DEL_OUT, f"ip link del dev {UNUSED}"]

    async def test_somebody_elses_qdisc_keeps_it(self) -> None:
        host = _host()
        host.rx.add(UNUSED)
        host.tree(UNUSED).qdisc = FOREIGN
        assert await _answer(host) == Answer(
            f"{NOTHING}\n  test1/{UNUSED}: {STAYS}: {UNUSED} has a qdisc otto did not create"
        )

    async def test_beside_a_timer_that_names_it(self) -> None:
        """The timer is of an interface with a reserved name, and the device goes all the same."""
        host = _host()
        host.rx.add(UNUSED)
        _timer(host, UNUSED, Way.OUT)
        answer = await _answer(host)
        assert answer.error is HostRepairError
        assert answer.said.startswith(f"partially repaired test1: cleared test1/{UNUSED}, ")
        assert "is a name otto gives its own devices" in answer.said
        assert host.timers.signals == []

    async def test_a_trial_of_a_busy_check(self) -> None:
        """What counts is the interface it was made for, and not its own name."""
        host = _host()
        _busy(host)
        trial = "ottotry4"
        host.rx.add(trial)
        assert await _answer(host) == Answer(
            f"{NOTHING}\n  test1/{trial}: {STAYS}: an 'otto link check' that may still be running "
            "uses it"
        )
        host.namespaces = "@now 9000\n"
        assert str(await _repair(host)) == (
            f"repaired test1: cleared test1/{trial}, timers cancelled 0"
        )

    @pytest.mark.parametrize(
        ("options", "about"),
        [
            ({"selector": PORT}, " for 5201/tcp"),
            ({"direction": Way.OUT}, ", in what it sends"),
            ({"selector": PORT, "direction": "in"}, " for 5201/tcp, in what it receives"),
        ],
    )
    async def test_a_narrowed_repair_leaves_it(self, options: dict[str, Any], about: str) -> None:
        host = _host()
        host.rx.add(UNUSED)
        assert str(await _repair(host, **options)) == f"{NOT_FOUND}{about}"
        assert UNUSED in host.rx.ifbs


####################
#  What fails
####################


@pytest.mark.asyncio
@pytest.mark.parametrize("dry", [False, True], ids=["with a timer", "dry"])
async def test_a_port_without_selectors_sends_nothing(dry: bool) -> None:
    class NoPorts(SendsOnly):
        supports_selectors = False
        supports_host_scan = True

    register_impairer("no-ports", NoPorts)
    host = _host()
    _timer(host, "eth1", Way.OUT, PORT)
    refused = pytest.raises(ImpairmentRefusedError, match="does not support port-scoped impairment")
    with active_context(dry_run=dry), refused:
        await wired(host, impairer="no-ports", valid_impairers=["no-ports"]).repair(
            interface="eth1", port="5201"
        )
    assert host.commands == []


@pytest.mark.asyncio
async def test_one_that_fails_does_not_stop_the_rest() -> None:
    host = _host("eth2")
    _leave(host, "eth1")
    _leave(host, "eth2")
    _whole_in(host)
    host.fail_nth = 1
    answer = await _answer(host)
    assert answer.error is HostRepairError
    head, *rows = answer.said.splitlines()
    assert (
        head == "partially repaired test1: cleared test1/eth1 (in), test1/eth2, timers cancelled 0"
    )
    assert len(rows) == 1
    assert rows[0].startswith("  test1/eth1")


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [ALL_QDISCS_COMMAND, IP_LINKS, IMPAIR_PS_COMMAND])
async def test_a_failed_listing_counts_where_the_repair_needs_it(command: str) -> None:
    def bed() -> ReceiveHost:
        host = _host()
        _whole_in(host)
        _leave(host, "eth1")
        host.refused[command] = 1
        return host

    other = {ALL_QDISCS_COMMAND: "in", IP_LINKS: "out", IMPAIR_PS_COMMAND: None}[command]
    answer = await _answer(bed())
    assert answer.error is HostRepairError
    assert "test1 could not " in answer.said
    assert "nothing to clear" not in answer.said
    if other is not None:
        assert (await _answer(bed(), direction=other)).error is None


@pytest.mark.asyncio
async def test_a_host_without_tc() -> None:
    """Both ways across the interface fail for the one reason, which is all there is to say."""
    host = _host()
    _without_tc(host)
    assert await _answer(host, interface="eth1") == Answer(
        "tc not found on test1", LinkCommandFailedError
    )
    assert await _answer(host) == Answer(
        "could not repair test1: cleared nothing, timers cancelled 0\n  test1 could not say which "
        "interfaces send through a tree of otto's: tc not found on test1",
        HostRepairError,
    )


@pytest.mark.asyncio
async def test_two_failed_listings_are_the_error_of_impairments() -> None:
    host = _host(refused={ALL_QDISCS_COMMAND: 1, IP_LINKS: 1})
    _timer(host, "eth1", Way.OUT)
    answer = await _answer(host)
    assert answer.error is LinkCommandFailedError
    with pytest.raises(LinkCommandFailedError) as listed:
        await host_form.impairments(host, interface=None)
    assert answer.said == str(listed.value)
    assert host.timers.signals == []


@pytest.mark.asyncio
@pytest.mark.parametrize("interface", ["eth1", None], ids=["named", "bare"])
async def test_a_host_that_does_not_answer_is_unreachable(interface: str | None) -> None:
    """A host that is down is not one without anything of otto's."""
    host = _host()
    host.timers.down = True
    assert (await _answer(host, interface=interface)).error is LinkHostUnreachableError


@pytest.mark.asyncio
async def test_a_single_refusal_is_raised_as_it_came_only_when_it_is_all() -> None:
    host = _host("eth2")
    host.tree("eth1").qdisc = HALF
    alone = await _answer(host)
    assert alone == Answer(_in_part("eth1"), ImpairmentRefusedError)
    _leave(host, "eth2")
    with pytest.raises(HostRepairError) as both:
        await _repair(host)
    assert str(both.value) == (
        f"partially repaired test1: cleared test1/eth2, timers cancelled 0\n  {_in_part('eth1')}"
    )
    first, second = both.value.report.records
    assert (first.cleared, second.cleared) == (False, True)


@pytest.mark.asyncio
async def test_a_device_that_stayed_is_reported_beside_a_failure() -> None:
    host = _host()
    host.tree("eth1").qdisc = FOREIGN
    _detached(FOREIGN)(host)
    answer = await _answer(host, interface="eth1")
    assert answer == Answer(
        "could not repair test1: cleared nothing, timers cancelled 0\n"
        f"  test1/eth1 {FOREIGN_TEXT}\n"
        f"  test1/eth1 (in): {STAYS}: {IFB} has a qdisc otto did not create",
        HostRepairError,
    )


@pytest.mark.asyncio
async def test_a_connection_that_ends_leaves_what_was_done_in_the_report() -> None:
    host = _host()
    _leave(host, "eth1")
    _whole_in(host)
    _lost(host, f"{CLEAR} dev {IFB} root", ConnectionError("gone"))
    answer = await _answer(host, interface="eth1")
    assert answer.error is HostRepairError
    assert answer.said.startswith("partially repaired test1: cleared test1/eth1, test1/eth1 (in)")
    assert "unreachable" in answer.said
    assert host.rx.clean, "the clear is finished once the host answers again"


####################
#  A dry run, and the command line
####################


@pytest.mark.asyncio
async def test_a_dry_run_reads_nothing_and_says_what_it_would_clear() -> None:
    host = _host()
    _leave(host, "eth1")
    with active_context(dry_run=True):
        named = str(await _repair(host, interface="eth1", direction="out", selector=PORT))
        bare = str(await _repair(host))
        narrowed = str(await _repair(host, direction="in", selector=PORT))
    assert host.commands == []
    assert "test1/eth1" in named
    assert "5201/tcp" in named
    assert "whether test1 has an interface 'eth1'" in named
    assert "clear every interface with otto's mark, and end every expire timer" in bare
    assert "remove every device of otto's that serves no interface" in bare
    assert "only of what the interface receives, only for 5201/tcp" in narrowed
    assert "remove every device" not in narrowed
    for said in (named, bare, narrowed):
        assert said.startswith("dry run test1: no device was contacted")
    assert "Where the interface has a qdisc without otto's mark, the repair is REFUSED" in named
    assert "the other direction is still repaired if you asked for both" in named
    for said in (bare, narrowed):
        assert "An interface with nothing of otto's on it is passed over" in said
    for said in (named, bare, narrowed):
        assert "this repair would fail rather than run" not in said
    assert "cancel 5201/tcp's own expire timer" in named


@pytest.mark.asyncio
async def test_a_refusal_in_one_direction_does_not_stop_the_other() -> None:
    """What the dry run says of a named repair."""
    host = _host()
    host.tree("eth1").qdisc = FOREIGN
    _whole_in(host)
    _timer(host, "eth1", Way.IN)
    answer = await _answer(host, interface="eth1")
    assert answer.error is HostRepairError
    assert answer.said == (
        "partially repaired test1: cleared test1/eth1 (in), timers cancelled 1\n"
        f"  test1/eth1 {FOREIGN_TEXT}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("direction", "named"),
    [
        ("out", ["of what the interface sends"]),
        ("in", ["of what the interface receives"]),
        (None, ["of what the interface sends", "of what the interface receives"]),
    ],
)
async def test_a_dry_run_names_the_timers_of_each_direction(
    direction: str | None, named: list[str]
) -> None:
    with active_context(dry_run=True):
        said = str(await _repair(_host(), interface="eth1", direction=direction))
    assert re.findall(r"cancel every live expire timer (.*)", said) == named


class TestTheCommand:
    def test_it_prints_the_report(self) -> None:
        model = _host()
        _leave(model, "eth1", "scoped")
        _timer(model, "eth1", Way.OUT, PORT)
        said = cli(
            wired(model),
            "repair",
            "-i",
            "eth1",
            "--port",
            "5201",
            "--proto",
            "tcp",
            "--direction",
            "out",
        )
        assert said == "repaired test1: cleared test1/eth1 5201/tcp, timers cancelled 1\n"

    def test_a_failure_is_printed_unfolded_with_exit_status_1(self) -> None:
        model = _host("eth2")
        model.tree("eth1").qdisc = HALF
        _leave(model, "eth2")
        said = cli(wired(model), "repair", exits=1)
        assert said.splitlines() == [
            "partially repaired test1: cleared test1/eth2, timers cancelled 0",
            f"  {_in_part('eth1')}",
        ]

    def test_a_device_that_stays_is_no_failure(self) -> None:
        model = _host()
        _detached(FOREIGN)(model)
        assert STAYS in cli(wired(model), "repair", "-i", "eth1")

    def test_an_option_that_cannot_be_read_is_exit_status_2(self) -> None:
        model = _host()
        for wrong in (["--proto", "tcp"], ["--direction", "up"], ["-i", "a/b"], ["--port", "x"]):
            cli(wired(model), "repair", *wrong, exits=2)
        assert model.commands == []

    @pytest.mark.asyncio
    async def test_impair_then_repair_leaves_the_host_as_it_was(self) -> None:
        model = _host()
        host = logged_in(model)
        await host.impair(delay=50, expire=600)
        report = await host.repair()
        assert str(report) == (
            "repaired test1: cleared test1/eth1, test1/eth1 (in), timers cancelled 2"
        )
        assert model.rx.clean
        assert model.timers.alive() == []
        assert (await host.impairments()).entries == ()


def test_the_error_survives_a_process_boundary() -> None:
    import pickle

    record = HostRepairRecord(netdev="eth1", way=Way.OUT, failure="x")
    error = HostRepairError(HostRepairReport(host_id="test1", records=(record,)))
    back = pickle.loads(pickle.dumps(error))  # noqa: S301 - its own
    assert (str(back), back.report) == (str(error), error.report)
