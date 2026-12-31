#!/usr/bin/env python3
"""Classify what a re-collated support matrix would change, and refuse a downgrade.

The release re-measures the bed and commits the result (``make release-matrix``).
Most of what a re-measure produces needs nobody's attention: a cell that went
from broken to ok, a newly added host that works, a cell whose evidence moved
under an unchanged verdict. What DOES need a person is a claim that otto is
broken -- that is either a real regression, in which case the release must stop,
or a known gap, in which case it should be recorded deliberately rather than
swept into a release nobody read.

So the gate is DIRECTIONAL rather than a diff check:

* BLOCKING when the new status is ``measured-broken`` and the old one is not,
  or when a ``measured-ok`` verdict is lost for any reason.
* ALLOWED otherwise -- improvements, new non-broken cells, and
  ``untested -> not-observable``, which makes no claim about the product.
* REMOVED cells are reported and never block: a surface or profile leaving the
  tree is a tree change, not a measurement.

A PART of a run (``make conformance-bed-unix``, ``-guests``) measures only the elements it
owns, so it is judged by two rules of its own, built from the same transitions
(:func:`new_broken`, :func:`lost_elements`); ``scripts/collate_support_matrix.py --part``
applies them to its own records.

A row that was SPLIT is compared with the row it came from. ``schemas/support_matrix_changes.json``
lists each split under ``splits`` (``{"row": OLD, "into": [ROW, ...]}``), and a cell of a row it
names that the baseline has no verdict for is judged from OLD's cell (:func:`inherited`): a
failure OLD already had is not a new one, and a pass OLD had is not lost by being divided.
A split a landing adds names an OLD its base has and ROWs its candidate has. After the
landing it stays, and says nothing of a cell that has a verdict of its own; it can be deleted
once each has.

A pass of OLD that a new row cannot observe is lost, unless the split names the cell under
``absent`` (``{"row", "profile", "reason"}``): that ROW's part of the promise does not exist on
the device. Another ROW of the split still has to be ``measured-ok`` there.

THE BASELINE is the matrix the run started from (``--baseline``), and beside it, with
``--against REF``, that file as the landing's base has it (the merge base of REF and HEAD). A
landing that adds rows writes them into the file itself, so its own working tree cannot say
what was measured before it; and a pass the landing measured is in no base. Each is compared
alone by the same rules, and the findings are merged (:func:`merged`).

A change against the base that is wanted is ACCEPTED by an entry under ``transitions`` of the
same changes file, ``{"row", "profile", "was", "now", "reason"}``, that the base does not have
yet: it belongs to the landing that adds it, and says nothing once it has landed, so a later
landing can delete it. ``was`` is ``null`` for a cell the base does not have: a new row, or a new
host, whose first measurement is a known gap. A change
against the matrix the run started from is accepted by committing the new matrix.

Usage, from the root of the checkout::

    python scripts/check_matrix_downgrades.py --baseline OLD.json [--candidate NEW.json]
        [--against REF] [--changes CHANGES.json]

Exit codes: 0 nothing blocking, 1 at least one blocking transition, 2 the input
could not be read. Two and one are distinct on purpose -- a parse failure must
never be mistaken for a clean gate, nor for a downgrade someone would then go
looking for in a diff that does not contain one.
"""

import argparse
import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.gate_stamp_common import GateError, _git, committed_text  # noqa: E402

MATRIX_PATH = Path("schemas/support_matrix.json")
CHANGES_PATH = Path("schemas/support_matrix_changes.json")

MEASURED_OK = "measured-ok"
MEASURED_BROKEN = "measured-broken"
NOT_OBSERVABLE = "not-observable"
UNTESTED = "untested"

BLOCKING = "blocking"
ACCEPTED = "accepted"
ALLOWED = "allowed"
REMOVED = "removed"


@dataclass(frozen=True)
class Transition:
    """One cell's status change, and which side of the gate it falls on."""

    surface: str
    profile: str
    old: "str | None"
    new: "str | None"
    kind: str

    @property
    def line(self) -> str:
        """The one-line rendering a reviewer reads in the release log."""
        old = self.old or "(absent)"
        new = self.new or "(absent)"
        return f"  {self.surface} x {self.profile}: {old} -> {new}"


def classify(old_status: "str | None", new_status: "str | None") -> str:
    """Which side of the gate a single cell's transition falls on.

    Two rules, and they overlap deliberately: ``measured-ok -> measured-broken``
    is caught by both, because it is both a new brokenness claim and a lost
    verdict, and neither rule should be the only thing standing in front of it.
    """
    if new_status is None:
        return REMOVED
    if new_status == MEASURED_BROKEN and old_status != MEASURED_BROKEN:
        return BLOCKING
    if old_status == MEASURED_OK and new_status != MEASURED_OK:
        return BLOCKING
    return ALLOWED


def _statuses(matrix: dict) -> "dict[tuple[str, str], str]":
    return {
        (surface, profile): cell.get("status")
        for surface, row in matrix.get("cells", {}).items()
        for profile, cell in row.items()
    }


@dataclass(frozen=True)
class Splits:
    """The declared splits, as a comparison reads them."""

    came_from: "Mapping[str, str]" = field(default_factory=dict)
    """Each row a split made, with the row it came from."""

    absent: "frozenset[tuple[str, str]]" = frozenset()
    """The cells, a new row and a profile, whose part of the old promise is not there to ask."""

    def kept_beside(self, row: str, profile: str, after: "Mapping[tuple[str, str], str]") -> bool:
        """Whether *after* has another row of *row*'s split ``measured-ok`` on *profile*."""
        return any(
            after.get((other, profile)) == MEASURED_OK
            for other, old in self.came_from.items()
            if old == self.came_from[row] and other != row
        )


NO_SPLITS = Splits()
_ABSENT_FIELDS = ("row", "profile", "reason")


def split_rows(changes: dict) -> Splits:
    """Read the splits of *changes*.

    Raises:
        ValueError: two splits make one row, whose predecessor would then be a guess; or an
            ``absent`` entry lacks a field or names a row its split does not make.
    """
    came_from: "dict[str, str]" = {}
    absent: "set[tuple[str, str]]" = set()
    for split in changes.get("splits", []):
        for row in split["into"]:
            if row in came_from:
                raise ValueError(
                    f"two splits make {row!r}: {came_from[row]!r} and {split['row']!r}"
                )
            came_from[row] = split["row"]
        for entry in split.get("absent", []):
            missing = [name for name in _ABSENT_FIELDS if not entry.get(name)]
            if missing or entry["row"] not in split["into"]:
                why = f"gives no {', '.join(missing)}" if missing else "is of no row it makes"
                raise ValueError(f"the split of {split['row']!r}: the absent cell {entry} {why}")
            absent.add((entry["row"], entry["profile"]))
    return Splits(came_from, frozenset(absent))


def check_new_split(split: dict, base: dict, candidate: dict) -> None:
    """Refuse a *split* its landing adds that does not fit the two matrices it is between.

    An ``absent`` cell not measured yet is left to the comparison, which has its pass lost.

    Raises:
        ValueError: *base* lacks the old row, *candidate* lacks a new one, or an ``absent`` cell
            is not one: *base* has no pass there, or *candidate* has a verdict.
    """
    where = f"the split of {split['row']!r}"
    if split["row"] not in base["cells"]:
        raise ValueError(f"{where}: the base has no such row")
    unknown = [row for row in split["into"] if row not in candidate["cells"]]
    if unknown:
        raise ValueError(f"{where}: the candidate has no row {', '.join(unknown)}")
    before, after = _statuses(base), _statuses(candidate)
    for entry in split.get("absent", []):
        was = before.get((split["row"], entry["profile"]))
        now = after.get((entry["row"], entry["profile"]))
        if was != MEASURED_OK or now not in (NOT_OBSERVABLE, UNTESTED):
            raise ValueError(
                f"{where}: {entry['row']} x {entry['profile']} is no absent cell: "
                f"{was or '(absent)'} -> {now or '(absent)'}"
            )


def inherited(
    before: "Mapping[tuple[str, str], str]",
    key: "tuple[str, str]",
    new: "str | None",
    splits: Splits,
    after: "Mapping[tuple[str, str], str]",
) -> "str | None":
    """Return the status *key*, a row and a profile, had before: a split row's, its old row's.

    Only where *before* has no verdict of its own for it. And not for a cell that cannot be
    observed (*new*), where the split says so (:attr:`Splits.absent`) and another of its rows
    keeps the pass in *after* (:meth:`Splits.kept_beside`).
    """
    old = before.get(key)
    surface, profile = key
    if old not in (None, UNTESTED) or surface not in splits.came_from:
        return old
    absent = new == NOT_OBSERVABLE and key in splits.absent
    if absent and splits.kept_beside(surface, profile, after):
        return old
    return before.get((splits.came_from[surface], profile), old)


def transitions(baseline: dict, candidate: dict, splits: Splits = NO_SPLITS) -> "list[Transition]":
    """Every cell whose status differs, plus every cell the candidate dropped.

    A cell of a row a split made (:func:`split_rows`) is compared as :func:`inherited` says.

    Sorted, so a release log and a hand-run report the same order and a reader
    comparing two runs is comparing like with like.
    """
    before = _statuses(baseline)
    after = _statuses(candidate)
    out: "list[Transition]" = []
    for key in sorted(before.keys() | after.keys()):
        new = after.get(key)
        old = before.get(key) if new is None else inherited(before, key, new, splits, after)
        if old == new:
            continue
        out.append(Transition(key[0], key[1], old, new, classify(old, new)))
    return out


def new_broken(baseline: dict, candidate: dict, splits: Splits = NO_SPLITS) -> "list[Transition]":
    """Return the cells *candidate* makes ``measured-broken`` that *baseline* did not have so.

    The first of :func:`classify`'s two rules, alone: what a part's fold is judged by, since
    its fold holds only the elements it measured and so cannot say a ``measured-ok`` is lost.
    """
    return [
        t
        for t in transitions(baseline, candidate, splits)
        if t.kind == BLOCKING and t.new == MEASURED_BROKEN
    ]


def lost_elements(
    baseline: dict, observed: "set[tuple[str, str, str]]", owns: "Callable[[str], bool]"
) -> "list[tuple[str, str, str]]":
    """Return the ``(surface, profile, element)`` of every ``measured-ok`` element a run lost.

    A *baseline* cell that is ``measured-ok`` names the elements it was measured on
    (``observed_on``). Each one *owns* says the run measures, and *observed* (the triples the
    run observed) lacks, is lost. Sorted, like :func:`transitions`.
    """
    return sorted(
        (surface, profile, element)
        for surface, row in baseline.get("cells", {}).items()
        for profile, cell in row.items()
        if cell.get("status") == MEASURED_OK
        for element in cell.get("observed_on", [])
        if owns(element) and (surface, profile, element) not in observed
    )


_HEADINGS = [
    (BLOCKING, "NEEDS A PERSON — a broken claim, or a lost measured-ok verdict"),
    (ACCEPTED, "accepted by this landing, each for the reason its entry gives"),
    (ALLOWED, "auto-accepted — improvements and new non-broken cells"),
    (REMOVED, "removed from the grid (a tree change, never a measurement)"),
]


def read_changes(path: Path) -> dict:
    """Read the declared changes of the matrix's rows in *path*; none if it is absent."""
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


_ENTRY_FIELDS = ("row", "profile", "was", "now", "reason")


def accepted_changes(changes: dict, landed: dict) -> "set[Transition]":
    """Each blocking change *changes* accepts, and *landed*, the same file at the base, does not.

    An entry under ``transitions`` speaks for the landing that adds it, and is the change it
    accepts: another reason for one that landed does not accept it again.

    Raises:
        ValueError: an entry lacks a field, or gives no reason. Only ``was`` may be null, and it
            has to be written.
    """
    for entry in changes.get("transitions", []):
        missing = [
            name
            for name in _ENTRY_FIELDS
            if not entry.get(name) and not (name == "was" and entry.get(name, "") is None)
        ]
        if missing:
            raise ValueError(f"the transition {entry} gives no {', '.join(missing)}")
    return _declared(changes) - _declared(landed)


def _declared(changes: dict) -> "set[Transition]":
    """Return the changes the entries of *changes* name, whatever else each says."""
    return {
        Transition(entry["row"], entry["profile"], entry["was"], entry["now"], BLOCKING)
        for entry in changes.get("transitions", [])
    }


def merged(*found: "list[Transition]") -> "list[Transition]":
    """Every transition of all *found* once, but for a cell only its gravest kind."""
    grave = [kind for kind, _ in _HEADINGS]
    every = dict.fromkeys(one for transitions_ in found for one in transitions_)
    worst: "dict[tuple[str, str], int]" = {}
    for one in every:
        cell = (one.surface, one.profile)
        worst[cell] = min(grave.index(one.kind), worst.get(cell, len(grave)))
    kept = [one for one in every if grave.index(one.kind) == worst[one.surface, one.profile]]
    return sorted(kept, key=lambda one: (one.surface, one.profile))


def _committed(path: Path, base: str) -> "dict | None":
    """*path* as the commit *base* has it, parsed; ``None`` where it has none."""
    text = committed_text(REPO_ROOT, base, path.as_posix())
    return None if text is None else json.loads(text)


def against_base(
    matrix: Path, changes_path: Path, ref: str, candidate: dict, changes: dict
) -> "list[Transition]":
    """Compare *candidate* with *matrix* at the merge base of *ref* and HEAD.

    Each change this landing accepts is marked so.

    Raises:
        FileNotFoundError: the base has no *matrix*.
        ValueError: a split this landing adds does not fit (:func:`check_new_split`).
    """
    base = _git(REPO_ROOT, "merge-base", ref, "HEAD").strip()
    baseline = _committed(matrix, base)
    if baseline is None:
        raise FileNotFoundError(f"{matrix} at {base[:12]}, the merge base of {ref} and HEAD")
    landed = _committed(changes_path, base) or {}
    for split in changes.get("splits", []):
        if split not in landed.get("splits", []):
            check_new_split(split, baseline, candidate)
    accepted = accepted_changes(changes, landed)
    return [
        replace(t, kind=ACCEPTED) if t in accepted else t
        for t in transitions(baseline, candidate, split_rows(changes))
    ]


def _remedy(candidate: Path, changes: Path, against: "str | None") -> str:
    """How a refused change is accepted."""
    committed = f"Review the diff, commit {candidate} yourself, and re-run."
    if against is None:
        return committed
    return (
        f"{committed} Where the change is from what {against} holds, also give it an entry "
        f"with its reason under `transitions` in {changes}."
    )


def main(argv: "list[str]") -> int:
    """Report every status change, and refuse the ones a person must see."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, default=MATRIX_PATH)
    parser.add_argument("--changes", type=Path, default=CHANGES_PATH)
    parser.add_argument(
        "--against",
        metavar="REF",
        help="compare also with --baseline as the merge base of REF and HEAD has it",
    )
    args = parser.parse_args(argv)

    try:
        started = json.loads(args.baseline.read_text(encoding="utf-8"))
        candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
        changes = read_changes(args.changes)
        changed = transitions(started, candidate, split_rows(changes))
        if args.against is not None:
            base = against_base(args.baseline, args.changes, args.against, candidate, changes)
            changed = merged(changed, base)
    except (OSError, ValueError, GateError) as e:
        print(f"matrix gate: cannot read the matrices to compare: {e!r}", file=sys.stderr)
        return 2

    if not changed:
        print("matrix gate: no cell changed status")
        return 0

    for kind, heading in _HEADINGS:
        rows = [t for t in changed if t.kind == kind]
        if rows:
            print(f"matrix gate: {len(rows)} {heading}")
            print("\n".join(t.line for t in rows))

    blocking = [t for t in changed if t.kind == BLOCKING]
    if blocking:
        print(
            f"\nmatrix gate: REFUSING to auto-commit {len(blocking)} cell(s). This is either a "
            f"regression the release must not ship, or a gap worth recording on purpose. "
            f"{_remedy(args.candidate, args.changes, args.against)}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
