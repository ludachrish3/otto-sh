"""The packet loss of the console-release proof, on a model of the guests' host.

The real host is built from the lab and the guest table, and otto's own
impairment runs on it; only the commands are answered by the model.
"""

from typing import Any

import pytest

from otto.host.connections import SessionEnds
from otto.host.unix_host import UnixHost
from otto.link.hostio import ImpairmentRefusedError
from otto.link.netem import WHOLE_ROOT_HANDLE
from otto.link.receive import ifb_name
from otto.result import CommandResult, Results
from otto.utils import Status
from tests._fixtures import lossy_guest_line
from tests._fixtures.labdata import host_data
from tests._fixtures.lossy_guest_line import hop_with_device, lossy_network
from tests.unit.link._receive_model import ReceiveHost
from tests.unit.link._timer_host import install_clock
from tests.unit.link._wired_host import CLIENT, addresses

GUESTS = ("zephyr37_fat", "zephyr37_lfs", "zephyr27_fat")


class Bed:
    """The model of one guest's host, and the packets its devices lost."""

    def __init__(self, guest: str) -> None:
        self.hop, self.tap = hop_with_device(guest)
        self.model = ReceiveHost(id=self.hop.id, netdevs=["eth0", "eth1", self.tap])
        self.index = 2 + self.model.netdevs.index(self.tap)
        self.arrivals = ifb_name(self.index)
        login = host_data(self.hop.element.name)["ip"]
        self.ends = SessionEnds(server_address=login, server_port=22, client_address=CLIENT)
        self.model.addr_text = addresses(
            eth0="192.168.1.5", eth1=login, **{self.tap: self.hop.interfaces[self.tap].ip}
        )
        self.model.routes = {CLIENT: "eth1"}
        self.lost = dict.fromkeys((self.tap, self.arrivals), 0)

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        if cmd == f"cat /sys/class/net/{self.tap}/ifindex":
            return CommandResult(status=Status.Success, output=f"{self.index}\n", command=cmd)
        if not cmd.startswith("tc -s "):
            return await self.model.exec(cmd, timeout)
        shown = await self.model.exec(cmd.replace("tc -s ", "tc "), timeout)
        lost = self.lost[cmd.rsplit(maxsplit=1)[-1]]
        stats = f" Sent 9 bytes 9 pkt (dropped {lost}, overlimits 0 requeues 0) \n"
        lines = shown.output.splitlines(keepends=True)
        return CommandResult(
            status=shown.status, output="".join(line + stats for line in lines), command=cmd
        )

    async def run(self, cmd: str, sudo: bool = False, **_: object) -> Results:
        return await self.model.run(cmd, sudo)


@pytest.fixture(params=GUESTS)
def guest(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def bed(guest: str, monkeypatch: pytest.MonkeyPatch) -> Bed:
    install_clock(monkeypatch)
    bed = Bed(guest)

    async def ends(_host: Any) -> SessionEnds:
        return bed.ends

    monkeypatch.setattr(UnixHost, "exec", lambda _host, cmd, **kw: bed.exec(cmd, **kw))
    monkeypatch.setattr(UnixHost, "run", lambda _host, cmd, **kw: bed.run(cmd, **kw))
    monkeypatch.setattr(UnixHost, "session_ends", ends)
    return bed


def test_the_host_declares_the_guests_device_beside_its_own(guest: str) -> None:
    hop, tap = hop_with_device(guest)
    assert set(hop.interfaces) == {*host_data(host_data(guest)["hop"])["interfaces"], tap}


@pytest.mark.asyncio
async def test_both_ways_lose_packets_and_the_device_is_put_back(bed: Bed, guest: str) -> None:
    async with lossy_network(guest, percent=3, expire=1200) as lacking:
        for device in bed.lost:
            root = bed.model.tree(device).qdisc
            assert root.startswith(f"qdisc netem {WHOLE_ROOT_HANDLE} root")
            assert "loss 3%" in root
        assert await lacking() == "too little loss: no packet was lost on the way out and in"
        bed.lost[bed.tap] = 2
        assert await lacking() == "too little loss: no packet was lost on the way in"
        bed.lost[bed.arrivals] = 1
        assert await lacking() is None
    assert bed.model.rx.clean
    assert bed.model.tree(bed.tap).qdisc == ""


@pytest.mark.asyncio
async def test_a_host_without_the_declaration_is_refused(
    bed: Bed, guest: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control: this model refuses what a real host does."""
    hop, tap = hop_with_device(guest)
    del hop.interfaces[tap]
    monkeypatch.setattr(lossy_guest_line, "hop_with_device", lambda _guest: (hop, tap))
    with pytest.raises(ImpairmentRefusedError, match=f"does not declare '{tap}'"):
        async with lossy_network(guest, percent=3, expire=1200):
            pass


@pytest.mark.parametrize("way", ["out", "in"])
@pytest.mark.asyncio
async def test_a_line_that_is_already_impaired_is_refused_and_kept(
    bed: Bed, guest: str, way: str
) -> None:
    """The expire timer of a killed run would clear that impairment too."""
    await bed.hop.impair(delay=50, interface=bed.tap, direction=way)
    device = bed.tap if way == "out" else bed.arrivals
    before = bed.model.tree(device).qdisc
    assert "delay 50" in before
    with pytest.raises(RuntimeError, match="is already impaired"):
        async with lossy_network(guest, percent=3, expire=1200):
            pass
    assert bed.model.tree(device).qdisc == before
