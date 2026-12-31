"""A mark a command leaves on the device, read back and removed: THE ONE MARK of the contracts.

What a dry run must not leave (``test_dry_run_contract.py``) and what the first half of a
refused command would leave (``test_input_contract.py``) is the same thing: a file at a path no
other call uses, made by ``leave_mark_template``. A check of it has three answers, there, not
there and no answer, and only the first two say anything about the device.
"""

import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass

from otto.host.host import BaseHost
from otto.result import CommandResult
from otto.utils import Status
from tests.conformance._entry import issue
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._witness import scratch_file

_PRESENT, _ABSENT = 0, 1
"""The two answers of :attr:`~tests.conformance._vocabulary.Vocabulary.mark_left_template`."""


@dataclass(frozen=True)
class Mark:
    """One mark: where it is, and the commands that leave, check and remove it."""

    path: str
    leave: str
    check: str
    remove: str


def mark_for(resolved: ResolvedCell, use: str) -> Mark:
    """A mark at a path no other call uses, in *resolved*'s vocabulary; *use* names its file."""
    words = resolved.vocabulary
    leave, check = words.leave_mark_template, words.mark_left_template
    remove = words.remove_file_template
    if leave is None or check is None or remove is None:
        raise AssertionError(
            f"{cell_label(resolved)}: the domain admitted a cell with no mark words"
        )
    path = scratch_file(use)
    return Mark(path, leave.format(path=path), check.format(path=path), remove.format(path=path))


def mark_answer(left: CommandResult) -> "bool | None":
    """Whether the live check *left* found the mark: ``True``, ``False``, or ``None`` for no answer.

    A completed check answers with its status and code: present
    (``Success``, 0) or absent (``Failed``, 1). A timeout, a transport
    error or any other code is no answer, never "absent".
    """
    if left.timed_out:
        return None
    if (left.status, left.retcode) == (Status.Success, _PRESENT):
        return True
    if (left.status, left.retcode) == (Status.Failed, _ABSENT):
        return False
    return None


async def mark_is_there(host: BaseHost, resolved: ResolvedCell, mark: Mark) -> bool:
    """What the device answers of *mark*, asserting that it answered."""
    left = await issue(host, resolved, mark.check)
    found = mark_answer(left)
    if found is None:
        raise AssertionError(
            f"{cell_label(resolved)}: the mark check gave no answer: status={left.status!r} "
            f"retcode={left.retcode} timed_out={left.timed_out}"
        )
    return found


@contextlib.asynccontextmanager
async def mark_removed(host: BaseHost, resolved: ResolvedCell, mark: Mark) -> AsyncIterator[None]:
    """Remove *mark* if the body left it, live, also when the body failed."""
    try:
        yield
    finally:
        if await mark_is_there(host, resolved, mark):
            removed = await issue(host, resolved, mark.remove)
            if removed.retcode != 0:
                raise AssertionError(f"{cell_label(resolved)}: {mark.path} was not removed")
