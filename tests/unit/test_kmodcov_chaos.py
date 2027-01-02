"""The chaos lane's guest script and the judging of what it saw, with no guest."""

import os
import re
import subprocess
from collections import Counter

import pytest

from tests._fixtures.kmodcov_kernel_log import checkpoint_faults
from tests._fixtures.kmodcov_routes import INJECTION_METHODS, ROUTES, SCENARIOS, chaos_guests
from tests.e2e.cov import _kmodcov_alloc_judge as alloc_judge
from tests.e2e.cov import _kmodcov_chaos_judge as judge
from tests.e2e.cov._kmodcov_chaos_judge import event_faults, parse_events, vacuous
from tests.e2e.cov._kmodcov_lanes import CEILINGS, EPOCHS, load_budget
from tests.e2e.cov._kmodcov_override import sites
from tests.e2e.cov._kmodcov_rounds import CHAOS_SCRIPTS, DEMO2_EXIT, EXIT_LINE, INIT_LINE

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

A, B, C = "a" * 32, "b" * 32, "c" * 32
OLD, NEW = "2.6.16.62", "5.4.302"

SCRIPTED = [s for s in SCENARIOS if s != "allocation-failure"]

_STUBS = {
    "insmod": """
name=${1##*/}; name=${name%.ko}
if grep -q "^$name " "$KMODCOV_ROOT/proc/modules"; then
    echo "insmod: can't insert '$1': File exists" >&2; exit 1
fi
case " $* " in *" fail_nth=1 "* | *" fail_nth=2 "*)
    echo "demo: fail_nth left 0" >> "$KMODCOV_ROOT/dev/kmsg"
    echo "insmod: can't insert '$1': Cannot allocate memory" >&2; exit 1 ;;
*" fail_nth="*) echo "demo: fail_nth left 1" >> "$KMODCOV_ROOT/dev/kmsg" ;;
esac
[ "$name" = "$REFUSED" ] && { echo "insmod: can't insert '$1': Weird thing" >&2; exit 1; }
echo "$name 1 0" >> "$KMODCOV_ROOT/proc/modules"
exit 0
""",
    "rmmod": """
sed -i "/^$1 /d" "$KMODCOV_ROOT/proc/modules"
""",
    # The guest's clock stands still but for this: a second goes by with each read of the log.
    "dmesg": """
cat "$KMODCOV_ROOT/dev/kmsg"
: > "$KMODCOV_ROOT/dev/kmsg"
read -r up idle < "$KMODCOV_ROOT/proc/uptime"
echo "$((${up%.*} + 1)).${up#*.} $idle" > "$KMODCOV_ROOT/proc/uptime.new"
mv "$KMODCOV_ROOT/proc/uptime.new" "$KMODCOV_ROOT/proc/uptime"
""",
    # A plain file cannot act on a write to `dump`: the counter files appear when the
    # script makes the directory it moves them to.
    "mkdir": """
case $OWN_FILES$2 in
    /*/kept/*) for f in 1 2 3 4; do echo "$2" > "$KMODCOV_ROOT/var/$f.gcda"; done ;;
esac
exec /bin/mkdir "$@"
""",
    "sleep": "exec /bin/sleep 0.1",
    "mount": "",
    "umount": "",
    "df": "echo kmodcov-cov 256 256 0 100% /var/cov",
    # The filler's disk is this machine's: it gets nothing.
    "cat": """
[ "$1" = /dev/zero ] || exec /bin/cat "$@"
""",
}

ALLOC = """LOAD_METHODS='sweep module'
DUMP_METHODS='sweep filter'
SLAB_ONLY=''
SPARE=''
LOAD_SWEEP_MAX=9
DUMP_SWEEP_MAX=9
ATTEMPTS=2
"""
ALLOC_FILES = {
    "sys/kernel/debug/failslab/probability": "0\n",
    "sys/kernel/debug/fail_page_alloc/probability": "0\n",
    "sys/kernel/debug/failslab/task-filter": "N\n",
    "proc/self/make-it-fail": "0\n",
    "proc/self/fail-nth": "0\n",
    "proc/sys/vm/oom_kill_allocating_task": "0\n",
}


@pytest.fixture
def guest(tmp_path):
    """Run one scenario; answer the exit status, the events and the script's directory."""
    root, bin_dir, out = tmp_path / "root", tmp_path / "bin", tmp_path / "out"
    for d in (bin_dir, out, root / "proc", root / "dev", root / "var"):
        d.mkdir(parents=True)
    for m in ("otto_kmod_demo", "otto_kmod_demo2"):
        (root / "sys" / "module" / m / "parameters").mkdir(parents=True)
        (root / "sys" / "module" / m / "kmodcov").mkdir()
    for name in ("proc/modules", "dev/kmsg"):
        (root / name).write_text("")
    (root / "proc/uptime").write_text("41.50 80.00\n")
    (root / "proc/version").write_text(f"Linux version {NEW} (gcc)\n")
    for name, text in ALLOC_FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    (out / "alloc").write_text(ALLOC)
    (out / "sites").write_text("")
    for name, body in _STUBS.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}")
        (bin_dir / name).chmod(0o755)
    (out / "files").write_text("".join(f"{root}/var/{f}.gcda\n" for f in (1, 2, 3, 4)))
    (out / "commands").write_text("otto_kmod_demo limit 3\notto_kmod_demo2 tick 5\n")

    def run(scenario: str, epochs: int, *, loads="", script=CHAOS_SCRIPTS[-1], **env: str):
        (out / "events").unlink(missing_ok=True)
        (root / "proc/modules").write_text("")
        done = subprocess.run(
            ["sh", str(script), scenario, str(epochs), str(out), str(loads)],
            env={
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "KMODCOV_ROOT": str(root),
                "REFUSED": "",
                "OWN_FILES": "",
                **env,
            },
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return done.returncode, parse_events((out / "events").read_text()), out

    return run


@pytest.mark.parametrize("scenario", ["writers", "two-consumers", "unload-races"])
def test_the_script_reports_every_operation_in_a_form_the_judge_reads(guest, scenario):
    rc, events, out = guest(scenario, 2)
    assert rc == 0
    assert events.stray == []
    assert events.epochs == [1, 2]
    assert (events.end or "").startswith("done 2 ")
    assert event_faults(events, scenario, NEW) == []
    assert checkpoint_faults((out / "kernel.log").read_text(), events.checkpoints) == []
    others = {op.actor for op in events.ops} - {"main"}
    assert (
        others
        == {
            "writers": {"w1", "w2", "w3", "w4"},
            "two-consumers": {"other", "pair"},
            "unload-races": {"d1", "d2", "l1", "l2"},
        }[scenario]
    )
    counts = judge.expected_counts(events)
    assert None not in counts.values()
    for kept in counts:
        numbers = sorted(p.name for p in (out / "kept" / str(kept.epoch) / kept.place).iterdir())
        both = kept.place in {"settled", "unloaded"}
        assert numbers == (list("1234") if both else list("4" if "load" in kept.place else "123"))


@pytest.mark.parametrize("scenario", SCRIPTED)
def test_the_script_sets_files_aside_wherever_the_judge_owes_them(guest, scenario):
    rc, events, _ = guest(scenario, 2)
    assert rc == 0, events.end
    assert events.stray == []
    owed = judge.places_owed(events, scenario, 2)
    assert judge.missing_work(events, owed) == []
    assert None not in judge.expected_counts(events).values()


def test_the_allocation_script_does_the_work_its_judge_owes(guest, monkeypatch):
    """In the stand-in a load ends its sweep at 3, a dump at once: no count ever goes down."""
    monkeypatch.setattr(alloc_judge, "ATTEMPTS", 2)
    rc, events, out = guest("allocation-failure", 1)
    assert rc == 0, events.end
    assert events.stray == []
    assert _alloc_work(events, out) == []
    swept = [(e.which, e.last, e.left) for e in events.items if isinstance(e, judge.Swept)]
    assert swept == [("load", 3, 1), ("fresh", 1, 1), ("seeded", 1, 1)]
    copied = [e.place for e in events.items if isinstance(e, judge.Kept) and not e.moved]
    assert copied == ["sweep-seeded-start", "sweep-seeded-1", "filter-dump-2"]


def _alloc_work(events, out) -> "list[str]":
    kept = alloc_judge.kept_files(out / "kept/1")
    return alloc_judge.work_faults(events, INJECTION_METHODS["kg54-64"], sites("gcc"), kept)[0]


FAKE_LIBRARY = """
# Each dump and unload writes the files anew; the first two dumps of a sweep lose an allocation.
WROTE=100
write_files() {
    WROTE=$((WROTE + 1))
    for file in "$F1" "$F2" "$F3"; do mkdir -p "${file%/*}"; echo "$WROTE" > "$file"; done
}
write_control() { [ "$2" != dump ] || write_files; }
rmmod() { command rmmod "$1"; [ "$1" != "$DEMO" ] || write_files; }
sweep_dump() {
    if [ $N -lt 3 ]; then
        echo 0 > "$OUT/left"; echo "sh: write error: Cannot allocate memory" >&2; return 1
    fi
    write_files
    echo $((N - 2)) > "$OUT/left"
}
filter_dump() { write_files; }
"""


@pytest.mark.parametrize(
    ("line", "instead", "due"),
    [
        ("", "", None),
        # The seeded sweep's plain dump first, and the copy of it.
        ("    copy sweep-seeded-start demo\n", "", "sweep-seeded-start"),
        (
            "load_consumer $DEMO\n    must main dump-demo write_control $DEMO dump\n    copy",
            "load_consumer $DEMO\n    write_files\n    copy",
            "main's dump-demo",
        ),
        # The fresh sweep's files taken away, its load and its unload in each turn.
        (
            'fail_dump sweep "sweep-fresh-$N" keep',
            'fail_dump sweep "sweep-fresh-$N" copy',
            "sweep-fresh-1",
        ),
        (
            'keep "sweep-fresh-$N-unloaded" demo',
            'keep "sweep-fresh-$N-unloaded" demo; write_files',
            "a dump over no file",
        ),
        (
            "copy sweep-seeded-start demo\n",
            "copy sweep-seeded-start demo; write_files\n",
            "the file of sweep-seeded-start",
        ),
        (
            'fail_dump sweep "sweep-seeded-$N" copy',
            'fail_dump sweep "sweep-seeded-$N" keep',
            "sweep-seeded-1",
        ),
    ],
    ids=[
        "as-it-is",
        "no-copy",
        "no-first-dump",
        "copied-fresh",
        "fresh-over-files",
        "seeded-over-others",
        "moved-seeded",
    ],
)
def test_each_sweep_goes_through_several_counts_from_its_own_state(
    guest, tmp_path, monkeypatch, line, instead, due
):
    monkeypatch.setattr(alloc_judge, "ATTEMPTS", 2)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for script in CHAOS_SCRIPTS:
        text = script.read_text()
        if script.name == "kmodcov_alloc.sh":
            assert not line or text.count(line) == 1
            text = text.replace(line, instead) + FAKE_LIBRARY
        (scripts / script.name).write_text(text)
    script = scripts / CHAOS_SCRIPTS[-1].name
    rc, events, out = guest("allocation-failure", 1, script=script, OWN_FILES="yes")
    faults = _alloc_work(events, out)
    if due is not None:
        assert due in faults[0]
        return
    assert (rc, faults) == (0, []), events.end
    swept = [(e.which, e.last, e.left) for e in events.items if isinstance(e, judge.Swept)]
    assert swept == [("load", 3, 1), ("fresh", 3, 1), ("seeded", 3, 1)]
    turns = " ".join(f"{o.actor}:{o.operation}" for o in events.ops)
    fresh = "main:load-demo main:exercise-demo sweep:dump-demo main:dump-demo main:unload-demo"
    seeded = "main:exercise-demo sweep:dump-demo main:dump-demo"
    assert f"main:load-lib {' '.join([fresh] * 3)} main:unload-lib" in turns
    assert f"main:load-demo main:dump-demo {' '.join([seeded] * 3)} main:unload-demo" in turns


def test_a_refused_load_must_leave_no_counter_file(guest, tmp_path):
    """One left there would be added to the next load's counts."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for script in CHAOS_SCRIPTS:
        text = script.read_text()
        if script.name == "kmodcov_alloc.sh":
            text += FAKE_LIBRARY + 'sweep_load() { write_files; echo "Out of memory" >&2; }\n'
        (scripts / script.name).write_text(text)
    rc, events, _ = guest("allocation-failure", 1, script=scripts / CHAOS_SCRIPTS[-1].name)
    assert rc == 1
    assert "the refused load left a counter file" in events.end


@pytest.mark.parametrize("left", ["", "x"])
def test_a_count_that_cannot_be_read_stops_the_run(tmp_path, left):
    """It once passed for 0, and nobody would know whether that allocation was reached."""
    ask = f"N=5\ndie() {{ echo \"stopped $*\"; exit 1; }}\nswept fresh '{left}' 9; echo went on"
    done = _script_run(tmp_path, "swept", ask=ask, script=CHAOS_SCRIPTS[1])
    assert done.stdout == f"stopped the fresh sweep cannot read what was left of 5: '{left}'\n"


def test_a_load_the_kernel_refuses_ends_the_run_and_is_named(guest):
    rc, events, _ = guest("writers", 2, REFUSED="otto_kmod_demo2")
    assert rc == 1
    assert (events.end or "").startswith("stopped 1 load-demo2 unknown:")
    text = f"{events.end}\n"
    assert "where 2 epochs were asked" in (judge.judge_running(text, 0, 1, 2) or "")


def test_a_scenario_the_script_does_not_know_is_no_pass(guest):
    rc, events, _ = guest("wirters", 1)
    assert rc == 1
    assert "no scenario" in (events.end or "")


LOADS_NEEDED = {"two-consumers": 1 + 4 + 5, "unload-races": 3 + 2}
"""Module loads an epoch makes that meets each fault at once; three where it loads once. The
script asks for two before it makes one, since a failed one counts twice."""


@pytest.mark.parametrize("compiler", ROUTES)
@pytest.mark.parametrize("guest_id", CEILINGS)
def test_every_scenario_can_do_its_work_within_the_loads_the_script_enforces(guest_id, compiler):
    budget = load_budget(guest_id)
    assert budget == 3 * CEILINGS[guest_id].rounds - 1
    assert set(EPOCHS) == set(SCENARIOS)
    for scenario, epochs in EPOCHS.items():
        if scenario != "allocation-failure":
            assert LOADS_NEEDED.get(scenario, 3) + 1 <= budget // epochs, scenario
    if guest_id in chaos_guests("allocation-failure"):
        needed = alloc_judge.loads_at_most(INJECTION_METHODS[guest_id], sites(compiler))
        assert needed + 1 <= budget


def test_a_library_with_more_call_sites_needs_more_loads():
    """Each is a load that fails, counted twice, and one that must succeed after it."""
    methods = INJECTION_METHODS["kg2616-64"]
    more = len(sites("clang21").registration) - len(sites("gcc").registration)
    assert more > 0
    assert alloc_judge.loads_at_most(methods, sites("clang21")) == (
        alloc_judge.loads_at_most(methods, sites("gcc")) + 3 * more
    )


def test_a_guest_without_a_ceiling_has_no_budget():
    assert load_budget("kg2616-32") is None


def _loads(events) -> int:
    refused = {"EEXIST", "EBUSY"}
    ops = [o for o in events.ops if o.operation.startswith("load-") and o.result not in refused]
    return sum(1 if o.ok else 2 for o in ops)


@pytest.mark.parametrize(
    ("scenario", "budget", "why"),
    [
        ("writers", 3, "load-demo2"),
        ("two-consumers", 4, "never met"),
        ("two-consumers", 5, None),
        ("unload-races", 4, None),
        ("allocation-failure", 9, "load-demo"),
    ],
)
def test_the_script_stops_before_it_makes_more_loads_than_it_may(guest, scenario, budget, why):
    """In the stand-in the clock stands still, so a race may never be met: then it says so."""
    rc, events, _ = guest(scenario, 1, loads=budget)
    assert _loads(events) <= budget
    said = "the loads of this epoch are used up"
    if why is None:
        assert rc == 0 or said in events.end
    else:
        assert rc == 1
        assert f"{said}: " in events.end
        assert why in events.end


def test_the_loads_are_shared_out_among_the_epochs(guest):
    rc, events, _ = guest("writers", 2, loads=9)  # four each: one short of what it asks for
    assert rc == 0
    assert events.epochs == [1, 2]
    rc, events, _ = guest("writers", 3, loads=9)
    assert rc == 1
    assert events.epochs == [1]


def _op(operation: str, start: int, end: int, *, actor="main", result="ok", epoch=1) -> str:
    return f"op {epoch} {actor} {operation} {start} {end} {result}\n"


def _begun(operation: str, start: int, end: int, *, actor="l1", result="ok", epoch=1) -> str:
    line = _op(operation, start, end, actor=actor, result=result, epoch=epoch)
    return f"begin {epoch} {actor} {operation}\n{line}"


def _units(*errnos: str, before=A, after=A, size="900", epoch=1) -> str:
    return "".join(
        f"unit {epoch} {n} {before} {after} {size} {e}\n" for n, e in enumerate(errnos, start=1)
    )


def test_an_error_the_scenario_does_not_cause_is_a_fault():
    text = _op("dump-demo", 0, 10, result="ENODEV", actor="d1")
    assert event_faults(parse_events(text), "unload-races", NEW) == []
    (fault,) = event_faults(parse_events(text), "writers", NEW)
    assert "d1's dump-demo ended with ENODEV" in fault
    exercise = _op("exercise-demo", 0, 10, result="ENOENT")
    assert event_faults(parse_events(exercise), "unload-races", NEW)


def test_a_line_of_no_known_form_is_a_fault():
    events = parse_events("op 1 main dump-demo 0 x ok\n" + _op("dump-demo", 0, 1))
    assert len(events.ops) == 1
    assert event_faults(events, "writers", NEW) == [
        "the script reported 'op 1 main dump-demo 0 x ok'"
    ]


def test_a_dump_returns_its_first_failed_units_error():
    good = _op("dump-demo", 0, 10, result="ENOSPC") + _units("-", "28", "28", after=B)
    assert event_faults(parse_events(good), "full", NEW) == []
    lied = _op("dump-demo", 0, 10) + _units("-", "28", "-")
    (fault,) = event_faults(parse_events(lied), "full", NEW)
    assert "ended with ok, where its first failed unit says ENOSPC" in fault


def test_a_file_changed_on_a_read_only_disk_is_a_fault():
    text = _op("dump-demo", 0, 10, result="EROFS") + _units("30", "30", "30", after=B)
    assert len(event_faults(parse_events(text), "read-only", NEW)) == 3


def test_a_failed_write_that_left_a_whole_new_file_is_a_fault():
    text = RECOVERED + _op("dump-demo", 20, 30, result="ENOSPC") + _units("28", "-", "-", after=B)
    (fault,) = event_faults(parse_events(text), "full", NEW)
    assert "unit 1 failed and yet left a whole new file" in fault


def test_contention_that_never_overlapped_proves_nothing():
    apart = _op("dump-demo", 0, 10) + _op("dump-demo", 10, 20, actor="w1")
    assert vacuous(parse_events(apart), "writers", NEW)
    beside = _op("dump-demo", 0, 10) + _op("reset-demo", 9, 20, actor="w1")
    assert vacuous(parse_events(beside), "writers", NEW) == []
    # The second epoch has to meet its fault too.
    later = _op("dump-demo", 30, 40, epoch=2)
    (fault,) = vacuous(parse_events(beside + later), "writers", NEW)
    assert fault.startswith("epoch 2")


def test_each_unload_race_is_owed():
    dump = _op("dump-demo", 0, 10, actor="d1") + _op("unload-demo", 5, 20)
    (fault,) = vacuous(parse_events(dump), "unload-races", NEW)
    assert "a load during the unload" in fault
    load = "begin 1 main unload-demo2\n" + _begun("load-demo2", 25, 30, result="EEXIST")
    load += _op("unload-demo2", 24, 40)
    assert vacuous(parse_events(dump + load), "unload-races", NEW) == []


@pytest.mark.parametrize(
    ("first", "second", "met"),
    [
        ((10, 30), (20, 20), True),
        ((10, 20), (15, 30), True),
        ((10, 20), (20, 30), False),
        ((20, 20), (20, 20), False),
        ((20, 20), (20, 30), False),
    ],
)
def test_two_operations_overlap_only_when_the_clock_can_tell(first, second, met):
    (a, b) = parse_events(_op("dump-demo", *first) + _op("reset-demo", *second)).ops
    assert a.overlaps(b) is met
    assert b.overlaps(a) is met


RACED_LOAD = "begin 1 main unload-demo2\n" + _begun("load-demo2", 25, 30, result="EEXIST")
RACED_LOAD += _op("unload-demo2", 24, 40)


@pytest.mark.parametrize(
    ("answer", "release", "raced"),
    [
        ("ENODEV", NEW, True),
        ("ENODEV", OLD, True),
        ("EINVAL", OLD, True),
        ("EINVAL", "2.6.22", True),
        ("EINVAL", "2.6.23", False),
        ("EINVAL", "2.6.25.20", False),
        ("EINVAL", "3.13.11", False),
        ("EINVAL", NEW, False),
        ("ENOENT", OLD, False),
    ],
)
def test_an_answer_only_a_race_can_give_proves_it_where_the_clock_cannot(
    tmp_path, answer, release, raced
):
    """And an old kernel's answer proves nothing on a newer one, where it is a fault."""
    text = _op("dump-demo", 10, 10, actor="d1", result=answer) + _op("unload-demo", 10, 10)
    events = parse_events(text + RACED_LOAD)
    assert (vacuous(events, "unload-races", release) == []) is raced
    if answer == "EINVAL":
        assert (event_faults(parse_events(text), "unload-races", release) == []) is raced
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/version").write_text(f"Linux version {release} (someone@there) (gcc)\n")
    (tmp_path / "events").write_text(text)
    assert _script_says(tmp_path, "a_dump_raced", "open_can_be_invalid") is raced


@pytest.mark.parametrize(
    ("result", "raced"), [("ok", True), ("ENODEV", True), ("ENOENT", False), ("EACCES", False)]
)
def test_a_dump_that_found_no_file_to_open_raced_nothing(tmp_path, result, raced):
    """By the clock it ran beside the unload, but the library never saw it."""
    text = _op("dump-demo", 0, 20, actor="d1", result=result) + _op("unload-demo", 10, 30)
    assert (vacuous(parse_events(text + RACED_LOAD), "unload-races", NEW) == []) is raced
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/version").write_text(f"Linux version {NEW} (someone@there) (gcc)\n")
    (tmp_path / "events").write_text(text)
    assert _script_says(tmp_path, "a_dump_raced", "open_can_be_invalid") is raced


BACK = _begun("load-demo2", 20, 30, actor="l2")
LATER = _begun("load-demo2", 50, 60, actor="l2")
L2_BEGINS = "begin 1 l2 load-demo2\n"
L2_LOADED = _op("load-demo2", 20, 20, actor="l2")
REFUSED_BESIDE = _begun("load-demo2", 20, 20, result="EEXIST")


@pytest.mark.parametrize(
    ("lines", "raced"),
    [
        # All in one step of the clock: only the order of the lines tells these apart.
        (["U", REFUSED_BESIDE, "u", BACK], True),
        ([REFUSED_BESIDE, "U", "u", BACK], False),
        (
            [
                "begin 1 l1 load-demo2\n",
                "U",
                _op("load-demo2", 20, 20, actor="l1", result="EEXIST"),
                "u",
                BACK,
            ],
            False,
        ),
        # It was over only when the module may have been back.
        (
            [
                "U",
                "u",
                "begin 1 l1 load-demo2\n",
                BACK,
                _op("load-demo2", 20, 20, actor="l1", result="EEXIST"),
            ],
            False,
        ),
        # The module never came back, so nothing says which one the load found.
        (["U", REFUSED_BESIDE, "u"], False),
        # The clock can tell: it began while the unload was under way.
        (["V", _begun("load-demo2", 25, 45, result="EEXIST"), "v"], True),
        # The clock can tell, and it found the module before the unload began.
        ([_begun("load-demo2", 5, 25, result="EEXIST"), "V", "v", LATER], False),
        # One that brought the module back was waiting during the unload.
        (["V", _begun("load-demo2", 25, 45), "v"], True),
        # In one step of the clock: it began first, and could succeed only once the unload
        # had taken the module away.
        ([L2_BEGINS, "U", "u", L2_LOADED], True),
        ([L2_BEGINS, "U", L2_LOADED, "u"], True),
        # The clock says that the unload began only after it.
        ([L2_BEGINS, "U", _op("unload-demo2", 30, 30), L2_LOADED], False),
        # It succeeded before the unload began, or began when the unload may have been over.
        ([L2_BEGINS, L2_LOADED, "U", "u"], False),
        (["U", L2_BEGINS, "u", L2_LOADED], False),
        # It began first and failed, which says nothing of when.
        ([L2_BEGINS, "U", "u", _op("load-demo2", 20, 20, actor="l2", result="ENOENT")], False),
        # The unload was over when it began, by the lines and by the clock, or by either.
        (
            [
                "U",
                _op("unload-demo2", 10, 20),
                _begun("load-demo2", 30, 30, result="EEXIST"),
                LATER,
            ],
            False,
        ),
        (["U", "u", REFUSED_BESIDE, LATER], False),
        (["U", _begun("load-demo2", 30, 30, result="EEXIST"), "u", LATER], False),
        # No line says when it began.
        (["U", _op("load-demo2", 20, 20, actor="l1", result="EEXIST"), "u", BACK], False),
    ],
    ids=[
        "began-after-the-unload",
        "over-before-the-unload",
        "began-before-the-unload",
        "over-after-it-was-back",
        "never-back",
        "beside-by-the-clock",
        "beside-but-began-before",
        "waited-and-succeeded",
        "around-the-unload",
        "around-its-start",
        "around-it-but-not-by-the-clock",
        "succeeded-before-it",
        "began-in-it-and-succeeded",
        "around-it-and-failed",
        "began-after-it-all",
        "began-after-by-the-lines",
        "began-after-by-the-clock",
        "no-begin-line",
    ],
)
def test_the_script_and_the_judge_agree_on_a_load_during_an_unload(tmp_path, lines, raced):
    names = {
        "U": "begin 1 main unload-demo2\n",
        "u": _op("unload-demo2", 20, 20),
        "V": "begin 1 main unload-demo2\n",
        "v": _op("unload-demo2", 20, 40),
    }
    text = "".join(names.get(line, line) for line in lines)
    dump = _op("dump-demo", 0, 10, actor="d1") + _op("unload-demo", 5, 20)
    faults = vacuous(parse_events(dump + text), "unload-races", NEW)
    assert faults == ([] if raced else ["epoch 1: there was not a load during the unload"])
    (tmp_path / "events").write_text(text)
    assert _script_says(tmp_path, "a_load_raced") is raced


A_LOAD, PAIR_LOAD = "begin 1 main load-demo\n", "begin 1 pair load-demo2\n"


@pytest.mark.parametrize(
    ("lines", "met"),
    [
        ([PAIR_LOAD, A_LOAD, _op("load-demo2", 5, 5, actor="pair"), _op("load-demo", 5, 5)], True),
        ([PAIR_LOAD, _op("load-demo2", 5, 5, actor="pair"), A_LOAD, _op("load-demo", 5, 5)], False),
        ([A_LOAD, _op("load-demo", 5, 5), PAIR_LOAD, _op("load-demo2", 5, 5, actor="pair")], False),
        # The lines were written late: the clock says that one was over.
        ([PAIR_LOAD, A_LOAD, _op("load-demo2", 5, 5, actor="pair"), _op("load-demo", 6, 9)], False),
        # One of them failed, and the next pair met or did not.
        (
            [
                PAIR_LOAD,
                A_LOAD,
                _op("load-demo2", 5, 9, actor="pair", result="ENOMEM"),
                _op("load-demo", 5, 9),
            ],
            False,
        ),
        (
            [
                PAIR_LOAD,
                A_LOAD,
                _op("load-demo2", 5, 9, actor="pair"),
                _op("load-demo", 5, 9),
                PAIR_LOAD,
                _op("load-demo2", 15, 15, actor="pair"),
                A_LOAD,
                _op("load-demo", 16, 16),
            ],
            True,
        ),
        # Nobody said when they began.
        ([_op("load-demo2", 5, 9, actor="pair"), _op("load-demo", 5, 9)], False),
    ],
    ids=[
        "met",
        "one-then-the-other",
        "the-other-then-one",
        "late-lines",
        "one-failed",
        "an-earlier-pair",
        "no-begin-lines",
    ],
)
def test_the_two_first_loads_must_have_met(tmp_path, lines, met):
    """The reload beside a dump, later in the epoch, says nothing about them."""
    text = "".join(lines)
    later = _op("dump-demo", 20, 40) + _op("load-demo2", 25, 30, actor="other")
    faults = vacuous(parse_events(text + later), "two-consumers", NEW)
    owed = ["epoch 1: the two consumers were never loaded at the same moment"]
    assert faults == ([] if met else owed)
    (tmp_path / "events").write_text(text)
    assert _script_says(tmp_path, "the_loads_met") is met


@pytest.mark.parametrize(("met_at", "tries"), [(1, 1), (3, 3), (8, 8), (99, 8)])
def test_the_loads_are_repeated_until_they_met(tmp_path, met_at, tries):
    stand_ins = f"""
DEMO=demo DEMO2=demo2 asked=0
op() {{ echo "$1 $2" >> "$OUT/said"; }}
must() {{ op "$@"; }}
afford() {{ :; }}
loaded() {{ echo 3; }}
die() {{ echo "died $*" >> "$OUT/said"; exit 1; }}
the_loads_met() {{ asked=$((asked + 1)); [ $asked -ge {met_at} ]; }}
race() {{ :; }}
settle() {{ :; }}
"""
    done = _script_run(tmp_path, "epoch_two_consumers", ask=f"{stand_ins}\nepoch_two_consumers")
    assert (done.returncode, done.stderr) == (0, "")
    said = Counter((tmp_path / "said").read_text().splitlines())
    assert said == Counter(
        {
            "main load-lib": 1,
            "pair load-demo2": tries,
            "main load-demo": tries,
            "main unload-demo2": tries - 1,
            "main unload-demo": tries - 1,
        }
    )


@pytest.mark.parametrize(("raced_at", "tries"), [(1, 1), (12, 12), (99, 30)])
def test_the_unloads_are_repeated_until_a_load_raced_one(tmp_path, raced_at, tries):
    stand_ins = f"""
DEMO=demo DEMO2=demo2 LIB=lib asked=0
op() {{ echo "$1 $2" >> "$OUT/said"; }}
must() {{ op "$@"; }}
afford() {{ :; }}
die() {{ echo "died $*" >> "$OUT/said"; exit 1; }}
a_dump_raced() {{ :; }}
a_load_raced() {{ asked=$((asked + 1)); [ $asked -ge {raced_at} ]; }}
load_everything() {{ :; }}
exercise_both() {{ :; }}
contend() {{ :; }}
quiet() {{ :; }}
present() {{ :; }}
keep() {{ :; }}
sleep() {{ :; }}
"""
    done = _script_run(tmp_path, "epoch_unload_races", ask=f"{stand_ins}\nepoch_unload_races")
    assert (done.returncode, done.stderr) == (0, "")
    said = Counter((tmp_path / "said").read_text().splitlines())
    # The last one ends the epoch, with nothing beside it.
    assert said == Counter(
        {"main unload-demo": 1, "main unload-demo2": tries + 1, "main unload-lib": 1}
    )


def test_the_reloads_stop_when_the_loads_are_used_up(tmp_path):
    ask = "op() { echo $2; }\nMAY_LOAD=2 DEMO2=demo2\n"
    ask += "for turn in 1 2 3 4; do reload_turn other $turn; done; true"
    said = _script_run(tmp_path, "reload_turn", ask=ask).stdout.split()
    assert said.count("load-demo2") == said.count("unload-demo2") == 2


def test_the_script_counts_the_loads_the_kernel_carried_out(tmp_path):
    text = _op("load-lib", 0, 1) + _op("load-demo", 0, 1, result="ENOMEM")
    text += _op("load-demo2", 0, 1, actor="l1", result="EEXIST") + _op("load-lib", 0, 1, epoch=2)
    text += _op("load-demo2", 0, 1, actor="l1", result="EBUSY") + _op("dump-demo", 0, 1)
    (tmp_path / "events").write_text(text)
    for budget, may in (("40", "7"), ("", "1000000")):
        ask = f"BUDGET={budget} EPOCHS=4\nmay_load; echo $MAY_LOAD"
        assert _script_run(tmp_path, "may_load", ask=ask).stdout == f"{may}\n"


FIRST = _op("dump-demo", 5, 10, result="ENOSPC")
FIRST += _units("28", "28", "28", before="-", after=B, size="0") + "witness 1 full 0 12\n"
RECOVERED = _op("dump-demo", 13, 13) + _units("-", "-", "-", before=B, after=C)
RECOVERED += "copied 1 demo recovered\n"
WRITTEN = RECOVERED + _op("dump-demo", 14, 15) + _units("-", "-", "-", before=C, after=A)
SHORT = RECOVERED + _op("dump-demo", 14, 15) + _units("-", "-", "-", before=C, after=A, size="100")
SEEN = "witness 1 full 18 32\n"
AGAIN = "kept 1 demo recovered-again\n"
NO_FIRST = "epoch 1: the first dump onto the full disk did not fail for every unit"
NO_REWRITE = (
    "epoch 1: between the two recoveries no dump onto a disk full from its start had three whole "
    "files to rewrite"
)


def _lost(*errnos: str, before=A, after=B, size="0", result="ENOSPC") -> str:
    """Return a dump that leaves *after*, of *size*, where a unit failed, and whole files else."""
    text = _op("dump-demo", 20, 30, result=result)
    for n, errno in enumerate(errnos, start=1):
        left = f"{C} 900" if errno == "-" else f"{after} {size}"
        text += f"unit 1 {n} {before} {left} {errno}\n"
    return text


def _numbered(text: str, epoch: int) -> str:
    """Return the lines of epoch 1 as those of *epoch*."""
    return re.sub(r"^(\w+) 1 ", rf"\1 {epoch} ", text, flags=re.MULTILINE)


ONE_LOST = _lost("-", "28", "-")
BEFORE_THE_FIRST = (
    (WRITTEN + ONE_LOST + SEEN).replace("copied 1 demo recovered\n", "")
    + _op("dump-demo", 33, 34)
    + _units("-", "-", "-", before=B, after=C)
    + "copied 1 demo recovered\n"
)
ACROSS_THE_FIRST = (WRITTEN + ONE_LOST + SEEN).replace("copied 1 demo recovered\n", "")
ACROSS_THE_FIRST = ACROSS_THE_FIRST.replace(
    ONE_LOST, ONE_LOST.replace("\n", "\ncopied 1 demo recovered\n", 1)
)


@pytest.mark.parametrize(
    ("dumps", "lost", "fault"),
    [
        (WRITTEN + ONE_LOST + SEEN, 1, None),
        # The error says that the disk was full, also where `df` did not catch the moment.
        (WRITTEN + ONE_LOST, 1, None),
        (WRITTEN + ONE_LOST + "witness 1 full 25 32\n", 1, None),
        (WRITTEN + ONE_LOST + _op("dump-demo", 31, 31) + SEEN, 1, None),
        (ONE_LOST + SEEN, 0, None),  # its file was never written whole
        (SHORT + ONE_LOST + SEEN, 0, "unit 2 did not fail and left 100 bytes"),
        (WRITTEN.replace("copied 1 demo recovered\n", "") + ONE_LOST + SEEN, 0, None),
        (WRITTEN + _lost("28", "28", "28", before=B) + SEEN, 0, None),
        (WRITTEN + _lost("-", "12", "-", result="ENOMEM") + SEEN, 0, "unit 2 failed with 12"),
        (WRITTEN + _lost("-", "28", "-", size="900") + SEEN, 0, "left a whole new file"),
        (WRITTEN + _lost("-", "28", "-", after="-", size="-") + SEEN, 0, "unit 2 had a file"),
    ],
    ids=[
        "all-of-it",
        "disk-not-seen-full",
        "seen-full-too-late",
        "seen-full-around-another",
        "never-written",
        "written-short",
        "no-recovery-says-its-size",
        "was-already-short",
        "another-error",
        "same-size",
        "no-file-left",
    ],
)
def test_a_whole_file_left_smaller_for_want_of_space_is_a_loss(dumps, lost, fault):
    events = parse_events(FIRST + dumps)
    assert judge.files_lost(events) == lost
    faults = event_faults(events, "full", NEW)
    assert any(fault in f for f in faults) if fault else faults == []


@pytest.mark.parametrize(("errno", "result"), [("28", "ENOSPC"), ("-", "ok")])
def test_a_file_gone_after_a_dump_onto_a_full_disk_is_a_fault(errno, result):
    """Only the library touches the files there, and it has no reason to delete one."""

    def dumped(before: str, errno=errno, result=result) -> str:
        return _op("dump-demo", 20, 30, result=result) + _units(
            errno, errno, errno, before=before, after="-", size="-"
        )

    gone = [
        f"epoch 1, dump at 30 ms: unit {n} had a file, and after the dump it has none"
        for n in (1, 2, 3)
    ]
    assert event_faults(parse_events(FIRST + WRITTEN + dumped(A) + SEEN), "full", NEW) == gone
    # Before anything was recovered too.
    assert event_faults(parse_events(dumped(A)), "full", NEW) == gone
    assert event_faults(parse_events(dumped("-")), "full", NEW) == []
    # Beside a remover a file may go, whatever the dump says.
    beside = dumped(A) if result == "ok" else dumped(A, "2", "ENOENT")
    assert event_faults(parse_events(RECOVERED + beside), "removed", NEW) == []


def test_every_file_lost_to_the_full_disk_counts():
    two = _lost("28", "-", "28") + SEEN
    once = FIRST + WRITTEN + two
    assert judge.files_lost(parse_events(once)) == 2
    # What is no longer whole cannot be lost again, until a dump has written it whole.
    still_short = _op("dump-demo", 40, 41, result="ENOSPC")
    still_short += _units("28", "28", "28", before=B, after=B, size="0") + "witness 1 full 39 42\n"
    assert judge.files_lost(parse_events(once + still_short)) == 2
    whole_again = _op("dump-demo", 50, 51) + _units("-", "-", "-", before=B, after=A)
    assert judge.files_lost(parse_events(once + still_short + whole_again + two)) == 4
    assert judge.files_lost(parse_events(once + _numbered(once, 2))) == 4


def test_the_record_gets_the_count_of_its_own_scenario():
    lossy = parse_events(FIRST + WRITTEN + _lost("28", "-", "28") + SEEN)
    assert judge.rare_cases(lossy, "full") == {"files_lost": 2}
    assert judge.rare_cases(parse_events(FIRST + WRITTEN), "full") == {"files_lost": 0}
    gone = "".join(_op("dump-demo", t, t + 1, result="ENOENT") for t in (0, 5))
    gone += _op("dump-demo", 9, 10) + _op("remove-dir", 0, 9, actor="r1", result="ENOENT")
    assert judge.rare_cases(parse_events(gone), "removed") == {"dumps_enoent": 2}
    assert judge.rare_cases(parse_events(gone), "writers") == {}


@pytest.mark.parametrize("errno", ["12", "30", "5", "-"])
def test_a_file_lost_for_any_other_reason_than_a_full_disk_is_a_fault(errno):
    """With no error at all too: then the dump says that it wrote what is not there."""
    result = {"12": "ENOMEM", "30": "EROFS", "5": "unknown:5", "-": "ok"}[errno]
    text = FIRST + WRITTEN + _op("dump-demo", 20, 30, result=result)
    text += f"unit 1 1 {A} {B} 0 {errno}\nunit 1 2 {A} {C} 900 -\nunit 1 3 {A} {C} 900 -\n" + SEEN
    faults = event_faults(parse_events(text), "full", NEW)
    assert any("unit 1" in f for f in faults)
    allowed = text.replace(f"30 {result}\n", "30 ENOSPC\n").replace(f"{B} 0 {errno}", f"{B} 0 28")
    assert event_faults(parse_events(allowed), "full", NEW) == []


def test_the_dump_after_a_loss_must_be_exact():
    """Every file whole again, and in it every count, those of the failed dumps among them."""
    lossy = _seq("load-demo", "exercise-demo") + FIRST + RECOVERED
    lossy += _seq("exercise-demo") + _op("dump-demo", 14, 15)
    lossy += _units("-", "-", "-", before=C, after=A)
    lossy += _seq("exercise-demo") + _lost("28", "28", "28") + SEEN
    again = _op("dump-demo", 40, 41) + _units("-", "-", "-", before=B, after=C)
    kept = "kept 1 demo recovered-again\n"
    events = parse_events(lossy + again + kept)
    assert event_faults(events, "full", NEW) == []
    place = judge.Kept(1, "demo", "recovered-again")
    runs = judge.expected_counts(events)[place]
    assert runs == Counter(init=1, exercise=3)
    assert all(len(may) == 1 for may in judge.wanted_lines(place, runs).values())
    short = parse_events(lossy + again.replace(" 900 ", " 100 ", 1) + kept)
    (fault,) = event_faults(short, "full", NEW)
    assert "unit 1 did not fail and left 100 bytes, not 900" in fault


def test_a_dump_that_says_ok_must_leave_whole_files():
    def said(text, scenario="full"):
        return event_faults(parse_events(text), scenario, NEW)

    assert said(FIRST + WRITTEN) == []
    faults = said(FIRST + SHORT)
    assert len(faults) == 3
    assert "unit 1 did not fail and left 100 bytes, not 900" in faults[0]
    # Beside a remover, and only there, a file may be gone when the dump is over.
    gone = RECOVERED + _op("dump-demo", 14, 15)
    gone += _units("-", "-", "-", before=C, after="-", size="-")
    assert said(gone, "removed") == []
    assert len(said(gone)) == 3


@pytest.mark.parametrize("scenario", ["full", "read-only", "removed"])
def test_every_watched_dump_reports_on_its_three_files(scenario):
    settled = _op("dump-demo", 40, 41) + "kept 1 demo settled\n"
    text = _op("dump-demo", 1, 2) + _units("-", "-", "-", before="-", after=B) + RECOVERED
    assert event_faults(parse_events(text + settled), scenario, NEW) == []
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if not line.startswith("unit"):
            continue
        for other in (lines[:i] + lines[i + 1 :], lines[: i + 1] + lines[i:]):
            faults = event_faults(parse_events("".join(other) + settled), scenario, NEW)
            assert any("reports on the files" in f for f in faults), (i, line)
    without = "".join(line for line in lines[1:] if not line.startswith("unit 1"))
    bare = event_faults(parse_events(_op("dump-demo", 1, 2) + without), scenario, NEW)
    assert len([f for f in bare if "reports on the files []" in f]) == 2


def test_every_units_error_must_be_one_the_scenario_causes():
    text = _op("dump-demo", 0, 10, result="ENOSPC") + _units("28", "5", "28", before="-", after="-")
    (fault,) = event_faults(parse_events(text), "full", NEW)
    assert "unit 2 failed with 5" in fault


def test_a_full_disk_fails_every_unit_of_a_dump_that_saw_it():
    late = FIRST.replace("full 0 12", "full 6 12") + WRITTEN + _lost("-", "28", "-") + SEEN + AGAIN
    unseen = vacuous(parse_events(late), "full", NEW)
    assert unseen == [NO_FIRST]


def test_no_later_dump_stands_in_for_the_first_one_onto_the_full_disk():
    """The first meets no files, so its failure needs no luck. A later one's does."""
    fine = _op("dump-demo", 5, 10) + _units("-", "-", "-", before="-", after=B)
    fine += "witness 1 full 0 12\n"
    later = WRITTEN + _lost("28", "28", "28") + SEEN + AGAIN
    assert vacuous(parse_events(FIRST + later), "full", NEW) == []
    assert vacuous(parse_events(fine + later), "full", NEW) == [NO_FIRST]
    in_part = FIRST.replace("0 28\n", "0 -\n", 1)
    assert vacuous(parse_events(in_part + later), "full", NEW) == [NO_FIRST]
    # Every epoch owes it.
    faults = vacuous(parse_events(FIRST + later + _numbered(fine + later, 2)), "full", NEW)
    assert faults == [NO_FIRST.replace("epoch 1", "epoch 2")]


@pytest.mark.parametrize("what", ["full", "full-before"])
def test_a_full_disk_epoch_owes_a_rewrite_of_whole_files_and_no_loss(what):
    """Whether the rewrite costs a file is luck, and so is what `df` says when it is over."""
    seen = SEEN.replace("full", what)
    for rewrite in (_lost("-", "28", "-"), _lost("-", "-", "-", result="ok")):
        text = FIRST + WRITTEN + rewrite + seen + AGAIN
        assert vacuous(parse_events(text), "full", NEW) == []


@pytest.mark.parametrize(
    "text",
    [
        # No rewrite at all between the two recoveries.
        FIRST + WRITTEN + AGAIN,
        FIRST + WRITTEN + ONE_LOST + AGAIN,
        FIRST + WRITTEN + ONE_LOST + "witness 1 full-before 25 32\n" + AGAIN,
        FIRST + WRITTEN + _lost("-", "28", "-", before=B) + SEEN + AGAIN,
        FIRST + WRITTEN + ONE_LOST.replace(f"unit 1 3 {A}", f"unit 1 3 {B}") + SEEN + AGAIN,
        # A good one, which no recovery follows: nothing shows that the library survived it.
        FIRST + WRITTEN + AGAIN + ONE_LOST + SEEN,
        FIRST + WRITTEN + ONE_LOST + SEEN,
        # And one from before the first recovery, whose files nothing had read yet.
        FIRST + BEFORE_THE_FIRST + AGAIN,
        # It was over before the recovery; only its files' lines came later.
        FIRST + ACROSS_THE_FIRST + AGAIN,
    ],
    ids=[
        "no-rewrite",
        "not-seen-full",
        "seen-full-too-late",
        "no-whole-file",
        "one-file-short",
        "after-the-second",
        "no-second",
        "before-the-first",
        "over-before-the-first",
    ],
)
def test_an_epoch_that_rewrote_no_whole_files_onto_a_full_disk_is_vacuous(text):
    assert vacuous(parse_events(text), "full", NEW) == [NO_REWRITE]


@pytest.mark.parametrize(
    ("free", "said"), [("0 0", "full"), ("0 4", "full-before"), ("4 0", ""), ("4 4", "")]
)
def test_the_script_says_whether_the_disk_was_full_from_the_start_of_a_dump(tmp_path, free, said):
    ask = f"""
set -- {free}
free_blocks() {{ [ -e "$OUT/later" ] && echo {free[2]} || echo {free[0]}; }}
watched_dump() {{ : > "$OUT/later"; }}
E=1
full_dump
cat "$EVENTS" 2> /dev/null || :
"""
    line = _script_run(tmp_path, "full_dump", ask=ask).stdout.split()
    assert line[:3] == (["witness", "1", said] if said else [])


def test_every_epoch_of_the_full_disk_races_for_all_its_dumps_and_recovers_twice(tmp_path):
    """However many files it lost: in the stand-in each dump onto the full disk loses one."""
    ask = """
small_disk() { :; }; load_everything() { :; }; exercise_both() { :; }; fill() { echo fill; }
mkdir() { :; }; rm() { :; }; umount() { :; }; must() { :; }
contend() { echo race; }; quiet() { echo over; }; settle() { echo settle; }
full_dump() { dumped=ENOSPC; echo dump; }
recovered() { echo "$*"; }
F1=/v/1 F2=/v/2 F3=/v/3 COV=/v DEMO=demo
epoch_full; epoch_full; epoch_full
"""
    # The disk is full again before anyone contends for it, so the first rewrite meets that.
    first = ["fill", "dump", "copy recovered", "fill"]
    epoch = [*first, "race", *["dump"] * 20, "over", "keep recovered-again"]
    done = _script_run(tmp_path, "epoch_full", ask=ask)
    assert done.stderr == ""
    assert done.stdout.splitlines() == [*epoch, "settle"] * 3


@pytest.mark.parametrize("result", ["EACCES", "status-1", "EBUSY"])
def test_a_removal_may_fail_only_because_the_library_made_a_directory_again(result):
    ops = _op("remove-dir", 0, 9, actor="r1", result=result)
    (fault,) = event_faults(parse_events(ops), "removed", NEW)
    assert f"r1's remove-dir ended with {result}" in fault


@pytest.mark.parametrize("result", ["ok", "ENOENT", "ENOTEMPTY"])
def test_a_removal_counts_as_met_only_when_it_ended_well(tmp_path, result):
    text = _op("dump-demo", 0, 10) + _op("remove-dir", 5, 9, actor="r1", result=result)
    events = parse_events(text)
    assert event_faults(events, "removed", NEW) == []
    assert (vacuous(events, "removed", NEW) == []) is (result == "ok")
    (tmp_path / "events").write_text(text)
    assert _script_says(tmp_path, "a_dump_met", ask="a_dump_met remove-dir") is (result == "ok")


def test_nothing_is_removed_where_there_is_nothing(tmp_path):
    ask = "op() { echo removed; }\nCOV=$DIR DEMO=there\nremove_turn r1"
    for there in (False, True):
        said = _script_run(tmp_path, "remove_turn", ask=ask).stdout
        assert said == ("removed\n" if there else "")
        (tmp_path / "there").mkdir(exist_ok=True)


SETTLED = "".join(f"kept 1 {c} {p}\n" for p in ("settled", "unloaded") for c in ("demo", "demo2"))
EPOCH = {
    "read-only": "copied 1 demo recovered\n" + SETTLED,
    "removed": "kept 1 demo recovered\n" + SETTLED,
    "writers": SETTLED,
    "churn": SETTLED,
    "full": "copied 1 demo recovered\nkept 1 demo recovered-again\n" + SETTLED,
    "two-consumers": "".join(f"kept 1 demo beside-{i}\n" for i in range(1, 6)) + SETTLED,
    "unload-races": _op("unload-demo", 0, 1) + "kept 1 demo raced-dump-1\n"
    "kept 1 demo2 raced-load\n",
}


def _missing(text: str, scenario: str, epochs: int) -> "list[str]":
    events = parse_events(text)
    return judge.missing_work(events, judge.places_owed(events, scenario, epochs))


@pytest.mark.parametrize("scenario", SCRIPTED)
def test_an_epoch_or_a_place_left_out_is_a_fault(scenario):
    one = EPOCH[scenario]
    text = one + "".join(
        " ".join([w[0], "2", *w[2:]]) + "\n" for w in map(str.split, one.splitlines())
    )
    assert _missing(text, scenario, 2) == []
    assert "the epochs that ran are 1, where 1 to 2 were asked" in _missing(one, scenario, 2)
    second = text[len(one) :]
    assert "the epochs that ran are 2, where 1 to 2 were asked" in _missing(second, scenario, 2)
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.startswith("op "):
            continue
        _, epoch, consumer, place = line.split()
        without = "".join(lines[:i] + lines[i + 1 :])
        assert _missing(without, scenario, 2) == [
            f"epoch {epoch}: no counter files of {consumer} at {place}"
        ]
        twice = f"epoch {epoch}: unexpected counter files of {consumer} at {place}"
        assert _missing(text + line, scenario, 2) == [twice]
    none = _op("dump-demo", 0, 1) + _op("dump-demo", 0, 1, epoch=2)
    assert len(_missing(none, scenario, 2)) >= 4


def test_each_unload_that_raced_a_dump_owes_its_files():
    text = EPOCH["unload-races"] + _op("unload-demo", 5, 6)
    (fault,) = _missing(text, "unload-races", 1)
    assert fault == "epoch 1: no counter files of demo at raced-dump-2"


def test_both_recoveries_are_owed_however_many_files_were_lost():
    lossy = FIRST + WRITTEN + _lost("28", "28", "28") + SEEN + EPOCH["full"].partition("\n")[2]
    before = lossy + _numbered(lossy, 2)
    assert _missing(before + _numbered(EPOCH["full"], 3), "full", 3) == []
    for place in ("recovered", "recovered-again"):
        without = re.sub(rf"^\w+ 1 demo {place}\n", "", EPOCH["full"], flags=re.MULTILINE)
        owed = f"epoch 3: no counter files of demo at {place}"
        assert _missing(before + _numbered(without, 3), "full", 3) == [owed]


def test_a_copy_leaves_the_consumers_file_and_a_move_does_not():
    text = _seq("load-demo", "exercise-demo", "dump-demo") + "copied 1 demo a\n"
    text += _seq("unload-demo") + "kept 1 demo b\n" + _seq("load-demo", "unload-demo")
    once = Counter(init=1, exercise=1)
    assert _counts(text + "kept 1 demo c\n") == {
        ("demo", "a"): once,
        ("demo", "b"): once + Counter(exit=1),
        ("demo", "c"): Counter(init=1, exit=1),
    }
    # The next load adds the file a copy left, and finds none after a move.
    for verb, had in (("copied", 2), ("kept", 1)):
        text = _seq("load-demo", "unload-demo") + f"{verb} 1 demo a\n"
        text += _seq("load-demo", "unload-demo") + "kept 1 demo b\n"
        assert _counts(text)[("demo", "b")] == Counter(init=had, exit=had)


def test_only_an_exit_beside_a_dump_may_have_been_lost():
    runs = Counter(init=1, exercise=0, exit=1)
    raced = judge.wanted_lines(judge.Kept(1, "demo", "raced-dump-2"), runs)
    assert raced[EXIT_LINE] == raced[DEMO2_EXIT] == {0, 1}
    assert raced[INIT_LINE] == {1}
    assert [w for w, n in raced.items() if len(n) > 1] == [EXIT_LINE, DEMO2_EXIT]
    for place in ("raced-load", "unloaded", "settled"):
        assert judge.wanted_lines(judge.Kept(1, "demo2", place), runs)[DEMO2_EXIT] == {1}


def _counts(text: str) -> "dict[tuple[str, str], Counter[str] | None]":
    return {(k.consumer, k.place): v for k, v in judge.expected_counts(parse_events(text)).items()}


def _seq(*operations: str, actor="main") -> str:
    return "".join(_op(o, i, i + 1, actor=actor) for i, o in enumerate(operations))


def test_the_totals_follow_the_librarys_rules():
    text = _seq("load-demo", "exercise-demo", "dump-demo", "exercise-demo", "unload-demo")
    # A second load adds the first one's file at its own dump.
    text += _seq("load-demo", "unload-demo") + "kept 1 demo end\n"
    assert _counts(text) == {("demo", "end"): Counter(init=2, exercise=2, exit=2)}
    # Files taken away are not added again.
    text += _seq("load-demo", "exercise-demo", "unload-demo") + "kept 1 demo later\n"
    assert _counts(text)[("demo", "later")] == Counter(init=1, exercise=1, exit=1)


def test_a_reset_discards_what_an_earlier_load_left():
    text = _seq("load-demo", "exercise-demo", "unload-demo", "load-demo", "reset-demo")
    text += _seq("exercise-demo", "dump-demo") + "kept 1 demo end\n"
    assert _counts(text) == {("demo", "end"): Counter(exercise=1)}


def test_a_reset_from_beside_leaves_the_counts_open_until_a_quiet_one():
    text = _seq("load-demo", "exercise-demo") + _seq("reset-demo", actor="w1")
    open_ = text + _seq("dump-demo") + "kept 1 demo end\n"
    assert _counts(open_) == {("demo", "end"): None}
    quiet = text + _seq("reset-demo", "exercise-demo", "dump-demo") + "kept 1 demo end\n"
    assert _counts(quiet) == {("demo", "end"): Counter(exercise=1)}


def test_a_failed_dump_loses_no_count():
    text = _seq("load-demo", "exercise-demo")
    text += _op("dump-demo", 5, 6, result="ENOSPC") + _units("28", "28", "28")
    text += _seq("exercise-demo", "dump-demo") + "kept 1 demo end\n"
    assert _counts(text) == {("demo", "end"): Counter(init=1, exercise=2)}


def test_an_unload_whose_line_came_late_still_precedes_the_load_it_raced():
    text = _seq("load-demo2", "exercise-demo2")
    text += _op("load-demo2", 12, 30) + _op("unload-demo2", 10, 31, actor="other")
    text += _op("unload-demo2", 40, 50) + "kept 1 demo2 end\n"
    assert _counts(text) == {("demo2", "end"): Counter(init=2, exercise=1, exit=2)}


def test_a_late_line_is_told_from_the_next_unload_without_the_clock():
    """Three races inside one step of the clock, each load's line before its unload's."""
    text = _seq("load-demo2")
    text += (_op("load-demo2", 10, 10, actor="l1") + _op("unload-demo2", 10, 10)) * 3
    text += _op("unload-demo2", 10, 10) + "kept 1 demo2 end\n"
    assert _counts(text) == {("demo2", "end"): Counter(init=4, exit=4)}


def test_two_loads_at_once_that_both_succeed_are_one_load():
    """Both say yes on 6.17, where the kernel logged one load; the unload's line came last."""
    text = _seq("load-demo2", "exercise-demo2")
    text += _op("load-demo2", 20, 110, actor="l2") + _op("load-demo2", 5, 110, actor="l1")
    text += _op("unload-demo2", 2, 190) + _op("unload-demo2", 500, 600) + "kept 1 demo2 end\n"
    text += _op("load-demo2", 700, 800, epoch=2) + _op("unload-demo2", 900, 950, epoch=2)
    text += "kept 2 demo2 next\n"
    assert _counts(text) == {
        ("demo2", "end"): Counter(init=2, exercise=1, exit=2),
        ("demo2", "next"): Counter(init=1, exit=1),
    }


@pytest.mark.parametrize(
    ("dump", "other", "met"),
    [
        ((10, 10), (0, 10), False),  # one step of the clock: nothing says they met
        ((10, 10), (0, 20), True),
        ((10, 20), (10, 20), True),
        ((10, 20), (20, 30), False),
    ],
)
def test_the_script_and_the_judge_agree_on_what_a_dump_met(tmp_path, dump, other, met):
    """The script goes on until a dump met the others; the judge fails an epoch without."""
    text = _op("dump-demo", *dump) + _op("load-demo2", *other, actor="other")
    never = "epoch 1: no load-demo2/unload-demo2 overlapped a dump"
    assert (never not in vacuous(parse_events(text), "two-consumers", NEW)) is met
    (tmp_path / "events").write_text(text)
    assert _script_says_met(tmp_path) is met


def test_a_dump_met_is_seen_however_much_the_others_did_since(tmp_path):
    """Looking at their newest operations alone, the script once went on for an hour."""
    text = _op("dump-demo", 10, 20) + _op("load-demo2", 10, 20, actor="other")
    text += "".join(_op("load-demo2", t, t + 10, actor="other") for t in range(30, 50_030, 10))
    (tmp_path / "events").write_text(text)
    assert _script_says_met(tmp_path)


def _function(name: str, path=CHAOS_SCRIPTS[-1]) -> str:
    script = path.read_text()
    start = script.index(f"\n{name}() {{") + 1
    line = script[start : script.index("\n", start) + 1]
    if line.rstrip().endswith("}"):
        return line
    return script[start : script.index("\n}\n", start) + 3]


def _script_run(
    tmp_path, *functions: str, ask: str, script=CHAOS_SCRIPTS[-1]
) -> "subprocess.CompletedProcess[str]":
    env = {
        "PATH": os.environ["PATH"],
        "EVENTS": str(tmp_path / "events"),
        "OUT": str(tmp_path),
        "DIR": str(tmp_path),
        "ROOT": str(tmp_path),
        "E": "1",
    }
    command = "\n".join([*(_function(f, script) for f in functions), ask])
    return subprocess.run(
        ["sh", "-c", command], env=env, capture_output=True, text=True, check=False
    )


def _script_says(tmp_path, *functions: str, ask: "str | None" = None) -> bool:
    done = _script_run(tmp_path, *functions, ask=ask or functions[0])
    assert done.stderr == ""
    return done.returncode == 0


def _script_says_met(tmp_path) -> bool:
    return _script_says(tmp_path, "a_dump_met", ask="a_dump_met unload-demo2 load-demo2")


@pytest.mark.parametrize(("met_in", "bursts"), [(1, 1), (3, 3), (99, 20)])
def test_a_race_goes_on_in_bursts_until_a_dump_met_the_others(met_in, bursts):
    """The others have stopped whenever it looks, and each burst reads the kernel log."""
    stand_ins = f"""
NOW=0 looked=0 running=no
now() {{ NOW=$((NOW + 100)); }}
contend() {{ running=yes; echo "contend $*"; }}
quiet() {{ running=no; }}
checkpoint() {{ echo "log read, running=$running"; }}
turn_of_main() {{ :; }}
a_dump_met() {{
    looked=$((looked + 1))
    echo "look for $*, running=$running"
    [ $looked -ge {met_in} ]
}}
"""
    command = (
        f"{stand_ins}{_function('race')}race turn_of_main theirs 'a b' load-demo2 unload-demo2"
    )
    done = subprocess.run(
        ["sh", "-c", command], capture_output=True, text=True, timeout=60, check=True
    )
    said = Counter(done.stdout.splitlines())
    assert said["contend theirs a b"] == bursts
    assert said["log read, running=yes"] == bursts
    assert said["look for load-demo2 unload-demo2, running=no"] == min(bursts, 19)
    assert len(said) == 3


def test_a_silent_script_is_a_failure():
    assert judge.judge_running("", 5, 60, 3) is None
    assert "nothing new for 61 s" in (judge.judge_running("", 61, 60, 3) or "")
    assert judge.judge_running("done 3 9\n", 500, 60, 3) is None
