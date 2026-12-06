"""Which placements lab data alone gives a link.

One function, :func:`lab_placements`, answers the question for every caller
that has no device to read: the real run, the dry run and ``otto link check``.
Nothing here contacts a host. The lab is read for one fact only, whether each
placement host is marked ``netem_capable``, and that is judged here, ahead of
every host command. An in-path link, whose placements only the middlebox's
live address table can name, comes back as ``None`` so each caller can do its
own reading.
"""

from collections.abc import Collection
from typing import Any

from .model import Link
from .placement import (
    BOTH_DIRECTIONS,
    FlowDirection,
    LocalRole,
    Placement,
    endpoint_placements,
    ensure_not_local_link,
    first_unflagged_host,
    is_netem_capable,
    lab_host,
    local_role,
    not_netem_capable,
    origin_end,
    placement_host_ids,
    unnamed_origins,
)


def clearable_directions(
    link: Link, directions: Collection[FlowDirection]
) -> frozenset[FlowDirection]:
    """Narrow *directions* to those whose origin endpoint names an interface.

    A bare endpoint could never have been impaired —
    :func:`~otto.link.placement.endpoint_placements` refuses to place there —
    so the direction provably holds no otto state and dropping it loses
    nothing. Dropping rather than raising is what lets a clear finish the
    OTHER direction: ``impair --from <the named end>`` against a link whose far
    end is bare is explicitly supported (:func:`~otto.link.placement.impairment_refusal`
    documents it), and a bare far end used to make the resulting impairment
    unrepairable — ``repair`` resolves both directions and died on the one that
    could hold nothing.

    When NO direction survives there is nothing to clear anywhere, and the link
    is refused as before so ``repair --all`` still skips it and names it.
    """
    unnamed = unnamed_origins(link, directions)
    named = frozenset(directions) - frozenset(unnamed)
    if not named:
        bare = ", ".join(repr(origin_end(link, d).host) for d in unnamed)
        raise ValueError(
            f"link {link.id!r}: no endpoint names an interface ({bare}) — "
            "nothing could have been impaired here (spec §4)"
        )
    return named


def _flagged_for_clearing(
    lab: Any, link: Link, directions: Collection[FlowDirection]
) -> frozenset[FlowDirection]:
    """Narrow *directions* to those a clear may contact: their placement host is flagged.

    An endpoint direction whose origin host lacks ``netem_capable`` is dropped,
    as a bare origin is dropped by :func:`clearable_directions`: otto never
    impairs such a host, so it is never asked. A direction whose origin the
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
            host = lab_host(lab, origin_end(link, direction).host)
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


def lab_placements(
    lab: Any, link: Link, directions: Collection[FlowDirection], *, clearing: bool = False
) -> list[Placement] | None:
    """Placements *link* gets from lab data alone, or ``None`` when only a device could say.

    The local-host refusal runs first, so every caller refuses a local link
    for the same reason and with the same message. Then the gate: every
    placement host must be marked ``netem_capable`` in *lab*, or the link is
    refused with :func:`~otto.link.placement.not_netem_capable`'s sentence
    before any host is contacted. A placement host *lab* cannot resolve
    raises its own reason first (:func:`~otto.link.placement.first_unflagged_host`).

    An in-path link (``link.impair`` set) returns ``None``: which of the
    middlebox's interfaces faces each endpoint is decided by subnet-matching
    its live address table, and guessing is not available. Every other link
    is placed on the interface each direction's origin endpoint declares.

    *clearing* marks a call that removes state: a direction whose origin host
    lacks the flag, or whose origin endpoint names no interface, is dropped
    rather than refused (:func:`clearable_directions`), because otto could
    never have impaired it. Only when nothing is left is the link refused.
    """
    ensure_not_local_link(link)
    if clearing:
        directions = _flagged_for_clearing(lab, link, directions)
    else:
        unflagged = first_unflagged_host(lab, link, directions)
        if unflagged is not None:
            raise ValueError(not_netem_capable(unflagged, lab=lab))
    if link.impair:
        return None
    return endpoint_placements(
        link, clearable_directions(link, directions) if clearing else directions
    )


def clears_no_site(lab: Any, link: Link) -> bool:
    """Whether a clear of *link* in both directions acts on no site, judged from lab data.

    Asked through the clearing resolution itself (:func:`lab_placements` with
    ``clearing=True``), the one a repair sweep places through, so a sweep and
    anything that filters its refusals cannot disagree about which links it
    could have acted on. A link with one named end, or one flagged end, keeps
    that end and is not "no site"; a local link, a link with no flagged
    placement host, or one whose ends name no interface is. A placement host
    *lab* cannot resolve answers False: otto could not look, which is not the
    same as nothing of otto's being there.
    """
    try:
        for host_id in placement_host_ids(link, BOTH_DIRECTIONS):
            lab_host(lab, host_id)
    except ValueError:
        return False
    try:
        lab_placements(lab, link, BOTH_DIRECTIONS, clearing=True)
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
        hosts = [lab_host(lab, host_id) for host_id in placement_host_ids(link, BOTH_DIRECTIONS)]
    except ValueError:
        return False
    return not any(is_netem_capable(host) for host in hosts)
