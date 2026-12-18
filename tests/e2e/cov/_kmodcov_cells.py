"""The guest cells of the kmodcov conformance suite: which ones a run measures, how each builds.

A cell is one old-kernel guest (``tests/e2e/cov/_kmodcov_guests.py``) and one
build route: gcc 4.7 through kbuild (``gcc47``) or clang 21 without kbuild
(``clang21``). ``OTTO_KMODCOV_GUEST_CELLS`` names the cells as
``<guest>/<compiler>`` (``kg2625-64/gcc47``); the matrix column a cell measures
is ``<guest>-gcc`` or ``<guest>-clang`` (``tests/_fixtures/kmodcov_matrix.py``).

A gcc cell builds project5's kernel-module half IN PLACE (the library into
``tests/project5/build/lib``, the demo and the second consumer under
``tests/project5/kmod/``) against the guest's published build tree, in the
2.6.32 column's image with gcc 4.7, so the ``.gcno`` files sit beside the
committed sources a capture anchors to. The other family's demo, the one the
library must refuse, is built with clang 21 by the documented no-kbuild script.

A clang cell builds the library, the demo and the second consumer with clang 21
by that script (``docs/examples/kmodcov-clang-nokbuild/build.sh``), run as the
reference tells a user to: ``--demo`` names the committed sources, so each
``.gcno`` names its source there, and the objects and ``.gcno`` files land
under ``build/nokbuild/<module>/``; ``--vermagic`` is passed only where the
script asks for it (a tree whose version magic names its compiler), with the
string the kernel's own kbuild writes. The built modules are copied to the
paths project5's products name. Its other family's demo, the one the library
must refuse, is built with gcc 4.7 through kbuild against the same tree.
Nothing here loads a module: loading happens on the guest only.

Those trees are shared: the bed e2es build an AArch64 kernel-module half there
for the bed's hosts, and the kernel-build columns check the demo's tree reads
back as they found it. So a cell keeps them as it found them
(:func:`trees_kept_as_found` over :data:`IN_PLACE_TREES`): its modules sit at the
paths project5's products name while the cell runs, and once it is over, or its
build failed, every file and directory there is as it was before it.
"""

import contextlib
import dataclasses
import filecmp
import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from tests._ambient_env import ambient
from tests._fixtures.kmodcov_guests import GUESTS, published_guests, word_of
from tests._fixtures.kmodcov_kernel_log import kernel_log_faults
from tests._fixtures.kmodcov_matrix import required_attribution
from tests._fixtures.labdata import tech1_document
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov._project5_build import (
    BUILD,
    DEFAULT_KERNELS_DIR,
    DEMO2_SRC,
    DEMO_SRC,
    GUEST_TREES,
    KMODCOV,
    PROJECT5,
    STAMP,
    KernelColumn,
    _overlay,
    column_compiler_version,
    column_env,
    kernel_column,
    kernel_release,
    run_in_column,
    snapshot_tree,
    tree_mount,
    tree_prepared,
)

Compiler = Literal["gcc47", "clang21"]
Route = Literal["kbuild", "nokbuild"]

ROUTES: "dict[str, tuple[str, str]]" = {
    "gcc47": ("gcc", "kbuild"),
    "clang21": ("clang", "nokbuild"),
}
"""A cell's compiler -> (the matrix column's suffix, its build route)."""

COMPILER_VERSIONS = {"gcc47": "4.7.3", "clang21": "21.1.8"}
"""What each route's pinned compiler reports: every build reads its compiler's own
version and fails when it is not this one (:func:`check_compiler`)."""

_CLANG_VERSION = re.compile(r"clang version (\d+\.\d+\.\d+)")


def check_compiler(c: "Cell", column: KernelColumn) -> None:
    """Fail unless the compiler *c* builds with reports the pinned version.

    gcc is asked the way the column's build runs it, in its image and with its
    CC word by word (``gcc-4.7 -m32``), by :func:`column_compiler_version`; clang
    is the pinned binary the no-kbuild script is given.
    """
    if c.compiler == "gcc47":
        found = column_compiler_version(column)
    else:
        banner = subprocess.run(
            [str(CLANG), "--version"], check=True, capture_output=True, text=True
        ).stdout
        m = _CLANG_VERSION.search(banner)
        assert m, f"{c.id}: no version in {CLANG}'s banner {banner!r}"
        found = m.group(1)
    assert found == COMPILER_VERSIONS[c.compiler], (
        f"{c.id}: the compiler reports {found}, not {COMPILER_VERSIONS[c.compiler]}"
    )


KERNELS_DIR = Path(ambient("OTTO_KMODCOV_KERNELS_DIR", str(DEFAULT_KERNELS_DIR)))
CLANG = KERNELS_DIR / "clang-21" / "usr" / "lib" / "llvm-21" / "bin" / "clang"
"""The pinned clang 21.1.8 the provisioning script unpacks."""
GCOV47 = KERNELS_DIR / "gcov-4.7-wrapper"
LLVM_COV = CLANG.parent / "llvm-cov"
"""The llvm-cov 21.1.8 beside it, which reads what clang 21 writes."""
NOKBUILD_OUT = BUILD / "nokbuild"
NOKBUILD = CHECKOUT_ROOT / "docs" / "examples" / "kmodcov-clang-nokbuild" / "build.sh"

_KERNEL_OF_GUEST = {guest: kernel_id for kernel_id, (guest, _isa) in GUEST_TREES.items()}


@dataclasses.dataclass(frozen=True)
class Cell:
    """One guest and one build route."""

    guest: str
    word: int
    compiler: Compiler
    route: Route

    @property
    def id(self) -> str:
        """The name a run selects the cell by: ``kg2625-64/gcc47``."""
        return f"{self.guest}/{self.compiler}"

    @property
    def column(self) -> str:
        """The matrix column this cell measures: ``kg2625-64-gcc``."""
        return f"{self.guest}-{ROUTES[self.compiler][0]}"

    @property
    def kernel_id(self) -> str:
        """The build column whose tree the cell builds against: ``2.6.25-x86_64``."""
        return _KERNEL_OF_GUEST[self.guest]

    @property
    def gcov(self) -> "list[str]":
        """The coverage reader for this cell's counters, as a command prefix."""
        return [str(GCOV47)] if self.compiler == "gcc47" else [str(LLVM_COV), "gcov"]

    @property
    def needs_attribution(self) -> bool:
        """Whether the cell stands on an attribution note (the matrix names which)."""
        return required_attribution(self.guest) is not None


def cell(spec: str) -> Cell:
    """Parse ``<guest>/<compiler>``, or a ValueError naming what is allowed."""
    guest, _, compiler = spec.partition("/")
    guests = published_guests()
    if guest not in guests:
        raise ValueError(f"{spec!r}: {guest!r} is not a kmodcov guest ({', '.join(guests)})")
    if compiler not in ROUTES:
        raise ValueError(f"{spec!r}: the compiler is one of {', '.join(ROUTES)}, not {compiler!r}")
    word = int(word_of(guest))
    return Cell(guest, word, compiler, ROUTES[compiler][1])  # type: ignore[arg-type]


DEFAULT_CELLS = [f"{g}/gcc47" for g in GUESTS]
"""Unset or empty, a run measures the five gcc cells."""


def cells_from_env() -> "list[Cell]":
    """``OTTO_KMODCOV_GUEST_CELLS`` as cells, in the order given; unset or empty, the gcc five."""
    names = [n.strip() for n in ambient("OTTO_KMODCOV_GUEST_CELLS", "").split(",") if n.strip()]
    return [cell(n) for n in names or DEFAULT_CELLS]


@dataclasses.dataclass(frozen=True)
class CellBuild:
    """What a cell's build left on the dev VM."""

    release: str
    vermagic: str
    lib_ko: Path
    demo_ko: Path
    demo2_ko: Path
    other_family_ko: Path
    """The demo built by the other compiler family, which the library must refuse."""
    objects: "dict[str, Path]"
    """Each consumer's object directory: its ``.gcno`` files, and the path its ``.gcda`` names."""
    output: str


IN_PLACE_TREES = (BUILD, DEMO_SRC, DEMO2_SRC)
"""What a cell builds in: the library's ``build/`` (its ``lib``, ``nokbuild`` and the
toolchain stamp) and the two consumers' source directories."""


@contextlib.contextmanager
def trees_kept_as_found(trees: "list[Path] | tuple[Path, ...]", backup: Path) -> Iterator[None]:
    """Copy *trees* into *backup*; on leaving, put each back as it was, on a failure too.

    A tree absent at first is removed. In one that existed, what appeared is
    removed, directories that went are made again, and every file whose size,
    mtime or bytes moved is copied back with its own mtime, so
    :func:`snapshot_tree` reads it as before; a file left as it was is not
    rewritten, so the committed sources stay as git knows them.
    """
    copies: "list[Path | None]" = []
    for i, tree in enumerate(trees):
        copy = backup / str(i)
        if tree.exists():
            shutil.copytree(tree, copy, symlinks=True)
            copies.append(copy)
        else:
            copies.append(None)
    try:
        yield
    finally:
        # Every tree is put back even when one cannot be; the first failure is
        # raised once all were tried, so one bad tree never leaves the others.
        failures = [_attempt(tree, copy) for tree, copy in zip(trees, copies, strict=True)]
        failure = next((f for f in failures if f is not None), None)
        if failure is not None:
            raise failure
        for tree, copy in zip(trees, copies, strict=True):
            if copy is not None:
                assert snapshot_tree(tree) == snapshot_tree(copy), f"{tree} did not read back"


def _attempt(tree: Path, copy: "Path | None") -> "BaseException | None":
    """Put *tree* back; return what stopped it, so the caller still tries every tree."""
    try:
        _restore(tree, copy)
    except BaseException as exc:  # noqa: BLE001 - the caller raises it after the other trees
        return exc
    return None


def _restore(tree: Path, copy: "Path | None") -> None:
    # A root that became a link is refused: following it would delete in
    # whatever directory it names.
    assert not tree.is_symlink(), f"{tree} is a link now; it was not put back"
    if copy is None:
        if tree.exists():
            shutil.rmtree(tree)
        assert not tree.exists(), f"{tree} was absent at first and is still there"
    else:
        _put_back(tree, copy)


def _put_back(tree: Path, copy: Path) -> None:
    tree.mkdir(parents=True, exist_ok=True)
    found = {p.relative_to(tree) for p in tree.rglob("*")}
    kept = {p.relative_to(copy) for p in copy.rglob("*")}
    # Deepest first, so a directory is emptied before it goes.
    for rel in sorted(found - kept, key=lambda r: len(r.parts), reverse=True):
        _remove(tree / rel)
    # Shallowest first, so a directory is there before what it holds.
    for rel in sorted(kept, key=lambda r: len(r.parts)):
        source, path = copy / rel, tree / rel
        if _is_dir(source):
            if not _is_dir(path):
                _remove(path)
                path.mkdir()
        elif not _same_file(source, path):
            _remove(path)
            shutil.copy2(source, path, follow_symlinks=False)


def _is_dir(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _remove(path: Path) -> None:
    if _is_dir(path):
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _same_file(source: Path, path: Path) -> bool:
    """Whether *path* is a regular file with *source*'s size, mtime and bytes."""
    if source.is_symlink() or path.is_symlink() or not path.is_file():
        return False
    was, now = source.stat(), path.stat()
    return (was.st_size, was.st_mtime_ns) == (now.st_size, now.st_mtime_ns) and filecmp.cmp(
        source, path, shallow=False
    )


def _column(c: Cell) -> KernelColumn:
    column = kernel_column(c.kernel_id, kernels_dir=KERNELS_DIR, cross_kdir=Path("/nonexistent"))
    assert tree_prepared(column), (
        f"{c.id}: no prepared build tree at {column.tree}; run `{column.provision}`"
    )
    return column


def _run(column: KernelColumn, argv: "list[str]", *, cwd: Path, mounts: "list[Path]") -> str:
    try:
        done = run_in_column(column, argv, cwd=cwd, env=column_env(column), mounts=mounts)
    except subprocess.CalledProcessError as exc:
        raise AssertionError(
            f"[{column.id}] {' '.join(argv)} exited {exc.returncode}\n"
            f"stdout:\n{exc.stdout}\nstderr:\n{exc.stderr}"
        ) from exc
    return done.stdout + done.stderr


def _modinfo(field: str, ko: Path) -> str:
    return subprocess.run(
        ["modinfo", "-F", field, str(ko)], check=True, capture_output=True, text=True
    ).stdout.rstrip("\n")


_DEMO_IGNORE = shutil.ignore_patterns(
    "*.o", "*.ko", "*.mod*", "*.cmd", "*.gcno", "*.gcda", "Module.symvers", "modules.order", ".*"
)


def build_cell(c: Cell, scratch: Path) -> CellBuild:
    """Build the library, the demo and demo2 for *c*, and the other family's demo."""
    if c.compiler == "clang21":
        return _build_clang_cell(c, scratch)
    column = _column(c)
    release = kernel_release(column.tree)
    check_compiler(c, column)
    # A clang cell's notes are read from build/nokbuild only by that cell, which
    # rebuilds it first; removed here so no route leaves the other's output behind.
    shutil.rmtree(NOKBUILD_OUT, ignore_errors=True)
    BUILD.mkdir(parents=True, exist_ok=True)
    mounts = [BUILD, DEMO_SRC, DEMO2_SRC, tree_mount(column)]
    output = _run(
        column, [str(KMODCOV / "build.sh"), str(BUILD), release], cwd=PROJECT5, mounts=mounts
    )
    lib = BUILD / "lib"
    for directory in (DEMO_SRC, DEMO2_SRC):
        # gcc 4.7 writes a .gcno into an existing file without truncating it, and
        # kbuild's clean before 2.6.31 leaves .gcno files: a longer one from an
        # earlier build (the bed's own gcc) would keep its tail past the new end.
        for stale in [*directory.glob("*.gcno"), *directory.glob("*.gcda")]:
            stale.unlink()
        make = ["make", "-C", str(directory), f"KDIR={column.tree}", f"KMODCOV={lib}"]
        output += _run(column, [*make, "clean"], cwd=directory, mounts=mounts)
        if column.external_symbols == "copy":
            shutil.copy(lib / "Module.symvers", directory / "Module.symvers")
        output += _run(column, make, cwd=directory, mounts=mounts)
    STAMP.write_text(c.id + "\n")
    demo_ko = DEMO_SRC / "otto_kmod_demo.ko"
    vermagic = _modinfo("vermagic", demo_ko)
    for ko in (lib / "otto_kmodcov.ko", demo_ko, DEMO2_SRC / "otto_kmod_demo2.ko"):
        assert _modinfo("vermagic", ko).startswith(release + " "), (ko, release)
    return CellBuild(
        release=release,
        vermagic=vermagic,
        lib_ko=lib / "otto_kmodcov.ko",
        demo_ko=demo_ko,
        demo2_ko=DEMO2_SRC / "otto_kmod_demo2.ko",
        other_family_ko=_other_family_demo(c, column, vermagic, scratch),
        objects={"otto_kmod_demo": DEMO_SRC, "otto_kmod_demo2": DEMO2_SRC},
        output=output,
    )


def _gcc_demo(c: Cell, column: KernelColumn, release: str, scratch: Path) -> "tuple[Path, str]":
    """The demo built with gcc 4.7 through kbuild against *c*'s tree, out of place."""
    build = scratch / "gcc_build"
    demo = scratch / "gcc_demo"
    for directory in (build, demo):
        shutil.rmtree(directory, ignore_errors=True)
    build.mkdir(parents=True)
    shutil.copytree(DEMO_SRC, demo, ignore=_DEMO_IGNORE)
    mounts = [scratch, tree_mount(column)]
    output = _run(
        column, [str(KMODCOV / "build.sh"), str(build), release], cwd=PROJECT5, mounts=mounts
    )
    lib = build / "lib"
    if column.external_symbols == "copy":
        shutil.copy(lib / "Module.symvers", demo / "Module.symvers")
    make = ["make", "-C", str(demo), f"KDIR={column.tree}", f"KMODCOV={lib}"]
    output += _run(column, make, cwd=demo, mounts=mounts)
    ko = demo / "otto_kmod_demo.ko"
    assert _modinfo("vermagic", ko).startswith(release + " "), (ko, release)
    return ko, output


def _nokbuild(
    c: Cell, column: KernelColumn, source: Path, name: str, vermagic: "str | None"
) -> str:
    """Run the no-kbuild script for one consumer, as the reference shows a user."""
    argv = [
        str(NOKBUILD),
        "--clang",
        str(CLANG),
        "--ld",
        str(CLANG.parent / "ld.lld"),
        "--kdir",
        str(column.tree),
        "--lib",
        str(KMODCOV),
        "--demo",
        str(source),
        "--name",
        name,
        "--out",
        str(NOKBUILD_OUT),
    ]
    if vermagic is not None:
        argv += ["--vermagic", vermagic]
    try:
        done = subprocess.run(argv, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        raise AssertionError(
            f"{c.id}: build.sh for {name} exited {exc.returncode}\n"
            f"$ {' '.join(argv)}\nstdout:\n{exc.stdout}\nstderr:\n{exc.stderr}"
        ) from exc
    return f"$ {' '.join(argv)}\n{done.stdout}{done.stderr}"


def _build_clang_cell(c: Cell, scratch: Path) -> CellBuild:
    """The library and both consumers with clang 21 by the no-kbuild script; gcc's demo beside."""
    column = _column(c)
    release = kernel_release(column.tree)
    check_compiler(c, column)
    gcc_ko, output = _gcc_demo(c, column, release, scratch)
    names_compiler = '"gcc-"' in (column.tree / "include" / "linux" / "vermagic.h").read_text()
    # The reference tells a user to copy the string with modinfo from a module of
    # the kernel's own build, on the target or in its build tree. The guests'
    # published build trees hold no .ko, so there is no such module to read on
    # the build host; a module kbuild builds against the
    # same tree carries the kernel's own string (kbuild takes it from the tree's
    # vermagic.h, which names the gcc 4.7 that built the kernel), the string a
    # module of the kernel's own build would carry. A 2.6.16 guest refuses any
    # other string at insmod, so every load on it checks this one.
    vermagic = _modinfo("vermagic", gcc_ko) if names_compiler else None
    shutil.rmtree(NOKBUILD_OUT, ignore_errors=True)
    for directory in (DEMO_SRC, DEMO2_SRC):
        # Notes of an earlier gcc build beside the sources would be a second
        # candidate for a unit's counters: none is left.
        for stale in [*directory.glob("*.gcno"), *directory.glob("*.gcda")]:
            stale.unlink()
    output += _nokbuild(c, column, DEMO_SRC, "otto_kmod_demo", vermagic)
    first_lib = scratch / "otto_kmodcov.first.ko"
    shutil.copy(NOKBUILD_OUT / "otto_kmodcov.ko", first_lib)
    output += _nokbuild(c, column, DEMO2_SRC, "otto_kmod_demo2", vermagic)
    lib_ko = NOKBUILD_OUT / "otto_kmodcov.ko"
    assert first_lib.read_bytes() == lib_ko.read_bytes(), (
        f"{c.id}: the second run of build.sh built a different otto_kmodcov.ko"
    )
    # Where project5's products and dev tool name their modules. The dev tool's
    # path, build/lib/otto_kmodcov.ko, is the one directory both routes share:
    # project5 declares it once for every route, and the kbuild route's build.sh
    # owns build/lib and refuses to replace one without the library's sources
    # (kmodcov.c) in it. So this route leaves build/lib in the shape that script
    # does, the library's sources with the module beside them, and refuses one
    # that script would refuse too.
    lib_dir = BUILD / "lib"
    assert not lib_dir.exists() or (lib_dir / "kmodcov.c").is_file(), (
        f"{c.id}: {lib_dir} exists without kmodcov.c; neither route replaces it"
    )
    shutil.rmtree(lib_dir, ignore_errors=True)
    # The files that script copies there: the library, not the script or its README.
    shutil.copytree(KMODCOV, lib_dir, ignore=shutil.ignore_patterns("build.sh", "README.md"))
    placed = {
        lib_ko: BUILD / "lib" / "otto_kmodcov.ko",
        NOKBUILD_OUT / "otto_kmod_demo.ko": DEMO_SRC / "otto_kmod_demo.ko",
        NOKBUILD_OUT / "otto_kmod_demo2.ko": DEMO2_SRC / "otto_kmod_demo2.ko",
    }
    for built, product in placed.items():
        product.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(built, product)
        assert _modinfo("vermagic", product).startswith(release + " "), (product, release)
    STAMP.write_text(c.id + "\n")
    return CellBuild(
        release=release,
        vermagic=_modinfo("vermagic", DEMO_SRC / "otto_kmod_demo.ko"),
        lib_ko=BUILD / "lib" / "otto_kmodcov.ko",
        demo_ko=DEMO_SRC / "otto_kmod_demo.ko",
        demo2_ko=DEMO2_SRC / "otto_kmod_demo2.ko",
        other_family_ko=gcc_ko,
        objects={
            "otto_kmod_demo": NOKBUILD_OUT / "otto_kmod_demo",
            "otto_kmod_demo2": NOKBUILD_OUT / "otto_kmod_demo2",
        },
        output=output,
    )


def _other_family_demo(c: Cell, column: KernelColumn, vermagic: str, scratch: Path) -> Path:
    """The demo built with clang 21 by the no-kbuild script, against the same tree."""
    demo = scratch / "clang_demo"
    shutil.rmtree(demo, ignore_errors=True)
    shutil.copytree(DEMO_SRC, demo, ignore=_DEMO_IGNORE)
    out = scratch / "clang_out"
    shutil.rmtree(out, ignore_errors=True)
    argv = [
        str(NOKBUILD),
        "--clang",
        str(CLANG),
        "--ld",
        str(CLANG.parent / "ld.lld"),
        "--kdir",
        str(column.tree),
        "--lib",
        str(KMODCOV),
        "--demo",
        str(demo),
        "--out",
        str(out),
        "--vermagic",
        vermagic,
    ]
    try:
        subprocess.run(argv, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        raise AssertionError(
            f"{c.id}: the clang demo did not build (exit {exc.returncode})\n"
            f"stdout:\n{exc.stdout}\nstderr:\n{exc.stderr}"
        ) from exc
    ko = out / "otto_kmod_demo.ko"
    assert ko.is_file(), f"{c.id}: the no-kbuild script wrote no {ko}"
    return ko


_GCOV_LINE = re.compile(r"^\s*(#####|=====|\d+|-):\s*(\d+):")


def line_counts(
    gcno_dir: Path, gcda: "dict[str, bytes]", work: Path, gcov: "list[str]"
) -> "dict[str, dict[int, int]]":
    """Each unit's line counts, read by *gcov* from *gcda* (unit name -> file bytes).

    The unit's ``.gcno`` is taken from *gcno_dir*, the build that made the module;
    *gcov* (gcov 4.7 through its wrapper, or ``llvm-cov gcov``) runs in *work* and
    writes ``<unit>.c.gcov``, whose executable lines carry a count (``#####`` for
    none). Neither is asked for an intermediate format.
    """
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    counts: "dict[str, dict[int, int]]" = {}
    for unit, data in gcda.items():
        shutil.copy(gcno_dir / f"{unit}.gcno", work / f"{unit}.gcno")
        (work / f"{unit}.gcda").write_bytes(data)
        run = subprocess.run(
            [*gcov, "-o", ".", f"{unit}.c"],
            cwd=work,
            capture_output=True,
            text=True,
            check=False,
        )
        assert run.returncode == 0, f"{' '.join(gcov)} on {unit}: {run.stdout}{run.stderr}"
        lines: "dict[int, int]" = {}
        for row in (work / f"{unit}.c.gcov").read_text().splitlines():
            m = _GCOV_LINE.match(row)
            if m and m.group(1) != "-":
                hits = 0 if m.group(1) in {"#####", "====="} else int(m.group(1))
                lines[int(m.group(2))] = hits
        counts[unit] = lines
    return counts


class KernelLogWatch:
    """Which stretch of a cell's kernel log each check reads, so no line goes unread.

    Each test writes a marker line (:meth:`marker_for`) to the kernel log and its own
    check (:meth:`end`) reads from that marker. What a test leaves loaded is unloaded
    by the next test's setup before it writes its marker; :meth:`begin` reads that
    stretch first and names the test that left the modules. :meth:`close` reads what
    follows the last marker once the cell's final unload has run, before the guest
    stops. A marker missing from the log makes a read cover the whole log.
    """

    def __init__(self) -> None:
        self.marker: "str | None" = None
        self.owner: "str | None" = None
        self.owner_of_last_window: "str | None" = None

    @staticmethod
    def marker_for(name: str) -> str:
        """The kernel-log line test *name* writes before its body."""
        return f"OTTO_KMODCOV_TEST {name}"

    def _since_marker(self, log: str) -> "list[str]":
        tail = log if self.marker is None else log.rpartition(self.marker)[2]
        return kernel_log_faults(tail)

    def begin(self, log: str, name: str) -> "list[str]":
        """Faults since the previous marker (its test's leftovers unloaded); then *name* owns."""
        faults = self._since_marker(log)
        self.owner_of_last_window = self.owner
        self.marker = self.marker_for(name)
        self.owner = name
        return faults

    def end(self, log: str) -> "list[str]":
        """Faults since the current test's marker, at the end of its body."""
        self.owner_of_last_window = self.owner
        return self._since_marker(log)

    def close(self, log: str) -> "list[str]":
        """Faults since the last marker, after the cell's final unload."""
        self.owner_of_last_window = self.owner
        return self._since_marker(log)


CELL_LAB = "kmodcov-cell"
"""The lab one cell's ``otto test`` uses: test1 (the hop) and the cell's guest, nothing else."""
CELL_REPORT_LAB = "kmodcov-cell-report"
"""The lab its ``otto cov report`` uses: the same two hosts and test3.

project5 declares a unit tier whose product, ``cov_container_ref``, lives on
test3; a report in a lab without that product refuses the tier. Reporting a
run whose unit tier holds no counts reads nothing from test3, so the report
lab only has to declare it."""


def cell_overlay(root: Path, guest: str, gcov: "Path | None" = None) -> Path:
    """A project under *root* declaring :data:`CELL_LAB` and :data:`CELL_REPORT_LAB` for *guest*.

    *gcov*, when given, replaces the guest's ``toolchain.gcov``: a clang cell's
    counters are read by llvm-cov 21, not the lab's gcov 4.7.

    ``otto test --cov`` cleans and fetches every matched product on every
    ``[coverage]`` host of the lab, so a lab holding all five guests would reach
    the four that are not booted. As in the docker3 overlay, membership is the
    element's own ``labs`` list, so the elements are redeclared with the labs
    added and replace project5's by name.
    """
    labs = {CELL_LAB: ["test1", guest], CELL_REPORT_LAB: ["test1", "test3", guest]}
    document = tech1_document()
    elements = [e for e in document["elements"] if e["name"] in {"test1", "test3", guest}]
    for element in elements:
        if gcov is not None and element["name"] == guest:
            for host in element["hosts"]:
                host["toolchain"] = {**host.get("toolchain", {}), "gcov": str(gcov)}
        element["labs"] = [
            *element["labs"],
            *(lab for lab, ids in labs.items() if element["name"] in ids),
        ]
    root.mkdir(parents=True, exist_ok=True)
    lab = root / "kmodcov_cell_lab.json"
    lab.write_text(
        json.dumps(
            {"labs": {name: {"resources": ids} for name, ids in labs.items()}, "elements": elements}
        )
        + "\n"
    )
    return _overlay(root, "kmodcov_cell_overlay", lab_sources=[lab])


def ottopath(overlay: Path) -> str:
    """``OTTOPATH`` for an ``otto`` run over project5 and *overlay*."""
    return os.pathsep.join([str(PROJECT5), str(overlay)])
