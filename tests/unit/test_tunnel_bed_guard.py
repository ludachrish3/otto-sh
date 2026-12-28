"""The tunnel-bed leftover guard must say WHOSE processes it found.

The guard in ``tests/_fixtures/tunnel_bed.py`` scans a shared 3-VM bed for
``otto-tunnel:``-tagged processes. Because the bed is shared, "something is
running" and "*this module* leaked something" are different claims, and the
guard used to make only the first while wording it as the second — it blamed
``test_cli_cycle_add_list_remove_list_docker_free`` (ports 15000-15004) for a
tunnel on port 15130 left by an interrupted stability run. That cost a full
investigation on 2026-07-21; these tests pin the distinction so it costs
seconds instead.

Realistic input: the ps line below is copied from that incident, so the
report is exercised through the same ``parse_process_discovery`` the live
guard uses rather than hand-built dataclasses.
"""

import json
from pathlib import Path
from typing import Any

import pytest
import tomli

from otto.docker.observe import default_docker_parent
from otto.host.factory import create_host_from_dict
from otto.labs.loader import Lab
from otto.result import CommandResult
from otto.tunnel.discovery import parse_process_discovery
from otto.tunnel.model import make_tunnel_id
from otto.utils import Status, WaitTimeoutError
from tests._fixtures import tunnel_bed
from tests._fixtures.bed_hygiene import ProbeFailedError
from tests._fixtures.labdata import element_of, entry_of, flatten_lab_doc
from tests._fixtures.own_exec_fakes import StockOwnHost, patch_public_exec
from tests._fixtures.tunnel_bed import cli_project_root, format_leftover_report, owning_suite

# pid etime args… — the exact shape `ps_scan_command` emits.
_STABILITY_PS_LINE = (
    "530366 07:11:31 otto-tunnel:v1:tun-4e9f7db3a376-15130:udp:15130:49152:fwd:ingress:0::"
    "test1%2Ctest2 UDP4-LISTEN:15130,bind=10.10.200.11,fork,reuseaddr "
    "TCP4:10.10.200.12:49152"
)


def test_fixture_ps_line_id_hashes_from_its_own_path() -> None:
    """The id in the fixture's ps line must hash from the path in that same line.

    A tunnel id is a sha256 of the endpoint spelling, so renaming a bed host
    invalidates every literal id while leaving it perfectly plausible to read.
    That is what happened when carrot/tomato became test1/test2: the path in
    this line was swept, the digest beside it was not, and no test in the suite
    could tell -- the guard under test never recomputes an id, it only reports
    the one it was handed.

    This comparison is real rather than circular because
    ``parse_process_discovery`` carries the id straight off the wire
    (``sentinel.py`` builds ``Tunnel(..., id=tunnel_id)``) instead of deriving
    it. Change either half of the fixture without the other and this fails.
    """
    tunnel = parse_process_discovery(_STABILITY_PS_LINE)[0].parsed.tunnel
    assert tunnel.id == make_tunnel_id(
        path=tuple(tunnel.path), protocol=tunnel.protocol, service_port=tunnel.service_port
    )


def _found(ps_line: str = _STABILITY_PS_LINE) -> list[tuple[str, object]]:
    observed = parse_process_discovery(ps_line)
    assert observed, "fixture ps line must parse, or these tests prove nothing"
    return [("test1", observed[0])]


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        (15130, "tunnel_stability"),  # the port that caused the misattribution
        (15004, "test_tunnel_e2e"),
        (15000, "test_tunnel_e2e"),
        (15199, "tunnel_stability"),
    ],
)
def test_owning_suite_names_the_block_owner(port: int, expected: str) -> None:
    """A service port maps to the suite that reserves its block."""
    assert expected in (owning_suite(port) or "")


def test_owning_suite_is_none_for_unreserved_ports() -> None:
    """Ports outside the declared blocks must not be attributed to a suite."""
    assert owning_suite(22) is None


def test_preexisting_report_exonerates_the_running_module() -> None:
    """A dirty-at-setup bed must be reported as NOT this module's doing."""
    report = format_leftover_report(
        _found(), module="tests/e2e/test_tunnel_e2e.py", preexisting=True
    )
    lowered = report.lower()
    assert "not" in lowered, f"must disclaim this module's authorship, got:\n{report}"
    assert "before" in lowered, f"must say the processes predate the module, got:\n{report}"
    # Names the true owner rather than the module that merely observed it.
    assert "tunnel_stability" in report, f"must name the owning suite:\n{report}"


def test_leaked_report_blames_the_running_module() -> None:
    """A tunnel appearing only at teardown IS the module's leak — say so."""
    report = format_leftover_report(
        _found(), module="tests/e2e/test_tunnel_e2e.py", preexisting=False
    )
    assert "tests/e2e/test_tunnel_e2e.py" in report
    assert "leaked" in report.lower(), f"must name it a leak:\n{report}"
    assert "not caused by this module" not in report.lower()


def test_report_carries_the_facts_needed_to_act() -> None:
    """Host, pid, tunnel id, port and a copy-pasteable reap command."""
    report = format_leftover_report(
        _found(), module="tests/e2e/test_tunnel_e2e.py", preexisting=True
    )
    for fact in ("test1", "530366", "tun-4e9f7db3a376-15130", "15130"):
        assert fact in report, f"missing {fact!r} from report:\n{report}"
    assert "remove_tunnel" in report, f"must give the reap recipe:\n{report}"


def test_report_shows_age_so_staleness_is_obvious() -> None:
    """Age is the tell that a process predates the run — surface it."""
    report = format_leftover_report(
        _found(), module="tests/e2e/test_tunnel_e2e.py", preexisting=True
    )
    assert "age" in report.lower(), f"must report process age:\n{report}"


# ---------------------------------------------------------------------------
# The two live gates, driven over a faked bed scan (no VMs).
# ---------------------------------------------------------------------------


def _fake_scan(monkeypatch, found) -> None:
    async def _observe() -> list:
        return found

    monkeypatch.setattr(tunnel_bed, "observe_tunnel_processes", _observe)


@pytest.mark.asyncio
async def test_setup_gate_rejects_a_dirty_bed(monkeypatch) -> None:
    """Foreign leftovers must stop the module before it wastes bed time."""
    _fake_scan(monkeypatch, _found())
    with pytest.raises(AssertionError) as exc:
        await tunnel_bed.assert_bed_clean_before_module("tests/e2e/test_tunnel_e2e.py")
    assert "not this module's leak" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_setup_gate_passes_on_a_clean_bed(monkeypatch) -> None:
    """The common case must stay silent — no false alarm on an empty scan."""
    _fake_scan(monkeypatch, [])
    await tunnel_bed.assert_bed_clean_before_module("tests/e2e/test_tunnel_e2e.py")


@pytest.mark.asyncio
async def test_final_sweep_blames_this_module(monkeypatch) -> None:
    """Anything present at teardown is this module's, since setup proved clean."""
    _fake_scan(monkeypatch, _found())
    with pytest.raises(AssertionError) as exc:
        await tunnel_bed.assert_no_leftover_tunnel_processes("tests/e2e/test_tunnel_e2e.py")
    assert "leaked" in str(exc.value).lower()


def test_cli_project_ranks_test2_as_the_one_docker_parent(tmp_path: Path) -> None:
    """The CLI bed's generated project loads, and the one parent rule picks test2.

    Both bed hosts are ``docker_capable``, so without a priority on test2 the
    rule ties and no placeholders register (issue #139's trigger would vanish
    silently). The settings may not carry the removed ``role``/``placement``
    keys, which fail the project load by name.
    """
    sut = cli_project_root(tmp_path)
    settings = tomli.loads((sut / ".otto" / "settings.toml").read_text())
    (use_case,) = settings["docker"]["use_cases"]
    assert "role" not in use_case
    assert "placement" not in use_case

    doc = json.loads((sut / "lab_data" / "lab.json").read_text())
    lab = Lab(name="unix")
    for flat in flatten_lab_doc(doc):
        lab.add_host(
            create_host_from_dict(entry_of(flat), lab_name="unix", element=element_of(flat))
        )
    assert default_docker_parent(lab=lab).id == "test2"


def _fake_bed_host(built: list[str], status: Status, output: str):
    """A ``build_bed_host`` stand-in whose discovery answers *status* / *output*."""

    class _Host:
        def __init__(self, ne: str) -> None:
            self.id = ne
            built.append(ne)

        async def exec(self, cmd: str, **_k) -> CommandResult:
            return CommandResult(status=status, output=output, command=cmd)

        async def close(self) -> None:
            return None

    return _Host


@pytest.mark.asyncio
async def test_observe_tunnel_processes_raises_on_a_failed_discovery(monkeypatch) -> None:
    """A timed-out discovery is a failed probe, host-named, never a clean bed."""
    monkeypatch.setattr(tunnel_bed, "build_bed_host", _fake_bed_host([], Status.Error, ""))
    with pytest.raises(ProbeFailedError, match="test4"):
        await tunnel_bed.observe_tunnel_processes(hosts=("test4",))


@pytest.mark.asyncio
async def test_observe_tunnel_processes_parses_a_healthy_discovery(monkeypatch) -> None:
    fake = _fake_bed_host([], Status.Success, _STABILITY_PS_LINE)
    monkeypatch.setattr(tunnel_bed, "build_bed_host", fake)
    found = await tunnel_bed.observe_tunnel_processes(hosts=("test1",))
    assert [(host_id, obs.pid) for host_id, obs in found] == [("test1", 530366)]


@pytest.mark.asyncio
async def test_observe_tunnel_processes_scans_only_the_hosts_it_is_given(monkeypatch) -> None:
    """``hosts=`` narrows the scan; the default stays the three peers."""
    built: list[str] = []
    monkeypatch.setattr(tunnel_bed, "build_bed_host", _fake_bed_host(built, Status.Success, ""))
    assert await tunnel_bed.observe_tunnel_processes(hosts=("test4",)) == []
    assert built == ["test4"]
    built.clear()
    await tunnel_bed.observe_tunnel_processes()
    assert built == list(tunnel_bed.UNIX)


@pytest.mark.asyncio
async def test_a_probe_asks_for_no_terminal_where_the_host_offers_one(monkeypatch) -> None:
    """Pins: the bed's discovery, bound-port and listener-output reads take the private entry."""
    patch_public_exec(monkeypatch)
    host = StockOwnHost(
        plain={
            tunnel_bed.TCP_LISTENERS_COMMAND: _TCP_ROW,
            tunnel_bed.UDP_SOCKETS_COMMAND: "UNCONN 0      0         10.0.0.1:5        0.0.0.0:*",
            "cat /tmp/out 2>/dev/null || true": "10.0.0.2 payload",
        }
    )
    monkeypatch.setattr(tunnel_bed, "build_bed_host", lambda ne: host)
    await tunnel_bed.observe_tunnel_processes(hosts=("test1",))
    await tunnel_bed.wait_for_tcp_bound(host, "10.0.0.1", 5, 2.0)
    await tunnel_bed.wait_for_udp_bound(host, "10.0.0.1", 5, 2.0)
    assert await tunnel_bed.wait_for_listener_output(host, "/tmp/out", timeout=2.0) == (
        "10.0.0.2 payload"
    )
    assert host.public_calls == []
    assert len(host.own_calls) == 4


@pytest.mark.asyncio
async def test_a_probe_on_a_terminal_only_host_leaves_the_terminal_unset() -> None:
    """Pins: a host whose exec is not otto's own gets no `terminal` keyword from the bed's reads."""
    seen: list[dict] = []

    class _TerminalOnly:
        id = "tel1"

        async def exec(self, cmd: str, **kw: object) -> CommandResult:
            seen.append(kw)
            return CommandResult(status=Status.Success, output=_TCP_ROW, command=cmd, retcode=0)

    await tunnel_bed.wait_for_tcp_bound(_TerminalOnly(), "10.0.0.1", 5, 2.0)  # ty: ignore[invalid-argument-type]
    assert seen
    assert all("terminal" not in kw for kw in seen), seen


_TCP_ROW = "LISTEN 0      5         10.0.0.1:5        0.0.0.0:*"
"""One ``ss -Htln`` row: a listener on 10.0.0.1 port 5."""

_SS_ROWS = (
    "LISTEN 0      4096       0.0.0.0:52010      0.0.0.0:*\n"
    "ESTAB  0      0       10.0.0.9:41000     10.0.0.1:5201\n"
    "LISTEN 0      4096          [::]:5201         [::]:*\n"
)
"""Rows that hold "5201" everywhere but as an IPv4 wildcard listener's local address."""


@pytest.mark.parametrize(
    ("text", "ip", "port", "bound"),
    [
        (_TCP_ROW, "10.0.0.1", 5, True),
        (_SS_ROWS, "0.0.0.0", 5201, False),
        (_SS_ROWS, "10.0.0.1", 5201, False),
        (_SS_ROWS + "LISTEN 0 5 0.0.0.0:5201 0.0.0.0:*\n", "0.0.0.0", 5201, True),
        ("10.0.0.1:5", "10.0.0.1", 5, False),
        ("", "0.0.0.0", 5201, False),
    ],
    ids=["local", "port-prefix", "peer-only", "wildcard", "not-a-row", "empty"],
)
def test_bound_in_ss_reads_only_the_local_address_whole(
    text: str, ip: str, port: int, bound: bool
) -> None:
    """A port is bound when a row's local address is exactly *ip*:*port*.

    Neither a longer port that starts with it, nor a connection whose peer is
    that address, nor an IPv6 row says an IPv4 listener is there.
    """
    assert tunnel_bed.bound_in_ss(text, ip, port) is bound


class _ListenerAfter(StockOwnHost):
    """A host whose listener on 0.0.0.0:5201 appears on its *polls*-th ``ss`` read."""

    def __init__(self, polls: int | None) -> None:
        super().__init__()
        self.polls = polls

    async def _exec_own(self, cmd: str, **kw: Any) -> CommandResult:  # ty: ignore[invalid-method-override]
        self.own_calls.append((cmd, kw))
        listening = self.polls is not None and len(self.own_calls) >= self.polls
        row = "LISTEN 0      5          0.0.0.0:5201      0.0.0.0:*" if listening else ""
        return CommandResult(status=Status.Success, output=row, command=cmd, retcode=0)


@pytest.mark.asyncio
async def test_wait_for_tcp_bound_waits_until_the_listener_appears() -> None:
    """A backgrounded listener that binds late is waited for, not raced (#1849)."""
    host = _ListenerAfter(polls=3)
    await tunnel_bed.wait_for_tcp_bound(host, "0.0.0.0", 5201, 5.0)
    assert host.commands == [tunnel_bed.TCP_LISTENERS_COMMAND] * 3


@pytest.mark.asyncio
async def test_wait_for_tcp_bound_fails_naming_host_and_address_when_none_appears() -> None:
    """A listener that never appears ends the wait at its bound with a message that names it."""
    host = _ListenerAfter(polls=None)
    with pytest.raises(WaitTimeoutError) as raised:
        await tunnel_bed.wait_for_tcp_bound(host, "0.0.0.0", 5201, 0.3)
    assert str(raised.value) == "host 'own1': no TCP listener bound to 0.0.0.0:5201 within 0.3s"
    assert len(host.own_calls) >= 2


def test_cli_project_renders_exactly_the_elements_it_is_given(tmp_path: Path) -> None:
    """The chaos lab's SUT holds the hop and the guest only, and the guest keeps its hop."""
    sut = cli_project_root(tmp_path, elements=("test4", "ubu2404"))
    doc = json.loads((sut / "lab_data" / "lab.json").read_text())
    hosts = {flat["element"]: flat for flat in flatten_lab_doc(doc)}
    assert set(hosts) == {"test4", "ubu2404"}
    assert hosts["ubu2404"]["hop"] == "test4"
