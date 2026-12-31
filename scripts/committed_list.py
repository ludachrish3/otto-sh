"""What the committed lists that only shrink share: reading, writing and comparing with one.

``scripts/check_duplicate_code.py`` (clone pairs) and
``scripts/check_shrinking_rules.py`` (checks of a kind) each keep a committed
list of what the tree had when their check landed. Both read the list the same
way (comment and blank lines dropped), write it the same way (a header, then
every line once, sorted) and compare the tree with it in both directions: what
the tree has beyond the list is new, and what the list holds that the tree no
longer has is gone. What a line means, how a tree is turned into lines and what
each check prints stay with each check.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass


def list_lines(text: str) -> "list[str]":
    """Return the lines of a list's *text*, stripped, comment and blank lines dropped, in order."""
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]


def render(header: str, lines: "Iterable[str]") -> str:
    """Render a list: *header*, then every line once, sorted."""
    return header + "".join(f"{line}\n" for line in sorted(set(lines)))


@dataclass(frozen=True)
class Split:
    """Where a tree's counts and a list's counts differ."""

    above: "list[str]"
    """Keys the tree has more of than the list allows, sorted: new, and they fail."""
    below: "list[str]"
    """Keys the list counts more of than the tree has, sorted: gone, and the list comes down."""

    @property
    def holds(self) -> bool:
        """Whether the tree and the list agree on every key."""
        return not self.above and not self.below


def split(found: "Mapping[str, int]", listed: "Mapping[str, int]") -> Split:
    """Compare the tree's counts per key with the list's, in both directions."""
    keys = sorted(set(found) | set(listed))
    return Split(
        above=[k for k in keys if found.get(k, 0) > listed.get(k, 0)],
        below=[k for k in keys if found.get(k, 0) < listed.get(k, 0)],
    )
