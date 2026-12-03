"""Which placements lab data alone gives a link.

One function, :func:`lab_placements`, answers the question for every caller
that has no device to read: the real run, the dry run and ``otto link check``.
Nothing here contacts a host and nothing needs a lab; an in-path link, whose
placements only the middlebox's live address table can name, comes back as
``None`` so each caller can do its own reading.
"""

from collections.abc import Collection

from .model import Link
from .placement import (
    FlowDirection,
    Placement,
    endpoint_placements,
    ensure_not_local_link,
    origin_end,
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


def lab_placements(
    link: Link, directions: Collection[FlowDirection], *, clearing: bool = False
) -> list[Placement] | None:
    """Placements *link* gets from lab data alone, or ``None`` when only a device could say.

    The local-host refusal runs first, so every caller refuses a local link
    for the same reason and with the same message. An in-path link
    (``link.impair`` set) returns ``None``: which of the middlebox's
    interfaces faces each endpoint is decided by subnet-matching its live
    address table, and guessing is not available. Every other link is placed
    on the interface each direction's origin endpoint declares.

    *clearing* marks a call that removes state: a direction whose origin
    endpoint names no interface is dropped rather than refused
    (:func:`clearable_directions`), because it could never have been impaired.
    """
    ensure_not_local_link(link)
    if link.impair:
        return None
    return endpoint_placements(
        link, clearable_directions(link, directions) if clearing else directions
    )
