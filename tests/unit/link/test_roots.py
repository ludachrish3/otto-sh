"""What is at the root of a device, and whether otto may write to it now."""

import itertools
import re
from pathlib import Path
from typing import ClassVar

import pytest

from otto.link.commands import site_commands
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, LinkImpairer, ScopedState, Selector
from otto.link.roots import Ownership, RootKind, Write, may_write, root_kind

from ._tc_render import GUARDED_ROOT_LINE, ROOT_LINE, apply_tc, filter_show_text
from .test_netem import _ALTERED, _altered
from .test_sitecore_guard import _Plain

imp = NetEmImpairer()
DEV = "eth1"
D50 = ImpairmentParams(delay_ms=50.0)
L5 = ImpairmentParams(loss_pct=5.0)
PORT = Selector(port=5201, proto="tcp")
RANGE = Selector(port=5200, end=5202, proto="tcp", side="dst")
SIBLING = Selector(port=53, proto="udp")
SSH = Guard(source_ports=frozenset({22}))
WIDER = Guard(source_ports=frozenset({22}), destination_ports=frozenset({2222}))
MARKED = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
UNMARKED = MARKED.replace("6f74:", "8001:")
FOREIGN = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"
CHILD = "qdisc fq_codel 8002: parent 6f74:1 limit 10240p flows 1024 quantum 1514\n"
HOOK = "qdisc ingress ffff: parent ffff:fff1 ---------------- \n"
LEAF_4 = "qdisc netem 40: parent 1:4 limit 1000 delay 50ms\n"

K, L, M = RootKind, Ownership.LINK, Ownership.MARK
STATES = ("not begun", "begun")
PLACES = ("an interface", "otto's device in use", "otto's device, detached")

# For each kind and write: who may do it, as a table of the three places by the two states.
# `L` a link, `M` the mark alone, `LM` both, `-` nobody.
TABLE = {
    # kind, write:                an interface   in use        detached
    (K.NONE, Write.PUT): ("LM", "LM", "LM", "LM", "LM", "LM"),
    (K.NONE, Write.REMOVE): ("-", "-", "-", "-", "-", "-"),
    (K.OURS, Write.PUT): ("LM", "LM", "LM", "LM", "LM", "LM"),
    (K.OURS, Write.REMOVE): ("LM", "LM", "LM", "LM", "LM", "LM"),
    (K.EMPTY, Write.PUT): ("LM", "LM", "LM", "LM", "LM", "LM"),
    (K.EMPTY, Write.REMOVE): ("-", "LM", "LM", "LM", "LM", "LM"),
    (K.PARTS, Write.PUT): ("-", "LM", "-", "LM", "LM", "LM"),
    (K.PARTS, Write.REMOVE): ("-", "LM", "-", "LM", "LM", "LM"),
    (K.UNSURE, Write.PUT): ("-", "LM", "-", "LM", "L", "LM"),
    (K.UNSURE, Write.REMOVE): ("-", "LM", "-", "LM", "L", "LM"),
    (K.UNMARKED, Write.PUT): ("L", "L", "-", "-", "-", "-"),
    (K.UNMARKED, Write.REMOVE): ("L", "L", "-", "-", "-", "-"),
    (K.SHARED, Write.PUT): ("L", "L", "L", "L", "L", "L"),
    (K.SHARED, Write.REMOVE): ("L", "L", "L", "L", "L", "L"),
    (K.ALTERED, Write.PUT): ("-", "-", "-", "-", "-", "-"),
    (K.ALTERED, Write.REMOVE): ("-", "-", "-", "-", "-", "-"),
    (K.FOREIGN, Write.PUT): ("-", "-", "-", "-", "-", "-"),
    (K.FOREIGN, Write.REMOVE): ("-", "-", "-", "-", "-", "-"),
}


def test_the_table_has_every_kind_and_write() -> None:
    assert set(TABLE) == set(itertools.product(RootKind, Write))


@pytest.mark.parametrize(("kind", "write"), TABLE, ids=lambda value: value.name)
def test_who_may_write(kind: RootKind, write: Write) -> None:
    said = tuple(
        "".join(
            letter
            for letter, ownership in (("L", L), ("M", M))
            if may_write(
                kind,
                write,
                ownership,
                own_device=place != "an interface",
                detached=place == "otto's device, detached",
                begun=state == "begun",
            )
        )
        or "-"
        for place, state in itertools.product(PLACES, STATES)
    )
    assert said == TABLE[kind, write]


def _kind(qdisc: str, filters: str = "", impairer: LinkImpairer = imp) -> RootKind:
    state = (
        impairer.parse_scoped(qdisc_output=qdisc, filter_output=filters)
        if impairer.supports_selectors
        else _read_alone(impairer, qdisc)
    )
    return root_kind(impairer, qdisc=qdisc, filters=filters, state=state)


def _read_alone(impairer: LinkImpairer, qdisc: str) -> ScopedState:
    params = impairer.parse_read(qdisc)
    return ScopedState.clean() if params is None else ScopedState.whole_link(params=params)


def _entries(selector: Selector, band: int = 4) -> list[str]:
    return imp.scoped_filter_commands(netdev=DEV, band=band, selector=selector)


def _guards(guard: Guard = SSH) -> list[str]:
    return imp.guard_filter_commands(netdev=DEV, guard=guard)


def _entry(*, pref: int, ports: str, band: int) -> str:
    """An entry in the form of otto's, for TCP to *ports*, that no build of otto's sends."""
    return (
        f"tc filter add dev {DEV} parent 1: pref {pref} protocol ip u32 "
        f"match ip protocol 6 0xff match ip dport {ports} flowid 1:{band}"
    )


KINDS = {
    "no qdisc at all": ("", [], K.NONE),
    "the kernel's root": ("qdisc fq_codel 0: root refcnt 2 limit 10240p\n", [], K.NONE),
    "the kernel's root and its own children": (
        (
            "qdisc mq 0: root \nqdisc fq_codel 0: parent :2 limit 10240p\n"
            "qdisc fq_codel 0: parent :1 limit 10240p\n"
        ),
        [],
        K.NONE,
    ),
    "the kernel's root beside a receive hook": (
        "qdisc noqueue 0: root refcnt 2 \n" + HOOK,
        [],
        K.NONE,
    ),
    "somebody's child under the kernel's root": (
        "qdisc mq 0: root \nqdisc fq 8003: parent :1 limit 10000p\n",
        [],
        K.SHARED,
    ),
    "a marked netem": (MARKED, [], K.OURS),
    "a marked netem beside a receive hook": (MARKED + HOOK, [], K.OURS),
    "a marked netem with a child": (MARKED + CHILD, [], K.SHARED),
    "an unmarked netem": (UNMARKED, [], K.UNMARKED),
    "one port": (ROOT_LINE + LEAF_4, _entries(PORT), K.OURS),
    "the empty eleven bands": (ROOT_LINE, [], K.EMPTY),
    "eleven bands and a guard": (ROOT_LINE, _guards(), K.OURS),
    "a guard alone": (GUARDED_ROOT_LINE, _guards(), K.OURS),
    "three bands with nothing": (GUARDED_ROOT_LINE, [], K.PARTS),
    "three bands with half a guard": (GUARDED_ROOT_LINE, _guards()[:7], K.PARTS),
    "a leaf without its filters": (ROOT_LINE + LEAF_4, [], K.PARTS),
    "one slot of a port": (ROOT_LINE + LEAF_4, _entries(Selector(port=5201))[:1], K.PARTS),
    "one filter of a range that reads as a narrower one": (
        ROOT_LINE + LEAF_4,
        _entries(RANGE)[:1],
        K.OURS,
    ),
    "a gap in a range": (
        ROOT_LINE + LEAF_4,
        [e for i, e in enumerate(_entries(Selector(port=5201, end=5206, side="dst"))) if i != 1],
        K.PARTS,
    ),
    "a filter without its leaf": (ROOT_LINE, _entries(PORT), K.PARTS),
    "an entry twice": (ROOT_LINE + LEAF_4, [*_entries(PORT), _entries(PORT)[0]], K.ALTERED),
    "an entry into another band": (ROOT_LINE + LEAF_4, _entries(PORT, 5)[:1], K.PARTS),
    "somebody's port in a band of the kernel's": (
        ROOT_LINE,
        [_entry(pref=220, ports="5201 0xffff", band=2)],
        K.ALTERED,
    ),
    "somebody's port zero": (
        ROOT_LINE + LEAF_4,
        [_entry(pref=40, ports="0 0xffff", band=4)],
        K.ALTERED,
    ),
    "somebody's first ports": (
        ROOT_LINE + LEAF_4,
        [_entry(pref=40, ports="0 0xfff0", band=4)],
        K.ALTERED,
    ),
    "somebody's port of a pref of otto's": (
        ROOT_LINE + LEAF_4,
        [*_entries(PORT), _entries(PORT)[0].replace("flowid 1:4", "flowid 1:2")],
        K.ALTERED,
    ),
    "somebody's prio at 1:": (ROOT_LINE.replace("bands 11", "bands 4"), [], K.ALTERED),
    "another leaf in otto's prio": (
        ROOT_LINE + "qdisc tbf 40: parent 1:4 rate 1Mbit burst 10Kb lat 50ms\n",
        [],
        K.ALTERED,
    ),
    "another root": (FOREIGN, [], K.FOREIGN),
    "a prio elsewhere": (ROOT_LINE.replace("prio 1:", "prio 2:"), [], K.FOREIGN),
}


@pytest.mark.parametrize(("qdisc", "filters", "kind"), KINDS.values(), ids=KINDS)
@pytest.mark.parametrize("modern", [True, False])
def test_root_kind(qdisc: str, filters: list[str], kind: RootKind, modern: bool) -> None:
    assert _kind(qdisc, filter_show_text(filters, modern=modern)) is kind


def test_a_filter_listing_that_lacks_a_table() -> None:
    """Without the lines that name an entry's table, the entries still have to agree on one."""
    text = filter_show_text(_entries(PORT), modern=True)
    bare = "".join(
        line
        for line in text.splitlines(keepends=True)
        if "flowid" in line or line.startswith("  match")
    )
    assert _kind(ROOT_LINE + LEAF_4, bare) is K.OURS
    header = text.splitlines(keepends=True)[0]
    assert "fh" not in header, "the premise"
    assert _kind(ROOT_LINE, header) is K.EMPTY
    assert _kind(ROOT_LINE + LEAF_4, text.replace("key ht 800", "key ht 801")) is K.ALTERED


HOST_SCANS = Path(__file__).parent / "data" / "host_scan"


@pytest.mark.parametrize("userland", ["iproute2-6.1.0", "iproute2-ss170501"])
def test_root_kind_of_a_captured_host(userland: str) -> None:
    alone = re.findall(
        r"(?ms)^\$ tc qdisc show dev (\S+)\n(.*?)^\[rc=0\]\n\$ tc filter[^\n]*\n(.*?)^\[rc=0\]$",
        (HOST_SCANS / f"{userland}.txt").read_text(),
    )
    kinds = {name: _kind(qdisc, filters) for name, qdisc, filters in alone}
    ottos = ["mwhole", "mscoped", "mguarded", "mguard", "mclsact", "mvlan.99", "-mdash"]
    assert [name for name, kind in kinds.items() if kind is K.OURS] == [
        name for name in kinds if name in ottos
    ]
    assert kinds["mempty"] is K.EMPTY
    assert kinds["mprio"] is K.ALTERED


@pytest.mark.parametrize("name", _ALTERED)
def test_each_altered_guarded_tree(name: str) -> None:
    """All of them are foreign to the parser. In two, nothing is there but parts of otto's."""
    tree = _altered(name)
    ottos = {"one ihl missing", "guard missing on guarded whole"}
    assert _kind(tree.qdisc, tree.filters) is (K.PARTS if name in ottos else K.ALTERED)


def _scoped(
    *entries: tuple[Selector, int, ImpairmentParams], guard: Guard | None = None
) -> ScopedState:
    return ScopedState.from_selectors(
        selectors={selector: (band, params) for selector, band, params in entries}, guard=guard
    )


CLEAN = ScopedState.clean()
BUILDS = {
    "a whole link": (CLEAN, ScopedState.whole_link(params=D50)),
    "a port": (CLEAN, _scoped((PORT, 4, D50))),
    "a range beside a port": (
        _scoped((SIBLING, 4, L5)),
        _scoped((SIBLING, 4, L5), (RANGE, 5, D50)),
    ),
    "guarded whole": (CLEAN, ScopedState.whole_link(params=D50, guard=SSH)),
    "a guarded port": (CLEAN, _scoped((PORT, 4, D50), guard=SSH)),
    "a guard onto a live tree": (
        _scoped((SIBLING, 4, L5)),
        _scoped((SIBLING, 4, L5), (PORT, 5, D50), guard=SSH),
    ),
    "a guard that grows": (
        ScopedState.whole_link(params=D50, guard=SSH),
        ScopedState.whole_link(params=L5, guard=WIDER),
    ),
    "a guard in place of a plain whole": (
        ScopedState.whole_link(params=D50),
        ScopedState.whole_link(params=D50, guard=SSH),
    ),
    "one of two ports goes": (
        _scoped((SIBLING, 4, L5), (RANGE, 5, D50)),
        _scoped((SIBLING, 4, L5)),
    ),
}


@pytest.mark.parametrize(("current", "target"), BUILDS.values(), ids=BUILDS)
def test_each_step_of_a_build_is_ottos(current: ScopedState, target: ScopedState) -> None:
    """Wherever a change stops, what is there is something it may take away again."""
    qdisc, filters = "", []
    for command in site_commands(imp, DEV, current=CLEAN, target=current):
        if current.kind != "clean":
            qdisc = apply_tc(qdisc, filters, command)
    seen = []
    for command in site_commands(imp, DEV, current=current, target=target):
        qdisc = apply_tc(qdisc, filters, command)
        seen.append(_kind(qdisc, filter_show_text(filters)))
    assert set(seen) <= {K.OURS, K.EMPTY, K.PARTS}
    assert seen[-1] is K.OURS
    for kind in seen:
        for ownership in Ownership:
            assert may_write(
                kind, Write.REMOVE, ownership, own_device=False, detached=False, begun=True
            )


class _CannotSay(NetEmImpairer):
    """An impairer of a project's own, with marks, that does not tell its parts from others'."""

    def owns_parts(self, *, qdisc_output: str, filter_output: str) -> bool | None:
        return LinkImpairer.owns_parts(self, qdisc_output=qdisc_output, filter_output=filter_output)


class _NoMark(_CannotSay):
    """One that does not say how its roots are recognized either."""

    own_roots: ClassVar[list[str]] = []


def test_an_impairer_that_cannot_say_goes_by_kind_and_handle() -> None:
    theirs = ROOT_LINE.replace("bands 11", "bands 4")
    assert _kind(theirs, impairer=_CannotSay()) is K.UNSURE
    assert _kind(FOREIGN, impairer=_CannotSay()) is K.FOREIGN
    assert _kind(MARKED, impairer=_CannotSay()) is K.OURS


def test_an_impairer_without_a_mark_goes_by_what_it_reads() -> None:
    """A link's change may write over whatever is there, as soon as it has begun."""
    assert _kind(MARKED, impairer=_NoMark()) is K.UNMARKED
    assert _kind(ROOT_LINE, impairer=_NoMark()) is K.UNMARKED
    assert _kind(FOREIGN, impairer=_NoMark()) is K.UNSURE
    assert _kind("", impairer=_NoMark()) is K.NONE
    assert _kind(UNMARKED, impairer=_Plain()) is K.UNMARKED
    assert _kind(FOREIGN, impairer=_Plain()) is K.UNMARKED
    assert _kind("", impairer=_Plain()) is K.NONE


class _PlainWithAMark(_Plain):
    """One read command, and it says what its roots look like."""

    own_roots: ClassVar[list[str]] = ["qdisc netem 6f74: root"]


def test_a_mark_counts_for_an_impairer_with_a_single_read_too() -> None:
    assert _kind(MARKED, impairer=_PlainWithAMark()) is K.OURS
    assert _kind(FOREIGN, impairer=_PlainWithAMark()) is K.FOREIGN
