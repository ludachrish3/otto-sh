"""Which guest scripts a bed host runs for a view, from the lab file's own membership.

A guest script (``scripts/bed/guests/<name>.sh``) starts the guests of one lab inside the host that
hops them: the BusyBox guests inside ``test1``, the Zephyr and reboot guests inside ``test4``. A
view needs a script on a host when it holds a guest of the script's lab whose ``hop`` is that host.
What a view holds, and what a lab holds, is read through :mod:`scripts._lab_document` alone, so
the answer is otto's own reading of the lab file and no table here repeats it.

This imports otto, so it runs on the runner only; a container is handed the result::

    uv run python -m scripts.bed.guest_scripts LAB_FILE --labs busybox

prints one line per host, the host's id then its scripts in the order they run.
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from scripts._lab_document import add_labs_argument, cell_hosts, entry_host_id


@dataclass(frozen=True)
class GuestScript:
    """One guest script and the lab whose guests it starts."""

    name: str
    """The file's stem under ``scripts/bed/guests/``."""

    lab: str
    """The lab whose members that hop through a host are this script's guests."""


GUEST_SCRIPTS: "tuple[GuestScript, ...]" = (
    GuestScript("busybox", "busybox"),
    GuestScript("zephyr", "embedded"),
    GuestScript("chaos", "chaos"),
)
"""Every guest script, in the order a host runs them. A script is run as ``install`` then ``start``
with no argument: a host argument would be read as a group by ``zephyr.sh``. ``chaos`` is last,
so that the reboot guest starts after the Zephyr guests on ``test4``."""


def guest_scripts(path: Path, labs: "list[str] | None" = None) -> "dict[str, list[str]]":
    """Return, per host id, the guest scripts it runs for the view *labs*, in run order.

    A host appears only when it has a script to run. ``None`` is the whole bed, as everywhere
    else (:func:`scripts._lab_document.resolve_labs`).

    Raises:
        LabRepositoryError: The view or a script's lab cannot be read (see ``cell_hosts``).
    """
    held = {entry_host_id(host) for host in cell_hosts(path, labs)}
    scripts: "dict[str, list[str]]" = {}
    for script in GUEST_SCRIPTS:
        for guest in cell_hosts(path, [script.lab]):
            hop = guest.get("hop")
            if hop and entry_host_id(guest) in held and script.name not in scripts.get(hop, []):
                scripts.setdefault(hop, []).append(script.name)
    return scripts


def main(argv: "list[str] | None" = None) -> int:
    """Print ``<host> <script>...`` for each host that has a guest script to run; 0 read, 1 not."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("lab", type=Path, help="the cell's lab file (lab.jsonnet)")
    add_labs_argument(parser)
    args = parser.parse_args(argv)
    from otto.labs.errors import LabRepositoryError

    try:
        found = guest_scripts(args.lab, args.labs)
    except LabRepositoryError as exc:
        print(f"guest_scripts: {exc}", file=sys.stderr)
        return 1
    for host, names in found.items():
        print(host, *names)
    return 0


if __name__ == "__main__":
    sys.exit(main())
