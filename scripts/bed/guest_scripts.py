"""Which guest scripts a bed host runs for a view, from the lab file's own membership.

A guest script (``scripts/bed/guests/<name>.sh``) serves the guests of one lab inside the host that
hops them: it starts the BusyBox guests inside ``test1``, the Zephyr and reboot guests inside
``test4``, the kernel-module guests inside the host each is behind (``test1``, ``test2``), and it
only installs the old-kernel guests inside ``test1`` (``GuestScript.on_demand``). A view needs a
script on a host when it holds a guest of the script's lab whose ``hop`` is that host.
What a view holds, and what a lab holds, is read through :mod:`scripts._lab_document` alone, so
the answer is otto's own reading of the lab file and no table here repeats it.

This imports otto, so it runs on the runner only; a container is handed the result.
:func:`bed_view` is the one reading: the hosts a view brings up, the guests inside them and, per
host, the scripts it runs in order (``BedView.scripts``).
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts._lab_document import cell_hosts, entry_host_id
from scripts.bed.guest_copies import Copy


@dataclass(frozen=True)
class GuestScript:
    """One guest script and the lab whose guests it serves."""

    name: str
    """The file's stem under ``scripts/bed/guests/``."""

    lab: str
    """The lab whose members that hop through a host are this script's guests."""

    cloud_init: bool = False
    """Whether its guests are Ubuntu cloud images: they are ready when cloud-init has printed to the
    console file their unit writes, and a failed unit or a kernel panic there is a failure at once.
    The guests of the other scripts have a console that a login prompt answers on."""

    unit: str = ""
    """The name of a guest's systemd unit, with ``{key}`` for its copy's key, for guests that
    systemd restarts and that are not cloud images: a unit that ended or restarted is a failed
    guest. Empty: nothing is read of the unit."""

    on_demand: bool = False
    """Whether its guests are started by the tests that need them, and not with the bed.

    The script promises that ``install`` leaves everything a start needs in the host, and that
    ``start`` fails, naming what is missing, when a guest is not installed, and starts and enables
    no guest. In return the bring-up (``runner_bed up``) treats the view as served once the script
    has ended well: it waits for none of these guests to answer, watches none of their units, and
    notes no start of them for the check after a lane, whatever ``cloud_init`` and ``unit`` say.

    It tells nobody else. The script is given no sign of it, and ``scripts/lab_health.py``, which
    the bring-up runs last, has its own way to know a guest whose normal state is stopped: one that
    it does not know fails the bring-up there."""

    demand_units: str = ""
    """A pattern of the systemd units of its *on_demand* guests, for the diagnostics of a failed
    lane. It is no ``unit``, which says that a guest of that unit runs for the whole lane."""

    serial_logs: str = ""
    """A pattern of the files in the host that the serial lines of such guests are written to."""


GUEST_SCRIPTS: "tuple[GuestScript, ...]" = (
    GuestScript("busybox", "busybox", unit="busybox-qemu-{key}.service"),
    GuestScript("zephyr", "embedded"),
    GuestScript(
        "kmodcov",
        "kmodcov",
        on_demand=True,
        demand_units="kmodcov-guest@*.service",
        serial_logs="/var/log/kmodcov-guests/*.serial",
    ),
    GuestScript("ubuntu_modules", "modules", cloud_init=True),
    GuestScript("chaos", "chaos", cloud_init=True),
)
"""Every guest script, in the order a host runs them. A script is run as ``install`` then ``start``
with no argument: a host argument would be read as a group by ``zephyr.sh``. ``chaos`` is last,
so that the reboot guest starts after the Zephyr guests on ``test4``. ``ubuntu_modules`` is before
it: no host runs both. On ``test1`` the order is the Vagrantfile's: ``busybox``, ``kmodcov``,
``ubuntu_modules``."""


@dataclass(frozen=True)
class ViewGuest:
    """One guest of a view: the script that serves it, the host it hops through, its lab entry."""

    script: str
    hop: str
    entry: "dict[str, Any]"
    copy: "Copy | None" = None
    """Which copy of the guest this is (``scripts/bed/guest_copies.py``), its addresses already
    laid over ``entry``; ``None`` for a guest whose script has no ``unit``."""

    @property
    def row(self) -> GuestScript:
        """The record of the script that serves this guest."""
        return next(row for row in GUEST_SCRIPTS if row.name == self.script)

    @property
    def cloud_init(self) -> bool:
        """Whether the script that starts this guest starts cloud images (``GuestScript``)."""
        return self.row.cloud_init

    @property
    def on_demand(self) -> bool:
        """Whether the bed only installs this guest: the tests start it (``GuestScript``)."""
        return self.row.on_demand

    @property
    def unit(self) -> str:
        """The unit of this copy of the guest (``GuestScript.unit``), or empty.

        Raises:
            ValueError: The script names units and this guest has no copy: nobody would watch it.
        """
        if not self.row.unit:
            return ""
        if self.copy is None:
            raise ValueError(f"{self.entry.get('element')}: a guest with a unit needs its copy")
        return self.row.unit.format(key=self.copy.key)


@dataclass(frozen=True)
class BedView:
    """What a view brings up on the bed: its hosts and the guests inside them."""

    hosts: "frozenset[str]"
    """The ids of the hosts the view holds, and of the hosts its guests hop through."""

    guests: "tuple[ViewGuest, ...]"
    """Every guest the view holds that a guest script serves, in the scripts' run order."""

    unserved: "tuple[str, ...]" = ()
    """The ids of the guests the view holds behind a hop that no guest script serves: a bed brought
    up for them would lack those guests."""

    def scripts(self) -> "dict[str, list[str]]":
        """Return, per host id, its guest scripts in run order; a host with none is absent."""
        found: "dict[str, list[str]]" = {}
        for guest in self.guests:
            names = found.setdefault(guest.hop, [])
            if guest.script not in names:
                names.append(guest.script)
        return found


def bed_view(path: Path, labs: "list[str] | None" = None) -> BedView:
    """Return what the view *labs* of the lab file *path* brings up (``None``: the whole bed).

    The one reading of a view that the bed's hosts and guests are decided from; what a view
    holds is :func:`scripts._lab_document.cell_hosts`'s own.

    Raises:
        LabRepositoryError: The view or a script's lab cannot be read (see ``cell_hosts``).
    """
    held = {entry_host_id(host): host for host in cell_hosts(path, labs)}
    if not any(host.get("hop") for host in held.values()):
        return BedView(frozenset(held), ())  # no guest: a guest lab's own trouble is not its own
    guests = [
        ViewGuest(script.name, guest["hop"], guest)
        for script in GUEST_SCRIPTS
        for guest in cell_hosts(path, [script.lab])
        if guest.get("hop") and entry_host_id(guest) in held
    ]
    hops = {guest.hop for guest in guests} | {
        host["hop"] for host in held.values() if host.get("hop")
    }
    served = {entry_host_id(guest.entry) for guest in guests}
    unserved = tuple(i for i, host in held.items() if host.get("hop") and i not in served)
    return BedView(frozenset(held) | hops, tuple(guests), unserved)
