"""otto sends link-impairment commands only to hosts marked ``netem_capable`` (#596).

Every entry point is driven for real over a lab whose unflagged hosts fail the
test on any command, so "sends nothing" is proven, not assumed.
"""

from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from otto.context import OttoContext
from otto.link.check import check_link
from otto.link.manage import (
    impair_link,
    read_link_state,
    read_link_states,
    repair_all,
    repair_link,
)
from otto.link.model import Link, LinkEndpoint, Way
from otto.link.params import ImpairmentParams
from otto.link.placement import (
    BOTH_DIRECTIONS,
    FlowDirection,
    Placement,
    impairment_refusal,
    is_netem_capable,
    not_netem_capable,
)
from otto.link.resolve import lab_placements
from tests._fixtures.fleet import DoubleLab
from tests.conftest import active_context

from ._receive_model import ReceiveHost
from .test_manage_impair import TEST1_ADDR, TEST2_ADDR, TEST3_ADDR, FakeHost


@dataclass
class SilentHost:
    """A host otto must never contact: every command fails the test."""

    id: str
    ip: str
    netem_capable: bool = False
    impairer: str = "netem"
    has_bash: bool = True
    source_lab: str = ""
    contacted: list[str] = field(default_factory=list)

    def _refuse(self, cmd: str) -> None:
        self.contacted.append(cmd)
        raise AssertionError(f"otto sent {cmd!r} to {self.id!r}, which is not netem_capable")

    async def exec(self, cmd: str, *_: object, **__: object) -> object:
        self._refuse(cmd)

    async def run(self, cmd: str, *_: object, **__: object) -> object:
        self._refuse(cmd)

    async def close(self) -> None:
        return None


LINK = Link(
    a=LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.201.11"),
    b=LinkEndpoint(host="test2", interface="eth1.200", ip="10.10.202.12"),
    name="edge",
)
INPATH = Link(a=LINK.a, b=LINK.b, name="dataplane", impair="test3")

SENTENCE_TEST1 = (
    "host 'test1' is not marked netem_capable; "
    "add \"netem_capable\": true to its entry in lab 'bed'"
)
SENTENCE_TEST2 = SENTENCE_TEST1.replace("test1", "test2")
SENTENCE_TEST3 = SENTENCE_TEST1.replace("test1", "test3")


def _silent(host_id: str) -> SilentHost:
    return SilentHost(id=host_id, ip=f"10.10.200.{host_id[-1]}")


def _flagged(host_id: str) -> FakeHost:
    addr = {"test1": TEST1_ADDR, "test2": TEST2_ADDR, "test3": TEST3_ADDR}[host_id]
    return FakeHost(id=host_id, ip=f"10.10.200.1{host_id[-1]}", addr_text=addr)


def _lab(*hosts, links=(LINK,)) -> DoubleLab:
    return DoubleLab(hosts={h.id: h for h in hosts}, links=list(links))


def _unflagged_lab(links=(LINK, INPATH)):
    hosts = [_silent(h) for h in ("test1", "test2", "test3")]
    return _lab(*hosts, links=links), hosts


def _nothing_sent(hosts) -> None:
    assert [(h.id, h.contacted) for h in hosts if h.contacted] == []


# --- the predicate and the sentence -------------------------------------------


def test_the_predicate_reads_the_field_and_nothing_else():
    assert is_netem_capable(SimpleNamespace(netem_capable=True))
    assert not is_netem_capable(SimpleNamespace(netem_capable=False))
    assert not is_netem_capable(SimpleNamespace())
    assert not is_netem_capable(SimpleNamespace(netem_capable="yes"))


def test_the_sentence_names_the_host_s_own_lab_then_the_given_one_then_python():
    lab = SimpleNamespace(name="given")
    attributed = SimpleNamespace(id="h", source_lab="own")
    assert not_netem_capable(attributed, lab=lab) == (
        "host 'h' is not marked netem_capable; "
        "add \"netem_capable\": true to its entry in lab 'own'"
    )
    bare = SimpleNamespace(id="h", source_lab="")
    assert not_netem_capable(bare, lab=lab).endswith("in lab 'given'")
    assert not_netem_capable(bare, lab=SimpleNamespace(name="")) == (
        "host 'h' is not marked netem_capable; pass netem_capable=True when building it"
    )


# --- explicit verbs on a link with no flagged host -----------------------------


@pytest.mark.asyncio
async def test_impair_is_refused_with_the_sentence_and_sends_nothing():
    lab, hosts = _unflagged_lab()
    with pytest.raises(ValueError, match="not marked netem_capable") as refused:
        await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
    assert str(refused.value) == SENTENCE_TEST1
    _nothing_sent(hosts)


@pytest.mark.asyncio
async def test_repair_is_refused_with_the_sentence_never_nothing_to_clear():
    lab, hosts = _unflagged_lab()
    with pytest.raises(ValueError, match="^" + SENTENCE_TEST1.replace("'", ".") + "$"):
        await repair_link(lab, ident="edge")
    _nothing_sent(hosts)


@pytest.mark.asyncio
async def test_read_link_state_reports_the_sentence_and_sends_nothing():
    lab, hosts = _unflagged_lab()
    state = await read_link_state(lab, LINK)
    assert not state.impairable
    assert state.refusal == SENTENCE_TEST1
    _nothing_sent(hosts)


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["impair", "repair"])
async def test_the_dry_run_plans_refuse_with_the_sentence(verb):
    lab, hosts = _unflagged_lab()
    call = (
        impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
        if verb == "impair"
        else repair_link(lab, ident="edge")
    )
    with (
        active_context(dry_run=True),
        pytest.raises(ValueError, match="not marked netem_capable") as refused,
    ):
        await call
    assert str(refused.value) == SENTENCE_TEST1
    _nothing_sent(hosts)


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [False, True])
async def test_check_reports_the_sentence_and_sends_nothing(live):
    lab, hosts = _unflagged_lab()
    report = await check_link(lab=lab, ident="edge", live=live)
    assert report.refusal == SENTENCE_TEST1
    assert report.hosts == []
    _nothing_sent(hosts)


def test_lab_placements_and_impairment_refusal_give_one_answer():
    lab, _ = _unflagged_lab()
    assert impairment_refusal(lab=lab, link=LINK) == SENTENCE_TEST1
    with pytest.raises(ValueError, match="not marked netem_capable") as refused:
        lab_placements(lab, LINK, BOTH_DIRECTIONS)
    assert str(refused.value) == SENTENCE_TEST1


# --- one flagged end -------------------------------------------------------------


SENT = Placement("test1", "eth1.100", FlowDirection.A_TO_B)
RECEIVED = Placement("test1", "eth1.100", FlowDirection.B_TO_A, way=Way.IN)


def _half_lab():
    test1 = ReceiveHost(id="test1", ip="10.10.200.11", addr_text=TEST1_ADDR)
    test2 = _silent("test2")
    return _lab(test1, test2), test1, test2


@pytest.mark.asyncio
async def test_from_the_flagged_end_is_accepted_and_only_it_is_contacted():
    lab, test1, test2 = _half_lab()
    report = await impair_link(
        lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
    )
    assert [p.placement for p in report.applied] == [SENT]
    assert test1.rx.clean
    _nothing_sent([test2])


@pytest.mark.asyncio
async def test_both_directions_are_impaired_on_the_flagged_end():
    lab, test1, test2 = _half_lab()
    report = await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
    assert [p.placement for p in report.applied] == [SENT, RECEIVED]
    assert test1.rx.hooks == {"eth1.100": ["ottoifb2"]}
    repaired = await repair_link(lab, ident="edge")
    assert repaired.cleared == [SENT, RECEIVED]
    assert test1.rx.clean
    _nothing_sent([test2])


@pytest.mark.asyncio
async def test_from_the_unflagged_end_is_what_the_flagged_one_receives():
    lab, test1, test2 = _half_lab()
    report = await impair_link(
        lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test2"
    )
    assert [p.placement for p in report.applied] == [RECEIVED]
    assert test1.qdisc == ""
    _nothing_sent([test2])


def test_every_verb_places_a_half_flagged_link_the_same_way():
    lab, _test1, _test2 = _half_lab()
    for clearing in (False, True):
        placed = lab_placements(lab, LINK, BOTH_DIRECTIONS, clearing=clearing)
        assert placed == [SENT, RECEIVED]
    assert impairment_refusal(lab=lab, link=LINK) is None


# --- in-path ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_in_path_needs_the_flag_on_its_middlebox_only():
    test3 = _flagged("test3")
    test3.qdisc_texts = ["", "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n"]
    ends = [_silent("test1"), _silent("test2")]
    lab = _lab(*ends, test3, links=[INPATH])
    report = await impair_link(lab, ident="dataplane", params=ImpairmentParams(delay_ms=50.0))
    assert {p.placement.host_id for p in report.applied} == {"test3"}
    _nothing_sent(ends)


@pytest.mark.asyncio
async def test_an_unflagged_middlebox_is_refused_before_its_address_table_is_read():
    ends = [_flagged("test1"), _flagged("test2")]
    test3 = _silent("test3")
    lab = _lab(*ends, test3, links=[INPATH])
    with pytest.raises(ValueError, match="not marked netem_capable") as refused:
        await impair_link(lab, ident="dataplane", params=ImpairmentParams(delay_ms=50.0))
    assert str(refused.value) == SENTENCE_TEST3
    with pytest.raises(ValueError, match="test3"):
        await repair_link(lab, ident="dataplane")
    state = await read_link_state(lab, INPATH)
    assert state.refusal == SENTENCE_TEST3
    report = await check_link(lab=lab, ident="dataplane")
    assert report.refusal == SENTENCE_TEST3
    _nothing_sent([test3])
    assert [h.commands for h in ends] == [[], []]


# --- the live check commands both endpoints (plan amendment A1) -------------------


@pytest.mark.asyncio
async def test_a_live_check_with_a_flagged_middlebox_and_unflagged_ends_is_refused():
    ends = [_silent("test1"), _silent("test2")]
    test3 = _flagged("test3")
    lab = _lab(*ends, test3, links=[INPATH])
    report = await check_link(lab=lab, ident="dataplane", live=True)
    assert report.refusal == SENTENCE_TEST1
    assert test3.commands == []
    _nothing_sent(ends)


@pytest.mark.asyncio
async def test_a_live_check_from_the_flagged_end_of_a_mixed_link_is_refused():
    lab, test1, test2 = _half_lab()
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    assert report.refusal == SENTENCE_TEST2
    assert test1.commands == []
    _nothing_sent([test2])


# --- sweeps --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_repair_all_on_a_lab_with_no_flagged_host_contacts_nothing_and_declines_nothing():
    lab, hosts = _unflagged_lab()
    report = await repair_all(lab=lab)
    assert (report.repaired, report.skipped, report.failures, report.out_of_scope) == (
        [],
        [],
        [],
        [],
    )
    _nothing_sent(hosts)


@pytest.mark.asyncio
async def test_read_link_states_rows_carry_the_sentence_as_the_reason():
    lab, hosts = _unflagged_lab()
    states = await read_link_states(lab)
    assert [(s.link.id, s.impairable, s.refusal) for s in states] == [
        (LINK.id, False, SENTENCE_TEST1),
        (INPATH.id, False, SENTENCE_TEST3),
    ]
    _nothing_sent(hosts)


@pytest.mark.asyncio
async def test_a_mixed_lab_s_sweeps_contact_flagged_hosts_only():
    _half, test1, test2 = _half_lab()
    test3 = _silent("test3")
    lab = _lab(test1, test2, test3, links=[LINK, INPATH])
    report = await repair_all(lab=lab)
    assert report.skipped == []
    assert report.failures == []
    assert test1.commands
    await read_link_states(lab)
    _nothing_sent([test2, test3])


def _ctx(monkeypatch, lab) -> OttoContext:
    monkeypatch.setattr(
        OttoContext, "unscoped", property(lambda _ctx: SimpleNamespace(lab=lab)), raising=False
    )
    return OttoContext(lab=lab)


@pytest.mark.asyncio
async def test_cleanup_s_reset_on_a_lab_with_no_flagged_host_succeeds_unasked(monkeypatch):
    from otto.project.orchestrator import _reset_impairments
    from otto.result import Status

    lab, hosts = _unflagged_lab()
    result = await _reset_impairments(_ctx(monkeypatch, lab))
    assert result.status is Status.Success, result.msg
    _nothing_sent(hosts)


@pytest.mark.asyncio
async def test_status_lists_no_impairment_row_for_an_unflagged_lab(monkeypatch):
    from otto.project.orchestrator import _impairment_items

    lab, hosts = _unflagged_lab()
    assert await _impairment_items(_ctx(monkeypatch, lab)) == []
    _nothing_sent(hosts)


# --- precedence: local machine, then "not loaded", then the flag -------------------


def test_the_local_machine_refusal_comes_before_the_flag():
    local = Link(a=LinkEndpoint(host="local", interface="eth0"), b=LINK.b, name="mine")
    lab = _lab(_silent("local"), _silent("test2"), links=[local])
    assert "otto's own path to the bed" in (impairment_refusal(lab=lab, link=local) or "")
    with pytest.raises(ValueError, match="local host as an endpoint"):
        lab_placements(lab, local, BOTH_DIRECTIONS)


@pytest.mark.asyncio
async def test_an_end_the_lab_does_not_hold_is_named_before_the_other_end_s_flag():
    test2 = _silent("test2")
    lab = _lab(test2)
    with pytest.raises(ValueError, match="does not contain"):
        await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
    with pytest.raises(ValueError, match="not in the loaded lab"):
        lab_placements(lab, LINK, BOTH_DIRECTIONS)
    assert impairment_refusal(lab=lab, link=LINK) is None
    state = await read_link_state(lab, LINK)
    assert "not in the loaded lab" in (state.refusal or "")
    _nothing_sent([test2])


# --- review follow-ups ------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_missing_end_does_not_let_the_other_unflagged_end_through_a_live_check():
    """In-path: flagged middlebox, end a loaded and unflagged, end b missing."""
    test1, test3 = _silent("test1"), _flagged("test3")
    lab = _lab(test1, test3, links=[INPATH])
    report = await check_link(lab=lab, ident="dataplane", live=True)
    assert report.refusal == SENTENCE_TEST1
    assert test3.commands == []
    _nothing_sent([test1])


@pytest.mark.asyncio
async def test_a_live_check_on_an_endpoint_link_with_a_missing_end_is_refused():
    test1 = _silent("test1")
    lab = _lab(test1)
    report = await check_link(lab=lab, ident="edge", live=True)
    assert report.refusal == SENTENCE_TEST1
    _nothing_sent([test1])


@pytest.mark.asyncio
async def test_check_and_check_live_word_the_flag_refusal_the_same_and_add_no_hint():
    lab, hosts = _unflagged_lab()
    plain = await check_link(lab=lab, ident="edge")
    live = await check_link(lab=lab, ident="edge", live=True)
    assert (plain.refusal, plain.refusal_hint) == (SENTENCE_TEST1, None)
    assert (live.refusal, live.refusal_hint) == (SENTENCE_TEST1, None)
    _nothing_sent(hosts)


def test_has_no_flagged_host_leaves_a_link_it_cannot_resolve_to_the_sweep():
    from otto.link.resolve import has_no_flagged_host

    assert has_no_flagged_host(_unflagged_lab()[0], LINK) is True
    assert has_no_flagged_host(_lab(_silent("test2")), LINK) is False
    assert has_no_flagged_host(_half_lab()[0], LINK) is False


@pytest.mark.asyncio
async def test_cleanup_names_a_decline_on_the_flagged_end_of_a_half_flagged_link(monkeypatch):
    """The sweep acted on test1, so a foreign root qdisc there is a decline cleanup names."""
    from otto.project.orchestrator import _reset_impairments
    from otto.result import Status

    lab, test1, test2 = _half_lab()
    test1.qdisc = "qdisc tbf 8001: root refcnt 2 rate 1Mbit burst 1600b lat 10ms\n"
    result = await _reset_impairments(_ctx(monkeypatch, lab))
    assert result.status is Status.Skipped, result.msg
    assert LINK.id in result.msg
    _nothing_sent([test2])


# --- a half-named link: the sweep acts on its named end (#1569) --------------------

HALF_NAMED = Link(a=LINK.a, b=LinkEndpoint(host="test2", ip="10.10.202.12"), name="edge")
UNNAMED = Link(
    a=LinkEndpoint(host="test1", ip="10.10.201.11"),
    b=LinkEndpoint(host="test2", ip="10.10.202.12"),
    name="edge",
)


def test_clears_no_site_asks_the_clearing_resolution():
    from otto.link.resolve import clears_no_site

    flagged = _lab(_flagged("test1"), _flagged("test2"))
    assert clears_no_site(flagged, LINK) is False
    assert clears_no_site(flagged, HALF_NAMED) is False
    # Its ends are placed by route, so it has a site to clear.
    assert clears_no_site(flagged, UNNAMED) is False
    assert clears_no_site(_unflagged_lab()[0], LINK) is True
    assert clears_no_site(_half_lab()[0], LINK) is False


@pytest.mark.asyncio
async def test_cleanup_names_a_foreign_qdisc_on_the_named_end_of_a_half_named_link(monkeypatch):
    """#1569: the sweep clears test1's named end, so declining its foreign root is named."""
    from otto.project.orchestrator import _reset_impairments
    from otto.result import Status

    test1, test2 = _flagged("test1"), _flagged("test2")
    lab = _lab(test1, test2, links=[HALF_NAMED])
    test1.qdisc_texts = ["qdisc tbf 8001: root refcnt 2 rate 1Mbit burst 1600b lat 10ms\n"]
    report = await repair_all(lab=lab)
    assert [s for s in report.skipped if s.startswith(f"{HALF_NAMED.id}: ")], report
    result = await _reset_impairments(_ctx(monkeypatch, lab))
    assert result.status is Status.Skipped, result.msg
    assert HALF_NAMED.id in result.msg
    # test2's end names no interface: each sweep asks its route, and every
    # flagged host for the devices and the trees otto made, and nothing more.
    assert set(test2.commands) == {
        "ip route get 10.10.201.11",
        "ip -o link show",
        "tc qdisc show",
    }


@pytest.mark.asyncio
async def test_cleanup_fails_a_link_whose_unnamed_ends_have_no_route(monkeypatch):
    """Each end of an unnamed link is placed by route; one no route places is not repaired."""
    from otto.project.orchestrator import _reset_impairments
    from otto.result import Status

    test1, test2 = _flagged("test1"), _flagged("test2")
    lab = _lab(test1, test2, links=[UNNAMED])
    result = await _reset_impairments(_ctx(monkeypatch, lab))
    assert result.status is Status.Failed, result.msg
    assert "declare interfaces on 'test1'" in result.msg
    assert (test1.commands, test2.commands) == (
        ["ip route get 10.10.202.12", "ip -o link show", "tc qdisc show"],
        ["ip route get 10.10.201.11", "ip -o link show", "tc qdisc show"],
    )
