"""The shell-route stop of a command otto gives up on: one bound, owned by ``compensate``.

A timed-out, password-refused or cancelled command is interrupted and the
shell confirmed under one bound, before the call returns; a stop that cannot
confirm leaves the session dead, and a cancellation landing during it is held
until it ends.
"""

import asyncio

import pytest
from pydantic import SecretStr

import otto.host.session as session_mod
from otto import invocation
from otto.host.command_frame import ZephyrFrame
from otto.host.errors import PasswordRefusedError
from otto.host.host import CredentialExpect
from otto.host.session import ShellSession
from otto.utils import wait_for_async
from tests._fixtures.clock import LONG_DEADLINE, stepped_loop_clock
from tests._fixtures.session_stop import old_mark_only
from tests.unit.host._session_feed import scripted_shell, scripted_shell_unopened
from tests.unit.host.test_session import idle_exec_sessions
from tests.unit.host.test_session_exec_pooled import _exec, _mgr

pytestmark = [pytest.mark.asyncio]


def _stop_tasks() -> list[asyncio.Task]:
    return [t for t in asyncio.all_tasks() if "_stop_interrupted_command" in repr(t.get_coro())]


def _answer(pattern: str, secret: str) -> CredentialExpect:
    # host.py: user and host are required
    return CredentialExpect(
        pattern, SecretStr(secret), user="admin", host="box", refused_on_repeat=True
    )


async def test_a_started_command_that_times_out_is_stopped_under_the_bound():
    s = await scripted_shell()
    r = await s.run_cmd(cmd="c", timeout=0.2)
    assert s.began.is_set()
    assert r.timed_out
    assert s.ops.index("write:'\\x03'") > s.ops.index(next(o for o in s.ops if "BEGIN" in o))
    assert s.ops.count("write:'\\x03'") == 1
    assert not s._needs_recovery
    assert s.alive
    assert _stop_tasks() == []


async def test_a_zero_budget_still_runs_the_one_stop():
    s = await scripted_shell()
    r = await s.run_cmd(cmd="c", timeout=0)
    assert r.timed_out
    assert s.ops.count("write:'\\x03'") == 1
    assert s.alive
    assert _stop_tasks() == []


async def test_the_value_is_frozen_before_the_stop_and_recovery_adds_nothing():
    s = await scripted_shell(after_interrupt="^C\r\n$ ")
    r = await s.run_cmd(cmd="c", timeout=0.2)
    assert r.output == "Command timed out after 0.2s"


@pytest.mark.timeout(10)
async def test_a_blocked_interrupt_write_is_bounded_and_leaves_the_session_dead(monkeypatch):
    for name in ("_RECOVERY_TIMEOUT", "_RECOVERY_SETTLE", "_RECOVERY_PROBE_TIMEOUT"):
        monkeypatch.setattr(session_mod, name, 0.01)
    s = await scripted_shell(write_blocks_from="\x03")
    r = await s.run_cmd(cmd="c", timeout=0.2)
    assert r.timed_out
    assert s._needs_recovery
    assert not s.alive
    assert _stop_tasks() == []


async def test_an_unconfirmed_recovery_leaves_the_session_dead():
    s = await scripted_shell(confirms=False)
    r = await s.run_cmd(cmd="c", timeout=0.2)
    assert r.timed_out
    assert not s.alive


async def test_a_cancel_landing_during_the_timeout_stop_is_held_until_the_stop_resolves():
    s = await scripted_shell(hold_probe=True)
    task = asyncio.ensure_future(s.run_cmd(cmd="c", timeout=0.2))
    await s.probe_sent.wait()
    task.cancel()
    s.probe_reply.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not s._needs_recovery
    assert s.alive
    assert _stop_tasks() == []


async def test_a_refused_password_is_stopped_the_same_way():
    s = await scripted_shell(prompt_twice="pw:")
    with pytest.raises(PasswordRefusedError):
        await s.run_cmd(cmd="c", timeout=5, expects=[_answer("pw:", "x")])
    assert s.ops.count("write:'\\x03'") == 1
    assert not s._needs_recovery
    assert s.alive


async def test_an_ordinary_command_completes_without_a_stop():
    # the fixture's sunny path
    s = await scripted_shell(replies={"true": ("", 0)})
    r = await s.run_cmd(cmd="true", timeout=5)
    assert (r.timed_out, r.retcode) == (False, 0)
    assert "write:'\\x03'" not in s.ops


async def test_a_timed_out_pooled_exec_whose_stop_fails_is_closed_not_pooled():
    mgr = _mgr()
    mgr._session_factory = lambda **kw: scripted_shell_unopened(confirms=False)
    r = await _exec(mgr, cmd="c", timeout=0.2)
    assert r.timed_out
    assert idle_exec_sessions(mgr) == []


async def test_a_timed_out_zephyr_command_is_stopped_under_the_same_bound():
    s = await scripted_shell(frame=ZephyrFrame())
    r = await s.run_cmd(cmd="c", timeout=0.2)
    assert r.timed_out
    assert s.ops.count("write:'\\x03'") == 1
    assert not s._needs_recovery
    assert s.alive


async def _cancel_once_begun(s, task):
    await s.began.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.timeout(10)
async def test_a_cancel_stops_the_command_before_the_cancel_returns():
    s = await scripted_shell()
    await _cancel_once_begun(s, asyncio.ensure_future(s.run_cmd(cmd="c", timeout=60)))
    assert s.ops.count("write:'\\x03'") == 1
    assert not s._needs_recovery
    assert s.alive
    assert _stop_tasks() == []


@pytest.mark.timeout(10)
async def test_a_second_cancel_is_held_until_the_stop_resolves():
    s = await scripted_shell(hold_probe=True)
    task = asyncio.ensure_future(s.run_cmd(cmd="c", timeout=60))
    await s.began.wait()
    task.cancel()
    await s.probe_sent.wait()
    task.cancel()
    s.probe_reply.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not s._needs_recovery
    assert s.alive
    assert _stop_tasks() == []


@pytest.mark.timeout(10)
async def test_a_blocked_interrupt_on_cancel_is_bounded_and_leaves_the_session_marked(
    monkeypatch,
):
    for name in ("_RECOVERY_TIMEOUT", "_RECOVERY_SETTLE", "_RECOVERY_PROBE_TIMEOUT"):
        monkeypatch.setattr(session_mod, name, 0.01)
    # the command is written; the interrupt blocks
    s = await scripted_shell(write_blocks_from="\x03")
    await _cancel_once_begun(s, asyncio.ensure_future(s.run_cmd(cmd="c", timeout=60)))
    assert s._needs_recovery
    assert not s.alive
    assert _stop_tasks() == []
    with pytest.raises(RuntimeError, match="session is not alive"):
        await s.run_cmd(cmd="true", timeout=5)


@pytest.mark.timeout(10)
@pytest.mark.parametrize("op", ["run_cmd", "send", "expect"])
async def test_a_session_a_cancel_left_dead_receives_nothing_further(op, monkeypatch):
    for name in ("_RECOVERY_TIMEOUT", "_RECOVERY_SETTLE", "_RECOVERY_PROBE_TIMEOUT"):
        monkeypatch.setattr(session_mod, name, 0.01)
    s = await scripted_shell(write_blocks_from="\x03")
    await _cancel_once_begun(s, asyncio.ensure_future(s.run_cmd(cmd="c", timeout=60)))
    assert not s.alive
    before = list(s.ops)
    calls = {
        "run_cmd": lambda: s.run_cmd(cmd="true", timeout=5),
        "send": lambda: s.send("x\n"),
        "expect": lambda: s.expect("x", timeout=5),
    }
    with pytest.raises(RuntimeError, match="session is not alive"):
        await calls[op]()
    assert s.ops == before


@pytest.mark.timeout(10)
async def test_a_pooled_exec_cancelled_with_a_blocked_interrupt_is_disposed(monkeypatch):
    for name in ("_RECOVERY_TIMEOUT", "_RECOVERY_SETTLE", "_RECOVERY_PROBE_TIMEOUT"):
        monkeypatch.setattr(session_mod, name, 0.01)
    mgr = _mgr()
    made = []

    def factory(**kw):
        made.append(scripted_shell_unopened(write_blocks_from="\x03"))
        return made[-1]

    mgr._session_factory = factory
    task = asyncio.ensure_future(_exec(mgr, cmd="c", timeout=60))
    await wait_for_async(
        lambda: bool(made) and made[-1].began.is_set(),
        10.0,
        interval=0.01,
        on_timeout="the pooled command never began",
    )
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not made[-1].alive
    assert idle_exec_sessions(mgr) == []


@pytest.mark.timeout(10)
async def test_nothing_touches_the_transport_after_the_call_returns():
    s = await scripted_shell()
    await _cancel_once_begun(s, asyncio.ensure_future(s.run_cmd(cmd="c", timeout=60)))
    s.ops.append("<returned>")
    for _ in range(10):
        await asyncio.sleep(0)
    assert s.ops[-1] == "<returned>"


@pytest.mark.timeout(10)
async def test_control_with_the_old_mark_only_branch_the_command_is_not_stopped(monkeypatch):
    monkeypatch.setattr(ShellSession, "_stop_interrupted_command", old_mark_only)
    s = await scripted_shell()
    await _cancel_once_begun(s, asyncio.ensure_future(s.run_cmd(cmd="c", timeout=60)))
    assert "write:'\\x03'" not in s.ops


@pytest.mark.timeout(10)
async def test_a_stop_that_raises_never_replaces_the_cancellation(monkeypatch):
    # The cancel path's stop runs under `compensate` holding the cancellation
    # (`_stop_under_bound(held=...)`): a stop that raises is logged, and the
    # held cancellation is what the caller sees.
    stops: list[str] = []

    async def stop_broke(self, *, restore, disposable=False):
        stops.append("stop")
        raise RuntimeError("stop broke")

    monkeypatch.setattr(ShellSession, "_stop_interrupted_command", stop_broke)
    mgr = _mgr()
    made = []

    def factory(**kw):
        made.append(scripted_shell_unopened())
        return made[-1]

    mgr._session_factory = factory
    task = asyncio.ensure_future(_exec(mgr, cmd="c", timeout=60))
    await wait_for_async(
        lambda: bool(made) and made[-1].began.is_set(),
        10.0,
        interval=0.01,
        on_timeout="the pooled command never began",
    )
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stops == ["stop"]
    assert not made[-1].alive
    assert idle_exec_sessions(mgr) == []


@pytest.mark.timeout(10)
async def test_a_stop_that_raises_never_replaces_the_error_that_unwound_the_exec():
    """A stop that fails because the transport is lost never replaces the timed-out result.

    `ShellSession._recover_session` catches the connection-lost error on its interrupt write.
    """
    made = []

    def factory(**kw):
        s = scripted_shell_unopened()
        write = s.write_transport

        async def write_or_break(data):
            if data == "\x03":
                s.ops.append("write:'\\x03'")
                raise BrokenPipeError("stop broke")
            await write(data)

        s.write_transport = write_or_break
        made.append(s)
        return s

    mgr = _mgr()
    mgr._session_factory = factory
    r = await _exec(mgr, cmd="c", timeout=0.2)
    assert r.timed_out
    assert made[-1].ops.count("write:'\\x03'") == 1  # the stop ran, and failed
    assert not made[-1].alive
    assert idle_exec_sessions(mgr) == []


async def test_a_cancellation_of_the_step_s_own_reaches_the_caller(monkeypatch):
    """Only a read that the end of the loop cancelled ends as a lost connection."""
    s = await scripted_shell()

    async def cancelled(*_args: object, **_kwargs: object) -> None:
        raise asyncio.CancelledError("a callback's own")

    monkeypatch.setattr(s, "_run_cmd_inner", cancelled)
    task = asyncio.ensure_future(s.run_cmd(cmd="c", timeout=LONG_DEADLINE))
    done, _ = await asyncio.wait({task}, timeout=10)
    task.cancel()
    assert done == {task}, "the call never ended"
    assert task.cancelled()


async def test_a_command_made_ready_while_the_loop_ends_is_not_even_begun(monkeypatch):
    """An eager task (Python 3.12) writes as it is made, so the look comes before it."""
    s = await scripted_shell()
    registry = invocation._REGISTRIES.setdefault(asyncio.get_running_loop(), invocation._Registry())
    ending = registry.ended = asyncio.Event()
    begun: list[object] = []

    async def ready() -> None:
        waits.set()

    waits = asyncio.Event()
    monkeypatch.setattr(s, "_ensure_ready", ready)
    monkeypatch.setattr(s, "_run_cmd_inner", lambda *args, **_kwargs: begun.append(args))
    task = asyncio.ensure_future(s.run_cmd(cmd="c", timeout=LONG_DEADLINE))
    try:
        await asyncio.wait_for(waits.wait(), 10)
        await s.close()  # as the end closes its host
    finally:
        registry.ended = None
        ending.set()
    result = await asyncio.wait_for(task, 10)
    assert "Session died" in result.output, "the end of a command whose connection was closed"
    assert begun == []


class _Interrupt(BaseException):
    """A KeyboardInterrupt's path through the code, without ending the test's own loop."""


@pytest.mark.parametrize("moment", ["_sweep", "_cut_short", "_abandon_outstanding"])
async def test_a_command_in_a_finally_goes_on_however_the_end_of_the_loop_is_interrupted(
    monkeypatch, moment
):
    """The one cancel of its task is used up: nothing but the end itself can let it go on.

    The runner cancels every task right after the sweep returned, or while the
    closes are cut short; or the abandonment itself is interrupted.
    """
    s = await scripted_shell()
    loop = asyncio.get_running_loop()
    boundary = invocation.acquire_boundary(loop, deadline=LONG_DEADLINE)
    registry = invocation._REGISTRIES[loop]
    begun: list[bool] = []

    async def begins(*_args: object, **_kwargs: object) -> None:
        begun.append(bool(registry.ended))

    monkeypatch.setattr(s, "_run_cmd_inner", begins)

    async def works() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await s.run_cmd(cmd="c", timeout=LONG_DEADLINE)

    worker = asyncio.ensure_future(works())
    other = invocation.command_starts(lambda: None)
    end = asyncio.ensure_future(boundary.release(label="t", loop_ends=True))

    def cancel_all() -> None:
        worker.cancel()
        end.cancel()

    original = getattr(invocation, moment)

    async def swept(*args: object, **kwargs: object) -> None:
        await original(*args, **kwargs)
        loop.call_soon(cancel_all)

    async def cut_short(*args: object, **kwargs: object) -> None:
        loop.call_soon(cancel_all)
        await original(*args, **kwargs)

    def abandoned(*_args: object, **_kwargs: object) -> None:
        raise _Interrupt

    doubles = {"_sweep": swept, "_cut_short": cut_short, "_abandon_outstanding": abandoned}
    monkeypatch.setattr(invocation, moment, doubles[moment])
    with stepped_loop_clock() as clock:
        await wait_for_async(
            lambda: bool(registry.ended), 10, interval=0.01, on_timeout="the end never began"
        )
        if moment == "_sweep":
            other.cancel()
        else:
            clock.advance()  # all of the deadline
        with pytest.raises((asyncio.CancelledError, _Interrupt)):
            await end
        if moment == "_abandon_outstanding":
            worker.cancel()  # the runner's, which comes only now
        done, _ = await asyncio.wait({worker}, timeout=5)
        worker.cancel()
        other.cancel()
    assert done == {worker}, "the command waits for a cancel that never comes"
    assert begun == [False]
