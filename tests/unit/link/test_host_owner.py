"""What changes when a host asks for a change of its own interface, and not a link."""

import functools
import re
from collections.abc import Callable
from typing import ClassVar

import pytest

from otto.host.errors import UnsupportedOnUserlandError
from otto.link.hostio import ImpairmentRefusedError
from otto.link.manage import impairer_for, launch_timer
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, Selector
from otto.link.protect import ProtectedTraffic
from otto.link.roots import Ownership
from otto.link.sentinel import ImpairTimer, parse_impair_timer, timer_sentinel
from otto.link.site import HostOwner, Site, SiteOwner, SiteRecord, host_repair_line
from otto.link.sitecore import SiteChange, clear_site, impair_site, impair_sites

from ._link_shared import HALF, UNMARKED
from ._receive_model import SECOND_FILTER, ReceiveHost
from ._timer_host import install_clock
from .test_change_as_it_is import DEV, FOREIGN, REFUSALS, _bed, _warnings, _whole

imp = NetEmImpairer()
IFB = "ottoifb2"
D50 = ImpairmentParams(delay_ms=50.0)
L5 = ImpairmentParams(loss_pct=5.0)
PORT = Selector(port=5201, proto="tcp")
SIBLING = Selector(port=53, proto="udp")
RANGE = Selector(port=5000, end=5010, side="dst")
SSH = Guard(source_ports=frozenset({22}))


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _change(
    host: ReceiveHost, way: Way, selector: Selector | None = None, guard: Guard | None = None
) -> SiteChange:
    site = Site("test1", DEV, way)
    protection = (
        None
        if guard is None
        else ProtectedTraffic(
            host_id="test1", netdev=DEV, legs=[], guard=guard, refusal=None, management=None
        )
    )
    return SiteChange(
        host,
        impairer_for(host),
        site,
        HostOwner(site),
        selector,
        protection,
        ownership=Ownership.MARK,
        complete=True,
    )


async def _impaired(way: Way, *selectors: Selector | None, expire: int | None = 600) -> ReceiveHost:
    host = ReceiveHost(id="test1")
    for selector in selectors:
        await impair_sites(
            [_change(host, way, selector)], D50, expire=expire, launch=launch_timer, made="done"
        )
    host.sudo_commands.clear()
    return host


####################
#  Its words
####################

SAID = {
    "an impairer that only sends": (
        Way.IN,
        (
            "refusing to impair what 'test1' receives on 'eth1.100': the host's impairer "
            "'sends-only' can only impair what it sends; impair only that with --direction out"
        ),
    ),
    "a device of somebody's with the name": (
        Way.IN,
        (
            "test1 has a device ottoifb2 otto did not create — otto needs that name for what "
            "eth1.100 receives"
        ),
    ),
    "a device that is down": (
        Way.IN,
        (
            "refusing to impair what test1 receives on eth1.100: otto's device ottoifb2 is down, "
            "so everything eth1.100 receives is lost; repair it with 'otto host test1 repair -i "
            "eth1.100 --direction in' first"
        ),
    ),
    "a hook of somebody's": (
        Way.IN,
        (
            "test1/eth1.100 has an ingress hook otto did not create — refusing to modify it; what "
            "test1 sends on eth1.100 can still be impaired with --direction out"
        ),
    ),
    "an empty hook": (
        Way.IN,
        (
            "test1/eth1.100 has an ingress hook otto did not create — refusing to modify it; what "
            "test1 sends on eth1.100 can still be impaired with --direction out. It is empty, so "
            "an otto that was killed may have left it: 'sudo tc qdisc del dev eth1.100 ingress' on "
            "test1 removes it"
        ),
    ),
    "a redirect to nothing": (
        Way.IN,
        (
            "test1/eth1.100 has an ingress hook otto did not create — refusing to modify it; what "
            "test1 sends on eth1.100 can still be impaired with --direction out. Its redirect "
            "points at a device that is gone, so it drops what eth1.100 receives: 'sudo tc qdisc "
            "del dev eth1.100 ingress' on test1 removes it"
        ),
    ),
    "a trial that is rejected": (
        Way.IN,
        (
            "refusing to impair what 'test1' receives on 'eth1.100': 'tc qdisc replace dev "
            "ottotry2 root handle 6f74: netem delay 1ms' did not succeed: scripted; impair only "
            "the direction it sends with --direction out"
        ),
    ),
    "ports, and all is asked": (
        Way.OUT,
        "test1/eth1.100 has port-scoped impairments — repair them first or impair with --port",
    ),
    "all, and a port is asked": (
        Way.OUT,
        "test1/eth1.100 has a whole-interface impairment — repair it first",
    ),
    "no band left": (
        Way.OUT,
        "test1/eth1.100 already has 8 port-scoped impairments (limit 8) — repair one first",
    ),
    "ports that overlap": (
        Way.OUT,
        (
            "5200:5205/tcp collides with 5201/tcp on test1/eth1.100: same scope, overlapping ports "
            "5201. Clear it first (otto host test1 repair -i eth1.100 --direction out --port 5201 "
            "--proto tcp), narrow it (--proto/--side on the CLI, proto/side on the API) so it "
            "nests inside 5201/tcp, or choose a non-overlapping range."
        ),
    ),
    "a qdisc of somebody's": (
        Way.OUT,
        (
            "test1/eth1.100 has a foreign qdisc otto did not create — refusing to modify it (clear "
            "it manually with tc if it is expendable)"
        ),
    ),
}
WITHOUT_MARK = (
    "test1/eth1.100 has a netem qdisc without otto's mark, so otto does not touch it from the "
    "host. An earlier release of otto may have placed it. If so, 'otto link repair <link>' clears "
    "it when a link places on eth1.100. That also removes every qdisc under it, whoever made it: "
    "'tc qdisc show dev eth1.100' on test1 shows them"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", REFUSALS)
async def test_what_a_host_owner_says(case: str) -> None:
    """The same refusals as a link's, each in the words of the host."""
    arrange, selector, _link = REFUSALS[case]
    way, said = SAID[case]
    _lab, host = _bed()
    arrange(host)
    with pytest.raises(ImpairmentRefusedError, match=re.escape(said)) as refused:
        await impair_site(_change(host, way, selector), D50, expire=None, launch=launch_timer)
    assert str(refused.value) == said


class TestARootWithoutTheMark:
    @pytest.mark.asyncio
    async def test_it_is_refused_with_what_may_clear_it(self) -> None:
        host = ReceiveHost(id="test1", qdisc=UNMARKED)
        with pytest.raises(ImpairmentRefusedError) as impair:
            await impair_site(_change(host, Way.OUT), D50, expire=None, launch=launch_timer)
        with pytest.raises(ImpairmentRefusedError) as repair:
            await clear_site(_change(host, Way.OUT))
        assert str(impair.value) == str(repair.value) == WITHOUT_MARK
        assert host.sudo_commands == []

    @pytest.mark.asyncio
    async def test_on_ottos_own_device_no_link_would_clear_it(self) -> None:
        host = ReceiveHost(id="test1")
        host.rx.install(IFB, DEV)
        host.tree(IFB).qdisc = UNMARKED
        with pytest.raises(ImpairmentRefusedError, match="ottoifb2 has a foreign qdisc"):
            await clear_site(_change(host, Way.IN))

    @pytest.mark.asyncio
    async def test_a_sweep_keeps_its_sentence(self) -> None:
        host, site = ReceiveHost(id="test1", qdisc=UNMARKED), Site("test1", DEV)
        sweep = SiteOwner(site.describe(), None, "", finds_timers=False)
        change = SiteChange(host, imp, site, sweep, ownership=Ownership.MARK, complete=True)
        with pytest.raises(ImpairmentRefusedError, match="has a foreign qdisc otto"):
            await clear_site(change)


def _in_part(device: str) -> str:
    way = "in" if device == IFB else "out"
    return (
        f"test1/{device} has part of a tree with otto's mark, and otto cannot tell whether the "
        f"rest is somebody else's, so it does not touch it. 'tc qdisc show dev {device}' and "
        f"'tc filter show dev {device}' show what is there. If all of it can go, run "
        f"'tc qdisc del dev {device} root' as root, and then "
        f"'otto host test1 repair -i {DEV} --direction {way}', which ends the expire timers"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("way", "device"), [(Way.OUT, DEV), (Way.IN, IFB)])
async def test_a_tree_that_is_ottos_in_part_is_refused_with_what_removes_it(
    way: Way, device: str
) -> None:
    host = ReceiveHost(id="test1", qdisc=HALF if way is Way.OUT else "")
    if way is Way.IN:
        host.rx.install(IFB, DEV)
        host.tree(IFB).qdisc = HALF
    with pytest.raises(ImpairmentRefusedError) as impair:
        await impair_site(_change(host, way), D50, expire=None, launch=launch_timer)
    with pytest.raises(ImpairmentRefusedError) as repair:
        await clear_site(_change(host, way))
    assert str(impair.value) == str(repair.value) == _in_part(device)
    assert host.sudo_commands == []


@pytest.mark.asyncio
async def test_a_whole_impairment_is_repaired_without_a_port() -> None:
    _lab, host = _bed()
    _whole(host)
    with pytest.raises(ImpairmentRefusedError) as refused:
        await clear_site(_change(host, Way.OUT, PORT))
    assert str(refused.value) == (
        "test1/eth1.100 has a whole-interface impairment — repair it without --port"
    )


@pytest.mark.asyncio
async def test_a_host_without_bash_is_told_how_to_do_without_a_timer() -> None:
    host = ReceiveHost(id="test1", has_bash=False)
    instead = f"repair it with '{host_repair_line('test1', DEV)}'"
    launch = functools.partial(launch_timer, instead=instead)
    with pytest.raises(UnsupportedOnUserlandError) as refused:
        await impair_sites([_change(host, Way.OUT)], D50, expire=60, launch=launch, made="done")
    assert (
        "Impair without `--expire` and repair it with 'otto host test1 repair -i eth1.100' when "
        "you are done"
    ) in str(refused.value)
    assert host.qdisc == ""


@pytest.mark.parametrize(
    ("netdev", "way", "selector", "line"),
    [
        ("eth1", None, None, "otto host test1 repair -i eth1"),
        ("eth1", Way.OUT, None, "otto host test1 repair -i eth1 --direction out"),
        (
            "eth1",
            Way.IN,
            PORT,
            "otto host test1 repair -i eth1 --direction in --port 5201 --proto tcp",
        ),
        (
            "eth1",
            Way.IN,
            RANGE,
            "otto host test1 repair -i eth1 --direction in --port 5000:5010 --side dst",
        ),
        ("a b", None, None, "otto host test1 repair -i 'a b'"),
        ("-x", None, None, "otto host test1 repair --interface=-x"),
        ("-x y", Way.OUT, None, "otto host test1 repair '--interface=-x y' --direction out"),
    ],
)
def test_the_repair_line(
    netdev: str, way: Way | None, selector: Selector | None, line: str
) -> None:
    assert host_repair_line("test1", netdev, way, selector) == line


def test_what_the_rest_of_a_text_asks() -> None:
    owner = HostOwner(Site("test1", "eth1", Way.IN))
    assert owner.look_line == "otto host test1 impairments"
    assert owner.repair_line(PORT) == (
        "otto host test1 repair -i eth1 --direction in --port 5201 --proto tcp"
    )
    assert (owner.both_ways, owner.finds_timers) == ("", True)


####################
#  Its timers
####################


@pytest.mark.parametrize("way", Way)
@pytest.mark.parametrize("selector", [None, PORT, RANGE], ids=["whole", "a port", "a range"])
def test_a_host_timer_is_v4_both_ways_and_reads_back(way: Way, selector: Selector | None) -> None:
    tag = timer_sentinel("test1", "eth1", selector, way, names_way=True)
    assert tag.startswith(f"otto-impair:v4:{way.value}:test1:eth1:")
    assert parse_impair_timer(7, tag) == ImpairTimer(7, "test1", "eth1", selector, way)


@pytest.mark.asyncio
@pytest.mark.parametrize("way", Way)
async def test_a_change_starts_such_a_timer(way: Way) -> None:
    host = await _impaired(way, PORT)
    [launch] = [command for command in host.commands if "exec -a" in command]
    assert f"otto-impair:v4:{way.value}:test1:{DEV}:5201::tcp:" in launch


####################
#  What the records say
####################


@pytest.mark.asyncio
@pytest.mark.parametrize("became", ["none", "seen", "done"])
async def test_the_record_says_what_became_of_the_timer(became: str) -> None:
    host = ReceiveHost(id="test1")
    if became == "done":
        host.timers.when("exec -a", lambda: host.timers.fire(host.timers.newest()), after=True)
    [record] = await impair_sites(
        [_change(host, Way.OUT)],
        D50,
        expire=None if became == "none" else 600,
        launch=launch_timer,
        made="done",
    )
    timer = {"none": None, "seen": 9000, "done": 0}[became]
    assert record == SiteRecord("test1", DEV, Way.OUT, D50, timer=timer)


FOREIGN_THERE = f"{IFB} has a qdisc otto did not create"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("served", "tree", "kept"),
    [
        (True, "", False),
        (False, "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n", False),
        (False, "", False),
        (False, FOREIGN, True),
    ],
    ids=["empty", "detached tree", "half an install", "foreign root, detached"],
)
async def test_a_port_repair_says_what_keeps_the_device(
    served: bool, tree: str, kept: bool
) -> None:
    host = ReceiveHost(id="test1")
    host.rx.install(IFB, DEV) if served else host.rx.add(IFB)
    host.tree(IFB).qdisc = tree
    outcome = await clear_site(_change(host, Way.IN, PORT))
    assert (IFB in outcome.kept) == kept
    assert kept or outcome.kept == "a repair without --port removes it"
    assert host.sudo_commands == []
    assert not outcome.cleared


@pytest.mark.asyncio
async def test_a_hook_of_somebodys_keeps_the_device_from_every_repair() -> None:
    host = ReceiveHost(id="test1")
    host.rx.add(IFB)
    host.rx.hooks[DEV], host.rx.foreign[DEV] = [], SECOND_FILTER
    outcome = await clear_site(_change(host, Way.IN, PORT))
    assert outcome.kept == (
        "eth1.100 has an ingress hook otto did not create, which may send packets to it"
    )


####################
#  A guard that nobody asks for now
####################


class NoGuard(NetEmImpairer):
    """One that can read and clear a guard, and cannot build one."""

    supports_guard: ClassVar[bool] = False


REFUSED = "NoGuard cannot build a guard, so it cannot build a guarded state"


async def _guarded(*selectors: Selector) -> ReceiveHost:
    host = ReceiveHost(id="test1")
    for selector in selectors or (None,):
        change = _change(host, Way.OUT, selector, SSH)
        await impair_sites([change], D50, expire=600, launch=launch_timer, made="done")
    host.sudo_commands.clear()
    host.timers.signals.clear()
    return host


def _unguarded(change: SiteChange) -> SiteChange:
    change.impairer = NoGuard()
    return change


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["a merge without protection", "a port repair beside a port"])
async def test_a_guard_the_impairer_cannot_build_is_refused(case: str, caplog) -> None:
    """The tree has a guard, which every tree that takes its place has to have again."""
    merge = case.startswith("a merge")
    host = await _guarded() if merge else await _guarded(PORT, SIBLING)
    before = (host.qdisc, list(host.filters), host.timers.running())
    running: Callable[[], object]
    if merge:
        change = _unguarded(_change(host, Way.OUT))
        running = functools.partial(
            impair_sites, [change], L5, expire=None, launch=launch_timer, made="done"
        )
    else:
        running = functools.partial(clear_site, _unguarded(_change(host, Way.OUT, PORT)))
    with pytest.raises(ImpairmentRefusedError, match=f"^{REFUSED}$"):
        await running()
    assert (host.qdisc, host.filters, host.timers.running()) == before
    assert not [command for command in host.sudo_commands if command.startswith("tc ")]
    assert _warnings(caplog) == []


@pytest.mark.asyncio
async def test_an_unchanged_guarded_port_needs_no_guard_support() -> None:
    host = await _guarded(PORT)
    change = _unguarded(_change(host, Way.OUT, PORT))
    [record] = await impair_sites([change], D50, expire=None, launch=launch_timer, made="done")
    assert record.params == D50
    assert not [command for command in host.sudo_commands if command.startswith("tc ")]
