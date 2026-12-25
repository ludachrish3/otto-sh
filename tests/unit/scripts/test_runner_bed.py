"""Bringing the unix bed up on a runner: ``scripts/bed/runner_bed.py`` against a recorded shell.

Nothing here starts a container or runs Docker: the module's commands go through one ``Shell``
seam, and the tests hand it a recorder that answers each command and keeps the list.
"""

import io
import os
import re
import signal
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from scripts.bed import hosts, runner_bed
from scripts.bed.runner_bed import BedError, Need
from tests._fixtures import bed_images
from tests._fixtures.lane_labs import needed_labs
from tests._fixtures.paths import CHECKOUT_ROOT

TABLE = hosts.read_hosts()
HOSTS = ["test1", "test2", "test3"]
ROLES = {"test1": "docker mysql console_server", "test2": "docker mysql console_host"}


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
    logs: "list[Path | None]" = field(default_factory=list)

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        privileged: bool = False,
        timeout_s: "float | None" = None,
    ) -> "subprocess.CompletedProcess[str]":
        command = list(argv)
        self.calls.append(command)
        self.limits.append(timeout_s)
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
        self, argv: Sequence[str], *, privileged: bool = False, log: "Path | None" = None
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


def _happy() -> Recorder:
    rec = Recorder()
    for name in HOSTS:
        rec.rules.append(
            (
                lambda c, n=name: c[:3] == ["docker", "exec", n] and "ip" in c,
                _done(_interfaces(name)),
            )
        )
    rec.rules.append((lambda c: "ActiveState" in c, _done("ActiveState=active\n")))
    return rec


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
    assert runner_bed.container_command(TABLE, "test2", "otto-bed:runner") == [
        "docker", "run", "-d", "--privileged", "--sysctl", "net.ipv4.ip_forward=0",
        "--cgroupns=private", "--tmpfs", "/run",
        "-v", "/var/lib/docker", "-v", "/var/lib/containerd",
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
            "docker run -d --privileged",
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
    assert not [line for line in lines if "docker pull" in line or "image inspect" in line], (
        "the hosts pull their own images; the bring-up seeds nothing"
    )
    assert lines[0] == ("docker build --file scripts/bed/image/Dockerfile --tag otto-bed:runner .")
    assert all(
        call[-1] == "otto-bed:runner" for call in rec.calls if call[:3] == ["docker", "run", "-d"]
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


def test_only_the_nat_network_asks_for_the_default_route():
    """The default route is eth0 on the VMs: only the NAT network has the gateway priority."""
    for key in HOSTS:
        command = runner_bed.container_command(TABLE, key, "img")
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


def test_an_unknown_lab_is_refused():
    with pytest.raises(BedError, match="no host in the group"):
        runner_bed.hosts_of(TABLE, "nope")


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
            "make", "coverage-bed-unix", "COVERAGE_WORKERS=4",
        ]
    ]  # fmt: skip
    assert rec.privileged == rec.calls, "unshare needs root"


@pytest.mark.parametrize("status", [0, 1, 2, 137])
def test_run_returns_the_commands_own_exit_status(status):
    rec = Recorder()
    rec.exit_status = status
    assert runner_bed.run(rec, ["true"], init="/x/docker-init") == status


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


def test_output_that_is_not_utf8_is_decoded_not_raised():
    shell = runner_bed.RealShell(sudo=())
    done = shell.run(["sh", "-c", "printf '\\377\\376 ok'"])
    assert done.stdout.endswith(" ok")


def test_a_command_past_its_limit_is_killed_and_answers_124():
    shell = runner_bed.RealShell(sudo=())
    done = shell.run(["sleep", "30"], check=False, timeout_s=0.2)
    assert done.returncode == runner_bed.TIMED_OUT
    assert "timed out after 0.2 s" in done.stderr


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
