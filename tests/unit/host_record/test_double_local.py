"""The local host's double: no process is started, no signal reaches a real group."""

import asyncio
import contextlib
import json
import os
import pwd
import re

import pytest

from ._generate import run_call
from ._install import installed
from ._ledger import HarnessFault, Ledger
from ._record import Recorder
from .calls import Call, reached
from .double_local import PID_FLOOR, local_dir
from .scenarios_local import INVOKING, build_world, scenario


def _command(verb: str, user: str | None = None):
    async def recipe(host, scenario_, kind):
        if user is None:
            return await getattr(host, verb)("id -un")
        return await getattr(host, verb)("id -un", user=user)

    return recipe


def _call(verb: str, user: str | None = None) -> Call:
    """A command call of this file's own, apart from the shared recipes."""
    return Call(verb, verb, None, "baseline", "", _command(verb, user))


def _session_call(recipe) -> Call:
    return Call("session", "open_session", None, "baseline", "", recipe, setup=True)


async def _run_in_session(host, scenario_, kind):
    async with host.open_session("aux") as session:
        with reached():
            return await session.run("id -un")


async def _abandon_session(host, scenario_, kind):
    session = await host.open_session("aux")
    with reached():
        result = await session.run("id -un")
    host._rebuild_connections()  # drops the manager unclosed: the synchronous KILL path
    return result


def _signals(steps):
    return [
        (s["channel"], s["call"], s["target"], s["signal"])
        for s in steps
        if s["step"] == "process-signal"
    ]


def _group(part):
    return next(s for s in part["outside"] if s["step"] == "process-start")["channel"]


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["run", "exec"])
async def test_run_and_exec_as_the_invoking_user_complete_with_no_process_started(verb):
    part, _clock = await run_call(scenario(), _call(verb), dry_run=False)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    starts = [step for step in part["outside"] if step["step"] == "process-start"]
    assert starts, part["outside"]
    assert all(step["as"] == INVOKING for step in starts)
    assert all(step["argv"] == ["bash", "--norc", "--noprofile"] for step in starts)
    assert all(step["terminal"] is False for step in starts)


@pytest.mark.asyncio
async def test_a_stop_signals_the_doubles_own_group_and_reaches_no_real_one():
    part, _clock = await run_call(scenario(), _call("run"), dry_run=False)
    group = _group(part)
    assert _signals(part["outside"]) == []
    assert _signals(part["cleanup"]) == [
        (group, "killpg", "group", "SIGTERM"),
        (group, "killpg", "group", "0"),
    ]


@pytest.mark.asyncio
async def test_a_terminal_session_runs_under_the_stood_in_relay_and_is_stopped_by_the_double():
    part, _clock = await run_call(scenario(), _session_call(_run_in_session), dry_run=False)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    start = next(s for s in part["outside"] if s["step"] == "process-start")
    assert start["terminal"] is True
    assert start["argv"] == ["bash", "--norc", "--noprofile"]
    notes = [n for n in part["internal"] if n.get("note") == "relay-stood-in"]
    assert notes == [
        {
            "note": "relay-stood-in",
            "group": start["channel"],
            "why": "the terminal relay does not run",
        }
    ]
    assert _signals(part["outside"]) + _signals(part["cleanup"]) == [
        (start["channel"], "killpg", "group", "SIGTERM"),
        (start["channel"], "killpg", "group", "0"),
    ]


@pytest.mark.asyncio
async def test_an_abandoned_terminal_session_is_killed_through_the_double_alone():
    part, _clock = await run_call(scenario(), _session_call(_abandon_session), dry_run=False)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    group = _group(part)
    assert [s["step"] for s in part["outside"]].count("process-parent") == 1
    # The transport's close kills the relay (so no group signal is left to send),
    # then the relayed shell's session is swept from the id the relay printed.
    stops = [s for s in part["outside"] if s["step"] in ("process-close", "process-signal")]
    assert [(s["step"], s["channel"], s.get("call")) for s in stops] == [
        ("process-close", group, None),
        ("process-signal", group, "kill_session"),
    ]


@pytest.mark.asyncio
async def test_a_signal_to_any_other_process_is_refused():
    ledger = Ledger()
    with installed(build_world("base"), Recorder(ledger), ledger):
        with pytest.raises(HarnessFault):
            os.killpg(PID_FLOOR + 7, 0)
        with pytest.raises(HarnessFault):
            os.kill(os.getpid(), 0)
    assert len(ledger.faults) == 2


@pytest.mark.asyncio
async def test_the_local_filesystem_is_a_directory_new_for_each_call():
    seen = []
    for _ in range(2):
        ledger = Ledger()
        with installed(build_world("base"), Recorder(ledger), ledger):
            here = local_dir()
            assert here.is_dir()
            (here / "f").write_text("x")
            seen.append(here)
        assert not here.exists()
    assert seen[0] != seen[1]
    with pytest.raises(HarnessFault):
        local_dir()


@pytest.mark.asyncio
async def test_a_nested_call_faults_and_leaves_no_directory():
    ledger = Ledger()
    with installed(build_world("base"), Recorder(ledger), ledger):
        first = local_dir()
        inner = Ledger()
        with (
            pytest.raises(HarnessFault, match="nest"),
            installed(build_world("base"), Recorder(inner), inner),
        ):
            pass
        assert local_dir() == first
    assert not first.exists()


@pytest.mark.asyncio
async def test_the_invoking_user_comes_from_the_world():
    from otto.host.local_host import LocalHost

    ledger = Ledger()
    with installed(build_world("base"), Recorder(ledger), ledger):
        host = LocalHost()
        assert host.configured_login_user() == INVOKING
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_the_machines_own_user_is_never_asked_for_nor_written(monkeypatch):
    import otto.utils

    asked = []

    def spy(name):
        def refuse(*args):
            asked.append(name)
            raise AssertionError(f"the real {name} was asked")

        return refuse

    # The real resolver of who otto runs as, and the passwd lookup beneath it.
    monkeypatch.setattr(otto.utils, "process_user", spy("process_user"))
    monkeypatch.setattr(otto.utils, "passwd_name", spy("passwd_name"))
    calls = [
        _call("run"),
        _call("exec"),
        _call("run", "bob"),
        _call("exec", "bob"),
        _session_call(_run_in_session),
    ]
    texts = []
    for call in calls:
        for dry_run in (False, True):
            part, _clock = await run_call(scenario(), call, dry_run=dry_run)
            assert part["outcome"]["outcome"] != "harness-fault", part["outcome"]
            texts.append(json.dumps(part))
    assert asked == []
    record = "\n".join(texts)
    assert INVOKING in record
    real = pwd.getpwuid(os.geteuid()).pw_name
    world_names = build_world("base").accounts
    if all(real not in name and name not in real for name in world_names):
        assert re.search(rf"(?<![\w-]){re.escape(real)}(?![\w-])", record) is None, record


async def _recover_a_pipe_session(host, scenario_, kind):
    async with host.open_session("aux", terminal=False) as session:
        waiting = asyncio.ensure_future(session.expect("never printed", timeout=30))
        await asyncio.sleep(0)
        waiting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiting
        with reached():
            return await session.run("id -un")


@pytest.mark.asyncio
async def test_a_pipe_session_recovered_after_a_cancel_signals_its_children_through_the_double():
    part, _clock = await run_call(scenario(), _session_call(_recover_a_pipe_session), dry_run=False)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    group = _group(part)
    assert ("process-signal", group, "children", "SIGINT") in [
        (s["step"], s["channel"], s.get("call"), s.get("signal")) for s in part["outside"]
    ]


def test_the_patches_need_a_running_loop():
    from .double_local import patches

    ledger = Ledger()
    with pytest.raises(HarnessFault, match="running event loop"):
        patches(build_world("base"), Recorder(ledger), ledger)


def _argv(terminal: bool) -> tuple[str, ...]:
    import sys
    from pathlib import Path

    import otto.host.session as session_module

    shell = ("bash", "--norc", "--noprofile")
    if not terminal:
        return shell
    relay = Path(session_module.__file__).with_name("_pty_relay.py")
    return (sys.executable, "-I", str(relay), "1.0", "dumb", *shell)


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
async def test_a_write_after_the_process_ended_is_dropped_and_drain_raises_as_asyncio_does(
    terminal,
):
    from otto.host.process_stop import spawn_local_group

    ledger = Ledger()
    recorder = Recorder(ledger)
    with installed(build_world("base"), recorder, ledger):
        group = await spawn_local_group(
            _argv(terminal),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        proc = group.process
        if terminal:
            assert (await proc.stdout.readline()).startswith(b"__OTTO_PTY_RELAY_PID__ ")
        proc.stdin.write(b"exit\n")
        await proc.stdin.drain()
        await group.leader_exited.wait()
        proc.stdin.write(b"id -un\n")  # dropped, as a closed pipe transport drops it
        with pytest.raises(ConnectionResetError, match="Connection lost"):
            await proc.stdin.drain()
        assert await proc.stdout.read() == b""
        group.transport.close()
    assert ledger.faults == []
    assert [s["step"] for s in recorder.outside][-1] == "process-write-refused"
