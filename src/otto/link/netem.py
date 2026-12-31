"""NetEm — the first-party ``LinkImpairer`` (tc qdisc netem on unix hosts).

argv builders ALWAYS emit explicit units (spec §3.1) — tc's bare-number
semantics vary by parameter and iproute2 version. The parser reads
``tc qdisc show dev X`` back into :class:`~otto.link.params.ImpairmentParams`
(kernel qdisc config is the only state — spec §6) and tolerates both modern
and old iproute2 formatting (``50ms`` vs ``50.0ms``).
"""

import re
import shlex
from collections.abc import Collection
from dataclasses import dataclass
from typing import ClassVar, Literal

from typing_extensions import final, override

from .params import (
    FIRST_SELECTOR_BAND,
    MAX_SELECTORS,
    Guard,
    ImpairmentParams,
    LinkImpairer,
    ScopedState,
    Selector,
    Unfinished,
    collides,
    parse_rate,
)

_NUMBER = r"(?P<num>\d+(?:\.\d+)?(?:e[+-]?\d+)?)"
"""A number as ``tc`` prints it: with ``%g``, so ``1e+03ms`` is what it makes of 999.9 ms."""

_TIME_TOKEN = re.compile(rf"^{_NUMBER}(?P<unit>ns|nsec|us|usec|ms|msec|s|sec)$")
_PERCENT_TOKEN = re.compile(rf"^{_NUMBER}%$")
_TIME_TO_MS = {
    "ns": 1e-6,
    "nsec": 1e-6,
    "us": 0.001,
    "usec": 0.001,
    "ms": 1.0,
    "msec": 1.0,
    "s": 1000.0,
    "sec": 1000.0,
}
_PERCENT_KEYWORDS = {
    "loss": "loss_pct",
    "corrupt": "corrupt_pct",
    "duplicate": "duplicate_pct",
    "reorder": "reorder_pct",
}
_MIN_DELAY_TOKENS = 4
"""``qdisc netem <handle>: root ...`` — the shortest possible root-netem line."""

_SCOPED_BANDS = 11
"""Fixed prio band count: 3 kernel-default bands + the 8-selector cap. The
root is created ONCE per clean->scoped transition and never re-tuned while
scoped — re-`replace`-ing a live prio root risks the kernel re-initializing
bands and destroying sibling selectors' netem leaves."""

_KERNEL_DEFAULT_PRIOMAP = "1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1"
"""The kernel's default prio priomap: every TOS value maps to bands 1-3, so
unmatched traffic behaves exactly as with no qdisc (pfifo_fast equivalence)."""

_PROTO_NUM = {"tcp": 6, "udp": 17}

GUARD_BAND = 1
"""The band a guard steers otto's own traffic into. It carries no netem leaf."""

GUARDED_WHOLE_BANDS = 3
"""The band count of a guarded whole tree, the guard band, the impaired band and one unused."""

GUARDED_WHOLE_LEAF_BAND = 2
"""The band of a guarded whole tree that every unguarded packet takes, and that carries netem."""

_GUARDED_WHOLE_PRIOMAP = " ".join(["1"] * 16)
"""Every priority value maps to the second band (entries count from 0).

Only a filter sends a packet to band 1.
"""

GUARD_PREF_ARP = 1
"""The filter priority of the guard entry that keeps ARP unimpaired."""
GUARD_PREF_OPTIONS = 2
"""The filter priority of the guard entries that keep IPv4 packets with options unimpaired."""
GUARD_PREF_ICMP = 3
"""The filter priority of the guard entry that keeps ICMP destination-unreachable unimpaired."""
GUARD_PREF_DHCP = 4
"""The filter priority of the guard entries that keep DHCP unimpaired."""
GUARD_PREF_SOURCE = 5
"""The filter priority of the guard entries for TCP source ports."""
GUARD_PREF_DESTINATION = 6
"""The filter priority of the guard entries for TCP destination ports, the last guard priority."""

_GUARD_IHL = range(6, 16)
"""IPv4 header lengths, in 32-bit words, that mean the packet carries options."""
_GUARD_DHCP_PORTS = (67, 68)
_ICMP_PROTO = 1
_ICMP_DEST_UNREACHABLE = 3
_SELECTOR_PREF_MIN = 40
"""The lowest pref a selector entry can have (destination side, tier 0, band 4, TCP)."""

_SIDES_ORDER = ("dst", "src")
_PROTOS_ORDER = ("tcp", "udp")
_SIDE_MATCH = {"dst": "dport", "src": "sport"}
_PREF_SIDE_STRIDE = 1000
_PREF_TIER_STRIDE = 200
_PREF_BAND_STRIDE = 10
_MAX_TIER = 2


@dataclass(frozen=True, slots=True)
class _Slot:
    """One (side, proto) pair a selector covers — one pref, one or more u32 entries."""

    side: str
    proto: str


def _selector_slots(selector: Selector) -> list[_Slot]:
    """Return the slots *selector* occupies: dst before src, tcp before udp."""
    return [
        _Slot(side, proto)
        for side in _SIDES_ORDER
        if side in selector.sides
        for proto in _PROTOS_ORDER
        if proto in selector.protos
    ]


def _filter_pref(selector: Selector, band: int, slot: _Slot) -> int:
    """``1000*side + 200*tier + 10*band + proto`` — the pref order IS the precedence.

    The kernel walks filters in ascending pref and stops at the first match:
    every dport slot sorts before every sport slot (destination first), and
    within a side a strictly narrower selector has a strictly lower tier. Two
    selectors sharing a (side, tier, proto) cannot both match one packet on
    that side — that pair collides and is refused before any filter is
    written — so the band term only keeps prefs distinct.
    """
    return (
        _PREF_SIDE_STRIDE * _SIDES_ORDER.index(slot.side)
        + _PREF_TIER_STRIDE * selector.tier
        + _PREF_BAND_STRIDE * band
        + _PROTOS_ORDER.index(slot.proto)
    )


_PORT_SPACE = 0x10000


@dataclass(frozen=True, slots=True)
class PortPrefix:
    """One u32 port match: ports ``p`` with ``p & mask == value`` (16-bit)."""

    value: int
    mask: int


def port_prefixes(lo: int, hi: int) -> list[PortPrefix]:
    """Minimal mask-aligned blocks covering exactly ``lo..hi``, ascending.

    Repeatedly takes the largest power-of-two block aligned at ``lo`` that
    still fits. A single port is one ``0xffff`` prefix — the same filter
    shape a one-port selector always had. At most 30 blocks for 16 bits.
    """
    if not 0 <= lo <= hi < _PORT_SPACE:
        raise ValueError(f"port range {lo}:{hi} must satisfy 0 <= START <= END <= 65535")
    out: list[PortPrefix] = []
    while lo <= hi:
        size = lo & -lo if lo else _PORT_SPACE
        while size > hi - lo + 1:
            size //= 2
        out.append(PortPrefix(lo, (_PORT_SPACE - 1) & ~(size - 1)))
        lo += size
    return out


def netem_args(params: ImpairmentParams) -> str:
    """Render *params* as netem qdisc arguments with explicit units.

    One that is zero is written out. ``tc qdisc replace`` changes a qdisc with the
    same handle in place, and Linux then keeps what the command leaves out of
    :attr:`NetEmImpairer.kept_params`. The rest it resets.
    """
    return params.describe()


def _parse_time(token: str) -> float | None:
    m = _TIME_TOKEN.match(token)
    return float(m.group("num")) * _TIME_TO_MS[m.group("unit")] if m else None


def _parse_percent_token(token: str) -> float | None:
    m = _PERCENT_TOKEN.match(token)
    return float(m.group("num")) if m else None


def _is_rate(token: str) -> bool:
    try:
        parse_rate(text=token)
    except ValueError:
        return False
    return True


def parse_qdisc_show(output: str) -> ImpairmentParams | None:
    """Parse ``tc qdisc show dev X`` output; ``None`` = no root netem qdisc."""
    for line in output.splitlines():
        tokens = line.split()
        if (
            len(tokens) >= _MIN_DELAY_TOKENS
            and tokens[0] == "qdisc"
            and tokens[1] == "netem"
            and "root" in tokens
        ):
            return _parse_netem_tokens(tokens).params
    return None


@dataclass(frozen=True, slots=True)
class _Netem:
    """What one netem line of ``tc qdisc show`` says."""

    params: ImpairmentParams
    """What otto knows of it."""

    strange: str
    """The first words that otto cannot write again; empty when it can write all of the line."""


_PLACE_WORDS = frozenset({"parent", "dev", "refcnt", "seed"})
"""Words that are followed by one value and are no part of the impairment.

A kernel from 6.6 on prints the ``seed`` of every netem, asked for or not.
"""

_ALWAYS = (["limit", "1000"], ["gap", "1"])
"""What ``tc`` prints of an impairment that otto wrote, though otto did not name it.

The queue limit is always there, and the ``gap`` beside a reorder.
"""


def _parse_netem_tokens(tokens: list[str]) -> _Netem:
    """Read the words of a netem line. This is the one place that knows its grammar.

    A parameter without a value that otto reads is not in :attr:`_Netem.params`,
    and the words after it are read on.
    """
    kw: dict[str, float | str | None] = {}
    strange: list[str] = []
    i = 3  # qdisc netem <handle>
    while i < len(tokens):
        word, value = tokens[i], tokens[i + 1] if i + 1 < len(tokens) else ""
        known, used = True, 2
        if word == "delay" and value:
            kw["delay_ms"] = _parse_time(value)
            known = kw["delay_ms"] is not None
            jitter = _parse_time(tokens[i + 2]) if i + 2 < len(tokens) else None
            if jitter is not None:
                kw["jitter_ms"], used = jitter, 3
        elif word in _PERCENT_KEYWORDS and value:
            percent = kw[_PERCENT_KEYWORDS[word]] = _parse_percent_token(value)
            known = percent is not None
        elif word == "rate" and value:
            kw["rate"] = value.lower()
            known = _is_rate(value)
        elif not (word in _PLACE_WORDS and value) and [word, value] not in _ALWAYS:
            known, used = word == "root", 1
            if not known and not word[:1].isdigit() and value[:1].isdigit():
                word = f"{word} {value}"
            value = ""
        if not known:
            strange.append(f"{word} {value}".rstrip())
        i += used
    params = ImpairmentParams(**{k: v for k, v in kw.items() if v is not None})  # ty: ignore[invalid-argument-type]
    return _Netem(params, strange[0] if strange else "")


def unmodelled(output: str, *, band: int | None = None) -> str:
    """Return what ``tc qdisc show`` *output* has of a netem that otto cannot write again.

    That is an option otto does not know, or a parameter without its value.
    :func:`parse_qdisc_show` passes over it, so whoever is to put back what
    was read has to know. With *band* only the netem in that band counts.
    Empty when otto can write everything again.
    """
    place = [] if band is None else ["parent", f"1:{band:x}"]
    for line in output.splitlines():
        tokens = line.split()
        if tokens[:2] != ["qdisc", "netem"]:
            continue
        if place and place != tokens[3:5]:
            continue
        strange = _parse_netem_tokens(tokens).strange
        if strange:
            return strange
    return ""


WHOLE_ROOT_HANDLE = "6f74:"
"""The handle otto gives a whole-link netem root, which marks it as otto's.

A nonzero major below ``8000:``, so the kernel never picks it by itself, and
distinct from the scoped tree's ``1:`` root and its band leaves. A netem root
with any other handle is the legacy form.
"""

_ROOT_MIN_TOKENS = 3
_PRIO_MINOR_MIN = FIRST_SELECTOR_BAND
_PRIO_MINOR_MAX = FIRST_SELECTOR_BAND + MAX_SELECTORS - 1  # 11


def _root_tokens(output: str) -> list[str] | None:
    """Tokens of the root-qdisc line in ``tc qdisc show`` output; ``None`` = no root line."""
    for line in output.splitlines():
        tokens = line.split()
        if len(tokens) >= _ROOT_MIN_TOKENS and tokens[0] == "qdisc" and "root" in tokens:
            return tokens
    return None


def _prio_root_shape(tokens: list[str]) -> Literal["scoped", "guarded_whole"] | None:
    """Return which of otto's ``prio 1:`` roots *tokens* is; ``None`` = not one otto generates.

    ``scoped``: 11 bands and the kernel-default priomap. ``guarded_whole``: 3
    bands and a priomap of sixteen ``1`` entries. The priomap is read as the
    tokens after ``priomap``, so the old userland's double space is harmless.
    """
    if tokens[1] != "prio" or tokens[2] != "1:":
        return None
    try:
        bands = tokens[tokens.index("bands") + 1]
        priomap_i = tokens.index("priomap")
    except (ValueError, IndexError):
        # truncated output (e.g. a line ending in "... bands") is foreign,
        # same as any other malformed shape, never a crash.
        return None
    priomap = " ".join(tokens[priomap_i + 1 : priomap_i + 17])
    if bands == str(_SCOPED_BANDS) and priomap == _KERNEL_DEFAULT_PRIOMAP:
        return "scoped"
    if bands == str(GUARDED_WHOLE_BANDS) and priomap == _GUARDED_WHOLE_PRIOMAP:
        return "guarded_whole"
    return None


def _prio_root_pattern(bands: int, priomap: str) -> str:
    """Return the pattern of what :func:`_prio_root_shape` knows as this shape, on one line.

    What stands before the bands has no colon in it, so the pattern does not
    reach from the root into the next qdisc.
    """
    return f"qdisc prio 1: root [a-z0-9 ]*bands {bands} priomap {priomap}( |$)"


def is_receive_hook(tokens: list[str]) -> bool:
    """Whether a qdisc line is the interface's hook for received packets (``ingress``/``clsact``).

    The kernel keeps that hook beside the root, always at this handle and
    parent, so it is no part of the root's tree and otto's tree works next to it.
    """
    kind, place = tokens[1:2], tokens[2:5]
    return kind in (["ingress"], ["clsact"]) and place == ["ffff:", "parent", "ffff:fff1"]


def _parse_band_leaves(output: str, bands: range) -> dict[int, ImpairmentParams] | None:
    """Netem leaves in *bands* under our root: ``{band: params}``; ``None`` = foreign artifact.

    The interface's receive hook is passed over: it is not under the root.
    """
    leaves: dict[int, ImpairmentParams] = {}
    for line in output.splitlines():
        tokens = line.split()
        if len(tokens) < _ROOT_MIN_TOKENS or tokens[0] != "qdisc" or "root" in tokens:
            continue
        if is_receive_hook(tokens):
            continue
        try:
            parent = tokens[tokens.index("parent") + 1]
        except (ValueError, IndexError):
            return None
        major, _, minor = parent.partition(":")
        if major != "1" or not minor:
            return None
        try:
            band = int(minor, 16)
        except ValueError:
            return None
        handle = tokens[2]
        if tokens[1] != "netem" or band not in bands or handle != f"{band:x}0:":
            return None
        leaves[band] = _parse_netem_tokens(tokens).params
    return leaves


_MATCH_RE = re.compile(r"^match (?P<val>[0-9a-f]{8})/(?P<mask>[0-9a-f]{8}) at (?P<off>\d+)$")
_MATCHES_PER_BLOCK = 2
"""Exactly two u32 matches (proto @8, port @20) per selector filter block."""
_PROTO_MATCH_OFFSET = 8
_PORT_MATCH_OFFSET = 20


_Match = tuple[str, str, int]


@dataclass(frozen=True, slots=True)
class _FilterBlock:
    """One u32 entry of the filter read.

    It holds the entry's pref, band, protocol, ``(val, mask, off)`` matches,
    the hash table its ``fh`` names, and whether tc starred its ``flowid``.
    """

    pref: int
    band: int
    protocol: str
    matches: list[_Match]
    table: str = ""
    starred: bool = False


_FH_ENTRY_RE = re.compile(r"^[0-9a-f]+::[0-9a-f]+$")
_FH_TABLE_RE = re.compile(r"^[0-9a-f]+:$")
_FLOWID_RE = re.compile(r"^1:[0-9a-f]+$")
_VALUE_WORDS = frozenset({"parent", "protocol", "pref", "chain", "fh", "order", "flowid"})
_KEY_TOKENS = 5
"""``key ht H bkt 0``: the five tokens of a u32 entry's hash key."""
_DIVISOR_TOKENS = 3
"""``ht divisor 1``: the three tokens of a u32 table header."""


def _filter_line_fields(tokens: list[str]) -> dict[str, str] | None:
    """Return the fields of one ``filter`` line; ``None`` = a token otto's filters never print.

    otto's u32 entries print only ``filter``, ``parent 1:``, ``protocol P``,
    ``pref N``, ``u32``, ``chain 0``, ``fh``, ``order N``, ``key ht H bkt 0``,
    ``flowid 1:B`` and ``not_in_hw``, and the table header ``ht divisor 1``.
    Anything else (another chain, ``link``, ``action``, ``police``,
    ``offset``, ``hashkey``, ``terminal``) is a filter otto did not write.
    """
    if not tokens or tokens[0] != "filter":
        return None
    fields: dict[str, str] = {}
    i = 1
    while i < len(tokens):
        word = tokens[i]
        if word in ("u32", "not_in_hw"):
            fields[word] = ""
            i += 1
        elif (
            word == "key"
            and "key_ht" not in fields
            and tokens[i + 1 : i + 2] == ["ht"]
            and tokens[i + 3 : i + 5] == ["bkt", "0"]
        ):
            fields["key_ht"] = tokens[i + 2]
            i += _KEY_TOKENS
        elif word == "ht" and tokens[i + 1 : i + 3] == ["divisor", "1"]:
            fields["divisor"] = "1"
            i += _DIVISOR_TOKENS
        elif word in _VALUE_WORDS and word not in fields and i + 1 < len(tokens):
            fields[word] = tokens[i + 1]
            i += 2
        else:
            return None
    valid = (
        "u32" in fields
        and "protocol" in fields
        and fields.get("parent", "1:") == "1:"
        and fields.get("chain", "0") == "0"
        and fields.get("pref", "").isdigit()
    )
    return fields if valid else None


def _entry_fields_valid(fields: dict[str, str]) -> bool:
    """Whether a ``flowid`` line names one entry of a one-bucket table, as otto's do."""
    return (
        "divisor" not in fields
        and _FH_ENTRY_RE.match(fields.get("fh", "")) is not None
        and fields.get("order", "0").isdigit()
        and _FLOWID_RE.match(fields["flowid"]) is not None
    )


def _header_fields_valid(fields: dict[str, str]) -> bool:
    """Whether a line without ``flowid`` is one of the two header lines tc prints per pref."""
    return "order" not in fields and (
        "fh" not in fields or (_FH_TABLE_RE.match(fields["fh"]) is not None and "divisor" in fields)
    )


def _parse_filter_blocks(filter_output: str) -> list[_FilterBlock] | None:
    """Return one :class:`_FilterBlock` per u32 entry; ``None`` = foreign.

    Only ``filter ... u32`` lines that carry a ``flowid`` open a block (the
    bare and ``ht divisor`` headers carry no matches). Any non-empty line
    that fits neither shape is foreign, and so is any line naming a chain
    other than 0 or a token otto's own filters never print.

    The two userlands print ``tc filter show`` alike, with no ``parent 1:``
    token on filter lines. iproute2 6.1.0 marks an entry the classifier
    stops at (a terminal entry) with ``*flowid``, and prints a plain
    ``flowid`` for one it does not stop at. Classification continues past a
    non-terminal entry, so such an entry protects nothing. The old userland
    (iproute2-ss170501) prints a plain ``flowid`` for every entry. So the
    entries of one read must be alike: all starred, or all plain. A read
    that mixes the two is foreign.

    A u32 entry is only visited when it sits in its pref's root hash table.
    Per protocol and pref there is at most one table header, with divisor
    1, and every entry's ``fh`` table and ``key ht`` name that table in
    bucket 0. With no header in the read, the entries of a pref still agree
    on one table. See :func:`_tables_consistent`.
    """
    blocks: list[_FilterBlock] = []
    headers: dict[tuple[str, int], list[str]] = {}
    current: list[_Match] | None = None
    for raw in filter_output.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("match "):
            m = _MATCH_RE.match(line)
            if m is None or current is None:
                return None
            current.append((m.group("val"), m.group("mask"), int(m.group("off"))))
            continue
        tokens = line.split()
        fields = _filter_line_fields(["flowid" if t == "*flowid" else t for t in tokens])
        current = None
        if fields is None:
            return None
        if "flowid" not in fields:
            if not _header_fields_valid(fields):
                return None
            if "fh" in fields:
                key = (fields["protocol"], int(fields["pref"]))
                headers.setdefault(key, []).append(fields["fh"].removesuffix(":"))
            continue
        if not _entry_fields_valid(fields):
            return None
        table = fields["fh"].partition("::")[0]
        if fields.get("key_ht", table) != table:
            return None
        current = []
        blocks.append(
            _FilterBlock(
                pref=int(fields["pref"]),
                band=int(fields["flowid"].partition(":")[2], 16),
                protocol=fields["protocol"],
                matches=current,
                table=table,
                starred="*flowid" in tokens,
            )
        )
    return blocks if _tables_consistent(blocks, headers) else None


def _tables_consistent(
    blocks: list[_FilterBlock], headers: dict[tuple[str, int], list[str]]
) -> bool:
    """Whether every entry sits in its pref's one table, and all are starred alike.

    *headers* maps each protocol and pref to the tables its headers name.
    A pref may have at most one header. Its entries must all name one
    table, and that table must be the header's when there is a header.
    """
    if len({b.starred for b in blocks}) > 1:
        return False
    tables: dict[tuple[str, int], set[str]] = {}
    for block in blocks:
        tables.setdefault((block.protocol, block.pref), set()).add(block.table)
    if any(len(named) > 1 for named in headers.values()):
        return False
    return all(
        len(named) == 1 and named <= set(headers.get(key, named)) for key, named in tables.items()
    )


_TCP_MATCH: _Match = ("00060000", "00ff0000", _PROTO_MATCH_OFFSET)


def _guard_read_back(guard: Guard) -> list[tuple[int, str, tuple[_Match, ...]]]:
    """Return the ``(pref, protocol, matches)`` entries *guard*'s filters read back as, sorted."""
    udp: _Match = (f"{_PROTO_NUM['udp'] << 16:08x}", "00ff0000", _PROTO_MATCH_OFFSET)
    icmp: _Match = (f"{_ICMP_PROTO << 16:08x}", "00ff0000", _PROTO_MATCH_OFFSET)
    unreachable: _Match = (f"{_ICMP_DEST_UNREACHABLE << 24:08x}", "ff000000", _PORT_MATCH_OFFSET)
    entries: list[tuple[int, str, tuple[_Match, ...]]] = [
        (GUARD_PREF_ARP, "arp", (("00000000", "00000000", 0),)),
        *((GUARD_PREF_OPTIONS, "ip", ((f"{n << 24:08x}", "0f000000", 0),)) for n in _GUARD_IHL),
        (GUARD_PREF_ICMP, "ip", (icmp, unreachable)),
        *(
            (GUARD_PREF_DHCP, "ip", (udp, (f"{port:08x}", "0000ffff", _PORT_MATCH_OFFSET)))
            for port in _GUARD_DHCP_PORTS
        ),
        *(
            (
                GUARD_PREF_SOURCE,
                "ip",
                (_TCP_MATCH, (f"{port << 16:08x}", "ffff0000", _PORT_MATCH_OFFSET)),
            )
            for port in sorted(guard.source_ports)
        ),
        *(
            (
                GUARD_PREF_DESTINATION,
                "ip",
                (_TCP_MATCH, (f"{port:08x}", "0000ffff", _PORT_MATCH_OFFSET)),
            )
            for port in sorted(guard.destination_ports)
        ),
    ]
    return sorted((pref, proto, tuple(sorted(matches))) for pref, proto, matches in entries)


def _guard_port(block: _FilterBlock) -> int | None:
    """Return the TCP port a pref 5 or 6 guard entry names; ``None`` = not that entry's form."""
    others = [m for m in block.matches if m != _TCP_MATCH]
    if block.protocol != "ip" or len(block.matches) != _MATCHES_PER_BLOCK or len(others) != 1:
        return None
    val, mask, off = others[0]
    value = int(val, 16)
    if off != _PORT_MATCH_OFFSET:
        return None
    if block.pref == GUARD_PREF_SOURCE and mask == "ffff0000" and not value & 0xFFFF:
        return (value >> 16) or None
    if block.pref == GUARD_PREF_DESTINATION and mask == "0000ffff" and not value >> 16:
        return value or None
    return None


def _decode_guard(blocks: list[_FilterBlock]) -> Guard | None:
    """Return the guard *blocks* (prefs 1 to 6) spell exactly; ``None`` = not otto's guard."""
    source: set[int] = set()
    destination: set[int] = set()
    for block in blocks:
        if block.band != GUARD_BAND:
            return None
        if block.pref in (GUARD_PREF_SOURCE, GUARD_PREF_DESTINATION):
            port = _guard_port(block)
            if port is None:
                return None
            (source if block.pref == GUARD_PREF_SOURCE else destination).add(port)
    guard = Guard(source_ports=frozenset(source), destination_ports=frozenset(destination))
    read = sorted((b.pref, b.protocol, tuple(sorted(b.matches))) for b in blocks)
    return guard if read == _guard_read_back(guard) else None


@dataclass(frozen=True, slots=True)
class _FilterEntry:
    """One decoded u32 entry of our layout."""

    slot: _Slot
    tier: int
    prefix: PortPrefix


def _port_half(side: str, word_val: int, word_mask: int) -> PortPrefix | None:
    """Return the prefix in *side*'s half of the u32 port word (at 20); ``None`` = not ours.

    One that starts at port 0 is not: a selector begins at port 1.
    """
    if side == "dst":
        if word_val >> 16 or word_mask >> 16:
            return None
        value, mask = word_val & 0xFFFF, word_mask & 0xFFFF
    else:
        if word_val & 0xFFFF or word_mask & 0xFFFF:
            return None
        value, mask = word_val >> 16, word_mask >> 16
    inverse = ~mask & 0xFFFF
    if value == 0 or mask == 0 or inverse & (inverse + 1) or value & inverse:
        return None
    return PortPrefix(value, mask)


def _decode_entry(pref: int, band: int, matches: list[_Match]) -> _FilterEntry | None:
    """Validate one u32 block against the pref layout; ``None`` = not ours."""
    side_i, rest = divmod(pref, _PREF_SIDE_STRIDE)
    tier, rest = divmod(rest, _PREF_TIER_STRIDE)
    pref_band, proto_i = divmod(rest, _PREF_BAND_STRIDE)
    if (
        side_i >= len(_SIDES_ORDER)
        or tier > _MAX_TIER
        or proto_i >= len(_PROTOS_ORDER)
        or pref_band != band
        or not _PRIO_MINOR_MIN <= band <= _PRIO_MINOR_MAX
        or len(matches) != _MATCHES_PER_BLOCK
    ):
        return None
    slot = _Slot(_SIDES_ORDER[side_i], _PROTOS_ORDER[proto_i])
    proto_match = next((m for m in matches if m[2] == _PROTO_MATCH_OFFSET), None)
    port_match = next((m for m in matches if m[2] == _PORT_MATCH_OFFSET), None)
    if proto_match is None or port_match is None:
        return None
    val, mask, _ = proto_match
    if mask != "00ff0000" or (int(val, 16) >> 16) & 0xFF != _PROTO_NUM[slot.proto]:
        return None
    prefix = _port_half(slot.side, int(port_match[0], 16), int(port_match[1], 16))
    return None if prefix is None else _FilterEntry(slot, tier, prefix)


def _port_span(prefixes: set[PortPrefix]) -> range | None:
    """Return the one interval *prefixes* minimally tile; ``None`` = gap, overlap or non-minimal."""
    ordered = sorted(prefixes, key=lambda p: p.value)
    lo = cursor = ordered[0].value
    for p in ordered:
        if p.value != cursor:
            return None
        cursor += (~p.mask & 0xFFFF) + 1
    if cursor > _PORT_SPACE or port_prefixes(lo, cursor - 1) != ordered:
        return None
    return range(lo, cursor)


def _selector_from_band(slots: dict[_Slot, set[PortPrefix]], tiers: set[int]) -> Selector | None:
    """Rebuild one band's Selector; ``None`` = not a shape our builders emit."""
    sides = {s.side for s in slots}
    protos = {s.proto for s in slots}
    if set(slots) != {_Slot(side, proto) for side in sides for proto in protos}:
        return None
    spans = {_port_span(prefixes) for prefixes in slots.values()}
    span = spans.pop()
    if spans or span is None:
        return None
    try:
        selector = Selector(
            port=span.start,
            proto=protos.pop() if len(protos) == 1 else None,
            end=span.stop - 1,
            side=sides.pop() if len(sides) == 1 else None,
        )
    except ValueError:
        return None
    return selector if tiers == {selector.tier} else None


def parse_scoped_outputs(qdisc_output: str, filter_output: str) -> ScopedState:
    """Parse the two :meth:`NetEmImpairer.scoped_read_commands` outputs.

    Only trees otto generated parse as ``whole`` or ``scoped``; kernel-default
    roots (handle ``0:`` / ``noqueue``) are ``clean``; a root netem is
    ``whole``, marked ``legacy`` unless its handle is :data:`WHOLE_ROOT_HANDLE`;
    a guarded tree carries its :class:`~otto.link.params.Guard`, decoded only
    from the exact entries otto writes; everything else is ``foreign``.
    An otherwise-ours root with no leaf and no selector filter is ``clean``,
    with its guard when it has one: a timer race that empties the tree must
    not wedge exclusivity.
    """
    root = _root_tokens(qdisc_output)
    if root is None or root[1] == "noqueue" or root[2] == "0:":
        return ScopedState.clean()
    blocks = _parse_filter_blocks(filter_output)
    if blocks is None:
        return ScopedState.foreign()
    if root[1] == "netem":
        params = parse_qdisc_show(qdisc_output)
        legacy = root[2] != WHOLE_ROOT_HANDLE
        return (
            ScopedState.foreign()
            if params is None or blocks
            else ScopedState.whole_link(params=params, legacy=legacy)
        )
    shape = _prio_root_shape(root)
    if shape is None:
        return ScopedState.foreign()
    parts = _split_guard(blocks)
    if parts is None:
        return ScopedState.foreign()
    if shape == "guarded_whole":
        return _guarded_whole_state(qdisc_output, parts.guard, parts.selector_blocks)
    leaves = _selector_leaves(qdisc_output)
    if leaves is None:
        return ScopedState.foreign()
    if not leaves and not parts.selector_blocks:
        return ScopedState.clean(guard=parts.guard)
    selectors = _selectors_from_blocks(parts.selector_blocks, leaves)
    if selectors is None:
        return ScopedState.foreign()
    return ScopedState.from_selectors(selectors=selectors, guard=parts.guard)


@dataclass(frozen=True, slots=True)
class _FilterParts:
    """The filters of a ``1:`` root: the guard they spell, and the entries that steer selectors."""

    guard: Guard | None
    selector_blocks: list[_FilterBlock]


def _split_guard(blocks: list[_FilterBlock]) -> _FilterParts | None:
    """Separate a root's guard entries from its selector entries; ``None`` = not otto's guard."""
    guard_blocks = [b for b in blocks if b.pref <= GUARD_PREF_DESTINATION]
    guard = _decode_guard(guard_blocks) if guard_blocks else None
    if guard_blocks and guard is None:
        return None
    return _FilterParts(guard, [b for b in blocks if b.pref > GUARD_PREF_DESTINATION])


def _selector_leaves(qdisc_output: str) -> dict[int, ImpairmentParams] | None:
    """Return the netem leaves of a scoped root's selector bands; ``None`` = foreign artifact."""
    return _parse_band_leaves(qdisc_output, range(_PRIO_MINOR_MIN, _PRIO_MINOR_MAX + 1))


def clear_progress(
    qdisc_output: str, filter_output: str, clears: Collection[tuple[int, Selector]]
) -> dict[tuple[int, Selector], bool]:
    """Return every selector on the tree with its band, and whether all of it is there.

    One that is not all there is one of *clears*, stopped half-way. Several
    may have stopped at once, so every half-cleared band is found first, and
    what is left without them must be a tree otto writes. If it is not,
    something on it belongs to nobody in *clears*, and the answer is empty. An
    empty root is what every one of *clears* may have left.
    """
    root = _root_tokens(qdisc_output)
    blocks = _parse_filter_blocks(filter_output)
    if root is None or blocks is None or _prio_root_shape(root) != "scoped":
        return {}
    parts, leaves = _split_guard(blocks), _selector_leaves(qdisc_output)
    if parts is None or leaves is None:
        return {}
    if not leaves and not parts.selector_blocks:
        return dict.fromkeys(clears, False)
    half = {
        (band, selector)
        for band, selector in clears
        if band in leaves
        and _is_half_cleared(selector, band, [b for b in parts.selector_blocks if b.band == band])
    }
    bands = {band for band, _selector in half}
    whole = _selectors_from_blocks(
        [b for b in parts.selector_blocks if b.band not in bands],
        {band: params for band, params in leaves.items() if band not in bands},
    )
    if whole is None:
        return {}
    progress = dict.fromkeys(half, False)
    progress.update({(band, selector): True for selector, (band, _params) in whole.items()})
    return progress


def parse_unfinished_outputs(
    qdisc_output: str,
    filter_output: str,
    *,
    band: int | None,
    selector: Selector | None,
    guard: Guard | None,
) -> Unfinished | None:
    """Return what :meth:`~otto.link.params.LinkImpairer.parse_unfinished` asks for."""
    root, blocks = _root_tokens(qdisc_output), _parse_filter_blocks(filter_output)
    shape = None if root is None else _prio_root_shape(root)
    if shape is None or blocks is None:
        return None
    guarding = [b for b in blocks if b.pref <= GUARD_PREF_DESTINATION]
    steering = [b for b in blocks if b.pref > GUARD_PREF_DESTINATION]
    whole_guard, guards = _decode_guard(guarding) if guarding else None, None
    if whole_guard is None and guard is not None and _begins(guard, guarding):
        guards = len(guarding)
    elif whole_guard is None and guarding:
        return None
    if shape == "guarded_whole":
        leaves = _guarded_whole_leaf(qdisc_output)
        if selector is not None or steering or leaves is None:
            return None
        params = leaves.get(GUARDED_WHOLE_LEAF_BAND)
        return Unfinished(rest=ScopedState.clean(guard=whole_guard), params=params, guards=guards)
    leaves = _selector_leaves(qdisc_output)
    own = [b for b in steering if b.band == band]
    if leaves is None or (own and band not in leaves):
        return None
    params = None if band is None else leaves.pop(band, None)
    half = False
    if params is not None and selector is not None and band is not None:
        here = [(b.protocol, b.pref, _decode_entry(b.pref, b.band, b.matches)) for b in own]
        entries = _entries_of(selector, band)
        half = sorted(here, key=repr) != sorted(entries, key=repr)
        begun = len(set(here)) == len(here) and set(here) == set(entries[: len(here)])
        if half and not begun and not _is_half_cleared(selector, band, own):
            return None
    others = _selectors_from_blocks([b for b in steering if b.band != band], leaves)
    if others is None:
        return None
    rest = (
        ScopedState.from_selectors(selectors=others, guard=whole_guard)
        if others
        else ScopedState.clean(guard=whole_guard)
    )
    return Unfinished(rest=rest, params=params, half=half, guards=guards)


def _begins(guard: Guard, blocks: list[_FilterBlock]) -> bool:
    """Whether *blocks* are what the first commands of *guard* put there."""
    read = sorted((b.pref, b.protocol, tuple(sorted(b.matches))) for b in blocks)
    return (
        all(b.band == GUARD_BAND for b in blocks) and read == _guard_read_back(guard)[: len(read)]
    )


def _entries_of(selector: Selector, band: int) -> list[tuple[str, int, _FilterEntry]]:
    """Return the entries of *selector* in *band*, in the order of their commands."""
    return [
        ("ip", _filter_pref(selector, band, slot), _FilterEntry(slot, selector.tier, prefix))
        for slot in _selector_slots(selector)
        for prefix in port_prefixes(selector.port, selector.last)
    ]


def _is_half_cleared(selector: Selector, band: int, blocks: list[_FilterBlock]) -> bool:
    """Whether *blocks* are what *selector*'s own clear leaves on *band* before the leaf goes.

    The clear deletes one slot after the other, in :func:`_selector_slots`'s
    order, and each delete takes all of the slot's entries. So the slots that
    are left are the last ones, each complete. That is never all of another
    selector: one that needs only those slots is narrower, and its entries
    are in another tier.
    """
    here = [(b.protocol, b.pref, _decode_entry(b.pref, b.band, b.matches)) for b in blocks]
    entries = _entries_of(selector, band)
    slot = len(port_prefixes(selector.port, selector.last))
    lefts = (entries[done:] for done in range(slot, len(entries) + 1, slot))
    return any(len(here) == len(left) and set(here) == set(left) for left in lefts)


def has_only_own_parts(qdisc_output: str, filter_output: str) -> bool:
    """Whether the root is a ``prio 1:`` of otto's shape, and each thing on it is one otto writes.

    The tree need not be whole. A build that stopped has some guard entries,
    or a leaf without its filters. A clear that stopped has some of its slots.
    """
    root, blocks = _root_tokens(qdisc_output), _parse_filter_blocks(filter_output)
    shape = None if root is None else _prio_root_shape(root)
    if shape is None or blocks is None:
        return False
    leaves = (
        _selector_leaves(qdisc_output) if shape == "scoped" else _guarded_whole_leaf(qdisc_output)
    )
    entries = [(block.pref, block.protocol, tuple(sorted(block.matches))) for block in blocks]
    return (
        leaves is not None
        and len(set(entries)) == len(entries)
        and all(
            _is_guard_entry(block) or (shape == "scoped" and _selector_entry(block) is not None)
            for block in blocks
        )
    )


def _is_guard_entry(block: _FilterBlock) -> bool:
    """Whether *block* is an entry of some guard of otto's."""
    port = _guard_port(block)
    ports = frozenset() if port is None else frozenset({port})
    entry = (block.pref, block.protocol, tuple(sorted(block.matches)))
    some = Guard(source_ports=ports, destination_ports=ports)
    return block.band == GUARD_BAND and entry in _guard_read_back(some)


def _selector_entry(block: _FilterBlock) -> _FilterEntry | None:
    """Return the entry *block* is, of those that steer a selector; ``None`` = not one of otto's."""
    if block.pref < _SELECTOR_PREF_MIN or block.protocol != "ip":
        return None
    return _decode_entry(block.pref, block.band, block.matches)


def _guarded_whole_leaf(qdisc_output: str) -> dict[int, ImpairmentParams] | None:
    """Return the netem leaf of a guarded whole root, or none; ``None`` = foreign artifact."""
    band = GUARDED_WHOLE_LEAF_BAND
    return _parse_band_leaves(qdisc_output, range(band, band + 1))


def _guarded_whole_state(
    qdisc_output: str, guard: Guard | None, selector_blocks: list[_FilterBlock]
) -> ScopedState:
    """Return a guarded whole root's state: a full guard, no selector, a leaf on band 2 or none."""
    if guard is None or selector_blocks:
        return ScopedState.foreign()
    leaves = _guarded_whole_leaf(qdisc_output)
    if leaves is None:
        return ScopedState.foreign()
    if not leaves:
        return ScopedState.clean(guard=guard)
    return ScopedState.whole_link(params=leaves[GUARDED_WHOLE_LEAF_BAND], guard=guard)


def _selectors_from_blocks(
    blocks: list[_FilterBlock], leaves: dict[int, ImpairmentParams]
) -> dict[Selector, tuple[int, ImpairmentParams]] | None:
    """Rebuild a scoped tree's selectors from its selector entries; ``None`` = foreign."""
    slots_by_band: dict[int, dict[_Slot, set[PortPrefix]]] = {}
    tiers_by_band: dict[int, set[int]] = {}
    for block in blocks:
        entry = _selector_entry(block)
        if entry is None:
            return None
        prefixes = slots_by_band.setdefault(block.band, {}).setdefault(entry.slot, set())
        if entry.prefix in prefixes:
            return None
        prefixes.add(entry.prefix)
        tiers_by_band.setdefault(block.band, set()).add(entry.tier)
    if set(slots_by_band) != set(leaves):
        return None
    selectors: dict[Selector, tuple[int, ImpairmentParams]] = {}
    for band, slots in slots_by_band.items():
        selector = _selector_from_band(slots, tiers_by_band[band])
        # A selector colliding with an earlier one (every pair is checked once)
        # is foreign: otto refuses such a pair before writing it, and in that
        # tree band order, not scope, would pick the winner.
        if (
            selector is None
            or selector in selectors
            or any(collides(selector, other) for other in selectors)
        ):
            return None
        selectors[selector] = (band, leaves[band])
    return selectors


def dev_arg(netdev: str) -> str:
    """``dev <netdev>``, the name quoted as one shell word (interface names come from lab data).

    ``shlex.quote`` itself rather than :func:`otto.host.shell_quote.shell_operand`:
    this foundation module may import only :mod:`otto.link.params` (``tach.toml``),
    and the name is the argument of tc's ``dev`` keyword, which tc never reads
    as an option, so the operand rule (refusing a leading ``-``) has nothing to
    add here.
    """
    return f"dev {shlex.quote(netdev)}"


def root_removal_command(netdev: str) -> str:
    """Return the command that removes the root of *netdev*, and with it the whole tree."""
    return f"tc qdisc del {dev_arg(netdev)} root"


@final
class NetEmImpairer(LinkImpairer):
    """tc/netem on a unix host's interface."""

    host_families: ClassVar[frozenset[str]] = frozenset({"unix"})
    supports_selectors: ClassVar[bool] = True
    supports_guard: ClassVar[bool] = True
    supports_ingress: ClassVar[bool] = True
    supports_host_scan: ClassVar[bool] = True
    own_roots: ClassVar[list[str]] = [f"qdisc netem {WHOLE_ROOT_HANDLE} root", "qdisc prio 1: root"]
    own_leaf: ClassVar[str] = "parent 1:"
    kept_params: ClassVar[frozenset[str]] = frozenset({"corrupt_pct", "reorder_pct", "rate"})

    @override
    def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str:
        """Idempotent ``tc qdisc replace`` command applying *params* to *netdev*."""
        return (
            f"tc qdisc replace {dev_arg(netdev)} root handle {WHOLE_ROOT_HANDLE} "
            f"netem {netem_args(params)}"
        )

    @override
    def root_pattern(self, *, port: bool) -> str:
        """Return the scoped root's, or for a whole impairment that of the two it can have."""
        if port:
            return _prio_root_pattern(_SCOPED_BANDS, _KERNEL_DEFAULT_PRIOMAP)
        guarded = _prio_root_pattern(GUARDED_WHOLE_BANDS, _GUARDED_WHOLE_PRIOMAP)
        return f"qdisc netem {WHOLE_ROOT_HANDLE} root|{guarded}"

    @override
    def read_command(self, netdev: str) -> str:
        """``tc qdisc show`` command; output is understood by :func:`parse_qdisc_show`."""
        return f"tc qdisc show {dev_arg(netdev)}"

    @override
    def clear_command(self, netdev: str) -> str:
        """``tc qdisc del`` command removing the root netem qdisc from *netdev*."""
        return root_removal_command(netdev)

    @override
    def parse_read(self, output: str) -> ImpairmentParams | None:
        """Parse :meth:`read_command` output via :func:`parse_qdisc_show`."""
        return parse_qdisc_show(output)

    @override
    def scoped_root_command(self, *, netdev: str) -> str:
        """Idempotent 11-band prio root; bands 1-3 keep kernel-default semantics."""
        return (
            f"tc qdisc replace {dev_arg(netdev)} root handle 1: "
            f"prio bands {_SCOPED_BANDS} priomap {_KERNEL_DEFAULT_PRIOMAP}"
        )

    @override
    def scoped_band_command(self, *, netdev: str, band: int, params: ImpairmentParams) -> str:
        """Idempotent netem leaf for *band*. classid/handle minors are HEX."""
        return (
            f"tc qdisc replace {dev_arg(netdev)} parent 1:{band:x} "
            f"handle {band:x}0: netem {netem_args(params)}"
        )

    @override
    def scoped_filter_commands(self, *, netdev: str, band: int, selector: Selector) -> list[str]:
        """u32 entries steering *selector* into *band*: one per port prefix per slot.

        Every entry of a slot shares that slot's single pref, so one
        ``tc filter del … pref P`` removes the whole slot.
        """
        prefixes = port_prefixes(selector.port, selector.last)
        return [
            f"tc filter add {dev_arg(netdev)} parent 1: pref {_filter_pref(selector, band, slot)} "
            f"protocol ip u32 match ip protocol {_PROTO_NUM[slot.proto]} 0xff "
            f"match ip {_SIDE_MATCH[slot.side]} {prefix.value} 0x{prefix.mask:04x} "
            f"flowid 1:{band:x}"
            for slot in _selector_slots(selector)
            for prefix in prefixes
        ]

    @override
    def scoped_clear_selector_commands(
        self, *, netdev: str, band: int, selector: Selector
    ) -> list[str]:
        """Delete *selector*'s slots (one ``tc filter del`` per pref) then its band's leaf."""
        cmds = [
            f"tc filter del {dev_arg(netdev)} parent 1: pref {_filter_pref(selector, band, slot)} "
            "protocol ip u32"
            for slot in _selector_slots(selector)
        ]
        cmds.append(f"tc qdisc del {dev_arg(netdev)} parent 1:{band:x} handle {band:x}0:")
        return cmds

    @override
    def scoped_read_commands(self, *, netdev: str) -> list[str]:
        """Qdisc + filter reads for :meth:`parse_scoped`.

        The filter read is guarded (``2>/dev/null || true``) belt-and-braces:
        captured live on the unix bed, iproute2 6.1.0, 2026-07-11,
        ``tc filter show ... parent 1:`` on a netdev with no ``1:`` parent
        (every clean or whole-link netdev) does NOT error — it exits 0 with
        empty stdout. The guard is kept anyway for older/other iproute2
        builds where this call is documented to fail; either way the read
        path must treat empty/absent output as 'no filters', not a host
        error.
        """
        return [
            f"tc qdisc show {dev_arg(netdev)}",
            f"tc filter show {dev_arg(netdev)} parent 1: 2>/dev/null || true",
        ]

    @override
    def parse_scoped(self, *, qdisc_output: str, filter_output: str) -> ScopedState:
        """Parse :meth:`scoped_read_commands` outputs via :func:`parse_scoped_outputs`."""
        return parse_scoped_outputs(qdisc_output, filter_output)

    @override
    def scoped_clear_progress(
        self, *, qdisc_output: str, filter_output: str, clears: Collection[tuple[int, Selector]]
    ) -> dict[tuple[int, Selector], bool]:
        """Read both outputs via :func:`clear_progress`."""
        return clear_progress(qdisc_output, filter_output, clears)

    @override
    def parse_unfinished(
        self,
        *,
        qdisc_output: str,
        filter_output: str,
        band: int | None,
        selector: Selector | None,
        guard: Guard | None,
    ) -> Unfinished | None:
        """Read both outputs via :func:`parse_unfinished_outputs`."""
        return parse_unfinished_outputs(
            qdisc_output, filter_output, band=band, selector=selector, guard=guard
        )

    @override
    def owns_parts(self, *, qdisc_output: str, filter_output: str) -> bool | None:
        """Read both outputs via :func:`has_only_own_parts`."""
        return has_only_own_parts(qdisc_output, filter_output)

    @override
    def guarded_root_command(self, *, netdev: str, shape: Literal["whole", "scoped"]) -> str:
        """Return the ``1:`` prio root of a guarded tree: 3 bands (whole) or the scoped root."""
        if shape == "scoped":
            return self.scoped_root_command(netdev=netdev)
        return (
            f"tc qdisc replace {dev_arg(netdev)} root handle 1: "
            f"prio bands {GUARDED_WHOLE_BANDS} priomap {_GUARDED_WHOLE_PRIOMAP}"
        )

    @override
    def guard_filter_commands(self, *, netdev: str, guard: Guard) -> list[str]:
        """Return the u32 entries steering *guard*'s traffic into band 1, at prefs 1 to 6.

        Every guard pref is below every selector pref, so the kernel's walk
        reaches a guard entry before any selector can claim the packet.
        """
        add = f"tc filter add {dev_arg(netdev)} parent 1: pref"
        flow = f"flowid 1:{GUARD_BAND}"
        tcp = f"match ip protocol {_PROTO_NUM['tcp']} 0xff"
        udp = f"match ip protocol {_PROTO_NUM['udp']} 0xff"
        return [
            f"{add} {GUARD_PREF_ARP} protocol arp u32 match u32 0 0 {flow}",
            *(
                f"{add} {GUARD_PREF_OPTIONS} protocol ip u32 match ip ihl {n} 0x0f {flow}"
                for n in _GUARD_IHL
            ),
            (
                f"{add} {GUARD_PREF_ICMP} protocol ip u32 match ip protocol {_ICMP_PROTO} 0xff "
                f"match ip icmp_type {_ICMP_DEST_UNREACHABLE} 0xff {flow}"
            ),
            *(
                f"{add} {GUARD_PREF_DHCP} protocol ip u32 {udp} match ip dport {port} 0xffff {flow}"
                for port in _GUARD_DHCP_PORTS
            ),
            *(
                f"{add} {GUARD_PREF_SOURCE} protocol ip u32 {tcp} "
                f"match ip sport {port} 0xffff {flow}"
                for port in sorted(guard.source_ports)
            ),
            *(
                f"{add} {GUARD_PREF_DESTINATION} protocol ip u32 {tcp} "
                f"match ip dport {port} 0xffff {flow}"
                for port in sorted(guard.destination_ports)
            ),
        ]

    @override
    def guarded_leaf_command(self, *, netdev: str, params: ImpairmentParams) -> str:
        """Return the idempotent netem leaf on band 2 of a guarded whole tree."""
        band = GUARDED_WHOLE_LEAF_BAND
        return (
            f"tc qdisc replace {dev_arg(netdev)} parent 1:{band:x} "
            f"handle {band:x}0: netem {netem_args(params)}"
        )

    @override
    def link_read_command(self, *, netdev: str) -> str:
        """Return the ``ip -o link show`` command, whose line carries the queue length."""
        return f"ip -o link show {dev_arg(netdev)}"

    @override
    def scoped_empty_condition(self, *, netdev: str) -> str | None:
        """Return a shell test true when no netem leaf hangs under the root.

        Guards are filters, not leaves, so the leaves are what tells a tree
        with an impairment left from one with only its guard.
        """
        return f'! tc qdisc show {dev_arg(netdev)} | grep -q "{self.own_leaf}"'
