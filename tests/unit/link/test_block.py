"""``async with host.impaired(…)`` and ``impaired_link(…)``: what is there after the block.

The first part is about the decisions, without a host. In the second one ``eth1``
of the model host ``test1`` is impaired, by the host itself or as one end of the
link ``edge``. Time passes only when a test says so, and an expire timer comes
due only when a test says so.
"""

import asyncio
import dataclasses
import itertools
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, ClassVar

import pytest

from otto import invocation
from otto.host.errors import SwitchedSessionEndedError
from otto.link.block import (
    Earlier,
    Footprint,
    Leaving,
    PutBack,
    Unlike,
    footprint_of,
    leaving,
    put_back,
)
from otto.link.hostio import (
    ImpairmentRefusedError,
    ImpairmentRestoreError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
    root_run,
)
from otto.link.impairer import register_impairer
from otto.link.netem import NetEmImpairer
from otto.link.params import (
    Guard,
    ImpairmentParams,
    ScopedState,
    Selector,
    is_the_same_but_for_rounding,
)
from otto.link.receive import device_removal_command, redirect_commands
from otto.link.sitecore import UnfinishedCleanupError, make_changes
from otto.models.base import Cred
from tests._fixtures.elevation_shell import ElevationSession, ElevationShell, attach
from tests._fixtures.ip_link import link_line

from ._impaired_host import (
    AT_PORT,
    AT_SIBLING,
    BOTH,
    D7,
    D50,
    FORMS,
    L5,
    PORT,
    SCOPES,
    SIBLING,
    WAYS,
    Options,
)
from ._impaired_host import Host as ImpairedHost
from ._link_shared import IP_LINKS, _printing, _warnings
from ._timer_host import (
    VirtualClock,
    catch_force_exit_hooks,
    install_clock,
    never_whole,
    timer_line,
)
from .test_link_host_parity import IFB, _log_in_above, _log_in_elsewhere, _log_in_here, _with
from .test_timers_in_a_change import _discard_fails

UNPRINTED = ImpairmentParams()
G22 = Guard(source_ports=frozenset({22}))

####################
#  The decisions
####################

WHOLE = ScopedState.whole_link
CLEAN = ScopedState.clean()


def _ports(**params: ImpairmentParams) -> ScopedState:
    of = {"port": PORT, "sibling": SIBLING}
    return ScopedState.from_selectors(
        selectors={of[name]: (4 + n, p) for n, (name, p) in enumerate(params.items())}
    )


@pytest.mark.parametrize(
    ("state", "whole", "port"),
    [
        (CLEAN, Unlike.ABSENT, Unlike.ABSENT),
        (ScopedState.foreign(), Unlike.NOT_MINE, Unlike.NOT_MINE),
        (WHOLE(params=D50), D50, Unlike.NOT_MINE),
        (WHOLE(params=UNPRINTED), Unlike.UNREADABLE, Unlike.NOT_MINE),
        (_ports(port=D50, sibling=D7), Unlike.NOT_MINE, D50),
        (_ports(sibling=D7), Unlike.NOT_MINE, Unlike.ABSENT),
        (_ports(port=UNPRINTED), Unlike.NOT_MINE, Unlike.UNREADABLE),
        (_ports(port=D50, sibling=UNPRINTED), Unlike.NOT_MINE, D50),
    ],
)
def test_footprints(state: ScopedState, whole: Footprint, port: Footprint) -> None:
    assert footprint_of(state, None) == whole
    assert footprint_of(state, PORT) == port


def _us(micros: int) -> ImpairmentParams:
    return ImpairmentParams(delay_ms=micros / 1000)


@pytest.mark.parametrize(
    ("now", "applied", "expire", "launched_at", "decided"),
    [
        (Unlike.UNREADABLE, L5, None, None, Leaving.FAILED),
        (L5, L5, None, None, Leaving.PUT_BACK),
        (L5, L5, 30, 0.0, Leaving.PUT_BACK),
        (_us(296), _us(299), None, None, Leaving.PUT_BACK),
        (_us(291), _us(299), None, None, Leaving.CONFLICT),
        (_us(300), _us(299), None, None, Leaving.CONFLICT),
        (_us(5_020_000), _us(5_000_000), None, None, Leaving.CONFLICT),
        (Unlike.ABSENT, Unlike.ABSENT, None, None, Leaving.PUT_BACK),
        (Unlike.ABSENT, L5, 30, 70.0, Leaving.PUT_BACK),
        (Unlike.ABSENT, L5, 30, 71.0, Leaving.CONFLICT),
        (Unlike.ABSENT, L5, None, None, Leaving.CONFLICT),
        (Unlike.ABSENT, L5, 30, None, Leaving.CONFLICT),
        (D50, L5, 30, 0.0, Leaving.CONFLICT),
        (Unlike.NOT_MINE, L5, 30, 0.0, Leaving.CONFLICT),
        (D50, Unlike.ABSENT, None, None, Leaving.CONFLICT),
    ],
)
def test_leaving(
    now: Footprint,
    applied: Footprint,
    expire: int | None,
    launched_at: float | None,
    decided: Leaving,
) -> None:
    """At the time 100."""
    assert (
        leaving(now=now, applied=applied, expire=expire, launched_at=launched_at, clock=100.0)
        is decided
    )


@pytest.mark.parametrize(
    ("earlier", "survivors", "back"),
    [
        (Earlier(Unlike.ABSENT), False, PutBack(ImpairmentParams())),
        (Earlier(D50, None, G22), False, PutBack(D50, None, G22)),
        (Earlier(D50, 101.0, G22), False, PutBack(D50, 101.0, G22)),
        (Earlier(D50, 100.0, G22), False, PutBack(ImpairmentParams())),
        (Earlier(D50, 101.0, G22), True, PutBack(D50, None, G22)),
        (Earlier(D50, 99.0), True, PutBack(ImpairmentParams())),
    ],
    ids=["nothing", "no timer", "a timer", "over", "a survivor", "a survivor, over"],
)
def test_what_is_put_back(earlier: Earlier, survivors: bool, back: PutBack) -> None:
    """At the time 100."""
    assert put_back(earlier, clock=100.0, survivors=survivors) == back


####################
#  The model host
####################


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    never_whole(monkeypatch)
    return install_clock(monkeypatch)


class Host(ImpairedHost):
    """The marked host, with a block to impair it, and what a block makes of its state."""

    def block(
        self, form: str = "host", way: str | None = None, **options: Any
    ) -> AbstractAsyncContextManager[Any]:
        return self.block_of(form, options, way)

    def own(self, way: str, selector: Selector | None = None) -> Footprint:
        return footprint_of(self.tree(way), selector)


def _of_the_block(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The warnings that say what leaving a block could not do."""
    told = ("not put back", "was put back, but", "back was cut short")
    return [w for w in _warnings(caplog) if any(text in w for text in told)]


async def _run(
    block: AbstractAsyncContextManager[Any],
    act: Callable[[], object] = lambda: None,
    ending: str = "returned",
) -> BaseException | None:
    """Enter *block*, *act*, end the body as *ending* says, and return what was raised."""

    async def body() -> None:
        async with block:
            done = act()
            if isinstance(done, Awaitable):
                await done
            if ending == "raised":
                raise KeyError("the body's")
            if ending == "cancelled":
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
                await asyncio.sleep(0)

    [ended] = await asyncio.gather(asyncio.ensure_future(body()), return_exceptions=True)
    return ended


ENDINGS = pytest.mark.parametrize("ending", ["returned", "raised", "cancelled"])
RAISED: dict[str, type[BaseException]] = {
    "raised": KeyError,
    "cancelled": asyncio.CancelledError,
}


def _assert_ended(
    raised: BaseException | None, ending: str, caplog: pytest.LogCaptureFixture, said: str = ""
) -> str:
    """Assert that the caller sees what it has to, and return the text; *said* is in it."""
    if not said:
        assert type(raised) is RAISED.get(ending, type(None)), raised
        assert _of_the_block(caplog) == []
        return ""
    if ending == "returned":
        assert isinstance(raised, ImpairmentRestoreError), raised
        assert raised.__cause__ is not None
        assert _of_the_block(caplog) == []
        text = str(raised)
    else:
        assert type(raised) is RAISED[ending]
        [text] = _of_the_block(caplog)
    assert said in text
    return text


####################
#  Every way out
####################


@dataclasses.dataclass(frozen=True)
class Exit:
    """A row of what can be there when a block is left, and what is there after it."""

    earlier: Options | None
    own_expire: int | None
    act: str
    after: Footprint
    timer: float | None = None
    """When the timer that is there after it ends."""

    said: str = ""


EXITS = {
    "1": Exit({"delay": 50}, None, "reads fail", BOTH, None, "scripted"),
    "2a": Exit(None, 900, "nothing", Unlike.ABSENT),
    "2b": Exit({"delay": 50}, 900, "nothing", D50),
    "2c": Exit({"delay": 50, "expire": 600}, 900, "nothing", D50, 600.0),
    "2d": Exit({"delay": 50, "expire": 20}, 900, "nothing", Unlike.ABSENT),
    "3a": Exit(None, 30, "expires", Unlike.ABSENT),
    "3b": Exit({"delay": 50}, 30, "expires", D50),
    "3c": Exit({"delay": 50, "expire": 600}, 30, "expires", D50, 600.0),
    "3d": Exit({"delay": 50, "expire": 20}, 30, "expires", Unlike.ABSENT),
    "4": Exit({"delay": 50}, 900, "cleared", Unlike.ABSENT, None, "somebody else changed it"),
    "5": Exit({"delay": 50}, None, "cleared", Unlike.ABSENT, None, "somebody else changed it"),
    "6": Exit({"delay": 50}, 900, "changed", ImpairmentParams(delay_ms=9.0), None, "somebody else"),
}
FULL = dict.fromkeys(("2c", "1", "6"), ("returned", "raised", "cancelled"))


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
@pytest.mark.parametrize(
    ("row", "ending"), [(row, e) for row in EXITS for e in FULL.get(row, ("returned",))]
)
async def test_every_way_out(
    row: str,
    ending: str,
    port: bool,
    way: str,
    form: str,
    clock: VirtualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    case, bed = EXITS[row], Host()
    at, selector = (AT_PORT, PORT) if port else ({}, None)
    sibling: list[int] = []
    if port:
        sibling = await bed.impair(way=way, delay=7, expire=9999, **AT_SIBLING)
    if case.earlier is not None:
        await bed.impair(way=way, **case.earlier, **at)

    async def act() -> None:
        clock.now += 25
        verified = L5 if case.earlier is None else BOTH
        assert bed.own(way, selector) == verified
        if case.act == "expires":
            [own] = [group for group in bed.timers.alive() if group not in sibling]
            bed.timers.comes_due(own)
            assert bed.own(way, selector) is Unlike.ABSENT, "the premise"
        elif case.act == "cleared":
            await bed.host.repair(interface="eth1", direction=way, **at)
        elif case.act == "changed":
            await bed.impair(way=way, delay=9, loss=0, **at)
        elif case.act == "reads fail":
            bed.model.failing.append(f"tc qdisc show dev {bed.device(way)}")

    raised = await _run(bed.block(form, way, loss=5, expire=case.own_expire, **at), act, ending)
    bed.model.failing.clear()
    text = _assert_ended(raised, ending, caplog, case.said)
    if case.said:
        assert "test1/eth1" in text
        assert ("otto host test1 repair" in text) is (case.after is not Unlike.ABSENT)
    assert bed.own(way, selector) == case.after
    if case.after is Unlike.ABSENT and not port:
        assert (bed.model.rx.clean, bed.model.tree("eth1").qdisc) == (True, "")
    bed.assert_none_is_paused()
    mine = [group for group in bed.timers.alive() if group not in sibling]
    assert len(mine) == (case.timer is not None)
    if case.timer is not None:
        assert case.timer <= bed.ends()[mine[0]][2] <= case.timer + 2
        bed.timers.comes_due(mine[0])
        assert bed.own(way, selector) is Unlike.ABSENT
    if port:
        assert bed.own(way, SIBLING) == D7
        assert bed.timers.running().count(sibling[0]) == 1
        assert not bed.timers.signalled(sibling[0])


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("last", [False, True], ids=["beside a sibling", "the last one"])
@pytest.mark.parametrize("row", ["3a", "3b", "3c", "3d"])
async def test_expiry_of_what_is_received(
    row: str, last: bool, form: str, clock: VirtualClock
) -> None:
    case, bed = EXITS[row], Host()
    if not last:
        await bed.impair(way="in", delay=7, **AT_SIBLING)
    if case.earlier is not None:
        await bed.impair(way="in", **case.earlier, **AT_PORT)

    def expires() -> None:
        bed.timers.comes_due(bed.timers.newest())
        assert bed.model.rx.clean is last
        bed.model.sudo_commands.clear()

    assert await _run(bed.block(form, "in", loss=5, expire=30, **AT_PORT), expires) is None
    assert bed.own("in", PORT) == case.after
    made = [c for c in bed.model.sudo_commands if c in redirect_commands("eth1", IFB)]
    assert bool(made) is (last and case.after == D50)
    assert bed.model.rx.clean is (last and case.after is Unlike.ABSENT)


@pytest.mark.asyncio
@FORMS
async def test_a_timer_that_is_removing_the_hook_does_not_fail_the_exit(
    form: str, clock: VirtualClock
) -> None:
    """The hook is first looked at when the block's own timer is paused."""
    bed = Host()
    await bed.impair(way="in", delay=50)

    def act() -> None:
        own = bed.timers.newest()
        bed.timers.when("tc filter show dev eth1 parent ffff:", lambda: bed.timers.comes_due(own))

    assert await _run(bed.block(form, "in", loss=5, expire=30), act) is None
    assert bed.own("in") == D50
    assert bed.timers.alive() == []


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("which", [0, 1], ids=["out", "in"])
async def test_a_timer_that_could_not_be_started_again_refuses_the_entry(
    which: int, form: str, clock: VirtualClock
) -> None:
    bed = Host()
    pids = await bed.impair(delay=50, expire=600)
    [shell] = [p for p in bed.timers.procs if p.pid == pids[which]]
    shell.age = "?"
    before = bed.there()
    ran: list[bool] = []
    raised = await _run(bed.block(form, loss=5), lambda: ran.append(True))
    assert ran == []
    assert isinstance(raised, ImpairmentRefusedError)
    assert f"expire timer {pids[which]}" in str(raised)
    assert "cannot read when it ends" in str(raised)
    assert bed.there() == before
    assert not bed.timers.signalled(pids[which])
    bed.assert_none_is_paused()


@pytest.mark.asyncio
@FORMS
@WAYS
async def test_a_host_that_cannot_start_a_timer_refuses_the_entry(
    way: str, form: str, clock: VirtualClock
) -> None:
    """An earlier otto started the timer there. Without one there is nothing to start again."""
    bed = Host()
    [pid] = await bed.impair(way=way, delay=50, expire=600)
    bed.host.has_bash = False
    before = bed.there()
    ran: list[bool] = []
    raised = await _run(bed.block(form, way, loss=5), lambda: ran.append(True))
    assert ran == []
    assert isinstance(raised, ImpairmentRefusedError)
    assert f"expire timer {pid}" in str(raised)
    assert "has_bash" in str(raised)
    assert bed.there() == before
    assert not bed.timers.signalled(pid)
    bed.timers.comes_due(pid)
    assert await _run(bed.block(form, way, loss=5)) is None


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("left", [100, 900], ids=["the other first", "the other last"])
async def test_of_several_earlier_timers_the_first_one_counts(
    left: int, form: str, clock: VirtualClock
) -> None:
    """A host with two of them for one interface would lose the impairment to the first."""
    bed = Host()
    await bed.impair(way="out", delay=50, expire=600)
    bed.timers.seed(timer_line(4242, "another", "eth1", expire=300 + left))
    assert sorted(end for _way, _port, end in bed.ends().values()) == sorted([left, 600.0])
    assert await _run(bed.block(form, "out", loss=5)) is None
    assert bed.own("out") == D50
    [(_way, _port, end)] = bed.ends().values()
    assert end == min(left, 600.0)


####################
#  Interrupts
####################


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize(("form", "at"), [("host", {}), ("link", AT_PORT)], ids=["host", "port"])
async def test_an_interrupt_at_any_command(
    form: str, at: Options, after: bool, clock: VirtualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Until every site is changed all of it is rolled back, and from then on it is left."""
    selector = PORT if at else None
    seen: set[str] = set()
    entered: list[bool] = []

    async def entering(*args: Any, **kw: Any) -> Any:
        """Note when every site was changed, by what the entry itself was told."""
        records = await make_changes(*args, **kw)
        entered.append(True)
        return records

    monkeypatch.setattr("otto.link.block.make_changes", entering)
    for nth in itertools.count(1):
        bed = Host()
        old = await bed.impair(delay=50, expire=600, **at)
        before, earlier = bed.there(), bed.ends()
        assert list(earlier.values()) == [("out", selector, 600.0), ("in", selector, 600.0)]
        bed.timers.count = 0
        entered.clear()
        ran: list[bool] = []
        task = asyncio.ensure_future(
            _run_in(bed.block(form, loss=5, expire=30, **at), lambda ran=ran: ran.append(True))
        )
        hooks = bed.timers.after_nth if after else bed.timers.before_nth
        hooks[nth] = lambda task=task: task.cancel() and None
        [ended] = await asyncio.gather(task, return_exceptions=True)
        if hooks:
            break  # the block sends fewer commands than that
        assert isinstance(ended, asyncio.CancelledError), (nth, ended)
        assert [bed.own(way, selector) for way in ("out", "in")] == [D50, D50], nth
        bed.assert_none_is_paused()
        assert bed.there()[:3] == before[:3], nth
        if entered:
            assert not set(bed.ends()) & set(old), nth
            assert sorted(way for way, _port, _end in bed.ends().values()) == ["in", "out"], nth
            for _way, port, end in bed.ends().values():
                assert port == selector, nth
                assert 600.0 <= end <= 602.0, nth
        else:
            assert bed.ends() == earlier, nth
            assert not ran, nth
        seen.add("left" if ran else "put back before the body" if entered else "rolled back")
    assert seen == {"rolled back", "put back before the body", "left"}


async def _run_in(block: AbstractAsyncContextManager[Any], act: Callable[[], object]) -> None:
    async with block:
        act()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["returned", "raised"])
async def test_a_second_interrupt_waits(ending: str, clock: VirtualClock) -> None:
    """The block is left whole, and the cancellation is then raised, over the body's error too."""
    bed = Host()
    await bed.impair(delay=50, expire=600)
    body = KeyError("the body's")

    async def work() -> None:
        async with bed.block(loss=5):
            for nth in (3, 9, 14):
                bed.timers.before_nth[bed.timers.count + nth] = task.cancel
            if ending == "raised":
                raise body

    task = asyncio.ensure_future(work())
    with pytest.raises(asyncio.CancelledError) as cancelled:
        await task
    assert bed.timers.before_nth == {}, "the premise: it was interrupted three times"
    assert bed.both() == [D50, D50]
    assert len(bed.timers.running()) == 2
    if ending == "raised":
        assert body in _behind(cancelled.value)


def _behind(error: BaseException | None) -> list[BaseException]:
    """Return what was being handled when *error* was raised, and what then, and so on."""
    found: list[BaseException] = []
    while error is not None and error.__context__ is not None:
        error = error.__context__
        found.append(error)
    return found


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["conflict", "failure", "deadline"])
async def test_what_a_cancelled_body_is_told(
    what: str,
    clock: VirtualClock,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bed = Host()
    await bed.impair(delay=50)

    def act() -> None:
        if what == "conflict":
            bed.tc("in", "tc qdisc replace dev {dev} root handle 6f74: netem loss 9%")
        elif what == "failure":
            bed.model.fail_on = f"tc qdisc replace dev {IFB}"
        else:
            policy = dataclasses.replace(invocation.current_policy(), teardown_deadline=0.0)
            monkeypatch.setattr(invocation, "current_policy", lambda: policy)

    raised = await _run(bed.block(loss=5), act, "cancelled")
    assert isinstance(raised, asyncio.CancelledError)
    [text] = _of_the_block(caplog)
    verb = "impair" if what == "failure" else "repair"
    assert f"otto host test1 {verb} -i eth1 --direction in" in text
    if what == "conflict":
        assert "has [loss 9%] now, where the block left [delay 50ms loss 5%]" in text
        assert "Before the block it had [delay 50ms]" in text
    elif what == "failure":
        assert "test1/eth1 (in) was not put back: " in text
    else:
        assert "putting test1/eth1 (in) back was cut short" in text
        assert "test1/eth1 was not put back, because otto was stopped before its turn" in text
        assert "--direction out" in text
        return
    assert "test1/eth1 was" not in text
    assert bed.own("out") == D50


####################
#  What does not go
####################


def _survives(bed: Host, pid: int, how: str) -> None:
    """Make the discard of *pid* fail, so that it is paused, running, or nobody can say."""
    _discard_fails(bed.model, pid, how if how == "running" else "stopped")
    if how == "unknown":
        table = bed.timers

        def fails() -> None:
            table.ps_fails = True
            # The listing after the kill, and the one that asks what became of them.
            table.when("ps -", lambda: table.when("ps -", works, after=True), after=True)

        def works() -> None:
            table.ps_fails = False

        table.when("kill -KILL", fails)


HOW = pytest.mark.parametrize("how", ["stopped", "running", "unknown"])


@pytest.mark.asyncio
@HOW
async def test_a_timer_that_survives_its_discard_at_entry(
    how: str, clock: VirtualClock, caplog: pytest.LogCaptureFixture
) -> None:
    bed = Host()
    out, received = await bed.impair(delay=50, expire=600)
    _survives(bed, out, how)
    ran: list[bool] = []
    raised = await _run(bed.block(loss=5, expire=900), lambda: ran.append(True))
    assert ran == []
    text = str(raised)
    assert type(raised) is LinkCommandFailedError
    assert type(raised.__cause__) is LinkCommandFailedError, "why it was not removed"
    assert text.startswith("the block was not entered, because the earlier expire timer(s) ")
    assert "impaired as asked" not in text
    assert bed.both() == [D50, D50]
    alive = [group for group in bed.timers.alive() if group != out]
    assert len(alive) == 1, "one for what it receives, and no second one for what it sends"
    assert received not in alive
    assert _of_the_block(caplog) == []
    assert f"(pid {out})" in text
    assert "'otto host test1 repair -i eth1 --direction out'" in text
    assert "paused" in text, "leaving has paused it again"


@pytest.mark.asyncio
@HOW
async def test_a_timer_that_survives_its_discard_at_exit(
    how: str, clock: VirtualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """It is the block's own. What was there before stands, and so does its timer."""
    bed = Host()
    await bed.impair(way="out", delay=50, expire=600)
    own: list[int] = []

    def act() -> None:
        own.append(bed.timers.newest())
        _survives(bed, own[0], how)

    raised = await _run(bed.block(way="out", loss=5, expire=900), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert bed.own("out") == D50
    assert bed.timers.alive() == sorted([*own, bed.timers.newest()])
    assert not bed.timers.stopped(bed.timers.newest())
    text = str(raised)
    assert text.startswith("test1/eth1 was put back, but ")
    assert f"(pid {own[0]})" in text
    said = "is still there: it is paused" if how == "stopped" else "may still be running"
    assert f"an expire timer (pid {own[0]}) {said}" in text
    assert isinstance(raised.__cause__, LinkCommandFailedError)
    assert "'otto host test1 repair -i eth1 --direction out'" in text


@pytest.mark.asyncio
@HOW
async def test_an_impair_says_of_such_a_timer_what_it_always_did(
    how: str, clock: VirtualClock, caplog: pytest.LogCaptureFixture
) -> None:
    bed = Host()
    [pid] = await bed.impair(way="out", delay=50, expire=600)
    _survives(bed, pid, how)
    if how == "stopped":
        await bed.impair(way="out", loss=5)
        assert "they are paused, so they cannot clear anything" in _warnings(caplog)[0]
    else:
        with pytest.raises(UnfinishedCleanupError, match="could not be removed and may still"):
            await bed.impair(way="out", loss=5)
    assert bed.own("out") == BOTH


@pytest.mark.asyncio
async def test_a_device_that_does_not_go_at_entry(clock: VirtualClock) -> None:
    bed = Host()
    await bed.impair(way="in", delay=50)
    bed.model.fail_on = device_removal_command(IFB)
    ran: list[bool] = []
    raised = await _run(bed.block(way="in", delay=0), lambda: ran.append(True))
    assert bed.model.fail_on is None, "the premise"
    assert ran == []
    assert type(raised) is LinkCommandFailedError
    assert str(raised) == (
        "the block was not entered, because what otto redirects from test1/eth1 (in) was not "
        "wholly removed. Everything is as it was before"
    )
    assert bed.own("in") == D50
    assert bed.model.rx.hooks == {"eth1": [IFB]}


async def _hangs() -> None:
    await asyncio.Event().wait()


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("way", [None, "in"], ids=["both", "in"])
@pytest.mark.parametrize("at", ["tc qdisc del dev eth1 ingress", device_removal_command(IFB)])
async def test_the_deadline_comes_while_the_device_goes(
    at: str,
    way: str | None,
    form: str,
    clock: VirtualClock,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The impairment is gone by then. The rest is named, and so is a site that was not reached."""
    bed = Host()
    policy = dataclasses.replace(invocation.current_policy(), teardown_deadline=0.0)

    async def interrupted() -> None:
        monkeypatch.setattr(invocation, "current_policy", lambda: policy)
        task.cancel()
        await _hangs()

    task = asyncio.ensure_future(
        _run_in(
            bed.block(form, way, loss=5, expire=900),
            lambda: bed.timers.meanwhile(at, interrupted),
        )
    )
    with pytest.raises(asyncio.CancelledError):
        await task
    assert bed.own("in") is Unlike.ABSENT, "the premise"
    assert IFB in bed.model.rx.ifbs, "the premise"
    [text] = _of_the_block(caplog)
    assert "test1/eth1 (in) was put back, but " in text
    assert "otto host test1 repair -i eth1 --direction in'" in text
    assert ("test1/eth1 was not put back, because otto was stopped" in text) is (way is None)


@pytest.mark.asyncio
@FORMS
@WAYS
async def test_the_deadline_comes_in_the_rollback_of_the_entry(
    way: str,
    form: str,
    clock: VirtualClock,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bed = Host()
    dev = bed.device(way)
    policy = dataclasses.replace(invocation.current_policy(), teardown_deadline=0.0)

    async def interrupted() -> None:
        assert bed.own(way) == L5, "the premise"
        monkeypatch.setattr(invocation, "current_policy", lambda: policy)
        task.cancel()
        bed.timers.meanwhile(f"tc qdisc show dev {dev}", _hangs)
        await _hangs()

    def made() -> None:
        bed.timers.meanwhile(f"tc qdisc show dev {dev}", interrupted)

    bed.timers.when(f"tc qdisc replace dev {dev}", made)
    task = asyncio.ensure_future(bed.block(form, way, loss=5).__aenter__())
    with pytest.raises(asyncio.CancelledError):
        await task
    assert bed.own(way) == L5, "the premise"
    said = "; ".join(_warnings(caplog))
    where = "test1/eth1" if way == "out" else "test1/eth1 (in)"
    assert f"putting {where} back was cut short" in said
    assert "look with 'otto host test1 impairments'" in said
    line = f"'otto host test1 repair -i eth1 --direction {way}' clears every port there"
    assert line in said


@pytest.mark.asyncio
@FORMS
@SCOPES
@pytest.mark.parametrize("since", ["the clear", "the hook went"])
async def test_a_device_that_somebody_else_uses_by_now(
    since: str, port: bool, form: str, clock: VirtualClock
) -> None:
    bed, at = Host(), AT_PORT if port else {}

    def shared() -> None:
        if since == "the clear":
            bed.model.rx.hooks["eth1"].append("ifb-lab")
        else:
            bed.model.rx.ifbs[IFB] = dataclasses.replace(bed.model.rx.ifbs[IFB], index=99)

    def act() -> None:
        step = (
            f"tc qdisc del dev {IFB} root" if since == "the clear" else "tc qdisc del dev eth1 in"
        )
        bed.timers.when(step, shared, after=True)

    raised = await _run(bed.block(form, "in", loss=5, **at), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert str(raised).startswith("test1/eth1 (in) was put back, but ")
    assert IFB in str(raised)
    assert IFB in bed.model.rx.ifbs
    assert bed.own("in") is Unlike.ABSENT


CHILD = "qdisc tbf 8003: parent {root}:1 rate 1Mbit burst 10Kb lat 50ms\n"
"""What somebody hung under the root of a whole impairment. Deleting the root takes it along."""


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize("root", ["6f74", "8001"], ids=["marked", "unmarked"])
@pytest.mark.parametrize("when", ["entry", "exit"])
async def test_a_qdisc_that_somebody_hung_under_the_impairment(
    when: str, root: str, way: str, form: str, clock: VirtualClock
) -> None:
    bed = Host()

    def hung() -> None:
        tree = bed.model.tree(bed.device(way))
        tree.qdisc = tree.qdisc.replace("6f74:", f"{root}:") + CHILD.format(root=root)

    if when == "entry":
        await bed.impair(way=way, delay=50)
        hung()
    ran: list[bool] = []
    act = hung if when == "exit" else lambda: ran.append(True)
    raised = await _run(bed.block(form, way, loss=5), act)
    assert ran == []
    assert CHILD.format(root=root) in bed.model.tree(bed.device(way)).qdisc
    if when == "entry":
        assert isinstance(raised, ImpairmentRefusedError)
        return
    assert isinstance(raised, ImpairmentRestoreError)
    text = str(raised)
    assert "somebody else changed it" in text
    assert "repair" not in text
    assert f"'tc qdisc show dev {bed.device(way)}' on test1 shows it" in text


@pytest.mark.asyncio
async def test_a_device_that_does_not_go_at_exit(clock: VirtualClock) -> None:
    bed = Host()

    def act() -> None:
        bed.model.fail_on = device_removal_command(IFB)

    raised = await _run(bed.block(way="in", delay=50), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert str(raised).startswith("test1/eth1 (in) was put back, but what otto redirects")
    assert bed.own("in") is Unlike.ABSENT


####################
#  One site and the other
####################


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("how", ["refused", "not verified"])
async def test_the_second_site_fails(how: str, form: str, clock: VirtualClock) -> None:
    bed = Host()
    old = await bed.impair(delay=50, expire=600)
    earlier = bed.ends()
    if how == "refused":
        bed.model.tree(IFB).qdisc = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"
    else:
        bed.model.broken = f"tc qdisc replace dev {IFB}"
    before = bed.there()
    ran: list[bool] = []
    raised = await _run(bed.block(form, loss=5), lambda: ran.append(True))
    assert ran == []
    assert type(raised) is (ImpairmentRefusedError if how == "refused" else LinkCommandFailedError)
    assert bed.there()[:3] == before[:3]
    there = dict(earlier)
    if how == "refused":
        del there[old[1]]  # over somebody else's root it could only do harm
    assert bed.ends() == there
    bed.assert_none_is_paused()


@pytest.mark.asyncio
async def test_a_slow_second_site(clock: VirtualClock) -> None:
    """Its own timer cannot have ended yet, though the one of the first site has."""
    bed = Host()
    await bed.impair(delay=50)
    bed.timers.when(f"tc qdisc replace dev {IFB}", lambda: setattr(clock, "now", 20.0))

    async def act() -> None:
        first, second = bed.timers.alive()
        assert second == bed.timers.newest()
        bed.timers.comes_due(first)
        assert clock.now == 30.0
        clock.now = 32.0
        await bed.host.repair(interface="eth1", direction="in")
        clock.now = 35.0

    raised = await _run(bed.block(loss=5, expire=30), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert "test1/eth1 (in) was not put back" in str(raised)
    assert "test1/eth1 was" not in str(raised)
    assert bed.both() == [D50, Unlike.ABSENT]


@pytest.mark.asyncio
async def test_somebody_elses_root_with_the_same_parameters(clock: VirtualClock) -> None:
    bed = Host()

    def act() -> None:
        tree = bed.model.tree("eth1")
        tree.qdisc = tree.qdisc.replace("6f74:", "8001:")
        assert bed.own("out") == L5, "the premise: only the mark tells"

    raised = await _run(bed.block(way="out", loss=5), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert "8001:" in bed.model.tree("eth1").qdisc


@pytest.mark.asyncio
@FORMS
async def test_a_listing_that_is_cut_off_is_not_an_empty_one(
    form: str, clock: VirtualClock
) -> None:
    bed = Host()
    await bed.impair(way="out", delay=50)
    read = bed.model._read

    def act() -> None:
        _printing(bed.model, "tc qdisc show dev eth1", lambda _said: "Dump was interrupted\n")

    raised = await _run(bed.block(form, "out", loss=5, expire=30), act)
    bed.model._read = read  # type: ignore[method-assign]
    assert isinstance(raised, ImpairmentRestoreError)
    assert isinstance(raised.__cause__, LinkCommandFailedError)
    assert bed.own("out") == BOTH


class _Angry(NetEmImpairer):
    """An impairer of a project that raises an error of its own when it is told to."""

    host_families: ClassVar[frozenset[str]] = frozenset({"unix"})
    refuses: ClassVar[bool] = False

    def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str:
        if self.refuses and netdev == IFB:
            raise ValueError("not this device")
        return super().apply_command(netdev, params=params)


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("what", ["conflict", "an error of the impairer"])
async def test_one_site_in_conflict_does_not_keep_the_other(
    what: str, form: str, clock: VirtualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What is received is left first."""
    register_impairer("angry", _Angry, overwrite=True)
    bed = Host(fields=dict(_with("angry")))
    await bed.impair(delay=50)

    def act() -> None:
        if what == "conflict":
            bed.tc("in", "tc qdisc replace dev {dev} root handle 6f74: netem loss 9%")
        else:
            monkeypatch.setattr(_Angry, "refuses", True)

    raised = await _run(bed.block(form, loss=5), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert "test1/eth1 (in) was not put back" in str(raised)
    assert "test1/eth1 was" not in str(raised)
    assert bed.own("out") == D50
    if what != "conflict":
        assert "not this device" in str(raised)


@pytest.mark.asyncio
@FORMS
@WAYS
async def test_a_conflict_leaves_the_blocks_timer(form: str, way: str, clock: VirtualClock) -> None:
    bed = Host()
    line = "tc qdisc replace dev {dev} root handle 6f74: netem loss 9%"
    raised = await _run(bed.block(form, way, loss=5, expire=30), lambda: bed.tc(way, line))
    assert isinstance(raised, ImpairmentRestoreError)
    assert bed.own(way) == ImpairmentParams(loss_pct=9.0)
    [own] = bed.timers.running()
    bed.timers.comes_due(own)
    assert bed.own(way) is Unlike.ABSENT


####################
#  What the texts advise
####################


@pytest.mark.asyncio
async def test_the_repair_of_one_direction_leaves_the_other(clock: VirtualClock) -> None:
    """The repair of the link would end what was put back in the other direction too."""
    bed = Host()
    await bed.impair(way="out", delay=50, expire=600)
    await bed.impair(way="in", delay=7)
    line = "tc qdisc replace dev {dev} root handle 6f74: netem loss 9%"
    raised = await _run(bed.block("link", loss=5), lambda: bed.tc("in", line))
    assert bed.own("out") == D50
    text = str(raised)
    assert "'otto host test1 repair -i eth1 --direction in' clears it" in text
    assert "otto link" not in text


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
async def test_no_repair_is_said_to_clear_what_otto_did_not_make(
    port: bool, way: str, form: str, clock: VirtualClock
) -> None:
    bed, at = Host(), AT_PORT if port else {}

    def act() -> None:
        tbf = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"
        if way == "out":
            bed.model.qdisc, bed.model.filters[:] = tbf, []
            bed.model.tree("eth1").qdisc, bed.model.tree("eth1").filters[:] = tbf, []
        else:
            bed.model.tree(IFB).qdisc, bed.model.tree(IFB).filters[:] = tbf, []

    raised = await _run(bed.block(form, way, loss=5, **at), act)
    assert isinstance(raised, ImpairmentRestoreError)
    text = str(raised)
    assert "somebody else changed it" in text
    assert "repair" not in text
    assert f"'tc qdisc show dev {bed.device(way)}' on test1 shows it" in text


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize(
    ("args", "why"),
    [
        ("limit 1000 loss 9%", "somebody else changed it"),
        ("limit 500 loss 5%", "otto cannot read 'limit 500' in what is there"),
    ],
    ids=["another loss", "what otto cannot write"],
)
async def test_a_netem_without_the_mark_is_shown_and_not_repaired(
    args: str, why: str, way: str, form: str, clock: VirtualClock
) -> None:
    """The host's repair refuses it, and no repair takes one on otto's own device."""
    bed = Host()

    def act() -> None:
        bed.model.tree(bed.device(way)).qdisc = f"qdisc netem 8002: root refcnt 2 {args}"

    text = str(await _run(bed.block(form, way, loss=5), act))
    assert why in text
    assert "otto host" not in text
    assert f"'tc qdisc show dev {bed.device(way)}' on test1 shows" in text
    assert ("'otto link repair <link>' clears it when a link places on eth1" in text) is (
        way == "out"
    )


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
async def test_the_repair_before_a_block_says_when_it_clears_every_port(
    port: bool, way: str, form: str, clock: VirtualClock
) -> None:
    bed, at = Host(), AT_PORT if port else {}
    await bed.impair(way=way, delay=50, expire=600, **at)
    for proc in bed.timers.procs:
        proc.stat = "T"
    raised = await _run(bed.block(form, way, loss=5, **at))
    assert isinstance(raised, ImpairmentRefusedError)
    assert "it is paused" in str(raised)
    assert ("which clears every port there" in str(raised)) is (not port)


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("scoped", [False, True], ids=["ports now", "all of it now"])
async def test_the_advice_is_for_what_is_there_now(
    scoped: bool, form: str, clock: VirtualClock
) -> None:
    """The repair of a port refuses a whole impairment, and the one of all ends every port."""
    bed = Host()
    at: Options = AT_PORT if scoped else {}
    now: Options = {} if scoped else AT_SIBLING

    async def act() -> None:
        await bed.host.repair(interface="eth1", direction="out")
        await bed.impair(way="out", delay=9, **now)

    raised = await _run(bed.block(form, "out", loss=5, **at), act)
    assert isinstance(raised, ImpairmentRestoreError)
    text = str(raised)
    assert "--port" not in text
    line = "'otto host test1 repair -i eth1 --direction out'"
    said = "clears all of it" if scoped else "clears every port there"
    assert f"{line} {said}" in text


@pytest.mark.asyncio
@FORMS
async def test_nothing_is_advised_where_nothing_is(form: str, clock: VirtualClock) -> None:
    bed = Host()
    raised = await _run(
        bed.block(form, "out", loss=5, expire=900),
        lambda: bed.host.repair(interface="eth1", direction="out"),
    )
    assert isinstance(raised, ImpairmentRestoreError)
    assert "has no impairment now" in str(raised)
    assert "repair" not in str(raised)
    assert bed.timers.alive() == []


####################
#  The guard
####################


def _guards(bed: Host) -> list[Guard | None]:
    return [bed.tree(way).guard for way in ("out", "in")]


def _cut_off(said: str) -> str:
    return f"{said}Dump was interrupted\n"


KEPT = [G22, G22.received()]
"""What a login on port 22 needs, of what is sent and of what is received."""


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("how", ["zeros", "expiry"])
async def test_the_guard_comes_back(how: str, form: str, clock: VirtualClock) -> None:
    """The entry needs none any more, and the tree that had one is gone at the exit."""
    bed = Host(guarded=True)
    await bed.impair(delay=50)
    assert _guards(bed) == KEPT
    _log_in_elsewhere(bed)

    def act() -> None:
        for group in bed.timers.alive():
            bed.timers.comes_due(group)
        assert bed.both() == [Unlike.ABSENT, Unlike.ABSENT]

    asked: Options = {"delay": 0} if how == "zeros" else {"loss": 5, "expire": 30}
    assert await _run(bed.block(form, **asked), act) is None
    assert bed.both() == [D50, D50]
    assert _guards(bed) == KEPT


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize("guarded", [False, True])
async def test_an_interface_named_by_its_altname(
    guarded: bool, way: str, form: str, clock: VirtualClock
) -> None:
    bed = Host(guarded=guarded, altname="enp0s9")
    await bed.impair(way=way, delay=50, expire=600)

    def act() -> None:
        assert bed.own(way) == BOTH
        assert (bed.tree(way).guard is not None) is guarded

    assert await _run(bed.block(form, way, loss=5), act) is None
    assert bed.own(way) == D50
    assert (bed.tree(way).guard is not None) is guarded
    assert [ends for *_, ends in bed.ends().values()] == [600.0]


@pytest.mark.asyncio
@FORMS
async def test_the_session_moved(form: str, clock: VirtualClock) -> None:
    bed = Host()
    await bed.impair(loss=100)

    def act() -> None:
        assert _guards(bed) == [None, None]
        _log_in_here(bed)

    assert await _run(bed.block(form, delay=50, loss=0), act) is None
    assert bed.both() == [ImpairmentParams(loss_pct=100.0)] * 2
    assert _guards(bed) == KEPT


@pytest.mark.asyncio
@FORMS
async def test_a_session_that_cannot_be_read_is_a_failed_restore(
    form: str, clock: VirtualClock
) -> None:
    """A device list that is cut off can hide the VLAN on ``eth1`` that carries the session.

    The tree of ``eth1`` is read well, so the block's impairment goes, and nothing comes back.
    """
    bed = Host()
    await bed.impair(way="out", loss=100)

    raised = await _run(
        bed.block(form, "out", delay=50, loss=0), lambda: _printing(bed.model, IP_LINKS, _cut_off)
    )
    assert isinstance(raised, ImpairmentRestoreError)
    assert bed.own("out") is Unlike.ABSENT
    assert "the listing was interrupted" in str(raised)
    assert "impair -i eth1 --direction out --loss 100'" in str(raised)


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize(
    ("instead", "said"),
    [
        (link_line(50, "eth1.7@eth1"), "lower device of 'eth1.7'"),
        ("Dump was interrupted\n", "the listing was interrupted"),
        (
            link_line(9, "eth9").rstrip() + "\\    alias uplinkDump was interrupted\n",
            "the listing was interrupted",
        ),
        ("", "the list of its devices lacks 'eth1.7'"),
    ],
    ids=["listed", "interrupted", "interrupted in an alias", "missing"],
)
async def test_a_session_on_a_device_above(
    instead: str, said: str, form: str, way: str, clock: VirtualClock
) -> None:
    """The one line that shows it can be missing from a listing that was interrupted."""
    bed = Host()
    await bed.impair(way=way, loss=100, expire=600)

    def act() -> None:
        _log_in_above(bed)
        above = link_line(50, "eth1.7")
        _printing(bed.model, IP_LINKS, lambda shown: shown.replace(above, instead))

    raised = await _run(bed.block(form, way, delay=50, loss=0), act)
    assert isinstance(raised, ImpairmentRestoreError)
    text = str(raised)
    assert said in text
    assert bed.timers.alive() == []
    if "interrupted" in said and way == "in":
        assert bed.own(way) == D50, "the list also says where the tree is, so nothing is changed"
        assert "otto does not know what is there now" in text
    else:
        assert bed.own(way) is Unlike.ABSENT, "nobody keeps what the block had"
        assert "is not impaired now" in text
        assert f"impair -i eth1 --direction {way} --loss 100 --expire 600'" in text


@pytest.mark.asyncio
@FORMS
@SCOPES
@pytest.mark.parametrize("ending", ["returned", "raised", "cancelled"])
async def test_the_login_moved_and_the_earlier_one_stays_away(
    ending: str, port: bool, form: str, clock: VirtualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """On both ways across ``eth1``. Another port is left alone."""
    bed, at = Host(), AT_PORT if port else {}
    selector = PORT if port else None
    if port:
        await bed.impair(delay=7, **AT_SIBLING)
    await bed.impair(loss=100, delay=20, jitter=3, rate="10mbit", expire=600, **at)

    def act() -> None:
        clock.now += 100
        _log_in_above(bed, listed=True)

    raised = await _run(bed.block(form, loss=5, expire=900, **at), act, ending)
    text = _assert_ended(raised, ending, caplog, "lower device of 'eth1.7'")
    assert [bed.own(way, selector) for way in ("out", "in")] == [Unlike.ABSENT] * 2
    assert bed.timers.alive() == []
    if port:
        assert [bed.own(way, SIBLING) for way in ("out", "in")] == [D7, D7]
    else:
        assert (bed.model.rx.clean, bed.model.tree("eth1").qdisc) == (True, "")
    for way in ("out", "in"):
        line = f"otto host test1 impair -i eth1 --direction {way}"
        line += " --delay 20 --jitter 3 --loss 100 --rate 10mbit --expire 500"
        line += " --port 5201 --proto tcp" if port else ""
        assert f"'{line}'" in text
    assert "The impairment of the block may still be there" not in text


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("lost", ["in", "out", None])
async def test_the_answer_for_one_site_decides_for_it_alone(
    lost: str | None, form: str, clock: VirtualClock
) -> None:
    """What the login needs is asked again for each. No answer clears the site, as a refusal does.

    What is received is left first.
    """
    bed = Host()
    await bed.impair(loss=100)

    def cut() -> None:
        # Once the device is deleted, the first list is the check that it is gone.
        _printing(bed.model, IP_LINKS, _cut_off, nth=2 if lost == "out" else 1)

    def act() -> None:
        _log_in_above(bed, listed=True)
        if lost == "in":
            cut()
        elif lost == "out":
            bed.timers.when(f"ip link del dev {IFB}", cut, after=True)

    raised = await _run(bed.block(form, delay=50, loss=0), act)
    assert isinstance(raised, ImpairmentRestoreError)
    for way in ("out", "in"):
        assert bed.own(way) is Unlike.ABSENT
    assert str(raised).count("is not impaired now") == 2
    assert str(raised).count("the listing was interrupted") == (lost is not None)
    assert "may still be there" not in str(raised)


@pytest.mark.asyncio
@FORMS
@WAYS
async def test_the_login_moved_and_somebody_else_changed_it(
    way: str, form: str, clock: VirtualClock
) -> None:
    """What somebody else set stays, whatever the login needs."""
    bed = Host()
    await bed.impair(way=way, loss=100)

    async def act() -> None:
        await bed.impair(way=way, delay=7)
        _log_in_above(bed, listed=True)

    raised = await _run(bed.block(form, way, delay=50, loss=0), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert "somebody else changed it" in str(raised)
    assert bed.own(way) == D7


@pytest.mark.asyncio
@WAYS
async def test_no_command_for_an_interface_the_host_does_not_declare(
    way: str, clock: VirtualClock
) -> None:
    """The host would refuse it."""
    bed = Host(fields={"interfaces": {}})
    await bed.impair("link", way=way, loss=100)
    raised = await _run(
        bed.block("link", way, delay=50, loss=0), lambda: _log_in_above(bed, listed=True)
    )
    assert isinstance(raised, ImpairmentRestoreError)
    assert bed.own(way) is Unlike.ABSENT
    assert "is not impaired now" in str(raised)
    assert " impair -i " not in str(raised)


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
async def test_a_clear_that_is_not_verified_puts_no_loss_back(
    port: bool, way: str, form: str, clock: VirtualClock
) -> None:
    """The login came to ``eth1`` when the loss was gone. The block's loss would cut it off."""
    bed = Host()
    at: Options = {"port": 22, "proto": "tcp"} if port else {}
    dev = bed.device(way)

    def cleared() -> None:
        _log_in_here(bed)
        _printing(bed.model, f"tc qdisc show dev {dev}", _cut_off, nth=1)

    def act() -> None:
        bed.timers.when(f"tc qdisc del dev {dev} root", cleared, after=True)

    raised = await _run(bed.block(form, way, loss=100, **at), act)
    assert raised is None, "the read after the one that was cut off shows that it went"
    assert bed.own(way) is Unlike.ABSENT
    assert bed.model.rx.clean


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
@pytest.mark.parametrize("asks", ["impair", "block", "the end of a block"])
async def test_a_rollback_puts_no_loss_under_the_login(
    asks: str, port: bool, way: str, form: str, clock: VirtualClock, caplog
) -> None:
    """The login came to a device above ``eth1`` while the change was on its way.

    What was to be taken back is taken away, and what was there before stays away.
    """
    bed, at = Host(), AT_PORT if port else {}
    selector = PORT if port else None
    await bed.impair(way=way, loss=100, **at)

    def moved() -> None:
        _log_in_above(bed, listed=True)
        _printing(bed.model, f"tc qdisc show dev {bed.device(way)}", _cut_off, nth=1)

    def arm() -> None:
        bed.timers.when(f"tc qdisc replace dev {bed.device(way)}", moved, after=True)

    asked: Options = {"delay": 50, "loss": 0, **at}
    if asks == "the end of a block":
        raised = await _run(bed.block(form, way, **asked), arm)
        assert isinstance(raised, ImpairmentRestoreError)
    else:
        arm()
        entered = bed.block(form, way, **asked).__aenter__
        with pytest.raises(LinkCommandFailedError):
            await (bed.impair(form, way, **asked) if asks == "impair" else entered())
        [said] = [w for w in _warnings(caplog) if "was not put back as it was" in w]
        assert "lower device of 'eth1.7'" in said
    assert bed.own(way, selector) is Unlike.ABSENT


@pytest.mark.asyncio
@FORMS
async def test_such_a_list_refuses_the_entry_too(form: str, clock: VirtualClock) -> None:
    bed = Host()
    _printing(bed.model, IP_LINKS, _cut_off)
    raised = await _run(bed.block(form, "out", loss=100))
    assert isinstance(raised, LinkCommandFailedError)
    assert bed.model.sudo_commands == []


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize("only_earlier", [False, True], ids=["moved here", "earlier guard"])
async def test_no_queue_for_a_guard_keeps_the_earlier_one_away(
    only_earlier: bool, way: str, form: str, clock: VirtualClock
) -> None:
    bed = Host(guarded=only_earlier)
    await bed.impair(way=way, delay=50)
    if only_earlier:
        _log_in_elsewhere(bed)

    def act() -> None:
        if not only_earlier:
            _log_in_here(bed)
        if way == "out":
            bed.model.qlen = 0
        else:
            bed.model.rx.ifbs[IFB].qlen = 0

    raised = await _run(bed.block(form, way, loss=5), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert "transmit queue length is 0" in str(raised)
    assert bed.own(way) is Unlike.ABSENT


####################
#  Nesting and neighbours
####################


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "forms", [("host",) * 3, ("host", "link", "host"), ("link", "host", "link")]
)
async def test_blocks_nest(forms: tuple[str, ...], clock: VirtualClock) -> None:
    bed = Host()
    await bed.impair(delay=50, expire=600)
    first, second, third = forms
    async with bed.block(first, loss=5):
        clock.now += 10
        async with bed.block(second, delay=20, expire=300):
            clock.now += 10
            async with bed.block(third, loss=0, rate="1mbit"):
                clock.now += 10
                assert bed.own("in") == ImpairmentParams(delay_ms=20.0, rate="1mbit")
            assert bed.both() == [ImpairmentParams(delay_ms=20.0, loss_pct=5.0)] * 2
            assert [ends for *_, ends in bed.ends().values()] == [310.0, 310.0]
        assert bed.both() == [BOTH, BOTH]
        assert bed.timers.alive() == []
    assert bed.both() == [D50, D50]
    assert [ends for *_, ends in bed.ends().values()] == [600.0, 600.0]


@pytest.mark.asyncio
@FORMS
@WAYS
async def test_times_that_the_kernel_rounds(form: str, way: str, clock: VirtualClock) -> None:
    """Each time the earlier delay is put back, it can read as a microsecond less.

    In the end it is 7 us less than what was read when it was made. That is more than
    is allowed from what was asked for.
    """
    bed = Host()

    asked = ImpairmentParams(delay_ms=0.304)
    assert not is_the_same_but_for_rounding(before=asked, now=ImpairmentParams(delay_ms=0.296))
    async with bed.block(form, way, delay="303.99us"):
        assert bed.own(way) == ImpairmentParams(delay_ms=0.302)
        for sent in (0.301, 0.3, 0.299, 0.298, 0.297, 0.296, 0.296):
            async with bed.block(form, way, loss=5):
                inside = bed.own(way)
                assert isinstance(inside, ImpairmentParams)
                assert inside.loss_pct == 5.0
            assert bed.own(way) == ImpairmentParams(delay_ms=sent)
    assert bed.own(way) is Unlike.ABSENT


@pytest.mark.asyncio
@FORMS
async def test_the_outer_one_expires_inside_the_inner_one(form: str, clock: VirtualClock) -> None:
    bed = Host()
    await bed.impair(rate="1mbit")
    async with bed.block(form, loss=5, expire=30):
        clock.now = 10.0
        async with bed.block(form, delay=50):
            clock.now = 40.0
        assert bed.both() == [Unlike.ABSENT, Unlike.ABSENT]
    assert bed.both() == [ImpairmentParams(rate="1mbit")] * 2


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize("first", [0, 1])
async def test_two_ports_left_in_either_order(
    first: int, form: str, way: str, clock: VirtualClock
) -> None:
    bed = Host()
    selectors = [PORT, SIBLING]
    blocks = [
        bed.block(form, way, loss=5, expire=60, **AT_PORT),
        bed.block(form, way, delay=7, expire=60, **AT_SIBLING),
    ]
    for block in blocks:
        await block.__aenter__()
    assert [bed.own(way, s) for s in selectors] == [L5, D7]
    second = 1 - first
    await blocks[first].__aexit__(None, None, None)
    assert bed.own(way, selectors[first]) is Unlike.ABSENT
    assert bed.own(way, selectors[second]) == [L5, D7][second]
    assert len(bed.timers.running()) == 1
    await blocks[second].__aexit__(None, None, None)
    assert bed.there() == Host().there()


@pytest.mark.asyncio
@FORMS
async def test_a_neighbour_is_put_back_while_the_device_goes(
    form: str, clock: VirtualClock
) -> None:
    """The last port of the one block goes, and then the other block needs the device again."""
    bed = Host()
    await bed.impair(way="in", delay=7, expire=600, **AT_SIBLING)
    neighbour = bed.block(form, "in", delay=0, **AT_SIBLING)
    await neighbour.__aenter__()

    async def left() -> None:
        assert bed.tree("in").selectors == {}, "the premise"
        await neighbour.__aexit__(None, None, None)

    async with bed.block(form, "in", loss=5, expire=60, **AT_PORT):
        bed.timers.meanwhile("kill -KILL", left)
    assert bed.timers.others == []
    assert bed.own("in", SIBLING) == D7
    assert bed.model.rx.hooks == {"eth1": [IFB]}
    assert list(bed.ends().values()) == [("in", SIBLING, 600.0)]


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize(
    ("there", "asked", "said"),
    [
        ({"delay": 50}, {"loss": 5, **AT_PORT}, "impairment — repair it first"),
        ({"delay": 50, **AT_PORT}, {"loss": 5}, "has port-scoped impairments"),
    ],
    ids=["a port over all", "all over a port"],
)
async def test_whole_and_port_refuse_each_other(
    there: Options, asked: Options, said: str, form: str, clock: VirtualClock
) -> None:
    bed = Host()
    async with bed.block(form, **there):
        before = bed.there()
        raised = await _run(bed.block(form, **asked))
        assert isinstance(raised, ImpairmentRefusedError)
        assert said in str(raised)
        assert bed.there() == before


@pytest.mark.asyncio
@FORMS
@WAYS
async def test_a_band_that_was_taken(form: str, way: str, clock: VirtualClock) -> None:
    bed = Host()
    await bed.impair(way=way, delay=50, expire=600, **AT_PORT)
    await bed.impair(way=way, delay=7, **AT_SIBLING)
    assert bed.tree(way).selectors[PORT][0] == 4

    async def act() -> None:
        await bed.impair(way=way, delay=9, port=9001)
        assert bed.tree(way).selectors[Selector(port=9001)][0] == 4, "the premise"

    assert await _run(bed.block(form, way, delay=0, **AT_PORT), act) is None
    assert bed.tree(way).selectors[PORT] == (6, D50)
    bed.timers.comes_due(bed.timers.newest())
    assert set(bed.tree(way).selectors) == {SIBLING, Selector(port=9001)}


@pytest.mark.asyncio
@FORMS
async def test_no_band_is_free(form: str, clock: VirtualClock) -> None:
    bed = Host()
    await bed.impair(way="out", delay=50, **AT_PORT)

    async def act() -> None:
        for port in range(9001, 9009):
            await bed.impair(way="out", delay=9, port=port)

    raised = await _run(bed.block(form, "out", delay=0, **AT_PORT), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert "limit 8" in str(raised)
    assert len(bed.tree("out").selectors) == 8


STRANGE = pytest.mark.parametrize(
    ("shown", "named"),
    [
        ("loss", "loss"),
        ("loss 5", "loss 5"),
        ("loss gemodel p 5%", "loss gemodel"),
        ("loss 5% 25%", "25%"),
        ("loss 5% slot 2ms 4ms", "slot 2ms"),
        ("[Unknown qdisc, optlen=68]", "[Unknown"),
    ],
    ids=["no value", "part of one", "a model", "a correlation", "a slot", "nothing"],
)
"""What a listing can have in place of ``loss 5%``, and what a message names of it."""


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
@STRANGE
async def test_what_otto_cannot_write_again_refuses_the_entry(
    shown: str, named: str, port: bool, way: str, form: str, clock: VirtualClock
) -> None:
    """The rest would be put back without it, and nobody would say so."""
    bed, at = Host(), AT_PORT if port else {}
    await bed.impair(way=way, delay=50, loss=5, expire=600, **at)
    before = bed.there()
    show = f"tc qdisc show dev {bed.device(way)}"
    _printing(bed.model, show, lambda said: said.replace("loss 5%", shown))
    ran: list[bool] = []
    raised = await _run(bed.block(form, way, loss=1, **at), lambda: ran.append(True))
    assert ran == []
    assert isinstance(raised, ImpairmentRefusedError), raised
    assert f"otto cannot write {named!r} again" in str(raised)
    assert bed.there() == before
    bed.assert_none_is_paused()


@pytest.mark.asyncio
@FORMS
@WAYS
@STRANGE
async def test_what_otto_cannot_read_at_the_end_is_no_conflict(
    shown: str, named: str, way: str, form: str, clock: VirtualClock
) -> None:
    """Otto cannot say what is there then, so it does not say that somebody changed it."""
    bed = Host()
    await bed.impair(way=way, delay=50)
    show = f"tc qdisc show dev {bed.device(way)}"

    def act() -> None:
        _printing(bed.model, show, lambda said: said.replace("loss 5%", shown))

    raised = await _run(bed.block(form, way, loss=5), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert f"otto cannot read {named!r}" in str(raised)
    assert "somebody else" not in str(raised)
    assert bed.own(way) == BOTH


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
async def test_a_restore_that_reads_back_strange_is_no_success(
    port: bool, way: str, form: str, clock: VirtualClock
) -> None:
    """The loss of the block did not go, and its value is what cannot be read."""
    bed, at = Host(), AT_PORT if port else {}
    await bed.impair(way=way, delay=50, **at)
    show = f"tc qdisc show dev {bed.device(way)}"

    def act() -> None:
        restored = lambda: _printing(  # noqa: E731
            bed.model, show, lambda said: said.replace("delay 50ms", "delay 50ms loss")
        )
        bed.timers.when(f"tc qdisc replace dev {bed.device(way)}", restored, after=True)

    raised = await _run(bed.block(form, way, loss=5, **at), act)
    assert isinstance(raised, ImpairmentRestoreError)
    assert "otto cannot read 'loss'" in str(raised)


@pytest.mark.asyncio
@FORMS
@WAYS
async def test_a_neighbour_that_otto_cannot_write_again_is_left_alone(
    way: str, form: str, clock: VirtualClock
) -> None:
    """It came while the block was there, and the end of the block does not touch it."""
    bed = Host()

    async def act() -> None:
        await bed.impair(way=way, delay=7, **AT_SIBLING)
        _printing(
            bed.model,
            f"tc qdisc show dev {bed.device(way)}",
            lambda said: said.replace("delay 7ms", "delay 7ms 2ms 25%"),
        )

    assert await _run(bed.block(form, way, loss=5, **AT_PORT), act) is None
    assert set(bed.tree(way).selectors) == {SIBLING}


@pytest.mark.asyncio
async def test_an_impair_goes_on_over_such_a_parameter(clock: VirtualClock) -> None:
    bed = Host()
    await bed.impair(way="out", delay=50, loss=5)
    _printing(bed.model, "tc qdisc show dev eth1", lambda said: said.replace("loss 5%", "loss"))
    await bed.impair(way="out", rate="1mbit")
    assert bed.own("out") == ImpairmentParams(delay_ms=50.0, rate="1mbit")


@pytest.mark.asyncio
async def test_what_a_forced_exit_prints(
    clock: VirtualClock, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    hooks = catch_force_exit_hooks(monkeypatch)
    bed = Host()

    def forced() -> str:
        for hook in list(hooks):
            hook()
        return capfd.readouterr().err

    async with bed.block(loss=5):
        said = forced()
        assert "test1/eth1 may still be impaired" in said
        assert "run 'otto host test1 repair -i eth1 --direction out'" in said
        assert "run 'otto host test1 repair -i eth1 --direction in'" in said
        async with bed.block("link", delay=5):
            assert "otto link" not in forced()
    assert hooks == []
    bed.timers.down = True
    assert isinstance(await _run(bed.block(loss=5)), LinkHostUnreachableError)
    assert hooks == []


@pytest.mark.asyncio
@FORMS
async def test_the_report_is_that_of_the_impair(form: str, clock: VirtualClock) -> None:
    bed = Host()
    call = bed._host_call if form == "host" else bed._link_call
    said = str(await call("impair", {"loss": 5}, None))
    async with Host().block(form, loss=5) as report:
        assert str(report) == said


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
@pytest.mark.parametrize("expire", [600, None], ids=["a timer", "no timer"])
@pytest.mark.parametrize("fails", ["the launch", "the command", "the check"])
async def test_an_end_that_fails_never_sets_the_block_again(
    fails: str, expire: int | None, port: bool, way: str, form: str, clock: VirtualClock
) -> None:
    """Nor does it leave the earlier impairment without the timer that it had."""
    bed, at = Host(), AT_PORT if port else {}
    selector, dev = PORT if port else None, bed.device(way)
    if port:
        await bed.impair(way=way, delay=7, **AT_SIBLING)
    earlier = {"delay": 50, **({} if expire is None else {"expire": expire})}
    await bed.impair(way=way, **earlier, **at)
    write = f"tc qdisc replace dev {dev}"

    def fail() -> None:
        model = bed.model
        if fails == "the check":
            bed.timers.when(
                write,
                lambda: _printing(model, f"tc qdisc show dev {dev}", _cut_off, nth=1),
                after=True,
            )
            return
        text = write if fails == "the command" else "exec -a"
        bed.timers.when(text, lambda: setattr(model, "fail_nth", model.changes + 1))

    raised = await _run(bed.block(form, way, delay=0, loss=100, **at), fail)
    sent = [c for c in bed.model.sudo_commands if "loss 100%" in c]
    assert len(sent) == 1, "by the entry"
    assert bed.timers.alive() == []
    if port:
        assert bed.own(way, SIBLING) == D7
    if expire is None and fails != "the command":
        assert raised is None, "it is as it was before"
        assert bed.own(way, selector) == D50
        return
    assert isinstance(raised, ImpairmentRestoreError)
    assert bed.own(way, selector) is Unlike.ABSENT
    text = str(raised)
    assert f"{'5201/tcp' if port else 'It'} is not impaired now" in text
    assert "--delay 50" in text
    assert ("--expire" in text) == (expire is not None)
    assert "may still be there" not in text


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
async def test_an_end_that_only_lacks_the_timer_clears_too(
    port: bool, way: str, form: str, clock: VirtualClock
) -> None:
    """The block asked for what was there already, so its end has nothing to write but the timer."""
    bed, at = Host(), AT_PORT if port else {}
    if port:
        await bed.impair(way=way, delay=7, **AT_SIBLING)
    await bed.impair(way=way, loss=100, expire=600, **at)

    def fail() -> None:
        model = bed.model
        bed.timers.when("exec -a", lambda: setattr(model, "fail_nth", model.changes + 1))

    raised = await _run(bed.block(form, way, loss=100, **at), fail)
    assert isinstance(raised, ImpairmentRestoreError)
    assert bed.own(way, PORT if port else None) is Unlike.ABSENT
    assert bed.timers.alive() == []
    if port:
        assert bed.own(way, SIBLING) == D7
    text = str(raised)
    assert "is not impaired now" in text
    assert "--loss 100" in text
    assert "--expire" in text


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
@pytest.mark.parametrize("changed", [5020, 4990])
async def test_a_small_change_of_a_long_delay_is_a_change(
    changed: int, port: bool, way: str, form: str, clock: VirtualClock
) -> None:
    bed, at = Host(), AT_PORT if port else {}
    raised = await _run(
        bed.block(form, way, delay=5000, **at),
        lambda: bed.impair(way=way, delay=changed, expire=600, **at),
    )
    assert isinstance(raised, ImpairmentRestoreError)
    assert "somebody else changed it" in str(raised)
    assert bed.own(way, PORT if port else None) == ImpairmentParams(delay_ms=float(changed))
    assert len(bed.timers.running()) == 1


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
@pytest.mark.parametrize("option", ["loss", "corrupt", "duplicate"])
async def test_a_small_change_of_a_percentage_is_a_change(
    option: str, port: bool, way: str, form: str
) -> None:
    bed, at = Host(), AT_PORT if port else {}
    raised = await _run(
        bed.block(form, way, **{option: "0.001%"}, **at),
        lambda: bed.impair(way=way, **{option: "0.0014%"}, expire=600, **at),
    )
    assert isinstance(raised, ImpairmentRestoreError)
    assert "somebody else changed it" in str(raised)
    changed = ImpairmentParams(**{f"{option}_pct": 0.0014})
    assert bed.own(way, PORT if port else None) == changed
    assert len(bed.timers.running()) == 1


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
async def test_what_came_while_the_end_built_a_guard_stays(port: bool, way: str, form: str) -> None:
    """otto's login came inside the block, so its end adds a guard before the port's own part."""
    bed, at = Host(), AT_PORT if port else {}
    await bed.impair(form, way, delay=50, **at)

    def guarded() -> None:
        _log_in_here(bed)
        shown, theirs = f"tc qdisc show dev {bed.device(way)}", {"delay": 0, "loss": 10, **at}
        bed.timers.when(
            "22 0xffff", lambda: bed.timers.meanwhile(shown, lambda: bed.impair(way=way, **theirs))
        )

    failed = await _run(bed.block(form, way, delay=10, **at), guarded)
    assert isinstance(failed, ImpairmentRestoreError)
    assert "somebody else has changed the impairment since" in str(failed)
    assert bed.own(way, PORT if port else None) == ImpairmentParams(loss_pct=10.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("dropped", ["ended", "rebuilt"])
async def test_a_block_in_as_user_is_undone_after_the_session_ended(dropped: str) -> None:
    """The body's own calls are refused then, and the impairment is taken back all the same."""
    bed = Host(fields={"creds": [Cred(login="admin", password="a")]})
    session = attach(bed.host, ElevationSession(ElevationShell(accounts={"alice": "w"})))

    async def act() -> None:
        assert bed.both() == [D50, D50]
        if dropped == "ended":
            session._alive = False
        else:
            bed.host.rebuild_connections()
        with pytest.raises(SwitchedSessionEndedError):
            await root_run(bed.host, "tc qdisc show dev eth1")

    async with bed.host.as_user(user="alice", password="w"):
        assert await _run(bed.block(delay=50), act) is None
    assert bed.both() == [Unlike.ABSENT, Unlike.ABSENT]
