"""The labs a bed lane needs, as the Makefile spells them, and what they are derived from.

``scripts/bed_lease.py`` refuses a view that lacks any lab a lane names. The Makefile
spells each list once (``override NAME := labs``); this module reads it, so a test that
needs "the guests lanes' labs" takes the Makefile's value and never types it again.
The conformance derivation compares that list with what the lane's tests reach, read from
the lab file and from the suite's own constants; the coverage lane is held per item by
``tests/_fixtures/bed_parts.py``, which refuses a test that names a host outside the list.
"""

import re
from typing import Any

from tests._fixtures.labdata import flat_hosts, lab_document
from tests._fixtures.paths import CHECKOUT_ROOT

_MAKEFILE = CHECKOUT_ROOT / "Makefile"


def makefile_text() -> str:
    """The Makefile's text."""
    return _MAKEFILE.read_text()


def needed_labs(variable: str) -> list[str]:
    """The labs the Makefile's ``override *variable* := ...`` lists, in its order."""
    [value] = re.findall(rf"^override {variable} := (.+)$", makefile_text(), flags=re.MULTILINE)
    return value.split()


def lab_variables() -> dict[str, list[str]]:
    """Every ``override *_LABS`` list of the Makefile, by variable name."""
    return {
        name: value.split()
        for name, value in re.findall(
            r"^override (\w+_LABS) := (.+)$", makefile_text(), flags=re.MULTILINE
        )
    }


def declared_labs(tech: str = "tech1") -> set[str]:
    """The labs the lab file declares."""
    return set(lab_document(tech)["labs"])


def _entries(tech: str) -> list[dict[str, Any]]:
    return flat_hosts(tech, with_labs=True)


def labs_by_element(tech: str = "tech1") -> dict[str, set[str]]:
    """Each element of the lab file with the labs it is in."""
    return {str(h["element"]): set(h["labs"]) for h in _entries(tech) if h.get("element")}


def hop_of(tech: str = "tech1") -> dict[str, str]:
    """Each element that is reached through another, with that element."""
    return {str(h["element"]): str(h["hop"]) for h in _entries(tech) if h.get("hop")}


def _held_by(elements: "set[str]", tech: str) -> set[str]:
    """The labs of *elements* and of the elements they hop through."""
    by, hops = labs_by_element(tech), hop_of(tech)
    reached = elements | {hops[e] for e in elements if e in hops}
    return set().union(*(by[e] for e in reached))


def conformance_labs(
    bed_labs: "list[str]",
    not_crossed: "frozenset[str]",
    netcat_only: "tuple[str, ...]",
    tech: str = "tech1",
) -> set[str]:
    """The labs ``conformance-bed-guests`` needs: those the bed crosses, those of the hosts
    only the netcat contract reaches, and those of every crossed cell's hop.

    A lab the bed does not cross at all (*not_crossed*, less the netcat-only hosts' own) is
    left out even where a hop belongs to it; every reached element, hops included, must
    still share a lab with the result, or the cell would reach a host the view lacks.
    """
    by = labs_by_element(tech)
    netcat_labs = set().union(*(by[e] for e in netcat_only))
    crossed = {e for e, labs in by.items() if labs & set(bed_labs)} | set(netcat_only)
    unused = set(not_crossed) - netcat_labs
    labs = (set(bed_labs) | netcat_labs | _held_by(crossed, tech)) - unused
    hops = hop_of(tech)
    reached = crossed | {hops[e] for e in crossed if e in hops}
    unheld = sorted(e for e in reached if not by[e] & labs)
    assert not unheld, f"the elements {unheld} share no lab with {sorted(labs)}"
    return labs


__all__ = [
    "conformance_labs",
    "declared_labs",
    "hop_of",
    "lab_variables",
    "labs_by_element",
    "makefile_text",
    "needed_labs",
]
