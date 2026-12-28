"""Impair what a guest receives on the interface otto logs in through, and keep the guest.

The guest is ``ubu2404``, an Ubuntu 24.04 QEMU guest behind ``test4``. The
test links the two over the guest's management network, with the guest as the
only marked end, and loses everything the guest receives there. otto's own
login traffic is exempt, so the open session, a new login and the repair still
work while a ping from ``test4`` is lost. A second test puts a small delay on
what the guest sends and receives there, and has the guest list both by itself.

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
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from otto.host.factory import create_host_from_dict
from otto.host.host import exec_own
from otto.labs.loader import Lab
from otto.lifecycle import compensate, held_cancellation
from otto.link import (
    ImpairmentParams,
    Link,
    LinkEndpoint,
    NetEmImpairer,
    ScopedState,
    Selector,
    Way,
    impair_link,
    repair_link,
)
from otto.link.receive import (
    HookKind,
    ensure_qdiscs_readable,
    filter_command,
    owns_root,
    qdisc_command,
    read_receive_side,
)
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.link.site import Site
from otto.link.sitecore import read_site
from otto.link.timers import confirm_timer, discard_launched
from otto.logger.mode import LogMode
from tests._fixtures import guard_safety
from tests._fixtures.bed_hygiene import impair_timers_listed
from tests._fixtures.labdata import element_for, host_data
from tests.conftest import NETCAT_GUEST_GROUP

logger = logging.getLogger(__name__)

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
_HOP_TAP = "ubeth-mgmt"
_LINK_ID = "guest-management"
_SAFETY_S = 2 * _TEST_BOUND_S
"""When a safety timer clears the interface: only once no test can still impair it.

One that came due during a slow test would find nothing to clear, and be gone
when the test then impairs the interface.
"""

_PGREP_NONE = 1
"""The exit status of ``pgrep`` when no process matches. A higher one is an error of its own."""

_EXPIRE_S = 60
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


async def _safety_runs(guest: Any, hook: str) -> bool:
    """Whether the guest's safety timer for *hook* runs. No answer to that is a failure."""
    found = await _run(guest, guard_safety.probe_command(_NETDEV, hook=hook))
    assert found.retcode in (0, _PGREP_NONE), f"could not look for the {hook} timer: {found!r}"
    return found.retcode == 0


async def _arm_safety(guest: Any, hook: str, device: str | None, seen: list[int]) -> None:
    """Start the guest's safety timer for *hook*, and see it asleep. *seen* gets its group.

    A process with its tag is not enough: that is there before the timer is,
    and stays a moment when it could not start.
    """

    async def never_early() -> bool:
        return False  # nothing is impaired yet, so no timer can be done already

    arm = guard_safety.arm_command(_NETDEV, _SAFETY_S, device=device)
    launched = await _run(guest, arm, sudo=True)
    assert launched.is_ok, f"arming the {hook} safety timer failed: {launched!r}"
    tag = guard_safety.sentinel(_NETDEV, hook)
    await confirm_timer(guest, tag, known=(), seen=seen, cleared=never_early)


async def _cancel_safety(guest: Any, armed: dict[str, list[int]]) -> list[str]:
    """Kill each safety timer in *armed* and see it gone. Return what went wrong, for all of them.

    A launch may have worked although its answer was lost, so each is looked
    for by its tag as well. One that is not there is no failure.
    """
    failures: list[str] = []
    for hook, seen in armed.items():
        try:
            tag = guard_safety.sentinel(_NETDEV, hook)
            await discard_launched(guest, tag, known=(), seen=seen)
            if await _safety_runs(guest, hook):  # a launch that is still on its way has the tag too
                failures.append(f"the {hook} safety timer: a process with its tag is still there")
        except Exception as e:  # noqa: BLE001, PERF203 - the next one is cancelled all the same
            failures.append(f"the {hook} safety timer: {e!r}")
    return failures


@contextlib.asynccontextmanager
async def _guest_link(*, sends: bool = False) -> AsyncIterator[tuple[Lab, Any, Any]]:
    """The hop and the guest with a link over the guest's management network.

    The guest is the only marked end. On exit the link is repaired, and the
    guest holds no redirect, no device, no timer of otto's and no safety timer.
    A test that impairs what the guest sends says so with *sends*, and gets the
    safety timer for that as well.

    The repair would also clear what was there before, whoever put it there. So
    nothing is touched unless the guest is clean: neither way of the interface
    holds anything that the repair or a safety timer would delete, and the
    guest has nothing of otto's on any other. A set-up that fails cancels what
    it armed, and repairs nothing.

    What the safety timers do not restore: they end an impairment, and no more.
    One that finds otto's device already without its tree, or an ingress hook
    without a filter, leaves both. The guest then answers as always, and the
    next run refuses to start. A lost guest that was repaired only half-way can
    be left like that. Both go by hand: ``tc qdisc del dev eth1 ingress``, then
    ``ip link del dev`` with the name of the device.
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
        side = await read_receive_side(guest, _NETDEV, strict=True)
        assert (side.hook, side.info) == (HookKind.NONE, None), "not clean to begin"
        await _assert_sends_unimpaired(guest)
        found = await guest.impairments()
        assert (found.entries, found.unread) == ((), ()), f"not clean to begin: {found}"
        for hook in ("root", guard_safety.INGRESS):
            assert not await _safety_runs(guest, hook), f"an old {hook} safety timer runs"

        armed: dict[str, list[int]] = {}
        ready = False
        what = f"the clean-up of {guest.id}/{_NETDEV}"

        async def clean_up() -> None:
            if ready:
                await repair_link(lab, ident=_LINK_ID)
                # Past here the guest is safe. Where it is not, the timers stay and end by
                # themselves.
                assert await read_receive_side(guest, _NETDEV, strict=True) == side
                await _assert_sends_unimpaired(guest)
            failures = await _cancel_safety(guest, armed)
            listed = await _run(guest, IMPAIR_PS_COMMAND)
            if not listed.is_ok:
                failures.append(f"could not list the expire timers: {listed!r}")
            elif left := impair_timers_listed(listed.output, guest.id):
                failures.append(f"expire timers are left: {left}")
            assert not failures, "; ".join(failures)

        try:
            for hook in ("root", guard_safety.INGRESS) if sends else (guard_safety.INGRESS,):
                device = side.device if hook == guard_safety.INGRESS else None
                seen = armed[hook] = []  # first: a launch without an answer may have worked
                arm = _arm_safety(guest, hook, device, seen)
                await compensate(arm, deadline=_TEST_BOUND_S, what=f"the {hook} safety timer")
            ready = True
            yield lab, hop, guest
        except BaseException as exc:
            held = held_cancellation(exc)
            try:
                await compensate(clean_up(), deadline=_TEST_BOUND_S, what=what, held=held)
            except asyncio.CancelledError:
                if held is None:  # it goes on as the cancellation, which hides the test's error
                    logger.error(  # noqa: TRY400 - the traceback to show is the one of the test
                        f"{what} was cancelled, after this error of the test", exc_info=exc
                    )
                raise
            except Exception:
                logger.exception(f"{what} failed as well, after the error of the test")
            raise
        await compensate(clean_up(), deadline=_TEST_BOUND_S, what=what)


async def _assert_sends_unimpaired(guest: Any) -> None:
    """What the guest sends on the interface passes nothing that otto would delete.

    That is any netem, whoever's it is, and any root of a kind and handle that
    otto writes: an empty ``prio 1:`` reads as clean, and the safety timer
    deletes it all the same.
    """
    shown = await _run(guest, qdisc_command(_NETDEV))
    assert shown.is_ok, f"could not read what {_NETDEV} sends through: {shown!r}"
    ensure_qdiscs_readable(shown.output)
    assert "netem" not in shown.output, shown.output
    assert not owns_root(NetEmImpairer(), shown.output), shown.output
    tree = await read_site(guest, NetEmImpairer(), Site(guest.id, _NETDEV))
    assert tree == ScopedState.clean(), f"{_NETDEV} is not clean: {tree}"


async def _fresh_login() -> None:
    """A new session on the guest, through a new one on the hop, runs one ``sudo tc``."""
    async with _hosts() as (_lab, _hop, guest):
        shown = await _run(guest, f"tc qdisc show dev {_NETDEV}", sudo=True)
        assert shown.is_ok, f"a new login to the guest could not run sudo tc: {shown!r}"


@pytest.mark.asyncio
async def test_a_guest_that_loses_all_it_receives_keeps_ottos_login() -> None:
    """100% loss on what the guest receives: otto stays logged in, everyone else is cut off."""
    async with _guest_link() as (lab, hop, guest):
        ping = f"ping -c 3 -W 1 {guest.ip}"
        assert (await _run(hop, ping)).is_ok, "the guest does not answer before the test"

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
        lost = await _run(hop, ping)
        assert "100% packet loss" in lost.output, lost.output

        repaired = await repair_link(lab, ident=_LINK_ID)
        assert [p.describe() for p in repaired.cleared] == [f"{guest.id}/{_NETDEV} (in)"]
        assert (await _run(hop, ping)).is_ok, "the guest does not answer after the repair"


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
