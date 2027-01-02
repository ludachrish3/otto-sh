"""scripts/process_group.py: what a child's process group holds, and whether it is gone."""

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from otto.utils import wait_for
from scripts import process_group
from scripts.process_group import group_alive, group_members, process_state, signal_group


def test_group_members_reads_the_proc_field() -> None:
    """The /proc field arithmetic finds this very process in its own group."""
    assert os.getpid() in group_members(os.getpgid(0))


def test_a_comm_with_parens_and_spaces_still_parses(tmp_path: Path) -> None:
    """comm is cut at the LAST ')', so one holding ') ' does not shift the fields."""
    # This interpreter under the name, not `sleep`: a multi-call coreutils (uutils
    # on Ubuntu 26.04) dispatches on argv[0] and refuses a name it does not know.
    sleeper = tmp_path / "a) b"
    sleeper.symlink_to(sys.executable)
    proc = subprocess.Popen(
        [str(sleeper), "-c", "import time; time.sleep(30)"], start_new_session=True
    )
    try:
        wait_for(lambda: process_state(proc.pid) == "S", 10, on_timeout="it never slept")
        assert Path(f"/proc/{proc.pid}/comm").read_text() == "a) b\n"
        assert proc.pid in group_members(proc.pid)
    finally:
        signal_group(proc.pid)
        proc.wait()


def test_a_process_reaped_mid_read_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """ESRCH from reading a reaped pid's stat is 'gone', not an error."""

    def reaped(self: Path) -> str:
        raise ProcessLookupError

    monkeypatch.setattr(process_group.Path, "read_text", reaped)
    assert process_state(os.getpid()) is None


def test_a_group_is_alive_until_its_last_member_is_reaped() -> None:
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    assert group_alive(proc.pid)
    signal_group(proc.pid, signal.SIGTERM)
    wait_for(lambda: process_state(proc.pid) == "Z", 10, on_timeout="sleep never died")
    assert group_alive(proc.pid)  # a zombie not yet reaped is still a member
    proc.wait()
    assert not group_alive(proc.pid)
    signal_group(proc.pid)  # a group already gone is no error


def test_a_member_not_ours_to_signal_is_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    """A lane that escalated through sudo leaves a member we may not signal: alive, not gone."""

    def denied(pgid: int, sig: int) -> None:
        raise PermissionError

    monkeypatch.setattr(process_group.os, "killpg", denied)
    assert group_alive(12345)


def test_an_entry_proc_will_not_show_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """A /proc entry that refuses the read (hidepid, say) is not a member, and no error."""

    def refused(pid: int) -> list[str] | None:
        raise PermissionError

    monkeypatch.setattr(process_group, "proc_stat", refused)
    assert group_members(os.getpgid(0)) == []


def test_a_stat_line_cut_short_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process_group.Path, "read_text", lambda self: "1 (x) S")
    assert process_state(os.getpid()) is None


def test_process_start_is_the_kernel_stamp_and_none_once_gone() -> None:
    """The start time is the 22nd stat field; a pid that is gone has none."""
    stat = Path(f"/proc/{os.getpid()}/stat").read_text()
    fields = stat[stat.rfind(")") + 2 :].split()
    assert process_group.process_start(os.getpid()) == int(fields[19])
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert process_group.process_start(proc.pid) is None


def test_ancestors_walks_the_ppid_chain_without_self() -> None:
    chain = process_group.ancestors(os.getpid())
    assert chain[0] == os.getppid()
    assert os.getpid() not in chain
    assert chain == list(dict.fromkeys(chain)), "no cycle, no repeat"
    assert 1 in chain or chain[-1] > 1, chain


def test_ancestors_of_a_gone_pid_is_empty() -> None:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert process_group.ancestors(proc.pid) == []


# ---------------------------------------------------------------------------
# run_awaiting_descendants: the lane runner both gates share
# ---------------------------------------------------------------------------
#
# A Python spawner, not ``sh -c "sleep & wait"``: a non-interactive shell starts
# ``&`` jobs with SIGINT ignored (POSIX async-list rule), so such a grandchild
# could never be interrupted. Real lane descendants are spawned the Python way.

#
# The pid file is the spawner's "ready" signal, and the tests interrupt the group the
# moment it exists. So it appears whole (written aside, then renamed: never an empty
# file), and only after everything the test depends on is in place.
_RECORD_PID = (
    "aside = pathlib.Path(sys.argv[1] + '.tmp'); aside.write_text(str(p.pid)); "
    "os.replace(aside, sys.argv[1]); "
)
_SPAWNER = (
    "import subprocess, pathlib, sys, os; p = subprocess.Popen(['sleep', '30']); "
    + _RECORD_PID
    + "p.wait()"
)
# SIGINT is ignored before the grandchild starts, so both ignore it from their first
# instruction (an ignored signal stays ignored across exec) and before the pid file says so.
_SPAWNER_IGNORING_SIGINT = (
    "import subprocess, pathlib, sys, os, signal; "
    "signal.signal(signal.SIGINT, signal.SIG_IGN); "
    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
    + _RECORD_PID
    + "p.wait()"
)


def _signal_this_thread(signum: int) -> None:
    """Signal the runner's thread, the one that blocks the signal.

    Not ``os.kill``: under xdist the worker has other threads (execnet's), and a
    process-wide signal goes to a thread that does not block it, where SIGTERM's
    default kills the worker. The gates run single-threaded, so there a ``labq
    cancel``'s ``killpg`` stays pending for the one thread that blocks it, as here.
    """
    signal.pthread_kill(threading.get_ident(), signum)


def interrupt_polls(monkeypatch, pid_file: Path, *bursts: "tuple[int, ...]") -> list:
    """Send each burst of real signals to this process at the start of one runner poll.

    A poll starts where the runner looks for pending interrupts, so the signals land
    while the runner has them blocked: exactly where a Ctrl-C or a ``labq cancel``
    lands. Nothing is sent before the lane's pid file says its grandchild is up, and
    one burst per poll, so two bursts are two interrupts and one burst's copies of a
    signal are one. Returns the bursts sent.
    """
    real = signal.sigtimedwait
    sent: list[tuple[int, ...]] = []
    poll_starts = [True]

    def sigtimedwait(sigset, timeout):
        if poll_starts[0] and len(sent) < len(bursts) and pid_file.exists():
            burst = bursts[len(sent)]
            sent.append(burst)
            for signum in burst:
                _signal_this_thread(signum)
        taken = real(sigset, timeout)
        poll_starts[0] = taken is None  # the runner takes them all, then the poll goes on
        return taken

    monkeypatch.setattr(process_group.signal, "sigtimedwait", sigtimedwait)
    return sent


_CTRL_C = (signal.SIGINT,)


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return process_group.process_state(pid) == "Z"


def test_run_awaiting_descendants_waits_for_a_backgrounded_grandchild(tmp_path: Path):
    pid_file = tmp_path / "grandchild.pid"
    result = process_group.run_awaiting_descendants(
        ["sh", "-c", f"sleep 1 & echo $! > {pid_file}; exit 0"], cwd=tmp_path
    )
    assert result == process_group.RunResult(0, "")
    assert _gone(int(pid_file.read_text()))


def test_run_awaiting_descendants_captures_both_streams_and_the_status(tmp_path: Path):
    result = process_group.run_awaiting_descendants(  # noqa: S604 -- the gates' own lines
        "echo out; echo err >&2; exit 3",
        cwd=tmp_path,
        shell=True,
        capture=True,
    )
    assert result.status == 3
    assert sorted(result.output.splitlines()) == ["err", "out"]


def test_run_awaiting_descendants_passes_the_environment(tmp_path: Path):
    env = {"LANE_MARK": "x1", "PATH": os.environ["PATH"]}
    result = process_group.run_awaiting_descendants(
        ["sh", "-c", "echo $LANE_MARK"], cwd=tmp_path, env=env, capture=True
    )
    assert result.output == "x1\n"


@pytest.mark.timeout(30)
def test_the_first_interrupt_reaches_the_group_and_is_waited_out(tmp_path: Path, monkeypatch):
    pid_file = tmp_path / "grandchild.pid"
    raised = interrupt_polls(monkeypatch, pid_file, _CTRL_C)
    with pytest.raises(KeyboardInterrupt):
        process_group.run_awaiting_descendants(
            [sys.executable, "-c", _SPAWNER, str(pid_file)], cwd=tmp_path
        )
    assert raised
    assert _gone(int(pid_file.read_text()))


@pytest.mark.timeout(60)
def test_a_second_interrupt_kills_a_group_that_ignores_the_first(tmp_path: Path, monkeypatch):
    pid_file = tmp_path / "grandchild.pid"
    raised = interrupt_polls(monkeypatch, pid_file, _CTRL_C, _CTRL_C)
    with pytest.raises(KeyboardInterrupt):
        process_group.run_awaiting_descendants(
            [sys.executable, "-c", _SPAWNER_IGNORING_SIGINT, str(pid_file)], cwd=tmp_path
        )
    assert len(raised) == 2
    assert _gone(int(pid_file.read_text()))


@pytest.mark.timeout(60)
def test_a_group_that_outlives_the_kill_budget_is_undrained(tmp_path: Path, monkeypatch):
    pid_file = tmp_path / "grandchild.pid"
    interrupt_polls(monkeypatch, pid_file, _CTRL_C, _CTRL_C)
    monkeypatch.setattr(process_group, "POST_KILL_DRAIN_S", 0.3)
    monkeypatch.setattr(process_group, "group_alive", lambda pgid: True)  # it never empties
    monkeypatch.setattr(process_group, "group_members", lambda pgid: [4242])
    with pytest.raises(process_group.UndrainedError, match="pids 4242") as caught:
        process_group.run_awaiting_descendants(
            [sys.executable, "-c", _SPAWNER_IGNORING_SIGINT, str(pid_file)], cwd=tmp_path
        )
    assert caught.value.pids == [4242]
    # the kill itself happened: the real grandchild is gone
    assert _gone(int(pid_file.read_text()))


@pytest.mark.timeout(60)
@pytest.mark.filterwarnings(
    "ignore::ResourceWarning", "ignore::pytest.PytestUnraisableExceptionWarning"
)
def test_a_member_we_may_not_signal_is_the_undrained_verdict(tmp_path: Path, monkeypatch):
    """A lane that escalated through sudo: the kill is refused, and that is undrained, not EPERM.

    The direct child is still running at the verdict (nothing could kill it), so the
    runner's Popen is dropped unreaped: the ResourceWarning that follows is the point.
    """
    pid_file = tmp_path / "grandchild.pid"
    interrupt_polls(monkeypatch, pid_file, _CTRL_C, _CTRL_C)
    real_killpg = os.killpg

    def killpg(pgid: int, sig: int) -> None:
        if sig == signal.SIGKILL:
            raise PermissionError
        real_killpg(pgid, sig)

    monkeypatch.setattr(process_group.os, "killpg", killpg)
    with pytest.raises(process_group.UndrainedError):
        process_group.run_awaiting_descendants(
            [sys.executable, "-c", _SPAWNER_IGNORING_SIGINT, str(pid_file)], cwd=tmp_path
        )
    monkeypatch.undo()
    grandchild = int(pid_file.read_text())
    with contextlib.suppress(ProcessLookupError):  # the real kill, now that nothing refuses it
        signal_group(os.getpgid(grandchild))
    wait_for(lambda: _gone(grandchild), 10, on_timeout="the lane outlived the test")


@pytest.mark.timeout(60)
def test_more_interrupts_during_the_kill_drain_are_waited_out(tmp_path: Path, monkeypatch):
    """A third Ctrl-C does not escape as KeyboardInterrupt: the drain holds to its deadline."""
    pid_file = tmp_path / "grandchild.pid"
    sent = interrupt_polls(monkeypatch, pid_file, _CTRL_C, _CTRL_C, _CTRL_C)
    monkeypatch.setattr(process_group, "POST_KILL_DRAIN_S", 0.5)
    monkeypatch.setattr(process_group, "group_alive", lambda pgid: True)  # it never empties
    monkeypatch.setattr(process_group, "group_members", lambda pgid: [4242])
    with pytest.raises(process_group.UndrainedError, match="pids 4242"):
        process_group.run_awaiting_descendants(
            [sys.executable, "-c", _SPAWNER_IGNORING_SIGINT, str(pid_file)], cwd=tmp_path
        )
    assert len(sent) == 3, "the third interrupt came during the drain"
    assert _gone(int(pid_file.read_text()))


@pytest.mark.timeout(30)
def test_the_two_sigterms_of_one_cancel_are_one_interrupt(tmp_path: Path, monkeypatch):
    """``labq cancel`` signals the gate twice in a row (its killpg, and ``uv run``'s forward).

    One cancel is one interrupt: the lanes get SIGINT and their teardown, never the kill
    a second interrupt means. Before #1955 the second copy landed inside the relay of the
    first and left the lane running, or inside ``Popen.wait`` and hung the gate for good.
    """
    pid_file = tmp_path / "grandchild.pid"
    interrupt_polls(monkeypatch, pid_file, (signal.SIGTERM, signal.SIGTERM))
    sent_to_group: list[int] = []
    real_killpg = os.killpg

    def killpg(pgid: int, sig: int) -> None:
        if sig:  # 0 is the liveness probe, not a signal
            sent_to_group.append(sig)
        real_killpg(pgid, sig)

    monkeypatch.setattr(process_group.os, "killpg", killpg)
    with pytest.raises(KeyboardInterrupt):
        process_group.run_awaiting_descendants(
            [sys.executable, "-c", _SPAWNER, str(pid_file)], cwd=tmp_path
        )
    assert sent_to_group == [signal.SIGINT]
    assert _gone(int(pid_file.read_text()))


def test_the_lane_starts_with_the_callers_signal_mask(tmp_path: Path):
    """The runner blocks the interrupts for itself only: a lane must still feel its Ctrl-C."""
    result = process_group.run_awaiting_descendants(
        ["grep", "^SigBlk:", "/proc/self/status"], cwd=tmp_path, capture=True
    )
    caller = next(
        line
        for line in Path("/proc/self/status").read_text().splitlines()
        if line.startswith("SigBlk:")
    )
    assert result.output == caller + "\n"
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == set(), "the caller's mask is back"


_SPAWNER_THEN_EXIT = (
    "import subprocess, pathlib, sys, os; p = subprocess.Popen(['sleep', '30']); "
    + _RECORD_PID
    + "os._exit(0)"
)


@pytest.mark.timeout(30)
def test_an_interrupt_during_the_lingering_wait_is_relayed_too(tmp_path: Path, monkeypatch):
    """The direct child is gone, its descendants alive, the runner polling the group: a
    Ctrl-C there reaches the group as well, and the runner still waits it out.

    Sent once the direct child is reaped: the spawner ``os._exit``s right after recording
    its grandchild's pid. A relay that wrapped only the child's own wait would return here
    with the grandchild alive.
    """
    pid_file = tmp_path / "grandchild.pid"
    real_poll = subprocess.Popen.poll
    reaped: list[bool] = []

    def poll(self):
        status = real_poll(self)
        if status is not None and not reaped:
            reaped.append(True)
            _signal_this_thread(signal.SIGINT)  # blocked: taken at the next poll
        return status

    monkeypatch.setattr(subprocess.Popen, "poll", poll)
    with pytest.raises(KeyboardInterrupt):
        process_group.run_awaiting_descendants(
            [sys.executable, "-c", _SPAWNER_THEN_EXIT, str(pid_file)], cwd=tmp_path
        )
    assert reaped, "the interrupt was never sent: the runner did not poll after the child"
    assert _gone(int(pid_file.read_text()))


# A writer that keeps the pipe readable for as long as it runs, bounded so a runner that
# never relays the interrupt still returns: ``timeout`` ends it after this many seconds.
_FLOOD_S = 8
# The interrupt is sent once the writer is in full flow, not while it starts up.
_FLOODED_AFTER_READS = 20
# Each read is slowed by this much: a runner on a loaded host, which the writer outpaces.
_SLOW_READ_S = 0.001


@pytest.mark.timeout(60)
def test_a_writer_that_keeps_the_pipe_readable_does_not_starve_the_interrupt(
    tmp_path: Path, monkeypatch
):
    """An interrupt that lands while the runner drains a busy pipe is taken within one pass.

    A lane that writes faster than the runner reads (a test spewing output, a loaded
    host) keeps the pipe readable; a drain that reads until the pipe runs dry then
    holds back the interrupt and kill-deadline checks for as long as the writer stays
    ahead, which only the scheduler decides. The drain is bounded per pass by
    ``_DRAIN_PASS_S``, so the interrupt is relayed after at most one pass of reads.
    Counted in reads, not seconds: each read takes at least ``_SLOW_READ_S``, so a
    pass holds at most ``_DRAIN_PASS_S / _SLOW_READ_S`` of them however slow the host.
    """
    real_read = os.read
    reads: list[int] = []
    relayed_after: list[int] = []

    def read(fd: int, n: int) -> bytes:
        time.sleep(_SLOW_READ_S)
        chunk = real_read(fd, n)
        reads.append(len(chunk))
        if len(reads) == _FLOODED_AFTER_READS:
            _signal_this_thread(signal.SIGINT)  # blocked: pending until the runner takes it
        return chunk

    real_killpg = os.killpg

    def killpg(pgid: int, sig: int) -> None:
        if sig == signal.SIGINT and not relayed_after:
            relayed_after.append(len(reads))
        real_killpg(pgid, sig)

    monkeypatch.setattr(process_group.os, "read", read)
    monkeypatch.setattr(process_group.os, "killpg", killpg)
    with pytest.raises(KeyboardInterrupt):
        process_group.run_awaiting_descendants(
            ["timeout", str(_FLOOD_S), "yes"], cwd=tmp_path, capture=True
        )
    assert relayed_after, "the interrupt never reached the group"
    held_back = relayed_after[0] - _FLOODED_AFTER_READS
    one_pass = process_group._DRAIN_PASS_S / _SLOW_READ_S
    assert held_back <= one_pass + 1, f"the drain read {held_back} chunks past the interrupt"
    assert reads[-1] == 0, "the output was read to its end"


def test_a_capture_longer_than_one_pass_is_read_to_its_end(tmp_path: Path, monkeypatch):
    """The per-pass bound only defers reads: output spanning many passes arrives whole."""
    real_read = os.read
    passes_needed = 4
    size = int(passes_needed * process_group._DRAIN_PASS_S / _SLOW_READ_S) * 65536

    def read(fd: int, n: int) -> bytes:
        time.sleep(_SLOW_READ_S)
        return real_read(fd, n)

    monkeypatch.setattr(process_group.os, "read", read)
    result = process_group.run_awaiting_descendants(
        ["head", "-c", str(size), "/dev/zero"], cwd=tmp_path, capture=True
    )
    assert result == process_group.RunResult(0, "\0" * size)


def test_alive_is_the_same_process_still_running() -> None:
    """A pid is alive only with the start time it was recorded with; a missing pid is not."""
    me = os.getpid()
    started = process_group.process_start(me)
    assert started is not None
    assert process_group.alive(me, started)
    assert not process_group.alive(me, started + 1)
    assert not process_group.alive(2**22 - 1, started)


def test_the_lease_s_holder_alive_is_the_shared_predicate(monkeypatch: pytest.MonkeyPatch) -> None:
    """``holder_alive`` asks ``process_group.alive`` and nothing else."""
    from scripts import bed_lease

    seen: list[tuple[int, int]] = []

    def fake(pid: int, started: int) -> bool:
        seen.append((pid, started))
        return True

    monkeypatch.setattr(process_group, "alive", fake)
    rec = bed_lease.Record(
        owner="o",
        user="u",
        pid=4242,
        pid_started=7,
        groups=[],
        checkout="",
        since="",
        expires="",
        purpose="",
        resources=[],
    )
    assert bed_lease.holder_alive(rec) is True
    assert seen == [(4242, 7)]
