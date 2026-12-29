"""Otto's ``ifb`` devices and the redirect to them: read, judged, installed and removed.

The parser and the shell text of an expire timer are judged against the same
captures of real hosts (``data/receive``), so they cannot disagree about what
otto may remove.
"""

import asyncio
import contextlib
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from otto.link.commands import selector_clear_script, whole_clear_script
from otto.link.hostio import LinkCommandFailedError, LinkHostUnreachableError
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import ScopedState, Selector
from otto.link.placement import parse_ip_link
from otto.link.receive import (
    IFB_ADDRESS,
    CommandRejectedError,
    HookKind,
    OwnDevice,
    ReceiveSide,
    ReceiveUnsupportedError,
    device_commands,
    device_removal_command,
    ensure_filters_readable,
    ensure_receive_works,
    hook_removal_command,
    ifb_name,
    is_reserved_name,
    own_devices,
    owns_root,
    parse_receive_side,
    qdiscs_by_device,
    read_links,
    read_receive_side,
    redirect_commands,
    removal_script,
)
from otto.link.site import Site, SiteOwner
from otto.link.sitecore import SiteChange, clear_site
from otto.result import CommandResult, Status
from tests._fixtures.ip_link import LINK_LO, link_line

from ._receive_model import (
    BPF,
    HOOK_LINE,
    LEGACY_FW,
    LEGACY_ROUTE,
    ROUTE,
    SECOND_FILTER,
    ReceiveHost,
    bpf_redirect_text,
    cuts,
    redirect_text,
    trial_commands,
)
from ._tc_render import GUARDED_ROOT_LINE, with_device
from ._timer_host import install_clock

imp = NetEmImpairer()
DEV = "eth1.100"
IFB = "ottoifb2"
TRIAL = "ottotry2"
WHOLE_HOST = (
    "qdisc noqueue 0: dev lo root refcnt 2 \n"
    "qdisc prio 1: dev eth2 root refcnt 2 bands 3 priomap 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1\n"
    "qdisc netem 20: dev eth2 parent 1:2 limit 1000 delay 50ms\n"
    "qdisc clsact ffff: dev eth2 parent ffff:fff1 \n"
    "qdisc netem 6f74: dev eth2.999 root refcnt 2 limit 1000 delay 50ms\n"
    "qdisc mqprio 8001: dev eth3 root tc 2 map 0 1 \n"
    "             queues:(0:0) (1:1) \n"
)
FOREIGN_TREE = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def test_the_qdiscs_of_a_whole_host_are_told_apart() -> None:
    """Without ``dev <name>`` a line is what the read of that one interface prints."""
    found = qdiscs_by_device(WHOLE_HOST)
    assert list(found) == ["lo", "eth2", "eth2.999", "eth3"]
    assert found["lo"] == "qdisc noqueue 0: root refcnt 2 \n"
    assert found["eth2"] == (
        GUARDED_ROOT_LINE
        + "qdisc netem 20: parent 1:2 limit 1000 delay 50ms\n"
        + "qdisc clsact ffff: parent ffff:fff1 \n"
    )
    assert found["eth2.999"] == "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
    assert found["eth3"].endswith("queues:(0:0) (1:1) \n")
    assert "".join(with_device(text, dev) for dev, text in found.items()) == WHOLE_HOST


def test_an_interface_name_may_hold_an_at_sign() -> None:
    """``tc`` prints names as they are; only ``ip`` puts ``@<lower device>`` behind one."""
    clean, marked = "qdisc noqueue 0: root refcnt 2 \n", "qdisc netem 6f74: root refcnt 2\n"
    text = with_device(clean, "data") + with_device(marked, "data@blue")
    assert qdiscs_by_device(text) == {"data": clean, "data@blue": marked}


@pytest.mark.parametrize("space", ["\u2003", "\u2028", "\x85"])
def test_an_interface_name_may_hold_a_space_that_is_not_ascii(space: str) -> None:
    """Linux refuses only ASCII white space in a name."""
    marked = "qdisc netem 6f74: root refcnt 2\n"
    text = with_device(marked, f"a{space}b")
    assert qdiscs_by_device(text) == {f"a{space}b": marked}


@pytest.mark.parametrize(
    ("name", "reserved"),
    [
        ("lo", True),
        ("ottoifb4", True),
        ("ottotry12", True),
        ("ocka1b2c3", True),
        ("if17", True),
        ("if17up", True),
        ("if+17", True),
        ("ifb0", False),
        ("ottoifb", False),
        ("ottoifb04", False),
        ("ocka1b2c3p", False),
        ("ockham", False),
        ("eth0", False),
        ("lo1", False),
    ],
)
def test_names_of_ottos_own_and_names_tc_takes_for_an_index_are_reserved(
    name: str, reserved: bool
) -> None:
    assert is_reserved_name(name) is reserved


####################
#  What real hosts printed
####################

DATA = Path(__file__).parent / "data" / "receive"
USERLANDS = ["iproute2-6.1.0", "iproute2-ss170501"]
CAPTURED_DEV = "omeas0"


@dataclass
class Captured:
    """One state of a host, as its three reads printed it."""

    qdisc: str
    filters: str
    links: str
    device: str = ""


def _captures(userland: str) -> dict[str, Captured]:
    """The captured states, with the device named and marked as otto does now.

    The texts were captured with another name and mark on the device
    (``ottoifb0``, and an alias in place of the address). Only those are
    changed here, and the bed test sees the present ones printed.
    """
    text = (DATA / f"{userland}.txt").read_text()
    found = {}
    for section in re.split(r"(?m)^=== STATE ", text)[1:]:
        name, _, body = section.partition("\n")
        captured = Captured(*re.findall(r"(?ms)^\$ [^\n]*\n(.*?)^\[rc=0\]$", body))
        links = re.sub(
            r"(ottoifb0: .*link/ether )\S+( brd \S+)\\    alias \S+",
            rf"\g<1>{IFB_ADDRESS}\g<2>",
            captured.links,
        )
        device = ifb_name(parse_ip_link(links)[CAPTURED_DEV].index)
        found[name] = Captured(
            captured.qdisc,
            captured.filters.replace("ottoifb0", device),
            links.replace("ottoifb0", device),
            device,
        )
    return found


HOST_SCANS = Path(__file__).parent / "data" / "host_scan"


@pytest.mark.parametrize("userland", USERLANDS)
def test_a_captured_host_is_taken_apart_and_judged_by_its_marks(userland: str) -> None:
    """What the read of all says of an interface is what the read of that one says."""
    text = (HOST_SCANS / f"{userland}.txt").read_text()
    [whole] = re.findall(r"(?ms)^\$ tc qdisc show\n(.*?)^\[rc=0\]$", text)
    found = qdiscs_by_device(whole)
    alone = re.findall(
        r"(?ms)^\$ tc qdisc show dev (\S+)\n(.*?)^\[rc=0\]\n\$ tc filter[^\n]*\n(.*?)^\[rc=0\]$",
        text,
    )
    assert {name: found[name] for name, _, _ in alone} == {name: q for name, q, _ in alone}

    judged = {
        name: imp.parse_scoped(qdisc_output=qdisc, filter_output=filters)
        for name, qdisc, filters in alone
    }
    candidates = [name for name, qdisc, _ in alone if owns_root(imp, qdisc)]
    ottos = ["mwhole", "mscoped", "mguarded", "mguard", "mclsact", "mvlan.99", "-mdash"]
    # A `prio 1:` root is a candidate, and only its own read shows whether otto marked it.
    assert sorted(candidates) == sorted([*ottos, "mempty", "mprio"])
    assert judged["mempty"] == ScopedState.clean()
    assert judged["mprio"] == ScopedState.foreign()
    assert {name: judged[name].kind for name in ottos} == {
        "mwhole": "whole",
        "mscoped": "scoped",
        "mguarded": "whole",
        "mguard": "clean",
        "mclsact": "scoped",
        "mvlan.99": "whole",
        "-mdash": "whole",
    }
    assert [name for name in judged if judged[name].guard is not None] == ["mguarded", "mguard"]
    assert judged["mscoped"].selectors.keys() == judged["mclsact"].selectors.keys()
    assert len(alone) == 11, "the premise: every device of the capture was compared"


CASES = [
    # state, kind of hook, whether otto's device is there, whether a filter sends packets to it
    ("no ingress", HookKind.NONE, False, False),
    ("device only", HookKind.NONE, True, False),
    ("ingress without a filter", HookKind.EMPTY, True, False),
    ("installed", HookKind.OURS, True, True),
    ("our redirect and a second filter", HookKind.FOREIGN, True, True),
    ("two actions on one filter", HookKind.FOREIGN, True, True),
    ("redirect in chain 1", HookKind.FOREIGN, True, True),
    ("mirror", HookKind.FOREIGN, True, True),
    ("redirect of one port only", HookKind.FOREIGN, True, True),
    ("device with another address", HookKind.FOREIGN, False, False),
    ("clsact", HookKind.FOREIGN, False, False),
    ("redirect to a device that is gone", HookKind.FOREIGN, False, False),
]


def _parse(state: Captured, netdev: str = CAPTURED_DEV) -> ReceiveSide:
    return parse_receive_side(
        netdev,
        parse_ip_link(state.links),
        qdisc_output=state.qdisc,
        filter_output=state.filters,
    )


@pytest.mark.parametrize("userland", USERLANDS)
class TestEachKindAsRealHostsPrintIt:
    def test_every_captured_state_is_judged_here(self, userland: str) -> None:
        assert list(_captures(userland)) == [case[0] for case in CASES]

    @pytest.mark.parametrize(("state", "kind", "there", "feeds"), CASES)
    def test_the_kind(self, userland, state, kind, there, feeds) -> None:
        captured = _captures(userland)[state]
        side = _parse(captured)
        assert (side.hook, side.device) == (kind, captured.device)
        assert (side.info is not None, side.feeds) == (there, feeds)
        assert side.takes_all == (state in ("installed", "our redirect and a second filter"))
        assert side.gone == ("gone" in state)
        assert side.clsact == (state == "clsact")
        assert side.taken == (state == "device with another address"), "it has another address"

    def test_a_copy_to_a_device_that_is_gone_drops_nothing(self, userland) -> None:
        state = _captures(userland)["redirect to a device that is gone"]
        state.filters = state.filters.replace("Redirect", "Mirror")
        assert "Mirror to device *" in state.filters
        side = _parse(state)
        assert (side.hook, side.gone) == (HookKind.FOREIGN, False)

    def test_a_redirect_to_another_interfaces_device_is_not_this_ones(self, userland) -> None:
        state = _captures(userland)["installed"]
        links, filters = (
            text.replace(state.device, "ottoifb77") for text in (state.links, state.filters)
        )
        side = _parse(Captured(state.qdisc, filters, links))
        assert (side.hook, side.info, side.feeds) == (HookKind.FOREIGN, None, False)


####################
#  Names and marks
####################


def test_the_name_holds_the_index_of_the_interface() -> None:
    assert ifb_name(7) == "ottoifb7"
    assert len(ifb_name(99_999_999)) == 15, "the longest name a device can have"
    for index in (0, 100_000_000):
        with pytest.raises(ValueError, match=f"index {index} does not fit"):
            ifb_name(index)


def test_the_commands_of_an_install() -> None:
    assert device_commands("ottoifb12") == [
        "ip link add ottoifb12 address 02:6f:74:74:6f:01 type ifb",
        "ip link set dev ottoifb12 up",
    ]
    assert redirect_commands(DEV, IFB) == [
        "tc qdisc add dev eth1.100 handle ffff: ingress",
        (
            "tc filter add dev eth1.100 parent ffff: pref 1 protocol all u32 match u32 0 0 "
            "action mirred egress redirect dev ottoifb2"
        ),
    ]
    assert hook_removal_command(DEV) == "tc qdisc del dev eth1.100 ingress"
    assert device_removal_command(IFB) == "ip link del dev ottoifb2"


def test_which_devices_are_ottos_and_what_each_one_serves() -> None:
    """The index is the interface's own, and never the one of what it is stacked on."""
    links = parse_ip_link(
        LINK_LO
        + link_line(2, "eth1")
        + link_line(12, "eth1.7@eth1")
        + link_line(20, "ottoifb2", address=IFB_ADDRESS)
        + link_line(21, "ottoifb12", address=IFB_ADDRESS)
        + link_line(22, "ottotry2", address=IFB_ADDRESS)
        + link_line(23, "ottoifb99", address=IFB_ADDRESS)  # no interface has this index
        + link_line(24, "ottoifb1")  # somebody else's address
        + link_line(25, "ottoifb02", address=IFB_ADDRESS)  # no name otto gives
        + link_line(26, "ottoifb123456789", address=IFB_ADDRESS)
        + link_line(27, "ifb0", address=IFB_ADDRESS)
    )
    assert own_devices(links) == [
        OwnDevice("ottoifb2", "eth1", trial=False),
        OwnDevice("ottoifb12", "eth1.7", trial=False),
        OwnDevice("ottotry2", "eth1", trial=True),
        OwnDevice("ottoifb99", None, trial=False),
    ]
    assert [own.index for own in own_devices(links)] == [20, 21, 22, 23]


####################
#  The shell text of an expire timer
####################

_STUB = """#!/bin/sh
said="$(basename "$0") $*"
echo "$said" >> "$STUB_DIR/log"
n=$(grep -Fxc -- "$said" "$STUB_DIR/log")
failed=0
[ "$STUB_FAIL" = "$n $said" ] && failed=1
answer="$STUB_DIR/$(echo "$said" | tr ' /:' '___').$n"
[ -f "$answer.err" ] && /bin/cat "$answer.err" >&2
[ -f "$answer" ] || answer="${answer%.*}"
[ -f "$answer" ] && /bin/cat "$answer"
exit $failed
"""
"""``tc``, ``ip`` and ``cat``: log the call, print the answer file for it, and fail when told
to, after a good answer: only the exit status shows that it is not the whole one."""

DEFAULT_ROOT = "qdisc fq_codel 0: root refcnt 2 limit 10240p\n"


class Shell:
    """Runs one of otto's scripts under a real shell, with ``tc``, ``ip`` and ``cat`` stubbed."""

    def __init__(self, tmp_path: Path, name: str) -> None:
        self.dir = tmp_path
        self.name = name
        for command in ("tc", "ip", "cat"):
            stub = tmp_path / command
            stub.write_text(_STUB)
            stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

    def answer(self, command: str, output: str, *, nth: int | None = None) -> None:
        """Print *output* for *command*, or only the *nth* time it runs."""
        name = re.sub(r"[ /:]", "_", command) + ("" if nth is None else f".{nth}")
        (self.dir / name).write_text(output)

    def complain(self, command: str, output: str, *, nth: int) -> None:
        """Print *output* on the standard error the *nth* time *command* runs."""
        (self.dir / f"{re.sub(r'[ /:]', '_', command)}.{nth}.err").write_text(output)

    def run(self, script: str, *, fail: str = "") -> list[str]:
        """Return the commands *script* ran that change something."""
        (self.dir / "log").unlink(missing_ok=True)
        env = {
            **os.environ,
            "PATH": f"{self.dir}:{os.environ['PATH']}",
            "STUB_DIR": str(self.dir),
            "STUB_FAIL": fail,
        }
        subprocess.run([self.name, "-c", script], env=env, check=False, timeout=30)
        log = (self.dir / "log").read_text().splitlines()
        return [line for line in log if " show " not in line and not line.startswith("cat ")]

    def stage(self, state: Captured, *, tree: str = DEFAULT_ROOT) -> None:
        """Answer as a host in *state*, with *tree* on the device."""
        info = parse_ip_link(state.links).get(state.device)
        self.answer(f"tc qdisc show dev {CAPTURED_DEV}", state.qdisc)
        self.answer(f"tc filter show dev {CAPTURED_DEV} parent ffff:", state.filters)
        self.answer(f"tc qdisc show dev {state.device}", tree)
        self.answer(_address_read(state.device), "" if info is None else f"{info.address}\n")


def _address_read(device: str) -> str:
    return f"cat /sys/class/net/{device}/address"


@pytest.fixture(params=["sh", "bash"])
def shell(tmp_path: Path, request: pytest.FixtureRequest) -> Shell:
    """A timer runs in ``bash``. The text is plain ``sh`` all the same."""
    return Shell(tmp_path, request.param)


def _taken_away(device: str) -> list[str]:
    return [hook_removal_command(CAPTURED_DEV), device_removal_command(device)]


WHOLE_TREE = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"


@pytest.mark.parametrize("userland", USERLANDS)
class TestTheRemovalScript:
    @pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
    def test_a_whole_clear_does_what_the_parser_says(self, userland, case, shell) -> None:
        """Otto's tree goes from otto's device whatever the hook is, and the rest only if ours."""
        name, kind, there, _feeds = case
        state = _captures(userland)[name]
        shell.stage(state)
        shell.answer(f"tc qdisc show dev {state.device}", WHOLE_TREE, nth=1)
        cleared = [imp.clear_command(state.device)] if there else []
        expected = cleared + (_taken_away(state.device) if kind is HookKind.OURS else [])
        assert shell.run(whole_clear_script(imp, state.device, source=CAPTURED_DEV)) == expected

    def test_a_tree_or_somebody_elses_hook_on_the_device_keeps_all_of_it(
        self, userland, shell
    ) -> None:
        state = _captures(userland)["installed"]
        for tree in (
            FOREIGN_TREE,
            WHOLE_TREE,
            DEFAULT_ROOT + HOOK_LINE,
            DEFAULT_ROOT + "qdisc clsact ffff: parent ffff:fff1 \n",
        ):
            shell.stage(state, tree=tree)
            assert shell.run(removal_script(CAPTURED_DEV, state.device)) == [], tree

    def test_a_read_that_fails_stops_it(self, userland, shell) -> None:
        state = _captures(userland)["installed"]
        shell.stage(state)
        script = removal_script(CAPTURED_DEV, state.device)
        for command in (
            f"tc qdisc show dev {state.device}",
            f"tc qdisc show dev {CAPTURED_DEV}",
            f"tc filter show dev {CAPTURED_DEV} parent ffff:",
        ):
            assert shell.run(script, fail=f"1 {command}") == [], command

    def test_the_device_goes_only_after_the_hook(self, userland, shell) -> None:
        state = _captures(userland)["installed"]
        shell.stage(state)
        script = removal_script(CAPTURED_DEV, state.device)
        hook = hook_removal_command(CAPTURED_DEV)
        assert shell.run(script, fail=f"1 {hook}") == [hook]


ROOT = "qdisc prio 1: root refcnt 2 bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"
LEAF_4 = "qdisc netem 40: parent 1:4 limit 1000 delay 50ms\n"
LEAF_5 = "qdisc netem 50: parent 1:5 limit 1000 delay 7ms\n"
SELECTOR = Selector(port=5201, proto="tcp", side="dst")
IFB_THERE = "ottoifb3"
"""The device of the captured interface in the first userland's captures."""


class TestTheWholeScriptsOfATimer:
    """The tree goes first, whoever else uses the hook, and only while it is otto's."""

    CLEAR = imp.clear_command(IFB_THERE)
    OWN_BAND = imp.scoped_clear_selector_commands(netdev=IFB_THERE, band=4, selector=SELECTOR)

    @staticmethod
    def _state(name: str) -> Captured:
        return _captures(USERLANDS[0])[name]

    def _whole(self) -> str:
        return whole_clear_script(imp, IFB_THERE, source=CAPTURED_DEV)

    def _port(self) -> str:
        return selector_clear_script(imp, IFB_THERE, band=4, selector=SELECTOR, source=CAPTURED_DEV)

    def test_the_whole_link_clear(self, shell) -> None:
        shell.stage(self._state("installed"))
        shell.answer(f"tc qdisc show dev {IFB_THERE}", WHOLE_TREE, nth=1)
        assert shell.run(self._whole()) == [self.CLEAR, *_taken_away(IFB_THERE)]

    def test_a_first_read_that_fails_clears_nothing(self, shell) -> None:
        shell.stage(self._state("installed"), tree=WHOLE_TREE)
        for command in (_address_read(IFB_THERE), f"tc qdisc show dev {IFB_THERE}"):
            for script in (self._whole(), self._port()):
                assert shell.run(script, fail=f"1 {command}") == [], command

    def test_a_second_filter_keeps_the_hook_and_not_the_impairment(self, shell) -> None:
        shell.stage(self._state("our redirect and a second filter"))
        shell.answer(f"tc qdisc show dev {IFB_THERE}", WHOLE_TREE, nth=1)
        assert shell.run(self._whole()) == [self.CLEAR]
        shell.answer(f"tc qdisc show dev {IFB_THERE}", ROOT + LEAF_4, nth=1)
        shell.answer(f"tc qdisc show dev {IFB_THERE}", ROOT, nth=2)
        assert shell.run(self._port()) == [*self.OWN_BAND, self.CLEAR]

    def test_somebody_elses_tree_or_device_is_left_alone(self, shell) -> None:
        for state, tree in (
            ("installed", FOREIGN_TREE),
            ("device with another address", WHOLE_TREE),
        ):
            shell.stage(self._state(state), tree=tree)
            assert shell.run(self._whole()) == [], state
            assert shell.run(self._port()) == [], state

    def test_an_address_that_only_begins_like_ottos_is_not_ottos(self, shell) -> None:
        shell.stage(self._state("installed"), tree=WHOLE_TREE)
        shell.answer(_address_read(IFB_THERE), f"{IFB_ADDRESS}:00:00\n")
        assert shell.run(self._whole()) == []

    def test_the_last_selector_takes_everything_along(self, shell) -> None:
        shell.stage(self._state("installed"))
        shell.answer(f"tc qdisc show dev {IFB_THERE}", ROOT + LEAF_4, nth=1)
        shell.answer(f"tc qdisc show dev {IFB_THERE}", ROOT, nth=2)
        assert shell.run(self._port()) == [*self.OWN_BAND, self.CLEAR, *_taken_away(IFB_THERE)]

    def test_a_sibling_keeps_the_root_also_when_the_read_that_shows_it_fails(self, shell) -> None:
        shell.stage(self._state("installed"))
        shell.answer(f"tc qdisc show dev {IFB_THERE}", ROOT + LEAF_4 + LEAF_5, nth=1)
        shell.answer(f"tc qdisc show dev {IFB_THERE}", ROOT + LEAF_5, nth=2)
        assert shell.run(self._port()) == self.OWN_BAND
        fails = f"2 tc qdisc show dev {IFB_THERE}"
        assert shell.run(self._port(), fail=fails) == self.OWN_BAND

    def test_an_interface_name_is_never_run(self, shell) -> None:
        name = "a$(touch${IFS}x)"
        for script in (
            removal_script(name, IFB_THERE),
            whole_clear_script(imp, IFB_THERE, source=name),
        ):
            shell.answer(_address_read(IFB_THERE), f"{IFB_ADDRESS}\n")
            shell.answer(f"tc qdisc show dev {IFB_THERE}", DEFAULT_ROOT)
            subprocess.run([shell.name, "-n", "-c", script], check=True)
            shell.run(f"cd {shell.dir} && {script}")
            assert not (shell.dir / "x").exists()

    def test_a_script_fits_one_line_of_ps(self) -> None:
        """``ps`` prints at most a page of a command line, and otto compares scripts whole."""
        widest = selector_clear_script(
            imp,
            ifb_name(99_999_999),
            band=11,
            selector=Selector(port=1, end=65534),
            source="e" * 15,
        )
        assert len(widest) < 4096


####################
#  On a host
####################


def _host(**kw) -> ReceiveHost:
    return ReceiveHost(id="test1", **kw)


async def _trial(host: ReceiveHost) -> None:
    await ensure_receive_works(
        host, DEV, await read_links(host), imp, SiteOwner("edge", "edge", "b->a")
    )


REMAINS = f"otto's device {TRIAL} may still be there: 'sudo ip link del dev {TRIAL}' removes it"


BPF_REDIRECT = bpf_redirect_text(IFB)

INSTALLED_CUTS = [
    pytest.param(userland, which, said, id=f"{userland}-{which}-{len(said)}")
    for userland in USERLANDS
    for which in ("qdisc", "filters")
    for said in cuts(getattr(_captures(userland)["installed"], which))
]


@pytest.mark.parametrize("userland", USERLANDS)
def test_no_captured_listing_of_filters_is_refused(userland: str) -> None:
    listings = [
        listing
        for data in ("receive", "host_scan")
        for listing in re.findall(
            r"(?ms)^\$ tc [^\n]*filter show[^\n]*\n(.*?)^\[rc=0\]$",
            (DATA.parent / data / f"{userland}.txt").read_text(),
        )
    ]
    assert len([listing for listing in listings if listing]) > 5, "the premise"
    for listing in listings:
        ensure_filters_readable(listing)


async def _repair_keeps_what_is_fed(qdiscs: str, filters: str) -> None:
    """Repair while the host answers with these, and check that no redirect lost its device."""
    host = _host()
    host.rx.install(IFB, DEV)
    read = host._read
    shown = {f"tc qdisc show dev {DEV}": qdiscs, f"tc filter show dev {DEV} parent ffff:": filters}

    def reads(cmd: str) -> CommandResult:
        there = cmd in shown and DEV in host.rx.hooks
        return host._ok(cmd, shown[cmd]) if there else read(cmd)

    host._read = reads  # type: ignore[method-assign]
    change = SiteChange(host, imp, Site("test1", DEV, Way.IN), SiteOwner("edge", "edge", "b->a"))
    with contextlib.suppress(LinkCommandFailedError):
        await clear_site(change)
    assert IFB in host.rx.ifbs or DEV not in host.rx.hooks


@pytest.mark.parametrize(("userland", "which", "said"), INSTALLED_CUTS)
@pytest.mark.asyncio
async def test_the_device_goes_only_when_nothing_is_redirected_to_it(
    userland: str, which: str, said: str
) -> None:
    """Without it, all that the interface receives is lost, and any listing can be cut off."""
    captured = _captures(userland)["installed"]
    shown = {"qdisc": captured.qdisc, "filters": captured.filters} | {which: said}
    await _repair_keeps_what_is_fed(shown["qdisc"], shown["filters"].replace(captured.device, IFB))


@pytest.mark.parametrize("said", [pytest.param(s, id=str(len(s))) for s in cuts(BPF_REDIRECT)])
@pytest.mark.asyncio
async def test_a_program_that_redirects_to_the_device_does_not_lose_it(said: str) -> None:
    """Where the listing broke off, nothing in it may say that packets go there."""
    await _repair_keeps_what_is_fed(_captures(USERLANDS[0])["installed"].qdisc, said)


@pytest.mark.parametrize("userland", USERLANDS)
@pytest.mark.parametrize("to", ["tap0", "mirred0", "a(b)", "*"])
@pytest.mark.asyncio
async def test_a_complete_redirect_to_another_device_is_a_complete_answer(
    userland: str, to: str
) -> None:
    host, captured = _host(), _captures(userland)["installed"]
    host.rx.install(IFB, DEV)
    read, hook = host._read, f"tc filter show dev {DEV} parent ffff:"
    said = captured.filters.replace(captured.device, to)
    host._read = lambda cmd: host._ok(cmd, said) if cmd == hook else read(cmd)  # type: ignore[method-assign]
    side = await read_receive_side(host, DEV, strict=True)
    assert (side.hook, side.feeds, side.detached) == (HookKind.FOREIGN, False, False)


@pytest.mark.parametrize("userland", USERLANDS)
@pytest.mark.parametrize("state", [case[0] for case in CASES])
@pytest.mark.asyncio
async def test_every_captured_state_is_a_complete_answer(userland: str, state: str) -> None:
    host, captured = _host(), _captures(userland)[state]
    shown = {
        "ip -o link show": captured.links,
        f"tc qdisc show dev {CAPTURED_DEV}": captured.qdisc,
        f"tc filter show dev {CAPTURED_DEV} parent ffff:": captured.filters,
    }
    host._read = lambda cmd: host._ok(cmd, shown[cmd])  # type: ignore[method-assign]
    assert await read_receive_side(host, CAPTURED_DEV, strict=True) == _parse(captured)


@pytest.mark.parametrize(
    "said",
    [
        (
            "filter protocol ip pref 7 u32 chain 0 \n"
            "filter protocol ip pref 7 u32 chain 0 fh 801: ht divisor 1 \n"
            "filter protocol ip pref 7 u32 chain 0 fh 801::800 order 2048 key ht 801 bkt 0 "
            "*flowid ffff:1 not_in_hw \n  match 00000050/0000ffff at 20\n"
        ),
        (
            "filter protocol all pref 49152 matchall chain 0 \n"
            "filter protocol all pref 49152 matchall chain 0 handle 0x1 \n  not_in_hw\n"
            "\taction order 1:  police 0x1 rate 1Mbit burst 10Kb mtu 2Kb action drop overhead 0b \n"
        ),
        (
            "filter protocol all pref 1 bpf chain 0 \n"
            "filter protocol all pref 1 bpf chain 0 handle 0x1 x.o:[tc] direct-action id 5\n"
        ),
        BPF,
        LEGACY_FW,
        LEGACY_ROUTE,
        ROUTE,
    ],
    ids=[
        "a class",
        "a policer",
        "a program",
        "a program called u32",
        "fw",
        "route",
        "route with an entry",
    ],
)
@pytest.mark.asyncio
async def test_a_filter_of_somebody_elses_is_a_complete_answer_and_proves_nothing(
    said: str,
) -> None:
    host = _host()
    host.rx.install(IFB, DEV)
    read, hook = host._read, f"tc filter show dev {DEV} parent ffff:"
    host._read = lambda cmd: host._ok(cmd, said) if cmd == hook else read(cmd)  # type: ignore[method-assign]
    side = await read_receive_side(host, DEV, strict=True)
    assert (side.hook, side.feeds, side.detached) == (HookKind.FOREIGN, False, False)


@pytest.mark.parametrize("kind", ["ingress", "clsact"])
@pytest.mark.asyncio
async def test_a_hook_that_is_not_shown_to_its_end_is_no_answer(kind: str) -> None:
    """Its filters say nothing then, and it would read as no hook at all."""
    host = _host()
    host.rx.add(IFB)
    read, qdiscs = host._read, f"tc qdisc show dev {DEV}"
    said = f"qdisc noqueue 0: root refcnt 2 \nqdisc {kind} ffff: parent ffff:ff"
    host._read = lambda cmd: host._ok(cmd, said) if cmd == qdiscs else read(cmd)  # type: ignore[method-assign]
    with pytest.raises(ValueError, match="cannot read the line"):
        await read_receive_side(host, DEV, strict=True)


class TestTheTrial:
    @pytest.mark.asyncio
    async def test_it_runs_what_an_install_runs_and_leaves_nothing(self) -> None:
        host = _host()
        await _trial(host)
        assert host.sudo_commands == trial_commands(TRIAL)
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_the_interface_and_its_device_are_not_touched(self) -> None:
        host = _host()
        host.rx.install(IFB, DEV)
        await _trial(host)
        assert not [c for c in host.sudo_commands if IFB in c or DEV in c]
        assert host.rx.hooks == {DEV: [IFB]}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("nth", range(1, 6))
    async def test_each_command_that_is_rejected_is_named(self, nth: int) -> None:
        host = _host(fail_nth=nth)
        with pytest.raises(ValueError, match="refusing to impair") as refused:
            await _trial(host)
        assert str(refused.value) == (
            f"refusing to impair what 'test1' receives on 'eth1.100': "
            f"'{trial_commands(TRIAL)[nth - 1]}' did not succeed: scripted; "
            "impair only the direction it sends with --from test1"
        )
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_a_device_that_cannot_be_removed_is_a_failure_and_is_named(self, caplog) -> None:
        """The host can do all that is needed for an impairment, so it is no refusal."""
        host = _host(broken="ip link del")
        with pytest.raises(LinkCommandFailedError, match=f"'ip link del dev {TRIAL}' did not"):
            await _trial(host)
        assert REMAINS in caplog.text

    @pytest.mark.asyncio
    async def test_what_a_killed_trial_left_is_replaced(self) -> None:
        host = _host()
        host.rx.install(TRIAL, TRIAL)
        await _trial(host)
        assert host.sudo_commands == [device_removal_command(TRIAL), *trial_commands(TRIAL)]
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_a_create_that_lost_its_answer_shows_no_owner_of_what_was_there(
        self, caplog
    ) -> None:
        """An earlier trial that no listing showed is not this one's, so it is looked at."""
        host = _host()
        links = await read_links(host)
        host.rx.add(TRIAL)
        host.tree(TRIAL).qdisc = "qdisc htb 1: root refcnt 2 r2q 10 default 0\n"
        host.timers.lost = device_commands(TRIAL)[0]
        with pytest.raises(LinkHostUnreachableError):
            await ensure_receive_works(host, DEV, links, imp, SiteOwner("edge", "edge", "b->a"))
        assert TRIAL in host.rx.ifbs
        assert f"otto's device {TRIAL} stays: {TRIAL} has a qdisc otto did not" in caplog.text

    @pytest.mark.asyncio
    async def test_somebody_elses_device_with_that_name_is_refused_and_stays(self) -> None:
        host = _host()
        host.rx.add(TRIAL)
        host.rx.ifbs[TRIAL].address = "52:54:00:00:00:01"
        with pytest.raises(ValueError, match=f"has a device {TRIAL} otto did not create"):
            await _trial(host)
        assert host.sudo_commands == []

    @pytest.mark.asyncio
    async def test_an_address_the_host_changed_is_a_failure_and_the_device_goes(self) -> None:
        """A network manager can give a new device an address of its own."""
        host = _host()
        host.timers.when(
            f"ip link set dev {TRIAL} up",
            lambda: setattr(host.rx.ifbs[TRIAL], "address", "52:54:00:00:00:01"),
            after=True,
        )
        with pytest.raises(LinkCommandFailedError, match="is not there as otto made it"):
            await _trial(host)
        assert host.rx.clean

    @pytest.mark.parametrize("lost", [False, True], ids=["rejected", "answer lost"])
    @pytest.mark.asyncio
    async def test_a_device_somebody_made_a_moment_before_stays(self, lost: bool) -> None:
        """A create that was not confirmed shows no owner."""
        host = _host()

        def theirs() -> None:
            host.rx.add(TRIAL)
            host.rx.ifbs[TRIAL].address = "52:54:00:00:00:01"

        create = device_commands(TRIAL)[0]
        host.timers.when(create, theirs)
        host.timers.lost = create if lost else None
        with pytest.raises(LinkHostUnreachableError if lost else ValueError):
            await _trial(host)
        assert host.sudo_commands == [create]
        assert list(host.rx.ifbs) == [TRIAL]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("interrupted", [False, True], ids=["", "interrupted"])
    async def test_a_trial_of_another_otto_stays_when_the_create_is_rejected(
        self, interrupted: bool
    ) -> None:
        """It has otto's address too, and this call did not make it."""
        host = _host()
        task = asyncio.ensure_future(_trial(host))

        def theirs() -> None:
            host.rx.add(TRIAL)
            if interrupted:
                task.cancel()

        host.timers.when(device_commands(TRIAL)[0], theirs)
        with pytest.raises(asyncio.CancelledError if interrupted else ValueError):
            await task
        assert list(host.rx.ifbs) == [TRIAL]

    @pytest.mark.parametrize(
        ("said", "lacks"),
        [
            ("RTNETLINK answers: Operation not supported", True),
            ("Error: Specified qdisc kind is unknown.", True),
            ("Error: Failed to load TC action module.", True),
            ("RTNETLINK answers: No such file or directory", True),
            ("Error: TC classifier not found.\nWe have an error talking to the kernel", True),
            ("Sorry, user lab may not run '/sbin/ip link add' as root on unknown-node.", False),
            ("lab is not in the sudoers file. Error: unknown", False),
            ("RTNETLINK answers: Cannot allocate memory", False),
            ("RTNETLINK answers: Operation not permitted", False),
        ],
    )
    @pytest.mark.asyncio
    async def test_only_a_host_that_does_not_know_a_command_lacks_the_feature(
        self, said: str, lacks: bool
    ) -> None:
        host = _host()
        change = host._change

        def answer(cmd: str) -> CommandResult:
            if cmd != device_commands(TRIAL)[0]:
                return change(cmd)
            return CommandResult(status=Status.Failed, output=said, command=cmd, retcode=2)

        host._change = answer  # type: ignore[method-assign]
        with pytest.raises(ValueError, match="refusing to impair") as refused:
            await _trial(host)
        assert isinstance(refused.value, ReceiveUnsupportedError) == lacks
        assert said in str(refused.value)

    @pytest.mark.asyncio
    async def test_an_interface_that_went_away_is_an_error(self) -> None:
        host = _host(netdevs=[])
        with pytest.raises(LinkCommandFailedError, match="there is no interface"):
            await _trial(host)

    @pytest.mark.asyncio
    async def test_a_create_whose_answer_was_lost_is_removed_all_the_same(self) -> None:
        host = _host()
        host.timers.lost = "ip link add"
        with pytest.raises(LinkHostUnreachableError):
            await _trial(host)
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_a_device_that_lost_its_answer_and_its_address_is_named(self, caplog) -> None:
        """Nobody can say whose it is any more, and no later look for otto's devices finds it."""
        host = _host()
        create = device_commands(TRIAL)[0]
        host.timers.when(
            create,
            lambda: setattr(host.rx.ifbs[TRIAL], "address", "52:54:00:00:00:01"),
            after=True,
        )
        host.timers.lost = create
        with pytest.raises(LinkHostUnreachableError):
            await _trial(host)
        assert list(host.rx.ifbs) == [TRIAL]
        assert host.sudo_commands == [create]
        [warning] = [r.getMessage() for r in caplog.records if TRIAL in r.getMessage()]
        assert "cannot tell whose the device ottotry2 is" in warning
        assert "ip link del" not in warning

    @pytest.mark.asyncio
    async def test_a_removal_that_fails_after_an_interrupt_is_not_lost_behind_it(
        self, caplog
    ) -> None:
        host = _host(broken="ip link del")
        task = asyncio.ensure_future(_trial(host))
        host.timers.when(trial_commands(TRIAL)[2], lambda: task.cancel() and None)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert REMAINS in caplog.text

    @pytest.mark.asyncio
    async def test_a_device_with_no_queue_is_refused(self) -> None:
        host = _host()
        host.timers.when("up", lambda: setattr(host.rx.ifbs[TRIAL], "qlen", 0), after=True)
        with pytest.raises(ValueError, match="queue length of 0"):
            await _trial(host)
        assert host.rx.clean

    @pytest.mark.asyncio
    async def test_a_redirect_that_reads_otherwise_is_refused_with_what_was_read(self) -> None:
        """Otto would not know its own redirect again, on the interface or for a repair."""
        host = _host()
        host.rx.foreign[TRIAL] = "\tnew_field 7\n"
        with pytest.raises(ValueError, match="a form otto does not know") as refused:
            await _trial(host)
        assert not isinstance(refused.value, ReceiveUnsupportedError), "the host lacks nothing"
        assert "index 1 ref 1 bind 1 new_field 7'" in str(refused.value)
        assert host.sudo_commands == trial_commands(TRIAL)
        assert (host.rx.ifbs, host.rx.hooks) == ({}, {})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
    @pytest.mark.parametrize("nth", range(2, 11))
    async def test_an_interrupt_at_any_command_leaves_nothing(self, nth: int, after: bool) -> None:
        """The first command counted is the test's own listing."""
        host = _host()
        task = asyncio.ensure_future(_trial(host))
        hooks = host.timers.after_nth if after else host.timers.before_nth
        hooks[nth] = lambda: task.cancel() and None
        with pytest.raises(asyncio.CancelledError):
            await task
        assert host.rx.clean


@pytest.mark.asyncio
async def test_a_listing_that_was_rejected_and_one_that_was_lost_differ() -> None:
    host = _host(failing=["ip -o link show"])
    with pytest.raises(CommandRejectedError, match="ip -o link show"):
        await read_links(host)
    host = _host()
    host.timers.lost = "ip -o link show"
    with pytest.raises(LinkHostUnreachableError, match="ip -o link show"):
        await read_links(host)


@pytest.mark.asyncio
async def test_an_interface_that_is_not_there_is_an_error() -> None:
    with pytest.raises(LinkCommandFailedError, match=r"no interface 'eth1\.100' on test1"):
        await read_receive_side(_host(netdevs=[]), DEV)


def test_the_model_prints_a_redirect_as_the_capture_does() -> None:
    """The fake host's texts are the measured ones, so tests on it judge the same shapes."""
    assert redirect_text(IFB_THERE) == _captures(USERLANDS[0])["installed"].filters
    second = _captures(USERLANDS[0])["our redirect and a second filter"].filters
    assert redirect_text(IFB_THERE) + SECOND_FILTER == second


INTERRUPTED = "Dump was interrupted and may be inconsistent.\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize(
    ("added", "good"),
    [
        (
            (
                "9: eth9: <UP> mtu 1500 qlen 1000\\    link/ether 52:54:00:12:34:56 brd ff:ff\\    "
                "alias Dump was interrupted during maintenance\n"
            ),
            True,
        ),
        (INTERRUPTED, False),
        ("Dump was interrupted\n", False),
        (
            "9: eth9: <UP> mtu 1500 ql"
            + INTERRUPTED
            + "en 1000\\    link/ether 52:54:00:12:34:56\n",
            False,
        ),
    ],
    ids=["an alias", "after a record", "in short", "inside a record"],
)
async def test_what_says_that_a_listing_of_the_devices_was_interrupted(
    added: str, good: bool, strict: bool
) -> None:
    """Its standard error is not buffered as its output is, so it can come amid a record."""
    host = ReceiveHost(id="test1")
    read = host._read
    host._read = lambda command: host._ok(command, read(command).output + added)  # type: ignore[method-assign]
    if good:
        assert "eth9" in await read_links(host, strict=strict)
        return
    with pytest.raises(LinkCommandFailedError, match="the listing was interrupted"):
        await read_links(host, strict=strict)
