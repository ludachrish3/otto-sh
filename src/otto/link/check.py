"""``otto link check``: prove each netem feature on the hosts that would impair a link.

The link's placement decides which hosts are checked (spec 2026-09-24 §4.1):
each endpoint's host, or the in-path middlebox. On each one otto builds a
throwaway ``otto-check-<id>`` namespace (:mod:`otto.link.sandbox`), applies
every feature to the root-side veth through the same
:class:`~otto.link.netem.NetEmImpairer` builders ``impair`` uses, and measures
the effect with the probe kit (:mod:`otto.link.probes`), turning each
measurement into a verdict (:mod:`otto.link.judge`). The user's interfaces are
never touched by this pass; ``--live`` then re-proves the features a real
netdev can change on the link itself (:mod:`otto.link.check_live`).

Each feature is one small ``_run_<feature>`` coroutine over a
``_SandboxCtx``, and every row is wrapped by ``_run_row``, which
records the commands it ran and what they printed (the evidence ``-v`` and
``--report`` show) and clears the veth afterwards so no row leaks into the
next. The measurements themselves are shared with ``--live``
(``otto.link._check_rows``).
"""

import dataclasses
import functools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any

from typing_extensions import final, override

from ..check.errors import CheckHostUnreachableError
from ..check.fingerprint import (
    ELEVATION_TIMEOUT_S,
    LINK_TOOLS,
    LINK_VERSIONS,
    Elevation,
    HostFingerprint,
    check_root_run,
    probe_elevation,
    probe_fingerprint,
)
from ..check.hosts import on_every_host
from ..check.proven import range_labels
from ..check.render import CheckRow, CheckSection, proven_range_line
from ..check.sweep import (
    COMMAND_ALLOWANCE_S,
    SWEEP_MIN_AGE_S,
    age_text,
    probe_worst_s,
    run_end_worst_s,
)
from ..check.verdict import FeatureResult, ReportVerdicts, Verdict
from ..host.errors import UnsupportedOnUserlandError
from ..host.host import is_dry_run
from ..host.identity import is_root
from ..result import CommandResult
from . import _check_rows as rows
from ._check_rows import ProbeCtx
from .check_live import (
    LIVE_EXPIRE_S,
    LIVE_FEATURES,
    combine_directions,
    live_seconds,
    live_worst_case_s,
    run_live,
)
from .commands import single_command, site_commands, whole_clear_script
from .hostio import ON_CHANGE, LinkCommandFailedError, LinkHostUnreachableError, tc_not_found
from .judge import (
    judge_corrupt,
    judge_duplicate,
    judge_expire,
    judge_jitter,
    judge_readback,
    judge_reorder,
)
from .manage import (
    find_link,
    impairer_for,
    launch_clear_timer,
    launch_timer,
    place_endpoints,
    planned_placements,
    resolve_directions,
    route_placeholders,
    unchecked_route,
)
from .model import Link, Way
from .netem import NetEmImpairer
from .params import FIRST_SELECTOR_BAND, ImpairmentParams, LinkImpairer, ScopedState, Selector
from .placement import (
    ADDR_SHOW_COMMAND,
    FlowDirection,
    Placement,
    far_end,
    flag_refusal,
    impairment_refusal,
    inpath_placements,
    is_netem_capable,
    lab_host,
    not_netem_capable,
    parse_ip_addr,
    placed_end,
)
from .probes import PingStats, pick_backend
from .protect import ProtectedTraffic, protected_traffic
from .receive import (
    HookKind,
    ReceiveUnsupportedError,
    ensure_receive_works,
    read_links,
    read_receive_side,
)
from .resolve import lab_endpoint_plan
from .sandbox import (
    SUBNET,
    SWEPT_DEVICE_COMMANDS,
    Sandbox,
    fresh_sandbox,
    new_sandbox,
    open_sandbox,
    route_command,
    setup_commands,
    sweep_stale,
    teardown_commands,
)
from .site import Site, SiteOwner
from .sitecore import (
    SiteChange,
    clear_site,
    ensure_ingress_capable,
    filters_under,
    impair_site,
    undo_changes,
)

if TYPE_CHECKING:
    from ..lab_view import LabView

FEATURES = [
    "read-back", "delay", "jitter", "loss", "duplicate", "reorder",
    "corrupt", "rate", "port range", "side", "expire", "receive",
]  # fmt: skip
"""Every feature ``otto link check`` knows, in report order."""

NA_LEGEND = "n/a: sandbox result applies; a real link doesn't change this feature"

_LABELLED = ["iproute2", "kernel", "isa", "userland"]
"""The fingerprint components labelled against the proven range, in display order."""

REFUSAL_HINT = (
    "declare this link in lab.json with an interface on each endpoint — "
    "see https://otto-sh.readthedocs.io/en/stable/configuration/lab/links.html#lab-links"
)

_ADDR_SHOW_COMMAND = ADDR_SHOW_COMMAND
_DELAY_MS = 100.0
_EXPIRE_S = 3
_EXPIRE_WAIT_S = 6
_JITTER_PING = rows.PingPlan(20, 0.05)
_DUPLICATE_PING = rows.PingPlan(50, 0.01)
_REORDER_PING = rows.PingPlan(100, 0.01)
_CORRUPT_PING = rows.PingPlan(100, 0.01)
_SCOPED_NOT_APPLIED = "port-scoped tree not applied: tc rejected it (see port range)"
_UNCHECKED_PROTECTION = (
    "which traffic each interface keeps unimpaired: otto's session and the paths of hosts "
    "behind this one are read from the host"
)


@dataclass(frozen=True)
class LinkCheckHost:
    """One placement host's results."""

    host_id: str
    placements: list[Placement]
    fingerprint: HostFingerprint | None
    range_labels: dict[str, str]
    """Component (``iproute2``, ``kernel``, ``isa``, ``userland``) -> its
    :class:`~otto.check.RangeLabel` value."""
    sandbox: list[FeatureResult]
    """One result per requested feature, in :data:`FEATURES` order."""
    live: list[FeatureResult]
    """``--live`` results for :data:`~otto.link.check_live.LIVE_FEATURES` that were requested."""
    swept: list[str]
    """What the sweep of ``otto-check-*`` namespaces did before this host's
    sandbox, one display line each.

    It names what it removed, and what it left because it was too young to be
    a dead run's."""
    addresses: dict[str, str] = field(default_factory=dict)
    """Placement netdev -> the address that netdev carries on this link; a
    netdev whose address otto does not know is absent, never guessed."""
    management: str | None = None
    """Where otto's session arrives on this host and how otto learned it,
    such as ``10.10.200.12:22 (from the session)``, or ``None`` when otto
    cannot tell."""
    protected: dict[str, list[str]] = field(default_factory=dict)
    """Placement netdev -> the traffic an impairment there keeps unimpaired,
    one line each, empty when otto depends on nothing there. The traffic a
    netdev receives has its own entry, ``"<netdev> (in)"``. A netdev that
    cannot be impaired has one line, ``refused:`` and the reason."""


@final
@dataclass(frozen=True)
class LinkCheckReport(ReportVerdicts):
    """Everything one ``otto link check`` found — what the CLI renders and ``--report`` writes."""

    link_id: str
    link_name: str | None
    live_requested: bool
    features: list[str]
    hosts: list[LinkCheckHost]
    refusal: str | None = None
    refusal_hint: str | None = None
    dry_run_plan: list[str] = field(default_factory=list)
    live_swept: list[str] = field(default_factory=list)
    """What ``--live``'s sweep of ``otto-check-*`` processes on the link's
    endpoint hosts did before it started, one display line each, then one line
    per leftover listener its probes reached instead of this run's own."""

    @override
    def results(self) -> list[FeatureResult]:
        """Every sandbox and live result, host by host."""
        return [r for host in self.hosts for r in (*host.sandbox, *host.live)]


# --------------------------------------------------------------------------
# The sandbox pass: one runner per feature
# --------------------------------------------------------------------------


@dataclass
class _SandboxCtx(ProbeCtx):
    """The probe context plus the sandbox whose veth every row impairs."""

    sb: Sandbox = field(kw_only=True)
    imp: NetEmImpairer = field(kw_only=True)
    configured: Callable[[], LinkImpairer] = field(kw_only=True)
    """Returns the host's own impairer, which only the ``receive`` row uses."""
    dev: str = field(kw_only=True)


async def _apply_whole(ctx: _SandboxCtx, params: ImpairmentParams) -> None:
    await rows.apply(ctx, single_command(ctx.imp, ctx.dev, ScopedState.whole_link(params=params)))


async def _apply_scoped(ctx: _SandboxCtx, params: ImpairmentParams, selector: Selector) -> None:
    await rows.apply(ctx, *_scoped_install(ctx.imp, ctx.dev, params, selector))


def _scoped_install(
    imp: NetEmImpairer, dev: str, params: ImpairmentParams, selector: Selector
) -> list[str]:
    """Return the commands that install *selector* alone on a clean *dev*: root, band, filters."""
    target = ScopedState.from_selectors(selectors={selector: (FIRST_SELECTOR_BAND, params)})
    return list(site_commands(imp, dev, current=ScopedState.clean(), target=target))


def _clear(ctx: _SandboxCtx) -> str:
    """Return the one command that clears the veth."""
    return single_command(ctx.imp, ctx.dev, ScopedState.clean())


async def _read(ctx: _SandboxCtx) -> ScopedState:
    """Read the veth's tree back; a read the host fails is the row's ``fail``, not an abort."""
    qdisc_command, filter_command = ctx.imp.scoped_read_commands(netdev=ctx.dev)
    [qdisc_output] = await rows.read(ctx, [qdisc_command])
    filter_command = filters_under(qdisc_output, filter_command, ctx.dev)
    [filter_output] = await rows.read(ctx, [filter_command])
    return ctx.imp.parse_scoped(qdisc_output=qdisc_output, filter_output=filter_output)


async def _impaired_ping(
    ctx: _SandboxCtx, params: ImpairmentParams, plan: rows.PingPlan
) -> PingStats | None:
    await _apply_whole(ctx, params)
    return await rows.ping(ctx, plan)


async def _run_read_back(ctx: _SandboxCtx) -> FeatureResult:
    params = ImpairmentParams(delay_ms=_DELAY_MS)
    await _apply_whole(ctx, params)
    whole = judge_readback(ScopedState.whole_link(params=params), await _read(ctx))
    await rows.root(ctx, _clear(ctx))
    refused = await rows.rejection(_apply_scoped(ctx, params, rows.RANGE_SELECTOR))
    if refused is not None:
        # A tc that cannot build the port-scoped tree has nothing to read
        # back: `port range` and `side` report it as their own `unsupported`.
        found = [whole.detail] if whole.detail else []
        if whole.verdict.fails:
            found.append("the whole-link tree did not read back as written")
        return dataclasses.replace(
            whole,
            detail="; ".join([*found, _SCOPED_NOT_APPLIED]),
            commands=list(ctx.ran),
            output="\n".join(ctx.said) or refused.output,
        )
    expected = ScopedState.from_selectors(
        selectors={rows.RANGE_SELECTOR: (FIRST_SELECTOR_BAND, params)}
    )
    scoped = judge_readback(expected, await _read(ctx))
    failed = [
        (name, r) for name, r in [("whole-link", whole), ("port-scoped", scoped)] if r.verdict.fails
    ]
    if not failed:
        return whole
    names = " and ".join(name for name, _ in failed)
    first = failed[0][1]
    shape = f"the {names} tree did not read back as written"
    return dataclasses.replace(first, detail=f"{first.detail}; {shape}" if first.detail else shape)


async def _run_delay(ctx: _SandboxCtx) -> FeatureResult:
    await _apply_whole(ctx, ImpairmentParams(delay_ms=_DELAY_MS))
    return await rows.delay_verdict(ctx, _DELAY_MS)


async def _run_jitter(ctx: _SandboxCtx) -> FeatureResult:
    params = ImpairmentParams(delay_ms=_DELAY_MS, jitter_ms=20.0)
    return judge_jitter(ctx.control, await _impaired_ping(ctx, params, _JITTER_PING), 20.0)


async def _run_loss(ctx: _SandboxCtx) -> FeatureResult:
    await _apply_whole(ctx, ImpairmentParams(loss_pct=rows.LOSS_PCT))
    return await rows.loss_verdict(ctx)


async def _run_duplicate(ctx: _SandboxCtx) -> FeatureResult:
    params = ImpairmentParams(duplicate_pct=50.0)
    return judge_duplicate(await _impaired_ping(ctx, params, _DUPLICATE_PING), 50.0)


async def _run_reorder(ctx: _SandboxCtx) -> FeatureResult:
    params = ImpairmentParams(delay_ms=50.0, reorder_pct=50.0)
    return judge_reorder(await _impaired_ping(ctx, params, _REORDER_PING))


async def _run_corrupt(ctx: _SandboxCtx) -> FeatureResult:
    params = ImpairmentParams(corrupt_pct=50.0)
    return judge_corrupt(await _impaired_ping(ctx, params, _CORRUPT_PING), 50.0)


async def _run_rate(ctx: _SandboxCtx) -> FeatureResult:
    rows.need_backend(ctx)
    await _apply_whole(ctx, ImpairmentParams(rate=rows.RATE))
    return await rows.rate_verdict(ctx)


async def _run_port_range(ctx: _SandboxCtx) -> FeatureResult:
    return await rows.port_range_verdict(ctx, functools.partial(_apply_scoped, ctx), _DELAY_MS)


async def _run_side(ctx: _SandboxCtx) -> FeatureResult:
    return await rows.side_verdict(ctx, functools.partial(_apply_scoped, ctx), _DELAY_MS)


async def _run_expire(ctx: _SandboxCtx) -> FeatureResult:
    if not ctx.fp.tools.get("bash"):
        # The timer is the same `bash -c 'sleep … && tc …'` `impair --expire` launches.
        return rows.missing_tool("expire", f"needs bash on {ctx.host.id}")
    await _apply_whole(ctx, ImpairmentParams(delay_ms=_DELAY_MS))
    clear = whole_clear_script(ctx.imp, ctx.dev)
    try:
        launch = await launch_clear_timer(ctx.host, ctx.sb.name, ctx.dev, clear, _EXPIRE_S)
    except UnsupportedOnUserlandError as e:
        return FeatureResult("expire", Verdict.SKIPPED, hint=str(e))
    ctx.ran.append(launch.command)
    if launch.result.output:
        ctx.said.append(launch.result.output)
    await rows.sleep(_EXPIRE_WAIT_S)
    return judge_expire(await _read(ctx), waited_s=_EXPIRE_WAIT_S, expire_s=_EXPIRE_S)


async def _run_receive(ctx: _SandboxCtx) -> FeatureResult:
    """Impair what the veth receives, by the calls ``impair`` and ``repair`` make, and judge it.

    It uses the host's own impairer, since that decides whether the receiving
    side can be impaired there. Only a host that lacks the feature skips the row.
    Whatever the probe says, the clear is made after it, and it has to leave
    nothing behind.
    """
    host, site = ctx.host, Site(ctx.host.id, ctx.dev, Way.IN)
    owner = SiteOwner(ctx.sb.name, ctx.sb.name, "receive")

    def note(command: str, result: CommandResult) -> None:
        ctx.ran.append(command)
        if result.output:
            ctx.said.append(result.output)

    async def clear() -> None:
        await clear_site(SiteChange(host, impairer, site, owner))
        side = await read_receive_side(host, ctx.dev)
        if side.info is not None or side.hook is not HookKind.NONE:
            raise LinkCommandFailedError(f"the clear of {ctx.dev} left something there: {side}")

    from ..lifecycle import undone_after

    noting = ON_CHANGE.set(note)
    try:
        impairer = ctx.configured()
        try:
            ensure_ingress_capable(host, impairer, site, owner)
            links = await read_links(host, strict=True)
            await ensure_receive_works(host, ctx.dev, links, impairer, owner)
        except ReceiveUnsupportedError as e:
            return FeatureResult("receive", Verdict.SKIPPED, hint=str(e))
        change = SiteChange(host, impairer, site, owner)
        params = ImpairmentParams(delay_ms=_DELAY_MS)
        try:
            await impair_site(change, params, expire=None, launch=launch_timer, checked=True)
        except BaseException as exc:
            await undo_changes([change], exc)
            raise
        async with undone_after(clear, what=f"the clear of {ctx.dev} on {host.id}"):
            return await rows.delay_verdict(ctx, _DELAY_MS, feature="receive")
    except LinkHostUnreachableError as e:
        raise CheckHostUnreachableError(str(e)) from e
    except (LinkCommandFailedError, ValueError) as e:
        return FeatureResult("receive", Verdict.FAIL, detail=str(e))
    finally:
        ON_CHANGE.reset(noting)


_RUNNERS: dict[str, Callable[[_SandboxCtx], Awaitable[FeatureResult]]] = {
    "read-back": _run_read_back,
    "delay": _run_delay,
    "jitter": _run_jitter,
    "loss": _run_loss,
    "duplicate": _run_duplicate,
    "reorder": _run_reorder,
    "corrupt": _run_corrupt,
    "rate": _run_rate,
    "port range": _run_port_range,
    "side": _run_side,
    "expire": _run_expire,
    "receive": _run_receive,
}


async def _run_row(ctx: _SandboxCtx, feature: str) -> FeatureResult:
    """Run one feature's runner, attach its evidence, then clear the veth."""
    ctx.ran, ctx.said = [], []
    result = await rows.guarded(ctx, feature, functools.partial(_RUNNERS[feature], ctx))
    await check_root_run(ctx.host, _clear(ctx))
    return rows.with_evidence(ctx, result)


async def _sandbox_rows(
    host: Any,
    sb: Sandbox,
    fp: HostFingerprint,
    features: list[str],
    configured: Callable[[], LinkImpairer],
) -> list[FeatureResult]:
    """Every requested row, run inside the (already built) sandbox *sb*."""
    ctx = _SandboxCtx(
        host,
        fp,
        sb.ns_ip,
        backend=pick_backend(fp.tools),
        sb=sb,
        imp=NetEmImpairer(),
        configured=configured,
        dev=sb.veth,
    )
    voided = await rows.control(ctx)
    blocked: FeatureResult | None = None
    if voided is None and any(f in rows.PROBE_ROWS for f in features):
        blocked = await rows.start_listeners(ctx, host, fp, tag=sb.name, netns=sb.name)
    results = []
    for feature in features:
        pre = rows.preempted(feature, voided, blocked)
        results.append(pre if pre is not None else await _run_row(ctx, feature))
    return results


# --------------------------------------------------------------------------
# Per host, and the whole check
# --------------------------------------------------------------------------


def _all_rows(features: list[str], **kw: Any) -> list[FeatureResult]:
    return [FeatureResult(feature, Verdict.SKIPPED, **kw) for feature in features]


def _unready(fp: HostFingerprint, elevation: Elevation) -> str | None:
    """Why *fp*'s host cannot run a sandbox at all, or ``None``."""
    if not elevation.ok and elevation.hint is not None:
        return f"otto could not become root on {fp.host_id}: {elevation.hint}"
    if not elevation.ok:
        said = (elevation.output or "no output").strip().splitlines()[-1]
        return (
            f"otto could not become root on {fp.host_id}: it ran `{elevation.command}` "
            f"through the host's sudo or su with the lab's credentials, which said: {said}"
        )
    if not fp.netns:
        return f"needs ip netns support on {fp.host_id}"
    if not fp.tools.get("tc"):
        return tc_not_found(fp.host_id)
    return None


_CLASH_HINT = "run the check again: a new sandbox draws new addresses"


_REFUSED = "refused: "
_NOT_READ = "not read: "


@dataclass(frozen=True)
class _Protection:
    """What a host's placement netdevs keep unimpaired, as the report states it."""

    management: str | None
    protected: dict[str, list[str]]


def _netdev(placement: Placement) -> str:
    """Name a placement's netdev, and that it is the traffic it receives when it is."""
    return f"{placement.netdev}{placement.way.mark}"


async def _protection(lab: Any, host: Any, placements: list[Placement]) -> _Protection:
    """Ask :func:`~otto.link.protect.protected_traffic` about each placement netdev of *host*."""
    management = None
    protected: dict[str, list[str]] = {}
    asked: dict[str, ProtectedTraffic | LinkCommandFailedError] = {}
    for placement in placements:
        if placement.netdev not in asked:
            try:
                asked[placement.netdev] = await protected_traffic(lab, host, placement.netdev)
            except LinkCommandFailedError as exc:
                asked[placement.netdev] = exc
        found = asked[placement.netdev]
        if isinstance(found, LinkCommandFailedError):
            protected[_netdev(placement)] = [f"{_NOT_READ}{found}"]
            continue
        if found.management is not None:
            management = found.management.describe()
        protected[_netdev(placement)] = (
            [f"{_REFUSED}{found.refusal}"]
            if found.refusal is not None
            else found.for_way(placement.way).exempt()
        )
    return _Protection(management, protected)


def _protection_lines(host: LinkCheckHost) -> list[str]:
    """Return the lines under a host's heading saying what each placement netdev keeps."""
    if not host.protected:
        return []
    lines = [
        f"otto's session arrives at {host.management}"
        if host.management is not None
        else "otto cannot tell where its session arrives on this host"
    ]
    for netdev, said in host.protected.items():
        if said and said[0].startswith(_REFUSED):
            lines.append(f"{netdev} cannot be impaired: {said[0].removeprefix(_REFUSED)}")
        elif said and said[0].startswith(_NOT_READ):
            lines.append(
                f"{netdev}: otto could not read which traffic it keeps unimpaired: "
                f"{said[0].removeprefix(_NOT_READ)}"
            )
        elif said:
            lines.append(f"{netdev} keeps unimpaired: {', '.join(said)}")
        else:
            lines.append(
                f"{netdev} keeps unimpaired: nothing, no connection otto depends on uses it"
            )
    return lines


async def _check_host(
    lab: Any,
    host: Any,
    placements: list[Placement],
    addresses: dict[str, str],
    features: list[str],
) -> LinkCheckHost:
    fp = await probe_fingerprint(host, tools=LINK_TOOLS, versions=LINK_VERSIONS)
    elevation = await probe_elevation(host)
    fp = dataclasses.replace(fp, privileged=elevation.ok)
    labels = range_labels(fp, _LABELLED)
    swept: list[str] = []
    hint = _unready(fp, elevation)
    if hint is not None:
        evidence = (
            {} if elevation.ok else {"commands": [elevation.command], "output": elevation.output}
        )
        sandbox = _all_rows(features, hint=hint, **evidence)
    else:
        # Made once, and only when a leftover device or a row needs it.
        configured = functools.cache(functools.partial(impairer_for, host))
        outcome = await sweep_stale(host, configured)
        swept = outcome.said
        sb = fresh_sandbox(outcome.listed)
        async with open_sandbox(host, sb) as problem:
            if problem is not None and problem.clash is not None:
                sandbox = [
                    FeatureResult(
                        feature,
                        Verdict.FAIL,
                        detail=problem.clash,
                        hint=_CLASH_HINT,
                        commands=[route_command(sb)],
                        output=problem.result.output,
                    )
                    for feature in features
                ]
            elif problem is not None:
                sandbox = _all_rows(
                    features,
                    output=problem.result.output,
                    hint=f"could not build the sandbox netns on {host.id}",
                )
            else:
                sandbox = await _sandbox_rows(host, sb, fp, features, configured)
    protection = await _protection(lab, host, placements)
    return LinkCheckHost(
        host.id,
        placements,
        fp,
        labels,
        sandbox,
        [],
        swept,
        addresses,
        management=protection.management,
        protected=protection.protected,
    )


def _unresolved_host(
    link: Link, features: list[str], failed: CommandResult, *, live: bool
) -> LinkCheckHost:
    """Build the host whose address table could not be read: every row skipped, with the read."""
    middlebox = link.impair or ""
    evidence: dict[str, Any] = {
        "hint": f"could not resolve {middlebox}'s interfaces from its address table",
        "commands": [_ADDR_SHOW_COMMAND],
        "output": failed.output or failed.msg or None,
    }
    live_rows = _all_rows([f for f in features if f in LIVE_FEATURES], **evidence) if live else []
    return LinkCheckHost(middlebox, [], None, {}, _all_rows(features, **evidence), live_rows, [])


def requested_features(features: list[str] | None) -> list[str]:
    """Expand *features* to :data:`FEATURES` order, with ``read-back`` always included.

    Public so a caller (the CLI) can validate ``--feature`` on its own, before
    doing anything that would count as this check's *result* — every other
    :func:`check_link` failure (an unknown link, a down host, ...) is that
    result, not a usage error, and only this one is a usage error to catch
    early and separately.

    Raises:
        ValueError: *features* names something outside :data:`FEATURES`.
    """
    if features is None:
        return list(FEATURES)
    unknown = [f for f in features if f not in FEATURES]
    if unknown:
        raise ValueError(
            f"unknown feature(s) {', '.join(repr(f) for f in unknown)}; "
            f"valid: {', '.join(FEATURES)}"
        )
    return [f for f in FEATURES if f == "read-back" or f in features]


@dataclass(frozen=True)
class _Resolved:
    """A link's placements, and the address each placement's netdev carries (when known)."""

    placements: list[Placement]
    addresses: dict[Placement, str]
    unresolved: CommandResult | None = None
    """The middlebox's address-table read, when it failed: no placement is known."""
    refusal: str | None = None
    """Why an end with no interface cannot be placed, since its route named no netdev."""


async def _placements(lab: Any, link: Link, directions: frozenset[FlowDirection]) -> _Resolved:
    plan = lab_endpoint_plan(lab, link, directions)
    if plan is not None:
        # The shared placement core: an end with no interface is placed on
        # the netdev its route names, and refused when the route names none.
        try:
            placements = (await place_endpoints(lab, link, plan, tolerant=False)).placements
        except ValueError as refused:
            return _Resolved([], {}, refusal=str(refused))
        # The ip of the endpoint a direction is placed on is on that netdev. A
        # routed one's netdev may not carry that ip, so it gets none.
        ends = {p: placed_end(link, p.direction, p.way) for p in placements if not p.resolved}
        return _Resolved(placements, {p: end.ip for p, end in ends.items() if end.ip})
    middlebox_id = link.impair or ""
    middlebox = lab_host(lab, middlebox_id)
    addr = await rows.check_listing(middlebox, _ADDR_SHOW_COMMAND)
    if not addr.is_ok:
        return _Resolved([], {}, unresolved=addr)
    table = parse_ip_addr(addr.output)
    placements = inpath_placements(link, middlebox_id, table, directions)
    addresses = {}
    for p in placements:
        target = ip_address(far_end(link, p.direction).ip)
        facing = [a for a in table.get(p.netdev, []) if target in a.network]
        if facing:
            addresses[p] = str(facing[0].ip)
    return _Resolved(placements, addresses)


def _dry_run_plan(
    lab: Any, link: Link, directions: frozenset[FlowDirection], features: list[str], *, live: bool
) -> list[str]:
    """Build the lines saying what a real run would do, from lab data alone."""
    plan = planned_placements(lab, link, directions)
    if plan is None:
        middlebox = link.impair or ""
        lab_host(lab, middlebox)
        lines = [
            f"placement on middlebox {middlebox}: resolved from its live address table at run time"
        ]
        wheres = dict.fromkeys(directions, f"{middlebox}/<resolved at run time>")
        host_ids = [middlebox]
    else:
        placements = route_placeholders(link, plan)
        wheres = {p.direction: f"{p.host_id}/{_netdev(p)}" for p in placements}
        lines = [f"placement {d.value} on {where}" for d, where in wheres.items()]
        lines += [f"not checked: {unchecked_route(link, d, plan.ways[d])}" for d in plan.unnamed]
        host_ids = list(dict.fromkeys(p.host_id for p in placements))
    probing = any(f in rows.PROBE_ROWS for f in features)
    ports = ", ".join(str(p) for p in rows.LISTEN_PORTS)
    for host_id in host_ids:
        lab_host(lab, host_id)
        lines += [
            f"would fingerprint {host_id} (one read-only command) and check it can become root",
            (
                "would sweep leftover otto-check-* namespaces older than "
                f"{age_text(SWEEP_MIN_AGE_S)} on {host_id}; a younger one may be a running "
                "check's, and would be left"
            ),
            (
                f"would build netns otto-check-<id> on {host_id} (the /30 of {SUBNET} "
                f"<id> picks: its first address on ock<id> ↔ its second inside) "
                f"and test: {', '.join(features)}"
            ),
        ]
        if probing:
            lines.append(f"would run echo listeners inside it on tcp {ports}")
    if live:
        ends = " and ".join(dict.fromkeys([link.a.host, link.b.host]))
        lines.append(
            f"would sweep leftover otto-check processes older than {age_text(SWEEP_MIN_AGE_S)} "
            f"on {ends}; a younger one may be a running check's, and would be left"
        )
        steps = [f for f in LIVE_FEATURES if f in features]
        seconds = live_seconds(steps)
        for direction in FlowDirection:
            if direction in wheres:
                lines.append(
                    f"would impair {link.id} {direction.value} on {wheres[direction]} for about "
                    f"{seconds}s ({', '.join(steps)}), each step with expire {LIVE_EXPIRE_S}s"
                )
                far = far_end(link, direction)
                if any(f in rows.PROBE_ROWS for f in steps):
                    lines.append(
                        f"would run echo listeners on {far.host} {far.ip or '<no ip>'} "
                        f"tcp {ports} for {direction.value}"
                    )
    lines.append(f"not checked: {_UNCHECKED_PROTECTION}")
    lines.append("no device was contacted — nothing was measured")
    return lines


def _live_refusal(lab: Any, link: Link) -> str | None:
    """Why a live check may not run on *link*: a host it commands is unknown or unflagged.

    A live check impairs the placements, and also scans, fingerprints and runs
    listeners on both endpoint hosts, whatever the placement mode. Each host,
    the ends as declared and then an in-path link's middlebox, is judged on
    its own, so one end the lab cannot resolve never lets the other through:
    a resolved host without ``netem_capable`` is refused with the one
    sentence. An end the lab does not hold is sent nothing either way; the
    live pass skips its direction with the lab's own "not in the loaded lab"
    reason, as it always has.
    """
    ids = dict.fromkeys([link.a.host, link.b.host, *([link.impair] if link.impair else [])])
    for host_id in ids:
        try:
            host = lab_host(lab, host_id)
        except ValueError:  # judged per host; the live pass names it
            continue
        if not is_netem_capable(host):
            return not_netem_capable(host, lab=lab)
    return None


async def check_link(
    *,
    lab: "LabView",
    ident: str,
    live: bool = False,
    features: list[str] | None = None,
    from_host: str | None = None,
) -> LinkCheckReport:
    """Check how completely netem works on the hosts that would impair link *ident*.

    *features* narrows the check (``read-back`` always runs; every other
    verdict depends on it); *from_host* narrows it to the one direction that
    host originates. A link placement refuses is reported as the result, and a
    dry run returns the plan without contacting any host. *live* adds a short
    real impair/measure/repair cycle on the link itself after the sandbox
    pass (:func:`~otto.link.check_live.run_live`).

    A command that fails on a host that answered is a row's verdict, never an
    exception: a probe that stalls fails its row, a tree that cannot be read
    back fails its row, and a middlebox whose address table cannot be read
    skips its rows.

    Raises:
        ValueError: an unknown feature, link, ``--from`` host or lab host.
        ~otto.check.CheckHostUnreachableError: a host the check needed did not
            answer. A down host is never reported as a skip.
        ~otto.link.hostio.LinkHostUnreachableError: under *live*, a placement
            host did not answer ``impair`` or ``repair``.
    """
    wanted = requested_features(features)
    link = find_link(lab=lab, ident=ident)
    directions = resolve_directions(link, from_host)

    def report(hosts: list[LinkCheckHost], **kw: Any) -> LinkCheckReport:
        return LinkCheckReport(link.id, link.name, live, wanted, hosts, **kw)

    refusal = impairment_refusal(lab=lab, link=link, directions=directions)
    if refusal is not None:
        # The flag sentence names its own fix, so the link-declaration hint
        # goes only under the other refusals; told apart by kind, not by text.
        flagged = flag_refusal(lab, link, directions) is not None
        return report([], refusal=refusal, refusal_hint=None if flagged else REFUSAL_HINT)
    refusal = _live_refusal(lab, link) if live else None
    if refusal is not None:
        return report([], refusal=refusal)
    if is_dry_run():
        return report([], dry_run_plan=_dry_run_plan(lab, link, directions, wanted, live=live))
    resolved = await _placements(lab, link, directions)
    if resolved.refusal is not None:
        return report([], refusal=resolved.refusal, refusal_hint=REFUSAL_HINT)
    if resolved.unresolved is not None:
        return report([_unresolved_host(link, wanted, resolved.unresolved, live=live)])
    by_host: dict[str, list[Placement]] = {}
    for placement in resolved.placements:
        by_host.setdefault(placement.host_id, []).append(placement)
    # Each host's pass runs in a sandbox namespace of its own on that host, so
    # the hosts are checked at once, one command at a time on each.
    hosts = await on_every_host(
        _check_host(
            lab,
            lab_host(lab, host_id),
            group,
            {p.netdev: resolved.addresses[p] for p in group if p in resolved.addresses},
            wanted,
        )
        for host_id, group in by_host.items()
    )
    if not live:
        return report(hosts)
    outcome = await run_live(
        lab,
        link,
        directions,
        [f for f in wanted if f in LIVE_FEATURES],
        sandbox={p.direction: h.sandbox for h in hosts for p in h.placements},
        fingerprints={h.host_id: h.fingerprint for h in hosts if h.fingerprint is not None},
    )
    hosts = [
        dataclasses.replace(
            h,
            live=combine_directions(
                {p.direction: outcome.by_direction[p.direction] for p in h.placements}
            ),
        )
        for h in hosts
    ]
    return report(hosts, live_swept=outcome.swept)


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def _privilege(fp: HostFingerprint) -> str:
    if is_root(fp.user or ""):
        return "root"
    return "elevated" if fp.privileged else "no privilege"


_NETEM_STATE = {False: "no sch_netem", None: "sch_netem ?"}
"""What the heading says about a ``sch_netem`` module the fingerprint did not find."""


def _heading(host: LinkCheckHost) -> str:
    fp = host.fingerprint

    def netdev(p: Placement) -> str:
        address = host.addresses.get(p.netdev)
        return f"{_netdev(p)} {address}" if address else _netdev(p)

    if not host.placements:
        where = "(interfaces unresolved)"
    elif len(host.placements) == 1:
        [p] = host.placements
        where = f"{netdev(p)}  ({p.direction.value})"
    else:
        where = ", ".join(f"{netdev(p)} ({p.direction.value})" for p in host.placements)
    if fp is None:
        return f"{host.host_id}  {where}"
    facts = [
        f"iproute2 {fp.versions.get('iproute2') or '?'}",
        f"kernel {fp.kernel or '?'}",
        fp.isa or "?",
        fp.userland,
        _privilege(fp),
    ]
    if fp.netem_module is not True:
        facts.append(_NETEM_STATE[fp.netem_module])
    return f"{host.host_id}  {where}   {' · '.join(facts)}"


def _subheadings(host: LinkCheckHost) -> list[str]:
    lines = []
    fp = host.fingerprint
    if fp is not None:
        lines.append(proven_range_line(fp, host.range_labels, _LABELLED))
    return lines + _protection_lines(host) + host.swept


def link_sections(report: LinkCheckReport) -> list[CheckSection]:
    """One :class:`~otto.check.CheckSection` per checked host, ready for ``render_sections``."""
    columns = ["sandbox", "live"] if report.live_requested else ["sandbox"]
    sections = []
    for index, host in enumerate(report.hosts):
        sandbox = {r.feature: r for r in host.sandbox}
        live = {r.feature: r for r in host.live}
        rows = [
            CheckRow(
                feature,
                [sandbox.get(feature), live.get(feature)]
                if report.live_requested
                else [sandbox.get(feature)],
            )
            for feature in report.features
        ]
        sections.append(
            CheckSection(
                heading=_heading(host),
                # The listener sweep is link-wide (both endpoints), so it is said once.
                subheadings=_subheadings(host) + (report.live_swept if index == 0 else []),
                columns=columns,
                rows=rows,
                summary_name=host.host_id,
                legend=[NA_LEGEND] if report.live_requested else [],
            )
        )
    return sections


# --------------------------------------------------------------------------
# The worst-case run length the leftover sweep's age bound must clear
# --------------------------------------------------------------------------


_RECEIVE_COMMANDS = 45
"""The commands the ``receive`` row sends beside its ping, each without a timer of its own.

Hand-counted for a veth the check has just made, so nothing is left on it, and
nothing keeps its traffic unimpaired. One that fails ends the row sooner, and
what is then put back is less than what was still to come."""


def _row_worst_s(feature: str) -> float:
    """One sandbox row with every probe timing out, plus the clear that follows it.

    Hand-counted: update it when adding a probe or host command to a
    ``_run_*`` row.
    """
    k = COMMAND_ALLOWANCE_S
    imp, sb = NetEmImpairer(), new_sandbox("000000")
    install = _scoped_install(
        imp, sb.veth, ImpairmentParams(delay_ms=_DELAY_MS), rows.RANGE_SELECTOR
    )
    scoped = len(install) * k  # the root, the band, then its filters
    read = len(imp.scoped_read_commands(netdev=sb.veth)) * k
    cost = {
        "read-back": k + read + k + scoped + read,
        "delay": k + rows.ping_worst_s(rows.DELAY_PING),
        "jitter": k + rows.ping_worst_s(_JITTER_PING),
        "loss": k + rows.ping_worst_s(rows.LOSS_PING),
        "duplicate": k + rows.ping_worst_s(_DUPLICATE_PING),
        "reorder": k + rows.ping_worst_s(_REORDER_PING),
        "corrupt": k + rows.ping_worst_s(_CORRUPT_PING),
        "rate": k + rows.transfer_worst_s(),
        "port range": 3 * rows.CONNECT_SAMPLES * rows.connect_worst_s() + scoped,
        "side": 2 * rows.CONNECT_SAMPLES * rows.connect_worst_s() + scoped,
        "expire": k + k + _EXPIRE_WAIT_S + read,
        "receive": _RECEIVE_COMMANDS * k + rows.ping_worst_s(rows.DELAY_PING),
    }
    return cost[feature] + k


def _sandbox_worst_s(features: list[str]) -> float:
    """One placement host's sandbox pass: fingerprint, elevation, sweep, the sandbox, its rows.

    The sandbox is its setup, the route check that follows it, and its teardown.
    Hand-counted: update it when adding a probe or host command to
    ``_check_host``.
    """
    k = COMMAND_ALLOWANCE_S
    sb = new_sandbox("000000")
    # The two listings, then one leftover's teardown and all that its ifb device takes.
    sweep = 2 * k + (len(teardown_commands(sb)) + SWEPT_DEVICE_COMMANDS) * k
    return (
        k
        + probe_worst_s(ELEVATION_TIMEOUT_S)
        + sweep
        + len(setup_commands(sb)) * k
        + k  # the route check
        + rows.ping_worst_s(rows.CONTROL_PING)
        + rows.listeners_worst_s()
        + sum(_row_worst_s(f) for f in features)
        + len(teardown_commands(sb)) * k
    )


def worst_case_run_s(features: list[str], *, hosts: int, live: bool) -> float:
    """Return the longest one ``otto link check`` can run, in seconds, every probe timing out.

    *hosts* placement hosts each get a sandbox pass (``_sandbox_worst_s``),
    one after the other; *live* adds ``--live`` in both directions
    (:func:`~otto.link.check_live.live_worst_case_s`). The run ends on a host
    that stopped answering, whose sandbox teardown then waits out each of its
    commands (:func:`~otto.check.sweep.run_end_worst_s`).
    :data:`~otto.check.sweep.SWEEP_MIN_AGE_S` must stay above this; a unit
    test holds it there. Hand-counted: update it, and the total in
    ``SWEEP_MIN_AGE_S``'s docstring, when adding a probe or host command to
    :func:`check_link` outside its sandbox passes and ``--live``.
    """
    total = hosts * _sandbox_worst_s(features)
    if live:
        total += live_worst_case_s([f for f in features if f in LIVE_FEATURES], len(FlowDirection))
    return total + run_end_worst_s(len(teardown_commands(new_sandbox("000000"))))
