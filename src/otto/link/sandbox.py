"""A throwaway netns + veth pair ``otto link check`` tests netem inside.

Every artifact a check creates is tagged ``otto-check-<id>`` and torn down in
a ``finally`` (global constraint); this module is that lifecycle. A run that
was killed mid-check leaves a namespace behind — :func:`sweep_stale` finds
and removes those before a new check starts, once they are older than any
run could still be using, so a crashed run never leaks a netns onto the host
permanently. Every sandbox has its own addresses: its ``/30`` is drawn to
miss every namespace the sweep's listing showed, and once it is up, the
host must route its namespace address through its own veth, or its rows
fail. So a leftover still too young to sweep, or a second check running on
the same host, never takes a sandbox's probes unnoticed.

Every command here is privileged (``ip netns``, ``ip link``) and goes through
:func:`~otto.check.fingerprint.check_root_run`, which never raises on a
non-ok result: a sandbox that fails to come up is a verdict for the caller
(:func:`open_sandbox` hands back the first failed result), not a transport
error.
"""

import contextlib
import functools
import secrets
from collections.abc import AsyncGenerator, Callable, Iterable
from dataclasses import dataclass
from ipaddress import ip_network
from typing import Any

from typing_extensions import final

from ..check.errors import CheckHostUnreachableError
from ..check.fingerprint import check_exec, check_root_run
from ..check.sweep import left_line, sweepable, swept_note
from ..host.shell_quote import shell_operand
from ..result import CommandResult
from .hostio import LinkCommandFailedError, LinkHostUnreachableError, exec_read
from .params import LinkImpairer
from .placement import route_dev
from .receive import CHECK_VETH_PREFIX, OwnDevice, is_check_veth, own_devices, read_links
from .route import route_get_command
from .sitecore import discard_unused

NETNS_DIR = "/var/run/netns"
"""Where ``ip netns add`` puts each namespace's file (a symlink into ``/run`` on
modern systems); its mtime is when the namespace was created."""
SWEEP_LIST_COMMAND = (
    f"ip netns list 2>/dev/null && ls {NETNS_DIR}/. >/dev/null 2>&1 || "
    f"[ ! -d {NETNS_DIR} ] || echo @unlisted; "
    'echo "@now $(date +%s)"; '
    f"stat -c '@mtime %Y %n' {NETNS_DIR}/otto-check-* 2>/dev/null || true"
)
"""One read-only command that lists every namespace, the host's clock, and
each ``otto-check-*`` namespace file's mtime, for :func:`parse_stale`.

A failed list is marked, except on a host that keeps no namespaces at all.
``ip`` also succeeds when it may not open the directory, so ``ls`` says whether
that can be read and searched."""
_NAME_PREFIX = "otto-check-"


SUBNET = ip_network("198.18.0.0/15")
"""Where every sandbox's addresses come from.

It is the range RFC 2544 reserves for network benchmarking, so it should not
clash with a real network."""
_SLOTS = SUBNET.num_addresses // 4
"""How many ``/30`` blocks :data:`SUBNET` holds: one per sandbox token, modulo this."""
_DRAWS = 8
"""How many tokens :func:`fresh_sandbox` draws before it keeps one whose ``/30`` is taken.

With 32768 blocks, even a host holding a hundred sandboxes turns a draw down
about one time in 300, so eight draws in a row never all miss in practice.
The route check in :func:`open_sandbox` catches the case anyway."""

_draw_token: Callable[[], str] = functools.partial(secrets.token_hex, 3)
"""Draws a fresh sandbox token; a module-level seam so a test can pin the draws."""


@dataclass(frozen=True)
class Sandbox:
    """The names and addresses of one throwaway netns + veth pair, all from one token."""

    name: str
    """The network namespace, ``otto-check-<6 hex>``."""

    veth: str
    """The root-side end of the veth pair, ``ock<6 hex>`` (fits IFNAMSIZ)."""

    peer: str
    """The namespace-side end, ``ock<6 hex>p``."""

    root_ip: str
    """Address given to :attr:`veth`, in the root namespace; the first host of its ``/30``."""

    ns_ip: str
    """Address given to :attr:`peer`, inside :attr:`name`; the second host of its ``/30``."""


def _from_token(token: str) -> Sandbox:
    """Name a sandbox after *token*, and give it the ``/30`` of :data:`SUBNET` the token picks.

    Every sandbox on a host has its own ``/30``. Two sharing one would each add
    the same connected route through their own veth, and the kernel would send
    both runs' probes into whichever namespace came first. A second check on
    the same host, or a leftover too young to sweep, would then measure the
    wrong namespace. Two tokens pick the same block one time in 32768;
    :func:`fresh_sandbox` steps around the blocks already in use, and
    :func:`open_sandbox` checks the route.
    """
    try:
        slot = int(token, 16) % _SLOTS
    except ValueError:
        slot = 0  # a name otto did not make: only ever torn down, never addressed
    base = SUBNET.network_address + 4 * slot
    return Sandbox(
        name=f"{_NAME_PREFIX}{token}",
        veth=f"{CHECK_VETH_PREFIX}{token}",
        peer=f"{CHECK_VETH_PREFIX}{token}p",
        root_ip=str(base + 1),
        ns_ip=str(base + 2),
    )


def new_sandbox(token: str | None = None) -> Sandbox:
    """Build a :class:`Sandbox` from *token*, or a fresh random one."""
    return _from_token(token if token is not None else _draw_token())


def fresh_sandbox(listed: list[str]) -> Sandbox:
    """Draw a new :class:`Sandbox` whose ``/30`` no ``otto-check-*`` namespace in *listed* has.

    *listed* is every namespace the host's sweep listing showed
    (:attr:`SweepResult.listed`). A draw that lands on one of their blocks is
    drawn again, up to ``_DRAWS`` (8) times; the last draw is kept even
    then, and :func:`open_sandbox`'s route check fails it loudly.
    """
    taken = {sandbox_from_name(name).root_ip for name in listed if name.startswith(_NAME_PREFIX)}
    for _ in range(_DRAWS):
        sb = new_sandbox()
        if sb.root_ip not in taken:
            return sb
    return sb


def sandbox_from_name(name: str) -> Sandbox:
    """Rebuild the :class:`Sandbox` whose namespace is *name* — the inverse of :func:`new_sandbox`.

    Used by :func:`sweep_stale`, which only ever has the namespace name (from
    ``ip netns list``) and needs the veth/peer names to tear it down the same
    way :func:`open_sandbox` would have.
    """
    return _from_token(name.removeprefix(_NAME_PREFIX))


def setup_commands(sb: Sandbox) -> list[str]:
    """Build the ordered privileged commands that bring *sb* up.

    Every name is one shell operand (:func:`~otto.host.shell_quote.shell_operand`);
    the generated names never need quoting, so the commands read the same.
    """
    name, veth, peer = (shell_operand(word) for word in (sb.name, sb.veth, sb.peer))
    ns = f"ip netns exec {name} "
    return [
        f"ip netns add {name}",
        f"ip link add {veth} type veth peer name {peer}",
        f"ip link set {peer} netns {name}",
        f"ip addr add {sb.root_ip}/30 dev {veth}",
        f"ip link set {veth} up",
        f"{ns}ip addr add {sb.ns_ip}/30 dev {peer}",
        f"{ns}ip link set {peer} up",
        f"{ns}ip link set lo up",
    ]


def teardown_commands(sb: Sandbox) -> list[str]:
    """Build the ordered privileged commands that remove *sb*, however far up it got.

    Killing the namespace's processes first matters: deleting a netns does
    not stop processes still running inside it, and a listener left behind
    keeps the namespace alive. Every step is its own best-effort — a step
    that never ran (setup failed before it) is harmless to attempt anyway.
    """
    return [
        f"for p in $(ip netns pids {sb.name} 2>/dev/null); do kill $p 2>/dev/null; done; true",
        f"ip link del {sb.veth} 2>/dev/null || true",
        f"ip netns del {sb.name} 2>/dev/null || true",
    ]


_NOW_FIELDS = 2
"""``@now <epoch>``."""
_MTIME_FIELDS = 3
"""``@mtime <epoch> <path>``."""


@dataclass(frozen=True)
class StaleNamespace:
    """One ``otto-check-*`` namespace a sweep found, and how old the host says it is."""

    name: str
    age_s: int | None
    """Seconds since it was created, on the host's own clock; ``None`` when the
    host could not say (no ``stat`` or ``date`` output for it)."""


def parse_stale(output: str) -> list[StaleNamespace]:
    """Pull ``otto-check-*`` namespaces and their ages out of :data:`SWEEP_LIST_COMMAND`'s output.

    ``ip netns list`` may annotate each line (e.g. ``" (id: 0)"``); only the
    first token is the namespace name, and anything not ours is ignored. A
    namespace's age is the host's clock (the ``@now`` line) less its file's
    mtime (an ``@mtime`` line), which ``ip netns add`` sets once, when it
    creates the namespace. Both come from the host, so the controller's clock
    never enters into it.

    Raises:
        LinkCommandFailedError: the host could not list its namespaces.
    """
    if "@unlisted" in output:
        raise LinkCommandFailedError("the host could not list its network namespaces")
    now: int | None = None
    created: dict[str, int] = {}
    names: list[str] = []
    for line in output.splitlines():
        fields = line.split()
        if not fields:
            continue
        if fields[0] == "@now" and len(fields) == _NOW_FIELDS and fields[1].isdigit():
            now = int(fields[1])
        elif fields[0] == "@mtime" and len(fields) == _MTIME_FIELDS and fields[1].isdigit():
            created[fields[2].rsplit("/", 1)[-1]] = int(fields[1])
        elif fields[0].startswith(_NAME_PREFIX):
            names.append(fields[0])
    return [
        StaleNamespace(
            name,
            now - created[name] if now is not None and name in created else None,
        )
        for name in dict.fromkeys(names)
    ]


@dataclass(frozen=True)
class SweepResult:
    """What :func:`sweep_stale` did on one host, and every namespace it found there."""

    said: list[str]
    """One display line per ``otto-check-*`` namespace found, saying if it was swept or left."""
    listed: list[str]
    """Every ``otto-check-*`` namespace the listing showed, swept or left, for
    :func:`fresh_sandbox` to step around."""


SWEPT_DEVICE_COMMANDS = 6
"""The most commands :func:`sweep_stale` sends for one leftover ``ifb`` device: the listing that
shows it is still the same one, its qdiscs, their filters, the filters of its receive hook, the
removal, and the listing that proves it."""


def _still_in_use(found: list[StaleNamespace]) -> list[str]:
    """Return the namespaces of *found* that are too young to be leftovers for sure."""
    return [ns.name for ns in found if ns.age_s is not None and not sweepable(ns.age_s)]


async def checked_interfaces(host: Any) -> set[str]:
    """Return the interfaces on *host* of the link checks that may be running there."""
    listing = (await exec_read(host, SWEEP_LIST_COMMAND)).output
    return {sandbox_from_name(name).veth for name in _still_in_use(parse_stale(listing))}


async def in_use_by_checks(host: Any, netdevs: Iterable[str | None]) -> set[str] | RuntimeError:
    """Return which interfaces link checks may be using on *host*, or why it could not say.

    The host is asked only when one of *netdevs* has the name of a check's interface.
    """
    if not any(map(is_check_veth, netdevs)):
        return set()
    try:
        return await checked_interfaces(host)
    except RuntimeError as e:
        return e


@final
@dataclass(frozen=True, slots=True)
class Spared:
    """Why an interface is left alone, because a link check may be using it."""

    why: str
    busy: bool
    """Whether a check that may be running has it, or the host could not say."""


def why_spared(netdev: str | None, in_use: set[str] | RuntimeError) -> Spared | None:
    """Return why nobody may touch *netdev*, or what serves it, now; ``None`` when it is no check's.

    *in_use* has the interfaces of the checks that may be running
    (:func:`in_use_by_checks`), or why the host could not name them.
    """
    if not is_check_veth(netdev):
        return None
    if isinstance(in_use, RuntimeError):
        return Spared(f"otto could not read it: {in_use}", busy=False)
    if netdev not in in_use:
        return None
    return Spared("an 'otto link check' that may still be running uses it", busy=True)


async def _sweep_devices(host: Any, configured: Callable[[], LinkImpairer]) -> list[str]:
    """Remove the ``ifb`` devices of otto's whose interface is gone from *host*; say so.

    A device otto made for a sandbox's veth is one of them once the sandbox is
    gone. One whose interface is there belongs to that interface. One with
    something on it that is not otto's stays, and its line says why. One that
    fails does not stop the others.
    """
    try:
        found = own_devices(await read_links(host, strict=True))
        return [await _sweep_device(host, configured, own) for own in found if own.netdev is None]
    except LinkHostUnreachableError as e:
        raise CheckHostUnreachableError(str(e)) from e
    except LinkCommandFailedError as e:
        return [f"could not remove leftover ifb devices on {host.id}: {e}"]


async def _sweep_device(host: Any, configured: Callable[[], LinkImpairer], own: OwnDevice) -> str:
    """Remove *own* from *host* unless it has to stay; return the line that says which."""
    try:
        why = await discard_unused(host, configured(), own)
    except (LinkCommandFailedError, ValueError) as e:
        return f"could not remove leftover ifb device {own.name} on {host.id}: {e}"
    if why:
        return f"left ifb device {own.name} on {host.id}: {why}"
    return f"swept leftover ifb device {own.name} on {host.id}"


async def sweep_stale(host: Any, configured: Callable[[], LinkImpairer]) -> SweepResult:
    """Tear down every ``otto-check-*`` namespace on *host* old enough to sweep; say what happened.

    A namespace older than :data:`~otto.check.sweep.SWEEP_MIN_AGE_S`, or one whose
    age the host could not give, is torn down the way :func:`open_sandbox`
    would have; a younger one may be a check running on this host right now,
    and is left. One display line per namespace found, either way. An ``ifb``
    device that served a sandbox goes when the sandbox is gone, unless the host's
    impairer finds something on it that is not otto's. *configured* returns that
    impairer, and is called only when there is such a device.
    """
    listing = await check_exec(host, SWEEP_LIST_COMMAND)
    try:
        found = parse_stale(listing.output)
    except LinkCommandFailedError as e:
        return SweepResult([f"looked for no leftovers on {host.id}: {e}"], [])
    said, in_use = [], _still_in_use(found)
    for stale in found:
        if stale.age_s is not None and stale.name in in_use:
            said.append(left_line(f"{stale.name} namespace", host.id, stale.age_s, verb="created"))
            continue
        for cmd in teardown_commands(sandbox_from_name(stale.name)):
            await check_root_run(host, cmd)
        note = swept_note(stale.age_s, verb="created")
        said.append(f"swept leftover sandbox {stale.name} on {host.id} ({note})")
    said += await _sweep_devices(host, configured)
    return SweepResult(said, [stale.name for stale in found])


def route_command(sb: Sandbox) -> str:
    """Ask the host which device reaches *sb*'s namespace address: it must be *sb*'s own veth."""
    return route_get_command(sb.ns_ip)


@dataclass(frozen=True)
class SandboxProblem:
    """Why a sandbox cannot be used: a setup step failed, or its address routes elsewhere."""

    result: CommandResult
    """The failed setup step's result, or the route check's."""
    clash: str | None = None
    """Set when the sandbox came up but the host routes its namespace address
    through another device: another namespace there has the same ``/30``, and
    this sandbox's probes would measure that one."""


@contextlib.asynccontextmanager
async def open_sandbox(host: Any, sb: Sandbox) -> AsyncGenerator[SandboxProblem | None, None]:
    """Bring *sb* up on *host*, check its route, yield the outcome, ALWAYS tear it down.

    Runs :func:`setup_commands` in order, stopping at the first failure, then
    asks the host which device reaches the namespace (:func:`route_command`).
    Yields ``None`` when every step succeeded and the route goes through
    *sb*'s own veth. Otherwise it yields a :class:`SandboxProblem`: a failed
    setup step's result, for the caller to skip every row with, or a
    ``clash`` naming the device the address routes through instead, for it to
    fail every row with. :func:`teardown_commands` always runs in a
    ``finally``, whether setup failed part-way or the caller's own body raises.
    """
    problem: SandboxProblem | None = None
    try:
        for cmd in setup_commands(sb):
            result = await check_root_run(host, cmd)
            if not result.is_ok:
                problem = SandboxProblem(result)
                break
        if problem is None:
            problem = await _check_route(host, sb)
        yield problem
    finally:
        for cmd in teardown_commands(sb):
            await check_root_run(host, cmd)


async def _check_route(host: Any, sb: Sandbox) -> SandboxProblem | None:
    """``None`` when *host* routes *sb*'s namespace address through *sb*'s own veth."""
    routed = await check_exec(host, route_command(sb))
    dev = route_dev(routed.output) if routed.is_ok else None
    if dev == sb.veth:
        return None
    return SandboxProblem(
        routed,
        clash=(
            f"the sandbox's address {sb.ns_ip} on {host.id} routes via "
            f"{dev or 'nothing otto could read'}, not {sb.veth}: another namespace there "
            "has the same /30 (another check?)"
        ),
    )
