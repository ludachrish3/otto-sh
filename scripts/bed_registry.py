#!/usr/bin/env python3
"""The lab beds and their networks: which beds exist, and whether this process is on one.

The registry half of ``scripts/beds.py``, kept apart so the bed lease
(``scripts/bed_lease.py``), the lab health check and the namespace tool
(``scripts/bed_netns.py``) read it without importing the gate oracle. Standard
library only: root runs ``bed_netns.py`` with the system ``python3``.

Every bed answers on the same addresses; a second bed only inside its own network
namespace on the dev VM (``bed_netns.py``). :func:`check_network` is what refuses a
bed's cell to a process on another bed's network.
"""

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BED_ENV = "OTTO_BED"
DEFAULT_BED = "tech1"
LAB_DATA = REPO_ROOT / "tests" / "_fixtures" / "lab_data"
NETNS_DIR = Path("/run/netns")
NETNS_PREFIX = "otto-bed-"


@dataclass(frozen=True)
class Bed:
    """One bed: its cell name, and how the dev VM reaches its network."""

    name: str
    netns: "str | None"
    """The dev VM's network namespace on the bed's wire; ``None`` for the root namespace."""
    mac: "str | None" = None
    """The MAC of the dev VM's NIC on the bed's internal network (the Vagrantfile pins it)."""
    egress: "str | None" = None
    """The /30 of the namespace's veth pair to the root namespace, for its egress (NAT)."""

    @property
    def lab_file(self) -> Path:
        """The bed's lab file: its cell, and so its lease."""
        return LAB_DATA / self.name / "lab.jsonnet"


BEDS: "dict[str, Bed]" = {
    "tech1": Bed("tech1", netns=None),
    "bed2": Bed(
        "bed2", netns=f"{NETNS_PREFIX}bed2", mac="08:00:27:b2:ed:02", egress="10.254.2.0/30"
    ),
}
"""Every bed. A new bed is a row here, a lab file, and its VMs in the Vagrantfile's ``LAB_BEDS``."""


class BedError(Exception):
    """A bed name no row declares, or a run on the wrong bed's network."""


def bed_named(name: str) -> Bed:
    """Return the bed *name*; :class:`BedError` naming the declared ones when none is."""
    try:
        return BEDS[name]
    except KeyError:
        raise BedError(f"no bed {name!r}; the beds are {', '.join(BEDS)}") from None


def named_bed() -> "str | None":
    """Return ``OTTO_BED`` as the environment sets it, or ``None`` when it does not."""
    return os.environ.get(BED_ENV) or None


def _ns_id(path: Path) -> "tuple[int, int] | None":
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def current_netns(
    *, netns_dir: Path = NETNS_DIR, self_ns: Path = Path("/proc/self/ns/net")
) -> "str | None":
    """Return the name of the bed namespace this process runs in, or ``None`` for any other.

    Compared by inode, as ``ip netns identify`` does, which needs no privilege: the
    bind mounts under ``/run/netns`` stat as the namespace they hold.
    """
    mine = _ns_id(self_ns)
    if mine is None or not netns_dir.is_dir():
        return None
    for entry in sorted(netns_dir.iterdir()):
        if entry.name.startswith(NETNS_PREFIX) and _ns_id(entry) == mine:
            return entry.name
    return None


def check_network(cell: str, *, here: "str | bool | None" = False) -> None:
    """Refuse a lease on the bed *cell* from a process not on that bed's network.

    tech1 is reached from the root namespace, so a process inside any bed namespace
    is refused it; a second bed only from its own namespace. A cell no bed row names
    (a test's scratch cell) is not checked. *here* is the namespace to judge
    (default: this process's).
    """
    bed = BEDS.get(cell)
    if bed is None:
        return
    named = named_bed()
    if named and named != cell:
        raise BedError(
            f"{BED_ENV}={named} but this run is on bed {cell}'s cell: the host locks "
            f"(tests/_fixtures/bed_locks.py) would not be {cell}'s"
        )
    ns = current_netns() if here is False else here
    if ns == bed.netns:
        return
    if bed.netns is None:
        raise BedError(
            f"bed {cell} is reached from the dev VM's root network namespace, but this "
            f"process runs in {ns}: run it outside `scripts/bed_netns.py exec`"
        )
    raise BedError(
        f"bed {cell} answers on its own network: run this inside its namespace, "
        f"`uv run python scripts/bed_netns.py exec {cell} -- <command>` "
        f"(this process is in {ns or 'the root namespace'}, which reaches tech1)"
    )
