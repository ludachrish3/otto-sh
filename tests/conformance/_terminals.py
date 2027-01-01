"""The ``terminal`` value an item asks for, and what the cell's host owes it.

Each value is a route of its own, so an item asks for one, the cell's
(:attr:`~tests.conformance._resolved.ResolvedCell.terminal`), and the host either gives that
mode (:func:`owed_mode`) or refuses the value by name. Which of the two is in the expected
results (``tests/conformance/expected.toml``), never read off otto.

A refusal is judged by :func:`assert_refused_by_name`, and a control proves that judge on the
host itself: a call the host accepts, and a refusal of the other value, are handed to it, and
it must refuse each for what it is
(:func:`assert_the_refusal_judge_refuses`).

Every assertion here carries its own message, because pytest does not rewrite assertions in
this module.
"""

import dataclasses
import re
from collections.abc import Awaitable
from typing import Any, Literal

from otto.host.errors import UnsupportedOptionError, terminal_refusal
from tests.conformance._entry import has_terminal
from tests.conformance._parts import assert_refused_because
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

Mode = Literal["terminal", "none"]
"""What a call is given: a terminal, or none."""


def owed_mode(resolved: ResolvedCell) -> Mode:
    """What a call with *resolved*'s ``terminal`` value is given where it is not refused, which
    the expected results say (``tests/conformance/_expected_at.py``, ``refusal``).

    Unset: the default session's mode (:func:`~tests.conformance._entry.has_terminal`). Else
    the one the value names.
    """
    terminal = has_terminal(resolved) if resolved.terminal is None else resolved.terminal
    return "terminal" if terminal else "none"


def by_default(resolved: ResolvedCell) -> ResolvedCell:
    """*resolved*, asked with ``terminal`` unset."""
    return dataclasses.replace(resolved, terminal=None)


def terminal_keyword(resolved: ResolvedCell) -> "dict[str, Any]":
    """The keyword *resolved*'s value is passed as; none where it names none."""
    return {} if resolved.terminal is None else {"terminal": resolved.terminal}


def described(terminal: "bool | None") -> str:
    """*terminal* as a message and an observable name it."""
    return "terminal unset" if terminal is None else f"terminal={terminal}"


REFUSAL = UnsupportedOptionError
"""What a ``terminal`` value a route cannot give is refused with."""


async def assert_refused_by_name(call: "Awaitable[object]", resolved: ResolvedCell) -> None:
    """Awaiting *call* raises otto's refusal of *resolved*'s ``terminal`` value, naming it."""
    asked = described(resolved.terminal)
    try:
        answer = await call
    except REFUSAL as refused:
        if re.search(rf"{asked}\b", str(refused)) is None:
            raise AssertionError(
                f"{cell_label(resolved)}: {asked} was refused, but not by name: {refused}"
            ) from refused
        return
    raise AssertionError(f"{cell_label(resolved)}: {asked} was not refused; it gave {answer!r}")


async def assert_the_refusal_judge_refuses(
    call: "Awaitable[object]", resolved: ResolvedCell
) -> None:
    """:func:`assert_refused_by_name` refuses *call*, one the host accepts, and a refusal that
    names the other value, each for that reason: neither is the refusal *resolved* is owed."""
    other = not resolved.terminal
    label = cell_label(resolved)
    await assert_refused_because(assert_refused_by_name(call, resolved), "was not refused", label)
    misnamed = f"not by name: {MISNAMED.format(asked=described(other))}"
    await assert_refused_because(
        lambda: assert_refused_by_name(_refusing(other), resolved), misnamed, label
    )


MISNAMED = "control: terminal= is not supported on this host: {asked} is refused here"
"""otto's refusal of a value nobody asked for, as :func:`_refusing` raises it."""


async def _refusing(terminal: bool) -> None:
    raise terminal_refusal(host="control", terminal=terminal, reason="is refused here")
