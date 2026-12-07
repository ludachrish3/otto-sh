"""A term reports the two ends of its session: ``SessionEnds`` and ``RemoteHost.session_ends``."""

from typing import Any

import pytest

from otto.host.connections import (
    SSH_CONNECTION_COMMAND,
    TERM_BACKENDS,
    ConnectionManager,
    SessionEnds,
    parse_session_ends,
    register_term_backend,
)
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandResult, Results
from otto.utils import Status


def _manager(term: str) -> ConnectionManager:
    return ConnectionManager(ip="10.0.0.2", creds=[], term=term, name="h", host_id="h")


def _host(term: str = "ssh") -> UnixHost:
    return UnixHost(
        ip="10.0.0.2",
        element=Element(name="target"),
        creds=[Cred(login="user", password="pass")],
        valid_terms=["ssh", "telnet"],
        term=term,
        log=LogMode.QUIET,
    )


def test_parse_session_ends_reads_the_four_fields():
    assert parse_session_ends("10.0.0.9 51234 10.0.0.2 22\n") == SessionEnds(
        server_address="10.0.0.2", server_port=22, client_address="10.0.0.9"
    )


@pytest.mark.parametrize(
    "output",
    ["", "\n", "10.0.0.9 51234 10.0.0.2", "10.0.0.9 51234 10.0.0.2 0", "10.0.0.9 x 10.0.0.2 22"],
)
def test_parse_session_ends_empty_and_malformed_are_none(output: str):
    assert parse_session_ends(output) is None


def test_parse_session_ends_keeps_ipv6_strings_intact():
    assert parse_session_ends("fd00::9 51234 fd00::2 2222") == SessionEnds(
        server_address="fd00::2", server_port=2222, client_address="fd00::9"
    )


def test_ssh_term_reports_and_telnet_and_console_do_not():
    assert _manager("ssh").session_ends_command() == SSH_CONNECTION_COMMAND
    assert _manager("telnet").session_ends_command() is None
    assert _manager("console").session_ends_command() is None


def test_a_custom_term_class_has_no_session_ends_by_default():
    class MyTerm(ConnectionManager):
        pass

    register_term_backend("myterm", MyTerm, host_families=frozenset({"unix"}), authenticates=True)
    try:
        assert "myterm" in TERM_BACKENDS
        assert (
            MyTerm(ip="h", creds=[], term="myterm", name="h", host_id="h").session_ends_command()
            is None
        )
    finally:
        TERM_BACKENDS.unregister(name="myterm")


class _Recorder:
    def __init__(self, output: str, status: Status = Status.Success) -> None:
        self.calls: list[dict[str, Any]] = []
        self._output = output
        self._status = status

    async def __call__(self, host: object, cmds: Any, **options: Any) -> Results:
        self.calls.append({"host": host, "cmds": cmds, **options})
        return Results.collect(
            items=[CommandResult(command=str(cmds), output=self._output, status=self._status)]
        )


@pytest.mark.asyncio
async def test_session_ends_never_elevated(monkeypatch: pytest.MonkeyPatch):
    host = _host()
    recorder = _Recorder("10.0.0.9 51234 10.0.0.2 22\n")
    monkeypatch.setattr("otto.host.remote_host.run_own", recorder)
    ends = await host.session_ends()
    assert ends == SessionEnds(server_address="10.0.0.2", server_port=22, client_address="10.0.0.9")
    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert call["host"] is host
    assert call["cmds"] == SSH_CONNECTION_COMMAND
    assert "sudo" not in call["cmds"]
    assert "sudo" not in call
    assert call.get("user") is None
    assert call["log"] is LogMode.NEVER


@pytest.mark.asyncio
async def test_session_ends_of_a_failed_run_or_empty_variable_is_none(
    monkeypatch: pytest.MonkeyPatch,
):
    host = _host()
    monkeypatch.setattr("otto.host.remote_host.run_own", _Recorder("\n"))
    assert await host.session_ends() is None
    monkeypatch.setattr(
        "otto.host.remote_host.run_own", _Recorder("10.0.0.9 1 10.0.0.2 22", Status.Failed)
    )
    assert await host.session_ends() is None


@pytest.mark.asyncio
async def test_a_term_without_the_capability_runs_nothing(monkeypatch: pytest.MonkeyPatch):
    host = _host(term="telnet")
    recorder = _Recorder("10.0.0.9 51234 10.0.0.2 22")
    monkeypatch.setattr("otto.host.remote_host.run_own", recorder)
    assert await host.session_ends() is None
    assert recorder.calls == []


@pytest.mark.asyncio
async def test_session_ends_is_none_under_dry_run(monkeypatch: pytest.MonkeyPatch):
    host = _host()
    recorder = _Recorder("10.0.0.9 51234 10.0.0.2 22")
    monkeypatch.setattr("otto.host.remote_host.run_own", recorder)
    monkeypatch.setattr("otto.host.remote_host.is_dry_run", lambda: True)
    assert await host.session_ends() is None
    assert recorder.calls == []
