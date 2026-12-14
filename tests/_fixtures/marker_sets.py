"""Records shared by all bindings of the lane collection fixture.

The test module loads by basename and dotted name. A dataclass defined
there would have two types, so identical records from its two collectors
would compare unequal.
"""

import dataclasses


@dataclasses.dataclass(frozen=True)
class CollectedItem:
    """One collected item: pytest's node id and the marker names it resolved."""

    nodeid: str
    markers: "frozenset[str]"

    @property
    def path(self) -> str:
        """The file the item was collected from, relative to the checkout root."""
        return self.nodeid.split("::", 1)[0]
