"""Coverage data model.

This is the core of the coverage module — everything else feeds into or
reads from these types.  The model is deliberately independent of gcov,
lcov, or coverage.py internals.

Coverage tiers are *names* — free-form strings like ``"system"``,
``"unit"``, ``"manual"``, or anything a user wires up on the command
line.  ``LineHits`` and ``BranchHits`` store per-tier counts in dicts
keyed by tier name, so adding a new tier requires no changes to the
model.  A :class:`CoverageStore` also carries a ``tier_order`` list that
defines the precedence of tiers for presentation purposes (first =
highest precedence).
"""

import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, get_args

from typing_extensions import final

from ...layout import product_label
from ..formats import STORE_READ_VERSIONS, STORE_WRITE_VERSIONS, found_version_label

TIER_SYSTEM = "system"
"""Conventional tier name used by the merged .gcda pipeline.

Any string is a valid tier name; this constant spares callers a string
literal when they mean the canonical system-coverage tier.
"""

[STORE_FORMAT_VERSION] = STORE_WRITE_VERSIONS
"""``store.json`` schema version, bumped on breaking on-disk changes.

Version 2 is the first version to carry an explicit ``"format"`` key —
introduced alongside a run-table field/key rename that shortened every
per-record and per-line name (JSON keys and the record class/attribute
names alike) by dropping a now-redundant qualifying word.  Version 3
renames the run table's git-anchor field from ``pin`` to
``base_commit``, matching the same rename on the capture artifact it is
sourced from.  Version 4 adds the report-level config surface: top-level
``thresholds`` (high/medium render cutoffs from ``[coverage.report]``),
``stat_types`` (the type-extensible stats vocabulary — ``line``,
``branch``, and the reserved ``decision`` slot), plus an explicit
per-run ``host`` identity and a reserved per-line ``ticket`` slot.
Version 5 turns the reserved per-line ``ticket`` slot into a list (a
commit may name several tickets) and adds a top-level ``tickets`` table.
Version 6 adds the manual-override surface: a top-level ``overrides``
table (one row per asserted entry from ``.otto/coverage-overrides.toml``),
a top-level ``overrides_file_active`` flag (true whenever an override file
is configured and loaded, independent of whether it carries any asserted
entries — added before v6 shipped, so no further bump), and a per-line
``asserted`` map (tier -> override-entry ids) marking lines whose only
hits in that tier are override-sourced.
Version 7 adds the exclusion-filter surface: a per-file
``branch_excluded_lines`` list (lines whose branch records were removed
while the line itself still counts), and — more importantly — changes what
the file means: excluded lines are now DELETED from ``lines`` rather than
merely annotated, so every percentage in the file already has them out of
the denominator. Version 7 also carries an additive, optional ``files[].functions``
list (2026-09); absent keys load as no functions, so no bump.
Version 8 adds a per-run ``product`` (the ``<product>`` segment of
``cov/<host>/<product>/``; ``""`` for a synthetic run (a ``--tier`` tracefile)).
Version 9 makes the run ``label`` one product's identity, built by
:func:`run_label` and never passed in: ``<host_id>/<product>`` for a run on a
host, ``<tier>/<product>`` for a unit view, the tier alone for a tracefile.
The host's display name no longer reaches the store. It adds a per-run
``source`` (``run``, ``manual``, ``unit`` or ``tracefile``: which input the
run was folded from) and ``run_dir`` (the run directory an e2e capture came
from; ``""`` for every other source). ``load`` rebuilds each row's label and
refuses a row whose stored label differs, naming the run id.
Version 10 adds the report's breakdown switches: a top-level ``breakdown``
(``{"contexts": bool, "products": bool}``) and a per-line ``product`` map
(product -> tier -> hits, the run hits folded per product), written only with
``products`` on and ``contexts`` off (:attr:`Breakdown.line_products`); with
``contexts`` off no line carries a ``run`` map. Where a line keeps its ``run``
map (``contexts`` on), its products are read from that map
(:meth:`CoverageStore.product_hits`), so nothing is folded on load.
Version 11 gives each branch the same credit a line has: a branch's own ``run``
map (run id -> hits) and, with the same switches, its own ``product`` map, both
written exactly as a line's are (:meth:`RunCredit.credit_dict`). A store of
version 9 or 10 cannot supply them, so ``load`` reads version 11 only.
The version ``save`` writes: the one entry of ``STORE_WRITE_VERSIONS``
(``otto.coverage.formats``), unpacked so that a second write version fails at
import until a writer chooses it. ``load`` accepts only ``STORE_READ_VERSIONS``
and fails loud on anything else, telling the caller to regenerate rather than
mis-reading renamed or reshaped keys.
"""

RunSource = Literal["run", "manual", "unit", "tracefile"]
"""Which report input a run was folded from (store v9).

``run``: an e2e ``capture.json`` from a run directory's ``cov/``; ``manual``: a
committed manual capture; ``unit``: a unit view; ``tracefile``: a ``--tier``
tracefile.
"""

_RUN_SOURCES: list[str] = list(get_args(RunSource))


def run_label(tier: str, host: str, product: str) -> str:
    """Return the label a run carries: one product's identity (store v9).

    ``<host>/<product>`` for a run on a host (the id ``otto monitor`` and
    ``otto test`` print), ``<tier>/<product>`` for a product with no host (a
    unit view), and *tier* alone for a run with neither (a ``--tier``
    tracefile). Both joins are :func:`otto.layout.product_label`.
    """
    if host:
        return product_label(host, product)
    if product:
        return product_label(tier, product)
    return tier


STAT_TYPES: tuple[str, ...] = ("line", "branch", "decision")
"""The type-extensible stats vocabulary (design §6), emitted into
``store.json`` for UI consumers.  ``decision`` is a declared slot with no
producer yet — consumers render "no decision data" until one exists."""


@final
@dataclass(frozen=True)
class Breakdown:
    """Which per-run and per-product breakdowns a report records.

    Both default on. ``contexts`` off drops everything per run; ``products`` off
    drops the per-product counts. Resolved once by
    :func:`otto.coverage.report_config.resolve_breakdown`.
    """

    contexts: bool = True
    products: bool = True

    @property
    def line_products(self) -> bool:
        """Whether each line and branch keeps its own product map (products on, contexts off).

        With run contexts on, a record's products are its run map's (each run
        names its product and tier): the record keeps no copy, in memory or in
        ``store.json``, and :meth:`CoverageStore.product_hits` folds them from
        the run map when they are read.
        """
        return self.products and not self.contexts

    def to_dict(self) -> dict[str, bool]:
        """Return the ``breakdown`` shape ``store.json`` and the report data share."""
        return {"contexts": self.contexts, "products": self.products}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Breakdown":
        """Rebuild a breakdown from :meth:`to_dict`'s shape; a missing switch is on.

        Raises:
            ValueError: A switch is present but not a JSON bool (a hand-edited
                ``"false"`` would otherwise read as true).
        """
        values: dict[str, bool] = {}
        for key in ("contexts", "products"):
            value = d.get(key, True)
            if not isinstance(value, bool):
                raise ValueError(  # noqa: TRY004 — every malformed store.json is the loader's one ValueError
                    f"coverage store breakdown {key} {value!r} is not a bool — "
                    "regenerate with otto cov get/report"
                )
            values[key] = value
        return cls(**values)


@dataclass
class Thresholds:
    """Render thresholds (design §4): ``pct >= high`` green, ``>= medium`` yellow."""

    high: float = 80.0
    medium: float = 70.0

    def to_dict(self) -> dict[str, float]:
        """Return a plain dict representation of thresholds."""
        return {"high": self.high, "medium": self.medium}


@dataclass
class LineHits:
    """Per-tier hit counts for a single line.

    Counts are a dict keyed by tier name.  Absent keys mean zero hits
    for that tier.
    """

    counts: dict[str, int] = field(default_factory=dict)

    def add(self, tier: str, n: int) -> None:
        """Add *n* hits to *tier*."""
        self.counts[tier] = self.counts.get(tier, 0) + n

    def for_tier(self, tier: str) -> int:
        """Hit count for *tier* (0 if the tier has no entry)."""
        return self.counts.get(tier, 0)

    def total(self) -> int:
        """Sum of hits across all tiers."""
        return sum(self.counts.values())

    def is_hit(self, tier: str | None = None) -> bool:
        """Return True if hit in *tier* (or in any tier when ``tier`` is None)."""
        if tier is None:
            return self.total() > 0
        return self.for_tier(tier) > 0

    def merge(self, other: "LineHits") -> None:
        """Additive merge — sum counts for every tier present in *other*."""
        for tier, count in other.counts.items():
            self.add(tier, count)

    def to_dict(self) -> dict[str, int]:
        """Return a plain dict copy of per-tier hit counts."""
        return dict(self.counts)


@dataclass(kw_only=True)
class RunCredit:
    """The runs and products that took a line or a branch: the credit both records carry.

    ``run_hits`` is hits keyed by run id (an index into ``CoverageStore.runs``).
    ``product_hits`` is product -> that product's runs' hits per tier, kept only
    while the per-run map is off (:attr:`Breakdown.line_products`); with it on,
    the products are folded from ``run_hits`` when read. Both are written only
    by :meth:`CoverageStore.credit_run`, and every read of a record's products
    goes through :meth:`CoverageStore.product_hits`.
    """

    run_hits: dict[int, int] = field(default_factory=dict)
    product_hits: dict[str, LineHits] = field(default_factory=dict)

    def merge_credit(self, other: "RunCredit") -> None:
        """Add *other*'s run and product hits to this record's, sharing none of its dicts."""
        for run_id, count in other.run_hits.items():
            self.run_hits[run_id] = self.run_hits.get(run_id, 0) + count
        for product, hits in other.product_hits.items():
            self.product_hits.setdefault(product, LineHits()).merge(hits)

    def credit_dict(self, *, breakdown: Breakdown) -> dict[str, Any]:
        """Return the optional ``run`` and ``product`` keys of this record's JSON shape.

        Each is omitted when empty. ``run`` is written only with *breakdown*'s
        run contexts on, and ``product`` only when it keeps per-record product
        maps (:attr:`Breakdown.line_products`): with run contexts on, the
        ``run`` map already names every product's hits.
        """
        d: dict[str, Any] = {}
        if self.run_hits and breakdown.contexts:
            d["run"] = {str(rid): n for rid, n in self.run_hits.items()}
        if self.product_hits and breakdown.line_products:
            d["product"] = {p: hits.to_dict() for p, hits in self.product_hits.items()}
        return d


@dataclass
class BranchHits(RunCredit):
    """Per-tier hit counts and reachability for one branch.

    Reachability is tri-state per tier:

    - key present, value ``True``  → observed as reachable at least once
    - key present, value ``False`` → observed only as unreachable (lcov ``-``)
    - key absent                  → no data yet for that tier

    Once a tier sees the branch as reachable it stays reachable for that
    tier — merges only flip ``False`` → ``True``, never the other way.
    """

    block: int
    branch: int

    hits: LineHits = field(default_factory=LineHits)
    reachable: dict[str, bool] = field(default_factory=dict)

    @property
    # DEBT(no-tuple-return): composite dict key; wants a hashable NamedTuple.
    # ast-grep-ignore: no-tuple-return
    def branch_id(self) -> tuple[int, int]:
        """``(block, branch)`` tuple that uniquely identifies this branch within a line."""
        return (self.block, self.branch)

    def set_reachable(self, tier: str, reachable: bool) -> None:
        """Record a reachability observation for *tier*.

        If the tier was already marked reachable, keep it reachable.
        Otherwise adopt the new value.
        """
        prev = self.reachable.get(tier, False)
        self.reachable[tier] = prev or reachable

    def is_reachable(self, tier: str | None = None) -> bool | None:
        """Reachability for *tier*, or combined across all tiers when None.

        Returns ``None`` if no data has been recorded for the requested
        tier (or for any tier when ``tier`` is None).
        """
        if tier is None:
            if not self.reachable:
                return None
            return any(self.reachable.values())
        return self.reachable.get(tier)

    def is_hit_for(self, tier: str | None = None) -> bool:
        """Return True if this branch was taken at least once in *tier*."""
        if tier is None:
            return self.hits.is_hit()
        return self.hits.for_tier(tier) > 0

    def merge(self, other: "BranchHits") -> None:
        """Merge *other* into this branch, accumulating hits, credit and reachability."""
        assert self.block == other.block  # noqa: S101 — internal invariant: callers must only merge matching branch keys
        assert self.branch == other.branch  # noqa: S101 — internal invariant: callers must only merge matching branch keys
        self.hits.merge(other.hits)
        for tier, reachable in other.reachable.items():
            self.set_reachable(tier, reachable)
        self.merge_credit(other)

    def to_dict(self, *, breakdown: Breakdown) -> dict[str, Any]:
        """Return this branch's JSON shape, with the credit :meth:`RunCredit.credit_dict` keeps."""
        return {
            "block": self.block,
            "branch": self.branch,
            "hits": self.hits.to_dict(),
            "reachable": dict(self.reachable),
            **self.credit_dict(breakdown=breakdown),
        }


@dataclass
class FunctionRecord:
    """One compiler-reported function: lcov ``FN:`` (start/end line) and ``FNDA:`` (hits).

    Keyed by name in :attr:`FileRecord.functions`. ``end_line`` is ``None`` for
    tracefiles from lcov < 2.0, which emit only the start line.
    """

    name: str
    start_line: int
    end_line: int | None = None
    hits: LineHits = field(default_factory=LineHits)

    def merge(self, other: "FunctionRecord") -> None:
        """Additive on hits; the first-seen start/end lines win."""
        assert self.name == other.name  # noqa: S101 — internal invariant: callers only merge same-named functions
        self.hits.merge(other.hits)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict representation of this function record."""
        return {
            "name": self.name,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "hits": self.hits.to_dict(),
        }


@dataclass
class RunRecord:
    """One coverage run in the report — a capture or a synthetic per-tier load.

    The run table (``CoverageStore.runs``) is derived fresh at report
    time from the capture inputs; ``id`` is the record's index into that
    list.  ``label`` is what the drilldown chip shows and what the report
    groups a context by: :func:`run_label` of the run's tier, host and
    product (v9), which :meth:`CoverageStore.add_run` builds and
    :meth:`CoverageStore.load` checks. ``host`` is the explicit host identity
    (v4).  ``product`` is the product the run's counters came from (v8).
    ``source`` is the input it was folded from, and ``run_dir`` the run
    directory of an e2e (``source="run"``) capture (v9).
    """

    id: int
    tier: str
    label: str
    source: RunSource
    board: str = ""
    # Host id (the capture's board dir name == host.id); "" = no host attribution.
    host: str = ""
    # The <product> segment of cov/<host>/<product>/; "" = a synthetic run
    # (a --tier tracefile), which names no product.
    product: str = ""
    # The run directory an e2e capture came from; "" for every other source.
    run_dir: str = ""
    labs: list[str] = field(default_factory=list)
    captured_at: str = ""
    tester: dict[str, str] | None = None
    ticket: str | None = None
    note: str | None = None
    base_commit: str = ""
    dirty_remap: bool = False
    aging: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict representation of this run."""
        return {
            "id": self.id,
            "tier": self.tier,
            "label": self.label,
            "source": self.source,
            "board": self.board,
            "host": self.host,
            "product": self.product,
            "run_dir": self.run_dir,
            "labs": list(self.labs),
            "captured_at": self.captured_at,
            "tester": self.tester,
            "ticket": self.ticket,
            "note": self.note,
            "base_commit": self.base_commit,
            "dirty_remap": self.dirty_remap,
            "aging": self.aging,
        }


@dataclass(frozen=True)
class TierSources:
    """What one tier's runs were folded from: :meth:`CoverageStore.source_counts`'s row.

    ``runs`` counts the distinct run directories its e2e captures came from;
    ``captures``, ``manual``, ``unit`` and ``tracefiles`` count its run records
    by :data:`RunSource` (``run``, ``manual``, ``unit``, ``tracefile``).
    """

    tier: str
    runs: int
    captures: int
    manual: int
    unit: int
    tracefiles: int

    def describe(self) -> str:
        """Return the nonzero counts in source order, e.g. ``3 capture(s) from 2 run dir(s)``.

        The e2e captures are named with the run directories they came from
        (``runs``), so the two read as one count, never as a sum.
        """
        parts: list[str] = []
        if self.captures:
            parts.append(f"{self.captures} capture(s) from {self.runs} run dir(s)")
        parts.extend(
            f"{n} {noun}"
            for n, noun in [
                (self.manual, "manual capture(s)"),
                (self.unit, "product view(s)"),
                (self.tracefiles, "tracefile(s)"),
            ]
            if n
        )
        return ", ".join(parts)


@dataclass
class TicketRecord:
    """One ticket surfaced by commit-message attribution."""

    id: str
    url: str | None = None
    commits: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict representation of this ticket."""
        return {"id": self.id, "url": self.url, "commits": list(self.commits)}


@dataclass
class OverrideRecord:
    """One asserted manual-coverage entry from the override file.

    ``key`` is the entry's display identity (``ticket:PROJ-412`` /
    ``commit:<full sha>``); ``id`` is the index per-line ``asserted``
    refs point at, so the reason is stored once, not per line.
    """

    id: int
    tier: str
    key: str
    reason: str
    as_of: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict representation of this entry."""
        return {
            "id": self.id,
            "tier": self.tier,
            "key": self.key,
            "reason": self.reason,
            "as_of": self.as_of,
        }


@dataclass
class LineRecord(RunCredit):
    """Coverage data for a single source line."""

    line_number: int
    hits: LineHits = field(default_factory=LineHits)
    branches: list[BranchHits] = field(default_factory=list)

    # Set by the manual-capture validity pass (spec §7): "stale" (anchored
    # evidence no longer matches the current source), "aging" (valid but
    # older than the configured max age), or None (normal).
    state: str | None = None

    # The ids of runs whose evidence for this line was revoked by the
    # manual-validity pass. The runs that took it are ``run_hits`` and
    # ``product_hits`` (:class:`RunCredit`).
    stale_runs: list[int] = field(default_factory=list)

    # Per-line ticket ids (design §6): the ticket(s) named by the commit
    # that last touched this line, per commit-message attribution. A
    # commit may name several tickets, so every one of them owns the
    # line — hence a list, not a single reserved slot.
    ticket: list[str] = field(default_factory=list)

    # Override provenance (manual-overrides spec §3/§5): tier -> ids of the
    # override entries that asserted this line; present only while the
    # tier's sole hits are override-sourced.
    asserted: dict[str, list[int]] = field(default_factory=dict)

    def merge(self, other: "LineRecord") -> None:
        """Merge *other* into this line record, accumulating hits and branch data."""
        assert self.line_number == other.line_number  # noqa: S101 — internal invariant: callers must only merge matching line numbers
        self.hits.merge(other.hits)

        branches = self.get_or_create_branches(b.branch_id for b in other.branches)
        for record, other_branch in zip(branches, other.branches, strict=True):
            record.merge(other_branch)

        self.merge_credit(other)
        for run_id in other.stale_runs:
            if run_id not in self.stale_runs:
                self.stale_runs.append(run_id)

        # Union without duplicates, preserving order: two captures of the
        # same line must not double-count or drop ticket ids.
        for ticket_id in other.ticket:
            if ticket_id not in self.ticket:
                self.ticket.append(ticket_id)

        for tier, ids in other.asserted.items():
            mine = self.asserted.setdefault(tier, [])
            for entry_id in ids:
                if entry_id not in mine:
                    mine.append(entry_id)

    def get_or_create_branches(self, ids: Iterable[tuple[int, int]]) -> list[BranchHits]:
        """Return this line's branches for *ids*, in order, appending an empty one for each absent.

        The one find-or-create of a branch: every insertion and merge goes
        through it. It indexes the branches once per call, so a batch costs one
        pass over the line however many ids it holds, and an id repeated in the
        batch yields the same record.
        """
        index = {b.branch_id: b for b in self.branches}
        found: list[BranchHits] = []
        for block, branch in ids:
            record = index.get((block, branch))
            if record is None:
                record = index[(block, branch)] = BranchHits(block=block, branch=branch)
                self.branches.append(record)
            found.append(record)
        return found

    def to_dict(self, *, breakdown: Breakdown) -> dict[str, Any]:
        """Return this line's JSON shape, the one ``store.json`` and the report data share.

        ``stale_run``, ``ticket`` and ``asserted`` are omitted when empty, and
        ``run`` and ``product`` as :meth:`RunCredit.credit_dict` says, for the
        line and for each of its branches.
        """
        d: dict[str, Any] = {
            "hits": self.hits.to_dict(),
            "branches": [b.to_dict(breakdown=breakdown) for b in self.branches],
            "state": self.state,
            **self.credit_dict(breakdown=breakdown),
        }
        if self.stale_runs:
            d["stale_run"] = list(self.stale_runs)
        if self.ticket:
            d["ticket"] = list(self.ticket)
        if self.asserted:
            d["asserted"] = {tier: list(ids) for tier, ids in self.asserted.items()}
        return d


@dataclass
class FileRecord:
    """Coverage data for a single source file."""

    path: Path
    lines: dict[int, LineRecord] = field(default_factory=dict)

    excluded_lines: set[int] = field(default_factory=set)
    """Lines the exclusion rules excluded (v7).

    A record of what was REMOVED, not an annotation on data that is still
    here: ``otto.coverage.exclusions.apply`` pops every one of these line
    numbers out of :attr:`lines` before any percentage is computed, so an
    excluded line is already out of the denominator. The set is the rules'
    verdict on the source, so it also names excluded lines the compiler
    never emitted a record for — which is what lets the renderer mark them
    excluded rather than blank.
    """

    branch_excluded_lines: set[int] = field(default_factory=set)
    """Lines whose BRANCHES were excluded while the line itself still counts.

    Serialized into ``store.json`` for debuggability but deliberately not
    emitted into the SPA chunk — nothing renders it.

    Not a uniform set, and nothing should compute over it as though it were:
    its two contributors answer different questions. A source-scanned branch
    rule records every line it matches that no ``stat = "line"`` rule also
    deleted — the exclusion of the whole line subsumes the exclusion of its
    branches — so a line that had no branch records, or no
    :class:`LineRecord` at all, still lands here, on the same "verdict on the
    source" contract :attr:`excluded_lines` carries. A ``stat = "branch"``
    path rule instead records only the lines that actually HAD branch
    records, that being the only thing knowable before it clears them.
    """

    functions: dict[str, FunctionRecord] = field(default_factory=dict)
    """Compiler-reported functions by name (lcov ``FN:``/``FNDA:``).

    Additive on the on-disk ``store.json`` (``"functions"``; absent on stores
    written before it existed and tolerated by :meth:`CoverageStore.load`),
    which is why ``STORE_FORMAT_VERSION`` did not move for it.
    """

    def get_or_create_line(self, line_number: int) -> LineRecord:
        """Return the :class:`LineRecord` for *line_number*, creating it if absent."""
        if line_number not in self.lines:
            self.lines[line_number] = LineRecord(line_number=line_number)
        return self.lines[line_number]

    def get_or_create_function(
        self, name: str, start_line: int = 0, end_line: int | None = None
    ) -> FunctionRecord:
        """Return the :class:`FunctionRecord` for *name*, creating it if absent."""
        fn = self.functions.get(name)
        if fn is None:
            fn = FunctionRecord(name=name, start_line=start_line, end_line=end_line)
            self.functions[name] = fn
        return fn

    def merge(self, other: "FileRecord") -> None:
        """Merge *other* into this file record, combining per-line hits and branches."""
        assert self.path == other.path  # noqa: S101 — internal invariant: callers must only merge records for the same file path
        for lineno, other_line in other.lines.items():
            if lineno in self.lines:
                self.lines[lineno].merge(other_line)
            else:
                # Start empty and let merge copy hits/branches/runs —
                # pre-seeding the clone with copied counts and then merging
                # doubled every hit.
                clone = LineRecord(line_number=lineno)
                clone.merge(other_line)
                self.lines[lineno] = clone
        for name, other_fn in other.functions.items():
            mine = self.functions.get(name)
            if mine is None:
                self.functions[name] = FunctionRecord(
                    name=name,
                    start_line=other_fn.start_line,
                    end_line=other_fn.end_line,
                    hits=LineHits(counts=dict(other_fn.hits.counts)),
                )
            else:
                mine.merge(other_fn)

    def _all_branches(self) -> list[BranchHits]:
        return [b for lr in self.lines.values() for b in lr.branches]

    def line_coverage_pct(self, tier: str | None = None) -> float:
        """Line coverage percentage, optionally filtered by tier."""
        if not self.lines:
            return 0.0
        hit = sum(1 for line_rec in self.lines.values() if line_rec.hits.is_hit(tier))
        return (hit / len(self.lines)) * 100

    def branch_coverage_pct(self, tier: str | None = None, conservative: bool = True) -> float:
        """Branch coverage percentage.

        *conservative=True* (default): denominator is only branches where
        ``is_reachable(tier)`` is ``True``.  Matches genhtml behaviour.

        *conservative=False*: denominator is all branches seen in any
        ``.info`` file.
        """
        all_branches = self._all_branches()
        if not all_branches:
            return 0.0
        if conservative:
            candidates = [b for b in all_branches if b.is_reachable(tier) is True]
        else:
            candidates = all_branches
        if not candidates:
            return 0.0
        hit = sum(1 for b in candidates if b.is_hit_for(tier))
        return (hit / len(candidates)) * 100

    def sorted_lines(self) -> Iterator[LineRecord]:
        """Yield :class:`LineRecord` objects in ascending line-number order."""
        yield from (self.lines[k] for k in sorted(self.lines))

    def to_dict(self, *, breakdown: Breakdown) -> dict[str, Any]:
        """Return a JSON-serialisable dict representation of this file record.

        Each line is :meth:`LineRecord.to_dict` under *breakdown*.
        """
        return {
            "path": str(self.path),
            "lines": {
                str(lineno): rec.to_dict(breakdown=breakdown) for lineno, rec in self.lines.items()
            },
            "excluded_lines": sorted(self.excluded_lines),
            "branch_excluded_lines": sorted(self.branch_excluded_lines),
            "functions": [
                fn.to_dict()
                for fn in sorted(self.functions.values(), key=lambda f: (f.start_line, f.name))
            ],
        }


def _load_run(rd: dict[str, Any]) -> RunRecord:
    """Rebuild one run row of a store, refusing a row it would misread.

    Raises:
        ValueError: The row's ``source`` is not a :data:`RunSource`, or its
            ``label`` is not the :func:`run_label` of its tier, host and
            product.
    """
    run_id, tier = rd["id"], rd["tier"]
    host, product = rd.get("host", ""), rd.get("product", "")
    source = rd.get("source")
    if source not in _RUN_SOURCES:
        raise ValueError(
            f"coverage store run {run_id} source {source!r} is not one of "
            f"{', '.join(_RUN_SOURCES)} — regenerate with otto cov get/report"
        )
    expected = run_label(tier, host, product)
    if rd["label"] != expected:
        raise ValueError(
            f"coverage store run {run_id} label {rd['label']!r} is not its identity; "
            f"expected {expected!r} — regenerate with otto cov get/report"
        )
    return RunRecord(
        id=run_id,
        tier=tier,
        label=expected,
        source=source,
        board=rd.get("board", ""),
        host=host,
        product=product,
        run_dir=rd.get("run_dir", ""),
        labs=list(rd.get("labs") or []),
        captured_at=rd.get("captured_at", ""),
        tester=rd.get("tester"),
        ticket=rd.get("ticket"),
        note=rd.get("note"),
        base_commit=rd.get("base_commit", ""),
        dirty_remap=rd.get("dirty_remap", False),
        aging=rd.get("aging", False),
    )


def _fold_run(products: dict[str, LineHits], run: RunRecord, count: int) -> None:
    """Add *count* hits of *run* to its product under its tier: the one product fold.

    A run that names no product (a ``--tier`` tracefile) folds into none.
    :meth:`CoverageStore.credit_run` folds into a line's own map with it;
    :meth:`CoverageStore.product_hits` folds a line's run map with it.
    """
    if run.product:
        products.setdefault(run.product, LineHits()).add(run.tier, count)


@final
class CoverageStore:
    """Central store for all coverage data across all files, hosts, and tiers.

    ``tier_order`` holds the user-defined precedence of tiers — first
    entry is highest precedence.  Downstream renderers iterate this list
    to drive column ordering and the winner-take-all row coloring used
    by the annotated source view.  ``runs`` captures the run table —
    each run record corresponds to one coverage run or synthetic per-tier
    aggregate loaded into the store.  ``tickets`` is the ticket table —
    keyed by ticket id, populated by commit-message attribution.
    """

    def __init__(self, tier_order: list[str] | None = None) -> None:
        self._files: dict[Path, FileRecord] = {}
        self.tier_order: list[str] = list(tier_order) if tier_order else []
        self.tier_colors: dict[str, str] = {}
        self.runs: list[RunRecord] = []
        self.thresholds: Thresholds = Thresholds()
        self.breakdown: Breakdown = Breakdown()
        self.tickets: dict[str, TicketRecord] = {}
        self.overrides: list[OverrideRecord] = []
        # Manual-overrides spec §7: true whenever an override FILE is
        # configured and was loaded, independent of whether it happens to
        # carry zero asserted entries (a reattribute-only file, or one
        # whose every entry is currently inert, is still "active" — the
        # file is present and validated). Distinct from `bool(self.overrides)`,
        # which is false for an active-but-empty-entries file; see
        # `ticket_export.build_ticket_export`'s `overrides_active` field,
        # which reads this flag rather than `bool(overrides)` for exactly
        # that reason (F2, final review).
        self.overrides_file_active: bool = False

    def register_tier(self, tier: str) -> None:
        """Append *tier* to the tier order if not already present.

        Loaders call this when they see a new tier so the store's
        ``tier_order`` list stays in sync with the data without requiring
        every call site to pre-declare every tier.
        """
        if tier not in self.tier_order:
            self.tier_order.append(tier)

    def add_run(  # noqa: PLR0913 — wide run-record construction API, one keyword per RunRecord field
        self,
        *,
        tier: str,
        source: RunSource,
        board: str = "",
        host: str = "",
        product: str = "",
        run_dir: str = "",
        labs: list[str] | None = None,
        captured_at: str = "",
        tester: dict[str, str] | None = None,
        ticket: str | None = None,
        note: str | None = None,
        base_commit: str = "",
        dirty_remap: bool = False,
    ) -> int:
        """Register one run and return its run id (index into ``runs``).

        The label is :func:`run_label` of *tier*, *host* and *product*; no
        caller passes its own.  Also registers *tier* so the run table can
        never reference an unknown tier.
        """
        self.register_tier(tier)
        run_id = len(self.runs)
        self.runs.append(
            RunRecord(
                id=run_id,
                tier=tier,
                label=run_label(tier, host, product),
                source=source,
                board=board,
                host=host,
                product=product,
                run_dir=run_dir,
                labs=list(labs or []),
                captured_at=captured_at,
                tester=tester,
                ticket=ticket,
                note=note,
                base_commit=base_commit,
                dirty_remap=dirty_remap,
            )
        )
        return run_id

    def credit_run(self, record: RunCredit, run_id: int | None, count: int) -> None:
        """Credit *count* hits on *record* to run *run_id*: the one place a record meets a run.

        Does nothing for no run or a non-positive count: a run that
        instrumented a line or branch but never executed it is not listed for
        it. With ``breakdown.contexts`` on, the hits go to the run's own entry
        in ``record.run_hits`` (which :meth:`product_hits` folds into products
        when read); with ``contexts`` off and ``products`` on
        (:attr:`Breakdown.line_products`), they fold into the record's own
        ``product_hits``, under the run's product and tier, unless the run
        names no product (a ``--tier`` tracefile). The record's per-tier
        ``hits`` are the caller's, whatever the switches say.

        Raises:
            ValueError: *run_id* is not an index into ``runs``.
        """
        if run_id is None:
            return
        if not 0 <= run_id < len(self.runs):
            raise ValueError(f"run id {run_id} is not in the run table ({len(self.runs)} runs)")
        if count <= 0:
            return
        if self.breakdown.contexts:
            record.run_hits[run_id] = record.run_hits.get(run_id, 0) + count
        if self.breakdown.line_products:
            _fold_run(record.product_hits, self.runs[run_id], count)

    def product_hits(self, record: RunCredit) -> Mapping[str, LineHits]:
        """Return *record*'s hits per product and tier: the one read of a record's products.

        With ``breakdown.products`` off, none. With run contexts off
        (:attr:`Breakdown.line_products`), the record's own map, as
        :meth:`credit_run` folded it. With run contexts on, a fold of the
        record's run map built for this read and not kept, so a large report
        holds each record's credit once; a run id the table lacks or a
        non-positive count folds into nothing.
        """
        if not self.breakdown.products:
            return {}
        if self.breakdown.line_products:
            return record.product_hits
        folded: dict[str, LineHits] = {}
        for run_id, count in record.run_hits.items():
            if count > 0 and 0 <= run_id < len(self.runs):
                _fold_run(folded, self.runs[run_id], count)
        return folded

    def add_line_hits(self, line: LineRecord, tier: str, count: int, *, run_id: int | None) -> None:
        """Add *count* hits of *tier* to *line* and credit run *run_id* with them.

        The one insertion of a line's hits: both loaders go through it.
        """
        line.hits.add(tier, count)
        self.credit_run(line, run_id, count)

    def add_branch_hits(
        self,
        line: LineRecord,
        tier: str,
        triples: Iterable[tuple[int, int, int | None]],
        *,
        run_id: int | None,
    ) -> None:
        """Fold ``(block, branch, taken)`` triples into *line*'s branches under *tier*.

        The one insertion of a line's branches: both loaders go through it.
        ``taken`` is ``None`` for a never-reached branch, ``0`` for a reached
        but not-taken one, and a positive count otherwise. Each branch is
        found or created, its reachability recorded, a positive count added to
        *tier*, and run *run_id* credited with it.
        """
        triples = list(triples)
        records = line.get_or_create_branches((block, branch) for block, branch, _ in triples)
        for record, (_, _, taken) in zip(records, triples, strict=True):
            record.set_reachable(tier, taken is not None)
            if taken is not None and taken > 0:
                record.hits.add(tier, taken)
            self.credit_run(record, run_id, taken or 0)

    def source_counts(self) -> list[TierSources]:
        """Count each tier's runs by the input they were folded from, in ``tier_order``.

        Reads the finished run table, so it counts what the report used: a
        superseded or deduped capture and a missing tracefile registered no run
        and are absent. A tier with no run is omitted.
        """
        counts: list[TierSources] = []
        for tier in self.tier_order:
            runs = [r for r in self.runs if r.tier == tier]
            if not runs:
                continue
            by_source = {s: sum(r.source == s for r in runs) for s in _RUN_SOURCES}
            counts.append(
                TierSources(
                    tier=tier,
                    runs=len({r.run_dir for r in runs if r.source == "run"}),
                    captures=by_source["run"],
                    manual=by_source["manual"],
                    unit=by_source["unit"],
                    tracefiles=by_source["tracefile"],
                )
            )
        return counts

    def get_or_create_file(self, *, path: Path) -> FileRecord:
        """Return the :class:`FileRecord` for *path*, creating it if absent.

        Resolves *path* to its canonical form when the file exists on disk,
        so duplicate entries from different relative or symlinked references
        to the same file are collapsed to one record.
        """
        canonical = path.resolve() if path.exists() else path
        if canonical not in self._files:
            self._files[canonical] = FileRecord(path=canonical)
        return self._files[canonical]

    def merge_file(self, *, record: FileRecord) -> None:
        """Merge *record* into the store, accumulating data for an existing path or inserting it.

        The record is judged by what its lines and their branches hold: per-run
        hits need run contexts, and a record's own product map needs
        :attr:`Breakdown.line_products`. A record holding only what this
        store's breakdown keeps (or neither) merges whatever store built it,
        so no credit is dropped on the way in.

        Raises:
            ValueError: A line or branch holds per-run hits this store does not
                record (``contexts`` off), or a per-record product map it does
                not keep (run contexts on, or ``products`` off).
        """
        for line in record.lines.values():
            for holder, where in (
                (line, f"line {line.line_number}"),
                *((b, f"line {line.line_number} branch {b.branch_id}") for b in line.branches),
            ):
                if holder.run_hits and not self.breakdown.contexts:
                    held = "per-run hits"
                elif holder.product_hits and not self.breakdown.line_products:
                    held = "a per-record product map"
                else:
                    continue
                raise ValueError(
                    f"cannot merge {record.path}: {where} holds {held}, which "
                    f"this store ({self.breakdown!r}) does not keep; merge records only into a "
                    "store with the breakdown they were built with"
                )
        if record.path in self._files:
            self._files[record.path].merge(record)
        else:
            self._files[record.path] = record

    def remove_file(self, *, path: Path) -> None:
        """Drop a file record entirely (exclusion spec: ``kind = "path"``)."""
        self._files.pop(path, None)

    def files(self) -> Iterator[FileRecord]:
        """Yield all :class:`FileRecord` objects in sorted path order."""
        yield from sorted(self._files.values(), key=lambda f: f.path)

    def file_count(self) -> int:
        """Return the number of source files tracked in the store."""
        return len(self._files)

    def _all_branches(self) -> list[BranchHits]:
        return [b for f in self._files.values() for lr in f.lines.values() for b in lr.branches]

    def overall_pct(self, *, tier: str | None = None) -> float:
        """Overall line coverage percentage across all files."""
        all_lines = sum(len(f.lines) for f in self._files.values())
        if all_lines == 0:
            return 0.0
        hit = sum(
            sum(1 for line_rec in f.lines.values() if line_rec.hits.is_hit(tier))
            for f in self._files.values()
        )
        return (hit / all_lines) * 100

    def overall_branch_pct(self, *, tier: str | None = None, conservative: bool = True) -> float:
        """Overall branch coverage percentage across all files."""
        all_branches = self._all_branches()
        if not all_branches:
            return 0.0
        if conservative:
            candidates = [b for b in all_branches if b.is_reachable(tier) is True]
        else:
            candidates = all_branches
        if not candidates:
            return 0.0
        hit = sum(1 for b in candidates if b.is_hit_for(tier))
        return (hit / len(candidates)) * 100

    def save(self, *, path: Path) -> None:
        """Serialise the store to JSON."""
        data = {
            "format": STORE_FORMAT_VERSION,
            "tier_order": list(self.tier_order),
            "files": [f.to_dict(breakdown=self.breakdown) for f in self.files()],
            "runs": [r.to_dict() for r in self.runs],
            "tier_colors": dict(self.tier_colors),
            "thresholds": self.thresholds.to_dict(),
            "breakdown": self.breakdown.to_dict(),
            "stat_types": list(STAT_TYPES),
            "tickets": {k: v.to_dict() for k, v in self.tickets.items()},
            "overrides": [o.to_dict() for o in self.overrides],
            "overrides_file_active": self.overrides_file_active,
        }
        path.write_text(json.dumps(data, indent=2))

    def _load_credit(self, record: RunCredit, d: dict[str, Any], *, where: str) -> None:
        """Restore *record*'s credit from its JSON shape *d*: the one reader for lines and branches.

        With run contexts off, a ``product`` map is read as written. Otherwise
        each ``run`` entry is replayed through :meth:`credit_run`, which checks
        its run id against the run table, and the record's products are read
        from the run map (:meth:`product_hits`).

        Raises:
            ValueError: A ``run`` map is neither missing, null nor an object,
                holds a count that is not an integer, or names a run id the
                run table lacks; the message starts with *where*.
        """
        if self.breakdown.line_products:
            record.product_hits = {
                p: LineHits(counts=dict(c)) for p, c in (d.get("product") or {}).items()
            }
            return
        try:
            self._replay_run_map(record, d.get("run"))
        except ValueError as e:
            raise ValueError(f"{where}: {e} — regenerate with otto cov get/report") from e

    def _replay_run_map(self, record: RunCredit, runs: object) -> None:
        """Credit *record* with each entry of the stored ``run`` map: missing or null is empty.

        Raises:
            ValueError: *runs* is neither missing, null nor an object, an
                entry's count is not an integer, or an entry names a run id
                the run table lacks.
        """
        if runs is None:
            return
        if not isinstance(runs, dict):
            raise ValueError(  # noqa: TRY004 — every malformed store.json is the loader's one ValueError
                f"run map {runs!r} is not an object"
            )
        for run_id, count in runs.items():
            if type(count) is not int:
                raise ValueError(f"run {run_id} count {count!r} is not an integer")
            self.credit_run(record, int(run_id), count)

    @classmethod
    def load(cls, *, path: Path) -> "CoverageStore":
        """Deserialise a store from JSON.

        Raises:
            ValueError: The file's ``"format"`` key is not one of
                ``STORE_READ_VERSIONS`` (including files with no
                ``"format"`` key at all), a run row names an unknown
                ``source``, a run row's ``id`` is not its position in the run
                table, a run row's ``label`` is not the :func:`run_label` of
                its tier, host and product, the ``breakdown`` holds a switch
                that is not a bool, or a line's or branch's ``run`` map (with
                ``contexts`` on) is not an object, holds a count that is not
                an integer, or names a run id the run table lacks.
        """
        data = json.loads(path.read_text())
        found_format = data.get("format") if isinstance(data, dict) else None
        if found_format not in STORE_READ_VERSIONS:
            raise ValueError(
                f"coverage store format {' or '.join(f'v{v}' for v in STORE_READ_VERSIONS)} "
                f"required; found {found_version_label(found_format)} — regenerate with "
                "otto cov get/report"
            )

        tier_order = data.get("tier_order") or []
        files_data = data.get("files", [])
        tier_colors = data.get("tier_colors") or {}
        runs_data = data.get("runs") or []

        store = cls(tier_order=tier_order)
        store.tier_colors = dict(tier_colors)
        th = data.get("thresholds") or {}
        store.thresholds = Thresholds(
            high=float(th.get("high", 80.0)), medium=float(th.get("medium", 70.0))
        )
        raw = data.get("breakdown", {})
        if not isinstance(raw, dict):
            raise ValueError(  # noqa: TRY004 — every malformed store.json is the loader's one ValueError
                f"coverage store breakdown {raw!r} is not an object — "
                "regenerate with otto cov get/report"
            )
        store.breakdown = Breakdown.from_dict(raw)
        for tid, td in (data.get("tickets") or {}).items():
            store.tickets[tid] = TicketRecord(
                id=td["id"], url=td.get("url"), commits=list(td.get("commits") or [])
            )
        for od in data.get("overrides") or []:
            store.overrides.append(
                OverrideRecord(
                    id=od["id"],
                    tier=od["tier"],
                    key=od["key"],
                    reason=od["reason"],
                    as_of=od.get("as_of"),
                )
            )
        # Additive v6-internal key (F2, final review): a store.json written
        # before this field existed has no "overrides_file_active" key at
        # all, and `bool(store.overrides)` was the old (wrong) proxy for it —
        # default False rather than back-filling from `overrides`, since a
        # missing key on an old store means "unknown", not "active", and the
        # only stores old enough to lack this key predate the overrides
        # feature entirely (never carried a nonempty `overrides` list either).
        store.overrides_file_active = bool(data.get("overrides_file_active", False))
        for index, rd in enumerate(runs_data):
            run = _load_run(rd)
            # A line's run map names runs by position: a row whose id is not its
            # position would credit each line to another run.
            if run.id != index:
                raise ValueError(
                    f"coverage store run row {index} declares id {run.id}; a run's id is its "
                    "position in the run table — regenerate with otto cov get/report"
                )
            store.runs.append(run)
        for fd in files_data:
            record = FileRecord(path=Path(fd["path"]))
            record.excluded_lines = set(fd.get("excluded_lines") or [])
            record.branch_excluded_lines = set(fd.get("branch_excluded_lines") or [])
            for lineno_str, ld in fd["lines"].items():
                hits = LineHits(counts=dict(ld["hits"]))
                where = f"coverage store {fd['path']} line {lineno_str}"
                branches = []
                for bd in ld.get("branches", []):
                    bh = BranchHits(
                        block=bd["block"],
                        branch=bd["branch"],
                        hits=LineHits(counts=dict(bd["hits"])),
                        reachable=dict(bd.get("reachable") or {}),
                    )
                    store._load_credit(bh, bd, where=f"{where} branch {bh.branch_id}")
                    branches.append(bh)
                lr = LineRecord(
                    line_number=int(lineno_str),
                    hits=hits,
                    branches=branches,
                    state=ld.get("state"),
                    ticket=list(ld.get("ticket") or []),
                    asserted={t: list(v) for t, v in (ld.get("asserted") or {}).items()},
                )
                store._load_credit(lr, ld, where=where)
                lr.stale_runs = list(ld.get("stale_run") or [])
                record.lines[int(lineno_str)] = lr
                for tier in hits.counts:
                    store.register_tier(tier)
                for b in branches:
                    for tier in b.hits.counts:
                        store.register_tier(tier)
                    for tier in b.reachable:
                        store.register_tier(tier)
            for fnd in fd.get("functions") or []:
                fn = record.get_or_create_function(
                    fnd["name"], start_line=int(fnd["start_line"]), end_line=fnd.get("end_line")
                )
                fn.hits = LineHits(counts=dict(fnd.get("hits") or {}))
                for tier in fn.hits.counts:
                    store.register_tier(tier)
            store.merge_file(record=record)
        return store


def insert_file_hits(
    store: CoverageStore,
    file_rec: FileRecord,
    tier: str,
    lines: Mapping[int, int],
    branches: Mapping[int, Iterable[tuple[int, int, int | None]]],
    *,
    run_id: int | None,
) -> None:
    """Fold one file's line hits and branch triples into *file_rec* under *tier*.

    The single sequence both loaders run: coordinates are taken verbatim, each
    line goes through :meth:`CoverageStore.add_line_hits` and each line's
    branches through :meth:`CoverageStore.add_branch_hits`, crediting *run_id*.
    No validity state is set here.
    """
    for lineno, count in lines.items():
        store.add_line_hits(file_rec.get_or_create_line(lineno), tier, count, run_id=run_id)
    for lineno, triples in branches.items():
        store.add_branch_hits(file_rec.get_or_create_line(lineno), tier, triples, run_id=run_id)
