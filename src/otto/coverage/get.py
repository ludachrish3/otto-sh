"""``otto cov get`` as a library call: retrieve the lab's coverage now.

Every rule ``otto cov get`` applies lives here, so ``import otto`` callers get
the CLI's behaviour exactly: the tier and ticket rules, the instrumentation
refusal, the repository preflight, the destination, the committed manual
store and the scoped clean. Collection itself is
:func:`~otto.coverage.collect.collect_coverage`, the engine ``otto test --cov``
shares, called unchanged.
"""

from pathlib import Path
from typing import TYPE_CHECKING

from .errors import CoverageInputError

if TYPE_CHECKING:
    from ..config.project import Project
    from .reports import GetReport


def _resolve_tester(name: str | None, email: str | None, root: Path) -> dict[str, str]:
    """Resolve tester identity for a manual capture (spec decision 15).

    ``name`` defaults to ``otto.utils.invoking_user_label``; ``email`` defaults to
    ``git config user.email`` read *in the project's checkout* (so the identity comes
    from the project being tested, not whatever git repository the process CWD happens to
    be in) and is omitted entirely (not annotated empty) when the key is
    unset or ``git config`` itself fails. Caller-supplied values always win
    over both defaults.

    Note ``config_value`` runs WITHOUT ``--local``, so a *root* that is not
    a git repository still reads ``~/.gitconfig`` and answers rc 0 — the
    NotAGitRepoError arm below is defensive, not a path a non-repository takes.
    Reading the ambient identity there is the intended behaviour (it is the
    human running the capture), so this does not want narrowing.

    A MISSING git propagates instead: "otto cannot run git" is an
    environment error, not evidence that the tester has no email, and
    swallowing it here is what let it be reported as the latter. In the
    ``cov get`` flow it is unreachable anyway — the ``head_commit`` preflight
    has already proven git runs — so the top-level caller is the right place
    for the case where it is not.
    """
    from ..utils import invoking_user_label
    from .capture.gitio import GitCommandFailedError, NotAGitRepoError, config_value

    resolved_name = name or invoking_user_label()
    resolved_email = email
    if not resolved_email:
        try:
            resolved_email = config_value(root, "user.email")
        except (NotAGitRepoError, GitCommandFailedError):
            resolved_email = None

    tester: dict[str, str] = {"name": resolved_name}
    if resolved_email:
        tester["email"] = resolved_email
    return tester


async def get_coverage(
    *,
    output_dir: Path | None = None,
    tier: str | None = None,
    ticket: str | None = None,
    note: str | None = None,
    tester_name: str | None = None,
    tester_email: str | None = None,
    clean: bool = False,
    projects: "list[Project] | None" = None,
) -> "GetReport":
    """Fetch the lab's coverage now and produce one capture per (host, product).

    Refuses, in this order and before any host is touched: no ``[coverage]``
    section or a malformed ``hosts`` selector
    (:class:`~otto.config.coverage_settings.CoverageConfigError`); a selector
    matching no host a coverage walk includes
    (:class:`~otto.coverage.errors.NoCoverageHostsError`, chaining the host
    walk's :class:`~otto.config.scope.EmptySelectionError`); an
    unknown or ambiguous *tier*, or a manual-kind tier with no *ticket*
    (:class:`~otto.coverage.errors.CoverageInputError` naming the field);
    nothing instrumented
    (:class:`~otto.coverage.errors.CoverageNotInstrumentedError`); a project root that
    is not a git checkout
    (:class:`~otto.coverage.capture.gitio.GitUnavailableError`); an output
    directory still holding counters not yet captured from a collection at
    another tier or commit (``CoverageInputError``, ``field="output_dir"``).
    After collection, no capture produced is
    :class:`~otto.coverage.errors.NoCoverageDataError`.

    With no *output_dir*, the counters and captures go to the run's output
    directory, else to this process's ``cov/<ts>_get/`` run dir under the
    default xdir, ``$OTTO_HOME/otto-xdir``
    (:func:`otto.output_dir.resolve_output_dir`), resolved after every
    validation above, so a refused call creates nothing.

    A manual-kind tier's captures are also written into the project's committed
    manual store, attributed to *tester_name*/*tester_email* (defaults: the
    current user, and ``git config user.email`` in the project's checkout). With
    *clean*, the counters of exactly the (host, product) pairs that captured
    are cleared afterwards; a failed reset does not raise — the captures are
    written — it makes the report not ok.

    When some products fail to capture, the others are still kept: their
    manual-store copies are written and, with *clean*, their pairs cleared
    (that clean's report rides on the error's ``clean``), and then the
    :class:`~otto.coverage.errors.CoverageCaptureError` propagates. The failed
    products' counters stay on the host for the next ``otto cov get``.
    """
    from ..config.coverage_settings import (
        get_cov_config,
        get_cov_project,
        load_hosts_pattern,
        missing_cov_config_error,
    )
    from ..config.scope import EmptySelectionError
    from ..declared import unscoped_projects
    from ..fleet import all_hosts
    from ..output_dir import LIBRARY_COV_GET, materialize_output_dir, resolve_output_dir
    from . import collect
    from .capture.gitio import head_commit
    from .capture.model import Capture
    from .capture.store_dir import write_manual_capture
    from .errors import CoverageCaptureError, NoCoverageDataError, NoCoverageHostsError
    from .instrumentation import decide_coverage, detect
    from .reports import GetReport
    from .tiers import load_tiers, resolve_get_tier

    if projects is None:
        # The composition root: importing it installs the initiator that composes
        # the run's projects when no run is installed (spec 2026-10-11
        # placement-and-phases §3.12).
        from .. import bootstrap

        del bootstrap
        projects = unscoped_projects()
    cov_config = get_cov_config(projects)
    cov_project = get_cov_project(projects)
    if not cov_config or cov_project is None:
        raise missing_cov_config_error(projects)
    try:
        hosts = list(
            all_hosts(
                pattern=load_hosts_pattern(cov_config), include_containers=True, allow_empty=False
            )
        )
    except EmptySelectionError as e:
        # The refusal is this caller's: the walk yields nothing on an empty
        # selection, and ``[coverage].hosts`` is typed, so it asks for it.
        # The flag-free wording, naming coverage as the walker: no coverage
        # call takes the membership flags, so the library advice to pass one
        # cannot be followed by a caller of get_coverage either.
        raise NoCoverageHostsError(e.cli_message(walker="coverage")) from e

    resolved = resolve_get_tier(tiers=load_tiers(cov_config, root=cov_project.root), name=tier)
    if resolved.kind == "manual" and not ticket:
        raise CoverageInputError(
            f"tier {resolved.name!r} is a manual-kind tier and requires a ticket", field="ticket"
        )
    decide_coverage(True, detect(hosts), cov_config_missing=None, command="otto cov get")
    head_commit(cov_project.root)

    from .. import layout

    run_dir = materialize_output_dir(resolve_output_dir(output_dir, entry=LIBRARY_COV_GET))
    cov_dir = layout.cov_dir(run_dir.resolve())

    tester = (
        _resolve_tester(tester_name, tester_email, cov_project.root)
        if resolved.kind == "manual"
        else None
    )
    try:
        result = await collect.collect_coverage(
            cov_dir,
            projects=projects,
            tier=resolved,
            ticket=ticket,
            note=note,
            tester=tester,
            clean_after_fetch=False,
        )
    except CoverageCaptureError as e:
        # Keep what did capture before the failure propagates.
        if resolved.kind == "manual":
            for path in e.result.written:
                write_manual_capture(Capture.load(path), cov_project.root)
        if clean and e.result.captured:
            e.clean = await collect.clean_coverage(projects=projects, pairs=e.result.captured)
        raise
    if not result.captures_written:
        searched = ", ".join(key.label for key in sorted(result.product_dirs))
        where = f"searched: {searched}" if searched else "no products produced captures"
        raise NoCoverageDataError(f"no .gcda counters retrieved from any product ({where})")

    manual = []
    if resolved.kind == "manual":
        manual = [
            write_manual_capture(Capture.load(path), cov_project.root)
            for path in result.captures_written
        ]

    clean_report = None
    if clean:
        clean_report = await collect.clean_coverage(
            projects=projects, pairs=result.produce.captured
        )

    return GetReport(
        cov_dir=cov_dir,
        tier=resolved.name,
        captures=list(result.captures_written),
        manual_captures=manual,
        clean=clean_report,
    )
