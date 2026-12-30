"""``otto link`` and ``otto host`` do the same on one interface: same input, same commands.

Each test drives both forms with one input: the two verbs of the link, the two of
the host, and where it matters all of them through Python and through the command
line. What differs on purpose is pinned here too, so that a new difference fails.
"""

import asyncio
import inspect
import itertools
import logging
import re
import shlex
from collections import Counter
from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from typing import Any, TypeVar

import pytest
from typer.main import get_command

from otto.cli.host import host_app
from otto.cli.link import link_app
from otto.host.connections import SessionEnds
from otto.host.unix_host import UnixHost
from otto.link.hostio import ImpairmentRefusedError, ImpairmentRestoreError, LinkCommandFailedError
from otto.link.impairer import register_impairer
from otto.link.manage import (
    HOST_WORDS,
    impair_link,
    impaired_link,
    read_link_states,
    repair_all,
    repair_link,
    unaccounted_sites,
)
from otto.link.model import Link, LinkEndpoint
from otto.link.netem import NetEmImpairer
from otto.link.options import impair_request, repair_selector
from otto.link.params import ImpairmentParams
from otto.link.sentinel import parse_impair_timer
from tests._fixtures.fleet import DoubleLab
from tests._fixtures.ip_link import link_line
from tests.conftest import active_context

from ._link_shared import (
    FOREIGN,
    IP_LINKS,
    UNMARKED,
    SendsOnly,
    SilentHost,
    _leave,
    _printing,
    _warnings,
)
from ._receive_model import SECOND_FILTER, ReceiveHost
from ._timer_host import install_clock
from ._wired_host import CLIENT, SERVER, Wired, addresses, cli, logged_in, runner

IFB = "ottoifb3"
"""Otto's device for ``eth1``."""
_T = TypeVar("_T")
Step = tuple[str, dict[str, Any]]
"""A verb with its options."""

FORMS = ["link command", "link", "host command", "host"]


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


@dataclass
class Said:
    """How a verb ended: its text, and the class of its error, or the exit status of a command."""

    text: str
    error: type[BaseException] | None = None
    status: int | None = None


SESSION = "<the ends of otto's session>"


class Asked(Wired):
    """A host that also logs when otto asks its term, and not the host, for the session."""

    async def session_ends(self) -> SessionEnds | None:
        self.model.commands.append(SESSION)
        return await super().session_ends()


@dataclass
class Bed:
    """One marked host, ``test1``, whose ``eth1`` is one end of the link ``edge``.

    Everything the link does lands on ``eth1``, because the other end is not
    marked: what it sends, and what it receives.
    """

    guarded: bool = False
    """Whether otto logs in through ``eth1``."""

    received_first: bool = False
    """Whether the link names the other end first, so that it does what is received first."""

    fields: dict[str, Any] = field(default_factory=dict)
    """What the host is built with."""

    netdev: str = "eth1"

    altname: str = ""
    """Another name of ``eth1``. The lab data and the caller use it when there is one."""

    def __post_init__(self) -> None:
        self.named = self.altname or self.netdev
        self.model = ReceiveHost(id="test1", netdevs=["eth0", self.netdev])
        if self.altname:
            self.model.altnames[self.altname] = self.netdev
        inside = {"interfaces": {self.named: "10.0.1.1"}, **self.fields}
        self.host: Wired = logged_in(
            self.model, Asked, on=self.netdev if self.guarded else "eth0", **inside
        )
        ends = (
            LinkEndpoint(host="test1", interface=self.named, ip="10.0.1.1"),
            LinkEndpoint(host="test2", interface="eth9", ip="10.0.1.2"),
        )
        a, b = reversed(ends) if self.received_first else ends
        hosts = {"test1": self.host, "test2": SilentHost(id="test2", ip="10.0.1.2")}
        self.lab = DoubleLab(hosts=hosts, links=[Link(a=a, b=b, name="edge")])

    def do(self, form: str, step: Step, *, way: str | None = None, dry_run: bool = False) -> Said:
        """Have *form* do *step*, on one *way* across ``eth1`` or on both."""
        verb, options = step
        if form.endswith("command"):
            return self._command(form, verb, options, way, dry_run)
        call = self._link_call if form == "link" else self._host_call
        return self._run(call(verb, options, way), dry_run=dry_run)

    def _run(self, work: Coroutine[Any, Any, object], *, dry_run: bool) -> Said:
        """Do *work* with the lab, and return what it returned or raised."""
        with active_context(self.lab, dry_run=dry_run):
            try:
                report = asyncio.run(self._cancellable(work))
            except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001 - it is compared
                return Said(str(e), type(e))
        return Said(str(report))

    def returned(self, work: Coroutine[Any, Any, _T]) -> _T:
        """Do *work* with the lab, and return what it returned."""
        with active_context(self.lab):
            return asyncio.run(work)

    async def _cancellable(self, work: Coroutine[Any, Any, object]) -> object:
        """Do *work* as a task of its own, which :attr:`task` can cancel like a Ctrl-C."""
        self.task = asyncio.ensure_future(work)
        return await self.task

    async def _link_call(self, verb: str, options: dict[str, Any], way: str | None) -> object:
        if verb == "repair":
            return await repair_link(self.lab, ident="edge", selector=repair_selector(**options))
        return await impair_link(self.lab, **_asked_of_the_link(options, way))

    def block_of(
        self, form: str, options: dict[str, Any], way: str | None
    ) -> AbstractAsyncContextManager[Any]:
        """Return the block of *form* that impairs ``eth1``."""
        if form == "host":
            return self.host.impaired(interface=self.named, direction=way, **options)
        return impaired_link(self.lab, **_asked_of_the_link(options, way))

    def in_block(
        self,
        form: str,
        options: dict[str, Any],
        *,
        way: str | None = None,
        dry_run: bool = False,
        body: Callable[[], object] = lambda: None,
    ) -> Said:
        """Have *form*, through Python, impair ``eth1`` while *body* runs."""

        async def work() -> object:
            async with self.block_of(form, options, way) as report:
                body()
            return report

        return self._run(work(), dry_run=dry_run)

    async def _host_call(self, verb: str, options: dict[str, Any], way: str | None) -> object:
        named = {"interface": self.named, "direction": way, **options}
        return await getattr(self.host, verb)(**named)

    def _command(
        self, form: str, verb: str, options: dict[str, Any], way: str | None, dry_run: bool
    ) -> Said:
        given = [f"--{name}={value}" for name, value in options.items()]
        if form == "host command":
            args = ["test1", verb, f"--interface={self.named}", *given]
            args += [] if way is None else ["--direction", way]
            app = host_app
        else:
            sender = SENDER[way]
            args = [verb, "edge", *given, *([] if sender is None else ["--from", sender])]
            app = link_app
        with active_context(self.lab, dry_run=dry_run):
            result = runner.invoke(app, args)
        return Said(result.output, status=result.exit_code)

    def changes(self) -> dict[str, list[str]]:
        """Every command that changes ``eth1``, by the way across it that it is for.

        The tag of a timer is made one, whoever launched it. The signals to the
        timers are the third entry, sorted, because their order is that of the
        ways. Each names its timer by what that clears, and counts those.
        """
        found: dict[str, list[str]] = {"out": [], "in": [], "signals": []}
        groups = itertools.count(FIRST_GROUP, 2)
        launched: dict[str, str] = {}
        started: Counter[str] = Counter()
        for command in self.model.sudo_commands:
            said = _TAG_RE.sub("<tag>", command)
            tag = _TAG_RE.search(command)
            if command.startswith("kill"):
                _kill, signal, _dashes, *to = command.split()
                found["signals"] += [f"{signal} {launched[group]}" for group in to]
                continue
            if tag is not None:
                group = next(groups)
                timer = parse_impair_timer(group, tag[0])
                assert timer is not None
                whose = f"{timer.netdev} {timer.way.value} {timer.selector}"
                started[whose] += 1
                launched[f"-{group}"] = f"{whose} #{started[whose]}"
            found["in" if IFB in said or "ingress" in said else "out"].append(said)
        found["signals"].sort()
        return found


def _asked_of_the_link(options: dict[str, Any], way: str | None) -> dict[str, Any]:
    """Return what a call on the link takes for *options* on one *way* across ``eth1``."""
    asked = impair_request(**options)
    return {
        "ident": "edge",
        "params": asked.params,
        "expire": asked.expire,
        "selector": asked.selector,
        "from_host": SENDER[way],
    }


SENDER = {None: None, "out": "test1", "in": "test2"}
"""The end that ``--from`` names for one way across ``eth1``."""
FIRST_GROUP = 9000
"""The process group of the first timer that the model starts; each next one is two higher."""
_TAG_RE = re.compile(r"otto-impair:[^ '\"]*")

IMPAIR: dict[str, list[Step]] = {
    "delay": [("impair", {"delay": 50})],
    "jitter": [("impair", {"delay": 50, "jitter": 5})],
    "loss": [("impair", {"loss": 2.5})],
    "rate": [("impair", {"rate": "10mbit"})],
    "corrupt": [("impair", {"corrupt": 1})],
    "duplicate": [("impair", {"duplicate": 1})],
    "reorder": [("impair", {"delay": 50, "reorder": 5})],
    "a merge": [("impair", {"delay": 50, "loss": 1}), ("impair", {"jitter": 3, "loss": 2})],
    "zero": [("impair", {"delay": 50, "expire": 60}), ("impair", {"delay": 0})],
    "a port": [("impair", {"delay": 50, "port": 5201, "proto": "tcp"})],
    "a range with a side": [("impair", {"loss": 5, "port": "5000:5010", "side": "dst"})],
    "expire": [("impair", {"delay": 50, "expire": 60})],
    "expire, by port": [("impair", {"delay": 50, "port": 80, "expire": 60})],
    "again with a new end": [
        ("impair", {"delay": 50, "expire": 60}),
        ("impair", {"delay": 50, "expire": 90}),
    ],
}
REPAIR: dict[str, list[Step]] = {
    "everything": [("impair", {"delay": 50, "expire": 60}), ("repair", {})],
    "every port": [
        ("impair", {"delay": 50, "port": 80, "expire": 60}),
        ("impair", {"delay": 20, "port": 81}),
        ("repair", {}),
    ],
    "one port of two": [
        ("impair", {"delay": 50, "port": 80, "expire": 60}),
        ("impair", {"delay": 20, "port": 81}),
        ("repair", {"port": 80}),
    ],
    "the last port": [("impair", {"delay": 50, "port": 80}), ("repair", {"port": 80})],
    "nothing there": [("repair", {})],
}
PLACED: dict[str, tuple[str | None, dict[str, Any]]] = {
    "both ways": (None, {}),
    "both, received first": (None, {"received_first": True}),
    "sent": ("out", {}),
    "received": ("in", {}),
    "sent, behind a guard": ("out", {"guarded": True}),
    "both, behind a guard": (None, {"guarded": True}),
}


def _left(bed: Bed) -> tuple[Any, ...]:
    """What is on ``eth1`` in the end, and how many timers run."""
    model = bed.model
    trees = {dev: (model.tree(dev).qdisc, tuple(model.tree(dev).filters)) for dev in ("eth1", IFB)}
    return trees, dict(model.rx.hooks), sorted(model.rx.ifbs), len(model.timers.running())


@pytest.mark.parametrize(("way", "bed"), PLACED.values(), ids=PLACED)
@pytest.mark.parametrize("steps", [*IMPAIR.values(), *REPAIR.values()], ids=[*IMPAIR, *REPAIR])
def test_the_same_commands_reach_the_host(
    steps: list[Step], way: str | None, bed: dict[str, Any]
) -> None:
    seen: dict[str, Any] = {}
    for form in FORMS:
        there = Bed(**bed)
        for step in steps:
            said = there.do(form, step, way=way if step[0] == "impair" else None)
            assert said.error is None, said.text
            assert not said.status, said.text
        seen[form] = (there.changes(), _left(there))
    reference = seen.pop("link")
    assert seen == dict.fromkeys(seen, reference)
    assert reference[0]["out"] or reference[0]["in"] or steps == REPAIR["nothing there"]


####################
#  What differs, and only that
####################

DELAY: Step = ("impair", {"delay": 50, "expire": 60})
ONE_PORT: Step = ("impair", {"delay": 50, "port": 80})
WHERE = ["tc qdisc show dev eth1"]
FILTERS = "tc filter show dev eth1 parent 1:"
TOLERANT = f"{FILTERS} 2>/dev/null || true"
"""How a link lists the filters: a complete read does not take a failure for none."""


def _reads(bed: Bed) -> list[str]:
    """What the host was asked, without the timers' processes and the changes."""
    changed = {SESSION, *bed.model.sudo_commands}
    return [
        c for c in bed.model.commands if c not in changed and not c.startswith(("{ ps", "bash"))
    ]


def _only_in(more: list[str], fewer: list[str]) -> list[str]:
    """What *more* asks beside *fewer*, which it asks in the same order."""
    rest = iter(more)
    extra: list[str] = []
    for command in fewer:
        for asked in rest:
            if asked == command:
                break
            extra.append(asked)
        else:
            raise AssertionError(f"{command!r} is not asked, or not in this order")
    return [*extra, *rest]


def _both(*steps: Step, way: str | None = None, **bed: Any) -> list[Bed]:
    """Return the two hosts after *steps*, the last one alone in their logs: link, then host."""
    done: list[Bed] = []
    for form in ("link", "host"):
        there = Bed(**bed)
        for step in steps:
            there.model.commands.clear()
            there.model.sudo_commands.clear()
            assert there.do(form, step, way=way).error is None
        done.append(there)
    return done


class TestTheKnownDifferences:
    def test_a_link_lists_filters_that_cannot_be_there(self) -> None:
        """And the host reads what it sends once more after the pause, by the mark."""
        link, host = _both(DELAY)
        assert _reads(link).count(TOLERANT) == 2
        assert not any(c.startswith(FILTERS) for c in _reads(host))
        without = [c for c in _reads(link) if c != TOLERANT]
        assert _only_in(_reads(host), without) == WHERE

    def test_the_filters_of_a_port(self) -> None:
        link, host = _both(ONE_PORT, ("impair", {"delay": 20, "port": 81}), way="out")
        asked = [c.replace(TOLERANT, FILTERS) for c in _reads(link)]
        assert asked.count(FILTERS) == 2
        assert _only_in(_reads(host), asked) == [*WHERE, FILTERS]

    def test_a_repair_asks_whether_the_interface_is_there(self) -> None:
        link, host = _both(DELAY, ("repair", {}))
        without = [c for c in _reads(link) if c != TOLERANT]
        presence, *extra = _only_in(_reads(host), without)
        assert presence.startswith("if [ -e /sys/class/net/eth1 ]")
        assert extra == WHERE

    def test_a_link_needs_the_addresses_before_the_session(self) -> None:
        """It places its ends by them. The host asks only what it depends on, session first."""
        link, host = _both(DELAY, guarded=True)
        rest = ["ip -o link show", "ip route get 10.0.0.9 from 10.0.0.1"]
        assert link.model.commands[:4] == ["ip -o addr show", SESSION, *rest]
        assert host.model.commands[:4] == [SESSION, "ip -o addr show", *rest]

    def test_the_order_of_the_ways(self) -> None:
        """A link has the order of its ends. The host always does what it sends first."""

        def order(bed: Bed) -> list[str]:
            roots = [c for c in bed.model.sudo_commands if "root handle 6f74: netem delay 50" in c]
            return [c.split()[4] for c in roots]

        assert [order(bed) for bed in _both(DELAY)] == [["eth1", IFB], ["eth1", IFB]]
        link, host = _both(DELAY, received_first=True)
        assert (order(link), order(host)) == ([IFB, "eth1"], ["eth1", IFB])

    def test_the_tag_of_a_timer(self) -> None:
        tags = [
            sorted(m[0] for c in bed.model.commands if "exec -a" in c for m in _TAG_RE.finditer(c))
            for bed in _both(DELAY)
        ]
        assert [list(dict.fromkeys(found)) for found in tags] == [
            ["otto-impair:v1:edge:eth1", "otto-impair:v4:in:edge:eth1::::"],
            ["otto-impair:v4:in:test1:eth1::::", "otto-impair:v4:out:test1:eth1::::"],
        ]


####################
#  Refusals
####################


@dataclass(frozen=True)
class Refused:
    """What is on ``eth1``, what is asked, and how the words of the host replace the link's."""

    step: Step
    arrange: Callable[[Bed], object] = lambda _bed: None
    words: tuple[tuple[str, str], ...] = ()
    way: str | None = None
    fields: tuple[tuple[str, Any], ...] = ()


def _qdisc(text: str) -> Callable[[Bed], object]:
    return lambda bed: setattr(bed.model.tree("eth1"), "qdisc", text)


def _strange_hook(bed: Bed) -> None:
    bed.model.rx.hooks["eth1"] = []
    bed.model.rx.foreign["eth1"] = SECOND_FILTER


def _device_down(bed: Bed) -> None:
    bed.model.rx.install(IFB, "eth1")
    bed.model.rx.ifbs[IFB].up = False


def _full(bed: Bed) -> None:
    for port in range(8001, 8009):
        assert bed.do("host", ("impair", {"delay": 5, "port": port}), way="out").error is None


class _NoPorts(SendsOnly):
    supports_selectors = False
    supports_host_scan = True


class _NoIngress(SendsOnly):
    supports_host_scan = True


class _NoGuard(NetEmImpairer):
    supports_guard = False


def _with(name: str) -> tuple[tuple[str, Any], ...]:
    return (("impairer", name), ("valid_impairers", [name]))


SUBJECT = ("link edge", "test1/eth1")
WHOLE = ("whole-link", "whole-interface")
FROM = ("--from test1", "--direction out")
NO_PORTS = (
    "impairer 'no-ports' does not support port-scoped impairment (--port); host 'test1' needs a "
    "selector-capable impairer"
)
REFUSED = {
    "a foreign root": Refused(ONE_PORT, _qdisc(FOREIGN)),
    "a foreign root, repair": Refused(("repair", {}), _qdisc(FOREIGN)),
    "a strange hook": Refused(DELAY, _strange_hook, (FROM,)),
    "a device that is down": Refused(
        DELAY,
        _device_down,
        (("the link", "it with 'otto host test1 repair -i eth1 --direction in'"),),
    ),
    "ports are there": Refused(DELAY, lambda b: _leave(b.model, "eth1", "scoped"), (SUBJECT,)),
    "all is impaired": Refused(ONE_PORT, lambda b: _leave(b.model, "eth1"), (SUBJECT, WHOLE)),
    "all is impaired, repair": Refused(
        ("repair", {"port": 80}), lambda b: _leave(b.model, "eth1"), (SUBJECT, WHOLE)
    ),
    "a ninth port": Refused(ONE_PORT, _full, ((" on test1/eth1", ""), SUBJECT), "out"),
    "jitter alone": Refused(("impair", {"jitter": 5})),
    "ports that collide": Refused(
        ("impair", {"delay": 5, "port": "5200:5205", "proto": "tcp"}),
        lambda b: _leave(b.model, "eth1", "scoped"),
        (
            ("edge a->b (test1/eth1)", "test1/eth1"),
            ("link repair edge", "host test1 repair -i eth1 --direction out"),
        ),
        "out",
    ),
    "a port otto needs": Refused(("impair", {"delay": 5, "port": 22})),
    "no bash": Refused(
        DELAY,
        words=(
            ("otto-impair:v1:edge:eth1", "otto-impair:v4:out:test1:eth1::::"),
            ("the link when", "it with 'otto host test1 repair -i eth1' when"),
        ),
        fields=(("has_bash", False),),
    ),
    "an impairer without ports": Refused(ONE_PORT, fields=_with("no-ports")),
    # The repair of a link says it for each way.
    "an impairer without ports, repair": Refused(
        ("repair", {"port": 80}),
        words=((f"{NO_PORTS}; also: {NO_PORTS}", NO_PORTS),),
        fields=_with("no-ports"),
    ),
    "an impairer that only sends": Refused(DELAY, words=(FROM,), fields=_with("no-ingress")),
}


def _fit(text: str, words: tuple[tuple[str, str], ...]) -> str:
    """Put the host's *words* in the place of the link's, each of which has to be there."""
    for links, hosts in words:
        assert links in text, f"{links!r} is not in {text!r}"
        text = text.replace(links, hosts)
    return text


@pytest.mark.parametrize("case", REFUSED.values(), ids=REFUSED)
def test_the_same_refusals(case: Refused) -> None:
    register_impairer("no-ports", _NoPorts)
    register_impairer("no-ingress", _NoIngress)
    guarded = case is REFUSED["a port otto needs"]
    said: dict[str, Said] = {}
    left: dict[str, Any] = {}
    for form in FORMS:
        bed = Bed(guarded=guarded, fields=dict(case.fields))
        case.arrange(bed)
        said[form] = bed.do(form, case.step, way=case.way)
        left[form] = _left(bed)
    link, host = said["link"], said["host"]
    assert link.error is not None
    assert host.error is link.error
    assert host.text == _fit(link.text, case.words)
    commands = [said["link command"], said["host command"]]
    assert [c.status for c in commands] == [1, 1]
    assert [c.text for c in commands] == [f"{link.text}\n", f"{host.text}\n"]
    assert left == dict.fromkeys(FORMS, left["link"])


def _log_in_elsewhere(bed: Bed) -> None:
    """Have otto's session arrive on ``eth0``, so that nobody asks for a guard on ``eth1`` now."""
    bed.model.addr_text = addresses(eth0=SERVER, eth1="10.0.1.1")
    bed.model.routes = {CLIENT: "eth0"}


def _log_in_here(bed: Bed) -> None:
    """Have otto's session arrive on ``eth1``."""
    bed.model.addr_text = addresses(eth0="192.168.1.5", eth1=SERVER)
    bed.model.routes = {CLIENT: "eth1"}


def _log_in_above(bed: Bed, *, listed: bool = False) -> None:
    """Move otto's session to a VLAN on ``eth1``; with *listed* the host says what that is on."""
    bed.model.addr_text = addresses(eth0="192.168.1.5", **{"eth1.7": SERVER})
    bed.model.routes = {CLIENT: "eth1.7"}
    if listed:
        alone, above = link_line(50, "eth1.7"), link_line(50, "eth1.7@eth1")
        _printing(bed.model, IP_LINKS, lambda shown: shown.replace(alone, above))


def _fail_reads_after(bed: Bed, good: int) -> None:
    """Let the next *good* reads of what ``eth1`` sends through work, and none after them."""
    model, read = bed.model, WHERE[0]

    def one_more(left: int) -> None:
        if left:
            model.timers.when(read, lambda: one_more(left - 1), after=True)
        else:
            model.failing.append(read)

    one_more(good)


GUARDED_STEPS: dict[str, tuple[list[Step], Step]] = {
    "another value": ([DELAY], ("impair", {"loss": 1})),
    "one port of two": (
        [("impair", {"delay": 50, "port": port, "expire": 60}) for port in (80, 81)],
        ("repair", {"port": 80}),
    ),
}


@pytest.mark.parametrize(("before", "step"), GUARDED_STEPS.values(), ids=GUARDED_STEPS)
def test_a_guard_the_impairer_cannot_build_again(before: list[Step], step: Step) -> None:
    """It is refused before the change begins, so the timer runs on though no later read works."""
    register_impairer("no-guard", _NoGuard, overwrite=True)
    for form in FORMS:
        bed = Bed(guarded=True, fields={"valid_impairers": ["netem", "no-guard"]})
        for one in before:
            assert bed.do("link", one, way="out").error is None
        _log_in_elsewhere(bed)
        bed.host.impairer = "no-guard"
        was = _left(bed)
        bed.model.sudo_commands.clear()
        _fail_reads_after(bed, 1 + form.startswith("host"))  # the host reads once more by the mark
        said = bed.do(form, step, way="out" if step[0] == "impair" else None)
        assert said.error or said.status == 1
        assert "_NoGuard cannot build a guard, so it cannot build a guarded state" in said.text
        assert {c.split()[0] for c in bed.model.sudo_commands} == {"kill"}, form
        assert _left(bed) == was, form


@pytest.mark.parametrize("verb", ["impair", "repair"])
def test_a_root_without_the_mark_is_a_links_only(verb: str) -> None:
    """The one refusal that only the host has: no link says that such a root can be otto's."""
    options = {"delay": 50} if verb == "impair" else {}
    for form in FORMS:
        bed = Bed()
        _qdisc(UNMARKED)(bed)
        said = bed.do(form, (verb, options))
        assert ("without otto's mark" in said.text) == form.startswith("host"), form
        assert bool(said.error or said.status) == form.startswith("host")


KEPT = {
    "rate": ({"rate": "10mbit"}, {"rate": 0}, "rate 0"),
    "corrupt": ({"corrupt": 1}, {"corrupt": 0}, "corrupt 0%"),
    "reorder": ({"reorder": 25}, {"reorder": 0}, "reorder 0%"),
}
"""What the kernel keeps of a netem when a later command does not name it."""


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in"])
@pytest.mark.parametrize("guarded", [True, False])
@pytest.mark.parametrize("port", [{}, {"port": 5201, "proto": "tcp"}], ids=["whole", "port"])
@pytest.mark.parametrize("kept", KEPT)
def test_a_parameter_that_the_kernel_keeps_is_cleared(
    kept: str, port: dict[str, Any], guarded: bool, way: str, form: str
) -> None:
    given, cleared, words = KEPT[kept]
    bed = Bed(guarded=guarded)
    for options in ({"delay": 50, **given}, {"delay": 20}):
        assert bed.do(form, ("impair", {**options, **port}), way=way).error is None
    assert not any(words in command for command in bed.model.sudo_commands), "it is only kept"
    said = bed.do(form, ("impair", {**cleared, **port}), way=way)
    assert said.error is None, said.text
    [line] = _netems(bed, "eth1" if way == "out" else IFB)
    assert line.endswith(" limit 1000 delay 20ms")
    assert sum(words in command for command in bed.model.sudo_commands) == 1


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in"])
@pytest.mark.parametrize("port", [{}, {"port": 5201, "proto": "tcp"}], ids=["whole", "port"])
@pytest.mark.parametrize("kept", KEPT)
def test_a_rollback_clears_what_the_kernel_keeps(
    kept: str, port: dict[str, Any], way: str, form: str, caplog: pytest.LogCaptureFixture
) -> None:
    given, _cleared, _words = KEPT[kept]
    bed, dev = Bed(), "eth1" if way == "out" else IFB
    assert bed.do(form, ("impair", {"delay": 50, **port}), way=way).error is None

    def garbled() -> None:
        _printing(bed.model, f"tc qdisc show dev {dev}", lambda _said: "", nth=1)

    bed.model.timers.when(f"tc qdisc replace dev {dev}", garbled, after=True)
    assert bed.do(form, ("impair", {**given, **port}), way=way).error is LinkCommandFailedError
    [line] = _netems(bed, dev)
    assert line.endswith(" limit 1000 delay 50ms")
    assert _warnings(caplog) == []


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in"])
@pytest.mark.parametrize("port", [{}, {"port": 5201, "proto": "tcp"}], ids=["whole", "port"])
@pytest.mark.parametrize(
    ("delay", "printed"),
    [("999.9ms", "1e+03ms"), ("1234ms", "1.23s"), ("123.456ms", "123ms"), ("100.5ms", "100ms")],
)
def test_a_time_that_tc_prints_with_three_digits_is_the_one_that_was_asked(
    delay: str, printed: str, port: dict[str, Any], way: str, form: str
) -> None:
    bed, dev = Bed(), "eth1" if way == "out" else IFB
    said = bed.do(form, ("impair", {"delay": delay, **port}), way=way)
    assert said.error is None, said.text
    [line] = _netems(bed, dev)
    assert line.endswith(f" delay {printed}")

    def body() -> None:
        assert " loss 5%" in _netems(bed, dev)[0]

    assert bed.in_block(form, {"loss": 5, **port}, way=way, body=body).error is None
    [line] = _netems(bed, dev)
    assert line.endswith(f" delay {printed.replace('1e+03ms', '1s')}")


def _netems(bed: Bed, dev: str) -> list[str]:
    return [line for line in bed.model.tree(dev).qdisc.splitlines() if " netem " in line]


ALTNAME = "enp0s9"


def _on(bed: Bed, dev: str) -> tuple[str, list[str]]:
    return bed.model.tree(dev).qdisc, bed.model.tree(dev).filters


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in", None])
def test_the_lab_may_name_an_interface_by_its_altname(form: str, way: str | None) -> None:
    """It is impaired and repaired like by its own name."""
    trees = []
    for altname in ("", ALTNAME):
        bed = Bed(altname=altname)
        assert bed.do(form, ("impair", {"delay": 50, "expire": 60}), way=way).error is None
        trees.append([_on(bed, "eth1"), _on(bed, IFB)])
        assert bed.do(form, ("repair", {})).error is None
        assert bed.model.rx.clean
        assert "netem" not in bed.model.tree("eth1").qdisc
        assert bed.model.timers.alive() == []
    assert trees[0] == trees[1]


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in"])
def test_the_login_is_kept_on_an_interface_named_by_its_altname(form: str, way: str) -> None:
    """The host's route and addresses name ``eth1``, which is the same interface."""
    trees = []
    for altname in ("", ALTNAME):
        bed = Bed(guarded=True, altname=altname)
        said = bed.do(form, ("impair", {"loss": 100}), way=way)
        assert said.error is None, said.text
        trees.append(_on(bed, "eth1" if way == "out" else IFB))
    assert trees[0] == trees[1]
    assert any(" 22 0xffff" in line for line in trees[1][1]), "port 22 is kept unimpaired"


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in"])
def test_the_login_above_an_interface_named_by_its_altname_refuses(form: str, way: str) -> None:
    bed = Bed(altname=ALTNAME)
    _log_in_above(bed, listed=True)
    said = bed.do(form, ("impair", {"loss": 100}), way=way)
    assert said.error is ImpairmentRefusedError
    assert "lower device of 'eth1.7'" in said.text
    assert bed.model.sudo_commands == []


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in"])
def test_a_name_that_no_interface_has_is_refused(form: str, way: str) -> None:
    bed = Bed(altname=ALTNAME)
    bed.model.altnames.clear()
    said = bed.do(form, ("impair", {"loss": 100}), way=way)
    assert said.error in (ImpairmentRefusedError, LinkCommandFailedError)
    assert ALTNAME in said.text
    assert bed.model.sudo_commands == []


def test_the_host_takes_an_altname_of_the_interface_otto_logs_in_through() -> None:
    bed = Bed(guarded=True, altname=ALTNAME, fields={"interfaces": {}})
    assert bed.do("host", ("impair", {"delay": 50}), way="out").error is None


LONG = "management-port-data"
"""Another name of ``eth1``, which ``tc`` takes for the interface otto logs in through."""


def _long_named(**fields: Any) -> Bed:
    bed = Bed(altname=LONG, **fields)
    bed.model.netdevs.append(LONG[:15])
    return bed


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in"])
def test_a_name_that_tc_takes_for_another_interface(way: str, form: str) -> None:
    bed = _long_named()
    assert bed.do(form, ("impair", {"loss": 100, "expire": 60}), way=way).error is None
    dev = "eth1" if way == "out" else IFB
    assert len(_netems(bed, dev)) == 1
    assert LONG in str(_shown(bed)), "it is shown by the name that the lab has"
    assert bed.do(form, ("repair", {}), way=None if form == "link" else way).error is None
    assert _netems(bed, dev) == []
    assert bed.model.timers.alive() == []
    assert not any(LONG[:15] in command for command in bed.model.sudo_commands)


def _shown(bed: Bed) -> object:
    """What ``otto link list`` reads of the one link."""

    async def look() -> object:
        [state] = await read_link_states(bed.lab)
        assert await unaccounted_sites(bed.lab, [state]) == []
        return [d.placement.describe() for d in state.by_direction.values() if d and d.placement]

    return bed.returned(look())


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("verb", ["impair", "repair"])
@pytest.mark.parametrize("known", [True, False], ids=["another name", "no name"])
def test_a_name_that_tc_takes_for_a_number(known: bool, verb: str, form: str) -> None:
    """The host's ``eth0`` has the number 2, and otto logs in through it."""
    bed = Bed(altname="if2")
    if not known:
        bed.model.altnames.clear()
    said = bed.do(form, (verb, {"loss": 100} if verb == "impair" else {}), way="out")
    assert said.error is ImpairmentRefusedError, said.text
    assert "'if2' is a name that tc can take for the number of another interface" in said.text
    assert bed.model.sudo_commands == []


def _older_named(name: str) -> Bed:
    """Return a bed on which ``tc`` takes *name* for ``eth1``, and otto need not."""
    bed = Bed(altname=ALTNAME)
    if not name.startswith("if"):
        bed.model.altnames[name[:15]] = "eth1"
    return bed


def _renamed(bed: Bed, own: str, other: str) -> None:
    """Have the timers for *own* be those of an earlier otto, which used the name *other*."""
    for proc in bed.model.timers.procs:
        proc.args = re.sub(rf"\b{own}\b(?!-)", other, proc.args)


NAMES = pytest.mark.parametrize("name", ["eth1", ALTNAME, LONG, "if3", "if3.100"])
"""What ``tc`` takes for ``eth1``: a short name of it, one that it cuts, and its number."""


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in"])
@pytest.mark.parametrize("verb", ["impair", "repair", "block"])
@NAMES
def test_a_timer_is_of_the_interface_it_acts_on(name: str, verb: str, way: str, form: str) -> None:
    """An earlier otto wrote the name that the lab had for the interface into it."""
    bed = _older_named(name)
    timers = bed.model.timers
    assert bed.do(form, ("impair", {"loss": 100, "expire": 600}), way=way).error is None
    _renamed(bed, "eth1", name)
    [older] = timers.running()
    ends = timers.ends_at(older)
    if verb == "block":
        during: list[Any] = []
        block = bed.in_block(form, {"loss": 0}, way=way, body=lambda: during.extend(timers.alive()))
        assert (block.error, during) == (None, [])
        [new] = timers.running()
        [shell] = [proc.args for proc in timers.procs if proc.pid == new]
        assert timers.ends_at(new) == ends
        assert re.search(r"\beth1\b", shell)
        assert name == "eth1" or name not in shell
        return
    step = ("impair", {"loss": 5}) if verb == "impair" else ("repair", {})
    on = way if verb == "impair" or form == "host" else None
    assert bed.do(form, step, way=on).error is None
    assert timers.alive() == []


def _repairs(bed: Bed, how: str) -> Coroutine[Any, Any, Any]:
    """Return the repair that *how* names, of ``eth1`` or of all that otto finds."""
    if how == "the interface":
        return bed.host.repair(interface="eth1")
    if how == "the host":
        return bed.host.repair()
    if how == "the link":
        return repair_link(bed.lab, ident="edge")
    if how == "all that no link places":
        bed.lab.links.clear()
    return repair_all(lab=bed.lab)


REPAIRS = pytest.mark.parametrize(
    "how", ["the interface", "the host", "the link", "all links", "all that no link places"]
)


@REPAIRS
@NAMES
def test_every_repair_ends_such_a_timer(name: str, how: str) -> None:
    bed = _older_named(name)
    assert bed.do("host", ("impair", {"delay": 50, "expire": 600})).error is None
    _renamed(bed, "eth1", name)
    assert len(bed.model.timers.running()) == 2, "the premise"
    bed.returned(_repairs(bed, how))
    assert bed.model.timers.alive() == []
    assert (_netems(bed, "eth1"), bed.model.rx.clean) == ([], True)


@REPAIRS
@pytest.mark.parametrize("way", ["out", "in"])
@pytest.mark.parametrize("name", [LONG, "if2"])
def test_a_timer_that_acts_on_another_interface(
    name: str, way: str, how: str, caplog: pytest.LogCaptureFixture
) -> None:
    """``LONG`` is another name of ``eth1``, and ``tc`` cuts it to the name of a third one."""
    on = "eth0" if name == "if2" else LONG[:15]
    bed = Bed(fields={"interfaces": {"eth1": "10.0.1.1", on: "10.0.2.1"}})
    bed.model.altnames[LONG] = "eth1"
    bed.model.netdevs.append(LONG[:15])
    bed.returned(bed.host.impair(interface=on, direction=way, delay=50, expire=600))
    _renamed(bed, on, name)
    [entry] = bed.returned(bed.host.impairments()).entries
    assert (entry.netdev, entry.timer_seen, entry.leftover) == (on, True, "")
    bed.returned(_repairs(bed, how))
    left = 1 if how in ("the interface", "the link") else 0
    assert len(bed.model.timers.running()) == left
    assert _warnings(caplog) == []


@NAMES
@pytest.mark.parametrize("asked", ["eth1", ALTNAME])
def test_a_host_lists_an_interface_by_any_name(asked: str, name: str) -> None:
    bed = _older_named(name)
    assert bed.do("host", ("impair", {"delay": 50, "expire": 600})).error is None
    _renamed(bed, "eth1", name)
    found = bed.returned(bed.host.impairments(interface=asked))
    assert [(e.netdev, e.timer_seen, e.leftover) for e in found.entries] == [("eth1", True, "")] * 2


@pytest.mark.parametrize("form", ["host", "link"])
def test_a_timer_stays_when_nothing_tells_whose_it_is(
    form: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The host cannot list its devices, and the timer has only a number."""
    bed = Bed()
    assert bed.do(form, ("impair", {"delay": 50, "expire": 600}), way="out").error is None
    _renamed(bed, "eth1", "if3")
    bed.model.refused = {IP_LINKS: 127}
    bed.do(form, ("repair", {}), way="out" if form == "host" else None)
    assert _netems(bed, "eth1") == []
    assert len(bed.model.timers.running()) == 1
    said = " ".join(_warnings(caplog))
    assert "its command names 'if3'" in said


def test_a_repair_refuses_another_name_of_ottos_device() -> None:
    bed = Bed()
    assert bed.do("host", ("impair", {"delay": 50}), way="in").error is None
    bed.model.altnames["wan"] = IFB
    bed.model.sudo_commands.clear()
    said = bed.returned(_raised(bed.host.repair(interface="wan")))
    assert f"{IFB!r} is a name otto gives its own devices" in said
    assert bed.model.sudo_commands == []


async def _raised(work: Coroutine[Any, Any, object]) -> str:
    with pytest.raises(ImpairmentRefusedError) as raised:
        await work
    return str(raised.value)


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("name", ["eth1", LONG])
def test_a_host_that_cannot_list_its_devices(name: str, form: str) -> None:
    """A name that ``tc`` can only take for that interface is used as it is."""
    bed = Bed() if name == "eth1" else _long_named()
    assert bed.do(form, ("impair", {"delay": 50}), way="out").error is None
    bed.model.sudo_commands.clear()
    bed.model.refused = {IP_LINKS: 127}
    [state] = bed.returned(read_link_states(bed.lab))
    said = bed.do(form, ("repair", {}), way="out")
    if name == "eth1":
        assert next(iter(state.by_direction.values())).whole == ImpairmentParams(delay_ms=50.0)
        assert "tc qdisc del dev eth1 root" in bed.model.sudo_commands
        return
    for text in (said.text, *state.read_errors.values()):
        assert f"did not say whether it has an interface {LONG!r}" in text
        assert "tc would take it for 'management-port'" in text
    assert bed.model.sudo_commands == []


def test_a_listing_and_a_sweep_ask_each_host_once() -> None:
    bed = Bed(altname=ALTNAME)
    bed.lab.links.append(replace(bed.lab.links[0], name="again"))
    bed.model.commands.clear()
    _shown_all(bed)
    assert bed.model.commands.count(IP_LINKS) == 1


def _shown_all(bed: Bed) -> None:
    async def look() -> None:
        await unaccounted_sites(bed.lab, await read_link_states(bed.lab))

    bed.returned(look())


@pytest.mark.parametrize("form", ["host", "link"])
@pytest.mark.parametrize("way", ["out", "in"])
@pytest.mark.parametrize("guard", [True, False], ids=["a guard", "no guard would do"])
def test_a_rollback_asks_again_what_to_keep(
    guard: bool, way: str, form: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The login came to ``eth1`` after the change had begun, and what is put back loses all."""
    bed = Bed()
    assert bed.do(form, ("impair", {"loss": 100}), way=way).error is None
    dev = "eth1" if way == "out" else IFB

    def moved() -> None:
        if guard:
            _log_in_here(bed)
        else:
            _log_in_above(bed, listed=True)
        _printing(bed.model, f"tc qdisc show dev {dev}", lambda _said: "", nth=1)

    bed.model.timers.when(f"tc qdisc replace dev {dev}", moved, after=True)
    failed = bed.do(form, ("impair", {"loss": 0, "delay": 50}), way=way)
    assert failed.error is LinkCommandFailedError, failed.text
    tree = bed.model.tree(dev)
    if guard:
        assert "loss 100%" in tree.qdisc
        assert any(" 22 0xffff" in line for line in tree.filters), "port 22 is kept unimpaired"
        assert _warnings(caplog) == []
    else:
        assert "netem" not in tree.qdisc
        [said] = _warnings(caplog)
        assert "so it is left without the impairment it had" in said


####################
#  Dry runs
####################

PREVIEWED: dict[str, tuple[Step, dict[str, Any]]] = {
    "zero": (("impair", {"delay": 0}), {}),
    "zero with an end and no bash": (("impair", {"delay": 0, "expire": 60}), {"has_bash": False}),
    "jitter alone": (("impair", {"jitter": 5}), {}),
    "an end": (DELAY, {}),
    "a port": (("impair", {"delay": 50, "port": 80, "expire": 60}), {}),
    "an end and no bash": (DELAY, {"has_bash": False}),
    "no ports": (ONE_PORT, dict(_with("no-ports"))),
    "no ingress": (DELAY, dict(_with("no-ingress"))),
    "repair": (("repair", {}), {}),
    "repair of a port": (("repair", {"port": 80}), {}),
    "repair without ports": (("repair", {"port": 80}), dict(_with("no-ports"))),
}
_WORDS_OF_A_PLAN = [
    (r"(a->b|b->a) on ", ""),
    ("whole-link", "whole-interface"),
    ("of this link", "of this interface"),
    ("--from test1", "--direction out"),
    # A repair of the host can be about one way, so it says which timers it ends.
    (r"(\(in\): .* timer) of this interface", r"\1 of what the interface receives"),
    (r"(eth1: .* timer) of this interface", r"\1 of what the interface sends"),
    ("placement host", "host"),
    ("placement", "interface"),
    ("each host", "the host"),
    ("a link that", "an interface that"),
    # Nor does a refusal in one direction stop the other there.
    ("the refusals. .*", HOST_WORDS.refusals),
    ("a foreign qdisc( otto did not create)?", "a qdisc without otto's mark"),
]


@pytest.mark.parametrize(("step", "fields"), PREVIEWED.values(), ids=PREVIEWED)
def test_both_forms_preview_alike(step: Step, fields: dict[str, Any]) -> None:
    register_impairer("no-ports", _NoPorts)
    register_impairer("no-ingress", _NoIngress)
    said = {}
    for form in ("link command", "host command"):
        bed = Bed(fields=fields)
        said[form] = bed.do(form, step, dry_run=True)
        assert bed.model.commands == []
    link, host = said.values()
    assert link.status == host.status

    def lines(text: str, what: str) -> list[str]:
        return [line for line in text.splitlines() if line.startswith(f"  {what}: ")]

    def in_the_hosts_words(line: str) -> str:
        for links, hosts in _WORDS_OF_A_PLAN:
            line = re.sub(links, hosts, line)
        return line

    would = [in_the_hosts_words(line) for line in lines(link.text, "would")]
    assert lines(host.text, "would") == would
    unchecked = [in_the_hosts_words(line) for line in lines(link.text, "not checked")]
    more = ["  not checked: whether test1 has an interface 'eth1'"] if would else []
    assert _only_in(lines(host.text, "not checked"), unchecked) == more


####################
#  Options
####################


@pytest.mark.parametrize(
    ("verb", "only_links", "only_hosts"),
    [
        ("impair", {"link", "from_host"}, {"interface", "direction"}),
        ("repair", {"link", "all_"}, {"interface", "direction"}),
    ],
)
def test_the_option_sets(verb: str, only_links: set[str], only_hosts: set[str]) -> None:
    link = {p.name: p for p in get_command(link_app).commands[verb].params if p.name != "help"}  # ty: ignore[unresolved-attribute]
    host = inspect.signature(getattr(UnixHost, verb)).parameters
    assert set(link) - set(host) == only_links
    assert set(host) - set(link) == only_hosts | {"self"}
    shown = " ".join(cli(Bed().host, verb, "--help").split())
    for name in set(link) & set(host):
        option = host[name].annotation.__metadata__[0]
        assert option.help == link[name].help
        assert link[name].opts[0] in shown


####################
#  What a refusal tells to run
####################


@pytest.mark.parametrize("netdev", ["data[1]", "-x"], ids=["one the shell would change", "-x"])
def test_the_repair_hints(netdev: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Copied out of a narrow terminal, the command clears just what is in the way."""
    monkeypatch.setenv("COLUMNS", "40")
    bed = Bed(netdev=netdev)
    for port in (80, 443):
        step: Step = ("impair", {"delay": 5, "port": port, "proto": "tcp"})
        assert bed.do("host command", step).status == 0
    colliding: Step = ("impair", {"delay": 5, "port": "75:85", "proto": "tcp"})
    refused = bed.do("host command", colliding)
    assert refused.status == 1
    [line] = re.findall(r"\((otto host .*?)\)", refused.text)
    assert "\n" not in line
    otto, host, *args = shlex.split(line)
    assert (otto, host) == ("otto", "host")
    assert cli(bed.host, *args[1:]) == (
        f"repaired test1: cleared test1/{netdev} 80/tcp, timers cancelled 0\n"
    )
    left = bed.do("host command", colliding, way="out")
    assert left.status == 0, left.text


####################
#  Failures
####################


def _reject(bed: Bed) -> None:
    model = bed.model
    model.timers.when(
        f"tc qdisc replace dev {IFB} root",
        lambda: setattr(model, "fail_nth", model.changes + 1),
    )


def _reject_the_last_timer(bed: Bed) -> None:
    model = bed.model
    model.timers.when("otto-impair:v4:in", lambda: setattr(model, "fail_nth", model.changes + 1))


def _lose_an_answer(bed: Bed) -> None:
    bed.model.timers.lost = f"tc qdisc replace dev {IFB} root"


def _interrupt(bed: Bed) -> None:
    def ctrl_c() -> None:
        bed.task.cancel()

    bed.model.timers.when(f"tc qdisc replace dev {IFB} root", ctrl_c, after=True)


def _lose_the_host(bed: Bed) -> None:
    timers = bed.model.timers
    timers.when("tc qdisc replace dev eth1 root", lambda: setattr(timers, "down", True), after=True)


FAILURES = {
    "a rejected command": _reject,
    "a rejected timer on the last site": _reject_the_last_timer,
    "a lost answer": _lose_an_answer,
    "an interrupt": _interrupt,
    "a host that stays lost": _lose_the_host,
}


@pytest.mark.parametrize("before", [[], [DELAY]], ids=["first impair", "replacement"])
@pytest.mark.parametrize("fail", FAILURES.values(), ids=FAILURES)
def test_each_failure_leaves_the_same_state(
    fail: Callable[[Bed], None], before: list[Step]
) -> None:
    ended: list[Any] = []
    for form in ("link", "host"):
        bed = Bed()
        for step in before:
            assert bed.do(form, step).error is None
        was = _left(bed)
        fail(bed)
        said = bed.do(form, ("impair", {"loss": 3, "expire": 90}))
        ended.append((said.error, _left(bed), bed.model.timers.running()))
        if fail in (_reject, _reject_the_last_timer, _interrupt):
            assert said.error is not None
            assert _left(bed) == was
    assert ended[0] == ended[1]


@pytest.mark.parametrize("before", [[], [DELAY]], ids=["first impair", "replacement"])
def test_what_the_log_advises_when_the_host_stays_lost(
    before: list[Step], caplog: pytest.LogCaptureFixture
) -> None:
    """A repair would also end what was there before a replacement, so only a look is advised.

    A timer that may be left paused has its own sentence, with what ends it. Both forms
    name the interface itself, because the route of a link can have moved.
    """
    said: list[str] = []
    for form in ("link", "host"):
        bed = Bed()
        for step in before:
            assert bed.do(form, step).error is None
        _lose_the_host(bed)
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            bed.do(form, ("impair", {"loss": 3}))
        [one] = [r.getMessage() for r in caplog.records if "was not put back" in r.getMessage()]
        said.append(one)
    link, host = said
    unknown, _, timers = host.partition("; the expire timers on test1/eth1 were not settled: ")
    clears = "otto host test1 repair -i eth1 --direction out"
    assert "look with 'otto host test1 impairments'" in unknown
    assert (f"run '{clears}'" in unknown) == (not before)
    every = f"run '{clears}', which clears every port there"
    assert timers.endswith(every) == bool(before)
    assert host == link


UNREAD = {
    "the tree of what it sends": "tc qdisc show dev eth1",
    "the tree of what it receives": f"tc qdisc show dev {IFB}",
    "the list of devices": "ip -o link show",
}


@pytest.mark.parametrize("read", UNREAD.values(), ids=UNREAD)
def test_a_repair_that_cannot_read_leaves_the_timers_running(
    read: str, caplog: pytest.LogCaptureFixture
) -> None:
    """It has changed nothing, so each timer it paused still has its own impairment to clear."""
    for form in FORMS:
        bed = Bed()
        assert bed.do("link", DELAY).error is None
        timers = bed.model.timers.running()
        bed.model.timers.when("kill -STOP", lambda bed=bed: bed.model.failing.append(read))
        said = bed.do(form, ("repair", {}))
        assert said.error or said.status, form
        kept = [group for group in timers if group in bed.model.timers.alive()]
        assert kept, form
        assert bed.model.timers.running() == kept, form
        assert not [r for r in caplog.records if "may be left behind" in r.getMessage()]


PORT_80: dict[str, Any] = {"port": 80}
UNFILTERED: dict[str, tuple[bool, Step, Step]] = {
    "another value behind a guard": (True, DELAY, ("impair", {"loss": 1})),
    "a repair behind a guard": (True, DELAY, ("repair", {})),
    "another value on a port": (
        False,
        ("impair", {"delay": 50, "expire": 60, **PORT_80}),
        ("impair", {"loss": 1, **PORT_80}),
    ),
    "the repair of a port": (
        False,
        ("impair", {"delay": 50, "expire": 60, **PORT_80}),
        ("repair", PORT_80),
    ),
}


@pytest.mark.parametrize(("guarded", "before", "step"), UNFILTERED.values(), ids=UNFILTERED)
def test_filters_that_cannot_be_read_leave_the_timer_running(
    guarded: bool, before: Step, step: Step
) -> None:
    """The root says that there are some, so it is no tree without filters."""
    for form in FORMS:
        bed = Bed(guarded=guarded)
        assert bed.do("link", before, way="out").error is None
        was = _left(bed)
        [timer] = bed.model.timers.running()
        bed.model.timers.when("kill -STOP", lambda bed=bed: bed.model.failing.append(FILTERS))
        said = bed.do(form, step, way="out" if step[0] == "impair" else None)
        assert f"'{FILTERS}' failed on 'test1'" in said.text, form
        assert _left(bed) == was, form
        assert bed.model.timers.running() == [timer], form


def test_a_timer_nobody_knows_stays_out_while_another_one_finishes() -> None:
    """It is judged before the first one clears its port, and no tree can be read after that."""
    for form in FORMS:
        bed = Bed()
        model, timers = bed.model, bed.model.timers
        for port in (80, 81):
            step: Step = ("impair", {"delay": 50, "expire": 60, "port": port})
            assert bed.do("link", step, way="out").error is None
        first, second = timers.running()
        [shell] = [proc for proc in timers.procs if proc.pid == second]
        shell.args += "x"
        timers.fire(first, hold_at="tc filter del")
        timers.when("kill -CONT", lambda model=model: model.failing.append("tc "), after=True)
        said = bed.do(form, ("repair", {}))
        assert said.error or said.status == 1, form
        assert f"kill -CONT -- -{first}" in timers.signals, form
        assert f"kill -CONT -- -{second}" not in timers.signals, form
        assert second not in timers.alive(), form


@pytest.mark.parametrize("answer", ["refused", "lost"])
def test_a_launch_that_was_refused_changed_nothing(answer: str) -> None:
    """The port has the value already. After a lost answer nobody knows, so the old timer waits."""
    again: Step = ("impair", {"delay": 50, "expire": 60, **PORT_80})
    for form in FORMS:
        bed = Bed()
        model, timers = bed.model, bed.model.timers
        assert bed.do("link", again, way="out").error is None
        [timer] = timers.running()

        def launch(model: ReceiveHost = model) -> None:
            if answer == "refused":
                model.fail_nth = model.changes + 1
            else:
                model.timers.lost = "exec -a"

        timers.when("exec -a", launch)
        timers.when("exec -a", lambda model=model: model.failing.append("tc "), after=True)
        said = bed.do(form, again, way="out")
        assert said.error or said.status == 1, form
        assert timers.alive() == [timer], form
        assert timers.stopped(timer) == (answer == "lost"), form


@pytest.mark.parametrize("step", [("impair", {"loss": 1}), ("repair", {})], ids=lambda s: s[0])
def test_a_timer_that_was_to_go_does_not_run_again(
    step: Step, caplog: pytest.LogCaptureFixture
) -> None:
    """Nobody can say what it clears. It is not killed, and then the tree cannot be read either."""
    for form in FORMS:
        bed = Bed()
        model, timers = bed.model, bed.model.timers
        assert bed.do("link", DELAY, way="out").error is None
        [timer] = timers.running()
        [shell] = [proc for proc in timers.procs if proc.pid == timer]
        shell.args += "x"
        timers.refused = {"KILL"}
        timers.when("kill -KILL", lambda model=model: model.failing.append("tc "), after=True)
        caplog.clear()
        said = bed.do(form, step, way="out" if step[0] == "impair" else None)
        assert said.error or said.status == 1, form
        assert timers.stopped(timer), form
        warned = " ".join(r.getMessage() for r in caplog.records)
        assert f"expire timer(s) {timer} on test1 may be left behind" in warned, form
        assert "were removed" not in warned, form


def test_timers_that_cannot_be_listed_again_are_named_with_a_way_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    for form in ("link", "host"):
        bed = Bed()
        assert bed.do(form, DELAY, way="out").error is None
        [timer] = bed.model.timers.running()

        def lose(bed: Bed = bed) -> None:
            bed.model.timers.ps_fails = True

        bed.model.timers.when("kill -STOP", lose, after=True)
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert bed.do(form, ("repair", {})).error is not None
        said = " ".join(r.getMessage() for r in caplog.records)
        assert f"expire timer(s) {timer} on test1 may be left behind" in said
        assert "run 'otto host test1 repair -i eth1 --direction out'" in said


####################
#  One after the other
####################


@pytest.mark.parametrize(("first", "then"), [("link", "host"), ("host", "link")])
class TestEachFormTakesOverTheOthers:
    def test_a_whole_impairment_with_a_timer(self, first: str, then: str) -> None:
        bed = Bed()
        assert bed.do(first, DELAY).error is None
        old = bed.model.timers.running()
        assert bed.do(then, ("impair", {"loss": 2, "expire": 90})).error is None
        assert "delay 50ms loss 2%" in bed.model.tree("eth1").qdisc
        assert len(bed.model.timers.running()) == 2
        assert not set(old) & set(bed.model.timers.alive())
        assert bed.do(first, ("repair", {})).error is None
        assert bed.model.rx.clean
        assert bed.model.tree("eth1").qdisc == ""
        assert bed.model.timers.alive() == []

    def test_a_port_beside_another(self, first: str, then: str) -> None:
        bed = Bed()
        for port in (80, 81):
            step: Step = ("impair", {"delay": 50, "port": port, "expire": 60})
            assert bed.do(first, step).error is None
        assert len(bed.model.timers.running()) == 4
        siblings = set(bed.model.timers.running()[2:])
        assert bed.do(then, ("repair", {"port": 80})).error is None
        assert set(bed.model.timers.running()) == siblings
        assert bed.do(then, ("impair", {"loss": 1, "port": 81})).error is None
        assert "delay 50ms loss 1%" in bed.model.tree("eth1").qdisc
        assert bed.do(first, ("repair", {"port": 81})).error is None
        assert bed.model.rx.clean
        assert bed.model.tree("eth1").qdisc == ""
        assert bed.model.timers.alive() == []


####################
#  Blocks
####################

BLOCKS = ["link", "host"]
EARLIER: dict[str, list[Step]] = {
    "over nothing": [],
    "over a delay": [("impair", {"delay": 50})],
    "over a delay that ends": [DELAY],
    "beside a port": [("impair", {"delay": 7, "port": 81, "expire": 600})],
}
INSIDE: dict[str, dict[str, Any]] = {
    "loss": {"loss": 5},
    "loss that ends": {"loss": 5, "expire": 30},
    "zero": {"delay": 0},
    "a port": {"loss": 5, "port": 80, "expire": 30},
}


@pytest.mark.parametrize(("way", "bed"), PLACED.values(), ids=PLACED)
@pytest.mark.parametrize("before", EARLIER.values(), ids=EARLIER)
@pytest.mark.parametrize("options", INSIDE.values(), ids=INSIDE)
def test_a_block_sends_the_same_commands(
    options: dict[str, Any], before: list[Step], way: str | None, bed: dict[str, Any]
) -> None:
    seen: dict[str, Any] = {}
    for form in BLOCKS:
        there = Bed(**bed)
        for step in before:
            assert there.do(form, step, way=way).error is None
        was = _left(there)
        inside: list[Any] = []
        said = there.in_block(
            form, options, way=way, body=lambda there=there, to=inside: to.append(_left(there))
        )
        seen[form] = (there.changes(), inside, _left(there), said.error)
        assert _left(there) == was or said.error, form
    assert seen["host"] == seen["link"]


BLOCK_FAILS: dict[str, Callable[[Bed], None]] = {
    **FAILURES,
    "somebody else": lambda bed: bed.model._tc(f"tc qdisc del dev {IFB} root"),
    "a timer that stays": lambda bed: bed.model.timers.deaf.update(
        KILL={bed.model.timers.newest()}
    ),
}


@pytest.mark.parametrize("fail", BLOCK_FAILS.values(), ids=BLOCK_FAILS)
@pytest.mark.parametrize("at", ["entry", "exit"])
def test_a_block_fails_alike(
    at: str, fail: Callable[[Bed], None], caplog: pytest.LogCaptureFixture
) -> None:
    ended: list[Any] = []
    for form in BLOCKS:
        bed, ran = Bed(), []
        assert bed.do(form, DELAY).error is None
        if at == "entry":
            fail(bed)

        def body(bed: Bed = bed, ran: list[bool] = ran) -> None:
            ran.append(True)
            if at == "exit":
                fail(bed)

        said = bed.in_block(form, {"loss": 5, "expire": 90}, body=body)
        ended.append((said.error, ran, _left(bed)))
        # An answer that is lost is no failure when the read after it shows that all is there.
        if at == "exit" and fail is not _lose_an_answer:
            assert said.error in (ImpairmentRestoreError, asyncio.CancelledError), said.text
    assert ended[0] == ended[1]


@pytest.mark.parametrize("options", INSIDE.values(), ids=INSIDE)
def test_both_forms_preview_a_block_alike(options: dict[str, Any]) -> None:
    """The plan is that of an impair, and no command is sent before, in or after the body."""
    for form in BLOCKS:
        bed, ran = Bed(), []
        said = bed.in_block(form, options, dry_run=True, body=lambda ran=ran: ran.append(True))
        assert said == bed.do(form, ("impair", options), dry_run=True)
        assert "would" in said.text
        assert ran == [True]
        assert bed.model.commands == []
