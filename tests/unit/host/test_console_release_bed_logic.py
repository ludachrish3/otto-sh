"""Hostless smoke run of the #386 close arms (:mod:`tests._fixtures.console_release_arms`).

The bed test (``tests/integration/host/test_console_release_bed.py``) needs the
Zephyr guests and runs for about 16 minutes, so its logic is proved
here first, against a behavioural fake host and journal: every arm passes on a
clean guest, each failed-release signature in the guest's journal fails it,
a setup or close error fails the cycle even when the journal is clean, and
arm E's void guard tells a burst guest from a real mid-output cancel.
"""

import asyncio
import json
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import asyncssh
import pytest

from otto.host import telnet
from otto.link.netem import WHOLE_ROOT_HANDLE
from otto.logger.mode import LogMode
from otto.utils import Status
from tests._fixtures import guest_log
from tests._fixtures.console_release_arms import (
    ASSERTED_FAULTS,
    CANCEL_CMD,
    E_ALL_VOID_STOP,
    HEALTH_CMD,
    ArmConfig,
    JournalEntry,
    count_faults,
    netem_dropped,
    parse_journal_json,
    run_arm,
    texts_of,
)
from tests.unit.host._telnet_fakes import RecordingReader, fake_stream

UNIT = "zephyr-qemu-v3_7_fat_ram.service"
OTHER_UNIT = "zephyr-qemu-v4_4_lfs.service"

FAST = ArmConfig(
    cycles=3,
    settle=0.0,
    log_timeout=5.0,
    short_close_after=0.01,
    first_output_timeout=1.0,
    cycle_guard=10.0,
)

_FAULT_LINES = {
    "failed_to_send": "<err> shell_telnet: Failed to send -128, shutting down",
    "socket_error": "<err> shell_telnet: Telnet socket 7 error (104)",
    "backend_init": "<inf> shell_telnet: Telnet shell backend initialized",
}


# The guest's uptime when a test begins.
BEGIN_MS = 600_000


def _stamped(uptime: int, text: str) -> str:
    seconds, millis = divmod(uptime, 1000)
    return f"[00:{seconds // 60:02}:{seconds % 60:02}.{millis:03},000] {text}"


@pytest.fixture(autouse=True)
def _ask_again_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guest_log, "_POLL_INTERVAL", 0.01)


def _ok(value: str = "") -> Any:
    return SimpleNamespace(only=SimpleNamespace(status=Status.Success, retcode=0, output=value))


@dataclass
class FakeGuest:
    """How the fake console behaves, and what the arms did to it."""

    open_fails_on: set[int] = field(default_factory=set)  # build indexes whose open fails
    no_uptime_on: set[int] = field(default_factory=set)  # build indexes that answer nonsense
    expect_raises: bool = False
    close_raises: bool = False
    close_delay: float = 0.0
    release_quiet: float = 0.0
    release: str = "finished"  # finished | silence | eof | deadline | undrained
    # What the console still sends at a release, and the build indexes it does so on.
    late_text: bytes = b""
    late_text_on: set[int] = field(default_factory=set)
    short_run: str = "complete"  # complete | slow | error | failed | cancelled
    # The build indexes whose command is slow, whatever *short_run* says.
    slow_on: set[int] = field(default_factory=set)
    cancel_output: str = "burst"  # burst | slow | silent
    # The health command's output no longer reaches the manager's sink, as
    # after a refactor that stops feeding _log_output.
    sink_dead: bool = False
    running: int = 0  # host.run calls not yet ended
    built: int = 0
    closed: int = 0
    sent: list[str] = field(default_factory=list)
    sink_lines: list[str] = field(default_factory=list)
    clock_ms: int = BEGIN_MS
    # What the guest logged of the removal of a file under no mount point.
    log: list[str] = field(default_factory=list)
    logs_errors: bool = True

    def build(self) -> "FakeHost":
        host = FakeHost(self, self.built)
        self.built += 1
        return host


class FakeManager:
    def __init__(self, guest: FakeGuest) -> None:
        self._log_output = lambda line, _mode: guest.sink_lines.append(line)


class FakeHost:
    def __init__(self, guest: FakeGuest, index: int) -> None:
        self.guest = guest
        self.index = index
        self.release_quiet = guest.release_quiet
        self.typed = False
        self._session_mgr = FakeManager(guest)
        self.filesystem = SimpleNamespace(mount="/RAM:")

    def _emit(self, line: str, log: LogMode) -> None:
        # The real manager hands run_cmd a sink built from its _log_output at
        # call time, so a tap installed before the run sees every line.
        self._session_mgr._log_output(line, log)

    async def run(self, cmd: str, timeout: float, log: LogMode) -> Any:
        self.guest.running += 1
        try:
            return await self._run(cmd, log)
        finally:
            self.guest.running -= 1

    async def _run(self, cmd: str, log: LogMode) -> Any:
        g = self.guest
        if cmd == HEALTH_CMD:
            if self.index in g.open_fails_on:
                raise ConnectionError("telnet shell never became ready")
            g.clock_ms += 1
            uptime = "garbled" if self.index in g.no_uptime_on else f"Uptime: {g.clock_ms} ms"
            if not g.sink_dead:
                self._emit(uptime, log)
            return _ok(uptime)
        if cmd == CANCEL_CMD:
            if g.cancel_output == "silent":
                await asyncio.sleep(30)
            self._emit("argc = 61", log)
            if g.cancel_output == "slow":
                await asyncio.sleep(30)
            self._emit("argv[0]: demo hexdump", log)
            return _ok("argc = 61")
        if g.short_run == "cancelled":
            raise asyncio.CancelledError
        if g.short_run == "error":
            raise ConnectionError("lost connection")
        if g.short_run == "failed":
            return SimpleNamespace(
                only=SimpleNamespace(status=Status.Failed, retcode=-8, output="")
            )
        if g.short_run == "slow" or self.index in g.slow_on:
            await asyncio.sleep(30)
        return _ok("Available commands:")

    async def rm(self, _path: str) -> Any:
        if self.guest.logs_errors:
            error = "<err> fs: mount point not found!!"
            self.guest.log.append(_stamped(self.guest.clock_ms, error))
        return SimpleNamespace(status=Status.Failed, msg="")

    async def send(self, text: str) -> None:
        self.guest.sent.append(text)
        self.typed = True

    async def expect(self, pattern: Any, timeout: float) -> str:
        if self.guest.expect_raises:
            raise asyncio.TimeoutError
        match = pattern.search("Please press the <Tab> button. Available commands:")
        assert match is not None
        return match.group(0)

    async def close(self) -> None:
        self.guest.closed += 1
        await asyncio.sleep(self.guest.close_delay)
        if self.guest.close_raises:
            raise OSError("close blew up")
        await self._release()

    async def _release(self) -> None:
        """Release a fake stream through otto's own release, ended as the guest says."""
        how = self.guest.release
        late = self.index in self.guest.late_text_on
        # Text typed past the framed commands leaves only silence to wait for.
        answers = {"finished": None if self.typed else True, "deadline": False}
        events: list[str] = []
        chunks = [self.guest.late_text] if late else []
        reader = RecordingReader(events, chunks, then="eof" if how == "eof" else "quiet")
        await telnet.release_telnet_stream(
            *fake_stream(events, reader),
            single_client=how != "undrained",
            quiet=0.001,
            command_over=lambda data: (None if data else False) if late else answers.get(how),
            deadline=asyncio.get_running_loop().time() + (0.01 if how == "deadline" else 5.0),
        )


@dataclass
class FakeJournal:
    guest: FakeGuest
    entries: list[JournalEntry] = field(default_factory=list)
    # The entries that only the second read shows, with the control's error.
    late: list[JournalEntry] = field(default_factory=list)
    # What every read after the first raises.
    lost: Exception | None = None
    marks: int = 0
    read_from: list[str] = field(default_factory=list)

    async def mark(self) -> str:
        self.marks += 1
        return f"cursor-{self.marks}"

    async def since(self, position: str) -> list[JournalEntry]:
        self.read_from.append(position)
        if self.late and len(self.read_from) == 1:
            return list(self.entries)
        if self.lost is not None and len(self.read_from) > 1:
            raise self.lost
        logged = [JournalEntry(UNIT, line) for line in self.guest.log]
        return [*self.entries, *self.late, *logged]


async def _run(
    arm: str, guest: FakeGuest, cfg: ArmConfig = FAST, lacking: Any = None, **journal_shows: Any
):
    journal = FakeJournal(guest, **journal_shows)
    outcome = await run_arm(
        arm,
        guest="zephyr-3.7-fat",
        unit=UNIT,
        build_host=guest.build,
        journal=journal,
        cfg=cfg,
        lacking=lacking,
    )
    return outcome, journal


@pytest.mark.parametrize("arm", ["A", "B", "C", "D", "F"])
@pytest.mark.asyncio
async def test_clean_guest_passes_every_arm(arm: str) -> None:
    guest = FakeGuest()
    outcome, journal = await _run(arm, guest)
    assert outcome.failures() == []
    assert len(outcome.cycles) == FAST.cycles
    assert outcome.final_error is None
    # One journal slice, read from the mark taken before the first cycle.
    assert journal.read_from == ["cursor-1"]
    # Every host the arm built was closed, the final re-open's included.
    assert guest.closed == guest.built
    per_cycle = 2 if arm == "C" else 1
    assert guest.built == FAST.cycles * per_cycle + 1


@pytest.mark.parametrize("arm", ["A", "B"])
@pytest.mark.asyncio
async def test_flood_arms_type_the_flood_ahead(arm: str) -> None:
    guest = FakeGuest()
    await _run(arm, guest)
    assert guest.sent == [FAST.flood_text] * FAST.cycles


@pytest.mark.parametrize("fault", ASSERTED_FAULTS)
@pytest.mark.asyncio
async def test_a_failed_release_signature_on_the_guests_unit_fails_the_arm(fault: str) -> None:
    entries = [JournalEntry(UNIT, _FAULT_LINES[fault])]
    outcome, _ = await _run("A", FakeGuest(), entries=entries)
    assert outcome.faults[fault] == 1
    assert any(fault in p for p in outcome.failures())
    assert _FAULT_LINES[fault][:30] in outcome.report()


@pytest.mark.parametrize("fault", ASSERTED_FAULTS)
@pytest.mark.asyncio
async def test_a_late_line_of_the_arm_before_is_not_this_arms(fault: str) -> None:
    """It arrives in this arm's journal, and its stamp is older than the first open."""
    old = JournalEntry(UNIT, _stamped(BEGIN_MS - 900, _FAULT_LINES[fault]))
    outcome, _ = await _run("B", FakeGuest(), entries=[old])
    assert outcome.failures() == []
    assert outcome.faults[fault] == 0


@pytest.mark.parametrize("fault", ASSERTED_FAULTS)
@pytest.mark.asyncio
async def test_a_fault_of_the_last_release_is_waited_for(fault: str) -> None:
    last = JournalEntry(UNIT, _stamped(BEGIN_MS + FAST.cycles, _FAULT_LINES[fault]))
    outcome, journal = await _run("A", FakeGuest(), late=[last])
    assert outcome.failures() == [f"1 journal line(s) matching {fault} on the guest's unit"]
    assert len(journal.read_from) == 2


@pytest.mark.asyncio
async def test_a_restart_of_the_guest_is_seen_though_its_clock_begins_again() -> None:
    start = "Booting from ROM.." + _stamped(20, _FAULT_LINES["backend_init"])
    outcome, _ = await _run("A", FakeGuest(), entries=[JournalEntry(UNIT, start)])
    assert "the guest started again meanwhile" in outcome.failures()[0]
    assert outcome.faults["backend_init"] == 1


@pytest.mark.asyncio
async def test_a_journal_that_never_shows_the_guests_errors_fails_the_arm() -> None:
    guest = FakeGuest(logs_errors=False)
    outcome, _ = await _run("A", guest, cfg=replace(FAST, log_timeout=0.1))
    (failure,) = outcome.failures()
    assert "the journal showed no 'fs: mount point not found!!'" in failure
    assert guest.closed == guest.built


@pytest.mark.asyncio
async def test_a_journal_that_is_lost_is_not_read_again() -> None:
    """The report has the last complete reading and why there is no later one."""
    guest = FakeGuest(logs_errors=False)
    fault = _stamped(BEGIN_MS + 1, _FAULT_LINES["failed_to_send"])
    lost = asyncssh.ConnectionLost("gone")
    outcome, journal = await _run("A", guest, entries=[JournalEntry(UNIT, fault)], lost=lost)
    assert outcome.fault_lines == [fault]
    assert "ConnectionLost: gone" in outcome.failures()[0]
    assert len(journal.read_from) == 2


@pytest.mark.asyncio
async def test_a_first_answer_without_an_uptime_fails_the_setup() -> None:
    """Without it, nothing says which lines are the arm's, though the re-open has one."""
    guest = FakeGuest(no_uptime_on={0})
    outcome, _ = await _run("C", guest)
    assert "and no uptime" in outcome.failures()[0]
    assert len(outcome.cycles) == 1


@pytest.mark.asyncio
async def test_another_units_faults_are_not_this_guests_verdict() -> None:
    entries = [JournalEntry(OTHER_UNIT, line) for line in _FAULT_LINES.values()]
    outcome, _ = await _run("A", FakeGuest(), entries=entries)
    assert outcome.failures() == []


@pytest.mark.asyncio
async def test_a_setup_failure_fails_the_arm_even_with_a_clean_journal() -> None:
    guest = FakeGuest(expect_raises=True)
    outcome, journal = await _run("A", guest)
    failures = outcome.failures()
    assert len(failures) == 1
    assert "setup (output in flight)" in failures[0]
    # The arm stops at the failed cycle, skips the final re-open, still reads
    # the journal, and still closes the host.
    assert len(outcome.cycles) == 1
    assert outcome.final_error is None
    assert journal.read_from == ["cursor-1"]
    assert guest.closed == guest.built == 1


@pytest.mark.asyncio
async def test_an_open_failure_carries_the_wedge_signature() -> None:
    """The bed's wedge gate recognises a failure by "shell never became ready"."""
    outcome, _ = await _run("A", FakeGuest(open_fails_on={0}))
    assert "shell never became ready" in outcome.report()


@pytest.mark.parametrize("arm", ["A", "C", "D", "E"])
@pytest.mark.asyncio
async def test_a_close_error_fails_the_cycle(arm: str) -> None:
    outcome, _ = await _run(arm, FakeGuest(close_raises=True, cancel_output="slow"))
    assert outcome.failures()[0].startswith("cycle 1: close: OSError")


@pytest.mark.asyncio
async def test_arm_b_fails_a_close_that_cannot_have_drained() -> None:
    outcome, _ = await _run("B", FakeGuest(release_quiet=5.0))
    assert "without draining" in outcome.failures()[0]


@pytest.mark.asyncio
async def test_arm_b_passes_a_close_that_lasted_the_quiet_window() -> None:
    guest = FakeGuest(close_delay=0.02, release_quiet=0.01)
    outcome, _ = await _run("B", guest)
    assert outcome.failures() == []


@pytest.mark.asyncio
async def test_arm_f_fails_a_close_that_did_not_see_the_command_end() -> None:
    outcome, _ = await _run("F", FakeGuest(release="silence"))
    assert outcome.failures() == [
        "cycle 1: the drain of the close ended on: silence, and not on: event"
    ]
    assert "drains ended on: {'silence': 1}" in outcome.report()


@pytest.mark.parametrize("arm", ["A", "B", "C", "D", "E", "F"])
@pytest.mark.parametrize(
    ("release", "said"),
    [
        ("eof", "ended on: eof"),
        ("deadline", "aborted the connection (its drain ended on: deadline)"),
        ("undrained", "without draining it"),
    ],
)
@pytest.mark.asyncio
async def test_every_arm_fails_a_close_that_did_not_wait_for_the_guest(
    arm: str, release: str, said: str
) -> None:
    """None of the three raises out of a close, and each is as quick as a good one."""
    outcome, _ = await _run(arm, FakeGuest(release=release, cancel_output="slow"))
    assert outcome.failures()[0].startswith("cycle 1: ")
    assert said in outcome.failures()[0]


@pytest.mark.asyncio
async def test_the_watch_leaves_the_release_as_it_was() -> None:
    before = (telnet._drain_to_quiet, telnet.abort_telnet_stream)
    await _run("C", FakeGuest())
    assert (telnet._drain_to_quiet, telnet.abort_telnet_stream) == before


LOG_LINE = "[00:10:00.123,000] <inf> net_dhcpv4: Received: 192.0.2.7"
ANSWER = b": command not found\r\n\x1b[muart:~$ "
# The shell takes its prompt back for a log line and prints it again after it.
AFTER_A_LOG_LINE = (
    ANSWER
    + b"\x1b[8D\x1b[J"
    + LOG_LINE.replace("] <", "] \x1b[0m<").encode()
    + b"\r\n\x1b[muart:~$ "
)


@pytest.mark.asyncio
async def test_arm_f_leaves_out_a_cycle_the_guest_logged_into() -> None:
    """The close waits for silence then, as it should, and the report has the line."""
    guest = FakeGuest(late_text=AFTER_A_LOG_LINE, late_text_on={2})
    outcome, _ = await _run("F", guest, cfg=replace(FAST, cycles=5))
    assert outcome.failures() == []
    assert [c.left_out for c in outcome.cycles] == [None, None, LOG_LINE, None, None]
    assert f"cycle 3 left out, the guest logged: {LOG_LINE}" in outcome.report()


@pytest.mark.asyncio
async def test_arm_f_leaves_out_a_cycle_with_two_lines_between_the_prompts() -> None:
    line = LOG_LINE.encode() + b"\r\n"
    guest = FakeGuest(late_text=ANSWER + line + line + b"uart:~$ ", late_text_on={0})
    outcome, _ = await _run("F", guest, cfg=replace(FAST, cycles=5))
    assert outcome.failures() == []
    assert outcome.cycles[0].left_out == f"{LOG_LINE} / {LOG_LINE}"


@pytest.mark.asyncio
async def test_arm_f_needs_the_event_in_four_of_five_cycles() -> None:
    guest = FakeGuest(late_text=AFTER_A_LOG_LINE, late_text_on={1, 2})
    outcome, _ = await _run("F", guest, cfg=replace(FAST, cycles=5))
    (failure,) = outcome.failures()
    assert failure.startswith("only 3 of 5 cycles count: the guest logged into the others")


@pytest.mark.parametrize(
    "late",
    [
        ANSWER + b"more",
        ANSWER + b"\r\n",
        AFTER_A_LOG_LINE + b"\r\nand more\r\nuart:~$ ",
        ANSWER + b"\x1b[8D\x1b[J[00:10:00.123,000] no level\r\nuart:~$ ",
        b": command not found\r\n" + LOG_LINE.encode() + b"\r\nany text",
        AFTER_A_LOG_LINE.removesuffix(b"uart:~$ ") + b"other:~$ ",
        ANSWER + b"\r\nuart:~$ " + LOG_LINE.encode(),
        ANSWER + LOG_LINE.encode() + b"\r\n\r\nuart:~$ uart:~$ ",
    ],
    ids=[
        "text",
        "a-blank-line",
        "text-beside-a-log-line",
        "a-stamp-alone",
        "no-prompt-before-the-line",
        "another-prompt-after-it",
        "no-prompt-after-the-line",
        "prompts-out-of-order",
    ],
)
@pytest.mark.asyncio
async def test_arm_f_fails_on_any_other_text(late: bytes) -> None:
    outcome, _ = await _run("F", FakeGuest(late_text=late, late_text_on={0}))
    assert "ended on: silence, and not on: event" in outcome.failures()[0]


@pytest.mark.asyncio
async def test_a_cycle_left_out_is_still_judged_on_the_journal() -> None:
    guest = FakeGuest(late_text=AFTER_A_LOG_LINE, late_text_on={0})
    entries = [JournalEntry(UNIT, _FAULT_LINES["failed_to_send"])]
    outcome, _ = await _run("F", guest, cfg=replace(FAST, cycles=5), entries=entries)
    assert outcome.failures() == ["1 journal line(s) matching failed_to_send on the guest's unit"]


@pytest.mark.asyncio
async def test_more_cycles_run_until_the_loss_was_enough() -> None:
    guest = FakeGuest()

    async def lacking() -> str | None:
        return None if guest.closed >= FAST.cycles + 2 else "too little loss: none on the way in"

    outcome, _ = await _run("A", guest, cfg=replace(FAST, most_cycles=9), lacking=lacking)
    assert outcome.failures() == []
    assert len(outcome.cycles) == FAST.cycles + 2


@pytest.mark.asyncio
async def test_too_little_loss_is_no_failed_release() -> None:
    async def lacking() -> str | None:
        return "too little loss: none on the way in"

    outcome, _ = await _run("A", FakeGuest(), cfg=replace(FAST, most_cycles=5), lacking=lacking)
    assert outcome.failures() == ["too little loss: none on the way in, in 5 cycles"]


@pytest.mark.asyncio
async def test_a_failed_release_is_not_told_as_too_little_loss() -> None:
    async def lacking() -> str | None:
        return "too little loss: none on the way in"

    guest = FakeGuest(release="eof")
    outcome, _ = await _run("A", guest, lacking=lacking)
    (failure,) = outcome.failures()
    assert "ended on: eof" in failure


def test_only_the_packets_ottos_own_netem_dropped_are_counted() -> None:
    shown = (
        f"qdisc netem {WHOLE_ROOT_HANDLE} root refcnt 2 limit 1000 loss 3%\n"
        " Sent 600 bytes 6 pkt (dropped 4, overlimits 0 requeues 0) \n"
        " backlog 0b 0p requeues 0\n"
        "qdisc ingress ffff: parent ffff:fff1 ---------------- \n"
        " Sent 900 bytes 9 pkt (dropped 2, overlimits 0 requeues 0) \n"
        "qdisc netem 10: parent 1:3 limit 1000 loss 3%\n"
        " Sent 600 bytes 6 pkt (dropped 1, overlimits 0 requeues 0) \n"
    )
    assert netem_dropped(shown, WHOLE_ROOT_HANDLE) == 4


def test_a_device_without_that_netem_is_refused() -> None:
    """Zero would say that nothing was lost there."""
    shown = "qdisc noqueue 0: root refcnt 2\n Sent 0 bytes 0 pkt (dropped 0, overlimits 0)\n"
    with pytest.raises(ValueError, match=f"no netem {WHOLE_ROOT_HANDLE}"):
        netem_dropped(shown, WHOLE_ROOT_HANDLE)


@pytest.mark.parametrize("short_run", ["error", "failed"])
@pytest.mark.asyncio
async def test_arm_f_fails_when_its_command_does(short_run: str) -> None:
    outcome, _ = await _run("F", FakeGuest(short_run=short_run))
    assert "setup" in outcome.failures()[0]


@pytest.mark.asyncio
async def test_arm_c_fails_when_the_immediate_reopen_fails() -> None:
    # Build 0 is cycle 1's first host, build 1 its immediate re-open.
    outcome, _ = await _run("C", FakeGuest(open_fails_on={1}))
    assert outcome.failures()[0].startswith("cycle 1: immediate re-open:")


@pytest.mark.asyncio
async def test_a_failed_reopen_after_the_last_cycle_fails_the_arm() -> None:
    outcome, _ = await _run("A", FakeGuest(open_fails_on={FAST.cycles}))
    assert outcome.failures() == [
        "re-open after the last cycle: ConnectionError: telnet shell never became ready"
    ]


@pytest.mark.parametrize("short_run", ["error", "failed"])
@pytest.mark.asyncio
async def test_arm_d_fails_when_its_short_command_does(short_run: str) -> None:
    outcome, _ = await _run("D", FakeGuest(short_run=short_run))
    assert outcome.failures()[0].startswith("cycle 1: setup")


@pytest.mark.asyncio
async def test_arm_d_accepts_a_command_still_running_at_the_close_and_counts_it() -> None:
    outcome, _ = await _run("D", FakeGuest(slow_on={0, 2}))
    assert outcome.failures() == []
    assert [c.cancelled_mid_run for c in outcome.cycles] == [True, False, True]
    assert "2 cancelled mid-run" in outcome.report()


@pytest.mark.parametrize("short_run", ["slow", "cancelled"])
@pytest.mark.asyncio
async def test_arm_d_with_no_completed_command_has_shown_nothing(short_run: str) -> None:
    outcome, _ = await _run("D", FakeGuest(short_run=short_run))
    assert outcome.failures() == [
        f"too little exposure: none of {FAST.cycles} commands completed before its close"
    ]


@pytest.mark.asyncio
async def test_arm_d_counts_no_cancel_when_the_command_finished_first() -> None:
    outcome, _ = await _run("D", FakeGuest(short_run="complete"))
    assert not any(c.cancelled_mid_run for c in outcome.cycles)
    assert "0 cancelled mid-run" in outcome.report()


@pytest.mark.parametrize(
    ("arm", "behaviour"),
    [("D", {"short_run": "slow"}), ("E", {"cancel_output": "silent"})],
    ids=["D", "E"],
)
@pytest.mark.asyncio
async def test_a_guard_cancelled_cycle_leaves_no_run_task_behind(
    arm: str, behaviour: dict[str, str]
) -> None:
    """The cycle guard cancels the cycle while its spawned ``host.run`` is still going."""
    guest = FakeGuest(**behaviour)
    cfg = replace(FAST, cycles=1, cycle_guard=0.2, short_close_after=5.0, first_output_timeout=5.0)
    outcome, _ = await _run(arm, guest, cfg=cfg)
    assert outcome.failures()[0] == "cycle 1: cycle did not finish within 0.2 s"
    assert guest.running == 0
    assert guest.closed == guest.built


@pytest.mark.asyncio
async def test_arm_e_on_a_burst_guest_is_all_void_and_stops_early() -> None:
    guest = FakeGuest(cancel_output="burst")
    outcome, _ = await _run("E", guest, cfg=replace(FAST, cycles=30))
    assert len(outcome.cycles) == E_ALL_VOID_STOP
    assert {c.void_reason for c in outcome.cycles} == {"run completed before cancel"}
    assert outcome.all_void
    assert outcome.failures() == []
    # The tap forwards every line to the manager's own sink.
    assert guest.sink_lines.count("argc = 61") == E_ALL_VOID_STOP


@pytest.mark.asyncio
async def test_arm_e_judges_a_real_mid_output_cancel() -> None:
    outcome, _ = await _run("E", FakeGuest(cancel_output="slow"))
    assert len(outcome.judged) == FAST.cycles
    assert not outcome.all_void
    assert outcome.failures() == []


@pytest.mark.asyncio
async def test_arm_e_with_no_output_before_the_cancel_is_void() -> None:
    cfg = replace(FAST, first_output_timeout=0.05)
    outcome, _ = await _run("E", FakeGuest(cancel_output="silent"), cfg=cfg)
    assert {c.void_reason for c in outcome.cycles} == {
        "no command output reached otto before the cancel"
    }
    assert outcome.all_void


@pytest.mark.asyncio
async def test_arm_e_judges_the_journal_even_when_every_cycle_is_void() -> None:
    entries = [JournalEntry(UNIT, _FAULT_LINES["failed_to_send"])]
    outcome, _ = await _run("E", FakeGuest(cancel_output="burst"), entries=entries)
    assert outcome.all_void
    assert outcome.failures() == ["1 journal line(s) matching failed_to_send on the guest's unit"]


@pytest.mark.asyncio
async def test_arm_e_fails_when_the_output_tap_sees_nothing() -> None:
    """A tap that stopped seeing output would void every cycle into an xfail."""
    guest = FakeGuest(sink_dead=True)
    outcome, _ = await _run("E", guest)
    assert not outcome.all_void
    assert "output tap saw none" in outcome.failures()[0]
    assert guest.closed == guest.built


@pytest.mark.asyncio
async def test_arm_e_open_failure_is_a_failure_not_a_void() -> None:
    outcome, _ = await _run("E", FakeGuest(open_fails_on={0}))
    assert not outcome.all_void
    assert outcome.failures()[0].startswith("cycle 1: open:")


@pytest.mark.asyncio
async def test_unknown_arm_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown arm"):
        await _run("G", FakeGuest())


def test_parse_journal_json_strips_ansi_decodes_byte_messages_and_skips_junk() -> None:
    out = "\n".join(
        [
            json.dumps(
                {
                    "_SYSTEMD_UNIT": UNIT,
                    "MESSAGE": "\x1b[1;31m<err> shell_telnet: Failed to send -128\x1b[0m",
                }
            ),
            "not json",
            "",
            json.dumps(
                {"_SYSTEMD_UNIT": UNIT, "MESSAGE": list(b"Telnet socket 7 error (104)\xff")}
            ),
        ]
    )
    entries = parse_journal_json(out)
    assert [e.text for e in entries] == [
        "<err> shell_telnet: Failed to send -128",
        "Telnet socket 7 error (104)�",
    ]
    counts, lines = count_faults(texts_of(entries, UNIT))
    assert counts["failed_to_send"] == 1
    assert counts["socket_error"] == 1
    assert len(lines) == 2
