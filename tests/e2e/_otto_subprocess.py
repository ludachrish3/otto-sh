"""Shared subprocess harness for CLI e2e tests.

Provides :func:`run_otto`, which launches the ``otto`` binary as a subprocess
with subprocess-coverage wiring (while the test process measures) and a
controlled environment, and the two env
builders behind it — :func:`coverage_subprocess_env` (the subprocess-coverage
dance alone, for plain-python child processes) and
:func:`otto_subprocess_env` (that plus the otto keys, for anything that spawns
the ``otto`` binary through its own machinery, e.g. a PTY driver).

This module is the ONE home of the ``COVERAGE_PROCESS_START`` env dance (gate
G8): every local copy that ever existed drifted, and every one of them dropped
the ``-p no:tach`` scar key first (issue #193). Import from here — the leading
underscore prevents pytest from collecting this as a test module.
"""

import atexit
import functools
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from otto import layout
from otto.config.completion_cache import HOST_SUMMARY_DEADLINE_ENV_VAR
from otto.config.project import Project
from otto.docker.build import build_staging_key
from otto.docker.compose import project_staging_keys
from otto.utils import ottopath_entries
from tests._ambient_env import ambient
from tests._fixtures.paths import CHECKOUT_ROOT, OTTO_BIN

#: The completion host deadline every otto child gets. A cold enumeration under a
#: slow coverage tracer (3.14's ``sysmon`` core: a 30 s+ seed) misses the 2 s
#: default, and these tests are about what completion offers, not about the
#: deadline (#744). A test that probes the deadline overrides it via ``extra_env``.
_CHILD_HOST_SUMMARY_DEADLINE = "60"

PROJECT1 = CHECKOUT_ROOT / "tests" / "project1"
PROJECT2 = CHECKOUT_ROOT / "tests" / "project2"
PROJECT5 = CHECKOUT_ROOT / "tests" / "project5"
PROJECT_CTR = CHECKOUT_ROOT / "tests" / "project_ctr"
PROJECT_E2E = CHECKOUT_ROOT / "tests" / "project_e2e"
COVERAGERC = CHECKOUT_ROOT / ".coveragerc"
COVERAGE_BOOTSTRAP = CHECKOUT_ROOT / "tests" / "_coverage_bootstrap"

SHARED_BED_CLEANUP = ("run", "cleanup", "--no-reset-impairments", "--no-remove-tunnels")
"""The ``otto run cleanup`` argv a bed test runs: every step but the two lab-wide ones.

Cleanup's impairment reset and tunnel reap act on the whole lab, whoever owns
what they take down, and other xdist groups use the bed at the same time: an
unscoped cleanup reaped the tunnels ``test_tunnel_e2e.py`` was asserting on
(#1735). ``tests/unit/test_bed_oracle_honesty.py`` refuses a bed test's
``run cleanup`` argv without both opt-outs; a dry run (``-n``) reaps nothing."""


def _refuse_shared_staging_cleanup(words: "list[str]", env: "dict[str, str]") -> None:
    """Refuse a ``run cleanup`` that would remove docker staging another test may be using.

    Cleanup removes its projects' docker staging trees on every docker parent.
    Their names end in ``OTTO_COMPOSE_SUFFIX``, or in the user's name without
    it, and the docker tests of another xdist group stage under the user's
    name: a cleanup under that name removed a build context while docker was
    reading it (#971).

    *words* is the whole argv and *env* the child's own environment, so a
    project that reaches the child through ``extra_env`` counts too. The verb
    and the dry-run flag are matched as whole words: a spelling such as
    ``-tn`` or ``run -- cleanup`` is not understood.

    Raises:
        ValueError: *words* cleans a project that has docker staging, under the
            name the docker tests use.
    """
    verb = list(SHARED_BED_CLEANUP[:2])
    if not any(words[i : i + 2] == verb for i in range(len(words) - 1)):
        return
    if {"-n", "--dry-run"} & set(words):
        return
    suffix = env.get("OTTO_COMPOSE_SUFFIX")
    projects = [Project(root=Path(root)) for root in ottopath_entries(env.get("OTTOPATH", ""))]
    staged = [
        project.name
        for project in projects
        if project_staging_keys(project, "unix")
        and build_staging_key(project.name, suffix) == build_staging_key(project.name)
    ]
    if staged:
        raise ValueError(
            f"`otto {' '.join(words)}` removes the docker staging that the docker tests share "
            f"for {staged}: pass extra_env={{'OTTO_COMPOSE_SUFFIX': <this test's own name>}}"
        )


PREPARATION_TIMEOUT = 600
"""Seconds a fixture gives one otto child that PREPARES a test: a product build,
an image build, an inner suite run, an installer filling a cold cache.

pytest-timeout times a test's body only (``timeout_func_only``), so setup has
no limit of its own; this is it, and a child that passes it ends as a
``TimeoutExpired`` naming the command and what it printed. Above the per-test
180 s on purpose, so it is only meaningful in a fixture: in a body the test's
own timeout always fires first."""


def _ctracer_importable() -> bool:
    """Whether coverage's compiled ``CTracer`` imports in this interpreter.

    The import itself, not a module lookup: a found ``coverage.tracer`` that
    cannot load (or a venv with no ``coverage`` at all) is no tracer.
    """
    try:
        from coverage.tracer import CTracer  # noqa: F401
    except ImportError:
        return False
    return True


def _coverage_core_env(
    version: tuple = sys.version_info, has_ctracer: bool | None = None
) -> dict[str, str]:
    """The coverage core every child gets: ``ctrace`` on 3.14+ with a compiled tracer.

    3.14's default ``sysmon`` core makes one ``otto --help`` child ~3x slower
    than the C tracer (24.6 s vs 8.1 s, #744), enough to blow the pty banner
    wait. Forcing ``ctrace`` where coverage ships no compiled tracer (a new
    interpreter before its wheel exists) exits every child 1, so that case
    keeps coverage's own default. *has_ctracer* None runs
    :func:`_ctracer_importable`; tests inject it, along with *version*.
    """
    if has_ctracer is None:
        has_ctracer = _ctracer_importable()
    if tuple(version[:2]) >= (3, 14) and has_ctracer:
        return {"COVERAGE_CORE": "ctrace"}
    return {}


def _measuring() -> bool:
    """Whether this process is recording coverage now, so its children should too.

    pytest-cov starts coverage in the process that runs the tests (each xdist
    worker, or the session under ``-n0``) and ``--no-cov`` never starts it.
    :meth:`coverage.Coverage.current` is the latest instance started and not
    yet stopped. It errs towards measuring: coverage drops an instance only
    when it is the latest, and an xdist worker under pytest-cov starts two and
    stops one, so a worker stays "measuring" after its finish. Its children's
    fragments are then still folded, by the controller's combine after the
    workers exit. A venv with no ``coverage`` measures nothing.
    """
    try:
        from coverage import Coverage
    except ImportError:
        return False
    return Coverage.current() is not None


def coverage_subprocess_env(
    *,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """The subprocess-coverage env dance, and nothing else.

    ``PATH``/``HOME`` passthrough plus ``COVERAGE_PROCESS_START`` and the
    ``sitecustomize`` bootstrap on ``PYTHONPATH`` — enough for any plain
    ``python`` child process to fold its lines into the combined report.
    Use :func:`otto_subprocess_env` for children that run ``otto`` itself.

    ``COVERAGE_PROCESS_START`` ONLY WHILE THIS PROCESS MEASURES
    (:func:`_measuring`). Under ``--no-cov`` (``make coverage-bed``, ``make
    quick``, the uninstrumented nox legs) a child that started coverage wrote
    a ``.coverage.<host>.<pid>.<rand>`` fragment into ``reports/coverage/``
    that no combine ever read: about a thousand per bed gate, over a gigabyte,
    left in the worktree run after run until the dev VM's disk filled (#1689).
    It also paid the tracer's cost for nothing. Without the variable the
    bootstrap's ``coverage.process_startup()`` is a no-op. A measured run
    combines its children's fragments at session end, which removes them.

    ``PYTHONPYCACHEPREFIX`` IS A PASSTHROUGH, for the same reason ``PATH`` and
    ``HOME`` are: this env is built from scratch, so a variable not named here
    does not reach the child. ``tests/conftest.py`` exports that prefix for the
    whole session precisely so no test process writes ``__pycache__`` into the
    editable ``src/otto`` tree — a directory created there bumps its mtime, and
    CPython's ``FileFinder`` then re-lists it in every other process importing
    from ``src/otto``, moving the import-budget child's audited I/O counters by
    one (#321, #343, #360, #361). These children import otto, so dropping the
    prefix here put the writes straight back: measured, one ``-n 4`` run of
    ``tests/unit/host`` against a cold tree created six of them. Absent when
    nothing set one (a bare ``python -m pytest`` outside this conftest, or a
    direct call), which leaves the child's default behaviour untouched.

    ``PYTEST_DEBUG_TEMPROOT`` passes through for the same reason. The root
    conftest points it at a per-process directory, so a pytest session the
    child runs (``otto test`` runs one in-process) numbers its basetemp
    there. Without it, the child's session-finish cleanup could delete a
    finished session's whole temp tree under ``/tmp/pytest-of-<user>``
    inside its test's budget (#814).

    ``COVERAGE_CORE=ctrace`` on 3.14 and later (:func:`_coverage_core_env`):
    ``sysmon`` is ~3x slower per start-up. Test-only; ``.coveragerc`` stays
    core-agnostic. *extra_env* merges last, so a test probing the core overrides.
    """
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "PYTHONPATH": os.pathsep.join(
            [str(COVERAGE_BOOTSTRAP), os.environ.get("PYTHONPATH", "")]
        ).rstrip(os.pathsep),
    }
    if _measuring():
        env["COVERAGE_PROCESS_START"] = str(COVERAGERC)
    for var in ("PYTHONPYCACHEPREFIX", "PYTEST_DEBUG_TEMPROOT"):
        value = os.environ.get(var)
        if value:
            env[var] = value
    env.update(_coverage_core_env())
    if extra_env:
        env.update(extra_env)
    return env


@functools.cache
def _fallback_otto_home() -> Path:
    """One isolated ``OTTO_HOME`` per test process, for callers with no xdir.

    Created lazily (and cached) so importing this module allocates nothing.
    Shared within a process (one dir per xdist worker) rather than fresh per
    call: the workspace key inside it already separates project-root sets, and a
    fresh home per call would make every child permanently cold, masking
    warm-path regressions the same way pointing at the real ``~/.otto``
    masked cold ones. Removed at interpreter exit — without that, one
    scratch home per worker per session would accumulate in /tmp forever:
    the exact unbounded growth pinning OTTO_HOME exists to stop, relocated.
    """
    path = tempfile.mkdtemp(prefix="otto-e2e-home-")
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return Path(path)


_INSTALLER_INDEX_VARS = (
    "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
    "UV_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
    "UV_DEFAULT_INDEX",
    "UV_INDEX",
    "PIP_FIND_LINKS",
    "UV_FIND_LINKS",
    "UV_CONFIG_FILE",
)


def _isolate_installer_config(env: dict[str, str]) -> None:
    """Cut *env* off from every installer index source but the command line.

    The env fixture's version (``0.1.0+otto.fixture``) is one PyPI cannot
    serve, but a private index in user, global or site installer config could.
    So the config files are switched off (``PIP_CONFIG_FILE=/dev/null``,
    ``UV_NO_CONFIG=1``) and the index overrides dropped, leaving
    ``--find-links`` as the only way a resolver can find the fixture.

    The drop list exists even though the env is built from scratch: it is
    defence in depth for when ``extra_env`` or a future change copies the
    ambient environment.
    """
    env["PIP_CONFIG_FILE"] = os.devnull
    env["UV_NO_CONFIG"] = "1"
    for var in _INSTALLER_INDEX_VARS:
        env.pop(var, None)


def otto_subprocess_env(
    *,
    xdir: Path | None = None,
    roots: Path | None = PROJECT_E2E,
    term: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build the controlled environment for an ``otto`` child process.

    The coverage dance plus the otto keys: ``OTTOPATH`` (omitted when
    *roots* is None), ``OTTO_XDIR`` (omitted when *xdir* is None), ``TERM``
    (omitted when *term* is None — PTY drivers need one), ``OTTO_HOME`` (see
    below), and the #193 scar:

    the child's in-process pytest sessions must never load tach's pytest11
    plugin — its Rust extension sets a C-level Ctrl-C handler at import and
    panics (``MultipleHandlers``) when ``otto test`` runs consecutive sessions
    in one process. The dev venv can carry tach (lint group), so block it here
    rather than trust the env.

    ``OTTO_HOME``: every child gets a PRIVATE user-level home. The completion
    caches live in the workspace home — ``~/.otto`` without this — so an
    unpinned child reads the developer's real cache state (making test
    outcomes depend on what ran on the machine before) and writes fixture
    corpora back into it on every invocation. Beside the xdir when there is
    one (``<xdir>/otto-home`` — per-test, so a test's second run is
    legitimately WARM), a per-process scratch home otherwise. *extra_env*
    merges last, so tests probing home resolution itself still override.

    ``OTTO_INIT_TIMEOUT`` passes through when set, so a slow machine's raised
    readiness deadline reaches the otto under test, not only the test process.

    ``OTTO_COMPLETION_HOST_TIMEOUT`` is pinned generous
    (:data:`_CHILD_HOST_SUMMARY_DEADLINE`): setting it around ``pytest`` would
    not reach the child, whose environment is built from scratch here.

    Installer config is isolated (:func:`_isolate_installer_config`), so a
    ``pip``/``uv`` the child spawns resolves from ``--find-links`` alone.
    """
    env = coverage_subprocess_env()
    env["PYTEST_ADDOPTS"] = "-p no:tach"
    env["OTTO_HOME"] = str(xdir / "otto-home" if xdir is not None else _fallback_otto_home())
    if roots is not None:
        env["OTTOPATH"] = str(roots)
    if xdir is not None:
        env["OTTO_XDIR"] = str(xdir)
    if term is not None:
        env["TERM"] = term
    init_timeout = ambient("OTTO_INIT_TIMEOUT")
    if init_timeout:
        env["OTTO_INIT_TIMEOUT"] = init_timeout
    env[HOST_SUMMARY_DEADLINE_ENV_VAR] = _CHILD_HOST_SUMMARY_DEADLINE
    _isolate_installer_config(env)
    if extra_env:
        env.update(extra_env)
    return env


def run_otto(
    argv: list[str],
    *,
    xdir: Path | None = None,
    roots: Path | None = PROJECT_E2E,
    lab: str | None = None,
    extra_argv_prefix: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
    cwd: Path | None = None,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Run ``otto ARGV`` as a subprocess and return the result.

    While the test process measures coverage, it is wired via
    ``COVERAGE_PROCESS_START`` so that subprocess runs are folded into the
    combined coverage report (:func:`coverage_subprocess_env`).

    Parameters
    ----------
    argv:
        Arguments to pass after the ``otto`` binary (and after any ``--lab``
        flag if *lab* is given).
    xdir:
        Path to an existing directory for otto's ``--xdir`` output.  When
        ``None`` the ``OTTO_XDIR`` variable is omitted.
    roots:
        Path to the project root passed as ``OTTOPATH``.  Defaults to
        the dedicated e2e fixture project :data:`PROJECT_E2E`; ``None`` omits the
        variable entirely.
    lab:
        Lab token prepended as ``--lab <lab>`` before *argv*.  When ``None``
        no ``--lab`` flag is inserted.
    extra_argv_prefix:
        Root-level flags inserted between ``otto`` and any ``--lab`` token
        (e.g. ``["-R"]`` to bypass the reservation gate).
    extra_env:
        Additional environment variables merged *last* (overriding defaults).
    cwd:
        Working directory for the child (default: the project root).
    timeout:
        Subprocess timeout in seconds (default 60).

    Stdin is ``/dev/null``. No caller feeds the child input, and an inherited
    terminal on stdin (pytest run with ``-n 0`` from a shell) would make the
    child's width depend on how pytest was launched: the CLI sizes its output
    from a terminal on stdin when stdout is not one.

    Returns
    -------
    subprocess.CompletedProcess[str]
        The completed process result (``check=False``).
    """
    cmd: list[str] = [str(OTTO_BIN)]
    if extra_argv_prefix:
        cmd += extra_argv_prefix
    if lab:
        cmd += ["--lab", lab]
    cmd += argv
    env = otto_subprocess_env(xdir=xdir, roots=roots, extra_env=extra_env)
    _refuse_shared_staging_cleanup(cmd[1:], env)

    return subprocess.run(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=str(cwd if cwd is not None else CHECKOUT_ROOT),
        timeout=timeout,
        check=False,
    )


# ---------------------------------------------------------------------------
# Output-directory assertions
# ---------------------------------------------------------------------------
#
# otto writes each real invocation's output dir as
# ``<xdir>/<command>/<timestamp>_<subcommand>/`` (see
# ``otto.logger.management.create_output_dir``; the command's directory comes
# from ``otto.layout.command_output_dir`` on both sides).  The e2e policy is that a
# command creates such a dir only when it does real work on a host — help /
# discovery / schema and the no-remote commands (cov, reservation) must not.
# These helpers let every e2e test assert the presence or absence of that dir.
#
# A run is recognised by ``otto.layout.is_run_dir`` (otto's run name AND its
# ``.otto-run`` marker), so no command list is kept here: a test's scratch dirs
# in the xdir (e.g. ``back/`` / ``dest/`` in transfer tests), even one holding a
# timestamp-named child, can never register, and a run of any command does.


def output_dirs(xdir: Path, command: str | None = None) -> list[Path]:
    """Return the per-invocation output dirs otto created under *xdir*.

    With *command* given, only that command's dirs; otherwise every command's.
    """
    from otto.utils import is_real_dir

    if command is not None:
        roots = [layout.command_output_dir(xdir, command)]
    else:
        roots = sorted(p for p in xdir.iterdir() if is_real_dir(p)) if xdir.is_dir() else []
    found: list[Path] = []
    for root in roots:
        if is_real_dir(root):
            found.extend(p for p in root.iterdir() if layout.is_run_dir(p))
    return found


def login_run_dirs(xdir: Path) -> list[Path]:
    """The run dirs ``otto host <id> login`` created under *xdir*, oldest first.

    A login's run is filed under the ``host`` command with a name ending
    ``_login`` (:func:`otto.layout.run_output_dir`), whichever form ran it.
    """
    return sorted(run for run in output_dirs(xdir, "host") if run.name.endswith("_login"))


def assert_no_output_dir(xdir: Path) -> None:
    """Assert otto created NO per-invocation output dir under *xdir*.

    Use for help / discovery / schema and the no-remote commands (cov,
    reservation) — anything purely informational or that never touches a host.
    """
    found = output_dirs(xdir)
    assert not found, f"expected no output dir under {xdir}, found: {found}"


def assert_output_dir(xdir: Path, command: str) -> Path:
    """Assert otto created at least one *command* output dir under *xdir*.

    Returns the most recently created one (timestamped names sort lexically).
    Use for commands that do real work on a host (run/test suites, host verbs,
    monitor, docker).
    """
    found = output_dirs(xdir, command)
    assert found, f"expected a {command!r} output dir under {xdir}, found none"
    return max(found)


def verbose_log_text(xdir: Path) -> str:
    """What every run under *xdir* has logged so far, a command's runs oldest first.

    Safe beside a live otto: only a run's own ``verbose.log`` is opened. The
    xdir also holds otto's home, where a running otto publishes by rename, and
    a walk of the whole tree can meet a directory that is gone by the time it
    is entered.
    """
    logs = (run / "verbose.log" for run in sorted(output_dirs(xdir)))
    return "\n".join(log.read_text(errors="replace") for log in logs if log.is_file())


def junit_files(xdir: Path) -> list[Path]:
    """The ``junit*.xml`` files of the latest ``otto test`` run under *xdir*; empty if none ran."""
    runs = output_dirs(xdir, "test")
    return sorted(max(runs).glob("junit*.xml")) if runs else []


def failure_report(
    result: subprocess.CompletedProcess[str], xdir: Path, *, tail: int = 3000
) -> str:
    """Explain a failed ``otto`` run: its own failed and errored tests first, then its output.

    The output tail of a ``--cov`` run is coverage collection, so the reason a
    suite failed (a setup error naming the fix, say) sits earlier and is cut
    off; the run's junit keeps it whatever followed.
    """
    junits = junit_files(xdir)
    problems = [
        f"{case.get('classname')}::{case.get('name')} {outcome.tag}: {outcome.get('message')}"
        for junit in junits
        # Trusted: written by the otto run under test.
        for case in ET.parse(junit).getroot().iter("testcase")  # noqa: S314
        for outcome in case
        if outcome.tag in ("failure", "error")
    ]
    if problems:
        listed = "\n".join(problems)
    elif junits:
        listed = "(its junit lists none)"
    else:
        listed = "(it wrote no junit: it stopped before any test ran)"
    return (
        f"otto exited {result.returncode}; its failed and errored tests:\n{listed}\n"
        f"STDOUT (tail):\n{result.stdout[-tail:]}\nSTDERR (tail):\n{result.stderr[-2000:]}"
    )
