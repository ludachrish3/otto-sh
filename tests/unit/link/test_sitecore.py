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
from otto.link.sitecore import ClearOutcome, clear_site, impair_site, restore_site

from ._tc_render import render_scoped_tree
from .test_manage_impair import DELAY_50_TEXT, FILTER_SCOPED_ONE, QDISC_SCOPED_ONE, FakeHost

OWNER = SiteOwner("edge", "edge", "a->b")
SITE = Site("test1", "eth1.100")


async def never(host: object, sentinel: str, argv: list[str]) -> object:
    raise AssertionError("no timer should launch")


def _host() -> FakeHost:
    return FakeHost("test1", "10.0.0.1")


async def _impair(
    host: FakeHost,
    params: ImpairmentParams,
    seen: list[ScopedState],
    selector: Selector | None = None,
) -> SiteRecord:
    return await impair_site(
        host,
        NetEmImpairer(),
        SITE,
        OWNER,
        params,
        selector=selector,
        expire=None,
        on_prior=seen.append,
        launch=never,
    )


@pytest.mark.asyncio
async def test_impair_site_returns_the_verified_record() -> None:
    host = _host()
    host.qdisc_texts = ["", DELAY_50_TEXT]
    seen: list[ScopedState] = []
    record = await _impair(host, ImpairmentParams(delay_ms=50.0), seen)
    assert record == SiteRecord("test1", "eth1.100", Way.OUT, ImpairmentParams(delay_ms=50.0))
    assert seen == [ScopedState.clean()]
    assert host.sudo_commands == [
        "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
    ]


@pytest.mark.asyncio
async def test_on_prior_runs_before_anything_is_sent() -> None:
    host = _host()
    host.qdisc_texts = ["", DELAY_50_TEXT]
    sent: list[list[str]] = []
    await impair_site(
        host,
        NetEmImpairer(),
        SITE,
        OWNER,
        ImpairmentParams(delay_ms=50.0),
        selector=None,
        expire=None,
        on_prior=lambda _prior: sent.append(list(host.sudo_commands)),
        launch=never,
    )
    assert sent == [[]]


@pytest.mark.asyncio
async def test_a_refusal_never_calls_on_prior() -> None:
    host = _host()
    host.qdisc_texts = ["qdisc htb 1: root refcnt 2 r2q 10 default 0\n"]
    seen: list[ScopedState] = []
    with pytest.raises(ValueError, match="foreign qdisc"):
        await _impair(host, ImpairmentParams(delay_ms=50.0), seen)
    assert seen == []


@pytest.mark.asyncio
async def test_a_validation_error_comes_after_on_prior() -> None:
    host = _host()
    seen: list[ScopedState] = []
    with pytest.raises(ValueError, match="--jitter requires a delay"):
        await _impair(host, ImpairmentParams(jitter_ms=5.0), seen)
    assert seen == [ScopedState.clean()]
    assert host.sudo_commands == []


@pytest.mark.asyncio
async def test_a_full_band_table_comes_after_on_prior() -> None:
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
    seen: list[ScopedState] = []
    with pytest.raises(ValueError, match="limit 8"):
        await _impair(
            host, ImpairmentParams(delay_ms=5.0), seen, selector=Selector(port=7000, proto="tcp")
        )
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_clearing_an_absent_selector_sends_nothing() -> None:
    host = _host()
    host.qdisc_texts, host.filter_texts = [QDISC_SCOPED_ONE], [FILTER_SCOPED_ONE]
    record = await _impair(
        host, ImpairmentParams(delay_ms=0.0), [], selector=Selector(port=53, proto="udp")
    )
    assert host.sudo_commands == []
    assert record.params.is_empty()


@pytest.mark.asyncio
async def test_clear_site_reports_whether_it_cleared() -> None:
    host = _host()
    outcome = await clear_site(host, NetEmImpairer(), SITE, OWNER, selector=None)
    assert outcome == ClearOutcome(cleared=False, timers_cancelled=0)
    assert host.sudo_commands == []

    host = _host()
    host.qdisc_texts = [DELAY_50_TEXT, ""]
    outcome = await clear_site(host, NetEmImpairer(), SITE, OWNER, selector=None)
    assert outcome.cleared is True
    assert host.sudo_commands == ["tc qdisc del dev eth1.100 root"]


@pytest.mark.asyncio
async def test_restore_site_reads_then_rebuilds_from_what_is_there() -> None:
    imp = NetEmImpairer()
    one = ScopedState.from_selectors(
        selectors={Selector(port=5201, proto="tcp"): (4, ImpairmentParams(delay_ms=200.0))}
    )
    host = _host()
    await restore_site(host, imp, SITE, one)
    assert host.commands[0] == "tc qdisc show dev eth1.100"
    assert host.sudo_commands == list(
        site_commands(imp, "eth1.100", current=ScopedState.clean(), target=one)
    )


@pytest.mark.asyncio
async def test_restoring_a_foreign_state_is_one_root_delete() -> None:
    host = _host()
    await restore_site(host, NetEmImpairer(), SITE, ScopedState.foreign())
    assert host.sudo_commands == ["tc qdisc del dev eth1.100 root"]


MARKED_50_TEXT = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
LEGACY_20_TEXT = "qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n"


@pytest.mark.asyncio
async def test_impair_over_a_legacy_root_sends_one_replace_and_verifies() -> None:
    """A root without otto's handle on a link's site is otto's: merged, rewritten once, marked."""
    host = _host()
    host.qdisc_texts = [LEGACY_20_TEXT, MARKED_50_TEXT]
    seen: list[ScopedState] = []
    record = await _impair(host, ImpairmentParams(delay_ms=50.0), seen)
    assert record.params == ImpairmentParams(delay_ms=50.0)
    assert seen == [ScopedState.whole_link(params=ImpairmentParams(delay_ms=20.0), legacy=True)]
    assert host.sudo_commands == [
        "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms"
    ]


@pytest.mark.asyncio
async def test_clear_of_a_legacy_root_deletes_it() -> None:
    host = _host()
    host.qdisc_texts = [LEGACY_20_TEXT, ""]
    outcome = await clear_site(host, NetEmImpairer(), SITE, OWNER, selector=None)
    assert outcome == ClearOutcome(True, 0)
    assert host.sudo_commands == ["tc qdisc del dev eth1.100 root"]


@pytest.mark.asyncio
async def test_restore_of_a_legacy_state_rebuilds_it_with_otto_handle() -> None:
    host = _host()
    legacy = ScopedState.whole_link(params=ImpairmentParams(delay_ms=20.0), legacy=True)
    await restore_site(host, NetEmImpairer(), SITE, legacy)
    assert host.sudo_commands == [
        "tc qdisc replace dev eth1.100 root handle 6f74: netem delay 20ms"
    ]
