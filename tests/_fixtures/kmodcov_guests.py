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
Neither is ever used. With ``OTTO_KMODCOV_NO_PULL=1`` (a hosted build's
mirror-only switch) nothing is downloaded: a file not already cached with its pin
is refused (:class:`AssetNotCachedError`). A published release is
never edited: a rebuild goes to a new release number and the pin file moves to
it in a reviewed commit.
"""

import hashlib
import json
import os
import shutil
import sys
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

_PINS = Path(__file__).with_name("kmodcov_guest_pins.json")
RECIPE_IN_CHECKOUT = Path("scripts", "kmodcov_guests", "recipe.json")
"""Where the guest build recipe sits, relative to the checkout root."""
_RELEASES = "https://github.com/ludachrish3/otto-sh/releases/download"
_TIMEOUT_S = 60


def guest_ids(recipe: dict) -> "list[str]":
    """Return every guest id a build recipe defines, each entry's variants right after it."""
    ids: "list[str]" = []
    for key, kernel in recipe["kernels"].items():
        ids.append(key)
        ids.extend(f"{key}-{name}" for name in kernel.get("variants", {}))
    return ids


def kernel_entry(recipe: dict, gid: str) -> dict:
    """Return the recipe entry of *gid*; a variant id gets a new, merged entry.

    A base id returns the recipe's own object. A variant ``<base>-<name>`` is its
    base without ``variants``, with the variant's ``frags`` and ``checks`` after
    the base's, its ``check_notes`` laid over the base's, and ``variant`` naming
    it. The recipe is never changed. An unknown id is a KeyError naming every id.
    """
    kernels = recipe["kernels"]
    if gid in kernels:
        return kernels[gid]
    for key, kernel in kernels.items():
        for name, extra in kernel.get("variants", {}).items():
            if gid == f"{key}-{name}":
                merged = {k: v for k, v in kernel.items() if k != "variants"}
                merged["frags"] = [*kernel.get("frags", []), *extra.get("frags", [])]
                merged["checks"] = [*kernel.get("checks", []), *extra.get("checks", [])]
                merged["check_notes"] = {
                    **kernel.get("check_notes", {}),
                    **extra.get("check_notes", {}),
                }
                merged["variant"] = name
                return merged
    raise KeyError(f"{gid} is not a guest id; the ids are {', '.join(guest_ids(recipe))}")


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


def _load_pins() -> dict:
    return json.loads(_PINS.read_text())


def published_guests() -> "tuple[str, ...]":
    """Every published guest id, in the build recipe's order: a recipe id whose kernel is pinned.

    A recipe entry not yet published (no pinned ``<id>.bzImage``) is not a guest here.
    Read from the recipe and the pins on each call; :data:`GUESTS` is its value.
    """
    assets = _load_pins()["assets"]
    return tuple(g for g in guest_ids(load_guest_recipe()) if f"{g}.bzImage" in assets)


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
    """Where verified assets are kept between runs."""
    return Path.home() / ".cache" / "otto" / "kmodcov-guests"


def url_for(name: str) -> str:
    """Return the one URL an asset is fetched from: its pinned release.

    That is the release ``asset_release`` names for it, else the pin file's ``release``.
    """
    pins = _load_pins()
    return f"{_RELEASES}/{pins.get('asset_release', {}).get(name, pins['release'])}/{name}"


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


class AssetNotCachedError(OSError):
    """A file is not cached with its pin while ``OTTO_KMODCOV_NO_PULL=1`` refuses downloads."""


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
    if os.environ.get("OTTO_KMODCOV_NO_PULL") == "1":
        raise AssetNotCachedError(
            f"{name} is not in {where} with its pinned sha256 {expected}, and "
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
    guests = published_guests()
    if gid not in guests:
        raise KeyError(f"{gid} is not a kmodcov guest; expected one of {', '.join(guests)}")
    word = word_of(gid)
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
