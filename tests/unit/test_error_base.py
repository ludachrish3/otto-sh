"""The OttoError invariant: every public exception otto DEFINES is an OttoError.

Converts the churn-and-design review's "every subsystem names its outcome
convention" policy into a gate: each public exception class keeps its original
stdlib root (so existing ``except ValueError`` / ``except RuntimeError``
handlers stay correct) while also subclassing :class:`otto.errors.OttoError`,
so one ``except OttoError`` clause catches all of them at once.

DEFINES, not raises. otto also raises plain stdlib exceptions at several
hundred sites — rejecting an argument with a bare ``ValueError`` is ordinary
and is not going to change — so ``except OttoError`` means "one of otto's
named failures", never "anything otto raised". The gate is scoped to the
claim that is actually true; the docstrings that claimed the wider one have
been corrected.

Four properties, and the last two exist because the first two together let a
new error through. The sweep proves a class reaches ``OttoError``; ``CASES``
proves a class keeps its stdlib root. But nothing made a NEW class appear in
``CASES``, and a ``CASES`` row declaring bare ``Exception`` asserts nothing —
every exception is an ``Exception``. So ``class FooError(OttoError)`` passed
both while being uncatchable by any ``except ValueError`` in a caller's code,
and ``(FooError, Exception)`` "fixed" it without changing anything. Eight
classes genuinely have no stdlib root; they are now listed by name, which is
what lets the assertion fail for the ninth.

This file owns the RAISES half of the convention. The RETURNS half — public
API returns a Result-family value, never a bare ``Status`` — is gated by
``.ast-grep/rules/no-bare-status-return.yml`` (run by ``make lint-arch``).
Both are documented in ``docs/architecture/utilities/results.md``.
"""

import builtins

import pytest

from otto._agent_skills import SkillInstallError
from otto.bootstrap import BootstrapError, DependencyError, ProjectScopeError
from otto.check.errors import CheckCommandFailedError, CheckHostUnreachableError
from otto.config.coverage_settings import CoverageConfigError
from otto.config.scope import DuplicateProjectError, EmptySelectionError, HostOutOfScopeError
from otto.coverage.capture.gcov_run import GcovOutputError
from otto.coverage.capture.gitio import (
    GitCommandFailedError,
    GitMissingError,
    GitUnavailableError,
    NotAGitRepoError,
)
from otto.coverage.config import DestinationError
from otto.coverage.embedded_finish import FinishError
from otto.coverage.errors import (
    CaptureCommitError,
    CaptureFailedError,
    CoverageCaptureError,
    CoverageCleanError,
    CoverageDataMismatchError,
    CoverageInputError,
    CoverageNotInstrumentedError,
    CoverageToolVersionError,
    NoCoverageDataError,
    NoCoverageHostsError,
    PairingError,
)
from otto.coverage.fetcher.failures import ProductFetchError
from otto.coverage.overrides import OverrideConfigError
from otto.coverage.stamp_guard import StampError
from otto.coverage.tickets import TicketConfigError
from otto.creds.errors import CredsConstructionError, CredsError
from otto.docker.build import DockerImageConfigError
from otto.docker.observe import DockerVerbError
from otto.docker.resolve import UseCaseResolutionError
from otto.env import (
    EnvBuildError,
    EnvExistsError,
    EnvOttoSpecError,
    EnvSelfRebuildError,
    EnvUninstallableProjectError,
)
from otto.env.backends import UvNotFoundError
from otto.errors import (
    EnsureStateError,
    FieldError,
    InvalidOptionError,
    OttoError,
    describe_refused,
)
from otto.host.app_shell import (
    AppShellActiveError,
    AppShellExitedError,
    AppShellLaunchError,
    AppShellStatusError,
    AppShellTimeoutError,
    ParseMismatch,
)
from otto.host.connections import TermBackendError, TermConstructionError
from otto.host.construction import HostValidationError
from otto.host.errors import (
    CommandValueError,
    ConsoleError,
    ConsoleLoggedInError,
    ContainerNotRunningError,
    CoverageToolMissingError,
    HopCycleError,
    HostDirectoryError,
    HostKeyChangedError,
    HostKeyNotCertifiedError,
    HostKeyRefusedError,
    HostKeyRevokedError,
    HostUnreachableError,
    KnownHostsError,
    KnownHostsUnwritableError,
    MountNotFoundError,
    PasswordRefusedError,
    RawLandingError,
    SessionNameInUseError,
    SessionSetupError,
    StageCollisionError,
    StagingRefusedError,
    SwitchedSessionEndedError,
    UnknownHopError,
    UnsupportedOnUserlandError,
    UnsupportedOptionError,
    UntypableCommandError,
)
from otto.host.gcovformat import StringOverrunError
from otto.host.login_proxy import LoginProxyError
from otto.host.loop_owner import HostLoopError, HostLoopForcedError
from otto.host.power import PowerConstructionError, PowerControlError
from otto.host.recursive_transfer import ListingError
from otto.host.targeting import UnknownHostError
from otto.host.telnet import ReadGateClosed
from otto.host.transfer.nc import (
    NcListenerAnswerError,
    NcListenerExitedError,
    NcListenerToolError,
    NcPortRungError,
    NcPortSharedError,
    NcRungToolError,
)
from otto.host.transfer.registry import TransferBackendError, TransferConstructionError
from otto.host.transport import HopTransportTornDownError
from otto.init.errors import InitInputError
from otto.instruction_catalog import ProjectInstructionError
from otto.inventory import (
    BareReferenceRefused,
    InventoryConstructionError,
    InventoryDataError,
    InventoryError,
    InventoryKeyError,
    InventoryUnreachableError,
)
from otto.labs.errors import (
    LabNotFoundError,
    LabRepositoryError,
    LabSourceConstructionError,
    LabUnavailableError,
)
from otto.lifecycle import SyncPhaseInterrupt
from otto.link.derive import SeveralInterfacesError
from otto.link.hostio import (
    HostRepairError,
    ImpairmentRefusedError,
    ImpairmentRestoreError,
    MisnamedError,
    NetworkNotEnteredError,
)
from otto.link.manage import (
    LinkCommandFailedError,
    LinkHostUnreachableError,
    LinkNotMeasuredError,
)
from otto.link.receive import CommandRejectedError, ReceiveUnsupportedError
from otto.link.sitecore import UnfinishedCleanupError
from otto.monitor.archive_edit import ArchiveLockedError
from otto.monitor.db import UnsupportedDBError
from otto.monitor.errors import (
    CollectionStoppedError,
    DashboardBuildMissingError,
    MonitorInputError,
    MonitorTlsError,
    NoMonitorableHostsError,
    ReviewSourceError,
)
from otto.monitor.event_ops import EventChanged, EventValidationError, IdsExhausted
from otto.monitor.review_source import (
    NotSwitchable,
    SourceChanged,
    UnknownSessionError,
    UploadTooLarge,
    ViewOnly,
)
from otto.params import (
    OptionsCollisionError,
    OptionsNotAvailableError,
    OptionsRegistrationError,
    OptionsValidationError,
)
from otto.project.orchestrator import InactiveRequiredDependencyError
from otto.registry import DuplicateRegistration, IncompleteRegistration, RegistrationRefused
from otto.reservations.check import (
    MissingReservationError,
    ReservationBackendError,
    ReservationConstructionError,
)
from otto.result import CommandNotRunError, HostCommandError
from otto.session import (
    DependencyRefusedError,
    InstructionInactiveError,
    LabBuildError,
    LoggingLevelsConflictError,
    ProjectLoadError,
    ProjectSelectionError,
)
from otto.suite._retry import RetryAttemptTimeoutError
from otto.suite.run import NoTestsMatchedError
from otto.suite.selection import UnknownSelectionError
from otto.templating.errors import (
    RenderCancelled,
    RenderError,
    TemplatingError,
    TemplatingUnavailableError,
)
from otto.tunnel.discovery import TunnelNotMeasuredError
from otto.tunnel.records import TunnelScanFailedError
from otto.tunnel.socat import NoFreePortError
from otto.utils import WaitTimeoutError
from tests._fixtures.paths import CHECKOUT_ROOT

CASES: list[tuple[type[BaseException], type[BaseException]]] = [
    (BootstrapError, Exception),
    (DependencyError, Exception),
    (ProjectScopeError, Exception),
    (DuplicateProjectError, Exception),
    (InactiveRequiredDependencyError, Exception),
    (ProjectInstructionError, Exception),
    (OptionsCollisionError, Exception),
    (OptionsRegistrationError, ValueError),
    (OptionsValidationError, ValueError),
    (StringOverrunError, ValueError),
    (DestinationError, ValueError),
    (OptionsNotAvailableError, LookupError),
    (EmptySelectionError, ValueError),
    (UvNotFoundError, FileNotFoundError),
    (EnvExistsError, RuntimeError),
    (EnvBuildError, RuntimeError),
    (EnvSelfRebuildError, RuntimeError),
    (EnvUninstallableProjectError, ValueError),
    (EnvOttoSpecError, ValueError),
    # A settings error like the model-level ones, which are pydantic
    # ValidationErrors — so an `except ValueError` around config loading
    # catches a cross-project [logging.levels] conflict too.
    (LoggingLevelsConflictError, ValueError),
    (GitUnavailableError, RuntimeError),
    (GitMissingError, RuntimeError),
    (NotAGitRepoError, RuntimeError),
    (GitCommandFailedError, RuntimeError),
    (EnsureStateError, RuntimeError),
    (FieldError, Exception),
    (InvalidOptionError, ValueError),
    (MonitorInputError, Exception),
    (InitInputError, Exception),
    (ProjectSelectionError, ValueError),
    (ProjectLoadError, Exception),
    (LabBuildError, Exception),
    (DependencyRefusedError, Exception),
    (InstructionInactiveError, Exception),
    (ReviewSourceError, Exception),
    (NoMonitorableHostsError, Exception),
    (MonitorTlsError, Exception),
    (CollectionStoppedError, Exception),
    (CoverageToolVersionError, RuntimeError),
    (CoverageConfigError, ValueError),
    (CoverageNotInstrumentedError, ValueError),
    (NoCoverageDataError, ValueError),
    (CaptureCommitError, RuntimeError),
    (CaptureFailedError, RuntimeError),
    (CoverageDataMismatchError, RuntimeError),
    (CoverageInputError, ValueError),
    (NoCoverageHostsError, ValueError),
    (CoverageCleanError, RuntimeError),
    (CoverageCaptureError, RuntimeError),
    (ProductFetchError, RuntimeError),
    (PairingError, ValueError),
    (GcovOutputError, ValueError),
    (OverrideConfigError, ValueError),
    (TicketConfigError, ValueError),
    (StampError, Exception),
    (FinishError, Exception),
    (CredsError, Exception),
    (CredsConstructionError, ValueError),
    (UseCaseResolutionError, ValueError),
    (DockerVerbError, ValueError),
    (DockerImageConfigError, ValueError),
    (ParseMismatch, ValueError),
    (HostValidationError, ValueError),
    (HostUnreachableError, RuntimeError),
    (HostCommandError, RuntimeError),
    (PasswordRefusedError, RuntimeError),
    (StagingRefusedError, RuntimeError),
    (CommandValueError, RuntimeError),
    (HostDirectoryError, ValueError),
    (NcPortRungError, RuntimeError),
    (NcRungToolError, RuntimeError),
    (ContainerNotRunningError, RuntimeError),
    (CoverageToolMissingError, RuntimeError),
    (MountNotFoundError, ValueError),
    (ListingError, ValueError),
    (UnsupportedOnUserlandError, RuntimeError),
    (UntypableCommandError, ValueError),
    (StageCollisionError, ValueError),
    (SessionNameInUseError, ValueError),
    (UnsupportedOptionError, RuntimeError),
    (RawLandingError, RuntimeError),
    (SwitchedSessionEndedError, RuntimeError),
    (HopTransportTornDownError, RuntimeError),
    (HostLoopError, RuntimeError),
    (HostLoopForcedError, RuntimeError),
    (AppShellActiveError, RuntimeError),
    (AppShellExitedError, RuntimeError),
    (AppShellLaunchError, RuntimeError),
    (AppShellStatusError, RuntimeError),
    (AppShellTimeoutError, TimeoutError),
    (WaitTimeoutError, TimeoutError),
    (LoginProxyError, ConnectionError),
    (SessionSetupError, ConnectionError),
    (HostKeyChangedError, ConnectionError),
    (HostKeyRevokedError, ConnectionError),
    (HostKeyNotCertifiedError, ConnectionError),
    (HostKeyRefusedError, ConnectionError),
    (KnownHostsUnwritableError, ConnectionError),
    (KnownHostsError, ConnectionError),
    (ConsoleError, ConnectionError),
    (ConsoleLoggedInError, ConnectionError),
    (NcPortSharedError, ConnectionError),
    (NcListenerExitedError, ConnectionError),
    (NcListenerToolError, ConnectionError),
    (NcListenerAnswerError, ConnectionError),
    (ReadGateClosed, ConnectionError),
    (LabRepositoryError, Exception),
    (LabNotFoundError, Exception),
    (LabUnavailableError, Exception),
    (LabSourceConstructionError, ValueError),
    (TermBackendError, Exception),
    (TermConstructionError, ValueError),
    (TransferBackendError, Exception),
    (TransferConstructionError, ValueError),
    (InventoryError, Exception),
    (InventoryKeyError, Exception),
    (InventoryDataError, Exception),
    (InventoryUnreachableError, Exception),
    (BareReferenceRefused, Exception),
    (InventoryConstructionError, ValueError),
    (TemplatingError, Exception),
    (TemplatingUnavailableError, Exception),
    (RenderError, Exception),
    (RenderCancelled, Exception),
    (PowerControlError, Exception),
    (PowerConstructionError, ValueError),
    (ArchiveLockedError, RuntimeError),
    (UnsupportedDBError, RuntimeError),
    (DashboardBuildMissingError, RuntimeError),
    (EventValidationError, ValueError),
    (EventChanged, Exception),
    (IdsExhausted, ValueError),
    (SourceChanged, Exception),
    (ViewOnly, Exception),
    (NotSwitchable, Exception),
    (UploadTooLarge, Exception),
    (UnknownSessionError, LookupError),
    # A lookup miss, as a host lookup always was: an existing `except KeyError`
    # still catches a host outside the run's scope.
    (HostOutOfScopeError, KeyError),
    (UnknownHostError, KeyError),
    # The hop walk's failures keep the roots their raises always had.
    (HopCycleError, ValueError),
    (UnknownHopError, KeyError),
    (ReservationBackendError, Exception),
    (ReservationConstructionError, ValueError),
    (MissingReservationError, Exception),
    (CommandNotRunError, RuntimeError),
    (NoTestsMatchedError, ValueError),
    (RetryAttemptTimeoutError, TimeoutError),
    (UnknownSelectionError, ValueError),
    (TunnelScanFailedError, RuntimeError),
    (TunnelNotMeasuredError, RuntimeError),
    (NoFreePortError, RuntimeError),
    (LinkHostUnreachableError, RuntimeError),
    (SeveralInterfacesError, ValueError),
    (HostRepairError, RuntimeError),
    (ImpairmentRestoreError, RuntimeError),
    (LinkCommandFailedError, RuntimeError),
    (NetworkNotEnteredError, RuntimeError),
    (MisnamedError, RuntimeError),
    (CommandRejectedError, RuntimeError),
    (UnfinishedCleanupError, RuntimeError),
    (ReceiveUnsupportedError, ValueError),
    (ImpairmentRefusedError, ValueError),
    (LinkNotMeasuredError, RuntimeError),
    (CheckHostUnreachableError, RuntimeError),
    (CheckCommandFailedError, RuntimeError),
    (RegistrationRefused, ValueError),
    (DuplicateRegistration, ValueError),
    (IncompleteRegistration, ValueError),
    (SkillInstallError, Exception),
]


DELIBERATELY_ROOTLESS: frozenset[type[BaseException]] = frozenset(
    {
        # Nothing generic to keep: these never existed as a stdlib type a
        # caller could already be catching, so `Exception` in CASES is their
        # honest answer rather than an unfilled slot. Listing them is what
        # makes the `is not Exception` assertion below able to fail: every
        # exception IS an Exception, so an undeclared `(Foo, Exception)` row
        # asserts nothing at all.
        BootstrapError,
        DependencyError,
        ProjectScopeError,
        DuplicateProjectError,
        # The gcov stamp guard's verdict (and finish's, which extends it): a
        # binary and its notes disagree. Otto's own check, never a stdlib type.
        StampError,
        FinishError,
        # The shared base for every input refusal that names its offending
        # field (DockerVerbError, CoverageInputError): no stdlib type ever
        # carried a `.field` attribute, so Exception is its honest root —
        # each concrete subclass still declares its own ValueError/RuntimeError.
        FieldError,
        # The monitor library's refusals: two are FieldError subclasses (so
        # they share its rootlessness), and the other two (a selection with
        # nothing otto can sample; TLS settings that cannot be served) are
        # otto's own concept of the monitor's inputs and settings, never a
        # stdlib type a caller was already catching.
        MonitorInputError,
        ReviewSourceError,
        NoMonitorableHostsError,
        MonitorTlsError,
        # A live run's collection that died: a run outcome, not an input,
        # and otto's own, never a stdlib type a caller was already catching.
        CollectionStoppedError,
        # A revert that found the event in another state than it expected
        # (#929): otto's own compare-then-write verdict, answered as a 409 by
        # the dashboard route, never a stdlib type a caller was already catching.
        EventChanged,
        # A review source's write and upload refusals (#958): a write against a
        # source the server no longer serves, an event id two events share, an
        # upload to a source no upload replaces, an upload past the limit. Each
        # is otto's own verdict on its served source, answered by its own
        # dashboard status, never a stdlib type a caller was already catching.
        SourceChanged,
        ViewOnly,
        NotSwitchable,
        UploadTooLarge,
        # The init library's input refusal: a FieldError subclass, rootless like its base.
        InitInputError,
        # otto.session's refusals: a run that cannot start because of otto's
        # own configuration (a project that fails to load, a lab that cannot be
        # built, an unmet project requirement, an inactive project's instruction) —
        # otto's concepts, never a stdlib type a caller was already catching.
        # LabBuildError is a FieldError subclass, rootless like its base.
        ProjectLoadError,
        LabBuildError,
        DependencyRefusedError,
        InstructionInactiveError,
        # A contradictory ACTIVATION configuration: the labs drop a provider
        # while a kept project requires it. Sits beside ProjectScopeError above
        # for the same reason it has no stdlib root — the project layer's
        # "these declarations cannot work together" failures are otto's own
        # concept, never a ValueError a caller was already catching.
        InactiveRequiredDependencyError,
        # A project instruction DECLARED in a way the table refuses, and
        # two projects declaring the same flag from different classes. Both
        # are the same project-layer "these declarations cannot work
        # together" concept as the two above, raised while otto builds
        # its own command table -- never a ValueError a caller could
        # already have been catching.
        ProjectInstructionError,
        OptionsCollisionError,
        LabRepositoryError,
        LabNotFoundError,
        # A lab its data or a failed source marks unavailable (lab templating,
        # #1176) is the lab-repository pair's own concept, rootless with it.
        LabUnavailableError,
        # The term and transfer backends' shared bases: a backend that could
        # not be built is otto's own concept; each construction error beneath
        # keeps ValueError, the root the registry's lookup always raised.
        TermBackendError,
        TransferBackendError,
        # "the inventory backend could not answer" and "it does not hold that
        # key" sit beside the lab-repository pair above for the same reason:
        # a data SOURCE otto only reads is otto's own concept. KeyError was
        # considered and rejected for InventoryKeyError — an inventory key is
        # not a mapping subscript, and KeyError's repr-quoting str() would
        # mangle every message this class exists to carry.
        InventoryError,
        InventoryKeyError,
        # Lab templating's typed inventory failures sit under that pair and
        # keep its rootlessness: inventory data that is wrong, a source that
        # cannot be reached and a bare reference a project refuses (D1) are
        # all otto's own concepts, never a stdlib error a caller was already
        # catching.
        InventoryDataError,
        InventoryUnreachableError,
        BareReferenceRefused,
        # A creds store's failure (I/O, parse, network, auth, a bad entry) is
        # the same "otto's own concept" as the inventory pair above — no
        # stdlib type otto ever raised for this before the store existed.
        CredsError,
        # A Jsonnet template that cannot be rendered (no binding on this
        # platform, a render that failed, or one its operation cancelled
        # before the evaluator ran) is otto's own concept too: no
        # stdlib type otto raised for it before templating existed.
        TemplatingError,
        TemplatingUnavailableError,
        RenderError,
        RenderCancelled,
        ReservationBackendError,
        MissingReservationError,
        # A host's power control that could not be set up or could not act:
        # a lab's power controller is otto's own concept, like the backends
        # above; the construction error beneath keeps ValueError.
        PowerControlError,
        # An agent-skills install or check that refuses (a foreign skill, a
        # symlinked parent, no symlink support): otto's own policy over the
        # files it ships, never a stdlib error a caller was already catching.
        SkillInstallError,
    }
)


@pytest.mark.parametrize(("cls", "stdlib_root"), CASES, ids=[cls.__name__ for cls, _ in CASES])
def test_public_exception_is_ottoerror_and_keeps_stdlib_root(cls, stdlib_root):
    """Re-parenting added OttoError without disturbing the original stdlib root."""
    assert issubclass(cls, OttoError)
    assert issubclass(cls, stdlib_root)
    assert stdlib_root is not Exception or cls in DELIBERATELY_ROOTLESS, (
        f"{cls.__name__} declares a stdlib_root of bare Exception, which every "
        "exception satisfies — give it the root it actually keeps, or add it to "
        "DELIBERATELY_ROOTLESS to say it has none on purpose"
    )


def test_sync_phase_interrupt_stays_outside_ottoerror():
    """SyncPhaseInterrupt must never join the OttoError (Exception) hierarchy.

    It is raised by :func:`otto.lifecycle.sync_phase`'s signal handler and must
    never be swallowed by ``except Exception`` — an Exception-rooted OttoError
    base would break the ``128 + signum`` exit contract. It is the documented
    exception to the OttoError rule.
    """
    assert not issubclass(SyncPhaseInterrupt, OttoError)
    assert issubclass(SyncPhaseInterrupt, KeyboardInterrupt)


# The enumerated CASES above pin the KNOWN classes; this sweep is the
# completeness half of the gate — a future public exception added without
# OttoError fails here, not in review prose (the repository's own history says
# ungated conventions decay).

_STDLIB_EXCEPTION_SEEDS = frozenset(
    name
    for name, obj in vars(builtins).items()
    if isinstance(obj, type) and issubclass(obj, BaseException)
)

_SWEEP_EXCLUSIONS = frozenset(
    {
        # KeyboardInterrupt by signal contract — see test above.
        "SyncPhaseInterrupt",
        # A control-flow signal, not an error: the completion shim raises it to
        # say "hand this TAB to the full path", and otto._shim_complete may
        # import nothing of otto (the per-TAB import budget), so OttoError is
        # unreachable there by design. Caught in-module; never escapes.
        "Handover",
        # The completion refresher's per-build deadline, raised from SIGALRM
        # possibly mid-import of an init module: a BaseException on purpose,
        # in otto.errors.UNCONTAINABLE, so no containment seam and no
        # `except Exception` absorbs it. Never an error a caller handles.
        "RefreshTimeout",
        # confirm_live's "what was sent is gone, probe again" signal: a read
        # raises it in place of the timeout it would otherwise raise (a
        # TimeoutError subclass, so a reader that knows nothing of it still
        # sees a timeout). Caught in confirm_live's loop; never escapes.
        "ProbeAgain",
        # read_json_file's decode signal. otto.models.base is the leaf that
        # imports no other otto module, so OttoError is unreachable there by
        # design. Both callers (JsonFileSource.read and the lab reader in
        # otto.labs.documents) re-raise it as their domain error; it never
        # escapes.
        "JsonFileError",
        # plt32_to_pc32.py's format refusal. The script ships with the C library
        # and runs on its own on old build hosts (Python 3.6, stdlib only, no
        # otto installed), so OttoError is unreachable there by design. main()
        # catches it and exits 2 with its message; it never escapes.
        "NotAModuleError",
    }
)


def _import_aliases(tree) -> dict[str, str]:
    """``{local name: original name}`` for this module's ``from X import Y as Z``.

    Load-bearing: bases are resolved by NAME, so without this
    ``from ..errors import OttoError as _Base`` then ``class E(_Base)`` is
    invisible to BOTH sweeps below — the class is public and OttoError-rooted
    at runtime, but ``_Base`` is neither a stdlib seed nor a known family
    member, so it never joins the family and never has to declare anything.
    """
    import ast

    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
    return aliases


def _base_names(node, aliases: dict[str, str]) -> set[str]:
    import ast

    names: set[str] = set()
    for base in node.bases:
        if isinstance(base, ast.Name):
            names.add(aliases.get(base.id, base.id))
        elif isinstance(base, ast.Attribute):
            names.add(base.attr)
    return names


def _sweep_src() -> tuple[set[str], set[str], dict[str, str]]:
    """``(family, rooted, file_by_class)`` for every class under ``src/otto``.

    Statically walks every module and fixpoints the exception family from the
    stdlib seeds (so grandchildren like ``DependencyError(BootstrapError)``
    count), then fixpoints which of those reach ``OttoError``.
    """
    import ast

    src = CHECKOUT_ROOT / "src" / "otto"
    assert src.is_dir(), src

    bases_by_class: dict[str, set[str]] = {}
    file_by_class: dict[str, str] = {}
    collisions: list[str] = []
    for py in sorted(src.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        aliases = _import_aliases(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.bases:
                rel = str(py.relative_to(src))
                if node.name in bases_by_class:
                    collisions.append(f"{node.name} ({file_by_class[node.name]} and {rel})")
                bases_by_class.setdefault(node.name, _base_names(node, aliases))
                file_by_class.setdefault(node.name, rel)
    # Resolution is by bare name across the whole tree, so the FIRST definition
    # of a duplicated name wins and the second becomes invisible — a non-
    # exception `Product` would hide an exception `Product` from every gate
    # here. There are no duplicates today; this keeps that a fact rather than
    # a comment, since the failure mode is silence.
    assert not collisions, f"class names must be unique across src/otto: {sorted(collisions)}"

    # Fixpoint 1: which classes are exception-family?
    family: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, bases in bases_by_class.items():
            if name not in family and bases & (_STDLIB_EXCEPTION_SEEDS | family):
                family.add(name)
                changed = True

    # Fixpoint 2: which of those reach OttoError?
    rooted: set[str] = {"OttoError"}
    changed = True
    while changed:
        changed = False
        for name in family:
            if name not in rooted and bases_by_class[name] & rooted:
                rooted.add(name)
                changed = True

    return family, rooted, file_by_class


def test_every_public_exception_in_src_is_ottoerror_rooted():
    """AST sweep: no public Exception-family class under src/otto escapes OttoError.

    Requires each PUBLIC member of the family to reach ``OttoError`` through
    its base chain or appear in the explicit exclusion list. Private
    (``_``-prefixed) classes are internal control-flow signals and exempt.
    """
    family, rooted, file_by_class = _sweep_src()
    offenders = sorted(
        f"{name} ({file_by_class[name]})"
        for name in family
        if not name.startswith("_")
        and name not in rooted
        and name not in _SWEEP_EXCLUSIONS
        and name != "OttoError"
    )
    assert not offenders, (
        "public exception classes without an OttoError root "
        f"(re-parent them or add a justified exclusion): {offenders}"
    )
    # Positive control: the sweep actually sees the family (a broken walk
    # would pass vacuously with an empty offender list).
    assert {"BootstrapError", "DependencyError", "LoginProxyError"} <= family
    assert "SyncPhaseInterrupt" in family
    assert "SyncPhaseInterrupt" not in rooted


def test_every_ottoerror_subclass_declares_its_stdlib_root():
    """The completeness half: CASES must name every public OttoError subclass.

    Without this, `class FooError(OttoError)` passes the sweep above (it does
    reach OttoError) while carrying no stdlib root at all — so the "existing
    ``except ValueError`` handlers keep working" half of the convention, the
    half that is invisible from the class statement, is silently not true for
    it. Proven: adding such a class to ``errors.py`` left this whole file
    green before this test existed.

    The reverse direction is the anti-vacuity control rather than a drift
    check: a rename or deletion cannot reach it (CASES holds imported class
    OBJECTS, so the module fails at collection first), but a sweep that stops
    finding classes — a broken walk, a moved `src` — empties `public` and
    fails here instead of passing with nothing to check.
    """
    _, rooted, file_by_class = _sweep_src()
    public = {n for n in rooted if not n.startswith("_") and n != "OttoError"}
    declared = {cls.__name__ for cls, _ in CASES}

    undeclared = sorted(f"{n} ({file_by_class[n]})" for n in public - declared)
    assert not undeclared, (
        "OttoError subclasses missing from CASES — add each with the stdlib "
        f"root it keeps (Exception if it deliberately has none): {undeclared}"
    )
    assert not sorted(declared - public), (
        f"CASES names classes the sweep cannot find in src/otto: {sorted(declared - public)}"
    )


def test_the_taxonomy_counts_in_errors_py_match_the_measured_split():
    """``otto.errors``' docstring publishes counts; nothing checked them.

    They render to users via ``docs/api/errors.rst``, and the docstring itself
    says "Re-measure by walking the AST of ``src/otto``; do not adjust these by
    hand" — but no gate enforced it, so adding one named class in 2026-08-11
    silently made four published figures wrong. ``CASES`` is already proven
    complete by the sweep above, which makes it a sound measuring stick.

    Deliberately narrow: this pins the NAMED-class split (the part that moves
    whenever anyone adds an exception), not the 301/254 raise-site figures,
    which are a different measurement over builtin raises and do not change
    when a named class is added.
    """
    import re

    from otto import errors

    doc = errors.__doc__ or ""
    named = len(CASES)
    covered = sum(1 for _, root in CASES if root in (ValueError, RuntimeError))
    rootless = len(DELIBERATELY_ROOTLESS)
    os_rooted = sum(1 for _, root in CASES if isinstance(root, type) and issubclass(root, OSError))
    lookup_rooted = sum(
        1 for _, root in CASES if isinstance(root, type) and issubclass(root, LookupError)
    )

    assert covered + rootless + os_rooted + lookup_rooted == named, (
        "the four buckets no longer partition CASES, so the docstring's split "
        "cannot be expressed — reclassify before updating prose"
    )

    split = re.search(r"(\d+) \+ (\d+) \+ (\d+) \+ (\d+) = (\d+)", doc)
    assert split, "errors.py no longer states its split as 'a + b + c + d = total'"
    assert tuple(int(g) for g in split.groups()) == (
        covered,
        rootless,
        os_rooted,
        lookup_rooted,
        named,
    ), (
        f"errors.py says {split.group(0)}; measured "
        f"{covered} + {rootless} + {os_rooted} + {lookup_rooted} = {named}"
    )
    assert f"otto's {named} NAMED failures" in doc, (
        f"errors.py's 'NAMED failures' count is not {named}"
    )
    assert f"{covered} of the {named} named classes" in doc, (
        f"errors.py's coverage sentence is not '{covered} of the {named} named classes'"
    )


@pytest.mark.parametrize(
    ("value", "described"),
    [
        (7, "7"),
        ("", "''"),
        (None, "None"),
        (True, "True"),
        ({}, "an empty table"),
        ({"key": "far", "password": "hunter2"}, "a table with keys 'key', 'password'"),
        ([{"password": "hunter2"}], "list"),
        (("far", "hunter2"), "tuple"),
        (b"hunter2", "bytes"),
    ],
)
def test_a_refused_value_is_described_without_what_it_holds(value, described):
    assert describe_refused(value) == described


def test_a_refused_value_names_a_key_that_is_not_a_string_by_its_type():
    assert describe_refused({("password", "hunter2"): 1, "key": 2}) == (
        "a table with keys 'key', tuple"
    )


def test_a_refused_value_that_may_itself_be_a_secret_is_its_type_alone():
    assert describe_refused("hunter2", secret=True) == "str"
    assert describe_refused(7, secret=True) == "int"
    assert describe_refused({"password": "hunter2"}, secret=True) == (
        "a table with keys 'password'"
    )
