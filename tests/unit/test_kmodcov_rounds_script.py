"""The stability lane's guest script and the reading of its report, with no guest.

The script runs under this machine's ``sh`` against a directory that stands in for ``/``,
with stand-ins for the commands that would touch a kernel. No module is loaded here.
"""

import asyncio
import contextlib
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests._fixtures.kmodcov_image_config import checks_of
from tests._fixtures.kmodcov_kernel_log import checkpoint_faults
from tests._fixtures.kmodcov_routes import memory_guests
from tests.e2e.cov import _kmodcov_memory as memory
from tests.e2e.cov import _kmodcov_rounds as rounds
from tests.e2e.cov._kmodcov_lanes import StabilityCase
from tests.e2e.cov._kmodcov_rounds import (
    judge_progress,
    parse_progress,
    rounds_that_differ,
    slowest_round_s,
)

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

FILES = ("demo_main", "demo_parse", "demo_policy", "demo2_main")

_STUBS = {
    # Time passes for the kernel: its free memory takes the next value a test has listed.
    "sleep": """
[ -s "$KMODCOV_ROOT/free" ] || exit 0
read -r free < "$KMODCOV_ROOT/free"
sed -i 1d "$KMODCOV_ROOT/free"
sed -i "s/^MemFree: .*/MemFree: $free kB/" "$KMODCOV_ROOT/proc/meminfo"
""",
    # A module file's name is its module's; loading the library starts a round.
    "insmod": """
name=${1##*/}; name=${name%.ko}
# Asked before each memory sample: what lies in the script's directory then.
[ "$2" = purge=1 ] && ls "$KMODCOV_ROOT/../out" >> "$KMODCOV_ROOT/at-samples"
[ "$name" = otto_kmodcov ] && echo x >> "$KMODCOV_ROOT/loads"
[ "$name@$(wc -l < "$KMODCOV_ROOT/loads" | tr -d ' ')" = "$FAIL_LOAD" ] && exit 1
echo "$name 1 0" >> "$KMODCOV_ROOT/proc/modules"
echo "$name: loaded" >> "$KMODCOV_ROOT/dev/kmsg"
""",
    # Exits 0 whatever happened, as the old BusyBox does.
    "rmmod": """
[ "$1" = "$STUCK" ] && exit 0
grep -v "^$1 " "$KMODCOV_ROOT/proc/modules" > "$KMODCOV_ROOT/left"
cat "$KMODCOV_ROOT/left" > "$KMODCOV_ROOT/proc/modules"
[ "$1" = otto_kmodcov ] && exec write-counters unload
exit 0
""",
    "dmesg": """
cat "$KMODCOV_ROOT/dev/kmsg"
: > "$KMODCOV_ROOT/dev/kmsg"
""",
    # The library writes its files when `dump` is written, which a plain file cannot do.
    # The script's next step makes the directory it moves them to.
    "mkdir": """
case $2 in */now/dump) write-counters dump ;; */now/reset-dump) write-counters reset ;; esac
exec /bin/mkdir "$@"
""",
    "sync": "",
    "cat": """
[ "$1" = "$STUCK_SWITCH" ] && echo 1 && exit 0
exec /bin/cat "$@"
""",
    "write-counters": """
[ -z "$NO_COVERAGE" ] || exit 0
n=$(wc -l < "$KMODCOV_ROOT/loads" | tr -d ' ')
text="counts at $1"
[ "$n" = "$DIFFER_AT" ] && text="other $text"
[ "$n@$1" = "$LOST_AT" ] && exit 0
for f in demo_main demo_parse demo_policy demo2_main; do
    echo "$text of $f" > "$KMODCOV_ROOT/var/$f.gcda"
done
""",
}


@pytest.fixture
def guest(tmp_path):
    """Run the script for some rounds; answer its exit status and its directory."""
    root, bin_dir, out = tmp_path / "root", tmp_path / "bin", tmp_path / "out"
    for d in (bin_dir, out, root / "proc/sys/vm", root / "dev", root / "var"):
        d.mkdir(parents=True)
    for m in ("otto_kmod_demo", "otto_kmod_demo2"):
        (root / "sys" / "module" / m / "parameters").mkdir(parents=True)
        (root / "sys" / "module" / m / "kmodcov").mkdir()
    for name in ("proc/modules", "dev/kmsg", "loads"):
        (root / name).write_text("")
    (root / "proc/uptime").write_text("41.50 80.00\n")
    (root / "proc/meminfo").write_text(
        "MemTotal: 900 kB\nMemFree: 500 kB\nBuffers: 20 kB\nCached: 100 kB\nSwapCached: 7 kB\n"
    )
    (root / "proc/zoneinfo").write_text(
        "Node 0, zone DMA32\n  pages free 125\n  pagesets\n    cpu: 0\n"
        "              count: 3\n              high:  186\n    cpu: 1\n              count: 7\n"
    )
    (root / "sys/kernel/slab/kmalloc-128").mkdir(parents=True)
    (root / "sys/kernel/slab/kmalloc-128/shrink").write_text("")
    for m in ("kmodcov_idle_a", "kmodcov_idle_b"):
        (root / "sys" / "module" / m / "parameters").mkdir(parents=True)
    for name, body in _STUBS.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}")
        (bin_dir / name).chmod(0o755)
    (out / "files").write_text("".join(f"{root}/var/{f}.gcda\n" for f in FILES))
    (out / "commands").write_text("otto_kmod_demo limit 3\notto_kmod_demo2 tick 5\n")

    def run(n: int, *extra: str, **env: str) -> "tuple[int, Path]":
        done = subprocess.run(
            ["sh", str(rounds.SCRIPTS[-1]), str(n), str(out), *extra],
            env={
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "KMODCOV_ROOT": str(root),
                **dict.fromkeys(("FAIL_LOAD", "STUCK", "DIFFER_AT", "LOST_AT", "NO_COVERAGE"), ""),
                "STUCK_SWITCH": "",
                **env,
            },
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode or done.stderr == "", done.stderr
        return done.returncode, out

    run.root = root  # type: ignore[attr-defined]
    return run


def _kept(out: Path) -> "list[str]":
    return sorted(p.name for p in (out / "kept").iterdir())


def test_equal_rounds_report_equal_digests_and_keep_the_first_and_the_last(guest):
    rc, out = guest(4)
    assert rc == 0
    text = (out / "progress").read_text()
    report = parse_progress(text)
    assert [r.number for r in report.rounds] == [1, 2, 3, 4]
    assert report.end == "done 4"
    assert rounds_that_differ(report) == []
    # The three checkpoints of a round hold different counts here.
    assert len(set(report.rounds[0].digests)) == 3
    assert all(re.fullmatch(r"[0-9a-f]{32}", d) for d in report.rounds[0].digests)
    assert judge_progress(text, 0, 1, 4) is None
    assert _kept(out) == ["1", "4"]
    for checkpoint in rounds.CHECKPOINTS:
        assert sorted(p.name for p in (out / "kept" / "4" / checkpoint).iterdir()) == list("1234")
    # Numbered in the order of the list the script was given.
    assert "of demo_policy" in (out / "kept" / "1" / "dump" / "3").read_text()
    # Nothing is left for the next round to add to.
    assert list((guest.root / "var").iterdir()) == []


def test_the_kernel_log_holds_a_first_checkpoint_three_a_round_and_the_last_unload(guest):
    _, out = guest(3)
    log = (out / "kernel.log").read_text()
    assert checkpoint_faults(log, 10) == []
    # The first stands before anything of ours is loaded.
    assert log.index("CHECKPOINT 1\n") < log.index("otto_kmodcov: loaded")
    assert log.count("otto_kmodcov: loaded") == 3
    assert log.rstrip().endswith("CHECKPOINT 10")


def test_a_round_that_differs_is_kept_and_does_not_stop_the_others(guest):
    rc, out = guest(4, DIFFER_AT="3")
    assert rc == 0
    assert rounds_that_differ(parse_progress((out / "progress").read_text())) == [3]
    assert _kept(out) == ["1", "3", "4"]


def test_every_round_is_kept_when_asked(guest):
    _, out = guest(3, "keep-all")
    assert _kept(out) == ["1", "2", "3"]


@pytest.mark.parametrize(
    ("env", "stopped"),
    [
        ({"FAIL_LOAD": "otto_kmod_demo2@2"}, "stopped 2 load"),
        ({"LOST_AT": "2@dump"}, "stopped 2 dump-files"),
        ({"LOST_AT": "2@reset"}, "stopped 2 reset-dump-files"),
        ({"LOST_AT": "2@unload"}, "stopped 2 unload-files"),
        # rmmod says 0 and the module stays: the kernel's own list decides.
        ({"STUCK": "otto_kmodcov"}, "stopped 1 unload"),
    ],
)
def test_a_failed_step_stops_the_run_and_is_named(guest, env, stopped):
    rc, out = guest(4, **env)
    assert rc == 1
    text = (out / "progress").read_text()
    assert text.splitlines()[-1] == stopped
    verdict = judge_progress(text, 0, 1, 4)
    assert verdict == f"round {stopped.split()[1]} failed: {stopped}"
    assert stopped.split()[1] in _kept(out) or "load" in stopped


def test_the_script_waits_for_the_test_before_it_reads_the_memory(guest):
    # The test's part, done beforehand: the script finds both files and goes on at once.
    for n in (2, 4):
        (guest.root.parent / "out" / f"go-{n}").write_text("")
    rc, out = guest(4, "sample=2")
    assert rc == 0
    text = (out / "progress").read_text()
    assert [(s.round, s.available) for s in memory.samples(text)] == [(2, 660), (4, 660)]
    assert (guest.root / "sys/kernel/slab/kmalloc-128/shrink").read_text() == "1\n"
    # Before each reading the kernel is made to give back its freed vmalloc areas.
    assert (out / "kernel.log").read_text().count("kmodcov_idle_c: loaded") == 2
    kinds = [line.split()[0] for line in text.splitlines()]
    assert kinds == [
        *(["round"] * 2),
        "sample-ready",
        "mem",
        *(["round"] * 2),
        "sample-ready",
        "mem",
        "done",
    ]
    assert judge_progress(text, 0, 1, 4) is None


def test_no_round_leaves_its_counter_files_in_memory_for_a_sample(guest):
    # Round 2 is like round 1, so it is not kept; round 4 is, as the last one.
    for n in (2, 4):
        (guest.root.parent / "out" / f"go-{n}").write_text("")
    rc, _ = guest(4, "sample=2")
    assert rc == 0
    at_samples = (guest.root / "at-samples").read_text().split()
    assert at_samples.count("progress") == 2
    assert "now" not in at_samples


def test_a_sample_is_the_highest_reading_once_the_memory_has_stopped_rising(guest):
    (guest.root.parent / "out" / "go-1").write_text("")
    # From 500: a pause of five readings, a rise, then six readings with none, one of them the
    # highest. What comes after those is not read.
    free = [510, 490, 505, 500, 495, 1500, 1450, 1540, 1480, 1400, 1510, 1420, 9000]
    (guest.root / "free").write_text("".join(f"{n}\n" for n in free))
    rc, out = guest(1, "sample=1")
    assert rc == 0
    [sample] = memory.samples((out / "progress").read_text())
    assert sample.free == 1540
    assert (guest.root / "free").read_text() == "9000\n"


def test_memory_that_never_stops_rising_is_no_sample(guest):
    (guest.root.parent / "out" / "go-1").write_text("")
    (guest.root / "free").write_text("".join(f"{500 + 100 * n}\n" for n in range(1, 40)))
    rc, out = guest(1, "sample=1")
    assert rc == 1
    text = (out / "progress").read_text()
    assert memory.samples(text) == []
    assert text.splitlines()[-1] == "stopped 1 sample"


@pytest.mark.parametrize(
    "refused", ["proc/sys/vm/drop_caches", "sys/kernel/slab/kmalloc-128/shrink"]
)
def test_a_kernel_that_keeps_its_caches_gives_no_sample(guest, refused):
    (guest.root.parent / "out" / "go-1").write_text("")
    (guest.root / refused).unlink(missing_ok=True)
    (guest.root / refused).mkdir()
    rc, out = guest(1, "sample=1")
    assert rc == 1
    assert (out / "progress").read_text().splitlines()[-1] == "stopped 1 sample"


@pytest.mark.parametrize(("switch", "ends"), [(False, "done 1"), (True, "stopped 1 sample")])
def test_a_kernel_said_to_have_no_switch_for_its_caches_must_have_none(guest, switch, ends):
    (guest.root.parent / "out" / "go-1").write_text("")
    if switch:
        (guest.root / "proc/sys/vm/drop_caches").write_text("")
    else:
        # A write would fail: the directory is not there either.
        (guest.root / "proc/sys/vm").rmdir()
    _, out = guest(1, "sample=1", "keep-caches")
    assert (out / "progress").read_text().splitlines()[-1] == ends


@pytest.mark.parametrize(
    ("config", "version", "kept"),
    [("", "2.6.16.62", True), ("CONFIG_PROC_SYSCTL=y\n", "2.6.25.20", False)],
)
def test_the_lane_keeps_the_caches_only_where_the_image_has_no_switch(
    tmp_path, config, version, kept
):
    from tests.e2e.cov import test_kmodcov_stability_e2e as lane

    checks = checks_of(config, version)
    boot = SimpleNamespace(checks=checks, session=SimpleNamespace(scratch=tmp_path))
    case = StabilityCase("kg2625-64", 1, 150, "gcc", "ordinary")
    assert ("keep-caches" in lane.Rounds(boot, case).options) is kept


def _options(tmp_path: Path, case: StabilityCase, *, idle: bool) -> "list[str]":
    from tests.e2e.cov import test_kmodcov_stability_e2e as lane

    boot = SimpleNamespace(
        checks=checks_of("CONFIG_PROC_SYSCTL=y\n", "5.4.302"),
        session=SimpleNamespace(scratch=tmp_path),
    )
    return lane.Rounds(boot, case, idle=idle).options


@pytest.mark.parametrize(("idle", "said"), [(True, ["leak=0"]), (False, ["leak=4096"])])
def test_a_run_that_loses_memory_has_a_control_with_the_same_loads(tmp_path, idle, said):
    ordinary = StabilityCase("kg54-64", 1, 300, "gcc", "ordinary")
    leaking = StabilityCase("kg54-64", 1, 300, "gcc", "leaking", 4096)
    assert not [o for o in _options(tmp_path, ordinary, idle=idle) if o.startswith("leak=")]
    assert [o for o in _options(tmp_path, leaking, idle=idle) if o.startswith("leak=")] == said


@pytest.mark.parametrize("idle", [True, False])
def test_the_memory_boot_and_its_control_run_with_the_lock_prover_off(tmp_path, idle):
    ordinary = StabilityCase("kg313-64", 1, 150, "gcc", "ordinary")
    memory = StabilityCase("kg313-64", 1, 700, "gcc", "memory")
    assert "prove-locking=off" not in _options(tmp_path, ordinary, idle=idle)
    assert "prove-locking=off" in _options(tmp_path, memory, idle=idle)
    for case in (ordinary, memory):
        assert "sample=50" in _options(tmp_path, case, idle=idle)


def test_the_control_boot_makes_the_same_loads_and_the_same_files(guest):
    (guest.root.parent / "out" / "commands").write_text("kmodcov_idle_a limit 3\n")
    rc, out = guest(2, "idle", NO_COVERAGE="1")
    assert rc == 0
    report = parse_progress((out / "progress").read_text())
    # The library wrote none here, so these are the script's own, the same at each step.
    (digests,) = {r.digests for r in report.rounds}
    assert len(set(digests)) == 1
    assert "-" not in digests
    kept = sorted(f.relative_to(out / "kept" / "2") for f in (out / "kept" / "2").glob("*/*"))
    assert len(kept) == 3 * len(FILES)
    assert not list((guest.root / "var").glob("*.gcda"))
    log = (out / "kernel.log").read_text()
    assert checkpoint_faults(log, 7) == []
    assert log.count("kmodcov_idle_a: loaded") == log.count("kmodcov_idle_lib: loaded") == 2
    # Whatever the library loses in a load must stay on the other side of the comparison.
    assert "otto_kmod" not in log


def test_a_round_can_lose_memory_on_purpose(guest):
    _, out = guest(2, "leak=64")
    log = (out / "kernel.log").read_text()
    assert log.count("kmodcov_idle_c: loaded") == 2
    assert parse_progress((out / "progress").read_text()).end == "done 2"


def test_the_lock_prover_is_turned_off_before_the_first_round(guest):
    switch = guest.root / "proc/sys/kernel/prove_locking"
    switch.parent.mkdir()
    switch.write_text("1\n")
    assert guest(1)[0] == 0
    assert switch.read_text() == "1\n"
    (guest.root.parent / "out/progress").unlink()
    rc, out = guest(1, "prove-locking=off")
    assert rc == 0
    assert switch.read_text() == "0\n"
    assert parse_progress((out / "progress").read_text()).end == "done 1"


@pytest.mark.parametrize("stuck", [False, True], ids=["no-switch", "reads-back-1"])
def test_a_lock_prover_that_cannot_be_turned_off_ends_the_run(guest, stuck):
    switch = guest.root / "proc/sys/kernel/prove_locking"
    if stuck:
        switch.parent.mkdir()
    rc, out = guest(2, "prove-locking=off", STUCK_SWITCH=str(switch) if stuck else "")
    assert rc == 1
    text = (out / "progress").read_text()
    assert text == "stopped 0 prove-locking\n"
    assert "after 0 rounds" in (judge_progress(text, 0, 1, 2) or "")
    assert not (guest.root / "loads").read_text()


def test_an_option_the_script_does_not_know_fails_the_run(guest):
    rc, out = guest(2, "sampel=2")
    assert rc == 2
    assert "unknown option" in (judge_progress((out / "progress").read_text(), 0, 1, 2) or "")


def test_the_growth_is_what_the_second_sample_misses():
    text = "mem 50 1000 10 90 40\nmem 300 900 20 80 60\n"
    assert memory.growth_kb(text, 300) == 80
    with pytest.raises(ValueError, match="after rounds"):
        memory.growth_kb(text, 200)
    with pytest.raises(ValueError, match="after rounds"):
        memory.growth_kb("mem 50 1000 10 90 40\n", 300)


def test_a_boot_is_held_against_its_control_and_its_own_allowance(monkeypatch):
    monkeypatch.setattr(memory, "ALLOWANCE_KB", {"kg54-64": 40})
    assert memory.memory_fault("kg54-64", 100, 60) is None
    assert "lost 41 KiB more" in (memory.memory_fault("kg54-64", 101, 60) or "")
    # An error and no verdict: the proof with the planted leak must not take it for a loss.
    with pytest.raises(ValueError, match="kg44-64 has no measured memory allowance"):
        memory.memory_fault("kg44-64", 9999, 0)


def _lost(size: int, first: bytes, comm: str = "insmod") -> str:
    """One block of the kernel's leak report, as 5.4 and 2.6.32 print it."""
    rows = [f"    {first.ljust(32, b'k')[i : i + 16].hex(' ')}  ................" for i in (0, 16)]
    return "\n".join(
        [
            f"unreferenced object 0xffff8880195bc000 (size {size}):",
            f'  comm "{comm}", pid 1150, jiffies 4294951407 (age 7.200s)',
            "  hex dump (first 32 bytes):",
            *rows,
            "  backtrace:",
            "    [<(____ptrval____)>] do_one_initcall+0xba/0x320",
        ]
    )


PLANTED = memory.PLANTED_TEXT + b"\0"


def test_the_leak_detector_is_proved_by_the_planted_block_and_no_other():
    other, mine = _lost(4096, b"\x5a" * 32), _lost(4096, PLANTED)
    assert memory.planted_loss_reported(mine, 4096)
    assert memory.planted_loss_reported(f"{other}\n{mine}\n{other}", 4096)
    for report in (
        "",
        other,
        # Ten times the size, whose text begins with the same digits.
        _lost(40960, PLANTED),
        # Two blocks, each with one half of what the planted one has.
        f"{other}\n{_lost(64, PLANTED)}",
        f"{_lost(64, PLANTED)}\n{other}",
        # The text is in the block, but it is not what the block begins with.
        _lost(4096, b"k" * 16 + PLANTED),
    ):
        assert not memory.planted_loss_reported(report, 4096), report


def test_the_leaking_module_writes_the_text_that_is_looked_for():
    source = (memory.IDLE_SRC / "kmodcov_idle.c").read_text()
    assert f'snprintf(lost, leak, "{memory.PLANTED_TEXT.decode()}");' in source


def test_every_guest_whose_memory_is_compared_has_a_measured_allowance():
    assert list(memory.ALLOWANCE_KB) == memory_guests()


def test_a_waiting_script_is_told_apart_and_its_pause_is_no_round():
    text = _line(1) + "sample-ready 1\n"
    assert parse_progress(text).waiting == 1
    text += "mem 1 5 5 5 5\nround 2 dump=a reset-dump=b unload=c modules=0 rc=0 at=60.0\n"
    text += "round 3 dump=a reset-dump=b unload=c modules=0 rc=0 at=63.5\n"
    seen = parse_progress(text)
    assert (seen.waiting, seen.paused, seen.stray) == (None, [1], [])
    assert slowest_round_s(seen) == 3.5


def _line(n: int, *, digest: str = "a", modules: int = 0, rc: int = 0) -> str:
    return f"round {n} dump={digest} reset-dump=b unload=c modules={modules} rc={rc} at={n}.5\n"


def test_a_running_report_is_well_and_a_finished_one_too():
    assert judge_progress("", 5, 60, 3) is None
    assert judge_progress(_line(1) + _line(2), 5, 60, 3) is None
    assert judge_progress(_line(1) + _line(2) + "done 2\n", 500, 60, 2) is None


def test_a_script_that_died_is_seen_by_its_silence():
    text = _line(1) + _line(2)
    assert judge_progress(text, 60, 60, 9) is None
    assert judge_progress(text, 61, 60, 9) == (
        "nothing new for 61 s after round 2 (one round may take 60 s)"
    )
    assert "after round 0" in (judge_progress("", 61, 60, 9) or "")


def test_a_sample_that_hangs_is_seen_too_but_has_more_time_than_a_round():
    text = _line(1) + "sample-ready 1\n"
    assert judge_progress(text, 900, 60, 9) is None
    assert judge_progress(text, 901, 60, 9) == (
        "nothing new for 901 s after round 1 (a memory sample may take 900 s)"
    )
    assert "one round may take" in (judge_progress(text + "mem 1 5 5 5 5\n", 61, 60, 9) or "")


def test_a_skipped_round_number_is_a_missing_round():
    verdict = judge_progress(_line(1) + _line(3), 0, 60, 9)
    assert verdict == "round 2 is missing: the report goes on with round 3"


def test_fewer_rounds_than_asked_are_no_pass():
    text = "".join(_line(n) for n in range(1, 150)) + "done 149\n"
    assert judge_progress(text, 0, 60, 150) == ("'done 149' after 149 rounds, where 150 were asked")
    lied = "".join(_line(n) for n in range(1, 150)) + "done 150\n"
    assert "after 149 rounds" in (judge_progress(lied, 0, 60, 150) or "")


def test_modules_left_loaded_fail_the_round():
    assert "2 of our modules" in (judge_progress(_line(1, modules=2), 0, 60, 9) or "")


def test_a_line_of_nothing_known_fails():
    assert judge_progress(_line(1) + "sh: out of memory\n", 0, 60, 9) == (
        "the script reported 'sh: out of memory'"
    )


def test_a_line_still_being_written_is_not_read():
    assert parse_progress(_line(1) + _line(2)[:-1]).rounds == parse_progress(_line(1)).rounds
    assert parse_progress("done 15").end is None


def test_a_checkpoint_has_one_counter_file_per_instrumented_unit():
    assert [unit for _, unit in rounds.COUNTED_UNITS] == list(FILES)
    assert set(rounds.ROUND_EXPECTED) == set(rounds.CHECKPOINTS)
    # Every unit has a line whose count is known: one that counts nothing at all is found.
    for expected in rounds.ROUND_EXPECTED.values():
        assert {name for (name, _), n in expected.items() if n} == {f"{unit}.c" for unit in FILES}


def test_the_faults_of_a_kept_round_name_the_line(monkeypatch, tmp_path):
    counts = {
        checkpoint: {
            f"{unit}.c": {line: n for (name, line), n in want.items() if name == f"{unit}.c"}
            for _, unit in rounds.COUNTED_UNITS
        }
        for checkpoint, want in rounds.ROUND_EXPECTED.items()
    }
    (name, line) = rounds.ENQUEUED
    counts["unload"][name][line] = 6
    for checkpoint in rounds.CHECKPOINTS:
        (tmp_path / "7" / checkpoint).mkdir(parents=True)
        for n, (_, unit) in enumerate(rounds.COUNTED_UNITS, start=1):
            (tmp_path / "7" / checkpoint / str(n)).write_text(f"{checkpoint} {unit}")

    def line_counts(notes, data, work, gcov, src):
        # Each file reached the unit it belongs to.
        found = {}
        for unit, raw in data.items():
            checkpoint, owner = raw.decode().split()
            assert owner == unit
            found[unit] = counts[checkpoint][f"{unit}.c"]
        return found

    monkeypatch.setattr(rounds, "line_counts", line_counts)
    build = type("Build", (), {"objects": {rounds.DEMO: {}, rounds.DEMO2: {}}})()
    assert rounds.count_faults(build, tmp_path, [7], [], tmp_path / "work") == [
        f"round 7 unload: {name}:{line} counts 6, not 3"
    ]


def test_equal_counter_files_are_decoded_once(monkeypatch, tmp_path):
    asked = []

    def line_counts(notes, data, work, gcov, src):
        asked.extend(data.items())
        return {unit: {1: int(raw)} for unit, raw in data.items()}

    monkeypatch.setattr(rounds, "line_counts", line_counts)
    build = SimpleNamespace(objects={rounds.DEMO: {}})
    decoded: rounds.Decoded = {}
    seen = []
    for place, texts in {"a": "557", "b": "557", "c": "567"}.items():
        (tmp_path / place).mkdir()
        for n, text in enumerate(texts, start=1):
            (tmp_path / place / str(n)).write_text(text)
        counts = rounds.read_counts(
            build, tmp_path / place, rounds.DEMO, [], tmp_path / "work", decoded
        )
        seen.append([lines[1] for lines in counts.values()])
    assert seen == [[5, 5, 7], [5, 5, 7], [5, 6, 7]]
    units = [unit for module, unit in rounds.COUNTED_UNITS if module == rounds.DEMO]
    # Two units' files may be equal and still count different lines.
    assert asked == [
        (units[0], b"5"),
        (units[1], b"5"),
        (units[2], b"7"),
        (units[1], b"6"),
    ]


def test_the_guests_log_is_taken_away_once_in_a_pause(monkeypatch, tmp_path):
    """The script goes on before its report says so: a second clearing deleted five rounds' log."""
    from tests.e2e.cov import test_kmodcov_stability_e2e as lane

    news = [_line(1) + "sample-ready 1\n", "", "", "mem 1 5 5 5 5\n", ""]
    news += [_line(2) + "sample-ready 2\n", ""]
    news += ["mem 2 5 5 5 5\n", "done 2\n"]
    did = []

    @contextlib.asynccontextmanager
    async def booted(_session):
        yield SimpleNamespace(ok=ok)

    async def ok(command):
        did.append(command.rpartition("/")[2])

    async def taken(_guest, _run):
        did.append("taken")

    async def new_lines(_guest, *, seen):
        return news.pop(0)

    async def nothing(*_args, **_options):
        return []

    monkeypatch.setattr(lane, "POLL_S", 0)
    monkeypatch.setattr(lane, "lane_guest", booted)
    monkeypatch.setattr(lane, "_take_away", taken)
    monkeypatch.setattr(lane, "_new_lines", new_lines)
    for name in ("forget_earlier_losses", "lock_prover_starts_on", "_start", "end_of_boot_faults"):
        monkeypatch.setattr(lane, name, nothing)
    boot = SimpleNamespace(session=None, out_dir=tmp_path)
    case = StabilityCase("kg54-64", 1, 2, "gcc", "ordinary")
    run = SimpleNamespace(case=case, report="", kernel_log="", boot=boot)
    assert asyncio.run(lane._run_and_check(run)) == []
    assert did == ["taken", "go-1", "taken", "go-2", "taken"]


@pytest.fixture
def booted(monkeypatch, tmp_path):
    """The stability lane without its guest: a boot has the faults and the loss a test sets."""
    from tests.e2e.cov import test_kmodcov_stability_e2e as lane

    said = SimpleNamespace(faults=[], lost=0, boots=[], options=[])

    @contextlib.contextmanager
    def lane_boot(request, case, scratch, stager, *, report, idle):
        said.boots.append(case.id)
        yield SimpleNamespace(
            checks=checks_of("CONFIG_PROC_SYSCTL=y\n", "5.4.302"),
            session=SimpleNamespace(scratch=scratch),
        )

    async def run_and_check(run):
        said.options.append(run.options)
        run.report = f"mem 50 {said.lost} 0 0 0\nmem {run.case.rounds} 0 0 0 0\n"
        return list(said.faults)

    async def detector_works(_boot):
        return []

    monkeypatch.setattr(lane, "lane_boot", lane_boot)
    monkeypatch.setattr(lane, "_run_and_check", run_and_check)
    monkeypatch.setattr(lane, "_leak_detector_faults", detector_works)
    monkeypatch.setattr(lane, "_count_faults", lambda run: [])
    said.lane = lane
    said.node = SimpleNamespace(stash=pytest.Stash())
    said.request = SimpleNamespace(node=said.node)
    said.scratch = SimpleNamespace(mktemp=lambda name: tmp_path / name)
    return said


def _run(booted, test: str, case: StabilityCase, *, control: int = 0) -> "dict[str, object]":
    """Run the lane's *test* on *case*, whose control boot lost *control*; return its record."""
    from tests.e2e.cov import _kmodcov_lane_records as records

    controls = {case.control: control}
    getattr(booted.lane, test)(case, booted.request, booted.scratch, None, controls)
    return booted.node.stash[records._FACTS]


ROUNDS_TEST = "test_every_round_counts_the_same_and_leaves_nothing_behind"
LEAK_TEST = "test_the_memory_check_finds_a_planted_leak"


def test_a_loss_over_the_limit_fails_the_boot_that_is_judged_for_it(booted):
    booted.lost = 300
    with pytest.raises(AssertionError, match="lost 300 KiB more"):
        _run(booted, ROUNDS_TEST, StabilityCase("kg313-64", 1, 700, "gcc", "memory"))
    with pytest.raises(AssertionError, match="lost 300 KiB more"):
        _run(booted, ROUNDS_TEST, StabilityCase("kg54-64", 1, 300, "gcc", "ordinary"))
    plain = StabilityCase("kg313-64-plain", 1, 300, "gcc", "ordinary")
    noted = _run(booted, ROUNDS_TEST, plain)
    assert noted["memory_judged"] is False
    assert noted["memory_control_kb"] is None
    # The ordinary boot of that guest measures it all the same, and keeps every other check.
    ordinary = StabilityCase("kg313-64", 1, 150, "gcc", "ordinary")
    noted = _run(booted, ROUNDS_TEST, ordinary, control=7)
    assert noted["memory_judged"] is False
    assert (noted["memory_growth_kb"], noted["memory_control_kb"]) == (300, 7)
    booted.faults = ["the lock prover turned itself off"]
    with pytest.raises(AssertionError, match=r"1 fault.*\n.*lock prover"):
        _run(booted, ROUNDS_TEST, ordinary)


def test_the_planted_leak_is_found_by_the_memory_check_and_by_nothing_else(booted):
    case = StabilityCase("kg2616-32", 1, 300, "gcc", "leaking", 4096)
    booted.lost = 1000
    assert _run(booted, LEAK_TEST, case)["memory_judged"] is True
    booted.faults = ["round 7 dump: demo_main.c:1 counts 2, not 1"]
    with pytest.raises(AssertionError, match="round 7"):
        _run(booted, LEAK_TEST, case)
    booted.faults, booted.lost = [], 256
    with pytest.raises(AssertionError, match="lost 4096 bytes, and the memory check is content"):
        _run(booted, LEAK_TEST, case)


@pytest.mark.parametrize(
    ("test", "case"),
    [
        (ROUNDS_TEST, StabilityCase("kg54-64", 1, 300, "gcc", "ordinary")),
        (LEAK_TEST, StabilityCase("kg2616-32", 1, 300, "gcc", "leaking", 4096)),
    ],
    ids=["rounds", "leak"],
)
def test_the_control_boot_is_under_the_limit_of_the_test_that_needs_it(booted, test, case):
    """pytest's limit here leaves out what fixtures do, so the test itself must boot it."""
    booted.faults = ["round 7 dump: demo_main.c:1 counts 2, not 1"]
    with pytest.raises(AssertionError, match=f"^{case.control.id}"):
        getattr(booted.lane, test)(case, booted.request, booted.scratch, None, {})
    assert booted.boots == [case.control.id]


def test_a_control_boot_runs_once_for_equal_boots_and_as_they_do(booted):
    kept: dict = {}

    def loss(case: StabilityCase) -> "int | None":
        return booted.lane._control_loss(case, booted.request, booted.scratch, None, kept)

    booted.lost = 11
    first = StabilityCase("kg313-64", 1, 150, "gcc", "ordinary")
    assert loss(first) == loss(StabilityCase("kg313-64", 2, 150, "gcc", "ordinary")) == 11
    booted.lost = 22
    memory = StabilityCase("kg313-64", 1, 700, "gcc", "memory")
    assert (loss(memory), loss(first)) == (22, 11)
    assert booted.boots == ["kg313-64/control", "kg313-64/memory-control"]
    assert ["prove-locking=off" in o for o in booted.options] == [False, True]
    assert all("idle" in o for o in booted.options)
    assert loss(StabilityCase("kg313-64", 1, 20, "gcc", "ordinary")) is None


def test_a_control_boot_that_failed_serves_no_later_boot(booted):
    kept: dict = {}
    case = StabilityCase("kg54-64", 1, 300, "gcc", "ordinary")
    booted.faults = ["the kernel carries the forced-module taint"]
    for why in ("forced-module", "did not finish"):
        with pytest.raises(AssertionError, match=why):
            booted.lane._control_loss(case, booted.request, booted.scratch, None, kept)
    assert booted.boots == ["kg54-64/control"]


def _in_the_library(command: str, root: Path) -> str:
    """Run *command* with the guest scripts' shared library sourced; return what it says."""
    done = subprocess.run(
        ["sh", "-c", f'. "{rounds.SCRIPTS[0]}"\n{command}'],
        env={"PATH": os.environ["PATH"], "KMODCOV_ROOT": str(root)},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return done.stdout


@pytest.mark.parametrize(
    ("readings", "seen"),
    [
        ("41.50 41.50", "41.50"),
        ("41.51 41.52 41.53 41.54", "41.51"),
        ("9..00 10.00 10.01", "10.00"),
        ("10.00 20.01 20.02", "20.01"),
        ("9.10 9.20 9.21", "9.20"),
        ("9.19 9.10", "9.19"),
    ],
    ids=[
        "still",
        "never-twice-the-same",
        "torn-between-9.99-and-10.00",
        "torn-between-19.99-and-20.00",
        "torn-between-9.19-and-9.20",
        "the-second-one-torn",
    ],
)
def test_a_clock_that_goes_on_while_it_is_read_gives_no_mixed_time(tmp_path, readings, seen):
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/uptime").write_text("")
    # A file cannot change between two bytes of one `read` on request, so `read` is replaced.
    command = f"""
READINGS='{readings} '
read() {{ up=${{READINGS%% *}} READINGS=${{READINGS#* }}; }}
uptime"""
    assert _in_the_library(command, tmp_path).strip() == seen


def test_the_free_memory_is_taken_in_one_read(tmp_path):
    (tmp_path / "proc/sys/vm").mkdir(parents=True)
    (tmp_path / "proc/zoneinfo").write_text("")
    (tmp_path / "proc/meminfo").write_text("MemFree: 13999 kB\nBuffers: 1 kB\nCached: 2 kB\n")
    # What one read by a process gets; the shell's own, a byte at a time, gets the file above.
    command = """
sync() { :; }
cat() { echo "MemFree: 12999 kB"; echo "Buffers: 1 kB"; echo "Cached: 2 kB"; }
memory"""
    assert _in_the_library(command, tmp_path).split() == ["12999", "1", "2", "0"]
