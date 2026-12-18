"""``lab_placements``: the one answer to which placements lab data gives a link."""

import pytest

from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from otto.link import manage
from otto.link.model import Link, LinkEndpoint
from otto.link.placement import BOTH_DIRECTIONS, EndpointPlan, FlowDirection, Placement
from otto.link.resolve import lab_endpoint_plan, lab_placements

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


@pytest.mark.parametrize("clearing", [False, True])
@pytest.mark.parametrize(("link", "named"), _NAMED_END)
def test_a_bare_end_is_left_to_the_live_half(
    link: Link, named: FlowDirection, clearing: bool
) -> None:
    plan = lab_endpoint_plan(LAB, link, BOTH_DIRECTIONS, clearing=clearing)
    assert plan is not None
    assert [p.direction for p in plan.placements] == [named]
    (other,) = set(BOTH_DIRECTIONS) - {named}
    assert plan.unnamed == [other]


def test_no_named_end_leaves_both_to_the_live_half() -> None:
    plan = lab_endpoint_plan(LAB, BARE, BOTH_DIRECTIONS, clearing=True)
    assert plan == EndpointPlan(placements=[], unnamed=[FlowDirection.A_TO_B, FlowDirection.B_TO_A])
    with pytest.raises(ValueError, match="has no named interface"):
        lab_placements(LAB, BARE, BOTH_DIRECTIONS, clearing=True)
    with pytest.raises(ValueError, match="has no named interface"):
        lab_placements(LAB, BARE, BOTH_DIRECTIONS)


def _declaring(**interfaces: str):
    lab, test1, *_ = _bed(BARE)
    test1.interfaces = interfaces  # type: ignore[attr-defined]
    return lab


def test_a_host_declaring_exactly_one_interface_places_an_unnamed_end_there() -> None:
    """The lab rule comes first: the route is asked only of a host that declares none."""
    lab = _declaring(eth9="10.10.209.11")
    plan = lab_endpoint_plan(lab, BARE, BOTH_DIRECTIONS)
    assert plan == EndpointPlan(
        placements=[Placement("test1", "eth9", FlowDirection.A_TO_B)],
        unnamed=[FlowDirection.B_TO_A],
    )


SEVERAL = (
    "host 'test1': ambiguous interface, specify one of: eth8, eth9; "
    "declare the link with the interface it uses"
)


@pytest.mark.parametrize("clearing", [False, True])
def test_a_host_declaring_several_interfaces_files_the_end_as_refused(clearing: bool) -> None:
    lab = _declaring(eth8="10.10.208.11", eth9="10.10.209.11")
    plan = lab_endpoint_plan(lab, BARE, BOTH_DIRECTIONS, clearing=clearing)
    assert plan == EndpointPlan(
        placements=[], unnamed=[FlowDirection.B_TO_A], refused={FlowDirection.A_TO_B: SEVERAL}
    )
    with pytest.raises(ValueError, match="ambiguous interface"):
        lab_placements(lab, BARE, BOTH_DIRECTIONS)


@pytest.mark.asyncio
async def test_an_impair_refuses_the_end_a_host_with_several_interfaces_cannot_place() -> None:
    lab = _declaring(eth8="10.10.208.11", eth9="10.10.209.11")
    with pytest.raises(ValueError, match="ambiguous interface"):
        await manage._resolve_placements(lab, BARE, frozenset({FlowDirection.A_TO_B}))


@pytest.mark.asyncio
async def test_repair_counts_an_end_with_several_interfaces_as_not_repaired() -> None:
    lab = _declaring(eth8="10.10.208.11", eth9="10.10.209.11")
    lab.hosts["test1"].ip = "10.10.201.11"
    report = await manage.repair_link(lab, ident=BARE.id)
    assert SEVERAL in report.unresolved
    sweep = await manage.repair_all(lab=lab)
    assert sweep.repaired == []
    assert len(sweep.failures) == 1
    assert SEVERAL in sweep.failures[0]
    assert list(sweep.unresolved_hosts) == sweep.failures, (
        "still a failure, and marked as one no host caused"
    )


def _route_lookup_unanswered(host) -> None:
    """Make *host* drop the connection on ``ip route get``: a host that does not answer."""
    answer = host.exec

    async def exec_(cmd: str, timeout: float | None = None, **kw: object):
        if cmd.startswith("ip route get"):
            raise ConnectionError(f"{host.id} is down")
        return await answer(cmd, timeout, **kw)

    host.exec = exec_


@pytest.mark.asyncio
async def test_an_end_whose_host_does_not_answer_keeps_the_link_out_of_unresolved_hosts() -> None:
    """One end otto cannot place, the other end's route lookup failing: a live miss (#1771)."""
    lab = _declaring(eth8="10.10.208.11", eth9="10.10.209.11")
    lab.hosts["test1"].ip = "10.10.201.11"
    _route_lookup_unanswered(lab.hosts["test2"])
    sweep = await manage.repair_all(lab=lab)
    assert len(sweep.failures) == 1
    assert SEVERAL in sweep.failures[0]
    assert sweep.unresolved_hosts == {}


@pytest.mark.asyncio
async def test_a_listing_shows_an_end_with_several_interfaces_as_unknown() -> None:
    lab = _declaring(eth8="10.10.208.11", eth9="10.10.209.11")
    (state,) = await manage.read_link_states(lab)
    assert state.impairable
    assert state.unresolved[FlowDirection.A_TO_B] == SEVERAL
    assert FlowDirection.A_TO_B not in state.by_direction


@pytest.mark.asyncio
async def test_the_callers_keep_their_own_rule() -> None:
    lab, *_ = _bed(FULL)
    resolved = await manage._resolve_placements(lab, FULL, BOTH_DIRECTIONS, clearing=True)
    assert resolved.placements == lab_placements(LAB, FULL, BOTH_DIRECTIONS, clearing=True)
    assert resolved.protection == {}, "a clear asks nothing about protection"
    plan = manage.planned_placements(lab, NEAR, BOTH_DIRECTIONS)
    assert plan is not None
    assert plan.unnamed == [FlowDirection.B_TO_A]
