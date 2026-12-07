#!/usr/bin/env python3
"""The lab beds: which beds exist, which network each is reached on, which lanes each serves.

A bed is one set of lab VMs (docs/contributing.md, "Two beds"). Every bed answers on
the SAME addresses: tech1 on the host-only network ``10.10.200.0/24``, a second bed
on a VirtualBox *internal* network carrying the same ``10.10.200.0/24``, which the dev
VM reaches only from inside that bed's network namespace (``scripts/bed_netns.py``).
So a test, a fixture project, a docs overlay or a capture that names ``test1`` or
``10.10.200.11`` reaches whichever bed its process's namespace is on, and a process
on one bed cannot reach the other's hosts at all.

``OTTO_BED`` names the bed a run uses (default ``tech1``): the Makefile's ``LAB_FILE``
is ``tests/_fixtures/lab_data/$(OTTO_BED)/lab.jsonnet``, so the lease (one per cell),
the reap and the lab health check follow it, and :func:`check_network` refuses a
lease taken from the wrong namespace. The bed's lab file declares the labs the bed
carries; a lane names the labs it needs (``gate_scope.BED_GOAL_LABS``), and a bed
serves a lane when it carries every one.

Usage (for the lab queue, which places each bed lane on a bed)::

    uv run python scripts/beds.py labs <bed>       # the labs the bed carries
    uv run python scripts/beds.py lanes <bed>      # the bed lanes it serves
    uv run python scripts/beds.py serves <lane>    # the beds that serve a lane
    uv run python scripts/beds.py table            # every lane and the beds that serve it, JSON
"""

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from scripts.bed_registry import (  # noqa: E402 -- the registry half, re-exported
    BED_ENV,
    BEDS,
    DEFAULT_BED,
    LAB_DATA,
    NETNS_DIR,
    NETNS_PREFIX,
    Bed,
    BedError,
    bed_named,
    check_network,
    current_netns,
    named_bed,
)

__all__ = [
    "BED_ENV",
    "BEDS",
    "DEFAULT_BED",
    "LAB_DATA",
    "NETNS_DIR",
    "NETNS_PREFIX",
    "Bed",
    "BedError",
    "bed_labs",
    "bed_labs_of",
    "bed_named",
    "beds_serving",
    "check_network",
    "current_netns",
    "lane_labs",
    "lanes_served",
    "named_bed",
    "unserved",
]

def bed_labs_of(lab_file: Path) -> "list[str]":
    """Return the labs the cell *lab_file* declares: its ``labs`` table, sorted."""
    from scripts._lab_document import read_cell_document

    return sorted(read_cell_document(lab_file)["labs"])


def bed_labs(name: str) -> "list[str]":
    """Return the labs bed *name* carries: its lab file's ``labs`` table."""
    return bed_labs_of(bed_named(name).lab_file)


def lane_labs(lane: str) -> "frozenset[str]":
    """Return the labs every bed goal of *lane* (an oracle line or a goal) needs, together."""
    from scripts.gate_scope import BED_GOAL_LABS, goals

    from scripts.gate_scope import BED_GOALS

    names = goals(lane) if " " in lane else [lane]
    needed: set[str] = set()
    for goal in names:
        if goal in BED_GOALS:
            needed |= BED_GOAL_LABS[goal]  # a bed goal without a row is a KeyError, not "none"
    return frozenset(needed)


def unserved(lane: str, carried: "list[str] | frozenset[str]") -> "list[str]":
    """Return the labs *lane* needs that a bed carrying *carried* lacks, sorted."""
    return sorted(lane_labs(lane) - set(carried))


def lanes_served(name: str) -> "list[str]":
    """Return the bed goals bed *name* serves, in ``BED_GOALS`` order."""
    from scripts.gate_scope import BED_GOALS

    carried = bed_labs(name)
    return [goal for goal in BED_GOALS if not unserved(goal, carried)]


def beds_serving(lane: str) -> "list[str]":
    """Return the beds that serve *lane*, in ``BEDS`` order."""
    return [name for name in BEDS if not unserved(lane, bed_labs(name))]


def main(argv: "list[str] | None" = None) -> int:
    """Answer the lab queue's placement questions; 0 answered, 2 an unknown bed or lane."""
    parser = argparse.ArgumentParser(description="the lab beds and the lanes each serves")
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("labs", help="the labs a bed carries").add_argument("bed")
    verbs.add_parser("lanes", help="the bed lanes a bed serves").add_argument("bed")
    verbs.add_parser("serves", help="the beds that serve a bed lane").add_argument("lane")
    verbs.add_parser("table", help="every bed lane, its labs and the beds serving it (JSON)")
    args = parser.parse_args(argv)
    from scripts.gate_scope import BED_GOALS

    try:
        if args.verb == "labs":
            print("\n".join(bed_labs(args.bed)))
        elif args.verb == "lanes":
            print("\n".join(lanes_served(args.bed)))
        elif args.verb == "serves":
            if args.lane not in BED_GOALS:
                raise BedError(f"{args.lane!r} is not a bed lane; they are {', '.join(BED_GOALS)}")
            print("\n".join(beds_serving(args.lane)))
        else:
            carried = {name: bed_labs(name) for name in BEDS}
            table = {
                goal: {
                    "labs": sorted(lane_labs(goal)),
                    "beds": [n for n in BEDS if not unserved(goal, carried[n])],
                }
                for goal in BED_GOALS
            }
            print(json.dumps(table, indent=2))
    except BedError as exc:
        print(f"beds: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
