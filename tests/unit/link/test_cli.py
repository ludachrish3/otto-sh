"""``otto link`` CLI: impair/repair/list/check rendering + completion.

Commands are plain ``async def`` leaves bridged by the leaf-invoke wrapper,
so these tests drive ``link_app`` through the production dispatch seam
(``DispatchRunner``) rather than a bare ``CliRunner``.
"""

import json
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, patch

import pytest
import typer
from rich import get_console

from otto.check import CheckHostUnreachableError, FeatureResult, UnmeasuredReason, Verdict
from otto.cli.link import _link_completer, link_app
from otto.cli.main import PENDING_SUBCMD_ARGS_KEY
from otto.config.completion_tree import serialize_tree
from otto.link import (
    AppliedPlacement,
    FlowDirection,
    ImpairmentParams,
    ImpairReport,
    LinkState,
    Placement,
)
from otto.link.check import LinkCheckHost, LinkCheckReport
from otto.link.model import Link, LinkEndpoint
from otto.link.params import Guard
from tests._fixtures.clickctx import chain
from tests._fixtures.dispatch import DispatchRunner
from tests._fixtures.fleet import DoubleLab
from tests._fixtures.literal_text import HOSTILE, assert_one_verbatim_line
from tests.conftest import active_context

from .test_manage_impair import INPATH, LINK, MGMT_LINK, _bed

runner = DispatchRunner()

IPV6_REFUSAL = (
    "refusing to impair 'eth1' on 'test1': otto's session (TCP port 22) arrives over IPv6, "
    "which the guard cannot exempt"
)
LOWER_DEVICE_REFUSAL = (
    "refusing to impair 'eth0[dataplane]' on 'gw': it is a lower device of 'eth0.100', "
    "which carries otto's session (TCP port 22); a guard cannot be trusted beneath it"
)


class TestImpairCommand:
    def test_happy_path_prints_placements(self) -> None:
        report = ImpairReport(
            link_id="lnk-abc",
            applied=[
                AppliedPlacement(
                    Placement("test1", "eth1.100", FlowDirection.A_TO_B),
                    ImpairmentParams(delay_ms=50.0),
                ),
            ],
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.impair_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["impair", "edge", "--delay", "50"])
        assert result.exit_code == 0, result.output
        assert "impaired lnk-abc" in result.output
        assert "test1/eth1.100" in result.output

    def test_no_param_options_is_usage_error(self) -> None:
        result = runner.invoke(link_app, ["impair", "edge"])
        assert result.exit_code == 2
        assert "at least one parameter option" in result.output

    def test_bad_unit_is_usage_error_2_not_1(self) -> None:
        result = runner.invoke(link_app, ["impair", "edge", "--rate", "10"])
        assert result.exit_code == 2
        assert "explicit unit" in result.output

    def test_known_failure_exits_1(self) -> None:
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch(
                "otto.link.manage.impair_link",
                AsyncMock(side_effect=ValueError(IPV6_REFUSAL)),
            ),
        ):
            result = runner.invoke(link_app, ["impair", "edge", "--delay", "50"])
        assert result.exit_code == 1
        assert "arrives over IPv6" in " ".join(result.output.split())

    def test_impair_prints_the_exempt_traffic_after_its_row(self) -> None:
        """An interface impaired behind a guard says what it keeps unimpaired."""
        exempt = Guard(source_ports=frozenset({22})).describe()
        report = ImpairReport(
            "lnk-abc",
            applied=[
                AppliedPlacement(
                    Placement("test1", "eth1", FlowDirection.A_TO_B),
                    ImpairmentParams(delay_ms=50.0),
                    exempt=exempt,
                )
            ],
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.impair_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["impair", "edge", "--delay", "50"])
        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        row = next(i for i, line in enumerate(lines) if line.startswith("impaired"))
        assert lines[row + 1] == f"  exempt on test1/eth1: {', '.join(exempt)}"


class TestRepairCommand:
    def test_neither_link_nor_all_exits_2(self) -> None:
        result = runner.invoke(link_app, ["repair"])
        assert result.exit_code == 2

    def test_both_link_and_all_exits_2(self) -> None:
        result = runner.invoke(link_app, ["repair", "edge", "--all"])
        assert result.exit_code == 2

    def test_repair_reads_the_unscoped_lab(self, monkeypatch) -> None:
        """``repair`` and ``repair --all`` act on the run's whole lab, past any scope.

        An impairment otto placed stays clearable after its link's hosts leave
        the run's scope. ``OttoContext.unscoped`` is a stand-in over a lab
        other than ``ctx.lab``, so the lab each library call is handed shows
        which one the command read.
        """
        from types import SimpleNamespace

        from otto.context import OttoContext
        from otto.labs.loader import Lab
        from otto.link import RepairAllReport, RepairReport

        whole = Lab(name="rig")
        monkeypatch.setattr(
            OttoContext,
            "unscoped",
            property(lambda _ctx: SimpleNamespace(lab=whole)),
            raising=False,
        )
        sweep = AsyncMock(return_value=RepairAllReport())
        one = AsyncMock(return_value=RepairReport("lnk-abc"))
        with (
            active_context(Lab(name="rig")),
            patch("otto.link.manage.repair_all", sweep),
            patch("otto.link.manage.repair_link", one),
        ):
            assert runner.invoke(link_app, ["repair", "--all"]).exit_code == 0
            assert runner.invoke(link_app, ["repair", "edge"]).exit_code == 0
        assert sweep.call_args.kwargs["lab"] is whole
        assert one.call_args.args[0] is whole

    def test_repair_all_failures_exit_1(self) -> None:
        from otto.link import RepairAllReport

        sweep = RepairAllReport(failures=["lnk-abc: host down"])
        with (
            active_context(),
            patch("otto.link.manage.repair_all", AsyncMock(return_value=sweep)),
        ):
            result = runner.invoke(link_app, ["repair", "--all"])
        assert result.exit_code == 1
        assert "lnk-abc: host down" in result.output

    def test_repair_all_names_skipped_links_without_failing(self) -> None:
        """A skip used to be a silent `continue`: a link carrying a foreign
        qdisc made `repair --all` print "repaired 0 link(s)", exit 0, and say
        nothing at all about the link it had declined to touch."""
        from otto.link import RepairAllReport

        sweep = RepairAllReport(
            skipped=["lnk-abc: test1/eth1.100 has a foreign qdisc otto did not create"]
        )
        with (
            active_context(),
            patch("otto.link.manage.repair_all", AsyncMock(return_value=sweep)),
        ):
            result = runner.invoke(link_app, ["repair", "--all"])
        assert result.exit_code == 0, result.output
        assert "skipped 1 link(s), interface(s) or host(s):" in result.output
        assert "foreign qdisc otto did not create" in result.output

    def test_repair_all_names_a_link_end_outside_the_lab_scope_without_failing(self) -> None:
        """#695: the loaded end was cleared; the far end is on a host this scope
        does not load. Named, and not a failure."""
        from otto.link import RepairAllReport, RepairReport
        from otto.link.placement import FlowDirection, Placement

        sweep = RepairAllReport(
            out_of_scope=[
                RepairReport(
                    "wire",
                    cleared=[Placement("test1", "bbeth-1350", FlowDirection.A_TO_B)],
                    outside=[Placement("bb1350-qemu", "eth0", FlowDirection.B_TO_A)],
                )
            ]
        )
        with (
            active_context(),
            patch("otto.link.manage.repair_all", AsyncMock(return_value=sweep)),
        ):
            result = runner.invoke(link_app, ["repair", "--all"])
        assert result.exit_code == 0, result.output
        assert "outside this lab scope 1 link(s)" in result.output
        assert "wire: cleared 1 placement(s); bb1350-qemu/eth0 is outside the loaded lab" in (
            result.output
        )

    def test_a_partial_repair_names_what_it_could_not_reach_and_exits_1(self) -> None:
        """ "I did not look" is not a clean bill of health.

        The headline is deliberately not a green "repaired" with a warning
        under it: the headline is the part an operator reads, and a repair that
        could not look at one end has not repaired the link.
        """
        from otto.link import RepairReport

        report = RepairReport(
            link_id="lnk-abc",
            cleared=[Placement("test1", "bbeth-1350", FlowDirection.A_TO_B)],
            unreachable=[
                "bb1350-qemu/eth0: link references host 'bb1350-qemu' not in the loaded lab"
            ],
        )
        with (
            active_context(),
            patch("otto.link.manage.repair_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["repair", "edge"])
        assert result.exit_code == 1, result.output
        assert "partially repaired" in result.output
        assert "test1/bbeth-1350" in result.output
        assert "could not reach" in result.output
        assert "bb1350-qemu/eth0" in result.output

    def test_a_fully_reached_repair_still_says_repaired_and_exits_0(self) -> None:
        """The discriminator for the test above: the partial rendering must not
        become the only rendering."""
        from otto.link import RepairReport

        report = RepairReport(
            link_id="lnk-abc",
            cleared=[Placement("test1", "bbeth-1350", FlowDirection.A_TO_B)],
        )
        with (
            active_context(),
            patch("otto.link.manage.repair_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["repair", "edge"])
        assert result.exit_code == 0, result.output
        assert "partially" not in result.output
        assert "repaired lnk-abc" in result.output


class TestListCommand:
    def test_rows_and_partial_scan_warning(self) -> None:
        from otto.link import DirectionState

        state = LinkState(
            link=LINK,
            impairable=True,
            unreachable=False,
            by_direction={
                FlowDirection.A_TO_B: DirectionState(whole=ImpairmentParams(delay_ms=50.0)),
                FlowDirection.B_TO_A: DirectionState(),
            },
        )
        down = LinkState(
            link=INPATH,
            impairable=True,
            unreachable=True,
            by_direction={FlowDirection.A_TO_B: None, FlowDirection.B_TO_A: None},
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.read_link_states", AsyncMock(return_value=[state, down])),
        ):
            result = runner.invoke(link_app, ["list"])
        assert result.exit_code == 0
        assert "delay 50ms" in result.output
        assert "partial scan" in result.output

    @staticmethod
    def _list_output(state: LinkState) -> str:
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.read_link_states", AsyncMock(return_value=[state])),
        ):
            result = runner.invoke(link_app, ["list"])
        assert result.exit_code == 0, result.output
        return result.output

    def test_a_guarded_direction_gets_an_exempt_row(self) -> None:
        """A direction whose tree holds a guard says what it keeps unimpaired, once."""
        exempt = Guard(source_ports=frozenset({22})).describe()
        output = self._list_output(
            LinkState(
                link=LINK,
                impairable=True,
                unreachable=False,
                by_direction={
                    FlowDirection.A_TO_B: DirectionState(
                        whole=ImpairmentParams(delay_ms=50.0),
                        exempt=exempt,
                        placement=Placement("test1", "eth1.100", FlowDirection.A_TO_B),
                    ),
                    FlowDirection.B_TO_A: DirectionState(),
                },
            )
        )
        assert f"  a->b exempt on test1/eth1.100: {', '.join(exempt)}" in output.splitlines()
        assert "b->a exempt" not in output

    def test_unimpairable_row_states_the_reason_once(self) -> None:
        """Every implicit link lands in this branch, so on a lab that declares
        no links the whole table used to be a column of bare `n/a`.

        Once, not in both direction cells: the refusals are full sentences
        naming a host and its lab data, and printing them twice on one
        soft-wrapped line is unreadable."""
        reason = "'local' is otto's own path to the bed"
        output = self._list_output(
            LinkState(
                link=LINK,
                impairable=False,
                unreachable=False,
                by_direction={},
                refusal=reason,
            )
        )
        assert f"not impairable: {reason}" in output
        assert output.count(reason) == 1
        assert "a->b: n/a" in output

    def test_brackets_in_user_data_survive_every_row(self) -> None:
        """`eth0[dataplane]` is a legal netdev name and rich reads `[dataplane]`
        as a style tag, printing `eth0` — an interface that does not exist, in
        the message whose only job is to name the one at fault.

        Nothing validates a link `name`, a host id or an interface against
        `[`. Same hazard as 1fbef92c, one column over; the negative control
        below is what keeps this from being a tautology."""
        bracketed = Link(
            a=LinkEndpoint(host="gw", interface="eth0[dataplane]"),
            b=LinkEndpoint(host="dut", interface="eth1"),
            name="wan[primary]",
        )
        output = self._list_output(
            LinkState(
                link=bracketed,
                impairable=False,
                unreachable=False,
                by_direction={},
                refusal="refusing to impair 'eth0[dataplane]' on 'gw' — [bold] mgmt",
            )
        )
        assert "wan[primary]" in output
        assert "eth0[dataplane]" in output
        assert "[bold] mgmt" in output

        # The partial-scan warning keeps markup ON — its emphasis is otto's own
        # — so its interpolated ids are escaped instead. Same exposure, other
        # remedy; both need proving.
        output = self._list_output(
            LinkState(
                link=bracketed,
                impairable=True,
                unreachable=True,
                by_direction={FlowDirection.A_TO_B: None, FlowDirection.B_TO_A: None},
            )
        )
        # On the WARNING line, not merely somewhere in the output — the row
        # above prints the same id through the markup=False path, and asserting
        # on the whole capture passes with the escape removed.
        (warning,) = [ln for ln in output.splitlines() if "partial scan" in ln]
        assert "wan[primary]" in warning

        # Negative control: rich really does eat these when markup is on.
        console = get_console()
        with console.capture() as cap:
            console.print("eth0[dataplane]", soft_wrap=True)
        assert "eth0[dataplane]" not in cap.get()

    def test_unimpairable_row_without_a_reason_prints_no_extra_row(self) -> None:
        """`refusal` defaults to None, and a LinkState built by anything but
        `read_link_state` (a third-party caller, a future backend) must not render
        the string `None` at the user — nor lose its row, which is why the
        `n/a` cells are asserted rather than just the absence of `None`."""
        output = self._list_output(
            LinkState(link=LINK, impairable=False, unreachable=False, by_direction={})
        )
        assert "a->b: n/a" in output
        assert "b->a: n/a" in output
        assert "not impairable" not in output
        assert "None" not in output


from otto.link import DirectionState, Selector


@pytest.mark.parametrize(
    ("verb", "said"),
    [
        ("repair", "Repair every static link and clear every impairment with otto's mark"),
        ("repair", "also one no link places"),
        ("list", "and otto's impairments that no link places"),
    ],
)
def test_the_help_says_that_impairments_outside_the_links_are_included(
    verb: str, said: str
) -> None:
    result = runner.invoke(link_app, [verb, "--help"])
    # The options are a table, so a sentence that wraps has its borders in it.
    assert said in " ".join(result.output.replace("│", " ").split())


class TestListUnnamedEnds:
    """An end with no interface is listed on the netdev its route names, or says why not."""

    @staticmethod
    def _list(lab) -> str:
        with patch("otto.fleet.get_lab", return_value=lab):
            result = runner.invoke(link_app, ["list"])
        assert result.exit_code == 0, result.output
        return result.output

    def test_resolved_end_shown_with_mark(self) -> None:
        from .test_manage_repair import BARE, WHOLE_MARKED, _two

        lab, *_ = _two(
            BARE,
            routes1={"10.10.210.12": "eth2"},
            routes2={"10.10.210.11": "eth2"},
            q1={"eth2": WHOLE_MARKED},
        )
        assert self._list(lab).splitlines() == [
            (
                f"{BARE.id}  test1@eth2 (resolved) <-> test2@eth2 (resolved)  via -  "
                "a->b: delay 50ms  b->a: -"
            )
        ]

    def test_unresolvable_row_kept_and_others_listed(self) -> None:
        from .test_manage_repair import BARE, _two

        lab, *_ = _two(BARE, routes2={"10.10.210.11": "eth2"})
        lab.links.append(LINK)
        lab.hosts["test1"].qdiscs["eth1.100"] = ""
        lab.hosts["test2"].qdiscs["eth1.200"] = ""
        lines = self._list(lab).splitlines()
        assert lines == [
            f"{BARE.id}  test1@- <-> test2@eth2 (resolved)  via -  a->b: unknown  b->a: -",
            (
                "  not placed (a->b): 'test1' declares no interface and 'ip route get "
                "10.10.210.12' gave no device there; declare interfaces on 'test1'"
            ),
            f"{LINK.id}  test1@eth1.100 <-> test2@eth1.200  via -  a->b: -  b->a: -",
        ]

    def test_named_end_row_unchanged(self) -> None:
        lab, test1, test2, _ = _bed()
        assert self._list(lab).splitlines() == [
            f"{LINK.id}  test1@eth1.100 <-> test2@eth1.200  via -  a->b: -  b->a: -"
        ]
        assert not any(c.startswith("ip route get") for c in test1.commands + test2.commands)

    def test_an_impairment_no_link_places_is_reported(self) -> None:
        from .test_manage_repair import BARE, WHOLE_MARKED, _two

        lab, *_ = _two(
            BARE,
            routes1={"10.10.210.12": "eth3"},
            routes2={"10.10.210.11": "eth2"},
            q1={"eth2": WHOLE_MARKED, "eth3": ""},
        )
        assert self._list(lab).splitlines()[-1] == (
            "test1/eth2 holds an impairment of otto's that no link places there: clear it "
            "with 'otto link repair --all'"
        )

    def test_repair_of_an_unresolved_end_exits_1_naming_it(self) -> None:
        from .test_manage_repair import HALF, WHOLE_MARKED, _two

        lab, *_ = _two(HALF, q1={"eth1.100": WHOLE_MARKED})
        with active_context(lab):
            result = runner.invoke(link_app, ["repair", "half"])
        assert result.exit_code == 1, result.output
        flat = " ".join(result.output.split())
        assert f"partially repaired {HALF.id}: cleared test1/eth1.100" in flat
        assert (
            "not placed: 'test2' declares no interface and 'ip route get 10.10.201.11' gave "
            "no device there; declare interfaces on 'test2'"
        ) in flat

    def test_impair_report_names_the_resolved_netdev(self) -> None:
        report = ImpairReport(
            link_id="lnk-abc",
            applied=[
                AppliedPlacement(
                    Placement("test1", "eth2", FlowDirection.A_TO_B, resolved=True),
                    ImpairmentParams(delay_ms=50.0),
                ),
            ],
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.impair_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["impair", "edge", "--delay", "50"])
        assert result.exit_code == 0, result.output
        assert "impaired lnk-abc a->b on test1/eth2 (resolved): delay 50ms" in result.output


class TestScopedCli:
    def test_impair_with_port_passes_selector(self) -> None:
        report = ImpairReport(link_id="lnk-abc", applied=[])
        mock = AsyncMock(return_value=report)
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.impair_link", mock),
        ):
            result = runner.invoke(
                link_app,
                ["impair", "edge", "--delay", "200", "--port", "5201", "--proto", "tcp"],
            )
        assert result.exit_code == 0, result.output
        assert mock.call_args.kwargs["selector"] == Selector(port=5201, proto="tcp")

    def test_impair_report_row_includes_selector(self) -> None:
        report = ImpairReport(
            link_id="lnk-abc",
            applied=[
                AppliedPlacement(
                    Placement("test1", "eth1.100", FlowDirection.A_TO_B),
                    ImpairmentParams(delay_ms=200.0),
                    Selector(port=5201, proto="tcp"),
                ),
            ],
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.impair_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["impair", "edge", "--delay", "200", "--port", "5201"])
        assert "test1/eth1.100: 5201/tcp delay 200ms" in result.output

    def test_proto_without_port_is_usage_error(self) -> None:
        result = runner.invoke(link_app, ["impair", "edge", "--delay", "1", "--proto", "tcp"])
        assert result.exit_code == 2
        assert "--proto needs --port" in result.output

    def test_bad_proto_is_usage_error(self) -> None:
        result = runner.invoke(
            link_app, ["impair", "edge", "--delay", "1", "--port", "80", "--proto", "icmp"]
        )
        assert result.exit_code == 2

    def test_impair_range_and_side_pass_one_selector(self) -> None:
        mock = AsyncMock(return_value=ImpairReport(link_id="lnk-abc", applied=[]))
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.impair_link", mock),
        ):
            result = runner.invoke(
                link_app,
                [
                    "impair",
                    "edge",
                    "--delay",
                    "5",
                    "--port",
                    "5000:5010",
                    "--proto",
                    "tcp",
                    "--side",
                    "dst",
                ],
            )
        assert result.exit_code == 0, result.output
        assert mock.call_args.kwargs["selector"] == Selector(
            port=5000, proto="tcp", end=5010, side="dst"
        )

    def test_bad_port_text_is_a_usage_error_naming_it(self) -> None:
        result = runner.invoke(link_app, ["impair", "edge", "--delay", "1", "--port", "5010:5000"])
        assert result.exit_code == 2
        assert "5010:5000" in result.output

    def test_side_without_port_is_a_usage_error(self) -> None:
        result = runner.invoke(link_app, ["impair", "edge", "--delay", "1", "--side", "dst"])
        assert result.exit_code == 2
        assert "--side needs --port" in result.output

    def test_bad_side_is_a_usage_error(self) -> None:
        result = runner.invoke(
            link_app, ["impair", "edge", "--delay", "1", "--port", "80", "--side", "both"]
        )
        assert result.exit_code == 2

    def test_collision_refusal_surfaces_as_a_failure(self) -> None:
        refusal = ValueError("5205/tcp collides with 5200:5220/tcp")  # short: Rich wraps at 80 cols
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.impair_link", AsyncMock(side_effect=refusal)),
        ):
            result = runner.invoke(
                link_app,
                ["impair", "edge", "--delay", "1", "--port", "5205", "--proto", "tcp"],
            )
        assert result.exit_code != 0
        assert "collides with 5200:5220/tcp" in result.output

    def test_repair_with_port_passes_selector(self) -> None:
        from otto.link import RepairReport

        mock = AsyncMock(return_value=RepairReport("lnk-abc"))
        with (
            active_context(),
            patch("otto.link.manage.repair_link", mock),
        ):
            result = runner.invoke(link_app, ["repair", "edge", "--port", "53", "--proto", "udp"])
        assert result.exit_code == 0, result.output
        assert mock.call_args.kwargs["selector"] == Selector(port=53, proto="udp")

    def test_repair_all_with_port_is_usage_error(self) -> None:
        result = runner.invoke(link_app, ["repair", "--all", "--port", "53"])
        assert result.exit_code == 2

    def test_repair_range_and_side_and_n_colon_n(self) -> None:
        from otto.link import RepairReport

        mock = AsyncMock(return_value=RepairReport("lnk-abc"))
        with (
            active_context(),
            patch("otto.link.manage.repair_link", mock),
        ):
            result = runner.invoke(
                link_app, ["repair", "edge", "--port", "5000:5010", "--side", "src"]
            )
            assert result.exit_code == 0, result.output
            assert mock.call_args.kwargs["selector"] == Selector(port=5000, end=5010, side="src")
            result = runner.invoke(link_app, ["repair", "edge", "--port", "5000:5000"])
            assert mock.call_args.kwargs["selector"] == Selector(port=5000)

    def test_repair_side_without_port_is_a_usage_error(self) -> None:
        result = runner.invoke(link_app, ["repair", "edge", "--side", "dst"])
        assert result.exit_code == 2
        assert "--side needs --port" in result.output

    def test_list_renders_selector_rows_and_foreign(self) -> None:
        scoped = LinkState(
            link=LINK,
            impairable=True,
            unreachable=False,
            by_direction={
                FlowDirection.A_TO_B: DirectionState(
                    scoped={
                        Selector(port=5201, proto="tcp"): ImpairmentParams(delay_ms=200.0),
                        Selector(port=53, proto="udp"): ImpairmentParams(loss_pct=5.0),
                    }
                ),
                FlowDirection.B_TO_A: DirectionState(foreign=True),
            },
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.read_link_states", AsyncMock(return_value=[scoped])),
        ):
            result = runner.invoke(link_app, ["list"])
        assert result.exit_code == 0, result.output
        assert "a->b: port-scoped (2)" in result.output
        assert "b->a: foreign qdisc — not otto's" in result.output
        assert "  a->b  53/udp  loss 5%" in result.output
        assert "  a->b  5201/tcp  delay 200ms" in result.output
        # rows sort by (port, last, proto, side): 53/udp before 5201/tcp, not insertion order
        assert result.output.index("53/udp") < result.output.index("5201/tcp")

    def test_list_rows_sort_by_port_then_last_then_proto_then_side(self) -> None:
        scoped = LinkState(
            link=LINK,
            impairable=True,
            unreachable=False,
            by_direction={
                FlowDirection.A_TO_B: DirectionState(
                    scoped={
                        Selector(port=6000, proto="tcp"): ImpairmentParams(delay_ms=1.0),
                        Selector(port=5000, end=5010, side="src"): ImpairmentParams(delay_ms=2.0),
                        Selector(port=5000, side="dst"): ImpairmentParams(delay_ms=3.0),
                    }
                ),
            },
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.read_link_states", AsyncMock(return_value=[scoped])),
        ):
            result = runner.invoke(link_app, ["list"])
        assert result.exit_code == 0, result.output
        out = result.output
        assert out.index("5000 dst") < out.index("5000:5010 src") < out.index("6000/tcp")

    def test_list_distinguishes_a_failed_read_from_an_unreachable_host(self) -> None:
        """ "?" and "!" are different news and get different summary lines.

        A host that answered and failed the read must not be listed under
        "could not fully read" — that is the network-fault story, and it is
        the wrong place to send someone whose host simply has no working tc.
        """
        broken = LinkState(
            link=LINK,
            impairable=True,
            unreachable=False,
            by_direction={FlowDirection.A_TO_B: None},
            read_errors={
                FlowDirection.A_TO_B: ("'tc qdisc show dev eth1.100' failed on 'test1': not found")
            },
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.read_link_states", AsyncMock(return_value=[broken])),
        ):
            result = runner.invoke(link_app, ["list"])
        assert result.exit_code == 0, result.output
        assert "a->b: !" in result.output
        assert "read failed (a->b): 'tc qdisc show dev eth1.100' failed on 'test1'" in result.output
        assert "host reachable, read command failed" in result.output
        assert "partial scan" not in result.output

    def test_list_gives_each_direction_its_own_cell_and_story(self) -> None:
        """One endpoint down, the other's tc broken — the shape a link-wide
        read_error string could not render: `unreachable` is per LINK, so it
        claimed "?" for both cells."""
        mixed = LinkState(
            link=LINK,
            impairable=True,
            unreachable=True,
            by_direction={FlowDirection.A_TO_B: None, FlowDirection.B_TO_A: None},
            read_errors={FlowDirection.B_TO_A: "'tc qdisc show' failed on 'test2': nope"},
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.read_link_states", AsyncMock(return_value=[mixed])),
        ):
            result = runner.invoke(link_app, ["list"])
        assert result.exit_code == 0, result.output
        assert "a->b: ?  b->a: !" in result.output
        assert "read failed (b->a): 'tc qdisc show' failed on 'test2'" in result.output
        # Both summary lines fire — the link really is both things at once.
        assert "partial scan" in result.output
        assert "host reachable, read command failed" in result.output

    def test_list_prints_a_whole_link_read_failure_once_not_per_direction(self) -> None:
        """Placement resolution failing records the SAME message under both
        directions; these are full sentences and one of them is enough."""
        both = LinkState(
            link=LINK,
            impairable=True,
            read_errors={
                FlowDirection.A_TO_B: "'ip -o addr show' failed on 'test1': nope",
                FlowDirection.B_TO_A: "'ip -o addr show' failed on 'test1': nope",
            },
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.read_link_states", AsyncMock(return_value=[both])),
        ):
            result = runner.invoke(link_app, ["list"])
        assert result.output.count("ip -o addr show' failed on 'test1'") == 1
        assert "read failed (a->b, b->a):" in result.output

    def test_list_still_marks_an_unreachable_host_with_a_question_mark(self) -> None:
        gone = LinkState(
            link=LINK,
            impairable=True,
            unreachable=True,
            by_direction={FlowDirection.A_TO_B: None},
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.read_link_states", AsyncMock(return_value=[gone])),
        ):
            result = runner.invoke(link_app, ["list"])
        assert "a->b: ?" in result.output
        assert "partial scan" in result.output
        assert "read failed" not in result.output


def _check_host(
    host_id: str = "test1", *, sandbox: list[FeatureResult] | None = None
) -> LinkCheckHost:
    return LinkCheckHost(
        host_id=host_id,
        placements=[Placement(host_id, "eth1.100", FlowDirection.A_TO_B)],
        fingerprint=None,
        range_labels={},
        sandbox=list(sandbox) if sandbox is not None else [],
        live=[],
        swept=[],
    )


def _check_report(
    *,
    hosts: list[LinkCheckHost] | None = None,
    features: list[str] | None = None,
    refusal: str | None = None,
    refusal_hint: str | None = None,
    dry_run_plan: list[str] | None = None,
    live_swept: list[str] | None = None,
) -> LinkCheckReport:
    hosts = hosts if hosts is not None else []
    # `link_sections` builds one row per `features` entry, looking each up by
    # name in the host's sandbox results — so a report whose `features` don't
    # name the rows a test put in `hosts` renders every row as the row-less
    # "n/a", the exact trap this default guards against.
    if features is None:
        named = list(dict.fromkeys(r.feature for h in hosts for r in h.sandbox))
        features = named or ["read-back"]
    return LinkCheckReport(
        link_id="lnk-abc",
        link_name="edge",
        live_requested=False,
        features=features,
        hosts=hosts,
        refusal=refusal,
        refusal_hint=refusal_hint,
        dry_run_plan=dry_run_plan if dry_run_plan is not None else [],
        live_swept=live_swept if live_swept is not None else [],
    )


class TestCheckCommand:
    def test_check_all_pass_exits_0_and_prints_the_table(self) -> None:
        host = _check_host(sandbox=[FeatureResult("read-back", Verdict.PASS)])
        report = _check_report(hosts=[host])
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge"])
        assert result.exit_code == 0, result.output
        assert "read-back" in result.output
        assert "pass" in result.output
        assert "test1" in result.output

    def test_check_any_fail_exits_1(self) -> None:
        host = _check_host(sandbox=[FeatureResult("delay", Verdict.FAIL)])
        report = _check_report(hosts=[host])
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge"])
        assert result.exit_code == 1, result.output
        assert "fail" in result.output

    def test_check_unmeasured_only_exits_0(self) -> None:
        host = _check_host(
            sandbox=[
                FeatureResult("rate", Verdict.UNMEASURED, reason=UnmeasuredReason.MISSING_TOOL)
            ]
        )
        report = _check_report(hosts=[host])
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge"])
        assert result.exit_code == 0, result.output
        assert "unmeasured" in result.output

    def test_check_unknown_feature_exits_2_naming_valid_features(self) -> None:
        """``--feature`` validation runs BEFORE ``check_link`` (real, unmocked
        ``requested_features``), so an unknown name never reaches it at all —
        the mock records zero calls, not just a matching exit code."""
        mock = AsyncMock()
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", mock),
        ):
            result = runner.invoke(link_app, ["check", "edge", "--feature", "bogus"])
        assert result.exit_code == 2, result.output
        assert "unknown feature" in result.output
        assert "'bogus'" in result.output
        assert "valid: read-back" in result.output
        mock.assert_not_called()

    def test_check_unknown_link_from_check_link_exits_1(self) -> None:
        """The sibling case to the test above: ``check_link`` raises
        ``ValueError`` for plenty of things that are NOT a bad ``--feature``
        (an unknown link, a bad ``--from`` host, a lab host it can't find) —
        those are the check's own RESULT, exit 1, same as `impair`/`repair`'s
        `except (ValueError, RuntimeError)`, not a usage error."""
        error = ValueError("no link 'nope' in this lab; known: edge, mgmt-edge")
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(side_effect=error)),
        ):
            result = runner.invoke(link_app, ["check", "nope"])
        assert result.exit_code == 1, result.output
        assert "no link 'nope' in this lab" in result.output

    def test_check_feature_naming_no_features_exits_2(self) -> None:
        """``--feature ""``/``--feature ","`` parse to an empty list, which
        must not silently become "just run read-back" — that's indistinguishable
        from an operator's genuine mistake."""
        for given in ("", ","):
            result = runner.invoke(link_app, ["check", "edge", "--feature", given])
            assert result.exit_code == 2, (given, result.output)
            assert "--feature named no features" in result.output

    def test_check_refusal_exits_1_with_hint(self) -> None:
        report = _check_report(
            refusal="'edge' is otto's own path to the bed",
            refusal_hint="declare this link in lab.json with an interface on each endpoint",
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge"])
        assert result.exit_code == 1, result.output
        assert "cannot check link lnk-abc" in result.output
        assert "own path to the bed" in result.output
        assert "declare this link in lab.json" in result.output

    def test_check_report_writes_json_only_when_asked(self, tmp_path, monkeypatch) -> None:
        host = _check_host(sandbox=[FeatureResult("read-back", Verdict.PASS)])
        report = _check_report(hosts=[host])
        dest = tmp_path / "out.json"
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge", "--report", str(dest)])
        assert result.exit_code == 0, result.output
        assert dest.exists()
        payload = json.loads(dest.read_text())
        assert payload["schema"] == "otto-check/1"
        assert payload["kind"] == "link"
        assert str(dest) in result.output

        # `dest` was never passed to the second invoke, so an assertion about
        # SOME other named path is vacuous — it can never fail. `chdir` into
        # `tmp_path` instead and compare its whole listing before/after: any
        # write anywhere under it, named or not, moves that listing.
        before = sorted(tmp_path.iterdir())
        monkeypatch.chdir(tmp_path)
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge"])
        assert result.exit_code == 0, result.output
        assert sorted(tmp_path.iterdir()) == before, (
            "check without --report wrote something under the cwd"
        )
        assert "report:" not in result.output

    def test_check_report_write_failure_exits_1_no_traceback(self, tmp_path) -> None:
        host = _check_host(sandbox=[FeatureResult("read-back", Verdict.PASS)])
        report = _check_report(hosts=[host])
        dest = tmp_path / "missing-dir" / "out.json"
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge", "--report", str(dest)])
        assert result.exit_code == 1, result.output
        assert f"cannot write report {dest}" in result.output
        assert "Traceback" not in result.output

    def test_check_refusal_still_writes_the_report(self, tmp_path) -> None:
        """A refusal IS the check's result — `--report` gets one for it too,
        the same `LinkCheckReport` JSON shape the success path writes."""
        dest = tmp_path / "out.json"
        report = _check_report(
            refusal="'edge' is otto's own path to the bed",
            refusal_hint="declare this link in lab.json with an interface on each endpoint",
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge", "--report", str(dest)])
        assert result.exit_code == 1, result.output
        assert dest.exists()
        payload = json.loads(dest.read_text())
        assert payload["result"]["refusal"] == "'edge' is otto's own path to the bed"
        assert str(dest) in result.output

    def test_check_dry_run_with_report_writes_nothing_and_says_so(self, tmp_path) -> None:
        """A dry run measures nothing, so `--report` must not write a file
        that LOOKS like a real result — and must not go silent about why."""
        dest = tmp_path / "out.json"
        plan = ["placement a->b on test1/eth1.100", "no device was contacted"]
        report = _check_report(dry_run_plan=plan)
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge", "--report", str(dest)])
        assert result.exit_code == 0, result.output
        assert not dest.exists()
        assert "no report was written" in result.output

    def test_check_dry_run_of_a_refused_link_writes_no_report(self, tmp_path) -> None:
        """A refusal is built BEFORE the dry-run plan, so a refused link reaches
        the refusal branch with an empty plan. Under a dry run it must still
        write nothing: the dry run measured nothing, refusal or not."""
        dest = tmp_path / "out.json"
        report = _check_report(
            refusal="'edge' is otto's own path to the bed",
            refusal_hint="declare this link in lab.json with an interface on each endpoint",
        )
        with (
            active_context(dry_run=True),
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge", "--report", str(dest)])
        assert result.exit_code == 1, result.output
        assert "cannot check link lnk-abc" in result.output
        assert not dest.exists()
        assert "no report was written — a dry run measures nothing" in result.output

    def test_check_refusal_and_live_swept_survive_brackets_end_to_end(self) -> None:
        """A refusal/hint and a `--live` sweep line both carry text a real
        netdev/namespace name can legally contain (`eth0[dataplane]`, a legal
        netdev name rich reads as a style tag and eats). Both are asserted
        through `runner.invoke`'s REAL render path — refusal via
        `print_error`, live_swept via `link_sections`/`render_sections` — not
        via an isolated helper call that could pass while the wiring rots."""
        refusal_report = _check_report(
            refusal=LOWER_DEVICE_REFUSAL,
            refusal_hint="impair 'eth0.100' instead, not eth0[dataplane]",
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=refusal_report)),
        ):
            result = runner.invoke(link_app, ["check", "edge"])
        assert result.exit_code == 1, result.output
        # Twice, not just "somewhere in the output": the refusal message and
        # the hint each print it through their own `print_error` call, and
        # counting both separately keeps one surviving line from masking the
        # other's regression.
        assert result.output.count("eth0[dataplane]") == 2, result.output

        host = _check_host(sandbox=[FeatureResult("read-back", Verdict.PASS)])
        swept_report = _check_report(
            hosts=[host], live_swept=["swept otto-check-eth0[dataplane] from an earlier run"]
        )
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=swept_report)),
        ):
            result = runner.invoke(link_app, ["check", "edge"])
        assert result.exit_code == 0, result.output
        assert "otto-check-eth0[dataplane]" in result.output

    def test_check_passes_live_feature_and_from_through(self) -> None:
        mock = AsyncMock(return_value=_check_report())
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", mock),
        ):
            result = runner.invoke(
                link_app,
                ["check", "edge", "--live", "--feature", "delay, loss", "--from", "test1"],
            )
        assert result.exit_code == 0, result.output
        assert mock.call_args.kwargs["live"] is True
        assert mock.call_args.kwargs["features"] == ["delay", "loss"]
        assert mock.call_args.kwargs["from_host"] == "test1"

    def test_check_dry_run_prints_the_plan_and_exits_0(self) -> None:
        plan = [
            "placement a->b on test1/eth1.100",
            "no device was contacted — nothing was measured",
        ]
        report = _check_report(dry_run_plan=plan)
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(return_value=report)),
        ):
            result = runner.invoke(link_app, ["check", "edge"])
        assert result.exit_code == 0, result.output
        assert "dry run" in result.output
        assert "placement a->b on test1/eth1.100" in result.output
        assert "no device was contacted" in result.output

    def test_check_host_unreachable_exits_1_with_no_traceback(self) -> None:
        """Every host-side error ``check_link`` raises subclasses ``RuntimeError``
        (``CheckHostUnreachableError``, ``CheckCommandFailedError``,
        ``LinkHostUnreachableError``, ``LinkCommandFailedError``), so the plain
        ``except RuntimeError`` below must turn a down host into the clean
        host-named exit 1 the dispatch seam prints — never a traceback."""
        error = CheckHostUnreachableError("'tc qdisc show' timed out on 'test1'")
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.check.check_link", AsyncMock(side_effect=error)),
        ):
            result = runner.invoke(link_app, ["check", "edge"])
        assert result.exit_code == 1, result.output
        assert "'tc qdisc show' timed out on 'test1'" in result.output
        assert "Traceback" not in result.output


class _Param(NamedTuple):
    """What a command line parameter is to its user."""

    name: str
    flags: list[str]
    type: type
    default: object
    help: str
    min: int | None = None


LINK_PARAM = _Param("link", [], str, None, "Link id or name.")
PROTO_PARAM = _Param(
    "proto", ["--proto"], str, None, "With --port: narrow to tcp or udp (default: both)."
)
SIDE_PARAM = _Param(
    "side", ["--side"], str, None, "With --port: match only the dst or src port (default: either)."
)

IMPAIR_PARAMS = [
    LINK_PARAM,
    _Param(
        "delay",
        ["--delay"],
        str,
        None,
        "Delay: bare number = ms, or an explicit us/ms/s suffix.",
    ),
    _Param(
        "jitter",
        ["--jitter"],
        str,
        None,
        "Jitter (requires a delay, given now or already applied).",
    ),
    _Param("loss", ["--loss"], str, None, "Packet loss: bare number = percent, or a % suffix."),
    _Param(
        "rate",
        ["--rate"],
        str,
        None,
        "Rate limit; an explicit tc unit is required (e.g. 10mbit).",
    ),
    _Param(
        "corrupt", ["--corrupt"], str, None, "Corruption: bare number = percent, or a % suffix."
    ),
    _Param(
        "duplicate",
        ["--duplicate"],
        str,
        None,
        "Duplication: bare number = percent, or a % suffix.",
    ),
    _Param(
        "reorder",
        ["--reorder"],
        str,
        None,
        "Reorder (requires a delay, given now or already applied).",
    ),
    _Param(
        "from_host",
        ["--from"],
        str,
        None,
        "Narrow to the direction originating at this host (both by default).",
    ),
    _Param("expire", ["--expire"], int, None, "Auto-clear this impairment after N seconds.", 1),
    _Param(
        "port",
        ["--port"],
        str,
        None,
        (
            "Scope to one port or a START:END range "
            "(matches source OR dest unless --side; see the guide)."
        ),
    ),
    PROTO_PARAM,
    SIDE_PARAM,
]

REPAIR_PARAMS = [
    LINK_PARAM,
    _Param(
        "all_",
        ["--all"],
        bool,
        False,
        (
            "Repair every static link and clear every impairment with otto's mark on the lab's "
            "netem_capable hosts, also one no link places."
        ),
    ),
    _Param(
        "port",
        ["--port"],
        str,
        None,
        "Repair only this port/range's scoped impairment.",
    ),
    PROTO_PARAM,
    SIDE_PARAM,
]

LINK_ROW = {
    "flags": [],
    "name": "link",
    "takes_value": True,
    "source": {
        "kind": "payload",
        "key": "links",
        "lab_scoped": True,
        "sort": True,
        "always": ["local"],
    },
}
HELP_ROW = {"flags": ["-h", "--help"], "name": "help", "takes_value": False}


def _value_rows(*names: str) -> list[dict[str, Any]]:
    return [{"flags": [f"--{name}"], "name": name, "takes_value": True} for name in names]


IMPAIR_ROWS = [
    LINK_ROW,
    *_value_rows("delay", "jitter", "loss", "rate", "corrupt", "duplicate", "reorder"),
    {"flags": ["--from"], "name": "from_host", "takes_value": True},
    *_value_rows("expire", "port", "proto", "side"),
    HELP_ROW,
]
REPAIR_ROWS = [
    LINK_ROW,
    {"flags": ["--all"], "name": "all_", "takes_value": False},
    *_value_rows("port", "proto", "side"),
    HELP_ROW,
]


class TestCommandSurface:
    """What ``impair`` and ``repair`` offer, as literal data: the options are declared elsewhere."""

    @pytest.mark.parametrize(
        ("verb", "expected", "required"),
        [("impair", IMPAIR_PARAMS, ["link"]), ("repair", REPAIR_PARAMS, [])],
    )
    def test_parameters(self, verb: str, expected: list[_Param], required: list[str]) -> None:
        root: Any = typer.main.get_command(link_app)
        params = root.commands[verb].params
        assert [
            _Param(
                name=p.name,
                flags=[*p.opts, *p.secondary_opts] if p.param_type_name == "option" else [],
                type=p.type_descriptor.annotation,
                default=p.default,
                help=p.help,
                min=p.min,
            )
            for p in params
        ] == expected
        assert [p.name for p in params if p.required] == required

    @pytest.mark.parametrize(("verb", "rows"), [("impair", IMPAIR_ROWS), ("repair", REPAIR_ROWS)])
    def test_completion_entry(self, verb: str, rows: list[dict[str, Any]]) -> None:
        serialized = serialize_tree(
            typer.main.get_command(link_app), pending_key=PENDING_SUBCMD_ARGS_KEY
        )
        assert serialized.unregistered == []
        assert serialized.tree["commands"][verb] == {
            "name": verb,
            "params": rows,
            "commands": {},
            "group": False,
        }


class TestOptionsReachTheLibrary:
    def test_impair_hands_over_every_option(self) -> None:
        mock = AsyncMock(return_value=ImpairReport(link_id="lnk-abc", applied=[]))
        lab = DoubleLab(hosts={})
        # fmt: off
        args = [
            "impair", "edge", "--delay", "50ms", "--jitter", "5", "--loss", "2%",
            "--rate", "10mbit", "--corrupt", "0.5", "--duplicate", "1", "--reorder", "25",
            "--from", "test1", "--expire", "60", "--port", "5000:5010", "--proto", "tcp",
            "--side", "dst",
        ]
        # fmt: on
        with (
            patch("otto.fleet.get_lab", return_value=lab),
            patch("otto.link.manage.impair_link", mock),
        ):
            result = runner.invoke(link_app, args)
        assert result.exit_code == 0, result.output
        mock.assert_awaited_once_with(
            lab,
            ident="edge",
            params=ImpairmentParams(
                delay_ms=50.0,
                jitter_ms=5.0,
                loss_pct=2.0,
                corrupt_pct=0.5,
                duplicate_pct=1.0,
                reorder_pct=25.0,
                rate="10mbit",
            ),
            from_host="test1",
            expire=60,
            selector=Selector(port=5000, end=5010, proto="tcp", side="dst"),
        )

    def test_a_zero_delay_is_an_option_given(self) -> None:
        mock = AsyncMock(return_value=ImpairReport(link_id="lnk-abc", applied=[]))
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.impair_link", mock),
        ):
            result = runner.invoke(link_app, ["impair", "edge", "--delay", "0"])
        assert result.exit_code == 0, result.output
        assert mock.call_args.kwargs["params"] == ImpairmentParams(delay_ms=0.0)


NOT_AN_IMPAIRMENT = "impair needs at least one parameter option (--delay/--loss/--rate/...)."
NOT_ONE_TARGET = "give a link id/name, or --all (not both)."
NOT_WITH_ALL = "--port repairs one selector on one link; it cannot combine with --all."


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (
            ["impair", "edge", "--delay", ""],
            "--delay '' is not a time value (bare number = ms; us/ms/s suffixes)",
        ),
        (
            ["impair", "edge", "--delay", "1", "--port", ""],
            "port '' must be PORT or START:END (e.g. 5201 or 5000:5010)",
        ),
        # Two wrong values: the order of the checks, not of the options, names one.
        (
            ["impair", "edge", "--rate", "x", "--corrupt", "y"],
            "--corrupt 'y' is not a percentage (bare number = percent)",
        ),
        (["impair", "edge", "--proto", "tcp"], NOT_AN_IMPAIRMENT),
        (["impair", "edge", "--port", "x", "--expire", "5"], NOT_AN_IMPAIRMENT),
        (
            ["impair", "edge", "--delay", "1", "--proto", "tcp", "--side", "dst"],
            "--proto needs --port.",
        ),
        (["repair", "--proto", "tcp"], NOT_ONE_TARGET),
        (["repair", "edge", "--all", "--port", "x"], NOT_ONE_TARGET),
        (["repair", "--all", "--side", "dst"], "--side needs --port."),
        (["repair", "--all", "--port", "x", "--proto", "y"], NOT_WITH_ALL),
        (["repair", "--all", "--port", ""], NOT_WITH_ALL),
        (
            ["repair", "edge", "--port", ""],
            "port '' must be PORT or START:END (e.g. 5201 or 5000:5010)",
        ),
        (
            ["repair", "edge", "--port", "80", "--proto", "icmp"],
            "selector proto 'icmp' must be tcp or udp",
        ),
    ],
)
def test_a_usage_error_is_one_message_and_exit_2(args: list[str], message: str) -> None:
    result = runner.invoke(link_app, args)
    assert result.exit_code == 2, result.output
    assert " ".join(result.stdout.split()) == message
    assert result.stderr == ""


class TestCompleter:
    def test_link_completer_filters_prefix(self) -> None:
        with (
            patch("otto.declared.get_projects", return_value=[]),
            patch(
                "otto.cli.link.collect_link_ids",
                return_value=["edge", "dataplane", "lnk-1"],
            ),
        ):
            ctx = chain("otto", "link", root_params={})  # no -l given
            assert _link_completer(ctx, "e") == ["edge"]


class TestDryRunRendering:
    """The CLI must never render a preview as a result.

    `test_cli.py` invokes `link_app` directly, so the ROOT `--dry-run` flag is
    not parseable here — the context is installed around the invoke instead,
    which is where the flag would have put it anyway (`main`'s callback →
    the run policy the root callback installs).

    The library calls are real (no `AsyncMock`): the whole property under test
    is that `impair_link`/`repair_link` hand back a plan and the renderer
    branches on it, and a patched return value would let either half rot.
    """

    @staticmethod
    def _dry_invoke(lab, args: list[str]):
        with active_context(lab, dry_run=True):
            return runner.invoke(link_app, args)

    def test_impair_prints_the_plan_and_no_green_impaired_line(self) -> None:
        lab, *_ = _bed()
        result = self._dry_invoke(lab, ["impair", "edge", "--delay", "50"])
        assert result.exit_code == 0, result.output
        assert "dry run" in result.output
        assert "would: a->b on test1/eth1.100: tc qdisc replace" in result.output
        assert "not checked: " in result.output
        assert "impaired " not in result.output, (
            f"a dry run reported an impairment as applied: {result.output}"
        )

    def test_impair_dry_run_names_protected_traffic(self) -> None:
        """The headline finding, at the surface an operator actually reads."""
        lab, *_ = _bed(link=MGMT_LINK)
        result = self._dry_invoke(lab, ["impair", "mgmt-edge", "--delay", "50"])
        assert result.exit_code == 0, result.output
        flat = " ".join(result.output.split())
        assert "which traffic each placement must keep unimpaired" in flat
        assert "guarded tree" in flat

    def test_repair_never_says_cleared_nothing_to_clear(self) -> None:
        lab, *_ = _bed()
        result = self._dry_invoke(lab, ["repair", "edge"])
        assert result.exit_code == 0, result.output
        assert "would: test1/eth1.100: tc qdisc del" in result.output
        assert "repaired " not in result.output
        assert "nothing to clear" not in result.output
        assert "timers cancelled 0" not in result.output.replace(
            "a dry run reporting `timers cancelled 0`", ""
        ), "the fabricated count reached the console outside the sentence disowning it"

    def test_repair_all_does_not_report_repaired_n_links(self) -> None:
        lab, *_ = _bed()
        result = self._dry_invoke(lab, ["repair", "--all"])
        assert result.exit_code == 0, result.output
        assert "previewed 1 link(s)" in result.output
        assert "repaired 1 link(s)" not in result.output

    def test_a_sweep_that_previews_nothing_still_says_it_was_dry(self) -> None:
        """The vacuous shape: a dry sweep whose output is byte-identical to a real one.

        Every hop edge to the local host is structurally refused, so on a lab
        of hop-less hosts the whole sweep lands in `skipped` and previews nothing. A banner
        gated on `sweep.planned` having content then falls through to
        `repaired 0 link(s)` — true, mute, and indistinguishable from the real
        sweep asserted below, which is the exact shape this commit exists to
        remove.
        """
        local = Link(
            a=LinkEndpoint(host="local", ip="10.10.200.1"),
            b=LinkEndpoint(host="test2", ip="10.10.202.12"),
            name="to-local",
        )
        dry = self._dry_invoke(_bed(link=local)[0], ["repair", "--all"])
        assert dry.exit_code == 0, dry.output
        assert "dry run" in dry.output
        assert "repaired 0 link(s)" not in dry.output
        assert "local host as an endpoint" in dry.output, (
            "the skip itself is lab data and must still be reported"
        )

        with active_context(_bed(link=local)[0]):
            real = runner.invoke(link_app, ["repair", "--all"])
        assert "repaired 0 link(s)" in real.output, (
            "the control: without it, a renderer that had lost the success line "
            "entirely would satisfy the assertions above"
        )
        assert "dry run" not in real.output
        assert dry.output != real.output, (
            "the two runs printed the same bytes, which is the whole defect"
        )

    def test_a_real_repair_all_still_reports_repaired_n_links(self) -> None:
        """The positive control for the branch above: without it, a renderer
        that had lost the success line entirely would pass."""
        from otto.link import RepairAllReport, RepairReport

        sweep = RepairAllReport(repaired=[RepairReport("lnk-abc")])
        with (
            active_context(),
            patch("otto.link.manage.repair_all", AsyncMock(return_value=sweep)),
        ):
            result = runner.invoke(link_app, ["repair", "--all"])
        assert "repaired 1 link(s)" in result.output
        assert "dry run" not in result.output

    def test_list_says_not_read_rather_than_showing_a_clean_link(self) -> None:
        lab, *_ = _bed()
        result = self._dry_invoke(lab, ["list"])
        assert result.exit_code == 0, result.output
        assert "a->b: not read  b->a: not read" in result.output
        assert "dry run" in result.output
        assert "which traffic each interface keeps unimpaired was not worked out" in " ".join(
            result.output.split()
        )
        assert "partial scan" not in result.output, "not_measured is not unreachable"
        assert "read failed" not in result.output, "not_measured is not a failed read"

    def test_a_real_list_of_a_clean_link_still_shows_the_dash(self) -> None:
        """The control that makes the assertion above about the DRY RUN.

        `-` is the clean cell and it is also the `never read` cell, and that
        overload is precisely how a dry run used to report every endpoint-mode
        link as unimpaired. Both spellings have to be observed on the same bed
        for either to mean anything.
        """
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = [""]
        test2.qdisc_texts = [""]
        with patch("otto.fleet.get_lab", return_value=lab):
            result = runner.invoke(link_app, ["list"])
        assert result.exit_code == 0, result.output
        assert "a->b: -  b->a: -" in result.output
        assert "not read" not in result.output
        assert "dry run" not in result.output


# ── literal output (#785) ────────────────────────────────────────────────────
#
# Link ids, host ids and netdevs are user data: printed through
# `otto.console.print_literal`, a `[red]` tag, a `:smile:` code and a 300-
# character run all come out as written, on one line, under a 40-column console.


class TestLiteralOutput:
    def test_rows_print_hostile_text_verbatim(self, monkeypatch, capsys):
        from otto.cli import link as link_cli

        monkeypatch.setenv("COLUMNS", "40")
        link_cli._row(HOSTILE)
        out = capsys.readouterr().out
        assert_one_verbatim_line(out, HOSTILE)

    @staticmethod
    def _list_output(*states: LinkState) -> str:
        with (
            patch("otto.fleet.get_lab", return_value=DoubleLab(hosts={})),
            patch("otto.link.manage.read_link_states", AsyncMock(return_value=list(states))),
        ):
            result = runner.invoke(link_app, ["list"])
        assert result.exit_code == 0, result.output
        return result.output

    def test_the_list_summaries_name_hostile_links_verbatim(self, monkeypatch):
        monkeypatch.setenv("COLUMNS", "40")
        down = LinkState(
            link=Link(a=LINK.a, b=LINK.b, id=HOSTILE),
            impairable=True,
            unreachable=True,
            by_direction={FlowDirection.A_TO_B: None, FlowDirection.B_TO_A: None},
        )
        broken = LinkState(
            link=Link(a=LINK.a, b=LINK.b, id="b:smile:"),
            impairable=True,
            unreachable=False,
            by_direction={FlowDirection.A_TO_B: None},
            read_errors={FlowDirection.A_TO_B: "'tc qdisc show' failed on 'test1'"},
        )
        output = self._list_output(down, broken)
        assert_one_verbatim_line(output, f"partial scan — could not fully read: {HOSTILE}")
        assert_one_verbatim_line(
            output, "read failed — host reachable, read command failed: b:smile:"
        )

    def test_the_impaired_and_repaired_lines_name_hostile_data_verbatim(self, monkeypatch, capsys):
        """Both headlines interpolate a link id, a host id and a netdev into otto's styling."""
        from otto.cli import link as link_cli
        from otto.link import RepairReport

        monkeypatch.setenv("COLUMNS", "40")
        netdev = "eth0[dataplane]:smile:"
        params = ImpairmentParams(delay_ms=50.0)
        link_cli._print_impair_report(
            ImpairReport(
                link_id=HOSTILE,
                applied=[
                    AppliedPlacement(Placement("test1", netdev, FlowDirection.A_TO_B), params)
                ],
            )
        )
        link_cli._print_repair_report(
            RepairReport(HOSTILE, cleared=[Placement("test1", netdev, FlowDirection.A_TO_B)])
        )
        out = capsys.readouterr().out
        assert_one_verbatim_line(
            out,
            f"impaired {HOSTILE} {FlowDirection.A_TO_B.value} on test1/{netdev}: "
            f"{params.describe()}",
        )
        assert_one_verbatim_line(
            out, f"repaired {HOSTILE}: cleared test1/{netdev}, timers cancelled 0"
        )
