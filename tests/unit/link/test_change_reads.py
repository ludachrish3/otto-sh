"""Every read of a change: whose tree it takes for otto's, and whether the answer was complete.

A change that asks for complete answers takes one that was cut off for a failed
read, wherever in the change it comes. What a link asks is as it was.
"""

import logging

import pytest

from otto.host.daemon import group_listing
from otto.link.hostio import LinkCommandFailedError, LinkHostUnreachableError
from otto.link.manage import launch_timer
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, ScopedState, Selector
from otto.link.protect import ProtectedTraffic
from otto.link.roots import Ownership, RootKind
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.link.site import Site, SiteOwner
from otto.link.sitecore import (
    ClearOutcome,
    SiteChange,
    UnfinishedCleanupError,
    clear_site,
    impair_site,
    retire_changes,
    undo_changes,
)
from otto.result import CommandResult

from ._receive_model import SECOND_FILTER, ReceiveHost
from ._tc_render import GUARDED_ROOT_LINE, ROOT_LINE
from ._timer_host import install_clock

imp = NetEmImpairer()
DEV, IFB = "eth1.100", "ottoifb2"
OWNER = SiteOwner("edge", "edge", "a->b")
D50 = ImpairmentParams(delay_ms=50.0)
L5 = ImpairmentParams(loss_pct=5.0)
PORT = Selector(port=5201, proto="tcp")
SIBLING = Selector(port=5300, proto="tcp")
MARKED = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
CHILD = "qdisc fq_codel 8002: parent 6f74:1 limit 10240p flows 1024 quantum 1514\n"
FOREIGN = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"
INTERRUPTED = "Dump was interrupted and may be inconsistent.\n"
WAYS = pytest.mark.parametrize("way", list(Way), ids=["sent", "received"])


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _marked(host: ReceiveHost, way: Way, selector: Selector | None = None, **kw) -> SiteChange:
    """A change that goes by otto's mark alone, and asks for complete answers."""
    site = Site("test1", DEV, way)
    return SiteChange(
        host, imp, site, OWNER, selector, ownership=Ownership.MARK, complete=True, **kw
    )


async def _impaired(way: Way, *, expire: int | None = None) -> ReceiveHost:
    host = ReceiveHost(id="test1")
    change = _marked(host, way)
    await impair_site(change, D50, expire=expire, launch=launch_timer)
    await retire_changes([change], made="the change was made")
    host.sudo_commands.clear()
    host.commands.clear()
    return host


def _cut_off(host: ReceiveHost, listing: str, *, late: bool = False) -> None:
    """Make *host*'s next answer to a command that begins with *listing* a part of the real one.

    What there is of it says nothing, or with *late* all that is asked about.
    """
    read, cut = host._read, [False]

    def reads(command: str) -> CommandResult:
        result = read(command)
        if command.startswith(listing) and not cut[0]:
            cut[0] = True
            return host._ok(command, (result.output if late else "") + INTERRUPTED)
        return result

    host._read = reads  # type: ignore[method-assign]


async def _guard_alone() -> ReceiveHost:
    """A host with nothing impaired of what it receives, where a guard and the redirect are left."""
    host = await _impaired(Way.IN)
    tree = host.tree(IFB)
    tree.qdisc = GUARDED_ROOT_LINE
    tree.filters = imp.guard_filter_commands(
        netdev=IFB, guard=Guard(destination_ports=frozenset({22}))
    )
    return host


def _warnings(caplog: pytest.LogCaptureFixture) -> str:
    return "\n".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)


SAID = "(gave no usable answer|could not be read)"


class TestACompleteRead:
    """A listing that was cut off is a failed read, at each boundary of a change."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("way", "listing"),
        [
            (Way.OUT, "ip -o link show dev"),
            (Way.IN, "ip -o link show"),
            (Way.IN, f"tc qdisc show dev {DEV}"),
            (Way.IN, f"tc filter show dev {DEV} parent ffff:"),
        ],
    )
    async def test_before_the_pause(self, way: Way, listing: str) -> None:
        """No timer is paused then."""
        host = await _impaired(way, expire=600)
        host.link_text = ""
        guard = Guard(source_ports=frozenset({22}))
        protection = ProtectedTraffic(
            host_id="test1",
            netdev=DEV,
            legs=[],
            guard=guard,
            refusal=None,
            management=None,
        )
        _cut_off(host, listing)
        with pytest.raises(LinkCommandFailedError, match=SAID):
            await impair_site(
                _marked(host, way, protection=protection), L5, expire=None, launch=launch_timer
            )
        assert IMPAIR_PS_COMMAND not in host.commands
        assert host.sudo_commands == []

    @pytest.mark.asyncio
    @WAYS
    async def test_first(self, way: Way) -> None:
        """The tree is not known then, so nothing is written, and the timer runs on."""
        host = await _impaired(way, expire=600)
        [group] = host.timers.running()
        host.timers.when("kill -STOP", lambda: _cut_off(host, "tc qdisc show"))
        with pytest.raises(LinkCommandFailedError, match=SAID):
            await clear_site(_marked(host, way))
        assert host.sudo_commands == [f"kill -STOP -- -{group}", f"kill -CONT -- -{group}"]

    @pytest.mark.asyncio
    @WAYS
    async def test_verify(self, way: Way) -> None:
        """An empty answer after the delete does not show that the impairment went."""
        host = await _impaired(way)
        device = DEV if way is Way.OUT else IFB
        host.timers.when(f"tc qdisc del dev {device} root", lambda: _cut_off(host, "tc qdisc show"))
        change = _marked(host, way)
        with pytest.raises(LinkCommandFailedError, match=SAID):
            await clear_site(change)
        assert (change.cleared, change.root_removed) == (False, False)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("after", "listing"),
        [
            ("tc qdisc show dev ottoifb2", "ip -o link show"),
            (f"tc qdisc del dev {DEV} ingress", "ip -o link show"),
            (f"tc qdisc del dev {DEV} ingress", f"tc qdisc show dev {DEV}"),
            ("ip link del dev ottoifb2", "ip -o link show"),
        ],
        ids=["the look at all", "the hook", "the qdiscs of the hook", "the device"],
    )
    async def test_teardown(self, after: str, listing: str) -> None:
        """What is received is not impaired any more, and otto does not say that all is gone."""
        host = await _impaired(Way.IN)

        def then() -> None:
            host.timers.when(after, lambda: _cut_off(host, listing), after=True)

        host.timers.when(f"tc qdisc del dev {IFB} root", then)
        change = _marked(host, Way.IN)
        with pytest.raises(UnfinishedCleanupError, match=SAID):
            await clear_site(change)
        assert change.cleared
        assert not change.removed

    @pytest.mark.asyncio
    @WAYS
    async def test_restore(self, way: Way, caplog) -> None:
        host = await _impaired(way)
        host.broken = "netem delay 50ms loss 5%"
        change = _marked(host, way)
        with pytest.raises(LinkCommandFailedError, match="verify failed") as failed:
            await impair_site(change, L5, expire=None, launch=launch_timer)
        host.sudo_commands.clear()
        _cut_off(host, "tc qdisc show")
        await undo_changes([change], failed.value)
        assert host.sudo_commands == [], "nothing is written over what is not known"
        assert "was not put back as it was" in _warnings(caplog)
        assert "gave no usable answer" in _warnings(caplog)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("after", "listing", "left"),
        [
            ("ip link set dev ottotry2 up", "ip -o link show", "ottotry2"),
            ("tc filter add dev ottotry2", "tc filter show dev ottotry2", "ottotry2"),
            ("ip link set dev ottoifb2 up", "ip -o link show", "ottoifb2"),
        ],
        ids=["the trial's device", "the trial's redirect", "the device"],
    )
    async def test_what_an_install_makes(self, after: str, listing: str, left: str) -> None:
        """What was asked for is in the answer, and the host says that it may lack something."""
        host = ReceiveHost(id="test1")
        host.timers.when(after, lambda: _cut_off(host, listing, late=True), after=True)
        change = _marked(host, Way.IN)
        with pytest.raises(LinkCommandFailedError, match=SAID) as failed:
            await impair_site(change, D50, expire=None, launch=launch_timer)
        await undo_changes([change], failed.value)
        assert left not in host.rx.ifbs
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_an_empty_listing_is_none(self) -> None:
        """A kernel lists no qdisc where nobody set one, so no answer is an answer."""
        host = ReceiveHost(id="test1")
        host._root = lambda _dev: ""  # type: ignore[method-assign]
        change = _marked(host, Way.OUT)
        view = await change.view()
        assert (view.tree, view.outputs and view.outputs.root) == (
            ScopedState.clean(),
            RootKind.NONE,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("late", [False, True], ids=["at once", "at its end"])
    @pytest.mark.parametrize(
        ("way", "listing"),
        [
            (Way.OUT, "tc qdisc show"),
            (Way.IN, "ip -o link show"),
            (Way.IN, f"tc qdisc show dev {IFB}"),
            (Way.IN, f"tc qdisc show dev {DEV}"),
            (Way.IN, f"tc filter show dev {DEV} parent ffff:"),
        ],
    )
    async def test_a_links_own_read_fails_too_when_it_says_so_itself(
        self, way: Way, listing: str, late: bool
    ) -> None:
        """Taken for a clean interface, it would cost the impairment its timer."""
        host = await _impaired(way, expire=600)
        [timer] = host.timers.running()
        host.timers.when("kill -STOP", lambda: _cut_off(host, listing, late=late))
        with pytest.raises(LinkCommandFailedError, match="the listing was interrupted"):
            await clear_site(SiteChange(host, imp, Site("test1", DEV, way), OWNER))
        assert host.timers.running() == [timer]
        assert host.sudo_commands == ["kill -STOP -- -9000", "kill -CONT -- -9000"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("complete", [False, True], ids=["as a link", "complete"])
    async def test_a_netem_root_of_that_handle_is_not_asked_for_filters(
        self, complete: bool
    ) -> None:
        """It takes none, and the ``tc`` of BusyBox rejects the question."""
        host = ReceiveHost(id="test1")
        host.qdisc = "qdisc netem 1: root refcnt 2 limit 1000 delay 50ms\n"
        host.failing = ["tc filter show"]
        change = SiteChange(host, imp, Site("test1", DEV), OWNER, complete=complete)
        view = await change.view()
        assert view.tree == ScopedState.whole_link(params=D50, legacy=True)
        assert not [c for c in host.commands if c.startswith("tc filter show")]
        await clear_site(change)
        assert host.qdisc == ""

    @pytest.mark.asyncio
    async def test_an_impairers_own_second_read_is_sent_whatever_the_root(self) -> None:
        class Own(NetEmImpairer):
            def scoped_read_commands(self, *, netdev: str) -> list[str]:
                return [f"tc qdisc show dev {netdev}", f"tc filter show dev {netdev} ingress"]

        host = ReceiveHost(id="test1")
        host.qdisc = "qdisc netem 1: root refcnt 2 limit 1000 delay 50ms\n"
        await SiteChange(host, Own(), Site("test1", DEV), OWNER).view()
        assert f"tc filter show dev {DEV} ingress" in host.commands

    @pytest.mark.asyncio
    async def test_a_link_can_ask_for_a_complete_answer_too(self) -> None:
        """The filter listing a link reads hides its own failure. This one does not."""
        host = await _impaired(Way.OUT)
        port = SiteChange(host, imp, Site("test1", DEV), OWNER, PORT)
        host.qdisc = ""
        await impair_site(port, D50, expire=None, launch=launch_timer)
        asked = SiteChange(host, imp, port.site, OWNER, PORT, complete=True)
        assert (await asked.view()).tree.kind == "scoped"
        _cut_off(host, "tc filter show")
        with pytest.raises(LinkCommandFailedError, match="gave no usable answer"):
            await asked.view()


class TestTheMarkOnOttosOwnDevice:
    @pytest.mark.asyncio
    async def test_a_marked_change_leaves_a_shared_tree_on_ottos_device(self) -> None:
        """A qdisc somebody hung under otto's root would go with it."""
        host = await _impaired(Way.IN)
        host.tree(IFB).qdisc = MARKED + CHILD
        why = f"{IFB} has a qdisc otto did not create"
        assert (await _marked(host, Way.IN).view()).kept == why
        with pytest.raises(ValueError, match="foreign qdisc"):
            await clear_site(_marked(host, Way.IN))
        assert host.sudo_commands == []
        host.rx.hooks.clear()
        assert (await _marked(host, Way.IN).view()).kept == why, "nothing goes through it now"

    @pytest.mark.asyncio
    async def test_a_link_still_takes_it_away(self) -> None:
        host = await _impaired(Way.IN)
        host.tree(IFB).qdisc = MARKED + CHILD
        change = SiteChange(host, imp, Site("test1", DEV, Way.IN), OWNER)
        assert (await change.view()).kept == ""
        assert (await clear_site(change)).cleared
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_what_the_mark_says_is_ottos_does_not_keep_the_device(self) -> None:
        for way_there in ("in use", "detached"):
            host = await _impaired(Way.IN)
            if way_there == "detached":
                host.rx.hooks.clear()
            for qdisc in (
                "",
                MARKED,
                ("qdisc prio 1: root refcnt 2 bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"),
            ):
                host.tree(IFB).qdisc = qdisc
                assert (await _marked(host, Way.IN).view()).kept == "", (way_there, qdisc)

    @pytest.mark.asyncio
    async def test_a_part_of_a_tree_keeps_the_device_until_the_change_began(self) -> None:
        """Before, somebody else may be at work there. After, it can be what this change left."""
        host = await _impaired(Way.IN)
        host.tree(IFB).qdisc = GUARDED_ROOT_LINE
        change = _marked(host, Way.IN)
        view = await change.view()
        assert view.outputs is not None
        assert view.outputs.root is RootKind.PARTS
        assert view.kept == f"{IFB} has a qdisc otto did not create"
        change.touched = True
        assert (await change.view()).kept == ""
        placed = SiteChange(host, imp, change.site, OWNER, touched=True)
        assert (await placed.view()).kept == view.kept, "a link's change goes by the state"


class TestWhatAFailedClearDidCanBeRead:
    """``clear_site`` raises, and the change still says what was done before that."""

    @pytest.mark.asyncio
    async def test_refused_after_a_timer_went(self) -> None:
        host = await _impaired(Way.OUT, expire=600)
        host.qdisc = FOREIGN
        change = _marked(host, Way.OUT)
        with pytest.raises(ValueError, match="foreign qdisc"):
            await clear_site(change)
        assert host.timers.alive() == []
        assert change.outcome == ClearOutcome(cleared=False, timers_cancelled=1)

    @pytest.mark.asyncio
    async def test_a_guard_that_went_with_the_rest_is_a_root_that_was_removed(self) -> None:
        """Nothing was impaired, and what was there is gone, though the device had to stay."""
        host = await _guard_alone()
        host.rx.foreign[DEV] = SECOND_FILTER
        change = SiteChange(host, imp, Site("test1", DEV, Way.IN), OWNER)
        assert await clear_site(change) == ClearOutcome(
            cleared=False,
            timers_cancelled=0,
            kept="its ingress hook holds something otto did not create",
            root_removed=True,
        )
        assert host.tree(IFB).qdisc == ""

    @pytest.mark.asyncio
    async def test_a_hook_that_stays_does_not_hide_that_the_root_went(self) -> None:
        host = await _guard_alone()
        host.timers.when(
            f"tc qdisc del dev {DEV} ingress", lambda: setattr(host, "fail_nth", host.changes + 1)
        )
        change = SiteChange(host, imp, Site("test1", DEV, Way.IN), OWNER)
        with pytest.raises(UnfinishedCleanupError, match="ingress"):
            await clear_site(change)
        assert (change.outcome.cleared, change.outcome.root_removed) == (False, True)

    @pytest.mark.asyncio
    async def test_a_second_delete_that_took_is_a_clear(self) -> None:
        """The first one did nothing. What is received is not impaired when the call ends."""
        host = await _impaired(Way.IN)
        host.rx.foreign[DEV] = SECOND_FILTER
        delete = f"tc qdisc del dev {IFB} root"
        host.timers.when(delete, lambda: setattr(host, "broken", "root"))
        host.timers.when(delete, lambda: setattr(host, "broken", None), after=True)
        change = SiteChange(host, imp, Site("test1", DEV, Way.IN), OWNER)
        with pytest.raises(LinkCommandFailedError, match="impairment still present"):
            await clear_site(change)
        assert host.sudo_commands.count(delete) == 2
        assert (change.outcome.cleared, change.outcome.root_removed) == (True, True)

    @pytest.mark.asyncio
    async def test_a_hook_that_cannot_be_read_does_not_hide_that_the_root_went(self) -> None:
        host = await _guard_alone()
        host.timers.when(
            f"tc qdisc del dev {IFB} root",
            lambda: host.failing.append(f"tc filter show dev {DEV} parent ffff:"),
            after=True,
        )
        change = SiteChange(host, imp, Site("test1", DEV, Way.IN), OWNER)
        with pytest.raises(UnfinishedCleanupError):
            await clear_site(change)
        assert (change.outcome.cleared, change.outcome.root_removed) == (False, True)

    @pytest.mark.asyncio
    async def test_a_second_delete_without_an_answer_is_a_clear_and_no_removal(self) -> None:
        """Nothing is impaired any more. Whether it was otto's delete that did it is not known."""
        host = await _impaired(Way.IN)
        host.rx.foreign[DEV] = SECOND_FILTER
        delete = f"tc qdisc del dev {IFB} root"

        def second() -> None:
            host.broken, host.timers.lost = None, delete

        host.timers.when(delete, lambda: setattr(host, "broken", "root"))
        host.timers.when(delete, second, after=True)
        change = SiteChange(host, imp, Site("test1", DEV, Way.IN), OWNER)
        with pytest.raises(LinkCommandFailedError, match="impairment still present"):
            await clear_site(change)
        assert (change.outcome.cleared, change.outcome.root_removed) == (True, False)

    @pytest.mark.asyncio
    async def test_another_port_that_went_is_not_what_was_asked_for(self) -> None:
        """The root was empty when it was judged, and has a port by the time it is taken down."""
        host = await _impaired(Way.IN)
        tree, listing = host.tree(IFB), f"tc qdisc show dev {IFB}"
        tree.qdisc = ROOT_LINE

        def another() -> None:
            tree.qdisc += "qdisc netem 40: parent 1:4 limit 1000 delay 50ms\n"
            tree.filters = imp.scoped_filter_commands(netdev=IFB, band=4, selector=SIBLING)

        host.timers.when(listing, lambda: host.timers.when(listing, another))
        change = SiteChange(host, imp, Site("test1", DEV, Way.IN), OWNER, PORT)
        assert not (await clear_site(change)).cleared
        assert "netem 40:" in host.tree(IFB).qdisc, "a port nobody asked about stays"

    @pytest.mark.asyncio
    async def test_a_root_that_stays_was_not_removed(self) -> None:
        host = await _guard_alone()
        host.timers.when(f"tc qdisc del dev {IFB} root", lambda: setattr(host, "broken", "root"))
        change = SiteChange(host, imp, Site("test1", DEV, Way.IN), OWNER)
        with pytest.raises(UnfinishedCleanupError):
            await clear_site(change)
        assert not change.outcome.root_removed

    @pytest.mark.asyncio
    async def test_a_port_that_went_is_cleared_though_the_one_beside_it_went_too(self) -> None:
        """The clear did what it was to do. The tree is not what it left there, and that is said."""
        host = ReceiveHost(id="test1")
        for selector, expire in ((PORT, None), (SIBLING, 600)):
            change = _marked(host, Way.OUT, selector)
            await impair_site(change, D50, expire=expire, launch=launch_timer)
        [siblings] = host.timers.running()
        host.timers.when(
            f"tc qdisc del dev {DEV} parent 1:4", lambda: host.timers.fire(siblings), after=True
        )
        change = _marked(host, Way.OUT, PORT)
        with pytest.raises(LinkCommandFailedError, match=r"repair failed on test1/eth1\.100: "):
            await clear_site(change)
        assert host.qdisc == ""
        assert change.outcome == ClearOutcome(cleared=True, timers_cancelled=0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ending", ["killed", "by itself"])
    async def test_a_timer_that_is_seen_gone_later_is_counted(self, ending: str) -> None:
        """The listing after the kill was lost. The next one shows that the timer went.

        One that otto let run on, and that finished its clear, was not discarded.
        """
        host = await _impaired(Way.OUT, expire=600)
        [group] = host.timers.running()
        table = host.timers
        if ending == "killed":
            [shell] = [proc for proc in table.procs if proc.pid == group]
            shell.args += "x"  # nobody can read what it clears
            table.when("kill -KILL", lambda: setattr(table, "lost", group_listing()), after=True)
        else:
            table.when("kill -STOP", lambda: table.fire(group, hold_at="tc qdisc del"))
            table.when("kill -CONT", lambda: setattr(table, "lost", group_listing()), after=True)
        change = _marked(host, Way.OUT)
        with pytest.raises((LinkCommandFailedError, LinkHostUnreachableError)):
            await clear_site(change)
        assert table.lost is None, "the premise"
        assert table.alive() == []
        assert change.outcome.timers_cancelled == int(ending == "killed")

    @pytest.mark.asyncio
    async def test_a_device_stayed_and_a_timer_too(self) -> None:
        """The clear stands, and a timer that may still run is the error."""
        host = await _impaired(Way.IN, expire=600)
        [group] = host.timers.running()
        host.rx.foreign[DEV] = SECOND_FILTER
        host.timers.deaf["KILL"] = {group}
        host.timers.when("kill -KILL", lambda: host.timers._set_stat(group, "S"), after=True)
        change = SiteChange(host, imp, Site("test1", DEV, Way.IN), OWNER)
        with pytest.raises(UnfinishedCleanupError, match=f"pid {group}"):
            await clear_site(change)
        assert change.outcome == ClearOutcome(
            cleared=True,
            timers_cancelled=0,
            kept="its ingress hook holds something otto did not create",
            root_removed=True,
        )
