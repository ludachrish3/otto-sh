"""Judging the chaos lane's failed allocations, on logs of the shape real kernels print."""

from pathlib import Path

import pytest

from tests._fixtures.kmodcov_kernel_log import checkpoint_faults, injected_reports
from tests._fixtures.kmodcov_routes import INJECTION_METHODS, ROUTES, InjectionMethods
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov import _kmodcov_alloc_judge as judge
from tests.e2e.cov._kmodcov_chaos_judge import (
    Kept,
    event_faults,
    expected_counts,
    parse_events,
    vacuous,
)
from tests.e2e.cov._kmodcov_override import site_lines, sites

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

SITES = {compiler: sites(compiler) for compiler in ROUTES}
LINES = {
    compiler: site_lines(CHECKOUT_ROOT / "tests/project5/third_party/otto_kmodcov", own)
    for compiler, own in SITES.items()
}
every_compiler = pytest.mark.parametrize("compiler", ROUTES)
FILTER = InjectionMethods(load=(), dump=("filter",))
OLD, NEW = "2.6.25.20", "5.4.302"
A, B = "a" * 32, "b" * 32
WHOLE = {1: 900, 2: 900, 3: 900}
RECORDED = Path(__file__).parent / "fixtures" / "kmodcov_injected_2625_i386.txt"


def _mark(n: int) -> str:
    return f"[   12.000001] OTTO_KMODCOV_CHECKPOINT {n}\n"


def _report(*frames: str, new: bool = True) -> str:
    """One injector report: 5.4's shape, or 2.6.25's."""
    if new:
        head = "FAULT_INJECTION: forcing a failure.\nname failslab, interval 1, times 9\n"
        return head + "Call Trace:\n" + "".join(f" {f}+0x5/0x10 [otto_kmodcov]\n" for f in frames)
    head = "FAULT_INJECTION: forcing a failure\nPid: 855, comm: insmod Not tainted\n\n"
    return head + "Call Trace:\n" + "".join(f" [<ff>] :otto_kmodcov:{f}+0x1/0x2\n" for f in frames)


IN_DUMP = _report("should_fail", "kmodcov_dump_client", "kmodcov_dump_store")
ELSEWHERE = _report("should_fail", "getname", "do_sys_open")


def _event(result: str, *, method="filter", operation="dump-demo", units="", site="") -> str:
    return f"{site}log 1 1\nop 1 {method} {operation} 0 10 {result}\n{units}"


def _units(errno="-", before=A, after=A, size="900") -> str:
    return "".join(f"unit 1 {n} {before} {after} {size} {errno}\n" for n in (1, 2, 3))


def _faults(
    events: str,
    log: str,
    methods: InjectionMethods = FILTER,
    release: str = NEW,
    compiler: str = "gcc",
) -> "list[str]":
    log = _mark(1) + log + _mark(2)
    own = SITES[compiler], LINES[compiler]
    return judge.attempt_faults(parse_events(events), log, methods, *own, WHOLE, release)


def test_a_dump_that_failed_inside_the_library_is_what_the_method_owes():
    assert _faults(_event("ENOMEM", units=_units()), IN_DUMP) == []
    # The library can carry on without the allocation: the report still counts.
    assert _faults(_event("ok", units=_units(after=B)), IN_DUMP) == []


def test_a_failure_before_the_library_ran_earns_nothing():
    (owed,) = _faults(_event("ENOMEM", units=_units()), ELSEWHERE)
    assert owed == "filter never failed an allocation of the library in a dump"


def test_a_failure_before_the_library_ran_must_not_touch_a_file():
    faults = _faults(_event("ENOMEM", units=_units(after=B)), ELSEWHERE)
    assert any("no failure was the library's" in f for f in faults)


def test_a_failed_dump_with_no_report_is_a_fault():
    (fault, _) = _faults(_event("ENOMEM", units=_units()), "")
    assert "no allocation was reported to fail" in fault


def test_an_old_kernels_report_is_read_too():
    methods = InjectionMethods(load=("module",), dump=())
    log = _report("kmodcov_ctor_info", "kmodcov_register", new=False)
    event = _event("ENOMEM", method="module", operation="load-demo")
    assert _faults(event, log, methods) == []
    # A dump's failure is no failed registration.
    assert _faults(event, IN_DUMP, methods)


def _each(*units: "tuple[str, str]") -> str:
    """One line a unit: what became of its file, and the errno the library logged."""
    return "".join(
        f"unit 1 {n} {A} {after} {900 if errno == '-' else 0} {errno}\n"
        for n, (after, errno) in enumerate(units, 1)
    )


WROTE, LEFT = (B, "-"), (A, "-")


def _line(unit: int, errno: "str | int", said: str = "writing {} failed: -{}") -> str:
    name = judge.UNIT_NAMES[unit - 1]
    return f"otto_kmod_demo: {said.format(f'/var/cov/demo/{name}.gcda', errno)}\n"


COULD_NOT_READ = "cannot read {} (-{}); its counts stay in memory"


def _log_of(units: str, *frames: str) -> str:
    """A log that goes with these files' lines: each failure with a report of its own."""
    report = _report(*frames, "kmodcov_dump_client")
    failed = [(int(w[2]), w[6]) for w in map(str.split, units.splitlines()) if w[6] != "-"]
    return "".join(report + _line(n, errno) for n, errno in failed) or report


@pytest.mark.parametrize(
    ("result", "errno", "frame", "release", "explained"),
    [
        ("ENOSPC", "28", "shmem_mkdir", NEW, True),
        ("ENOSPC", "28", "kmem_cache_alloc", NEW, False),
        ("ENFILE", "23", "filp_open", OLD, True),
        ("ENFILE", "23", "kmem_cache_alloc", OLD, False),
        # Only 2.6.25 says so.
        ("ENFILE", "23", "filp_open", "2.6.16.62", False),
        ("ENFILE", "23", "filp_open", "2.6.32.71", False),
        ("ENFILE", "23", "filp_open", NEW, False),
        ("EIO", "5", "shmem_mkdir", NEW, False),
    ],
)
def test_another_error_needs_a_report_that_explains_it(result, errno, frame, release, explained):
    units = _units(errno, before="-", after="-", size="-")
    faults = _faults(_event(result, units=units), _log_of(units, frame), release=release)
    assert (faults == []) is explained


@pytest.mark.parametrize(
    ("result", "said", "right"),
    [
        ("ENFILE", _line(1, 23, COULD_NOT_READ), True),
        ("ENOMEM", _line(1, 12, COULD_NOT_READ), True),
        ("ENOMEM", _line(1, 23, COULD_NOT_READ), False),
        # Without that line the unit lost an allocation of the library's own.
        ("ENFILE", "", False),
        ("ENOMEM", "", True),
    ],
)
def test_an_old_file_that_could_not_be_opened_is_named_by_its_own_line(result, said, right):
    log = _report("filp_open", "kmodcov_dump_client") + said
    event = _event(result, units=_each(LEFT, WROTE, WROTE))
    assert (_faults(event, log, release=OLD) == []) is right


@pytest.mark.parametrize("result", ["ok", "ENOMEM"])
def test_a_unit_whose_old_file_could_not_be_read_must_be_left_alone(result):
    """A library that says so and writes the file all the same has dropped the earlier counts."""
    log = _report("kmodcov_dump_client") + _line(1, 12, COULD_NOT_READ)
    faults = _faults(_event(result, units=_each(WROTE, WROTE, WROTE)), log)
    assert any("unit 1's file changed though the library could not read it" in f for f in faults)
    assert any("ended with ok, though unit 1 failed" in f for f in faults) is (result == "ok")


def test_a_later_units_open_file_does_not_explain_the_first_units_error():
    """Recorded on 2.6.25: two allocations of the library's own fail, then the third unit's open."""
    log = RECORDED.read_text()
    units = _each(LEFT, LEFT, (A, "23"))
    assert _faults(_event("ENOMEM", units=units), log, release=OLD) == []
    (fault,) = _faults(_event("ENFILE", units=units), log, release=OLD)
    assert "ended with ENFILE, where its first failed unit, 1, says ENOMEM" in fault


def test_every_units_error_is_judged_and_not_only_the_first():
    units = _each((A, "12"), (A, "23"), (A, "12"))
    log = _log_of(units, "filp_open")
    assert _faults(_event("ENOMEM", units=units), log, release=OLD) == []
    (fault,) = _faults(_event("ENOMEM", units=units), log, release=NEW)
    assert "unit 2 failed with ENFILE, which only 2.6.25" in fault
    # The one report that would explain it lies before another unit's line.
    stolen = _report("filp_open", "kmodcov_dump_client") + _line(1, 12)
    stolen += IN_DUMP + _line(2, 23) + IN_DUMP + _line(3, 12)
    (fault,) = _faults(_event("ENOMEM", units=units), stolen, release=OLD)
    assert "unit 2 failed with ENFILE, and no report of its own explains it" in fault
    unsaid = stolen.replace(_line(3, 12), "")
    assert any("no such line" in f for f in _faults(_event("ENOMEM", units=units), unsaid))


@pytest.mark.parametrize(
    ("result", "units", "right"),
    [
        ("ok", (WROTE, WROTE, WROTE), True),
        ("ok", (WROTE, (B, "12"), WROTE), False),
        ("ok", (WROTE, LEFT, WROTE), False),
        ("ENOMEM", (WROTE, (B, "12"), WROTE), True),
        ("ENOMEM", (WROTE, (A, "28"), WROTE), False),
        ("ENOMEM", (WROTE, (A, "28"), (B, "12")), False),
        # An allocation of the library's own failed first, and it names none of those.
        ("ENOMEM", (LEFT, (A, "28"), WROTE), True),
        ("ENOMEM", (WROTE, LEFT, WROTE), True),
        ("ENOMEM", (WROTE, WROTE, WROTE), False),
        ("ENOSPC", (WROTE, (A, "28"), (B, "12")), True),
        ("ENOSPC", ((B, "12"), (A, "28"), WROTE), False),
        ("ENOSPC", (LEFT, (A, "28"), WROTE), False),
        ("ENOSPC", (WROTE, LEFT, WROTE), False),
    ],
)
def test_an_injected_dump_returns_its_first_failed_units_error(result, units, right):
    text = _each(*units)
    log = _log_of(text, "shmem_mkdir")
    assert (_faults(_event(result, units=text), log) == []) is right


@pytest.mark.parametrize(
    ("result", "accepted"),
    [
        ("ENOMEM", True),
        ("status-1", True),
        ("unknown:Killed", True),
        ("ENFILE", False),
        ("ENOSPC", False),
        ("EIO", False),
        ("unknown:sh:_write_error:_Input/output_error", False),
    ],
)
@pytest.mark.parametrize("operation", ["dump-demo", "load-demo"])
def test_a_process_that_lost_its_own_allocation_says_so_or_nothing(operation, result, accepted):
    event = _event(result, operation=operation, units=_units() if "dump" in operation else "")
    log = _report("filp_open", "do_sys_open")
    faults = [f for f in _faults(event, log, release=OLD) if "never failed" not in f]
    assert (faults == []) is accepted


def test_another_errors_text_is_no_lost_message():
    event = _event("unknown:sh:_write_error:_Input/output_error", units=_units())
    assert _faults(event, IN_DUMP + ELSEWHERE)


def test_a_shell_that_lost_its_own_message_is_told_from_one_that_said_nothing():
    event = _event("status-1", units=_units())
    assert _faults(event, IN_DUMP + ELSEWHERE) == []
    killed = _event("unknown:Killed", units=_units())
    assert _faults(killed, IN_DUMP + ELSEWHERE) == []
    assert _faults(killed, IN_DUMP)
    # Only a failure after the library's can have cost the message.
    for log in (IN_DUMP, ELSEWHERE + IN_DUMP):
        (fault,) = _faults(event, log)
        assert "ended with status-1" in fault


def test_no_guest_fails_a_share_of_a_whole_insmod():
    """The loader makes so many allocations that none of the library's is ever reached."""
    assert all("filter" not in methods.load for methods in INJECTION_METHODS.values())


def test_a_file_changed_and_not_whole_must_be_named_by_the_library():
    short = _each(LEFT, WROTE, WROTE).replace(" 900 ", " 100 ")
    faults = _faults(_event("ENOMEM", units=short), IN_DUMP)
    assert [f.partition(" ms ")[2][:6] for f in faults] == ["unit 2", "unit 3"]
    units = _units("12", after=B, size="100")
    assert _faults(_event("ENOMEM", units=units), _log_of(units)) == []
    # Whole: another unit's allocation is the one that failed.
    assert _faults(_event("ENOMEM", units=_each(WROTE, LEFT, WROTE)), IN_DUMP) == []


def test_a_units_whole_size_is_that_of_the_first_files_set_aside(tmp_path):
    for place, sizes in (("a", (5, 6, 7, 8)), ("b", (5, 6, 9))):
        (tmp_path / place).mkdir(parents=True)
        for number, size in enumerate(sizes, 1):
            (tmp_path / place / str(number)).write_bytes(b"x" * size)
    kept = judge.kept_files(tmp_path)
    assert set(kept) == {(p, n) for p in "ab" for n in (1, 2, 3)}
    first = parse_events("copied 1 demo a\nkept 1 demo b\n")
    assert judge.whole_sizes(first, kept) == {1: 5, 2: 6, 3: 7}
    short = _event("ok", units=_units(after=B, size="100"))
    assert len(_faults(short, IN_DUMP)) == 3


def _override(
    site: int, line: int, *, result="ENOMEM", units="", operation="dump-demo", compiler="gcc"
):
    _, where = SITES[compiler].numbered[site]
    log = f"kmodcov-override: failed {where.operation} at {where.file}:{line} for 812\n"
    event = _event(
        result, method="override", operation=operation, units=units, site=f"site 1 {site}\n"
    )
    return event, log


def test_the_override_must_reach_the_site_it_was_given_and_leave_the_files_alone():
    buffer = SITES["gcc"].seed_buffer
    seed = SITES["gcc"].numbered.index(("dump", buffer))
    line = LINES["gcc"][buffer][0]
    methods = InjectionMethods(load=(), dump=("override",))

    def own(faults):
        return [f for f in faults if not f.startswith("the override never failed")]

    good = _faults(*_override(seed, line, units=_units()), methods)
    assert own(good) == []
    # The other three sites of a dump are still owed.
    assert len(good) == len(SITES["gcc"].dump) - 1
    assert own(_faults(*_override(seed, line + 500, units=_units()), methods))
    assert own(_faults(*_override(seed, line, units=_units(after=B)), methods))
    assert own(_faults(*_override(seed, line, units=_units(), result="ok"), methods))
    event, _ = _override(seed, line, units=_units())
    assert any("was never reached" in f for f in _faults(event, "", methods))


LOADS = InjectionMethods(load=("override",), dump=())


@every_compiler
def test_a_load_owes_a_failure_at_every_call_site_of_its_own_library(compiler):
    """And each ends in ENOMEM: a Clang-built module once loaded with a unit or function missing."""
    own = SITES[compiler]
    for number, site in enumerate(own.registration):
        first, last = LINES[compiler][site]
        for line in {first, last}:
            at = {"operation": "load-demo", "compiler": compiler}
            owed = _faults(*_override(number, line, **at), LOADS, compiler=compiler)
            others = [s for s in own.registration if s != site]
            assert owed == [f"the override never failed {s}" for s in others]
            taken = _faults(*_override(number, line, result="ok", **at), LOADS, compiler=compiler)
            assert any("load-demo ended with ok, not ENOMEM" in f for f in taken)


def test_a_clang_site_is_no_site_of_the_gcc_library():
    """The two libraries number their sites alike, so the files tell them apart."""
    number = next(
        n
        for n, (_, s) in enumerate(SITES["clang21"].numbered)
        if s.file == "kmodcov_clang.c" and s.operation == "ALLOC"
    )
    line = LINES["clang21"][SITES["clang21"].numbered[number][1]][0]
    event, log = _override(number, line, operation="load-demo", compiler="clang21")
    assert any("where Site(" in f for f in _faults(event, log, LOADS, compiler="gcc"))


def test_one_method_never_stands_in_for_another():
    both = InjectionMethods(load=("module",), dump=("filter",))
    (owed,) = _faults(_event("ENOMEM", units=_units()), IN_DUMP, both)
    assert owed.startswith("module never failed")


def _digest(place: str, n: int) -> str:
    return f"{place}/{n}"


class _Report:
    """The events a script that does all its work writes, two operations a sweep."""

    def __init__(self, methods: InjectionMethods, compiler: str = "gcc") -> None:
        self.text, self.files, self.last = "", "-", ""
        self.sites = SITES[compiler]
        for method in methods.load:
            self.override("load") if method == "override" else self.loads(method)
        for method in methods.dump:
            if method == "override":
                self.override("dump")
            elif method == "sweep":
                self.fresh()
                self.seeded()
            else:
                self.dumps(method)

    def main(self, *operations: str) -> None:
        self.text += "".join(f"op 1 main {o} 0 0 ok\n" for o in operations)
        if {"dump-demo", "unload-demo"} & set(operations):
            self.files = "some"

    def aside(self, place: str, verb="kept") -> None:
        self.text += f"{verb} 1 demo {place}\n"
        self.files, self.last = ("-", "") if verb == "kept" else ("copy", place)

    def exact(self, place: str) -> None:
        self.main("exercise-demo", "dump-demo")
        self.aside(place)
        self.main("unload-demo")
        self.aside(f"{place}-unloaded")

    def attempt(self, method: str, operation: str, *, ok: bool) -> None:
        self.text += f"log 1 1\nop 1 {method} {operation} 0 0 {'ok' if ok else 'ENOMEM'}\n"
        if operation == "dump-demo":
            for n in (1, 2, 3):
                had = _digest(self.last, n) if self.files == "copy" else self.files
                self.text += f"unit 1 {n} {had} {B if ok else had} 900 -\n"

    def loads(self, method: str) -> None:
        self.main("load-lib")
        count = 2 if method == "sweep" else judge.ATTEMPTS
        for n in range(1, count + 1):
            self.attempt(method, "load-demo", ok=n == count)
        self.exact(f"{method}-load-{count}")
        self.text += "swept 1 load 2 1\n" if method == "sweep" else ""
        self.main("load-demo")
        self.exact(f"{method}-load-after")
        self.main("unload-lib")

    def dump(self, method: str, place: str, *, ok: bool, verb="kept") -> None:
        self.main("exercise-demo")
        self.attempt(method, "dump-demo", ok=ok)
        self.main("dump-demo")
        self.aside(place, verb)

    def fresh(self) -> None:
        self.main("load-lib")
        for n in (1, 2):
            self.main("load-demo")
            self.dump("sweep", f"sweep-fresh-{n}", ok=n == 2)
            self.main("unload-demo")
            self.aside(f"sweep-fresh-{n}-unloaded")
        self.text += "swept 1 fresh 2 1\n"
        self.main("unload-lib")

    def seeded(self) -> None:
        self.main("load-lib", "load-demo", "dump-demo")
        self.aside("sweep-seeded-start", "copied")
        for n in (1, 2):
            self.dump("sweep", f"sweep-seeded-{n}", ok=n == 2, verb="copied")
        self.text += "swept 1 seeded 2 1\n"
        self.main("unload-demo")
        self.aside("sweep-seeded-unloaded")
        self.main("unload-lib")

    def dumps(self, method: str) -> None:
        self.main("load-lib", "load-demo")
        for n in range(1, judge.ATTEMPTS + 1):
            verb = "kept" if n % 2 else "copied"
            self.dump(method, f"{method}-dump-{n}", ok=False, verb=verb)
        self.main("unload-demo")
        self.aside(f"{method}-dump-unloaded")
        self.main("unload-lib")

    def override(self, kind: str) -> None:
        self.main("load-lib")
        for n in (n for n, (k, _) in enumerate(self.sites.numbered) if k == kind):
            if kind == "load":
                self.text += f"site 1 {n}\n"
                self.attempt("override", "load-demo", ok=False)
                self.main("load-demo")
                self.exact(f"site-{n}-after")
                continue
            self.main("load-demo", "exercise-demo", "unload-demo", "load-demo", "exercise-demo")
            self.text += f"site 1 {n}\n"
            self.attempt("override", "dump-demo", ok=False)
            self.main("dump-demo")
            self.aside(f"site-{n}")
            self.main("unload-demo")
            self.aside(f"site-{n}-unloaded")
        self.main("unload-lib")


def _work_faults(text: str, methods: InjectionMethods, compiler: str = "gcc") -> "list[str]":
    events = parse_events(text)
    assert events.stray == []
    copies = [e.place for e in events.items if isinstance(e, Kept)]
    kept = {(p, n): (_digest(p, n), 900) for p in copies for n in (1, 2, 3)}
    return judge.work_faults(events, methods, SITES[compiler], kept)[0]


@pytest.mark.parametrize(
    ("guest", "compiler"),
    [
        ("kg2616-32", "gcc"),
        ("kg2616-32", "clang21"),
        ("kg2625-32", "gcc"),
        ("kg54-64", "gcc"),
    ],
)
def test_a_line_left_out_or_written_twice_is_a_fault(guest, compiler):
    """An attempt, a file's line, a recovery, its files, a sweep's end: any of them."""
    methods = INJECTION_METHODS[guest]
    lines = _Report(methods, compiler).text.splitlines(keepends=True)

    def faults(lines):
        return _work_faults("".join(lines), methods, compiler)

    assert faults(lines) == []
    for i, line in enumerate(lines):
        assert faults(lines[:i] + lines[i + 1 :]), f"without {i}: {line}"
        assert faults(lines[: i + 1] + lines[i:]), f"twice {i}: {line}"


def test_the_work_at_one_librarys_sites_is_not_the_others():
    methods = INJECTION_METHODS["kg2616-32"]
    assert _work_faults(_Report(methods, "gcc").text, methods, "clang21")
    assert _work_faults(_Report(methods, "clang21").text, methods, "gcc")


def test_a_whole_attempt_left_out_is_a_fault_though_its_recovery_is_there():
    methods = INJECTION_METHODS["kg2625-32"]
    text = _Report(methods).text
    first = text.index("log 1 1\nop 1 filter")
    attempt = text[first : text.index("op 1 main dump-demo", first)]
    (fault,) = _work_faults(text.replace(attempt, "", 1), methods)
    assert "where the number of a kernel log checkpoint was due" in fault


SWEEPS = InjectionMethods(load=(), dump=("sweep",))


@pytest.mark.parametrize(
    ("had", "instead", "due"),
    [
        # The sweep of a fresh consumer finds files.
        ("unit 1 2 - - 900 -", f"unit 1 2 {A} {A} 900 -", "a dump over no file"),
        # The seeded one finds none, or not the ones the last recovery left.
        ("unit 1 1 sweep-seeded-start/1 ", "unit 1 1 - ", "the file of sweep-seeded-start"),
        ("unit 1 1 sweep-seeded-1/1 ", f"unit 1 1 {A} ", "the file of sweep-seeded-1"),
        ("swept 1 fresh 2 1", "swept 1 fresh 2 0", "end at 2 with a count left over"),
        ("swept 1 seeded 2 1", "swept 1 seeded 3 1", "end at 2 with a count left over"),
        ("swept 1 seeded 2 1", "swept 1 fresh 2 1", "the seeded sweep's end"),
    ],
)
def test_each_sweep_starts_every_dump_from_its_own_state(had, instead, due):
    text = _Report(SWEEPS).text
    assert had in text
    (fault,) = _work_faults(text.replace(had, instead, 1), SWEEPS)
    assert due in fault


def test_a_seeded_sweep_without_its_first_plain_dump_is_a_fault():
    """The first attempt would then be one of a fresh consumer."""
    text = _Report(SWEEPS).text
    start = "op 1 main dump-demo 0 0 ok\ncopied 1 demo sweep-seeded-start\n"
    (fault,) = _work_faults(text.replace(start, ""), SWEEPS)
    assert "where main's dump-demo was due" in fault


def test_each_sweep_owes_a_failure_of_its_own():
    text, log, n = "", "", 0
    for line in _Report(SWEEPS).text.splitlines(keepends=True):
        if line.startswith("log"):
            n += 1
            log += _mark(n) + (IN_DUMP if n in (1, 3) else "")
            text += f"log 1 {n}\n"
        else:
            text += line
    kept = {
        (p, i): (_digest(p, i), 900)
        for p in ("sweep-fresh-1", "sweep-seeded-start", "sweep-seeded-1")
        for i in (1, 2, 3)
    }

    def faults(log):
        own = SITES["gcc"], LINES["gcc"]
        return judge.allocation_faults(parse_events(text), log, SWEEPS, *own, kept, NEW)

    assert faults(log) == []
    owed = "the seeded sweep never failed an allocation of the library"
    assert owed in faults(log.replace(_mark(3) + IN_DUMP, _mark(3)))


def test_the_spared_leak_detector_must_stay_silent():
    methods = InjectionMethods(load=(), dump=("filter",), spare_leak_detector=True)
    log = IN_DUMP + "kmemleak: Cannot allocate a kmemleak_object structure\n"
    (fault,) = _faults(_event("ok", units=_units(after=B)), log, methods)
    assert "the leak detector spoke" in fault
    # What it says while the kernel boots is no word about an allocation.
    boot = "kmemleak: Kernel memory leak detector initialized\n"
    events = parse_events(_event("ok", units=_units(after=B)))
    log = boot + _mark(1) + IN_DUMP + _mark(2)
    own = SITES["gcc"], LINES["gcc"]
    assert judge.attempt_faults(events, log, methods, *own, WHOLE, NEW) == []


def test_injected_operations_are_left_to_this_judge_and_still_counted():
    text = "op 1 main load-demo 0 1 ok\nop 1 main exercise-demo 1 2 ok\n"
    text += _event("unknown:Killed", units=_units()) + "op 1 main dump-demo 20 21 ok\n"
    text += "kept 1 demo end\n"
    events = parse_events(text)
    assert events.stray == []
    assert event_faults(events, "allocation-failure", NEW) == []
    assert vacuous(events, "allocation-failure", NEW) == []
    assert list(expected_counts(events).values()) == [{"init": 1, "exercise": 1}]


@pytest.mark.parametrize(
    "said",
    [
        "vmalloc: allocation failure: 4096 bytes",
        "insmod: vmalloc error: size 20480, vm_struct allocation failed, mode:0xcc0(GFP_KERNEL)",
    ],
)
def test_the_log_check_expects_the_stacks_of_failed_allocations_and_no_other(said):
    log = IN_DUMP + f"{said}\nCall Trace:\n x\n"
    assert checkpoint_faults(_mark(1) + log, 1, injected=True) == []
    assert checkpoint_faults(_mark(1) + log, 1)
    bug = log + "WARNING: possible circular locking dependency detected\nCall Trace:\n y\n"
    faults = checkpoint_faults(_mark(1) + bug, 1, injected=True)
    assert any("circular locking" in f for f in faults)
    leak = IN_DUMP + "kmemleak: 1 new suspected memory leaks\n"
    assert checkpoint_faults(_mark(1) + leak, 1, injected=True)


def test_one_unexpected_stack_does_not_drag_in_the_expected_ones():
    """They read the same, line for line; only their places tell them apart."""
    lockdep = "WARNING: possible circular locking dependency detected\nCall Trace:\n y\n"
    log = _mark(1) + IN_DUMP + _mark(2) + IN_DUMP + lockdep + _mark(3) + IN_DUMP
    assert checkpoint_faults(log, 3, injected=True) == [
        "after checkpoint 2: WARNING: possible circular locking dependency detected",
        "after checkpoint 2: Call Trace:",
    ]


def test_the_out_of_memory_killer_is_expected_after_a_lost_page_fault_only():
    fault = _report("should_fail", "handle_mm_fault", "do_page_fault")
    killer = "sh invoked oom-killer: order=0\nCall Trace:\n do_page_fault+0xc/0x10\n"
    assert checkpoint_faults(_mark(1) + fault + killer, 1, injected=True) == []
    for log in (IN_DUMP + killer, killer, fault + killer * 2):
        assert checkpoint_faults(_mark(1) + log, 1, injected=True)


def test_reports_are_told_apart():
    assert [
        ("getname" in r, "kmodcov_dump_" in r) for r in injected_reports(ELSEWHERE + IN_DUMP)
    ] == [
        (True, False),
        (False, True),
    ]


@every_compiler
@pytest.mark.parametrize("guest", INJECTION_METHODS)
def test_the_script_gets_the_guests_methods_and_every_site(guest, compiler):
    own, lines = SITES[compiler], LINES[compiler]
    files = judge.script_inputs(INJECTION_METHODS[guest], own, lines)
    methods = INJECTION_METHODS[guest]
    assert f"LOAD_METHODS='{' '.join(methods.load)}'" in files["alloc"]
    assert f"DUMP_SWEEP_MAX='{judge.DUMP_SWEEP_MAX}'" in files["alloc"]
    assert f"SLAB_ONLY='{'1' if methods.slab_only else ''}'" in files["alloc"]
    assert [line.split() for line in files["sites"].splitlines()] == [
        [kind, str(n), f"{lines[site][0]}-{lines[site][1]}:{site.file}"]
        for n, (kind, site) in enumerate(
            [*(("load", s) for s in own.registration), *(("dump", s) for s in own.dump)]
        )
    ]


SCRIPT = CHECKOUT_ROOT / "tests/e2e/cov/kmodcov_alloc.sh"


@pytest.mark.parametrize("guest", INJECTION_METHODS)
def test_the_test_module_must_have_the_parameters_its_guests_methods_set(guest):
    """Where the demo marks the registration itself; the override needs nothing of it."""
    wanted = {
        "kg2616-32": set(),
        "kg2616-64": set(),
        "kg2632-64": set(),
        "kg2625-32": {"fail_register"},
        "kg2625-64": {"fail_register"},
        "kg313-64": {"fail_register"},
        "kg44-64": {"fail_register"},
    }.get(guest, {"fail_register", "fail_nth"})
    parameters = INJECTION_METHODS[guest].demo_parameters
    assert set(parameters) == wanted
    demo = (CHECKOUT_ROOT / "tests/project5/kmod/demo/fault_injection/demo_fail.c").read_text()
    for name in parameters:
        assert f"{name}=" in SCRIPT.read_text()
        assert f"module_param({name}, " in demo
