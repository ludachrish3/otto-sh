"""Bring the lab bed's hosts up on a GitHub runner, check them, and read them when they fail.

The runner plays the dev VM: it runs pytest and answers as ``10.10.200.100``. ``test1`` to
``test4`` are containers of the images of ``scripts/bed/image/`` on three Docker networks,
at the bed's addresses, with every name and address read from ``scripts/bed/hosts.json``.

``up`` and ``diagnostics`` read ``BED_LABS`` (a comma list of labs, ``unix`` when unset), the view
of the bed this run has, and work on the hosts the view holds and the hosts its guests hop through
(``scripts.bed.guest_scripts.bed_view``, which reads the lab file through
``scripts._lab_document``; a view that holds guests no guest script serves is refused, naming
them). ``down`` removes every host of hosts.json, whatever the view.
A view that holds guests brings them up too: the BusyBox guests inside ``test1``, the Zephyr and
reboot guests inside ``test4``, the kernel-module guests inside ``test1`` and ``test2``, each
started by its guest script of ``scripts/bed/guests/`` when the container boots. The old-kernel
guests inside ``test1`` are only installed there: the tests start each one when they need it.

Run it under uv, from the checkout, because it imports otto (``otto.utils.wait_for``) and the
bed's own scripts: ``uv run python -m scripts.bed.runner_bed <command>``, with the commands
``setup``, ``preflight``, ``up``, ``down``, ``diagnostics`` and ``run``. The sequence a job (or a
person) runs is in docs/contributing.md, "The bed on GitHub".

``up [--firmware DIR] [--images DIR] [--guest-files DIR] [--ready]`` gets the image targets the view
needs, each once: with ``--ready`` from the bed's package first (``scripts/bed/ready_images.py``:
what ``main`` published and signed for the checkout's key, all images under one limit), and
otherwise, or when that gives none, built from the checkout (``target_of`` chooses a host's from
its roles and guest scripts: ``host`` for test1 to test3, ``busybox`` for test1 with its guests,
``modules`` for a host with a kernel-module guest (BusyBox beside it, so test1 can run both),
``kmodcov`` for test1 with the old-kernel guests,
``zephyr`` for test4 when it runs the Zephyr guests and ``chaos`` when it does not: both have no
role, and only ``zephyr`` holds the SDK's qemu, which its build reads from ``--firmware DIR``,
never from the network), loads the kernel modules, makes the networks, starts the containers (each
from its own target's image, with a run file mounted: its host id and its guest scripts, then the
accelerator and what its guest scripts are told), checks that every interface (eth0 to eth2) has
its name and an address in its network,
waits for every host's roles to finish (``otto-bed.service`` is ``active``; a role includes the
docker host's image pulls and the guest scripts' installs; ``failed`` ends the wait at once, with
that host's journal), waits for every guest that starts with the bed (all but the old-kernel
guests, ``GuestScript.on_demand``) to answer (a login or shell prompt, a finished
cloud-init, an SNMP answer; an Ubuntu guest whose unit fails or restarts, or whose console says
``Kernel panic``, ends the wait at once, with that console) and runs ``scripts/lab_health.py``. A
view with Zephyr guests needs ``--firmware DIR``: the firmware job's output, checked by
``zephyr_build.sh verify`` before anything starts, given to the image build and mounted read-only
where ``zephyr.sh`` looks for it. ``--images DIR`` is the base-images job's output
(``scripts/bed/base_images.py``): before anything is built it is verified and served by a plain
registry on the runner, which the runner's Docker and each container's Docker have as their mirror,
so Docker Hub is asked only for a name the directory lacks. A view with guests that download files
when they start (the BusyBox kernel and dropbear, the cloud image of the reboot guest and of the
kernel-module guests) needs ``--guest-files DIR``, the guest-files job's output
(``scripts/bed/guest_files.py``): it is verified before anything starts and mounted read-only where
those guest scripts look for it, and they take every such file from it and download nothing. The
old-kernel guests of one named kernel take the same option, with the directory of that kernel's
files (``guest_files fill --kernel``); without it their container downloads its guests' images.
``setup`` returns ``preflight``'s status, so there is no separate preflight step. ``diagnostics``
never opens a console: the console server is single-client, and a read would take the test's place,
and every command it runs has a time limit.

``up`` also reads ``BED_COPIES`` (``element=count``: ``scripts/bed/guest_copies.py``), asks the
guest's script for the copies in its host's run file, and waits for and watches every copy. And it
reads ``BED_KMODCOV_KERNEL``, the one kernel whose old-kernel guests the bed installs (empty: every
one), and names it in the run file of the host that has them and in the bed file. ``run`` reads it
too: a lane of one old kernel starts only on the bed of that kernel, with guests on KVM.

``up``'s last act is to write :data:`BED_FILE` (``scripts/bed/bed_file.py``), what the tests are
told about this bed; ``up`` removes it before anything else, and so does ``down``.

``run [--log FILE] -- COMMAND...`` gives the command that file's path as ``OTTO_BED_FILE`` and,
after it, reads the unit of every start noted there: one that ended or is in another start than the
one ``up`` left, or whose state cannot be read, fails the step whatever the command returned. It
runs a lane in a PID namespace of its own, copies its output to the screen and to FILE, and returns
the command's own exit status (a signal is 128 plus its number), so the workflow needs no pipe to
keep a red lane red. The namespace has two measured reasons. The bed reap counts every process that
is not the run's own; on a runner without a namespace it counts the runner's agent and refuses to go
on. And otto on ``local`` lists the machine's processes: without a namespace it sees the containers'
processes, tries to stop the tunnels in them, and fails (#2328). In the namespace the command sees
only its own processes, with ``docker-init`` as PID 1 to reap them, and runs again as the runner's
user.
"""

import argparse
import asyncio
import contextlib
import getpass
import ipaddress
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path
from typing import Any, Protocol, cast

from otto.host.option_specs import SnmpOptionsSpec
from otto.host.survey.snmp_check import check_snmp
from otto.host.survey.verdict import SNMP_RETRIES, SNMP_TIMEOUT_S
from otto.utils import WaitTimeoutError, wait_for
from scripts._lab_document import lab_names, resolve_labs
from scripts.bed import bed_file, guest_copies, ubuntu_ready, zephyr_guests
from scripts.bed import guest_scripts as guest_view
from scripts.bed import hosts as hosts_table
from scripts.bed.common import BedError
from scripts.bed.guest_scripts import BedView, ViewGuest
from scripts.bed.registry import Package
from scripts.build_busybox_guest_images import bed_copies, first_copy
from scripts.gate_tip import LANE_KNOBS
from scripts.lab_health import (
    CONSOLE_PROBE,
    DEFAULT_HOSTS,
    GUEST_UNIT_GLOBS_BY_LAB,
    console_state_probe,
    console_target,
    guest_unit_globs,
)
from scripts.process_group import UndrainedError, drain_after_kill
from scripts.render_chaos_guest_seed import ACCELS, UbuntuGuest
from scripts.render_chaos_guest_seed import GUESTS as UBUNTU_GUESTS
from tests._fixtures import kmodcov_guests

ROOT = Path(__file__).resolve().parents[2]

LAB = "unix"
"""The lab a run's view is when ``BED_LABS`` is not set."""
LAB_FILE = ROOT / DEFAULT_HOSTS
"""The cell's lab file: the Makefile's ``LAB_FILE``."""
IMAGE_REPOSITORY = "otto-bed"
BED_DOCKERFILE = "scripts/bed/image/Dockerfile"
"""The Dockerfile the bed's images are built from, relative to the checkout."""
REGISTRY_CONTAINER = "otto-bed-registry"
"""The runner's registry, which serves the base images (``scripts/bed/base_images.py``)."""
MIRROR_PORT = 5000
DAEMON_JSON = "/etc/docker/daemon.json"
"""The runner's Docker configuration, which names its registry mirror."""


@dataclass(frozen=True)
class Target:
    """One image target of ``scripts/bed/image/Dockerfile`` and the hosts it serves."""

    name: str
    roles: bool
    """Whether it holds every role's packages: a host with roles in hosts.json needs them, and
    one with none must not have them (test4 runs no Docker, MySQL or ser2net: the bed reap
    reads a host that has the docker command as a docker host)."""
    scripts: "frozenset[str]"
    """The guest scripts whose files and packages it holds; a host runs these or fewer."""
    firmware: bool = False
    """Whether its image is built from the firmware job's directory (the SDK's qemu is in it)."""


TARGETS = (
    Target("host", True, frozenset()),
    Target("busybox", True, frozenset({"busybox"})),
    Target("modules", True, frozenset({"busybox", "ubuntu_modules"})),
    Target("kmodcov", True, frozenset({"kmodcov"})),
    Target("chaos", False, frozenset({"chaos"})),
    Target("zephyr", False, frozenset({"zephyr", "chaos"}), firmware=True),
)
"""Every image target a host's container can be made from, in the order the first that serves a
host is chosen. ``base`` (what every host has) is the Dockerfile's own and serves none. ``modules``
comes after ``busybox``, so a view that names no module guest chooses what it always did.
``kmodcov`` holds no other guest's files: its jobs run on the old-kernel guests alone. ``chaos``
comes before ``zephyr``, so test4 without a Zephyr guest gets the image with no Zephyr qemu in it,
and the two images have two tags."""


def target_of(key: str, row: "dict[str, Any]", scripts: "Sequence[str]") -> Target:
    """Return THE target host *key* (its hosts.json row) runs from, given its guest *scripts*.

    The rule reads the host's roles and scripts, never its name.

    Raises:
        BedError: No target holds exactly that combination of roles and guest scripts.
    """
    for target in TARGETS:
        if target.roles == bool(row["roles"]) and set(scripts) <= target.scripts:
            return target
    raise BedError(
        f"no image target serves {key}: roles {' '.join(row['roles']) or '(none)'}, "
        f"guest scripts {' '.join(scripts) or '(none)'}"
    )


def image_tag(target: Target) -> str:
    """Return the local name of the image of *target*."""
    return f"{IMAGE_REPOSITORY}:runner-{target.name}"


def build_command(
    target: Target, firmware: "Path | None" = None, labels: "Mapping[str, str] | None" = None
) -> "list[str]":
    """Return the one command that makes the image of *target*, from the checkout.

    A job with no ready-made image (``scripts/bed/ready_images.py``, which ``up --ready`` asks
    first) builds it from its own checkout, about a minute on a runner for ``host``. A target
    built from the firmware job's directory (*firmware*) is given it as the build context
    ``firmware``, which the Dockerfile reads the SDK's qemu from. Each of *labels* is a
    ``--label`` of the image.

    Raises:
        BedError: *target* needs the firmware directory and none is given, or one is given that
            it does not use.
    """
    if target.firmware != (firmware is not None):
        raise BedError(
            f"the {target.name} image is built "
            f"{'from' if target.firmware else 'without'} the firmware directory"
        )
    context = ["--build-context", f"firmware={firmware}"] if firmware is not None else []
    label = [
        word for name, value in (labels or {}).items() for word in ("--label", f"{name}={value}")
    ]
    return [
        "docker",
        "build",
        "--file",
        BED_DOCKERFILE,
        "--target",
        target.name,
        *context,
        *label,
        "--tag",
        image_tag(target),
        ".",
    ]


RUN_FILE = "/etc/otto-bed/run"
"""Where a container finds its run file (``scripts/bed/image/boot.sh`` reads it)."""
RUN_DIR = ROOT / "reports" / "bed" / "run"
"""Where the runner writes the run files it mounts, one per host."""
BED_FILE = RUN_DIR / "bed.json"
"""What the bed tells the tests about its guests (``bed_file.BedFile``): there from the end of
a successful ``up`` until the next ``up`` or ``down``."""
QUEUE_LENGTH = "1000"
"""The transmit queue length of the lab VMs' network cards: the kernel's default for Ethernet."""
MODULES = ("sch_netem", "sch_prio", "cls_u32", "8021q", "tun")
"""The kernel modules the link-impairment, VLAN and tunnel tests need on the runner."""
BED_ROOT = "/opt/otto-bed"
"""Where a host's image has the bed's scripts."""

CPUINFO = Path("/proc/cpuinfo")

ROLES_UNIT = "otto-bed.service"
ROLES_TIMEOUT_S = 300
"""How long every host's roles may take: 5 to 9 s measured on a runner, the pulls of ``images``
included; the rest is room for a slow registry. ``otto-bed.service``'s own start timeout is
900 s, so this ends the wait first, naming each host and the role it is in; a failed pull ends it
sooner, naming the image."""
GUEST_SETUP_TIMEOUT_S = 960
"""How long the roles may take when the view holds guests: ``otto-bed.service`` runs their guest
scripts, which build the BusyBox images and take the reboot guest's 600 MB image from the
guest-files directory. The unit's own start timeout (900 s) ends first, with that host's journal."""
DIAGNOSTIC_TIMEOUT_S = 10
"""How long one diagnostic command may run: a wedged host, whose every command overruns, must
leave time for the others within the step's limit in bed.yml."""
GUESTS_TIMEOUT_S = 300
"""How long every guest may take to answer after the roles are done. The slowest measured on a
runner is the reboot guest's first boot, which runs cloud-init; the rest is room."""
EMULATED_GUESTS_TIMEOUT_S = 600
"""The same wait when the guests are emulated (``BED_ACCEL=tcg``): twice the slowest first boot
measured, since a guest under TCG runs cloud-init on a machine with no KVM."""
GUEST_PROBE_TIMEOUT_S = 15
"""How long one readiness command may run, as the shell sees it."""
PROBE_LIMIT_S = 12
"""How long a console probe may run inside its container, under ``timeout``: a console serves one
client (#1375), so a probe the runner abandons must not go on holding it. The probe itself holds
the console about 5 s."""
CLOUD_INIT_DONE = ubuntu_ready.CLOUD_INIT_DONE
"""What cloud-init prints to the console when it is done, a ``grep`` pattern."""
_CONSOLE_READY = re.compile(r"OK (?:login|\d+)")
"""What ``lab_health``'s console probe prints for a guest at its login prompt, or whose Zephyr shell
answered with an uptime."""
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


class Shell(Protocol):
    """What the commands run through: one call per command, so a test can record them."""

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
        """Run *argv* in the checkout; raise :class:`BedError` on failure when *check*.

        A command still running after *timeout_s* is killed and answers status 124; with
        *end_all*, all that it started is killed with it, and is gone when this returns. *env* is
        variables for this command on top of the inherited ones.
        """
        ...

    def stream(
        self,
        argv: Sequence[str],
        *,
        privileged: bool = False,
        log: "Path | None" = None,
        environment: "Mapping[str, str] | None" = None,
    ) -> int:
        """Run *argv* showing its output as it comes (also into *log*); return its exit status.

        *environment*, when given, is the whole environment of the command, and nothing is
        inherited: the one way to take a variable away.
        """
        ...


TIMED_OUT = 124
"""The status of a command the shell killed for running past its limit, as ``timeout`` gives it."""


def _text(value: "str | bytes | None") -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else value.decode("utf-8", errors="replace")


def require_new_directory(out: Path) -> None:
    """Refuse *out* unless it is absent or empty: a fill of the bed's caches needs a new one.

    Raises:
        BedError: *out* holds something.
    """
    if out.exists() and any(out.iterdir()):
        raise BedError(f"{out} is not empty: a fill needs a new directory")


def hand_back(shell: Shell, out: Path) -> None:
    """Give the tree *out*, which a privileged command wrote into, to the user that runs this."""
    owner = f"{os.getuid()}:{os.getgid()}"
    shell.run(["chown", "-R", owner, str(out.resolve())], privileged=True)


def _status(returncode: int) -> int:
    """Return *returncode* as a shell reports it: a signal's negative number becomes 128 + it."""
    return 128 - returncode if returncode < 0 else returncode


def _kill(child: "subprocess.Popen[str]", *, all_of_it: bool) -> None:
    """Kill *child*, or the group that it leads, and return when that is gone.

    Raises:
        BedError: something of the group is still there after the time that a kill may take.
    """
    if not all_of_it:
        child.kill()
        child.wait()
        return
    try:
        drain_after_kill(child)
    except UndrainedError as exc:
        raise BedError(str(exc)) from exc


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
        end_all: bool = False,
        env: "Mapping[str, str] | None" = None,
    ) -> "subprocess.CompletedProcess[str]":
        """Run *argv*; see :class:`Shell`. Output that is not UTF-8 is decoded with replacement.

        With *end_all* the command leads a process group, which is killed at the limit and at an
        interrupt (the terminal's does not reach it), and empty on return. A command in it that is
        run with *end_all* too would lead a group of its own and be missed.
        """
        full = [*(self._sudo if privileged else ()), *argv]
        with subprocess.Popen(  # noqa: S603 -- argv built here, no shell
            full,
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, **env} if env else None,
            start_new_session=end_all,
        ) as child:
            try:
                stdout, stderr = child.communicate(timeout=timeout_s)
                status = child.returncode
            except subprocess.TimeoutExpired as exc:
                _kill(child, all_of_it=end_all)
                stdout = _text(exc.stdout)
                stderr = _text(exc.stderr) + f"timed out after {timeout_s:g} s\n"
                status = TIMED_OUT
            except BaseException:
                with contextlib.suppress(BedError):  # an interrupt stays one
                    _kill(child, all_of_it=end_all)
                raise
        done = subprocess.CompletedProcess(full, status, stdout, stderr)
        if check and done.returncode != 0:
            said = f"{done.stdout}{done.stderr}".rstrip()
            raise BedError(
                f"`{' '.join(full)}` failed ({done.returncode}):\n{said}",
                stdout=done.stdout,
                stderr=done.stderr,
            )
        return done

    def stream(
        self,
        argv: Sequence[str],
        *,
        privileged: bool = False,
        log: "Path | None" = None,
        environment: "Mapping[str, str] | None" = None,
    ) -> int:
        """Run *argv* showing its output as it comes; see :class:`Shell`.

        Output and errors are one stream, copied to this process's stdout and to *log*. A command
        ended by a signal answers 128 plus the signal number, as a shell reports it.
        """
        full = [*(self._sudo if privileged else ()), *argv]
        if log is None:
            return _status(
                subprocess.run(full, cwd=ROOT, check=False, env=environment).returncode  # noqa: S603
            )
        log.parent.mkdir(parents=True, exist_ok=True)
        with (
            log.open("wb") as kept,
            subprocess.Popen(  # noqa: S603 -- argv built here, no shell
                full,
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=environment,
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


def view_labs(environ: "Mapping[str, str]" = os.environ) -> "list[str]":
    """Return the labs of this run's view: ``BED_LABS``, or :data:`LAB` when it is not set.

    Raises:
        BedError: The lab file does not declare a lab the view names.
    """
    from otto.labs.errors import LabRepositoryError

    raw = environ.get("BED_LABS", "")
    try:
        return resolve_labs(LAB_FILE, lab_names(raw) if raw else [LAB])
    except LabRepositoryError as exc:
        raise BedError(str(exc)) from exc


def asked_copies() -> "dict[str, tuple[guest_copies.Copy, ...]]":
    """Return the copies ``BED_COPIES`` of the environment asks for, per guest.

    Raises:
        BedError: The value is refused (``build_busybox_guest_images.bed_copies``).
    """
    try:
        return bed_copies(os.environ.get("BED_COPIES", ""))
    except ValueError as exc:
        raise BedError(f"BED_COPIES: {exc}") from exc


def _with_copies(view: BedView) -> BedView:
    """Return *view* with each guest that has a unit as one guest per copy, its entry laid over.

    Raises:
        BedError: ``BED_COPIES`` names a guest that the view has no copies of to give, or an entry
            cannot be laid over.
    """
    asked = asked_copies()
    guests: "list[ViewGuest]" = []
    given: "set[str]" = set()
    for guest in view.guests:
        if not guest.row.unit:
            guests.append(guest)
            continue
        element = str(guest.entry.get("element"))
        try:
            copies = asked.get(element) or (first_copy(element),)
            guests += [
                ViewGuest(guest.script, guest.hop, guest_copies.overlay(guest.entry, one), one)
                for one in copies
            ]
        except ValueError as exc:
            raise BedError(str(exc)) from exc
        given.add(element)
    unknown = [element for element in asked if element not in given]
    if unknown:
        raise BedError(f"BED_COPIES names {', '.join(unknown)}, no guest of the view with copies")
    return BedView(view.hosts, tuple(guests), view.unserved)


def bed_view(labs: "list[str]") -> BedView:
    """Return what the view *labs* brings up: its hosts and the guests inside them.

    A guest that ``BED_COPIES`` asks copies of is one guest per copy.

    Raises:
        BedError: The lab file cannot be read for the view, or ``BED_COPIES`` cannot be served.
    """
    from otto.labs.errors import LabRepositoryError

    try:
        view = guest_view.bed_view(LAB_FILE, labs)
    except LabRepositoryError as exc:
        raise BedError(str(exc)) from exc
    if view.unserved:
        raise BedError(
            f"the view holds guests that no guest script serves: {', '.join(view.unserved)}"
        )
    return _with_copies(view)


def asked_kernel() -> str:
    """Return the kernel ``BED_KMODCOV_KERNEL`` names, or empty when it names none."""
    return os.environ.get("BED_KMODCOV_KERNEL", "")


def kernel_by_host(view: BedView) -> "dict[str, str]":
    """Return what ``BED_KMODCOV_KERNEL`` asks for, per host: the kernel whose guests it installs.

    The hosts are those that hop a guest of that kernel; with no kernel named there is none, and
    every old-kernel guest of the view is installed.

    Raises:
        BedError: The build recipe of those guests has no such kernel, or the view holds no guest
            of it.
    """
    kernel = asked_kernel()
    if not kernel:
        return {}
    try:
        wanted = kmodcov_guests.guests_of_kernel(kernel)
    except KeyError as exc:
        raise BedError(f"BED_KMODCOV_KERNEL: {exc.args[0]}") from exc
    found = {guest.hop: kernel for guest in view.guests if guest.entry.get("element") in wanted}
    if not found:
        raise BedError(f"BED_KMODCOV_KERNEL names {kernel}, and the view holds no guest of it")
    return found


def hosts_of(table: "dict[str, Any]", ids: "Collection[str]") -> "dict[str, dict[str, Any]]":
    """Return the rows of hosts.json whose id is in *ids*, by host id, in the file's order."""
    chosen = {key: row for key, row in table["host"].items() if key in ids}
    if not chosen:
        raise BedError(f"hosts.json has none of the hosts {', '.join(sorted(ids)) or '(none)'}")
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


def container_command(
    table: "dict[str, Any]",
    key: str,
    image: str,
    *,
    run_file: Path,
    firmware: "Path | None" = None,
    guest_files: "Path | None" = None,
    daemon_json: "Path | None" = None,
) -> "list[str]":
    """Return the ``docker run`` command of host *key*.

    Privileged with a private cgroup namespace and its own docker and containerd state
    (systemd, the docker daemon and its containers run inside), forwarding off so that the
    inner Docker sets its own firewall policy, and each network under its interface name at
    the host's address. *run_file* is mounted where the boot script reads it; *firmware*, for
    the host that runs the Zephyr guests, where ``zephyr.sh`` looks for the elf files, read-only;
    *guest_files*, for a host whose guest scripts download files, where they look for them
    (:func:`guest_files_mount`), read-only; *daemon_json* is the inner Docker's configuration,
    read-only, when the runner serves a mirror.
    """
    row = table["host"][key]
    addresses = {"mgmt": row["mgmt_ip"], "data": row["data_ip"]}
    argv = [
        "docker",
        "run",
        "-d",
        "--pull=never",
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
        "-v",
        f"{run_file}:{RUN_FILE}:ro",
    ]
    if firmware is not None:
        argv += ["-v", f"{firmware}:{firmware_mount()}:ro"]
    if guest_files is not None:
        argv += ["-v", f"{guest_files}:{guest_files_mount()}:ro"]
    if daemon_json is not None:
        argv += ["-v", f"{daemon_json}:{DAEMON_JSON}:ro"]
    for net in networks(table):
        option = f"name={net.name}"
        if net.kind in addresses:
            option += f",ip={addresses[net.kind]}"
        if net.kind == "nat":
            option += f",gw-priority={NAT_GW_PRIORITY}"
        argv += ["--network", f"{option},driver-opt={IFNAME_OPT}={net.ifname}"]
    return [*argv, "--name", row["name"], "--hostname", row["name"], image]


def firmware_mount() -> str:
    """Return where ``zephyr.sh`` looks for the firmware in a host: the table's own default."""
    table = zephyr_guests.read_table()
    return f"{table['install_root']}/{table['firmware_dir']}"


def guest_files_mount() -> str:
    """Return where the guest scripts look for their downloaded files in a host.

    ``guest_files_dir`` of ``hosts.json``, which ``guests/_seed.sh`` reads as text: one home.
    """
    return str(hosts_table.read_hosts()["bed"]["guest_files_dir"])


def bed_accel() -> str:
    """Return the accelerator the guests of this run ask for: ``BED_ACCEL``, ``kvm`` when unset.

    Raises:
        BedError: The value is neither ``kvm`` nor ``tcg``.
    """
    accel = os.environ.get("BED_ACCEL") or "kvm"
    if accel not in ACCELS:
        raise BedError(f"BED_ACCEL is '{accel}'; it is unset (kvm), kvm or tcg")
    return accel


def run_file_text(
    key: str,
    scripts: "Mapping[str, list[str]]",
    accel: "str | None" = None,
    copies: str = "",
    kmodcov_kernel: str = "",
    kmodcov_no_pull: bool = False,
) -> str:
    """Return the run file of host *key*: its id, then its guest scripts in run order.

    With *accel* a second line ``accel=<value>`` follows, which ``boot.sh`` exports as
    ``BED_ACCEL``; the first line keeps its form. With *copies* a line ``copies=<value>`` follows,
    exported as ``BED_COPIES``, and with *kmodcov_kernel* a line ``kmodcov_kernel=<value>``,
    exported as ``BED_KMODCOV_KERNEL``. With *kmodcov_no_pull* a line ``kmodcov_no_pull=1``,
    exported as ``OTTO_KMODCOV_NO_PULL``: the host has its old-kernel guests' files mounted, and
    downloads none.
    """
    lines = [" ".join([key, *scripts.get(key, [])])]
    if accel is not None:
        lines.append(f"accel={accel}")
    if copies:
        lines.append(f"copies={copies}")
    if kmodcov_kernel:
        lines.append(f"kmodcov_kernel={kmodcov_kernel}")
    if kmodcov_no_pull:
        lines.append("kmodcov_no_pull=1")
    return "".join(f"{line}\n" for line in lines)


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


def _give_queue_length(shell: Shell, table: "dict[str, Any]", key: str) -> None:
    """Give each of host *key*'s bed interfaces the transmit queue length of an Ethernet card.

    A container's virtual interface has length 0, which otto refuses to impair; the lab VMs' cards
    have the kernel's default for Ethernet, so the bed does too.
    """
    name = table["host"][key]["name"]
    for net in networks(table):
        shell.run(
            [
                "docker",
                "exec",
                name,
                "ip",
                "link",
                "set",
                "dev",
                net.ifname,
                "txqueuelen",
                QUEUE_LENGTH,
            ]
        )


def _role_state(shell: Shell, name: str) -> str:
    """Return the roles unit's ActiveState in container *name* ('' while it cannot be asked)."""
    done = shell.run(
        ["docker", "exec", name, "systemctl", "show", "-p", "ActiveState", ROLES_UNIT],
        check=False,
        timeout_s=DIAGNOSTIC_TIMEOUT_S,
    )
    line = done.stdout.strip()
    return line.partition("=")[2] if done.returncode == 0 and "=" in line else ""


def _journal(shell: Shell, name: str) -> str:
    return shell.run(
        ["docker", "exec", name, "journalctl", "-u", ROLES_UNIT, "--no-pager", "-o", "cat"],
        check=False,
        timeout_s=DIAGNOSTIC_TIMEOUT_S,
    ).stdout


def _stopped_at(shell: Shell, name: str) -> str:
    """Return the last step the roles unit of *name* announced, as ``role verb``."""
    steps = _STEP.findall(_journal(shell, name))
    return " ".join(steps[-1]) if steps else "before its first role"


def wait_for_roles(
    shell: Shell,
    names: Sequence[str],
    *,
    timeout_s: float = ROLES_TIMEOUT_S,
    poll_s: float = 2,
    guest_units: "Mapping[str, Sequence[str]] | None" = None,
) -> None:
    """Wait until every container's roles unit is ``active``.

    *guest_units* maps a host that runs guests to the unit globs of those guests.

    Raises:
        BedError: a unit is ``failed`` (with that host's journal and that of its guest units), or
            the time ran out (naming each host still running and the role it is in).
    """
    pending = list(names)

    def done() -> bool:
        for name in list(pending):
            state = _role_state(shell, name)
            if state == "failed":
                guests = ""
                if guest_units and name in guest_units:
                    command = _journal_command(name, guest_units[name], 25)
                    said = shell.run(command, check=False, timeout_s=DIAGNOSTIC_TIMEOUT_S).stdout
                    guests = f"\nits guest units' journal:\n{said}"
                raise BedError(
                    f"{name}: {ROLES_UNIT} failed, at {_stopped_at(shell, name)}:\n"
                    f"{_journal(shell, name)}{guests}"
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


def _guest_name(guest: ViewGuest) -> str:
    name = str(guest.entry.get("element") or guest.entry.get("name") or guest.entry["ip"])
    if guest.copy is not None and guest.copy.number > 1:
        return f"{name} (copy {guest.copy.number})"
    return name


def _snmp_answers(entry: "dict[str, Any]") -> bool:
    """Say whether the SNMP agent a guest's entry declares answers ``sysUpTime`` now.

    The check is the survey's own (``check_snmp``), with the entry's block read as otto reads it.
    A guest's agent is reached through its hop's relay, which a stale neighbour entry can make
    lose the first packets after a start: the wait that calls this asks again.
    """
    options = SnmpOptionsSpec.model_validate(entry["snmp"]).to_runtime()
    verdict = asyncio.run(
        check_snmp(
            address=options.address or entry["ip"],
            port=options.port,
            community=options.community,
            version=options.version,
            vantage="runner",
            timeout=SNMP_TIMEOUT_S,
            retries=SNMP_RETRIES,
        )
    )
    return verdict.state == "supported"


def _ubuntu_guest(guest: ViewGuest) -> UbuntuGuest:
    """Return the table's row for a cloud-image *guest*: its unit, its home, its console.

    Raises:
        BedError: The lab entry's element is no row of the table of Ubuntu guests.
    """
    element = str(guest.entry.get("element"))
    if element not in UBUNTU_GUESTS:
        raise BedError(
            f"{_guest_name(guest)} is started by {guest.script}.sh and is no row of GUESTS in "
            f"scripts/render_chaos_guest_seed.py: the bed cannot tell where its console is"
        )
    return UBUNTU_GUESTS[element]


def guest_ready(
    shell: Shell,
    table: "dict[str, Any]",
    guest: ViewGuest,
    errors: "list[str] | None" = None,
) -> bool:
    """Say whether *guest* is ready: THE one decision of a guest's readiness.

    An Ubuntu guest (``GuestScript.cloud_init``) is ready when cloud-init has printed that it
    finished to the console file of this boot, which is the one its unit writes in its hop; a
    log of an earlier boot is another file and is never read. Every other guest, when the health
    check's own console probe, dialled where the health check dials it, finds a login prompt or a
    shell that answers with its uptime and, where the lab declares an SNMP agent, the agent
    answers. A guest with a second, serial console is ready only when that listener answers too,
    at its login prompt. Nothing here is a test's retry: it is asked again until the wait's time
    is out.

    A guest is ready only when its state was read: the unit is ``active`` and the console file
    was read. A probe that failed to run (the state or the file could not be read) is no answer:
    the guest is not ready and the reason is appended to *errors*, for the time-out message. A
    console that has no such line is no error.
    """
    if guest.cloud_init:
        hop = table["host"][guest.hop]["name"]
        return ubuntu_ready.ready(
            _in_container(shell, hop), _ubuntu_guest(guest), errors, where=hop
        )
    server, address, port = console_target(guest.entry)
    probe = shell.run(
        [
            "docker",
            "exec",
            table["host"][server]["name"],
            "timeout",
            str(PROBE_LIMIT_S),
            "python3",
            "-c",
            CONSOLE_PROBE,
            address,
            str(port),
        ],
        check=False,
        timeout_s=GUEST_PROBE_TIMEOUT_S,
    )
    if not _CONSOLE_READY.fullmatch(probe.stdout.strip()):
        return False
    serial = console_state_probe(guest.entry)
    if serial is not None:
        server, script, args = serial
        answer = _in_container(shell, table["host"][server]["name"])(
            ["timeout", str(PROBE_LIMIT_S), "python3", "-c", script, *args]
        )
        if answer.stdout.split("\n", 1)[0].strip() != "AT-LOGIN":
            return False
    return "snmp" not in guest.entry or _snmp_answers(guest.entry)


def guest_failure(
    shell: Shell,
    table: "dict[str, Any]",
    guest: ViewGuest,
    errors: "list[str] | None" = None,
) -> str:
    """Return why *guest* has failed, or an empty string when nothing says it has.

    An Ubuntu guest has failed when its unit is ``failed`` or ``inactive``, when systemd has
    restarted the unit (a guest that ends is started again by a ``Restart=`` unit, and answers as
    a healthy one though what it held is gone; a restart since the start the bed made is a crash),
    or when the console of this boot says ``Kernel panic``. A command that cannot be answered says
    nothing: the wait goes on, its reason is appended to *errors*, and its own time limit ends it.
    Only the guests of a ``cloud_init`` script have such a console. A guest of a script that
    names a ``unit`` has failed when that unit has ended or restarted; any other gives an empty
    string.
    """
    if not (guest.cloud_init or guest.unit):
        return ""
    hop = table["host"][guest.hop]["name"]
    on = _in_container(shell, hop)
    if guest.cloud_init:
        return ubuntu_ready.failure(on, _ubuntu_guest(guest), errors, where=hop)
    state, error = ubuntu_ready.unit_state(on, guest.unit, hop)
    if error:
        if errors is not None:
            errors.append(error)
        return ""
    return ubuntu_ready.ended(state, guest.unit)


def _in_container(shell: Shell, container: str) -> ubuntu_ready.OnHop:
    """Return the way to the hop *container*: each command runs there under ``docker exec``."""

    def on(argv: Sequence[str]) -> ubuntu_ready.Answer:
        done = shell.run(
            ["docker", "exec", container, *argv], check=False, timeout_s=GUEST_PROBE_TIMEOUT_S
        )
        return ubuntu_ready.Answer(done.returncode, done.stdout, done.stderr)

    return on


_UNIT_TAILS = (
    'n=$1; shift; for unit in $(systemctl list-units --all --plain --no-legend "$@" | '
    'cut -d" " -f1); do echo "== $unit"; journalctl --no-pager -o cat -n "$n" -u "$unit"; done'
)
"""Prints the last lines of each unit that matches the globs, a unit at a time: one journal of them
all would let a talkative guest push the failed one's last words out."""


def _journal_command(container: str, globs: "Sequence[str]", lines: int) -> "list[str]":
    """Return the command that prints the last *lines* of each unit of *globs* in *container*.

    The one spelling of it, for a failed wait, a guest not ready and the diagnostics. *globs* is
    never empty: ``systemctl list-units`` without a pattern lists every unit of the host.
    """
    return ["docker", "exec", container, "sh", "-c", _UNIT_TAILS, "sh", str(lines), *globs]


_DEMAND_TAILS = (
    "n=$1; journalctl --no-pager -F UNIT | sort | while read -r unit; do "
    'case $unit in $2) echo "== $unit"; journalctl --no-pager -n "$n" -u "$unit" </dev/null ;; '
    "esac; done"
)
"""Prints the last lines of each unit that matches the pattern, by the names in the journal: systemd
forgets a stopped instance of a template unit, and ``list-units`` then has none of a failed test."""

_SERIAL_TAILS = 'for log in $2; do echo "== $log"; tail -n "$1" "$log"; done'


def _demand_journal_command(container: str, units: str, lines: int) -> "list[str]":
    """Return the command that prints the last *lines* of each unit of the pattern *units*."""
    return ["docker", "exec", container, "sh", "-c", _DEMAND_TAILS, "sh", str(lines), units]


def _serial_command(container: str, logs: str, lines: int) -> "list[str]":
    """Return the command that prints the last *lines* of each file of the pattern *logs*."""
    return ["docker", "exec", container, "sh", "-c", _SERIAL_TAILS, "sh", str(lines), logs]


_CONSOLE_TAILS = ubuntu_ready.CONSOLE_TAILS


def _console_command(container: str, guest: UbuntuGuest, lines: int) -> "list[str]":
    """Return the command that prints the end of every console file of *guest* in *container*."""
    return ["docker", "exec", container, *ubuntu_ready.console_command(guest, lines)]


def _guests_journal(
    shell: Shell, table: "dict[str, Any]", script: str, hop: str, guests: "Sequence[ViewGuest]"
) -> str:
    """Return the last lines of each unit that runs *script*'s guests in the host *hop*.

    For a cloud-image guest of *guests*, its console too: cloud-init speaks there and not in the
    unit's journal.
    """
    lab = next(row.lab for row in guest_view.GUEST_SCRIPTS if row.name == script)
    container = table["host"][hop]["name"]
    commands = [_journal_command(container, GUEST_UNIT_GLOBS_BY_LAB[lab], 25)]
    commands += [
        _console_command(container, _ubuntu_guest(guest), 25)
        for guest in guests
        if guest.cloud_init
    ]
    return "\n".join(
        shell.run(command, check=False, timeout_s=DIAGNOSTIC_TIMEOUT_S).stdout
        for command in commands
    )


def wait_for_guests(
    shell: Shell,
    table: "dict[str, Any]",
    guests: "Sequence[ViewGuest]",
    *,
    timeout_s: float = GUESTS_TIMEOUT_S,
    poll_s: float = 2,
) -> None:
    """Wait until every guest is ready (:func:`guest_ready`).

    Until the last is ready, every guest is watched, those that were ready already too
    (:func:`guest_failure`): a guest whose unit ends or restarts, or whose console says
    ``Kernel panic``, ends the wait at once with its console, and is not waited for. The time is
    looked at between rounds. Each question of a round has its own limit, so the wait ends at
    most one round late.

    Raises:
        BedError: A guest has failed, naming it and why, with its console and the last lines of the
            units that run its kind of guest there; or the time ran out, naming each guest that
            was not ready and its hop, with the same.
    """

    def tails(group: "Sequence[ViewGuest]") -> str:
        kinds = dict.fromkeys((guest.script, guest.hop) for guest in group)
        return "\n".join(
            _guests_journal(
                shell,
                table,
                script,
                hop,
                [guest for guest in group if (guest.script, guest.hop) == (script, hop)],
            )
            for script, hop in kinds
        )

    ubuntu_ready.wait_ready(
        guests,
        ready=lambda guest, errors: guest_ready(shell, table, guest, errors),
        failure=lambda guest, errors: guest_failure(shell, table, guest, errors),
        label=lambda guest: f"{_guest_name(guest)} (in {guest.hop})",
        tails=tails,
        timeout_s=timeout_s,
        poll_s=poll_s,
    )


def verify_firmware(shell: Shell, firmware: Path) -> Path:
    """Refuse a firmware directory that is not a whole build of this checkout's inputs.

    The check is ``zephyr_build.sh verify``'s, the one definition of a complete directory: it
    recomputes the manifest, compares it with the directory's, and checks each elf against its
    recorded checksum, naming the file that fails. Returns the directory as an absolute path.
    """
    absolute = firmware.resolve()
    shell.run(["bash", "scripts/bed/guests/zephyr_build.sh", "verify", "--out", str(absolute)])
    return absolute


def holds_zephyr(scripts: "Mapping[str, Sequence[str]]") -> bool:
    """Whether a view's guest scripts include Zephyr: the view that takes ``--firmware``."""
    return any("zephyr" in names for names in scripts.values())


def seeded_hosts(scripts: "Mapping[str, Sequence[str]]") -> "set[str]":
    """Return the hosts whose guest scripts download files when they start (``--guest-files``)."""
    from scripts.bed import guest_files as guest_files_job

    return {key for key, names in scripts.items() if guest_files_job.takes_files(names)}


def up(
    shell: Shell,
    *,
    firmware: "Path | None" = None,
    images: "Path | None" = None,
    guest_files: "Path | None" = None,
    ready: "Package | None" = None,
    timeout_s: "float | None" = None,
    poll_s: float = 2,
    guests_timeout_s: "float | None" = None,
) -> None:
    """Bring the bed up: see the module docstring for the order.

    The guests' accelerator is ``BED_ACCEL`` of the environment (``kvm`` when unset): it goes into
    each run file, and emulated guests are given :data:`EMULATED_GUESTS_TIMEOUT_S` to answer where
    others have :data:`GUESTS_TIMEOUT_S`, unless *guests_timeout_s* says otherwise.

    *timeout_s* is how long the roles may take: :data:`ROLES_TIMEOUT_S`, or with guests
    :data:`GUEST_SETUP_TIMEOUT_S`, since the boot script runs each guest script's install and
    start in them. *images* is a directory ``base_images fill`` made: it is served as the mirror
    of the runner and its containers before anything is built. *guest_files* is a directory
    ``guest_files fill`` made: the view needs it when a guest script of it downloads files
    (``guest_files.takes_files``), and it is verified before anything starts. In a view without such
    a guest it is the directory of the kernel ``BED_KMODCOV_KERNEL`` names, verified as that
    kernel's, and optional; any other view refuses it.

    Raises:
        BedError: A needed option is absent, one is given that the view does not use, or a
            directory does not verify.
    """
    from scripts.bed import base_images, ready_images
    from scripts.bed import guest_files as guest_files_job

    BED_FILE.unlink(missing_ok=True)  # first: no run may read the file of an earlier bed
    accel = bed_accel()
    if guests_timeout_s is None:
        guests_timeout_s = EMULATED_GUESTS_TIMEOUT_S if accel == "tcg" else GUESTS_TIMEOUT_S
    table = hosts_table.read_hosts()
    labs = view_labs()
    view = bed_view(labs)
    chosen = hosts_of(table, view.hosts)
    scripts = view.scripts()
    copied = [g for g in view.guests if g.copy is not None and g.copy.element in asked_copies()]
    copy_hosts = {g.hop for g in copied if g.copy is not None and g.copy.number > 1}
    kernels = kernel_by_host(view)
    awaited = [guest for guest in view.guests if not guest.on_demand]
    unit_globs = guest_unit_globs(labs)
    mounted: "Path | None" = None
    if holds_zephyr(scripts):
        if firmware is None:
            raise BedError("the view holds Zephyr guests: `up` needs --firmware DIR")
        mounted = verify_firmware(shell, firmware)
    elif firmware is not None:
        raise BedError("--firmware was given, and the view holds no Zephyr guest")
    seeded = seeded_hosts(scripts)
    kernel_seeded: "set[str]" = set()
    if seeded:
        if guest_files is None:
            raise BedError(
                "the view holds guests that download files when they start: `up` needs "
                "--guest-files DIR"
            )
        guest_files_job.verify(guest_files)
        guest_files = guest_files.resolve()
    elif guest_files is not None and kernels:
        guest_files_job.verify(guest_files, kernel=asked_kernel())
        guest_files = guest_files.resolve()
        kernel_seeded = set(kernels)
    elif guest_files is not None:
        raise BedError("--guest-files was given, and the view holds no guest that needs it")
    targets = {key: target_of(key, row, scripts.get(key, [])) for key, row in chosen.items()}
    daemon_json: "Path | None" = None
    if images is not None:
        daemon_json = base_images.serve(shell, images, RUN_DIR, poll_s=poll_s)
    made: "dict[str, str]" = {}
    deadline = time.monotonic() + ready_images.IMAGES_LIMIT_S
    for target in TARGETS:
        if target in targets.values():
            fetched = (
                ready_images.fetch_image(shell, target.name, ready.token, deadline)
                if ready
                else None
            )
            if fetched is None:
                started = time.monotonic()
                shell.run(build_command(target, mounted if target.firmware else None))
                deadline += time.monotonic() - started  # the limit is for fetching alone
            made[target.name] = fetched or image_tag(target)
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
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    for key in chosen:
        run_file = RUN_DIR / key
        copies = os.environ["BED_COPIES"] if key in copy_hosts else ""
        text = run_file_text(
            key,
            scripts,
            accel,
            copies,
            kernels.get(key, ""),
            kmodcov_no_pull=key in kernel_seeded,
        )
        run_file.write_text(text, encoding="utf-8")
        has_zephyr = "zephyr" in scripts.get(key, [])
        shell.run(
            container_command(
                table,
                key,
                made[targets[key].name],
                run_file=run_file.resolve(),
                firmware=mounted if has_zephyr else None,
                guest_files=guest_files if key in seeded | kernel_seeded else None,
                daemon_json=daemon_json.resolve() if daemon_json else None,
            )
        )
    for key in chosen:
        _check_interfaces(shell, table, key)
        _give_queue_length(shell, table, key)
    wait_for_roles(
        shell,
        list(names.values()),
        timeout_s=timeout_s or (GUEST_SETUP_TIMEOUT_S if scripts else ROLES_TIMEOUT_S),
        poll_s=poll_s,
        guest_units={table["host"][key]["name"]: unit_globs for key in scripts if unit_globs},
    )
    wait_for_guests(shell, table, awaited, timeout_s=guests_timeout_s, poll_s=poll_s)
    if images is not None:
        listed = [image for row in chosen.values() for image in row.get("images", [])]
        base_images.check_registry_log(shell, table, listed=listed)
    starts = noted_starts(shell, table, awaited)
    shell.run([sys.executable, "scripts/lab_health.py", "--labs", ",".join(labs)])
    bed = bed_file.BedFile(
        own_bed=True,
        guests_share_cpu=accel == "tcg",
        starts=starts,
        copies=tuple(guest.copy for guest in copied if guest.copy is not None),
        kmodcov_kernel=asked_kernel(),
        accel=accel,
    )
    bed_file.write(BED_FILE, bed)


def noted_starts(
    shell: Shell, table: "dict[str, Any]", guests: "Sequence[ViewGuest]"
) -> "tuple[bed_file.GuestStart, ...]":
    """Return the start the unit of each guest that has one is in, now that all are ready.

    Raises:
        BedError: A unit ended or restarted since, or its start could not be read.
    """
    starts = []
    for guest in guests:
        if not guest.unit:
            continue
        hop = table["host"][guest.hop]["name"]
        state, error = ubuntu_ready.unit_state(_in_container(shell, hop), guest.unit, hop)
        invocation = state.get("InvocationID", "")
        why = error or ubuntu_ready.ended(state, guest.unit)
        if why or not invocation:
            raise BedError(f"{_guest_name(guest)}: {why or f'{guest.unit} names no start'}")
        starts.append(bed_file.GuestStart(_guest_name(guest), hop, guest.unit, invocation))
    return tuple(starts)


def down(shell: Shell) -> None:
    """Remove every host's container (and volumes), the registry and the networks.

    What is absent is skipped. :data:`BED_FILE` goes first.
    """
    BED_FILE.unlink(missing_ok=True)
    table = hosts_table.read_hosts()
    for row in table["host"].values():
        shell.run(["docker", "rm", "-f", "-v", row["name"]], check=False)
    shell.run(["docker", "rm", "-f", REGISTRY_CONTAINER], check=False)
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
    and disk, for a host that runs guests the last lines of its guest units' journal, for each
    Ubuntu guest the end of every file its console is written to (one a boot), and for guests that
    the tests start the end of each one's journal and serial log.
    Nothing here opens a host's console or logs in over its serial line.
    """
    _save(shell, out / "runner" / "ip-addr.txt", ["ip", "addr"])
    _save(shell, out / "runner" / "ip-route.txt", ["ip", "route"])
    _save(shell, out / "runner" / "memory.txt", ["free", "-m"])
    _save(shell, out / "runner" / "disk.txt", ["df", "-h"])
    _save(shell, out / "runner" / "docker-ps.txt", ["docker", "ps", "-a"])
    _save(shell, out / "runner" / "registry-log.txt", ["docker", "logs", REGISTRY_CONTAINER])
    _save(shell, out / "runner" / "dmesg.txt", ["sudo", "-n", "dmesg", "-T"])
    table = hosts_table.read_hosts()
    labs = view_labs()
    view = bed_view(labs)
    unit_globs = guest_unit_globs(labs)
    for key, row in hosts_of(table, view.hosts).items():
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
        if unit_globs and key in view.scripts():
            _save(shell, where / "guest-units.txt", _journal_command(name, unit_globs, 500))
        for guest in view.guests:
            if guest.hop == key and guest.cloud_init:
                ubuntu = _ubuntu_guest(guest)
                _save(
                    shell,
                    where / f"guest-console-{ubuntu.element}.txt",
                    _console_command(name, ubuntu, 500),
                )
        here = {guest.script: guest.row for guest in view.guests if guest.hop == key}
        for script in here.values():
            if script.demand_units:
                command = _demand_journal_command(name, script.demand_units, 500)
                _save(shell, where / f"on-demand-units-{script.name}.txt", command)
            if script.serial_logs:
                command = _serial_command(name, script.serial_logs, 500)
                _save(shell, where / f"on-demand-serial-{script.name}.txt", command)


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
        # Streamed, so that a job whose install hangs shows where.
        status = shell.stream(["scripts/ci_apt_install.sh", *packages])
        if status != 0:
            raise BedError(f"scripts/ci_apt_install.sh failed ({status}); its output is above")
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
    (``PYTEST_ADDOPTS`` and the rest of ``scripts.gate_tip.LANE_KNOBS``, the gate's own list),
    and adds ``OTTO_BED_FILE``, the path of :data:`BED_FILE`.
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
        f"OTTO_BED_FILE={BED_FILE}",
        *command,
    ]


def broken_guests(shell: Shell, starts: "Sequence[bed_file.GuestStart]") -> "list[str]":
    """Return why, for each guest of *starts*, it did not last from that start until now."""
    found = []
    for one in starts:
        on = _in_container(shell, one.container)
        why = ubuntu_ready.not_intact(on, one.unit, one.invocation, one.container)
        if why:
            found.append(f"{one.guest} (in {one.container}): {why}")
    return found


def _kvm_command(container: str) -> "list[str]":
    """Return the command that succeeds when *container*'s guests can use KVM.

    It asks the guest scripts' own check, which `install` and `start` of a guest make too.
    """
    guests = f"{BED_ROOT}/scripts/bed/guests"
    sourced = f". {BED_ROOT}/scripts/bed/provision/_lib.sh; . {guests}/_kvm.sh"
    return ["docker", "exec", container, "bash", "-c", f"{sourced}; kvm_vagrant_opens"]


def check_kernels_bed(shell: Shell, bed: bed_file.BedFile) -> None:
    """Refuse *bed* for a lane that is not of the old kernel the bed was brought up for.

    The lane's kernel is ``BED_KMODCOV_KERNEL``, as for :func:`up`. Such a lane runs on KVM alone:
    its limits are measured there.

    Raises:
        BedError: The kernels differ, the guests were asked to run emulated, or the login that
            runs them cannot open /dev/kvm.
    """
    asked = asked_kernel()
    if bed.kmodcov_kernel != asked:
        raise BedError(
            f"the lane is {asked or 'no one kernel'}'s (BED_KMODCOV_KERNEL), and the bed was "
            f"brought up for {bed.kmodcov_kernel or 'no one kernel'}"
        )
    if not asked:
        return
    if bed.accel != "kvm":
        raise BedError(f"the lane of {asked} runs on kvm, and the bed's run on {bed.accel}")
    table = hosts_table.read_hosts()
    for hop in kernel_by_host(bed_view(view_labs())):
        name = table["host"][hop]["name"]
        opened = shell.run(_kvm_command(name), check=False, timeout_s=GUEST_PROBE_TIMEOUT_S)
        if opened.returncode != 0:
            why = opened.stderr.strip() or f"exit {opened.returncode}"
            raise BedError(f"{name}: the login vagrant cannot open /dev/kvm ({why})")


def processor_name() -> str:
    """Return this machine's processor model, as a part of an artifact's name.

    GitHub gives each job one of several models, and times from two of them do not compare. Only
    letters, digits, points and hyphens are left: GitHub refuses a name with some of the others.
    """
    found = re.search(r"^model name\s*:(.*)$", CPUINFO.read_text(encoding="utf-8"), re.MULTILINE)
    model = re.sub(r"[^A-Za-z0-9.]+", "-", found[1]).strip("-") if found else ""
    return model or "unknown-processor"


def run(
    shell: Shell, command: Sequence[str], *, init: "str | None" = None, log: "Path | None" = None
) -> int:
    """Run *command* (a lane) in a PID namespace of its own; return its exit status.

    The output goes to the screen and, when *log* is given, to that file as well. The
    BusyBox guests (:data:`BED_FILE` has their starts) are looked at after it
    (:func:`broken_guests`): one that is not intact is named, and the status is then not 0.

    Raises:
        BedError: There is no command, no bed is up, its bed file cannot be read, or it is not
            the bed of the lane's old kernel (:func:`check_kernels_bed`).
    """
    if not command:
        raise BedError("run needs a command: runner_bed run -- COMMAND...")
    if not BED_FILE.is_file():
        raise BedError(f"no bed is up: {BED_FILE} is missing, which `up` writes last")
    try:
        bed = bed_file.read(BED_FILE)
    except (OSError, ValueError) as exc:
        raise BedError(f"the bed file cannot be read: {exc}") from exc
    check_kernels_bed(shell, bed)
    wrapped = isolated_command(
        command,
        user=getpass.getuser(),
        path=os.environ.get("PATH", ""),
        home=os.environ.get("HOME", ""),
        init=init or shutil.which("docker-init") or DOCKER_INIT,
    )
    status = shell.stream(wrapped, privileged=True, log=log)
    broken = broken_guests(shell, bed.starts)
    for line in broken:
        print(f"runner_bed: a guest did not last the lane: {line}", file=sys.stderr)
    return status or int(bool(broken))


def _ready_package() -> Package:
    """Return the bed's package with this run's login, the credentials taken out of ``os.environ``.

    Every command the bring-up starts (``docker build``, the containers) then has none; the one
    child that talks to the registry is given the token on its own.
    """
    from scripts.bed import ready_images

    return ready_images.package_of(os.environ, ready_images.take_credentials(os.environ))


def main(argv: "list[str] | None" = None) -> int:
    """Run the command line; return its exit status."""
    parser = argparse.ArgumentParser(prog="runner_bed", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("preflight", "down", "setup", "processor"):
        sub.add_parser(name)
    up_parser = sub.add_parser("up")
    up_parser.add_argument(
        "--firmware",
        type=Path,
        help="the firmware job's directory of Zephyr elf files (a view with Zephyr guests)",
    )
    up_parser.add_argument(
        "--images",
        type=Path,
        help="the base-images job's directory: served as the Docker Hub mirror, when given",
    )
    up_parser.add_argument(
        "--ready",
        action="store_true",
        help="ask the bed's package for each image first (GH_TOKEN reads it): one that is not "
        "there, not signed by main for this checkout's key, or not fetched in time is built here",
    )
    up_parser.add_argument(
        "--guest-files",
        type=Path,
        help="the guest-files job's directory of the files the guests download (a view with "
        "BusyBox or reboot guests), or that of the kernel BED_KMODCOV_KERNEL names",
    )
    sub.add_parser("diagnostics").add_argument("--out", type=Path, required=True)
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--log", type=Path)
    run_parser.add_argument("words", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    shell = RealShell()
    try:
        if args.command == "up":
            up(
                shell,
                firmware=args.firmware,
                images=args.images,
                guest_files=args.guest_files,
                ready=_ready_package() if args.ready else None,
            )
        elif args.command == "down":
            down(shell)
        elif args.command == "processor":
            print(processor_name())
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
    # Run as a script this module is `__main__`, and a BedError raised by the modules it imports
    # (`scripts.bed.runner_bed.BedError`) is not `__main__.BedError`: `main` is the imported one.
    from scripts.bed.runner_bed import main as _main

    sys.exit(_main())
