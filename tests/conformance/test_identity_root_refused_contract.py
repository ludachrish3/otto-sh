"""``user="root"``, where the lab declares no password for root, is refused by name, and the next
call answers the login.

A row of its own beside ``test_identity_command_contract.py``, whose table, calls and judges it
asks by: that contract asks who each command runs as, this one what otto owes where it can become
nobody. otto refuses the call by design
(:data:`~tests.conformance._identity.ROOT_BY_NAME_REFUSED`), and a call naming no user must then
answer the login: on the bed the refused ``su`` leaves the session it ran on at its prompt, which
is the filed defect the second part fails by
(:func:`~tests.conformance.test_identity_command_contract.refusal_leaves_the_session_at_the_prompt`).
No file is placed: nothing runs as root here.
"""

from collections.abc import Callable

import pytest

from tests.conformance import test_identity_command_contract as _command
from tests.conformance._entry import closed_beside, opened
from tests.conformance._identity import asks_root_refusal, passing_directions
from tests.conformance._known_failure import KnownFailure
from tests.conformance._options import honours_user
from tests.conformance._parts import Parts
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

_ITEM = "test_root_by_name_is_refused_and_the_next_call_answers"

applicable_cell = asks_root_refusal
"""The cells asked, by :func:`~tests.conformance._options.asks_root_refusal`: the login reaches
root, and the cell declares no way to name them."""


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return [_command.ROOT_REFUSED, _command.ROOT_ANSWERS]


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The call after the refusal, where that leaves the session at ``su``'s prompt. A stand-in
    ``su`` asks nothing, and no cell of the runner is asked."""
    leaves = _command.refusal_leaves_the_session_at_the_prompt(resolved)
    if test_name != _ITEM or not applicable_cell(resolved) or not leaves:
        return None
    return _command.left_at_the_prompt("user='root'", [_command.ROOT_ANSWERS])


@pytest.mark.entries("run", "exec")
@pytest.mark.legs("proxied", "chained")
@pytest.mark.observable(
    "where the login may sudo and the cell declares no password for root: otto's refusal of "
    "user='root', naming root, and a call naming no user then answering the login"
)
async def test_root_by_name_is_refused_and_the_next_call_answers(
    resolved_cell: ResolvedCell,
) -> None:
    """The refusal, and the next call; a part each."""
    resolved, label = resolved_cell, cell_label(resolved_cell)
    parts = Parts(label, asked_parts(resolved, _ITEM))
    known = expected_item_failure(resolved, _ITEM)
    declared = None if known is None else known.raises
    async with closed_beside(opened(resolved), label, declared=declared) as host:
        assert honours_user(host), f"{label}: the host refuses user="
        seen = await _command.ask_refused(host, resolved, _command.ROOT_CALL, parts.bounded, label)
        # Judged before the host is closed, so a fault closing it never replaces this.
        _command.finish(resolved, parts, [seen], label)


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("run", "exec")
@pytest.mark.legs("proxied", "chained")
@pytest.mark.positive_control("identity-command-root-refused")
async def test_control_a_success_or_another_accounts_refusal_is_not_roots(
    resolved_cell: ResolvedCell,
) -> None:
    """Each judge passes otto's refusal of root, or the login's answer after it, and refuses
    each wrong one (:func:`~tests.conformance.test_identity_command_contract.control_root_refusal`).
    """
    resolved, label = resolved_cell, cell_label(resolved_cell)
    async with closed_beside(opened(resolved), label) as host:
        wrong: "dict[str, Callable[[], None]]" = await _command.control_root_refusal(
            host, resolved, label
        )
    passed = await passing_directions(wrong)
    assert not passed, f"{label}: the judges passed {passed}"
