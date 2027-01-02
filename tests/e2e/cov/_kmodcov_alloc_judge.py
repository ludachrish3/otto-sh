"""Whether the library took each failed allocation as it should, and which were its own.

An operation that fails says little by itself: the kernel fails allocations of the process
and of the module loader too. What counts is a report from inside the library: the kernel's
fault injector prints the stack of every allocation it fails, and the library built with
failing allocations (:mod:`_kmodcov_override`) names the call site. Only such a report
credits a method, and :func:`allocation_faults` asks one of every method the guest's row in
``INJECTION_METHODS`` names, for a load and for a dump each.
"""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeAlias

from tests._fixtures.kmodcov_kernel_log import CHECKPOINT, injected_reports
from tests._fixtures.kmodcov_routes import InjectionMethods
from tests.e2e.cov._kmodcov_chaos_judge import (
    ERRNO_NAMES,
    METHODS,
    Event,
    Events,
    Kept,
    Log,
    Op,
    SiteChosen,
    Swept,
    Unit,
    kernel_version,
)
from tests.e2e.cov._kmodcov_override import Site, Sites
from tests.e2e.cov._kmodcov_rounds import COUNTED_UNITS
from tests.e2e.cov._kmodcov_session import DEMO

LIBRARY_FRAME = {"load-demo": "kmodcov_register", "dump-demo": "kmodcov_dump_"}
"""Per operation, the function of the library that is in the stack of a report it owns."""

UNIT_NAMES = tuple(unit for module, unit in COUNTED_UNITS if module == DEMO)
"""The units whose files a dump reports on, in the library's order, numbered from 1."""

_LIBRARY_LINE = re.compile(r"(?:writing|cannot read) \S*/(\w+)\.gcda (?:failed: |\()-(\d+)")
"""What the library says of a unit it could not write, or whose old file it could not read."""

_OVERRIDE_LINE = re.compile(r"kmodcov-override: failed (\w+) at ([\w.]+):(\d+) for \d+")

_OTHER_ERRORS = {
    # The file system could not allocate what a new directory or file needs.
    "ENOSPC": re.compile(r"mkdir|create|mknod"),
    # The kernel could not allocate the open file.
    "ENFILE": re.compile(r"filp_open|get_empty_filp|open_namei"),
}
"""Errors the kernel turns a failed allocation into, and what the report's stack then holds."""

_ENFILE_KERNEL = (2, 6, 25)
"""The one kernel that says ENFILE for an open file it could not allocate."""

_BARE_STATUS = re.compile(r"status-\d+|unknown:Killed")
"""How a process ended that said no error: its own status, or the shell's word for a kill."""

LOAD_SWEEP_MAX = 235
DUMP_SWEEP_MAX = 330
"""The most operations one sweep may take. A sweep of a load took 97 to 102 with GCC's modules, one
of a dump that had to make no directory and add no old file up to 145 (measured 2026-12-27). With
Clang's a load needs about 210: a record for each of the demo's 3 units and 24 functions comes on
top, and the leak detector allocates once more for each (5.4, where 200 ended ten short, measured
2027-01-02). The loads the lock prover can count in one boot leave no room for more than 239."""

ATTEMPTS = 40
"""How often an operation runs with a share of its allocations failing."""

DUMP_SWEEPS = ("fresh", "seeded")
"""The two states a dump is swept from: a consumer just loaded with no files yet, whose
units look for one to add, and one that has looked, over valid files."""


@dataclass(frozen=True)
class Attempt:
    """One operation some of whose allocations were made to fail."""

    op: Op
    log: str
    """What the kernel said from its start until the script read the log."""
    units: "list[Unit]"
    site: "int | None"

    @property
    def reports(self) -> "list[str]":
        """The injector's reports from inside the library."""
        frame = LIBRARY_FRAME[self.op.operation]
        return [r for r in injected_reports(self.log) if frame in r]


def log_pieces(kernel_log: str) -> "dict[int, str]":
    """Return what follows each numbered checkpoint of *kernel_log*, up to the next one."""
    parts = re.split(rf"^.*\b{CHECKPOINT} (\d+)\s*$", kernel_log, flags=re.MULTILINE)
    return {int(n): text for n, text in zip(parts[1::2], parts[2::2], strict=True)}


def attempts(events: Events, kernel_log: str) -> "list[Attempt]":
    """Return every operation of a method, with its messages and what became of the files."""
    pieces = log_pieces(kernel_log)
    found: "list[Attempt]" = []
    checkpoint, site = 0, None
    for e in events.items:
        if isinstance(e, Log):
            checkpoint = e.checkpoint
        elif isinstance(e, SiteChosen):
            site = e.number
        elif isinstance(e, Op) and e.actor in METHODS:
            chosen = site if e.actor == "override" else None
            found.append(Attempt(e, pieces.get(checkpoint, ""), [], chosen))
        elif isinstance(e, Unit) and found:
            found[-1].units.append(e)
    return found


Files: TypeAlias = "dict[tuple[str, int], tuple[str, int]]"
"""The md5 and the size of each file the script set aside, by place and unit number."""


def _md5(file: Path) -> str:
    return hashlib.md5(file.read_bytes(), usedforsecurity=False).hexdigest()


def kept_files(kept: Path) -> Files:
    """Return the first consumer's files under the script's ``kept/<epoch>`` directory.

    Each was set aside after a dump without a failure, and its counts are checked.
    """
    return {
        (f.parent.name, int(f.name)): (_md5(f), f.stat().st_size)
        for f in kept.glob("*/*")
        if f.name in {"1", "2", "3"}
    }


def whole_sizes(events: Events, kept: Files) -> "dict[int, int]":
    """Return each unit's size once written whole, from the first files that were set aside.

    A unit's size does not change: it follows from its number of counters.
    """
    first = next((e.place for e in events.items if isinstance(e, Kept)), None)
    return {n: size for (place, n), (_, size) in kept.items() if place == first}


def _file_faults(attempt: Attempt, whole: "dict[int, int]") -> "list[str]":
    """Return each file a failed dump left neither as it was, nor whole, nor said to be short."""
    return [
        f"unit {u.number}'s file is neither the old one nor a whole new one, and no line says so"
        for u in attempt.units
        if u.errno is None and u.after != u.before and u.size != whole.get(u.number)
    ]


@dataclass(frozen=True)
class _Said:
    """One line of the library about one unit."""

    unit: int
    error: str
    before: str
    """The log from the library's line before it: what happened to this unit is in there."""
    unread: bool
    """It is the old file that failed, before anything was written."""


def _library_lines(log: str) -> "list[_Said]":
    said, since = [], 0
    for m in _LIBRARY_LINE.finditer(log):
        if m[1] in UNIT_NAMES:
            error = ERRNO_NAMES.get(m[2], m[2])
            said.append(
                _Said(
                    UNIT_NAMES.index(m[1]) + 1, error, log[since : m.start()], "cannot read" in m[0]
                )
            )
        since = m.end()
    return said


def _unexplained(said: _Said, release: str) -> "str | None":
    """Return why a failed allocation cannot have given this unit its error; None if it can.

    The last allocation of the library that failed before the line is the unit's own: the
    library gives a unit up at its first failure, and says so at once.
    """
    if said.error == "ENOMEM":
        return None
    if said.error == "ENFILE" and kernel_version(release) != _ENFILE_KERNEL:
        return "which only 2.6.25 makes of a failed allocation"
    if said.error not in _OTHER_ERRORS:
        return "where the library's own failure is ENOMEM"
    frame = LIBRARY_FRAME["dump-demo"]
    own = [r for r in injected_reports(said.before) if frame in r]
    if own and _OTHER_ERRORS[said.error].search(own[-1]):
        return None
    return "and no report of its own explains it"


def _first_failed(attempt: Attempt) -> "tuple[int, str] | None":
    """Return the first unit a dump did not write, and its error; None if all were written.

    The library names every write that failed, and an old file it could not read. A failed
    allocation of its own it does not name; the file is then as it was. Every dump here
    follows an exercise, so a file that was written has changed. What it names has failed
    even if the file changed: a unit whose old file it cannot read, it must leave alone.
    """
    said = {line.unit: line.error for line in _library_lines(attempt.log)}
    for u in attempt.units:
        if u.errno is not None:
            return u.number, ERRNO_NAMES.get(u.errno, u.errno)
        if u.number in said or u.after == u.before:
            return u.number, said.get(u.number, "ENOMEM")
    return None


def _injector_faults(attempt: Attempt, release: str) -> "list[str]":
    result, reports = attempt.op.result, attempt.reports
    failed = _first_failed(attempt)
    faults = [
        f"unit {line.unit} failed with {line.error}, {why}"
        for line in _library_lines(attempt.log)
        if (why := _unexplained(line, release)) is not None
    ]
    named = {(line.unit, line.error) for line in _library_lines(attempt.log)}
    faults += [
        f"unit {u.number} failed with {u.errno}, and the kernel log has no such line"
        for u in attempt.units
        if u.errno is not None and (u.number, ERRNO_NAMES.get(u.errno, u.errno)) not in named
    ]
    unread = {line.unit for line in _library_lines(attempt.log) if line.unread}
    faults += [
        f"unit {u.number}'s file changed though the library could not read it"
        for u in attempt.units
        if u.number in unread and u.after != u.before
    ]
    if attempt.op.ok:
        if failed is not None:
            faults.append(f"ended with ok, though unit {failed[0]} failed with {failed[1]}")
        return faults
    every = injected_reports(attempt.log)
    if not every:
        return [*faults, f"ended with {result}, and no allocation was reported to fail"]
    bare = _BARE_STATUS.fullmatch(result) is not None
    if not reports:
        # The process or the loader lost an allocation before the library ran. The script
        # opens `dump` before the injector is switched on, so no open can be what failed.
        if any(u.errno is not None or u.after != u.before for u in attempt.units):
            faults.append("changed a file although no failure was the library's")
        if result != "ENOMEM" and not bare:
            faults.append(f"ended with {result}, and no failure was the library's")
        return faults
    if bare and LIBRARY_FRAME[attempt.op.operation] not in every[-1]:
        return faults  # the process lost one after the library's: its message, or its life
    if attempt.op.operation == "load-demo":
        if result != "ENOMEM":
            faults.append(f"ended with {result}, where the library's own failure is ENOMEM")
    elif failed is None:
        faults.append(f"ended with {result}, though every unit was written")
    elif result != failed[1]:
        faults.append(
            f"ended with {result}, where its first failed unit, {failed[0]}, says {failed[1]}"
        )
    return faults


class _Diverged(Exception):  # noqa: N818 -- the report is not what the script would write
    """The report has something else where the script writes a known line."""


@dataclass
class _Walk:
    """The scenario's one epoch, line by line against what the script does.

    Nothing runs beside the script here, so its report can only have one form, given how each
    attempt ended and where each sweep did. Whatever is missing, added or out of place stops
    the walk: an attempt, its files' lines, its recovery, or the state it started from.
    """

    events: Events
    methods: InjectionMethods
    sites: Sites
    kept: Files
    place: int = 0
    files: "str | None" = None
    """What the consumer's files are: None for absent, ``unknown``, or the place of their copy."""
    sweeps: "dict[str, list[Op]]" = field(default_factory=dict)
    """The operations of each sweep, by its name."""

    def _next(self, due: str) -> Event:
        items = self.events.items
        if self.place >= len(items):
            raise _Diverged(f"the report ends where {due} was due")
        self.place += 1
        return items[self.place - 1]

    def _refuse(self, seen: Event, due: str) -> _Diverged:
        return _Diverged(f"line {self.place} is {seen}, where {due} was due")

    def op(self, operation: str, actor: str = "main") -> Op:
        due = f"{actor}'s {operation}"
        e = self._next(due)
        if not isinstance(e, Op) or (e.actor, e.operation) != (actor, operation):
            raise self._refuse(e, due)
        if actor == "main":
            if not e.ok:
                raise self._refuse(e, f"{due} with success")
            if operation in {"dump-demo", "unload-demo"}:
                self.files = "unknown"
        return e

    def aside(self, place: str, *, moved: bool = True) -> None:
        due = Kept(1, "demo", place, moved)
        e = self._next(str(due))
        if e != due:
            raise self._refuse(e, str(due))
        self.files = None if moved else place

    def swept(self, which: str, n: int) -> bool:
        items = self.events.items
        if self.place >= len(items) or not isinstance(items[self.place], Swept):
            return False
        e = self._next("the end of a sweep")
        assert isinstance(e, Swept)
        if (e.which, e.last) != (which, n) or e.left < 1:
            raise self._refuse(e, f"the {which} sweep's end at {n} with a count left over")
        return True

    def attempt(self, method: str, operation: str) -> Op:
        e = self._next("the number of a kernel log checkpoint")
        if not isinstance(e, Log):
            raise self._refuse(e, "the number of a kernel log checkpoint")
        op = self.op(operation, method)
        for n in (1, 2, 3) if operation == "dump-demo" else ():
            u = self._next(f"file {n} of the dump")
            if not isinstance(u, Unit) or u.number != n:
                raise self._refuse(u, f"file {n} of the dump")
            if self.files == "unknown":
                right = u.before != "-"
            else:
                had = "-" if self.files is None else self.kept.get((self.files, n), ("",))[0]
                right = u.before == had
            if not right:
                state = "no file" if self.files is None else f"the file of {self.files}"
                raise self._refuse(u, f"a dump over {state}")
        return op

    def exact_load(self, place: str) -> None:
        self.op("exercise-demo")
        self.op("dump-demo")
        self.aside(place)
        self.op("unload-demo")
        self.aside(f"{place}-unloaded")

    def site(self, number: int) -> None:
        e = self._next(f"call site {number}")
        if not isinstance(e, SiteChosen) or e.number != number:
            raise self._refuse(e, f"call site {number}")

    def loads(self, method: str) -> None:
        self.op("load-lib")
        n, over = 0, False
        while not over:
            n += 1
            op = self.attempt(method, "load-demo")
            if op.ok:
                self.exact_load(f"{method}-load-{n}")
            if method == "sweep":
                self.sweeps.setdefault("load", []).append(op)
                over = self.swept("load", n)
            else:
                over = n == ATTEMPTS
        self.op("load-demo")
        self.exact_load(f"{method}-load-after")
        self.op("unload-lib")

    def dump(self, method: str, place: str, *, moved: bool) -> Op:
        op = self.attempt(method, "dump-demo")
        self.op("dump-demo")
        self.aside(place, moved=moved)
        return op

    def fresh(self) -> None:
        self.op("load-lib")
        n, over = 0, False
        while not over:
            n += 1
            self.op("load-demo")
            self.op("exercise-demo")
            op = self.dump("sweep", f"sweep-fresh-{n}", moved=True)
            self.sweeps.setdefault("fresh", []).append(op)
            self.op("unload-demo")
            self.aside(f"sweep-fresh-{n}-unloaded")
            over = self.swept("fresh", n)
        self.op("unload-lib")

    def seeded(self) -> None:
        self.op("load-lib")
        self.op("load-demo")
        self.op("dump-demo")
        self.aside("sweep-seeded-start", moved=False)
        n, over = 0, False
        while not over:
            n += 1
            self.op("exercise-demo")
            op = self.dump("sweep", f"sweep-seeded-{n}", moved=False)
            self.sweeps.setdefault("seeded", []).append(op)
            over = self.swept("seeded", n)
        self.op("unload-demo")
        self.aside("sweep-seeded-unloaded")
        self.op("unload-lib")

    def dumps(self, method: str) -> None:
        self.op("load-lib")
        self.op("load-demo")
        for n in range(1, ATTEMPTS + 1):
            self.op("exercise-demo")
            self.dump(method, f"{method}-dump-{n}", moved=n % 2 == 1)
        self.op("unload-demo")
        self.aside(f"{method}-dump-unloaded")
        self.op("unload-lib")

    def override(self, kind: str) -> None:
        self.op("load-lib")
        for n in (n for n, (k, _) in enumerate(self.sites.numbered) if k == kind):
            if kind == "load":
                self.site(n)
                if self.attempt("override", "load-demo").ok:
                    self.exact_load(f"site-{n}")
                self.op("load-demo")
                self.exact_load(f"site-{n}-after")
                continue
            for operation in ("load-demo", "exercise-demo", "unload-demo"):
                self.op(operation)
            self.op("load-demo")
            self.op("exercise-demo")
            self.site(n)
            self.dump("override", f"site-{n}", moved=True)
            self.op("unload-demo")
            self.aside(f"site-{n}-unloaded")
        self.op("unload-lib")

    def whole(self) -> None:
        for method in self.methods.load:
            if method == "override":
                self.override("load")
            else:
                self.loads(method)
        for method in self.methods.dump:
            if method == "override":
                self.override("dump")
            elif method == "sweep":
                self.fresh()
                self.seeded()
            else:
                self.dumps(method)
        if self.place < len(self.events.items):
            raise _Diverged(f"{self.events.items[self.place]} follows the last line that was due")


def work_faults(
    events: Events, methods: InjectionMethods, sites: Sites, kept: Files
) -> "tuple[list[str], dict[str, list[Op]]]":
    """Return where the report leaves what the script does, and each sweep's operations.

    A dump's files before it are held against *kept*: those of the copy made just before.
    """
    walk = _Walk(events, methods, sites, kept)
    faults = []
    if events.epochs != [1]:
        faults.append(f"the epochs that ran are {events.epochs}, where one was asked")
    try:
        walk.whole()
    except _Diverged as diverged:
        faults.append(str(diverged))
    return faults, walk.sweeps


def loads_at_most(methods: InjectionMethods, sites: Sites) -> int:
    """Return the most module loads the scenario can make on a guest with these *methods*.

    *sites* are those of the library built for it, each of which the override fails once.
    The lock prover's tables grow with each, a refused one's too, and the newer ``insmod``
    asks the kernel twice when the first time failed.
    """
    loads = 0
    for method in methods.load:
        # The library, then twice each attempt, then a clean load (by site, one after each).
        tries = {"sweep": LOAD_SWEEP_MAX, "override": len(sites.registration)}.get(method, ATTEMPTS)
        loads += 1 + 2 * tries + (tries if method == "override" else 1)
    for method in methods.dump:
        # The fresh sweep loads for each dump; the seeded one loads the library again and once.
        consumers = {"sweep": DUMP_SWEEP_MAX + 2, "override": 2 * len(sites.dump)}
        loads += 1 + consumers.get(method, 1)
    return loads


def _override_faults(
    attempt: Attempt, sites: Sites, lines: "dict[Site, tuple[int, int]]"
) -> "list[str]":
    assert attempt.site is not None
    operation, site = sites.numbered[attempt.site]
    first, last = lines[site]
    said = _OVERRIDE_LINE.findall(attempt.log)
    faults = []
    if not said:
        faults.append(f"{site} was never reached")
    faults += [
        f"{what} at {file}:{line} failed, where {site} was chosen"
        for what, file, line in said
        if (what, file) != (site.operation, site.file) or not first <= int(line) <= last
    ]
    if attempt.op.operation != f"{operation}-demo" or attempt.op.result != "ENOMEM":
        faults.append(f"{site}: {attempt.op.operation} ended with {attempt.op.result}, not ENOMEM")
    faults += [
        f"{site}: unit {u.number}'s file changed though its allocation failed"
        for u in attempt.units
        if u.after != u.before
    ]
    faults += [
        f"{site}: unit {line.unit} failed with {line.error}, not ENOMEM"
        for line in _library_lines(attempt.log)
        if line.error != "ENOMEM"
    ]
    return faults


def allocation_faults(
    events: Events,
    kernel_log: str,
    methods: InjectionMethods,
    sites: Sites,
    lines: "dict[Site, tuple[int, int]]",
    kept: Files,
    release: str,
) -> "list[str]":
    """Return what the library got wrong, and what was owed and never happened.

    *sites* are the call sites of the override library and *lines* where each is
    (:func:`_kmodcov_override.site_lines`), *kept* is what :func:`kept_files` returned, and
    *release* the guest's kernel.
    """
    faults, sweeps = work_faults(events, methods, sites, kept)
    theirs = {id(a.op) for a in attempts(events, kernel_log) if a.reports}
    faults += [
        f"the {which} sweep never failed an allocation of the library"
        for which, ops in sweeps.items()
        if not any(id(op) in theirs for op in ops)
    ]
    whole = whole_sizes(events, kept)
    return faults + attempt_faults(events, kernel_log, methods, sites, lines, whole, release)


def attempt_faults(
    events: Events,
    kernel_log: str,
    methods: InjectionMethods,
    sites: Sites,
    lines: "dict[Site, tuple[int, int]]",
    whole: "dict[int, int]",
    release: str,
) -> "list[str]":
    """Judge each attempt by itself, and say which method never reached the library.

    *whole* is the size of each unit's file once written (:func:`whole_sizes`).
    """
    faults: "list[str]" = []
    credited: "set[tuple[str, str]]" = set()
    reached: "set[int]" = set()
    for a in attempts(events, kernel_log):
        if a.op.actor == "override":
            found = _override_faults(a, sites, lines)
            if not found:
                reached.add(a.site)  # type: ignore[arg-type]
        else:
            found = [*_injector_faults(a, release), *_file_faults(a, whole)]
            if a.reports:
                credited.add((a.op.actor, a.op.operation))
        faults += [f"{a.op.actor}'s {a.op.operation} at {a.op.end} ms {f}" for f in found]
    for operation, named in (("load", methods.load), ("dump", methods.dump)):
        for method in named:
            if method == "override":
                faults += [
                    f"the override never failed {site}"
                    for n, (kind, site) in enumerate(sites.numbered)
                    if kind == operation and n not in reached
                ]
            elif (method, f"{operation}-demo") not in credited:
                faults.append(
                    f"{method} never failed an allocation of the library in a {operation}"
                )
    if methods.spare_leak_detector:
        faults += [
            f"the leak detector spoke: {line}"
            for _, piece in sorted(log_pieces(kernel_log).items())
            for line in piece.splitlines()
            if "kmemleak:" in line
        ]
    return faults


def script_inputs(
    methods: InjectionMethods, sites: Sites, lines: "dict[Site, tuple[int, int]]"
) -> "dict[str, str]":
    """Return the two files ``kmodcov_alloc.sh`` reads: how to fail, and where."""
    settings = {
        "LOAD_METHODS": " ".join(methods.load),
        "DUMP_METHODS": " ".join(methods.dump),
        "SLAB_ONLY": "1" if methods.slab_only else "",
        "SPARE": "1" if methods.spare_leak_detector else "",
        "LOAD_SWEEP_MAX": str(LOAD_SWEEP_MAX),
        "DUMP_SWEEP_MAX": str(DUMP_SWEEP_MAX),
        "ATTEMPTS": str(ATTEMPTS),
    }
    places = [
        f"{kind} {n} {lines[site][0]}-{lines[site][1]}:{site.file}"
        for n, (kind, site) in enumerate(sites.numbered)
    ]
    return {
        "alloc": "".join(f"{name}='{value}'\n" for name, value in settings.items()),
        "sites": "".join(f"{line}\n" for line in places),
    }
