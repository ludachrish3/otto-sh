"""Bounded awaits never drop the caller's cancellation (``otto.cancel_safe``).

On Python 3.10 and 3.11 ``asyncio.wait_for`` returns the inner result when the
inner await finishes in the loop turn its caller is cancelled. Every case here
puts the cancel in that turn, or behind an inner await that drops one itself.
"""

import asyncio
import contextlib
from typing import Any

import pytest

from otto.cancel_safe import (
    await_within,
    gather_cancelling,
    in_argument_order,
    outcome,
    result_within,
)


def _finishing_as_its_waiter_is_cancelled(
    waiter: "dict[str, asyncio.Task[Any]]",
) -> "asyncio.Future[str]":
    """A future that gets its result in the same loop turn it cancels the task waiting on it.

    The turn Python 3.10's ``wait_for`` answers with the result: the inner
    await is done, and the waiter's cancellation is already requested.
    """
    loop = asyncio.get_running_loop()
    inner: "asyncio.Future[str]" = loop.create_future()

    def finish() -> None:
        inner.set_result("read")
        waiter["task"].cancel()

    loop.call_soon(finish)
    return inner


@pytest.mark.asyncio
async def test_result_within_raises_a_cancel_that_lands_as_the_inner_await_finishes() -> None:
    """The cancellation wins, and the finished result is dropped."""
    waiter: "dict[str, asyncio.Task[Any]]" = {}

    async def bounded() -> str:
        return await result_within(_finishing_as_its_waiter_is_cancelled(waiter), 30.0)

    waiter["task"] = asyncio.ensure_future(bounded())
    done, _ = await asyncio.wait({waiter["task"]}, timeout=5.0)
    assert done, "the bounded wait neither returned nor raised"
    assert waiter["task"].cancelled()


@pytest.mark.asyncio
async def test_control_the_cancel_does_land_in_the_turn_the_inner_await_finishes() -> None:
    """The arrangement above is the one the standard ``wait_for`` used to lose a cancel in.

    With the same future, a plain ``await`` sees the cancellation too: the
    cancel really is requested before the waiter runs again. Without this,
    the test above would pass on a cancel that simply arrived late.
    """
    waiter: "dict[str, asyncio.Task[Any]]" = {}
    seen: list[str] = []

    async def plain() -> None:
        inner = _finishing_as_its_waiter_is_cancelled(waiter)
        try:
            await asyncio.shield(inner)
        except asyncio.CancelledError:
            seen.append("done" if inner.done() else "pending")
            raise

    waiter["task"] = asyncio.ensure_future(plain())
    await asyncio.wait({waiter["task"]}, timeout=5.0)
    assert seen == ["done"]


@pytest.mark.asyncio
async def test_result_within_returns_the_result_and_raises_the_inner_error() -> None:
    async def answers() -> str:
        return "answer"

    async def fails() -> str:
        raise ConnectionResetError("peer went away")

    assert await result_within(answers(), 30.0) == "answer"
    assert await result_within(answers(), None) == "answer"
    with pytest.raises(ConnectionResetError):
        await result_within(fails(), 30.0)


@pytest.mark.asyncio
async def test_result_within_times_out_with_the_inner_await_cancelled() -> None:
    inner: "dict[str, asyncio.Task[Any]]" = {}

    async def never() -> None:
        task = asyncio.current_task()
        assert task is not None
        inner["task"] = task
        await asyncio.get_running_loop().create_future()

    with pytest.raises(asyncio.TimeoutError):
        await result_within(never(), 0.01)
    assert inner["task"].cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [None, 30.0], ids=["no_timeout", "timeout"])
async def test_await_within_re_cancels_an_inner_await_that_swallows_the_first_cancel(
    timeout: float | None,
) -> None:
    """The caller's cancel propagates at once even when the inner await drops one.

    telnetlib3's own ``asyncio.wait_for`` on Python 3.10 and 3.11 can swallow
    the first cancellation and carry on into a long wait (its negotiation, up
    to ``connect_maxwait``). One cancel of the inner await would leave the
    caller's cancellation waiting that out.
    """
    loop = asyncio.get_running_loop()
    inner: dict[str, asyncio.Task[Any]] = {}
    started = asyncio.Event()

    async def swallows_one_cancel() -> None:
        task = asyncio.current_task()
        assert task is not None
        inner["task"] = task
        started.set()
        # Dropped, as 3.10/3.11 ``wait_for`` does in the turn its inner await finishes.
        with contextlib.suppress(asyncio.CancelledError):
            await loop.create_future()
        await asyncio.sleep(30)

    outer = asyncio.create_task(await_within(swallows_one_cancel(), timeout))
    await started.wait()
    await asyncio.sleep(0)
    outer.cancel()
    cancelled_at = loop.time()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(outer, 5.0)

    assert loop.time() - cancelled_at < 1.0
    assert inner["task"].done()


@pytest.mark.asyncio
async def test_await_within_timeout_re_cancels_an_inner_await_that_swallows_the_first_cancel() -> (
    None
):
    """A timeout ends the wait promptly too, with the swallowing inner await finished."""
    loop = asyncio.get_running_loop()
    inner: dict[str, asyncio.Task[Any]] = {}

    async def swallows_one_cancel() -> None:
        task = asyncio.current_task()
        assert task is not None
        inner["task"] = task
        with contextlib.suppress(asyncio.CancelledError):
            await loop.create_future()
        await asyncio.sleep(30)

    started = loop.time()
    outcome = await asyncio.wait_for(await_within(swallows_one_cancel(), 0.05), 5.0)

    assert outcome is None
    assert loop.time() - started < 1.0
    assert inner["task"].done()


@pytest.mark.parametrize("timeout", [0, -1.0], ids=["zero", "negative"])
@pytest.mark.asyncio
async def test_result_within_with_no_time_left_never_starts_its_await(timeout: float) -> None:
    """As ``asyncio.wait_for`` does: the coroutine is cancelled before its first step."""
    ran: list[bool] = []

    async def body() -> str:
        ran.append(True)
        return "ran"

    with pytest.raises(asyncio.TimeoutError):
        await result_within(body(), timeout)
    assert ran == []


@pytest.mark.asyncio
async def test_await_within_with_no_time_left_is_none() -> None:
    ran: list[bool] = []

    async def body() -> None:
        ran.append(True)

    assert await await_within(body(), 0) is None
    assert ran == []


@pytest.mark.asyncio
async def test_a_finished_future_with_no_time_left_keeps_its_result() -> None:
    done: "asyncio.Future[str]" = asyncio.get_running_loop().create_future()
    done.set_result("ready")
    assert await result_within(done, 0) == "ready"


@pytest.mark.asyncio
async def test_a_caller_cancelled_with_no_time_left_is_still_cancelled() -> None:
    """The caller's cancel lands while the never-started await is joined."""

    async def bounded() -> None:
        await result_within(asyncio.Event().wait(), 0)

    task = asyncio.ensure_future(bounded())
    await asyncio.sleep(0)  # the task's first step: result_within is joining the cancelled await
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ── gather_cancelling: concurrent awaits that never orphan a sibling ─────────


def _others() -> "list[asyncio.Task[Any]]":
    return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]


@pytest.mark.asyncio
async def test_gather_cancelling_returns_every_result_in_argument_order():
    async def after(delay: float, value: int) -> int:
        await asyncio.sleep(delay)
        return value

    assert await gather_cancelling([after(0.02, 1), after(0, 2), after(0.01, 3)]) == [1, 2, 3]


@pytest.mark.asyncio
async def test_gather_cancelling_a_failure_cancels_and_joins_every_sibling():
    cancelled = asyncio.Event()

    async def failing() -> None:
        await asyncio.sleep(0)
        raise RuntimeError("died")

    async def forever() -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with pytest.raises(RuntimeError, match="died"):
        await gather_cancelling([failing(), forever()])
    assert cancelled.is_set(), "a sibling was orphaned, not cancelled"
    assert _others() == []


@pytest.mark.asyncio
async def test_gather_cancelling_the_callers_cancel_reaches_every_await():
    reached: list[str] = []

    async def loop(name: str) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            reached.append(name)
            raise

    task = asyncio.create_task(gather_cancelling([loop("a"), loop("b")]))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sorted(reached) == ["a", "b"]
    assert _others() == []


@pytest.mark.asyncio
async def test_gather_cancelling_a_sibling_that_drops_one_cancel_is_still_stopped():
    """One cancel is not always enough (``cancel_until_done``): it ends before the raise."""
    ended = asyncio.Event()

    async def failing() -> None:
        await asyncio.sleep(0)
        raise RuntimeError("died")

    async def drops_one_cancel() -> None:
        with contextlib.suppress(asyncio.CancelledError):  # dropped, as 3.10's wait_for can
            await asyncio.sleep(3600)
        try:
            await asyncio.sleep(3600)
        finally:
            ended.set()

    with pytest.raises(RuntimeError, match="died"):
        await gather_cancelling([failing(), drops_one_cancel()])
    assert ended.is_set()
    assert _others() == []


@pytest.mark.asyncio
async def test_gather_cancelling_refuses_a_non_awaitable_before_starting_anything():
    started: list[str] = []

    async def work() -> None:
        started.append("work")

    coro = work()
    with pytest.raises(TypeError, match="int"):
        await gather_cancelling([coro, 42])  # ty: ignore[invalid-argument-type] — the refusal under test
    assert started == []
    assert coro.cr_frame is None, "the coroutine it will never run was not closed"
    assert _others() == []


@pytest.mark.asyncio
async def test_gather_cancelling_a_second_cancel_during_cleanup_still_joins_every_await():
    """The caller cancelled again while the first sibling stops: the others are joined too."""
    stopping = asyncio.Event()
    finished: list[str] = []

    async def slow_to_stop(name: str) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            stopping.set()
            try:
                await asyncio.sleep(0.03)  # its stop, which the second cancel may cut short
            finally:
                finished.append(name)
            raise

    task = asyncio.create_task(gather_cancelling([slow_to_stop("a"), slow_to_stop("b")]))
    await asyncio.sleep(0.01)
    task.cancel()
    await stopping.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sorted(finished) == ["a", "b"]
    assert _others() == []


@pytest.mark.asyncio
async def test_in_argument_order_hands_each_back_in_argument_order_however_they_finished():
    finished: list[int] = []
    last_done = asyncio.Event()

    async def first() -> int:
        await last_done.wait()  # the first argument finishes after every other
        finished.append(0)
        return 0

    async def other(n: int) -> int:
        await asyncio.sleep(0)
        finished.append(n)
        if len(finished) == 2:
            last_done.set()
        return n

    async with in_argument_order([first(), other(1), other(2)]) as answers:
        read = [answer.result() async for answer in answers]
    assert finished[-1] == 0  # the first really did finish last ...
    assert read == [0, 1, 2]  # ... yet is handed back first
    assert _others() == []


@pytest.mark.asyncio
async def test_in_argument_order_a_reader_that_stops_early_waits_for_no_later_await():
    """The answer decided at the first argument: the one that never ends is cancelled and joined."""
    cancelled = asyncio.Event()

    async def now() -> str:
        return "decided"

    async def never() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def read_first() -> str:
        async with in_argument_order([now(), never()]) as answers:
            async for answer in answers:
                return answer.result()
        raise AssertionError("no answer")

    assert await asyncio.wait_for(read_first(), timeout=5) == "decided"
    assert cancelled.is_set(), "a later await was left running, not cancelled"
    assert _others() == []


@pytest.mark.asyncio
async def test_in_argument_order_raises_an_awaits_error_when_it_is_read():
    async def fails() -> int:
        raise RuntimeError("died")

    async def fine() -> int:
        return 1

    async with in_argument_order([fine(), fails()]) as answers:
        first = await answers.__anext__()
        assert first.result() == 1
        second = await answers.__anext__()
        with pytest.raises(RuntimeError, match="died"):
            second.result()
    assert _others() == []


@pytest.mark.asyncio
async def test_in_argument_order_the_callers_cancel_reaches_every_await():
    started = {name: asyncio.Event() for name in ("a", "b")}
    reached: list[str] = []

    async def loop(name: str) -> None:
        started[name].set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            reached.append(name)
            raise

    async def read_all() -> None:
        async with in_argument_order([loop("a"), loop("b")]) as answers:
            async for _ in answers:
                pass

    task = asyncio.create_task(read_all())
    for event in started.values():
        await event.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sorted(reached) == ["a", "b"]
    assert _others() == []


@pytest.mark.asyncio
async def test_in_argument_order_refuses_a_non_awaitable_before_starting_anything():
    started: list[str] = []

    async def work() -> None:
        started.append("work")

    coro = work()
    with pytest.raises(TypeError, match="in_argument_order takes awaitables; got int"):
        async with in_argument_order([coro, 42]):  # ty: ignore[invalid-argument-type] — the refusal under test
            pass
    assert started == []
    assert coro.cr_frame is None, "the coroutine it will never run was not closed"


@pytest.mark.asyncio
async def test_outcome_is_what_gather_returns_for_each_await():
    async def fine() -> int:
        return 1

    async def fails() -> int:
        raise RuntimeError("died")

    async def forever() -> None:
        await asyncio.sleep(3600)

    done = [asyncio.ensure_future(fine()), asyncio.ensure_future(fails())]
    cancelled = asyncio.ensure_future(forever())
    await asyncio.sleep(0)
    cancelled.cancel()
    gathered = await asyncio.gather(*done, cancelled, return_exceptions=True)
    mine = [outcome(f) for f in (*done, cancelled)]
    assert [type(g) for g in gathered] == [type(m) for m in mine]
    assert mine[0] == 1
    assert str(mine[1]) == "died"
