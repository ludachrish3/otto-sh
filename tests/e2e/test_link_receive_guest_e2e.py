"""Impair a guest on the interface otto logs in through, and keep the guest.

The guest is ``ubu2404``, an Ubuntu 24.04 QEMU guest behind ``test4``. The
test links the two over the guest's management network, with the guest as the
only marked end, and loses everything the guest receives there. otto's own
login traffic is exempt, so the open session, a new login and the repair still
work while a ping from ``test4`` is lost. A second test puts a small delay on
what the guest sends and receives there, and has the guest list both by itself.
Others do it without a link: the guest finds that interface by itself, impairs
both ways, and is repaired by itself or by its own timers.
A last group uses the guest's data interface, which otto does not log in through:
an expire timer comes due there after somebody else put a qdisc in the place of
the impairment, and has to leave that one alone.

The guest is one end of a point to point network, so nothing but ``test4`` is
cut off from it. The file is in the guest's xdist group, so no other test of
that group talks to the guest at the same time.

Safety: before anything is impaired the guest gets a timer of its own for each
way the test impairs (``tests/_fixtures/guard_safety.py``). It takes the
impairment away whatever otto does, and is cancelled once the repair is seen to
have worked.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest

from otto.host.daemon import short_launch_command
from otto.host.factory import create_host_from_dict
from otto.host.host import exec_own
from otto.labs.loader import Lab
from otto.lifecycle import compensate, held_cancellation
from otto.link import (
    ImpairmentParams,
    Link,
    LinkCommandFailedError,
    LinkEndpoint,
    NetEmImpairer,
    Selector,
    Way,
    impair_link,
    manage,
    repair_link,
)
from otto.link.params import FIRST_SELECTOR_BAND
from otto.link.receive import (
    filter_command,
    qdisc_command,
    read_receive_side,
)
from otto.link.sentinel import IMPAIR_PS_COMMAND, parse_impair_ps
from otto.link.site import Site
from otto.link.sitecore import WHOLE_CLEAR, clear_of
from otto.link.timers import HeldTimer, identify_timers
from otto.logger.mode import LogMode
from otto.utils import wait_for_async
from tests._fixtures import guard_safety
from tests._fixtures.labdata import element_for, host_data
from tests.conftest import NETCAT_GUEST_GROUP

_TEST_BOUND_S = 300
"""Where a test here is ended, whatever it does."""

pytestmark = [
    pytest.mark.integration,
    pytest.mark.bed_guests,
    pytest.mark.hops,
    pytest.mark.timeout(_TEST_BOUND_S),
    pytest.mark.xdist_group(NETCAT_GUEST_GROUP),
]

_HOP = "test4"
_GUEST = "ubu2404"
_NETDEV = "eth1"
_LOGIN_PORT = 22
_HOP_TAP = "ubeth-mgmt"
_DATA_NETDEV = "eth2"
_DATA_TAP = "ubeth-data"
_DATA_LINK_ID = "guest-data"
_SOMEBODYS = "tbf rate 1mbit burst 10kb latency 50ms"
"""The qdisc somebody else puts there."""
_SOMEBODYS_ROOT = "qdisc tbf 8002: root"
"""How ``tc qdisc show`` begins with it."""
_LINK_ID = "guest-management"
_EXPIRE_S = 60
_SHORT_EXPIRE_S = 30
"""Long enough to replace the impairment before the timer comes due. The test checks that."""
_CMD_TIMEOUT = 30.0
_FRESH_LOGIN_BOUND = 60.0
"""A new login through the hop and one ``sudo tc`` must finish inside this on the emulated guest."""


@contextlib.asynccontextmanager
async def _hosts() -> AsyncIterator[tuple[Lab, Any, Any]]:
    """A lab of the hop and the guest, both with sessions of their own; closed on exit."""
    lab = Lab(name="chaos")
    hop, guest = (
        create_host_from_dict(host_data(name), lab_name=lab.name, element=element_for(name))
        for name in (_HOP, _GUEST)
    )
    lab.add_host(hop)
    lab.add_host(guest)
    try:
        yield lab, hop, guest
    finally:
        # The guest first: its connection runs through the hop's.
        for host in (guest, hop):
            with contextlib.suppress(Exception):
                await host.close()


async def _run(host: Any, cmd: str, *, sudo: bool = False) -> Any:
    return await exec_own(host, cmd, sudo=sudo, timeout=_CMD_TIMEOUT, log=LogMode.QUIET)


@contextlib.asynccontextmanager
async def _guest_link(*, sends: bool = False) -> AsyncIterator[tuple[Lab, Any, Any]]:
    """The hop and the guest with a link over the guest's management network.

    The guest is the only marked end. On exit the link is repaired, and the
    guest holds no redirect, no device, no timer of otto's and no safety timer.
    A test that impairs what the guest sends says so with *sends*, and gets the
    safety timer for that as well.
    """
    async with _hosts() as (lab, hop, guest):
        hop.netem_capable = False
        lab.links.append(
            Link(
                a=LinkEndpoint(host=guest.id, interface=_NETDEV, ip=guest.ip),
                b=LinkEndpoint(host=hop.id, interface=_HOP_TAP),
                name=_LINK_ID,
            )
        )
        async with guard_safety.kept_safe(
            guest,
            _NETDEV,
            _TEST_BOUND_S,
            lambda: repair_link(lab, ident=_LINK_ID),
            sends=sends,
        ):
            yield lab, hop, guest


@contextlib.asynccontextmanager
async def _guest_alone() -> AsyncIterator[tuple[Any, Any]]:
    """The hop and the guest without a link, both ways of the guest's interface kept safe.

    The guest declares no interface here, so otto finds the one by its own session.
    The safety timers are for a fixed one, so the guest's addresses have to say
    first that it is the same.
    """
    async with _hosts() as (_lab, hop, guest):
        found = await guard_safety.netdev_of(guest)
        assert found == _NETDEV, f"otto reaches {guest.id} on {found}, and not on {_NETDEV}"
        guest.interfaces = {}
        async with guard_safety.kept_safe(guest, _NETDEV, _TEST_BOUND_S, guest.repair):
            yield hop, guest


@contextlib.asynccontextmanager
async def _data_link() -> AsyncIterator[tuple[Lab, Any]]:
    """The guest with a link over its data interface, and a safety timer for what it sends there.

    On exit the test's own qdisc goes by its handle, the link is repaired, and
    the safety timer is cancelled once the interface was seen clean. Otherwise
    that timer stays, and ends by itself.
    """
    async with _hosts() as (lab, hop, guest):
        hop.netem_capable = False
        lab.links.append(
            Link(
                a=LinkEndpoint(host=guest.id, interface=_DATA_NETDEV),
                b=LinkEndpoint(host=hop.id, interface=_DATA_TAP),
                name=_DATA_LINK_ID,
            )
        )
        await guard_safety.refuse_old(guest, _DATA_NETDEV, guard_safety.ROOT)
        await guard_safety.assert_sends_unimpaired(guest, _DATA_NETDEV)
        assert await guard_safety.expire_timers(guest) == [], "not clean to begin"
        armed = False

        async def clean_up() -> None:
            if armed:
                shown = await _run(guest, qdisc_command(_DATA_NETDEV))
                if _SOMEBODYS_ROOT in shown.output:
                    await _run(guest, f"tc qdisc del dev {_DATA_NETDEV} root", sudo=True)
                await repair_link(lab, ident=_DATA_LINK_ID)
                await guard_safety.assert_sends_unimpaired(guest, _DATA_NETDEV)
                assert await guard_safety.expire_timers(guest) == []
            await guard_safety.cancel(guest, _DATA_NETDEV, guard_safety.ROOT)

        what = f"the clean-up of {guest.id}/{_DATA_NETDEV}"
        try:
            await guard_safety.arm(guest, _DATA_NETDEV, _TEST_BOUND_S)
            armed = True
            yield lab, guest
        except BaseException as exc:
            await compensate(
                clean_up(), deadline=_TEST_BOUND_S, what=what, held=held_cancellation(exc)
            )
            raise
        await compensate(clean_up(), deadline=_TEST_BOUND_S, what=what)


async def _fresh_login() -> None:
    """A new session on the guest, through a new one on the hop, runs one ``sudo tc``."""
    async with _hosts() as (_lab, _hop, guest):
        shown = await _run(guest, f"tc qdisc show dev {_NETDEV}", sudo=True)
        assert shown.is_ok, f"a new login to the guest could not run sudo tc: {shown!r}"


async def _is_answered(hop: Any, guest: Any) -> bool:
    """Whether *guest* answers a ping of *hop*; ``False`` only when every packet was lost."""
    pinged = await _run(hop, f"ping -c 3 -W 1 {guest.ip}")
    assert pinged.is_ok or "100% packet loss" in pinged.output, repr(pinged)
    return pinged.is_ok


@pytest.mark.asyncio
async def test_a_guest_that_loses_all_it_receives_keeps_ottos_login() -> None:
    """100% loss on what the guest receives: otto stays logged in, everyone else is cut off."""
    async with _guest_link() as (lab, hop, guest):
        assert await _is_answered(hop, guest), "the guest does not answer before the test"

        report = await impair_link(
            lab,
            ident=_LINK_ID,
            params=ImpairmentParams(loss_pct=100.0),
            from_host=hop.id,
            expire=_EXPIRE_S,
        )
        (applied,) = report.applied
        assert applied.placement.describe() == f"{guest.id}/{_NETDEV} (in)"
        assert "TCP destination port 22" in applied.exempt, applied.exempt

        assert (await _run(guest, "true")).is_ok, "the open session stopped working"
        await asyncio.wait_for(_fresh_login(), timeout=_FRESH_LOGIN_BOUND)
        assert not await _is_answered(hop, guest)

        repaired = await repair_link(lab, ident=_LINK_ID)
        assert [p.describe() for p in repaired.cleared] == [f"{guest.id}/{_NETDEV} (in)"]
        assert await _is_answered(hop, guest), "the guest does not answer after the repair"


async def _assert_as_before(hop: Any, guest: Any) -> None:
    """Nothing of otto's is on the guest any more, and it answers."""
    await guard_safety.assert_unimpaired(guest, _NETDEV)
    assert await _is_answered(hop, guest), "the guest does not answer"


@pytest.mark.asyncio
async def test_a_guest_impaired_by_itself_keeps_ottos_login() -> None:
    """100% loss both ways, with no link and no interface declared, and otto stays logged in.

    The timers come due long after the test has ended, so it is the repair that clears.
    """
    async with _guest_alone() as (hop, guest):
        assert await _is_answered(hop, guest), "the guest does not answer before the test"
        report = await guest.impair(loss=100, expire=_TEST_BOUND_S)
        assert [(e.netdev, e.way, e.timer_seen) for e in report.applied] == [
            (_NETDEV, Way.OUT, True),
            (_NETDEV, Way.IN, True),
        ]
        out, into = report.applied
        assert "TCP source port 22" in out.exempt, out.exempt
        assert "TCP destination port 22" in into.exempt, into.exempt

        assert (await _run(guest, "true")).is_ok, "the open session stopped working"
        await asyncio.wait_for(_fresh_login(), timeout=_FRESH_LOGIN_BOUND)
        assert not await _is_answered(hop, guest)
        await guard_safety.assert_loses_all_but_logins(guest, _NETDEV, _LOGIN_PORT)

        repaired = await guest.repair()
        assert [(r.netdev, r.way, r.cleared, r.timers_cancelled) for r in repaired.records] == [
            (_NETDEV, Way.OUT, True, 1),
            (_NETDEV, Way.IN, True, 1),
        ]
        await _assert_as_before(hop, guest)


@pytest.mark.asyncio
async def test_a_guest_heals_by_its_own_timers() -> None:
    """The same, and nobody repairs it: both expire timers clear what they are for."""
    async with _guest_alone() as (hop, guest):
        report = await guest.impair(loss=100, expire=_EXPIRE_S)
        assert [(e.netdev, e.way, e.timer_seen) for e in report.applied] == [
            (_NETDEV, Way.OUT, True),
            (_NETDEV, Way.IN, True),
        ]
        await guard_safety.assert_loses_all_but_logins(guest, _NETDEV, _LOGIN_PORT)
        assert not await _is_answered(hop, guest)

        async def is_healed() -> bool:
            return await guard_safety.expire_timers(guest) == []

        await wait_for_async(
            is_healed,
            2 * _EXPIRE_S,
            interval=1.0,
            on_timeout=f"the expire timers on {guest.id} did not end",
        )
        await _assert_as_before(hop, guest)


@pytest.mark.asyncio
async def test_the_host_clears_what_a_link_placed_and_the_other_way_round() -> None:
    """One port that nothing uses, impaired by one form and repaired by the other."""
    port = Selector(port=5201, proto="tcp")
    named: dict[str, Any] = {"interface": _NETDEV, "port": port.port, "proto": port.proto}
    async with _guest_link(sends=True) as (lab, hop, guest):
        await impair_link(
            lab,
            ident=_LINK_ID,
            params=ImpairmentParams(delay_ms=20.0),
            selector=port,
            expire=_TEST_BOUND_S,
        )
        by_host = await guest.repair(**named)
        assert [(r.way, r.cleared, r.timers_cancelled) for r in by_host.records] == [
            (Way.OUT, True, 1),
            (Way.IN, True, 1),
        ]
        await _assert_as_before(hop, guest)

        await guest.impair(delay=20, expire=_TEST_BOUND_S, **named)
        by_link = await repair_link(lab, ident=_LINK_ID, selector=port)
        assert (len(by_link.cleared), by_link.timers_cancelled) == (2, 2)
        await _assert_as_before(hop, guest)

        with pytest.raises(LinkCommandFailedError, match="there is no interface 'ottonone0'"):
            await guest.repair(interface="ottonone0")


@pytest.mark.asyncio
async def test_a_guest_lists_what_a_link_impairs_on_it() -> None:
    """``host.impairments()`` finds both ways by otto's marks, as ``tc`` shows them.

    What the guest sends is delayed on one port that nothing uses.
    """
    port = Selector(port=5201, proto="tcp")
    sent, received = ImpairmentParams(delay_ms=50.0), ImpairmentParams(delay_ms=30.0)
    async with _guest_link(sends=True) as (lab, hop, guest):
        await impair_link(
            lab,
            ident=_LINK_ID,
            params=sent,
            selector=port,
            from_host=guest.id,
            expire=_TEST_BOUND_S,
        )
        await impair_link(lab, ident=_LINK_ID, params=received, from_host=hop.id)

        report = await guest.impairments()
        assert report.unread == ()
        assert [(e.netdev, e.way, e.selector, e.params, e.timer_seen) for e in report.entries] == [
            (_NETDEV, Way.OUT, port, sent, True),
            (_NETDEV, Way.IN, None, received, False),
        ]
        out, into = report.entries
        assert "TCP source port 22" in out.exempt, out.exempt
        assert "TCP destination port 22" in into.exempt, into.exempt
        assert (await guest.impairments(interface="lo")).entries == ()

        device = (await read_receive_side(guest, _NETDEV)).device
        for netdev, delay in ((_NETDEV, "delay 50ms"), (device, "delay 30ms")):
            shown = (await _run(guest, qdisc_command(netdev))).output
            assert shown.count("netem") == 1, shown
            assert delay in shown, shown
        filters = (await _run(guest, filter_command(_NETDEV, "1:"))).output
        assert f"{port.port:08x}/0000ffff" in filters, filters

        await repair_link(lab, ident=_LINK_ID)
        after = await guest.impairments()
        assert (after.entries, after.unread) == ((), ())


@pytest.mark.asyncio
async def test_a_device_that_stays_passes_on_what_the_guest_receives() -> None:
    """A repair beside somebody's filter keeps otto's device, and the guest goes on receiving.

    The filter stands beside otto's redirect, so everything still goes through
    the device, which has no impairment any more.
    """
    somebodys = f"dev {_NETDEV} parent ffff: protocol ip pref 99"
    async with _guest_link() as (lab, hop, guest):
        ping = f"ping -c 3 -W 1 {guest.ip}"
        await impair_link(
            lab,
            ident=_LINK_ID,
            params=ImpairmentParams(loss_pct=100.0),
            from_host=hop.id,
            expire=_TEST_BOUND_S,
        )
        assert "100% packet loss" in (await _run(hop, ping)).output
        device = (await read_receive_side(guest, _NETDEV)).device
        passed = f"cat /sys/class/net/{device}/statistics/rx_packets"

        added = await _run(
            guest, f"tc filter add {somebodys} u32 match ip dport 9 0xffff action ok", sudo=True
        )
        assert added.is_ok, repr(added)
        try:
            repaired = await repair_link(lab, ident=_LINK_ID)
            assert [p.describe() for p in repaired.cleared] == [f"{guest.id}/{_NETDEV} (in)"]
            shown = await _run(guest, qdisc_command(device))
            assert shown.is_ok, repr(shown)
            assert "netem" not in shown.output, shown.output

            before = int((await _run(guest, passed)).output)
            assert (await _run(hop, ping)).is_ok, "the guest does not answer after the repair"
            after = int((await _run(guest, passed)).output)
            assert after >= before + 3, f"{device} did not pass the pings on: {before} -> {after}"
        finally:
            removed = await _run(guest, f"tc filter del {somebodys}", sudo=True)
        assert removed.is_ok, repr(removed)


_ONE_OR_ALL = pytest.mark.parametrize(
    "port", [None, Selector(port=5201, proto="tcp")], ids=["whole", "one port"]
)


async def _both_ways(guest: Any, port: Selector | None) -> list[ImpairmentParams]:
    """What *port*, or the whole interface, has: of what is sent, then of what is received."""
    found = await guest.impairments(interface=_NETDEV)
    assert found.unread == ()
    assert [(e.way, e.selector) for e in found.entries] == [(Way.OUT, port), (Way.IN, port)]
    params = [entry.params for entry in found.entries]
    assert all(params), found
    return params


def _at(port: Selector | None) -> dict[str, Any]:
    return {} if port is None else {"port": port.port, "proto": port.proto}


@pytest.mark.asyncio
@_ONE_OR_ALL
async def test_what_the_kernel_keeps_is_cleared(port: Selector | None) -> None:
    """A rate, a corruption and a reordering go with a 0, one at a time, and the delay stays.

    The kernel keeps each of them over a ``tc qdisc replace`` that does not name it.
    """
    async with _guest_alone() as (hop, guest):
        at, delay = _at(port), ImpairmentParams(delay_ms=20.0)
        for name, value in (("rate", "10mbit"), ("corrupt", 1), ("reorder", 5)):
            await guest.impair(delay=20, **{name: value}, **at)
            for params in await _both_ways(guest, port):
                assert params != delay, f"the premise: {name} is not there"
            await guest.impair(**{name: 0}, **at)
            assert await _both_ways(guest, port) == [delay, delay], name
        await guest.repair()
        await _assert_as_before(hop, guest)


_WAYS = {
    "systemd-run": ("timeout 5 systemd-run", "XDG_RUNTIME_DIR=/run/user/0 timeout 5 systemd-run"),
    "setsid": ("command -v systemd-run", "command -v no-systemd-run"),
}
"""What to replace in a launch line, so that only this way of launching can work.

``sudo`` leaves root without the variable that leads to its user manager.
"""


@contextlib.asynccontextmanager
async def _roots_user_manager(guest: Any) -> AsyncIterator[None]:
    """Root's user manager runs on *guest*, and is stopped again unless it ran before."""
    unit = "user@0.service"
    before = await _run(guest, f"systemctl is-active {unit}")
    assert before.output in ("active", "inactive", "failed"), f"state of {unit}: {before!r}"
    ran = before.output == "active"

    async def clean_up() -> None:
        if not ran:
            stopped = await _run(guest, f"systemctl stop {unit}", sudo=True)
            assert stopped.is_ok, repr(stopped)

    what = f"the stop of {unit} on {guest.id}"
    try:
        started = await _run(guest, f"systemctl start {unit}", sudo=True)
        assert started.is_ok, repr(started)
        yield
    except BaseException as exc:
        await compensate(clean_up(), deadline=_TEST_BOUND_S, what=what, held=held_cancellation(exc))
        raise
    await compensate(clean_up(), deadline=_TEST_BOUND_S, what=what)


@pytest.mark.asyncio
@_ONE_OR_ALL
@pytest.mark.parametrize("way", list(_WAYS))
async def test_an_expire_timer_clears_its_own_impairment(
    way: str, port: Selector | None, monkeypatch
) -> None:
    """The timer that runs has the script otto knows it by, and it clears what it is for.

    The safety timer comes due long after this test has ended.
    """
    old, new = _WAYS[way]

    def launch_line(sentinel: str, argv: list[str]) -> str:
        line = short_launch_command(sentinel, argv)
        assert line.count(old) == 1, line
        return line.replace(old, new)

    monkeypatch.setattr(manage, "short_launch_command", launch_line)
    async with contextlib.AsyncExitStack() as stack:
        lab, guest = await stack.enter_async_context(_data_link())
        if way == "systemd-run":
            await stack.enter_async_context(_roots_user_manager(guest))
        await impair_link(
            lab,
            ident=_DATA_LINK_ID,
            params=ImpairmentParams(delay_ms=50.0),
            selector=port,
            from_host=guest.id,
            expire=_SHORT_EXPIRE_S,
        )
        listed = await _run(guest, IMPAIR_PS_COMMAND)
        held: list[HeldTimer] = []
        await identify_timers(guest, parse_impair_ps(listed.output), held)
        (timer,) = held
        site = Site(guest.id, _DATA_NETDEV)
        wanted = WHOLE_CLEAR if port is None else (FIRST_SELECTOR_BAND, port)
        assert clear_of(NetEmImpairer(), site, timer, _DATA_NETDEV) == wanted, timer.args
        group = await _run(guest, f"cat /proc/{timer.group}/cgroup")
        assert ("user@0.service" in group.output) == (way == "systemd-run"), group.output

        async def is_done() -> bool:
            return await guard_safety.expire_timers(guest) == []

        await wait_for_async(
            is_done,
            2 * _SHORT_EXPIRE_S,
            interval=1.0,
            on_timeout=f"the expire timer on {guest.id} did not end",
        )
        await guard_safety.assert_sends_unimpaired(guest, _DATA_NETDEV)


@pytest.mark.asyncio
@_ONE_OR_ALL
async def test_an_expire_timer_leaves_what_somebody_put_there_since(port: Selector | None) -> None:
    """The timer comes due over a root qdisc that is not otto's any more, and leaves it alone."""
    async with _data_link() as (lab, guest):
        await impair_link(
            lab,
            ident=_DATA_LINK_ID,
            params=ImpairmentParams(delay_ms=50.0),
            selector=port,
            from_host=guest.id,
            expire=_SHORT_EXPIRE_S,
        )
        replaced = await _run(
            guest,
            f"tc qdisc del dev {_DATA_NETDEV} root; "
            f"tc qdisc add dev {_DATA_NETDEV} root handle 8002: {_SOMEBODYS}",
            sudo=True,
        )
        assert replaced.is_ok, repr(replaced)
        assert len(await guard_safety.expire_timers(guest)) == 1, (
            "the premise: the timer was not due before the qdisc was replaced"
        )

        async def is_done() -> bool:
            return await guard_safety.expire_timers(guest) == []

        await wait_for_async(
            is_done,
            2 * _SHORT_EXPIRE_S,
            interval=1.0,
            on_timeout=f"the expire timer on {guest.id} did not end",
        )
        shown = await _run(guest, qdisc_command(_DATA_NETDEV))
        assert _SOMEBODYS_ROOT in shown.output, shown.output
