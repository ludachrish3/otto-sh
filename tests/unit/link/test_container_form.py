"""``impairments``, ``impair``, ``impaired`` and ``repair`` of a container host."""

import asyncio
import contextlib
import copy
import functools
import re
import shlex
from collections.abc import Callable, Generator
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from otto.cli.host import host_app
from otto.errors import OttoError
from otto.host.connections import SessionEnds
from otto.host.docker_host import DockerContainerHost
from otto.host.impair_verbs import ImpairVerbs
from otto.link.hostio import (
    HostRepairError,
    ImpairmentRefusedError,
    ImpairmentRestoreError,
    LinkCommandFailedError,
    NetworkNotEnteredError,
)
from otto.link.impairer import register_impairer
from otto.link.netem import NetEmImpairer
from otto.link.params import LinkImpairer
from otto.link.receive import _WHOLE_LISTING, ALL_QDISCS_COMMAND
from otto.link.target import enter
from tests.conftest import active_context

from ._container_model import Bed, Container, Untouchable, run, while_it_waits
from ._link_shared import MARKED, UNMARKED, _warnings
from ._receive_model import ReceiveHost
from ._timer_host import VirtualClock, install_clock
from ._wired_host import CLIENT, SERVER, Wired, addresses, logged_in, runner

GONE = "is gone, because the container was restarted, removed or disconnected"


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    return install_clock(monkeypatch)


def _timers(bed: Bed) -> list[int]:
    return bed.docker.timers.alive()


####################
#  The same as on any other host
####################

STEPS: list[tuple[str, dict[str, Any]]] = [
    ("impair", {"delay": "50ms"}),
    ("impair", {"loss": 5}),
    ("impair", {"delay": "20ms", "jitter": "5ms", "direction": "out"}),
    ("repair", {"direction": "in"}),
    ("impair", {"delay": 0, "jitter": 0, "loss": 0}),
    ("impair", {"rate": "10mbit", "port": "80"}),
    ("impair", {"delay": "9ms", "port": "5000:5010", "proto": "udp", "side": "dst"}),
    ("impairments", {}),
    ("repair", {"port": "80"}),
    ("impair", {"delay": "9ms"}),
    ("repair", {}),
    ("repair", {}),
]
"""Impair and repair each way, with a merge, a clear, two ports, and one that is refused."""


LISTED = 1
"""The interfaces are listed after the first command, which asks docker."""


def _said(work: Any) -> str:
    try:
        return str(run(work))
    except (HostRepairError, ImpairmentRefusedError, LinkCommandFailedError) as e:
        return f"{type(e).__name__}: {e}"


@pytest.mark.parametrize("term", ["ssh", "telnet"])
@pytest.mark.parametrize("named", [{}, {"interface": "eth0"}, {"interface": "front"}], ids=str)
def test_a_container_and_a_host_do_the_same(named: dict[str, str], term: str) -> None:
    bed = Bed(fields={"term": term})
    model = ReceiveHost(id="test1", netdevs=["eth0"])
    host = logged_in(model, on="eth9", interfaces={"eth0": "192.168.1.5"})
    model.netdevs = ["eth0", "eth9"]
    for verb, options in STEPS:
        on = named if verb == "impair" or (named and verb == "repair") else {}
        said = _said(getattr(bed.host, verb)(**options, **on))
        said = said.replace("test1.store.web", "test1").replace("test1/front", "test1/eth0")
        expected = _said(getattr(host, verb)(**options, **({"interface": "eth0"} if on else {})))
        # A container keeps no expire timer, so its report counts none.
        assert said == expected.replace(", timers cancelled 0", "")
        inside = [cmd.replace("dev if2", "dev eth0") for cmd in bed.net.sudo_commands]
        assert inside == model.sudo_commands
        assert bed.net.qdisc == model.qdisc
    assert bed.net.is_clean
    assert bed.docker.untouched


def test_the_verbs_are_the_ones_of_a_unix_host() -> None:
    for verb in ("impairments", "impair", "impaired", "repair"):
        assert getattr(DockerContainerHost, verb) is getattr(ImpairVerbs, verb)


def test_everything_is_sent_through_one_entry_of_the_present_network() -> None:
    bed = Bed()
    run(bed.host.impair(delay="50ms"))
    sent = [cmd for cmd in bed.docker.commands if re.search(r"\b(tc|ip) ", cmd)]
    assert sent == [enter(file, cmd) for file, cmd in bed.docker.entered]
    assert {file for file, _text in bed.docker.entered} == {bed.net.file}


def test_two_networks_need_a_name() -> None:
    bed = Bed(("front", "back"))
    with pytest.raises(ImpairmentRefusedError, match="back, front; name one with -i"):
        run(bed.host.impair(delay="50ms"))
    run(bed.host.impair(delay="50ms", interface="back"))
    assert not bed.net.qdisc
    assert "netem" in bed.net.tree("eth1").qdisc
    assert "eth1  out" in str(run(bed.host.impairments()))
    assert "eth1" in str(run(bed.host.impairments(interface="back")))
    assert "no impairments" in str(run(bed.host.impairments(interface="front")))
    assert "cleared test1.store.web/eth1" in str(run(bed.host.repair(interface="back")))
    assert bed.net.is_clean


####################
#  No expiry
####################


def _no_expiry(host_id: str, repair: str = "") -> str:
    """The refusal of an expiry on *host_id*, which is the same for any host.

    *repair* is the repair of what was asked, the interface that the impair reports by default.
    """
    repair = repair or f"otto host {host_id} repair -i NAME"
    named = "" if "NAME" not in repair else ", where NAME is the interface that the impair reports,"
    return (
        f"refusing an expiry on {host_id}: {host_id} keeps no expire timer. "
        "Impair it inside an `async with` block of impaired() "
        "instead, which puts back what was there before when the block ends, or impair it "
        f"without an expiry and repair it with '{repair}'{named}"
    )


NO_EXPIRY = _no_expiry("test1.store.web")


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry run"])
@pytest.mark.parametrize("form", ["impair", "impaired"])
def test_an_expiry_is_refused_by_name_before_anything_is_sent(form: str, dry_run: bool) -> None:
    bed = Bed(cls=Untouchable)
    with active_context(dry_run=dry_run), pytest.raises(ImpairmentRefusedError) as refused:
        run(_by(form, bed, delay="50ms", expire=60))
    assert str(refused.value) == NO_EXPIRY


def test_without_an_expiry_a_block_and_an_impair_work_and_repair_clears() -> None:
    bed = Bed()

    def inside() -> None:
        assert "loss 5%" in bed.net.qdisc

    run(_block(bed, inside, loss=5))
    assert bed.net.is_clean
    run(bed.host.impair(delay="50ms"))
    assert "delay 50ms" in bed.net.qdisc
    assert "cleared test1.store.web/eth0" in str(run(bed.host.repair()))
    assert bed.net.is_clean
    assert bed.docker.untouched


def test_the_refusal_names_the_repair_of_what_was_asked() -> None:
    with pytest.raises(ImpairmentRefusedError) as refused:
        run(Bed(cls=Untouchable).host.impair(delay="50ms", expire=60, interface="front", port="80"))
    asked = "otto host test1.store.web repair -i front --port 80"
    assert str(refused.value) == _no_expiry("test1.store.web", asked)


class _ProjectHost(Wired):
    """A unix host of a project's, which keeps the name of a compose project for its own use."""

    compose_project = ""


def test_a_host_with_a_compose_project_of_its_own_is_impaired_as_any_host() -> None:
    """Only the fact that its interfaces are changed from its parent sends its commands there."""
    bed = Bed(cls=_ProjectHost, fields={"interfaces": {"eth1": "192.168.1.5"}})
    host = bed.parent
    host.ends = SessionEnds(server_address=SERVER, server_port=22, client_address=CLIENT)
    bed.docker.addr_text = addresses(eth0=SERVER, eth1="192.168.1.5")
    bed.docker.routes = {CLIENT: "eth0"}
    with active_context(dry_run=True):
        planned = str(run(host.impair(delay="20ms", interface="eth1")))
    assert "docker" not in planned
    run(host.impair(delay="20ms", interface="eth1"))
    assert "delay 20ms" in bed.docker.tree("eth1").qdisc
    assert "eth1  out: delay 20ms" in str(run(host.impairments()))
    assert "cleared test1/eth1" in str(run(host.repair(interface="eth1")))
    assert not bed.docker.tree("eth1").qdisc
    assert (bed.docker.asked_docker, bed.docker.entered) == ([], [])
    assert (host.compose_project, host._interfaces_changed_from_parent) == ("", False)
    assert bed.host._interfaces_changed_from_parent is True


def test_a_container_and_its_docker_host_with_timers_of_its_own_leave_each_other_alone() -> None:
    """A change in the container signals no timer of the docker host's; a repair of the docker
    host's own interfaces does not enter the container's network."""
    bed = Bed(fields={"interfaces": {"eth1": "192.168.1.5"}})
    bed.parent.ends = SessionEnds(server_address=SERVER, server_port=22, client_address=CLIENT)
    bed.docker.addr_text = addresses(eth0=SERVER, eth1="192.168.1.5")
    bed.docker.routes = {CLIENT: "eth0"}
    timers = bed.docker.timers
    run(bed.parent.impair(delay="20ms", interface="eth1", expire=600))
    groups, signals = timers.alive(), len(timers.signals)
    assert groups, "the premise: the docker host's own timers run"

    def inside() -> None:
        assert "loss 5%" in bed.net.qdisc

    run(bed.host.impair(delay="50ms"))
    run(_block(bed, inside, loss=5))
    run(bed.host.impairments())
    run(bed.host.repair())
    assert bed.net.is_clean
    assert (timers.alive(), len(timers.signals)) == (groups, signals)
    assert not [group for group in groups if timers.stopped(group)]

    run(bed.host.impair(delay="50ms"))
    tree, entered = bed.net.qdisc, len(bed.docker.entered)
    assert "timers cancelled 2" in str(run(bed.parent.repair()))
    assert timers.alive() == []
    assert bed.net.qdisc == tree
    assert len(bed.docker.entered) == entered


####################
#  Refusals
####################


def test_the_docker_host_has_to_be_marked_and_is_not_asked() -> None:
    bed = Bed(cls=Untouchable, fields={"netem_capable": False})
    calls: list[Callable[[], Any]] = [
        functools.partial(bed.host.impair, delay="50ms"),
        bed.host.repair,
        bed.host.impairments,
    ]
    for call in calls:
        with pytest.raises(ImpairmentRefusedError, match="'test1' is not marked netem_capable"):
            run(call())


@contextlib.contextmanager
def _registered(impairer: type[LinkImpairer]) -> Generator[dict[str, Any]]:
    """Register *impairer*, and give the fields of a docker host that has it."""
    from otto.link.impairer import IMPAIRERS

    register_impairer("limited", impairer)
    try:
        yield {"impairer": "limited", "valid_impairers": ["limited"]}
    finally:
        IMPAIRERS.unregister(name="limited")


def test_what_the_impairer_cannot_do_is_said_of_the_docker_host() -> None:
    class Limited(NetEmImpairer):
        supports_selectors = False
        supports_ingress = False

    with _registered(Limited) as fields:
        host = Bed(cls=Untouchable, fields=fields).host
        port = "host 'test1' of container 'test1.store.web' needs a selector-capable impairer"
        for call in (functools.partial(host.impair, delay="5ms"), host.repair):
            with pytest.raises(ImpairmentRefusedError, match=port):
                run(call(port="80"))
        with pytest.raises(ImpairmentRefusedError, match="impairer 'limited' of 'test1' can only"):
            run(host.impair(delay="5ms", direction="in"))


async def _by(form: str, bed: Bed, **options: Any) -> None:
    if form == "impair":
        await bed.host.impair(**options)
    else:
        async with bed.host.impaired(**options):
            pass


@pytest.mark.parametrize("name", ["if2", "ottoifb7", "net@1"])
def test_a_docker_network_can_have_the_name_of_any_device(name: str) -> None:
    bed = Bed(networks=("front", name))
    run(bed.host.impair(delay="50ms", interface=name))
    assert bed.net.rx.hooks == {"eth1": ["ottoifb3"]}
    assert "cleared test1.store.web/eth1" in str(run(bed.host.repair(interface=name)))
    assert bed.net.is_clean


def test_a_docker_network_with_the_name_of_an_interface_that_is_there() -> None:
    bed = Bed(networks=("front", "lo"))
    for verb in (functools.partial(bed.host.impair, delay="5ms"), bed.host.repair):
        with pytest.raises(ImpairmentRefusedError, match="name the interface with -i eth1"):
            run(verb(interface="lo"))


@pytest.mark.parametrize("name", ["if2", "lo", "ottoifb2"])
def test_a_reserved_name_that_is_no_docker_network_is_not_repaired(name: str) -> None:
    with pytest.raises((ImpairmentRefusedError, LinkCommandFailedError), match=repr(name)):
        run(Bed().host.repair(interface=name))


@pytest.mark.parametrize("verb", ["impair", "repair", "impairments"])
@pytest.mark.parametrize(
    ("mode", "said"),
    [("host", "use 'otto host test1 "), (f"container:{'a' * 64}", "in the network of container")],
)
def test_a_network_of_somebody_elses(verb: str, mode: str, said: str) -> None:
    bed = Bed()
    bed.one.mode = mode
    with pytest.raises(ImpairmentRefusedError, match=said):
        run(getattr(bed.host, verb)(**({"delay": "5ms"} if verb == "impair" else {})))
    assert bed.docker.entered == []
    assert bed.docker.untouched


@pytest.mark.parametrize("verb", ["impair", "repair", "impairments"])
def test_a_container_that_does_not_run_is_not_started(verb: str) -> None:
    bed = Bed()
    bed.docker.stop(bed.one)
    with pytest.raises(ImpairmentRefusedError, match=r"not running.*Bring its stack up"):
        run(getattr(bed.host, verb)(**({"delay": "5ms"} if verb == "impair" else {})))
    assert not [cmd for cmd in bed.docker.commands if "docker" in cmd and "docker ps" not in cmd]


def test_a_login_that_may_run_tc_and_not_nsenter() -> None:
    bed = Bed()
    bed.docker.refuses_entry = "Sorry, user vagrant is not allowed to execute 'nsenter' as root"
    with pytest.raises(NetworkNotEnteredError, match="login on test1 may not run nsenter as root"):
        run(bed.host.impair(delay="50ms"))
    assert bed.net.is_clean
    assert bed.docker.untouched


def test_a_device_with_the_name_of_an_index() -> None:
    bed = Bed()
    bed.net.plug("if2")
    with pytest.raises(ImpairmentRefusedError, match="interface called 'if2'"):
        run(bed.host.impair(delay="50ms"))
    assert bed.net.is_clean


def test_somebody_elses_qdisc_is_not_touched() -> None:
    bed = Bed()
    bed.net.qdisc = UNMARKED
    with pytest.raises(ImpairmentRefusedError) as refused:
        run(bed.host.impair(delay="50ms"))
    by_hand = f"'sudo nsenter --net={bed.net.file} tc qdisc show dev eth0' on test1"
    assert by_hand in str(refused.value)
    assert "earlier release" not in str(refused.value)
    assert bed.net.qdisc == UNMARKED


def test_replicas() -> None:
    bed = Bed()
    second = bed.docker.add("web", "front")
    with pytest.raises(ImpairmentRefusedError, match="has 2 replicas"):
        run(bed.host.impair(delay="50ms"))
    second.running = False
    run(bed.host.impair(delay="50ms", direction="out"))
    second.running = True
    listed = run(bed.host.impairments())
    assert str(listed) == "test1.store.web[111111111111]@eth0  out: delay 50ms"
    second.net.qdisc = bed.net.qdisc
    said = str(run(bed.host.repair()))
    assert "test1.store.web[111111111111]/eth0, test1.store.web[222222222222]/eth0" in said
    assert bed.net.is_clean
    assert second.net.is_clean


def test_what_one_replica_could_not_repair_says_which_replica() -> None:
    bed = Bed()
    second = bed.docker.add("web", "front")
    for one in (bed.one, second):
        one.net.qdisc = MARKED
    second.net.refused[ALL_QDISCS_COMMAND] = 1
    said = _said(bed.host.repair())
    failed = [line for line in said.splitlines()[1:] if "could not" in line]
    assert failed, said
    assert all("222222222222" in line for line in failed), said
    assert bed.net.is_clean


def test_what_one_replica_could_not_read_says_which_replica() -> None:
    bed = Bed()
    second = bed.docker.add("web", "front")
    for one in (bed.one, second):
        one.net.qdisc = MARKED
    second.net.refused[ALL_QDISCS_COMMAND] = 1
    listed = run(bed.host.impairments())
    assert listed.unread, "the premise: the second could not read part of it"
    assert all("222222222222" in line for line in listed.unread), listed.unread
    assert "111111111111" in str(listed)


def test_a_container_without_a_network() -> None:
    bed = Bed(networks=())
    with pytest.raises(ImpairmentRefusedError, match="in no docker network"):
        run(bed.host.impair(delay="50ms"))
    assert "no impairments" in str(run(bed.host.impairments()))
    assert "nothing of otto's" in str(run(bed.host.repair()))


def test_a_name_that_is_neither() -> None:
    bed = Bed()
    for verb in (functools.partial(bed.host.impair, delay="5ms"), bed.host.repair):
        with pytest.raises(LinkCommandFailedError, match="no interface 'nope'"):
            run(verb(interface="nope"))


def test_a_tree_of_ottos_with_a_strange_part_is_said_and_left() -> None:
    bed = Bed()
    run(bed.host.impair(delay="50ms", direction="out"))
    bed.net.qdisc += "qdisc fq_codel 8001: parent 6f74:1 limit 10240p\n"
    before = bed.net.qdisc
    listed = str(run(bed.host.impairments()))
    assert "left alone because something in it is not otto's" in listed
    said = str(run(bed.host.repair()))
    assert "left alone because" in said
    assert f"nsenter --net={bed.net.file} tc qdisc show dev eth0" in said
    assert bed.net.qdisc == before


####################
#  Dry run
####################


@pytest.mark.parametrize("interface", [None, "front"])
def test_a_dry_run_contacts_nobody(interface: str | None) -> None:
    bed = Bed(cls=Untouchable)
    with active_context(dry_run=True):
        planned = str(run(bed.host.impair(delay="50ms", interface=interface)))
        repaired = str(run(bed.host.repair(interface=interface)))
        assert "no command was sent" in str(run(bed.host.impairments()))
    for said in (planned, repaired):
        assert "interface not looked up" in said
        assert "timer" not in said, "a real run looks for none in a container"
        assert "`ps`" not in said
    assert "logs in" not in planned
    assert (interface or "<container netdev>") in planned


####################
#  One change at a time
####################


def test_docker_is_asked_once_and_in_the_turn() -> None:
    bed = Bed()

    async def both() -> None:
        await asyncio.gather(
            bed.host.impair(delay="50ms", direction="out"),
            bed.host.impair(loss=5, direction="out", interface="front"),
        )

    run(both())
    assert len(bed.docker.asked_docker) == 2
    first, second = [i for i, c in enumerate(bed.docker.commands) if "docker ps" in c]
    changes = [i for i, c in enumerate(bed.docker.commands) if "tc qdisc replace" in c]
    assert [first < at < second for at in changes] == [True, False]
    assert "delay 50ms" in bed.net.qdisc
    assert "loss 5%" in bed.net.qdisc


@pytest.mark.parametrize("verb", ["impair", "repair", "block"])
def test_a_restart_while_a_change_waits_for_its_turn(
    verb: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    bed = Bed()
    old = bed.net

    async def change() -> None:
        if verb == "impair":
            await bed.host.impair(loss=5)
        elif verb == "repair":
            await bed.host.repair()
        else:
            async with bed.host.impaired(loss=5):
                assert "loss 5%" in bed.net.qdisc

    def restart() -> None:
        bed.docker.restart(bed.one)
        if verb == "repair":
            _seed(bed.one)

    run(while_it_waits(monkeypatch, change, restart, bed.host))
    assert ("loss 5%" in bed.net.qdisc) is (verb == "impair")
    assert verb == "impair" or bed.net.is_clean
    assert old.is_clean
    assert bed.docker.untouched


####################
#  A network that goes away
####################


def _restart(bed: Bed) -> None:
    bed.docker.restart(bed.one)


def _reconnect(bed: Bed) -> None:
    bed.docker.reconnect(bed.one, "front")


def _seed(one: Container) -> str:
    """Impair the new interface, as somebody could, and return its tree."""
    tree = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 7ms\n"
    one.net.qdisc = tree
    return tree


def _count(options: dict[str, Any], *, first: dict[str, Any] | None = None) -> int:
    """Return how many commands the docker host gets for one impair, or for the repair of it."""
    bed = Bed()
    if first is not None:
        run(bed.host.impair(**first))
    before = bed.docker.timers.count
    run(bed.host.repair() if first is not None else bed.host.impair(**options))
    return bed.docker.timers.count - before


EVERY = [{"delay": "50ms"}, {"delay": "50ms", "port": "80"}]


@pytest.mark.parametrize("lose", [_restart, _reconnect])
@pytest.mark.parametrize("options", EVERY, ids=["whole", "port"])
def test_an_interface_that_goes_during_an_impair(
    options: dict[str, Any], lose: Callable[[Bed], None], caplog: pytest.LogCaptureFixture
) -> None:
    said = 0
    for nth in range(1, _count(options) + 1):
        bed, tree = Bed(), ""

        def act(bed: Bed = bed) -> None:
            nonlocal tree
            lose(bed)
            tree = _seed(bed.one)

        bed.after(nth, act)
        caplog.clear()
        failed = _said(bed.host.impair(**options))
        if failed.startswith("LinkCommandFailedError"):
            # Before the index is known, a new interface is not told from none.
            unnamed = nth <= LISTED and lose is _reconnect and "none has it" in failed
            assert GONE in failed or unnamed, (nth, failed)
            assert GONE not in caplog.text
            assert not bed.net.sudo_commands or lose is _reconnect
            said += 1
        assert bed.net.qdisc == tree, nth
        assert bed.docker.untouched
    assert said > 20


@pytest.mark.parametrize("lose", [_restart, _reconnect])
@pytest.mark.parametrize("options", EVERY, ids=["whole", "port"])
def test_an_interface_that_goes_during_a_repair(
    options: dict[str, Any], lose: Callable[[Bed], None]
) -> None:
    gone, looks = 0, 2
    """The second command lists the interfaces, after docker was asked."""
    for nth in range(1, _count({}, first=options) + 1):
        bed, tree = Bed(), ""
        run(bed.host.impair(**options))

        def act(bed: Bed = bed) -> None:
            nonlocal tree
            lose(bed)
            tree = _seed(bed.one)

        bed.after(nth, act)
        said = _said(bed.host.repair())
        assert "is gone" in said or "Error" not in said, (nth, said)
        gone += "is gone" in said
        # A new interface of the same network that is there when the repair looks is repaired.
        assert bed.net.qdisc == ("" if lose is _reconnect and nth < looks else tree), nth
        bed.net.qdisc = tree
        assert bed.docker.untouched
        # What is left of it, a second one ends.
        run(bed.host.repair(direction="in"))
        assert bed.net.qdisc == tree
        run(bed.host.repair())
        assert bed.net.qdisc == ""
    assert gone > 5


def test_an_interface_that_goes_during_a_repair_of_what_it_receives_says_what_is_left() -> None:
    """A container keeps no expire timer, so its report speaks of none."""
    said_gone = 0
    for nth in range(1, _count({}, first={"delay": "50ms", "direction": "in"}) + 1):
        bed = Bed()
        run(bed.host.impair(delay="50ms", direction="in"))
        bed.after(
            nth, lambda bed=bed: bed.net.unplug("eth0") if "eth0" in bed.net.netdevs else None
        )
        said = _said(bed.host.repair(direction="in"))
        assert "timer" not in said, (nth, said)
        if "disappeared" in said:
            said_gone += 1
            assert "otto's device for what it received can be left" in said, (nth, said)
            assert "'otto host test1.store.web repair' removes it" in said, (nth, said)
    assert said_gone, "the premise: the interface went during a clear"


@pytest.mark.parametrize("verb", ["repair", "impairments"])
def test_a_listing_that_failed_says_so_when_an_interface_goes_meanwhile(verb: str) -> None:
    """Only the network itself going replaces what a listing of the whole host could not read."""
    judged = 0
    for nth in range(1, 12):
        bed = Bed(("front", "back"))
        run(bed.host.impair(delay="50ms", interface="front", direction="in"))
        bed.net.refused[ALL_QDISCS_COMMAND] = 1

        def disconnect(bed: Bed = bed) -> None:
            if "eth1" in bed.net.netdevs:
                bed.net.unplug("eth1")

        bed.after(nth, disconnect)
        said = _said(getattr(bed.host, verb)())
        assert "could not say which interfaces send through a tree" in said, (nth, said)
        assert "eth1" not in said, (nth, said)
        judged += "eth1" not in bed.net.netdevs
    assert judged > 5, "the premise: the other interface went during most of them"


def test_a_repair_that_fails_says_so_when_another_interface_goes_meanwhile() -> None:
    """The interface whose change failed is judged; another that went away does not replace it."""
    rejected, judged = "tc qdisc del dev if2 root", 0
    for nth in range(1, 11):
        bed = Bed(("front", "back"))
        run(bed.host.impair(delay="50ms", interface="front", direction="out"))
        bed.net.broken = rejected

        def disconnect(bed: Bed = bed) -> None:
            if "eth1" in bed.net.netdevs:
                bed.net.unplug("eth1")

        bed.after(nth, disconnect)
        said = _said(bed.host.repair(interface="front", direction="out"))
        assert f"'{rejected}' did not succeed" in said, (nth, said)
        assert "eth1" not in said, (nth, said)
        judged += "eth1" not in bed.net.netdevs
    assert judged == 10, "the premise: the other interface went in every round"


@pytest.mark.parametrize("options", EVERY, ids=["whole", "port"])
def test_docker_that_cannot_say_is_not_gone(
    options: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    unknown = 0
    for nth in range(2, _count(options) + 1):
        bed = Bed()

        def act(bed: Bed = bed) -> None:
            _restart(bed)
            bed.docker.docker_says = "Cannot connect to the Docker daemon"

        bed.after(nth, act)
        caplog.clear()
        failed = _said(bed.host.impair(**options))
        if failed.startswith("LinkCommandFailedError"):
            assert GONE not in f"{failed}{caplog.text}"
            unknown += "otto does not know what is there now" in caplog.text
        assert bed.net.is_clean
        assert bed.docker.untouched
    assert unknown > 5


####################
#  A block
####################


async def _block(bed: Bed, body: Callable[[], object], **options: Any) -> None:
    async with bed.host.impaired(**options):
        body()


def _nothing() -> None:
    pass


@pytest.mark.parametrize("options", [{}, {"port": "80"}], ids=["whole", "port"])
def test_a_block_puts_back_what_was_there(options: dict[str, Any]) -> None:
    bed = Bed()
    run(bed.host.impair(delay="50ms", **options))
    before = (bed.net.qdisc, bed.net.filters)

    def inside() -> None:
        assert "loss 5%" in bed.net.qdisc

    run(_block(bed, inside, loss=5, **options))
    assert (bed.net.qdisc, bed.net.filters) == before
    assert bed.docker.untouched


def test_blocks_nest_and_docker_is_asked_at_each_entry_only() -> None:
    bed = Bed()

    async def nested() -> None:
        async with bed.host.impaired(delay="50ms"):
            outer = bed.net.qdisc
            async with bed.host.impaired(loss=5):
                assert "loss 5%" in bed.net.qdisc
            assert bed.net.qdisc == outer

    run(nested())
    assert bed.net.is_clean
    assert len(bed.docker.asked_docker) == 2


class _BodyError(Exception):
    pass


@pytest.mark.parametrize("raises", [False, True])
@pytest.mark.parametrize("lose", [_restart, _reconnect])
def test_a_body_that_loses_the_interface(
    lose: Callable[[Bed], None], raises: bool, caplog: pytest.LogCaptureFixture
) -> None:
    bed = Bed()
    run(bed.host.impair(delay="50ms"))

    def body() -> None:
        lose(bed)
        if raises:
            raise _BodyError

    if raises:
        with pytest.raises(_BodyError):
            run(_block(bed, body, loss=5))
    else:
        run(_block(bed, body, loss=5))
    [said] = _warnings(caplog)
    assert said.count(GONE) == 1
    assert "'otto host test1.store.web repair' removes it" in said, "otto's device can be left"
    assert bed.net.qdisc == ""
    assert bed.net.rx.hooks == {}
    assert bed.docker.untouched


@pytest.mark.parametrize("lose", [_restart, _reconnect])
@pytest.mark.parametrize("first", [False, True], ids=["clean", "impaired before"])
def test_an_interface_that_goes_anywhere_in_a_block(
    lose: Callable[[Bed], None], first: bool, caplog: pytest.LogCaptureFixture
) -> None:
    def bed_of() -> Bed:
        bed = Bed()
        if first:
            run(bed.host.impair(delay="50ms"))
        return bed

    whole = bed_of()
    before = whole.docker.timers.count
    run(_block(whole, _nothing, loss=5))
    for nth in range(1, whole.docker.timers.count - before + 1):
        bed, tree = bed_of(), ""

        def act(bed: Bed = bed) -> None:
            nonlocal tree
            lose(bed)
            tree = _seed(bed.one)

        bed.after(nth, act)
        caplog.clear()
        raised = ""
        try:
            run(_block(bed, _nothing, loss=5))
        except LinkCommandFailedError as e:
            raised = str(e)
        if nth <= LISTED and lose is _reconnect:
            assert "none has it" in raised
            continue
        said = [*_warnings(caplog), *([raised] if raised else [])]
        assert all(GONE in one for one in said), (nth, said)
        assert "".join(said).count(GONE) <= 1, (nth, said)
        assert bed.net.qdisc == tree, nth
        assert bed.docker.untouched


def test_a_block_that_cannot_ask_says_that_it_does_not_know() -> None:
    bed = Bed()

    def body() -> None:
        bed.docker.restart(bed.one)
        bed.docker.docker_says = "Cannot connect to the Docker daemon"

    with pytest.raises(LinkCommandFailedError.__mro__[1], match="otto does not know") as error:
        run(_block(bed, body, loss=5))
    assert GONE not in str(error.value)
    assert bed.net.is_clean


def _all_there(bed: Bed) -> object:
    """Return a copy of the trees and the hooks."""
    trees = {name: tree for name, tree in bed.net.trees.items() if tree.qdisc}
    tree = (bed.net.qdisc, bed.net.filters)
    return copy.deepcopy((trees, tree, bed.net.rx.hooks))


def _to_the_index(bed: Bed, since: int) -> list[str]:
    """Return the commands from *since* on that go to whatever is called like the index of eth0."""
    return [cmd for cmd in bed.docker.commands[since:] if re.search(r"\btc .*\bdev if2\b", cmd)]


_WAYS = [{"direction": "in"}, {"direction": "out"}, {}]


@pytest.mark.parametrize("options", _WAYS, ids=["in", "out", "both"])
@pytest.mark.parametrize("port", [None, "80"])
@pytest.mark.parametrize("altname", [False, True])
def test_repair_leaves_an_interface_that_no_command_reaches(
    options: dict[str, Any], port: str | None, altname: bool
) -> None:
    bed = Bed()
    run(bed.host.impair(delay="50ms", port=port, **options))
    bed.net.plug("other" if altname else "if2")
    if altname:
        bed.net.altnames["if2"] = "other"
    there = _all_there(bed)
    since = len(bed.docker.commands)
    with pytest.raises(LinkCommandFailedError, match="another interface called 'if2'") as failed:
        run(bed.host.repair())
    assert str(failed.value).count("another interface called") == 1
    with pytest.raises(LinkCommandFailedError, match="another interface called 'if2'"):
        run(bed.host.repair(interface="eth0", port=port, **options))
    assert not _to_the_index(bed, since)
    assert _all_there(bed) == there


def test_a_device_named_like_the_index_that_comes_during_a_block() -> None:
    bed = Bed()
    since = 0

    def plug() -> None:
        nonlocal since
        bed.net.plug("if2")
        since = len(bed.docker.commands)

    with pytest.raises(ImpairmentRestoreError, match="another interface called 'if2'"):
        run(_block(bed, plug, delay="50ms", direction="in"))
    assert not _to_the_index(bed, since)
    assert bed.net.tree("ottoifb2").qdisc
    assert bed.net.rx.hooks == {"eth0": ["ottoifb2"]}
    bed.net.unplug("if2")
    run(bed.host.repair())
    assert bed.net.is_clean


@pytest.mark.parametrize(
    "change",
    [
        lambda bed, **options: bed.host.impair(**options),
        lambda bed, **options: _block(bed, _nothing, **options),
    ],
    ids=["impair", "block"],
)
def test_a_device_named_like_the_index_that_comes_during_an_impair(
    change: Callable[..., Any],
) -> None:
    """From the next listing on nothing goes to it, and what was not made yet is not made."""
    whole = Bed()
    run(change(whole, delay="50ms", direction="in"))
    made = next(n for n, cmd in enumerate(whole.docker.commands) if "tc filter add dev if2" in cmd)
    listings = [
        n for n, cmd in enumerate(whole.docker.commands[: made + 4], 1) if "ip -o link show" in cmd
    ]
    for nth in listings[1:]:
        bed = Bed()
        bed.after(nth - 1, lambda bed=bed: bed.net.plug("if2"))
        with pytest.raises((LinkCommandFailedError, ImpairmentRefusedError), match="'if2'"):
            run(change(bed, delay="50ms", direction="in"))
        assert not _to_the_index(bed, nth), nth
        assert not bed.net.tree("if2").qdisc
        bed.net.unplug("if2")
        run(bed.host.repair())
        assert bed.net.is_clean


async def _blocked_out(bed: Bed, **options: Any) -> None:
    with contextlib.suppress(ZeroDivisionError):
        async with bed.host.impaired(**options):
            raise ZeroDivisionError


@pytest.mark.parametrize("options", _WAYS, ids=["in", "out", "both"])
@pytest.mark.parametrize("before", [False, True], ids=["clean", "impaired"])
@pytest.mark.parametrize("stays", [False, True], ids=["one-listing", "stays"])
@pytest.mark.parametrize("form", ["impair", "block", "repair"])
def test_no_command_goes_to_an_ambiguous_index_after_any_listing_showed_it(
    options: dict[str, Any], before: bool, stays: bool, form: str
) -> None:
    """Whichever listing of a change shows it: a trial's, a read-back's, or one after a failure.

    It counts for both ways, for what is put back and for the end of a block, also when no later
    listing has it any more.
    """

    def start() -> Bed:
        bed = Bed()
        if before or form == "repair":
            run(bed.host.impair(delay="9ms", **options))
        return bed

    def change(bed: Bed) -> Any:
        if form == "repair":
            return bed.host.repair(interface="eth0", **options)
        return (bed.host.impair if form == "impair" else functools.partial(_blocked_out, bed))(
            delay="50ms", **options
        )

    whole = start()
    first = len(whole.docker.commands)
    run(change(whole))
    listings = [
        nth
        for nth, cmd in enumerate(whole.docker.commands[first:], 1)
        if "ip -o link show" in cmd and "show dev" not in cmd
    ]
    assert listings
    for nth in listings:
        bed = start()
        bed.after(nth - 1, lambda bed=bed: bed.net.plug("if2"))
        if not stays:
            bed.after(nth, lambda bed=bed: bed.net.unplug("if2"))
        with contextlib.suppress(OttoError):
            run(change(bed))
        assert not _to_the_index(bed, first + nth), nth
        if stays:
            assert not bed.net.tree("if2").qdisc
            bed.net.unplug("if2")
        run(bed.host.repair())
        assert bed.net.is_clean


@pytest.mark.parametrize("whole", [True, False])
def test_a_listing_after_a_failure_counts_for_what_is_put_back(whole: bool) -> None:
    """Whether the interface is gone is asked before anything is put back, and lists them all.

    One that was cut off, and so answers nothing, still shows what it has.
    """
    bed = Bed()
    asked = bed.net.ask
    since = 0

    def ask(text: str) -> Any:
        nonlocal since
        if text.startswith("tc qdisc replace dev if2"):
            bed.net.fail_nth = bed.net.changes + 1
        if text == _WHOLE_LISTING and not since:
            bed.net.plug("if2")
            since = len(bed.docker.commands)
            answer = asked(text)
            cut = answer.output[: answer.output.index("if2") + len("if2@if9: <BROAD")]
            return answer if whole else replace(answer, output=cut)
        return asked(text)

    bed.net.ask = ask  # type: ignore[method-assign]
    with pytest.raises(LinkCommandFailedError):
        run(bed.host.impair(delay="50ms"))
    assert since
    assert not _to_the_index(bed, since)


def test_the_command_texts_quote_what_they_name() -> None:
    bed = Bed()
    run(bed.host.impair(delay="50ms"))
    since = len(bed.docker.commands)
    run(bed.host.impairments())
    entries = [cmd for cmd in bed.docker.commands[since:] if cmd.startswith("nsenter")]
    assert len(entries) > 2
    assert {len(shlex.split(cmd)) for cmd in entries} == {5}


####################
#  The command line
####################


def _cli(bed: Bed, *args: str, exits: int = 0) -> str:
    with (
        active_context(),
        patch("otto.fleet.get_host", return_value=bed.host),
        patch("otto.cli.expose.host_class_for_id", return_value=DockerContainerHost),
    ):
        result = runner.invoke(host_app, ["test1.store.web", *args])
    assert result.exit_code == exits, result.output
    return result.output


def test_the_verbs_on_the_command_line() -> None:
    bed = Bed()
    said = _cli(bed, "impair", "--delay", "50ms", "-i", "front", "--direction", "out")
    assert "impaired test1.store.web/eth0  out: delay 50ms" in said
    assert "test1.store.web@eth0  out: delay 50ms" in _cli(bed, "impairments")
    assert "cleared test1.store.web/eth0" in _cli(bed, "repair")
    assert bed.net.is_clean
    sent = len(bed.docker.commands)
    refused = _cli(bed, "impair", "--delay", "50ms", "--expire", "300", exits=1)
    assert " ".join(refused.split()) == NO_EXPIRY
    assert len(bed.docker.commands) == sent
    bed.docker.stop(bed.one)
    assert "is not running" in _cli(bed, "impair", "--delay", "50ms", exits=1)


def test_the_help_speaks_of_docker_networks() -> None:
    for verb in ("impair", "repair", "impairments"):
        shown = _cli(Bed(), verb, "--help").replace("│", " ")
        assert "docker network" in " ".join(shown.split())
