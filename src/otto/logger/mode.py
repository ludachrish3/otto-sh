"""Per-command / per-host logging disposition.

``LogMode`` decides *where* a host's command I/O is recorded — independent of the
log *level* (INFO vs DEBUG), which stays native to the ``logger.info``/
``logger.debug`` call (the three-sink logging spec).
"""

# Spec: docs/superpowers/specs/2026-06-28-three-sink-logging-design.md

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


class LogMode(Enum):
    """Disposition of a host's command echo/output across the log sinks.

    - ``DEFAULT`` — inherit: take the mode of the next layer out (the call's
      inherits the session's, the session's the host's, the host's the run's).
      The default of every ``log`` parameter and field, so the three modes
      below are only ever overrides.
    - ``NORMAL`` — logged at the call's level, shown everywhere.
    - ``QUIET`` — suppressed from the console + ``console.log``, kept in ``verbose.log``.
    - ``NEVER`` — redacted from every sink at every level, including session diagnostics.

    ``LogMode`` governs command I/O only; ``logger.warning``/``logger.error`` and
    other non-command records are never suppressed by it.
    """

    DEFAULT = "default"
    NORMAL = "normal"
    QUIET = "quiet"
    NEVER = "never"

    @property
    def rank(self) -> int:
        """Restrictiveness rank, ascending ``NORMAL`` (0), ``QUIET`` (1), ``NEVER`` (2).

        ``DEFAULT`` has none: it is no disposition until :func:`resolve_mode`
        replaces it, so ranking it raises :exc:`ValueError`.
        """
        try:
            return _RANK[self]
        except KeyError:
            msg = "LogMode.DEFAULT has no rank: resolve it first (otto.logger.mode.resolve_mode)"
            raise ValueError(msg) from None


_RANK = {LogMode.NORMAL: 0, LogMode.QUIET: 1, LogMode.NEVER: 2}

ANNOUNCEMENT = LogMode.NORMAL
"""The mode of a line otto says about a host, as opposed to the host's command I/O.

A dry-run banner (``[DRY RUN] expect(...)``), a product's outcome
(``tool: installed``), a connection check: shown wherever its level allows,
whatever the run's default for command I/O. It is logged straight to the
host's command sink, unresolved, and only a task's
``SuppressCommandOutput`` quiets it."""


def effective_mode(*modes: LogMode) -> LogMode:
    """Return the most restrictive of *modes* (``NORMAL`` when called with none).

    The fold of modes that each *force* a floor: a task's
    ``SuppressCommandOutput`` quiets whatever a command set. Layers that each
    *choose* a mode (host, session, call) resolve by :func:`resolve_mode`.
    """
    return max(modes, key=lambda m: m.rank, default=LogMode.NORMAL)


def nearest_mode(*layers: LogMode) -> LogMode:
    """Return the mode *layers* set, outermost first: ``DEFAULT`` when none sets one.

    ``NEVER`` on any layer is the answer, so a redaction is never loosened
    from a nearer layer. Otherwise the innermost layer that sets a mode
    decides: an explicit ``NORMAL`` on a call shows the command on a ``QUIET``
    host, and a ``QUIET`` on a call keeps it off a ``NORMAL`` host's console.
    A layer left ``DEFAULT`` inherits the next layer out.
    """
    if LogMode.NEVER in layers:
        return LogMode.NEVER
    return next((mode for mode in reversed(layers) if mode is not LogMode.DEFAULT), LogMode.DEFAULT)


def resolve_mode(*layers: LogMode, default: LogMode) -> LogMode:
    """Return the mode *layers* resolve to (:func:`nearest_mode`), *default* when none sets one.

    The one fold of the layers that choose a command's mode. *default* is the
    run's (:func:`otto.host.host.run_default_log_mode`), the mode of a command
    nothing chose a mode for, so it may not itself be ``DEFAULT``.
    """
    if default is LogMode.DEFAULT:
        msg = "resolve_mode needs a concrete default, not LogMode.DEFAULT"
        raise ValueError(msg)
    mode = nearest_mode(*layers)
    return default if mode is LogMode.DEFAULT else mode


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecLogContext:
    """Whose log one delegated ``exec`` call's lines go to, and under which mode.

    Built once by the host that delegates a command to another host's
    ``exec`` (a container to its parent) and carried on the call's
    :class:`~otto.host.command_frame.ExecInput`. The route announces
    *command* (the text the caller issued) on *log_command* and relays every
    output line to *log_output* (the delegating host's own sinks) under
    *mode*, which is already resolved: the route folds nothing over it.
    """

    command: str
    mode: LogMode
    log_command: "Callable[[str, LogMode], None]"
    log_output: "Callable[[str, LogMode], None]"
