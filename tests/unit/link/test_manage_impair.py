"""impair_link orchestration against scripted fake hosts (no bed).

The fake dispatches on command text the way the tunnel manage fakes do, and
returns REAL CommandResult/Results objects (global constraint)."""

import asyncio
from dataclasses import dataclass, field

import pytest

from otto.host.remote_host import Dial
from otto.link.hostio import ImpairmentRefusedError
from otto.link.impairer import register_impairer
from otto.link.manage import (
    LinkCommandFailedError,
    LinkNotMeasuredError,
    TimerLaunch,
    _exec,
    find_link,
    impair_link,
    repair_link,
)
from otto.link.model import Link, LinkEndpoint
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, LinkImpairer, Selector
from otto.link.placement import FlowDirection
from otto.link.receive import ALL_QDISCS_COMMAND
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.result import CommandResult, Results, Status
from tests._fixtures.fleet import DoubleLab
from tests._fixtures.ip_link import LINK_LO, links_with
from tests.conftest import active_context

from ._tc_render import LabKernelHost, filter_show_text, render_scoped_tree
from ._timer_host import TimerTable, timer_line

imp = NetEmImpairer()
SSH_GUARD = Guard(source_ports=frozenset({22}))
HOP_GUARD = Guard(destination_ports=frozenset({2222}))

TEST1_ADDR = (
    "3: eth1    inet 10.10.200.11/24 brd 10.10.200.255 scope global eth1\\  x\n"
    "4: eth1.100    inet 10.10.201.11/24 brd 10.10.201.255 scope global eth1.100\\  x\n"
)
TEST2_ADDR = (
    "3: eth1    inet 10.10.200.12/24 brd 10.10.200.255 scope global eth1\\  x\n"
    "4: eth1.200    inet 10.10.202.12/24 brd 10.10.202.255 scope global eth1.200\\  x\n"
)
TEST3_ADDR = (
    "3: eth1    inet 10.10.200.13/24 brd 10.10.200.255 scope global eth1\\  x\n"
    "4: eth1.100    inet 10.10.201.13/24 brd 10.10.201.255 scope global eth1.100\\  x\n"
    "5: eth1.200    inet 10.10.202.13/24 brd 10.10.202.255 scope global eth1.200\\  x\n"
)
DELAY_50_TEXT = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
"""Post-apply ``tc qdisc show`` text matching ``ImpairmentParams(delay_ms=50.0)`` —
staged as the SECOND (post-apply-verify) entry wherever a test applies that
exact params and needs the verify re-read to observe it, mirroring how
``test_merge_reads_current_and_replaces`` stages its own two-entry queue."""


@dataclass
class FakeHost:
    """Self-consistent fake: `ip -o addr` -> addr_text; `tc qdisc show` -> qdisc_text
    (a queue: pop while >1 left, then repeat), and nothing for every interface at
    once, so a scan takes no text from the queue; the commands about expire timers
    -> `timers`, whose processes a launch adds to; every mutation is recorded
    verbatim in `commands` and succeeds unless `fail_on` matches."""

    id: str
    ip: str
    addr_text: str = ""
    qdisc_texts: list[str] = field(default_factory=lambda: [""])
    filter_texts: list[str] = field(default_factory=lambda: [""])
    timers: TimerTable = field(default_factory=TimerTable)
    impairer: str = "netem"
    netem_capable: bool = True
    """The lab entry's flag: every link fixture here is a host otto may impair."""
    current_user: str = "vagrant"
    fail_on: str | None = None
    has_bash: bool = True
    """Defaults True, matching ``UnixHost``: only a lab entry or the ``busybox``
    os_profile declares otherwise, and an expire-timer launch is then refused —
    see ``TestExpireOnAHostWithoutBash``."""

    commands: list[str] = field(default_factory=list)
    sudo_commands: list[str] = field(default_factory=list)

    def _result(self, cmd: str) -> CommandResult:
        if self.fail_on is not None and self.fail_on in cmd:
            return CommandResult(
                status=Status.Failed, output="", command=cmd, msg="scripted failure", retcode=1
            )
        if cmd == "ip -o addr show":
            return CommandResult(status=Status.Success, output=self.addr_text, command=cmd)
        if cmd == "ip -o link show":
            links = links_with(LINK_LO, addresses=self.addr_text)
            return CommandResult(status=Status.Success, output=links, command=cmd)
        if cmd.startswith("tc filter show"):
            text = self.filter_texts.pop(0) if len(self.filter_texts) > 1 else self.filter_texts[0]
            return CommandResult(status=Status.Success, output=text, command=cmd)
        if cmd == ALL_QDISCS_COMMAND:
            return CommandResult(status=Status.Success, output="", command=cmd)
        if cmd.startswith("tc qdisc show"):
            text = self.qdisc_texts.pop(0) if len(self.qdisc_texts) > 1 else self.qdisc_texts[0]
            return CommandResult(status=Status.Success, output=text, command=cmd)
        about_timers = self.timers.answer(cmd)
        if about_timers is not None:
            return about_timers
        return CommandResult(status=Status.Success, output="", command=cmd)

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.commands.append(cmd)
        return await self.timers.play(cmd, lambda: self._result(cmd))

    async def run(self, cmd: str, sudo: bool = False, **_: object) -> Results:
        self.commands.append(cmd)
        if sudo:
            self.sudo_commands.append(cmd)
        return Results.collect(items=[await self.timers.play(cmd, lambda: self._result(cmd))])


FakeLab = DoubleLab


LINK = Link(
    a=LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.201.11"),
    b=LinkEndpoint(host="test2", interface="eth1.200", ip="10.10.202.12"),
    name="edge",
)
INPATH = Link(a=LINK.a, b=LINK.b, name="dataplane", impair="test3")


def _bed(link: Link = LINK, **host_kw) -> tuple[FakeLab, FakeHost, FakeHost, FakeHost]:
    test1 = FakeHost(id="test1", ip="10.10.200.11", addr_text=TEST1_ADDR, **host_kw)
    test2 = FakeHost(id="test2", ip="10.10.200.12", addr_text=TEST2_ADDR)
    test3 = FakeHost(id="test3", ip="10.10.200.13", addr_text=TEST3_ADDR)
    lab = FakeLab(hosts={h.id: h for h in (test1, test2, test3)}, links=[link])
    return lab, test1, test2, test3


def _kernel_bed(
    link: Link,
    host_id: str,
    addr_text: str,
    *,
    ip: str,
    netdev: str = "eth1",
    guard: Guard = SSH_GUARD,
) -> tuple[FakeLab, LabKernelHost]:
    """Return the usual bed with *host_id* replaced by a kernel-model host."""
    lab, *_ = _bed(link=link)
    host = LabKernelHost(
        id=host_id,
        ip=ip,
        addr_text=addr_text,
        watch=imp.guard_filter_commands(netdev=netdev, guard=guard),
    )
    lab.hosts[host_id] = host
    return lab, host


class TestFindLink:
    def test_by_id_and_by_name(self) -> None:
        lab, *_ = _bed()
        assert find_link(lab=lab, ident=LINK.id) is lab.links[0]
        assert find_link(lab=lab, ident="edge") is lab.links[0]

    def test_unknown_lists_known_ids(self) -> None:
        lab, *_ = _bed()
        with pytest.raises(ValueError, match=f"known: {LINK.id}"):
            find_link(lab=lab, ident="nope")


def test_protection_reads_whole_lab(monkeypatch) -> None:
    """The endpoint check and the walk for hosts behind this one read the whole lab.

    A dependent no project targets is still cut off by an impairment on its
    path, and an endpoint out of the run's scope is still in the lab. The
    walk is handed a lab holding ``test1`` alone, which
    ``otto.lab_view.whole_lab`` maps to the whole bed, where ``test3`` is
    reached through ``test1``.
    """
    from otto.link.manage import _ensure_endpoints_are_loaded
    from otto.link.protect import enumerate_legs

    whole, test1, _test2, test3 = _bed()
    test3.session_dials = lambda: [  # type: ignore[attr-defined]
        Dial(dialer=None, host_id="test1", address="10.10.200.11", port=22, kind="ssh"),
        Dial(dialer="test1", host_id="test3", address="10.10.200.13", port=22, kind="ssh"),
    ]
    narrow = FakeLab(hosts={"test1": test1}, links=list(whole.links))
    monkeypatch.setattr("otto.lab_view.whole_lab", lambda lab: whole if lab is narrow else lab)

    _ensure_endpoints_are_loaded(narrow, LINK)  # test2 is in the whole lab: no refusal
    legs = enumerate_legs(narrow, test1, None, lab_ip_on_host=True)
    # test1 answers test3's chain (its listener) and dials test3 (its path to it).
    assert [(leg.kind.value, leg.peer, leg.address, leg.port) for leg in legs[1:]] == [
        ("hop-listener", "test3", "10.10.200.11", 22),
        ("dials-host", "test3", "10.10.200.13", 22),
    ]


class TestEndpointImpair:
    @pytest.mark.asyncio
    async def test_both_directions_apply_on_both_endpoints(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = ["", DELAY_50_TEXT]  # pre-read, then post-apply verify
        test2.qdisc_texts = ["", DELAY_50_TEXT]
        report = await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
        assert [a.placement.host_id for a in report.applied] == ["test1", "test2"]
        assert (
            "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
            in test1.sudo_commands
        )
        assert (
            "tc qdisc replace dev eth1.200 root handle 6f74: netem delay 50ms"
            in test2.sudo_commands
        )

    @pytest.mark.asyncio
    async def test_from_narrows_to_one_direction(self) -> None:
        lab, test1, test2, _ = _bed()
        test2.qdisc_texts = ["", DELAY_50_TEXT]  # pre-read, then post-apply verify
        report = await impair_link(
            lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test2"
        )
        assert [a.placement.direction for a in report.applied] == [FlowDirection.B_TO_A]
        assert not test1.sudo_commands

    @pytest.mark.asyncio
    async def test_from_non_endpoint_rejected(self) -> None:
        lab, *_ = _bed()
        with pytest.raises(ValueError, match="--from 'test3' is not an endpoint"):
            await impair_link(
                lab, ident="edge", params=ImpairmentParams(delay_ms=1.0), from_host="test3"
            )

    @pytest.mark.asyncio
    async def test_merge_reads_current_and_replaces(self) -> None:
        lab, test1, _, _ = _bed()
        applied = "qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n"
        merged = "qdisc netem 8001: root refcnt 2 limit 1000 delay 10ms loss 2%\n"
        test1.qdisc_texts = [applied, merged]  # pre-read, then post-apply verify
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=10.0, loss_pct=2.0),
            from_host="test1",
        )
        assert (
            "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 10ms loss 2%"
            in test1.sudo_commands
        )

    @pytest.mark.asyncio
    async def test_merged_to_empty_clears_instead(self) -> None:
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = ["qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n", ""]
        await impair_link(
            lab, ident="edge", params=ImpairmentParams(delay_ms=0.0), from_host="test1"
        )
        assert "tc qdisc del dev eth1.100 root" in test1.sudo_commands
        assert not any("replace" in c for c in test1.sudo_commands)

    @pytest.mark.asyncio
    async def test_post_apply_verify_mismatch_raises(self) -> None:
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = ["", ""]  # post-apply read shows nothing applied
        with pytest.raises(RuntimeError, match="post-apply verify failed"):
            await impair_link(
                lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )

    @pytest.mark.asyncio
    async def test_verify_passes_when_tc_canonicalizes_rate(self) -> None:
        # We apply `rate 1.5mbit`; tc reads it back canonicalized as `1500Kbit`.
        # Structural `==` would false-fail; verify must compare by meaning.
        lab, test1, _, _ = _bed()
        canonical = "qdisc netem 8001: root refcnt 2 limit 1000 rate 1500Kbit\n"
        test1.qdisc_texts = ["", canonical]  # pre-read clean, post-apply canonical form
        await impair_link(
            lab, ident="edge", params=ImpairmentParams(rate="1.5mbit"), from_host="test1"
        )
        assert (
            "tc qdisc replace dev eth1.100 root handle 6f74: netem rate 1.5mbit"
            in test1.sudo_commands
        )


class TestInpath:
    @pytest.mark.asyncio
    async def test_placements_land_on_middlebox(self) -> None:
        lab, test1, test2, test3 = _bed(link=INPATH)
        # one host, two netdevs, one shared read queue: pre-read/verify per direction
        test3.qdisc_texts = ["", DELAY_50_TEXT, "", DELAY_50_TEXT]
        report = await impair_link(lab, ident="dataplane", params=ImpairmentParams(delay_ms=50.0))
        assert {a.placement.host_id for a in report.applied} == {"test3"}
        assert {a.placement.netdev for a in report.applied} == {"eth1.100", "eth1.200"}
        assert not test1.sudo_commands
        assert not test2.sudo_commands


class TestAHostThatLeavesNoExpiryTimer:
    """Whatever host has the fact, a link that is placed on it takes no expiry."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry run"])
    @pytest.mark.parametrize(("link", "placed"), [(LINK, "test2"), (INPATH, "test3")])
    async def test_an_expiry_is_refused_before_anything_is_sent(
        self, link: Link, placed: str, dry_run: bool
    ) -> None:
        lab, *hosts = _bed(link=link)
        lab.hosts[placed]._leaves_expiry_timers = False
        with (
            active_context(dry_run=dry_run),
            pytest.raises(ImpairmentRefusedError, match=f"refusing an expiry on {placed}: "),
        ):
            await impair_link(lab, ident=link.id, params=ImpairmentParams(delay_ms=1.0), expire=30)
        assert [host.commands for host in hosts] == [[], [], []]

    @pytest.mark.asyncio
    async def test_the_advice_is_the_repair_of_what_was_asked_on_both_ends(self) -> None:
        """Only the link's port, on both of its ends: no repair of a whole host."""
        lab, *hosts = _bed()
        lab.hosts["test2"]._leaves_expiry_timers = False
        with pytest.raises(ImpairmentRefusedError) as refused:
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=50.0),
                expire=30,
                selector=Selector(port=80),
            )
        said = str(refused.value)
        assert said == (
            "refusing an expiry on test2: test2 keeps no expire timer. "
            "Impair the link without an expiry instead, and clear it "
            "with 'otto link repair edge --port 80', which clears it on both of its ends"
        )
        assert "otto host" not in said
        assert [host.commands for host in hosts] == [[], [], []]

    @pytest.mark.asyncio
    async def test_a_host_that_the_link_does_not_change_is_not_asked(self) -> None:
        lab, test1, _test2, test3 = _bed(link=INPATH)
        test1._leaves_expiry_timers = False
        test3.qdisc_texts = ["", DELAY_50_TEXT, "", DELAY_50_TEXT]
        report = await impair_link(
            lab, ident="dataplane", params=ImpairmentParams(delay_ms=50.0), expire=30
        )
        assert {a.placement.host_id for a in report.applied} == {"test3"}

    @pytest.mark.asyncio
    async def test_without_an_expiry_it_is_impaired(self) -> None:
        lab, test1, test2, _test3 = _bed()
        test1._leaves_expiry_timers = test2._leaves_expiry_timers = False
        test1.qdisc_texts = ["", DELAY_50_TEXT]
        test2.qdisc_texts = ["", DELAY_50_TEXT]
        report = await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
        assert {a.placement.host_id for a in report.applied} == {"test1", "test2"}


class TestRefusalsAndSafety:
    @pytest.mark.asyncio
    async def test_local_endpoint_refused_before_any_command(self) -> None:
        from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID

        local_link = Link(
            a=LinkEndpoint(host=BUILTIN_LOCAL_HOST_ID, interface="eth0", ip="10.0.0.1"),
            b=LINK.b,
            name="to-local",
        )
        lab, test1, test2, _ = _bed(link=local_link)
        with pytest.raises(ValueError, match="local host as an endpoint"):
            await impair_link(lab, ident="to-local", params=ImpairmentParams(delay_ms=1.0))
        assert not test1.commands
        assert not test2.commands

    @pytest.mark.asyncio
    async def test_local_impair_middlebox_refused_before_any_command(self) -> None:
        from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID

        mid_link = Link(a=LINK.a, b=LINK.b, name="local-mid", impair=BUILTIN_LOCAL_HOST_ID)
        lab, test1, test2, _ = _bed(link=mid_link)
        # Register a RESOLVABLE local host: without the refusal, impair would
        # actually resolve and run commands on otto's own machine.
        local = FakeHost(id=BUILTIN_LOCAL_HOST_ID, ip="127.0.0.1", addr_text=TEST3_ADDR)
        lab.hosts[BUILTIN_LOCAL_HOST_ID] = local
        with pytest.raises(ValueError, match="local host as its in-path middlebox"):
            await impair_link(lab, ident="local-mid", params=ImpairmentParams(delay_ms=1.0))
        assert not local.commands
        assert not test1.commands
        assert not test2.commands

    @pytest.mark.asyncio
    async def test_mgmt_interface_is_impaired_behind_a_guard(self) -> None:
        """The interface otto logs in through is impaired behind a guard, never unguarded.

        The host applies each command to a model of the kernel and asserts
        after every one that no impaired leaf lacks its guards.
        """
        lab, test1 = _kernel_bed(MGMT_LINK, "test1", TEST1_ADDR, ip="10.10.200.11")
        report = await impair_link(
            lab, ident="mgmt-edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        assert test1.sudo_commands == [
            imp.guarded_root_command(netdev="eth1", shape="whole"),
            *imp.guard_filter_commands(netdev="eth1", guard=SSH_GUARD),
            imp.guarded_leaf_command(netdev="eth1", params=ImpairmentParams(delay_ms=50.0)),
        ]
        [applied] = report.applied
        assert applied.exempt == SSH_GUARD.describe()
        assert applied.exempt[0] == "TCP source port 22"

    @pytest.mark.asyncio
    async def test_hop_transit_is_impaired_with_the_dependents_port_exempt(self) -> None:
        # A fourth host reaches otto only THROUGH test3 (its hop), dialled
        # from test3 at its ssh port 2222 over test3's eth1.200: impairing
        # dataplane in-path on test3 keeps that dial unimpaired.
        lab, test3 = _kernel_bed(
            INPATH, "test3", TEST3_ADDR, ip="10.10.200.13", netdev="eth1.200", guard=HOP_GUARD
        )
        test3.routes = {"10.10.202.77": "eth1.200"}
        beet = FakeHost(id="beet-seed", ip="10.10.202.77")
        beet.session_dials = lambda: [  # type: ignore[attr-defined]
            Dial(dialer=None, host_id="test3", address="10.10.200.13", port=22, kind="ssh"),
            Dial(
                dialer="test3", host_id="beet-seed", address="10.10.202.77", port=2222, kind="ssh"
            ),
        ]
        lab.hosts["beet-seed"] = beet
        report = await impair_link(
            lab, ident="dataplane", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        guard = HOP_GUARD
        [applied] = report.applied
        assert applied.placement.netdev == "eth1.200"
        assert test3.sudo_commands == [
            imp.guarded_root_command(netdev="eth1.200", shape="whole"),
            *imp.guard_filter_commands(netdev="eth1.200", guard=guard),
            imp.guarded_leaf_command(netdev="eth1.200", params=ImpairmentParams(delay_ms=50.0)),
        ]
        assert applied.exempt == guard.describe()
        assert "TCP destination port 2222" in applied.exempt
        assert not beet.commands, "the dependent itself is never contacted"

    @pytest.mark.asyncio
    async def test_hop_transit_transitive_chain_is_guarded(self) -> None:
        # beet -> onion -> test3: test3 dials onion over eth1.200, so that dial
        # is kept unimpaired; the onion -> beet dial never touches test3.
        lab, test3 = _kernel_bed(
            INPATH, "test3", TEST3_ADDR, ip="10.10.200.13", netdev="eth1.200", guard=HOP_GUARD
        )
        test3.routes = {"10.10.99.1": "eth1.200"}
        beet = FakeHost(id="beet-seed", ip="10.10.202.77")
        beet.session_dials = lambda: [  # type: ignore[attr-defined]
            Dial(dialer=None, host_id="test3", address="10.10.200.13", port=22, kind="ssh"),
            Dial(dialer="test3", host_id="onion-seed", address="10.10.99.1", port=2222, kind="ssh"),
            Dial(
                dialer="onion-seed",
                host_id="beet-seed",
                address="10.10.202.77",
                port=22,
                kind="ssh",
            ),
        ]
        lab.hosts["beet-seed"] = beet
        report = await impair_link(
            lab, ident="dataplane", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        guard = HOP_GUARD
        [applied] = report.applied
        assert test3.sudo_commands == [
            imp.guarded_root_command(netdev="eth1.200", shape="whole"),
            *imp.guard_filter_commands(netdev="eth1.200", guard=guard),
            imp.guarded_leaf_command(netdev="eth1.200", params=ImpairmentParams(delay_ms=50.0)),
        ]
        assert applied.exempt == guard.describe()

    @pytest.mark.asyncio
    async def test_a_refused_interface_is_refused_before_any_change(self) -> None:
        """A protection refusal travels to the site core, which raises it before any change.

        It comes before the timer cancel too, so a running ``--expire`` timer
        is left running.
        """
        lab, test1 = _kernel_bed(MGMT_LINK, "test1", TEST1_ADDR, ip="10.10.200.11")
        test1.port = None  # the lab cannot say which port otto logs in on
        with pytest.raises(ValueError, match="otto cannot tell the port of otto's session"):
            await impair_link(
                lab, ident="mgmt-edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        assert not test1.sudo_commands
        assert IMPAIR_PS_COMMAND not in test1.commands, "the refusal came after the timer scan"

    @pytest.mark.asyncio
    async def test_two_guarded_directions_on_one_interface_are_checked_once(self) -> None:
        """Both directions pass the middlebox by one interface, which has one queue length."""
        link = Link(a=MGMT_LINK.a, b=MGMT_LINK.b, name="one-armed", impair="test3")
        lab, test3 = _kernel_bed(link, "test3", TEST3_ADDR, ip="10.10.200.13")
        report = await impair_link(lab, ident="one-armed", params=ImpairmentParams(delay_ms=50.0))
        assert [applied.placement.direction for applied in report.applied] == [
            FlowDirection.A_TO_B,
            FlowDirection.B_TO_A,
        ]
        assert all(applied.exempt == SSH_GUARD.describe() for applied in report.applied)
        assert test3.commands.count("ip -o link show dev eth1") == 1

    @pytest.mark.asyncio
    async def test_rollback_restores_behind_this_calls_guard(self) -> None:
        """A prior impairment on an interface that is now protected is restored guarded.

        test1's eth1 holds a plain whole impairment from before it carried
        otto's session. This call guards it, then fails on test2; the rollback
        rebuilds test1's prior delay behind THIS call's guard, never unguarded.
        """
        lab, test1 = _kernel_bed(MGMT_LINK, "test1", TEST1_ADDR, ip="10.10.200.11")
        test1.qdisc = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 20ms\n"
        test2 = LabKernelHost(
            id="test2",
            ip="10.10.200.12",
            addr_text=TEST2_ADDR,
            watch=imp.guard_filter_commands(netdev="eth1", guard=SSH_GUARD),
            fail_on="netem delay 50ms",
        )
        lab.hosts["test2"] = test2
        with pytest.raises(RuntimeError):
            await impair_link(lab, ident="mgmt-edge", params=ImpairmentParams(delay_ms=50.0))
        assert test1.sudo_commands[-1] == imp.guarded_leaf_command(
            netdev="eth1", params=ImpairmentParams(delay_ms=20.0)
        )
        state = imp.parse_scoped(
            qdisc_output=test1.qdisc, filter_output=filter_show_text(test1.filters)
        )
        assert state.whole == ImpairmentParams(delay_ms=20.0)
        assert state.guard == SSH_GUARD

    @pytest.mark.asyncio
    async def test_protected_traffic_read_once_per_host_netdev(self, monkeypatch) -> None:
        """An impair asks once per host and netdev; a repair and a read never ask."""
        from otto.link import manage
        from otto.link.manage import read_link_states

        asked: list[tuple[str, str]] = []
        real = manage.protected_traffic

        async def counting(lab, host, netdev, **kw):
            asked.append((host.id, netdev))
            return await real(lab, host, netdev, **kw)

        monkeypatch.setattr(manage, "protected_traffic", counting)
        lab, _test1, _test2, test3 = _bed(link=INPATH)
        test3.qdisc_texts = ["", DELAY_50_TEXT, "", DELAY_50_TEXT]
        await impair_link(lab, ident="dataplane", params=ImpairmentParams(delay_ms=50.0))
        assert sorted(asked) == [("test3", "eth1.100"), ("test3", "eth1.200")]
        assert test3.commands.count("ip -o addr show") == 1, "the address table was read twice"

        asked.clear()
        test3.qdisc_texts = [DELAY_50_TEXT]
        await read_link_states(lab)
        test3.qdisc_texts = [DELAY_50_TEXT, "", DELAY_50_TEXT, ""]
        await repair_link(lab, ident="dataplane")
        assert asked == [], "a read or a repair asked what to protect"

    @pytest.mark.asyncio
    async def test_rollback_restores_prior_state_on_partial_failure(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = [
            "qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n",  # prior state
            "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n",  # verify ok
        ]
        test2.fail_on = "tc qdisc replace"  # second placement fails
        with pytest.raises(RuntimeError):
            await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
        # test1 restored to its PRIOR params, not cleared
        assert (
            test1.sudo_commands[-1]
            == "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 20ms"
        )

    @pytest.mark.asyncio
    async def test_verify_mismatch_rolls_back_own_placement(self) -> None:
        # Single placement: apply succeeds, verify mismatches. The just-mutated
        # placement must itself be restored to prior BEFORE the error propagates
        # (its own rollback entry, not only earlier placements').
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = [
            "qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n",  # prior state
            "qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n",  # it did not take
        ]
        with pytest.raises(RuntimeError, match="post-apply verify failed"):
            await impair_link(
                lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        # restored to prior (delay 20ms), not left half-applied at delay 50ms
        assert (
            test1.sudo_commands[-1]
            == "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 20ms"
        )

    @pytest.mark.asyncio
    async def test_unreachable_host_fails_loud_with_host_name(self) -> None:
        lab, test1, _, _ = _bed()

        async def _boom(cmd: str, **_: object) -> CommandResult:
            raise ConnectionError("boom")

        test1.exec = _boom  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="test1"):
            await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=1.0))

    @pytest.mark.asyncio
    async def test_cancellation_mid_impair_still_rolls_back(self) -> None:
        """Ctrl+C between placements (CancelledError) must trigger the same
        no-half-impairments restore an Exception does; the restore itself is
        shielded by lifecycle.compensate. Today `except Exception` misses
        cancellation entirely and leaves the first placement half-impaired."""
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = [
            "qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n",  # prior state
            "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n",  # verify ok
        ]

        second_placement_reached = asyncio.Event()

        def _park(host) -> None:
            """Hang every call on *host* but its ``ip`` reads until the test cancels."""

            async def parked(cmd: str, timeout: "float | None" = None, **kw: object):
                if cmd.startswith("ip "):
                    # The reads that judge which traffic to protect: every
                    # placement's run before the first one changes anything.
                    return host._result(cmd)
                second_placement_reached.set()
                await asyncio.Event().wait()
                raise AssertionError("unreachable")  # parked forever; cancel unwinds

            host.exec = parked  # type: ignore[method-assign]
            host.run = parked  # type: ignore[method-assign]

        _park(test2)

        task = asyncio.ensure_future(
            impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
        )
        await second_placement_reached.wait()  # test1's placement is fully applied by now
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # test1 (the completed first placement) restored to its PRIOR params
        assert (
            test1.sudo_commands[-1]
            == "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 20ms"
        )

    @pytest.mark.asyncio
    async def test_second_cancellation_mid_rollback_restore_does_not_tear_it(self) -> None:
        """One cancel triggers the no-half-impairments rollback; a SECOND
        cancel landing while the restore command is actually in flight must
        not tear it — that is exactly what lifecycle.compensate's shield at
        this call site is for. Without it (bare `await _rollback(...)`), the
        second cancel lands inside `rebuild_tree`'s `root_run` await and
        test1's restore command never reaches the host."""
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = [
            "qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n",  # prior state
            "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n",  # verify ok
        ]

        second_placement_reached = asyncio.Event()
        rollback_restoring = asyncio.Event()

        def _park(host) -> None:
            """Hang every call on *host* but its ``ip`` reads until the test cancels."""

            async def parked(cmd: str, timeout: "float | None" = None, **kw: object):
                if cmd.startswith("ip "):
                    # The reads that judge which traffic to protect: every
                    # placement's run before the first one changes anything.
                    return host._result(cmd)
                second_placement_reached.set()
                await asyncio.Event().wait()
                raise AssertionError("unreachable")  # parked forever; cancel unwinds

            host.exec = parked  # type: ignore[method-assign]
            host.run = parked  # type: ignore[method-assign]

        _park(test2)

        orig_run = test1.run

        async def gated_run(cmd: str, sudo: bool = False, **kw: object):
            if sudo and "delay 20ms" in cmd:
                # The rollback's restore command: rendezvous with the test so
                # it can deliver the second cancel WHILE this await is live.
                rollback_restoring.set()
                await asyncio.sleep(0)
            return await orig_run(cmd, sudo=sudo, **kw)

        test1.run = gated_run  # type: ignore[method-assign]

        task = asyncio.ensure_future(
            impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
        )
        await second_placement_reached.wait()  # test1's placement is fully applied by now
        task.cancel()  # 1st cancel: tears the parked test2 placement, triggers rollback
        await rollback_restoring.wait()
        task.cancel()  # 2nd cancel: lands inside the shielded restore — must be held
        with pytest.raises(asyncio.CancelledError):
            await task
        # the restore still reached test1 despite the second, mid-restore cancel
        assert (
            test1.sudo_commands[-1]
            == "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 20ms"
        )


class TestExpireTimers:
    @pytest.mark.asyncio
    async def test_expire_launches_sentinel_tagged_timer(self) -> None:
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = ["", DELAY_50_TEXT]  # pre-read, then post-apply verify
        await impair_link(
            lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1", expire=30
        )
        # skip the qdisc-mutation command; find the timer launch
        launch = next(c for c in test1.sudo_commands if "otto-impair:" in c)
        assert "otto-impair:v1:" in launch
        assert "eth1.100" in launch
        assert "sleep 30 && q=$(tc qdisc show dev eth1.100 2>&1) && " in launch
        assert "qdisc netem 6f74: root" in launch, "it looks whose root is there"
        assert " && tc qdisc del dev eth1.100 root" in launch
        # Whole conditional wrapped in an outer `bash -c` so the launch string
        # is one opaque word, safe for `_root_run`'s sudo-prefixing to compose
        # with (see otto.host.daemon.launch_command's docstring).
        assert launch.startswith("bash -c 'if command -v systemd-run")

    @pytest.mark.asyncio
    async def test_impair_cancels_stale_timers_first(self) -> None:
        """A timer with nothing left to clear is paused before the read and gone before the change.

        One whose impairment is still there is kept paused until the change
        is verified, and discarded then.
        """
        change = "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
        stop, kill = "kill -STOP -- -4242", "kill -KILL -- -4242"
        for prior, order in (("", [stop, kill, change]), (DELAY_50_TEXT, [stop, change, kill])):
            lab, test1, _, _ = _bed()
            test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
            test1.qdisc_texts = [prior, DELAY_50_TEXT]  # pre-read, then post-apply verify
            await impair_link(
                lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
            assert test1.sudo_commands == order
            assert test1.timers.alive() == []


class TestRegistryRoundtrip:
    """Spec §12: a fake impairer selected via the host pin drives the EXACT
    commands run — registration -> selection -> build -> orchestration."""

    @pytest.mark.asyncio
    async def test_fake_impairer_commands_execute(self) -> None:
        from typing import ClassVar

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

        register_impairer("recorder", _Recorder)
        lab, test1, _, _ = _bed()
        test1.impairer = "recorder"  # the host-level pin, post-resolution

        def _fake_result(cmd: str) -> CommandResult:
            if cmd.startswith("FAKE-READ"):
                texts = test1.qdisc_texts
                text = texts.pop(0) if len(texts) > 1 else texts[0]
                return CommandResult(status=Status.Success, output=text, command=cmd)
            return FakeHost._result(test1, cmd)

        test1._result = _fake_result  # type: ignore[method-assign]
        test1.qdisc_texts = ["", "APPLIED"]
        await impair_link(
            lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        assert "FAKE-APPLY eth1.100 delay 50ms" in test1.sudo_commands
        assert not any(c.startswith("tc ") for c in test1.sudo_commands)  # netem never ran

    @pytest.mark.asyncio
    async def test_host_without_impairer_support_fails_loud(self) -> None:
        lab, test1, _, _ = _bed()
        test1.impairer = ""  # e.g. an embedded host: no impairer attribute/value
        with pytest.raises(ValueError, match="no impairer support"):
            await impair_link(
                lab, ident="edge", params=ImpairmentParams(delay_ms=1.0), from_host="test1"
            )


QDISC_SCOPED_ONE = (
    "qdisc prio 1: root refcnt 2 bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"
    "qdisc netem 40: parent 1:4 limit 1000 delay 200ms\n"
)
FILTER_SCOPED_ONE = (
    "filter parent 1: protocol ip pref 240 u32 fh 800::800 flowid 1:4\n"
    "  match 00060000/00ff0000 at 8\n"
    "  match 00001451/0000ffff at 20\n"
    "filter parent 1: protocol ip pref 1240 u32 fh 801::800 flowid 1:4\n"
    "  match 00060000/00ff0000 at 8\n"
    "  match 14510000/ffff0000 at 20\n"
)
"""One selector, 5201/tcp delay 200ms, band 4 — the canned scoped read."""


class TestExclusivityAndForeign:
    @pytest.mark.asyncio
    async def test_bare_impair_against_scoped_state_is_loud(self) -> None:
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = [QDISC_SCOPED_ONE]
        test1.filter_texts = [FILTER_SCOPED_ONE]
        with pytest.raises(ValueError, match="has port-scoped impairments — repair them first"):
            await impair_link(
                lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        assert not test1.sudo_commands  # refused BEFORE any mutation

    @pytest.mark.asyncio
    async def test_bare_impair_against_foreign_root_refuses(self) -> None:
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = ["qdisc htb 8001: root refcnt 2 r2q 10\n"]
        # ValueError, like every other structural refusal in this module —
        # otto is declining, nothing failed. See repair_all's skip.
        with pytest.raises(ValueError, match="foreign qdisc otto did not create"):
            await impair_link(
                lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        assert not test1.sudo_commands

    @pytest.mark.asyncio
    async def test_exclusivity_error_mid_link_rolls_back_first_placement(self) -> None:
        # test1 clean (applies fine), test2 scoped -> error; test1 restored to clean.
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = ["", DELAY_50_TEXT]
        test2.qdisc_texts = [QDISC_SCOPED_ONE]
        test2.filter_texts = [FILTER_SCOPED_ONE]
        with pytest.raises(ValueError, match="port-scoped impairments"):
            await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
        assert test1.sudo_commands[-1] == "tc qdisc del dev eth1.100 root"
        assert not test2.sudo_commands


QDISC_SCOPED_TWO = (
    "qdisc prio 1: root refcnt 2 bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"
    "qdisc netem 40: parent 1:4 limit 1000 delay 200ms\n"
    "qdisc netem 50: parent 1:5 limit 1000 loss 5%\n"
)
FILTER_SCOPED_TWO = FILTER_SCOPED_ONE + (
    "filter parent 1: protocol ip pref 251 u32 fh 802::800 flowid 1:5\n"
    "  match 00110000/00ff0000 at 8\n"
    "  match 00000035/0000ffff at 20\n"
    "filter parent 1: protocol ip pref 1251 u32 fh 803::800 flowid 1:5\n"
    "  match 00110000/00ff0000 at 8\n"
    "  match 00350000/ffff0000 at 20\n"
)
"""5201/tcp (band 4, delay 200ms) + 53/udp (band 5, loss 5%)."""


class TestScopedImpair:
    @pytest.mark.asyncio
    async def test_first_selector_builds_root_band_filters(self) -> None:
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = ["", QDISC_SCOPED_ONE]
        test1.filter_texts = ["", FILTER_SCOPED_ONE]
        report = await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=200.0),
            from_host="test1",
            selector=Selector(port=5201, proto="tcp"),
        )
        assert report.applied[0].selector == Selector(port=5201, proto="tcp")
        assert test1.sudo_commands == [
            (
                "tc qdisc replace dev eth1.100 root handle 1: prio bands 11 "
                "priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1"
            ),
            "tc qdisc replace dev eth1.100 parent 1:4 handle 40: netem delay 200ms",
            (
                "tc filter add dev eth1.100 parent 1: pref 240 protocol ip u32 "
                "match ip protocol 6 0xff match ip dport 5201 0xffff flowid 1:4"
            ),
            (
                "tc filter add dev eth1.100 parent 1: pref 1240 protocol ip u32 "
                "match ip protocol 6 0xff match ip sport 5201 0xffff flowid 1:4"
            ),
        ]

    @pytest.mark.asyncio
    async def test_second_selector_takes_next_band_no_root_reissue(self) -> None:
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = [QDISC_SCOPED_ONE, QDISC_SCOPED_TWO]
        test1.filter_texts = [FILTER_SCOPED_ONE, FILTER_SCOPED_TWO]
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(loss_pct=5.0),
            from_host="test1",
            selector=Selector(port=53, proto="udp"),
        )
        assert not any("prio bands" in c for c in test1.sudo_commands)
        assert "tc qdisc replace dev eth1.100 parent 1:5 handle 50: netem loss 5%" in (
            test1.sudo_commands
        )

    @pytest.mark.asyncio
    async def test_reimpair_merges_keeps_band_no_new_filters(self) -> None:
        merged_qdisc = QDISC_SCOPED_ONE.replace("delay 200ms", "delay 200ms loss 2%")
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = [QDISC_SCOPED_ONE, merged_qdisc]
        test1.filter_texts = [FILTER_SCOPED_ONE]
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(loss_pct=2.0),
            from_host="test1",
            selector=Selector(port=5201, proto="tcp"),
        )
        assert test1.sudo_commands == [
            "tc qdisc replace dev eth1.100 parent 1:4 handle 40: netem delay 200ms loss 2%"
        ]

    @pytest.mark.asyncio
    async def test_selector_merged_to_empty_clears_that_selector(self) -> None:
        # zeroing the only param of the only selector -> full clear back to pristine
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = [QDISC_SCOPED_ONE, ""]
        test1.filter_texts = [FILTER_SCOPED_ONE, ""]
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=0.0),
            from_host="test1",
            selector=Selector(port=5201, proto="tcp"),
        )
        assert test1.sudo_commands == ["tc qdisc del dev eth1.100 root"]

    @pytest.mark.asyncio
    async def test_scoped_against_whole_link_is_loud(self) -> None:
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = ["qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n"]
        with pytest.raises(ValueError, match="has a whole-link impairment — repair it first"):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=1.0),
                from_host="test1",
                selector=Selector(port=5201),
            )
        assert not test1.sudo_commands

    @pytest.mark.asyncio
    async def test_ninth_selector_hits_the_cap(self) -> None:
        bands = "".join(
            f"qdisc netem {b:x}0: parent 1:{b:x} limit 1000 delay 1ms\n" for b in range(4, 12)
        )
        filters = "".join(
            f"filter parent 1: protocol ip pref {200 + b * 10} u32 fh 800::800 flowid 1:{b:x}\n"
            f"  match 00060000/00ff0000 at 8\n"
            f"  match {5000 + b:08x}/0000ffff at 20\n"
            f"filter parent 1: protocol ip pref {1200 + b * 10} u32 fh 801::800 flowid 1:{b:x}\n"
            f"  match 00060000/00ff0000 at 8\n"
            f"  match {(5000 + b) << 16:08x}/ffff0000 at 20\n"
            for b in range(4, 12)
        )
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = [
            "qdisc prio 1: root refcnt 2 bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n" + bands
        ]
        test1.filter_texts = [filters]
        with pytest.raises(ValueError, match="8 port-scoped impairments"):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=1.0),
                from_host="test1",
                selector=Selector(port=9999, proto="tcp"),
            )
        # The cap error fires inside the mutation attempt, AFTER the rollback
        # entry is registered (same posture as a validate() failure today), so
        # a best-effort restore of the untouched prior mapping may run — but
        # nothing for the rejected selector may ever have been applied.
        assert not any("9999" in c for c in test1.sudo_commands)

    @pytest.mark.asyncio
    async def test_capability_error_names_the_impairer(self) -> None:
        lab, test1, _, _ = _bed()
        register_impairer("plainrec", _make_plain_recorder(), overwrite=True)
        test1.impairer = "plainrec"
        with pytest.raises(ValueError, match="'plainrec' does not support port-scoped"):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=1.0),
                from_host="test1",
                selector=Selector(port=80),
            )

    @pytest.mark.asyncio
    async def test_scoped_verify_mismatch_restores_its_own_prior_mapping(self) -> None:
        # prior: one selector; it is impaired again, and another one is there at the
        # verify -> the rollback writes its own leaf as it was, and nothing else.
        lab, test1, _, _ = _bed()
        asked = QDISC_SCOPED_TWO.replace("delay 200ms", "delay 200ms loss 5%")
        test1.qdisc_texts = [QDISC_SCOPED_ONE, asked, asked, QDISC_SCOPED_TWO]
        test1.filter_texts = [FILTER_SCOPED_ONE, FILTER_SCOPED_TWO]
        with pytest.raises(RuntimeError, match="post-apply verify failed"):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(loss_pct=5.0),
                from_host="test1",
                selector=Selector(port=5201, proto="tcp"),
            )
        leaf = "tc qdisc replace dev eth1.100 parent 1:4 handle 40: netem delay 200ms"
        assert test1.sudo_commands == [f"{leaf} loss 5%", leaf]


def _make_plain_recorder():
    """A minimal legacy impairer class (supports_selectors stays False)."""
    from typing import ClassVar

    class _Plain(LinkImpairer):
        host_families: ClassVar[frozenset[str]] = frozenset({"unix"})

        def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str:
            return f"PLAIN-APPLY {netdev}"

        def read_command(self, netdev: str) -> str:
            return f"PLAIN-READ {netdev}"

        def clear_command(self, netdev: str) -> str:
            return f"PLAIN-CLEAR {netdev}"

        def parse_read(self, output: str) -> ImpairmentParams | None:
            return None

    return _Plain


class TestScopedTimers:
    @pytest.mark.asyncio
    async def test_expire_launches_v2_timer_with_conditional_root_cleanup(self) -> None:
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = ["", QDISC_SCOPED_ONE]
        test1.filter_texts = ["", FILTER_SCOPED_ONE]
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=200.0),
            from_host="test1",
            selector=Selector(port=5201, proto="tcp"),
            expire=30,
        )
        launch = next(c for c in test1.sudo_commands if "otto-impair:" in c)
        # LINK.id may percent-encode in the sentinel; assert the frame + payload
        # tail rather than interpolating the raw id (mirrors the v1 test).
        assert "otto-impair:v3:" in launch
        assert ":eth1.100:5201::tcp:" in launch
        assert "sleep 30 && " in launch
        assert "tc filter del dev eth1.100 parent 1: pref 240 protocol ip u32" in launch
        assert "tc filter del dev eth1.100 parent 1: pref 1240 protocol ip u32" in launch
        assert "tc qdisc del dev eth1.100 parent 1:4 handle 40:" in launch
        assert "parent 1:" in launch.rpartition("handle 40:")[2], "it looks for another leaf"
        assert " && tc qdisc del dev eth1.100 root" in launch
        assert launch.startswith("bash -c 'if command -v systemd-run")

    @pytest.mark.asyncio
    async def test_scoped_impair_cancels_only_its_selectors_v2_timer(self) -> None:
        lab, test1, _, _ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100", Selector(port=5201, proto="tcp")))
        test1.timers.seed(
            timer_line(4243, LINK.id, "eth1.100", Selector(port=53, proto="udp"), band=5)
        )
        merged_qdisc = QDISC_SCOPED_ONE.replace("delay 200ms", "delay 200ms loss 2%")
        test1.qdisc_texts = [QDISC_SCOPED_ONE, merged_qdisc]
        test1.filter_texts = [FILTER_SCOPED_ONE]
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(loss_pct=2.0),
            from_host="test1",
            selector=Selector(port=5201, proto="tcp"),
        )
        assert test1.sudo_commands[0] == "kill -STOP -- -4242"
        assert test1.sudo_commands[-1] == "kill -KILL -- -4242"
        assert not any("4243" in c for c in test1.sudo_commands)

    @pytest.mark.asyncio
    async def test_whole_link_impair_does_not_cancel_v2_timers(self) -> None:
        # a v2 timer for another link's netdev-sharing selector must survive a
        # bare impair (which only owns v1 whole-link timers)
        lab, test1, _, _ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100", Selector(port=5201, proto="tcp")))
        test1.qdisc_texts = ["", DELAY_50_TEXT]
        test1.filter_texts = [""]
        await impair_link(
            lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        assert not any(c.startswith("kill") for c in test1.sudo_commands)

    @pytest.mark.asyncio
    async def test_rollback_scoped_to_own_selector_leaves_sibling_timer_running(self) -> None:
        # sibling 53/udp has a LIVE v2 timer; re-impairing 5201/tcp fails verify
        # -> rollback must cancel/restore only 5201/tcp's own scope, never
        # reaping 53/udp's timer (final-review: rollback used to reap
        # EVERY v1+v2 timer on the netdev via `everything=True`, killing a
        # live sibling selector's expire timer too — leaving that sibling's
        # restored impairment with a dead timer, persisting forever instead
        # of expiring).
        lab, test1, _, _ = _bed()
        test1.timers.seed(
            timer_line(4243, LINK.id, "eth1.100", Selector(port=53, proto="udp"), band=5)
        )
        # prior: both selectors; verify: 5201/tcp is as asked, and the sibling is gone
        asked = QDISC_SCOPED_ONE.replace("delay 200ms", "delay 200ms loss 2%")
        test1.qdisc_texts = [QDISC_SCOPED_TWO, asked, asked, QDISC_SCOPED_ONE]
        test1.filter_texts = [FILTER_SCOPED_TWO, FILTER_SCOPED_ONE]
        with pytest.raises(RuntimeError, match="post-apply verify failed"):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(loss_pct=2.0),
                from_host="test1",
                selector=Selector(port=5201, proto="tcp"),
            )
        # rollback ran: it read the site and wrote its own port alone
        assert "tc qdisc del dev eth1.100 root" not in test1.sudo_commands
        assert (
            "tc qdisc replace dev eth1.100 parent 1:4 handle 40: netem delay 200ms"
            in test1.sudo_commands
        )
        # Somebody else ended the sibling meanwhile, so it is not brought back
        assert not any("netem loss 5%" in c for c in test1.sudo_commands)
        # the sibling's OWN v2 timer (53/udp, pid 4243) survived: rollback was
        # scoped to THIS run's selector (5201/tcp), not "everything"
        assert not any("4243" in c for c in test1.sudo_commands)


class TestTimeoutStillNamesTheHost:
    """A timed-out host command is a loud, host-named RuntimeError (spec §9).

    ``_exec``/``_root_run`` no longer wrap the host call in an external
    ``asyncio.wait_for`` — the host's own ``timeout=`` now enforces the bound
    and reports it back via ``CommandResult.timed_out`` instead of raising.
    These sites must still convert that into the same host-named error."""

    @pytest.mark.asyncio
    async def test_exec_timeout_raises_host_named_runtime_error(self) -> None:
        from otto.link.manage import _exec

        class _Host:
            id = "test1"

            async def exec(self, cmd: str, timeout: float | None = None, log=None) -> CommandResult:
                return CommandResult(
                    status=Status.Error,
                    output=f"Command timed out after {timeout}s",
                    command=cmd,
                    retcode=-1,
                    timed_out=True,
                )

        with pytest.raises(RuntimeError, match=r"test1.*unreachable"):
            await _exec(_Host(), "tc qdisc show")

    @pytest.mark.asyncio
    async def test_root_run_timeout_raises_host_named_runtime_error(self) -> None:
        """``host.run()`` returns a ``Results``, not a bare ``CommandResult`` —
        the fake mirrors that shape so a regression to ``results.timed_out``
        (``Results`` has no such attribute; only entries do) fails loud here
        instead of only at a real timeout in production."""
        from otto.link.hostio import root_run

        class _Host:
            id = "test1"
            current_user = "vagrant"

            async def run(
                self, cmd: str, sudo: bool = False, timeout: float | None = None, log=None
            ) -> Results:
                return Results.collect(
                    items=[
                        CommandResult(
                            status=Status.Error,
                            output=f"Command timed out after {timeout}s",
                            command=cmd,
                            retcode=-1,
                            timed_out=True,
                        )
                    ]
                )

        with pytest.raises(RuntimeError, match=r"test1.*unreachable"):
            await root_run(
                _Host(), "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
            )


class TestExpireOnAHostWithoutBash:
    """`otto.link` is the ONLY product path that reaches a tagged-daemon launch.

    ``otto.host.daemon.refuse_if_launch_wrapper_needs_bash`` is the guard; its
    own contract is pinned in ``tests/unit/host/test_daemon_launch_refusal.py``.
    What this class establishes is the half that file cannot: that the two
    launch sites in ``otto.link.manage`` are REACHABLE with a ``has_bash=False``
    host, so the guard is not decoration. Both tests below arrive at the launch
    only after the host has taken a real qdisc mutation, and they assert that
    mutation ran — a guard hoisted to the top of ``impair_link`` would still
    refuse, but these two would no longer be proving that the sites downstream
    of it exist.

    The ``--dry-run`` planner asks the SAME guard the same question, up front,
    where there is no mutation to roll back —
    ``TestDryRunSurfacesTheExpireRefusalUpFront`` below. That is a second
    caller of the guard and not a second launch: it emits nothing.

    otto's only OTHER caller of ``launch_command`` — the socat launch in
    ``otto.tunnel.manage.add_tunnel`` — is NOT reachable with such a host and
    carries no guard, deliberately: ``resolve_chain`` refuses a
    ``has_bash=False`` host as a chain member, loudly, before the launch plan is
    built. ``tests/unit/tunnel/test_manage_resolve.py``'s
    ``test_busybox_profile_host_rejected_as_chain_member`` pins that through the
    real ``busybox`` profile.

    A host that does declare bash can still reject the launch. That is an
    error of its own, rolled back the same way
    (``test_a_failed_launch_is_an_error_and_is_rolled_back``).
    """

    @pytest.mark.asyncio
    async def test_a_whole_link_expire_is_refused_and_rolled_back(self) -> None:
        from otto.host.errors import UnsupportedOnUserlandError

        lab, test1, _, _ = _bed(has_bash=False)
        test1.qdisc_texts = ["", DELAY_50_TEXT]  # pre-read, then post-apply verify
        with pytest.raises(UnsupportedOnUserlandError) as excinfo:
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=50.0),
                from_host="test1",
                expire=30,
            )
        message = str(excinfo.value)
        assert "daemon-launch" in message
        assert "test1" in message
        assert "--expire" in message, (
            "the refusal has to name the option the operator can drop; the impairment "
            "itself needs no bash"
        )
        assert (
            "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
            in test1.sudo_commands
        ), (
            "the launch site sits AFTER this mutation, so without it the test would not "
            "be reaching the site it claims to reach"
        )
        assert not [c for c in test1.sudo_commands if "exec -a" in c], (
            "the bash-only launch line must never be emitted — this host cannot run it"
        )
        assert test1.sudo_commands[-1] == "tc qdisc del dev eth1.100 root", (
            "no half-impairments: the refusal takes impair_link's rollback path, so the "
            "link is left as it was found (clean, here)"
        )

    @pytest.mark.asyncio
    async def test_a_port_scoped_expire_is_refused_too(self) -> None:
        """The v2 timer is a SECOND launch site on a mutually exclusive branch.

        `--port` launches from the port-scoped path, which the whole-link test
        above never touches; both funnel through `_launch_daemon`, and
        this is what says so.
        """
        from otto.host.errors import UnsupportedOnUserlandError

        lab, test1, _, _ = _bed(has_bash=False)
        test1.qdisc_texts = ["", QDISC_SCOPED_ONE]
        test1.filter_texts = ["", FILTER_SCOPED_ONE]
        with pytest.raises(UnsupportedOnUserlandError, match="daemon-launch"):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=200.0),
                from_host="test1",
                selector=Selector(port=5201, proto="tcp"),
                expire=30,
            )
        assert [c for c in test1.sudo_commands if c.startswith("tc filter add")], (
            "the scoped mutation runs before the launch site, so reaching the site "
            "requires having got past it"
        )
        assert not [c for c in test1.sudo_commands if "exec -a" in c]

    @pytest.mark.asyncio
    async def test_an_impair_without_expire_is_not_refused(self) -> None:
        """Scope, and the expensive mistake is refusing something that works.

        `tc` needs no bash. A guard on `impair_link` rather than on the daemon
        launch would take whole-link impairment away from every BusyBox device,
        which is the one thing this workstream exists to support.
        """
        lab, test1, _, _ = _bed(has_bash=False)
        test1.qdisc_texts = ["", DELAY_50_TEXT]
        report = await impair_link(
            lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        assert [a.placement.host_id for a in report.applied] == ["test1"]
        assert (
            "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
            in test1.sudo_commands
        )

    @pytest.mark.asyncio
    async def test_repair_is_not_refused_either(self) -> None:
        """Repair pauses and kills timers, it never launches one, so it needs no bash.

        It works through `ps` listings and `kill`, neither of which is the
        bash wrapper. Nothing on this path goes near `launch_command`.
        """
        lab, test1, _, _ = _bed(has_bash=False)
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        test1.qdisc_texts = [DELAY_50_TEXT, ""]
        await repair_link(lab, ident="edge")
        assert test1.sudo_commands[-1] == "kill -KILL -- -4242"
        assert test1.timers.alive() == []

    @pytest.mark.asyncio
    async def test_a_failed_launch_is_an_error_and_is_rolled_back(self) -> None:
        """A host that declares bash and still rejects the timer's launch fails the impair.

        Nothing would ever clear that impairment, so it is not left behind.
        """
        lab, test1, _, _ = _bed(fail_on="exec -a")
        # The undo reads it once more, deletes it, and sees it gone.
        test1.qdisc_texts = ["", DELAY_50_TEXT, DELAY_50_TEXT, ""]
        with pytest.raises(LinkCommandFailedError) as failed:
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=50.0),
                from_host="test1",
                expire=30,
            )
        assert str(failed.value) == "the expire timer did not start on test1: scripted failure"
        assert "exec -a" in test1.sudo_commands[-2], "the launch was not attempted"
        assert test1.sudo_commands[-1] == "tc qdisc del dev eth1.100 root"

    @pytest.mark.asyncio
    async def test_a_failed_launch_says_what_the_host_printed(self, monkeypatch) -> None:
        """A command that failed on the host often has output and no message of its own."""
        lab, test1, _, _ = _bed()
        test1.qdisc_texts = ["", DELAY_50_TEXT]

        async def failing(host, sentinel, argv, *, instead):
            printed = "bash: not found"
            return TimerLaunch("", CommandResult(status=Status.Failed, output=printed, retcode=127))

        monkeypatch.setattr("otto.link.manage._launch_daemon", failing)
        with pytest.raises(LinkCommandFailedError, match=r"on test1: bash: not found$"):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=50.0),
                from_host="test1",
                expire=30,
            )

    @pytest.mark.asyncio
    async def test_a_failed_port_scoped_launch_leaves_the_sibling_selector_and_its_timer(
        self,
    ) -> None:
        """The rollback takes the new selector away and leaves its sibling as it was."""
        lab, test1 = _kernel_bed(LINK, "test1", TEST1_ADDR, ip="10.10.200.11", netdev="eth1.100")
        test1.watch = []  # eth1.100 carries nothing otto depends on, so no guard is built
        sibling = Selector(port=53, proto="udp")
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(loss_pct=5.0),
            from_host="test1",
            selector=sibling,
        )
        before = (test1.qdisc, list(test1.filters))
        test1.timers.seed(timer_line(4243, LINK.id, "eth1.100", sibling))
        test1.sudo_commands.clear()
        test1.fail_on = "exec -a"
        with pytest.raises(LinkCommandFailedError, match="timer did not start on test1: scripted"):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=200.0),
                from_host="test1",
                selector=Selector(port=5201, proto="tcp"),
                expire=30,
            )
        launched = [c for c in test1.sudo_commands if "exec -a" in c]
        assert len(launched) == 1, test1.sudo_commands
        assert test1.sudo_commands[-1] != launched[0], "nothing was rolled back"
        assert (test1.qdisc, test1.filters) == before
        assert not any("4243" in c for c in test1.sudo_commands), "the sibling's timer was killed"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("has_bash", [True, False])
    async def test_an_expire_on_a_change_that_clears_starts_no_timer(self, has_bash: bool) -> None:
        """Nothing is left for a timer to clear, so none is started and no bash is needed."""
        lab, test1, _, _ = _bed(has_bash=has_bash)
        test1.qdisc_texts = [DELAY_50_TEXT, ""]
        report = await impair_link(
            lab, ident="edge", params=ImpairmentParams(delay_ms=0.0), from_host="test1", expire=60
        )
        assert [a.params for a in report.applied] == [ImpairmentParams()]
        assert test1.sudo_commands == ["tc qdisc del dev eth1.100 root"]


# ===========================================================================
# --dry-run: a preview built from lab data, never a fabricated measurement
# ===========================================================================


MGMT_LINK = Link(
    a=LinkEndpoint(host="test1", interface="eth1", ip="10.10.200.11"),
    b=LinkEndpoint(host="test2", interface="eth1", ip="10.10.200.12"),
    name="mgmt-edge",
)
"""A link declaring each endpoint's MANAGEMENT interface as its data interface.

``TEST1_ADDR``/``TEST2_ADDR`` put ``10.10.200.11``/``10.10.200.12``, the
hosts' own ``ip``, on ``eth1``, so a real impair of this link builds a guarded
tree that keeps otto's login unimpaired. That is what a dry run cannot work
out, and this link is the bed for proving it says so.
"""


class TestDryRunImpairPlansWithoutContact:
    """`impair --dry-run` previews from lab data and touches nothing.

    The hostile condition is INJECTED, not inherited: every test here installs
    ``active_context(dry_run=True)`` itself, and every one asserts against a
    fake whose ``commands`` list would record any contact. ``is_dry_run()`` is
    ``False`` with no context installed, so a test that forgot the context
    would exercise the real path and fail on the plan being ``None`` rather
    than passing quietly.
    """

    @pytest.mark.asyncio
    async def test_endpoint_mode_names_host_netdev_and_the_exact_command(self) -> None:
        lab, test1, test2, _ = _bed()
        with active_context(dry_run=True):
            report = await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))

        assert report.plan is not None
        assert report.applied == [], (
            "`applied` means 'verified present after the mutation'; a dry run mutated and "
            "verified nothing, so anything here is a fabricated measurement"
        )
        assert test1.commands + test2.commands == [], "a dry run contacted a host"
        assert report.plan.would == [
            (
                "a->b on test1/eth1.100: "
                "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
            ),
            (
                "b->a on test2/eth1.200: "
                "tc qdisc replace dev eth1.200 root handle 6f74: netem delay 50ms"
            ),
        ]

    @pytest.mark.asyncio
    async def test_protected_traffic_is_named_as_unchecked(self) -> None:
        """THE HEADLINE. A dry run must never read as "nothing to protect here".

        Which traffic an interface keeps unimpaired is read off the host: its
        session, addresses and routes. Both halves are asserted on the SAME
        bed: the real run builds a guarded tree, and the dry run shows the
        plain command and says out loud that it could not work the guard out.
        """
        lab, test1 = _kernel_bed(MGMT_LINK, "test1", TEST1_ADDR, ip="10.10.200.11")

        real = await impair_link(
            lab, ident="mgmt-edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        assert real.applied[0].exempt == SSH_GUARD.describe(), (
            "the control: without a bed whose REAL answer is a guard, the dry-run half "
            "below would be asserting about a link that was never at risk"
        )

        test1.commands.clear()
        with active_context(dry_run=True):
            report = await impair_link(
                lab, ident="mgmt-edge", params=ImpairmentParams(delay_ms=50.0)
            )

        assert report.plan is not None
        assert any(
            "which traffic each placement must keep" in line for line in report.plan.unchecked
        ), (
            f"a dry run of an impair on a protected interface said nothing about it: "
            f"{report.plan.unchecked}"
        )
        assert not test1.commands, "the dry run read the host after all"

    @pytest.mark.asyncio
    async def test_in_path_says_placements_are_unresolvable_not_that_none_exist(self) -> None:
        """The in-path story used to be actively wrong, not merely absent.

        `inpath_placements` subnet-matches the middlebox's live table; on the
        EMPTY one a dry run parses out, `_facing_netdev` finds nothing and the
        command died with `'test3' has no interface on 'test2''s
        subnet` — a real sentence about a host it never asked, and test3 does
        have that interface (the control below).
        """
        lab, _, _, test3 = _bed(link=INPATH)
        test3.qdisc_texts = ["", DELAY_50_TEXT, "", DELAY_50_TEXT]
        real = await impair_link(lab, ident="dataplane", params=ImpairmentParams(delay_ms=50.0))
        assert {a.placement.netdev for a in real.applied} == {"eth1.100", "eth1.200"}, (
            "the control: test3 really does face both endpoints, so 'no interface on that "
            "subnet' was never a true statement about this bed"
        )

        test3.commands.clear()
        with active_context(dry_run=True):
            report = await impair_link(
                lab, ident="dataplane", params=ImpairmentParams(delay_ms=50.0)
            )

        assert report.plan is not None
        assert report.plan.would == [], "an in-path placement cannot be named without a device"
        assert "in-path middlebox" in report.plan.unchecked[0]
        assert "no interface on" not in " ".join(report.plan.unchecked), (
            "the dry run repeated the old fabricated finding"
        )
        assert not test3.commands

    @pytest.mark.asyncio
    async def test_an_explicit_zero_plans_a_clear_not_a_zero_valued_netem(self) -> None:
        """`--delay 0` clears that param; the clear only appears after a merge.

        Planning from the params AS GIVEN would render
        `tc qdisc replace ... root handle 6f74: netem delay 0ms`, a command otto never emits.
        """
        lab, *_ = _bed()
        with active_context(dry_run=True):
            report = await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=0.0))

        assert report.plan is not None
        assert report.plan.would == [
            (
                "a->b on test1/eth1.100: tc qdisc del dev eth1.100 root"
                " (only if the netdev carries otto impairment)"
            ),
            (
                "b->a on test2/eth1.200: tc qdisc del dev eth1.200 root"
                " (only if the netdev carries otto impairment)"
            ),
        ]

    @pytest.mark.asyncio
    async def test_a_coupling_that_only_the_merge_can_satisfy_is_reported_not_raised(self) -> None:
        """`--jitter` with no `--delay` may be joining an already-applied delay.

        `ImpairmentParams.validate` documents itself as evaluated AFTER the
        merge for exactly that reason, so a dry run must neither refuse (a real
        run might not) nor render the command anyway — `describe()` drops a
        jitter with no delay, so the line would come out as a truncated
        `tc qdisc replace dev eth1.100 root handle 6f74: netem ` that no run emits.
        """
        lab, *_ = _bed()
        with active_context(dry_run=True):
            report = await impair_link(
                lab, ident="edge", params=ImpairmentParams(jitter_ms=5.0), from_host="test1"
            )

        assert report.plan is not None
        (line,) = report.plan.would
        assert "no command line can be shown" in line
        assert "--jitter requires a delay" in line
        assert "tc qdisc" not in line, f"a truncated netem command was rendered: {line}"

    @pytest.mark.asyncio
    async def test_a_scoped_impair_does_not_render_a_whole_link_command(self) -> None:
        """A `--port` impair never touches the root netem, and its band is live data.

        Falling through to the whole-link branch would print
        `tc qdisc replace ... root handle 6f74: netem delay 50ms` — the command for the
        OTHER kind of impairment, and the one this call is refused for
        colliding with.
        """
        lab, *_ = _bed()
        with active_context(dry_run=True):
            report = await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=50.0),
                from_host="test1",
                selector=Selector(port=5201, proto="tcp"),
            )

        assert report.plan is not None
        assert report.plan.would == ["a->b on test1/eth1.100: 5201/tcp delay 50ms"]
        assert "prio band" in report.plan.unchecked[0]

    @pytest.mark.asyncio
    async def test_a_local_link_is_refused_by_a_dry_run_too(self) -> None:
        """`ensure_not_local_link` needs no device, so the dry run makes the same call.

        A planner that swallowed the pure refusals would be LESS faithful than
        the real command, not safer.
        """
        local_link = Link(
            a=LinkEndpoint(host="local", interface="eth0", ip="10.0.0.1"),
            b=LinkEndpoint(host="test2", interface="eth1.200", ip="10.10.202.12"),
            name="loopback-edge",
        )
        lab, *_rest = _bed(link=local_link)
        with active_context(dry_run=True), pytest.raises(ValueError, match="local host"):
            await impair_link(lab, ident="loopback-edge", params=ImpairmentParams(delay_ms=50.0))

    @pytest.mark.asyncio
    async def test_a_dry_run_never_reaches_the_read_backstop(self) -> None:
        """`impair_link` short-circuits ABOVE `_exec`, so its raise never fires here.

        Asserted because the backstop is real and loud: if the short-circuit
        were removed or moved below `_resolve_placements`, this command would
        report `LinkNotMeasuredError` instead of a plan — honest, and not a
        product.
        """
        lab, *_ = _bed()
        with active_context(dry_run=True):
            report = await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
        assert report.plan is not None

        # The control: the backstop IS armed, on the same lab and the same context.
        with active_context(dry_run=True), pytest.raises(LinkNotMeasuredError, match="no device"):
            await _exec(lab.hosts["test1"], "ip -o addr show")

    @pytest.mark.asyncio
    async def test_the_backstop_is_inert_outside_a_dry_run(self) -> None:
        _lab, test1, _, _ = _bed()
        result = await _exec(test1, "ip -o addr show")
        assert result.output == TEST1_ADDR


class TestDryRunSurfacesTheExpireRefusalUpFront:
    """The `daemon-launch` refusal a real run only reaches AFTER mutating.

    `_launch_daemon` sits below this placement's applied-and-verified qdisc
    mutation, so a real `--expire` against a bash-less host mutates, refuses,
    and rolls back (`TestExpireOnAHostWithoutBash`). It reads a DECLARED
    `has_bash` and needs no device, so a dry run can and does ask first.
    """

    @pytest.mark.asyncio
    async def test_a_bashless_expire_is_refused_before_anything_is_planned(self) -> None:
        from otto.host.errors import UnsupportedOnUserlandError

        lab, test1, _, _ = _bed(has_bash=False)
        with (
            active_context(dry_run=True),
            pytest.raises(UnsupportedOnUserlandError, match="daemon-launch") as excinfo,
        ):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=50.0),
                from_host="test1",
                expire=30,
            )
        assert "--expire" in str(excinfo.value), (
            "the refusal has to name the option the operator can drop"
        )
        assert not test1.commands, "a refusal that costs a round trip is not a dry run"

    @pytest.mark.asyncio
    async def test_the_same_dry_run_without_expire_is_not_refused(self) -> None:
        """Only the TIMER needs bash; the impairment itself does not.

        Without this, the test above passes against a planner that refused
        every bash-less host outright.
        """
        lab, *_rest = _bed(has_bash=False)
        with active_context(dry_run=True):
            report = await impair_link(
                lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        assert report.plan is not None
        assert report.plan.would == [
            (
                "a->b on test1/eth1.100: "
                "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
            )
        ]

    @pytest.mark.asyncio
    async def test_a_bash_host_plans_the_timer_instead(self) -> None:
        lab, *_ = _bed()
        with active_context(dry_run=True):
            report = await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=50.0),
                from_host="test1",
                expire=30,
            )
        assert report.plan is not None
        assert report.plan.would[-1] == (
            "a->b on test1/eth1.100: launch an expire timer that clears it after 30s"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("link", "selector", "would"),
        [
            (
                LINK,
                None,
                [
                    (
                        "a->b on test1/eth1.100: tc qdisc del dev eth1.100 root"
                        " (only if the netdev carries otto impairment)"
                    )
                ],
            ),
            (
                LINK,
                Selector(port=5201, proto="tcp"),
                ["a->b on test1/eth1.100: 5201/tcp clear this selector"],
            ),
            (INPATH, None, []),
        ],
        ids=["whole", "port", "in-path"],
    )
    async def test_a_change_that_clears_plans_no_timer_and_needs_no_bash(
        self, link: Link, selector: Selector | None, would: list[str]
    ) -> None:
        """The preview decides on a timer as a real run does: a clear starts none."""
        from otto.host.errors import UnsupportedOnUserlandError

        lab, test1, _, test3 = _bed(link=link, has_bash=False)
        test3.has_bash = False

        async def preview(params: ImpairmentParams):
            with active_context(dry_run=True):
                return await impair_link(
                    lab,
                    ident=link.name or link.id,
                    params=params,
                    from_host="test1",
                    selector=selector,
                    expire=60,
                )

        report = await preview(ImpairmentParams(delay_ms=0.0))
        assert report.plan is not None
        assert report.plan.would == would
        assert [u for u in report.plan.unchecked if u.startswith("whether an expire timer")]
        with pytest.raises(UnsupportedOnUserlandError, match="daemon-launch"):
            await preview(ImpairmentParams(delay_ms=0.0, loss_pct=1.0))
        assert test1.commands + test3.commands == []


ROOT_CMD = (
    "tc qdisc replace dev eth1.100 root handle 1: prio bands 11 "
    "priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1"
)


class TestSelectorCollisions:
    @pytest.mark.asyncio
    async def test_same_scope_overlap_is_refused_before_any_mutation(self) -> None:
        tree = render_scoped_tree(
            {Selector(port=5200, proto="tcp", end=5220): (4, ImpairmentParams(delay_ms=200.0))}
        )
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = [tree.qdisc], [tree.filters]
        with pytest.raises(ValueError, match="collides with") as exc:
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=5.0),
                from_host="test1",
                selector=Selector(port=5205, proto="tcp"),
            )
        msg = str(exc.value)
        assert "5205/tcp collides with 5200:5220/tcp on edge a->b (test1/eth1.100)" in msg
        assert "same scope, overlapping ports 5205" in msg
        assert "otto link repair edge --port 5200:5220 --proto tcp" in msg
        assert "narrow it (--proto/--side on the CLI, proto/side on the API) so it nests" in msg
        assert "inside 5200:5220/tcp" in msg
        assert not test1.sudo_commands

    @pytest.mark.asyncio
    async def test_incomparable_scopes_are_refused(self) -> None:
        tree = render_scoped_tree(
            {Selector(port=5005, proto="tcp"): (4, ImpairmentParams(delay_ms=200.0))}
        )
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = [tree.qdisc], [tree.filters]
        with pytest.raises(ValueError, match="neither scope is narrower, overlapping ports 5005"):
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=5.0),
                from_host="test1",
                selector=Selector(port=5005, side="dst"),
            )
        assert not test1.sudo_commands

    @pytest.mark.asyncio
    async def test_incomparable_scopes_refusal_names_the_narrowing_remedy(self) -> None:
        """Neither existing remedy (clear it, pick a disjoint range) fits when

        neither scope is narrower — the refusal must name the remedy the
        feature actually offers: narrowing the new selector so it nests.
        """
        tree = render_scoped_tree(
            {Selector(port=5005, proto="tcp"): (4, ImpairmentParams(delay_ms=200.0))}
        )
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = [tree.qdisc], [tree.filters]
        with pytest.raises(ValueError, match="neither scope is narrower") as exc:
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=5.0),
                from_host="test1",
                selector=Selector(port=5005, side="dst"),
            )
        msg = str(exc.value)
        assert "narrow it (--proto/--side on the CLI, proto/side on the API) so it nests" in msg
        assert "inside 5005/tcp" in msg

    @pytest.mark.asyncio
    async def test_fully_narrowed_refusal_does_not_offer_narrowing(self) -> None:
        """A selector with both proto and side set has no narrower scope."""
        existing = Selector(port=5200, proto="tcp", end=5220, side="dst")
        tree = render_scoped_tree({existing: (4, ImpairmentParams(delay_ms=200.0))})
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = [tree.qdisc], [tree.filters]
        with pytest.raises(ValueError, match="same scope, overlapping ports 5205") as exc:
            await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=5.0),
                from_host="test1",
                selector=Selector(port=5205, proto="tcp", side="dst"),
            )
        msg = str(exc.value)
        assert "otto link repair edge --port 5200:5220 --proto tcp --side dst), or choose" in msg
        assert "narrow it" not in msg
        assert not test1.sudo_commands

    @pytest.mark.asyncio
    async def test_a_strictly_narrower_selector_composes(self) -> None:
        wide = {Selector(port=5200, end=5220): (4, ImpairmentParams(delay_ms=10.0))}
        narrow = Selector(port=5200, proto="tcp", end=5210)
        both = {**wide, narrow: (5, ImpairmentParams(delay_ms=200.0))}
        before, after = render_scoped_tree(wide), render_scoped_tree(both)
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = (
            [before.qdisc, after.qdisc],
            [before.filters, after.filters],
        )
        report = await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=200.0),
            from_host="test1",
            selector=narrow,
        )
        assert report.applied[0].selector == narrow
        assert test1.sudo_commands == [
            "tc qdisc replace dev eth1.100 parent 1:5 handle 50: netem delay 200ms",
            *NetEmImpairer().scoped_filter_commands(netdev="eth1.100", band=5, selector=narrow),
        ]
        assert test1.sudo_commands[1] == (
            "tc filter add dev eth1.100 parent 1: pref 250 protocol ip u32 "
            "match ip protocol 6 0xff match ip dport 5200 0xfff8 flowid 1:5"
        )

    @pytest.mark.asyncio
    async def test_reimpairing_the_same_range_merges_even_when_spelled_n_colon_n(self) -> None:
        sel = Selector(port=5200, proto="tcp", end=5220)
        before = render_scoped_tree({sel: (4, ImpairmentParams(delay_ms=200.0))})
        after = render_scoped_tree({sel: (4, ImpairmentParams(delay_ms=200.0, loss_pct=2.0))})
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = (
            [before.qdisc, after.qdisc],
            [before.filters, after.filters],
        )
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(loss_pct=2.0),
            from_host="test1",
            selector=Selector.parse(port_text="5200:5220", proto="tcp"),
        )
        assert test1.sudo_commands == [
            "tc qdisc replace dev eth1.100 parent 1:4 handle 40: netem delay 200ms loss 2%"
        ]
        single = Selector(port=7000, proto="udp")
        s_before = render_scoped_tree({single: (4, ImpairmentParams(delay_ms=1.0))})
        s_after = render_scoped_tree({single: (4, ImpairmentParams(delay_ms=2.0))})
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = (
            [s_before.qdisc, s_after.qdisc],
            [s_before.filters, s_after.filters],
        )
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=2.0),
            from_host="test1",
            selector=Selector.parse(port_text="7000:7000", proto="udp"),
        )
        assert test1.sudo_commands == [
            "tc qdisc replace dev eth1.100 parent 1:4 handle 40: netem delay 2ms"
        ]

    @pytest.mark.asyncio
    async def test_collision_on_the_second_placement_rolls_the_first_back(self) -> None:
        new = Selector(port=5205, proto="tcp")
        applied_on_test1 = render_scoped_tree({new: (4, ImpairmentParams(delay_ms=5.0))})
        clash = render_scoped_tree(
            {Selector(port=5200, proto="tcp", end=5220): (4, ImpairmentParams(delay_ms=200.0))}
        )
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = (
            ["", applied_on_test1.qdisc],
            ["", applied_on_test1.filters],
        )
        test2.qdisc_texts, test2.filter_texts = [clash.qdisc], [clash.filters]
        with pytest.raises(ValueError, match="collides with 5200:5220/tcp on edge b->a"):
            await impair_link(
                lab, ident="edge", params=ImpairmentParams(delay_ms=5.0), selector=new
            )
        assert test1.sudo_commands[-1] == "tc qdisc del dev eth1.100 root"
        assert not test2.sudo_commands

    @pytest.mark.asyncio
    async def test_dry_run_discloses_that_collisions_are_unchecked(self) -> None:
        lab, test1, _, _ = _bed()
        with active_context(dry_run=True):
            report = await impair_link(
                lab,
                ident="edge",
                params=ImpairmentParams(delay_ms=5.0),
                from_host="test1",
                selector=Selector(port=5200, proto="tcp", end=5220),
            )
        assert report.plan is not None
        assert any("collides" in u for u in report.plan.unchecked)
        assert test1.commands == []


class TestPythonApiParity:
    @pytest.mark.asyncio
    async def test_impair_link_applies_a_range_side_selector(self) -> None:
        sel = Selector(port=5000, proto="tcp", end=5010, side="dst")
        tree = render_scoped_tree({sel: (4, ImpairmentParams(delay_ms=50.0))})
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = ["", tree.qdisc], ["", tree.filters]
        report = await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(delay_ms=50.0),
            from_host="test1",
            selector=sel,
        )
        assert report.applied[0].selector == sel
        assert test1.sudo_commands == [
            ROOT_CMD,
            "tc qdisc replace dev eth1.100 parent 1:4 handle 40: netem delay 50ms",
            (
                "tc filter add dev eth1.100 parent 1: pref 40 protocol ip u32 "
                "match ip protocol 6 0xff match ip dport 5000 0xfff8 flowid 1:4"
            ),
            (
                "tc filter add dev eth1.100 parent 1: pref 40 protocol ip u32 "
                "match ip protocol 6 0xff match ip dport 5008 0xfffe flowid 1:4"
            ),
            (
                "tc filter add dev eth1.100 parent 1: pref 40 protocol ip u32 "
                "match ip protocol 6 0xff match ip dport 5010 0xffff flowid 1:4"
            ),
        ]


class TestLaunchClearTimer:
    @pytest.mark.asyncio
    async def test_launches_a_sentinel_tagged_sleep_and_clear(self) -> None:
        from otto.link.manage import launch_clear_timer
        from otto.link.sentinel import encode_impair_sentinel

        host = FakeHost(id="test1", ip="10.10.200.11")
        await launch_clear_timer(
            host, "otto-check-a1b2c3", "ocka1b2c3", "tc qdisc del dev ocka1b2c3 root", 5
        )
        launched = host.sudo_commands[-1]
        assert encode_impair_sentinel("otto-check-a1b2c3", "ocka1b2c3") in launched
        assert "sleep 5 && tc qdisc del dev ocka1b2c3 root" in launched

    @pytest.mark.asyncio
    async def test_a_failed_launch_is_returned_not_raised(self) -> None:
        """``otto link check`` gets the failed result and goes on to judge the tree."""
        from otto.link.manage import launch_clear_timer

        host = FakeHost(id="test1", ip="10.10.200.11", fail_on="exec -a")
        launch = await launch_clear_timer(
            host, "otto-check-a1b2c3", "ocka1b2c3", "tc qdisc del dev ocka1b2c3 root", 5
        )
        assert not launch.result.is_ok
        assert launch.result.msg == "scripted failure"


SHARED = Link(
    a=LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.201.11"),
    b=LinkEndpoint(host="test2", interface="eth1.200", ip="10.10.202.12"),
    name="shared",
)
"""A second link that places on the same netdev of test1 as ``LINK``."""


class TestATimerBelongsToItsInterface:
    """An impairment cancels its interface's timer whichever link launched it."""

    @pytest.mark.asyncio
    async def test_a_bare_impair_kills_the_other_links_whole_timer_on_its_netdev(self) -> None:
        lab, test1, _, _ = _bed()
        lab.links.append(SHARED)
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        test1.qdisc_texts = [DELAY_50_TEXT, DELAY_50_TEXT]
        await impair_link(
            lab, ident="shared", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        assert test1.sudo_commands[-1] == "kill -KILL -- -4242"

    @pytest.mark.asyncio
    async def test_a_scoped_impair_kills_only_its_selectors_timer_whichever_link(self) -> None:
        lab, test1, _, _ = _bed()
        lab.links.append(SHARED)
        mine = Selector(port=5201, proto="tcp")
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100", mine))
        test1.timers.seed(
            timer_line(4243, LINK.id, "eth1.100", Selector(port=53, proto="udp"), band=5)
        )
        merged_qdisc = QDISC_SCOPED_ONE.replace("delay 200ms", "delay 200ms loss 2%")
        test1.qdisc_texts = [QDISC_SCOPED_ONE, merged_qdisc]
        test1.filter_texts = [FILTER_SCOPED_ONE]
        await impair_link(
            lab,
            ident="shared",
            params=ImpairmentParams(loss_pct=2.0),
            from_host="test1",
            selector=mine,
        )
        assert test1.sudo_commands[-1] == "kill -KILL -- -4242"
        assert not any("4243" in c for c in test1.sudo_commands)

    @pytest.mark.asyncio
    async def test_repair_cancels_every_timer_on_its_netdev(self) -> None:
        lab, test1, _, _ = _bed()
        lab.links.append(SHARED)
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        test1.timers.seed(timer_line(4243, LINK.id, "eth1.100", Selector(port=53, proto="udp")))
        test1.timers.seed(timer_line(4244, LINK.id, "eth2"))
        test1.qdisc_texts = [DELAY_50_TEXT, ""]
        report = await repair_link(lab, ident="shared")
        # The selector's timer has nothing to clear on a whole-link tree, so it
        # goes before the clear; the whole-link one goes once the clear is verified.
        assert test1.sudo_commands == [
            "kill -STOP -- -4242 -4243",
            "kill -KILL -- -4243",
            "tc qdisc del dev eth1.100 root",
            "kill -KILL -- -4242",
        ]
        assert report.timers_cancelled == 2
        assert not any("4244" in c for c in test1.sudo_commands)


# ===========================================================================
# A link end with no interface: placed on the netdev the route names
# ===========================================================================

DATA_ADDR = TEST1_ADDR + "5: eth2    inet 10.10.210.11/24 scope global eth2\\  x\n"
"""test1 with a data netdev, ``eth2``, beside its management ``eth1``."""

BARE_DATA = Link(
    a=LinkEndpoint(host="test1", ip="10.10.210.11"),
    b=LinkEndpoint(host="test2", ip="10.10.210.12"),
    name="bare-data",
)
BARE_MGMT = Link(
    a=LinkEndpoint(host="test1", ip="10.10.200.11"),
    b=LinkEndpoint(host="test2", ip="10.10.200.12"),
    name="bare-mgmt",
)
DECLARE_FAILED = (
    "'test1' declares no interface and 'ip route get 10.10.210.12' gave no device there; "
    "declare interfaces on 'test1'"
)


def _route_bed(
    link: Link,
    routes: dict[str, str],
    *,
    guard: Guard | None = None,
    addr_text: str = DATA_ADDR,
    link_text: str = LINK_LO,
) -> tuple[FakeLab, LabKernelHost]:
    """The usual bed with test1 a kernel-model host answering ``ip route get`` from *routes*."""
    lab, *_ = _bed(link=link)
    test1 = LabKernelHost(
        id="test1",
        ip="10.10.200.11",
        addr_text=addr_text,
        routes=routes,
        link_text=link_text,
        watch=imp.guard_filter_commands(netdev="eth1", guard=guard) if guard else [],
    )
    lab.hosts["test1"] = test1
    return lab, test1


class TestUnnamedEnd:
    @pytest.mark.asyncio
    async def test_unnamed_end_placed_on_route_netdev(self) -> None:
        lab, test1 = _route_bed(BARE_DATA, {"10.10.210.12": "eth2"})
        report = await impair_link(
            lab, ident="bare-data", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        (applied,) = report.applied
        assert applied.placement.describe() == "test1/eth2 (resolved)"
        assert test1.sudo_commands == [
            "tc qdisc replace dev eth2 root handle 6f74: netem delay 50ms"
        ]
        assert applied.exempt == []
        assert test1.commands.count("ip route get 10.10.210.12") == 1

    @pytest.mark.asyncio
    async def test_lookup_on_management_netdev_is_guarded(self) -> None:
        """The route names the netdev carrying otto's session: a guarded tree, never a bare one."""
        lab, test1 = _route_bed(BARE_MGMT, {"10.10.200.12": "eth1"}, guard=SSH_GUARD)
        report = await impair_link(
            lab, ident="bare-mgmt", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        (applied,) = report.applied
        assert applied.placement.describe() == "test1/eth1 (resolved)"
        assert applied.exempt == SSH_GUARD.describe()
        assert test1.sudo_commands[0] == imp.guarded_root_command(netdev="eth1", shape="whole")

    @pytest.mark.asyncio
    async def test_lookup_on_lower_device_is_refused(self) -> None:
        """The route names a lower device of the session's netdev: refused before any change."""
        link_text = (
            "3: eth1: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    x\n"
            "4: eth1.100@eth1: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    x\n"
        )
        addr = "4: eth1.100    inet 10.10.200.11/24 scope global eth1.100\\  x\n"
        lab, test1 = _route_bed(
            BARE_MGMT, {"10.10.200.12": "eth1"}, addr_text=addr, link_text=link_text
        )
        with pytest.raises(ValueError, match="lower device") as refused:
            await impair_link(
                lab, ident="bare-mgmt", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        assert str(refused.value) == (
            "refusing to impair 'eth1' on 'test1': it is a lower device of 'eth1.100', which "
            "carries otto's session (TCP port 22); a guard cannot be trusted beneath it"
        )
        assert test1.sudo_commands == []

    @pytest.mark.asyncio
    async def test_lookup_fails_refuses_with_declare_sentence(self) -> None:
        lab, test1 = _route_bed(BARE_DATA, {})
        with pytest.raises(ValueError, match="declares no interface") as refused:
            await impair_link(
                lab, ident="bare-data", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        assert str(refused.value) == DECLARE_FAILED
        assert test1.sudo_commands == []
        assert not any(c.startswith(("tc ", "{ ps")) for c in test1.commands), test1.commands

    @pytest.mark.asyncio
    async def test_inpath_link_keeps_facing_subnet_lookup(self) -> None:
        bare_inpath = Link(
            a=LinkEndpoint(host="test1", ip="10.10.201.11"),
            b=LinkEndpoint(host="test2", ip="10.10.202.12"),
            name="bare-inpath",
            impair="test3",
        )
        lab, test1, test2, test3 = _bed(link=bare_inpath)
        test3.qdisc_texts = ["", DELAY_50_TEXT, "", DELAY_50_TEXT]
        report = await impair_link(lab, ident="bare-inpath", params=ImpairmentParams(delay_ms=50.0))
        assert {a.placement.describe() for a in report.applied} == {
            "test3/eth1.100",
            "test3/eth1.200",
        }
        sent = test1.commands + test2.commands + test3.commands
        assert not any(c.startswith("ip route get") for c in sent), sent

    @pytest.mark.asyncio
    async def test_local_endpoint_still_refused(self) -> None:
        from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID

        local = Link(
            a=LinkEndpoint(host=BUILTIN_LOCAL_HOST_ID, ip="10.10.200.1"),
            b=LinkEndpoint(host="test1", ip="10.10.200.11"),
            name="to-local",
        )
        lab, test1 = _route_bed(local, {"10.10.200.1": "eth1"})
        with pytest.raises(ValueError, match="local host as an endpoint"):
            await impair_link(lab, ident="to-local", params=ImpairmentParams(delay_ms=50.0))
        assert test1.commands == []

    @pytest.mark.asyncio
    async def test_named_end_sends_no_lookup(self) -> None:
        lab, test1, *_ = _bed()
        test1.qdisc_texts = ["", DELAY_50_TEXT]
        await impair_link(
            lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        assert not any(c.startswith("ip route get") for c in test1.commands)

    @pytest.mark.asyncio
    async def test_dry_run_unnamed_end_not_checked(self) -> None:
        lab, test1 = _route_bed(BARE_DATA, {"10.10.210.12": "eth2"})
        with active_context(dry_run=True):
            report = await impair_link(
                lab, ident="bare-data", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        assert report.plan is not None
        assert report.plan.would == [
            (
                "a->b on test1/<route netdev>: tc qdisc replace dev '<route netdev>' root handle "
                "6f74: netem delay 50ms"
            )
        ]
        assert report.plan.unchecked[0] == (
            "a->b on test1: interface not checked: it is resolved from "
            "'ip route get 10.10.210.12' on the host, which a dry run does not run"
        )
        assert test1.commands == []

    @pytest.mark.asyncio
    async def test_dry_run_port_forwarded_end_not_checked(self) -> None:
        """The far end is port-forwarded: a dry run cannot name the address it would ask for."""
        forwarded = Link(
            a=LinkEndpoint(host="test1"), b=LinkEndpoint(host="test2", ip="127.0.0.1"), name="fw"
        )
        lab, test1 = _route_bed(forwarded, {})
        with active_context(dry_run=True):
            report = await impair_link(
                lab, ident="fw", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
            )
        assert report.plan is not None
        assert report.plan.unchecked[0] == (
            "a->b on test1: interface not checked: it is resolved from "
            "'ip route get <the address of test2>' on the host, which a dry run does not run"
        )
        assert test1.commands == []


LOWER_LINKS = (
    "3: eth1: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    x\n"
    "4: eth1.100@eth1: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    x\n"
)


STACKED_ADDR = TEST1_ADDR + (
    "6: eth2.300    inet 10.10.230.11/24 scope global eth2.300\\  x\n"
    "7: bond0    inet 10.10.240.11/24 scope global bond0\\  x\n"
)
STACKED_LINKS = (
    "3: eth1: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    x\n"
    "5: eth2: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    x\n"
    "6: eth2.300@eth2: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    x\n"
    "7: bond0: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    x\n"
    "8: eth3: <SLAVE,UP> mtu 1500 qdisc noqueue master bond0 state UP qlen 1000\\    x\n"
)


class TestRoutedOntoStackedDevices:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("far_ip", "netdev"), [("10.10.230.12", "eth2.300"), ("10.10.240.12", "bond0")]
    )
    async def test_the_route_names_a_vlan_or_a_bond(self, far_ip: str, netdev: str) -> None:
        link = Link(
            a=LinkEndpoint(host="test1"), b=LinkEndpoint(host="test2", ip=far_ip), name="stacked"
        )
        lab, test1 = _route_bed(
            link, {far_ip: netdev}, addr_text=STACKED_ADDR, link_text=STACKED_LINKS
        )
        report = await impair_link(
            lab, ident="stacked", params=ImpairmentParams(delay_ms=50.0), from_host="test1"
        )
        assert [a.placement.describe() for a in report.applied] == [f"test1/{netdev} (resolved)"]
        assert test1.sudo_commands == [
            f"tc qdisc replace dev {netdev} root handle 6f74: netem delay 50ms"
        ]


class TestEveryRefusalComesFirst:
    @pytest.mark.asyncio
    async def test_second_end_refused_leaves_first_end_and_its_timer_alone(self) -> None:
        """The second end's netdev is refused: the first end is not changed, its timer lives."""
        half = Link(
            a=LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.201.11"),
            b=LinkEndpoint(host="test2", ip="10.10.200.12"),
            name="half",
        )
        lab, test1, *_ = _bed(link=half)
        test1.timers.seed(timer_line(4242, half.id, "eth1.100"))
        test1.qdisc_texts = [DELAY_50_TEXT]
        test2 = LabKernelHost(
            id="test2",
            ip="10.10.200.12",
            addr_text="4: eth1.100    inet 10.10.200.12/24 scope global eth1.100\\  x\n",
            routes={"10.10.201.11": "eth1"},
            link_text=LOWER_LINKS,
        )
        lab.hosts["test2"] = test2
        with pytest.raises(ValueError, match="lower device"):
            await impair_link(lab, ident="half", params=ImpairmentParams(delay_ms=10.0))
        assert test1.sudo_commands == []
        assert test2.sudo_commands == []
        assert not any(c.startswith(("tc ", "{ ps")) for c in test1.commands)
