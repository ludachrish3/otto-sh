"""The expire timers launch exactly today's command lines."""

import pytest

from otto.host.daemon import launch_command
from otto.link import manage
from otto.link.commands import selector_clear_script, timer_argv
from otto.link.manage import TimerLaunch, impair_link
from otto.link.netem import NetEmImpairer
from otto.link.params import ImpairmentParams, ScopedState, Selector
from otto.link.site import Site, SiteOwner
from otto.link.sitecore import SiteChange, rebuild_tree
from otto.result import CommandResult, Status

from .test_manage_impair import (
    DELAY_50_TEXT,
    FILTER_SCOPED_ONE,
    QDISC_SCOPED_ONE,
    FakeHost,
    _bed,
)


@pytest.fixture
def recorded(monkeypatch) -> list[list[str]]:
    seen: list[list[str]] = []

    async def record(host, sentinel, argv):
        seen.append(list(argv))
        # The host starts it, as an accepted launch does: impair looks for it.
        host.timers.answer(launch_command(sentinel, argv))
        return TimerLaunch("", CommandResult(status=Status.Success))

    monkeypatch.setattr(manage, "_launch_daemon", record)
    return seen


@pytest.mark.asyncio
async def test_a_whole_expire_launches_exactly_one_sleep_and_the_root_delete(recorded) -> None:
    lab, test1, _, _ = _bed()
    test1.qdisc_texts = ["", DELAY_50_TEXT]
    await impair_link(
        lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1", expire=30
    )
    assert recorded == [["bash", "-c", "sleep 30 && tc qdisc del dev eth1.100 root"]]


@pytest.mark.asyncio
async def test_a_selector_expire_launches_todays_script(recorded) -> None:
    lab, test1, _, _ = _bed()
    test1.qdisc_texts = ["", QDISC_SCOPED_ONE]
    test1.filter_texts = ["", FILTER_SCOPED_ONE]
    selector = Selector(port=5201, proto="tcp")
    await impair_link(
        lab,
        ident="edge",
        params=ImpairmentParams(delay_ms=200.0),
        from_host="test1",
        selector=selector,
        expire=30,
    )
    script = selector_clear_script(NetEmImpairer(), "eth1.100", band=4, selector=selector)
    assert recorded == [timer_argv(script, 30)]


@pytest.mark.asyncio
async def test_restoring_a_foreign_state_is_one_root_delete() -> None:
    host = FakeHost(id="test1", ip="10.10.200.11")
    site, owner = Site("test1", "eth1.100"), SiteOwner("edge", "edge", "a->b")
    change = SiteChange(host, NetEmImpairer(), site, owner)
    await rebuild_tree(change, "eth1.100", ScopedState.foreign(), ScopedState.clean())
    assert host.sudo_commands == ["tc qdisc del dev eth1.100 root"]
