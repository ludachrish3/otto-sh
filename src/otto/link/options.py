"""The impairment options: one declaration, and what their spellings mean.

:func:`impair_request` and :func:`repair_selector` declare the options as
annotated parameters, so a command built from their signatures offers exactly
these, and calling them turns what was given into what
:func:`~otto.link.impair_link` and :func:`~otto.link.repair_link` take. Every
refusal is an :class:`~otto.errors.InvalidOptionError` in the options' own
spelling. What depends on a host, or on what is already applied, is not judged
here.
"""

import math
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated

from typing_extensions import final

from ..errors import InvalidOptionError
from ..utils import Opt
from .params import ImpairmentParams, Selector, parse_percent, parse_rate, parse_time_ms

if TYPE_CHECKING:
    from .model import Way

    _WayOrText = Way | str
else:
    # Every command that builds a unix host loads this module, so it does not load that one.
    # The command line has only text to give.
    _WayOrText = str

_MIN_EXPIRE_S = 1

# One annotated type per option, for every signature that offers it.
Delay = Annotated[
    str | float | None, Opt(help="Delay: bare number = ms, or an explicit us/ms/s suffix.")
]
Jitter = Annotated[
    str | float | None, Opt(help="Jitter (requires a delay, given now or already applied).")
]
Loss = Annotated[str | float | None, Opt(help="Packet loss: bare number = percent, or a % suffix.")]
Rate = Annotated[
    str | float | None, Opt(help="Rate limit; an explicit tc unit is required (e.g. 10mbit).")
]
Corrupt = Annotated[
    str | float | None, Opt(help="Corruption: bare number = percent, or a % suffix.")
]
Duplicate = Annotated[
    str | float | None, Opt(help="Duplication: bare number = percent, or a % suffix.")
]
Reorder = Annotated[
    str | float | None, Opt(help="Reorder (requires a delay, given now or already applied).")
]
Expire = Annotated[
    int | None, Opt(help="Auto-clear this impairment after N seconds.", min=_MIN_EXPIRE_S)
]
ImpairPort = Annotated[
    str | int | None,
    Opt(
        help=(
            "Scope to one port or a START:END range "
            "(matches source OR dest unless --side; see the guide)."
        )
    ),
]
RepairPort = Annotated[
    str | int | None, Opt(help="Repair only this port/range's scoped impairment.")
]
Proto = Annotated[str | None, Opt(help="With --port: narrow to tcp or udp (default: both).")]
Side = Annotated[
    str | None, Opt(help="With --port: match only the dst or src port (default: either).")
]
Interface = Annotated[
    str | None,
    Opt(
        short="-i",
        help="Only this interface of the host. For a container it can be a docker network too.",
    ),
]
ImpairInterface = Annotated[
    str | None,
    Opt(
        short="-i",
        help=(
            "The interface to impair. Default: the one the lab declares, or the one otto logs in "
            "through. For a container: its only one; the name of a docker network works too."
        ),
    ),
]
Direction = Annotated[
    _WayOrText | None,
    Opt(help="Only what the interface sends (out) or receives (in); default: both."),
]


OPTION_OF = {
    "delay_ms": "--delay",
    "jitter_ms": "--jitter",
    "loss_pct": "--loss",
    "rate": "--rate",
    "corrupt_pct": "--corrupt",
    "duplicate_pct": "--duplicate",
    "reorder_pct": "--reorder",
}
"""The option of ``impair`` for each parameter of an impairment."""


@final
@dataclass(frozen=True, kw_only=True, slots=True)
class ImpairRequest:
    """What the impairment options ask for, as :func:`~otto.link.impair_link` takes it."""

    params: ImpairmentParams
    """The impairments given; one that was not given is ``None``."""
    selector: Selector | None
    """The traffic they are scoped to; ``None`` = all of it."""
    expire: int | None
    """Seconds after which the impairment is cleared; ``None`` = never."""


def impair_request(  # noqa: PLR0913 — one parameter per option
    *,
    delay: Delay = None,
    jitter: Jitter = None,
    loss: Loss = None,
    rate: Rate = None,
    corrupt: Corrupt = None,
    duplicate: Duplicate = None,
    reorder: Reorder = None,
    expire: Expire = None,
    port: ImpairPort = None,
    proto: Proto = None,
    side: Side = None,
) -> ImpairRequest:
    """Turn the impairment options into what :func:`~otto.link.impair_link` takes.

    Each impairment and the port may be text, as on the command line, or a
    number. A zero clears that one impairment. A rate needs its unit, so the
    only number it takes is zero.

    Args:
        delay: Delay in milliseconds, or text with a ``us``/``ms``/``s`` suffix.
        jitter: Jitter, spelled as *delay*.
        loss: Packet loss in percent.
        rate: Rate limit with a tc unit, such as ``"10mbit"``.
        corrupt: Corruption in percent.
        duplicate: Duplication in percent.
        reorder: Reordering in percent.
        expire: Seconds after which the impairment clears itself.
        port: One port or a ``START:END`` range to scope the impairment to.
        proto: With *port*, ``"tcp"`` or ``"udp"``.
        side: With *port*, ``"dst"`` or ``"src"``.

    Raises:
        otto.errors.InvalidOptionError: A value that does not parse, no
            impairment at all, *proto* or *side* without *port*, or an
            *expire* that is no whole number from 1 up.
    """
    with _refusals_named():
        # Evaluated top to bottom, which decides which of two wrong values is named.
        params = ImpairmentParams(
            delay_ms=_time_ms(delay, OPTION_OF["delay_ms"]),
            jitter_ms=_time_ms(jitter, OPTION_OF["jitter_ms"]),
            loss_pct=_percent(loss, OPTION_OF["loss_pct"]),
            corrupt_pct=_percent(corrupt, OPTION_OF["corrupt_pct"]),
            duplicate_pct=_percent(duplicate, OPTION_OF["duplicate_pct"]),
            reorder_pct=_percent(reorder, OPTION_OF["reorder_pct"]),
            rate=None if rate is None else parse_rate(text=spell_number(rate)),
        )
    if params.is_empty():
        raise InvalidOptionError(
            "impair needs at least one parameter option (--delay/--loss/--rate/...)."
        )
    selector = _selector(port=port, proto=proto, side=side)
    if expire is not None:
        if isinstance(expire, bool) or not isinstance(expire, int):
            raise InvalidOptionError(f"--expire {expire!r} is not a whole number of seconds")
        if expire < _MIN_EXPIRE_S:
            raise InvalidOptionError(f"--expire must be at least {_MIN_EXPIRE_S} second")
    return ImpairRequest(params=params, selector=selector, expire=expire)


def repair_selector(
    *, port: RepairPort = None, proto: Proto = None, side: Side = None
) -> Selector | None:
    """Turn the repair options into the selector :func:`~otto.link.repair_link` takes.

    Args:
        port: The port or ``START:END`` range whose impairment to clear, as
            text or a number. ``None`` repairs everything.
        proto: With *port*, ``"tcp"`` or ``"udp"``.
        side: With *port*, ``"dst"`` or ``"src"``.

    Raises:
        otto.errors.InvalidOptionError: A port, protocol or side that is not
            one, or *proto* or *side* without *port*.
    """
    return _selector(port=port, proto=proto, side=side)


def _selector(*, port: str | int | None, proto: str | None, side: str | None) -> Selector | None:
    """Return the selector the three options name; ``None`` when none is given."""
    if port is None:
        for flag, value in (("--proto", proto), ("--side", side)):
            if value is not None:
                raise InvalidOptionError(f"{flag} needs --port.")
        return None
    with _refusals_named():
        return Selector.parse(port_text=spell_number(port), proto=proto, side=side)


@contextmanager
def _refusals_named() -> Generator[None]:
    """Raise a parser's ``ValueError`` as the named refusal, with its message."""
    try:
        yield
    except ValueError as e:
        raise InvalidOptionError(str(e)) from e


def _time_ms(value: str | float | None, option: str) -> float | None:
    if value is None:
        return None
    ms = parse_time_ms(text=spell_number(value), option=option)
    if math.isinf(ms * 1000):
        # The applied state is compared in microseconds, which must fit a float too.
        raise ValueError(f"{option} is too large a number")
    return ms


def _percent(value: str | float | None, option: str) -> float | None:
    return None if value is None else parse_percent(text=spell_number(value), option=option)


def spell_number(value: str | float) -> str:
    """Spell *value* as the text the parsers read, so that they alone judge it.

    A number is written out in plain digits, since the parsers take no
    exponent (``str(0.00001)`` is ``1e-05``). Every spelling of zero is
    ``0``, the one that clears a rate. A negative number, ``nan`` and ``inf``
    give text the parsers refuse, and so does a ``bool``, which is an ``int``
    but not an amount.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if value == 0:
        return "0"
    # Imported here: `otto link --help` loads this module, and the command line sends text only.
    from decimal import Decimal

    return format(Decimal(value if isinstance(value, int) else repr(float(value))), "f")
