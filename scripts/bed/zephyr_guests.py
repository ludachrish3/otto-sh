"""Read ``zephyr_guests.json``, the one copy of what the Zephyr guests are, and list their inputs.

The guest scripts, the Vagrantfile (through Ruby's own JSON, for the dev VM's workspaces and SDKs)
and the project3 product build read the table; shell asks this module and starts no second reader::

    python3 -B scripts/bed/zephyr_guests.py guests x86   # unit, version, board, sample, dir, group
    python3 -B scripts/bed/zephyr_guests.py units x86    # what a host needs to run each guest
    python3 -B scripts/bed/zephyr_guests.py groups       # the group names, in order
    python3 -B scripts/bed/zephyr_guests.py versions     # version id, release tag, SDK
    python3 -B scripts/bed/zephyr_guests.py overlays UNIT   # kind (conf, dt), absolute path
    python3 -B scripts/bed/zephyr_guests.py patches VERSION # one version's patches, in name order
    python3 -B scripts/bed/zephyr_guests.py board GROUP VERSION  # the one board of its guests
    python3 -B scripts/bed/zephyr_guests.py get groups.x86.toolchain
    python3 -B scripts/bed/zephyr_guests.py sdk-sum 0.16.8 linux-x86_64 minimal
    python3 -B scripts/bed/zephyr_guests.py inputs [GROUP...]

``inputs`` prints the build manifest: every input of the firmware, named and hashed, in a form that
does not depend on where the checkout is, on the locale, on the order a directory lists its files or
on a clock. Its sha256 is the key under which a build is kept, so an input left out would let a
stale firmware pass for a fresh one; a file that is named and not there is an error, never a line
with an empty hash. A group's own part is the manifest for just that group.

The SDK of each version is a choice made once, here. 2.7 and 3.7 share 0.16.8: an SDK is a
cross-toolchain that is forward-compatible across those branches for ``qemu_x86``, and the SDK of
2.7's own time (0.13) has no ``_minimal.tar.xz`` for aarch64, the format a build downloads. 4.4
declares SDK_VERSION 1.0.1 and refuses 0.16. SDKs of different releases coexist (their directories
carry the release), so a version moves to another SDK by its row alone. Zephyr 1.14 was evaluated
and dropped: its shell, file system and kernel command interface is byte-identical to 2.7's from
otto's side, so it added no coverage, its 2019-era kernel miscompiles under the SDK's gcc 12, and
the gcc 8 of its era has no aarch64 build. Releases are pinned by tag, never by LTS branch: the tip
of ``v3.7-branch`` went from 3.7.2 to 3.7.3-rc1 and every guest built from it then failed the
exact-output contract; bumping a release is this tag and its patches.

The file's fields. ``install_root``: where the guests live on the host that runs them.
``firmware_dir``: where a build leaves its elf files, below the home of the user who builds.
``versions``: per Zephyr version id (it composes into workspace, venv and unit names), the release
``tag`` (never a branch: a branch tip moves on and the guest then fails the exact-output contract)
and the ``sdk``. ``sdks``: per SDK release and host architecture, the sha256 of the minimal tarball
a build downloads and, for the SDK whose qemu the x86 guests run, of the hosttools tarball, which
``zephyr_build.sh build`` downloads once, into the firmware directory, and holds to it (``verify``
holds the directory to it too, and ``qemu`` installs from it); on the VM the SDK's own
``setup.sh -h`` fetches it unchecked.
``groups``: per group (``x86``, ``arm``) the ``toolchain`` its builds need, the out-of-tree
``modules`` they register and, for x86, the ``qemu_sdk`` whose qemu runs the guests. ``guests``: per
guest the lab ``element``, the systemd ``unit`` id, ``group``, ``version``, ``board``, ``sample``
(below ``zephyr/``), ``overlays`` (below ``tests/firmware/zephyr/``, in the order they are layered;
``.conf`` files are Kconfig, ``.overlay`` files devicetree), ``build_dir`` (below the builder's
home), ``tap`` and ``host_ip`` (the host side of its /30, x86 only), ``address`` (what the lab file
calls its ip: the device side of the /30, or for an ARM guest the loopback alias its protocol port
binds), the ``qemu_machine`` arguments, and its ``console_port``, ``protocol_port`` and
``snmp_relay_port`` (null where it has none). ``retired_taps``: devices an earlier layout made and
nothing makes now. ``tftp``: the unit whose host address the TFTP server binds.
"""

import hashlib
import importlib.util
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
"""The checkout this file is part of: inputs are read from here, whatever the working directory."""

GUESTS_FILE = Path(__file__).resolve().with_name("zephyr_guests.json")
FIRMWARE = "tests/firmware/zephyr"
"""Where the overlays, patches and modules are, below the checkout."""

RECIPE = (
    "scripts/bed/guests/zephyr_build.sh",
    "scripts/bed/provision/_lib.sh",
    "scripts/bed/guests/_lib.sh",
    "scripts/bed/zephyr_guests.py",
    "scripts/bed/hosts.py",
)
"""The files whose text is the build recipe: the script, its libraries and the readers."""

_GUEST_FIELDS = (
    "element",
    "unit",
    "group",
    "version",
    "board",
    "sample",
    "overlays",
    "build_dir",
    "tap",
    "host_ip",
    "address",
    "qemu_machine",
    "console_port",
    "protocol_port",
    "snmp_relay_port",
)
_HOST_ARCHS = ("linux-x86_64", "linux-aarch64")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TOP_FIELDS = (
    "install_root",
    "firmware_dir",
    "versions",
    "sdks",
    "groups",
    "guests",
    "retired_taps",
    "tftp",
)


class TableError(ValueError):
    """The table cannot be used: not JSON, a field missing, or two rows that contradict."""


class InputError(RuntimeError):
    """A file the build reads is missing or unreadable."""


def _hosts() -> Any:
    """``hosts.py`` loaded by path: shell runs this file as a script, where no package exists."""
    spec = importlib.util.spec_from_file_location(
        "_bed_hosts", Path(__file__).with_name("hosts.py")
    )
    if spec is None or spec.loader is None:
        raise InputError("scripts/bed/hosts.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise TableError(message)


def _check_sdks(table: "dict[str, Any]") -> None:
    for sdk, hosts in table["sdks"].items():
        _need(set(hosts) == set(_HOST_ARCHS), f"sdks.{sdk} must hold exactly {list(_HOST_ARCHS)}")
        for arch, sums in hosts.items():
            for kind, value in sums.items():
                _need(
                    isinstance(value, str) and bool(_SHA256.fullmatch(value)),
                    f"sdks.{sdk}.{arch}.{kind} is not a sha256 checksum: {value!r}",
                )
            _need("minimal" in sums, f"sdks.{sdk}.{arch} has no minimal checksum")


def _check_guests(table: "dict[str, Any]") -> None:
    guests = table["guests"]
    for guest in guests:
        _need(
            set(guest) == set(_GUEST_FIELDS),
            f"a guest has fields {sorted(guest)}, not {sorted(_GUEST_FIELDS)}"
            + (
                f" (missing {sorted(set(_GUEST_FIELDS) - set(guest))})"
                if set(guest) < set(_GUEST_FIELDS)
                else ""
            ),
        )
        _need(
            guest["group"] in table["groups"], f"{guest['unit']}: unknown group {guest['group']!r}"
        )
        _need(
            guest["version"] in table["versions"],
            f"{guest['unit']}: unknown version {guest['version']!r}",
        )
        _need(
            isinstance(guest["overlays"], list) and bool(guest["overlays"]),
            f"{guest['unit']}: overlays is not a non-empty list",
        )
    for field in ("element", "unit", "build_dir"):
        values = [guest[field] for guest in guests]
        _need(len(set(values)) == len(values), f"two guests share a {field}: {sorted(values)}")
    for field in ("tap", "host_ip", "snmp_relay_port"):
        values = [guest[field] for guest in guests if guest[field] is not None]
        _need(
            len(set(values)) == len(values),
            f"two guests share a {field}: {sorted(map(str, values))}",
        )
    ports = [
        guest[field]
        for guest in guests
        for field in ("console_port", "protocol_port")
        if guest[field]
    ]
    _need(len(set(ports)) == len(ports), f"two serial ports are the same: {sorted(ports)}")


def _check_groups(table: "dict[str, Any]") -> None:
    for name, group in table["groups"].items():
        _need(
            any(guest["group"] == name for guest in table["guests"]),
            f"groups.{name} has no guest (a build of it would sum no firmware)",
        )
        _need(
            isinstance(group.get("toolchain"), str) and bool(group["toolchain"]),
            f"groups.{name} has no toolchain",
        )
        _need(
            isinstance(group.get("modules"), list) and bool(group["modules"]),
            f"groups.{name} has no modules",
        )
        if "qemu_sdk" in group:
            used = {
                table["versions"][guest["version"]]["sdk"]
                for guest in table["guests"]
                if guest["group"] == name
            }
            _need(
                group["qemu_sdk"] in used,
                f"groups.{name}.qemu_sdk {group['qemu_sdk']!r} is not an SDK of the group's guests",
            )
            for arch in _HOST_ARCHS:
                _need(
                    "hosttools" in table["sdks"][group["qemu_sdk"]][arch],
                    f"sdks.{group['qemu_sdk']}.{arch} has no hosttools checksum for the qemu pin",
                )


def read_table(path: Path = GUESTS_FILE) -> "dict[str, Any]":
    """Return the table of *path*, checked.

    Raises:
        TableError: not JSON, a field missing, an unknown reference, or two rows that collide.
    """
    try:
        table = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TableError(f"{path.name} cannot be read: {exc}") from exc
    for field in _TOP_FIELDS:
        _need(field in table, f"{path.name} has no {field!r}")
    for version, row in table["versions"].items():
        _need(
            row.get("sdk") in table["sdks"],
            f"versions.{version}.sdk {row.get('sdk')!r} has no checksums in sdks",
        )
        _need(
            isinstance(row.get("tag"), str) and bool(row["tag"]), f"versions.{version} has no tag"
        )
    _check_sdks(table)
    _check_guests(table)
    _check_groups(table)
    live = {guest["tap"] for guest in table["guests"] if guest["tap"]}
    _need(not live & set(table["retired_taps"]), "retired_taps names a live tap")
    units = {guest["unit"] for guest in table["guests"]}
    _need(
        table["tftp"].get("unit") in units, f"tftp.unit {table['tftp'].get('unit')!r} is no guest"
    )
    return table


def guests_of(table: "dict[str, Any]", groups: "list[str] | None" = None) -> "list[dict[str, Any]]":
    """Return the guests of *groups* (all when ``None`` or empty), in the table's order."""
    return [guest for guest in table["guests"] if not groups or guest["group"] in groups]


def versions_of(table: "dict[str, Any]", groups: "list[str] | None" = None) -> "list[str]":
    """Return the Zephyr versions of the guests of *groups* (all when ``None`` or empty), sorted.

    The one place that says which workspaces a set of groups needs, for the recipe's key and for
    what a ready-made archive holds.
    """
    return sorted({guest["version"] for guest in guests_of(table, groups)})


def sdks_of(table: "dict[str, Any]", versions: "list[str]") -> "list[str]":
    """Return the SDK releases the Zephyr *versions* are built with, sorted, once each."""
    return sorted({table["versions"][version]["sdk"] for version in versions})


@dataclass(frozen=True)
class Overlay:
    """One overlay file of a guest."""

    kind: str
    """``conf`` for a Kconfig fragment, ``dt`` for a devicetree overlay."""

    path: Path


def overlay_files(guest: "dict[str, Any]", root: Path = ROOT) -> "list[Overlay]":
    """Return each overlay of *guest* in the order they are layered."""
    return [
        Overlay("dt" if name.endswith(".overlay") else "conf", root / FIRMWARE / name)
        for name in guest["overlays"]
    ]


def patch_files(version: str, root: Path = ROOT) -> "list[Path]":
    """Return the patches of *version* in name order.

    Raises:
        InputError: the patches directory is missing (no patches would hide a deleted directory).
    """
    directory = root / FIRMWARE / "patches"
    if not directory.is_dir():
        raise InputError(f"missing input {FIRMWARE}/patches")
    return sorted(path for path in directory.glob(f"{version}-*.patch") if path.is_file())


def _is_leftover(relative: Path) -> bool:
    """Return whether *relative* is a leftover of an editor or a file manager.

    ``.DS_Store``, a swap file, ``x.c~`` or anything in a dot directory: CMake lists each source by
    name, so none can reach a build, and counting one would make two checkouts of one commit differ.
    """
    return relative.name.endswith("~") or any(part.startswith(".") for part in relative.parts)


def module_files(module: str, root: Path = ROOT) -> "list[Path]":
    """Return every file of the out-of-tree module directory *module*, in name order.

    The leftovers of an editor or a file manager (dot files and ``*~``) are left out.
    """
    directory = root / module
    if not directory.is_dir():
        raise InputError(f"missing input {module}")
    found = sorted(
        path
        for path in directory.rglob("*")
        if path.is_file() and not _is_leftover(path.relative_to(directory))
    )
    if not found:
        raise InputError(f"missing input: {module} holds no file")
    return found


def _digest(path: Path, root: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        raise InputError(f"missing input {path.relative_to(root).as_posix()}") from None
    except OSError as exc:
        raise InputError(
            f"cannot read {path.relative_to(root).as_posix()}: {exc.strerror}"
        ) from exc


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _workspace_parts(
    table: "dict[str, Any]", groups: "list[str] | None", root: Path
) -> "dict[str, list[str]]":
    """Return the lines of *groups*' workspaces by kind: what ``zephyr_build.sh workspaces`` reads.

    The recipe files, the groups' toolchains, the versions and SDKs the groups use, and the
    patches of those versions. The guests, their overlays and the modules are not here: they
    decide a firmware, not a workspace.
    """
    selected = guests_of(table, groups)
    names = sorted({guest["group"] for guest in selected})
    versions = versions_of(table, groups)
    sdks = sdks_of(table, versions)
    patches: "dict[str, str]" = {}
    for version in versions:
        for path in patch_files(version, root):
            patches[path.relative_to(root).as_posix()] = _digest(path, root)
    return {
        "recipe": [f"recipe {rel} {_digest(root / rel, root)}" for rel in sorted(RECIPE)],
        "toolchain": [f"toolchain {name} {table['groups'][name]['toolchain']}" for name in names],
        "version": [
            f"version {version} {_canon(table['versions'][version])}" for version in versions
        ],
        "sdk": [f"sdk {sdk} {_canon(table['sdks'][sdk])}" for sdk in sdks],
        "patch": [f"patch {rel} {digest}" for rel, digest in sorted(patches.items())],
    }


def workspace_lines(table: "dict[str, Any]", groups: "list[str] | None", root: Path) -> "list[str]":
    """Return the manifest lines that decide the workspaces of *groups*, in a fixed order.

    The same lines as :func:`manifest` holds for the recipe, the versions, the SDKs and the
    patches (so one decision is made in one place), and a ``toolchain`` line for each group in
    the place of its whole row.

    Raises:
        InputError: a file the build reads is missing or unreadable.
    """
    parts = _workspace_parts(table, groups, root)
    return [
        line for kind in ("recipe", "toolchain", "version", "sdk", "patch") for line in parts[kind]
    ]


def manifest(table: "dict[str, Any]", groups: "list[str] | None" = None, root: Path = ROOT) -> str:
    """Return the manifest of everything the firmware of *groups* is built from.

    One line per input, in a fixed order: the recipe files, the groups' rows, the versions and SDKs
    they use, each guest's whole row, then every overlay, module file and patch with its sha256.
    Paths are relative to the checkout.

    Raises:
        InputError: a file the build reads is missing or unreadable.
    """
    selected = guests_of(table, groups)
    names = sorted({guest["group"] for guest in selected})
    parts = _workspace_parts(table, groups, root)
    hashed: "dict[str, dict[str, str]]" = {"overlay": {}, "module": {}}
    for guest in selected:
        for overlay in overlay_files(guest, root):
            hashed["overlay"][overlay.path.relative_to(root).as_posix()] = _digest(
                overlay.path, root
            )
    for name in names:
        for module in table["groups"][name]["modules"]:
            for path in module_files(module, root):
                hashed["module"][path.relative_to(root).as_posix()] = _digest(path, root)
    lines = ["zephyr-firmware-inputs 1"]
    lines += parts["recipe"]
    lines += [f"group {name} {_canon(table['groups'][name])}" for name in names]
    lines += parts["version"]
    lines += parts["sdk"]
    lines += [f"guest {guest['unit']} {_canon(guest)}" for guest in sorted(selected, key=_unit)]
    for kind in ("overlay", "module"):
        lines += [f"{kind} {rel} {digest}" for rel, digest in sorted(hashed[kind].items())]
    lines += parts["patch"]
    return "\n".join(lines) + "\n"


def _unit(guest: "dict[str, Any]") -> str:
    return str(guest["unit"])


class RefusalError(Exception):
    """A command that cannot be answered: its message, and the exit status (2 usage, 1 data)."""

    def __init__(self, message: str, status: int = 1) -> None:
        super().__init__(message)
        self.status = status


def _known_groups(table: "dict[str, Any]", names: "list[str]") -> None:
    unknown = [name for name in names if name not in table["groups"]]
    if unknown:
        raise RefusalError(
            f"unknown group {unknown[0]!r}; the groups are {sorted(table['groups'])}\n{_USAGE}", 2
        )


def _cmd_guests(table: "dict[str, Any]", args: "list[str]") -> "list[str]":
    _known_groups(table, args)
    fields = ("unit", "version", "board", "sample", "build_dir", "group")
    return ["\t".join(guest[field] for field in fields) for guest in guests_of(table, args)]


def _cell(value: Any) -> str:
    """Return one field of a row that shell reads with tabs: ``-`` where there is none.

    ``read`` would drop an empty field between two tabs.
    """
    if value is None:
        return "-"
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value)


def _cmd_units(table: "dict[str, Any]", args: "list[str]") -> "list[str]":
    """Return what the host that runs a guest needs of it, one row per guest.

    The fields are its unit, group, version, board, TAP, the host side of its /30, its address,
    the qemu machine arguments (one field, separated by spaces), its console, protocol and SNMP
    relay ports, and the SDK whose qemu its group pins (``-`` for none).
    """
    _known_groups(table, args)
    fields = (
        "unit",
        "group",
        "version",
        "board",
        "tap",
        "host_ip",
        "address",
        "qemu_machine",
        "console_port",
        "protocol_port",
        "snmp_relay_port",
    )
    rows = []
    for guest in guests_of(table, args):
        cells = [_cell(guest[field]) for field in fields]
        cells.append(_cell(table["groups"][guest["group"]].get("qemu_sdk")))
        rows.append("\t".join(cells))
    return rows


def _cmd_groups(table: "dict[str, Any]", _args: "list[str]") -> "list[str]":
    return list(table["groups"])


def _cmd_versions(table: "dict[str, Any]", _args: "list[str]") -> "list[str]":
    return [f"{key}\t{row['tag']}\t{row['sdk']}" for key, row in table["versions"].items()]


def _cmd_overlays(table: "dict[str, Any]", args: "list[str]") -> "list[str]":
    found = [guest for guest in table["guests"] if guest["unit"] == args[0]]
    if not found:
        raise RefusalError(f"no guest has the unit {args[0]!r}")
    return [f"{overlay.kind}\t{overlay.path}" for overlay in overlay_files(found[0])]


def _cmd_patches(table: "dict[str, Any]", args: "list[str]") -> "list[str]":
    if args[0] not in table["versions"]:
        raise RefusalError(f"no version {args[0]!r}")
    return [str(path) for path in patch_files(args[0])]


def _cmd_get(table: "dict[str, Any]", args: "list[str]") -> "list[str]":
    hosts = _hosts()
    try:
        return str(hosts.render(hosts.lookup(table, args[0]))).splitlines()
    except (KeyError, TypeError) as exc:
        raise RefusalError(f"{GUESTS_FILE.name} has no value at {args[0]!r} ({exc})") from exc


def _cmd_sdk_sum(table: "dict[str, Any]", args: "list[str]") -> "list[str]":
    sdk, arch, kind = args
    try:
        return [table["sdks"][sdk][arch][kind]]
    except KeyError:
        raise RefusalError(f"no {kind} checksum for sdk {sdk} on {arch}") from None


def _cmd_board(table: "dict[str, Any]", args: "list[str]") -> "list[str]":
    group, version = args
    _known_groups(table, [group])
    boards = sorted({g["board"] for g in guests_of(table, [group]) if g["version"] == version})
    if not boards:
        raise RefusalError(f"no guest of the {group} group is built for version {version!r}")
    if len(boards) > 1:
        raise RefusalError(
            f"the {group} guests of version {version!r} are on {len(boards)} boards, {boards}: "
            "no one board to name"
        )
    return boards


def _cmd_qemu_sdk(table: "dict[str, Any]", args: "list[str]") -> "list[str]":
    """Answer the SDK whose qemu runs the group's guests; no line for a group that has none."""
    _known_groups(table, args)
    sdk = table["groups"][args[0]].get("qemu_sdk")
    return [] if sdk is None else [sdk]


def _cmd_inputs(table: "dict[str, Any]", args: "list[str]") -> "list[str]":
    _known_groups(table, args)
    return manifest(table, args).splitlines()


_COMMANDS = {
    "guests": (_cmd_guests, None),
    "units": (_cmd_units, None),
    "groups": (_cmd_groups, 0),
    "versions": (_cmd_versions, 0),
    "overlays": (_cmd_overlays, 1),
    "patches": (_cmd_patches, 1),
    "board": (_cmd_board, 2),
    "get": (_cmd_get, 1),
    "sdk-sum": (_cmd_sdk_sum, 3),
    "qemu-sdk": (_cmd_qemu_sdk, 1),
    "inputs": (_cmd_inputs, None),
}
"""Each command and the number of arguments it takes (``None``: any number of group names)."""

_USAGE = (
    "usage: zephyr_guests.py guests|units|inputs [GROUP...] | groups | versions | overlays UNIT | "
    "patches VERSION | board GROUP VERSION | get PATH | sdk-sum SDK HOST KIND | "
    "qemu-sdk GROUP"
)


def run(args: "list[str]") -> "list[str]":
    """Return the output lines of the command line *args*.

    Raises:
        RefusalError: the command is unknown or malformed (status 2), or cannot be answered
            (status 1).
        TableError: the table cannot be used.
        InputError: a file the build reads is missing.
    """
    command, *rest = args or [""]
    if command not in _COMMANDS:
        raise RefusalError(f"cannot run {command!r}\n{_USAGE}", 2)
    function, arity = _COMMANDS[command]
    if arity is not None and len(rest) != arity:
        raise RefusalError(f"{command} takes {arity} argument(s), not {len(rest)}\n{_USAGE}", 2)
    return function(read_table(), rest)


def main(argv: "list[str] | None" = None) -> int:
    """Run the command line; return its exit status."""
    try:
        rows = run(sys.argv[1:] if argv is None else argv)
    except RefusalError as exc:
        print(f"zephyr_guests.py: {exc}", file=sys.stderr)
        return exc.status
    except (TableError, InputError) as exc:
        print(f"zephyr_guests.py: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write("".join(f"{row}\n" for row in rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
