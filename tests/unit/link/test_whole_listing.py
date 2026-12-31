"""A listing that the kernel interrupted is asked for again, wherever otto reads one.

It interrupts one whenever any interface of the host comes or goes meanwhile, so another
program's containers can do it to every command that otto runs.
"""

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from otto.check import Verdict
from otto.link import _check_rows as rows
from otto.link import hostio
from otto.link.check import check_link
from otto.link.hostio import LinkCommandFailedError
from otto.link.manage import impair_link, read_link_state, repair_link
from otto.link.params import ImpairmentParams
from otto.link.receive import qdisc_command, read_all_qdiscs, read_links, read_listing
from otto.result import CommandResult, Status

from ._check_fakes import bed, patch_sleep
from ._link_shared import D50, PORT
from ._receive_model import ReceiveHost
from ._timer_host import VirtualClock, install_clock
from .test_manage_impair import INPATH, MGMT_LINK, TEST1_ADDR, TEST3_ADDR, _kernel_bed
from .test_netem_capable import LINK
from .test_receive_links import _bed

INTERRUPTED = "Dump was interrupted and may be inconsistent.\n"
LISTINGS = ("ip -o addr show", "ip -o link show", "tc qdisc show", "tc filter show")
DEV = "eth1.100"


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    patch_sleep(monkeypatch)
    return install_clock(monkeypatch)


class _Interfaces:
    """Interfaces that come and go: a listing is cut twice, and then whole."""

    def __init__(self) -> None:
        self.asked: str | None = None
        self.cuts = 0

    def disturb(self, answer: CommandResult) -> CommandResult:
        """Return what the host answers in place of *answer*, with what ``tc`` says of it."""
        cmd = answer.command
        self.asked, self.cuts = cmd, self.cuts + 1 if cmd == self.asked else 1
        if not cmd.startswith(LISTINGS):
            return answer
        if self.cuts > 2:
            self.asked = None  # the same listing for another reader is cut again
            return answer
        said = "" if "2>/dev/null" in cmd else INTERRUPTED
        return CommandResult(status=Status.Success, output=said, command=cmd)


class _Busy(ReceiveHost):
    """A host whose containers come and go."""

    async def exec(self, cmd: str, timeout: float | None = None, **kw: object) -> CommandResult:
        if not hasattr(self, "interfaces"):
            self.interfaces = _Interfaces()
        return self.interfaces.disturb(await super().exec(cmd, timeout, **kw))


def _disturbed(host: Any) -> Any:
    """Return *host*, whose interfaces come and go from now on."""
    real, interfaces = host.exec, _Interfaces()

    async def execute(cmd: str, timeout: float | None = None, **kw: object) -> CommandResult:
        return interfaces.disturb(await real(cmd, timeout, **kw))

    host.exec = execute  # type: ignore[method-assign]
    return host


async def _impaired_and_repaired(kind: type[ReceiveHost]) -> dict[str, object]:
    """Impair a port of a link and repair it; return what was read and what was changed."""
    lab, _ = _bed()
    host = kind(id="test1", ip="10.10.200.11", addr_text=TEST1_ADDR)
    lab.hosts["test1"] = host
    await impair_link(lab, ident="edge", params=D50, selector=PORT)
    impaired = await read_link_state(lab, LINK)
    await repair_link(lab, ident="edge")
    repaired = await read_link_state(lab, LINK)
    return {"impaired": impaired, "repaired": repaired, "changes": host.sudo_commands}


@pytest.mark.asyncio
async def test_a_link_is_impaired_and_repaired_on_a_host_whose_interfaces_come_and_go():
    """As on a calm one: the same changes, and nothing is taken for not there."""
    calm = await _impaired_and_repaired(ReceiveHost)
    assert calm["impaired"] != calm["repaired"], "the premise"
    assert await _impaired_and_repaired(_Busy) == calm


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("link", "host", "at"),
    [
        (INPATH, ("test3", TEST3_ADDR), {"ip": "10.10.200.13", "netdev": "eth1.200"}),
        (MGMT_LINK, ("test1", TEST1_ADDR), {"ip": "10.10.200.11"}),
    ],
    ids=["a middlebox, by its addresses", "the login's interface, by its queue length"],
)
async def test_what_only_such_a_host_is_asked_is_whole_too(link, host, at):
    async def impaired(*, busy: bool) -> tuple[object, list[str]]:
        lab, placed = _kernel_bed(link, *host, **at)
        if busy:
            _disturbed(placed)
        report = await impair_link(lab, ident=link.name, params=D50, from_host="test1")
        return report.applied, placed.sudo_commands

    applied, sent = await impaired(busy=False)
    assert applied, "the premise"
    assert await impaired(busy=True) == (applied, sent)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ask",
    [
        lambda host: read_listing(host, qdisc_command(DEV)),
        lambda host: read_links(host, strict=True),
        read_links,
        read_all_qdiscs,
        lambda host: rows.read(SimpleNamespace(host=host, ran=[], said=[]), [qdisc_command(DEV)]),
    ],
    ids=["one interface", "devices, strictly", "devices", "every qdisc", "a row of the check"],
)
async def test_every_reader_gets_the_whole_answer(ask):
    busy, calm = (kind(id="test1", addr_text=TEST1_ADDR) for kind in (_Busy, ReceiveHost))
    assert await ask(busy) == await ask(calm)
    assert len(busy.commands) == 3 * len(calm.commands)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["at the write", "at the timer"])
async def test_a_cancelled_change_is_taken_back_all_the_same(ending: str):
    """The earlier impairment is back, and so is its timer."""

    async def left(kind: type[ReceiveHost]) -> dict[str, object]:
        lab, _ = _bed()
        host = kind(id="test1", ip="10.10.200.11", addr_text=TEST1_ADDR)
        lab.hosts["test1"] = host
        await impair_link(lab, ident="edge", params=D50, expire=600)
        change = asyncio.ensure_future(
            impair_link(lab, ident="edge", params=ImpairmentParams(loss_pct=5.0), expire=60)
        )
        when = "tc qdisc replace" if ending == "at the write" else "exec -a"
        host.timers.when(when, change.cancel, after=True)
        with pytest.raises(asyncio.CancelledError):
            await change
        state = await read_link_state(lab, LINK)
        assert not state.read_errors
        return {"state": state, "timers": len(host.timers.running())}

    calm = await left(ReceiveHost)
    assert calm["timers"], "the premise"
    assert await left(_Busy) == calm


@pytest.mark.asyncio
@pytest.mark.parametrize("ident", ["edge", "dataplane"], ids=["an end", "a middlebox"])
async def test_a_check_passes_on_a_host_whose_interfaces_come_and_go(ident: str):
    """It shows what `tc` says of its errors, where there are filters that could be missing."""

    async def verdicts(*, busy: bool) -> list[tuple[str, object]]:
        lab, *hosts = bed()
        for host in hosts if busy else []:
            _disturbed(host)
        report = await check_link(lab=lab, ident=ident, from_host="test1")
        return [(row.feature, row.verdict) for row in report.hosts[0].sandbox]

    calm = await verdicts(busy=False)
    assert Verdict.PASS in dict(calm).values(), "the premise"
    assert await verdicts(busy=True) == calm


@pytest.mark.asyncio
async def test_a_check_says_that_a_listing_never_got_whole():
    lab, _, _, test3 = bed()
    test3.rules.insert(0, ("ip -o addr show", True, INTERRUPTED))
    report = await check_link(lab=lab, ident="dataplane")
    [host] = report.hosts
    assert {row.verdict for row in host.sandbox} == {Verdict.SKIPPED}
    assert all("the listing was interrupted" in row.output for row in host.sandbox)


@pytest.mark.asyncio
async def test_a_listing_that_never_gets_whole_is_a_failed_read(clock: VirtualClock):
    host = ReceiveHost(id="test1", addr_text=TEST1_ADDR)
    host._read = lambda cmd: host._ok(cmd, INTERRUPTED)  # type: ignore[method-assign]
    with pytest.raises(LinkCommandFailedError, match="the listing was interrupted"):
        await read_listing(host, qdisc_command(DEV))
    assert len(host.commands) > 2
    assert clock.now == pytest.approx(hostio.LISTING_TIMEOUT)


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [read_listing, lambda host, _command: read_links(host)])
async def test_a_command_that_failed_is_asked_once(read):
    """Whatever it said: what to make of a failure is the caller's."""
    host = ReceiveHost(id="test1", addr_text=TEST1_ADDR)
    failed = CommandResult(status=Status.Failed, output=INTERRUPTED, command="", retcode=1)
    host.exec = AsyncMock(return_value=failed)  # type: ignore[method-assign]
    with pytest.raises(LinkCommandFailedError):
        await read(host, qdisc_command(DEV))
    assert host.exec.await_count == 1
