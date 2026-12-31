"""Where the commands for a container's network go: to its docker host, and from there inside.

A container is a host of its own to everybody who reads a message, holds a turn or
gets a report. It need have neither ``tc`` nor the right to use it, so its docker host runs
every command, as root and inside the container's network (``nsenter --net=<file>``).
:class:`NetworkTarget` joins the two. :mod:`otto.link.hostio` sends what is for one through
:func:`enter`. Whether what a command is for is one is asked of :func:`enters_network` alone;
the :class:`~otto.link.site.Site` of an interface there records the answer, as its ``target``.
The container host itself is none: a command for it runs in the container, through its own
session. :func:`changed_from_parent` asks whether a host's verbs have to make a target first.
"""

import re
import shlex
from dataclasses import dataclass, field, replace
from typing import Any

from typing_extensions import final

from .placement import is_netem_capable, names_by_index, names_listed

__all__ = [
    "NetworkTarget",
    "by_hand",
    "changed_from_parent",
    "enter",
    "enters_network",
    "entry",
    "has_timers",
    "of_container",
    "runner_of",
    "sent_to",
    "why_not_entered",
]


def enter(network_file: str, text: str) -> str:
    """Return the one command that runs all of the shell *text* in the network *network_file*.

    *text* is one argument, so no part of a compound one runs outside, where the
    same name or index is an interface of the docker host.

    Raises:
        ValueError: *network_file* is empty: docker has none for a container that does not run.
    """
    return f"{entry(network_file)} sh -c {shlex.quote(text)}"


_ENTER = "nsenter --net="
"""What :func:`entry` puts before the file of a network."""


def entry(network_file: str) -> str:
    """Return what the words of a command follow to run in the network of *network_file*."""
    if not network_file:
        raise ValueError("there is no network to enter: its file has no name")
    return f"{_ENTER}{shlex.quote(network_file)}"


INDEX_NAME_RE = re.compile(r"if[0-9]+")
"""A name that ``tc`` also takes for the index of an interface."""

_WORD_RE = re.compile(r"[\w.-]+")


@final
@dataclass(frozen=True, slots=True)
class NetworkTarget:
    """One container's network, as the host that link commands are for."""

    id: str
    """The container's id as a host of the lab. Messages, turns and reports name it."""

    parent: Any
    """The docker host, which runs the commands."""

    network_file: str = ""
    """The file of the network. Empty until docker was asked for it; nothing can be sent then."""

    container_id: str = ""
    """Docker's id of the container; empty until docker was asked for it."""

    _ambiguous: set[str] = field(default_factory=set, compare=False, repr=False)
    """The names like ``if4`` that a device had in any listing of the network, for as long as
    this target is used. All of a change uses one: both ways, what it puts back, and the end of
    a block."""

    _names: dict[int, str] = field(default_factory=dict, compare=False, repr=False)
    """The name of each interface by its index, as the last listing that had it said."""

    _leaves_expiry_timers: bool = field(default=False, kw_only=True)
    """The container's own fact (``_leaves_expiry_timers``), which
    :func:`~otto.link.container.target_of` copies. Without it, none is left."""

    @property
    def _interfaces_changed_from_parent(self) -> bool:
        """Always: the interfaces are those of a container."""
        return True

    @property
    def _commands_enter_network(self) -> bool:
        """Always: :attr:`parent` runs every command, inside the network."""
        return True

    def bound(self, network_file: str, container_id: str) -> "NetworkTarget":
        """Return this target for the network that docker named."""
        return replace(
            self,
            network_file=network_file,
            container_id=container_id,
            _ambiguous=set(),
            _names={},
        )

    def note_listing(self, output: str) -> None:
        """Remember what *output*, a listing of the network's devices, shows of them.

        Which of the names look like an index: ``tc`` takes the name of a device before the
        index, and has no other way to give an index. A name stays noted when a later listing
        does not have it. And the name of each device by its index, which a device keeps when
        it gets a new name: what otto tells a person to run names an interface as it is called
        now (:meth:`name_of`). A listing that was cut off counts up to where it ends.
        """
        names = names_listed(output)
        self._ambiguous.update(name for name in names if INDEX_NAME_RE.fullmatch(name))
        self._names.update(names_by_index(output))

    def names_listed(self) -> dict[int, str]:
        """Return the name of each interface by its index, as the last listings said them."""
        return dict(self._names)

    def name_of(self, index: int, before: str) -> str:
        """Return the name that the interface *index* had in the last listing, else *before*."""
        return self._names.get(index, before)

    def ambiguous_in(self, command: str) -> str:
        """Return the address in *command* that can reach another device, or ``""``."""
        words = _WORD_RE.findall(command) if self._ambiguous else []
        return next((word for word in words if word in self._ambiguous), "")

    @property
    def netem_capable(self) -> bool:
        """Whether the lab says that otto may impair on the docker host."""
        return is_netem_capable(self.parent)

    @property
    def impairer(self) -> Any:
        """The name of the docker host's impairer, whose commands are sent."""
        return getattr(self.parent, "impairer", None)


def has_timers(host: Any) -> bool:
    """Whether otto may leave an expire timer for *host*, so that one can be of its interface.

    The host's fact ``_leaves_expiry_timers`` says it, and that of
    the container for its network. Where it is false, no timer is started, looked for, paused
    or ended: the timers that a container's docker host runs are of that host's own
    interfaces, whatever they are named.
    """
    return getattr(host, "_leaves_expiry_timers", True) is not False


def changed_from_parent(host: Any) -> bool:
    """Whether the interfaces of *host* are changed from its parent, inside its network.

    The host's fact ``_interfaces_changed_from_parent`` says it.
    """
    return getattr(host, "_interfaces_changed_from_parent", False) is True


def enters_network(host: Any) -> bool:
    """Whether a command for *host* is sent to its parent, to run inside a container's network.

    The fact ``_commands_enter_network`` says it. No host has it, a container host included:
    only a :class:`NetworkTarget` does.
    """
    return getattr(host, "_commands_enter_network", False) is True


def sent_to(host: Any) -> Any:
    """Return the host that a command for *host* is sent to."""
    return host.parent if enters_network(host) else host


def runner_of(host: Any) -> Any:
    """Return the host that changes the interfaces of *host*: its parent, where its fact says so."""
    return host.parent if changed_from_parent(host) else host


def of_container(host: Any) -> str:
    """Return the words that name the container after its docker host, or ``""`` for another host.

    For a refusal of what the docker host lacks.
    """
    return "" if runner_of(host) is host else f" of container {host.id!r}"


def by_hand(host: Any, command: str, *, root: bool = True) -> str:
    """Return *command*, one simple command for *host*, as a person runs it: quoted, with where.

    The one spelling of what otto tells people to run. For a container it enters the
    network, which takes root also for a command that only looks. *root* says
    whether it does on any other host.
    """
    if enters_network(host):
        command, root = f"{entry(host.network_file)} {command}", True
    return f"'{'sudo ' if root else ''}{command}' on {sent_to(host).id}"


_NO_NSENTER_RE = re.compile(r"^(.+: )?nsenter: (command )?not found\s*$", re.MULTILINE)
"""How bash, dash, the shell of BusyBox and ``sudo`` say it."""

_DENIED_RE = re.compile(
    r"^(sudo: (a|no) .*(password|terminal|tty|askpass)"
    r"|Sorry, user .* (is not allowed to|may not run)"
    r"|.* is not in the sudoers file"
    r"|nsenter: .*(Permission denied|Operation not permitted))",
    re.MULTILINE,
)
"""How ``sudo`` refuses a login a command, and how ``nsenter`` fails for one that is not root."""


def why_not_entered(target: NetworkTarget, said: str) -> str:
    """Return why the docker host of *target* let nobody into the network, or ``""``.

    *said* is what a command that failed printed. That the network is gone is not
    said here: only docker can confirm it.
    """
    parent = target.parent.id
    if _NO_NSENTER_RE.search(said):
        return (
            f"nsenter not found on {parent}, which otto needs to reach the network of {target.id}"
        )
    if _DENIED_RE.search(said):
        return (
            f"otto's login on {parent} may not run nsenter as root, which otto needs to reach the "
            f"network of {target.id}: {' '.join(said.split())}"
        )
    return ""
