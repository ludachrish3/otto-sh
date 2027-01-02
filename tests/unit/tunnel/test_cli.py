"""``otto tunnel`` CLI: --hosts parsing helpers, add/list/remove rendering.

Commands are plain ``async def`` leaves bridged by the leaf-invoke wrapper,
so app-level tests drive ``tunnel_app`` through the production dispatch seam
(``DispatchRunner``); direct-call tests ``await`` the command functions.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import typer

from otto.check import CheckHostUnreachableError, FeatureResult, UnmeasuredReason, Verdict
from otto.cli import tunnel as tunnel_cli
from otto.cli.tunnel import (
    _fmt_age,
    _hosts_completer,
    _l2_reachable,
    _parse_endpoint,
    _parse_hosts,
    _tunnel_id_completer,
    tunnel_app,
)
from otto.config.project import Project
from otto.tunnel import (
    DEFAULT_CARRIER,
    AddedTunnel,
    DiscoveredTunnel,
    DryRunPlan,
    RemovedReport,
    Tunnel,
    TunnelDiscovery,
    TunnelHop,
)
from otto.tunnel.check import TunnelCheckColumn, TunnelCheckHop, TunnelCheckReport
from otto.tunnel.socat import NoFreePortError
from tests._fixtures.clickctx import chain
from tests._fixtures.dispatch import DispatchRunner
from tests._fixtures.fake_project import fake_project
from tests._fixtures.labdata import json_lab_sources, write_lab_json
from tests._fixtures.literal_text import HOSTILE, assert_one_verbatim_line
from tests.conftest import active_context

runner = DispatchRunner()


# ── --hosts parsing helpers (moved verbatim from otto.cli.link) ─────────────


def test_parse_endpoint_plain_and_pinned():
    assert _parse_endpoint("test1") == ("test1", None)
    assert _parse_endpoint("test1@eth1") == ("test1", "eth1")


def test_parse_hosts_splits_comma_list():
    assert _parse_hosts("test1@eth0,test2") == [("test1", "eth0"), ("test2", None)]


def test_parse_hosts_accepts_three_or_more_entries():
    assert _parse_hosts("test1,test2@eth0,test3") == [
        ("test1", None),
        ("test2", "eth0"),
        ("test3", None),
    ]


def test_parse_hosts_rejects_empty():
    with pytest.raises(ValueError, match="at least one host"):
        _parse_hosts("")


# ── _l2_reachable (simple-L2 reachability heuristic, spec §11.3) ────────────


def test_l2_reachable_shares_24_prefix():
    hosts = {"a": "10.0.0.1", "b": "10.0.0.9", "c": "192.168.5.5"}
    assert set(_l2_reachable("a", hosts)) == {"b"}  # same /24, excludes self + far net


def test_l2_reachable_unknown_host_returns_empty():
    assert _l2_reachable("ghost", {"a": "10.0.0.1", "b": "10.0.0.9"}) == []


def test_l2_reachable_malformed_ip_returns_empty():
    assert _l2_reachable("a", {"a": "not-an-ip"}) == []


def test_l2_reachable_sorted_and_stable():
    hosts = {"a": "10.0.0.1", "z": "10.0.0.2", "b": "10.0.0.3"}
    assert _l2_reachable("a", hosts) == ["b", "z"]


# ── _hosts_completer wiring ──────────────────────────────────────────────────


def _project_with_hosts(tmp_path: Path, hosts: list[dict]) -> Project:
    """A fake Project whose single lab search path holds *hosts* in lab.json."""
    lab = tmp_path / "lab"
    lab.mkdir(parents=True, exist_ok=True)
    write_lab_json(lab / "lab.json", hosts)
    return fake_project(lab_sources=json_lab_sources(tmp_path, [lab]), root=tmp_path)


_A = {"ip": "10.0.0.1", "element": "a", "creds": [{"login": "u", "password": "p"}]}
_B = {"ip": "10.0.0.9", "element": "b", "creds": [{"login": "u", "password": "p"}]}
_C = {"ip": "192.168.5.5", "element": "c", "creds": [{"login": "u", "password": "p"}]}


def test_hosts_completer_narrows_to_l2_neighbors_after_comma(tmp_path):
    project = _project_with_hosts(tmp_path, [_A, _B, _C])
    with (
        patch("otto.registry.get_completion_names", return_value=None),
        patch("otto.declared.get_projects", return_value=[project]),
    ):
        result = _hosts_completer(_ctx_with_labs(None), "a,")
    assert result == ["a,b"]  # c is on a different /24; a is already typed


def test_hosts_completer_falls_back_to_full_list_on_narrowing_error(tmp_path):
    project = _project_with_hosts(tmp_path, [_A, _B, _C])
    with (
        patch("otto.registry.get_completion_names", return_value=None),
        patch("otto.declared.get_projects", return_value=[project]),
        patch("otto.cli.tunnel._ip_by_host", side_effect=RuntimeError("boom")),
    ):
        result = _hosts_completer(_ctx_with_labs(None), "a,")
    assert set(result) == {"a,b", "a,c", "a,local"}  # unnarrowed fallback (incl. builtin `local`)


def test_hosts_completer_no_comma_yet_is_unaffected(tmp_path):
    project = _project_with_hosts(tmp_path, [_A, _B, _C])
    with (
        patch("otto.registry.get_completion_names", return_value=None),
        patch("otto.declared.get_projects", return_value=[project]),
    ):
        result = _hosts_completer(_ctx_with_labs(None), "a")
    assert result == ["a"]  # no comma yet: narrowing never engages


# ── _hosts_completer lab scoping (issue #138) ────────────────────────────────


def _ctx_with_labs(lab_names):
    """The context chain completion builds: ``-l/--lab`` lives on otto's root ctx."""
    return chain("otto", "tunnel", root_params={"labs": lab_names})


def test_hosts_completer_live_scan_filters_by_selected_lab(tmp_path):
    """Cache miss + lab selected: only that lab's hosts (plus builtins) offered."""
    project = _project_with_hosts(
        tmp_path,
        [dict(_A, labs=["unix"]), dict(_B, labs=["unix_alt"]), dict(_C, labs=["unix_alt"])],
    )
    with (
        patch("otto.registry.get_completion_names", return_value=None),
        patch("otto.declared.get_projects", return_value=[project]),
    ):
        result = _hosts_completer(_ctx_with_labs(["unix"]), "")
    assert result == ["a", "local"]  # b/c (unix_alt) excluded; builtin local kept


def test_hosts_completer_cached_hosts_filtered_by_selected_lab():
    """Fast path: the completer reads the per-lab cache map, not flat hosts."""
    fake_cache = {
        "hosts": ["a", "b", "c"],
        "hosts_by_lab": {"unix": ["a"], "unix_alt": ["b", "c"]},
    }
    with (
        patch("otto.registry.get_completion_names", return_value=fake_cache),
        patch("otto.declared.get_projects", return_value=[]),
    ):
        result = _hosts_completer(_ctx_with_labs(["unix_alt"]), "")
    assert result == ["b", "c", "local"]


def test_hosts_completer_no_lab_selected_keeps_full_fleet(tmp_path):
    project = _project_with_hosts(tmp_path, [dict(_A, labs=["unix"]), dict(_B, labs=["unix_alt"])])
    with (
        patch("otto.registry.get_completion_names", return_value=None),
        patch("otto.declared.get_projects", return_value=[project]),
    ):
        result = _hosts_completer(_ctx_with_labs(None), "")
    assert result == ["a", "b", "local"]


def test_hosts_completer_l2_narrowing_respects_lab_scope(tmp_path):
    """A /24 neighbor outside the selected lab must not be offered after a comma."""
    project = _project_with_hosts(
        tmp_path,
        [dict(_A, labs=["unix"]), dict(_B, labs=["unix_alt"])],  # a+b share 10.0.0.0/24
    )
    with (
        patch("otto.registry.get_completion_names", return_value=None),
        patch("otto.declared.get_projects", return_value=[project]),
    ):
        result = _hosts_completer(_ctx_with_labs(["unix"]), "a,")
    assert result == ["a,local"]  # b is L2-reachable but in another lab


# ── _tunnel_id_completer wiring ──────────────────────────────────────────────


def test_tunnel_id_completer_filters_prefix_and_sorts():
    """Only ids sharing the incomplete prefix survive, and the result is
    sorted even though ``read_tunnel_ids`` hands back an unsorted list."""
    with (
        patch("otto.declared.get_projects", return_value=[]),
        patch(
            "otto.cli.tunnel.read_tunnel_ids",
            return_value=["tun-b-161", "tun-a-2000", "tun-a-161"],
        ),
    ):
        result = _tunnel_id_completer(None, "tun-a")
    assert result == ["tun-a-161", "tun-a-2000"]


def test_tunnel_id_completer_none_result_returns_empty():
    with (
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.read_tunnel_ids", return_value=None),
    ):
        result = _tunnel_id_completer(None, "")
    assert result == []


def test_tunnel_id_completer_raising_returns_empty():
    """Completion never crashes the shell: a lookup failure yields ``[]``."""
    with (
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.read_tunnel_ids", side_effect=RuntimeError("boom")),
    ):
        result = _tunnel_id_completer(None, "")
    assert result == []


# ── _fmt_age ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(42, "42s"), (300, "5m"), (7200, "2h"), (172800, "2d")],
)
def test_fmt_age(seconds, expected):
    assert _fmt_age(seconds) == expected


# ── `add`: ValueError/RuntimeError render red + exit 1, no traceback ────────
# The conflict case in particular is a NORMAL user outcome (spec §7.5), so it
# must render cleanly, not blow up.


async def _boom_value_error(*_a, **_k):
    raise ValueError("a tunnel 'tun-abc-161' already exists on this path+port")


async def _boom_runtime_error(*_a, **_k):
    raise RuntimeError("host 'test1' is missing socat and/or bash (required for tunnels)")


@pytest.mark.asyncio
async def test_add_command_renders_value_error_and_exits_1_not_traceback(monkeypatch, capsys):
    monkeypatch.setattr("otto.fleet.get_lab", object)
    monkeypatch.setattr(tunnel_cli, "add_tunnels", _boom_value_error)
    with pytest.raises(typer.Exit) as exc:
        await tunnel_cli.add(hosts="test1,test2", port="161", protocol="udp", dest=None)
    assert exc.value.exit_code == 1
    assert "already exists" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_add_command_renders_runtime_error_and_exits_1(monkeypatch, capsys):
    monkeypatch.setattr("otto.fleet.get_lab", object)
    monkeypatch.setattr(tunnel_cli, "add_tunnels", _boom_runtime_error)
    with pytest.raises(typer.Exit) as exc:
        await tunnel_cli.add(hosts="test1,test2", port="161", protocol="udp", dest=None)
    assert exc.value.exit_code == 1
    assert "missing socat" in capsys.readouterr().out


# ── `add` happy path (CliRunner, full command surface) ──────────────────────


def test_add_command_happy_path_prints_id_endpoints_and_carriers():
    tunnel = Tunnel(
        protocol="tcp",
        service_port=161,
        path=(TunnelHop(host="test1"), TunnelHop(host="test2")),
    )
    added = AddedTunnel(tunnel=tunnel, carrier_fwd=49200, carrier_rev=49201)
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", AsyncMock(return_value=[added])),
    ):
        result = runner.invoke(tunnel_app, ["add", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 0, result.output
    assert tunnel.id in result.output
    assert "test1 <-> test2" in result.output
    assert "via -" in result.output
    assert "carriers 49200/49201" in result.output


def test_add_says_already_up_when_exist_ok_found_it():
    tunnel = Tunnel(
        protocol="tcp",
        service_port=161,
        path=(TunnelHop(host="test1"), TunnelHop(host="test2")),
    )
    added = AddedTunnel(tunnel=tunnel, carrier_fwd=49200, carrier_rev=49201, created=False)
    fake_add = AsyncMock(return_value=[added])
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", fake_add),
    ):
        result = runner.invoke(
            tunnel_app, ["add", "--hosts", "test1,test2", "--port", "161", "--exist-ok"]
        )
    assert result.exit_code == 0, result.output
    assert f"already up {tunnel.id}" in result.output
    assert "added" not in result.output
    kwargs = fake_add.await_args.kwargs
    assert (kwargs["exist_ok"], kwargs["ensure"]) == (True, False)


def test_add_passes_ensure_through():
    tunnel = Tunnel(
        protocol="tcp",
        service_port=161,
        path=(TunnelHop(host="test1"), TunnelHop(host="test2")),
    )
    fake_add = AsyncMock(return_value=[AddedTunnel(tunnel=tunnel, carrier_fwd=1, carrier_rev=2)])
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", fake_add),
    ):
        result = runner.invoke(
            tunnel_app, ["add", "--hosts", "test1,test2", "--port", "161", "--ensure"]
        )
    assert result.exit_code == 0, result.output
    assert fake_add.await_args.kwargs["ensure"] is True


@pytest.mark.parametrize(
    ("given", "ports"),
    [
        ("8080", [8080]),
        ("10000-10002", [10000, 10001, 10002]),
        ("7-7", [7]),
        ("8443,8080", [8443, 8080]),
        ("8080, 10000-10001,9000", [8080, 10000, 10001, 9000]),
    ],
)
def test_add_reads_a_port_or_a_range(given, ports):
    tunnel = Tunnel(protocol="tcp", service_port=7, path=(TunnelHop("test1"), TunnelHop("test2")))
    fake_add = AsyncMock(
        return_value=[AddedTunnel(tunnel=tunnel, carrier_fwd=1, carrier_rev=2)] * len(ports)
    )
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", fake_add),
    ):
        result = runner.invoke(tunnel_app, ["add", "--hosts", "test1,test2", "--port", given])
    assert result.exit_code == 0, result.output
    assert fake_add.await_args.kwargs["ports"] == ports
    assert result.output.count("added") == len(ports)


@pytest.mark.parametrize("given", ["x", "12-10", "0", "70000", "1-x", "8080,", "8080,,9000"])
def test_add_refuses_a_port_that_is_not_one(given):
    fake_add = AsyncMock()
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", fake_add),
    ):
        result = runner.invoke(tunnel_app, ["add", "--hosts", "test1,test2", "--port", given])
    assert result.exit_code == 1, result.output
    assert "--port" in result.output
    fake_add.assert_not_awaited()


def test_add_passes_carrier_through():
    tunnel = Tunnel(
        protocol="tcp",
        service_port=161,
        path=(TunnelHop(host="test1"), TunnelHop(host="test2")),
    )
    added = AddedTunnel(tunnel=tunnel, carrier_fwd=49200, carrier_rev=49201)
    fake_add = AsyncMock(return_value=[added])
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", fake_add),
    ):
        result = runner.invoke(
            tunnel_app,
            # A NON-default carrier name: with the default ("socat") this test
            # could not tell a plumbed flag from a hardcoded/ignored one.
            # add_tunnel is mocked, so the name needn't be registered.
            ["add", "--hosts", "test1,test2", "--port", "161", "--carrier", "custom"],
        )
    assert result.exit_code == 0, result.output
    assert fake_add.await_args.kwargs["carrier"] == "custom"


def test_add_passes_idle_timeout_through():
    tunnel = Tunnel(
        protocol="tcp",
        service_port=161,
        path=(TunnelHop(host="test1"), TunnelHop(host="test2")),
    )
    added = AddedTunnel(tunnel=tunnel, carrier_fwd=49200, carrier_rev=49201)
    fake_add = AsyncMock(return_value=[added])
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", fake_add),
    ):
        result = runner.invoke(
            tunnel_app,
            ["add", "--hosts", "test1,test2", "--port", "161", "--idle-timeout", "90"],
        )
    assert result.exit_code == 0, result.output
    assert fake_add.await_args.kwargs["idle_timeout"] == 90


def test_add_has_no_idle_timeout_by_default():
    tunnel = Tunnel(
        protocol="tcp",
        service_port=161,
        path=(TunnelHop(host="test1"), TunnelHop(host="test2")),
    )
    added = AddedTunnel(tunnel=tunnel, carrier_fwd=49200, carrier_rev=49201)
    fake_add = AsyncMock(return_value=[added])
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", fake_add),
    ):
        result = runner.invoke(tunnel_app, ["add", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 0, result.output
    assert fake_add.await_args.kwargs["idle_timeout"] is None


def test_add_idle_timeout_below_one_is_a_usage_error():
    fake_add = AsyncMock()
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", fake_add),
    ):
        result = runner.invoke(
            tunnel_app,
            ["add", "--hosts", "test1,test2", "--port", "161", "--idle-timeout", "0"],
        )
    assert result.exit_code == 2, result.output
    # Not just "exited 2" — RED must fail for the right reason, not a bare
    # "No such option" from a flag that was never wired up.
    assert "--idle-timeout" in result.output
    # Typer's own bound check (pydantic-worded since typer 0.29); the panel may wrap it.
    assert "greater than or equal to 1" in " ".join(result.output.replace("│", " ").split())
    assert fake_add.await_count == 0


# ── `list` ───────────────────────────────────────────────────────────────────


def _direct_tunnel(**kw):
    defaults = {
        "protocol": "tcp",
        "service_port": 161,
        "path": (TunnelHop(host="test1", interface="eth0"), TunnelHop(host="test2")),
    }
    defaults.update(kw)
    return Tunnel(**defaults)


def _discovered(tunnel, *, age_seconds=42, uncertain=False, missing=frozenset()):
    expected = tunnel.expected_processes()
    present = expected - set(missing)
    return DiscoveredTunnel(
        tunnel=tunnel,
        present=present,
        missing=set(missing),
        age_seconds=age_seconds,
        uncertain=uncertain,
    )


def test_list_renders_rich_table_with_column_headers():
    """Issue #139: `tunnel list` renders a Rich table, not bare log lines."""
    discovery = TunnelDiscovery(tunnels=[_discovered(_direct_tunnel())], unreachable=[])
    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    for header in ("ID", "ENDPOINTS", "VIA", "PORT", "PROTO", "AGE", "STATUS"):
        assert header in result.output


def test_list_renders_one_row_per_tunnel_with_all_columns(monkeypatch):
    tunnel = _direct_tunnel()
    discovered = _discovered(tunnel, age_seconds=300)
    discovery = TunnelDiscovery(tunnels=[discovered], unreachable=[])
    recorded = {}

    def _record(projects, ids):
        recorded["projects"] = projects
        recorded["ids"] = ids

    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=["project-sentinel"]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids", side_effect=_record),
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert tunnel.id in out
    assert "test1@eth0 <-> test2@-" in out
    assert "161" in out
    assert "tcp" in out
    assert "5m" in out
    assert "ok" in out
    assert recorded == {"projects": ["project-sentinel"], "ids": [tunnel.id]}


def test_list_relay_tunnel_shows_via_hosts():
    tunnel = Tunnel(
        protocol="tcp",
        service_port=80,
        path=(
            TunnelHop(host="test1"),
            TunnelHop(host="relay1"),
            TunnelHop(host="test2"),
        ),
    )
    discovery = TunnelDiscovery(tunnels=[_discovered(tunnel)], unreachable=[])
    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    assert "relay1" in result.output


def test_list_dest_renders_arrow():
    tunnel = Tunnel(
        protocol="tcp",
        service_port=80,
        path=(TunnelHop(host="test1"), TunnelHop(host="test2")),
        dest="test3",
    )
    discovery = TunnelDiscovery(tunnels=[_discovered(tunnel)], unreachable=[])
    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    assert "→ test3" in result.output


def test_list_direct_tunnel_shows_dash_for_via():
    tunnel = _direct_tunnel()
    discovery = TunnelDiscovery(tunnels=[_discovered(tunnel)], unreachable=[])
    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    # The VIA cell renders a standalone dash token (the "test2@-" endpoint
    # dash is glued to "@", so token-splitting isolates the VIA cell).
    assert "-" in result.output.split()


def test_list_unreachable_hosts_produce_yellow_partial_scan_line():
    discovery = TunnelDiscovery(tunnels=[], unreachable=["test9", "test8"])
    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    assert "partial scan" in result.output
    assert "test8, test9" in result.output  # sorted


def test_list_degraded_tunnel_shows_present_over_expected():
    tunnel = _direct_tunnel()
    expected = tunnel.expected_processes()
    one_missing = {next(iter(expected))}
    discovered = _discovered(tunnel, missing=one_missing)
    discovery = TunnelDiscovery(tunnels=[discovered], unreachable=[])
    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    n_expected = len(expected)
    n_present = n_expected - 1
    assert f"degraded ({n_present}/{n_expected})" in result.output


def test_list_uncertain_tunnel_appends_question_mark():
    tunnel = _direct_tunnel()
    discovered = _discovered(tunnel, uncertain=True)
    discovery = TunnelDiscovery(tunnels=[discovered], unreachable=["test1"])
    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    assert "ok?" in result.output


# ── `remove` ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_remove_command_renders_value_error_and_exits_1_not_traceback(monkeypatch, capsys):
    monkeypatch.setattr(tunnel_cli, "remove_tunnel", _boom_value_error)
    with active_context(), pytest.raises(typer.Exit) as exc:
        await tunnel_cli.remove(tunnel_id="tun-abc-161", all_=False, yes=False)
    assert exc.value.exit_code == 1
    assert "already exists" in capsys.readouterr().out


def test_remove_prints_removed_ids():
    report = RemovedReport(removed_ids=["tun-abc-161"], killed={}, unreachable=[], survivors=[])
    with (
        active_context(),
        patch("otto.cli.tunnel.remove_tunnel", AsyncMock(return_value=report)),
        patch("otto.cli.tunnel.record_tunnel_ids") as mock_record,
        patch("otto.declared.get_projects", return_value=["project-sentinel"]),
    ):
        result = runner.invoke(tunnel_app, ["remove", "tun-abc-161"])
    assert result.exit_code == 0, result.output
    assert "tun-abc-161" in result.output
    mock_record.assert_called_once_with(["project-sentinel"], [])


def test_remove_prints_multiple_removed_ids_comma_joined_no_brackets():
    """``removed_ids`` must render comma-joined like the survivors style, not
    as a raw Python list repr (e.g. ``['tun-a-161', 'tun-b-53']``)."""
    report = RemovedReport(
        removed_ids=["tun-a-161", "tun-b-53"], killed={}, unreachable=[], survivors=[]
    )
    with (
        active_context(),
        patch("otto.cli.tunnel.remove_all_tunnels", AsyncMock(return_value=report)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
        patch("otto.declared.get_projects", return_value=[]),
    ):
        result = runner.invoke(tunnel_app, ["remove", "--all", "--yes"])
    assert result.exit_code == 0, result.output
    assert "tun-a-161, tun-b-53" in result.output
    assert "[" not in result.output
    assert "]" not in result.output


def test_remove_unreachable_multiple_renders_comma_joined_no_brackets():
    report = RemovedReport(
        removed_ids=["tun-abc-161"], killed={}, unreachable=["test8", "test9"], survivors=[]
    )
    with (
        active_context(),
        patch("otto.cli.tunnel.remove_tunnel", AsyncMock(return_value=report)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
        patch("otto.declared.get_projects", return_value=[]),
    ):
        result = runner.invoke(tunnel_app, ["remove", "tun-abc-161"])
    assert result.exit_code == 1, result.output
    assert "test8, test9" in result.output
    assert "[" not in result.output
    assert "]" not in result.output


def test_remove_survivors_render_red_and_exit_1():
    report = RemovedReport(
        removed_ids=["tun-abc-161"],
        killed={"test1": [123]},
        unreachable=[],
        survivors=[("test1", 123)],
    )
    with (
        active_context(),
        patch("otto.cli.tunnel.remove_tunnel", AsyncMock(return_value=report)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
        patch("otto.declared.get_projects", return_value=[]),
    ):
        result = runner.invoke(tunnel_app, ["remove", "tun-abc-161"])
    assert result.exit_code == 1, result.output
    assert "still running after kill" in result.output
    assert "test1/123" in result.output


def test_remove_names_a_survivor_and_a_host_that_did_not_answer():
    report = RemovedReport(
        removed_ids=["tun-abc-161"],
        killed={"test1": [123]},
        unreachable=["test9"],
        survivors=[("test1", 123)],
    )
    with (
        active_context(),
        patch("otto.cli.tunnel.remove_tunnel", AsyncMock(return_value=report)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
        patch("otto.declared.get_projects", return_value=[]),
    ):
        result = runner.invoke(tunnel_app, ["remove", "tun-abc-161"])
    assert result.exit_code == 1, result.output
    assert "still running after kill: test1/123" in result.output
    assert "could not reach: test9" in result.output


def test_remove_unreachable_renders_yellow_and_exits_1():
    report = RemovedReport(
        removed_ids=["tun-abc-161"], killed={}, unreachable=["test9"], survivors=[]
    )
    with (
        active_context(),
        patch("otto.cli.tunnel.remove_tunnel", AsyncMock(return_value=report)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
        patch("otto.declared.get_projects", return_value=[]),
    ):
        result = runner.invoke(tunnel_app, ["remove", "tun-abc-161"])
    assert result.exit_code == 1, result.output
    assert "could not reach" in result.output


def test_remove_all_without_yes_prompts():
    report = RemovedReport(removed_ids=[], killed={}, unreachable=[], survivors=[])
    with (
        active_context(),
        patch("otto.cli.tunnel.remove_all_tunnels", AsyncMock(return_value=report)) as mock_remove,
        patch("otto.cli.tunnel.record_tunnel_ids"),
        patch("otto.declared.get_projects", return_value=[]),
    ):
        result = runner.invoke(tunnel_app, ["remove", "--all"], input="n\n")
    assert result.exit_code == 1, result.output
    mock_remove.assert_not_called()
    # Regression: typer's vendored click fork makes `typer.Exit` a
    # `RuntimeError` subclass, so a naive `except (ValueError, RuntimeError)`
    # would catch the confirmation-decline Exit(1) and re-print it as a
    # spurious "[red]1[/red]" error line.
    assert "1" not in result.output


def test_remove_all_with_yes_skips_prompt():
    report = RemovedReport(removed_ids=["tun-abc-161"], killed={}, unreachable=[], survivors=[])
    with (
        active_context(),
        patch("otto.cli.tunnel.remove_all_tunnels", AsyncMock(return_value=report)) as mock_remove,
        patch("otto.cli.tunnel.record_tunnel_ids"),
        patch("otto.declared.get_projects", return_value=[]),
    ):
        result = runner.invoke(tunnel_app, ["remove", "--all", "--yes"])
    assert result.exit_code == 0, result.output
    mock_remove.assert_called_once()


def test_remove_with_neither_id_nor_all_exits_2():
    result = runner.invoke(tunnel_app, ["remove"])
    assert result.exit_code == 2, result.output
    assert "give a tunnel id or --all" in result.output


def test_list_and_remove_read_the_unscoped_lab(monkeypatch):
    """``list``, ``remove <id>`` and ``remove --all`` act on the run's whole lab, past any scope.

    A tunnel stays visible and reapable after its hosts leave the run's scope.
    ``OttoContext.unscoped`` is a stand-in over a lab other than ``ctx.lab``,
    so the lab each library call is handed shows which one the command read.
    """
    from otto.context import OttoContext
    from otto.labs.loader import Lab

    whole = Lab(name="rig")
    monkeypatch.setattr(
        OttoContext, "unscoped", property(lambda _ctx: SimpleNamespace(lab=whole)), raising=False
    )
    report = RemovedReport(removed_ids=[], killed={}, unreachable=[], survivors=[])
    discover = AsyncMock(return_value=TunnelDiscovery(tunnels=[], unreachable=[]))
    one = AsyncMock(return_value=report)
    every = AsyncMock(return_value=report)
    with (
        active_context(Lab(name="rig")),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.discover_tunnels", discover),
        patch("otto.cli.tunnel.remove_tunnel", one),
        patch("otto.cli.tunnel.remove_all_tunnels", every),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        assert runner.invoke(tunnel_app, ["list"]).exit_code == 0
        assert runner.invoke(tunnel_app, ["remove", "tun-abc-161"]).exit_code == 0
        assert runner.invoke(tunnel_app, ["remove", "--all", "--yes"]).exit_code == 0
    assert discover.call_args.args[0] is whole
    assert one.call_args.args[0] is whole
    assert every.call_args.kwargs["lab"] is whole


# ── --dry-run rendering ──────────────────────────────────────────────────────
#
# `tunnel_app` is invoked directly here, so the ROOT `--dry-run` flag is not
# parseable at this level; each test installs the context the root callback
# would have installed.
#
# AND THAT CONTEXT IS INERT IN THESE FOUR, which is worth saying rather than
# leaving for a reader to discover. The CLI branches on REPORT SHAPE
# (`plan is not None`, `discovery.not_measured`) and never calls `is_dry_run()`
# itself — deliberately, so the mode has exactly one home, in the manage
# layer — and the manage layer is mocked here. So `active_context(dry_run=True)`
# documents the situation being rendered; it does not enforce it, and dropping
# it would not red these tests. The tests that DO inject a hostile condition
# are in test_manage_*.py and test_discovery.py, where the real product decides.


def test_list_dry_run_says_nothing_was_scanned_and_leaves_the_cache_alone():
    discovery = TunnelDiscovery(tunnels=[], unreachable=[], not_measured=True)
    with (
        active_context(dry_run=True),
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.declared.get_projects", return_value=["project-sentinel"]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids") as mock_record,
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    assert "dry run" in result.output
    assert "no host was scanned" in result.output
    # NOT the unreachable story: nobody failed to answer.
    assert "partial scan" not in result.output
    # And the completion cache is not emptied from a scan that never ran.
    mock_record.assert_not_called()


def test_list_of_a_genuinely_empty_lab_still_prints_nothing_and_records():
    """Positive control: the state a dry run used to be indistinguishable from."""
    discovery = TunnelDiscovery(tunnels=[], unreachable=[])
    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=["project-sentinel"]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids") as mock_record,
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    assert "dry run" not in result.output
    mock_record.assert_called_once_with(["project-sentinel"], [])


def _planned_add() -> AddedTunnel:
    tunnel = Tunnel(
        protocol="tcp",
        service_port=161,
        path=(TunnelHop(host="test1"), TunnelHop(host="test2")),
    )
    return AddedTunnel(
        tunnel=tunnel,
        carrier_fwd=None,
        carrier_rev=None,
        plan=DryRunPlan(
            would=["carry fwd traffic on port 49152 and rev on 49153 — PROVISIONAL"],
            unchecked=["whether this tunnel already exists"],
        ),
    )


def test_add_dry_run_prints_the_plan_and_never_the_added_line():
    with (
        active_context(dry_run=True),
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", AsyncMock(return_value=[_planned_add()])),
    ):
        result = runner.invoke(tunnel_app, ["add", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 0, result.output
    assert "dry run test1 <-> test2" in result.output
    assert "would: carry fwd traffic" in result.output
    assert "not checked: whether this tunnel already exists" in result.output
    # `added … carriers None/None` is the fabrication this replaces.
    assert "added" not in result.output
    assert "None" not in result.output


def test_remove_dry_run_prints_the_plan_and_never_removed_none_found():
    report = RemovedReport(
        removed_ids=[],
        killed={},
        unreachable=[],
        survivors=[],
        plan=DryRunPlan(would=["scan 2 has_bash host(s)"], unchecked=["which tunnels are live"]),
    )
    with (
        active_context(dry_run=True),
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.remove_all_tunnels", AsyncMock(return_value=report)),
        patch("otto.declared.get_projects", return_value=["project-sentinel"]),
        patch("otto.cli.tunnel.record_tunnel_ids") as mock_record,
    ):
        result = runner.invoke(tunnel_app, ["remove", "--all", "--yes"])
    assert result.exit_code == 0, result.output
    assert "dry run --all" in result.output
    assert "would: scan 2 has_bash host(s)" in result.output
    assert "not checked: which tunnels are live" in result.output
    assert "(none found)" not in result.output
    mock_record.assert_not_called()


def test_remove_dry_run_by_id_headers_with_the_id():
    report = RemovedReport(
        removed_ids=[],
        killed={},
        unreachable=[],
        survivors=[],
        plan=DryRunPlan(would=["scan 2 has_bash host(s)"], unchecked=["which tunnels are live"]),
    )
    with (
        active_context(dry_run=True),
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.remove_tunnel", AsyncMock(return_value=report)),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["remove", "tun-abc-161"])
    assert result.exit_code == 0, result.output
    assert "dry run tun-abc-161" in result.output


def test_a_plan_row_is_printed_verbatim_without_markup_or_wrapping():
    """An argv is not markup. Rich would eat ``[…]`` and print a command otto never sends."""
    argv = "socat TCP4-LISTEN:8080,bind=[dead::beef],fork,reuseaddr TCP4:10.0.0.2:49152"
    report = RemovedReport(
        removed_ids=[],
        killed={},
        unreachable=[],
        survivors=[],
        plan=DryRunPlan(would=[argv], unchecked=["x"]),
    )
    with (
        active_context(dry_run=True),
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.remove_all_tunnels", AsyncMock(return_value=report)),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["remove", "--all", "--yes"])
    assert result.exit_code == 0, result.output
    assert argv in result.output


# ── `check` ──────────────────────────────────────────────────────────────────
#
# `check_tunnel` is deferred-imported inside the command body (see
# `otto.cli.tunnel.check`'s own comment), so it is never bound at
# `otto.cli.tunnel` module scope the way `add_tunnel`/`remove_tunnel` are —
# every mock here patches it at its OWN module, `otto.tunnel.check`, exactly
# the way `tests/unit/link/test_cli.py`'s check tests patch
# `otto.link.check.check_link` rather than `otto.cli.link.check_link`.


def _hop(host_id: str = "test1", address: str = "10.0.0.1") -> TunnelCheckHop:
    return TunnelCheckHop(host_id=host_id, address=address, fingerprint=None, range_labels={})


def _check_report(
    *,
    path: list[str] | None = None,
    columns: list[TunnelCheckColumn] | None = None,
    hops: list[TunnelCheckHop] | None = None,
    refusal: str | None = None,
    refusal_hint: str | None = None,
    dry_run_plan: list[str] | None = None,
) -> TunnelCheckReport:
    path = path if path is not None else ["test1", "test2"]
    return TunnelCheckReport(
        path=path,
        port=161,
        dest=None,
        carrier=DEFAULT_CARRIER,
        protocols=["tcp"],
        scratch_port=None,
        hops=hops if hops is not None else [_hop(p) for p in path],
        columns=columns if columns is not None else [],
        refusal=refusal,
        refusal_hint=refusal_hint,
        dry_run_plan=dry_run_plan if dry_run_plan is not None else [],
    )


def test_check_all_pass_exits_0_and_prints_the_table():
    column = TunnelCheckColumn("tcp", [FeatureResult("fwd 1 B", Verdict.PASS, measured="ok")])
    report = _check_report(columns=[column])
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(return_value=report)),
    ):
        result = runner.invoke(tunnel_app, ["check", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 0, result.output
    assert "pass" in result.output
    assert "test1" in result.output


def test_check_any_fail_exits_1():
    column = TunnelCheckColumn("tcp", [FeatureResult("fwd 1 B", Verdict.FAIL, detail="no reply")])
    report = _check_report(columns=[column])
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(return_value=report)),
    ):
        result = runner.invoke(tunnel_app, ["check", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 1, result.output
    assert "fail" in result.output


def test_check_unmeasured_only_exits_0():
    column = TunnelCheckColumn(
        "tcp",
        [FeatureResult("rev bulk", Verdict.UNMEASURED, reason=UnmeasuredReason.MISSING_TOOL)],
    )
    report = _check_report(columns=[column])
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(return_value=report)),
    ):
        result = runner.invoke(tunnel_app, ["check", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 0, result.output
    assert "unmeasured" in result.output


def test_check_unknown_protocol_exits_2_without_calling_the_check():
    """``--protocol`` validation runs BEFORE ``check_tunnel`` (real, unmocked
    ``requested_protocols``), so a bad value never reaches it at all — the
    mock records zero calls, not just a matching exit code."""
    mock = AsyncMock()
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", mock),
    ):
        result = runner.invoke(
            tunnel_app,
            ["check", "--hosts", "test1,test2", "--port", "161", "--protocol", "bogus"],
        )
    assert result.exit_code == 2, result.output
    assert "unknown protocol" in result.output
    assert "'bogus'" in result.output
    mock.assert_not_called()


def test_check_bad_hosts_syntax_exits_2():
    """``_parse_hosts``' own ``ValueError`` (an empty ``--hosts``) is a usage
    error, validated before ``check_tunnel`` runs at all."""
    mock = AsyncMock()
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", mock),
    ):
        result = runner.invoke(tunnel_app, ["check", "--hosts", "", "--port", "161"])
    assert result.exit_code == 2, result.output
    assert "at least one host" in result.output
    mock.assert_not_called()


def test_check_refusal_exits_1_with_hint_and_writes_the_report(tmp_path):
    dest = tmp_path / "out.json"
    report = _check_report(
        refusal="'test2' is missing socat and/or bash",
        refusal_hint="install socat and bash, or point --hosts at a different path",
    )
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(return_value=report)),
    ):
        result = runner.invoke(
            tunnel_app,
            ["check", "--hosts", "test1,test2", "--port", "161", "--report", str(dest)],
        )
    assert result.exit_code == 1, result.output
    assert "cannot check tunnel test1 → test2" in result.output
    assert "missing socat" in result.output
    assert "install socat and bash" in result.output
    # A refusal IS the check's result, so `--report` still gets one.
    assert dest.exists()
    payload = json.loads(dest.read_text())
    assert payload["kind"] == "tunnel"
    assert payload["result"]["refusal"] == "'test2' is missing socat and/or bash"
    assert str(dest) in result.output


def test_check_report_writes_json_only_when_asked(tmp_path, monkeypatch):
    column = TunnelCheckColumn("tcp", [FeatureResult("fwd 1 B", Verdict.PASS, measured="ok")])
    report = _check_report(columns=[column])
    dest = tmp_path / "out.json"
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(return_value=report)),
    ):
        result = runner.invoke(
            tunnel_app,
            ["check", "--hosts", "test1,test2", "--port", "161", "--report", str(dest)],
        )
    assert result.exit_code == 0, result.output
    assert dest.exists()
    payload = json.loads(dest.read_text())
    assert payload["schema"] == "otto-check/1"
    assert payload["kind"] == "tunnel"
    assert str(dest) in result.output

    # `dest` was never passed to the second invoke, so an assertion about
    # SOME other named path is vacuous — it can never fail. `chdir` into
    # `tmp_path` instead and compare its whole listing before/after: any
    # write anywhere under it, named or not, moves that listing.
    before = sorted(tmp_path.iterdir())
    monkeypatch.chdir(tmp_path)
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(return_value=report)),
    ):
        result = runner.invoke(tunnel_app, ["check", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 0, result.output
    assert sorted(tmp_path.iterdir()) == before, (
        "check without --report wrote something under the cwd"
    )
    assert "report:" not in result.output


def test_check_dry_run_prints_the_plan_writes_nothing_and_exits_0(tmp_path):
    dest = tmp_path / "out.json"
    plan = [
        "would fingerprint test1, test2 (one probe command each)",
        "no device was contacted — nothing was measured",
    ]
    report = _check_report(dry_run_plan=plan)
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(return_value=report)),
    ):
        result = runner.invoke(
            tunnel_app,
            ["check", "--hosts", "test1,test2", "--port", "161", "--report", str(dest)],
        )
    assert result.exit_code == 0, result.output
    assert "dry run" in result.output
    assert "would fingerprint test1, test2" in result.output
    assert "no device was contacted" in result.output
    # A dry run measures nothing, so `--report` must not write a file that
    # LOOKS like a real result, and must not go silent about why.
    assert not dest.exists()
    assert "no report was written" in result.output


def test_check_host_unreachable_exits_1_with_no_traceback():
    """``check_tunnel`` raises ``CheckHostUnreachableError`` (a ``RuntimeError``
    subclass) when a hop stops answering, so the plain
    ``except (ValueError, RuntimeError)`` below must turn a down host into the
    clean host-named exit 1 the dispatch seam prints — never a traceback."""
    error = CheckHostUnreachableError("a hop of test1 → test2 stopped answering: timed out")
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(side_effect=error)),
    ):
        result = runner.invoke(tunnel_app, ["check", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 1, result.output
    assert "stopped answering: timed out" in result.output
    assert "Traceback" not in result.output


def test_check_no_free_scratch_port_exits_1_with_the_message():
    """``check_tunnel`` raises ``NoFreePortError`` (a ``RuntimeError``) when no scratch
    port is free; the command's own result, never a traceback."""
    error = NoFreePortError("no free port in [61000, 65535]")
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(side_effect=error)),
    ):
        result = runner.invoke(tunnel_app, ["check", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 1, result.output
    assert "no free port in [61000, 65535]" in result.output
    assert "Traceback" not in result.output


def test_check_passes_every_option_through():
    mock = AsyncMock(return_value=_check_report())
    render_mock = MagicMock()
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", mock),
        patch("otto.check.render.render_sections", render_mock),
    ):
        result = runner.invoke(
            tunnel_app,
            [
                "check",
                "--hosts",
                "test1@eth0,test2",
                "--port",
                "8080",
                "--protocol",
                "udp",
                "--dest",
                "test3@eth2",
                "--carrier",
                "custom",
                "--verbose",
            ],
        )
    assert result.exit_code == 0, result.output
    assert mock.call_args.kwargs["hosts"] == [("test1", "eth0"), ("test2", None)]
    assert mock.call_args.kwargs["port"] == 8080
    assert mock.call_args.kwargs["protocol"] == "udp"
    assert mock.call_args.kwargs["dest"] == ("test3", "eth2")
    assert mock.call_args.kwargs["carrier"] == "custom"
    assert render_mock.call_args.kwargs["verbose"] is True


def test_bracketed_host_text_survives_end_to_end():
    """A tunnel path can legally include a netdev name like ``eth0[dataplane]``,
    which rich reads as a style tag and eats. Both the refusal header (built by
    joining ``result.path``, printed via ``print_error``) and the
    ``--dry-run`` header/plan (``print_check_dry_run``) must survive it end
    to end — asserted through ``runner.invoke``'s REAL render path, not an
    isolated helper call that could pass while the wiring rots."""
    refusal_report = _check_report(
        path=["test1", "eth0[dataplane]"],
        refusal="cannot use 'eth0[dataplane]' — it is the management interface",
        refusal_hint="use a non-management interface, not eth0[dataplane]",
    )
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(return_value=refusal_report)),
    ):
        result = runner.invoke(tunnel_app, ["check", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 1, result.output
    # Three times: the path in the header, the refusal body, and the hint
    # each print it through their own call, and counting each separately
    # keeps one surviving line from masking another's regression.
    assert result.output.count("eth0[dataplane]") == 3, result.output

    dry_report = _check_report(
        path=["test1", "eth0[dataplane]"],
        dry_run_plan=[
            "would build a throwaway tunnel via eth0[dataplane]",
            "no device was contacted — nothing was measured",
        ],
    )
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.tunnel.check.check_tunnel", AsyncMock(return_value=dry_report)),
    ):
        result = runner.invoke(tunnel_app, ["check", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 0, result.output
    assert "eth0[dataplane]" in result.output


# ── literal output (#785) ────────────────────────────────────────────────────
#
# Every host id, path and argv these lines carry is user data: printed through
# `otto.console.print_literal`, a `[red]` tag, a `:smile:` code and a 300-
# character run all come out as written, on one line, under a 40-column console.


def test_rows_print_hostile_text_verbatim(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "40")
    tunnel_cli._row(HOSTILE)
    out = capsys.readouterr().out
    assert_one_verbatim_line(out, HOSTILE)


def test_list_partial_scan_names_hostile_hosts_verbatim(monkeypatch):
    monkeypatch.setenv("COLUMNS", "40")
    discovery = TunnelDiscovery(tunnels=[], unreachable=[HOSTILE, "b:smile:"])
    with (
        active_context(),
        patch("otto.declared.get_projects", return_value=[]),
        patch("otto.cli.tunnel.discover_tunnels", AsyncMock(return_value=discovery)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
    ):
        result = runner.invoke(tunnel_app, ["list"])
    assert result.exit_code == 0, result.output
    joined = ", ".join(sorted([HOSTILE, "b:smile:"]))
    assert_one_verbatim_line(result.output, f"partial scan — could not reach: {joined}")


def test_remove_could_not_reach_names_hostile_hosts_verbatim(monkeypatch):
    monkeypatch.setenv("COLUMNS", "40")
    report = RemovedReport(
        removed_ids=["tun-abc-161"], killed={}, unreachable=[HOSTILE, "b:smile:"], survivors=[]
    )
    with (
        active_context(),
        patch("otto.cli.tunnel.remove_tunnel", AsyncMock(return_value=report)),
        patch("otto.cli.tunnel.record_tunnel_ids"),
        patch("otto.declared.get_projects", return_value=[]),
    ):
        result = runner.invoke(tunnel_app, ["remove", "tun-abc-161"])
    assert result.exit_code == 1, result.output
    assert_one_verbatim_line(result.output, f"could not reach: {HOSTILE}, b:smile:")


def test_the_added_line_names_hostile_hosts_verbatim(monkeypatch):
    """The ``added`` headline interpolates host ids too, so it prints them literally."""
    monkeypatch.setenv("COLUMNS", "40")
    tunnel = Tunnel(
        protocol="tcp",
        service_port=161,
        path=(TunnelHop(host=HOSTILE), TunnelHop(host="b:smile:")),
    )
    added = AddedTunnel(tunnel=tunnel, carrier_fwd=49200, carrier_rev=49201)
    with (
        patch("otto.fleet.get_lab", return_value=object()),
        patch("otto.cli.tunnel.add_tunnels", AsyncMock(return_value=[added])),
    ):
        result = runner.invoke(tunnel_app, ["add", "--hosts", "test1,test2", "--port", "161"])
    assert result.exit_code == 0, result.output
    assert_one_verbatim_line(
        result.output,
        f"added {tunnel.id} ({HOSTILE} <-> b:smile:, via {tunnel_cli._fmt_via(tunnel)}, "
        "carriers 49200/49201)",
    )
