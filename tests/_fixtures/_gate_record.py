"""The invocation record `make gate-tip` reads to retry a red lane's failed tests once.

A pytest run whose LAUNCH environment holds ``OTTO_GATE_RECORD=<dir>`` writes one JSON
record into that directory: how it was started (the interpreter argv, the arguments, the
positional paths, the invocation directory, how its environment differs from the gate's)
and every test's outcome. ``scripts/gate_retry.py`` reads the records of a red lane,
re-runs the failed node ids once the same way, and reads the retry's own record to tell
a flake (passed on the retry) from a reproduced failure. Nothing else reads it.

Only `make gate-tip` sets the variable, on one lane's run, to a temporary directory it
deletes after the lane; without it this module does nothing. The variable is an
``OTTO_*`` name on purpose and is NOT declared in ``tests/_ambient_env.py``: the root
conftest strips it before any test runs, so a pytest session a test starts never inherits
it and never writes a record of its own. That is why the launch environment is captured
by :func:`capture_launch_env` at the very top of ``tests/conftest.py``, before the strip
and before any other change the conftest makes to ``os.environ``: the record replays the
environment the lane gave pytest, not the one the suite later runs under. One process
writes at most one record (:func:`register` consumes the request), so a second
``pytest_configure`` in the same process (an in-process pytester session) writes none.

The environment is recorded as a difference from the directory's ``baseline.json``, which
the gate writes: its lane environment's keys, each with a sha256 of the value. Only a
variable the run added or changed is written out, with its value, so the gate's own
secrets never reach the record.

Written by the xdist controller only (or the lone process under ``-n0``): the controller
sees every worker's reports through ``pytest_runtest_logreport``. The record is written
at configure, rewritten at each new failure (so a run the lane's timeout kills still
names what failed) and at session finish. tests/unit/scripts/test_gate_retry.py pins the
names below equal to ``scripts/gate_retry.py``'s.
"""

import contextlib
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

RECORD_ENV = "OTTO_GATE_RECORD"
FORMAT = 1
BASELINE = "baseline.json"
RECORD_PREFIX = "pytest-"
_PYTEST_OWN = frozenset({"PYTEST_VERSION", "PYTEST_CURRENT_TEST"})
"""Variables pytest sets in its own process before this module looks: never recorded."""

_state: "dict[str, object]" = {"launch_env": None, "consumed": False}
"""The launch environment once captured, and whether a record was already requested."""


def capture_launch_env(environ: "os._Environ[str] | dict[str, str]") -> None:
    """Remember the environment pytest was launched with (the first call wins)."""
    if _state["launch_env"] is None:
        _state["launch_env"] = dict(environ)


def launch_env() -> "dict[str, str]":
    """Return the captured launch environment (empty when none was captured)."""
    env = _state["launch_env"]
    return dict(env) if isinstance(env, dict) else {}


def strip_group_suffix(nodeid: str) -> str:
    """Return *nodeid* without the ``@<group>`` suffix xdist's loadgroup appends.

    ``--dist loadgroup`` renames a test marked ``xdist_group("g")`` to ``<nodeid>@g``, a
    name pytest cannot select. A test name holds no ``@``; a parameter id may, but sits
    inside the brackets, so an ``@`` whose remainder still holds a ``]`` is the id's own.
    """
    last = nodeid.rsplit("::", 1)[-1]
    at = last.rfind("@")
    if at < 0 or "]" in last[at:]:
        return nodeid
    return nodeid[: len(nodeid) - len(last) + at]


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()


def env_difference(
    env: "dict[str, str]", baseline: "dict[str, str]"
) -> "tuple[dict[str, str], list[str]]":
    """Return (what *env* sets that *baseline* lacks or digests otherwise, what it unsets)."""
    changed = {
        k: v
        for k, v in env.items()
        if k != RECORD_ENV and k not in _PYTEST_OWN and baseline.get(k) != _digest(v)
    }
    unset = sorted(k for k in baseline if k not in env and k != RECORD_ENV)
    return changed, unset


def _interpreter_argv(args: "list[str]") -> "list[str]":
    """Return the argv that started this pytest, minus its arguments.

    ``sys.orig_argv`` holds the interpreter, its flags, the script (``…/bin/pytest``) or
    ``-m pytest``, then pytest's arguments; ``sys.argv[1:]`` are those arguments when
    pytest parsed the command line. A session started by ``pytest.main(...)`` parsed
    something else, so it is replayed as ``<python> -m pytest``.
    """
    orig = list(getattr(sys, "orig_argv", []) or [])
    tail = orig[len(orig) - len(args) :] if args else []
    if orig and sys.argv[1:] == args and len(orig) > len(args) and tail == args:
        prefix = orig[: len(orig) - len(args)]
        prefix[0] = sys.executable or prefix[0]
        # absolute, never resolved: a venv's python is a symlink, and resolving it leaves the venv
        return [str(Path(p).absolute()) if Path(p).is_file() else p for p in prefix]
    return [sys.executable, "-m", "pytest"]


class GateRecord:
    """The plugin: gathers the run's outcomes and writes the record."""

    def __init__(self, config, directory: Path, env: "dict[str, str]") -> None:  # type: ignore[no-untyped-def]
        args = [str(a) for a in config.invocation_params.args]
        positional = getattr(config.option, "file_or_dir", None) or []
        try:
            baseline = json.loads((directory / BASELINE).read_text())
        except (OSError, ValueError):
            baseline = {}
        changed, unset = env_difference(env, baseline if isinstance(baseline, dict) else {})
        fd, name = tempfile.mkstemp(prefix=RECORD_PREFIX, suffix=".json", dir=directory)
        os.close(fd)
        self.path = Path(name)
        self.outcomes: "dict[str, str]" = {}
        self.collect_errors: "list[str]" = []
        self.record: "dict[str, object]" = {
            "format": FORMAT,
            "started_ns": time.time_ns(),
            "pid": os.getpid(),
            "prefix": _interpreter_argv(args),
            "args": args,
            "positional": [str(p) for p in positional],
            "dir": str(config.invocation_params.dir),
            "rootdir": str(config.rootpath),
            "env_set": changed,
            "env_unset": unset,
            "finished": False,
            "outcomes": {},
            "collect_errors": [],
        }
        self._write()

    def _write(self) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(self.record, handle, sort_keys=True)
        tmp.replace(self.path)

    def _flush(self, **fields: object) -> None:
        self.record.update(fields)
        # the gate's directory went away: a report, never the run's verdict
        with contextlib.suppress(OSError):
            self._write()

    def pytest_runtest_logreport(self, report) -> None:  # type: ignore[no-untyped-def]
        nodeid = strip_group_suffix(report.nodeid)
        seen = self.outcomes.get(nodeid)
        if report.failed:
            self.outcomes[nodeid] = "failed"
            if seen != "failed":
                failed = {n: o for n, o in self.outcomes.items() if o == "failed"}
                self._flush(outcomes=failed)
        elif seen == "failed":
            return
        elif report.when == "call" and report.passed:
            self.outcomes[nodeid] = "passed"
        elif report.skipped and seen is None:
            self.outcomes[nodeid] = "skipped"

    def pytest_collectreport(self, report) -> None:  # type: ignore[no-untyped-def]
        if report.failed:
            self.collect_errors.append(report.nodeid)
            self._flush(collect_errors=self.collect_errors)

    def pytest_sessionfinish(self, session, exitstatus) -> None:  # type: ignore[no-untyped-def]
        self._flush(
            finished=True,
            exitstatus=int(exitstatus),
            outcomes=self.outcomes,
            collect_errors=self.collect_errors,
        )


def register(config) -> None:  # type: ignore[no-untyped-def]
    """Register the record plugin when the gate asked for one: the controller, once."""
    if _state["consumed"] or hasattr(config, "workerinput"):
        return
    env = launch_env()
    directory = env.get(RECORD_ENV)
    if not directory or not Path(directory).is_dir():
        return
    _state["consumed"] = True
    try:
        plugin = GateRecord(config, Path(directory), env)
    except OSError:
        return
    config.pluginmanager.register(plugin, name="otto-gate-record")
