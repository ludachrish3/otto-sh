"""What one host has of otto's on its interfaces, read without asking the lab.

Two readers, one for what the host sends and one for what it receives. Each
returns what every single read gave, its :class:`~otto.link.sitecore.SiteView`
or its failure, so no caller has to read again. What a failure means, and which
devices are left unread because a link check may be using them, is for the
caller: :mod:`otto.link.manage` decides it for a whole lab, and
:mod:`otto.link.host_form` for the host alone.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from typing_extensions import final

from ..host.errors import is_unreachable_host_error
from ..host.loop_owner import LOOP_ERRORS
from .params import ImpairmentParams, LinkImpairer, ScopedState, selector_order
from .placement import LinkInfo
from .receive import HookKind, OwnDevice, is_reserved_name, owns_root, read_all_qdiscs
from .roots import Ownership
from .site import Site, Way, site_on
from .sitecore import SiteView, view_site


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SiteReading:
    """What one read of an interface, or of a device of otto's, gave."""

    site: Site
    """The interface and the way across it. A device that serves no interface stands for itself."""

    own: OwnDevice | None = None
    """The device of otto's that was to be read; ``None`` for what an interface sends."""

    view: SiteView | None = None
    """What is there; ``None`` when the read failed, or when there was nothing to read."""

    failure: Exception | None = None
    """Why it could not be read."""

    @property
    def serves_none(self) -> bool:
        """Whether :attr:`site` is a device of otto's that serves no interface: nothing to read."""
        return self.view is None and self.failure is None


def is_failed_read(error: Exception, *, host_scan: bool) -> bool:
    """Whether *error* says that a read of a host failed, so that the other reads still count.

    For the lab's callers that is every ``RuntimeError``. With *host_scan*
    (:func:`read_sent`) it is also a connection that ended, whatever class the
    host stack has for it. It is then neither a program error nor one over the
    event loop, though each is a ``RuntimeError``.
    """
    if not host_scan:
        return isinstance(error, RuntimeError)
    if isinstance(error, (NotImplementedError, *LOOP_ERRORS)):
        return False
    return isinstance(error, RuntimeError) or is_unreachable_host_error(error)


async def read_sent(
    host: Any,
    impairer: LinkImpairer,
    *,
    without: Collection[Site] = (),
    host_scan: bool = False,
    links: Mapping[str, LinkInfo] | None = None,
) -> list[SiteReading]:
    """Read each interface of *host* that may send through a tree of otto's.

    One command for the whole host names the candidates, and each is then
    judged by the mark on it alone. A site in *without* is not read. The
    impairer has to say that its trees can be told apart like this
    (:attr:`~otto.link.params.LinkImpairer.supports_host_scan`).

    A candidate that cannot be read is in the answer with its failure. When the
    listing itself fails there is no answer, and that is raised.

    An answer that does not say what is there is a failed read, the listing's
    too: it may lack an impairment, or what somebody else has under one
    (:func:`~otto.link.sitecore.read_tree`).

    *host_scan* is for a caller that reports on this one host, and loses the most
    when a read ends the call. A connection that ends in the middle is then the
    failure of that read, whatever the host stack raised for it
    (:func:`is_failed_read`).

    *links* are the interfaces of a container, whose commands name each by its index.

    Raises:
        CommandRejectedError: *host* refuses the listing. With
            ``no_such_command`` set, the account cannot run ``tc`` at all.
        LinkCommandFailedError: the listing does not say what is there.
        LinkHostUnreachableError: *host* did not answer it to the end.
    """
    found: list[SiteReading] = []
    candidates = await _candidates(host, impairer)
    for site in (site_on(host, netdev, links=links) for netdev in candidates):
        if site in without:
            continue
        try:
            view = await view_site(host, impairer, site, ownership=Ownership.MARK, complete=True)
        except Exception as e:
            if not is_failed_read(e, host_scan=host_scan):
                raise
            found.append(SiteReading(site=site, failure=e))
        else:
            found.append(SiteReading(site=site, view=view))
    return found


async def _candidates(host: Any, impairer: LinkImpairer) -> list[str]:
    """Return the interfaces of *host* that may hold a tree of otto's, from one read of all.

    Those with a root of a kind and handle *impairer* writes. Whether it has the
    shape too is for the read of the interface to say, because this answer can end in
    the middle of a root. Interfaces with a reserved name are left out
    (:func:`~otto.link.receive.is_reserved_name`).

    Only ``tc``'s own names will do. ``ip`` writes ``if17@blue`` for an
    interface of that name and for ``if17`` above ``blue``, and ``tc`` takes an
    ``if17`` that is not there for the interface with that index.
    """
    return [
        netdev
        for netdev, qdiscs in (await read_all_qdiscs(host, strict=True)).items()
        if owns_root(impairer, qdiscs) and not is_reserved_name(netdev)
    ]


async def read_received(
    host: Any,
    impairer: LinkImpairer,
    owned: list[OwnDevice],
    *,
    host_scan: bool = False,
    links: Mapping[str, LinkInfo] | None = None,
) -> list[SiteReading]:
    """Read what each of the *owned* devices of otto's does on *host*: one reading for each.

    The caller took *owned* from one listing of the host's devices, less those
    that must not be read. A device that serves no interface has nothing to
    read. No link stands behind such a device, so its tree is judged by the mark
    alone, and an answer that does not say what is there is always a failed read:
    it may lack what somebody else has on the device. *host_scan*
    and *links* are :func:`read_sent`'s.
    """
    found: list[SiteReading] = []
    for own in owned:
        if own.trial or own.netdev is None:
            found.append(SiteReading(site=Site(host.id, own.name), own=own))
            continue
        site = site_on(host, own.netdev, Way.IN, links=links)
        try:
            view = await view_site(host, impairer, site, ownership=Ownership.MARK, complete=True)
        except Exception as e:
            # A ValueError is a tree the impairer cannot make sense of.
            if not (isinstance(e, ValueError) or is_failed_read(e, host_scan=host_scan)):
                raise
            found.append(SiteReading(site=site, own=own, failure=e))
        else:
            found.append(SiteReading(site=site, own=own, view=view))
    return found


def is_for_a_sweep(reading: SiteReading) -> bool:
    """Whether a sweep removes what *reading* found.

    That is an impairment with otto's mark, or a device of otto's that nothing keeps.
    One that serves no interface was not read, and says nothing.
    """
    view = reading.view
    if view is None:
        return False
    if reading.site.way is Way.OUT:
        return is_ottos_tree(view.tree)
    return view.tree.kind in ("whole", "scoped") or not view.kept


def unproven_effect(view: SiteView) -> str:
    """Say what otto's device in *view* is impaired with, when nothing shows what gets there.

    ``""`` when nothing is impaired there, or when otto's own redirect comes first:
    only that sends the device all that is received. A mirror sends copies, a filter
    before the redirect takes packets away, and what else is in the hook may be of a
    kind that otto does not read.
    """
    side, outputs = view.side, view.outputs
    if side is None or outputs is None or side.takes_all or side.hook is not HookKind.FOREIGN:
        return ""
    if outputs.state.kind not in ("whole", "scoped"):
        return ""
    return (
        f"otto's device {view.device} with {_impaired_text(outputs.state)}, "
        "but whether anything received goes through it could not be determined"
    )


def _impaired_text(tree: ScopedState) -> str:
    """Return the impairments of *tree* in words."""

    def said(params: ImpairmentParams) -> str:
        return params.describe() or "parameters that tc does not show"

    if tree.whole is not None:
        return said(tree.whole)
    return ", ".join(
        f"{said(tree.selectors[selector][1])} on {selector.describe()}"
        for selector in sorted(tree.selectors, key=selector_order)
    )


def is_ottos_tree(state: ScopedState) -> bool:
    """Whether *state* is a tree otto wrote, recognizable on its own.

    A whole root with otto's handle, otto's scoped layout, or a guarded root
    left with no impairment. Never a legacy unmarked root, never foreign.
    """
    if state.kind == "whole":
        return not state.legacy
    if state.kind == "scoped":
        return True
    return state.kind == "clean" and state.guard is not None
