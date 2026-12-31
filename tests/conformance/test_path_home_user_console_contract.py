"""Inside ``as_user()`` on a one-client console, a relative path's transfer is refused.

A row of its own beside ``test_path_home_user_contract.py``, whose searches and judges it uses.
Such a console carries every transfer as its login, so one inside the ``as_user()`` block of a
user with a login of their own is refused, naming them (``as-user/<user>/put/refused``,
``as-user/<user>/get/refused``): nothing is placed in any home, nor fetched, and nothing is
left (``left-clean``).

KNOWN BREAK: over ``scp``, ``sftp`` and ``ftp`` the call is made as the login, in its home, and
only that is absorbed.

Bed venue only (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``).
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.conformance import test_path_home_user_contract as _home
from tests.conformance._known_failure import KnownFailure
from tests.conformance._path_domain import path_draw
from tests.conformance._resolved import ResolvedCell

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

applies = _home.owes_a_block_refusal
"""The rule, before the draw."""

drawn = path_draw
"""The cells the draw keeps of a space, of those :func:`applicable_cell` takes."""

_ITEM = "test_a_console_refuses_a_relative_path_inside_a_users_block"

applicable_cell = _home.refused_in_a_block


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return _home.part_names(_home.console_refused(resolved))


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The known break of a transfer inside ``as_user()``, where the refusal is owed."""
    if test_name != _ITEM or not applies(resolved):
        return None
    return _home.known_block_failure(resolved, _home.console_refused(resolved))


@pytest.mark.observable(
    "that put() and get() over `{cell.transfer}` by a relative remote path, inside as_user() on a "
    "console that serves one client, are refused, naming the user, with nothing placed or fetched"
)
async def test_a_console_refuses_a_relative_path_inside_a_users_block(
    resolved_cell: ResolvedCell,
    remote_scratch: Path,
    transfer_work: Path,
    worker_id: str,
    note_observable: "Callable[[str], None]",
) -> None:
    """Each such user's put by ``Path()`` and get by a bare name; a part each."""
    await _home.ask_item(
        resolved_cell,
        _home.console_refused(resolved_cell),
        expected_item_failure(resolved_cell, _ITEM),
        remote_scratch,
        transfer_work,
        worker_id,
        note_observable,
    )


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


@pytest.mark.positive_control("transfer-path-relative-user-console-refused")
async def test_control_a_placed_file_or_another_accounts_refusal_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path, worker_id: str
) -> None:
    """The judges pass the refusal with nothing left, and refuse a success, a file left and the
    refusal of another account; what bounds the known break takes a file in the login's home and
    refuses any other. The files are planted as root and no transfer is made."""
    users = _home.console_refused(resolved_cell)
    await _home.control_item(resolved_cell, users, remote_scratch, transfer_work, worker_id)
