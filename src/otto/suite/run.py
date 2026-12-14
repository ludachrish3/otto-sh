"""Test-run engine as a library call — ``run_tests`` without a Typer context.

This module holds the pytest-driving core behind ``otto test``: the
run-options record, the inner pytest session, the stability report, and the
:func:`prepare_run` preflight plus the coverage post-run hook. :func:`run_tests`
runs tests by name and/or marker as a plain library call —
``run_tests(names=["TestDevice"], output_dir=...)`` — returning a
:class:`SuiteRunResult` instead of raising ``typer.Exit``.

The CLI (``otto.cli.test``) keeps a thin adapter over :func:`run_tests` and
imports it at call time.

Import-weight note: this module never imports ``typer`` (nor ``pytest``) at
module load — the typer/pytest-touching pieces (the inner session's plugins, the
coverage helpers) are imported lazily inside the functions that need them, so
``import otto.suite.run`` stays cheap for library callers.
"""

import contextlib
import dataclasses
import os
import secrets
import sys
import threading
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..errors import OttoError
from ..utils import Status

if TYPE_CHECKING:
    from ..config.collected_tests import Classification, FileRecord, ProjectTable
    from ..config.project import Project
    from ..config.scope import Participation
    from ..coverage.reports import CleanReport
    from ..registry import RegistrationRefused
    from ..run_context import OttoContext
    from .layout import ArtifactLayout
    from .plugin import SelectedTest, StabilityCollector

import logging

from typing_extensions import final

logger = logging.getLogger(__name__)

RUN_OPTIONS_KEY = "otto_test_run_options"


class NoTestsMatchedError(OttoError, ValueError):
    """A test-name / ``-m`` selection resolved to nothing to run.

    Raised by :func:`run_tests` when no project's session had a test to run — no
    projects configured, no project carrying the marker, named tests the marker
    expression excludes, or no test universe to search at all. It is
    distinct from
    :class:`otto.suite.selection.UnknownSelectionError` (a genuinely unknown
    name against a real universe, carrying did-you-mean suggestions).

    Subclasses ``ValueError`` so it stays catchable as one, but the CLI adapter
    catches *this* specifically — a broad ``except ValueError`` would misreport
    an unrelated pipeline ``ValueError`` as "No tests matched the selection."

    :attr:`not_searched` holds one line per project that does not take part in
    the run (switched off, out of lab scope, host-starved), each already
    appended to the message, one per line, so a selection scoping emptied names
    every project it left out and why.
    """

    not_searched: "tuple[str, ...]" = ()
    """One line per project left out, already appended to the message; set by ``_no_tests``."""


class PytestPluginsError(OttoError, ValueError):
    """A project's ``pytest_plugins`` names a plugin that is not installed, or fails to load.

    A plugin that is not installed is found before any pytest session
    starts, by a run, a listing or a refresh of the test-names cache alike,
    so a run of several projects never stops partway for it: the message has
    one line per such entry, in every project the call searches. A plugin
    that is installed but raises as its session imports it (or a package
    above it does) ends that session: the message names it, and the
    original exception is its ``__cause__``. Each line names the project,
    its settings file and the entry.
    """


def _lexical_path(path: Path) -> Path:
    """*path* made absolute and normalised without touching the filesystem."""
    # absolute(), not resolve(): resolve() reads symlinks; normpath folds ".."
    # without them.
    return Path(os.path.normpath(Path(path).expanduser().absolute()))


@final
@dataclasses.dataclass(frozen=True, kw_only=True)
class RunOptions:
    """Shared test-run options: markers/iterations/stability/coverage/monitor.

    The ``otto test`` callback constructs one of these from its CLI flags and
    stores it in Typer ``ctx.meta[RUN_OPTIONS_KEY]``; library callers pass one
    directly to :func:`run_tests`. This class is the ``otto test`` options: the
    CLI constructs it from parsed flags, and its rules (``__post_init__``) hold
    for every constructor. Which tests run is not a run option: :func:`run_tests`
    takes the names, and ``all_tests``, itself.
    """

    markers: str = ""
    random_order: bool = True
    """Shuffle test order (pytest-randomly). ``False`` unregisters the plugin
    for the session — ``--no-random`` — so order follows the source file.
    ``False`` with a ``seed`` is refused at construction."""
    seed: int | None = None
    """Fixed pytest-randomly seed (``--seed N``); ``None`` draws one. A seed
    with ``random_order=False`` is refused at construction: a seed with
    nothing to seed."""
    iterations: int = 0
    duration: int = 0
    threshold: float = 100.0
    results: str = ""
    cov: bool | None = None
    """Collect coverage after the run. ``None`` = auto: on when an instrumented
    product is detected and ``[coverage]`` is configured; see
    :func:`resolve_coverage`, which turns this into a plain bool before
    anything executes. Any coverage destination (``cov_dir``, ``cov_report``,
    ``cov_report_dir``, ``cov_tickets_json``) forces ``True``; ``False`` with
    one is refused at construction."""
    cov_dir: Path | None = None
    """The run directory whose ``layout.cov_dir(cov_dir)`` (``<cov_dir>/cov``)
    coverage stages into, which is what ``otto cov report <cov_dir>`` reads.
    Implies ``cov``."""
    overwrite_cov_dir: bool = False
    cov_clean: bool = True  # matches the --cov-clean CLI default
    cov_report: bool = False
    """Implies ``cov``."""
    cov_report_dir: Path | None = None
    """Implies ``cov_report``. Must not be or contain the staged
    ``<cov_dir>/cov``: clearing the report directory would clear the coverage
    data it reports on."""
    overwrite_cov_report_dir: bool = False
    report_title: str = "Coverage Report"
    cov_tickets_json: Path | None = None
    """Implies ``cov_report``."""
    monitor: bool = False
    """Forced ``True`` by ``monitor_output`` or ``monitor_hosts``."""
    monitor_interval: float = 5.0
    monitor_output: Path | None = None
    """Implies ``monitor``."""
    monitor_hosts: str | None = None
    """Implies ``monitor``."""

    def __post_init__(self) -> None:
        """Apply the implications and refuse the contradictions, for every constructor.

        Pure: no I/O, no project config. The CLI, a script and a test all
        construct the same class, so what a destination implies for one it
        implies for the other. ``dataclasses.replace`` re-runs this, so a
        copy cannot lose an invariant.

        Raises:
            otto.params.OptionsValidationError: ``cov=False`` with a
                coverage destination, a ``cov_report_dir`` that is or
                contains the staged ``<cov_dir>/cov``, a ``seed`` with ``random_order=False``,
                a ``threshold`` outside 0-100, a ``monitor_interval`` below
                the monitor's floor, or a ``monitor_hosts`` that is not a
                valid regex. The error class is imported inline on each
                raise branch, so valid options never import it.
        """
        if not 0 <= self.threshold <= 100:  # noqa: PLR2004 — upper bound of a percentage
            from ..params import OptionsValidationError

            raise OptionsValidationError("threshold must be between 0 and 100 percent")
        if self.cov_report_dir is not None or self.cov_tickets_json is not None:
            object.__setattr__(self, "cov_report", True)
        destination = self.cov_dir is not None or self.cov_report
        if destination:
            if self.cov is False:
                from ..params import OptionsValidationError

                raise OptionsValidationError(
                    "cov=False cannot be combined with cov_dir, cov_report, cov_report_dir "
                    "or cov_tickets_json, which all imply coverage"
                )
            object.__setattr__(self, "cov", True)
        if self.cov_dir is not None and self.cov_report_dir is not None:
            # Lexical, not Path.resolve(): construction reads no filesystem
            # content, so a symlink alias goes unnoticed (the CLI resolves its
            # paths first), but every spelling of one path (x/../x, ~/x, an
            # absolute x) is caught. A path that cannot be made absolute (an
            # unknown ~user, a deleted cwd) skips the rule: prepare_run's
            # destination checks report it.
            try:
                from .. import layout

                cov_dir = _lexical_path(layout.cov_dir(self.cov_dir))
                report = _lexical_path(self.cov_report_dir)
            except (RuntimeError, OSError):
                cov_dir = report = None
            if cov_dir is not None and report is not None and cov_dir.is_relative_to(report):
                from ..params import OptionsValidationError

                # No paths in the message: the CLI spells field names as flags
                # word by word, so a path segment named like a field would be
                # rewritten, and the user has just typed both paths.
                raise OptionsValidationError(
                    "cov_report_dir cannot be or contain cov_dir: clearing the report "
                    "would clear the coverage data it reports on"
                )
        if self.monitor_output is not None or self.monitor_hosts is not None:
            object.__setattr__(self, "monitor", True)
        from ..utils import validate_interval

        try:
            validate_interval(seconds=self.monitor_interval)
        except ValueError as exc:
            from ..params import OptionsValidationError

            raise OptionsValidationError(f"monitor_interval: {exc}") from exc
        if self.monitor_hosts:
            from ..utils import compile_host_pattern

            try:
                compile_host_pattern(self.monitor_hosts)
            except ValueError as exc:
                from ..params import OptionsValidationError

                raise OptionsValidationError(f"monitor_hosts: {exc}") from exc
        if self.seed is not None and not self.random_order:
            from ..params import OptionsValidationError

            raise OptionsValidationError(
                "seed cannot be combined with random_order=False: a seed with nothing to seed"
            )


# Shared default for run_tests(run_options=...). RunOptions is frozen (immutable),
# so a module-level singleton is safe to share across calls — and it keeps the
# call out of the parameter default (avoids the B008 mutable-default footgun).
_DEFAULT_RUN_OPTIONS = RunOptions()


@final
@dataclasses.dataclass(frozen=True)
class SuiteRunResult:
    """Outcome of a :func:`run_tests` invocation.

    ``exit_code`` is the ssh-like final code (pytest rc; in a repeated run the
    stability threshold decides it, see ``_final_exit_code``).
    ``junit_paths`` are the JUnit XML files the session wrote.
    ``stability_report`` is the ``stability_report.txt`` path when
    a stability run produced one (else ``None``); ``stability_unstable`` is True
    when any test fell below its pass-rate threshold.
    """

    exit_code: int
    junit_paths: list[Path]
    stability_report: Path | None
    stability_unstable: bool
    output_dir: Path

    @property
    def passed(self) -> bool:
        """True when the invocation succeeded (exit code 0)."""
        return self.exit_code == 0


@dataclasses.dataclass(frozen=True)
class _Selection:
    """What one session collects and selects: see :class:`otto.suite.plugin.OttoPlugin`.

    *table* is the project's table as the run read it, and *classification*
    what :func:`~otto.config.collected_tests.classify` made of it: the
    session trusts its stats for the files it does not read, and what it
    reads is merged into *table*. ``candidates`` ``None`` collects the whole
    tree; otherwise those files, and :attr:`candidate_dirs` in full. A name
    in *must_match* the session cannot find stops it before any test.
    *markers* is pytest's ``-m``: it narrows what the names select, and the
    table still records everything collected.
    """

    table: "ProjectTable | None"
    classification: "Classification"
    candidates: list[Path] | None = None
    names: list[str] = dataclasses.field(default_factory=list)
    must_match: list[str] = dataclasses.field(default_factory=list)
    markers: str = ""

    @property
    def candidate_dirs(self) -> list[Path]:
        """The directories a pruned session takes in full: they gained or lost an entry."""
        return [] if self.candidates is None else list(self.classification.candidate_dirs)


def own_markers(root: Path, sources: "dict[str, list[str]]") -> "list[str]":
    """Return the markers registered from one of the project's own files, sorted.

    *sources* maps each marker to the files that registered it
    (:attr:`otto.suite.plugin.OttoPlugin.marker_sources`). A file is the
    project's when it is under its root *root* and is not an installed
    distribution or the standard library, the line
    ``otto.config.collected_tests`` already draws for a dependency's stat: a
    virtual environment inside the project root holds pytest and its
    plugins, and their markers are not the project's. A marker registered
    both by the project and by a plugin is the project's. A plugin a
    project's own dependencies install is an installed distribution, so its
    markers are listed as shared.
    """
    from ..config.collected_tests import tracked_dependency

    def owned(file: str) -> bool:
        return Path(file).is_relative_to(root) and tracked_dependency(file)

    return sorted(name for name, files in sources.items() if any(owned(f) for f in files))


@dataclasses.dataclass(frozen=True)
class _SessionOutcome:
    """Result of one inner ``_run_pytest_session``.

    The rc, the stability verdict and report path, and the project's table as
    the session left it. Every field after those is what the session's
    ``OttoPlugin`` learned: see :class:`otto.suite.plugin.OttoPlugin` for
    each of them.
    """

    rc: int
    unstable: bool
    report: Path | None
    iteration_failures_only: bool = False
    """pytest's failure code came only from failed iterations of a repeated run
    (``OttoPlugin.iteration_failures_only``)."""
    table: "ProjectTable | None" = None
    """The table with what the session read merged in; ``None`` when its
    collection did not finish (it vouches for nothing)."""
    collection_finished: bool = False
    unmatched_names: list[str] = dataclasses.field(default_factory=list)
    selected: "list[SelectedTest]" = dataclasses.field(default_factory=list)
    records: "dict[str, FileRecord]" = dataclasses.field(default_factory=dict)
    dirs: dict[str, list[int] | None] = dataclasses.field(default_factory=dict)
    dep_stats: dict[str, list[int] | None] = dataclasses.field(default_factory=dict)
    registered_markers: list[str] = dataclasses.field(default_factory=list)
    marker_sources: dict[str, list[str]] = dataclasses.field(default_factory=dict)
    refusals: "list[RegistrationRefused]" = dataclasses.field(default_factory=list)
    stop_reason: str | None = None


ASYNCIO_LOOP_ARGS: list[str] = [
    "-o",
    "asyncio_default_test_loop_scope=session",
    "-o",
    "asyncio_default_fixture_loop_scope=session",
]
"""pytest-asyncio loop-scope defaults every ``otto test`` session runs under.

Every test and every async fixture runs on one session-wide event loop unless
it pins a narrower one. The consequences:

- A host is shared across the whole run. It connects on first use, every
  later test reuses that connection (and so its shell state), and the
  session loop's sweep closes it once, when the session ends.
- A fixture needs no ``loop_scope`` for the common case: a class-, module-
  or session-scoped async fixture runs on the session loop as it is.
- A test or class pinned with ``@pytest.mark.asyncio(loop_scope="class")``
  (or ``module``, or ``function``) gets its own loop. The hosts that loop
  opens belong to it and are closed when it ends.
- A host the session loop already owns fails fast from a narrower loop with
  a :class:`~otto.host.loop_owner.HostLoopError`. ``get_host`` returns one
  shared instance per host, so a host any unpinned test has used stays owned
  by the session loop until the run ends, and a narrower-pinned test can use
  it only if nothing unpinned has touched it yet. With random test order
  that depends on order, so narrower pins suit hosts that only the pinned
  code uses.
- An async fixture used by class-pinned tests should pin
  ``loop_scope="class"`` too: an unpinned one runs on the session loop, and
  the hosts it connects belong there. A module- or session-scoped fixture
  pinned to ``loop_scope="class"`` fails at setup with pytest-asyncio's
  ``ScopeMismatch``.

Otto's own in-process test sessions import this list rather than restating it.
"""


def _final_exit_code(rc: int, unstable: bool, iteration_failures_only: bool = False) -> int:
    """Decide the exit code of a run: the one place that says what a result means.

    In a repeated run (``--iterations``, ``--duration``) every iteration is a
    pytest report, so pytest's ``TESTS_FAILED`` says only that some iteration
    failed. When that is all that failed (*iteration_failures_only*), the
    threshold decides: ``Status.Unstable`` when a test is below it, 0 when
    none is. Any other failure (a setup or teardown error, a collection
    error, a failure outside a repeated run) keeps pytest's own code, and so
    does every other code, stable or not. Two are special. A green run
    below its threshold (iterations were skipped) is unstable too. And
    pytest's internal error is 3 as well, so it is reported as
    ``Status.Error`` and 3 means an unstable run and nothing else.
    """
    import pytest  # deferred like every pytest import here: not paid for by `otto --help`

    if rc == pytest.ExitCode.INTERNAL_ERROR:
        return Status.Error.value
    if rc == pytest.ExitCode.TESTS_FAILED and iteration_failures_only:
        rc = pytest.ExitCode.OK
    return Status.Unstable.value if (unstable and rc == 0) else int(rc)


def lab_less_context(
    *,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    output_dir: Path | None = None,
) -> "OttoContext":
    """Build (without installing) the sentinel lab-less context, carrying ``-I``/``-E``.

    Its ``Lab`` is the ``LIBRARY_LAB_NAME`` sentinel with no hosts, so no lab
    verdict exists for it and project participation falls back to the *include*
    and *exclude* switches alone. The policy carries *output_dir*, inherits the
    current variant and takes its teardown deadline from
    ``OTTO_TEARDOWN_DEADLINE``. The one place the sentinel is constructed:
    ``_session_context`` installs it, :func:`selected_tests` borrows it.
    """
    # The composition root: importing it installs the initiator that composes
    # the library context's projects on their first read (spec 2026-10-11
    # placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..labs.loader import Lab
    from ..run_context import (
        LIBRARY_LAB_NAME,
        OttoContext,
        fill_teardown_deadline,
        prepared_policy,
    )

    policy = prepared_policy(output_dir=output_dir)
    fill_teardown_deadline(policy)
    return OttoContext(
        lab=Lab(name=LIBRARY_LAB_NAME),
        policy=policy,
        include_projects=tuple(include),
        exclude_projects=tuple(exclude),
    )


@contextlib.contextmanager
def _session_context(log_dir: Path) -> "Generator[OttoContext, None, None]":
    """Guarantee an active ``OttoContext`` with an ``output_dir`` for the session(s).

    Yields that context, so the caller can stamp the run's resolved coverage
    decision on it (``ctx.cov_decision``, read as ``ctx.cov``) once
    :func:`resolve_coverage` has taken it.

    Otto's own ``ctx`` fixture (and any suite code that reaches for a host)
    calls ``get_context()``; in the CLI that context is installed by the
    command preamble, but a library caller (``bootstrap()`` →
    :func:`run_tests`) has none. (``module_dir``/``test_dir`` no longer need
    this: their :class:`~otto.suite.layout.ArtifactLayout` is built from
    *log_dir* directly, below, and handed to the session's plugins.) Two
    cases:

    - **No active context**: install a minimal lab-less one, whose policy
      (``otto.run_context.prepared_policy``) carries *log_dir* as its
      ``output_dir``, inherits the current variant and takes its teardown
      deadline from ``OTTO_TEARDOWN_DEADLINE``, for the duration of
      the session, and always restore the prior state via the
      ``set_context``/``reset_context`` binding. The sentinel ``Lab`` carries
      no hosts, so ``get_host()`` inside such a suite fails loud with its
      normal unknown-host error (plus an ``open_context`` breadcrumb keyed off
      ``LIBRARY_LAB_NAME`` — see :meth:`otto.context.OttoContext.get_host`) —
      correct for hostless library runs; suites that need lab hosts use
      ``open_context()`` (see the Cookbook's Python library page).
    - **Active context**: point its policy's ``output_dir`` at *log_dir* when
      it has none (the same assignment the CLI preamble makes; one it already
      has is left alone), and restore ``output_dir``, ``cov_decision``,
      ``collecting_coverage`` and the cleanup-warning latch afterwards — the
      run's per-session state never outlives the run on a context the
      caller owns. Its recorded flags and ``verb`` are never changed:
      :func:`run_tests` lays its *options* as a block instead.
    """
    from ..run_context import try_get_context

    active = try_get_context()
    if active is None:
        from ..run_context import reset_context, set_context

        ctx = lab_less_context(output_dir=log_dir)
        token = set_context(ctx)
        try:
            yield ctx
        finally:
            reset_context(token)
        return
    prior_output_dir, prior_cov = active.policy.output_dir, active.cov_decision
    if active.policy.output_dir is None:
        active.policy.output_dir = log_dir
    try:
        with active.coverage_collection_preserved():
            yield active
    finally:
        active.policy.output_dir, active.cov_decision = prior_output_dir, prior_cov


def _staged_cov_dir(opts: RunOptions, log_dir: Path) -> Path:
    """Return the local dir a run stages coverage into: ``<cov_dir>/cov``, else ``<log_dir>/cov``.

    The one resolver the collect and report steps of the run tail share, so
    they cannot disagree on where the counters are.
    """
    from .. import layout

    return layout.cov_dir(opts.cov_dir if opts.cov_dir is not None else log_dir)


def prepare_run(opts: RunOptions, *, dry_run: bool = False) -> None:
    """Refuse a run that cannot save its files, before any host is touched.

    The I/O preflights ``otto test`` and :func:`run_tests` share: the
    explicit ``cov_dir`` and ``cov_report_dir`` destinations are prepared
    (created, or cleared under ``overwrite_*``) and proven writable, and
    ``cov_tickets_json`` needs a ``[coverage.tickets]`` table now rather
    than a warning after the run. Under *dry_run* the destinations are
    checked but nothing is created or cleared. The default destinations
    under the run's output directory need no check: creating that
    directory was the check. A script can call this before a long run.

    :func:`run_tests` calls it twice: under *dry_run* ahead of
    :func:`resolve_coverage`, so a bad destination is refused before the
    instrumentation scan, then for real once coverage is decided, so a run
    the decision refuses (for example, no ``[coverage]`` table configured)
    never clears an ``overwrite_cov_dir``/``overwrite_cov_report_dir``
    destination. Both calls come before any host is touched.

    Raises:
        otto.coverage.config.DestinationError: a destination is not a
            directory, cannot be written, or is not empty without
            ``overwrite_*``, or the staged ``<cov_dir>/cov`` is a symlink.
        otto.params.OptionsValidationError: ``cov_tickets_json`` is set
            and no ``[coverage.tickets]`` table is configured.
    """
    if opts.cov_dir is not None or opts.cov_report_dir is not None:
        # Lazy: otto.coverage's package __init__ is the whole collection stack.
        from .. import layout
        from ..coverage.config import DestinationError, check_destination, prepare_destination

        gate = check_destination if dry_run else prepare_destination
        if opts.cov_dir is not None:
            staged = layout.cov_dir(opts.cov_dir)
            # Before either gate: a symlinked leaf aliases the run dir or a
            # sibling (the report dir), and --overwrite-cov-dir would clear
            # through it. check_destination follows symlinks.
            if staged.is_symlink():
                raise DestinationError(
                    staged, field="cov_dir", remedy_field="overwrite_cov_dir", kind="symlink"
                )
            gate(
                staged,
                overwrite=opts.overwrite_cov_dir,
                field="cov_dir",
                remedy_field="overwrite_cov_dir",
            )
        if opts.cov_report_dir is not None:
            gate(
                opts.cov_report_dir,
                overwrite=opts.overwrite_cov_report_dir,
                field="cov_report_dir",
                remedy_field="overwrite_cov_report_dir",
            )
    if opts.cov_tickets_json is not None:
        # Knowable now, unlike "the git walk matched nothing", which stays a
        # post-run warning in _post_run_coverage.
        #
        # The composition root: importing it installs the initiator that composes
        # the run's projects when no run is installed (spec 2026-10-11
        # placement-and-phases §3.12).
        from .. import bootstrap

        del bootstrap
        from ..config.coverage_settings import get_cov_config
        from ..coverage.tickets import load_ticket_spec
        from ..declared import unscoped_projects
        from ..params import OptionsValidationError

        if load_ticket_spec(get_cov_config(unscoped_projects())) is None:
            raise OptionsValidationError(
                "cov_tickets_json requires [coverage.tickets] to be configured"
            )


def resolve_coverage(opts: RunOptions, projects: "list[Project]", *, command: str) -> RunOptions:
    """Turn the tri-state ``cov`` into a decision — a copy with ``cov: bool``.

    Runs the local instrumentation scan over the coverage hosts once, before
    anything executes, so a forced-on run with nothing instrumented refuses
    here rather than after the suite. *command* names the invocation in the
    messages the decision logs.

    Forced off (``--no-cov``) short-circuits: no scan, no ``[coverage]``
    lookup, nothing at all.

    Forced on is a request that must be answerable *now*: when no project's
    ``[coverage]`` declares a target there is nothing to collect into, so this
    refuses here rather than running the whole suite and discarding the
    collection failure in ``_post_run_coverage``'s never-fail-a-successful-run
    swallow. A coverage-only configuration error (a ``[coverage].hosts``
    selector that matches nothing, or a malformed one) is likewise fatal when
    forced on — and, in auto mode, only a warning: a plain ``otto test`` asked
    for no coverage and must not die of a coverage misconfiguration.

    Raises:
        otto.config.coverage_settings.CoverageConfigError: ``cov`` is forced on and
            either no project's ``[coverage]`` declares a target or its
            ``hosts`` selector is malformed.
        otto.coverage.errors.NoCoverageHostsError: ``cov`` is forced on and the
            ``[coverage].hosts`` selector matched no host a coverage walk
            includes; it chains the ``EmptySelectionError``.
        otto.coverage.errors.CoverageNotInstrumentedError: ``cov`` is forced
            on and no product on any coverage host is instrumented.
    """
    if opts.cov is False:
        return dataclasses.replace(opts, cov=False)
    # Function-scope: otto.coverage.instrumentation pulls rich.table, and this
    # module sits on an import-budget surface a plain `otto test` must not
    # widen.
    from ..config.coverage_settings import (
        CoverageConfigError,
        get_cov_config,
        missing_cov_config_error,
    )
    from ..config.scope import EmptySelectionError
    from ..coverage.instrumentation import decide_coverage, detect_for_lab

    forced_on = opts.cov is True
    missing = None if get_cov_config(projects) else missing_cov_config_error(projects)
    if forced_on and missing is not None:
        raise CoverageConfigError(f"{command}: coverage was requested, but {missing}")

    try:
        report = detect_for_lab(projects)
    except (EmptySelectionError, CoverageConfigError) as e:
        if forced_on and isinstance(e, EmptySelectionError):
            from ..coverage.errors import NoCoverageHostsError

            # Reworded here, not at the CLI boundary: no coverage call takes the
            # membership flags the library message advises, while a user's own
            # `all_hosts` call reaching that boundary can.
            raise NoCoverageHostsError(f"{command}: {e.cli_message(walker='coverage')}") from e
        if forced_on:
            raise
        # Auto: the user asked for a test run, not for coverage. A broken
        # [coverage].hosts selector turns retrieval off with one warning
        # instead of killing the run.
        from ..config.scope import selection_message

        logger.warning(
            "%s: coverage stays off: %s",
            command,
            selection_message(e, walker="coverage") or str(e),
        )
        return dataclasses.replace(opts, cov=False)

    on = decide_coverage(opts.cov, report, cov_config_missing=missing, command=command)
    return dataclasses.replace(opts, cov=on)


def _cov_command_label(opts: RunOptions, command: str) -> str:
    """Name the invocation for :func:`resolve_coverage`'s messages.

    Names the option that turned coverage on. A destination alone sets
    ``cov`` (:meth:`RunOptions.__post_init__`), so a true ``cov`` does not
    mean ``--cov`` was passed: a destination, when one is set, is named
    first, and ``--cov`` only when none is.
    """
    destinations = [
        ("--cov-dir", opts.cov_dir is not None),
        ("--cov-report-dir", opts.cov_report_dir is not None),
        ("--cov-tickets-json", opts.cov_tickets_json is not None),
        ("--cov-report", opts.cov_report),
    ]
    flag = next((name for name, given in destinations if given), "--cov" if opts.cov else None)
    return f"{command} {flag}" if flag else command


async def _pre_run_cov_clean(projects: "list[Project]", opts: RunOptions) -> "CleanReport | None":
    """Pre-run cleanup of coverage counters on the lab's hosts, when --cov and --cov-clean.

    Called once per invocation, never once per project inside the session loop.
    The clean itself lives in :func:`otto.coverage.collect.clean_coverage`; it
    is imported lazily so this module never pulls the coverage stack at load
    time. The ``--cov``/``--cov-clean`` gate stays here. A failed reset is
    never best-effort: it raises :class:`~otto.coverage.errors.CoverageCleanError`,
    naming the host and product, which ends the run before any test runs (the
    ``pytest.exit`` wrapper around this call, in :meth:`_Sessions._before_tests`,
    carries it out).

    Returns the clean's report, ``None`` when no clean ran. It records which
    ``cov_dir`` still existed just after the reset (one the reset emptied is
    removed, and is not a loss)
    (:attr:`~otto.coverage.reports.CleanReport.present_at_reset`): the
    invocation's ``_Sessions`` keeps it (:attr:`_Sessions.pre_clean`) and
    hands it to the post-run collection, which warns for a dir that was
    there at the reset and is gone at the fetch.
    """
    if not (opts.cov and opts.cov_clean):
        return None
    from ..coverage.collect import clean_coverage
    from ..coverage.errors import CoverageCleanError

    report = await clean_coverage(projects=projects, record_presence=True)
    if not report.ok:
        raise CoverageCleanError(report)
    _log_clean_summary(report, "before the run")
    return report


def _log_clean_summary(report: "CleanReport", when: str) -> None:
    """Leave one INFO line in the run log for a clean that succeeded (*when* names which)."""
    cleared = report.cleared
    hosts = {host for host, _product in cleared}
    message = (
        f"coverage counters cleared {when} on {len(cleared)} product(s) across {len(hosts)} host(s)"
    )
    if report.not_run:
        message += f"; {len(report.not_run)} not run (dry run)"
    logger.info(message)


def _post_run_coverage_beside(
    in_flight: BaseException | None,
    projects: "list[Project]",
    taking_part: "list[tuple[_ProjectRun, _SessionOutcome]]",
    log_dir: Path,
    opts: RunOptions,
    pre_clean: "CleanReport | None",
) -> None:
    """Collect the coverage of the tests that ran, never hiding the error that ended the run.

    With *in_flight* set (a later project refused a registration, say), a
    coverage failure is logged, naming the projects whose tests ran, and the
    original error goes on propagating. With nothing in flight it raises.
    """
    from ..lifecycle import run_command

    try:
        run_command(_post_run_coverage(projects, log_dir, opts, pre_clean))
    except Exception:
        if in_flight is None:
            raise
        ran = ", ".join(run.project.name for run, _ in taking_part)
        logger.exception("coverage collection for %s failed after the run already failed", ran)


async def _post_run_coverage(
    projects: "list[Project]", log_dir: Path, opts: RunOptions, pre_clean: "CleanReport | None"
) -> None:
    """Post-run coverage collection and optional HTML report, shared by both run paths.

    Collection runs through :func:`otto.coverage.collect.collect_coverage` (the
    single canonical fetch/metadata/capture workflow), which *fails loud*: the
    never-fail-a-successful-run swallow policy lives here, in the ``try/except``
    around it. The optional HTML report resolves its inputs via
    :func:`otto.coverage.report_inputs.resolve_report_inputs` and calls
    :func:`otto.coverage.reporter.run_coverage_report`, whose own two-mode
    destination gate (``prepare_destination``) raises a field-named
    ``DestinationError`` (never ``typer``), so a report-dir collision on a
    library re-run is swallowed here like any other report failure.
    Everything is imported lazily to avoid a load-time cost for non-coverage
    runs and to keep the existing patch points valid.

    *pre_clean* is this invocation's pre-run reset (``None`` under
    ``--no-cov-clean``); its presence evidence goes to the fetcher, so a
    ``cov_dir`` that existed then and is gone now is a WARNING.
    """
    if not (opts.cov or opts.cov_report):
        # Nothing to do — and skipping the lazy import below keeps a
        # non-coverage library run_tests() call from pulling the CLI (typer).
        return

    from .. import layout

    # A failed clean after collection fails the run, but only once the report
    # below has had its turn: the captures are already written, and the
    # report is best-effort by policy, so it is never skipped for the clean.
    clean_failure: Exception | None = None
    if opts.cov:
        from ..coverage.collect import collect_coverage

        cov_dir = _staged_cov_dir(opts, log_dir)
        # collect_coverage fails loud; a bare `otto test --cov` run must never
        # let a coverage-collection failure (no [coverage] section, no .gcda
        # retrieved, an ambiguous/misconfigured tier, a non-git project root, or a
        # merge/produce error) turn an otherwise-successful test run red. Log
        # and swallow, leaving the raw artifacts on disk for manual recovery
        # via `otto cov get`.
        from ..coverage.errors import CoverageCaptureError, CoverageCleanError

        clean = None
        try:
            evidence = frozenset() if pre_clean is None else pre_clean.present_at_reset
            clean = (
                await collect_coverage(cov_dir, projects=projects, present_at_reset=evidence)
            ).clean
        except CoverageCaptureError as e:
            # One loud line per product that was not collected, a failed fetch
            # worded apart from a failed capture; the products that captured
            # were collected and cleaned.
            from ..coverage.errors import product_failure_line

            for failed in e.result.failed:
                logger.warning("Coverage not collected: %s", product_failure_line(failed))
            logger.info(
                "Raw coverage artifacts remain in %s; once each cause is fixed, "
                "`otto cov get` collects the counters left on the hosts",
                cov_dir,
            )
            clean = e.clean
        except (ValueError, RuntimeError, FileNotFoundError) as e:
            from ..config.scope import selection_message

            logger.warning(
                "Coverage collection failed (%s); raw coverage artifacts remain in %s",
                selection_message(e, walker="coverage") or str(e),
                cov_dir,
            )
        if clean is not None and not clean.ok:
            # Clearing is never best-effort: stale counters would mix into the
            # next run's coverage. Raised after the report block below.
            clean_failure = CoverageCleanError(clean)
        elif clean is not None:
            _log_clean_summary(clean, "after collection")

    if opts.cov_report:
        from ..coverage.config import DestinationError
        from ..coverage.report_inputs import resolve_report_inputs
        from ..coverage.reporter import run_coverage_report

        cov_dir = _staged_cov_dir(opts, log_dir)
        report_dir = (
            opts.cov_report_dir
            if opts.cov_report_dir is not None
            else layout.cov_report_dir(log_dir)
        )
        # Like the capture tail, in-run report generation must never fail an
        # otherwise-successful test run: run_coverage_report's own
        # destination gate (prepare_destination, which raises a field-named
        # DestinationError — a report-dir collision on a library re-run into
        # a reused output_dir warns and skips rather than raising typer from
        # a public library entrypoint), a non-git project root, a polluted tree, a
        # malformed manual capture, or a malformed override file are logged
        # and swallowed, leaving the raw coverage artifacts on disk.
        # resolve_report_inputs lives inside this try (not resolved ahead of
        # it) so a malformed [coverage.exclusions] rule or override file
        # raises from resolve_report_inputs inside this try — it raises
        # CoverageConfigError/OverrideConfigError (both a ValueError), caught
        # below same as every other report-generation failure, rather than
        # failing an otherwise-successful test run.
        inputs = None
        try:
            inputs = resolve_report_inputs(projects)
            store = await run_coverage_report(
                [cov_dir],
                output_dir=report_dir,
                inputs=inputs,
                report_title=opts.report_title,
                overwrite=opts.overwrite_cov_report_dir,
            )
        except (ValueError, RuntimeError, FileNotFoundError) as e:
            # run_coverage_report's own gate speaks in ITS field names
            # (output_dir/overwrite) — this caller's user set RunOptions
            # fields (cov_report_dir/overwrite_cov_report_dir), so a
            # DestinationError from that gate is re-rendered in those names
            # before it is logged, the same translation
            # otto.cli.invoke.usage_error_from does for the CLI.
            from ..coverage.config import destination_message

            message = str(e)
            if isinstance(e, DestinationError) and e.field == "output_dir":
                message = destination_message(
                    e.kind,
                    e.path,
                    subject="cov_report_dir",
                    remedy="set overwrite_cov_report_dir=True",
                    reason=e.reason,
                )
            logger.warning(
                "Coverage report generation failed (%s); raw coverage artifacts remain in %s",
                message,
                cov_dir,
            )
            store = None
        if store is not None and inputs is not None:
            from ..coverage.report_config import printed_pct

            logger.info(
                "Coverage: %.1f%% overall (%d files)",
                printed_pct(store.overall_pct()),
                store.file_count(),
            )
            logger.info("Report: %s", report_dir / "index.html")

            if opts.cov_tickets_json is not None:
                # Scoped separately from the report-generation try/except
                # above: a missing-ticket-data ValueError here must not be
                # misreported as "Coverage report generation failed" (the
                # HTML report already succeeded) — same never-fail-a-
                # successful-run policy, distinct message. The CLI
                # (cli/test.py's main() callback) fails fast on the
                # *knowable* misconfiguration (no [coverage.tickets] at all)
                # before the test run even starts; this stays the catch-all
                # for the genuinely unknowable case (config present, but the
                # git walk matched nothing) plus any library caller that
                # skipped that preflight (e.g. no project_root at all here).
                if inputs.project_root is None:
                    logger.warning(
                        "Ticket export skipped (no ticket data in this report — "
                        "[coverage.tickets] must be configured for --cov-tickets-json); "
                        "coverage report still written to %s",
                        report_dir,
                    )
                else:
                    from ..coverage.ticket_export import make_generated_stamp, write_ticket_export
                    from ..version import get_version

                    try:
                        write_ticket_export(
                            store,
                            opts.cov_tickets_json,
                            project_root=inputs.project_root,
                            report_title=opts.report_title,
                            otto_version=get_version(),
                            generated=make_generated_stamp(),
                        )
                    except ValueError as e:
                        logger.warning(
                            "Ticket export failed (%s); coverage report still written to %s",
                            e,
                            report_dir,
                        )
                    else:
                        logger.info("Ticket export: %s", opts.cov_tickets_json)

    if clean_failure is not None:
        raise clean_failure


def _guarded_pytest_session(
    *args: Any, **kwargs: Any
) -> "tuple[_SessionOutcome | None, int | None]":
    """Run one in-process pytest session under the sync-phase interrupt policy.

    Returns ``(outcome, interrupted_signum)``. The first SIGINT/SIGTERM
    reaches pytest as its normal graceful KeyboardInterrupt teardown (fixtures
    unwind, suite fixtures release connections) with the teardown deadline
    armed; a second signal or deadline expiry force-exits ``128 + signum``
    (see :func:`otto.lifecycle.sync_phase`). ``outcome`` is ``None`` only if
    KeyboardInterrupt escaped pytest itself (hard abort); a graceful
    in-session interrupt still returns pytest's outcome, with the signal
    reported alongside so callers exit ``128 + signum``.

    Off the main thread (``run_tests`` as a plain library call from a worker
    thread) the session runs unguarded — signal handlers
    are a main-thread-only facility, and the async policy degrades the same
    way (``_CommandRun._main`` swallows ``add_signal_handler``'s refusal).
    """
    from otto.lifecycle import SyncPhaseInterrupt, sync_phase

    guard = None
    try:
        with sync_phase(
            what="pytest session",
            install_handlers=threading.current_thread() is threading.main_thread(),
        ) as g:
            guard = g
            outcome = _run_pytest_session(*args, **kwargs)
            return outcome, g.interrupted_signum
    except KeyboardInterrupt as exc:
        # The guard's raise can escape sync_phase itself (its entry/exit
        # windows), not just the phase body; SyncPhaseInterrupt carries the
        # signal so 128+signum holds there too. A foreign KeyboardInterrupt
        # (user code, no guard signal) keeps its pre-guard behavior.
        if isinstance(exc, SyncPhaseInterrupt):
            return None, exc.signum
        if guard is None or guard.interrupted_signum is None:
            raise  # not ours — a bare KeyboardInterrupt from user code
        return None, guard.interrupted_signum


_NOTHING_RAN = (4, 5)
"""pytest's exit codes for a session that ran no test: a usage error, no test collected.

A usage error is also how a session stops for an unknown name, a refused
registration or a failed coverage pre-clean (``pytest.ExitCode.USAGE_ERROR``,
``NO_TESTS_COLLECTED``; plain ints, so this module need not import pytest).
"""


def _partial_junit_path(final: Path) -> Path:
    """Name the temporary file a session's JUnit file is written under, beside *final*."""
    return final.with_name(f".{final.name}.{os.getpid()}.partial")


class _SessionStdout:
    """``sys.stdout`` for one inner pytest session.

    pytest's terminal reporter binds ``sys.stdout`` when the session is
    configured, so everything it prints comes through here. A run writes its
    JUnit file under a temporary name (:func:`_run_pytest_session`). pytest
    prints its "generated xml file" banner for the final file
    (:class:`~otto.suite.plugin.JUnitPromotion` moves a kept file first); the
    stream drops a line naming the temporary file when the file is not kept
    (*kept* is asked then, at the end of the session), and swaps the final
    path into any other line that names the temporary one. A *silent* stream
    drops everything: a collection prints nothing.
    """

    def __init__(
        self, real: Any, *, partial: str, final: str, kept: Callable[[], bool], silent: bool
    ) -> None:
        self._real = real
        self._partial = partial
        self._final = final
        self._kept = kept
        self._silent = silent
        self._dropped_line = False

    def write(self, text: str) -> int:
        """Pass *text* on, naming the JUnit file where it ends up; or drop it."""
        dropped_line, self._dropped_line = self._dropped_line, False
        if self._silent or (dropped_line and text == "\n"):
            return len(text)
        if self._partial in text:
            if not self._kept():
                self._dropped_line = True
                return len(text)
            text = text.replace(self._partial, self._final)
        return self._real.write(text) or len(text)

    def flush(self) -> None:
        """Flush the real stream, unless this one is silent."""
        if not self._silent:
            self._real.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


@contextlib.contextmanager
def _outside_the_project_root(
    *, collect_only: bool, home: Path | None = None
) -> Generator[list[str], None, None]:
    """Keep a session's bytecode and pytest's cache out of the project root; yield its pytest args.

    While the session runs, ``sys.pycache_prefix`` points at the workspace's
    ``pycache`` directory under ``OTTO_HOME`` (:data:`otto.config.home.PYCACHE_DIRNAME`),
    so what the session imports, assertion-rewritten test files included,
    writes its bytecode there instead of into a ``__pycache__`` beside it. A
    prefix the user set (``PYTHONPYCACHEPREFIX``) is left as it is. The
    prefix before the session is restored afterwards, however it ends: it is
    process-wide, and sessions in one process run one after another.

    The args give a run pytest's cache in the workspace's ``pytest-cache``
    directory; a collection has none at all. pytest otherwise writes
    ``.pytest_cache/`` into its rootdir, which for a project with no pytest
    config of its own is a test directory.

    So a session adds no entry to any directory of the project root, and a test
    directory's stat moves only when a file in it is added, removed or
    renamed. *home* is the workspace home when the caller already has it
    (:func:`otto.config.home.workspace_home`, which resolves every project root).
    """
    from ..config.home import PYCACHE_DIRNAME, PYTEST_CACHE_DIRNAME, workspace_home

    home = home or workspace_home()
    if collect_only:
        args = ["-p", "no:cacheprovider"]
    else:
        args = ["-o", f"cache_dir={(home / PYTEST_CACHE_DIRNAME).absolute()}"]
    prior = sys.pycache_prefix
    sys.pycache_prefix = prior or str((home / PYCACHE_DIRNAME).absolute())
    try:
        yield args
    finally:
        sys.pycache_prefix = prior


def _run_pytest_session(
    project: "Project",
    selection: _Selection,
    run: "_RunSetup | None" = None,
    *,
    plugins: Sequence[str],
    home: Path | None = None,
) -> _SessionOutcome:
    """Collect *project*'s tests in one inner pytest session, and write what it read into its table.

    The one way anything learns what a project's test files hold: the seed of a
    cold table, a refresh, a run and a listing all come through here. The
    session covers *project*'s test directories as *selection* says
    (:class:`_Selection`), and *run* says how it runs the tests the names
    select. *plugins* are the installed plugins the session loads besides
    otto's own (:func:`_project_pytest_plugins`). *home* is the workspace
    home, when the caller has it (:func:`_outside_the_project_root`: no
    session writes into the project root).

    With *run* ``None`` the session is ``--collect-only``, in collection
    order: it runs nothing, prints nothing and writes no JUnit. A project with
    no test directory starts no session at all: pytest given no path
    collects its cwd.

    A run writes its JUnit file beside its ``results_path`` under a temporary
    name and moves it into place only when the session did not end in a
    usage error or with nothing collected (``_NOTHING_RAN``): a session
    stopped for an unknown name, or one that matched nothing, leaves no file
    and never replaces an earlier one.

    What a finished collection read is merged into ``selection.table``
    (:func:`~otto.config.collected_tests.updated_table`; a whole-tree one
    also replaces the registered markers and dates the table), and written
    when that changed it. Returns a :class:`_SessionOutcome`: the pytest rc,
    whether any test fell below its stability threshold, the
    stability-report path (when a stability run produced one), the table,
    and what the plugin collected.

    Raises:
        otto.registry.RegistrationRefused: a test file or conftest registered
            something while loading; nothing is written.
    """
    import pytest

    from ..config.collected_tests import updated_table, write_tables

    targets = [str(d) for d in project.tests if d.exists()]
    if targets:
        outcome = _pytest_session(project, targets, selection, run, home, plugins)
    else:
        outcome = _SessionOutcome(
            rc=pytest.ExitCode.NO_TESTS_COLLECTED,
            unstable=False,
            report=None,
            collection_finished=True,
        )
    if outcome.refusals:
        raise outcome.refusals[0]
    if not outcome.collection_finished:
        return outcome
    whole_tree = selection.candidates is None
    table = updated_table(
        project,
        selection.table,
        selection.classification,
        outcome.records,
        registered_markers=outcome.registered_markers if whole_tree else None,
        own_markers=own_markers(project.root, outcome.marker_sources) if whole_tree else None,
        whole_tree=whole_tree,
        dirs=outcome.dirs,
        dep_stats=outcome.dep_stats,
    )
    if table != selection.table:
        write_tables([table], home=home)
    return dataclasses.replace(outcome, table=table)


_COLLECTING = RunOptions(random_order=False)
"""The options of a ``--collect-only`` session: nothing runs, so only the order matters."""


_RUNTIME_PLUGINS = ("asyncio", "timeout")
"""The runtime-dependency plugins every inner session loads, by their entry-point names.

The session's arguments rely on them (``asyncio_mode``, the loop scope,
``timeout_method``): without one, an argument is a usage error or an ini
option silently ignored. pytest-randomly, the third, is loaded only for a
random-order session (:data:`_ORDER_PLUGIN`).
"""

_ORDER_PLUGIN = "randomly"
"""pytest-randomly's entry-point name: loaded for a random-order session, blocked otherwise."""


def _project_pytest_plugins(projects: "Sequence[Project]") -> list[tuple[str, ...]]:
    """Return what each of *projects* adds to otto's plugins: its ``pytest_plugins``, resolved.

    An entry is what pytest's ``-p`` takes: a ``pytest11`` entry-point name or
    a module, the entry point first, as pytest looks. Each entry is resolved
    to the object it loads, ``(module, attribute)``: an entry point's target
    as pluggy loads it (:func:`_pytest11_targets`), a module ``(module, None)``.
    Two entries that load one object are one plugin: pytest
    registers each ``-p`` under the name it was given, and pluggy refuses an
    object already registered under another name. So an entry naming one of
    otto's own plugins (:data:`_RUNTIME_PLUGINS`, :data:`_ORDER_PLUGIN`) is
    dropped, as otto loads it (or, for a session in file order, blocks it)
    under its entry-point name, and an entry naming a plugin an earlier entry
    named is dropped too: the first spelling stays.

    An entry that is neither an installed entry point nor an importable
    module is refused here, before any session starts: pytest would raise
    its ``ImportError`` from inside the project's session, naming neither the
    project nor the setting, after the sessions before it had run. Telling a
    module from a missing one runs no code (:func:`_importable`): importing
    a plugin is the session's work. The installed entry points are read only
    when a project names a plugin.

    Raises:
        PytestPluginsError: an entry of any of *projects* is not installed;
            one line for each.
    """
    if not any(project.pytest_plugins for project in projects):
        return [() for _ in projects]
    from ..models.settings import kept_out_pytest_plugin

    entry_points = _pytest11_targets()
    ottos = {entry_points.get(name, (name, None)) for name in (*_RUNTIME_PLUGINS, _ORDER_PLUGIN)}
    resolved: list[tuple[str, ...]] = []
    missing: list[str] = []
    for project in projects:
        seen = set(ottos)
        kept: list[str] = []
        for name in project.pytest_plugins:
            target = entry_points.get(name, (name, None))
            if target in seen:
                continue
            kept_out = kept_out_pytest_plugin(target[0])
            if kept_out is not None:
                missing.append(
                    _plugin_line(
                        project,
                        name,
                        f"which loads {target[0]}: otto test never loads it: {kept_out.why}",
                    )
                )
                continue
            if name not in entry_points and not _importable(name, project.libs):
                missing.append(
                    _plugin_line(
                        project,
                        name,
                        "which is not an installed pytest plugin: no pytest11 entry point "
                        "and no importable module has that name",
                    )
                )
                continue
            seen.add(target)
            kept.append(name)
        resolved.append(tuple(kept))
    if missing:
        raise PytestPluginsError("\n".join(missing))
    return resolved


def _pytest11_targets() -> dict[str, tuple[str, str | None]]:
    """Return what each ``pytest11`` entry-point name loads, as pluggy loads it.

    Each target is ``(module, attribute)``, the attribute ``None`` for a
    module plugin.

    pluggy walks ``importlib.metadata.distributions()`` in order and loads
    the first entry point of a name, skipping any later one. That walk, not
    ``entry_points()``, which keeps one distribution of each normalised name
    and so can miss a plugin pytest loads, is followed here.
    """
    from importlib.metadata import distributions

    targets: dict[str, tuple[str, str | None]] = {}
    for dist in distributions():
        for ep in dist.entry_points:
            if ep.group == "pytest11":
                targets.setdefault(ep.name, (ep.module, ep.attr))
    return targets


def _importable(module: str, libs: "Sequence[Path]") -> bool:
    """Return whether *module* is installed, running none of its code.

    It is found the way the project's init modules are
    (:func:`otto.config.project.find_init_module`), with the project's *libs*
    on the path: no package above it is imported, so none of the project's
    code runs before the session's guards are up. What this process has
    already imported does not count, so the answer is the same in every
    process: a module an embedding program put only in ``sys.modules`` is
    not installed.
    """
    # The rule behind the last sentence: docs/contributing.md, "Never branch
    # on import state".
    from ..config.project import find_init_module

    return find_init_module(module, list(libs)) is not None


def _plugin_line(project: "Project", name: str, what: str) -> str:
    """Return the line of :class:`PytestPluginsError` saying *what* of *project*'s entry *name*."""
    from ..config.scope import TOML_SETTINGS_PATH

    return (
        f"project {project.name!r}: pytest_plugins in {project.root / TOML_SETTINGS_PATH} "
        f"names {name!r}, {what}"
    )


class _ProjectPluginLoads:
    """A session's pytest plugin over the ``-p`` plugins: one name per plugin, and who failed.

    pytest imports each ``-p`` plugin in the order of
    :func:`_session_plugin_args`, otto's first, and registers it under the
    name it was given: an entry point under the entry point's name. A plugin
    module registered so, by otto's ``-p timeout`` say, is still named by its
    module elsewhere (``pytest_plugins = ["pytest_timeout"]`` in a plugin the
    project names, ``PYTEST_PLUGINS``, a conftest), and pluggy refuses the
    module under that second name: the session ended. So once such a plugin
    is registered, its module's name is blocked, as ``-p no:`` blocks a name:
    pytest documents that a blocked name is not loaded again, and it is not,
    since the plugin is in.

    An exception out of a ``-p`` plugin ends ``pytest.main`` before any test,
    naming neither the project nor the setting. When every one of otto's
    plugins is in and one of the project's *names* is not (neither registered
    nor blocked), that one was loading: :meth:`failure` says so.

    Only the plugin manager's public ``get_plugin``, ``is_blocked`` and
    ``set_blocked`` are used.
    """

    def __init__(self, project: "Project", names: Sequence[str]) -> None:
        self.project = project
        self.names = tuple(names)
        self._by_name = {*_RUNTIME_PLUGINS, _ORDER_PLUGIN, *self.names}
        self.manager: Any = None

    def pytest_plugin_registered(self, plugin: object, plugin_name: str, manager: Any) -> None:
        """Keep the session's plugin manager; block the module name of a ``-p`` plugin renamed."""
        import types

        self.manager = manager
        if (
            isinstance(plugin, types.ModuleType)
            and plugin_name in self._by_name
            and plugin_name != plugin.__name__
            and manager.get_plugin(plugin.__name__) is None
        ):
            manager.set_blocked(plugin.__name__)

    def failure(self, exc: Exception) -> "PytestPluginsError | None":
        """Return the error naming the project plugin *exc* stopped, or ``None`` if none did."""
        manager = self.manager
        if manager is None:
            return None

        def loaded(name: str) -> bool:
            return manager.get_plugin(name) is not None or manager.is_blocked(name)

        if not all(loaded(name) for name in (*_RUNTIME_PLUGINS, _ORDER_PLUGIN)):
            return None
        pending = [name for name in self.names if not loaded(name)]
        if not pending:
            return None
        return PytestPluginsError(
            _plugin_line(
                self.project, pending[0], f"which failed to load: {type(exc).__name__}: {exc}"
            )
        )


def _session_plugin_args(project_plugins: Sequence[str], *, random_order: bool) -> list[str]:
    """Return the arguments that decide which plugins an inner pytest session loads: the one place.

    pytest's plugin autoload is off. It imported every installed ``pytest11``
    plugin, and assertion-rewrote each into the workspace's bytecode
    directory, on every session: a cost that grows with the environment
    rather than the project (#2007). The installed distributions' metadata
    is still read, less often: pytest resolves each ``-p`` entry-point name
    by walking them. What the change measured (pull request #2054), ``otto
    --lab unix test test_example`` on project1: ``dist-info`` opens per run
    fell from 965 to 547 in the dev venv and from 331 to 219 in a
    runtime-only one, and median CPU time from 1.28 to 1.00 s and from 1.155
    to 1.095 s.

    The session loads otto's runtime plugins (:data:`_RUNTIME_PLUGINS`, and
    :data:`_ORDER_PLUGIN` when *random_order*) and the project's own
    (*project_plugins*, its ``pytest_plugins`` setting as
    :func:`_project_pytest_plugins` resolved it, which leaves none of otto's
    in it), and no other installed plugin. ``PYTEST_PLUGINS`` and a
    conftest's ``pytest_plugins`` still load what they name, as pytest
    documents.

    The plugins of :data:`otto.models.settings.NEVER_LOADED_PYTEST_PLUGINS`
    are blocked by every name of theirs, ``-p no:<name>``: pytest documents
    that a blocked name is not loaded. That closes ``-p``, ``PYTEST_PLUGINS``
    and a conftest's or plugin's ``pytest_plugins`` naming one of those names
    (an entry point or a plugin module), and a registration under one of
    them. It does not close code that imports the package itself (``import
    tach`` in a conftest), a ``-p`` in ``PYTEST_ADDOPTS`` naming another
    entry point that loads it, or a registration under another name: pytest
    offers no way to block a module, only names. A project's own
    ``pytest_plugins`` is closed to every spelling (the settings refuse a
    module of the package, :func:`_project_pytest_plugins` an entry point
    loading one).
    """
    args = ["--disable-plugin-autoload"]
    # otto's own first: pytest loads -p plugins in order, so a project plugin
    # that fails to load is the first of the project's not yet loaded
    # (_ProjectPluginLoads).
    for name in _RUNTIME_PLUGINS:
        args += ["-p", name]
    args += ["-p", _ORDER_PLUGIN if random_order else f"no:{_ORDER_PLUGIN}"]
    for name in project_plugins:
        args += ["-p", name]
    # The plugins otto keeps out of every session, by every name pytest loads
    # them by (the settings model's NEVER_LOADED_PYTEST_PLUGINS, why each is
    # out included). pytest's `-p no:` parses with or without the plugin,
    # unlike pytest-cov's `--no-cov` (#593).
    from ..models.settings import NEVER_LOADED_PYTEST_PLUGINS

    for kept_out in NEVER_LOADED_PYTEST_PLUGINS:
        for name in kept_out.names:
            args += ["-p", f"no:{name}"]
    return args


def _pytest_session(
    project: "Project",
    targets: list[str],
    selection: _Selection,
    run: "_RunSetup | None",
    home: Path | None,
    plugins: Sequence[str],
) -> _SessionOutcome:
    """Run the pytest session of :func:`_run_pytest_session` over *targets*; return its outcome."""
    from .layout import ArtifactLayout
    from .plugin import OttoPlugin
    from .pytest_plugin import OttoFixturesPlugin

    collect_only = run is None
    opts = _COLLECTING if run is None else run.opts
    base_args: list[str] = [
        *targets,
        "-s",
        *_session_plugin_args(plugins, random_order=opts.random_order),
        "-o",
        "asyncio_mode=auto",
        *ASYNCIO_LOOP_ARGS,
        # pytest-timeout honors @pytest.mark.timeout(N) on tests/classes. No
        # global default is imposed here — timeouts in user suites stay opt-in,
        # as they were before — but signal method ensures a fired timeout
        # interrupts blocking calls and the session still reaches sessionfinish.
        "-o",
        "timeout_method=signal",
        "--no-header",
        "--override-ini",
        "log_cli=false",
        # No captured-output section under a failed test's report: otto's
        # console printed every log line live, rich, at the run's level and
        # with a quiet host held back, and `-s` leaves no stdout to capture,
        # so the section only re-printed lines plainly, ignoring both (#1622).
        "--show-capture=no",
        "--override-ini",
        "addopts=",
        # Cut conftest loading at the project root: the user project's whole
        # conftest hierarchy loads; otto's own tests/conftest.py (which resets
        # logging management state) stays excluded for in-tree example projects
        # because it lives above their root.
        f"--confcutdir={project.root}",
        # pytest-asyncio registers anyio for assertion rewriting, but anyio is
        # already imported by the time pytest.main() is called from within otto.
        # The warning is harmless (anyio's internals don't affect test results)
        # so suppress it here rather than polluting suite output.
        "--override-ini",
        "filterwarnings=ignore::pytest.PytestAssertRewriteWarning",
    ]
    # Random order is the default. `--no-header` above hides pytest-randomly's
    # own "Using --randomly-seed=N" line — OttoPlugin logs the seed instead.
    if opts.random_order and opts.seed is not None:
        base_args.append(f"--randomly-seed={opts.seed}")
    if selection.markers:
        # -m deselects after OttoPlugin matched the names, so a name the
        # expression excludes is still a known name (it matches nothing).
        base_args += ["-m", selection.markers]
    # A file that fails to collect doesn't stop the tests that were selected,
    # by name or by marker, or the rest of a collection (pytest then exits 1).
    base_args.append("--continue-on-collection-errors")

    final_junit = partial_junit = None
    if run is None:
        base_args.append("--collect-only")
    else:
        final_junit = run.results_path
        partial_junit = _partial_junit_path(final_junit)
        base_args.append(f"--junitxml={partial_junit}")

    is_stability = not collect_only and (opts.iterations > 0 or opts.duration > 0)
    monitor_output = opts.monitor_output
    if opts.monitor and monitor_output is None and run is not None:
        monitor_output = run.log_dir / "monitor.json"
    collector: "StabilityCollector | None" = None
    if is_stability:
        from .plugin import StabilityCollector as _StabilityCollector

        collector = _StabilityCollector()
    otto_plugin = OttoPlugin(
        project_test_dirs=list(project.tests) if run is None else run.project_test_dirs,
        iterations=opts.iterations,
        duration=opts.duration,
        monitor=opts.monitor,
        monitor_interval=opts.monitor_interval,
        monitor_output=monitor_output,
        monitor_hosts=opts.monitor_hosts,
        candidates=selection.candidates,
        candidate_dirs=selection.candidate_dirs,
        known_stats=selection.classification.stats,
        known_dirs=selection.classification.dirs,
        known_deps=selection.classification.deps,
        names=selection.names,
        must_match=selection.must_match,
        before_tests=None if run is None else run.before_tests,
        # run_tests draws the run's one seed and says it once.
        announce_seed=False,
        stability_collector=collector,
    )
    fixtures_plugin = OttoFixturesPlugin(
        layout=ArtifactLayout(root=project.root, test_roots=project.tests)
        if run is None
        else run.layout
    )

    def kept() -> bool:
        return otto_plugin.collection_finished and otto_plugin.exitstatus not in _NOTHING_RAN

    stream = _SessionStdout(
        sys.stdout,
        partial=str(partial_junit),
        final=str(final_junit),
        kept=kept,
        silent=collect_only,
    )
    loads = _ProjectPluginLoads(project, plugins)
    session_plugins: list[object] = [loads, otto_plugin, fixtures_plugin]
    if final_junit is not None:
        from .plugin import JUnitPromotion

        session_plugins.append(JUnitPromotion(final_name=final_junit.name, kept=kept))

    import pytest

    from ..registry import RegistrationRefused, loading_test_files

    # Capture the exit code so we can propagate it after post-run steps. The
    # session imports the project's test files and conftests, and those may not
    # register anything: extensions belong in an init module.
    # What a session that raised out of pytest.main() is taken to have
    # returned: its JUnit file, if any, is kept as evidence.
    rc: int = pytest.ExitCode.INTERNAL_ERROR
    try:
        with (
            _outside_the_project_root(collect_only=collect_only, home=home) as cache_args,
            loading_test_files(),
            contextlib.redirect_stdout(stream),  # type: ignore[type-var]
        ):
            try:
                rc = pytest.main([*base_args, *cache_args], plugins=session_plugins)
            except RegistrationRefused:
                raise
            except Exception as exc:
                failure = loads.failure(exc)
                if failure is None:
                    raise
                raise failure from exc
    finally:
        # The next session in this process imports the files as they are
        # then: pytest would serve these modules from the last import.
        for name in otto_plugin.imported_modules():
            sys.modules.pop(name, None)
        if partial_junit is not None and final_junit is not None:
            # A session whose collection did not finish ran no test: what
            # pytest wrote on its way out is no result, and no earlier one
            # is replaced by it. A kept session's file has usually moved
            # already, before pytest named it in its summary (JUnitPromotion).
            # That hook judged "kept" by the exit status at sessionfinish; rc
            # differs from it only by what ends the session after the summary
            # (pytest's max-warnings code, an exception out of pytest.main, a
            # later hook's own exit code), when the tests have already run.
            ran = otto_plugin.collection_finished and rc not in _NOTHING_RAN
            if ran and partial_junit.exists():
                partial_junit.replace(final_junit)
            else:
                partial_junit.unlink(missing_ok=True)

    unstable = False
    report: Path | None = None
    if run is not None and collector is not None and rc not in _NOTHING_RAN:
        unstable = _print_stability_report(
            f"selection:{project.name}",
            collector,
            opts.iterations,
            opts.duration,
            opts.threshold,
            run.log_dir,
        )
        report = run.log_dir / "stability_report.txt"
        if otto_plugin.iteration_failures_only and not unstable:
            # pytest's summary above says "N failed"; say why the run still passes.
            logger.info(
                "The failed iterations above are within --threshold %.0f%%: "
                "they do not fail this repeated run.",
                opts.threshold,
            )

    return _SessionOutcome(
        rc=int(rc),
        unstable=unstable,
        report=report,
        iteration_failures_only=otto_plugin.iteration_failures_only,
        collection_finished=otto_plugin.collection_finished,
        unmatched_names=list(otto_plugin.unmatched_names),
        selected=list(otto_plugin.selected),
        records=dict(otto_plugin.records),
        dirs=dict(otto_plugin.dirs),
        dep_stats=dict(otto_plugin.dep_stats),
        registered_markers=list(otto_plugin.registered_markers),
        marker_sources=dict(otto_plugin.marker_sources),
        refusals=list(otto_plugin.refusals),
        stop_reason=otto_plugin.stop_reason,
    )


def _print_stability_report(
    suite_name: str,
    collector: "StabilityCollector",
    iterations: int,
    duration: int,
    threshold: float,
    log_dir: Path,
) -> bool:
    """Print and save a per-test pass-rate stability report; return the unstable verdict.

    Writes ``stability_report.txt`` under ``log_dir`` and returns ``True`` when
    any test's pass rate fell below *threshold* (a percentage, 0-100). The
    caller folds that verdict into the invocation's exit code
    (:func:`_final_exit_code`) — this function no longer exits the process.
    """
    mode_parts: list[str] = []
    if iterations > 0:
        mode_parts.append(f"{iterations} iterations")
    if duration > 0:
        mode_parts.append(f"{duration}s duration")
    mode = ", ".join(mode_parts) or "stability"

    lines: list[str] = [
        f"Stability Results for {suite_name} ({mode}, threshold {threshold:.0f}%):",
    ]
    any_unstable = False
    for test_name, (passed, total) in collector.results.items():
        rate_pct = (passed / total * 100) if total else 0.0
        status = "STABLE" if rate_pct >= threshold else "UNSTABLE"
        if status == "UNSTABLE":
            any_unstable = True
        lines.append(f"  {test_name:<40} {passed}/{total} ({rate_pct:.0f}%)  {status}")
    lines.append(f"Overall: {'FAIL' if any_unstable else 'PASS'}")

    report = "\n".join(lines)
    logger.info(report)
    report_path = log_dir / "stability_report.txt"
    report_path.write_text(report)

    return any_unstable


# ── which files hold the names: decided before any session ──────────────────


@dataclasses.dataclass
class _Known:
    """What a run knows of a project's tests before its session: its table, and how far to trust it.

    The table is what pytest last collected, and a hint only: a test can
    appear or vanish without any file the table watches changing (a JSON
    file a module loops over, an environment variable, a plain value
    imported from another module), so a run never lets it decide what a
    session collects (#592). It is the truth only once a collection earlier
    in this run read the whole tree (*searched*); *found* is what its names
    matched there.
    """

    table: "ProjectTable | None"
    classification: "Classification"
    searched: bool = False
    """A session earlier in this run collected the whole tree: :attr:`found` is all there is."""
    found: set[str] = dataclasses.field(default_factory=set)
    """The requested names that session matched (only meaningful when :attr:`searched`)."""

    @property
    def stale(self) -> bool:
        """Whether the table is cold, or a file or a directory's entries changed since it.

        Where a name no record holds most likely is: a test just written.
        """
        c = self.classification
        return c.whole_tree or bool(c.changed or c.new or c.candidate_dirs)

    def holds(self, name: str) -> bool:
        """Whether *name* is here: what this run's session matched when :attr:`searched`.

        Otherwise whether a record of a file still there holds a test *name*
        selects: a hint of where the name is.
        """
        from .selection import matches_name

        if self.searched:
            return name in self.found
        if self.table is None:
            return False
        gone = {str(p) for p in self.classification.deleted}
        return any(
            matches_name(name, test.classes, test.name)
            for key, record in self.table.files.items()
            if key not in gone
            for test in record.tests
        )


@dataclasses.dataclass(frozen=True)
class _Decision:
    """What a run does next; see :func:`_decide`."""

    unknown: list[str] = dataclasses.field(default_factory=list)
    """Names no project holds: refused before any session starts."""
    sessions: dict[int, _Selection] = dataclasses.field(default_factory=dict)
    """Each run session, by its project's position in the run's projects, in the order they run."""
    searching: int | None = None
    """The project, not yet searched, whose run session runs first and looks for the names
    no record places."""


def _decide(names: list[str], projects: list[_Known], markers: str = "") -> _Decision:
    """Decide which projects run a session for *names*, and which names each must find.

    Every session collects its project's whole tree, and the names select from
    what pytest collected: the tables never narrow a collection, because a
    table is a hint (:class:`_Known`). They decide only the order of the
    sessions, and how early a name no project holds is refused.

    A name is placed when some project holds it (:meth:`_Known.holds`). A name
    placed nowhere may be in any project this run has not searched. With none,
    it is unknown, before any session. Otherwise one of them searches: the first whose table is
    :attr:`~_Known.stale` (where a test was just written), or the first.
    Its run session runs first and must find the name: lacking it, the
    session stops before any test, the project is searched, and the caller
    decides again (:meth:`_Sessions.run`). So a name no project holds is
    refused before any test in any project, each project collected once.

    Every project gets one run session, in the configured order, except one
    this run searched that holds none of the names. Each must find the
    names no other project of the run can hold (should it lack one, it says so
    before its tests run), and *markers* narrows what it selects.
    """
    holding = [{name: known.holds(name) for name in names} for known in projects]
    unplaced = [name for name in names if not any(held[name] for held in holding)]
    unsearched = [i for i, known in enumerate(projects) if not known.searched]
    if unplaced and not unsearched:
        return _Decision(unknown=unplaced)
    searching = None
    if unplaced:
        searching = next((i for i in unsearched if projects[i].stale), unsearched[0])
    running = [
        i for i, known in enumerate(projects) if not known.searched or any(holding[i].values())
    ]

    def elsewhere(i: int, name: str) -> bool:
        return any(j != i and (not projects[j].searched or holding[j][name]) for j in running)

    sessions: dict[int, _Selection] = {}
    for i in sorted(running, key=lambda i: i != searching):
        must_match = [n for n in names if not elsewhere(i, n) or (i == searching and n in unplaced)]
        sessions[i] = _Selection(
            table=projects[i].table,
            classification=projects[i].classification,
            names=names,
            must_match=must_match,
            markers=markers,
        )
    return _Decision(sessions=sessions, searching=searching)


# ── the run's sessions ──────────────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class _RunSetup:
    """What a session that runs tests needs beyond what it collects: ``run_tests``' part."""

    opts: RunOptions
    results_path: Path
    layout: "ArtifactLayout"
    log_dir: Path
    project_test_dirs: list[Path]
    """Every project's test directories: a run's sessions share one lab."""
    before_tests: "Callable[[], None] | None" = None


@dataclasses.dataclass
class _ProjectRun:
    """One project's part in a run: what the run knows of it, and how its session runs tests."""

    project: "Project"
    known: _Known
    plugins: tuple[str, ...]
    """The installed plugins its sessions load besides otto's own (:func:`_project_pytest_plugins`),
    resolved before any session of the call starts."""
    setup: _RunSetup | None = None
    """Where its session writes and how it runs the tests; ``None``: it only collects."""
    matched: set[str] = dataclasses.field(default_factory=set)
    """The requested names this project's run session found."""
    outcome: _SessionOutcome | None = None
    """The session that ran this project's tests, or whose collection did not finish."""
    broken: bool = False
    """A search of this project that stopped read a file that did not collect: should no
    later session of the project run, the run still exits 1 for it, as pytest would."""


class _Sessions:
    """The pytest sessions of one run: at most one run session per project.

    With names, the sessions :func:`_decide` plans, which says which project
    collects what, and when a name is unknown before any test runs. With no
    names, each project gets one whole-tree session. Each session writes what it
    collected back to the table. A project with no :attr:`_ProjectRun.setup` has
    its sessions collect only (a listing, a dry run): the same sessions, and
    nothing runs.

    An interrupt stops the run; so does a session searching for a name no
    table places (a ``--collect-only`` one, or the one uncertain project's run
    session) whose collection cannot finish (a conftest that fails to load,
    a ``pytest.exit``): it is logged, naming the project and why, and the run
    fails with its exit code (:attr:`failed`) before any test. Any other
    run session that cannot finish fails its project's part, the run goes on,
    and no name it was to find is called unknown; a collection that cannot
    finish is logged and fails the run just the same.
    """

    def __init__(
        self,
        projects: "list[Project]",
        runs: list[_ProjectRun],
        names: list[str],
        opts: RunOptions,
        home: Path,
        ctx: "OttoContext | None" = None,
        not_searched: Sequence[str] = (),
    ) -> None:
        self.projects = projects
        self.not_searched = list(not_searched)
        """The notices for the projects this run does not search, carried by its errors."""
        self.runs = runs
        self.names = names
        self.opts = opts
        self.home = home
        self.ctx = ctx
        """The invocation's context: :meth:`_before_tests` marks its coverage collection."""
        self.interrupted: int | None = None
        self.failed: int | None = None
        """The exit code of the collection that could not finish, which ended the run."""
        self._cleaned = False
        self._clean_error: BaseException | None = None
        self.pre_clean: "CleanReport | None" = None
        """This invocation's pre-run reset, the one owner of its presence evidence."""
        self._logged: set[tuple[str, str]] = set()
        """(project, file) pairs whose collection failure this run already logged."""

    def run(self) -> None:
        """Run every project's session; stop at an interrupt or an unfinished search."""
        markers = self.opts.markers
        if not self.names:
            for run in self.runs:
                selection = _Selection(run.known.table, run.known.classification, markers=markers)
                if not self._session(run, selection):
                    return
            return
        while True:
            decision = _decide(self.names, [run.known for run in self.runs], markers)
            if decision.unknown:
                raise self._unknown(decision.unknown)
            for i, selection in decision.sessions.items():
                done = self._session(self.runs[i], selection, searching=i == decision.searching)
                if done is None:
                    break  # the search missed a name: decide again over what it read
                if not done:
                    return
            else:
                break
        unfinished = any(r.outcome is not None and r.outcome.table is None for r in self.runs)
        unmatched = [n for n in self.names if not any(n in run.matched for run in self.runs)]
        if unmatched and not unfinished:
            # Every record said a name was there, and no session found it (an
            # edit its stat did not show): tests may have run, but it is said.
            raise self._unknown(unmatched)

    def refresh(self, run: _ProjectRun) -> bool:
        """Bring *run*'s table up to date for completion, running nothing; ``False`` to stop.

        One ``--collect-only`` session over the changed and new files and the
        candidate directories, or the whole tree when the table is cold. A
        table whose only news is deleted files, in directories whose stat did
        not move, drops their records with no session. Incremental, for tab
        completion's background refresh: a run never trusts what it leaves.
        """
        from ..config.collected_tests import classify, updated_table, write_tables

        c = run.known.classification
        candidates = None if c.whole_tree else sorted({*c.changed, *c.new})
        if candidates == [] and not c.candidate_dirs and run.known.table is not None:
            table = updated_table(run.project, run.known.table, c, {})
            if table != run.known.table:
                write_tables([table], home=self.home)
            run.known = _Known(table=table, classification=classify(run.project, table))
            return True
        selection = _Selection(run.known.table, c, candidates)
        outcome = self._collected(run, selection, None, searching=True)
        if outcome is None or outcome.table is None:
            return False
        run.known = _Known(table=outcome.table, classification=classify(run.project, outcome.table))
        return True

    def _session(
        self, run: _ProjectRun, selection: _Selection, *, searching: bool = False
    ) -> bool | None:
        """Run *run*'s one session over *selection*; ``False`` to stop.

        *searching*: the session must find names no table places
        (:attr:`_Decision.searching`), so one that cannot finish ends the
        run, and one that lacks a name ran no test: it returns ``None``, the
        project now searched, for the run to decide again.

        Raises:
            otto.suite.selection.UnknownSelectionError: the session stopped
                because a name it had to find is not there.
        """
        setup = run.setup
        if setup is not None:
            setup = dataclasses.replace(setup, before_tests=self._before_tests)
        outcome = self._collected(run, selection, setup, searching=searching)
        if outcome is None or (outcome.table is None and searching):
            return False
        if outcome.table is not None:
            run.known = dataclasses.replace(run.known, table=outcome.table)
            run.matched |= {n for n in self.names if n not in outcome.unmatched_names}
            missing = [n for n in selection.must_match if n in outcome.unmatched_names]
            if missing and searching:
                # Its classification stays: stamped before either read, it can
                # only make a record look stale, and another stat pass is the
                # one thing a missed search must not cost.
                run.known = _Known(
                    table=outcome.table,
                    classification=run.known.classification,
                    searched=True,
                    found={n for n in self.names if n not in outcome.unmatched_names},
                )
                run.broken = any(r.error is not None for r in outcome.records.values())
                return None
            if missing:
                raise self._unknown(missing)
        run.outcome = outcome
        return True

    def _collected(
        self, run: _ProjectRun, selection: _Selection, setup: _RunSetup | None, *, searching: bool
    ) -> _SessionOutcome | None:
        """Run one session of *run*'s project under the interrupt policy; ``None`` once interrupted.

        One that could not finish is logged, naming the project and why. When it
        was *searching* for names no table places, or only collects, it also
        sets :attr:`failed`: a run session's own exit code already fails the run.
        """
        outcome, self.interrupted = _guarded_pytest_session(
            run.project, selection, setup, home=self.home, plugins=run.plugins
        )
        if self._clean_error is not None:
            raise self._clean_error
        if outcome is None or self.interrupted is not None:
            return None
        if outcome.table is None:
            logger.error(
                "Could not collect the tests of project %r (pytest exit code %d): %s",
                run.project.name,
                outcome.rc,
                outcome.stop_reason or "pytest gave no reason",
            )
            if searching or setup is None:
                # A collection that stopped with 0 (pytest.exit(returncode=0))
                # still left the run unanswered.
                self.failed = outcome.rc or 1
        else:
            self._log_broken(run, outcome)
        return outcome

    def _before_tests(self) -> None:
        """Clean the remote coverage counters, once per run, before the first test runs.

        Called from inside the first session committed to running tests, so
        a run that ends in an unknown name, or matches nothing, never touches
        a host. A failure ends that session cleanly (``pytest.exit``, not an
        internal error) and is raised again once it has returned.
        """
        import pytest

        from ..lifecycle import run_command

        if self._cleaned:
            return
        self._cleaned = True
        if self.opts.cov and self.ctx is not None:
            # Committed to tests, so to the post-run collection: a cleanup
            # from here on removes counters this run will want.
            self.ctx.collecting_coverage = True
        try:
            self.pre_clean = run_command(_pre_run_cov_clean(self.projects, self.opts))
        except (Exception, SystemExit) as exc:  # noqa: BLE001 — re-raised by _session
            self._clean_error = exc
            pytest.exit(f"coverage pre-clean failed: {exc}", returncode=pytest.ExitCode.USAGE_ERROR)

    def _unknown(self, unknown: list[str]) -> Exception:
        """Return the error for names no project answers to: did-you-mean, and what broke.

        :class:`NoTestsMatchedError` when no table knows a single name and no
        file failed to collect (no test universe to suggest from).
        """
        from .selection import UnknownSelectionError, unknown_names_message

        known: set[str] = set()
        broken: list[str] = []
        for run in self.runs:
            table = run.known.table
            if table is None:
                continue
            known.update(table.names)
            for key, record in table.files.items():
                if record.error is not None:
                    broken.append(f"{_shown(run.project, key)} did not collect: {record.error}")
        if not (known or broken):
            return _no_tests(self.not_searched)
        return UnknownSelectionError(
            unknown_names_message(unknown, known, broken=broken), not_searched=self.not_searched
        )

    def _log_broken(self, run: _ProjectRun, outcome: _SessionOutcome) -> None:
        """Log each file *outcome*'s session could not collect, once per run."""
        for key, record in outcome.records.items():
            if record.error is not None and (run.project.name, key) not in self._logged:
                self._logged.add((run.project.name, key))
                logger.error(
                    "Test collection failed for %s in project %r: %s",
                    _shown(run.project, key),
                    run.project.name,
                    record.error,
                )


def _shown(project: "Project", key: str) -> Path:
    """Return absolute path *key* as a user reads it: relative to *project*'s root if inside it."""
    path = Path(key)
    return path.relative_to(project.root) if path.is_relative_to(project.root) else path


def _read_known(projects: "list[Project]", home: Path) -> list[_Known]:
    """Return what the stored tables say of each of *projects*, in order (one cache-file read)."""
    from ..config.collected_tests import classify, read_tables

    tables = read_tables(projects, home=home)
    known: list[_Known] = []
    for project in projects:
        table = tables.get(str(project.root))
        known.append(_Known(table=table, classification=classify(project, table)))
    return known


NO_TESTS_MESSAGE = "No tests matched the selection."


def _no_tests(not_searched: Sequence[str]) -> NoTestsMatchedError:
    """Build THE :class:`NoTestsMatchedError`: its one message, then a line per project left out."""
    from .selection import with_not_searched

    error = NoTestsMatchedError(with_not_searched(NO_TESTS_MESSAGE, not_searched))
    error.not_searched = tuple(not_searched)
    return error


def _has_tests(project: "Project") -> bool:
    """Whether *project* has a test directory on disk."""
    return any(d.exists() for d in project.tests)


def _collection_candidates(participation: "Participation") -> "list[Project]":
    """Return the projects a run or a listing searches: those taking part that have tests.

    THE one narrowing, shared by :func:`run_tests` and :func:`selected_tests`:
    applied before any stored table is read, so a project that does not take
    part is never collected.
    """
    return [p for p in participation.kept if _has_tests(p)]


def _not_searched(participation: "Participation") -> list[str]:
    """One notice per dropped project, as the errors and a listing carry them."""
    from ..config.scope import not_searched_line

    return [not_searched_line(d.reason) for d in participation.dropped]


def run_tests(
    *,
    names: list[str] | None = None,
    all_tests: bool = False,
    run_options: RunOptions = _DEFAULT_RUN_OPTIONS,
    options: list[object] | None = None,
    output_dir: Path | None = None,
) -> SuiteRunResult:
    """Run named tests, marker-selected tests, or every test, in the projects taking part.

    A project that does not take part (switched off with ``-E``, outside the loaded
    lab's scope, or host-starved) is not searched; a run announces each skip with one
    warning, and ``-I <project>`` brings one back.

    *names* select by :func:`otto.suite.selection.matches_name`'s rule:
    ``test_reboot`` selects every test of that name, ``TestDevice`` every
    test in a class of that name, and ``TestDevice::test_reboot`` that test
    in every such class. ``run_options.markers`` narrows the named tests, or,
    with no names, selects on its own.

    *all_tests* runs every test of every project taking part, and is the only
    way to ask for all of them: with no names, no marker expression and no
    *all_tests*, nothing was asked for, and the call is refused rather than
    starting a whole run by accident.

    Each project runs in one pytest session over its test directories, and
    that session both finds the names and runs what they select, in
    collection order. Before any session starts, the test-names cache
    of every project say which files hold the names; a session then collects
    only those files and the files that changed since the table saw them
    (the whole tree when the table is cold: none yet, another pytest
    config or installation, or past its TTL). A file's record is trusted to
    say a name is NOT there only when pytest wrote it and neither the file
    nor any file its tests come from (a base class in another module or a
    library) changed since; tests generated from a data file are the one
    case no stat follows. Where a name no record holds is looked for, and
    in what order the projects run, is decided from the tables alone (the rule
    is ``_decide``'s, in this module): a name found nowhere is unknown, and
    no test runs in any project.

    A file that fails to collect is logged and doesn't stop the tests that
    were asked for, but the run then exits 1, as pytest does. A collection
    that cannot finish (a conftest that fails to load) fails the run with
    its exit code; one that was to search its project for a name no table
    holds ends the run before any test. Every session writes what it
    collected back to the table.

    Sessions fold into one :class:`SuiteRunResult`: ``exit_code`` is the
    worst exit code (stability-aware) of the projects with a test to run, and
    ``junit_paths`` lists their JUnit files in project order. A project whose
    session had nothing to run takes no part in the result. When more than
    one project has a test directory, each project's artifacts go under
    ``<output_dir>/<project name>/`` and its JUnit file is ``junit_<project>.xml``.
    With no *output_dir*, the run writes into the run's output directory, else
    into this process's ``test/<ts>/`` run dir under the default xdir,
    ``$OTTO_HOME/otto-xdir`` (:func:`otto.output_dir.resolve_output_dir`).

    *options* are instances of any options class, registered for the
    ``test`` verb (:func:`otto.params.register_options`) or not. They are
    laid as one :func:`otto.params.use_options` block for the sessions: a
    read of an instance's own class (``otto.get_options(Cls)``,
    ``ctx.options(Cls)``) returns that instance, every other class takes the
    values whose field names it carries, and the ``ensure`` marker's
    converge builds each install body's options from them. A class not
    handed in keeps the values of the command the call is made from (the
    active context's recorded flags); that record and ``ctx.verb`` are never
    changed.

    A project's libraries are imported once per process: after editing one,
    start a new process to see the change.

    Raises:
        ValueError: none of *names*, ``run_options.markers`` and *all_tests*
            was given, or *all_tests* was given with names or a marker
            expression, which it would override.
        ValueError: two instances in *options* give one field name two
            values.
        otto.params.OptionsRegistrationError: an entry of *options* is a
            class or not a dataclass instance.
        otto.suite.selection.UnknownSelectionError: a name matches no test
            in any project although there were collected tests to search; the
            message carries did-you-mean suggestions and names each file
            that did not collect. No test has run, except when a table's
            record said a name was there and an edit its file's stat did
            not show took it away: then the error comes after the run.
        NoTestsMatchedError: no project had a test to run — no projects, no project
            carrying the marker, named tests the marker expression excludes,
            or no test universe to search at all, or every project was left out by
            scoping. ``not_searched`` and the message hold one line per project
            left out and why. Both this and
            ``UnknownSelectionError`` subclass ``ValueError``; catch
            ``UnknownSelectionError`` first to tell the typo case apart.
        otto.registry.RegistrationRefused: a test file or conftest
            registered something while loading.
        otto.coverage.config.DestinationError: :func:`prepare_run`'s preflight found a
            ``cov_dir`` or ``cov_report_dir`` destination that is not a directory,
            cannot be written, or is not empty without ``overwrite_*``.
        otto.params.OptionsValidationError: :func:`prepare_run` found ``cov_tickets_json``
            set with no ``[coverage.tickets]`` table configured.
        PytestPluginsError: a searched project's ``pytest_plugins`` names a
            plugin that is not installed; no session has started.
    """
    names = [n.strip() for n in names or [] if n.strip()]
    if all_tests and (names or run_options.markers):
        raise ValueError(
            "run_tests: all_tests runs every test, so it takes no names and no run_options.markers"
        )
    if not (names or run_options.markers or all_tests):
        raise ValueError(
            "run_tests needs at least one test name, run_options.markers, or all_tests=True"
        )

    import pytest

    from ..config.home import workspace_home
    from ..config.scope import announce_dropped, participating
    from ..output_dir import LIBRARY_TEST, materialize_output_dir, resolve_output_dir
    from ..params import use_options
    from .layout import ArtifactLayout

    layer = use_options(*(options or []))  # refuses a non-instance before anything runs
    opts = run_options
    # The stability report is written straight into the dir (even with JUnit
    # redirected), so the run creates it: a library run dir with its marker,
    # any other dir as a plain directory.
    log_dir = materialize_output_dir(resolve_output_dir(output_dir, entry=LIBRARY_TEST))
    log_dir.mkdir(parents=True, exist_ok=True)

    with layer, _session_context(log_dir) as session_ctx:
        # The context first, then its projects: an inherited context's snapshot, or
        # the library sentinel's, read once (the sentinel bootstraps lazily).
        projects = session_ctx.unscoped.projects
        # Where a run's files go (junit.xml vs junit_<project>.xml, per-project
        # dirs) is judged over every project with tests, before the participation
        # filter, so dropping one never flips a layout.
        multi = sum(_has_tests(r) for r in projects) > 1
        participation = participating(projects, ctx=session_ctx)
        announce_dropped(participation.dropped, verb="test", log=logger)
        not_searched = _not_searched(participation)
        searched = _collection_candidates(participation)
        if not searched:
            raise _no_tests(not_searched)
        # Before the preflight below, which may clear a destination.
        plugins = _project_pytest_plugins(searched)

        # Destination and tickets preflight: local checks only, so they fail
        # before the instrumentation scan. Check-only here: an overwrite
        # clear waits for the coverage decision, so a refused run never
        # empties a destination. The remote pre-clean waits for the first
        # session that is committed to running tests (_Sessions._before_tests).
        prepare_run(opts, dry_run=True)
        opts = resolve_coverage(opts, projects, command=_cov_command_label(opts, "otto test"))
        prepare_run(opts)
        session_ctx.cov_decision = bool(opts.cov)
        if opts.random_order:
            # One seed for every session of the run, said once: it is what
            # `--seed N` reproduces.
            if opts.seed is None:
                opts = dataclasses.replace(opts, seed=secrets.randbits(32))
            logger.info(
                "random test order, seed %s (reproduce with --seed %s)", opts.seed, opts.seed
            )

        # One workspace home for the table's read and write and every
        # session's bytecode and cache: each lookup resolves every project root.
        home = workspace_home()
        project_test_dirs = [p for r in projects for p in r.tests]
        runs: list[_ProjectRun] = []
        for project, known, project_plugins in zip(
            searched, _read_known(searched, home), plugins, strict=True
        ):
            default_junit = log_dir / (f"junit_{project.name}.xml" if multi else "junit.xml")
            if opts.results and multi:
                # A single explicit --results path would otherwise have every
                # project's session overwrite the last one's junit output. Fan
                # out from the same stem instead: PATH -> PATH_<project>.
                results_source = Path(opts.results)
                results_path = results_source.with_stem(f"{results_source.stem}_{project.name}")
            else:
                results_path = Path(opts.results) if opts.results else default_junit
            setup = _RunSetup(
                opts=opts,
                results_path=results_path,
                # The project layer whenever more than one project is searched, so
                # where a run's files go never depends on the cache. Each
                # session's own project.tests: it only collects there.
                layout=ArtifactLayout(
                    root=log_dir / project.name if multi else log_dir, test_roots=project.tests
                ),
                log_dir=log_dir,
                project_test_dirs=project_test_dirs,
            )
            runs.append(
                _ProjectRun(project=project, known=known, plugins=project_plugins, setup=setup)
            )
        sessions = _Sessions(
            projects, runs, names, opts, home, session_ctx, not_searched=not_searched
        )
        taking_part: list[tuple[_ProjectRun, _SessionOutcome]] = []
        in_flight: BaseException | None = None
        try:
            sessions.run()
        except BaseException as exc:
            in_flight = exc
            raise
        finally:
            # The projects whose session had a test to run; pytest's "no tests
            # collected" is no match in that project, not a failure of the run.
            taking_part = [
                (run, outcome)
                for run in runs
                if (outcome := run.outcome) is not None
                and outcome.rc != pytest.ExitCode.NO_TESTS_COLLECTED
            ]
            # The backstop. Every pytest-asyncio loop closed the hosts it
            # owned before it closed (OttoPlugin.pytest_fixture_setup), so
            # this should find nothing; anything left holds state no loop can
            # drive, and is dropped so the post-run phase reconnects it.
            from ..invocation import abandon_closed_loops

            abandon_closed_loops()
            # Tests that ran have their coverage collected even when a later
            # project's session then raises (a refused registration); an
            # interrupt means STOP: no further projects, no post-coverage.
            if sessions.interrupted is None and taking_part:
                _post_run_coverage_beside(
                    in_flight, projects, taking_part, log_dir, opts, sessions.pre_clean
                )
        if sessions.interrupted is not None:
            raise SystemExit(128 + sessions.interrupted)
        if not taking_part and sessions.failed is None:
            raise _no_tests(not_searched)

    outcomes = [outcome for _, outcome in taking_part]
    reports = [o.report for o in outcomes if o.report is not None]
    failed = [] if sessions.failed is None else [sessions.failed]
    if any(run.broken and run.outcome is None for run in runs):
        failed.append(1)
    return SuiteRunResult(
        # One decision over the whole run, as for one project: the worst pytest
        # code wins, and only a run with none is reported as unstable. A max
        # over per-project codes would let one project's "unstable" (3) hide
        # another's failure (1). A 1 is the threshold's to judge only when
        # every 1 in the run came from failed iterations.
        exit_code=_final_exit_code(
            max([o.rc for o in outcomes] + failed, default=0),
            any(o.unstable for o in outcomes),
            iteration_failures_only=1 not in failed
            and all(o.iteration_failures_only for o in outcomes if o.rc == 1),
        ),
        junit_paths=[run.setup.results_path for run, _ in taking_part if run.setup is not None],
        stability_report=reports[-1] if reports else None,
        stability_unstable=any(o.unstable for o in outcomes),
        output_dir=log_dir,
    )


def _refresh_tables(
    projects: "list[Project]", *, cold_only: bool = False
) -> "list[ProjectTable | None]":
    """Bring each of *projects*' tables in the test-names cache up to date, running nothing.

    Each project is refreshed as a run refreshes one it must search
    (:meth:`_Sessions.refresh`): a cold table (none, another pytest config
    or installation, past its TTL) is seeded by one whole-tree
    ``--collect-only`` session, and a warm one re-reads only what moved. A
    table that is current is left as it is; with *cold_only*, so is every
    warm one. Every table written is written as a run writes it.

    Returns the tables in the order of *projects*. ``None`` is a project whose
    table this could not bring up to date: its collection did not finish
    (logged, naming the project and why), or a directory it set out to list is
    still to be listed (a conftest at or under it failed to load), so it
    stays a candidate for the next collection.

    Raises:
        SystemExit: ``128 + signum`` when a session was interrupted.
        otto.registry.RegistrationRefused: a test file or conftest
            registered something while loading.
        PytestPluginsError: a project's ``pytest_plugins`` names a plugin
            that is not installed; no session has started.
    """
    from ..config.home import workspace_home

    plugins = _project_pytest_plugins(projects)
    home = workspace_home()
    runs = [
        _ProjectRun(project=r, known=k, plugins=p)
        for r, k, p in zip(projects, _read_known(projects, home), plugins, strict=True)
    ]
    sessions = _Sessions(projects, runs, [], _COLLECTING, home)
    tables: list[ProjectTable | None] = []
    for run in runs:
        before = run.known.classification
        if before.is_current or (cold_only and not before.whole_tree):
            tables.append(run.known.table)
            continue
        refreshed = sessions.refresh(run)
        if sessions.interrupted is not None:
            raise SystemExit(128 + sessions.interrupted)
        unlisted = set(before.candidate_dirs) & set(run.known.classification.candidate_dirs)
        tables.append(run.known.table if refreshed and not unlisted else None)
    return tables


@dataclasses.dataclass(frozen=True)
class Listing:
    """What :func:`selected_tests` collected: each project's selected tests, and how it went."""

    tests: "dict[str, list[SelectedTest]]"
    """Each project's selected tests, by project name, in collection order; a project no
    session collected (or whose collection did not finish) has none."""
    exit_code: int
    """``0``, or the exit code of a collection that could not finish (it was logged)."""
    projects: list[str] = dataclasses.field(default_factory=list)
    """The projects that take part, by name, in discovery order — one with no test directory
    included, one that does not take part not."""
    not_searched: list[str] = dataclasses.field(default_factory=list)
    """One notice per project left out, saying why and how to search it anyway."""


def selected_tests(
    names: list[str],
    *,
    markers: str = "",
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
) -> Listing:
    """Collect what *names* and *markers* select in the projects taking part, as a run would.

    A project that does not take part is not collected; :attr:`Listing.not_searched`
    says why, and nothing is logged.

    The sessions a run would start, each ``--collect-only``: the same
    decision over the test-names cache, the same pruned or whole-tree
    collections, and every table written back. Nothing runs: pytest imports
    the test files and conftests it collects, and no test, fixture or host
    is touched. With neither names nor *markers*, each project's whole tree is
    collected, so every file is read again.

    A project's libraries are imported once per process: after editing one,
    start a new process to see the change.

    The context is the installed one when there is one (it already carries the
    CLI's ``-I``/``-E``, so *include* and *exclude* are ignored); otherwise a
    :func:`lab_less_context` built from *include* and *exclude*, installed only
    for the duration of this call and never recorded as the run's options. A
    test file or conftest calling ``get_context()`` at import sees that
    lab-less context, the same as under a run.

    Raises:
        otto.suite.selection.UnknownSelectionError: a name no project that takes part
            holds, with did-you-mean suggestions and the not-searched lines.
        NoTestsMatchedError: a name with no collected test to suggest from,
            a marker expression that selects nothing, or no project takes
            part. The error carries the not-searched lines.
        otto.registry.RegistrationRefused: a test file or conftest
            registered something while loading.
        PytestPluginsError: a project that takes part names a plugin in its
            ``pytest_plugins`` that is not installed; no session has started.
    """
    # The composition root: importing it installs the initiator that composes
    # the run's projects when no run is installed (spec 2026-10-11
    # placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..run_context import reset_context, set_context, try_get_context

    ctx = try_get_context()
    token = None
    if ctx is None:
        ctx = lab_less_context(include=include, exclude=exclude)
        token = set_context(ctx)
    try:
        return _collect_listing(names, markers)
    finally:
        if token is not None:
            reset_context(token)


def _collect_listing(names: list[str], markers: str) -> Listing:
    """Run the ``--collect-only`` sessions of :func:`selected_tests` under its context."""
    from ..config.home import workspace_home
    from ..config.scope import participating
    from ..run_context import get_context

    names = [n.strip() for n in names if n.strip()]
    ctx = get_context()
    projects = ctx.unscoped.projects
    participation = participating(projects, ctx=ctx)
    not_searched = _not_searched(participation)
    searched = _collection_candidates(participation)
    plugins = _project_pytest_plugins(searched)
    home = workspace_home()
    known = _read_known(searched, home)
    runs = [
        _ProjectRun(project=r, known=k, plugins=p)
        for r, k, p in zip(searched, known, plugins, strict=True)
    ]
    sessions = _Sessions(
        projects, runs, names, RunOptions(markers=markers), home, not_searched=not_searched
    )
    sessions.run()
    if sessions.interrupted is not None:
        raise SystemExit(128 + sessions.interrupted)
    tests = {run.project.name: run.outcome.selected for run in runs if run.outcome is not None}
    if markers and sessions.failed is None and not any(tests.values()):
        raise _no_tests(not_searched)
    return Listing(
        tests=tests,
        # No stability verdict in a listing, but the same code mapping as a run.
        exit_code=_final_exit_code(sessions.failed or 0, unstable=False),
        projects=[p.name for p in participation.kept],
        not_searched=not_searched,
    )
