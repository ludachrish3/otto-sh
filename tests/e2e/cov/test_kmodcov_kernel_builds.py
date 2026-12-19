"""otto_kmodcov built for every kernel of the set: the library and the demo, build-only, per kernel.

    OTTO_KMODCOV_KERNELS=x86_64-cross,2.6.16-x86_64,2.6.16-i386,2.6.25-x86_64,\\
2.6.25-i386,2.6.32,2.6.32-guest,3.13,4.4,5.4,5.15,6.17 \\
    OTTO_KMODCOV_KERNELS_DIR=/home/vagrant/build/kmodcov-kernels \\
        uv run pytest tests/e2e/cov/test_kmodcov_kernel_builds.py -n0 --no-cov

(`make kmodcov` sets both from KMODCOV_KERNELS and KMODCOV_KERNELS_DIR and runs this
together with the bed matrix.) One column per kernel id, the table in
tests/e2e/cov/_project5_build.py: ``x86_64-cross`` is the 6.8 source tree at
OTTO_KMODCOV_CROSS_KDIR built on the host with the VM's cross gcc; every other
column is a tree scripts/provision_kmodcov_kernels.sh prepared, built under
``docker run`` in a container of that kernel's own Ubuntu release with that
release's gcc (a kernel tree is coupled to the compilers of its era), the
repository, the tree and the temporary directory mounted at their own host
paths so every path a diagnostic or a .gcno names is the same inside and
out. Nothing is ever loaded: the dev VM and the beds run 6.8.

The library builds into a temporary directory through its own build.sh, the
demo from a COPY of its sources under the same directory (the in-place
fixture build stays untouched), with the same environment a module of the
user's own would take: KDIR, ARCH, CROSS_COMPILE, CC, KMAKEFLAGS. A missing
tree, image, docker or cross compiler FAILS naming what provisions it —
nothing skips, so a release can trust a green. Unset or empty,
OTTO_KMODCOV_KERNELS means ``x86_64-cross`` alone, the one column that needs
neither docker nor provisioning. Carries `kmodcov`: excluded from every
default lane, selected by `make kmodcov`.

The guest-tree columns (``2.6.16-x86_64``, ``2.6.16-i386``, ``2.6.25-x86_64``,
``2.6.25-i386``, ``2.6.32-guest``) build against the published build tree of
an old-kernel QEMU guest, fetched by pin and unpacked by the provisioning
script, with gcc 4.7 in the 2.6.32 column's image; the i386 ones pass ``-m32``
in CC. Those trees carry the kernel build's own Module.symvers, so modpost is
strict there.

The two source trees (``x86_64-cross``, ``2.6.32``) come from
``defconfig modules_prepare`` and have no Module.symvers, so modpost cannot
resolve the core kernel's own exports there and those columns build with
KBUILD_MODPOST_WARN=1; the demo's ``depends`` entry and the library's
Module.symvers still prove the two .ko's linked against each other. The
headers columns ship Module.symvers and build with modpost strict.
"""

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests._ambient_env import ambient
from tests._fixtures.kmodcov_toolchain import guest_toolchain, supported_trees
from tests.e2e.cov._kmodcov_cells import debugfs_symbols, missing_tree_hint
from tests.e2e.cov._project5_build import (
    CTORS_SECTION,
    DEFAULT_KERNELS_DIR,
    DEMO_SRC,
    GUEST_TREES,
    ISA_MACHINE,
    ISA_OBJCOPY,
    KMODCOV,
    PROVISION,
    TOOLCHAINS_KEY,
    KernelColumn,
    Toolchain,
    assert_bracketed,
    column_compiler_version,
    column_env,
    column_prerequisite_error,
    elf_sections,
    init_array_symbols,
    isa_nm,
    kernel_column,
    kernel_release,
    note_toolchain,
    rename_constructor_section,
    run_in_column,
    snapshot_tree,
    tree_mount,
    tree_prepared,
    warnings_under,
)

pytestmark = [pytest.mark.hostless, pytest.mark.kmodcov]

KERNELS = [k.strip() for k in ambient("OTTO_KMODCOV_KERNELS", "").split(",") if k.strip()] or [
    "x86_64-cross"
]
KERNELS_DIR = Path(ambient("OTTO_KMODCOV_KERNELS_DIR", str(DEFAULT_KERNELS_DIR)))
CROSS_KDIR = Path(ambient("OTTO_KMODCOV_CROSS_KDIR", "/home/vagrant/build/linux-6.8"))
INSTRUMENTED_UNITS = ("demo_main", "demo_parse", "demo_policy")

# A library/consumer symbol on an ``undefined!`` modpost line would mean the
# two .ko's did not actually link against each other, which
# KBUILD_MODPOST_WARN=1 would otherwise let slide silently. Modpost prints at
# most ten such lines per module and suppresses the rest, so this scan is a
# second opinion, never the link proof — that is the ``depends`` check.
_LIBRARY_SYMBOL_PREFIXES = ("kmodcov_", "__gcov_", "llvm_")
_DEMO_IGNORE = shutil.ignore_patterns(
    "*.o", "*.ko", "*.mod*", "*.cmd", "*.gcno", "*.gcda", "Module.symvers", "modules.order", ".*"
)


@dataclass
class KernelBuild:
    """Both .ko's built for one column in a temp dir, with each build's combined output."""

    column: KernelColumn
    root: Path
    lib_ko: Path
    demo_ko: Path
    release: str
    lib_output: str
    demo_output: str
    fixture_state: list[tuple[str, int, int]]
    """:func:`snapshot_tree` of DEMO_SRC, taken before this column touched anything."""

    @property
    def lib_dir(self) -> Path:
        return self.lib_ko.parent

    @property
    def output(self) -> str:
        return self.lib_output + self.demo_output


def _run(column: KernelColumn, argv: list[str], *, cwd: Path, mounts: list[Path]) -> str:
    """Run *argv* in the column's environment; the combined output, or a named AssertionError."""
    try:
        done = run_in_column(column, argv, cwd=cwd, env=column_env(column), mounts=mounts)
    except subprocess.CalledProcessError as exc:
        raise AssertionError(
            f"[{column.id}] {' '.join(str(a) for a in argv)} exited {exc.returncode}\n"
            f"stdout:\n{exc.stdout}\nstderr:\n{exc.stderr}"
        ) from exc
    return done.stdout + done.stderr


def _host(argv: list[str]) -> str:
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout


def _image_present(column: KernelColumn) -> bool:
    """Whether *column*'s image is there, or an AssertionError naming docker's own stderr.

    ``docker image inspect`` failing with "No such image" is the ordinary,
    expected shape of "not provisioned yet" (``False``, so the caller's own
    remedy — run the provisioning script — is the right one to print); any
    OTHER failure (the daemon down, a permission error, ...) is not that, and
    printing the provisioning remedy over it would send someone chasing the
    wrong fix, so it fails naming docker's stderr instead. Nothing skips.
    """
    if column.image is None:
        return True
    if shutil.which("docker") is None:
        return False
    inspect = subprocess.run(
        ["docker", "image", "inspect", column.image], check=False, capture_output=True, text=True
    )
    if inspect.returncode == 0:
        return True
    if "No such image" in inspect.stderr:
        return False
    raise AssertionError(
        f"[{column.id}] docker image inspect {column.image} failed: {inspect.stderr}"
    )


def _demo_make(column: KernelColumn, demo: Path, lib_dir: Path) -> str:
    if column.external_symbols == "copy":
        # Before 2.6.26 there is no KBUILD_EXTRA_SYMBOLS: the documented route is the
        # library's Module.symvers copied beside the consumer.
        shutil.copy(lib_dir / "Module.symvers", demo / "Module.symvers")
    argv = ["make", "-C", str(demo), f"KDIR={column.tree}", f"KMODCOV={lib_dir}"]
    return _run(column, argv, cwd=demo, mounts=[demo.parent, tree_mount(column)])


def _assert_fixture_untouched(kernel_build: KernelBuild) -> None:
    """DEMO_SRC must read back exactly as ``kernel_build`` found it before touching anything.

    Every build here works on a COPY. Called last by any row that does its OWN extra
    building (beyond the fixture's), so a row whose copy-and-build slips and reaches into
    DEMO_SRC is caught by that same row rather than silently passed over by an earlier row
    that already ran its own check.
    """
    assert snapshot_tree(DEMO_SRC) == kernel_build.fixture_state


@pytest.fixture(scope="module", params=KERNELS, ids=KERNELS)
def kernel_build(request, tmp_path_factory, kmodcov_tree_stager) -> KernelBuild:
    """The library and the demo built for this parameter's kernel."""
    if request.param in supported_trees():
        # A guest's published tree: staged like the cells' (a no-op unless staging is on).
        kmodcov_tree_stager.hold([request.param])
    fixture_state = snapshot_tree(DEMO_SRC)
    column = kernel_column(request.param, kernels_dir=KERNELS_DIR, cross_kdir=CROSS_KDIR)
    compiler = f"{column.env.get('CROSS_COMPILE', '')}gcc"
    problem = column_prerequisite_error(
        column,
        tree_prepared=tree_prepared(column),
        image_present=_image_present(column),
        docker_present=shutil.which("docker") is not None,
        compiler_present=column.image is not None or shutil.which(compiler) is not None,
        objcopy_present=shutil.which(ISA_OBJCOPY["x86_64"]) is not None,
    )
    if problem is not None and request.param in supported_trees() and not tree_prepared(column):
        problem += missing_tree_hint()
    assert problem is None, problem
    root = tmp_path_factory.mktemp(f"kmodcov_{column.id.replace('.', '_')}")
    release = kernel_release(column.tree)
    note_toolchain(
        request.config,
        Toolchain(
            column.id, {}, compiler_version=column_compiler_version(column), kernel_release=release
        ),
    )
    lib_output = _run(
        column,
        [str(KMODCOV / "build.sh"), str(root / "build"), release],
        cwd=root,
        mounts=[root, tree_mount(column)],
    )
    demo = root / "demo"
    shutil.copytree(DEMO_SRC, demo, ignore=_DEMO_IGNORE)
    demo_output = _demo_make(column, demo, root / "build" / "lib")
    return KernelBuild(
        column=column,
        root=root,
        lib_ko=root / "build" / "lib" / "otto_kmodcov.ko",
        demo_ko=demo / "otto_kmod_demo.ko",
        release=release,
        lib_output=lib_output,
        demo_output=demo_output,
        fixture_state=fixture_state,
    )


def test_both_modules_carry_the_trees_release(kernel_build):
    for ko in (kernel_build.lib_ko, kernel_build.demo_ko):
        vermagic = _host(["modinfo", "-F", "vermagic", str(ko)])
        assert vermagic.startswith(kernel_build.release + " "), (ko, vermagic, kernel_build.release)


def test_both_modules_are_objects_for_the_columns_isa(kernel_build):
    machine = ISA_MACHINE[kernel_build.column.isa]
    for ko in (kernel_build.lib_ko, kernel_build.demo_ko):
        header = _host(["readelf", "-h", str(ko)])
        assert machine in header, (ko, header)


def test_the_columns_compiler_built_them(kernel_build, request):
    version = request.config.stash[TOOLCHAINS_KEY][kernel_build.column.id].compiler_version
    for ko in (kernel_build.lib_ko, kernel_build.demo_ko):
        comment = _host(["readelf", "-p", ".comment", str(ko)])
        assert "GCC" in comment, (ko, comment)
        assert version in comment, (ko, version, comment)


def test_the_demo_is_instrumented_and_bracketed(kernel_build):
    # A modversions-era kbuild (3.13, 4.4: CONFIG_MODVERSIONS=y, and the
    # branch of cmd_cc_o_c that goes with it) compiles every object as
    # .tmp_$(@F) first and, once it has checked the object for __ksymtab,
    # either relinks it through ld -r or plain-renames .tmp_$(@F) to $@ --
    # renaming only the .o it was asked for, never the .gcno gcc wrote
    # beside it (measured 2026-09-29: scripts/Makefile.build's cmd_cc_o_c).
    # The demo is instrumented and bracketed correctly on every column; only
    # this file's name is column-dependent, so both are accepted.
    for unit in INSTRUMENTED_UNITS:
        directory = kernel_build.demo_ko.parent
        assert (directory / f"{unit}.gcno").is_file() or (
            directory / f".tmp_{unit}.gcno"
        ).is_file(), unit
    assert_bracketed(init_array_symbols(kernel_build.demo_ko), len(INSTRUMENTED_UNITS))


def test_the_in_place_fixture_build_was_not_touched(kernel_build):
    # Every column here worked on a COPY of DEMO_SRC; the fixture's own
    # in-place tree must come back exactly as the fixture found it before
    # this column built anything. "absent or AArch64" alone cannot fail on
    # an arm64 column, which writes nothing new there in the first place —
    # _assert_fixture_untouched's snapshot equality is the row's real proof;
    # the ISA check on any in-place .ko (the bed e2es' own build, never this
    # column's) stays too.
    _assert_fixture_untouched(kernel_build)
    ko = DEMO_SRC / "otto_kmod_demo.ko"
    assert not ko.is_file() or "AArch64" in _host(["readelf", "-h", str(ko)]), ko


def test_the_demo_linked_against_the_library(kernel_build):
    """On a KBUILD_MODPOST_WARN=1 column the tree's missing Module.symvers hides nothing real.

    modpost writes a module's ``depends`` entry from the symbols it resolved
    against another module's ``Module.symvers`` and nothing else, so the demo
    depending on ``otto_kmodcov`` — and only on it — is the whole claim that
    the two .ko's linked against each other. The ``undefined!`` scan is a
    second opinion on the two source-tree columns: every such line modpost
    printed must name a core kernel export, never a library symbol. A
    headers column builds with modpost strict, where an undefined symbol
    would have failed the build already.
    """
    if kernel_build.column.external_symbols == "none":
        _assert_the_2_6_16_link_shape(kernel_build)
        return
    assert _host(["modinfo", "-F", "depends", str(kernel_build.demo_ko)]).strip() == "otto_kmodcov"
    symvers = (kernel_build.lib_dir / "Module.symvers").read_text()
    for symbol in ("kmodcov_register", "kmodcov_unregister"):
        assert symbol in symvers, (symbol, symvers)
    undefined = [line for line in kernel_build.output.splitlines() if "undefined!" in line]
    if not kernel_build.column.modpost_may_warn:
        assert undefined == [], undefined
    bad = []
    for line in undefined:
        m = re.search(r'"(\S+)"', line)
        assert m, line
        if m.group(1).startswith(_LIBRARY_SYMBOL_PREFIXES):
            bad.append(line)
    assert not bad, bad


_UNDEFINED = re.compile(r'^\*\*\* Warning: "(\S+)" \[\S+\.ko\] undefined!$')
_MODPOST_WARNING = re.compile(r"\*\*\* Warning|^WARNING:")


def _assert_the_2_6_16_link_shape(kernel_build: KernelBuild) -> None:
    """2.6.16's modpost reads the kernel's Module.symvers alone (``-i $(objtree)/Module.symvers``,
    nothing for another external module), so no ``depends`` can be written: what the reference
    documents instead. The demo built (the fixture would have raised otherwise); modpost's only
    warnings are ``undefined!`` lines, each naming a symbol the library exports (its
    ``__ksymtab_`` entries), at least one of them; and the demo depends on nothing."""
    # 2.6.16's modpost writes no Module.symvers for an external module either, so the
    # library's exports are read off its own export table: one __ksymtab_<name> each.
    nm = isa_nm(kernel_build.column.isa)
    exported = {
        name.removeprefix("__ksymtab_")
        for name in _host([nm, str(kernel_build.lib_ko)]).split()
        if name.startswith("__ksymtab_")
    }
    assert not (kernel_build.lib_dir / "Module.symvers").exists()
    undefined, other = set(), []
    for line in kernel_build.demo_output.splitlines():
        m = _UNDEFINED.match(line.strip())
        if m:
            undefined.add(m.group(1))
        elif _MODPOST_WARNING.search(line):
            other.append(line)
    assert other == [], other
    assert undefined, kernel_build.demo_output
    assert undefined <= exported, sorted(undefined - exported)
    assert _host(["modinfo", "-F", "depends", str(kernel_build.demo_ko)]).strip() == ""


def test_the_gcc_layout_assertions_hold(kernel_build):
    """kmodcov_gcc.c's compile-time layout table held for this column's gcc.

    A KMODCOV_STATIC_ASSERT that fails stops the library's build with
    "size of array 'kmodcov_layout_...' is negative", so the fixture itself
    errors on a broken table; this row states the claim and catches a log
    that names one anyway.
    """
    assert "kmodcov_layout_" not in kernel_build.lib_output


def test_the_library_compiled_without_a_warning_of_its_own(kernel_build):
    assert warnings_under(kernel_build.lib_output, kernel_build.lib_dir) == []


def test_the_clang_backends_unit_compiles_with_the_columns_gcc(kernel_build):
    """The vendored clang backend (kmodcov_clang.c) compiles against this kernel's headers with
    this column's gcc, warning-free, built as a module object of its own so the proof holds on
    every kernel in the set."""
    column = kernel_build.column
    clang_unit = kernel_build.root / "clang_unit"
    shutil.copytree(kernel_build.lib_dir, clang_unit, ignore=_DEMO_IGNORE)
    kbuild = clang_unit / "Kbuild"
    flags = [
        line
        for line in kbuild.read_text().splitlines()
        if line.strip().startswith(("ccflags-y", "EXTRA_CFLAGS"))
    ]
    # kmodcov_clang.c alone calls kmodcov_ctor_info(), a plain (non-exported)
    # otto_kmodcov symbol the real library resolves at ITS OWN link because
    # kmodcov.o rides in the same module — never crossing a module boundary,
    # so it carries no EXPORT_SYMBOL. Building kmodcov.o alongside it here is
    # what makes this the clang variant of the real library rather than a
    # fragment modpost cannot link: MODULE_LICENSE/MODULE_DESCRIPTION and
    # every other symbol kmodcov_clang.o needs come from kmodcov.c itself, the
    # same as they would in a real clang-toolchain build of otto_kmodcov.
    kbuild.write_text(
        "obj-m := otto_kmodcov_clang_unit.o\n"
        "otto_kmodcov_clang_unit-y := kmodcov.o kmodcov_clang.o\n"
        + "".join(f"{line}\n" for line in flags)
    )
    # Straight to kbuild, so CC and HOSTCC go on the command line: the kernel's own
    # Makefile assigns CC itself and only a command-line value overrides that. Read
    # off column_env's own composition (CC, and KMAKEFLAGS which already carries
    # HOSTCC and KBUILD_MODPOST_WARN=1 where the column needs them) rather than
    # re-deriving the same "which flags this column needs" logic here — there is
    # no wrapper Makefile to forward KMAKEFLAGS from the environment, so its
    # tokens go straight on the command line instead.
    env = column_env(column)
    argv = ["make", "-C", str(column.tree), f"M={clang_unit}"]
    if "CC" in env:
        argv.append(f"CC={env['CC']}")
    argv += [*env.get("KMAKEFLAGS", "").split(), "modules"]
    output = _run(column, argv, cwd=clang_unit, mounts=[kernel_build.root, tree_mount(column)])
    assert (clang_unit / "kmodcov_clang.o").is_file(), output
    assert warnings_under(output, clang_unit) == []
    _assert_fixture_untouched(kernel_build)


def test_a_ctors_convention_demo_is_bracketed_too(kernel_build):
    """No compiler in the set emits .ctors, so the objects are made to: the standing proof of
    kmodcov.lds's .ctors clause on every kernel, the pre-4.0 and pre-5.15 module linker scripts
    in particular.

    The demo is built once, giving kbuild's own compiled objects; each
    instrumented object's constructor section is then renamed to the
    PROGBITS ``.ctors.65435`` an Ubuntu x86_64 cross gcc 9 emits; then the
    module is built again from them. "Relinked, not recompiled" is two
    checks together: the .ko's mtime moving forward across the second build
    is the RELINK half (kbuild would have no reason to touch it otherwise —
    the renamed objects are newer than it, but the command line to build
    them is unchanged, so kbuild only recompiles a source that outdates its
    object); the renamed sections still being there afterwards is the
    NOT-RECOMPILED half. The .ko must hold one .init_array and no .ctors
    section at all.
    """
    column = kernel_build.column
    ctors = kernel_build.root / "ctors_demo"
    shutil.copytree(DEMO_SRC, ctors, ignore=_DEMO_IGNORE)
    lib_dir = kernel_build.lib_dir
    _demo_make(column, ctors, lib_dir)
    for unit in INSTRUMENTED_UNITS:
        rename_constructor_section(ctors / f"{unit}.o", column.isa)
    ko = ctors / "otto_kmod_demo.ko"
    mtime_before = ko.stat().st_mtime_ns
    _demo_make(column, ctors, lib_dir)
    assert ko.stat().st_mtime_ns > mtime_before, "kbuild did not relink the module"
    for unit in INSTRUMENTED_UNITS:
        names = {s.name for s in elf_sections(ctors / f"{unit}.o")}
        assert CTORS_SECTION in names, (
            unit,
            "kbuild recompiled the object instead of relinking it",
        )
    sections = [s.name for s in elf_sections(ko)]
    assert sections.count(".init_array") == 1, sections
    assert not [n for n in sections if n.startswith(".ctors")], sections
    assert_bracketed(init_array_symbols(ko), len(INSTRUMENTED_UNITS))
    _assert_fixture_untouched(kernel_build)


def test_the_library_references_no_debugfs_symbol(kernel_build):
    """The library's control files are sysfs: nothing it links against is debugfs."""
    nm = isa_nm(kernel_build.column.isa)
    undefined = _host([nm, "-u", str(kernel_build.lib_ko)]).split()
    assert undefined, "nm -u listed nothing: not a module that links against the kernel"
    assert debugfs_symbols(undefined) == []


GUEST_KERNELS = [k for k in KERNELS if k in GUEST_TREES]


# Defined only when a guest-tree id is selected: an empty parametrization would
# still collect one row, a skip, which this lane never reports.
if GUEST_KERNELS:

    @pytest.mark.parametrize("kernel_id", GUEST_KERNELS)
    def test_the_tree_gcov_wrapper_runs(kernel_id, tmp_path):
        """The gcov wrapper the provisioning script writes for a guest tree's column runs.

        It reports the gcc version that column pins. Collected only for the guest-tree
        ids in OTTO_KMODCOV_KERNELS: a run without them has no such row at all, rather
        than one that passes on nothing.
        """
        toolchain = guest_toolchain(GUEST_TREES[kernel_id][0])
        wrapper = KERNELS_DIR / toolchain.wrapper
        assert wrapper.is_file(), f"[{kernel_id}] no {wrapper}; run `{PROVISION} {kernel_id}`"
        run = subprocess.run(
            [str(wrapper), "--version"], cwd=tmp_path, capture_output=True, text=True, check=False
        )
        assert run.returncode == 0, run.stderr
        assert toolchain.gcc_version in run.stdout, run.stdout
