"""What a change that failed may write to: nothing of somebody else's, and no half of its own left.

Every case drives the change and its rollback together, as an impair does.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import pytest

from otto.link.hostio import LinkCommandFailedError, LinkHostUnreachableError
from otto.link.manage import launch_timer
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import (
    Guard,
    ImpairmentParams,
    LinkImpairer,
    ScopedState,
    Selector,
    Unfinished,
)
from otto.link.protect import ProtectedTraffic
from otto.link.receive import device_commands, make_device
from otto.link.roots import Ownership
from otto.link.site import Site, SiteOwner
from otto.link.sitecore import (
    SiteChange,
    UnfinishedCleanupError,
    clear_site,
    impair_site,
    impair_sites,
    undo_changes,
)
from otto.result import CommandResult, Status

from ._receive_model import Ifb, ReceiveHost
from ._tc_render import GUARDED_ROOT_LINE, ROOT_LINE, KernelHost, filter_show_text
from ._timer_host import install_clock
from .test_roots import _CannotSay

imp = NetEmImpairer()
DEV, IFB = "eth1.100", "ottoifb2"
SITE = Site("test1", DEV)
OWNER = SiteOwner("edge", "edge", "a->b")
D50 = ImpairmentParams(delay_ms=50.0)
D20 = ImpairmentParams(delay_ms=20.0)
NOTHING = ImpairmentParams(delay_ms=0.0)
PORT = Selector(port=5201, proto="tcp")
DNS = Selector(port=53, proto="udp")
SSH = Guard(source_ports=frozenset({22}))
WIDER = Guard(source_ports=frozenset({22}), destination_ports=frozenset({2222}))
TBF = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"
PRIO = "qdisc prio 1: root refcnt 2 bands 3 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"
UNMARKED = "qdisc netem 8001: root refcnt 2 limit 1000 delay 300ms\n"
MARKED = UNMARKED.replace("8001:", "6f74:")
DELETE = f"tc qdisc del dev {DEV} root"
SOMEBODYS = f"test1/{DEV} was not put back as it was: a qdisc otto did not create is there now"


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _protection(guard: Guard | None = SSH) -> ProtectedTraffic:
    return ProtectedTraffic(
        host_id="test1", netdev=DEV, legs=[], guard=guard, refusal=None, management=None
    )


async def _impair(
    host: KernelHost,
    params: ImpairmentParams = D50,
    selector: Selector | None = None,
    *,
    guard: Guard | None = None,
    expire: int | None = None,
    impairer: NetEmImpairer = imp,
    **kw,
) -> None:
    change = SiteChange(host, impairer, SITE, OWNER, selector, _protection(guard), **kw)
    await impair_sites([change], params, expire=expire, launch=launch_timer, made="done")


class _WholeOnly(NetEmImpairer):
    """One whose only read is that of the qdiscs."""

    supports_host_scan = supports_selectors = supports_guard = False


class _OwnFilterRead(NetEmImpairer):
    """One that lists the qdiscs as otto does, and the filters in its own way."""

    supports_host_scan = False

    def scoped_read_commands(self, *, netdev: str) -> list[str]:
        return [super().scoped_read_commands(netdev=netdev)[0], "list-my-filters"]


def _state(host: KernelHost) -> ScopedState:
    return imp.parse_scoped(qdisc_output=host.qdisc, filter_output=filter_show_text(host.filters))


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


async def _interrupted(host: KernelHost, text: str, work, *, then: Callable[[], None]) -> None:
    """Run *work*, and cancel it once the command that holds *text* took effect and *then* ran."""
    task = asyncio.ensure_future(work)

    def interrupt() -> None:
        then()
        task.cancel()

    host.timers.when(text, interrupt, after=True)
    with pytest.raises(asyncio.CancelledError):
        await task


####################
#  Somebody else's root
####################


class TestARootPutThereDuringTheChange:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("before", [None, D20], ids=["nothing before", "impaired before"])
    @pytest.mark.parametrize("how", ["rejected", "lost answer", "interrupted"])
    @pytest.mark.parametrize(
        ("theirs", "ownership"),
        [
            (TBF, Ownership.LINK),
            (PRIO, Ownership.LINK),
            (TBF, Ownership.MARK),
            (UNMARKED, Ownership.MARK),
        ],
        ids=["tbf", "three-band prio", "tbf, by the mark", "unmarked netem, by the mark"],
    )
    async def test_it_survives(
        self, theirs: str, ownership: Ownership, how: str, before: ImpairmentParams | None, caplog
    ) -> None:
        host = KernelHost()
        if before is not None:
            await _impair(host, before)
        host.sudo_commands.clear()

        def put() -> None:
            host.qdisc, host.filters = theirs, []

        write, impair = "tc qdisc replace", _impair(host, ownership=ownership)
        if how == "interrupted":
            await _interrupted(host, write, impair, then=put)
        else:
            host.timers.when(write, put, after=how == "lost answer")
            if how == "lost answer":
                host.timers.lost = write
            else:
                host.fail_on = write
            with pytest.raises((LinkCommandFailedError, RuntimeError)):
                await impair
        assert host.qdisc == theirs
        assert len(host.sudo_commands) == 1, "nothing was sent after it"
        assert _warnings(caplog) == [f"otto link: test1: {SOMEBODYS}"]

    @pytest.mark.asyncio
    async def test_a_root_that_a_reader_of_whole_impairments_does_not_know_survives(self) -> None:
        """It has the kind and the handle of otto's, and nobody read what hangs on it."""
        host = KernelHost()
        impair = _impair(host, impairer=_WholeOnly())
        await _interrupted(
            host, "tc qdisc replace", impair, then=lambda: setattr(host, "qdisc", PRIO)
        )
        assert host.qdisc == PRIO

    @pytest.mark.asyncio
    @pytest.mark.parametrize("own_roots", [NetEmImpairer.own_roots, []], ids=["marked", "no mark"])
    async def test_an_impairer_with_a_reader_of_its_own_works(self, own_roots: list[str]) -> None:
        """It reads whole impairments, in its own words. It changes, restores and clears one."""

        class OwnReader(_WholeOnly):
            def read_command(self, netdev: str) -> str:
                return f"my-netem-show {netdev}"

            def parse_read(self, output: str) -> ImpairmentParams | None:
                return super().parse_read(output.removeprefix("mine: "))

        OwnReader.own_roots = own_roots
        host, read = KernelHost(), KernelHost._read

        def reads(command: str) -> CommandResult:
            if command.startswith("my-netem-show"):
                return host._ok(command, f"mine: {host.qdisc}")
            return read(host, command)

        host._read = reads  # type: ignore[method-assign]
        mine = OwnReader()
        await _impair(host, D20, impairer=mine)
        before = host.qdisc
        await _interrupted(
            host, "netem delay 50ms", _impair(host, D50, impairer=mine), then=lambda: None
        )
        assert host.qdisc == before
        await _impair(host, D50, impairer=mine)
        assert "delay 50ms" in host.qdisc
        await clear_site(SiteChange(host, mine, SITE, OWNER))
        assert host.qdisc == ""

    @pytest.mark.asyncio
    async def test_a_netem_that_came_meanwhile_stays(self, caplog) -> None:
        """A link takes such a root for otto's. That does not make it this change's."""
        host = KernelHost(fail_on="tc qdisc replace")
        host.timers.when("tc qdisc replace", lambda: setattr(host, "qdisc", UNMARKED))
        with pytest.raises(LinkCommandFailedError):
            await _impair(host)
        assert host.qdisc == UNMARKED
        [warning] = _warnings(caplog)
        assert "somebody else has changed the impairment since" in warning

    @pytest.mark.asyncio
    async def test_an_empty_root_from_before_survives_a_failed_first_write(self, caplog) -> None:
        """It has the shape of otto's, and it can be anybody's. It impairs nothing."""
        host = KernelHost(qdisc=ROOT_LINE, broken="netem")
        with pytest.raises(LinkCommandFailedError, match="verify failed"):
            await _impair(host)
        assert host.qdisc == ROOT_LINE
        assert _warnings(caplog) == []

    @pytest.mark.asyncio
    async def test_an_empty_root_that_this_change_made_goes(self) -> None:
        host = KernelHost(broken="netem")
        with pytest.raises(LinkCommandFailedError):
            await _impair(host, selector=PORT)
        assert host.qdisc == ""

    @pytest.mark.asyncio
    async def test_the_first_write_asks_as_well(self) -> None:
        """A tree by the mark with somebody's qdisc under the kernel's own root is not replaced."""
        host = KernelHost(qdisc="qdisc mq 0: root \nqdisc fq 8003: parent :1 limit 10000p\n")
        with pytest.raises(ValueError, match="foreign qdisc otto did not create"):
            await _impair(host, ownership=Ownership.MARK)
        assert host.sudo_commands == []


####################
#  What is left of otto's own
####################


async def _rebuilt(
    host: KernelHost, selector: Selector, *, rejected: str, impairer: NetEmImpairer = imp
) -> None:
    """Clear *selector* by an impair, interrupt it once it is gone, and reject *rejected* after."""
    host.sudo_commands.clear()

    def reject() -> None:
        host.broken = rejected

    undone = _impair(host, NOTHING, selector, impairer=impairer)
    await _interrupted(host, "tc qdisc del", undone, then=reject)


class TestTheCleanUp:
    @pytest.mark.asyncio
    async def test_a_failed_guard_raises_and_deletes_nothing(self) -> None:
        """What to do about it is for the rollback to say, which reads first."""
        host = KernelHost(fail_on="sport 22")
        change = SiteChange(host, imp, SITE, OWNER, None, _protection())
        with pytest.raises(LinkCommandFailedError, match="guard failed"):
            await impair_site(change, D50, expire=None, launch=launch_timer)
        assert DELETE not in host.sudo_commands
        assert host.qdisc == GUARDED_ROOT_LINE

    @pytest.mark.asyncio
    @pytest.mark.parametrize("lost", [False, True], ids=["never had it", "lost it"])
    async def test_a_guard_that_failed_leaves_the_other_port_as_it_was(
        self, lost: bool, caplog
    ) -> None:
        """This change is not about that port. It made nothing worse, and says that it failed."""
        host = KernelHost()
        await _impair(host, selector=PORT, guard=SSH if lost else None, expire=600)
        host.sudo_commands.clear()

        def lose() -> None:
            host.broken = "sport 22"
            host.filters[:] = [f for f in host.filters if "sport 22" not in f]

        if lost:
            host.timers.when("netem", lose, after=True)
        else:
            host.broken = "sport 22"
        with pytest.raises(LinkCommandFailedError):
            await _impair(host, selector=DNS, guard=SSH)
        assert _state(host).selectors == {PORT: (4, D50)}
        assert DELETE not in host.sudo_commands
        [warning] = _warnings(caplog)
        assert "guard failed" in warning
        assert "not impaired any more" not in warning
        assert "may still run" not in warning

    @pytest.mark.asyncio
    async def test_a_restore_stops_when_the_delete_before_it_is_rejected(self, caplog) -> None:
        """Built on what is left, the filters would be there twice, and no repair reads that."""
        host = KernelHost()
        await _impair(host, D20, DNS)
        host.sudo_commands.clear()

        def reject() -> None:
            host.fail_on = DELETE

        await _interrupted(host, "protocol arp", _impair(host, D50, DNS, guard=SSH), then=reject)
        assert host.qdisc == ""
        assert host.sudo_commands[1:] == [DELETE, DELETE], "nothing was built in between"
        [warning] = _warnings(caplog)
        assert "53/udp is not impaired any more" in warning

    @pytest.mark.asyncio
    @pytest.mark.parametrize("left", ["a guard", "an empty root"])
    async def test_a_rollback_to_nothing_is_done_when_nothing_is_there(
        self, left: str, caplog
    ) -> None:
        """Neither impairs anything, and each is still a root that this change put there."""
        host = KernelHost()
        impair, last = (
            (_impair(host, guard=SSH), "sport 22")
            if left == "a guard"
            else (_impair(host, selector=PORT), "tc qdisc replace")
        )

        def reject() -> None:
            host.fail_on = DELETE

        await _interrupted(host, last, impair, then=reject)
        assert host.sudo_commands[-2:] == [DELETE, DELETE]
        assert host.qdisc == ""
        assert _warnings(caplog) == []

    @pytest.mark.asyncio
    async def test_a_root_that_cannot_be_deleted_is_said(self, caplog) -> None:
        """A repair leaves an empty root alone, so no repair is named."""
        host = KernelHost()

        def reject() -> None:
            host.broken = DELETE

        await _interrupted(host, "tc qdisc replace", _impair(host, selector=PORT), then=reject)
        assert host.qdisc == ROOT_LINE
        [warning] = _warnings(caplog)
        assert f"'tc qdisc show dev {DEV}' on test1 shows what is there" in warning
        assert "otto link repair" not in warning

    @pytest.mark.asyncio
    async def test_a_port_is_named_as_gone_only_when_that_was_read(self, caplog) -> None:
        """Beside somebody's filter the tree cannot be read, and the port may be as it was."""
        host = KernelHost()
        await _impair(host, D20, DNS)
        change = SiteChange(host, imp, Site("test1", DEV), OWNER, DNS)
        await impair_site(change, D50, expire=None, launch=launch_timer)

        def add_theirs() -> None:
            host.qdisc = host.qdisc.replace("delay 20ms", "delay 30ms")
            host.filters.append(
                f"tc filter add dev {DEV} parent 1: pref 9 protocol ip u32 "
                "match ip protocol 6 0xff flowid 1:1"
            )

        host.timers.when("netem delay 20ms", add_theirs, after=True)
        await undo_changes([change], RuntimeError("the second site failed"))
        assert "netem 40:" in host.qdisc, "it stays, because it is not all otto's"
        [warning] = _warnings(caplog)
        assert "not impaired any more" not in warning
        assert "53/udp may still be impaired" in warning

    @pytest.mark.asyncio
    async def test_a_guard_alone_is_removed(self) -> None:
        host = KernelHost()
        await _impair(host, D20)
        host.broken = "netem delay"
        with pytest.raises(LinkCommandFailedError):
            await _impair(host, guard=SSH)
        assert host.qdisc == ""

    @pytest.mark.asyncio
    async def test_a_range_that_came_back_narrower_goes_alone(self, caplog) -> None:
        """No timer and no repair line would name that part. The other port is not touched."""
        host = KernelHost()
        ports = Selector(port=5200, end=5202, proto="tcp", side="dst")
        await _impair(host, D20, DNS, expire=600)
        await _impair(host, D50, ports)
        await _rebuilt(host, ports, rejected="dport 5202")
        assert _state(host).selectors == {DNS: (4, D20)}
        assert DELETE not in host.sudo_commands
        [warning] = _warnings(caplog)
        assert "5200:5202/tcp dst is not impaired as before" in warning
        assert "may still run" not in warning

    @pytest.mark.asyncio
    async def test_a_range_that_stopped_at_its_second_filter_goes_alone(self, caplog) -> None:
        """Nothing is sent after a filter that was rejected."""
        host = KernelHost()
        ports = Selector(port=5200, end=5206, proto="tcp", side="dst")
        await _impair(host, D20, DNS, expire=600)
        await _impair(host, D50, ports)
        await _rebuilt(host, ports, rejected="dport 5204")
        assert _state(host).selectors == {DNS: (4, D20)}
        assert DELETE not in host.sudo_commands
        assert not any("dport 5206" in command for command in host.sudo_commands[-3:])
        [warning] = _warnings(caplog)
        assert "5200:5206/tcp dst is not impaired as before" in warning
        assert "may still run" not in warning

    @pytest.mark.asyncio
    async def test_a_half_that_the_impairer_cannot_explain_stays(self, caplog) -> None:
        """Nobody can say that this change left it, so it is said and not removed."""

        class Silent(_CannotSay):
            def parse_unfinished(self, **outputs: Any) -> Unfinished | None:
                return LinkImpairer.parse_unfinished(self, **outputs)

        host, impairer = KernelHost(), Silent()
        ports = Selector(port=5200, end=5206, proto="tcp", side="dst")
        await _impair(host, D50, ports, impairer=impairer)
        await _rebuilt(host, ports, rejected="flowid", impairer=impairer)
        assert "netem 40:" in host.qdisc
        assert "netem" in host.sudo_commands[-2]
        [warning] = _warnings(caplog)
        assert f"'tc qdisc show dev {DEV}' on test1 shows what is there" in warning

    @pytest.mark.asyncio
    async def test_a_part_of_a_range_that_stays_is_named(self, caplog) -> None:
        """5200 and 5201 are still impaired, so the range is not gone."""
        host = KernelHost()
        ports = Selector(port=5200, end=5202, proto="tcp", side="dst")
        await _impair(host, D50, ports)

        def reject() -> None:
            host.broken = "dport 5202"
            host.timers.when("dport 5202", lambda: setattr(host, "fail_on", DELETE), after=True)

        await _interrupted(host, DELETE, _impair(host, NOTHING, ports), then=reject)
        left = Selector(port=5200, end=5201, proto="tcp", side="dst")
        assert list(_state(host).selectors) == [left], "the premise"
        [warning] = _warnings(caplog)
        assert "5200:5202/tcp dst is not impaired as before" in warning
        assert (
            "'otto link repair edge --port 5200:5201 --proto tcp --side dst' (both directions) "
            "clears 5200:5201/tcp dst"
        ) in warning

    @pytest.mark.asyncio
    @pytest.mark.parametrize("impairer", [imp, _WholeOnly(), _OwnFilterRead()])
    async def test_a_root_that_a_cut_off_listing_hides_is_not_replaced(
        self, impairer: NetEmImpairer, caplog
    ) -> None:
        """Somebody put it there meanwhile. Each plain listing shows by itself that it was cut."""
        host, read, cut = KernelHost(), KernelHost._read, [False]
        await _impair(host, D20, impairer=impairer)

        def reads(command: str) -> CommandResult:
            if command == f"tc qdisc show dev {DEV}" and cut[0]:
                cut[0] = False
                return host._ok(command, "Dump was interrupted and may be inconsistent.\n")
            return read(host, command)

        def put() -> None:
            host.qdisc, cut[0] = TBF, True

        host._read = reads  # type: ignore[method-assign]
        change = _impair(host, D50, impairer=impairer)
        await _interrupted(host, "netem delay 50ms", change, then=put)
        assert host.qdisc == TBF
        [warning] = _warnings(caplog)
        assert "otto does not know what is there" in warning

    @pytest.mark.asyncio
    async def test_a_lost_host_is_no_reason_to_clear_other_ports(self, caplog) -> None:
        """53/udp has nothing to do with it. What is there has to be looked at first."""
        host = KernelHost()
        await _impair(host, D20, DNS, expire=600)
        await _impair(host, D20, PORT)

        def go() -> None:
            host.timers.down = True

        host.timers.when("netem delay 50ms", go, after=True)
        with pytest.raises(LinkHostUnreachableError):
            await _impair(host, D50, PORT)
        [warning] = _warnings(caplog)
        assert "otto does not know what is there" in warning
        assert "'otto link list'" in warning
        assert "otto link repair" not in warning, "the port was impaired before too"

    @pytest.mark.asyncio
    async def test_a_read_that_fails_ends_a_rollback_to_nothing(self, caplog) -> None:
        """A listing that was cut off shows no root either. After one, otto writes nothing."""
        host, read, cut = KernelHost(), KernelHost._read, [0]

        def reads(command: str) -> CommandResult:
            if command == f"tc qdisc show dev {DEV}" and cut[0]:
                cut[0] -= 1
                return host._ok(command, "Dump was interrupted and may be inconsistent.\n")
            return read(host, command)

        def reject() -> None:
            host.fail_on = DELETE
            host.timers.when(DELETE, lambda: cut.__setitem__(0, 1), after=True)

        host._read = reads  # type: ignore[method-assign]
        await _interrupted(host, "tc qdisc replace", _impair(host, selector=PORT), then=reject)
        assert host.sudo_commands[-1] == DELETE
        assert host.sudo_commands.count(DELETE) == 1
        [warning] = _warnings(caplog)
        assert "otto does not know what is there now" in warning

    @pytest.mark.asyncio
    @pytest.mark.parametrize("scanned", [True, False], ids=["", "no host scan"])
    async def test_a_clean_up_that_cannot_read_the_filters_writes_nothing(
        self, scanned: bool, caplog
    ) -> None:
        """A tree whose filters are not listed looks like one without any.

        That this shows has nothing to do with whether otto may look at the whole host.
        """

        class Custom(NetEmImpairer):
            supports_host_scan = scanned

        host, read = KernelHost(), KernelHost._read
        await _impair(host, D20, DNS)
        await _impair(host, D50, PORT)

        def unread(command: str) -> CommandResult:
            if not command.startswith("tc filter show"):
                return read(host, command)
            hidden = "|| true" in command
            return CommandResult(
                status=Status.Success if hidden else Status.Failed,
                output="",
                command=command,
                msg="no",
                retcode=int(not hidden),
            )

        host.timers.when("netem", lambda: setattr(host, "_read", unread), after=True)
        before = _state(host)
        host.sudo_commands.clear()
        with pytest.raises(LinkCommandFailedError, match=r"tc filter show .* parent 1:' failed"):
            await impair_sites(
                [SiteChange(host, Custom(), SITE, OWNER, PORT)],
                ImpairmentParams(delay_ms=70.0),
                expire=None,
                launch=launch_timer,
                made="done",
            )
        assert len(host.sudo_commands) == 1, "the change's own write"
        assert set(_state(host).selectors) == set(before.selectors)
        [warning] = _warnings(caplog)
        assert "otto does not know what is there" in warning

    @pytest.mark.asyncio
    async def test_a_guard_that_failed_to_grow_keeps_its_tree(self, caplog) -> None:
        """It was as short before, so all is as it was, and there is nothing to say."""
        host = KernelHost()
        await _impair(host, D20, PORT, guard=SSH)
        before, host.broken = _state(host), "dport 2222"
        host.sudo_commands.clear()
        with pytest.raises(LinkCommandFailedError, match="guard failed"):
            await _impair(host, D50, DNS, guard=WIDER)
        assert _state(host) == before
        assert DELETE not in host.sudo_commands
        assert _warnings(caplog) == []

    @pytest.mark.asyncio
    async def test_an_impairment_that_somebody_cleared_does_not_come_back(self, caplog) -> None:
        """Its own timer is paused, so this change cannot have had it go."""
        host = KernelHost()
        await _impair(host, D20)

        def gone() -> None:
            host.qdisc = ""

        host.fail_on = "delay 50ms"
        host.timers.when("delay 50ms", gone)
        with pytest.raises(LinkCommandFailedError):
            await _impair(host, D50)
        assert host.qdisc == ""
        [warning] = _warnings(caplog)
        assert "somebody else has changed the impairment since" in warning


####################
#  Nothing to clear
####################


class TestAMergeToNothing:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("there", ["", ROOT_LINE], ids=["nothing", "an empty root"])
    async def test_a_merge_to_nothing_sends_nothing(self, there: str) -> None:
        host = KernelHost(qdisc=there)
        await _impair(host, NOTHING)
        assert (host.sudo_commands, host.qdisc) == ([], there)

    @pytest.mark.asyncio
    async def test_a_lone_guard_still_goes(self) -> None:
        host = KernelHost(
            qdisc=GUARDED_ROOT_LINE, filters=imp.guard_filter_commands(netdev=DEV, guard=SSH)
        )
        await _impair(host, NOTHING)
        assert (host.sudo_commands, host.qdisc) == ([DELETE], "")


####################
#  Otto's device
####################


@pytest.mark.asyncio
@pytest.mark.parametrize("ownership", list(Ownership), ids=lambda value: value.name)
@pytest.mark.parametrize("what", ["address", "index"])
async def test_a_device_that_changed_after_the_hook_went_stays(
    what: str, ownership: Ownership, caplog
) -> None:
    """The name alone does not show whose a device is, and otto reads once more in between."""
    host = ReceiveHost(id="test1")
    site = Site("test1", DEV, Way.IN)
    await impair_sites(
        [SiteChange(host, imp, site, OWNER)], D50, expire=None, launch=launch_timer, made="done"
    )
    other = Ifb("02:00:00:00:00:09", index=70) if what == "address" else Ifb(index=70)
    host.timers.when(
        f"tc qdisc del dev {DEV} ingress",
        lambda: host.rx.ifbs.update({IFB: other}),
        after=True,
    )
    outcome = await clear_site(SiteChange(host, imp, site, OWNER, ownership=ownership))
    assert host.rx.ifbs[IFB] is other
    assert outcome.cleared
    assert f"{IFB} is another device now" in outcome.kept
    [warning] = _warnings(caplog)
    assert f"{IFB} is another device now" in warning


INTERRUPTED = "Dump was interrupted and may be inconsistent.\n"
RECEIVES = Site("test1", DEV, Way.IN)


async def _received(
    host: ReceiveHost, selector: Selector | None = None, params: ImpairmentParams = D50
) -> SiteChange:
    """Impair what the interface receives, as the first site of a link whose second one fails."""
    change = SiteChange(host, imp, RECEIVES, OWNER, selector)
    await impair_site(change, params, expire=None, launch=launch_timer)
    return change


def _cut_the_hook_off(host: ReceiveHost) -> None:
    """Make every later listing of the hook's filters say nothing, and exit 0."""
    read = host._read

    def reads(command: str) -> CommandResult:
        if command == f"tc filter show dev {DEV} parent ffff:":
            return host._ok(command, INTERRUPTED)
        return read(command)

    host._read = reads  # type: ignore[method-assign]


class TestWhatAnInterfaceReceives:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("before", [None, D20], ids=["nothing before", "impaired before"])
    async def test_a_listing_that_was_cut_off_never_costs_the_device(
        self, before: ImpairmentParams | None, caplog
    ) -> None:
        """The redirect is still there. Without its device all that is received would be lost."""
        host = ReceiveHost(id="test1")
        if before is not None:
            await _received(host, params=before)
        change = await _received(host)
        delete = f"tc qdisc del dev {IFB} root"
        if before is not None:
            # The restore does not take, and what is left is not what was there.
            host.broken = "netem delay 20ms"
        host.timers.when(delete, lambda: _cut_the_hook_off(host), after=True)
        await undo_changes([change], RuntimeError("the second site failed"))
        assert host.rx.hooks == {DEV: [IFB]}
        assert list(host.rx.ifbs) == [IFB]
        assert delete in host.sudo_commands, "the premise"
        [warning] = _warnings(caplog)
        assert "otto does not know what is there" in warning

    @pytest.mark.asyncio
    @pytest.mark.parametrize("scanned", [True, False], ids=["", "no host scan"])
    async def test_an_ordinary_repair_keeps_the_device_too(self, scanned: bool, caplog) -> None:
        """The impairment is gone, which was read. The rest is an error that says what to do.

        What leads to the device is otto's own read, whatever the impairer supports.
        """

        class Custom(NetEmImpairer):
            supports_host_scan = scanned

        host = ReceiveHost(id="test1")
        await _received(host)
        delete = f"tc qdisc del dev {IFB} root"
        host.timers.when(delete, lambda: _cut_the_hook_off(host), after=True)
        change = SiteChange(host, Custom(), RECEIVES, OWNER)
        with pytest.raises(UnfinishedCleanupError, match="run 'otto link repair edge'") as raised:
            await clear_site(change)
        assert "was not wholly removed" in str(raised.value)
        assert host.rx.hooks == {DEV: [IFB]}
        assert list(host.rx.ifbs) == [IFB]
        assert (change.outcome.cleared, change.removed) == (True, False)
        [warning] = _warnings(caplog)
        assert "run 'otto link repair edge'" in warning

    @pytest.mark.asyncio
    @pytest.mark.parametrize("before", [None, D20], ids=["nothing before", "impaired before"])
    async def test_what_another_otto_installed_meanwhile_stays(
        self, before: ImpairmentParams | None, caplog
    ) -> None:
        """The host rejects the create then. The device looks like otto's and is another call's."""
        host = ReceiveHost(id="test1")
        create = device_commands(IFB)[0]

        def install() -> None:
            host.rx.install(IFB, DEV)
            host.tree(IFB).qdisc = MARKED

        if before is None:
            host.timers.when(create, install)
            change = SiteChange(host, imp, RECEIVES, OWNER)
            with pytest.raises(LinkCommandFailedError):
                await impair_sites([change], D50, expire=None, launch=launch_timer, made="done")
        else:
            await _received(host, params=before)
            change = await _received(host, params=NOTHING)
            host.rx.ifbs.clear()
            host.rx.hooks.clear()
            host.timers.when(create, install)
            await undo_changes([change], RuntimeError("the second site failed"))
        assert host.rx.hooks == {DEV: [IFB]}
        assert list(host.rx.ifbs) == [IFB]
        assert host.tree(IFB).qdisc == MARKED
        assert host.sudo_commands[-1] == create, "nothing was sent after it"
        [warning] = _warnings(caplog)
        assert f"a device {IFB} that this call did not make is there now" in warning

    @pytest.mark.asyncio
    async def test_a_tree_somebody_altered_stays_when_the_device_has_to(self, caplog) -> None:
        """It goes along with otto's device, and with nothing else."""
        host = ReceiveHost(id="test1")
        change = await _received(host)
        host.tree(IFB).qdisc = PRIO
        host.rx.hooks[IFB] = []
        await undo_changes([change], RuntimeError("the second site failed"))
        assert host.tree(IFB).qdisc == PRIO
        assert host.rx.hooks == {DEV: [IFB], IFB: []}
        [warning] = _warnings(caplog)
        assert "a qdisc otto did not create is there now" in warning
        assert "is not impaired any more" not in warning

    @pytest.mark.asyncio
    async def test_the_line_for_a_device_that_stayed_is_the_bare_repair(self, caplog) -> None:
        """The repair of a port leaves a device without a port alone."""
        host = ReceiveHost(id="test1")
        change = await _received(host, PORT)
        host.broken = f"ip link del dev {IFB}"
        await undo_changes([change], RuntimeError("the second site failed"))
        assert list(host.rx.ifbs) == [IFB], "the premise"
        [warning] = _warnings(caplog)
        bare = "run 'otto link repair edge' (both directions), which clears every other port"
        assert bare in warning
        assert "--port" not in warning

    @pytest.mark.asyncio
    async def test_a_link_list_that_hides_the_device_never_costs_it(self, caplog) -> None:
        """It looks as if it had to be made again. The host rejects that, and it is still used."""
        host = ReceiveHost(id="test1")
        await _received(host, params=D20)
        change = await _received(host)
        read, cut = host._read, [True]

        def reads(command: str) -> CommandResult:
            result = read(command)
            if command != "ip -o link show" or not cut[0]:
                return result
            cut[0] = False
            shown = [line for line in result.output.splitlines(True) if IFB not in line]
            return host._ok(command, "".join(shown) + INTERRUPTED)

        host._read = reads  # type: ignore[method-assign]
        host.sudo_commands.clear()
        await undo_changes([change], RuntimeError("the second site failed"))
        assert list(host.rx.ifbs) == [IFB]
        assert host.rx.hooks == {DEV: [IFB]}
        assert host.sudo_commands == [], "nothing is written after a read that failed"
        [warning] = _warnings(caplog)
        assert "otto does not know what is there" in warning

    @pytest.mark.asyncio
    async def test_a_rejected_create_removes_no_device(self) -> None:
        """An ordinary read can hide it as well. Then it is not this call's."""
        host, created = ReceiveHost(id="test1"), set[str]()
        host.rx.install(IFB, DEV)
        host.broken = "ip link add"
        with pytest.raises(LinkCommandFailedError):
            await make_device(host, IFB, created)
        assert list(host.rx.ifbs) == [IFB]
        assert IFB not in created

    @pytest.mark.asyncio
    async def test_a_device_that_was_there_before_is_no_reason_to_clear_all(self, caplog) -> None:
        """Another port uses it. What is there is not known, so it is looked at first."""
        host = ReceiveHost(id="test1")
        await _received(host, DNS)
        change = await _received(host, PORT)
        host.timers.down = True
        await undo_changes([change], RuntimeError("the second site failed"))
        [warning] = _warnings(caplog)
        assert "'otto link list'" in warning
        port = "otto link repair edge --port 5201 --proto tcp"
        assert f"run '{port}' (both directions) if anything of this is left" in warning
        assert "'otto link repair edge'" not in warning

    @pytest.mark.asyncio
    async def test_an_empty_root_from_before_stays_here_too(self, caplog) -> None:
        """The redirect to it works, so everything is as it was."""
        host = ReceiveHost(id="test1")
        host.rx.install(IFB, DEV)
        host.tree(IFB).qdisc = ROOT_LINE
        host.broken = "netem"
        change = SiteChange(host, imp, RECEIVES, OWNER)
        with pytest.raises(LinkCommandFailedError):
            await impair_sites([change], D50, expire=None, launch=launch_timer, made="done")
        assert host.tree(IFB).qdisc == ROOT_LINE
        assert host.rx.hooks == {DEV: [IFB]}
        assert not any(" root" in c and " del " in c for c in host.sudo_commands)
        assert _warnings(caplog) == []
