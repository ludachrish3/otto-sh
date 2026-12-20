"""The survey tests' scripted seams, shared by every engine test module."""

import pytest

from otto.host.survey import engine
from otto.host.survey.dial import DialOutcome
from otto.host.survey.inventory import parse_inventory
from otto.host.survey.login import LoginOutcome
from otto.host.survey.verdict import ProtocolVerdict
from otto.host.unix_host import UnixHost
from tests.unit.host.survey._seams import FIX, Userland, no_rung_exec, own_commands_seam


@pytest.fixture
def seams(monkeypatch):
    """Scripted tiers. Each key is an engine seam; tests override what they need."""
    calls: dict[str, list] = {
        k: []
        for k in (
            "own",
            "term",
            "ftp",
            "inventory",
            "dial",
            "snmp",
            "sweep",
            "console",
            "sftp",
            "own_commands",
        )
    }

    async def own(host, timeout, *, who=None, login=None):
        calls["own"].append(host.term)
        label = who if who is not None else "login 'admin'"
        return LoginOutcome("supported", f"{label}: session opened")

    async def term(host, protocol, port, *, login, timeout):
        calls["term"].append((protocol, port, login))
        return LoginOutcome("closed", "connection refused")

    async def ftp(host, port, *, login, timeout):
        calls["ftp"].append((port, login))
        return LoginOutcome("supported", "login 'admin': 230 logged in")

    async def inventory(run, *, elevate):
        calls["inventory"].append(elevate)
        return parse_inventory((FIX / "ss_tulnp.txt").read_text(), elevated=elevate)

    async def dial(ip, port, *, timeout):
        calls["dial"].append((ip, port, timeout))
        return DialOutcome(state="open", service="ssh", banner="SSH-2.0-x\r\n", detail="SSH-2.0-x")

    async def snmp(**kw):
        calls["snmp"].append(kw["port"])
        return ProtocolVerdict(
            protocol="snmp",
            kind="monitor",
            port=kw["port"],
            state="supported",
            tier="dial",
            vantage=kw["vantage"],
            detail="sysUpTime 1 via community 'public'",
        )

    async def sftp(connections, *, host, attempted):
        calls["sftp"].append(host)
        return object()

    monkeypatch.setattr(engine, "_open_own_session", own)
    monkeypatch.setattr(engine, "attempt_term_login", term)
    monkeypatch.setattr(engine, "attempt_ftp_login", ftp)
    monkeypatch.setattr(engine, "run_inventory", inventory)
    monkeypatch.setattr(engine, "dial_direct", dial)
    monkeypatch.setattr(engine, "check_snmp", snmp)
    monkeypatch.setattr(engine, "open_sftp_or_attribute", sftp)
    monkeypatch.setattr(engine, "_check_own_commands", own_commands_seam(calls["own_commands"]))
    monkeypatch.setattr(UnixHost, "userland", lambda self: Userland())
    # The netcat strategy probe runs over `exec`; by default the host has no
    # strategy's tool, so a test about something else meets one footnote.
    monkeypatch.setattr(UnixHost, "exec", no_rung_exec)
    return calls
