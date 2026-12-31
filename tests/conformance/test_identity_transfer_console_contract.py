"""A console that serves one client refuses a transfer as a user it would have to sign in as.

A row of its own beside ``test_identity_transfer_contract.py``, whose subjects, calls and judges
it uses. Such a console carries every transfer on its one session as its login, so otto refuses
one as any account it authenticates: named with ``user=`` (``<user>/put/refused``,
``<user>/get/refused``) and inside such a user's ``as_user()`` block, where several files are
moved by one call (``as-user/<user>/put/several/refused`` and the get's). Nothing lands and
nothing comes back. What the console does carry is the other row's.

Bed venue only (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``).
"""

from pathlib import Path

import pytest

from tests.conformance import test_identity_transfer_contract as _transfer
from tests.conformance._identity import passing_directions
from tests.conformance._known_failure import KnownFailure
from tests.conformance._parts import Parts
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

_ITEM = "test_a_console_refuses_a_transfer_as_a_user_it_would_sign_in_as"

applicable_cell = _transfer.refused_on_its_console


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return [
        part
        for subject in _transfer.console_refused_subjects(resolved)
        for part in _transfer.subject_parts(subject)
    ]


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The parts the filed defects break of what the item asks: a block's calls are moved as the
    login where a refusal is owed."""
    if test_name != _ITEM or not applicable_cell(resolved):
        return None
    return _transfer.known_breaks(resolved, _transfer.console_refused_subjects(resolved))


@pytest.mark.observable(
    "over `{cell.transfer}` on a console that serves one client: put and get with user= naming "
    "an account otto would authenticate, and one call moving several files inside that user's "
    "as_user(), are refused, naming them, and nothing lands or comes back"
)
async def test_a_console_refuses_a_transfer_as_a_user_it_would_sign_in_as(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path
) -> None:
    """Each such user's put and get, and each block's; a part each."""
    parts = Parts(cell_label(resolved_cell), asked_parts(resolved_cell, _ITEM))
    async with _transfer.asking(resolved_cell, remote_scratch, transfer_work) as asker:
        for subject in _transfer.console_refused_subjects(resolved_cell):
            await _transfer.ask(asker, subject, parts.bounded)
    parts.finish()


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.positive_control("identity-transfer-console-refused")
async def test_control_a_moved_file_or_another_accounts_refusal_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path
) -> None:
    """The judges pass the console's own refusal, and refuse a success, a file left, a place
    changed and the refusal of another account
    (:func:`~tests.conformance.test_identity_transfer_contract.control_console_refusals`)."""
    async with _transfer.asking(resolved_cell, remote_scratch, transfer_work) as asker:
        asked = _transfer.console_refused_subjects(resolved_cell)
        wrong = await _transfer.control_console_refusals(asker, asked)
    passed = await passing_directions(wrong)
    assert not passed, f"{cell_label(resolved_cell)}: the judges passed {passed}"
