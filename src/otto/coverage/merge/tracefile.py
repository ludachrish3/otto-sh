r"""Read and write tracefiles (lcov's ``.info`` text), and load them into a store.

:func:`read_info` turns a tracefile into one :class:`SourceRecord` per source
path, :func:`write_info` writes such records back out, and
:class:`TracefileLoader` loads a tracefile into a
:class:`~otto.coverage.store.model.CoverageStore`.

The ``.info`` format is stable and well-documented:
https://manpages.ubuntu.com/manpages/focal/man1/geninfo.1.html

Format summary::

    TN:<test name>
    SF:<source file path>
    FN:<start>[,<end>],<function name>
    FNDA:<count>,<function name>
    FNL:<index>,<start>[,<end>]            lcov >= 2.2
    FNA:<index>,<count>,<function name>    lcov >= 2.2
    DA:<line>,<count>[,<checksum>]
    BRDA:<line>,[e]<block>,<branch>,<taken>   taken='-' means never reached
    BRH:<hit>,<found>
    end_of_record

``BRDA``'s block field carries an optional leading ``e``: ``man geninfo``
places it before the *line number* (``BRDA:<exception tag><line
number>,<block number>,...``), but that is wrong — lcov 2.0's own writer
(``lcovutil.pm`` ~5093, ``printf(INFO_HANDLE "BRDA:%u,%s%u,%s,%s\n", $line,
$br->is_exception() ? 'e' : '', $block_id, ...)``) and its own parser
(``lcovutil.pm`` ~4725, ``/^BRDA:(\d+),(e?)(\d+),(.+)$/``) agree the tag
sits between the line number and the block number, exactly where this
module's format summary puts it. "'exception tag' is 'e' if this is a
branch related to exception handling" (``man geninfo``). otto's store has
no exception-branch concept, and these are compiler-synthesised arcs the
product never wrote (observed live: arm64 kernel headers'
``alternative-macros.h`` asm-goto alternatives, pulled into a kmod
product's translation unit) — see ``_parse_block_id`` below.

From lcov 2.2 on, geninfo writes function coverage only as ``FNL``/``FNA``
pairs ("the format of the function coverage data has changed from LCOV 2.2
onward. The tool continues to be able to read the old format but now writes
only the new format", ``man geninfo``). An ``FNL`` is a *leader*: one
function's line range under an index local to its ``SF:`` record (lcov
2.3.1 ``lcovutil.pm`` numbers them from 0). Each ``FNA`` is an *alias* of
that leader, a name with its own hit count that shares the leader's lines.
:func:`read_info` folds both forms into the same records.
"""

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from ..store.model import (
    BranchHits,
    CoverageStore,
    FileRecord,
    FunctionRecord,
)

if TYPE_CHECKING:
    from ..sources import SourceResolver

logger = logging.getLogger(__name__)

_FN_END_PREFIX = re.compile(r"(\d+),")


@dataclass
class FunctionHit:
    """One ``FNDA:`` record: hit count for a named function."""

    count: int
    name: str


def parse_fn_record(body: str) -> FunctionRecord:
    """Parse the text after ``FN:``.

    lcov 1.x writes ``<start>,<name>``; lcov ≥ 2.0 writes ``<start>,<end>,<name>``.
    A C++ name can itself contain commas (``std::pair<int, char> make(int,
    char)``), so this splits positionally from the left and never on every
    comma: ``start`` up to the first comma; an ``<end>`` only when the remainder
    starts with digits followed by a comma; everything after is the name.
    """
    start_text, _, rest = body.partition(",")
    end: int | None = None
    matched = _FN_END_PREFIX.match(rest)
    if matched is not None:
        end = int(matched.group(1))
        rest = rest[matched.end() :]
    return FunctionRecord(name=rest, start_line=int(start_text), end_line=end)


def parse_fnda_record(body: str) -> FunctionHit:
    """Parse the text after ``FNDA:`` — ``<count>,<name>``, split once."""
    count_text, _, name = body.partition(",")
    return FunctionHit(count=int(count_text), name=name)


@dataclass(frozen=True)
class FunctionLines:
    """One lcov 2.2+ ``FNL:`` record: where the function at *index* starts and ends."""

    index: str
    start_line: int
    end_line: int | None


@dataclass(frozen=True)
class IndexedFunctionHit:
    """One lcov 2.2+ ``FNA:`` record: the hit for the function at *index*."""

    index: str
    hit: FunctionHit


def parse_fnl_record(body: str) -> FunctionLines:
    """Parse the text after ``FNL:`` — ``<index>,<start>[,<end>]``."""
    index, _, rest = body.partition(",")
    start_text, _, end_text = rest.partition(",")
    return FunctionLines(
        index=index, start_line=int(start_text), end_line=int(end_text) if end_text else None
    )


def parse_fna_record(body: str) -> IndexedFunctionHit:
    """Parse the text after ``FNA:`` — ``<index>,<count>,<name>`` — splitting twice.

    The name is everything after the second comma, so a C++ name's own commas
    stay in it.
    """
    index, _, rest = body.partition(",")
    return IndexedFunctionHit(index=index, hit=parse_fnda_record(rest))


def _parse_block_id(text: str) -> int | None:
    """Parse a ``BRDA:`` block field, or ``None`` for an exception-tagged branch.

    The field is ``[e]<digits>`` (see the module docstring, and lcov's own
    writer/parser cited there): a leading ``e`` marks the branch as
    exception-handling machinery the compiler synthesised, not a branch the
    product's own source wrote. otto's store has no exception-branch tier,
    so the caller drops the whole record on ``None`` rather than storing it
    under a guessed block id. An untagged id is always plain decimal — no
    fallback base is needed or applied.
    """
    if text.startswith("e"):
        return None
    return int(text)


@dataclass
class SourceRecord:
    """Everything one ``.info`` says about one source path, its records added up.

    A path can appear under more than one ``SF:`` in one file (an
    ``lcov -a`` concatenation, a capture of several objects); the counts add,
    as lcov's own merge adds them. Insertion order is the file's.
    """

    path: str
    lines: dict[int, int] = field(default_factory=dict)
    """``DA``: line number to hit count, summed across records."""
    branches: dict[tuple[int, int, int], int | None] = field(default_factory=dict)
    """``BRDA``: ``(line, block, branch)`` to taken count, ``None`` for never reached in
    any record; exception-tagged branches are dropped (``_parse_block_id``)."""
    functions: dict[str, FunctionRecord] = field(default_factory=dict)
    """``FN`` (or an ``FNA`` alias with its ``FNL`` leader's lines): name to its
    record; the first record of a name wins."""
    function_hits: dict[str, int] = field(default_factory=dict)
    """``FNDA`` (or ``FNA``): name to hit count, summed across records."""

    def add_line(self, line: int, count: int) -> None:
        """Add *count* hits to *line*; counts add."""
        self.lines[line] = self.lines.get(line, 0) + count

    def add_branch(self, line: int, block: int, branch: int, taken: int | None) -> None:
        """Add one branch's *taken* count; ``None`` means never reached.

        Reached in either record is reached, and counts add.
        """
        key = (line, block, branch)
        have = self.branches.get(key)
        if have is None:
            self.branches[key] = taken
        elif taken is not None:
            self.branches[key] = have + taken

    def add_function(self, name: str, start_line: int, end_line: int | None = None) -> None:
        """Record function *name*; the first record of a name wins."""
        if name not in self.functions:
            self.functions[name] = FunctionRecord(
                name=name, start_line=start_line, end_line=end_line
            )

    def add_function_hits(self, name: str, count: int) -> None:
        """Add *count* calls of function *name*; counts add."""
        self.function_hits[name] = self.function_hits.get(name, 0) + count


def record_for(records: dict[str, SourceRecord], path: str) -> SourceRecord:
    """Return the record for *path* in *records*, creating it at the end when absent."""
    record = records.get(path)
    if record is None:
        record = records[path] = SourceRecord(path)
    return record


def merge_records(into: dict[str, SourceRecord], more: dict[str, SourceRecord]) -> None:
    """Add every record of *more* into *into*, by the same rules :func:`read_info` adds by."""
    for path, record in more.items():
        target = record_for(into, path)
        for name, fn in record.functions.items():
            target.add_function(name, fn.start_line, fn.end_line)
        for name, count in record.function_hits.items():
            target.add_function_hits(name, count)
        for line, count in record.lines.items():
            target.add_line(line, count)
        for (line, block, branch), taken in record.branches.items():
            target.add_branch(line, block, branch, taken)


def open_info(path: Path) -> TextIO:
    """Open the tracefile *path* to read as UTF-8, a byte that is not kept as a surrogate escape.

    Every reader of tracefile text opens it here, and every writer writes
    through :func:`write_info_text`, so a source path holding a byte that
    is not UTF-8 survives a read and a write unchanged.
    """
    return path.open(encoding="utf-8", errors="surrogateescape")


def write_info_text(path: Path, text: str) -> None:
    """Write tracefile *text* to *path* by the encoding :func:`open_info` reads."""
    path.write_text(text, encoding="utf-8", errors="surrogateescape")


def read_info(info_path: Path) -> dict[str, SourceRecord]:
    """Read an ``.info`` file into one :class:`SourceRecord` per source path.

    The one tracefile reader: the capture
    (:func:`otto.coverage.capture.model.parse_info`) and the store loader
    (:class:`TracefileLoader`) both consume these records, so a rule about the
    format — what a repeated path means, which branches count — lives here
    once.
    """
    records: dict[str, SourceRecord] = {}
    current: SourceRecord | None = None
    # FNL index to (start, end); the indices are local to one SF: record.
    leaders: dict[str, FunctionLines] = {}
    with open_info(info_path) as f:
        for raw_line in f:
            line = raw_line.strip()
            if line.startswith("SF:"):
                current = record_for(records, line[3:])
                leaders = {}
            elif current is None:
                continue
            elif line.startswith("FNL:"):
                lines = parse_fnl_record(line[4:])
                leaders[lines.index] = lines
            elif line.startswith("FNA:"):
                indexed = parse_fna_record(line[4:])
                hit = indexed.hit
                current.add_function_hits(hit.name, hit.count)
                lines = leaders.get(indexed.index)
                if lines is not None:
                    current.add_function(hit.name, lines.start_line, lines.end_line)
            elif line.startswith("FNDA:"):
                hit = parse_fnda_record(line[5:])
                current.add_function_hits(hit.name, hit.count)
            elif line.startswith("FN:"):
                parsed = parse_fn_record(line[3:])
                current.add_function(parsed.name, parsed.start_line, parsed.end_line)
            elif line.startswith("DA:"):
                parts = line[3:].split(",")
                current.add_line(int(parts[0]), int(parts[1]))
            elif line.startswith("BRDA:"):
                lineno_s, block_s, branch_s, taken = line[5:].split(",")
                block = _parse_block_id(block_s)
                if block is None:
                    continue  # exception-tagged: compiler machinery, not a product branch
                current.add_branch(
                    int(lineno_s), block, int(branch_s), None if taken == "-" else int(taken)
                )
            elif line == "end_of_record":
                current = None
    return records


def write_info(records: dict[str, SourceRecord], path: Path) -> None:
    """Write *records* to *path* as a tracefile :func:`read_info` reads back.

    One block per record in dict order; functions in dict order, line and
    branch keys ascending, each section followed by its found/hit summary.
    """
    out: list[str] = []
    for record in records.values():
        out.append("TN:")
        out.append(f"SF:{record.path}")
        for fn in record.functions.values():
            end = "" if fn.end_line is None else f",{fn.end_line}"
            out.append(f"FN:{fn.start_line}{end},{fn.name}")
        for name, count in record.function_hits.items():
            out.append(f"FNDA:{count},{name}")
        out.append(f"FNF:{len(record.functions)}")
        out.append(f"FNH:{sum(1 for count in record.function_hits.values() if count > 0)}")
        for (line, block, branch), taken in sorted(record.branches.items()):
            out.append(f"BRDA:{line},{block},{branch},{'-' if taken is None else taken}")
        out.append(f"BRF:{len(record.branches)}")
        out.append(f"BRH:{sum(1 for taken in record.branches.values() if taken)}")
        for line, count in sorted(record.lines.items()):
            out.append(f"DA:{line},{count}")
        out.append(f"LF:{len(record.lines)}")
        out.append(f"LH:{sum(1 for count in record.lines.values() if count > 0)}")
        out.append("end_of_record")
    write_info_text(path, "".join(f"{entry}\n" for entry in out))


class TracefileLoader:
    """Load tracefiles into a :class:`~otto.coverage.store.model.CoverageStore` under a tier.

    Tier names are free-form strings.  The loader registers each tier
    with the store on first use so the store's ``tier_order`` reflects
    the data without callers having to pre-declare every tier.

    Each ``SF:`` path goes through *resolver* to its project file; a path it
    cannot place keeps its raw value, and the resolver alone logs it.
    With no resolver every path is kept as written.

    Example::

        store = CoverageStore(tier_order=["unit", "manual"])
        loader = TracefileLoader(store, SourceResolver(project_root))

        loader.load("unit_tests.info", "unit")
        loader.load("manual.info", "manual")
    """

    def __init__(self, store: CoverageStore, resolver: "SourceResolver | None" = None) -> None:
        self.store = store
        self.resolver = resolver

    def load(self, info_path: Path | str, tier: str, run_id: int | None = None) -> int:
        """Load an ``.info`` file into the store under *tier*.

        Returns the number of source files loaded.

        Optional run id credited for every DA line with a nonzero count.
        """
        info_path = Path(info_path)
        logger.info("Loading %s as %s coverage", info_path.name, tier)
        self.store.register_tier(tier)

        records = read_info(info_path)
        for raw_path, record in records.items():
            resolved = self.resolver.resolve(raw_path) if self.resolver else None
            current_file: FileRecord = self.store.get_or_create_file(
                path=resolved or Path(raw_path)
            )

            for name, parsed in record.functions.items():
                if name not in current_file.functions:
                    current_file.functions[name] = parsed
            for name, count in record.function_hits.items():
                fn = current_file.functions.get(name)
                if fn is None:
                    logger.warning(
                        "hits for %s in %s have no FN or FNL record; keeping its count at line 0",
                        name,
                        current_file.path,
                    )
                    fn = current_file.get_or_create_function(name)
                fn.hits.add(tier, count)

            for lineno, count in record.lines.items():
                lr = current_file.get_or_create_line(lineno)
                lr.hits.add(tier, count)
                if run_id is not None and count > 0:
                    lr.run_hits[run_id] = lr.run_hits.get(run_id, 0) + count

            for (lineno, block, branch), taken in record.branches.items():
                reachable = taken is not None
                count = taken or 0
                lr = current_file.get_or_create_line(lineno)
                existing_map = {(b.block, b.branch): b for b in lr.branches}
                key = (block, branch)
                if key not in existing_map:
                    bh = BranchHits(block=block, branch=branch)
                    lr.branches.append(bh)
                    existing_map[key] = bh
                bh = existing_map[key]
                bh.set_reachable(tier, reachable)
                if reachable and count > 0:
                    bh.hits.add(tier, count)

        logger.info("Loaded %d files from %s", len(records), info_path.name)
        return len(records)
