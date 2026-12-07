"""``lab_placements``: the one answer to which placements lab data gives a link."""

import pytest

from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from otto.link import manage
from otto.link.model import Link, LinkEndpoint
from otto.link.placement import BOTH_DIRECTIONS, FlowDirection, Placement
from otto.link.resolve import lab_placements

from .test_manage_impair import _bed

A = LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.201.11")
B = LinkEndpoint(host="test2", interface="eth1.200", ip="10.10.202.12")
A_BARE = LinkEndpoint(host="test1", ip="10.10.201.11")
B_BARE = LinkEndpoint(host="test2", ip="10.10.202.12")

FULL = Link(a=A, b=B)
NEAR = Link(a=A, b=B_BARE)
FAR = Link(a=A_BARE, b=B)
BARE = Link(a=A_BARE, b=B_BARE)
INPATH = Link(a=A, b=B, impair="test3")

LAB = _bed()[0]
"""Every host flagged ``netem_capable``: these tests are about the other rules."""

_NAMED_END = [(NEAR, FlowDirection.A_TO_B), (FAR, FlowDirection.B_TO_A)]


def test_both_named_ends() -> None:
    assert lab_placements(LAB, FULL, BOTH_DIRECTIONS) == [
        Placement(A.host, A.interface, FlowDirection.A_TO_B),
        Placement(B.host, B.interface, FlowDirection.B_TO_A),
    ]


@pytest.mark.parametrize("clearing", [False, True])
def test_an_in_path_link_needs_the_host(clearing: bool) -> None:
    assert lab_placements(LAB, INPATH, BOTH_DIRECTIONS, clearing=clearing) is None


@pytest.mark.parametrize("clearing", [False, True])
def test_a_local_end_is_refused_before_anything_else(clearing: bool) -> None:
    local_end = Link(a=LinkEndpoint(host=BUILTIN_LOCAL_HOST_ID, interface="eth0"), b=B)
    with pytest.raises(ValueError, match="local host as an endpoint"):
        lab_placements(LAB, local_end, BOTH_DIRECTIONS, clearing=clearing)
    local_box = Link(a=A, b=B, impair=BUILTIN_LOCAL_HOST_ID)
    with pytest.raises(ValueError, match="local host as its in-path middlebox"):
        lab_placements(LAB, local_box, BOTH_DIRECTIONS, clearing=clearing)


@pytest.mark.parametrize(("link", "named"), _NAMED_END)
def test_a_bare_end_is_refused_when_impairing(link: Link, named: FlowDirection) -> None:
    with pytest.raises(ValueError, match="has no named interface"):
        lab_placements(LAB, link, BOTH_DIRECTIONS)
    (placement,) = lab_placements(LAB, link, {named}) or []
    assert placement.direction is named
    (other,) = set(BOTH_DIRECTIONS) - {named}
    with pytest.raises(ValueError, match="has no named interface"):
        lab_placements(LAB, link, {other})


@pytest.mark.parametrize(("link", "named"), _NAMED_END)
def test_a_bare_end_is_dropped_when_clearing(link: Link, named: FlowDirection) -> None:
    placements = lab_placements(LAB, link, BOTH_DIRECTIONS, clearing=True)
    assert placements is not None
    assert [p.direction for p in placements] == [named]


def test_no_named_end_is_refused_when_clearing() -> None:
    with pytest.raises(ValueError, match="no endpoint names an interface"):
        lab_placements(LAB, BARE, BOTH_DIRECTIONS, clearing=True)
    with pytest.raises(ValueError, match="has no named interface"):
        lab_placements(LAB, BARE, BOTH_DIRECTIONS)


@pytest.mark.asyncio
async def test_the_callers_keep_their_own_rule() -> None:
    lab, *_ = _bed(NEAR)
    resolved = await manage._resolve_placements(lab, NEAR, BOTH_DIRECTIONS, clearing=True)
    assert resolved.placements == lab_placements(LAB, NEAR, BOTH_DIRECTIONS, clearing=True)
    assert resolved.protection == {}, "a clear asks nothing about protection"
    with pytest.raises(ValueError, match="has no named interface"):
        manage._planned_placements(lab, NEAR, BOTH_DIRECTIONS)
