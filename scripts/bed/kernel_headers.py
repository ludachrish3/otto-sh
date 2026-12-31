"""The kernel headers the module guests' test modules are built against, unpacked in the cache.

The guests run the kernel of one pinned cloud image (``IMAGE_KERNEL_RELEASE`` of
``scripts/render_chaos_guest_seed.py``), which is not the kernel of the machine that builds the
modules. The two packages that hold that kernel's headers are pinned there too. They are not
installed: ``dpkg-deb -x`` unpacks each into one directory, so that a developer's machine and a
GitHub runner build the same way, with no root and no change to the system's packages. The packages
hold only relative links inside ``usr/src`` (the ``lib/modules/<release>/build`` link of an
installed package is absolute and is not unpacked into use), so the tree works from any place.

The directory is ``${XDG_CACHE_HOME:-~/.cache}/otto-bed/kernel-headers-<arch>-<12 digits of the
sha256 over the pins' sums>``: another pin is another directory. It is made under another name and
renamed, so a half-made one is never used, and a process holds an exclusive lock on ``<root>.lock``
from its look at the root to the rename: one process unpacks and the others wait for it.

This file imports the guest table and ``scripts/bed/common.py`` and nothing else of the project, so
that it does not reach the runner's bring-up, the guest files or the image store.

Run it as ``python -m scripts.bed.kernel_headers [--from DIR]``: it prints the build tree, making it
first when it is absent. ``--from`` is a directory that holds the two packages (a runner's guest
files); without it they are downloaded.
"""

import argparse
import fcntl
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from scripts import render_chaos_guest_seed as chaos_seed
from scripts.bed.common import BedError, machine_architecture, sha256_of

CURL = ("curl", "-fsSL", "--retry", "2", "--retry-all-errors", "--max-time", "60")
"""How a package (14 MB at most) is downloaded: a busy server is asked again."""
DOWNLOAD_LIMIT_S = 180
"""How long one URL of a package may take with its three tries: the four URLs together take 12
minutes at most, whatever a server asks curl to wait."""
UNPACK_LIMIT_S = 300
"""How long one ``dpkg-deb -x`` may take; the packages are a few thousand small files."""
STAGE = ".stage-"
"""What a directory under construction is named after its root: the lock's holder owns every one."""

Run = Callable[[Sequence[str], float], None]
"""One command and its time limit; a failure raises :class:`BedError`."""


def run_command(argv: Sequence[str], timeout_s: float) -> None:
    """Run *argv*, which must succeed within *timeout_s*.

    Raises:
        BedError: It cannot be started, fails or runs too long; the message has its output.
    """
    try:
        done = subprocess.run(  # noqa: S603 -- a fixed argv, no shell
            list(argv), capture_output=True, text=True, check=False, timeout=timeout_s
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BedError(f"{argv[0]} cannot run: {exc}") from exc
    if done.returncode != 0:
        raise BedError(
            f"{argv[0]} failed with status {done.returncode}: {done.stderr.strip()}",
            stdout=done.stdout,
            stderr=done.stderr,
        )


def pinned(directory: Path, pin: chaos_seed.HeadersPin) -> Path:
    """Return the file of *pin* in *directory*, held to the pin's sha256.

    Raises:
        BedError: It is missing or is another file; the message names it.
    """
    path = directory / pin.filename
    if not path.is_file():
        raise BedError(f"{path} is missing")
    actual = sha256_of(path)
    if actual != pin.sha256:
        raise BedError(f"{path} is not the pinned file (sha256 {actual})")
    return path


def download(pin: chaos_seed.HeadersPin, out: Path, run: "Run | None" = None) -> Path:
    """Download *pin* into *out* from the first of its URLs that gives the pinned file.

    Raises:
        BedError: None of them does; the message says what each gave.
    """
    run = run or run_command
    target = out / pin.filename
    said: "list[str]" = []
    for url in pin.urls:
        try:
            run([*CURL, "-o", str(target), url], DOWNLOAD_LIMIT_S)
        except BedError as exc:
            said.append(str(exc))
            continue
        actual = sha256_of(target)
        if actual == pin.sha256:
            return target
        said.append(f"{url} is not the pinned file (sha256 {actual})")
    target.unlink(missing_ok=True)
    raise BedError(f"{pin.filename} cannot be downloaded:\n" + "\n".join(said))


def headers_root(arch: "str | None" = None) -> Path:
    """Return the directory the headers of *arch* are unpacked into; it touches no file."""
    arch = arch or machine_architecture()
    sums = "".join(pin.sha256 for pin in chaos_seed.headers_pins(arch))
    # A value that is not an absolute path is ignored, as the XDG specification says.
    configured = os.environ.get("XDG_CACHE_HOME", "")
    cache = Path(configured) if Path(configured).is_absolute() else Path.home() / ".cache"
    return (
        cache
        / "otto-bed"
        / f"kernel-headers-{arch}-{hashlib.sha256(sums.encode()).hexdigest()[:12]}"
    )


def build_tree(arch: "str | None" = None) -> Path:
    """Return the kernel build tree under :func:`headers_root`: what a module's ``KDIR`` is."""
    return headers_root(arch) / "usr/src" / f"linux-headers-{chaos_seed.IMAGE_KERNEL_RELEASE}"


def _unpack(root: Path, arch: str, source: "Path | None") -> None:
    """Make *root* from the packages of *source* (or downloaded), renamed into place when whole."""
    stage = Path(tempfile.mkdtemp(prefix=f"{root.name}{STAGE}", dir=root.parent))
    scratch = None
    if source is None:
        scratch = Path(tempfile.mkdtemp(prefix=f"{root.name}{STAGE}download-", dir=root.parent))
    try:
        # Every package is held to its pin before any is unpacked.
        packages = [
            pinned(source, pin) if scratch is None else download(pin, scratch)
            for pin in chaos_seed.headers_pins(arch)
        ]
        for package in packages:
            run_command(["dpkg-deb", "-x", str(package), str(stage)], UNPACK_LIMIT_S)
        tree = stage / build_tree(arch).relative_to(root)
        for needed in ("Makefile", ".config"):
            if not (tree / needed).is_file():
                raise BedError(
                    f"the unpacked headers have no {needed} in {tree.relative_to(stage)}"
                )
        stage.chmod(0o755)
        # The files are on disk before the name is: a reset just after the rename must not leave
        # a root of empty files, which every later call would trust.
        os.sync()
        try:
            stage.rename(root)
        except OSError:
            if not root.is_dir():
                raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)


def ensure(source: "Path | None" = None, arch: "str | None" = None) -> Path:
    """Return :func:`build_tree`, unpacking the headers first when their root is absent.

    The packages come from *source* (each held to its pin) or are downloaded.

    Raises:
        BedError: A package is missing, is not its pin or cannot be downloaded, ``dpkg-deb``
            fails, the tree has no ``Makefile`` or ``.config``, or the cache cannot be written
            (the message names its directory); nothing is left in the root's place.
    """
    arch = arch or machine_architecture()
    root = headers_root(arch)
    if root.is_dir():
        return build_tree(arch)  # the root appears only by rename: this one is whole
    try:
        root.parent.mkdir(parents=True, exist_ok=True)
        with Path(f"{root}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not root.is_dir():
                # The lock is held: a staging directory that is here belongs to a run that died.
                for dead in root.parent.glob(f"{root.name}{STAGE}*"):
                    shutil.rmtree(dead, ignore_errors=True)
                _unpack(root, arch, source)
    except OSError as exc:
        raise BedError(f"the kernel headers cannot be made in {root.parent}: {exc}") from exc
    return build_tree(arch)


def main(argv: "Sequence[str] | None" = None) -> int:
    """Run the command line; return its exit status."""
    parser = argparse.ArgumentParser(
        prog="kernel_headers", description="Print the headers' build tree."
    )
    parser.add_argument("--from", dest="source", type=Path, help="a directory with the packages")
    args = parser.parse_args(argv)
    try:
        sys.stdout.write(f"{ensure(args.source)}\n")
    except BedError as exc:
        print(f"kernel_headers: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
