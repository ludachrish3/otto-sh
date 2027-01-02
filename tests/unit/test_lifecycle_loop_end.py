"""What another task still runs on a host when the loop ends: stopped once, before the hosts close.

The body fails while another task runs a command. Each case gives the same
input to both ends of a loop, a command's and a pytest runner's, in a child
process: a real command, otto's own ssh session and its own stop, over the
stand-in connection of ``test_lifecycle_hang_up.py``, whose close stops
nothing. No test waits for a time: where a case is about what comes during a
stop, the stop begins once the child has seen that.
"""

import contextlib
import signal
from collections.abc import Generator
from pathlib import Path

import pytest

from tests.unit.test_lifecycle_hang_up import CHILD_PRELUDE, _Child, _child, _running

_CHILD = (
    CHILD_PRELUDE
    + r"""
from otto import invocation
from otto.host.session import SshSession
from otto.suite.loops import sweep_runner_loop
from tests._fixtures.clock import SteppedClock

case, end = mode.split("-")[:2]
tasks = []
stopping, may_stop = asyncio.Event(), asyncio.Event()
if case not in ("stopping", "starting", "overruns"):
    may_stop.set()
SshSession._marked_stop_grace = lambda self: 600.0  # no bound cuts a stop that waits
stop = _PipeConnection.run
logging.getLogger("otto.invocation").addHandler(_Log())


async def observed_stop(self, *args, **kwargs):
    # The marked stop, on a second channel of the connection.
    say("STOP")
    stopping.set()
    await may_stop.wait()
    try:
        return await stop(self, *args, **kwargs)
    finally:
        say("STOPPED")


_PipeConnection.run = observed_stop


class _GivenUp(logging.Handler):
    # The stop that outlasts the deadline goes on once the host was abandoned.
    def emit(self, record):
        if "dropped the connections of: box" in record.getMessage():
            may_stop.set()


logging.getLogger("otto.invocation").addHandler(_GivenUp())

waits = asyncio.Event()
until_loop_ended = invocation.until_loop_ended


async def observed_wait():
    if registry().ended:
        waits.set()
    return await until_loop_ended()


invocation.until_loop_ended = observed_wait

LONG = f"echo $$ > {home}/pid; exec sleep 600"


def background(coro):
    tasks.append(asyncio.ensure_future(coro))
    return tasks[-1]


def registry():
    return invocation._REGISTRIES[asyncio.get_running_loop()]


async def once(seen):
    await wait_for_async(seen, 30, interval=0.01, on_timeout="never seen")


async def ending():
    await once(lambda: registry().ended)


async def stops_once_ending():
    await ending()
    may_stop.set()


@on_a_host
async def body(host):
    def ex(line):
        return host.exec(line, terminal=False)

    async def gathers():
        while True:
            await asyncio.gather(ex(LONG), return_exceptions=True)
            say("CARRIED ON")

    async def groups():
        await asyncio.wait({background(ex(LONG))})
        say("CARRIED ON")

    async def nested():
        async def inner():
            await asyncio.gather(ex(LONG))

        try:
            await asyncio.gather(inner())
        finally:
            await ex(f"touch {home}/cleaned")

    async def shields():
        child = background(ex(LONG))
        try:
            await asyncio.shield(child)
        finally:
            try:
                await child
            finally:
                say("CHILD OVER")

    async def runs():
        await ex(LONG)

    async def lists():
        # Seen running; what follows it in the list must never run.
        line = f"sh -c 'echo $$ > {home}/pid; exec sleep 600'; : > {home}/continued"
        await (LocalHost().run(line) if "local" in mode else ex(line))

    async def cleans_up():
        try:
            await asyncio.Event().wait()
        finally:
            await ex(LONG)

    async def holds():
        # What open_context holds: the hosts stay open past the end of the body.
        own = LocalHost() if "local" in mode else host
        held = await acquire_boundary_waiting(asyncio.get_running_loop(), deadline=deadline)
        try:
            await own.exec(LONG, terminal=False)
        finally:
            await held.release(label="the task")

    async def undoes():
        await lifecycle.compensate(ex(LONG), what="the rollback")

    async def forces():
        local = LocalHost()
        await local.run("true")
        try:
            await ex(LONG)
        finally:
            for command in (ex, local.run):
                try:
                    await command("true")
                except Exception as error:
                    say(type(error).__name__)

    async def leaves():
        raise SystemExit(3) if "exit" in mode else KeyboardInterrupt

    work = {
        "gathers": gathers,
        "groups": groups,
        "nested": nested,
        "shields": shields,
        "holds": holds,
        "stopping": runs,
        "starting": runs,
        "undoes": undoes,
        "overruns": runs,
        "lists": lists,
        "leaves": cleans_up,
        "forces": forces,
    }[case]
    worker = background(work())
    if case == "leaves":
        background(leaves())
        try:
            await asyncio.Event().wait()
        finally:  # the runner has cancelled every task
            await lifecycle.compensate(started(), what="the wait")
    await started()
    if case == "stopping":
        worker.cancel()
        await stopping.wait()
        background(stops_once_ending())
    if case == "starting":

        async def starts():
            await ending()
            background(ex(f"touch {home}/typed"))
            await waits.wait()
            may_stop.set()

        background(starts())
    if case == "overruns":

        async def deadline_passes():
            loop = asyncio.get_running_loop()
            clock = SteppedClock(loop)
            loop.time = clock.time
            await stopping.wait()
            clock.advance()  # all of the deadline, with the stop under way

        background(deadline_passes())
    if case == "forces":
        # Keeps the stop going while the worker, stopped already, waits.
        over = invocation.command_starts(lambda: None)

        async def asks_twice():
            await waits.wait()
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)

        background(asks_twice())
    raise ValueError("the body failed")


if end == "command":
    lifecycle.run_command(body(), teardown_deadline=deadline)
else:
    try:
        from asyncio import Runner
    except ImportError:
        from backports.asyncio.runner import Runner  # what pytest-asyncio uses there
    with Runner() as runner:
        boundary = invocation.acquire_boundary(runner.get_loop(), deadline=deadline)
        try:
            runner.run(body())
        finally:
            sweep_runner_loop(runner, "the test's loop", boundary)
"""
)


def _assert_stopped_before_the_close(child: _Child) -> None:
    assert not _running(child.command()), "the command on the host was left running"
    lines = child.lines()
    assert lines.count("STOP") == lines.count("STOPPED") == 1, lines
    assert lines.index("STOPPED") < lines.index("CLOSING")


@contextlib.contextmanager
def _ended(tmp_path: Path, mode: str) -> Generator[_Child]:
    """Run the child in *mode* to its end, which is the error of its body."""
    with _child(tmp_path, mode, source=_CHILD) as child:
        assert child.exit_status() == 1
        assert "ValueError: the body failed" in child.output()
        yield child


both_ends = pytest.mark.parametrize("end", ["command", "runner"])


@both_ends
@pytest.mark.parametrize("parent", ["gathers", "groups"])
def test_a_command_is_stopped_and_its_parent_goes_on_only_after_the_closes(tmp_path, parent, end):
    with _ended(tmp_path, f"{parent}-{end}") as child:
        _assert_stopped_before_the_close(child)
        lines = child.lines()
        assert "CARRIED ON" not in lines[: lines.index("CLOSED")]


@both_ends
def test_the_cleanup_of_a_parent_two_levels_up_still_reaches_the_host(tmp_path, end):
    with _ended(tmp_path, f"nested-{end}") as child:
        assert not _running(child.command()), "the command on the host was left running"
        assert (tmp_path / "cleaned").exists()


@both_ends
def test_a_parent_that_waits_for_its_child_again_does_not_hold_the_end(tmp_path, end):
    with _ended(tmp_path, f"shields-{end}") as child:
        assert not _running(child.command()), "the command on the host was left running"
        assert child.lines().index("CLOSED") < child.lines().index("CHILD OVER")


@both_ends
@pytest.mark.parametrize("host", ["ssh", "local"])
def test_the_rest_of_a_stopped_line_never_runs(tmp_path, host, end):
    with _ended(tmp_path, f"lists-{end}-{host}") as child:
        assert not _running(child.command()), "the command was left running"
        assert not (tmp_path / "continued").exists()


@both_ends
def test_a_stop_under_way_is_waited_for_and_not_repeated(tmp_path, end):
    with _ended(tmp_path, f"stopping-{end}") as child:
        _assert_stopped_before_the_close(child)


@both_ends
def test_a_command_about_to_start_is_never_typed(tmp_path, end):
    with _ended(tmp_path, f"starting-{end}") as child:
        assert not _running(child.command()), "the command on the host was left running"
        assert not (tmp_path / "typed").exists()


@pytest.mark.parametrize(("how", "status"), [("exit", 3), ("interrupt", -signal.SIGINT)])
def test_a_command_whose_task_was_cancelled_before_the_end_does_not_hold_it(tmp_path, how, status):
    """An exit raised in the loop makes the runner cancel every task first, and only once."""
    with _child(tmp_path, f"leaves-command-{how}", source=_CHILD) as child:
        assert child.exit_status() == status
        _assert_stopped_before_the_close(child)


@both_ends
@pytest.mark.parametrize("host", ["ssh", "local"])
def test_a_command_of_a_task_with_its_own_open_context_is_stopped_first_too(tmp_path, host, end):
    """A command's loop closes nothing then: the runner's cancel finds the host still open."""
    with _ended(tmp_path, f"holds-{end}-{host}") as child:
        if host == "ssh":
            _assert_stopped_before_the_close(child)
        assert not _running(child.command()), "the command was left running"
        assert child.lines().count("CLOSED") == 1


@both_ends
def test_a_rollback_in_another_task_is_not_stopped(tmp_path, end):
    with _ended(tmp_path, f"undoes-{end}") as child:
        lines = child.lines()
        assert "STOP" not in lines[: lines.index("CLOSED")]


@both_ends
def test_a_stop_that_does_not_end_gives_way_to_the_deadline(tmp_path, end):
    with _ended(tmp_path, f"overruns-{end}") as child:
        lines = child.lines()
        [given_up] = [x for x in lines if "deadline" in x and x.endswith("connections of: box")]
        assert lines.index("STOP") < lines.index(given_up) < lines.index("STOPPED"), lines
        assert "CLOSING" not in lines


def test_after_a_forced_end_a_command_in_a_finally_is_refused_and_never_waits(tmp_path):
    with _ended(tmp_path, "forces-command") as child:
        assert child.lines().count("HostLoopForcedError") == 2, child.lines()
        assert "FORCED" in child.lines()
