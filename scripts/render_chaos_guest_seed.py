#!/usr/bin/env python3
"""Render an Ubuntu guest's seed, QEMU wrapper and systemd unit.

scripts/bed/guests/chaos.sh and ubuntu_modules.sh (which share scripts/bed/guests/_ubuntu.sh) call
this on their host under the bare system python3, so it is stdlib-only (no otto, pydantic or yaml
imports). ``GUESTS`` is the ONE table of Ubuntu guests: the reboot guest and the kernel-module
guests, each on its own hop.
Every render function below reads the guest it is given from there; ``CHAOS_GUEST`` is the
reboot guest's row, and the default of every render function. The cloud-config files are
JSON under a ``#cloud-config`` header, which is valid YAML.

Its mirrors are pinned by four guards: the test file
``tests/unit/scripts/test_render_chaos_guest_seed.py``,
``tests/unit/host/test_chaos_guest_lab_entries.py`` (the reboot guest's lab row),
``tests/unit/host/test_module_guest_lab_entries.py`` (the module guests') and the lab data in
``tests/_fixtures/lab_data/tech1/lab.jsonnet``.

Usage (exactly one mode per call). ``--guest ELEMENT`` picks the guest of ``--dest``,
``--wrapper``, ``--unit`` and ``--facts``; without it they render the reboot guest. The image
pins are the same for every guest, so ``--image-pin`` takes no guest:

    python3 scripts/render_chaos_guest_seed.py --dest DIR [--guest ELEMENT] [--host-key FILE]
    python3 scripts/render_chaos_guest_seed.py --image-pin ARCH
    python3 scripts/render_chaos_guest_seed.py --wrapper ARCH [--accel tcg|kvm] [--guest ELEMENT]
    python3 scripts/render_chaos_guest_seed.py --unit [--arch ARCH] [--accel tcg|kvm] [--guest E]
    python3 scripts/render_chaos_guest_seed.py --facts [--guest ELEMENT]
    python3 scripts/render_chaos_guest_seed.py --own-accel [--guest ELEMENT]
    python3 scripts/render_chaos_guest_seed.py --guest-on HOP [--launched]

A module guest has no wrapper: its unit runs the launcher (``scripts/bed/guests/qemu_guest.py``,
which owns the accelerator, the serial console, the monitor, ``-no-reboot`` and the TAP) with the
machine arguments of :func:`machine_args`, so ``--unit`` needs ``--arch`` for it. The reboot
guest's unit runs its wrapper and takes no ``--arch``.
"""

import argparse
import json
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class GuestUser:
    """One guest login; ``sudo`` grants NOPASSWD:ALL."""

    login: str
    password: str
    sudo: bool  # NOPASSWD:ALL when True


@dataclass(frozen=True)
class ImagePin:
    """One pinned cloud image: arch, release, file name, SHA-256 and URL."""

    arch: str  # "arm64" | "amd64" (dpkg names)
    release: str
    filename: str
    sha256: str
    url: str


@dataclass(frozen=True)
class HeadersPin:
    """One pinned package of the headers of the image's kernel, and where it can be had."""

    filename: str
    sha256: str
    urls: "tuple[str, ...]"


@dataclass(frozen=True)
class Nic:
    """One guest NIC; the tap/IP fields are None for the user-mode NIC."""

    netdev: str  # guest-side name: eth0/eth1/eth2
    mac: str
    tap: str | None  # None for the user-mode NIC
    guest_ip: str | None
    host_ip: str | None
    subnet: str | None


@dataclass(frozen=True)
class Hold:
    """The reboot guest's shutdown hold and the force-reboot that backs it up.

    A guest without one shuts down and resets as any machine does.
    """

    unit: str
    file: str
    timeout_stop_s: int
    reboot_job_timeout_s: int


@dataclass(frozen=True)
class UbuntuGuest:
    """One Ubuntu guest's whole identity; every render function reads one of these."""

    element: str
    host_id: str
    hop: str
    lab: str
    unit: str
    home: str
    wrapper: str  # the file the unit runs: the wrapper script, or the launcher's installed copy
    nat: Nic
    mgmt: Nic
    data: Nic | None
    users: tuple[GuestUser, ...]
    instance_id: str  # bump by hand to force a re-seed
    hold: Hold | None
    kernel_release: str  # what ``uname -r`` prints in the guest
    accel: Literal["kvm", "tcg"]  # the accelerator when none is asked for
    memory_mb: int
    cpus: int
    disk_gb: int
    packages: tuple[str, ...]
    launcher: bool  # the unit runs the launcher itself; False: it runs a wrapper script
    fresh_disk: bool  # the unit makes the overlay anew at each start; False: it is kept


_IMAGE_BASE_URL = "https://cloud-images.ubuntu.com/releases/noble"
# Pinned 2026-11-10 from release-20261017/SHA256SUMS (same file at
# test4:/home/vagrant/chaos-guest/SHA256SUMS).
_RELEASE = "20261017"
# The kernel the pinned image boots. It is the version of the linux-image package in the
# image's own manifest, release-<release>/ubuntu-24.04-server-cloudimg-<arch>.manifest in the
# same directory as the image. A new pin needs a new reading of that manifest, and a test
# holds this value to the release above, so a pin that moves alone is noticed.
IMAGE_KERNEL_RELEASE = "6.8.0-147-generic"


def _pin(arch: str, sha256: str) -> ImagePin:
    filename = f"ubuntu-24.04-server-cloudimg-{arch}.img"
    return ImagePin(
        arch=arch,
        release=_RELEASE,
        filename=filename,
        sha256=sha256,
        url=f"{_IMAGE_BASE_URL}/release-{_RELEASE}/{filename}",
    )


# One image for every guest: they differ in their seed, never in their disk.
IMAGES = (
    _pin("arm64", "50e24e1fb79e89116e939d90aa7738f7af48c442fa1bc2510131e0b39c50348e"),
    _pin("amd64", "04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94"),
)

# The headers packages of that kernel, which the module tests build against on a runner. The
# archive drops an old kernel's packages one day; Launchpad keeps every package that was ever
# published, so it is the second place to download them from. The generic package needs the other
# one, which is the same file on every architecture. A test holds the names to the release
# above. With a new image pin, take the version and the three sums from the archives' package
# indexes (`Packages`: noble-updates for amd64, the same of ubuntu-ports for arm64).
_HEADERS_VERSION = "6.8.0-147.147"
_HEADERS_ARCHIVES = {
    "arm64": "http://ports.ubuntu.com/ubuntu-ports",
    "amd64": "http://archive.ubuntu.com/ubuntu",
}
_HEADERS_COMMON = "16c59831600aa76bbf2ce56000a7874a5c7b52f9507ae3deb0e633f1d71078bf"
_HEADERS_GENERIC = {
    "arm64": "23f2c1e76df3fec196a8cfe0c19a43230206fdd79b3be7f39b932bae259c7f40",
    "amd64": "8acc8adee7f81b66adc95dfad5989c03a154bcc20dd91e52efd7f1e63db82109",
}

# The logins of test1 to test4, which every guest repeats.
_USERS = (GuestUser("vagrant", "vagrant", True), GuestUser("test", "Password1", False))


def _module_guest(n: int) -> UbuntuGuest:
    """Return the kernel-module guest behind ``test<n>``: a /30 of its own, no data NIC, no hold."""
    element = f"ubumod{n}"
    subnet = 4 * (n + 1)  # 203.0.113.8/30 for n=1, .12/30 for n=2; the reboot guest has .0 and .4
    return UbuntuGuest(
        element=element,
        host_id=f"{element}-qemu",
        hop=f"test{n}",
        lab="modules",
        unit=f"bed-guest-{element}.service",
        home=f"/home/vagrant/bed-guest-{element}",
        wrapper=f"/home/vagrant/bed-guest-{element}/qemu_guest.py",
        nat=Nic("eth0", f"52:54:00:c3:{n:02d}:00", None, None, None, None),
        mgmt=Nic(
            "eth1",
            f"52:54:00:c3:{n:02d}:01",
            f"ubmod{n}-mgmt",
            f"203.0.113.{subnet + 1}",
            f"203.0.113.{subnet + 2}",
            f"203.0.113.{subnet}/30",
        ),
        data=None,
        users=_USERS,
        instance_id=f"{element}-bed-1",
        hold=None,
        kernel_release=IMAGE_KERNEL_RELEASE,
        accel="kvm",
        memory_mb=512,
        cpus=2,
        disk_gb=4,
        packages=(),
        launcher=True,
        fresh_disk=True,
    )


CHAOS_GUEST = UbuntuGuest(
    element="ubu2404",
    host_id="ubu2404-qemu",
    hop="test4",
    lab="chaos",
    unit="chaos-qemu-ubu2404.service",
    home="/home/vagrant/chaos-guest",
    wrapper="/home/vagrant/run-chaos-qemu-ubu2404.sh",
    nat=Nic("eth0", "52:54:00:c3:04:00", None, None, None, None),
    mgmt=Nic(
        "eth1", "52:54:00:c3:04:01", "ubeth-mgmt", "203.0.113.1", "203.0.113.2", "203.0.113.0/30"
    ),
    data=Nic(
        "eth2", "52:54:00:c3:04:02", "ubeth-data", "203.0.113.5", "203.0.113.6", "203.0.113.4/30"
    ),
    users=_USERS,
    instance_id="ubu2404-chaos-1",
    hold=Hold(
        unit="chaos-shutdown-hold.service",
        file="/run/chaos/shutdown_hold",
        timeout_stop_s=600,
        reboot_job_timeout_s=90,
    ),
    kernel_release=IMAGE_KERNEL_RELEASE,
    accel="tcg",
    memory_mb=1024,
    cpus=2,
    disk_gb=4,
    packages=("socat", "netcat-openbsd", "netcat-traditional", "ncat", "net-tools"),
    launcher=False,
    fresh_disk=False,
)

# Keyed by element. An element (ubumod1) is not a host id (ubumod1-qemu): the table holds
# elements, the tests and the lab view hold ids.
GUESTS: dict[str, UbuntuGuest] = {
    g.element: g for g in (CHAOS_GUEST, _module_guest(1), _module_guest(2))
}


def module_guests() -> "list[UbuntuGuest]":
    """Return the kernel-module guests (the ones the launcher runs), in the order of their hops.

    THE one answer to "which guests are the module guests": the module hosts' definition and the
    runner's lane both read it.
    """
    return sorted((g for g in GUESTS.values() if g.launcher), key=lambda g: g.hop)


def module_kernel_release() -> str:
    """Return the kernel release the module guests run (the release of their headers package).

    The guests are made from one image, so they share it; a table that says otherwise is refused,
    naming both.
    """
    releases = {g.kernel_release for g in module_guests()}
    if len(releases) != 1:
        raise ValueError(f"the module guests run different kernels: {sorted(releases)}")
    return releases.pop()


ARCHES = ("arm64", "amd64")
ACCELS = ("tcg", "kvm")
ISO_NAME = "seed.iso"

_HOLD_SCRIPT = "/usr/local/sbin/chaos-shutdown-hold"
_UNIT_DIR = "/etc/systemd/system"
_MACHINES = {
    "arm64": ("qemu-system-aarch64", "virt", "cortex-a72"),
    "amd64": ("qemu-system-x86_64", "q35", "max"),
}
_AAVMF_CODE = "/usr/share/AAVMF/AAVMF_CODE.fd"


def guest_named(element: str) -> UbuntuGuest:
    """Return the guest of ``element``; exit 2 and name the known elements on an unknown one."""
    if element not in GUESTS:
        print(f"unknown guest {element!r}; known guests: {', '.join(GUESTS)}", file=sys.stderr)
        raise SystemExit(2)
    return GUESTS[element]


def guest_on(hop: str, launched: bool = False) -> UbuntuGuest:
    """Return the guest that ``hop`` runs; exit 2 and name the known hops on an unknown one.

    With ``launched`` only the guests the launcher runs are looked at: the script that serves
    those must never take the reboot guest, which another script serves, for its own.
    """
    found = [g for g in GUESTS.values() if g.launcher or not launched]
    for guest in found:
        if guest.hop == hop:
            return guest
    kind = "launched guest" if launched else "guest"
    print(
        f"no {kind} runs on hop {hop!r}; known hops: {', '.join(g.hop for g in found)}",
        file=sys.stderr,
    )
    raise SystemExit(2)


def data_nic(guest: UbuntuGuest = CHAOS_GUEST) -> Nic:
    """Return the guest's data NIC; a guest without one has no data plane to name."""
    if guest.data is None:
        raise ValueError(f"guest {guest.element} has no data NIC")
    return guest.data


def guest_nics(guest: UbuntuGuest = CHAOS_GUEST) -> tuple[Nic, ...]:
    """Return the guest's TAP-backed NICs: the management NIC, then the data NIC if it has one."""
    return (guest.mgmt,) if guest.data is None else (guest.mgmt, guest.data)


def overlay_name(guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Return the file name of the guest's disk overlay under its home."""
    return f"{guest.element}.qcow2"


def facts_line(guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Return what chaos.sh needs before it renders anything, tab separated on one line.

    The element, its unit, its home, its wrapper, the overlay's and the seed iso's file names,
    the overlay's size in GB, and ``fresh`` when the unit makes the overlay anew at each start or
    ``kept`` when it is made once: so the script restates none of them.
    """
    g = guest
    disk = "fresh" if g.fresh_disk else "kept"
    fields = (g.element, g.unit, g.home, g.wrapper, overlay_name(g), ISO_NAME, str(g.disk_gb), disk)
    return "\t".join(fields)


def image_pin(arch: str) -> ImagePin:
    """Return the pinned cloud image for ``arch``; exit 2 on an unknown arch."""
    for pin in IMAGES:
        if pin.arch == arch:
            return pin
    print(f"unknown arch {arch!r}; known arches: {', '.join(ARCHES)}", file=sys.stderr)
    raise SystemExit(2)


def headers_pins(arch: str) -> "tuple[HeadersPin, ...]":
    """Return the two pinned headers packages of the image's kernel for ``arch``."""
    generic = IMAGE_KERNEL_RELEASE
    common = generic.removesuffix("-generic")
    return tuple(
        HeadersPin(
            filename=filename,
            sha256=sha256,
            urls=(
                f"{_HEADERS_ARCHIVES[arch]}/pool/main/l/linux/{filename}",
                f"https://launchpad.net/ubuntu/+archive/primary/+files/{filename}",
            ),
        )
        for filename, sha256 in (
            (f"linux-headers-{common}_{_HEADERS_VERSION}_all.deb", _HEADERS_COMMON),
            (
                f"linux-headers-{generic}_{_HEADERS_VERSION}_{arch}.deb",
                _HEADERS_GENERIC[arch],
            ),
        )
    )


def console_log(guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Return the file the guest's serial console is written to, on its hop."""
    return f"{guest.home}/console.log"


def hold_of(guest: UbuntuGuest) -> Hold:
    """Return the guest's hold; a guest without one has no hold file to render."""
    if guest.hold is None:
        raise ValueError(f"guest {guest.element} has no shutdown hold")
    return guest.hold


def hold_unit_text(guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Return the systemd unit that holds shutdown for the seconds in the hold file."""
    hold = hold_of(guest)
    return (
        "[Unit]\n"
        f"Description=otto chaos: hold shutdown for the seconds in {hold.file}\n"
        "After=systemd-user-sessions.service ssh.service ssh.socket\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        "RemainAfterExit=yes\n"
        f"ExecStart=/usr/bin/install -d -m 1777 {Path(hold.file).parent}\n"
        f"ExecStop={_HOLD_SCRIPT}\n"
        f"TimeoutStopSec={hold.timeout_stop_s}\n"
        "\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )


def hold_script_text(guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Return the ExecStop script that sleeps for the hold file's seconds."""
    hold = hold_of(guest).file
    return f'#!/bin/sh\nif [ -e {hold} ]; then\n  sleep "$(cat {hold})"\nfi\nexit 0\n'


def reboot_target_override_text(guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Return the reboot.target drop-in that force-reboots after a job timeout."""
    seconds = hold_of(guest).reboot_job_timeout_s
    return f"[Unit]\nJobTimeoutSec={seconds}\nJobTimeoutAction=reboot-force\n"


def render_user_data(guest: UbuntuGuest = CHAOS_GUEST, host_key: Path | None = None) -> str:
    """Render cloud-init user-data (JSON under a #cloud-config header).

    With ``host_key`` the guest's ssh host key is that ed25519 key pair (the private key in the
    file and the public key in ``<file>.pub``). A guest whose disk is new at each start would
    otherwise have a new key at each start.
    """
    g = guest
    users = []
    for u in g.users:
        entry: dict = {
            "name": u.login,
            "plain_text_passwd": u.password,
            "lock_passwd": False,
            "shell": "/bin/bash",
        }
        if u.sudo:
            entry["sudo"] = "ALL=(ALL) NOPASSWD:ALL"
        users.append(entry)
    cfg: dict = {
        "hostname": g.element,
        "users": users,
        "ssh_pwauth": True,
        "packages": list(g.packages),
    }
    if host_key is not None:
        cfg["ssh_keys"] = {
            "ed25519_private": host_key.read_text(),
            "ed25519_public": host_key.with_name(host_key.name + ".pub").read_text(),
        }
    if g.fresh_disk:
        # No login message: PAM runs about ten scripts of /etc/update-motd.d at every login, and a
        # login into an emulated guest took 4.5 s with them and 2.2 s without. A module test makes
        # about 13 otto commands, each a login (203 s, over the 180 s limit, with the message). The
        # reboot guest keeps its seed as it was. runcmd is in cloud-init's final stage, which the
        # console says is done before a guest counts as ready (scripts/bed/ubuntu_ready.py).
        cfg["runcmd"] = ["chmod -x /etc/update-motd.d/*"]
    if g.hold is not None:
        cfg["write_files"] = [
            {"path": f"{_UNIT_DIR}/{g.hold.unit}", "content": hold_unit_text(g)},
            {"path": _HOLD_SCRIPT, "permissions": "0755", "content": hold_script_text(g)},
            {
                "path": f"{_UNIT_DIR}/reboot.target.d/otto.conf",
                "content": reboot_target_override_text(g),
            },
        ]
        cfg["runcmd"] = ["systemctl daemon-reload", f"systemctl enable --now {g.hold.unit}"]
    return "#cloud-config\n" + json.dumps(cfg, indent=2) + "\n"


def render_meta_data(guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Render cloud-init meta-data, pinning the instance id."""
    g = guest
    return f"instance-id: {g.instance_id}\nlocal-hostname: {g.element}\n"


def render_network_config(guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Render the netplan v2 network-config (JSON)."""
    g = guest
    ethernets: dict = {
        g.nat.netdev: {
            "match": {"macaddress": g.nat.mac},
            "set-name": g.nat.netdev,
            "dhcp4": True,
        }
    }
    for nic in guest_nics(g):
        ethernets[nic.netdev] = {
            "match": {"macaddress": nic.mac},
            "set-name": nic.netdev,
            "addresses": [f"{nic.guest_ip}/30"],
        }
    return json.dumps({"version": 2, "ethernets": ethernets}, indent=2) + "\n"


def _accel_args(arch: str, accel: str) -> tuple[str, str, str]:
    """Return the machine, cpu and accelerator arguments: TCG as it always was, or KVM."""
    _, machine, cpu = _MACHINES[arch]
    if accel == "kvm":
        # The host's own cpu; an arm64 virt machine needs the host's interrupt controller.
        return (machine + ",gic-version=host" if arch == "arm64" else machine), "host", "kvm"
    return machine, cpu, "tcg,thread=multi"


def monitor_socket(guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Return the socket QEMU's human monitor listens on, on the guest's hop."""
    return f"{guest.home}/monitor.sock"


@dataclass(frozen=True)
class _MachineParts:
    """The machine's arguments in the order QEMU is given them, cut where the owned ones go."""

    binary: str
    cpu: list[str]  # -M and -cpu: before -accel
    accelerator: str  # the value of -accel
    sizing: list[str]  # -smp, -m, -display: before -serial and -monitor
    devices: list[str]  # firmware, drives and NICs: after -monitor


def _machine_parts(arch: str, accel: str | None, guest: UbuntuGuest) -> _MachineParts:
    """Return the machine of ``guest`` on ``arch``; the one place its arguments are chosen."""
    g = guest
    machine, cpu, accelerator = _accel_args(arch, accel or g.accel)
    devices: list[str] = []
    if arch == "arm64":
        devices += ["-drive", f"if=pflash,format=raw,readonly=on,file={_AAVMF_CODE}"]
    devices += ["-drive", f"if=virtio,format=qcow2,file={g.home}/{overlay_name(g)}"]
    devices += ["-drive", f"if=virtio,format=raw,readonly=on,file={g.home}/{ISO_NAME}"]
    devices += ["-nic", f"user,model=virtio-net-pci,mac={g.nat.mac}"]
    for nic in guest_nics(g):
        devices += [
            "-nic",
            f"tap,model=virtio-net-pci,script=no,downscript=no,ifname={nic.tap},mac={nic.mac}",
        ]
    return _MachineParts(
        binary=_MACHINES[arch][0],
        cpu=["-M", machine, "-cpu", cpu],
        accelerator=accelerator,
        sizing=["-smp", str(g.cpus), "-m", str(g.memory_mb), "-display", "none"],
        devices=devices,
    )


def qemu_binary(arch: str) -> str:
    """Return the QEMU system emulator of ``arch``."""
    return _MACHINES[arch][0]


def machine_args(
    arch: str, accel: str | None = None, guest: UbuntuGuest = CHAOS_GUEST
) -> list[str]:
    """Return the machine's QEMU arguments for ``arch``, without the ones a launcher owns.

    Not in it: ``-accel``, ``-serial`` and ``-monitor``, which ``scripts/bed/guests/qemu_guest.py``
    adds (and refuses from its caller), and the emulator's name (:func:`qemu_binary`). The
    TAP-backed NICs are in it: the launcher makes the device they name. :func:`qemu_argv` is these
    arguments with the owned ones put back, so the two cannot differ.
    """
    parts = _machine_parts(arch, accel, guest)
    return [*parts.cpu, *parts.sizing, *parts.devices]


def qemu_argv(arch: str, accel: str | None = None, guest: UbuntuGuest = CHAOS_GUEST) -> list[str]:
    """Build the QEMU command line for ``arch`` on ``accel`` (``tcg`` or ``kvm``).

    Without ``accel`` the guest's own accelerator is used.

    The arch picks the binary and pflash; both pick the machine, cpu and accelerator arguments.
    """
    parts = _machine_parts(arch, accel, guest)
    argv = [parts.binary, *parts.cpu, "-accel", parts.accelerator, *parts.sizing]
    argv += ["-serial", f"file:{console_log(guest)}"]
    argv += ["-monitor", f"unix:{monitor_socket(guest)},server,nowait"]
    return argv + parts.devices


def render_wrapper(arch: str, accel: str | None = None, guest: UbuntuGuest = CHAOS_GUEST) -> str:
    """Render the bash wrapper that execs the QEMU command for ``arch``.

    ``accel`` is ``tcg`` or ``kvm``; when it is not given the guest's own accelerator is used.
    A guest whose unit runs the launcher has no wrapper.
    """
    if guest.launcher:
        raise ValueError(f"guest {guest.element} has no wrapper: its unit runs the launcher")
    if guest.hold is None:
        reset = (
            "# A kernel reset ends the machine like any other. Restart=always in the unit\n"
            "# covers a QEMU process that dies.\n"
        )
    else:
        reset = (
            "# There is no -no-reboot: a kernel reset is the reboot under test, and QEMU\n"
            "# resets the machine in place. The firmware has no variable store because\n"
            "# there is nothing to lose: the removable-media path boots the overlay every\n"
            "# time. Restart=always in the unit still covers a QEMU process that dies.\n"
        )
    argv = qemu_argv(arch, accel, guest)
    return f"#!/usr/bin/env bash\n{reset}set -euo pipefail\nexec {shlex.join(argv)}\n"


def _unit_head(guest: UbuntuGuest, kind: str) -> list[str]:
    g = guest
    data = "" if g.data is None else f", data {g.data.guest_ip} via {g.data.tap}"
    return [
        "[Unit]",
        (
            f"Description=otto {kind} {g.element} under QEMU "
            f"(ssh {g.mgmt.guest_ip} via {g.mgmt.tap}{data})"
        ),
        "After=network.target",
        "",
        "[Service]",
        "Type=simple",
        "User=vagrant",
    ]


_UNIT_TAIL = ["", "[Install]", "WantedBy=multi-user.target", ""]


def render_launcher_unit(guest: UbuntuGuest, arch: str, accel: str | None = None) -> str:
    """Render the unit of a guest that the launcher runs, in the foreground, one boot per start.

    The unit has no TAP lines and no wrapper: the launcher makes and removes the TAP, and owns the
    accelerator, the serial console, the monitor and ``-no-reboot``. The machine arguments are
    :func:`machine_args`. Before it starts, the launcher's ``prepare`` moves the last start's
    console log away and makes the guest's disk anew over the pinned image; systemd returns from a
    start only after it, so no reader sees the old console after a start.

    The unit never restarts itself. A guest that ends (QEMU died, or the guest shut down) takes
    the modules loaded in it along, and a restarted guest would answer ssh again as a healthy one
    without them: it stays ended, so that its unit reads ``failed`` or ``inactive`` and a test
    that was using it fails on a lost connection.
    """
    g = guest
    if not g.launcher:
        raise ValueError(f"guest {g.element} is not run by the launcher")
    nic = g.mgmt
    prepare = [
        "/usr/bin/python3",
        "-B",
        g.wrapper,
        "prepare",
        "--console-log",
        console_log(g),
        "--overlay",
        f"{g.home}/{overlay_name(g)}",
        "--image",
        f"{g.home}/{image_pin(arch).filename}",
        "--size-gb",
        str(g.disk_gb),
    ]
    args = [
        "/usr/bin/python3",
        "-B",
        g.wrapper,
        "run",
        "--name",
        g.element,
        "--tap",
        str(nic.tap),
        "--tap-address",
        str(nic.host_ip),
        "--tap-user",
        "vagrant",
        "--accel",
        accel or g.accel,
        "--console-log",
        console_log(g),
        "--monitor",
        monitor_socket(g),
        "--",
        qemu_binary(arch),
        *machine_args(arch, accel, g),
    ]
    lines = [
        *_unit_head(g, "bed guest"),
        f"ExecStartPre={shlex.join(prepare)}",
        f"ExecStart={shlex.join(args)}",
        *_UNIT_TAIL,
    ]
    return "\n".join(lines)


def render_unit(
    guest: UbuntuGuest = CHAOS_GUEST, arch: str | None = None, accel: str | None = None
) -> str:
    """Render the guest's systemd unit.

    A guest with a wrapper has its unit run the wrapper and make its TAPs, and takes neither
    ``arch`` nor ``accel`` (the wrapper has them). A guest the launcher runs needs ``arch``
    (:func:`render_launcher_unit`).
    """
    g = guest
    if g.launcher:
        if arch is None:
            raise ValueError(f"guest {g.element} is run by the launcher: its unit needs an arch")
        return render_launcher_unit(g, arch, accel)
    if arch is not None or accel is not None:
        raise ValueError(f"guest {g.element} has a wrapper: its unit takes no arch and no accel")
    kind = "chaos guest" if g.hold is not None else "bed guest"
    lines = _unit_head(g, kind)
    # These TAP lines are those of guest_tap_up and guest_tap_down in scripts/bed/guests/_lib.sh,
    # which Python cannot call; a test holds the two equal.
    lines.extend(
        f"ExecStartPre=+/bin/sh -c 'ip link del {nic.tap} 2>/dev/null; "
        f"ip tuntap add {nic.tap} mode tap user vagrant && ip link set {nic.tap} up "
        f"&& ip addr add {nic.host_ip}/30 dev {nic.tap}'"
        for nic in guest_nics(g)
    )
    lines.append(f"ExecStart={g.wrapper}")
    lines.extend(
        f"ExecStopPost=+/bin/sh -c 'ip link set {nic.tap} down 2>/dev/null; "
        f"ip tuntap del {nic.tap} mode tap 2>/dev/null; true'"
        for nic in guest_nics(g)
    )
    lines += ["Restart=always", "RestartSec=2", *_UNIT_TAIL]
    return "\n".join(lines)


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    """Run exactly one render mode; argparse exits 2 on any other call."""
    parser = argparse.ArgumentParser(description="Render an Ubuntu guest's seed, wrapper, unit.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dest", type=Path, help="write user-data, meta-data, network-config here")
    mode.add_argument("--image-pin", metavar="ARCH", help="print '<url> <sha256> <filename>'")
    mode.add_argument("--wrapper", metavar="ARCH", help="print the QEMU wrapper script")
    mode.add_argument("--unit", action="store_true", help="print the systemd unit")
    mode.add_argument("--facts", action="store_true", help="print the guest's names, tab separated")
    mode.add_argument("--guest-on", metavar="HOP", help="print the element of the guest on HOP")
    mode.add_argument(
        "--own-accel", action="store_true", help="print the accelerator the guest has by default"
    )
    parser.add_argument(
        "--accel",
        choices=ACCELS,
        help="the accelerator of the wrapper or of the unit, the guest's own when not given",
    )
    parser.add_argument(
        "--host-key",
        type=Path,
        metavar="FILE",
        help="with --dest: the guest's ssh host key (FILE and FILE.pub); a guest whose disk is "
        "new at each start needs one",
    )
    parser.add_argument(
        "--launched",
        action="store_true",
        help="with --guest-on: look at the guests the launcher runs only",
    )
    parser.add_argument(
        "--arch", choices=ARCHES, help="the architecture of the unit of a guest the launcher runs"
    )
    parser.add_argument(
        "--guest",
        metavar="ELEMENT",
        help=f"the guest to render, {CHAOS_GUEST.element} when not given",
    )
    args = parser.parse_args(argv)
    if args.accel is not None and args.wrapper is None and not args.unit:
        parser.error("--accel goes with --wrapper or --unit")
    if args.arch is not None and not args.unit:
        parser.error("--arch goes with --unit")
    if args.host_key is not None and args.dest is None:
        parser.error("--host-key goes with --dest")
    if args.launched and args.guest_on is None:
        parser.error("--launched goes with --guest-on")
    if args.guest is not None and (args.image_pin is not None or args.guest_on is not None):
        parser.error("--guest goes with --dest, --wrapper, --unit, --facts or --own-accel")
    if args.guest_on is not None:
        print(guest_on(args.guest_on, args.launched).element)
        return 0
    guest = guest_named(args.guest or CHAOS_GUEST.element)
    if args.dest is not None:
        if guest.fresh_disk and args.host_key is None:
            parser.error(
                f"--dest for {guest.element} needs --host-key: its disk is new at each start, "
                "and without a key of its own so would its ssh host key be"
            )
        args.dest.mkdir(parents=True, exist_ok=True)
        _write_atomic(args.dest / "user-data", render_user_data(guest, args.host_key))
        _write_atomic(args.dest / "meta-data", render_meta_data(guest))
        _write_atomic(args.dest / "network-config", render_network_config(guest))
    elif args.image_pin is not None:
        pin = image_pin(args.image_pin)
        print(pin.url, pin.sha256, pin.filename)
    elif args.wrapper is not None:
        image_pin(args.wrapper)  # validates the arch, exit 2 on unknown
        try:
            sys.stdout.write(render_wrapper(args.wrapper, args.accel, guest))
        except ValueError as exc:
            parser.error(str(exc))
    elif args.facts:
        print(facts_line(guest))
    elif args.own_accel:
        print(guest.accel)
    else:
        try:
            sys.stdout.write(render_unit(guest, args.arch, args.accel))
        except ValueError as exc:
            parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
