"""A change of a container's network that is interrupted, or that its docker host rejects."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from otto.errors import OttoError
from otto.link.hostio import LinkCommandFailedError
from otto.link.netem import NetEmImpairer
from otto.link.params import Selector

from ._container_model import Bed
from ._timer_host import VirtualClock, install_clock

imp = NetEmImpairer()


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    return install_clock(monkeypatch)


async def _impair(bed: Bed) -> None:
    await bed.host.impair(delay="9ms", port="5000")


async def _block(bed: Bed) -> None:
    async with bed.host.impaired(delay="9ms", port="5000"):
        assert 5000 in await _ports(bed)


async def _repair(bed: Bed) -> None:
    await bed.host.repair(port="443")


CHANGES = {_impair: {443, 80, 5000}, _block: {443, 80}, _repair: {80}}
"""What each of them leaves, when 443 and 80 were there before."""

changes = pytest.mark.parametrize("change", CHANGES, ids=lambda change: change.__name__[1:])
ways = pytest.mark.parametrize("way", ["in", "out"])


def _read(bed: Bed, device: str) -> dict[str, str]:
    """Return what :meth:`parse_scoped` takes, and leave no trace of the look."""
    qdiscs = bed.net.ask(f"tc qdisc show dev {device}").output
    filters = bed.net.ask(f"tc filter show dev {device} parent 1:").output
    del bed.net.commands[-2:]
    return {"qdisc_output": qdiscs, "filter_output": filters}


async def _ports(bed: Bed) -> set[int]:
    found = await bed.host.impairments()
    return {entry.selector.port for entry in found.entries if entry.selector is not None}


def _two_ports(way: str) -> Bed:
    """Return a container with two ports impaired *way*."""
    bed = Bed()
    asyncio.run(bed.host.impair(delay="5ms", port="443", direction=way))
    asyncio.run(bed.host.impair(delay="50ms", port="80", direction=way))
    return bed


def _commands_of(change: Callable[[Bed], Any], way: str) -> int:
    bed = _two_ports(way)
    before = bed.docker.timers.count
    asyncio.run(change(bed))
    return bed.docker.timers.count - before


@ways
@changes
def test_a_change_that_is_cancelled_anywhere_puts_back_what_was_there(
    change: Callable[[Bed], Any], way: str
) -> None:
    cancelled = 0
    for nth in range(1, _commands_of(change, way) + 1):
        bed = _two_ports(way)

        async def cancels(bed: Bed = bed, nth: int = nth) -> None:
            task = asyncio.ensure_future(change(bed))
            bed.after(nth, task.cancel)
            await task

        completed = False
        try:
            asyncio.run(cancels())
            completed = True
        except asyncio.CancelledError:
            cancelled += 1
        left = asyncio.run(_ports(bed))
        before = {443, 80}
        assert left in ([CHANGES[change]] if completed else [before, CHANGES[change]]), nth
    assert cancelled


@ways
@changes
def test_a_connection_that_dies_anywhere_in_a_change_leaves_all_or_nothing(
    change: Callable[[Bed], Any], way: str
) -> None:
    """The command takes effect and its answer is lost. The next one gets a new session."""
    failures = 0
    for nth in range(_commands_of(change, way)):
        bed = _two_ports(way)

        def dies(bed: Bed = bed) -> None:
            bed.docker.timers.lost = ""

        bed.after(nth, dies) if nth else dies()
        said = ""
        try:
            asyncio.run(change(bed))
        except OttoError as e:
            said = str(e)
            failures += 1
        left = asyncio.run(_ports(bed))
        told = "was not put back" in said and "--port 5000'" in said
        assert told or left in ([{443, 80}, CHANGES[change]] if said else [CHANGES[change]]), (
            nth,
            said,
        )
    assert failures


@pytest.mark.parametrize("always", [False, True], ids=["once", "always"])
@ways
def test_a_removal_that_the_host_rejects_half_way_goes_on_and_says_what_is_known(
    way: str, always: bool
) -> None:
    """The rest of the removal is still sent, as on a host, and the read after it judges it.

    The error says which command was rejected, that the port may be partly removed, and where
    to look. otto cannot tell what is right to do with the rest, so it advises nothing that
    deletes.
    """
    port, device = Selector(port=5000), "if2" if way == "out" else "ottoifb2"
    bed = _two_ports(way)
    asyncio.run(bed.host.impair(delay="9ms", port="5000", direction=way))
    band, _params = imp.parse_scoped(**_read(bed, device)).selectors[port]
    commands = imp.scoped_clear_selector_commands(netdev=device, band=band, selector=port)
    for nth, command in enumerate(commands):
        bed = _two_ports(way)
        asyncio.run(bed.host.impair(delay="9ms", port="5000", direction=way))
        setattr(bed.net, "broken" if always else "fail_on", command)
        before = len(bed.net.sudo_commands)
        with pytest.raises(LinkCommandFailedError) as failed:
            asyncio.run(bed.host.repair(port="5000"))
        sent = bed.net.sudo_commands[before:]
        rest = commands[nth + 1 :]
        assert sent[sent.index(command) + 1 :][: len(rest)] == rest, nth
        said = str(failed.value)
        assert f"'{command}' did not succeed" in said, nth
        assert "port 5000 may be partly removed" in said, nth
        assert "'otto host test1.store.web impairments' shows what is left" in said, nth
        assert " root" not in said.replace(command, ""), nth
        assert "repair" not in said.removeprefix("repair failed"), nth


@ways
def test_a_tree_that_is_half_removed_is_left_alone_and_only_shown(way: str) -> None:
    """Nothing tells otto's part from somebody else's, so nothing is advised that deletes."""
    bed = _two_ports(way)
    device = "if2" if way == "out" else "ottoifb2"
    band, _params = imp.parse_scoped(**_read(bed, device)).selectors[Selector(port=443)]
    [first, *_rest] = imp.scoped_clear_selector_commands(
        netdev=device, band=band, selector=Selector(port=443)
    )
    assert bed.net.ask(first).is_ok
    with pytest.raises(OttoError) as refused:
        asyncio.run(bed.host.repair())
    entered = f"sudo nsenter --net={bed.net.file}"
    assert str(refused.value).endswith(
        f"so it does not touch it: '{entered} tc qdisc show dev {device}' on test1 and "
        f"'{entered} tc filter show dev {device} parent 1:' on test1 show what is there"
    )
