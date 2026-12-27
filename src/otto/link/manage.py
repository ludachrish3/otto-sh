"""Link-level impair/repair/list orchestration — kernel qdisc state is the ONLY state.

This module resolves a link to its placements, calls the per-interface core
for each one, rolls the placements back when a later one fails, plans the dry
run, builds the reports and reads a link's state; it calls
:mod:`otto.link.sitecore`, :mod:`otto.link.hostio`, :mod:`otto.link.commands`,
:mod:`otto.link.site` and :mod:`otto.link.resolve` for the rest (the
architecture page's network subsystem says what each one decides).

A down host is a loud, host-named :class:`~otto.link.hostio.LinkHostUnreachableError`,
never a skip. A host that ANSWERS and reports failure is the other class,
:class:`~otto.link.hostio.LinkCommandFailedError`; both subclass ``RuntimeError``, so a caller
that only wants "something went wrong" is unaffected, but ``list`` and the
timer-cancel hygiene step both act on the difference.

These four functions — :func:`impair_link`, :func:`repair_link`,
:func:`repair_all`, :func:`read_link_states` — plus :func:`find_link` ARE the
public API: the CLI, the future GUI topology
overlay, and any direct importer call exactly these. ``otto link check``
also shares the lookups those five resolve a link with —
:func:`resolve_directions`, :func:`lab_host` and :func:`read_link_state` —
so it reads and places a link exactly the way ``impair`` does. Nothing here
prints or knows about exit codes/colors.
"""

import contextlib
from dataclasses import dataclass
from dataclasses import field as dc_field
from dataclasses import replace as dc_replace
from typing import TYPE_CHECKING, Any

from typing_extensions import final

from ..host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from ..host.daemon import launch_command, refuse_if_launch_wrapper_needs_bash
from ..host.host import is_dry_run
from ..result import CommandResult
from .commands import single_command
from .hostio import IMPAIR_HOST_TIMEOUT as _IMPAIR_HOST_TIMEOUT  # noqa: F401 — re-bound for the modules and tests that import it from here
from .hostio import (
    VERIFY_FAILED,  # noqa: F401 — re-bound for the modules and tests that import it from here
    LinkCommandFailedError,
    LinkHostUnreachableError,
    LinkNotMeasuredError,
)
from .hostio import exec_read as _exec
from .hostio import root_run as _root_run
from .impairer import build_impairer
from .model import Link
from .params import (
    ImpairmentParams,
    LinkImpairer,
    ScopedState,
    Selector,
)
from .placement import (
    ADDR_SHOW_COMMAND,
    BOTH_DIRECTIONS,
    LINK_SHOW_COMMAND,
    EndpointPlan,
    FlowDirection,
    Placement,
    far_end,
    impairment_refusal,
    inpath_placements,
    is_netem_capable,
    lab_host,
    origin_end,
    parse_ip_addr,
    parse_ip_link,
    placement_host_ids,
)
from .protect import ProtectedTraffic, protected_traffic
from .resolve import has_no_flagged_host, lab_endpoint_plan
from .route import LOOPBACK_NETDEV, resolve_unnamed_end, route_get_command, route_target
from .sentinel import timer_sentinel
from .site import Site, SiteOwner, site_of
from .sitecore import (
    _target_guard,
    cancel_all_timers,  # noqa: F401 — re-bound for the bed reap and tests that import it from here
    cancel_site_timers,
    clear_site,
    ensure_site_allowed,
    exempt_of,
    impair_site,
    launch_whole_timer,
    read_site,
    restore_site,
    wants_timer,
)
from .sitecore import (
    ensure_selector_capable as _ensure_selector_capable,
)

if TYPE_CHECKING:
    from ..lab_view import LabView

_BOTH = BOTH_DIRECTIONS
_ADDR_SHOW_COMMAND = ADDR_SHOW_COMMAND


@final
@dataclass(frozen=True, slots=True)
class DryRunPlan:
    """What a ``--dry-run`` would do, and what it could not check.

    Built from lab data and the command's own arguments — a dry run makes no
    device contact, so there is nothing else to build it from.

    BOTH HALVES ARE THE PRODUCT. :attr:`would` on its own reads as a promise
    otto has verified and cannot keep: every command line here is the one a
    CLEAN netdev would get, and the protection that decides whether a guarded
    tree is built, or the call refused, has not been worked out.
    :attr:`unchecked` on its own is a dry run with no preview at all, which
    is the useless-rather-than-safe shape
    :meth:`~otto.host.file_ops.PosixFileOps.write_file`'s dry-run arm exists to
    avoid. Renderers print both or neither.
    """

    would: list[str] = dc_field(default_factory=list)
    """One line per action a real run would take, in the order it would take
    them. Empty is a legitimate answer — an in-path link's placements cannot be
    resolved without the middlebox's live address table, so there is nothing to
    name."""

    unchecked: list[str] = dc_field(default_factory=list)
    """One line per fact a real run reads off a device and this one did not,
    each saying what the missing read would have decided. Never empty: a dry
    run that reached this type read nothing at all."""


@final
@dataclass(frozen=True, slots=True)
class AppliedPlacement:
    """One placement's post-verify impairment state."""

    placement: Placement
    """Where this impairment landed."""

    params: ImpairmentParams
    """The merged params actually verified present after the mutation."""

    selector: Selector | None = None
    """Set when this was a port-scoped application (``--port``)."""

    exempt: list[str] = dc_field(default_factory=list)
    """The traffic the interface keeps unimpaired, one line each, as read back
    after the change. Empty when the interface has no guard."""


@final
@dataclass(frozen=True, slots=True)
class ImpairReport:
    """Outcome of :func:`impair_link`: every placement actually mutated."""

    link_id: str
    applied: list[AppliedPlacement] = dc_field(default_factory=list)

    plan: "DryRunPlan | None" = None
    """Set, and :attr:`applied` EMPTY, when this call was a ``--dry-run``.

    The two are exclusive by construction and that is the point:
    :class:`AppliedPlacement` documents its ``params`` as "actually verified
    present after the mutation", so a dry run may not put anything in
    :attr:`applied` — there was no mutation and no verify. A caller that reads
    :attr:`applied` alone therefore cannot mistake a preview for a result, and
    one that wants the preview reads this.

    Appended, per the rule :attr:`LinkState.refusal` states: these are public
    dataclasses and inserting a field mid-order silently rebinds positional
    construction instead of failing."""


@final
@dataclass(frozen=True, slots=True)
class RepairReport:
    """Outcome of :func:`repair_link`: what got cleared, and how many timers died."""

    link_id: str
    cleared: list[Placement] = dc_field(default_factory=list)
    timers_cancelled: int = 0

    unreachable: list[str] = dc_field(default_factory=list)
    """``"<host>/<netdev>: <why>"`` per placement this lab scope could not
    resolve, so otto could not even look at it. :attr:`outside` holds the same
    placements, structured.

    A repair that cannot see one placement must still clear the ones it can:
    the command's whole job is undoing state, and aborting the sweep over an
    unreachable endpoint strands the reachable one. These set the exit code —
    "I did not look" is not a clean bill of health."""

    plan: "DryRunPlan | None" = None
    """Set when this call was a ``--dry-run``; see :attr:`ImpairReport.plan`.

    :attr:`cleared` is then empty and :attr:`timers_cancelled` is ``0`` BY
    CONSTRUCTION rather than by measurement — nothing was cleared because
    nothing was looked at, and no ``ps`` scan ran. ``0`` is the honest value
    for "did not cancel any" and is the wrong thing to render as a result,
    which is why this field exists for the renderer to branch on."""

    outside: list[Placement] = dc_field(default_factory=list)
    """The placements on a host this lab scope does not load (#695)."""

    unresolved: list[str] = dc_field(default_factory=list)
    """One sentence per end otto could not place, so nothing was cleared
    there. Either the end names no interface on a host that declares
    several, or the host declares none and its route named no netdev. Like
    :attr:`unreachable`, these set the exit code, since otto did not look at
    that end."""

    unresolved_hosts: frozenset[str] = frozenset()
    """The host id of each end in :attr:`unresolved`: the host whose interface
    otto could not pick. A caller that clears every netdev of some hosts itself
    (the bed reap) discounts an unresolved end only when its host is one of
    them."""


@final
@dataclass(frozen=True, slots=True)
class RepairAllReport:
    """Outcome of :func:`repair_all`: repaired, failed, and declined.

    A dataclass rather than the ``(reports, failures)`` tuple this used to
    return, because the third bucket is exactly the widening
    ``.ast-grep/rules/no-tuple-return.yml`` exists to stop — its own motivating
    defect was a 2-tuple grown to a 3-tuple, breaking every unpacking site.
    Adding a field here breaks nobody.
    """

    repaired: list[RepairReport] = dc_field(default_factory=list)
    """One entry per link whose impairment was cleared and verified gone."""

    failures: list[str] = dc_field(default_factory=list)
    """``"<link id>: <why>"`` per link that FAILED to repair — host down, a
    command that errored, a clear that did not take. These set the exit code."""

    skipped: list[str] = dc_field(default_factory=list)
    """``"<link id>: <why>"`` per link otto DECLINED to touch, such as a local
    link or a foreign qdisc.

    Reported rather than merely skipped: this bucket used to be a bare
    ``continue``, so ``repair --all`` against a link carrying a foreign qdisc
    printed ``repaired 0 link(s)`` and exited 0, saying nothing about the one
    link it had refused. Naming them is verbose on a lab of hop-less hosts
    (each one's edge to the local host lands here) and that is the accepted
    cost. A sweep that silently does nothing is the worse failure."""

    planned: list[RepairReport] = dc_field(default_factory=list)
    """One entry per link a ``--dry-run`` sweep PREVIEWED; every one carries a
    :attr:`RepairReport.plan` and cleared nothing.

    A separate bucket rather than letting these land in :attr:`repaired`,
    because that field says "cleared and verified gone" and a dry run did
    neither — the sweep's own summary line counts :attr:`repaired`, so a
    preview filed there is exactly the ``repaired N link(s)`` fabrication this
    commit removes. Empty on every real run."""

    dry_run: bool = False
    """``True`` when this sweep contacted nothing; see :attr:`RepairReport.plan`.

    NOT derivable from ``bool(planned)``, which is why it is recorded
    separately. On a lab whose links are ALL structurally refused (every hop
    edge to the local host is, so a lab of hop-less hosts with no declared
    links is exactly this),
    a dry-run sweep files every one under :attr:`skipped` and previews nothing,
    and a renderer keying off :attr:`planned` would fall through to
    ``repaired 0 link(s)``: output byte-identical to a real sweep, which is the
    indistinguishable-from-real shape in vacuous form.

    Recorded by :func:`repair_all` from the run's own context rather than
    inferred from its results, for that reason: a flag derived from the output
    cannot describe a run that produced none."""

    out_of_scope: list[RepairReport] = dc_field(default_factory=list)
    """One report per link with an end on a host this lab scope does not load;
    :func:`describe_out_of_scope` renders one.

    Every end the scope DOES load was cleared and verified. The other end is
    a fact about the lab's shape, decided from lab data alone: a teardown
    scoped to one lab cannot own a host at the far end of a wire it does not
    load, and filing that end as a failure failed every such cleanup
    (#695). Named, never silent, and not a failure: it does not set the exit
    code. Reading the link's state from the same scope already treats it as
    not impairable."""

    unresolved_hosts: dict[str, frozenset[str]] = dc_field(default_factory=dict)
    """Map each failure caused solely by unresolved ends to their host ids.

    These entries remain in :attr:`failures` for link repair and cleanup.
    No in-scope contact failure was recorded. The bed reap can disregard an
    entry only if it sweeps and checks every host in the value. Keys are the
    full failure messages because sibling links can share an id. Identical
    messages combine the hosts from :attr:`RepairReport.unresolved_hosts`.
    """


@final
@dataclass(frozen=True, slots=True)
class DirectionState:
    """One direction's full impairment shape (the ``list``/GUI read feed).

    At most one of :attr:`whole` / :attr:`scoped` / :attr:`foreign` is
    populated (whole-link and port-scoped are exclusive per netdev in v1;
    a foreign tree is opaque). All three empty = clean.
    """

    whole: ImpairmentParams | None = None
    scoped: dict[Selector, ImpairmentParams] = dc_field(default_factory=dict)
    foreign: bool = False
    exempt: list[str] = dc_field(default_factory=list)
    """The traffic the interface's guard keeps unimpaired, read off the tree.
    Empty when the tree has no guard."""

    placement: Placement | None = dc_field(default=None, compare=False)
    """Where this direction was read, its host and netdev. It takes no part in
    equality, so a clean direction still equals ``DirectionState()``."""


@final
@dataclass(frozen=True, slots=True)
class LinkState:
    """One link's current impairment state, direction by direction (for ``list``)."""

    link: Link
    by_direction: dict[FlowDirection, "DirectionState | None"] = dc_field(default_factory=dict)
    """Per-direction shape; ``None`` = that direction's host couldn't be read."""

    impairable: bool = True
    """``False`` when the link structurally can't be impaired (a local link, an unflagged host)."""

    unreachable: bool = False
    """``True`` when at least one placement host couldn't be reached to read state."""

    refusal: str | None = None
    """Why, when ``impairable`` is False — so ``otto link list`` can say it
    rather than leaving the user to infer it from a bare ``n/a``.

    Appended rather than placed next to ``impairable`` it explains: this is a
    public dataclass, and inserting a field mid-order silently rebinds any
    positional construction instead of failing."""

    read_errors: dict[FlowDirection, str] = dc_field(default_factory=dict)
    """Per-direction message when that direction's read failed on a host that
    ANSWERED.

    Distinct from :attr:`unreachable`, and the distinction is the point: a
    host replying "``tc``: command not found" was reached, so reporting it as
    unreachable sends the operator to look at the network instead of at the
    host's tooling. Both leave :attr:`by_direction` at ``None`` for that
    direction; only this one carries a message to print.

    Per DIRECTION, not per link, because the two directions land on different
    hosts: one endpoint down and the other's ``tc`` broken is a real shape,
    and a single link-wide string had to pick one story for both cells. The
    whole-link failure path (placement resolution itself failed, so neither
    direction has a shape) records the same message under both keys; the CLI
    dedupes by message when it prints.

    Appended for the same reason :attr:`refusal` was — see above."""

    not_measured: bool = False
    """``True`` when NOTHING was asked: no read was issued, on any host.

    A THIRD state, and it exists because this dataclass already argues for it.
    :attr:`unreachable` means "couldn't be reached" and :attr:`read_errors`
    means "answered, and the read failed"; the docstring above says why they
    were split — reporting a host that ANSWERED as unreachable "sends the
    operator to look at the network instead of at the host's tooling". A
    ``--dry-run`` is neither, and by that same argument reporting it as either
    sends the operator somewhere wrong: to the network, or to a ``tc`` that is
    fine. What actually happened is that otto declined to look.

    Reporting it as CLEAN — which is what happened before this field existed,
    because the synthetic dry-run reply parses to an empty qdisc — is worse
    than all three: it is the only wrong answer that is indistinguishable from
    a real one.

    A ``bool``, not a message, unlike :attr:`refusal`: that field carries a
    string because the reasons vary, and there is exactly one reason to be
    here. The sentence belongs to the renderer.

    Appended for the same reason :attr:`refusal` was — see above."""

    unresolved: dict[FlowDirection, str] = dc_field(default_factory=dict)
    """Per direction whose origin declares no interface and whose route named
    no netdev, the sentence saying so. That direction is unknown. It is not
    clean, and not a reason to call the link unimpairable. Appended for the
    same reason :attr:`refusal` was."""

    @property
    def read_failed(self) -> bool:
        """True when any direction's read failed on a reachable host."""
        return bool(self.read_errors)


def find_link(*, lab: Any, ident: str) -> Link:
    """Resolve *ident* (a link id or its ``name``) against ``lab.static_links()``.

    Resolving is NOT the same as being actionable: every IMPLICIT link
    resolves here, and a hop-less host's edge to the local host can never be
    impaired. Ask
    :func:`~otto.link.placement.impairment_refusal` before assuming a resolved
    link can be acted on — a completer that offered everything this accepts
    would offer mostly guaranteed errors.

    Raises a :class:`ValueError` when *ident* matches neither. A link the
    whole lab holds and *lab* leaves out, because one of its endpoints is a
    lab host outside the run's scope, is named with that endpoint's refusal,
    which says how to reach it. Any other miss lists every known id, so a
    typo'd CLI argument gets a usable hint.
    """
    links = lab.static_links()
    for link in links:
        if _names(link, ident):
            return link
    _refuse_out_of_scope_link(lab, ident)
    known = ", ".join(sorted(link.id for link in links)) or "<none>"
    raise ValueError(f"no link {ident!r} in the loaded lab (known: {known})")


def _names(link: Link, ident: str) -> bool:
    """Report whether *ident* is *link*'s id or its ``name``."""
    return link.id == ident or (link.name is not None and link.name == ident)


def _refuse_out_of_scope_link(lab: Any, ident: str) -> None:
    """Raise when the whole lab has link *ident* and *lab* refuses one of its endpoints.

    It reads the whole lab (``otto.lab_view.whole_lab``) to find the link a
    scoped view dropped, and looks each endpoint the lab holds up in *lab*
    through :func:`lab_host`, so the refusal is the one every link verb
    gives for that host. An endpoint the lab does not contain is not judged
    here: such a link stays in the view.
    """
    from ..lab_view import whole_lab

    whole = whole_lab(lab)
    if whole is lab:
        return
    for link in whole.static_links():
        if not _names(link, ident):
            continue
        for end in (link.a, link.b):
            if end.host not in whole.hosts:
                continue
            try:
                lab_host(lab, end.host)
            except ValueError as refused:
                raise ValueError(
                    f"link {ident!r} has an endpoint outside this run's scope: {refused}"
                ) from refused


def _impairer_for(host: Any) -> LinkImpairer:
    """Resolve *host*'s pinned impairer (spec §5/§10 — the registry round-trip)."""
    name = getattr(host, "impairer", None)
    if not name:
        raise ValueError(f"host {host.id!r} has no impairer support")
    return build_impairer(name=name)()


def resolve_directions(link: Link, from_host: str | None) -> frozenset[FlowDirection]:
    """Both directions by default; ``--from`` narrows to the originating one."""
    if from_host is None:
        return _BOTH
    if from_host == link.a.host:
        return frozenset({FlowDirection.A_TO_B})
    if from_host == link.b.host:
        return frozenset({FlowDirection.B_TO_A})
    raise ValueError(
        f"--from {from_host!r} is not an endpoint of link {link.id!r} "
        f"(a={link.a.host!r}, b={link.b.host!r})"
    )


def _ensure_endpoints_are_loaded(lab: Any, link: Link) -> None:
    """Refuse to impair a link whose endpoints the loaded lab cannot all see (§9).

    The protection otto builds is only as good as the host set it reads.
    :func:`~otto.link.protect.protected_traffic` walks the lab's hosts, so a
    lab scope that excludes a dependent would leave that dependent's traffic
    unguarded. The verdict would come from an incomplete view rather than
    from the bed: same wire, opposite verdict, decided by ``-l``. The
    honest response to a view that cannot answer the question is to decline,
    not to proceed on the optimistic half of it.

    It also restores the invariant the two commands are supposed to share:
    ``repair`` resolves BOTH directions, so an endpoint this lab cannot
    resolve is an endpoint ``repair`` cannot reach. Without this,
    ``impair --from <the visible end>`` places state that no ``otto`` command
    under any single lab scope can clear. ``otto link list`` has always
    reported such a link as unimpairable — it resolves both directions and
    reports the missing host as the reason — so this makes ``impair`` agree
    with what ``list`` was already saying about the same link.

    Raised above the ``--dry-run`` short-circuit in :func:`impair_link`: it is
    decided from lab data alone, so it is as true of a preview as of a real
    run, and a preview that promised a placement this would refuse would be
    previewing the wrong outcome.

    The built-in local host is exempt, and not as a convenience:
    :func:`~otto.link.placement.ensure_not_local_link` owns that endpoint and
    says something far more useful about it. ``load_lab`` injects ``local``
    into every real lab, so it is never genuinely missing — but a lab that
    omits it must still get the local-host refusal rather than this one, and
    running first would otherwise let this rule shadow it.

    It reads the whole lab (``otto.lab_view.whole_lab``), past any project
    scope: whether an endpoint is out of the run's scope is a separate
    question, and the lab still holds the host either way.
    """
    from ..lab_view import whole_lab

    hosts = whole_lab(lab).hosts
    missing = [
        end.host
        for end in (link.a, link.b)
        if end.host != BUILTIN_LOCAL_HOST_ID and end.host not in hosts
    ]
    if missing:
        names = ", ".join(repr(h) for h in missing)
        raise ValueError(
            f"link {link.id!r} names {names}, which the loaded lab does not contain — "
            "the guard otto builds reads the loaded lab, so it cannot tell whether "
            "that host depends on this placement, and repair could not reach it "
            "afterwards. Load a lab containing it and impair from there."
        )


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ResolvedPlacements:
    """A link's placements, and what each must keep unimpaired."""

    placements: list[Placement]
    protection: dict[Placement, ProtectedTraffic] = dc_field(default_factory=dict)
    """Empty for a clear and for a read, since only a change asks what to protect."""

    unresolved: dict[FlowDirection, str] = dc_field(default_factory=dict)
    """Per direction whose origin declares no interface and whose route gave no
    netdev, the sentence saying so. Only a clear and a read get here. A change
    refuses instead."""

    unreachable: dict[FlowDirection, str] = dc_field(default_factory=dict)
    """Per direction whose origin host did not answer the route lookup, the
    error. Only a clear and a read get here. A change raises instead."""


async def _resolve_placements(
    lab: Any,
    link: Link,
    directions: frozenset[FlowDirection],
    *,
    clearing: bool = False,
    protect: bool = True,
    lookups: dict[str, str | None] | None = None,
) -> ResolvedPlacements:
    """Endpoint or in-path placements for *link*, and what each must keep unimpaired (spec §9).

    ``ensure_not_local_link`` runs before any host is touched, then the
    ``netem_capable`` gate (:func:`~otto.link.resolve.lab_endpoint_plan`), so a
    host without the flag is never sent a command. Then, in-path mode fetches
    the middlebox's addresses to place directions on the facing netdev.
    Endpoint mode places each direction on the interface lab data gives its
    origin, or, when the origin's host declares none, on the netdev the route
    toward the far end names (:func:`~otto.link.route.resolve_unnamed_end`).
    Finally, for a call that changes state,
    :func:`~otto.link.protect.protected_traffic` answers for every placement
    which traffic it must keep unimpaired, once per host and netdev, reusing
    each host's address table. Its refusal is not raised here: it travels
    with the placement to :func:`~otto.link.sitecore.impair_site`, which
    raises it before anything on the host changes.

    A change refuses an end the route cannot place with
    :func:`~otto.link.route.declare_interfaces_refusal`'s sentence, before
    any change, and lets a host that does not answer raise. A clear and a
    read keep going instead: such an end is filed in
    :attr:`ResolvedPlacements.unresolved` or
    :attr:`ResolvedPlacements.unreachable`, and the other end is placed.

    *clearing* marks a call that REMOVES state rather than creating it.
    Clearing a qdisc cannot degrade the path otto reaches a host through, so
    a clear asks nothing about protection and resolves no address table.
    ``ensure_not_local_link`` still applies (otto does not run ``tc`` on its
    own machine), and the impairer's foreign-qdisc refusal still applies at
    the read. *protect* ``False`` is a read: it asks nothing either.
    *lookups* holds the route answers already read in this operation.
    """
    outputs: dict[str, str] = {}
    plan = lab_endpoint_plan(lab, link, directions, clearing=clearing)
    tolerant = clearing or not protect
    if plan is None:
        middlebox = lab_host(lab, link.impair or "")
        outputs[link.impair or ""] = (await _exec(middlebox, _ADDR_SHOW_COMMAND)).output
        table = parse_ip_addr(outputs[link.impair or ""])
        placed = ResolvedPlacements(
            placements=inpath_placements(link, link.impair or "", table, directions)
        )
    else:
        placed = await place_endpoints(lab, link, plan, tolerant=tolerant, lookups=lookups)
    if tolerant:
        return placed
    placements = placed.placements
    protection: dict[Placement, ProtectedTraffic] = {}
    judged: dict[tuple[str, str], ProtectedTraffic] = {}
    for placement in placements:
        key = (placement.host_id, placement.netdev)
        if key not in judged:
            host = lab_host(lab, placement.host_id)
            if placement.host_id not in outputs:
                outputs[placement.host_id] = (await _exec(host, _ADDR_SHOW_COMMAND)).output
            judged[key] = await protected_traffic(
                lab, host, placement.netdev, addr_output=outputs[placement.host_id]
            )
        protection[placement] = judged[key]
    return ResolvedPlacements(placements=placements, protection=protection)


_DIRECTION_ORDER = list(FlowDirection)


async def place_endpoints(
    lab: Any,
    link: Link,
    plan: EndpointPlan,
    *,
    tolerant: bool,
    lookups: dict[str, str | None] | None = None,
) -> ResolvedPlacements:
    """Place *plan*'s named ends as given and each unnamed end on the netdev its route names.

    The one place an endpoint plan becomes placements, for every caller that
    may ask a host. Not *tolerant* (a change, or ``otto link check``): an end
    the route cannot place raises its refusal, and a host that does not
    answer raises. *tolerant* (a clear or a read): those ends are filed in
    :attr:`ResolvedPlacements.unresolved` and
    :attr:`ResolvedPlacements.unreachable`, and the other ends are placed. A
    dry run's backstop always propagates. Placements come back ``a->b`` first.
    """
    if plan.refused and not tolerant:
        raise ValueError(next(iter(plan.refused.values())))
    placements = list(plan.placements)
    unresolved: dict[FlowDirection, str] = dict(plan.refused)
    unreachable: dict[FlowDirection, str] = {}
    for direction in plan.unnamed:
        try:
            end = await resolve_unnamed_end(lab, link, direction, lookups=lookups)
        except LinkNotMeasuredError:
            raise
        except (RuntimeError, ValueError) as e:
            if not tolerant:
                raise
            unreachable[direction] = str(e)
            continue
        if end.netdev is None:
            if not tolerant:
                raise ValueError(end.refusal)
            unresolved[direction] = end.refusal or ""
            continue
        host_id = origin_end(link, direction).host
        placements.append(Placement(host_id, end.netdev, direction, resolved=True))
    placements.sort(key=lambda p: _DIRECTION_ORDER.index(p.direction))
    return ResolvedPlacements(placements=placements, unresolved=unresolved, unreachable=unreachable)


def _expire_refusal_context(sentinel: str | None = None) -> str:
    """Build the ``attempted=`` text for the ``daemon-launch`` refusal — ONE home.

    Two callers ask :func:`~otto.host.daemon.refuse_if_launch_wrapper_needs_bash`
    the same question and must get the same sentence back:
    :func:`_launch_daemon`, at the moment of the real launch, and
    :func:`_plan_impair`, which asks UP FRONT because a dry run has nothing to
    roll back and an operator asking "what would this do" is owed "it would be
    refused" before any of the rest.

    *sentinel* is omitted only by the in-path planner, which has no netdev to
    build one from (:func:`planned_placements` explains why) and so cannot
    name the tag without inventing it.
    """
    tag = f" tagged {sentinel!r}" if sentinel is not None else ""
    return (
        f"an expire-timer daemon{tag}, which otto launches through "
        f"`bash -c 'exec -a …'`. Impair without `--expire` and repair the link when "
        f"you are done — the impairment itself needs no bash, only the timer does"
    )


async def _launch_daemon(host: Any, sentinel: str, argv: list[str]) -> "TimerLaunch":
    """Launch one sentinel-tagged daemon on *host*, refusing what it cannot run.

    THE ONLY PLACE ``otto.link`` reaches
    :func:`~otto.host.daemon.launch_command`. Both expire-timer flavours (v1
    whole-link, v2 per-selector) funnel through here so the ``daemon-launch``
    refusal cannot be bypassed by adding a third launch:
    :func:`~otto.host.daemon.launch_command` takes no host and so cannot check
    for itself.

    THE REFUSAL FIRES HERE, not at the top of :func:`impair_link`, and the cost
    of that is real and worth stating: this call's own qdisc mutation has
    already been applied and verified by the time we get here, so the refusal
    propagates into ``impair_link``'s no-half-impairments handler and the
    mutation is rolled back. What it buys is a refusal that names the missing
    bash and the option to drop, in place of the shell's ``bash: not found``.

    A launch the host rejects is returned, not raised:
    :func:`~otto.link.hostio.root_run` does not raise on a non-ok result, so
    each caller judges it. ``impair`` never reads the netdev again after a
    launch, so :func:`_launch_timer` makes it an error there; ``otto link
    check`` waits, reads the tree and judges whether the timer cleared it.

    A ``--dry-run`` asks the same guard the same question from
    :func:`_plan_impair`, before anything else, and never arrives here. That
    is a SECOND caller of the guard and not a second path to the gapped
    surface: it launches nothing. The call stays spelled out here rather than
    behind a shared wrapper because the ``daemon-launch`` record's
    ``GapPath(site="otto.link.manage._launch_daemon", checked_by=…)`` is pinned
    by an AST scan of THIS function for THAT name
    (``tests/unit/host/test_gap_registry.py::…::test_the_site_calls_the_guard_it_names``);
    only the message is shared, via :func:`_expire_refusal_context`.
    """
    refuse_if_launch_wrapper_needs_bash(host, attempted=_expire_refusal_context(sentinel))
    command = launch_command(sentinel, argv)
    return TimerLaunch(command, await _root_run(host, command))


@dataclass(frozen=True)
class TimerLaunch:
    """One daemon launch: the exact line otto ran and what the host answered.

    ``impair`` fails when the result is not ok;
    ``otto link check`` shows the line and its output as the expire row's evidence.
    """

    command: str
    result: CommandResult


async def launch_clear_timer(
    host: Any, link_id: str, netdev: str, clear_command: str, expire: int
) -> TimerLaunch:
    """Launch a detached, sentinel-tagged timer that runs *clear_command* after *expire* seconds.

    Public so ``otto link check`` can drive the SAME timer path
    ``impair --expire`` uses rather than a second, drifting reimplementation.
    """
    return await launch_whole_timer(
        host, link_id, netdev, clear_command, expire, launch=_launch_through_daemon
    )


async def _launch_through_daemon(host: Any, sentinel: str, argv: list[str]) -> TimerLaunch:
    """Hand a launch to :func:`_launch_daemon`, looked up at call time."""
    return await _launch_daemon(host, sentinel, argv)


async def _launch_timer(host: Any, sentinel: str, argv: list[str]) -> TimerLaunch:
    """Launch an impairment's expire timer; raise when the host reports a failed launch.

    Without its timer the impairment would never clear, so the error takes
    :func:`impair_link`'s rollback. An accepted launch is not proof that the
    timer runs: once bash runs the launch wrapper it reports success, and
    nothing looks at the timer again.
    """
    launch = await _launch_daemon(host, sentinel, argv)
    if not launch.result.is_ok:
        result = launch.result
        said = result.msg or result.output or f"the launch exited with code {result.retcode}"
        raise LinkCommandFailedError(f"the expire timer did not start on {host.id}: {said}")
    return launch


_RollbackEntry = tuple[Placement, Any, LinkImpairer, ScopedState, "ProtectedTraffic | None"]


async def _rollback(entries: list[_RollbackEntry], *, selector: Selector | None) -> None:
    """Best-effort restoration of already-applied placements after a mid-way failure.

    Restores in reverse application order to each placement's full pre-call
    shape — clean, whole-link params, or a complete scoped mapping. Any timer
    this run may have launched on the placement is cancelled first, matching
    the ordinary cancel-before-mutate invariant — scoped to the SAME
    *selector* the run's own pre-mutation cancel used (spec: a bare run only
    ever owns v1 timers, a scoped run only ever owns its own selector's
    per-selector (v2/v3) timer), so a sibling selector's still-live expire
    timer is left running.

    Note the inherent, acceptable race this leaves: if a sibling's detached
    timer fires between this run's read and its verify, the post-apply
    verify will observe the sibling's now-cleared state, fail, and this
    rollback will resurrect the selector that just legitimately expired —
    loud (a verify-mismatch RuntimeError), vanishingly unlikely, and
    unavoidable under the kernel-qdisc-is-the-only-state model (no locking
    primitive spans "read state" and "verify state" across a detached timer).

    A prior impairment is restored behind THIS call's guard, not the one
    read before the call: a leg that became protected is never restored
    unguarded. The restore also keeps any guard the live tree holds.

    One placement's restore failing must not stop the others from being
    attempted.
    """
    for placement, host, impairer, prior, protection in reversed(entries):
        with contextlib.suppress(Exception):
            site = site_of(placement)
            await cancel_site_timers(host, site, selector=selector)
            restored = prior
            if protection is not None and prior.kind in ("whole", "scoped"):
                restored = dc_replace(prior, guard=_target_guard(prior.guard, protection.guard))
            await restore_site(host, impairer, site, restored)


####################
#  --dry-run planning: what lab data and the given arguments alone can say
####################

_UNCHECKED_PROTECTION = (
    "which traffic each placement must keep unimpaired. On an interface otto depends on "
    "(its own session, or the path to a host behind this one) a real run builds a guarded "
    "tree instead of the command shown: a prio root whose first band carries otto's login "
    "port, ARP, DHCP, ICMP destination-unreachable and IPv4 packets with options unimpaired, "
    "and the impairment on the band behind it. That, and the refusals it can bring (an IPv6 "
    "session, an unknown port, a lower device of such an interface, an impairer without a "
    "guard, a queue length of 0), are read off the host"
)
"""The headline of an impair plan: what a real run decides from the host alone.

The command shown is the plain one, because the guard cannot be known without
the host's session, addresses and routes.
"""

_UNCHECKED_FOREIGN = (
    "the netdev's current SHAPE, which carries two more refusals — a foreign qdisc otto did "
    "not create is never touched, and whole-link and port-scoped impairment never mix on one "
    "netdev. Both are read off the device, so either could turn this call into a refusal"
)

_UNCHECKED_TIMERS_AND_VERIFY = (
    "live expire timers (a real run scans `ps` on each host and cancels this link's own "
    "before mutating) and the post-apply verify (a real run re-reads the netdev and fails "
    "loudly, rolling everything back, if the impairment did not take)"
)

_UNCHECKED_BAND = (
    "the prio band this selector would land in. It is the lowest band still free on the "
    "netdev, so the exact `tc qdisc replace … parent 1:<band>` and `tc filter add … pref "
    "<n>` lines cannot be shown without reading the netdev's current selectors"
)

_UNCHECKED_COLLISION = (
    "whether this selector collides with one already on the netdev. Overlapping selectors "
    "must nest (one strictly narrower in protocol or side), and a real run refuses one that "
    "does not — which only the netdev's current selectors can show"
)


def _inpath_unresolved(link: Link) -> str:
    """Why an in-path link's placements cannot be named without a device."""
    return (
        f"every placement. {link.impair!r} is this link's in-path middlebox, and which of its "
        f"interfaces faces each endpoint is resolved by subnet-matching the middlebox's live "
        f"`ip -o addr show`, which was not run. With no netdev there is no command line, no "
        f"current state and no protected traffic to show for this link"
    )


def planned_placements(
    lab: Any, link: Link, directions: frozenset[FlowDirection], *, clearing: bool = False
) -> EndpointPlan | None:
    """Placements a dry run can name, or ``None`` when only a device could say.

    The pure half of ``_resolve_placements``, and the split between the
    modes is the sharpest constraint on this whole feature:

    * ENDPOINT mode with named ends is pure.
      :func:`~otto.link.resolve.lab_endpoint_plan` reads the DECLARED
      interfaces, so a dry run names host and netdev exactly, with no
      approximation.
    * An end whose host declares no interface is placed by the route the
      host names, which a dry run does not ask. It comes back in
      :attr:`~otto.link.placement.EndpointPlan.unnamed`, and the plan says it
      was not checked (:func:`unchecked_route`).
    * IN-PATH mode is not pure either. The middlebox's live address table
      names the netdev facing each endpoint, so a dry run cannot resolve a
      single placement and must SAY that. Guessing is not available and
      neither is the old behaviour, which raised ``'mb' has no interface on
      'x's subnet``: a real sentence about a fabricated measurement.

    All go through :func:`~otto.link.resolve.lab_endpoint_plan`, which refuses
    a local link, and then a placement host not marked ``netem_capable``,
    before anything else: it needs no device, so a dry run refuses for the
    same reason and with the same message a real run does. An unnamed end
    whose far address otto could never ask for (a hostname, an IPv6
    address) is refused here too, as a real impair refuses it. *clearing* is
    the repair's mode, as in ``_resolve_placements``.
    """
    plan = lab_endpoint_plan(lab, link, directions, clearing=clearing)
    if plan is None:
        # Resolves the middlebox so a lab-data error (a link naming a host that
        # is not in the lab, or one outside the run's scope) is still the loud
        # ValueError a real run raises, rather than being lost behind "could
        # not be resolved".
        lab_host(lab, link.impair or "")
        return None
    if not clearing:
        if plan.refused:
            raise ValueError(next(iter(plan.refused.values())))
        for direction in plan.unnamed:
            refusal = route_target(link, direction).refusal
            if refusal is not None:
                raise ValueError(refusal)
    return plan


ROUTE_NETDEV = "<route netdev>"
"""What a dry run shows in place of a netdev the route would name."""


def unchecked_route(link: Link, direction: FlowDirection) -> str:
    """Return the plan line saying an unnamed end's interface was not checked."""
    destination = route_target(link, direction).destination
    asked = destination or f"<the address of {far_end(link, direction).host}>"
    return (
        f"{direction.value} on {origin_end(link, direction).host}: interface not checked: it is "
        f"resolved from '{route_get_command(asked)}' on the host, which a dry run does not run"
    )


def route_placeholders(link: Link, plan: EndpointPlan) -> list[Placement]:
    """Return the plan's placements, each unnamed end on ``ROUTE_NETDEV``."""
    placements = [
        *plan.placements,
        *(
            Placement(origin_end(link, d).host, ROUTE_NETDEV, d, resolved=True)
            for d in plan.unnamed
        ),
    ]
    return sorted(placements, key=lambda p: _DIRECTION_ORDER.index(p.direction))


def _plan_one_placement(
    placement: Placement,
    impairer: LinkImpairer,
    as_if_clean: ImpairmentParams,
    selector: Selector | None,
    expire: int | None,
) -> list[str]:
    """Render the ``would`` lines for one placement, from the given params alone.

    *as_if_clean* is the given params merged over an EMPTY base, which is what
    makes ``--delay 0`` plan a ``tc qdisc del`` instead of a nonsense
    ``netem delay 0ms``: merging is where an explicit zero becomes "clear this
    one param" (:meth:`~otto.link.params.ImpairmentParams.merged_over`). An
    empty base is the honest model of "as if the netdev were clean", which is
    exactly the caveat :data:`_UNCHECKED_MERGE` carries.

    A coupling failure is reported, not raised.
    :meth:`~otto.link.params.ImpairmentParams.validate` documents itself as
    evaluated AFTER the merge — ``--jitter`` may be joining a delay applied by
    an earlier call — so a dry run must not turn "cannot be shown" into a
    refusal a real run would not make. It also must not render the command
    anyway: ``describe()`` drops a jitter with no delay, so the line would come
    out as a truncated ``tc qdisc replace … netem`` that no run emits.
    """
    where = f"{placement.direction.value} on {placement.host_id}/{placement.netdev}"
    try:
        as_if_clean.validate()
    except ValueError as e:
        return [
            (
                f"{where}: no command line can be shown — {e}, and what is already "
                f"applied is precisely what a dry run does not read"
            )
        ]
    if selector is not None:
        desc = as_if_clean.describe() or "clear this selector"
        lines = [f"{where}: {selector.describe()} {desc}"]
    elif as_if_clean.is_empty():
        lines = [f"{where}: {single_command(impairer, placement.netdev, ScopedState.clean())}"]
    else:
        whole = ScopedState.whole_link(params=as_if_clean)
        lines = [f"{where}: {single_command(impairer, placement.netdev, whole)}"]
    if expire is not None:
        lines.append(f"{where}: launch an expire timer that clears it after {expire}s")
    return lines


_UNCHECKED_NO_TIMER = (
    "whether an expire timer is needed. This change starts none on a CLEAN netdev; where "
    "something else stays applied, a real run starts one, and refuses on a host without bash"
)

_UNCHECKED_MERGE = (
    "what is CURRENTLY applied to the netdev. A real run merges the given parameters over "
    "it per-param, so any command line above is the one a CLEAN netdev would get and "
    "nothing else — re-impairing a link that already carries an impairment produces a "
    "different command"
)


def _plan_impair(
    lab: Any,
    link: Link,
    directions: frozenset[FlowDirection],
    params: ImpairmentParams,
    *,
    expire: int | None,
    selector: Selector | None,
) -> DryRunPlan:
    """Preview :func:`impair_link` without contacting anything.

    Everything reachable here is pure — the placement resolution above, the
    per-host impairer lookup, the ``--port`` capability check, the
    ``daemon-launch`` refusal (it reads a DECLARED ``has_bash``), and every
    command-string builder. Each of those refusals is raised, not collected:
    they are the same refusals a real run makes, from the same data, so a dry
    run that swallowed them would be less faithful, not safer.

    Whether there is a timer at all is :func:`~otto.link.sitecore.wants_timer`'s
    answer, as in a real run, asked for the given parameters over a clean
    netdev. A change that only clears starts none, so it needs no bash.

    The ``--expire`` refusal is the one that MOVES. In a real run it fires from
    :func:`_launch_daemon`, after this placement's qdisc mutation has already
    been applied and verified, and is then rolled back. A dry run has no
    mutation to roll back, so it asks the question first — which is also the
    only order in which an operator previewing the command learns the answer.
    """
    would: list[str] = []
    unchecked: list[str] = []
    as_if_clean = params.merged_over(base=ImpairmentParams())
    if expire is not None and not wants_timer(as_if_clean, expire):
        expire = None
        unchecked.append(_UNCHECKED_NO_TIMER)
    plan = planned_placements(lab, link, directions)
    if plan is None:
        middlebox = lab_host(lab, link.impair or "")
        impairer = _impairer_for(middlebox)
        if selector is not None:
            _ensure_selector_capable(middlebox, impairer)
        if expire is not None:
            refuse_if_launch_wrapper_needs_bash(middlebox, attempted=_expire_refusal_context())
        unchecked.append(_inpath_unresolved(link))
        unchecked.append(_UNCHECKED_TIMERS_AND_VERIFY)
        return DryRunPlan(would, unchecked)
    unchecked.extend(unchecked_route(link, d) for d in plan.unnamed)
    for placement in route_placeholders(link, plan):
        host = lab_host(lab, placement.host_id)
        impairer = _impairer_for(host)
        if selector is not None:
            _ensure_selector_capable(host, impairer)
        if expire is not None:
            sentinel = timer_sentinel(link.id, placement.netdev, selector)
            refuse_if_launch_wrapper_needs_bash(host, attempted=_expire_refusal_context(sentinel))
        would.extend(_plan_one_placement(placement, impairer, as_if_clean, selector, expire))
    if selector is not None:
        unchecked.append(_UNCHECKED_BAND)
        unchecked.append(_UNCHECKED_COLLISION)
    unchecked.append(_UNCHECKED_MERGE)
    unchecked.append(_UNCHECKED_PROTECTION)
    unchecked.append(_UNCHECKED_FOREIGN)
    unchecked.append(_UNCHECKED_TIMERS_AND_VERIFY)
    return DryRunPlan(would, unchecked)


_UNCHECKED_ANYTHING_TO_CLEAR = (
    "whether any of these placements carries an impairment at all. A bare repair SKIPS a "
    "netdev that is already clean, so the clears above are conditional and the count a real "
    "run reports cannot be known here"
)

_UNCHECKED_TIMER_COUNT = (
    "how many expire timers are live. The count comes from a `ps` scan on each placement "
    "host, so a dry run reporting `timers cancelled 0` would be claiming a scan it never ran"
)

_UNCHECKED_REPAIR_REFUSALS = (
    "the refusals. A netdev that turns out to carry a foreign qdisc is REFUSED — this "
    "repair would fail rather than run, and only a device read decides that"
)


def _plan_repair(lab: Any, link: Link, *, selector: Selector | None) -> DryRunPlan:
    """Preview :func:`repair_link` without contacting anything.

    Every clear is conditional in a way an impair's is not: a bare repair skips
    a placement whose netdev is already clean, and a scoped repair skips a
    selector that is not present. So these lines say "only if", and the count
    the real command prints — ``cleared …, timers cancelled N`` — is exactly
    what a dry run has no way to produce.
    """
    would: list[str] = []
    unchecked: list[str] = []
    plan = planned_placements(lab, link, _BOTH, clearing=True)
    if plan is None:
        middlebox = lab_host(lab, link.impair or "")
        impairer = _impairer_for(middlebox)
        if selector is not None:
            _ensure_selector_capable(middlebox, impairer)
        unchecked.append(_inpath_unresolved(link))
        unchecked.append(_UNCHECKED_TIMER_COUNT)
        return DryRunPlan(would, unchecked)
    unchecked.extend(f"{d.value}: {why}" for d, why in plan.refused.items())
    unchecked.extend(unchecked_route(link, d) for d in plan.unnamed)
    for placement in route_placeholders(link, plan):
        host = lab_host(lab, placement.host_id)
        impairer = _impairer_for(host)
        where = f"{placement.host_id}/{placement.netdev}"
        if selector is None:
            would.append(
                f"{where}: {single_command(impairer, placement.netdev, ScopedState.clean())} "
                f"(only if the netdev carries otto impairment)"
            )
            would.append(f"{where}: cancel every live expire timer for this link")
        else:
            _ensure_selector_capable(host, impairer)
            would.append(
                f"{where}: clear {selector.describe()} (only if that selector is present; "
                f"clearing the last one deletes the scoped root)"
            )
            would.append(f"{where}: cancel {selector.describe()}'s own expire timer")
    if selector is not None:
        unchecked.append(_UNCHECKED_BAND)
    unchecked.append(_UNCHECKED_ANYTHING_TO_CLEAR)
    unchecked.append(_UNCHECKED_TIMER_COUNT)
    unchecked.append(_UNCHECKED_REPAIR_REFUSALS)
    return DryRunPlan(would, unchecked)


async def impair_link(
    lab: "LabView",
    *,
    ident: str,
    params: ImpairmentParams,
    from_host: str | None = None,
    expire: int | None = None,
    selector: Selector | None = None,
) -> ImpairReport:
    """Impair link *ident* with *params* (merge-read-modify-replace, verified).

    *params* merges over each placement's CURRENTLY-applied state
    (:meth:`~otto.link.params.ImpairmentParams.merged_over`) — a bare re-impair layers onto
    what's already there, an explicit zero clears just that one param. Every
    placement's existing expire-timer is cancelled before the mutation runs;
    a fresh one is launched after a successful verify when *expire* is given
    and the change leaves something applied. A launch the host rejects fails
    the call (:class:`~otto.link.hostio.LinkCommandFailedError`).

    ``--from`` (*from_host*) narrows endpoint mode to the direction
    originating at that host; omitted, both directions are impaired. In-path
    links (``link.impair`` set) ignore endpoint selection and always place on
    the middlebox's facing interfaces.

    *selector* (``--port``) routes the mutation through the port-scoped path
    instead: *params* merges over just THAT selector's currently-applied
    state (not the whole netdev's), landing in its own prio band (assigned on
    first use, kept across re-impairs, capped at :data:`~otto.link.params.MAX_SELECTORS`
    per netdev) with its own u32 filters, one per port-prefix per (side, proto) slot
    it covers. Whole-link and port-scoped
    impairment are exclusive per netdev (spec §1): a bare impair against
    scoped state, or a scoped impair against whole-link state, is a loud
    :class:`ValueError` telling the operator to repair first. A host whose
    impairer doesn't declare :attr:`~otto.link.params.LinkImpairer.supports_selectors`
    is also a loud capability error — never a silent fallback to whole-link.
    Expire-timers follow the same split: a bare impair only ever cancels/launches
    v1 whole-link timers; a scoped impair only ever cancels/launches its OWN
    selector's per-selector (v2/v3) timer, leaving every other selector's
    timer (and any v1 timer, which scoped state can't have anyway) untouched.
    A selector that overlaps an existing one on a placement without strictly
    nesting is a loud :class:`ValueError` naming both (see
    :func:`~otto.link.params.collides`), raised before that placement is
    touched.

    An *expire* that needs a timer on a host declaring ``has_bash=False`` is REFUSED with
    :class:`~otto.host.errors.UnsupportedOnUserlandError` (the ``daemon-launch``
    gap — see :func:`~otto.host.daemon.refuse_if_launch_wrapper_needs_bash`),
    and the refusal takes the no-half-impairments path below, so the link is
    left as it was found. An impair with NO *expire*, or one that leaves
    nothing applied, works on the same host: only the timer needs bash.

    No half-impairments: if any placement fails mid-way (mutation doesn't
    verify, host unreachable, a rejected timer launch, etc.), every
    placement touched in this call — INCLUDING the one that just failed — is
    put back to its PRIOR state before the error propagates, as far as its
    host still accepts the commands.

    Under ``--dry-run`` nothing below the short-circuit runs: the report comes
    back with :attr:`~ImpairReport.applied` empty and
    :attr:`~ImpairReport.plan` set. The short-circuit sits ABOVE
    ``_resolve_placements`` — above the read backstop in ``_exec``, which would
    otherwise raise — because the preview needs this call's whole intent and a
    command string does not carry it.
    """
    link = find_link(lab=lab, ident=ident)
    _ensure_endpoints_are_loaded(lab, link)
    directions = resolve_directions(link, from_host)
    if is_dry_run():
        return ImpairReport(
            link.id,
            plan=_plan_impair(lab, link, directions, params, expire=expire, selector=selector),
        )
    resolved = await _resolve_placements(lab, link, directions)

    # Every refusal of every placement is raised here, before the first host
    # changes and before any timer is cancelled.
    for placement in resolved.placements:
        host = lab_host(lab, placement.host_id)
        await ensure_site_allowed(
            host,
            _impairer_for(host),
            site_of(placement),
            selector,
            resolved.protection[placement],
        )

    applied: list[AppliedPlacement] = []
    rollback_entries: list[_RollbackEntry] = []
    try:
        for placement in resolved.placements:
            host = lab_host(lab, placement.host_id)
            impairer = _impairer_for(host)
            owner = SiteOwner(link.id, link.name or link.id, placement.direction.value)
            protection = resolved.protection[placement]
            # The rollback entry is registered BEFORE anything is mutated: a
            # verify or timer failure on THIS placement must roll its own
            # just-applied mutation back too, not only the earlier placements'.
            record = await impair_site(
                host,
                impairer,
                site_of(placement),
                owner,
                params,
                selector=selector,
                expire=expire,
                on_prior=lambda prior, p=placement, h=host, i=impairer, g=protection: (
                    rollback_entries.append((p, h, i, prior, g))
                ),
                launch=_launch_timer,
                protection=protection,
                checked=True,
            )
            applied.append(
                AppliedPlacement(
                    placement, record.params, record.selector, exempt=list(record.exempt)
                )
            )
    except BaseException as exc:
        # BaseException, not Exception: a Ctrl+C (CancelledError) mid-impair
        # must trigger the same no-half-impairments restore. compensate()
        # shields the restore from a further interrupt (chaos spec: shielded
        # compensating actions), and holds the caught cancellation, so a
        # failing restore cannot replace it; any other error keeps its
        # precedence (a failing restore replaces it, as before).
        # Imported here, not at module scope: otto.lifecycle is only needed once
        # a compensating action actually runs, and a top-level import drags it
        # onto every CLI --help path (import-budget guard).
        from ..lifecycle import compensate, held_cancellation

        await compensate(
            _rollback(rollback_entries, selector=selector),
            what=f"link {link.id} rollback",
            held=held_cancellation(exc),
        )
        raise
    return ImpairReport(link.id, applied)


async def repair_link(
    lab: "LabView", *, ident: str, selector: Selector | None = None
) -> RepairReport:
    """Clear link *ident*'s impairment state and cancel its timers.

    Bare (``selector=None``): clears EVERYTHING per placement that has any
    otto state — whole-link or the entire scoped tree, each a single root
    delete — and cancels every v1 and per-selector (v2/v3) timer. With
    *selector*: clears just that selector (deleting the root when it is the
    last one) and cancels only its own per-selector (v2/v3) timer; a
    selector that isn't present clears nothing.

    Every clear is verified by a post-clear re-read: a clear that silently
    didn't take is a loud, host-named failure, never reported as ``cleared``.

    Under ``--dry-run`` this returns a plan and clears nothing — see
    :attr:`RepairReport.plan`. Before the short-circuit existed the synthetic
    reply parsed as a CLEAN netdev, so every placement took the
    ``state.kind == "clean"`` skip and the command reported
    ``cleared (nothing to clear), timers cancelled 0`` and exited 0 — three
    measurements, none of them taken.

    Placement resolution runs in ``clearing`` mode (see
    ``_resolve_placements``): a direction whose origin host is not marked
    ``netem_capable`` is dropped unasked, and a link with no such host left is
    refused with the sentence naming the field; a removal asks nothing about
    the traffic an interface protects, and a placement whose host this lab
    scope cannot resolve is filed in :attr:`RepairReport.unreachable` instead
    of aborting the call. A repair that cannot see one end must still clear
    the other — otherwise the end it CAN reach is stranded by the end it
    cannot.

    An end whose host declares no interface is cleared on the netdev its
    route names now, and only there. When the route names no netdev the end
    is filed in :attr:`RepairReport.unresolved`, and when its host does not
    answer the lookup, in :attr:`RepairReport.unreachable`; the other end is
    cleared either way. An impairment left on a netdev the route no longer
    names is not found here: ``otto link list`` reports it
    (:func:`unaccounted_sites`).
    """
    return await _repair_link(lab, find_link(lab=lab, ident=ident), selector=selector)


async def _repair_link(lab: "LabView", link: Link, *, selector: Selector | None) -> RepairReport:
    """Repair the selected edge without looking up a sibling with the same id."""
    directions = resolve_directions(link, None)
    if is_dry_run():
        return RepairReport(link.id, plan=_plan_repair(lab, link, selector=selector))
    resolved = await _resolve_placements(lab, link, directions, clearing=True)

    cleared: list[Placement] = []
    unreachable: list[str] = [
        f"{origin_end(link, d).host}: {why}" for d, why in resolved.unreachable.items()
    ]
    outside: list[Placement] = []
    failed: list[Exception] = []
    timers_cancelled = 0
    for placement in resolved.placements:
        try:
            host = lab_host(lab, placement.host_id)
        except ValueError as e:
            unreachable.append(f"{placement.host_id}/{placement.netdev}: {e}")
            outside.append(placement)
            continue
        owner = SiteOwner(link.id, link.name or link.id, placement.direction.value)
        try:
            impairer = _impairer_for(host)
            outcome = await clear_site(host, impairer, site_of(placement), owner, selector=selector)
        except Exception as e:  # noqa: BLE001 — each end is attempted; raised below
            failed.append(e)
            continue
        timers_cancelled += outcome.timers_cancelled
        if outcome.cleared:
            cleared.append(placement)
    if failed:
        raise _first_failure(failed)
    return RepairReport(
        link.id,
        cleared,
        timers_cancelled,
        unreachable=unreachable,
        outside=outside,
        unresolved=list(resolved.unresolved.values()),
        unresolved_hosts=frozenset(origin_end(link, d).host for d in resolved.unresolved),
    )


def _first_failure(failed: list[Exception]) -> Exception:
    """Return the error a repair raises after every end was attempted.

    One failure is raised as it came. Several raise the first one's type,
    its message followed by the others', so none is lost.
    """
    first = failed[0]
    if len(failed) == 1:
        return first
    others = "; ".join(str(e) for e in failed[1:])
    try:
        combined = type(first)(f"{first}; also: {others}")
    except TypeError:
        return first
    combined.__cause__ = first
    return combined


def _not_repaired(report: RepairReport) -> tuple[list[str], frozenset[str]]:
    """Return in-scope misses and the hosts a sweep can cover if all misses are unresolved."""
    outside = tuple(f"{p.host_id}/{p.netdev}: " for p in report.outside)
    missed = [u for u in report.unreachable if not (outside and u.startswith(outside))]
    return [*report.unresolved, *missed], frozenset() if missed else report.unresolved_hosts


def describe_out_of_scope(report: RepairReport) -> str:
    """Say what a sweep did on a link with an end outside the loaded lab."""
    names = ", ".join(f"{p.host_id}/{p.netdev}" for p in report.outside)
    verb = "is" if len(report.outside) == 1 else "are"
    return (
        f"{report.link_id}: cleared {len(report.cleared)} placement(s); "
        f"{names} {verb} outside the loaded lab"
    )


async def repair_all(*, lab: "LabView") -> RepairAllReport:
    """Repair every static link in *lab*; never raises.

    A link none of whose placement hosts is marked ``netem_capable`` is passed
    over before any host is contacted, and named nowhere: lab data says otto
    never impairs it, so there is nothing to decline. A link with one flagged
    end has that end cleared and the other left unasked.

    A link that structurally can't be impaired (:class:`ValueError`: a
    local link, a FOREIGN qdisc otto did not create) is SKIPPED and named: it
    was never impaired in the first place, so a sweep has nothing to do about
    it, but a sweep that declines a link must say so. A link whose repair
    fails for a live reason (:class:`RuntimeError`: host down, command
    failed) is collected into :attr:`~RepairAllReport.failures` instead of
    aborting the rest. So is a link with an end otto could not look at: an
    end whose route named no netdev, or whose host did not answer the route
    lookup. Its other end was cleared, but the link is not repaired. When no
    host failed to answer, its entry is also listed in
    :attr:`~RepairAllReport.unresolved_hosts`. A link with an end on a host this lab
    scope does not load has the ends it can see cleared and lands in
    :attr:`~RepairAllReport.out_of_scope`, named but not a failure.

    Under ``--dry-run`` each link's preview lands in
    :attr:`~RepairAllReport.planned` and NOT in
    :attr:`~RepairAllReport.repaired`, so the sweep's ``repaired N link(s)``
    count stays a count of links actually repaired. Structural refusals still
    fill :attr:`~RepairAllReport.skipped`, unchanged: they are decided from lab
    data and are as true under a dry run as under a real one — which is why
    :attr:`~RepairAllReport.dry_run` is read from the CONTEXT here rather than
    inferred from ``planned``: a lab whose links are all refused previews
    nothing, and a sweep that produced no output still has to be able to say it
    was a dry run.
    """
    report = RepairAllReport(dry_run=is_dry_run())
    for link in lab.static_links():
        if has_no_flagged_host(lab, link):
            # Lab data says otto never impairs this link's hosts: none is
            # contacted, and the link is not a decline (it is not impairable).
            continue
        try:
            outcome = await _repair_link(lab, link, selector=None)
        except ValueError as e:
            report.skipped.append(f"{link.id}: {e}")
        except RuntimeError as e:
            report.failures.append(f"{link.id}: {e}")
        else:
            missed, unresolved_hosts = _not_repaired(outcome)
            if missed:
                # An end otto could not look at is not repaired, whatever the
                # other end's outcome: a sweep that counted it would report
                # a clean lab over an impairment it never saw.
                failure = f"{link.id}: {'; '.join(missed)}"
                report.failures.append(failure)
                if unresolved_hosts:
                    report.unresolved_hosts[failure] = (
                        report.unresolved_hosts.get(failure, frozenset()) | unresolved_hosts
                    )
                continue
            if outcome.outside:
                # Not `repaired` (an end is still unexamined) and not `skipped`
                # (the sweep DID act here): its own bucket, named in the output.
                report.out_of_scope.append(outcome)
                continue
            bucket = report.planned if outcome.plan is not None else report.repaired
            bucket.append(outcome)
    return report


async def read_link_state(
    lab: Any, link: Link, *, lookups: dict[str, str | None] | None = None
) -> LinkState:
    """Read one link's impairment state (what :func:`read_link_states` reads per link).

    Structural refusals, unreachable hosts and failed reads are reported as
    flags/messages, never raised (spec §9 — ``list`` never dies). The last
    two are separate fields because they send the operator to different
    places: :attr:`LinkState.unreachable` means the host never answered,
    :attr:`LinkState.read_errors` means it answered and the read failed.

    "Never dies" is why the read arms end at bare ``RuntimeError`` rather
    than at this module's two classes. The host stack underneath still
    raises ``RuntimeError``s that are not this module's two classes and that
    no rule in ``.ast-grep/rules/`` covers — a dead session
    (``host/session.py``), a declared container that is not running
    (``ContainerNotRunningError``, ``host/errors.py``), an unresolvable hop
    (``host/remote_host.py``) — and this function is the last place that can
    catch them: ``read_link_states`` promises never to raise per link, and
    ``otto link list`` has no ``try`` of its own.

    The structural question is ASKED first rather than only inferred from the
    ValueError it would raise, so the row says why in one sentence. The
    ``except ValueError`` below still stands: an in-path placement is not
    structural, and only a scan of the middlebox can find it. A read never
    asks what an interface must keep unimpaired; the guard a tree holds is
    read off the tree.

    An end whose host declares no interface is read on the netdev its route
    names now (*lookups* holds the answers this listing already read). An
    end the route cannot place is not a refusal: the link stays impairable,
    the other end is read, and that direction is unknown, with the reason in
    :attr:`LinkState.unresolved`.

    ``_BOTH`` is spelled out rather than left to the predicate's default —
    same value, but the directions are what make the answer true: the
    predicate refuses PER DIRECTION, and ``list`` reads both.

    UNDER ``--dry-run`` THIS FUNCTION HAS NO SHORT-CIRCUIT OF ITS OWN, on
    purpose. :func:`impair_link` and :func:`repair_link` need one because they
    have a plan to build; ``list`` has none — reading IS its job — so the
    honest answer is whatever the read attempt produces, and the backstop in
    ``_exec`` produces exactly it. The structural refusal above is still
    answered first (it is pure, and it is real information a dry run CAN
    give); everything after it raises :class:`~otto.link.hostio.LinkNotMeasuredError` from the
    first read, and the arm below turns that into
    :attr:`LinkState.not_measured`. Routing it this way rather than adding a
    second ``is_dry_run()`` here is what keeps that arm LIVE — a hand-written
    short-circuit would make it a branch nothing ever takes.
    """
    refusal = impairment_refusal(lab=lab, link=link, directions=_BOTH)
    if refusal is not None:
        return LinkState(link, {}, impairable=False, refusal=refusal)
    try:
        resolved = await _resolve_placements(lab, link, _BOTH, protect=False, lookups=lookups)
        by_direction: dict[FlowDirection, DirectionState | None] = {}
        unreachable = bool(resolved.unreachable)
        read_errors: dict[FlowDirection, str] = {}
        for direction in resolved.unreachable:
            by_direction[direction] = None
        for placement in resolved.placements:
            host = lab_host(lab, placement.host_id)
            impairer = _impairer_for(host)
            try:
                state = await read_site(host, impairer, site_of(placement))
                by_direction[placement.direction] = DirectionState(
                    whole=state.whole,
                    scoped={sel: params for sel, (_band, params) in state.selectors.items()},
                    foreign=state.kind == "foreign",
                    exempt=exempt_of(state),
                    placement=placement,
                )
            except LinkNotMeasuredError:
                # Under a dry run an endpoint link's placements resolve from
                # lab data alone, so the first read of the loop is where the
                # backstop fires. Without this line the wide arm below would
                # file that raise as a read failure — `!` cells and "host
                # reachable, read command failed", both false, and precisely
                # the operator misdirection `not_measured` exists to prevent.
                #
                # `raise`, not a second `LinkState(...)`: the mapping from this
                # error to `not_measured` keeps ONE home, the outer arm.
                raise
            except LinkHostUnreachableError:
                unreachable = True
                by_direction[placement.direction] = None
            except LinkCommandFailedError as e:
                # The host ANSWERED. Reporting this as unreachable — which is
                # what one shared `except RuntimeError` did — points the
                # operator at the network when the fault is the host's own tc
                # (missing, wrong version, unprivileged).
                read_errors.setdefault(placement.direction, str(e))
                by_direction[placement.direction] = None
            except RuntimeError as e:
                # Deliberately WIDE, and it must stay that way: the arm above
                # covers what THIS module raises, but the host stack below it
                # raises unnamed RuntimeErrors no rule scopes (dead session,
                # container not running, unresolvable hop). Narrowing here let
                # those escape `read_link_states`, which promises never to
                # raise per link. Filed as a read failure rather than as
                # unreachable: whether the host answered is exactly what such
                # an error does NOT tell us, and the cell that claims less is
                # the safer wrong answer.
                read_errors.setdefault(placement.direction, str(e))
                by_direction[placement.direction] = None
        return LinkState(
            link,
            by_direction,
            impairable=True,
            unreachable=unreachable,
            read_errors=read_errors,
            unresolved=dict(resolved.unresolved),
        )
    except ValueError as e:
        # A refusal only a scan can find: an in-path link's placements are
        # derived from the middlebox's live address table.
        return LinkState(link, {}, impairable=False, refusal=str(e), unreachable=False)
    except LinkNotMeasuredError:
        # Nothing was asked. NOT `unreachable` (no host was contacted to fail
        # to answer) and NOT `read_errors` (no host answered), for the reason
        # those two are themselves separate — see LinkState.not_measured.
        # `impairable` stays True because the structural predicate above said
        # so and that answer needed no device.
        return LinkState(link, {}, impairable=True, not_measured=True)
    except LinkHostUnreachableError:
        return LinkState(link, {}, impairable=True, unreachable=True)
    except RuntimeError as e:
        # Placement resolution failed, so NEITHER direction has a shape —
        # both keys get the same message and the CLI dedupes when printing.
        # Same two cases as the per-placement arms, one level up:
        # LinkCommandFailedError (a reachable host whose `ip addr` failed is
        # not an unreachable host) and any bare RuntimeError the host stack
        # raised on the way (see this function's docstring).
        return LinkState(link, {}, impairable=True, read_errors=dict.fromkeys(_BOTH, str(e)))


async def read_link_states(lab: "LabView") -> list[LinkState]:
    """Read the current impairment state of every static link.

    This is the ``list``/GUI-overlay feed.

    Reads only (``exec``, no sudo); never raises per-link, so one bad host
    can't hide the rest of the fleet's state from a caller like ``otto link
    list`` or a topology overlay.
    """
    lookups: dict[str, str | None] = {}
    return [await read_link_state(lab, link, lookups=lookups) for link in lab.static_links()]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class UnaccountedSite:
    """A tree of otto's on a netdev no link's placement accounts for."""

    host_id: str
    netdev: str
    kind: str
    """The tree's kind as read, ``whole`` or ``scoped``, or ``clean`` for a guard left alone.

    ``unread`` when the host could not be fully read, so a tree may be missing.
    Then *netdev* names what was not read, or is empty when no netdev was."""
    may_belong_to: list[str] = dc_field(default_factory=list)
    """The links with an end on this host that otto could not place, which may own the tree."""
    clear_command: str = dc_field(default="", compare=False)
    """The command that removes the tree, as the host's impairer spells it."""
    reason: str = dc_field(default="", compare=False)
    """Why the host could not be fully read, for an ``unread`` item."""

    def describe(self) -> str:
        """Return the line ``otto link list`` prints for this site."""
        if self.kind == UNREAD:
            what = f" ({self.netdev})" if self.netdev else ""
            return (
                f"{self.host_id} could not be fully read for impairments no link "
                f"places{what}: {self.reason}"
            )
        owner = (
            "no link places there"
            if not self.may_belong_to
            else "may belong to "
            + ", ".join(f"'{link_id}'" for link_id in self.may_belong_to)
            + ", whose route otto could not resolve"
        )
        return (
            f"{self.host_id}/{self.netdev} holds an impairment of otto's that {owner}: "
            f"clear it with 'sudo {self.clear_command}' on {self.host_id}, "
            "or declare interfaces on the link's hosts"
        )


UNREAD = "unread"
"""The kind of an :class:`UnaccountedSite` saying a host could not be fully read."""


def _is_ottos_tree(state: ScopedState) -> bool:
    """Whether *state* is a tree otto wrote, recognisable on its own.

    A whole root with otto's handle, otto's scoped layout, or a guarded root
    left with no impairment. Never a legacy unmarked root, never foreign.
    """
    if state.kind == "whole":
        return not state.legacy
    if state.kind == "scoped":
        return True
    return state.kind == "clean" and state.guard is not None


@final
@dataclass(slots=True)
class _HostClaims:
    """What the lab's links say about one host: the netdevs placed there, and who is unsure."""

    netdevs: set[str] = dc_field(default_factory=set)
    unsure: list[str] = dc_field(default_factory=list)


def _routed_hosts(states: list[LinkState]) -> set[str]:
    """Return the hosts with an end placed by route, or one no route could place."""
    hosts: set[str] = set()
    for state in states:
        for dstate in state.by_direction.values():
            if dstate is not None and dstate.placement is not None and dstate.placement.resolved:
                hosts.add(dstate.placement.host_id)
        for direction in state.unresolved:
            hosts.add(origin_end(state.link, direction).host)
    return hosts


def _unsure(claims: dict[str, _HostClaims], host_id: str, link_id: str) -> None:
    claim = claims.setdefault(host_id, _HostClaims())
    if link_id not in claim.unsure:
        claim.unsure.append(link_id)


async def _claims(
    lab: Any, states: list[LinkState], hosts: set[str], lookups: dict[str, str | None]
) -> dict[str, _HostClaims]:
    """Return, per host in *hosts*, the netdevs the lab's links place there.

    A link the listing read in full gives the placements it read. Any other
    (refused for one unflagged end, or partly unread) is placed again
    through the clearing resolution a repair uses, so a named end, an
    in-path middlebox and a routed end all count. An end that cannot be
    placed makes its link a possible owner.
    """
    claims: dict[str, _HostClaims] = {h: _HostClaims() for h in hosts}
    for state in states:
        link = state.link
        if not set(placement_host_ids(link, _BOTH)) & hosts:
            continue
        read = [d for d in state.by_direction.values() if d is not None and d.placement]
        if state.impairable and len(read) == len(_BOTH) and not state.unresolved:
            placements = [d.placement for d in read if d.placement is not None]
        else:
            try:
                resolved = await _resolve_placements(
                    lab, link, _BOTH, clearing=True, lookups=lookups
                )
            except ValueError:
                continue  # never impaired by otto: a local link, or no flagged host
            except RuntimeError:
                for host_id in placement_host_ids(link, _BOTH):
                    _unsure(claims, host_id, link.id)
                continue
            placements = resolved.placements
            for direction in [*resolved.unresolved, *resolved.unreachable]:
                _unsure(claims, origin_end(link, direction).host, link.id)
        for placement in placements:
            claims.setdefault(placement.host_id, _HostClaims()).netdevs.add(placement.netdev)
    return claims


async def unaccounted_sites(lab: Any, states: list[LinkState]) -> list[UnaccountedSite]:
    """Return otto's trees that no link places, on hosts with an end placed by route.

    An end whose host declares no interface is placed where its route points
    at the moment, so a route that moved since ``impair`` leaves a tree that
    ``repair`` no longer finds. This finds it, to report it, never to clear
    it. Only a ``netem_capable`` host with such an end is read: its netdevs
    (``ip -o link show``), then each netdev no link of the lab places there.
    A lab whose ends all name their interfaces is sent nothing, and a dry
    run reads nothing. A read that fails does not hide the rest: the host
    gets an item of kind ``UNREAD`` saying what could not be read.
    """
    hosts = _routed_hosts(states)
    if not hosts or is_dry_run():
        return []
    claims = await _claims(lab, states, hosts, {})
    found: list[UnaccountedSite] = []
    for host_id in sorted(hosts):
        claim = claims[host_id]
        try:
            host = lab_host(lab, host_id)
        except ValueError:
            continue
        if not is_netem_capable(host):
            continue
        impairer = _impairer_for(host)
        if not (impairer.supports_selectors or impairer.supports_guard):
            continue  # its read cannot tell otto's mark from a legacy root
        try:
            netdevs = parse_ip_link((await _exec(host, LINK_SHOW_COMMAND)).output)
        except RuntimeError as e:
            found.append(UnaccountedSite(host_id=host_id, netdev="", kind=UNREAD, reason=str(e)))
            continue
        unread: dict[str, str] = {}
        for netdev in netdevs:
            if netdev in claim.netdevs or netdev == LOOPBACK_NETDEV:
                continue
            try:
                state = await read_site(host, impairer, Site(host_id, netdev))
            except RuntimeError as e:
                unread[netdev] = str(e)
                continue
            if _is_ottos_tree(state):
                found.append(
                    UnaccountedSite(
                        host_id=host_id,
                        netdev=netdev,
                        kind=state.kind,
                        may_belong_to=list(claim.unsure),
                        clear_command=single_command(impairer, netdev, ScopedState.clean()),
                    )
                )
        if unread:
            found.append(
                UnaccountedSite(
                    host_id=host_id,
                    netdev=", ".join(unread),
                    kind=UNREAD,
                    reason="; ".join(dict.fromkeys(unread.values())),
                )
            )
    return found
