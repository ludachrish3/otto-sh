"""Which placements lab data alone gives a link.

One function, :func:`lab_endpoint_plan`, answers the question for every
caller: the real run, the dry run and ``otto link check``. An end whose host
declares no interface is left for the route lookup, which only a real run
makes.
Nothing here contacts a host. The lab is read for one fact only, whether each
placement host is marked ``netem_capable``, and that is judged here, ahead of
every host command. An in-path link, whose placements only the middlebox's
live address table can name, comes back as ``None`` so each caller can do its
own reading.
"""

from collections.abc import Collection, Mapping
from typing import Any

from .derive import addressing_of_host, declared_interface
from .model import Link, Way
from .placement import (
    BOTH_DIRECTIONS,
    EndpointPlan,
    FlowDirection,
    LocalRole,
    Placement,
    endpoint_plan,
    ensure_not_local_link,
    first_unflagged_host,
    is_netem_capable,
    lab_host,
    link_ways,
    local_role,
    not_netem_capable,
    placed_end,
    placement_host_ids,
    unnamed_end_error,
)


def _flagged_for_clearing(
    lab: Any,
    link: Link,
    directions: Collection[FlowDirection],
    ways: Mapping[FlowDirection, Way],
) -> frozenset[FlowDirection]:
    """Narrow *directions* to those a clear may contact: their placement host is flagged.

    An endpoint direction whose placement host lacks ``netem_capable`` is
    dropped: otto never impairs such a host, so it is never asked. A direction whose host the
    lab cannot resolve is kept, so the caller reports that end as it does
    today. When no direction is left the link is refused with the sentence
    naming the first unflagged host. An in-path link clears on its middlebox
    only, so an unflagged middlebox refuses the whole link.
    """
    if link.impair:
        middlebox = lab_host(lab, link.impair)
        if not is_netem_capable(middlebox):
            raise ValueError(not_netem_capable(middlebox, lab=lab))
        return frozenset(directions)
    kept: set[FlowDirection] = set()
    unflagged: list[Any] = []
    for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A):
        if direction not in directions:
            continue
        try:
            host = lab_host(lab, placed_end(link, direction, ways[direction]).host)
        except ValueError:
            kept.add(direction)
            continue
        if is_netem_capable(host):
            kept.add(direction)
        else:
            unflagged.append(host)
    if not kept:
        raise ValueError(not_netem_capable(unflagged[0], lab=lab))
    return frozenset(kept)


def lab_endpoint_plan(
    lab: Any, link: Link, directions: Collection[FlowDirection], *, clearing: bool = False
) -> EndpointPlan | None:
    """Where lab data places *link*, and which ends only the host can place, or ``None`` in-path.

    The local-host refusal runs first, so every caller refuses a local link
    for the same reason and with the same message. Then the gate: every
    placement host must be marked ``netem_capable`` in *lab*, or the link is
    refused with :func:`~otto.link.placement.not_netem_capable`'s sentence
    before any host is contacted. A placement host *lab* cannot resolve
    raises its own reason first (:func:`~otto.link.placement.first_unflagged_host`).

    An in-path link (``link.impair`` set) returns ``None``: which of the
    middlebox's interfaces faces each endpoint is decided by subnet-matching
    its live address table, and guessing is not available.

    Every other link is placed on the interface named by the end that
    carries each direction (:func:`~otto.link.placement.link_ways`): its
    origin, or the one end that can be impaired. An end that names none
    lands on the one interface its host declares. When its host declares
    several, otto cannot place the end and files the sentence saying so in
    :attr:`~otto.link.placement.EndpointPlan.refused`, so a change refuses it
    and a clear or a read reports it. When its host declares none, the
    direction is left in :attr:`~otto.link.placement.EndpointPlan.unnamed`
    for the route lookup (:func:`otto.link.route.resolve_unnamed_end`).

    *clearing* marks a call that removes state: a direction whose placement host
    lacks the flag is dropped rather than refused, because otto never
    impairs it. Only when nothing is left is the link refused.
    """
    ensure_not_local_link(link)
    ways = link_ways(lab, link)
    if clearing:
        directions = _flagged_for_clearing(lab, link, directions, ways)
    else:
        unflagged = first_unflagged_host(lab, link, directions)
        if unflagged is not None:
            raise ValueError(not_netem_capable(unflagged, lab=lab))
    if link.impair:
        return None
    plan = endpoint_plan(link, directions, ways)
    placements = list(plan.placements)
    unnamed: list[FlowDirection] = []
    refused: dict[FlowDirection, str] = {}
    for direction in plan.unnamed:
        host_id = placed_end(link, direction, ways[direction]).host
        try:
            interface = _declared_on(lab, host_id)
        except _SeveralDeclaredError as several:
            refused[direction] = str(several)
            continue
        if interface is None:
            unnamed.append(direction)
        else:
            placements.append(Placement(host_id, interface, direction, way=ways[direction]))
    order = list(FlowDirection)
    placements.sort(key=lambda p: order.index(p.direction))
    return EndpointPlan(placements=placements, unnamed=unnamed, refused=refused, ways=ways)


class _SeveralDeclaredError(ValueError):
    """An end naming no interface on a host that declares several."""


def _declared_on(lab: Any, host_id: str) -> str | None:
    """Return the one interface the host *host_id* declares, or ``None`` for none.

    A host the lab cannot resolve gives ``None``: the live half then raises
    the lab's own reason for it.
    """
    try:
        host = lab_host(lab, host_id)
    except ValueError:
        return None
    try:
        return declared_interface(host_id, addressing_of_host(host))
    except ValueError as several:
        raise _SeveralDeclaredError(
            f"{several}; declare the link with the interface it uses"
        ) from several


def lab_placements(
    lab: Any, link: Link, directions: Collection[FlowDirection], *, clearing: bool = False
) -> list[Placement] | None:
    """Placements *link* gets from lab data alone, or ``None`` when only a device could say.

    :func:`lab_endpoint_plan`, for a caller with no host to ask: an end whose
    host declares no interface raises, since only a route lookup could place
    it.
    """
    plan = lab_endpoint_plan(lab, link, directions, clearing=clearing)
    if plan is None:
        return None
    if plan.refused:
        raise ValueError(next(iter(plan.refused.values())))
    if plan.unnamed:
        direction = plan.unnamed[0]
        raise ValueError(unnamed_end_error(link, direction, plan.ways[direction]))
    return plan.placements


def clears_no_site(lab: Any, link: Link) -> bool:
    """Whether a clear of *link* in both directions acts on no site, judged from lab data.

    Asked through the clearing resolution itself (:func:`lab_endpoint_plan`
    with ``clearing=True``), the one a repair sweep places through, so a sweep
    and anything that filters its refusals cannot disagree about which links
    it could have acted on. A link with one flagged end keeps that end and is
    not "no site", whether the end names its interface or is placed by route;
    a local link, or a link with no flagged placement host, is. A placement host
    *lab* cannot resolve answers False: otto could not look, which is not the
    same as nothing of otto's being there.
    """
    try:
        for host_id in placement_host_ids(link, BOTH_DIRECTIONS, link_ways(lab, link)):
            lab_host(lab, host_id)
    except ValueError:
        return False
    try:
        lab_endpoint_plan(lab, link, BOTH_DIRECTIONS, clearing=True)
    except ValueError:
        return True
    return False


def has_no_flagged_host(lab: Any, link: Link) -> bool:
    """Whether lab data says a sweep has nothing to ask about *link*.

    True when every placement host of *link*, in both directions, resolves in
    *lab* and none is marked ``netem_capable``: otto never impairs such a
    link, so a sweep passes it over without contacting anything and without
    naming it as declined. A local link, or one with a placement host *lab*
    cannot resolve, is left to the sweep's own refusals.
    """
    if local_role(link) is not LocalRole.NONE:
        return False
    try:
        ids = placement_host_ids(link, BOTH_DIRECTIONS, link_ways(lab, link))
        hosts = [lab_host(lab, host_id) for host_id in ids]
    except ValueError:
        return False
    return not any(is_netem_capable(host) for host in hosts)
