"""``otto host <id> describe [--depth N]``: a host's details as a Rich panel.

``describe`` contacts no host, so it takes no reservation check and refuses
``--probe``; its panel is the block ``otto lab show`` draws for the same host,
because both draw one record (``host_overview``) with one drawer
(``draw_host_block``).
"""

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any

import pytest
from rich.console import Console

from otto.host.host import HostOverview
from otto.host.options import DEPTH_OPT
from otto.host.overview import host_overview
from otto.host.unix_host import UnixHost
from otto.reservations import MissingReservationError
from otto.utils import cli_exposed
from tests._fixtures.example_project import invoke_app
from tests.unit.templating import conftest as _templating
from tests.unit.templating._lab_project import CREDS, json_source, project, write

# The templating conftest's fixture: a private OTTO_HOME.
otto_home = _templating.otto_home


def _bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, os_type: str = "unix") -> Path:
    """A project whose lab ``bench`` holds ``dut`` (of *os_type*) and the built-in ``local``."""
    root = tmp_path / "sut"
    host: dict[str, Any] = {"ip": "10.0.0.9", "creds": CREDS}
    if os_type != "unix":
        host["os_type"] = os_type
    lab_file = write(
        root / "lab_data" / "lab.json",
        {"labs": {"bench": {}}, "elements": [{"name": "dut", "labs": ["bench"], "hosts": [host]}]},
    )
    sut = project(root, json_source(lab_file))
    monkeypatch.setenv("OTTOPATH", str(sut.root))
    monkeypatch.setenv("COLUMNS", "300")
    monkeypatch.delenv("OTTO_LAB", raising=False)
    return sut.root


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, otto_home: Path) -> Path:
    return _bench(tmp_path, monkeypatch)


def _panel_body(stdout: str) -> list[str]:
    """The lines inside the outer rounded panel, without its borders."""
    return [line[2:-2].rstrip() for line in stdout.splitlines() if line.startswith("│")]


def _show_block(stdout: str, host_id: str) -> list[str]:
    """*host_id*'s block from ``otto lab show``, un-nested from the lab tree by one level."""
    body = _panel_body(stdout)[1:]  # the first line is "lab <name>"
    start = next(i for i, line in enumerate(body) if line[4:].startswith(f"{host_id}  "))
    block = [body[start][4:]]
    for line in body[start + 1 :]:
        if line[:4] in ("├── ", "└── "):
            break
        block.append(line[4:])
    return block


def _refusing_gate(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Install a reservation gate that refuses every check; return the checks it was asked."""
    asked: list[str] = []

    def evaluate() -> None:
        asked.append("evaluate")
        raise MissingReservationError("bench is reserved by bob")

    def check_hosts(**_kw: Any) -> None:
        asked.append("check_hosts")
        raise MissingReservationError("dut is reserved by bob")

    gate = SimpleNamespace(identity=None, evaluate=evaluate, check_hosts=check_hosts)
    monkeypatch.setattr(
        "otto.reservations.factory.build_reservation_gate", lambda *args, **kwargs: gate
    )
    return asked


@pytest.mark.parametrize("depth", ["0", "1", "2"])
def test_describe_prints_same_block_as_show(bench, depth):
    shown = invoke_app("lab", "show", "bench", "--depth", depth)
    described = invoke_app("-l", "bench", "host", "dut", "describe", "--depth", depth)
    assert shown.exit_code == 0, shown.output
    assert described.exit_code == 0, described.output
    assert _panel_body(described.stdout) == _show_block(shown.stdout, "dut")


def test_describe_depth_1_and_default(bench):
    brief = invoke_app("-l", "bench", "host", "dut", "describe", "--depth", "1")
    assert brief.exit_code == 0, brief.output
    assert _panel_body(brief.stdout) == ["dut  UnixHost"]
    full = invoke_app("-l", "bench", "host", "dut", "describe")
    assert full.exit_code == 0, full.output
    assert _panel_body(full.stdout) == [
        "dut  UnixHost",
        "├── address: 10.0.0.9",
        "└── transports: ssh, scp",
    ]
    assert full.stdout.startswith("╭")
    negative = invoke_app("-l", "bench", "host", "dut", "describe", "--depth", "-1")
    assert negative.exit_code == 2, negative.output


def test_describe_needs_no_reservation(bench, monkeypatch):
    asked = _refusing_gate(monkeypatch)
    result = invoke_app("-l", "bench", "host", "dut", "describe")
    assert result.exit_code == 0, result.output
    assert "dut  UnixHost" in result.stdout
    assert asked == []


def test_ordinary_verbs_still_gated(bench, monkeypatch):
    """``exec`` still meets the gate, which refuses it before its body."""
    asked = _refusing_gate(monkeypatch)
    result = invoke_app("-l", "bench", "host", "dut", "exec", "true")
    assert result.exit_code != 0, result.output
    assert asked == ["evaluate"]
    assert "reserved by bob" in str(result.exception) + result.output


def test_describe_project_registered_class(tmp_path, monkeypatch, otto_home):
    """A project's ``RemoteHost`` subclass that overrides nothing describes as show draws it."""
    from otto.host.os_profile import register_host_class

    class BoardHost(UnixHost):
        pass

    register_host_class("board", BoardHost)  # undone by `_isolate_registries`
    _bench(tmp_path, monkeypatch, os_type="board")
    asked = _refusing_gate(monkeypatch)
    described = invoke_app("-l", "bench", "host", "dut", "describe")
    assert described.exit_code == 0, described.output
    assert asked == []
    assert _panel_body(described.stdout)[0] == "dut  BoardHost"
    shown = invoke_app("lab", "show", "bench")
    assert shown.exit_code == 0, shown.output
    assert _panel_body(described.stdout) == _show_block(shown.stdout, "dut")


def test_describe_local_under_empty_scope(monkeypatch, tmp_path):
    """Under an empty scope ``otto host local describe`` resolves and prints, as other verbs do."""
    from tests._fixtures.fleet import _lab, _project, add_builtin_local, dispatch_root

    starved = _project(tmp_path, "starved", labs=["alpha"], hosts=["nothing-here"])
    lab = add_builtin_local(_lab(("a-dut", "alpha"), component_names=["alpha"]))
    result = dispatch_root(
        monkeypatch,
        ["host", "local", "describe"],
        lab=lab,
        projects=[starved],
        env={"COLUMNS": "240"},
    )
    assert result.exit_code == 0, (result.output, repr(result.exception))
    assert _panel_body(result.stdout) == ["local  LocalHost", "└── address: this machine"]


def test_dry_run_describe_prints_the_description(bench):
    real = invoke_app("-l", "bench", "host", "dut", "describe")
    dry = invoke_app("-n", "-l", "bench", "host", "dut", "describe")
    assert dry.exit_code == 0, dry.output
    assert _panel_body(dry.stdout) == _panel_body(real.stdout)


def test_probe_with_describe_is_usage_error(bench, monkeypatch):
    dialed: list[Any] = []
    monkeypatch.setattr("otto.cli.probe.run_probe", dialed.append)
    result = invoke_app("-n", "--probe", "-l", "bench", "host", "dut", "describe")
    assert result.exit_code == 2, result.output
    assert "describe contacts no host; --probe has nothing to check" in result.output
    assert dialed == []


def test_probe_with_an_ordinary_verb_still_dials(bench, monkeypatch):
    """Positive control for the refusal: ``exec`` under ``-n --probe`` dials as before."""
    dialed: list[Any] = []

    def run_probe(references: Any) -> list[Any]:
        dialed.append([ref.host_ids for ref in references])
        return []

    monkeypatch.setattr("otto.cli.probe.run_probe", run_probe)
    result = invoke_app("-n", "--probe", "-l", "bench", "host", "dut", "exec", "true")
    assert result.exit_code == 0, result.output
    assert dialed == [[["dut"]]]


def test_monitor_live_probe_unaffected(bench, monkeypatch):
    """``monitor`` gates by hand (its spec says ``gate=False``); ``--probe`` still runs for it."""
    dialed: list[Any] = []

    def run_probe(references: Any) -> list[Any]:
        dialed.append(references)
        return []

    monkeypatch.setattr("otto.cli.probe.run_probe", run_probe)
    result = invoke_app("-n", "--probe", "-l", "bench", "monitor", "--live")
    assert "--probe has nothing to check" not in result.output
    assert result.exit_code == 0, result.output
    assert len(dialed) == 1


def test_library_describe_returns_complete_record_regardless_of_depth():
    from tests._fixtures.fleet import _host

    host = _host("dut", "bench", 9)
    record = asyncio.run(host.describe(depth=1))
    assert isinstance(record, HostOverview)
    assert record == host_overview(host)
    assert record.address == "10.0.0.9"
    assert record.transports == ["ssh", "scp"]
    assert record.depth == 1
    console = Console(width=200, record=True, color_system=None, file=io.StringIO())
    console.print(record)
    assert "10.0.0.9" not in console.export_text()


def test_an_override_skips_the_reservation_check_only_if_it_says_so(
    tmp_path, monkeypatch, otto_home
):
    """``gate=False`` is a promise about a body: a bare ``@cli_exposed`` override is gated."""
    from otto.cli.expose import verb_marks
    from otto.host.os_profile import register_host_class

    class LoudHost(UnixHost):
        @cli_exposed
        async def describe(self, *, depth: Annotated[int, DEPTH_OPT] = 0) -> HostOverview:
            return await super().describe(depth=depth)

    class QuietHost(UnixHost):
        @cli_exposed(gate=False)
        async def describe(self, *, depth: Annotated[int, DEPTH_OPT] = 0) -> HostOverview:
            return await super().describe(depth=depth)

    loud, quiet = verb_marks(LoudHost, "describe"), verb_marks(QuietHost, "describe")
    assert loud is not None
    assert quiet is not None
    assert loud.gate is True
    assert quiet.gate is False
    register_host_class("loud", LoudHost)  # undone by `_isolate_registries`
    register_host_class("quiet", QuietHost)
    _bench(tmp_path, monkeypatch, os_type="loud")
    asked = _refusing_gate(monkeypatch)
    refused = invoke_app("-l", "bench", "host", "dut", "describe")
    assert refused.exit_code != 0, refused.output
    assert asked == ["evaluate"]
    _bench(tmp_path / "quiet", monkeypatch, os_type="quiet")
    asked.clear()
    result = invoke_app("-l", "bench", "host", "dut", "describe")
    assert result.exit_code == 0, result.output
    assert asked == []
    assert _panel_body(result.stdout)[0] == "dut  QuietHost"


def test_cli_exposed_stamps_the_gate_attribute_the_cli_reads():
    """``otto.utils`` cannot import ``otto.cli``, so the name is spelled twice; this pins it."""
    from otto.cli.invoke import GATE_ATTR

    @cli_exposed(gate=False)
    async def verb(self: Any) -> None: ...

    assert getattr(verb, GATE_ATTR) is False

    @cli_exposed
    async def bare(self: Any) -> None: ...

    assert getattr(bare, GATE_ATTR) is None
