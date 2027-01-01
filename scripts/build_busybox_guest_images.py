#!/usr/bin/env python3
"""Build the BusyBox bed guest initramfs images (spec 2026-08-20 §3).

Runs on test1 at `vagrant provision` time under bare python3 (stdlib
only), consuming the artifact tier's own fetch/pin/verify layer
(tests/_fixtures/busybox.py + busybox_pins.json) so the guest images are
built from exactly the bytes the retained CI lane certifies. The cpio
archive is written in pure Python (newc format) so /dev/console and
/dev/null can be encoded as character devices without root or mknod —
the kernel opens /dev/console from the initramfs BEFORE /init runs, and
CONFIG_DEVTMPFS_MOUNT does not apply to initramfs boots.

Usage (scripts/bed/guests/busybox.sh is the caller):

    python3 scripts/build_busybox_guest_images.py \
        --dest /home/vagrant/busybox-bed \
        --kernel-module /home/vagrant/busybox-bed/e1000.ko \
        --dropbear /home/vagrant/busybox-bed/dropbear \
        --dropbear-host-key /home/vagrant/busybox-bed/dropbear_rsa_host_key

    python3 scripts/build_busybox_guest_images.py --table [--copies bb1350=4]
    python3 scripts/build_busybox_guest_images.py --dropbear-pin
    python3 scripts/build_busybox_guest_images.py --fetch DIR
    python3 scripts/build_busybox_guest_images.py --dest ... --seed DIR

The first two print what the guest script reads: the guest table and the dropbear pin live
here and nowhere else. ``--copies`` gives the table a row per copy of a guest
(``scripts/bed/guest_copies.py``). In a build it makes that guest's image take its address from
the kernel command line: the images are built per release, never per copy.
``--fetch DIR`` puts every guest's pinned binary in DIR, the cache layout: what a runner's
guest-files job (scripts/bed/guest_files.py) keeps so that a bed downloads none.
``--seed DIR`` builds from those files: each binary is DIR's, held to its pin by
``verify_busybox``, and one that is not there fails the build naming it; no download is tried.
"""

import argparse
import gzip
import hashlib
import os
import sys
import types
from dataclasses import dataclass
from importlib.machinery import ModuleSpec
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.bed import guest_copies  # noqa: E402 -- after the path of the checkout

# test1's bare python3 has no third-party package, and this import must work
# there. Standing a stdlib-only stub for the PACKAGE in sys.modules keeps
# `tests/__init__.py` from running, whatever it comes to import, while
# `tests._fixtures.busybox` and the `tests._ambient_env` it imports load
# normally from their own files.
#
# `setdefault`, never an unconditional assignment: inside a pytest session
# the real package is already imported, and this must not displace it.
# `test_the_builder_imports_under_bare_python3` imports this module on a
# sys.path stripped of site-packages.
_tests_pkg = types.ModuleType("tests")
_tests_pkg.__path__ = [str(REPO_ROOT / "tests")]
_tests_pkg.__spec__ = ModuleSpec("tests", loader=None, is_package=True)
_tests_pkg.__spec__.submodule_search_locations = _tests_pkg.__path__
sys.modules.setdefault("tests", _tests_pkg)

from tests._fixtures.busybox import (  # noqa: E402
    BUSYBOX_MATRIX,
    BusyBoxDriftError,
    BusyBoxRelease,
    BusyBoxUnavailableError,
    busybox_binary,
    pin_of,  # noqa: F401 -- read by scripts/bed/guest_files.py
    require_pin,
    verify_busybox,
)

# Generated once with `openssl passwd -1 -salt bb otto` and pinned —
# deterministic, and BusyBox login supports $1$ (MD5-crypt) on every
# version in the matrix. The password is `otto`, recorded in the guests'
# lab-data creds.
ROOT_SHADOW_HASH = "$1$bb$atR8Vd4A2Wtv6xqEg8BFw1"


@dataclass(frozen=True)
class Guest:
    """One bed guest: a pinned BusyBox version and its own /30 on a TAP."""

    version: str
    element: str
    ip: str
    """The guest's own address, configured on ``eth0`` by its ``rcS``."""

    host_ip: str
    """The hop-side end of the /30 — the address on :attr:`tap`."""

    tap: str
    """The TAP device on ``test1`` this guest's QEMU attaches to."""

    sshd: str = "none"
    """``"dropbear"`` for the one guest that carries the 2012-era daemon
    (spec 2026-09-23), ``"none"`` for the rest — whose ssh absence is the
    bed's standing drift-table true-negative."""

    console_port: "int | None" = None
    """``ttyS1`` is bridged by QEMU to ``-serial telnet:127.0.0.1:<port>`` on
    ``test1`` and a getty answers it: the BusyBox row of the console-term bed
    (spec 2026-09-24 §7). ``None`` for guests with no console."""


# The bed identity table (spec §2/§4, re-cut 2026-08-22 when the guests moved
# off QEMU user-mode networking onto real TAP NICs).
#
# One /30 per guest, `guest = 4n+1, host = 4n+2`, mirroring the arithmetic the
# Zephyr instances already use on their own TAPs — a shared /24 would put five
# overlapping routes in test1's table and the kernel would pick one, leaving
# the other four unreachable. The block is TEST-NET-2 (198.51.100.0/24, RFC
# 5737) precisely because the Zephyr beds hold TEST-NET-1 (192.0.2.0/24): two
# documentation blocks on one host can never collide.
#
# No default route is configured in the guests (see `_rcs`), so these addresses
# are reachable from test1 and from nowhere else.
GUEST_TABLE = [
    Guest("1.16.1", "bb1161", "198.51.100.1", "198.51.100.2", "bbeth-1161"),
    Guest("1.21.1", "bb1211", "198.51.100.5", "198.51.100.6", "bbeth-1211"),
    Guest("1.28.1", "bb1281", "198.51.100.9", "198.51.100.10", "bbeth-1281"),
    Guest("1.31.0", "bb1310", "198.51.100.13", "198.51.100.14", "bbeth-1310"),
    Guest(
        "1.35.0",
        "bb1350",
        "198.51.100.17",
        "198.51.100.18",
        "bbeth-1350",
        sshd="dropbear",
        console_port=2450,
    ),
]


@dataclass(frozen=True)
class DropbearPin:
    """The dropbear source release the bed builds, by checksum."""

    version: str
    sha256: str
    url: str


# 2012.55 is the last release with no elliptic-curve support at all: its whole
# offer is diffie-hellman-group{1,14}-sha1, ssh-rsa/ssh-dss, CTR/CBC ciphers
# and SHA-1/MD5 MACs. 2013.56 grew ECC and 2013.62 turns it on by default;
# asyncssh prefers it, so any later release exercises the modern path behind
# an old banner. Upstream publishes no signature for this release; the
# checksum was taken on 2026-09-23.
DROPBEAR_PIN = DropbearPin(
    version="2012.55",
    sha256="04982af2a10b220fa940f9f72f276d612c9bb643cfbb5ee1416e5a0f00de9b0f",
    url="https://matt.ucc.asn.au/dropbear/releases/dropbear-2012.55.tar.bz2",
)

DROPBEAR_INITTAB_LINE = "::respawn:/bin/dropbear -F -E -r /etc/dropbear/dropbear_rsa_host_key -p 22"
"""Foreground under BusyBox init, log to stderr (the serial console, so a
refused login is readable in the unit's journal), the baked host key, the
honest port."""


@dataclass(frozen=True)
class CpioEntry:
    """One newc archive member. rdev only matters for device nodes."""

    name: str
    mode: int
    data: bytes = b""
    rdev: "tuple[int, int]" = (0, 0)


def _newc_header(e: CpioEntry, ino: int) -> bytes:
    """Render *e*'s 110-byte newc header plus its NUL-terminated name."""
    name = e.name.encode("ascii") + b"\0"
    fields = [
        ino,
        e.mode,
        0,
        0,
        1,
        0,
        len(e.data),
        0,
        0,
        e.rdev[0],
        e.rdev[1],
        len(name),
        0,
    ]
    return b"070701" + b"".join(b"%08X" % f for f in fields) + name


def _pad4(buf: bytearray) -> None:
    """Pad *buf* to the next 4-byte boundary — newc aligns every field."""
    buf.extend(b"\0" * ((4 - len(buf) % 4) % 4))


def cpio_newc(entries: "list[CpioEntry]") -> bytes:
    """Serialize *entries* as a newc cpio archive (what `-H newc` writes)."""
    buf = bytearray()
    for ino, e in enumerate(entries, start=1):
        buf.extend(_newc_header(e, ino))
        _pad4(buf)
        buf.extend(e.data)
        _pad4(buf)
    buf.extend(_newc_header(CpioEntry("TRAILER!!!", 0), 0))
    _pad4(buf)
    return bytes(buf)


def _rcs(hostname: str, ip: str, *, copied: bool) -> str:
    """Render the guest's /etc/init.d/rcS: mounts, install, networking.

    Where the guest is *copied*, the kernel command line can name another address as
    ``otto.guest_ip=``: its copies boot one image and are told apart there. A guest
    without copies has no such lines, so a bed without copies keeps its images.

    *ip* is the guest's OWN address on its /30 (see :data:`GUEST_TABLE`), and
    the /30 is the whole addressing story: the peer — the TAP end on test1 — is
    on-link, so there is nothing for a gateway to do and NO DEFAULT ROUTE IS
    CONFIGURED. That is deliberate rather than an omission. Under the QEMU
    user-mode networking this replaced, every guest wrote the same fictional
    ``10.0.2.15`` and took a default route to slirp's ``10.0.2.2``, which NATs
    out through test1 — so the guests had working internet egress. They have
    none now: no gateway is configured and nothing NATs for them.
    """
    # /proc BEFORE --install: BusyBox resolves its own path through
    # /proc/self/exe, and 1.16.1 measured DANGLING links without it
    # (CI issues #227/#228). Everything runs via the /bin/busybox
    # applet-prefix spelling until the install has run.
    told = ""
    if copied:
        told = f"""ip={ip}
for word in $(/bin/busybox cat /proc/cmdline); do
    case $word in otto.guest_ip=*) ip=${{word#otto.guest_ip=}} ;; esac
done
"""
        ip = "$ip"
    return f"""#!/bin/sh
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sysfs /sys
/bin/busybox mount -t devtmpfs devtmpfs /dev 2>/dev/null
/bin/busybox mkdir -p /dev/pts
/bin/busybox mount -t devpts devpts /dev/pts
/bin/busybox --install -s /bin
[ -x /bin/sh ] || for a in sh login getty ifconfig route insmod hostname netstat nc; do
    /bin/busybox ln -sf busybox /bin/$a
done
/bin/busybox insmod /lib/modules/e1000.ko
/bin/busybox ifconfig lo 127.0.0.1 netmask 255.0.0.0 up
{told}/bin/busybox ifconfig eth0 {ip} netmask 255.255.255.252 up
/bin/busybox hostname {hostname}
"""


def _inittab(sshd: str, console_port: "int | None") -> str:
    lines = [
        "::sysinit:/bin/busybox sh /etc/init.d/rcS",
        "::respawn:/bin/busybox telnetd -F -l /bin/login",
    ]
    if console_port is not None:
        lines.append("ttyS1::respawn:/bin/busybox getty -L 115200 ttyS1 vt100")
    if sshd == "dropbear":
        lines.append(DROPBEAR_INITTAB_LINE)
    lines += ["::restart:/bin/busybox init", "::ctrlaltdel:/bin/busybox reboot"]
    return "".join(line + "\n" for line in lines)


def cpio_newc_entries(
    busybox: Path,
    kernel_module: Path,
    hostname: str,
    ip: str,
    dropbear: "Path | None" = None,
    dropbear_host_key: "Path | None" = None,
    *,
    copied: bool = False,
) -> "list[CpioEntry]":
    """Build the full member list for one guest image.

    No /etc/motd or /etc/issue is baked, and scripts/lab_health.py's
    login-probe needle precedence RELIES on that: a pre-login banner could
    carry a needle substring and change a probe verdict. Adding one means
    re-checking that probe's needle handling first.

    A guest whose table row says ``sshd="dropbear"`` also gets the daemon,
    its key and a respawn line; every other guest ignores the two dropbear
    inputs entirely, so offering them changes nothing about those images.
    Likewise a guest whose row sets ``console_port`` also gets a ttyS1 getty
    line; every other guest's inittab does not.
    """
    dirs = [
        "bin",
        "dev",
        "dev/pts",
        "etc",
        "etc/init.d",
        "lib",
        "lib/modules",
        "proc",
        "root",
        "sys",
        "tmp",
    ]
    try:
        guest = next(g for g in GUEST_TABLE if g.element == hostname)
    except StopIteration:
        raise ValueError(
            f"{hostname!r} is not a bed guest in GUEST_TABLE; the sshd and "
            "console_port columns decide what goes in the image"
        ) from None
    sshd = guest.sshd
    console_port = guest.console_port
    entries = [CpioEntry(d, 0o040755) for d in dirs]
    entries += [
        CpioEntry("bin/busybox", 0o100755, busybox.read_bytes()),
        CpioEntry("init", 0o120777, b"bin/busybox"),
        CpioEntry("dev/console", 0o020600, rdev=(5, 1)),
        CpioEntry("dev/null", 0o020666, rdev=(1, 3)),
        CpioEntry("etc/inittab", 0o100644, _inittab(sshd, console_port).encode()),
        CpioEntry("etc/init.d/rcS", 0o100755, _rcs(hostname, ip, copied=copied).encode()),
        CpioEntry("etc/passwd", 0o100644, b"root:x:0:0:root:/root:/bin/sh\n"),
        CpioEntry("etc/shadow", 0o100600, f"root:{ROOT_SHADOW_HASH}:0:0:99999:7:::\n".encode()),
        CpioEntry("etc/group", 0o100644, b"root:x:0:\n"),
        CpioEntry("lib/modules/e1000.ko", 0o100644, kernel_module.read_bytes()),
    ]
    if sshd == "dropbear":
        if dropbear is None or dropbear_host_key is None:
            raise ValueError(
                f"{hostname} declares sshd={sshd!r} but no dropbear binary/host key was given"
            )
        entries += [
            CpioEntry("etc/dropbear", 0o040755),
            CpioEntry(
                "etc/dropbear/dropbear_rsa_host_key", 0o100600, dropbear_host_key.read_bytes()
            ),
            CpioEntry("bin/dropbear", 0o100755, dropbear.read_bytes()),
        ]
    return entries


def build_initramfs_bytes(
    busybox: Path,
    kernel_module: Path,
    hostname: str,
    ip: str,
    dropbear: "Path | None" = None,
    dropbear_host_key: "Path | None" = None,
    *,
    copied: bool = False,
) -> bytes:
    """One guest's gzipped initramfs, byte-deterministic for stamping."""
    archive = cpio_newc(
        cpio_newc_entries(
            busybox,
            kernel_module,
            hostname,
            ip,
            dropbear=dropbear,
            dropbear_host_key=dropbear_host_key,
            copied=copied,
        )
    )
    return gzip.compress(archive, mtime=0)


def artifact_releases() -> "list[BusyBoxRelease]":
    """Return the BusyBox release of every guest of the table, in the table's order."""
    by_version = {r.version: r for r in BUSYBOX_MATRIX}
    return [by_version[guest.version] for guest in GUEST_TABLE]


def seeded_binary(seed: Path, release: BusyBoxRelease) -> Path:
    """Return *release*'s binary from the guest-files directory *seed*, held to its pin.

    Raises:
        BusyBoxUnavailableError: The directory has no such file; nothing is downloaded instead.
        BusyBoxDriftError: The file is not the pinned one.
    """
    path = seed / release.filename
    if not path.is_file():
        raise BusyBoxUnavailableError(
            f"{path} is missing from the guest-files directory: nothing is downloaded in its place"
        )
    verify_busybox(release, path)
    return path


def first_copy(element: str) -> "guest_copies.Copy":
    """Return copy 1 of the table's guest *element*: its own addresses, keyed by its release.

    Raises:
        ValueError: The table has no such guest.
    """
    for g in GUEST_TABLE:
        if g.element == element:
            return guest_copies.Copy(
                element=g.element,
                number=1,
                ip=g.ip,
                host_ip=g.host_ip,
                tap=g.tap,
                console_port=g.console_port,
                key=g.version,
            )
    raise ValueError(f"{element!r} is not a BusyBox guest of the bed (GUEST_TABLE)")


def bed_copies(text: str) -> "dict[str, tuple[guest_copies.Copy, ...]]":
    """Read what ``BED_COPIES`` asks for: each named guest's copies, copy 1 first.

    THE one reading of it, for the guest script's table and the runner's bring-up.

    Raises:
        ValueError: *text* is not ``element=count`` pairs, names a guest the table lacks, or
            names two: the addresses of copies are not yet given out per guest, so two guests'
            copies would share them.
    """
    counts = guest_copies.parse_counts(text)
    if len(counts) > 1:
        raise ValueError(f"only one guest of a run may have copies, not {', '.join(counts)}")
    return {
        element: guest_copies.expand(first_copy(element), count)
        for element, count in counts.items()
    }


def table_rows(copies: str = "") -> "list[str]":
    """Return the guest table as tab-separated lines for the guest script's shell.

    version, element, guest address, TAP-side address, TAP name, sshd, console port (``-`` for a
    guest that has none) and key: one row per copy of each guest that *copies* asks for
    (:func:`bed_copies`), else one per guest.

    Raises:
        ValueError: *copies* is refused by :func:`bed_copies`.
    """
    asked = bed_copies(copies)
    return [
        "\t".join(
            (
                g.version,
                g.element,
                copy.ip,
                copy.host_ip,
                copy.tap,
                g.sshd,
                "-" if copy.console_port is None else str(copy.console_port),
                copy.key,
            )
        )
        for g in GUEST_TABLE
        for copy in asked.get(g.element) or (first_copy(g.element),)
    ]


def main(argv: "list[str] | None" = None) -> int:
    """Print the guest table or the dropbear pin, or build the guest images into --dest.

    A build rewrites only the images whose content changed.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path)
    parser.add_argument("--kernel-module", type=Path)
    parser.add_argument("--table", action="store_true", help="print the guest table and stop")
    parser.add_argument(
        "--copies",
        default="",
        metavar="NAME=N",
        help="with --table a row per copy of the guest NAME; in a build its image takes an address",
    )
    parser.add_argument(
        "--dropbear-pin", action="store_true", help="print the dropbear pin and stop"
    )
    parser.add_argument(
        "--check-pins",
        action="store_true",
        help="refuse (exit 2) unless every guest's BusyBox release has a pin, and stop",
    )
    parser.add_argument(
        "--seed",
        type=Path,
        default=None,
        metavar="DIR",
        help="build from the BusyBox binaries of this guest-files directory, downloading none",
    )
    parser.add_argument(
        "--fetch",
        type=Path,
        default=None,
        metavar="DIR",
        help="put every guest's pinned BusyBox binary in DIR (the cache layout) and stop",
    )
    parser.add_argument("--only", default=None, help="build a single version")
    parser.add_argument(
        "--dropbear", type=Path, default=None, help="static x86_64 dropbear for the sshd guest"
    )
    parser.add_argument("--dropbear-host-key", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        asked = bed_copies(args.copies)
    except ValueError as exc:
        print(f"build_busybox_guest_images: {exc}", file=sys.stderr)
        return 2

    if args.table or args.dropbear_pin:
        if args.table:
            print("\n".join(table_rows(args.copies)))
        if args.dropbear_pin:
            print(f"{DROPBEAR_PIN.version}\t{DROPBEAR_PIN.sha256}\t{DROPBEAR_PIN.url}")
        return 0
    if args.fetch is not None:
        os.environ["OTTO_BUSYBOX_CACHE"] = str(args.fetch)
        try:
            for release in artifact_releases():
                require_pin(release)
                busybox_binary(release)  # fetch + sha-pin verify, into the cache named above
        except (BusyBoxDriftError, BusyBoxUnavailableError) as exc:
            print(f"build_busybox_guest_images: {exc}", file=sys.stderr)
            return 2
        return 0
    if not args.check_pins and (args.dest is None or args.kernel_module is None):
        parser.error("--dest and --kernel-module are required to build")
    by_version = {r.version: r for r in BUSYBOX_MATRIX}
    selected = [g for g in GUEST_TABLE if not args.only or g.version == args.only]
    try:
        for guest in GUEST_TABLE if args.check_pins else selected:
            require_pin(by_version[guest.version])
    except BusyBoxDriftError as exc:
        print(f"build_busybox_guest_images: {exc}", file=sys.stderr)
        return 2
    if args.check_pins:
        return 0
    args.dest.mkdir(parents=True, exist_ok=True)
    needs_sshd = [g.element for g in selected if g.sshd == "dropbear"]
    if needs_sshd and (args.dropbear is None or args.dropbear_host_key is None):
        print(
            f"{', '.join(needs_sshd)} declare(s) an sshd: pass --dropbear and "
            "--dropbear-host-key (scripts/bed/guests/busybox.sh passes them)",
            file=sys.stderr,
        )
        return 2
    for guest in selected:
        release = by_version[guest.version]
        try:
            binary = (
                seeded_binary(args.seed, release)
                if args.seed
                else busybox_binary(release)  # fetch + sha-pin verify (cached)
            )
        except BusyBoxUnavailableError as exc:
            if not args.seed:
                raise
            print(f"build_busybox_guest_images: {exc}", file=sys.stderr)
            return 2
        blob = build_initramfs_bytes(
            binary,
            args.kernel_module,
            guest.element,
            guest.ip,
            dropbear=args.dropbear,
            dropbear_host_key=args.dropbear_host_key,
            copied=len(asked.get(guest.element, ())) > 1,
        )
        digest = hashlib.sha256(blob).hexdigest()
        image = args.dest / f"initramfs-{guest.version}.cpio.gz"
        stamp = args.dest / f"initramfs-{guest.version}.sha256"
        if stamp.exists() and stamp.read_text().strip() == digest and image.exists():
            print(f"{guest.version}: unchanged")
            continue
        tmp = image.with_suffix(".gz.tmp")
        tmp.write_bytes(blob)
        # The stamp goes first: a run cut off between the two leaves an image no stamp vouches
        # for, which the next run rebuilds, never a stamp that vouches for another image.
        stamp.unlink(missing_ok=True)
        tmp.replace(image)
        stamp.write_text(digest + "\n")
        print(f"{guest.version}: rebuilt ({digest[:12]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
