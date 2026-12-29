"""Live-bed e2e tests for ``otto.link`` impairment.

Drives the real ``otto.link`` library API (``impair_link`` / ``repair_link`` /
``repair_all`` / ``read_link_states``) against the three-VM unix bed,
mirroring ``tests/e2e/test_tunnel_e2e.py``: host construction via
``host_data``/``make_host``, fail-loud-on-host-down, guaranteed teardown, and
a single ``xdist_group`` so this fixed topology never runs concurrently with
itself.

Topology (fixture-created over real ``sudo ip``/``tc``, torn down after)
--------------------------------------------------------------------------
The peers' only shared network (``10.10.200.0/24`` on ``eth1``) is the mgmt
path, so this module builds a VLAN data plane instead -- verified live: VLAN
tags pass the VirtualBox network, and ``tc qdisc replace ... netem`` on a VLAN
sub-interface moves ping RTT without touching the untagged mgmt path. Each
VLAN sub-interface gets MTU 1496, not the inherited 1500 -- also verified live:
the bed network silently drops a tagged frame carrying a full 1500-byte packet
(``ping -M do -s 1472`` over the VLAN is lost, ``-s 1468`` answers; over the
untagged mgmt path both answer), so any full-size TCP segment black-holes. Small
probes (ping, a connect, a one-byte echo) never noticed; ``otto link check
--live``'s bulk rate transfer is what exposed it.

- VLAN 100 (``10.10.201.0/24``): test1 ``eth1.100`` = .11, test3
  ``eth1.100`` = .13
- VLAN 200 (``10.10.202.0/24``): test2 ``eth1.200`` = .12, test3
  ``eth1.200`` = .13
- test3: ``net.ipv4.ip_forward=1`` (prior value recorded and restored)
- test1: route to ``10.10.202.0/24`` via test3's VLAN-100 address; test2:
  route to ``10.10.201.0/24`` via test3's VLAN-200 address (both routes die
  with the VLAN links they ride)
- test3: two narrow ``iptables FORWARD`` ACCEPT rules, ``eth1.100<->eth1.200``
  only -- discovered live (not in the original brief): test3 is
  docker-capable, and Docker's own iptables integration installs a default
  ``FORWARD DROP`` policy plus its own accept chains, so the VLAN forwarding
  path is silently dropped without this. Deleted on teardown before the VLAN
  links themselves (a dangling rule referencing a since-deleted interface
  name is otherwise harmless but pointless to leave behind).
- Links, constructed as runtime ``Link`` objects on ``lab.links`` (no
  ``lab.json`` file involved):

  - ``edge`` -- test1@eth1.100 <-> test3@eth1.100 (endpoint-mode target,
    same subnet, direct)
  - ``dataplane`` -- test1@eth1.100 <-> test2@eth1.200, ``impair="test3"``
    (in-path target; traffic genuinely routes through test3)

Guaranteed teardown
--------------------
``impair_lab`` is a module-scoped fixture (setup pays the VLAN/route/sysctl
cost once for every test): its ``finally`` block repairs both links, deletes
the VLAN sub-interfaces on all three peers (which removes any qdiscs and
routes still riding them), restores test3's prior ``ip_forward``, and closes
every host -- each step individually suppressed so one failure never skips
the rest.

``_final_leftover_sweep`` is a separate, autouse, module-scoped, *synchronous*
fixture (own throwaway ``asyncio.run``, fresh hosts -- mirrors
``test_tunnel_e2e.py``'s ``_final_leftover_sweep``) that does a final bed scan
after every test in this module has run: no ``otto-impair:`` timer processes,
no ``otto-check-*`` namespace or process left by ``otto link check``,
no netem on the mgmt ``eth1`` (the load-bearing safety assertion), no VLAN
sub-interfaces left behind. Autouse fixtures instantiate before explicitly
requested ones within the same scope (a documented pytest guarantee), so this
sweep is set up *before* ``impair_lab`` and therefore torn down *after* it --
its assertions only ever run once ``impair_lab``'s own teardown (and its
module-scoped event loop) has fully completed.

xdist / dev-VM rules
---------------------
Pinned to a single ``xdist_group`` (never runs concurrently with itself) and
intended as a single pass per the dev-VM load rule (no heavy parallel load,
never power VMs, never SIGTERM a wedged live-bed run at a tight timeout).
Host-down is a loud ``RuntimeError`` naming the unreachable VM -- never a
``pytest.skip``.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from otto.check import Verdict
from otto.context import OttoContext, reset_context, set_context
from otto.host.builtin_hosts import make_builtin_local_host
from otto.host.host import Host, exec_own
from otto.host.interface import Interface
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.link import (
    DirectionState,
    FlowDirection,
    ImpairmentParams,
    Link,
    LinkEndpoint,
    RepairAllReport,
    Selector,
    Way,
    equivalent,
    impair_link,
    read_link_states,
    repair_all,
    repair_link,
)
from otto.link.check import LinkCheckReport
from otto.link.judge import judge_delay
from otto.link.manage import RECEIVED, unaccounted_sites
from otto.link.netem import parse_qdisc_show
from otto.link.probes import PingStats, parse_ping, ping_command
from otto.link.receive import (
    HookKind,
    OwnDevice,
    device_commands,
    own_devices,
    read_links,
    read_receive_side,
)
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.link.site import Site
from otto.link.sitecore import site_timers
from otto.link.timers import HeldTimer, continue_timers, pause_timers, timer_groups
from otto.logger.mode import LogMode
from otto.project.options import CleanupOptions
from otto.project.orchestrator import _impairment_items, cleanup
from otto.project.state import Cleanliness
from otto.result import Result, Status
from otto.utils import wait_for_async
from tests._fixtures.bed_hygiene import argv_pattern, impair_timers_listed
from tests._fixtures.labdata import host_data, make_host
from tests._fixtures.scope_boundary import held_for_scope

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hops,
    pytest.mark.xdist_group("link_impair_e2e"),
]

_TEST1 = "test1"  # test1, 10.10.200.11
_TEST2 = "test2"  # test2, 10.10.200.12
_TEST3 = "test3"  # test3, 10.10.200.13

_SSH_PORT = 22
_REACHABLE_TIMEOUT = 10
_HOST_CMD_TIMEOUT = 15.0

_VLAN100_DEV = "eth1.100"
_VLAN200_DEV = "eth1.200"
_VLAN100_ID = 100
_VLAN200_ID = 200
_VLAN_MTU = 1496  # eth1's 1500 less the 802.1Q tag; see the module docstring
_VLAN100_NET = "10.10.201.0/24"
_VLAN200_NET = "10.10.202.0/24"

_TEST1_VLAN_IP = "10.10.201.11"
_TEST3_VLAN100_IP = "10.10.201.13"
_TEST2_VLAN_IP = "10.10.202.12"
_TEST3_VLAN200_IP = "10.10.202.13"

# Narrow FORWARD-chain holes for test3's Docker-installed default DROP
# policy (see the module docstring's topology section) -- ONLY between the
# two VLAN sub-interfaces, nothing broader.
_FORWARD_RULES = (
    f"-i {_VLAN100_DEV} -o {_VLAN200_DEV} -j ACCEPT",
    f"-i {_VLAN200_DEV} -o {_VLAN100_DEV} -j ACCEPT",
)

_EXPIRE_SECONDS = 8
_EXPIRE_POLL_INTERVAL = 2.0
_EXPIRE_POLL_MAX = 60.0

_RTT_DELTA_MIN_MS = 150.0  # 100ms delay each way -> ~200ms RTT delta, generous margin
_RTT_RESTORE_TOLERANCE_MS = 20.0

_SCOPED_PORT = 5201
_CLEAN_PORT = 5202
_SCOPED_DELAY_MS = 200.0
_TCP_DELTA_MIN_MS = 150.0

_WIDE_RANGE_LO = 5200
_WIDE_RANGE_HI = 5220
_NARROW_PORT = 5205  # strictly inside the wide range
_NARROW_DELAY_MS = 60.0  # moderate: keeps every rejected outcome in a disjoint window

_VLAN_INTERFACES: dict[str, dict[str, Interface]] = {
    "test1": {_VLAN100_DEV: Interface(ip=_TEST1_VLAN_IP)},
    "test2": {_VLAN200_DEV: Interface(ip=_TEST2_VLAN_IP)},
    "test3": {
        _VLAN100_DEV: Interface(ip=_TEST3_VLAN100_IP),
        _VLAN200_DEV: Interface(ip=_TEST3_VLAN200_IP),
    },
}


# ---------------------------------------------------------------------------
# Host / lab construction
# ---------------------------------------------------------------------------


def _build_host(ne: str) -> UnixHost:
    """Build a real ``UnixHost`` from the unix lab data, wired with its VLAN sub-interface(s)."""
    return make_host(
        ne, term="ssh", transfer="scp", log=LogMode.QUIET, interfaces=_VLAN_INTERFACES[ne]
    )


async def _assert_reachable(element: str, ip: str) -> None:
    """Fail LOUD (host-named) on a down VM -- never skip (dev-VM rule)."""
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(ip, _SSH_PORT), timeout=_REACHABLE_TIMEOUT
        )
    except (OSError, asyncio.TimeoutError) as exc:
        raise RuntimeError(
            f"{element} ({ip}) unreachable on :{_SSH_PORT} -- bed down? "
            f"(link impairment e2e must fail loud on host-down, never skip): {exc!r}"
        ) from exc
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()


async def _root(host: UnixHost, cmd: str) -> None:
    """Run *cmd* on *host* with sudo; assert it actually succeeded (fixture setup only)."""
    result = (await host.run(cmd, sudo=True, log=LogMode.QUIET)).only
    assert result.is_ok, f"{host.id}: {cmd!r} failed: {result.output!r}"


async def _root_best_effort(host: UnixHost, cmd: str) -> None:
    """Run *cmd* on *host* with sudo, tolerating failure -- idempotent cleanup."""
    await host.run(f"{cmd} 2>/dev/null || true", sudo=True, log=LogMode.QUIET)


async def _add_vlan(host: UnixHost, dev: str, vlan_id: int, ip_cidr: str) -> None:
    """Create VLAN sub-interface *dev* on *host*'s ``eth1``, address it, and bring it up.

    The MTU leaves room for the 4-byte tag (see the module docstring): the bed
    network drops a full 1500-byte packet once it is tagged.
    """
    await _root(host, f"ip link add link eth1 name {dev} mtu {_VLAN_MTU} type vlan id {vlan_id}")
    await _root(host, f"ip addr add {ip_cidr} dev {dev}")
    await _root(host, f"ip link set {dev} up")


async def _avg_rtt_ms(host: UnixHost, target_ip: str) -> float:
    """Ping *target_ip* from *host* three times and return the average RTT in ms."""
    result = await exec_own(
        host, f"ping -c 3 -i 0.3 -W 2 {target_ip}", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
    )
    assert result.is_ok, f"ping {target_ip} from {host.id!r} failed: {result.output!r}"
    marker = "rtt min/avg/max/mdev"
    for line in result.output.splitlines():
        if marker in line:
            return float(line.split("=")[1].split("/")[1])
    raise AssertionError(
        f"no {marker!r} line in ping output from {host.id!r} to {target_ip}: {result.output!r}"
    )


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def impair_lab():
    """Real ``Lab`` over a VLAN data plane built on the 3-VM unix bed.

    ``loop_scope="module"`` matches the fixture scope so pytest-asyncio backs
    it with a persistent event loop the fixture (and its dependent tests)
    outlive their creating test under -- the default ``function`` loop_scope
    would close after the first test and corrupt the cached SSH connections.

    The hosts outlive the test that connected them, so the fixture holds the
    module loop's cleanup boundary for its scope (``held_for_scope``).
    """
    async with held_for_scope("test_link_impair_e2e.py's loop"):
        for ne in ("test1", "test2", "test3"):
            await _assert_reachable(ne, host_data(ne)["ip"])

        lab = Lab(name="impair_e2e")
        test1 = _build_host("test1")
        test2 = _build_host("test2")
        test3 = _build_host("test3")
        for host in (test1, test2, test3):
            lab.add_host(host)

        # Idempotent against a crashed prior run: pre-delete before creating.
        await _root_best_effort(test1, f"ip link del {_VLAN100_DEV}")
        await _root_best_effort(test3, f"ip link del {_VLAN100_DEV}")
        await _root_best_effort(test3, f"ip link del {_VLAN200_DEV}")
        await _root_best_effort(test2, f"ip link del {_VLAN200_DEV}")
        for rule in _FORWARD_RULES:
            await _root_best_effort(test3, f"iptables -D FORWARD {rule}")

        await _add_vlan(test1, _VLAN100_DEV, _VLAN100_ID, f"{_TEST1_VLAN_IP}/24")
        await _add_vlan(test3, _VLAN100_DEV, _VLAN100_ID, f"{_TEST3_VLAN100_IP}/24")
        await _add_vlan(test2, _VLAN200_DEV, _VLAN200_ID, f"{_TEST2_VLAN_IP}/24")
        await _add_vlan(test3, _VLAN200_DEV, _VLAN200_ID, f"{_TEST3_VLAN200_IP}/24")

        prior_ip_forward = (
            await exec_own(
                test3, "sysctl -n net.ipv4.ip_forward", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
            )
        ).output
        await _root(test3, "sysctl -w net.ipv4.ip_forward=1")

        await _root(test1, f"ip route add {_VLAN200_NET} via {_TEST3_VLAN100_IP}")
        await _root(test2, f"ip route add {_VLAN100_NET} via {_TEST3_VLAN200_IP}")

        # test3 is docker-capable: Docker's own iptables integration installs a
        # default FORWARD DROP policy, which silently drops the routed dataplane
        # traffic above (discovered live -- see the module docstring). Punch two
        # narrow holes, ONLY between the two VLAN sub-interfaces.
        for rule in _FORWARD_RULES:
            await _root(test3, f"iptables -I FORWARD 1 {rule}")

        edge = Link(
            a=LinkEndpoint(host=_TEST1, interface=_VLAN100_DEV, ip=_TEST1_VLAN_IP),
            b=LinkEndpoint(host=_TEST3, interface=_VLAN100_DEV, ip=_TEST3_VLAN100_IP),
            name="edge",
        )
        dataplane = Link(
            a=LinkEndpoint(host=_TEST1, interface=_VLAN100_DEV, ip=_TEST1_VLAN_IP),
            b=LinkEndpoint(host=_TEST2, interface=_VLAN200_DEV, ip=_TEST2_VLAN_IP),
            name="dataplane",
            impair=_TEST3,
        )
        lab.links.extend([edge, dataplane])

        try:
            yield lab
        finally:
            with contextlib.suppress(Exception):
                await repair_all(lab=lab)
            for rule in _FORWARD_RULES:
                with contextlib.suppress(Exception):
                    await _root_best_effort(test3, f"iptables -D FORWARD {rule}")
            with contextlib.suppress(Exception):
                await _root_best_effort(test1, f"ip link del {_VLAN100_DEV}")
            with contextlib.suppress(Exception):
                await _root_best_effort(test3, f"ip link del {_VLAN100_DEV}")
            with contextlib.suppress(Exception):
                await _root_best_effort(test3, f"ip link del {_VLAN200_DEV}")
            with contextlib.suppress(Exception):
                await _root_best_effort(test2, f"ip link del {_VLAN200_DEV}")
            with contextlib.suppress(Exception):
                await _root(test3, f"sysctl -w net.ipv4.ip_forward={prior_ip_forward}")
            await asyncio.gather(
                *(h.close() for h in (test1, test2, test3)), return_exceptions=True
            )


async def _assert_bed_hygiene() -> None:
    """Scan all three peers: no otto-impair timers, no netem on mgmt eth1, no VLAN devices left.

    Uses freshly built hosts (never the ones ``impair_lab`` just tore down) so
    this is an independent confirmation, not a re-read through a connection
    that already witnessed the cleanup.
    """
    hosts = [_build_host(ne) for ne in ("test1", "test2", "test3")]
    try:
        leaks: list[str] = []
        for host in hosts:
            ps_result = await exec_own(
                host, IMPAIR_PS_COMMAND, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
            )
            timers = impair_timers_listed(ps_result.output, host.id)
            if timers:
                leaks.append(f"{host.id}: leftover otto-impair timers {timers!r}")

            qdisc_result = await exec_own(
                host, "tc qdisc show dev eth1", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
            )
            if parse_qdisc_show(qdisc_result.output) is not None:
                leaks.append(
                    f"{host.id}: mgmt interface eth1 still carries a netem qdisc: "
                    f"{qdisc_result.output!r}"
                )

            # Two separate commands: a pgrep pattern must not appear literally
            # anywhere in its own command line, or it matches its own shell.
            for probe in ("ip netns list 2>/dev/null || true", "pgrep -af '[o]tto-check-' || true"):
                check_result = await exec_own(
                    host, probe, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
                )
                left = [ln for ln in check_result.output.splitlines() if "otto-check-" in ln]
                if left:
                    leaks.append(f"{host.id}: otto link check left behind: {left!r}")

            link_result = await exec_own(
                host, "ip -o link show", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
            )
            link_text = link_result.output
            leaks.extend(
                f"{host.id}: {dev!r} still present"
                for dev in (_VLAN100_DEV, _VLAN200_DEV)
                if dev in link_text
            )

            if host.id == _TEST3:
                forward_result = await host.run("iptables -S FORWARD", sudo=True, log=LogMode.QUIET)
                forward_text = forward_result.only.output
                if _VLAN100_DEV in forward_text or _VLAN200_DEV in forward_text:
                    leaks.append(
                        f"{host.id}: FORWARD chain still references a VLAN sub-interface: "
                        f"{forward_text!r}"
                    )
    finally:
        await asyncio.gather(*(h.close() for h in hosts), return_exceptions=True)
    assert not leaks, "link impairment e2e left the bed dirty:\n" + "\n".join(leaks)


@pytest.fixture(scope="module", autouse=True)
def _final_leftover_sweep():
    """Module-final bed hygiene: FAIL (never skip) if anything survived.

    Plain sync fixture (not ``pytest_asyncio``) running its own throwaway
    ``asyncio.run`` -- it fires strictly after ``impair_lab``'s teardown (and
    its module-scoped event loop) has already completed; see the module
    docstring for why the ordering is guaranteed.
    """
    yield
    asyncio.run(_assert_bed_hygiene())


# ---------------------------------------------------------------------------
# Test 1: endpoint-mode delay + repair
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="module")
async def test_endpoint_impair_delay_and_repair(impair_lab: Lab) -> None:
    """``impair_link`` on ``edge`` lands on both endpoints' own netdevs, adds
    real RTT, is visible via ``read_link_states``, and ``repair_link`` heals it."""
    test1 = impair_lab.hosts[_TEST1]
    baseline = await _avg_rtt_ms(test1, _TEST3_VLAN100_IP)

    report = await impair_link(impair_lab, ident="edge", params=ImpairmentParams(delay_ms=100.0))
    try:
        placements = {(p.placement.host_id, p.placement.netdev) for p in report.applied}
        assert placements == {(_TEST1, _VLAN100_DEV), (_TEST3, _VLAN100_DEV)}, (
            f"expected placements on test1/test3's own eth1.100, got {placements!r}"
        )

        impaired = await _avg_rtt_ms(test1, _TEST3_VLAN100_IP)
        delta = impaired - baseline
        assert delta >= _RTT_DELTA_MIN_MS, (
            f"expected >={_RTT_DELTA_MIN_MS}ms RTT delta from 100ms delay each way, got "
            f"{delta:.1f}ms (baseline={baseline:.1f}ms, impaired={impaired:.1f}ms)"
        )

        states = await read_link_states(impair_lab)
        edge_state = next(s for s in states if s.link.id == "edge")
        a_to_b = edge_state.by_direction[FlowDirection.A_TO_B]
        b_to_a = edge_state.by_direction[FlowDirection.B_TO_A]
        assert a_to_b is not None, "a->b direction unreadable"
        assert b_to_a is not None, "b->a direction unreadable"
        assert a_to_b.whole == ImpairmentParams(delay_ms=100.0), (
            f"expected a->b whole-link state 100ms delay, got {a_to_b!r}"
        )
        assert b_to_a.whole == ImpairmentParams(delay_ms=100.0), (
            f"expected b->a whole-link state 100ms delay, got {b_to_a!r}"
        )
    finally:
        await repair_link(impair_lab, ident="edge")

    healed = await _avg_rtt_ms(test1, _TEST3_VLAN100_IP)
    assert abs(healed - baseline) <= _RTT_RESTORE_TOLERANCE_MS, (
        f"expected RTT back within {_RTT_RESTORE_TOLERANCE_MS}ms of baseline after repair, got "
        f"{healed:.1f}ms (baseline={baseline:.1f}ms)"
    )


# ---------------------------------------------------------------------------
# Test 2: in-path placements + endpoint purity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="module")
async def test_inpath_placements_and_endpoint_purity(impair_lab: Lab) -> None:
    """``impair_link`` on ``dataplane`` lands both directions on test3 (the
    in-path middlebox) only -- test1's own interface stays untouched -- and
    still moves real RTT; ``repair_link`` heals it."""
    test1 = impair_lab.hosts[_TEST1]
    baseline = await _avg_rtt_ms(test1, _TEST2_VLAN_IP)

    report = await impair_link(
        impair_lab, ident="dataplane", params=ImpairmentParams(delay_ms=100.0)
    )
    try:
        assert all(p.placement.host_id == _TEST3 for p in report.applied), (
            f"in-path placements must all land on test3, got "
            f"{[p.placement.host_id for p in report.applied]!r}"
        )
        assert {p.placement.netdev for p in report.applied} == {_VLAN100_DEV, _VLAN200_DEV}, (
            f"expected test3's two facing netdevs, got "
            f"{[p.placement.netdev for p in report.applied]!r}"
        )

        impaired = await _avg_rtt_ms(test1, _TEST2_VLAN_IP)
        delta = impaired - baseline
        assert delta >= _RTT_DELTA_MIN_MS, (
            f"expected >={_RTT_DELTA_MIN_MS}ms RTT delta from 100ms delay each way, got "
            f"{delta:.1f}ms (baseline={baseline:.1f}ms, impaired={impaired:.1f}ms)"
        )

        # purity: the in-path target's own facing netdev stays pure -- the whole
        # point of in-path mode is that the impairment lives on the middlebox.
        purity = await exec_own(
            test1, f"tc qdisc show dev {_VLAN100_DEV}", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
        )
        assert parse_qdisc_show(purity.output) is None, (
            f"test1's {_VLAN100_DEV} must stay pure in in-path mode, got: {purity.output!r}"
        )
    finally:
        await repair_link(impair_lab, ident="dataplane")

    healed = await _avg_rtt_ms(test1, _TEST2_VLAN_IP)
    assert abs(healed - baseline) <= _RTT_RESTORE_TOLERANCE_MS, (
        f"expected RTT back within {_RTT_RESTORE_TOLERANCE_MS}ms of baseline after repair, got "
        f"{healed:.1f}ms (baseline={baseline:.1f}ms)"
    )


# ---------------------------------------------------------------------------
# Test 3: expire self-heals
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="module")
async def test_expire_self_heals(impair_lab: Lab) -> None:
    """An ``expire``d impairment clears itself off the kernel (a->b direction)
    within the timer window, and its tagged timer process is gone with it."""
    test1 = impair_lab.hosts[_TEST1]
    await impair_link(
        impair_lab, ident="edge", params=ImpairmentParams(delay_ms=100.0), expire=_EXPIRE_SECONDS
    )
    try:
        states = await read_link_states(impair_lab)
        edge_state = next(s for s in states if s.link.id == "edge")
        a_to_b = edge_state.by_direction[FlowDirection.A_TO_B]
        assert a_to_b is not None, "a->b direction unreadable"
        assert a_to_b.whole == ImpairmentParams(delay_ms=100.0)

        async def _a_to_b_healed() -> bool:
            nonlocal edge_state
            states = await read_link_states(impair_lab)
            edge_state = next(s for s in states if s.link.id == "edge")
            direction = edge_state.by_direction[FlowDirection.A_TO_B]
            return direction is not None and direction.whole is None and not direction.scoped

        # Sleep-first: the impairment cannot have expired at t=0 (the timer is
        # still counting down), so the first probe is worth nothing.
        await wait_for_async(
            _a_to_b_healed,
            _EXPIRE_POLL_MAX,
            interval=_EXPIRE_POLL_INTERVAL,
            probe_first=False,
            on_timeout=lambda: (
                f"link 'edge' a->b did not self-heal within {_EXPIRE_POLL_MAX}s: "
                f"{edge_state.by_direction!r}"
            ),
        )

        ps_result = await exec_own(
            test1, IMPAIR_PS_COMMAND, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
        )
        timers = [
            t for t in impair_timers_listed(ps_result.output, test1.id) if t.link_id == "edge"
        ]
        assert not timers, f"expire timer for 'edge' still running on test1: {timers!r}"
    finally:
        await repair_link(impair_lab, ident="edge")


# ---------------------------------------------------------------------------
# Test 4: merge over re-impair + out-of-band clear
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="module")
async def test_merge_and_out_of_band_clear(impair_lab: Lab) -> None:
    """A second ``impair_link`` merges onto the first's kernel state, using an
    AWKWARD rate tc canonicalizes on display -- so this permanently guards the
    canonicalization fix: ``rate 10mbps`` is 10 MB/s, which tc reads back as
    ``80Mbit`` (bytes -> bits, x8). ``read_link_states`` must match by MEANING
    via ``equivalent()`` -- a spelling comparison would false-fail -- and an
    out-of-band ``tc qdisc del`` is observed truth, reflected immediately.

    The FIRST impair also permanently guards the tick-quantization tolerance
    fix (final-review residual, 2026-07-10): it uses ``delay 0.7`` (700us),
    the previously-failing sub-ms value. netem quantizes delay to 64ns kernel
    ticks, and this bed reads ``delay 0.7ms`` back as ``0.699ms`` -- a genuine
    ~1us kernel-tick delta, not a spelling reformat. Before the fix, this
    impair's own post-apply verify (inside ``impair_link``, comparing via
    ``equivalent()``) false-failed on exactly this value, applied, then
    rolled back. That verify now passing IS the live proof that
    ``equivalent()``'s time-field tolerance (``max(2us, 0.5%)``) absorbs the
    quantization delta without masking a real mismatch.
    """
    test1 = impair_lab.hosts[_TEST1]
    # Sub-ms delay: establishes a base for the merge to layer onto, AND is
    # the live tolerance proof -- this impair's own post-apply verify reads
    # the tick-quantized value back and must accept it via equivalent().
    await impair_link(
        impair_lab, ident="edge", params=ImpairmentParams(delay_ms=0.7), from_host=_TEST1
    )
    # mbps is BYTES/s in tc: 10mbps -> 80Mbit on read-back; plus a plain loss.
    # Without canonicalization the SECOND impair's own verify would false-fail
    # here (merged rate "10mbps" vs observed "80Mbit"), before we ever read state.
    await impair_link(
        impair_lab,
        ident="edge",
        params=ImpairmentParams(loss_pct=5.0, rate="10mbps"),
        from_host=_TEST1,
    )
    try:
        states = await read_link_states(impair_lab)
        edge_state = next(s for s in states if s.link.id == "edge")
        observed_state = edge_state.by_direction[FlowDirection.A_TO_B]
        assert observed_state is not None, "a->b direction unreadable"
        observed = observed_state.whole
        assert observed is not None, "expected the merged impairment to be present on the kernel"
        expected = ImpairmentParams(delay_ms=0.7, loss_pct=5.0, rate="10mbps")
        assert equivalent(a=observed, b=expected), (
            "merged kernel state must match by MEANING despite tc canonicalization "
            f"(rate 10mbps->80Mbit) and tick quantization (delay 0.7ms->0.699ms): "
            f"observed {observed!r}, expected {expected!r}"
        )

        # An operator running tc directly, no otto involved.
        oob = (
            await test1.run(f"tc qdisc del dev {_VLAN100_DEV} root", sudo=True, log=LogMode.QUIET)
        ).only
        assert oob.is_ok, f"out-of-band tc qdisc del on test1 failed: {oob.output!r}"

        states = await read_link_states(impair_lab)
        edge_state = next(s for s in states if s.link.id == "edge")
        healed_state = edge_state.by_direction[FlowDirection.A_TO_B]
        assert healed_state is not None, "a->b direction unreadable"
        assert healed_state.whole is None, (
            "read_link_states must reflect the out-of-band clear, not stale otto-side state: "
            f"{healed_state!r}"
        )
        assert not healed_state.scoped, (
            "read_link_states must reflect the out-of-band clear, not stale otto-side state: "
            f"{healed_state!r}"
        )
    finally:
        await repair_link(impair_lab, ident="edge")  # no-op clean: a->b already clear out-of-band


async def _dev_qdisc_text(host: UnixHost, dev: str) -> str:
    """``tc qdisc show dev <dev>`` on *host*, read with the test's own session."""
    cmd = f"tc qdisc show dev {dev}"
    result = await exec_own(host, cmd, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET)
    assert result.is_ok, f"{cmd} failed on {host.id}: {result.output!r}"
    return result.output


@pytest.mark.asyncio(loop_scope="module")
async def test_a_whole_impairment_carries_otto_handle_and_a_legacy_root_is_taken_over(
    impair_lab: Lab,
) -> None:
    """The kernel shows otto's handle on the root otto writes. A root placed
    without it (the form older otto wrote) on a link's own netdev reads as
    impaired, and one ``impair_link`` over it leaves a root with the handle."""
    test1 = impair_lab.hosts[_TEST1]
    try:
        report = await impair_link(
            impair_lab, ident="edge", params=ImpairmentParams(delay_ms=5.0), from_host=_TEST1
        )
        # eth1.100 carries no connection otto depends on (only this module
        # uses it), so no guard is built: nothing is exempt and the tree is
        # the plain netem root (#596).
        assert [a.exempt for a in report.applied] == [[]], report.applied
        shown = await _dev_qdisc_text(test1, _VLAN100_DEV)
        assert "netem 6f74: root" in shown, f"otto's handle missing from the root: {shown!r}"
        assert "prio" not in shown, f"a guard was built on an unprotected netdev: {shown!r}"
        await repair_link(impair_lab, ident="edge")

        await _root(test1, f"tc qdisc replace dev {_VLAN100_DEV} root netem delay 5ms")
        states = await read_link_states(impair_lab)
        edge_state = next(s for s in states if s.link.id == "edge")
        legacy = edge_state.by_direction[FlowDirection.A_TO_B]
        assert legacy is not None, "a->b direction unreadable"
        assert legacy.whole == ImpairmentParams(delay_ms=5.0), (
            f"a root without otto's handle on a link netdev must read as impaired: {legacy!r}"
        )

        await impair_link(
            impair_lab, ident="edge", params=ImpairmentParams(delay_ms=10.0), from_host=_TEST1
        )
        shown = await _dev_qdisc_text(test1, _VLAN100_DEV)
        assert "netem 6f74: root" in shown, f"the legacy root was not rewritten: {shown!r}"
    finally:
        await repair_link(impair_lab, ident="edge")


async def _qdisc_text(host: UnixHost) -> str:
    """``tc qdisc show`` for each interface this module's links place on, on *host*.

    Only those: other tests use the same host at the same time, and a container
    one of them starts adds an interface to the host-wide listing.
    """
    return "".join([await _dev_qdisc_text(host, dev) for dev in sorted(_VLAN_INTERFACES[host.id])])


@contextlib.asynccontextmanager
async def _unmarked(lab: Lab, *host_ids: str) -> AsyncIterator[None]:
    """Take ``netem_capable`` off *host_ids* for a block, then repair ``edge`` and put it back.

    The flag is overridden on the loaded host, not in the bed's lab data, so
    the rest of the module sees the bed as declared. ``edge`` is repaired
    before the flag comes back: a marked host is placed on its own end. With
    neither end marked nothing could be impaired, and a repair is refused.
    """
    hosts = [lab.hosts[host_id] for host_id in host_ids]
    was = [host.netem_capable for host in hosts]
    for host in hosts:
        host.netem_capable = False
    try:
        yield
    finally:
        try:
            if {_TEST1, _TEST3} - set(host_ids):
                await repair_link(lab, ident="edge")
        finally:
            for host, flag in zip(hosts, was, strict=True):
                host.netem_capable = flag


async def _ping_stats(host: UnixHost, target_ip: str) -> PingStats | None:
    """Ten pings from *host* to *target_ip*, read as ``otto link check`` reads its own."""
    ping = ping_command(target_ip, count=10, interval=0.2)
    result = await exec_own(host, ping, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET)
    return parse_ping(result.output)


def _assert_delayed(baseline: PingStats | None, now: PingStats | None, by_ms: float) -> None:
    """The round trip grew by *by_ms*, as ``otto link check`` judges a delay."""
    judged = judge_delay(baseline, now, by_ms)
    assert judged.verdict is Verdict.PASS, (judged, baseline, now)


async def _nothing_received(host: UnixHost) -> bool:
    """Whether *host* has no hook on its ``eth1.100`` and no device of otto's for it."""
    if any(own.netdev == _VLAN100_DEV for own in own_devices(await read_links(host, strict=True))):
        return False
    return "ingress" not in await _dev_qdisc_text(host, _VLAN100_DEV)


async def _edge_direction(lab: Lab, direction: FlowDirection) -> DirectionState:
    """What otto reads for one direction of ``edge``."""
    (edge,) = [s for s in await read_link_states(lab) if s.link.id == "edge"]
    read = edge.by_direction[direction]
    assert read is not None, f"{direction} unreadable: {edge!r}"
    return read


@pytest.mark.asyncio(loop_scope="module")
async def test_a_link_with_one_marked_end_is_impaired_in_both_directions(
    impair_lab: Lab,
) -> None:
    """With only test1 marked, test1's end carries both directions of ``edge``.

    The round trip grows by both delays, what otto reads is what ``tc`` and
    ``ip`` show, and the unmarked host's qdiscs do not change.
    """
    test1, test3 = impair_lab.hosts[_TEST1], impair_lab.hosts[_TEST3]
    before = await _qdisc_text(test3)
    baseline = await _ping_stats(test1, _TEST3_VLAN100_IP)
    delay = ImpairmentParams(delay_ms=100.0)
    async with _unmarked(impair_lab, _TEST3):
        report = await impair_link(impair_lab, ident="edge", params=delay, expire=_LONG_EXPIRE)
        assert [p.placement.describe() for p in report.applied] == [
            f"{_TEST1}/{_VLAN100_DEV}",
            f"{_TEST1}/{_VLAN100_DEV} (in)",
        ]
        _assert_delayed(baseline, await _ping_stats(test1, _TEST3_VLAN100_IP), 200.0)
        for direction in FlowDirection.A_TO_B, FlowDirection.B_TO_A:
            assert (await _edge_direction(impair_lab, direction)).whole == delay

        # The same state, from the host's own tools.
        links = await read_links(test1, strict=True)
        side = await read_receive_side(test1, _VLAN100_DEV, links=links)
        assert (side.hook, side.feeds) == (HookKind.OURS, True), side
        assert side.info is not None
        assert side.info.up
        assert own_devices(links) == [OwnDevice(side.device, _VLAN100_DEV, trial=False)]
        assert "qdisc ingress ffff:" in await _dev_qdisc_text(test1, _VLAN100_DEV)
        assert "netem 6f74: root" in await _dev_qdisc_text(test1, side.device)
        filters = await exec_own(
            test1,
            f"tc filter show dev {_VLAN100_DEV} parent ffff:",
            timeout=_HOST_CMD_TIMEOUT,
            log=LogMode.QUIET,
        )
        assert f"mirred (Egress Redirect to device {side.device})" in filters.output

        repaired = await repair_link(impair_lab, ident="edge")
        assert len(repaired.cleared) == 2, repaired
        assert await _nothing_received(test1)
    assert await _qdisc_text(test3) == before


@pytest.mark.parametrize("from_host", [_TEST1, _TEST3])
@pytest.mark.asyncio(loop_scope="module")
async def test_each_direction_of_a_link_with_one_marked_end_works_alone(
    impair_lab: Lab, from_host: str
) -> None:
    """One direction adds its delay once, so neither side only looks as if it worked."""
    test1 = impair_lab.hosts[_TEST1]
    baseline = await _ping_stats(test1, _TEST3_VLAN100_IP)
    async with _unmarked(impair_lab, _TEST3):
        report = await impair_link(
            impair_lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=100.0),
            from_host=from_host,
            expire=_LONG_EXPIRE,
        )
        assert [p.placement.host_id for p in report.applied] == [_TEST1]
        _assert_delayed(baseline, await _ping_stats(test1, _TEST3_VLAN100_IP), 100.0)
        assert await _nothing_received(test1) is (from_host == _TEST1)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_port_of_the_received_traffic_is_delayed_and_another_is_not(
    impair_lab: Lab,
) -> None:
    """A port selector on what test1 receives slows the replies of that port only."""
    test1, test3 = impair_lab.hosts[_TEST1], impair_lab.hosts[_TEST3]
    sel = Selector(port=_SCOPED_PORT, proto="tcp")
    await _start_echo(test3, _SCOPED_PORT, _CLEAN_PORT)
    try:
        base_scoped = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _SCOPED_PORT)
        base_clean = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _CLEAN_PORT)
        async with _unmarked(impair_lab, _TEST3):
            await impair_link(
                impair_lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=_SCOPED_DELAY_MS),
                from_host=_TEST3,
                selector=sel,
                expire=_LONG_EXPIRE,
            )
            slow = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _SCOPED_PORT) - base_scoped
            fast = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _CLEAN_PORT) - base_clean
            assert slow >= _TCP_DELTA_MIN_MS, (slow, fast)
            assert fast < _TCP_DELTA_MIN_MS, (slow, fast)
            read = await _edge_direction(impair_lab, FlowDirection.B_TO_A)
            assert set(read.scoped) == {sel}, read
        assert await _nothing_received(test1)
    finally:
        await _stop_echo(test3, _SCOPED_PORT, _CLEAN_PORT)


@pytest.mark.asyncio(loop_scope="module")
async def test_an_expired_impairment_of_the_received_traffic_leaves_nothing(
    impair_lab: Lab,
) -> None:
    """The timer takes away the redirect and the device, not only the delay."""
    test1 = impair_lab.hosts[_TEST1]
    async with _unmarked(impair_lab, _TEST3):
        await impair_link(
            impair_lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=100.0),
            from_host=_TEST3,
            expire=_EXPIRE_SECONDS,
        )
        (group,) = await _edge_timers(test1, None, Way.IN)

        async def _gone() -> bool:
            # The timer's shell and whatever it runs end last, so they are waited for too.
            return await _nothing_received(test1) and group not in await timer_groups(test1)

        await wait_for_async(
            _gone,
            _EXPIRE_POLL_MAX,
            interval=_EXPIRE_POLL_INTERVAL,
            probe_first=False,
            on_timeout="the timer left the redirect, the device or itself on test1",
        )


@pytest.mark.asyncio(loop_scope="module")
async def test_an_expired_port_of_the_received_traffic_leaves_the_other_port(
    impair_lab: Lab,
) -> None:
    """The timer of one selector takes only its own; the last one's takes the rest."""
    test1 = impair_lab.hosts[_TEST1]
    keep, expiring = (Selector(port=p, proto="tcp") for p in (_SCOPED_PORT, _CLEAN_PORT))
    async with _unmarked(impair_lab, _TEST3):
        for selector, expire in ((keep, _LONG_EXPIRE), (expiring, _EXPIRE_SECONDS)):
            await impair_link(
                impair_lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=50.0),
                from_host=_TEST3,
                selector=selector,
                expire=expire,
            )
        (group,) = await _edge_timers(test1, expiring, Way.IN)

        async def _ended() -> bool:
            return group not in await timer_groups(test1)

        await wait_for_async(
            _ended,
            _EXPIRE_POLL_MAX,
            interval=_EXPIRE_POLL_INTERVAL,
            probe_first=False,
            on_timeout="the timer of the expiring port still runs on test1",
        )
        read = await _edge_direction(impair_lab, FlowDirection.B_TO_A)
        assert set(read.scoped) == {keep}, read
        assert (await read_receive_side(test1, _VLAN100_DEV)).hook is HookKind.OURS
        assert len(await _edge_timers(test1, keep, Way.IN)) == 1

        await impair_link(
            impair_lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=50.0),
            from_host=_TEST3,
            selector=keep,
            expire=_EXPIRE_SECONDS,
        )

        async def _nothing_left() -> bool:
            timers = await _edge_timers(test1, keep, Way.IN)
            return timers == [] and await _nothing_received(test1)

        await wait_for_async(
            _nothing_left,
            _EXPIRE_POLL_MAX,
            interval=_EXPIRE_POLL_INTERVAL,
            probe_first=False,
            on_timeout="the last port's timer left the redirect, the device or itself on test1",
        )


@pytest.mark.asyncio(loop_scope="module")
async def test_received_traffic_impaired_for_a_link_that_left_the_lab_is_listed_and_swept(
    impair_lab: Lab,
) -> None:
    """The device names what it serves, so neither ``list`` nor the sweep needs the link."""
    test1 = impair_lab.hosts[_TEST1]
    async with _unmarked(impair_lab, _TEST3):
        await impair_link(
            impair_lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=50.0),
            from_host=_TEST3,
            expire=_LONG_EXPIRE,
        )
        links = list(impair_lab.links)
        impair_lab.links[:] = [link for link in links if link.name != "edge"]
        try:
            where = f"{_TEST1}/{_VLAN100_DEV} (in)"
            found = await unaccounted_sites(impair_lab, await read_link_states(impair_lab))
            assert (RECEIVED, True) in [(s.kind, s.dirty) for s in found if s.where == where], found

            sweep = await repair_all(lab=impair_lab)
            assert where in sweep.interfaces, sweep
            assert sweep.failures == [], sweep
        finally:
            impair_lab.links[:] = links
        assert await _nothing_received(test1)
        assert await _edge_timers(test1, None, Way.IN) == []


@pytest.mark.asyncio(loop_scope="module")
async def test_received_traffic_is_not_impaired_beside_a_users_clsact(impair_lab: Lab) -> None:
    """The direction is refused, and the hook is as it was."""
    test1 = impair_lab.hosts[_TEST1]
    async with _unmarked(impair_lab, _TEST3):
        await _root(test1, f"tc qdisc add dev {_VLAN100_DEV} clsact")
        try:
            before = await _dev_qdisc_text(test1, _VLAN100_DEV)
            assert "qdisc clsact ffff:" in before
            with pytest.raises(ValueError, match="has an ingress hook otto did not create"):
                await impair_link(
                    impair_lab,
                    ident="edge",
                    params=ImpairmentParams(delay_ms=50.0),
                    from_host=_TEST3,
                    expire=_LONG_EXPIRE,
                )
            assert await _dev_qdisc_text(test1, _VLAN100_DEV) == before
            assert await _edge_timers(test1, None, Way.IN) == []
        finally:
            await _root_best_effort(test1, f"tc qdisc del dev {_VLAN100_DEV} clsact")
        assert await _nothing_received(test1)


@pytest.mark.asyncio(loop_scope="module")
async def test_repair_removes_a_device_that_nothing_redirects_to(impair_lab: Lab) -> None:
    """An impairment that was killed half way leaves a device; ``repair`` takes it away."""
    test1 = impair_lab.hosts[_TEST1]
    async with _unmarked(impair_lab, _TEST3):
        device = (await read_receive_side(test1, _VLAN100_DEV)).device
        for command in device_commands(device):
            await _root(test1, command)
        read = await _edge_direction(impair_lab, FlowDirection.B_TO_A)
        assert read.leftover, read
        repaired = await repair_link(impair_lab, ident="edge")
        assert [p.describe() for p in repaired.cleared] == [f"{_TEST1}/{_VLAN100_DEV} (in)"]
        assert await _nothing_received(test1)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_link_with_no_marked_end_is_refused_and_never_touched(impair_lab: Lab) -> None:
    """With neither end marked ``netem_capable``, ``edge`` is refused with the one
    sentence, and neither the refusal nor the sweeps change either host's qdiscs."""
    test1, test3 = impair_lab.hosts[_TEST1], impair_lab.hosts[_TEST3]
    before = await _qdisc_text(test1) + await _qdisc_text(test3)
    async with _unmarked(impair_lab, _TEST1, _TEST3):
        with pytest.raises(ValueError, match="not marked netem_capable"):
            await impair_link(impair_lab, ident="edge", params=ImpairmentParams(delay_ms=10.0))
        sweep = await repair_all(lab=impair_lab)
        assert sweep.failures == [], sweep.failures
        assert [s for s in sweep.skipped if s.startswith("edge: ")] == [], sweep.skipped
        states = await read_link_states(impair_lab)
        edge = next(s for s in states if s.link.id == "edge")
        assert not edge.impairable
        assert "is not marked netem_capable" in (edge.refusal or ""), edge.refusal
    assert await _qdisc_text(test1) + await _qdisc_text(test3) == before


# ---------------------------------------------------------------------------
# Test 6: scoped read-back equivalence + repair to pristine
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="module")
async def test_scoped_impair_readback_and_pristine_repair(impair_lab: Lab) -> None:
    """A scoped impair round-trips through kernel read-back by MEANING, and a
    bare repair returns the netdev to pristine (no root qdisc artifacts)."""

    test1 = impair_lab.hosts[_TEST1]
    sel = Selector(port=_SCOPED_PORT, proto="tcp")
    report = await impair_link(
        impair_lab,
        ident="edge",
        params=ImpairmentParams(delay_ms=_SCOPED_DELAY_MS),
        from_host=_TEST1,
        selector=sel,
    )
    try:
        assert report.applied[0].selector == sel
        states = await read_link_states(impair_lab)
        edge_state = next(s for s in states if s.link.id == "edge")
        a = edge_state.by_direction[FlowDirection.A_TO_B]
        assert isinstance(a, DirectionState)
        assert set(a.scoped) == {sel}
        assert equivalent(a=a.scoped[sel], b=ImpairmentParams(delay_ms=_SCOPED_DELAY_MS))
        assert a.whole is None
        assert not a.foreign
    finally:
        await repair_link(impair_lab, ident="edge")
    qdisc = await exec_own(
        test1, f"tc qdisc show dev {_VLAN100_DEV}", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
    )
    line = qdisc.output.splitlines()[0] if qdisc.output else ""
    assert "prio 1:" not in line, f"expected pristine root after bare repair, got: {qdisc.output!r}"
    assert "netem" not in line, f"expected pristine root after bare repair, got: {qdisc.output!r}"


@pytest.mark.asyncio(loop_scope="module")
async def test_a_port_impairment_works_beside_a_users_clsact(impair_lab: Lab) -> None:
    """A user's own ``clsact`` hook on the netdev does not stop a port-scoped
    impairment: it is applied, read back and repaired, and the hook is still there."""
    test1 = impair_lab.hosts[_TEST1]
    sel = Selector(port=_SCOPED_PORT, proto="tcp")
    hook = "qdisc clsact ffff: parent ffff:fff1"
    await _root(test1, f"tc qdisc add dev {_VLAN100_DEV} clsact")
    try:
        assert hook in await _dev_qdisc_text(test1, _VLAN100_DEV)
        await impair_link(
            impair_lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=_SCOPED_DELAY_MS),
            from_host=_TEST1,
            selector=sel,
        )
        states = await read_link_states(impair_lab)
        edge_state = next(s for s in states if s.link.id == "edge")
        a = edge_state.by_direction[FlowDirection.A_TO_B]
        assert isinstance(a, DirectionState)
        assert not a.foreign
        assert set(a.scoped) == {sel}
        assert equivalent(a=a.scoped[sel], b=ImpairmentParams(delay_ms=_SCOPED_DELAY_MS))

        await repair_link(impair_lab, ident="edge")
        shown = await _dev_qdisc_text(test1, _VLAN100_DEV)
        assert hook in shown, f"the repair removed the user's hook: {shown!r}"
        assert "netem" not in shown, f"the repair left the impairment: {shown!r}"
    finally:
        # The hook goes first, so the repair can read the tree whatever failed above.
        await _root_best_effort(test1, f"tc qdisc del dev {_VLAN100_DEV} clsact")
        await repair_link(impair_lab, ident="edge")


# ---------------------------------------------------------------------------
# Test 7: differential traffic proof + two concurrent selectors
# ---------------------------------------------------------------------------


async def _stop_echo(host: UnixHost, *ports: int) -> None:
    """Stop the echo listeners on *ports* of *host*, if they run."""
    for port in ports:
        # argv_pattern: the plain text would also match the shell that runs pkill.
        await _root_best_effort(host, f"pkill -f '{argv_pattern(f'TCP4-LISTEN:{port}')}'")


async def _start_echo(host: UnixHost, *ports: int) -> None:
    """Start a TCP echo listener on each of *ports* of *host*, replacing one that is there.

    It returns once each of them listens. When it fails, none is left.
    """
    await _stop_echo(host, *ports)

    async def _listening() -> bool:
        shown = await exec_own(host, "ss -ltn", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET)
        return all(f":{port} " in shown.output for port in ports)

    try:
        for port in ports:
            await host.exec(
                f"setsid socat TCP4-LISTEN:{port},fork,reuseaddr EXEC:cat "
                "</dev/null >/dev/null 2>&1 &",
                timeout=_HOST_CMD_TIMEOUT,
                log=LogMode.QUIET,
            )
        await wait_for_async(
            _listening,
            _HOST_CMD_TIMEOUT,
            on_timeout=f"no echo listener on every one of {ports} of {host.id}",
        )
    except BaseException:
        await _stop_echo(host, *ports)
        raise


async def _tcp_rtt_ms(host: UnixHost, target_ip: str, port: int) -> float:
    """Wall-clock ms for one tiny TCP echo exchange, timed ON the host so ssh
    overhead cancels out of the differential comparison."""
    cmd = (
        "python3 - <<'EOF'\n"
        "import socket, time\n"
        f"t0 = time.monotonic()\n"
        f"s = socket.create_connection(('{target_ip}', {port}), timeout=10)\n"
        "s.sendall(b'x')\n"
        "s.recv(1)\n"
        "s.close()\n"
        "print((time.monotonic() - t0) * 1000)\n"
        "EOF"
    )
    result = await exec_own(host, cmd, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET)
    assert result.is_ok, f"tcp echo to {target_ip}:{port} failed: {result.output!r}"
    return float(result.output)


@pytest.mark.asyncio(loop_scope="module")
async def test_scoped_differential_and_two_selectors(impair_lab: Lab) -> None:
    """The impaired port is measurably slower than an unimpaired port on the
    SAME link (the spec's differential traffic proof), and a second concurrent
    selector applies independently."""

    test1 = impair_lab.hosts[_TEST1]
    test3 = impair_lab.hosts[_TEST3]
    await _start_echo(test3, _SCOPED_PORT, _CLEAN_PORT)
    try:
        base_scoped = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _SCOPED_PORT)
        base_clean = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _CLEAN_PORT)

        await impair_link(
            impair_lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=_SCOPED_DELAY_MS),
            selector=Selector(port=_SCOPED_PORT, proto="tcp"),
        )
        try:
            impaired = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _SCOPED_PORT)
            clean = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _CLEAN_PORT)
            delta = impaired - base_scoped
            assert delta >= _TCP_DELTA_MIN_MS, (
                f"impaired port {_SCOPED_PORT} should be >= {_TCP_DELTA_MIN_MS}ms slower "
                f"(baseline {base_scoped:.1f}ms, impaired {impaired:.1f}ms)"
            )
            assert clean - base_clean < _TCP_DELTA_MIN_MS, (
                f"unimpaired port {_CLEAN_PORT} must stay fast "
                f"(baseline {base_clean:.1f}ms, now {clean:.1f}ms)"
            )

            await impair_link(
                impair_lab,
                ident="edge",
                params=ImpairmentParams(loss_pct=5.0),
                selector=Selector(port=_CLEAN_PORT, proto="tcp"),
            )
            states = await read_link_states(impair_lab)
            edge_state = next(s for s in states if s.link.id == "edge")
            a = edge_state.by_direction[FlowDirection.A_TO_B]
            assert isinstance(a, DirectionState)
            assert set(a.scoped) == {
                Selector(port=_SCOPED_PORT, proto="tcp"),
                Selector(port=_CLEAN_PORT, proto="tcp"),
            }
        finally:
            await repair_link(impair_lab, ident="edge")
    finally:
        await _stop_echo(test3, _SCOPED_PORT, _CLEAN_PORT)


@pytest.mark.asyncio(loop_scope="module")
async def test_range_dst_selector_live(impair_lab: Lab) -> None:
    """A fresh connect + echo is two round trips, each crossing the dst-matched direction
    once (~2x delay); a both-sides selector would cross it four times (~4x delay). A
    same-scope overlap is refused live without touching the tree; repair returns the
    netdev to pristine."""

    test1 = impair_lab.hosts[_TEST1]
    test3 = impair_lab.hosts[_TEST3]
    sel = Selector(port=_SCOPED_PORT - 1, proto="tcp", end=_SCOPED_PORT, side="dst")
    await _start_echo(test3, _SCOPED_PORT, _CLEAN_PORT)
    try:
        base_scoped = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _SCOPED_PORT)
        base_clean = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _CLEAN_PORT)
        # both directions: a->b (test1) sees dport 5201 requests; b->a (test3)
        # sees replies with sport 5201 — which a dst-only selector must NOT match.
        await impair_link(
            impair_lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=_SCOPED_DELAY_MS),
            selector=sel,
        )
        try:
            impaired = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _SCOPED_PORT)
            clean = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _CLEAN_PORT)
            delta = impaired - base_scoped
            assert 2 * _SCOPED_DELAY_MS - 50.0 <= delta < 3 * _SCOPED_DELAY_MS, (
                f"a fresh connect + echo is two round trips, each crossing the dst-matched "
                f"direction once (~{2 * _SCOPED_DELAY_MS:.0f}ms expected; baseline "
                f"{base_scoped:.1f}ms, impaired {impaired:.1f}ms)"
            )
            assert clean - base_clean < _TCP_DELTA_MIN_MS, (
                f"port {_CLEAN_PORT} is outside the range and must stay fast "
                f"(baseline {base_clean:.1f}ms, now {clean:.1f}ms)"
            )
            states = await read_link_states(impair_lab)
            a = next(s for s in states if s.link.id == "edge").by_direction[FlowDirection.A_TO_B]
            assert isinstance(a, DirectionState)
            assert set(a.scoped) == {sel}

            with pytest.raises(ValueError, match="same scope"):
                await impair_link(
                    impair_lab,
                    ident="edge",
                    params=ImpairmentParams(loss_pct=1.0),
                    selector=Selector(port=_SCOPED_PORT, proto="tcp", side="dst"),
                )
            states = await read_link_states(impair_lab)
            a = next(s for s in states if s.link.id == "edge").by_direction[FlowDirection.A_TO_B]
            assert isinstance(a, DirectionState)
            assert set(a.scoped) == {sel}, "a refused collision must leave the tree untouched"
        finally:
            await repair_link(impair_lab, ident="edge", selector=sel)
        qdisc = await exec_own(
            test1, f"tc qdisc show dev {_VLAN100_DEV}", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
        )
        first = qdisc.output.splitlines()[0] if qdisc.output else ""
        assert "prio 1:" not in first, qdisc.output
        assert "netem" not in first, qdisc.output
    finally:
        await _stop_echo(test3, _SCOPED_PORT, _CLEAN_PORT)


# ---------------------------------------------------------------------------
# Test 8: per-selector expiry clears only its selector
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="module")
async def test_scoped_expire_clears_only_its_selector(impair_lab: Lab) -> None:
    """--expire on one selector self-heals just that selector; its sibling and
    the scoped root survive until an explicit repair."""

    test1 = impair_lab.hosts[_TEST1]
    keep, expire_sel = (
        Selector(port=_SCOPED_PORT, proto="tcp"),
        Selector(port=_CLEAN_PORT, proto="tcp"),
    )
    await impair_link(
        impair_lab,
        ident="edge",
        params=ImpairmentParams(delay_ms=50.0),
        from_host=_TEST1,
        selector=keep,
    )
    try:
        await impair_link(
            impair_lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=80.0),
            from_host=_TEST1,
            selector=expire_sel,
            expire=_EXPIRE_SECONDS,
        )
        remaining: set = set()

        async def _only_keep_survives() -> bool:
            nonlocal remaining
            states = await read_link_states(impair_lab)
            edge_state = next(s for s in states if s.link.id == "edge")
            a = edge_state.by_direction[FlowDirection.A_TO_B]
            remaining = set(a.scoped) if isinstance(a, DirectionState) else set()
            return remaining == {keep}

        # Sleep-first: the selector's expiry timer is still counting down at
        # t=0, so the first probe is worth nothing.
        await wait_for_async(
            _only_keep_survives,
            _EXPIRE_POLL_MAX,
            interval=_EXPIRE_POLL_INTERVAL,
            probe_first=False,
            on_timeout=lambda: (
                f"expected only {keep.describe()} to survive expiry, got "
                f"{sorted(s.describe() for s in remaining)!r}"
            ),
        )
        ps_result = await exec_own(
            test1, IMPAIR_PS_COMMAND, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
        )
        stale = [
            t
            for t in impair_timers_listed(ps_result.output, test1.id)
            if t.link_id == "edge" and t.selector == expire_sel
        ]
        assert not stale, f"expired selector's timer still running: {stale!r}"
    finally:
        await repair_link(impair_lab, ident="edge")


# ---------------------------------------------------------------------------
# Test 9: precedence — a strictly nested selector wins over its wide parent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="module")
async def test_narrower_nested_selector_outranks_its_wide_parent(impair_lab: Lab) -> None:
    """A wide range selector and a proto-narrowed selector strictly nested inside it compose
    (spec table: ``5200:5220`` + ``5200:5210/tcp`` composes) rather than collide. A probe to
    the narrower selector's own port must measure ITS delay, not the wide parent's and not
    their sum — the feature's headline promise, "predict which selector wins".

    Bounds, derived the same way as ``test_range_dst_selector_live``: a fresh connect + one
    echo is two round trips. That test's selector is dst-only, so each round trip crosses the
    delayed direction once (~2x delay; bounds ``2D-50 <= delta < 3D``). Neither selector here
    is side-scoped (both `--side` unset, matching source OR destination), so each round trip
    crosses the delayed direction on BOTH legs — request and reply — twice as many crossings
    as the dst-only case, hence ~4x delay (already observed live, not just derived: the
    both-sides selector in ``test_scoped_differential_and_two_selectors`` measures ~805ms at
    a 200ms delay). Scaling the dst-only test's identically-shaped fudge factor (a flat jitter
    allowance, one extra multiple of D as upper headroom) gives ``4D-100 <= delta < 5D``.

    The wide parent gets the LARGE delay (``_SCOPED_DELAY_MS`` = 200ms) and the nested
    selector the moderate one (``_NARROW_DELAY_MS`` = 60ms) -- not the other way around --
    specifically so every alternative outcome falls outside the narrow-wins window
    ``[4*60-100, 5*60)`` = ``[140, 300)``: no impairment lands at ~0ms, the wide parent
    winning lands at ~4*200 = 800ms, and even the two summed (never actually possible here --
    a packet is routed to exactly one classful band, never both) would land at ~4*260 =
    1040ms. All three are well clear of 300ms, so a measurement inside ``[140, 300)`` can only
    mean the narrower selector won.
    """

    test1 = impair_lab.hosts[_TEST1]
    test3 = impair_lab.hosts[_TEST3]
    wide = Selector(port=_WIDE_RANGE_LO, end=_WIDE_RANGE_HI)
    narrow = Selector(port=_NARROW_PORT, proto="tcp")
    await _start_echo(test3, _NARROW_PORT)
    try:
        baseline = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _NARROW_PORT)

        await impair_link(
            impair_lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=_SCOPED_DELAY_MS),
            selector=wide,
        )
        try:
            await impair_link(
                impair_lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=_NARROW_DELAY_MS),
                selector=narrow,
            )
            try:
                states = await read_link_states(impair_lab)
                edge_state = next(s for s in states if s.link.id == "edge")
                a = edge_state.by_direction[FlowDirection.A_TO_B]
                assert isinstance(a, DirectionState)
                assert set(a.scoped) == {wide, narrow}, (
                    "both selectors must coexist, un-merged, in otto's own state"
                )
                assert equivalent(a=a.scoped[wide], b=ImpairmentParams(delay_ms=_SCOPED_DELAY_MS))
                assert equivalent(a=a.scoped[narrow], b=ImpairmentParams(delay_ms=_NARROW_DELAY_MS))

                impaired = await _tcp_rtt_ms(test1, _TEST3_VLAN100_IP, _NARROW_PORT)
                delta = impaired - baseline
                lo, hi = 4 * _NARROW_DELAY_MS - 100.0, 5 * _NARROW_DELAY_MS
                assert lo <= delta < hi, (
                    f"port {_NARROW_PORT} is inside both {wide.describe()} and "
                    f"{narrow.describe()}; the narrower selector must win, giving a delta in "
                    f"[{lo:.0f}, {hi:.0f})ms -- got {delta:.1f}ms (baseline {baseline:.1f}ms, "
                    f"impaired {impaired:.1f}ms). No impairment (~0ms), the wide parent winning "
                    "(~800ms), and the two summed (~1040ms) are all rejected by this window."
                )
            finally:
                await repair_link(impair_lab, ident="edge", selector=narrow)
        finally:
            await repair_link(impair_lab, ident="edge", selector=wide)
        qdisc = await exec_own(
            test1, f"tc qdisc show dev {_VLAN100_DEV}", timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET
        )
        first = qdisc.output.splitlines()[0] if qdisc.output else ""
        assert "prio 1:" not in first, qdisc.output
        assert "netem" not in first, qdisc.output
    finally:
        await _stop_echo(test3, _NARROW_PORT)


# ---------------------------------------------------------------------------
# otto link check: the netem conformance survey, proven on the bed
# ---------------------------------------------------------------------------


def _show(report: LinkCheckReport) -> None:
    """Print *report* the way ``otto link check -v`` would, so a ``-s`` run records the rows."""
    from rich.console import Console

    from otto.check import render_sections
    from otto.link.check import link_sections

    render_sections(Console(width=160), link_sections(report), verbose=True)


async def _check_netns_left(host: UnixHost) -> str:
    """``otto-check-*`` namespaces still on *host* (empty when the check cleaned up)."""
    result = await exec_own(
        host,
        "ip netns list | grep otto-check- || true",
        timeout=_HOST_CMD_TIMEOUT,
        log=LogMode.QUIET,
    )
    return result.output


@pytest.mark.asyncio(loop_scope="module")
async def test_link_check_sandbox_passes_on_the_bed(impair_lab: Lab) -> None:
    """Every sandbox row passes on the modern-userland bed host, and nothing is left behind."""
    from otto.link import check_link
    from otto.link.check import FEATURES

    report = await check_link(lab=impair_lab, ident="edge", from_host=_TEST1)
    _show(report)
    (host,) = report.hosts
    assert host.host_id == _TEST1
    assert [r.feature for r in host.sandbox] == FEATURES
    bad = [r for r in host.sandbox if r.verdict is not Verdict.PASS]
    assert not bad, bad
    assert not await _check_netns_left(impair_lab.hosts[_TEST1])


@pytest.mark.asyncio(loop_scope="module")
async def test_link_check_live_passes_and_heals(impair_lab: Lab) -> None:
    """--live on edge: every live row passes, and the link is clean afterwards."""
    from otto.link import check_link
    from otto.link.check import FEATURES, LIVE_FEATURES

    report = await check_link(lab=impair_lab, ident="edge", live=True, from_host=_TEST1)
    _show(report)
    (host,) = report.hosts
    # Live rows come back in report (FEATURES) order, narrowed to the live ones.
    assert [r.feature for r in host.live] == [f for f in FEATURES if f in LIVE_FEATURES]
    bad = [r for r in host.live if r.verdict is not Verdict.PASS]
    assert not bad, bad
    states = await read_link_states(impair_lab)
    edge = next(s for s in states if s.link.id == "edge" or s.link.name == "edge")
    assert edge.by_direction == {d: DirectionState() for d in FlowDirection}, edge
    assert not edge.unreachable
    assert not edge.read_errors
    assert not await _check_netns_left(impair_lab.hosts[_TEST1])


@pytest.mark.asyncio(loop_scope="module")
async def test_link_check_sweeps_a_killed_runs_sandbox(impair_lab: Lab, monkeypatch) -> None:
    """A namespace left by a killed run is swept, named, and gone afterwards.

    The planted namespace is seconds old on the host's clock, and a real
    sweep leaves anything that young alone (the next test). So the sweep's
    age bound, ``otto.check.sweep.SWEEP_MIN_AGE_S``, is patched to -1 here,
    which even an age of 0 s is past: the planted namespace stands in for one
    left longer ago than the bound.
    """
    from otto.link import check_link
    from otto.link.sandbox import new_sandbox, setup_commands

    monkeypatch.setattr("otto.check.sweep.SWEEP_MIN_AGE_S", -1)
    test1 = impair_lab.hosts[_TEST1]
    stale = new_sandbox("dead00")
    try:
        for cmd in setup_commands(stale):
            await _root(test1, cmd)
        assert stale.name in await _check_netns_left(test1)
        report = await check_link(
            lab=impair_lab, ident="edge", from_host=_TEST1, features=["delay"]
        )
        swept = report.hosts[0].swept
        assert any(
            line.startswith(f"swept leftover sandbox {stale.name} on {_TEST1} (earlier or")
            for line in swept
        ), swept
        assert not await _check_netns_left(test1)
    finally:
        # A failed sweep must not leave the planted namespace for the next run.
        await _root_best_effort(test1, f"ip netns del {stale.name}")
        await _root_best_effort(test1, f"ip link del {stale.veth}")


@pytest.mark.asyncio(loop_scope="module")
async def test_link_check_leaves_a_sandbox_too_young_to_sweep(impair_lab: Lab) -> None:
    """A namespace seconds old may be a running check's: it is left, and the check still passes.

    Both sandboxes then sit on test1 at once. Each has its own /30, so this
    run's probes reach its own namespace, not the planted one, and ``delay``
    passes. The test removes the planted namespace itself afterwards.
    """
    import re

    from otto.link import check_link
    from otto.link.sandbox import new_sandbox, setup_commands

    test1 = impair_lab.hosts[_TEST1]
    young = new_sandbox("dead01")
    try:
        for cmd in setup_commands(young):
            await _root(test1, cmd)
        report = await check_link(
            lab=impair_lab, ident="edge", from_host=_TEST1, features=["delay"]
        )
        swept = report.hosts[0].swept
        assert any(
            re.fullmatch(
                rf"left {young.name} namespace on {_TEST1} \(created \d+ s ago — may be a "
                r"running check\)",
                line,
            )
            for line in swept
        ), swept
        verdicts = {r.feature: r.verdict for r in report.hosts[0].sandbox}
        assert verdicts.get("delay") is Verdict.PASS, report.hosts[0]
        assert set(verdicts.values()) == {Verdict.PASS}, report.hosts[0]
        assert young.name in await _check_netns_left(test1)
    finally:
        await _root_best_effort(test1, f"ip netns del {young.name}")
        await _root_best_effort(test1, f"ip link del {young.veth}")
    assert not await _check_netns_left(test1)


@pytest.mark.asyncio(loop_scope="module")
async def test_link_check_two_sandbox_runs_at_once_on_one_host_both_pass(impair_lab: Lab) -> None:
    """Two sandbox-only checks on test1 at once: both pass, and neither sweeps the other.

    Each check runs on its own ``Lab`` of freshly built hosts, as two otto
    processes (two terminals, or a CI job beside a person) would: a check's
    privileged commands use the host's one persistent shell session, which
    is not concurrency-safe within one host object. The second starts once
    the first's namespace exists on test1, so its sweep finds that namespace
    seconds old and must leave it. Each sandbox has its own /30, so each
    run's ``delay`` measures its own namespace. Not ``--live``: two live runs
    on one link impair the same interface, which the docs say not to do.
    """
    from otto.link import check_link

    second_lab = Lab(name="impair_e2e_second_check")
    watcher = _build_host(_TEST1)
    for ne in ("test1", "test2", "test3"):
        second_lab.add_host(_build_host(ne))
    second_lab.links.extend(impair_lab.links)
    try:
        assert not await _check_netns_left(watcher), "the bed must start clean"

        async def a_namespace_is_up() -> bool:
            return bool(await _check_netns_left(watcher))

        async def once_the_first_has_its_namespace() -> LinkCheckReport:
            await wait_for_async(
                a_namespace_is_up,
                timeout=30.0,
                interval=0.2,
                on_timeout="the first check never created its namespace on test1",
            )
            return await check_link(
                lab=second_lab, ident="edge", from_host=_TEST1, features=["delay"]
            )

        # Both run to the end, each with its own teardown, even when one raises.
        outcomes = await asyncio.gather(
            check_link(lab=impair_lab, ident="edge", from_host=_TEST1, features=["delay"]),
            once_the_first_has_its_namespace(),
            return_exceptions=True,
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
        first, second = outcomes
        assert isinstance(first, LinkCheckReport)
        assert isinstance(second, LinkCheckReport)
        for label, report in [("first", first), ("second", second)]:
            _show(report)
            (host,) = report.hosts
            verdicts = {r.feature: r.verdict for r in host.sandbox}
            assert verdicts == {"read-back": Verdict.PASS, "delay": Verdict.PASS}, (label, host)
            swept = [line for line in host.swept if line.startswith("swept")]
            assert not swept, (label, host.swept)
        assert any(line.startswith("left otto-check-") for line in second.hosts[0].swept), (
            "the second run's sweep saw the first's namespace, and left it",
            second.hosts[0].swept,
        )
        assert not await _check_netns_left(watcher)
    finally:
        hosts = [watcher, *second_lab.hosts.values()]
        await asyncio.gather(*(h.close() for h in hosts), return_exceptions=True)


# ---------------------------------------------------------------------------
# An end with no interface, placed by the route on the data path
# ---------------------------------------------------------------------------


_UNNAMED_DELAY_MS = 30.0


@pytest.mark.asyncio(loop_scope="module")
async def test_unnamed_end_resolved_by_route_on_data_path(impair_lab: Lab) -> None:
    """A link whose ends name no interface, on hosts that declare none, lands on the VLAN.

    The module's lab declares each host's VLAN interface, which the lab rule
    would use, so this test builds a lab of its own: test1 and test3 built
    WITHOUT ``interfaces``. The VLAN devices are ``impair_lab``'s. Each end's
    far address is on VLAN 100, so ``ip route get`` names ``eth1.100`` on both
    hosts, never the mgmt ``eth1``. A small delay only: other modules share
    these hosts.
    """
    bare_lab = Lab(name="impair_e2e_unnamed_ends")
    test1 = make_host(_TEST1, term="ssh", transfer="scp", log=LogMode.QUIET)
    test3 = make_host(_TEST3, term="ssh", transfer="scp", log=LogMode.QUIET)
    for host in (test1, test3):
        assert not getattr(host, "interfaces", None), f"{host.id} must declare no interfaces"
        bare_lab.add_host(host)
    link = Link(
        a=LinkEndpoint(host=_TEST1, ip=_TEST1_VLAN_IP),
        b=LinkEndpoint(host=_TEST3, ip=_TEST3_VLAN100_IP),
        name="bare-vlan",
    )
    bare_lab.links.append(link)
    try:
        report = await impair_link(
            bare_lab, ident="bare-vlan", params=ImpairmentParams(delay_ms=_UNNAMED_DELAY_MS)
        )
        try:
            described = sorted(a.placement.describe() for a in report.applied)
            assert described == [
                f"{_TEST1}/{_VLAN100_DEV} (resolved)",
                f"{_TEST3}/{_VLAN100_DEV} (resolved)",
            ], described

            for host in (test1, test3):
                shown = await exec_own(
                    host,
                    f"tc qdisc show dev {_VLAN100_DEV}",
                    timeout=_HOST_CMD_TIMEOUT,
                    log=LogMode.QUIET,
                )
                assert parse_qdisc_show(shown.output) is not None, (host.id, shown.output)
                assert "6f74:" in shown.output, (host.id, shown.output)

            # The lab also holds the links otto derives for these hosts, so the
            # declared one is picked by name.
            states = await read_link_states(bare_lab)
            (state,) = [s for s in states if s.link.name == "bare-vlan"]
            assert state.unresolved == {}, state.unresolved
            for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A):
                dstate = state.by_direction[direction]
                assert dstate is not None, f"{direction.value} unreadable"
                assert dstate.whole == ImpairmentParams(delay_ms=_UNNAMED_DELAY_MS), dstate
                assert dstate.placement is not None
                assert dstate.placement.resolved, dstate.placement
                assert dstate.placement.netdev == _VLAN100_DEV, dstate.placement
        finally:
            repaired = await repair_link(bare_lab, ident="bare-vlan")
        assert repaired.unresolved == [], repaired.unresolved
        assert sorted(p.describe() for p in repaired.cleared) == described, repaired

        for host in (test1, test3):
            shown = await exec_own(
                host,
                f"tc qdisc show dev {_VLAN100_DEV}",
                timeout=_HOST_CMD_TIMEOUT,
                log=LogMode.QUIET,
            )
            assert parse_qdisc_show(shown.output) is None, (host.id, shown.output)
            assert "6f74:" not in shown.output, (host.id, shown.output)
    finally:
        await asyncio.gather(test1.close(), test3.close(), return_exceptions=True)


# ---------------------------------------------------------------------------
# An expire timer while its impairment is changed
# ---------------------------------------------------------------------------

_LONG_EXPIRE = 600
_TIMER_DELAY = ImpairmentParams(delay_ms=50.0)
_FOREIGN_ROOT = (
    f"tc qdisc replace dev {_VLAN100_DEV} root handle 1: tbf rate 100mbit burst 256kb latency 50ms"
)
_TIMER_SCOPES = pytest.mark.parametrize(
    "selector", [None, Selector(port=_SCOPED_PORT, proto="tcp")], ids=["whole", "port"]
)


async def _edge_timers(host: UnixHost, selector: Selector | None, way: Way = Way.OUT) -> list[int]:
    """The pids of the timers that would clear *selector* (or the whole link) on ``edge``.

    Each is also the number of the timer's process group.
    """
    listed = await exec_own(host, IMPAIR_PS_COMMAND, timeout=_HOST_CMD_TIMEOUT, log=LogMode.QUIET)
    return [
        t.pid
        for t in impair_timers_listed(listed.output, host.id)
        if t.netdev == _VLAN100_DEV and t.selector == selector and t.way is way
    ]


async def _edge_applied(lab: Lab, selector: Selector | None) -> ImpairmentParams | None:
    """What test1's end of ``edge`` carries for *selector*, or for the whole link."""
    (state,) = [s for s in await read_link_states(lab) if s.link.id == "edge"]
    a_to_b = state.by_direction[FlowDirection.A_TO_B]
    assert a_to_b is not None, f"a->b unreadable: {state!r}"
    return a_to_b.whole if selector is None else a_to_b.scoped.get(selector)


@pytest.mark.parametrize("through", ["repair --all", "cleanup"])
@pytest.mark.asyncio(loop_scope="module")
async def test_an_impairment_no_link_places_is_shown_and_swept_and_an_unmarked_root_stays(
    impair_lab: Lab, monkeypatch: pytest.MonkeyPatch, through: str
) -> None:
    """The lab without its links still finds what otto put on test1, by its mark, timer included.

    test3 carries a netem root somebody placed by hand. Nothing shows it as
    otto's, and it is still there after the sweep. Of ``cleanup``'s other
    steps none reaches the hosts, which other tests use at the same time.
    """
    test1, test3 = impair_lab.hosts[_TEST1], impair_lab.hosts[_TEST3]
    ours, theirs = f"{_TEST1}/{_VLAN100_DEV}", f"{_TEST3}/{_VLAN200_DEV}"
    # Not through add_host, which would make this lab the hosts' own.
    local = make_builtin_local_host()
    linkless = Lab(name="impair_e2e_without_links", hosts={**impair_lab.hosts, local.id: local})
    ctx = OttoContext(lab=linkless)

    reports: list[RepairAllReport] = []

    async def recorded(*, lab: Lab) -> RepairAllReport:
        reports.append(await repair_all(lab=lab))
        return reports[-1]

    async def tools_stay(_host: Host) -> Result:
        return Result(status=Status.Success)

    monkeypatch.setattr("otto.link.manage.repair_all", recorded)
    monkeypatch.setattr("otto.project.orchestrator._dispatch_remove_toolchain_tools", tools_stay)

    async def assert_both_there() -> str:
        assert "netem 6f74: root" in await _dev_qdisc_text(test1, _VLAN100_DEV)
        assert pid in await timer_groups(test1)
        foreign = await _dev_qdisc_text(test3, _VLAN200_DEV)
        assert "netem" in foreign, foreign
        assert "6f74:" not in foreign, foreign
        return foreign

    try:
        await impair_link(
            impair_lab, ident="edge", params=_TIMER_DELAY, from_host=_TEST1, expire=_LONG_EXPIRE
        )
        (pid,) = await _edge_timers(test1, None)
        await _root(test3, f"tc qdisc add dev {_VLAN200_DEV} root netem delay 5ms")
        try:
            await assert_both_there()
            found = await unaccounted_sites(linkless, await read_link_states(linkless))
            assert [s.dirty for s in found if s.where == ours] == [True], found
            assert [s for s in found if s.where == theirs] == [], found

            await assert_both_there()
            rows = {item.name: item.state for item in await _impairment_items(ctx)}
            assert rows.get(ours) is Cleanliness.DIRTY, rows
            assert theirs not in rows, rows

            foreign = await assert_both_there()
            if through == "cleanup":
                binding = set_context(ctx)
                try:
                    result = await cleanup(
                        opts=CleanupOptions(debug_logs=False, remove_tunnels=False)
                    )
                finally:
                    reset_context(binding)
                assert result.is_ok, result
            else:
                await recorded(lab=linkless)
            (sweep,) = reports
            # Named only when the sweep's own delete took the root away.
            assert ours in sweep.interfaces, sweep
            assert theirs not in sweep.interfaces, sweep
            # Other tests use these hosts at the same time, so there may be other entries.
            said = [*sweep.failures, *sweep.skipped_sites]
            assert [entry for entry in said if ours in entry or theirs in entry] == [], sweep

            assert "netem" not in await _dev_qdisc_text(test1, _VLAN100_DEV)
            assert pid not in await timer_groups(test1)
            assert await _dev_qdisc_text(test3, _VLAN200_DEV) == foreign
        finally:
            await _root(test3, f"tc qdisc del dev {_VLAN200_DEV} root")
    finally:
        await repair_link(impair_lab, ident="edge")


@_TIMER_SCOPES
@pytest.mark.asyncio(loop_scope="module")
async def test_a_change_the_second_end_refuses_keeps_the_first_ends_timer(
    impair_lab: Lab, selector: Selector | None
) -> None:
    """test3's interface carries somebody else's root, so the change is refused there.

    test1 was changed by then. It gets its delay back, and the process that
    will clear it is the one that was there before, running.
    """
    test1, test3 = impair_lab.hosts[_TEST1], impair_lab.hosts[_TEST3]
    await impair_link(
        impair_lab,
        ident="edge",
        params=_TIMER_DELAY,
        from_host=_TEST1,
        selector=selector,
        expire=_LONG_EXPIRE,
    )
    try:
        (pid,) = await _edge_timers(test1, selector)
        await _root(test3, _FOREIGN_ROOT)
        try:
            with pytest.raises(ValueError, match="foreign qdisc"):
                await impair_link(
                    impair_lab,
                    ident="edge",
                    params=ImpairmentParams(loss_pct=1.0),
                    selector=selector,
                    expire=_LONG_EXPIRE,
                )
        finally:
            await _root(test3, f"tc qdisc del dev {_VLAN100_DEV} root")
        assert await _edge_applied(impair_lab, selector) == _TIMER_DELAY
        assert await _edge_timers(test1, selector) == [pid]
        members = (await timer_groups(test1))[pid]
        assert not any(m.stopped for m in members), members
    finally:
        await repair_link(impair_lab, ident="edge")
    assert await _edge_timers(test1, selector) == []


@_TIMER_SCOPES
@pytest.mark.asyncio(loop_scope="module")
async def test_a_timer_is_paused_as_a_whole_and_runs_on_once_continued(
    impair_lab: Lab, selector: Selector | None
) -> None:
    """The same processes are stopped and then run again, and the impairment stays meanwhile.

    Its end time is far off, so nothing here depends on how fast the bed is.
    """
    test1 = impair_lab.hosts[_TEST1]
    await impair_link(
        impair_lab,
        ident="edge",
        params=_TIMER_DELAY,
        from_host=_TEST1,
        selector=selector,
        expire=_LONG_EXPIRE,
    )
    try:
        held: list[HeldTimer] = []
        await pause_timers(test1, site_timers(Site(_TEST1, _VLAN100_DEV), selector), held)
        (timer,) = held
        assert (timer.found_stopped, timer.clearing) == (False, False)
        paused = (await timer_groups(test1))[timer.group]
        assert all(m.stopped for m in paused), paused
        assert await _edge_applied(impair_lab, selector) == _TIMER_DELAY

        await continue_timers(test1, held)
        assert held == []
        running = (await timer_groups(test1))[timer.group]
        assert not any(m.stopped for m in running), running
        assert [(m.pid, m.args) for m in running] == [(m.pid, m.args) for m in paused]
        assert await _edge_applied(impair_lab, selector) == _TIMER_DELAY
    finally:
        await repair_link(impair_lab, ident="edge")


@_TIMER_SCOPES
@pytest.mark.asyncio(loop_scope="module")
async def test_a_new_expire_replaces_the_old_timer(
    impair_lab: Lab, selector: Selector | None
) -> None:
    """One timer is listed after the second change, and it is a new process."""
    test1 = impair_lab.hosts[_TEST1]
    pids: list[int] = []
    try:
        for expire in (_LONG_EXPIRE, 2 * _LONG_EXPIRE):
            await impair_link(
                impair_lab,
                ident="edge",
                params=_TIMER_DELAY,
                from_host=_TEST1,
                selector=selector,
                expire=expire,
            )
            (pid,) = await _edge_timers(test1, selector)
            pids.append(pid)
        assert pids[0] != pids[1]
        assert pids[0] not in await timer_groups(test1)
        assert await _edge_applied(impair_lab, selector) == _TIMER_DELAY
    finally:
        await repair_link(impair_lab, ident="edge")
