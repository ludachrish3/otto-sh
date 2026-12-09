"""``Results.gather``: run awaits concurrently and aggregate them through ``collect``."""

import asyncio

import pytest

from otto.result import CommandResult, Results
from otto.utils import Status


def _ran(command: str, *, ok: bool = True, msg: str = "") -> CommandResult:
    return CommandResult(
        status=Status.Success if ok else Status.Failed,
        command=command,
        retcode=0 if ok else 1,
        msg=msg,
    )


async def _later(value: object, delay: float = 0.0) -> object:
    await asyncio.sleep(delay)
    return value


@pytest.mark.asyncio
async def test_gather_keeps_argument_order_and_flattens_a_results_in_place():
    res = await Results.gather(
        _later(_ran("a"), 0.02),
        _later(Results.collect(items=[_ran("b"), _ran("c")])),
        _later(_ran("d"), 0.01),
    )
    assert [e.command for e in res] == ["a", "b", "c", "d"]
    assert res.status is Status.Success
    assert res.msg == ""


@pytest.mark.asyncio
async def test_gather_builds_through_collect_so_it_derives_the_message():
    res = await Results.gather(
        _later(_ran("a")),
        _later(_ran("b", ok=False, msg="b broke")),
    )
    expected = Results.collect(items=[_ran("a"), _ran("b", ok=False, msg="b broke")])
    assert (res.status, res.msg, list(res)) == (expected.status, expected.msg, list(expected))


@pytest.mark.asyncio
async def test_gather_refuses_an_await_that_returned_something_else():
    with pytest.raises(TypeError, match=r"Results\.gather.*str"):
        await Results.gather(_later(_ran("a")), _later("not a result"))  # ty: ignore[invalid-argument-type] — the refusal under test


@pytest.mark.asyncio
async def test_gather_propagates_the_first_exception_and_orphans_nothing():
    stopped = asyncio.Event()

    async def boom() -> CommandResult:
        await asyncio.sleep(0)
        raise ConnectionError("host gone")

    async def slow() -> CommandResult:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            stopped.set()
            raise
        return _ran("never")

    with pytest.raises(ConnectionError, match="host gone"):
        await Results.gather(boom(), slow())
    assert stopped.is_set()
    assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []
