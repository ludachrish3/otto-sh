"""What the chaos lane's guest script saw, and what it should have.

``kmodcov_chaos.sh`` writes ``events``: every operation with its times and its result, what
became of each counter file of a watched dump, and where the counter files were taken away.
Nothing is judged on the guest. Here :func:`event_faults` holds the results against the
errors the reference allows and each failed dump against what it left, :func:`vacuous`
says which epochs never met their fault, :func:`missing_work` which epochs and counter files
the report should have and has not, and :func:`expected_counts` replays the consumers' own
operations to say what every kept file must count.
"""

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import TypeAlias

from tests._fixtures.kmodcov_errors import allowed
from tests.e2e.cov._kmodcov_rounds import PER_RUN

CONTENTION = {
    "writers": ({"dump-demo", "reset-demo", "dump-demo2", "reset-demo2"}, {"dump-demo"}),
    "two-consumers": ({"load-demo2", "unload-demo2"}, {"dump-demo"}),
    "churn": ({"churn-create", "churn-fill", "churn-delete"}, {"dump-demo"}),
    "removed": ({"remove-dir"}, {"dump-demo"}),
}
"""Per scenario, what the others do and what of the main process it must overlap. A removal
counts only when it ended well: the script starts none without a directory to remove."""

WATCHING = {"full", "read-only", "removed"}
"""The scenarios whose dumps report what became of each file, until the last recovery."""

REMOVE_RESULTS = {"ok", "ENOENT", "ENOTEMPTY"}
"""How a removal beside a dump may end: the library makes the directories again meanwhile."""

FULL_ERRNO = "28"
READ_ONLY_ERRNO = "30"
ERRNO_NAMES = {"2": "ENOENT", "12": "ENOMEM", "23": "ENFILE", "28": "ENOSPC", "30": "EROFS"}
METHODS = ("sweep", "filter", "module", "override")
"""The actors whose allocations are made to fail; :mod:`_kmodcov_alloc_judge` judges theirs."""

_LIBRARY_OPERATIONS = ("load", "dump", "reset", "unload")

RACED_DUMP = "raced-dump-"
"""How the places start whose unload ran beside dumps; its number follows."""


def kernel_version(release: str) -> "tuple[int, ...]":
    """Return the first three numbers of a kernel *release*, as a tuple that compares."""
    return tuple(int(n) for n in re.findall(r"\d+", release)[:3])


def open_can_be_invalid(release: str) -> bool:
    """Whether opening a control file that is going away fails with EINVAL on this kernel."""
    return kernel_version(release) < (2, 6, 23)


@dataclass(frozen=True)
class Op:
    """One operation of one actor."""

    epoch: int
    actor: str
    operation: str
    start: int
    end: int
    result: str

    @property
    def ok(self) -> bool:
        return self.result == "ok"

    def overlaps(self, other: "Op | Witness") -> bool:
        """Whether each began before the other ended; a tie at one timestamp proves nothing.

        One that began and ended in the same step of the clock overlaps what began in an
        earlier step and ended in a later one.
        """
        return self.start < other.end and other.start < self.end


@dataclass(frozen=True)
class Unit:
    """What one watched dump did to one counter file."""

    epoch: int
    number: int
    before: str
    after: str
    size: "int | None"
    errno: "str | None"

    @property
    def state(self) -> str:
        """``written``, ``kept`` (the write never reached the file) or ``short``."""
        if self.errno is None:
            return "written"
        if self.after == self.before and self.after != "-":
            return "kept"
        return "short"


@dataclass(frozen=True)
class Witness:
    """The time over which something other than the library saw the fault."""

    epoch: int
    what: str
    start: int
    end: int


@dataclass(frozen=True)
class Kept:
    """A quiet place where a consumer's counter files were set aside."""

    epoch: int
    consumer: str
    place: str
    moved: bool = True
    """Whether they were taken away; a copy leaves the consumer's own where they are."""


@dataclass(frozen=True)
class Begin:
    """An operation is about to start; the line of its end comes later."""

    epoch: int
    actor: str
    operation: str


@dataclass(frozen=True)
class Swept:
    """A sweep is over: its *last* operation left some of its count over."""

    epoch: int
    which: str
    """``load``, or for a dump the state it always started from: ``fresh`` or ``seeded``."""
    last: int
    left: int


@dataclass(frozen=True)
class Log:
    """The kernel's messages about the next operation follow this checkpoint."""

    epoch: int
    checkpoint: int


@dataclass(frozen=True)
class SiteChosen:
    """The next operation fails at this call site of the library."""

    epoch: int
    number: int


@dataclass
class Dump:
    """A watched dump: the operation and what it did to each file."""

    op: Op
    units: "list[Unit]" = field(default_factory=list)
    witness: "Witness | None" = None
    """The one written right after it, over a time that holds the whole dump."""

    def saw(self, *what: str) -> bool:
        """Whether its witness says one of *what*."""
        return self.witness is not None and self.witness.what in what


Event: TypeAlias = "Op | Unit | Witness | Kept | Log | SiteChosen | Begin | Swept"


@dataclass(frozen=True)
class Events:
    """The whole report."""

    items: "list[Event]"
    end: "str | None"
    stray: "list[str]"

    @property
    def ops(self) -> "list[Op]":
        return [e for e in self.items if isinstance(e, Op)]

    @property
    def epochs(self) -> "list[int]":
        return sorted({e.epoch for e in self.items})

    @property
    def checkpoints(self) -> int:
        """How many numbered lines the script says it wrote to the kernel log."""
        return int((self.end or "done 0 0").split()[2])

    def watched(self) -> "list[Dump]":
        """Return every operation that files' lines follow, with those lines."""
        dumps: "list[Dump]" = []
        last: "Op | None" = None
        for e in self.items:
            if isinstance(e, Op) and e.actor in {"main", *METHODS}:
                last = e
            elif isinstance(e, Unit) and last is not None:
                if not dumps or dumps[-1].op is not last:
                    dumps.append(Dump(last))
                dumps[-1].units.append(e)
            elif isinstance(e, Witness) and dumps and dumps[-1].op is last:
                whole_dump = e.start <= last.start and last.end <= e.end
                dumps[-1].witness = e if whole_dump else None
        return dumps

    def before_recovery(self, place: str = "recovered") -> "list[Event]":
        """Return what came before a recovery's files were set aside at *place*; all, if none was.

        The first recovery's is ``recovered``, the second's ``recovered-again``.
        """
        for at, e in enumerate(self.items):
            if isinstance(e, Kept) and e.place == place:
                return self.items[:at]
        return self.items

    def whole_sizes(self) -> "dict[int, int]":
        """Return each unit's size once written whole; empty where nothing was recovered.

        That is what the first recovery left, whose counts are decoded. A unit's size does not
        change: it follows from its number of counters.
        """
        before = self.before_recovery()
        if len(before) == len(self.items):
            return {}
        dumps = Events(before, None, []).watched()
        return {u.number: u.size for u in dumps[-1].units if u.size} if dumps else {}

    def spans(self) -> "list[Span]":
        """Return every operation that said when it began, with where both its lines are."""
        begun: "dict[tuple[int, str, str], int]" = {}
        found: "list[Span]" = []
        for place, e in enumerate(self.items):
            if isinstance(e, Begin):
                begun[(e.epoch, e.actor, e.operation)] = place
            elif isinstance(e, Op):
                first = begun.pop((e.epoch, e.actor, e.operation), None)
                if first is not None:
                    found.append(Span(e, first, place))
        return found


@dataclass(frozen=True)
class Span:
    """An operation and the places in the report of the lines that say it begins and ended.

    Every actor appends to the one report, so the order of its lines is the order in which
    they were written: it settles what the clock, with its steps of 10 ms, leaves open.
    """

    op: Op
    first: int
    last: int

    def met(self, other: "Span") -> bool:
        """Whether each began before the other ended, by the lines and not against the clock."""
        a, b = self.op, other.op
        apart = a.start > b.end or b.start > a.end
        return not apart and self.first < other.last and other.first < self.last


def _dash(text: str) -> "str | None":
    return None if text == "-" else text


def _event(words: "list[str]") -> "Event | None":
    match words:
        case ["op", epoch, actor, operation, start, end, result]:
            return Op(int(epoch), actor, operation, int(start), int(end), result)
        case ["unit", epoch, number, before, after, size, errno]:
            whole = None if size == "-" else int(size)
            return Unit(int(epoch), int(number), before, after, whole, _dash(errno))
        case ["witness", epoch, what, start, end]:
            return Witness(int(epoch), what, int(start), int(end))
        case ["kept" | "copied", epoch, consumer, place]:
            return Kept(int(epoch), consumer, place, moved=words[0] == "kept")
        case ["begin", epoch, actor, operation]:
            return Begin(int(epoch), actor, operation)
        case ["swept", epoch, which, last, left]:
            return Swept(int(epoch), which, int(last), int(left))
        case ["log", epoch, checkpoint]:
            return Log(int(epoch), int(checkpoint))
        case ["site", epoch, number]:
            return SiteChosen(int(epoch), int(number))
    return None


def parse_events(text: str) -> Events:
    """Read the script's report; a last line without its newline is still being written."""
    items: "list[Event]" = []
    stray: "list[str]" = []
    end = None
    for line in text.splitlines(keepends=True):
        if not line.endswith("\n"):
            break
        words = line.split()
        if words[:1] in (["done"], ["stopped"]):
            end = line.strip()
            continue
        try:
            event = _event(words)
        except ValueError:
            event = None
        if event is None:
            stray.append(line.strip())
        else:
            items.append(event)
    return Events(items, end, stray)


def judge_running(text: str, elapsed_s: float, budget_s: float, epochs: int) -> "str | None":
    """Return why the run has failed, or None while it goes on or once it is done as asked."""
    events = parse_events(text)
    if events.stray:
        return f"the script reported {events.stray[0]!r}"
    if events.end is None:
        if elapsed_s > budget_s:
            return f"nothing new for {elapsed_s:.0f} s in epoch {max(events.epochs, default=0)}"
        return None
    if events.end.split()[:2] != ["done", str(epochs)]:
        return f"{events.end!r}, where {epochs} epochs were asked"
    return None


def _may_end_with(op: Op, scenario: str, release: str) -> bool:
    if op.operation == "remove-dir":
        return op.result in REMOVE_RESULTS
    kind = op.operation.split("-", 1)[0]
    if kind not in _LIBRARY_OPERATIONS or op.result not in allowed(kind, scenario):
        return False
    # A load may still say it: that is the module loader's, and of other kernels.
    from_open = kind in {"dump", "reset"} and op.result == "EINVAL"
    return not from_open or open_can_be_invalid(release)


def _result_faults(events: Events, scenario: str, release: str) -> "Iterator[str]":
    for op in events.ops:
        if op.ok or op.actor in METHODS or _may_end_with(op, scenario, release):
            continue
        yield f"epoch {op.epoch}: {op.actor}'s {op.operation} ended with {op.result}"


def _unit_faults(events: Events, scenario: str) -> "Iterator[str]":
    """Say which dump did not report on its three files, in the library's order."""
    seen = {id(d.op): d for d in events.watched()}
    recoveries = {
        e.epoch: place
        for place, e in enumerate(events.items)
        if isinstance(e, Kept) and e.place.startswith("recovered")
    }
    for place, e in enumerate(events.items):
        if not isinstance(e, Op):
            continue
        # The script watches every dump up to the last recovery; the ones after it are plain.
        watched = scenario in WATCHING and e.actor == "main" and place < recoveries.get(e.epoch, 0)
        owed = e.operation == "dump-demo" and (watched or e.actor in METHODS)
        numbers = [u.number for u in seen[id(e)].units] if id(e) in seen else []
        if numbers != [1, 2, 3] and (owed or numbers):
            yield f"epoch {e.epoch}: {e.operation} at {e.end} ms reports on the files {numbers}"


def _dump_faults(events: Events, scenario: str) -> "Iterator[str]":
    whole = events.whole_sizes()
    for dump in events.watched():
        if dump.op.actor in METHODS:
            continue
        where = f"epoch {dump.op.epoch}, dump at {dump.op.end} ms"
        first = next((u.errno for u in dump.units if u.errno is not None), None)
        want = "ok" if first is None else ERRNO_NAMES.get(first, first)
        if dump.op.result != want:
            yield f"{where} ended with {dump.op.result}, where its first failed unit says {want}"
        for u in dump.units:
            # Only the library touches the files of `full`, and it has no reason to delete one.
            gone = scenario == "full" and u.before != "-" and u.size is None
            if gone:
                yield f"{where}: unit {u.number} had a file, and after the dump it has none"
            if u.errno is None:
                removed = scenario == "removed" and u.size is None
                if u.number in whole and u.size != whole[u.number] and not (removed or gone):
                    yield (
                        f"{where}: unit {u.number} did not fail and left {u.size} bytes, "
                        f"not {whole[u.number]}"
                    )
                continue
            if ERRNO_NAMES.get(u.errno) not in allowed("dump", scenario):
                yield f"{where}: unit {u.number} failed with {u.errno}"
            if u.errno == READ_ONLY_ERRNO and u.state != "kept" and u.before != "-":
                yield f"{where}: unit {u.number} changed on a read-only file system"
            if u.state == "short" and u.size is not None and u.size == whole.get(u.number):
                yield f"{where}: unit {u.number} failed and yet left a whole new file"


def event_faults(events: Events, scenario: str, release: str) -> "list[str]":
    """Return every result the scenario does not allow and every failed dump that lies.

    A dump goes on past a unit it could not write and returns the first error, so its
    result is the first failed unit's, in the library's order. *release* is the guest's
    kernel, since an old one has an answer of its own.
    """
    strays = [f"the script reported {line!r}" for line in events.stray]
    return [
        *strays,
        *_result_faults(events, scenario, release),
        *_unit_faults(events, scenario),
        *_dump_faults(events, scenario),
    ]


def _a_dump_raced(events: Events, release: str) -> bool:
    """Whether a dump was under way while its consumer went, by the clock or by its answer.

    ENODEV answers only a dump that had found the file when the consumer left: from the
    library or, once the file is removed, from the kernel, which says EINVAL before 2.6.23.
    One that found no file to open (ENOENT, EACCES) never reached the library, whatever the
    clock says.
    """
    answers = {"ENODEV", "EINVAL"} if open_can_be_invalid(release) else {"ENODEV"}
    dumps = [
        o for o in events.ops if o.operation == "dump-demo" and o.result not in {"ENOENT", "EACCES"}
    ]
    unloads = [o for o in events.ops if o.operation == "unload-demo"]
    return any(d.result in answers or d.overlaps(u) for d in dumps for u in unloads)


def _a_load_raced(events: Events) -> bool:
    """Whether a load was under way during an unload, by the clock or by its answer.

    A load that was refused (EEXIST) can have found the module before it began to go, so it
    counts only when its first line lies between the unload's two, and the clock does not deny
    it. It found the module that was going, and not the next one, when the clock has the two
    overlap or its last line comes before the first one of the load that brought the module
    back.

    A load that began before the unload, by their lines, and succeeded was waiting beside it:
    the module was there until the unload took it away. A clock in steps of 10 ms shows few of
    these.
    """
    spans = events.spans()
    loads = [s for s in spans if s.op.operation == "load-demo2"]
    for unload in (s for s in spans if s.op.operation == "unload-demo2"):
        back = next((s for s in loads if s.op.ok and s.last > unload.first), None)
        for load in loads:
            beside = load.op.overlaps(unload.op)
            if load.op.result != "EEXIST":
                around = load.first < unload.first < load.last and load.met(unload)
                raced = beside or (load.op.ok and around)
            else:
                before_back = back is not None and load.last < back.first
                inside = load.first > unload.first and load.met(unload)
                raced = inside and (beside or before_back)
            if raced:
                return True
    return False


def _the_loads_met(events: Events) -> bool:
    """Whether two loads that succeeded, one of each consumer, were under way at one moment.

    It shows that the two load commands overlapped, not that both were in the library at once.
    """
    spans = [s for s in events.spans() if s.op.ok]
    ours = [s for s in spans if (s.op.actor, s.op.operation) == ("main", "load-demo")]
    theirs = [s for s in spans if (s.op.actor, s.op.operation) == ("pair", "load-demo2")]
    return any(a.met(b) for a in ours for b in theirs)


def _contention_met(ops: "list[Op]", scenario: str) -> bool:
    """Whether a contender was at work while a dump was under way, by the clock.

    It shows that the two commands overlapped. For ``removed`` it does not show that the
    directory went between the library's own steps: only an ENOENT can, and it is rare.
    """
    theirs, ours = CONTENTION[scenario]
    others = [
        o
        for o in ops
        if o.actor != "main" and o.operation in theirs and (o.ok or o.operation != "remove-dir")
    ]
    mine = [o for o in ops if o.actor == "main" and o.operation in ours]
    return any(a.overlaps(b) for a in mine for b in others)


def _met_its_fault(events: Events, scenario: str, release: str) -> "list[str]":
    if scenario == "allocation-failure":
        return []  # owed by method, not by epoch: _kmodcov_alloc_judge
    if scenario in CONTENTION:
        faults = []
        if not _contention_met(events.ops, scenario):
            faults.append(f"no {'/'.join(sorted(CONTENTION[scenario][0]))} overlapped a dump")
        if scenario == "two-consumers" and not _the_loads_met(events):
            faults.append("the two consumers were never loaded at the same moment")
        return faults
    if scenario == "unload-races":
        races = {"a dump": _a_dump_raced(events, release), "a load": _a_load_raced(events)}
        return [f"there was not {what} during the unload" for what, met in races.items() if not met]
    errno = {"full": FULL_ERRNO, "read-only": READ_ONLY_ERRNO}[scenario]
    met = [
        d.saw(scenario) and len(d.units) == 3 and all(u.errno == errno for u in d.units)
        for d in events.watched()
    ]
    if scenario == "full":
        # The first one finds no files, so there is nothing it could free: it must fail. Whether
        # a later one does is luck, so none can stand in for it. What a later one owes is the
        # attempt: three whole files to rewrite, on a disk that was full when it began, and a
        # recovery after it, whose counts say that the library came through.
        faults = []
        if met[:1] != [True]:
            faults.append("the first dump onto the full disk did not fail for every unit")
        contested = _between_the_recoveries(events)
        if not any(len(had) == 3 and d.saw("full", "full-before") for d, had in contested):
            faults.append(
                "between the two recoveries no dump onto a disk full from its start had three "
                "whole files to rewrite"
            )
        return faults
    return [] if any(met) else [f"no dump failed for every unit while the disk was {scenario}"]


def _rewrites(events: Events) -> "Iterator[tuple[Dump, list[Unit]]]":
    """Give each watched dump with those of its units whose file was a whole one before it.

    A file is whole at the size the first recovery left (:meth:`Events.whole_sizes`), when a
    dump of the report wrote it so.
    """
    whole = events.whole_sizes()
    written: "dict[tuple[int, str], int | None]" = {}
    for dump in events.watched():
        had = [
            u
            for u in dump.units
            if u.number in whole and written.get((u.number, u.before)) == whole[u.number]
        ]
        yield dump, had
        written.update({(u.number, u.after): u.size for u in dump.units if u.errno is None})


def _between_the_recoveries(events: Events) -> "list[tuple[Dump, list[Unit]]]":
    """Return those of :func:`_rewrites` between an epoch's recoveries; none where one is missing.

    What was whole before them is read from the epoch's start, where the files were written.
    """
    first, second = events.before_recovery(), events.before_recovery("recovered-again")
    if not len(first) < len(second) < len(events.items):
        return []
    began_between = {id(e) for e in second[len(first) :]}
    return [r for r in _rewrites(Events(second, None, [])) if id(r[0].op) in began_between]


def files_lost(events: Events) -> int:
    """Return how many valid counter files the full disk cost, over all epochs.

    One and the same dump must show all of it: the unit failed for want of space, the file it
    had was a whole one, and what it left is smaller. The error itself says that the disk was
    full; whether ``df`` caught the moment does not matter. A file that a later dump wrote whole
    again can be lost again, and counts again. One that is gone altogether is a fault
    (:func:`event_faults`) and not counted here.
    """
    whole = events.whole_sizes()
    return sum(
        u.errno == FULL_ERRNO and u.size is not None and u.size < whole[u.number]
        for _, had in _rewrites(events)
        for u in had
    )


def rare_cases(events: Events, scenario: str) -> "dict[str, int]":
    """Return how often *scenario* reached the case that only luck brings, by record field.

    No run owes one. The counts go on record so that it stays visible how often they are
    reached at all.
    """
    if scenario == "full":
        return {"files_lost": files_lost(events)}
    if scenario == "removed":
        dumps = [o for o in events.ops if o.operation == "dump-demo"]
        return {"dumps_enoent": sum(o.result == "ENOENT" for o in dumps)}
    return {}


def vacuous(events: Events, scenario: str, release: str) -> "list[str]":
    """Return what the run never put to the test: an epoch without its fault proves nothing."""
    return [
        f"epoch {n}: {why}"
        for n in events.epochs
        for why in _met_its_fault(
            Events([e for e in events.items if e.epoch == n], None, []), scenario, release
        )
    ]


Place: TypeAlias = "tuple[str, str]"
"""A consumer and the name of a place where its counter files are set aside."""

_BOTH = [(c, p) for p in ("settled", "unloaded") for c in ("demo", "demo2")]


def places_owed(events: Events, scenario: str, epochs: int) -> "dict[int, list[Place]]":
    """Return the places each epoch must have set counter files aside at, by scenario.

    Only those of ``unload-races`` follow from what the epoch did: one per unload that ran
    beside dumps. ``allocation-failure`` has its own (``_kmodcov_alloc_judge.work_faults``).
    """
    owed: "dict[int, list[Place]]" = {}
    for n in range(1, epochs + 1):
        if scenario == "unload-races":
            unloads = [
                o
                for o in events.ops
                if o.epoch == n and o.actor == "main" and o.ok
                if o.operation == "unload-demo"
            ]
            races = range(1, max(len(unloads), 1) + 1)
            owed[n] = [*(("demo", f"{RACED_DUMP}{i}") for i in races), ("demo2", "raced-load")]
            continue
        own: "list[Place]" = []
        if scenario == "two-consumers":
            own = [("demo", f"beside-{i}") for i in range(1, 6)]
        elif scenario in {"full", "read-only", "removed"}:
            own = [("demo", "recovered")]
        if scenario == "full":
            own.append(("demo", "recovered-again"))
        owed[n] = [*own, *_BOTH]
    return owed


def missing_work(events: Events, owed: "dict[int, list[Place]]") -> "list[str]":
    """Return every epoch and every place that is missing, or there and not owed."""
    faults = []
    if events.epochs != sorted(owed):
        ran = ", ".join(map(str, events.epochs)) or "none"
        faults.append(f"the epochs that ran are {ran}, where 1 to {max(owed)} were asked")
    for n, places in owed.items():
        want = Counter(places)
        got = Counter(
            (e.consumer, e.place) for e in events.items if isinstance(e, Kept) and e.epoch == n
        )
        for verb, places_ in (("no", want - got), ("unexpected", got - want)):
            faults += [f"epoch {n}: {verb} counter files of {c} at {p}" for c, p in places_]
    return faults


class _Consumer:
    """What one consumer's counters hold: init, exercise and exit runs, by the library's rules."""

    def __init__(self) -> None:
        self.loaded = False
        self.counts: "Counter[str] | None" = Counter()
        self.pending = False
        self.file: "Counter[str] | None" = Counter()

    def _seed(self) -> None:
        if self.pending:
            known = self.counts is not None and self.file is not None
            self.counts = self.counts + self.file if known else None  # type: ignore[operator]
        self.pending = False

    def apply(self, kind: str, *, main: bool) -> None:
        if kind == "load":
            self.loaded, self.pending, self.counts = True, True, Counter(init=1)
        elif not self.loaded:
            return  # a late write that reached a consumer already unlisted counts nothing
        elif kind == "exercise":
            if self.counts is not None:
                self.counts["exercise"] += 1
        elif kind == "reset":
            # Another process's reset may have fallen anywhere in what ran beside it.
            self.counts, self.pending = (Counter() if main else None), False
        elif kind == "dump":
            self._seed()
            self.file = None if self.counts is None else Counter(self.counts)
        elif kind == "unload":
            if self.counts is not None:
                self.counts["exit"] += 1
            self._seed()
            self.file, self.loaded = self.counts, False


def _in_effect_order(ops: "list[Op | Kept]") -> "list[Op | Kept]":
    """Put an unload before the load that raced it, and count a shared load once.

    A load succeeds only once the old module is gone, but the line of the unload can still
    be written after the load's: a second load with no unload before it says so. Of two
    loads of one file at once, newer kernels (seen on 6.17) do one and answer both with
    its result.
    """
    ordered: "list[Op | Kept]" = []
    loads: "list[Op]" = []
    for e in ops:
        if isinstance(e, Op) and e.operation == "load-demo2":
            if any(o.epoch == e.epoch and o.overlaps(e) for o in loads):
                continue
            loads.append(e)
        ordered.append(e)
    loaded = False
    for i, e in enumerate(ordered):
        if not isinstance(e, Op) or e.operation not in {"load-demo2", "unload-demo2"}:
            continue
        if e.operation == "unload-demo2":
            loaded = False
        elif not loaded:
            loaded = True
        else:
            late = (
                j
                for j, o in enumerate(ordered[i:], i)
                if isinstance(o, Op) and o.operation == "unload-demo2"
            )
            j = next(late, None)
            if j is not None:
                ordered.insert(i, ordered.pop(j))
                loaded = False
    return ordered


def expected_counts(events: Events) -> "dict[Kept, Counter[str] | None]":
    """Return what each kept set of files must count, in runs of init, exercise and exit.

    None where a concurrent reset leaves it open; the script keeps no files there. The
    consumers carry over from epoch to epoch as they do on the guest.
    """
    consumers = {"demo": _Consumer(), "demo2": _Consumer()}
    found: "dict[Kept, Counter[str] | None]" = {}
    relevant = [e for e in events.items if isinstance(e, Kept) or (isinstance(e, Op) and e.ok)]
    for e in _in_effect_order(relevant):  # type: ignore[arg-type]
        if isinstance(e, Kept):
            consumer = consumers[e.consumer]
            found[e] = consumer.file
            if e.moved:
                consumer.file = Counter()
            continue
        kind, _, name = e.operation.partition("-")
        if name in consumers:
            consumers[name].apply(kind, main=e.actor == "main")
    return found


def wanted_lines(kept: Kept, runs: "Counter[str]") -> "dict[tuple[str, int], set[int]]":
    """Return the counts each named line may have in the files of *kept*, given its *runs*.

    That is one number, but for the exit's line where the unload ran beside dumps. A dump adds
    the live counters and then clears them, so an exit that runs between the two is lost:
    the library's rule for work beside a dump. Each such unload has files of its own, so the
    line counts one or none. Every other unload has it exactly.
    """
    wanted = {}
    for kind, lines in PER_RUN.items():
        open_ = kind == "exit" and kept.place.startswith(RACED_DUMP)
        for where, each in lines.items():
            wanted[where] = {n * each for n in ({0, 1} if open_ else {runs.get(kind, 0)})}
    return wanted
