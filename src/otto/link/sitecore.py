"""Read, impair, clear and restore one interface on one host.

Every function here works on one :class:`~otto.link.site.Site` at a time and
knows nothing of a link's placements, its rollback list or its report:
:mod:`otto.link.manage` walks the placements and hands each one here. The order
of the host's commands is the contract: capability check, the protection
refusals, timer cancel, read, the refusals, the rollback hook, merge and
validate, apply, read back, verify, timer launch.

On an interface otto depends on, the change is built behind a guard that keeps
otto's own traffic unimpaired. The guard goes in first and is read back before
any impairment is sent.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from typing_extensions import final

from ..host.daemon import kill_command
from .commands import (
    selector_clear_script,
    site_plan,
    timer_argv,
    whole_clear_script,
)
from .hostio import (
    VERIFY_FAILED,
    LinkCommandFailedError,
    LinkHostUnreachableError,
)
from .hostio import exec_read as _exec
from .hostio import root_run as _root_run
from .params import (
    FIRST_SELECTOR_BAND,
    MAX_SELECTORS,
    Guard,
    ImpairmentParams,
    LinkImpairer,
    ScopedState,
    Selector,
    collides,
    equivalent,
)
from .placement import parse_ip_link
from .sentinel import (
    IMPAIR_PS_COMMAND,
    ImpairTimer,
    parse_impair_ps,
    timer_sentinel,
)
from .site import Site, SiteOwner, SiteRecord

if TYPE_CHECKING:
    from .protect import ProtectedTraffic

Launch = Callable[[Any, str, list[str]], Awaitable[Any]]
"""Starts one sentinel-tagged daemon: called as ``launch(host, sentinel, argv)``."""


def wants_timer(merged: ImpairmentParams, expire: int | None) -> bool:
    """Whether a change that leaves *merged* applied starts an expire timer.

    A change that leaves nothing applied has nothing for a timer to clear.
    """
    return expire is not None and not merged.is_empty()


async def launch_whole_timer(
    host: Any, link_id: str, netdev: str, clear_script: str, expire: int, *, launch: Launch
) -> Any:
    """Launch the timer that runs *clear_script* on *netdev* after *expire* seconds.

    The sentinel names the link and the netdev, so a later repair finds and
    cancels it. This and :func:`launch_selector_timer` are the only places a
    timer's sentinel and command line meet.
    """
    sentinel = timer_sentinel(link_id, netdev, None)
    return await launch(host, sentinel, timer_argv(clear_script, expire))


async def launch_selector_timer(
    host: Any,
    impairer: LinkImpairer,
    link_id: str,
    netdev: str,
    *,
    band: int,
    selector: Selector,
    expire: int,
    launch: Launch,
) -> Any:
    """Launch the timer that clears one selector after *expire* seconds.

    The timer cannot know whether it will be the LAST selector when it fires,
    so the script ends with a conditional root cleanup: if no filters remain
    under the scoped root, the root is deleted, restoring a pristine netdev.
    """
    sentinel = timer_sentinel(link_id, netdev, selector)
    script = selector_clear_script(impairer, netdev, band=band, selector=selector)
    return await launch(host, sentinel, timer_argv(script, expire))


async def read_site(host: Any, impairer: LinkImpairer, site: Site) -> ScopedState:
    """Read *site*'s full impairment shape on *host* as a :class:`~otto.link.params.ScopedState`.

    Scoped-capable and guard-capable impairers read qdisc + filters and
    discriminate all four kinds, with the guard a tree holds; legacy impairers
    keep their single-command read and can only ever report ``clean`` or
    ``whole`` (their read contract predates selectors).
    """
    netdev = site.netdev
    if impairer.supports_selectors or impairer.supports_guard:
        qdisc_cmd, filter_cmd = impairer.scoped_read_commands(netdev=netdev)
        qdisc_out = (await _exec(host, qdisc_cmd)).output
        filter_out = (await _exec(host, filter_cmd)).output
        return impairer.parse_scoped(qdisc_output=qdisc_out, filter_output=filter_out)
    params = impairer.parse_read((await _exec(host, impairer.read_command(netdev))).output)
    return ScopedState.whole_link(params=params) if params is not None else ScopedState.clean()


def ensure_not_foreign(host: Any, netdev: str, state: ScopedState) -> None:
    """Refuse to mutate a root qdisc otto did not generate.

    A ``ValueError``, matching the package's convention for a STRUCTURAL
    refusal: nothing failed, otto is declining. That is what makes a sweep skip
    the link rather than collect it as a failure — a foreign qdisc was never
    otto's impairment, so "repair every link" has nothing to do here. The
    single-link paths still refuse loudly: the CLI catches ``ValueError`` and
    ``RuntimeError`` alike.
    """
    if state.kind == "foreign":
        raise ValueError(
            f"{host.id}/{netdev} has a foreign qdisc otto did not create — "
            "refusing to modify it (clear it manually with tc if it is expendable)"
        )


def ensure_selector_capable(host: Any, impairer: LinkImpairer) -> None:
    """Refuse ``--port`` routed to an impairer that cannot scope by selector."""
    if not impairer.supports_selectors:
        name = getattr(host, "impairer", None) or type(impairer).__name__
        raise ValueError(
            f"impairer {name!r} does not support port-scoped impairment (--port); "
            f"host {host.id!r} needs a selector-capable impairer"
        )


def ensure_guard_capable(host: Any, impairer: LinkImpairer, protection: "ProtectedTraffic") -> None:
    """Refuse an interface that needs a guard when the host's impairer cannot build one."""
    if protection.guard is None or impairer.supports_guard:
        return
    name = getattr(host, "impairer", None) or type(impairer).__name__
    leg = protection.legs[0].describe() if protection.legs else "traffic otto depends on"
    raise ValueError(
        f"refusing to impair {protection.netdev!r} on {host.id!r}: it carries {leg}, "
        f"and the host's impairer {name!r} cannot build a guard"
    )


def ensure_queue_length(host: Any, netdev: str, qlen: int) -> None:
    """Refuse a guarded tree on a device whose transmit queue length is 0."""
    if qlen == 0:
        raise ValueError(
            f"refusing to impair {netdev!r} on {host.id!r}: its transmit queue length is 0, "
            "and a guarded tree's bands are sized from it"
        )


def _port_spec(selector: Selector) -> str:
    """Return *selector*'s port as the CLI spells it: ``P`` or ``P:Q``."""
    return str(selector.port) if selector.end is None else f"{selector.port}:{selector.end}"


def _ensure_selector_spares_the_guard(
    host: Any, selector: Selector, protection: "ProtectedTraffic"
) -> None:
    """Refuse a selector whose range names a TCP port the guard keeps unimpaired."""
    guard = protection.guard
    if guard is None or "tcp" not in selector.protos:
        return
    for port in sorted(guard.source_ports | guard.destination_ports):
        if selector.port <= port <= selector.last:
            leg = next(
                (leg.describe() for leg in protection.legs if leg.port == port),
                "traffic otto depends on",
            )
            raise ValueError(
                f"refusing to impair port {_port_spec(selector)} on "
                f"{host.id!r}/{protection.netdev!r}: TCP port {port} carries {leg} "
                "and is kept unimpaired"
            )


async def _ensure_protection(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    selector: Selector | None,
    protection: "ProtectedTraffic | None",
) -> None:
    """Run every refusal *protection* brings, before anything on the host changes."""
    if protection is None:
        return
    if protection.refusal is not None:
        raise ValueError(protection.refusal)
    if protection.guard is None:
        return
    ensure_guard_capable(host, impairer, protection)
    if selector is not None:
        _ensure_selector_spares_the_guard(host, selector, protection)
    output = (await _exec(host, impairer.link_read_command(netdev=site.netdev))).output
    info = parse_ip_link(output).get(site.netdev)
    ensure_queue_length(host, site.netdev, 0 if info is None else info.qlen)


async def ensure_site_allowed(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    selector: Selector | None,
    protection: "ProtectedTraffic | None",
) -> None:
    """Run every refusal a change of *site* can meet before anything changes; change nothing.

    The selector capability, then the refusals *protection* brings. A caller
    changing several sites runs this for all of them first, so a refusal on
    one never comes after another was changed.
    """
    if selector is not None:
        ensure_selector_capable(host, impairer)
    await _ensure_protection(host, impairer, site, selector, protection)


def _target_guard(read: Guard | None, wanted: Guard | None) -> Guard | None:
    """Return the guard a change builds: what the live tree holds, grown by what is wanted.

    A guard is never narrowed on a live tree. A port that is no longer
    needed stays exempt until the tree is removed, which is safe.
    """
    if read is None:
        return wanted
    if wanted is None:
        return read
    return Guard(
        source_ports=read.source_ports | wanted.source_ports,
        destination_ports=read.destination_ports | wanted.destination_ports,
    )


def _live_guard(state: ScopedState) -> Guard | None:
    """Return the guard of a tree that carries an impairment, else ``None``."""
    return state.guard if state.kind in ("whole", "scoped") else None


async def cancel_site_timers(
    host: Any,
    site: Site,
    *,
    selector: Selector | None = None,
    everything: bool = False,
) -> int:
    """Kill live expire-timers for *site*'s netdev on *host*, scoped.

    A timer belongs to the interface it clears, not to the link that launched
    it: two links that place on one netdev act on one tree, so the link named
    in a timer's sentinel is a label and is not matched.

    ``everything=True`` reaps every whole-link AND per-selector timer (bare
    repair). Otherwise ``selector=None`` matches only whole-link timers
    (scoped state can't hold them, exclusivity guarantees it) and
    ``selector=S`` matches only S's own per-selector timer.

    Best-effort ONLY against an unreachable host: cancellation is a hygiene
    step, not the operation itself, and every caller's next read on the
    same host raises loudly anyway. A reachable host whose ``ps`` FAILED is
    not hygiene — it means the scan cannot see the timers that are about to
    fire against state this call is changing — so that propagates, as does
    any bare ``RuntimeError`` from the host stack beneath.

    Deliberately NOT widened the way a ``list`` read is: this is a MUTATING
    path, where raising IS the right answer. The outcome is unchanged either
    way — the caller's very next read hits the same dead session and raises —
    so the only difference is that the failure now names the step that
    actually failed rather than the one after it.
    """
    netdev = site.netdev
    return await _cancel_timers_matching(
        host,
        lambda t: t.netdev == netdev and (everything or t.selector == selector),
    )


async def cancel_all_timers(host: Any) -> int:
    """Kill every live otto expire-timer on *host*, whatever its link or netdev.

    The bed reap's sweep: a timer is otto's by its sentinel, including one on a
    link a test created and never declared. Same scan-and-kill as
    :func:`cancel_site_timers`, with the one predicate that matches every timer.
    """
    return await _cancel_timers_matching(host, lambda _timer: True)


async def _cancel_timers_matching(host: Any, keep: "Callable[[ImpairTimer], bool]") -> int:
    """Kill every timer the sentinel scan lists that *keep* accepts: the one scan-and-kill.

    Best-effort against an unreachable host (0, no error); a reachable host
    whose scan fails propagates. See :func:`cancel_site_timers` for why.
    """
    try:
        result = await _exec(host, IMPAIR_PS_COMMAND)
    except LinkHostUnreachableError:
        return 0
    pids = [t.pid for t in parse_impair_ps(result.output) if keep(t)]
    if not pids:
        return 0
    await _root_run(host, kill_command(pids))
    return len(pids)


def _assign_band(link_id: str, host: Any, netdev: str, state: ScopedState) -> int:
    """Lowest free selector band; a full tree is a loud cap error."""
    used = {band for band, _params in state.selectors.values()}
    for band in range(FIRST_SELECTOR_BAND, FIRST_SELECTOR_BAND + MAX_SELECTORS):
        if band not in used:
            return band
    raise ValueError(
        f"link {link_id} already has {MAX_SELECTORS} port-scoped impairments on "
        f"{host.id}/{netdev} (limit {MAX_SELECTORS}) — repair one first"
    )


def _repair_hint(owner: SiteOwner, selector: Selector) -> str:
    """Build the exact ``otto link repair`` line that clears *selector* — for refusal text."""
    flags = f"--port {_port_spec(selector)}"
    if selector.proto:
        flags += f" --proto {selector.proto}"
    if selector.side:
        flags += f" --side {selector.side}"
    return f"otto link repair {owner.name} {flags}"


def _ensure_no_collision(
    host: Any, owner: SiteOwner, site: Site, state: ScopedState, selector: Selector
) -> None:
    """Refuse *selector* when it overlaps an existing one without strict nesting.

    A ``ValueError`` — the structural refusal: nothing failed, otto is
    declining, and no state has been touched. Overlapping selectors must nest
    so "the narrowest wins" always names one of them; see
    :func:`~otto.link.params.collides`.
    """
    for existing in state.selectors:
        if not collides(selector, existing):
            continue
        same_scope = selector.protos == existing.protos and selector.sides == existing.sides
        reason = "same scope" if same_scope else "neither scope is narrower"
        lo, hi = max(selector.port, existing.port), min(selector.last, existing.last)
        span = str(lo) if lo == hi else f"{lo}:{hi}"
        # A selector that already names both proto and side has no narrower
        # scope, so offering to narrow it would be advice nobody can follow.
        narrow = (
            "narrow it (--proto/--side on the CLI, proto/side on the API) so it "
            f"nests inside {existing.describe()}, "
            if selector.proto is None or selector.side is None
            else ""
        )
        raise ValueError(
            f"{selector.describe()} collides with {existing.describe()} on "
            f"{owner.name} {owner.direction} "
            f"({host.id}/{site.netdev}): {reason}, overlapping ports {span}. "
            f"Clear it first ({_repair_hint(owner, existing)}), {narrow}"
            "or choose a non-overlapping range."
        )


def _without_selector(state: ScopedState, selector: Selector) -> ScopedState:
    """*state* with *selector* removed, its guard kept; a tree left with no selector is clean."""
    left = {sel: entry for sel, entry in state.selectors.items() if sel != selector}
    return replace(state, selectors=left) if left else ScopedState.clean()


def _selector_map(state: ScopedState) -> dict[Selector, ImpairmentParams]:
    """Return *state*'s selector -> params mapping, dropping the bands."""
    return {sel: params for sel, (_band, params) in state.selectors.items()}


def _verify_scoped(
    host: Any,
    site: Site,
    expected: dict[Selector, ImpairmentParams],
    observed: ScopedState,
) -> None:
    """Post-apply verify for a scoped mutation: same selectors, equivalent params."""
    observed_map = _selector_map(observed)
    ok = (
        (observed.kind == "scoped" or (observed.kind == "clean" and not expected))
        and set(observed_map) == set(expected)
        and all(equivalent(a=observed_map[sel], b=expected[sel]) for sel in expected)
    )
    if not ok:
        exp_text = ", ".join(f"{s.describe()} [{p.describe()}]" for s, p in expected.items()) or (
            "clean"
        )
        obs_text = (
            ", ".join(f"{s.describe()} [{p.describe()}]" for s, p in observed_map.items())
            or observed.kind
        )
        raise LinkCommandFailedError(
            f"{VERIFY_FAILED} on {host.id}/{site.netdev}: "
            f"expected [{exp_text}], observed [{obs_text}]"
        )


def _describe_state(params: ImpairmentParams | None) -> str:
    """Human summary of a site's state for error text (``None`` = clean)."""
    return params.describe() if params is not None else "clean"


def _raise_verify_mismatch(
    host: Any,
    site: Site,
    expected: ImpairmentParams | None,
    observed: ImpairmentParams | None,
) -> None:
    """Raise for a post-apply verify mismatch (TRY301: kept out of the try body)."""
    raise LinkCommandFailedError(
        f"{VERIFY_FAILED} on {host.id}/{site.netdev}: "
        f"expected [{_describe_state(expected)}], observed [{_describe_state(observed)}]"
    )


def _raise_scoped_exclusivity(link_id: str) -> None:
    """Raise for a bare impair hitting port-scoped state (TRY301: kept out of the try body)."""
    raise ValueError(
        f"link {link_id} has port-scoped impairments — repair them first or impair with --port"
    )


def _raise_whole_link_exclusivity(link_id: str) -> None:
    """Raise for a scoped impair hitting whole-link state (TRY301: kept out of the try body)."""
    raise ValueError(f"link {link_id} has a whole-link impairment — repair it first")


async def _apply(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    *,
    current: ScopedState,
    target: ScopedState,
    refresh: Selector | None = None,
) -> None:
    """Take *site* from *current* to *target*: the guard first, checked, then the impairment.

    Each guard phase command must succeed, and the guard read back must be
    the target's, before anything impaired is sent. When the guard phase
    fails after changing the host, the whole tree is deleted and the failure
    is raised: a tree with half a guard is not one otto can read or repair,
    and an unimpaired interface is the safe outcome. The one exception is a
    tree that already held a guard, which this phase only adds ports to: its
    entries are whole, so it is left as it is.
    """
    plan = site_plan(impairer, site.netdev, current=current, target=target, refresh=refresh)
    grows = _live_guard(current) is not None
    changed = False
    for command in plan.guard_phase:
        result = await _root_run(host, command)
        if not result.is_ok:
            if changed and not grows:
                await _root_run(host, impairer.clear_command(site.netdev))
            raise LinkCommandFailedError(
                f"guard failed on {host.id}/{site.netdev}: {command!r} did not succeed"
                f"{': ' + result.msg if result.msg else ''}"
            )
        changed = True
    if plan.guard_phase:
        read = (await read_site(host, impairer, site)).guard
        if read != target.guard:
            if not grows:
                await _root_run(host, impairer.clear_command(site.netdev))
            raise LinkCommandFailedError(
                f"guard failed on {host.id}/{site.netdev}: the guard read back is "
                f"{_describe_guard(read)}, not {_describe_guard(target.guard)}"
            )
    for command in plan.impair_phase:
        await _root_run(host, command)


def _describe_guard(guard: Guard | None) -> str:
    """Return a guard's exempt traffic as one line for error text."""
    return "no guard" if guard is None else "[" + ", ".join(guard.describe()) + "]"


def _verify_guard(host: Any, site: Site, target: ScopedState, observed: ScopedState) -> None:
    """Raise when an impaired *observed* tree does not hold *target*'s guard."""
    if observed.kind in ("whole", "scoped") and observed.guard != target.guard:
        raise LinkCommandFailedError(
            f"{VERIFY_FAILED} on {host.id}/{site.netdev}: expected guard "
            f"{_describe_guard(target.guard)}, observed {_describe_guard(observed.guard)}"
        )


def exempt_of(state: ScopedState) -> list[str]:
    """Return the traffic a read tree keeps unimpaired, as reports print it."""
    guard = _live_guard(state)
    return guard.describe() if guard is not None else []


async def _impair_whole(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    owner: SiteOwner,
    params: ImpairmentParams,
    state: ScopedState,
    *,
    guard: Guard | None,
    expire: int | None,
    launch: Launch,
) -> SiteRecord:
    """Merge *params* over the whole-link state, apply, verify and launch the timer.

    A merge to empty clears the interface, and no timer is launched for a clear.
    """
    base = state.whole if state.whole is not None else ImpairmentParams()
    merged = params.merged_over(base=base)
    merged.validate()
    target = (
        ScopedState.clean()
        if merged.is_empty()
        else ScopedState.whole_link(params=merged, guard=guard)
    )
    await _apply(host, impairer, site, current=state, target=target)
    observed_state = await read_site(host, impairer, site)
    _verify_guard(host, site, target, observed_state)
    observed = observed_state.whole
    expected = None if merged.is_empty() else merged
    # tc canonicalizes on display, so `observed` may spell the same
    # impairment differently than `expected`; compare by MEANING.
    observed_params = observed if observed is not None else ImpairmentParams()
    expected_params = expected if expected is not None else ImpairmentParams()
    if not equivalent(a=observed_params, b=expected_params):
        _raise_verify_mismatch(host, site, expected, observed)
    if expire is not None and wants_timer(merged, expire):
        await launch_whole_timer(
            host,
            owner.link_id,
            site.netdev,
            whole_clear_script(impairer, site.netdev),
            expire,
            launch=launch,
        )
    return SiteRecord(
        site.host_id, site.netdev, site.way, merged, exempt=tuple(exempt_of(observed_state))
    )


async def _impair_selector(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    owner: SiteOwner,
    params: ImpairmentParams,
    selector: Selector,
    state: ScopedState,
    *,
    guard: Guard | None,
    expire: int | None,
    launch: Launch,
) -> SiteRecord:
    """Merge *params* over *selector*'s own state, apply, verify and launch its timer.

    The target state is computed once and hands both the commands and the map
    the verify expects, so the two cannot disagree. A merge to empty clears the
    selector (nothing is sent when it was absent); a fresh timer is launched only
    after the verify succeeds, and never for a clear.
    """
    netdev = site.netdev
    prior = state.selectors.get(selector)
    base = prior[1] if prior is not None else ImpairmentParams()
    merged = params.merged_over(base=base)
    merged.validate()
    band: int | None
    if merged.is_empty():
        band = None
        target = state if prior is None else _without_selector(state, selector)
    else:
        band = prior[0] if prior is not None else _assign_band(owner.link_id, host, netdev, state)
        target = ScopedState.from_selectors(
            selectors={**state.selectors, selector: (band, merged)}, guard=guard
        )
    if target.kind == "scoped" and target.guard != guard:
        target = replace(target, guard=guard)
    if target != state:
        await _apply(
            host,
            impairer,
            site,
            current=state,
            target=target,
            refresh=None if band is None else selector,
        )
    observed_state = await read_site(host, impairer, site)
    _verify_scoped(host, site, _selector_map(target), observed_state)
    _verify_guard(host, site, target, observed_state)
    if band is not None and expire is not None and wants_timer(merged, expire):
        await launch_selector_timer(
            host,
            impairer,
            owner.link_id,
            netdev,
            band=band,
            selector=selector,
            expire=expire,
            launch=launch,
        )
    return SiteRecord(
        site.host_id,
        site.netdev,
        site.way,
        merged,
        selector,
        exempt=tuple(exempt_of(observed_state)),
    )


async def impair_site(  # noqa: PLR0913 - one change, every part keyword-only
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    owner: SiteOwner,
    params: ImpairmentParams,
    *,
    selector: Selector | None,
    expire: int | None,
    on_prior: Callable[[ScopedState], None],
    launch: Launch,
    protection: "ProtectedTraffic | None" = None,
    checked: bool = False,
) -> SiteRecord:
    """Impair *site* with *params* (merge-read-modify-replace, verified); return what was verified.

    The order is the contract: the selector capability check (it reads
    ``host.impairer``, so it takes the real host), the refusals *protection*
    brings (its own refusal, an impairer that cannot build a guard, a
    selector naming a protected port, a queue length of 0), cancel the
    site's timers, read, the foreign refusal, the two exclusivity refusals, the collision
    refusal, then *on_prior* with the state read — exactly once, before the
    merge, its validation and the band choice, so a caller that registers a
    rollback there restores a site whose mutation failed part-way — then
    merge and validate, apply, read back, verify, and launch the timer through
    *launch* when :func:`wants_timer` says so.

    With *protection*, the change is built behind a guard: the one the live
    tree holds, grown by the one *protection* asks for. A refused request
    changes nothing, and leaves a running timer running. *checked* means the
    caller already ran :func:`ensure_site_allowed` for this site.
    """
    if not checked:
        await ensure_site_allowed(host, impairer, site, selector, protection)
    await cancel_site_timers(host, site, selector=selector)
    state = await read_site(host, impairer, site)
    ensure_not_foreign(host, site.netdev, state)
    if selector is None and state.kind == "scoped":
        _raise_scoped_exclusivity(owner.link_id)
    if selector is not None and state.kind == "whole":
        _raise_whole_link_exclusivity(owner.link_id)
    if selector is not None:
        _ensure_no_collision(host, owner, site, state, selector)
    on_prior(state)
    guard = _target_guard(_live_guard(state), None if protection is None else protection.guard)
    if selector is not None:
        return await _impair_selector(
            host,
            impairer,
            site,
            owner,
            params,
            selector,
            state,
            guard=guard,
            expire=expire,
            launch=launch,
        )
    return await _impair_whole(
        host, impairer, site, owner, params, state, guard=guard, expire=expire, launch=launch
    )


@final
@dataclass(frozen=True, slots=True)
class ClearOutcome:
    """What clearing one site did."""

    cleared: bool
    """``True`` when state was removed and verified gone."""

    timers_cancelled: int
    """How many expire-timers were killed on the way."""


async def clear_site(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    owner: SiteOwner,
    *,
    selector: Selector | None,
) -> ClearOutcome:
    """Clear *site* (or just *selector*) and cancel its timers, verifying the clear.

    Bare (``selector=None``): clears EVERYTHING otto put on the netdev —
    whole-link or the entire scoped tree — and cancels every whole-link and
    per-selector timer; a netdev that is already clean is skipped. With
    *selector*: clears just that selector (deleting the root when it is the
    last one) and cancels only its own timer; a selector that isn't present
    clears nothing. Every clear is verified by a post-clear re-read: a clear
    that silently didn't take is a loud, host-named failure.
    """
    netdev = site.netdev
    if selector is not None:
        ensure_selector_capable(host, impairer)
    timers_cancelled = await cancel_site_timers(
        host, site, selector=selector, everything=selector is None
    )
    state = await read_site(host, impairer, site)
    ensure_not_foreign(host, netdev, state)
    if selector is None:
        if state.kind == "clean" and state.guard is None:
            return ClearOutcome(False, timers_cancelled)
        # A clean state that still holds a guard is a root a timer left behind
        # when it was cancelled between its last leaf and its root delete.
        await _apply(host, impairer, site, current=state, target=ScopedState.clean())
        still = await read_site(host, impairer, site)
        if still.kind != "clean" or still.guard is not None:
            raise LinkCommandFailedError(
                f"repair failed on {host.id}/{netdev}: impairment still present"
            )
        return ClearOutcome(state.kind != "clean", timers_cancelled)
    if state.kind == "whole":
        raise ValueError(
            f"link {owner.link_id} has a whole-link impairment — repair it without --port"
        )
    if selector not in state.selectors:
        return ClearOutcome(False, timers_cancelled)
    await _apply(host, impairer, site, current=state, target=_without_selector(state, selector))
    still = await read_site(host, impairer, site)
    if selector in still.selectors or still.kind in ("whole", "foreign"):
        raise LinkCommandFailedError(
            f"repair failed on {host.id}/{netdev}: impairment still present"
        )
    return ClearOutcome(True, timers_cancelled)


async def restore_site(host: Any, impairer: LinkImpairer, site: Site, state: ScopedState) -> None:
    """Rebuild *site* to *state* (clean / whole params / full scoped mapping).

    A foreign state (or a whole one with no parameters) is not something otto
    builds, so it becomes one root delete. The site is read first and the
    rebuild goes from what is there: a guard on the live tree is kept and
    grown by *state*'s, never narrowed, and it goes in before the impairment.
    """
    if state.kind == "foreign" or (state.kind == "whole" and state.whole is None):
        state = ScopedState.clean()
    current = await read_site(host, impairer, site)
    if state.kind != "clean":
        state = replace(state, guard=_target_guard(_live_guard(current), state.guard))
    await _apply(host, impairer, site, current=current, target=state)
