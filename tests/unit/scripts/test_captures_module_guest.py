"""The kernel-module captures on a bed that loads modules on a guest (``captures_module_guest``).

No ssh runs here: a small child process stands in for it, and serves an SSH banner or not.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import captures_module_guest as cmg
from scripts import lab_health
from scripts import refresh_docs_captures as rdc
from scripts.render_chaos_guest_seed import module_guests
from tests._fixtures import module_hosts as module_hosts_module
from tests._fixtures.module_hosts import GuestsNotReadyError, module_hosts

pytestmark = pytest.mark.interpreter_agnostic

FIRST = module_guests()[0]
_SERVE = (
    "import socket, sys\n"
    "s = socket.create_server(('127.0.0.1', int(sys.argv[1])))\n"
    "while True:\n"
    "    c, _ = s.accept(); c.sendall(b'SSH-2.0-x\\r\\n'); c.close()\n"
)


def _lab(path: Path, hosts: int = 1) -> Path:
    row = {"ip": "10.10.200.11", "os_type": "unix", "ssh_options": {"compression_algs": ["none"]}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"elements": [{"name": "dut", "hosts": [row] * hosts}]}))
    return path


@pytest.fixture(autouse=True)
def guests_are_up(monkeypatch):
    """The check that the guests are up asks a hop; nothing here has one."""
    monkeypatch.setattr(module_hosts_module, "require_guests", lambda *a, **k: None)


def _stand_in(monkeypatch, program: str) -> list[list[str]]:
    """Replace the ssh command with ``python -c program <port>``; return what was asked for."""
    asked: list[list[str]] = []

    def command(hop: dict, forward: str) -> list[str]:
        asked.append([hop["ip"], forward])
        return [sys.executable, "-c", program, forward.split(":")[1]]

    monkeypatch.setattr(lab_health, "forward_command", command)
    return asked


def test_guests_that_are_not_up_are_refused_naming_the_command_and_nothing_is_opened(
    monkeypatch,
):
    asked = _stand_in(monkeypatch, _SERVE)

    def missing(*_a, **_k) -> None:
        raise GuestsNotReadyError("run `make module-guests`")

    monkeypatch.setattr(module_hosts_module, "require_guests", missing)
    with (
        pytest.raises(cmg.ModuleGuestError, match="make module-guests"),
        cmg.module_guest(),
    ):
        pytest.fail("the block ran without guests")
    assert asked == []


def test_the_first_guest_is_reached_through_its_hop_and_built_for(monkeypatch):
    asked = _stand_in(monkeypatch, _SERVE)
    with cmg.module_guest() as guest:
        assert guest is not None
        assert guest.build_tree == module_hosts().build_tree
        ((_hop, forward),) = asked
        assert forward == f"127.0.0.1:{guest.port}:{FIRST.mgmt.guest_ip}:22"
        assert cmg._answers(guest.port)
    assert not cmg._answers(guest.port), "the forward outlived the run"


def test_an_ssh_that_ends_is_an_error_that_names_the_guest(monkeypatch):
    _stand_in(monkeypatch, "raise SystemExit(5)")
    with (
        pytest.raises(cmg.ModuleGuestError, match=rf"{FIRST.host_id} through {FIRST.hop}.*5"),
        cmg.module_guest(),
    ):
        pytest.fail("the block ran without a way to the guest")


def test_an_ssh_that_ends_during_the_run_is_said(monkeypatch, capsys):
    _stand_in(monkeypatch, _SERVE)
    started = []
    start = subprocess.Popen

    def popen(command):
        started.append(start(command))
        return started[-1]

    monkeypatch.setattr(cmg.subprocess, "Popen", popen)
    with cmg.module_guest():
        (forward,) = started
        forward.kill()
        forward.wait()
    said = capsys.readouterr().err
    assert f"the way to {FIRST.host_id} had already ended: ssh exited -9" in said


def test_the_lab_leads_to_the_guest_and_still_holds_one_host(tmp_path):
    lab = _lab(tmp_path / "k" / "lab_data" / "lab.json")
    cmg.ModuleGuest(port=2222, build_tree=Path("/t")).point_lab(lab)
    (element,) = json.loads(lab.read_text())["elements"]
    assert element["hosts"] == [
        {
            "ip": "127.0.0.1",
            "os_type": "unix",
            "ssh_options": {
                "compression_algs": ["none"],
                "port": 2222,
                "known_hosts": str(tmp_path / "module_guest_known_hosts"),
            },
        }
    ]


def test_a_lab_of_two_hosts_is_refused(tmp_path):
    with pytest.raises(cmg.ModuleGuestError, match="holds 2 hosts"):
        cmg.ModuleGuest(port=1, build_tree=Path("/t")).point_lab(_lab(tmp_path / "l.json", 2))


def test_only_the_module_projects_get_the_guest_and_its_kernel_tree(tmp_path):
    for project in ("k", "other"):
        _lab(tmp_path / "examples" / project / "lab_data" / "lab.json")
    ctx = rdc.RunContext(
        examples_root=tmp_path / "examples",
        captures_dir=tmp_path / "captures",
        tmp=tmp_path / "scratch",
        module_projects=["k"],
        module_guest=cmg.ModuleGuest(port=2222, build_tree=Path("/usr/src/h")),
    )
    ctx.tmp.mkdir()
    ips = {}
    trees = {}
    for project in ("k", "other"):
        cap = rdc.Capture(id=project, argv=["x"], project=project)
        lab = json.loads((ctx.project_dir(cap) / "lab_data" / "lab.json").read_text())
        ips[project] = lab["elements"][0]["hosts"][0]["ip"]
        trees[project] = ctx.env(cap).get("KDIR")
    assert ips == {"k": "127.0.0.1", "other": "10.10.200.11"}
    assert trees == {"k": "/usr/src/h", "other": None}


def test_the_forward_holds_a_port_and_fails_when_it_cannot():
    hop = {"ip": "10.0.0.1", "creds": [{"login": "vagrant", "password": "pw"}]}
    command = lab_health.forward_command(hop, "127.0.0.1:1:10.0.0.2:22")
    assert command[:4] == ["sshpass", "-p", "pw", "ssh"]
    assert "ExitOnForwardFailure=yes" in command
    assert command[-4:] == ["-N", "-L", "127.0.0.1:1:10.0.0.2:22", "vagrant@10.0.0.1"]


@pytest.mark.parametrize(
    "table",
    ["kernel_modules = 1\n", '[kernel_modules]\nprojects = "p"\n', "[kernel_modules]\nx = []\n"],
)
def test_the_module_projects_are_a_list_of_names(tmp_path, table):
    manifest = tmp_path / "captures.toml"
    manifest.write_text(table)
    with pytest.raises(rdc.CaptureError, match="kernel_modules"):
        rdc.read_manifest(manifest)


def test_a_module_project_no_capture_runs_is_refused(tmp_path):
    manifest = tmp_path / "captures.toml"
    manifest.write_text('[kernel_modules]\nprojects = ["typo"]\n')
    with pytest.raises(rdc.CaptureError, match="no capture runs project 'typo'"):
        rdc.read_manifest(manifest)


def test_the_kernel_quickstart_is_the_module_project():
    assert rdc.read_manifest(rdc.DEFAULT_MANIFEST).module_projects == ["quickstart-kmod"]
