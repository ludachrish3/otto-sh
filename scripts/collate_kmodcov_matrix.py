"""Fold a `make kmodcov` run's observation records into ``schemas/kmodcov_matrix.json``.

**THE ONLY WRITER OF A ``measured-*`` VERDICT** for the kmodcov compatibility
matrix (design 2026-09-18 §4.5). ``tests/_fixtures/kmodcov_matrix.py``'s
``rewrite_matrix_axes`` adds and removes CELLS and copies verdicts across; a
verdict enters the artifact here or nowhere.

Usage, from the repo root::

    uv run python -m scripts.collate_kmodcov_matrix           # report only, writes nothing
    uv run python -m scripts.collate_kmodcov_matrix --write   # fold the records in
    uv run python -m scripts.collate_kmodcov_matrix --records DIR --matrix FILE

``-m`` and not a path, for the reason ``scripts/collate_support_matrix.py``
gives: the ``tests`` package this reads the axes and the record format from
is on ``sys.path`` because python put the repo root there.

THE FIVE RULES, each structural:

1. A record naming a nodeid no surface holds, or a profile no column holds,
   is discarded and counted in the report with its reason.
2. A cell the run drew becomes ``measured-ok`` on ``passed`` and
   ``measured-broken`` on ``failed`` or ``error``; a ``skipped`` record is
   discarded with its reason and moves nothing.
3. A bed cell becomes ``measured-ok`` only if the column's control record
   of the same ``run_id`` is ``passed``; otherwise the cell is written
   ``measured-broken`` with the reason in the report and in its
   ``failure_summary`` — a contract whose instrument did not demonstrate it
   could fail is not evidence. The build columns have no control and their
   cells say so (``control: null``), and so do the guest and methods
   columns'. A column whose cells stand on a clearance note (``CLEARANCE``
   in ``tests/_fixtures/kmodcov_matrix.py``) gets ``measured-ok`` only when
   its profile carries that note and the note clears it now; a pass without
   both moves nothing (the cell stays exactly as it was: the module did not
   break, and the pass is no claim), and the refusal is reported and the run
   exits 1, as for a control that did not pass. Such a column's existing
   ``measured-ok`` cells are retracted to ``untested``, the note named in
   the report, once the note no longer clears it: they stood on that note.
   A retraction is reported only; it leaves the exit code unchanged. A
   retired column is never retracted: it cannot be measured again, so its
   cells stay, and the page shows them unclaimed while the note does not
   clear them.
   A record for a column whose route is recorded unsupported is discarded
   with its reason: that column's cells stay untested. A record for a
   retired column (``"lane": "retired"``) is discarded with its reason:
   the lane no longer runs it, and its cells stay as they were measured.
4. A cell the run did not draw is copied across unchanged; the collator
   never downgrades what it did not measure, but for a retraction under
   rule 3.
5. Nothing here runs a version-control command; the release stage's
   snapshot, gate and commit live in the Makefile.

A record whose provenance is null (its build fixture never produced a
toolchain, so the compiler could not even be named) is discarded with its
reason rather than written: the lane has already failed loudly on that
compiler, and a verdict without a version would be a verdict about nothing.
A methods record must name its base guest's release and compiler too.

A guest, roundtrip or methods record names the kernel image it ran on, and says
whether that image was compared with the pin on the boot the test used. A
record that says neither is discarded. A pass on an image nobody checked is
discarded too: it is no evidence about the pinned guest. A failure on one is
written, without the digest: the test may have failed before any guest booted.
"""

import argparse
import copy
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from tests._fixtures import kmodcov_matrix
from tests._fixtures.kmodcov_matrix import (
    BED,
    CLEARANCE,
    CONTROL_SURFACE,
    GUEST,
    MATRIX_PATH,
    MEASURED_BROKEN,
    MEASURED_OK,
    METHODS,
    RETIRED,
    ROUNDTRIP,
    UNTESTED,
    surface_for,
    validation_errors,
)
from tests.e2e.cov._kmodcov_observation import (
    DEFAULT_OBSERVATIONS_DIR,
    FORMAT,
    OBSERVATION,
    read_records,
)

PASSED = "passed"
EVIDENTIAL = frozenset({"passed", "failed", "error"})
_GUEST_VENUES = frozenset({GUEST, ROUNDTRIP, METHODS})


@dataclass
class Discarded:
    """One reason records were dropped, with the records themselves."""

    reason: str
    records: "list[dict]" = field(default_factory=list)

    def line(self) -> str:
        """One report line: how many, why, and a sample so it can be chased."""
        sample = sorted({r.get("item") or "?" for r in self.records})[:3]
        return f"  {len(self.records):4d}  {self.reason}\n        e.g. {', '.join(sample)}"


@dataclass
class Collation:
    """Everything one collation decided, so the report and the write share a source."""

    matrix: dict
    changed: "dict[tuple[str, str], tuple[dict, dict]]" = field(default_factory=dict)
    unchanged_with_records: "list[tuple[str, str]]" = field(default_factory=list)
    refused_reasons: "list[str]" = field(default_factory=list)
    discarded: "list[Discarded]" = field(default_factory=list)
    retracted: "list[str]" = field(default_factory=list)
    kept: int = 0

    @property
    def ok(self) -> bool:
        """Whether every cell this run drew got a backed verdict (control, attribution)."""
        return not self.refused_reasons


def _names_its_image(record: dict) -> bool:
    """Whether *record* names every guest image it is about, and says if they were checked."""
    if record["venue"] not in _GUEST_VENUES:
        return True
    digests = ["image_sha256", *(["base_image_sha256"] if record["venue"] == METHODS else [])]
    return isinstance(record.get("image_verified"), bool) and all(record.get(d) for d in digests)


def _bucket(records: "list[dict]", matrix: dict) -> "tuple[list[dict], list[Discarded]]":
    columns = {p["id"]: p["venue"] for p in matrix["profiles"]}
    unsupported = {p["id"] for p in matrix["profiles"] if "unsupported" in p}
    retired = {p["id"] for p in matrix["profiles"] if p.get("lane") == RETIRED}
    reasons = (
        f"not format {FORMAT} -- an unversioned or future record, unreadable here",
        "not an observation record",
        "names no surface -- the nodeid is not a contract the table holds",
        "names no column -- the profile is not one the Makefile default measures",
        (
            "names a column of another venue -- the profile exists, but not in the "
            "venue this record claims"
        ),
        (
            "row and column do not meet -- this contract is not measured in that venue "
            "(the grid holds each venue's rows by that venue's columns: bed, build, guest, "
            "roundtrip, methods)"
        ),
        (
            "not evidence about the contract -- a skip, an xfail or an unexpected pass "
            "is a statement about the run, not the compiler"
        ),
        (
            "no provenance -- the build fixture never produced a toolchain, so the "
            "compiler is unnamed"
        ),
        (
            "no base provenance -- a methods record names both guests' kernel release "
            "and compiler, and this one lacks its base guest's"
        ),
        (
            "names an unsupported column -- the route is recorded unsupported, so its "
            "cells stay untested whatever a run of it says"
        ),
        (
            "names a retired column -- the lane no longer runs it, so its cells stay as "
            "they were measured whatever a run of it says"
        ),
        (
            "names no kernel image -- a record of a guest gives the digest of the image it "
            "ran on and whether that boot's image was checked"
        ),
        (
            "passed on an unverified kernel image -- the image that booted was not compared "
            "with the pinned one"
        ),
    )
    buckets = {reason: Discarded(reason) for reason in reasons}
    kept: "list[dict]" = []
    for r in records:
        surface = surface_for(r.get("nodeid", ""))
        if r.get("format") != FORMAT:
            buckets[reasons[0]].records.append(r)
        elif r.get("kind") != OBSERVATION:
            buckets[reasons[1]].records.append(r)
        elif surface is None:
            buckets[reasons[2]].records.append(r)
        elif r.get("profile") not in columns:
            buckets[reasons[3]].records.append(r)
        elif r["profile"] in retired:
            buckets[reasons[10]].records.append(r)
        elif r["profile"] in unsupported:
            buckets[reasons[9]].records.append(r)
        elif columns[r["profile"]] != r.get("venue"):
            buckets[reasons[4]].records.append(r)
        elif surface.venue != columns[r["profile"]]:
            buckets[reasons[5]].records.append(r)
        elif r.get("outcome") not in EVIDENTIAL:
            buckets[reasons[6]].records.append(r)
        elif not r.get("compiler_version") or not r.get("kernel_release"):
            buckets[reasons[7]].records.append(r)
        elif r["venue"] == METHODS and not (
            r.get("base_release") and r.get("base_compiler_version")
        ):
            buckets[reasons[8]].records.append(r)
        elif not _names_its_image(r):
            buckets[reasons[11]].records.append(r)
        elif r["venue"] in _GUEST_VENUES and r["outcome"] == PASSED and not r["image_verified"]:
            buckets[reasons[12]].records.append(r)
        else:
            kept.append(r)
    return kept, [b for b in buckets.values() if b.records]


def _controls(kept: "list[dict]") -> "dict[tuple[str, str], dict]":
    """``(profile, run_id)`` -> the control's record, for every bed column a run drew."""
    return {
        (r["profile"], r["run_id"]): r
        for r in kept
        if r["nodeid"] == CONTROL_SURFACE.contract and r["venue"] == BED
    }


def _cell(record: dict, control: "dict | None", profile: dict) -> "tuple[dict | None, str | None]":
    """Build the cell *record* earns, and the rule-3 reason when nothing backed it.

    A cell of None is a refused pass: the clearance note is missing from the
    column or no longer clears it, so the record moves nothing and the cell
    stays exactly as it was.
    """
    cell = {
        "status": MEASURED_OK if record["outcome"] == PASSED else MEASURED_BROKEN,
        "nodeid": record["nodeid"],
        "venue": record["venue"],
        "as_of": record["as_of"],
        "outcome": record["outcome"],
        "compiler_version": record["compiler_version"],
        "kernel_release": record["kernel_release"],
        "control": CONTROL_SURFACE.contract if record["venue"] == BED else None,
    }
    if record["venue"] == METHODS:
        cell["base_release"] = record["base_release"]
        cell["base_compiler_version"] = record["base_compiler_version"]
    if record.get("image_verified"):
        cell["image_sha256"] = record["image_sha256"]
        if record["venue"] == METHODS:
            cell["base_image_sha256"] = record["base_image_sha256"]
    why = None
    if record["venue"] == BED and (control is None or control["outcome"] != PASSED):
        how = (
            "no control record in this run"
            if control is None
            else f"the control {control['outcome']}"
        )
        why = f"{CONTROL_SURFACE.contract}: {how}"
        cell["status"] = MEASURED_BROKEN
    note = CLEARANCE.get(record["profile"])
    if note is not None and record["outcome"] == PASSED:
        # The module did not break, so the cell is not broken; nor is the pass a claim.
        if profile.get("attribution") != note:
            return None, (
                f"{record['profile']}: no attribution note {note} on the column -- its cells "
                "are not claimed until that note clears them"
            )
        if not kmodcov_matrix.cleared(record["profile"]):
            return None, (
                f"{record['profile']}: {note} does not clear the column now -- its cells "
                "are not claimed until it does"
            )
    if cell["status"] == MEASURED_BROKEN:
        own = record.get("failure_summary") or record["outcome"]
        cell["failure_summary"] = (
            f"{own}; {why}" if why and record["outcome"] != PASSED else (why or own)
        )
    return cell, why


def _retract(result: Collation) -> None:
    """Untest the measured-ok cells of every column whose clearance note no longer clears it."""
    for profile in result.matrix["profiles"]:
        note = CLEARANCE.get(profile["id"])
        # A retired column is never measured again, so its cells are kept; the page
        # shows them unclaimed while the note does not clear them.
        if profile.get("lane") == RETIRED:
            continue
        if note is None or kmodcov_matrix.cleared(profile["id"]):
            continue
        for surface, row in result.matrix["cells"].items():
            before = row.get(profile["id"])
            if before is None or before["status"] != MEASURED_OK:
                continue
            row[profile["id"]] = dict(UNTESTED)
            result.changed[(surface, profile["id"])] = (before, dict(UNTESTED))
            result.retracted.append(f"{surface} x {profile['id']}: {note} no longer clears it")


def collate(matrix: dict, records: "list[dict]") -> Collation:
    """Fold *records* into *matrix*.

    No clock and no environment; the only file read is each clearance note's
    verdict line, through :func:`~tests._fixtures.kmodcov_matrix.cleared`.
    """
    kept, discarded = _bucket(records, matrix)
    result = Collation(matrix=copy.deepcopy(matrix), discarded=discarded, kept=len(kept))
    _retract(result)
    controls = _controls(kept)
    columns = {p["id"]: p for p in matrix["profiles"]}
    for record in sorted(kept, key=lambda r: (r["nodeid"], r["profile"])):
        surface = surface_for(record["nodeid"])  # kept by _bucket, so never None here
        where = (surface.id, record["profile"])
        control = controls.get((record["profile"], record["run_id"]))
        cell, why = _cell(record, control, columns[record["profile"]])
        if why is not None:
            result.refused_reasons.append(f"{where[0]} x {where[1]}: {why}")
        if cell is None:
            continue
        before = result.matrix["cells"][where[0]][where[1]]
        if cell == before:
            result.unchanged_with_records.append(where)
            continue
        result.matrix["cells"][where[0]][where[1]] = cell
        # A cell retracted above and measured again keeps the verdict it had
        # before this run as its `before`, not the retraction's untested.
        first = result.changed.get(where, (before, None))[0]
        result.changed[where] = (first, cell)
    return result


def report(result: Collation, *, records_dir: Path, writing: bool) -> "list[str]":
    """Render *result* as the lines `main` prints, attributing every discard and change."""
    lines = [f"collate: {result.kept} usable record(s) from {records_dir}"]
    if result.discarded:
        total = sum(len(b.records) for b in result.discarded)
        lines.append(f"DISCARDED {total} record(s), every one attributed:")
        lines.extend(b.line() for b in result.discarded)
    if result.changed:
        lines.append(f"{len(result.changed)} cell(s) CHANGED:")
        for (surface, profile), (before, after) in sorted(result.changed.items()):
            moved = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
            what = (
                f"{before['status']} -> {after['status']}"
                if before["status"] != after["status"]
                else f"{after['status']}, changed: {', '.join(moved)}"
            )
            lines.append(f"  {surface} x {profile}: {what}")
    if result.unchanged_with_records:
        lines.append(
            f"{len(result.unchanged_with_records)} cell(s) re-measured to the same verdict"
        )
    untouched = sum(
        1
        for s, row in result.matrix["cells"].items()
        for p in row
        if (s, p) not in result.changed and (s, p) not in result.unchanged_with_records
    )
    lines.append(f"{untouched} cell(s) had NO record and were left untouched (never downgraded)")
    if result.retracted:
        lines.append(
            f"RETRACTED {len(result.retracted)} measured-ok cell(s) to untested -- the "
            "clearance note they stood on no longer clears their column:"
        )
        lines.extend(f"  {why}" for why in result.retracted)
    if result.refused_reasons:
        lines.append(
            f"CONTROL OR ATTRIBUTION DID NOT BACK {len(result.refused_reasons)} cell(s) "
            "-- written measured-broken (control) or left as they were (attribution):"
        )
        lines.extend(f"  {why}" for why in result.refused_reasons)
    if writing:
        lines.append("artifact written")
    elif not result.changed:
        lines.append("no cell changed, so nothing was written")
    else:
        lines.append(f"{len(result.changed)} cell(s) WOULD change -- pass --write to fold them in")
    return lines


def main(argv: "list[str]") -> int:
    """CLI entry point: collate, report, and (with ``--write``) fold the result in."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--records", type=Path, default=DEFAULT_OBSERVATIONS_DIR)
    parser.add_argument("--matrix", type=Path, default=MATRIX_PATH)
    parser.add_argument(
        "--write", action="store_true", help="fold the records in; otherwise report only"
    )
    args = parser.parse_args(argv)
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    result = collate(matrix, read_records(args.records))
    problems = validation_errors(result.matrix)
    if problems:
        print("\n".join([*report(result, records_dir=args.records, writing=False), *problems]))
        return 2
    writing = args.write and bool(result.changed)
    if writing:
        args.matrix.write_text(json.dumps(result.matrix, indent=2) + "\n", encoding="utf-8")
    print("\n".join(report(result, records_dir=args.records, writing=writing)))
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
