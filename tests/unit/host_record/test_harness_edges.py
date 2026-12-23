"""The harness's own edges: what a call leaves behind, names it gives, records it stores."""

import asyncio
import socket

import pytest

from ._install import installed, settle
from ._ledger import HarnessFault, Ledger
from ._marks import GENERATION
from ._record import Recorder, group_probes, record_file
from .scenarios_ssh import build_world


def _installed():
    ledger = Ledger()
    return installed(build_world("base"), Recorder(ledger), ledger), ledger


@pytest.mark.asyncio
async def test_a_task_or_timer_a_call_leaves_running_is_a_fault_named_and_cancelled():
    async def lingers() -> None:
        await asyncio.sleep(3600)

    def later() -> None:
        pass

    loop = asyncio.get_running_loop()
    context, ledger = _installed()
    with context as clock:
        task = loop.create_task(lingers())
        loop.call_later(60, later)
        await asyncio.sleep(0)
        await settle(clock, ledger)
        assert task.cancelled()
    here = "test_a_task_or_timer_a_call_leaves_running_is_a_fault_named_and_cancelled.<locals>"
    assert ledger.faults == [
        f"left running: task {here}.lingers",
        f"left running: timer {here}.later",
    ]


@pytest.mark.asyncio
async def test_a_leftover_not_settled_is_still_caught_at_the_boundary():
    loop = asyncio.get_running_loop()
    context, ledger = _installed()
    with context:
        task = loop.create_task(asyncio.sleep(3600))
    assert len(ledger.faults) == 1
    assert ledger.faults[0].startswith("left running: task")
    await asyncio.sleep(0)
    assert task.cancelled()


@pytest.mark.asyncio
async def test_a_name_lookup_while_installed_is_a_fault_and_a_numeric_parse_is_not():
    context, ledger = _installed()
    with context:
        assert socket.getaddrinfo("10.9.9.10", None, flags=socket.AI_NUMERICHOST)
        with pytest.raises(HarnessFault, match="a lookup"):
            socket.getaddrinfo("box", None)
    assert len(ledger.faults) == 1


@pytest.mark.asyncio
async def test_an_inner_timeout_is_not_counted_as_the_outer_waits_expiry():
    async def raises_its_own() -> None:
        raise asyncio.TimeoutError

    context, _ledger = _installed()
    with context as clock:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(raises_its_own(), 30)
        assert clock.expired == []
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), 30)
    assert len(clock.expired) == 1


def test_one_password_cannot_take_two_names():
    ledger = Ledger()
    recorder = Recorder(ledger)
    recorder.name_secret("pw-1", "alice")
    recorder.name_secret("pw-1", "alice")
    with pytest.raises(HarnessFault, match="named both 'alice' and 'bob'"):
        recorder.name_secret("pw-1", "bob")


def test_probes_after_a_switch_are_a_run_of_their_own_after_it():
    steps = [
        {"step": "userland-probe", "channel": "c1", "as": "alice"},
        {"step": "userland-probe", "channel": "c1", "as": "alice"},
        {"step": "switched", "channel": "c1", "to": "bob"},
        {"step": "userland-probe", "channel": "c1", "as": "bob"},
        {"step": "userland-probe", "channel": "c2", "as": "alice"},
        {"step": "userland-probe", "channel": "c1", "as": "bob"},
    ]
    assert group_probes(steps) == [
        {"step": "userland-probed", "channel": "c1", "as": "alice", "probes": 2},
        {"step": "switched", "channel": "c1", "to": "bob"},
        {"step": "userland-probed", "channel": "c1", "as": "bob", "probes": 2},
        {"step": "userland-probed", "channel": "c2", "as": "alice", "probes": 1},
    ]


def test_a_record_id_naming_two_different_contents_is_a_fault(monkeypatch):
    from . import _record

    monkeypatch.setattr(_record, "content_id", lambda prefix, _obj: f"{prefix}same")
    row = {"id": "a", "live": {"outside": [], "outcome": {"outcome": "completed"}}, "dry": None}
    other = {"id": "b", "live": {"outside": [], "outcome": {"outcome": "refused"}}, "dry": None}
    with pytest.raises(HarnessFault, match="outcome id osame names two"):
        record_file({}, [row, other])


@pytest.mark.asyncio
async def test_a_channel_on_a_closed_ssh_connection_is_a_fault_and_closing_ends_its_shells():
    from ._generate import name_world_secrets
    from ._shell import load_scripts
    from .double_ssh import SshDouble
    from .scenarios_ssh import LOGIN, PASSWORDS

    load_scripts()  # This direct connection runs outside installed(), which registers the steps.
    world = build_world("base")
    ledger = Ledger()
    recorder = Recorder(ledger)
    name_world_secrets(recorder, world)
    double = SshDouble(world, recorder, ledger)
    conn = await double.connect(world.address, username=LOGIN, password=PASSWORDS[LOGIN])
    process = await conn.create_process(term_type="xterm")
    conn.close()
    assert process.shell.ended
    with pytest.raises(HarnessFault, match="closed connection"):
        await conn.create_process("id -un")


@pytest.mark.asyncio
async def test_a_line_the_bridge_never_takes_is_a_fault_not_a_spin():
    from .double_login import MOST_POLLS, Key, Terminal

    ledger = Ledger()
    terminal = Terminal(Recorder(ledger), ledger)
    terminal.keys = [Key("exit")]
    terminal._queue = asyncio.Queue()
    terminal._queue.put_nowait(b"never taken\n")
    for _ in range(MOST_POLLS):
        terminal._advance()
    with pytest.raises(HarnessFault, match=f"after {MOST_POLLS} looks"):
        terminal._advance()


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [0.1, 0.2, 0.3])
async def test_a_wait_for_that_expires_is_counted_at_any_clock_magnitude(monkeypatch, timeout):
    """The expiry is told by who cancelled the awaited thing, never by float arithmetic on
    the clock: a base far from zero (a machine long up) changes nothing."""
    import types

    from tests._fixtures import clock as clock_module

    far = types.SimpleNamespace(monotonic=lambda: 1e12)
    monkeypatch.setattr(clock_module, "time", far)
    context, _ledger = _installed()
    with context as clock:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), timeout)
        assert asyncio.get_running_loop().time() >= 1e12
    assert len(clock.expired) == 1


@pytest.mark.asyncio
async def test_a_callback_a_close_puts_on_the_ready_queue_runs_inside_its_own_call():
    loop = asyncio.get_running_loop()
    ran: list[str] = []
    context, ledger = _installed()
    with context as clock:
        loop.call_soon(ran.append, "closed")  # as a double's close reports its loss
        await settle(clock, ledger)
        assert ran == ["closed"]
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_a_call_cancelled_midway_closes_its_host_and_leaves_nothing_running(monkeypatch):
    from . import _generate
    from .calls import Call
    from .scenarios import scenarios

    started = asyncio.Event()
    closed: list[object] = []
    real_close = _generate._close

    async def close(host, ledger):
        closed.append(host)
        await real_close(host, ledger)

    async def hangs(host, scenario, kind):
        await host.run("id -un")
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(_generate, "_close", close)
    loop = asyncio.get_running_loop()
    before = asyncio.all_tasks(loop)
    call = Call("hangs", "run", None, "x", "", hangs)
    task = loop.create_task(_generate.run_call(scenarios()["unix-ssh"], call, dry_run=False))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(closed) == 1
    assert asyncio.all_tasks(loop) - before == set()


async def _outcome_of(wait_for, make, timeout):
    """What ``wait_for(make(), timeout)`` did: its value, or its error's type and cause's."""
    try:
        return ("returned", await wait_for(make(), timeout))
    except BaseException as exc:  # noqa: BLE001 -- the outcome is what is compared
        cause = type(exc.__cause__).__name__ if exc.__cause__ is not None else None
        return ("raised", type(exc).__name__, cause)


def _done(value=None, error=None):
    future = asyncio.get_running_loop().create_future()
    if error is None:
        future.set_result(value)
    else:
        future.set_exception(error)
    return future


async def _quick():
    return "quick"


async def _never():
    await asyncio.Event().wait()


async def _own_timeout():
    raise asyncio.TimeoutError


RETURNED, RAISED = "returned", "raised"
TIMEOUT = ("raised", "TimeoutError", None)
EXPIRED = ("raised", "TimeoutError", "CancelledError")
WAIT_FOR_THROUGH_311 = {
    # (awaitable, timeout): what wait_for did through Python 3.11, written out.
    ("done-future", None): (RETURNED, "value"),
    ("done-future", 0): (RETURNED, "value"),
    ("done-future", -1): (RETURNED, "value"),
    ("done-future", 0.5): (RETURNED, "value"),
    ("done-future-timeout", None): TIMEOUT,
    ("done-future-timeout", 0): TIMEOUT,
    ("done-future-timeout", -1): TIMEOUT,
    ("done-future-timeout", 0.5): TIMEOUT,
    ("task", None): (RETURNED, "quick"),
    ("task", 0): EXPIRED,  # a task not yet started is cancelled before its first step
    ("task", -1): EXPIRED,
    ("task", 0.5): (RETURNED, "quick"),
    ("coroutine", None): (RETURNED, "quick"),
    ("coroutine", 0): EXPIRED,
    ("coroutine", -1): EXPIRED,
    ("coroutine", 0.5): (RETURNED, "quick"),
    ("never", 0): EXPIRED,
    ("never", -1): EXPIRED,
    ("never", 0.5): EXPIRED,
    ("own-timeout", None): TIMEOUT,
    ("own-timeout", 0): EXPIRED,  # never started: its own TimeoutError is never raised
    ("own-timeout", -1): EXPIRED,
    ("own-timeout", 0.5): TIMEOUT,
}
"""The reference the harness's ``wait_for`` is held to on every Python. 3.12's own
``wait_for`` gives these same outcomes; it differs only in the loop turns it takes (the
hop test), which is what the harness fixes."""


def _makers():
    return {
        "done-future": lambda: _done("value"),
        "done-future-timeout": lambda: _done(error=asyncio.TimeoutError()),
        "task": lambda: asyncio.ensure_future(_quick()),
        "coroutine": _quick,
        "never": _never,
        "own-timeout": _own_timeout,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "timeout"), sorted(WAIT_FOR_THROUGH_311, key=str))
async def test_the_counted_wait_for_is_wait_for_as_through_311_for_every_timeout(name, timeout):
    """Same value, or same error and cause, as the written reference; every coroutine
    awaited; only the wait's own expiry counted."""
    import warnings

    expected = WAIT_FOR_THROUGH_311[(name, timeout)]
    context, _ledger = _installed()
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        with context as clock:
            counted = await _outcome_of(asyncio.wait_for, _makers()[name], timeout)
    assert counted == expected
    assert len(clock.expired) == (1 if expected == EXPIRED else 0)


@pytest.mark.asyncio
async def test_a_caller_cancelled_from_outside_gets_cancelled_and_the_inner_await_ends():
    inner_ended = asyncio.Event()

    async def inner() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            inner_ended.set()

    context, _ledger = _installed()
    with context as clock:
        caller = asyncio.ensure_future(asyncio.wait_for(inner(), 30))
        await asyncio.sleep(0)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert inner_ended.is_set()
    assert clock.expired == []


@pytest.mark.asyncio
async def test_the_counted_wait_for_takes_the_loop_turns_wait_for_took_through_311():
    """The hop the harness keeps: the awaitable starts in a task of its own and the
    caller resumes through a waiter. Removing either changes the turns counted here, on
    every Python (3.12's own wait_for takes fewer)."""
    loop = asyncio.get_running_loop()
    turns = 0
    running = True

    def tick() -> None:
        nonlocal turns
        turns += 1
        if running:
            loop.call_soon(tick)

    context, _ledger = _installed()
    with context:
        loop.call_soon(tick)
        await asyncio.sleep(0)
        start = turns
        assert await asyncio.wait_for(_quick(), 30) == "quick"
        taken = turns - start
        running = False
    assert taken == TURNS_THROUGH_311


TURNS_THROUGH_311 = 3
"""Turns a ``wait_for`` of an at-once coroutine takes through 3.11: start the task, run
it to its end (releasing the waiter), resume the caller."""


@pytest.mark.asyncio
async def test_a_virtual_wait_reads_back_equal_to_float_rounding_at_a_large_clock_base(
    monkeypatch,
):
    """:data:`FLOAT_ROUNDING` holds where the ulp step is largest the bound allows for:
    a base of 1e9 seconds, far past any real uptime."""
    import types

    from tests._fixtures import clock as clock_module
    from tests._fixtures.clock import FLOAT_ROUNDING

    monkeypatch.setattr(clock_module, "time", types.SimpleNamespace(monotonic=lambda: 1e9))
    context, _ledger = _installed()
    with context as clock:
        before = asyncio.get_running_loop().time()
        assert before >= 1e9
        for delay in (1.5, 0.3, 0.1):
            await asyncio.sleep(delay)
        assert asyncio.get_running_loop().time() - before == pytest.approx(1.9, abs=FLOAT_ROUNDING)
    assert clock.virtual_seconds == pytest.approx(1.9, abs=FLOAT_ROUNDING)


@pytest.mark.asyncio
async def test_callbacks_that_schedule_callbacks_all_run_inside_the_call():
    loop = asyncio.get_running_loop()
    ran: list[int] = []

    def chain(n: int) -> None:
        ran.append(n)
        if n < 5:
            loop.call_soon(chain, n + 1)

    context, ledger = _installed()
    with context as clock:
        loop.call_soon(chain, 1)
        await settle(clock, ledger)
        assert ran == [1, 2, 3, 4, 5]
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_a_ready_queue_that_never_empties_is_a_fault(monkeypatch):
    from . import _install

    monkeypatch.setattr(_install, "MOST_TURNS", 10)
    loop = asyncio.get_running_loop()
    stop = False

    def forever() -> None:
        if not stop:
            loop.call_soon(forever)

    context, ledger = _installed()
    with context as clock:
        loop.call_soon(forever)
        with pytest.raises(HarnessFault, match="not empty after 10 turns"):
            await settle(clock, ledger)
        stop = True
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_test_outside_the_generation_group_cannot_make_a_scenario():
    """The unit lanes stay fast: only the host-record lane makes scenarios."""
    from ._generate import collect

    with pytest.raises(HarnessFault, match="outside the generation group"):
        await collect("unix-ssh")


@pytest.mark.asyncio
async def test_a_cached_generation_is_refused_outside_the_group_too(monkeypatch):
    """A scenario a generation test already made in this process is not handed out."""
    from . import _generate

    monkeypatch.setitem(_generate._COLLECTED, "unix-ssh", _generate.Generation({}))
    with pytest.raises(HarnessFault, match="outside the generation group"):
        await _generate.collected("unix-ssh")


@GENERATION
def test_the_generation_group_carries_the_lane_marker_and_its_allowance(request):
    from ._marks import GENERATION_SECONDS, LANE

    assert request.node.get_closest_marker(LANE) is not None
    assert request.node.get_closest_marker("timeout").args == (GENERATION_SECONDS,)
