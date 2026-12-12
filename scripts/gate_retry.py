"""Retry a red gate lane's failed tests once: a diagnostic, never a verdict.

When a lane of `make gate-tip` goes red, ``scripts/gate_tip.py`` marks it red first, then
hands this module the invocation records the lane's pytest runs wrote
(``tests/_fixtures/_gate_record.py``: how each run was started, and every test's
outcome). :func:`retry` re-runs each run's failed node ids once, with the run's own
interpreter, arguments, invocation directory and environment, and says per test whether
it is **flaky** (passed on the retry) or **reproduced** (failed again). A test the retry
did not run to a pass or a failure (skipped, not collected, a killed retry) is
**inconclusive**.

The lane stays red whatever the retry says. :func:`retry` returns a :class:`Verdict` that
the gate prints and adds to the lane's red marker, and nothing else reads it.

What the replay changes, and why:

- The node ids replace the run's positional paths, and up to :data:`SERIAL_MAX` of them
  run serially (``-n0``). So "flaky" means "passed when re-run on its own": an
  order- or load-dependent failure reads as flaky too.
- The run's report and cache options are dropped (``--junitxml``, ``--cov*``, ``--lf`` and
  the like), and ``--no-cov -p no:cacheprovider`` are added. The retry never rewrites
  the lane's JUnit report or coverage data, or pytest's cache.
- The conformance suite's observation records go to the retry's own scratch directory
  (``OTTO_CONFORMANCE_OBSERVATIONS``), so the support-matrix collation never folds a
  retried cell.
- make's own variables (``MAKEFLAGS`` and its jobserver descriptors, ``MAKELEVEL``) and
  the ones pytest sets for itself are dropped from the environment.

Not retried, and said so: a lane with more than :data:`CAP` failed tests (that many is
not a flake), a lane whose runs recorded no failed test (it failed outside its tests: a
session guard, a matrix verification, a killed run), and the lanes in
:data:`NOT_RETRIED`. A lane that ran no pytest wrote no record, and the retry says
nothing about it.

The record directory carries ``baseline.json``, the lane environment's keys with a digest
of each value (:func:`prepare`). The writer records only what differs from it, so the
lane's secrets never reach the record, and :func:`retry_env` rebuilds the run's
environment from the gate's own.
"""

import hashlib
import json
import shlex
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

RECORD_ENV = "OTTO_GATE_RECORD"
"""The variable the gate sets, per lane run, to the directory the records go to.

``tests/_fixtures/_gate_record.py`` spells it too (and the names below);
tests/unit/scripts/test_gate_retry.py pins the two sides equal."""
FORMAT = 1
"""The record format this reader understands (the writer's ``FORMAT``)."""
BASELINE = "baseline.json"
"""The record directory's environment baseline: key -> sha256 of the value."""
RECORD_GLOB = "pytest-*.json"
"""The records' names in their directory."""
CAP = 20
"""More failed tests than this in one lane is not a flake: the lane is not retried."""
SERIAL_MAX = 3
"""Up to this many failed tests in one run are retried serially (``-n0``)."""
TIMEOUT_BASE_S = 60
TIMEOUT_PER_TEST_S = 200
TIMEOUT_MAX_S = 1800
"""A retry of k tests is killed after ``min(BASE + PER_TEST * k, MAX)`` seconds: the bed
lease is held meanwhile."""
NOT_RETRIED = {
    "chaos": "chaos scenarios are not re-run mid-gate: each draws a fresh seed",
    "chaos-embedded": "chaos scenarios are not re-run mid-gate: each draws a fresh seed",
    "kmodcov": "its observation records cannot be redirected off reports/kmodcov-observations",
}
"""Lane goals whose failures are listed but never re-run, with the reason."""
OBSERVATIONS_ENV = "OTTO_CONFORMANCE_OBSERVATIONS"
"""Redirected into the retry's scratch directory (see the module docstring)."""

_DROPPED_ENV = frozenset(
    {
        "MAKEFLAGS",
        "MFLAGS",
        "MAKELEVEL",
        "MAKEOVERRIDES",
        "MAKE_TERMOUT",
        "MAKE_TERMERR",
        "PYTEST_CURRENT_TEST",
        "PYTEST_VERSION",
    }
)
_DROPPED_ENV_PREFIXES = ("PYTEST_XDIST_", "COV_CORE_")
_DROPPED_FLAGS = frozenset(
    {
        "--cov-append",
        "--cov-branch",
        "--cov-reset",
        "--no-cov",
        "--no-cov-on-fail",
        "--lf",
        "--last-failed",
        "--ff",
        "--failed-first",
        "--nf",
        "--new-first",
        "--sw",
        "--stepwise",
        "--sw-skip",
        "--stepwise-skip",
        "--cache-clear",
        "--co",
        "--collect-only",
        "-x",
        "--exitfirst",
    }
)
_DROPPED_WITH_VALUE = frozenset(
    {
        "--junitxml",
        "--junit-xml",
        "--junit-prefix",
        "--cov-report",
        "--cov-config",
        "--cov-fail-under",
        "--cov-context",
        "--lfnf",
        "--last-failed-no-failures",
        "--maxfail",
    }
)
_OPTIONAL_VALUE = frozenset({"--cov"})
"""Options whose value is optional: a following word that is no option is the value."""
_ADDED_ARGS = ["--no-cov", "-p", "no:cacheprovider"]


def digest(value: str) -> str:
    """Return what the baseline keeps of an environment value."""
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()


def prepare(directory: Path, env: "dict[str, str]") -> "dict[str, str]":
    """Write *directory*'s baseline for *env*; return *env* with the record variable set."""
    lane = {**env, RECORD_ENV: str(directory)}
    baseline = {key: digest(value) for key, value in lane.items()}
    (directory / BASELINE).write_text(json.dumps(baseline, sort_keys=True))
    return lane


@dataclass(frozen=True)
class Record:
    """One pytest run of a lane, as its record says."""

    path: Path
    prefix: "list[str]"
    args: "list[str]"
    positional: "list[str]"
    directory: str
    env_set: "dict[str, str]"
    """The variables the run had that the baseline lacks, or holds with another value."""
    env_unset: "list[str]"
    """The baseline's variables the run did not have."""
    finished: bool
    outcomes: "dict[str, str]"
    collect_errors: "list[str]"
    started_ns: int = 0
    rootdir: str = ""
    """The run's rootdir, which its node ids are relative to ("" when not recorded)."""

    @property
    def failed(self) -> "list[str]":
        """The node ids that failed in this run, in the order they were reported."""
        return [node for node, outcome in self.outcomes.items() if outcome == "failed"]


def _strings(value: object) -> "list[str] | None":
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    return None


def _string_map(value: object) -> "dict[str, str] | None":
    if isinstance(value, dict) and all(isinstance(v, str) for v in value.values()):
        return {str(k): v for k, v in value.items()}
    return None


def read_record(path: Path) -> "Record | None":
    """Return the record at *path*, or None when it is unreadable or of another format."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return None
    prefix, args, positional, unset, errors = (
        _strings(data.get(k, [] if k in ("env_unset", "collect_errors") else None))
        for k in ("prefix", "args", "positional", "env_unset", "collect_errors")
    )
    env_set, outcomes = _string_map(data.get("env_set")), _string_map(data.get("outcomes", {}))
    lists = (prefix, args, positional, unset, errors)
    if any(v is None for v in lists) or not prefix or env_set is None or outcomes is None:
        return None
    if not isinstance(data.get("dir"), str):
        return None
    started = data.get("started_ns", 0)
    return Record(
        path=path,
        prefix=prefix or [],
        args=args or [],
        positional=positional or [],
        directory=data["dir"],
        env_set=env_set,
        env_unset=unset or [],
        finished=data.get("finished") is True,
        outcomes=outcomes,
        collect_errors=errors or [],
        started_ns=started if isinstance(started, int) else 0,
        rootdir=data["rootdir"] if isinstance(data.get("rootdir"), str) else "",
    )


def read_records(directory: Path) -> "list[Record]":
    """Return every readable record in *directory*, in the order the runs started."""
    if not directory.is_dir():
        return []
    found = [read_record(p) for p in sorted(directory.glob(RECORD_GLOB))]
    return sorted((r for r in found if r is not None), key=lambda r: (r.started_ns, r.path.name))


def _dropped_option(args: "list[str]", index: int) -> int:
    """Return how many words the option at *index* spans that the replay drops (0: keep it).

    Called once the positional paths are gone, so a word after ``--cov`` that is no option
    is ``--cov``'s own value.
    """
    arg = args[index]
    name = arg.split("=", 1)[0]
    if arg in _DROPPED_FLAGS:
        return 1
    if name in _DROPPED_WITH_VALUE:
        return 1 if "=" in arg else 2
    if name in _OPTIONAL_VALUE:
        following = args[index + 1] if index + 1 < len(args) else "-"
        return 1 if "=" in arg or following.startswith("-") else 2
    return 0


def retry_argv(record: Record, nodes: "list[str]", *, serial: bool) -> "list[str]":
    """Return the argv that re-runs *nodes* the way *record*'s run was started.

    The run's own arguments, minus its positional paths (each one's last occurrence: an
    option's value that happens to spell a path stays) and the report and cache options
    the module docstring names; then the node ids, ``--no-cov -p no:cacheprovider``, and
    ``-n0`` when *serial* (pytest keeps an option's last value, so it wins over the run's
    own ``-n``).
    """
    args = list(record.args)
    for path in record.positional:
        for index in range(len(args) - 1, -1, -1):
            if args[index] == path:
                del args[index]
                break
    kept: "list[str]" = []
    index = 0
    while index < len(args):
        width = _dropped_option(args, index)
        if width:
            index += width
            continue
        kept.append(args[index])
        index += 1
    tail = ["-n0"] if serial else []
    selected = [_from_rootdir(record, node) for node in nodes]
    return [*record.prefix, *kept, *selected, *_ADDED_ARGS, *tail]


def _from_rootdir(record: Record, node: str) -> str:
    """Return *node* (relative to the run's rootdir) as the run's invocation directory reads it.

    A node id is relative to pytest's rootdir, the retry runs in the invocation directory;
    when the two differ, the node's path is made absolute (pytest maps it back).
    """
    if not record.rootdir or Path(record.rootdir) == Path(record.directory):
        return node
    path, sep, rest = node.partition("::")
    return f"{Path(record.rootdir) / path}{sep}{rest}"


def _dropped_env(key: str) -> bool:
    return key in _DROPPED_ENV or key.startswith(_DROPPED_ENV_PREFIXES)


def retry_env(record: Record, base: "dict[str, str]", scratch: Path) -> "dict[str, str]":
    """Return the environment a retry of *record*'s run gets.

    The gate's lane environment *base*, with the run's differences applied, minus make's
    and pytest's own variables, with its records and any conformance observation going to
    *scratch* (whether or not the run is a conformance run: the suite's default directory is
    the one the collation folds).
    """
    unset = set(record.env_unset)
    env = {k: v for k, v in base.items() if k not in unset}
    env.update(record.env_set)
    env = {k: v for k, v in env.items() if not _dropped_env(k)}
    env[OBSERVATIONS_ENV] = str(scratch / "observations")  # always: harmless off conformance
    return prepare(scratch, env)


@dataclass
class Verdict:
    """What the retry of one red lane found. A report: the lane is red whatever it says."""

    failed: "list[str]" = field(default_factory=list)
    flaky: "list[str]" = field(default_factory=list)
    reproduced: "list[str]" = field(default_factory=list)
    inconclusive: "list[str]" = field(default_factory=list)
    not_retried: "str | None" = None
    """Why nothing was re-run (the cap, no failed test, an excluded lane), or None."""
    collect_errors: "list[str]" = field(default_factory=list)
    elapsed_s: int = 0

    def record(self) -> dict:
        """Return the verdict as the red marker stores it under ``retry``."""
        return {
            "failed": len(self.failed),
            "flaky": list(self.flaky),
            "reproduced": list(self.reproduced),
            "inconclusive": list(self.inconclusive),
            "not_retried": self.not_retried,
            "collect_errors": list(self.collect_errors),
            "elapsed_s": self.elapsed_s,
        }

    def lines(self, lane: str) -> "list[str]":
        """Return the RETRY block the gate prints for *lane*."""
        n = len(self.failed)
        if self.not_retried is not None:
            head = f"RETRY {lane}: {n} failed → not retried ({self.not_retried})"
            body = [f"  failed        {node}" for node in self.failed]
        else:
            head = (
                f"RETRY {lane}: {n} failed → {len(self.flaky)} flaky (passed on retry), "
                f"{len(self.reproduced)} reproduced"
            )
            if self.inconclusive:
                head += f", {len(self.inconclusive)} inconclusive (no verdict on retry)"
            body = [f"  flaky         {node}" for node in self.flaky]
            body += [f"  reproduced    {node}" for node in self.reproduced]
            body += [f"  inconclusive  {node}" for node in self.inconclusive]
        body += [f"  collection error, not retried  {node}" for node in self.collect_errors]
        tail = f"RETRY {lane}: the lane stays red; the retry is a diagnostic only"
        return [head, *body, tail]


def summary(retry: "dict | None") -> str:
    """Return the timing table's outcome for a red lane whose marker holds *retry*."""
    if not isinstance(retry, dict):
        return "red"
    if retry.get("not_retried") is not None:
        return "red (not retried)"
    flaky, reproduced = retry.get("flaky", []), retry.get("reproduced", [])
    inconclusive = retry.get("inconclusive", [])
    parts = [f"{len(flaky)} flaky", f"{len(reproduced)} reproduced"]
    if inconclusive:
        parts.append(f"{len(inconclusive)} inconclusive")
    return f"red ({', '.join(parts)})"


Run = Callable[[str, Path, "dict[str, str]"], int]
"""Run one shell line in a directory with an environment; return its exit status."""
Before = Callable[[], "str | None"]
"""Called once, before the first re-run: None to go on, or why the retry must not run."""
Say = Callable[[str], None]


def _shell_line(argv: "list[str]", budget_s: "int | None") -> str:
    if budget_s is not None:
        argv = ["timeout", "--foreground", "--kill-after=10s", str(budget_s), *argv]
    return shlex.join(argv)


def budget(count: int) -> int:
    """Return the seconds a retry of *count* tests may take."""
    return min(TIMEOUT_BASE_S + TIMEOUT_PER_TEST_S * count, TIMEOUT_MAX_S)


def _retry_record(
    record: Record,
    nodes: "list[str]",
    run: Run,
    base: "dict[str, str]",
    scratch: Path,
    say: "Say | None",
) -> "dict[str, str]":
    """Re-run *nodes* of *record*'s run once; return each node's outcome in the retry."""
    out = Path(tempfile.mkdtemp(prefix="retry-", dir=scratch))
    argv = retry_argv(record, nodes, serial=len(nodes) <= SERIAL_MAX)
    limit = budget(len(nodes)) if shutil.which("timeout") else None
    if say is not None:
        bound = f"up to {limit} s" if limit is not None else "no timeout(1) on PATH: unbounded"
        say(f"RETRY: re-running {len(nodes)} failed test(s) once ({bound})")
    run(_shell_line(argv, limit), Path(record.directory), retry_env(record, base, out))
    outcomes: "dict[str, str]" = {}
    for retried in read_records(out):
        outcomes.update(retried.outcomes)
    return outcomes


def _excluded(goals: "list[str]") -> "str | None":
    for goal in goals:
        if goal in NOT_RETRIED:
            return NOT_RETRIED[goal]
    return None


def retry(
    records: "list[Record]",
    run: Run,
    *,
    base: "dict[str, str]",
    goals: "list[str]",
    before: "Before | None" = None,
    say: "Say | None" = None,
) -> "Verdict | None":
    """Re-run the failed tests of a red lane's *records* once and return the verdict.

    None when the lane ran no pytest (no record): the gate says nothing then. *base* is the
    gate's lane environment, *goals* the lane's make goals. *before* runs once ahead of the
    first re-run (the bed reap) and may refuse it. *run* executes one shell line; its exit
    status is ignored, since each test's outcome comes from the retry's own record. An
    interrupt propagates to the gate, which ends the retry there.
    """
    if not records:
        return None
    started = time.monotonic()
    verdict = Verdict()
    for record in records:
        verdict.failed.extend(n for n in record.failed if n not in verdict.failed)
        verdict.collect_errors.extend(record.collect_errors)
    unfinished = any(not r.finished for r in records)
    if len(verdict.failed) > CAP:
        verdict.not_retried = f"more than {CAP} failed tests is not a flake"
    elif not verdict.failed:
        verdict.not_retried = (
            "no failed test recorded: a pytest run did not finish (killed or timed out)"
            if unfinished
            else "no test failed: the lane failed outside its tests"
        )
    else:
        verdict.not_retried = _excluded(goals)
    if verdict.not_retried is None and before is not None:
        verdict.not_retried = before()
    if verdict.not_retried is not None:
        return verdict
    results: "dict[str, list[str | None]]" = {}
    # a straggler still writing its record must not turn an interrupt into an OSError
    with tempfile.TemporaryDirectory(prefix="gate-retry-", ignore_cleanup_errors=True) as tmp:
        for record in records:  # each run's failures under that run's own invocation
            if not record.failed:
                continue
            outcomes = _retry_record(record, record.failed, run, base, Path(tmp), say)
            for node in record.failed:
                results.setdefault(node, []).append(outcomes.get(node))
    for node in verdict.failed:  # failed again in any run: reproduced; passed in every run: flaky
        seen = results.get(node, [None])
        if "failed" in seen:
            verdict.reproduced.append(node)
        elif all(outcome == "passed" for outcome in seen):
            verdict.flaky.append(node)
        else:
            verdict.inconclusive.append(node)
    verdict.elapsed_s = int(time.monotonic() - started)
    return verdict
