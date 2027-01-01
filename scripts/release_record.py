"""The release record: what one ``make release`` run has proven, and what a tag may rest on.

``reports/release/record.json`` is written by the release run and read by
``make release-tag``. It holds one of four states, each written by one step:

``pending``
    The run has started (``write_pending``). Written first, over whatever an
    earlier run left, so a certificate never outlives the run that earned it,
    and only once ``main``'s CI is green on HEAD (``read_verdict``, one read
    through ``local_gate_status.ci_verdict``): a red, pending or absent run is
    refused before any work, and the run it trusted (``trusted_run`` on
    ``trusted_head``) rides every later state.
``certified``
    The run's tip passed its gates (``certify``): the commit, the tree and the
    version the gates certified. Needs the record ``pending`` by the same run.
``landed``
    The release pull request is open and its head is the certified one
    (``mark_landed``). Needs ``certified`` by the same run.
``tip-certified``
    A recertifying run found main already carrying the untagged bump and
    certified main's own tip (``tip_certified``). Needs ``certified`` by the
    same run.

``release-tag`` accepts ``certified``, ``landed`` and ``tip-certified``
(``TAGGABLE``) and refuses ``pending``, which is a run that never finished.

A run is identified by its pid AND the kernel's start time of that pid
(``RunIdentity``): a pid alone is reused, so a record naming a dead run's pid
could be taken for a live run's. The liveness question itself is
``process_group.alive``, the one predicate the bed lease shares.

Importing the module needs only the stdlib and ``tomli``; ``mode`` alone loads
``packaging`` (lazily), and runs under ``uv run``, never in CI.
"""

import argparse
import json
import re
import sys
from collections.abc import Collection
from dataclasses import asdict, dataclass, replace
from functools import partial
from pathlib import Path

import tomli

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))  # run by path, only scripts/ is on sys.path
from scripts import process_group, release_stages  # noqa: E402
from scripts.gate_stamp_common import (  # noqa: E402
    GateError,
    _git,
    at_main_tip,
    bumpversion_at,
    differs_only_in,
    remote_slug,
    run_git,
    tree_hash,
    utc_now,
    write_atomically,
)
from scripts.local_gate_status import (  # noqa: E402
    REQUIRED_CONTEXTS_FILE,
    GhRunner,
    RequiredContextsError,
    Verdict,
    ci_refusal,
    ci_verdict,
    gh_api,
    judge_run,
    required_contexts_under,
    run_gh,
)
from scripts.release_preflight import checkout_refusals  # noqa: E402
from scripts.tested_tree import NotTestedError, tested_by  # noqa: E402

RECORD = Path("reports/release/record.json")
PENDING, CERTIFIED, LANDED, TIP_CERTIFIED = "pending", "certified", "landed", "tip-certified"
TAGGABLE = [CERTIFIED, LANDED, TIP_CERTIFIED]


class ReleaseError(RuntimeError):
    """The release record cannot be written or the release cannot proceed."""


@dataclass(frozen=True)
class RunIdentity:
    """A process told apart from a later one that reuses its pid."""

    pid: int
    pid_started: int


@dataclass(frozen=True)
class Record:
    """One release record: the state, the run that wrote it and what it certified."""

    state: str
    run: RunIdentity
    head: "str | None"
    tree: "str | None"
    version: "str | None"
    url: "str | None"
    written_at: str
    trusted_run: "str | None" = None
    """The URL of main's green CI run the release trusts (absent from older records)."""
    trusted_head: "str | None" = None
    """The commit that run certified: HEAD when the record went pending."""
    bed_run: "str | None" = None
    """The id of the GitHub run of the bed lanes the release started (absent from older records)."""
    bed_head: "str | None" = None
    """The commit ``release_bed.py wait`` judged green (and held the checkout to), once it did."""
    bed_results: "str | None" = None
    """The id of the artifact that holds what that run measured of the conformance contracts."""

    @property
    def results_line(self) -> str:
        """The line of the tag's message that names the measured results (:func:`results_named`).

        The commit is the one GitHub measured: the judged and the certified one can hold a matrix
        and the version as well.
        """
        return (
            f"Bed-results: run {self.bed_run} artifact {self.bed_results} "
            f"commit {self.trusted_head}"
        )


def results_named(message: str) -> "tuple[str, str, str] | None":
    """Return the run, the artifact and the commit a tag's *message* names in its one line."""
    lines = re.findall(r"^Bed-results:.*$", message, re.MULTILINE)
    named = re.fullmatch(
        r"Bed-results: run (\d+) artifact (\d+) commit ([0-9a-f]+)", "\n".join(lines)
    )
    return None if named is None else (named[1], named[2], named[3])


def identity(pid: int) -> RunIdentity:
    """Return *pid*'s identity; refused when its start time cannot be read."""
    started = process_group.process_start(pid)
    if started is None:
        raise ReleaseError(
            f"cannot read the start time of pid {pid}; the release needs a readable identity"
        )
    return RunIdentity(pid, started)


def read(repo: Path) -> "Record | None":
    """Return the record, or None when no run has written one."""
    path = repo / RECORD
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return Record(**{**data, "run": RunIdentity(**data["run"])})
    except (ValueError, TypeError, KeyError) as exc:
        raise ReleaseError(f"{path} is not a release record: {exc}") from exc


def _store(repo: Path, record: Record, **changes: "str | None") -> None:
    """Write *record* with *changes* applied and the time of this write."""
    record = replace(record, written_at=utc_now(), **changes)
    write_atomically(repo / RECORD, json.dumps(asdict(record), indent=2) + "\n")


def _require(repo: Path, run: RunIdentity, state: str) -> Record:
    """Return the current record, which must be *state* and written by *run*."""
    current = read(repo)
    if current is None or current.state != state or current.run != run:
        found = "no record" if current is None else f"{current.state} by {current.run}"
        raise ReleaseError(f"the record must be {state} by {run}; it is {found}")
    return current


def read_verdict(
    repo: Path, *, remote: str, required: "list[str]", gh: GhRunner = run_gh
) -> "tuple[str, Verdict]":
    """Return HEAD's sha and *remote*'s CI verdict on it, read once (no wait for a run).

    A run that skipped its jobs is judged by the pull request's run that tested the same code.
    """
    head, slug = _git(repo, "rev-parse", "HEAD").strip(), remote_slug(repo, remote)
    verdict = ci_verdict(slug, head, required, gh=gh, appear_s=0)
    if not verdict.skipped:
        return head, verdict
    try:
        run, _ = tested_by(partial(gh_api, gh=gh), slug, repo, head)
    except NotTestedError as exc:
        why = f"it skipped its jobs, and {exc}; start that run again, which then runs everything"
        return head, replace(verdict, detail=[why])
    except OSError as exc:
        return head, replace(verdict, detail=[str(exc)], unread=True)
    return head, judge_run(slug, run["id"], run["html_url"], required, gh=gh)


def write_pending(repo: Path, run: RunIdentity, *, trusted_run: str, trusted_head: str) -> None:
    """Start *run*'s record, discarding whatever an earlier run certified."""
    fresh = Record(PENDING, run, None, None, None, None, "")
    _store(repo, fresh, trusted_run=trusted_run, trusted_head=trusted_head)


def set_bed_run(repo: Path, run: RunIdentity, bed_run: str) -> None:
    """Record the GitHub run of the bed lanes *run* started; the record must be its ``pending``."""
    _store(repo, _require(repo, run, PENDING), bed_run=bed_run)


def set_bed_head(
    repo: Path, run: RunIdentity, bed_run: str, bed_head: str, bed_results: str
) -> None:
    """Record the commit GitHub's lanes were judged on and the artifact of what they measured.

    The record must be *run*'s ``pending`` and hold that very bed run: a judgement belongs to
    the release and the run of the lanes as ``wait`` read them at its start.
    """
    current = _require(repo, run, PENDING)
    if current.bed_run != bed_run:
        raise ReleaseError(
            f"the record holds run {current.bed_run}, not the judged run {bed_run}: "
            "the judgement is not for it"
        )
    _store(repo, current, bed_head=bed_head, bed_results=bed_results)


def _bump_configuration(repo: Path, rev: str) -> "tuple[set[str], str]":
    """Return the files the release writes after the judgement and the version it moves from.

    Read from the pyproject at *rev*, never from the checkout: the changelog, and the files
    bump-my-version changes (``[[tool.bumpversion.files]]`` and the file that holds that
    configuration).
    """
    config = bumpversion_at(repo, rev)
    files = {
        "CHANGELOG.md",
        "pyproject.toml",
        *(entry["filename"] for entry in config.get("files", [])),
    }
    return files, str(config.get("current_version", ""))


def release_written_files(repo: Path, rev: str) -> "set[str]":
    """Return the files the release itself writes after GitHub's lanes were judged at *rev*."""
    return _bump_configuration(repo, rev)[0]


def _lines_at(repo: Path, rev: str, name: str) -> "list[str] | None":
    """Return the lines of *name* at *rev*, or None when it has none there."""
    shown = run_git(repo, "show", f"{rev}:{name}")
    return shown.stdout.splitlines() if shown.returncode == 0 else None


def _version_only_refusals(
    repo: Path, base: str, head: str, files: "set[str]", old: str, new: str
) -> "list[str]":
    """Why a file but the changelog changed in more than the version, *old* to *new*.

    The whole files are compared: as many lines, and each line at *head* is the line of *base* in
    its place, or that line with *old* replaced by *new*. A line that only moves fails. A
    recertification has old == new, so nothing but the changelog may differ.
    """
    why: "list[str]" = []
    for name in sorted(files - {"CHANGELOG.md"}):
        before, after = _lines_at(repo, base, name), _lines_at(repo, head, name)
        if before is None or after is None:
            if before is not after:
                why.append(f"{name} was added or removed")
            continue
        same = len(before) == len(after) and all(
            line in (was, was.replace(old, new)) for was, line in zip(before, after, strict=True)
        )
        if not same:
            why.append(f"{name} changed in more than the version ({old} to {new})")
    return why


def release_refusals(
    repo: Path,
    base: str,
    head: str,
    version: str,
    *,
    base_is: str,
    also: "Collection[str]" = (),
) -> "list[str]":
    """Why *head*, at *version*, is not *base* plus what a release writes after it.

    That is the changelog, the version and nothing else, but for the files of *also*.
    """
    files, old = _bump_configuration(repo, base)
    return differs_only_in(
        repo, base, head, files | set(also), base_is=base_is
    ) or _version_only_refusals(repo, base, head, files, old, version)


def _judgement_refusals(repo: Path, current: "Record", head: str, version: str) -> "list[str]":
    """Why *head* is not what GitHub's lanes were judged on, plus what the release writes."""
    if not current.bed_run:
        return ["the record holds no run of the bed lanes: GitHub's side was never started"]
    if not current.bed_head:
        return [f"GitHub's run {current.bed_run} was never judged green (release_bed.py wait)"]
    if not current.bed_results:
        return [f"the record names no measured results of GitHub's run {current.bed_run}"]
    judged_on = "the commit GitHub's lanes were judged on"
    why = release_refusals(repo, current.bed_head, head, version, base_is=judged_on)
    return why + checkout_refusals(repo)


def certify(repo: Path, run: RunIdentity, *, head: str, tree: str, version: str) -> None:
    """Record what *run*'s gates certified; the record must be its own ``pending``.

    Refused unless GitHub's lanes were judged green (``bed_run`` and ``bed_head``) and *head* is
    that commit plus what the release writes afterwards, in a checkout with no change.
    """
    current = _require(repo, run, PENDING)
    why = _judgement_refusals(repo, current, head, version)
    actual = _git(repo, "rev-parse", "HEAD").strip()
    if actual != head:  # one HEAD per check: the commit compared is the one HEAD still is
        why.append(f"HEAD is {actual}, not {head}")
    if why:
        raise ReleaseError("cannot certify: " + "; ".join(why))
    _store(repo, current, state=CERTIFIED, head=head, tree=tree, version=version)


def mark_landed(repo: Path, run: RunIdentity, *, url: str) -> None:
    """Record the release pull request of *run*'s certificate."""
    current = _require(repo, run, CERTIFIED)
    _store(repo, current, state=LANDED, url=url)


def tip_certified(repo: Path, run: RunIdentity, *, head: str, tree: str, version: str) -> None:
    """Record that *run* certified main's own tip, the bump already on it.

    Only the state changes: *head*, *tree* and *version* must be the certificate's own, so a
    checkout moved since ``certify`` cannot swap in a commit nobody tested.
    """
    current = _require(repo, run, CERTIFIED)
    if (head, tree, version) != (current.head, current.tree, current.version):
        raise ReleaseError(
            f"the checkout is not what was certified (head {current.head}, tree {current.tree}, "
            f"version {current.version}); it is head {head}, tree {tree}, version {version}"
        )
    _store(repo, current, state=TIP_CERTIFIED)


def current_version(repo: Path) -> str:
    """Return ``[tool.bumpversion].current_version`` from the repo's pyproject."""
    with (repo / "pyproject.toml").open("rb") as handle:
        return str(tomli.load(handle)["tool"]["bumpversion"]["current_version"])


def remote_has_tag(repo: Path, remote: str, tag: str) -> bool:
    """Whether *remote* carries ``refs/tags/<tag>``."""
    return bool(_git(repo, "ls-remote", "--tags", remote, f"refs/tags/{tag}").strip())


def mode(repo: Path, remote: str, census: str) -> str:
    """Return ``release`` (bump and land) or ``recertify`` (main holds the bump, untagged).

    A current version already tagged on the remote is released; the census then
    decides the next one. An untagged current version equal to the census is main
    carrying this release's bump already; a census below it (or unparsable) means
    there is nothing to release.
    """
    # Lazy: importing this module must need only the stdlib and tomli.
    from packaging.version import InvalidVersion, Version

    current = current_version(repo)
    if remote_has_tag(repo, remote, f"v{current}"):
        return "release"
    refusal = ReleaseError(
        f"the census names {census!r} but main already carries the untagged bump "
        f"to {current}; nothing to release"
    )
    try:
        wanted, have = Version(census), Version(current)
    except InvalidVersion as exc:
        raise refusal from exc
    if wanted == have:
        return "recertify"
    if wanted > have:
        return "release"
    raise refusal


def landing(repo: Path, remote: str) -> str:
    """Return how a certified run lands: ``tip-certified`` or ``pull-request``.

    ``tip-certified`` when HEAD is *remote*'s main (a recertification with nothing
    to merge), ``pull-request`` otherwise; a fetch that fails raises ``GateError``,
    never a guess.
    """
    return TIP_CERTIFIED if at_main_tip(repo, remote) else "pull-request"


def read_fields(record: "Record | None", fields: "list[str]") -> "list[str]":
    """Return *fields* (dotted, e.g. ``run.pid``) of *record*, ``""`` for a None value.

    Every field is ``""`` when there is no record; a field the record does not
    declare is refused.
    """
    known = asdict(Record(PENDING, RunIdentity(0, 0), None, None, None, None, ""))
    values = None if record is None else asdict(record)
    out: list[str] = []
    for field in fields:
        shape: object = known
        value: object = values
        for part in field.split("."):
            if not isinstance(shape, dict) or part not in shape:
                raise ReleaseError(f"the record has no field {field}")
            shape = shape[part]
            value = value.get(part) if isinstance(value, dict) else None
        out.append("" if value is None else str(value))
    return out


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="release_record", description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("pending", "certify", "landed", "tip-certified"):
        verb = sub.add_parser(name)
        verb.add_argument("--pid", type=int, required=True)
        if name in ("certify", "tip-certified"):
            verb.add_argument("--version", required=True)
        if name == "landed":
            verb.add_argument("--url", required=True)
        if name == "pending":
            verb.add_argument("--remote", required=True)
            verb.add_argument("--required", type=Path, default=Path(REQUIRED_CONTEXTS_FILE))
    verb = sub.add_parser("mode")
    verb.add_argument("--remote", required=True)
    verb.add_argument("--census", required=True)
    verb = sub.add_parser("landing")
    verb.add_argument("--remote", required=True)
    verb = sub.add_parser("read")
    verb.add_argument(
        "--fields",
        help="comma-separated (dotted) fields, one value per line, empty for none",
    )
    return parser


def _pending(args: argparse.Namespace, run: RunIdentity, gh: GhRunner) -> None:
    """Write *run*'s pending record once main's CI is green on HEAD; refused otherwise."""
    repo: Path = args.repo
    required = required_contexts_under(repo, args.required)
    head, verdict = read_verdict(repo, remote=args.remote, required=required, gh=gh)
    refusal = ci_refusal(verdict, head)
    if refusal:
        raise ReleaseError(refusal)
    write_pending(repo, run, trusted_run=verdict.run_url, trusted_head=head)
    for line in release_stages.skip_lines(verdict.run_url):
        print(line)


def _run(args: argparse.Namespace, gh: GhRunner) -> int:
    repo: Path = args.repo
    command: str = args.command
    if command == "read":
        record = read(repo)
        if args.fields is None:
            print(json.dumps(None if record is None else asdict(record), indent=2))
        else:
            print("\n".join(read_fields(record, args.fields.split(","))))
    elif command == "mode":
        print(mode(repo, args.remote, args.census))
    elif command == "landing":
        print(landing(repo, args.remote))
    else:
        run = identity(args.pid)
        if command == "pending":
            _pending(args, run, gh)
        elif command == "landed":
            mark_landed(repo, run, url=args.url)
        else:
            head = _git(repo, "rev-parse", "HEAD").strip()
            tree = tree_hash(repo, head)
            write = certify if command == "certify" else tip_certified
            write(repo, run, head=head, tree=tree, version=args.version)
    return 0


def main(argv: "list[str] | None" = None, *, gh: GhRunner = run_gh) -> int:
    """Run one verb; a refusal prints ``release-record: <reason>`` and exits 1."""
    args = _parser().parse_args(argv)
    try:
        return _run(args, gh)
    except (ReleaseError, GateError, RequiredContextsError) as exc:
        print(f"release-record: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
