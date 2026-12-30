"""The impairment vocabulary: parameters, selectors, the read-back shape and the impairer contract.

The link-impairment spec, §3.1/§3.3:
bare time = milliseconds, bare percent = percent, rate REQUIRES an explicit tc
unit; re-impair merges per-param last-one-wins and an explicit zero clears just
that param.

The impairer contract (:class:`LinkImpairer`, the :class:`ScopedState` it parses
back, and the selector band numbering) lives here too, beside the types it is
written in, so a built-in impairer (``otto.link.netem``) imports only this
module and the registry (``otto.link.impairer``) names it by reference without
a loop. Standard library only.
"""

# Spec: docs/superpowers/specs/2026-07-10-link-impairment-design.md §3.1/§3.3.

import re
from abc import ABC, abstractmethod
from collections.abc import Collection
from dataclasses import dataclass, field, fields, replace
from typing import Any, ClassVar, Literal

from typing_extensions import final

_TIME_RE = re.compile(r"^(?P<num>\d+(?:\.\d+)?)(?P<unit>us|ms|s)?$")
_PERCENT_RE = re.compile(r"^(?P<num>\d+(?:\.\d+)?)%?$")

# tc's full rate-unit vocabulary → bits-per-second multiplier. This is the ONE
# source of truth for both the accept-regex (parse_rate) AND canonicalization
# (canonical_key): SI decimal bit-forms (kbit=1000), byte-forms (bps = *8, so
# 1kbps = 8000 bit/s), and the IEC binary forms tc also accepts (kibit=1024,
# kibps=1024*8). See ``canonical_key`` for WHY canonicalization is needed
# (final-review Critical 2026-07-10).
_RATE_UNITS_BPS: dict[str, int] = {
    "bit": 1,
    "kbit": 1_000,
    "mbit": 1_000_000,
    "gbit": 1_000_000_000,
    "tbit": 1_000_000_000_000,
    "bps": 8,
    "kbps": 8_000,
    "mbps": 8_000_000,
    "gbps": 8_000_000_000,
    "tbps": 8_000_000_000_000,
    "kibit": 1_024,
    "mibit": 1_024**2,
    "gibit": 1_024**3,
    "tibit": 1_024**4,
    "kibps": 1_024 * 8,
    "mibps": 1_024**2 * 8,
    "gibps": 1_024**3 * 8,
    "tibps": 1_024**4 * 8,
}
# Longest unit first so the anchored full-match never stops short (e.g. `bit`
# swallowing only the tail of `kibit`).
_RATE_UNIT_ALT = "|".join(sorted(_RATE_UNITS_BPS, key=len, reverse=True))
_RATE_RE = re.compile(rf"^(?P<num>\d+(?:\.\d+)?)(?P<unit>{_RATE_UNIT_ALT})$")

_TIME_TO_MS = {"us": 0.001, "ms": 1.0, "s": 1000.0, None: 1.0}
_MAX_PERCENT = 100.0

IMPAIR_SENTINEL_READ_VERSIONS: list[str] = ["v1", "v2", "v3", "v4"]
"""``otto-impair`` expire-timer sentinel versions :mod:`otto.link.sentinel` decodes (dump spec §13).

``v2`` comes from older otto: it is read so repair cancels its timers, never
written. The lists live here, not in the sentinel module, because this module
imports only the standard library and every sentinel reader already imports
it; a module of their own would add an import to ``otto link`` help."""

IMPAIR_SENTINEL_WRITE_VERSIONS: list[str] = ["v1", "v3", "v4"]
"""``otto-impair`` sentinel versions otto launches timers under.

``v1`` tags a whole-link timer, ``v3`` a per-selector one, and ``v4`` either
kind for what an interface receives."""


def parse_time_ms(*, text: str, option: str) -> float:
    """Parse a time value in milliseconds; a bare number means ms (spec §3.1)."""
    m = _TIME_RE.match(text.strip().lower())
    if m is None:
        raise ValueError(
            f"{option} {text!r} is not a time value (bare number = ms; us/ms/s suffixes)"
        )
    return float(m.group("num")) * _TIME_TO_MS[m.group("unit")]


def parse_percent(*, text: str, option: str) -> float:
    """Parse a percentage; a bare number means percent (spec §3.1)."""
    m = _PERCENT_RE.match(text.strip())
    if m is None:
        raise ValueError(f"{option} {text!r} is not a percentage (bare number = percent)")
    value = float(m.group("num"))
    if value > _MAX_PERCENT:
        raise ValueError(f"{option} {value:g} is over 100%")
    return value


def parse_rate(*, text: str) -> str:
    """Parse a rate; an explicit tc unit is REQUIRED. Bare ``"0"`` clears (§3.3)."""
    cleaned = text.strip().lower()
    if cleaned == "0":
        return "0"
    if _RATE_RE.match(cleaned) is None:
        raise ValueError(
            f"--rate {text!r} needs an explicit unit (kbit/mbit/gbit/...) — "
            "there is no natural default for bandwidth"
        )
    return cleaned


def _fmt(value: float) -> str:
    return f"{value:g}"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ImpairmentParams:
    """One impairment parameter set. ``None`` = not set/absent."""

    delay_ms: float | None = None
    jitter_ms: float | None = None
    loss_pct: float | None = None
    corrupt_pct: float | None = None
    duplicate_pct: float | None = None
    reorder_pct: float | None = None
    rate: str | None = None
    """Canonical lowercase tc rate string (``"10mbit"``); ``"0"`` = clear."""

    def is_empty(self) -> bool:
        """Return ``True`` if every param is unset."""
        return all(getattr(self, f.name) is None for f in fields(self))

    def merged_over(self, *, base: "ImpairmentParams") -> "ImpairmentParams":
        """Per-param last-one-wins over *base*; explicit zeros clear (spec §3.3)."""
        merged: dict[str, float | str | None] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if value is None:
                value = getattr(base, f.name)
            if value in (0.0, "0"):
                value = None
            merged[f.name] = value
        return ImpairmentParams(**merged)  # ty: ignore[invalid-argument-type]

    def validate(self) -> None:
        """Enforce netem coupling rules.

        Evaluate AFTER merge — a jitter or reorder given now may be joining
        a delay that was already applied in an earlier impair call.
        """
        if self.jitter_ms is not None and self.delay_ms is None:
            raise ValueError("--jitter requires a delay (given now or already applied)")
        if self.reorder_pct is not None and self.delay_ms is None:
            raise ValueError("--reorder requires a delay (given now or already applied)")

    def describe(self) -> str:
        """Human/argv-shaped summary with explicit units, e.g. ``delay 50ms loss 2%``."""
        parts: list[str] = []
        if self.delay_ms is not None:
            token = f"delay {_fmt(self.delay_ms)}ms"
            if self.jitter_ms is not None:
                token += f" {_fmt(self.jitter_ms)}ms"
            parts.append(token)
        if self.loss_pct is not None:
            parts.append(f"loss {_fmt(self.loss_pct)}%")
        if self.corrupt_pct is not None:
            parts.append(f"corrupt {_fmt(self.corrupt_pct)}%")
        if self.duplicate_pct is not None:
            parts.append(f"duplicate {_fmt(self.duplicate_pct)}%")
        if self.reorder_pct is not None:
            parts.append(f"reorder {_fmt(self.reorder_pct)}%")
        if self.rate is not None:
            parts.append(f"rate {self.rate}")
        return " ".join(parts)


_PROTOS = ("tcp", "udp")
_SIDES = ("dst", "src")
_MAX_PORT = 65535
_PORT_TEXT_RE = re.compile(r"(?P<start>[0-9]{1,5})(?::(?P<end>[0-9]{1,5}))?")


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Selector:
    """One port-scoped impairment selector: a port or inclusive port range.

    Matches traffic whose SOURCE OR DESTINATION port falls in
    ``port..last`` — unless :attr:`side` narrows it to one of the two.
    :attr:`proto` narrows to one L4 protocol. ``None`` in either field means
    "both". Two selectors that overlap must nest (see :func:`collides`).
    """

    port: int
    """First port, 1-65535."""
    proto: str | None = None
    """``"tcp"``, ``"udp"``, or ``None`` = both."""
    end: int | None = field(default=None, kw_only=True)
    """Last port of a range; ``None`` = the single port :attr:`port`."""
    side: str | None = field(default=None, kw_only=True)
    """``"dst"``, ``"src"``, or ``None`` = either side."""

    def __post_init__(self) -> None:
        if not 1 <= self.port <= _MAX_PORT:
            raise ValueError(f"selector port {self.port} out of range 1-{_MAX_PORT}")
        if self.proto is not None and self.proto not in _PROTOS:
            raise ValueError(f"selector proto {self.proto!r} must be tcp or udp")
        if self.side is not None and self.side not in _SIDES:
            raise ValueError(f"selector side {self.side!r} must be src or dst")
        if self.end is not None:
            if not self.port <= self.end <= _MAX_PORT:
                raise ValueError(
                    f"selector range {self.port}:{self.end} must satisfy "
                    f"START <= END <= {_MAX_PORT}"
                )
            if self.end == self.port:
                # One key per meaning: 5000 and 5000:5000 are the same selector.
                object.__setattr__(self, "end", None)

    @classmethod
    def parse(
        cls, *, port_text: str, proto: str | None = None, side: str | None = None
    ) -> "Selector":
        """Build a selector from ``N`` or ``N:M`` text — the one text parser.

        The CLI and the expire-timer sentinel both go through here, so a
        spelling the CLI accepts is exactly one the sentinel can carry.
        """
        m = _PORT_TEXT_RE.fullmatch(port_text)
        if m is None:
            raise ValueError(
                f"port {port_text!r} must be PORT or START:END (e.g. 5201 or 5000:5010)"
            )
        end = m.group("end")
        return cls(
            port=int(m.group("start")),
            proto=proto,
            end=int(end) if end is not None else None,
            side=side,
        )

    @property
    def last(self) -> int:
        """Last port covered (:attr:`port` itself for a single-port selector)."""
        return self.port if self.end is None else self.end

    @property
    def protos(self) -> frozenset[str]:
        """Protocols covered."""
        return frozenset({self.proto}) if self.proto else frozenset(_PROTOS)

    @property
    def sides(self) -> frozenset[str]:
        """Port sides covered (``dst`` / ``src``)."""
        return frozenset({self.side}) if self.side else frozenset(_SIDES)

    @property
    def tier(self) -> int:
        """How many of (proto, side) are unnarrowed — 0, 1, or 2; lower is narrower."""
        return int(self.proto is None) + int(self.side is None)

    @property
    def port_text(self) -> str:
        """The ports alone, as ``--port`` takes them: ``5201`` or ``5000:5010``."""
        return str(self.port) if self.end is None else f"{self.port}:{self.end}"

    def describe(self) -> str:
        """Return the one string form for the selector.

        ``5201``, ``5000:5010``, ``5000:5010/tcp``, ``5000:5010/tcp dst`` —
        used uniformly by the CLI, ``list`` rows, error text and verify
        messages.
        """
        text = self.port_text
        if self.proto:
            text += f"/{self.proto}"
        if self.side:
            text += f" {self.side}"
        return text


def selector_order(selector: Selector) -> list[Any]:
    """Return what every listing sorts its selectors by: the ports first."""
    return [selector.port, selector.last, selector.proto or "", selector.side or ""]


def scope_contains(outer: Selector, inner: Selector) -> bool:
    """Whether every (proto, side) *inner* covers is also covered by *outer*."""
    return inner.protos <= outer.protos and inner.sides <= outer.sides


def overlaps(a: Selector, b: Selector) -> bool:
    """Whether some (proto, side, port) is covered by both selectors."""
    return (
        bool(a.protos & b.protos)
        and bool(a.sides & b.sides)
        and a.port <= b.last
        and b.port <= a.last
    )


def collides(a: Selector, b: Selector) -> bool:
    """Whether *a* and *b* may not coexist on one netdev.

    Overlapping selectors must nest: one scope strictly narrower than the
    other, so "the narrowest wins" names exactly one of them. A same-scope
    overlap, or an overlap where neither scope is narrower, collides. A
    selector never collides with itself — re-impairing it is a merge.
    """
    if a == b or not overlaps(a, b):
        return False
    same_scope = a.protos == b.protos and a.sides == b.sides
    nested = scope_contains(a, b) or scope_contains(b, a)
    return same_scope or not nested


def _canonical_rate_bps(rate: str | None) -> int | None:
    """Canonical integer bits-per-second for a stored rate string (``None`` stays ``None``)."""
    if rate is None:
        return None
    if rate == "0":
        return 0
    m = _RATE_RE.match(rate)
    if m is None:
        raise ValueError(f"cannot canonicalize rate {rate!r}: not a tc rate string")
    return round(float(m.group("num")) * _RATE_UNITS_BPS[m.group("unit")])


# DEBT(no-tuple-return): seven named impairment slots; wants a hashable NamedTuple.
# ast-grep-ignore: no-tuple-return
def canonical_key(*, params: ImpairmentParams) -> tuple[int | None, ...]:
    """Spelling-independent identity for *params* — compare MEANING, not text.

    tc canonicalizes on display, so the exact string otto applies is NOT the
    string it reads back: ``1.5mbit``->``1500Kbit``, ``10mbps``->``80Mbit``
    (bytes to bits, times 8), ``>=1s`` in ``%g`` seconds. A post-apply verify
    (and any equality that must survive a kernel round-trip) therefore has to
    canonicalize both sides first, or it false-fails on documented inputs.
    Times collapse to integer microseconds, percents to integer
    milli-percent, rate to integer bits-per-second via the
    ``_RATE_UNITS_BPS`` multiplier map; ``round`` scrubs float dust
    (``700 * 0.001 == 0.7000000000000001``) — final-review Critical 2026-07-10.

    Whole-millisecond delay/jitter values are tick-aligned (netem quantizes
    to 64ns psched ticks, and 1ms = 1,000,000ns divides evenly by 64) and
    round-trip through this key exactly. Sub-millisecond values do NOT:
    ``0.7ms`` is the QUANTIZATION example, not a round-trip-stable one — on
    real hardware it reads back as ``699us``, a genuine ~1us kernel-tick
    delta rather than a spelling reformat (observed live, 2026-07-10). This
    key still records that delta exactly (it must — it is the ONE place
    meaning is captured); :func:`equivalent` is where the tick-quantization
    tolerance for the delay/jitter slots lives.
    """

    def _us(ms: float | None) -> int | None:
        return None if ms is None else round(ms * 1000)

    def _mpct(pct: float | None) -> int | None:
        return None if pct is None else round(pct * 1000)

    return (
        _us(params.delay_ms),
        _us(params.jitter_ms),
        _mpct(params.loss_pct),
        _mpct(params.corrupt_pct),
        _mpct(params.duplicate_pct),
        _mpct(params.reorder_pct),
        _canonical_rate_bps(params.rate),
    )


def _time_close(x: int | None, y: int | None) -> bool:
    """Tick-quantization tolerance for one canonicalized time (µs) slot.

    ``None`` is only close to ``None`` — a missing field is never
    tolerance-close to a present one, so this can't hide a field that
    genuinely failed to apply. Otherwise: ``abs(x - y) <= max(2, 0.5% of the
    larger value)``. See :func:`equivalent` for the full WHY.
    """
    if x is None or y is None:
        return x == y
    return abs(x - y) <= max(2, 0.005 * max(x, y))


def equivalent(*, a: ImpairmentParams, b: ImpairmentParams) -> bool:
    """Return ``True`` when *a* and *b* mean the same impairment (see :func:`canonical_key`).

    The delay/jitter (TIME) slots of the canonical key compare with a small
    tolerance instead of exact equality; every other slot (percent, rate)
    still compares exactly. WHY: netem quantizes delay/jitter to 64ns
    kernel (psched) ticks and many a tc shows whole microseconds only, so a
    value like ``700us`` can read back as ``699us`` on real hardware — a
    genuine kernel-tick artifact, observed live 2026-07-10, not a spelling
    reformat (:func:`canonical_key` already handles those). The tolerance
    is ``max(2us, 0.5% of the larger value)``: the 2us floor is 2x the
    observed ~1us quantization delta, and the 0.5% relative band covers
    tc's ``%g`` display rounding at second scale (see the second-scale
    cases in ``TestTickQuantizationTolerance``).

    It is for *one* change: what was asked for, against what tc shows of it
    right after. One that failed to apply reads back as ``None`` (field
    missing) or the PRIOR value (merge never took). Only a change of less than
    the tolerance can pass for one that took. ``None`` is only equivalent to
    ``None``. Two readings are compared by :func:`is_the_same_but_for_rounding`,
    because somebody can have made a change that small between them.
    """
    ka = canonical_key(params=a)
    kb = canonical_key(params=b)
    delay_a, jitter_a, *rest_a = ka
    delay_b, jitter_b, *rest_b = kb
    return _time_close(delay_a, delay_b) and _time_close(jitter_a, jitter_b) and rest_a == rest_b


_MAX_DRIFT_NS = 7000
"""How far below its first reading a time can end up when it is restored from its reading, again
and again. netem keeps steps of 64 ns and ``tc`` prints whole microseconds of a short time, both
rounded down, so each time can lose one, and none is lost at a multiple of 8 us, which is a whole
number of steps."""


def is_the_same_but_for_rounding(*, before: ImpairmentParams, now: ImpairmentParams) -> bool:
    """Whether *now* is still *before*, when ``tc`` printed both of them.

    Both have to be the numbers that ``tc`` printed, only a delay or a jitter may be
    up to 7 us shorter, and never longer: that is what restoring it from its reading does
    to it. Any other difference is a change that somebody made. What was asked for is
    compared with what ``tc`` prints of it by :func:`equivalent`.
    """
    return (
        _can_drift_to(before.delay_ms, now.delay_ms)
        and _can_drift_to(before.jitter_ms, now.jitter_ms)
        and replace(now, delay_ms=before.delay_ms, jitter_ms=before.jitter_ms) == before
    )


def _can_drift_to(before: float | None, now: float | None) -> bool:
    """Whether a time of *before* ms is *now* still, or became that by rounding alone."""
    if before is None or now is None:
        return before is now
    return 0 <= round(before * 1e6) - round(now * 1e6) <= _MAX_DRIFT_NS


def exactly(params: ImpairmentParams) -> ImpairmentParams:
    """Return *params* with a zero in place of each one that is not set.

    An explicit zero clears (:meth:`ImpairmentParams.merged_over`), so merged
    over any impairment this leaves *params* and nothing else. Of empty *params*
    it leaves nothing.
    """
    zeros = {f.name: "0" if f.name == "rate" else 0.0 for f in fields(params)}
    given = {f.name: getattr(params, f.name) for f in fields(params)}
    return ImpairmentParams(
        **{name: zeros[name] if value is None else value for name, value in given.items()}  # ty: ignore[invalid-argument-type]
    )


def was_printed(params: ImpairmentParams) -> bool:
    """Whether ``tc`` printed the parameters of an impairment that was read as *params*.

    otto never applies an impairment without parameters. A ``tc`` that does not
    know netem prints the qdisc, and in place of its parameters that it has some.
    """
    return not params.is_empty()


# The impairer contract: what an impairer builds and parses back.

FIRST_SELECTOR_BAND = 4
"""prio bands 1-3 keep kernel-default priomap semantics; selectors start at band 4."""

MAX_SELECTORS = 8
"""Per-netdev selector cap (bands 4..11 inside the fixed 11-band prio root)."""

_FIXED_EXEMPTIONS = (
    "ARP",
    "DHCP (UDP 67, 68)",
    "ICMP destination-unreachable",
    "IPv4 packets with options",
)
"""What every guard keeps unimpaired, whatever its ports."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Guard:
    """What a guarded tree sends to its unimpaired band, beyond the fixed exemptions.

    A guard keeps otto's own connections through an interface working while
    the interface is impaired. Its ports are TCP ports. On traffic leaving the
    interface, ``source_ports`` are matched in the packet's source port field
    (a listener on the host answering) and ``destination_ports`` in its
    destination port field (the host dialling out). ARP, DHCP, ICMP
    destination-unreachable and IPv4 packets with options are always exempt.
    """

    source_ports: frozenset[int] = frozenset()
    """TCP ports of the host's listeners otto depends on."""
    destination_ports: frozenset[int] = frozenset()
    """TCP ports the host dials for otto."""

    def describe(self) -> list[str]:
        """Return one line per kind of traffic this guard keeps unimpaired, ports first."""
        return [
            *(f"TCP source port {port}" for port in sorted(self.source_ports)),
            *(f"TCP destination port {port}" for port in sorted(self.destination_ports)),
            *_FIXED_EXEMPTIONS,
        ]

    def received(self) -> "Guard":
        """Return the guard that keeps the same connections on the traffic the interface receives.

        A packet of a connection that arrives carries the ports the other way round.
        """
        return Guard(source_ports=self.destination_ports, destination_ports=self.source_ports)


@final
@dataclass(frozen=True, slots=True)
class ScopedState:
    """Discriminated read-back of one placement netdev's impairment shape.

    Exactly one of four kinds (spec §1): ``clean`` (no otto state — including
    kernel-default root qdiscs), ``whole`` (today's root netem,
    :attr:`whole` set), ``scoped`` (:attr:`selectors` maps each
    :class:`~otto.link.params.Selector` to its ``(band, params)``), or
    ``foreign`` (a root qdisc otto did not generate: reported by ``list``,
    loudly refused on mutate).

    :attr:`legacy` is true only for a ``whole`` state whose netem root does
    not carry otto's handle. Such a root is otto's on a site a link resolves
    to, and nowhere else. Compare two states by what they mean (their
    parameters), not by this flag.

    :attr:`guard` is set when the tree keeps some traffic unimpaired in a band
    of its own. A ``clean`` state with a guard is a guarded root that carries
    no impairment: a root is there, and it must go before another is built.
    """

    kind: Literal["clean", "whole", "scoped", "foreign"]
    whole: ImpairmentParams | None = None
    selectors: dict[Selector, tuple[int, ImpairmentParams]] = field(default_factory=dict)
    legacy: bool = False
    guard: Guard | None = None

    @classmethod
    def clean(cls, *, guard: Guard | None = None) -> "ScopedState":
        """No otto impairment state on the netdev; *guard* when a guarded root is left."""
        return cls("clean", guard=guard)

    @classmethod
    def whole_link(
        cls, *, params: ImpairmentParams, legacy: bool = False, guard: Guard | None = None
    ) -> "ScopedState":
        """Create a whole-link impairment; *legacy* when the root lacks otto's handle.

        With a *guard*, the impairment sits behind the guard's unimpaired band.
        """
        return cls("whole", whole=params, legacy=legacy, guard=guard)

    @classmethod
    def from_selectors(
        cls,
        *,
        selectors: dict[Selector, tuple[int, ImpairmentParams]],
        guard: Guard | None = None,
    ) -> "ScopedState":
        """Create a port-scoped tree: selector -> (band, params), behind *guard* when given."""
        return cls("scoped", selectors=dict(selectors), guard=guard)

    @classmethod
    def foreign(cls) -> "ScopedState":
        """Report a root qdisc otto did not generate — never mutated, only reported."""
        return cls("foreign")


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Unfinished:
    """A tree that a change of one impairment left between two of its commands."""

    rest: ScopedState
    """The tree without that impairment."""

    params: ImpairmentParams | None = None
    """What the leaf of that impairment has; ``None`` when there is no leaf."""

    half: bool = False
    """Some of its filters are missing."""

    guards: int | None = None
    """How many commands of the guard took effect, when it is not all there."""


class LinkImpairer(ABC):
    """Builds the shell commands that apply/read/clear one placement's impairment.

    Stateless: implementations build command strings and parse output; the
    orchestration layer (``otto.link.manage``) runs them on hosts.
    """

    host_families: ClassVar[frozenset[str]] = frozenset[str]()
    """Host families this impairer serves (e.g. ``frozenset({"unix"})``)."""

    supports_selectors: ClassVar[bool] = False
    """Whether this impairer implements the optional port-scoped surface
    (the ``scoped_*`` builders + :meth:`parse_scoped`). Defaults off so
    third-party impairers are unaffected; a ``--port`` request routed to a
    non-supporting impairer is a loud capability error in orchestration."""

    supports_guard: ClassVar[bool] = False
    """Whether this impairer can build a guarded tree (the ``guard*`` builders and
    :meth:`link_read_command`). Defaults off so third-party impairers are
    unaffected; such an impairer is refused on an interface otto depends on."""

    supports_ingress: ClassVar[bool] = False
    """Whether otto may use this impairer on what an interface *receives*.

    otto then redirects that traffic to an ``ifb`` device of its own and asks
    this impairer for its usual tree on that device, so there is nothing more
    to build. It has to say how its trees are recognized (:attr:`own_roots`,
    :attr:`own_leaf`). Defaults off so third-party impairers are unaffected;
    such an impairer is refused for the receiving direction."""

    supports_host_scan: ClassVar[bool] = False
    """Whether otto may look for this impairer's trees on every interface of a host.

    A link says that a tree on its interface is otto's. With this set, otto
    also finds and clears the trees no link places, by the marks on them, so
    these have to hold: :attr:`own_roots` is filled; the filters of a tree
    hang on parent ``1:``; a whole impairment without a guard is one qdisc,
    since anything under its root counts as somebody else's; and
    :meth:`parse_scoped` reads the plain ``tc qdisc show`` and ``tc filter
    show`` of one interface, whatever :attr:`supports_selectors` and
    :attr:`supports_guard` say. Defaults off so third-party impairers are
    unaffected."""

    own_roots: ClassVar[list[str]] = []
    """For :attr:`supports_ingress` and :attr:`supports_host_scan`: each text that ``tc qdisc
    show`` prints for a root this impairer writes, and for no other, such as ``qdisc netem 6f74:
    root``. A root with none of them is never taken for otto's there.
    An expire timer clears an ``ifb`` device only while it holds one of them."""

    own_leaf: ClassVar[str] = ""
    """For :attr:`supports_ingress` with :attr:`supports_selectors`: the text that ``tc qdisc
    show`` prints for every impaired leaf under this impairer's root."""

    kept_params: ClassVar[frozenset[str]] = frozenset[str]()
    """The fields of :class:`ImpairmentParams` that a live qdisc keeps when a command has none.

    A builder's command has to leave exactly its *params* on the interface. Where a kernel keeps
    a parameter that is not in the command, name its field here. When the impairment that is
    there has it and the new one does not, the builder gets it as an explicit zero
    (``0.0``, or ``"0"`` for the rate)."""

    @abstractmethod
    def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str:
        """Shell command applying *params* to *netdev* (idempotent replace)."""
        raise NotImplementedError

    @abstractmethod
    def read_command(self, netdev: str) -> str:
        """Shell command whose output :meth:`parse_read` understands."""
        raise NotImplementedError

    @abstractmethod
    def clear_command(self, netdev: str) -> str:
        """Shell command removing this impairer's state from *netdev*."""
        raise NotImplementedError

    @abstractmethod
    def parse_read(self, output: str) -> ImpairmentParams | None:
        """Parse :meth:`read_command` output; ``None`` = no impairment present."""
        raise NotImplementedError

    def scoped_root_command(self, *, netdev: str) -> str:
        """Command creating the scoped classful root on *netdev* (idempotent)."""
        raise NotImplementedError

    def scoped_band_command(self, *, netdev: str, band: int, params: ImpairmentParams) -> str:
        """Command applying *params* as band *band*'s per-selector leaf (idempotent)."""
        raise NotImplementedError

    def scoped_filter_commands(self, *, netdev: str, band: int, selector: Selector) -> list[str]:
        """Commands steering *selector*'s traffic into band *band*."""
        raise NotImplementedError

    def scoped_clear_selector_commands(
        self, *, netdev: str, band: int, selector: Selector
    ) -> list[str]:
        """Commands removing *selector*'s filters and its band leaf (root kept)."""
        raise NotImplementedError

    def scoped_read_commands(self, *, netdev: str) -> list[str]:
        """Return the two read commands whose outputs :meth:`parse_scoped` understands."""
        raise NotImplementedError

    def parse_scoped(self, *, qdisc_output: str, filter_output: str) -> ScopedState:
        """Parse :meth:`scoped_read_commands` outputs into a :class:`ScopedState`."""
        raise NotImplementedError

    def scoped_clear_progress(
        self,
        *,
        qdisc_output: str,  # noqa: ARG002 — the override's parameter; this default reads none
        filter_output: str,  # noqa: ARG002 — as above
        clears: Collection[tuple[int, Selector]],  # noqa: ARG002 — as above
    ) -> dict[tuple[int, Selector], bool]:
        """Read a tree on which some of *clears* may have stopped half-way.

        otto asks this when it paused expire timers and :meth:`parse_scoped`
        found no selectors in the outputs of :meth:`scoped_read_commands`.
        Each of *clears* is a band and the selector a timer clears there.
        The answer holds every selector on the tree with its band: ``True``
        when all of it is there, ``False`` when it is one of *clears* and
        what is left is what its own deletes leave. All of *clears* are
        ``False`` when only an empty scoped root is left. A timer may finish
        a clear that is ``False``.

        An empty answer (the default) means the tree cannot be explained this
        way. otto then discards the timers it paused.
        """
        return {}

    def parse_unfinished(
        self,
        *,
        qdisc_output: str,  # noqa: ARG002 — the override's parameter; this default reads none
        filter_output: str,  # noqa: ARG002 — as above
        band: int | None,  # noqa: ARG002 — as above
        selector: Selector | None,  # noqa: ARG002 — as above
        guard: Guard | None,  # noqa: ARG002 — as above
    ) -> "Unfinished | None":
        """Read a tree on which one change may have stopped between two of its commands.

        otto asks this when it undoes a change that did not end. *selector* is
        the port the change is about, in *band*. Both are ``None`` for a whole
        impairment. *guard* is the guard whose commands it had begun to send, if
        any. A port is half built with the first of its
        :meth:`scoped_filter_commands`, or with none, and half cleared after the
        first of its :meth:`scoped_clear_selector_commands`.

        ``None`` (the default) means that the tree cannot be explained this way.
        otto then takes it for somebody else's, changes nothing, and says so.
        It also names another port that it finds in *band* then, because that can
        be the first filters of a range.
        """
        return None

    def owns_parts(
        self,
        *,
        qdisc_output: str,  # noqa: ARG002 — the override's parameter; this default reads none
        filter_output: str,  # noqa: ARG002 — as above
    ) -> bool | None:
        """Say whether every part of a tree that is not whole is one this impairer writes.

        otto asks this when :meth:`parse_scoped` calls a tree foreign and the root
        is one of :attr:`own_roots`. A build or a clear that stopped half-way
        leaves such a tree. The outputs are those that :meth:`parse_scoped` got:
        of :meth:`scoped_read_commands`, or of ``tc qdisc show dev <netdev>`` and
        ``tc filter show dev <netdev> parent 1:`` where otto reads a tree by its
        mark, as on a device of its own.

        ``True`` when the root has a shape this impairer writes and each leaf and
        each filter on it is one it could have put there. ``False`` when any of it
        is not. ``None`` (the default) means that it cannot say.
        """
        return None

    def root_pattern(self, *, port: bool) -> str | None:  # noqa: ARG002 — the override's parameter; this default reads none
        """Return the pattern of the root of this impairer's port trees, or of its whole ones.

        An expire timer reads the interface's ``tc qdisc show`` when it comes
        due, and clears it only while the root has the pattern. *port* says
        which kind of impairment the timer is for. The text is on one line
        then, with each run of white space made one space, and can end in one.
        The pattern is an extended regular expression that has to mean the same to ``grep -E`` and
        to :mod:`re`.

        ``None`` (the default) takes every one of :attr:`own_roots`. With no
        text there either, a timer for that kind deletes whatever root is there.
        """
        return None

    def guarded_root_command(self, *, netdev: str, shape: Literal["whole", "scoped"]) -> str:
        """Command creating the classful root of a guarded *shape* tree on *netdev*."""
        raise NotImplementedError

    def guard_filter_commands(self, *, netdev: str, guard: Guard) -> list[str]:
        """Commands steering *guard*'s traffic into the unimpaired band, ahead of every selector."""
        raise NotImplementedError

    def guarded_leaf_command(self, *, netdev: str, params: ImpairmentParams) -> str:
        """Command applying *params* as the impaired leaf of a guarded whole tree (idempotent)."""
        raise NotImplementedError

    def link_read_command(self, *, netdev: str) -> str:
        """Command reading *netdev*'s link line, whose queue length sizes a guarded tree."""
        raise NotImplementedError

    def scoped_empty_condition(self, *, netdev: str) -> str | None:  # noqa: ARG002 — the override's parameter; this default reads none
        """Return a shell test true when the scoped root carries no impairment leaf.

        An expire timer of a port asks it before it deletes the root, unless
        :attr:`own_leaf` tells it the same. With ``None`` (the default) the
        empty root stays. A timer that cannot tell the root either
        (:meth:`root_pattern`) then deletes it when no filter is left.
        """
        return None
