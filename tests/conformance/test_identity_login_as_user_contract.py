"""A ``login`` opened from Python inside ``as_user()`` lands as the user the block names.

A row of its own beside ``test_identity_login_library_contract.py``, whose login, judges and
bounds it uses: ``host.login()``, naming no user, awaited in a child on a pseudo-terminal inside
``as_user(user=<user>)`` on the cell's own login, lands as the block's user
(``as-user/<user>/login/is-user``). ONE user a cell, the first other than the cell's login and
root with a login of their own
(:func:`~tests.conformance.test_identity_login_library_contract.block_user`): ``login`` either
reads the block or does not, whoever the block names, so a second user would buy a second login
and no second answer. Root is left out because the block cannot be entered where no password is
declared for root, which the command contract judges. The user is the block's, an argument of the
call: the item's login is the host's own.

Not asked: how such a login is left, and the block on a leg.

KNOWN BREAK: the login is whole in every way but one, it answers the host's login; only that is
absorbed (:func:`~tests.conformance.test_identity_login_library_contract.is_known_break`).

Bed venue only (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``).
"""

from pathlib import Path

import pytest

from tests.conformance import test_identity_login_library_contract as _library
from tests.conformance._identity import passing_directions
from tests.conformance._known_failure import KnownFailure
from tests.conformance._login_seen import reported_beside
from tests.conformance._parts import Parts
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

# One login: 323.5 s at its worst (test_identity_login_library_contract.py), and a tenth over it.
pytestmark = [pytest.mark.asyncio, pytest.mark.conformance, pytest.mark.timeout(360)]

_ITEM = "test_a_library_login_inside_as_user_is_the_blocks_user"

applicable_cell = _library.opens_in_a_block


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return _library.parts_of(_library.block_login(resolved))


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """Who the login is, which the filed defect breaks."""
    if test_name != _ITEM or not applicable_cell(resolved):
        return None
    return _library.known_break(_library.block_login(resolved))


@pytest.mark.entries("login")
@pytest.mark.observable(
    "for host.login() called from Python on a pseudo-terminal inside as_user(), naming no user, "
    "for one user with a login of their own: the who-am-I command typed at its prompt answers "
    "exactly the block's user"
)
async def test_a_library_login_inside_as_user_is_the_blocks_user(
    resolved_cell: ResolvedCell, tmp_path: Path
) -> None:
    """The login lands as the user of the block it is opened in."""
    login = _library.block_login(resolved_cell)
    parts = Parts(cell_label(resolved_cell), _library.parts_of(login))
    with reported_beside([], parts):
        _library.judge_into(parts, login, _library.see_login(login, tmp_path / "login"))
    parts.finish()


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.entries("login")
@pytest.mark.positive_control("identity-login-library-as-user")
async def test_control_the_hosts_own_login_is_not_the_blocks_user(
    resolved_cell: ResolvedCell, tmp_path: Path
) -> None:
    """The host's own login, a transcript of the host's, is refused as the block's user, and the
    block's user's, made from it, passes and is refused with one thing wrong at a time
    (:func:`~tests.conformance.test_identity_login_library_contract.block_offers`)."""
    _, seen = _library.see_the_hosts_login(resolved_cell, tmp_path)
    offers = _library.block_offers(_library.block_login(resolved_cell), seen)
    passed = await passing_directions(offers)
    assert not passed, f"{cell_label(resolved_cell)}: the judges passed {passed}"
