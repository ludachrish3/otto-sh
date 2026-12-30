"""Lose packets between a Zephyr guest and the bed host that runs it.

The guest's device on that host comes from ``scripts/bed/zephyr_guests.json``, the
table that starts the guests. The lab does not declare it: these devices are for
the guests, and only a test that wants one impaired says that it is there for tests.
"""

import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from otto.host.factory import create_host_from_dict
from otto.link import Way
from otto.link.netem import WHOLE_ROOT_HANDLE
from otto.link.receive import ifb_name
from scripts.bed import zephyr_guests
from tests._fixtures.console_release_arms import netem_dropped
from tests._fixtures.labdata import element_for, host_data


def hop_with_device(guest: str) -> tuple[Any, str]:
    """Build the host that runs *guest*, which declares *guest*'s device too; return both.

    The host is in no lab: in the guest's own lab otto would keep its connection
    to the guest free of the impairment, and nothing would be lost.
    """
    [row] = [row for row in zephyr_guests.read_table()["guests"] if row["element"] == guest]
    name = host_data(guest)["hop"]
    data = host_data(name)
    interfaces = {**data.get("interfaces", {}), row["tap"]: {"ip": row["host_ip"]}}
    hop = create_host_from_dict(
        {**data, "interfaces": interfaces, "log": "quiet"}, element=element_for(name)
    )
    return hop, row["tap"]


async def _dropped(hop: Any, tap: str) -> dict[Way, int]:
    """The packets otto's netem lost so far each way: on *tap*, and on its device for arrivals."""
    index = await hop.exec(f"cat /sys/class/net/{tap}/ifindex")
    assert index.is_ok, index
    counts: dict[Way, int] = {}
    for way, device in ((Way.OUT, tap), (Way.IN, ifb_name(int(index.output)))):
        shown = await hop.exec(f"tc -s qdisc show dev {device}")
        assert shown.is_ok, shown
        counts[way] = netem_dropped(shown.output, WHOLE_ROOT_HANDLE)
    return counts


@contextlib.asynccontextmanager
async def lossy_network(
    guest: str, *, percent: float, expire: float
) -> AsyncIterator[Callable[[], Awaitable[str | None]]]:
    """Lose *percent* of the packets each way between *guest* and its host while the body runs.

    Yields what tells whether each way has lost a packet by now: ``None`` when
    it has, else that there was too little loss. The counters are of the whole
    device: they show that the line lost packets, and not of which exchange.

    otto puts the device back when the body ends, however it ends; the *expire*
    timer is for a killed run only. It would clear an earlier impairment of the
    device with this one, so one that is already there is refused.

    Raises:
        RuntimeError: the device is already impaired, or cannot be read.
    """
    hop, tap = hop_with_device(guest)
    try:
        found = await hop.impairments(interface=tap)
        if found.entries or found.unread:
            raise RuntimeError(f"{hop.id}/{tap} is already impaired, or cannot be read: {found}")
        async with hop.impaired(loss=percent, interface=tap, expire=expire) as report:
            assert {entry.way for entry in report.applied} == {Way.OUT, Way.IN}, str(report)
            assert not any(entry.exempt for entry in report.applied), str(report)
            before = await _dropped(hop, tap)

            async def lacking() -> str | None:
                after = await _dropped(hop, tap)
                spared = [way.value for way in Way if after[way] <= before[way]]
                if not spared:
                    return None
                return f"too little loss: no packet was lost on the way {' and '.join(spared)}"

            yield lacking
    finally:
        await hop.close()
