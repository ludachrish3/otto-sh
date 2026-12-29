"""The repair of one port: it is never cut in half, and takes nothing it was not asked for."""

import asyncio

import pytest

from otto.link.manage import launch_timer
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, Selector
from otto.link.receive import device_removal_command
from otto.link.site import Site, SiteOwner
from otto.link.sitecore import (
    ClearOutcome,
    SiteChange,
    UnfinishedCleanupError,
    clear_site,
    impair_sites,
)

from ._receive_model import ReceiveHost
from ._tc_render import ROOT_LINE, KernelHost
from ._timer_host import install_clock
from .test_rollback import _state, _warnings

imp = NetEmImpairer()
DEV, IFB = "eth1.100", "ottoifb2"
OWNER = SiteOwner("edge", "edge", "a->b")
D50 = ImpairmentParams(delay_ms=50.0)
PORT = Selector(port=5201, proto="tcp")
SIBLING = Selector(port=53, proto="udp")
SSH = Guard(source_ports=frozenset({22}))
GUARDS = imp.guard_filter_commands(netdev=IFB, guard=SSH)


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _change(host: KernelHost, way: Way, selector: Selector | None) -> SiteChange:
    return SiteChange(host, imp, Site("test1", DEV, way), OWNER, selector)


async def _host(way: Way, *selectors: Selector) -> KernelHost:
    host = KernelHost() if way is Way.OUT else ReceiveHost(id="test1")
    for selector in selectors:
        await impair_sites(
            [_change(host, way, selector)], D50, expire=600, launch=launch_timer, made="done"
        )
    host.sudo_commands.clear()
    return host


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("beside", "step"),
    [([], "tc qdisc del"), ([SIBLING], "tc filter del"), ([SIBLING], "tc qdisc del")],
    ids=["the last port", "beside another, at a filter", "beside another, at the band"],
)
async def test_an_interrupt_never_leaves_half_of_a_port(
    beside: list[Selector], step: str, caplog
) -> None:
    """Half a port is a tree that otto cannot read, and that no repair would end."""
    host = await _host(Way.OUT, *beside, PORT)
    task = asyncio.ensure_future(clear_site(_change(host, Way.OUT, PORT)))
    host.timers.when(step, lambda: task.cancel() and None, after=True)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list(_state(host).selectors) == beside
    assert (host.qdisc == "") == (not beside)
    assert len(host.timers.running()) == len(host.timers.alive()) == len(beside)
    assert _warnings(caplog) == []


def _leftover(tree: str = "", *, guards: bool = False, served: bool = True) -> ReceiveHost:
    host = ReceiveHost(id="test1")
    host.rx.install(IFB, DEV) if served else host.rx.add(IFB)
    host.tree(IFB).qdisc, host.tree(IFB).filters = tree, list(GUARDS) if guards else []
    return host


class TestAPortThatIsNotThere:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("served", [True, False], ids=["with its redirect", "alone"])
    async def test_it_leaves_the_device(self, served: bool) -> None:
        """Nobody asked to end what an interrupted impair left. A bare repair does."""
        host = _leftover(served=served)
        assert await clear_site(_change(host, Way.IN, PORT)) == ClearOutcome(
            cleared=False, timers_cancelled=0, kept="a repair without --port removes it"
        )
        assert host.sudo_commands == []
        assert (await clear_site(_change(host, Way.IN, None))).cleared
        assert host.rx.clean

    @pytest.mark.asyncio
    @pytest.mark.parametrize("guards", [False, True], ids=["empty", "with its guard"])
    async def test_it_takes_what_a_ports_own_clear_leaves_last(self, guards: bool) -> None:
        host = _leftover(ROOT_LINE, guards=guards)
        assert (await clear_site(_change(host, Way.IN, PORT))).cleared
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_the_line_for_a_device_that_stayed_removes_it(self, caplog) -> None:
        """The port is gone by then, so its own repair would leave the device."""
        host = await _host(Way.IN, PORT)
        host.broken = device_removal_command(IFB)
        with pytest.raises(UnfinishedCleanupError) as failed:
            await clear_site(_change(host, Way.IN, PORT))
        host.broken = None
        assert "run 'otto link repair edge'" in str(failed.value)
        assert list(host.rx.ifbs) == [IFB], "the premise"
        await clear_site(_change(host, Way.IN, PORT))
        assert list(host.rx.ifbs) == [IFB]
        await clear_site(_change(host, Way.IN, None))
        assert host.rx.clean
