"""The invariant the two commands share: otto clears everything otto can place.

``impair`` and ``repair`` used to answer different questions about the same
wire, and the gap between the answers was reachable. Two mechanisms caused it:

* the refusals that protected otto's own paths read the LOADED lab, so a
  narrow ``-l`` hid the dependent they exist to protect and reported "safe"
  from an incomplete view; and
* ``repair`` ran those same refusals, even though clearing a qdisc cannot lock
  anyone out, so the rule that protects you from the impairment also
  protected the impairment from you.

Those refusals are now a guard: an interface otto depends on is impaired with
otto's own traffic kept unimpaired. The guard reads the whole lab, ``impair``
still declines a lab scope that cannot see both endpoints, and ``repair``
never asks what to protect.

Composed, they let ``impair --from <the visible end>`` place an impairment that
no ``otto`` command under any single lab scope could then clear. The bed's
BusyBox guest is the shape that found it: one NIC, reached only by hopping
through the host that owns the other end of its wire.

Every test here INJECTS its hostile condition — a lab scope missing a host, a
live qdisc on a hop-transit netdev — rather than inheriting it from a fixture
that happens to have it.
"""

import pytest

from otto.host.remote_host import Dial
from otto.link.manage import describe_out_of_scope, impair_link, repair_all, repair_link
from otto.link.model import Link, LinkEndpoint
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams
from otto.link.sentinel import IMPAIR_PS_COMMAND

from ._tc_render import LabKernelHost
from .test_manage_impair import TEST1_ADDR, FakeHost, FakeLab

# test1 as the bed's hop: its management address on eth1, and the guest's TAP
# on bbeth-1350. The TAP deliberately carries NO management address, so what
# guards it is the guest's path through test1 and not otto's session to test1,
# a distinction test_a_full_scope_guards_hop_transit pins rather than assumes.
TEST1_WITH_TAP = TEST1_ADDR + (
    "9: bbeth-1350    inet 198.51.100.18/30 brd 198.51.100.19 scope global bbeth-1350\\  x\n"
)
GUEST_ADDR = "2: eth0    inet 198.51.100.17/30 brd 198.51.100.19 scope global eth0\\  x\n"

GUEST_LINK = Link(
    a=LinkEndpoint(host="test1", interface="bbeth-1350", ip="198.51.100.18"),
    b=LinkEndpoint(host="bb1350-qemu", interface="eth0", ip="198.51.100.17"),
    name="bb1350-wire",
)

GUEST_DIALS = [
    Dial(dialer=None, host_id="test1", address="10.10.200.11", port=22, kind="ssh"),
    Dial(dialer="test1", host_id="bb1350-qemu", address="198.51.100.17", port=22, kind="ssh"),
]
"""The connections otto makes to reach the guest, as ``RemoteHost.session_dials`` lists them."""


def _kernel_test1(guard: Guard, netdev: str) -> LabKernelHost:
    """test1 as a kernel-model host that routes the guest over its TAP."""
    return LabKernelHost(
        id="test1",
        ip="10.10.200.11",
        addr_text=TEST1_WITH_TAP,
        routes={"198.51.100.17": "bbeth-1350"},
        watch=NetEmImpairer().guard_filter_commands(netdev=netdev, guard=guard),
    )


IMPAIRED = "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n"
"""A live whole-link impairment, as ``tc qdisc show`` renders it."""


def _bed(*, see_the_guest: bool, link: Link = GUEST_LINK):
    """The bed, with the lab scope as the injected variable.

    *see_the_guest* is the whole experiment: the wire, the hosts and the hop
    are identical either way, and only whether ``lab.hosts`` contains the guest
    changes. That is what makes the pair of verdicts attributable to lab scope
    rather than to anything about the link.
    """
    test1 = FakeHost(id="test1", ip="10.10.200.11", addr_text=TEST1_WITH_TAP)
    guest = FakeHost(id="bb1350-qemu", ip="198.51.100.17", addr_text=GUEST_ADDR)
    # The hop is what makes test1's TAP a transit netdev: otto reaches the
    # guest by ssh from test1. Without it nothing on the TAP needs a guard.
    guest.hop = "test1"
    guest.session_dials = lambda: GUEST_DIALS
    hosts = {test1.id: test1}
    if see_the_guest:
        hosts[guest.id] = guest
    return FakeLab(hosts=hosts, links=[link]), test1, guest


class TestImpairRefusesAnIncompleteView:
    """``impair`` declines when the loaded lab cannot see both endpoints."""

    @pytest.mark.asyncio
    async def test_a_lab_that_hides_the_dependent_refuses_instead_of_placing(self) -> None:
        """The side door, shut.

        Under this scope `_hop_dependents(lab, "test1")` returns `[]` —
        the guest is not a loaded host, so the guard cannot see the very
        dependent it protects — and `--from test1` narrows placement to
        the one endpoint that IS loaded. Before, that combination placed the
        impairment.
        """
        lab, test1, _ = _bed(see_the_guest=False)

        with pytest.raises(ValueError, match="does not contain") as excinfo:
            await impair_link(
                lab, ident="bb1350-wire", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )

        assert "bb1350-qemu" in str(excinfo.value), "the refusal must name the host it cannot see"
        # And it refused before touching anything: a refusal that lands after
        # the qdisc does is not a refusal.
        assert not any("tc qdisc" in c for c in test1.commands), test1.commands
        assert test1.sudo_commands == []

    @pytest.mark.asyncio
    async def test_a_full_scope_guards_hop_transit(self) -> None:
        """The discriminator: the new rule must not be what refuses everything.

        Same wire, same `--from`, only the lab scope differs. Here both
        endpoints are loaded, so the lab-scope rule passes and the TAP is
        impaired behind a guard that keeps otto's ssh path to the guest
        unimpaired, decided by a live look at test1. Without this, a rule that
        refused unconditionally would pass the test above for the wrong reason.
        """
        lab, _, _ = _bed(see_the_guest=True)
        guard = Guard(destination_ports=frozenset({22}))
        test1 = _kernel_test1(guard, "bbeth-1350")
        lab.hosts["test1"] = test1

        report = await impair_link(
            lab, ident="bb1350-wire", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )

        imp = NetEmImpairer()
        assert test1.sudo_commands == [
            imp.guarded_root_command(netdev="bbeth-1350", shape="whole"),
            *imp.guard_filter_commands(netdev="bbeth-1350", guard=guard),
            imp.guarded_leaf_command(netdev="bbeth-1350", params=ImpairmentParams(delay_ms=50.0)),
        ]
        assert report.applied[0].exempt == guard.describe()
        # It took a live look to decide that: the lab-scope rule is pure.
        assert "ip -o addr show" in test1.commands
        assert "ip route get 198.51.100.17" in test1.commands

    @pytest.mark.asyncio
    async def test_a_dry_run_previews_the_refusal_rather_than_the_placement(self) -> None:
        """Decided from lab data alone, so it is as true of a preview as of a run.

        A preview that promised a placement the real command refuses would be
        previewing the wrong outcome — which is why the check sits ABOVE the
        dry-run short-circuit with `find_link` and `resolve_directions`.
        """
        from tests.conftest import active_context

        lab, test1, _ = _bed(see_the_guest=False)

        with active_context(dry_run=True), pytest.raises(ValueError, match="does not contain"):
            await impair_link(
                lab, ident="bb1350-wire", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        assert test1.commands == []

    @pytest.mark.asyncio
    async def test_the_local_host_refusal_still_outranks_this_one(self) -> None:
        """Precedence, pinned — this rule must not shadow a better message.

        `load_lab` injects `local` into every real lab, so it is never
        genuinely missing; a lab that omits it must still be told its link
        touches otto's own path to the bed, not that its lab is scoped wrong.
        Ordering the two rules the other way round produces exactly that
        swap, and nothing else in the suite catches it.
        """
        from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID

        local_link = Link(
            a=LinkEndpoint(host=BUILTIN_LOCAL_HOST_ID, interface="eth0", ip="10.0.0.1"),
            b=GUEST_LINK.b,
            name="to-local",
        )
        lab, _, _ = _bed(see_the_guest=True, link=local_link)
        assert BUILTIN_LOCAL_HOST_ID not in lab.hosts, "precondition: the lab omits `local`"

        with pytest.raises(ValueError, match="local host as an endpoint"):
            await impair_link(lab, ident="to-local", params=ImpairmentParams(delay_ms=50.0))


class TestRepairIsNotGatedByTheLockoutRefusals:
    """Clearing cannot lock anyone out, so the refusals do not apply to it."""

    @pytest.mark.asyncio
    async def test_repair_clears_a_placement_hop_transit_refuses_to_create(self) -> None:
        """The headline: the guard stops protecting the impairment from the operator.

        This is not only the side door's cleanup path. The refusals are
        time-of-check while lab data drifts: impair a netdev legitimately
        today, declare a host behind it tomorrow, and that netdev becomes hop
        transit — at which point otto used to refuse to clear its OWN live
        impairment.
        """
        lab, test1, _ = _bed(see_the_guest=True)
        test1.qdisc_texts = [IMPAIRED, ""]  # impaired, then clean on the verify re-read

        report = await repair_link(lab, ident="bb1350-wire")

        assert "tc qdisc del dev bbeth-1350 root" in test1.sudo_commands
        assert [p.netdev for p in report.cleared] == ["bbeth-1350"]
        assert report.unreachable == []

    @pytest.mark.asyncio
    async def test_repair_clears_a_placement_on_the_hosts_own_management_interface(self) -> None:
        """The other refusal, same reasoning.

        eth1 carries test1's management address, so `impair` builds it behind
        a guard. Clearing it can only END a risk to otto's session, so
        `repair` acts without asking what to protect.
        """
        mgmt_wire = Link(
            a=LinkEndpoint(host="test1", interface="eth1", ip="10.10.200.11"),
            b=LinkEndpoint(host="bb1350-qemu", interface="eth0", ip="198.51.100.17"),
            name="mgmt-wire",
        )
        lab, _, guest = _bed(see_the_guest=True, link=mgmt_wire)
        guest.qdisc_texts = [""]

        # Positive control: creating it here builds a guarded tree, which the
        # repair then removes whole.
        guard = Guard(source_ports=frozenset({22}))
        test1 = _kernel_test1(guard, "eth1")
        lab.hosts["test1"] = test1
        created = await impair_link(
            lab, ident="mgmt-wire", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        assert created.applied[0].exempt == guard.describe()
        test1.commands.clear()

        report = await repair_link(lab, ident="mgmt-wire")
        assert "tc qdisc del dev eth1 root" in test1.sudo_commands
        assert [p.netdev for p in report.cleared] == ["eth1"]
        assert test1.qdisc == ""
        assert test1.filters == []
        assert [c for c in test1.commands if c.startswith("ip ")] == ["ip -o link show"]

    @pytest.mark.asyncio
    async def test_a_clearing_call_resolves_no_address_table_at_all(self) -> None:
        """The fetch existed only to feed the two skipped guards.

        Asserted because it is the difference between "the guards are off" and
        "the guards are off but we still pay for and depend on their input" —
        the latter keeps `repair` needing a reachable host merely to decide
        where to look.
        """
        lab, test1, guest = _bed(see_the_guest=True)
        test1.qdisc_texts = [IMPAIRED, ""]
        guest.qdisc_texts = [""]

        await repair_link(lab, ident="bb1350-wire")

        assert "ip -o addr show" not in test1.commands, test1.commands
        assert "ip -o addr show" not in guest.commands, guest.commands


class TestRepairReachesWhatItCan:
    """Best-effort across placements: the unreachable end must not strand the other."""

    @pytest.mark.asyncio
    async def test_the_visible_end_is_cleared_and_the_other_is_reported(self) -> None:
        """Before, `_host` raised on the guest and the whole call died — so the
        test1 placement, which otto could see and clear, was stranded by the
        one it could not."""
        lab, test1, _ = _bed(see_the_guest=False)
        test1.qdisc_texts = [IMPAIRED, ""]

        report = await repair_link(lab, ident="bb1350-wire")

        assert [p.netdev for p in report.cleared] == ["bbeth-1350"]
        assert "tc qdisc del dev bbeth-1350 root" in test1.sudo_commands
        assert len(report.unreachable) == 1
        assert "bb1350-qemu/eth0" in report.unreachable[0]
        assert "not in the loaded lab" in report.unreachable[0]

    @pytest.mark.asyncio
    async def test_an_end_outside_the_lab_scope_is_declined_not_failed(self) -> None:
        """#695: a scope that loads one end of a link cannot own the other.

        The end it can see is cleared; the end outside the loaded lab is named
        as out of scope, not filed as a failure -- status already ignores such
        a link, and a cleanup scoped to `--lab unix` must not fail over it."""
        lab, test1, _ = _bed(see_the_guest=False)
        test1.qdisc_texts = [IMPAIRED, ""]

        sweep = await repair_all(lab=lab)

        assert sweep.failures == [], sweep.failures
        assert len(sweep.out_of_scope) == 1, sweep.out_of_scope
        described = describe_out_of_scope(sweep.out_of_scope[0])
        assert "bb1350-qemu/eth0 is outside the loaded lab" in described
        assert "cleared 1 placement" in described
        assert "tc qdisc del dev bbeth-1350 root" in test1.sudo_commands

    @pytest.mark.asyncio
    async def test_a_bare_far_end_no_longer_strands_the_named_one(self) -> None:
        """The third instance of the same asymmetry.

        `impair --from <the named end>` against a link whose far end names no
        interface is explicitly supported — `impairment_refusal` documents it.
        `repair` resolves both directions, so the bare end (which could never
        hold state) used to abort the clear of the end that did.
        """
        half_named = Link(
            a=LinkEndpoint(host="test1", interface="bbeth-1350", ip="198.51.100.18"),
            b=LinkEndpoint(host="bb1350-qemu"),
            name="half-named",
        )
        lab, test1, _ = _bed(see_the_guest=True, link=half_named)
        test1.qdisc_texts = [IMPAIRED, ""]

        report = await repair_link(lab, ident="half-named")

        assert [p.netdev for p in report.cleared] == ["bbeth-1350"]
        # The bare end's route names no netdev, so it is reported as
        # unresolved: not unreachable, and not silently dropped.
        assert report.unreachable == []
        assert report.unresolved == [
            (
                "'bb1350-qemu' declares no interface and 'ip route get 198.51.100.18' gave no "
                "device there; declare interfaces on 'bb1350-qemu'"
            )
        ]

    @pytest.mark.asyncio
    async def test_a_link_no_route_places_is_not_repaired(self) -> None:
        """Neither end names an interface and neither has an address to route to.

        Each end is placed by route, so the sweep tries both, and both are
        reported unresolved: the link is counted as not repaired rather than
        as a vacuous success."""
        bare = Link(a=LinkEndpoint(host="test1"), b=LinkEndpoint(host="bb1350-qemu"), name="bare")
        lab, test1, _ = _bed(see_the_guest=True, link=bare)

        sweep = await repair_all(lab=lab)

        assert sweep.repaired == []
        assert sweep.skipped == []
        (failure,) = sweep.failures
        assert failure.startswith("bare: 'test1' declares no interface")
        assert test1.sudo_commands == []


# ── compatibility pins ───────────────────────────────────────────────────────
#
# A link whose ends name their interfaces sends the same commands and prints
# the same reports whatever otto does for an end that names none. The strings
# below were captured from this tip before that work began, so a change to
# them is a change to a named-end link's behaviour.


def _golden_run() -> dict[str, object]:
    """Impair, list, repair and dry-run a named-end link through the CLI; return what it did."""
    from unittest.mock import patch

    from otto.cli.link import link_app
    from tests._fixtures.dispatch import DispatchRunner
    from tests.conftest import active_context

    from .test_manage_impair import DELAY_50_TEXT, _bed

    runner = DispatchRunner()
    lab, test1, test2, test3 = _bed()
    test1.qdisc_texts = ["", DELAY_50_TEXT, DELAY_50_TEXT, DELAY_50_TEXT, ""]
    test2.qdisc_texts = ["", DELAY_50_TEXT, DELAY_50_TEXT, DELAY_50_TEXT, ""]
    out: dict[str, object] = {}
    with active_context(lab):
        out["impair"] = runner.invoke(link_app, ["impair", "edge", "--delay", "50"]).output
        with patch("otto.fleet.get_lab", return_value=lab):
            out["list"] = runner.invoke(link_app, ["list"]).output
        out["repair"] = runner.invoke(link_app, ["repair", "edge"]).output
    with active_context(lab, dry_run=True):
        out["impair-dry"] = runner.invoke(link_app, ["impair", "edge", "--delay", "50"]).output
        out["repair-dry"] = runner.invoke(link_app, ["repair", "edge"]).output
    out["test1"] = list(test1.commands)
    out["test2"] = list(test2.commands)
    out["test3"] = list(test3.commands)
    return out


def test_named_end_commands_and_reports_unchanged() -> None:
    """A link with named ends: the commands sent and every report, unchanged at this tip."""
    assert _golden_run() == GOLDEN


def _recorder_bed(link: Link):
    """The usual bed, test1 pinned to a registered legacy impairer that answers ``ip route get``."""
    from typing import ClassVar

    from otto.link.impairer import register_impairer
    from otto.link.params import LinkImpairer
    from otto.result import CommandResult, Status

    from .test_manage_impair import FakeHost
    from .test_manage_impair import _bed as _manage_bed

    class _Recorder(LinkImpairer):
        host_families: ClassVar[frozenset[str]] = frozenset({"unix"})

        def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str:
            return f"FAKE-APPLY {netdev} {params.describe()}"

        def read_command(self, netdev: str) -> str:
            return f"FAKE-READ {netdev}"

        def clear_command(self, netdev: str) -> str:
            return f"FAKE-CLEAR {netdev}"

        def parse_read(self, output: str) -> ImpairmentParams | None:
            return ImpairmentParams(delay_ms=50.0) if "APPLIED" in output else None

    register_impairer("symmetry-recorder", _Recorder, overwrite=True)
    lab, test1, *_ = _manage_bed(link=link)
    test1.impairer = "symmetry-recorder"
    test1.addr_text += "5: eth2    inet 10.10.210.11/24 scope global eth2\\  x\n"
    reads = ["", "APPLIED"]

    def _result(cmd: str) -> CommandResult:
        if cmd.startswith("FAKE-READ"):
            text = reads.pop(0) if len(reads) > 1 else reads[0]
            return CommandResult(status=Status.Success, output=text, command=cmd)
        if cmd == "ip route get 10.10.210.12":
            out = "10.10.210.12 dev eth2 src 10.10.210.11 uid 0\n    cache\n"
            return CommandResult(status=Status.Success, output=out, command=cmd)
        return FakeHost._result(test1, cmd)

    test1._result = _result  # type: ignore[method-assign]
    return lab, test1


@pytest.mark.asyncio
async def test_custom_impairer_and_term_unchanged() -> None:
    """A registered impairer on a host whose term reports no session ends works as before.

    A named end sends exactly the commands it sent before. An unnamed end is
    placed by route with the far end's lab ``ip``, since no host here has
    ``session_ends``.
    """
    from .test_manage_impair import LINK

    lab, test1 = _recorder_bed(LINK)
    assert not hasattr(test1, "session_ends")
    await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1")
    assert test1.sudo_commands == ["FAKE-APPLY eth1.100 delay 50ms"]
    assert test1.commands == [
        "ip -o addr show",
        "ip -o link show",
        IMPAIR_PS_COMMAND,
        "FAKE-READ eth1.100",
        "FAKE-APPLY eth1.100 delay 50ms",
        "FAKE-READ eth1.100",
    ]

    bare = Link(
        a=LinkEndpoint(host="test1", ip="10.10.210.11"),
        b=LinkEndpoint(host="test2", ip="10.10.210.12"),
        name="bare",
    )
    lab, test1 = _recorder_bed(bare)
    report = await impair_link(
        lab, ident="bare", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
    )
    assert [a.placement.describe() for a in report.applied] == ["test1/eth2 (resolved)"]
    assert test1.sudo_commands == ["FAKE-APPLY eth2 delay 50ms"]
    assert test1.commands[0] == "ip route get 10.10.210.12"


GOLDEN: dict[str, object] = {
    "impair": "impaired edge a->b on test1/eth1.100: delay 50ms\n"
    "impaired edge b->a on test2/eth1.200: delay 50ms\n",
    "impair-dry": "dry run edge: no device was contacted — nothing was read and nothing was "
    "changed\n"
    "  would: a->b on test1/eth1.100: tc qdisc replace dev eth1.100 root "
    "handle 6f74: netem delay 50ms\n"
    "  would: b->a on test2/eth1.200: tc qdisc replace dev eth1.200 root "
    "handle 6f74: netem delay 50ms\n"
    "  not checked: what is CURRENTLY applied to the netdev. A real run "
    "merges the given parameters over it per-param, so any command line above "
    "is the one a CLEAN netdev would get and nothing else — re-impairing a "
    "link that already carries an impairment produces a different command\n"
    "  not checked: which traffic each placement must keep unimpaired. On an "
    "interface otto depends on (its own session, or the path to a host behind "
    "this one) a real run builds a guarded tree instead of the command shown: "
    "a prio root whose first band carries otto's login port, ARP, DHCP, ICMP "
    "destination-unreachable and IPv4 packets with options unimpaired, and "
    "the impairment on the band behind it. That, and the refusals it can "
    "bring (an IPv6 session, an unknown port, a lower device of such an "
    "interface, an impairer without a guard, a queue length of 0), are read "
    "off the host\n"
    "  not checked: the netdev's current SHAPE, which carries two more "
    "refusals — a foreign qdisc otto did not create is never touched, and "
    "whole-link and port-scoped impairment never mix on one netdev. Both are "
    "read off the device, so either could turn this call into a refusal\n"
    "  not checked: live expire timers (a real run scans `ps` on each host, "
    "pauses the ones that would clear what this call changes, and discards "
    "them once every change is verified) and the post-apply verify (a real "
    "run re-reads the netdev and fails loudly, putting everything back and "
    "letting those timers run on, if the impairment did not take)\n",
    "list": "edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: delay 50ms  b->a: delay 50ms\n",
    "repair": "repaired edge: cleared test1/eth1.100, test2/eth1.200, timers cancelled 0\n",
    "repair-dry": "dry run edge: no device was contacted — nothing was read and nothing was "
    "changed\n"
    "  would: test1/eth1.100: tc qdisc del dev eth1.100 root (only if the "
    "netdev carries otto impairment)\n"
    "  would: test1/eth1.100: cancel every live expire timer of this interface\n"
    "  would: test2/eth1.200: tc qdisc del dev eth1.200 root (only if the "
    "netdev carries otto impairment)\n"
    "  would: test2/eth1.200: cancel every live expire timer of this interface\n"
    "  not checked: whether any of these placements carries an impairment at "
    "all. A bare repair SKIPS a netdev that is already clean, so the clears "
    "above are conditional and the count a real run reports cannot be known "
    "here\n"
    "  not checked: how many expire timers are live. The count comes from a "
    "`ps` scan on each placement host, so a dry run reporting `timers "
    "cancelled 0` would be claiming a scan it never ran\n"
    "  not checked: the refusals. A netdev that turns out to carry a foreign "
    "qdisc is REFUSED — this repair would fail rather than run, and only a "
    "device read decides that\n",
    "test1": [
        "ip -o addr show",
        "ip -o link show",
        (
            "{ ps -ww -eo pid= -eo etime= -eo args= 2>/dev/null || ps -eo pid= -eo etime= "
            "-eo args= 2>/dev/null || echo @ps-failed; } | \\grep -a -e ' otto-impair:' "
            "-e '^@ps-failed$' || [ $? -eq 1 ] || echo @ps-failed"
        ),
        "tc qdisc show dev eth1.100",
        "tc filter show dev eth1.100 parent 1: 2>/dev/null || true",
        "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms",
        "tc qdisc show dev eth1.100",
        "tc filter show dev eth1.100 parent 1: 2>/dev/null || true",
        "ip -o link show",
        "tc qdisc show dev eth1.100",
        "tc filter show dev eth1.100 parent 1: 2>/dev/null || true",
        "tc qdisc show",
        "ip -o link show",
        (
            "{ ps -ww -eo pid= -eo etime= -eo args= 2>/dev/null || ps -eo pid= -eo etime= "
            "-eo args= 2>/dev/null || echo @ps-failed; } | \\grep -a -e ' otto-impair:' "
            "-e '^@ps-failed$' || [ $? -eq 1 ] || echo @ps-failed"
        ),
        "tc qdisc show dev eth1.100",
        "tc filter show dev eth1.100 parent 1: 2>/dev/null || true",
        "tc qdisc del dev eth1.100 root",
        "tc qdisc show dev eth1.100",
        "tc filter show dev eth1.100 parent 1: 2>/dev/null || true",
    ],
    "test2": [
        "ip -o addr show",
        "ip -o link show",
        (
            "{ ps -ww -eo pid= -eo etime= -eo args= 2>/dev/null || ps -eo pid= -eo etime= "
            "-eo args= 2>/dev/null || echo @ps-failed; } | \\grep -a -e ' otto-impair:' "
            "-e '^@ps-failed$' || [ $? -eq 1 ] || echo @ps-failed"
        ),
        "tc qdisc show dev eth1.200",
        "tc filter show dev eth1.200 parent 1: 2>/dev/null || true",
        "tc qdisc replace dev eth1.200 root handle 6f74: netem delay 50ms",
        "tc qdisc show dev eth1.200",
        "tc filter show dev eth1.200 parent 1: 2>/dev/null || true",
        "ip -o link show",
        "tc qdisc show dev eth1.200",
        "tc filter show dev eth1.200 parent 1: 2>/dev/null || true",
        "tc qdisc show",
        "ip -o link show",
        (
            "{ ps -ww -eo pid= -eo etime= -eo args= 2>/dev/null || ps -eo pid= -eo etime= "
            "-eo args= 2>/dev/null || echo @ps-failed; } | \\grep -a -e ' otto-impair:' "
            "-e '^@ps-failed$' || [ $? -eq 1 ] || echo @ps-failed"
        ),
        "tc qdisc show dev eth1.200",
        "tc filter show dev eth1.200 parent 1: 2>/dev/null || true",
        "tc qdisc del dev eth1.200 root",
        "tc qdisc show dev eth1.200",
        "tc filter show dev eth1.200 parent 1: 2>/dev/null || true",
    ],
    "test3": ["ip -o link show", "tc qdisc show"],
}
