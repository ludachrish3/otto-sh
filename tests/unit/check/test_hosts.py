"""``otto.check.hosts``: one call per host at once, results and failures in the given order."""

import asyncio
from collections.abc import Iterator

import pytest

from otto.check.hosts import alongside, on_every_host


async def _after(ticks: int, value: object, log: list[object]) -> object:
    """Return *value* after *ticks* turns of the event loop, logging when it finishes."""
    for _ in range(ticks):
        await asyncio.sleep(0)
    log.append(value)
    if isinstance(value, BaseException):
        raise value
    return value


class TestOnEveryHost:
    @pytest.mark.asyncio
    async def test_the_calls_run_at_once_and_return_in_the_given_order(self) -> None:
        log: list[object] = []
        got = await on_every_host([_after(3, "a", log), _after(1, "b", log), _after(2, "c", log)])
        assert got == ["a", "b", "c"]
        assert log == ["b", "c", "a"]  # finished in their own time: they overlapped

    @pytest.mark.asyncio
    async def test_every_call_finishes_before_the_first_failure_in_order_is_raised(self) -> None:
        log: list[object] = []
        first, second = ValueError("first in order"), ValueError("second in order")
        with pytest.raises(ValueError, match="first in order"):
            await on_every_host(
                [_after(1, "a", log), _after(3, first, log), _after(2, second, log)]
            )
        assert log == ["a", second, first]  # all three ran to the end

    @pytest.mark.asyncio
    async def test_no_calls_is_an_empty_list(self) -> None:
        assert await on_every_host([]) == []

    @pytest.mark.asyncio
    async def test_a_call_that_cannot_be_built_closes_the_ones_already_made(self) -> None:
        """No coroutine is left unawaited when building a later one raises."""
        made: list[object] = []

        def calls() -> Iterator[object]:
            coro = _after(0, "a", [])
            made.append(coro)
            yield coro
            raise KeyError("no such host")

        with pytest.raises(KeyError, match="no such host"):
            await on_every_host(calls())  # type: ignore[arg-type]
        (coro,) = made
        assert coro.cr_frame is None  # closed  # type: ignore[attr-defined]


class TestAlongside:
    @pytest.mark.asyncio
    async def test_two_calls_of_different_types_run_at_once(self) -> None:
        log: list[object] = []
        got = await alongside(_after(2, "chain", log), _after(1, 7, log))
        assert (got.first, got.second) == ("chain", 7)
        assert log == [7, "chain"]

    @pytest.mark.asyncio
    async def test_the_first_call_s_failure_wins_when_both_fail(self) -> None:
        log: list[object] = []
        with pytest.raises(ValueError, match="first"):
            await alongside(_after(2, ValueError("first"), log), _after(1, KeyError("x"), log))
        assert len(log) == 2
