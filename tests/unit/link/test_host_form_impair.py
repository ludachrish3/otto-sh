"""``host.impair()``: which interface it is, what is kept unimpaired there, and what it reports."""

import contextlib
import inspect
import re
import shlex
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest
import typer

from otto.errors import InvalidOptionError
from otto.fleet import get_host
from otto.host.connections import SessionEnds
from otto.host.element import Element
from otto.host.errors import UnsupportedOnUserlandError
from otto.host.remote_host import resolved_lab
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.link.host_slot import HostImpairment, HostImpairReport
from otto.link.hostio import ImpairmentRefusedError, LinkCommandFailedError, exec_read
from otto.link.impairer import register_impairer
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.options import impair_request
from otto.link.params import ImpairmentParams, Selector
from otto.link.receive import _checked
from otto.result import CommandResult
from otto.utils import Status, cli_exposed
from tests.conftest import active_context

from ._link_shared import SendsOnly, _without_tc
from ._receive_model import ReceiveHost
from ._timer_host import install_clock
from ._wired_host import CLIENT, SERVER, Wired, addresses, cli, logged_in, wired

D50 = ImpairmentParams(delay_ms=50.0)
NOTHING = ImpairmentParams()
PORT = Selector(port=5201, proto="tcp")
TWO = {"eth1": "10.0.0.1", "eth2": "10.0.1.1"}
DECLARE = 'declare it under "interfaces" on the host'


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _model(*netdevs: str, **kw: Any) -> ReceiveHost:
    return ReceiveHost(id="test1", netdevs=list(netdevs or ("eth0", "eth1")), **kw)


####################
#  Which interface it is
####################


@dataclass(frozen=True)
class Case:
    """What the host declares and shows, what is asked, and the interface or the refusal."""

    said: str
    declared: tuple[str, ...] = ()
    asked: str | None = None
    session: tuple[str, ...] = ("eth1",)
    """The interfaces that have the address otto's session arrives on."""

    asks: bool = False
    """Whether the host has to be asked before otto can say it."""

    fields: tuple[tuple[str, Any], ...] = ()
    error: type[Exception] = ImpairmentRefusedError


REFUSALS = {
    "several declared": Case(
        "host 'test1' declares several interfaces: eth1, eth2; name one with -i", ("eth2", "eth1")
    ),
    "loopback": Case("'lo' is the loopback interface, which otto does not impair", asked="lo"),
    "a name like an index": Case(
        "'if17' is a name that tc can take for the number of another interface, so otto does not "
        "use it",
        asked="if17",
    ),
    "a check's": Case(
        "'ock1a2b3c' is a name otto gives the interfaces of 'otto link check'", asked="ock1a2b3c"
    ),
    "otto's own": Case(
        "'ottoifb4' is a name otto gives its own devices; name the interface it serves",
        asked="ottoifb4",
    ),
    "with an at sign": Case(
        "'data@blue' reads in a listing like 'data' on top of 'blue', so otto cannot tell which "
        "interface it is",
        asked="data@blue",
    ),
    "one declared, with a reserved name": Case(
        "'lo' is the loopback interface, which otto does not impair", ("lo",)
    ),
    "not marked": Case(
        "host 'test1' is not marked netem_capable; pass netem_capable=True when building it",
        fields=(("netem_capable", False),),
    ),
    "neither declared nor otto's": Case(
        "host 'test1' does not declare 'eth5', and otto does not log in through it (declared: "
        f"eth1, eth2; otto logs in through eth0); {DECLARE}",
        ("eth1", "eth2"),
        "eth5",
        ("eth0",),
        asks=True,
    ),
    "not declared, and no session address": Case(
        "host 'test1' does not declare 'eth5', and otto cannot tell which interface its session "
        f"arrives on; {DECLARE}",
        ("eth1",),
        "eth5",
        (),
        asks=True,
    ),
    "not declared, and a console": Case(
        "host 'test1' does not declare 'eth5', and otto cannot tell which interface its session "
        f"arrives on; {DECLARE}",
        ("eth1",),
        "eth5",
        asks=True,
        fields=(("term", "console"),),
    ),
    "none declared, and on several": Case(
        f"host 'test1' declares no interface and otto's session address {SERVER} is on several: "
        "br0, eth0; name one with -i",
        session=("eth0", "br0"),
        asks=True,
    ),
    "none declared, and otto cannot tell": Case(
        "host 'test1' declares no interface and otto cannot tell which one its session arrives "
        'on; declare "interfaces" on the host',
        session=(),
        asks=True,
    ),
    "none declared, and on loopback": Case(
        "host 'test1' declares no interface and otto's session arrives on loopback; declare "
        '"interfaces" on the host',
        session=("lo",),
        asks=True,
    ),
    "declared, and not there": Case(
        "there is no interface 'eth9' on test1", ("eth9",), asks=True, error=LinkCommandFailedError
    ),
}


def _host(case: Case) -> Wired:
    model = _model("eth0", "eth1", "eth2", "br0")
    host = wired(model, interfaces=dict.fromkeys(case.declared, SERVER))
    for name, value in case.fields:
        setattr(host, name, value)
    host.ends = SessionEnds(server_address=SERVER, server_port=22, client_address=CLIENT)
    shown = dict.fromkeys(case.session, SERVER)
    # In the order of the case: what is said has them sorted.
    model.addr_text = addresses(**{"eth7": "192.168.1.5", **shown})
    model.routes = dict.fromkeys([CLIENT], next(iter(case.session), "eth0"))
    return host


@pytest.mark.asyncio
@pytest.mark.parametrize("case", REFUSALS.values(), ids=REFUSALS)
async def test_which_interface(case: Case) -> None:
    host = _host(case)
    with pytest.raises(case.error) as refused:
        await host.impair(delay=50, interface=case.asked)
    assert str(refused.value) == case.said
    assert host.model.sudo_commands == []
    assert bool(host.model.commands) == case.asks


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("declared", "asked", "session", "chosen"),
    [
        (("eth2",), None, ("eth1",), "eth2"),
        ((), None, ("eth1",), "eth1"),
        (("eth1", "eth2"), "eth2", ("eth1",), "eth2"),
        (("eth2",), "eth1", ("eth1",), "eth1"),
        ((), "br0", ("eth0", "br0"), "br0"),
    ],
    ids=[
        "the one declared",
        "none declared: the session's",
        "one of several",
        "the session's, though others are declared",
        "one of the session's",
    ],
)
async def test_the_interface_that_is_taken(
    declared: tuple[str, ...], asked: str | None, session: tuple[str, ...], chosen: str
) -> None:
    host = _host(Case("", declared, asked, session))
    report = await host.impair(delay=50, interface=asked, direction="out")
    assert [entry.netdev for entry in report.applied] == [chosen]


####################
#  What is kept unimpaired
####################


def _exempt(entry: HostImpairment) -> str:
    return next(line for line in entry.exempt if line.startswith("TCP"))


@pytest.mark.asyncio
async def test_both_ways_behind_the_guard_on_the_management_interface() -> None:
    """A reply of the login's leaves from port 22, and what it receives goes to port 22."""
    host = logged_in(_model())
    report = await host.impair(loss=100)
    out, received = report.applied
    assert (out.netdev, out.way, out.params, received.way) == (
        "eth1",
        Way.OUT,
        ImpairmentParams(loss_pct=100.0),
        Way.IN,
    )
    assert "source port 22" in _exempt(out)
    assert "destination port 22" in _exempt(received)
    [device] = host.model.rx.ifbs
    ports = {dev: _guarded_ports(host.model.tree(dev).filters) for dev in ("eth1", device)}
    assert ports == {"eth1": {"sport 22"}, device: {"dport 22"}}


def _guarded_ports(filters: list[str]) -> set[str]:
    """The TCP ports that the commands of a guard keep, by side, without those of DHCP."""
    return {
        " ".join(found)
        for line in filters
        for found in re.findall(r"\b([sd]port) (\d+)", line)
        if found[1] not in ("67", "68")
    }


def _behind(host: Wired) -> Lab:
    """A lab with *host*, and a second host that otto reaches through it."""
    lab = Lab(name="bed")
    lab.add_host(host)
    lab.add_host(UnixHost(ip="10.0.1.7", element=Element(name="behind"), hop="test1"))
    host.model.routes["10.0.1.7"] = "eth1"
    return lab


@pytest.mark.asyncio
@pytest.mark.parametrize("behind", [True, False], ids=["in a lab", "outside"])
async def test_who_is_guarded(behind: bool) -> None:
    """In a lab, the login of the host behind this one is kept too, from its other side."""
    host = logged_in(_model())
    lab = _behind(host) if behind else None
    assert (lab is None) == (resolved_lab(host) is None)
    await host.impair(delay=50)
    [device] = host.model.rx.ifbs
    sent, received = (_guarded_ports(host.model.tree(dev).filters) for dev in ("eth1", device))
    both = {"sport 22", "dport 22"}
    assert (sent, received) == ((both, both) if behind else ({"sport 22"}, {"dport 22"}))


@pytest.mark.asyncio
async def test_who_is_guarded_with_the_term_of_the_command_line() -> None:
    """The copy that ``otto host --term telnet`` acts on keeps its lab, whose ssh login stays."""
    host = logged_in(_model())
    lab = Lab(name="bed")
    lab.add_host(host)
    with active_context(lab):
        copy = get_host("test1", term="telnet")
    assert isinstance(copy, Wired)
    assert copy is not host
    copy.model = host.model
    await copy.impair(delay=50, direction="out")
    assert _guarded_ports(host.model.tree("eth1").filters) == {"sport 23", "sport 22"}


@pytest.mark.asyncio
async def test_a_cut_off_listing_refuses_before_anything_changes() -> None:
    host = logged_in(_model())
    host.model.addr_text = host.model.addr_text[:-60]
    with pytest.raises(LinkCommandFailedError, match="gave no usable answer"):
        await host.impair(delay=50)
    assert host.model.sudo_commands == []


@pytest.mark.asyncio
async def test_a_refused_way_changes_neither() -> None:
    host = logged_in(_model())
    host.model.rx.hooks["eth1"] = []
    with pytest.raises(ImpairmentRefusedError, match="impaired with --direction out"):
        await host.impair(delay=50)
    assert host.model.sudo_commands == []


####################
#  What it reports
####################


@pytest.mark.asyncio
async def test_what_was_applied_and_how_it_is_printed() -> None:
    host = logged_in(_model(), interfaces={"eth0": "192.168.1.5"})
    report = await host.impair(delay=50, expire=60)
    assert report == HostImpairReport(
        host_id="test1",
        applied=(
            HostImpairment(netdev="eth0", way=Way.OUT, params=D50, timer_seen=True),
            HostImpairment(netdev="eth0", way=Way.IN, params=D50, timer_seen=True),
        ),
    )
    assert str(report) == (
        "impaired test1/eth0  out: delay 50ms (timer seen)  in: delay 50ms (timer seen)"
    )
    report = await host.impair(loss=1, interface="eth0", direction=Way.IN)
    assert str(report) == "impaired test1/eth0  in: delay 50ms loss 1%"


@pytest.mark.asyncio
async def test_a_port_is_printed_with_its_interface() -> None:
    host = logged_in(_model())
    report = await host.impair(delay=50, port=5201, proto="tcp", direction="out")
    lines = str(report).splitlines()
    assert lines[0] == "impaired test1/eth1 5201/tcp  out: delay 50ms"
    assert lines[1].startswith("  out exempt: TCP source port 22, ")


@pytest.mark.asyncio
async def test_a_port_beside_another_speaks_only_for_itself() -> None:
    host = logged_in(_model(), interfaces={"eth0": "192.168.1.5"})
    await host.impair(delay=50, direction="out", port=80)
    report = await host.impair(delay=20, direction="out", port=443, expire=60)
    assert str(report) == "impaired test1/eth0 443  out: delay 20ms (timer seen)"
    report = await host.impair(delay=0, direction="out", port=443)
    assert str(report) == "impaired test1/eth0 443  out: cleared"
    assert "80  delay 50ms" in str(await host.impairments())


@pytest.mark.asyncio
async def test_an_empty_merge_says_cleared() -> None:
    host = logged_in(_model(), interfaces={"eth0": "192.168.1.5"})
    await host.impair(delay=50, direction="out", port=5201)
    report = await host.impair(delay=0, direction="out", port=5201)
    assert str(report) == "impaired test1/eth0 5201  out: cleared"
    await host.impair(delay=50, direction="out")
    report = await host.impair(delay=0, direction="out", expire=60)
    assert report.applied == (HostImpairment(netdev="eth0", way=Way.OUT, params=NOTHING),)
    assert str(report) == "impaired test1/eth0  out: cleared"
    assert host.model.qdisc == ""


@pytest.mark.asyncio
async def test_a_timer_that_is_done_already_is_not_said_to_be_seen() -> None:
    host = logged_in(_model(), interfaces={"eth0": "192.168.1.5"})
    table = host.model.timers
    table.when("exec -a", lambda: table.fire(table.newest()), after=True)
    report = await host.impair(delay=50, direction="out", expire=1)
    [entry] = report.applied
    assert (entry.timer_seen, entry.expired) == (False, True)
    assert str(report) == "impaired test1/eth0  out: delay 50ms (expired already)"


####################
#  What cannot be done
####################


class NoGuard(NetEmImpairer):
    supports_guard: ClassVar[bool] = False


class NoSelectors(NetEmImpairer):
    supports_selectors: ClassVar[bool] = False


class NoIngress(NetEmImpairer):
    supports_ingress: ClassVar[bool] = False


LACKS: dict[str, tuple[type, dict[str, Any], str, bool]] = {
    "a guard": (
        NoGuard,
        {},
        (
            "refusing to impair 'eth1' on 'test1': it carries otto's session (TCP port 22), and "
            "the host's impairer 'custom' cannot build a guard"
        ),
        True,
    ),
    "what is received": (
        NoIngress,
        {},
        (
            "refusing to impair what 'test1' receives on 'eth1': the host's impairer 'custom' can "
            "only impair what it sends; impair only that with --direction out"
        ),
        False,
    ),
    "ports": (
        NoSelectors,
        {"port": 5201, "direction": "out"},
        (
            "impairer 'custom' does not support port-scoped impairment (--port); host 'test1' "
            "needs a selector-capable impairer"
        ),
        False,
    ),
    "a scan": (
        SendsOnly,
        {},
        (
            "otto cannot find the impairments of impairer 'custom' on host 'test1': the impairer "
            "does not set supports_host_scan"
        ),
        False,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("lacking", LACKS)
async def test_each_capability_a_custom_impairer_lacks(lacking: str) -> None:
    impairer, options, said, asks = LACKS[lacking]
    register_impairer("custom", impairer, overwrite=True)
    host = logged_in(
        _model(), interfaces={"eth1": SERVER}, impairer="custom", valid_impairers=["custom"]
    )
    with pytest.raises(ImpairmentRefusedError) as refused:
        await host.impair(delay=50, **options)
    assert str(refused.value) == said
    assert bool(host.model.commands) == asks
    assert host.model.sudo_commands == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("direction", "command"),
    [
        (None, "otto host test1 repair -i eth0"),
        ("in", "otto host test1 repair -i eth0 --direction in"),
    ],
)
async def test_a_timer_needs_bash(direction: str | None, command: str) -> None:
    model = _model(has_bash=False)
    host = logged_in(model, interfaces={"eth0": "192.168.1.5"}, has_bash=False)
    with pytest.raises(UnsupportedOnUserlandError) as refused:
        await host.impair(delay=50, expire=60, direction=direction)
    assert f"repair it with '{command}' when you are done" in str(refused.value)
    assert model.qdisc == ""
    assert model.rx.clean


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry"])
def test_what_replaces_a_timer_repairs_nothing_else(dry_run: bool) -> None:
    """The advice is followed to the letter, beside another port on the same interface."""
    host = logged_in(_model(has_bash=False), has_bash=False)
    asked = ["--interface", "eth1", "--direction", "out", "--delay", "50"]
    asked += ["--port", "5201", "--proto", "tcp", "--side", "dst"]
    cli(host, "impair", "--interface", "eth1", "--direction", "out", "--delay", "9", "--port=443")
    refused = cli(host, "impair", *asked, "--expire", "60", exits=1, dry_run=dry_run)
    cli(host, "impair", *asked)
    [advised] = re.findall(r"repair it with '(otto host .*?)' when", refused)
    assert cli(host, *shlex.split(advised)[3:]) == (
        "repaired test1: cleared test1/eth1 5201/tcp dst, timers cancelled 0\n"
    )
    left = str(cli(host, "impairments"))
    assert "443  delay 9ms" in left
    assert "5201" not in left


####################
#  The command
####################


class Loud(Wired):
    """A project's own host class, which adds to what the stock verb reports."""

    @cli_exposed(output_dir=False, dry_run_preview=True)
    async def impair(self, **options: Any) -> HostImpairReport:
        report = await super().impair(**options)
        typer.echo("asked")
        return report

    impair.__signature__ = inspect.signature(UnixHost.impair)  # type: ignore[attr-defined]


def test_the_command_prints_the_report_unfolded() -> None:
    host = logged_in(_model())
    said = cli(host, "impair", "--delay", "50", "--loss", "1%", "--expire", "60")
    assert said.splitlines()[0] == (
        "impaired test1/eth1  out: delay 50ms loss 1% (timer seen)  in: delay 50ms loss 1% "
        "(timer seen)"
    )
    assert len(said.splitlines()) == 3
    assert host.closed


@pytest.mark.parametrize("direction", ["out", "in"])
def test_a_host_without_tc_says_just_that(direction: str) -> None:
    host = logged_in(_model())
    _without_tc(host.model)
    said = cli(host, "impair", "--delay", "50", "--direction", direction, exits=1)
    assert said == "tc not found on test1\n"
    assert host.model.sudo_commands == []


@pytest.mark.parametrize(
    ("said", "retcode", "missing"),
    [
        ("bash: line 1: tc: command not found", 127, True),
        ("sh: 1: tc: not found", 127, True),
        ("-sh: tc: not found\n", 127, True),
        ("sudo: tc: command not found", 127, True),
        ("sudo: tc: command not found", 1, False),
        ("bash: line 1: jq: command not found", 127, False),
        (
            (
                "tc: error while loading shared libraries: libelf.so.1: cannot open shared object "
                "file: No such file or directory"
            ),
            127,
            False,
        ),
        ("", 127, False),
    ],
    ids=["bash", "dash", "busybox", "sudo", "sudo, its own status", "another", "a library", "mute"],
)
@pytest.mark.asyncio
async def test_what_says_that_there_is_no_tc(said: str, retcode: int, missing: bool) -> None:
    """Anything else is told as the host said it. A read and a change go by the same words."""
    host = _model()
    answer = CommandResult(status=Status.Failed, output=said, command="tc x", retcode=retcode)
    host._read = lambda _cmd: answer  # type: ignore[method-assign]
    with pytest.raises(LinkCommandFailedError) as read:
        await exec_read(host, "tc x")
    with pytest.raises(LinkCommandFailedError) as change:
        _checked(host, "tc x", answer)
    for error in (read, change):
        text = str(error.value)
        assert (text == "tc not found on test1") is missing
        assert missing or (said.strip() in text and "'tc x'" in text)


def test_a_class_of_a_project_overrides_it() -> None:
    model = _model()
    said = cli(logged_in(model, Loud), "impair", "--delay", "50", "--direction", "out")
    assert said.startswith("asked\nimpaired test1/eth1  out: delay 50ms\n")
    model.rx.hooks["eth1"] = []
    said = cli(logged_in(model, Loud), "impair", "--delay", "50", "--direction", "in", exits=1)
    assert len(said.splitlines()) == 1, "the override keeps the mark"


def test_a_block_has_the_options_of_the_verb_and_is_no_command() -> None:
    impair, impaired = (inspect.signature(f) for f in (UnixHost.impair, UnixHost.impaired))
    assert impaired.parameters == impair.parameters
    assert "impaired" not in cli(logged_in(_model()), "--help").split()


@pytest.mark.asyncio
async def test_a_class_that_overrides_one_of_the_two_leaves_the_other() -> None:
    """A block is no call of ``impair``, so a class that wraps the one wraps the other too."""
    called: list[str] = []

    class WrapsImpair(Wired):
        async def impair(self, **options: Any) -> HostImpairReport:  # type: ignore[override]
            called.append("impair")
            return await super().impair(**options)

    class WrapsBlocks(Wired):
        @contextlib.asynccontextmanager
        async def impaired(self, **options: Any) -> AsyncGenerator[HostImpairReport, None]:  # type: ignore[override]
            called.append("impaired")
            async with super().impaired(**options) as report:
                yield report

    for cls, block, verb in ((WrapsImpair, [], ["impair"]), (WrapsBlocks, ["impaired"], [])):
        host = logged_in(_model(), cls)
        async with host.impaired(delay=50) as report:
            assert report.applied[0].params == D50
        assert called == block
        called.clear()
        await host.impair(delay=50)
        assert called == verb
        called.clear()


def test_a_refusal_with_a_command_is_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "40")
    host = logged_in(_model())
    cli(host, "impair", "--delay", "50", "--port", "5201", "--direction", "out")
    options = ["--delay", "50", "--port", "5200:5205", "--direction", "out"]
    [said] = cli(host, "impair", *options, exits=1).splitlines()
    assert "(otto host test1 repair -i eth1 --direction out --port 5201)" in said


USAGE: dict[str, tuple[dict[str, Any], str]] = {
    "nothing to impair": ({}, "impair needs at least one parameter option"),
    "no time": ({"delay": "soon"}, "--delay 'soon' is not a time value"),
    "a protocol without a port": ({"delay": 50, "proto": "tcp"}, "--proto needs --port."),
    "a wrong direction": (
        {"delay": 50, "direction": "up"},
        "--direction 'up' must be in or out",
    ),
    "no name": ({"delay": 50, "interface": ""}, "--interface '' cannot be the name of"),
    "a dot": ({"delay": 50, "interface": ".."}, "--interface '..' cannot be the name of"),
    "a path": ({"delay": 50, "interface": "a/b"}, "--interface 'a/b' cannot be the name of"),
}


@pytest.mark.parametrize("wrong", USAGE)
def test_usage_errors_exit_2_and_send_nothing(wrong: str) -> None:
    options, said = USAGE[wrong]
    host = logged_in(_model())
    args = [word for name, value in options.items() for word in (f"--{name}", str(value))]
    assert said in cli(host, "impair", *args, exits=2)
    with pytest.raises(InvalidOptionError, match=re.escape(said)):
        raise_from(host.impair(**options))
    assert host.model.commands == []


def raise_from(coroutine: Any) -> None:
    """Run *coroutine* up to its first wait, for a call that is refused before it."""
    try:
        coroutine.send(None)
    finally:
        coroutine.close()


def test_an_expiry_of_nothing_is_a_usage_error() -> None:
    host = logged_in(_model())
    cli(host, "impair", "--delay", "50", "--expire", "0", exits=2)
    with pytest.raises(InvalidOptionError, match="--expire must be at least 1"):
        raise_from(host.impair(delay=50, expire=0))


def test_the_verb_has_the_options_of_the_request() -> None:
    offered = inspect.signature(UnixHost.impair).parameters
    asked = inspect.signature(impair_request).parameters
    assert [*offered][1:] == [*asked, "interface", "direction"]
    assert {name: offered[name].annotation for name in asked} == {
        name: param.annotation for name, param in asked.items()
    }


####################
#  A dry run
####################


def _dry(host: Wired, *args: str, exits: int = 0) -> list[str]:
    said = cli(host, "impair", *args, exits=exits, dry_run=True).splitlines()
    assert host.model.commands == []
    return said


def test_a_dry_run_shows_the_commands_for_a_declared_interface() -> None:
    host = logged_in(_model(), interfaces={"eth1": SERVER})
    said = _dry(host, "--delay", "50", "--expire", "60")
    assert said[0] == (
        "dry run test1: no device was contacted — nothing was read and nothing was changed"
    )
    assert [line for line in said if line.startswith("  would: ")] == [
        "  would: test1/eth1: tc qdisc replace dev eth1 root handle 6f74: netem delay 50ms",
        "  would: test1/eth1: launch an expire timer that clears it after 60s",
        "  would: test1/eth1 (in): create an ifb device for eth1",
        (
            "  would: test1/eth1 (in): tc qdisc replace dev '<ifb device>' root handle 6f74: netem "
            "delay 50ms"
        ),
        "  would: test1/eth1 (in): redirect what test1 receives on eth1 to it",
        "  would: test1/eth1 (in): launch an expire timer that clears it after 60s",
    ]
    assert "  not checked: whether test1 has an interface 'eth1'" in said


@pytest.mark.parametrize(
    ("args", "device", "unchecked"),
    [
        (
            [],
            "<management netdev>",
            "test1: interface not checked: it is the one otto's session arrives on",
        ),
        (["-i", "eth5"], "eth5", "whether otto logs in through it: test1 does not declare 'eth5'"),
    ],
)
def test_a_dry_run_names_the_interface_it_cannot_know(
    args: list[str], device: str, unchecked: str
) -> None:
    said = _dry(logged_in(_model()), "--delay", "50", "--direction", "out", *args)
    assert said[1] == (
        f"  would: test1/{device}: tc qdisc replace dev {shlex.quote(device)} root handle 6f74: "
        "netem delay 50ms"
    )
    assert any(line.startswith(f"  not checked: {unchecked}") for line in said)


@pytest.mark.parametrize("args", [["--expire", "60"], ["--expire", "60", "-i", "eth0"]])
def test_a_dry_run_is_refused_without_bash_as_a_real_one_is(args: list[str]) -> None:
    host = logged_in(_model(), has_bash=False)
    [said] = _dry(host, "--delay", "50", *args, exits=1)
    assert "when you are done" in said
    assert "<management netdev>" not in said
    named = "-i" in args
    assert ("repair -i eth0'" in said) == named
    assert ("repair -i NAME'" in said and "NAME is the interface" in said) != named
    assert _dry(host, "--delay", "0", *args)[1].startswith("  would: ")
