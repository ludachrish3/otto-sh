"""Impair, clear and put back what an interface receives, one site at a time.

The host is ``_receive_model``'s: a kernel model with a tree on what each
interface sends, a tree on each ``ifb`` device, and the redirects between them.
Its expire timers run their real scripts on the same model.
"""

import asyncio
import contextlib
import dataclasses
import itertools
import re
from typing import Any, ClassVar

import pytest

from otto import invocation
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
)
from otto.link.protect import ProtectedTraffic
from otto.link.receive import (
    OwnDevice,
    device_commands,
    device_removal_command,
    hook_removal_command,
    own_devices,
    read_links,
    redirect_commands,
)
from otto.link.site import Site, SiteOwner, SiteRecord
from otto.link.sitecore import (
    ClearOutcome,
    SiteChange,
    UnfinishedCleanupError,
    clear_site,
    discard_unused,
    impair_site,
    retire_changes,
    undo_changes,
    view_site,
)
from otto.result import CommandResult

from ._link_shared import SendsOnly, _warnings
from ._receive_model import (
    BPF,
    LEGACY_FW,
    LEGACY_ROUTE,
    ROUTE,
    SECOND_FILTER,
    ReceiveHost,
    cuts,
    redirect_text,
    trial_commands,
)
from ._tc_render import ROOT_LINE, filter_show_text, tree_state
from ._timer_host import install_clock
from .test_roots import LEAF_4, _CannotSay

imp = NetEmImpairer()
DEV = "eth1.100"
IFB = "ottoifb2"
TRIAL_DEVICE = "ottotry2"
SITE = Site("test1", DEV, Way.IN)
SENDS = Site("test1", DEV)
OWNER = SiteOwner("edge", "edge", "b->a")
D50 = ImpairmentParams(delay_ms=50.0)
L5 = ImpairmentParams(loss_pct=5.0)
BOTH = L5.merged_over(base=D50)
LOST = ImpairmentParams(loss_pct=100.0)
MIRROR = redirect_text(IFB).replace("Redirect", "Mirror")
NOTHING = ImpairmentParams(delay_ms=0.0)
PORT = Selector(port=5201, proto="tcp")
SIBLING = Selector(port=53, proto="udp")
FOREIGN_TREE = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"
SCOPES = pytest.mark.parametrize("selector", [None, PORT], ids=["whole", "port"])
TRIAL = len(trial_commands(TRIAL_DEVICE))
"""How many privileged commands come before the ones of the change itself."""


def _answer(host: ReceiveHost, asked: str, said: str) -> None:
    """Have *host* answer *said* to the one command *asked*."""
    read = host._read
    host._read = lambda cmd: host._ok(cmd, said) if cmd == asked else read(cmd)  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _host(**kw) -> ReceiveHost:
    return ReceiveHost(id="test1", **kw)


async def _impair(
    host: ReceiveHost,
    params: ImpairmentParams = D50,
    selector: Selector | None = None,
    *,
    site: Site = SITE,
    expire: int | None = None,
    protection: ProtectedTraffic | None = None,
    impairer: LinkImpairer = imp,
) -> SiteRecord:
    """Do for one site what ``impair_link`` does for all of a link's."""
    change = SiteChange(host, impairer, site, OWNER, selector, protection)
    try:
        record = await impair_site(change, params, expire=expire, launch=launch_timer)
    except BaseException as exc:
        await undo_changes([change], exc)
        raise
    await retire_changes([change], made="the change was made")
    return record


async def _clear(
    host: ReceiveHost, selector: Selector | None = None, *, site: Site = SITE
) -> ClearOutcome:
    return await clear_site(SiteChange(host, imp, site, OWNER, selector))


def _state(host: ReceiveHost, device: str = IFB) -> ScopedState:
    return tree_state(host.tree(device))


def _own(host: ReceiveHost, selector: Selector | None) -> ImpairmentParams | None:
    state = _state(host)
    if selector is None:
        return state.whole
    entry = state.selectors.get(selector)
    return None if entry is None else entry[1]


def _everything(host: ReceiveHost) -> object:
    """What is on the host, to compare a moment with another."""
    ifbs = {name: (ifb.address, ifb.up) for name, ifb in host.rx.ifbs.items()}
    trees = {name: (t.qdisc, sorted(t.filters)) for name, t in host.trees.items() if t.qdisc}
    return ifbs, {k: list(v) for k, v in host.rx.hooks.items()}, trees, host.timers.running()


async def _impaired(selector: Selector | None = None, *, expire: int | None = 600) -> ReceiveHost:
    """Return a host whose received traffic otto impairs, with its log of commands empty."""
    host = _host()
    await _impair(host, selector=selector, expire=expire)
    host.sudo_commands.clear()
    host.changes = 0
    host.timers.count = 0
    return host


class TestInstall:
    @pytest.mark.asyncio
    async def test_the_tree_is_on_the_device_before_anything_is_redirected(self) -> None:
        host = _host()
        record = await _impair(host)
        assert record == SiteRecord("test1", DEV, Way.IN, D50)
        assert host.sudo_commands == [
            *trial_commands(TRIAL_DEVICE),
            *device_commands(IFB),
            "tc qdisc replace dev ottoifb2 root handle 6f74: netem delay 50ms",
            *redirect_commands(DEV, IFB),
        ]
        assert _state(host) == ScopedState.whole_link(params=D50)
        assert host.rx.hooks == {DEV: [IFB]}
        assert host.qdisc == "", "what it sends is not impaired"

    @pytest.mark.asyncio
    async def test_a_port(self) -> None:
        host = _host()
        await _impair(host, selector=PORT)
        assert host.sudo_commands[TRIAL : TRIAL + 2] == device_commands(IFB)
        assert host.sudo_commands[-2:] == redirect_commands(DEV, IFB)
        assert _state(host).selectors == {PORT: (4, D50)}

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_second_impair_merges_and_sends_no_redirect(self, selector) -> None:
        host = await _impaired(selector)
        await _impair(host, L5, selector)
        assert _own(host, selector) == BOTH
        assert not [c for c in host.sudo_commands if DEV in c]
        assert not [c for c in host.sudo_commands if c.startswith("ip link")], "nor is it tried out"

    @pytest.mark.asyncio
    async def test_the_guard_is_in_place_before_anything_is_redirected(self) -> None:
        """What comes to a login's port arrives with it as the destination."""
        host = _host()
        guard = Guard(source_ports=frozenset({22})).received()
        assert guard == Guard(destination_ports=frozenset({22}))
        record = await _impair(host, protection=_protection(guard))
        assert host.sudo_commands[TRIAL + 2 : -2] == [
            imp.guarded_root_command(netdev=IFB, shape="whole"),
            *imp.guard_filter_commands(netdev=IFB, guard=guard),
            imp.guarded_leaf_command(netdev=IFB, params=D50),
        ]
        assert record.exempt == tuple(guard.describe())

    @pytest.mark.asyncio
    async def test_what_a_killed_install_left_for_the_interface_is_replaced(self) -> None:
        """Another interface's device, and one without an interface, are not this change's."""
        host = _host()
        for device in (IFB, "ottoifb77"):
            host.rx.add(device)
        await _impair(host)
        assert list(host.rx.ifbs) == ["ottoifb77", IFB]
        assert host.rx.hooks == {DEV: [IFB]}

    @pytest.mark.asyncio
    async def test_a_device_whose_address_the_host_changed_fails_and_goes(self) -> None:
        """Without its address otto would not know it again."""
        host = _host()
        host.timers.when(
            f"ip link set dev {IFB} up",
            lambda: setattr(host.rx.ifbs[IFB], "address", "52:54:00:00:00:01"),
            after=True,
        )
        with pytest.raises(LinkCommandFailedError, match="is not there as otto made it"):
            await _impair(host)
        assert host.rx.clean


def _protection(guard: Guard) -> ProtectedTraffic:
    return ProtectedTraffic(
        host_id="test1",
        netdev=DEV,
        legs=[],
        guard=guard,
        refusal=None,
        management=None,
        way=Way.IN,
    )


class TestRefusals:
    """Each comes before anything changes, so there is nothing to put back."""

    @staticmethod
    async def _refused(host: ReceiveHost, **kw: Any) -> str:
        with pytest.raises(ValueError, match=r"refus") as refused:
            await _impair(host, **kw)
        assert host.sudo_commands == []
        return str(refused.value)

    @pytest.mark.asyncio
    async def test_somebody_elses_hook(self) -> None:
        host = _host()
        host.rx.hooks[DEV] = []
        host.rx.foreign[DEV] = SECOND_FILTER
        theirs = (
            "test1/eth1.100 has an ingress hook otto did not create — refusing to modify it; "
            "what test1 sends on eth1.100 can still be impaired with --from test1"
        )
        assert await self._refused(host) == theirs
        removes = "'sudo tc qdisc del dev eth1.100 ingress' on test1 removes it"
        host.rx.foreign.clear()
        assert await self._refused(host) == (
            f"{theirs}. It is empty, so an otto that was killed may have left it: {removes}"
        )
        host.rx.hooks[DEV] = ["*"]
        assert (await self._refused(host)).endswith(
            f". Its redirect points at a device that is gone, so it drops what eth1.100 "
            f"receives: {removes}"
        )
        await _impair(host, site=SENDS)

    @pytest.mark.asyncio
    async def test_somebody_elses_device_with_ottos_name(self) -> None:
        host = _host()
        host.rx.add(IFB)
        host.rx.ifbs[IFB].address = "52:54:00:00:00:01"
        with pytest.raises(ValueError, match=f"has a device {IFB} otto did not create"):
            await _impair(host)
        assert host.sudo_commands == []
        assert not (await _clear(host)).cleared
        assert list(host.rx.ifbs) == [IFB]

    @pytest.mark.asyncio
    async def test_a_tree_its_impairer_does_not_know_is_somebody_elses(self) -> None:
        """A repair clears nothing it cannot read, and says so."""
        host = await _impaired(expire=None)
        before = _everything(host)
        with pytest.raises(ValueError, match="test1/ottoifb2 has a foreign qdisc"):
            await clear_site(SiteChange(host, SendsOnly(), SITE, OWNER))
        assert _everything(host) == before

    @pytest.mark.asyncio
    async def test_a_device_somebody_set_down(self) -> None:
        host = await _impaired()
        host.rx.ifbs[IFB].up = False
        said = await self._refused(host)
        assert "ottoifb2 is down" in said
        assert "repair the link first" in said
        assert (await _clear(host)).cleared
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_a_device_in_use_with_no_queue(self) -> None:
        host = await _impaired()
        host.rx.ifbs[IFB].qlen = 0
        assert (await self._refused(host)).endswith("its transmit queue length is 0")
        guard = _protection(Guard(destination_ports=frozenset({22})))
        assert "guarded tree's bands" in await self._refused(host, protection=guard)

    @pytest.mark.asyncio
    async def test_an_impairer_that_only_sends(self) -> None:
        host = _host()
        assert await self._refused(host, impairer=SendsOnly()) == (
            "refusing to impair what 'test1' receives on 'eth1.100': the host's impairer 'netem' "
            "can only impair what it sends; impair only that with --from test1"
        )
        assert host.commands == []

    @pytest.mark.asyncio
    async def test_somebody_elses_tree_on_the_device(self) -> None:
        host = await _impaired(expire=None)
        host.tree(IFB).qdisc = FOREIGN_TREE
        for verb in (_impair, _clear):
            with pytest.raises(ValueError, match="test1/ottoifb2 has a foreign qdisc"):
                await verb(host)
        assert host.tree(IFB).qdisc == FOREIGN_TREE
        assert host.rx.hooks == {DEV: [IFB]}


class TestAFailedChange:
    @SCOPES
    @pytest.mark.asyncio
    async def test_a_rejected_command_leaves_nothing_this_call_made(self, selector) -> None:
        whole = _host()
        await _impair(whole, selector=selector, expire=30)
        commands = list(whole.sudo_commands)
        for nth in range(1, len(commands) + 1):
            if nth == TRIAL:
                continue  # the removal of the trial's own device
            host = _host(fail_nth=nth)
            with pytest.raises((ValueError, LinkCommandFailedError)):
                await _impair(host, selector=selector, expire=30)
            assert host.rx.clean, commands[nth - 1]
            assert host.timers.alive() == []

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_rejected_command_leaves_what_was_there(self, selector) -> None:
        for nth in itertools.count(1):
            host = await _impaired(selector)
            before = _everything(host)
            host.fail_nth = nth
            try:
                await _impair(host, L5, selector, expire=30)
            except (ValueError, LinkCommandFailedError):
                pass
            else:
                break  # the change is made, and the discarding goes another way
            assert _everything(host) == before, host.sudo_commands[nth - 1]
        assert nth > 1

    @SCOPES
    @pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
    @pytest.mark.parametrize("there", [False, True], ids=["nothing there", "impaired"])
    @pytest.mark.asyncio
    async def test_an_interrupt_at_any_command_leaves_the_old_or_the_new(
        self, selector, there: bool, after: bool
    ) -> None:
        wanted = BOTH if there else L5
        seen: set[str] = set()
        for nth in itertools.count(1):
            host = await _impaired(selector) if there else _host()
            before = _everything(host)
            task = asyncio.ensure_future(_impair(host, L5, selector, expire=30))
            hooks = host.timers.after_nth if after else host.timers.before_nth
            hooks[nth] = lambda task=task: task.cancel() and None
            try:
                await task
            except asyncio.CancelledError:
                assert not hooks, nth
            if hooks:
                break
            if _everything(host) == before:
                seen.add("old")
                continue
            assert _own(host, selector) == wanted, nth
            assert host.rx.hooks == {DEV: [IFB]}, nth
            assert host.timers.running() == host.timers.alive() == [host.timers.newest()], nth
            seen.add("new")
        # Without an earlier timer to discard, no command follows the last thing that can fail.
        assert seen == ({"old", "new"} if there else {"old"})

    @pytest.mark.asyncio
    async def test_a_device_with_an_empty_tree_gets_its_empty_tree_back(self) -> None:
        host = _host(broken="exec -a")
        host.rx.install(IFB, DEV)
        with pytest.raises(LinkCommandFailedError, match="did not start"):
            await _impair(host, LOST, expire=30)
        assert host.tree(IFB).qdisc == ""
        assert host.rx.hooks == {DEV: [IFB]}

    @pytest.mark.parametrize("lost", [False, True], ids=["rejected", "answer lost"])
    @pytest.mark.asyncio
    async def test_a_hook_somebody_added_a_moment_before_stays(self, lost: bool, caplog) -> None:
        host = _host()
        add_hook = redirect_commands(DEV, IFB)[0]
        host.timers.when(add_hook, lambda: host.rx.hooks.update({DEV: []}))
        host.timers.lost = add_hook if lost else None
        with pytest.raises((LinkCommandFailedError, LinkHostUnreachableError)):
            await _impair(host)
        assert host.rx.hooks == {DEV: []}
        assert host.rx.ifbs == {}
        assert "has an empty ingress hook, and otto cannot tell who made it" in "\n".join(
            _warnings(caplog)
        )

    @pytest.mark.asyncio
    async def test_an_empty_hook_that_replaced_ottos_before_the_check_stays(self, caplog) -> None:
        host = _host()
        host.timers.when(
            redirect_commands(DEV, IFB)[1],
            lambda: host.rx.hooks.update({DEV: []}),
            after=True,
        )
        with pytest.raises(LinkCommandFailedError, match="verify failed"):
            await _impair(host)
        assert host.rx.hooks == {DEV: []}
        assert host.rx.ifbs == {}
        assert "has an empty ingress hook, and otto cannot tell who made it" in "\n".join(
            _warnings(caplog)
        )

    @pytest.mark.asyncio
    async def test_a_leg_that_became_protected_is_exempt_in_what_is_put_back(self) -> None:
        host = await _impaired(expire=None)
        guard = Guard(destination_ports=frozenset({22}))
        host.broken = "loss"
        with pytest.raises(LinkCommandFailedError):
            await _impair(host, L5, protection=_protection(guard))
        assert _state(host) == ScopedState.whole_link(params=D50, guard=guard)


class TestAnInstallThatWasKilled:
    @SCOPES
    @pytest.mark.asyncio
    async def test_after_any_command_a_repair_cleans_it_up(self, selector, caplog) -> None:
        """And so does the next impair, except beside the empty hook, which nobody can tell."""
        whole = _host()
        await _impair(whole, selector=selector)
        install = whole.sudo_commands[TRIAL:]
        for n in range(1, len(install)):
            hook = n == len(install) - 1
            for verb in ("impair", "clear"):
                host = _host()
                for command in install[:n]:
                    assert host._tc(command), command
                caplog.clear()
                if verb == "clear":
                    assert (await _clear(host)).cleared, n
                    assert host.rx.ifbs == {}, n
                    assert host.rx.hooks == ({DEV: []} if hook else {}), n
                    assert ("has an empty ingress hook" in "\n".join(_warnings(caplog))) == hook
                elif hook:
                    with pytest.raises(ValueError, match="It is empty"):
                        await _impair(host, selector=selector)
                else:
                    await _impair(host, selector=selector)
                    assert _own(host, selector) == D50, n
                    assert host.rx.hooks == {DEV: [IFB]}, n
                    assert list(host.rx.ifbs) == [IFB], n


class TestClear:
    @SCOPES
    @pytest.mark.asyncio
    async def test_the_impairment_ends_first_then_the_hook_then_the_device(self, selector) -> None:
        host = await _impaired(selector)
        outcome = await _clear(host, selector)
        assert outcome == ClearOutcome(cleared=True, timers_cancelled=1, root_removed=True)
        assert [c for c in host.sudo_commands if not c.startswith("kill ")] == [
            imp.clear_command(IFB),
            hook_removal_command(DEV),
            device_removal_command(IFB),
        ]
        assert host.rx.clean
        assert (await view_site(host, imp, SITE)).device is None
        assert await _clear(host) == ClearOutcome(cleared=False, timers_cancelled=0)

    @pytest.mark.asyncio
    async def test_the_device_goes_with_the_last_selector(self) -> None:
        host = await _impaired(PORT)
        await _impair(host, L5, SIBLING)
        await _clear(host, PORT)
        assert list(_state(host).selectors) == [SIBLING]
        assert host.rx.hooks == {DEV: [IFB]}
        await _clear(host, SIBLING)
        assert host.rx.clean

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_merge_to_nothing_is_a_clear(self, selector) -> None:
        host = await _impaired(selector)
        await _impair(host, NOTHING, selector)
        assert host.rx.clean
        assert host.timers.alive() == []

    @SCOPES
    @pytest.mark.asyncio
    async def test_somebodys_second_filter_keeps_the_hook_and_the_device(
        self, selector, caplog
    ) -> None:
        host = await _impaired(selector)
        host.rx.foreign[DEV] = SECOND_FILTER
        outcome = await _clear(host, selector)
        assert outcome.cleared
        assert outcome.kept == "its ingress hook holds something otto did not create"
        assert _state(host) == ScopedState.clean()
        assert host.rx.hooks == {DEV: [IFB]}
        said = "\n".join(_warnings(caplog))
        assert "test1/eth1.100 (in) is not impaired any more" in said
        assert "otto's device ottoifb2 was kept" in said

    @pytest.mark.parametrize(
        ("command", "stays"),
        [(hook_removal_command(DEV), {DEV: [IFB]}), (device_removal_command(IFB), {})],
        ids=["hook", "device"],
    )
    @pytest.mark.asyncio
    async def test_a_finishing_command_that_fails_is_an_error_and_the_clear_stands(
        self, command: str, stays: dict
    ) -> None:
        """Without its device the redirect would drop all the interface receives, so both stay."""
        host = await _impaired()
        host.broken = command
        with pytest.raises(UnfinishedCleanupError, match="was not wholly removed") as left:
            await _clear(host)
        assert "run 'otto link repair edge'" in str(left.value)
        assert _state(host) == ScopedState.clean()
        assert list(host.rx.ifbs) == [IFB]
        assert host.rx.hooks == stays
        assert host.timers.alive() == []
        host.broken = None
        assert (await _clear(host)).cleared
        assert host.rx.clean

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_device_that_is_down_under_a_shared_hook_is_said(
        self, selector, caplog
    ) -> None:
        """Nothing is impaired after the clear, and still nothing arrives."""
        host = await _impaired(selector)
        host.rx.foreign[DEV] = SECOND_FILTER
        host.rx.ifbs[IFB].up = False
        outcome = await _clear(host, selector)
        assert _state(host) == ScopedState.clean()
        assert "everything it receives is lost" in outcome.kept
        assert "'sudo ip link set dev ottoifb2 up' on test1 ends that" in "\n".join(
            _warnings(caplog)
        )

    @SCOPES
    @pytest.mark.asyncio
    async def test_an_interrupt_leaves_it_impaired_or_wholly_gone(self, selector) -> None:
        seen: set[str] = set()
        for nth in itertools.count(1):
            host = await _impaired(selector)
            before = _everything(host)
            task = asyncio.ensure_future(_clear(host, selector))
            host.timers.before_nth[nth] = lambda task=task: task.cancel() and None
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if host.timers.before_nth:
                break
            if host.rx.clean:
                assert host.timers.alive() == [], nth
                seen.add("gone")
            else:
                assert _everything(host) == before, nth
                seen.add("impaired")
        assert seen == {"gone", "impaired"}

    @pytest.mark.asyncio
    async def test_an_interrupt_never_leaves_half_of_a_selector_beside_another(self) -> None:
        """A half cleared selector would make the tree read as somebody else's."""
        seen: set[int] = set()
        for nth in itertools.count(1):
            host = await _impaired(PORT, expire=None)
            await _impair(host, L5, SIBLING)
            host.timers.count = 0
            task = asyncio.ensure_future(_clear(host, PORT))
            host.timers.before_nth[nth] = lambda task=task: task.cancel() and None
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if host.timers.before_nth:
                break
            left = _state(host).selectors
            assert left in ({PORT: (4, D50), SIBLING: (5, L5)}, {SIBLING: (5, L5)}), nth
            assert host.rx.hooks == {DEV: [IFB]}, nth
            seen.add(len(left))
        assert seen == {1, 2}


class TestWhatSomebodyElseHasAPartIn:
    """Otto's device goes with everything on it, so anything else there keeps it."""

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_clsact_hook_on_the_interface_keeps_the_device(self, selector, caplog) -> None:
        """Its filters are not in what otto reads, so any of them may send packets there."""
        host = await _impaired(selector)
        host.rx.hooks[DEV] = []
        host.hook_kind[DEV] = "clsact"
        assert (await view_site(host, imp, SITE)).tree.kind != "clean"
        outcome = await _clear(host, selector)
        assert outcome.cleared
        assert "eth1.100 has a clsact hook otto did not create" in outcome.kept
        assert "eth1.100 has a clsact hook otto did not create" in "\n".join(_warnings(caplog))
        assert _state(host) == ScopedState.clean()
        assert list(host.rx.ifbs) == [IFB]
        assert host.rx.hooks == {DEV: []}

    @pytest.mark.parametrize("filters", [SECOND_FILTER, BPF], ids=["a class", "a program"])
    @SCOPES
    @pytest.mark.asyncio
    async def test_a_hook_that_shows_nothing_sent_there_keeps_the_device(
        self, selector, filters: str, caplog
    ) -> None:
        """Otto cannot read every filter, so that it sees no redirect proves nothing."""
        host = await _impaired(selector)
        host.rx.hooks[DEV], host.rx.foreign[DEV] = [], filters
        why = "eth1.100 has an ingress hook otto did not create, which may send packets to it"
        outcome = await _clear(host, selector)
        assert (outcome.cleared, outcome.kept) == (True, why)
        assert f"is not impaired any more, but otto's device ottoifb2 was kept, because {why}" in (
            "\n".join(_warnings(caplog))
        )
        for _ in range(2):
            assert _state(host) == ScopedState.clean()
            assert host.rx.ifbs[IFB].up
            assert host.rx.hooks == {DEV: []}
            outcome = await _clear(host)
            assert (outcome.cleared, outcome.kept) == (False, why)

    @pytest.mark.asyncio
    async def test_such_a_hook_keeps_the_device_in_a_rollback_too(self, caplog) -> None:
        host = _host()
        change = SiteChange(host, imp, SITE, OWNER)
        await impair_site(change, D50, expire=None, launch=launch_timer)
        host.rx.hooks[DEV], host.rx.foreign[DEV] = [], BPF
        await undo_changes([change], RuntimeError("a later end failed"))
        assert _state(host) == ScopedState.clean()
        assert host.rx.ifbs[IFB].up
        assert "which may send packets to it" in "\n".join(_warnings(caplog))

    @pytest.mark.parametrize("kind", ["ingress", "clsact"])
    @SCOPES
    @pytest.mark.asyncio
    async def test_a_hook_on_the_device(self, selector, kind: str) -> None:
        for expires in (False, True):
            host = await _impaired(selector)
            host.rx.hooks[IFB] = []
            host.hook_kind[IFB] = kind
            if expires:
                host.timers.fire(host.timers.newest())
            else:
                outcome = await _clear(host, selector)
                assert outcome.cleared
                assert "has an ingress hook of its own" in outcome.kept
            assert _state(host) == ScopedState.clean()
            assert host.rx.hooks == {DEV: [IFB], IFB: []}

    @pytest.mark.asyncio
    async def test_a_mirror_to_the_device(self) -> None:
        """With otto's redirect replaced by it, what it copies is still impaired, and ends."""
        host = await _impaired()
        host.rx.hooks[DEV] = []
        host.rx.foreign[DEV] = MIRROR
        outcome = await _clear(host)
        assert outcome.cleared
        assert outcome.kept
        assert _state(host) == ScopedState.clean()
        assert list(host.rx.ifbs) == [IFB]

    @pytest.mark.asyncio
    async def test_a_mirror_to_a_device_that_is_down_loses_nothing(self) -> None:
        """It only copies, so what is received still arrives."""
        host = await _impaired()
        host.rx.ifbs[IFB].up = False
        assert "everything it receives is lost" in (await view_site(host, imp, SITE)).lost
        host.rx.hooks[DEV] = []
        host.rx.foreign[DEV] = MIRROR
        view = await view_site(host, imp, SITE)
        assert view.lost == ""
        assert view.kept == "its ingress hook holds something otto did not create"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("selector", [None, PORT])
    async def test_a_redirect_whose_device_is_gone_is_refused_and_stays(self, selector) -> None:
        """It drops all the interface receives, and nothing shows that it was otto's."""
        host = await _impaired(expire=None)
        assert host._tc(device_removal_command(IFB))
        lost = (
            "everything it receives is lost, because the device its redirect points at is gone: "
            f"'sudo {hook_removal_command(DEV)}' on test1 ends that"
        )
        assert (await view_site(host, imp, SITE)).lost == lost
        with pytest.raises(ValueError, match=re.escape(f"test1/eth1.100 (in): {lost}")):
            await _clear(host, selector)
        assert host.rx.hooks == {DEV: ["*"]}

    @pytest.mark.asyncio
    async def test_a_device_that_stays_beside_such_a_redirect_is_not_to_be_set_up(self) -> None:
        """The device that is missing is another one, so that would not end the loss."""
        host = await _impaired(expire=None)
        host.rx.hooks[DEV] = ["*"]
        host.tree(IFB).qdisc = "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n"
        view = await view_site(host, imp, SITE)
        assert view.lost
        assert view.kept.endswith(view.lost)

    @pytest.mark.asyncio
    async def test_a_root_without_ottos_handle_is_not_ottos(self) -> None:
        """Otto never made one there, so there is no older form of it to recognise."""
        host = await _impaired(expire=None)
        theirs = "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n"
        host.tree(IFB).qdisc = theirs
        for verb in (_impair, _clear):
            with pytest.raises(ValueError, match="test1/ottoifb2 has a foreign qdisc"):
                await verb(host)
        assert host.tree(IFB).qdisc == theirs

    @pytest.mark.asyncio
    async def test_a_foreign_tree_on_a_device_nothing_is_sent_to(self) -> None:
        host = _host()
        host.rx.add(IFB)
        host.tree(IFB).qdisc = FOREIGN_TREE
        why = "ottoifb2 has a qdisc otto did not create"
        with pytest.raises(ValueError, match=why):
            await _impair(host)
        assert await _clear(host) == ClearOutcome(cleared=False, timers_cancelled=0, kept=why)
        assert list(host.rx.ifbs) == [IFB]


class TestTheRemovalOfAnUnusedDevice:
    """Only an answer that says all that is on it lets it go."""

    ANSWERS: ClassVar[dict[str, tuple[str, str]]] = {
        "devices": ("ip -o link show", "link/ether 02:6f:74:74:6f:01"),
        "qdiscs": (f"tc qdisc show dev {TRIAL_DEVICE}", "ffff: parent"),
        "filters": (f"tc filter show dev {TRIAL_DEVICE} parent 1:", "ht divisor 1"),
        "hook filters": (f"tc filter show dev {TRIAL_DEVICE} parent ffff:", "ht divisor 1"),
    }
    """What is asked, and where in the answer it is cut off."""

    @staticmethod
    async def _left() -> tuple[ReceiveHost, OwnDevice]:
        """A host with a tree and a hook on a trial's device, and the device as it is listed."""
        host = _host()
        host.rx.install(TRIAL_DEVICE, TRIAL_DEVICE)
        for command in (
            imp.scoped_root_command(netdev=TRIAL_DEVICE),
            imp.scoped_band_command(netdev=TRIAL_DEVICE, band=4, params=D50),
            *imp.scoped_filter_commands(netdev=TRIAL_DEVICE, band=4, selector=PORT),
        ):
            assert host._tc(command), command
        [own] = own_devices(await read_links(host))
        return host, own

    @pytest.mark.asyncio
    async def test_it_goes_with_all_that_otto_put_there(self) -> None:
        host, own = await self._left()
        assert await discard_unused(host, imp, own) == ""
        assert host.rx.clean

    @pytest.mark.asyncio
    @pytest.mark.parametrize("which", ANSWERS)
    @pytest.mark.parametrize("how", ["cut off", "interrupted", "failed"])
    async def test_an_answer_that_does_not_say_keeps_it(self, which: str, how: str) -> None:
        host, own = await self._left()
        read, (asked, cut_at) = host._read, self.ANSWERS[which]

        def answer(cmd: str) -> CommandResult:
            said = read(cmd)
            if cmd != asked:
                return said
            whole = said.output
            assert cut_at in whole, "the premise"
            if how == "cut off":
                return host._ok(cmd, whole[: whole.rindex(cut_at) + len(cut_at) - 3])
            return host._ok(cmd, f"{whole}Dump was interrupted and may be inconsistent.\n")

        if how == "failed":
            host.refused = {asked: 1}
        else:
            host._read = answer  # type: ignore[method-assign]
        with pytest.raises(LinkCommandFailedError):
            await discard_unused(host, imp, own)
        assert host.sudo_commands == []

    @pytest.mark.asyncio
    async def test_no_cut_through_a_trials_own_hook_costs_the_device(self) -> None:
        """What is not exactly the trial's redirect reads as somebody else's hook."""
        for cut in cuts(redirect_text(TRIAL_DEVICE).rstrip()):
            host, own = await self._left()
            _answer(host, f"tc filter show dev {TRIAL_DEVICE} parent ffff:", cut)
            with contextlib.suppress(LinkCommandFailedError):
                assert "has an ingress hook of its own" in await discard_unused(host, imp, own)
            assert host.sudo_commands == [], cut

    @pytest.mark.asyncio
    @pytest.mark.parametrize("modern", [True, False])
    @pytest.mark.parametrize("leaf", ["", LEAF_4], ids=["an empty root", "half a tree"])
    async def test_no_cut_through_somebodys_filter_costs_the_device(
        self, leaf: str, modern: bool
    ) -> None:
        """All else is otto's, and only the filter shows that somebody uses it."""
        device = "ottoifb77"
        theirs = (
            f"tc filter add dev {device} parent 1: pref 7 protocol ip u32 "
            "match ip protocol 6 0xff match ip dport 80 0xffff flowid 1:2"
        )
        whole = filter_show_text([theirs], modern=modern)
        for said in cuts(whole):
            host = _host()
            host.rx.add(device)
            host.tree(device).qdisc = ROOT_LINE + leaf
            [own] = own_devices(await read_links(host))
            _answer(host, f"tc filter show dev {device} parent 1:", said)
            with contextlib.suppress(LinkCommandFailedError):
                assert await discard_unused(host, imp, own) != "", repr(said)
            assert host.sudo_commands == [], repr(said)

    @staticmethod
    def _shared() -> tuple[ReceiveHost, OwnDevice, list[str]]:
        """A device with one port's impairment, and otto's commands for its filters."""
        host = _host()
        host.rx.add("ottoifb77")
        host.tree("ottoifb77").qdisc = ROOT_LINE + LEAF_4
        index = host.rx.ifbs["ottoifb77"].index
        ottos = imp.scoped_filter_commands(netdev="ottoifb77", band=4, selector=PORT)
        return host, OwnDevice("ottoifb77", None, trial=False, index=index), ottos

    @pytest.mark.asyncio
    @pytest.mark.parametrize("modern", [True, False])
    @pytest.mark.parametrize("first", [True, False], ids=["before otto's", "after otto's"])
    async def test_a_table_without_an_entry_keeps_the_device(
        self, first: bool, modern: bool
    ) -> None:
        """Somebody deleted the entry in it, or the listing does not say what is there."""
        host, own, ottos = self._shared()
        chain = " chain 0" if modern else ""
        head = f"filter protocol ip pref 7 u32{chain}"
        empty = f"{head} \n{head} fh 802: ht divisor 1 \n"
        said = filter_show_text(ottos, modern=modern)
        _answer(
            host,
            "tc filter show dev ottoifb77 parent 1:",
            empty + said if first else said + empty,
        )
        with pytest.raises(LinkCommandFailedError, match="what a filter does"):
            await discard_unused(host, imp, own)
        assert host.sudo_commands == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("modern", [True, False])
    async def test_a_cut_before_somebodys_filter_costs_the_device_only_between_two(
        self, modern: bool
    ) -> None:
        """An answer that ends where an entry of otto's may end does not show that more followed."""
        _host, _own, ottos = self._shared()
        said = filter_show_text(ottos, modern=modern)
        gone = []
        for cut in cuts(said + LEGACY_FW):
            host, own, _ottos = self._shared()
            _answer(host, "tc filter show dev ottoifb77 parent 1:", cut)
            with contextlib.suppress(LinkCommandFailedError):
                await discard_unused(host, imp, own)
            if not host.rx.ifbs:
                gone.append(cut)
        whole = {
            filter_show_text(ottos[:n], modern=modern).rstrip() for n in range(1, len(ottos) + 1)
        }
        assert {cut.rstrip() for cut in gone} == whole

    @pytest.mark.asyncio
    @pytest.mark.parametrize("first", [True, False], ids=["before otto's", "after otto's"])
    @pytest.mark.parametrize(
        "complete", [LEGACY_FW, LEGACY_ROUTE, ROUTE, BPF], ids=["fw", "route", "route entry", "bpf"]
    )
    async def test_a_classifier_of_somebody_elses_is_no_failed_read(
        self, complete: str, first: bool
    ) -> None:
        host, own, ottos = self._shared()
        said = filter_show_text(ottos, modern=True)
        said = complete + said if first else said + complete
        _answer(host, "tc filter show dev ottoifb77 parent 1:", said)
        why = "ottoifb77 has a qdisc otto did not create"
        assert await discard_unused(host, imp, own) == why
        assert host.sudo_commands == []


@pytest.mark.asyncio
async def test_a_repair_ends_parts_the_impairer_cannot_judge(caplog) -> None:
    """Nothing is redirected to the device, and a link says that its tree is otto's."""
    host = _host()
    host.rx.add(IFB)
    host.rx.hooks[IFB] = []
    host.tree(IFB).qdisc = ROOT_LINE + LEAF_4
    outcome = await clear_site(SiteChange(host, _CannotSay(), SITE, OWNER))
    assert host.tree(IFB).qdisc == ""
    assert outcome.kept == f"{IFB} has an ingress hook of its own, which otto did not create"
    assert IFB in host.rx.ifbs


class TestTheReadOfAChange:
    """The device is otto's own, so what is on it must show whose it is."""

    @pytest.mark.asyncio
    async def test_a_receiving_site_is_always_read_strictly(self) -> None:
        host = await _impaired(PORT, expire=None)
        change = SiteChange(host, imp, SITE, OWNER)
        assert (await change.view()).tree.kind == "scoped"
        host.failing = ["tc filter show dev ottoifb2 parent 1:"]
        with pytest.raises(LinkCommandFailedError):
            await change.view()
        host.failing = []
        for theirs in ("qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n", FOREIGN_TREE):
            host.tree(IFB).qdisc, host.tree(IFB).filters = theirs, []
            assert (await change.view()).tree == ScopedState.foreign()
        host.tree(IFB).qdisc = ROOT_LINE
        assert (await change.view()).tree == ScopedState.clean(guard=Guard())


class TestStoppedInTheMiddle:
    @pytest.mark.parametrize("read", ["tc filter show dev ottoifb2 parent 1:", "tc qdisc show"])
    @pytest.mark.asyncio
    async def test_nothing_is_removed_on_a_read_that_failed(self, read: str) -> None:
        host = await _impaired(PORT, expire=None)
        before = _everything(host)
        host.failing = [read]
        for verb in (_impair, _clear):
            with pytest.raises(LinkCommandFailedError):
                await verb(host, selector=PORT)
            assert host.sudo_commands == []
        assert _everything(host) == before

    @pytest.mark.asyncio
    async def test_an_expiry_that_ended_before_the_root_is_finished_by_a_repair(self) -> None:
        """An empty root of otto's impairs nothing and still has to go."""
        for selector in (None, PORT):
            host = await _impaired(PORT)
            timer = host.timers.newest()
            host.timers.fire(timer, hold_at=imp.clear_command(IFB))
            host.timers.end(timer)
            assert "qdisc prio 1: root" in host.tree(IFB).qdisc, "the premise"
            assert (await _clear(host, selector)).cleared
            assert host.rx.clean


class TestAnUndoBesideSomebodyElse:
    @staticmethod
    async def _changed(host: ReceiveHost, params: ImpairmentParams) -> SiteChange:
        change = SiteChange(host, imp, SITE, OWNER)
        await impair_site(change, params, expire=900, launch=launch_timer)
        return change

    @pytest.mark.parametrize(
        ("redirects", "foreign"), [([IFB], SECOND_FILTER), ([], MIRROR)], ids=["filter", "mirror"]
    )
    @pytest.mark.asyncio
    async def test_a_new_install_is_not_left_impaired_under_a_shared_hook(
        self, redirects, foreign: str, caplog
    ) -> None:
        host = _host()
        change = await self._changed(host, LOST)
        host.rx.hooks[DEV] = redirects
        host.rx.foreign[DEV] = foreign
        await undo_changes([change], RuntimeError("a later end failed"))
        assert _state(host) == ScopedState.clean()
        assert list(host.rx.ifbs) == [IFB]
        assert host.timers.alive() == []
        assert "otto's device ottoifb2 was kept" in "\n".join(_warnings(caplog))

    @pytest.mark.asyncio
    async def test_a_filter_added_while_the_tree_is_cleared_stays(self) -> None:
        host = _host()
        change = await self._changed(host, D50)

        def add() -> None:
            host.rx.foreign[DEV] = SECOND_FILTER

        host.timers.when(imp.clear_command(IFB), add, after=True)
        await undo_changes([change], RuntimeError("a later end failed"))
        assert _state(host) == ScopedState.clean()
        assert host.rx.hooks == {DEV: [IFB]}
        assert host.rx.foreign == {DEV: SECOND_FILTER}

    @pytest.mark.parametrize("theirs", ["device", "hook"])
    @pytest.mark.asyncio
    async def test_what_took_the_place_of_what_a_timer_removed_stays(self, theirs: str) -> None:
        """This change made one of that name, and that one is gone."""
        host = _host()
        change = await self._changed(host, D50)
        host.timers.fire(host.timers.newest())
        assert host.rx.clean, "the premise"
        if theirs == "device":
            host.rx.add(IFB)
            host.rx.ifbs[IFB].address = "52:54:00:00:00:01"
        else:
            host.rx.hooks[DEV] = []
        before = _everything(host)
        await undo_changes([change], RuntimeError("a later end failed"))
        assert _everything(host) == before

    @pytest.mark.asyncio
    async def test_the_hook_goes_right_after_its_filters_were_read(self) -> None:
        """So nobody's filter can be on it that otto has not seen."""
        read = f"tc filter show dev {DEV} parent ffff:"
        for undone in (False, True):
            host = _host()
            change = await self._changed(host, D50)
            if undone:
                await undo_changes([change], RuntimeError("a later end failed"))
            else:
                await _clear(host)
            assert host.rx.clean
            assert host.commands[host.commands.index(hook_removal_command(DEV)) - 1] == read

    @pytest.mark.asyncio
    async def test_a_redirect_that_was_replaced_is_not_put_back_though_nothing_was_impaired(
        self, caplog
    ) -> None:
        host = _host()
        host.rx.install(IFB, DEV)
        change = await self._changed(host, D50)
        host.rx.hooks[DEV] = []
        host.rx.foreign[DEV] = MIRROR
        await undo_changes([change], RuntimeError("a later end failed"))
        said = "was not put back as it was: what it receives does not go through otto's device"
        assert said in "\n".join(_warnings(caplog))

    @pytest.mark.asyncio
    async def test_a_lost_answer_does_not_stop_the_taking_down(self, caplog) -> None:
        host = _host()
        change = await self._changed(host, D50)
        host.timers.lost = imp.clear_command(IFB)
        await undo_changes([change], RuntimeError("a later end failed"))
        assert host.rx.clean
        assert "did not say whether" in "\n".join(_warnings(caplog))

    @pytest.mark.asyncio
    async def test_a_tree_somebody_put_there_since_is_not_replaced(self, caplog) -> None:
        """The earlier timer goes too: what it was to clear is not there any more."""
        host = await _impaired()
        change = await self._changed(host, L5)
        host.tree(IFB).qdisc = FOREIGN_TREE
        await undo_changes([change], RuntimeError("a later end failed"))
        assert host.tree(IFB).qdisc == FOREIGN_TREE
        assert host.timers.alive() == []
        said = "\n".join(_warnings(caplog))
        assert "was not put back as it was: a qdisc otto did not create is there now" in said


class TestExpiry:
    @SCOPES
    @pytest.mark.asyncio
    async def test_a_timer_takes_the_impairment_the_hook_and_the_device(self, selector) -> None:
        host = await _impaired(selector)
        host.timers.fire(host.timers.newest())
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_the_last_of_two_selectors_takes_the_device(self) -> None:
        host = await _impaired(PORT)
        first = host.timers.newest()
        await _impair(host, L5, SIBLING, expire=900)
        host.timers.fire(first)
        assert list(_state(host).selectors) == [SIBLING]
        assert host.rx.hooks == {DEV: [IFB]}
        host.timers.fire(host.timers.newest())
        assert host.rx.clean

    @SCOPES
    @pytest.mark.asyncio
    async def test_with_somebodys_second_filter_only_the_impairment_goes(self, selector) -> None:
        host = await _impaired(selector)
        host.rx.foreign[DEV] = SECOND_FILTER
        host.timers.fire(host.timers.newest())
        assert _state(host) == ScopedState.clean()
        assert host.rx.hooks == {DEV: [IFB]}

    @SCOPES
    @pytest.mark.asyncio
    async def test_somebody_elses_tree_is_left(self, selector) -> None:
        host = await _impaired(selector)
        host.tree(IFB).qdisc = FOREIGN_TREE
        host.timers.fire(host.timers.newest())
        assert host.tree(IFB).qdisc == FOREIGN_TREE
        assert host.rx.hooks == {DEV: [IFB]}

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_timer_that_left_the_device_has_still_ended_the_impairment(
        self, selector
    ) -> None:
        """What stays is a leftover, and the next repair takes it away."""
        host = _host()

        def fire() -> None:
            host.failing = ["ip link del"]
            host.timers.fire(host.timers.newest())
            host.failing = []

        host.timers.when("exec -a", fire, after=True)
        await _impair(host, selector=selector, expire=1)
        assert (_state(host), host.rx.hooks) == (ScopedState.clean(), {})
        assert (await _clear(host)).cleared
        assert host.rx.clean

    @pytest.mark.parametrize("moment", ["at its launch", "before the undo"])
    @SCOPES
    @pytest.mark.asyncio
    async def test_a_new_timer_that_removed_the_device_is_undone(
        self, selector, moment: str, caplog
    ) -> None:
        """The old tree comes back under the same name, so the earlier timer still clears it."""
        host = await _impaired(selector)
        before, earlier = _everything(host), host.timers.newest()

        def fire() -> None:
            host.timers.fire(host.timers.newest())
            assert host.rx.clean, "the premise: it took the device along"

        if moment == "at its launch":
            host.timers.when("exec -a", fire, after=True)
        change = SiteChange(host, imp, SITE, OWNER, selector)
        await impair_site(change, D50, expire=1, launch=launch_timer)
        if moment == "before the undo":
            fire()
        await undo_changes([change], RuntimeError("a later end failed"))
        assert _everything(host) == before
        assert host.timers.running() == [earlier]
        assert "\n".join(_warnings(caplog)) == ""
        host.timers.fire(earlier)
        assert host.rx.clean

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_new_timer_stopped_between_the_hook_and_the_device(self, selector) -> None:
        host = await _impaired(selector)
        before = _everything(host)
        change = SiteChange(host, imp, SITE, OWNER, selector)
        await impair_site(change, D50, expire=1, launch=launch_timer)
        new = host.timers.newest()
        host.timers.fire(new, hold_at=device_removal_command(IFB))
        assert host.rx.hooks == {}, "the premise: the hook is gone and the device is not"
        assert list(host.rx.ifbs) == [IFB]
        await undo_changes([change], RuntimeError("a later end failed"))
        assert _everything(host) == before


class TestTheTimerAfterARestoreThatFailed:
    """It runs on while what it clears is there, whether or not the restore worked."""

    @staticmethod
    async def _undone(host: ReceiveHost, selector: Selector | None, broken: str) -> None:
        change = SiteChange(host, imp, SITE, OWNER, selector)
        await impair_site(change, L5, expire=None, launch=launch_timer)
        host.broken = broken
        await undo_changes([change], RuntimeError("a later end failed"))
        host.broken = None

    @SCOPES
    @pytest.mark.asyncio
    async def test_the_same_device_with_other_values_keeps_it(self, selector, caplog) -> None:
        host = await _impaired(selector)
        await self._undone(host, selector, "tc qdisc")
        assert _own(host, selector) == BOTH, "the premise: the restore did not take"
        assert host.timers.running() == [host.timers.newest()]
        assert "was not put back as it was" in "\n".join(_warnings(caplog))
        host.timers.fire(host.timers.newest())
        assert host.rx.clean

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_device_that_could_not_be_made_again_discards_it(
        self, selector, caplog
    ) -> None:
        host = await _impaired(selector)
        change = SiteChange(host, imp, SITE, OWNER, selector)
        await impair_site(change, L5, expire=None, launch=launch_timer)
        for command in (hook_removal_command(DEV), device_removal_command(IFB)):
            assert host._tc(command)
        host.broken = "ip link add"
        await undo_changes([change], RuntimeError("a later end failed"))
        assert host.rx.clean
        assert host.timers.alive() == []
        assert "was not put back as it was" in "\n".join(_warnings(caplog))

    @pytest.mark.asyncio
    async def test_a_device_made_again_whose_address_the_host_changed_goes(self, caplog) -> None:
        """Otto would not know it again, and it would take the name for ever."""
        host = await _impaired()
        change = SiteChange(host, imp, SITE, OWNER)
        await impair_site(change, L5, expire=1, launch=launch_timer)
        host.timers.fire(host.timers.newest())
        assert host.rx.clean, "the premise: the new timer took the device along"
        host.timers.when(
            f"ip link set dev {IFB} up",
            lambda: setattr(host.rx.ifbs[IFB], "address", "52:54:00:00:00:01"),
            after=True,
        )
        await undo_changes([change], RuntimeError("a later end failed"))
        assert host.rx.clean
        assert change.created == set()
        assert "is not there as otto made it" in "\n".join(_warnings(caplog))

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_device_set_down_since_goes(self, selector, caplog) -> None:
        """The redirect and the tree are as before, and nothing arrives until they are gone."""
        host = await _impaired(selector)
        change = SiteChange(host, imp, SITE, OWNER, selector)
        await impair_site(change, L5, expire=None, launch=launch_timer)
        host.rx.ifbs[IFB].up = False
        await undo_changes([change], RuntimeError("a later end failed"))
        said = "\n".join(_warnings(caplog))
        assert "was not put back as it was: everything it receives is lost" in said
        assert host.rx.clean
        assert host.timers.alive() == []


@SCOPES
@pytest.mark.parametrize("site", [SITE, SENDS], ids=["in", "out"])
class TestATimerThatEndedWithoutClearing:
    """It was let finish the clear it had started, and the clear failed."""

    @staticmethod
    async def _held(site: Site, selector: Selector | None) -> ReceiveHost:
        host = _host()
        await _impair(host, L5, selector, site=site, expire=600)
        host.timers.fire(host.timers.newest(), hold_at="tc qdisc")
        host.timers.clear = lambda _command: False
        return host

    @pytest.mark.asyncio
    async def test_a_refused_change_says_what_has_no_timer(self, site, selector, caplog) -> None:
        host = await self._held(site, selector)
        with pytest.raises(ValueError, match="jitter"):
            await _impair(host, ImpairmentParams(jitter_ms=5.0), selector, site=site)
        assert host.timers.alive() == []
        assert (await view_site(host, imp, site)).tree.kind != "clean", "the premise"
        said = "\n".join(_warnings(caplog))
        assert f"on {site.describe()} has no expire timer any more" in said
        line = "otto link repair edge" + ("" if selector is None else " --port 5201 --proto tcp")
        assert f"until you run '{line}'" in said

    @pytest.mark.asyncio
    async def test_an_interrupt_before_its_end_was_seen_says_it_too(
        self, site, selector, caplog
    ) -> None:
        host = await self._held(site, selector)
        task = asyncio.ensure_future(_impair(host, D50, selector, site=site))
        host.timers.when("kill -CONT", lambda: task.cancel() and None, after=True)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert host.timers.alive() == []
        assert (await view_site(host, imp, site)).tree.kind != "clean", "the premise"
        assert f"on {site.describe()} has no expire timer any more" in "\n".join(_warnings(caplog))

    @pytest.mark.asyncio
    async def test_a_repair_clears_it_and_has_nothing_to_say(self, site, selector, caplog) -> None:
        host = await self._held(site, selector)
        assert (await _clear(host, selector, site=site)).cleared
        assert (await view_site(host, imp, site)).tree.kind == "clean"
        assert "\n".join(_warnings(caplog)) == ""


class TestBothWaysOfOneInterface:
    """What it sends and what it receives are two sites that share nothing but a name."""

    @SCOPES
    @pytest.mark.parametrize("first", [SITE, SENDS], ids=["in", "out"])
    @pytest.mark.asyncio
    async def test_clearing_one_leaves_the_other_with_its_timer(self, selector, first) -> None:
        other = SENDS if first is SITE else SITE
        host = _host()
        pids = {}
        for site in (first, other):
            await _impair(host, selector=selector, site=site, expire=600)
            pids[site] = host.timers.newest()
        host.sudo_commands.clear()
        await _clear(host, site=first)
        assert host.timers.running() == [pids[other]]
        assert host.rx.clean == (first is SITE)
        assert (host.qdisc == "") == (first is SENDS)
        assert (await view_site(host, imp, other)).tree.kind != "clean"

    @pytest.mark.asyncio
    async def test_impairing_what_it_sends_never_asks_about_the_hook(self) -> None:
        host = _host()
        host.rx.hooks[DEV] = ["*"]
        await _impair(host, site=SENDS)
        await _clear(host, site=SENDS)
        assert host.rx.hooks == {DEV: ["*"]}
        assert not [c for c in host.commands if c.startswith("ip ") or "ffff:" in c]


class TestImpairedAgainMeanwhile:
    """Otto read the tree as empty, and somebody impairs the interface before its device goes."""

    @pytest.mark.parametrize("cleared_by", ["impair", "repair"])
    @pytest.mark.parametrize(
        ("selector", "again"),
        [(None, None), (None, PORT), (PORT, SIBLING), (PORT, PORT), (PORT, None)],
        ids=["whole", "whole, then a port", "a port, then another", "the same port", "then whole"],
    )
    @pytest.mark.asyncio
    async def test_the_new_impairment_keeps_its_device(
        self, selector: Selector | None, again: Selector | None, cleared_by: str
    ) -> None:
        host = await _impaired(selector)

        async def another_otto() -> None:
            assert _state(host).kind == "clean", "the premise"
            await _impair(host, L5, again, expire=900)

        host.timers.meanwhile("kill -KILL", another_otto)
        if cleared_by == "impair":
            await _impair(host, NOTHING, selector)
        else:
            assert (await _clear(host, selector)).cleared
        assert host.timers.others == []
        assert _own(host, again) == L5
        assert host.rx.hooks == {DEV: [IFB]}
        assert host.timers.running() == [host.timers.newest()]

    @pytest.mark.parametrize("cleared_by", ["impair", "repair"])
    @pytest.mark.parametrize("built", ["root", "root and leaf"])
    @SCOPES
    @pytest.mark.asyncio
    async def test_one_that_is_half_built_keeps_it_too(
        self, selector: Selector | None, built: str, cleared_by: str
    ) -> None:
        """The other otto has not come to the filters yet, so the tree does not read as a port's."""
        host = await _impaired(selector)

        async def another_otto() -> None:
            host.tree(IFB).qdisc = ROOT_LINE + (LEAF_4 if built != "root" else "")
            host.tree(IFB).filters[:] = []

        host.timers.meanwhile("kill -KILL", another_otto)
        if cleared_by == "impair":
            await _impair(host, NOTHING, selector)
        else:
            assert (await _clear(host, selector)).cleared
        assert host.timers.others == []
        assert host.tree(IFB).qdisc.startswith(ROOT_LINE)
        assert host.rx.hooks == {DEV: [IFB]}


BOTH_WAYS = pytest.mark.parametrize("site", [SENDS, SITE], ids=["out", "in"])


def _tree_on(host: ReceiveHost, site: Site) -> ScopedState:
    """The tree of *site*, as otto reads it."""
    return _state(host) if site.way is Way.IN else tree_state(host)


def _ports_on(host: ReceiveHost, site: Site) -> dict[Selector, ImpairmentParams]:
    return {port: params for port, (_band, params) in _tree_on(host, site).selectors.items()}


class TestARollbackLeavesWhatOthersMade:
    """A later site failed, and by then the interface has something of somebody else's."""

    @staticmethod
    async def _changed(
        host: ReceiveHost, site: Site, selector: Selector | None = PORT
    ) -> SiteChange:
        change = SiteChange(host, imp, site, OWNER, selector)
        await impair_site(change, LOST, expire=None, launch=launch_timer)
        return change

    @BOTH_WAYS
    @pytest.mark.parametrize("before", [None, D50], ids=["nothing before", "a delay before"])
    @pytest.mark.asyncio
    async def test_another_port(self, before: ImpairmentParams | None, site: Site) -> None:
        host = _host()
        if before is not None:
            await _impair(host, before, PORT, site=site, expire=600)
        change = await self._changed(host, site)
        await _impair(host, L5, SIBLING, site=site, expire=900)
        theirs = host.timers.newest()
        await undo_changes([change], RuntimeError("a later end failed"))
        own = {} if before is None else {PORT: before}
        assert _ports_on(host, site) == {**own, SIBLING: L5}
        assert theirs in host.timers.running()
        assert host.rx.hooks == ({DEV: [IFB]} if site is SITE else {})

    @BOTH_WAYS
    @pytest.mark.parametrize("then", [L5, None], ids=["changed", "cleared"])
    @pytest.mark.asyncio
    async def test_another_port_that_was_there_before(
        self, then: ImpairmentParams | None, site: Site
    ) -> None:
        host = _host()
        await _impair(host, D50, SIBLING, site=site)
        change = await self._changed(host, site)
        if then is None:
            await _clear(host, SIBLING, site=site)
        else:
            await _impair(host, ImpairmentParams(delay_ms=0.0, loss_pct=5.0), SIBLING, site=site)
        await undo_changes([change], RuntimeError("a later end failed"))
        assert _ports_on(host, site) == ({} if then is None else {SIBLING: then})

    @BOTH_WAYS
    @pytest.mark.parametrize("built", [True, False], ids=["built", "without its filters yet"])
    @pytest.mark.asyncio
    async def test_a_port_where_all_was_impaired(self, built: bool, site: Site, caplog) -> None:
        host = _host()
        change = await self._changed(host, site, None)
        await _clear(host, site=site)
        await _impair(host, L5, SIBLING, site=site)
        there = host.tree(IFB) if site is SITE else host
        if not built:
            there.filters.clear()
        qdisc = there.qdisc
        await undo_changes([change], RuntimeError("a later end failed"))
        assert (host.tree(IFB) if site is SITE else host).qdisc == qdisc
        assert f"{site.describe()} was not put back as it was" in "\n".join(_warnings(caplog))

    @BOTH_WAYS
    @SCOPES
    @pytest.mark.parametrize("before", [None, D50], ids=["nothing before", "a delay before"])
    @pytest.mark.asyncio
    async def test_what_took_the_place_of_its_own(
        self, before: ImpairmentParams | None, selector, site: Site, caplog
    ) -> None:
        """Somebody impaired the same again, once this change was verified."""
        host = _host()
        if before is not None:
            await _impair(host, before, selector, site=site)
        change = await self._changed(host, site, selector)
        await _impair(host, L5, selector, site=site)
        theirs = _tree_on(host, site)
        await undo_changes([change], RuntimeError("a later end failed"))
        assert _tree_on(host, site) == theirs
        assert f"{site.describe()} was not put back as it was" in "\n".join(_warnings(caplog))

    @BOTH_WAYS
    @SCOPES
    @pytest.mark.asyncio
    async def test_a_qdisc_under_ottos(self, selector, site: Site, caplog) -> None:
        host = _host()
        change = await self._changed(host, site, selector)
        child = "qdisc tbf 8002: parent {} rate 1Mbit burst 10Kb lat 50ms\n".format(
            "40:1" if selector else "6f74:1"
        )
        if site is SITE:
            host.tree(IFB).qdisc += child
        else:
            host.qdisc += child
        await undo_changes([change], RuntimeError("a later end failed"))
        there = host.tree(IFB).qdisc if site is SITE else host.qdisc
        assert child in there
        assert "a qdisc otto did not create" in "\n".join(_warnings(caplog))


class TestARollbackThatIsCutShort:
    @BOTH_WAYS
    @SCOPES
    @pytest.mark.parametrize("at", ["the read", "the write"])
    @pytest.mark.asyncio
    async def test_the_interface_and_what_clears_it_are_named(
        self, at: str, selector, site: Site, caplog, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The impair is cancelled, and the rollback hangs until its deadline."""
        host = _host()
        device = IFB if site is SITE else DEV
        policy = dataclasses.replace(invocation.current_policy(), teardown_deadline=0.0)

        async def hangs() -> None:
            await asyncio.Event().wait()

        async def cancelled() -> None:
            monkeypatch.setattr(invocation, "current_policy", lambda: policy)
            does = "show" if at == "the read" else "del"
            text = f"tc qdisc {does} dev {device}"
            host.timers.meanwhile(text, hangs)
            task.cancel()
            await asyncio.sleep(0)

        verified = f"tc qdisc show dev {device}"
        host.timers.when(
            "netem loss 100%", lambda: host.timers.meanwhile(verified, cancelled), after=True
        )
        task = asyncio.ensure_future(_impair(host, LOST, selector, site=site))
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _tree_on(host, site).kind != "clean", "the premise"
        said = "\n".join(_warnings(caplog))
        assert f"putting {site.describe()} back was cut short" in said
        port = " --port 5201 --proto tcp" if selector else ""
        assert f"'otto link repair edge{port}' (both directions)" in said
