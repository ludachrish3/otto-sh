"""The types that name one interface on one host, and what is known about it.

A :class:`Site` is the place an impairment lives (a host, a netdev and the
direction of traffic it shapes); a :class:`SiteRecord` is what was verified
there; an :class:`Owner` is who asked, in words for error text: a link
(:class:`SiteOwner`) or the host itself (:class:`HostOwner`). None of them
reads or changes a host: the functions in :mod:`otto.link.sitecore` do.
"""

import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from typing_extensions import final

from .model import TargetId, Way
from .params import ImpairmentParams, Selector
from .placement import taken_for
from .target import enters_network

if TYPE_CHECKING:
    from .placement import LinkInfo, Placement
    from .sentinel import ImpairTimer

__all__ = [
    "HostOwner",
    "Owner",
    "Site",
    "SiteOwner",
    "SiteRecord",
    "TargetId",
    "Way",
    "host_repair_line",
    "repair_line",
    "selector_args",
    "site_of",
    "site_on",
]


@final
@dataclass(frozen=True, slots=True)
class Site:
    """One interface on one host, and the way across it."""

    host_id: str
    netdev: str
    """Its own name, once the host's devices were read (:func:`~.receive.site_named`)."""
    way: Way = Way.OUT

    typed: str = field(default="", compare=False)
    """The other name of it that somebody gave, for messages only. Empty when it was its own."""

    links: "Mapping[str, LinkInfo] | None" = field(default=None, compare=False, repr=False)
    """The host's devices, to tell whose a timer is; ``None`` when it could not list them."""

    target: TargetId | None = field(default=None, kw_only=True)
    """Which interface of which container it is; ``None`` for an interface of any other host."""

    @property
    def address(self) -> str:
        """The interface as a command names it, by its index in a container and else by its name."""
        return self.netdev if self.target is None else self.target.address

    def dev(self, device: str) -> str:
        """Return what a command calls *device*, the interface itself or otto's device for it.

        Otto's device has the index in its name.
        """
        return self.address if device == self.netdev else device

    def describe(self) -> str:
        """Return ``host/netdev``, with `` (in)`` for what it receives."""
        return f"{self.host_id}/{self.typed or self.netdev}{self.way.mark}"

    def is_of(self, timer: "ImpairTimer") -> bool:
        """Whether the script of *timer* acts on this interface, either way across it."""
        return taken_for(timer.netdev, self.links) == self.netdev


@final
@dataclass(frozen=True, slots=True)
class SiteRecord:
    """What was verified present on one :class:`Site` after a change."""

    host_id: str
    netdev: str
    way: Way
    params: ImpairmentParams
    selector: Selector | None = None
    exempt: tuple[str, ...] = ()

    timer: int | None = None
    """The process id of the expire timer that was started and seen; 0 for one that was already
    done when otto looked. ``None`` when none was started."""


def site_of(placement: "Placement", links: "Mapping[str, LinkInfo] | None" = None) -> Site:
    """Return the site a link placement lands on, on a host with the devices *links*."""
    typed = placement._typed  # noqa: SLF001 - messages alone need it, so it is no public field
    return Site(placement.host_id, placement.netdev, placement.way, typed, links)


def site_on(
    host: Any,
    netdev: str,
    way: Way = Way.OUT,
    *,
    index: int = 0,
    typed: str = "",
    links: "Mapping[str, LinkInfo] | None" = None,
) -> Site:
    """Return the site of *netdev*, by its own name, on *host*.

    On a container that is the interface with this *index*, or the one that *links* have for
    the name. Without either nothing is addressed: the site is only for a comparison or
    a message.
    """
    if not enters_network(host):
        return Site(host.id, netdev, way, typed, links)
    if not index and links is not None and netdev in links:
        index = links[netdev].index
    target = TargetId(host.container_id, host.network_file, index)
    return Site(host.id, netdev, way, typed, links, target=target)


def selector_args(selector: Selector | None) -> list[str]:
    """Return the options of a repair command that name *selector*, none for everything."""
    if selector is None:
        return []
    args = ["--port", selector.port_text]
    args += ["--proto", selector.proto] if selector.proto else []
    args += ["--side", selector.side] if selector.side else []
    return args


def repair_line(link: str | None, selector: Selector | None) -> str:
    """Build the exact ``otto link repair`` line that clears *selector* on *link*, or all of it.

    A *link* of ``None`` is the sweep, for where no link places. It takes no
    port. A link's name can be anything, so it is quoted as one word for the
    shell, and one that starts with a dash, which
    :func:`~otto.host.shell_quote.shell_operand` refuses, is written where the
    command takes it for no option.
    """
    if link is None:
        return "otto link repair --all"
    flags = selector_args(selector)
    name = shlex.quote(link)
    words = [*flags, "--", name] if link.startswith("-") else [name, *flags]
    return " ".join(["otto link repair", *words])


def host_impair_example(host_id: str, netdev: str | None) -> str:
    """Build an ``otto host <id> impair`` line that runs as it is, naming *netdev* if given."""
    return _host_impair(host_id, netdev, ["--delay 50"])


def _host_impair(host_id: str, netdev: str | None, words: list[str]) -> str:
    named = [] if netdev is None else _interface_args(netdev)
    return " ".join(["otto host", shlex.quote(host_id), "impair", *named, *words])


def host_impair_line(
    site: Site, params: ImpairmentParams, selector: Selector | None, expire: int | None
) -> str:
    """Build the ``otto host <id> impair`` line that sets *params* on *site*.

    It has *expire* seconds, when it is to have an expire timer.
    """
    from .options import OPTION_OF, spell_number  # only an error text needs it

    amounts = {option: getattr(params, name) for name, option in OPTION_OF.items()}
    amounts["--expire"] = expire
    words = ["--direction", site.way.value]
    for option, amount in amounts.items():
        if amount is not None:
            whole = isinstance(amount, float) and amount.is_integer()
            words += [option, spell_number(int(amount) if whole else amount)]
    return _host_impair(site.host_id, site.netdev, [*words, *selector_args(selector)])


def _interface_args(netdev: str) -> list[str]:
    """Return the options that name *netdev* for one of a host's verbs.

    An interface's name can be anything, so it is quoted as one word for the
    shell, and one that starts with a dash is written so that the command takes
    it for no option.
    """
    if netdev.startswith("-"):
        return [shlex.quote(f"--interface={netdev}")]
    return ["-i", shlex.quote(netdev)]


def host_repair_line(
    host_id: str, netdev: str, way: Way | None = None, selector: Selector | None = None
) -> str:
    """Build the exact ``otto host <id> repair`` line that clears *selector*, or all, on *netdev*.

    *way* is written when one way is meant.
    """
    direction = [] if way is None else ["--direction", way.value]
    words = ["otto host", shlex.quote(host_id), "repair", *_interface_args(netdev), *direction]
    return " ".join([*words, *selector_args(selector)])


def container_repair_scope(host_id: str, parent_id: str) -> str:
    """Say what the :func:`host_repair_line` of the container host *host_id* acts on, and needs.

    The host of a container stands for its service, so its repair goes to every container of
    that service. Each one's network is entered as root on the docker host *parent_id*.
    """
    return (
        f" (it acts on every container of the service of {host_id}, and needs root on its "
        f"docker host {parent_id}: otto runs it there with sudo, unless it logs in as root)"
    )


def host_look_line(host_id: str) -> str:
    """Build the command that lists what is impaired on the host."""
    return f"otto host {shlex.quote(host_id)} impairments"


class Owner(Protocol):
    """Who asked for the change of a site, and every word of an error text that comes from it.

    The functions that change a site know neither links nor a host's verbs, so
    they ask here what a refusal is about and what the user can run.
    """

    @property
    def link_id(self) -> str:
        """The label in an expire timer's tag."""
        ...

    @property
    def finds_timers(self) -> bool:
        """Whether its repair finds an expire timer whose impairment is gone."""
        ...

    @property
    def names_way(self) -> bool:
        """Whether its timers have the way in their tag also for what an interface sends."""
        ...

    @property
    def whole(self) -> str:
        """What an impairment of all ports is called."""
        ...

    @property
    def repairs(self) -> str:
        """What a repair is of, after the word *repair*."""
        ...

    @property
    def look_line(self) -> str:
        """The command that shows what is impaired."""
        ...

    @property
    def both_ways(self) -> str:
        """What follows a repair command that clears both ways though it names none, or ``""``."""
        ...

    def subject(self, site: Site) -> str:
        """Return what already has an impairment that is in the way on *site*."""
        ...

    def place(self, site: Site) -> str:
        """Return where on *site* two selectors collide."""
        ...

    def on(self, site: Site) -> str:
        """Return where the ports of a full tree are, when :meth:`subject` does not say it."""
        ...

    def sends_only_hint(self, host_id: str) -> str:
        """Return the option that impairs only what *host_id* sends."""
        ...

    def unmarked(self, site: Site) -> str:
        """Return the refusal of a netem root without otto's mark on what *site* sends.

        Empty when it is the one of any qdisc that otto did not create.
        """
        ...

    def in_part(self, device: str) -> str:
        """Return the refusal of a tree on *device* that is otto's in part, or ``""`` as above."""
        ...

    def repair_line(self, selector: Selector | None) -> str:
        """Return the command that clears *selector* here, or all of it."""
        ...


@final
@dataclass(frozen=True, slots=True)
class SiteOwner:
    """A link as the :class:`Owner` of a site it places on, or the sweep of all links."""

    link_id: str
    """The timer sentinel's id, and the id error texts print."""

    name: str | None
    """The link's name, or its id, as the collision text and its repair hint print it. ``None``
    where no link places and only a sweep clears the site."""

    direction: str
    """The placement's direction value, printed by the collision text."""

    finds_timers: bool = True
    """Its repair finds an expire timer whose impairment is gone. The sweep does not, for what an
    interface sends: it looks for impairments, and at the timers of those."""

    @property
    def names_way(self) -> bool:
        """``False``: the timers of what is sent keep the tag that every otto can read."""
        return False

    @property
    def whole(self) -> str:
        """``whole-link``."""
        return "whole-link"

    @property
    def repairs(self) -> str:
        """The link."""
        return "the link"

    @property
    def look_line(self) -> str:
        """The list of all links."""
        return "otto link list"

    @property
    def both_ways(self) -> str:
        """The repair of a link clears both directions. A sweep clears everything anyway."""
        return "" if self.name is None else " (both directions)"

    def subject(self, site: Site) -> str:  # noqa: ARG002 — a link is one, wherever it places
        """Return the link's id."""
        return f"link {self.link_id}"

    def place(self, site: Site) -> str:
        """Return the link's name, the direction and the interface."""
        return f"{self.name} {self.direction} ({site.describe()})"

    def on(self, site: Site) -> str:
        """Return the interface, which :meth:`subject` does not name."""
        return f" on {site.host_id}/{site.netdev}"

    def sends_only_hint(self, host_id: str) -> str:
        """Return ``--from``, which takes the sending end."""
        return f"--from {host_id}"

    def unmarked(self, site: Site) -> str:  # noqa: ARG002 — the same wherever it places
        """Return nothing: a link that places there takes such a root for otto's."""
        return ""

    def in_part(self, device: str) -> str:  # noqa: ARG002 — the same on every device
        """Return nothing: a link says of it what it says of any qdisc that is not otto's."""
        return ""

    def repair_line(self, selector: Selector | None) -> str:
        """Return the repair of the link (:func:`repair_line`)."""
        return repair_line(self.name, selector)


@final
@dataclass(frozen=True, slots=True)
class HostOwner:
    """The host itself as the :class:`Owner` of one *site* of its own."""

    site: Site

    @property
    def link_id(self) -> str:
        """The host's id."""
        return self.site.host_id

    @property
    def finds_timers(self) -> bool:
        """``True``: the repair of an interface looks for its timers, whatever is impaired."""
        return True

    @property
    def names_way(self) -> bool:
        """``True``: each way across an interface is impaired by itself."""
        return True

    @property
    def whole(self) -> str:
        """``whole-interface``."""
        return "whole-interface"

    @property
    def repairs(self) -> str:
        """The interface, with the command that does it."""
        return f"it with '{self.repair_line(None)}'"

    @property
    def look_line(self) -> str:
        """The host's own list."""
        return host_look_line(self.site.host_id)

    @property
    def both_ways(self) -> str:
        """Return ``""``: :meth:`repair_line` names the one way it clears."""
        return ""

    def subject(self, site: Site) -> str:
        """Return the interface."""
        return site.describe()

    def place(self, site: Site) -> str:
        """Return the interface."""
        return site.describe()

    def on(self, site: Site) -> str:  # noqa: ARG002 — said by subject
        """Return nothing: :meth:`subject` is the interface."""
        return ""

    def sends_only_hint(self, host_id: str) -> str:  # noqa: ARG002 — the command names it
        """Return ``--direction out``."""
        return f"--direction {Way.OUT.value}"

    def unmarked(self, site: Site) -> str:
        """Return the refusal. What can clear such a root is the caller's to add."""
        return (
            f"{site.describe()} has a netem qdisc without otto's mark, so otto does not touch it "
            "from the host"
        )

    def in_part(self, device: str) -> str:
        """Return the refusal, with what shows such a tree and what removes it."""
        from .netem import root_removal_command
        from .receive import filter_command, qdisc_command  # which imports this module

        return (
            f"{self.site.host_id}/{device} has part of a tree with otto's mark, and otto cannot "
            "tell whether the rest is somebody else's, so it does not touch it. "
            f"'{qdisc_command(device)}' and '{filter_command(device, None)}' show what is "
            f"there. If all of it can go, run '{root_removal_command(device)}' as root, and then "
            f"'{self.repair_line(None)}', which ends the expire timers"
        )

    def repair_line(self, selector: Selector | None) -> str:
        """Return the repair of the one way across the interface (:func:`host_repair_line`)."""
        return host_repair_line(self.site.host_id, self.site.netdev, self.site.way, selector)
