"""A change that is undone touches only what its own commands can have made.

Nothing locks an interface, so another otto can change it at any moment. Each
case has one act between two commands of a change, through both forms and on
both ways across the interface.
"""

import asyncio
import itertools
from collections.abc import Callable
from typing import Any, ClassVar

import pytest

from otto.link.impairer import register_impairer
from otto.link.netem import NetEmImpairer
from otto.link.params import ImpairmentParams, LinkImpairer, Selector, Unfinished
from otto.link.receive import device_commands, redirect_commands

from ._impaired_host import (
    AT_PORT,
    AT_SIBLING,
    D7,
    D50,
    FORMS,
    L5,
    PORT,
    SCOPES,
    SIBLING,
    WAYS,
    Host,
)
from ._link_shared import _warnings
from ._receive_model import SECOND_FILTER
from ._timer_host import VirtualClock, install_clock
from .test_link_host_parity import IFB, _log_in_above, _log_in_here, _with

imp = NetEmImpairer()
THEIRS = Selector(port=81, proto="tcp")
RANGE: dict[str, Any] = {"port": "5200:5202", "proto": "tcp", "side": "dst"}
"""Two filters in one slot: the first alone is a range too, and otto reads it as one."""


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    return install_clock(monkeypatch)


def _put(
    bed: Host, way: str, params: ImpairmentParams, port: Selector | None = None, band: int = 4
) -> None:
    """Have another otto impair what *way* carries, with its own commands and no timer."""
    dev = bed.device(way)
    if port is None:
        commands = [imp.apply_command(dev, params=params)]
    else:
        commands = [
            *([] if bed.tree(way).selectors else [imp.scoped_root_command(netdev=dev)]),
            imp.scoped_band_command(netdev=dev, band=band, params=params),
            *imp.scoped_filter_commands(netdev=dev, band=band, selector=port),
        ]
    for command in commands:
        assert bed.model._tc(command), command


def _reject(bed: Host, text: str, then: Callable[[], object] = lambda: None) -> None:
    """Reject the next command with *text*, and have *then* happen just before it."""

    def fail() -> None:
        then()
        bed.model.fail_nth = bed.model.changes + 1

    bed.timers.when(text, fail)


async def _raised(work: Any) -> BaseException | None:
    try:
        await work
    except BaseException as e:  # noqa: BLE001 - it is compared
        return e
    return None


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize("beside", ["nothing", "a sibling", "a guarded sibling", "a guard to come"])
async def test_a_range_that_was_interrupted_at_any_command_goes(
    beside: str, way: str, form: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The guard stays, once it is there. Nothing is redirected to a part of the range."""

    async def one(nth: int | None) -> tuple[Host, int]:
        bed = Host(guarded=beside == "a guarded sibling")
        if beside != "nothing":
            await bed.impair(form, way, delay=7, port=53, proto="udp")
        if beside == "a guard to come":
            _log_in_here(bed)
        was, first = bed.there(), bed.timers.count
        task = asyncio.ensure_future(bed.impair(form, way, loss=100, **RANGE))
        if nth is None:
            await task
            return bed, bed.timers.count - first
        bed.timers.after_nth[first + nth] = task.cancel
        with pytest.raises(asyncio.CancelledError):
            await task
        now = bed.there()
        if beside == "a guard to come":
            assert bed.tree(way).selectors == {Selector(port=53, proto="udp"): (4, D7)}, nth
            assert bed.tree(way).guard in (None, whole.tree(way).guard), nth
            assert now[1:] == was[1:], nth
        else:
            assert now == was, nth
        assert _warnings(caplog) == [], nth
        return bed, 0

    whole, commands = await one(None)
    assert commands > 6
    for nth in range(1, commands + 1):
        bed, _ = await one(nth)
        if way == "in" and beside == "nothing":
            last = max(
                (i for i, c in enumerate(bed.model.commands) if "loss 100%" in c), default=None
            )
            after = bed.model.commands[last or 0 :]
            assert sum(SECOND_FILTER in c for c in after) <= 1


class _CannotSay(NetEmImpairer):
    """An impairer of a project that does not read what a change left between two commands."""

    host_families: ClassVar[frozenset[str]] = frozenset({"unix"})
    parse_unfinished = LinkImpairer.parse_unfinished


class _SaysNothing(NetEmImpairer):
    """One that has the method, and cannot explain what it is asked about."""

    host_families: ClassVar[frozenset[str]] = frozenset({"unix"})

    def parse_unfinished(self, **outputs: Any) -> Unfinished | None:
        return None


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize("impairer", [_CannotSay, _SaysNothing])
@pytest.mark.parametrize("beside", [False, True], ids=["alone", "a sibling"])
async def test_what_a_custom_impairer_cannot_explain_is_told(
    beside: bool, impairer: type, way: str, form: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The first filter of a range alone reads as an impairment of a smaller range."""
    register_impairer("cannot-say", impairer, overwrite=True)

    async def bed_with(sibling: bool) -> Host:
        bed = Host(fields=dict(_with("cannot-say")))
        if sibling:
            await bed.impair(form, way, delay=7, port=53, proto="udp")
        return bed

    whole = await bed_with(beside)
    first = whole.timers.count
    await whole.impair(form, way, loss=100, **RANGE)
    smaller = 0
    for nth in range(1, whole.timers.count - first + 1):
        bed = await bed_with(beside)
        was = bed.there()
        task = asyncio.ensure_future(bed.impair(form, way, loss=100, **RANGE))
        bed.timers.after_nth[first + nth] = task.cancel
        with pytest.raises(asyncio.CancelledError):
            await task
        said = " ".join(_warnings(caplog))
        caplog.clear()
        assert bool(said) == (bed.there() != was), nth
        part = [port for port in bed.tree(way).selectors if port != SIBLING]
        if part:
            smaller += 1
            assert f"{part[0].describe()} is impaired there now" in said
            assert "otto host test1 repair -i eth1" in said
    assert smaller == 1


@pytest.mark.asyncio
@FORMS
async def test_to_connect_a_device_again_is_to_impair(
    form: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Somebody took the redirect away, and the login came where no guard would do."""
    bed = Host()
    await bed.impair(form, "in", loss=100)

    def gone() -> None:
        bed.model.rx.hooks.clear()
        _log_in_above(bed, listed=True)
        bed.model.fail_nth = bed.model.changes + 1

    bed.timers.when(f"tc qdisc replace dev {bed.device('in')}", gone)
    failed = await _raised(bed.impair(form, "in", delay=5))
    assert isinstance(failed, RuntimeError)
    assert bed.model.rx.clean
    [said] = _warnings(caplog)
    assert "so it is left without the impairment it had" in said


@pytest.mark.asyncio
@WAYS
async def test_a_repair_keeps_a_port_that_came_after_its_delete(way: str) -> None:
    bed = Host()
    await bed.impair("host", way, loss=5, port=80, proto="tcp")
    dev = bed.device(way)
    bed.timers.when(f"tc qdisc del dev {dev} root", lambda: _put(bed, way, D7, THEIRS), after=True)
    failed = await _raised(bed.host.repair(interface="eth1", direction=way, port=80, proto="tcp"))
    assert isinstance(failed, RuntimeError)
    assert bed.tree(way).selectors == {THEIRS: (4, D7)}
    assert bool(bed.model.rx.hooks.get("eth1")) == (way == "in")


@pytest.mark.asyncio
@FORMS
@SCOPES
async def test_a_device_that_is_not_in_use_yet_is_not_what_was_verified(
    port: bool, form: str
) -> None:
    """Another otto has its impairment on the device, and redirects to it a moment later.

    That is tried at every pair of moments since this change first read the site.
    """
    at, selector = (AT_PORT, PORT) if port else ({}, None)
    bed = Host()
    await bed.impair(form, "in", delay=0, **at)
    last, reads = bed.timers.count, 6
    for first, then in itertools.combinations(range(last - reads, last + 1), 2):
        bed = Host()

        def install(bed: Host = bed) -> None:
            for command in device_commands(IFB):
                assert bed.model._tc(command), command
            _put(bed, "in", D50, selector)

        def redirect(bed: Host = bed) -> None:
            for command in redirect_commands("eth1", IFB):
                assert bed.model._tc(command), command

        bed.timers.after_nth |= {first: install, then: redirect}
        await _raised(bed.impair(form, "in", delay=0, **at))
        assert bed.own("in", selector) == D50, (first, then)
        assert bed.model.rx.hooks.get("eth1"), (first, then)


@pytest.mark.asyncio
@FORMS
@WAYS
@SCOPES
async def test_what_came_while_the_guard_was_built_stays(port: bool, way: str, form: str) -> None:
    """The read that shows whether the guard is there shows that too."""
    bed, at = Host(), AT_PORT if port else {}
    await bed.impair(way=way, delay=50, **at)

    _log_in_here(bed)
    shown, theirs = f"tc qdisc show dev {bed.device(way)}", {"delay": 0, "loss": 10, **at}
    bed.timers.when(
        "22 0xffff", lambda: bed.timers.meanwhile(shown, lambda: bed.impair(way=way, **theirs))
    )
    failed = await _raised(bed.impair(form, way, delay=20, **at))
    assert isinstance(failed, RuntimeError)
    assert "somebody else has changed the impairment since" in str(failed)
    assert bed.own(way, PORT if port else None) == ImpairmentParams(loss_pct=10.0)


SITES = pytest.mark.parametrize(
    ("form", "first"), [("host", "out"), ("link", "out"), ("link", "in")]
)
"""The first of two sites, which is put back when the second fails. A host always sends first."""


def _two_ways(first: str) -> tuple[Host, str]:
    return Host(received_first=first == "in"), "in" if first == "out" else "out"


@pytest.mark.asyncio
@SITES
async def test_a_rollback_keeps_what_came_after_its_own_delete(
    form: str, first: str, caplog: pytest.LogCaptureFixture
) -> None:
    bed, second = _two_ways(first)
    _reject(bed, f"tc qdisc replace dev {bed.device(second)} parent")
    dev = bed.device(first)
    bed.timers.when(
        f"tc qdisc del dev {dev} root", lambda: _put(bed, first, D7, THEIRS), after=True
    )
    failed = await _raised(bed.impair(form, loss=5, port=80, proto="tcp"))
    assert isinstance(failed, RuntimeError)
    assert bed.tree(first).selectors == {THEIRS: (4, D7)}
    assert bed.own(second) is None
    assert sum(c == f"tc qdisc del dev {dev} root" for c in bed.model.commands) == 1
    if first == "in":
        [said] = _warnings(caplog)
        assert f"{dev}" in said


@pytest.mark.asyncio
@SITES
@SCOPES
@pytest.mark.parametrize("then", ["cleared, and another came", "changed, and it went"])
async def test_a_rollback_keeps_what_took_the_place_of_a_verified_change(
    then: str, port: bool, form: str, first: str, caplog: pytest.LogCaptureFixture
) -> None:
    bed, second = _two_ways(first)
    at, selector = (AT_PORT, PORT) if port else ({}, None)
    for way in ("out", "in"):
        await bed.impair(way=way, delay=50, **at)
    cleared = then.startswith("cleared")
    asked = {"delay": 0} if cleared else {"delay": 0, "loss": 5}

    def other() -> None:
        if cleared:
            _put(bed, first, L5, selector)
        else:
            assert bed.model._tc(f"tc qdisc del dev {bed.device(first)} root")

    verb = "del" if cleared else "replace"
    _reject(bed, f"tc qdisc {verb} dev {bed.device(second)}", other)
    failed = await _raised(bed.impair(form, **asked, **at))
    assert isinstance(failed, RuntimeError)
    assert bed.own(first, selector) == (L5 if cleared else None)
    assert bed.own(second, selector) == D50
    [said] = _warnings(caplog)
    assert "somebody else" in said


@pytest.mark.asyncio
@SITES
@SCOPES
async def test_a_rollback_ends_only_the_timer_that_it_started(
    port: bool, form: str, first: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Another otto took the first site over, with a timer of the same tag."""
    bed, second = _two_ways(first)
    at, selector = (AT_PORT, PORT) if port else ({}, None)
    theirs: list[int] = []

    async def take_over() -> None:
        theirs.extend(await bed.impair(form, first, loss=5, expire=600, **at))
        bed.model.fail_nth = bed.model.changes + 1

    kind = "root" if not port else "parent"
    bed.timers.meanwhile(f"tc qdisc replace dev {bed.device(second)} {kind}", take_over)
    failed = await _raised(bed.impair(form, delay=50, expire=600, **at))
    assert isinstance(failed, RuntimeError)
    assert len(theirs) == 1
    assert bed.timers.running() == theirs
    assert bed.own(first, selector) == ImpairmentParams(delay_ms=50.0, loss_pct=5.0)
    [said] = _warnings(caplog)
    assert "somebody else has changed the impairment since" in said


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize("rejected", [False, True], ids=["alone", "and the next is rejected"])
@pytest.mark.parametrize(
    ("first", "asked"),
    [
        (None, {"delay": 50}),
        (50, {"loss": 5}),
        (50, {"loss": 5, "expire": 600}),
        (50, {"delay": 0}),
    ],
    ids=["new", "changed", "with a timer", "cleared"],
)
async def test_a_port_that_expired_during_a_change_of_another_stays_gone(
    first: int | None, asked: dict[str, Any], rejected: bool, way: str, form: str
) -> None:
    """Its timer has done its work and is no more, so nothing would clear it a second time."""

    async def one(nth: int | None) -> int:
        bed = Host()
        [timer] = await bed.impair(form, way, delay=7, expire=600, **AT_SIBLING)
        if first is not None:
            await bed.impair(form, way, delay=first, **AT_PORT)

        def expire() -> None:
            bed.timers.fire(timer)
            assert bed.own(way, SIBLING) is None, nth
            if rejected:
                bed.model.fail_nth = bed.model.changes + 1

        before = bed.timers.count
        if nth is not None:
            bed.timers.after_nth[before + nth] = expire
        failed = await _raised(bed.impair(form, way, **asked, **AT_PORT))
        commands = bed.timers.count - before
        if nth is None:
            assert failed is None
            assert bed.own(way, SIBLING) == D7
        else:
            assert bed.own(way, SIBLING) is None, nth
            assert timer not in bed.timers.alive(), nth
        return commands

    commands = await one(None)
    assert commands > 6
    for nth in range(1, commands + 1):
        await one(nth)
