"""Whether otto may write to a device's root qdisc now: what is there, and whose it is.

Three questions are kept apart. :func:`root_kind` says what one complete read
found. :class:`Ownership` says by what a tree counts as otto's.
:func:`may_write` joins both with what otto wants to do, and is the one place
that knows the answer.
"""

import enum

from .netem import is_receive_hook
from .params import LinkImpairer, ScopedState
from .receive import has_root, is_lone_root, owns_root


class Ownership(enum.Enum):
    """By what a tree on an interface counts as otto's."""

    LINK = "link"
    """A link of the lab places there, so a netem root without otto's mark, as an earlier otto
    made it, is otto's as well."""

    MARK = "mark"
    """Only otto's own mark says so."""


class RootKind(enum.Enum):
    """What one read found at the root of a device."""

    NONE = "none"
    """There is no root, or only the one the kernel put there by itself."""

    OURS = "ours"
    """A whole tree that otto writes, or its guard alone."""

    EMPTY = "empty"
    """The root of otto's for impaired ports, with nothing in it. It may be anybody's."""

    PARTS = "parts"
    """A tree that is not whole, of which every part is one that otto writes."""

    UNSURE = "unsure"
    """A tree that is not whole, and the impairer cannot tell whose its parts are. A link that
    places there takes it for otto's on a device of otto's own that nothing is redirected to."""

    UNMARKED = "unmarked"
    """What otto writes, on a root without its mark."""

    SHARED = "shared"
    """Otto's netem root or the kernel's own, with a qdisc of somebody's under it."""

    ALTERED = "altered"
    """A root of the kind and handle otto writes, with a part or a shape that it does not."""

    FOREIGN = "foreign"
    """Any other root."""


class Write(enum.Enum):
    """What otto wants to do to a root."""

    PUT = "put"
    """Set a root of its own over what is there."""

    REMOVE = "remove"
    """Delete what is there."""


def root_kind(
    impairer: LinkImpairer,
    *,
    qdisc: str,
    filters: str,
    state: ScopedState,
    whole_only: bool = False,
) -> RootKind:
    """Say what is at the root of a device, from a read that succeeded.

    *qdisc* and *filters* are what the host printed. *state* is what *impairer*
    made of them, before anybody's ownership turned it into a foreign one. With
    *whole_only* that was by the read that knows whole impairments alone. It
    also says "nothing" of a root that it does not know.
    """
    clean = state.kind == "clean" and state.guard is None
    if clean and not has_root(qdisc):
        return RootKind.SHARED if _has_child_of_somebody(qdisc) else RootKind.NONE
    if not owns_root(impairer, qdisc):
        return _without_the_mark(impairer, state, clean=clean)
    if state.kind == "foreign":
        ottos = impairer.owns_parts(qdisc_output=qdisc, filter_output=filters)
        if ottos is None:
            return RootKind.UNSURE
        return RootKind.PARTS if ottos else RootKind.ALTERED
    if clean:
        return RootKind.ALTERED if whole_only else RootKind.EMPTY
    return RootKind.SHARED if is_shared(impairer, qdisc=qdisc, state=state) else RootKind.OURS


def _without_the_mark(impairer: LinkImpairer, state: ScopedState, *, clean: bool) -> RootKind:
    """Say what a root is that has none of *impairer*'s own texts.

    An impairer that names no such text has no mark at all. What it reads is
    then all there is to go by, and it cannot tell its parts from others'.
    """
    if not impairer.own_roots:
        return RootKind.UNSURE if state.kind == "foreign" else RootKind.UNMARKED
    return RootKind.FOREIGN if clean or state.kind == "foreign" else RootKind.UNMARKED


def is_shared(impairer: LinkImpairer, *, qdisc: str, state: ScopedState) -> bool:
    """Whether a whole impairment has a qdisc under it that otto did not hang there.

    Deleting or replacing the root takes that along. A guarded one, and a tree of
    ports, reads as somebody else's then.
    """
    lone = state.kind != "whole" or state.guard is not None or is_lone_root(qdisc)
    return bool(impairer.own_roots) and not lone


def _has_child_of_somebody(qdisc: str) -> bool:
    """Whether a qdisc hangs under the kernel's own root that the kernel did not put there.

    The kernel gives its own the handle ``0:``.
    """
    lines = [line.split() for line in qdisc.splitlines() if line.startswith("qdisc ")]
    return any(
        words[2:3] != ["0:"] and "root" not in words[3:4]
        for words in lines
        if not is_receive_hook(words)
    )


def may_write(
    kind: RootKind,
    write: Write,
    ownership: Ownership,
    *,
    own_device: bool,
    detached: bool,
    begun: bool,
) -> bool:
    """Whether otto may do *write* to a root of this *kind*.

    *own_device* is an ``ifb`` device of otto's own, and *detached* says that a
    read proved nothing is redirected to it. No read proves that while the
    interface has a hook of somebody else's. *begun* says that this change may already have
    sent a command that changes the tree.

    Where there is no root there is nothing to remove, and the answer to
    ``REMOVE`` is no.

    Four places decide something beside this table. For a link, whether otto's
    device stays is for :func:`~otto.link.sitecore.view_site` to say, by the
    hook and by foreign parts on the device. A take-down deletes every
    root of otto's kind and handle when the device goes as well, since the root
    goes with it. The clean-up of a rollback removes less: a root that shows no
    mark, or that was as empty before, stays. And an expire timer has only its
    script to go by, which looks for a root of the kind it was started for.
    """
    match kind:
        case RootKind.NONE:
            return write is Write.PUT
        case RootKind.OURS:
            return True
        case RootKind.EMPTY:
            return write is Write.PUT or begun or own_device
        case RootKind.PARTS:
            return begun or (own_device and detached)
        case RootKind.UNSURE:
            return begun or (own_device and detached and ownership is Ownership.LINK)
        case RootKind.UNMARKED:
            return ownership is Ownership.LINK and not own_device
        case RootKind.SHARED:
            return ownership is Ownership.LINK
        case RootKind.ALTERED | RootKind.FOREIGN:
            return False


def is_kernels(root: RootKind, state: ScopedState) -> bool:
    """Whether a device has no *root* but the kernel's own, whatever hangs under that."""
    return root is RootKind.NONE or (root is RootKind.SHARED and state.kind == "clean")
