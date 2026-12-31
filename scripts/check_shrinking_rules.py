"""The shrinking-rules list: checks of a kind, counted per rule, kind and file, against a list.

Run from the root of the checkout (``make lint-arch`` and nox's ``lint`` session do)::

    uv run python scripts/check_shrinking_rules.py                       # check
    uv run python scripts/check_shrinking_rules.py --write               # rewrite the list
    uv run python scripts/check_shrinking_rules.py --against origin/main # nothing grew

``scripts/kind_checks.py`` (its docstring is the contract) finds code that asks a
host, a command frame or a connection which kind it is. Today's places are listed
in ``scripts/shrinking_rules_baseline.txt``: the finder's version, then one
``rule-id kind path count`` line each. Two checks hold the list:

- The tree against the list, both directions. A new place fails and is printed
  with its rule's message; a place that went prints the line to write, so the list
  comes down in the same change.
- The list against the list at the landing's base (``--against REF``: the merge
  base of REF and HEAD). No rule and kind may count more places than there, or
  appear where the list there lacks it; a place may move between files. When the
  two lists were written by different finder versions they are not compared.
"""

import argparse
import os
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts import committed_list, kind_checks  # noqa: E402 -- path set up above
from scripts.gate_stamp_common import GateError, _git, committed_text  # noqa: E402

BASELINE = REPO_ROOT / "scripts" / "shrinking_rules_baseline.txt"
DOCS = 'docs/contributing.md, "Checks of a kind"'

_VERSION = "finder-version"
_BASELINE_HEADER = """\
# The shrinking-rules list (scripts/check_shrinking_rules.py; Makefile: lint-arch).
# The finder's version (scripts/kind_checks.py FINDER_VERSION), then one line per
# rule, kind and file, `rule-id kind path count`, sorted: how many places in that
# file ask a host, a command frame or a connection for that kind. The check fails
# when the tree and this file differ in either direction, and against the
# landing's base no rule may count more places of a kind than there. `--write`
# rewrites this file from the tree; review the diff, since a higher count is a
# new place, not a list update.
"""


def _places(n: int) -> str:
    return f"{n} place" if n == 1 else f"{n} places"


def parse_baseline(text: str) -> "tuple[int, Counter[str]]":
    """Read the list's finder version and its counts per ``rule kind path``.

    The list is canonical or refused: a ``finder-version N`` line first, then four
    fields a line, a positive count, a relative POSIX path, every key once, sorted.

    Raises:
        SystemExit: the list is not canonical.
    """
    lines = committed_list.list_lines(text)
    first = lines[0].split() if lines else []
    if len(first) != len((_VERSION, "N")) or first[0] != _VERSION or not first[1].isdigit():
        msg = f"the list does not start with `{_VERSION} N`: rewrite it with --write"
        raise SystemExit(msg)
    counts: Counter[str] = Counter()
    for line in lines[1:]:
        parts = line.split()
        if len(parts) != len(("rule", "kind", "path", "count")) or not parts[3].isdigit():
            msg = f"the list's line is not `rule-id kind path count`: {line!r}"
            raise SystemExit(msg)
        path = PurePosixPath(parts[2])
        if path.is_absolute() or ".." in path.parts or "\\" in parts[2] or str(path) != parts[2]:
            msg = f"the list's path is not relative POSIX from the checkout's root: {line!r}"
            raise SystemExit(msg)
        key = " ".join(parts[:3])
        if key in counts or int(parts[3]) < 1:
            msg = f"the list names {key!r} twice or with no place"
            raise SystemExit(msg)
        counts[key] = int(parts[3])
    if lines[1:] != sorted(lines[1:]):
        msg = "the list's lines are not sorted: rewrite it with --write"
        raise SystemExit(msg)
    return int(first[1]), counts


def render(counts: "Mapping[str, int]") -> str:
    """Return the list's text for *counts*, written by this finder."""
    header = f"{_VERSION} {kind_checks.FINDER_VERSION}\n" + _BASELINE_HEADER
    return committed_list.render(header, (f"{key} {n}" for key, n in counts.items() if n > 0))


def per_kind(counts: "Mapping[str, int]") -> "Counter[str]":
    """Sum *counts* over the files: one count per ``rule kind``."""
    out: Counter[str] = Counter()
    for key, n in counts.items():
        rule, kind, _path = key.split(" ")
        out[f"{rule} {kind}"] += n
    return out


def against(now: "Mapping[str, int]", then: "Mapping[str, int]") -> "list[str]":
    """Return why the list *now* grew from the list *then*; empty when it did not."""
    before = per_kind(then)
    problems: list[str] = []
    for key, n in sorted(per_kind(now).items()):
        rule, kind = key.split(" ")
        if key not in before:
            problems.append(
                f"{rule}: {_places(n)} of kind {kind}, which the list at the base lacks"
            )
        elif n > before[key]:
            problems.append(
                f"{rule}: {_places(n)} of kind {kind}, the list at the base allows {before[key]}"
            )
    return problems


def compare_with_base(ref: str, *, env: "Mapping[str, str] | None" = None) -> int:
    """Compare the list with the list at the merge base of *ref* and HEAD: ``--against``.

    *env* (``os.environ`` when ``None``) says whether GitHub Actions runs it: there a
    comparison skipped for a new finder is also a warning annotation.
    """
    rel = BASELINE.relative_to(REPO_ROOT).as_posix()
    try:
        base = _git(REPO_ROOT, "merge-base", ref, "HEAD").strip()
        text = committed_text(REPO_ROOT, base, rel)
    except GateError as exc:
        msg = f"--against {ref}: {exc}"
        raise SystemExit(msg) from exc
    if text is None:
        print(f"shrinking rules: {ref}'s merge base {base[:12]} has no {rel}, nothing to compare")
        return 0
    version, now = parse_baseline(BASELINE.read_text())
    old, then = parse_baseline(text)
    if old != version:
        skipped = (
            f"shrinking rules: the finder changed since {ref}'s merge base {base[:12]} "
            f"(version {old}, now {version}); the list is not compared with the base, "
            "because a new FINDER_VERSION is a change of policy the pull request names "
            f"({DOCS})"
        )
        print(skipped)
        if (os.environ if env is None else env).get("GITHUB_ACTIONS"):
            print(f"::warning file=scripts/kind_checks.py::{skipped}")
        return 0
    problems = against(now, then)
    for problem in problems:
        print(f"{rel} grew against {ref}'s merge base {base[:12]}: {problem}")
    if problems:
        print(
            "The count per rule and kind does not grow: scripts/check_shrinking_rules.py\n"
            "(make lint-arch) prints each new place with its rule's message, which says\n"
            "what to do instead. Never raise a count."
        )
        return 1
    print(f"shrinking rules: no rule counts more places of a kind than at {ref}'s merge base")
    return 0


def _report(
    judged: committed_list.Split,
    places: "Iterable[kind_checks.Found]",
    found: "Mapping[str, int]",
    listed: "Mapping[str, int]",
) -> None:
    rel = BASELINE.relative_to(REPO_ROOT).as_posix()
    for key in judged.above:
        rule, kind, path = key.split(" ")
        allowed = listed.get(key, 0)
        print(f"{rule}: {path} has {_places(found[key])} of kind {kind}, {rel} allows {allowed}:")
        for place in (p for p in places if p.key == key):
            print(f"  {place.path}:{place.line}: {place.source}")
        print(f"  {kind_checks.MESSAGES[rule]}")
    for key in judged.below:
        rule, kind, path = key.split(" ")
        n = found[key]
        if n:
            line = f"{key} {n}"
            print(f"{rule}: {path} has {_places(n)} of kind {kind} now; write in {rel}: {line}")
        else:
            print(f"{rule}: {path} has no place of kind {kind} left; remove its line from {rel}")
    if judged.below:
        print("A place that went is a step down: lower the list in the same change.")
    rules = {key.split(" ")[0] for key in judged.above}
    if rules:
        print(
            "Each new place above is followed by its rule's message, which says what to do\n"
            "instead. Never raise a count to let it in."
        )
    if rules & set(kind_checks.STRING_RULES):
        print(
            "A string that only shares a stock spelling is no check of a kind: add a row\n"
            "with its reason to NOT_A_KIND or NOT_A_KIND_BINDINGS in scripts/kind_checks.py\n"
            f"({DOCS})."
        )
    if kind_checks.FACT_RULE in rules:
        print(f"A fact named after a kind is renamed after what the code needs to know ({DOCS}).")


def main(argv: "list[str] | None" = None) -> int:
    """Check the tree against the list, rewrite it, or check that it did not grow since a ref."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--write", action="store_true", help="rewrite the list from the tree instead of checking"
    )
    mode.add_argument(
        "--against",
        metavar="REF",
        help="check that no rule counts more places of a kind than the list at the merge base "
        "of REF and HEAD, or a new kind",
    )
    args = parser.parse_args(argv)
    if args.against is not None:
        return compare_with_base(args.against)

    result = kind_checks.check(kind_checks.scope_files(REPO_ROOT))
    for line in result.failed:
        print(f"{line}\n  the check cannot analyse this file, so it cannot call it clean")
    for chain in result.chains:
        print(f"{chain.path}:{chain.line}: {chain.source}")
        chained = kind_checks.CHAIN_RULE
        print(f"  {chained} ({chain.kind}): {kind_checks.MESSAGES[chained]}")
    if result.failed or result.chains:
        return 1
    found = Counter(p.key for p in result.places)
    rel = BASELINE.relative_to(REPO_ROOT).as_posix()
    total = _places(sum(found.values()))
    if args.write:
        BASELINE.write_text(render(found))
        print(f"wrote {len(found)} lines ({total}) to {rel}")
        return 0
    finder = kind_checks.FINDER_VERSION
    version, listed = (
        parse_baseline(BASELINE.read_text()) if BASELINE.exists() else (finder, Counter())
    )
    if version != finder:
        print(
            f"{rel} starts with `{_VERSION} {version}`, and FINDER_VERSION is {finder}: only a\n"
            "change of FINDER_VERSION in scripts/kind_checks.py changes it, and that is a change\n"
            f"of policy ({DOCS}). Rewrite the list with --write and review the diff."
        )
        return 1
    judged = committed_list.split(found, listed)
    if judged.holds:
        print(f"shrinking rules: {total} known, nothing new")
        return 0
    _report(judged, result.places, found, listed)
    return 1


if __name__ == "__main__":
    sys.exit(main())
