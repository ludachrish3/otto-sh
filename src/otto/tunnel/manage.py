"""Async orchestration for tunnels — the callable library API (spec §6-§8, §10-§12).

The CLI is a thin consumer of ``add_tunnel`` / ``remove_tunnel`` /
``remove_all_tunnels``; each is usable standalone from any Python code.
"""

import asyncio
import contextlib
import logging
import random
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dc_field
from typing import TYPE_CHECKING, Any, TypeGuard

from typing_extensions import final

from ..host.daemon import kill_command, launch_command, rescan_until_exited
from ..host.errors import HostCommandError, HostUnreachableError
from ..host.host import exec_own, is_dry_run
from ..logger.mode import LogMode
from ..utils import PerLoop
from .carrier import DEFAULT_CARRIER, CarrierHop, TunnelCarrier, build_carrier
from .discovery import (
    _TUNNEL_HOST_TIMEOUT,
    DiscoveredTunnel,
    Observation,
    TunnelDiscovery,
    _device_read,
    _device_running,
    _scan_hosts,
    discover_observations,
    discover_tunnels,
)
from .model import Direction, ProcKey, Role, Tunnel, TunnelHop, TunnelSetup
from .sentinel import SENTINEL_VERSION, encode_sentinel
from .socat import (
    FREE_PORT_PROBE_COMMAND,
    carrier_port_floor,
    parse_ephemeral_ceiling,
    parse_listening_ports,
    parse_port_holders,
    pick_free_port,
    pick_random_free_port,
    socket_dump_command,
)

if TYPE_CHECKING:
    from ..host.docker_host import DockerContainerHost
    from ..lab_view import LabView

logger = logging.getLogger(__name__)

EndpointSpec = tuple[str, str | None]

_VERIFY_RETRY_DELAY = 1.0
"""One settle-then-retry before declaring a just-launched process missing."""

_DIAGNOSIS_TIMEOUT = 10.0
"""Per-host bound on the failure-path port diagnosis. Shorter than the tunnel
host timeout on purpose: it runs while an error is already on its way up, and
delaying that to finish an explanation is the wrong trade."""

_LOOPBACK = "127.0.0.1"

# Two concurrent add_tunnel calls for the SAME (path, port, protocol) share a
# deterministic tunnel id; their rollback reaps BY id, so an unserialized race
# lets the loser's rollback kill the winner's processes. Serialize per id —
# the second entrant then sees the first's processes in _check_conflicts and
# fails loud, which is the intended exactly-one-wins contract. In-process
# only by design: cross-process racers are adjudicated by the endpoint
# socat's specific-ip bind failing, and its own verify-rollback (which we do
# NOT reach here) — see tests/e2e/tunnel_stability/test_concurrency.py.
# Remove paths (remove_tunnel / remove_all_tunnels) deliberately do not
# participate: only add-vs-add shares a deterministic id's fate, and an add
# racing a remove just fails its verify and rolls back clean. Process
# state, so each lock is the running loop's own: a library caller's second
# asyncio.run must not wait on a lock bound to its first.
_ADD_LOCKS: dict[str, PerLoop[asyncio.Lock]] = {}

_carrier_rng = random.SystemRandom()
"""Draws each real add's two carrier ports (see :func:`pick_random_free_port`).

Two DIFFERENT tunnels' adds share no lock (only a same-id race is
serialized, above), so their carrier-port probes can land before either has
bound anything. Lowest-first picking made that collide often — every
racing pair reaching for the exact same first free port; a random draw from
the whole budget instead makes it rare. It does not make it impossible: a
collision that does happen is still caught the way it always was, loudly,
by the post-add verify (``_diagnose_missing`` below names the port and its
holder) and rolled back — never a silent cross-talk.

``SystemRandom`` draws from the OS's own entropy on every call, so two
adds in the same event loop or two separate otto processes never share
state that could correlate their draws. A module-level seam, not a
parameter of :func:`add_tunnel`: a test pins the draw by monkeypatching
this attribute directly (see ``otto.tunnel.check._scratch_rng`` for the
matching seam on the check side)."""


def _add_lock(tunnel_id: str) -> asyncio.Lock:
    return _ADD_LOCKS.setdefault(tunnel_id, PerLoop(asyncio.Lock)).get()


@dataclass(frozen=True, slots=True)
class ResolvedHop:
    """One chain position resolved against the live lab."""

    hop: TunnelHop
    ip: str
    host: Any


def _is_container(host: Any) -> "TypeGuard[DockerContainerHost]":
    from ..host.docker_host import DockerContainerHost

    return isinstance(host, DockerContainerHost)


async def _container_ip(container: Any) -> str:
    """Resolve the container's bridge ip via ``docker inspect`` on the parent (spec §8)."""
    cmd = (
        "docker inspect -f "
        "'{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "
        f"{container.container_id}"
    )
    result = await _device_read(container.parent, cmd)
    if result.timed_out:
        raise HostUnreachableError(
            f"host {container.parent.id!r} timed out inspecting container {container.id!r}"
        )
    ip = result.output.strip() if result.is_ok else ""
    if not ip:
        raise ValueError(f"container {container.id!r} has no resolvable network address")
    return ip


def _host_or_raise(lab: "LabView", host_id: str) -> Any:
    """Look one host up, or raise the lab-data error a real run and a dry run raise alike.

    A host that is in the lab and outside the run's scope keeps its refusal's
    text, which names the fix; any other miss is an unknown host.
    """
    from ..host.targeting import host_or_value_error

    return host_or_value_error(lab, host_id, unknown_message=f"unknown host {host_id!r}")


def _resolve_static(host_id: str, host: Any, iface: str | None) -> ResolvedHop:
    """Resolve a NON-container hop from declared lab data alone — no device (spec §6.3).

    The pure half of :func:`resolve_endpoint`, split out so
    :func:`planned_hop` can reach it: a normal host's tunnel address is its
    declared ``interfaces`` entry (or its management ``ip``), which a
    ``--dry-run`` reads perfectly well. A container's is not — see
    :func:`planned_hop`.
    """
    ifaces = getattr(host, "interfaces", {}) or {}
    if iface is not None:
        raw = ifaces.get(iface)
        if raw is None:
            known = ", ".join(sorted(ifaces)) or "<none>"
            raise ValueError(f"host {host_id!r} has no interface {iface!r} (known: {known})")
        ip = raw if isinstance(raw, str) else getattr(raw, "ip", "")
        resolved = ResolvedHop(hop=TunnelHop(host=host_id, interface=iface), ip=ip, host=host)
    elif len(ifaces) > 1:
        raise ValueError(
            f"host {host_id!r}: ambiguous interface, specify one of: {', '.join(sorted(ifaces))}"
        )
    elif len(ifaces) == 1:
        ((name, raw),) = ifaces.items()
        ip = raw if isinstance(raw, str) else getattr(raw, "ip", "")
        resolved = ResolvedHop(hop=TunnelHop(host=host_id, interface=name), ip=ip, host=host)
    else:
        resolved = ResolvedHop(hop=TunnelHop(host=host_id), ip=getattr(host, "ip", ""), host=host)
    if not resolved.ip:
        raise ValueError(f"host {host_id!r} has no usable address for tunneling")
    return resolved


async def resolve_endpoint(lab: "LabView", spec: EndpointSpec) -> ResolvedHop:
    """Resolve ``(host_id, iface)`` off the live lab (iface rules per spec §6.3/§8).

    Public: ``otto tunnel check`` resolves each endpoint through this too.
    """
    host_id, iface = spec
    host = _host_or_raise(lab, host_id)
    if _is_container(host):
        if iface is not None:
            raise ValueError(
                f"container {host_id!r} takes no @interface (containers have no modeled interfaces)"
            )
        # Probe, never start: a tunnel add must not compose a docker stack
        # (issue #139) — the container is a lab member only while it runs.
        try:
            running = await _device_running(host)
        except asyncio.TimeoutError as e:
            raise HostUnreachableError(
                f"host {host.parent.id!r} timed out probing container {host_id!r}"
            ) from e
        if not running:
            raise ValueError(
                f"container {host_id!r} is not running — tunnel commands never start "
                f"containers; run `otto docker compose up` for project {host.project!r} first"
            )
        return ResolvedHop(hop=TunnelHop(host=host_id), ip=await _container_ip(host), host=host)
    return _resolve_static(host_id, host, iface)


def validate_path(lab: "LabView", specs: list[EndpointSpec]) -> None:
    """Every chain refusal that needs no device — length, duplicates, lookup, containers, bash.

    Split out of :func:`resolve_chain` so the ``--dry-run`` planner
    (``planned_chain``) makes the SAME refusals from the SAME data rather
    than an approximation of them. All five read declared lab fields only, so
    a dry run answers each one completely; a chain refused here is not
    "not measured", it is decided. The lookup is the per-hop one
    (:func:`resolve_endpoint` and the planner make it too), so a hop the lab
    does not hold, or one outside the run's scope, is refused here first.

    THE ``has_bash`` REFUSAL IS THE LOAD-BEARING ONE. It is what makes
    ``otto.tunnel.manage.add_tunnel`` a PROTECTED path in the
    ``daemon-launch`` gap record (:data:`otto.host.userland.GAPS`) rather than
    an open hole: the ``launch_command`` further down is unreachable on exactly
    the hosts that record covers. Both callers route through here, so adding a
    third cannot bypass it.

    Public: ``otto tunnel check`` validates a path the same way before probing it.
    """
    min_hosts = 2
    if len(specs) < min_hosts:
        raise ValueError(f"--hosts needs at least {min_hosts} hosts (the ordered path)")
    seen: set[str] = set()
    for host_id, _iface in specs:
        if host_id in seen:
            raise ValueError(f"host {host_id!r} appears more than once in the chain")
        seen.add(host_id)
    hosts = [_host_or_raise(lab, host_id) for host_id, _iface in specs]
    last = len(specs) - 1
    for i, ((host_id, _iface), host) in enumerate(zip(specs, hosts, strict=True)):
        if not _is_container(host):
            continue
        if i not in (0, last):
            raise ValueError(
                f"container {host_id!r} can only be a tunnel endpoint, not a relay hop"
            )
        neighbor = specs[1][0] if i == 0 else specs[last - 1][0]
        parent_id = getattr(getattr(host, "parent", None), "id", None)
        if neighbor != parent_id:
            raise ValueError(
                f"container {host_id!r} must neighbor its parent host {parent_id!r} "
                f"in the chain (got {neighbor!r})"
            )
    for (host_id, _iface), host in zip(specs, hosts, strict=True):
        if not host.has_bash:
            raise ValueError(
                f"host {host_id!r} cannot be part of a tunnel path (has_bash=False) — "
                "it cannot run the tagged socat processes, and discovery/remove only "
                "scan has_bash hosts, so it would leak un-reapable processes"
            )


async def resolve_chain(lab: "LabView", specs: list[EndpointSpec]) -> list[ResolvedHop]:
    """Resolve + validate the whole ordered chain (spec §6, §8 container rules).

    Every hop resolves at once; a chain names each host once
    (:func:`validate_path`). A refusal names the first hop, in path order,
    that is refused.

    Public: ``otto tunnel check`` resolves the chain it will probe this same way.
    """
    from ..check.hosts import on_every_host

    validate_path(lab, specs)
    return await on_every_host(resolve_endpoint(lab, spec) for spec in specs)


def _check_conflicts(discovery: TunnelDiscovery, tunnel: Tunnel) -> None:
    """Reject id duplicates and endpoint service-port bind collisions (spec §7)."""
    new_endpoints = {tunnel.path[0].host, tunnel.path[-1].host}
    for live in discovery.tunnels:
        if live.tunnel.id == tunnel.id:
            raise ValueError(f"a tunnel {tunnel.id!r} already exists on this path+port")
        if (
            live.tunnel.service_port == tunnel.service_port
            and live.tunnel.protocol.lower() == tunnel.protocol.lower()
        ):
            theirs = {live.tunnel.path[0].host, live.tunnel.path[-1].host}
            clash = sorted(theirs & new_endpoints)
            if clash:
                raise ValueError(
                    f"tunnel {live.tunnel.id!r} already binds "
                    f"{tunnel.protocol}:{tunnel.service_port} on {', '.join(clash)}"
                )


@dataclass(frozen=True, slots=True)
class _ProcSpec:
    """One process to launch: where, which chain, what argv."""

    hop_index: int
    direction: Direction
    role: Role
    carrier_port: int
    argv: list[str]


def _process_plan(
    tunnel: Tunnel,
    ips: list[str],
    p_fwd: int,
    p_rev: int,
    deliver_fwd: str,
    carrier: TunnelCarrier,
    *,
    idle_timeout: int | None,
) -> list[_ProcSpec]:
    """Build the 2n launch specs, downstream-first per direction (spec §6.1/§6.4).

    *idle_timeout* is keyword-only with no default — reaches every one of the
    2n carrier calls below, so no caller can drop it silently (spec 2026-09-25
    §2.3).

    FWD rides ``p_fwd`` toward the last hop; REV rides ``p_rev`` toward the
    first. Launch order guarantees every listener exists before its upstream
    connects: FWD = index descending, REV = index ascending.
    """
    last = len(ips) - 1
    proto, svc = tunnel.protocol, tunnel.service_port
    plan: list[_ProcSpec] = []
    # FWD: egress at `last`, relays last-1..1, ingress at 0.
    plan.append(
        _ProcSpec(
            last,
            Direction.FWD,
            Role.EGRESS,
            p_fwd,
            carrier.egress_args(
                proto,
                service_port=svc,
                deliver_ip=deliver_fwd,
                carrier_port=p_fwd,
                idle_timeout=idle_timeout,
            ),
        )
    )
    plan.extend(
        [
            _ProcSpec(
                i,
                Direction.FWD,
                Role.RELAY,
                p_fwd,
                carrier.relay_args(
                    proto, carrier_port=p_fwd, next_ip=ips[i + 1], idle_timeout=idle_timeout
                ),
            )
            for i in range(last - 1, 0, -1)
        ]
    )
    plan.append(
        _ProcSpec(
            0,
            Direction.FWD,
            Role.INGRESS,
            p_fwd,
            carrier.ingress_args(
                proto,
                service_port=svc,
                bind_ip=ips[0],
                next_ip=ips[1],
                carrier_port=p_fwd,
                idle_timeout=idle_timeout,
            ),
        )
    )
    # REV: egress at 0, relays 1..last-1, ingress at `last`.
    plan.append(
        _ProcSpec(
            0,
            Direction.REV,
            Role.EGRESS,
            p_rev,
            carrier.egress_args(
                proto,
                service_port=svc,
                deliver_ip=_LOOPBACK,
                carrier_port=p_rev,
                idle_timeout=idle_timeout,
            ),
        )
    )
    plan.extend(
        [
            _ProcSpec(
                i,
                Direction.REV,
                Role.RELAY,
                p_rev,
                carrier.relay_args(
                    proto, carrier_port=p_rev, next_ip=ips[i - 1], idle_timeout=idle_timeout
                ),
            )
            for i in range(1, last)
        ]
    )
    plan.append(
        _ProcSpec(
            last,
            Direction.REV,
            Role.INGRESS,
            p_rev,
            carrier.ingress_args(
                proto,
                service_port=svc,
                bind_ip=ips[last],
                next_ip=ips[last - 1],
                carrier_port=p_rev,
                idle_timeout=idle_timeout,
            ),
        )
    )
    return plan


@final
@dataclass(frozen=True, slots=True)
class DryRunPlan:
    """What a ``--dry-run`` would do, and what it could not check.

    Built from lab data and the command's own arguments — a dry run makes no
    device contact, so there is nothing else to build it from.

    BOTH HALVES ARE THE PRODUCT. :attr:`would` on its own reads as a promise
    otto has verified and cannot keep: the carrier ports in every argv here
    were picked without probing a single host, and the conflict, tooling and
    liveness refusals that would stop the call outright have not run.
    :attr:`unchecked` on its own is a dry run with no preview at all, which is
    the useless-rather-than-safe shape ``5e2041a6`` argued against. Renderers
    print both or neither.

    A DELIBERATE TWIN of :class:`otto.link.manage.DryRunPlan`, not a shared type.
    ``otto.link`` and ``otto.tunnel`` are decoupled by design — "NEITHER
    imports the other" (:mod:`otto.tunnel.model`) — and a common base would
    have to live in a third module that exists only to be inherited from. The
    vocabulary is shared instead, so ``otto -n link list`` and ``otto -n
    tunnel list`` read as one command family; the CLI renderers stay separate
    because the two packages' console surfaces already are.
    """

    would: list[str] = dc_field(default_factory=list)
    """One line per action a real run would take, in the order it would take
    them.

    A container endpoint SHORTENS this rather than emptying it: the 2n argv
    lines drop out (the neighbouring hops connect to an address only ``docker
    inspect`` knows), and the tunnel id, the chain and the provisional carrier
    pair — none of which is read off a device — stay. So the command never
    answers with only caveats."""

    unchecked: list[str] = dc_field(default_factory=list)
    """One line per fact a real run reads off a device and this one did not,
    each saying what the missing read would have decided. Never empty: a dry
    run that reached this type read nothing at all."""


@final
@dataclass(frozen=True, slots=True)
class AddedTunnel:
    """A successfully added + verified tunnel — or, under ``--dry-run``, a plan."""

    tunnel: Tunnel
    """The tunnel that WAS built, the live one ``exist_ok`` found already up
    (:attr:`created` ``False``; its carrier ports read off its processes), or,
    with :attr:`plan` set, the one that would be. The id is honest in every
    case: :func:`~otto.tunnel.model.make_tunnel_id` hashes the ordered path,
    the protocol and the service port, none of which is read off a device, so
    a preview names the id a real run would produce."""

    carrier_fwd: int | None
    carrier_rev: int | None
    """The two carrier ports actually allocated — and ``None`` under a
    ``--dry-run``, where :attr:`plan` carries the provisional pair instead.

    NOT the provisional numbers, deliberately. A real run picks these from the
    union of every chain host's LISTENING ports (``probe_port_budget``)
    plus the service port; a dry run has only the service port, so it would
    hand back 49152/49153 on every lab in the world and a caller reading these
    two fields could not tell that from an allocation. The preview's own
    ``would`` line says the numbers AND says they are provisional, which a
    bare ``int`` cannot."""

    plan: "DryRunPlan | None" = None
    """Set, and nothing launched, when this call was a ``--dry-run``.

    Appended, because this is a public dataclass and inserting a field
    mid-order silently rebinds positional construction instead of failing."""

    created: bool = True
    """``False`` when ``exist_ok`` found this tunnel already up and launched nothing.

    Meaningless when :attr:`plan` is set: a dry run creates nothing either way.

    Appended, per the rule :attr:`plan` states."""


def _proc_host_name(resolved: list[ResolvedHop], proc: "_ProcSpec") -> str:
    """Return the host id a plan entry launches on."""
    return resolved[proc.hop_index].hop.host


async def _require_tools(host: Any, carrier: TunnelCarrier) -> None:
    """Fail loud + name the host when the carrier's required tools are missing.

    Satisfied means a bare ``ok`` line in the probe's output (the carrier
    contract) — a whole-line match, NOT a substring check, so a carrier whose
    failure text happens to contain ``ok`` ("not ok", "broken") cannot slip
    past the fail-fast check and die opaquely at launch time instead.
    """
    result = await _device_read(host, carrier.requirements_command)
    if result.timed_out:
        raise HostUnreachableError(
            f"host {host.id!r} timed out checking for {carrier.tools_description}"
        )
    if not any(line.strip() == "ok" for line in result.output.splitlines()):
        raise HostCommandError(
            f"host {host.id!r} is missing {carrier.tools_description} (required for tunnels)"
        )


def _carrier_hop(resolved: ResolvedHop, carrier: TunnelCarrier) -> CarrierHop:
    """Hand *carrier*'s ``prepare`` one hop: its name, its address and a way to run on it."""
    name, host = resolved.hop.host, resolved.host

    async def run_prepare(command: str) -> str:
        result = await exec_own(host, command, timeout=_TUNNEL_HOST_TIMEOUT, log=LogMode.QUIET)
        if result.timed_out:
            raise HostUnreachableError(
                f"host {name!r} timed out preparing for {carrier.tools_description}"
            )
        if not result.is_ok:
            raise HostCommandError(
                f"host {name!r} failed preparing for {carrier.tools_description}: {result.output!r}"
            )
        return result.output

    return CarrierHop(name=name, ip=resolved.ip, run=run_prepare)


@dataclass(frozen=True, slots=True)
class _HostPorts:
    """One host's answer to the free-port probe."""

    used: set[int]
    """Ports LISTENING on this host."""

    ceiling: int | None
    """Highest port this kernel may auto-assign, or ``None`` if it did not say."""


@dataclass(frozen=True, slots=True)
class PortBudget:
    """What one probe pass across the chain says about carrier-port choice.

    Public: ``otto tunnel check`` reads the same probe pass to size its own budget.
    """

    used: set[int]
    """Union of ports LISTENING anywhere on the chain — avoid these."""

    floor: int
    """Lowest port to allocate from, above every chain kernel's ephemeral
    range, so no host can auto-assign a carrier port out from under us
    (:func:`~otto.tunnel.socat.carrier_port_floor`, #284)."""


async def _probe_ports(r: ResolvedHop) -> _HostPorts:
    """Ask one hop for its listening ports and its ephemeral ceiling.

    A probe that times out raises (a wedged host: the launch would hang
    anyway); one whose command fails contributes nothing.
    """
    result = await _device_read(r.host, FREE_PORT_PROBE_COMMAND)
    if result.timed_out:
        raise HostUnreachableError(f"host {r.hop.host!r} timed out probing for free ports")
    if not result.is_ok:
        return _HostPorts(used=set(), ceiling=None)
    return _HostPorts(
        used=parse_listening_ports(result.output),
        ceiling=parse_ephemeral_ceiling(result.output),
    )


async def probe_port_budget(resolved: list[ResolvedHop]) -> PortBudget:
    """Report listening ports and the ephemeral ceiling, across the chain (spec §6.2).

    A probe that *times out* raises (wedged host — the launch would hang
    anyway); a probe whose command fails contributes nothing (minimal hosts
    without ss/netstat — the post-add verify catches a real collision). A host
    that answers the listener half but not the range half likewise contributes
    no ceiling: absence of evidence, not a claim that its kernel assigns
    nothing.

    Public: ``otto tunnel check`` probes the same budget before reporting on a path.
    """
    replies = await asyncio.gather(*(_probe_ports(r) for r in resolved))
    return PortBudget(
        used=set().union(*(reply.used for reply in replies)),
        floor=carrier_port_floor([r.ceiling for r in replies if r.ceiling is not None]),
    )


_STARTUP_POLL_S = 0.5
"""How often the hops are asked again while a slow-starting carrier's listeners come up."""


async def _await_listeners(
    resolved: list[ResolvedHop],
    tunnels: list[Tunnel],
    carriers: dict[str, tuple[int, int]],
    startup_seconds: float,
) -> dict[str, list[int]]:
    """Wait until every launched process listens, and return what still does not.

    For a carrier whose processes bind some time after they start
    (:attr:`~otto.tunnel.carrier.TunnelCarrier.startup_seconds`): until then
    a process is in ``ps`` and the tunnel carries nothing. Which port each
    process binds is :func:`_bound_port`'s answer, so this holds for any
    carrier. The result maps a host to its ports still unbound at the
    deadline, and is empty when all are bound. A hop that lists no listener
    at all cannot say (it has neither ``ss`` nor ``netstat``), so nothing is
    waited for on it.
    """
    from ..check.hosts import on_every_host
    from ..utils import WaitTimeoutError, wait_for_async

    wanted: dict[str, set[int]] = {r.hop.host: set() for r in resolved}
    for tunnel in tunnels:
        for key in tunnel.expected_processes():
            wanted[key[0]].add(_bound_port(tunnel, key, *carriers[tunnel.id]))
    unbound: dict[str, list[int]] = {}

    async def all_bound() -> bool:
        replies = await on_every_host(_probe_ports(r) for r in resolved)
        unbound.clear()
        for r, reply in zip(resolved, replies, strict=True):
            left = sorted(wanted[r.hop.host] - reply.used) if reply.used else []
            if left:
                unbound[r.hop.host] = left
        return not unbound

    try:
        await wait_for_async(
            all_bound, startup_seconds, interval=_STARTUP_POLL_S, on_timeout="listeners not bound"
        )
    except WaitTimeoutError:
        return dict(unbound)
    return {}


def _raise_not_listening(
    tunnels: list[Tunnel], unbound: dict[str, list[int]], waited: float
) -> None:
    """Raise for processes that are running but hold no listener (TRY301: out of the try body)."""
    where = "; ".join(
        f"{host}: port {', '.join(map(str, ports))}" for host, ports in unbound.items()
    )
    raise HostCommandError(
        f"tunnel {', '.join(t.id for t in tunnels)} failed post-add verify: its processes are "
        f"running but not listening after {waited:g} s ({where})"
    )


async def _kill_tunnel_on(hosts: list[Any], *tunnel_ids: str) -> None:
    """Best-effort reap of the *tunnel_ids*' processes on *hosts* (rollback path).

    The kill settles as a remove's does (:func:`_kill_and_settle`), so the
    failed add returns only once its processes are gone; one still listed
    past the settle is named in a warning, as is a host that did not answer,
    and neither raises over the add's own error.
    """
    observations, unseen = await _scan_hosts(hosts)
    ids = set(tunnel_ids)
    by_host: dict[str, list[int]] = {}
    for origin, obs in observations:
        if obs.parsed.tunnel.id in ids:
            by_host.setdefault(origin, []).append(obs.pid)
    _killed, lost, survivors = await _kill_and_settle({h.id: h for h in hosts}, by_host, ids)
    if survivors:
        left = ", ".join(f"pid {pid} on {host}" for host, pid in survivors)
        logger.warning(f"otto tunnel: rollback of {', '.join(sorted(ids))} left {left}")
    if silent := lost.union(unseen):
        remove = ", ".join(f"'otto tunnel remove {tid}'" for tid in sorted(ids))
        logger.warning(
            f"otto tunnel: {', '.join(sorted(silent))} did not answer while otto undid the add, "
            f"so a process may still run there; once it answers, run {remove}"
        )


async def _verify_chain(
    resolved: list[ResolvedHop], tunnels: list[Tunnel]
) -> tuple[dict[str, set[ProcKey]], list[str]]:
    """Scan just the chain hosts, once; return each tunnel's present processes, and unreachable."""
    observations, unreachable = await _scan_hosts([r.host for r in resolved])
    present: dict[str, set[ProcKey]] = {t.id: set() for t in tunnels}
    for origin, obs in observations:
        if obs.parsed.tunnel.id in present:
            present[obs.parsed.tunnel.id].add((origin, obs.parsed.direction, obs.parsed.role))
    return present, unreachable


def _raise_launch_failure(resolved: list[ResolvedHop], proc: "_ProcSpec", result: Any) -> None:
    """Raise for a launch that ran but reported failure (TRY301: kept out of the try body)."""
    raise HostCommandError(
        f"host {_proc_host_name(resolved, proc)!r} failed to launch "
        f"{proc.direction.value}/{proc.role.value}: {result.output!r}"
    )


def _raise_launch_timeout(resolved: list[ResolvedHop], proc: "_ProcSpec") -> None:
    """Raise for a launch ``exec`` that timed out (TRY301: kept out of the try body)."""
    raise HostUnreachableError(
        f"host {_proc_host_name(resolved, proc)!r} timed out spawning the tunnel"
    )


def _bound_port(tunnel: Tunnel, key: ProcKey, carrier_fwd: int, carrier_rev: int) -> int:
    """Which port the process for *key* binds — the one to blame if it died.

    Role semantics, not argv parsing, so this stays true for any carrier: an
    ingress binds the SERVICE port (spec §6.2's same-port-everywhere rule); a
    relay and an egress bind their direction's carrier port.
    """
    _host, direction, role = key
    if role is Role.INGRESS:
        return tunnel.service_port
    return carrier_fwd if direction is Direction.FWD else carrier_rev


async def _diagnose_missing(
    resolved: list[ResolvedHop],
    missing: set[ProcKey],
    tunnel: Tunnel,
    carrier_fwd: int,
    carrier_rev: int,
) -> list[str]:
    """Ask each host with a missing process what holds that port (#284).

    A launched-then-absent process is nearly always a bind that lost a race,
    and the launch discards the daemon's stderr (it is detached — there is
    nowhere synchronous for it to go), so without this the failure can only
    say "not running" and the next reader has to reproduce it under load to
    learn anything. Naming the socket that holds the port turns that into a
    reading.

    Wholly best-effort and bounded: this runs on hosts that have already
    misbehaved, on the way to raising, and a diagnosis that hangs or throws
    would replace a real error with its own. Anything unobtainable is simply
    left out.
    """
    by_host: dict[str, list[ProcKey]] = {}
    for key in missing:
        by_host.setdefault(key[0], []).append(key)
    host_by_id = {r.hop.host: r.host for r in resolved}

    async def dump(host_id: str) -> str:
        """Never propagates an ordinary failure — an undiagnosable host is silent.

        Catches ``Exception``, NOT ``BaseException``: a ``gather`` that
        swallowed ``CancelledError`` (or pytest-timeout's alarm) would make a
        Ctrl+C during diagnosis look like a host that merely had nothing to
        say, and the cancellation would go missing.
        """
        try:
            # Through `_device_read` like every other read in the package (the
            # declared-touch roster), wrapped in the shorter deadline above:
            # that helper's own bound is the launch timeout, too long to spend
            # decorating an error that is already on its way up.
            result = await asyncio.wait_for(
                _device_read(host_by_id[host_id], socket_dump_command(tunnel.protocol)),
                _DIAGNOSIS_TIMEOUT,
            )
        except Exception as e:  # noqa: BLE001 — diagnosis is best-effort by design
            logger.debug(f"otto tunnel: port diagnosis failed on {host_id!r}: {e}")
            return ""
        return result.output if result.is_ok else ""

    ordered = sorted(by_host)
    dumps = dict(zip(ordered, await asyncio.gather(*(dump(h) for h in ordered)), strict=True))

    notes: list[str] = []
    for host_id in ordered:
        if not dumps[host_id]:
            # Nothing came back. Saying "the port is free" here would be a
            # claim about the host rather than a reading of it.
            continue
        for key in sorted(by_host[host_id], key=lambda k: (k[1].value, k[2].value)):
            port = _bound_port(tunnel, key, carrier_fwd, carrier_rev)
            holders = parse_port_holders(dumps[host_id], port)
            where = f"{host_id}/{key[1].value}/{key[2].value} (port {port})"
            if holders:
                notes.append(f"{where}: port held by {'; '.join(holders)}")
            else:
                notes.append(f"{where}: port is free — the process died for some other reason")
    return notes


def _raise_verify_failure(
    tunnel: Tunnel,
    missing: set[ProcKey],
    unreachable: list[str],
    diagnosis: list[str] | None = None,
) -> None:
    """Raise for a post-add verify that never converged (TRY301: kept out of the try body)."""
    pretty = ", ".join(
        f"{h}/{d.value}/{r.value}"
        for h, d, r in sorted(missing, key=lambda k: (k[0], k[1].value, k[2].value))
    )
    unreachable_note = (
        f" (unreachable during verify: {', '.join(unreachable)})" if unreachable else ""
    )
    why = "".join(f"\n  {note}" for note in diagnosis or [])
    raise HostCommandError(
        f"tunnel {tunnel.id!r} failed post-add verify — not running: {pretty}"
        f"{unreachable_note}{why}"
    )


####################
#  --dry-run planning: what lab data and the given arguments alone can say
####################


@dataclass(frozen=True, slots=True)
class PlannedHop:
    """One chain position resolved as far as lab data goes, and no further."""

    hop: TunnelHop
    """The hop's identity, always known, because it is declared, not discovered."""

    ip: str | None
    """``None`` when only a device could say — a container endpoint, whose
    address comes from ``docker inspect`` on its parent."""

    host: Any


def planned_hop(lab: "LabView", spec: EndpointSpec) -> PlannedHop:
    """Resolve one hop without contacting anything, or say the address is unknowable.

    The pure half of :func:`resolve_endpoint`, and the split between the two hop
    kinds is the sharpest constraint on this whole feature:

    * A NORMAL host is pure. ``_resolve_static`` reads the DECLARED
      ``interfaces`` map (or the management ``ip``), so a dry run names the
      address exactly, with no approximation, and makes every one of that
      function's refusals — unknown interface, ambiguous interface, no usable
      address — from the same data a real run uses.
    * A CONTAINER is not. Its tunnel address is its docker bridge ip, read by
      ``docker inspect`` on the parent, so a dry run cannot resolve it and must
      SAY that. Guessing is not available and neither is the old behaviour: the
      synthetic reply's ``is_ok`` is ``True`` and its value is non-empty, so
      ``_container_ip``'s "no resolvable network address" guard did not
      fire and the literal string ``"[DRY RUN] Command not executed"`` became a
      container's IP address inside a socat argv.

    The container's ``@interface`` refusal still fires here: it needs no lab
    lookup beyond the one already done, and a real run makes it too.
    """
    host_id, iface = spec
    host = _host_or_raise(lab, host_id)
    if _is_container(host):
        if iface is not None:
            raise ValueError(
                f"container {host_id!r} takes no @interface (containers have no modeled interfaces)"
            )
        return PlannedHop(hop=TunnelHop(host=host_id), ip=None, host=host)
    static = _resolve_static(host_id, host, iface)
    return PlannedHop(hop=static.hop, ip=static.ip, host=static.host)


def planned_chain(lab: "LabView", specs: list[EndpointSpec]) -> list[PlannedHop]:
    """Validate and resolve the whole chain purely — :func:`resolve_chain`'s twin, no device.

    Public: ``otto tunnel check`` makes its refusals and plans its dry run from this too.
    """
    validate_path(lab, specs)
    return [planned_hop(lab, spec) for spec in specs]


@dataclass(frozen=True)
class PlannedPath:
    """The path, and the ``--dest``, resolved as far as lab data goes."""

    chain: list[PlannedHop]
    dest: PlannedHop | None


def planned_path(
    lab: "LabView", specs: list[EndpointSpec], *, dest: EndpointSpec | None
) -> PlannedPath:
    """Make every refusal the chain and its ``--dest`` get from lab data, before any device.

    The one pre-contact judgment of a whole tunnel path: the chain's refusals
    (:func:`validate_path`), each hop's pure resolution, the ``--dest``
    lookup (a host outside the run's scope is refused here) and
    :func:`ensure_dest_outside_chain`. ``add_tunnel`` makes it before it
    resolves any hop live, since resolving a container contacts its parent;
    its dry run and ``otto tunnel check`` plan from its answer.
    """
    chain = planned_chain(lab, specs)
    dest_hop = planned_hop(lab, dest) if dest is not None else None
    if dest_hop is not None:
        ensure_dest_outside_chain(dest_hop.hop.host, {p.hop.host for p in chain})
    return PlannedPath(chain, dest_hop)


def _unresolved_addresses(unresolved: list[str]) -> str:
    """Why a container endpoint leaves a chain with no argv to show."""
    names = ", ".join(repr(h) for h in unresolved)
    return (
        f"every process argv, because {names} is a container endpoint. A container's tunnel "
        f"address is its docker bridge ip, read with `docker inspect` on its parent host, and "
        f"the hops either side of it connect TO that address — so with it unread there is no "
        f"command line to show for any hop, not just for the container. Whether the container "
        f"is even running is a second read that did not happen: a real run probes it and "
        f"refuses the add outright if it is down, never starting it"
    )


_UNCHECKED_FREE_PORTS = (
    "which ports are already bound anywhere on the chain, and where each hop's kernel stops "
    "handing out ephemeral ports. A real run probes every hop for TCP and UDP listeners "
    "(`ss -Htln` / `ss -Huln`, falling back to `netstat -tln` / `-uln`) first and skips every "
    "port either holds, and starts allocating ABOVE the highest ephemeral "
    "ceiling it reads (commonly 61000 on Linux, vs the 49152 floor shown above), so the carrier "
    "pair above is PROVISIONAL — it was picked from the service port alone. Every argv above "
    "names those two ports, so a real run emits different command lines whenever either one is "
    "taken or the chain's kernels push the floor up"
)

_UNCHECKED_CONFLICTS = (
    "whether this tunnel already exists. A real run scans the lab for tagged processes first "
    "and refuses two ways: an id already present on this exact path+protocol+port, or any "
    "live tunnel already binding this protocol and service port on either endpoint. Both are "
    "decided from running processes, so neither was evaluated"
)


def _unchecked_tools(carrier_obj: TunnelCarrier) -> str:
    return (
        f"whether the chain hosts actually have {carrier_obj.tools_description}. A real run "
        f"runs the carrier's requirements probe on every hop and refuses the whole add, naming "
        f"the host, if one answers no. Before this preview existed that refusal is exactly what "
        f"a dry run PRINTED — the probe's synthetic reply carries no `ok` line — accusing a host "
        f"it had never contacted"
    )


_WOULD_LAUNCH_SHAPE = (
    f"start each process below detached, with its argv[0] replaced by an "
    f"`otto-tunnel:{SENTINEL_VERSION}` sentinel naming this tunnel's id, direction, role, hop "
    "index, carrier port, carrier, idle timeout and delivery address — that tag "
    "is the whole record, and it is how `tunnel list` and `tunnel remove` find the process "
    'again. `otto.host.daemon.launch_command` wraps each one in `bash -c \'exec -a "$1" '
    '"${@:2}"\'`, run under `systemd-run --user --collect` where that works and `setsid` '
    "where it does not"
)
"""Said ONCE, above the per-process lines, and this is a deliberate departure
from ``otto.link``, whose ``would`` lines are the exact command strings.

A ``tc qdisc replace …`` line is 60 characters and copy-pastes. The tunnel
equivalent is :func:`~otto.host.daemon.launch_command`'s output — several
hundred characters of portability around the sentinel and the argv — and it is
IDENTICAL in shape on all 2n lines. Printing it verbatim six times buries the
part that differs (the host, the direction, the bind address, the two ports)
and buries the ``not checked`` block under it entirely. So the wrapper is
stated once, in full, and each line below carries the argv that varies.
"""


def _unchecked_launch_and_verify(count: int) -> str:
    return (
        f"the {count} launches themselves and the post-add verify. A real run starts them "
        f"downstream-first, re-scans the chain for their sentinels, and reaps EVERYTHING it "
        f"started if any launch fails or any process is missing — so this preview is a plan, "
        f"not a promise that the tunnel comes up"
    )


def _would_reuse(tunnel_id: str, *, ensure: bool) -> str:
    """Say, as a dry-run line, what ``exist_ok`` (and ``ensure``) would do first."""
    degraded = "remove it and build it again" if ensure else "refuse it"
    return (
        f"first look for a live {tunnel_id}: return it as it is, launching nothing, when its "
        f"dest, carrier, idle timeout and delivery address match and it is healthy; "
        f"{degraded} when it is degraded; refuse it when anything differs or a hop does "
        "not answer. Otherwise"
    )


def _plan_add(
    lab: "LabView",
    specs: list[EndpointSpec],
    *,
    port: int,
    protocol: str,
    dest: EndpointSpec | None,
    carrier_obj: TunnelCarrier,
    setup: TunnelSetup,
    exist_ok: bool = False,
    ensure: bool = False,
    used: set[int] | None = None,
) -> AddedTunnel:
    """Preview :func:`add_tunnel` without contacting anything.

    *used* holds the ports a burst's earlier previews took; this one's
    carrier ports are added to it, so a range previews distinct pairs.

    Everything reachable here is pure — the chain's four structural refusals
    (:func:`validate_path`), per-hop address resolution for normal
    hosts, the ``--dest``-in-chain refusal, the tunnel id, free-port selection
    given a ``used`` set, the whole 2n process plan and every argv, the
    sentinel codec and :func:`~otto.host.daemon.launch_command`. Each refusal
    is raised, not collected: they are the same refusals a real run makes, from
    the same data, so a dry run that swallowed them would be less faithful,
    not safer.

    The carrier ports are the one place a pure computation is not a
    measurement. This preview keeps :func:`pick_free_port`'s deterministic,
    lowest-first search given ``used`` — a real run instead draws each port
    at random from its budget (:func:`pick_random_free_port`, #442), so the
    preview's pair is doubly provisional: a dry run's ``used`` is only
    ``{service_port}`` where a real run's is the union of every hop's
    listening ports, AND a dry run's search order is not the real one's. The
    numbers are still worth printing — they are ports a clean chain has free
    — but they are marked provisional where they appear AND named in
    :data:`_UNCHECKED_FREE_PORTS`, and they are kept out of
    :attr:`AddedTunnel.carrier_fwd` so no caller can read them as an
    allocation.
    """
    path = planned_path(lab, specs, dest=dest)
    planned, dest_hop = path.chain, path.dest
    tunnel = Tunnel(
        protocol=protocol,
        service_port=port,
        path=tuple(p.hop for p in planned),
        dest=dest_hop.hop.host if dest_hop else None,
        setup=setup,
    )
    used = used if used is not None else set()
    used.add(port)
    carrier_fwd = pick_free_port(used)
    carrier_rev = pick_free_port(used | {carrier_fwd})
    used |= {carrier_fwd, carrier_rev}

    chain = " -> ".join(
        f"{p.hop.host}@{p.hop.interface}" if p.hop.interface else p.hop.host for p in planned
    )
    delivery = (
        f"{dest_hop.hop.host} ({dest_hop.ip or 'address unread'})"
        if dest_hop is not None
        else f"{_LOOPBACK} on {planned[-1].hop.host}"
    )
    would = [
        *([_would_reuse(tunnel.id, ensure=ensure)] if exist_ok else []),
        f"build {tunnel.id}: {chain}, {protocol}:{port}, delivering to {delivery}",
        (
            f"carry fwd traffic on port {carrier_fwd} and rev on {carrier_rev} — PROVISIONAL, "
            f"see the first `not checked` line"
        ),
    ]
    unresolved = [p.hop.host for p in planned if p.ip is None]
    if dest_hop is not None and dest_hop.ip is None:
        unresolved.append(dest_hop.hop.host)
    unchecked: list[str] = []
    if unresolved:
        unchecked.append(_unresolved_addresses(unresolved))
    else:
        ips = [p.ip or "" for p in planned]
        deliver_fwd = dest_hop.ip if dest_hop is not None and dest_hop.ip else _LOOPBACK
        procs = _process_plan(
            tunnel,
            ips,
            carrier_fwd,
            carrier_rev,
            deliver_fwd,
            carrier_obj,
            idle_timeout=setup.idle_timeout,
        )
        if carrier_obj.preparation:
            would.append(f"first {carrier_obj.preparation}")
        would.append(_WOULD_LAUNCH_SHAPE)
        would.extend(
            f"{planned[proc.hop_index].hop.host} {proc.direction.value}/{proc.role.value}: "
            f"{' '.join(proc.argv)}"
            for proc in procs
        )
        unchecked.append(_UNCHECKED_FREE_PORTS)
    unchecked.append(_UNCHECKED_CONFLICTS)
    unchecked.append(_unchecked_tools(carrier_obj))
    unchecked.append(_unchecked_launch_and_verify(2 * len(planned)))
    return AddedTunnel(
        tunnel=tunnel,
        carrier_fwd=None,
        carrier_rev=None,
        plan=DryRunPlan(would, unchecked),
    )


def _sentinel_for(tunnel: Tunnel, proc: "_ProcSpec") -> str:
    """Build the argv[0] tag for one plan entry — one home for the real and planned launches."""
    return encode_sentinel(
        tunnel=tunnel,
        direction=proc.direction,
        role=proc.role,
        hop_index=proc.hop_index,
        carrier_port=proc.carrier_port,
    )


def ensure_dest_outside_chain(dest_host: str, chain_host_ids: set[str]) -> None:
    """Refuse a ``--dest`` that names a host already in the path (spec §6.3).

    Public: ``otto tunnel check`` makes the same refusal before probing a ``--dest``.
    """
    if dest_host in chain_host_ids:
        raise ValueError(
            f"--dest {dest_host!r} names a host already in the tunnel path "
            f"({', '.join(sorted(chain_host_ids))}) — --dest must be a host OUTSIDE "
            "the tunnel path: delivering to a chain endpoint's own service IP feeds "
            "the reverse ingress and creates a forwarding loop the post-add verify "
            "cannot detect (spec §6.3 requires a third host)"
        )


def _differences(wanted: Tunnel, live: Tunnel) -> list[str]:
    """Each attribute *live* differs from *wanted* in, as ``<name>: wanted X, live Y``.

    The id already matched, and it hashes the path, the protocol and the port,
    so only the attributes it does not cover are compared.
    """

    def dest(value: str | None) -> str:
        return value or "loopback on the last hop"

    def idle(value: int | None) -> str:
        return "never" if value is None else f"{value} s"

    rows = [("dest", dest(wanted.dest), dest(live.dest))]
    want, have = wanted.setup, live.setup
    if want is not None and have is not None:
        rows += [
            ("carrier", want.carrier, have.carrier),
            ("idle timeout", idle(want.idle_timeout), idle(have.idle_timeout)),
            ("delivery address", want.delivery or "unknown", have.delivery or "unknown"),
        ]
    return [f"{name}: wanted {a}, live {b}" for name, a, b in rows if a != b]


def _reusable(wanted: Tunnel, live: DiscoveredTunnel, *, ensure: bool) -> bool:
    """Whether ``exist_ok`` returns *live* as it is; ``False`` when *ensure* rebuilds it.

    Raises:
        ValueError: *live* differs from *wanted*, did not record its carrier,
            idle timeout and delivery address, has a hop that did not answer,
            or is degraded without *ensure*.
    """
    tid = live.tunnel.id
    remove = f"remove it first (otto tunnel remove {tid})"
    if live.tunnel.setup is None:
        raise ValueError(
            f"tunnel {tid!r} already exists, but its processes do not record their carrier, "
            "idle timeout and delivery address (an otto before 0.22 launched it, or the record "
            f"is unreadable), so it cannot be confirmed to match; {remove}"
        )
    diffs = _differences(wanted, live.tunnel)
    if diffs:
        raise ValueError(
            f"tunnel {tid!r} already exists on this path and port, but differs: "
            f"{'; '.join(diffs)}; {remove}, or ask for it as it is"
        )
    if live.health == "uncertain":
        raise ValueError(
            f"tunnel {tid!r} already exists, but a hop did not answer, so its health is "
            f"unknown ({live.status}); try again once every hop answers"
        )
    if live.health == "degraded" and not ensure:
        raise ValueError(
            f"tunnel {tid!r} already exists but is {live.status}; pass ensure "
            f"(--ensure) to rebuild it, or {remove}"
        )
    return live.health == "ok"


async def _clear(lab: "LabView", degraded: list[DiscoveredTunnel]) -> None:
    """Remove the *degraded* tunnels, in one reap, so ``ensure`` can build them again.

    Raises:
        HostUnreachableError: a hop of one did not answer the kill, or the
            re-scan after it.
        HostCommandError: every hop answered, but a process of one survived.
    """
    from ..lab_view import whole_lab

    ids = {live.tunnel.id for live in degraded}
    removed = await _reap(whole_lab(lab), lambda t: t.id in ids)
    chain = {hop.host for live in degraded for hop in live.tunnel.path}
    lost = [host for host in removed.unreachable if host in chain]
    if removed.survivors or lost:
        left = [f"pid {pid} on {host}" for host, pid in removed.survivors]
        left += [f"no answer from {host}" for host in lost]
        error = HostUnreachableError if lost else HostCommandError
        raise error(
            f"could not clear degraded tunnel(s) {', '.join(sorted(ids))} to rebuild them: "
            f"{', '.join(left)}"
        )


async def add_tunnel(
    lab: "LabView",
    *,
    hosts: list[EndpointSpec],
    port: int,
    protocol: str = "tcp",
    dest: EndpointSpec | None = None,
    carrier: str = DEFAULT_CARRIER,
    idle_timeout: int | None = None,
    exist_ok: bool = False,
    ensure: bool = False,
) -> AddedTunnel:
    """Build a bidirectional host-resident tunnel and verify it came up (spec §6).

    Launch order is downstream-first per direction; any launch failure or a
    failed post-add verify reaps everything already started — no half-tunnels
    survive a failed add. "Started" is tracked from the moment a launch is
    *attempted*, not from a confirmed ack: a launch ``exec`` that times out
    only bounds how long we waited for the reply, not whether the command
    reached the host, so even a first-launch timeout triggers rollback.
    The *carrier* names a registered :class:`~otto.tunnel.carrier.TunnelCarrier`
    (chain-wide; default ``"socat"``).

    *idle_timeout* ``None`` (the default) means the tunnel and every flow
    through it stay up until removed; an int drops a connection or UDP flow
    quiet for that many seconds, never the tunnel.

    A tunnel already up with this one's id (the same path, protocol and port)
    is refused by default. With *exist_ok*, it is returned instead, with
    :attr:`AddedTunnel.created` ``False`` and nothing launched, when every
    other attribute matches too (dest, carrier, idle timeout, delivery
    address) and it is healthy. Any difference is refused, naming each one, and so is a tunnel
    an otto before 0.22 launched, which did not record its carrier, idle
    timeout and delivery address. A degraded one (processes missing) is refused naming its health,
    unless *ensure* is set: *ensure* implies *exist_ok*, and removes a
    degraded match and builds it again. A match whose health is unknown,
    because a hop did not answer, is always refused.

    Under ``--dry-run`` nothing below the short-circuit runs: the report comes
    back with :attr:`~AddedTunnel.plan` set and both carrier ports ``None``.
    The short-circuit sits ABOVE ``resolve_chain`` — above the read
    backstop in ``otto.tunnel.discovery._device_read``, which would
    otherwise raise — because the preview needs this call's whole intent and a
    command string does not carry it. It sits BELOW the carrier lookup and the
    protocol check, which are pure and refuse identically either way.
    """
    (added,) = await add_tunnels(
        lab,
        hosts=hosts,
        ports=[port],
        protocol=protocol,
        dest=dest,
        carrier=carrier,
        idle_timeout=idle_timeout,
        exist_ok=exist_ok,
        ensure=ensure,
    )
    return added


async def add_tunnels(
    lab: "LabView",
    *,
    hosts: list[EndpointSpec],
    ports: Sequence[int],
    protocol: str = "tcp",
    dest: EndpointSpec | None = None,
    carrier: str = DEFAULT_CARRIER,
    idle_timeout: int | None = None,
    exist_ok: bool = False,
    ensure: bool = False,
) -> list[AddedTunnel]:
    """Build one tunnel per port in *ports*, all along the same path, as one burst (#1619).

    Each tunnel is what :func:`add_tunnel` builds for its port, and every
    argument means what it means there. The steps the tunnels share run once
    for the whole burst: resolving the path, the conflict scan, the tool
    check, the carrier's own set-up (``TunnelCarrier.prepare``), the free-port
    probe and the post-add verify. The launches run in
    order, each tunnel downstream-first, since every tunnel's processes sit on
    the same hosts. Every tunnel gets carrier ports of its own.

    The burst is all or nothing: a refusal is raised before anything is
    launched, and a failed launch or verify removes every tunnel the burst
    started. A tunnel *exist_ok* found already up is returned as it is, and
    never removed by that rollback. One exception is *ensure*: the degraded
    tunnels it clears are removed before the launches, so a failed launch
    leaves them removed, not as they were. The pre-launch
    refusals see only live otto tunnels; a port another program holds is
    found by the verify, after the launches, and rolled back.

    The result is in the order of *ports*.

    Raises:
        ValueError: *ports* is empty, names a port twice or holds more than
            the carrier takes in one add
            (:attr:`~otto.tunnel.carrier.TunnelCarrier.max_ports`), or any
            refusal :func:`add_tunnel` makes, for any of the ports.
    """
    from ..check.hosts import alongside, on_every_host

    protocol = protocol.lower()
    carrier_obj = build_carrier(name=carrier)()
    if not ports:
        raise ValueError("no port given: name at least one")
    twice = sorted(p for p, n in Counter(ports).items() if n > 1)
    if twice:
        raise ValueError(f"port(s) {', '.join(map(str, twice))} named more than once")
    if protocol not in carrier_obj.supported_protocols:
        supported = ", ".join(sorted(carrier_obj.supported_protocols))
        raise ValueError(
            f"carrier {carrier!r} does not support protocol {protocol!r} (use {supported})"
        )
    if idle_timeout is not None and (
        isinstance(idle_timeout, bool) or not isinstance(idle_timeout, int) or idle_timeout < 1
    ):
        raise ValueError(
            f"idle timeout must be a whole number of seconds, at least 1 (got {idle_timeout!r});"
            " leave it unset for a tunnel that never times out"
        )
    if idle_timeout is not None and not carrier_obj.supports_idle_timeout:
        raise ValueError(
            f"carrier {carrier!r} cannot drop an idle connection; leave the idle timeout unset"
        )
    if len(ports) > carrier_obj.max_ports:
        raise ValueError(
            f"{len(ports)} ports is more than one add takes with carrier {carrier!r} "
            f"({carrier_obj.max_ports}); add them in parts"
        )
    exist_ok = exist_ok or ensure
    setup = TunnelSetup(carrier=carrier, idle_timeout=idle_timeout)
    if is_dry_run():
        planned: list[AddedTunnel] = []
        provisional: set[int] = set(ports)
        for port in ports:
            preview = _plan_add(
                lab,
                hosts,
                port=port,
                protocol=protocol,
                dest=dest,
                carrier_obj=carrier_obj,
                setup=setup,
                exist_ok=exist_ok,
                ensure=ensure,
                used=provisional,
            )
            planned.append(preview)
        return planned
    # Every refusal lab data can make, the destination's scope included,
    # before a container hop's resolution contacts its parent.
    planned_path(lab, hosts, dest=dest)
    if dest is None:
        resolved, dest_hop = await resolve_chain(lab, hosts), None
    else:
        # The dest is never one of the chain's hosts, so it resolves alongside.
        both = await alongside(resolve_chain(lab, hosts), resolve_endpoint(lab, dest))
        resolved, dest_hop = both.first, both.second
    setup = replace(setup, delivery=dest_hop.ip if dest_hop else _LOOPBACK)
    tunnels = [
        Tunnel(
            protocol=protocol,
            service_port=port,
            path=tuple(r.hop for r in resolved),
            dest=dest_hop.hop.host if dest_hop else None,
            setup=setup,
        )
        for port in ports
    ]
    from ..lab_view import whole_lab

    async with contextlib.AsyncExitStack() as locks:
        # In id order, so two bursts that share tunnels never wait on each other.
        for tunnel in sorted(tunnels, key=lambda t: t.id):
            await locks.enter_async_context(_add_lock(tunnel.id))
        # The whole lab, past any project scope: a live tunnel on a host no
        # project targets still holds its id and its service port.
        discovery = await discover_tunnels(whole_lab(lab))
        # Every port is judged, and every refusal made, before anything changes:
        # a degraded tunnel --ensure would rebuild is cleared only once the
        # whole burst is known to go ahead.
        found: dict[str, AddedTunnel] = {}
        degraded: list[DiscoveredTunnel] = []
        for tunnel in tunnels:
            live = next((t for t in discovery.tunnels if t.tunnel.id == tunnel.id), None)
            if live is None or not exist_ok:
                continue
            if _reusable(tunnel, live, ensure=ensure):
                found[tunnel.id] = AddedTunnel(
                    tunnel=live.tunnel,
                    carrier_fwd=live.carrier_ports.get(Direction.FWD),
                    carrier_rev=live.carrier_ports.get(Direction.REV),
                    created=False,
                )
            else:
                degraded.append(live)
        clearing = {live.tunnel.id for live in degraded}
        others = TunnelDiscovery(
            [t for t in discovery.tunnels if t.tunnel.id not in clearing], discovery.unreachable
        )
        build = [t for t in tunnels if t.id not in found]
        for tunnel in build:
            _check_conflicts(others, tunnel)
        built: dict[str, AddedTunnel] = {}
        if build:
            await on_every_host(_require_tools(r.host, carrier_obj) for r in resolved)
            await carrier_obj.prepare(hops=[_carrier_hop(r, carrier_obj) for r in resolved])
            if degraded:
                await _clear(lab, degraded)
            built = await _build(resolved, dest_hop, build, carrier_obj, ports)
    return [found.get(t.id) or built[t.id] for t in tunnels]


async def _build(
    resolved: list[ResolvedHop],
    dest_hop: ResolvedHop | None,
    tunnels: list[Tunnel],
    carrier_obj: TunnelCarrier,
    ports: Sequence[int],
) -> dict[str, AddedTunnel]:
    """Launch and verify *tunnels*, all on *resolved*; remove them all if any fails."""
    # Not at module scope: that would load it for every CLI --help (import-budget guard).
    from ..lifecycle import compensate, held_cancellation

    budget = await probe_port_budget(resolved)
    used = budget.used | set(ports)
    carriers: dict[str, tuple[int, int]] = {}
    for tunnel in tunnels:
        carrier_fwd = pick_random_free_port(used, _carrier_rng, lo=budget.floor)
        carrier_rev = pick_random_free_port(used | {carrier_fwd}, _carrier_rng, lo=budget.floor)
        used |= {carrier_fwd, carrier_rev}
        carriers[tunnel.id] = (carrier_fwd, carrier_rev)

    ips = [r.ip for r in resolved]
    deliver_fwd = dest_hop.ip if dest_hop else _LOOPBACK
    idle_timeout = tunnels[0].setup.idle_timeout if tunnels[0].setup is not None else None
    launched = False
    try:
        for tunnel in tunnels:
            plan = _process_plan(
                tunnel,
                ips,
                *carriers[tunnel.id],
                deliver_fwd,
                carrier_obj,
                idle_timeout=idle_timeout,
            )
            for proc in plan:
                sentinel = _sentinel_for(tunnel, proc)
                host = resolved[proc.hop_index].host
                # Attempting a launch is enough to warrant rollback: the timeout
                # below bounds the ack, not the send, so the command may have
                # already reached the host even if we never see success.
                launched = True
                # An interrupt waits for the line to end: until then it can still
                # start the process, which the rollback's scan would miss. The
                # expire timer's launch is shielded in the same way; its step also
                # confirms the timer, so the two share no more than `compensate`.
                result = await compensate(
                    exec_own(
                        host,
                        launch_command(sentinel, proc.argv),
                        timeout=_TUNNEL_HOST_TIMEOUT,
                        log=LogMode.QUIET,
                    ),
                    what=f"tunnel {tunnel.id} launch on {host.id}",
                )
                if result.timed_out:
                    _raise_launch_timeout(resolved, proc)
                if not result.is_ok:
                    _raise_launch_failure(resolved, proc, result)

        unbound: dict[str, list[int]] = {}
        if carrier_obj.startup_seconds:
            unbound = await _await_listeners(
                resolved, tunnels, carriers, carrier_obj.startup_seconds
            )
        present, unreachable = await _verify_chain(resolved, tunnels)
        if any(t.expected_processes() - present[t.id] for t in tunnels):
            await asyncio.sleep(_VERIFY_RETRY_DELAY)
            present, unreachable = await _verify_chain(resolved, tunnels)
        for tunnel in tunnels:
            missing = tunnel.expected_processes() - present[tunnel.id]
            if missing:
                # Before the rollback below reaps everything: the thief's
                # socket is still there to be named, and will not be after.
                diagnosis = await _diagnose_missing(resolved, missing, tunnel, *carriers[tunnel.id])
                _raise_verify_failure(tunnel, missing, unreachable, diagnosis)
        if unbound:
            # Every process is there and one holds no listener: say so rather
            # than hand back a tunnel that refuses its first connection.
            _raise_not_listening(tunnels, unbound, carrier_obj.startup_seconds)
    except BaseException as exc:
        if launched:
            # Shielded: a Ctrl+C landing during the rollback itself must
            # not tear it — the reap runs to completion (bounded by the
            # teardown deadline) before the cancellation continues
            # (chaos spec: shielded compensating actions). The caught
            # cancellation is held, so a failing reap cannot replace it.
            ids = [t.id for t in tunnels]
            await compensate(
                _kill_tunnel_on([r.host for r in resolved], *ids),
                what=f"tunnel {', '.join(ids)} rollback",
                held=held_cancellation(exc),
            )
        raise
    return {
        t.id: AddedTunnel(tunnel=t, carrier_fwd=carriers[t.id][0], carrier_rev=carriers[t.id][1])
        for t in tunnels
    }


@final
@dataclass(frozen=True, slots=True)
class RemovedReport:
    """What a reap pass tore down — and what refused to die (spec §10)."""

    removed_ids: list[str]
    killed: dict[str, list[int]]
    unreachable: list[str]
    survivors: list[tuple[str, int]]
    """``(host_id, pid)`` processes still present in the post-kill verify scan."""

    plan: "DryRunPlan | None" = None
    """Set when this call was a ``--dry-run``; the four fields above are then
    all EMPTY BY CONSTRUCTION rather than by measurement.

    That distinction is the whole reason the field exists. Before it, a dry-run
    remove printed ``removed (none found)`` and exited 0 — a claim about live
    processes, made without scanning a single host, and byte-identical to the
    answer a real sweep of a clean lab gives. Empty is what a reap that never
    happened LOOKS like; a renderer needs something else to branch on.

    Appended, per the rule :attr:`AddedTunnel.plan` states."""


async def _reap(lab: "LabView", predicate: Any) -> RemovedReport:
    """Discover, kill matching pids per host, then re-scan to verify (spec §10)."""
    observations, unreachable_discovery = await discover_observations(lab)
    ids: set[str] = set()
    by_host: dict[str, list[int]] = {}
    for origin, obs in observations:
        if predicate(obs.parsed.tunnel):
            ids.add(obs.parsed.tunnel.id)
            by_host.setdefault(origin, []).append(obs.pid)

    killed, unreachable, survivors = await _kill_and_settle(lab.hosts, by_host, ids)
    unreachable.update(unreachable_discovery)
    return RemovedReport(
        removed_ids=sorted(ids),
        killed=killed,
        unreachable=sorted(unreachable),
        survivors=survivors,
    )


async def _kill_and_settle(
    hosts: "Mapping[str, Any]", by_host: dict[str, list[int]], ids: set[str]
) -> tuple[dict[str, list[int]], set[str], list[tuple[str, int]]]:
    """Kill *by_host*'s pids, then re-scan until the *ids*' processes have exited.

    The one kill-and-settle of a remove and of a failed add's rollback. Every
    host's kill goes at once, one ``kill`` per host. Each host that answered it
    is re-scanned, for up to the shared settle, and what is still listed then
    survived (spec §10). The re-scan alone decides that: ``kill`` also exits
    non-zero when a process had just ended by itself. Returns the pids each
    answering host was told to kill, the hosts the kill or the last scan could
    not reach, and the survivors as ``(host_id, pid)``.
    """
    from ..check.hosts import on_every_host

    refused: dict[str, str] = {}

    async def reap_on(host_id: str, pids: list[int]) -> bool:
        """Kill *pids* on one host; whether the host answered."""
        host = hosts[host_id]
        kill_cmd = kill_command(pids)
        try:
            result = await exec_own(host, kill_cmd, timeout=_TUNNEL_HOST_TIMEOUT, log=LogMode.QUIET)
        except Exception as e:  # noqa: BLE001 — transparent partial reap
            logger.warning(f"otto tunnel: could not reap on host {host_id!r}: {e}")
            return False
        if result.timed_out:
            logger.warning(f"otto tunnel: timed out reaping host {host_id!r}")
            return False
        if not result.is_ok:
            refused[host_id] = result.output
        return True

    answered = await on_every_host(reap_on(h, pids) for h, pids in by_host.items())
    killed: dict[str, list[int]] = {}
    unreachable: set[str] = set()
    for (host_id, pids), ok in zip(by_host.items(), answered, strict=True):
        if ok:
            killed[host_id] = sorted(pids)
        else:
            unreachable.add(host_id)

    survivors: list[tuple[str, int]] = []
    if killed:
        verify_hosts = [hosts[h] for h in killed]

        def left(scanned: tuple[list[tuple[str, Observation]], list[str]]) -> list[tuple[str, int]]:
            post, _post_unreachable = scanned
            return sorted((origin, obs.pid) for origin, obs in post if obs.parsed.tunnel.id in ids)

        scanned = await rescan_until_exited(
            lambda: _scan_hosts(verify_hosts), lambda scanned: bool(left(scanned))
        )
        survivors = left(scanned)
        unsettled = {origin for origin, _pid in survivors}.union(scanned[1])
        for host_id in sorted(refused.keys() & unsettled):
            logger.warning(f"otto tunnel: kill failed on host {host_id!r}: {refused[host_id]!r}")
        # A host the last verify scan could not reach says nothing about its
        # processes: it is unreachable, never confirmed clean.
        unreachable.update(scanned[1])
    return killed, unreachable, survivors


_UNCHECKED_WHICH_TUNNELS = (
    "which tunnels are live, or whether any are. The processes on the hosts ARE the record, so "
    "a real run learns the answer from the scan above and from nowhere else — this preview "
    "cannot tell you the reap would match anything"
)

_UNCHECKED_REAP_OUTCOME = (
    "whether the kills land. A real run re-scans every host it killed on and reports any "
    "process still present as a SURVIVOR, exiting 1. It also names the hosts it could not "
    "reach — a tunnel can outlive a partial reap on exactly those"
)


def _plan_remove(lab: "LabView", *, tunnel_id: str | None) -> RemovedReport:
    """Preview :func:`remove_tunnel` / :func:`remove_all_tunnels` without contacting anything.

    What lab data alone proves is the SCOPE of the sweep, and that is the part
    worth previewing: which hosts get scanned is decided by the declared
    ``has_bash`` flag, not by anything on the wire, so a host silently excluded
    from the reap — the way a tunnel leaks un-reapable processes — is visible
    here. Everything after that is a measurement.

    Nothing else can be said, and pretending otherwise is what this replaces:
    the old dry run printed ``removed (none found)`` and exited 0, which is a
    statement about live processes on hosts nobody scanned.
    """
    scannable = sorted(h.id for h in lab.hosts.values() if h.has_bash)
    target = f"tunnel {tunnel_id!r}" if tunnel_id is not None else "EVERY otto tunnel"
    hosts = ", ".join(scannable) or "<none: no lab host declares has_bash>"
    would = [
        f"scan {len(scannable)} has_bash host(s) for tagged tunnel processes: {hosts}",
        f"kill every process whose sentinel names {target} (all hops, both directions)",
        "re-scan the hosts it killed on to verify those pids are gone",
    ]
    unchecked = [_UNCHECKED_WHICH_TUNNELS, _UNCHECKED_REAP_OUTCOME]
    return RemovedReport(
        removed_ids=[],
        killed={},
        unreachable=[],
        survivors=[],
        plan=DryRunPlan(would, unchecked),
    )


async def remove_tunnel(lab: "LabView", *, tunnel_id: str) -> RemovedReport:
    """Reap one tunnel by id, then verify its processes are actually gone.

    Under ``--dry-run`` this returns a plan and kills nothing — see
    :attr:`RemovedReport.plan`.
    """
    if is_dry_run():
        return _plan_remove(lab, tunnel_id=tunnel_id)
    return await _reap(lab, lambda t: t.id == tunnel_id)


async def remove_all_tunnels(*, lab: "LabView") -> RemovedReport:
    """Reap every otto tunnel (owner-agnostic), with the same verify pass.

    Under ``--dry-run`` this returns a plan and kills nothing. The
    short-circuit is here rather than in ``_reap`` because the two entry
    points differ in exactly the thing the preview has to state — the SCOPE of
    the reap — and a predicate is not a sentence.
    """
    if is_dry_run():
        return _plan_remove(lab, tunnel_id=None)
    return await _reap(lab, lambda _t: True)
