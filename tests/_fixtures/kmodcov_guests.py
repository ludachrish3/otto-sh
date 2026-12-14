"""The old-kernel QEMU guests otto_kmodcov is proven on, fetched and verified.

``scripts/build_kmodcov_guest_images.py`` builds them; the outputs are published
as assets of one numbered GitHub release, and ``kmodcov_guest_pins.json`` names
that release and the sha256 of every asset. A test asks :func:`guest` (or
:func:`asset` for one file) and gets a verified local copy under
``~/.cache/otto/kmodcov-guests/``.

There is exactly one source: the release named in the pin file. There is no
fallback host, because no other host serves these bytes; a fetch that fails is
the failure. A cached file whose sha256 is not the pin is deleted and fetched
again; a downloaded one is deleted and refused (:class:`AssetPinMismatch`).
Neither is ever used. A published release is
never edited: a rebuild goes to a new release number and the pin file moves to
it in a reviewed commit.
"""

import hashlib
import json
import shutil
import sys
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

_PINS = Path(__file__).with_name("kmodcov_guest_pins.json")
_RELEASES = "https://github.com/ludachrish3/otto-sh/releases/download"
_TIMEOUT_S = 60

GUESTS: "tuple[str, ...]" = ("kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64")
"""Every guest id, in the build recipe's order."""


class AssetPinMismatch(RuntimeError):  # noqa: N818 -- the name the design gives it
    """A guest asset's bytes are not the ones pinned in ``kmodcov_guest_pins.json``."""


@dataclass(frozen=True)
class GuestImages:
    """The three files a test needs to boot a guest and build a module for it."""

    bzimage: Path
    initramfs: Path
    buildtree: Path


def cache_dir() -> Path:
    """Where verified assets are kept between runs."""
    return Path.home() / ".cache" / "otto" / "kmodcov-guests"


def _load_pins() -> dict:
    return json.loads(_PINS.read_text())


def url_for(name: str) -> str:
    """Return the one URL an asset is fetched from: the pinned release."""
    return f"{_RELEASES}/{_load_pins()['release']}/{name}"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _download(url: str, dest: Path) -> None:
    with urllib.request.urlopen(url, timeout=_TIMEOUT_S) as response, dest.open("wb") as fh:
        shutil.copyfileobj(response, fh)


def _verify(name: str, path: Path, expected: str) -> None:
    actual = _sha256(path)
    if actual != expected:
        path.unlink(missing_ok=True)
        raise AssetPinMismatch(
            f"kmodcov guest asset {name}: sha256 {actual} is not the pin {expected} in "
            f"{_PINS.name}. The file was deleted. A published release is never edited, so "
            f"this is a corrupt download or a substituted file: investigate, do not re-pin."
        )


def _fetch(name: str, expected: str, url: str, cache: "Path | None") -> Path:
    where = cache or cache_dir()
    target = where / name
    # A cached copy is used only if it still matches. One that does not is removed and
    # fetched again; another worker may remove it first, so a vanished file is simply
    # not cached.
    try:
        if _sha256(target) == expected:
            return target
        target.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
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


def asset(name: str, cache: "Path | None" = None) -> Path:
    """Return a verified local copy of one pinned asset, fetching it if needed.

    Raises :class:`KeyError` for a name the pin file does not list and
    :class:`AssetPinMismatch` when the bytes are not the pinned ones.
    """
    pins = _load_pins()["assets"]
    if name not in pins:
        raise KeyError(f"{name} is not a pinned kmodcov guest asset ({_PINS.name})")
    return _fetch(name, pins[name], url_for(name), cache)


def input_asset(name: str, cache: "Path | None" = None) -> Path:
    """Return a verified local copy of one pinned build input (the ``inputs`` section).

    Fetched from the inputs release the pin file names, and from nowhere else;
    raises like :func:`asset`.
    """
    pins = _load_pins()
    if name not in pins["inputs"]:
        raise KeyError(f"{name} is not a pinned kmodcov guest input ({_PINS.name})")
    url = f"{_RELEASES}/{pins['inputs_release']}/{name}"
    return _fetch(name, pins["inputs"][name], url, cache)


def guest(gid: str, cache: "Path | None" = None) -> GuestImages:
    """Return verified local copies of one guest's kernel, initramfs and module build tree."""
    if gid not in GUESTS:
        raise KeyError(f"{gid} is not a kmodcov guest; expected one of {', '.join(GUESTS)}")
    word = "32" if gid.endswith("-32") else "64"
    return GuestImages(
        bzimage=asset(f"{gid}.bzImage", cache),
        initramfs=asset(f"initramfs-{word}.cpio.gz", cache),
        buildtree=asset(f"{gid}-buildtree.tar.xz", cache),
    )


def main(argv: "list[str]") -> int:
    """``kmodcov_guests.py asset|input <name>``: print the verified local path of one file.

    What ``scripts/provision_kmodcov_kernels.sh`` fetches through, so the
    shell side has the same one source and the same pin check.
    """
    if len(argv) != 2 or argv[0] not in ("asset", "input"):
        sys.stderr.write("usage: kmodcov_guests.py asset|input <name>\n")
        return 2
    fetch = asset if argv[0] == "asset" else input_asset
    try:
        sys.stdout.write(f"{fetch(argv[1])}\n")
    except (KeyError, AssetPinMismatch, OSError) as exc:
        sys.stderr.write(f"{argv[1]}: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
