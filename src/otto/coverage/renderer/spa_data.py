"""Emit the JS data chunks the coverage SPA consumes.

This is the pure-Python half of the SPA report: it turns a
:class:`~otto.coverage.store.model.CoverageStore` into

- ``cov_data/index.js`` — one classic-script assignment
  (``window.__OTTO_COV__ = {...};``) carrying the report-wide
  ``IndexPayload``-shaped dict (config, run table, and a directory
  tree of rollup ``Stats``), and
- ``cov_data/files/<mangled>.js`` — one classic-script call
  (``window.__OTTO_COV_FILE__({...});``) per file, carrying its
  annotated source and per-line hit/branch/state data, and
- ``cov_data/tickets/<mangled>.js`` — one classic-script call
  (``window.__OTTO_COV_TICKET__(id, {...});``) per ticket, carrying its
  per-file missing-line detail. Small per-ticket rollups ride
  ``index.js``; this deferred chunk keeps boot cost constant regardless
  of how many tickets a mature project yields.

It deliberately mirrors the mechanics of the retired Jinja renderer
(display-path prefix stripping, path mangling, tier labels/colors, the
source-exclusion scan) without importing from it.
"""

import json
import logging
from collections.abc import Container, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...version import get_version
from ..colors import STATE_COLORS, default_tier_color
from ..passthrough import for_display, read_source_text
from ..store.model import STAT_TYPES, CoverageStore, FileRecord, LineRecord, RunRecord
from ..ticket_export import group_ranges as _group_ranges

logger = logging.getLogger(__name__)

OTTO_COV_DATA_FORMAT: int = 4
"""``IndexPayload["format"]`` / ``FileChunk["stamp"]``-adjacent format marker.

Version 3 adds the product dimension: ``products``, per-node
``product_lines`` and ``ctx_product_lines``, and ``product`` on every run.

Version 4 adds the tier signature maps (see :func:`tier_signature`):
``lines.tier_sets``, ``branches.tier_sets``, ``ctx_tier_sets``,
``product_tier_sets`` and ``ctx_product_tier_sets`` on every node's stats,
and drops ``ctx_product_lines``.

Bump alongside the TypeScript ``EXPECTED_DATA_FORMAT`` constant, or never."""

SEARCH_STATE_CHARS: dict[str, str] = {
    "-": "none",
    "c": "covered",
    "u": "uncovered",
    "x": "excluded",
    "s": "stale",
    "a": "aging",
}
"""One character per source line in ``cov_data/search.js`` (spec §6.2).

Mirrored by ``STATE_CHARS`` in ``web/src/covapp/search.ts`` and pinned by the
covapp contract table. ``-`` is a line with no record and no exclusion."""

SEARCH_CHUNK_WARN_BYTES: int = 16 * 1024 * 1024
"""Above this, the renderer warns that ``search.js`` should be sharded (spec §6.4)."""

# Pretty labels for the conventional tier names. Tiers without an entry
# here render with their raw name title-cased.
TIER_LABELS: dict[str, str] = {
    "system": "System",
    "unit": "Unit",
    "manual": "Manual",
}


def _label_for(tier: str) -> str:
    return TIER_LABELS.get(tier, tier.replace("_", " ").title())


def make_stamp() -> str:
    """Return a fresh report stamp: UTC timestamp + a short random suffix.

    Written once per :func:`emit_chunks` call and carried verbatim on the
    index payload and every file chunk, so the frontend can detect a
    stale/partial chunk cache against a freshly generated index.
    """
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"


def report_timestamp(when: datetime) -> str:
    """Format *when* the way every timestamp in the report reads: ``2026-11-06 00:08 UTC``.

    The one formatter for the covapp's timestamps (``generated_at`` and each
    run's ``captured_at_display``), so the TypeScript side renders strings and
    never formats a date itself. It can wrap only at its spaces, never mid-date.
    """
    return when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _display_captured_at(captured_at: str) -> str:
    """*captured_at* (an ISO-8601 instant) through :func:`report_timestamp`.

    Blank stays blank (the pages render their own dash), and a value that does
    not parse (a hand-edited store) is shown as written rather than dropped.
    A naive timestamp is taken as UTC.
    """
    if not captured_at:
        return ""
    # Python 3.10's fromisoformat does not accept a trailing "Z".
    iso = captured_at[:-1] + "+00:00" if captured_at.endswith("Z") else captured_at
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return captured_at
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return report_timestamp(when)


def _run_json(run: RunRecord) -> dict[str, Any]:
    """One ``IndexPayload["runs"]`` entry: the stored record plus its display time."""
    return {**run.to_dict(), "captured_at_display": _display_captured_at(run.captured_at)}


def mangle_path(path: Path) -> str:
    """Mangle a canonical file path into a filesystem/URL-safe chunk id.

    Same scheme the retired Jinja renderer used: full canonical path
    (never the display path), so chunk filenames stay stable across
    ``--prefix`` changes.
    """
    return str(path).replace("/", "_").replace("\\", "_").lstrip("_")


def _display_path(record: FileRecord, prefix: Path | None) -> str:
    """Display-only path: strip *prefix* when it matches, else the full path."""
    if prefix is not None:
        try:
            return str(record.path.relative_to(prefix))
        except ValueError:
            return str(record.path)
    return str(record.path)


def line_states(fr: FileRecord, line_count: int) -> str:
    """Build the ``states`` string for one file: ``SEARCH_STATE_CHARS`` keys, one per line.

    Exactly *line_count* characters; records numbered past EOF are dropped.
    Excluded wins over any record on the same line (the reporter's filter
    stage already deleted that record).
    """
    chars: list[str] = []
    for lineno in range(1, line_count + 1):
        if lineno in fr.excluded_lines:
            chars.append("x")
            continue
        lr = fr.lines.get(lineno)
        if lr is None:
            chars.append("-")
        elif lr.state == "stale":
            chars.append("s")
        elif lr.state == "aging":
            chars.append("a")
        elif lr.hits.is_hit():
            chars.append("c")
        else:
            chars.append("u")
    return "".join(chars)


def iter_tree_files(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Walk a finalized tree depth-first: a dir's subdirs (sorted) before its files (sorted).

    This is the order ``search.js`` lists files in, so palette groups and the
    directory tree agree by construction.
    """
    for child in node["dirs"]:
        yield from iter_tree_files(child)
    yield from node["files"]


def build_search_payload(
    tree: dict[str, Any],
    records: dict[str, FileRecord],
    sources: dict[str, str],
    stamp: str,
) -> dict[str, Any]:
    """Build the ``cov_data/search.js`` payload. *records*/*sources* are keyed by chunk id."""
    files: list[dict[str, Any]] = []
    for node in iter_tree_files(tree):
        chunk = node["chunk"]
        text = sources[chunk]
        files.append(
            {
                "chunk": chunk,
                "path": node["path"],
                "text": text,
                "states": line_states(records[chunk], text.count("\n") + 1),
            }
        )
    return {"stamp": stamp, "files": files}


def build_symbols_payload(store: CoverageStore, prefix: Path | None, stamp: str) -> dict[str, Any]:
    """Build the ``cov_data/symbols.js`` payload: every function, sorted by name, path, line."""
    functions: list[dict[str, Any]] = []
    for fr in store.files():
        chunk = mangle_path(fr.path)
        path = _display_path(fr, prefix)
        functions.extend(
            {
                "name": fn.name,
                "chunk": chunk,
                "path": path,
                "line": fn.start_line,
                "end": fn.end_line,
                "hits": fn.hits.to_dict(),
            }
            for fn in fr.functions.values()
        )
    functions.sort(key=lambda f: (f["name"], f["path"], f["line"]))
    return {"stamp": stamp, "functions": functions}


def _resolve_tier_colors(store: CoverageStore, tier_order: list[str]) -> dict[str, str]:
    """Per-tier colors: ``store.tier_colors`` first, else the kind default.

    An undeclared tier's name stands in for its kind.
    """
    return {t: store.tier_colors.get(t) or default_tier_color(t) for t in tier_order}


def _line_to_json(lr: LineRecord) -> dict[str, Any]:
    """One line's JSON shape, matching ``FileRecord.to_dict()``'s per-line shape exactly."""
    d: dict[str, Any] = {
        "hits": lr.hits.to_dict(),
        "branches": [b.to_dict() for b in lr.branches],
        "state": lr.state,
    }
    if lr.run_hits:
        d["run"] = {str(rid): n for rid, n in lr.run_hits.items()}
    if lr.stale_runs:
        d["stale_run"] = list(lr.stale_runs)
    if lr.ticket:
        d["ticket"] = list(lr.ticket)
    if lr.asserted:
        d["asserted"] = {tier: list(ids) for tier, ids in lr.asserted.items()}
    return d


# ----------------------------------------------------------------------
# Stats aggregation (rolled up bottom-up into the directory tree)
# ----------------------------------------------------------------------


def tier_signature(
    tiers_hit: Iterable[str], asserted: Container[str], tier_index: Mapping[str, int]
) -> str | None:
    """Return the signature of the tiers that hit one line (or branch), ``None`` when none did.

    Tier INDICES (``tier_order`` positions) ascending, joined by ``+``, a tier in
    *asserted* suffixed ``*``: ``0``, ``0+1``, ``0*+2``. The ONE builder: the
    covapp reads signatures back through the same ``tier_order`` the stamp carries.

    Every tier that hit a line is in ``tier_order`` (``add_run`` and each hit
    writer register it, ``CoverageStore.load`` registers what it reads), so the
    ``tier_index`` lookup cannot miss; a miss would be a store bug and raises.
    """
    parts = sorted((tier_index[t], t in asserted) for t in set(tiers_hit))
    if not parts:
        return None
    return "+".join(f"{i}*" if starred else str(i) for i, starred in parts)


def line_tier_signature(line: LineRecord, tier_index: Mapping[str, int]) -> str | None:
    """Return *line*'s :func:`tier_signature`: the tiers with a POSITIVE hit, asserted starred.

    The one spelling of "which tiers hit this line" for a line record, read
    by the per-file ``tier_sets`` and the ticket summaries alike. An asserted
    tier with no positive hit is not in the signature.
    """
    return tier_signature(
        (t for t, n in line.hits.counts.items() if n > 0), line.asserted, tier_index
    )


def asserted_only(sig: str) -> bool:
    """Return True when every tier in *sig* is asserted (override-sourced, no real hit)."""
    return all(part.endswith("*") for part in sig.split("+"))


def _count_signature(sets: dict[str, int], sig: str | None) -> None:
    if sig is not None:
        sets[sig] = sets.get(sig, 0) + 1


def _add_counts(target: dict[str, int], source: dict[str, int]) -> None:
    for key, n in source.items():
        target[key] = target.get(key, 0) + n


def _empty_stats(tier_order: list[str]) -> dict[str, Any]:
    return {
        "lines": {
            "total": 0,
            "hit": 0,
            "per_tier": dict.fromkeys(tier_order, 0),
            "asserted_per_tier": dict.fromkeys(tier_order, 0),
            "asserted_only": 0,
            "tier_sets": {},
        },
        "branches": {
            "total": 0,
            "hit": 0,
            "per_tier": dict.fromkeys(tier_order, 0),
            "tier_sets": {},
        },
        "flags": {"stale": 0, "aging": 0, "excluded": 0},
        "ctx_lines": {},
        "product_lines": {},
        "ctx_tier_sets": {},
        "product_tier_sets": {},
        "ctx_product_tier_sets": {},
    }


def _add_stats(target: dict[str, Any], source: dict[str, Any]) -> None:
    """Accumulate *source* into *target* in place."""
    target["lines"]["total"] += source["lines"]["total"]
    target["lines"]["hit"] += source["lines"]["hit"]
    for tier, n in source["lines"]["per_tier"].items():
        target["lines"]["per_tier"][tier] = target["lines"]["per_tier"].get(tier, 0) + n
    for tier, n in source["lines"]["asserted_per_tier"].items():
        target["lines"]["asserted_per_tier"][tier] = (
            target["lines"]["asserted_per_tier"].get(tier, 0) + n
        )
    target["lines"]["asserted_only"] += source["lines"]["asserted_only"]
    _add_counts(target["lines"]["tier_sets"], source["lines"]["tier_sets"])
    target["branches"]["total"] += source["branches"]["total"]
    target["branches"]["hit"] += source["branches"]["hit"]
    for tier, n in source["branches"]["per_tier"].items():
        target["branches"]["per_tier"][tier] = target["branches"]["per_tier"].get(tier, 0) + n
    _add_counts(target["branches"]["tier_sets"], source["branches"]["tier_sets"])
    target["flags"]["stale"] += source["flags"]["stale"]
    target["flags"]["aging"] += source["flags"]["aging"]
    target["flags"]["excluded"] += source["flags"]["excluded"]
    for label, n in source["ctx_lines"].items():
        target["ctx_lines"][label] = target["ctx_lines"].get(label, 0) + n
    for product, n in source["product_lines"].items():
        target["product_lines"][product] = target["product_lines"].get(product, 0) + n
    for label, sets in source["ctx_tier_sets"].items():
        _add_counts(target["ctx_tier_sets"].setdefault(label, {}), sets)
    for product, sets in source["product_tier_sets"].items():
        _add_counts(target["product_tier_sets"].setdefault(product, {}), sets)
    for label, per_product in source["ctx_product_tier_sets"].items():
        bucket = target["ctx_product_tier_sets"].setdefault(label, {})
        for product, sets in per_product.items():
            _add_counts(bucket.setdefault(product, {}), sets)


def _mixed_product_labels(runs: Iterable[RunRecord]) -> frozenset[str]:
    """Return the run labels whose runs carry more than one product.

    A label is usually one product's identity (store v9, ``<host>/<product>``),
    but a ``--tier NAME=PATH`` name is free-form: a tracefile tier named
    ``h/app`` (no product) shares its label with host ``h`` product ``app``.
    "No product" counts as one of the values. Only these labels get a
    ``ctx_product_tier_sets`` entry, since for every other label the
    context's own ``ctx_tier_sets`` map IS the (context, product) pair's.
    """
    products: dict[str, set[str | None]] = {}
    for run in runs:
        products.setdefault(run.label, set()).add(run.product or None)
    return frozenset(label for label, seen in products.items() if len(seen) > 1)


@dataclass
class _Signatures:
    """One file's tier signatures, each built once per distinct set of tiers.

    A file's lines and branches hit few distinct sets (one, in a single-tier
    report), so each signature comes from the one builder
    (:func:`tier_signature`, :func:`line_tier_signature`) the first time its
    set is met and is read back after that.
    """

    tier_index: Mapping[str, int]
    _lines: dict[tuple[tuple[str, ...], tuple[str, ...]], str | None] = field(default_factory=dict)
    _plain: dict[tuple[str, ...], str | None] = field(default_factory=dict)

    def of_line(self, line: LineRecord, tiers_hit: tuple[str, ...]) -> str | None:
        """Return *line*'s signature; *tiers_hit* is its tiers with a positive hit, in order."""
        key = (tiers_hit, tuple(line.asserted) if line.asserted else ())
        if key not in self._lines:
            self._lines[key] = line_tier_signature(line, self.tier_index)
        return self._lines[key]

    def plain(self, tiers_hit: tuple[str, ...]) -> str | None:
        """Return the signature of *tiers_hit* with no tier asserted (a branch's, a run set's)."""
        if tiers_hit not in self._plain:
            self._plain[tiers_hit] = tier_signature(tiers_hit, (), self.tier_index)
        return self._plain[tiers_hit]


def _tally_lines(fr: FileRecord, stats: dict[str, Any], signatures: _Signatures) -> None:
    """Fill ``stats["lines"]`` and the stale and aging flags from *fr*'s lines, in line order."""
    line_stats = stats["lines"]
    per_tier, asserted_per_tier = line_stats["per_tier"], line_stats["asserted_per_tier"]
    tier_sets = line_stats["tier_sets"]
    hit = stale = aging = 0
    for lr in fr.lines.values():
        counts = lr.hits.counts
        if sum(counts.values()) > 0:
            hit += 1
        tiers_hit = tuple([t for t, n in counts.items() if n > 0])
        for tier in tiers_hit:
            if tier in per_tier:
                per_tier[tier] += 1
        # An asserted tier always carries its positive hit (see `apply_asserted_entries`).
        for tier in lr.asserted:
            if tier in asserted_per_tier:
                asserted_per_tier[tier] += 1
        _count_signature(tier_sets, signatures.of_line(lr, tiers_hit))
        if lr.state == "stale":
            stale += 1
        elif lr.state == "aging":
            aging += 1
    line_stats["total"] = len(fr.lines)
    line_stats["hit"] = hit
    line_stats["asserted_only"] = sum(n for sig, n in tier_sets.items() if asserted_only(sig))
    stats["flags"]["stale"] = stale
    stats["flags"]["aging"] = aging


def _tally_branches(fr: FileRecord, stats: dict[str, Any], signatures: _Signatures) -> None:
    """Fill ``stats["branches"]`` from *fr*'s branches, in line then branch order."""
    branch_stats = stats["branches"]
    per_tier, tier_sets = branch_stats["per_tier"], branch_stats["tier_sets"]
    total = hit = 0
    for lr in fr.lines.values():
        for b in lr.branches:
            total += 1
            counts = b.hits.counts
            if sum(counts.values()) > 0:
                hit += 1
            tiers_hit = tuple([t for t, n in counts.items() if n > 0])
            for tier in tiers_hit:
                if tier in per_tier:
                    per_tier[tier] += 1
            _count_signature(tier_sets, signatures.plain(tiers_hit))
    branch_stats["total"] = total
    branch_stats["hit"] = hit


def _tally_runs(
    fr: FileRecord,
    stats: dict[str, Any],
    signatures: _Signatures,
    runs_by_id: dict[int, RunRecord],
    mixed_labels: frozenset[str],
) -> None:
    """Fill the per-context and per-product maps of *stats* from the runs that hit *fr*'s lines."""
    ctx: dict[str, int] = {}
    products: dict[str, int] = {}
    ctx_products = stats["ctx_product_tier_sets"]
    for lr in fr.lines.values():
        if not lr.run_hits:
            continue
        labels: dict[str, set[str]] = {}
        seen_products: dict[str, set[str]] = {}
        pairs: dict[tuple[str, str], set[str]] = {}
        for run_id, count in lr.run_hits.items():
            if count <= 0:
                continue
            run = runs_by_id.get(run_id)
            if run is None:
                continue
            labels.setdefault(run.label, set()).add(run.tier)
            if run.product:
                seen_products.setdefault(run.product, set()).add(run.tier)
                if run.label in mixed_labels:
                    pairs.setdefault((run.label, run.product), set()).add(run.tier)
        for label, tiers_hit in labels.items():
            ctx[label] = ctx.get(label, 0) + 1
            if label in mixed_labels:
                ctx_products.setdefault(label, {})
            _count_signature(
                stats["ctx_tier_sets"].setdefault(label, {}), signatures.plain(tuple(tiers_hit))
            )
        for product, tiers_hit in seen_products.items():
            products[product] = products.get(product, 0) + 1
            _count_signature(
                stats["product_tier_sets"].setdefault(product, {}),
                signatures.plain(tuple(tiers_hit)),
            )
        for (label, product), tiers_hit in pairs.items():
            _count_signature(
                ctx_products[label].setdefault(product, {}), signatures.plain(tuple(tiers_hit))
            )
    stats["ctx_lines"] = ctx
    stats["product_lines"] = products


def _file_stats(
    fr: FileRecord,
    tier_order: list[str],
    runs_by_id: dict[int, RunRecord],
    mixed_labels: frozenset[str],
) -> dict[str, Any]:
    """Aggregate one file's :data:`Stats`.

    Iterates every :class:`LineRecord` the file has, including ones past
    the current source's EOF (shrunk-file tolerance) — they still count
    here even though they have no source line to annotate.

    ``ctx_lines`` and ``ctx_tier_sets`` are keyed by run label. A label in
    *mixed_labels* (see :func:`_mixed_product_labels`) also gets a
    ``ctx_product_tier_sets`` entry whenever it hit a line here: per product,
    the signatures of that (label, product) pair's runs alone. The entry is
    present (possibly empty) wherever the label is in ``ctx_tier_sets``, so a
    reader that finds the label there never falls back to the label's map.

    Three walks of the file's lines, one per group of maps (lines, branches,
    runs). Each map is filled in line order, which is the order its keys are
    emitted in.
    """
    stats = _empty_stats(tier_order)
    signatures = _Signatures(tier_index={tier: i for i, tier in enumerate(tier_order)})
    _tally_lines(fr, stats, signatures)
    _tally_branches(fr, stats, signatures)
    stats["flags"]["excluded"] = len(fr.excluded_lines)
    _tally_runs(fr, stats, signatures, runs_by_id, mixed_labels)
    return stats


# ----------------------------------------------------------------------
# Directory tree
# ----------------------------------------------------------------------


def _new_dir(name: str) -> dict[str, Any]:
    return {"name": name, "dirs": {}, "files": {}, "stats": None}


def _tree_parts(display_path: str) -> tuple[str, ...]:
    r"""Split a display path into tree-grouping parts.

    Drops a leading path anchor (``/`` or ``\\``) so the fallback
    (unstripped absolute path, when ``prefix`` doesn't match) still
    builds a sane nested tree instead of a bogus ``"/"``-named root
    child.
    """
    parts = Path(display_path).parts
    if parts and parts[0] in ("/", "\\"):
        parts = parts[1:]
    return parts


def _insert_file(
    root: dict[str, Any],
    parts: tuple[str, ...],
    file_node: dict[str, Any],
    stats: dict[str, Any],
    tier_order: list[str],
) -> None:
    node = root
    _add_stats(node["stats"], stats)
    for part in parts[:-1]:
        if part not in node["dirs"]:
            node["dirs"][part] = _new_dir(part)
            node["dirs"][part]["stats"] = _empty_stats(tier_order)
        node = node["dirs"][part]
        _add_stats(node["stats"], stats)
    node["files"][parts[-1]] = file_node


def _finalize(node: dict[str, Any]) -> dict[str, Any]:
    """Recursively sort a dir node's children by name (deterministic output)."""
    return {
        "name": node["name"],
        "dirs": [_finalize(node["dirs"][k]) for k in sorted(node["dirs"])],
        "files": [node["files"][k] for k in sorted(node["files"])],
        "stats": node["stats"],
    }


# ----------------------------------------------------------------------
# run_contrib
# ----------------------------------------------------------------------


def _build_run_contrib(store: CoverageStore, prefix: Path | None) -> dict[str, Any]:
    contrib: dict[int, dict[str, Any]] = {
        r.id: {"lines": 0, "revoked": 0, "files": {}} for r in store.runs
    }
    for fr in store.files():
        display_path = _display_path(fr, prefix)
        for lr in fr.lines.values():
            for run_id, count in lr.run_hits.items():
                if count > 0 and run_id in contrib:
                    bucket = contrib[run_id]
                    bucket["lines"] += 1
                    bucket["files"][display_path] = bucket["files"].get(display_path, 0) + 1
            for run_id in lr.stale_runs:
                if run_id in contrib:
                    contrib[run_id]["revoked"] += 1

    result: dict[str, Any] = {}
    for run_id, bucket in contrib.items():
        files_sorted = sorted(bucket["files"].items(), key=lambda kv: (-kv[1], kv[0]))
        result[str(run_id)] = {
            "lines": bucket["lines"],
            "revoked": bucket["revoked"],
            "files": [[path, n] for path, n in files_sorted],
        }
    return result


# ----------------------------------------------------------------------
# tickets
# ----------------------------------------------------------------------


def _build_ticket_summaries(
    store: CoverageStore, prefix: Path | None, stamp: str
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """Return (index summaries, per-ticket chunk payloads, deduped totals).

    Summaries are small and ride ``index.js``; the missing-line detail is
    deferred to a per-ticket chunk so boot cost stays constant regardless of
    how many tickets a mature project yields. Each chunk carries ``stamp`` (design
    §5: every data chunk does, so a stale bundle guard-screens instead of
    silently rendering against a newer report), mirroring how file chunks
    already carry it (``_build_file_chunk``).

    The third return value, ``tickets_totals``, is the DEDUPED project-truth
    behind the tickets page's aggregate StatsCard (design §6.1: "the overall
    card is project-truth; the rows sum to more"). Multi-ticket lines are the
    normal case (§2: a commit naming several ids attributes its lines to
    ALL of them), so summing the per-ticket rows below would double-count
    every such line — this instead counts each line AT MOST ONCE, in the
    same pass, by gating on ``line.ticket`` truthiness rather than iterating
    ``ticket_id in line.ticket``.
    """
    tier_index = {tier: i for i, tier in enumerate(store.tier_order)}
    # ticket -> display path -> signature ("" = no tier hit) -> owned line numbers.
    # The owned, covered and per-file figures are all read back from this one
    # accumulation (and `covered` is always the sum of a `tier_sets` map).
    # `per_tier_of` and `asserted_of` below feed the summaries' `per_tier` and
    # `asserted`: still emitted, pinned equal to their `tier_sets` derivation
    # by the emitter test, and no longer read by the web.
    owned_by_sig: dict[str, dict[str, dict[str, list[int]]]] = {}
    # Accumulated in the same pass — see ticket_export.build_ticket_export
    # for why this is not recomputed per ticket.
    per_tier_of: dict[str, dict[str, int]] = {}
    # ticket -> tier -> count of lines asserted (override-sourced) for that
    # tier, mirroring per_tier_of.
    asserted_of: dict[str, dict[str, int]] = {}
    ticket_sets: dict[str, dict[str, int]] = {}
    total_owned = 0
    total_per_tier: dict[str, int] = dict.fromkeys(store.tier_order, 0)
    total_asserted: dict[str, int] = dict.fromkeys(store.tier_order, 0)
    total_sets: dict[str, int] = {}
    for record in store.files():
        display = _display_path(record, prefix)
        for lineno, line in record.lines.items():
            if not line.ticket:
                continue
            sig = line_tier_signature(line, tier_index)
            # Deduped totals: this line counts ONCE here regardless of
            # how many tickets in `line.ticket` claim it — the opposite
            # of the per-ticket loop below, which deliberately DOES
            # attribute it to every ticket that names it.
            total_owned += 1
            _count_signature(total_sets, sig)
            for tier in store.tier_order:
                if line.hits.is_hit(tier):
                    total_per_tier[tier] += 1
                # An asserted tier always carries its positive hit (`apply_asserted_entries`
                # adds it with the mark), so this equals the signature's starred count.
                if tier in line.asserted:
                    total_asserted[tier] += 1
            for ticket_id in line.ticket:
                owned_by_sig.setdefault(ticket_id, {}).setdefault(display, {}).setdefault(
                    sig or "", []
                ).append(lineno)
                _count_signature(ticket_sets.setdefault(ticket_id, {}), sig)
                tiers = per_tier_of.setdefault(ticket_id, {})
                asserted_tiers = asserted_of.setdefault(ticket_id, {})
                for tier in store.tier_order:
                    if line.hits.is_hit(tier):
                        tiers[tier] = tiers.get(tier, 0) + 1
                    if tier in line.asserted:
                        asserted_tiers[tier] = asserted_tiers.get(tier, 0) + 1

    summaries: list[dict[str, Any]] = []
    chunks: dict[str, dict[str, Any]] = {}
    for ticket_id in sorted(owned_by_sig):
        rec = store.tickets.get(ticket_id)
        sets = ticket_sets.get(ticket_id, {})
        total = sum(len(v) for by_sig in owned_by_sig[ticket_id].values() for v in by_sig.values())
        covered = sum(sets.values())
        chunk = mangle_path(Path(ticket_id))
        summaries.append(
            {
                "id": ticket_id,
                "url": rec.url if rec else None,
                "owned": total,
                "covered": covered,
                "uncovered": total - covered,
                "per_tier": {
                    tier: per_tier_of.get(ticket_id, {}).get(tier, 0) for tier in store.tier_order
                },
                "asserted": {
                    tier: asserted_of.get(ticket_id, {}).get(tier, 0) for tier in store.tier_order
                },
                "tier_sets": sets,
                "chunk": chunk,
            }
        )
        files = []
        for display in sorted(owned_by_sig[ticket_id]):
            by_sig = owned_by_sig[ticket_id][display]
            files.append(
                {
                    "path": display,
                    "owned": sum(len(v) for v in by_sig.values()),
                    "tier_sets": {sig: len(v) for sig, v in by_sig.items() if sig},
                    "owned_by_signature": {
                        sig: _group_ranges(sorted(v)) for sig, v in by_sig.items()
                    },
                }
            )
        chunks[chunk] = {"stamp": stamp, "id": ticket_id, "files": files}

    total_covered = sum(total_sets.values())
    tickets_totals = {
        "owned": total_owned,
        "covered": total_covered,
        "uncovered": total_owned - total_covered,
        "per_tier": total_per_tier,
        "asserted": total_asserted,
        "tier_sets": total_sets,
    }
    return summaries, chunks, tickets_totals


# ----------------------------------------------------------------------
# Public API
# ----------------------------------------------------------------------


def build_index_payload(
    store: CoverageStore,
    *,
    report_title: str,
    prefix: Path | None,
    stamp: str,
) -> dict[str, Any]:
    """Build the ``IndexPayload`` dict written to ``cov_data/index.js``.

    Reads whatever exclusion data is already on each ``FileRecord`` —
    it does not scan source itself; :func:`emit_chunks` runs that scan
    (mirroring the retired Jinja renderer) and annotates the store before
    this function's per-file stats are computed.
    """
    tier_order = list(store.tier_order)
    tier_colors = _resolve_tier_colors(store, tier_order)
    tier_labels = {t: _label_for(t) for t in tier_order}
    runs_by_id = {r.id: r for r in store.runs}
    mixed_labels = _mixed_product_labels(store.runs)

    root = _new_dir(report_title)
    root["stats"] = _empty_stats(tier_order)
    for fr in store.files():
        display_path = _display_path(fr, prefix)
        stats = _file_stats(fr, tier_order, runs_by_id, mixed_labels)
        file_node = {
            "name": Path(display_path).name,
            "path": display_path,
            "chunk": mangle_path(fr.path),
            "stats": stats,
        }
        parts = _tree_parts(display_path)
        _insert_file(root, parts, file_node, stats, tier_order)

    tree = _finalize(root)
    ticket_summaries, _, tickets_totals = _build_ticket_summaries(store, prefix, stamp)

    return {
        "format": OTTO_COV_DATA_FORMAT,
        "stamp": stamp,
        "generated_at": report_timestamp(datetime.now(timezone.utc)),
        "otto_version": get_version(),
        "report_title": report_title,
        "tier_order": tier_order,
        "tier_labels": tier_labels,
        "tier_colors": tier_colors,
        "state_colors": dict(STATE_COLORS),
        "thresholds": store.thresholds.to_dict(),
        "stat_types": list(STAT_TYPES),
        "runs": [_run_json(r) for r in store.runs],
        "products": sorted({r.product for r in store.runs if r.product}),
        "overrides": [o.to_dict() for o in sorted(store.overrides, key=lambda o: o.id)],
        "run_contrib": _build_run_contrib(store, prefix),
        "total_lines": tree["stats"]["lines"]["total"],
        "tree": tree,
        "tickets": ticket_summaries,
        "tickets_totals": tickets_totals,
    }


def _build_file_chunk(
    fr: FileRecord,
    prefix: Path | None,
    stamp: str,
) -> dict[str, Any]:
    """Build one ``FileChunk`` dict, reading ``fr.excluded_lines`` off the record.

    The annotation is produced upstream by the reporter's exclusion filter
    stage, which deleted the excluded line records before rendering began.
    This function only reads it; the renderer no longer scans source.
    """
    try:
        source_text = for_display(read_source_text(fr.path))
    except OSError as e:
        logger.warning(
            "Could not read source %s (%s); its chunk will have an empty source.",
            fr.path,
            e,
        )
        source_text = ""

    lines_json = {str(lineno): _line_to_json(lr) for lineno, lr in fr.lines.items()}

    return {
        "stamp": stamp,
        "chunk": mangle_path(fr.path),
        "path": _display_path(fr, prefix),
        "source": source_text,
        "lines": lines_json,
        "excluded": sorted(fr.excluded_lines),
    }


def emit_chunks(
    store: CoverageStore,
    output_dir: Path,
    *,
    report_title: str,
    prefix: Path | None,
    stamp: str,
) -> None:
    """Write ``cov_data/index.js`` and one ``cov_data/files/<mangled>.js`` per file.

    Exclusion is already resolved by the time this runs: the reporter's
    filter stage deleted the excluded line records and annotated
    ``FileRecord.excluded_lines``, so the index payload's per-node
    ``flags.excluded`` counts and each chunk's ``excluded`` list both read
    that annotation rather than re-deriving it from source.

    Also writes one ``cov_data/tickets/<mangled>.js`` per ticket carrying its
    missing-line detail (deferred off ``index.js`` — see
    ``_build_ticket_summaries``); the ``tickets`` directory is skipped
    entirely when the store has no ticket data.

    Also writes ``cov_data/search.js`` (a report-wide text index: every
    file's source plus its ``line_states`` string, in tree order) and
    ``cov_data/symbols.js`` (every ``FileRecord.functions`` entry, sorted by
    name/path/line), both for the on-demand search palette. Each file's
    source is read exactly once, in the per-file-chunk loop, and reused to
    build the search chunk rather than re-read from disk.
    """
    cov_data_dir = output_dir / "cov_data"
    files_dir = cov_data_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    records: dict[str, FileRecord] = {}
    sources: dict[str, str] = {}
    for fr in store.files():
        chunk = _build_file_chunk(fr, prefix, stamp)
        records[chunk["chunk"]] = fr
        sources[chunk["chunk"]] = chunk["source"]
        out = files_dir / f"{chunk['chunk']}.js"
        out.write_text(f"window.__OTTO_COV_FILE__({json.dumps(chunk)});\n")

    _, ticket_chunks, _ = _build_ticket_summaries(store, prefix, stamp)
    if ticket_chunks:
        tickets_dir = cov_data_dir / "tickets"
        tickets_dir.mkdir(parents=True, exist_ok=True)
        for chunk_id, chunk_payload in ticket_chunks.items():
            out = tickets_dir / f"{chunk_id}.js"
            out.write_text(
                f"window.__OTTO_COV_TICKET__({json.dumps(chunk_id)}, "
                f"{json.dumps(chunk_payload)});\n"
            )

    payload = build_index_payload(store, report_title=report_title, prefix=prefix, stamp=stamp)

    search_text = (
        f"window.__OTTO_COV_SEARCH__("
        f"{json.dumps(build_search_payload(payload['tree'], records, sources, stamp))});\n"
    )
    (cov_data_dir / "search.js").write_text(search_text)
    if len(search_text.encode()) > SEARCH_CHUNK_WARN_BYTES:
        logger.warning(
            "cov_data/search.js is %d bytes, over the %d-byte sizing rule; "
            "shard it by top-level directory (coverage search spec §6.4)",
            len(search_text.encode()),
            SEARCH_CHUNK_WARN_BYTES,
        )
    (cov_data_dir / "symbols.js").write_text(
        f"window.__OTTO_COV_SYMBOLS__({json.dumps(build_symbols_payload(store, prefix, stamp))});\n"
    )

    (cov_data_dir / "index.js").write_text(f"window.__OTTO_COV__ = {json.dumps(payload)};\n")
