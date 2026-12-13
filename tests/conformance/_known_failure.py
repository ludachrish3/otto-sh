"""One item's known failure, as a contract module's ``expected_item_failure`` hook declares it.

The per-cell ``expected_failure`` hook marks every item drawn on a cell, the
contract's controls included. A defect that breaks one item on a cell, while
the control beside it passes, is declared per item instead, and bounded by the
exception it raises: a different failure of the same item stays a failure.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class KnownFailure:
    """A known product defect that fails one item on one cell, with one exception."""

    reason: str
    """The defect, naming its issue, as the expected failure is reported."""

    raises: "type[BaseException]"
    """The exception the defect fails the item with; any other failure is not absorbed."""
