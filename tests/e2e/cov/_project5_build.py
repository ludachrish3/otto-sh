"""Shared support for project5's coverage e2es.

Two things both bed e2es need, and one the kmodcov build e2e needs:

- Build-and-freshness, PER FAMILY. ``otto test`` and its test classes never touch
  a product verb (``stage``/``install``/``uninstall``/``get_product_logs``
  are reachable only from the project-CLI actions, ``otto install`` and
  friends) — each test class installs only its OWN products, on the hosts it
  itself selects: ``TestKmodDemo`` in the two module guests, ``TestCovContainer`` on
  test3. So the kmod e2e needs only the kernel-module half built
  (``ensure_kmod_artifacts``, which runs ``tests/project5/kmod/build.sh`` —
  the kernel half alone, not the whole fixture's ``build.sh``), and the
  docker e2e needs only the container-image half
  (``ensure_image_artifacts``) — neither e2e's fallback build depends on
  the other family's toolchain (the docker e2e needs no kernel headers).
  What DOES cross families: ``--cov-clean`` and the post-run fetch run
  every INSTRUMENTED, MATCHED product's
  ``reset_coverage``/``prepare_coverage`` on every ``[coverage] hosts``
  host, regardless of which suite ran — harmless (a module that was never
  loaded writes nothing; a ``find`` under an absent ``cov_dir`` is just a
  warning) and needs no artifact on disk, which is why neither ensure
  function needs to know about the other's outputs. One staleness rule
  (:func:`_artifacts_are_stale`) serves both, so it stays a single copy;
  the kernel-module half adds a toolchain stamp (``STAMP``) on top, so
  artifacts built by one compiler are stale for a rebuild with another.
- Coverage-store lookups: :func:`_line_of`/:func:`_record`/:func:`_hits`
  read a captured line's hit count off a source file and a
  :class:`~otto.coverage.store.model.CoverageStore`, failing with a message
  that names the file/line rather than a bare ``KeyError``/``StopIteration``.
- The kernel-column table behind ``make kmodcov``'s build columns
  (:class:`KernelColumn`, :func:`kernel_columns`/:func:`kernel_column`), the
  container-or-host runner that builds and tests inside one
  (:func:`run_in_column`), and the ELF section helpers
  (:func:`elf_sections`, :func:`set_section_type`,
  :func:`constructor_section`, :func:`rename_constructor_section`) that find
  and rewrite a build's one constructor section — for the kmodcov build e2e
  (``test_kmodcov_kernel_builds.py``), not the two e2es named above.
"""

import dataclasses
import json
import os
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from otto.coverage.store.model import CoverageStore, FileRecord
from tests._ambient_env import ambient
from tests._fixtures.gitrepo import git_env
from tests._fixtures.kmodcov_guests import (
    guest_ids,
    load_guest_recipe,
    pinned_sha256,
    release_of,
)
from tests._fixtures.kmodcov_toolchain import (
    GuestToolchain,
    guest_toolchain,
    supported_trees,
    tree_inventory,
)
from tests._fixtures.labdata import tech1_document
from tests._fixtures.module_hosts import ModuleHosts, module_hosts
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.project_scaffold import make_project
from tests.e2e._otto_subprocess import PROJECT5
from tests.project5.pylib.project5_containers import BIND_SRC

BUILD = PROJECT5 / "build"
DEMO_SRC = PROJECT5 / "kmod" / "demo"
DEMO2_SRC = PROJECT5 / "kmod" / "demo2"
"""The second consumer, ``otto_kmod_demo2``: built beside the demo against the same library."""
KMODCOV = PROJECT5 / "third_party" / "otto_kmodcov"
"""The demo project's vendored copy, held ``current`` against ``otto.kmodcov`` by a guard — what a
user's project holds."""
DOCKER = PROJECT5 / "docker"
DOCKER_SRC = DOCKER / "src"
DOCKER_UNIT = DOCKER / "unit"
UNIT_BUILD = DOCKER / "build-unit"
UNIT_BINARY = UNIT_BUILD / "test_math_ops"
BIND_BINARY = DOCKER / "build-bind" / "product"
TARBALL = DOCKER / "otto-cov-demo.tar"
KMOD_BUILD = PROJECT5 / "kmod" / "build.sh"
STAMP = BUILD / "toolchain"
"""What built the kernel-module half last: ``<Toolchain.name> <kernel release> <architecture>``
(:func:`kmod_stamp`). A stamp without the release and the architecture is an old one and stale.

The library's ``.ko`` lands in one place (``build/lib``, where the fixture's
``settings.toml`` points) and the demo builds in place, so "built by which
compiler" cannot be read off a path — it is read off this file. Written by
``tests/project5/kmod/build.sh`` itself on a successful build, from
``OTTO_KMODCOV_TOOLCHAIN`` (``manual`` when unset, e.g. a hand-run build) — the
single writer, so a hand run is never mistaken for one of this helper's own
toolchains. A stamp naming another compiler makes the artifacts stale.
"""

# kbuild applies a stock kernel's compiler-specific flags to every external
# module, and a stock kernel's config was written for the compiler that built
# it. Two proven override sets (2026-09-18, 6.8.0-86-generic's headers,
# configured for gcc 13.3):
#
# - clang against a gcc-built kernel: tell kbuild the compiler is clang, and
#   replace the two gcc-only flags that clang rejects.
# - a gcc older than the kernel's: tell kbuild the real version (it gates flags
#   on CONFIG_GCC_VERSION) and turn off the options whose flags that gcc does
#   not have — a fact about the compiler, hence the floors below.
CLANG_ON_GCC_KERNEL = (
    "CONFIG_CC_IS_GCC= CONFIG_GCC_VERSION=0 CONFIG_CC_IS_CLANG=y CONFIG_CLANG_VERSION={version} "
    "CONFIG_CC_IMPLICIT_FALLTHROUGH=-Wimplicit-fallthrough "
    "CONFIG_UBSAN_BOUNDS_STRICT= CONFIG_UBSAN_ARRAY_BOUNDS=y"
)
GCC_OPTION_FLOORS = {
    "CONFIG_SHADOW_CALL_STACK": 12,  # -fsanitize=shadow-call-stack (arm64)
    "CONFIG_INIT_STACK_ALL_ZERO": 12,  # -ftrivial-auto-var-init=zero
    "CONFIG_ZERO_CALL_USED_REGS": 11,  # -fzero-call-used-regs=used-gpr
}


@dataclass
class Toolchain:
    """One compiler for the kernel-module half, as ``kmod/build.sh``'s environment takes it.

    No gcov is named anywhere: otto reads a Unix host's counters with the
    gcov the host record names only when it names one, and otherwise with
    the one the counters' own stamp names — ``gcov-N`` for a gcc,
    ``llvm-cov`` for clang, from PATH — so the bed stays unconfigured and the
    matrix's green is that discovery's proof. :func:`toolchain` still
    requires the tool up front, so a missing one fails naming its package.
    """

    name: str
    env: dict[str, str]
    compiler_version: str = ""
    """The compiler's own full version (``-dumpfullversion``; clang ``-dumpversion``).

    Provenance for the kmodcov matrix: the column is the NAME the lane selects
    by (``gcc-12``, ``clang``), and this is what that name resolved to on the
    machine that measured. Empty only on :data:`DEFAULT_TOOLCHAIN`, which is
    no matrix column.
    """
    kernel_release: str = ""
    """The kernel release the modules were built for (the module guests' kernel
    for a bed build; the cross tree's ``include/config/kernel.release``)."""
    image_sha256: str = ""
    """The guest kernel image that booted, once it was compared with the pin.

    Empty for a bed or build column, which boots no guest, and for a guest column
    until its guest is up: a test that fails before then ran on no verified image.
    """


DEFAULT_TOOLCHAIN = Toolchain("default", {})

TOOLCHAINS_KEY = pytest.StashKey["dict[str, Toolchain]"]()
"""``config.stash`` slot: profile id -> the :class:`Toolchain` a fixture built with.

Filled by the ``built_with`` fixture (bed columns) and ``kernel_build``
(every build column), read by the kmodcov observation hook
(``tests/e2e/cov/_kmodcov_observation.py``) — the hook has an item and its
callspec, which carry the NAME, and this is how the name reaches the
version and release the fixture already measured, without probing again.
"""


def note_toolchain(config: pytest.Config, tc: Toolchain) -> None:
    """Record *tc* under its name for the observation hook."""
    slot = config.stash.get(TOOLCHAINS_KEY, None)
    if slot is None:
        slot = {}
        config.stash[TOOLCHAINS_KEY] = slot
    slot[tc.name] = tc


def note_image(config: pytest.Config, name: str, sha256: str) -> None:
    """Say which guest kernel image the toolchain noted under *name* runs on now.

    For a fixture that boots the guest once per test: it passes ``""`` before each
    boot, so a boot that fails does not keep the digest of the one before it.
    """
    slot = config.stash[TOOLCHAINS_KEY]
    slot[name] = dataclasses.replace(slot[name], image_sha256=sha256)


def forget_toolchain(config: pytest.Config, name: str) -> None:
    """Drop what an earlier fixture recorded under *name*.

    Two modules measure one guest column. Each fixture calls this first, so a
    record's provenance is what its own fixture's build supplied: a setup that
    fails before its build is in hand records none, whichever module ran before.
    """
    config.stash.get(TOOLCHAINS_KEY, {}).pop(name, None)


LISTING_ENV = {"COLUMNS": "400"}
"""A console wide enough that a long otto line or table row is never wrapped or elided.

Under a pipe otto already renders 200 columns with literal ids (#785); this
pins a wider width so a long ``--list-products`` row or DEBUG record read
back by a test never depends on that default.
"""


def listed_products(stdout: str) -> dict[str, list[str]]:
    """Each product in an ``otto --lab <lab> --list-products`` table, mapped to its hosts.

    Only the lab's own table is read: the "not used in this lab:" lines that
    follow it name the entries no host gets, which are not the lab's products.
    Read *stdout* from a run with :data:`LISTING_ENV`.
    """
    table = stdout.split("not used in this lab:", 1)[0]
    products: dict[str, list[str]] = {}
    for line in table.splitlines():
        cells = [cell.strip() for cell in line.split("│")[1:-1]]
        if len(cells) != 9 or cells[0] in ("", "name"):
            continue
        assert not any(cell.endswith("…") for cell in cells), f"an elided cell: {line}"
        products[cells[0]] = cells[6].split(", ")
    return products


def module_kdir() -> Path:
    """The kernel tree the modules are built against: the module hosts' own (``module_hosts``)."""
    return module_hosts().build_tree


def kernel_config(kdir: Path) -> str:
    """The text of the kernel tree's ``.config``, or ``""`` when it has none."""
    config = kdir / ".config"
    return config.read_text() if config.is_file() else ""


def compiler_version_string(cc: str) -> str:
    """*cc*'s full dotted version, as the compiler prints it: ``12.3.0``, ``18.1.3``."""
    flag = "-dumpversion" if "clang" in cc else "-dumpfullversion"
    return subprocess.run([cc, flag], check=True, capture_output=True, text=True).stdout.strip()


def compiler_version_number(cc: str) -> int:
    """kbuild's numeric version for *cc*: 18.1.3 -> 180103, 9.5.0 -> 90500."""
    parts = [int(x) for x in compiler_version_string(cc).split(".")[:3]] + [0, 0]
    return parts[0] * 10000 + parts[1] * 100 + parts[2]


def _require(tool: str, hint: str) -> None:
    assert shutil.which(tool), f"{tool} is not on PATH; {hint}"


def toolchain(name: str, kdir: Path | None = None) -> Toolchain:
    """The :class:`Toolchain` for a compiler name against the kernel tree at *kdir*.

    *name* is ``"default"`` (kbuild's own compiler, nothing set), a gcc such
    as ``"gcc-12"`` (``CC``, plus the older-gcc overrides when the kernel was
    configured for a newer gcc) or ``"clang"`` (``LLVM=1``, plus the gcc-kernel
    overrides when the kernel was built by gcc). A compiler that is not
    installed fails here, naming it — nothing downstream may skip.
    """
    if name == "default":
        return DEFAULT_TOOLCHAIN
    kdir = kdir or module_kdir()
    config = kernel_config(kdir)
    if name == "clang":
        _require("clang", "install clang and lld, or drop clang from OTTO_KMODCOV_TOOLCHAINS")
        _require(
            "ld.lld",
            "install lld (LLVM=1 links with it), or drop clang from OTTO_KMODCOV_TOOLCHAINS",
        )
        _require("llvm-cov", "install llvm (llvm-cov) or drop clang from OTTO_KMODCOV_TOOLCHAINS")
        env = {"LLVM": "1"}
        if "CONFIG_CC_IS_GCC=y" in config:
            env["KMAKEFLAGS"] = CLANG_ON_GCC_KERNEL.format(version=compiler_version_number("clang"))
        return Toolchain(
            name,
            env,
            compiler_version=compiler_version_string("clang"),
            kernel_release=module_hosts().kernel_release,
        )
    _require(name, f"install it (apt install {name}) or drop it from OTTO_KMODCOV_TOOLCHAINS")
    gcov = name.replace("gcc", "gcov", 1)
    _require(
        gcov,
        f"install {name} (its package ships {gcov}) or drop it from OTTO_KMODCOV_TOOLCHAINS",
    )
    env = {"CC": name}
    actual = compiler_version_number(name)
    kernel = re.search(r"^CONFIG_GCC_VERSION=(\d+)$", config, re.MULTILINE)
    if kernel and actual // 10000 < int(kernel.group(1)) // 10000:
        off = [
            f"{option}="
            for option, floor in GCC_OPTION_FLOORS.items()
            if actual // 10000 < floor and f"{option}=y" in config
        ]
        env["KMAKEFLAGS"] = " ".join([f"CONFIG_GCC_VERSION={actual}", *off])
    return Toolchain(
        name,
        env,
        compiler_version=compiler_version_string(name),
        kernel_release=module_hosts().kernel_release,
    )


def foreign_toolchain(name: str, names: "list[str]") -> Toolchain:
    """The compiler whose demo *name*'s library must REFUSE, from the lane's own list.

    The control has to exercise the rule the docs state for this column
    (docs/cli/cov/instrumenting/kmodcov-reference.md, "Another kernel, ISA
    or compiler"): for a ``gcc-N`` column the same-major rule, so the foreign
    compiler is the nearest OTHER gcc major *names* holds; for the ``clang``
    column the family rule, so it is the system gcc. A gcc column in a list
    with no second gcc falls back to the family rule too (``clang``), and the
    ``default`` column takes ``clang`` as well. Every arm goes through
    :func:`toolchain`, so the foreign build gets the same treatment a column's
    own does — the unversioned name ``gcc`` included (its ``gcov`` is
    required, and an older system gcc gets the ``CONFIG_GCC_VERSION``
    compensation) — and a foreign compiler that is not installed fails there,
    naming it: the control never skips.
    """
    if name == "clang":
        return toolchain("gcc")
    if name.startswith("gcc-"):
        mine = int(name.split("-", 1)[1])
        others = [int(n.split("-", 1)[1]) for n in names if n.startswith("gcc-") and n != name]
        if others:
            return toolchain(f"gcc-{min(others, key=lambda major: (abs(major - mine), major))}")
    return toolchain("clang")


def build_foreign_demo(tc: Toolchain, root: Path) -> Path:
    """Build a COPY of the demo with *tc* against the library already in ``BUILD/lib``.

    The in-place fixture build belongs to the column under test and stays
    untouched; the copy is built the way the kernel builds build their own
    copy (``test_kmodcov_kernel_builds.py``). ``KBUILD_MODPOST_WARN=1``: a gcc demo
    against a clang library (or the reverse) references a runtime symbol the
    library does not export, and modpost would otherwise FAIL THE BUILD on it
    — the family rule has to be allowed to reach ``insmod``, where the
    documented refusal lives. Answers the built ``.ko``.
    """
    demo = root / "foreign_demo"
    ignore = shutil.ignore_patterns(
        "*.o",
        "*.ko",
        "*.mod*",
        "*.cmd",
        "*.gcno",
        "*.gcda",
        "Module.symvers",
        "modules.order",
        ".*",
    )
    shutil.copytree(DEMO_SRC, demo, ignore=ignore)
    env = {**os.environ, **tc.env}
    env["KMAKEFLAGS"] = f"{tc.env.get('KMAKEFLAGS', '')} KBUILD_MODPOST_WARN=1".strip()
    try:
        subprocess.run(
            ["make", "-C", str(demo), f"KDIR={module_kdir()}", f"KMODCOV={BUILD / 'lib'}"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        raise AssertionError(
            f"foreign demo build with {tc.name} failed (exit {exc.returncode}):\n"
            f"stdout:\n{exc.stdout}\nstderr:\n{exc.stderr}"
        ) from exc
    ko = demo / "otto_kmod_demo.ko"
    assert ko.is_file(), f"{tc.name} built no {ko}"
    return ko


KERNEL_PRODUCT = "otto_kmod_demo_kernel"
"""The demo built for the kernel's own gcov, declared only by :func:`kernel_overlay_project`."""
KERNEL_METHOD_HOSTS = "kg[0-9]+-[0-9]+-gcov-qemu"
"""The kernel-gcov twins' host ids: the only hosts the kernel product matches."""


def kernel_product_toml(demo: Path = DEMO_SRC) -> str:
    """The kernel product's ``[[products]]`` text, its paths resolved for *demo*.

    Not in project5's settings: ``gcov_path`` names the demo's directory as the
    kernel's gcov tree mirrors it (the build's absolute path under
    ``/sys/kernel/debug/gcov``), so it depends on where the checkout is, and the
    kind validates it when the product is built. The artifact is absolute for
    the same reason: a relative one would anchor to the overlay, not project5.
    """
    return f"""\
[project]
lab_patterns = [".*"]

[[products]]
name = "{KERNEL_PRODUCT}"
kind = "kmod"
artifact = "{demo / "otto_kmod_demo.ko"}"
module_name = "otto_kmod_demo"
coverage = "kernel"
gcov_path = "/sys/kernel/debug/gcov{demo}"
match = {{ id = "{KERNEL_METHOD_HOSTS}" }}
"""


def kernel_overlay_project(root: Path) -> Path:
    """A project under *root* declaring the kernel product, and nothing else."""
    return _overlay(root, "kernel_method_overlay", products=kernel_product_toml())


def _overlay(
    root: Path, name: str, *, lab_sources: list[Path] | None = None, products: str = ""
) -> Path:
    """The one overlay-project builder: *name* under *root*, layered over project5 by OTTOPATH.

    It declares one json ``[[lab.sources]]`` per *lab_sources* file and the
    ``[[products]]`` text *products*, and nothing else: no tests, so it can never
    shadow project5's own. A *products* text carries its own ``[project]
    lab_patterns``, which otto requires of every project that declares products.
    """
    sources = "".join(
        f'[[lab.sources]]\nbackend = "json"\npaths = ["{lab}"]\n' for lab in lab_sources or []
    )
    extra = "\n".join(part for part in (sources, products) if part)
    return make_project(
        root / name,
        name=name,
        known_hosts=root / "known_hosts",
        version="1.0.0",
        extra=extra,
    )


DOCKER3_LAB = "docker3"
"""The lab :func:`docker3_overlay_project` declares: test3 alone."""


def docker3_overlay_project(root: Path) -> Path:
    """A project under *root* declaring the lab ``docker3``, whose one host is test3.

    ``otto run install`` installs every project's products on every fleet host,
    and its CLI has no product filter, so a test3-only proof scopes it by
    configuration: ``otto --lab docker3`` (with ``OTTOPATH=<project5>:<this>``)
    reaches test3 alone. Membership is the element's own ``labs`` list, so the
    lab file redeclares test3's element under its own name (the host id comes
    from the element name) with ``docker3`` added to that list; the same-name
    element replaces project5's, and ``unix`` keeps its hosts.
    """
    fixture = tech1_document()
    (element,) = [e for e in fixture["elements"] if e["name"] == "test3"]
    element["labs"] = [*element["labs"], DOCKER3_LAB]
    root.mkdir(parents=True, exist_ok=True)
    lab = root / "docker3_lab.json"
    lab.write_text(
        json.dumps(
            {"labs": {DOCKER3_LAB: {"resources": ["test3"]}}, "elements": [element]}, indent=4
        )
        + "\n"
    )
    return _overlay(root, "docker3_overlay", lab_sources=[lab])


# The --volumes-from + cp proof: a stopped container whose binary sits on a
# bind mount, not in its image. Opt-in through OTTOPATH, so that no host-wide
# install, --cov-clean or fetch in any other lane ever sees it. The mount's
# source is the stop suites' BIND_SRC, which they populate on test3.
_BIND_PRODUCT = f"""\
[project]
lab_patterns = [".*"]

[[products]]
name = "cov_container_bind"
kind = "docker_image"
image = "otto-cov-demo:e2e"
pull = false
instrumented = false
cov_dir = "/var/cov/cov_container_bind"
run_args = "-v {BIND_SRC}:/opt:ro"
match = {{ id = "test3" }}
"""


def bind_overlay_project(root: Path) -> Path:
    """A project under *root* declaring ``cov_container_bind`` on test3, and nothing else.

    Its container runs ``/opt/product serve`` from ``build-bind/``, bind-mounted
    read-only at ``/opt`` (``project5_containers.BIND_SRC`` on test3), so its
    object list is readable only through that mount: a stopped one is the
    snapshot scan's ``--volumes-from`` proof.
    """
    return _overlay(root, "bind_overlay", products=_BIND_PRODUCT)


def kmod_stamp(tc: Toolchain, hosts: ModuleHosts) -> str:
    """What ``kmod/build.sh`` writes to :data:`STAMP` for a build by *tc* for *hosts*."""
    return f"{tc.name} {hosts.kernel_release} {hosts.arch}"


def module_vermagic_release(ko: Path) -> str:
    """The kernel release *ko*'s vermagic names, read from its ``.modinfo`` section.

    Read without root and without loading anything (and without ``modinfo``). ``""`` when *ko*
    is no ELF file, has no ``.modinfo`` or no vermagic: such a file is not one to reuse.
    """
    try:
        info = section_bytes(ko, ".modinfo")
    except (OSError, AssertionError, ValueError, IndexError, struct.error):
        return ""
    for entry in info.split(b"\0"):
        if entry.startswith(b"vermagic="):
            return entry[len(b"vermagic=") :].decode(errors="replace").split(" ")[0]
    return ""


def kmod_artifacts_are_stale(
    artifacts: list[Path], sources: list[Path], tc: Toolchain, hosts: ModuleHosts
) -> bool:
    """The file rule of :func:`_artifacts_are_stale`, plus: not built by *tc* for *hosts* is stale.

    The stamp must name the compiler, kernel release and architecture (:func:`kmod_stamp`), and
    every one of *artifacts* must carry the release in its own vermagic, so a swapped file is
    refused although the stamp is right.
    """
    if _artifacts_are_stale(artifacts, sources):
        return True
    if (STAMP.read_text().strip() if STAMP.is_file() else "") != kmod_stamp(tc, hosts):
        return True
    return any(module_vermagic_release(ko) != hosts.kernel_release for ko in artifacts)


def _readelf(ko: Path, *flags: str) -> str:
    return subprocess.run(
        ["readelf", *flags, str(ko)], check=True, capture_output=True, text=True
    ).stdout


def _symbol_at(ko: Path, section: str, value: int) -> str:
    """The name of the local FUNC symbol at *value* inside *section* of *ko*.

    GNU as on aarch64 (and lld for local symbols) relocates against the
    enclosing SECTION symbol plus an offset rather than the local symbol's
    own name, so ``readelf -r`` prints ``.text.startup + 58``; the symbol
    table still holds ``_sub_I_00100_0`` at that offset in that section.
    Matched by type ``FUNC`` only: aarch64 mapping symbols (``$x``, ``$d``,
    always ``NOTYPE``, size 0) are emitted at the same address and a LOWER
    symbol index than the function they precede, and would otherwise shadow
    it — every marker and every gcov constructor here is ``FUNC``.
    """
    index = None
    for line in _readelf(ko, "-SW").splitlines():
        m = re.match(r"\s*\[\s*(\d+)\]\s+(\S+)", line)
        if m and m.group(2) == section:
            index = m.group(1)
            break
    assert index is not None, f"{ko}: no section named {section}"
    for line in _readelf(ko, "-sW").splitlines():
        cols = line.split()
        # Num: Value Size Type Bind Vis Ndx Name
        if len(cols) >= 8 and cols[6] == index and cols[3] == "FUNC" and int(cols[1], 16) == value:
            return cols[7]
    raise AssertionError(f"{ko}: no symbol at {section}+{value:#x}")


def init_array_symbols(ko: Path) -> list[str]:
    """The symbols the ``.init_array`` relocations of *ko* point at, in section-offset order.

    What the consumer's link put between the sentinels: the begin marker,
    one gcov constructor per instrumented unit, the end marker — the order
    ``kmodcov_register()`` walks. A relocation against a section symbol
    (``.text.startup + 58``) is resolved through the symbol table. On i386
    the relocations are REL, not RELA: the addend is not in the relocation
    but in the four bytes it patches, read off the ``.init_array`` section.
    """
    out = _readelf(ko, "-rW")
    block = re.search(r"Relocation section '\.(rela?)\.init_array'.*?(?:\n\n|\Z)", out, re.DOTALL)
    assert block, f"{ko} has no .rela.init_array or .rel.init_array section:\n{out[:2000]}"
    implicit = section_bytes(ko, ".init_array") if block.group(1) == "rel" else None
    rows = []
    for line in block.group(0).splitlines()[2:]:
        cols = line.split()
        if len(cols) >= 5 and re.fullmatch(r"[0-9a-f]+", cols[0]):
            offset = int(cols[0], 16)
            if implicit is not None:
                addend = int.from_bytes(implicit[offset : offset + 4], "little")
            else:
                addend = int(cols[6], 16) if len(cols) >= 7 and cols[5] == "+" else 0
            rows.append((offset, cols[4], addend))
    return [
        _symbol_at(ko, sym, addend) if sym.startswith(".") else sym
        for _, sym, addend in sorted(rows)
    ]


# ---- the kernel set of `make kmodcov`'s build columns ---------------------------
#
# One KernelColumn per column: where its tree is and how its modules are
# built. Pure data, so a unit test can read it on a machine with neither
# docker nor a tree, and the provisioning script's `--list` is held to it.
# Every image column builds under `docker run` in a container of the
# kernel's OWN Ubuntu release with that release's gcc (a kernel tree is
# coupled to the compilers of its era); x86_64-cross alone is a host build,
# the 6.8 source tree with the VM's cross gcc 13, 6.8's own generation.

CROSS_KERNEL = "x86_64-cross"
_RECIPE = load_guest_recipe()
_TOOLCHAIN_OF_TREE: "dict[str, GuestToolchain]" = {
    tc.tree_id: tc for tc in (guest_toolchain(g, _RECIPE) for g in guest_ids(_RECIPE))
}
GUEST_TREES = {
    tree: (_TOOLCHAIN_OF_TREE[tree].guest, _TOOLCHAIN_OF_TREE[tree].isa)
    for tree in supported_trees()
}
"""The columns built against a guest's published build tree: id -> (guest, ISA).

Each tree is ``<guest>-buildtree.tar.xz`` of the release pinned in
``tests/_fixtures/kmodcov_guest_pins.json``, fetched and unpacked by the
provisioning script; each builds in its guest's build column image with the
recipe's compilers (``tests/_fixtures/kmodcov_toolchain.py``), the ones the guest
kernel itself was built with: gcc 4.7 in the 2.6.32 image for the 2.6 guests."""
KERNEL_IDS = [CROSS_KERNEL, *tree_inventory(_RECIPE)]
PROVISION = "scripts/provision_kmodcov_kernels.sh"
DEFAULT_KERNELS_DIR = Path("/home/vagrant/build/kmodcov-kernels")
"""``scripts/provision_kmodcov_kernels.sh``'s own default for ``OTTO_KMODCOV_KERNELS_DIR`` (and the
Makefile's ``KMODCOV_KERNELS_DIR ?=``). A column's printed ``provision`` remedy is prefixed with
``OTTO_KMODCOV_KERNELS_DIR=<dir>`` only when its *kernels_dir* differs from this, so the remedy
still works when `make kmodcov` was pointed somewhere else."""
GREP_SHIM_FILES = ("/usr/bin/grep", "/usr/lib/x86_64-linux-gnu/libpcre.so.3")
"""The grep shim's files, each mounted at this path: ``GREP_SHIM_FILES`` in
``scripts/provision_kmodcov_kernels.sh``, which a unit test holds equal."""
_COLUMN_IMAGE_PREFIX = "otto-kmodcov-kernel:"


def grep_shim_dir(kernels_dir: Path, image: str) -> Path | None:
    """Where the grep shim of the column image *image* lives; None for any other image.

    The shim is a workaround for an emulator crash, not part of a column: on a
    non-x86 machine, where an amd64 column runs under qemu-user, some images'
    own GNU grep dies on every call, and kbuild then skips genksyms without a
    word. Provisioning (``scripts/provision_kmodcov_kernels.sh``, ``GREP_SHIM_SOURCE``)
    probes grep in each column image and, only where it crashes, puts the
    5.4-amd64 column's grep and its library here. On an x86 machine the probe
    passes and the directory never exists.
    """
    if not image.startswith(_COLUMN_IMAGE_PREFIX):
        return None
    return kernels_dir / image.removeprefix(_COLUMN_IMAGE_PREFIX) / "grep-shim"


def grep_shim_mounts(shim: Path | None) -> list[str]:
    """``docker run`` options mounting each of :data:`GREP_SHIM_FILES` from *shim* read-only.

    Nothing when *shim* is None or does not exist: a column whose own grep
    runs keeps its image exactly as built. Anything there but a link is no shim
    and raises naming the remedy, and so does a shim whose files are not all
    regular (no directory, no link), non-empty and, for a program, executable:
    a grep that cannot start would make kbuild skip genksyms silently again.
    The same rule as the script's ``grep_shim_mounts``.
    """
    if shim is None or not (shim.exists() or shim.is_symlink()):
        return []
    remedy = f"`{PROVISION} --grep-shims {shim.parent.name}`"
    if not shim.is_symlink():
        raise RuntimeError(
            f"{shim}: not a grep shim (it is not a link); remove it by hand, then run {remedy}"
        )
    mounts: list[str] = []
    for path in GREP_SHIM_FILES:
        file = Path(f"{shim}{path}")
        bad = ""
        if file.is_symlink() or not file.is_file():
            bad = "is missing or not a regular file"
        elif file.stat().st_size == 0:
            bad = "is empty"
        elif "/bin/" in path and not os.access(file, os.X_OK):
            bad = "is not executable"
        if bad:
            raise RuntimeError(f"{shim}: incomplete grep shim ({path} {bad}); run {remedy}")
        mounts += ["-v", f"{file}:{path}:ro"]
    return mounts


ISA_MACHINE = {
    "x86_64": "Advanced Micro Devices X86-64",
    "i386": "Intel 80386",
    "arm64": "AArch64",
}
"""What ``readelf -h`` prints as Machine, per ISA."""
ISA_OBJCOPY = {
    "x86_64": "x86_64-linux-gnu-objcopy",
    "i386": "x86_64-linux-gnu-objcopy",
    "arm64": "objcopy",
}
"""The objcopy that reads each ISA's objects on the dev VM (the native one reads arm64 only;
the x86_64 one reads elf32-i386 too)."""


def isa_nm(isa: str) -> str:
    """The nm that reads *isa*'s objects on the dev VM: the binutils of :data:`ISA_OBJCOPY`."""
    return ISA_OBJCOPY[isa].replace("objcopy", "nm")


CTORS_SECTION = ".ctors.65435"
"""The section Ubuntu's x86_64-linux-gnu-gcc-9 emits its gcov constructor into
(measured 2026-09-28)."""
SHT_PROGBITS = 1
SHT_INIT_ARRAY = 14
GCOV_CONSTRUCTOR = re.compile(
    r"^(?:_sub_I_00100_0|_GLOBAL__sub_I_65535_0_\w+(?:\.c)?|__llvm_gcov_init)$"
)
"""A gcov constructor's symbol: gcc 9 and newer, gcc 4.7 to 5 (suffixed by the
unit's first public symbol, function or variable, or the file name when it
defines none — gcc 4.7/4.8/5 keep that file name's ``.c``, so the trailing
``.c`` in the pattern above is optional, not guaranteed; measured 2026-09-29,
gcc 4.8/5.4 on ``demo_main.c``, every top-level function of which is
``static``), clang."""
_HEADERS_ABI = {
    "3.13": "3.13.0-170",
    "4.4": "4.4.0-210",
    "5.4": "5.4.0-218",
    "5.15": "5.15.0-198",
    "6.17": "6.17.0-41",
}


@dataclass(frozen=True)
class KernelColumn:
    """One kernel of the build columns, as the lane builds against it."""

    id: str
    isa: str
    tree: Path
    """KDIR: a prepared source tree or a headers package's -generic directory."""
    stamp: Path | None
    """The provisioning script's finished-tree stamp for :attr:`tree`; None for the cross column."""
    cc: str | None
    """CC on kbuild's command line; None for kbuild's own default."""
    image: str | None
    """The docker image the column builds in; None for a host build."""
    platform: str | None
    """``docker run --platform``; None for a host build."""
    env: dict[str, str]
    """Environment kbuild reads itself (ARCH, CROSS_COMPILE)."""
    kmakeflags: str
    """Extra make arguments, before KBUILD_MODPOST_WARN=1 is appended for a source tree."""
    modpost_may_warn: bool
    """True for a modules_prepare tree, which has no Module.symvers."""
    provision: str
    """The command that provisions the column, named when it is absent."""
    arch: str | None = None
    """kbuild's ARCH, passed in the environment; None leaves it to :attr:`env` or kbuild."""
    external_symbols: str = "extra"
    """How this tree's kbuild learns another external module's exports: ``extra``
    (``KBUILD_EXTRA_SYMBOLS``, 2.6.26 on), ``copy`` (only that module's
    ``Module.symvers`` copied into the consumer's directory, 2.6.18 to 2.6.25) or
    ``none`` (2.6.16: modpost reads the kernel's ``Module.symvers`` alone)."""
    grep_shim: Path | None = None
    """The column's grep shim directory (:func:`grep_shim_dir`), mounted when it exists;
    None for a host build."""


def kernel_columns(kernels_dir: Path, cross_kdir: Path) -> list[KernelColumn]:
    """The whole set, in Makefile order.

    Rooted at *kernels_dir*; the cross tree is at *cross_kdir*.
    """
    provision_prefix = (
        "" if kernels_dir == DEFAULT_KERNELS_DIR else f"OTTO_KMODCOV_KERNELS_DIR={kernels_dir} "
    )
    cross = KernelColumn(
        id=CROSS_KERNEL,
        isa="x86_64",
        tree=cross_kdir,
        stamp=None,
        cc=None,
        image=None,
        platform=None,
        env={"ARCH": "x86_64", "CROSS_COMPILE": "x86_64-linux-gnu-"},
        kmakeflags="",
        modpost_may_warn=True,
        provision=(
            f"make -C {cross_kdir} ARCH=x86_64 CROSS_COMPILE=x86_64-linux-gnu- "
            "defconfig modules_prepare"
        ),
    )
    oldest_tree = kernels_dir / "2.6.32" / "src" / "linux-2.6.32.71"
    oldest = KernelColumn(
        id="2.6.32",
        isa="x86_64",
        tree=oldest_tree,
        stamp=kernels_dir / "2.6.32" / f".prepared-{oldest_tree.name}",
        cc="gcc-4.7",
        image="otto-kmodcov-kernel:2.6.32",
        platform="linux/amd64",
        env={},
        kmakeflags="HOSTCC=gcc-4.7",
        modpost_may_warn=True,
        provision=f"{provision_prefix}{PROVISION} 2.6.32",
    )
    headers = []
    for kernel_id, abi in _HEADERS_ABI.items():
        tree = kernels_dir / kernel_id / "root" / "usr" / "src" / f"linux-headers-{abi}-generic"
        headers.append(
            KernelColumn(
                id=kernel_id,
                isa="arm64",
                tree=tree,
                stamp=kernels_dir / kernel_id / f".prepared-{tree.name}",
                cc=None,
                image=f"otto-kmodcov-kernel:{kernel_id}",
                platform="linux/arm64",
                env={},
                kmakeflags="",
                modpost_may_warn=False,
                provision=f"{provision_prefix}{PROVISION} {kernel_id}",
            )
        )
    guests = {}
    for kernel_id, (gid, isa) in GUEST_TREES.items():
        tc = _TOOLCHAIN_OF_TREE[kernel_id]
        tree = kernels_dir / kernel_id / f"{gid}-buildtree"
        guests[kernel_id] = KernelColumn(
            id=kernel_id,
            isa=isa,
            tree=tree,
            stamp=kernels_dir / kernel_id / f".prepared-{tree.name}",
            # The recipe's CC. 2.6.16's arch/i386/Makefile adds -m32 to CC itself, which a
            # command-line CC overrides, so the 2.6 i386 guests' CC carries the flag.
            cc=tc.cc,
            image=tc.image,
            platform="linux/amd64",
            env={},
            kmakeflags=f"HOSTCC={tc.hostcc}",
            modpost_may_warn=False,
            provision=f"{provision_prefix}{PROVISION} {kernel_id}",
            arch=isa,
            external_symbols={"2.6.16": "none", "2.6.25": "copy"}.get(
                kernel_id.split("-")[0], "extra"
            ),
        )
    by_id = {
        c.id: dataclasses.replace(c, grep_shim=grep_shim_dir(kernels_dir, c.image))
        if c.image
        else c
        for c in [cross, oldest, *headers, *guests.values()]
    }
    return [by_id[kernel_id] for kernel_id in KERNEL_IDS]


def kernel_column(kernel_id: str, *, kernels_dir: Path, cross_kdir: Path) -> KernelColumn:
    """The column named *kernel_id*, or a ValueError naming the set."""
    for column in kernel_columns(kernels_dir, cross_kdir):
        if column.id == kernel_id:
            return column
    raise ValueError(f"{kernel_id!r} is not a kernel column; the set is {', '.join(KERNEL_IDS)}")


def column_env(column: KernelColumn) -> dict[str, str]:
    """What ``build.sh`` and the demo's Makefile take for *column*.

    The mapping merges ``column.env`` — the column's own kbuild variables,
    ``ARCH`` and ``CROSS_COMPILE`` on the cross column — with ``KDIR``
    always, ``CC`` when the column names a compiler, and ``KMAKEFLAGS`` when
    the column carries kmakeflags or needs the modpost-warn override.
    """
    env = {"KDIR": str(column.tree), **column.env}
    if column.arch:
        env["ARCH"] = column.arch
    if column.cc:
        env["CC"] = column.cc
    flags = [
        f
        for f in (column.kmakeflags, "KBUILD_MODPOST_WARN=1" if column.modpost_may_warn else "")
        if f
    ]
    if flags:
        env["KMAKEFLAGS"] = " ".join(flags)
    return env


def column_prerequisite_error(
    column: KernelColumn,
    *,
    tree_prepared: bool,
    image_present: bool,
    docker_present: bool,
    compiler_present: bool,
    objcopy_present: bool,
) -> str | None:
    """Why *column* cannot build yet, naming what provisions it — or None. Nothing skips."""
    objcopy_error = (
        f"{column.id}: {ISA_OBJCOPY['x86_64']} is not on PATH; install "
        "binutils-x86-64-linux-gnu, the ctors row's objcopy"
    )
    if column.image is None:
        if not compiler_present:
            return (
                f"{column.id}: {column.env.get('CROSS_COMPILE', '')}gcc is not on PATH; install "
                "gcc-x86-64-linux-gnu, the cross compiler this column builds with"
            )
        if column.isa != "arm64" and not objcopy_present:
            return objcopy_error
        if not tree_prepared:
            return (
                f"{column.id}: no prepared kernel tree at {column.tree}; run `{column.provision}`"
            )
        return None
    if not docker_present:
        return (
            f"{column.id}: docker is not on PATH (apt install docker.io); "
            f"the column builds in {column.image}"
        )
    if column.isa != "arm64" and not objcopy_present:
        return objcopy_error
    if not tree_prepared:
        return f"{column.id}: no prepared kernel tree at {column.tree}; run `{column.provision}`"
    if not image_present:
        return f"{column.id}: no docker image {column.image}; run `{column.provision}`"
    return None


def tree_prepared(column: KernelColumn) -> bool:
    """Whether *column*'s tree is one a build can trust.

    A provisioned column's tree counts only with its non-empty stamp, which the
    provisioning script writes last; every column also needs the two files a
    module build reads first, ``include/config/kernel.release`` and
    ``scripts/mod/modpost``.

    A guest's tree that has all of that but is not the one this checkout pins is an
    AssertionError, not a False: a module built against it could load into the
    guest without complaint, since the debug kernels have no symbol versions.
    """
    if column.stamp is not None and not (
        column.stamp.is_file() and column.stamp.stat().st_size > 0
    ):
        return False
    if (
        _release_file(column.tree) is None
        or not (column.tree / "scripts" / "mod" / "modpost").is_file()
    ):
        return False
    if column.id in GUEST_TREES:
        _refuse_an_unpinned_guest_tree(column)
    return True


def staging_on() -> bool:
    """Whether this run stages guest trees (``OTTO_KMODCOV_STAGE_TREES=1``)."""
    return ambient("OTTO_KMODCOV_STAGE_TREES", "") == "1"


def _refuse_an_unpinned_guest_tree(column: KernelColumn) -> None:
    """Refuse a guest *column*'s tree unless its stamp is its guest's release and pinned archive.

    Its release file must name that release too, and a guest with no pin yet has no tree
    that could be checked.
    """
    assert column.stamp is not None
    guest = GUEST_TREES[column.id][0]
    try:
        pin = pinned_sha256(f"{guest}-buildtree.tar.xz")
    except KeyError as exc:
        raise AssertionError(
            f"{column.id}: no pin yet for {guest}: its tree cannot be checked ({exc.args[0]})"
        ) from exc
    release = release_of(guest)
    pinned = f"{release} guest {pin}"
    found = column.stamp.read_text().strip()
    clear = f"{column.provision.removesuffix(column.id)}--clear-trees {column.id}"
    or_clear = f", or `{clear}` for the lane to stage it" if staging_on() else ""
    assert found == pinned, (
        f"{column.id}: {column.tree} is not the build tree this checkout pins for {guest}: "
        f"its stamp is {found!r}, the pin is {pinned!r}; run `{column.provision}`{or_clear}"
    )
    built = kernel_release(column.tree)
    assert built == release, (
        f"{column.id}: {column.tree} is not the build tree this checkout pins for {guest}: "
        f"its release file names {built!r}, the guest is {release!r}; "
        f"run `{column.provision}`{or_clear}"
    )


def _release_file(tree: Path) -> Path | None:
    for candidate in (tree / "include" / "config" / "kernel.release", tree / ".kernelrelease"):
        if candidate.is_file():
            return candidate
    return None


def kernel_release(tree: Path) -> str:
    """The release *tree* builds modules for, as kbuild bakes it into vermagic.

    ``include/config/kernel.release`` from 2.6.18 on; 2.6.16's kbuild writes
    ``.kernelrelease`` at the top of the tree instead.
    """
    found = _release_file(tree)
    assert found is not None, f"{tree}: no kernel release file (include/config/kernel.release)"
    return found.read_text().strip()


def run_in_column(
    column: KernelColumn,
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    mounts: list[Path],
) -> subprocess.CompletedProcess[str]:
    """Run *argv* the way *column* builds: on the host, or under ``docker run`` in its image.

    Inside the image every mount sits at its own host path and the repository
    is mounted read-only at its host path too, so every path a diagnostic or
    a ``.gcno`` names is the same inside and out. The container runs as the
    calling user, so what it writes is the user's. Raises
    :class:`subprocess.CalledProcessError` with both streams captured.
    """
    if column.image is None:
        return subprocess.run(
            argv, cwd=cwd, env={**os.environ, **env}, check=True, capture_output=True, text=True
        )
    cmd = column_docker_argv(column, argv, cwd=cwd, env=env, mounts=mounts)
    return subprocess.run(cmd, check=True, capture_output=True, text=True)


def column_docker_argv(
    column: KernelColumn,
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    mounts: list[Path],
) -> list[str]:
    """The ``docker run`` command that runs *argv* in *column*'s image (see :func:`run_in_column`).

    The image is never pulled: provisioning makes it on this machine, before anything builds in
    it. The column's grep shim, when provisioning installed one, is mounted over the
    image's own grep: a workaround for an emulator crash on a non-x86 machine
    (:func:`grep_shim_dir`), absent everywhere else.
    """
    assert column.image is not None
    assert column.platform is not None
    cmd = [
        "docker",
        "run",
        "--rm",
        "--pull",
        "never",
        "--platform",
        column.platform,
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{CHECKOUT_ROOT}:{CHECKOUT_ROOT}:ro",
        *grep_shim_mounts(column.grep_shim),
        "-w",
        str(cwd),
    ]
    for mount in mounts:
        cmd += ["-v", f"{mount}:{mount}"]
    for key, value in env.items():
        cmd += ["-e", f"{key}={value}"]
    cmd += [column.image, *argv]
    return cmd


def tree_mount(column: KernelColumn) -> Path:
    """What to bind-mount for *column*'s tree: its PARENT, not the leaf itself.

    An Ubuntu ``linux-headers-<abi>-generic`` package is a thin arch/config
    overlay whose ``scripts/``, ``fs/``, ``mm/`` and most of the rest are
    relative symlinks into a sibling ``linux-headers-<abi>`` directory one or
    more levels up (measured 2026-09-29: 455 of them for 6.17, none escaping
    their shared ``usr/src``); mounting only the ``-generic`` leaf leaves
    those targets outside the container and kbuild fails on the first one it
    reads (``scripts/Kbuild.include``). The cross and 2.6.32 source trees
    have no such sibling, so mounting their parent is simply a harmless wider
    mount.
    """
    return column.tree.parent


_BANNER_VERSION = re.compile(r"\)\s+(\d+\.\d+(?:\.\d+)?)")


def compiler_version_from_banner(first_line: str) -> str:
    """The compiler's dotted version in *first_line* of a ``<cc> --version`` banner.

    The first dotted number after the closing parenthesis: Ubuntu's gcc
    packages close the parenthesised distro string with the compiler's own
    version and, on some releases, a build DATE straight after it with no
    separating punctuation (``... 5.4.0-6ubuntu1~16.04.12) 5.4.0 20160609``,
    Ubuntu 16.04's gcc) — the date is not the version, and being all-digits
    it would otherwise win a naive "last token of the line" read.
    """
    m = _BANNER_VERSION.search(first_line)
    assert m, f"no version found in compiler banner: {first_line!r}"
    return m.group(1)


def column_compiler_version(column: KernelColumn) -> str:
    """The full version of the compiler *column* builds with: ``4.7.3``, ``13.3.0``.

    A host column asks ``-dumpfullversion``; an image column parses
    :func:`compiler_version_from_banner` off the first line of ``<cc>
    --version`` inside the image, because gcc 4.x has no ``-dumpfullversion``
    and its ``-dumpversion`` says ``4.8``.
    """
    cc = column.cc or f"{column.env.get('CROSS_COMPILE', '')}gcc"
    if column.image is None:
        return compiler_version_string(cc)
    # A CC that carries flags ("gcc-4.7 -m32") is a command, asked word by word.
    out = run_in_column(column, [*cc.split(), "--version"], cwd=Path("/"), env={}, mounts=[]).stdout
    return compiler_version_from_banner(out.splitlines()[0])


CLANG_VERSION = re.compile(r"clang version (\d+\.\d+\.\d+)")
"""How clang names itself, in its ``--version`` banner and in what it builds."""


@dataclass(frozen=True)
class ModuleCompiler:
    """The compiler a built module says it was built with."""

    family: str
    """``gcc`` or ``clang``."""
    version: str

    def __str__(self) -> str:
        return f"{self.family} {self.version}"


def module_compiler(*modules: Path) -> ModuleCompiler:
    """Return the one compiler that built *modules*, read from their ``.comment`` sections.

    Every object a compiler writes names it there, and the linker keeps each object's line. A
    module that names none, or two compilers among the modules' objects, is an error.
    """
    found: "set[ModuleCompiler]" = set()
    for ko in modules:
        comment = _readelf(ko, "-p", ".comment")
        named = {ModuleCompiler("clang", v) for v in CLANG_VERSION.findall(comment)}
        named |= {
            ModuleCompiler("gcc", compiler_version_from_banner(line))
            for line in comment.splitlines()
            if "GCC: (" in line
        }
        assert named, f"{ko} names no compiler: {comment!r}"
        found |= named
    assert len(found) == 1, (
        f"{', '.join(ko.name for ko in modules)} were built by more than one compiler: "
        + ", ".join(sorted(map(str, found)))
    )
    return found.pop()


_WARNING_LINE = re.compile(r"^(?P<path>[^:\s]+):\d+(?::\d+)?: warning:")
"""A ``warning:`` with no ``file:line`` prefix (a linker warning, or one about the command line
itself) is not attributed to any file, matching the spec's rule that a column fails only on a
warning whose file lies under the library's build directory."""


def warnings_under(output: str, directory: Path) -> list[str]:
    """The ``warning:`` lines of *output* whose file lies under *directory*.

    An absolute path counts by prefix; a relative one only when the file
    exists under *directory* (kbuild prints in-tree header paths relative to
    the kernel tree, and those are not the library's).
    """
    root = directory.resolve()
    hits = []
    for line in output.splitlines():
        m = _WARNING_LINE.match(line)
        if not m:
            continue
        path = Path(m.group("path"))
        if not path.is_absolute():
            path = directory / path
            if not path.exists():
                continue
        if path.resolve().is_relative_to(root):
            hits.append(line)
    return hits


def assert_bracketed(syms: list[str], units: int) -> None:
    """*syms* is the begin marker, one gcov constructor per unit, the end marker."""
    assert syms, syms
    assert syms[0] == "__kmodcov_begin_marker", syms
    assert syms[-1] == "__kmodcov_end_marker", syms
    inner = syms[1:-1]
    assert len(inner) == units, syms
    assert all(GCOV_CONSTRUCTOR.match(s) for s in inner), syms


@dataclass(frozen=True)
class ElfSection:
    index: int
    name: str
    sh_type: int


def _elf_header_table(data: bytes | bytearray) -> tuple[str, str, int, int, int, int]:
    """``(endian, header format, shoff, shentsize, shnum, shstrndx)`` of an ELF32 or ELF64 file.

    The header format unpacks one section header, sh_offset at index 4 either way.
    """
    assert data[:4] == b"\x7fELF", "not an ELF file"
    assert data[4] in (1, 2), "neither ELF32 nor ELF64"
    endian = "<" if data[5] == 1 else ">"
    if data[4] == 2:
        (shoff,) = struct.unpack_from(endian + "Q", data, 0x28)
        shentsize, shnum, shstrndx = struct.unpack_from(endian + "HHH", data, 0x3A)
        return endian, "IIQQQQIIQQ", shoff, shentsize, shnum, shstrndx
    (shoff,) = struct.unpack_from(endian + "I", data, 0x20)
    shentsize, shnum, shstrndx = struct.unpack_from(endian + "HHH", data, 0x2E)
    return endian, "IIIIIIIIII", shoff, shentsize, shnum, shstrndx


def _elf_headers(data: bytes | bytearray) -> list[tuple[int, ...]]:
    endian, fmt, shoff, shentsize, shnum, _ = _elf_header_table(data)
    return [struct.unpack_from(endian + fmt, data, shoff + i * shentsize) for i in range(shnum)]


def elf_sections(path: Path) -> list[ElfSection]:
    """Every section header's name and type, in index order, without readelf."""
    data = path.read_bytes()
    headers = _elf_headers(data)
    strtab = headers[_elf_header_table(data)[5]][4]
    out = []
    for i, header in enumerate(headers):
        name_off, sh_type = header[0], header[1]
        end = data.index(b"\0", strtab + name_off)
        out.append(ElfSection(i, data[strtab + name_off : end].decode(), sh_type))
    return out


def section_bytes(path: Path, section: str) -> bytes:
    """The contents of the one section named *section* in *path*."""
    data = path.read_bytes()
    headers = _elf_headers(data)
    matches = [s for s in elf_sections(path) if s.name == section]
    assert len(matches) == 1, f"{path}: {len(matches)} sections named {section}"
    header = headers[matches[0].index]
    return data[header[4] : header[4] + header[5]]


def set_section_type(path: Path, section: str, sh_type: int) -> None:
    """Overwrite one section header's ``sh_type`` in place (four bytes at a known offset)."""
    data = bytearray(path.read_bytes())
    endian, _, shoff, shentsize, _, _ = _elf_header_table(data)
    matches = [s for s in elf_sections(path) if s.name == section]
    assert len(matches) == 1, (
        f"{path}: no section named {section}" if not matches else f"{path}: two {section}"
    )
    struct.pack_into(endian + "I", data, shoff + matches[0].index * shentsize + 4, sh_type)
    path.write_bytes(bytes(data))


def constructor_section(obj: Path) -> str:
    """The one ``.init_array`` or ``.init_array.NNNNN`` section of *obj* (its constructor)."""
    names = [s.name for s in elf_sections(obj) if re.fullmatch(r"\.init_array(\.\d+)?", s.name)]
    assert names, f"{obj}: no .init_array section"
    assert len(names) == 1, f"{obj}: two constructor sections {names}"
    return names[0]


def rename_constructor_section(obj: Path, isa: str) -> None:
    """Turn *obj*'s constructor section into the PROGBITS ``.ctors.65435``.

    That is what a `.ctors` toolchain emits natively. The ISA's objcopy
    renames it (and its relocation section with it); the type is then set
    by hand, because binutils 2.42 has no ``--set-section-type`` and a
    renamed section keeps ``SHT_INIT_ARRAY``. An *obj* that already carries
    a ``.ctors``-named section (already renamed) fails naming that section,
    rather than the unrelated "no .init_array section".
    """
    ctors = [s.name for s in elf_sections(obj) if re.fullmatch(r"\.ctors(\.\d+)?", s.name)]
    assert not ctors, f"{obj}: already has {ctors[0]}"
    old = constructor_section(obj)
    subprocess.run(
        [ISA_OBJCOPY[isa], "--rename-section", f"{old}={CTORS_SECTION}", str(obj)],
        check=True,
        capture_output=True,
        text=True,
    )
    set_section_type(obj, CTORS_SECTION, SHT_PROGBITS)


def snapshot_tree(directory: Path) -> list[tuple[str, int, int]]:
    """Every file under *directory* (recursively, dotfiles included), sorted.

    Each entry is ``(relative path, size, st_mtime_ns)``. Comparable across
    two points in time to prove a tree OUTSIDE the current build was left
    untouched: a file that changed size or mtime, or one that appeared or
    disappeared, moves this list.
    """
    return sorted(
        (str(p.relative_to(directory)), p.stat().st_size, p.stat().st_mtime_ns)
        for p in directory.rglob("*")
        if p.is_file()
    )


def _line_of(path: Path, needle: str) -> int:
    """1-based line number of the first source line containing *needle*."""
    for i, line in enumerate(path.read_text().splitlines(), start=1):
        if needle in line:
            return i
    raise AssertionError(f"{needle!r} not found in {path}")


def _record(store: CoverageStore, name: str) -> FileRecord:
    """The store's :class:`FileRecord` whose path ends with *name*, or a named failure."""
    for fr in store.files():
        if str(fr.path).endswith(name):
            return fr
    have = [str(f.path) for f in store.files()]
    raise AssertionError(f"no FileRecord ending with {name!r}; have {have}")


def _hits(rec: FileRecord, lineno: int, tier: str = "system") -> int:
    """*lineno*'s *tier* hit count, or a named failure when it carries no ``DA:`` record."""
    assert lineno in rec.lines, f"{rec.path}:{lineno} carries no coverage data"
    return rec.lines[lineno].hits.for_tier(tier)


def _demo_and_kmodcov_sources() -> list[Path]:
    """What the kernel-module rebuild depends on: both consumers' own files and otto_kmodcov's."""
    return [
        # Kbuild writes the generated <module>.mod.c beside the sources AFTER the
        # library .ko; counting it would make every build look stale.
        *(
            p
            for src in (DEMO_SRC, DEMO2_SRC)
            for p in (
                *src.glob("*.c"),
                *src.glob("fault_injection/*.c"),
                *src.glob("*.h"),
                src / "Kbuild",
                src / "Makefile",
            )
            if not p.name.endswith(".mod.c")
        ),
        KMOD_BUILD,
        *(p for p in KMODCOV.rglob("*") if p.is_file()),
    ]


def _image_sources() -> list[Path]:
    """Everything the container-image rebuild depends on."""
    return [
        *DOCKER_SRC.glob("*.c"),
        *DOCKER_SRC.glob("*.h"),
        *DOCKER_UNIT.glob("*.c"),
        DOCKER / "Dockerfile",
        DOCKER / "build.sh",
    ]


def _artifacts_are_stale(artifacts: list[Path], sources: list[Path]) -> bool:
    """True when any of *artifacts* is missing, or older than any source it was built from.

    One rule for both artifact sets: a list of two ``.ko``\\ s (the kmod half)
    or a single-element list holding the tarball (the image half) — either
    way "missing" or "older than the newest source" means stale. *sources*
    must be non-empty — a caller whose glob silently returned nothing (a
    moved source directory) must not read that as "nothing to compare
    against, so never stale".
    """
    assert sources, "no sources to check staleness against — a source list moved or emptied?"
    if any(not a.is_file() for a in artifacts):
        return True
    newest_source = max(p.stat().st_mtime for p in sources if p.is_file())
    oldest_artifact = min(a.stat().st_mtime for a in artifacts)
    return oldest_artifact < newest_source


def _assert_committed(paths: list[Path], tmp_path_factory) -> None:
    """Fail loudly when any of *paths* carries an uncommitted OR untracked change.

    A capture anchors every measured file to a committed git blob at HEAD,
    while each e2e's own ``_line_of`` helper reads the worktree — an
    uncommitted file makes the two disagree on line numbers silently, and a
    brand-new, never-``git add``-ed file has no blob at HEAD at all, so it
    drops out of the capture entirely. ``git status --porcelain
    --untracked-files=all``, not ``git diff``: a diff against HEAD is silent
    about a file git has never seen — exactly the trap this guard exists to
    catch.
    """
    committed = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", *(str(p) for p in paths)],
        cwd=PROJECT5,
        env=git_env(tmp_path_factory.mktemp("githome")),
        check=False,
        capture_output=True,
        text=True,
    )
    assert committed.returncode == 0, f"git status failed: {committed.stderr}"
    assert not committed.stdout.strip(), (
        f"{', '.join(str(p) for p in paths)} have uncommitted or untracked changes: a capture "
        "anchors every measured file to a committed git blob at HEAD, while each e2e's "
        "_line_of() helper reads the worktree — such a file makes the two disagree on line "
        "numbers silently, or (if untracked) drops out of the capture entirely. Commit or "
        f"revert before running these e2es:\n{committed.stdout}"
    )


def ensure_kmod_artifacts(tmp_path_factory, tc: Toolchain = DEFAULT_TOOLCHAIN) -> None:
    """Build the kernel-module half (the library and both consumers' .ko's) with *tc* when
    missing, stale, or built by another compiler.

    Runs ``tests/project5/kmod/build.sh`` — only the kernel half; the
    container-image half has its own script and its own ensure function —
    with *tc*'s environment, plus ``OTTO_KMODCOV_TOOLCHAIN=tc.name``, on top of
    the process's; the script itself is the stamp's single writer. The kernel release and
    build tree come from the module hosts' definition (:func:`module_hosts`), not from this machine.
    It first clears any stranded unit counters (:func:`clear_unit_counters`).
    """
    clear_unit_counters()
    _assert_committed([DEMO_SRC, DEMO2_SRC], tmp_path_factory)
    lib_ko = BUILD / "lib" / "otto_kmodcov.ko"
    demo_ko = DEMO_SRC / "otto_kmod_demo.ko"
    demo2_ko = DEMO2_SRC / "otto_kmod_demo2.ko"
    hosts = module_hosts()
    if kmod_artifacts_are_stale(
        [lib_ko, demo_ko, demo2_ko], _demo_and_kmodcov_sources(), tc, hosts
    ):
        try:
            subprocess.run(
                [str(KMOD_BUILD), hosts.kernel_release],
                env={
                    **os.environ,
                    **tc.env,
                    "KDIR": str(hosts.build_tree),
                    "OTTO_KMODCOV_ARCH": hosts.arch,
                    "OTTO_KMODCOV_TOOLCHAIN": tc.name,
                },
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as exc:
            raise AssertionError(
                f"{KMOD_BUILD} failed with {tc.name} (exit {exc.returncode}):\n"
                f"stdout:\n{exc.stdout}\nstderr:\n{exc.stderr}"
            ) from exc


def ensure_image_artifacts(tmp_path_factory) -> None:
    """Build the container-image half (the tarball, the bind build and the unit test) when
    missing or stale.

    Runs ``docker/build.sh`` directly, not ``tests/project5/build.sh`` — the
    image half stands alone and needs no kernel headers, so the e2e that
    only exercises it must not inherit the kmod half's prerequisites.
    It first clears any stranded unit counters (:func:`clear_unit_counters`).
    """
    clear_unit_counters()
    _assert_committed(
        [DOCKER_SRC, DOCKER_UNIT, DOCKER / "Dockerfile", DOCKER / "build.sh"], tmp_path_factory
    )
    if _artifacts_are_stale([TARBALL, BIND_BINARY, UNIT_BINARY], _image_sources()):
        try:
            subprocess.run([str(DOCKER / "build.sh")], check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as exc:
            raise AssertionError(
                f"{DOCKER / 'build.sh'} failed (exit {exc.returncode}):\n"
                f"stdout:\n{exc.stdout}\nstderr:\n{exc.stderr}"
            ) from exc


def clear_unit_counters() -> None:
    """Remove the unit test's ``.gcda`` files, so the next run counts from zero.

    Both ensures call it at their start, :func:`run_unit_tests` before it
    runs, and the stopped-report proof at its end. Every project5 report lane
    (docker image, kmod, kmodcov) passes through one of the ensures, so
    counters a killed run stranded never reach a later report. Left there, they
    would make project5's unit view read ``cov_container_ref``'s objects, and
    refuse once its image is gone. Safe from a race because every lane that
    calls it on the real :data:`UNIT_BUILD` is in the one ``coverage_e2e``
    xdist group, so none runs while another's counters are live; the hostless
    helper tests that call an ensure point :data:`UNIT_BUILD` at a temp dir.
    """
    for gcda in UNIT_BUILD.glob("*.gcda"):
        gcda.unlink()


def run_unit_tests() -> None:
    """Run the project5 unit test once from zero counts; it writes ``build-unit/*.gcda``."""
    clear_unit_counters()
    ran = subprocess.run([str(UNIT_BINARY)], check=False, capture_output=True, text=True)
    assert ran.returncode == 0, (
        f"{UNIT_BINARY} exited {ran.returncode}:\nstdout:\n{ran.stdout}\nstderr:\n{ran.stderr}"
    )
