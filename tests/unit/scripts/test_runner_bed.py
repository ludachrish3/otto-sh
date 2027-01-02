"""Bringing the unix bed up on a runner: ``scripts/bed/runner_bed.py`` against a recorded shell.

Nothing here starts a container or runs Docker: the module's commands go through one ``Shell``
seam, and the tests hand it a recorder that answers each command and keeps the list.
"""

import contextlib
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from otto.host.survey import snmp_check
from otto.snmp import SnmpGet
from otto.utils import wait_for
from scripts.bed import bed_file, guest_files, hosts, ready_images, runner_bed
from scripts.bed.registry import Package
from scripts.bed.runner_bed import BedError, Need
from scripts.build_busybox_guest_images import GUEST_TABLE
from scripts.process_group import UndrainedError, process_state
from scripts.render_chaos_guest_seed import GUESTS as UBUNTU_GUESTS
from tests._fixtures import bed_images
from tests._fixtures.labdata import flat_hosts
from tests._fixtures.lane_labs import needed_labs
from tests._fixtures.paths import CHECKOUT_ROOT

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

TABLE = hosts.read_hosts()
HOSTS = ["test1", "test2", "test3"]
ROLES = {"test1": "docker mysql console_server", "test2": "docker mysql console_host"}
SNMP_ASKED: "list[tuple[int, list[str]]]" = []
GUEST_FILES = Path("/gf")
VERIFIED: "list[Path]" = []


@pytest.fixture(autouse=True)
def _a_bed_of_no_guests_that_writes_under_tmp(monkeypatch, tmp_path):
    """The default view, the run files under *tmp_path*, and every SNMP agent answering."""
    monkeypatch.delenv("BED_LABS", raising=False)
    monkeypatch.delenv("BED_ACCEL", raising=False)
    monkeypatch.delenv("BED_COPIES", raising=False)
    monkeypatch.delenv("BED_KMODCOV_KERNEL", raising=False)
    monkeypatch.setattr(runner_bed, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(runner_bed, "BED_FILE", tmp_path / "run" / "bed.json")
    SNMP_ASKED.clear()

    async def answered(address, port, community, version, oids, **_):
        SNMP_ASKED.append((port, list(oids)))
        return SnmpGet(outcome="answered", values=dict.fromkeys(oids, 4242))

    monkeypatch.setattr(snmp_check, "snmp_get", answered)


@pytest.fixture(autouse=True)
def _a_guest_files_directory_that_verifies(monkeypatch):
    """``guest_files.verify`` is tested by its own file; here it answers and is recorded."""
    VERIFIED.clear()
    monkeypatch.setattr(guest_files, "verify", VERIFIED.append)


def _done(stdout: str = "", returncode: int = 0) -> "subprocess.CompletedProcess[str]":
    return subprocess.CompletedProcess([], returncode, stdout, "")


@dataclass
class Recorder:
    """A shell that answers by the first matching rule and keeps every command, in order."""

    rules: "list[tuple[Callable[[list[str]], bool], subprocess.CompletedProcess[str]]]" = field(
        default_factory=list
    )
    calls: "list[list[str]]" = field(default_factory=list)
    privileged: "list[list[str]]" = field(default_factory=list)
    limits: "list[float | None]" = field(default_factory=list)
    environments: "list[Mapping[str, str] | None]" = field(default_factory=list)
    logs: "list[Path | None]" = field(default_factory=list)

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        privileged: bool = False,
        timeout_s: "float | None" = None,
        end_all: bool = False,
        env: "Mapping[str, str] | None" = None,
    ) -> "subprocess.CompletedProcess[str]":
        command = list(argv)
        self.calls.append(command)
        self.limits.append(timeout_s)
        self.environments.append(env)
        if privileged:
            self.privileged.append(command)
        for matches, answer in self.rules:
            if matches(command):
                if check and answer.returncode != 0:
                    raise BedError(f"{command} failed")
                return answer
        return _done()

    exit_status: int = 0

    def stream(
        self,
        argv: Sequence[str],
        *,
        privileged: bool = False,
        log: "Path | None" = None,
        environment: "Mapping[str, str] | None" = None,
    ) -> int:
        self.run(argv, privileged=privileged)
        self.logs.append(log)
        return self.exit_status

    def lines(self) -> "list[str]":
        return [" ".join(call) for call in self.calls]


def _interfaces(name: str, mgmt: str = "") -> str:
    row = next(row for row in TABLE["host"].values() if row["name"] == name)
    return (
        f"2: eth0    inet 10.0.2.2/24 brd 10.0.2.255 scope global eth0\\       valid_lft\n"
        f"3: eth1    inet {mgmt or row['mgmt_ip'] + '/24'} brd 10.10.200.255 scope global\n"
        f"4: eth2    inet {row['data_ip']}/24 brd 192.168.1.255 scope global eth2\\       v\n"
    )


def _happy(names: "Sequence[str]" = HOSTS) -> Recorder:
    rec = Recorder()
    for name in names:
        rec.rules.append(
            (
                lambda c, n=name: c[:3] == ["docker", "exec", n] and "ip" in c,
                _done(_interfaces(name)),
            )
        )
    # A guest's unit is asked for its start as well; a host's own unit only for its state.
    started = _done("ActiveState=active\nInvocationID=first\n")
    rec.rules.append((lambda c: "InvocationID" in c, started))
    rec.rules.append((lambda c: "ActiveState" in c, _done("ActiveState=active\n")))
    rec.rules.append((_is_serial_probe, _done("AT-LOGIN\n")))
    rec.rules.append((lambda c: "python3" in c and "-c" in c, _done("OK login\n")))
    return rec


def _is_serial_probe(command: "list[str]") -> bool:
    """The probe that reads a serial console's state, whose text names the states it prints."""
    return "-c" in command and any("AT-PASSWORD" in word for word in command)


def _runs(rec: Recorder) -> "list[list[str]]":
    return [call for call in rec.calls if call[:3] == ["docker", "run", "-d"]]


def _named(command: "list[str]") -> str:
    return command[command.index("--name") + 1]


def _view(monkeypatch, view: str) -> None:
    monkeypatch.setenv("BED_LABS", view)


def _guest_entries(lab: str) -> "list[dict]":
    """The lab file's own guests of *lab* (the oracle: no code under test reads them)."""
    return [h for h in flat_hosts("tech1", with_labs=True) if lab in h["labs"] and h.get("hop")]


def _plain_guests() -> tuple:
    return runner_bed.guest_view.bed_view(runner_bed.LAB_FILE, ["busybox"]).guests


def _guest_entries_as_read(lab: str) -> "list[dict]":
    """The entries as the view reads them, before any copy is laid over one."""
    return [g.entry for g in runner_bed.guest_view.bed_view(runner_bed.LAB_FILE, [lab]).guests]


def test_the_networks_are_the_beds_three_with_named_bridges():
    assert runner_bed.network_commands(TABLE) == [
        ["docker", "network", "create", "--subnet", "10.0.2.0/24", "-o",
         "com.docker.network.bridge.name=otto-bed-nat", "otto-bed-nat"],
        ["docker", "network", "create", "--subnet", "10.10.200.0/24", "-o",
         "com.docker.network.bridge.name=otto-bed-mgmt", "otto-bed-mgmt"],
        ["docker", "network", "create", "--subnet", "192.168.1.0/24", "-o",
         "com.docker.network.bridge.name=otto-bed-data", "otto-bed-data"],
    ]  # fmt: skip


def test_a_container_is_started_with_exactly_these_arguments():
    ifname = "driver-opt=com.docker.network.endpoint.ifname"
    command = runner_bed.container_command(
        TABLE, "test2", "otto-bed:runner", run_file=Path("/w/run/test2")
    )
    assert command == [
        "docker", "run", "-d", "--pull=never", "--privileged", "--sysctl", "net.ipv4.ip_forward=0",
        "--cgroupns=private", "--tmpfs", "/run",
        "-v", "/var/lib/docker", "-v", "/var/lib/containerd",
        "-v", "/w/run/test2:/etc/otto-bed/run:ro",
        "--network", f"name=otto-bed-nat,gw-priority=1,{ifname}=eth0",
        "--network", f"name=otto-bed-mgmt,ip=10.10.200.12,{ifname}=eth1",
        "--network", f"name=otto-bed-data,ip=192.168.1.12,{ifname}=eth2",
        "--name", "test2", "--hostname", "test2", "otto-bed:runner",
    ]  # fmt: skip


def test_up_runs_its_steps_in_order_with_the_runner_addresses_and_modules():
    rec = _happy()
    runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    lines = rec.lines()
    kinds = [
        next(i for i, line in enumerate(lines) if line.startswith(prefix))
        for prefix in (
            "docker build",
            "modprobe sch_netem",
            "docker network create",
            "ip addr add 10.10.200.100/24",
            "docker run -d --pull=never --privileged",
            "docker exec test1 ip -o -4",
            "docker exec test1 systemctl show",
            f"{runner_bed.sys.executable} scripts/lab_health.py --labs unix",
        )
    ]
    assert kinds == sorted(kinds)
    assert [c for c in rec.privileged if c[0] == "modprobe"] == [
        ["modprobe", module] for module in ("sch_netem", "sch_prio", "cls_u32", "8021q", "tun")
    ]
    assert ["ip", "addr", "add", "10.10.200.100/24", "dev", "otto-bed-mgmt"] in rec.privileged
    assert ["ip", "addr", "add", "192.168.1.100/24", "dev", "otto-bed-data"] in rec.privileged
    assert not [c for c in rec.privileged if c[:2] == ["ip", "addr"] and "otto-bed-nat" in c]
    assert sum(1 for line in lines if line.startswith("docker run -d")) == 3
    assert all("/etc/otto-bed/run:ro" in line for line in lines if line.startswith("docker run -d"))
    assert not [line for line in lines if "firmware" in line or "docker exec test1 timeout" in line]
    assert not [line for line in lines if "docker pull" in line or "image inspect" in line], (
        "the hosts pull their own images; the bring-up seeds nothing"
    )
    assert lines[0] == (
        "docker build --file scripts/bed/image/Dockerfile --target host"
        " --tag otto-bed:runner-host ."
    )
    assert all(
        call[-1] == "otto-bed:runner-host"
        for call in rec.calls
        if call[:3] == ["docker", "run", "-d"]
    )


def test_a_wrong_interface_name_or_address_stops_up_naming_the_host_and_interface():
    rec = _happy()
    rec.rules.insert(
        0,
        (
            lambda c: c[:3] == ["docker", "exec", "test2"] and "ip" in c,
            _done(_interfaces("test2").replace("eth1", "eth9")),
        ),
    )
    with pytest.raises(BedError, match=r"test2: eth1 should be 10\.10\.200\.12/24"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    assert not [line for line in rec.lines() if "systemctl show" in line or "lab_health" in line]


def test_every_bed_interface_gets_the_lab_vms_queue_length_before_the_roles_are_awaited():
    """A container's interface has queue length 0, which otto refuses to impair."""
    rec = _happy()
    runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    lines = rec.lines()
    for host in HOSTS:
        for net in runner_bed.networks(TABLE):
            want = f"docker exec {host} ip link set dev {net.ifname} txqueuelen 1000"
            assert want in lines, want
    last_set = max(i for i, line in enumerate(lines) if "txqueuelen" in line)
    assert last_set < min(i for i, line in enumerate(lines) if "systemctl show" in line)


def test_only_the_nat_network_asks_for_the_default_route():
    """The default route is eth0 on the VMs: only the NAT network has the gateway priority."""
    for key in HOSTS:
        command = runner_bed.container_command(TABLE, key, "img", run_file=Path("/x"))
        networks = [word for word in command if word.startswith("name=otto-bed-")]
        assert [("gw-priority=1" in word) for word in networks] == [True, False, False], key


def test_the_nat_interface_is_checked_too():
    rec = _happy()
    wrong = _interfaces("test1").replace("10.0.2.2/24", "172.17.0.2/16")
    rec.rules.insert(
        0, (lambda c: c[:3] == ["docker", "exec", "test1"] and "ip" in c, _done(wrong))
    )
    with pytest.raises(BedError, match=r"test1: eth0 should be an address in 10\.0\.2\.0/24"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    rec = _happy()
    missing = "\n".join(_interfaces("test1").splitlines()[1:])
    rec.rules.insert(
        0, (lambda c: c[:3] == ["docker", "exec", "test1"] and "ip" in c, _done(missing))
    )
    with pytest.raises(BedError, match=r"test1: eth0 should be"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)


def test_a_wrong_address_is_refused_as_a_wrong_name_is():
    rec = _happy()
    rec.rules.insert(
        0,
        (
            lambda c: c[:3] == ["docker", "exec", "test3"] and "ip" in c,
            _done(_interfaces("test3", mgmt="10.10.200.99/24")),
        ),
    )
    with pytest.raises(BedError, match=r"test3: eth1 should be 10\.10\.200\.13/24"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)


def test_a_timeout_names_the_host_and_the_role_it_stopped_in():
    rec = _happy()
    rec.rules.insert(
        0, (lambda c: "ActiveState" in c and "test2" in c, _done("ActiveState=activating\n"))
    )
    rec.rules.insert(
        0,
        (
            lambda c: "journalctl" in c and "test2" in c,
            _done("otto-bed: base install\notto-bed: base start\notto-bed: docker install\n"),
        ),
    )
    with pytest.raises(BedError) as raised:
        runner_bed.up(rec, timeout_s=0.05, poll_s=0.01)
    text = str(raised.value)
    assert "test2 (at docker install)" in text
    assert "test1" not in text
    assert "test3" not in text
    assert "0.05 s passed" in text
    assert not [line for line in rec.lines() if "lab_health" in line]


def test_a_failed_unit_ends_the_wait_at_once_with_that_hosts_journal():
    rec = _happy()
    rec.rules.insert(
        0, (lambda c: "ActiveState" in c and "test3" in c, _done("ActiveState=failed\n"))
    )
    rec.rules.insert(
        0,
        (
            lambda c: "journalctl" in c and "test3" in c,
            _done("otto-bed: base install\notto-bed: mysql start\nmysql: no space left\n"),
        ),
    )
    with pytest.raises(BedError) as raised:
        runner_bed.up(rec, timeout_s=60, poll_s=5)
    text = str(raised.value)
    assert "test3: otto-bed.service failed, at mysql start" in text
    assert "mysql: no space left" in text


def test_the_roles_are_done_only_when_the_state_reads_active():
    rec = Recorder()
    rec.rules.append((lambda c: "ActiveState" in c, _done("ActiveState=activating\n")))
    with pytest.raises(BedError, match="had not finished"):
        runner_bed.wait_for_roles(rec, ["test1"], timeout_s=0.03, poll_s=0.01)
    rec = Recorder([(lambda c: "ActiveState" in c, _done("", returncode=1))])
    with pytest.raises(BedError, match="before its first role"):
        runner_bed.wait_for_roles(rec, ["test1"], timeout_s=0.03, poll_s=0.01)


def test_down_removes_the_containers_and_networks_and_skips_what_is_absent():
    rec = Recorder([(lambda c: True, _done("", returncode=1))])
    runner_bed.down(rec)
    assert rec.lines() == [
        "docker rm -f -v test1",
        "docker rm -f -v test2",
        "docker rm -f -v test3",
        "docker rm -f -v zephyr",
        "docker rm -f otto-bed-registry",
        "docker network rm otto-bed-nat",
        "docker network rm otto-bed-mgmt",
        "docker network rm otto-bed-data",
    ]


def test_diagnostics_saves_every_item_per_host_and_never_touches_a_console(tmp_path):
    rec = Recorder([(lambda c: c[:2] == ["docker", "logs"], _done("", returncode=1))])
    runner_bed.diagnostics(rec, tmp_path)
    for name in HOSTS:
        for item in (
            "journal.txt",
            "processes.txt",
            "failed-units.txt",
            "docker-logs.txt",
            "ip-addr.txt",
            "ip-route.txt",
            "memory.txt",
            "disk.txt",
        ):
            assert (tmp_path / name / item).is_file(), (name, item)
    assert (tmp_path / "runner" / "ip-route.txt").is_file()
    assert set(rec.limits) == {runner_bed.DIAGNOSTIC_TIMEOUT_S}, "every command has a time limit"
    assert "journalctl -b" in (tmp_path / "test1" / "journal.txt").read_text()
    assert "[exit 1]" in (tmp_path / "test2" / "docker-logs.txt").read_text()
    assert (tmp_path / "runner" / "disk.txt").is_file()
    assert (tmp_path / "runner" / "dmesg.txt").is_file()
    first_host = next(n for n, line in enumerate(rec.lines()) if line.startswith("docker exec"))
    assert not [line for line in rec.lines()[first_host:] if "docker" not in line], (
        "the runner's own files come before the hosts', which may be wedged"
    )
    assert "wchan" in (tmp_path / "test3" / "processes.txt").read_text()
    everything = " ".join(rec.lines())
    for console in ("4001", "4102", "telnet", "ser2net", "ttyV0", "socat", "nc "):
        assert console not in everything, console


def _machine(*, have: "set[str]" = frozenset(), paths: "set[str]" = frozenset()) -> "list[Need]":
    return runner_bed.needs(
        CHECKOUT_ROOT,
        which=lambda tool: f"/usr/bin/{tool}" if tool in have else None,
        exists=lambda path: path in paths,
    )


def test_preflight_names_every_missing_need_and_exits_one(capsys):
    assert runner_bed.preflight(_machine()) == 1
    err = capsys.readouterr().err
    for name in (
        *(f"gcc-{v}" for v in range(9, 15)),
        *(f"gcov-{v}" for v in range(9, 15)),
        "clang",
        "llvm-cov",
        "lcov",
        "cmake",
        "g++-13",
        "GoogleTest",
        "sshpass",
        "docker",
        "the built coverage web app",
    ):
        assert f"missing: {name} " in err, name


def test_preflight_is_quiet_and_zero_when_everything_is_there(capsys):
    have = {f"{tool}-{v}" for tool in ("gcc", "gcov") for v in range(9, 15)} | {
        "clang", "llvm-cov", "lcov", "cmake", "g++-13", "sshpass", "docker",
    }  # fmt: skip
    paths = {
        "/usr/include/gtest/gtest.h",
        str(CHECKOUT_ROOT / runner_bed.COVAPP),
    }
    assert runner_bed.preflight(_machine(have=have, paths=paths)) == 0
    assert capsys.readouterr().err == ""


def test_setup_installs_only_what_is_missing_and_builds_the_web_app_once():
    have = {"gcc-11", "gcov-11", "clang", "llvm-cov", "docker"}
    rec = Recorder()
    runner_bed.setup(rec, _machine(have=have))
    assert rec.calls[0][0] == "scripts/ci_apt_install.sh"
    packages = rec.calls[0][1:]
    assert not {"gcc-11", "clang", "llvm"} & set(packages)
    assert {
        "gcc-9",
        "gcc-14",
        "lcov",
        "cmake",
        "g++-13",
        "sshpass",
        "libgtest-dev",
    } <= set(packages)
    assert packages == sorted(set(packages))
    assert rec.calls[1] == ["make", runner_bed.COVAPP]
    assert len(rec.calls) == 2


def test_setup_streams_the_install_and_stops_when_it_fails():
    rec = Recorder()
    rec.exit_status = 1
    with pytest.raises(runner_bed.BedError, match=r"ci_apt_install\.sh failed \(1\)"):
        runner_bed.setup(rec, _machine(have=set()))
    assert len(rec.calls) == 1, "nothing is built after a failed install"
    assert rec.logs == [None], "the output goes to the job's log as it comes"


def test_setup_with_nothing_missing_runs_nothing():
    have = {f"{tool}-{v}" for tool in ("gcc", "gcov") for v in range(9, 15)} | {
        "clang", "llvm-cov", "lcov", "cmake", "g++-13", "sshpass", "docker",
    }  # fmt: skip
    paths = {
        "/usr/include/gtest/gtest.h",
        str(CHECKOUT_ROOT / runner_bed.COVAPP),
    }
    rec = Recorder()
    runner_bed.setup(rec, _machine(have=have, paths=paths))
    assert rec.calls == []


def test_the_image_lists_name_only_unix_hosts_and_hold_every_dockerfile_base():
    unix = {key for key, row in TABLE["host"].items() if row["group"] == "unix"}
    assert {key for key, row in TABLE["host"].items() if row.get("images")} <= unix
    held = {image for row in TABLE["host"].values() for image in row.get("images", ())}
    bases = set()
    for dockerfile in (CHECKOUT_ROOT / "tests").glob("project[0-9]/docker/**/Dockerfile"):
        bases |= set(re.findall(r"(?m)^FROM (\S+)", dockerfile.read_text()))
    assert bases <= held, sorted(bases - held)


@pytest.mark.parametrize(
    "path",
    [
        "tests/e2e/docker/test_docker_terminal_e2e.py",
        "tests/e2e/docker/test_docker_nested_app_shell_e2e.py",
        "tests/e2e/docker/test_docker_identity_e2e.py",
        "tests/e2e/cov/test_docker_image_coverage_e2e.py",
        "tests/conformance/_container_cells.py",
        "tests/integration/test_docker_build.py",
        "tests/integration/test_docker_root_owned_files.py",
        "tests/integration/test_docker_compose_product.py",
    ],
)
def test_the_tests_read_their_image_names_from_the_one_module(path):
    """No string outside a docstring spells a bed image: bump ``ALPINE`` and every test follows."""
    from tests._fixtures import bed_parts

    assert "from tests._fixtures.bed_images import" in (CHECKOUT_ROOT / path).read_text()
    spelled = re.compile("|".join(re.escape(image) for image in _bed_image_names()))
    assert bed_parts.file_evidence(CHECKOUT_ROOT / path, spelled) is None, path


def _bed_image_names() -> "set[str]":
    return {bed_images.ALPINE, bed_images.CENTOS, bed_images.UBUNTU}


def test_the_bed_networks_hold_the_hosts_and_the_runner():
    import ipaddress

    nets = {net.kind: net for net in runner_bed.networks(TABLE)}
    assert [net.kind for net in runner_bed.networks(TABLE)] == ["nat", "mgmt", "data"]
    for key, row in TABLE["host"].items():
        assert ipaddress.ip_address(row["mgmt_ip"]) in ipaddress.ip_network(nets["mgmt"].subnet), (
            key
        )
        assert ipaddress.ip_address(row["data_ip"]) in ipaddress.ip_network(nets["data"].subnet), (
            key
        )
    assert nets["mgmt"].runner_ip == "10.10.200.100"
    assert nets["data"].runner_ip == "192.168.1.100"
    assert nets["nat"].runner_ip is None
    assert [nets[k].ifname for k in ("nat", "mgmt", "data")] == ["eth0", "eth1", "eth2"]


def test_a_view_with_none_of_the_beds_hosts_is_refused():
    with pytest.raises(BedError, match="none of the hosts"):
        runner_bed.hosts_of(TABLE, {"bb1161-qemu"})


@pytest.fixture
def plain_bed():
    """A bed is up, and none of its guests has a unit to look at."""
    runner_bed.RUN_DIR.mkdir(parents=True)
    bed_file.write(runner_bed.BED_FILE, bed_file.BedFile(own_bed=True, guests_share_cpu=False))


@pytest.mark.usefixtures("plain_bed")
def test_a_lane_runs_in_a_pid_namespace_of_its_own_as_the_runners_user(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/home/runner/.local/bin")
    monkeypatch.setenv("HOME", "/home/runner")
    monkeypatch.setattr(runner_bed.getpass, "getuser", lambda: "runner")
    rec = Recorder()
    status = runner_bed.run(
        rec, ["make", "coverage-bed-unix", "COVERAGE_WORKERS=4"], init="/usr/bin/docker-init"
    )
    assert status == 0
    assert rec.calls == [
        [
            "unshare", "--pid", "--fork", "--mount-proc", "--kill-child",
            "/usr/bin/docker-init", "--",
            "sudo", "-E", "-u", "runner", "env",
            "-u", "MAKEFLAGS", "-u", "MFLAGS", "-u", "PYTEST_ADDOPTS", "-u", "BASE",
            "-u", "CONFORMANCE_CELLS",
            "PATH=/usr/bin:/home/runner/.local/bin", "HOME=/home/runner",
            f"OTTO_BED_FILE={runner_bed.BED_FILE}",
            "make", "coverage-bed-unix", "COVERAGE_WORKERS=4",
        ]
    ]  # fmt: skip
    assert rec.privileged == rec.calls, "unshare needs root"


@pytest.mark.usefixtures("plain_bed")
@pytest.mark.parametrize("status", [0, 1, 2, 137])
def test_run_returns_the_commands_own_exit_status(status):
    rec = Recorder()
    rec.exit_status = status
    assert runner_bed.run(rec, ["true"], init="/x/docker-init") == status


@pytest.mark.usefixtures("plain_bed")
def test_run_takes_docker_init_from_the_path_or_its_usual_place(monkeypatch):
    monkeypatch.setattr(runner_bed.shutil, "which", lambda name: "/opt/bin/docker-init")
    rec = Recorder()
    runner_bed.run(rec, ["true"])
    assert "/opt/bin/docker-init" in rec.calls[0]
    monkeypatch.setattr(runner_bed.shutil, "which", lambda name: None)
    rec = Recorder()
    runner_bed.run(rec, ["true"])
    assert runner_bed.DOCKER_INIT in rec.calls[0]


def test_run_without_a_command_is_refused():
    with pytest.raises(BedError, match="needs a command"):
        runner_bed.run(Recorder(), [])


def test_the_command_line_passes_everything_after_the_double_dash_to_run(monkeypatch):
    seen = []
    monkeypatch.setattr(
        runner_bed, "run", lambda shell, command, log=None: seen.append((list(command), log)) or 3
    )
    words = ["make", "stability-tunnel", "COUNT=1", "CYCLES=2"]
    assert runner_bed.main(["run", "--", *words]) == 3
    assert runner_bed.main(["run", "--log", "reports/bed/lane.txt", "--", *words]) == 3
    assert seen == [(words, None), (words, Path("reports/bed/lane.txt"))]


@pytest.mark.usefixtures("plain_bed")
def test_run_hands_the_log_path_to_the_shell(tmp_path):
    rec = Recorder()
    runner_bed.run(rec, ["true"], init="/x/docker-init", log=tmp_path / "lane.txt")
    assert rec.logs == [tmp_path / "lane.txt"]


def test_up_and_the_other_commands_take_no_labs_option():
    for command in ("up", "preflight", "setup", "down"):
        with pytest.raises(SystemExit):
            runner_bed.main([command, "--labs", "unix"])


# --- the real shell, on real commands -------------------------------------------------


def test_a_failed_command_carries_its_stdout_and_its_stderr():
    shell = runner_bed.RealShell(sudo=())
    with pytest.raises(BedError) as raised:
        shell.run(["sh", "-c", "echo the-table-row; echo the-error >&2; exit 3"])
    assert "(3)" in str(raised.value)
    assert "the-table-row" in str(raised.value)
    assert "the-error" in str(raised.value)
    assert raised.value.stdout == "the-table-row\n"
    assert raised.value.stderr == "the-error\n"


def test_extra_variables_are_added_to_the_inherited_ones_and_only_for_that_command(monkeypatch):
    monkeypatch.setenv("BED_INHERITED", "kept")
    shell = runner_bed.RealShell(sudo=())
    script = 'echo "$BED_EXTRA $BED_INHERITED"'
    assert shell.run(["sh", "-c", script], env={"BED_EXTRA": "given"}).stdout == "given kept\n"
    assert shell.run(["sh", "-c", script]).stdout == " kept\n"


def test_a_streamed_command_runs_in_the_environment_it_is_given_and_no_other(tmp_path, monkeypatch):
    """The one way to take a variable away from a command: give it the whole environment."""
    monkeypatch.setenv("BED_INHERITED", "kept")
    shell = runner_bed.RealShell(sudo=())
    script = 'echo "[$BED_GIVEN][$BED_INHERITED]"'
    given = {"BED_GIVEN": "yes", "PATH": os.environ["PATH"]}
    log = tmp_path / "out.txt"
    assert shell.stream(["sh", "-c", script], environment=given, log=log) == 0
    assert log.read_text() == "[yes][]\n"
    assert shell.stream(["sh", "-c", script], environment=given) == 0
    log.unlink()
    assert shell.stream(["sh", "-c", script], log=log) == 0
    assert log.read_text() == "[][kept]\n"


def test_output_that_is_not_utf8_is_decoded_not_raised():
    shell = runner_bed.RealShell(sudo=())
    done = shell.run(["sh", "-c", "printf '\\377\\376 ok'"])
    assert done.stdout.endswith(" ok")


def test_a_command_past_its_limit_is_killed_and_answers_124():
    shell = runner_bed.RealShell(sudo=())
    done = shell.run(["sleep", "30"], check=False, timeout_s=0.2)
    assert done.returncode == runner_bed.TIMED_OUT
    assert "timed out after 0.2 s" in done.stderr


_STUBBORN = (
    "trap '' TERM; (trap '' TERM; echo $BASHPID; echo $BASHPID > {0}; exec sleep 600) & wait"
)


def _ended(pid: int) -> bool:
    """Whether *pid* has run its course: gone, or dead and not yet collected."""
    return process_state(pid) in (None, "X", "Z")


@pytest.fixture
def started(tmp_path, monkeypatch):
    """The file a command's own child writes its pid to; a command's limit counts from then on.

    So no test asks for a process to start within a time. What is left at the end is killed.
    """
    path = tmp_path / "pid"
    real = subprocess.Popen.communicate

    def communicate(self, *args, **kwargs):
        wait_for(
            lambda: path.exists() and path.read_text().endswith("\n"),
            60,
            interval=0.02,
            on_timeout="the command did not start",
        )
        return real(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    yield path
    if path.exists() and not _ended(int(path.read_text())):
        os.kill(int(path.read_text()), signal.SIGKILL)


def test_with_end_all_nothing_the_command_started_is_left_at_the_limit(started):
    done = runner_bed.RealShell(sudo=()).run(
        ["bash", "-c", _STUBBORN.format(started)], check=False, timeout_s=0.5, end_all=True
    )
    assert done.returncode == runner_bed.TIMED_OUT
    assert "timed out after 0.5 s" in done.stderr
    pid = started.read_text().strip()
    assert done.stdout.split() == [pid], "what it said before the limit is kept"
    # No wait here: what the command started must be gone when the call has returned.
    assert _ended(int(pid))


def test_without_end_all_a_limit_does_not_wait_for_what_the_command_left(started):
    done = runner_bed.RealShell(sudo=()).run(
        ["bash", "-c", _STUBBORN.format(started)], check=False, timeout_s=0.5
    )
    assert done.returncode == runner_bed.TIMED_OUT
    assert not _ended(int(started.read_text())), "it still holds the pipes"


def test_a_pipe_that_something_outside_the_group_holds_does_not_hold_the_call(started):
    script = f"setsid bash -c 'echo $$ > {started}; exec sleep 600' & wait"
    done = runner_bed.RealShell(sudo=()).run(
        ["bash", "-c", script], check=False, timeout_s=0.5, end_all=True
    )
    assert done.returncode == runner_bed.TIMED_OUT
    assert not _ended(int(started.read_text()))


@pytest.fixture
def interrupted(started, monkeypatch):
    """Every ``communicate`` ends in an interrupt; the children it was called for."""
    children: "list[subprocess.Popen]" = []
    waits = subprocess.Popen.communicate

    def communicate(self, *args, **kwargs):
        children.append(self)
        with contextlib.suppress(subprocess.TimeoutExpired):
            waits(self, timeout=0.01)
        self._sigint_wait_secs = 0  # as the real one leaves it: leaving the block waits no more
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    return children


def test_an_interrupted_command_with_end_all_leaves_nothing(started, interrupted):
    """Its own group does not get the terminal's Ctrl+C, so the call has to end it."""
    with pytest.raises(KeyboardInterrupt):
        runner_bed.RealShell(sudo=()).run(["bash", "-c", _STUBBORN.format(started)], end_all=True)
    assert _ended(int(started.read_text()))
    assert interrupted[0].returncode == -signal.SIGKILL, "and the command itself is collected"


def _undrained(proc: "subprocess.Popen") -> None:
    proc.kill()
    proc.wait()
    raise UndrainedError(proc.pid, [7])


def test_a_group_that_does_not_end_is_a_bed_error(monkeypatch):
    monkeypatch.setattr(runner_bed, "drain_after_kill", _undrained)
    with pytest.raises(BedError, match="still has members"):
        runner_bed.RealShell(sudo=()).run(["sleep", "30"], timeout_s=0.2, end_all=True)


def test_an_interrupt_stays_one_when_the_group_does_not_end(started, interrupted, monkeypatch):
    """A :class:`BedError` would make the caller go on and build."""
    monkeypatch.setattr(runner_bed, "drain_after_kill", _undrained)
    with pytest.raises(KeyboardInterrupt):
        runner_bed.RealShell(sudo=()).run(["bash", "-c", _STUBBORN.format(started)], end_all=True)


def test_the_streamed_status_is_the_commands_own(tmp_path):
    shell = runner_bed.RealShell(sudo=())
    log = tmp_path / "lane.txt"
    for status in (0, 1, 7, 255):
        assert shell.stream(["sh", "-c", f"exit {status}"], log=log) == status, status
        assert shell.stream(["sh", "-c", f"exit {status}"]) == status, status


def test_a_command_ended_by_a_signal_answers_128_plus_the_signal(tmp_path):
    shell = runner_bed.RealShell(sudo=())
    kill = ["sh", "-c", "kill -TERM $$"]
    expected = 128 + signal.SIGTERM
    assert shell.stream(kill, log=tmp_path / "lane.txt") == expected
    assert shell.stream(kill) == expected


def test_the_streamed_output_is_kept_in_the_log_and_shown_on_the_screen(tmp_path, monkeypatch):
    screen = io.TextIOWrapper(io.BytesIO(), write_through=True)
    monkeypatch.setattr(sys, "stdout", screen)
    log = tmp_path / "reports" / "bed" / "lane.txt"
    shell = runner_bed.RealShell(sudo=())
    status = shell.stream(["sh", "-c", "echo out-line; echo err-line >&2; exit 7"], log=log)
    assert status == 7
    kept = log.read_text()
    assert "out-line" in kept
    assert "err-line" in kept
    shown = screen.buffer.getvalue().decode()  # type: ignore[attr-defined]
    assert shown == kept


GUESTS = needed_labs("GUESTS_LABS")


@pytest.mark.parametrize(
    ("lane", "view", "needs"),
    [
        ("conformance-bed-unix", "unix", ["unix"]),
        ("conformance-bed-guests", "unix,busybox,embedded,chaos", GUESTS),
        ("coverage-bed-guests", "chaos,embedded,busybox,unix,kmodcov", GUESTS),
        ("stability-unix", "unix,busybox", needed_labs("STABILITY_UNIX_LABS")),
        ("stability-embedded", "embedded", needed_labs("STABILITY_EMBEDDED_LABS")),
        ("chaos", "unix,busybox,chaos", needed_labs("CHAOS_LABS")),
    ],
)  # fmt: skip
def test_a_real_make_of_a_lane_through_the_runners_wrapper_keeps_the_view_and_the_labs(
    lane, view, needs
):
    """What the wrapped command's ``env`` hands ``make`` still names the view, and the lane's own
    lease line asks for each of its labs: proved by ``make -n`` under that ``env``."""
    wrapped = runner_bed.isolated_command(
        ["make", "-n", lane], user="u", path=os.environ["PATH"], home="/tmp", init="/x"
    )
    inner = wrapped[wrapped.index("env") :]
    done = subprocess.run(
        inner,
        env={**os.environ, "BED_LABS": view},
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    [acquire] = [
        ln for ln in done.stdout.splitlines() if "bed_lease.py" in ln and " acquire " in ln
    ]
    assert f"--labs='{view}'" in acquire, acquire
    assert re.findall(r"--needs-lab (\S+)", acquire) == needs, acquire


def test_a_lane_loses_the_knobs_the_gate_strips_and_keeps_the_bed_view():
    """One list: ``gate_tip.LANE_KNOBS``. The wrapped command's own ``env`` drops each of them
    and leaves ``BED_LABS`` (a runner's lane runs on a view); proved by running that ``env``."""
    from scripts import gate_tip

    wrapped = runner_bed.isolated_command(
        ["sh", "-c", "echo [$PYTEST_ADDOPTS][$MAKEFLAGS][$BASE][$CONFORMANCE_CELLS][$BED_LABS]"],
        user="u",
        path="/usr/bin:/bin",
        home="/tmp",
        init="/x",
    )
    inner = wrapped[wrapped.index("env") :]
    dropped = [inner[i + 1] for i, word in enumerate(inner) if word == "-u"]
    assert dropped == list(gate_tip.LANE_KNOBS)
    environ = {
        "PATH": "/usr/bin:/bin",
        "PYTEST_ADDOPTS": "-k nothing",
        "MAKEFLAGS": "-j9",
        "BASE": "x",
        "CONFORMANCE_CELLS": "3",
        "BED_LABS": "unix",
    }
    done = subprocess.run(inner, env=environ, capture_output=True, text=True, check=False)
    assert done.stdout.strip() == "[][][][][unix]", done.stderr
    assert "PYTEST_ADDOPTS" in gate_tip.LANE_KNOBS
    assert "BED_LABS" not in gate_tip.LANE_KNOBS
    assert set(gate_tip.LANE_KNOBS) < set(gate_tip._STRIPPED)


# --- the labs a job names ------------------------------------------------------------------


def test_the_view_is_bed_labs_and_unix_when_it_is_not_set():
    assert runner_bed.view_labs({}) == ["unix"]
    assert runner_bed.view_labs({"BED_LABS": ""}) == ["unix"]
    assert runner_bed.view_labs({"BED_LABS": "chaos,busybox"}) == ["chaos", "busybox"]


def test_a_lab_the_file_does_not_declare_is_refused_naming_it():
    with pytest.raises(BedError, match="nope"):
        runner_bed.view_labs({"BED_LABS": "unix,nope"})


def test_the_targets_are_the_dockerfiles_stages_after_base():
    text = (CHECKOUT_ROOT / "scripts/bed/image/Dockerfile").read_text()
    stages = re.findall(r"(?m)^FROM \S+ AS (\w+)$", text)
    assert stages == ["base", *(target.name for target in runner_bed.TARGETS)]
    command = runner_bed.build_command(runner_bed.TARGETS[1])
    assert command[4:8] == ["--target", "busybox", "--tag", "otto-bed:runner-busybox"]


def test_only_the_zephyr_image_is_built_from_the_firmware_directory_and_has_its_own_tag(tmp_path):
    chaos, zephyr = (
        next(t for t in runner_bed.TARGETS if t.name == n) for n in ("chaos", "zephyr")
    )
    assert (chaos.firmware, zephyr.firmware) == (False, True)
    assert runner_bed.image_tag(chaos) != runner_bed.image_tag(zephyr)
    command = runner_bed.build_command(zephyr, tmp_path)
    assert command[command.index("--build-context") + 1] == f"firmware={tmp_path}"
    assert command[command.index("--target") + 1] == "zephyr"
    assert "--build-context" not in runner_bed.build_command(chaos)
    with pytest.raises(BedError, match="zephyr image is built from the firmware directory"):
        runner_bed.build_command(zephyr)
    with pytest.raises(BedError, match="chaos image is built without the firmware directory"):
        runner_bed.build_command(chaos, tmp_path)


def test_a_label_of_the_image_is_one_option_of_the_build_and_none_is_none(tmp_path):
    host = runner_bed.TARGETS[0]
    plain = runner_bed.build_command(host)
    assert "--label" not in plain
    labeled = runner_bed.build_command(host, labels={"sh.otto.bed.key": "host-abc", "b": "c d"})
    pairs = [labeled[i + 1] for i, word in enumerate(labeled) if word == "--label"]
    assert pairs == ["sh.otto.bed.key=host-abc", "b=c d"]
    assert [w for w in labeled if w not in ("--label", *pairs)] == plain


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        ("unix", {"test1": "host", "test2": "host", "test3": "host"}),
        ("busybox", {"test1": "busybox"}),
        ("chaos", {"test4": "chaos"}),
        ("embedded", {"test4": "zephyr"}),
        (
            "unix,busybox,embedded,chaos",
            {"test1": "busybox", "test2": "host", "test3": "host", "test4": "zephyr"},
        ),
        ("modules", {"test1": "modules", "test2": "modules"}),
        ("busybox,modules", {"test1": "modules", "test2": "modules"}),
        ("kmodcov", {"test1": "kmodcov"}),
        ("unix,kmodcov", {"test1": "kmodcov", "test2": "host", "test3": "host"}),
        (
            "unix,busybox,embedded,chaos,modules",
            {"test1": "modules", "test2": "modules", "test3": "host", "test4": "zephyr"},
        ),
    ],
)
def test_each_host_is_made_from_the_target_its_roles_and_guest_scripts_fit(view, expected):
    bed = runner_bed.bed_view(runner_bed.view_labs({"BED_LABS": view}))
    chosen = runner_bed.hosts_of(TABLE, bed.hosts)
    found = {
        key: runner_bed.target_of(key, row, bed.scripts().get(key, [])).name
        for key, row in chosen.items()
    }
    assert found == expected


def test_the_downloads_a_runner_lane_takes_are_the_ones_its_view_needs():
    from scripts.bed import hosted

    for key, lane in hosted.RUNNER_LANES.items():
        if lane.judges:
            continue
        scripts = runner_bed.bed_view(lane.labs.split(",")).scripts()
        assert lane.firmware is runner_bed.holds_zephyr(scripts), key
        # A lane of one old kernel takes that kernel's files, which its own job downloads.
        seeded = bool(runner_bed.seeded_hosts(scripts))
        assert lane.guest_files is (seeded or bool(lane.kmodcov_kernel)), key
        assert lane.guests is bool(scripts), key


def test_a_combination_no_target_serves_is_refused_naming_the_host():
    table = TABLE["host"]
    with pytest.raises(BedError, match=r"test1.*roles docker mysql console_server.*zephyr"):
        runner_bed.target_of("test1", table["test1"], ["zephyr"])
    with pytest.raises(BedError, match=r"test4.*roles \(none\).*busybox"):
        runner_bed.target_of("test4", table["test4"], ["busybox"])
    with pytest.raises(BedError, match="test2"):
        runner_bed.target_of("test2", table["test2"], ["chaos"])


@pytest.mark.parametrize(
    "view", ["unix", "busybox", "chaos", "embedded", "unix,busybox,embedded,chaos"]
)
def test_a_view_that_does_not_name_the_modules_chooses_no_module_target(view):
    """The module guests change no host of a bed that does not name them: the targets it builds
    and runs from are the ones it had before they existed."""
    bed = runner_bed.bed_view(runner_bed.view_labs({"BED_LABS": view}))
    chosen = runner_bed.hosts_of(TABLE, bed.hosts)
    found = {
        runner_bed.target_of(key, row, bed.scripts().get(key, [])).name
        for key, row in chosen.items()
    }
    assert "modules" not in found
    assert not [s for names in bed.scripts().values() for s in names if s == "ubuntu_modules"]


def test_the_module_target_serves_busybox_beside_the_module_guest_and_nothing_of_test4():
    modules = next(t for t in runner_bed.TARGETS if t.name == "modules")
    assert (modules.roles, modules.scripts) == (True, {"busybox", "ubuntu_modules"})
    row = TABLE["host"]["test1"]
    assert runner_bed.target_of("test1", row, ["busybox", "ubuntu_modules"]) is modules
    assert runner_bed.target_of("test1", row, ["busybox"]).name == "busybox"
    with pytest.raises(BedError, match="test4"):
        runner_bed.target_of("test4", TABLE["host"]["test4"], ["ubuntu_modules"])


def test_the_choice_reads_roles_and_scripts_and_no_host_name():
    row = {"roles": [], "name": "test1"}
    assert runner_bed.target_of("test1", row, ["chaos"]).name == "chaos"
    assert runner_bed.target_of("test1", row, ["zephyr", "chaos"]).name == "zephyr"
    row = {"roles": ["docker"], "name": "zephyr"}
    assert runner_bed.target_of("zephyr", row, []).name == "host"


def test_the_full_view_builds_each_target_once_and_starts_each_host_from_its_own(
    monkeypatch, tmp_path
):
    _view(monkeypatch, "unix,busybox,embedded,chaos")
    rec = _happy([*HOSTS, "zephyr"])
    runner_bed.up(
        rec,
        firmware=_firmware(tmp_path),
        timeout_s=5,
        poll_s=0.01,
        guest_files=GUEST_FILES,
    )
    builds = [c for c in rec.calls if c[:2] == ["docker", "build"]]
    assert [c[c.index("--target") + 1] for c in builds] == ["host", "busybox", "zephyr"]
    [zephyr_build] = [c for c in builds if c[c.index("--target") + 1] == "zephyr"]
    assert zephyr_build[zephyr_build.index("--build-context") + 1] == (
        f"firmware={(tmp_path / 'firmware').resolve()}"
    )
    assert [c for c in builds if "--build-context" in c] == [zephyr_build]
    assert [_named(c) for c in _runs(rec)] == ["test1", "test2", "test3", "zephyr"]
    assert [c[-1] for c in _runs(rec)] == [
        "otto-bed:runner-busybox",
        "otto-bed:runner-host",
        "otto-bed:runner-host",
        "otto-bed:runner-zephyr",
    ]
    last_build = max(i for i, c in enumerate(rec.calls) if c[:2] == ["docker", "build"])
    assert last_build < min(i for i, c in enumerate(rec.calls) if c[:3] == ["docker", "run", "-d"])


def test_unix_alone_is_the_beds_old_containers_and_image_steps(monkeypatch, tmp_path):
    _view(monkeypatch, "unix")
    rec = _happy()
    runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    assert [_named(c) for c in _runs(rec)] == ["test1", "test2", "test3"]
    assert rec.lines()[0].endswith("--target host --tag otto-bed:runner-host .")
    for key in HOSTS:
        assert (tmp_path / "run" / key).read_text() == f"{key}\naccel=kvm\n"
    assert not [c for c in rec.calls if "python3" in c or "grep" in c], "no guest is asked for"


def test_busybox_alone_brings_up_test1_and_its_guests_with_the_guests_image(monkeypatch, tmp_path):
    _view(monkeypatch, "busybox")
    rec = _happy(["test1"])
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    assert [_named(c) for c in _runs(rec)] == ["test1"]
    builds = [line for line in rec.lines() if line.startswith("docker build")]
    assert len(builds) == 1
    assert builds[0].endswith("--target busybox --tag otto-bed:runner-busybox .")
    assert (tmp_path / "run" / "test1").read_text() == "test1 busybox\naccel=kvm\n"
    asked = [
        c
        for c in rec.calls
        if c[:3] == ["docker", "exec", "test1"] and "python3" in c and not _is_serial_probe(c)
    ]
    assert sorted(c[-2] for c in asked) == sorted(g["ip"] for g in _guest_entries("busybox"))
    assert {c[-1] for c in asked} == {"23"}
    assert rec.lines()[-1].endswith("scripts/lab_health.py --labs busybox")


def test_chaos_alone_brings_up_test4_by_its_machine_name_and_asks_cloud_init(monkeypatch, tmp_path):
    _view(monkeypatch, "chaos")
    rec = _happy(["zephyr"])
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    [run] = _runs(rec)
    assert _named(run) == "zephyr"
    assert run[run.index("--hostname") + 1] == "zephyr"
    assert (
        "name=otto-bed-mgmt,ip=10.10.200.14,driver-opt=com.docker.network.endpoint.ifname=eth1"
        in run
    )
    assert (tmp_path / "run" / "test4").read_text() == "test4 chaos\naccel=kvm\n"
    assert not [c for c in run if "firmware" in c], "no Zephyr guest, no firmware"
    assert run[-1] == "otto-bed:runner-chaos", "the image with no Zephyr qemu has a tag of its own"
    [build] = [c for c in rec.calls if c[:2] == ["docker", "build"]]
    assert build[build.index("--target") + 1] == "chaos"
    assert "--build-context" not in build
    [grep] = [c for c in rec.calls if c[:5] == ["docker", "exec", "zephyr", "grep", "-q"]]
    assert grep[-1] == "/home/vagrant/chaos-guest/console.log"
    assert "finished at" in grep[-2]
    assert not [c for c in rec.calls if "python3" in c]


def _the_mounts(run: "list[str]") -> "list[str]":
    """The ``-v`` volumes of a ``docker run``, as written."""
    return [run[i + 1] for i, word in enumerate(run) if word == "-v"]


def test_the_guest_files_are_verified_first_and_mounted_read_only_where_the_scripts_look(
    monkeypatch, tmp_path
):
    _view(monkeypatch, "unix,busybox,embedded,chaos")
    files = tmp_path / "files"
    files.mkdir()
    rec = _happy([*HOSTS, "zephyr"])
    runner_bed.up(rec, firmware=_firmware(tmp_path), guest_files=files, timeout_s=5, poll_s=0.01)
    assert [files] == VERIFIED
    where = runner_bed.guest_files_mount()
    assert where == hosts.read_hosts()["bed"]["guest_files_dir"]
    mount = f"{files.resolve()}:{where}:ro"
    assert [mount in _the_mounts(c) for c in _runs(rec)] == [True, False, False, True]


def test_a_host_that_runs_no_downloading_guest_script_gets_no_guest_files(monkeypatch, tmp_path):
    _view(monkeypatch, "embedded,busybox")
    rec = _happy(["test1", "zephyr"])
    runner_bed.up(
        rec,
        firmware=_firmware(tmp_path),
        guest_files=GUEST_FILES,
        timeout_s=5,
        poll_s=0.01,
    )
    where = f"{runner_bed.guest_files_mount()}:ro"
    mounted = {_named(c): any(m.endswith(where) for m in _the_mounts(c)) for c in _runs(rec)}
    assert mounted == {"test1": True, "zephyr": False}, "test4 runs only the Zephyr guests here"


@pytest.mark.parametrize("view", ["busybox", "chaos", "unix,busybox,embedded,chaos"])
def test_a_view_with_downloading_guests_needs_the_guest_files_and_nothing_starts_without_them(
    monkeypatch, tmp_path, view
):
    _view(monkeypatch, view)
    rec = _happy([*HOSTS, "zephyr"])
    firmware = _firmware(tmp_path) if "embedded" in view else None
    with pytest.raises(BedError, match="--guest-files"):
        runner_bed.up(rec, firmware=firmware, timeout_s=5, poll_s=0.01)
    assert rec.calls == [] or all(c[0] == "bash" for c in rec.calls), "nothing started"
    assert VERIFIED == []


@pytest.mark.parametrize("view", ["unix", "embedded"])
def test_a_view_without_a_downloading_guest_refuses_the_guest_files(monkeypatch, tmp_path, view):
    _view(monkeypatch, view)
    rec = _happy(["zephyr"])
    with pytest.raises(BedError, match="no guest that needs it"):
        runner_bed.up(
            rec,
            firmware=_firmware(tmp_path) if view == "embedded" else None,
            guest_files=GUEST_FILES,
            timeout_s=5,
            poll_s=0.01,
        )
    assert VERIFIED == []


def test_a_guest_files_directory_that_does_not_verify_ends_up_before_any_container(
    monkeypatch, tmp_path
):
    _view(monkeypatch, "chaos")
    rec = _happy(["zephyr"])

    def refuse(directory: Path) -> None:
        raise BedError(f"{directory} lacks the cloud image")

    monkeypatch.setattr(guest_files, "verify", refuse)
    with pytest.raises(BedError, match="lacks the cloud image"):
        runner_bed.up(rec, guest_files=GUEST_FILES, timeout_s=5, poll_s=0.01)
    assert rec.calls == []


def _firmware(tmp_path: Path) -> Path:
    directory = tmp_path / "firmware"
    directory.mkdir()
    return directory


def test_the_full_view_brings_up_all_four_hosts_zephyr_at_its_address(monkeypatch, tmp_path):
    _view(monkeypatch, "unix,busybox,embedded,chaos")
    firmware = _firmware(tmp_path)
    rec = _happy([*HOSTS, "zephyr"])
    runner_bed.up(rec, firmware=firmware, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    assert [_named(c) for c in _runs(rec)] == ["test1", "test2", "test3", "zephyr"]
    zephyr = _runs(rec)[3]
    assert "ip=10.10.200.14" in " ".join(zephyr)
    assert [(tmp_path / "run" / k).read_text() for k in ("test1", "test2", "test3", "test4")] == [
        "test1 busybox\naccel=kvm\n",
        "test2\naccel=kvm\n",
        "test3\naccel=kvm\n",
        "test4 zephyr chaos\naccel=kvm\n",
    ]
    mount = f"{firmware.resolve()}:/home/vagrant/firmware:ro"
    assert [mount in c for c in _runs(rec)] == [False, False, False, True]
    assert rec.lines()[-1].endswith("scripts/lab_health.py --labs unix,busybox,embedded,chaos")


def test_the_firmware_is_verified_by_the_recipes_own_verb_before_anything_starts(
    monkeypatch, tmp_path
):
    _view(monkeypatch, "embedded")
    firmware = _firmware(tmp_path)
    rec = _happy(["zephyr"])
    runner_bed.up(rec, firmware=firmware, timeout_s=5, poll_s=0.01)
    assert rec.calls[0] == [
        "bash", "scripts/bed/guests/zephyr_build.sh", "verify", "--out", str(firmware.resolve()),
    ]  # fmt: skip
    assert rec.lines()[1].startswith("docker build")


def test_a_firmware_directory_that_does_not_verify_ends_up_before_any_container(
    monkeypatch, tmp_path
):
    """The verb names the file (missing, cut short, misnamed or another build's); `up` stops."""
    _view(monkeypatch, "embedded")
    rec = _happy(["zephyr"])
    rec.rules.insert(0, (lambda c: "verify" in c, _done("v3_7_lfs.elf is missing", 1)))
    with pytest.raises(BedError):
        runner_bed.up(rec, firmware=_firmware(tmp_path), timeout_s=5, poll_s=0.01)
    assert [c[0] for c in rec.calls] == ["bash"], "nothing but the check ran"


def test_a_view_with_zephyr_guests_needs_firmware_and_one_without_takes_none(monkeypatch, tmp_path):
    _view(monkeypatch, "embedded")
    rec = _happy(["zephyr"])
    with pytest.raises(BedError, match="--firmware"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    _view(monkeypatch, "unix")
    with pytest.raises(BedError, match="no Zephyr guest"):
        runner_bed.up(rec, firmware=_firmware(tmp_path), timeout_s=5, poll_s=0.01)
    assert rec.calls == []


def test_the_guests_are_waited_for_after_the_roles_and_before_the_health_check(monkeypatch):
    _view(monkeypatch, "busybox")
    rec = _happy(["test1"])
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    lines = rec.lines()
    roles = max(i for i, line in enumerate(lines) if runner_bed.ROLES_UNIT in line)
    first_guest = min(i for i, line in enumerate(lines) if "docker exec test1 timeout" in line)
    health = next(i for i, line in enumerate(lines) if "lab_health" in line)
    assert roles < first_guest < health


def test_a_guest_that_has_not_a_prompt_yet_is_asked_again_until_it_has(monkeypatch):
    _view(monkeypatch, "busybox")
    rec = _happy(["test1"])
    asked = {"n": 0}

    def not_yet(command: "list[str]") -> bool:
        if "python3" not in command or "-c" not in command:
            return False
        asked["n"] += 1
        return asked["n"] <= 7

    rec.rules.insert(0, (not_yet, _done("NOOUT\n")))
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    assert asked["n"] > 7, "the five guests were asked again until each answered"
    assert [c for c in rec.calls if "lab_health" in " ".join(c)], "and then the health check ran"


def test_the_arm_guests_are_dialled_on_their_hops_loopback_at_their_console_port(monkeypatch):
    _view(monkeypatch, "embedded")
    rec = _happy(["zephyr"])
    runner_bed.up(rec, firmware=Path("/fw"), timeout_s=5, poll_s=0.01)
    asked = [
        (c[-2], c[-1])
        for c in rec.calls
        if c[:3] == ["docker", "exec", "zephyr"] and "python3" in c
    ]
    consoles = [h for h in _guest_entries("embedded") if h.get("console_options")]
    assert len(consoles) == 3
    for entry in consoles:
        assert ("127.0.0.1", str(entry["console_options"]["port"])) in asked
    others = [h for h in _guest_entries("embedded") if not h.get("console_options")]
    for entry in others:
        assert (entry["ip"], "23") in asked


def test_each_declared_snmp_agent_is_asked_sysuptime_until_it_answers(monkeypatch):
    _view(monkeypatch, "embedded")
    agents = [h["snmp"]["port"] for h in _guest_entries("embedded") if "snmp" in h]
    assert len(agents) == 3, "premise: the 2.7 guest has none"
    seen: "list[int]" = []

    async def lossy(address, port, community, version, oids, **_):
        seen.append(port)
        first = seen.count(port) == 1
        SNMP_ASKED.append((port, list(oids)))
        return SnmpGet(outcome="silence") if first else SnmpGet("answered", {oids[0]: 7})

    monkeypatch.setattr(snmp_check, "snmp_get", lossy)
    rec = _happy(["zephyr"])
    runner_bed.up(rec, firmware=Path("/fw"), timeout_s=5, poll_s=0.01)
    assert sorted(set(seen)) == sorted(agents)
    assert all(seen.count(port) == 2 for port in agents), "the first packet was lost; asked again"
    assert {tuple(oids) for _, oids in SNMP_ASKED} == {("1.3.6.1.2.1.1.3.0",)}


def test_a_guest_that_is_not_ready_ends_up_naming_it_with_its_units_journal(monkeypatch):
    _view(monkeypatch, "busybox")
    rec = _happy(["test1"])
    rec.rules.insert(
        0, (lambda c: runner_bed._UNIT_TAILS in c, _done("busybox-qemu-1211: no network\n"))
    )
    rec.rules.insert(0, (lambda c: "python3" in c and c[-2] == "198.51.100.5", _done("NOOUT\n")))
    with pytest.raises(BedError) as raised:
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=0.05, guest_files=GUEST_FILES)
    text = str(raised.value)
    [slow] = [g for g in _guest_entries("busybox") if g["ip"] == "198.51.100.5"]
    assert slow["element"] in text
    assert "busybox-qemu-1211: no network" in text
    assert text.count("no network") == 1, "one journal for a kind of guest, however many are late"
    assert [
        g["element"] for g in _guest_entries("busybox") if g != slow and g["element"] in text
    ] == []
    assert not [line for line in rec.lines() if "lab_health" in line]


def test_a_reboot_guest_that_has_not_finished_cloud_init_ends_up_naming_it(monkeypatch):
    _view(monkeypatch, "chaos")
    rec = _happy(["zephyr"])
    rec.rules.insert(0, (lambda c: "grep" in c, _done("", 1)))
    rec.rules.insert(0, (lambda c: runner_bed._UNIT_TAILS in c, _done("chaos: qemu died\n")))
    with pytest.raises(BedError, match=r"ubu2404 \(in test4\)[\s\S]*chaos: qemu died"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=0.05, guest_files=GUEST_FILES)
    assert any(c[-1] == "chaos-qemu-*.service" for c in rec.calls)
    assert any(runner_bed._CONSOLE_TAILS in c and c[-1].endswith("console.log") for c in rec.calls)


# --- the module guests: one in test1 and one in test2 --------------------------------------

MODULE_GUESTS = [g for g in UBUNTU_GUESTS.values() if g.launcher]
MODULE_HOMES = {g.hop: g.home for g in MODULE_GUESTS}


def test_modules_alone_brings_up_test1_and_test2_each_with_its_own_guest(monkeypatch, tmp_path):
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    assert [_named(c) for c in _runs(rec)] == ["test1", "test2"]
    builds = [c for c in rec.calls if c[:2] == ["docker", "build"]]
    assert [c[c.index("--target") + 1] for c in builds] == ["modules"]
    assert [c[-1] for c in _runs(rec)] == ["otto-bed:runner-modules"] * 2
    assert (tmp_path / "run" / "test1").read_text() == "test1 ubuntu_modules\naccel=kvm\n"
    assert (tmp_path / "run" / "test2").read_text() == "test2 ubuntu_modules\naccel=kvm\n"
    where = f"{runner_bed.guest_files_mount()}:ro"
    assert all(any(m.endswith(where) for m in _the_mounts(c)) for c in _runs(rec))
    asked = [c for c in rec.calls if c[3:6] == ["grep", "-q", runner_bed.CLOUD_INIT_DONE]]
    assert {(c[2], c[-1]) for c in asked} == {
        ("test1", "/home/vagrant/bed-guest-ubumod1/console.log"),
        ("test2", "/home/vagrant/bed-guest-ubumod2/console.log"),
    }, "each hop is asked for its own guest's console"
    assert rec.lines()[-1].endswith("scripts/lab_health.py --labs modules")


def test_busybox_and_modules_give_test1_both_guest_scripts_in_the_order_of_the_table(
    monkeypatch, tmp_path
):
    _view(monkeypatch, "busybox,modules")
    rec = _happy(["test1", "test2"])
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    assert (tmp_path / "run" / "test1").read_text() == "test1 busybox ubuntu_modules\naccel=kvm\n"
    assert (tmp_path / "run" / "test2").read_text() == "test2 ubuntu_modules\naccel=kvm\n"
    builds = [c for c in rec.calls if c[:2] == ["docker", "build"]]
    assert [c[c.index("--target") + 1] for c in builds] == ["modules"]


def test_a_view_of_the_modules_needs_the_guest_files(monkeypatch):
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    with pytest.raises(BedError, match="--guest-files"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    assert rec.calls == [] or all(c[0] == "bash" for c in rec.calls), "nothing started"


def _guest_state(rec: Recorder, element: str, text: str) -> None:
    """Make ``systemctl show`` of guest *element*'s unit answer *text* (lines split by ``;``)."""
    unit = UBUNTU_GUESTS[element].unit
    rec.rules.insert(
        0,
        (
            lambda c: "ActiveState" in c and c[-1] == unit,
            _done(text.replace(";", "\n") + "\n"),
        ),
    )


def test_a_guest_whose_unit_failed_ends_the_wait_at_once_with_its_console(monkeypatch):
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    _guest_state(rec, "ubumod2", "ActiveState=failed")
    rec.rules.insert(0, (lambda c: runner_bed._CONSOLE_TAILS in c, _done("== console.log\nboom\n")))
    with pytest.raises(BedError) as raised:
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=60, guest_files=GUEST_FILES)
    text = str(raised.value)
    assert "ubumod2 (in test2) failed: bed-guest-ubumod2.service is failed" in text
    assert "boom" in text, "its console is printed"
    assert "ubumod1" not in text
    assert "passed" not in text, "not a time-out"
    assert not [line for line in rec.lines() if "lab_health" in line]


@pytest.mark.parametrize("state", ["inactive", "failed"])
def test_a_unit_that_is_inactive_is_as_failed_as_one_that_failed(monkeypatch, state):
    _view(monkeypatch, "chaos")
    rec = _happy(["zephyr"])
    _guest_state(rec, "ubu2404", f"ActiveState={state}")
    with pytest.raises(BedError, match=rf"ubu2404 \(in test4\) failed: .* is {state}"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=60, guest_files=GUEST_FILES)


def test_a_unit_systemd_restarted_is_a_failure_though_the_guest_looks_ready(monkeypatch):
    """A restarted guest has a new console and finishes cloud-init again, and answers as a healthy
    one though what it held is gone: the restart count is what shows it."""
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    _guest_state(rec, "ubumod1", "ActiveState=active;NRestarts=1")
    with pytest.raises(BedError, match=r"ubumod1 \(in test1\) failed: .* restarted by systemd 1 "):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=60, guest_files=GUEST_FILES)


def test_a_kernel_panic_on_the_console_is_a_failure_at_once(monkeypatch):
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    panic = "Kernel panic - not syncing: Fatal exception"
    rec.rules.insert(
        0,
        (
            lambda c: c[3:6] == ["grep", "-m", "1"] and c[2] == "test1",
            _done(panic + "\n"),
        ),
    )
    with pytest.raises(
        BedError, match=r"ubumod1 \(in test1\) failed: its console says: Kernel panic"
    ):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=60, guest_files=GUEST_FILES)


def test_every_guest_is_watched_until_the_last_is_ready_those_that_were_ready_included(monkeypatch):
    """ubumod1 finishes cloud-init in the first round; ubumod2 is late; ubumod1 then panics."""
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    rounds = {"test1": 0}

    def panics_second_round(command: "list[str]") -> bool:
        if command[3:6] != ["grep", "-m", "1"] or command[2] != "test1":
            return False
        rounds["test1"] += 1
        return rounds["test1"] >= 2

    rec.rules.insert(0, (panics_second_round, _done("Kernel panic - not syncing\n")))
    rec.rules.insert(
        0, (lambda c: c[2:4] == ["test2", "grep"] and "-q" in c, _done("", 1))
    )  # ubumod2 never finishes
    with pytest.raises(BedError, match=r"ubumod1 \(in test1\) failed: its console says: Kernel"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=60, guest_files=GUEST_FILES)
    ready_asks = [c for c in rec.calls if c[2:4] == ["test1", "grep"] and "-q" in c]
    assert len(ready_asks) == 1, "ubumod1 was ready in the first round and was asked no more"


def test_once_every_guest_is_ready_the_wait_ends_and_asks_no_more(monkeypatch):
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=60, guest_files=GUEST_FILES)
    shows = [c for c in rec.calls if "NRestarts" in c]
    # One round: each guest is asked for its readiness and then swept for failure.
    assert sorted(c[2] for c in shows) == ["test1", "test1", "test2", "test2"]
    # The order matters: the sweep for failure comes after the LAST cloud-init probe.
    asked = [c for c in rec.calls if c[3:5] == ["grep", "-q"]]
    swept = [c for c in rec.calls if c[3:6] == ["grep", "-m", "1"]]
    assert len(asked) == len(swept) == 2
    assert max(rec.calls.index(c) for c in asked) < min(rec.calls.index(c) for c in swept)


@dataclass
class ConsoleRecorder(Recorder):
    """A recorder whose ``grep`` in the host ``test1`` is the real one, run on the files of
    *files*, which stand for the guest's home (*home*) there."""

    home: str = ""
    files: "Path | None" = None

    def run(self, argv: Sequence[str], **kwargs):  # type: ignore[override]
        command = list(argv)
        if self.files is None or command[2:4] != ["test1", "grep"]:
            return super().run(argv, **kwargs)
        self.calls.append(command)
        self.limits.append(kwargs.get("timeout_s"))
        mapped = [
            str(self.files / Path(a).name) if a.startswith(self.home) else a for a in command[4:]
        ]
        done = subprocess.run(["grep", *mapped], capture_output=True, text=True, check=False)
        return _done(done.stdout, done.returncode)


def test_a_finished_boot_and_a_panic_in_the_old_log_are_neither_ready_nor_failed(
    monkeypatch, tmp_path
):
    """The launcher moves the log of the boot that ended to console.log.1 and starts a new one: the
    bed reads this boot's file only, so the old lines count for nothing."""
    _view(monkeypatch, "modules")
    guest = UBUNTU_GUESTS["ubumod1"]
    here = tmp_path / "console"
    here.mkdir()
    (here / "console.log.1").write_text(
        "Cloud-init v. 24.1 finished at Tue, 29 Dec 2026 10:00:00 +0000\n"
        "Kernel panic - not syncing\n"
    )
    (here / "console.log").write_text("[    0.000000] Linux version 6.8.0-147-generic\n")
    rec = ConsoleRecorder(rules=_happy(["test1", "test2"]).rules, home=guest.home, files=here)
    with pytest.raises(
        BedError, match=r"these guests were not ready: ubumod1 \(in test1\)"
    ) as raised:
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=0.05, guest_files=GUEST_FILES)
    assert " failed: " not in str(raised.value)
    seen = {c[-1] for c in rec.calls if c[2:4] == ["test1", "grep"]}
    assert seen == {f"{guest.home}/console.log"}, "the file of an earlier boot is never read"
    (here / "console.log").write_text("Cloud-init v. 24.1 finished at Tue, 29 Dec 2026\n")
    runner_bed.wait_for_guests(
        rec, TABLE, runner_bed.bed_view(["modules"]).guests, timeout_s=5, poll_s=0.01
    )


def test_a_cloud_image_guest_that_is_no_row_of_the_table_is_refused_by_name(monkeypatch):
    entry = {"element": "ubuntu99", "ip": "203.0.113.99"}
    guest = runner_bed.ViewGuest("ubuntu_modules", "test1", entry)
    with pytest.raises(BedError, match=r"ubuntu99.*no row of GUESTS"):
        runner_bed.guest_ready(Recorder(), TABLE, guest)


def test_diagnostics_saves_every_console_file_of_each_cloud_image_guest(monkeypatch, tmp_path):
    _view(monkeypatch, "modules")
    rec = Recorder()
    runner_bed.diagnostics(rec, tmp_path)
    for guest in MODULE_GUESTS:
        saved = (tmp_path / guest.hop / f"guest-console-{guest.element}.txt").read_text()
        assert f"{guest.home}/console.log" in saved
        assert runner_bed._CONSOLE_TAILS in saved
    # The reboot guest's host is the Zephyr container, and it is not in this view.
    assert not list((tmp_path / "zephyr").glob("guest-console-*"))


def test_the_console_command_reads_the_rotated_files_and_the_current_one_by_one_spelling():
    guest = UBUNTU_GUESTS["ubumod1"]
    assert runner_bed._console_command("test1", guest, 7) == [
        "docker",
        "exec",
        "test1",
        "sh",
        "-c",
        runner_bed._CONSOLE_TAILS,
        "sh",
        "7",
        f"{guest.home}/console.log",
    ]
    assert '"$log".* "$log"' in runner_bed._CONSOLE_TAILS


def test_diagnostics_adds_the_guest_units_journal_of_the_hosts_that_run_guests(
    monkeypatch, tmp_path
):
    _view(monkeypatch, "unix,busybox,chaos")
    rec = Recorder()
    runner_bed.diagnostics(rec, tmp_path)
    assert (tmp_path / "test1" / "guest-units.txt").is_file()
    assert (tmp_path / "zephyr" / "guest-units.txt").is_file()
    assert not (tmp_path / "test2" / "guest-units.txt").exists()
    assert not (tmp_path / "test3" / "guest-units.txt").exists()
    text = (tmp_path / "zephyr" / "guest-units.txt").read_text()
    assert "busybox-qemu-*.service chaos-qemu-*.service" in text
    assert "docker exec zephyr sh -c" in text
    assert "console.log" in (tmp_path / "zephyr" / "guest-console-ubu2404.txt").read_text()
    assert not list((tmp_path / "test1").glob("guest-console-*"))


def test_the_guest_units_tails_are_taken_a_unit_at_a_time(tmp_path):
    """A talkative guest's journal must not push a failed one's last words out."""
    (tmp_path / "systemctl").write_text(
        "#!/bin/sh\necho 'busybox-qemu-1161.service loaded active running a guest'\n"
        "echo 'busybox-qemu-1211.service loaded failed failed a guest'\n"
    )
    (tmp_path / "journalctl").write_text('#!/bin/sh\necho "$*"\n')
    for stub in ("systemctl", "journalctl"):
        (tmp_path / stub).chmod(0o755)
    command = runner_bed._journal_command("test1", ["busybox-qemu-*.service"], 25)
    assert command[:3] == ["docker", "exec", "test1"]
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin"}
    said = subprocess.run(command[3:], env=env, capture_output=True, text=True, check=True).stdout
    assert said.splitlines() == [
        "== busybox-qemu-1161.service",
        "--no-pager -o cat -n 25 -u busybox-qemu-1161.service",
        "== busybox-qemu-1211.service",
        "--no-pager -o cat -n 25 -u busybox-qemu-1211.service",
    ]


def test_up_takes_the_firmware_directory_from_its_option(monkeypatch):
    seen = []
    monkeypatch.setattr(
        runner_bed,
        "up",
        lambda shell, firmware=None, images=None, guest_files=None, ready=None: seen.append(
            (firmware, images, guest_files)
        ),
    )
    assert runner_bed.main(["up", "--firmware", "build/firmware"]) == 0
    assert runner_bed.main(["up"]) == 0
    assert runner_bed.main(["up", "--images", "build/images"]) == 0
    assert runner_bed.main(["up", "--guest-files", "build/files"]) == 0
    assert seen == [
        (Path("build/firmware"), None, None),
        (None, None, None),
        (None, Path("build/images"), None),
        (None, None, Path("build/files")),
    ]


def test_a_run_file_is_the_hosts_id_and_its_guest_scripts_in_order():
    assert (
        runner_bed.run_file_text("test4", {"test4": ["zephyr", "chaos"]}) == "test4 zephyr chaos\n"
    )
    assert runner_bed.run_file_text("test2", {"test4": ["zephyr", "chaos"]}) == "test2\n"


def test_the_run_file_carries_the_accelerator_after_its_first_line():
    scripts = {"test1": ["ubuntu_modules"]}
    assert runner_bed.run_file_text("test1", scripts, "tcg") == "test1 ubuntu_modules\naccel=tcg\n"
    assert runner_bed.run_file_text("test2", scripts, "kvm") == "test2\naccel=kvm\n"
    assert runner_bed.run_file_text("test1", scripts) == "test1 ubuntu_modules\n"


@pytest.mark.parametrize(("setting", "written"), [(None, "kvm"), ("kvm", "kvm"), ("tcg", "tcg")])
def test_up_writes_the_accelerator_it_was_given_and_kvm_when_it_was_given_none(
    monkeypatch, tmp_path, setting, written
):
    if setting is not None:
        monkeypatch.setenv("BED_ACCEL", setting)
    runner_bed.up(_happy(), timeout_s=5, poll_s=0.01)
    for name in HOSTS:
        text = (tmp_path / "run" / name).read_text()
        assert text.splitlines()[1:] == [f"accel={written}"], name
        assert text.splitlines()[0].split()[0] == name


def test_an_accelerator_that_is_neither_kvm_nor_tcg_is_refused_naming_it_before_anything_runs(
    monkeypatch,
):
    monkeypatch.setenv("BED_ACCEL", "qemu")
    rec = _happy()
    with pytest.raises(BedError, match="BED_ACCEL is 'qemu'"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    assert rec.calls == []


def test_emulated_guests_get_600_s(monkeypatch):
    assert runner_bed.EMULATED_GUESTS_TIMEOUT_S == 600
    seen: "list[float]" = []
    monkeypatch.setattr(
        runner_bed,
        "wait_for_guests",
        lambda shell, table, guests, **kw: seen.append(kw["timeout_s"]),
    )
    _view(monkeypatch, "modules")
    given = {"timeout_s": 5, "poll_s": 0.01, "guest_files": GUEST_FILES}
    runner_bed.up(_happy(["test1", "test2"]), **given)
    monkeypatch.setenv("BED_ACCEL", "tcg")
    runner_bed.up(_happy(["test1", "test2"]), **given)
    runner_bed.up(_happy(["test1", "test2"]), **given, guests_timeout_s=7)
    assert seen == [runner_bed.GUESTS_TIMEOUT_S, 600, 7]


# --- the console probe, run for real against a guest -------------------------------------------


@pytest.mark.parametrize(
    ("answer", "ready"),
    [
        (b"\r\nbb login: ", True),
        # A Zephyr shell over telnet and one on a serial line show different prompts.
        (b"\r\n~$ kernel uptime\r\nUptime: 4210 ms\r\n~$ ", True),
        (b"\r\nuart:~$ kernel uptime\r\nUptime: 4210 ms\r\nuart:~$ ", True),
        (b"Booting from ROM..", False),
        (b"", False),
    ],
)
def test_a_guest_is_ready_when_the_health_checks_probe_gets_an_answer(answer, ready):
    """#1375: a console serves one client, so the probe must not hold it after it answers."""
    guest = next(g for g in runner_bed.bed_view(["busybox"]).guests if g.script == "busybox")
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(10)
        port = server.getsockname()[1]

        class OnThisMachine(Recorder):
            def run(self, argv, **_):
                script = argv[argv.index("python3") + 1 : -2]
                here = [sys.executable, "-I", *script, "127.0.0.1", str(port)]
                probe = subprocess.Popen(here, stdout=subprocess.PIPE, text=True)
                client, _addr = server.accept()
                with client:
                    client.settimeout(5)
                    client.recv(64)
                    client.sendall(answer)
                    client.shutdown(socket.SHUT_WR)
                    out = probe.communicate(timeout=10)[0]
                    assert client.recv(16) == b"", "the probe closed what it opened"
                return _done(out)

        assert runner_bed.guest_ready(OnThisMachine(), TABLE, guest) is ready


# --- what the review asked for ------------------------------------------------------------


def test_a_probe_runs_under_timeout_inside_its_container_so_it_cannot_hold_a_console(monkeypatch):
    _view(monkeypatch, "busybox")
    rec = _happy(["test1"])
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    probes = [c for c in rec.calls if "python3" in c and "-c" in c]
    assert probes
    for probe in probes:
        assert probe[:5] == ["docker", "exec", "test1", "timeout", str(runner_bed.PROBE_LIMIT_S)]
    assert runner_bed.PROBE_LIMIT_S < runner_bed.GUEST_PROBE_TIMEOUT_S


def test_the_roles_of_a_view_with_guests_get_the_longer_limit_which_exceeds_the_units_own(
    monkeypatch,
):
    unit = (CHECKOUT_ROOT / "scripts/bed/image/otto-bed.service").read_text()
    [start] = re.findall(r"TimeoutStartSec=(\d+)", unit)
    assert int(start) < runner_bed.GUEST_SETUP_TIMEOUT_S, "the unit fails first, with its journal"
    seen: "list[float]" = []
    real = runner_bed.wait_for_roles

    def watch(shell, names, **kwargs):
        seen.append(kwargs["timeout_s"])
        return real(shell, names, **kwargs)

    monkeypatch.setattr(runner_bed, "wait_for_roles", watch)
    _view(monkeypatch, "busybox")
    runner_bed.up(_happy(["test1"]), poll_s=0.01, guest_files=GUEST_FILES)
    _view(monkeypatch, "unix")
    runner_bed.up(_happy(), poll_s=0.01)
    assert seen == [runner_bed.GUEST_SETUP_TIMEOUT_S, runner_bed.ROLES_TIMEOUT_S]


def test_a_failed_roles_unit_adds_the_journal_of_that_hosts_guest_units(monkeypatch):
    _view(monkeypatch, "busybox")
    rec = _happy(["test1"])
    rec.rules.insert(0, (lambda c: "ActiveState" in c, _done("ActiveState=failed\n")))
    rec.rules.insert(
        0, (lambda c: runner_bed._UNIT_TAILS in c, _done("busybox-qemu-1161: no kernel\n"))
    )
    with pytest.raises(BedError) as raised:
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    text = str(raised.value)
    assert "test1: otto-bed.service failed" in text
    assert "busybox-qemu-1161: no kernel" in text
    assert any("busybox-qemu-*.service" in " ".join(c) for c in rec.calls)


def test_the_firmware_refusal_carries_the_name_of_the_file_to_the_user(tmp_path):
    """The real shell and the real verb, on a directory with no build: the message names it."""
    shell = runner_bed.RealShell(sudo=())
    with pytest.raises(BedError) as raised:
        runner_bed.verify_firmware(shell, tmp_path)
    assert str(tmp_path.resolve() / "x86.manifest") in str(raised.value)


def test_a_view_that_holds_guests_no_script_starts_is_refused_naming_them(monkeypatch):
    """The reboot guest's lab, in a table whose row for it is missing."""
    rows = tuple(row for row in runner_bed.guest_view.GUEST_SCRIPTS if row.lab != "chaos")
    monkeypatch.setattr(runner_bed.guest_view, "GUEST_SCRIPTS", rows)
    _view(monkeypatch, "unix,chaos")
    rec = _happy()
    with pytest.raises(BedError, match=r"no guest script serves: ubu2404-qemu"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    assert rec.calls == []


def test_the_health_row_and_the_bring_up_dial_a_console_at_the_same_place(monkeypatch):
    """One entry with a telnet port of its own: both read it through ``console_target``."""
    from scripts import lab_health
    from scripts.bed.guest_scripts import ViewGuest

    entry = {
        "element": "g1",
        "ip": "198.51.100.77",
        "hop": "test1",
        "creds": [{"login": "root", "password": "otto"}],
        "telnet_options": {"port": 2323},
    }
    assert lab_health.console_target(entry) == ("test1", "198.51.100.77", 2323)
    dialled: "list[tuple[str, ...]]" = []

    def row_probe(hop, program, *args, **_):
        dialled.append(("row", hop["name"], *args[:2]))
        return 0, "OK login", ""

    monkeypatch.setattr(lab_health, "_run_probe_on_hop", row_probe)
    lab_health._check_embedded(entry, {"test1": {"name": "test1"}})
    rec = _happy(["test1"])
    assert runner_bed.guest_ready(rec, TABLE, ViewGuest("busybox", "test1", entry))
    [probe] = [c for c in rec.calls if "python3" in c]
    dialled.append(("bed", probe[2], probe[-2], probe[-1]))
    assert dialled[0][2:] == dialled[1][2:] == ("198.51.100.77", "2323")
    assert dialled[0][1] == dialled[1][1] == "test1"


def test_a_guest_that_dies_during_the_last_probe_is_a_failure_not_a_pass(monkeypatch):
    """Both guests answer ready, and the unit of one is failed when the sweep after the probes
    looks: the wait must not return."""
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    unit = UBUNTU_GUESTS["ubumod2"].unit
    looks = {"n": 0}

    def alive_for_the_probe_only(command: "list[str]") -> bool:
        if "ActiveState" not in command or command[-1] != unit:
            return False
        looks["n"] += 1
        return looks["n"] > 1  # the readiness probe sees it active, the sweep sees it dead

    rec.rules.insert(0, (alive_for_the_probe_only, _done("ActiveState=failed\n")))
    with pytest.raises(BedError, match=r"ubumod2 \(in test2\) failed: .* is failed"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=60, guest_files=GUEST_FILES)


def test_a_guest_whose_state_cannot_be_read_is_not_ready_and_the_time_out_says_why(monkeypatch):
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    unit = UBUNTU_GUESTS["ubumod1"].unit
    rec.rules.insert(
        0, (lambda c: "ActiveState" in c and c[-1] == unit, _done("", 1))
    )  # systemctl show fails for the guest: cloud-init has finished, and still it is no answer
    with pytest.raises(BedError) as raised:
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=0.05, guest_files=GUEST_FILES)
    text = str(raised.value)
    assert "not ready: ubumod1 (in test1)" in text
    assert "ubumod2 (in test2)" not in text.split("not ready:")[1].splitlines()[0]
    assert (
        "probe error: ubumod1 (in test1): the state of bed-guest-ubumod1.service "
        "could not be read in test1"
    ) in text


def _sweep_of_a_ready_guest_fails(rec: Recorder, fails_from: int, answers_from: "int | None"):
    """Make the unit of ubumod1 unreadable for its looks number *fails_from* up to (not
    including) *answers_from*. Look 1 is the readiness probe, look 2 the sweep of round 1."""
    unit = UBUNTU_GUESTS["ubumod1"].unit
    looks = {"n": 0}

    def unreadable(command: "list[str]") -> bool:
        if "ActiveState" not in command or command[-1] != unit:
            return False
        looks["n"] += 1
        return looks["n"] >= fails_from and (answers_from is None or looks["n"] < answers_from)

    rec.rules.insert(0, (unreadable, _done("", 1)))
    return looks


def test_a_last_sweep_that_could_not_read_a_ready_guest_keeps_waiting_until_it_answers(
    monkeypatch,
):
    """Both guests are ready in round 1, and the sweep cannot read ubumod1's state: that is no
    clean sweep, so the wait goes on, and ends after the round whose sweep answered."""
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    looks = _sweep_of_a_ready_guest_fails(rec, fails_from=2, answers_from=3)
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=60, guest_files=GUEST_FILES)
    assert looks["n"] == 3, "readiness, the failed sweep, the sweep that answered"


def test_the_time_out_names_a_ready_guest_whose_sweep_never_answered_with_its_error(monkeypatch):
    _view(monkeypatch, "modules")
    rec = _happy(["test1", "test2"])
    _sweep_of_a_ready_guest_fails(rec, fails_from=2, answers_from=None)
    with pytest.raises(BedError) as raised:
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=0.05, guest_files=GUEST_FILES)
    text = str(raised.value)
    assert "not ready: ubumod1 (in test1)" in text.split("\n", maxsplit=1)[0]
    assert "ubumod2" not in text.split("\n", maxsplit=1)[0]
    assert "probe error: ubumod1 (in test1): the state of bed-guest-ubumod1.service" in text


def test_a_console_that_cannot_be_read_is_an_error_and_one_without_the_line_is_none(monkeypatch):
    _view(monkeypatch, "modules")
    guest = next(g for g in runner_bed.bed_view(["modules"]).guests if g.hop == "test1")
    rec = _happy(["test1", "test2"])
    rec.rules.insert(0, (lambda c: c[3:5] == ["grep", "-q"], _done("", 2)))
    errors: "list[str]" = []
    assert runner_bed.guest_ready(rec, TABLE, guest, errors) is False
    assert len(errors) == 1
    assert "could not be read in test1 (status 2)" in errors[0]
    rec.rules.insert(0, (lambda c: c[3:5] == ["grep", "-q"], _done("", 1)))
    errors.clear()
    assert runner_bed.guest_ready(rec, TABLE, guest, errors) is False
    assert errors == [], "grep's no match is not an error"


def test_the_console_tails_command_reads_the_rotated_files_and_the_current_one(tmp_path):
    log = tmp_path / "console.log"
    log.write_text("now 1\nnow 2\n")
    (tmp_path / "console.log.1").write_text("first 1\nfirst 2\n")
    (tmp_path / "console.log.2").write_text("second 1\nsecond 2\n")
    out = subprocess.run(
        ["sh", "-c", runner_bed._CONSOLE_TAILS, "sh", "1", str(log)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert f"== {log}.1\nfirst 2\n" in out
    assert f"== {log}.2\nsecond 2\n" in out
    assert out.rstrip().endswith(f"== {log}\nnow 2")


# -- ready-made images --------------------------------------------------------------------------

LANE_TOKEN = "the-token-of-a-lane"
READY = Package("owner/bed", "actor", LANE_TOKEN)


def _id(letter: str) -> str:
    return "sha256:" + letter * 64


def _is_fetch(command: "list[str]") -> bool:
    return command[1:4] == ["-m", "scripts.bed.ready_images", "fetch"]


def _child_for(rec: Recorder, target: str, answer: "subprocess.CompletedProcess[str]") -> None:
    """Answer the child that fetches *target* (``fetch TARGET DIRECTORY``)."""
    rec.rules.insert(
        0,
        (
            lambda c: _is_fetch(c) and c[4] == target,
            answer,
        ),
    )


def _said(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def _children(rec: Recorder) -> "list[list[str]]":
    return [c for c in rec.calls if _is_fetch(c)]


@pytest.fixture
def summary(monkeypatch, tmp_path):
    path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    return lambda: path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_a_fetched_image_is_run_by_its_id_and_not_built(summary):
    rec = _happy()
    _child_for(rec, "host", _said(f"{_id('a')}\n"))
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, ready=READY)
    assert not [c for c in rec.calls if c[:2] == ["docker", "build"]]
    assert [c[-1] for c in _runs(rec)] == [_id("a")] * 3
    [child] = _children(rec)
    assert child[child.index("fetch") :][:2] == ["fetch", "host"]
    assert [line for line in summary() if "host" in line and "fetched" in line]


FAILED_CHILDREN = [
    ("status 1", _said(stderr="ready_images: host: the package has no host-0\n", returncode=1)),
    ("limit", _said(returncode=124)),
    ("killed", _said(returncode=137)),
    ("no id", _said("fine\n")),
    ("not an id", _said("sha256:abc\n")),
]


@pytest.mark.parametrize(
    "answer", [a for _, a in FAILED_CHILDREN], ids=[n for n, _ in FAILED_CHILDREN]
)
def test_every_failure_builds_the_image_here(summary, answer):
    rec = _happy()
    _child_for(rec, "host", answer)
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, ready=READY)
    builds = [c for c in rec.calls if c[:2] == ["docker", "build"]]
    assert [c[c.index("--target") + 1] for c in builds] == ["host"]
    assert [c[-1] for c in _runs(rec)] == ["otto-bed:runner-host"] * 3
    [line] = summary()
    assert "host" in line
    assert "made here" in line


def test_one_limit_covers_all_images(monkeypatch, summary):
    _view(monkeypatch, "unix,chaos")
    now = [1000.0]
    clock = type("Clock", (), {"monotonic": staticmethod(lambda: now[0])})
    monkeypatch.setattr(ready_images, "time", clock)
    monkeypatch.setattr(runner_bed, "time", clock)
    rec = _happy([*HOSTS, "zephyr"])

    def first_pull(command: "list[str]") -> bool:
        taken = _is_fetch(command)
        if taken:
            now[0] += ready_images.IMAGES_LIMIT_S - 5
        return taken

    rec.rules.insert(0, (first_pull, _said(f"{_id('b')}\n")))
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, ready=READY, guest_files=GUEST_FILES)
    assert len(_children(rec)) == 1, "the second image is not asked for: the limit is used up"
    builds = [c for c in rec.calls if c[:2] == ["docker", "build"]]
    assert [c[c.index("--target") + 1] for c in builds] == ["chaos"]
    assert [c[-1] for c in _runs(rec)] == [_id("b")] * 3 + ["otto-bed:runner-chaos"]
    assert len(summary()) == 2


def test_making_an_image_takes_nothing_from_the_limit_for_fetching(monkeypatch, summary):
    """An image made here left the next one no time, so that one was made here too (#2539)."""
    _view(monkeypatch, "unix,chaos")
    now = [1000.0]
    clock = type("Clock", (), {"monotonic": staticmethod(lambda: now[0])})
    monkeypatch.setattr(ready_images, "time", clock)
    monkeypatch.setattr(runner_bed, "time", clock)
    rec = _happy([*HOSTS, "zephyr"])
    _child_for(rec, "host", _said(returncode=1))
    _child_for(rec, "chaos", _said(f"{_id('b')}\n"))

    def build(command: "list[str]") -> bool:
        taken = command[:2] == ["docker", "build"]
        if taken:
            now[0] += 2 * ready_images.IMAGES_LIMIT_S
        return taken

    rec.rules.insert(0, (build, _said()))
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, ready=READY, guest_files=GUEST_FILES)
    assert [c[-1] for c in _runs(rec)] == ["otto-bed:runner-host"] * 3 + [_id("b")]


def test_the_token_is_in_no_command_and_in_the_childs_environment_alone():
    rec = _happy()
    _child_for(rec, "host", _said(f"{_id('c')}\n"))
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, ready=READY)
    assert not any(LANE_TOKEN in word for call in rec.calls for word in call)
    carrying = [env for env in rec.environments if env and LANE_TOKEN in env.values()]
    assert carrying == [{"GH_TOKEN": LANE_TOKEN}]


def test_no_container_start_pulls_an_image():
    command = runner_bed.container_command(TABLE, "test1", "x", run_file=Path("/r/test1"))
    assert "--pull=never" in command
    assert command.index("--pull=never") < command.index("--privileged")
    for ready in (None, READY):
        rec = _happy()
        _child_for(rec, "host", _said(f"{_id('d')}\n"))
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, ready=ready)
        assert all("--pull=never" in c for c in _runs(rec))


def test_up_without_ready_asks_no_registry(monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError("the registry was asked")

    monkeypatch.setattr(ready_images, "fetch_image", refused)
    rec = _happy()
    runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    assert not _children(rec)
    assert [c for c in rec.calls if c[:2] == ["docker", "build"]]


def test_ready_takes_the_credentials_out_of_the_environment_and_gives_them_to_up(monkeypatch):
    seen: "dict[str, object]" = {}
    monkeypatch.setattr(runner_bed, "up", lambda shell, **kwargs: seen.update(kwargs))
    monkeypatch.setenv("GH_TOKEN", LANE_TOKEN)
    monkeypatch.setenv("GITHUB_ACTOR", "someone")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "signing")
    assert runner_bed.main(["up", "--ready"]) == 0
    ready = seen["ready"]
    assert isinstance(ready, Package)
    assert (ready.name, ready.user, ready.token) == (ready_images.PACKAGE, "someone", LANE_TOKEN)
    for name in ready_images.CREDENTIALS:
        assert name not in os.environ
    monkeypatch.setenv("GH_TOKEN", LANE_TOKEN)
    assert runner_bed.main(["up"]) == 0
    assert seen["ready"] is None
    assert os.environ["GH_TOKEN"] == LANE_TOKEN, "without --ready nothing is touched"


def test_the_runners_way_to_a_hop_carries_the_stderr_of_the_command():
    rec = Recorder()
    rec.rules.insert(
        0,
        (
            lambda c: c[:3] == ["docker", "exec", "test1"],
            subprocess.CompletedProcess([], 3, "said", "complained"),
        ),
    )
    answer = runner_bed._in_container(rec, "test1")(["true"])
    assert (answer.returncode, answer.stdout, answer.stderr) == (3, "said", "complained")


# --- copies of a guest ----------------------------------------------------------------------

_COPY_2 = "198.51.100.109"
_UNIT = "busybox-qemu-1.35.0-3.service"
_OTHER_UNIT = "busybox-qemu-1.35.0-2.service"


def _copies(monkeypatch, text: str = "bb1350=3", view: str = "busybox") -> None:
    _view(monkeypatch, view)
    monkeypatch.setenv("BED_COPIES", text)


_UNITS_WITH_COPIES = {
    *(f"busybox-qemu-{g.version}.service" for g in GUEST_TABLE),
    "busybox-qemu-1.35.0-2.service",
    "busybox-qemu-1.35.0-3.service",
}


def _mine(guests) -> list:
    return [g for g in guests if g.entry["element"] == "bb1350"]


HEALTHY_UNIT = "ActiveState=active\nNRestarts=0\n"


def _units_answer(rec: Recorder, unit: str, text: str, returncode: int = 0) -> None:
    rec.rules.insert(
        0, (lambda c: "NRestarts" in c and c[-1] == unit, _done(text, returncode=returncode))
    )


def _healthy_units(rec: Recorder) -> Recorder:
    rec.rules.insert(0, (lambda c: "NRestarts" in c, _done(f"{HEALTHY_UNIT}InvocationID=first\n")))
    return rec


def test_without_copies_every_guest_is_the_labs_own_and_keyed_by_its_release():
    guests = runner_bed.bed_view(["busybox"]).guests
    assert [g.entry for g in guests] == _guest_entries_as_read("busybox")
    assert [(g.copy.number, g.copy.key, g.unit) for g in guests] == [
        (1, g.version, f"busybox-qemu-{g.version}.service") for g in GUEST_TABLE
    ]


def test_a_copied_guest_is_one_guest_per_copy_with_the_entry_laid_over(monkeypatch):
    monkeypatch.setenv("BED_COPIES", "bb1350=3")
    view = runner_bed.bed_view(["busybox"])
    mine = _mine(view.guests)
    assert [g.unit for g in mine] == [
        "busybox-qemu-1.35.0.service",
        "busybox-qemu-1.35.0-2.service",
        "busybox-qemu-1.35.0-3.service",
    ]
    assert mine[0].entry == _mine(_plain_guests())[0].entry
    assert [g.entry["ip"] for g in mine] == ["198.51.100.17", _COPY_2, "198.51.100.113"]
    assert [g.entry["console_options"]["port"] for g in mine] == [2450, 2451, 2452]
    assert len(view.guests) == len(GUEST_TABLE) + 2
    assert view.scripts() == {"test1": ["busybox"]}


@pytest.mark.parametrize(
    ("view", "text", "said"),
    [
        ("chaos", "bb1350=2", "bb1350"),
        ("busybox", "ubu2404=2", "ubu2404"),
        ("busybox", "bb1350=2,bb1161=2", "only one guest"),
        ("busybox", "bb1350=0", "bad copy count"),
    ],
)
def test_a_copy_request_the_view_cannot_serve_is_refused_before_anything_starts(
    monkeypatch, view, text, said
):
    _copies(monkeypatch, text, view)
    rec = _happy(["test1", "zephyr"])
    with pytest.raises(BedError, match=said):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guest_files=GUEST_FILES)
    assert rec.calls == []


@pytest.mark.parametrize(
    ("text", "line"), [("bb1350=3", "copies=bb1350=3\n"), ("bb1350=1", ""), ("", "")]
)
def test_the_run_file_of_the_copied_guests_host_asks_for_the_copies(monkeypatch, text, line):
    _copies(monkeypatch, text, "busybox,chaos")
    rec = _healthy_units(_happy(["test1", "zephyr"]))
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=5, guest_files=GUEST_FILES)
    assert (runner_bed.RUN_DIR / "test1").read_text() == f"test1 busybox\naccel=kvm\n{line}"
    assert (runner_bed.RUN_DIR / "test4").read_text() == "test4 chaos\naccel=kvm\n"


def test_every_copy_is_asked_at_its_own_telnetd_and_its_own_serial_listener(monkeypatch):
    _copies(monkeypatch)
    rec = _happy(["test1"])
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=5, guest_files=GUEST_FILES)
    telnet = {tuple(c[-2:]) for c in rec.calls if "OK" in " ".join(c) and not _is_serial_probe(c)}
    assert {(_COPY_2, "23"), ("198.51.100.113", "23"), ("198.51.100.17", "23")} <= telnet
    serial = {tuple(c[c.index("127.0.0.1") :][:2]) for c in rec.calls if _is_serial_probe(c)}
    assert serial == {("127.0.0.1", "2450"), ("127.0.0.1", "2451"), ("127.0.0.1", "2452")}
    assert all(c[:3] == ["docker", "exec", "test1"] for c in rec.calls if _is_serial_probe(c))


@pytest.mark.parametrize("state", ["SILENT", "BUSY", "LOGGED-IN", ""])
def test_a_guest_whose_serial_listener_does_not_answer_is_not_ready(monkeypatch, state):
    _copies(monkeypatch)
    rec = _happy(["test1"])
    rec.rules.insert(0, (lambda c: _is_serial_probe(c) and "2451" in c, _done(f"{state}\n")))
    with pytest.raises(BedError, match=r"not ready: bb1350 \(copy 2\) \(in test1\)"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=0.05, guest_files=GUEST_FILES)
    assert not runner_bed.BED_FILE.exists()


@pytest.mark.parametrize(
    ("shown", "why"),
    [
        ("ActiveState=active\nNRestarts=2\n", "restarted by systemd 2"),
        ("ActiveState=failed\nNRestarts=0\n", "is failed"),
    ],
)
def test_a_copy_that_ended_or_restarted_fails_up_naming_its_unit(monkeypatch, shown, why):
    _copies(monkeypatch)
    rec = _happy(["test1"])
    _units_answer(rec, "busybox-qemu-1.35.0-2.service", shown)
    said = rf"bb1350 \(copy 2\) \(in test1\) failed: busybox-qemu-1.35.0-2.service .*{why}"
    with pytest.raises(BedError, match=said):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=60, guest_files=GUEST_FILES)
    assert not runner_bed.BED_FILE.exists()


# --- the bed file ---------------------------------------------------------------------------


@pytest.mark.parametrize(("accel", "shared"), [(None, False), ("kvm", False), ("tcg", True)])
def test_the_bed_file_says_whose_the_bed_is_and_whether_its_guests_slow_each_other(
    monkeypatch, accel, shared
):
    _copies(monkeypatch)
    if accel:
        monkeypatch.setenv("BED_ACCEL", accel)
    rec = _healthy_units(_happy(["test1"]))
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=5, guest_files=GUEST_FILES)
    bed = bed_file.read(runner_bed.BED_FILE)
    assert (bed.own_bed, bed.guests_share_cpu) == (True, shared)
    assert {(one.container, one.invocation) for one in bed.starts} == {("test1", "first")}
    assert {one.unit for one in bed.starts} == _UNITS_WITH_COPIES
    assert [(c.element, c.number, c.key, c.ip) for c in bed.copies] == [
        ("bb1350", 1, "1.35.0", "198.51.100.17"),
        ("bb1350", 2, "1.35.0-2", _COPY_2),
        ("bb1350", 3, "1.35.0-3", "198.51.100.113"),
    ]


def test_a_bed_without_copies_has_a_bed_file_that_names_none():
    runner_bed.up(_happy(), timeout_s=5, poll_s=0.01)
    assert bed_file.read(runner_bed.BED_FILE).copies == ()


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"starts": []}', '{"starts": [{"a": 1}]}'])
def test_a_file_that_is_no_bed_file_is_refused(tmp_path, text):
    (tmp_path / "bed.json").write_text(text)
    with pytest.raises(ValueError, match=r"bed.json is not a bed file"):
        bed_file.read(tmp_path / "bed.json")


def test_the_bed_file_is_written_after_the_health_check():
    rec = _happy()
    seen = []
    rec.rules.insert(
        0,
        (lambda c: "scripts/lab_health.py" in c and not seen.append(
            runner_bed.BED_FILE.exists()
        ), _done()),
    )  # fmt: skip
    runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    assert seen == [False]
    assert runner_bed.BED_FILE.exists()


def test_a_bed_file_of_an_earlier_bed_is_gone_before_up_does_anything_and_after_down():
    runner_bed.RUN_DIR.mkdir(parents=True)
    runner_bed.BED_FILE.write_text("stale")
    rec = _happy()
    rec.rules.insert(0, (lambda c: c[:2] == ["docker", "network"], _done("", 1)))
    with pytest.raises(BedError):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    assert not runner_bed.BED_FILE.exists()
    runner_bed.BED_FILE.write_text("stale")
    runner_bed.down(Recorder())
    assert not runner_bed.BED_FILE.exists()


# --- after the lane -------------------------------------------------------------------------


def _bed_is_up(monkeypatch) -> None:
    _copies(monkeypatch)
    runner_bed.RUN_DIR.mkdir(parents=True, exist_ok=True)
    table, guests = runner_bed.hosts_table.read_hosts(), runner_bed.bed_view(["busybox"]).guests
    starts = runner_bed.noted_starts(_healthy_units(Recorder()), table, guests)
    bed_file.write(runner_bed.BED_FILE, bed_file.BedFile(True, False, starts))
    monkeypatch.delenv("BED_COPIES")


@pytest.mark.parametrize("status", [0, 2])
def test_after_the_lane_every_guests_unit_is_read_and_an_intact_bed_keeps_the_status(
    monkeypatch, status
):
    _bed_is_up(monkeypatch)
    rec = _healthy_units(Recorder())
    rec.exit_status = status
    assert runner_bed.run(rec, ["make", "x"], init="/x") == status
    asked = [c[-1] for c in rec.calls if "NRestarts" in c]
    assert len(asked) == len(_UNITS_WITH_COPIES)
    assert set(asked) == _UNITS_WITH_COPIES
    lane = next(i for i, c in enumerate(rec.calls) if c[0] == "unshare")
    assert all(i > lane for i, c in enumerate(rec.calls) if "NRestarts" in c)


@pytest.mark.parametrize(
    ("shown", "returncode", "why"),
    [
        ("ActiveState=active\nNRestarts=1\nInvocationID=second\n", 0, "restarted by systemd 1"),
        ("ActiveState=inactive\nNRestarts=0\nInvocationID=first\n", 0, "is inactive"),
        ("ActiveState=activating\nNRestarts=0\nInvocationID=first\n", 0, "is activating"),
        ("ActiveState=active\n", 0, "not in the start"),
        # The counter says nothing: somebody restarted the unit, or cleared its counter.
        (f"{HEALTHY_UNIT}InvocationID=second\n", 0, "not in the start"),
        ("", 1, ""),
    ],
)
@pytest.mark.parametrize("status", [0, 2])
def test_a_unit_that_is_not_intact_after_the_lane_fails_the_step_naming_it(
    monkeypatch, capsys, shown, returncode, why, status
):
    _bed_is_up(monkeypatch)
    rec = _healthy_units(Recorder())
    rec.exit_status = status
    _units_answer(rec, _UNIT, shown, returncode)
    assert runner_bed.run(rec, ["make", "x"], init="/x") == (status or 1)
    said = capsys.readouterr().err
    assert _UNIT in said
    assert why in said
    assert _OTHER_UNIT not in said


@pytest.mark.parametrize(
    ("text", "why"), [(None, "no bed is up"), ("{", "bed file cannot be read")]
)
def test_without_a_bed_the_lane_does_not_start(text, why):
    if text is not None:
        runner_bed.RUN_DIR.mkdir(parents=True)
        runner_bed.BED_FILE.write_text(text)
    rec = Recorder()
    with pytest.raises(BedError, match=why):
        runner_bed.run(rec, ["make", "x"], init="/x")
    assert rec.calls == []


def test_the_units_read_after_the_lane_are_those_of_the_bed_that_was_brought_up(monkeypatch):
    _bed_is_up(monkeypatch)
    monkeypatch.setenv("BED_LABS", "unix")
    rec = _healthy_units(Recorder())
    _units_answer(rec, _UNIT, "ActiveState=inactive\nNRestarts=0\n")
    assert runner_bed.run(rec, ["make", "x"], init="/x") == 1


@pytest.mark.parametrize(
    "shown", [HEALTHY_UNIT, "ActiveState=active\nNRestarts=1\nInvocationID=b\n"]
)
def test_a_guest_whose_start_cannot_be_noted_is_refused_by_name(monkeypatch, shown):
    _copies(monkeypatch)
    rec = _happy(["test1"])
    table, guests = runner_bed.hosts_table.read_hosts(), runner_bed.bed_view(["busybox"]).guests
    _units_answer(rec, _UNIT, shown)
    with pytest.raises(BedError, match=rf"bb1350 \(copy 3\): {_UNIT}"):
        runner_bed.noted_starts(rec, table, guests)


# --- guests that are started on demand --------------------------------------------------------


def _kmodcov_up(monkeypatch, kernel: str = "", view: str = "kmodcov") -> Recorder:
    _view(monkeypatch, view)
    monkeypatch.setenv("BED_KMODCOV_KERNEL", kernel)
    names = sorted({TABLE["host"][key]["name"] for key in runner_bed.bed_view(view.split(",")).hosts
                    if key in TABLE["host"]})  # fmt: skip
    rec = _happy(names)
    given = {"guest_files": GUEST_FILES} if "busybox" in view else {}
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=5, **given)
    return rec


def test_a_view_of_on_demand_guests_is_served_and_none_of_them_is_waited_for(monkeypatch):
    rec = _kmodcov_up(monkeypatch)
    assert [_named(c) for c in _runs(rec)] == ["test1"]
    assert (runner_bed.RUN_DIR / "test1").read_text() == "test1 kmodcov\naccel=kvm\n"
    assert not [c for c in rec.calls if "python3" in c and "-c" in c], "no console is dialled"
    assert bed_file.read(runner_bed.BED_FILE).starts == ()
    assert rec.lines()[-1].endswith("scripts/lab_health.py --labs kmodcov")


def test_an_on_demand_guest_with_a_unit_is_neither_waited_for_nor_noted(monkeypatch):
    """The fact is the row's: another script's guests are left out by it too, unit or not."""
    from dataclasses import replace

    table = runner_bed.guest_view.GUEST_SCRIPTS
    rows = tuple(replace(row, on_demand=True) if row.name == "busybox" else row for row in table)
    monkeypatch.setattr(runner_bed.guest_view, "GUEST_SCRIPTS", rows)
    _view(monkeypatch, "busybox")
    rec = _happy(["test1"])
    rec.rules.insert(0, (lambda c: "busybox-qemu" in c[-1], _done("ActiveState=inactive\n")))
    runner_bed.up(rec, timeout_s=5, poll_s=0.01, guests_timeout_s=0.05, guest_files=GUEST_FILES)
    assert not [c for c in rec.calls if "python3" in c and "-c" in c]
    assert bed_file.read(runner_bed.BED_FILE).starts == ()


@pytest.mark.parametrize("kernel", ["", "kg313-64"])
def test_the_bed_file_says_which_kernel_was_asked_for(monkeypatch, kernel):
    """Empty when none was: a lane that forgot to name its kernel can be told from one that did."""
    _kmodcov_up(monkeypatch, kernel)
    assert json.loads(runner_bed.BED_FILE.read_text())["kmodcov_kernel"] == kernel
    assert bed_file.read(runner_bed.BED_FILE).kmodcov_kernel == kernel


def test_the_run_file_of_the_guests_host_names_the_lanes_kernel_and_no_other_does(monkeypatch):
    _kmodcov_up(monkeypatch, "kg313-64", "unix,kmodcov")
    line = "kmodcov_kernel=kg313-64\n"
    assert (runner_bed.RUN_DIR / "test1").read_text() == f"test1 kmodcov\naccel=kvm\n{line}"
    assert (runner_bed.RUN_DIR / "test2").read_text() == "test2\naccel=kvm\n"


def _kernel_files_verify(monkeypatch) -> "list[tuple[Path, str]]":
    """Record what ``guest_files.verify`` is asked of a directory that is one kernel's."""
    asked: "list[tuple[Path, str]]" = []
    monkeypatch.setattr(
        guest_files, "verify", lambda directory, *, kernel="": asked.append((directory, kernel))
    )
    return asked


def test_a_kernels_files_are_verified_as_its_own_and_its_guests_host_downloads_nothing(
    monkeypatch, tmp_path
):
    asked = _kernel_files_verify(monkeypatch)
    _view(monkeypatch, "unix,kmodcov")
    monkeypatch.setenv("BED_KMODCOV_KERNEL", "kg313-64")
    rec = _happy(HOSTS)
    runner_bed.up(rec, guest_files=tmp_path, timeout_s=5, poll_s=0.01)
    assert asked == [(tmp_path, "kg313-64")]
    mount = f"{tmp_path.resolve()}:{runner_bed.guest_files_mount()}:ro"
    assert {_named(c): mount in _the_mounts(c) for c in _runs(rec)} == {
        "test1": True,
        "test2": False,
        "test3": False,
    }
    line = "kmodcov_kernel=kg313-64\nkmodcov_no_pull=1\n"
    assert (runner_bed.RUN_DIR / "test1").read_text() == f"test1 kmodcov\naccel=kvm\n{line}"
    assert (runner_bed.RUN_DIR / "test2").read_text() == "test2\naccel=kvm\n"


def test_a_kernels_files_that_do_not_verify_end_up_before_anything_starts(monkeypatch, tmp_path):
    def refuse(directory: Path, *, kernel: str) -> None:
        raise BedError(f"{kernel}: {directory} lacks a build tree")

    monkeypatch.setattr(guest_files, "verify", refuse)
    _view(monkeypatch, "kmodcov")
    monkeypatch.setenv("BED_KMODCOV_KERNEL", "kg313-64")
    rec = _happy(["test1"])
    with pytest.raises(BedError, match=r"kg313-64: .* lacks a build tree"):
        runner_bed.up(rec, guest_files=tmp_path, timeout_s=5, poll_s=0.01)
    assert rec.calls == []


def test_old_kernel_guests_with_no_kernel_named_take_no_directory(monkeypatch, tmp_path):
    """A directory holds one kernel's files, so it cannot serve every guest of the view."""
    asked = _kernel_files_verify(monkeypatch)
    _view(monkeypatch, "kmodcov")
    rec = _happy(["test1"])
    with pytest.raises(BedError, match="no guest that needs it"):
        runner_bed.up(rec, guest_files=tmp_path, timeout_s=5, poll_s=0.01)
    assert (asked, rec.calls) == ([], [])


def test_beside_guests_that_need_the_directory_it_is_theirs_and_a_kernel_changes_nothing(
    monkeypatch,
):
    _view(monkeypatch, "chaos,kmodcov")
    monkeypatch.setenv("BED_KMODCOV_KERNEL", "kg313-64")
    rec = _happy(["test1", "zephyr"])
    runner_bed.up(rec, guest_files=GUEST_FILES, timeout_s=5, poll_s=0.01)
    assert [GUEST_FILES] == VERIFIED
    assert "kmodcov_no_pull" not in (runner_bed.RUN_DIR / "test1").read_text()
    where = f"{runner_bed.guest_files_mount()}:ro"
    mounted = {_named(c): any(m.endswith(where) for m in _the_mounts(c)) for c in _runs(rec)}
    assert mounted == {"test1": False, "zephyr": True}


@pytest.mark.parametrize(
    ("view", "kernel", "said"),
    [
        ("kmodcov", "kg999-64", "BED_KMODCOV_KERNEL.*kg999-64 is not a kernel"),
        ("kmodcov", "kg313-64-plain", "kg313-64-plain is not a kernel"),
        ("unix", "kg313-64", "BED_KMODCOV_KERNEL names kg313-64.*the view holds no guest"),
    ],
)
def test_a_kernel_the_view_cannot_serve_is_refused_before_anything_starts(
    monkeypatch, view, kernel, said
):
    _view(monkeypatch, view)
    monkeypatch.setenv("BED_KMODCOV_KERNEL", kernel)
    rec = _happy()
    with pytest.raises(BedError, match=said):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    assert rec.calls == []


def test_a_view_with_no_guest_unit_to_read_never_asks_for_every_unit_of_the_host(
    monkeypatch, tmp_path
):
    """The units are asked for by pattern, and systemctl with no pattern lists all of them."""
    _view(monkeypatch, "kmodcov")
    rec = _happy(["test1"])
    rec.rules.insert(0, (lambda c: "ActiveState" in c, _done("ActiveState=failed\n")))
    with pytest.raises(BedError, match=r"test1: otto-bed.service failed"):
        runner_bed.up(rec, timeout_s=5, poll_s=0.01)
    runner_bed.diagnostics(rec, tmp_path / "out")
    assert not [c for c in rec.calls if runner_bed._UNIT_TAILS in c]


_KVM_ASKED = "kvm_vagrant_opens"


def _a_kernels_lane(rec: Recorder) -> int:
    return runner_bed.run(rec, ["make", "the-lane"], init="/x/docker-init")


def _ran_the_lane(rec: Recorder) -> bool:
    return any("the-lane" in call for call in rec.calls)


def test_a_kernels_lane_runs_on_the_bed_of_its_kernel_on_kvm(monkeypatch):
    _kmodcov_up(monkeypatch, "kg313-64")
    rec = Recorder()
    assert _a_kernels_lane(rec) == 0
    asked, lane = rec.calls
    assert asked[:3] == ["docker", "exec", "test1"]
    assert _KVM_ASKED in " ".join(asked)
    assert "the-lane" in lane


@pytest.mark.parametrize(
    ("brought_up", "accel", "asked", "why"),
    [
        ("kg44-64", "kvm", "kg313-64", "the lane is kg313-64's.*brought up for kg44-64"),
        ("", "kvm", "kg313-64", "the lane is kg313-64's.*brought up for no one kernel"),
        ("kg313-64", "kvm", "", "the lane is no one kernel's.*brought up for kg313-64"),
        ("kg313-64", "tcg", "kg313-64", "kg313-64.*on kvm.*the bed's run on tcg"),
    ],
)
def test_a_kernels_lane_never_starts_on_another_kernels_bed_or_an_emulated_one(
    monkeypatch, brought_up, accel, asked, why
):
    """It would test the wrong kernel, or take twice its limits, and say nothing of it."""
    monkeypatch.setenv("BED_ACCEL", accel)
    _kmodcov_up(monkeypatch, brought_up)
    monkeypatch.setenv("BED_KMODCOV_KERNEL", asked)
    rec = Recorder()
    with pytest.raises(BedError, match=why):
        _a_kernels_lane(rec)
    assert not _ran_the_lane(rec)


def test_a_kernels_lane_never_starts_where_its_guests_cannot_open_kvm(monkeypatch):
    _kmodcov_up(monkeypatch, "kg313-64")
    rec = Recorder([(lambda c: _KVM_ASKED in c[-1], _done("", returncode=1))])
    with pytest.raises(BedError, match=r"test1.*vagrant cannot open /dev/kvm"):
        _a_kernels_lane(rec)
    assert not _ran_the_lane(rec)


@pytest.mark.parametrize("usable", [True, False])
def test_kvm_is_asked_for_by_the_guest_scripts_own_check(monkeypatch, tmp_path, usable):
    """The text runs as it stands, in the checkout's own copy of the scripts."""
    monkeypatch.setattr(runner_bed, "BED_ROOT", str(CHECKOUT_ROOT))
    command = runner_bed._kvm_command("test1")
    assert command[:3] == ["docker", "exec", "test1"]
    (tmp_path / "dev").mkdir()
    if usable:
        (tmp_path / "dev/kvm").touch()
    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/sh\n[ "$1 $2" = "-u vagrant" ] && shift 2 && exec "$@"\n')
    sudo.chmod(0o755)
    (tmp_path / "dev").chmod(0o755 if usable else 0o555)
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "BED_SYSROOT": str(tmp_path)}
    done = subprocess.run(command[3:], env=env, capture_output=True, text=True, check=False)
    (tmp_path / "dev").chmod(0o755)
    assert (done.returncode == 0) is usable, done.stderr


@pytest.mark.parametrize("accel", ["kvm", "tcg"])
def test_the_bed_file_names_the_accelerator_the_guests_were_asked_to_run_on(monkeypatch, accel):
    monkeypatch.setenv("BED_ACCEL", accel)
    _kmodcov_up(monkeypatch)
    assert bed_file.read(runner_bed.BED_FILE).accel == accel


def test_diagnostics_saves_the_units_and_serial_logs_of_guests_that_start_on_demand(
    monkeypatch, tmp_path
):
    _view(monkeypatch, "unix,kmodcov")
    rec = Recorder()
    runner_bed.diagnostics(rec, tmp_path)
    (row,) = [r for r in runner_bed.guest_view.GUEST_SCRIPTS if r.on_demand]
    units = (tmp_path / "test1" / "on-demand-units-kmodcov.txt").read_text()
    serial = (tmp_path / "test1" / "on-demand-serial-kmodcov.txt").read_text()
    assert row.demand_units
    assert row.demand_units in units
    assert row.serial_logs
    assert row.serial_logs in serial
    assert not list(tmp_path.glob("test2/on-demand-*"))


def test_the_end_of_each_on_demand_guests_unit_and_serial_log_is_printed(tmp_path):
    """A stopped instance of a template unit is unloaded, so the journal says which there were."""
    (tmp_path / "journalctl").write_text(
        '#!/bin/sh\ncase "$*" in\n'
        "*'-F UNIT'*) printf '%s\\n' ssh.service guest@a-1.service guest@b.service ;;\n"
        '*) echo "$*" ;;\nesac\n'
    )
    (tmp_path / "journalctl").chmod(0o755)
    for name in ("a-1", "b"):
        (tmp_path / f"{name}.serial").write_text(f"{name} early\n{name} panic\n")
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin"}

    def said(command: "list[str]") -> "list[str]":
        assert command[:3] == ["docker", "exec", "test1"]
        run = subprocess.run(command[3:], env=env, capture_output=True, text=True, check=True)
        return run.stdout.splitlines()

    assert said(runner_bed._demand_journal_command("test1", "guest@*.service", 25)) == [
        "== guest@a-1.service",
        "--no-pager -n 25 -u guest@a-1.service",
        "== guest@b.service",
        "--no-pager -n 25 -u guest@b.service",
    ]
    assert said(runner_bed._serial_command("test1", f"{tmp_path}/*.serial", 1)) == [
        f"== {tmp_path}/a-1.serial",
        "a-1 panic",
        f"== {tmp_path}/b.serial",
        "b panic",
    ]


@pytest.mark.parametrize(
    ("cpuinfo", "name"),
    [
        (
            "processor\t: 0\nmodel name\t: AMD EPYC 7763 64-Core Processor\nmodel name\t: Other\n",
            "AMD-EPYC-7763-64-Core-Processor",
        ),
        (
            "model name\t: Intel(R) Xeon(R) Platinum 8370C CPU @ 2.80GHz\n",
            "Intel-R-Xeon-R-Platinum-8370C-CPU-2.80GHz",
        ),
        ('model name\t: a/b:c*"d"?\n', "a-b-c-d"),
        ("processor\t: 0\n", "unknown-processor"),
    ],
)
def test_the_processors_model_is_printed_as_a_part_of_an_artifacts_name(
    monkeypatch, tmp_path, capsys, cpuinfo, name
):
    (tmp_path / "cpuinfo").write_text(cpuinfo)
    monkeypatch.setattr(runner_bed, "CPUINFO", tmp_path / "cpuinfo")
    assert runner_bed.main(["processor"]) == 0
    assert capsys.readouterr().out == f"{name}\n"
