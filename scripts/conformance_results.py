r"""Judge the measured conformance results: what a bed run left, held to what the tree expects.

Run as a module from the root of the checkout (``make conformance-bed`` and
``make conformance-results`` do)::

    uv run python -m scripts.conformance_results judge --whole DIR --status N ...
    uv run python -m scripts.conformance_results halves --records DIR --copy N
    uv run python -m scripts.conformance_results judge --records DIR --copy N ...
    uv run python -m scripts.conformance_results release --tag TAG --out FILE  # release.yml

Every item leaves one record (``tests/conformance/_observation.py``), and this is their only
reader. What is owed is known without a run: each item the bed is asked, as its contract and as
its control, and each netcat check (``tests/conformance/_promise.py``). So a run that lost an item
is told from one that passed, and a green pytest is not enough: the records must be exactly those
owed, and each must say what ``tests/conformance/expected.toml``, or for netcat the table of
``tests/conformance/_nc_rungs.py``, says of its route.

A run writes its records into one directory, named by what it ran and its run id (``whole-<run>``,
``unix-<run>``): a record of another run is refused. ``--records`` holds what the jobs of both
halves kept: for each attempt a directory, whose name says the half, the copy, the attempt and how
the job ended, and in it the run's.

Exits 1 on a difference or a half with no green attempt, and 2 where one left nothing to judge;
``halves`` asks only the last, so that a half which never ran is told from one that failed.
"""

import argparse
import io
import json
import os
import re
import sys
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts import release_record
from scripts.gate_stamp_common import GateError, _git, bumpversion_at, remote_slug
from scripts.local_gate_status import GhRunner, gh_api, gh_bytes, run_gh
from scripts.release_bed import MATRIX_FILES, RESULTS_FILE
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance._expected import CONTRACT, CONTROL, Entry
from tests.conformance._nc_rungs import NETCAT
from tests.conformance._observation import (
    CLEAN,
    EXPECTED,
    FAILED,
    KNOWN,
    LEAKED,
    MISSING,
    NOT_RUN,
    PASSED,
    SKIPPED,
    XPASSED,
    Record,
    read_records,
    today,
)
from tests.conformance._parts import part_named
from tests.conformance._promise import PromisedItem, promised_items
from tests.conformance._venue import BED, PARTS, part_of_cell

WHOLE = "whole"

_EXPECTED_FILE = "tests/conformance/expected.toml"
_NETCAT_TABLE = "tests/conformance/_nc_rungs.py"

SUMMARY_LINES = 300
"""How many lines the job's summary shows: GitHub drops one of more than 1 MiB. The log has all."""
LINE_LIMIT = 300
"""The most characters of one line of what is wrong."""

WORKED, REFUSED, NOT_ASKED, NOT_COVERED = "worked", "refused", "not asked", "not covered"
"""What was measured of a part, beside :data:`FAILED`."""

Key = tuple[str, str, str]
"""Behaviour, route as the promise spells it, and contract or control."""


def owed(venue: str, half: str = WHOLE) -> "dict[Key, PromisedItem]":
    """Every item a run of *half* must leave a record of: each drawn one, and its control."""
    return {
        (one.promise.behaviour, one.promise.route, item): one
        for one in promised_items(venue)
        if one.promise.drawn and (half == WHOLE or part_of_cell(one.resolved) == half)
        for item in one.items
    }


def _key(record: Record) -> Key:
    return record.behaviour, record.route, record.item


def _named(one: PromisedItem, item: str) -> str:
    """Name an item of *one* as its test id does."""
    return f"{one.promise.behaviour} ({item}) on {one.label}"


def not_the_owed_items(
    owes: "Mapping[Key, PromisedItem]", records: "list[Record]", run: str
) -> "list[str]":
    """List each record missing, doubled or owed by nobody here, and those of no run but *run*."""
    due, found = Counter(owes.keys()), Counter(map(_key, records))
    problems = [f"no record: {_named(owes[key], key[2])}" for key in due - found]
    for key, count in (found - due).items():
        if key in owes:
            problems.append(f"{due[key] + count} records: {_named(owes[key], key[2])}")
        else:
            problems.append(f"not owed: {key[0]} ({key[2]}) on {key[1]}")
    others = Counter(one.run for one in records if one.run != run)
    problems += [
        f"{count} records are of run {other!r}, not {run!r}" for other, count in others.items()
    ]
    if not run:
        problems.append("the directory names no run")
    return problems


@dataclass
class Differences:
    """Where the records say something else than the expected results."""

    wrong: "dict[str, list[str]]" = field(default_factory=lambda: defaultdict(list))
    """Each of them, by what to do about it (:func:`_what_to_do`)."""
    passes: "list[tuple[Entry, str]]" = field(default_factory=list)
    """Each entry of a known failure beside a route, with the part, where it did not happen."""


def compare(one: PromisedItem, record: Record, into: Differences) -> None:
    """Hold *record* to what *one* promises: the body, the frame and the rest, as one line."""
    parts = one.promise.parts if record.item == CONTRACT else {}
    fails = {name for name, says in parts.items() if "fails" in says}
    hidden = {name for name, says in parts.items() if "hidden" in says}
    failed, left = set(record.failed), set(record.left)
    about = {part_named(name) for name in failed}
    wrong: "list[str]" = []

    def passes(entry: Entry, what: str) -> None:
        into.passes.append((entry, f"{one.label}: {what}"))

    if record.body == NOT_RUN:
        wrong.append("the body did not run")
    elif record.body == SKIPPED:
        wrong.append("was skipped")
    elif record.body == FAILED and not failed:
        wrong.append("failed, and no part says where")
    else:
        if failed - fails:
            wrong.append(f"{', '.join(sorted(failed - fails))} failed")
        if left - hidden:
            wrong.append(f"not asked: {', '.join(sorted(left - hidden))}")
        wrong += [
            f"{part} was not asked, after {record.left[part]}, which did not fail"
            for part in sorted(left & hidden)
            if about.isdisjoint(record.left[part])
        ]
        for part in sorted(fails - about - left):
            passes(one.owners["fails"][part], part)
        for part in sorted(hidden - left - about):
            passes(one.owners["hidden"][part], part)
        agrees = failed == fails and left == hidden
        if agrees and record.body != (KNOWN if fails else PASSED):
            wrong.append(f"the body is {record.body!r}")
    if record.frame == MISSING and record.item in one.promise.leaks:
        for entry in one.entries:
            if entry.leaks is not None and entry.item == record.item:
                passes(entry, f"the frame text of the {record.item}")
    elif record.frame != (EXPECTED if record.item in one.promise.leaks else CLEAN):
        wrong.append(f"the frame check says {record.frame!r}")
    if record.trouble:
        wrong.append(f"{record.trouble} raised")
    if wrong:
        said = [_named(one, record.item), "; ".join(wrong), *record.why.splitlines()[:1]]
        into.wrong[_what_to_do(one)].append(": ".join(said))


def _what_to_do(one: PromisedItem) -> str:
    """Say what to do where *one* is not as expected, by the file that says what is."""
    if one.promise.behaviour == NETCAT:
        return f"fix it, or correct the host's row in {_NETCAT_TABLE} if the host has changed"
    return f"fix it, or file it and add an entry to {_EXPECTED_FILE}"


def _beside(one: PromisedItem, record: Record) -> "list[str]":
    """Say what failed in *record* that is none of its named parts, as expected or not."""
    what, said = f"the {record.item}", []
    if record.body not in (PASSED, XPASSED) and not record.failed:
        said.append(what)
    if record.frame in (LEAKED, EXPECTED):
        said.append(f"the frame text of {what}")
    elif record.frame == MISSING and record.item not in one.promise.leaks:
        said.append(f"the frame check of {what}")
    return [*said, *([f"the {record.trouble} of {what}"] if record.trouble else [])]


def measured(
    one: PromisedItem, record: "Record | None", control: "Record | None"
) -> "dict[str, Any]":
    """Say what was measured on *one*'s route: by part, and what failed beside the parts.

    No parts where the body never said, or where no record of a control it owes backs it.
    """
    made = {"behaviour": one.promise.behaviour, "route": one.promise.route}
    parts: "dict[str, str]" = {}
    failed = {part_named(name) for name in record.failed} if record else set()
    left = [found for found in (record, control) if found is not None]
    backed = control is not None or CONTROL not in one.items
    if record is not None and backed and (record.failed or record.body == PASSED):
        for name, says in one.promise.parts.items():
            if "not_covered" in says:
                parts[name] = NOT_COVERED
            elif name in record.left:
                parts[name] = NOT_ASKED
            elif name in failed:
                parts[name] = FAILED
            else:
                parts[name] = REFUSED if "refuses" in says else WORKED
    beside = [said for found in left for said in _beside(one, found)]
    return made | {"parts": parts, "beside": beside}


@dataclass(frozen=True)
class Block:
    """One kind of difference: what it is, each case of it, and what to do about it."""

    title: str
    cases: "list[str]"
    to_do: str

    def lines(self) -> "list[str]":
        """Return the block to print, each line cut at :data:`LINE_LIMIT`."""
        head = f"{self.title}: {len(self.cases)}" if self.cases else self.title
        said = [head, *(f"  {case}" for case in self.cases), f"  -> {self.to_do}"]
        return [line[:LINE_LIMIT] for line in said]


def _rerun(half: str) -> str:
    if half == WHOLE:
        return "the item did not run: read pytest's own output above, then run the lane again"
    return f"the item did not run: read the job of the {half} half, then rerun that job"


def judge(
    halves: "Mapping[str, list[Record]]", runs: "Mapping[str, str]", *, venue: str = BED
) -> "tuple[list[Block], list[dict[str, Any]]]":
    """Say what is wrong with the records of *halves*, and what was measured by route.

    *runs* is the id of the run each half's records have to be of.
    """
    blocks: "list[Block]" = []
    routes: "list[dict[str, Any]]" = []
    found = Differences()
    for half, records in halves.items():
        owes = owed(venue, half)
        if problems := not_the_owed_items(owes, records, runs[half]):
            blocks.append(Block(f"{half}: not the records owed", problems, _rerun(half)))
        by_key = {_key(one): one for one in records}
        for key, one in owes.items():
            record = by_key.get(key)
            if record is not None:
                compare(one, record, found)
            if key[2] == CONTRACT:
                routes.append(measured(one, record, by_key.get((*key[:2], CONTROL))))
    blocks += [Block("not as expected", cases, to_do) for to_do, cases in found.wrong.items()]
    for entry in {id(entry): entry for entry, _ in found.passes}.values():
        title = f"a known failure did not happen: {entry.behaviour}: {entry.sentence}"
        cases = [line for about, line in found.passes if about is entry]
        to_do = (
            f"if it is fixed, change or delete its entry in {_EXPECTED_FILE}, or narrow it to the "
            "routes where it still fails"
        )
        blocks.append(Block(title, cases, to_do))
    return blocks, routes


def records_artifact(lane: str, copy: str, attempt: str, status: str) -> str:
    """Name what ``bed.yml`` keeps one half's records under: THE ONE SPELLING."""
    return f"conformance-records-{lane}-copy{copy}-attempt{attempt}-{status}"


_KEPT = re.compile(records_artifact(rf".+-({'|'.join(PARTS)})", r"(\d+)", r"(\d+)", r"(\w+)"))
"""Reads the half, the copy, the attempt and the job's status of such a name."""


def attempts_to_judge(kept: Path, copy: int) -> "tuple[dict[str, Path], list[Block]]":
    """Return each half's directory under *kept*, and a block for each half with no green attempt.

    That is the last green attempt, or the last one where none was green. A half that was not
    run again keeps its earlier attempt.
    """
    found: "dict[str, list[tuple[bool, int, Path]]]" = {}
    for where in kept.iterdir() if kept.is_dir() else ():
        name = _KEPT.fullmatch(where.name)
        if name and int(name[2]) == copy:
            found.setdefault(name[1], []).append((name[4] == "success", int(name[3]), where))
    last = {half: max(found[half]) for half in PARTS if half in found}
    red = [
        Block(
            f"{half}: no attempt of its job was green; these are the records of attempt {attempt}",
            [],
            f"read the job conformance-bed-{half}",
        )
        for half, (green, attempt, _) in last.items()
        if not green
    ]
    return {half: where for half, (_, _, where) in last.items()}, red


def _halves(records: Path, copy: int) -> "tuple[dict[str, Path], list[Block]]":
    """Return the directory of the one run of each half to judge, and the blocks of the red ones."""
    named, red = attempts_to_judge(records, copy)
    runs = {half: list(where.iterdir()) for half, where in named.items()}
    return {half: found[0] for half, found in runs.items() if len(found) == 1}, red


def _nothing_to_judge(named: "Mapping[str, Path]", due: "Iterable[str]") -> bool:
    """Whether a half of *due* left no one run's records, with what to do about it."""
    missing = [half for half in due if half not in named or not any(named[half].iterdir())]
    for half in missing:
        what, again = (
            ("the run", "run the lane again")
            if half == WHOLE
            else (f"the {half} half", "rerun it, then this job")
        )
        print(f"{what} left no records (it died before a test ran): {again}", file=sys.stderr)
    return bool(missing)


def _halves_are_there(args: argparse.Namespace) -> int:
    named, _ = _halves(args.records, args.copy)
    return 2 if _nothing_to_judge(named, PARTS) else 0


def _judge(args: argparse.Namespace) -> int:
    if args.whole is None:
        (named, red), due = _halves(args.records, args.copy), PARTS
    else:
        named, due = {WHOLE: args.whole}, (WHOLE,)
        ended = Block(f"pytest ended with exit status {args.status}", [], "read its output above")
        red = [ended] if args.status else []
    if _nothing_to_judge(named, due):
        return 2
    halves = {half: read_records(where) for half, where in named.items()}
    runs = {half: where.name.partition("-")[2] for half, where in named.items()}
    wrong, routes = judge(halves, runs)
    blocks = red + wrong
    made = {
        "date": today(),
        "commit": args.commit,
        "copy": args.copy,
        "green": not blocks,
        "runs": runs,
        "routes": routes,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(made, indent=1) + "\n")
    said = [line for block in blocks for line in block.lines()]
    print("\n".join(said) or f"{len(routes)} routes, each as expected")
    print(f"the results are in {args.out}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        from scripts.render_support_matrix import measured_table  # it imports this module

        more = len(said) - SUMMARY_LINES
        rest = [f"and {more} more: in this job's log"] if more > 0 else []
        above = ["```text", *said[:SUMMARY_LINES], *rest, "```", ""] if said else []
        with Path(summary).open("a", encoding="utf-8") as page:
            page.write("\n".join([*above, *measured_table(made, in_docs=False)]))
    return 1 if blocks else 0


BED_WORKFLOW = ".github/workflows/bed.yml"


class ReleaseResultsError(Exception):
    """A tag's measured results are not the ones the release was certified with."""


def release_results(
    repo: Path,
    tag: str,
    *,
    gh: GhRunner = run_gh,
    download: "Callable[[str], bytes]" = gh_bytes,
) -> str:
    """Return the results file *tag* names, once it is shown to be this release's own.

    The tag names one artifact of one run, so a later rerun, which keeps another, changes
    nothing. That run is one of ``bed.yml`` on the commit the tag names; the file is green, whole,
    copy 1's and of that commit; and from there to the tag only what a release writes changed.

    Raises:
        ReleaseResultsError: something of that is not so, with what it is.
        OSError: GitHub does not answer, or no longer has the artifact.
    """
    message = _git(repo, "for-each-ref", "--format=%(contents)", f"refs/tags/{tag}")
    named = release_record.results_named(message)
    if named is None:
        raise ReleaseResultsError(f"the message of {tag} does not name one set of measured results")
    run, artifact, commit = named
    slug = remote_slug(repo, "origin")
    kept = json.loads(gh_api(f"repos/{slug}/actions/artifacts/{artifact}", gh=gh))
    if kept["expired"]:
        raise ReleaseResultsError(f"artifact {artifact} is expired")
    if str(kept["workflow_run"]["id"]) != run:
        raise ReleaseResultsError(f"artifact {artifact} is not of run {run}")
    ran = json.loads(gh_api(f"repos/{slug}/actions/runs/{run}", gh=gh))
    if ran["path"].partition("@")[0] != BED_WORKFLOW:
        raise ReleaseResultsError(f"run {run} is one of {ran['path']}")
    if ran["head_sha"] != commit:
        raise ReleaseResultsError(f"run {run} tested {ran['head_sha']}, not {commit}")
    packed = io.BytesIO(download(f"repos/{slug}/actions/artifacts/{artifact}/zip"))
    with zipfile.ZipFile(packed) as archive:
        text = archive.read(RESULTS_FILE).decode()
    made = json.loads(text)
    found = {(one["behaviour"], one["route"]) for one in made["routes"]}
    wrong = [
        why
        for why, so in (
            ("it is not green", not made["green"]),
            ("it is not copy 1's", made["copy"] != 1),
            (f"it is of commit {made['commit']}, not {commit}", made["commit"] != commit),
            ("it is not of every route", found != {key[:2] for key in owed(BED)}),
        )
        if so
    ] + release_record.release_refusals(
        repo,
        commit,
        tag,
        str(bumpversion_at(repo, tag).get("current_version")),
        base_is="the commit GitHub measured",
        also=MATRIX_FILES,
    )
    if wrong:
        raise ReleaseResultsError(f"the results of artifact {artifact}: " + "; ".join(wrong))
    return text


def _release(args: argparse.Namespace) -> int:
    try:
        text = release_results(CHECKOUT_ROOT, args.tag)
    except (ReleaseResultsError, GateError, OSError) as exc:
        print(f"{exc}\nnothing is published: see docs/release_process.md", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text)
    print(f"the measured results of {args.tag} are in {args.out}")
    return 0


def main(argv: "list[str]") -> int:
    """Judge the records of a run, or fetch the results a release was certified with."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    commands = parser.add_subparsers(required=True)
    one = commands.add_parser("judge", help="hold a run's records to the expected results")
    source = one.add_mutually_exclusive_group(required=True)
    source.add_argument("--whole", type=Path, help="the records of one run of the whole selection")
    source.add_argument("--records", type=Path, help="what the jobs of both halves kept")
    one.add_argument("--status", type=int, default=0, help="how the whole run's pytest ended")
    one.add_argument("--commit", required=True, help="the commit that was measured")
    one.add_argument("--copy", type=int, default=1, help="which of the run's copies it was")
    one.add_argument("--out", type=Path, required=True, help="where the results are written")
    one.set_defaults(run=_judge)
    one = commands.add_parser("halves", help="say whether both halves left records to judge")
    one.add_argument("--records", type=Path, required=True, help="what the jobs of both kept")
    one.add_argument("--copy", type=int, default=1, help="which of the run's copies it was")
    one.set_defaults(run=_halves_are_there)
    one = commands.add_parser("release", help="fetch and check the results a tag names")
    one.add_argument("--tag", required=True, help="the release's tag")
    one.add_argument("--out", type=Path, required=True, help="where the results are written")
    one.set_defaults(run=_release)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
