"""The files the bed's guests download when they start, kept in the Actions cache.

A guest script downloads some files while a bed comes up: the BusyBox guests' kernel and modules
(debs), dropbear's tarball and libcrypt debs, and their pinned BusyBox binaries
(``scripts/bed/guests/busybox.sh``, ``scripts/build_busybox_guest_images.py``); the reboot guest's
pinned cloud image (``scripts/bed/guests/chaos.sh``), which the kernel-module guests' script
(``scripts/bed/guests/ubuntu_modules.sh``) boots too: there is one download of it. The headers
packages of that image's kernel are kept with it: no guest reads them, the runner installs them to
build the module tests' modules. On a runner the guests' files come from one directory instead,
mounted read-only into the containers that run those scripts by ``runner_bed up --guest-files DIR``,
so that a bed downloads nothing from other people's servers while it comes up. The scripts take each
file from it, held to its pin or to its sum in the directory's manifest, and a file that is not
there is a failure that names it.

Every pin is read where it lives (the BusyBox pins file, the dropbear pin, the cloud image and
headers pins) and every download of a guest's file is the guest script's own function, run by its
``fetch`` verb: nothing here restates how a file is made. The kernel and libcrypt debs are the
archive's current ones when the directory is filled (the scripts leave them unpinned on purpose).
One run is always consistent: it takes one directory, whole. But the key does not name the day of
the fill: an entry that GitHub dropped (unused for a week, or evicted for room) is refilled under
the same key with the archive's current debs, and a pull request's own entry may differ from main's.

The path the directory is mounted at is ``guest_files_dir`` of ``scripts/bed/hosts.json``;
``scripts/bed/guests/_seed.sh`` reads it as text. A container of the runner's bed (it has the run
file) that does not find the directory fails instead of downloading.

Run it as ``python -m scripts.bed.guest_files``:

``names``
    What decides the content of each file, sorted, one a line: its kind, its name (a pattern for a
    deb), its pin and the URLs it is downloaded from, and a hash of the text of the functions of
    the guest scripts that download it. The cache key is the hash of this text, so a changed pin,
    URL or recipe is a new key. The code of this module is not in it: the content is pinned.
``fill --out DIR``
    ``DIR`` is new or empty. Every file is downloaded into it, by the BusyBox builder's ``--fetch``
    and the guest scripts' ``fetch`` verbs (the latter as root, for apt), and the headers packages
    by this module; ``names.txt`` and then
    ``manifest.sha256`` (the sha256 of every file, as :func:`render_manifest` writes it) are
    written last, so a cut-off fill is never complete.
``verify --dir DIR``
    ``DIR`` is a whole fill of this checkout's names: ``names.txt`` equals :func:`names`, the
    manifest is that text for the records it holds and lists exactly the files that are there, every
    file is one of the names' and has its manifest sum, every pinned file its pin, and each deb
    pattern one file (the kernel's image and modules of one version). What is wrong is named.
``headers --dir DIR``
    Print the paths of the headers packages in ``DIR``, one a line in the order to install them,
    once each is its pin: what the runner installs is checked before it is installed.
"""

import argparse
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path

from scripts import build_busybox_guest_images as busybox_builder
from scripts import render_chaos_guest_seed as chaos_seed
from scripts.bed import base_images
from scripts.bed.runner_bed import (
    ROOT,
    BedError,
    RealShell,
    Shell,
    hand_back,
    require_new_directory,
    sha256_of,
)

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
HEADERS_CURL = ("curl", "-fsSL", "--retry", "2", "--retry-all-errors", "--max-time", "60")
"""How a headers package (14 MB at most) is downloaded: a server that is busy for a moment is asked
again."""
HEADERS_LIMIT_S = 180
"""How long one URL of a headers package may take with its three tries: the four URLs together take
12 minutes at most, whatever a server asks curl to wait."""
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


def entries(architecture: "str | None" = None) -> "list[Entry]":
    """Return what the directory holds, in a fixed order, for this machine's architecture.

    Raises:
        BedError: A BusyBox binary has no pin, or the machine has no cloud image.
    """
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


def names(architecture: "str | None" = None) -> "list[str]":
    """Return the text that decides every file's content, as sorted lines; see the module docstring.

    Raises:
        BedError: See :func:`entries`, or a recipe function is missing from its script.
    """
    lines = [
        "\t".join(
            (entry.kind, entry.name, *([f"sha256:{entry.pin}"] if entry.pin else []), *entry.urls)
        )
        for entry in entries(architecture)
    ]
    lines += [f"recipe\t{script}\tsha256:{recipe_hash(script)}" for script in RECIPE]
    lines.append(f"layout\t{LAYOUT}")
    return sorted(lines)


def _names_text(architecture: "str | None" = None) -> str:
    return "".join(f"{line}\n" for line in names(architecture))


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


def _download(shell: Shell, entry: Entry, out: Path) -> None:
    """Download *entry* into *out* from the first of its URLs that gives the pinned file.

    Raises:
        BedError: None of them does; the message says what each gave.
    """
    target = out / entry.name
    said: "list[str]" = []
    for url in entry.urls:
        try:
            shell.run([*HEADERS_CURL, "-o", str(target), url], timeout_s=HEADERS_LIMIT_S)
        except BedError as exc:
            said.append(str(exc))
            continue
        actual = sha256_of(target)
        if actual == entry.pin:
            return
        said.append(f"{url} is not the pinned file (sha256 {actual})")
    target.unlink(missing_ok=True)
    raise BedError(f"{entry.name} cannot be downloaded:\n" + "\n".join(said))


def fill(shell: Shell, out: Path, *, architecture: "str | None" = None) -> None:
    """Fill *out* with every file; see the module docstring.

    Raises:
        BedError: *out* is not empty, or a download or a pin check fails (the first stops the
            fill), or the names cannot be made.
    """
    out = out.resolve()
    require_new_directory(out)
    text = _names_text(architecture)
    out.mkdir(parents=True, exist_ok=True)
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
    for entry in entries(architecture):
        if entry.kind == "headers":
            _download(shell, entry, out)
    (out / NAMES_FILE).write_bytes(text.encode())
    made = [path for path in out.iterdir() if path.is_file() and path.name != NAMES_FILE]
    sums = {path.name: sha256_of(path) for path in made}
    (out / MANIFEST_FILE).write_bytes(render_manifest(sums).encode())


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


def problems(directory: Path, architecture: "str | None" = None) -> "list[str]":
    """Return what is wrong with *directory* as a fill of this checkout's names, one line each."""
    found: "list[str]" = []
    manifest = directory / MANIFEST_FILE
    if not manifest.is_file():
        return [f"{manifest} is missing: the fill did not finish"]
    listed = directory / NAMES_FILE
    if not listed.is_file():
        found.append(f"{listed} is missing")
    elif _text_of(listed, found) not in (None, _names_text(architecture)):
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
    wanted = entries(architecture)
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
            found.append(f"{entry.name}: {len(matches)} files match it, not one")
        elif entry.pin and actual[matches[0]] != entry.pin:
            found.append(f"{matches[0]} is not the pinned file (sha256 {actual[matches[0]]})")
    problem = _kernel_problem(list(actual))
    if problem:
        found.append(problem)
    return found


def verify(directory: Path, architecture: "str | None" = None) -> None:
    """Refuse a directory that is not a whole fill of this checkout's names.

    Raises:
        BedError: :func:`problems` found something; the message names each.
    """
    found = problems(directory, architecture)
    if found:
        raise BedError(f"the guest files in {directory} are not whole:\n" + "\n".join(found))


def headers(directory: Path, architecture: "str | None" = None) -> "list[Path]":
    """Return the headers packages in *directory*, in the order to install them, each its pin.

    Raises:
        BedError: One is missing or is not the pinned file.
    """
    paths = []
    for entry in entries(architecture):
        if entry.kind != "headers":
            continue
        path = directory / entry.name
        if not path.is_file():
            raise BedError(f"{path} is missing")
        actual = sha256_of(path)
        if actual != entry.pin:
            raise BedError(f"{path} is not the pinned file (sha256 {actual})")
        paths.append(path)
    return paths


def main(argv: "Sequence[str] | None" = None) -> int:
    """Run the command line; return its exit status."""
    parser = argparse.ArgumentParser(prog="guest_files", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("names")
    sub.add_parser("fill").add_argument("--out", type=Path, required=True)
    sub.add_parser("verify").add_argument("--dir", type=Path, required=True)
    sub.add_parser("headers").add_argument("--dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "names":
            sys.stdout.write(_names_text())
        elif args.command == "fill":
            fill(RealShell(), args.out)
        elif args.command == "headers":
            sys.stdout.write("".join(f"{path}\n" for path in headers(args.dir)))
        else:
            verify(args.dir)
    except BedError as exc:
        print(f"guest_files: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
