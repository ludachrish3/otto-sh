"""Bring the lab bed's Unix hosts up on a GitHub runner, check them, and read them when they fail.

The runner plays the dev VM: it runs pytest and answers as ``10.10.200.100``. ``test1`` to
``test3`` are containers of the one image of ``scripts/bed/image/`` on three Docker networks,
at the bed's addresses, with every name and address read from ``scripts/bed/hosts.json``.

Run it under uv, from the checkout, because it imports otto (``otto.utils.wait_for``) and the
bed's own scripts: ``uv run python -m scripts.bed.runner_bed <command>``, with the commands
``setup``, ``preflight``, ``up``, ``down``, ``diagnostics`` and ``run``. The sequence a job (or a
person) runs is in docs/contributing.md, "The bed on GitHub".

``up`` builds the host image from the checkout, loads the kernel modules, makes the networks,
starts the containers, checks that every interface (eth0 to eth2) has its name and an address in
its network, waits for every host's roles to finish (``otto-bed.service`` is ``active``; a role
includes the docker host's image pulls; ``failed`` ends the wait at once, with that host's
journal) and runs ``scripts/lab_health.py``. ``setup`` returns ``preflight``'s status, so there is
no separate preflight step. ``diagnostics`` never opens a console: the console server is
single-client, and a read would take the test's place, and every command it runs has a time limit.

``run [--log FILE] -- COMMAND...`` runs a lane in a PID namespace of its own, copies its output to
the screen and to FILE, and returns the command's own exit status (a signal is 128 plus its
number), so the workflow needs no pipe to keep a red lane red. The namespace has two measured
reasons. The bed reap counts every process that is not the run's own; on a runner without a
namespace it counts the runner's agent and refuses to go on. And otto on
``local`` lists the machine's processes: without a namespace it sees the containers' processes,
tries to stop the tunnels in them, and fails (#2328). In the namespace the command sees only its
own processes, with ``docker-init`` as PID 1 to reap them, and runs again as the runner's user.
"""

import argparse
import getpass
import ipaddress
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path
from typing import Any, Protocol, cast

from otto.utils import WaitTimeoutError, wait_for
from scripts.bed import hosts as hosts_table
from scripts.gate_tip import LANE_KNOBS

ROOT = Path(__file__).resolve().parents[2]

LAB = "unix"
"""The one lab a runner serves, the ``group`` of hosts.json that is brought up: the default of
``up``, ``down`` and ``diagnostics``."""
IMAGE_TAG = "otto-bed:runner"
"""The local name of the image a build makes."""
BUILD = [
    "docker",
    "build",
    "--file",
    "scripts/bed/image/Dockerfile",
    "--tag",
    IMAGE_TAG,
    ".",
]
"""The one command that makes the host image, from the checkout. Nothing publishes the image: every
job builds the image of its own checkout, about a minute on a runner."""
MODULES = ("sch_netem", "sch_prio", "cls_u32", "8021q", "tun")
"""The kernel modules the link-impairment, VLAN and tunnel tests need on the runner."""
ROLES_UNIT = "otto-bed.service"
ROLES_TIMEOUT_S = 300
"""How long every host's roles may take: 5 to 9 s measured on a runner, the pulls of ``images``
included; the rest is room for a slow registry. ``otto-bed.service``'s own start timeout is
900 s, so this ends the wait first, naming each host and the role it is in; a failed pull ends it
sooner, naming the image."""
DIAGNOSTIC_TIMEOUT_S = 10
"""How long one diagnostic command may run: a wedged host, whose every command overruns, must
leave time for the others within the step's limit in bed.yml."""
NAT_GW_PRIORITY = 1
"""Docker (28.0 and later) takes the default gateway from the network of the highest priority.
Without it the choice is Docker's own, and interfaces attach in name order, not the given one."""
IFNAME_OPT = "com.docker.network.endpoint.ifname"
BRIDGE_OPT = "com.docker.network.bridge.name"
COVAPP = "src/otto/_webassets/covapp/index.html"
"""The built coverage web app, and the file that says it is built."""
GCC_VERSIONS = range(9, 15)
"""The gcc and gcov versions the coverage tests read: 9 to 14."""

_STEP = re.compile(r"otto-bed: (\S+) (install|start)")
_ADDRESS = re.compile(r"^\d+:\s+(\S+)\s+inet\s+(\S+)", re.MULTILINE)


class BedError(RuntimeError):
    """The bed cannot be brought up, or a need is missing; the message says which.

    A failed command carries its ``stdout`` and ``stderr``, because the tools that explain a
    failure (``lab_health.py``'s table, ``ci_apt_install.sh``'s source list) print to stdout.
    """

    def __init__(self, message: str, *, stdout: str = "", stderr: str = "") -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr


class Shell(Protocol):
    """What the commands run through: one call per command, so a test can record them."""

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        privileged: bool = False,
        timeout_s: "float | None" = None,
    ) -> "subprocess.CompletedProcess[str]":
        """Run *argv* in the checkout; raise :class:`BedError` on failure when *check*.

        A command still running after *timeout_s* is killed and answers status 124.
        """
        ...

    def stream(
        self, argv: Sequence[str], *, privileged: bool = False, log: "Path | None" = None
    ) -> int:
        """Run *argv* showing its output as it comes (also into *log*); return its exit status."""
        ...


TIMED_OUT = 124
"""The status of a command the shell killed for running past its limit, as ``timeout`` gives it."""


def _text(value: "str | bytes | None") -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else value.decode("utf-8", errors="replace")


def _status(returncode: int) -> int:
    """Return *returncode* as a shell reports it: a signal's negative number becomes 128 + it."""
    return 128 - returncode if returncode < 0 else returncode


class RealShell:
    """Run commands for real; ``privileged`` ones go through ``sudo`` unless this is root."""

    def __init__(self, sudo: "tuple[str, ...]" = ("sudo", "-E")) -> None:
        self._sudo = sudo

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        privileged: bool = False,
        timeout_s: "float | None" = None,
    ) -> "subprocess.CompletedProcess[str]":
        """Run *argv*; see :class:`Shell`. Output that is not UTF-8 is decoded with replacement."""
        full = [*(self._sudo if privileged else ()), *argv]
        try:
            done = subprocess.run(  # noqa: S603 -- argv built here, no shell
                full,
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            done = subprocess.CompletedProcess(
                full,
                TIMED_OUT,
                _text(exc.stdout),
                _text(exc.stderr) + f"timed out after {timeout_s:g} s\n",
            )
        if check and done.returncode != 0:
            said = f"{done.stdout}{done.stderr}".rstrip()
            raise BedError(
                f"`{' '.join(full)}` failed ({done.returncode}):\n{said}",
                stdout=done.stdout,
                stderr=done.stderr,
            )
        return done

    def stream(
        self, argv: Sequence[str], *, privileged: bool = False, log: "Path | None" = None
    ) -> int:
        """Run *argv* showing its output as it comes; see :class:`Shell`.

        Output and errors are one stream, copied to this process's stdout and to *log*. A command
        ended by a signal answers 128 plus the signal number, as a shell reports it.
        """
        full = [*(self._sudo if privileged else ()), *argv]
        if log is None:
            return _status(subprocess.run(full, cwd=ROOT, check=False).returncode)  # noqa: S603
        log.parent.mkdir(parents=True, exist_ok=True)
        with (
            log.open("wb") as kept,
            subprocess.Popen(  # noqa: S603 -- argv built here, no shell
                full, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            ) as child,
        ):
            piped = cast("BufferedReader", child.stdout)
            for chunk in iter(lambda: piped.read1(65536), b""):
                kept.write(chunk)
                kept.flush()
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
            return _status(child.wait())


@dataclass(frozen=True)
class Network:
    """One Docker network of the bed: its name, bridge, interface in a host and subnet."""

    kind: str
    name: str
    bridge: str
    ifname: str
    subnet: str
    runner_ip: "str | None"


def networks(table: "dict[str, Any]") -> "list[Network]":
    """Return the bed's three networks, NAT first.

    The NAT network carries ``gw-priority`` (see :func:`container_command`), so the default route
    is eth0 as on the VMs, whatever order Docker attaches the interfaces in.
    """
    bed = table["bed"]
    return [
        Network(
            kind,
            f"otto-bed-{kind}",
            f"otto-bed-{kind}",
            bed[f"{kind}_if"],
            bed[f"{kind}_subnet"],
            bed.get(f"runner_{kind}_ip"),
        )
        for kind in ("nat", "mgmt", "data")
    ]


def hosts_of(table: "dict[str, Any]", labs: str) -> "dict[str, dict[str, Any]]":
    """Return the rows of hosts.json whose group is the lab *labs*, by host id."""
    chosen = {key: row for key, row in table["host"].items() if row["group"] == labs}
    if not chosen:
        raise BedError(f"hosts.json has no host in the group {labs!r}")
    return chosen


def network_commands(table: "dict[str, Any]") -> "list[list[str]]":
    """Return the ``docker network create`` commands, one per network."""
    return [
        [
            "docker",
            "network",
            "create",
            "--subnet",
            net.subnet,
            "-o",
            f"{BRIDGE_OPT}={net.bridge}",
            net.name,
        ]
        for net in networks(table)
    ]


def container_command(table: "dict[str, Any]", key: str, image: str) -> "list[str]":
    """Return the ``docker run`` command of host *key*.

    Privileged with a private cgroup namespace and its own docker and containerd state
    (systemd, the docker daemon and its containers run inside), forwarding off so that the
    inner Docker sets its own firewall policy, and each network under its interface name at
    the host's address.
    """
    row = table["host"][key]
    addresses = {"mgmt": row["mgmt_ip"], "data": row["data_ip"]}
    argv = [
        "docker",
        "run",
        "-d",
        "--privileged",
        "--sysctl",
        "net.ipv4.ip_forward=0",
        "--cgroupns=private",
        "--tmpfs",
        "/run",
        "-v",
        "/var/lib/docker",
        "-v",
        "/var/lib/containerd",
    ]
    for net in networks(table):
        option = f"name={net.name}"
        if net.kind in addresses:
            option += f",ip={addresses[net.kind]}"
        if net.kind == "nat":
            option += f",gw-priority={NAT_GW_PRIORITY}"
        argv += ["--network", f"{option},driver-opt={IFNAME_OPT}={net.ifname}"]
    return [*argv, "--name", row["name"], "--hostname", row["name"], image]


def interface_addresses(text: str) -> "dict[str, str]":
    """Return interface name -> address with prefix from ``ip -o -4 addr show scope global``."""
    return dict(_ADDRESS.findall(text))


def _check_interfaces(shell: Shell, table: "dict[str, Any]", key: str) -> None:
    """Refuse a host whose interface names or addresses are not the bed's."""
    row = table["host"][key]
    bed = table["bed"]
    found = interface_addresses(
        shell.run(
            ["docker", "exec", row["name"], "ip", "-o", "-4", "addr", "show", "scope", "global"]
        ).stdout
    )
    for ifname, ip, subnet in (
        (bed["mgmt_if"], row["mgmt_ip"], bed["mgmt_subnet"]),
        (bed["data_if"], row["data_ip"], bed["data_subnet"]),
    ):
        want = f"{ip}/{subnet.split('/')[1]}"
        if found.get(ifname) != want:
            raise BedError(
                f"{row['name']}: {ifname} should be {want}; its interfaces are {found or 'none'}"
            )
    nat_if, nat_subnet = bed["nat_if"], ipaddress.ip_network(bed["nat_subnet"])
    nat = found.get(nat_if, "")
    if not nat or ipaddress.ip_interface(nat).ip not in nat_subnet:
        raise BedError(
            f"{row['name']}: {nat_if} should be an address in {nat_subnet}; "
            f"its interfaces are {found or 'none'}"
        )


def _role_state(shell: Shell, name: str) -> str:
    """Return the roles unit's ActiveState in container *name* ('' while it cannot be asked)."""
    done = shell.run(
        ["docker", "exec", name, "systemctl", "show", "-p", "ActiveState", ROLES_UNIT], check=False
    )
    line = done.stdout.strip()
    return line.partition("=")[2] if done.returncode == 0 and "=" in line else ""


def _journal(shell: Shell, name: str) -> str:
    return shell.run(
        ["docker", "exec", name, "journalctl", "-u", ROLES_UNIT, "--no-pager", "-o", "cat"],
        check=False,
    ).stdout


def _stopped_at(shell: Shell, name: str) -> str:
    """Return the last step the roles unit of *name* announced, as ``role verb``."""
    steps = _STEP.findall(_journal(shell, name))
    return " ".join(steps[-1]) if steps else "before its first role"


def wait_for_roles(
    shell: Shell, names: Sequence[str], *, timeout_s: float = ROLES_TIMEOUT_S, poll_s: float = 2
) -> None:
    """Wait until every container's roles unit is ``active``.

    Raises:
        BedError: a unit is ``failed`` (with that host's journal), or the time ran out (naming
            each host still running and the role it is in).
    """
    pending = list(names)

    def done() -> bool:
        for name in list(pending):
            state = _role_state(shell, name)
            if state == "failed":
                raise BedError(
                    f"{name}: {ROLES_UNIT} failed, at {_stopped_at(shell, name)}:\n"
                    f"{_journal(shell, name)}"
                )
            if state == "active":
                pending.remove(name)
        return not pending

    def message() -> str:
        return f"{timeout_s:g} s passed and these hosts had not finished their roles: " + ", ".join(
            f"{name} (at {_stopped_at(shell, name)})" for name in pending
        )

    try:
        wait_for(done, timeout_s, interval=poll_s, on_timeout=message)
    except WaitTimeoutError as exc:
        raise BedError(str(exc)) from exc


def up(
    shell: Shell,
    *,
    timeout_s: float = ROLES_TIMEOUT_S,
    poll_s: float = 2,
) -> None:
    """Bring the bed up: see the module docstring for the order."""
    table = hosts_table.read_hosts()
    chosen = hosts_of(table, LAB)
    shell.run(BUILD)
    for module in MODULES:
        shell.run(["modprobe", module], privileged=True)
    for command in network_commands(table):
        shell.run(command)
    for net in networks(table):
        if net.runner_ip:
            prefix = net.subnet.split("/")[1]
            shell.run(
                ["ip", "addr", "add", f"{net.runner_ip}/{prefix}", "dev", net.bridge],
                privileged=True,
            )
    names = {key: row["name"] for key, row in chosen.items()}
    for key in chosen:
        shell.run(container_command(table, key, IMAGE_TAG))
    for key in chosen:
        _check_interfaces(shell, table, key)
    wait_for_roles(shell, list(names.values()), timeout_s=timeout_s, poll_s=poll_s)
    shell.run([sys.executable, "scripts/lab_health.py", "--labs", LAB])


def down(shell: Shell) -> None:
    """Remove the containers (and their volumes) and the networks; what is absent is skipped."""
    table = hosts_table.read_hosts()
    for row in hosts_of(table, LAB).values():
        shell.run(["docker", "rm", "-f", "-v", row["name"]], check=False)
    for net in networks(table):
        shell.run(["docker", "network", "rm", net.name], check=False)


def _save(shell: Shell, path: Path, argv: "list[str]") -> None:
    """Write what *argv* printed, its errors and its status to *path*; never raise.

    The command has :data:`DIAGNOSTIC_TIMEOUT_S`; one that overruns is saved with status 124.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    done = shell.run(argv, check=False, timeout_s=DIAGNOSTIC_TIMEOUT_S)
    path.write_text(
        f"$ {' '.join(argv)}\n{done.stdout}{done.stderr}[exit {done.returncode}]\n",
        encoding="utf-8",
    )


def diagnostics(shell: Shell, out: Path) -> None:
    """Save, per host and for the runner, what explains a failed run, under *out*.

    The runner's own come first, since a wedged host costs time. Per host: the boot journal, every
    process with what it waits for, failed units, the container's own log, addresses, peak memory
    and disk.
    Nothing here opens a host's console or logs in over its serial line.
    """
    _save(shell, out / "runner" / "ip-addr.txt", ["ip", "addr"])
    _save(shell, out / "runner" / "ip-route.txt", ["ip", "route"])
    _save(shell, out / "runner" / "memory.txt", ["free", "-m"])
    _save(shell, out / "runner" / "disk.txt", ["df", "-h"])
    _save(shell, out / "runner" / "docker-ps.txt", ["docker", "ps", "-a"])
    _save(shell, out / "runner" / "dmesg.txt", ["sudo", "-n", "dmesg", "-T"])
    table = hosts_table.read_hosts()
    for row in hosts_of(table, LAB).values():
        name, where = row["name"], out / row["name"]

        def inside(*cmd: str, name: str = name) -> "list[str]":
            return ["docker", "exec", name, *cmd]

        _save(shell, where / "journal.txt", inside("journalctl", "-b", "--no-pager"))
        _save(
            shell,
            where / "processes.txt",
            inside("ps", "-eo", "pid,ppid,stat,wchan:30,etime,args", "--forest"),
        )
        _save(shell, where / "failed-units.txt", inside("systemctl", "--failed", "--no-pager"))
        _save(shell, where / "docker-logs.txt", ["docker", "logs", name])
        _save(shell, where / "ip-addr.txt", inside("ip", "addr"))
        _save(shell, where / "ip-route.txt", inside("ip", "route"))
        _save(
            shell,
            where / "memory.txt",
            inside("cat", "/sys/fs/cgroup/memory.peak", "/sys/fs/cgroup/memory.current"),
        )
        _save(shell, where / "disk.txt", inside("df", "-h"))


@dataclass(frozen=True)
class Need:
    """One thing the runner needs before pytest: how to find it, and the apt package for it."""

    name: str
    found: "Callable[[], bool]"
    package: "str | None"


def needs(
    root: Path = ROOT,
    *,
    which: "Callable[[str], str | None]" = shutil.which,
    exists: "Callable[[str], bool]" = lambda path: Path(path).exists(),
) -> "list[Need]":
    """Return every need of the unix bed's runner; *which* and *exists* answer for the machine."""
    found: "list[Need]" = []
    for version in GCC_VERSIONS:
        found.append(
            Need(f"gcc-{version}", lambda v=version: bool(which(f"gcc-{v}")), f"gcc-{version}")
        )
        found.append(
            Need(f"gcov-{version}", lambda v=version: bool(which(f"gcov-{v}")), f"gcc-{version}")
        )
    for tool, package in (
        ("clang", "clang"),
        ("llvm-cov", "llvm"),
        ("lcov", "lcov"),
        ("cmake", "cmake"),
        ("g++-13", "g++-13"),
        ("sshpass", "sshpass"),
        ("docker", None),
    ):
        found.append(Need(tool, lambda t=tool: bool(which(t)), package))
    found.append(Need("GoogleTest", lambda: exists("/usr/include/gtest/gtest.h"), "libgtest-dev"))
    found.append(Need("the built coverage web app", lambda: exists(str(root / COVAPP)), None))
    return found


def missing(found: "Sequence[Need]") -> "list[Need]":
    """Return the needs of *found* that are not met."""
    return [need for need in found if not need.found()]


def preflight(found: "Sequence[Need]") -> int:
    """Print every need that is missing, one a line; return 1 if any, else 0."""
    absent = missing(found)
    for need in absent:
        how = f"apt: {need.package}" if need.package else "not installed by apt"
        print(f"missing: {need.name} ({how})", file=sys.stderr)
    return 1 if absent else 0


def setup(shell: Shell, found: "Sequence[Need]") -> None:
    """Install the apt packages of the missing needs, then build the coverage web app if absent.

    What the hostless setup already installed (gcc-11, clang, llvm) is found and left alone.
    """
    absent = missing(found)
    packages = sorted({need.package for need in absent if need.package})
    if packages:
        shell.run(["scripts/ci_apt_install.sh", *packages])
    if any(need.name == "the built coverage web app" for need in absent):
        shell.run(["make", COVAPP])


DOCKER_INIT = "/usr/libexec/docker/docker-init"
"""Where Docker's own init lives when it is not on PATH."""


def isolated_command(
    command: Sequence[str], *, user: str, path: str, home: str, init: str
) -> "list[str]":
    """Return *command* wrapped to run in its own PID namespace as *user*.

    ``unshare`` needs root (the caller runs it privileged); *init* is PID 1 of the namespace
    and reaps what the command leaves behind; ``--kill-child`` ends the namespace with the
    command. Inside, ``sudo -u`` goes back to the runner's user, with its ``PATH`` and ``HOME``,
    which ``sudo`` would otherwise replace, and ``env -u`` drops what a lane never inherits
    (``PYTEST_ADDOPTS`` and the rest of ``scripts.gate_tip.LANE_KNOBS``, the gate's own list).
    """
    return [
        "unshare",
        "--pid",
        "--fork",
        "--mount-proc",
        "--kill-child",
        init,
        "--",
        "sudo",
        "-E",
        "-u",
        user,
        "env",
        *(arg for knob in LANE_KNOBS for arg in ("-u", knob)),
        f"PATH={path}",
        f"HOME={home}",
        *command,
    ]


def run(
    shell: Shell, command: Sequence[str], *, init: "str | None" = None, log: "Path | None" = None
) -> int:
    """Run *command* (a lane) in a PID namespace of its own; return its exit status.

    The output goes to the screen and, when *log* is given, to that file as well.
    """
    if not command:
        raise BedError("run needs a command: runner_bed run -- COMMAND...")
    wrapped = isolated_command(
        command,
        user=getpass.getuser(),
        path=os.environ.get("PATH", ""),
        home=os.environ.get("HOME", ""),
        init=init or shutil.which("docker-init") or DOCKER_INIT,
    )
    return shell.stream(wrapped, privileged=True, log=log)


def main(argv: "list[str] | None" = None) -> int:
    """Run the command line; return its exit status."""
    parser = argparse.ArgumentParser(prog="runner_bed", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("up", "preflight", "down", "setup"):
        sub.add_parser(name)
    sub.add_parser("diagnostics").add_argument("--out", type=Path, required=True)
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--log", type=Path)
    run_parser.add_argument("words", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    shell = RealShell()
    try:
        if args.command == "up":
            up(shell)
        elif args.command == "down":
            down(shell)
        elif args.command == "diagnostics":
            diagnostics(shell, args.out)
        elif args.command == "run":
            return run(
                shell,
                args.words[1:] if args.words[:1] == ["--"] else args.words,
                log=args.log,
            )
        elif args.command == "setup":
            setup(shell, needs())
            return preflight(needs())
        else:
            return preflight(needs())
    except BedError as exc:
        print(f"runner_bed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
