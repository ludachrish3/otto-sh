"""Refusals raised by the monitor library, importable without the monitor runtime.

``otto monitor`` catches these at its one translation site, and
``otto test --monitor`` turns two of them into a stopped run. This module
imports only :mod:`otto.errors`, so catching them never pulls the collector,
aiosqlite or uvicorn onto a CLI path (import budget).
"""

from typing import ClassVar

from ..errors import FieldError, OttoError

UNMONITORABLE_REASON = "not a Unix host and has no `snmp` block"
"""Why otto cannot sample a host.

The one reason :func:`~otto.monitor.factory.unmonitorable_reason` returns;
every message that names an unsampled host embeds it rather than restating
it. otto samples metrics over a shell (a Unix host) or over SNMP (a host
whose lab entry declares an ``snmp`` block); a host offering neither is
left out. It holds no parentheses: ``otto.utils.name_by_reason`` wraps
it in a pair.
"""

UNMONITORABLE_REMEDY = "give the host(s) you want monitored an `snmp` block, or select a Unix host"
"""What makes an unsampled host monitorable; every refusal over one ends with it."""

_MAX_NAMED_HOSTS = 5
"""How many ids the no-monitorable-hosts message spells out before summarizing.

The ids are what make the message actionable (the fix is per-host lab
config, so "which host" IS the question), but it fires only when EVERY
selected host is unmonitorable, which on a large fleet is a whole-lab
misconfiguration and a wall of ids nobody reads.
"""


class DashboardBuildMissingError(OttoError, RuntimeError):
    """The monitor server's React dashboard has not been built.

    Only a source checkout where ``make web`` never ran meets this; a wheel
    ships the build. An :class:`~otto.errors.OttoError` so the CLI prints the
    remedy as one line instead of a traceback; a ``RuntimeError`` as well,
    the type this refusal had before, so an existing ``except RuntimeError``
    still catches it.
    """


class MonitorInputError(FieldError):
    """A monitor input refusal; ``field`` is the parameter at fault.

    One of ``"hosts"``, ``"targets"``, ``"interval"``, ``"duration"`` or
    ``"export"``. A CLI spells it in its own flags at
    :func:`otto.cli.invoke.usage_error_from`.
    """


class ReviewSourceError(FieldError):
    """A review source that is not a loadable monitor export; ``field`` is ``"source"``."""

    def __init__(self, message: str) -> None:
        super().__init__(message, field="source")


class NoMonitorableHostsError(OttoError):
    """A selection that yielded no host otto can sample.

    Raised only after the selection itself worked: a pattern that matched
    nothing raises :class:`~otto.config.scope.EmptySelectionError` first. So
    the message never offers to widen a pattern. An empty *walked* is the one
    case with nothing selected at all: the lab held no hosts, and the message
    says so without mentioning a pattern.

    Args:
        walked: The ids the selection yielded, monitorable or not.
    """

    def __init__(self, walked: list[str]) -> None:
        self.walked = sorted(walked)
        super().__init__(_message(self.walked))


class CollectionStoppedError(OttoError):
    """A live run's collection died before the run ended.

    Raised by :func:`~otto.monitor.live.run_live` after the session finished:
    the end is stamped, the archive finalized and the export written. The
    collection's own exception is the ``__cause__``. With no dashboard the
    death ends the run; under a dashboard it is logged at once and serving
    continues until the run ends (the duration, or the server stopping), and
    this is raised then. A signal that stops the run wins over it, also one
    that lands while the command cleans up after it
    (:func:`otto.lifecycle.yields_to_signal`).
    """

    yields_to_signal: ClassVar[bool] = True
    """Marks a run's outcome, not its failure, so a signal that stops the run takes precedence."""


class MonitorTlsError(OttoError):
    """The projects' declared ``[monitor]`` TLS cannot be served.

    Not a :class:`~otto.errors.FieldError`: no flag spells it, it is a
    settings refusal. ``setting`` is ``"tls_cert"`` or ``"tls_key"`` for a
    file that is missing or unloadable, ``None`` when projects disagree;
    ``projects`` names the declaring projects.
    """

    def __init__(self, message: str, *, setting: "str | None", projects: list[str]) -> None:
        super().__init__(message)
        self.setting = setting
        self.projects = projects


def _message(ids: list[str]) -> str:
    if not ids:
        return "No hosts available in the active lab."
    shown = ", ".join(ids[:_MAX_NAMED_HOSTS])
    if len(ids) > _MAX_NAMED_HOSTS:
        shown += f" (+{len(ids) - _MAX_NAMED_HOSTS} more)"
    return (
        f"{len(ids)} host(s) selected, but none of them can be monitored: {shown}. "
        f"Each is {UNMONITORABLE_REASON}. "
        "The selection is not the problem, so widening it will not help: "
        f"{UNMONITORABLE_REMEDY}."
    )
