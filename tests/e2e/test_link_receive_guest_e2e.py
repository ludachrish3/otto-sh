"""Impair what a guest receives on the interface otto logs in through, and keep the guest.

The guest is ``ubu2404``, an Ubuntu 24.04 QEMU guest behind ``test4``. The
test links the two over the guest's management network, with the guest as the
only marked end, and loses everything the guest receives there. otto's own
login traffic is exempt, so the open session, a new login and the repair still
work while a ping from ``test4`` is lost.

The guest is one end of a point to point network, so nothing but ``test4`` is
cut off from it. The file is in the guest's xdist group, so no other test of
that group talks to the guest at the same time.

Safety: before anything is impaired the guest gets a timer of its own
(``tests/_fixtures/guard_safety.py``) that takes the impairment away whatever
otto does. It is cancelled once the repair is seen to have worked.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest

from otto.host.factory import create_host_from_dict
from otto.host.host import exec_own
from otto.labs.loader import Lab
from otto.link import ImpairmentParams, Link, LinkEndpoint, impair_link, repair_link
from otto.link.receive import HookKind, read_receive_side
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.logger.mode import LogMode
from tests._fixtures import guard_safety
from tests._fixtures.bed_hygiene import impair_timers_listed
from tests._fixtures.labdata import element_for, host_data
from tests.conftest import NETCAT_GUEST_GROUP

pytestmark = [
    pytest.mark.integration,
    pytest.mark.bed_guests,
    pytest.mark.hops,
    pytest.mark.timeout(300),
    pytest.mark.xdist_group(NETCAT_GUEST_GROUP),
]

_HOP = "test4"
_GUEST = "ubu2404"
_NETDEV = "eth1"
_HOP_TAP = "ubeth-mgmt"
_LINK_ID = "guest-management"
_SAFETY_S = 120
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


@contextlib.asynccontextmanager
async def _guest_link() -> AsyncIterator[tuple[Lab, Any, Any]]:
    """The hop and the guest with a link over the guest's management network.

    The guest is the only marked end. On exit the link is repaired, and the
    guest holds no redirect, no device, no timer of otto's and no safety timer.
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
        side = await read_receive_side(guest, _NETDEV)
        assert (side.hook, side.info) == (HookKind.NONE, None), "not clean to begin"
        arm = guard_safety.arm_command(_NETDEV, _SAFETY_S, device=side.device)
        probe = guard_safety.probe_command(_NETDEV, hook=guard_safety.INGRESS)
        armed = await _run(guest, arm, sudo=True)
        assert armed.is_ok, f"arming the guest's safety timer failed: {armed.output!r}"
        assert (await _run(guest, probe)).is_ok, "the guest's safety timer does not run"
        try:
            yield lab, hop, guest
        finally:
            await repair_link(lab, ident=_LINK_ID)
            # Past here the guest is safe. Where it is not, the timer stays and ends by itself.
            assert await read_receive_side(guest, _NETDEV) == side
            cancel = guard_safety.cancel_command(_NETDEV, hook=guard_safety.INGRESS)
            await _run(guest, cancel, sudo=True)
        timers = impair_timers_listed((await _run(guest, IMPAIR_PS_COMMAND)).output, guest.id)
        assert not timers, timers
        assert not (await _run(guest, probe)).is_ok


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
