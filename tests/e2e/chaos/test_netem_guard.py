"""Guard chaos: impair the interface otto logs in through, and keep the host (#596).

On an interface otto depends on, ``otto.link.impair_link`` places the
impairment behind a guard: a ``prio`` root whose first band carries otto's
login traffic unimpaired. These scenarios put 100% loss on test2's
management interface, from test2, and assert otto keeps test2 while a
neighbour (test1) loses every other packet to it.

Why this is the chaos lane and not ``tests/e2e/test_link_impair_e2e.py``:
for up to a minute every packet to test2's management address that is not
a login is dropped. Tunnels, listeners, pulls and pings that another bed
test sends to test2 at that time would fail at random. The chaos lane holds
the bed alone and runs its scenarios one at a time (``xdist_group``
below), so nothing else is talking to test2.

Like ``test_connection_drop.py``'s two-host scenario, these pin test1 and
test2 by name rather than use the leased ``chaos_bed`` element, and they
carry ``no_hygiene_bracket``: each scenario checks its own host for what it
could leave behind (the qdisc, otto's expire timer, the safety timer).

Safety: before anything is impaired, test2 gets a host-local timer
(``tests/_fixtures/guard_safety.py``) that deletes the interface's root
qdisc after 90 s whatever otto does, so a wrong guard cannot strand test2.
It is cancelled after the repair. Every impairment also passes ``expire``.

Host-down is a loud ``RuntimeError`` naming the host, never a skip.
"""

import asyncio
import contextlib
import dataclasses

import pytest

from otto.host.host import exec_own
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.link import (
    DirectionState,
    FlowDirection,
    ImpairmentParams,
    Link,
    LinkEndpoint,
    ScopedState,
    Selector,
    equivalent,
    impair_link,
    read_link_states,
    repair_link,
)
from otto.link.netem import NetEmImpairer, parse_scoped_outputs
from otto.link.placement import parse_ip_addr
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.logger.mode import LogMode
from otto.utils import wait_for_async
from tests._fixtures import guard_safety
from tests._fixtures.bed_hygiene import impair_timers_listed
from tests._fixtures.labdata import host_data, make_host

pytestmark = [
    pytest.mark.chaos,
    pytest.mark.stability,
    pytest.mark.integration,
    pytest.mark.xdist_group("chaos_lane"),
    pytest.mark.timeout(300),
]

_TEST1 = "test1"
_TEST2 = "test2"
_SSH_PORT = 22
_REACHABLE_TIMEOUT = 10
_HOST_CMD_TIMEOUT = 15.0
_EXPIRE_POLL_INTERVAL = 2.0


async def _assert_reachable(element: str, ip: str) -> None:
    """Fail LOUD (host-named) on a down VM -- never skip."""
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(ip, _SSH_PORT), timeout=_REACHABLE_TIMEOUT
        )
    except (OSError, asyncio.TimeoutError) as exc:
        raise RuntimeError(
            f"{element} ({ip}) unreachable on :{_SSH_PORT} -- bed down? "
            f"(guard chaos must fail loud on host-down, never skip): {exc!r}"
        ) from exc
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()


_GUARD_SAFETY_S = 90
"""The host-local safety timer's delay: longer than one test, short enough to heal the bed."""
_GUARD_EXPIRE_S = 45
_GUARD_EXPIRE_POLL_MAX = 75.0
_FRESH_LOGIN_BOUND = 30.0
"""A fresh login and one ``sudo tc`` round trip must finish inside this."""
_GUARD_OTHER_PORT = 5201


@dataclasses.dataclass(frozen=True)
class _MgmtSite:
    """test1 and test2 in a lab of their own, and a link pinned to each one's management netdev."""

    lab: Lab
    link_id: str
    test1: UnixHost
    test2: UnixHost
    netdev: str
    """test2's management netdev, read off its own address table."""
    session_port: int
    """The TCP port test2's session listens on, under the test's term."""


def _guard_host(ne: str, term: str) -> UnixHost:
    """Build *ne* from the unix lab data on *term*."""
    transfer = "scp" if term == "ssh" else "ftp"
    return make_host(ne, term=term, transfer=transfer, log=LogMode.QUIET)


async def _netdev_of(host: UnixHost) -> str:
    """The netdev that carries *host*'s lab ``ip``, read off the host's own address table."""
    result = await exec_own(host, "ip -o addr show", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET)
    assert result.is_ok, f"ip -o addr show failed on {host.id}: {result.output!r}"
    table = parse_ip_addr(result.output)
    devs = sorted(dev for dev, ifs in table.items() if any(str(i.ip) == host.ip for i in ifs))
    assert len(devs) == 1, f"{host.id}: {host.ip} is on {devs!r}, not on exactly one netdev"
    return devs[0]


async def _kernel_read(host: UnixHost, netdev: str) -> tuple[str, str, ScopedState]:
    """``tc qdisc show`` and ``tc filter show`` of *netdev*, and what they parse as.

    Read with the test's own session, not through ``otto.link``, so comparing
    it with ``read_link_states`` is a differential against the kernel. The raw
    texts are returned too: the test asserts on them directly as well.
    """
    texts: list[str] = []
    for cmd in NetEmImpairer().scoped_read_commands(netdev=netdev):
        result = await exec_own(host, cmd, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET)
        assert result.is_ok, f"{cmd} failed on {host.id}: {result.output!r}"
        texts.append(result.output)
    qdisc_text, filter_text = texts
    return qdisc_text, filter_text, parse_scoped_outputs(qdisc_text, filter_text)


def _sport_key(port: int) -> str:
    """How ``tc filter show`` prints ``match ip sport <port> 0xffff``: a u32 key at offset 20."""
    return f"match {port:04x}0000/ffff0000 at 20"


@contextlib.asynccontextmanager
async def _mgmt_site(term: str, *, named_ends: bool = True):
    """Yield a :class:`_MgmtSite` with test2's safety timer armed; repair and disarm on exit.

    With *named_ends* false the link's ends name no interface and the hosts
    declare none, so otto places each end on the netdev ``ip route get``
    names toward the other end's management address: the same netdev.

    The safety timer is armed BEFORE anything is impaired, through the test's
    own root shell (``tests/_fixtures/guard_safety.py``): if the guard is
    wrong and otto loses test2, the interface still heals. It is cancelled
    only after the repair, so it covers the repair too. On a clean exit the
    interface is clean, no otto timer for the link is left, and the safety
    timer is gone.
    """
    for ne in (_TEST1, _TEST2):
        await _assert_reachable(ne, host_data(ne)["ip"])
    test1 = _guard_host(_TEST1, "ssh")
    test2 = _guard_host(_TEST2, term)
    try:
        test1_dev = await _netdev_of(test1)
        netdev = await _netdev_of(test2)
        armed = await exec_own(
            test2,
            guard_safety.arm_command(netdev, _GUARD_SAFETY_S),
            sudo=True,
            timeout=_HOST_CMD_TIMEOUT,
            log=LogMode.QUIET,
        )
        assert armed.is_ok, f"arming test2's safety timer failed: {armed.output!r}"
        try:
            running = await exec_own(
                test2,
                guard_safety.probe_command(netdev),
                timeout=_HOST_CMD_TIMEOUT,
                log=LogMode.QUIET,
            )
            assert running.is_ok, f"test2's safety timer is not running: {running.output!r}"
            lab = Lab(name=f"guard_e2e_{term}")
            lab.add_host(test1)
            lab.add_host(test2)
            if named_ends:
                link = Link(
                    a=LinkEndpoint(host=_TEST2, interface=netdev, ip=test2.ip),
                    b=LinkEndpoint(host=_TEST1, interface=test1_dev, ip=test1.ip),
                    name=f"mgmt-guarded-{term}",
                )
            else:
                for host in (test1, test2):
                    assert not getattr(host, "interfaces", None), f"{host.id} declares interfaces"
                link = Link(
                    a=LinkEndpoint(host=_TEST2, ip=test2.ip),
                    b=LinkEndpoint(host=_TEST1, ip=test1.ip),
                    name=f"mgmt-unnamed-{term}",
                )
            lab.links.append(link)
            port = test2.ssh_options.port if term == "ssh" else test2.telnet_options.port
            site = _MgmtSite(
                lab=lab, link_id=link.id, test1=test1, test2=test2, netdev=netdev, session_port=port
            )
            try:
                yield site
            finally:
                await repair_link(lab, ident=link.id)
        finally:
            await exec_own(
                test2,
                guard_safety.cancel_command(netdev),
                sudo=True,
                timeout=_HOST_CMD_TIMEOUT,
                log=LogMode.QUIET,
            )
        gone = await exec_own(
            test2, guard_safety.probe_command(netdev), timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
        )
        assert not gone.is_ok, f"test2's safety timer survived its cancel: {gone.output!r}"
        _qdisc, _filters, after = await _kernel_read(test2, netdev)
        assert after == ScopedState.clean(), f"test2/{netdev} is not clean at the end: {after!r}"
        ps = await exec_own(test2, IMPAIR_PS_COMMAND, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET)
        left = [t for t in impair_timers_listed(ps.output, test2.id) if t.link_id == link.id]
        assert not left, f"otto's expire timer for {link.id!r} is still on test2: {left!r}"
    finally:
        await asyncio.gather(test1.close(), test2.close(), return_exceptions=True)


async def _fresh_login_runs_sudo_tc(term: str, netdev: str) -> None:
    """A new host object for test2 logs in and completes one ``sudo tc`` round trip in time."""
    fresh = _guard_host(_TEST2, term)
    try:
        result = await asyncio.wait_for(
            exec_own(
                fresh,
                f"tc qdisc show dev {netdev}",
                sudo=True,
                timeout=_HOST_CMD_TIMEOUT,
                log=LogMode.QUIET,
            ),
            timeout=_FRESH_LOGIN_BOUND,
        )
        assert result.is_ok, f"a fresh {term} login to test2 could not run sudo tc: {result!r}"
    finally:
        await fresh.close()


async def _direction_state(site: _MgmtSite) -> DirectionState:
    """otto's read of the link's test2 -> test1 direction."""
    states = await read_link_states(site.lab)
    state = next(s for s in states if s.link.id == site.link_id)
    direction = state.by_direction[FlowDirection.A_TO_B]
    assert isinstance(direction, DirectionState), f"a->b unreadable: {state!r}"
    return direction


@pytest.mark.no_hygiene_bracket  # pins test1 + test2; checks its own leftovers
@pytest.mark.parametrize(
    ("term", "cleared_by"), [("ssh", "repair"), ("telnet", "expire")], ids=["ssh", "telnet"]
)
def test_management_interface_impaired_behind_a_guard(term: str, cleared_by: str) -> None:
    """test2's management interface at 100% loss: otto keeps its login, the rest is lost.

    The open session still runs a command, a fresh login completes a
    ``sudo tc`` round trip inside the bound, and test1's ping to test2's
    management address loses every packet. otto's read of the tree matches
    the kernel's ``tc qdisc show`` and ``tc filter show``: a guarded whole
    tree with the session's port exempt. It is cleared by ``repair_link`` in
    the ssh case and by the ``expire`` timer in the telnet case.
    """
    asyncio.run(_management_interface_case(term, cleared_by))


async def _management_interface_case(term: str, cleared_by: str) -> None:
    async with _mgmt_site(term) as site:
        report = await impair_link(
            site.lab,
            ident=site.link_id,
            params=ImpairmentParams(loss_pct=100.0),
            from_host=_TEST2,
            expire=_GUARD_EXPIRE_S,
        )
        [applied] = report.applied
        assert (applied.placement.host_id, applied.placement.netdev) == (_TEST2, site.netdev)
        assert f"TCP source port {site.session_port}" in applied.exempt, applied.exempt

        still = await exec_own(site.test2, "true", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET)
        assert still.is_ok, f"the open {term} session to test2 stopped working: {still!r}"
        await _fresh_login_runs_sudo_tc(term, site.netdev)
        ping = await exec_own(
            site.test1,
            f"ping -c 3 -W 1 {site.test2.ip}",
            timeout=_HOST_CMD_TIMEOUT,
            log=LogMode.QUIET,
        )
        assert not ping.is_ok, f"test1's ping crossed the impaired interface: {ping.output!r}"
        assert "100% packet loss" in ping.output, ping.output

        direction = await _direction_state(site)
        assert direction.whole is not None, direction
        assert equivalent(a=direction.whole, b=ImpairmentParams(loss_pct=100.0)), direction
        assert direction.exempt == applied.exempt, direction

        qdisc_text, filter_text, kernel = await _kernel_read(site.test2, site.netdev)
        assert "prio 1: root" in qdisc_text, qdisc_text
        assert "netem 20: parent 1:2" in qdisc_text, qdisc_text
        assert "protocol arp" in filter_text, filter_text
        assert _sport_key(site.session_port) in filter_text, filter_text
        assert "flowid 1:1" in filter_text, filter_text
        assert kernel.kind == "whole", kernel
        assert kernel.guard is not None, kernel
        assert site.session_port in kernel.guard.source_ports, kernel
        assert kernel.guard.describe() == direction.exempt, (kernel, direction)
        assert kernel.whole is not None, kernel
        assert equivalent(a=kernel.whole, b=direction.whole), (kernel, direction)

        if cleared_by == "repair":
            await repair_link(site.lab, ident=site.link_id)
        else:

            async def _cleared() -> bool:
                return (await _kernel_read(site.test2, site.netdev))[2] == ScopedState.clean()

            # Sleep-first: the expire timer cannot have fired at t=0.
            await wait_for_async(
                _cleared,
                _GUARD_EXPIRE_POLL_MAX,
                interval=_EXPIRE_POLL_INTERVAL,
                probe_first=False,
                on_timeout=f"test2/{site.netdev} was not cleared by its {_GUARD_EXPIRE_S}s expire",
            )
        qdisc_text, _filters, cleared = await _kernel_read(site.test2, site.netdev)
        assert cleared == ScopedState.clean(), cleared
        assert "prio 1:" not in qdisc_text, qdisc_text


@pytest.mark.no_hygiene_bracket  # pins test2; checks its own leftovers
def test_guarded_scoped_selector_on_port_22_is_refused_and_other_port_impaired() -> None:
    """On the management interface a selector naming the session's port is refused
    and nothing is placed; a selector on another port is impaired behind the guard."""
    asyncio.run(_scoped_selector_case())


async def _scoped_selector_case() -> None:
    async with _mgmt_site("ssh") as site:
        with pytest.raises(ValueError, match="is kept unimpaired") as refused:
            await impair_link(
                site.lab,
                ident=site.link_id,
                params=ImpairmentParams(loss_pct=100.0),
                from_host=_TEST2,
                expire=_GUARD_EXPIRE_S,
                selector=Selector(port=site.session_port, proto="tcp"),
            )
        assert str(refused.value).startswith(
            f"refusing to impair port {site.session_port} on 'test2'/{site.netdev!r}: "
            f"TCP port {site.session_port} carries "
        ), str(refused.value)
        assert (await _kernel_read(site.test2, site.netdev))[2] == ScopedState.clean()

        other = Selector(port=_GUARD_OTHER_PORT, proto="tcp")
        report = await impair_link(
            site.lab,
            ident=site.link_id,
            params=ImpairmentParams(loss_pct=100.0),
            from_host=_TEST2,
            expire=_GUARD_EXPIRE_S,
            selector=other,
        )
        [applied] = report.applied
        assert f"TCP source port {site.session_port}" in applied.exempt, applied.exempt
        await _fresh_login_runs_sudo_tc("ssh", site.netdev)

        direction = await _direction_state(site)
        assert set(direction.scoped) == {other}, direction
        qdisc_text, filter_text, kernel = await _kernel_read(site.test2, site.netdev)
        assert kernel.kind == "scoped", (qdisc_text, filter_text)
        assert set(kernel.selectors) == {other}, kernel
        assert kernel.guard is not None, kernel
        assert site.session_port in kernel.guard.source_ports, kernel
        assert kernel.guard.describe() == direction.exempt, (kernel, direction)
        assert _sport_key(site.session_port) in filter_text, filter_text


@pytest.mark.no_hygiene_bracket  # pins test1 + test2; checks its own leftovers
def test_unnamed_end_on_the_management_path_is_guarded() -> None:
    """A link with no interfaces between management addresses lands on the management netdev.

    Neither host declares interfaces, so otto asks test2 which netdev
    reaches test1's management address. That netdev carries otto's session,
    so the 100% loss goes behind the guard: the placement is marked
    resolved, the session's port is exempt, and a fresh login still works.
    """
    asyncio.run(_unnamed_management_case())


async def _unnamed_management_case() -> None:
    async with _mgmt_site("ssh", named_ends=False) as site:
        report = await impair_link(
            site.lab,
            ident=site.link_id,
            params=ImpairmentParams(loss_pct=100.0),
            from_host=_TEST2,
            expire=_GUARD_EXPIRE_S,
        )
        [applied] = report.applied
        assert applied.placement.resolved, applied.placement
        assert applied.placement.describe() == f"{_TEST2}/{site.netdev} (resolved)"
        assert f"TCP source port {site.session_port}" in applied.exempt, applied.exempt

        await _fresh_login_runs_sudo_tc("ssh", site.netdev)
        direction = await _direction_state(site)
        assert direction.exempt == applied.exempt, direction
        assert direction.placement is not None, direction
        assert direction.placement.resolved, direction

        repaired = await repair_link(site.lab, ident=site.link_id)
        assert repaired.unresolved == [], repaired.unresolved
        assert f"{_TEST2}/{site.netdev} (resolved)" in [p.describe() for p in repaired.cleared]
        _qdisc, _filters, cleared = await _kernel_read(site.test2, site.netdev)
        assert cleared == ScopedState.clean(), cleared


_LOOKUP_DELAY_MS = 20.0


@pytest.mark.no_hygiene_bracket  # pins test1 + test2; checks its own leftovers
def test_unnamed_end_lookup_failure_reports_and_other_end_clears() -> None:
    """test1's lookup fails at repair: that end is reported not placed, test2's end is cleared.

    The failure is made deterministic with an ``unreachable`` host route for
    test2's address on test1, so ``ip route get`` there fails rather than
    falling through to a default route. The route is added after the
    impairment and removed in ``finally``.
    """
    asyncio.run(_lookup_failure_case())


async def _lookup_failure_case() -> None:
    async with _mgmt_site("ssh", named_ends=False) as site:
        report = await impair_link(
            site.lab,
            ident=site.link_id,
            params=ImpairmentParams(delay_ms=_LOOKUP_DELAY_MS),
            from_host=_TEST2,
            expire=_GUARD_EXPIRE_S,
        )
        [applied] = report.applied
        assert applied.placement.describe() == f"{_TEST2}/{site.netdev} (resolved)"

        blackhole = f"unreachable {site.test2.ip}/32"
        added = await exec_own(
            site.test1,
            f"ip route add {blackhole}",
            sudo=True,
            timeout=_HOST_CMD_TIMEOUT,
            log=LogMode.QUIET,
        )
        assert added.is_ok, f"adding {blackhole!r} on test1 failed: {added.output!r}"
        try:
            repaired = await repair_link(site.lab, ident=site.link_id)
        finally:
            await exec_own(
                site.test1,
                f"ip route del {blackhole} 2>/dev/null || true",
                sudo=True,
                timeout=_HOST_CMD_TIMEOUT,
                log=LogMode.QUIET,
            )
        expected = (
            f"'{_TEST1}' declares no interface and 'ip route get {site.test2.ip}' gave no "
            f"device there; declare interfaces on '{_TEST1}'"
        )
        assert repaired.unresolved == [expected], repaired.unresolved
        assert [p.describe() for p in repaired.cleared] == [f"{_TEST2}/{site.netdev} (resolved)"], (
            repaired.cleared
        )
        _qdisc, _filters, cleared = await _kernel_read(site.test2, site.netdev)
        assert cleared == ScopedState.clean(), cleared
        routes = await exec_own(
            site.test1, "ip route show", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
        )
        assert "unreachable" not in routes.output, routes.output
