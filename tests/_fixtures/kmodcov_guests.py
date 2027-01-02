"""The old-kernel QEMU guests otto_kmodcov is proven on, fetched and verified.

``scripts/build_kmodcov_guest_images.py`` builds them; the outputs are published
as assets of numbered GitHub releases, and ``kmodcov_guest_pins.json`` names, for
every asset, the release that holds it and its sha256. A test asks :func:`guest` (or
:func:`asset` for one file) and gets a verified local copy under
``~/.cache/otto/kmodcov-guests/``, or under ``OTTO_KMODCOV_GUEST_CACHE`` when that
names a directory.

Each asset has exactly one source: the release the pin file names for it. There is no
fallback host, because no other host serves these bytes; a fetch that the network
broke is tried a few times (:func:`ask_again`), and one that still fails is the
failure. A cached file whose sha256 is not the pin is deleted and fetched
again; a downloaded one is deleted and refused (:class:`AssetPinMismatch`).
Neither is ever used. With ``OTTO_KMODCOV_NO_PULL=1`` (a hosted build's
mirror-only switch) nothing is downloaded or deleted: a file not already cached with
its pin is refused (:class:`AssetNotCachedError`), and the directory may be read-only.
A published release is never edited: a rebuild goes to a new release number and the pin
file moves to it in a reviewed commit. The pin file's ``rebuild`` lists the published guests the
next release builds again (:func:`rebuild_list`); it is empty except between the
commit that asks for a rebuild and the commit that pins its result.
"""

import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")

_PINS = Path(__file__).with_name("kmodcov_guest_pins.json")
RECIPE_IN_CHECKOUT = Path("scripts", "kmodcov_guests", "recipe.json")
"""Where the guest build recipe sits, relative to the checkout root."""
REPOSITORY = "ludachrish3/otto-sh"
"""The GitHub project whose releases hold every pinned file."""
_RELEASES = f"https://github.com/{REPOSITORY}/releases/download"
CACHE_VARIABLE = "OTTO_KMODCOV_GUEST_CACHE"
"""The variable that names the directory of verified files instead of the user's own cache: the
files a runner's job fetched once serve both its bed and its builds from one place."""
_TIMEOUT_S = 60
PAUSES_S = (5, 10)
"""How long to wait before each further try at an outside server (:func:`ask_again`): three tries
in all, as ``tests/_fixtures/busybox.py`` has for its downloads."""


def guest_ids(recipe: dict) -> "list[str]":
    """Return every guest id a build recipe defines, each entry's variants right after it."""
    ids: "list[str]" = []
    for key, kernel in recipe["kernels"].items():
        ids.append(key)
        ids.extend(f"{key}-{name}" for name in kernel.get("variants", {}))
    return ids


_REPLACED = ("frags", "cmdline", "checks", "check_notes", "required")
"""The keys a replacing variant supplies whole, inheriting none of them from its base."""


def kernel_entry(recipe: dict, gid: str) -> dict:
    """Return the recipe entry of *gid*; a variant id gets a new, merged entry.

    A base id returns the recipe's own object. A variant ``<base>-<name>`` is its
    base without ``variants``, with ``variant`` naming it. A variant marked
    ``"replace": true`` supplies ``frags``, ``cmdline``, ``checks``, ``check_notes``
    and ``required`` whole (one it leaves out is empty) and any other key it names
    over the base's. Any other variant puts its ``frags`` and ``checks`` after the
    base's and lays its ``check_notes`` over the base's. The recipe is never
    changed. An unknown id is a KeyError naming every id.
    """
    kernels = recipe["kernels"]
    if gid in kernels:
        return kernels[gid]
    for key, kernel in kernels.items():
        for name, extra in kernel.get("variants", {}).items():
            if gid == f"{key}-{name}":
                merged = {k: v for k, v in kernel.items() if k != "variants"}
                if extra.get("replace"):
                    for field in _REPLACED:
                        merged[field] = extra.get(field, {} if field == "check_notes" else [])
                    merged.update(
                        (k, v) for k, v in extra.items() if k not in (*_REPLACED, "replace")
                    )
                else:
                    merged["frags"] = [*kernel.get("frags", []), *extra.get("frags", [])]
                    merged["checks"] = [*kernel.get("checks", []), *extra.get("checks", [])]
                    merged["check_notes"] = {
                        **kernel.get("check_notes", {}),
                        **extra.get("check_notes", {}),
                    }
                merged["variant"] = name
                return merged
    raise KeyError(f"{gid} is not a guest id; the ids are {', '.join(guest_ids(recipe))}")


ASSET_SUFFIXES = (".bzImage", "-buildtree.tar.xz", "-config", "-source.tar.xz")
"""The four assets one guest's build publishes, each named ``<guest><suffix>``."""


def word_of_entry(kernel: dict) -> str:
    """Return the word size, ``"32"`` or ``"64"``, of a recipe entry."""
    return "32" if kernel["arch"] == "i386" else "64"


def recipe_path() -> Path:
    """Return the guest build recipe of the checkout this file sits in.

    Found by walking up from this file, not by a fixed depth or the cwd: the file
    also runs alone (``python3 -I``, from provisioning), where the checkout-root
    helper in ``paths.py`` cannot be imported. No ancestor holding the recipe is
    a RuntimeError naming the file looked for and where the search started.
    """
    start = Path(__file__).resolve().parent
    for directory in (start, *start.parents):
        if (directory / RECIPE_IN_CHECKOUT).is_file():
            return directory / RECIPE_IN_CHECKOUT
    raise RuntimeError(f"no {RECIPE_IN_CHECKOUT} in {start} or any directory above it")


def load_guest_recipe() -> dict:
    """Return the guest build recipe, ``scripts/kmodcov_guests/recipe.json``."""
    return json.loads(recipe_path().read_text(encoding="utf-8"))


def word_of(gid: str, recipe: "dict | None" = None) -> str:
    """Return the word size, ``"32"`` or ``"64"``, of guest *gid* (variants included)."""
    return word_of_entry(kernel_entry(load_guest_recipe() if recipe is None else recipe, gid))


def release_of(gid: str, recipe: "dict | None" = None) -> str:
    """Return the ``uname -r`` guest *gid*'s kernel reports: its recipe entry's version.

    The kernels build with an empty ``LOCALVERSION`` and no ``LOCALVERSION_AUTO``,
    so the release is the version and nothing more.
    """
    return kernel_entry(load_guest_recipe() if recipe is None else recipe, gid)["version"]


MACHINE_OPTIONS: "tuple[str, ...]" = (
    "-m",
    "256",
    # Two sockets, not QEMU's default of two cores in one: 2.6.16 reads the
    # MP table and brings up one CPU of a two-core socket.
    "-smp",
    "2,sockets=2,cores=1,threads=1",
    "-nographic",
    "-no-reboot",
)
"""The machine a guest boots on, at the default memory: the build smoke's and, through
:func:`test1_run_sh`, test1's kmodcov-guest units'."""

GUEST_NIC = "e1000"
"""The NIC model the guest kernels' configs carry a driver for."""

GUEST_HOME = "/home/vagrant/kmodcov-guests"
"""Where test1 keeps each guest's kernel, initramfs, ``run.sh`` and ``tap.env``."""


@dataclass(frozen=True)
class GuestNet:
    """Where one guest sits on test1: the two hosts of its /30, its TAP, its console port."""

    hop_ip: str
    guest_ip: str
    tap: str
    port: int


TEST1_NETS = {
    "kg2616-64": GuestNet("203.0.113.65", "203.0.113.66", "kgeth-1", 2460),
    "kg2616-64-plain": GuestNet("203.0.113.193", "203.0.113.194", "kgeth-18", 2477),
    "kg2616-32": GuestNet("203.0.113.69", "203.0.113.70", "kgeth-2", 2461),
    "kg2616-32-plain": GuestNet("203.0.113.197", "203.0.113.198", "kgeth-19", 2478),
    "kg2625-64": GuestNet("203.0.113.73", "203.0.113.74", "kgeth-3", 2462),
    "kg2625-64-plain": GuestNet("203.0.113.201", "203.0.113.202", "kgeth-20", 2479),
    "kg2625-32": GuestNet("203.0.113.77", "203.0.113.78", "kgeth-4", 2463),
    "kg2625-32-plain": GuestNet("203.0.113.205", "203.0.113.206", "kgeth-21", 2480),
    "kg2632-64": GuestNet("203.0.113.81", "203.0.113.82", "kgeth-5", 2464),
    "kg2632-64-plain": GuestNet("203.0.113.209", "203.0.113.210", "kgeth-22", 2481),
    "kg313-64": GuestNet("203.0.113.129", "203.0.113.130", "kgeth-6", 2465),
    "kg313-64-gcov": GuestNet("203.0.113.133", "203.0.113.134", "kgeth-7", 2466),
    "kg313-64-plain": GuestNet("203.0.113.213", "203.0.113.214", "kgeth-23", 2482),
    "kg44-64": GuestNet("203.0.113.137", "203.0.113.138", "kgeth-8", 2467),
    "kg44-64-gcov": GuestNet("203.0.113.141", "203.0.113.142", "kgeth-9", 2468),
    "kg44-64-plain": GuestNet("203.0.113.217", "203.0.113.218", "kgeth-24", 2483),
    "kg54-64": GuestNet("203.0.113.145", "203.0.113.146", "kgeth-10", 2469),
    "kg54-64-gcov": GuestNet("203.0.113.149", "203.0.113.150", "kgeth-11", 2470),
    "kg54-64-plain": GuestNet("203.0.113.221", "203.0.113.222", "kgeth-25", 2484),
    "kg515-64": GuestNet("203.0.113.153", "203.0.113.154", "kgeth-12", 2471),
    "kg515-64-gcov": GuestNet("203.0.113.157", "203.0.113.158", "kgeth-13", 2472),
    "kg515-64-plain": GuestNet("203.0.113.225", "203.0.113.226", "kgeth-26", 2485),
    "kg515-32": GuestNet("203.0.113.161", "203.0.113.162", "kgeth-14", 2473),
    "kg515-32-gcov": GuestNet("203.0.113.165", "203.0.113.166", "kgeth-15", 2474),
    "kg515-32-plain": GuestNet("203.0.113.229", "203.0.113.230", "kgeth-27", 2486),
    "kg617-64": GuestNet("203.0.113.169", "203.0.113.170", "kgeth-16", 2475),
    "kg617-64-gcov": GuestNet("203.0.113.173", "203.0.113.174", "kgeth-17", 2476),
    "kg617-64-plain": GuestNet("203.0.113.233", "203.0.113.234", "kgeth-28", 2487),
}
"""Every guest's place on test1. The lab file has the other copy of it (``kmodcovGuests`` in
``tests/_fixtures/lab_data/tech1/lab.jsonnet``, which this file cannot read where it runs alone);
``tests/unit/host/test_kmodcov_guest_lab_entries.py`` holds the two equal."""


def machine_options(kernel: dict) -> "list[str]":
    """Return :data:`MACHINE_OPTIONS` with *kernel*'s smoke memory (MB) as ``-m``."""
    options = list(MACHINE_OPTIONS)
    options[options.index("-m") + 1] = str(kernel.get("smoke", {}).get("memory_mb", 256))
    return options


def kernel_cmdline(
    gid: str,
    kernel: dict,
    *,
    ip: str = "10.0.2.15",
    mask: str = "255.255.255.0",
    gw: str = "10.0.2.2",
) -> str:
    """Return the kernel command line a guest boots with: its address, then the entry's.

    The defaults are QEMU's user-mode network, which the build smoke boots on; test1
    passes the guest's TAP addresses.
    """
    line = f"console=ttyS0 panic=1 otto.ip={ip} otto.mask={mask} otto.gw={gw} otto.host={gid}"
    extra = " ".join(kernel.get("cmdline", []))
    return f"{line} {extra}" if extra else line


def installed_assets(gid: str, recipe: "dict | None" = None) -> "list[str]":
    """Return the assets test1 installs to boot guest *gid*: its kernel, then its initramfs.

    No module build tree: test1 boots guests and builds nothing for them.
    """
    return [f"{gid}.bzImage", f"initramfs-{word_of(gid, recipe)}.cpio.gz"]


def installed_name(asset: str) -> str:
    """Return the name test1 keeps *asset* of :func:`installed_assets` under, in its guest's home.

    The same for every guest, whose ``run.sh`` then differs in the directory alone.
    """
    return "initramfs" if asset.startswith("initramfs-") else "bzImage"


def config_asset(gid: str) -> str:
    """Return the asset that is guest *gid*'s kernel configuration.

    Neither test1 nor a build takes it: the tests read it to know what the guest's kernel checks
    (``tests/_fixtures/kmodcov_image_config.py``).
    """
    return f"{gid}-config"


_KVM_CPU = {"i386": "qemu32,vendor=GenuineIntel", "x86_64": "qemu64,vendor=AuthenticAMD"}
"""The CPU and vendor a guest is given on KVM, by its kernel's architecture. Without a vendor QEMU
passes the host's on, and the same kernel then behaves differently from one machine to the next: a
32-bit guest on an AMD host logs a warning that its CPUs do not support SMP, and is tainted."""


def accelerator_options(arch: str, accel: str) -> "list[str]":
    """Return the QEMU options that run a guest of *arch* on *accel*, one option a string.

    ``tcg`` is emulation, QEMU's own default: it needs none. ``kvm`` names nothing to fall back
    to, so a guest that cannot use it does not start.

    Raises:
        ValueError: *accel* is neither.
    """
    if accel == "tcg":
        return []
    if accel == "kvm":
        return ["-accel kvm", f"-cpu {_KVM_CPU[arch]}"]
    raise ValueError(f"the accelerator is {accel!r}, not kvm or tcg")


def qemu_binary(gid: str, recipe: "dict | None" = None) -> str:
    """Return the QEMU system emulator guest *gid*'s kernel runs under."""
    arch = kernel_entry(load_guest_recipe() if recipe is None else recipe, gid)["arch"]
    return "qemu-system-i386" if arch == "i386" else "qemu-system-x86_64"


def test1_run_sh(
    gid: str,
    *,
    hop_ip: str,
    guest_ip: str,
    tap: str,
    port: int,
    accel: str,
    recipe: "dict | None" = None,  # noqa: PT028 -- a helper named for test1, not a test
) -> str:
    """Return the ``run.sh`` test1's unit execs to boot guest *gid* on its TAP.

    The machine is the build smoke's (:func:`machine_options`, so the recipe's memory),
    with the guest on its own /30 behind *tap*. ACPI stays on, since kg2632-64
    calibrates its clock through it. The console is a telnet listener on loopback
    *port* (the console term speaks telnet), and every byte of it is also appended to
    the serial log, each boot behind a marker line. *accel* is the accelerator it runs on
    (:func:`accelerator_options`); it has no default, so no caller gets emulation without
    asking for it.
    """
    entry = kernel_entry(load_guest_recipe() if recipe is None else recipe, gid)
    home = f"{GUEST_HOME}/{gid}"
    kernel, initramfs = (f"{home}/{installed_name(a)}" for a in installed_assets(gid, recipe))
    log = f"/var/log/kmodcov-guests/{gid}.serial"
    # One line per option, its value (if any) on the same line.
    machine: "list[str]" = []
    for word in machine_options(entry):
        if word.startswith("-") or not machine:
            machine.append(word)
        else:
            machine[-1] += f" {word}"
    lines = [
        *accelerator_options(entry["arch"], accel),
        *machine,
        f"-kernel {kernel}",
        f"-initrd {initramfs}",
        f'-append "{kernel_cmdline(gid, entry, ip=guest_ip, mask="255.255.255.252", gw=hop_ip)}"',
        f"-netdev tap,id=n0,ifname={tap},script=no,downscript=no",
        f"-device {GUEST_NIC},netdev=n0",
        (
            f"-chardev socket,id=con0,host=127.0.0.1,port={port},server=on,wait=off,telnet=on,"
            f"logfile={log},logappend=on"
        ),
        "-serial chardev:con0",
        f"-monitor unix:/run/kmodcov-guests/{gid}.mon,server,nowait",
    ]
    head = [
        "#!/bin/sh",
        (
            f"# Boot kmodcov guest {gid} on TAP {tap} "
            f"(telnet {guest_ip}:23, console 127.0.0.1:{port})."
        ),
        f'echo "=== kmodcov-guest {gid} boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ===" >> {log}',
        f"exec {qemu_binary(gid, recipe)} \\",
    ]
    body = " \\\n".join(f"    {line}" for line in lines)
    return "\n".join(head) + "\n" + body + "\n"


# Named for the host it serves; pytest would otherwise collect it where a test imports it.
test1_run_sh.__test__ = False  # type: ignore[attr-defined]


def _load_pins() -> dict:
    return json.loads(_PINS.read_text())


def load_pins() -> dict:
    """Return the pin file, ``kmodcov_guest_pins.json``."""
    return _load_pins()


def published_guests() -> "tuple[str, ...]":
    """Every published guest id, in the build recipe's order: a recipe id whose kernel is pinned.

    A recipe entry not yet published (no pinned ``<id>.bzImage``) is not a guest here.
    Read from the recipe and the pins on each call; :data:`GUESTS` is its value.
    """
    assets = _load_pins()["assets"]
    return tuple(g for g in guest_ids(load_guest_recipe()) if f"{g}.bzImage" in assets)


def guests_of_kernel(kernel: str = "") -> "tuple[str, ...]":
    """Return the published guests of one kernel of the build recipe, or every one when empty.

    A kernel is named by its entry in the recipe's ``kernels`` (``kg313-64``); its guests are that
    base guest and the entry's variants.

    Raises:
        KeyError: The recipe has no such kernel, or none of its guests is published.
    """
    if not kernel:
        return published_guests()
    kernels = load_guest_recipe()["kernels"]
    if kernel not in kernels:
        raise KeyError(f"{kernel} is not a kernel; the kernels are {', '.join(kernels)}")
    mine = guest_ids({"kernels": {kernel: kernels[kernel]}})
    found = tuple(gid for gid in published_guests() if gid in mine)
    if not found:
        raise KeyError(f"{kernel} has no published guest")
    return found


def rebuild_list() -> "dict[str, str]":
    """Return the published guests asked to be rebuilt, each with the release it is pinned to."""
    return dict(_load_pins().get("rebuild", {}))


def rebuild_violations(pins: dict, recipe: dict) -> "list[str]":
    """Return why *pins* cannot be built from or rebuilt from, one sentence each; empty if sound.

    Every guest's four assets name one release (or have no pin at all). A guest on the
    rebuild list is a pinned guest of *recipe*, still pinned to the release recorded
    beside it, and listed together with its base or its twins: the variants built from
    the base's own fragments. A variant marked ``"replace": true`` shares none of them
    and is listed or left out by itself.
    """
    problems: "list[str]" = []
    pinned_to: "dict[str, str]" = {}
    for gid in guest_ids(recipe):
        names = [f"{gid}{suffix}" for suffix in ASSET_SUFFIXES]
        pinned = [n for n in names if n in pins["assets"]]
        if not pinned:
            continue
        later = pins.get("asset_release", {})
        pinned_to[gid] = " and ".join(sorted({later.get(n, pins["release"]) for n in pinned}))
        split = f"the four assets of {gid} do not name one release"
        problems += [f"{split}: {n} has no pin" for n in names if n not in pinned]
        if " and " in pinned_to[gid]:
            problems.append(f"{split}: they name {pinned_to[gid]}")
    listed = pins.get("rebuild", {})
    base_of = {
        f"{key}-{name}": key
        for key, kernel in recipe["kernels"].items()
        for name, extra in kernel.get("variants", {}).items()
        if not extra.get("replace")
    }
    known = guest_ids(recipe)
    for gid, recorded in listed.items():
        on_list = f"{gid} is on the rebuild list"
        if gid not in known:
            problems.append(f"{on_list} but is not a guest of the build recipe")
            continue
        if gid not in pinned_to:
            problems.append(f"{on_list} but has no pins: a guest never published is built unlisted")
        elif pinned_to[gid] != recorded:
            problems.append(
                f"{on_list} as pinned to {recorded} but is pinned to {pinned_to[gid]}: "
                "the commit that pinned its result did not empty the list, "
                "or the recorded release is wrong"
            )
        partners = [("twin", twin) for twin, base in base_of.items() if base == gid]
        if gid in base_of:
            partners.append(("base", base_of[gid]))
        problems += [
            f"{on_list} without its {kind} {other}: they are rebuilt together"
            for kind, other in partners
            if other not in listed
        ]
    return problems


AWAITING_RELEASE: "frozenset[str]" = frozenset()
"""The recipe ids built but not yet published: exactly the recipe ids not pinned.

Publishing a guest (or several) removes its id here in the same commit as its pins.
"""


_TREE_ID_EXCEPTIONS = {"kg2632-64": "2.6.32-guest"}
"""Guests whose tree id the rule cannot give: ``2.6.32`` alone names the source column."""


def tree_id(gid: str, recipe: "dict | None" = None) -> str:
    """Return the id of guest *gid*'s module build tree in ``make kmodcov``'s kernel set.

    ``<version>-<isa>``, with ``-<variant>`` after it for a variant: the version is
    three numbers for a 2.6 kernel (``2.6.16-x86_64``) and two after it
    (``5.15-i386-gcov``), since the bare version and ``<version>-amd64`` already name
    columns. kg2632-64's tree is ``2.6.32-guest``.
    """
    if gid in _TREE_ID_EXCEPTIONS:
        return _TREE_ID_EXCEPTIONS[gid]
    entry = kernel_entry(load_guest_recipe() if recipe is None else recipe, gid)
    numbers = entry["version"].split(".")
    version = ".".join(numbers[:3] if numbers[:2] == ["2", "6"] else numbers[:2])
    variant = f"-{entry['variant']}" if "variant" in entry else ""
    return f"{version}-{entry['arch']}{variant}"


def provisionable_trees() -> "list[str]":
    """Return the tree ids of every published guest, variants included, in recipe order.

    A provisioning run given no id fetches these; read from the pins on each call.
    """
    recipe = load_guest_recipe()
    return [tree_id(g, recipe) for g in published_guests()]


def trees_of_kernel(kernel: str) -> "list[str]":
    """Return the tree ids of every published guest of one kernel, in recipe order.

    Raises:
        KeyError: The recipe has no such kernel (an empty name is none), or none of its guests
            is published.
    """
    if not kernel:
        raise KeyError("an empty name is not a kernel")
    recipe = load_guest_recipe()
    return [tree_id(gid, recipe) for gid in guests_of_kernel(kernel)]


def __getattr__(name: str) -> "tuple[str, ...]":
    # ``GUESTS`` is computed each time it is asked for, not at import, so a command that
    # needs no recipe (``input <name>``) runs where there is none.
    if name == "GUESTS":
        return published_guests()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class AssetPinMismatch(RuntimeError):  # noqa: N818 -- the name the design gives it
    """A guest asset's bytes are not the ones pinned in ``kmodcov_guest_pins.json``."""


@dataclass(frozen=True)
class GuestImages:
    """The three files a test needs to boot a guest and build a module for it."""

    bzimage: Path
    initramfs: Path
    buildtree: Path


def cache_dir() -> Path:
    """Where verified assets are kept between runs: :data:`CACHE_VARIABLE`, or the user's own."""
    named = os.environ.get(CACHE_VARIABLE)
    return Path(named) if named else Path.home() / ".cache" / "otto" / "kmodcov-guests"


def _release_of_asset(pins: dict, name: str) -> str:
    return pins.get("asset_release", {}).get(name, pins["release"])


def url_for(name: str) -> str:
    """Return the one URL an asset is fetched from: its pinned release.

    That is the release ``asset_release`` names for it, else the pin file's ``release``.
    """
    return f"{_RELEASES}/{_release_of_asset(_load_pins(), name)}/{name}"


def input_url(name: str) -> str:
    """Return the one URL a build input is fetched from: the pin file's inputs release."""
    return f"{_RELEASES}/{_load_pins()['inputs_release']}/{name}"


def pinned_releases() -> "dict[str, dict[str, str]]":
    """Return every release the pin file names, each with its pinned files and their sha256."""
    pins = _load_pins()
    releases = {pins["inputs_release"]: dict(pins["inputs"])}
    for name, pin in pins["assets"].items():
        releases.setdefault(_release_of_asset(pins, name), {})[name] = pin
    return releases


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class DownloadError(OSError):
    """A file could not be downloaded; the message names it and says why."""


class CutShortError(ConnectionError):
    """A download ended before the length its server had announced."""


def ask_again(ask: "Callable[[], T]", passing: "Callable[[Exception], bool]") -> T:
    """Return what *ask* returns, asking an outside server again a few times if it must.

    *passing* says whether a failure may be gone at the next try; any other one is raised at once,
    and so is the last. The pause before each further try (:data:`PAUSES_S`) is a plain wait: the
    server is not ours, and nothing tells us when it is well again.
    """
    for pause in PAUSES_S:
        try:
            return ask()
        except Exception as exc:  # noqa: PERF203 -- each try is its own
            if not passing(exc):
                raise
            time.sleep(pause)
    return ask()


def _network_failed(exc: Exception) -> bool:
    """Whether *exc* is the network's or a server's trouble, and not an answer.

    A status below 500 is an answer (the file is not there, or not for us), and a full disk is
    this machine's own.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500
    return isinstance(
        exc, (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError)
    )


def _download_once(url: str, dest: Path) -> None:
    with urllib.request.urlopen(url, timeout=_TIMEOUT_S) as response, dest.open("wb") as fh:
        shutil.copyfileobj(response, fh)
        came, said = fh.tell(), response.headers.get("Content-Length")
    # A connection that closes early ends the copy above like a whole file does.
    if said is not None and came != int(said):
        raise CutShortError(f"cut off: {came} of {said} bytes came")


def _download(url: str, dest: Path) -> None:
    tries = 0

    def ask() -> None:
        nonlocal tries
        tries += 1
        _download_once(url, dest)

    try:
        ask_again(ask, _network_failed)
    except (OSError, http.client.HTTPException) as exc:
        times = "1 try" if tries == 1 else f"{tries} tries"
        raise DownloadError(f"{url} could not be downloaded after {times}: {exc!r}") from exc


def _verify(name: str, path: Path, expected: str) -> None:
    actual = _sha256(path)
    if actual != expected:
        path.unlink(missing_ok=True)
        raise AssetPinMismatch(
            f"kmodcov guest asset {name}: sha256 {actual} is not the pin {expected} in "
            f"{_PINS.name}. The file was deleted. A published release is never edited, so "
            f"this is a corrupt download or a substituted file: investigate, do not re-pin."
        )


class AssetNotCachedError(OSError):
    """A file is not cached with its pin while ``OTTO_KMODCOV_NO_PULL=1`` refuses downloads."""


def part_of(name: str) -> str:
    """Return the file that *name* is an unfinished download of (:func:`_fetch`), or nothing."""
    found = re.fullmatch(r"(.+)\.[0-9a-f]+\.part", name)
    return found.group(1) if found else ""


def _fetch(name: str, expected: str, url: str, cache: "Path | None") -> Path:
    where = cache or cache_dir()
    target = where / name
    mirror_only = os.environ.get("OTTO_KMODCOV_NO_PULL") == "1"
    found = "no such file is there"
    # A cached copy is used only if it still matches. One that does not is removed and
    # fetched again; another worker may remove it first, so a vanished file is simply
    # not cached.
    try:
        actual = _sha256(target)
        if actual == expected:
            return target
        found = f"the file there has sha256 {actual}"
        if not mirror_only:
            target.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
    if mirror_only:
        raise AssetNotCachedError(
            f"{name} is not in {where} with its pinned sha256 {expected} ({found}), and "
            f"OTTO_KMODCOV_NO_PULL=1 refuses any download: copy the mirrored file there first"
        )
    where.mkdir(parents=True, exist_ok=True)
    # A name unique to this call: parallel workers may fetch the same asset at once.
    part = target.with_name(f"{name}.{uuid.uuid4().hex}.part")
    try:
        _download(url, part)
        _verify(name, part, expected)
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)
    return target


def pinned_sha256(name: str) -> str:
    """Return the sha256 the pin file gives asset *name*; a KeyError for a name it does not list."""
    pins = _load_pins()["assets"]
    if name not in pins:
        raise KeyError(f"{name} is not a pinned kmodcov guest asset ({_PINS.name})")
    return pins[name]


def pinned_input_sha256(name: str) -> str:
    """Return the sha256 the pin file gives build input *name*; a KeyError for an unknown name."""
    pins = _load_pins()["inputs"]
    if name not in pins:
        raise KeyError(f"{name} is not a pinned kmodcov guest input ({_PINS.name})")
    return pins[name]


def input_named(sha256: str) -> str:
    """Return the build input whose pin is *sha256*; a KeyError when none has it.

    A toolchain's deb is known to ``scripts/provision_kmodcov_kernels.sh`` by its upstream URL,
    and the inputs release holds it under a name of its own. The sha256 is what both state.
    """
    for name, pin in _load_pins()["inputs"].items():
        if pin == sha256:
            return name
    raise KeyError(f"no pinned kmodcov guest input has sha256 {sha256} ({_PINS.name})")


def asset(name: str, cache: "Path | None" = None) -> Path:
    """Return a verified local copy of one pinned asset, fetching it if needed.

    Raises :class:`KeyError` for a name the pin file does not list and
    :class:`AssetPinMismatch` when the bytes are not the pinned ones.
    """
    return _fetch(name, pinned_sha256(name), url_for(name), cache)


def input_asset(name: str, cache: "Path | None" = None) -> Path:
    """Return a verified local copy of one pinned build input (the ``inputs`` section).

    Fetched from the inputs release the pin file names, and from nowhere else;
    raises like :func:`asset`.
    """
    return _fetch(name, pinned_input_sha256(name), input_url(name), cache)


def guest(gid: str, cache: "Path | None" = None) -> GuestImages:
    """Return verified local copies of one guest's kernel, initramfs and module build tree."""
    guests = published_guests()
    if gid not in guests:
        raise KeyError(f"{gid} is not a kmodcov guest; expected one of {', '.join(guests)}")
    word = word_of(gid)
    return GuestImages(
        bzimage=asset(f"{gid}.bzImage", cache),
        initramfs=asset(f"initramfs-{word}.cpio.gz", cache),
        buildtree=asset(f"{gid}-buildtree.tar.xz", cache),
    )


_USAGE = (
    "usage: kmodcov_guests.py asset|input <name> | input-of-sha256 <sha256> | pin <asset> | "
    "installed-assets <gid> | "
    "run-sh <gid> <hop ip> <guest ip> <tap> <port> <kvm|tcg> | test1-guests <kernel> | "
    "kernel-trees <kernel> | provisionable-trees\n"
)


def main(argv: "list[str]") -> int:
    """The shell side's one way in: fetch a file, or describe how test1 boots a guest.

    ``asset|input <name>`` prints the verified local path of one file, what
    ``scripts/provision_kmodcov_kernels.sh`` and ``scripts/bed/guests/kmodcov.sh`` fetch through, so
    the shell side has the same one source and the same pin check.
    ``input-of-sha256 <sha256>`` does the same for the input :func:`input_named` finds.
    ``pin <asset>`` prints :func:`pinned_sha256` and fetches nothing.
    ``installed-assets <gid>`` prints :func:`installed_assets`, one per line, each with a tab and
    its :func:`installed_name`, and
    ``run-sh <gid> <hop ip> <guest ip> <tap> <port> <kvm|tcg>`` prints :func:`test1_run_sh`.
    ``test1-guests <kernel>`` prints the guests of a kernel (every guest when it is empty,
    :func:`guests_of_kernel`) as test1 keeps them, one per line: the id and its
    :data:`TEST1_NETS` row, tab-separated.
    ``kernel-trees <kernel>`` prints :func:`trees_of_kernel`, one per line.
    ``provisionable-trees`` prints :func:`provisionable_trees`, one per line.
    """
    arity = {
        "asset": 2,
        "input": 2,
        "input-of-sha256": 2,
        "pin": 2,
        "installed-assets": 2,
        "run-sh": 7,
        "test1-guests": 2,
        "kernel-trees": 2,
        "provisionable-trees": 1,
    }
    if not argv or arity.get(argv[0]) != len(argv):
        sys.stderr.write(_USAGE)
        return 2
    if argv[0] == "provisionable-trees":
        try:
            text = "".join(f"{tree}\n" for tree in provisionable_trees())
        except (KeyError, ValueError, RuntimeError, OSError) as exc:
            sys.stderr.write(f"provisionable-trees: {exc}\n")
            return 1
        sys.stdout.write(text)
        return 0
    if argv[0] in ("installed-assets", "run-sh", "test1-guests", "kernel-trees"):
        try:
            if argv[0] == "installed-assets":
                found = installed_assets(argv[1])
                text = "".join(f"{asset}\t{installed_name(asset)}\n" for asset in found)
            elif argv[0] == "kernel-trees":
                text = "".join(f"{tree}\n" for tree in trees_of_kernel(argv[1]))
            elif argv[0] == "test1-guests":
                nets = [(gid, TEST1_NETS[gid]) for gid in guests_of_kernel(argv[1])]
                text = "".join(
                    f"{gid}\t{net.hop_ip}\t{net.guest_ip}\t{net.tap}\t{net.port}\n"
                    for gid, net in nets
                )
            else:
                hop_ip, guest_ip, tap, port, accel = argv[2:]
                text = test1_run_sh(
                    argv[1],
                    hop_ip=hop_ip,
                    guest_ip=guest_ip,
                    tap=tap,
                    port=int(port),
                    accel=accel,
                )
        except (KeyError, ValueError, RuntimeError, OSError) as exc:
            sys.stderr.write(f"{argv[1]}: {exc}\n")
            return 1
        sys.stdout.write(text)
        return 0
    answer = {
        "asset": asset,
        "input": input_asset,
        "input-of-sha256": lambda pin: input_asset(input_named(pin)),
        "pin": pinned_sha256,
    }[argv[0]]
    try:
        sys.stdout.write(f"{answer(argv[1])}\n")
    except (KeyError, AssetPinMismatch, OSError) as exc:
        sys.stderr.write(f"{argv[1]}: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
