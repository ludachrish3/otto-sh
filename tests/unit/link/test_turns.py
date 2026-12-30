"""Two tasks of one otto on one interface: each change waits for the one before it.

What is there in the end is what the two leave one after the other.
"""

import asyncio
import dataclasses
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from otto import invocation
from otto.link.manage import repair_all
from otto.link.model import Way
from otto.link.site import Site
from otto.link.turns import turns_on

from ._impaired_host import AT_PORT, AT_SIBLING, FORMS, WAYS, Host, Options
from ._link_shared import _warnings
from ._timer_host import install_clock
from .test_link_host_parity import ALTNAME

L10: Options = {"loss": 10}
"""The second impairment, where the first is a loss of 5 %."""
PAIRS: dict[str, tuple[Options, Options]] = {
    "two ports": ({"loss": 5, **AT_PORT}, {"delay": 7, **AT_SIBLING}),
    "one port twice": ({"loss": 5, "expire": 60, **AT_PORT}, {**L10, "expire": 90, **AT_PORT}),
    "the interface twice": ({"loss": 5, "expire": 60}, {**L10, "expire": 90}),
    "a port, then the interface": ({"loss": 5, **AT_PORT}, L10),
    "the interface, then a port": ({"loss": 5}, {**L10, **AT_PORT}),
}
TWO = pytest.mark.parametrize("two", PAIRS.values(), ids=PAIRS)


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def yielding(bed: Host, before: Callable[[str], Awaitable[object]] | None = None) -> Host:
    """Let other tasks run before each command to the host, as a real one does."""

    def slow(send: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        async def sent(cmd: str, *args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(0)
            if before is not None:
                await before(cmd)
            return await send(cmd, *args, **kwargs)

        return sent

    bed.model.exec, bed.model.run = slow(bed.model.exec), slow(bed.model.run)
    return bed


@asynccontextmanager
async def _held_by_another_task(way: Way) -> AsyncGenerator[None, None]:
    """Have a task of its own hold the turn of ``eth1``."""
    taken, end = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with turns_on(Site("test1", "eth1", way)):
            taken.set()
            await end.wait()

    holder = asyncio.ensure_future(hold())
    await taken.wait()
    yield
    end.set()
    await holder


async def until_stuck(*tasks: asyncio.Task[Any]) -> None:
    """Let *tasks* run until the model host has nothing more to do for them."""
    for _ in range(3000):
        await asyncio.sleep(0)
    assert not any(task.done() for task in tasks)


async def _ended(*work: Awaitable[object]) -> list[str]:
    """Run *work* together, and say how each of them ended."""
    done = await asyncio.gather(*work, return_exceptions=True)
    return [f"{type(d).__name__}: {d}" if isinstance(d, Exception) else "made" for d in done]


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("way", ["out", "in", None])
@TWO
async def test_two_impairs(two: tuple[Options, Options], way: str | None, form: str) -> None:
    first, second = two
    bed, reference = yielding(Host()), Host()
    ended = await _ended(bed.impair(form, way, **first), bed.impair(form, way, **second))
    one_by_one = await _ended(reference.impair(form, way, **first))
    one_by_one += await _ended(reference.impair(form, way, **second))
    assert ended == one_by_one
    assert bed.there()[:3] == reference.there()[:3]
    assert sorted(bed.ends().values(), key=str) == sorted(reference.ends().values(), key=str)
    bed.assert_none_is_paused()


@pytest.mark.asyncio
@WAYS
async def test_the_host_and_the_link_wait_for_each_other(way: str) -> None:
    bed = yielding(Host())
    ended = await _ended(
        bed.impair("link", way, loss=5, **AT_PORT), bed.impair("host", way, delay=7, **AT_SIBLING)
    )
    assert ended == ["made", "made"]
    assert len(bed.tree(way).selectors) == 2


@pytest.mark.asyncio
async def test_two_names_of_one_interface() -> None:
    bed = yielding(Host(altname=ALTNAME))
    ended = await _ended(
        *(
            bed.host.impair(interface=name, direction="out", **asked)
            for name, asked in zip((ALTNAME, "eth1"), PAIRS["two ports"], strict=True)
        )
    )
    assert ended == ["made", "made"]
    assert len(bed.tree("out").selectors) == 2


@pytest.mark.asyncio
@FORMS
@WAYS
@pytest.mark.parametrize("asked", [{}, AT_PORT], ids=["whole", "port"])
async def test_a_repair_and_an_impair(asked: Options, way: str, form: str) -> None:
    """The repair can come first, because it asks the host less before it begins."""
    bed, alone = yielding(Host()), Host()
    clean = bed.there()
    await alone.impair(form, way, loss=5, expire=60, **asked)
    call = bed._host_call if form == "host" else bed._link_call
    at = way if form == "host" else None
    ended = await _ended(
        bed.impair(form, way, loss=5, expire=60, **asked), call("repair", asked, at)
    )
    assert ended == ["made", "made"]
    assert bed.there() in (clean, alone.there())


@pytest.mark.asyncio
@pytest.mark.parametrize("sweep", ["the host", "all links"])
@pytest.mark.parametrize("after", range(0, 90, 3))
async def test_a_sweep_comes_while_an_impair_is_made(after: int, sweep: str) -> None:
    """Whatever it saw half made, nothing fails, and each way is as before the impair or as after.

    It repairs what was there when it looked, so one way can be impaired after that.
    """
    bed = yielding(Host())

    async def later() -> None:
        for _ in range(after):
            await asyncio.sleep(0)
        await (bed.host.repair() if sweep == "the host" else _repaired(bed))

    impairing = asyncio.ensure_future(bed.impair(loss=5, **AT_PORT))
    assert await _ended(impairing, later()) == ["made", "made"]
    alone = Host()
    await alone.impair(loss=5, **AT_PORT)
    for way in ("out", "in"):
        assert bed.tree(way) in (Host().tree(way), alone.tree(way))
    await bed.host.repair()
    assert bed.there() == Host().there()


async def _repaired(bed: Host) -> None:
    report = await repair_all(lab=bed.lab)
    assert (report.failures, report.skipped) == ([], [])


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("verb", ["impair", "repair"])
async def test_a_cancellation_while_it_waits_changes_nothing(verb: str, form: str) -> None:
    bed = yielding(Host())
    await bed.impair(delay=50, expire=60)
    before, sent = bed.there(), list(bed.model.sudo_commands)
    call = bed._host_call if form == "host" else bed._link_call
    async with _held_by_another_task(Way.IN):
        waiting = asyncio.ensure_future(call(verb, {"loss": 5} if verb == "impair" else {}, None))
        await until_stuck(waiting)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    changed = [cmd for cmd in bed.model.sudo_commands[len(sent) :] if " show " not in cmd]
    assert (bed.there(), changed) == (before, [])
    await bed.impair(form, loss=5)
    assert bed.both() != [None, None]


@pytest.mark.asyncio
async def test_a_sweep_holds_one_interface_at_a_time() -> None:
    """While it waits for ``eth1``, another task can change ``eno2``, which it has repaired."""
    bed = Host(fields={"interfaces": {"eth1": "10.0.1.1", "eno2": "10.0.2.1"}})
    bed.model.netdevs.append("eno2")
    for name in ("eno2", "eth1"):
        await bed.host.impair(interface=name, direction="out", delay=5, port=80)
    yielding(bed)
    async with _held_by_another_task(Way.OUT):
        sweep = asyncio.ensure_future(bed.host.repair())
        await until_stuck(sweep)
        assert not bed.model.tree("eno2").qdisc
        await bed.host.impair(interface="eno2", direction="out", delay=7, port=80)
    await sweep
    assert [bool(bed.model.tree(name).qdisc) for name in ("eno2", "eth1")] == [True, False]


@pytest.mark.asyncio
@pytest.mark.timeout(20)
async def test_two_links_with_the_same_ends_the_other_way_round() -> None:
    ends = [Site("a", "eth1", Way.OUT), Site("b", "eth9", Way.IN)]
    order: list[str] = []

    async def change(name: str, sites: list[Site]) -> None:
        async with turns_on(*sites):
            order.append(name)
            await asyncio.sleep(0)
            order.append(name)

    await asyncio.gather(
        change("1", ends), change("2", ends[::-1]), change("3", ends), change("4", ends[::-1])
    )
    assert order == list("11223344")


def test_a_host_is_used_from_one_event_loop_after_the_other() -> None:
    """Python 3.10 binds a lock to the loop on which somebody first waited for it."""
    bed = yielding(Host())

    async def both(first: Options, second: Options) -> list[str]:
        return await _ended(bed.impair(way="out", **first), bed.impair(way="out", **second))

    for two in (PAIRS["two ports"], PAIRS["one port twice"], PAIRS["two ports"]):
        assert asyncio.run(both(*two)) == ["made", "made"]
    assert len(bed.tree("out").selectors) == 2


def test_a_loop_that_was_stopped_in_a_change_blocks_no_later_one() -> None:
    bed = yielding(Host())

    async def cut_off() -> None:
        async with _held_by_another_task(Way.OUT):
            waiting = asyncio.ensure_future(bed.impair(loss=5))
            await until_stuck(waiting)
            raise KeyError("the program's")

    with pytest.raises(KeyError):
        asyncio.run(cut_off())
    asyncio.run(bed.impair(loss=5))
    assert None not in bed.both()


####################
#  Blocks
####################


@pytest.mark.asyncio
@FORMS
@pytest.mark.parametrize("way", ["out", "in", None])
@pytest.mark.parametrize("before", [{}, {"delay": 30, "expire": 600, **AT_PORT}], ids=str)
async def test_two_blocks_for_two_ports(before: Options, way: str | None, form: str) -> None:
    """Both are there together, whichever ends first, and both go."""
    bed = Host()
    if before:
        await bed.impair(form, way, **before)
    clean = bed.there()[:3]
    yielding(bed)
    ways = [way] if way else ["out", "in"]
    entered = [asyncio.Event(), asyncio.Event()]

    async def one(mine: int, options: Options) -> None:
        async with bed.block_of(form, options, way):
            entered[mine].set()
            await entered[1 - mine].wait()
            assert [len(bed.tree(w).selectors) for w in ways] == [2] * len(ways)

    first, second = PAIRS["two ports"]
    assert await _ended(one(0, first), one(1, second)) == ["made", "made"]
    assert bed.there()[:3] == clean
    assert len(bed.timers.running()) == (len(ways) if before else 0)
    bed.assert_none_is_paused()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@FORMS
@pytest.mark.parametrize("task", [False, True], ids=["the same task", "a task of its own"])
@pytest.mark.parametrize("verb", ["impair", "repair", "block"])
async def test_a_change_in_the_body_does_not_wait_for_the_block(
    verb: str, task: bool, form: str
) -> None:
    bed = yielding(Host())

    async def change() -> None:
        if verb == "block":
            async with bed.block_of(form, {"delay": 7, **AT_SIBLING}, None):
                assert len(bed.tree("in").selectors) == 2
        else:
            call = bed._host_call if form == "host" else bed._link_call
            await call(verb, AT_SIBLING | ({"delay": 7} if verb == "impair" else {}), None)

    async with bed.block_of(form, {"loss": 5, **AT_PORT}, None):
        await (asyncio.ensure_future(change()) if task else change())
    left = [len(bed.tree(way).selectors) for way in ("out", "in")]
    assert left == ([1, 1] if verb == "impair" else [0, 0])


@pytest.mark.asyncio
@FORMS
async def test_the_end_of_a_block_waits_and_the_deadline_counts_that(
    form: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bed = yielding(Host())
    entered = asyncio.Event()

    async def block() -> None:
        async with bed.block_of(form, {"loss": 5, "expire": 60}, "out"):
            entered.set()
            await asyncio.Event().wait()

    running = asyncio.ensure_future(block())
    await entered.wait()
    async with _held_by_another_task(Way.OUT):
        before = bed.there()
        policy = dataclasses.replace(invocation.current_policy(), teardown_deadline=0.0)
        monkeypatch.setattr(invocation, "current_policy", lambda: policy)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    assert bed.there() == before, "its timer clears it"
    [said] = [w for w in _warnings(caplog) if "before its turn" in w]
    assert "test1/eth1 was not put back, because otto was stopped before its turn" in said
    await bed.host.repair()
    assert bed.both() == [None, None]


@pytest.mark.asyncio
@FORMS
async def test_a_cancellation_while_the_entry_waits(form: str) -> None:
    bed = yielding(Host())
    await bed.impair(delay=50, expire=60)
    before = bed.there()

    async def block() -> None:
        async with bed.block_of(form, {"loss": 5}, None):
            raise AssertionError("it was entered")

    async with _held_by_another_task(Way.IN):
        waiting = asyncio.ensure_future(block())
        await until_stuck(waiting)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    assert bed.there() == before
    async with bed.block_of(form, {"loss": 5}, None):
        assert None not in bed.both()
    assert bed.there()[:3] == before[:3]
