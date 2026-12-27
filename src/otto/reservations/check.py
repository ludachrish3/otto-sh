"""Lab reservation check logic and exceptions.

The decision lives in :func:`~otto.reservations.report.build_report`;
:func:`check_reservations` is its raising wrapper:
given a lab, a username, and a backend, it raises
:class:`MissingReservationError` if the user does not hold every resource
the lab needs.  The error message lists missing resources and their current
holders (via :meth:`~otto.reservations.protocol.SupportsResourceHolders.holders`) but
deliberately does NOT advertise ``--skip-reservation-check`` — that flag is surfaced only when
the backend itself is unreachable, where proceeding requires it.

:class:`ReservationGate` is the library-facing, framework-free entry point:
:meth:`ReservationGate.evaluate` honors the skip flag (returning a
plain-text warning for the caller to present however it likes) and
otherwise runs the check. It has no dependency on Typer or any other CLI
framework — the CLI adapter that presents ``evaluate()``'s output lives in
``otto.cli``.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Literal, get_args

from typing_extensions import final

from ..errors import OttoError
from ..utils import run_length_text

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable

    from ..invocation import ActiveRun
    from ..lab_view import LabView
    from .identity import ReservationIdentity, ResolvedIdentity
    from .protocol import Reservation, ReservationBackend
    from .report import ReservationReport

logger = logging.getLogger(__name__)

EXPIRY_WARNING_WINDOW = timedelta(minutes=5)
"""How far ahead to warn about a reservation that is about to end.

A constant, not a setting: it is a nudge, and a configurable nudge is a
support question with no right answer.
"""

_warned_expiring: "set[tuple[str, datetime]]" = set()
"""``(resource, end)`` pairs already announced by :func:`announce_expiring`.

Process-wide, because the same lab-level booking is visible to more than one
call site in a single run — the preamble gate and the out-of-fleet named-host
check both hold the lab's own requirement — and a user who is told twice that
one rack is lapsing learns nothing the second time.
"""


def reset_expiry_warnings() -> None:
    """Forget every expiry warning already announced this process.

    Exists for tests: the suppression set is module state, so a test that
    warns leaks into the next one unless it is cleared between them.
    """
    _warned_expiring.clear()


def _local_clock(when: datetime, reference: datetime) -> str:
    """Render *when* as ``%H:%M`` in the reader's zone, with the date when it is not today.

    In the READER's zone, not the backend's. The JSON backend normalises every
    `expires` to UTC, and other schedulers answer in whatever zone they were
    configured with, so an unconverted clock time tells a user in CET their
    booking lapses an hour before it does, and they hand back hardware they
    still hold. ``%H:%M`` alone carries no offset to disambiguate it, so the
    conversion is the only thing that makes the string true. "Today" is
    *reference*'s local date.
    """
    local = when.astimezone()
    fmt = "%H:%M" if local.date() == reference.astimezone().date() else "%Y-%m-%d %H:%M"
    return local.strftime(fmt)


def _announce_expiry(resource: str, end: datetime, reference: datetime) -> None:
    """Log one expiry nudge, unless this ``(resource, end)`` was already announced."""
    if (resource, end) in _warned_expiring:
        return
    _warned_expiring.add((resource, end))
    minutes = max(0, int((end - reference).total_seconds() // 60))
    logger.warning(
        "\N{WARNING SIGN}  Reservation for %r expires in %d minute(s) (at %s).",
        resource,
        minutes,
        _local_clock(end, reference),
    )


def announce_expiring(*, report: "ReservationReport", now: "datetime | None" = None) -> None:
    """Log the expiry nudge for each of *report*'s expiring bookings, once per process.

    Never queries a backend: *report* already holds the rows. Callers choose
    the moment. The gate announces after a pass, so a refusal is never trailed
    by a nudge. ``otto reservation check`` announces after its table and before
    its verdict, because a status report says everything it knows.
    """
    reference = now if now is not None else datetime.now(tz=timezone.utc)
    for booking in report.expiring:
        if booking.end is not None:
            _announce_expiry(booking.resource, booking.end, reference)


def announce_run_outlasts(
    *, report: "ReservationReport", run_seconds: float, now: "datetime | None" = None
) -> None:
    """Warn, once per affected resource, that a run of *run_seconds* would outlast a booking.

    A warning only: the run is never refused. Reads *report*'s own needed
    bookings through :meth:`~otto.reservations.report.ReservationReport.ending_within`,
    so it queries nothing and an open-ended booking never warns. It shares no
    state with :func:`announce_expiring`: a booking inside the five-minute
    window gets that nudge and this warning, and a caller calls this once per run.
    """
    reference = now if now is not None else datetime.now(tz=timezone.utc)
    run_end = reference + timedelta(seconds=run_seconds)
    for booking in report.ending_within(delta=timedelta(seconds=run_seconds), now=reference):
        if booking.end is not None:
            logger.warning(
                "\N{WARNING SIGN}  Reservation for %r ends %s; this %s run will go on until "
                "about %s. Extend the booking to keep the hardware.",
                booking.resource,
                _local_clock(booking.end, reference),
                run_length_text(run_seconds),
                _local_clock(run_end, reference),
            )


@final
@dataclass(frozen=True)
class ReservationGateResult:
    """Result of :meth:`ReservationGate.evaluate`.

    ``warning`` is plain text (no rich markup) — CLI callers decide how to
    present it (e.g. wrapping it in ``[bold red]...[/bold red]``).
    """

    checked: bool
    skipped: bool
    warning: "str | None"
    report: "ReservationReport | None" = None
    """The report the check read; ``None`` when no check ran."""


def _hosts_in_play(run: "ActiveRun") -> set[str]:
    """Return *run*'s hosts in play: the hosts a reservation requirement covers.

    The run's own answer (``OttoContext._hosts_in_play``): its admissible ids
    with the refusal off, less the runner side. Every reservation reader
    reaches this one set: the gate here, and ``otto reservation check`` and
    the completer's gate through :func:`otto.fleet.get_hosts_in_play`. An
    empty declared fleet reads as ZERO hosts in play, never as an abort.
    """
    return run._hosts_in_play()  # noqa: SLF001 — the active run's protocol member; this is its reader


def requirement_lab(run: "ActiveRun") -> "LabView":
    """Return the lab a reservation requirement over *run* reads, the run's whole lab.

    Never the command's scoped view (``ctx.lab``): the hosts in play already
    carry the scope, and a named host or its hop may be one no project
    targets, so the requirement looks every host up in the whole lab and
    reads the lab's own resources there. The one answer for every
    requirement reader: the gate's own default, ``otto reservation check``,
    ``otto host``'s named-host gate and the remote completer's gate.
    """
    return run.unscoped.lab


@final
@dataclass(frozen=True, kw_only=True)
class ReservationGate:
    """Per-invocation reservation gate: framework-free, callable from any Python caller.

    Typically built by :func:`~otto.reservations.build_reservation_gate` and,
    in the CLI, stashed on Typer's ``ctx.meta["otto_reservation"]`` — but
    nothing here depends on Typer or ``ctx.meta``; construct one directly and
    call :meth:`evaluate` from any script.
    """

    backend: "ReservationBackend | None" = None
    identity: "ResolvedIdentity | None" = None
    skip_check: bool = False
    # Builds the backend on demand. Set even under -R (where ``backend`` is
    # None) so reservation subcommands can construct it only when needed.
    backend_factory: "Callable[[], ReservationBackend] | None" = None

    def _backend_for_report(self) -> "ReservationBackend | None":
        """Return the gate's backend, or build one now (under ``-R`` there is none yet)."""
        if self.backend is not None:
            return self.backend
        return self.backend_factory() if self.backend_factory is not None else None

    @staticmethod
    def _lab_and_hosts(
        lab: "LabView | None", host_ids: "Iterable[str] | None"
    ) -> "tuple[LabView, Iterable[str] | None]":
        """Use an explicit lab as given; otherwise the active run's whole lab and its hosts in play.

        The lab is :func:`requirement_lab`'s: the hosts in play already carry
        the scope, so the requirement reads each of them, and the lab's own
        resources, without judging the scope again.
        """
        if lab is not None:
            return lab, host_ids
        from ..invocation import require_run

        run = require_run()
        return requirement_lab(run), (_hosts_in_play(run) if host_ids is None else host_ids)

    def report(
        self, lab: "LabView", *, host_ids: "Iterable[str] | None" = None
    ) -> "ReservationReport":
        """Report what this gate's user needs from *lab* and holds.

        A status report ignores ``-R``: the backend is built now if the gate
        skipped building it.

        Raises
        ------
        RuntimeError
            No identity was resolved, or there is no backend and no factory.
        ReservationBackendError
            The backend cannot be built or cannot answer.
        """
        from .report import build_report

        if self.identity is None:
            raise RuntimeError("identity must be resolved before report() runs")
        backend = self._backend_for_report()
        if backend is None:
            raise RuntimeError("the gate has no backend and no backend_factory")
        return build_report(
            lab=lab, username=self.identity.username, backend=backend, host_ids=host_ids
        )

    def release_reservations(self, *, resources: "Collection[str] | None") -> "list[Reservation]":
        """Release this gate's user's reservations; return the rows released.

        Acts only as the resolved identity — never another user's booking.
        Like :meth:`report` it ignores ``-R``: the backend is built now if the
        gate skipped building it.

        Parameters
        ----------
        resources : Collection[str] | None
            The identifiers to release, or ``None`` for everything held.

        Raises
        ------
        RuntimeError
            No identity was resolved, or there is no backend and no factory.
        otto.reservations.capability.UnsupportedCapabilityError
            The backend does not implement
            :class:`~otto.reservations.protocol.SupportsRelease`.
        ReservationBackendError
            The backend cannot be built, read or written.
        """
        from .capability import require_capability
        from .protocol import SupportsRelease

        if self.identity is None:
            raise RuntimeError("identity must be resolved before release_reservations() runs")
        backend = self._backend_for_report()
        if backend is None:
            raise RuntimeError("the gate has no backend and no backend_factory")
        releaser = require_capability(backend, capability=SupportsRelease, action="release")
        return releaser.release(self.identity.username, resources=resources)

    def evaluate(
        self, *, lab: "LabView | None" = None, host_ids: "Iterable[str] | None" = None
    ) -> ReservationGateResult:
        """Run the reservation check (or the skip path) and report the outcome.

        When ``skip_check`` (``-R``) is set, a loud warning is always
        produced — regardless of whether a backend was configured — and no
        check runs. Otherwise, a ``backend`` of ``None`` (no ``[reservations]``
        section resolved, or nothing to check) is a silent no-op. An explicit
        *lab* needs no :class:`~otto.context.OttoContext`; *host_ids* then
        defaults to every host of that lab. Without one, the active lab is
        fetched lazily so the no-op paths never require a context.

        The requirement is computed over the fleet of interest —
        :meth:`~otto.context.OttoContext.admissible_ids` (spec 2026-08-28
        three-level-reservations §5), read off the active run in
        ``otto.invocation``: this package sits below the context module. An empty
        declared fleet is ZERO hosts in play, so the requirement narrows to the
        lab-level set and the gate reaches a verdict rather than aborting.
        That refusal belongs to the walk: a run that then walks its fleet
        still refuses it with the same fleet-shaped message, which is where it
        was before this gate existed.

        Raises
        ------
        MissingReservationError
            If any required resource is not held by the resolved identity.
        RuntimeError
            If a backend is configured but ``identity`` was never resolved —
            a construction invariant, not a runtime condition callers should
            handle.
        """
        from .report import build_report

        if self.skip_check:
            lab, host_ids = self._lab_and_hosts(lab, host_ids)
            username = self.identity.username if self.identity is not None else "<unknown>"
            needed = required_resources(lab=lab, host_ids=host_ids)
            warning = (
                f"\N{WARNING SIGN}  Reservation check SKIPPED for user {username!r} "
                f"on lab {lab.name!r}. Required resources: {sorted(needed)!r}"
            )
            logger.warning(
                "Reservation check skipped for user %r on lab %r. Required: %r",
                username,
                lab.name,
                sorted(needed),
            )
            return ReservationGateResult(checked=False, skipped=True, warning=warning)

        if self.backend is None:
            return ReservationGateResult(checked=False, skipped=False, warning=None)

        lab, host_ids = self._lab_and_hosts(lab, host_ids)
        if self.identity is None:
            raise RuntimeError("identity must be resolved before evaluate() runs")
        report = build_report(
            lab=lab, username=self.identity.username, backend=self.backend, host_ids=host_ids
        )
        if not report.covered:
            raise MissingReservationError.from_report(report)
        # After the verdict, so a refusal is never trailed by a nudge.
        announce_expiring(report=report)
        return ReservationGateResult(checked=True, skipped=False, warning=None, report=report)

    def check_hosts(
        self, *, lab: "LabView", hosts: "Iterable[object]"
    ) -> "ReservationReport | None":
        """Require the OWN slots of the named hosts the fleet left out.

        Returns ``None`` when there is nothing to check. Needs an installed
        :class:`~otto.context.OttoContext`, because it reads the hosts in play
        off the active run.

        A ``--hop`` reaches any host in the lab, and so does the target of a
        verb that opts out of scoping, while :meth:`evaluate` requires only
        the fleet of interest. Element- and host-level slots make that gap
        reachable: a project scoped to ``slot1`` would pass the gate holding
        ``slot-1`` and then touch ``slot2``. *hosts* is every host the caller
        names, a jump host included: reaching a fleet host through an
        unreserved jump box is still using the jump box.

        ``-R`` and a gate with no backend are no-ops, and the null backend
        answers inside the report. Short-circuits, in this order:

        * The runner side is skipped: the built-in ``local`` host and the
          containers on it, as neither is ever a host in play. Naming the
          machine otto is running on must never need a slot. A lab that
          declares its OWN ``local`` entry is not this host, and neither it
          nor a container on it is skipped.
        * A host the fleet already covers is skipped; :meth:`evaluate` asked
          the backend for exactly that set.
        * A remaining host that declares neither ``resources`` nor element
          resources adds nothing beyond the lab-level set the gate already
          checked. With none that declare any, there is no query at all. The
          read is local (two frozensets on a built host), never the backend.

        One report covers every remaining host, so a run short of two slots is
        told about both at once.

        Raises
        ------
        MissingReservationError
            A remaining host's resources are not all held.
        """
        from ..host.builtin_hosts import is_runner_side
        from ..invocation import require_run
        from .report import build_report

        # No identity is a quiet no-op here, unlike evaluate()/report(): a gate with
        # nothing to check as has nothing to refuse.
        if self.skip_check or self.backend is None or self.identity is None:
            return None
        fleet = _hosts_in_play(require_run())
        outside = [
            host
            for host in hosts
            if getattr(host, "id", None) not in fleet and not is_runner_side(host)
        ]

        def _declares(host: object) -> bool:
            element = getattr(host, "element", None)
            return bool(getattr(host, "resources", ())) or bool(
                element.resources if element is not None else ()
            )

        if not any(_declares(host) for host in outside):
            return None
        report = build_report(
            lab=lab,
            username=self.identity.username,
            backend=self.backend,
            host_ids={getattr(host, "id", "") for host in outside},
        )
        if not report.covered:
            raise MissingReservationError.from_report(report)
        announce_expiring(report=report)
        return report

    def identity_report(self) -> "ReservationIdentity":
        """Who this gate checks as, and its backend's name; builds the backend under ``-R``.

        Raises
        ------
        RuntimeError
            No identity was resolved.
        ReservationBackendError
            The backend cannot be built.
        """
        from .identity import ReservationIdentity

        if self.identity is None:
            raise RuntimeError("identity must be resolved before identity_report() runs")
        backend = self._backend_for_report()
        return ReservationIdentity(
            username=self.identity.username,
            source=self.identity.source,
            backend_name=backend.backend_name() if backend is not None else "<none>",
        )


class ReservationBackendError(OttoError):
    """Raised by backends when a query cannot be answered.

    Network outages, DB errors, malformed data files, and authentication
    failures all surface as this exception so the CLI can translate them
    into a single fail-closed startup error.
    """


class ReservationConstructionError(ReservationBackendError, ValueError):
    """A ``[reservations]`` backend could not be looked up, parsed or built.

    The message names the backend, the module that registered it, the
    settings file and the stage that failed (lookup, parse, construction or
    result). A :class:`ReservationBackendError`, so the gate's callers refuse
    it fail-closed like any other backend failure; a :class:`ValueError`,
    because it is a configuration error.
    """


def active_reservations(*, backend: "ReservationBackend") -> "list[Reservation]":
    """Return *backend*'s cached active rows.

    The ``ReservationBackend`` Protocol deliberately declares only methods:
    ``isinstance`` against a ``runtime_checkable`` Protocol evaluates
    non-method members, so declaring ``reservations`` there would turn every
    type check into a live scheduler query. This accessor is the one place
    that gap is bridged, and it converts a backend missing the member from a
    bare ``AttributeError`` at an arbitrary call site into a named error.
    """
    rows = getattr(backend, "reservations", None)
    if rows is None:
        raise ReservationBackendError(
            f"Reservation backend {type(backend).__name__!r} has no 'reservations' "
            "attribute; inherit ReservationBackendBase or provide it (see "
            "https://otto-sh.readthedocs.io/en/stable/extend/reservation-backends.html#writing-the-class)."
        )
    return rows


class MissingReservationError(OttoError):
    """Raised when the effective user does not hold every required resource.

    The message names each missing resource's origin — the level
    (``lab``/``element``/``host``) and owner that declared it, via
    :func:`required_resource_origins` — alongside its current holders. It
    does not mention ``--skip-reservation-check`` — that suggestion belongs
    only in the backend-failure path, never on a legitimate contention
    failure (or the option gets abused). ``report`` is the
    :class:`~otto.reservations.report.ReservationReport` it was raised from,
    when there is one.
    """

    def __init__(self, message: str, *, report: "ReservationReport | None" = None) -> None:
        super().__init__(message)
        self.report = report

    @classmethod
    def from_report(cls, report: "ReservationReport") -> "MissingReservationError":
        """Raise-ready refusal for *report*, worded by :func:`refusal_message`."""
        return cls(refusal_message(report), report=report)


ResourceLevel = Literal["lab", "element", "host"]
"""The reservation level a resource identifier can be declared at."""

_LEVEL_ORDER = {level: i for i, level in enumerate(get_args(ResourceLevel))}
"""Sort priority for :func:`required_resource_origins`, derived from
:data:`ResourceLevel` itself so the set of levels has exactly one source of
truth rather than two lists that could drift apart."""


@final
@dataclass(frozen=True)
class ResourceOrigin:
    """One reason a resource is required: the level that declared it and who at that level."""

    resource: str
    """The resource identifier, exactly as declared — opaque to otto, matched byte-for-byte."""

    level: ResourceLevel
    """The declaring point — the lab, an element, or a host — that named this resource."""

    owner: str
    """The lab name, the element's slug, or the host id."""


def required_resource_origins(
    *, lab: "LabView", host_ids: "Iterable[str] | None" = None
) -> list[ResourceOrigin]:
    """Every (resource, level, owner) the run needs, sorted by resource → level → owner.

    ``host_ids`` selects the hosts IN PLAY (spec 2026-08-28 three-level-
    reservations §4): the lab's own set always counts; each selected host
    contributes its element's set and its own. ``None`` means every host in
    the lab — the conservative reading for a caller with no fleet in hand.
    An id the lab does not contain is a ``ValueError``: the caller passed a
    fleet from a different lab, which is a bug, not a condition to skip past.
    """
    if host_ids is None:
        selected = list(lab.hosts.values())
    else:
        wanted = list(host_ids)
        unknown = sorted(set(wanted) - set(lab.hosts))
        if unknown:
            raise ValueError(f"host_ids names host(s) not in lab {lab.name!r}: {unknown}")
        selected = [lab.hosts[host_id] for host_id in wanted]
    origins = {ResourceOrigin(r, "lab", lab.name) for r in lab.resources}
    for host in selected:
        # The ``element`` object is ``None`` on a container and on ``local``,
        # and otto.reservations may not import otto.host (tach.toml) — so this
        # duck-types rather than importing the class just to narrow the type.
        # An ``Element`` always has a non-empty name (its own validator refuses
        # one that slugs to nothing), so the owner label is never blank.
        element = getattr(host, "element", None)
        if element is not None and element.resources:
            owner = element.slug
            origins.update(ResourceOrigin(r, "element", owner) for r in element.resources)
        origins.update(ResourceOrigin(r, "host", host.id) for r in host.resources)
    return sorted(origins, key=lambda o: (o.resource, _LEVEL_ORDER[o.level], o.owner))


def required_resources(*, lab: "LabView", host_ids: "Iterable[str] | None" = None) -> set[str]:
    """Every resource identifier the run needs — derived from :func:`required_resource_origins`.

    ``host_ids`` selects the hosts in play (``None`` means every host in the
    lab); see :func:`required_resource_origins` for the exact rule.
    """
    return {o.resource for o in required_resource_origins(lab=lab, host_ids=host_ids)}


def _describe_holders(holders: "list[Reservation]", *, now: "datetime | None" = None) -> str:
    """Render holders for a refusal: who, and when each frees up.

    An empty list is ``"nobody"`` — a definite answer from a backend that
    looked. Rows without an ``end`` name only the holder, because the booking
    is open-ended and there is no release time to promise. *now* is the
    instant "today" is judged from; it defaults to the present.
    """
    if not holders:
        return "nobody"
    reference = now if now is not None else datetime.now(tz=timezone.utc)
    parts = []
    for h in sorted(holders, key=lambda r: (r.user, r.resource)):
        if h.end is None:
            parts.append(h.user)
        else:
            # Local time, for the reason `_local_clock` gives: a locked-out
            # engineer is told when to come back.
            parts.append(f"{h.user} until {_local_clock(h.end, reference)}")
    return ", ".join(parts)


def refusal_message(report: "ReservationReport", *, now: "datetime | None" = None) -> str:
    """Word the refusal for *report*: each missing resource, where it is declared, who holds it.

    Meant for a report with missing resources; an empty one yields only the header.
    """
    width = max((len(m.resource) for m in report.missing), default=0)
    header = (
        f"User {report.username!r} does not hold all resources required by lab "
        f"{report.lab!r}. Missing:"
    )
    lines = [header]
    for missing in report.missing:
        held = (
            "unknown \N{EM DASH} this backend cannot report other users"
            if missing.holders is None
            else _describe_holders(missing.holders, now=now)
        )
        lines.extend(
            f"  {missing.resource:<{width}}  {row.level} {row.owner}  (held by: {held})"
            for row in report.rows
            if row.resource == missing.resource
        )
    return "\n".join(lines)


def check_reservations(
    *,
    lab: "LabView",
    username: str,
    backend: "ReservationBackend",
    host_ids: "Iterable[str] | None" = None,
) -> "ReservationReport":
    """Raise :class:`MissingReservationError` if ``username`` does not cover ``lab``.

    Returns the :class:`~otto.reservations.report.ReservationReport` when it does.

    Parameters
    ----------
    lab : LabView
        The lab about to be used: a :class:`~otto.labs.loader.Lab` or a scoped view of one.
    username : str
        The reservation-system identity to check against.
    backend : ReservationBackend
        The configured reservation backend.
    host_ids : Iterable[str] | None
        The hosts actually in play; forwarded to
        :func:`required_resource_origins`. ``None`` (the default) means every
        host in the lab.

    Returns
    -------
    ReservationReport
        The report the verdict was read from.

    Raises
    ------
    MissingReservationError
        If any required resource is not held by ``username``.
    ReservationBackendError
        If the backend cannot answer the query (network, file, DB failure).
    """
    from .report import build_report

    report = build_report(lab=lab, username=username, backend=backend, host_ids=host_ids)
    if not report.covered:
        raise MissingReservationError.from_report(report)
    return report
