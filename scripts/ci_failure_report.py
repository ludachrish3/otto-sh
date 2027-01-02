#!/usr/bin/env python3
"""The issue a red run on ``main`` files: which jobs failed, on what, and since when.

``ci.yml`` and ``nightly.yml`` each end in a ``report-failure`` job that opens
an issue when a run on ``main`` fails. This script writes that issue's title
and body for both. It names every job that did not pass with its first
failing line, the last green run of the same workflow, and the commits in
between. For a landing (``--landing``) it also says which of those commits
changed each failing test file: the question docs/contributing.md's "When main
goes red" asks before anything is reverted.

It always writes a report. A call to GitHub or to git that fails leaves its
part of the body saying so; an issue that is never filed is the worst
outcome a reporter has.

Stdlib only: it runs on the runner's own Python with nothing installed, so
it still reports when the dependency install is what broke. That is why it
reads the diff with plain ``git`` and not through
``scripts.gate_scope.changes_between``, whose module needs ``tomli``; it
passes the same ``--no-renames``, so a renamed file is named the same way.

Usage: the ``report-failure`` job of either workflow, which needs ``GH_TOKEN``
and a full-depth checkout.
"""

import argparse
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts.local_gate_status import gh_api, run_jobs  # noqa: E402 -- path set up above
from scripts.main_since import GhApi, git_lines, last_green  # noqa: E402

NOT_PASSED = ["failure", "timed_out", "cancelled"]
"""The job conclusions the report lists. ``skipped`` is a job a failed ``needs`` never started."""

TITLE_JOBS = 4
"""Job names a title carries before it says "and N more"."""

TITLE_LIMIT = 200
"""Characters a title may run to. GitHub refuses one over 256, and a matrix
leg's name carries its matrix values, so four names alone can pass that."""

QUOTED_LINES = 5
"""Failing lines the body quotes per job; the rest are counted."""

LINE_LIMIT = 500
"""Characters of a failing line the body quotes: an assertion can carry a whole page."""

COMMIT_LIMIT = 40
"""Commits the body lists; a longer range says how many more there are."""

RULE_ANCHOR = "docs/contributing.md#when-main-goes-red"

_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z ")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PYTEST_FAILURE = re.compile(r"^(?:FAILED|ERROR) (\S+?\.py)(?:::|\s|$)")
_NOX_FAILURE = re.compile(r"^nox > \* \S+: (?:failed|aborted)\b")
"""One line of the summary nox ends a run of several sessions with."""
_ANNOTATION = "##[error]"


def _lines(log: str) -> "list[str]":
    """Return the log's lines as the job printed them: no Actions timestamp, no colour."""
    return [_ANSI.sub("", _TIMESTAMP.sub("", line)).rstrip() for line in log.splitlines()]


def failing_lines(log: str) -> "list[str]":
    """Return the failing lines of a job's log, first first; none when none is recognised.

    Every pytest summary line (``FAILED path::test - why``, ``ERROR path - why``),
    each once. A job with none reports each session nox's summary calls failed or
    aborted, which names the Python in a job that runs them all. A job with neither
    reports its first ``##[error]`` annotation alone, which is what a lint, a build
    or a timeout leaves.
    """
    lines = _lines(log)
    failures = list(dict.fromkeys(line for line in lines if _PYTEST_FAILURE.match(line)))
    failures = failures or [line for line in lines if _NOX_FAILURE.match(line)]
    if failures:
        return failures
    for line in lines:
        if line.startswith(_ANNOTATION):
            return [line.removeprefix(_ANNOTATION)]
    return []


def failing_file(failure: str) -> "str | None":
    """Return the file a pytest failure line names, or None for any other line."""
    matched = _PYTEST_FAILURE.match(failure)
    return matched.group(1) if matched else None


def _quote(lines: "list[str]") -> str:
    """*lines* as a fenced block they cannot close: no mention notifies, no fence ends early."""
    shown = []
    for line in lines[:QUOTED_LINES]:
        safe = line.replace("```", "'''")
        shown.append(safe[:LINE_LIMIT] + " …" if len(safe) > LINE_LIMIT else safe)
    if len(lines) > QUOTED_LINES:
        shown.append(f"… and {len(lines) - QUOTED_LINES} more failing lines in the log")
    return "```text\n" + "\n".join(shown) + "\n```"


def _named(paths: "list[str]") -> str:
    return ", ".join(f"`{path}`" for path in paths)


def _failing_files(failures: "list[str]") -> "list[str]":
    """Return the files a job's failing lines name, each once."""
    return list(dict.fromkeys(p for p in map(failing_file, failures) if p is not None))


def _attribution(
    failures: "list[str]", changed: "dict[str, list[str]] | None", rule_url: str
) -> str:
    """Say which commits since the last green run changed a file the job's failures name.

    *changed* maps each failing file to those commits. Every failing file is judged, and
    one that was changed decides: an older test that also failed in the same job must not
    hide the one a landing broke.
    """
    if not failures:
        return "No failing line could be read from this job's log: open it."
    paths = _failing_files(failures)
    if not paths:
        return (
            "This line names no test file, so the report cannot say whether a landing "
            f"caused it. Read the log, then follow [When main goes red]({rule_url})."
        )
    if changed is None:
        return (
            "The commits since the last green run could not be read, so the report cannot say "
            f"whether one changed {_named(paths)}. Check, then follow "
            f"[When main goes red]({rule_url})."
        )
    held = [path for path in paths if changed.get(path)]
    if held:
        by_file = "\n\n".join(f"`{path}` changed in:\n\n{_listed(changed[path])}" for path in held)
        return (
            f"Since the last green run:\n\n{by_file}\n\n"
            f"[When main goes red]({rule_url}): the author of the landing at fault opens a "
            "revert pull request now, and fixes forward afterwards."
        )
    return (
        f"No commit since the last green run changed {_named(paths)}. If none of them changed "
        "the code under test either, this is a test that fails only sometimes: `main` is not "
        f"reverted, and the test's cause is fixed ([When main goes red]({rule_url}))."
    )


def _listed(commits: "Iterable[str]") -> str:
    return "\n".join(f"- `{line.replace('`', chr(39))}`" for line in commits)


def _title(prefix: str, names: "list[str]") -> str:
    """Return *prefix* with as many of *names* as fit, and a count of the rest.

    At most ``TITLE_JOBS`` names and ``TITLE_LIMIT`` characters: an issue
    whose title GitHub refuses is an issue that is never filed.
    """
    if not names:
        return prefix
    shown: "list[str]" = []
    for name in names[:TITLE_JOBS]:
        rest = len(names) - len(shown) - 1
        suffix = f" and {rest} more" if rest else ""
        if len(f"{prefix}: {', '.join([*shown, name])}{suffix}") > TITLE_LIMIT:
            break
        shown.append(name)
    rest = len(names) - len(shown)
    if not shown:
        return f"{prefix}: {rest} job" + ("s" if rest > 1 else "")
    return f"{prefix}: {', '.join(shown)}" + (f" and {rest} more" if rest else "")


@dataclass(frozen=True)
class Run:
    """The failed run, as the workflow knows it before anything is asked of GitHub."""

    title: str
    """The issue title's prefix, e.g. ``CI failed on main``."""
    heading: str
    """The body's first line."""
    run_url: str
    sha: str
    rule_url: str
    """Where "When main goes red" is published."""


def render(
    run: Run,
    *,
    failed: "list[dict]",
    attribute: bool,
    changed: "dict[str, list[str]] | None",
    commits: "list[str] | None",
    last_green: "dict[str, str] | None",
    notes: str,
) -> "dict[str, str]":
    """Return the issue's ``title`` and ``body``.

    *failed* holds one ``{"name", "url", "failures"}`` per job that did not
    pass, ``failures`` being its failing lines. *attribute* is true for a
    landing: each failure is then judged by *changed*, the commits that
    changed each failing file (``None``: unreadable). *commits* are the
    one-line commits since the last green run (``None``: unreadable).
    *notes* is the workflow's own standing guidance.
    """
    out = [run.heading, "", f"- Workflow run: {run.run_url}", f"- Commit: {run.sha}"]
    if last_green is None:
        out.append("- Last green run of this workflow on `main`: no earlier green run was found")
    else:
        out.append(
            f"- Last green run of this workflow on `main`: `{last_green['sha'][:12]}` "
            f"({last_green['created']}) {last_green['url']}"
        )
    out += ["", "## Jobs that did not pass", ""]
    if not failed:
        out += ["The run's jobs could not be read: open the workflow run above.", ""]
    for job in failed:
        out += [f"### {job['name']}", "", job["url"], ""]
        if job["failures"]:
            out += [_quote(job["failures"]), ""]
        if attribute:
            out += [_attribution(job["failures"], changed, run.rule_url), ""]
        elif not job["failures"]:
            out += ["No failing line could be read from this job's log: open it.", ""]
    out += ["## Commits since the last green run", ""]
    if commits is None:
        out.append("The commit range could not be read.")
    elif not commits:
        out.append("None: the run before this one tested the same commit.")
    else:
        out.append(_listed(commits[:COMMIT_LIMIT]))
        if len(commits) > COMMIT_LIMIT:
            out.append(f"- and {len(commits) - COMMIT_LIMIT} more")
    if notes.strip():
        out += ["", "## Notes", "", notes.strip()]
    return {
        "title": _title(run.title, [job["name"] for job in failed]),
        "body": "\n".join(out) + "\n",
    }


def _failed_jobs(gh: GhApi, repo: str, run_id: str) -> "list[dict]":
    try:
        jobs = run_jobs(gh, repo, run_id)
    except OSError:
        return []
    failed = []
    for job in jobs:
        conclusion = job.get("conclusion")
        if conclusion not in NOT_PASSED:
            continue
        try:
            failures = failing_lines(gh(f"repos/{repo}/actions/jobs/{job['id']}/logs"))
        except OSError:
            failures = []
        name = job["name"] if conclusion == "failure" else f"{job['name']} ({conclusion})"
        failed.append({"name": name, "url": job.get("html_url", ""), "failures": failures})
    return failed


def collect(gh: GhApi, *, repo: str, run_id: str, workflow: str, event: str = "") -> dict:
    """Ask GitHub for the run's jobs that did not pass and the workflow's last green run.

    *event* narrows the green run to one trigger (``push`` for a landing); empty
    takes any run of the workflow on ``main``.

    Every call may fail without failing the report: no job list is an empty
    ``failed``, an unreadable log is a job with no failing line, and no green
    run is ``None``.
    """
    return {
        "failed": _failed_jobs(gh, repo, run_id),
        "last_green": last_green(gh, repo, run_id, workflow, event),
    }


def main(argv: "list[str] | None" = None) -> int:
    """Write the issue's title and body; always 0, so the issue is always filed."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workflow", required=True, help="the workflow file, e.g. ci.yml")
    parser.add_argument("--title", required=True, help="the title's prefix")
    parser.add_argument("--heading", required=True, help="the body's first line")
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--sha", required=True, help="the commit the run tested")
    parser.add_argument(
        "--landing", action="store_true", help="a push to main: name what changed each failing file"
    )
    parser.add_argument("--checkout", type=Path, default=REPO_ROOT)
    parser.add_argument("--notes", type=Path, help="a file of standing guidance to append")
    parser.add_argument("--title-out", type=Path, required=True)
    parser.add_argument("--body-out", type=Path, required=True)
    args = parser.parse_args(argv)

    got = collect(
        gh_api,
        repo=args.repo,
        run_id=args.run_id,
        workflow=args.workflow,
        event="push" if args.landing else "",
    )
    commits = changed = None
    if got["last_green"]:
        span = f"{got['last_green']['sha']}..{args.sha}"
        commits = git_lines(args.checkout, "log", "--format=%h %s", span)
    if commits is not None:
        files = {path for job in got["failed"] for path in _failing_files(job["failures"])}
        logs = {
            path: git_lines(args.checkout, "log", "--format=%h %s", span, "--", path)
            for path in files
        }
        changed = None if None in logs.values() else logs
    report = render(
        Run(
            title=args.title,
            heading=args.heading,
            run_url=args.run_url,
            sha=args.sha,
            rule_url=f"https://github.com/{args.repo}/blob/main/{RULE_ANCHOR}",
        ),
        failed=got["failed"],
        attribute=args.landing,
        changed=changed,
        commits=commits,
        last_green=got["last_green"],
        notes=args.notes.read_text(encoding="utf-8") if args.notes else "",
    )
    args.title_out.write_text(report["title"] + "\n", encoding="utf-8")
    args.body_out.write_text(report["body"], encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
