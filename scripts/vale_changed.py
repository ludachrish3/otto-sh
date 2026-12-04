#!/usr/bin/env python3
"""Fail if Vale finds anything on a docs line this branch adds or edits.

Vale (configured by ``.vale.ini``) lints whole files, and the published pages
hold findings from before the lint existed. A landing answers only for the
lines it writes: this script runs Vale on the docs pages changed between
merge-base(BASE, HEAD) and HEAD, keeps the findings whose first line is a line
the branch added or edited, and fails on any of them at the level
``.vale.ini`` reports.

Pages are the Markdown files under ``docs/`` that the docs build publishes, so
``docs/superpowers/`` (specs and plans) and ``docs/examples/`` are skipped.
The diff is of commits while Vale reads the working tree, so the script
refuses uncommitted changes under ``docs/``: commit first.

Known gap: a finding is kept by the line it starts on. A sentence that starts
on an unchanged line and runs onto an edited one is not judged.

Usage: python scripts/vale_changed.py [--base REF]
Exit status: 0 clean, 1 findings, 2 Vale failed or the tree is dirty.
"""

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

CHECKOUT = Path(__file__).resolve().parent.parent
_SKIPPED = ("docs/superpowers/", "docs/examples/")
_HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")
_GIT = ["git", "-c", "core.quotePath=false"]


class Finding(NamedTuple):
    """One Vale finding on a changed line."""

    path: str
    line: int
    column: int
    check: str
    message: str


def is_page(path: str) -> bool:
    """Say whether ``path`` is a page the docs build publishes."""
    return path.startswith("docs/") and path.endswith(".md") and not path.startswith(_SKIPPED)


def changed_lines(diff: str) -> dict[str, set[int]]:
    """Return the new-side line numbers each file's ``-U0`` diff adds or edits."""
    lines: dict[str, set[int]] = {}
    path = None
    previous = ""
    for row in diff.splitlines():
        # A header `+++ ` follows its `--- ` row; an added line reading `++ x`
        # also starts `+++ ` but sits inside a hunk.
        if row.startswith("+++ ") and previous.startswith("--- "):
            # git ends a path holding a space with a tab.
            path = row[6:].rstrip("\t") if row.startswith("+++ b/") else None
        elif match := _HUNK.match(row):
            start = int(match[1])
            count = 1 if match[2] is None else int(match[2])
            if count and path is not None:  # `+N,0` is a pure deletion
                lines.setdefault(path, set()).update(range(start, start + count))
        previous = row
    return lines


def findings(
    report: Mapping[str, Iterable[Mapping]], changed: Mapping[str, set[int]]
) -> list[Finding]:
    """Cut Vale's JSON report to the findings that start on a changed line.

    Vale keys the report by the path it was given, relative to the checkout.
    """
    kept = []
    for path, alerts in report.items():
        rel = (CHECKOUT / path).resolve().relative_to(CHECKOUT).as_posix()
        lines = changed.get(rel, set())
        kept.extend(
            Finding(rel, a["Line"], a["Span"][0], a["Check"], a["Message"])
            for a in alerts
            if a["Line"] in lines
        )
    return sorted(kept)


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    # A fixed git or vale command line, no shell.
    return subprocess.run(cmd, cwd=CHECKOUT, capture_output=True, text=True, check=False)  # noqa: S603


def main(argv: list[str] | None = None) -> int:
    """Lint the changed docs lines; exit 1 on any finding, 2 on a failure."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="compare with merge-base(REF, HEAD)")
    args = parser.parse_args(argv)
    dirty = _run([*_GIT, "status", "--porcelain", "--", "docs/"]).stdout
    if dirty.strip():
        sys.stderr.write(f"vale: commit or stash the changes under docs/ first:\n{dirty}")
        return 2
    revs = f"{args.base}...HEAD"
    diff = _run([*_GIT, "diff", "-U0", "--no-color", "--diff-filter=AMR", revs, "--", "docs/"])
    if diff.returncode:
        sys.stderr.write(diff.stderr)
        return 2
    changed = {path: lines for path, lines in changed_lines(diff.stdout).items() if is_page(path)}
    if not changed:
        print(f"vale: no docs page changed since {args.base}")
        return 0
    vale = _run(["vale", "--output", "JSON", *sorted(changed)])
    # Vale exits 1 when it finds something; anything else but 0 is a failure
    # (a bad config, or the wheel's first-run binary download).
    if vale.returncode not in (0, 1):
        sys.stderr.write(vale.stdout + vale.stderr)
        return 2
    kept = findings(json.loads(vale.stdout or "{}"), changed)
    for f in kept:
        print(f"{f.path}:{f.line}:{f.column}: {f.check}: {f.message}")
    lines = sum(len(v) for v in changed.values())
    print(f"vale: {len(kept)} finding(s) on {lines} changed line(s) in {len(changed)} page(s)")
    return 1 if kept else 0


if __name__ == "__main__":
    sys.exit(main())
