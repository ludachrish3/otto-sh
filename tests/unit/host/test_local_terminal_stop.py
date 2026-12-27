"""Closing a local terminal session lets the shell's ``EXIT`` handler run to its end.

The relay asks the shell to exit while its terminal is still open, and hangs
the terminal up only once the shell has gone or the grace is over. These drive
real ``bash`` shells on this machine, whatever the shell does with ``HUP``,
and the relay's stop alone for the order of its steps, with the clock and the
process calls replaced.
"""

import os
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from otto.host import _pty_relay, process_stop
from otto.host.local_host import LocalHost
from otto.host.session import LocalSession
from otto.utils import wait_for_async
from scripts.process_group import process_state

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no pseudo-terminals on Windows")


@pytest_asyncio.fixture
async def host() -> AsyncIterator[LocalHost]:
    h = LocalHost()
    try:
        yield h
    finally:
        await h.close()


def _shell_pid(tty: Any) -> int:
    inner = tty._session
    assert isinstance(inner, LocalSession)
    assert inner._shell_pid is not None
    return inner._shell_pid


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "before",
    [
        pytest.param("", id="hup-ends-the-shell"),
        pytest.param("trap '' HUP; ", id="hup-ignored"),
        pytest.param("trap 'true' HUP; ", id="hup-handled"),
    ],
)
async def test_the_exit_handler_finishes_whatever_the_shell_does_with_hup(
    host: LocalHost, tmp_path: Path, before: str
) -> None:
    """A handler that waits on a child ends on its own, not on the close's hangup."""
    marker = tmp_path / "exited"
    tty = await host.open_session("tty")
    await tty.run(f"{before}trap 'sleep 0.3; echo ran > {marker}' EXIT")
    await tty.close()
    assert marker.read_text().strip() == "ran"


@pytest.mark.asyncio
async def test_a_shell_that_ignores_hup_exits_though_a_line_was_typed_and_not_entered(
    host: LocalHost, tmp_path: Path
) -> None:
    """End-of-file ends a shell only on an empty line: the typed line is dropped, never run."""
    marker, ran = tmp_path / "exited", tmp_path / "ran"
    tty = await host.open_session("tty")
    await tty.run(f"trap '' HUP; trap 'echo ran > {marker}' EXIT")
    await tty.send(f"touch {ran}")  # typed, with no newline
    await tty.close()
    assert marker.read_text().strip() == "ran"
    assert not ran.exists()


@pytest.mark.asyncio
async def test_an_exit_handler_that_prints_more_than_the_terminal_holds_finishes(
    host: LocalHost, tmp_path: Path
) -> None:
    """What the handler prints is dropped as it comes: every write of it succeeds."""
    marker = tmp_path / "exited"
    tty = await host.open_session("tty")
    await tty.run(f"trap 'seq 1 200000 && echo ran > {marker}' EXIT")
    await tty.close()
    assert marker.read_text().strip() == "ran"


@pytest.mark.asyncio
async def test_a_stopped_shell_is_continued_and_runs_its_exit_handler(
    host: LocalHost, tmp_path: Path
) -> None:
    marker = tmp_path / "exited"
    tty = await host.open_session("tty")
    await tty.run(f"trap 'echo ran > {marker}' EXIT")
    pid = _shell_pid(tty)
    os.kill(pid, signal.SIGSTOP)
    await wait_for_async(
        lambda: process_state(pid) == "T",
        10.0,
        interval=0.01,
        on_timeout=f"the shell ({pid}) did not stop",
    )
    await tty.close()
    assert marker.read_text().strip() == "ran"


@pytest.mark.asyncio
async def test_an_exit_handler_that_never_stops_printing_does_not_outlive_the_close(
    host: LocalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process_stop, "_EXEC_REAP_TIMEOUT", 0.5)
    tty = await host.open_session("tty")
    await tty.run("trap 'yes' EXIT")
    pid = _shell_pid(tty)
    await tty.close()
    assert process_state(pid) in (None, "Z")


def test_one_discard_reads_a_bounded_amount(monkeypatch: pytest.MonkeyPatch) -> None:
    """Output that never stops cannot keep a caller from its deadline: the rest waits a poll."""
    monkeypatch.setattr(_pty_relay, "_READ_SIZE", 1)
    reader, writer = os.pipe()
    try:
        os.write(writer, b"x" * 100)
        _pty_relay._discard(reader)
        assert len(os.read(reader, 1000)) == 100 - _pty_relay._DISCARD_READS
    finally:
        os.close(reader)
        os.close(writer)


def test_a_reap_runs_its_poll_step_before_every_look_the_first_included() -> None:
    polls: list[None] = []
    child = subprocess.Popen(["sleep", "0.2"])
    try:
        # No time at all: one poll step, one look, and the child still runs.
        assert _pty_relay._reap(child.pid, 0.0, each_poll=lambda: polls.append(None)) is None
        assert len(polls) == 1
        status = _pty_relay._reap(child.pid, 10.0, each_poll=lambda: polls.append(None))
        assert status == 0
        assert len(polls) > 2
    finally:
        child.kill()  # a no-op once the relay's own wait has reaped it
        child.wait()


def test_a_reap_looks_again_soon_after_its_first_miss_then_backs_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shell asked to exit is gone within a few ms: the reap's first sleeps are short.

    Each sleep before the next look is at most ``_POLL``, the first ones
    much shorter, so a shell that ends moments after the ask is reaped then
    and not a whole ``_POLL`` later (every local terminal close paid it).
    """
    clock = [0.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        clock[0] += seconds
        sleeps.append(seconds)

    looks = [0]

    def waitpid(pid: int, _options: int) -> tuple[int, int]:
        looks[0] += 1
        return (pid, 0) if looks[0] > 8 else (0, 0)

    monkeypatch.setattr(
        _pty_relay, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)
    )
    monkeypatch.setattr(_pty_relay, "os", SimpleNamespace(waitpid=waitpid, WNOHANG=os.WNOHANG))

    assert _pty_relay._reap(1234, 5.0) == 0
    assert len(sleeps) == 8
    assert sleeps[0] <= _pty_relay._POLL / 10
    assert sleeps == sorted(sleeps)
    assert max(sleeps) == _pty_relay._POLL


def _record_the_stop(monkeypatch: pytest.MonkeyPatch, *, others: bool) -> list[str]:
    """Replace every effect of ``_stop``, the clock included, with a line in the returned list.

    The relay module's own ``os`` and ``time`` names are replaced, never the
    modules' functions, so nothing else in this process sees the fakes.
    """
    steps: list[str] = []
    clock = [0.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds
        steps.append("sleep")

    monkeypatch.setattr(
        _pty_relay, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)
    )
    monkeypatch.setattr(
        _pty_relay,
        "os",
        SimpleNamespace(
            kill=lambda _pid, sig: steps.append(f"shell {sig.name}"),
            write=lambda _fd, data: steps.append(f"type {data!r}"),
            close=lambda _fd: steps.append("hang up"),
            # Reading a wait status has no effect to record.
            WIFSIGNALED=os.WIFSIGNALED,
            WEXITSTATUS=os.WEXITSTATUS,
        ),
    )
    monkeypatch.setattr(_pty_relay, "_ignore_stops", lambda: None)
    monkeypatch.setattr(
        _pty_relay, "_signal_session", lambda _sid, sig: steps.append(f"session {sig.name}")
    )
    # Another process of the session that never goes, or none at all.
    monkeypatch.setattr(_pty_relay, "_members", lambda _sid: [(99, False)] if others else [])
    monkeypatch.setattr(_pty_relay, "_discard", lambda _master: None)
    monkeypatch.setattr(_pty_relay, "kill_session", lambda _sid: steps.append("kill session"))

    def reap(_pid: int, within: float, *, each_poll: Callable[[], None] | None = None) -> int:
        if each_poll is not None:
            each_poll()
        steps.append(f"reap within {within:g}")
        return 0

    monkeypatch.setattr(_pty_relay, "_reap", reap)
    return steps


_THE_ASK = ["shell SIGHUP", "shell SIGCONT", "type b'\\x15\\x04'"]


def test_an_idle_shell_is_asked_to_exit_at_once_and_hung_up_only_when_it_has_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One ``HUP`` with the terminal open; the hangup follows the reap, and nothing waits before."""
    steps = _record_the_stop(monkeypatch, others=False)
    assert _pty_relay._stop(1234, 7, 5.0) == 0
    assert steps == ["session SIGTERM", *_THE_ASK, "reap within 5", "hang up", "kill session"]


def test_a_grace_used_up_by_the_session_leaves_the_shell_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The grace is one budget: the ask is made, then the hangup and ``KILL`` follow at once."""
    steps = _record_the_stop(monkeypatch, others=True)
    assert _pty_relay._stop(1234, 7, 5.0) == 0
    waits = steps.count("sleep")
    assert waits * _pty_relay._POLL >= 5.0
    assert [step for step in steps if step != "sleep"] == [
        "session SIGTERM",
        *_THE_ASK,
        "reap within 0",
        "hang up",
        "kill session",
    ]
