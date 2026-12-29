"""The per-site core: impair, clear and restore one interface, in the order the host sees."""

import pytest

from otto.link.commands import site_commands
from otto.link.netem import NetEmImpairer
from otto.link.params import (
    FIRST_SELECTOR_BAND,
    MAX_SELECTORS,
    ImpairmentParams,
    ScopedState,
    Selector,
)
from otto.link.site import Site, SiteOwner, SiteRecord, Way
from otto.link.sitecore import (
    ClearOutcome,
    SiteChange,
    clear_site,
    impair_site,
    read_site,
    rebuild_tree,
)

from ._tc_render import render_scoped_tree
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
