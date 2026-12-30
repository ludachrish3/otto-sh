"""What the warning tells a person to do after a rollback, for every state it can find.

Every text is spelled out. The rollback asks for it with what it read last.
"""

import pytest

from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, ScopedState, Selector
from otto.link.receive import HookKind, ReceiveSide
from otto.link.rollback import cut_short, ends_timers, not_known, what_is_left
from otto.link.roots import RootKind
from otto.link.site import Site, SiteOwner
from otto.link.sitecore import SiteChange, SiteView, TreeOutputs

from ._timer_host import TimerHost

DEV, IFB = "eth1", "ottoifb2"
PORT = Selector(port=5201, proto="tcp")
DNS = Selector(port=53, proto="udp")
D20, D50 = ImpairmentParams(delay_ms=20.0), ImpairmentParams(delay_ms=50.0)
WHOLE = ScopedState.whole_link(params=D50)
ONE = ScopedState.from_selectors(selectors={PORT: (4, D50)})
CLEAN = ScopedState.clean()
FOREIGN = ScopedState.foreign()

SHOWN = "; 'tc qdisc show dev eth1' on test1 shows what is there"
UNREAD = f". otto cannot read what is there now: it may still be impaired{SHOWN}"
UNREAD_IN = UNREAD.replace("dev eth1", "dev ottoifb2")
UNDER = f". A qdisc otto did not create is under otto's, and a repair would remove it too{SHOWN}"
UNDER_IN = UNDER.replace("dev eth1", "dev ottoifb2")
ALL = "; run 'otto link repair edge' (both directions), which clears every port there"
ALL_AND_PORTS = ALL.replace("every port there", "every other port there too")
THIS = "; 'otto link repair edge --port 5201 --proto tcp' (both directions) clears 5201/tcp"
EVERYTHING = "; all traffic there is impaired now"
LOOK = "; look with 'otto link list'"


def _view(root: RootKind, state: ScopedState, way: Way, *, feeds: bool = True) -> SiteView:
    outputs = TreeOutputs("", "", state, root, plain=True)
    if way is Way.OUT:
        return SiteView(state, DEV, None, outputs)
    side = ReceiveSide(hook=HookKind.OURS if feeds else HookKind.NONE, device=IFB, feeds=feeds)
    return SiteView(state, IFB, side, outputs)


class _LabHost(TimerHost):
    """A host with the verbs of its own, as every host of a lab has."""

    async def repair(self) -> None:
        raise AssertionError("no text repairs anything")


def _change(
    way: Way, asked: Selector | None, prior: SiteView, host: TimerHost | None = None
) -> SiteChange:
    owner = SiteOwner("edge", "edge", "a->b")
    return SiteChange(
        host or TimerHost(), NetEmImpairer(), Site("test1", DEV, way), owner, asked, prior=prior
    )


@pytest.mark.parametrize("root", list(RootKind), ids=lambda root: root.name)
def test_every_root_has_its_text(root: RootKind) -> None:
    """Nothing was impaired before, so whatever is there now is new.

    On a device of otto's own, a root without its mark reads as one otto cannot read.
    """
    whole = (EVERYTHING + ALL, EVERYTHING + ALL_AND_PORTS)
    # sent: whole, one port; received: whole, one port
    texts = {
        RootKind.NONE: (SHOWN, SHOWN, ALL, ALL_AND_PORTS),
        RootKind.OURS: (EVERYTHING + ALL, THIS, EVERYTHING + ALL, THIS),
        RootKind.EMPTY: (SHOWN, SHOWN, ALL, ALL_AND_PORTS),
        RootKind.PARTS: (UNREAD, UNREAD, UNREAD_IN, UNREAD_IN),
        RootKind.UNSURE: (UNREAD, UNREAD, UNREAD_IN, UNREAD_IN),
        RootKind.UNMARKED: (*whole, UNREAD_IN, UNREAD_IN),
        RootKind.SHARED: (UNDER, UNDER, UNDER_IN, UNDER_IN),
        RootKind.ALTERED: (UNREAD, UNREAD, UNREAD_IN, UNREAD_IN),
        RootKind.FOREIGN: (UNREAD, UNREAD, UNREAD_IN, UNREAD_IN),
    }
    said = []
    for way in Way.OUT, Way.IN:
        for asked in None, PORT:
            state = {
                RootKind.NONE: CLEAN,
                RootKind.OURS: ONE if asked else WHOLE,
                RootKind.EMPTY: ScopedState.clean(guard=Guard()) if way is Way.IN else CLEAN,
                RootKind.UNMARKED: WHOLE if way is Way.OUT else FOREIGN,
                RootKind.SHARED: WHOLE,
            }.get(root, FOREIGN)
            prior = _view(RootKind.NONE, CLEAN, way)
            said.append(what_is_left(_change(way, asked, prior), prior, _view(root, state, way)))
    assert tuple(said) == texts[root]


GUARD = Guard(source_ports=frozenset({22}))
BOTH = ScopedState.from_selectors(selectors={PORT: (4, D50), DNS: (5, D20)})
JUST_DNS = ScopedState.from_selectors(selectors={DNS: (5, D20)})


@pytest.mark.parametrize(
    ("asked", "before", "now", "text"),
    [
        (None, WHOLE, CLEAN, ". Nothing is impaired there any more"),
        (None, WHOLE, WHOLE, EVERYTHING + ALL),
        (PORT, BOTH, WHOLE, EVERYTHING + ALL_AND_PORTS),
        (PORT, ONE, CLEAN, ". 5201/tcp is not impaired any more"),
        (PORT, ONE, ONE, SHOWN),
        (PORT, BOTH, JUST_DNS, ". 5201/tcp is not impaired as before"),
        (
            PORT,
            BOTH,
            CLEAN,
            (
                ". 53/udp, 5201/tcp are not impaired any more; an expire timer of 53/udp may "
                "still run: 'otto link repair edge --port 53 --proto udp' (both directions) ends it"
            ),
        ),
        (PORT, JUST_DNS, BOTH, THIS),
        (None, CLEAN, ScopedState.clean(guard=GUARD), SHOWN),
        (
            PORT,
            BOTH,
            FOREIGN,
            ". otto cannot read what is there now: 5201/tcp, 53/udp may still be impaired" + SHOWN,
        ),
    ],
)
def test_what_was_there_before_is_never_advised_away(
    asked: Selector | None, before: ScopedState, now: ScopedState, text: str
) -> None:
    """Each row: what the change was asked for, what was there before, and what is there now."""
    kinds = {"clean": RootKind.NONE, "foreign": RootKind.PARTS}
    prior = _view(kinds.get(before.kind, RootKind.OURS), before, Way.OUT)
    root = RootKind.OURS if now.guard else kinds.get(now.kind, RootKind.OURS)
    change = _change(Way.OUT, asked, prior)
    assert what_is_left(change, prior, _view(root, now, Way.OUT)) == text


def test_a_state_that_is_not_known() -> None:
    """It is looked at first. What was there before this change is not to be cleared."""

    def said(way: Way, before: ScopedState, *, feeds: bool = True) -> str:
        root = RootKind.NONE if before.kind == "clean" else RootKind.OURS
        prior = _view(root, before, way, feeds=feeds)
        text = not_known(_change(way, PORT, prior), prior, "it failed", ValueError("no"))
        start = "it failed. otto does not know what is there now (no); look with 'otto link list'"
        assert text.startswith(start)
        return text.removeprefix(start)

    then = (
        ", and if anything of this is left, run "
        "'otto link repair edge --port 5201 --proto tcp' (both directions)"
    )
    assert said(Way.OUT, CLEAN) == said(Way.OUT, JUST_DNS) == said(Way.IN, JUST_DNS) == then
    assert said(Way.OUT, ONE) == said(Way.IN, ONE) == ""
    assert said(Way.IN, CLEAN, feeds=False) == (
        ", and if anything of this is left, run 'otto link repair edge' (both directions), "
        "which clears every other port there too"
    )


@pytest.mark.parametrize("way", list(Way))
@pytest.mark.parametrize("asked", [None, PORT], ids=["whole", "port"])
def test_the_command_names_the_interface_itself(asked: Selector | None, way: Way) -> None:
    """The route of a link can lead to another interface by the time somebody runs it."""
    prior = _view(RootKind.NONE, CLEAN, way)
    change = _change(way, asked, prior, _LabHost())
    port = "" if asked is None else " --port 5201 --proto tcp"
    command = f"'otto host test1 repair -i eth1 --direction {way.value}{port}'"
    look = "look with 'otto host test1 impairments'"
    every = "" if asked else ", which clears every port there"
    now = _view(RootKind.OURS, ONE if asked else WHOLE, way)
    said = [
        what_is_left(change, prior, now),
        not_known(change, prior, "it failed", ValueError("no")),
        cut_short(change),
        ends_timers(change, [9000]),
    ]
    assert all(command in text and "otto link" not in text for text in said)
    assert look in said[1]
    assert said[1].index(look) < said[1].index(command)
    assert said[1].endswith(f"{command}{every}")
    assert said[2].index(look) < said[2].index(command)
    assert ("every port there" in said[2]) is (asked is None)
    assert said[3] == f"run {command}{every}"


def test_a_root_without_the_mark_is_shown_and_not_repaired() -> None:
    """The host's own repair refuses it."""
    prior = _view(RootKind.NONE, CLEAN, Way.OUT)
    change = _change(Way.OUT, None, prior, _LabHost())
    said = what_is_left(change, prior, _view(RootKind.UNMARKED, WHOLE, Way.OUT))
    assert said.endswith(SHOWN)
    assert "otto host" not in said
