"""A command's answer is its own: a follow-up call returns its own answer and nothing else.

Each entry (``run``, ``exec``, a named session, an application shell) is an
item, asked two follow-up calls, each the
vocabulary's distinct answer with a token new to the call: a ``printf`` on a
POSIX shell, and on a Zephyr shell an unknown command the shell quotes back
with its own status. Each value must be exactly its own answer and each exit
code the command's, so an answer left on the line, or taken by the wrong
call, fails the item. An application shell's reply has no exit code, so its two
``cmd`` calls are judged by their value alone.

The domain is every cell on the hermetic venue and one cell per host and
term on the bed (:func:`~tests.conformance._answer.in_answer_domain`), each by the
entries it offers: a named session where the host takes a second client, an
application shell where ``tests/conformance/test_frame_app_shell_contract.py`` opens one.
"""

import contextlib
import dataclasses
from collections.abc import AsyncIterator, Callable
from functools import partial
from typing import Any

import pytest

from otto.host.host import BaseHost
from otto.result import CommandResult
from tests.conformance import test_frame_app_shell_contract as _app_shell
from tests.conformance._answer import (
    answer_domain,
    assert_own_answer,
    calls_on,
    follow_up,
    in_answer_domain,
    offers_the_form,
)
from tests.conformance._entry import APP_SHELL, opened
from tests.conformance._framing import planted_values, polluted
from tests.conformance._known_failure import KnownFailure
from tests.conformance._mints import ids_since, mint_mark
from tests.conformance._options import fresh_token
from tests.conformance._parts import assert_refused_because
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._sinks import KnownLeak

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]


def applies(resolved: ResolvedCell) -> bool:
    """A cell whose host offers the item's entry (:func:`offers_the_form`), or an application
    shell, where the frame contract opens one."""
    return offers_the_form(resolved) and (
        resolved.entry != APP_SHELL or _app_shell.applicable_cell(resolved)
    )


drawn = answer_domain
"""The cells the draw keeps of a space, of those :func:`applies` takes."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A cell of the answer domain (:func:`in_answer_domain`)."""
    return applies(resolved) and in_answer_domain(resolved)


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """No item here has a known break: the follow-up was measured clean on every cell."""
    return None


def expected_frame_leak(resolved: ResolvedCell, test_name: str) -> "KnownLeak | None":
    """No item here is known to leak otto's frame."""
    return None


# --------------------------------------------------------------------------
# answer-follow-up
# --------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def asked_by(host: BaseHost, resolved: ResolvedCell) -> "AsyncIterator[Callable[..., Any]]":
    """The call of *resolved*'s entry on *host*: a form's (:func:`calls_on`), or the ``cmd`` of
    an application shell it opens."""
    if resolved.entry == APP_SHELL:
        async with _app_shell.shell_on(host) as shell:
            yield shell.cmd
        return
    async with calls_on(host, resolved.entry) as call:
        yield call


@pytest.mark.entries("run", "exec", "session", "app_shell")
@pytest.mark.observable(
    "each of two follow-up calls through one entry returns exactly its own distinct answer "
    "and, for a command, its own exit code; an application shell's reply carries no exit code"
)
async def test_a_follow_up_returns_only_its_own_answer(resolved_cell: ResolvedCell) -> None:
    """Two follow-ups through the entry, each exactly its own answer."""
    label = cell_label(resolved_cell)
    async with opened(resolved_cell) as host, asked_by(host, resolved_cell) as call:
        for _ in range(2):
            case = follow_up(resolved_cell, fresh_token())
            got = await call(case.command)
            assert_own_answer(got, resolved=resolved_cell, case=case, label=label)


@pytest.mark.entries("run", "exec", "session", "app_shell")
@pytest.mark.positive_control("answer-follow-up")
async def test_control_an_earlier_answer_is_refused(resolved_cell: ResolvedCell) -> None:
    """The follow-up judge passes a call's own answer and refuses every other one.

    Two follow-ups through the entry: the second must pass as its own answer. It must be
    refused as the first's, with the first's left before it on the line, and, for a command,
    with another exit code, and with a BEGIN line of an id its calls minted in it.
    """
    label, mark = cell_label(resolved_cell), mint_mark()
    first = follow_up(resolved_cell, fresh_token())
    second = follow_up(resolved_cell, fresh_token())
    async with opened(resolved_cell) as host, asked_by(host, resolved_cell) as call:
        for case in (first, second):
            got = await call(case.command)
            assert_own_answer(got, resolved=resolved_cell, case=case, label=label)
    judge = partial(assert_own_answer, resolved=resolved_cell, label=label)
    left_over = dataclasses.replace(got, output=f"{first.value}\n{got.output}")
    await assert_refused_because(partial(judge, got, case=first), "not its own", label)
    await assert_refused_because(partial(judge, left_over, case=second), "not its own", label)
    marked = polluted(got, ids_since(mark))
    with planted_values():
        await assert_refused_because(partial(judge, marked, case=second), "frame marker", label)
    if isinstance(got, CommandResult):
        exited_otherwise = dataclasses.replace(got, retcode=second.retcode + 1)
        await assert_refused_because(partial(judge, exited_otherwise, case=second), "exited", label)
