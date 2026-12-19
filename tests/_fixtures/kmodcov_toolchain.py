"""Each guest tree's toolchain, and the ordered inventory of ``make kmodcov``'s kernel ids.

One home for what builds against a guest's module build tree and what reads its
coverage: the image of the guest's module-build column, the recipe's compilers,
the gcc that column pins and the gcov of that gcc. The module-build column is the
recipe's build column, except where :data:`MODULE_BUILD_COLUMNS` names another.
The column, image and host compiler come from the guest build recipe, through the
guest builder's own rules; the gcc version from the column's pinned packages.

The inventory is today's kernel ids followed by every other guest's tree, in
recipe order. Three projections of it: :func:`supported_trees` (every guest tree),
:func:`provisionable_trees` (published guests, variants included: what a
provisioning run given no id fetches) and :func:`default_build_trees` (published
base guests built in the recipe's own kernel column: the guest trees ``make kmodcov``
builds as compile-only columns by default). The last two read the pin file on every
call.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from scripts.build_kmodcov_guest_images import build_column, build_image_name, host_cc
from tests._fixtures import kmodcov_guests
from tests._fixtures.kmodcov_guests import guest_ids, kernel_entry, load_guest_recipe, tree_id
from tests._fixtures.paths import CHECKOUT_ROOT

TODAYS_KERNEL_IDS = (
    "2.6.16-x86_64",
    "2.6.16-i386",
    "2.6.25-x86_64",
    "2.6.25-i386",
    "2.6.32",
    "2.6.32-guest",
    "3.13",
    "4.4",
    "5.4",
    "5.15",
    "6.17",
)
"""The kernel ids before the newer guests' trees, oldest first, in the Makefile's order."""

_SCRIPTS = CHECKOUT_ROOT / "scripts"
_PROVISION = _SCRIPTS / "provision_kmodcov_kernels.sh"
_TOOLCHAINS = _SCRIPTS / "kmodcov_guests" / "toolchains"
_GCC = re.compile(r"/gcc-(?P<major>[0-9.]+)_(?P<version>\d+\.\d+\.\d+)-")

MODULE_BUILD_COLUMNS = {"6.17-amd64": "6.17-amd64-gnu"}
"""Recipe build column -> the column modules build in, where the two differ.

Ubuntu 25.10's default Rust coreutils crash under qemu-user, so the 6.17 guest
build column's image cannot be built on an arm64 machine. ``6.17-amd64-gnu`` is
the same base and packages with GNU coreutils put first; the guest kernels
themselves stay built in ``6.17-amd64``, which their source records name."""


@dataclass(frozen=True)
class GuestToolchain:
    """What builds modules against one guest's tree, and what reads their coverage."""

    guest: str
    tree_id: str
    isa: str
    column: str
    """The recipe's build column: the one the guest kernel was built in."""
    module_column: str
    """The column modules build in and coverage is read in."""
    image: str
    cc: str
    hostcc: str
    gcc_version: str
    gcov_tool: str
    wrapper: str
    """The file name of the gcov wrapper provisioning writes for :attr:`module_column`."""


def _column_pins(column: str) -> str:
    """Return the pinned package lines a column's image is built from."""
    debs = _TOOLCHAINS / f"{column}.debs"
    if debs.is_file():
        return debs.read_text(encoding="utf-8")
    # The 2.6.32 column pins its packages in the provisioning script's downloads_for.
    script = _PROVISION.read_text(encoding="utf-8")
    block = re.search(
        rf"^\s*{re.escape(column)}\) cat <<EOF\n(?P<lines>.*?)^EOF$",
        script,
        re.MULTILINE | re.DOTALL,
    )
    if block is None:
        raise KeyError(f"no pinned packages for column {column} in {_TOOLCHAINS} or {_PROVISION}")
    return block["lines"]


def _gcc_of(column: str) -> "re.Match[str]":
    found = {(m["major"], m["version"]): m for m in _GCC.finditer(_column_pins(column))}
    if len(found) != 1:
        raise ValueError(f"column {column} pins {len(found)} gcc packages, not one: {list(found)}")
    return next(iter(found.values()))


def guest_toolchain(gid: str, recipe: "dict | None" = None) -> GuestToolchain:
    """Return the toolchain of guest *gid*'s tree; an unknown id is a KeyError."""
    recipe = load_guest_recipe() if recipe is None else recipe
    entry = kernel_entry(recipe, gid)
    column = build_column(entry, recipe)
    module_column = MODULE_BUILD_COLUMNS.get(column, column)
    gcc = _gcc_of(column)
    gcov_tool = f"gcov-{gcc['major']}"
    return GuestToolchain(
        guest=gid,
        tree_id=tree_id(gid, recipe),
        isa=entry["arch"],
        column=column,
        module_column=module_column,
        image=(
            build_image_name(entry, recipe)
            if module_column == column
            else f"otto-kmodcov-kernel:{module_column}"
        ),
        cc=entry["cc"],
        hostcc=host_cc(entry),
        gcc_version=gcc["version"],
        gcov_tool=gcov_tool,
        wrapper=f"{gcov_tool}-wrapper",
    )


def gcov_wrapper_path(gid: str, kernels_dir: Path) -> Path:
    """The gcov wrapper reading guest *gid*'s gcc counters, under *kernels_dir*.

    Provisioning writes it there; every lab overlay and assertion reads the path here.
    """
    return kernels_dir / guest_toolchain(gid).wrapper


def tree_inventory(recipe: "dict | None" = None) -> "list[str]":
    """Return every kernel id but the cross build: today's, then each other guest's tree."""
    recipe = load_guest_recipe() if recipe is None else recipe
    trees = [tree_id(g, recipe) for g in guest_ids(recipe)]
    return [*TODAYS_KERNEL_IDS, *(t for t in trees if t not in TODAYS_KERNEL_IDS)]


def supported_trees() -> "list[str]":
    """Return every guest tree, published or not, in inventory order."""
    recipe = load_guest_recipe()
    trees = {tree_id(g, recipe) for g in guest_ids(recipe)}
    return [t for t in tree_inventory(recipe) if t in trees]


def provisionable_trees() -> "list[str]":
    """Return the trees of every published guest, variants included, in inventory order."""
    published = set(kmodcov_guests.provisionable_trees())
    return [t for t in supported_trees() if t in published]


def default_build_trees() -> "list[str]":
    """Return the compile-only guest-tree columns: published base guests (no variant), in
    inventory order, built in the recipe's own kernel column.

    A guest built in a column of its own (3.13 on) is left out on purpose: its kernel
    series already has a compile-only column of its own, and its guest cells build the
    same modules against the same tree.
    """
    recipe = load_guest_recipe()
    bases = set()
    for g in kmodcov_guests.published_guests():
        entry = kernel_entry(recipe, g)
        if "variant" not in entry and "build_column" not in entry:
            bases.add(tree_id(g, recipe))
    return [t for t in supported_trees() if t in bases]
