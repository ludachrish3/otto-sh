"""One item's known failure, as a contract module's ``expected_item_failure`` hook declares it.

A known failure is declared on one item, never on a whole cell: a defect that
breaks one item on a cell leaves the control beside it passing, so marking
every item drawn there would mark the control too. The declaration is bounded
by the exception the defect raises: a different failure of the same item stays
a failure.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class KnownFailure:
    """A known product defect that fails one item on one cell, with one exception."""

    reason: str
    """The defect, naming its issue, as the expected failure is reported."""

    raises: "type[BaseException]"
    """The exception the defect fails the item with; any other failure is not absorbed."""


ROOT_REFUSAL_ISSUE = 2211
"""The filed defect: after otto refuses ``user="root"``, the session it ran on is left at
``su``'s password prompt. THE ONE DECLARATION, read by the identity contract's expected
failure and by the command pages' :class:`~scripts.render_support_matrix.Defect`."""
