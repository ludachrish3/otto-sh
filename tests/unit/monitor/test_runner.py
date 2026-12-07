"""The deadline runner that bounds collection and dashboard serving."""

import asyncio
import time
from collections.abc import Awaitable, Callable

import pytest

from otto.monitor import runner
from otto.monitor.runner import RunOutcome, run_bounded
from tests._fixtures.clock import LONG_DEADLINE, stepped_loop_clock

# Every test bounds its own wait; this is the backstop for a hang.
pytestmark = pytest.mark.timeout(10)

_BOUND = 2.0
"""Seconds any single run_bounded call may take before a test fails."""


async def _forever() -> None:
    await asyncio.Event().wait()


async def _sleep_long() -> None:
    await asyncio.sleep(10)


def _blocking_serve(started: asyncio.Event, ended: asyncio.Event) -> Callable[[], Awaitable[None]]:
    """A serve that runs until cancelled, recording that it started and that it ended."""

    async def serve() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()

    return serve


@pytest.fixture
def armed(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    calls: list[None] = []
    monkeypatch.setattr(runner, "arm_stop_deadline", lambda: calls.append(None))
    return calls


@pytest.mark.asyncio
async def test_expiry_cancels_both_and_returns_expired(armed: list[None]) -> None:
    collection = asyncio.ensure_future(_forever())
    started, ended = asyncio.Event(), asyncio.Event()
    outcome = await asyncio.wait_for(
        run_bounded(collection=collection, serve=_blocking_serve(started, ended), duration=0.1),
        _BOUND,
    )
    assert outcome == RunOutcome("expired")
    assert collection.cancelled()
    assert started.is_set()
    assert ended.is_set()


@pytest.mark.asyncio
async def test_expiry_before_first_tick_returns(armed: list[None]) -> None:
    collection = asyncio.ensure_future(_sleep_long())
    outcome = await asyncio.wait_for(
        run_bounded(collection=collection, serve=None, duration=0), _BOUND
    )
    assert outcome == RunOutcome("expired")
    assert collection.cancelled()


@pytest.mark.asyncio
async def test_expiry_during_server_startup_stops(armed: list[None]) -> None:
    in_startup = asyncio.Event()
    drained = asyncio.Event()

    async def serve() -> None:
        # A fake startup that only cancellation ends.
        in_startup.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            drained.set()
            raise

    outcome = await asyncio.wait_for(
        run_bounded(collection=None, serve=serve, duration=0.1), _BOUND
    )
    assert outcome == RunOutcome("expired")
    assert in_startup.is_set()
    assert drained.is_set()


@pytest.mark.asyncio
async def test_serve_failure_racing_expiry_raises(armed: list[None]) -> None:
    duration = 0.1
    collection = asyncio.ensure_future(_forever())

    async def serve() -> None:
        # Raise past the deadline in the same step the loop sees it pass:
        # the wait returns with serve done AND no time left.
        await asyncio.sleep(0)
        time.sleep(duration + 0.05)  # noqa: ASYNC251 — blocks the loop on purpose: the deadline passes in this step
        raise RuntimeError("bind failed")

    with pytest.raises(RuntimeError, match="bind failed"):
        await asyncio.wait_for(
            run_bounded(collection=collection, serve=serve, duration=duration), _BOUND
        )
    assert collection.cancelled()


@pytest.mark.asyncio
async def test_headless_collection_failure_racing_expiry_is_collection_stopped(
    armed: list[None],
) -> None:
    duration = 0.1
    error = RuntimeError("collector died")

    async def collect() -> None:
        # Fail past the deadline in the same step the loop sees it pass.
        await asyncio.sleep(0)
        time.sleep(duration + 0.05)  # noqa: ASYNC251 — blocks the loop on purpose: the deadline passes in this step
        raise error

    collection = asyncio.ensure_future(collect())
    outcome = await asyncio.wait_for(
        run_bounded(collection=collection, serve=None, duration=duration), _BOUND
    )
    assert outcome == RunOutcome("collection_stopped", error=error)


@pytest.mark.asyncio
async def test_headless_collection_death_returns_collection_stopped(armed: list[None]) -> None:
    error = RuntimeError("collector died")

    async def collect() -> None:
        await asyncio.sleep(0)
        raise error

    collection = asyncio.ensure_future(collect())
    outcome = await asyncio.wait_for(
        run_bounded(collection=collection, serve=None, duration=5.0), _BOUND
    )
    assert outcome.reason == "collection_stopped"
    assert outcome.error is error
    assert armed == []


@pytest.mark.asyncio
async def test_dashboard_collection_death_keeps_serving(armed: list[None]) -> None:
    die = asyncio.Event()

    async def collect() -> None:
        await die.wait()
        raise RuntimeError("collector died")

    started, ended = asyncio.Event(), asyncio.Event()
    collection = asyncio.ensure_future(collect())
    with stepped_loop_clock() as clock:
        call = asyncio.ensure_future(
            run_bounded(
                collection=collection,
                serve=_blocking_serve(started, ended),
                duration=LONG_DEADLINE,
            )
        )
        await started.wait()
        # Halfway to the deadline the collection dies; serving goes on.
        clock.advance(LONG_DEADLINE / 2)
        die.set()
        await asyncio.wait({collection})
        await asyncio.sleep(0)
        assert not call.done()
        assert not ended.is_set()
        # The rest of the ORIGINAL duration ends it; a deadline restarted
        # when collection died would still be half a duration away.
        clock.advance(LONG_DEADLINE / 2)
        outcome = await asyncio.wait_for(call, _BOUND)
    # The run served to its end, and still carries the death for its exit.
    assert outcome.reason == "expired"
    assert isinstance(outcome.error, RuntimeError)
    assert ended.is_set()


@pytest.mark.asyncio
async def test_a_dashboard_stopped_after_collection_died_carries_the_error(
    armed: list[None],
) -> None:
    error = RuntimeError("collector died")
    release = asyncio.Event()

    async def collect() -> None:
        await asyncio.sleep(0)
        raise error

    async def serve() -> None:
        # Returns as server.stop() makes serve() return.
        await release.wait()

    collection = asyncio.ensure_future(collect())
    call = asyncio.ensure_future(run_bounded(collection=collection, serve=serve, duration=None))
    await asyncio.wait({collection})
    await asyncio.sleep(0)
    assert not call.done()
    release.set()
    outcome = await asyncio.wait_for(call, _BOUND)
    assert outcome == RunOutcome("served", error=error)


@pytest.mark.asyncio
async def test_a_collection_cancelled_under_a_dashboard_carries_nothing(
    armed: list[None],
) -> None:
    """Only a death is carried: a collection that ended cancelled is not one."""

    async def collect() -> None:
        await asyncio.sleep(0)
        raise asyncio.CancelledError

    collection = asyncio.ensure_future(collect())
    with stepped_loop_clock() as clock:
        call = asyncio.ensure_future(
            run_bounded(collection=collection, serve=_forever, duration=LONG_DEADLINE)
        )
        await asyncio.wait({collection})
        clock.advance()
        outcome = await asyncio.wait_for(call, _BOUND)
    assert outcome == RunOutcome("expired")


@pytest.mark.asyncio
async def test_conclude_runs_at_expiry_after_collection_and_before_the_deadline(
    armed: list[None],
) -> None:
    """At expiry: collection stops, *conclude* runs, then the deadline arms and serving stops."""
    collection = asyncio.ensure_future(_forever())
    started, ended = asyncio.Event(), asyncio.Event()
    seen: list[tuple[bool, int, bool]] = []

    async def conclude() -> None:
        seen.append((collection.cancelled(), len(armed), ended.is_set()))

    with stepped_loop_clock() as clock:
        call = asyncio.ensure_future(
            run_bounded(
                collection=collection,
                serve=_blocking_serve(started, ended),
                duration=LONG_DEADLINE,
                conclude=conclude,
            )
        )
        await started.wait()
        clock.advance()
        outcome = await asyncio.wait_for(call, _BOUND)
    assert outcome == RunOutcome("expired")
    assert seen == [(True, 0, False)]
    assert armed == [None]
    assert ended.is_set()


@pytest.mark.asyncio
async def test_a_failing_conclude_still_arms_and_stops_serving(armed: list[None]) -> None:
    started, ended = asyncio.Event(), asyncio.Event()

    async def conclude() -> None:
        raise OSError("disk full")

    with stepped_loop_clock() as clock:
        call = asyncio.ensure_future(
            run_bounded(
                collection=asyncio.ensure_future(_forever()),
                serve=_blocking_serve(started, ended),
                duration=LONG_DEADLINE,
                conclude=conclude,
            )
        )
        await started.wait()
        clock.advance()
        with pytest.raises(OSError, match="disk full"):
            await asyncio.wait_for(call, _BOUND)
    assert armed == [None]
    assert ended.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["served", "collection_stopped"])
async def test_conclude_is_only_for_expiry(ending: str, armed: list[None]) -> None:
    """A run that ended another way is concluded by the caller's own finish."""
    concluded: list[None] = []

    async def conclude() -> None:
        concluded.append(None)

    async def ends() -> None:
        await asyncio.sleep(0)
        if ending == "collection_stopped":
            raise RuntimeError("collector died")

    if ending == "served":
        kwargs = {"collection": asyncio.ensure_future(_forever()), "serve": ends}
    else:
        kwargs = {"collection": asyncio.ensure_future(ends()), "serve": None}
    outcome = await asyncio.wait_for(run_bounded(**kwargs, duration=5.0, conclude=conclude), _BOUND)
    assert outcome.reason == ending
    assert concluded == []


@pytest.mark.asyncio
async def test_no_child_survives_external_cancel(armed: list[None]) -> None:
    collection = asyncio.ensure_future(_forever())
    started, ended = asyncio.Event(), asyncio.Event()
    call = asyncio.ensure_future(
        run_bounded(collection=collection, serve=_blocking_serve(started, ended), duration=None)
    )
    await asyncio.wait_for(started.wait(), _BOUND)
    call.cancel()
    await asyncio.wait({call}, timeout=_BOUND)
    assert call.cancelled()
    assert collection.cancelled()
    assert ended.is_set()


@pytest.mark.asyncio
async def test_no_duration_waits_for_serve(armed: list[None]) -> None:
    release = asyncio.Event()
    collection = asyncio.ensure_future(_forever())

    async def serve() -> None:
        # Returns as server.stop() makes serve() return.
        await release.wait()

    call = asyncio.ensure_future(run_bounded(collection=collection, serve=serve, duration=None))
    await asyncio.sleep(0.05)
    assert not call.done()
    release.set()
    outcome = await asyncio.wait_for(call, _BOUND)
    assert outcome == RunOutcome("served")
    assert collection.cancelled()
    assert armed == []


@pytest.mark.asyncio
async def test_external_cancel_propagates(armed: list[None]) -> None:
    call = asyncio.ensure_future(
        run_bounded(collection=asyncio.ensure_future(_forever()), serve=None, duration=5.0)
    )
    await asyncio.sleep(0)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(call, _BOUND)


@pytest.mark.asyncio
async def test_expiry_arms_stop_deadline(armed: list[None]) -> None:
    outcome = await asyncio.wait_for(
        run_bounded(collection=asyncio.ensure_future(_forever()), serve=None, duration=0),
        _BOUND,
    )
    assert outcome == RunOutcome("expired")
    assert armed == [None]


@pytest.mark.asyncio
async def test_a_collection_death_in_the_same_wait_as_the_serve_return_is_carried(
    armed: list[None],
) -> None:
    """Both tasks done in one wait: the served outcome still carries the collection's death."""
    error = RuntimeError("collector died")
    go = asyncio.Event()

    async def collect() -> None:
        await go.wait()
        raise error

    async def serve() -> None:
        await go.wait()

    collection = asyncio.ensure_future(collect())
    call = asyncio.ensure_future(run_bounded(collection=collection, serve=serve, duration=None))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    go.set()  # both finish in the same loop pass, so one wait sees both done
    outcome = await asyncio.wait_for(call, _BOUND)
    assert outcome == RunOutcome("served", error=error)


@pytest.mark.asyncio
async def test_a_server_failure_during_conclude_is_raised_not_expired(armed: list[None]) -> None:
    """Serving dies while the session concludes: the run fails, after conclude and the arm."""
    started = asyncio.Event()
    fail, failed = asyncio.Event(), asyncio.Event()
    concluded: list[None] = []

    async def serve() -> None:
        started.set()
        await fail.wait()
        failed.set()
        raise RuntimeError("server died")

    async def conclude() -> None:
        fail.set()
        await failed.wait()  # serve() raised in the step that set this
        concluded.append(None)

    with stepped_loop_clock() as clock:
        call = asyncio.ensure_future(
            run_bounded(
                collection=asyncio.ensure_future(_forever()),
                serve=serve,
                duration=LONG_DEADLINE,
                conclude=conclude,
            )
        )
        await started.wait()
        clock.advance()
        with pytest.raises(RuntimeError, match="server died"):
            await asyncio.wait_for(call, _BOUND)
    assert concluded == [None]
    assert armed == [None]


@pytest.mark.asyncio
async def test_a_drain_that_raises_on_cancellation_is_raised_not_expired(
    armed: list[None],
) -> None:
    """A serve() whose cancellation surfaces a failure (uvicorn's startup error) fails the run."""
    started = asyncio.Event()

    async def serve() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise RuntimeError("startup failed") from None

    with stepped_loop_clock() as clock:
        call = asyncio.ensure_future(
            run_bounded(collection=None, serve=serve, duration=LONG_DEADLINE)
        )
        await started.wait()
        clock.advance()
        with pytest.raises(RuntimeError, match="startup failed"):
            await asyncio.wait_for(call, _BOUND)
    assert armed == [None]


@pytest.mark.asyncio
async def test_a_collection_that_raises_on_cancellation_at_expiry_is_carried(
    armed: list[None],
) -> None:
    started = asyncio.Event()
    error = RuntimeError("collector failed while stopping")

    async def collect() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise error from None

    with stepped_loop_clock() as clock:
        call = asyncio.ensure_future(
            run_bounded(
                collection=asyncio.ensure_future(collect()), serve=None, duration=LONG_DEADLINE
            )
        )
        await started.wait()
        clock.advance()
        outcome = await asyncio.wait_for(call, _BOUND)
    assert outcome == RunOutcome("expired", error=error)
