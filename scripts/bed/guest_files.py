"""The files the bed's guests download when they start, kept in the Actions cache.

A guest script downloads some files while a bed comes up: the BusyBox guests' kernel and modules
(debs), dropbear's tarball and libcrypt debs, and their pinned BusyBox binaries
(``scripts/bed/guests/busybox.sh``, ``scripts/build_busybox_guest_images.py``); the reboot guest's
pinned cloud image (``scripts/bed/guests/chaos.sh``), which the kernel-module guests' script
(``scripts/bed/guests/ubuntu_modules.sh``) boots too: there is one download of it. The headers
packages of that image's kernel are kept with it: no guest reads them, the runner unpacks them
(``scripts/bed/kernel_headers.py``) to build the module tests' modules. On a runner the guests'
files come from one directory instead, mounted read-only into the containers that run those
scripts by ``runner_bed up --guest-files DIR``, so that a bed downloads nothing from other people's
servers while it comes up. The scripts take each file from it, held to its pin or to its sum in
the directory's manifest, and a file that is not there is a failure that names it.

Every pin is read where it lives (the BusyBox pins file, the dropbear pin, the cloud image and
headers pins) and every download of a guest's file is the guest script's own function, run by its
``fetch`` verb: nothing here restates how a file is made. The kernel and libcrypt debs are the
archive's current ones when the directory is filled (the scripts leave them unpinned on purpose).
One run is always consistent: it takes one directory, whole. But the key does not name the day of
the fill: an entry that GitHub dropped (unused for a week, or evicted for room) is refilled under
the same key with the archive's current debs, and a pull request's own entry may differ from main's.

An old kernel's job takes a directory of its own, named by ``--kernel KERNEL`` (an entry of the
guest build recipe's ``kernels``): what its guests boot from, the build tree and the kernel
configuration of each of them, and the compilers its modules are built with, each pinned in
``tests/_fixtures/kmodcov_guest_pins.json`` and downloaded from the release named there. It holds
none of the files above and they hold none of it, so the key of each changes with its own pins
alone. Three users read that one directory: the bed's container, where it is mounted, and on the
runner ``scripts/stage_kmodcov_inputs.sh`` and the tests, which read a guest's configuration.

The path the directory is mounted at is ``guest_files_dir`` of ``scripts/bed/hosts.json``;
``scripts/bed/guests/_seed.sh`` reads it as text. A container of the runner's bed (it has the run
file) that does not find the directory fails instead of downloading.

Run it as ``python -m scripts.bed.guest_files``; each verb takes ``--kernel KERNEL``:

``names``
    What decides the content of each file, sorted, one a line: its kind, its name (a pattern for a
    deb), its pin and the URLs it is downloaded from, and a hash of the text of the functions of
    the guest scripts that download it (none, for a kernel). The cache key is the hash of this
    text, so a changed pin, URL or recipe is a new key. The code of this module is not in it: the
    content is pinned.
``fill --out DIR``
    ``DIR`` is new or empty. Every file is downloaded into it, by the BusyBox builder's ``--fetch``
    and the guest scripts' ``fetch`` verbs (the latter as root, for apt), and the headers packages
    by ``kernel_headers.download``; a kernel's files by ``kmodcov_guests``. ``names.txt`` and then
    ``manifest.sha256`` (the sha256 of every file, as :func:`render_manifest` writes it) are
    written last, so a cut-off fill is never complete.

    A kernel's directory may be one that was filled before, as the cache gives it back: each file
    that is its pin is kept, and each other one is fetched again. So is one whose fill was stopped:
    what it left of an unfinished download is removed. Any other name in the directory is a
    refusal, before anything is changed: a fill deletes no file it does not know.
    GitHub never writes a cache entry twice, so a damaged one comes back damaged every night until
    somebody deletes it. ``--entry KEY`` says that the directory came from that entry: when anything
    was missing or wrong, a warning on the job's page names both.
``verify --dir DIR``
    ``DIR`` is a whole fill of this checkout's names: ``names.txt`` equals :func:`names`, the
    manifest is that text for the records it holds and lists exactly the files that are there, every
    file is one of the names' and has its manifest sum, every pinned file its pin, and each deb
    pattern one file (the kernel's image and modules of one version). What is wrong is named.
"""

import argparse
import http.client
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path

from scripts import build_busybox_guest_images as busybox_builder
from scripts import render_chaos_guest_seed as chaos_seed
from scripts.bed import base_images, kernel_headers
from scripts.bed.common import BedError, sha256_of
from scripts.bed.runner_bed import (
    ROOT,
    RealShell,
    Shell,
    hand_back,
    require_new_directory,
)
from tests._fixtures import kmodcov_guests

NAMES_FILE = "names.txt"
MANIFEST_FILE = "manifest.sha256"
"""The two files that are not the guests': the names at the fill (which :func:`verify` compares
with this checkout's) and the sum of every other file, written last. ``guests/_seed.sh`` reads the
manifest's name."""
LAYOUT = "1"
"""Changes when this module changes what a directory holds or how it is judged."""
FETCH_LIMIT_S = 480
"""How long one fetch command may run: the largest file is the 600 MB cloud image. The job allows
45 minutes for three of them and the headers, so a hang ends here, naming the command."""
KERNEL_IMAGE = "linux-image-*_amd64.deb"
KERNEL_MODULES = "linux-modules-*_amd64.deb"
APT_FILES = (KERNEL_IMAGE, KERNEL_MODULES, "libcrypt-dev_*_amd64.deb", "libcrypt1_*_amd64.deb")
"""The debs ``busybox.sh fetch`` leaves, by the pattern ``busybox.sh`` looks for each by (which
packages they come from is that script's). A test runs the script on exactly these."""
RECIPE = {
    "busybox.sh": (
        "busybox_apt_update",
        "busybox_download_tarball",
        "busybox_check_tarball",
        "busybox_download_kernel_debs",
        "busybox_download_libcrypt_debs",
        "role_fetch",
    ),
    "chaos.sh": ("ubuntu_download_image", "ubuntu_hold_image", "role_fetch"),
}
"""The functions of each guest script that decide how its files are made: the key hashes their
text."""
RECIPE_LIBRARIES = {"chaos.sh": ("_ubuntu.sh",)}
"""The library files that hold some of a script's recipe functions, after the script's own."""
READERS = ("ubuntu_modules",)
"""The guest scripts (stems) that read files another script downloads, and download none: they have
no ``fetch`` verb and no row of the recipe, and a host that runs one needs the directory."""
GUESTS = ROOT / "scripts" / "bed" / "guests"
KERNEL_PROVISIONER = ROOT / "scripts" / "provision_kmodcov_kernels.sh"


@dataclass(frozen=True)
class Entry:
    """One file, or one pattern of files, the directory holds."""

    kind: str
    name: str
    """The file name, or the glob of a deb's."""
    pin: str = ""
    """The sha256 the file is held to; empty for the archive's current debs, which the manifest
    alone holds."""
    urls: "tuple[str, ...]" = ()
    """Where the file is downloaded from, as its owner resolves it: a pinned file at another URL
    is the same bytes, but a recipe the key must not miss."""


def shell_function(text: str, name: str) -> str:
    """Return the text of the shell function *name* in *text*: its line to the ``}`` at column 0.

    Raises:
        BedError: The text has no such function.
    """
    found = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", text, re.MULTILINE | re.DOTALL)
    if found is None:
        raise BedError(f"{name}() is not in the script: the key cannot be made")
    return found.group(0)


def recipe_files(script: str) -> "tuple[str, ...]":
    """Return the files, by name under the guests directory, that hold *script*'s recipe."""
    return (script, *RECIPE_LIBRARIES.get(script, ()))


def recipe_hash(script: str) -> str:
    """Return the sha256 of the text of the functions of *script* that download its files."""
    text = "\n".join((GUESTS / name).read_text(encoding="utf-8") for name in recipe_files(script))
    functions = "".join(shell_function(text, name) for name in RECIPE[script])
    return sha256(functions.encode()).hexdigest()


def _asset(name: str) -> Entry:
    return Entry("asset", name, kmodcov_guests.pinned_sha256(name), (kmodcov_guests.url_for(name),))


def _input(name: str) -> Entry:
    pin, url = kmodcov_guests.pinned_input_sha256(name), kmodcov_guests.input_url(name)
    return Entry("input", name, pin, (url,))


def kernel_entries(kernel: str) -> "list[Entry]":
    """Return the files of one old kernel's job: what its guests boot, and its builds and tests use.

    Which build files those are is the provisioning script's own answer (``--inputs``), for the
    machine it runs on: what it does not find there later it refuses to download.

    Raises:
        BedError: There is no such kernel, or a file it needs has no pin.
    """
    try:
        trees = kmodcov_guests.trees_of_kernel(kernel)
        guests = {
            name: _asset(name)
            for gid in kmodcov_guests.guests_of_kernel(kernel)
            for name in (*kmodcov_guests.installed_assets(gid), kmodcov_guests.config_asset(gid))
        }
        asked = subprocess.run(  # noqa: S603
            ["bash", str(KERNEL_PROVISIONER), "--inputs", *trees],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        if asked.returncode:
            raise BedError(f"{kernel}: {asked.stderr.strip()}")
        makers = {
            "asset": _asset,
            "input": _input,
            "sha256": lambda pin: _input(kmodcov_guests.input_named(pin)),
        }
        lines = map(str.split, asked.stdout.splitlines())
        built = [makers[kind](name) for kind, name, *_ in lines]
    except KeyError as exc:
        raise BedError(f"{kernel}: {exc.args[0]}") from exc
    return [*guests.values(), *built]


def entries(architecture: "str | None" = None, *, kernel: str = "") -> "list[Entry]":
    """Return what the directory holds, in a fixed order, for this machine's architecture.

    With *kernel* it is that kernel's files alone (:func:`kernel_entries`), which are always those
    of the machine this runs on.

    Raises:
        BedError: A BusyBox binary has no pin, the machine has no cloud image, or see
            :func:`kernel_entries`.
    """
    if kernel:
        return kernel_entries(kernel)
    arch = architecture or base_images.machine_architecture()
    found: "list[Entry]" = []
    for release in busybox_builder.artifact_releases():
        pin = busybox_builder.pin_of(release)
        if not pin:
            raise BedError(f"{release.filename} has no pin (tests/_fixtures/busybox_pins.json)")
        found.append(Entry("busybox", release.filename, pin, (release.url, release.mirror_url)))
    dropbear = busybox_builder.DROPBEAR_PIN
    found.append(Entry("dropbear", Path(dropbear.url).name, dropbear.sha256, (dropbear.url,)))
    image = chaos_seed.image_pin(arch)
    found.append(Entry("chaos-image", image.filename, image.sha256, (image.url,)))
    found.extend(
        Entry("headers", pin.filename, pin.sha256, pin.urls)
        for pin in chaos_seed.headers_pins(arch)
    )
    found.extend(Entry("apt", pattern) for pattern in APT_FILES)
    return found


def names(architecture: "str | None" = None, *, kernel: str = "") -> "list[str]":
    """Return the text that decides every file's content, as sorted lines; see the module docstring.

    Raises:
        BedError: See :func:`entries`, or a recipe function is missing from its script.
    """
    lines = [
        "\t".join(
            (entry.kind, entry.name, *([f"sha256:{entry.pin}"] if entry.pin else []), *entry.urls)
        )
        for entry in entries(architecture, kernel=kernel)
    ]
    if kernel:
        lines.append(f"kernel\t{kernel}")
    else:
        lines += [f"recipe\t{script}\tsha256:{recipe_hash(script)}" for script in RECIPE]
    lines.append(f"layout\t{LAYOUT}")
    return sorted(lines)


def _names_text(architecture: "str | None" = None, *, kernel: str = "") -> str:
    return "".join(f"{line}\n" for line in names(architecture, kernel=kernel))


def render_manifest(sums: "Mapping[str, str]") -> str:
    """Return the manifest text of *sums* (file name to sha256): the one rendering.

    Sorted by name, one ``<sha256>  <name>`` line each, every line ended by LF. :func:`fill` writes
    it and :func:`problems` accepts no other text for the records it holds.
    """
    return "".join(f"{value}  {name}\n" for name, value in sorted(sums.items()))


def takes_files(scripts: "Sequence[str]") -> bool:
    """Return whether any of the guest scripts *scripts* (stems) downloads files or reads them.

    A script downloads them when it is in RECIPE; the READERS read what another one downloaded.
    """
    return any(f"{name}.sh" in RECIPE or name in READERS for name in scripts)


def _fill_guests(shell: Shell, out: Path, architecture: "str | None") -> None:
    """Download the files of the guests that are no old kernel's into *out*."""
    shell.run(
        [sys.executable, "scripts/build_busybox_guest_images.py", "--fetch", str(out)],
        timeout_s=FETCH_LIMIT_S,
    )
    for script in RECIPE:
        shell.run(
            ["bash", f"scripts/bed/guests/{script}", "fetch", str(out)],
            privileged=True,
            timeout_s=FETCH_LIMIT_S,
        )
    hand_back(shell, out)

    def run(argv: "Sequence[str]", timeout_s: float) -> None:
        shell.run(argv, timeout_s=timeout_s)

    for pin in chaos_seed.headers_pins(architecture or base_images.machine_architecture()):
        kernel_headers.download(pin, out, run)


def _download_pinned(entry: Entry, out: Path) -> None:
    fetch = {"asset": kmodcov_guests.asset, "input": kmodcov_guests.input_asset}[entry.kind]
    try:
        fetch(entry.name, cache=out)
    except (kmodcov_guests.AssetPinMismatch, OSError, http.client.HTTPException) as exc:
        raise BedError(f"{entry.name} from {entry.urls[0]}: {exc}") from exc


def _write_lists(out: Path, names_text: str) -> None:
    """Write the two lists of a filled directory, the manifest last."""
    (out / NAMES_FILE).write_bytes(names_text.encode())
    made = [path for path in out.iterdir() if path.is_file() and path.name != NAMES_FILE]
    sums = {path.name: sha256_of(path) for path in made}
    (out / MANIFEST_FILE).write_bytes(render_manifest(sums).encode())


def _refuse_strangers(out: Path, held: "Sequence[Path]", wanted: "set[str]") -> None:
    """Refuse *out* when it holds anything that a fill of the files *wanted* would not leave there.

    Such a directory may be somebody's own (the cache that every checkout shares holds all the
    files of a kernel too), and a fill replaces files.

    Raises:
        BedError: It does; the message names the first few and says how many.
    """
    known = wanted | {NAMES_FILE, MANIFEST_FILE}
    strangers = sorted(
        path.name
        for path in held
        if not (path.name in known or kmodcov_guests.part_of(path.name) in wanted)
        or (path.exists() and not path.is_file())
    )
    if strangers:
        few, count = strangers[:3], len(strangers)
        raise BedError(
            f"{out} holds {count} name{'s' if count > 1 else ''} that this fill does not know: "
            f"{', '.join(few)}{', ...' if count > len(few) else ''}; nothing was changed: "
            "name another directory"
        )


def _fill_kernel(out: Path, wanted: "Sequence[Entry]", names_text: str) -> "list[str]":
    """Make *out* hold exactly the files *wanted*; return what was missing or wrong in it.

    Raises:
        BedError: See :func:`_refuse_strangers`, or a download fails.
    """
    held = list(out.iterdir())
    _refuse_strangers(out, held, {entry.name for entry in wanted})
    lists = (out / NAMES_FILE, out / MANIFEST_FILE)
    before = [path.read_bytes() if path.is_file() else None for path in lists]
    # Gone until the end, so that a mend that is cut off leaves nothing that looks whole.
    for path in lists:
        path.unlink(missing_ok=True)
    for path in held:
        if kmodcov_guests.part_of(path.name):
            path.unlink(missing_ok=True)
    wrong: "list[str]" = []
    for entry in wanted:
        path = out / entry.name
        actual = sha256_of(path) if path.is_file() else ""
        if actual == entry.pin:
            continue
        found = f"had sha256 {actual}, pinned {entry.pin}" if actual else "was missing"
        wrong.append(f"{entry.name} {found}")
        path.unlink(missing_ok=True)
        _download_pinned(entry, out)
    _write_lists(out, names_text)
    for path, old in zip(lists, before, strict=True):
        if path.read_bytes() != old:
            wrong.append(
                f"{path.name} was {'missing' if old is None else 'not what a fill writes'}"
            )
    return wrong


def fill(
    shell: Shell, out: Path, *, architecture: "str | None" = None, kernel: str = ""
) -> "list[str]":
    """Fill *out* with every file; return what was missing or wrong in a kernel's directory.

    See the module docstring. For the other guests, whose directory is always a new one, the
    answer is empty.

    Raises:
        BedError: *out* may not be filled, or a download or a pin check fails (the first stops
            the fill), or the names cannot be made.
    """
    names_text = _names_text(architecture, kernel=kernel)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError) as exc:
        raise BedError(f"{out} cannot be a directory: {exc.strerror}") from exc
    out = out.resolve()
    if kernel:
        return _fill_kernel(out, entries(kernel=kernel), names_text)
    require_new_directory(out)
    _fill_guests(shell, out, architecture)
    _write_lists(out, names_text)
    return []


def _warning(entry: str, wrong: "Sequence[str]") -> str:
    """Return the line that GitHub shows on the job's page: a damaged cache entry, to delete."""
    return (
        f"::warning::the cache entry {entry} is damaged, and its files were fetched again: delete "
        f"it, or every run does this again (gh cache delete {entry}). " + "; ".join(wrong)
    )


def _kernel_problem(files: "Sequence[str]") -> str:
    """Return what is wrong with the kernel debs among *files*, or an empty string."""
    image = [name for name in files if fnmatchcase(name, KERNEL_IMAGE)]
    modules = [name for name in files if fnmatchcase(name, KERNEL_MODULES)]
    if len(image) != 1 or len(modules) != 1:
        return ""
    version = image[0].removeprefix("linux-image-").partition("_")[0]
    if not modules[0].startswith(f"linux-modules-{version}_"):
        return f"{image[0]} and {modules[0]} are of different kernels"
    return ""


def _text_of(path: Path, found: "list[str]") -> "str | None":
    """Return the UTF-8 text of *path*; a file that is not that is a problem that names it."""
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        found.append(f"{path} is not UTF-8 text")
        return None


def problems(
    directory: Path, architecture: "str | None" = None, *, kernel: str = ""
) -> "list[str]":
    """Return what is wrong with *directory* as a fill of this checkout's names, one line each."""
    found: "list[str]" = []
    manifest = directory / MANIFEST_FILE
    if not manifest.is_file():
        return [f"{manifest} is missing: the fill did not finish"]
    listed = directory / NAMES_FILE
    if not listed.is_file():
        found.append(f"{listed} is missing")
    elif _text_of(listed, found) not in (None, _names_text(architecture, kernel=kernel)):
        found.append(f"{listed} does not list the names of this checkout")
    sums: "dict[str, str]" = {}
    text = _text_of(manifest, found)
    for line in (text or "").splitlines():
        value, _, name = line.partition("  ")
        if not re.fullmatch(r"[0-9a-f]{64}", value) or not name or "/" in name:
            found.append(f"{MANIFEST_FILE} has a line that is not '<sha256>  <name>': {line}")
        else:
            sums[name] = value
    if text is not None and text != render_manifest(sums):
        found.append(
            f"{manifest} is not what a fill writes for the records it holds "
            "(sorted by name, each once, every line ended by LF)"
        )
    present = {path.name: path for path in directory.iterdir()}
    for name in sorted(present.keys() - sums.keys() - {NAMES_FILE, MANIFEST_FILE}):
        found.append(f"{name} is in the directory and not in the manifest")
    wanted = entries(architecture, kernel=kernel)
    for name in sorted((present.keys() - {NAMES_FILE, MANIFEST_FILE}) | sums.keys()):
        if not any(fnmatchcase(name, entry.name) for entry in wanted):
            found.append(f"{name} is none of the files of this checkout's names")
    actual: "dict[str, str]" = {}
    for name, recorded in sums.items():
        path = present.get(name)
        if path is None or not path.is_file():
            found.append(f"{name} is in the manifest and missing")
            continue
        actual[name] = sha256_of(path)
        if actual[name] != recorded:
            found.append(f"{name} is not what the manifest records (truncated or changed)")
    for entry in wanted:
        matches = [name for name in actual if fnmatchcase(name, entry.name)]
        if len(matches) != 1:
            pinned = f" (pinned sha256 {entry.pin})" if entry.pin else ""
            found.append(f"{entry.name}: {len(matches)} files match it, not one{pinned}")
        elif entry.pin and actual[matches[0]] != entry.pin:
            found.append(
                f"{matches[0]} is not the pinned file (sha256 {actual[matches[0]]}, "
                f"pinned {entry.pin})"
            )
    problem = _kernel_problem(list(actual))
    if problem:
        found.append(problem)
    return found


def verify(directory: Path, architecture: "str | None" = None, *, kernel: str = "") -> None:
    """Refuse a directory that is not a whole fill of this checkout's names.

    Raises:
        BedError: :func:`problems` found something; the message names each.
    """
    found = problems(directory, architecture, kernel=kernel)
    if found:
        raise BedError(f"the guest files in {directory} are not whole:\n" + "\n".join(found))


def main(argv: "Sequence[str] | None" = None) -> int:
    """Run the command line; return its exit status."""
    parser = argparse.ArgumentParser(prog="guest_files", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    names_parser = sub.add_parser("names")
    fill_parser = sub.add_parser("fill")
    fill_parser.add_argument("--out", type=Path, required=True)
    fill_parser.add_argument(
        "--entry",
        default="",
        help="the key of the cache entry DIR came from: a warning names it if DIR was not whole",
    )
    verify_parser = sub.add_parser("verify")
    verify_parser.add_argument("--dir", type=Path, required=True)
    for verb in (names_parser, fill_parser, verify_parser):
        verb.add_argument(
            "--kernel",
            default="",
            help="the files of this old kernel's job (kg313-64); empty: the other guests' files",
        )
    args = parser.parse_args(argv)
    try:
        if args.command == "names":
            sys.stdout.write(_names_text(kernel=args.kernel))
        elif args.command == "fill":
            wrong = fill(RealShell(), args.out, kernel=args.kernel)
            if wrong:
                print(_warning(args.entry, wrong) if args.entry else "\n".join(wrong))
        else:
            verify(args.dir, kernel=args.kernel)
    except BedError as exc:
        print(f"guest_files: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
