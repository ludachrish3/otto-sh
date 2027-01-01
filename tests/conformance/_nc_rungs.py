"""What each netcat bed host can run: the committed table and the cells it makes.

MEASURED, NOT INFERRED. Per bed host the table records:

- the tools the host has of those the two ladders run, as
  :func:`~otto.host.transfer.nc_scripts.availability_probe` printed them over
  ``host.exec`` on the host's first declared non-console term. They are facts of
  the host, not of an implementation, and both ladders are read from them: a port
  strategy or a listener check is listed where its tool is;
- how otto reaches the host for a transfer (``direct``, or ``tunnelled``
  through a hop), which decides whether a get runs the ladders at all;
- the exit status otto receives when the listener command names a program the
  host does not have, through that host's lifetime-cap wrapper (127 on every
  host but ``bb1161``, whose BusyBox 1.16.1 ``timeout`` answers 1);
- the netcat implementations on the host, each by the ``nc_options.exec_name``
  that selects it and the path ``readlink -f "$(command -v <name>)"`` printed
  for that name.

No capability is derived from the host's family or its BusyBox version: a
guest that gains or loses a tool, or whose ``nc`` starts pointing at another
netcat, is a change this table has to be told about, and
``tests/conformance/test_nc_rung_contract.py`` fails, naming the host and the
implementation, until it is. A BusyBox guest's version is not typed here: it
is the image builder's (``GUEST_TABLE`` in
``scripts/build_busybox_guest_images.py``, whose versions are the
``BUSYBOX_MATRIX`` releases the guests are built from), and the identity cell
asserts the applet reports it. ``docs/cli/host/netcat-compatibility.md`` is
generated from this table (``scripts/render_netcat_compatibility.py``), so it
is importable with no bed and holds everything that page shows.

The ladders' own order lives in ``src/otto/host/transfer/nc_scripts.py``
(``PORT_LADDER``, ``LISTENER_LADDER``); a row here keeps that order, so that
the first strategy that works is the one a cell pins its companion ladder to.
"""

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple

from otto.host.transfer.nc_scripts import LADDER_OPTION, LISTENER_LADDER, PORT_LADDER
from scripts.build_busybox_guest_images import GUEST_TABLE

PORT = "port"
LISTENER = "listener"

LADDERS: dict[str, tuple[str, ...]] = {
    PORT: tuple(rung.name for rung in PORT_LADDER),
    LISTENER: tuple(rung.name for rung in LISTENER_LADDER),
}
"""Every rung of each ladder, in the ladder's own order."""

PIN_OPTION: dict[str, str] = LADDER_OPTION
"""The ``nc_options`` field that pins a rung of each ladder."""


@dataclass(frozen=True)
class NcImplementation:
    """One netcat implementation on one host.

    Attributes:
        exec_name: What ``nc_options.exec_name`` is set to, to select it.
        resolves_to: What ``readlink -f "$(command -v <exec_name>)"`` printed.
        package: Where the implementation comes from, as the documentation
            names it.
    """

    exec_name: str
    resolves_to: str
    package: str


@dataclass(frozen=True)
class BedNetcat:
    """What one bed host's netcat transfer can run.

    Attributes:
        tools: What the host has of the ladders' tools, by the name of the strategy
            that runs it.
        route: ``direct``, or ``tunnelled`` through the host's hop.
        missing_binary_status: The exit status of a listener command that
            names a program the host does not have.
        implementations: The netcat implementations on the host; the first
            is the one a cell about the port ladder runs.
        userland: What the host is, in the words a reader matches their own
            host by (``Ubuntu lab VM``, ``BusyBox 1.16.1 guest``).
    """

    tools: frozenset[str]
    route: Literal["direct", "tunnelled"]
    missing_binary_status: int
    implementations: tuple[NcImplementation, ...]
    userland: str

    @property
    def port(self) -> tuple[str, ...]:
        """The port strategies the host can run, in ladder order."""
        return tuple(rung for rung in LADDERS[PORT] if rung in self.tools)

    @property
    def listener(self) -> tuple[str, ...]:
        """The listener checks the host can run, in ladder order; each works with each netcat."""
        return tuple(rung for rung in LADDERS[LISTENER] if rung in self.tools)

    @property
    def first_listener(self) -> str:
        """The listener check an item that is about something else pins, and ``auto`` picks."""
        return self.listener[0]


# availability_probe printed "ss netstat python proc" on test1-test4 and on
# ubu2404, and "netstat proc" on each of the five BusyBox guests.
# Each listener check moved a file where it was pinned, with every implementation there.
_GNU_TOOLS = frozenset({"ss", "netstat", "python", "proc"})
_BUSYBOX_TOOLS = frozenset({"netstat", "proc"})

_OPENBSD_NC = NcImplementation(
    exec_name="nc",
    resolves_to="/usr/bin/nc.openbsd",
    package="netcat-openbsd",
)


def _busybox(version: str) -> NcImplementation:
    """The BusyBox ``nc`` applet of *version*; ``nc`` is ``/bin/busybox`` on every guest."""
    return NcImplementation(
        exec_name="nc",
        resolves_to="/bin/busybox",
        package=f"BusyBox {version} applet",
    )


def _lab_vm() -> BedNetcat:
    return BedNetcat(
        tools=_GNU_TOOLS,
        route="direct",
        missing_binary_status=127,
        implementations=(_OPENBSD_NC,),
        userland="Ubuntu lab VM",
    )


BUSYBOX_GUEST_VERSIONS: dict[str, str] = {guest.element: guest.version for guest in GUEST_TABLE}
"""BusyBox guest element -> the BusyBox version it runs, as the image builder pins it."""

# BusyBox 1.16.1's `timeout -t N PROG` exits 1, not 127, for a missing PROG.
_MISSING_BINARY_STATUS = {"bb1161": 1}


def _busybox_guest(element: str) -> BedNetcat:
    version = BUSYBOX_GUEST_VERSIONS[element]
    return BedNetcat(
        tools=_BUSYBOX_TOOLS,
        route="tunnelled",
        missing_binary_status=_MISSING_BINARY_STATUS.get(element, 127),
        implementations=(_busybox(version),),
        userland=f"BusyBox {version} guest",
    )


BED_NETCAT: dict[str, BedNetcat] = {
    "test1": _lab_vm(),
    "test2": _lab_vm(),
    "test3": _lab_vm(),
    "test4": _lab_vm(),
    **{element: _busybox_guest(element) for element in BUSYBOX_GUEST_VERSIONS},
    # The Ubuntu 24.04 QEMU guest behind test4: `nc` and `netcat` resolve to
    # nc.openbsd there, so the three implementations are selected by their own names.
    "ubu2404": BedNetcat(
        tools=_GNU_TOOLS,
        route="tunnelled",
        missing_binary_status=127,
        implementations=(
            NcImplementation(
                exec_name="nc.openbsd",
                resolves_to="/usr/bin/nc.openbsd",
                package="netcat-openbsd",
            ),
            NcImplementation(
                exec_name="nc.traditional",
                resolves_to="/usr/bin/nc.traditional",
                package="netcat-traditional",
            ),
            NcImplementation(
                exec_name="ncat",
                resolves_to="/usr/bin/ncat",
                package="ncat (Nmap)",
            ),
        ),
        userland="Ubuntu 24.04 guest",
    ),
}
"""Bed host element -> what its netcat transfer can run."""


def implementation(element: str, exec_name: str) -> NcImplementation:
    """The implementation *exec_name* selects on *element*."""
    for impl in BED_NETCAT[element].implementations:
        if impl.exec_name == exec_name:
            return impl
    raise KeyError(f"{element} has no netcat implementation selected by {exec_name!r}")


NETCAT = "netcat"
"""What the promises and the records call the netcat contract: one behaviour."""

NC_CONTRACT_MODULE = "test_nc_rung_contract.py"
"""The netcat contract's file, whose items ``tests/conformance/conftest.py`` reads."""


class NcCell(NamedTuple):
    """What one item of the netcat contract is about."""

    element: str
    exec_name: str = ""
    """The implementation it selects; empty where it is about none."""

    tool: str = ""
    """The port strategy or listener check it pins; empty where it pins none."""


def nc_id(cell: NcCell) -> str:
    """The pytest id of a cell, without what it is not about: ``ubu2404:ncat:ss``, ``test1:ss``."""
    return ":".join(part for part in cell if part)


def has_tool(cell: NcCell) -> bool:
    """Whether the cell's host has the tool its strategy runs; true where it pins none."""
    return not cell.tool or cell.tool in BED_NETCAT[cell.element].tools


def hosts() -> list[NcCell]:
    """Each bed host."""
    return [NcCell(element) for element in BED_NETCAT]


def implementations() -> list[NcCell]:
    """Each netcat of each bed host."""
    return [
        NcCell(e, impl.exec_name) for e, row in BED_NETCAT.items() for impl in row.implementations
    ]


def port_strategies() -> list[NcCell]:
    """Each port strategy on each bed host, whether or not the host has its tool."""
    return [NcCell(element, tool=rung) for element in BED_NETCAT for rung in LADDERS[PORT]]


def listener_checks() -> list[NcCell]:
    """Each listener check with each netcat, whether or not the host has its tool."""
    return [cell._replace(tool=rung) for cell in implementations() for rung in LADDERS[LISTENER]]


NC_CONTRACTS: dict[str, Callable[[], list[NcCell]]] = {
    "test_the_host_has_exactly_the_tools_the_table_records": hosts,
    "test_each_netcat_name_resolves_to_the_recorded_implementation": implementations,
    "test_each_port_strategy_runs_where_the_table_lists_it": port_strategies,
    "test_each_listener_check_meets_each_implementation_as_the_table_records": listener_checks,
    "test_each_implementation_round_trips_files_and_lands_the_mode": implementations,
    "test_the_orphan_probe_sees_a_listener_of_each_implementation": implementations,
    "test_a_netcat_that_does_not_exist_fails_put_and_get_with_its_status": hosts,
}
"""Each contract and what it is asked on. The contract's module parametrizes by it and
:func:`nc_listed` says by it what a run owes, so a run is never owed what it does not ask."""


def nc_listed() -> Iterator[tuple[NcCell, str]]:
    """Every item a run owes: its cell, and its name as pytest gives it."""
    for test, cells in NC_CONTRACTS.items():
        for cell in cells():
            yield cell, f"{test}[{nc_id(cell)}]"


def nc_cell_element(params: Mapping[str, Any]) -> str | None:
    """The bed host a netcat contract item runs on, read from its parameters.

    ``None`` for an item with no cell: a control that opens no host, or one fixed one.
    """
    cell = params.get("nc_cell")
    return None if cell is None else cell.element


PINNED_TOOL_FAILED: dict[str, str] = {
    PORT: "The netcat port finder's pinned '{rung}' rung failed",
    LISTENER: "The netcat listener check's '{rung}' rung failed",
}
"""How the failure of a pinned rung whose tool failed opens, per ladder.

A readiness timeout names the rung and the option too, so naming them is no
proof that the rung ran and its tool failed; this opening is.
"""

_READINESS_TIMEOUT = "not ready within"


def assert_failed_as_the_pin(
    result: Any, ran: list[str], label: str, ladder: str, rung: str, op: str
) -> None:
    """*result* failed because the pinned *rung* ran and its tool failed.

    Args:
        result: The operation's result.
        ran: The *ladder* rungs the recorder saw run during *op*.
        label: The cell's id, for the message.
        ladder: ``port`` or ``listener``.
        rung: The unlisted rung the cell pinned.
        op: ``put`` or ``get``.
    """
    assert not result.is_ok, (
        f"{label}: {op} with the unlisted {ladder} rung '{rung}' pinned reported "
        f"{result.status!r} -- the table says this host cannot run it"
    )
    assert set(ran or [None]) == {rung}, (
        f"{label}: {op} pinned the {ladder} ladder to '{rung}' but the rungs that ran were {ran!r}"
    )
    opening = PINNED_TOOL_FAILED[ladder].format(rung=rung)
    not_the_tool = f"{label}: {op} failed, but not as the '{rung}' rung's tool failure"
    assert opening in result.msg, f"{not_the_tool}: {result.msg!r}"
    assert _READINESS_TIMEOUT not in result.msg, f"{not_the_tool}: {result.msg!r}"
    option = f"nc_options.{PIN_OPTION[ladder]}"
    assert option in result.msg, f"{label}: {op} failed without naming {option}: {result.msg!r}"
