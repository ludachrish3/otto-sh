"""``probe`` asks whether telnet's no-operation command stays out of what the shell reads.

The measurement itself is :mod:`tests.unit.host.test_measure_noop`'s. Here: when
it is asked, that nothing of otto's own disturbs it until the host is closed,
and what a real ``probe()`` of a real shell then says and has pasted.
"""

import asyncio
import re
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import copy_context
from dataclasses import dataclass, replace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from otto.host.command_frame import ZephyrFrame
from otto.host.element import Element
from otto.host.embedded_host import EmbeddedHost
from otto.host.options import SnmpOptions
from otto.host.os_profile import copy_host, register_os_profile
from otto.host.survey import engine
from otto.host.survey.report import survey_report
from otto.logger.mode import LogMode
from otto.utils import Status
from tests._fixtures.host_build import build_host
from tests._fixtures.interactive_shell import SHELL_ARGV, shell_env
from tests.unit.host.survey._seams import unix
from tests.unit.host.survey.test_report import _paste
from tests.unit.host.test_measure_noop import (
    _COMMAND,
    _LITERAL,
    _HidesBoth,
    _Qemu,
    _Telnetd,
)
from tests.unit.host.test_telnet_noop import (
    _BACKSTOP,
    _KINDS,
    _NOP,
    _QUICK_OPEN,
    _before_the_next_write,
    _FarEnd,
    _hears,
    _host,
    _LocalHop,
    _Parser,
    _through,
    registry,  # noqa: F401 — autouse: nothing of these tests reaches the process's registry
)

_OPTION = "accepts_iac_nop"


async def _checked(host: Any, *, budget: float = _BACKSTOP) -> engine.Survey:
    survey = engine.Survey()
    await engine._check_noop(host, survey, engine._Deadline(budget))
    return survey


# ---------------------------------------------------------------------------
# Nothing of otto's own disturbs it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("opened", ["before", "meanwhile"])
@pytest.mark.parametrize("term", _KINDS)
@pytest.mark.asyncio
async def test_no_output_is_answered_until_the_host_is_closed(term: str, opened: str):
    """The stream that is open and a new one alike; the one after the close answers again."""
    async with _FarEnd() as far:
        host = _host(term, far.port, telnet=True, console=True)
        try:
            client = await getattr(host._connections, term)() if opened == "before" else None
            host._connections._leave_output_unanswered()
            client = client or await getattr(host._connections, term)()
            await far.connected()
            await _before_the_next_write(client, far)
            await _hears(client, far)
            assert await _before_the_next_write(client, far) == b""
            await host.close()
            client = await getattr(host._connections, term)()
            await far.connected(2)
            await _before_the_next_write(client, far)
            await _hears(client, far)
            assert await _before_the_next_write(client, far) == _NOP
        finally:
            await host.close()


@asynccontextmanager
async def _shell(kind: Callable[[], Any]) -> AsyncIterator[tuple[_Telnetd, int]]:
    """A server of *kind* with a real bash, and its port."""
    with tempfile.TemporaryDirectory(prefix="otto-noop-") as home:
        telnetd = _Telnetd(kind, SHELL_ARGV["bash"], shell_env("bash", home, home))
        try:
            yield telnetd, await telnetd.start()
        finally:
            await telnetd.close()


@asynccontextmanager
async def _behind(kind: Callable[[], Any], term: str, *, on: bool) -> AsyncIterator[Any]:
    """A host whose connections go through a hop, and its server."""
    async with _shell(kind) as (telnetd, port):
        host = _host(term, port, telnet=on, console=on)
        try:
            yield host, telnetd
        finally:
            await host.close()


@pytest.fixture
def last_step_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """A survey that only opens the host's own session: after that its last step alone is real."""

    async def own_session(self: Any) -> None:
        self.own_ok = (await self.host.run("true")).is_ok

    monkeypatch.setattr(engine._UnixSurvey, "declared_logins", own_session)
    for tier in ("session_tier", "inventory_tier", "snmp_tier", "extra_dials", "nc_rung_tier"):
        monkeypatch.setattr(engine._UnixSurvey, tier, AsyncMock(return_value=None))


@pytest.mark.parametrize("caller", ["probe", "run_survey"])
@pytest.mark.parametrize(("kind", "intact"), [(_Parser, True), (_Qemu, False)])
@pytest.mark.parametrize("term", _KINDS)
@pytest.mark.asyncio
async def test_a_wrong_value_disturbs_neither_the_survey_nor_the_close(
    term: str, kind: Callable[[], Any], intact: bool, caller: str, last_step_only: None
):
    """It is on. With QEMU's server the answers would eat what otto types, and no command runs.

    So nothing is answered on any session, a pooled one included, until all are closed.
    """
    async with _behind(kind, term, on=True) as (host, telnetd):
        if intact:  # the other server would spoil a command before the survey
            assert (await host.exec("echo before")).output == "before"
            telnetd.got.clear()
        if caller == "probe":
            said = [str(line) for line in (await host.probe()).value]
        else:
            said = [str(line) for line in survey_report(host, await engine.run_survey(host))]
        assert (await host.exec("echo pooled")).output == "pooled"
        assert (await host.run("echo fine")).only.output == "fine"
        await host.close()
        # The last answer from before the survey can arrive after the clear.
        wire = re.sub(rb"^(?:\xff\xf1)+", b"", bytes(telnetd.got))
    [line] = [line for line in said if f"{_OPTION}: " in line and "on port" in line]
    assert ("arrived intact" in line) is intact
    assert wire.count(_COMMAND) == wire.count(_LITERAL) == 1
    assert _NOP not in wire.replace(_COMMAND, b"").replace(_LITERAL, b"")


# ---------------------------------------------------------------------------
# When it is asked
# ---------------------------------------------------------------------------


def _embedded() -> EmbeddedHost:
    return EmbeddedHost(
        element=Element(name="z1"),
        ip="127.0.0.1",
        creds=[],
        command_frame=ZephyrFrame(),
        snmp=SnmpOptions(),
        log=LogMode.QUIET,
    )


@pytest.mark.parametrize("why", ["direct", "no-session"])
@pytest.mark.asyncio
async def test_nothing_is_asked_and_nothing_said(why: str):
    """Without a hop the setting does nothing; and no session is opened to ask."""
    async with _behind(_Parser, "telnet", on=True) as (host, telnetd):
        if why == "direct":
            _through(host._connections, None)
            await host.run("true")
        telnetd.got.clear()
        survey = await _checked(host)
        assert survey.noop is None
        assert telnetd.got == b""


@pytest.mark.parametrize(("family", "asked"), [("unix", [True]), ("embedded", [])])
@pytest.mark.asyncio
async def test_it_is_the_last_step_of_a_survey_that_opened_a_session(
    family: str, asked: list[bool], seams: dict[str, list], monkeypatch: pytest.MonkeyPatch
):
    """A host that hangs in it has every other row by then."""
    had: list[bool] = []

    async def check(host: Any, survey: engine.Survey, deadline: Any) -> None:
        had.append(bool(seams["snmp"]) and survey.nc_rungs is not None)

    monkeypatch.setattr(engine, "_check_noop", check)
    monkeypatch.setattr(engine, "sweep_ports", AsyncMock(return_value=[]))
    host = unix() if family == "unix" else _embedded()
    monkeypatch.setattr(host.connections, "telnet", AsyncMock())
    survey = await engine.run_survey(host)
    assert survey.verdicts
    assert had == asked


@pytest.mark.parametrize("why", ["no-time-left", "its-turn-is-taken"])
@pytest.mark.asyncio
async def test_it_is_not_measured_and_says_why(why: str):
    """Nothing is typed."""
    async with _behind(_Parser, "telnet", on=False) as (host, telnetd):
        await host.run("true")
        telnetd.got.clear()
        if why == "its-turn-is-taken":
            outside = copy_context()  # a task made inside the turn would share it
            async with host._default_line_turn():
                survey = await outside.run(asyncio.create_task, _checked(host, budget=0.05))
        else:
            survey = await _checked(host, budget=0)
        assert survey.noop is not None
        assert survey.noop.answer.intact is None
        assert survey.noop.answer.reason
        assert telnetd.got == b""
        assert (await host.run("echo fine")).only.output == "fine"


# ---------------------------------------------------------------------------
# What a probe says, and what is pasted
# ---------------------------------------------------------------------------


def _table(key: str, port: int) -> dict[str, Any]:
    """An entry's options table for the server of a test at *port*."""
    table: dict[str, Any] = {"port": port, "login": False, "extra": _QUICK_OPEN}
    if key == "console_options":
        table |= {"server": "srv", "dial": "direct", "logout": False, "settle": 0}
    return table


_ADDRESS = {"telnet_options": ("port",), "console_options": ("server", "port", "dial")}
"""The fields of an options table that say which server it is about."""


@dataclass
class _Probed:
    """One ``probe()`` of a host built from *entry*, and how that host is built."""

    key: str
    entry: dict[str, Any]
    preferred: dict[str, Any]
    server: dict[str, Any]
    """The address fields of the connection that was probed."""
    done: Any

    @property
    def lines(self) -> list[str]:
        """The lines of the report and the pin that name the option."""
        return [str(line) for line in self.done.value if _OPTION in str(line)]

    def then(self, entry: dict[str, Any]) -> tuple[dict, bool]:
        """Build the host again: its server on an ordinary run, and the setting."""
        host = build_host(entry, preferences={".*": {self.key: self.preferred}})
        options = getattr(host, self.key)
        return {n: getattr(options, n) for n in _ADDRESS[self.key]}, options.accepts_iac_nop

    def pasted(self, member: str) -> tuple[dict, bool]:
        return self.then(_paste(self.entry, [member]))


@pytest.fixture
def probed(last_step_only: None) -> Callable[..., Any]:
    """Probe a host built from an entry, in front of a server of *kind*, and close it.

    *entry*, *profile*, *preferred* and *given* are what the entry, its OS
    profile, a product's preference and the caller say of the options; a
    ``port`` of ``_HERE`` is the server's. *described* says which of the first
    two holds the rest of the table.
    """

    async def probe(
        kind: Callable[[], Any],
        *,
        key: str = "telnet_options",
        described: str = "entry",
        **said: "dict[str, Any]",
    ) -> _Probed:
        async with _shell(kind) as (_telnetd, port):
            said[described] = {**_table(key, port), **said.get(described, {})}
            ours, theirs, preferred, given = (
                {k: port if v is _HERE else v for k, v in said.get(layer, {}).items()}
                for layer in ("entry", "profile", "preferred", "given")
            )
            term = key.removesuffix("_options")
            register_os_profile("noop-os", base="unix", defaults={key: theirs} if theirs else {})
            entry: dict[str, Any] = {
                "ip": "127.0.0.1",
                "os_type": "noop-os",
                "term": term,
                "valid_terms": [term],
                "creds": [{"login": "user", "password": "secret"}],
                "release_quiet": 0.01,
                **({key: ours} if ours else {}),
            }
            host = build_host(entry, preferences={".*": {key: preferred}} if preferred else None)
            if given:  # as get_host(..., telnet_options=...) does
                host = copy_host(host, **{key: replace(getattr(host, key), **given)})
            server = {n: getattr(getattr(host, key), n) for n in _ADDRESS[key]}
            assert server["port"] == port
            _through(host._connections, _LocalHop())
            try:
                done = await host.probe()
            finally:
                await host.close()
        return _Probed(key, entry, preferred, server, done)

    return probe


_HERE = object()
_ON, _OFF = {_OPTION: True}, {_OPTION: False}


@pytest.mark.parametrize(
    ("key", "how"),
    [
        ("telnet_options", {}),
        ("telnet_options", {"entry": _OFF}),
        ("console_options", {}),
        ("console_options", {"entry": _OFF}),
        ("telnet_options", {"described": "profile"}),
        ("telnet_options", {"described": "profile", "entry": {"login": False}}),
        ("telnet_options", {"described": "profile", "profile": {"port": 1}, "given": "here"}),
        ("telnet_options", {"entry": {"port": 1}, "given": "here"}),
        ("console_options", {"entry": {"port": 1}, "given": "here"}),
        (
            "console_options",
            {
                "entry": {"server": "other", "dial": "ssh"},
                "given": {"server": "srv", "dial": "direct"},
            },
        ),
    ],
    ids=[
        "nothing",
        "off",
        "console-nothing",
        "console-off",
        "the-profile-s-table",
        "the-profile-s-port",
        "probed-at-another-port-than-the-profile-s",
        "probed-at-another-port",
        "console-probed-at-another-port",
        "console-probed-at-another-server",
    ],
)
@pytest.mark.asyncio
async def test_a_word_that_arrived_offers_the_setting_for_that_server(probed, key: str, how: dict):
    """Once pasted it is on for the server that was measured, and for no other.

    It was seen, not proved: it stands apart from the pin, and nothing is contradicted.
    """
    if how.get("given") == "here":
        how = {**how, "given": {"port": _HERE}}
    got = await probed(_Parser, key=key, **how)
    [said, member] = got.lines
    assert said.startswith(
        f"{key}.{_OPTION}: on port {got.server['port']} a word with telnet's no-operation command "
        "in it arrived intact; the setting is off. "
    )
    lines = [str(line) for line in got.done.value]
    assert lines[lines.index(member) + 1].startswith("Seen, not proved: turn it off again if")
    assert got.pasted(member) == (got.server, True)
    assert got.done.status is Status.Success


@pytest.mark.parametrize("key", ["telnet_options", "console_options"])
@pytest.mark.asyncio
async def test_what_the_entry_writes_beside_it_is_kept(probed, key: str):
    """Pasting replaces the entry's table; what is not printed is named."""
    got = await probed(_Parser, key=key)
    written = dict(got.entry[key])
    del written["extra"]
    assert _paste(got.entry, [got.lines[1]])[key] == {**written, _OPTION: True}
    lines = [str(line) for line in got.done.value]
    assert any("extra" in line and "keep it when you paste" in line for line in lines)


@pytest.mark.parametrize(
    ("key", "how", "contradicted"),
    [
        ("telnet_options", {"entry": _ON}, True),
        ("telnet_options", {"entry": {_OPTION: "true"}}, True),
        ("console_options", {"entry": _ON}, True),
        ("telnet_options", {"entry": _ON, "given": _OFF}, True),
        ("telnet_options", {"profile": _ON}, False),
        ("telnet_options", {"described": "profile", "profile": _ON}, False),
    ],
    ids=[
        "written",
        "written-as-a-string",
        "console-written",
        "written-and-off-for-the-caller",
        "on-in-the-profile",
        "only-the-profile",
    ],
)
@pytest.mark.asyncio
async def test_a_changed_word_turns_it_off_for_that_server(
    probed, key: str, how: dict, contradicted: bool, caplog
):
    """It contradicts the entry only where that itself writes it as on."""
    got = await probed(_Qemu, key=key, **how)
    [said, *more] = got.lines
    assert "was changed; the setting is on. Turn it off" in said
    [member] = [line for line in more if line.startswith(f'"{key}"')]
    assert got.pasted(member) == (got.server, False)
    assert got.done.status is (Status.Unstable if contradicted else Status.Success)
    assert _warned(caplog, key) is contradicted


def _warned(caplog: pytest.LogCaptureFixture, key: str) -> bool:
    said = f"{key}.{_OPTION} is declared true but measured false"
    return any(said in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    ("kind", "how", "named", "contradicted"),
    [
        (_Parser, {"preferred": _OFF}, _OPTION, False),
        (_Parser, {"entry": _ON, "preferred": _OFF}, _OPTION, False),
        (_Parser, {"entry": {"port": 1}, "preferred": {"port": _HERE}}, "port", False),
        (_Parser, {"preferred": {"port": 1}, "given": {"port": _HERE}}, "port", False),
        (
            _Parser,
            {"preferred": {"port": 1, **_ON}, "given": {"port": _HERE}},
            f"port and {_OPTION}",
            False,
        ),
        (_Qemu, {"preferred": _ON}, _OPTION, False),
        (_Qemu, {"preferred": {_OPTION: "true"}}, _OPTION, False),
        (_Qemu, {"preferred": _ON, "given": _OFF}, _OPTION, False),
        (_Qemu, {"entry": _ON, "preferred": _ON}, _OPTION, False),
        (_Qemu, {"entry": {"port": 1, **_ON}, "preferred": {"port": _HERE}}, "port", True),
        (
            _Qemu,
            {"entry": _ON, "preferred": {"port": _HERE}, "given": _OFF},
            "port",
            True,
        ),
    ],
    ids=[
        "off",
        "off-over-the-entry",
        "port",
        "probed-at-another-port",
        "on-at-another-port",
        "changed-on",
        "changed-on-by-a-string",
        "changed-on-and-off-for-the-caller",
        "changed-both-on",
        "changed-port",
        "changed-port-and-off-for-the-caller",
    ],
)
@pytest.mark.asyncio
async def test_where_a_product_sets_it_the_report_says_so_and_no_more(
    probed, kind, how: dict, named: str, contradicted: bool, caplog
):
    """Several products can set it, each for many hosts: no line to paste is right for all.

    The entry's own ``true`` is still a contradiction where a product sets only the port.
    """
    got = await probed(kind, **how)
    [line] = got.lines
    assert f"on port {got.server['port']} " in line
    assert f"[host_preferences] sets {named} for this host" in line
    turn = "on there for this host only" if kind is _Parser else "off there,"
    assert f"turn {_OPTION} {turn}" in line
    assert ("other hosts need a measurement of their own" in line) is (kind is _Parser)
    assert "probe again without overrides" in line
    assert "paste" not in line
    assert _warned(caplog, got.key) is contradicted
    assert got.done.status is (Status.Unstable if contradicted else Status.Success)


@pytest.mark.parametrize(
    ("kind", "says", "how"),
    [
        (_Parser, "arrived intact; the setting is on", {"entry": _ON}),
        (_Parser, "arrived intact; the setting is on", {"preferred": {"port": _HERE, **_ON}}),
        (_Parser, "arrived intact; the setting is on", {"entry": _ON, "given": _OFF}),
        (_Parser, "arrived intact; the setting is on", {"preferred": _ON, "given": _OFF}),
        (_Qemu, "was changed; the setting is off", {}),
        (_Qemu, "was changed; the setting is off", {"given": _ON}),
        (_Qemu, "was changed; the setting is off", {"entry": _ON, "preferred": _OFF}),
        (_Qemu, "was changed; the setting is off", {"entry": {"port": 1, **_ON}, "given": "here"}),
        (_HidesBoth, "not measured: ", {"entry": _ON}),
    ],
    ids=[
        "on",
        "preferred-on",
        "off-for-the-caller",
        "preferred-on-and-off-for-the-caller",
        "off",
        "on-for-the-caller",
        "off-over-the-entry",
        "on-for-another-port",
        "not-measured",
    ],
)
@pytest.mark.asyncio
async def test_where_the_setting_is_right_only_the_result_is_said(probed, kind, says, how):
    """Right on an ordinary run of the host, whatever this caller put over it."""
    if how.get("given") == "here":
        how = {**how, "given": {"port": _HERE}}
    got = await probed(kind, **how)
    [line] = got.lines
    assert f"on port {got.server['port']} " in line or "not measured" in says
    assert line.split(says)[1] == "" or "not measured" in says
    assert got.done.status is Status.Success
