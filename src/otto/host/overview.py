"""One host, as the lab inspection verbs name it: the builder and the block of its record.

The record, :class:`~otto.host.host.HostOverview`, lives beside the
:class:`~otto.host.host.Host` protocol whose ``describe`` returns it, so the
host class loads without this module. :func:`host_overview` reads a built
host without contacting it, and :func:`draw_host_block` draws the record the
one way every verb shows a host: its id and kind, with its address, transports
and products beneath. Cells are strings (and lists of strings); every cell is
drawn as a :class:`rich.text.Text`, so a bracket in a host id or a product name
prints as written.
"""

from typing import TYPE_CHECKING, Any

from .errors import ReachFailure
from .host import Host, HostOverview

if TYPE_CHECKING:
    from rich.tree import Tree

LOCAL_ADDRESS = "this machine"
"""The address cell of the built-in ``local`` host, which otto reaches without a network."""

DETAIL_LEVEL = 2
"""The tree level holding a host's address, transports and products, and each link."""


def shows_details(depth: int) -> bool:
    """Whether a drawing opened *depth* levels shows the details at :data:`DETAIL_LEVEL`.

    ``0`` opens every level. The one decision for a host block's details and
    the lab tree's links.
    """
    return depth == 0 or depth >= DETAIL_LEVEL


def _address(host: Any) -> str:
    ip = getattr(host, "ip", None)
    if isinstance(ip, str) and ip:
        hop = getattr(host, "hop", None)
        return f"{ip} (via {hop})" if hop else ip
    parent = getattr(host, "parent", None)
    if parent is not None:
        container = getattr(host, "service", "") or getattr(host, "name", "")
        where = f"on {getattr(parent, 'id', '?')}"
        return f"container {container} {where}" if container else f"container {where}"
    from .local_host import LocalHost  # local: keeps the host graph off this import

    return LOCAL_ADDRESS if isinstance(host, LocalHost) else ""


def _transports(host: Any) -> list[str]:
    return [
        value
        for value in (getattr(host, "term", None), getattr(host, "transfer", None))
        if isinstance(value, str) and value
    ]


def host_overview(host: "Host") -> HostOverview:
    """Return *host* as a :class:`~otto.host.host.HostOverview`, contacting nothing."""
    return HostOverview(
        id=host.id,
        kind=type(host).__name__,
        address=_address(host),
        transports=_transports(host),
        products=[product.name for product in getattr(host, "products", [])],
    )


def reach_path(host: "Host") -> "list[str] | ReachFailure":
    """Return the host ids from otto outward to *host*, ending with it, or why there is none.

    Contacts nothing. Per kind of host:

    - a :class:`~otto.host.remote_host.RemoteHost`: the ids of its
      :meth:`~otto.host.remote_host.RemoteHost.session_dials`, then the host,
      appended only when the last dial is not already it (a ``dial: ssh``
      console host's dials end at its console server, so it sits under it);
    - a container: its parent's path, then the container; a parent other
      than the built-in runner that is no host of its lab
      (:func:`~otto.host.remote_host.resolved_lab`) is an ``unknown_parent``
      failure, a parent with no lab to check it in is taken as it is, and a
      parent's own failure is the container's;
    - the built-in ``local`` host (``otto.host.builtin_hosts.is_builtin_host``):
      empty, as otto runs there;
    - any other host: itself alone.

    The failures are the records the dial walk's exceptions carry.
    """
    from .builtin_hosts import is_builtin_host
    from .docker_host import DockerContainerHost
    from .errors import ConsoleError, HopCycleError, UnknownHopError
    from .remote_host import RemoteHost, resolved_lab

    if isinstance(host, RemoteHost):
        try:
            ids = [dial.host_id for dial in host.session_dials()]
        except (HopCycleError, UnknownHopError) as exc:
            return exc.failure
        except ConsoleError as exc:
            if exc.failure is None:
                raise
            return exc.failure
        return ids if ids and ids[-1] == host.id else [*ids, host.id]
    if isinstance(host, DockerContainerHost):
        parent = host.parent
        if not is_builtin_host(parent):
            lab = resolved_lab(parent)
            # No lab to check the parent in: trusted, as a remote host with
            # none dials itself alone (``RemoteHost.session_dials``).
            if lab is not None and parent.id not in lab.hosts:
                return ReachFailure("unknown_parent", (parent.id,))
        above = reach_path(parent)
        if isinstance(above, ReachFailure):
            return above
        return [*above, host.id]
    if is_builtin_host(host):
        return []
    return [host.id]


def draw_host_block(record: HostOverview, depth: int) -> "Tree":
    """Draw *record*: its id and kind, and below them its address, transports and products.

    The details open when :func:`shows_details` says so for *depth*.
    """
    from rich.text import Text
    from rich.tree import Tree

    label = Text(record.id, style="bold cyan")
    label.append(f"  {record.kind}", style="dim")
    branch = Tree(label, guide_style="dim")
    if not shows_details(depth):
        return branch
    for key, value in (
        ("address", record.address),
        ("transports", ", ".join(record.transports)),
        ("products", ", ".join(record.products)),
    ):
        if value:
            row = Text(f"{key}: ", style="dim")
            row.append(value)
            branch.add(row)
    return branch
