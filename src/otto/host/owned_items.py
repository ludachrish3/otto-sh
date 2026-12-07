"""Which of a project's products (or dev tools) land on which hosts: :class:`OwnedItems`.

The question a :class:`~otto.project.ProjectActions` override asks before it
installs a chosen subset -- "which of my products go on which host, and which
hosts carry ``agent``?" -- answered from configuration alone. Built by
:meth:`~otto.context.ProjectContextView.products` and
:meth:`~otto.context.ProjectContextView.dev_tools` from the same fleet walk the
default bodies use, and read through each host's own ``_owned_products`` /
``_owned_dev_tools`` -- the readers the host verbs and the wave runner
(``otto.host.waves``) use -- so a host class that narrows them is described as
the run walks it.

NOT A ``dict``. A host is a dataclass compared by value, so it is unhashable;
the view keeps the fleet's order as ``(host, items)`` pairs and offers the
mapping-shaped reads over them, finding a host by its id.
"""

from collections.abc import Callable, Iterable, Iterator
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar

from typing_extensions import final, override

if TYPE_CHECKING:
    from .dev_tool import DevTool
    from .host import Host
    from .product import Product

__all__ = ["OwnedItems"]


class _Named(Protocol):
    """What the view reads off an item: its name (a product's or a dev tool's)."""

    @property
    def name(self) -> str: ...


ItemT = TypeVar("ItemT", bound=_Named)
"""The item type an :class:`OwnedItems` holds: a product or a dev tool."""


def _host_id(host: "Host | str") -> str:
    """Return *host*'s id; a string is taken as an id already."""
    return host if isinstance(host, str) else host.id


@final
class OwnedItems(Generic[ItemT]):
    """One project's products (or dev tools), host by host, in fleet order.

    Each entry pairs a host with the items this project owns on it, in
    declaration order -- the order the default install walks them. A host that
    carries none of the project's items has no entry. Iterating yields the hosts.
    A host is found by its id, so a copy of a fleet host (an option-override
    walk yields one) finds the same entry.

    A snapshot of configuration: it never contacts a host, and whether an item is
    *installed* is still :meth:`~otto.host.Product.is_installed`'s answer. A host
    that a ``creates_hosts`` product brings up during install is not in a view
    taken before that install ran (the default install lists the fleet again
    after the creating phase); ask again afterwards. A container whose stack is
    stopped is listed, though the default bodies pass it over.

    Built by :meth:`~otto.context.ProjectContextView.products` and
    :meth:`~otto.context.ProjectContextView.dev_tools`; not constructed directly.
    Compared by identity, like the hosts it holds cannot be hashed by value.
    """

    __slots__ = ("_entries",)

    def __init__(self, entries: "Iterable[tuple[Host, list[ItemT]]]") -> None:
        """Hold *entries*, ``(host, items)`` per host with at least one item, in fleet order."""
        self._entries: tuple[tuple[Host, tuple[ItemT, ...]], ...] = tuple(
            (host, tuple(items)) for host, items in entries
        )

    def items(self) -> "list[tuple[Host, list[ItemT]]]":
        """Return the ``(host, items)`` pairs, in fleet order (as ``dict.items()`` pairs)."""
        return [(host, list(owned)) for host, owned in self._entries]

    def hosts(self) -> "list[Host]":
        """Return the hosts carrying at least one item, in fleet order."""
        return [host for host, _ in self._entries]

    def for_host(self, host: "Host | str") -> list[ItemT]:
        """Return the items on *host* (a host or its id); ``[]`` when it carries none."""
        key = _host_id(host)
        for candidate, owned in self._entries:
            if candidate.id == key:
                return list(owned)
        return []

    def hosts_for(self, name: str) -> "list[Host]":
        """Return the hosts carrying the item called *name*, in fleet order; ``[]`` for none."""
        return [host for host, owned in self._entries if any(item.name == name for item in owned)]

    def names(self) -> list[str]:
        """Return the distinct item names, in order of first appearance across the fleet."""
        return list(dict.fromkeys(item.name for _, owned in self._entries for item in owned))

    def __iter__(self) -> "Iterator[Host]":
        """Iterate the hosts, in fleet order (as iterating a mapping yields its keys)."""
        return iter(self.hosts())

    def __len__(self) -> int:
        """Return the number of hosts carrying at least one item."""
        return len(self._entries)

    def __contains__(self, host: object) -> bool:
        """Whether *host* (a host or its id) carries at least one item."""
        key = host if isinstance(host, str) else getattr(host, "id", None)
        return any(candidate.id == key for candidate, _ in self._entries)

    @override
    def __repr__(self) -> str:
        """Show each host id with its item names."""
        shown = ", ".join(
            f"{host.id}: [{', '.join(item.name for item in owned)}]"
            for host, owned in self._entries
        )
        return f"OwnedItems({{{shown}}})"


def _collect(hosts: "Iterable[Host]", read: "Callable[[Host], list[ItemT]]") -> "OwnedItems[ItemT]":
    """Build the view from *read*'s answer for each host, keeping hosts that carry any."""
    return OwnedItems((host, owned) for host in hosts if (owned := read(host)))


def read_owned_products(host: "Host", owner: str | None) -> "list[Product]":
    """Return *host*'s *owner*-scoped products as the host verbs and the wave runner read them.

    Through the host's own ``_owned_products``, so a class that specialises it
    is read the way the run walks it; a ``Host`` that is no ``BaseHost`` (and so
    has no such method) is scoped by the same filter.
    """
    from .product import _owned_by

    own = getattr(host, "_owned_products", None)
    return own(owner) if own is not None else _owned_by(host.products, owner)


def read_owned_dev_tools(host: "Host", owner: str | None) -> "list[DevTool]":
    """Return *host*'s *owner*-scoped dev tools, the twin of :func:`read_owned_products`."""
    from .product import _owned_by

    own = getattr(host, "_owned_dev_tools", None)
    return own(owner) if own is not None else _owned_by(host.dev_tools, owner)


def owned_products_of(hosts: "Iterable[Host]", owner: str) -> "OwnedItems[Product]":
    """Return *owner*'s products on each of *hosts*, read as the host verbs read them."""
    return _collect(hosts, lambda host: read_owned_products(host, owner))


def owned_dev_tools_of(hosts: "Iterable[Host]", owner: str) -> "OwnedItems[DevTool]":
    """Return *owner*'s dev tools on each of *hosts*, read as the host verbs read them."""
    return _collect(hosts, lambda host: read_owned_dev_tools(host, owner))
