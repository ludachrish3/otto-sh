"""The per-site core on an interface otto depends on: the guard goes in first and stays.

Every test drives :func:`impair_site`, :func:`clear_site` or :func:`rebuild_tree`
against :class:`KernelHost`, whose tc reads come from a model of the kernel
applying each command in order. The host asserts after every command that no
impaired leaf sits on the tree without every guard entry in front of it.
"""

import re
from dataclasses import replace
from typing import ClassVar

import pytest

from otto.link import check_live
from otto.link._check_rows import RANGE_SELECTOR
from otto.link.hostio import LinkCommandFailedError
from otto.link.manage import launch_timer
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, LinkImpairer, ScopedState, Selector
from otto.link.protect import Leg, LegKind, ProtectedTraffic
from otto.link.site import Site, SiteOwner
from otto.link.sitecore import (
    SiteChange,
    clear_site,
    impair_site,
    impair_sites,
    read_site,
    rebuild_tree,
)
from otto.result import CommandResult, Status

from ._tc_render import KernelHost
from ._timer_host import install_clock, timer_line

DEV = "eth1"
SITE = Site("test1", DEV)
OWNER = SiteOwner("edge", "edge", "a->b")
imp = NetEmImpairer()

SESSION = Leg(
    kind=LegKind.SESSION,
    seen_at="test1",
    peer=None,
    address="10.0.0.1",
    family=4,
    port=22,
    field="source",
)
HOP = Leg(
    kind=LegKind.DIALS_HOST,
    seen_at="test1",
    peer="test9",
    address="10.0.0.9",
    family=4,
    port=2222,
    field="destination",
)
GUARD = Guard(source_ports=frozenset({22}))
WIDER = Guard(source_ports=frozenset({22}), destination_ports=frozenset({2222}))
D50 = ImpairmentParams(delay_ms=50.0)
L5 = ImpairmentParams(loss_pct=5.0)
EMPTY = ImpairmentParams(delay_ms=0.0)


def _protection(guard: Guard | None = GUARD, legs=(SESSION,), refusal=None) -> ProtectedTraffic:
    return ProtectedTraffic(
        host_id="test1",
        netdev=DEV,
        legs=list(legs),
        guard=guard,
        refusal=refusal,
        management=None,
    )


def _guards(guard: Guard = GUARD) -> list[str]:
    return imp.guard_filter_commands(netdev=DEV, guard=guard)


def _host(guard: Guard = GUARD, **kw) -> KernelHost:
    return KernelHost(id="test1", watch=_guards(guard), **kw)


async def never(host: object, sentinel: str, argv: list[str]) -> object:
    raise AssertionError("no timer should launch")


async def _impair(
    host: KernelHost,
    params: ImpairmentParams,
    *,
    protection: ProtectedTraffic | None,
    selector: Selector | None = None,
    impairer: LinkImpairer = imp,
):
    change = SiteChange(host, impairer, SITE, OWNER, selector, protection)
    return await impair_site(change, params, expire=None, launch=never)


async def _state(host: KernelHost) -> ScopedState:
    return await read_site(host, imp, SITE)


class TestGuardedWhole:
    @pytest.mark.asyncio
    async def test_install_sends_root_guards_then_leaf(self) -> None:
        host = _host()
        record = await _impair(host, D50, protection=_protection())
        assert host.sudo_commands == [
            imp.guarded_root_command(netdev=DEV, shape="whole"),
            *_guards(),
            imp.guarded_leaf_command(netdev=DEV, params=D50),
        ]
        assert record.exempt == tuple(GUARD.describe())
        assert await _state(host) == ScopedState.whole_link(params=D50, guard=GUARD)

    @pytest.mark.asyncio
    async def test_guarded_whole_impair_then_change_sends_leaf_only(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection())
        host.sudo_commands.clear()
        await _impair(host, L5, protection=_protection())
        merged = L5.merged_over(base=D50)
        assert host.sudo_commands == [imp.guarded_leaf_command(netdev=DEV, params=merged)]

    @pytest.mark.asyncio
    async def test_a_plain_whole_tree_becomes_guarded_in_one_root_replace(self) -> None:
        host = _host()
        await _impair(host, D50, protection=None)
        host.sudo_commands.clear()
        await _impair(host, L5, protection=_protection())
        assert host.sudo_commands[0] == imp.guarded_root_command(netdev=DEV, shape="whole")
        assert imp.clear_command(DEV) not in host.sudo_commands

    @pytest.mark.asyncio
    async def test_no_protection_keeps_todays_one_replace(self) -> None:
        host = _host()
        await _impair(host, D50, protection=None)
        assert host.sudo_commands == [imp.apply_command(DEV, params=D50)]

    @pytest.mark.asyncio
    async def test_a_merge_to_zero_removes_the_tree_and_its_guard(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection())
        host.sudo_commands.clear()
        await _impair(host, ImpairmentParams(delay_ms=0.0), protection=_protection())
        assert host.sudo_commands == [imp.clear_command(DEV)]
        assert host.qdisc == ""
        assert host.filters == []


class TestGuardGrows:
    """A guard only grows on a live tree, and the report prints the guard read back."""

    @pytest.mark.asyncio
    async def test_a_new_leg_adds_its_port_and_keeps_the_old_one(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection())
        host.sudo_commands.clear()
        record = await _impair(host, L5, protection=_protection(WIDER, legs=(SESSION, HOP)))
        new_port = [c for c in _guards(WIDER) if c not in _guards()]
        assert host.sudo_commands[: len(new_port)] == new_port
        assert not any("filter del" in c or " root" in c for c in host.sudo_commands)
        assert record.exempt == tuple(WIDER.describe())

    @pytest.mark.asyncio
    async def test_a_leg_that_went_away_leaves_its_port_exempt(self) -> None:
        host = _host(WIDER)
        await _impair(host, D50, protection=_protection(WIDER, legs=(SESSION, HOP)))
        host.sudo_commands.clear()
        record = await _impair(host, L5, protection=_protection(GUARD))
        assert host.sudo_commands == [
            imp.guarded_leaf_command(netdev=DEV, params=L5.merged_over(base=D50))
        ]
        # The report reads the tree: the stale port is still exempt, and says so.
        assert record.exempt == tuple(WIDER.describe())
        assert (await _state(host)).guard == WIDER

    @pytest.mark.asyncio
    async def test_a_plain_scoped_tree_gets_the_full_guard_in_front(self) -> None:
        host = _host()
        host.watch = []  # a plain scoped tree is unguarded by design
        await _impair(host, D50, protection=None, selector=Selector(port=5201, proto="tcp"))
        # The tree was impaired without a guard already; the guards go in
        # before anything else is sent.
        host.sudo_commands.clear()
        await _impair(host, L5, protection=_protection(), selector=Selector(port=53, proto="udp"))
        assert host.sudo_commands[: len(_guards())] == _guards()
        assert (await _state(host)).guard == GUARD


class TestScopedGuard:
    S = Selector(port=5201, proto="tcp")
    U = Selector(port=53, proto="udp")

    async def _two(self) -> KernelHost:
        host = _host()
        await _impair(host, D50, protection=_protection(), selector=self.S)
        await _impair(host, L5, protection=_protection(), selector=self.U)
        return host

    @pytest.mark.asyncio
    async def test_install_sends_root_guards_then_the_selector(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection(), selector=self.S)
        assert host.sudo_commands[: 1 + len(_guards())] == [
            imp.scoped_root_command(netdev=DEV),
            *_guards(),
        ]
        assert await _state(host) == ScopedState.from_selectors(
            selectors={self.S: (4, D50)}, guard=GUARD
        )

    @pytest.mark.asyncio
    async def test_repairing_one_of_two_selectors_keeps_the_guard(self) -> None:
        host = await self._two()
        outcome = await clear_site(SiteChange(host, imp, SITE, OWNER, self.S))
        assert outcome.cleared is True
        state = await _state(host)
        assert state == ScopedState.from_selectors(selectors={self.U: (5, L5)}, guard=GUARD)
        assert all(command in host.filters for command in _guards())

    @pytest.mark.asyncio
    async def test_a_merge_to_zero_of_one_selector_keeps_the_sibling_guarded(self) -> None:
        host = await self._two()
        host.sudo_commands.clear()
        record = await _impair(host, EMPTY, protection=_protection(), selector=self.S)
        assert record.params.is_empty()
        assert not any("filter add" in c and "pref 1 " in c for c in host.sudo_commands)
        state = await _state(host)
        assert state == ScopedState.from_selectors(selectors={self.U: (5, L5)}, guard=GUARD)

    @pytest.mark.asyncio
    async def test_the_last_selector_takes_the_guard_with_the_tree(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection(), selector=self.S)
        await clear_site(SiteChange(host, imp, SITE, OWNER, self.S))
        assert host.qdisc == ""
        assert host.filters == []

    @pytest.mark.asyncio
    async def test_a_bare_clear_deletes_a_root_a_cancelled_timer_left(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection(), selector=self.S)
        # The timer removes the selector's filters and leaf, then is cancelled
        # before its root delete.
        for command in imp.scoped_clear_selector_commands(netdev=DEV, band=4, selector=self.S):
            await host.run(command, sudo=True)
        assert await _state(host) == ScopedState.clean(guard=GUARD)
        host.sudo_commands.clear()
        outcome = await clear_site(SiteChange(host, imp, SITE, OWNER))
        assert outcome.cleared is False, "no impairment was there, only its empty root"
        assert host.sudo_commands == [imp.clear_command(DEV)]
        state = await _state(host)
        assert state == ScopedState.clean()
        assert state.guard is None
        host.sudo_commands.clear()
        await clear_site(SiteChange(host, imp, SITE, OWNER))
        assert host.sudo_commands == []

    @pytest.mark.asyncio
    async def test_the_live_check_charges_at_least_what_this_sends(self, monkeypatch) -> None:
        """The check's longest run counts the guarded path, its timer included."""
        install_clock(monkeypatch)
        host = _host(WIDER)
        protection = _protection(WIDER, legs=(SESSION, HOP))
        change = SiteChange(host, imp, SITE, OWNER, RANGE_SELECTOR, protection)
        await impair_site(change, D50, expire=60, launch=launch_timer)
        built = len([c for c in host.sudo_commands if c.startswith("tc ")])
        assert built <= check_live._apply_commands()
        assert len(host.commands) - built <= check_live._IMPAIR_COMMANDS
        host.commands.clear()
        await clear_site(SiteChange(host, imp, SITE, OWNER, RANGE_SELECTOR))
        assert len(host.commands) <= check_live._REPAIR_COMMANDS

    @pytest.mark.asyncio
    async def test_a_selector_on_the_client_port_cannot_capture_guarded_traffic(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection(), selector=Selector(port=51234))
        # otto's session reply: source port 22 to the client's ephemeral port.
        assert _classify(host.filters, proto=6, sport=22, dport=51234) == 1
        # Other traffic to that port is still impaired.
        assert _classify(host.filters, proto=6, sport=8080, dport=51234) == 4


class TestRefusals:
    @pytest.mark.asyncio
    async def test_protection_refusal_raised_before_any_mutation(self) -> None:
        host = _host()
        text = "refusing to impair 'eth1' on 'test1': it is an IPv6 session"
        change = SiteChange(host, imp, SITE, OWNER, None, _protection(None, refusal=text))
        with pytest.raises(ValueError, match=re.escape(text)):
            await impair_site(change, D50, expire=None, launch=never)
        assert change == SiteChange(host, imp, SITE, OWNER, None, change.protection)
        assert host.sudo_commands == []
        assert host.commands == []

    @pytest.mark.asyncio
    async def test_a_selector_naming_a_protected_port_is_refused(self) -> None:
        host = _host()
        with pytest.raises(ValueError, match="refusing to impair port") as caught:
            await _impair(host, D50, protection=_protection(), selector=Selector(port=20, end=30))
        assert str(caught.value) == (
            "refusing to impair port 20:30 on 'test1'/'eth1': TCP port 22 carries "
            "otto's session (TCP port 22) and is kept unimpaired"
        )
        assert host.sudo_commands == []

    @pytest.mark.asyncio
    async def test_a_udp_selector_on_the_port_is_not_refused(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection(), selector=Selector(port=22, proto="udp"))
        assert (await _state(host)).kind == "scoped"

    @pytest.mark.asyncio
    async def test_a_refused_impair_leaves_a_running_timer_running(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection())
        host.timers.seed(timer_line(4242, "edge", DEV))
        host.sudo_commands.clear()
        with pytest.raises(ValueError, match="carries"):
            await _impair(host, L5, protection=_protection(), selector=Selector(port=22))
        host.qlen = 0
        with pytest.raises(ValueError, match="queue length is 0"):
            await _impair(host, L5, protection=_protection())
        with pytest.raises(ValueError, match="IPv6"):
            await _impair(host, L5, protection=_protection(None, refusal="an IPv6 session"))
        assert host.sudo_commands == []
        assert host.timers.running() == [4242]

    @pytest.mark.asyncio
    async def test_queue_length_zero_refused_for_guarded_only(self) -> None:
        host = _host(qlen=0)
        with pytest.raises(ValueError, match="queue length") as caught:
            await _impair(host, D50, protection=_protection())
        assert str(caught.value) == (
            "refusing to impair 'eth1' on 'test1': its transmit queue length is 0, "
            "and a guarded tree's bands are sized from it"
        )
        assert host.sudo_commands == []
        # No guard needed: a plain tree on the same device proceeds.
        await _impair(host, D50, protection=_protection(None, legs=()))
        assert host.sudo_commands == [imp.apply_command(DEV, params=D50)]

    @pytest.mark.asyncio
    async def test_impairer_without_guard_is_refused(self) -> None:
        host = _host()
        with pytest.raises(ValueError, match="cannot build a guard") as caught:
            await _impair(host, D50, protection=_protection(), impairer=_Plain())
        assert str(caught.value) == (
            "refusing to impair 'eth1' on 'test1': it carries otto's session (TCP port 22), "
            "and the host's impairer 'netem' cannot build a guard"
        )
        assert host.sudo_commands == []

    @pytest.mark.asyncio
    async def test_impairer_without_guard_is_unchanged_elsewhere(self) -> None:
        host = _host()
        await _impair(host, D50, protection=_protection(None, legs=()), impairer=_Plain())
        assert host.sudo_commands == [imp.apply_command(DEV, params=D50)]


class _Plain(LinkImpairer):
    """A registered impairer of today: whole-link only, no selectors, no guard."""

    host_families: ClassVar[frozenset[str]] = frozenset({"unix"})

    def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str:
        return imp.apply_command(netdev, params=params)

    def read_command(self, netdev: str) -> str:
        return imp.read_command(netdev)

    def clear_command(self, netdev: str) -> str:
        return imp.clear_command(netdev)

    def parse_read(self, output: str) -> ImpairmentParams | None:
        return imp.parse_read(output)


async def _impair_or_undo(
    host: KernelHost, params: ImpairmentParams, selector: Selector | None = None
) -> None:
    change = SiteChange(host, imp, SITE, OWNER, selector, _protection())
    await impair_sites([change], params, expire=None, launch=never, made="done")


class Elevating(KernelHost):
    """Its results name the line that was typed, as those of a login that is not root do."""

    unread = False
    """Whether every read fails once a command was rejected."""

    def _change(self, cmd: str) -> CommandResult:
        done = super()._change(cmd)
        self.rejected = getattr(self, "rejected", False) or not done.is_ok
        return replace(done, command=f"SUDO_PROMPT='x' sudo -S {cmd}")

    def _read(self, cmd: str) -> CommandResult:
        if self.unread and getattr(self, "rejected", False) and cmd.startswith("tc"):
            return CommandResult(status=Status.Failed, output="no", command=cmd, retcode=1)
        return super()._read(cmd)


@pytest.mark.parametrize("unread", [False, True])
@pytest.mark.asyncio
async def test_a_failed_change_names_the_first_command_that_was_rejected(unread: bool) -> None:
    """Whatever the read after it said, and as otto wrote the command."""
    web = Selector(port=80, proto="tcp")
    rejected = imp.scoped_filter_commands(netdev=DEV, band=4, selector=web)[0]
    host = Elevating(id="test1", fail_on=rejected)
    host.unread = unread
    with pytest.raises(LinkCommandFailedError) as failed:
        await _impair(host, D50, protection=None, selector=web)
    said = str(failed.value)
    assert (
        "' failed on 'test1': no; " if unread else f"post-apply verify failed on test1/{DEV}: "
    ) in said
    assert said.endswith(f"; '{rejected}' did not succeed: scripted")


@pytest.mark.parametrize("unread", [False, True])
@pytest.mark.asyncio
async def test_a_failed_clear_names_the_command_that_was_rejected(unread: bool) -> None:
    host = Elevating(id="test1")
    await _impair(host, D50, protection=None)
    host.fail_on, host.unread = imp.clear_command(DEV), unread
    with pytest.raises(LinkCommandFailedError) as failed:
        await clear_site(SiteChange(host, imp, SITE, OWNER))
    assert f"; '{imp.clear_command(DEV)}' did not succeed: scripted" in str(failed.value)
    assert "sudo" not in str(failed.value).partition("did not succeed")[0]


class TestGuardPhaseFailure:
    """A guard that did not go in stops the impairment, and what this call made goes.

    Each drives the change and its rollback together, as an impair of a link does.
    """

    @pytest.mark.parametrize("index", range(1 + len(_guards())))
    @pytest.mark.asyncio
    async def test_a_failed_guard_command_sends_no_leaf(self, index: int) -> None:
        phase = [imp.guarded_root_command(netdev=DEV, shape="whole"), *_guards()]
        host = _host(fail_on=phase[index])
        with pytest.raises(LinkCommandFailedError, match="guard failed"):
            await _impair_or_undo(host, D50)
        assert not any("netem" in c for c in host.sudo_commands)
        assert host.sudo_commands[: index + 1] == phase[: index + 1]
        if index == 0:
            # The root never went in: there is nothing of this call's to delete.
            assert host.sudo_commands == phase[:1]
        else:
            assert host.sudo_commands[-1] == imp.clear_command(DEV)
            assert host.qdisc == ""

    @pytest.mark.asyncio
    async def test_the_failed_guard_command_is_named_as_otto_wrote_it(self) -> None:
        rejected = _guards()[1]
        host = Elevating(id="test1", watch=_guards(), fail_on=rejected)
        with pytest.raises(LinkCommandFailedError) as failed:
            await _impair(host, D50, protection=_protection())
        assert str(failed.value) == (
            f"guard failed on test1/{DEV}: {rejected!r} did not succeed: scripted"
        )

    @pytest.mark.asyncio
    async def test_a_failed_guard_on_a_live_scoped_tree_puts_the_tree_back(self) -> None:
        """Half a guard reads as a foreign tree. What was there comes back behind a whole one."""
        host = _host()
        host.watch = []  # a plain scoped tree is unguarded by design
        await _impair(host, D50, protection=None, selector=Selector(port=5201, proto="tcp"))
        host.sudo_commands.clear()
        host.fail_on = _guards()[3]
        with pytest.raises(LinkCommandFailedError, match="guard failed"):
            await _impair_or_undo(host, L5, Selector(port=53, proto="udp"))
        assert not any("loss" in c for c in host.sudo_commands)
        restored = await _state(host)
        assert restored.guard == GUARD
        assert restored.selectors == {Selector(port=5201, proto="tcp"): (4, D50)}

    @pytest.mark.asyncio
    async def test_a_guard_read_back_that_differs_clears_and_raises(self) -> None:
        host = _host()
        host.watch = []
        original = host.exec

        async def drop_a_guard(cmd: str, timeout: float | None = None, **kw: object):
            if cmd.startswith("tc filter show") and host.filters:
                host.filters.pop()
            return await original(cmd, timeout, **kw)

        host.exec = drop_a_guard  # type: ignore[method-assign]
        with pytest.raises(LinkCommandFailedError, match="guard read back"):
            await _impair_or_undo(host, D50)
        assert not any("netem" in c for c in host.sudo_commands)
        assert host.sudo_commands[-1] == imp.clear_command(DEV)


async def _restore(host, state: ScopedState) -> None:
    change = SiteChange(host, imp, SITE, OWNER)
    await rebuild_tree(change, SITE.netdev, state, await read_site(host, imp, SITE))


class TestRestore:
    @pytest.mark.asyncio
    async def test_restore_rebuilds_guard_before_leaf(self) -> None:
        host = _host()
        state = ScopedState.whole_link(params=D50, guard=GUARD)
        await _restore(host, state)
        assert host.sudo_commands == [
            imp.guarded_root_command(netdev=DEV, shape="whole"),
            *_guards(),
            imp.guarded_leaf_command(netdev=DEV, params=D50),
        ]

    @pytest.mark.asyncio
    async def test_restore_never_narrows_the_live_guard(self) -> None:
        host = _host(WIDER)
        await _impair(host, L5, protection=_protection(WIDER, legs=(SESSION, HOP)))
        host.sudo_commands.clear()
        await _restore(host, ScopedState.whole_link(params=D50, guard=GUARD))
        assert host.sudo_commands == [imp.guarded_leaf_command(netdev=DEV, params=D50)]
        assert (await _state(host)).guard == WIDER

    @pytest.mark.asyncio
    async def test_restore_to_clean_deletes_the_guarded_root(self) -> None:
        host = _host()
        await _impair(host, L5, protection=_protection())
        host.sudo_commands.clear()
        await _restore(host, ScopedState.clean())
        assert host.sudo_commands == [imp.clear_command(DEV)]


_CLAUSE = re.compile(r"match ip (\w+) (\d+) (0x[0-9a-f]+)")


def _classify(filters: list[str], *, proto: int, sport: int, dport: int) -> int | None:
    """Return the band the kernel's u32 walk gives an IPv4 packet: lowest pref first."""
    fields = {"protocol": proto, "sport": sport, "dport": dport, "ihl": 5, "icmp_type": -1}
    ordered = sorted(filters, key=lambda f: int(f.split(" pref ")[1].split()[0]))
    for command in ordered:
        if " protocol ip " not in command:
            continue
        clauses = _CLAUSE.findall(command)
        if all(fields[name] & int(mask, 16) == int(value) for name, value, mask in clauses):
            return int(command.rsplit("flowid 1:", 1)[1], 16)
    return None
