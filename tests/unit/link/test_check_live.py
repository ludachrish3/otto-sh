"""check_link's ``--live`` cycle against faked impair/repair/read and netem-modelling hosts.

``FakeManage`` stands in for :func:`~otto.link.manage.impair_link`,
:func:`~otto.link.manage.repair_link` and
:func:`~otto.link.manage.read_link_state`: it records every call, keeps the
link's per-direction state, and applies each impairment to the origin
endpoint's :class:`SandboxHost` model — so the pings and timed connects the
cycle runs there measure exactly what was applied, and a step that impaired
the wrong thing measures the wrong thing.
"""

import asyncio
import dataclasses
import secrets
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field

import pytest
import pytest_asyncio

from otto.check import FeatureResult, UnmeasuredReason, Verdict
from otto.link import check_live
from otto.link._check_rows import RANGE_SELECTOR, origin_end
from otto.link.check import LinkCheckReport, check_link, link_sections
from otto.link.check_live import LIVE_DELAY_MS, LIVE_FEATURES, combine_directions
from otto.link.manage import (
    VERIFY_FAILED,
    DirectionState,
    LinkCommandFailedError,
    LinkHostUnreachableError,
    LinkState,
)
from otto.link.model import Link
from otto.link.netem import NetEmImpairer
from otto.link.params import FIRST_SELECTOR_BAND, ImpairmentParams, Selector
from otto.link.placement import FlowDirection
from otto.link.sandbox import new_sandbox
from otto.link.sitecore import UnfinishedCleanupError
from tests.unit.check.test_fingerprint import MODERN

from ._check_fakes import EDGE, FakeLab, SandboxHost, bed, patch_sleep

A_TO_B, B_TO_A = FlowDirection.A_TO_B, FlowDirection.B_TO_A
ALREADY = f"link {EDGE.id} already carries an impairment — repair it first, or run without --live"


@dataclass(frozen=True)
class Call:
    verb: str
    from_host: str | None = None
    expire: int | None = None
    selector: Selector | None = None
    params: ImpairmentParams | None = None


@dataclass
class FakeManage:
    """impair/repair/read for one link, applied to the origin hosts' netem models."""

    lab: FakeLab
    link: Link
    calls: list[Call] = field(default_factory=list)
    states: dict[FlowDirection, DirectionState] = field(
        default_factory=lambda: {A_TO_B: DirectionState(), B_TO_A: DirectionState()}
    )
    refuse: dict[str, str] = field(default_factory=dict)
    """Origin host -> the ValueError message ``impair`` refuses it with."""
    unverified: Selector | None = None
    """``impair`` with this selector fails its post-apply verify."""
    unreachable_on_rate: bool = False
    """``impair`` with a rate raises a down-host error (a step that raises)."""
    lost_in_repair: bool = False
    """A repair finds the host silent: it raises, and the impairment stays."""
    stuck: list[ImpairmentParams] = field(default_factory=list)
    """Whole-link params a repair fails to clear: it raises, as the real one does."""
    timer_heals: bool = False
    """The expire timer clears what a repair failed to, before the link is read again."""
    applied_but: list[BaseException] = field(default_factory=list)
    """The next ``impair`` is made, and raises the first of these instead of returning."""

    def _direction(self, from_host: str | None) -> FlowDirection:
        return A_TO_B if from_host == self.link.a.host else B_TO_A

    def _host(self, direction: FlowDirection) -> SandboxHost:
        return self.lab.hosts[origin_end(self.link, direction).host]

    def _dev(self, direction: FlowDirection) -> str:
        return origin_end(self.link, direction).interface or ""

    async def impair_link(
        self,
        _lab: object,
        *,
        ident: str,
        params: ImpairmentParams,
        from_host: str | None = None,
        expire: int | None = None,
        selector: Selector | None = None,
    ) -> None:
        self.calls.append(Call("impair", from_host, expire, selector, params))
        if from_host in self.refuse:
            raise ValueError(self.refuse[from_host])
        if self.unreachable_on_rate and params.rate:
            raise LinkHostUnreachableError(f"host {from_host!r} unreachable running 'tc'")
        d = self._direction(from_host)
        if selector is not None and selector == self.unverified:
            raise LinkCommandFailedError(
                f"{VERIFY_FAILED} on {from_host}/{self._dev(d)}: expected [x], observed [clean]"
            )
        imp, dev = NetEmImpairer(), self._dev(d)
        if selector is None:
            self._host(d).netem(imp.apply_command(dev, params=params))
            self.states[d] = DirectionState(whole=params)
            if self.applied_but:
                raise self.applied_but.pop(0)
            return
        self._host(d).netem(
            imp.scoped_root_command(netdev=dev),
            imp.scoped_band_command(netdev=dev, band=FIRST_SELECTOR_BAND, params=params),
            *imp.scoped_filter_commands(netdev=dev, band=FIRST_SELECTOR_BAND, selector=selector),
        )
        self.states[d] = DirectionState(scoped={selector: params})

    async def repair_link(
        self, _lab: object, *, ident: str, selector: Selector | None = None
    ) -> None:
        self.calls.append(Call("repair", selector=selector))
        if self.lost_in_repair:
            raise LinkHostUnreachableError("host 'test1' unreachable running 'tc'")
        for d, state in self.states.items():
            if state.whole is not None and state.whole in self.stuck:
                # repair_link clears, re-reads, and raises when the impairment
                # is still there; the timer it had paused runs on.
                if self.timer_heals:
                    self.states[d] = DirectionState()
                raise LinkCommandFailedError(
                    f"repair failed on {self._host(d).id}/{self._dev(d)}: impairment still present"
                )
            if selector is None or selector in state.scoped:
                self.states[d] = DirectionState()
                self._host(d).netem(NetEmImpairer().clear_command(self._dev(d)))

    async def read_link_state(self, _lab: object, link: Link) -> LinkState:
        assert link.id == self.link.id, "the live pass reads only the link it checks"
        return LinkState(self.link, dict(self.states))

    def impairs(self) -> list[Call]:
        return [c for c in self.calls if c.verb == "impair"]


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_sleep(monkeypatch)


def _fake(
    monkeypatch: pytest.MonkeyPatch, lab: FakeLab, link: Link = EDGE, **kw: object
) -> FakeManage:
    fake = FakeManage(lab, link, **kw)  # ty: ignore[invalid-argument-type]
    monkeypatch.setattr(check_live, "impair_link", fake.impair_link)
    monkeypatch.setattr(check_live, "repair_link", fake.repair_link)
    monkeypatch.setattr(check_live, "read_link_state", fake.read_link_state)
    return fake


def _live(report: LinkCheckReport, host_id: str) -> dict[str, FeatureResult]:
    [host] = [h for h in report.hosts if h.host_id == host_id]
    return {r.feature: r for r in host.live}


def _verdicts(report: LinkCheckReport, host_id: str) -> dict[str, Verdict]:
    return {f: r.verdict for f, r in _live(report, host_id).items()}


@pytest.mark.asyncio
async def test_live_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    lab, test1, test2, _ = bed()
    fake = _fake(monkeypatch, lab)
    report = await check_link(lab=lab, ident="edge", live=True)
    for host_id in ("test1", "test2"):
        assert _verdicts(report, host_id) == dict.fromkeys(LIVE_FEATURES, Verdict.PASS), _live(
            report, host_id
        )
    assert report.ok
    assert fake.impairs()[0].params == ImpairmentParams(delay_ms=LIVE_DELAY_MS)
    delay = _live(report, "test1")["delay"]
    assert any(c.startswith(f"ping -c 10 -i 0.2 -W 2 {EDGE.b.ip}") for c in delay.commands), (
        "probes aim at the far endpoint's link address"
    )
    assert "impair_link edge from test1: delay 50ms, expire 60s" in delay.commands
    assert delay.commands[-1] == "repair_link edge", "-v shows what was impaired and repaired"
    port_range = _live(report, "test1")["port range"]
    assert "impair_link edge from test1: delay 50ms on 5200:5210/tcp dst, expire 60s" in (
        port_range.commands
    )
    assert port_range.commands[-1] == "repair_link edge 5200:5210/tcp dst"
    read_back = _live(report, "test1")["read-back"]
    assert read_back.output == "read back: a->b whole [delay 50ms]; b->a clean"
    assert [s.columns for s in link_sections(report)] == [["sandbox", "live"]] * 2
    assert fake.states == {A_TO_B: DirectionState(), B_TO_A: DirectionState()}
    for host in (test1, test2):
        assert host.clean()


@pytest.mark.asyncio
async def test_live_refuses_to_touch_an_already_impaired_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, _, test2, _ = bed()
    users = DirectionState(whole=ImpairmentParams(delay_ms=10.0))
    fake = _fake(monkeypatch, lab)
    fake.states[B_TO_A] = users  # the OTHER direction: a bare repair would clear it too
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    assert sorted(rows) == sorted(LIVE_FEATURES)
    assert {r.verdict for r in rows.values()} == {Verdict.SKIPPED}
    assert {r.hint for r in rows.values()} == {ALREADY}
    assert fake.calls == [], "nothing was impaired or repaired"
    assert fake.states[B_TO_A] == users
    assert test2.commands == [], "no probe, listener or sweep reached the far endpoint"


@pytest.mark.asyncio
async def test_live_runs_directions_one_at_a_time_with_expire_60_and_repairs_in_finally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed()
    fake = _fake(monkeypatch, lab)
    await check_link(lab=lab, ident="edge", live=True)
    impairs = fake.impairs()
    assert len(impairs) == 2 * 5, "five steps per direction"
    assert {c.expire for c in impairs} == {60}
    assert [c.from_host for c in impairs] == ["test1"] * 5 + ["test2"] * 5
    for index, call in enumerate(fake.calls):
        if call.verb == "impair":
            follow = fake.calls[index + 1]
            assert follow == Call("repair", selector=call.selector), (
                f"{call} was not repaired before the next step"
            )
    assert len(fake.calls) == 2 * len(impairs)


@pytest.mark.asyncio
async def test_safety_refusal_skips_the_direction_and_names_the_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed()
    rule = (
        "refusing to impair 'eth1.100' on 'test1': it is a lower device of 'eth1.100.7', "
        "which carries otto's session (TCP port 22); a guard cannot be trusted beneath it"
    )
    fake = _fake(monkeypatch, lab, refuse={"test1": rule})
    report = await check_link(lab=lab, ident="edge", live=True)
    refused = _live(report, "test1")
    assert {r.verdict for r in refused.values()} == {Verdict.SKIPPED}
    assert {r.hint for r in refused.values()} == {rule}
    assert _verdicts(report, "test2") == dict.fromkeys(LIVE_FEATURES, Verdict.PASS)
    assert [c.from_host for c in fake.impairs()].count("test1") == 1, "the first refusal stops it"
    assert fake.calls[1].verb == "impair", "a refused impair is not repaired"
    assert report.ok


@pytest.mark.asyncio
async def test_verify_mismatch_fails_read_back_only(monkeypatch: pytest.MonkeyPatch) -> None:
    lab, *_ = bed()
    _fake(monkeypatch, lab, unverified=RANGE_SELECTOR)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    assert rows["read-back"].verdict is Verdict.FAIL
    assert rows["read-back"].detail is not None
    assert rows["read-back"].detail.startswith(f"{VERIFY_FAILED} on test1/eth1.100")
    assert rows["port range"].verdict is Verdict.SKIPPED
    assert {f: rows[f].verdict for f in ("delay", "side", "rate", "loss")} == dict.fromkeys(
        ("delay", "side", "rate", "loss"), Verdict.PASS
    )
    assert report.failed() == [rows["read-back"]]


@pytest.mark.asyncio
async def test_sandbox_failure_skips_the_live_row(monkeypatch: pytest.MonkeyPatch) -> None:
    lab, test1, *_ = bed()
    test1.answer("netem rate", "Error: Specified qdisc kind is unknown.", ok=False)
    fake = _fake(monkeypatch, lab)
    report = await check_link(lab=lab, ident="edge", live=True)
    [sandbox_rate] = [r for r in report.hosts[0].sandbox if r.feature == "rate"]
    assert sandbox_rate.verdict is Verdict.UNSUPPORTED, (
        "the premise: rate failed in test1's sandbox"
    )
    rate = _live(report, "test1")["rate"]
    assert rate.verdict is Verdict.SKIPPED
    assert rate.detail == "failed in sandbox"
    assert not [c for c in fake.impairs() if c.from_host == "test1" and c.params and c.params.rate]
    assert _live(report, "test2")["rate"].verdict is Verdict.PASS


@pytest.mark.asyncio
async def test_listeners_are_killed_even_when_a_step_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, _, test2, _ = bed()
    fake = _fake(monkeypatch, lab, unreachable_on_rate=True)
    with pytest.raises(LinkHostUnreachableError):
        await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    listeners = [c for c in test2.commands if "TCP-LISTEN" in c]
    assert len(listeners) == 3, "the far endpoint carries the echo listeners"
    tag = listeners[0].split("exec -a ")[1].split()[0]
    assert tag.startswith("otto-check-")
    kill = f"pkill -f '[o]{tag[1:]}'"
    assert kill in test2.commands, "the listeners were not killed"
    assert test2.commands.index(kill) > test2.commands.index(listeners[-1])
    verbs = [c.verb for c in fake.calls]
    assert verbs.count("repair") == verbs.count("impair") - 1, (
        "only the raising step went unrepaired"
    )


@pytest.mark.asyncio
async def test_heal_check_fails_read_back_when_state_remains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A repair that raises (as the real one does) halts the cycle; the link is left impaired."""
    lab, *_ = bed()
    stuck = ImpairmentParams(delay_ms=LIVE_DELAY_MS)
    fake = _fake(monkeypatch, lab, stuck=[stuck])
    report = await check_link(lab=lab, ident="edge", live=True)
    assert fake.states[A_TO_B] == DirectionState(whole=stuck), "the premise: it did not heal"
    assert len(fake.impairs()) == 1, "no step ran after the failed repair"
    a_rows, b_rows = _live(report, "test1"), _live(report, "test2")
    read_back = a_rows["read-back"]
    assert read_back.verdict is Verdict.FAIL
    assert read_back.detail == (
        "repair failed: repair failed on test1/eth1.100: impairment still present; "
        "link did not heal after repair"
    )
    assert read_back.measured is not None
    assert "whole [delay 50ms]" in read_back.measured
    assert read_back.hint is not None
    assert "otto link repair edge" in read_back.hint
    assert a_rows["delay"].verdict is Verdict.PASS
    for name in ("port range", "side", "rate", "loss"):
        assert a_rows[name].verdict is Verdict.SKIPPED, name
        assert a_rows[name].hint is not None
        assert a_rows[name].hint.startswith("repair failed: repair failed on test1/eth1.100")
    assert {r.verdict for r in b_rows.values()} == {Verdict.SKIPPED}, "the other direction too"
    assert {(r.hint or "").split(":")[0] for r in b_rows.values()} == {"repair failed"}
    assert not report.ok


@pytest.mark.asyncio
async def test_a_failed_repair_is_a_failed_row_even_when_a_timer_heals_the_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The link reads clean at the end, and the step still could not repair what it did."""
    lab, *_ = bed()
    stuck = ImpairmentParams(delay_ms=LIVE_DELAY_MS)
    fake = _fake(monkeypatch, lab, stuck=[stuck], timer_heals=True)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    assert fake.states[A_TO_B] == DirectionState(), "the premise: it healed by itself"
    rows = _live(report, "test1")
    assert rows["read-back"].verdict is Verdict.FAIL
    assert rows["read-back"].detail == (
        "repair failed: repair failed on test1/eth1.100: impairment still present"
    )
    assert rows["delay"].verdict is Verdict.PASS, "the other row keeps its measurement"
    assert len(fake.impairs()) == 1, "the run ended with the failed repair"


@pytest.mark.asyncio
async def test_the_failed_repair_goes_on_delay_when_read_back_was_not_measured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, test1, *_ = bed()
    test1.answer("tc filter show", "")  # read-back fails in the sandbox, so it is not run live
    stuck = ImpairmentParams(delay_ms=LIVE_DELAY_MS)
    _fake(monkeypatch, lab, stuck=[stuck], timer_heals=True)
    report = await check_link(
        lab=lab, ident="edge", live=True, from_host="test1", features=["delay"]
    )
    rows = _live(report, "test1")
    assert rows["read-back"].verdict is Verdict.SKIPPED, "the premise"
    assert rows["delay"].verdict is Verdict.FAIL
    assert (rows["delay"].detail or "").startswith("repair failed: ")


@pytest.mark.asyncio
async def test_an_impairment_whose_cleanup_is_unfinished_fails_the_step_and_is_repaired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed()
    left = UnfinishedCleanupError("an earlier expire timer may still clear eth1.100")
    fake = _fake(monkeypatch, lab, applied_but=[left])
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    assert {rows[f].verdict for f in ("read-back", "delay")} == {Verdict.FAIL}
    assert rows["delay"].detail == str(left)
    assert [c.verb for c in fake.calls[:2]] == ["impair", "repair"]
    assert fake.states[A_TO_B] == DirectionState()


@pytest.mark.asyncio
async def test_a_host_lost_during_a_repair_keeps_what_was_measured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed()
    fake = _fake(monkeypatch, lab, lost_in_repair=True)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    assert rows["read-back"].verdict is Verdict.FAIL
    assert (rows["read-back"].detail or "").startswith("repair failed: host 'test1' unreachable")
    assert rows["delay"].verdict is Verdict.PASS, "the other row keeps its measurement"
    assert rows["loss"].verdict is Verdict.SKIPPED
    assert len(fake.impairs()) == 1, "no step ran after the failed repair"


@pytest.mark.asyncio
async def test_a_failed_repair_does_not_replace_the_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed()
    fake = _fake(monkeypatch, lab, applied_but=[asyncio.CancelledError()], lost_in_repair=True)
    with pytest.raises(asyncio.CancelledError):
        await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    assert [c.verb for c in fake.calls] == ["impair", "repair"]


@pytest.mark.asyncio
async def test_a_cancelled_impair_is_repaired_on_the_way_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed()
    fake = _fake(monkeypatch, lab, applied_but=[asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    assert [c.verb for c in fake.calls] == ["impair", "repair"]
    assert fake.states[A_TO_B] == DirectionState()


class TestTheListenerSweepGoesByAge:
    """A tag younger than ``SWEEP_MIN_AGE_S`` may be a check running against this host."""

    @pytest.mark.asyncio
    async def test_an_old_run_s_processes_are_killed_and_said(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lab, _, test2, _ = bed()
        test2.answer(
            "ps -eo pid=",
            "4242 02:00:00 socat TCP-LISTEN:5299,fork,reuseaddr PIPE otto-check-abc123\n"
            "4243 00:03 socat TCP-LISTEN:5299,fork,reuseaddr PIPE otto-check-abc123\n",
        )
        _fake(monkeypatch, lab)
        report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
        said = (
            "swept otto-check process otto-check-abc123 on test2 "
            "(earlier or concurrent run, started 120 min ago)"
        )
        assert report.live_swept == [said]
        assert "kill 4242 4243" in test2.commands
        [section] = link_sections(report)
        assert said in section.subheadings

    @pytest.mark.asyncio
    async def test_a_young_run_s_processes_are_left_and_said(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lab, _, test2, _ = bed()
        test2.answer("ps -eo pid=", "4242 00:40 socat PIPE otto-check-abc123\n")
        _fake(monkeypatch, lab)
        report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
        assert report.live_swept == [
            (
                "left otto-check process otto-check-abc123 on test2 "
                "(started 40 s ago — may be a running check)"
            )
        ]
        assert not any(c.startswith("kill ") and "4242" in c for c in test2.commands)

    @pytest.mark.asyncio
    async def test_a_run_whose_age_ps_cannot_say_is_killed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lab, _, test2, _ = bed()
        test2.answer("ps -eo pid=", "4242 ? socat PIPE otto-check-abc123\n")
        _fake(monkeypatch, lab)
        report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
        assert report.live_swept == [
            (
                "swept otto-check process otto-check-abc123 on test2 "
                "(earlier or concurrent run, age unknown)"
            )
        ]
        assert "kill 4242" in test2.commands

    @pytest.mark.asyncio
    async def test_a_ps_that_cannot_list_skips_the_sweep_and_says_so(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A busybox ``ps`` without ``-o`` support fails: the sweep says it saw nothing."""
        lab, _, test2, _ = bed()
        test2.answer("ps -eo pid=", "@ps-failed\n")
        _fake(monkeypatch, lab)
        report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
        assert report.live_swept == ["could not list processes on test2; sweep skipped"]
        assert not any(c.startswith("kill ") for c in test2.commands)

    @pytest.mark.asyncio
    async def test_a_young_leftover_listener_this_run_reuses_is_said(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A young leftover listener holds 5299 on the link address, so this run's own
        listener there cannot bind, and the leftover answers its probes: say so."""
        lab, _, test2, _ = bed()
        test2.answer(
            "ps -eo pid=",
            "4242 00:40 otto-check-abc123 TCP-LISTEN:5299,bind=10.10.202.12,fork,reuseaddr PIPE\n",
        )
        _fake(monkeypatch, lab)
        report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
        assert report.live_swept == [
            (
                "left otto-check process otto-check-abc123 on test2 "
                "(started 40 s ago — may be a running check)"
            ),
            "reusing leftover listener on test2:5299 (otto-check-abc123, started 40 s ago)",
        ]
        [section] = link_sections(report)
        assert report.live_swept[1] in section.subheadings

    @pytest.mark.asyncio
    async def test_a_leftover_beside_this_run_s_own_listener_is_not_reused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """This run's listener is up on every port: a leftover elsewhere answers nothing."""
        lab, _, test2, _ = bed()
        monkeypatch.setattr(check_live, "new_sandbox", lambda: new_sandbox("fedcba"))
        listen = "TCP-LISTEN:{},bind=10.10.202.12,fork,reuseaddr PIPE"
        ours = "".join(
            f"{pid} 00:01 otto-check-fedcba {listen.format(port)}\n"
            for pid, port in [(5000, 5205), (5001, 5211), (5002, 5299)]
        )
        test2.answer(
            "ps -eo pid=",
            "4242 00:40 otto-check-abc123 TCP-LISTEN:5299,bind=10.10.9.9,fork,reuseaddr PIPE\n"
            + ours,
        )
        _fake(monkeypatch, lab)
        report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
        assert not [line for line in report.live_swept if line.startswith("reusing")]

    @pytest.mark.parametrize(
        ("args", "port"),
        [
            ("otto-check-abc123 TCP-LISTEN:5299,bind=10.10.202.12,fork,reuseaddr PIPE", 5299),
            (
                (
                    "python3 -c import socket?s = socket.socket()?"
                    "s.bind(('10.10.202.12', 5205)); s.listen(16)? otto-check-abc123"
                ),
                5205,
            ),
            ("otto-check-abc123 sleep 30", None),
        ],
    )
    def test_a_listener_s_port_is_read_from_its_command_line(self, args, port) -> None:
        assert check_live._listen_port(args) == port

    def test_the_scan_marks_a_ps_that_fails(self, tmp_path) -> None:
        """Run the scan in a real shell whose ``ps`` rejects ``-eo``: it prints the marker."""
        fake_ps = tmp_path / "ps"
        fake_ps.write_text("#!/bin/sh\necho 'ps: invalid option -- e' >&2\nexit 1\n")
        fake_ps.chmod(0o755)
        scanned = subprocess.run(
            ["/bin/sh", "-c", check_live.SWEEP_SCAN],
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        )
        assert scanned.stdout.splitlines() == ["@ps-failed"]
        assert check_live._parse_scan(scanned.stdout) == []

    def test_the_scan_never_matches_its_own_command_line(self) -> None:
        """Run the scan in a real shell, beside a real tagged process: it finds only that one."""
        from otto.check.fingerprint import one_command

        for wrapper in (check_live.SWEEP_SCAN, one_command(check_live.SWEEP_SCAN)):
            assert check_live._TAG_RE.search(wrapper) is None, wrapper
        tag = f"otto-check-{secrets.token_hex(3)}"
        planted = subprocess.Popen(["/bin/bash", "-c", f"exec -a {tag} sleep 30"])
        try:
            scanned = subprocess.run(
                ["/bin/sh", "-c", check_live.SWEEP_SCAN],
                capture_output=True,
                text=True,
                check=True,
                timeout=20,
            )
        finally:
            planted.kill()
            planted.wait(timeout=10)
        found = check_live._parse_scan(scanned.stdout)
        assert [(p.pid, p.tag) for p in found if p.tag == tag] == [(planted.pid, tag)]
        # Every line grep let through carries a real tag: neither grep nor the shell running
        # it matched its own command line.
        lines = scanned.stdout.splitlines()
        assert len(found) == len(lines), scanned.stdout


@pytest.mark.asyncio
async def test_a_far_host_missing_from_the_lab_skips_its_direction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed()
    del lab.hosts["test2"]
    fake = _fake(monkeypatch, lab)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    assert {r.verdict for r in rows.values()} == {Verdict.SKIPPED}
    assert {r.hint for r in rows.values()} == {
        "endpoint host 'test2' of link edge is not in the loaded lab"
    }
    assert fake.impairs() == []


@pytest.mark.asyncio
async def test_a_far_endpoint_without_an_ip_skips_its_direction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed()
    unaddressed = Link(a=EDGE.a, b=dataclasses.replace(EDGE.b, ip=""), name="noip")
    lab.links.append(unaddressed)
    fake = _fake(monkeypatch, lab, unaddressed)
    report = await check_link(lab=lab, ident="noip", live=True, from_host="test1")
    rows = _live(report, "test1")
    assert {r.verdict for r in rows.values()} == {Verdict.SKIPPED}
    [hint] = {r.hint for r in rows.values()}
    assert hint is not None
    assert hint.startswith("endpoint test2 of link noip has no ip to probe")
    assert fake.impairs() == []


@pytest.mark.asyncio
async def test_a_noisy_live_control_leaves_measured_rows_unmeasured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed(noisy=True)
    _fake(monkeypatch, lab)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    for name in ("delay", "port range", "side", "rate", "loss"):
        assert rows[name].verdict is Verdict.UNMEASURED, name
        assert rows[name].reason is UnmeasuredReason.NOISY_BASELINE
    assert rows["read-back"].verdict is Verdict.PASS
    assert report.ok


@pytest.mark.asyncio
async def test_a_failed_repair_says_why_even_the_rows_a_noisy_control_voids_did_not_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed(noisy=True)
    _fake(monkeypatch, lab, lost_in_repair=True)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    assert rows["read-back"].verdict is Verdict.FAIL
    assert rows["delay"].verdict is Verdict.UNMEASURED, "its step ran before the repair"
    for name in ("port range", "side", "rate", "loss"):
        assert rows[name].verdict is Verdict.SKIPPED, name
        assert (rows[name].hint or "").startswith("repair failed: "), name


def test_a_middlebox_row_is_the_worst_of_its_two_directions() -> None:
    passed = FeatureResult("delay", Verdict.PASS)
    failed = FeatureResult("delay", Verdict.FAIL, detail="no ping replies")
    [row] = combine_directions({A_TO_B: [passed], B_TO_A: [failed]})
    assert row.verdict is Verdict.FAIL
    assert row.detail == "b->a: no ping replies"
    assert combine_directions({A_TO_B: [passed], B_TO_A: [passed]}) == [passed]
    lost = FeatureResult("delay", Verdict.FAIL, detail="repair failed: host down")
    [row] = combine_directions({A_TO_B: [failed], B_TO_A: [lost]})
    assert row.detail == "a->b: no ping replies; b->a: repair failed: host down"
    skipped = FeatureResult("delay", Verdict.SKIPPED, detail="not asked")
    [row] = combine_directions({A_TO_B: [skipped], B_TO_A: [skipped]})
    assert row.detail == "a->b: not asked"


@pytest.mark.asyncio
@pytest.mark.parametrize("fingerprint", [MODERN, "python3"])
async def test_live_listeners_bind_the_far_endpoints_link_address(
    monkeypatch: pytest.MonkeyPatch, fingerprint: str
) -> None:
    if fingerprint == "python3":
        fingerprint = MODERN.replace("tool:socat=1", "tool:socat=0").replace(
            "tool:python3=0", "tool:python3=1"
        )
    lab, _, test2, _ = bed(fingerprint=fingerprint)
    test2.fingerprint = fingerprint
    _fake(monkeypatch, lab)
    await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    listeners = [c for c in test2.commands if c.startswith("unset OTTO_SESSION; setsid bash -c ")]
    assert len(listeners) == 3
    for cmd in listeners:
        body = shlex.split(cmd)[5]
        if "python3" in body:
            assert f"s.bind(('{EDGE.b.ip}', " in shlex.split(body)[2], cmd
        else:
            assert f",bind={EDGE.b.ip}," in body, cmd


@pytest.mark.asyncio
async def test_a_far_endpoint_without_bash_is_missing_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, _, test2, _ = bed()
    test2.fingerprint = MODERN.replace("tool:bash=1", "tool:bash=0")
    _fake(monkeypatch, lab)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    for name in ("port range", "side", "rate"):
        assert rows[name].verdict is Verdict.UNMEASURED, name
        assert rows[name].reason is UnmeasuredReason.MISSING_TOOL
        assert rows[name].detail == "needs bash on test2"
    assert not any("setsid bash" in c for c in test2.commands)


@pytest.mark.asyncio
async def test_a_socat_probe_host_without_bash_is_missing_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The socat client's clock is bash's; the far end has bash, the probing end does not."""
    lab, test1, test2, _ = bed(fingerprint=MODERN.replace("tool:bash=1", "tool:bash=0"))
    _fake(monkeypatch, lab)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    for name in ("port range", "side", "rate"):
        assert rows[name].verdict is Verdict.UNMEASURED, name
        assert rows[name].detail == "needs bash on test1"
    assert not any("EPOCHREALTIME" in c for c in test1.commands)
    assert not any("setsid bash" in c for c in test2.commands)


@pytest.mark.asyncio
async def test_a_foreign_qdisc_is_named_and_no_repair_is_suggested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, *_ = bed()
    fake = _fake(monkeypatch, lab)
    fake.states[B_TO_A] = DirectionState(foreign=True)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    assert {r.verdict for r in rows.values()} == {Verdict.SKIPPED}
    [hint] = {r.hint for r in rows.values()}
    assert hint == (
        "link edge carries a qdisc otto did not create on b->a — otto will not touch it, "
        "so --live cannot run; see "
        "https://otto-sh.readthedocs.io/en/stable/cli/link/safety.html#clearing-is-not-creating"
    )
    assert "repair" not in hint
    assert fake.calls == []


def _inner_bash_scripts(cmd: str) -> list[str]:
    """Every script a ``bash -c <script>`` inside *cmd*'s ``sh -c`` word hands bash."""
    words = shlex.split(shlex.split(cmd)[2]) if cmd.startswith("sh -c ") else shlex.split(cmd)
    return [words[i + 2] for i in range(len(words) - 2) if words[i : i + 2] == ["bash", "-c"]]


class TestEveryCommandSurvivesElevation:
    """Otto elevates by prefix (``SUDO_PROMPT='…' sudo -S <cmd>``), which covers one simple command.

    So every command the check sends through ``check_root_run`` must reach
    ``host.run`` as ONE ``sh -c`` word (what ``impair`` and ``repair`` send is
    one simple command already), and the fully elevated line — built by
    the same ``_elevate`` every posix host uses — must parse in real bash. A
    ``for`` loop, a ``;`` list or a trailing ``&`` sent bare would split
    around ``sudo``. The commands are captured from real check runs (sandbox
    with a leftover to sweep, then live, for both probe backends), so a new
    command is covered the day it is added.
    """

    @pytest_asyncio.fixture
    async def captured(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """Every distinct text the check handed ``host.run`` across both backends' runs."""
        python3 = MODERN.replace("tool:socat=1", "tool:socat=0").replace(
            "tool:python3=0", "tool:python3=1"
        )
        raw: list[str] = []
        for fingerprint in (MODERN, python3):
            stale = (
                "otto-check-abc123 (id: 0)\n@now 9000\n@mtime 10 /var/run/netns/otto-check-abc123"
            )
            lab, test1, test2, _ = bed(fingerprint=fingerprint, stale=stale)
            test2.fingerprint = fingerprint
            test2.answer("ps -eo pid=", "4242 02:00:00 socat PIPE otto-check-abc123\n")
            _fake(monkeypatch, lab)
            await check_link(lab=lab, ident="edge", live=True)
            raw += test1.raw_commands + test2.raw_commands
        return list(dict.fromkeys(raw))

    def test_every_elevated_command_parses_in_bash(self, captured: list[str]) -> None:
        if shutil.which("bash") is None:
            pytest.skip("bash not installed")
        from otto.host.local_host import LocalHost

        for needle in (
            "ip netns add", "ip netns pids", "ps -eo pid=", "kill 4242", "pkill -f", "ping -c",
            "TCP-LISTEN",
            "python3 -c", "EPOCHREALTIME", "tc qdisc replace", "tc qdisc del", "tc filter add",
            "id -u", "grep -qx x", "wc -c", ",bind=", "s.bind(", "-T 15",
        ):  # fmt: skip
            assert any(needle in c for c in captured), f"premise: no captured command has {needle}"
        inner_scripts = [script for cmd in captured for script in _inner_bash_scripts(cmd)]
        for needle in ("grep -qx x", "wc -c", "TCP-LISTEN", "sleep 3 &&"):
            assert any(needle in script for script in inner_scripts), (
                f"premise: no inner bash script has {needle}"
            )
        for cmd in captured:
            elevated = LocalHost()._elevate(cmd).command
            parsed = subprocess.run(
                ["bash", "-n", "-c", elevated], check=False, capture_output=True, text=True
            )
            assert parsed.returncode == 0, f"{elevated!r}: {parsed.stderr}"
            for script in _inner_bash_scripts(cmd):
                # The socat clients' and listeners' own bash layer must parse too.
                inner = subprocess.run(
                    ["bash", "-n", "-c", script], check=False, capture_output=True, text=True
                )
                assert inner.returncode == 0, f"{script!r}: {inner.stderr}"
        for cmd in captured:
            # Parsing is not enough: `sudo … s=$X; echo …` parses and still runs its
            # tail unelevated. check_root_run's `sh -c`, or the expire row's timer
            # launch (otto.link.manage), which arrives as its own `bash -c` word.
            # What the calls of `impair` and `repair` send is one simple command, and
            # goes bare, so that a sudoers rule for `tc` matches it.
            words = shlex.split(cmd)
            if words[0] in ("tc", "ip"):
                assert not set(cmd) & set(";|&<>$`\n"), f"not one simple command: {cmd!r}"
                continue
            assert words[0] in ("sh", "bash"), cmd
            assert words[1:2] == ["-c"], cmd
            # The launch of a timer has its script's arguments after the script.
            assert words[3:4] in ([], ["_"]), f"not one simple command: {cmd!r}"
            parts = shlex.shlex(cmd, posix=True, punctuation_chars=True)
            parts.whitespace_split = True
            assert not [part for part in parts if set(part) <= set("();<>|&")], cmd


UNPLACED = "'test2' declares no interface and 'ip route get 10.10.201.11' gave no device there"


def test_an_unresolved_direction_is_an_unreadable_baseline() -> None:
    from otto.link.check_live import _occupied

    state = LinkState(EDGE, {A_TO_B: DirectionState()}, unresolved={B_TO_A: UNPLACED})
    assert _occupied(EDGE, state) == (
        f"could not read link {EDGE.id}'s impairment state: {UNPLACED}"
    )


@pytest.mark.asyncio
async def test_a_partial_repair_halts_the_live_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from otto.link.check_live import _Scope
    from otto.link.manage import RepairReport

    async def partial(_lab: object, *, ident: str, selector: object = None) -> RepairReport:
        return RepairReport(ident, unresolved=[UNPLACED])

    monkeypatch.setattr(check_live, "repair_link", partial)
    live = SimpleNamespace(link=EDGE, lab=None, halted=None)
    scope = _Scope(live, A_TO_B, None, applied=[None])  # ty: ignore[invalid-argument-type]
    assert await scope.repair() == f"repair failed: {UNPLACED}"


@pytest.mark.asyncio
async def test_no_step_runs_after_a_partial_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    from otto.link.manage import RepairReport

    lab, *_ = bed()
    fake = _fake(monkeypatch, lab)

    async def partial(lab: object, *, ident: str, selector: Selector | None = None) -> RepairReport:
        await fake.repair_link(lab, ident=ident, selector=selector)
        return RepairReport(ident, unresolved=[UNPLACED])

    monkeypatch.setattr(check_live, "repair_link", partial)
    report = await check_link(lab=lab, ident="edge", live=True, from_host="test1")
    rows = _live(report, "test1")
    assert rows["read-back"].verdict is Verdict.FAIL
    assert rows["read-back"].detail == f"repair failed: {UNPLACED}"
    assert rows["loss"].verdict is Verdict.SKIPPED
    assert rows["loss"].hint == f"repair failed: {UNPLACED}"
    assert len(fake.impairs()) == 1
