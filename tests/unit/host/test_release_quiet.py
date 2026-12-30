"""``release_quiet``: the silence that ends a single-client line's release, and who sets it.

A host's own entry wins over its OS profile, the profile over what the host
class redeclares, and the class over the default of remote hosts in general.
The value reaches every client that can hold such a line, and the bound of a
release grows with it.
"""

import asyncio
import math
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from otto.host import host as host_mod
from otto.host import telnet
from otto.host.command_frame import ZephyrFrame
from otto.host.connections import ConnectionManager, TelnetTarget
from otto.host.element import Element
from otto.host.embedded_host import EmbeddedHost, ZephyrHost
from otto.host.login_proxy import Cred
from otto.host.options import DEFAULT_RELEASE_QUIET, ConsoleOptions, TelnetOptions
from otto.host.os_profile import register_host_class, register_os_profile
from otto.host.remote_host import RemoteHost
from otto.host.telnet import CONSOLE_QUIESCE_BUDGET, release_budget, release_telnet_stream
from otto.host.unix_host import UnixHost
from tests._fixtures.host_build import build_host
from tests.unit.host._telnet_fakes import RecordingReader, fake_stream

CREDS = [{"login": "u", "password": "p"}]
CONSOLE = {"server": "ts1", "port": 4001}
_OPTIONS = ConsoleOptions(server="ts1", port=4001)
LOGOUT = 2 * _OPTIONS.login_timeout + _OPTIONS.settle
"""What a console's logout may take before its release: two reads and a settle."""


@dataclass(slots=True, kw_only=True, repr=False, eq=False)
class SlowRtosHost(EmbeddedHost):
    """A custom class whose devices pause longer than most."""

    release_quiet: float = 0.8


def _unix_console(**fields: Any) -> dict[str, Any]:
    entry = {"ip": "192.0.2.1", "creds": CREDS, "console_options": CONSOLE}
    return entry | {"valid_terms": ["console"]} | fields


def _telnet_shell(os_type: str, **fields: Any) -> dict[str, Any]:
    return {"ip": "192.0.2.2", "os_type": os_type, "command_frame": "zephyr"} | fields


@pytest.fixture
def _slow_rtos() -> None:
    register_host_class("slow-rtos", SlowRtosHost)


KINDS = [
    pytest.param("unix", _unix_console, DEFAULT_RELEASE_QUIET, id="unix-console"),
    pytest.param("zephyr", lambda **f: _telnet_shell("zephyr") | f, 0.45, id="zephyr-telnet"),
    pytest.param("slow-rtos", lambda **f: _telnet_shell("slow-rtos") | f, 0.8, id="custom-class"),
]


@pytest.mark.usefixtures("_slow_rtos")
class TestWhoSetsIt:
    def test_the_general_default_is_half_a_second(self):
        assert DEFAULT_RELEASE_QUIET == 0.5
        assert build_host(_unix_console()).release_quiet == 0.5
        assert build_host(_telnet_shell("embedded")).release_quiet == 0.5
        assert UnixHost(ip="192.0.2.1", element=Element(name="e")).release_quiet == 0.5

    @pytest.mark.parametrize(("base", "entry", "class_value"), KINDS)
    def test_each_level_wins_over_the_ones_below(self, base, entry, class_value):
        register_os_profile("lossy-line", base=base, defaults={"release_quiet": 1.25})
        assert build_host(entry()).release_quiet == class_value
        assert build_host(entry(os_type="lossy-line")).release_quiet == 1.25
        assert build_host(entry(os_type="lossy-line", release_quiet=3)).release_quiet == 3.0
        assert build_host(entry(release_quiet=0.1)).release_quiet == 0.1

    def test_a_console_hosts_own_console_options_keep_its_profiles_value(self):
        register_os_profile(
            "lossy-line",
            base="unix",
            defaults={"release_quiet": 1.25, "console_options": {"server": "other", "port": 1}},
        )
        host = build_host(_unix_console(os_type="lossy-line"))
        assert host.console_options.server == "ts1"
        assert host.release_quiet == 1.25


class TestWhatItAccepts:
    BAD = (0, -1, math.inf, math.nan, "0.5", True, None)

    @pytest.mark.parametrize("bad", BAD, ids=repr)
    def test_a_lab_entry_with_a_bad_value_is_refused(self, bad):
        with pytest.raises((ValidationError, ValueError), match="release_quiet"):
            build_host(_telnet_shell("zephyr", release_quiet=bad))

    @pytest.mark.parametrize("bad", BAD, ids=repr)
    @pytest.mark.parametrize(
        "build",
        [UnixHost, partial(EmbeddedHost, command_frame=ZephyrFrame()), ZephyrHost],
        ids=["unix", "embedded", "zephyr"],
    )
    def test_a_host_built_in_code_with_a_bad_value_is_refused(self, build, bad):
        with pytest.raises((TypeError, ValueError), match="release_quiet"):
            build(ip="192.0.2.1", element=Element(name="e"), release_quiet=bad)

    @pytest.mark.parametrize("bad", BAD, ids=repr)
    def test_so_is_one_whose_class_builds_its_own_connections(self, bad):
        """The host itself refuses the value, whatever its connections are given."""

        @dataclass(slots=True, kw_only=True, repr=False, eq=False)
        class OwnConnections(UnixHost):
            def _build_connections(self) -> ConnectionManager:
                return ConnectionManager(
                    ip=self.ip, creds=[], term="ssh", name=self.name, host_id=self.id
                )

        with pytest.raises((TypeError, ValueError), match="release_quiet"):
            OwnConnections(ip="192.0.2.1", element=Element(name="e"), release_quiet=bad)

    @pytest.mark.parametrize("bad", BAD, ids=repr)
    def test_so_is_one_of_a_family_of_its_own(self, bad):
        @dataclass(kw_only=True)
        class OwnFamily(RemoteHost):
            """A remote family with nothing but the shared fields."""

            get = put = None  # type: ignore[assignment]

        with pytest.raises((TypeError, ValueError), match="release_quiet"):
            OwnFamily(ip="192.0.2.1", element=Element(name="e"), release_quiet=bad)


class TestWhereItGoes:
    @pytest.mark.parametrize("quiet", [0.45, 3.0])
    def test_both_clients_and_the_allowance_have_the_hosts_value(self, quiet):
        manager = ConnectionManager(
            ip="192.0.2.1",
            creds=[Cred(login="u", password="p")],
            term="console",
            name="h",
            host_id="h",
            telnet_options=TelnetOptions(single_client_console=True),
            console_options=ConsoleOptions(server="s", port=1),
            release_quiet=quiet,
        )
        target = TelnetTarget("192.0.2.1", 23)
        for new_client in (manager._new_telnet_client, manager._new_console_client):
            assert new_client(target, credentials=("u", None)).release_quiet == quiet
        assert manager.release_allowance() == release_budget(quiet)
        assert manager.release_allowance(term="telnet") == release_budget(quiet)

    def test_a_built_host_hands_it_to_its_connections(self):
        for host in (
            build_host(_unix_console(release_quiet=1.5)),
            build_host(_telnet_shell("zephyr", release_quiet=1.5)),
        ):
            assert host._connections._release_quiet == 1.5

    @pytest.mark.parametrize(
        ("entry", "allowance"),
        [
            pytest.param(_unix_console(release_quiet=12.0), 13.5 + LOGOUT, id="console"),
            pytest.param(
                _unix_console(
                    release_quiet=12.0, console_options=CONSOLE | {"login": False, "logout": False}
                ),
                13.5,
                id="console-without-logout",
            ),
            pytest.param(_telnet_shell("zephyr", release_quiet=12.0), 13.5, id="telnet"),
            pytest.param(_unix_console(valid_terms=["ssh"], release_quiet=12.0), 0.0, id="ssh"),
        ],
    )
    @pytest.mark.asyncio
    async def test_what_a_reboot_wait_closes_has_time_for_it(self, monkeypatch, entry, allowance):
        """A fresh probe's throwaway manager and an uptime question's connections alike."""
        host = build_host(entry)
        assert host._teardown_bound() == host_mod._FRESH_CLOSE_S + allowance
        monkeypatch.setattr(host_mod, "_FRESH_CLOSE_S", 0.2 - allowance)
        steps: list[str] = []

        async def close(_self: Any) -> None:
            steps.append("close")
            await asyncio.sleep(0.02)
            steps.append("closed")

        async def answered(*_args: Any) -> None:
            return None

        monkeypatch.setattr(type(host), "_close", close)
        monkeypatch.setattr(ConnectionManager, "close", close)
        monkeypatch.setattr(type(host), "_probe_with", answered)
        await host._probe_fresh(1.0)
        await host._drop_connections()
        assert len(steps) >= 4
        assert steps == ["close", "closed"] * (len(steps) // 2)

    @pytest.mark.parametrize("logged_in", [True, False])
    def test_an_open_console_counts_the_logout_its_own_client_owes(self, logged_in):
        """A setup hook logs in on a console whose options ask for no login."""
        host = build_host(_unix_console(console_options=CONSOLE | {"login": not logged_in}))
        before = host._teardown_bound()
        client = host._connections._new_console_client(
            TelnetTarget("ts1", 4001), credentials=("u", None)
        )
        client._logged_in = logged_in
        host._connections._console_conn = client
        assert host._teardown_bound() - before == pytest.approx(LOGOUT if logged_in else -LOGOUT)

    @pytest.mark.asyncio
    async def test_a_fresh_probes_bound_is_of_its_own_connections(self, monkeypatch):
        host = build_host(_unix_console())
        fresh = host._build_connections()
        monkeypatch.setattr(fresh, "close_allowance", lambda: 1000.0)
        monkeypatch.setattr(type(host), "_build_connections", lambda _self: fresh)
        bounds: list[float] = []
        real = asyncio.wait_for

        async def bounded(awaitable: Any, timeout: float) -> Any:
            bounds.append(timeout)
            return await real(awaitable, timeout)

        async def answered(*_args: Any) -> None:
            return None

        monkeypatch.setattr(type(host), "_probe_with", answered)
        monkeypatch.setattr(asyncio, "wait_for", bounded)
        await host._probe_fresh(1.0)
        assert bounds[-1] == host_mod._FRESH_CLOSE_S + 1000.0


class TestTheBound:
    def test_only_a_silence_above_the_default_widens_it(self):
        assert release_budget(DEFAULT_RELEASE_QUIET) == CONSOLE_QUIESCE_BUDGET == 2.0
        assert release_budget(0.45) == 2.0
        assert release_budget(3.0) == 4.5

    @pytest.mark.asyncio
    async def test_a_silence_above_the_old_bound_is_reached(self, monkeypatch):
        """A quiet line closes gracefully although its silence is longer than the default bound."""
        monkeypatch.setattr(telnet, "CONSOLE_QUIESCE_BUDGET", 0.6)
        loop = asyncio.get_running_loop()
        events: list[str] = []
        stream = fake_stream(events)
        start = loop.time()
        await release_telnet_stream(*stream, single_client=True, quiet=0.8)
        assert loop.time() - start >= 0.8
        assert events == ["close"]

    @pytest.mark.asyncio
    async def test_a_pause_shorter_than_the_silence_is_not_the_end(self):
        """The device resends a lost packet after 300 ms; the release still reads it."""
        events: list[str] = []
        reader = RecordingReader(events, [b"one", b"two"], gap=0.3)
        await release_telnet_stream(*fake_stream(events, reader), single_client=True)
        assert events == ["read:one", "read:two", "close"]

    @pytest.mark.asyncio
    async def test_a_failed_open_waits_for_the_hosts_silence(self, monkeypatch):
        """An open cancelled after the stream was built is released with the host's value."""
        seen: list[float] = []

        async def release(*args: Any, quiet: float, **kwargs: Any) -> None:
            seen.append(quiet)

        monkeypatch.setattr(telnet, "release_telnet_stream", release)
        monkeypatch.setattr(telnet, "_stop_negotiation", lambda protocol: None)
        reader, writer, transport = fake_stream([])
        record = telnet._OpenRecord()
        record.transport = transport
        record.protocol = SimpleNamespace(reader=reader, writer=writer)
        await telnet._release_failed_open(record, single_client=True, quiet=1.5)
        assert seen == [1.5]
