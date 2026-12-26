"""The stability lane's guest script and the reading of its report, with no guest.

The script runs under this machine's ``sh`` against a directory that stands in for ``/``,
with stand-ins for the commands that would touch a kernel. No module is loaded here.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests._fixtures.kmodcov_kernel_log import checkpoint_faults
from tests.e2e.cov import _kmodcov_rounds as rounds
from tests.e2e.cov._kmodcov_rounds import judge_progress, parse_progress, rounds_that_differ

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

FILES = ("demo_main", "demo_parse", "demo_policy", "demo2_main")

_STUBS = {
    # A module file's name is its module's; loading the library starts a round.
    "insmod": """
name=${1##*/}; name=${name%.ko}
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
    "write-counters": """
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
    for d in (bin_dir, out, root / "proc", root / "dev", root / "var"):
        d.mkdir(parents=True)
    for m in ("otto_kmod_demo", "otto_kmod_demo2"):
        (root / "sys" / "module" / m / "parameters").mkdir(parents=True)
        (root / "sys" / "module" / m / "kmodcov").mkdir()
    for name in ("proc/modules", "dev/kmsg", "loads"):
        (root / name).write_text("")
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
                **dict.fromkeys(("FAIL_LOAD", "STUCK", "DIFFER_AT", "LOST_AT"), ""),
                **env,
            },
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.stderr == "", done.stderr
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


def test_the_kernel_log_holds_three_checkpoints_a_round_and_the_last_unload(guest):
    _, out = guest(3)
    log = (out / "kernel.log").read_text()
    assert checkpoint_faults(log, 9) == []
    assert log.count("otto_kmodcov: loaded") == 3
    assert log.rstrip().endswith("CHECKPOINT 9")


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


def _line(n: int, *, digest: str = "a", modules: int = 0, rc: int = 0) -> str:
    return f"round {n} dump={digest} reset-dump=b unload=c modules={modules} rc={rc}\n"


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
    for expected in rounds.ROUND_EXPECTED.values():
        assert {name for name, _ in expected} == {"demo_main.c", "demo_policy.c", "demo2_main.c"}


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
