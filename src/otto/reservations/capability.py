"""The one place a missing *write* capability becomes a plain refusal.

Reservation backends signal optional capabilities structurally: a backend
that implements the method satisfies the ``runtime_checkable`` capability
Protocol (:mod:`otto.reservations.protocol`). The read-side capabilities
(``holders``, ``list_usernames``) degrade quietly when absent — a refusal just
says the holders are unknown. A *write* capability cannot degrade: a user who
asked otto to release (or, with #1553, book) a reservation must be told
plainly that this backend cannot, naming the backend and the action.

:func:`require_capability` is that decision, made once. Every write
subcommand narrows its backend through it, so the wording, the error type and
the check itself cannot drift between ``release`` and a later ``book``.
"""

from typing import TYPE_CHECKING, TypeVar

from ..errors import OttoError

if TYPE_CHECKING:
    from .protocol import ReservationBackend

_C = TypeVar("_C")


class UnsupportedCapabilityError(OttoError):
    """The configured reservation backend does not implement a requested capability.

    Not a :class:`~otto.reservations.check.ReservationBackendError`: the
    scheduler answered nothing wrong, and the ``--skip-reservation-check``
    hint that error carries would not help. The message names the backend,
    the action and the capability Protocol an implementer would add.
    """


def require_capability(backend: "ReservationBackend", *, capability: type[_C], action: str) -> _C:
    """Return *backend* as *capability*, or refuse plainly when it lacks it.

    Parameters
    ----------
    backend : ReservationBackend
        The configured backend.
    capability : type
        A ``runtime_checkable`` capability Protocol, e.g.
        :class:`~otto.reservations.protocol.SupportsRelease`.
    action : str
        The verb the user asked for (``"release"``), used in the message.

    Raises
    ------
    UnsupportedCapabilityError
        *backend* does not implement *capability*.
    """
    if isinstance(backend, capability):
        return backend
    raise UnsupportedCapabilityError(
        f"the {backend.backend_name()!r} reservation backend cannot {action} reservations: "
        f"it does not implement {capability.__name__}. "
        f"{action.capitalize()} them in the scheduler itself."
    )
