"""``host.impairments()``: what one host has of otto's, without a lab, and how it is printed."""

import asyncio
import inspect
import itertools
import re
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import patch

import asyncssh
import pytest
import typer

from otto.cli.expose import HostGroup
from otto.cli.host import host_app
from otto.errors import OttoError
from otto.host import loop_owner
from otto.host.element import Element
from otto.host.loop_owner import LOOP_ERRORS, HostLoopError, HostLoopForcedError
from otto.host.unix_host import UnixHost
from otto.link import host_form
from otto.link.host_slot import HostImpairment, HostImpairments
from otto.link.hostio import (
    ImpairmentRefusedError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
)
from otto.link.impairer import register_impairer
from otto.link.manage import impair_link, impairer_for
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.options import Interface
from otto.link.params import Guard, ImpairmentParams, ScopedState, Selector
from otto.link.receive import ALL_QDISCS_COMMAND, read_all_qdiscs, read_links
from otto.link.sentinel import IMPAIR_PS_COMMAND, timer_sentinel
from otto.result import CommandResult
from otto.utils import cli_exposed
from tests._fixtures.dispatch import DispatchRunner
from tests.conftest import active_context

from ._receive_model import SECOND_FILTER, ReceiveHost, redirect_text
from ._tc_render import ROOT_LINE
from ._timer_host import install_clock, timer_line
from .test_receive_links import (
    D50,
    DEV,
    FOREIGN,
    IFB,
    IP_LINKS,
    PORT,
    UNMARKED,
    _bed,
    _leave,
    _put,
)
from .test_sitecore_receive import SendsOnly

RANGE = Selector(port=5000, end=5010)
NO_MATCH = "an expire timer for which no impairment with otto's mark was found"
UNKNOWN = "an expire timer whose impairment could not be checked"
UNPRINTED = "an impairment with otto's mark, whose parameters could not be read: tc shows none"
runner = DispatchRunner()


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _host(**kw: Any) -> ReceiveHost:
    return ReceiveHost(id="test1", netdevs=["eth0", "eth1"], **kw)


async def _read(host: ReceiveHost, interface: str | None = None) -> HostImpairments:
    """Read *host*, and prove that it was only a read."""
    host.sudo_commands.clear()
    report = await host_form.impairments(host, interface=interface)
    assert host.sudo_commands == []
    return report


async def _linked(**impair: Any) -> ReceiveHost:
    """A host with one link's impairment on what it sends, on what it receives, or on both."""
    lab, test1 = _bed()
    await impair_link(lab, ident="edge", **{"params": D50, **impair})
    return test1


def _timer(host: ReceiveHost, netdev: str, way: Way, selector: Selector | None = None) -> None:
    """Have *host* list a process with the tag of such a timer."""
    line = timer_line(4242 + len(host.timers.procs), "gone", netdev, selector)
    ours, tag = (timer_sentinel("gone", netdev, selector, w) for w in (Way.OUT, way))
    host.timers.seed(line.replace(ours, tag))


def _printing(
    host: ReceiveHost, command: str, change: Callable[[str], str], *, nth: int | None = None
) -> None:
    """Have *host* answer *command*, or its *nth* one, with what *change* makes of the answer."""
    real, asked = host._read, itertools.count(1)

    def read(cmd: str) -> CommandResult:
        result = real(cmd)
        if cmd != command or nth not in (None, next(asked)):
            return result
        return host._ok(cmd, change(result.output))

    host._read = read  # type: ignore[method-assign]


def _lost(host: ReceiveHost, command: str, error: Exception) -> None:
    """Have the connection of *host* end with *error* when *command* is sent."""

    def end() -> None:
        raise error

    host.timers.when(command, end)


class TestAnImpairment:
    @pytest.mark.asyncio
    async def test_whole_on_both_ways_with_its_timers(self) -> None:
        report = await _read(await _linked(expire=600))
        assert report.entries == (
            HostImpairment(netdev=DEV, way=Way.OUT, params=D50, timer_seen=True),
            HostImpairment(netdev=DEV, way=Way.IN, params=D50, timer_seen=True),
        )
        assert str(report) == (
            "test1@eth1.100  out: delay 50ms (timer seen)  in: delay 50ms (timer seen)"
        )

    @pytest.mark.asyncio
    async def test_by_port_out_and_whole_in_with_one_timer(self) -> None:
        lab, test1 = _bed()
        await impair_link(lab, ident="edge", params=D50, from_host="test2")
        await impair_link(lab, ident="edge", params=D50, from_host="test1", selector=PORT)
        await impair_link(
            lab,
            ident="edge",
            params=ImpairmentParams(loss_pct=2.0),
            from_host="test1",
            selector=RANGE,
            expire=60,
        )
        report = await _read(test1)
        assert str(report).splitlines() == [
            "test1@eth1.100  out: port-scoped (2)  in: delay 50ms",
            "  out  5000:5010  loss 2% (timer seen)",
            "  out  5201/tcp  delay 50ms",
        ]
        assert [entry.selector for entry in report.entries] == [RANGE, PORT, None]

    @pytest.mark.asyncio
    async def test_what_a_guard_keeps_unimpaired(self) -> None:
        host = _host()
        _leave(host, "eth1", "guarded")
        (entry,) = (await _read(host)).entries
        assert entry.params == D50
        assert entry.exempt == tuple(Guard(source_ports=frozenset({22})).describe())
        assert str(await _read(host)).splitlines() == [
            "test1@eth1  out: delay 50ms",
            f"  out exempt: {', '.join(entry.exempt)}",
        ]

    @pytest.mark.asyncio
    async def test_what_a_guard_keeps_on_what_is_received(self) -> None:
        lab, test1 = _bed()
        test1.ip = "10.10.201.11"
        await impair_link(lab, ident="edge", params=D50, selector=PORT)
        said = str(await _read(test1))
        assert "  in exempt: TCP destination port 22, ARP" in said
        assert said.count(" exempt: ") == 2, "once for each way"

    @pytest.mark.asyncio
    async def test_total_loss_on_what_is_received_beside_the_impairment(self) -> None:
        test1 = await _linked(selector=PORT)
        lab, _ = _bed()
        lab.hosts["test1"] = test1
        await impair_link(lab, ident="edge", params=D50, selector=RANGE)
        test1.rx.ifbs[IFB].up = False
        report = await _read(test1)
        received = [entry for entry in report.entries if entry.way is Way.IN]
        assert [entry.params for entry in received] == [D50, D50]
        assert [bool(entry.warning) for entry in received] == [True, True]
        assert (
            "  in warning: everything it receives is lost, because otto's device "
            f"{IFB} is down" in str(report)
        )
        assert str(report).count("warning:") == 1, "it is about the interface, so once"

    @pytest.mark.asyncio
    async def test_a_device_that_has_to_stay_says_why(self) -> None:
        test1 = await _linked(from_host="test2")
        test1.rx.foreign[DEV] = SECOND_FILTER
        (entry,) = (await _read(test1)).entries
        assert (entry.params, entry.warning) == (
            D50,
            "its ingress hook holds something otto does not recognize as its own",
        )

    @pytest.mark.asyncio
    async def test_each_interface_has_its_row_in_order(self) -> None:
        host = _host()
        _leave(host, "eth2")
        _leave(host, "eth1")
        host.rx.add("ottoifb77")
        assert str(await _read(host)).splitlines() == [
            "test1@eth1  out: delay 50ms",
            "test1@eth2  out: delay 50ms",
            "test1@ottoifb77  leftover: a device of otto's that serves no interface",
        ]

    @pytest.mark.asyncio
    async def test_what_is_not_ottos_is_not_mentioned(self) -> None:
        host = _host()
        _put(host, "eth2", UNMARKED)
        _put(host, "eth3", FOREIGN)
        host.rx.hooks["eth1"] = []
        report = await _read(host)
        assert report == HostImpairments(host_id="test1")
        assert str(report) == "no impairments of otto's were found"

    @pytest.mark.asyncio
    async def test_an_impairer_without_selectors_or_guards_is_read_by_its_marks(self) -> None:
        """Its own read cannot say whose a tree is, and the reader for a host scan can."""

        class Marked(NetEmImpairer):  # type: ignore[misc] - a project's own, by the same marks
            supports_selectors: ClassVar[bool] = False
            supports_guard: ClassVar[bool] = False

            def parse_read(self, output: str) -> ImpairmentParams | None:
                raise AssertionError("read as if a link had placed it")

        register_impairer("marked", Marked, overwrite=True)
        test1 = await _linked(from_host="test2")
        test1.impairer = "marked"
        assert [entry.params for entry in (await _read(test1)).entries] == [D50]


class TestALeftover:
    @pytest.mark.asyncio
    async def test_a_guard_left_alone(self) -> None:
        host = _host()
        _leave(host, "eth1", "guard alone")
        assert (await _read(host)).entries == (
            HostImpairment(
                netdev="eth1", way=Way.OUT, leftover="a guard with no impairment behind it"
            ),
        )

    @pytest.mark.asyncio
    async def test_a_redirect_with_no_impairment(self) -> None:
        host = _host()
        host.rx.install("ottoifb3", "eth1")
        assert str(await _read(host)) == (
            "test1@eth1  in: leftover: otto's device ottoifb3, which impairs nothing"
        )

    @pytest.mark.asyncio
    async def test_a_guarded_root_assumed_for_a_clean_up_exempts_nothing(self) -> None:
        host = _host()
        host.rx.install("ottoifb3", "eth1")
        assert host._tc(NetEmImpairer().scoped_root_command(netdev="ottoifb3"))
        (entry,) = (await _read(host)).entries
        assert (entry.params, entry.exempt, bool(entry.leftover)) == (None, (), True)

    @pytest.mark.asyncio
    async def test_a_tree_that_nothing_is_redirected_to_is_no_impairment(self) -> None:
        host = _host()
        host.rx.add("ottoifb3")
        assert host._tc(NetEmImpairer().apply_command("ottoifb3", params=D50))
        (entry,) = (await _read(host)).entries
        assert (entry.netdev, entry.way, entry.params) == ("eth1", Way.IN, None)
        assert entry.leftover == "otto's device ottoifb3, to which nothing is redirected"

    @pytest.mark.asyncio
    async def test_somebody_elses_tree_on_ottos_device(self) -> None:
        host = _host()
        host.rx.install("ottoifb3", "eth1")
        host.tree("ottoifb3").qdisc = FOREIGN
        (entry,) = (await _read(host)).entries
        assert entry.leftover == (
            "otto's device ottoifb3, whose qdisc otto does not recognize as its own"
        )
        assert entry.params is None
        assert entry.warning == "ottoifb3 has a qdisc otto does not recognize as its own"

    @pytest.mark.asyncio
    async def test_a_half_cleared_tree_of_ottos_is_not_said_to_be_somebody_elses(self) -> None:
        """A selector's clear that stopped half-way leaves a band whose filters are gone."""
        host = _host()
        host.rx.install("ottoifb3", "eth1")
        _leave(host, "ottoifb3", "scoped")
        host.tree("ottoifb3").filters.clear()
        report = await _read(host)
        (entry,) = report.entries
        assert entry.leftover.endswith("whose qdisc otto does not recognize as its own")
        assert "did not create" not in str(report)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("shape", "selector", "what"),
        [("whole", None, "delay 50ms"), ("scoped", PORT, "delay 50ms on 5201/tcp")],
    )
    async def test_a_tree_that_only_a_foreign_hook_may_feed(
        self, shape: str, selector: Selector | None, what: str
    ) -> None:
        """Nobody saw a redirect to it, so it is not said to impair anything."""
        host = _host()
        host.rx.add("ottoifb3")
        host.rx.hooks["eth1"] = []
        host.hook_kind["eth1"] = "clsact"
        _leave(host, "ottoifb3", shape)
        _timer(host, "eth1", Way.IN, selector)
        entries = (await _read(host)).entries
        assert [(e.params, e.exempt) for e in entries] == [(None, ())] * len(entries)
        assert entries[0].leftover.partition("; ")[0] == (
            f"otto's device ottoifb3 with {what}, "
            "but whether anything received goes through it could not be determined"
        )
        assert {e.warning for e in entries} == {
            (
                "eth1 has a clsact hook otto does not recognize as its own, "
                "which may send packets to it"
            )
        }
        assert entries[-1].leftover.endswith(UNKNOWN), "its timer is not said to match nothing"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("filters", "warning"),
        [
            (
                redirect_text("ottoifb3").replace("Redirect", "Mirror"),
                "its ingress hook holds something otto does not recognize as its own",
            ),
            (
                SECOND_FILTER + redirect_text("ottoifb3"),
                "its ingress hook holds something otto does not recognize as its own",
            ),
            (
                SECOND_FILTER,
                (
                    "eth1 has an ingress hook otto does not recognize as its own, which may "
                    "send packets to it"
                ),
            ),
        ],
        ids=["a mirror", "a redirect after another filter", "another filter alone"],
    )
    async def test_a_tree_that_does_not_get_all_that_is_received(
        self, filters: str, warning: str
    ) -> None:
        """Only otto's own redirect in the first place makes it an impairment of the interface."""
        host = _host()
        host.rx.add("ottoifb3")
        host.rx.hooks["eth1"] = []
        host.rx.foreign["eth1"] = filters
        _leave(host, "ottoifb3")
        (entry,) = (await _read(host)).entries
        assert entry.params is None
        assert entry.leftover == (
            "otto's device ottoifb3 with delay 50ms, "
            "but whether anything received goes through it could not be determined"
        )
        assert entry.warning == warning

    @pytest.mark.asyncio
    async def test_a_strange_qdisc_behind_a_strange_hook_is_not_said_to_impair_nothing(
        self,
    ) -> None:
        host = _host()
        host.rx.add("ottoifb3")
        host.rx.hooks["eth1"] = []
        host.rx.foreign["eth1"] = SECOND_FILTER
        host.tree("ottoifb3").qdisc = UNMARKED
        (entry,) = (await _read(host)).entries
        assert entry.leftover == (
            "otto's device ottoifb3, whose qdisc otto does not recognize as its own"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("shown", ["(options for netem)", "[Unknown qdisc, optlen=60]", ""])
    async def test_a_tree_whose_parameters_tc_does_not_print(self, shown: str) -> None:
        """What a ``tc`` that does not know netem prints is no impairment without parameters."""

        def undecoded(said: str) -> str:
            return re.sub(
                r"(qdisc netem \S+ (?:root refcnt \d+|parent \S+)).*", rf"\1 {shown}", said
            )

        test1 = await _linked(expire=60, from_host="test2")
        _leave(test1, "eth2", "scoped")
        for command in (f"tc qdisc show dev {IFB}", "tc qdisc show dev eth2"):
            _printing(test1, command, undecoded)
        report = await _read(test1)
        assert [(e.netdev, e.selector, e.params, e.leftover) for e in report.entries] == [
            (DEV, None, None, UNPRINTED),
            ("eth2", PORT, None, UNPRINTED),
        ]
        assert [e.timer_seen for e in report.entries] == [True, False]
        assert str(report).splitlines() == [
            f"test1@{DEV}  in: leftover: {UNPRINTED} (timer seen)",
            "test1@eth2  out: leftover",
            f"  out  5201/tcp  leftover: {UNPRINTED}",
        ]

    @pytest.mark.asyncio
    async def test_a_device_whose_interface_is_gone_and_one_of_a_trial(self) -> None:
        host = _host()
        host.rx.add("ottoifb77")
        host.rx.add("ottotry2")
        report = await _read(host)
        assert [(e.netdev, e.way) for e in report.entries] == [
            ("ottoifb77", None),
            ("ottotry2", None),
        ]
        assert not [c for c in host.commands if "ottoifb77" in c or "ottotry2" in c]

    @pytest.mark.asyncio
    async def test_a_device_that_goes_after_it_was_listed(self) -> None:
        """With its redirect it leaves nothing. Without, everything received is lost."""
        for left, words in (
            ([], []),
            (["*"], ["a redirect to a device that is gone"]),
        ):
            host = _host()
            host.rx.install("ottoifb3", "eth1")

            def goes(host: ReceiveHost = host, left: list[str] = left) -> None:
                host.rx.ifbs.clear()
                host.rx.hooks["eth1"] = left

            host.timers.when(IP_LINKS, goes, after=True)
            entries = (await _read(host)).entries
            assert [entry.leftover for entry in entries] == words
            assert all("everything it receives is lost" in entry.warning for entry in entries)

    @pytest.mark.asyncio
    async def test_a_timer_that_matches_nothing(self) -> None:
        """An unmarked tree may be what it is for, so it does not say that nothing is there."""
        host = _host()
        _put(host, "eth2", UNMARKED)
        _timer(host, "eth2", Way.OUT)
        _timer(host, "eth1", Way.IN, PORT)
        report = await _read(host)
        assert report.entries == (
            HostImpairment(
                netdev="eth1", way=Way.IN, selector=PORT, timer_seen=True, leftover=NO_MATCH
            ),
            HostImpairment(netdev="eth2", way=Way.OUT, timer_seen=True, leftover=NO_MATCH),
        )
        assert str(report).splitlines() == [
            "test1@eth1  in: leftover",
            f"  in  5201/tcp  leftover: {NO_MATCH} (timer seen)",
            f"test1@eth2  out: leftover: {NO_MATCH} (timer seen)",
        ]

    @pytest.mark.asyncio
    async def test_a_timer_of_the_whole_beside_the_ports_of_one_way(self) -> None:
        """The row of the interface names both; neither hides the other."""
        host = _host()
        _leave(host, "eth1", "scoped")
        _timer(host, "eth1", Way.OUT)
        assert str(await _read(host)).splitlines() == [
            f"test1@eth1  out: leftover: {NO_MATCH} (timer seen); port-scoped (1)",
            "  out  5201/tcp  delay 50ms",
        ]

    @pytest.mark.asyncio
    async def test_a_timer_of_the_other_way_or_scope_does_not_match(self) -> None:
        host = _host()
        _leave(host, "eth1")
        _timer(host, "eth1", Way.IN)
        _timer(host, "eth1", Way.OUT, PORT)
        report = await _read(host)
        assert [(e.way, e.selector, e.timer_seen, e.leftover) for e in report.entries] == [
            (Way.OUT, None, False, ""),
            (Way.OUT, PORT, True, NO_MATCH),
            (Way.IN, None, True, NO_MATCH),
        ]

    @pytest.mark.asyncio
    async def test_two_leftovers_of_one_place_are_one_entry(self) -> None:
        host = _host()
        _leave(host, "eth1", "guard alone")
        _timer(host, "eth1", Way.OUT)
        _timer(host, "eth1", Way.OUT)
        (entry,) = (await _read(host)).entries
        assert entry.leftover == f"a guard with no impairment behind it; {NO_MATCH}"
        assert entry.timer_seen


class TestOneInterface:
    @pytest.mark.asyncio
    async def test_only_that_one_is_shown_and_a_device_of_ottos_by_its_name(self) -> None:
        host = _host()
        _leave(host, "eth1")
        _leave(host, "eth2")
        host.rx.add("ottoifb77")
        for netdev in ("eth2", "ottoifb77"):
            report = await _read(host, netdev)
            assert ([e.netdev for e in report.entries], report.interface) == ([netdev], netdev)

    @pytest.mark.asyncio
    async def test_one_with_nothing_on_it_is_named(self) -> None:
        host = _host()
        _leave(host, "eth1")
        assert str(await _read(host, "eth9")) == "no impairments of otto's were found on eth9"

    @pytest.mark.asyncio
    async def test_a_failed_read_elsewhere_is_said_and_nothing_is_claimed(self) -> None:
        host = _host(refused={"tc qdisc show dev eth1": 1})
        _leave(host, "eth1")
        report = await _read(host, "eth9")
        assert report.entries == ()
        assert str(report).startswith("test1/eth1 could not be read: ")
        assert "were found" not in str(report)


class TestWhatCannotBeRead:
    @pytest.mark.asyncio
    async def test_one_interface_does_not_hide_the_others(self) -> None:
        host = _host(refused={"tc qdisc show dev eth1": 1, "tc qdisc show dev ottoifb2": 1})
        for netdev in ("eth1", "eth2"):
            _leave(host, netdev)
            _timer(host, netdev, Way.OUT)
        host.rx.install("ottoifb2", "eth0")
        _timer(host, "eth0", Way.IN)
        report = await _read(host)
        assert [(e.netdev, e.leftover) for e in report.entries] == [
            ("eth0", f"otto's device ottoifb2, whose use could not be determined; {UNKNOWN}"),
            ("eth1", UNKNOWN),
            ("eth2", ""),
        ]
        assert [said.partition(": ")[0] for said in report.unread] == [
            "test1/eth1 could not be read",
            "test1/eth0 (in) could not be read",
        ]
        assert str(report).splitlines()[-2:] == list(report.unread)

    @pytest.mark.asyncio
    async def test_a_tree_the_impairer_cannot_judge_is_said_once(self, monkeypatch) -> None:
        def odd(_self: NetEmImpairer, **_outputs: object) -> ScopedState:
            raise ValueError("cannot read 'odd'")

        monkeypatch.setattr(NetEmImpairer, "parse_scoped", odd)
        host = _host()
        _leave(host, "eth1")
        host.rx.install("ottoifb2", "eth0")
        assert (await _read(host)).unread == (
            "test1/eth1 could not be read: cannot read 'odd'",
            "test1/eth0 (in) could not be read: cannot read 'odd'",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [1, -1, 127], ids=["refused", "lost", "missing"])
    async def test_one_listing_leaves_the_other(self, status: int) -> None:
        """An account without ``tc`` is a failed read here, not an interface with nothing."""
        for failing, way, said in (
            (ALL_QDISCS_COMMAND, Way.OUT, "could not say which interfaces send through"),
            (IP_LINKS, Way.IN, "could not list otto's devices"),
        ):
            test1 = await _linked(expire=60)
            test1.refused = {failing: status}
            report = await _read(test1)
            (unread,) = report.unread
            assert unread.startswith(f"test1 {said}")
            assert failing in unread
            assert unread.count("test1: ") == 0
            assert {e.way: (e.params, e.leftover) for e in report.entries} == {
                way: (None, UNKNOWN),
                next(w for w in Way if w is not way): (D50, ""),
            }

    @pytest.mark.asyncio
    async def test_a_record_of_the_qdiscs_without_a_device_is_a_failed_listing(self) -> None:
        """Beside good ones too: the tree it is about would be missing from the answer."""
        cut = "qdisc netem 6f74: root delay 50ms"
        for before in ("", "qdisc noqueue 0: dev lo root refcnt 2 \n"):
            test1 = await _linked()
            _printing(test1, ALL_QDISCS_COMMAND, lambda _said, text=before + cut: text)
            report = await _read(test1)
            assert [(e.way, e.params) for e in report.entries] == [(Way.IN, D50)]
            (unread,) = report.unread
            assert unread.startswith("test1 could not say which interfaces send through")
            assert repr(cut) in unread

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "line",
        [
            "Dump was interrupted and may be inconsistent.",
            "9: ottoifb3: <BROADCAST,NOARP,UP> mtu 1500 qdisc netem state UNKNOWN qle",
            "9: eth9: <UP> mtu 1500 qlen unknown\\    link/ether 52:54:00:12:34:56",
        ],
        ids=["no record", "cut off before the address", "no number"],
    )
    async def test_a_line_of_the_devices_that_does_not_parse_is_a_failed_listing(
        self, line: str
    ) -> None:
        test1 = await _linked()
        _printing(test1, IP_LINKS, lambda said: f"{said}{line}\n")
        report = await _read(test1)
        assert [(e.way, e.params) for e in report.entries] == [(Way.OUT, D50)]
        (unread,) = report.unread
        assert unread.startswith("test1 could not list otto's devices")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("said", "good"),
        [
            ("Dump was interrupted and may be inconsistent.\n", False),
            ("qdisc netem 6f74: dev eth1\n", False),
            ("qdisc netem 40: dev eth1 parent", False),
            ("qdisc noqueue 0: dev root", False),
            ("qdisc noqueue 0: dev lo root refcnt 2 \nDump was interrupted and may be i", False),
            ("qdisc noqueue 0: dev lo root refcnt 2 \nqd", False),
            ("", True),
        ],
        ids=[
            "no record",
            "no place",
            "no parent",
            "a name that is no place",
            "interrupted",
            "the start of a record",
            "nothing",
        ],
    )
    async def test_a_listing_of_the_qdiscs_that_says_too_little(
        self, said: str, good: bool
    ) -> None:
        """Nothing at all is an answer: a kernel does not list a device's built-in qdisc."""
        host = _host()
        _printing(host, ALL_QDISCS_COMMAND, lambda _said: said)
        report = await _read(host)
        assert report.entries == ()
        assert (report.unread == ()) == good
        assert ("were found" in str(report)) == good

    @pytest.mark.asyncio
    async def test_a_listing_of_no_device_at_all_is_a_failed_one(self) -> None:
        """Every host has ``lo``."""
        host = _host()
        _printing(host, IP_LINKS, lambda _said: "")
        (unread,) = (await _read(host)).unread
        assert unread.startswith("test1 could not list otto's devices")

    @pytest.mark.asyncio
    async def test_the_second_listing_of_the_devices_is_as_strict(self) -> None:
        """A device seen in the first is not dropped because its line in the second is cut."""
        host = _host()
        host.rx.install("ottoifb3", "eth1")
        _leave(host, "ottoifb3")
        _printing(host, IP_LINKS, lambda said: said[: said.rindex("link/ether")], nth=2)
        report = await _read(host)
        (entry,) = report.entries
        assert entry.leftover == "otto's device ottoifb3, whose use could not be determined"
        (unread,) = report.unread
        assert unread.startswith("test1/eth1 (in) could not be read: ")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "said",
        [
            "Dump was interrupted.\n",
            "qdisc netem 6f74:",
            "qdisc fq_codel 0: root refcnt 2 limit 10240p\nq",
            "qdisc fq_codel 0: root refcnt 2 limit 10240p\nqdisc",
            "qdisc fq_codel 0: root refcnt 2 limit 10240p\nDump was interrupted and may be",
        ],
        ids=["no record", "no place", "a letter", "a word", "interrupted"],
    )
    @pytest.mark.parametrize(
        ("command", "where"),
        [
            ("tc qdisc show dev eth2", "test1/eth2"),
            ("tc qdisc show dev ottoifb3", "test1/eth1 (in)"),
            ("tc qdisc show dev eth1", "test1/eth1 (in)"),
        ],
        ids=["what is sent", "otto's device", "the hook"],
    )
    async def test_the_read_of_one_device_that_says_too_little_is_a_failed_one(
        self, command: str, where: str, said: str
    ) -> None:
        host = _host()
        _leave(host, "eth2")
        host.rx.install("ottoifb3", "eth1")
        _leave(host, "ottoifb3")
        _printing(host, command, lambda _said: said)
        report = await _read(host)
        (unread,) = report.unread
        assert unread.startswith(f"{where} could not be read: ")
        assert len([e for e in report.entries if e.params == D50]) == 1, "the other one"
        assert "nothing is redirected" not in str(report)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("before", ["", redirect_text("ottoifb3")], ids=["alone", "after one"])
    async def test_filters_that_are_none_are_a_failed_read(self, before: str) -> None:
        """Beside otto's own root they would make a tree of otto's look like somebody else's."""
        host = _host()
        _leave(host, "eth2", "scoped")
        host.rx.install("ottoifb3", "eth1")
        for command in (
            "tc filter show dev eth2 parent 1:",
            "tc filter show dev eth1 parent ffff:",
        ):
            _printing(host, command, lambda _said: f"{before}Dump was interrupted.\n")
        report = await _read(host)
        assert [said.partition(": ")[0] for said in report.unread] == [
            "test1/eth2 could not be read",
            "test1/eth1 (in) could not be read",
        ]

    @pytest.mark.asyncio
    async def test_filters_on_a_root_that_ottos_cannot_be_are_not_asked_for(self) -> None:
        host = _host()
        _put(host, "eth2", ROOT_LINE.replace("bands 11", "bands 5"))
        _printing(host, "tc filter show dev eth2 parent 1:", lambda _said: "filter cut\n")
        report = await _read(host)
        assert (report.entries, report.unread) == ((), ())

    @pytest.mark.asyncio
    async def test_an_interface_whose_name_would_end_a_line_or_the_first_half(self) -> None:
        test1 = await _linked()
        test1.netdevs += ["data\u2028blue", "data\\blue"]
        report = await _read(test1)
        assert report.unread == ()
        assert [e.way for e in report.entries] == [Way.OUT, Way.IN]

    @pytest.mark.asyncio
    async def test_two_listings_that_do_not_parse_are_an_error_of_ottos(self) -> None:
        host = _host()
        for command in (ALL_QDISCS_COMMAND, IP_LINKS):
            _printing(host, command, lambda _said: "qdisc cut\n")
        with pytest.raises(LinkCommandFailedError, match="test1") as failed:
            await _read(host)
        assert ALL_QDISCS_COMMAND in str(failed.value)
        assert IP_LINKS in str(failed.value)

    @pytest.mark.asyncio
    async def test_the_lab_reads_such_a_listing_as_before(self) -> None:
        host = _host()
        _printing(host, ALL_QDISCS_COMMAND, lambda said: f"{said}qdisc cut\n")
        _printing(host, IP_LINKS, lambda said: f"{said}cut\n9: eth9: <UP> mtu 1500\n")
        assert set(await read_all_qdiscs(host)) == {"lo", "eth0", "eth1"}
        assert set(await read_links(host)) == {"lo", "eth0", "eth1", "eth9"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [asyncssh.ConnectionLost("Connection lost"), asyncio.TimeoutError(), OSError("no route")],
        ids=["asyncssh", "timeout", "os"],
    )
    @pytest.mark.parametrize(
        ("command", "start", "left"),
        [
            ("tc qdisc show dev eth1.100", "test1/eth1.100 could not be read: ", [Way.IN]),
            (f"tc qdisc show dev {IFB}", "test1/eth1.100 (in) could not be read: ", [Way.OUT]),
            (ALL_QDISCS_COMMAND, "test1 could not say which interfaces", [Way.IN]),
            (IP_LINKS, "test1 could not list otto's devices", [Way.OUT]),
            (IMPAIR_PS_COMMAND, "test1 could not list its expire timers: ", list(Way)),
        ],
        ids=["a candidate", "a device", "the qdiscs", "the devices", "the timers"],
    )
    async def test_a_connection_that_ends_leaves_what_was_read(
        self, command: str, start: str, left: list[Way], error: Exception
    ) -> None:
        test1 = await _linked()
        _lost(test1, command, error)
        report = await _read(test1)
        assert test1.timers.before == [], "the premise"
        assert [e.way for e in report.entries if e.params == D50] == left
        (unread,) = report.unread
        assert unread.startswith(start)
        assert str(error) in unread
        assert not unread.rstrip().endswith(":"), "an error without a text is named by its type"

    @pytest.mark.asyncio
    async def test_a_connection_that_never_comes_up_is_unreachable(self) -> None:
        host = _host()
        for command in (ALL_QDISCS_COMMAND, IP_LINKS):
            _lost(host, command, asyncssh.PermissionDenied("Permission denied"))
        with pytest.raises(LinkHostUnreachableError, match="test1: Permission denied"):
            await _read(host)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command",
        [
            ALL_QDISCS_COMMAND,
            "tc qdisc show dev eth1.100",
            IP_LINKS,
            f"tc qdisc show dev {IFB}",
            IMPAIR_PS_COMMAND,
        ],
    )
    async def test_a_bug_or_a_forced_stop_is_no_failed_read(self, command: str) -> None:
        for error in (
            KeyError("a bug"),
            NotImplementedError("a bug"),
            HostLoopForcedError("test1", loop=asyncio.get_running_loop()),
            HostLoopError(
                "test1", owner=asyncio.get_running_loop(), caller=asyncio.get_running_loop()
            ),
        ):
            test1 = await _linked()
            _lost(test1, command, error)
            with pytest.raises(type(error)) as raised:
                await _read(test1)
            assert raised.value is error

    def test_the_list_of_the_errors_over_an_event_loop_is_complete(self) -> None:
        """They are about how otto is used, so none of them is a failed read."""
        defined = {
            cls
            for cls in vars(loop_owner).values()
            if isinstance(cls, type)
            and issubclass(cls, Exception)
            and cls.__module__ == loop_owner.__name__
        }
        assert set(LOOP_ERRORS) == defined

    @pytest.mark.asyncio
    async def test_what_a_host_said_in_several_lines_is_one_sentence(self) -> None:
        said = "RTNETLINK answers: No\nWe have an error\n\n"
        host = _host(refused={ALL_QDISCS_COMMAND: 2, "tc qdisc show dev ottoifb2": 2}, refusal=said)
        host.rx.install("ottoifb2", "eth0")
        report = await _read(host)
        assert str(report).splitlines()[-2:] == list(report.unread)
        assert len(report.unread) == 2
        assert all(said.endswith("answers: No We have an error") for said in report.unread)

    @pytest.mark.asyncio
    async def test_the_timers_leave_the_impairments(self) -> None:
        test1 = await _linked(expire=60)
        test1.timers.ps_fails = True
        report = await _read(test1)
        assert [(e.params, e.timer_seen) for e in report.entries] == [(D50, False)] * 2
        (unread,) = report.unread
        assert unread.startswith("test1 could not list its expire timers: ps could not")

    @pytest.mark.asyncio
    async def test_a_host_that_goes_half_way_gives_what_it_had_said(self) -> None:
        test1 = await _linked()
        test1.timers.when(IP_LINKS, lambda: setattr(test1.timers, "down", True))
        report = await _read(test1)
        assert [(e.way, e.params) for e in report.entries] == [(Way.OUT, D50)]
        assert len(report.unread) == 2, "the devices and the timers"

    @pytest.mark.asyncio
    async def test_both_listings_refused_is_an_error_that_says_both(self) -> None:
        host = _host(refused={ALL_QDISCS_COMMAND: 127, IP_LINKS: 1})
        with pytest.raises(LinkCommandFailedError) as failed:
            await _read(host)
        said = str(failed.value)
        assert said.index(ALL_QDISCS_COMMAND) < said.index(IP_LINKS)
        assert IMPAIR_PS_COMMAND not in host.commands, "an answer to it would not count"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("silent", "refused", "error"),
        [
            (ALL_QDISCS_COMMAND, IP_LINKS, LinkHostUnreachableError),
            (IP_LINKS, ALL_QDISCS_COMMAND, LinkCommandFailedError),
        ],
        ids=["the first is silent", "the first is refused"],
    )
    async def test_of_two_failed_listings_the_first_names_the_error(
        self, silent: str, refused: str, error: type[Exception]
    ) -> None:
        host = _host(refused={refused: 1}, refusal="nope")
        _lost(host, silent, asyncssh.ConnectionLost("gone"))
        with pytest.raises(error) as failed:
            await _read(host)
        assert "gone" in str(failed.value)
        assert "nope" in str(failed.value)

    @pytest.mark.asyncio
    async def test_a_host_that_does_not_answer_is_unreachable(self) -> None:
        host = _host()
        host.timers.down = True
        with pytest.raises(LinkHostUnreachableError, match="test1"):
            await _read(host)

    @pytest.mark.asyncio
    async def test_a_bare_error_of_the_host_stack_gets_a_name(self, monkeypatch) -> None:
        async def dead(_self: ReceiveHost, _cmd: str, **_kw: object) -> CommandResult:
            raise RuntimeError("the session is dead")

        monkeypatch.setattr(ReceiveHost, "exec", dead)
        with pytest.raises(LinkCommandFailedError, match="test1: the session is dead"):
            await _read(_host())


class TestARefusal:
    @pytest.mark.asyncio
    async def test_a_host_without_the_flag_is_sent_nothing(self) -> None:
        host = _host(netem_capable=False)
        for dry_run in (False, True):
            with (
                active_context(dry_run=dry_run),
                pytest.raises(ImpairmentRefusedError, match="pass netem_capable=True"),
            ):
                await _read(host)
        assert host.commands == []

    @pytest.mark.asyncio
    async def test_an_impairer_whose_trees_cannot_be_found_is_named(self) -> None:
        register_impairer("sends-only", SendsOnly, overwrite=True)
        host = _host(impairer="sends-only")
        with pytest.raises(ImpairmentRefusedError, match=r"'sends-only'.*supports_host_scan"):
            await _read(host)
        assert host.commands == []

    def test_a_host_without_an_impairer_is_refused_by_the_same_class(self) -> None:
        with pytest.raises(ImpairmentRefusedError, match="has no impairer support") as refused:
            impairer_for(_host(impairer=""))
        assert isinstance(refused.value, OttoError)
        assert isinstance(refused.value, ValueError)


@pytest.mark.asyncio
async def test_a_dry_run_reads_nothing() -> None:
    host = _host()
    with active_context(dry_run=True):
        report = await _read(host, "eth1")
    assert host.commands == []
    assert report.dry_run
    assert str(report) == (
        "dry run — no command was sent to test1, so its impairments were not read"
    )


class Wired(UnixHost):
    """A real unix host whose commands a model answers."""

    model: ReceiveHost
    closed = False

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:  # type: ignore[override]
        return await self.model.exec(cmd, timeout)

    async def close(self) -> None:
        self.closed = True


class Loud(Wired):
    """A project's own host class, which adds to what the stock verb reports."""

    @cli_exposed(output_dir=False, dry_run_preview=True)
    async def impairments(self, *, interface: Interface = None) -> HostImpairments:
        report = await super().impairments(interface=interface)
        assert report.host_id == self.id
        typer.echo("asked")
        return report


def _wired(model: ReceiveHost, cls: type[Wired] = Wired, **kw: Any) -> Wired:
    host = cls(ip="10.0.0.1", element=Element(name="test1"), **{"netem_capable": True, **kw})
    model.id = host.id
    host.model = model
    return host


class TestAUnixHost:
    @pytest.mark.asyncio
    async def test_one_built_in_python_reaches_the_link_code(self) -> None:
        """No lab and no run: only the host."""
        model = _host()
        _leave(model, "eth1")
        report = await _wired(model).impairments()
        assert str(report) == "test1@eth1  out: delay 50ms"

    @pytest.mark.asyncio
    async def test_one_without_the_flag_says_what_to_pass(self) -> None:
        with pytest.raises(ImpairmentRefusedError, match="pass netem_capable=True"):
            await _wired(_host(), netem_capable=False).impairments()

    @staticmethod
    def _cli(host: Wired, *args: str, exits: int = 0, dry_run: bool = False) -> str:
        with (
            active_context(dry_run=dry_run),
            patch("otto.fleet.get_host", return_value=host),
            patch("otto.cli.expose.host_class_for_id", return_value=type(host)),
        ):
            result = runner.invoke(host_app, ["test1", "impairments", *args])
        assert result.exit_code == exits, result.output
        return result.output

    def test_the_command_prints_the_report(self) -> None:
        model = _host()
        _leave(model, "eth1", "guarded")
        _leave(model, "data[1]", "scoped")
        host = _wired(model)
        said = self._cli(host)
        assert host.closed
        assert said.splitlines()[:3] == [
            "test1@data[1]  out: port-scoped (1)",
            "  out  5201/tcp  delay 50ms",
            "test1@eth1  out: delay 50ms",
        ]
        assert "IPv4 packets with options" in said.splitlines()[3], "it is not folded"
        assert self._cli(host, "-i", "eth1") == self._cli(host, "--interface", "eth1")
        assert "data[1]" not in self._cli(host, "-i", "eth1")

    def test_a_report_with_a_failed_read_is_still_an_answer(self) -> None:
        model = _host(refused={IP_LINKS: 1})
        assert "could not list otto's devices" in self._cli(_wired(model))

    def test_the_command_of_a_dry_run_says_that_nothing_was_read(self) -> None:
        model = _host()
        said = self._cli(_wired(model), dry_run=True)
        assert said.startswith("dry run — no command was sent to test1")
        assert model.commands == []

    def test_a_class_of_a_project_adds_to_the_verb(self) -> None:
        model = _host()
        _leave(model, "eth1")
        said = self._cli(_wired(model, Loud), "-i", "eth1")
        assert said == "asked\ntest1@eth1  out: delay 50ms\n"

    def test_the_errors_reach_the_command_line_as_they_are(self) -> None:
        """The class is what decides how ``otto`` shows an error."""
        both = {ALL_QDISCS_COMMAND: 1, IP_LINKS: 1}
        for host, error in (
            (_wired(_host(), netem_capable=False), ImpairmentRefusedError),
            (_wired(_host(refused=both)), LinkCommandFailedError),
        ):
            with (
                active_context(),
                patch("otto.fleet.get_host", return_value=host),
            ):
                result = runner.invoke(host_app, ["test1", "impairments"])
            assert type(result.exception) is error
            assert host.closed

    def test_the_help_offers_one_interface(self) -> None:
        flat = " ".join(self._cli(_wired(_host()), "--help").split())
        assert "List otto's impairments on this host's interfaces" in flat
        assert "--interface" in flat
        assert "-i" in flat.split()

    def test_the_menu_and_a_tab_offer_it_on_a_unix_host_only(self, monkeypatch) -> None:
        classes = {"host_classes_by_id": {"u1": "unix", "z1": "zephyr"}}
        monkeypatch.setattr("otto.registry.get_completion_names", lambda: classes)
        group = HostGroup(name="host")

        def tab(host_id: str) -> Any:
            return SimpleNamespace(resilient_parsing=True, params={"host_id": host_id}, parent=None)

        offering = [i for i in ("u1", "z1") if "impairments" in group.list_commands(tab(i))]
        assert offering == ["u1"]
        verb = group.get_command(tab("u1"), "impairments")
        assert ["--interface", "-i"] in [param.opts for param in verb.params]

    def test_the_verb_reads_and_makes_no_output_directory(self) -> None:
        verb: Any = UnixHost.impairments
        assert (verb.__cli_output_dir__, verb.__cli_dry_run_preview__) == (False, True)
        assert list(inspect.signature(verb).parameters) == ["self", "interface"]
