"""No conformance promise gets weaker without a line in a commit message that says why.

Run from the root of the checkout (``make check-breaking`` and CI's ``lint-python`` do)::

    uv run python scripts/check_conformance_losses.py --against origin/main
    uv run python scripts/check_conformance_losses.py --dump   # every promise, as JSON

``tests/conformance/_promise.py`` lists what every asked route promises: that each part
works, or what ``tests/conformance/expected.toml`` says instead. ``--against REF`` lists it
for the merge base of REF and HEAD and for the working tree, each from its own code. Every
loss is printed, with the line that acknowledges those of one behaviour::

    Conformance-loss: <behaviour> <number of losses> <digest>: <reason>

A host that has no route left is one decision, so it has one line, for every behaviour it
promised and for nothing of another host::

    Conformance-loss: host <host> <number of losses> <digest>: <reason>

The digest is over the losses themselves, so a line never covers others than its author saw.
The rule for authors: docs/contributing.md, "When a promise gets weaker".
"""

import argparse
import dataclasses
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts import api_regen, release_events  # noqa: E402 -- path set up above
from scripts.gate_stamp_common import GateError, _git, committed_text  # noqa: E402

COMPARED = ("drawn", "parts", "leaks", "answer")
"""What a route promises, of all that a dump says of it."""

NO_ROUTE, NOT_ASKED, WORKS = "no such route", "not asked", "works"
"""What a promise was or is where there is none, and where there is nothing to except. Each is a
state of its own in a loss: a line written for a route that the base lacked must not cover the
same route once the base has it working."""

NOT_COVERED = {"not_covered": True}
"""The one state of a part that promises nothing; a part that works has ``{}``."""

EXPECTED = "tests/conformance/expected.toml"
COPIED = ("src", "tests", "scripts", "pyproject.toml", "uv.lock")
"""What the base's own list is made from."""

TOKEN = "Conformance-loss"  # noqa: S105 -- a footer's name
REASON = "<why this is right>"
_LINE = re.compile(r"(?P<losses>(?:host )?\S+ \d+ [0-9a-f]{12}): (?P<reason>.+)")

Promise = Mapping[str, Any]
"""One route of a dump (``tests/conformance/_promise.py``, ``RoutePromise``)."""

Listing = Mapping["tuple[str, str, str]", Promise]
"""A dump by venue, behaviour and route."""


class LossError(Exception):
    """A list of promises cannot be made or read."""


class Loss(NamedTuple):
    """One promise that is gone or weaker; the fields are what the digest is over."""

    venue: str
    behaviour: str
    route: str
    channel: str
    part: str
    was: Any
    now: Any


def listing(dump: Any, tree: Path) -> Listing:
    """Return *tree*'s dump by route.

    Raises:
        LossError: it is no list, or has one route twice.
    """
    if not isinstance(dump, list):
        raise LossError(f"{tree} prints no list of promises")
    found: "dict[tuple[str, str, str], Promise]" = {}
    for one in dump:
        key = (one["venue"], one["behaviour"], one["route"])
        if key in found:
            raise LossError(f"{tree} lists {key} twice")
        found[key] = one
    return found


def compare(base: Listing, head: Listing) -> "tuple[dict[str, list[Loss]], list[Promise]]":
    """Return what *head* lost against *base*, by the line it needs, and what it has that is new.

    That is a line for each behaviour, or for each host that *head* has no route of.

    A new route is an addition where its behaviour, machine or profile is new as well; any
    other has to be drawn and to work. Only :data:`COMPARED` is read of a route, so a landing
    may add to a dump what its base does not print.

    Raises:
        LossError: a side is empty, or the two are not of the same venues.
    """
    venues = [sorted({venue for venue, _, _ in side}) for side in (base, head)]
    if not venues[0] or venues[0] != venues[1]:
        raise LossError(f"the two lists are not of the same venues: {venues[0]} and {venues[1]}")
    known = {
        field: {_about(one)[field] for one in base.values()}
        for field in ("behaviour", "specimen", "profile")
    }
    left = {_about(one)["specimen"] for one in head.values()}
    found: "dict[str, list[Loss]]" = {}
    added = []
    for key in base.keys() | head.keys():
        old, new = base.get(key), head.get(key)
        if old is None and new is not None:
            if any(_about(new)[field] not in values for field, values in known.items()):
                added.append(new)
                continue
            old = {**new, "drawn": True, "parts": {}, "leaks": {}}
        host = _about(old)["specimen"] if old and new is None else None
        about = key[1] if host is None or host in left else f"host {host}"
        for channel, part, was, now in _weaker(old or {}, new):
            before = was if key in base else NO_ROUTE
            found.setdefault(about, []).append(Loss(*key, channel, part, before, now))
    return {one: sorted(found[one], key=_json) for one in sorted(found)}, added


def _json(value: object) -> str:
    """Return *value* in the one spelling that is sorted, digested and printed."""
    return json.dumps(value, sort_keys=True)


def _about(promise: Promise) -> "dict[str, str]":
    return {**promise["axes"], "behaviour": promise["behaviour"]}


def _weaker(old: Promise, new: "Promise | None") -> "Iterable[tuple[str, str, Any, Any]]":
    """Yield the channel, the part, and what was and is, of each loss of one route.

    Anything new that is said of a part is a loss, and so is a refusal that is gone. A part that
    a known failure hides is owed as soon as that is fixed, so it can be lost; one that is not
    covered cannot. A route without parts is a broken list, so it is owed.
    """
    if new is None:
        states = old["parts"].values()
        if not states or any(state != NOT_COVERED for state in states):
            yield "route", "", {field: old[field] for field in COMPARED}, NO_ROUTE
        return
    if old["drawn"] and not new["drawn"]:
        yield "drawn", "", True, False
    for part in old["parts"].keys() | new["parts"].keys():
        was, now = old["parts"].get(part, {}), new["parts"].get(part)
        before = was or WORKS if part in old["parts"] else NOT_ASKED
        if was != NOT_COVERED and (
            now is None
            or not now.items() <= was.items()
            or now.get("refuses") != was.get("refuses")
        ):
            yield "part", part, before, NOT_ASKED if now is None else now or WORKS
    for item, now in new["leaks"].items():
        was = old["leaks"].get(item)
        if (
            was is None
            or {**now, "places": []} != {**was, "places": []}
            or not ({*now["places"]} <= {*was["places"]})
        ):
            yield "leak", item, was, now
    if old["answer"] != new["answer"]:
        yield "answer", "", old["answer"], new["answer"]


def owed(losses: "Mapping[str, Sequence[Loss]]") -> "list[str]":
    """Return the start of each line owed: what it is about, the count, the digest."""
    return [
        f"{about} {len(rows)} {hashlib.sha256(_json(rows).encode()).hexdigest()[:12]}"
        for about, rows in losses.items()
    ]


def refusals(owed: "Sequence[str]", lines: "Iterable[str]") -> "list[str]":
    """Return what is wrong with *lines*, the footers' values.

    Each of *owed* has one line, with a reason, and no line is about anything else.
    """
    wrong, given = [], []
    for line in (" ".join(text.split()) for text in lines):
        read = _LINE.fullmatch(line)
        if read is None or read["reason"].startswith("<"):
            wrong.append(f"no reason, or not as printed above: {line}")
        elif read["losses"] not in owed:
            wrong.append(f"stale, no such losses in this change: {line}")
        elif read["losses"] in given:
            wrong.append(f"given twice: {line}")
        else:
            given.append(read["losses"])
    return wrong + [f"no line for: {one}" for one in owed if one not in given]


def report(losses: "Mapping[str, Sequence[Loss]]", added: "Sequence[Promise]") -> "list[str]":
    """Return every loss under its line to write, then what is new, first what does not work."""
    said = []
    for line, rows in zip(owed(losses), losses.values(), strict=True):
        said.append(f"{TOKEN}: {line}: {REASON}")
        changes: "dict[str, list[str]]" = {}
        for one in rows:
            what = " ".join(filter(None, (one.channel, one.part)))
            change = f"  {what}: {_say(one.was)} -> {_say(one.now)}"
            changes.setdefault(change, []).append(f"    {one.venue} {one.behaviour} {one.route}")
        said += [text for change, routes in changes.items() for text in (change, *routes)]
    for one in sorted(added, key=lambda one: (not _exceptions(one), _json(one))):
        about = f"new: {one['venue']} {one['behaviour']} {one['route']}"
        said.append(f"{about}: {_say(_exceptions(one) or WORKS)}, answers {_say(one['answer'])}")
    return said


def _exceptions(promise: Promise) -> "dict[str, Any]":
    """Return what is so of *promise* beside that it works."""
    found = {part: state for part, state in promise["parts"].items() if state}
    found |= {"leaks": promise["leaks"]} if promise["leaks"] else {}
    return found if promise["drawn"] else {**found, "drawn": False}


def _say(state: object) -> str:
    return "nothing" if state is None else state if isinstance(state, str) else _json(state)


def dump() -> "list[dict[str, Any]]":
    """Return every promise of this tree, in both venues."""
    from tests.conformance._promise import promises
    from tests.conformance._venue import VENUES

    return json.loads(
        json.dumps([dataclasses.asdict(one) for venue in VENUES for one in promises(venue)])
    )


def dump_of(tree: Path, python: Path) -> Listing:
    """Return the promises of *tree*, listed by its own code under *python*."""
    with tempfile.TemporaryDirectory(prefix="otto-losses-") as home:
        env = api_regen.child_env(Path(home), api_regen.GATE_HASH_SEED)
        env["PYTHONPATH"] = f"{tree / 'src'}{os.pathsep}{tree}"
        script = tree / "scripts" / Path(__file__).name
        made = api_regen.json_child([str(python), str(script), "--dump"], cwd=tree, env=env)
    return listing(made, tree)


def dump_at(sha: str) -> Listing:
    """Return the promises of commit *sha*, listed by its own copy.

    It runs in its own environment where its lock differs from the working tree's.
    """
    with tempfile.TemporaryDirectory(prefix="otto-losses-") as tmp:
        tree = Path(tmp)
        api_regen.archive_commit(REPO_ROOT, sha, tree, paths=COPIED)
        return dump_of(tree, api_regen.env_for(tree, REPO_ROOT).python(tree))


def compare_with_base(ref: str) -> int:
    """Compare the working tree with the merge base of *ref* and HEAD: ``--against``."""
    if _git(REPO_ROOT, "rev-parse", "--is-shallow-repository").strip() != "false":
        raise LossError("the history is shallow, so the merge base is not known: fetch all of it")
    base = _git(REPO_ROOT, "merge-base", ref, "HEAD").strip()
    about = f"conformance losses against {ref}'s merge base {base[:12]}"
    if committed_text(REPO_ROOT, base, EXPECTED) is None:
        print(f"{about}: it has no {EXPECTED}, nothing to compare")
        return 0
    losses, added = compare(
        dump_at(base), dump_of(REPO_ROOT, api_regen.CurrentEnv().python(REPO_ROOT))
    )
    lines = [
        footer.text
        for commit in release_events.read_commits(REPO_ROOT, f"{base}..HEAD")
        for footer in release_events.commit_footers(commit)
        if footer.token == TOKEN
    ]
    wrong = refusals(owed(losses), lines)
    said = [f"{about}: {sum(map(len, losses.values()))}", *report(losses, added)]
    said += [f"{TOKEN}: {line}" for line in lines]
    said += [f"ERROR: {one}" for one in wrong]
    if wrong:
        said.append('See docs/contributing.md, "When a promise gets weaker".')
    print("\n".join(said))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as out:
            out.write("\n".join(["```text", *said, "```", ""]))
    return 1 if wrong else 0


def main(argv: "list[str] | None" = None) -> int:
    """Print the promises of this tree, or compare them with those at the merge base of a ref."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dump", action="store_true", help="print every promise of this tree")
    mode.add_argument(
        "--against", metavar="REF", help="compare with the merge base of REF and HEAD"
    )
    args = parser.parse_args(argv)
    try:
        if args.dump:
            made = json.dumps(dump())
            if "tests.conftest" in sys.modules:
                sys.exit("a contract imports the root conftest, which needs more packages")
            print(made)
            return 0
        return compare_with_base(args.against)
    except (GateError, LossError, api_regen.EnvError) as exc:
        print(f"conformance losses: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
