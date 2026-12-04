"""A forced run abandons its hosts once, at the moment of force, so its exit is not held (#1435).

After the second interrupt (or the teardown deadline) the lifecycle abandons
the body, and ``asyncio.run`` cancels each task once. A host close that starts
after that single cancel, such as a body's ``finally: await host.close()``,
had no bound at all: it drained every transport gracefully, and an ftp
``QUIT`` or an ssh ``wait_closed`` could park for ever.

The first two tests prove the real path in a child process, as
``tests/unit/test_lifecycle_prompt_signals.py`` does: a real ``_CommandRun``
with its real handlers, a real registered ``UnixHost``, real SIGINTs sent by
pid as the child reaches each stage, and transports that park until they are
aborted. The deadline is far above the failure-only backstop, so only the
second signal can force. The rest pin the owners in process: the connection
manager's abandonment, the boundary's force and the claim it refuses after it,
and the local host's process groups.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import warnings
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest

from otto import invocation as inv
from otto.host import HostLoopForcedError
from otto.host.connections import ConnectionManager
from otto.host.element import Element
from otto.host.local_host import LocalHost
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.lifecycle import _REFUSED_HOST_WORK_LINE
from otto.logger.mode import LogMode
from otto.utils import wait_for, wait_for_async
from scripts.process_group import proc_stat, signal_group
from tests._fixtures.clock import LONG_DEADLINE
from tests._fixtures.registry import DuckHost, registered_ids
from tests._fixtures.witness_shell import (
    NO_WITNESS,
    RUNNING,
    STOPPED,
    clean,
    observation,
    observe,
    witness_write_template,
)


@pytest.fixture(autouse=True)
def _forget_registries():
    yield
    inv.forget_closed_loops()


# ---------------------------------------------------------------------------
# The real path, in a child process
# ---------------------------------------------------------------------------

_FAKES = r"""
import asyncio, json, sys
from otto import lifecycle
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode


async def never():
    await asyncio.get_running_loop().create_future()


class ParkedSsh:
    # asyncssh's API: close() and abort() are sync, wait_closed() is awaited.
    def __init__(self):
        self._transport = None
        self.aborted = False
        self._gone = asyncio.Event()

    def close(self):
        pass  # a graceful close: the wait below is what it waits on

    def abort(self):
        self.aborted = True
        self._gone.set()

    async def wait_closed(self):
        await self._gone.wait()


class ParkedFtp:
    # aioftp's API: close() is sync, quit() is awaited; QUIT has no default timeout.
    def __init__(self):
        self.closed = False
        self._gone = asyncio.Event()

    def close(self):
        self.closed = True
        self._gone.set()

    async def quit(self):
        await self._gone.wait()


ctrl = lifecycle._CommandRun(teardown_deadline=600.0)
host = UnixHost(
    ip="10.0.0.1",
    element=Element(name="box"),
    creds=[Cred(login="user", password="pass")],
    log=LogMode.QUIET,
)
seen = {}


def finish(**fakes):
    try:
        lifecycle.run_command(body(), _controller=ctrl)
    except SystemExit as e:
        seen["code"] = e.code
    seen["forced"] = ctrl.forced
    for name, fake in fakes.items():
        seen[name] = fake.aborted if hasattr(fake, "aborted") else fake.closed
    print("RESULT " + json.dumps(seen), flush=True)
    sys.exit(seen.get("code", 0))
"""

_AFTER_FORCE_CHILD = (
    _FAKES
    + r"""
ssh, ftp = ParkedSsh(), ParkedFtp()


async def body():
    host._claim_loop()  # registers the host on the command's loop
    host._connections._ssh_conn, host._connections._ftp_conn = ssh, ftp
    try:
        print("READY", flush=True)
        await never()  # the first SIGINT cancels here
    finally:
        try:
            print("FINALIZING", flush=True)
            await never()  # the second SIGINT forces; asyncio's one cancel ends this wait
        finally:
            print("CLOSING", flush=True)
            await host.close()  # starts after the force, with no cancel pending
            print("CLOSED", flush=True)


finish(ssh_aborted=ssh, ftp_closed=ftp)
"""
)

_HOST_WORK_AFTER_FORCE_CHILD = (
    _FAKES
    + r"""
async def body():
    host._claim_loop()
    try:
        print("READY", flush=True)
        await never()  # the first SIGINT cancels here
    finally:
        try:
            print("FINALIZING", flush=True)
            await never()  # the second SIGINT forces
        finally:
            print("CLEANING", flush=True)
            await host.run("rm -rf /tmp/otto-never-ran")  # refused: the loop is forced


finish()
"""
)

_IN_FLIGHT_CHILD = (
    _FAKES
    + r"""
ssh = ParkedSsh()


class ParkedSession:
    async def close(self):
        print("IN_CLOSE_ALL", flush=True)
        await never()  # the second SIGINT forces; asyncio's one cancel ends this wait


async def body():
    host._claim_loop()
    host._connections._ssh_conn = ssh
    host._session_mgr._session = ParkedSession()
    try:
        print("READY", flush=True)
        await never()  # the first SIGINT cancels here
    finally:
        # RemoteHost._close: its finally closes the connection manager it took
        # before the force, after the cancel is spent in the session close.
        await host.close()


finish(ssh_aborted=ssh)
"""
)

_BACKSTOP = 30.0
"""Seconds before a child that has not reached its next stage, or not exited, fails the test.

Failure-only: a passing child reaches each stage and exits at once.
"""


def _interrupt_at(script: Path, log: Path, markers: "list[str]") -> int:
    """Run *script*, SIGINT it once at each of *markers* as it logs them, and return its status.

    A child that never logs a marker, or never exits, is killed and reaped,
    and the test fails with its log.
    """
    with log.open("wb") as sink:
        proc = subprocess.Popen(
            [sys.executable, str(script)],
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=sink,
        )
        try:
            for marker in markers:
                wait_for(
                    lambda marker=marker: marker in log.read_text() or proc.poll() is not None,
                    _BACKSTOP,
                    interval=0.01,
                    on_timeout=lambda marker=marker: (
                        f"child never logged {marker}:\n{log.read_text()}"
                    ),
                )
                assert marker in log.read_text(), f"the child ended early:\n{log.read_text()}"
                proc.send_signal(signal.SIGINT)
            try:
                return proc.wait(timeout=_BACKSTOP)
            except subprocess.TimeoutExpired:
                pytest.fail(f"the child did not exit once forced:\n{log.read_text()}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _result(text: str) -> "dict[str, Any]":
    found = re.search(r"^RESULT (\{.*\})$", text, re.MULTILINE)
    assert found, text
    return json.loads(found.group(1))


def test_a_close_after_the_force_returns_at_once_and_the_run_exits_130(tmp_path: Path) -> None:
    """The force abandons the host first, so the body's own later close finds nothing to drain."""
    script = tmp_path / "child.py"
    script.write_text(_AFTER_FORCE_CHILD)
    log = tmp_path / "child.log"
    returncode = _interrupt_at(script, log, ["READY", "FINALIZING"])
    text = log.read_text()
    seen = _result(text)
    assert seen == {"code": 130, "forced": True, "ssh_aborted": True, "ftp_closed": True}, text
    assert "CLOSING" in text, text
    assert "CLOSED" in text, text
    assert returncode == 130, text


def test_host_work_after_the_force_is_one_line_not_a_shutdown_traceback(tmp_path: Path) -> None:
    """A ``finally`` that runs a command after the force is refused, and says so in one line."""
    script = tmp_path / "child.py"
    script.write_text(_HOST_WORK_AFTER_FORCE_CHILD)
    log = tmp_path / "child.log"
    returncode = _interrupt_at(script, log, ["READY", "FINALIZING"])
    text = log.read_text()
    assert _result(text) == {"code": 130, "forced": True}, text
    assert "CLEANING" in text, text
    assert text.count(_REFUSED_HOST_WORK_LINE) == 1, text
    assert "Traceback" not in text, text
    assert "unhandled exception" not in text, text
    assert returncode == 130, text


def test_a_close_in_flight_at_the_force_finds_its_old_manager_empty(tmp_path: Path) -> None:
    """A close inside ``close_all()`` at the force goes on to an old manager already abandoned."""
    script = tmp_path / "child.py"
    script.write_text(_IN_FLIGHT_CHILD)
    log = tmp_path / "child.log"
    returncode = _interrupt_at(script, log, ["READY", "IN_CLOSE_ALL"])
    text = log.read_text()
    assert _result(text) == {"code": 130, "forced": True, "ssh_aborted": True}, text
    assert returncode == 130, text


# ---------------------------------------------------------------------------
# ConnectionManager.abandon: detach everything, then dispose of each, guarded
# ---------------------------------------------------------------------------


def _slots(mgr: ConnectionManager) -> tuple:
    return (
        mgr._ssh_conn,
        mgr._sftp_conn,
        mgr._ftp_conn,
        mgr._telnet_conn,
        mgr._console_conn,
        mgr._user_ssh_conns,
        mgr._user_sftp_conns,
    )


_EMPTY = (None, None, None, None, None, {}, {})


class _Ssh:
    """asyncssh's API, recording: ``close``/``abort`` are sync, ``wait_closed`` is awaited."""

    def __init__(self, name: str, seen: "list[tuple[str, bool]]", mgr: ConnectionManager) -> None:
        self._transport = None
        self.name, self.seen, self.mgr = name, seen, mgr
        self.awaited = 0
        self.reached = asyncio.Event()

    def close(self) -> None:
        pass

    def abort(self) -> None:
        self.seen.append((self.name, _slots(self.mgr) == _EMPTY))

    async def wait_closed(self) -> None:
        self.awaited += 1
        self.reached.set()
        await asyncio.get_running_loop().create_future()


class _Disposable:
    """A connection disposed of synchronously, recording what its manager's slots held then."""

    def __init__(
        self,
        name: str,
        seen: "list[tuple[str, bool]]",
        mgr: ConnectionManager,
        *,
        fails: "Callable[[], None] | None" = None,
    ) -> None:
        self.name, self.seen, self.mgr, self.fails = name, seen, mgr, fails
        self.awaited = 0

    def _dispose(self) -> None:
        self.seen.append((self.name, _slots(self.mgr) == _EMPTY))
        if self.fails is not None:
            self.fails()


class _LineClient(_Disposable):
    """A telnet or console client's API: ``abort()`` is sync, the graceful ``close()`` awaited."""

    def abort(self) -> None:
        self._dispose()

    async def close(self) -> None:
        self.awaited += 1


class _Ftp(_Disposable):
    """aioftp's API: ``close()`` is sync, the graceful ``quit()`` awaited."""

    def close(self) -> None:
        self._dispose()

    async def quit(self) -> None:
        self.awaited += 1


def _manager() -> ConnectionManager:
    return ConnectionManager(ip="10.0.0.1", creds=[], term="ssh", name="box", host_id="box")


def _fill(mgr: ConnectionManager, seen: "list[tuple[str, bool]]", **fails: Callable[[], None]):
    fakes = {
        "telnet": _LineClient("telnet", seen, mgr, fails=fails.get("telnet")),
        "console": _LineClient("console", seen, mgr, fails=fails.get("console")),
        "ssh-as-pg": _Ssh("ssh-as-pg", seen, mgr),
        "ssh": _Ssh("ssh", seen, mgr),
        "ftp": _Ftp("ftp", seen, mgr, fails=fails.get("ftp")),
    }
    mgr._telnet_conn, mgr._console_conn = fakes["telnet"], fakes["console"]
    mgr._user_ssh_conns["pg"] = fakes["ssh-as-pg"]
    mgr._ssh_conn, mgr._ftp_conn = fakes["ssh"], fakes["ftp"]
    return fakes


_ORDER = ["telnet", "console", "ssh-as-pg", "ssh", "ftp"]


@pytest.mark.asyncio
async def test_abandon_detaches_every_slot_before_disposing_of_each():
    seen: "list[tuple[str, bool]]" = []
    mgr = _manager()
    _fill(mgr, seen)
    mgr.abandon()
    assert seen == [(name, True) for name in _ORDER]  # every disposal saw every slot empty


@pytest.mark.asyncio
async def test_a_close_after_abandon_finds_nothing():
    seen: "list[tuple[str, bool]]" = []
    mgr = _manager()
    fakes = _fill(mgr, seen)
    mgr.abandon()
    seen.clear()
    await asyncio.wait_for(mgr.close(), 5)  # bounded so a defect cannot hang the suite
    assert seen == []
    assert [fake.awaited for fake in fakes.values()] == [0, 0, 0, 0, 0]


@pytest.mark.asyncio
async def test_a_disposal_that_fails_on_a_closed_loop_skips_none_and_warns_nothing(caplog):
    """Each disposal is guarded alone, at debug level: one that raises skips none of the others.

    The raise is a closed loop's own ``call_soon`` (what an aborted transport
    on a dead loop reaches), called from the doubles; no real transport runs.
    """
    dead = asyncio.new_event_loop()
    dead.close()
    seen: "list[tuple[str, bool]]" = []
    mgr = _manager()

    def reach_the_closed_loop() -> None:
        dead.call_soon(lambda: None)

    _fill(mgr, seen, telnet=reach_the_closed_loop, ftp=reach_the_closed_loop)
    with (
        warnings.catch_warnings(record=True) as caught,
        caplog.at_level(logging.DEBUG, logger="otto.host.connections"),
    ):
        warnings.simplefilter("always")
        mgr.abandon()
    assert [name for name, _ in seen] == _ORDER
    for what in ("telnet", "ftp"):
        assert (
            f"box: {what} abort failed (non-fatal): RuntimeError('Event loop is closed')"
            in caplog.text
        )
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [str(w.message) for w in caught] == []


@pytest.mark.asyncio
async def test_a_cancelled_close_aborts_the_ssh_and_closes_the_ftp_it_detached():
    """The cancellation arm leaves nothing open: ssh and ftp too, not only telnet and console."""
    seen: "list[tuple[str, bool]]" = []
    mgr = _manager()
    ssh = _Ssh("ssh", seen, mgr)
    ftp = _Ftp("ftp", seen, mgr)
    mgr._ssh_conn, mgr._ftp_conn = ssh, ftp
    task = asyncio.ensure_future(mgr.close())
    await asyncio.wait_for(ssh.reached.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [name for name, _ in seen] == ["ssh", "ftp"]
    assert ftp.awaited == 0  # never reached its graceful QUIT


# ---------------------------------------------------------------------------
# Boundary.force, and the claim it refuses
# ---------------------------------------------------------------------------

_LABEL = "the body command's loop"


def _on_a_loop(make: "Callable[[], Coroutine[Any, Any, Any]]") -> Any:
    """Run *make()* on a loop of its own: a forced loop stays forced until it closes."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(make())
    finally:
        loop.close()


def _forced_line(ids: str) -> str:
    return (
        f"otto: cleanup of {_LABEL} was abandoned; dropped the connections of {ids} "
        "without closing them"
    )


def _warnings(caplog) -> "list[str]":
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "otto.invocation" and r.levelno >= logging.WARNING
    ]


def test_force_abandons_every_owned_host_and_says_so_once(caplog):
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        boundary = inv.acquire_boundary(loop, deadline=LONG_DEADLINE)
        a, b = DuckHost("a"), DuckHost("b")
        a.claim(loop)
        b.claim(loop)
        assert boundary.force(label=_LABEL) == ["a", "b"]
        assert (a.abandoned, b.abandoned) == ([1], [1])
        assert registered_ids(loop) == []
        assert inv.is_forced(loop)
        assert boundary.force(label=_LABEL) == []  # idempotent, and silent the second time

    with caplog.at_level(logging.WARNING, logger="otto.invocation"):
        _on_a_loop(scenario)
    assert _warnings(caplog) == [_forced_line("a, b")]


def test_force_with_no_host_says_nothing(caplog):
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        boundary = inv.acquire_boundary(loop, deadline=LONG_DEADLINE)
        assert boundary.force(label=_LABEL) == []
        assert inv.is_forced(loop)

    with caplog.at_level(logging.WARNING, logger="otto.invocation"):
        _on_a_loop(scenario)
    assert _warnings(caplog) == []


def test_force_after_the_release_began_abandons_the_host_its_drain_is_closing(caplog):
    """The release's drain keeps its closes; asyncio's shutdown cancel then ends it, silently."""

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        boundary = inv.acquire_boundary(loop, deadline=LONG_DEADLINE)
        host = DuckHost("h", block=True)
        host.claim(loop)
        release = asyncio.ensure_future(boundary.release(label=_LABEL))
        await asyncio.wait_for(host.entered.wait(), 5)
        assert boundary.force(label=_LABEL) == ["h"]
        # What asyncio.run's shutdown does: cancel every task once, then wait for them.
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
        assert release.cancelled()
        assert host.abandoned == [1]  # once, by the force; the drain's own pass is stale
        assert inv.is_forced(loop)  # the release's end kept the forced registry

    with caplog.at_level(logging.WARNING, logger="otto.invocation"):
        _on_a_loop(scenario)
    assert _warnings(caplog) == [_forced_line("h")]


def _unix_host() -> UnixHost:
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="user", password="pass")],
        log=LogMode.QUIET,
    )


def test_after_a_force_no_host_claims_the_loop_but_a_fresh_loop_still_does():
    host = _unix_host()

    async def on_the_forced_loop() -> None:
        loop = asyncio.get_running_loop()
        boundary = inv.acquire_boundary(loop, deadline=LONG_DEADLINE)
        host._claim_loop()
        assert boundary.force(label=_LABEL) == ["box"]
        state = (host._owner_loop, host._served_loop, host._generation)
        with pytest.raises(HostLoopForcedError, match=r"host 'box' was used on .* forced to stop"):
            host._claim_loop()
        assert (host._owner_loop, host._served_loop, host._generation) == state  # untouched
        assert registered_ids(loop) == []
        await asyncio.wait_for(host.close(), 5)  # closing stays allowed

    async def on_a_fresh_loop() -> None:
        loop = asyncio.get_running_loop()
        host._claim_loop()
        assert host._owner_loop is loop
        assert registered_ids(loop) == ["box"]
        await asyncio.wait_for(host.close(), 5)

    _on_a_loop(on_the_forced_loop)
    _on_a_loop(on_a_fresh_loop)


# ---------------------------------------------------------------------------
# LocalHost: an abandoned shell's process group does not outlive otto
# ---------------------------------------------------------------------------

_PGRP = 2  # field of proc_stat() after the `pid (comm)` prefix


@pytest.mark.asyncio
async def test_abandoning_a_local_host_kills_its_shells_process_group(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    w = tmp_path / "w"
    host = LocalHost(log=LogMode.QUIET)
    proc = None
    try:
        await host.run(f"sh -c '{witness_write_template(str(w))}; exec sleep 300' &")
        await wait_for_async(
            lambda: observe(w) != NO_WITNESS, 5.0, interval=0.01, on_timeout=f"no witness at {w}"
        )
        sleeper = observation(w)
        assert sleeper.answer == RUNNING, sleeper
        session = host._session_mgr._session
        assert session is not None
        proc = session._process
        assert proc is not None
        fields = proc_stat(sleeper.pid)
        assert fields is not None
        assert fields[_PGRP] == str(proc.pid), "the sleeper is in the shell's group"

        assert host._abandon_registration(asyncio.get_running_loop(), host._generation)

        await wait_for_async(
            lambda: observe(w) == STOPPED, 5.0, interval=0.01, on_timeout="the sleeper survived"
        )
        # The shell is reaped on this loop, before it closes.
        await wait_for_async(
            lambda: proc.returncode is not None, 5.0, interval=0.01, on_timeout="shell unreaped"
        )
        assert proc.returncode == -signal.SIGKILL
        # Nothing else reaped the shell before asyncio's child watcher did.
        assert "Unknown child process" not in caplog.text
    finally:
        await host.close()
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(OSError):
                signal_group(proc.pid)
        clean(w)


@pytest.mark.asyncio
async def test_abandoning_a_local_host_kills_what_its_terminal_named_session_started(
    tmp_path: Path,
) -> None:
    """A terminal named session's relay is killed outright; otto sweeps the shell's session.

    The sleeper ignores the hangup and is no job of the shell's (a subshell's
    background), so only that sweep ends it.
    """
    w = tmp_path / "w"
    host = LocalHost(log=LogMode.QUIET)
    try:
        tty = await host.open_session("tty")
        await tty.run(f"(trap '' HUP; sh -c '{witness_write_template(str(w))}; exec sleep 300' &)")
        await wait_for_async(
            lambda: observe(w) != NO_WITNESS, 5.0, interval=0.01, on_timeout=f"no witness at {w}"
        )
        sleeper = observation(w)
        assert sleeper.answer == RUNNING, sleeper
        inner = tty._session
        assert inner._shell_pid is not None
        assert os.getsid(sleeper.pid) == inner._shell_pid, "the sleeper is in the shell's session"
        relay = inner._process
        assert relay is not None

        assert host._abandon_registration(asyncio.get_running_loop(), host._generation)

        await wait_for_async(
            lambda: observe(w) == STOPPED, 5.0, interval=0.01, on_timeout="the sleeper survived"
        )
        # The relay is reaped on this loop, before it closes.
        await wait_for_async(
            lambda: relay.returncode is not None, 5.0, interval=0.01, on_timeout="relay unreaped"
        )
    finally:
        await host.close()
        clean(w)
