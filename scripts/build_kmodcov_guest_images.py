#!/usr/bin/env python3
"""Build the old-kernel QEMU guests that otto_kmodcov is proven on.

One build of each kernel (spec 2026-12-10 section 4.7): debugfs on, more than
one CPU, preemption and every lock and memory check the version offers, the
e1000 card and TCP/IP built in. Each base also has a ``plain`` build: versioned
symbols, no debugfs, no debug options and no forced module loading, the kernel
a field system runs; its built configuration is checked against that promise.
One initramfs per word size serves every kernel of that size: a static
BusyBox with telnetd, a static dropbear 2012.55 for ssh, and a getty on the
serial console.

The recipe is ``scripts/kmodcov_guests/``: ``recipe.json`` pins every
upstream input by sha256, ``patches/`` holds the only changes made to stock
source, ``config/`` the configuration fragments. Each kernel builds in the
image of its entry's ``build_column``, ``otto-kmodcov-kernel:<column>``; an
entry without one (the 2.6 kernels) builds in ``otto-kmodcov-kernel:2.6.32``
(gcc 4.7.3). There: ``allnoconfig`` in ``O=``, the fragments applied
strip-then-append with three ``oldconfig`` passes (old kconfig keeps the first
of two spellings of a symbol), then ``bzImage`` and ``modules`` as two make
calls, because one call races on ``scripts/mod`` in 2.6.16's ``O=`` build.

Usage::

    uv run python -m scripts.build_kmodcov_guest_images build kg2616-64 --out DIR
    uv run python -m scripts.build_kmodcov_guest_images smoke kg2616-64 --out DIR
    uv run python -m scripts.build_kmodcov_guest_images logins kg2616-64 --out DIR --count 150
    uv run python -m scripts.build_kmodcov_guest_images sizes --out DIR
    uv run python -m scripts.build_kmodcov_guest_images ids --unpublished
    uv run python -m scripts.build_kmodcov_guest_images columns ID...
    uv run python -m scripts.build_kmodcov_guest_images assets --with-userland ID...

``ids`` prints guest ids one per line (the named ones, or every id, or with
``--unpublished`` what the next release builds: those without a pinned kernel and
those on the pin file's rebuild list) and refuses, printing no id, when any of
them cannot be built yet or the rebuild list is not sound; ``columns`` prints
their distinct build columns and ``assets`` the release asset names they build.
The rebuild workflow reads its lists from these, never from a literal list.

``build`` writes per guest ``<id>.bzImage``, ``<id>-buildtree.tar.xz`` (the
trimmed tree a module build needs), ``<id>-config`` and ``<id>-source.tar.xz``
(the record: patches, fragments, final configuration, the recipe entry and the
build image's ID), per word size ``initramfs-<bits>.cpio.gz`` and
``userland-source-<bits>.tar.xz``, and ``mirror/``: every pinned upstream input
(kernel snapshots, BusyBox and dropbear sources, the Alpine packages dropbear is
built with) once, byte for byte, under its pinned name. Inputs, BusyBox included, are read from
``--mirror`` directories first, then from the published mirror
(:data:`MIRROR_BASE_URL`) or upstream, and always checked against their pins.
Every container runs with ``--network none``. A failed id leaves no work tree
and does not stop the others; the exit status is non-zero if any failed.

Reproducibility. Trees before 2.6.37 do not read ``KBUILD_BUILD_USER`` or
``KBUILD_BUILD_HOST``, and 2.6.16 does not read ``KBUILD_BUILD_TIMESTAMP``
either: their ``scripts/mkcompile_h`` asks ``date``, ``whoami``,
``hostname`` and ``dnsdomainname``. The build therefore runs with small shims
for those commands first on ``PATH``, answering from ``build_env`` in the
recipe, and a ``gzip -n`` shim (kbuild compresses from stdin, and gzip then
stamps the header with the time). ``usr/gen_init_cpio`` is compiled with
``time()`` fixed to ``SOURCE_DATE_EPOCH``, and kconfig's write time in
``.config``, ``autoconf.h`` and ``auto.conf`` is replaced with
``KBUILD_BUILD_TIMESTAMP``; ``.config.old`` is left out of the build tree
(kconfig's backup, differing only in that stamp). Every archive this script
writes has sorted members, owner 0 and mtime 0. Rebuilding kg2616-64,
kg2625-32 and kg2632-64 and both initramfs gave byte-identical outputs.

``smoke`` boots a guest under QEMU with user-mode networking, waits until the
forwarded telnet port offers ``login:``, logs in over telnet through otto's own
telnet client (so the password is typed the way otto types it), checks that the
guest's syslogd runs and keeps login's lines, loads and unloads a module built
against the published build tree, then logs in over ssh and runs ``uname -r``.
``logins`` boots a guest and logs in over telnet ``--count`` times in a row the
same way (then ``--ssh`` times over ssh); every login must reach a shell.
Readiness and results never depend on the serial terminal: on 2.6.16 under
QEMU a write to an idle serial tty stalls until the next kernel message, and
opening the serial tty can fail with EINTR after a killed child.
The serial console is only captured as the kernel log and scanned after the
run; any oops, BUG, lockdep report, unknown relocation or panic in it fails the
smoke.
"""

import argparse
import contextlib
import dataclasses
import fnmatch
import gzip
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import types
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.build_busybox_guest_images import (  # noqa: E402
    ROOT_SHADOW_HASH,
    CpioEntry,
    cpio_newc,
)
from tests._fixtures import kmodcov_guests  # noqa: E402
from tests._fixtures.busybox import (  # noqa: E402
    BUSYBOX_MATRIX,
    BusyBoxRelease,
    BusyBoxUnavailableError,
    busybox_binary,
    verify_busybox,
)
from tests._fixtures.kmodcov_guests import (  # noqa: E402
    ASSET_SUFFIXES,
    GUEST_NIC,
    MACHINE_OPTIONS,  # noqa: F401 -- the smoke's machine, still read here by its tests
    guest_ids,
    kernel_cmdline,
    kernel_entry,
    machine_options,
    published_guests,
    word_of_entry,
)
from tests._fixtures.kmodcov_kernel_log import markers_pattern  # noqa: E402

RECIPE_DIR = REPO_ROOT / "scripts" / "kmodcov_guests"

REQUIRED_SYMBOLS = [
    "CONFIG_SMP",
    "CONFIG_PREEMPT",
    "CONFIG_DEBUG_KERNEL",
    "CONFIG_DEBUG_FS",
    "CONFIG_E1000",
    "CONFIG_MODULE_UNLOAD",
    "CONFIG_PCI",
    "CONFIG_INET",
    "CONFIG_SERIAL_8250_CONSOLE",
    "CONFIG_BLK_DEV_INITRD",
]
"""Symbols a guest is useless without: a build whose final configuration lost
one of these (or one of the recipe's ``checks``) stops. Any other fragment
symbol the tree does not offer is reported and the build goes on."""

SHIM_DIR = "/otto-shims"
_SHIMS = {
    "date": '#!/bin/sh\nexec /bin/date -u -d "@$SOURCE_DATE_EPOCH" "$@"\n',
    "whoami": '#!/bin/sh\necho "$KBUILD_BUILD_USER"\n',
    "hostname": '#!/bin/sh\necho "$KBUILD_BUILD_HOST"\n',
    "dnsdomainname": "#!/bin/sh\necho\n",
    "domainname": "#!/bin/sh\necho\n",
    # kbuild's cmd_gzip reads stdin, and gzip then stamps its header with the
    # current time: both the built-in initramfs and the compressed vmlinux.
    "gzip": '#!/bin/sh\nexec /bin/gzip -n "$@"\n',
}

_FIXED_TIME_H = """#include <sys/types.h>
#include <time.h>
static time_t otto_fixed_time(time_t *t)
{
\ttime_t v = (time_t)OTTO_EPOCH;
\tif (t)
\t\t*t = v;
\treturn v;
}
#define time(t) otto_fixed_time(t)
"""
"""Forced into ``usr/gen_init_cpio.c`` only, through kbuild's per-object
``HOSTCFLAGS_gen_init_cpio.o``: the program stamps the built-in initramfs's
members with ``time(NULL)``."""

DEV_NODES = [
    ("console", 5, 1),
    ("kmsg", 1, 11),
    ("null", 1, 3),
    ("ptmx", 5, 2),
    ("random", 1, 8),
    ("tty", 5, 0),
    ("ttyS0", 4, 64),
    ("ttyS1", 4, 65),
    ("urandom", 1, 9),
    ("zero", 1, 5),
]
"""Static nodes: 2.6.16 has no devtmpfs, and the kernel opens /dev/console
from the initramfs before /init runs."""

SYSLOG_FILE = "/tmp/messages"  # noqa: S108 - a path in the guest's tmpfs, not on this host
"""Where the guest's syslogd writes: tmpfs, never the console."""

SYSLOG_ROTATE_KB = 64
"""syslogd rotates its file at this size and keeps one old copy, so the log holds
at most about twice this in RAM however many logins a boot sees."""

_RCS = """#!/bin/sh
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sysfs /sys
/bin/busybox mount -t devpts devpts /dev/pts
/bin/busybox mount -t tmpfs tmpfs /tmp
/bin/busybox --install -s /bin
# login writes a syslog line on every login, and without /dev/log that line
# goes to the console. On 2.6.16 under QEMU the serial console stops sending
# userland output, so those lines fill its buffer and a later login blocks
# before its shell. syslogd keeps them in a bounded tmpfs file instead. It forks
# before it binds /dev/log, so rcS (which init runs to its end before telnetd,
# dropbear or getty) waits for the socket.
/bin/busybox syslogd -O @SYSLOG_FILE@ -s @SYSLOG_ROTATE_KB@ -b 1
n=0
while [ ! -S /dev/log ] && [ "$n" -lt 100 ]; do
    /bin/busybox usleep 50000
    n=$((n + 1))
done
[ -S /dev/log ] || echo "OTTO_GUEST syslogd did not bind /dev/log" > /dev/kmsg
# The lab address comes from the kernel command line (otto.ip=, otto.mask=,
# otto.gw=, otto.host=), so one image serves every guest of a word size.
ip=10.0.2.15
mask=255.255.255.252
gw=
host=kmodcov-guest
for word in $(cat /proc/cmdline); do
    case "$word" in
        otto.ip=*) ip="${word#otto.ip=}" ;;
        otto.mask=*) mask="${word#otto.mask=}" ;;
        otto.gw=*) gw="${word#otto.gw=}" ;;
        otto.host=*) host="${word#otto.host=}" ;;
    esac
done
ifconfig lo 127.0.0.1 netmask 255.0.0.0 up
ifconfig eth0 "$ip" netmask "$mask" up
[ -n "$gw" ] && route add default gw "$gw"
hostname "$host"
# BusyBox rmmod reads /lib/modules/<release>.
mkdir -p "/lib/modules/$(uname -r)"
echo "OTTO_GUEST_UP kernel=$(uname -r) ip=$ip" > /dev/kmsg
""".replace("@SYSLOG_FILE@", SYSLOG_FILE).replace("@SYSLOG_ROTATE_KB@", str(SYSLOG_ROTATE_KB))

_SSHD = """#!/bin/sh
# The host key is made at first start, so the image carries no secret and
# stays byte-identical between builds.
key=/etc/dropbear/dropbear_rsa_host_key
[ -s "$key" ] || /bin/dropbearkey -t rsa -s 1024 -f "$key" > /dev/null 2>&1
exec /bin/dropbear -F -r "$key" -p 22
"""

_INITTAB = """::sysinit:/bin/busybox sh /etc/init.d/rcS
::respawn:/bin/busybox telnetd -F -l /bin/login
::respawn:/bin/busybox sh /etc/init.d/sshd
ttyS0::respawn:/bin/busybox getty -L 115200 ttyS0 vt100
::restart:/bin/busybox init
::ctrlaltdel:/bin/busybox reboot
"""

_DROPBEAR_BUILD = """set -e
apk add --no-network /b/apks/*.apk >/b/apk.log 2>&1
cd /b/dropbear-2012.55
./configure --disable-zlib --disable-lastlog --disable-utmp --disable-utmpx \
    --disable-wtmp --disable-wtmpx --disable-pututline --disable-pututxline >/b/configure.log 2>&1
make PROGRAMS="dropbear dropbearkey" STATIC=1 -j2 >/b/make.log 2>&1
strip dropbear dropbearkey
cp dropbear dropbearkey /b/
"""

# The guest tests' fault markers plus the smoke's own: the lockdep banner, the
# module loader's relocation refusals and rcS's syslogd check. The smoke's own come
# first, so a hit reads as the longer "WARNING: at".
_BAD_CONSOLE = markers_pattern(
    r"WARNING: at",
    r"kernel BUG",
    r"INFO: inconsistent",
    r"INFO: trying to register",
    r"=====================",
    r"Call Trace",
    r"Unknown rel(?:a|ocation)",
    r"syslogd did not bind",
)


def console_findings(console: str) -> "list[str]":
    """Return the distinct oops, BUG, lockdep, WARN, leak, hung-task and relocation markers."""
    return sorted({m.group(0) for m in _BAD_CONSOLE.finditer(console)})


TELNET_READY_TIMEOUT_S = 120
"""How long a smoke boot may take until its telnet port offers ``login:``: kg2632-64
needs about 20 s with kmemleak on, and lanes beside other work run slower."""

POWEROFF_TIMEOUT_S = 30
"""How long QEMU (``-no-reboot``) may take to exit after ``poweroff -f`` in the guest."""


class PinMismatchError(RuntimeError):
    """A file does not match the sha256 the recipe pins for it."""


def load_recipe() -> dict:
    """Return the committed recipe."""
    return json.loads((RECIPE_DIR / "recipe.json").read_text())


GUEST_IDS = guest_ids(load_recipe())
"""Every guest id the recipe defines, variants after their base."""

_DEFAULT_STAMP_HEADERS = ["include/linux/autoconf.h", "include/config/auto.conf"]


def build_column(kernel: dict, recipe: dict) -> str:
    """Return the provisioning column whose image builds *kernel*."""
    return kernel.get("build_column", recipe["images"]["kernel_column"])


def build_image_name(kernel: dict, recipe: dict) -> str:
    """Return the docker image that builds *kernel*."""
    if "build_column" not in kernel:
        return recipe["images"]["kernel"]
    return f"otto-kmodcov-kernel:{kernel['build_column']}"


def host_cc(kernel: dict) -> str:
    """Return the compiler for host programs of *kernel*'s build."""
    return kernel.get("hostcc", "gcc-4.7")


def make_vars(kernel: dict) -> "list[str]":
    """Return the extra ``make`` variables of *kernel*, sorted and shell-quoted."""
    return sorted(shlex.quote(f"{k}={v}") for k, v in kernel.get("make_vars", {}).items())


@dataclasses.dataclass(frozen=True)
class TreeRules:
    """Extra files a module build reads that the default trimming drops.

    Each pattern is an :func:`fnmatch.fnmatchcase` pattern on the POSIX path relative
    to the source (``keep_src``) or the O= tree (``keep_o``); ``*`` crosses ``/``. A
    match keeps a file; a rule never removes one. A path both sides keep is taken
    from the O= tree, with or without rules.
    """

    keep_src: "tuple[str, ...]" = ()
    keep_o: "tuple[str, ...]" = ()


def tree_rules(kernel: dict, recipe: dict) -> TreeRules:
    """Return the trimming rule set *kernel* names, or the default without one."""
    name = kernel.get("tree_rules")
    if name is None:
        return TreeRules()
    defined = recipe.get("tree_rules", {})
    if name not in defined:
        raise BuildError(
            f"tree rule set {name!r} is not defined; the recipe defines {sorted(defined)}"
        )
    rules = defined[name]
    if not isinstance(rules, dict):
        raise BuildError(f"tree rule set {name!r} must be an object with keep_src and keep_o")
    unknown = sorted(set(rules) - {"keep_src", "keep_o"})
    if unknown:
        raise BuildError(f"tree rule set {name!r} has unknown keys {unknown}")
    for key in ("keep_src", "keep_o"):
        value = rules.get(key, [])
        if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
            raise BuildError(f"tree rule set {name!r}: {key} must be a list of patterns")
    return TreeRules(
        keep_src=tuple(rules.get("keep_src", ())), keep_o=tuple(rules.get("keep_o", ()))
    )


def entry_unready(gid: str, kernel: dict, recipe: dict) -> "str | None":
    """Return why *gid*'s recipe entry cannot be built or booted, or ``None``.

    Its tree rule set must be well formed, and an entry that is not 2.6 must name
    ``smoke.release_regex``: the default matches only a 2.6 ``uname -r``.
    """
    try:
        tree_rules(kernel, recipe)
    except BuildError as exc:
        return f"{gid}: {exc}"
    if not kernel.get("version", "2.6.").startswith("2.6.") and "release_regex" not in kernel.get(
        "smoke", {}
    ):
        return f"{gid}: version {kernel['version']} needs smoke.release_regex in the recipe"
    return None


def _kept_by(rel: Path, patterns: "tuple[str, ...]") -> bool:
    posix = rel.as_posix()
    return any(fnmatch.fnmatchcase(posix, p) for p in patterns)


def stamp_paths(kernel: dict) -> "list[str]":
    """Return the O=-relative files whose kconfig write time is normalised."""
    return [".config", *kernel.get("stamp_headers", _DEFAULT_STAMP_HEADERS)]


def _recorded_entry(kernel: dict) -> dict:
    """Return *kernel* as its source record carries it: without its replacing variants.

    A replacing variant shares nothing a base's build reads, so the base's record is
    the same with or without one.
    """
    variants = kernel.get("variants")
    if not variants or not any(v.get("replace") for v in variants.values()):
        return kernel
    kept = {name: v for name, v in variants.items() if not v.get("replace")}
    entry = {k: v for k, v in kernel.items() if k != "variants"}
    if kept:
        entry["variants"] = kept
    return entry


def source_record(gid: str, kernel: dict, recipe: dict, build_image: "dict[str, str]") -> str:
    """Return the ``recipe.json`` text a guest's source archive carries."""
    if "build_column" in kernel:
        column = kernel["build_column"]
        pins = (
            f"built by scripts/provision_kmodcov_kernels.sh, column {column}: the base image "
            "pinned by image ID and the debs pinned by sha256 in "
            f"scripts/kmodcov_guests/toolchains/{column}.debs; the image carries the hash of "
            "that recipe as its label otto.kmodcov.recipe"
        )
    else:
        pins = recipe["images"]["kernel_pins"]
    return (
        json.dumps(
            {
                "id": gid,
                "kernel": _recorded_entry(kernel),
                "build_env": recipe["build_env"],
                "build_image": build_image,
                "kernel_image_pins": pins,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


def sha256_of(path: Path) -> str:
    """Return the hex sha256 of *path*."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(path: Path, expected: str) -> None:
    """Refuse *path* unless its sha256 is *expected*."""
    got = sha256_of(path)
    if got != expected:
        raise PinMismatchError(
            f"{path}: sha256 {got} does not match the pin {expected} in "
            f"{RECIPE_DIR / 'recipe.json'}; re-pin after checking the new bytes, never skip"
        )


MIRROR_BASE_URL: "str | None" = None
"""Where the published mirror of every pinned input lives (a release on the otto
project). ``None``: the image workflow hands the published files over with
``--mirror``, and a build without it downloads from the upstream URLs. Either
way every file is checked against its pin."""


NO_PULL_ENV = "OTTO_KMODCOV_NO_PULL"
"""Set to ``1`` (as the hosted workflow does), the build is mirror-only: every pinned
input must already be on disk with its sha256, BusyBox has no fallback, and every
``docker run`` passes ``--pull never``, so nothing is fetched from outside the mirror."""


def no_pull() -> bool:
    """Return whether ``OTTO_KMODCOV_NO_PULL=1`` makes this build mirror-only."""
    return os.environ.get(NO_PULL_ENV) == "1"


class MirrorOnlyError(PinMismatchError):
    """A file is not in the mirror while ``OTTO_KMODCOV_NO_PULL=1`` refuses any download."""


def input_name(entry: dict) -> str:
    """Return the file name a pinned input is kept under, in caches and in the mirror."""
    return entry.get("name") or entry["url"].rsplit("/", 1)[1]


def fetch(entry: dict, cache: Path, search: "list[Path]") -> Path:
    """Return a verified copy of a pinned input (``url``, ``sha256``, optional ``name``).

    Local directories come first (*cache*, then *search*: a local mirror, copies
    already on disk); then the published mirror, or upstream while there is none.
    A download that does not match its pin is deleted and refused. Under
    ``OTTO_KMODCOV_NO_PULL=1`` only *search* (the ``--mirror`` directories) is read and
    nothing is downloaded: a file not there with its pinned sha256 is refused.
    """
    name, sha256 = input_name(entry), entry["sha256"]
    # Mirror-only means the mirror: a copy left in the download cache does not count.
    for where in search if no_pull() else [cache, *search]:
        candidate = where / name
        if candidate.is_file() and sha256_of(candidate) == sha256:
            return candidate
    if no_pull():
        places = ", ".join(str(p) for p in search) or "no --mirror directory"
        raise MirrorOnlyError(
            f"{name}: not in {places} with its pinned sha256 {sha256}, and "
            f"{NO_PULL_ENV}=1 refuses any download: put the mirrored file there first"
        )
    url = f"{MIRROR_BASE_URL}/{name}" if MIRROR_BASE_URL else entry["url"]
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / name
    part = target.with_name(name + ".part")
    with urllib.request.urlopen(url, timeout=60) as response, part.open("wb") as fh:  # noqa: S310
        shutil.copyfileobj(response, fh)
    try:
        verify_sha256(part, sha256)
    except PinMismatchError:
        part.unlink()
        raise
    part.replace(target)
    return target


def mirror_input(path: Path, out: Path, name: str) -> None:
    """Place a verified input in ``<out>/mirror`` under its pinned name, byte for byte."""
    target = out / "mirror" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        return
    try:
        target.hardlink_to(path)
    except OSError:
        shutil.copyfile(path, target)


def kernel_frags(kernel: dict) -> "list[Path]":
    """Return the configuration fragments a recipe kernel names, in order."""
    return [RECIPE_DIR / "config" / f for f in kernel["frags"]]


def frag_lines(paths: "list[Path]") -> "list[tuple[str, str | None]]":
    """Parse fragments into (symbol, value) in order; ``None`` means "is not set"."""
    out: "list[tuple[str, str | None]]" = []
    for path in paths:
        for line in path.read_text().splitlines():
            unset = re.fullmatch(r"# (CONFIG_\w+) is not set", line)
            if unset:
                out.append((unset.group(1), None))
            elif line.startswith("CONFIG_"):
                symbol, value = line.split("=", 1)
                out.append((symbol, value))
    return out


def _render(symbol: str, value: "str | None") -> str:
    return f"# {symbol} is not set" if value is None else f"{symbol}={value}"


def apply_frag(config: str, frag: "list[tuple[str, str | None]]") -> str:
    """Drop every spelling of the fragment's symbols from *config*, then append it."""
    symbols = {s for s, _ in frag}
    kept = []
    for line in config.splitlines():
        m = re.fullmatch(r"(CONFIG_\w+)=.*|# (CONFIG_\w+) is not set", line)
        if m and (m.group(1) or m.group(2)) in symbols:
            continue
        kept.append(line)
    return "".join(line + "\n" for line in kept + [_render(s, v) for s, v in frag])


def required_lost(
    config: str, frag: "list[tuple[str, str | None]]", required: "set[str]"
) -> "list[str]":
    """Return the *required* symbols the final configuration does not hold, sorted.

    Every required symbol is checked against *config* itself, not only those a
    fragment sets: one a fragment sets must hold that value, any other must be ``y``.
    """
    wanted = {s: v for s, v in frag if v is not None}
    lines = set(config.splitlines())
    return sorted(s for s in required if f"{s}={wanted.get(s, 'y')}" not in lines)


PLAIN_VARIANT = "plain"
"""The variant name of an image with versioned symbols, no debugfs and no debug options."""

_PLAIN_DROPPED = frozenset({"CONFIG_DEBUG_KERNEL", "CONFIG_DEBUG_FS"})
# EXPERT (3.13 on) selects DEBUG_KERNEL; i386.frag turns DEBUG_HIGHMEM on for the
# debug images. A kernel without the symbol has it absent.
_PLAIN_ABSENT = frozenset(
    {"CONFIG_DEBUG_FS", "CONFIG_MODULE_FORCE_LOAD", "CONFIG_EXPERT", "CONFIG_DEBUG_HIGHMEM"}
)


@dataclasses.dataclass(frozen=True)
class EffectiveConfig:
    """What one image is built from and what its final configuration must hold.

    ``required`` symbols must be set (to the value a fragment gives, else ``y``);
    ``absent`` ones must not be set at all, and a kernel whose Kconfig does not know
    one has it absent.
    """

    frags: "tuple[str, ...]"
    cmdline: "tuple[str, ...]"
    required: "frozenset[str]"
    absent: "frozenset[str]"
    checks: "tuple[str, ...]"
    notes: "Mapping[str, str]"


def effective_config(kernel: dict) -> EffectiveConfig:
    """Return the effective configuration of a resolved recipe entry.

    A debug image requires the core set, its checks and its ``required`` symbols and
    forbids nothing. A plain image requires the core set without ``DEBUG_KERNEL`` and
    ``DEBUG_FS``, plus ``MODVERSIONS``, its checks and its own ``required`` symbols,
    and forbids debugfs, forced module loading, ``EXPERT`` (and, from 3.13,
    ``EMBEDDED``), high-memory debugging and, unless the entry sets
    ``allow_debug_kernel``, ``DEBUG_KERNEL``.
    """
    own = {f"CONFIG_{c}" for c in kernel["checks"]} | {
        f"CONFIG_{s}" for s in kernel.get("required", [])
    }
    if kernel.get("variant") == PLAIN_VARIANT:
        required = (set(REQUIRED_SYMBOLS) - _PLAIN_DROPPED) | {"CONFIG_MODVERSIONS"} | own
        absent = set(_PLAIN_ABSENT)
        if not kernel["version"].startswith("2.6."):
            # allnoconfig turns EMBEDDED on where the kernel marks it so (4.4,
            # 5.4); it selects EXPERT. A 2.6 image sets EMBEDDED on purpose.
            absent.add("CONFIG_EMBEDDED")
        if not kernel.get("allow_debug_kernel"):
            absent.add("CONFIG_DEBUG_KERNEL")
    else:
        required = set(REQUIRED_SYMBOLS) | own
        absent = set()
    return EffectiveConfig(
        frags=tuple(kernel["frags"]),
        cmdline=tuple(kernel.get("cmdline", [])),
        required=frozenset(required),
        absent=frozenset(absent),
        checks=tuple(kernel["checks"]),
        notes=types.MappingProxyType(dict(kernel.get("check_notes", {}))),
    )


def required_symbols(kernel: dict) -> "set[str]":
    """Return the symbols a guest's build stops without: its effective ``required`` set."""
    return set(effective_config(kernel).required)


def config_violations(config_text: str, eff: EffectiveConfig) -> "list[str]":
    """Return how a built ``.config`` breaks the promise of *eff*, sorted by symbol.

    A required symbol not set is ``"<symbol> is not set"``; an absent one set (``y``,
    ``m`` or a value) is ``"<symbol> is set"``. A symbol with no line at all, which is
    what a kernel whose Kconfig does not know it writes, is not set.
    """
    values = {}
    for line in config_text.splitlines():
        m = re.fullmatch(r"(CONFIG_\w+)=(.*)", line)
        if m:
            values[m.group(1)] = m.group(2)
    found = [(s, f"{s} is not set") for s in eff.required if s not in values]
    found += [(s, f"{s} is set") for s in eff.absent if s in values]
    return [text for _, text in sorted(found)]


_CRC_MAX = 0xFFFFFFFF
"""The largest symbol version: a CRC is 32 bits."""
_NAMESPACED = 5
"""The fields of a ``Module.symvers`` line that carries a namespace."""


def symvers_problems(text: str) -> "list[str]":
    """Return what is wrong with a ``Module.symvers``, empty when it is usable.

    A line has three to five tab-separated fields: ``crc symbol module``, then more
    on later trees (measured: three on 2.6.16, four on 2.6.25, a fifth, the
    namespace, on modern trees). The CRC is ``0x`` and at most 32 bits of
    hexadecimal; the symbol and module are not empty (with five fields the module is
    the third or, after an empty namespace, the fourth); one symbol never carries two
    CRCs. The other fields are not interpreted. One zero CRC is legitimate (2.6.32
    carries one); a file where every CRC is zero holds no version.
    """
    problems = []
    crcs: "dict[str, int]" = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        fields = line.rstrip("\r").split("\t")
        if (
            len(fields) not in (3, 4, 5)
            or not re.fullmatch(r"0x[0-9a-fA-F]+", fields[0])
            or int(fields[0], 16) > _CRC_MAX
            or not fields[1]
            or not (fields[2] or (len(fields) == _NAMESPACED and fields[3]))
        ):
            problems.append(f"line {number} is not a symbol version: {line[:60]!r}")
            continue
        crc = int(fields[0], 16)
        if crcs.get(fields[1], crc) != crc:
            problems.append(f"line {number}: {fields[1]} is listed again with another CRC")
        crcs.setdefault(fields[1], crc)
    if not crcs and not problems:
        problems.append("Module.symvers is empty")
    elif crcs and not any(crcs.values()):
        problems.append("every CRC in Module.symvers is zero")
    return problems


def _capped(problems: "list[str]", limit: int = 5) -> "list[str]":
    """Return the first *limit* of *problems*, then a count of the rest."""
    if len(problems) <= limit:
        return problems
    return [*problems[:limit], f"and {len(problems) - limit} more"]


def versioned(eff: EffectiveConfig) -> bool:
    """Whether *eff* promises versioned symbols, so its build tree must carry them."""
    return "CONFIG_MODVERSIONS" in eff.required


def tree_refusal(gid: str, tree: Path) -> "str | None":
    """Return why a versioned build's trimmed *tree* cannot build versioned modules."""
    found: "list[str]" = []
    symvers = tree / "Module.symvers"
    if not symvers.is_file():
        found.append("Module.symvers is missing")
    else:
        found += _capped(symvers_problems(symvers.read_text(errors="replace")))
    genksyms = tree / "scripts" / "genksyms" / "genksyms"
    if not genksyms.is_file():
        found.append("scripts/genksyms/genksyms is missing")
    elif not genksyms.stat().st_size or not os.access(genksyms, os.X_OK):
        found.append("scripts/genksyms/genksyms is empty or not executable")
    if not found:
        return None
    return f"{gid}: the build tree cannot version modules: {found}"


def config_refusal(gid: str, config_text: str, eff: EffectiveConfig) -> "str | None":
    """Return why *gid*'s built configuration is refused, or ``None`` when it holds."""
    found = config_violations(config_text, eff)
    if not found:
        return None
    return f"{gid}: the configuration breaks its promise: {found}"


def missing_symbols(config: str, frag: "list[tuple[str, str | None]]") -> "list[str]":
    """Return the fragment's set symbols the final configuration does not hold as given."""
    lines = set(config.splitlines())
    return [s for s, v in frag if v is not None and f"{s}={v}" not in lines]


_KCONFIG_STAMP = re.compile(
    r"^(# | \* )[A-Z][a-z]{2} [A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d \d{4}$", re.MULTILINE
)


def normalise_config_stamp(text: str, stamp: str) -> str:
    """Replace the write time kconfig puts in ``.config`` and ``autoconf.h`` with *stamp*.

    kconfig takes it from ``time()``, not from ``date``, so the shims do not reach it.
    Nothing the build compiles reads the comment.
    """
    return _KCONFIG_STAMP.sub(lambda m: m.group(1) + stamp, text)


def build_env(recipe: dict) -> "dict[str, str]":
    """Return the environment every container build runs with."""
    env = dict(recipe["build_env"])
    env["PATH"] = f"{SHIM_DIR}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    env["TZ"] = "UTC"
    env["LC_ALL"] = "C"
    return env


def _normalise(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.mtime = 0
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    if info.isdir():
        info.mode = 0o755
    elif info.isfile():
        info.mode = 0o755 if info.mode & 0o111 else 0o644
    return info


def deterministic_tar_xz(root: Path, dest: Path, arcname: str) -> Path:
    """Write *root* as ``dest`` (tar.xz): sorted members, owner 0, mtime 0."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    paths = [root, *sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix())]
    tmp = dest.with_name(dest.name + ".tmp")
    with tarfile.open(tmp, "w:xz", format=tarfile.GNU_FORMAT, preset=6) as tar:
        for path in paths:
            rel = path.relative_to(root).as_posix()
            name = arcname if rel == "." else f"{arcname}/{rel}"
            tar.add(path, arcname=name, recursive=False, filter=_normalise)
    tmp.replace(dest)
    return dest


def initramfs_entries(busybox: Path, dropbear: Path, dropbearkey: Path) -> "list[CpioEntry]":
    """Every member of one word size's initramfs, sorted by name."""
    dirs = [
        "bin",
        "dev",
        "dev/pts",
        "etc",
        "etc/dropbear",
        "etc/init.d",
        "lib",
        "lib/modules",
        "proc",
        "root",
        "sys",
        "tmp",
    ]
    entries = [CpioEntry(d, 0o040755) for d in dirs]
    entries += [CpioEntry(f"dev/{n}", 0o020600, rdev=(a, b)) for n, a, b in DEV_NODES]
    entries += [
        CpioEntry("bin/busybox", 0o100755, busybox.read_bytes()),
        CpioEntry("bin/dropbear", 0o100755, dropbear.read_bytes()),
        CpioEntry("bin/dropbearkey", 0o100755, dropbearkey.read_bytes()),
        CpioEntry("init", 0o120777, b"bin/busybox"),
        CpioEntry("etc/inittab", 0o100644, _INITTAB.encode()),
        CpioEntry("etc/init.d/rcS", 0o100755, _RCS.encode()),
        CpioEntry("etc/init.d/sshd", 0o100755, _SSHD.encode()),
        CpioEntry("etc/passwd", 0o100644, b"root:x:0:0:root:/root:/bin/sh\n"),
        CpioEntry("etc/shadow", 0o100600, f"root:{ROOT_SHADOW_HASH}:0:0:99999:7:::\n".encode()),
        CpioEntry("etc/group", 0o100644, b"root:x:0:\n"),
    ]
    return sorted(entries, key=lambda e: e.name)


def build_initramfs_bytes(busybox: Path, dropbear: Path, dropbearkey: Path) -> bytes:
    """One word size's gzipped initramfs, byte-identical for identical inputs."""
    return gzip.compress(cpio_newc(initramfs_entries(busybox, dropbear, dropbearkey)), mtime=0)


# --- container and host plumbing (exercised by the build itself) -------------


def _docker(
    image: str,
    mounts: "dict[Path, str]",
    command: str,
    log: Path,
    *,
    platform: str = "linux/amd64",
    env: "dict[str, str] | None" = None,
    network: bool = False,
) -> int:
    args = ["docker", "run", "--rm", "--platform", platform, "--hostname", "otto"]
    # Mirror-only: an image that was not loaded is refused, never resolved from a registry.
    args += ["--pull", "never"] if no_pull() else []
    args += [] if network else ["--network", "none"]
    args += ["-u", f"{os.getuid()}:{os.getgid()}"] if image.startswith("otto-") else []
    for host, guest in mounts.items():
        args += ["-v", f"{host}:{guest}"]
    for key, value in (env or {}).items():
        args += ["-e", f"{key}={value}"]
    args += ["-w", "/work", image, "sh", "-c", command]
    with log.open("a") as fh:
        fh.write(f"$ {command}\n")
        fh.flush()
        return subprocess.run(  # noqa: S603 -- fixed docker argv, no shell
            args, stdout=fh, stderr=subprocess.STDOUT, check=False
        ).returncode


def image_record(
    image: str, name: "str | None" = None, *, pinned: "list[str] | None" = None
) -> "dict[str, str]":
    """Return the image ID (and its ``otto.kmodcov.recipe`` label, if any) a build ran in.

    *name*, when given, is what the record calls the image: the recipe's pinned name
    for one that was run by its image ID. *pinned*, when it is the recipe's pair of IDs
    for one image (manifest digest first, see :func:`local_image_id`), makes the record
    name the first of them whichever one docker reports, so the record of one image is
    the same bytes on either image store. Anything else, and any image outside the
    pair, is recorded by the ID docker reports.
    """
    out = subprocess.run(  # noqa: S603 -- docker with fixed arguments, no shell
        ["docker", "image", "inspect", "--format", "{{json .}}", image],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    info = json.loads(out)
    labels = (info.get("Config") or {}).get("Labels") or {}
    local = info["Id"]
    return {
        "image": name or image,
        "id": pinned[0] if _is_id_pair(pinned) and local in pinned else local,
        "recipe_label": labels.get("otto.kmodcov.recipe", ""),
    }


# A mirrored image is pinned by two IDs: its manifest digest and its config digest.
IDS_PER_IMAGE = 2


def _is_id_pair(pinned: object) -> bool:
    """Whether *pinned* is one image's two pinned IDs, each a full ``sha256:`` digest."""
    return (
        isinstance(pinned, list)
        and len(pinned) == IDS_PER_IMAGE
        and all(isinstance(p, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", p) for p in pinned)
    )


def _reported_ids(pinned: "list[str]") -> "dict[str, str]":
    """Map each of *pinned*, in order, to the ID ``docker image inspect`` reports for it.

    An image not found is left out. It stops at the first one reported as itself.
    """
    reported: "dict[str, str]" = {}
    for want in pinned:
        done = subprocess.run(  # noqa: S603 -- docker with fixed arguments, no shell
            ["docker", "image", "inspect", "--format", "{{.Id}}", want],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        if not done.returncode and done.stdout.strip():
            reported[want] = done.stdout.strip()
            if reported[want] == want:
                break
    return reported


def local_image_id(pinned: "list[str]") -> "str | None":
    """Return the pinned ID docker reports for a loaded image, or ``None``.

    A loaded ``docker save`` tarball has a different local image ID on each docker image
    store: its manifest (or manifest list) digest on the containerd store, its config digest
    on the classic store. *pinned* lists the IDs to accept; the first one ``docker image
    inspect`` reports as the image's own ID is returned.
    """
    return next((w for w, got in _reported_ids(pinned).items() if got == w), None)


def dropbear_image(word: str, recipe: dict) -> str:
    """Return the image the dropbear build of *word* runs in.

    That is the recipe's ``name@digest``. Under ``OTTO_KMODCOV_NO_PULL=1`` it is the
    local image ID instead, which must be one of the two pinned in
    ``images.dropbear_image_ids`` (manifest digest, config digest: see
    :func:`local_image_id`): a ``docker save`` tarball loaded with ``docker load``
    carries no registry digest, so only the ID finds it, and an image loaded under
    neither ID is refused, naming both.
    """
    key = f"dropbear-{word}"
    if not no_pull():
        return recipe["images"][key]
    pinned = recipe["images"].get("dropbear_image_ids", {}).get(key, "TO-FETCH")
    if not _is_id_pair(pinned):
        raise MirrorOnlyError(
            f"{key}: no pinned image ID for {recipe['images'][key]} (read {pinned!r}), and "
            f"{NO_PULL_ENV}=1 runs images by ID only"
        )
    reported = _reported_ids(pinned)
    image_id = next((w for w, got in reported.items() if got == w), None)
    if image_id:
        return image_id
    both = " or ".join(pinned)
    found = sorted(set(reported.values()))
    if found:
        raise MirrorOnlyError(
            f"{key}: the local image is {', '.join(found)}, not the pinned {both} "
            f"({recipe['images'][key]})"
        )
    raise MirrorOnlyError(
        f"{key}: image {both} ({recipe['images'][key]}) is not loaded, and "
        f"{NO_PULL_ENV}=1 never pulls: docker load its mirrored tarball first"
    )


PROVISION_SCRIPT = REPO_ROOT / "scripts" / "provision_kmodcov_kernels.sh"


def provision_recipe(column: str, script: Path = PROVISION_SCRIPT) -> str:
    """Return the image recipe hash ``provision_kmodcov_kernels.sh`` computes for *column*.

    The script is sourced as is (its source guard keeps ``main`` from running) and its
    own ``recipe_for`` answers, so this never drifts from what provisioning stamps on
    the image. A column the script does not know, or any failure, is a BuildError
    carrying the script's own error output.
    """
    program = (
        'source "$1"; column_field "$2" 1 >/dev/null '
        '|| { echo "$2 is not a column of $1" >&2; exit 1; }; recipe_for "$2"'
    )
    done = subprocess.run(  # noqa: S603 -- bash with a fixed program and arguments
        ["bash", "-c", program, "bash", str(script), column],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    recipe = done.stdout.strip()
    if done.returncode or not re.fullmatch(r"[0-9a-f]{64}", recipe):
        raise BuildError(
            f"could not compute the {column} image recipe from {script} "
            f"(exit {done.returncode}): {done.stderr.strip() or recipe or 'no output'}"
        )
    return recipe


def column_unready(column: str, script: Path = PROVISION_SCRIPT) -> "str | None":
    """Return why provisioning cannot yet build *column*, or ``None`` when it can.

    The script is sourced as ``provision_recipe`` sources it (its source guard keeps
    ``main`` from running) and its own ``column_ready`` answers; a script without
    ``column_ready`` treats every column as ready. A script that is missing, or that
    fails or exits while being sourced, is itself a refusal. The script is sourced as a
    command of its own under errexit: on the left of ``||`` bash would ignore errexit
    inside it, and a command failing part-way would go unnoticed. The ``sourced`` line
    catches a script that exits early with status 0.
    """
    program = (
        'set -e; source "$1"; echo sourced; '
        'if declare -F column_ready >/dev/null; then column_ready "$2"; fi'
    )
    done = subprocess.run(  # noqa: S603 -- bash with a fixed program and arguments
        ["bash", "-c", program, "bash", str(script), column],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    stderr = done.stderr.strip()
    if "sourced" not in done.stdout.splitlines():
        return f"{column}: could not source {script} (exit {done.returncode})" + (
            f": {stderr}" if stderr else ""
        )
    if done.returncode:
        return stderr or f"{column} is not ready (exit {done.returncode})"
    return None


def image_pin_mismatch(image: str, label: str, expected: str) -> "str | None":
    """Return why *image* may not be built in, or ``None`` when its label is the pinned recipe."""
    if label == expected:
        return None
    found = f"label otto.kmodcov.recipe={label}" if label else "no otto.kmodcov.recipe label"
    return (
        f"{image} has {found}, but scripts/provision_kmodcov_kernels.sh's recipe hash is "
        f"{expected}: re-run the provisioning script to rebuild the image from its pins"
    )


def _arch_dir(src: Path, arch: str) -> str:
    return "x86" if (src / "arch" / "x86").is_dir() else arch


class BuildError(RuntimeError):
    """A build or configuration step failed; the message names its log."""


def _make(kernel: dict, recipe: dict) -> str:
    epoch = recipe["build_env"]["SOURCE_DATE_EPOCH"]
    return " ".join(
        [
            "make -C /work/src O=/work/o",
            f"ARCH={kernel['arch']}",
            shlex.quote(f"CC={kernel['cc']}"),
            shlex.quote(f"HOSTCC={host_cc(kernel)}"),
            shlex.quote(
                f"HOSTCFLAGS_gen_init_cpio.o=-include /otto-shims/fixed_time.h -DOTTO_EPOCH={epoch}"
            ),
            *make_vars(kernel),
        ]
    )


_O_SKIP = re.compile(r"(\.o|\.ko|\.a|\.mod\.c|\.cmd|\.gz|\.bin|\.elf|\.lds|\.s)$")


def _o_dropped(rel: Path) -> bool:
    """Whether the default trimming drops *rel* of the O= tree."""
    if rel.parts[0] in ("include2", "source", "usr") or rel.as_posix() in (
        "Makefile",
        "vmlinux",
        ".config.old",  # oldconfig's backup: only kconfig's write time differs
    ):
        return True
    generated = "boot" in rel.parts or rel.name.startswith(".tmp") or _O_SKIP.search(rel.name)
    return bool(generated) and (rel.parts[0] != "scripts" or rel.name.endswith((".o", ".cmd")))


def _trimmed_tree(
    src: Path, o: Path, arch_dir: str, dest: Path, rules: TreeRules = TreeRules()
) -> None:
    """Merge what an out-of-tree module build reads from the source and the O= tree.

    *rules* keeps files the default drops; it never drops one the default keeps. The
    O= tree is merged second, so where both sides keep a path the O= copy wins.
    """
    keep_asm = {"asm-generic", f"asm-{arch_dir}"}
    if arch_dir == "x86_64":
        keep_asm.add("asm-i386")  # 2.6.16's x86_64 headers include some of i386's
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        parts = rel.parts
        if path.is_dir() and not path.is_symlink():
            continue
        top = parts[0]
        keep = False
        if top == "scripts" or len(parts) == 1:
            keep = True
        elif top == "include":
            keep = not (len(parts) > 1 and parts[1].startswith("asm-") and parts[1] not in keep_asm)
        elif top == "arch" and len(parts) > 1 and parts[1] == arch_dir:
            keep = (
                parts[2:3] == ("include",)
                or re.match(r"(Makefile|Kbuild|Kconfig)", rel.name) is not None
            )
        elif re.match(r"(Makefile|Kbuild|Kconfig)", rel.name):
            keep = True
        if keep or _kept_by(rel, rules.keep_src):
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if path.is_symlink():
                target.symlink_to(path.readlink())
            else:
                shutil.copy2(path, target)
    for path in sorted(o.rglob("*")):
        rel = path.relative_to(o)
        if path.is_dir() and not path.is_symlink():
            continue
        if not _kept_by(rel, rules.keep_o) and _o_dropped(rel):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            target.unlink()
        if path.is_symlink():
            link = str(path.readlink())
            if link.startswith("/work/src/"):
                link = os.path.relpath(dest / link[len("/work/src/") :], target.parent)
            target.symlink_to(link)
        else:
            shutil.copy2(path, target)


def build_kernel(
    gid: str, recipe: dict, out: Path, work_root: Path, cache: Path, search: "list[Path]", jobs: int
) -> None:
    """Build one guest kernel and write its outputs; its work tree is deleted however it ends."""
    work = work_root / gid
    if work.exists():
        shutil.rmtree(work)
    try:
        _build_kernel(gid, recipe, out, work, cache, search, jobs)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _build_kernel(
    gid: str, recipe: dict, out: Path, work: Path, cache: Path, search: "list[Path]", jobs: int
) -> None:
    kernel = kernel_entry(recipe, gid)
    image = build_image_name(kernel, recipe)
    build_image = image_record(image)
    refused = image_pin_mismatch(
        build_image["image"],
        build_image["recipe_label"],
        provision_recipe(build_column(kernel, recipe)),
    )
    if refused:
        raise BuildError(f"{gid}: {refused}")
    rules = tree_rules(kernel, recipe)
    (work / "shims").mkdir(parents=True)
    log = out / f"{gid}-build.log"
    log.write_text("")
    for name, body in _SHIMS.items():
        shim = work / "shims" / name
        shim.write_text(body)
        shim.chmod(0o755)
    (work / "shims" / "fixed_time.h").write_text(_FIXED_TIME_H)
    tarball = fetch(kernel["source"], cache, search)
    mirror_input(tarball, out, input_name(kernel["source"]))
    started = time.monotonic()
    subprocess.run(  # noqa: S603 -- tar with fixed arguments on a verified file, no shell
        ["tar", "-xf", str(tarball), "-C", str(work)],  # noqa: S607
        check=True,
    )
    (work / f"linux-{kernel['version']}").rename(work / "src")
    for patch in kernel["patches"]:
        with log.open("a") as fh:
            fh.write(f"$ patch -p1 < {patch}\n")
            fh.flush()
            subprocess.run(  # noqa: S603 -- patch with fixed arguments, no shell
                [  # noqa: S607
                    "patch",
                    "-p1",
                    "--no-backup-if-mismatch",
                    "-i",
                    str(RECIPE_DIR / "patches" / patch),
                ],
                cwd=work / "src",
                stdout=fh,
                stderr=subprocess.STDOUT,
                check=True,
            )
    (work / "o").mkdir()
    mounts = {work: "/work", work / "shims": SHIM_DIR}
    env = build_env(recipe)
    make = _make(kernel, recipe)

    def run(cmd: str) -> None:
        rc = _docker(image, mounts, cmd, log, env=env)
        if rc:
            raise BuildError(f"{gid}: `{cmd}` exited {rc}; see {log}")

    run(f"{make} allnoconfig")
    frag = frag_lines(kernel_frags(kernel))
    config_path = work / "o" / ".config"
    for _ in range(3):
        config_path.write_text(apply_frag(config_path.read_text(), frag))
        run(f"yes '' | {make} oldconfig")
    config = config_path.read_text()
    missing = missing_symbols(config, frag)
    eff = effective_config(kernel)
    lost = required_lost(config, frag, set(eff.required))
    with log.open("a") as fh:
        fh.write(f"fragment symbols the tree did not keep: {missing}\n")
    if lost:
        raise BuildError(f"{gid}: the configuration lost {lost}; see {log}")
    broken = config_refusal(gid, config, eff)
    if broken:
        raise BuildError(f"{broken}; see {log}")
    run(f"{make} -j{jobs} bzImage")
    run(f"{make} -j{jobs} modules")
    stamp = recipe["build_env"]["KBUILD_BUILD_TIMESTAMP"]
    for stamped in (work / "o" / rel for rel in stamp_paths(kernel)):
        if stamped.is_file():
            stamped.write_text(normalise_config_stamp(stamped.read_text(), stamp))
    elapsed = time.monotonic() - started
    arch_dir = _arch_dir(work / "src", kernel["arch"])
    boot = work / "o" / "arch" / arch_dir / "boot" / "bzImage"
    shutil.copyfile(boot, out / f"{gid}.bzImage")
    shutil.copyfile(config_path, out / f"{gid}-config")
    tree = work / "buildtree"
    _trimmed_tree(work / "src", work / "o", arch_dir, tree, rules)
    if versioned(eff):
        unversioned = tree_refusal(gid, tree)
        if unversioned:
            raise BuildError(f"{unversioned}; see {log}")
    deterministic_tar_xz(tree, out / f"{gid}-buildtree.tar.xz", f"{gid}-buildtree")
    # The record: everything but the upstream snapshot, which the mirror holds
    # once, under its pinned name.
    source = work / "source"
    (source / "patches").mkdir(parents=True)
    (source / "config").mkdir()
    for patch in kernel["patches"]:
        shutil.copyfile(RECIPE_DIR / "patches" / patch, source / "patches" / patch)
    for f in kernel["frags"]:
        shutil.copyfile(RECIPE_DIR / "config" / f, source / "config" / f)
    shutil.copyfile(config_path, source / "config" / f"{gid}-config")
    (source / "recipe.json").write_text(source_record(gid, kernel, recipe, build_image))
    deterministic_tar_xz(source, out / f"{gid}-source.tar.xz", f"{gid}-source")
    with log.open("a") as fh:
        fh.write(f"built in {elapsed:.0f} s\n")
    print(f"{gid}: built in {elapsed:.0f} s")


def _dropbear_key(word: str, recipe: dict) -> str:
    """Return a hash of everything the dropbear build of *word* depends on."""
    parts = {
        "source": recipe["userland_sources"][f"dropbear-{recipe['userland'][word]['dropbear']}"],
        "apks": recipe["dropbear_apks"][word],
        "image": recipe["images"][f"dropbear-{word}"],
        "script": _DROPBEAR_BUILD,
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _dropbear(
    word: str,
    recipe: dict,
    out: Path,
    work_root: Path,
    cache: Path,
    search: "list[Path]",
    log: Path,
) -> "tuple[Path, Path]":
    """Build (or reuse, when nothing it depends on changed) static dropbear for *word*."""
    work = work_root / f"userland-{word}"
    binaries = (work / "dropbear", work / "dropbearkey")
    key = _dropbear_key(word, recipe)
    stamp = work / "inputs.sha256"
    if all(b.is_file() for b in binaries) and stamp.is_file() and stamp.read_text() == key:
        return binaries
    if work.exists():
        shutil.rmtree(work)
    src = recipe["userland_sources"][f"dropbear-{recipe['userland'][word]['dropbear']}"][0]
    tarball = fetch(src, cache, search)
    mirror_input(tarball, out, input_name(src))
    (work / "apks").mkdir(parents=True)
    for apk in recipe["dropbear_apks"][word]:
        path = fetch(apk, cache, search)
        mirror_input(path, out, input_name(apk))
        shutil.copyfile(path, work / "apks" / input_name(apk))
    subprocess.run(  # noqa: S603 -- tar with fixed arguments on a verified file, no shell
        ["tar", "-xf", str(tarball), "-C", str(work)],  # noqa: S607
        check=True,
    )
    # The i386/alpine 3.5 image declares itself amd64 in its manifest; its
    # userland is i686 all the same, so both run as linux/amd64.
    platform = "linux/amd64"
    rc = _docker(
        dropbear_image(word, recipe),
        {work: "/b"},
        _DROPBEAR_BUILD + f"chown -R {os.getuid()}:{os.getgid()} /b\n",
        log,
        platform=platform,
    )
    if rc:
        raise BuildError(f"dropbear for {word}-bit exited {rc}; see {log} and {work}/make.log")
    shutil.rmtree(work / "dropbear-2012.55")
    shutil.rmtree(work / "apks")
    stamp.write_text(key)
    return binaries


def select_busybox(release: BusyBoxRelease, search: "list[Path]") -> Path:
    """Return the first copy of *release* in *search* that passes its pin, else the cached one.

    The ``--mirror`` directories are read first, so a build from the inputs mirror
    never asks another host; a copy there that fails verification is passed over.
    With none, :func:`busybox_binary` supplies it (its cache, then its own sources),
    except under ``OTTO_KMODCOV_NO_PULL=1``, where a missing, unpinned or mismatched
    mirror copy is refused.
    """
    reasons = []
    for directory in search:
        candidate = directory / release.filename
        if not candidate.is_file():
            reasons.append(f"{candidate}: missing")
            continue
        try:
            verify_busybox(release, candidate)
        except BusyBoxUnavailableError as exc:
            print(f"passed over {candidate}: {exc}", file=sys.stderr)
            reasons.append(f"{candidate}: {exc}")
            continue
        return candidate
    if no_pull():
        raise MirrorOnlyError(
            f"{release.filename}: no verified copy in the mirror "
            f"({'; '.join(reasons) or 'no --mirror given'}), and {NO_PULL_ENV}=1 "
            "refuses any other source"
        )
    return busybox_binary(release)


def build_userland(
    word: str, recipe: dict, out: Path, work_root: Path, cache: Path, search: "list[Path]"
) -> None:
    """Write one word size's initramfs and the record of the userland in it."""
    log = out / f"userland-{word}-build.log"
    log.write_text("")
    name = recipe["userland"][word]["busybox"]
    release = next(r for r in BUSYBOX_MATRIX if r.filename == name)
    busybox = select_busybox(release, search)
    mirror_input(busybox, out, release.filename)
    dropbear, dropbearkey = _dropbear(word, recipe, out, work_root, cache, search, log)
    (out / f"initramfs-{word}.cpio.gz").write_bytes(
        build_initramfs_bytes(busybox, dropbear, dropbearkey)
    )
    source = work_root / f"userland-source-{word}"
    if source.exists():
        shutil.rmtree(source)
    source.mkdir(parents=True)
    # Upstream sources go to the mirror once; the record keeps the binary's
    # published configuration (when upstream has one) and the pins.
    for key in (name, f"dropbear-{recipe['userland'][word]['dropbear']}"):
        for f in recipe["userland_sources"][key]:
            path = fetch(f, cache, search)
            mirror_input(path, out, input_name(f))
            if input_name(f).endswith(".config"):
                shutil.copyfile(path, source / input_name(f))
    (source / "userland.json").write_text(
        json.dumps(
            {
                "userland": recipe["userland"][word],
                "sources": {
                    k: recipe["userland_sources"][k]
                    for k in (name, f"dropbear-{recipe['userland'][word]['dropbear']}")
                },
                "dropbear_build": _DROPBEAR_BUILD,
                "apks": recipe["dropbear_apks"][word],
                "images": {
                    "dropbear": image_record(
                        dropbear_image(word, recipe),
                        recipe["images"][f"dropbear-{word}"],
                        pinned=recipe["images"]
                        .get("dropbear_image_ids", {})
                        .get(f"dropbear-{word}"),
                    )
                },
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    deterministic_tar_xz(source, out / f"userland-source-{word}.tar.xz", f"userland-source-{word}")
    shutil.rmtree(source)
    print(f"initramfs-{word}: {sha256_of(out / f'initramfs-{word}.cpio.gz')}")


# --- smoke ---------------------------------------------------------------------

_IAC, _DO, _DONT, _WILL, _WONT, _SB, _SE = 255, 253, 254, 251, 252, 250, 240

_SMOKE_C = """#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/init.h>
MODULE_LICENSE("GPL");
static int __init otto_smoke_init(void) { printk(KERN_INFO "OTTO_SMOKE init\\n"); return 0; }
static void __exit otto_smoke_exit(void) { printk(KERN_INFO "OTTO_SMOKE exit\\n"); }
module_init(otto_smoke_init);
module_exit(otto_smoke_exit);
"""


class _Telnet:
    """A raw telnet client that refuses every option."""

    def __init__(self, port: int) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.buf = ""

    def close(self) -> None:
        self.sock.close()

    def read_until(self, needle: str, timeout: float) -> str:
        end = time.monotonic() + timeout
        self.sock.settimeout(0.5)
        while needle not in self.buf and time.monotonic() < end:
            try:
                data = self.sock.recv(4096)
            except TimeoutError:
                continue
            if not data:
                break
            i = 0
            while i < len(data):
                if (
                    data[i] == _IAC
                    and i + 2 < len(data)
                    and data[i + 1] in (_DO, _DONT, _WILL, _WONT)
                ):
                    self.sock.send(
                        bytes([_IAC, _WONT if data[i + 1] in (_DO, _DONT) else _DONT, data[i + 2]])
                    )
                    i += 3
                elif data[i] == _IAC and i + 1 < len(data) and data[i + 1] == _SB:
                    j = data.find(bytes([_IAC, _SE]), i)
                    i = j + 2 if j > 0 else len(data)
                elif data[i] == _IAC:
                    i += 2
                else:
                    self.buf += chr(data[i])
                    i += 1
        found, _, rest = self.buf.partition(needle)
        if needle not in self.buf:
            raise TimeoutError(f"no {needle!r} within {timeout} s; got {self.buf[-400:]!r}")
        self.buf = rest
        return found + needle

    def send(self, line: str) -> None:
        self.sock.send(line.encode() + b"\r\n")


def telnet_login_ready(port: int, timeout: float) -> "_Telnet | None":
    """Connect to *port* until it offers ``login:``; return that connection, or None at *timeout*.

    QEMU's user-mode forward accepts a connection before the guest listens and
    then closes it, so readiness is the prompt, not the connect.
    """
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        tn: "_Telnet | None" = None
        try:
            tn = _Telnet(port)
            tn.read_until("login: ", max(0.5, min(10.0, end - time.monotonic())))
        except (OSError, TimeoutError):
            if tn is not None:
                tn.close()
            # A poll interval, not a wait for an event: the next connect is the check.
            time.sleep(0.5)
            continue
        return tn
    return None


def _free_port() -> int:
    with contextlib.closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def release_pattern(kernel: dict) -> "re.Pattern[str]":
    """Return the pattern whose first group is *kernel*'s ``uname -r`` on its own line."""
    regex = kernel.get("smoke", {}).get("release_regex", r"^(2\.6\.\d+\.\d+)\s*$")
    return re.compile(regex, re.MULTILINE)


def uname_release(kernel: dict, text: str) -> str:
    """Return the first release *kernel*'s pattern finds in *text*, or ``""``."""
    return (release_pattern(kernel).findall(text) or [""])[0]


def release_refusal(kernel: dict, release: str) -> "str | None":
    """Return why *release* is not *kernel*'s own ``uname -r``, or ``None`` when it is.

    The pattern only says a release has the right shape; the entry's ``version`` says
    which release this guest must report.
    """
    if not release:
        return f"no release matching {release_pattern(kernel).pattern!r}"
    if release != kernel["version"]:
        return f"uname -r gave {release!r}, but this guest is {kernel['version']}"
    return None


def smoke_module_command(gid: str, kernel: dict) -> str:
    """Return the ``make`` line that builds the smoke module against *gid*'s build tree."""
    return " ".join(
        [
            f"make -C /work/{gid}-buildtree M=/work/mod ARCH={kernel['arch']}",
            shlex.quote(f"CC={kernel['cc']}"),
            shlex.quote(f"HOSTCC={host_cc(kernel)}"),
            *make_vars(kernel),
            "modules",
        ]
    )


def _qemu(arch: str, explicit: "str | None") -> str:
    name = "qemu-system-i386" if arch == "i386" else "qemu-system-x86_64"
    if explicit:
        return str(Path(explicit) / name)
    found = shutil.which(name)
    if found:
        return found
    for sdk in sorted(Path.home().glob("zephyr-sdk-*/sysroots/*/usr/bin")):
        if (sdk / name).exists():
            return str(sdk / name)
    raise BuildError(f"no {name} on PATH; pass --qemu-dir")


async def _ssh_uname(port: int) -> str:
    import asyncio

    import asyncssh

    async with asyncssh.connect(
        "127.0.0.1",
        port=port,
        username="root",
        password="otto",  # noqa: S106 - the published guests' documented root password
        known_hosts=None,
        kex_algs=["diffie-hellman-group14-sha1", "diffie-hellman-group1-sha1"],
        server_host_key_algs=["ssh-rsa"],
        connect_timeout=60,
    ) as conn:
        result = await asyncio.wait_for(conn.run("uname -r", check=True), 60)
        return str(result.stdout).strip()


TELNET_LOGIN_TIMEOUT_S = 30
"""How long one telnet login (connect, ``login:``, password, shell prompt) may take."""


class TelnetStageError(BuildError):
    """A telnet login or command failed: names the stage and what the guest had sent."""


_LOGIN_STAGES = ("login prompt", "password prompt", "shell prompt")
"""What ``TelnetClient.login`` waits for, in the order it reads."""


class _RecordingReader:
    """The client's reader, keeping every byte a read returned and counting the reads."""

    def __init__(self, reader: Any) -> None:
        self._reader = reader
        self.received = bytearray()
        self.reads = 0

    async def readuntil(self, separator: bytes = b"\n") -> bytes:
        self.reads += 1
        data = await self._reader.readuntil(separator)
        self.received += data
        return data

    def unread(self) -> bytes:
        """Bytes the guest sent that no read has returned yet."""
        return bytes(getattr(self._reader, "_buffer", b""))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._reader, name)


class OttoTelnet:
    """One telnet login through otto's own client, the way otto logs in.

    ``TelnetClient.login`` answers ``login:`` and ``Password:`` itself, with otto's
    wait between the password prompt and the password (BusyBox 1.21.1 on the 32-bit
    guests prints the prompt and only then flushes input). ``connect`` opens and
    negotiates the stream with login turned off, and ``login`` then runs on a
    reader that keeps what the guest sent, so a failure names its stage and the
    bytes received. Nothing here retries.
    """

    def __init__(self, port: int) -> None:
        from pydantic import SecretStr

        from otto.host.options import TelnetOptions
        from otto.host.telnet import TelnetClient

        self.client = TelnetClient(
            host="127.0.0.1",
            user="root",
            password=SecretStr("otto"),  # the published guests' documented root password
            options=TelnetOptions(port=port, login=False),
            prompt="# ",
        )
        self.reader: "_RecordingReader | None" = None
        self.stage = "connect"

    def transcript(self) -> str:
        """Everything the guest sent on this session, read or not."""
        if self.reader is None:
            return ""
        return (bytes(self.reader.received) + self.reader.unread()).decode(errors="replace")

    def _failed(self, exc: BaseException) -> TelnetStageError:
        tail = self.transcript()[-400:]
        return TelnetStageError(
            f"telnet {self.stage} failed ({type(exc).__name__}: {exc}); received {tail!r}"
        )

    async def _connect_and_log_in(self) -> None:
        await self.client.connect()
        self.reader = _RecordingReader(self.client.reader)
        self.client.reader = self.reader
        await self.client.login()

    async def open(self, timeout: float) -> None:
        """Connect and log in; done when the shell prompt arrived."""
        import asyncio

        try:
            await asyncio.wait_for(self._connect_and_log_in(), timeout)
        except Exception as exc:
            if self.reader is not None:
                reads = min(max(self.reader.reads, 1), len(_LOGIN_STAGES))
                self.stage = _LOGIN_STAGES[reads - 1]
            raise self._failed(exc) from exc
        self.stage = "logged in"

    async def run(self, command: str, end: str, timeout: float) -> str:
        """Type *command*; return what the guest sent up to and including *end*."""
        import asyncio

        writer, reader = self.client.writer, self.reader
        if writer is None or reader is None:
            raise BuildError("the telnet session is not open")
        self.stage = f"command {command[:40]!r}"
        writer.write(command.encode() + b"\r\n")
        try:
            data = await asyncio.wait_for(reader.readuntil(end.encode()), timeout)
        except Exception as exc:
            raise self._failed(exc) from exc
        return data.decode(errors="replace")

    def send(self, command: str) -> None:
        """Type *command* without waiting for anything back."""
        if self.client.writer is None:
            raise BuildError("the telnet session is not open")
        self.client.writer.write(command.encode() + b"\r\n")

    async def close(self) -> None:
        """Close the stream the way otto releases one: no ``exit``, the socket closes."""
        await self.client.close()


_SYSLOG_CHECK = (
    "ps | grep -q '[s]yslogd' && echo SYSLOGD_UP_$((40 + 2)); "
    f"grep -c 'root login on' {SYSLOG_FILE}; "
    "logger -t otto_smoke SYSLOG_PROBE_$$; n=0; "
    f"until grep -q SYSLOG_PROBE_$$ {SYSLOG_FILE} || [ $n -ge 50 ]; do "
    "usleep 100000; n=$((n + 1)); done; "
    f"grep -q SYSLOG_PROBE_$$ {SYSLOG_FILE} && echo READBACK_OK_$((40 + 2)); "
    "echo SYSLOG_$((40 + 2))_END"
)
"""Over telnet, after login: syslogd runs, login's own line reached the file, and a
``logger`` line can be read back (``logger`` returns before syslogd writes, so the
file is checked until the line is there, for at most 5 s). Each answer is spelled
with shell arithmetic, so a guest that echoes the command line never passes on it."""


def syslog_verdict(transcript: str) -> str:
    """Return ``ok``, or what is wrong with the guest's system logger, from its check's output."""
    if "SYSLOGD_UP_42" not in transcript:
        return "syslogd not running"
    counts = re.findall(r"^(\d+)\s*$", transcript, re.MULTILINE)
    if not counts or int(counts[0]) < 1:
        return f"no login line in {SYSLOG_FILE}"
    if "READBACK_OK_42" not in transcript:
        return f"a logger line never reached {SYSLOG_FILE}"
    return "ok"


@dataclasses.dataclass
class _Guest:
    proc: "subprocess.Popen[bytes]"
    telnet_port: int
    ssh_port: int
    serial: Path


def _boot(
    gid: str, kernel: dict, initrd: Path, serial: Path, qemu_dir: "str | None", bzimage: Path
) -> _Guest:
    serial.unlink(missing_ok=True)
    tport, sport = _free_port(), _free_port()
    qemu = _qemu(kernel["arch"], qemu_dir)
    args = [
        qemu,
        "-L",
        str(Path(qemu).parents[1] / "share" / "qemu"),
        *machine_options(kernel),
    ]
    args += ["-serial", f"file:{serial}", "-monitor", "none", "-display", "none"]
    args += [
        "-netdev",
        f"user,id=n0,hostfwd=tcp:127.0.0.1:{tport}-:23,hostfwd=tcp:127.0.0.1:{sport}-:22",
        "-device",
        f"{GUEST_NIC},netdev=n0",
    ]
    args += ["-kernel", str(bzimage), "-initrd", str(initrd)]
    args += ["-append", kernel_cmdline(gid, kernel)]
    proc = subprocess.Popen(  # noqa: S603 -- the qemu binary and fixed argv, no shell
        args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    return _Guest(proc, tport, sport, serial)


def _stop(guest: _Guest) -> None:
    guest.proc.terminate()
    try:
        guest.proc.wait(10)
    except subprocess.TimeoutExpired:
        guest.proc.kill()


def _wait_for_login_prompt(guest: _Guest, result: "dict[str, object]", started: float) -> bool:
    """Wait until the telnet port offers ``login:``; that probe connection is then closed."""
    tn = telnet_login_ready(guest.telnet_port, TELNET_READY_TIMEOUT_S)
    if tn is None:
        return False
    tn.close()
    result["telnet_ready_s"] = round(time.monotonic() - started, 1)
    return True


def smoke(
    gid: str,
    recipe: dict,
    out: Path,
    work_root: Path,
    qemu_dir: "str | None",
    bzimage: "Path | None",
) -> int:
    """Boot one guest, log in over telnet and ssh, load a module; return 0 on a clean run."""
    import asyncio

    kernel = kernel_entry(recipe, gid)
    refused = entry_unready(gid, kernel, recipe)
    if refused:
        print(f"REFUSED: {refused}", file=sys.stderr)
        return 1
    word = word_of_entry(kernel)
    work = work_root / f"{gid}-smoke"
    if work.exists():
        shutil.rmtree(work)
    (work / "mod").mkdir(parents=True)
    log = out / f"{gid}-smoke.log"
    log.write_text("")
    with tarfile.open(out / f"{gid}-buildtree.tar.xz") as tar:
        tar.extractall(work, filter="fully_trusted")  # noqa: S202 - our own archive
    (work / "mod" / "otto_smoke.c").write_text(_SMOKE_C)
    (work / "mod" / "Makefile").write_text("obj-m := otto_smoke.o\n")
    rc = _docker(
        build_image_name(kernel, recipe),
        {work: "/work"},
        smoke_module_command(gid, kernel),
        log,
        env=build_env(recipe)
        | {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"},
    )
    module = work / "mod" / "otto_smoke.ko"
    if rc or not module.is_file():
        print(f"{gid}: the smoke module did not build against the published tree; see {log}")
        return 1
    extra = gzip.compress(
        cpio_newc([CpioEntry("lib/modules/otto_smoke.ko", 0o100644, module.read_bytes())]), mtime=0
    )
    initrd = work / "initrd.cpio.gz"
    initrd.write_bytes((out / f"initramfs-{word}.cpio.gz").read_bytes() + extra)
    kernel_image = bzimage or out / f"{gid}.bzImage"
    result: "dict[str, object]" = {"id": gid, "kernel": str(kernel_image)}
    started = time.monotonic()
    guest = _boot(gid, kernel, initrd, out / f"{gid}-serial.log", qemu_dir, kernel_image)

    def step(name: str) -> None:
        result["step"] = name
        result["step_started_s"] = round(time.monotonic() - started, 1)
        with log.open("a") as fh:
            fh.write(f"[{result['step_started_s']:7.1f} s] {name}\n")

    async def drive() -> None:
        step("wait for login: over telnet")
        if not _wait_for_login_prompt(guest, result, started):
            return
        step("telnet login through otto's client")
        session = OttoTelnet(guest.telnet_port)
        try:
            await session.open(TELNET_LOGIN_TIMEOUT_S)
            step("system logger")
            transcript = await session.run(_SYSLOG_CHECK, "SYSLOG_42_END", 30)
            result["syslog"] = syslog_verdict(transcript)
            step("module load and unload")
            transcript += await session.run(
                "uname -r; insmod /lib/modules/otto_smoke.ko; echo INSMOD_RC=$?; "
                "grep otto_smoke /proc/modules; rmmod otto_smoke; echo RMMOD_RC=$?; "
                "dmesg | grep OTTO_SMOKE; echo SMOKE_$((40 + 2))_END",
                "SMOKE_42_END",
                60,
            )
            result["telnet"] = True
            result["insmod_rc"] = (re.findall(r"INSMOD_RC=(\d+)", transcript) or [None])[-1]
            result["rmmod_rc"] = (re.findall(r"RMMOD_RC=(\d+)", transcript) or [None])[-1]
            result["release"] = uname_release(kernel, transcript)
            if result["release"]:
                result["release_refused"] = release_refusal(kernel, str(result["release"]))
            step("ssh login")
            try:
                result["ssh"] = await _ssh_uname(guest.ssh_port)
            except Exception as exc:  # noqa: BLE001 - reported, not raised: the verdict names it
                result["ssh"] = f"FAILED: {type(exc).__name__}: {exc}"
            # A kernel with ACPI powers the machine off and QEMU exits; one
            # without it halts, and QEMU is then stopped from outside.
            step("poweroff")
            session.send("poweroff -f")
            try:
                await asyncio.to_thread(guest.proc.wait, POWEROFF_TIMEOUT_S)
                result["exit"] = f"qemu exited {guest.proc.returncode} after poweroff"
            except subprocess.TimeoutExpired:
                result["exit"] = "guest halted; qemu terminated"
        finally:
            # Written however the session ends: a failed login keeps what the guest sent.
            with log.open("a") as fh:
                fh.write(f"--- telnet transcript ---\n{session.transcript()}\n--- end ---\n")
            with contextlib.suppress(Exception):
                await session.close()
        result["step"] = "done"

    try:
        asyncio.run(drive())
    except Exception as exc:  # noqa: BLE001 - every failure becomes the result line's reason
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["failed_after_s"] = round(time.monotonic() - started, 1)
    finally:
        _stop(guest)
    ok = _finish(result, guest.serial, log, smoke_verdict)
    shutil.rmtree(work)
    return 0 if ok else 1


def _finish(
    result: "dict[str, object]",
    serial: Path,
    log: Path,
    verdict: "Callable[[dict[str, object]], tuple[bool, str]]",
) -> bool:
    console = serial.read_text(errors="replace") if serial.exists() else ""
    result["console_findings"] = console_findings(console)
    # rcS writes this line through the kernel log: without it the capture is empty or cut.
    result["guest_up"] = "OTTO_GUEST_UP" in console
    ok, reason = verdict(result)
    result["ok"] = ok
    result["reason"] = reason
    with log.open("a") as fh:
        fh.write(json.dumps(result) + "\n")
    print(json.dumps(result))
    if not ok:
        print("last console lines:\n" + "\n".join(console.splitlines()[-30:]))
    return ok


def smoke_verdict(result: "dict[str, object]") -> "tuple[bool, str]":
    """Return whether a smoke run passed and, either way, the reason in words."""
    if result.get("error"):
        return False, (
            f"step {result.get('step')!r} (from {result.get('step_started_s')} s) failed after "
            f"{result.get('failed_after_s')} s: {result['error']}"
        )
    if not result.get("telnet_ready_s"):
        return False, f"telnet offered no login: within {TELNET_READY_TIMEOUT_S} s"
    if result.get("syslog") != "ok":
        return False, f"system logger: {result.get('syslog') or 'not checked'}"
    if result.get("insmod_rc") != "0" or result.get("rmmod_rc") != "0":
        return False, f"insmod rc {result.get('insmod_rc')}, rmmod rc {result.get('rmmod_rc')}"
    if result.get("step") == "done" and (
        not result.get("release") or result.get("ssh") != result.get("release")
    ):
        return False, f"ssh uname -r gave {result.get('ssh')!r}, telnet {result.get('release')!r}"
    if result.get("release_refused"):
        return False, str(result["release_refused"])
    if not result.get("guest_up"):
        return False, "the serial capture has no OTTO_GUEST_UP line: the kernel log is missing"
    if result.get("console_findings"):
        return False, f"console shows {result['console_findings']}"
    if result.get("step") != "done":
        return False, f"stopped at step {result.get('step')!r}"
    return True, "pass"


def logins(
    gid: str,
    out: Path,
    qemu_dir: "str | None",
    bzimage: "Path | None",
    count: int,
    ssh_count: int,
) -> int:
    """Boot one guest and log in over telnet *count* times, then over ssh *ssh_count* times.

    Each telnet login goes through otto's own client, runs one command and closes
    the way otto does; each must reach a shell. Nothing is retried; the first
    failure ends the run. Return 0 when every login reached a shell.
    """
    import asyncio

    recipe = load_recipe()
    kernel = kernel_entry(recipe, gid)
    refused = entry_unready(gid, kernel, recipe)
    if refused:
        print(f"REFUSED: {refused}", file=sys.stderr)
        return 1
    word = word_of_entry(kernel)
    log = out / f"{gid}-logins.log"
    log.write_text("")
    kernel_image = bzimage or out / f"{gid}.bzImage"
    result: "dict[str, object]" = {"id": gid, "kernel": str(kernel_image), "count": count}
    telnet: "list[str]" = []
    ssh: "list[str]" = []
    started = time.monotonic()
    guest = _boot(
        gid,
        kernel,
        out / f"initramfs-{word}.cpio.gz",
        out / f"{gid}-logins-serial.log",
        qemu_dir,
        kernel_image,
    )

    def note(line: str) -> None:
        with log.open("a") as fh:
            fh.write(f"[{time.monotonic() - started:7.1f} s] {line}\n")

    async def drive() -> None:
        if not _wait_for_login_prompt(guest, result, started):
            return
        for i in range(count):
            session = OttoTelnet(guest.telnet_port)
            try:
                await session.open(TELNET_LOGIN_TIMEOUT_S)
                await session.run(f"echo LOGIN_{i}_$((40 + 2))", f"LOGIN_{i}_42", 15)
                telnet.append("ok")
            except Exception as exc:  # noqa: BLE001 - the verdict names it
                telnet.append(f"{type(exc).__name__}: {exc}")
            finally:
                with contextlib.suppress(Exception):
                    await session.close()
            note(f"telnet {i + 1}/{count} {telnet[-1]}")
            if telnet[-1] != "ok":
                note(f"--- telnet transcript ---\n{session.transcript()}\n--- end ---")
                return
        for i in range(ssh_count):
            try:
                release = await _ssh_uname(guest.ssh_port)
                refused = release_refusal(kernel, uname_release(kernel, release.strip()))
                ssh.append("ok" if refused is None else f"uname -r gave {release!r}: {refused}")
            except Exception as exc:  # noqa: BLE001 - the verdict names it
                ssh.append(f"FAILED: {type(exc).__name__}: {exc}")
            note(f"ssh {i + 1}/{ssh_count} {ssh[-1]}")
            if ssh[-1] != "ok":
                return

    try:
        asyncio.run(drive())
    except Exception as exc:  # noqa: BLE001 - every failure becomes the result line's reason
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        _stop(guest)
    result["telnet_ok"] = telnet.count("ok")
    result["ssh_ok"] = ssh.count("ok")

    def verdict(r: "dict[str, object]") -> "tuple[bool, str]":
        return logins_run_verdict(r, telnet, count, ssh=ssh, ssh_count=ssh_count)

    return 0 if _finish(result, guest.serial, log, verdict) else 1


def logins_run_verdict(
    result: "dict[str, object]",
    telnet: "list[str]",
    count: int,
    *,
    ssh: "list[str] | None" = None,
    ssh_count: int = 0,
) -> "tuple[bool, str]":
    """Judge a whole ``logins`` boot.

    It must have run, offered ``login:``, had every login reach a shell, and
    captured a clean kernel log.
    """
    if result.get("error"):
        return False, f"stopped: {result['error']}"
    if not result.get("telnet_ready_s"):
        return False, f"telnet offered no login: within {TELNET_READY_TIMEOUT_S} s"
    ok, reason = logins_verdict(telnet, count, ssh=ssh, ssh_count=ssh_count)
    if not ok:
        return ok, reason
    if not result.get("guest_up"):
        return False, "the serial capture has no OTTO_GUEST_UP line: the kernel log is missing"
    if result.get("console_findings"):
        return False, f"console shows {result['console_findings']}"
    return ok, reason


def logins_verdict(
    telnet: "list[str]", count: int, *, ssh: "list[str] | None" = None, ssh_count: int = 0
) -> "tuple[bool, str]":
    """Judge a ``logins`` run: every telnet login (and every ssh login) must reach a shell.

    Each entry of *telnet* and *ssh* is ``ok`` or why that login failed.
    """
    for i, outcome in enumerate(telnet):
        if outcome != "ok":
            return False, f"login {i + 1} of {count} failed after {i} reached a shell: {outcome}"
    if len(telnet) != count:
        return False, f"{len(telnet)}/{count} telnet logins ran"
    ssh = ssh or []
    for i, outcome in enumerate(ssh):
        if outcome != "ok":
            return False, f"ssh login {i + 1} of {ssh_count} failed: {outcome}"
    if len(ssh) != ssh_count:
        return False, f"{len(ssh)}/{ssh_count} ssh logins ran"
    tail = f", {ssh_count}/{ssh_count} ssh logins" if ssh_count else ""
    return True, f"{count}/{count} telnet logins reached a shell{tail}"


def sizes(out: Path) -> int:
    """Print each output's size and sha256, and the total."""
    total = 0
    for path in sorted(out.iterdir()):
        if path.is_file() and not path.name.endswith(".log"):
            total += path.stat().st_size
            print(f"{path.stat().st_size:>12,}  {sha256_of(path)}  {path.name}")
    print(f"{total:>12,}  total")
    return 0


def guest_assets(gids: "list[str]", recipe: dict, with_userland: bool) -> "list[str]":
    """Return the release asset names *gids* build, userland files after the guests' own."""
    names = [f"{g}{suffix}" for g in gids for suffix in ASSET_SUFFIXES]
    if with_userland:
        for word in sorted({word_of_entry(kernel_entry(recipe, g)) for g in gids}, key=int):
            names += [f"initramfs-{word}.cpio.gz", f"userland-source-{word}.tar.xz"]
    return names


def _list_command(args: argparse.Namespace) -> int:
    """Print the ids, build columns or asset names of the named guests, one per line."""
    unknown = [g for g in args.ids if g not in GUEST_IDS]
    if unknown:
        for gid in unknown:
            print(f"{gid} is not a guest id; the set is: {' '.join(GUEST_IDS)}", file=sys.stderr)
        return 2
    recipe = load_recipe()
    if args.command == "columns":
        lines = list(dict.fromkeys(build_column(kernel_entry(recipe, g), recipe) for g in args.ids))
    elif args.command == "assets":
        lines = guest_assets(args.ids, recipe, args.with_userland)
    else:
        if args.ids:
            gids = list(args.ids)
        elif args.unpublished:
            violations = kmodcov_guests.rebuild_violations(kmodcov_guests.load_pins(), recipe)
            if violations:
                for violation in violations:
                    print(f"REFUSED: {violation}", file=sys.stderr)
                return 1
            left_out = set(published_guests()) - set(kmodcov_guests.rebuild_list())
            gids = [g for g in GUEST_IDS if g not in left_out]
        else:
            gids = GUEST_IDS
        columns = dict.fromkeys(build_column(kernel_entry(recipe, g), recipe) for g in gids)
        refusals = [r for g in gids if (r := entry_unready(g, kernel_entry(recipe, g), recipe))]
        refusals += [r for c in columns if (r := column_unready(c))]
        if refusals:
            for refusal in refusals:
                print(f"REFUSED: {refusal}", file=sys.stderr)
            return 1
        lines = gids
    for line in lines:
        print(line)
    return 0


def main(argv: "list[str] | None" = None) -> int:
    """Run the build, smoke, logins, sizes, ids, columns or assets subcommand."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    ids = sub.add_parser("ids", help="print guest ids that can be built, one per line")
    ids.add_argument("ids", nargs="*", metavar="id", help="these ids (default: every id)")
    ids.add_argument(
        "--unpublished",
        action="store_true",
        help="without ids: only those with no pinned kernel and those on the rebuild list",
    )
    columns = sub.add_parser("columns", help="print the distinct build columns of the ids")
    columns.add_argument("ids", nargs="+", metavar="id")
    assets = sub.add_parser("assets", help="print the release asset names the ids build")
    assets.add_argument("ids", nargs="+", metavar="id")
    assets.add_argument(
        "--with-userland",
        action="store_true",
        help="also the initramfs and userland record of each word size",
    )
    for name in ("build", "smoke", "logins", "sizes"):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, required=True, help="where the outputs are written")
        if name == "sizes":
            continue
        p.add_argument("ids", nargs="+" if name == "build" else 1, choices=GUEST_IDS, metavar="id")
        p.add_argument(
            "--work",
            type=Path,
            default=None,
            help="scratch directory (default: <out>/../kmodcov-guests-work)",
        )
        if name == "build":
            p.add_argument(
                "--downloads",
                type=Path,
                default=Path.home() / ".cache" / "otto" / "kmodcov-guests",
                help="download cache",
            )
            p.add_argument(
                "--mirror",
                type=Path,
                action="append",
                default=[],
                help="a local directory holding pinned inputs under their pinned names, "
                "searched before any download (repeatable)",
            )
            p.add_argument("--jobs", type=int, default=2, help="make -j for the kernel build")
        else:
            if name == "logins":
                p.add_argument(
                    "--count", type=int, default=150, help="sequential telnet logins in one boot"
                )
                p.add_argument(
                    "--ssh", type=int, default=0, help="ssh logins after the telnet logins"
                )
            p.add_argument(
                "--qemu-dir",
                default=None,
                help="directory holding qemu-system-x86_64/-i386 "
                "(default: PATH, then a Zephyr SDK)",
            )
            p.add_argument(
                "--bzimage",
                type=Path,
                default=None,
                help="boot this kernel image instead of <out>/<id>.bzImage",
            )
    args = parser.parse_args(argv)
    if args.command in ("ids", "columns", "assets"):
        return _list_command(args)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.command == "sizes":
        return sizes(out)
    if args.command == "logins":
        return logins(args.ids[0], out, args.qemu_dir, args.bzimage, args.count, args.ssh)
    recipe = load_recipe()
    work = (args.work or out.parent / "kmodcov-guests-work").resolve()
    if args.command == "smoke":
        return smoke(args.ids[0], recipe, out, work, args.qemu_dir, args.bzimage)
    refusals = [
        r
        for g in args.ids
        for r in (
            entry_unready(g, kernel_entry(recipe, g), recipe),
            column_unready(build_column(kernel_entry(recipe, g), recipe)),
        )
        if r
    ]
    if refusals:
        for refusal in refusals:
            print(f"REFUSED: {refusal}", file=sys.stderr)
        return 1
    words = sorted({word_of_entry(kernel_entry(recipe, g)) for g in args.ids})
    results: "dict[str, str]" = {}
    # Always rebuilt (it is small): a recipe change can never leave a stale image.
    for word in words:
        results[f"initramfs-{word}"] = _attempt(
            lambda w=word: build_userland(w, recipe, out, work, args.downloads, args.mirror)
        )
    for gid in args.ids:
        results[gid] = _attempt(
            lambda g=gid: build_kernel(g, recipe, out, work, args.downloads, args.mirror, args.jobs)
        )
    for name, verdict in results.items():
        print(f"{name:<14} {verdict}")
    return 0 if all(v == "built" for v in results.values()) else 1


def _attempt(step: "Callable[[], None]") -> str:
    """Run one build step; return ``built`` or the reason it failed, never raising."""
    try:
        step()
    except (BuildError, PinMismatchError, subprocess.CalledProcessError, OSError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return f"FAILED: {exc}"
    return "built"


if __name__ == "__main__":
    sys.exit(main())
