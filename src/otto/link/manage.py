"""Link-level impair/repair/list orchestration — kernel qdisc state is the ONLY state.

This module resolves a link to its placements, hands the interfaces they land
on to the core that changes them, plans the dry run, builds the reports and
reads a link's state; it calls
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

import functools
from collections.abc import AsyncGenerator, Awaitable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from dataclasses import field as dc_field
from typing import TYPE_CHECKING, Any

from typing_extensions import final

from ..host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from ..host.daemon import refuse_if_launch_wrapper_needs_bash, short_launch_command
from ..host.exit_status import ran_to_its_end
from ..host.host import is_dry_run
from ..result import CommandResult
from .commands import single_command, timer_argv
from .host_reads import (
    SiteReading,
    is_for_a_sweep,
    is_ottos_tree,
    read_received,
    read_sent,
    unproven_effect,
)
from .hostio import IMPAIR_HOST_TIMEOUT as _IMPAIR_HOST_TIMEOUT  # noqa: F401 — re-bound for the modules and tests that import it from here
from .hostio import (
    VERIFY_FAILED,  # noqa: F401 — re-bound for the modules and tests that import it from here
    ImpairmentRefusedError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
    LinkNotMeasuredError,
)
from .hostio import exec_read as _exec  # noqa: F401 — re-bound for the tests that import it from here
from .hostio import root_run as _root_run
from .impairer import build_impairer
from .model import Link, Way
from .params import (
    ImpairmentParams,
    LinkImpairer,
    ScopedState,
    Selector,
)
from .placement import (
    ADDR_SHOW_COMMAND,
    BOTH_DIRECTIONS,
    EndpointPlan,
    FlowDirection,
    LinkInfo,
    LocalRole,
    Placement,
    ensure_not_local_link,
    far_end,
    impairment_refusal,
    inpath_placements,
    is_netem_capable,
    lab_host,
    link_ways,
    local_role,
    parse_ip_addr,
    placed_end,
    placement_host_ids,
    seen_from_placed,
    sending_ways,
)
from .protect import ProtectedTraffic, protected_now, protected_traffic
from .receive import (
    CommandRejectedError,
    HookKind,
    OwnDevice,
    names_by,
    own_devices,
    read_listing,
    site_named,
)
from .resolve import has_no_flagged_host, lab_endpoint_plan
from .roots import Ownership
from .route import (
    LOOPBACK_NETDEV,
    EndResolution,
    resolve_unnamed_end,
    route_get_command,
    route_target,
)
from .sentinel import timer_sentinel
from .site import Owner, Site, SiteOwner, SiteRecord, repair_line, site_of
from .sitecore import (
    ClearOutcome,
    SiteChange,
    cancel_all_timers,  # noqa: F401 — re-bound for the bed reap and tests that import it from here
    clear_site,
    discard_unused,
    ensure_ingress_capable,
    ensure_selector_capable,
    exempt_of,
    impair_sites,
    read_site,
    timer_tag,
    view_site,
    wants_timer,
    why_unused_stays,
)
from .target import has_timers
from .turns import turns_on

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
    command that errored, a clear that did not take. These set the exit code.

    An interface no link places is named as ``<host>/<netdev>`` in place of the
    link, and a host that could not be fully read for such ones by its id."""

    skipped: list[str] = dc_field(default_factory=list)
    """``"<link id>: <why>"`` per link otto DECLINED to touch, such as a local
    link or a foreign qdisc.

    An interface that otto left where no link places is named as
    ``<host>/<netdev>`` in place of the link, and a host that cannot list its
    devices by its id.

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

    interfaces: list[str] = dc_field(default_factory=list)
    """``"<host>/<netdev>"`` per interface the sweep cleared outside any link, with `` (in)``
    for what it receives: an impairment that carries otto's mark, and that no
    link places. One of what the interface sends is here only when the sweep's
    own delete ended it, and not when it expired just before."""

    skipped_sites: list[str] = dc_field(default_factory=list)
    """The entries of :attr:`skipped` that are about an interface or a host and not about a link.
    Their text cannot tell, because a link's id can be any text."""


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

    leftover: bool = False
    """``True`` when nothing is impaired here, and something otto made to impair what the
    interface receives is still there. ``repair`` removes it, unless :attr:`kept`."""

    kept: str = ""
    """Why ``repair`` cannot remove otto's device for what the interface receives, impaired
    or not, such as somebody else's part in the ingress hook. Empty when it can."""

    lost: str = ""
    """Why everything the interface receives is lost, when the device it is redirected to is
    down or gone. Empty when it is not lost."""

    unproven: str = ""
    """What is impaired on otto's device for what the interface receives, in words, when otto
    cannot tell whether any packet gets there. :attr:`whole` or :attr:`scoped` has it as well,
    and ``repair`` ends it. Empty when otto's own redirect leads there."""

    unsupported: bool = False
    """``True`` when this direction would be impaired where the interface receives it, and
    the host's impairer cannot do that."""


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

    resolved: "ResolvedPlacements | None" = dc_field(default=None, compare=False, repr=False)
    """Where each direction was placed for this read, or why it was not; ``None`` for a link
    that was refused before that. Whoever needs it again takes it from here,
    since a second route lookup may answer otherwise."""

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


def impairer_for(host: Any) -> LinkImpairer:
    """Resolve *host*'s pinned impairer (spec §5/§10 — the registry round-trip)."""
    name = getattr(host, "impairer", None)
    if not name:
        raise ImpairmentRefusedError(f"host {host.id!r} has no impairer support")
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
@dataclass(frozen=True, slots=True)
class Lookups:
    """What hosts have answered in one operation, so that none is asked twice."""

    routes: dict[str, str | None] = dc_field(default_factory=dict)
    """The answers of :func:`~otto.link.route.resolve_unnamed_end`."""

    links: dict[str, dict[str, LinkInfo] | Exception] = dc_field(default_factory=dict)
    """The devices of each host, or why it could not list them."""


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

    ways: Mapping[FlowDirection, Way] = dc_field(default_factory=sending_ways)
    """The :func:`~otto.link.placement.link_ways` of the link."""

    misnamed: dict[Placement, Exception] = dc_field(default_factory=dict)
    """Why the interface of a placement cannot be told by the name it has. Only for a
    clear and a read. A change raises instead."""

    links: Mapping[str, dict[str, LinkInfo] | Exception] = dc_field(default_factory=dict)
    """:attr:`Lookups.links`, as far as the hosts were asked."""

    def ensure_named(self, placement: Placement) -> None:
        """Raise what :attr:`misnamed` has for *placement*, if anything."""
        if placement in self.misnamed:
            raise self.misnamed[placement]

    def listed(self, host_id: str) -> dict[str, LinkInfo] | None:
        """Return the devices of the host *host_id*, or ``None`` when they are not known."""
        links = self.links.get(host_id)
        return links if isinstance(links, dict) else None


async def _resolve_placements(
    lab: Any,
    link: Link,
    directions: frozenset[FlowDirection],
    *,
    clearing: bool = False,
    protect: bool = True,
    complete: bool = False,
    lookups: Lookups | None = None,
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
    each host's address table. A placement gets its interface's own name from the
    list of devices that this read, and for a clear or a read from one of their
    own (:func:`~otto.link.receive.site_named`). Its refusal is not raised here: it travels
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
    *lookups* holds the route answers already read in this operation. *complete*
    is :func:`~otto.link.protect.observe_host`'s, for what is protected.
    """
    outputs: dict[str, str] = {}
    plan = lab_endpoint_plan(lab, link, directions, clearing=clearing)
    tolerant = clearing or not protect
    if plan is None:
        middlebox = lab_host(lab, link.impair or "")
        outputs[link.impair or ""] = await read_listing(middlebox, _ADDR_SHOW_COMMAND)
        table = parse_ip_addr(outputs[link.impair or ""])
        placed = ResolvedPlacements(
            placements=inpath_placements(link, link.impair or "", table, directions)
        )
    else:
        placed = await place_endpoints(lab, link, plan, tolerant=tolerant, lookups=lookups)
    if tolerant:
        return await _by_own_names(lab, placed, Lookups() if lookups is None else lookups)
    placements = placed.placements
    named: list[Placement] = []
    protection: dict[Placement, ProtectedTraffic] = {}
    judged: dict[tuple[str, str], ProtectedTraffic] = {}
    for placement in placements:
        key, host = (placement.host_id, placement.netdev), lab_host(lab, placement.host_id)
        if key not in judged:
            if placement.host_id not in outputs:
                outputs[placement.host_id] = await read_listing(host, _ADDR_SHOW_COMMAND)
            judged[key] = await protected_traffic(
                lab,
                host,
                placement.netdev,
                addr_output=outputs[placement.host_id],
                complete=complete,
            )
        here = _by_own_name(host, placement, judged[key].links)
        named.append(here)
        protection[here] = judged[key].for_way(placement.way)
    links = {host_id: judged[host_id, netdev].links for host_id, netdev in judged}
    return replace(placed, placements=named, protection=protection, links=links)


def _by_own_name(
    host: Any, placement: Placement, links: dict[str, LinkInfo] | Exception
) -> Placement:
    """Return *placement* by its interface's own name (:func:`~otto.link.receive.site_named`)."""
    listed, why = (None, links) if isinstance(links, Exception) else (links, "")
    site = site_named(host, placement.netdev, placement.way, listed, why=why)
    return replace(placement, netdev=site.netdev, _typed=site.typed)


async def _by_own_names(
    lab: Any, placed: ResolvedPlacements, lookups: Lookups
) -> ResolvedPlacements:
    """Return *placed* for a clear or a read, each placement by its interface's own name.

    One whose name does not tell is among :attr:`ResolvedPlacements.misnamed`, for its
    own end to fail. A host outside the loaded lab is not asked.
    """
    named: list[Placement] = []
    misnamed: dict[Placement, Exception] = {}
    for placement in placed.placements:
        here = placement
        try:
            host = lab_host(lab, placement.host_id)
        except ValueError:
            named.append(placement)
            continue
        try:
            await names_by(host, lookups.links)
            here = _by_own_name(host, placement, lookups.links[host.id])
        except LinkNotMeasuredError:
            raise
        except (RuntimeError, ValueError) as e:
            misnamed[placement] = e
        named.append(here)
    return replace(placed, placements=named, misnamed=misnamed, links=lookups.links)


_DIRECTION_ORDER = list(FlowDirection)


async def place_endpoints(
    lab: Any,
    link: Link,
    plan: EndpointPlan,
    *,
    tolerant: bool,
    lookups: Lookups | None = None,
) -> ResolvedPlacements:
    """Place *plan*'s named ends as given and each unnamed end on the netdev its route names.

    The one place an endpoint plan becomes placements, for every caller that
    may ask a host. Not *tolerant* (a change, or ``otto link check``): an end
    the route cannot place raises its refusal, and a host that does not
    answer raises. *tolerant* (a clear or a read): those ends are filed in
    :attr:`ResolvedPlacements.unresolved` and
    :attr:`ResolvedPlacements.unreachable`, and the other ends are placed. A
    dry run's backstop always propagates. Placements come back ``a->b`` first.

    Two directions placed on one end are one question, asked once, whatever
    its answer: that end's route to the other end.
    """
    if plan.refused and not tolerant:
        raise ValueError(next(iter(plan.refused.values())))
    placements = list(plan.placements)
    unresolved: dict[FlowDirection, str] = dict(plan.refused)
    unreachable: dict[FlowDirection, str] = {}
    asked: dict[FlowDirection, EndResolution | str] = {}
    for direction in plan.unnamed:
        way = plan.ways[direction]
        toward = seen_from_placed(direction, way)
        if toward not in asked:
            try:
                asked[toward] = await resolve_unnamed_end(
                    lab, link, toward, lookups=None if lookups is None else lookups.routes
                )
            except LinkNotMeasuredError:
                raise
            except (RuntimeError, ValueError) as e:
                if not tolerant:
                    raise
                asked[toward] = str(e)
        end = asked[toward]
        if isinstance(end, str):
            unreachable[direction] = end
            continue
        if end.netdev is None:
            if not tolerant:
                raise ValueError(end.refusal)
            unresolved[direction] = end.refusal or ""
            continue
        host_id = placed_end(link, direction, way).host
        placements.append(Placement(host_id, end.netdev, direction, resolved=True, way=way))
    placements.sort(key=lambda p: _DIRECTION_ORDER.index(p.direction))
    return ResolvedPlacements(
        placements=placements, unresolved=unresolved, unreachable=unreachable, ways=plan.ways
    )


_REPAIR_THE_LINK = "repair the link"
"""What a user does in place of a link's expire timer."""


def _expire_refusal_context(sentinel: str | None, *, instead: str) -> str:
    """Build the ``attempted=`` text for the ``daemon-launch`` refusal — ONE home.

    Two callers ask :func:`~otto.host.daemon.refuse_if_launch_wrapper_needs_bash`
    the same question and must get the same sentence back:
    :func:`_launch_daemon`, at the moment of the real launch, and
    :func:`ensure_can_launch`, which asks UP FRONT because a dry run has nothing to
    roll back and an operator asking "what would this do" is owed "it would be
    refused" before any of the rest.

    *sentinel* is ``None`` only for the in-path planner, which has no netdev to
    build one from (:func:`planned_placements` explains why) and so cannot
    name the tag without inventing it.

    *instead* says what the user does in place of the timer.
    """
    tag = f" tagged {sentinel!r}" if sentinel is not None else ""
    return (
        f"an expire-timer daemon{tag}, which otto launches through "
        f"`bash -c 'exec -a …'`. Impair without `--expire` and {instead} when "
        f"you are done — the impairment itself needs no bash, only the timer does"
    )


async def _launch_daemon(
    host: Any, sentinel: str, argv: list[str], *, instead: str = _REPAIR_THE_LINK
) -> "TimerLaunch":
    """Launch one sentinel-tagged daemon on *host*, refusing what it cannot run.

    THE ONLY PLACE ``otto.link`` reaches
    :func:`~otto.host.daemon.short_launch_command`. Both expire-timer flavours (v1
    whole-link, v2 per-selector) funnel through here so the ``daemon-launch``
    refusal cannot be bypassed by adding a third launch:
    :func:`~otto.host.daemon.short_launch_command` takes no host and so cannot check
    for itself.

    THE REFUSAL FIRES HERE, not at the top of :func:`impair_link`, and the cost
    of that is real and worth stating: this call's own qdisc mutation has
    already been applied and verified by the time we get here, so the refusal
    propagates into ``impair_link``'s no-half-impairments handler and the
    mutation is rolled back. What it buys is a refusal that names the missing
    bash and the option to drop, in place of the shell's ``bash: not found``.

    A launch the host rejects is returned, not raised:
    :func:`~otto.link.hostio.root_run` does not raise on a non-ok result, so
    each caller judges it. ``impair`` makes it an error
    (:func:`launch_timer`) and then looks for the timer's process; ``otto
    link check`` waits, reads the tree and judges whether the timer cleared it.

    A ``--dry-run`` asks the same guard the same question from
    :func:`ensure_can_launch`, before anything else, and never arrives here. That
    is a SECOND caller of the guard and not a second path to the gapped
    surface: it launches nothing. The call stays spelled out here rather than
    behind a shared wrapper because the ``daemon-launch`` record's
    ``GapPath(site="otto.link.manage._launch_daemon", checked_by=…)`` is pinned
    by an AST scan of THIS function for THAT name
    (``tests/unit/host/test_gap_registry.py::…::test_the_site_calls_the_guard_it_names``);
    only the message is shared, via :func:`_expire_refusal_context`.
    """
    refuse_if_launch_wrapper_needs_bash(
        host, attempted=_expire_refusal_context(sentinel, instead=instead)
    )
    command = short_launch_command(sentinel, argv)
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
    sentinel = timer_sentinel(link_id, netdev, None)
    return await _launch_daemon(host, sentinel, timer_argv(clear_command, expire))


async def launch_timer(
    host: Any, sentinel: str, argv: list[str], *, instead: str = _REPAIR_THE_LINK
) -> TimerLaunch:
    """Launch an impairment's expire timer; raise when the host reports a failed launch.

    Without its timer the impairment would never clear, so the error takes
    :func:`impair_link`'s undo. An accepted launch is not proof that the timer
    runs, since the launch wrapper reports success once bash runs it:
    :func:`~otto.link.sitecore.impair_site` looks for the timer itself.

    *instead* is what a refusal tells the user to do on a host that cannot run a timer.

    Raises:
        LinkCommandFailedError: the host rejected the launch.
        LinkHostUnreachableError: the launch was sent and its answer was
            lost, so the timer may have started.
    """
    launch = await _launch_daemon(host, sentinel, argv, instead=instead)
    if not launch.result.is_ok:
        result = launch.result
        said = result.msg or result.output or f"the launch exited with code {result.retcode}"
        if not ran_to_its_end(result):
            raise LinkHostUnreachableError(
                f"host {host.id!r} did not say whether the expire timer started: {said}"
            )
        raise LinkCommandFailedError(f"the expire timer did not start on {host.id}: {said}")
    return launch


def _by_site(resolved: ResolvedPlacements) -> dict[Site, list[Placement]]:
    """Group the placements of *resolved* by the interface they land on, in the order they came.

    Both directions of a link can place on one interface, which holds one
    tree: it is changed once, and reported for each of them.
    """
    grouped: dict[Site, list[Placement]] = {}
    for placement in resolved.placements:
        site = site_of(placement, resolved.listed(placement.host_id))
        grouped.setdefault(site, []).append(placement)
    return grouped


####################
#  --dry-run planning: what lab data and the given arguments alone can say
####################


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class PreviewWords:
    """What a dry run calls the things it speaks of, for a link or for one host."""

    place: str
    """What is impaired."""

    whole: str
    """An impairment of all ports."""

    again: str
    """What is impaired a second time."""

    hosts: str
    """Where a change looks at the processes."""

    counted: str
    """Where a repair counts the timers."""

    strange: str
    """A root qdisc that is never touched."""

    refusals: str
    """What a repair of a named one does about such a root."""

    guarded: bool = True
    """Otto keeps the traffic unimpaired that it needs itself."""


LINK_WORDS = PreviewWords(
    place="placement",
    whole="whole-link",
    again="a link",
    hosts="each host",
    counted="each placement host",
    strange="a foreign qdisc otto did not create",
    refusals=(
        "the refusals. A netdev that turns out to carry a foreign qdisc is REFUSED — this "
        "repair would fail rather than run, and only a device read decides that"
    ),
)
HOST_WORDS = PreviewWords(
    place="interface",
    whole="whole-interface",
    again="an interface",
    hosts="the host",
    counted="the host",
    strange="a qdisc without otto's mark",
    refusals=(
        "the refusals. Where the interface has a qdisc without otto's mark, the repair is REFUSED, "
        "and it ends with an error. That is decided for each direction, so the other direction is "
        "still repaired if you asked for both"
    ),
)

CONTAINER_WORDS = replace(HOST_WORDS, guarded=False)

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


_UNCHECKED_RECEIVE = (
    "whether the host can impair what it receives (the ifb device, the ingress qdisc and the "
    "mirred action, and sudo for `ip link`), and whether the interface already has an ingress "
    "hook. A real run tries the first on a device of its own and refuses a hook otto did not "
    "create, both before it changes anything"
)

_UNCHECKED_NO_TIMER = (
    "whether an expire timer is needed. This change starts none on a CLEAN netdev; where "
    "something else stays applied, a real run starts one, and refuses on a host without bash"
)


def unchecked_of_impair(
    words: PreviewWords, selector: Selector | None, *, received: bool, timers: bool = True
) -> list[str]:
    """Say what a real impair decides from the host alone; *received* when it impairs that too.

    The command lines a dry run shows are the plain ones, because the guard
    cannot be known without the host's session, addresses and routes. *timers* is
    :func:`~otto.link.target.has_timers`'s answer: without timers, none is looked for.
    """
    protection = (
        f"which traffic each {words.place} must keep unimpaired. On an interface otto depends on "
        "(its own session, or the path to a host behind this one) a real run builds a guarded "
        "tree instead of the command shown: a prio root whose first band carries otto's login "
        "port, ARP, DHCP, ICMP destination-unreachable and IPv4 packets with options unimpaired, "
        "and the impairment on the band behind it. That, and the refusals it can bring (an IPv6 "
        "session, an unknown port, a lower device of such an interface, an impairer without a "
        "guard, a queue length of 0), are read off the host"
    )
    shape = (
        f"the netdev's current SHAPE, which carries two more refusals — {words.strange} is never "
        f"touched, and {words.whole} and port-scoped impairment never mix on one "
        "netdev. Both are read off the device, so either could turn this call into a refusal"
    )
    merge = (
        "what is CURRENTLY applied to the netdev. A real run merges the given parameters over "
        "it per-param, so any command line above is the one a CLEAN netdev would get and "
        f"nothing else — re-impairing {words.again} that already carries an impairment produces a "
        "different command"
    )
    return [
        *([_UNCHECKED_BAND, _UNCHECKED_COLLISION] if selector is not None else []),
        *([_UNCHECKED_RECEIVE] if received else []),
        merge,
        *([protection] if words.guarded else []),
        shape,
        unchecked_timers_and_verify(words, timers=timers),
    ]


def unchecked_timers_and_verify(words: PreviewWords, *, timers: bool = True) -> str:
    """Say what a real impair does about earlier timers, where there are any, and at its end."""
    if not timers:
        return (
            "the post-apply verify (a real run re-reads the netdev and fails loudly, putting "
            "everything back, if the impairment did not take)"
        )
    return (
        f"live expire timers (a real run scans `ps` on {words.hosts}, pauses the ones that would "
        "clear what this call changes, and discards them once every change is verified) and the "
        "post-apply verify (a real run re-reads the netdev and fails loudly, putting everything "
        "back and letting those timers run on, if the impairment did not take)"
    )


def unchecked_of_repair(
    words: PreviewWords,
    selector: Selector | None,
    *,
    refusals: str | None = None,
    timers: bool = True,
) -> list[str]:
    """Say what a real repair decides from the host alone.

    *refusals* is for a repair that finds its interfaces by itself; ``None`` = the one of *words*.
    Without *timers* (:func:`~otto.link.target.has_timers`) none is counted.
    """
    anything = (
        f"whether any of these {words.place}s carries an impairment at all. A bare repair SKIPS a "
        "netdev that is already clean, so the clears above are conditional and the count a real "
        "run reports cannot be known here"
    )
    return [
        *([_UNCHECKED_BAND] if selector is not None else []),
        anything,
        *([unchecked_timer_count(words)] if timers else []),
        refusals or words.refusals,
    ]


def unchecked_timer_count(words: PreviewWords) -> str:
    """Say why a dry run counts no timers."""
    return (
        f"how many expire timers are live. The count comes from a `ps` scan on {words.counted}, "
        "so a dry run reporting `timers cancelled 0` would be claiming a scan it never ran"
    )


@final
@dataclass(frozen=True, slots=True)
class PreviewedRequest:
    """What an impair asks for, as far as a dry run knows without reading an interface."""

    as_if_clean: ImpairmentParams
    """The given parameters merged over an EMPTY base, which is what makes ``--delay 0`` plan a
    ``tc qdisc del`` instead of a nonsense ``netem delay 0ms``: merging is where an explicit zero
    becomes "clear this one param" (:meth:`~otto.link.params.ImpairmentParams.merged_over`)."""

    expire: int | None
    """When a timer clears it; ``None`` when none would be started."""

    unchecked: tuple[str, ...]
    """What of this only the interface can say."""


def preview_request(params: ImpairmentParams, expire: int | None) -> PreviewedRequest:
    """Return what *params* and *expire* ask of a clean interface.

    Whether there is a timer at all is :func:`~otto.link.sitecore.wants_timer`'s
    answer, as in a real run. A change that only clears starts none, so it needs
    no bash.
    """
    as_if_clean = params.merged_over(base=ImpairmentParams())
    if expire is None or wants_timer(as_if_clean, expire):
        return PreviewedRequest(as_if_clean, expire, ())
    return PreviewedRequest(as_if_clean, None, (_UNCHECKED_NO_TIMER,))


def ensure_capable(
    host: Any, impairer: LinkImpairer, selector: Selector | None, owners: Mapping[Site, Owner]
) -> None:
    """Run every refusal of an impair that *impairer*'s class decides, for the site of each owner.

    A link through a middlebox has no site yet, and is asked for the selector alone.
    """
    if selector is not None:
        ensure_selector_capable(host, impairer)
    for site, owner in owners.items():
        ensure_ingress_capable(host, impairer, site, owner)


def ensure_expiry_kept(host: Any, expire: int | None, *, instead: str) -> None:
    """Refuse an *expire* for an impairment of *host*, before anything is sent to any host.

    That is when the class of the host leaves no expire timer running
    (:func:`~otto.link.target.has_timers`). The words are about the host, whatever its kind,
    and *instead* is what the user does in place of the expiry, scoped to what was asked.

    Raises:
        ImpairmentRefusedError: *expire* is given and *host* keeps no expire timer.
    """
    if expire is None or has_timers(host):
        return
    raise ImpairmentRefusedError(
        f"refusing an expiry on {host.id}: {host.id} keeps no expire timer. {instead}"
    )


def ensure_can_launch(host: Any, sentinel: str | None, *, instead: str) -> None:
    """Refuse a timer on a *host* that is known to have no bash, for a dry run.

    A real run is refused at the launch, once the interface has shown that
    there is something to time, and its change is rolled back. A dry run has no
    mutation to roll back, so it asks the question first — which is also the
    only order in which an operator previewing the command learns the answer.
    """
    attempted = _expire_refusal_context(sentinel, instead=instead)
    refuse_if_launch_wrapper_needs_bash(host, attempted=attempted)


def _planned_device(site: Site) -> str:
    """Return the device *site*'s tree goes on, as a dry run names it."""
    return IFB_DEVICE if site.way is Way.IN else site.netdev


def _planned_redirect_removal(site: Site) -> str:
    """Return what a dry run says of the redirect and the device a clear takes away."""
    return (
        f"remove the redirect from {site.netdev} and the ifb device "
        "(only when nothing impaired is left there)"
    )


_ONLY_IF_IMPAIRED = "(only if the netdev carries otto impairment)"
"""Says of a planned clear that a real run sends it only where there is something to clear."""


def preview_impair(
    site: Site,
    label: str,
    impairer: LinkImpairer,
    asked: PreviewedRequest,
    selector: Selector | None,
) -> list[str]:
    """Render the ``would`` lines for one *site*, called *label*, from the request alone.

    A coupling failure is reported, not raised.
    :meth:`~otto.link.params.ImpairmentParams.validate` documents itself as
    evaluated AFTER the merge — ``--jitter`` may be joining a delay applied by
    an earlier call — so a dry run must not turn "cannot be shown" into a
    refusal a real run would not make. It also must not render the command
    anyway: ``describe()`` drops a jitter with no delay, so the line would come
    out as a truncated ``tc qdisc replace … netem`` that no run emits.
    """
    device, received = _planned_device(site), site.way is Way.IN
    try:
        asked.as_if_clean.validate()
    except ValueError as e:
        return [
            (
                f"{label}: no command line can be shown — {e}, and what is already "
                f"applied is precisely what a dry run does not read"
            )
        ]
    clears = asked.as_if_clean.is_empty()
    if selector is not None:
        desc = asked.as_if_clean.describe() or "clear this selector"
        lines = [f"{label}: {selector.describe()} {desc}"]
    elif clears:
        clear = single_command(impairer, device, ScopedState.clean())
        lines = [f"{label}: {clear} {_ONLY_IF_IMPAIRED}"]
    else:
        whole = ScopedState.whole_link(params=asked.as_if_clean)
        lines = [f"{label}: {single_command(impairer, device, whole)}"]
    if received and clears:
        lines.append(f"{label}: {_planned_redirect_removal(site)}")
    elif received:
        lines = [
            f"{label}: create an ifb device for {site.netdev}",
            *lines,
            f"{label}: redirect what {site.host_id} receives on {site.netdev} to it",
        ]
    if asked.expire is not None:
        lines.append(f"{label}: launch an expire timer that clears it after {asked.expire}s")
    return lines


def preview_repair(
    site: Site,
    label: str,
    impairer: LinkImpairer,
    selector: Selector | None,
    *,
    timers_of: str | None = "of this interface",
) -> list[str]:
    """Render the ``would`` lines for the repair of one *site*, called *label*.

    *timers_of* says which timers end with everything on it; ``None`` where none is kept.

    Every clear is conditional in a way an impair's is not: a bare repair skips
    an interface that is already clean, and a scoped repair skips a selector
    that is not present. So these lines say "only if".
    """
    if selector is None:
        clear = single_command(impairer, _planned_device(site), ScopedState.clean())
        lines = [f"{label}: {clear} {_ONLY_IF_IMPAIRED}"]
        timers = f"cancel every live expire timer {timers_of}"
    else:
        lines = [
            (
                f"{label}: clear {selector.describe()} (only if that selector is present; "
                f"clearing the last one deletes the scoped root)"
            )
        ]
        timers = f"cancel {selector.describe()}'s own expire timer"
    if site.way is Way.IN:
        lines.append(f"{label}: {_planned_redirect_removal(site)}")
    return lines if timers_of is None else [*lines, f"{label}: {timers}"]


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
            refusal = route_target(link, seen_from_placed(direction, plan.ways[direction])).refusal
            if refusal is not None:
                raise ValueError(refusal)
    return plan


ROUTE_NETDEV = "<route netdev>"
"""What a dry run shows in place of a netdev the route would name."""


def unchecked_route(link: Link, direction: FlowDirection, way: Way) -> str:
    """Return the plan line saying an unnamed end's interface was not checked."""
    toward = seen_from_placed(direction, way)
    destination = route_target(link, toward).destination
    asked = destination or f"<the address of {far_end(link, toward).host}>"
    return (
        f"{direction.value} on {placed_end(link, direction, way).host}{way.mark}: "
        f"interface not checked: it is resolved from '{route_get_command(asked)}' on the host, "
        "which a dry run does not run"
    )


def _placement_hosts(lab: Any, link: Link, directions: frozenset[FlowDirection]) -> list[str]:
    """Return the hosts that an impair of *link* in *directions* changes, as the lab says them."""
    plan = planned_placements(lab, link, directions)
    if plan is None:
        return [link.impair or ""]
    return list(dict.fromkeys(p.host_id for p in route_placeholders(link, plan)))


def route_placeholders(link: Link, plan: EndpointPlan) -> list[Placement]:
    """Return the plan's placements, each unnamed end on ``ROUTE_NETDEV``."""
    placements = [
        *plan.placements,
        *(
            Placement(
                placed_end(link, d, plan.ways[d]).host,
                ROUTE_NETDEV,
                d,
                resolved=True,
                way=plan.ways[d],
            )
            for d in plan.unnamed
        ),
    ]
    return sorted(placements, key=lambda p: _DIRECTION_ORDER.index(p.direction))


IFB_DEVICE = "<ifb device>"
"""What a dry run shows for the device otto would create, whose name depends on the host."""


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
    run that swallowed them would be less faithful, not safer. The ``--expire``
    refusal is the one that MOVES (:func:`ensure_can_launch`).
    """
    would: list[str] = []
    asked = preview_request(params, expire)
    unchecked = [*asked.unchecked]
    plan = planned_placements(lab, link, directions)
    if plan is None:
        middlebox = lab_host(lab, link.impair or "")
        ensure_capable(middlebox, impairer_for(middlebox), selector, {})
        if asked.expire is not None:
            ensure_can_launch(middlebox, None, instead=_REPAIR_THE_LINK)
        unchecked.append(_inpath_unresolved(link))
        unchecked.append(unchecked_timers_and_verify(LINK_WORDS))
        return DryRunPlan(would, unchecked)
    unchecked.extend(unchecked_route(link, d, plan.ways[d]) for d in plan.unnamed)
    placements = route_placeholders(link, plan)
    for placement in placements:
        host = lab_host(lab, placement.host_id)
        impairer, site = impairer_for(host), site_of(placement)
        ensure_capable(host, impairer, selector, {site: _link_owner(link, placement)})
        if asked.expire is not None:
            tag = timer_tag(_link_owner(link, placement), site, selector)
            ensure_can_launch(host, tag, instead=_REPAIR_THE_LINK)
        label = f"{placement.direction.value} on {site.describe()}"
        would.extend(preview_impair(site, label, impairer, asked, selector))
    received = any(placement.way is Way.IN for placement in placements)
    unchecked.extend(unchecked_of_impair(LINK_WORDS, selector, received=received))
    return DryRunPlan(would, unchecked)


def _plan_repair(lab: Any, link: Link, *, selector: Selector | None) -> DryRunPlan:
    """Preview :func:`repair_link` without contacting anything.

    The count the real command prints — ``cleared …, timers cancelled N`` — is
    exactly what a dry run has no way to produce.
    """
    would: list[str] = []
    unchecked: list[str] = []
    plan = planned_placements(lab, link, _BOTH, clearing=True)
    if plan is None:
        middlebox = lab_host(lab, link.impair or "")
        impairer = impairer_for(middlebox)
        if selector is not None:
            ensure_selector_capable(middlebox, impairer)
        unchecked.append(_inpath_unresolved(link))
        unchecked.append(unchecked_timer_count(LINK_WORDS))
        return DryRunPlan(would, unchecked)
    unchecked.extend(f"{d.value}: {why}" for d, why in plan.refused.items())
    unchecked.extend(unchecked_route(link, d, plan.ways[d]) for d in plan.unnamed)
    for placement in route_placeholders(link, plan):
        host = lab_host(lab, placement.host_id)
        impairer = impairer_for(host)
        if selector is not None:
            ensure_selector_capable(host, impairer)
        site = site_of(placement)
        would.extend(preview_repair(site, site.describe(), impairer, selector))
    unchecked.extend(unchecked_of_repair(LINK_WORDS, selector))
    return DryRunPlan(would, unchecked)


def advice_on_own_machine(lab: "LabView", link: Link) -> str:
    """Return what to run in place of an impair of *link*, or ``""``.

    That is known only of a link that touches otto's own machine, which is
    never impaired (:func:`~otto.link.placement.ensure_not_local_link`).
    """
    if local_role(link) is LocalRole.NONE:
        return ""
    from .host_form import impair_advice  # which imports this module

    return impair_advice(lab, link)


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
    what's already there, an explicit zero clears just that one param. Two
    placements on one interface are one change with one timer, reported for each.

    Every placement's existing expire timer is paused before its interface is
    read and discarded once all of them are changed; a fresh one is launched
    after a successful verify when *expire* is given and the change leaves
    something applied. A timer the host rejects, or that is not seen running,
    fails the call (:class:`~otto.link.hostio.LinkCommandFailedError`).

    ``--from`` (*from_host*) narrows endpoint mode to the direction
    originating at that host; omitted, both directions are impaired. In-path
    links (``link.impair`` set) ignore endpoint selection and always place on
    the middlebox's facing interfaces.

    When only one end is marked ``netem_capable``, both directions are
    impaired there: the one it sends, and the other where it receives it
    (:func:`~otto.link.placement.link_ways`). *from_host* still names a
    direction, so the other end's id asks for what the marked end receives.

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
    Expire-timers follow the same split: a bare impair only ever replaces
    v1 whole-link timers; a scoped impair only ever replaces its OWN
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
    put back to its PRIOR state before the error propagates, and its expire
    timer runs on with its original end time. A placement is not put back when
    its host does not accept the commands, when somebody else has changed it
    since, or when otto's own login came to it and cannot be kept unimpaired.
    What was not put back is logged as a warning.

    The one error raised with the change IN PLACE is
    :class:`~otto.link.sitecore.UnfinishedCleanupError`: every placement is
    impaired and verified, and an earlier expire timer that may still clear
    one of them could not be discarded, or a redirect or a device of otto's
    that is not needed any more could not be removed.

    Under ``--dry-run`` nothing below the short-circuit runs: the report comes
    back with :attr:`~ImpairReport.applied` empty and
    :attr:`~ImpairReport.plan` set. The short-circuit sits ABOVE
    ``_resolve_placements`` — above the read backstop in :mod:`~otto.link.hostio`, which
    would otherwise raise — because the preview needs this call's whole intent and a
    command string does not carry it.
    """
    planned = await _planned_impair(
        lab, ident=ident, params=params, from_host=from_host, expire=expire, selector=selector
    )
    if isinstance(planned, ImpairReport):
        return planned
    records = await impair_sites(
        planned.changes, params, expire=expire, launch=launch_timer, made=planned.made
    )
    return planned.report(records)


@asynccontextmanager
async def impaired_link(
    lab: "LabView",
    *,
    ident: str,
    params: ImpairmentParams,
    from_host: str | None = None,
    expire: int | None = None,
    selector: Selector | None = None,
) -> AsyncGenerator[ImpairReport, None]:
    """Impair link *ident* while the body of an ``async with`` runs, then put back what was there.

    It takes what :func:`impair_link` takes and yields its report. When the body
    ends, also by an exception or a cancellation, every interface gets back what
    it had before, as ``tc`` showed it: nothing, or an earlier impairment, to which
    a timer that was to clear it is started again for about the same time. If that
    time came inside the body, the earlier impairment does not come back. A dry
    run yields the plan, and the body runs with nothing impaired.

    With *selector* that is about the one port. Blocks nest. One inside another
    for the same port ends the outer one's timer while it runs, so it needs an
    *expire* of its own. Blocks for different ports can end in any order. Only one
    otto may change an interface at a time. Tasks of one program wait for each
    other, but not for the body of a block.

    If otto is killed inside the block, only *expire* clears the impairment, and
    it clears an earlier one with it.

    Raises:
        ImpairmentRefusedError: otto declines, as :func:`impair_link` does, or
            because it could not put back what is there: an expire timer, or an
            option that otto cannot write. An interface that was changed before
            that was put back, or a warning says that it was not.
        LinkCommandFailedError: as :func:`impair_link`, before the body runs, and
            when something earlier could not be removed. The interfaces were
            put back then, or the error or a warning says which was not.
        ImpairmentRestoreError: the body returned, and not everything is as it
            was. A body that raised keeps its exception, and a warning says so.
            A cancellation that comes while they are put back takes the place of
            either.
    """
    from .block import impaired_sites  # which only a block needs

    planned = await _planned_impair(
        lab,
        ident=ident,
        params=params,
        from_host=from_host,
        expire=expire,
        selector=selector,
        complete=True,
    )
    if isinstance(planned, ImpairReport):
        yield planned
        return

    async with impaired_sites(
        planned.changes,
        params,
        expire=expire,
        launch=launch_timer,
        made=planned.made,
    ) as records:
        yield planned.report(records)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class _PlannedLink:
    """What an impair of one link is about to do, with nothing changed yet."""

    link_id: str
    placements: list[list[Placement]]
    """What lands on the site of each of :attr:`changes`, in their order."""

    changes: list[SiteChange]

    @property
    def made(self) -> str:
        """What an error says when the change was made and something old is left."""
        return f"link {self.link_id} was impaired as asked"

    def report(self, records: list[SiteRecord]) -> ImpairReport:
        """Return the report of *records*, one for each of :attr:`changes`, by placement."""
        applied = [
            AppliedPlacement(placement, record.params, record.selector, exempt=list(record.exempt))
            for record, placements in zip(records, self.placements, strict=True)
            for placement in placements
        ]
        return ImpairReport(self.link_id, applied)


async def _planned_impair(
    lab: "LabView",
    *,
    ident: str,
    params: ImpairmentParams,
    from_host: str | None,
    expire: int | None,
    selector: Selector | None,
    complete: bool = False,
) -> ImpairReport | _PlannedLink:
    """Choose what an impair of link *ident* changes, and refuse what can be refused by then.

    In a dry run it is the report, and no host was sent a command. With
    *complete* every read that is about what is not there has to say all that
    is, here and in the changes.
    """
    link = find_link(lab=lab, ident=ident)
    _ensure_endpoints_are_loaded(lab, link)
    directions = resolve_directions(link, from_host)
    # Every resolution refuses such a link too. Only an impair has another verb to name.
    ensure_not_local_link(link, advice=advice_on_own_machine(lab, link))
    if expire is not None:
        instead = (
            "Impair the link without an expiry instead, and clear it with "
            f"'{repair_line(link.id, selector)}', which clears it on both of its ends"
        )
        for host_id in _placement_hosts(lab, link, directions):
            ensure_expiry_kept(lab_host(lab, host_id), expire, instead=instead)
    if is_dry_run():
        return ImpairReport(
            link.id,
            plan=_plan_impair(lab, link, directions, params, expire=expire, selector=selector),
        )
    resolved = await _resolve_placements(lab, link, directions, complete=complete)

    changes: list[SiteChange] = []
    grouped = _by_site(resolved)
    for site, placements in grouped.items():
        host = lab_host(lab, site.host_id)
        owner = _link_owner(link, placements[0])
        protection = resolved.protection[placements[0]]
        impairer = impairer_for(host)
        changes.append(
            SiteChange(
                host,
                impairer,
                site,
                owner,
                selector,
                protection,
                complete=complete,
                protect=functools.partial(protected_now, lab, host, site),
            )
        )
    return _PlannedLink(link_id=link.id, placements=list(grouped.values()), changes=changes)


async def repair_link(
    lab: "LabView", *, ident: str, selector: Selector | None = None
) -> RepairReport:
    """Clear link *ident*'s impairment state and discard its timers.

    Bare (``selector=None``): clears EVERYTHING per placement that has any
    otto state — whole-link or the entire scoped tree, each a single root
    delete — and discards every v1 and per-selector (v2/v3) timer. With
    *selector*: clears just that selector (deleting the root when it is the
    last one) and discards only its own per-selector (v2/v3) timer; a
    selector that isn't present clears nothing.

    Every clear is verified by a post-clear re-read: a clear that silently
    didn't take is a loud, host-named failure, never reported as ``cleared``.
    The timers of a placement that fails run on with their original end time.
    A clear that was made, and left a timer that may still run, raises
    :class:`~otto.link.sitecore.UnfinishedCleanupError`.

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
    (:func:`unaccounted_sites`), and :func:`repair_all` clears it.
    """
    return await _repair_link(lab, find_link(lab=lab, ident=ident), selector=selector)


async def _repair_link(
    lab: "LabView",
    link: Link,
    *,
    selector: Selector | None,
    tried: set[Site] | None = None,
    listed: Lookups | None = None,
) -> RepairReport:
    """Repair the selected edge without looking up a sibling with the same id.

    Every site it tries to clear is added to *tried*, whatever comes of it. *listed*
    has the devices of the hosts that were asked for them already, and gets the others.
    """
    directions = resolve_directions(link, None)
    if is_dry_run():
        return RepairReport(link.id, plan=_plan_repair(lab, link, selector=selector))
    # A route can move between two links, so its answer is not kept.
    lookups = Lookups(links={} if listed is None else listed.links)
    resolved = await _resolve_placements(lab, link, directions, clearing=True, lookups=lookups)

    cleared: list[Placement] = []
    # Two directions placed on one end say the same thing about it.
    unplaced = list(
        dict.fromkeys(
            f"{placed_end(link, d, resolved.ways[d]).host}: {why}"
            for d, why in resolved.unreachable.items()
        )
    )
    unresolved = list(dict.fromkeys(resolved.unresolved.values()))
    unreachable = list(unplaced)
    outside: list[Placement] = []
    failed: list[Exception] = []
    timers_cancelled = 0
    grouped = _by_site(resolved)
    async with turns_on(*grouped):
        for site, placements in grouped.items():
            try:
                host = lab_host(lab, site.host_id)
            except ValueError as e:
                unreachable.extend(f"{p.host_id}/{p.netdev}: {e}" for p in placements)
                outside.extend(placements)
                continue
            owner = _link_owner(link, placements[0])
            try:
                impairer = impairer_for(host)
                if tried is not None:
                    tried.add(site)
                resolved.ensure_named(placements[0])
                outcome = await clear_site(SiteChange(host, impairer, site, owner, selector))
            except Exception as e:  # noqa: BLE001 — each end is attempted; raised below
                failed.append(e)
                continue
            timers_cancelled += outcome.timers_cancelled
            if outcome.cleared:
                cleared.extend(placements)
    if failed:
        # What is known of the ends otto could not place is said too. A silent
        # host is a failure; an end no route places is a refusal, like the
        # refusals above, and does not turn one into a failure.
        failed += map(LinkHostUnreachableError, unplaced)
        failed += map(ValueError, unresolved)
        raise first_failure(failed)
    return RepairReport(
        link.id,
        cleared,
        timers_cancelled,
        unreachable=unreachable,
        outside=outside,
        unresolved=unresolved,
        unresolved_hosts=frozenset(
            placed_end(link, d, resolved.ways[d]).host for d in resolved.unresolved
        ),
    )


def first_failure(failed: list[Exception]) -> Exception:
    """Return the one error to raise once everything was attempted, such as a repair's ends.

    One failure is raised as it came. Several raise one error whose message
    holds all of them. Its type is that of the first operational failure (a
    ``RuntimeError``: a failed command, a silent host), whatever order they
    came in, because a sweep files a refusal as skipped: a refusal at one end
    must not hide that the other end failed.
    """
    first = next((e for e in failed if isinstance(e, RuntimeError)), failed[0])
    if len(failed) == 1:
        return first
    others = "; ".join(str(e) for e in failed if e is not first)
    message = f"{first}; also: {others}"
    try:
        combined = type(first)(message)
    except TypeError:  # its constructor takes more than a message
        combined = (LinkCommandFailedError if isinstance(first, RuntimeError) else ValueError)(
            message
        )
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
    """Repair every static link in *lab*, then clear what no link places; never raises.

    The second part finds otto's impairments by their own mark on every
    ``netem_capable`` host, whoever made them (``_repair_unplaced``), and in
    the lab's containers that run there
    (:func:`~otto.link.container_sweep.repair_containers`).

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
    tried: set[Site] = set()
    listed = Lookups()
    for link in lab.static_links():
        if has_no_flagged_host(lab, link):
            # Lab data says otto never impairs this link's hosts: none is
            # contacted, and the link is not a decline (it is not impairable).
            continue
        try:
            outcome = await _repair_link(lab, link, selector=None, tried=tried, listed=listed)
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
    await _repair_unplaced(lab, report, tried)
    await _repair_in_containers(lab, report)
    return report


async def _repair_in_containers(lab: Any, report: RepairAllReport) -> None:
    """Clear what otto has in the containers of *lab*, unless this is a dry run."""
    if report.dry_run:
        return
    from .container_sweep import repair_containers  # which only a lab's docker hosts need

    swept = await repair_containers(lab)
    report.interfaces.extend(swept.cleared)
    report.failures.extend(swept.failures)
    report.skipped.extend(swept.skipped)
    report.skipped_sites.extend(swept.skipped)


async def _repair_unplaced(lab: Any, report: RepairAllReport, tried: set[Site]) -> None:
    """Clear what carries otto's mark on interfaces outside *tried*, in both directions.

    A device of otto's for received traffic is known by its name and address,
    so one that no link places any more, or whose interface is gone, is found
    as well. What has to stay is named among the skipped, and what could not
    be read is a failure.
    """
    of_links = len(report.skipped)
    inventory = await receive_inventory(lab)
    for errors, bucket in (
        (inventory.unread, report.failures),
        (inventory.excused, report.skipped),
    ):
        bucket.extend(
            f"{host_id}: otto could not look for its ifb devices there: {e}"
            for host_id, e in errors.items()
        )
    for entry in inventory.entries:
        if entry.site in tried or entry.own is None:
            continue
        if entry.failed:
            report.failures.append(f"{entry.where}: {entry.kept}")
            continue
        kept = entry.kept
        if entry.dirty:
            host = lab_host(lab, entry.host_id)
            removing = remove_entry(
                host, impairer_for(host), entry.own, inventory.links.get(entry.host_id)
            )
            outcome = await _attempt(report, entry.where, removing)
            if outcome is None:
                continue
            kept = outcome.kept
            if outcome.cleared:
                report.interfaces.append(entry.where)
        if kept:
            report.skipped.append(f"{entry.where}: {kept}")
    scan = await _marked_trees(lab, inventory, without=tried)
    for tree in scan.trees:
        host = lab_host(lab, tree.host_id)
        site = Site(host.id, tree.netdev, tree.way, links=inventory.links.get(tree.host_id))
        change = SiteChange(
            host,
            impairer_for(host),
            site,
            _sweep_owner(site),
            ownership=Ownership.MARK,
            complete=True,
        )
        outcome = await _attempt(report, tree.where, clear_site(change))
        if outcome is not None and outcome.root_removed:
            report.interfaces.append(tree.where)
    report.failures.extend(f"{item.host_id}: {_not_read(item)}" for item in scan.unread)
    report.skipped_sites.extend(report.skipped[of_links:])


async def _attempt(
    report: RepairAllReport, where: str, clearing: Awaitable[ClearOutcome]
) -> ClearOutcome | None:
    """Return what *clearing* did, or file why it did not and return ``None``.

    A refusal is a skip and anything else a failure, so one site never stops the others.
    """
    try:
        return await clearing
    except (ValueError, RuntimeError) as e:
        declined = isinstance(e, ValueError)
        (report.skipped if declined else report.failures).append(f"{where}: {e}")
        return None


def _link_owner(link: Link, placement: Placement) -> SiteOwner:
    """Return the owner a command on *link* names for the site of *placement*."""
    return SiteOwner(link.id, link.name or link.id, placement.direction.value)


def _sweep_owner(site: Site) -> SiteOwner:
    """Return the owner a sweep names for a *site* it clears without a link.

    The next sweep finds what is received by otto's device, which goes last.
    What is sent it finds by the impairment alone.
    """
    return SiteOwner(site.describe(), None, "", finds_timers=site.way is Way.IN)


@final
@dataclass(frozen=True, slots=True)
class ReceiveInventory:
    """What otto made on a lab's hosts to impair what they receive, by its own marks."""

    links: dict[str, dict[str, LinkInfo]] = dc_field(default_factory=dict)
    """Host id -> its devices, everybody's."""

    entries: list["UnaccountedSite"] = dc_field(default_factory=list)
    """Each device otto made, whether or not a link accounts for it."""

    unread: dict[str, RuntimeError] = dc_field(default_factory=dict)
    """Host id -> why its devices could not be read, so there may be some."""

    excused: dict[str, RuntimeError] = dc_field(default_factory=dict)
    """Host id -> why it cannot list its devices, where that is no failure. The host answered, and
    no link is impaired on what it receives, so otto never made a device there."""

    @property
    def asked(self) -> set[str]:
        """Return every host that was asked, whatever it answered."""
        return {*self.links, *self.unread, *self.excused}


def _receiving_hosts(lab: Any) -> set[str]:
    """Return the hosts on which a link of *lab* is impaired where it is received."""
    return {
        placed_end(link, direction, way).host
        for link in lab.static_links()
        for direction, way in link_ways(lab, link).items()
        if way is Way.IN
    }


async def receive_inventory(
    lab: Any, *, listed: dict[str, dict[str, LinkInfo] | Exception] | None = None
) -> ReceiveInventory:
    """Ask every host of *lab* that otto may impair for the devices otto made there.

    One ``ip -o link show`` per ``netem_capable`` host, and more only where
    it shows a device of otto's. The host's impairer is not asked whether it
    can impair what the host receives: an earlier one may have. A host
    without the mark is not asked, and a dry run asks none.

    What a failed read means is decided here, for the listing and the sweep.
    *listed* has the devices of the hosts that have just been asked for them.
    """
    from .sandbox import in_use_by_checks

    inventory, listed = ReceiveInventory(), {} if listed is None else listed
    if is_dry_run():
        return inventory
    receiving = _receiving_hosts(lab)
    for host_id in lab.hosts:
        try:
            host = lab_host(lab, host_id)
            if not is_netem_capable(host):
                continue
            impairer = impairer_for(host)
        except ValueError:
            continue  # outside the run's scope, or a host no impairer serves
        try:
            # Strict: a line that cannot be read may hide a device, or the interface it serves.
            await names_by(host, listed)
            links = listed[host_id]
            if isinstance(links, Exception):
                raise links
            inventory.links[host_id] = links
        except RuntimeError as e:
            excused = isinstance(e, CommandRejectedError) and host_id not in receiving
            (inventory.excused if excused else inventory.unread)[host_id] = e
            continue
        owned = own_devices(links)
        in_use = await in_use_by_checks(host, [own.netdev for own in owned])
        spared = {own.name: _spared_entry(host.id, own, in_use) for own in owned}
        free = [own for own in owned if spared[own.name] is None]
        read = {
            reading.own.name: await _receive_entry(host, impairer, reading.own, reading)
            for reading in await read_received(host, impairer, free)
            if reading.own is not None
        }
        inventory.entries.extend(spared[own.name] or read[own.name] for own in owned)
    return inventory


def _device_entry(host_id: str, own: OwnDevice) -> "UnaccountedSite":
    """Return the entry for *own*, as one that a sweep removes."""
    served = None if own.trial else own.netdev
    return UnaccountedSite(
        host_id=host_id,
        netdev=served or own.name,
        kind=RECEIVED if served else ORPHAN,
        clear_command=repair_line(None, None),
        way=Way.IN if served else Way.OUT,
        dirty=True,
        own=own,
    )


def _spared_entry(
    host_id: str, own: OwnDevice, in_use: set[str] | RuntimeError
) -> "UnaccountedSite | None":
    """Return the entry for *own* when a link check may be using it, so that nobody reads it."""
    from .sandbox import why_spared

    spared = why_spared(own.netdev, in_use)
    if spared is None:
        return None
    entry = _device_entry(host_id, own)
    return replace(entry, kept=spared.why, dirty=False, failed=not spared.busy)


async def _receive_entry(
    host: Any, impairer: LinkImpairer, own: OwnDevice, reading: SiteReading
) -> "UnaccountedSite":
    """Say what *own* does by its *reading*, and whether a sweep removes it.

    One that serves no interface was not read, and is looked at here.
    """
    entry = _device_entry(host.id, own)
    if reading.failure is not None:
        return _unread_entry(entry, reading.failure)
    if reading.view is None:
        try:
            kept = await why_unused_stays(host, impairer, own)
        except RuntimeError as e:
            return _unread_entry(entry, e)
        return replace(entry, kept=kept, dirty=not kept)
    return replace(entry, kept=reading.view.kept, dirty=is_for_a_sweep(reading))


def _unread_entry(entry: "UnaccountedSite", why: Exception) -> "UnaccountedSite":
    """Return *entry* for a device otto could not look at."""
    return replace(entry, kept=f"otto could not read it: {why}", dirty=False, failed=True)


async def remove_entry(
    host: Any, impairer: LinkImpairer, own: OwnDevice, links: dict[str, LinkInfo] | None = None
) -> ClearOutcome:
    """Remove *own* from *host*, which has the devices *links*, with what is on it.

    The one removal of a device that no link's repair asked for, so what is not
    otto's by its mark stays, and the device with it. For one that serves no
    interface :func:`~otto.link.sitecore.discard_unused` sees to that. The redirect
    to the device goes with it.

    Raises:
        ValueError: a refusal of :func:`~otto.link.sitecore.clear_site`.
        LinkCommandFailedError: a step failed.
        LinkHostUnreachableError: the host did not answer.
    """
    if own.trial or own.netdev is None:
        kept = await discard_unused(host, impairer, own)
        return ClearOutcome(cleared=not kept, timers_cancelled=0, kept=kept)
    site = Site(host.id, own.netdev, Way.IN, links=links)
    change = SiteChange(
        host, impairer, site, _sweep_owner(site), ownership=Ownership.MARK, complete=True
    )
    return await clear_site(change)


async def read_link_state(lab: Any, link: Link, *, lookups: Lookups | None = None) -> LinkState:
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
    :mod:`~otto.link.hostio` produces exactly it. The structural refusal above is still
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
            impairer = impairer_for(host)
            try:
                resolved.ensure_named(placement)
                view = await view_site(
                    host, impairer, site_of(placement), links=resolved.listed(host.id)
                )
                state, side = view.tree, view.side
                idle, unproven = state.kind == "clean", unproven_effect(view)
                by_direction[placement.direction] = DirectionState(
                    whole=state.whole,
                    scoped={sel: params for sel, (_band, params) in state.selectors.items()},
                    foreign=state.kind == "foreign"
                    or (idle and side is not None and side.hook is HookKind.FOREIGN),
                    exempt=[] if unproven else exempt_of(state),
                    placement=placement,
                    leftover=idle and side is not None and view.device is not None,
                    kept=view.kept,
                    lost=view.lost,
                    unproven=unproven,
                    unsupported=placement.way is Way.IN and not impairer.supports_ingress,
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
            resolved=resolved,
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
    lookups = Lookups()
    return [await read_link_state(lab, link, lookups=lookups) for link in lab.static_links()]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class UnaccountedSite:
    """A tree or a device of otto's that no link's placement accounts for."""

    host_id: str
    netdev: str
    kind: str
    """The tree's kind as read, ``whole`` or ``scoped``, or ``clean`` for a guard left alone.

    ``received`` when *way* is ``IN``: otto has a device for what *netdev*
    receives. ``orphan`` when *netdev* is itself a device of otto's that
    serves no interface. Empty for what was read in a container
    (:attr:`in_container`): :attr:`reason` then has what it is.
    ``unread`` when the host could not be fully read, so a tree may be missing. Then
    *netdev* names what was not read, or is empty when no netdev was."""
    may_belong_to: list[str] = dc_field(default_factory=list)
    """The links with an end on this host that otto could not place, which may own the tree."""
    clear_command: str = dc_field(default="", compare=False)
    """What to run to remove it. When *dirty* that is the sweep, else the impairer's own command."""
    reason: str = dc_field(default="", compare=False)
    """Why the host could not be fully read, for an ``unread`` item. What was found, for one
    that is :attr:`in_container`."""
    way: Way = Way.OUT
    dirty: bool = dc_field(default=False, compare=False)
    """``repair --all`` has something to do here. For a tree on what an interface sends, that needs
    otto's own mark on it and an impairer that otto may look for it with
    (:attr:`~otto.link.params.LinkImpairer.supports_host_scan`)."""
    kept: str = dc_field(default="", compare=False)
    """Why a sweep has to leave this device of otto's, or ``""`` when it removes it."""
    failed: bool = dc_field(default=False, compare=False)
    """:attr:`kept` is why otto could not look at the device, which a sweep calls a failure."""
    foreign: bool = dc_field(default=False, compare=False)
    """It is only a remark, which says nothing about whether this lab is clean."""
    in_container: bool = dc_field(default=False, compare=False)
    """It is about the containers of the lab, so *netdev* can be empty where all of one is meant."""
    own: OwnDevice | None = dc_field(default=None, compare=False)
    """The device of otto's this is about; ``None`` for a tree on what an interface sends."""

    @property
    def site(self) -> Site:
        """The interface and the way across it; an orphan stands for itself."""
        return Site(self.host_id, self.netdev, self.way)

    @property
    def where(self) -> str:
        """The interface, or the device itself, as messages name it."""
        if self.in_container and not self.netdev:
            return self.host_id
        return self.site.describe()

    def describe(self) -> str:
        """Return the line ``otto link list`` prints for this site."""
        if self.kind == UNREAD:
            return f"{self.host_id} {_not_read(self)}"
        if self.in_container:
            clear = f": clear it with '{self.clear_command}'" if self.dirty else ""
            return f"{self.where}: {self.reason}{clear}"
        clear = f"clear it with '{self.clear_command}'" if self.dirty else ""
        stays = f"the device stays: {self.kept}" if self.kept else ""
        clear = "; ".join(filter(None, [clear, stays]))
        if self.kind == ORPHAN:
            return (
                f"{self.host_id}/{self.netdev} is a device of otto's that serves no interface: "
                f"{clear}"
            )
        owner = (
            "no link places there"
            if not self.may_belong_to
            else "may belong to "
            + ", ".join(f"'{link_id}'" for link_id in self.may_belong_to)
            + ", whose route otto could not resolve"
        )
        if self.way is Way.IN:
            return (
                f"{self.where} holds a device of otto's for the traffic it receives, "
                f"which {owner}: {clear}"
            )
        found = f"{self.where} holds an impairment of otto's that {owner}"
        if self.dirty:
            return f"{found}: {clear}"
        return (
            f"{found}: clear it with 'sudo {self.clear_command}' on {self.host_id}, "
            "or declare interfaces on the link's hosts"
        )


RECEIVED = "received"
"""The kind of an :class:`UnaccountedSite` for what an interface receives."""

ORPHAN = "orphan"
"""The kind of an :class:`UnaccountedSite` for a device of otto's that serves no interface."""

UNREAD = "unread"
"""The kind of an :class:`UnaccountedSite` saying a host could not be fully read."""


@final
@dataclass(slots=True)
class _HostClaims:
    """What the lab's links say about one host: the sites placed there, and who is unsure."""

    sites: set[Site] = dc_field(default_factory=set)
    unsure: list[str] = dc_field(default_factory=list)


def _routed_hosts(lab: Any, states: list[LinkState]) -> set[str]:
    """Return the hosts with an end placed by route, or one no route could place."""
    hosts: set[str] = set()
    for state in states:
        for dstate in state.by_direction.values():
            if dstate is not None and dstate.placement is not None and dstate.placement.resolved:
                hosts.add(dstate.placement.host_id)
        if state.unresolved:
            ways = link_ways(lab, state.link)
            hosts.update(placed_end(state.link, d, ways[d]).host for d in state.unresolved)
    return hosts


def _unsure(claims: dict[str, _HostClaims], host_id: str, link_id: str) -> None:
    claim = claims.setdefault(host_id, _HostClaims())
    if link_id not in claim.unsure:
        claim.unsure.append(link_id)


async def _claims(
    lab: Any,
    states: list[LinkState],
    hosts: set[str],
    listed: dict[str, dict[str, LinkInfo] | Exception],
) -> dict[str, _HostClaims]:
    """Return, per host in *hosts*, the sites the lab's links place there.

    *listed* has the devices of the hosts that were asked for them, by which their names go.

    A link the listing placed gives the placements it read. Any other
    (refused for one unflagged end) is placed through the clearing resolution
    a repair uses, so a named end, an in-path middlebox and a routed end all
    count. An end that cannot be placed makes its link a possible owner.
    """
    claims: dict[str, _HostClaims] = {h: _HostClaims() for h in hosts}
    lookups = Lookups(links=listed)
    for state in states:
        link = state.link
        ways = link_ways(lab, link)
        placed_on = placement_host_ids(link, _BOTH, ways)
        if not set(placed_on) & hosts:
            continue
        resolved = state.resolved
        if resolved is None:
            try:
                resolved = await _resolve_placements(
                    lab, link, _BOTH, clearing=True, lookups=lookups
                )
            except ValueError:
                continue  # never impaired by otto: a local link, or no flagged host
            except RuntimeError:
                for host_id in placed_on:
                    _unsure(claims, host_id, link.id)
                continue
        for direction in [*resolved.unresolved, *resolved.unreachable]:
            _unsure(claims, placed_end(link, direction, ways[direction]).host, link.id)
        for placement in resolved.placements:
            claims.setdefault(placement.host_id, _HostClaims()).sites.add(site_of(placement))
    return claims


@final
@dataclass(slots=True)
class SentScan:
    """What a look at the marks on a lab's hosts found of what their interfaces send."""

    trees: list[UnaccountedSite] = dc_field(default_factory=list)
    """Each tree with otto's own mark. A sweep clears it."""

    unread: list[UnaccountedSite] = dc_field(default_factory=list)
    """One item per host with something that could not be read, so there may be more trees."""


def _scanned_hosts(lab: Any, inventory: ReceiveInventory) -> set[str]:
    """Return the hosts *inventory* asked whose impairer's trees can be told by their mark.

    The one place that asks a lab's hosts for
    :attr:`~otto.link.params.LinkImpairer.supports_host_scan`.
    """
    return {
        host_id
        for host_id in inventory.asked
        if impairer_for(lab_host(lab, host_id)).supports_host_scan
    }


async def _marked_trees(lab: Any, inventory: ReceiveInventory, *, without: set[Site]) -> SentScan:
    """Find the trees with otto's own mark on what the hosts of *inventory* send.

    Every host the inventory asked is looked at, except one that did not
    answer it, which is not asked again. One that refused ``ip`` is, because
    ``tc`` is another command. An impairer has to say that its trees can be
    told apart like this (``_scanned_hosts``).

    :func:`~otto.link.host_reads.read_sent` does the looking on each. A site
    in *without* is not read. An account that cannot run ``tc`` at all gives
    none, so what an account that could left there is not seen.
    """
    scan = SentScan()
    for host_id in sorted(_scanned_hosts(lab, inventory)):
        refused = inventory.unread.get(host_id)
        if refused is not None and not isinstance(refused, CommandRejectedError):
            continue
        host = lab_host(lab, host_id)
        impairer = impairer_for(host)
        try:
            readings = await read_sent(host, impairer, without=without)
        except RuntimeError as e:
            if not (isinstance(e, CommandRejectedError) and e.no_such_command):
                scan.unread.append(_unread_item(host_id, {"": str(e)}))
            continue
        hidden: dict[str, str] = {}
        for reading in readings:
            netdev = reading.site.netdev
            if reading.view is None:
                hidden[netdev] = str(reading.failure)
            elif is_ottos_tree(reading.view.tree):
                tree = UnaccountedSite(
                    host_id=host_id,
                    netdev=netdev,
                    kind=reading.view.tree.kind,
                    clear_command=repair_line(None, None),
                    dirty=True,
                )
                scan.trees.append(tree)
        if hidden:
            scan.unread.append(_unread_item(host_id, hidden))
    return scan


def _not_read(item: UnaccountedSite) -> str:
    """Say what the host of the unread *item* could not tell, without its name in front."""
    what = f" ({item.netdev})" if item.netdev else ""
    reason = item.reason.removeprefix(f"{item.host_id}: ")
    return f"could not be fully read for impairments no link places{what}: {reason}"


def _unread_item(host_id: str, hidden: dict[str, str]) -> UnaccountedSite:
    """Return the one item for what could not be read on a host: *hidden*, netdev -> why."""
    return UnaccountedSite(
        host_id=host_id,
        netdev=", ".join(filter(None, hidden)),
        kind=UNREAD,
        reason="; ".join(dict.fromkeys(hidden.values())),
    )


def _shown_sites(states: list[LinkState]) -> set[Site]:
    """Return the sites the rows of *states* speak of, those that could not be read included."""
    placements = [
        dstate.placement
        for state in states
        for dstate in state.by_direction.values()
        if dstate is not None and dstate.placement is not None
    ]
    for state in states:
        placements += [] if state.resolved is None else state.resolved.placements
    return {site_of(placement) for placement in placements}


async def unaccounted_sites(
    lab: Any, states: list[LinkState], *, enter_containers: bool = True
) -> list[UnaccountedSite]:
    """Return what otto left that no link places, in both directions.

    What impairs received traffic is known to be otto's by its own mark, so
    every host is asked for it (:func:`receive_inventory`). So is a tree on
    what an interface sends, when the host's impairer says that its trees
    can be found this way (``_marked_trees``). A sweep clears both.

    An end whose host declares no interface is placed where its route points
    at the moment, so a route that moved since ``impair`` leaves a tree that
    ``repair`` no longer finds. It is one of those. With an impairer that does
    not say so, only a host with such an end is read, each netdev that no link
    of the lab places there, and what is found is reported and never cleared.

    *states* are the links' own rows, and what they show is not repeated. A dry
    run reads nothing. A read that fails does not hide the rest: the host gets
    an item of kind ``UNREAD`` saying what could not be read.

    No link ends at a container, so everything of otto's in one is here too.
    Without *enter_containers* none is entered, and a remark for each docker
    host says so.
    """
    if is_dry_run():
        return []
    listed: dict[str, dict[str, LinkInfo] | Exception] = {}
    for state in states:
        listed.update({} if state.resolved is None else state.resolved.links)
    inventory = await receive_inventory(lab, listed=listed)
    scan = await _marked_trees(lab, inventory, without=_shown_sites(states))
    routed = _routed_hosts(lab, states) & (inventory.asked - _scanned_hosts(lab, inventory))
    orphans = [e for e in inventory.entries if e.kind == ORPHAN]
    marked = [*(e for e in inventory.entries if e.kind == RECEIVED), *scan.trees]
    claims = await _claims(lab, states, routed | {e.host_id for e in marked}, listed)
    # An excused host has no device of otto's. It can still hide a tree on what
    # it sends, where a route placed one and no scan by its mark looks for it.
    unread = inventory.unread | {h: e for h, e in inventory.excused.items() if h in routed}
    found = [_unread_item(host_id, {"": str(e)}) for host_id, e in unread.items()]
    unplaced = [
        replace(entry, may_belong_to=list(claims[entry.host_id].unsure))
        for entry in marked
        if entry.site not in claims[entry.host_id].sites
    ]
    found += [entry for entry in unplaced if entry.way is Way.IN]
    found += orphans
    found += [entry for entry in unplaced if entry.way is Way.OUT]
    found += scan.unread
    for host_id in sorted(routed & set(inventory.links)):
        found += await _routed_leftovers(
            lab_host(lab, host_id), inventory.links[host_id], claims[host_id]
        )
    return [*found, *await _in_containers(lab, enter=enter_containers)]


async def _in_containers(lab: Any, *, enter: bool) -> list[UnaccountedSite]:
    """Return what otto has in the containers of *lab*, or only that they were not entered."""
    from .container_sweep import read_containers

    return [
        UnaccountedSite(
            host_id=found.host_id,
            netdev=found.netdev,
            way=found.way,
            kind=UNREAD if found.unread else "",
            clear_command=repair_line(None, None),
            reason=found.text,
            dirty=found.dirty,
            foreign=found.foreign,
            in_container=True,
        )
        for found in await read_containers(lab, enter=enter)
    ]


async def _routed_leftovers(
    host: Any, links: dict[str, LinkInfo], claim: _HostClaims
) -> list[UnaccountedSite]:
    """Read every netdev of *host* that no link places, with the impairer's own commands.

    For a host with an end placed by route whose impairer does not say that
    its trees can be found by their mark, so what is found is only reported.
    """
    impairer = impairer_for(host)
    if not (impairer.supports_selectors or impairer.supports_guard):
        return []  # its read cannot tell otto's mark from a legacy root
    found: list[UnaccountedSite] = []
    hidden: dict[str, str] = {}
    ours = {LOOPBACK_NETDEV, *(own.name for own in own_devices(links))}
    for netdev in links:
        site = Site(host.id, netdev)
        if site in claim.sites or netdev in ours:
            continue
        try:
            state = await read_site(host, impairer, site)
        except RuntimeError as e:
            hidden[netdev] = str(e)
            continue
        if is_ottos_tree(state):
            found.append(
                UnaccountedSite(
                    host_id=host.id,
                    netdev=netdev,
                    kind=state.kind,
                    may_belong_to=list(claim.unsure),
                    clear_command=single_command(impairer, netdev, ScopedState.clean()),
                )
            )
    return [*found, _unread_item(host.id, hidden)] if hidden else found
