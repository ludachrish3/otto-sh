"""The per-site core: impair, clear and restore one interface, in the order the host sees."""

import contextlib
import dataclasses
from typing import Any

import pytest

from otto.link.commands import site_commands
from otto.link.hostio import ImpairmentRefusedError
from otto.link.manage import launch_timer
from otto.link.netem import NetEmImpairer
from otto.link.params import (
    FIRST_SELECTOR_BAND,
    MAX_SELECTORS,
    Guard,
    ImpairmentParams,
    ScopedState,
    Selector,
)
from otto.link.roots import Ownership
from otto.link.site import Site, SiteOwner, SiteRecord, Way
from otto.link.sitecore import (
    ClearOutcome,
    Purpose,
    SiteChange,
    SiteView,
    UnfinishedCleanupError,
    clear_site,
    impair_site,
    impair_sites,
    read_site,
    rebuild_tree,
)

from ._tc_render import KernelHost, render_scoped_tree
from ._timer_host import VirtualClock, install_clock
from .test_manage_impair import DELAY_50_TEXT, FILTER_SCOPED_ONE, QDISC_SCOPED_ONE, FakeHost

OWNER = SiteOwner("edge", "edge", "a->b")
SITE = Site("test1", "eth1.100")


async def never(host: object, sentinel: str, argv: list[str]) -> object:
    raise AssertionError("no timer should launch")


def _host() -> FakeHost:
    return FakeHost("test1", "10.0.0.1")


def _change(host: FakeHost, selector: Selector | None = None) -> SiteChange:
    return SiteChange(host, NetEmImpairer(), SITE, OWNER, selector)


async def _impair(change: SiteChange, params: ImpairmentParams) -> SiteRecord:
    return await impair_site(change, params, expire=None, launch=never)


@pytest.mark.asyncio
async def test_impair_site_returns_the_verified_record() -> None:
    host = _host()
    host.qdisc_texts = ["", DELAY_50_TEXT]
    change = _change(host)
    record = await _impair(change, ImpairmentParams(delay_ms=50.0))
    assert record == SiteRecord("test1", "eth1.100", Way.OUT, ImpairmentParams(delay_ms=50.0))
    assert change.prior is not None
    assert change.prior.tree == ScopedState.clean()
    assert host.sudo_commands == [
        "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
    ]


@pytest.mark.asyncio
async def test_the_undo_record_is_complete_before_the_first_change_is_sent() -> None:
    host = _host()
    host.qdisc_texts = ["", DELAY_50_TEXT]
    change = _change(host)
    seen: list[tuple[ScopedState | None, bool]] = []
    host.timers.when(
        "tc qdisc replace",
        lambda: seen.append((change.prior and change.prior.tree, change.touched)),
    )
    await _impair(change, ImpairmentParams(delay_ms=50.0))
    assert seen == [(ScopedState.clean(), True)]


@pytest.mark.asyncio
async def test_a_refusal_leaves_no_prior_to_restore() -> None:
    host = _host()
    host.qdisc_texts = ["qdisc htb 1: root refcnt 2 r2q 10 default 0\n"]
    change = _change(host)
    with pytest.raises(ValueError, match="foreign qdisc"):
        await _impair(change, ImpairmentParams(delay_ms=50.0))
    assert change.prior is None


@pytest.mark.asyncio
async def test_a_validation_error_comes_after_the_prior_state_is_recorded() -> None:
    host = _host()
    change = _change(host)
    with pytest.raises(ValueError, match="--jitter requires a delay"):
        await _impair(change, ImpairmentParams(jitter_ms=5.0))
    assert change.prior is not None
    assert change.prior.tree == ScopedState.clean()
    assert host.sudo_commands == []


@pytest.mark.asyncio
async def test_a_full_band_table_comes_after_the_prior_state_is_recorded() -> None:
    mapping = {
        Selector(port=6000 + n, proto="tcp"): (
            FIRST_SELECTOR_BAND + n,
            ImpairmentParams(delay_ms=10.0),
        )
        for n in range(MAX_SELECTORS)
    }
    tree = render_scoped_tree(mapping)
    host = _host()
    host.qdisc_texts, host.filter_texts = [tree.qdisc], [tree.filters]
    change = _change(host, Selector(port=7000, proto="tcp"))
    with pytest.raises(ValueError, match="limit 8"):
        await _impair(change, ImpairmentParams(delay_ms=5.0))
    assert change.prior is not None
    assert not change.touched


@pytest.mark.asyncio
async def test_clearing_an_absent_selector_sends_nothing() -> None:
    host = _host()
    host.qdisc_texts, host.filter_texts = [QDISC_SCOPED_ONE], [FILTER_SCOPED_ONE]
    change = _change(host, Selector(port=53, proto="udp"))
    record = await _impair(change, ImpairmentParams(delay_ms=0.0))
    assert host.sudo_commands == []
    assert record.params.is_empty()


@pytest.mark.asyncio
async def test_clear_site_reports_whether_it_cleared() -> None:
    host = _host()
    outcome = await clear_site(SiteChange(host, NetEmImpairer(), SITE, OWNER))
    assert outcome == ClearOutcome(cleared=False, timers_cancelled=0)
    assert host.sudo_commands == []

    host = _host()
    host.qdisc_texts = [DELAY_50_TEXT, ""]
    outcome = await clear_site(SiteChange(host, NetEmImpairer(), SITE, OWNER))
    assert outcome.cleared is True
    assert host.sudo_commands == ["tc qdisc del dev eth1.100 root"]


async def _restore(host, impairer, netdev: str, state: ScopedState) -> None:
    current = await read_site(host, impairer, SITE)
    await rebuild_tree(SiteChange(host, impairer, SITE, OWNER), netdev, state, current)


@pytest.mark.asyncio
async def test_a_restore_rebuilds_from_what_is_there() -> None:
    imp = NetEmImpairer()
    one = ScopedState.from_selectors(
        selectors={Selector(port=5201, proto="tcp"): (4, ImpairmentParams(delay_ms=200.0))}
    )
    host = _host()
    await _restore(host, imp, SITE.netdev, one)
    assert host.sudo_commands == list(
        site_commands(imp, "eth1.100", current=ScopedState.clean(), target=one)
    )


@pytest.mark.asyncio
async def test_restoring_a_foreign_state_is_one_root_delete() -> None:
    host = _host()
    await _restore(host, NetEmImpairer(), SITE.netdev, ScopedState.foreign())
    assert host.sudo_commands == ["tc qdisc del dev eth1.100 root"]


MARKED_50_TEXT = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
LEGACY_20_TEXT = "qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n"


@pytest.mark.asyncio
async def test_impair_over_a_legacy_root_sends_one_replace_and_verifies() -> None:
    """A root without otto's handle on a link's site is otto's: merged, rewritten once, marked."""
    host = _host()
    host.qdisc_texts = [LEGACY_20_TEXT, MARKED_50_TEXT]
    change = _change(host)
    record = await _impair(change, ImpairmentParams(delay_ms=50.0))
    assert record.params == ImpairmentParams(delay_ms=50.0)
    assert change.prior is not None
    assert change.prior.tree == ScopedState.whole_link(
        params=ImpairmentParams(delay_ms=20.0), legacy=True
    )
    assert host.sudo_commands == [
        "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
    ]


@pytest.mark.asyncio
async def test_clear_of_a_legacy_root_deletes_it() -> None:
    host = _host()
    host.qdisc_texts = [LEGACY_20_TEXT, ""]
    outcome = await clear_site(SiteChange(host, NetEmImpairer(), SITE, OWNER))
    assert outcome == ClearOutcome(True, 0, root_removed=True)
    assert host.sudo_commands == ["tc qdisc del dev eth1.100 root"]


@pytest.mark.asyncio
async def test_restore_of_a_legacy_state_rebuilds_it_with_otto_handle() -> None:
    host = _host()
    legacy = ScopedState.whole_link(params=ImpairmentParams(delay_ms=20.0), legacy=True)
    await _restore(host, NetEmImpairer(), SITE.netdev, legacy)
    assert host.sudo_commands == [
        "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 20ms"
    ]


####################
#  A change that somebody looks at
####################

CONFIGURED: dict[str, Any] = {
    "host": KernelHost(id="test1", netdev=SITE.netdev),
    "impairer": NetEmImpairer(),
    "site": SITE,
    "owner": OWNER,
    "selector": Selector(port=5201),
    "protection": object(),
    "ownership": Ownership.MARK,
    "complete": True,
    "protect": object(),
}
"""What was asked of a change."""

DONE: dict[str, Any] = {
    "timers": [object()],
    "clears": {1: None},
    "spent": [1],
    "stuck": [1],
    "prior": object(),
    "touched": True,
    "clearing": True,
    "created": {"x"},
    "emptied": True,
    "states": [object()],
    "rejected": "'tc qdisc' did not succeed: no",
    "guarding": object(),
    "asked": object(),
    "settled": object(),
    "undoing": True,
    "gone": True,
    "device_settled": True,
    "removed": True,
    "kept": "x",
    "sentinel": "x",
    "launched": [1],
    "unaccounted": True,
    "discarded": 1,
    "unconfirmed": {1},
    "unfit": {1},
    "leftovers": ["x"],
    "unfinished": "x",
    "beside": ["x"],
    "notice": object(),
    "unread": True,
    "cleared": True,
    "root_removed": True,
    "on_read": print,
    "purpose": Purpose.LEAVE,
    "until": 1.0,
    "guard": object(),
    "launched_at": 1.0,
    "script": object(),
    "verified": object(),
    "survivors": {1: True},
    "timer_error": object(),
}
"""What it did, and how it was to be done that one time."""


def test_again_keeps_what_was_asked_and_nothing_done() -> None:
    fields = {f.name for f in dataclasses.fields(SiteChange)}
    assert fields == {*CONFIGURED, *DONE}, "say which of the two a new field is"
    fresh = SiteChange(*[CONFIGURED[n] for n in ("host", "impairer", "site", "owner")])
    again = SiteChange(**CONFIGURED, **DONE).again()
    for name, value in CONFIGURED.items():
        assert getattr(again, name) is value, name
    for name in DONE.keys() - {"notice"}:
        assert getattr(again, name) == getattr(fresh, name), name
    assert again.notice is not DONE["notice"]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    return install_clock(monkeypatch)


D50 = ImpairmentParams(delay_ms=50.0)
L5 = ImpairmentParams(loss_pct=5.0)
PORT = Selector(port=5201, proto="tcp")
SCOPES = pytest.mark.parametrize("selector", [None, PORT], ids=["whole", "port"])


def _params(tree: ScopedState, selector: Selector | None) -> ImpairmentParams | None:
    return tree.whole if selector is None else tree.selectors[selector][1]


async def _on(
    host: KernelHost,
    selector: Selector | None,
    params: ImpairmentParams,
    *,
    expire: int | None = None,
    **how: Any,
) -> SiteChange:
    """Impair *host* with a change that has *how* set, and return that change."""
    change = SiteChange(host, NetEmImpairer(), SITE, OWNER, selector, complete=True)
    for name, value in how.items():
        setattr(change, name, value)
    await impair_sites([change], params, expire=expire, launch=launch_timer, made="it was made")
    return change


async def _timed(selector: Selector | None) -> KernelHost:
    """Return a host with a delay on it, and the timer that ends it."""
    host = KernelHost(id="test1", netdev=SITE.netdev)
    await _on(host, selector, D50, expire=60)
    host.sudo_commands.clear()
    host.timers.signals.clear()
    return host


@SCOPES
@pytest.mark.asyncio
async def test_what_was_read_is_shown_before_anything_changes(
    selector: Selector | None, clock: VirtualClock
) -> None:
    host = await _timed(selector)
    pid = host.timers.newest()
    seen: list[Any] = []

    def look(change: SiteChange, view: SiteView) -> None:
        sent = [command for command in host.sudo_commands if command.startswith("tc")]
        paused = [timer.group for timer in change.timers]
        seen.append((_params(view.tree, selector), paused, change.prior, sent))

    change = await _on(host, selector, L5, on_read=look)
    assert seen == [(D50, [pid], None, [])]
    assert change.verified is not None
    assert _params(change.verified.tree, selector) == L5.merged_over(base=D50)


@SCOPES
@pytest.mark.asyncio
async def test_a_look_that_refuses_changes_nothing(
    selector: Selector | None, clock: VirtualClock
) -> None:
    host = await _timed(selector)
    pid, before = host.timers.newest(), (host.qdisc, list(host.filters))

    def refuse(_change: SiteChange, _view: SiteView) -> None:
        raise LookupError("not this one")

    with pytest.raises(LookupError):
        await _on(host, selector, L5, on_read=refuse)
    assert (host.qdisc, host.filters) == before
    assert host.timers.running() == host.timers.alive() == [pid]
    assert not any(command.startswith("tc") for command in host.sudo_commands)


def _spoil(host: KernelHost, how: str) -> None:
    """Make the timer on *host* one that otto could not start again as it is."""
    pid = host.timers.newest()
    what, _comma, clearing = how.partition(", ")
    if clearing:
        host.timers.fire(pid, hold_at="tc qdisc del")
    [shell] = [p for p in host.timers.procs if p.pid == pid]
    if what == "age":
        shell.age = "?"
    elif what == "digits of age":
        shell.age = "9" * 310
    elif what == "sleep":
        shell.args = shell.args.replace("sleep 60", "sleep 1m")
    elif what == "digits":
        shell.args = shell.args.replace("sleep 60", f"sleep {'9' * 310}")
    elif what == "script":
        shell.args += " # otherwise"
    else:
        host.timers.answer(f"kill -STOP -- -{pid}")
        host.timers.signals.clear()


WAYS_TO_SPOIL = [
    "age",
    "age, clearing",
    "digits of age",
    "sleep",
    "digits",
    "script",
    "script, clearing",
    "paused",
]


@SCOPES
@pytest.mark.asyncio
@pytest.mark.parametrize("how", WAYS_TO_SPOIL)
async def test_a_timer_that_cannot_come_back(
    selector: Selector | None, how: str, clock: VirtualClock
) -> None:
    host = await _timed(selector)
    _spoil(host, how)

    def there() -> tuple[Any, ...]:
        return host.qdisc, list(host.filters), [(p.pid, p.stat) for p in host.timers.procs]

    before = there()
    with pytest.raises(ImpairmentRefusedError) as refused:
        await _on(host, selector, L5, purpose=Purpose.ENTER)
    said = str(refused.value)
    assert f"expire timer {host.timers.newest()} on test1/eth1.100" in said
    assert "try again" in said
    assert "otto link repair edge" in said
    assert host.timers.signals == []
    assert there() == before


@SCOPES
@pytest.mark.asyncio
@pytest.mark.parametrize("how", [how for how in WAYS_TO_SPOIL if how != "script, clearing"])
async def test_an_impair_goes_on_over_such_a_timer(
    selector: Selector | None, how: str, clock: VirtualClock
) -> None:
    host = await _timed(selector)
    _spoil(host, how)
    await _on(host, selector, L5)
    assert host.timers.alive() == []


@SCOPES
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["digits", "digits of age"])
async def test_a_repair_ends_a_timer_whose_end_no_float_holds(
    how: str, selector: Selector | None, clock: VirtualClock
) -> None:
    host = await _timed(selector)
    _spoil(host, how)
    outcome = await clear_site(SiteChange(host, NetEmImpairer(), SITE, OWNER, selector))
    assert (outcome.cleared, outcome.timers_cancelled) == (True, 1)
    assert host.timers.alive() == []


@SCOPES
@pytest.mark.asyncio
async def test_one_that_is_clearing_and_can_be_read_passes(
    selector: Selector | None, clock: VirtualClock
) -> None:
    host = await _timed(selector)
    host.timers.fire(host.timers.newest(), hold_at="tc qdisc del")
    change = await _on(host, selector, L5, purpose=Purpose.ENTER)
    assert change.verified is not None
    assert _params(change.verified.tree, selector) == L5


@SCOPES
@pytest.mark.asyncio
async def test_a_timer_until_a_moment(selector: Selector | None, clock: VirtualClock) -> None:
    """The time that the change itself took is no part of the sleep."""
    host = KernelHost(id="test1", netdev=SITE.netdev)
    clock.now = 100.0
    host.timers.when("tc qdisc replace", lambda: setattr(clock, "now", 110.0), after=True)
    change = await _on(host, selector, D50, until=130.4)
    assert [host.timers.sleep_of(g) for g in host.timers.alive()] == [21]
    assert change.launched_at == 110.0


@pytest.mark.asyncio
async def test_a_moment_that_has_passed_is_a_second_away(clock: VirtualClock) -> None:
    clock.now = 100.0
    host = KernelHost(id="test1", netdev=SITE.netdev)
    await _on(host, None, D50, until=99.0)
    assert [host.timers.sleep_of(g) for g in host.timers.alive()] == [1]


@pytest.mark.asyncio
async def test_nothing_applied_needs_no_timer_until_then(clock: VirtualClock) -> None:
    host = await _timed(None)
    change = await _on(host, None, ImpairmentParams(delay_ms=0.0), until=500.0)
    assert host.timers.alive() == []
    assert change.launched_at is None


@pytest.mark.asyncio
async def test_a_guard_that_is_asked_for_beside_the_protections(clock: VirtualClock) -> None:
    host = KernelHost(id="test1", netdev=SITE.netdev)
    guard = Guard(source_ports=frozenset({2222}))
    change = await _on(host, None, D50, guard=guard)
    assert change.verified is not None
    assert change.verified.tree.guard == guard


@pytest.mark.asyncio
@pytest.mark.parametrize("qlen", [0, 1000])
async def test_such_a_guard_needs_a_queue_too(clock: VirtualClock, qlen: int) -> None:
    host = KernelHost(id="test1", netdev=SITE.netdev, qlen=qlen)
    refused = pytest.raises(ImpairmentRefusedError, match="transmit queue length is 0")
    with contextlib.nullcontext() if qlen else refused:
        await _on(host, None, D50, guard=Guard())
    assert bool(host.sudo_commands) is bool(qlen)


@pytest.mark.asyncio
@pytest.mark.parametrize("paused", [True, False], ids=["paused", "running"])
async def test_a_timer_that_did_not_go_is_a_survivor(clock: VirtualClock, paused: bool) -> None:
    host = await _timed(None)
    pid = host.timers.newest()
    host.timers.deaf["KILL"] = {pid}

    def resumed() -> None:
        for proc in host.timers.procs:
            proc.stat = "S"

    if not paused:
        host.timers.when("kill -KILL", resumed)
    change = SiteChange(host, NetEmImpairer(), SITE, OWNER)
    with contextlib.suppress(UnfinishedCleanupError):
        await impair_sites([change], L5, expire=None, launch=never, made="it was made")
    assert change.survivors == {pid: paused}
