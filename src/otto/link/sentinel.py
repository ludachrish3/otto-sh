"""otto-impair argv sentinel + expire-timer discovery (spec §7; v2 spec 2026-07-11 §1).

Wire formats, percent-encoded segments, framing via :mod:`otto.host.daemon`:

- v1 (whole-link timers): ``otto-impair:v1:<link-id>:<netdev>``
- v2 (decode only; per-selector timers from older otto):
  ``otto-impair:v2:<link-id>:<netdev>:<port>:<proto-or-empty>``
- v3 (per-selector timers):
  ``otto-impair:v3:<link-id>:<netdev>:<port>:<end-or-empty>:<proto-or-empty>:<side-or-empty>``
- v4 (timers of what an interface receives, and of both ways when a host is impaired by itself,
  whole or per selector):
  ``otto-impair:v4:<way>:<link-id>:<netdev>:<port>:<end>:<proto>:<side>``, each of the last
  four empty when it is not given. An empty port is the whole interface.

The first three are always timers of what an interface sends.

v1 stays parseable forever so repair cancels timers launched by older otto.
The timer process's argv IS the state — discoverable via ``ps``, unambiguously
otto's, owner-agnostic.
"""

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from ..host.daemon import dec, enc, encode_token, parse_ps_output, ps_scan_command, split_token
from .model import Way
from .params import IMPAIR_SENTINEL_READ_VERSIONS, Selector

if TYPE_CHECKING:
    from collections.abc import Callable

IMPAIR_SENTINEL_PREFIX = "otto-impair"
IMPAIR_SENTINEL_VERSION = "v1"
"""The whole-link writer's version (:func:`encode_impair_sentinel`)."""
IMPAIR_SENTINEL_VERSION_V3 = "v3"
"""The per-selector writer's version (:func:`encode_impair_sentinel_v3`).

Each writer names its own version; a test holds the three equal to
``IMPAIR_SENTINEL_WRITE_VERSIONS`` (``otto.link.params``), so none can emit
an undeclared one."""
IMPAIR_SENTINEL_VERSION_V4 = "v4"
"""The version of :func:`encode_impair_sentinel_v4`, which names the way."""

IMPAIR_PS_COMMAND: str = ps_scan_command(IMPAIR_SENTINEL_PREFIX, mark_failure=True)
"""The per-host expire-timer scan. Built by
:func:`otto.host.daemon.ps_scan_command` — see it for the procps
portability story; bytes pinned by ``TestWireGolden``. A ``ps`` that failed
prints a marker instead of nothing, so every reader asks
:func:`otto.host.daemon.ps_failed` before it takes an empty answer for "none"."""


@dataclass(frozen=True, slots=True)
class ImpairTimer:
    """One live expire-timer seen in a ps scan."""

    pid: int
    link_id: str
    netdev: str
    selector: Selector | None
    """``None`` = a timer of the whole interface; set = a per-selector timer."""
    way: Way = Way.OUT
    """Whether it clears what the interface sends (v1 to v3) or receives (v4)."""
    age_seconds: int | None = field(default=None, compare=False)
    """How long it had run when it was listed; ``None`` when that could not be read. It does not
    say which timer it is, so two readings of one timer are equal."""


def encode_impair_sentinel(link_id: str, netdev: str) -> str:
    """v1 sentinel token tagging one placement's WHOLE-LINK expire timer.

    Whole-link timers deliberately stay on v1 — the whole-link path is
    byte-identical to pre-selector otto (spec 2026-07-11 hard constraint).
    """
    return encode_token(
        IMPAIR_SENTINEL_PREFIX, IMPAIR_SENTINEL_VERSION, (enc(link_id), enc(netdev))
    )


def _selector_payload(link_id: str, netdev: str, selector: Selector) -> list[str]:
    """Return the encoded fields that v3 and v4 share for a timer of one *selector*."""
    values = (link_id, netdev, selector.port, selector.end, selector.proto, selector.side)
    return [enc(value) for value in values]


def encode_impair_sentinel_v3(link_id: str, netdev: str, selector: Selector) -> str:
    """v3 sentinel token tagging one selector's expire timer on one placement."""
    return encode_token(
        IMPAIR_SENTINEL_PREFIX,
        IMPAIR_SENTINEL_VERSION_V3,
        _selector_payload(link_id, netdev, selector),
    )


def encode_impair_sentinel_v4(
    link_id: str, netdev: str, selector: Selector | None, way: Way
) -> str:
    """v4 sentinel token tagging a timer of one *way* across an interface."""
    payload = (
        [enc(link_id), enc(netdev), "", "", "", ""]
        if selector is None
        else _selector_payload(link_id, netdev, selector)
    )
    return encode_token(IMPAIR_SENTINEL_PREFIX, IMPAIR_SENTINEL_VERSION_V4, (way.value, *payload))


def timer_sentinel(
    link_id: str,
    netdev: str,
    selector: Selector | None,
    way: Way = Way.OUT,
    *,
    names_way: bool = False,
) -> str:
    """Return the sentinel for an expire timer.

    v4 for what *netdev* receives, and with *names_way* for what it sends too.
    Without that, what it sends has v3 for one *selector* and v1 for the whole link.
    """
    if names_way or way is Way.IN:
        return encode_impair_sentinel_v4(link_id, netdev, selector, way)
    if selector is None:
        return encode_impair_sentinel(link_id, netdev)
    return encode_impair_sentinel_v3(link_id, netdev, selector)


def _selector_or_none(port_text: str, proto_text: str, side_text: str) -> Selector | None:
    """Decode a sentinel's selector segments; ``None`` = not a selector otto writes."""
    try:
        return Selector.parse(port_text=port_text, proto=proto_text or None, side=side_text or None)
    except ValueError:
        return None


def _decode_v1(pid: int, payload: list[str]) -> ImpairTimer | None:
    return ImpairTimer(pid, dec(payload[0]), dec(payload[1]), None)


def _decode_v2(pid: int, payload: list[str]) -> ImpairTimer | None:
    selector = _selector_or_none(dec(payload[2]), dec(payload[3]), "")
    if selector is None:
        return None
    return ImpairTimer(pid, dec(payload[0]), dec(payload[1]), selector)


def _decode_v3(pid: int, payload: list[str]) -> ImpairTimer | None:
    port, end = dec(payload[2]), dec(payload[3])
    selector = _selector_or_none(f"{port}:{end}" if end else port, dec(payload[4]), dec(payload[5]))
    if selector is None:
        return None
    return ImpairTimer(pid, dec(payload[0]), dec(payload[1]), selector)


def _decode_v4(pid: int, payload: list[str]) -> ImpairTimer | None:
    way = next((way for way in Way if way.value == payload[0]), None)
    if way is None:
        return None
    if not any(payload[3:]):
        return ImpairTimer(pid, dec(payload[1]), dec(payload[2]), None, way)
    decoded = _decode_v3(pid, payload[1:])
    return None if decoded is None else replace(decoded, way=way)


_DECODERS: "dict[str, tuple[int, Callable[[int, list[str]], ImpairTimer | None]]]" = {
    "v1": (2, _decode_v1),
    "v2": (4, _decode_v2),
    "v3": (6, _decode_v3),
    "v4": (7, _decode_v4),
}
"""Each readable version's payload segment count and decoder; keys equal the declared reads.

:func:`parse_impair_timer` walks ``IMPAIR_SENTINEL_READ_VERSIONS``, never
this table's keys, so a decoder whose version is not declared reads nothing."""


def parse_impair_timer(pid: int, token: str) -> ImpairTimer | None:
    """Decode the *token* that process *pid* carries; ``None`` if not ours or undeclared.

    v2 (older otto) decodes to a single-port, either-side selector. Versions
    outside ``IMPAIR_SENTINEL_READ_VERSIONS`` and malformed payloads
    (non-numeric/out-of-range port, unknown proto/side/way) parse to ``None``,
    never an error — the framing stability contract.
    """
    for version in IMPAIR_SENTINEL_READ_VERSIONS:
        segments, decode = _DECODERS[version]
        payload = split_token(token, IMPAIR_SENTINEL_PREFIX, version, segments)
        if payload is not None:
            return decode(pid, payload)
    return None


# DEBT(no-tuple-return): three parsed fields; callers index into it.
# ast-grep-ignore: no-tuple-return
def parse_impair_sentinel(token: str) -> tuple[str, str, Selector | None] | None:
    """Decode a token to ``(link_id, netdev, selector)``; ``None`` if not ours or undeclared.

    The names :func:`parse_impair_timer` reads, without the way.
    """
    timer = parse_impair_timer(0, token)
    return None if timer is None else (timer.link_id, timer.netdev, timer.selector)


def parse_impair_ps(output: str) -> list[ImpairTimer]:
    """Reconstruct live timers from :data:`IMPAIR_PS_COMMAND` output, whatever their version."""
    found: list[ImpairTimer] = []
    for proc in parse_ps_output(output, IMPAIR_SENTINEL_PREFIX):
        timer = parse_impair_timer(proc.pid, proc.token)
        if timer is not None:
            found.append(replace(timer, age_seconds=proc.age_seconds if proc.age_known else None))
    return found
