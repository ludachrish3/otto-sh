"""The guest cells of the kmodcov conformance suite: which ones a run measures, how each builds.

A cell is one published guest a module can be built for, a plain image or a
debug base (``tests/e2e/cov/_kmodcov_guests.py``), and one build route
(``tests/_fixtures/kmodcov_routes.py``): the guest kernel's era gcc through
kbuild (``gcc``) or clang 21 without kbuild (``clang21``). A guest's
kernel-gcov twin is no cell: it runs only the coverage-method comparison.
``OTTO_KMODCOV_GUEST_CELLS`` names the cells as ``<guest>/<compiler>``
(``kg2625-64-plain/gcc``); unset, the conformance suite measures the plain
images' cells (:func:`default_cells`, :func:`~tests._fixtures.kmodcov_routes.clang_cells`),
and each debug base keeps one round trip with its era gcc
(:func:`round_trip_cells`). In a GitHub job (``tests/_fixtures/kmodcov_nightly_plan.py``) all of
these are the job's kernel's alone. The matrix column a cell measures is
``<guest>-gcc`` or ``<guest>-clang`` (``tests/_fixtures/kmodcov_matrix.py``).

A gcc cell builds project5's kernel-module half IN PLACE (the library into
``tests/project5/build/lib``, the demo and the second consumer under
``tests/project5/kmod/``) against the guest's published build tree, in the
guest's build column image with the gcc that built the kernel
(``tests/_fixtures/kmodcov_toolchain.py``), so the ``.gcno`` files sit beside the
committed sources a capture anchors to. The other family's demo, the one the
library must refuse (:func:`control_demo`), is built with clang 21: by the
documented no-kbuild script where that route serves the tree, otherwise by
kbuild itself with clang as the compiler.

A clang cell builds the library, the demo and the second consumer with clang 21
by that script (``docs/examples/kmodcov-clang-nokbuild/build.sh``), run as the
reference tells a user to: ``--demo`` names the committed sources, so each
``.gcno`` names its source there, and the objects and ``.gcno`` files land
under ``build/nokbuild/<module>/``; ``--vermagic`` is passed only where the
script asks for it (a tree whose version magic names its compiler), with the
string the kernel's own kbuild writes. The built modules are copied to the
paths project5's products name. Its other family's demo, the one the library
must refuse, is built with the era gcc through kbuild against the same tree.
Nothing here loads a module: loading happens on the guest only.

On a tree configured with CONFIG_MODVERSIONS (:func:`tree_versioned`) every
consumer of the cell is built by :func:`build_consumer` and takes the resident
library's CRCs: kbuild through the library's Module.symvers, or on 2.6.16 by
building it with the library in one kbuild invocation under ``build/together``;
the script through the Module.symvers it writes. The other family's control is
built as a user would, against a library of its own family, so on a versioned
tree the cell's library may also refuse its registration symbols on their
versions; what it expects is read from the modules (:func:`version_mismatches`).
:func:`assert_versions` reads the built modules back. A versioned kbuild leaves each unit's notes as
``.tmp_<unit>.gcno``; :attr:`CellBuild.objects` holds the names found.

Those trees are shared: the bed e2es build an AArch64 kernel-module half there
for the module guests, and the kernel-build columns check the demo's tree reads
back as they found it. So a cell keeps them as it found them
(:func:`trees_kept_as_found` over :data:`IN_PLACE_TREES`): its modules sit at the
paths project5's products name while the cell runs, and once it is over, or its
build failed, every file and directory there is as it was before it.
"""

import contextlib
import dataclasses
import fcntl
import filecmp
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Literal

from otto.coverage.pairing import _object_name
from tests._ambient_env import ambient
from tests._fixtures.kmodcov_guests import (
    word_of,
)
from tests._fixtures.kmodcov_kernel_log import (
    diagnostics_mismatch,
    kernel_log_faults,
    without_kernel_prefix,
)
from tests._fixtures.kmodcov_matrix import CLEARANCE, base_guest
from tests._fixtures.kmodcov_nightly_plan import guests_asked
from tests._fixtures.kmodcov_routes import (
    ROUTES,
    buildable_guests,
    clang_cells,
    conformance_guests,
    method_guests,
    round_trip_guests,
)
from tests._fixtures.kmodcov_toolchain import gcov_wrapper_path, guest_toolchain
from tests._fixtures.labdata import tech1_document
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov._kmodcov_override import nokbuild_options, stage_override_library
from tests.e2e.cov._project5_build import (
    BUILD,
    CLANG_VERSION,
    DEFAULT_KERNELS_DIR,
    DEMO2_SRC,
    DEMO_SRC,
    KMODCOV,
    PROJECT5,
    STAMP,
    KernelColumn,
    _elf_header_table,
    _overlay,
    column_compiler_version,
    column_env,
    isa_nm,
    kernel_column,
    kernel_release,
    run_in_column,
    snapshot_tree,
    staging_on,
    tree_mount,
    tree_prepared,
)

Compiler = Literal["gcc", "clang21"]
Route = Literal["kbuild", "nokbuild"]


def compiler_version(c: "Cell") -> str:
    """What *c*'s compiler reports: the gcc of the guest's build column, or the pinned clang.

    Every build reads its compiler's own version and fails when it is not this one
    (:func:`check_compiler`).
    """
    pinned = ROUTES[c.compiler].version
    return guest_toolchain(c.guest).gcc_version if pinned is None else pinned


def check_compiler(c: "Cell", column: KernelColumn) -> None:
    """Fail unless the compiler *c* builds with reports the pinned version.

    gcc is asked the way the column's build runs it, in its image and with its
    CC word by word (``gcc-4.7 -m32``), by :func:`column_compiler_version`; clang
    is the pinned binary the no-kbuild script is given.
    """
    if c.compiler == "gcc":
        found = column_compiler_version(column)
    else:
        banner = subprocess.run(
            [str(CLANG), "--version"], check=True, capture_output=True, text=True
        ).stdout
        m = CLANG_VERSION.search(banner)
        assert m, f"{c.id}: no version in {CLANG}'s banner {banner!r}"
        found = m.group(1)
    expected = compiler_version(c)
    assert found == expected, f"{c.id}: the compiler reports {found}, not {expected}"


KERNELS_DIR = Path(ambient("OTTO_KMODCOV_KERNELS_DIR", str(DEFAULT_KERNELS_DIR)))
CLANG_ROOT = KERNELS_DIR / "clang-21"
"""Where the provisioning script unpacks the pinned clang's packages."""
CLANG = CLANG_ROOT / "usr" / "lib" / "llvm-21" / "bin" / "clang"
"""The pinned clang 21.1.8 the provisioning script unpacks."""
LLVM_COV = CLANG.parent / "llvm-cov"
"""The llvm-cov 21.1.8 beside it, which reads what clang 21 writes."""
NOKBUILD_OUT = BUILD / "nokbuild"
NOKBUILD = CHECKOUT_ROOT / "docs" / "examples" / "kmodcov-clang-nokbuild" / "build.sh"


@dataclasses.dataclass(frozen=True)
class Cell:
    """One guest and one build route."""

    guest: str
    word: int
    compiler: Compiler
    route: Route

    @property
    def id(self) -> str:
        """The name a run selects the cell by: ``kg2625-64/gcc``."""
        return f"{self.guest}/{self.compiler}"

    @property
    def column(self) -> str:
        """The matrix column this cell measures: ``kg2625-64-gcc``."""
        return f"{self.guest}-{ROUTES[self.compiler].suffix}"

    @property
    def kernel_id(self) -> str:
        """The build column whose tree the cell builds against: ``2.6.25-x86_64``."""
        return guest_toolchain(self.guest).tree_id

    @property
    def gcov(self) -> "list[str]":
        """The coverage reader for this cell's counters, as a command prefix.

        A gcc cell's is the gcov wrapper provisioning writes for the guest's build
        column, which runs that column's gcov in its image.
        """
        if self.compiler == "gcc":
            return [str(gcov_wrapper_path(self.guest, KERNELS_DIR))]
        return [str(LLVM_COV), "gcov"]

    @property
    def needs_attribution(self) -> bool:
        """Whether the cell's column stands on a clearance note (the matrix names which)."""
        return self.column in CLEARANCE


def cell(spec: str) -> Cell:
    """Parse ``<guest>/<compiler>``, or a ValueError naming what is allowed."""
    guest, _, compiler = spec.partition("/")
    guests = buildable_guests()
    if guest not in guests:
        raise ValueError(
            f"{spec!r}: {guest!r} is not a published kmodcov guest a module is built for"
            f" ({', '.join(guests)}); a kernel-gcov twin runs only the coverage-method comparison"
        )
    if compiler not in ROUTES:
        raise ValueError(f"{spec!r}: the compiler is one of {', '.join(ROUTES)}, not {compiler!r}")
    word = int(word_of(guest))
    return Cell(guest, word, compiler, ROUTES[compiler].route)  # type: ignore[arg-type]


def default_cells() -> "list[str]":
    """The gcc cells a conformance run measures when none are named: each plain image's."""
    return [f"{g}/gcc" for g in conformance_guests()]


def round_trip_cells() -> "list[str]":
    """The round-trip cells: each published debug base with its era gcc."""
    return [f"{g}/gcc" for g in round_trip_guests()]


def _names(variable: str) -> "list[str]":
    return [n.strip() for n in ambient(variable, "").split(",") if n.strip()]


def round_trips_from_env() -> "list[Cell]":
    """The round-trip cells of this run: those of the job's debug guest, or every one."""
    guests = guests_asked("round-trip")
    found = [cell(spec) for spec in round_trip_cells()]
    return found if guests is None else [c for c in found if c.guest in guests]


def cells_from_env() -> "list[Cell]":
    """``OTTO_KMODCOV_GUEST_CELLS`` as cells, in the order given.

    A debug guest's cell named here builds and runs, but its column is retired:
    the collator discards its records, so it moves nothing in the matrix.

    Unset or empty, every plain image's gcc cell and the clang cells whose tree
    the route serves (``clang_cells``): an unsupported clang route is left out,
    neither failed nor skipped. In a GitHub job, those cells of the job's plain guest.
    """
    guests = guests_asked("conformance")
    found = [cell(n) for n in _names("OTTO_KMODCOV_GUEST_CELLS") or default_cells() + clang_cells()]
    return found if guests is None else [c for c in found if c.guest in guests]


def method_guests_from_env() -> "list[str]":
    """``OTTO_KMODCOV_METHOD_GUESTS`` in the order given; unset or empty, every method guest.

    A name that is not a published kernel-gcov twin, a base guest's id included,
    is a ValueError naming the twins there are. In a GitHub job, its kernel's twin; a kernel
    that has none is an error there, since unset means every twin.
    """
    guests = guests_asked("methods")
    if guests is not None:
        return list(guests)
    allowed = method_guests()
    names = _names("OTTO_KMODCOV_METHOD_GUESTS")
    unknown = [n for n in names if n not in allowed]
    if unknown:
        raise ValueError(
            f"OTTO_KMODCOV_METHOD_GUESTS names {', '.join(unknown)}; "
            f"the method guests are {', '.join(allowed) or 'none'}"
        )
    return names or allowed


def staged_order(cells: "list[Cell]") -> "list[Cell]":
    """*cells* with every cell of one build tree back to back, each tree where it first appears.

    A guest's gcc and clang cells build against the same tree, so run together
    one staging of that tree serves both (:class:`TreeStager`); within a tree,
    and across trees, the order given is kept.
    """
    trees: "dict[str, list[Cell]]" = {}
    for c in cells:
        trees.setdefault(c.kernel_id, []).append(c)
    return [c for group in trees.values() for c in group]


def methods_pair_trees(twin: str) -> "list[str]":
    """The build trees a methods pair needs for its whole run: its base guest's, then *twin*'s."""
    return [guest_toolchain(base_guest(twin)).tree_id, guest_toolchain(twin).tree_id]


# Bounded tree staging. The dev VM cannot hold every guest's unpacked build tree
# at once, so with OTTO_KMODCOV_STAGE_TREES=1 a tree is provisioned just before
# the cells (or methods pair) that build against it and cleared once they are
# over. A tree already prepared when its stage begins was put there by hand
# (`scripts/provision_kmodcov_kernels.sh <tree id>`): it is used as found if it is
# the one this checkout pins, refused if not, and never cleared. Unset, nothing is
# provisioned or cleared and a missing tree fails its cell as it always has.

PROVISION_SCRIPT = CHECKOUT_ROOT / "scripts" / "provision_kmodcov_kernels.sh"
PROVISION_TIMEOUT_S: float = 1800
"""The bound on one script run: fetching, verifying and unpacking one tree, and
building its column's image when that image is missing too."""
STOP_GRACE_S: float = 10
"""How long a stopped script has after SIGTERM (docker's client forwards it to its
container) before its process group is killed."""
STAGE_LOCK_NAME = ".kmodcov-stage.lock"
TREE_LOCKED_EXIT = 75
"""The script's status when it gave up waiting for another run's lock on the tree (its
``LOCK_EXIT``): it did not touch the tree."""


class TreeLockedError(AssertionError):
    """Another provisioning run held the tree's lock for as long as the script waits."""


def _script_env(run: str) -> "dict[str, str]":
    env = dict(os.environ)
    env["OTTO_KMODCOV_KERNELS_DIR"] = str(KERNELS_DIR)
    env["OTTO_KMODCOV_RUN"] = run
    if ambient("OTTO_KMODCOV_NO_PULL", "") == "1":
        env["OTTO_KMODCOV_NO_PULL"] = "1"
    return env


def _kill_group(pid: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, sig)


def kernels_digest() -> str:
    """Return the kernels directory's digest, as the provisioning script's ``kernels_digest``."""
    return hashlib.sha256(str(KERNELS_DIR).encode()).hexdigest()[:12]


def run_labels(run: str) -> "list[str]":
    """Return the labels every container of script run *run* carries (``container_labels``)."""
    return [f"otto.kmodcov.kernels={kernels_digest()}", f"otto.kmodcov.run={run}"]


def _remove_run_containers(run: str) -> None:
    """``docker rm -f`` every container script run *run* started, found by its labels only.

    No docker, or none left, is no error.
    """
    filters = [arg for label in run_labels(run) for arg in ("--filter", f"label={label}")]
    with contextlib.suppress(FileNotFoundError, subprocess.TimeoutExpired):
        listed = subprocess.run(
            ["docker", "ps", "-aq", *filters],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        ids = listed.stdout.split()
        if ids:
            subprocess.run(
                ["docker", "rm", "-f", *ids], capture_output=True, timeout=60, check=False
            )


def prep_container(tree: str) -> str:
    """The name the provisioning script gives the container preparing *tree* (its
    ``prep_container``): scoped by the kernels directory, so lanes on other directories
    sharing one docker daemon never meet."""
    return f"otto-kmodcov-prep-{kernels_digest()}-{tree}"


MISSING_TREE_HINT = ", or set OTTO_KMODCOV_STAGE_TREES=1 for the lane to stage it"


def missing_tree_hint() -> str:
    """What a missing tree's message adds: the staging switch, when staging is off."""
    return "" if staging_on() else MISSING_TREE_HINT


def _stop(proc: "subprocess.Popen[str]", run: str) -> None:
    """Stop script run *run* and everything it started, its containers included."""
    _kill_group(proc.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=STOP_GRACE_S)
    _kill_group(proc.pid, signal.SIGKILL)
    proc.wait()
    # Killing docker's client leaves its container running (preparing a tree, building or
    # smoke-testing an image): every container the run started carries its labels.
    _remove_run_containers(run)


def _run_script(argv: "list[str]", tree: str) -> None:
    """Run the provisioning script for *tree*, bounded.

    The script runs in a session of its own. On the bound, or an interrupt, the
    group gets SIGTERM, then after :data:`STOP_GRACE_S` SIGKILL (a child left alive
    would hold the output pipes open and the wait would never end), and every
    container the run started is removed by its labels (:func:`run_labels`). A script that
    gave up on the tree's own lock raises :class:`TreeLockedError`.
    """
    command = " ".join([str(PROVISION_SCRIPT), *argv])
    run = f"{os.getpid()}-{tree}-{secrets.token_hex(4)}"
    with subprocess.Popen(
        [str(PROVISION_SCRIPT), *argv],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_script_env(run),
        start_new_session=True,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=PROVISION_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _stop(proc, run)
            stdout, stderr = proc.communicate()
            raise AssertionError(
                f"`{command}` did not finish within {PROVISION_TIMEOUT_S} s and was stopped\n"
                f"stdout:\n{stdout}\nstderr:\n{stderr}"
            ) from None
        except BaseException:
            _stop(proc, run)
            raise
    if proc.returncode == TREE_LOCKED_EXIT:
        raise TreeLockedError(
            f"`{command}` gave up on {KERNELS_DIR / f'.tree-{tree}.lock'}: another run is "
            f"provisioning or clearing {tree}, and this one left it alone\n"
            f"stdout:\n{stdout}\nstderr:\n{stderr}"
        )
    if proc.returncode != 0:
        raise AssertionError(
            f"`{command}` exited {proc.returncode}\nstdout:\n{stdout}\nstderr:\n{stderr}"
        )


def _tree_column(tree: str) -> "KernelColumn":
    return kernel_column(tree, kernels_dir=KERNELS_DIR, cross_kdir=Path("/nonexistent"))


def _tree_present(tree: str) -> bool:
    """Whether *tree* is there and valid: stamped, with its release file and ``modpost``.

    One that is, but is not the tree this checkout pins, is refused (:func:`tree_prepared`).
    """
    return tree_prepared(_tree_column(tree))


def _refuse_an_invalid_tree(tree: str) -> None:
    """Refuse a *tree* directory that is there but not valid: the stager did not make it.

    Provisioning would delete it and a failure would clear it, so it is left to whoever
    made it, named.
    """
    directory = _tree_column(tree).tree
    if directory.exists() or directory.is_symlink():
        raise AssertionError(
            f"{directory} exists but is not a prepared {tree} tree (no stamp, release file "
            "or scripts/mod/modpost); staging never replaces a directory it did not create: "
            "remove or finish it, then run again"
        )


def _provision_tree(tree: str) -> None:
    _run_script([tree], tree)


def _clear_tree(tree: str) -> None:
    _run_script(["--clear-trees", tree], tree)


def _try_clear(tree: str) -> "BaseException | None":
    """Clear *tree*; return what stopped it, so the caller still tries every tree."""
    try:
        _clear_tree(tree)
    except BaseException as exc:  # noqa: BLE001 - the caller raises it after the other trees
        return exc
    return None


def _note_cleanup_failure(original: BaseException, failure: BaseException) -> None:
    """Keep *original* the error that propagates; report *failure*, the clear that also failed."""
    message = f"kmodcov tree staging: clearing after the failure above also failed: {failure}"
    sys.stderr.write(message + "\n")
    if hasattr(original, "add_note"):
        original.add_note(message)


@contextlib.contextmanager
def told_to_end_cleans_up() -> "Iterator[None]":
    """Turn a SIGTERM into an interrupt while the block runs.

    ``timeout`` ends a lane that takes too long with that signal, which by itself ends Python
    on the spot: a guest would stay up on test1, and a tree in its place under the kernels.
    """

    def interrupt(signum: int, frame: object) -> None:
        raise KeyboardInterrupt("the lane was told to end")

    before = signal.signal(signal.SIGTERM, interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


class TreeStager:
    """The trees a lane holds now: switching to another cell's set clears what it no longer needs.

    One stager serves the whole lane, so cells sharing a tree (a plain guest's gcc
    and clang cells with their version controls, grouped by the collection hook)
    share one staging, and at most the trees of one cell or methods pair are staged
    at once. A methods pair's base tree is a debug tree, staged again for that
    guest's round trip. Only trees it provisioned are ever
    cleared; a tree stays recorded until its clear succeeds, and :meth:`release`
    clears the rest at the end of the run.

    Staging on, the stager holds an exclusive lock in the kernels directory from
    creation to :meth:`release`: a second staging lane there would read this
    lane's trees as found, or provision the same tree at once, so it is refused.
    """

    def __init__(self) -> None:
        self._on = staging_on()
        self._provisioned: "list[str]" = []
        self._lock: "IO[str] | None" = None
        if self._on:
            self._lock = _take_stage_lock()

    def hold(self, trees: "list[str]") -> None:
        """Make exactly *trees* the staged set (staging off, nothing happens)."""
        if not self._on:
            return
        self._clear([t for t in self._provisioned if t not in trees])
        for tree in trees:
            if tree in self._provisioned or _tree_present(tree):
                continue
            _refuse_an_invalid_tree(tree)
            # Recorded first: a provision that fails or is interrupted leaves a
            # partial tree, which is cleared now, or by release() if that fails.
            self._provisioned.append(tree)
            try:
                _provision_tree(tree)
            except TreeLockedError:
                # The other run's tree, finished or not: never this stager's to clear.
                self._provisioned.remove(tree)
                raise
            except BaseException as exc:
                try:
                    self._clear([tree])
                except BaseException as failure:  # noqa: BLE001 - reported on the original
                    _note_cleanup_failure(exc, failure)
                raise

    def release(self) -> None:
        """Clear every tree this stager provisioned, then give up the lock."""
        try:
            self._clear(list(self._provisioned))
        finally:
            if self._lock is not None:
                self._lock.close()
                self._lock = None

    def _clear(self, trees: "list[str]") -> None:
        """Clear each of *trees*, all tried, forgetting each once cleared; raise the first error."""
        failures = []
        for tree in trees:
            failure = _try_clear(tree)
            if failure is None:
                self._provisioned.remove(tree)
            else:
                failures.append(failure)
        if failures:
            raise failures[0]


def _take_stage_lock() -> "IO[str]":
    path = KERNELS_DIR / STAGE_LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise AssertionError(
            f"{path} is locked: another staging lane is using this kernels directory"
            " (one staging lane per kernels directory)"
        ) from None
    return handle


@contextlib.contextmanager
def kmodcov_tree_stage(*trees: str) -> Iterator[None]:
    """Hold *trees* (one cell's, or a methods pair's base and twin) on the dev VM for the block.

    Staging off, this does nothing. On, each absent tree is provisioned in order
    and, on leaving, on a failure or an interrupt too, the ones provisioned here
    are cleared; a tree present on entry is kept as found. A failure of the block
    stays the error raised (an interrupt stays an interrupt); a clear that also
    fails is reported beside it. After a block that passed, a failed clear fails.

    It takes the kernels directory's staging lock itself (:class:`TreeStager`), so
    it cannot be used beside a lane-wide stager on the same directory.
    """
    stager = TreeStager()
    try:
        stager.hold(list(trees))
        yield
    except BaseException as exc:
        try:
            stager.release()
        except BaseException as failure:  # noqa: BLE001 - reported on the original
            _note_cleanup_failure(exc, failure)
        raise
    stager.release()


def debugfs_symbols(undefined: "list[str]") -> "list[str]":
    """The debugfs symbols among a module's undefined ones (``nm -u``); the library has none.

    Its control files are sysfs, so it loads on a kernel built without debugfs.
    """
    return [s for s in undefined if s.startswith("debugfs_")]


def check_library(lib_ko: Path, isa: str) -> None:
    """Fail unless the built library links against no debugfs symbol, read by *isa*'s nm."""
    undefined = subprocess.run(
        [isa_nm(isa), "-u", str(lib_ko)], check=True, capture_output=True, text=True
    ).stdout.split()
    assert undefined, (
        f"nm -u listed nothing in {lib_ko}: not a module that links against the kernel"
    )
    assert debugfs_symbols(undefined) == [], f"{lib_ko} references debugfs"


# --- Symbol versions -------------------------------------------------------------
#
# A kernel built with CONFIG_MODVERSIONS checks, at load, a CRC for every symbol a
# module takes from elsewhere: the module's ``__versions`` entries against the
# exporter's CRCs. Read here off the built ``.ko`` files, in pure Python, so a cell
# checks both routes the same way and reads modules of any ISA on any build host.

_SHN_ABS = 0xFFF1
_SHN_LORESERVE = 0xFF00
_STT_SECTION = 3
_STB_WEAK = 2
_R_PC32 = 2
"""R_X86_64_PC32 and R_386_PC32 alike."""
_SHT_RELA = 4
_SHT_REL = 9
_RELOCATION_WIDTH = {
    64: {1: 8, 2: 4, 10: 4, 11: 4},  # R_X86_64_64, _PC32, _32, _32S
    32: {1: 4, 2: 4},  # R_386_32, R_386_PC32
}
"""The bytes each x86 relocation type writes, by word size."""
_VERSION_ENTRY = 64
"""``struct modversion_info``: an ``unsigned long`` CRC and the name, 64 bytes in all."""


@dataclasses.dataclass(frozen=True)
class _ElfSymbol:
    name: str
    value: int
    shndx: int
    kind: int
    bind: int


@dataclasses.dataclass(frozen=True)
class _Elf:
    data: bytes
    word: int
    sections: "dict[str, tuple[int, int]]"
    """Each section's file offset and size, by name."""
    by_index: "list[tuple[int, int]]"
    names: "list[str]"
    """Each section's name, by index."""
    symbols: "list[_ElfSymbol]"
    relocations: "dict[int, list[int]]"
    """The type of each relocation against a section, by the section's index."""

    def section(self, name: str) -> "bytes | None":
        where = self.sections.get(name)
        return None if where is None else self.data[where[0] : where[0] + where[1]]


def _read_elf(ko: Path) -> _Elf:
    """The sections and symbol table of the little-endian ELF relocatable *ko*."""
    data = ko.read_bytes()
    try:
        endian, fmt, shoff, shentsize, shnum, shstrndx = _elf_header_table(data)
    except AssertionError as exc:
        raise AssertionError(f"{ko}: {exc}") from exc
    assert endian == "<", f"{ko} is not little-endian; the cells build for x86 only"
    is64 = data[4] == 2
    header = endian + fmt
    assert shnum != 0, f"{ko} has no section headers (or more than SHN_LORESERVE of them)"
    rows = [struct.unpack_from(header, data, shoff + i * shentsize) for i in range(shnum)]
    # name, type, flags, addr, offset, size, link, info, addralign, entsize
    by_index = [(row[4], row[5]) for row in rows]
    names_at = rows[shstrndx][4]

    def text(table: int, offset: int) -> str:
        end = data.index(b"\0", table + offset)
        return data[table + offset : end].decode()

    names = [text(names_at, row[0]) for row in rows]
    sections: "dict[str, tuple[int, int]]" = {}
    for name, row in zip(names[1:], rows[1:], strict=True):
        # A name a relocatable holds twice is read at its first section; the
        # sections read here (the version and CRC tables) appear once.
        sections.setdefault(name, (row[4], row[5]))
    symbols: "list[_ElfSymbol]" = []
    for row in rows:
        if row[1] != 2:  # SHT_SYMTAB
            continue
        strings = rows[row[6]][4]
        size = 24 if is64 else 16
        for at in range(row[4] + size, row[4] + row[5], size):
            if is64:
                name, info, _, shndx, value, _ = struct.unpack_from("<IBBHQQ", data, at)
            else:
                name, value, _, info, _, shndx = struct.unpack_from("<IIIBBH", data, at)
            symbols.append(_ElfSymbol(text(strings, name), value, shndx, info & 0xF, info >> 4))
    relocations: "dict[int, list[int]]" = {}
    for row in rows:
        if row[1] not in (_SHT_RELA, _SHT_REL):
            continue
        # r_offset, then r_info, whose low 32 (ELF64) or 8 (ELF32) bits are the type.
        size = row[9] or {(True, _SHT_RELA): 24, (True, _SHT_REL): 16}.get(
            (is64, row[1]), 12 if row[1] == _SHT_RELA else 8
        )
        types = relocations.setdefault(row[7], [])
        for at in range(row[4], row[4] + row[5], size):
            if is64:
                types.append(struct.unpack_from("<Q", data, at + 8)[0] & 0xFFFFFFFF)
            else:
                types.append(struct.unpack_from("<I", data, at + 4)[0] & 0xFF)
    return _Elf(data, 64 if is64 else 32, sections, by_index, names, symbols, relocations)


def export_crcs(ko: Path) -> "dict[str, int]":
    """The CRC of each export of *ko* that has one, by symbol.

    Each is the ``__crc_<symbol>`` symbol: an absolute (``SHN_ABS``) one whose
    value is the CRC (genksyms through the linker, the kernels to 5.18 on x86, and
    the no-kbuild script's ``--defsym``), or a label in a ``__kcrctab*`` section,
    whose 32 bits there are the CRC (5.19 on). A weak undefined one is no CRC.
    """
    elf = _read_elf(ko)
    crcs: "dict[str, int]" = {}
    for s in elf.symbols:
        if not s.name.startswith("__crc_") or s.kind == _STT_SECTION:
            continue
        if s.shndx == _SHN_ABS:
            crcs[s.name.removeprefix("__crc_")] = s.value & 0xFFFFFFFF
        elif 0 < s.shndx < _SHN_LORESERVE:
            offset, _ = elf.by_index[s.shndx]
            crcs[s.name.removeprefix("__crc_")] = struct.unpack_from(
                "<I", elf.data, offset + s.value
            )[0]
    return crcs


def import_crcs(ko: Path) -> "dict[str, int]":
    """The CRC each version entry of *ko* gives a symbol it takes from elsewhere.

    The table the loader reads: the parallel ``__version_ext_crcs`` /
    ``__version_ext_names`` tables of ``CONFIG_EXTENDED_MODVERSIONS`` alone where
    the CRC one is present, otherwise ``__versions`` (64-byte entries, an
    ``unsigned long`` CRC then the name).
    """
    elf = _read_elf(ko)
    crcs: "dict[str, int]" = {}
    values, names = elf.section("__version_ext_crcs"), elf.section("__version_ext_names")
    if values is not None:
        assert names is not None, f"{ko}: __version_ext_crcs without __version_ext_names"
        assert len(values) % 4 == 0, f"{ko}: __version_ext_crcs is not a whole number of CRCs"
        # One NUL-terminated name per CRC, by position (an empty name keeps its
        # place), then at most the one NUL that ends the C string literal.
        count, listed, at = len(values) // 4, [], 0
        for _ in range(count):
            end = names.find(b"\0", at)
            assert end >= 0, f"{ko}: the extended tables hold fewer than {count} names"
            listed.append(names[at:end].decode())
            at = end + 1
        assert names[at:] in (b"", b"\0"), f"{ko}: the extended tables hold more than {count} names"
        twice = sorted({n for n in listed if n and listed.count(n) > 1})
        assert not twice, f"{ko}: the extended tables names {twice[0]} twice"
        for i, name in enumerate(listed):
            crcs[name] = struct.unpack_from("<I", values, 4 * i)[0]
        return crcs
    table = elf.section("__versions")
    if table is not None:
        for at in range(0, len(table) - _VERSION_ENTRY + 1, _VERSION_ENTRY):
            name = table[at + elf.word // 8 : at + _VERSION_ENTRY].split(b"\0", 1)[0].decode()
            crc = struct.unpack_from("<Q" if elf.word == 64 else "<I", table, at)[0]
            # A CRC is 32 bits: on a 64-bit module the word's high half must be zero.
            assert crc <= 0xFFFFFFFF, f"{ko}: the version entry for {name} is {crc:#x}"
            crcs[name] = crc
    return crcs


def crc_table_problems(ko: Path) -> "list[str]":
    """Why the loader cannot read *ko*'s export CRCs, empty when it can.

    The loader reads an export's CRC from the ``__kcrctab`` table matching its
    ``__ksymtab`` (``__kcrctab_gpl`` for ``__ksymtab_gpl``), entry for entry: each
    table must be there with exactly one entry per export. Where the CRCs are
    labels an entry is 4 bytes: a label the descriptor writes (5.19 on) must sit
    in the table of its export; relative CRCs, whose table holds PC-relative
    relocations, keep their labels elsewhere. Where they are absolute symbols
    each entry is filled by one relocation, whose type gives the entry's width
    (a word, or 4 bytes where an assembler ``.long`` stores it): the table needs
    one relocation per export, all of one width.
    """
    elf = _read_elf(ko)
    problems: "list[str]" = []
    table_of: "dict[str, str]" = {}
    # Relative CRCs (CONFIG_MODULE_REL_CRCS): each table entry is a PC-relative
    # reference to a label kept elsewhere (.rodata), so the labels may sit there.
    relative = any(
        t == _R_PC32
        for index, types in elf.relocations.items()
        if elf.names[index].startswith("__kcrctab")
        for t in types
    )
    labels = any(
        s.name.startswith("__crc_") and s.kind != _STT_SECTION and 0 < s.shndx < _SHN_LORESERVE
        for s in elf.symbols
    )
    for suffix in ("", "_gpl"):
        ksymtab, kcrctab = f"__ksymtab{suffix}", f"__kcrctab{suffix}"
        exports = [
            s.name.removeprefix("__ksymtab_")
            for s in elf.symbols
            if s.name.startswith("__ksymtab_")
            and s.kind != _STT_SECTION
            and 0 < s.shndx < _SHN_LORESERVE
            and elf.names[s.shndx] == ksymtab
        ]
        table_of.update(dict.fromkeys(exports, kcrctab))
        if not exports:
            continue
        where = elf.sections.get(kcrctab)
        if where is None:
            problems.append(f"{len(exports)} export(s) in {ksymtab} but no {kcrctab}")
            continue
        width = 4
        if not labels:
            types = elf.relocations.get(elf.names.index(kcrctab), [])
            widths = {_RELOCATION_WIDTH[elf.word].get(t) for t in types}
            if len(types) != len(exports):
                problems.append(
                    f"{kcrctab} has {len(types)} relocation(s) for {len(exports)} export(s)"
                )
                continue
            if len(widths) != 1 or None in widths:
                problems.append(f"{kcrctab} has relocations of types {sorted(set(types))}")
                continue
            width = widths.pop()
        if where[1] != width * len(exports):
            problems.append(
                f"{kcrctab} holds {where[1]} bytes, not {width * len(exports)}"
                f" ({len(exports)} export(s) of {width} bytes)"
            )
    for s in elf.symbols:
        if not s.name.startswith("__crc_") or s.kind == _STT_SECTION:
            continue
        if not 0 < s.shndx < _SHN_LORESERVE:
            continue
        symbol = s.name.removeprefix("__crc_")
        wanted = table_of.get(symbol)
        if wanted is not None and not relative and elf.names[s.shndx] != wanted:
            problems.append(f"the CRC of {symbol} sits in {elf.names[s.shndx]}, not {wanted}")
    return problems


def exported_symbols(ko: Path) -> "frozenset[str]":
    """What *ko* exports: each ``__ksymtab_<symbol>``, not the ``__ksymtab_strings`` section."""
    return frozenset(
        s.name.removeprefix("__ksymtab_")
        for s in _read_elf(ko).symbols
        if s.name.startswith("__ksymtab_")
        and s.kind != _STT_SECTION
        and s.shndx != 0
        and s.name != "__ksymtab_strings"
    )


def _undefined_symbols(ko: Path, *, weak: bool = True) -> "frozenset[str]":
    """What *ko* takes from elsewhere; with *weak* false, its weak references left out."""
    return frozenset(
        s.name
        for s in _read_elf(ko).symbols
        if s.name and s.shndx == 0 and (weak or s.bind != _STB_WEAK)
    )


def _symvers_crcs(symvers: Path) -> "dict[str, int]":
    """``<crc> <symbol> ...`` rows of a Module.symvers, in any era's columns."""
    crcs: "dict[str, int]" = {}
    for row in (line.split() for line in symvers.read_text().splitlines()):
        if len(row) < 2:
            continue
        crc = int(row[0], 16)
        assert crcs.get(row[1], crc) == crc, f"{symvers} gives {row[1]} two CRCs"
        crcs[row[1]] = crc
    return crcs


def version_mismatches(
    *,
    versioned: bool,
    library_crcs: "dict[str, int]",
    control_imports: "dict[str, int]",
    control_undefined: "frozenset[str]",
) -> "frozenset[str]":
    """The cell library's exports the other family's control takes at a different CRC.

    The control is built against a library of its own family, so on a versioned
    tree its entries for the registration symbols may carry that library's CRCs.
    The cell's library then refuses each such symbol with a ``disagrees about
    version of symbol <s>`` line followed by ``Unknown symbol <s>``. On an
    unversioned tree no version is checked: none.
    """
    if not versioned:
        return frozenset()
    return frozenset(
        s
        for s in control_undefined & library_crcs.keys()
        if control_imports.get(s) != library_crcs[s]
    )


def _expect_versions(control: "ControlBuild", lib_ko: Path, *, versioned: bool) -> "ControlBuild":
    """*control* with what the cell's library *lib_ko* refuses of it, versions included.

    On an unversioned tree the modules are not read: nothing is refused for versions.
    """
    if not versioned:
        return control
    mismatched = version_mismatches(
        versioned=versioned,
        library_crcs=export_crcs(lib_ko),
        control_imports=import_crcs(control.ko),
        control_undefined=_undefined_symbols(control.ko),
    )
    return dataclasses.replace(
        control,
        expected_unresolved=control.expected_unresolved | mismatched,
        version_mismatches=mismatched,
    )


def taken_from(consumer: Path, library: Path) -> "frozenset[str]":
    """The exports of *library* that *consumer* takes."""
    return _undefined_symbols(consumer) & exported_symbols(library)


def layout_symbol(kernel_symvers: Path) -> str:
    """The loader's layout symbol the tree's Module.symvers lists: ``module_layout`` from
    2.6.30, ``struct_module`` before."""
    return "module_layout" if "module_layout" in _symvers_crcs(kernel_symvers) else "struct_module"


# --- Version controls on the kbuild route ------------------------------------------
#
# kbuild has no switch to build a module with damaged versions, so the controls take
# the cell's built modules and rewrite their version data here, in place in a copy:
# a table is "removed" by renaming its section, which the loader finds by name (as
# ``objcopy --rename-section`` would, the way the loader table was measured), and an
# entry is removed by compacting the table and shrinking the section, so the module
# holds no entry for the symbol at all, as modpost would have written it.

_VERSION_TABLES = ("__versions", "__version_ext_crcs", "__version_ext_names")
_CRC_TABLES = ("__kcrctab", "__kcrctab_gpl")


def _section_header(data: "bytes | bytearray", index: int) -> int:
    """The file offset of section *index*'s header."""
    _, _, shoff, shentsize, _, _ = _elf_header_table(data)
    return shoff + index * shentsize


def _only_index(elf: _Elf, name: str, ko: Path) -> int:
    assert elf.names.count(name) == 1, f"{ko}: {elf.names.count(name)} sections named {name}"
    return elf.names.index(name)


def _rename_away(data: bytearray, elf: _Elf, name: str, ko: Path) -> None:
    """Rename section *name* to ``X<name[1:]>``, a name of the same length no loader reads."""
    index = _only_index(elf, name, ko)
    _, _, _, _, _, shstrndx = _elf_header_table(data)
    at = elf.by_index[shstrndx][0] + struct.unpack_from("<I", data, _section_header(data, index))[0]
    assert data[at : at + len(name)] == name.encode(), f"{ko}: {name} is not where its header says"
    # A linker may share the name's string with the tail of ``.rela<name>``, which is then
    # renamed too: harmless, as the loader pairs a relocation section by sh_info, not name.
    data[at] = ord("X")


def _resize(data: bytearray, elf: _Elf, name: str, contents: bytes, ko: Path) -> None:
    """Write *contents* at the start of section *name* and make it that long; it may only shrink."""
    index = _only_index(elf, name, ko)
    assert index not in elf.relocations, f"{ko}: {name} is relocated; it cannot be rewritten"
    offset, size = elf.by_index[index]
    assert len(contents) <= size, f"{ko}: {name} cannot grow"
    data[offset : offset + size] = contents.ljust(size, b"\0")
    at = _section_header(data, index) + (0x20 if elf.word == 64 else 0x14)
    struct.pack_into("<Q" if elf.word == 64 else "<I", data, at, len(contents))


def _wrong_crc(crc: int) -> int:
    """A CRC the exporter does not have, never zero (as the no-kbuild script's aid makes it)."""
    return (crc ^ 0xFFFFFFFF) or 1


def _extended_names(names: bytes, count: int) -> "tuple[list[str], bytes]":
    """The *count* names of an extended table, and what follows them (the literal's own NUL)."""
    listed, at = [], 0
    for _ in range(count):
        end = names.index(b"\0", at)
        listed.append(names[at:end].decode())
        at = end + 1
    return listed, names[at:]


def _edit_entry(data: bytearray, elf: _Elf, symbol: str, ko: Path, *, drop: bool) -> None:
    """Drop *symbol*'s entry from every version table *ko* has, or give it a wrong CRC."""
    found = False
    table = elf.section("__versions")
    if table is not None:
        size, rows = elf.word // 8, []
        for at in range(0, len(table) - _VERSION_ENTRY + 1, _VERSION_ENTRY):
            row = table[at : at + _VERSION_ENTRY]
            if row[size:].split(b"\0", 1)[0].decode() != symbol:
                rows.append(row)
                continue
            found = True
            if not drop:
                crc = struct.unpack_from("<Q" if size == 8 else "<I", row)[0]
                wrong = struct.pack("<Q" if size == 8 else "<I", _wrong_crc(crc))
                rows.append(wrong + row[size:])
        _resize(data, elf, "__versions", b"".join(rows), ko)
    crcs, names = elf.section("__version_ext_crcs"), elf.section("__version_ext_names")
    if crcs is not None and names is not None:
        listed, rest = _extended_names(names, len(crcs) // 4)
        values = list(struct.unpack(f"<{len(listed)}I", crcs))
        if symbol in listed:
            found = True
            i = listed.index(symbol)
            if drop:
                del listed[i], values[i]
            else:
                values[i] = _wrong_crc(values[i])
        _resize(data, elf, "__version_ext_crcs", struct.pack(f"<{len(values)}I", *values), ko)
        blob = b"".join(n.encode() + b"\0" for n in listed) + rest
        _resize(data, elf, "__version_ext_names", blob, ko)
    assert found, f"{ko}: no version entry for {symbol}"


def _rewritten(ko: Path, out: Path, edit: "Callable[[bytearray, _Elf], None]") -> Path:
    data = bytearray(ko.read_bytes())
    edit(data, _read_elf(ko))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(bytes(data))
    return out


def without_version_tables(ko: Path, out: Path) -> Path:
    """*ko* written to *out* with every symbol version table renamed away: no versions at all."""

    def edit(data: bytearray, elf: _Elf) -> None:
        present = [name for name in _VERSION_TABLES if name in elf.sections]
        assert present, f"{ko} has no version table"
        for name in present:
            _rename_away(data, elf, name, ko)

    return _rewritten(ko, out, edit)


def without_version_entry(ko: Path, symbol: str, out: Path) -> Path:
    """*ko* written to *out* with no version entry for *symbol*, in every table it has."""
    return _rewritten(ko, out, lambda data, elf: _edit_entry(data, elf, symbol, ko, drop=True))


def with_wrong_version(ko: Path, symbol: str, out: Path) -> Path:
    """*ko* written to *out* with a wrong CRC in *symbol*'s version entry, in every table."""
    return _rewritten(ko, out, lambda data, elf: _edit_entry(data, elf, symbol, ko, drop=False))


def without_export_crcs(ko: Path, out: Path) -> Path:
    """The library *ko* written to *out* with its export CRC tables renamed away."""

    def edit(data: bytearray, elf: _Elf) -> None:
        present = [name for name in _CRC_TABLES if name in elf.sections]
        assert present, f"{ko} has no CRC table"
        for name in present:
            _rename_away(data, elf, name, ko)

    return _rewritten(ko, out, edit)


def sections_named(ko: Path, names: "tuple[str, ...]") -> "dict[str, bytes]":
    """The contents of each of *names* that *ko* has a section of."""
    elf = _read_elf(ko)
    return {n: elf.section(n) or b"" for n in names if n in elf.sections}


def assert_version_controls(
    *,
    library: Path,
    consumer: Path,
    symbol: str,
    no_table: Path,
    missing: Path,
    wrong: Path,
    bare_library: Path,
) -> None:
    """Fail unless each version control has its one defect and is otherwise the cell's module.

    Read off the modules before any is loaded. *no_table* has no version table
    section at all; *missing* every entry of *consumer* but *symbol*'s; *wrong* the
    same entries, *symbol*'s alone at another CRC. *bare_library* has neither export
    CRC table, and *library*'s exports and version tables, byte for byte.
    """
    assert symbol in taken_from(consumer, library), f"{consumer} takes no {symbol} of {library}"
    imports = import_crcs(consumer)
    assert imports.get(symbol) == export_crcs(library)[symbol], f"{consumer}: {symbol}'s CRC"
    tables = sorted(sections_named(no_table, _VERSION_TABLES))
    assert not tables, f"{no_table} still has {tables}"
    others = {s: crc for s, crc in imports.items() if s != symbol}
    assert import_crcs(missing) == others, f"{missing}: not {consumer}'s entries less {symbol}'s"
    damaged = import_crcs(wrong)
    assert damaged.pop(symbol, None) not in (None, imports[symbol]), f"{wrong}: {symbol}'s CRC"
    assert damaged == others, f"{wrong}: another entry than {symbol}'s differs from {consumer}'s"
    tables = sorted(sections_named(bare_library, _CRC_TABLES))
    assert not tables, f"{bare_library} still has {tables}"
    assert exported_symbols(bare_library) == exported_symbols(library), f"{bare_library}: exports"
    assert sections_named(bare_library, _VERSION_TABLES) == sections_named(
        library, _VERSION_TABLES
    ), f"{bare_library}: its own version entries are not {library}'s"


def tree_versioned(tree: Path) -> bool:
    """Whether *tree* is configured with CONFIG_MODVERSIONS."""
    return tree_configured(tree, "CONFIG_MODVERSIONS")


def tree_configured(tree: Path, option: str) -> bool:
    """Whether *tree* is configured with *option*, as the no-kbuild script decides.

    Its .config says so, or its autoconf.h where it has no .config; a tree whose
    .config and autoconf.h disagree is refused (configured again, not prepared).
    """
    config = tree / ".config"
    autoconf = next(
        (
            path
            for path in (
                tree / "include" / "linux" / "autoconf.h",
                tree / "include" / "generated" / "autoconf.h",
            )
            if path.is_file()
        ),
        None,
    )
    in_autoconf = autoconf is not None and (
        re.search(
            rf"^#define {option} 1$",
            autoconf.read_text(errors="replace"),
            re.MULTILINE,
        )
        is not None
    )
    if not config.is_file():
        return in_autoconf
    in_config = f"{option}=y" in config.read_text(errors="replace").splitlines()
    assert autoconf is None or in_config == in_autoconf, (
        f"{config} and {autoconf} disagree about {option}; prepare the tree again"
    )
    return in_config


def assert_versions(build: "CellBuild") -> None:
    """On a versioned tree, fail unless the cell's modules carry consistent symbol versions.

    Every export of the library has a non-zero CRC (the library's ``.ko`` is read,
    so a 2.6.16 library, for which kbuild writes no Module.symvers, is read the
    same way) in the CRC table the loader reads (:func:`crc_table_problems`),
    :attr:`CellBuild.library_symvers` agrees with it where there is one, and each
    of the cell's own consumers has a version entry with exactly the library's CRC
    for every library export it takes. The library and those consumers have an
    entry for the layout symbol and every symbol they take from the kernel equal to
    the tree's Module.symvers (a weak reference the kernel does not export needs
    none). The other family's control, built against a library of its own family,
    need only have a non-zero entry for each library export it takes
    (:func:`version_mismatches` says what the cell's library makes of it).
    """
    if not build.versioned:
        return
    exports = exported_symbols(build.lib_ko)
    assert exports, f"{build.lib_ko} exports nothing"
    crcs = export_crcs(build.lib_ko)
    missing = sorted(exports - crcs.keys())
    zero = sorted(s for s in exports & crcs.keys() if crcs[s] == 0)
    assert not missing, f"{build.lib_ko}: exports without a CRC {missing}"
    assert not zero, f"{build.lib_ko}: exports with a zero CRC {zero}"
    tables = crc_table_problems(build.lib_ko)
    assert not tables, f"{build.lib_ko}: {tables}"
    assert build.kernel_symvers is not None, "a versioned cell names its tree's Module.symvers"
    kernel = _symvers_crcs(build.kernel_symvers)
    layout = layout_symbol(build.kernel_symvers)
    for ko in (build.lib_ko, build.demo_ko, build.demo2_ko):
        imports = import_crcs(ko)
        strong = _undefined_symbols(ko, weak=False) - exports
        weak = (_undefined_symbols(ko) - strong - exports) & kernel.keys()
        # A weak __crc_ reference is an export without a CRC, no import; a strong
        # one is an import like any other.
        wanted = {layout} | strong | {s for s in weak if not s.startswith("__crc_")}
        wrong = {
            s: (imports.get(s), kernel.get(s))
            for s in sorted(wanted)
            if imports.get(s) is None or imports.get(s) != kernel.get(s)
        }
        assert not wrong, f"{ko}: kernel version entries (found, the tree's) {wrong}"
    if build.library_symvers is not None:
        listed = _symvers_crcs(build.library_symvers)
        differ = {s: (listed.get(s), crcs[s]) for s in exports if listed.get(s) != crcs[s]}
        assert not differ, f"{build.library_symvers} disagrees with {build.lib_ko}: {differ}"
    for ko in (build.demo_ko, build.demo2_ko, build.control.ko):
        taken = _undefined_symbols(ko) & exports
        assert taken, f"{ko} takes nothing from {build.lib_ko}"
        imports = import_crcs(ko)
        if ko == build.control.ko:
            absent = sorted(s for s in taken if not imports.get(s))
            assert not absent, f"{ko}: no or a zero version entry for {absent}"
            continue
        wrong = {s: (imports.get(s), crcs[s]) for s in sorted(taken) if imports.get(s) != crcs[s]}
        assert not wrong, f"{ko}: version entries (found, the library's) {wrong}"


@dataclasses.dataclass(frozen=True)
class CellBuild:
    """What a cell's build left on the dev VM."""

    release: str
    vermagic: str
    lib_ko: Path
    demo_ko: Path
    demo2_ko: Path
    control: "ControlBuild"
    """The demo built by the other compiler family, which the library must refuse."""
    objects: "dict[str, dict[str, Path]]"
    """Each consumer's notes, unit by unit: the ``.gcno`` its build wrote (``<unit>.gcno``, or
    ``.tmp_<unit>.gcno`` from a versioned kbuild), whose path the unit's ``.gcda`` takes."""
    output: str
    versioned: bool
    """Whether the tree is configured with CONFIG_MODVERSIONS (:func:`assert_versions`)."""
    library_symvers: "Path | None"
    """The resident library's Module.symvers; None where the build wrote none (2.6.16)."""
    built_in: "dict[str, Path] | None" = None
    """Where each consumer was compiled, for a build whose files were moved since: its
    counter files are named by that directory. None while they lie where they were built."""
    kernel_symvers: "Path | None" = None
    """The tree's Module.symvers, which a versioned cell's kernel version entries equal."""

    @property
    def library(self) -> "ResidentLibrary":
        """The cell's library, as :func:`build_consumer` builds another consumer against it."""
        return ResidentLibrary(self.lib_ko, self.library_symvers, self.vermagic)


@dataclasses.dataclass(frozen=True)
class ResidentLibrary:
    """The library a consumer is built against: the one loaded on the guest."""

    lib_ko: Path
    """Its module; for the kbuild route its directory holds the library's sources too."""
    symvers: "Path | None"
    """Its Module.symvers, given to the no-kbuild script; None for the script's own."""
    vermagic: "str | None"
    """The kernel's version magic, passed to the no-kbuild script where the tree's names
    its compiler; None leaves the tree's string."""


@dataclasses.dataclass(frozen=True)
class BuiltConsumer:
    """One consumer :func:`build_consumer` built."""

    ko: Path
    notes: "dict[str, Path]"
    """Its units' notes (:func:`unit_notes`)."""
    output: str


@dataclasses.dataclass(frozen=True)
class CachedBuild:
    """What one cell's build leaves for another module on the same cell: copies, outside
    project5's trees, so they outlive the trees' restoring."""

    release: str
    vermagic: str
    lib_ko: Path
    demo_ko: Path
    library_symvers: "Path | None"
    kernel_symvers: "Path | None"
    """The staged tree's own, not copied: it lives as long as the tree is held."""
    versioned: bool
    output: str

    @property
    def library(self) -> ResidentLibrary:
        """The library, as :func:`build_consumer` builds another consumer against it."""
        return ResidentLibrary(self.lib_ko, self.library_symvers, self.vermagic)


class CellBuildCache:
    """Each cell's build, by column, for the session: built by whichever module runs it first.

    The conformance cells put theirs here; the version controls take it, and build
    only when the cell is not there (the module run alone, or a cell named only there).
    """

    def __init__(self) -> None:
        self.entries: "dict[str, CachedBuild]" = {}

    def get(self, column: str) -> "CachedBuild | None":
        return self.entries.get(column)

    def put(self, column: str, build: CellBuild, into: Path) -> CachedBuild:
        """Copy what a later module needs of *build* into *into*, and keep it under *column*.

        A cell built again in one session (its module repeated) keeps its first entry.
        """
        if column in self.entries:
            return self.entries[column]
        into.mkdir(parents=True, exist_ok=True)

        def kept(path: Path) -> Path:
            return Path(shutil.copy(path, into / path.name))

        entry = CachedBuild(
            release=build.release,
            vermagic=build.vermagic,
            lib_ko=kept(build.lib_ko),
            demo_ko=kept(build.demo_ko),
            library_symvers=None if build.library_symvers is None else kept(build.library_symvers),
            kernel_symvers=build.kernel_symvers,
            versioned=build.versioned,
            output=build.output,
        )
        self.entries[column] = entry
        return entry


CONFORMANCE_MODULE = "test_kmodcov_conformance_e2e.py"
"""The module whose cells build first, so the others on a tree reuse the build."""


def tree_grouped_order(keys: "list[tuple[str | None, str, bool]]") -> "list[int]":
    """The order to run items in, given each item's ``(build tree, module file name, loads in the
    module guests)``.

    The items that load their modules in the module guests (the compiler tests) come first,
    in their own order: no old-kernel guest may be started beside the module guests, and the
    compiler tests stop them when they are done. The others follow, ordered as below.

    An item of no cell has tree None. Every item of a tree runs right after the first
    item of that tree, conformance cells first (:data:`CONFORMANCE_MODULE`, whose
    builds the version controls reuse), then by collection order, so one staging of
    the tree serves both modules whatever order a shuffle collected them in. Trees
    keep the order they first appear in. Items of no tree keep their order, those
    after the first cell's item following every cell's.
    """
    in_guests = [i for i, (_, _, loads) in enumerate(keys) if loads]
    others = [i for i, (_, _, loads) in enumerate(keys) if not loads]
    trees = [keys[i][0] for i in others]
    first = next((j for j, tree in enumerate(trees) if tree is not None), len(trees))
    rank: "dict[str, int]" = {}
    for tree in trees:
        if tree is not None:
            rank.setdefault(tree, len(rank))
    grouped = sorted(
        (j for j, tree in enumerate(trees) if tree is not None),
        key=lambda j: (rank[trees[j]], keys[others[j]][1] != CONFORMANCE_MODULE, j),  # type: ignore[index]
    )
    rest = [j for j, tree in enumerate(trees) if tree is None]
    arranged = [*(j for j in rest if j < first), *grouped, *(j for j in rest if j > first)]
    return [*in_guests, *(others[j] for j in arranged)]


def unit_notes(directory: Path) -> "dict[str, Path]":
    """Each instrumented unit's ``.gcno`` in *directory*, by unit name.

    A versioned kbuild compiles ``<unit>.o`` as ``.tmp_<unit>.o`` first and renames
    only the object, so gcc's notes keep the ``.tmp_`` name; anything else writes
    ``<unit>.gcno``. A unit with both names is refused: one is left from another build.
    """
    notes: "dict[str, Path]" = {}
    for gcno in sorted(directory.glob("*.gcno")):
        unit = _object_name(gcno)
        assert unit not in notes, (
            f"{directory}: {unit} has two notes, {notes[unit].name} and {gcno.name}"
        )
        notes[unit] = gcno
    return notes


def gcda_name(notes: Path) -> str:
    """The name of the ``.gcda`` a unit's counters are written to: its object's, as its notes'."""
    return notes.name.removesuffix(".gcno") + ".gcda"


IN_PLACE_TREES = (BUILD, DEMO_SRC, DEMO2_SRC)
"""What a cell builds in: the library's ``build/`` (its ``lib``, ``nokbuild``,
``together`` and the toolchain stamp) and the two consumers' source directories."""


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
    return guest_column(c.guest, c.id)


def guest_column(guest: str, label: "str | None" = None) -> KernelColumn:
    """The build column of *guest*'s published tree, which must be prepared."""
    column = kernel_column(
        guest_toolchain(guest).tree_id, kernels_dir=KERNELS_DIR, cross_kdir=Path("/nonexistent")
    )
    assert tree_prepared(column), (
        f"{label or guest}: no prepared build tree at {column.tree}; run `{column.provision}`"
        + missing_tree_hint()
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


def check_parameters(module: Path, wanted: "tuple[str, ...]") -> None:
    """Fail unless *module* has each parameter in *wanted*, read before anything relies on one.

    3.13 and later load a module that is given a parameter it does not have, and say so in
    the log at most: nothing would be made to fail, in every round.
    """
    has = {line.partition(":")[0] for line in _modinfo("parmtype", module).splitlines()}
    missing = ", ".join(name for name in wanted if name not in has)
    assert not missing, f"{module} has no parameter {missing}"


_DEMO_IGNORE = shutil.ignore_patterns(
    "*.o", "*.ko", "*.mod*", "*.cmd", "*.gcno", "*.gcda", "Module.symvers", "modules.order", ".*"
)


def build_cell(c: Cell, scratch: Path) -> CellBuild:
    """Build the library, the demo and demo2 for *c*, and the other family's demo."""
    if c.route == "nokbuild":
        return _build_clang_cell(c, scratch)
    column = _column(c)
    release = kernel_release(column.tree)
    check_compiler(c, column)
    # A clang cell's notes are read from build/nokbuild only by that cell, which
    # rebuilds it first; removed here so no route leaves the other's output behind.
    shutil.rmtree(NOKBUILD_OUT, ignore_errors=True)
    BUILD.mkdir(parents=True, exist_ok=True)
    output = _run(
        column,
        [str(KMODCOV / "build.sh"), str(BUILD), release],
        cwd=PROJECT5,
        mounts=[BUILD, DEMO_SRC, DEMO2_SRC, tree_mount(column)],
    )
    lib = BUILD / "lib"
    library = ResidentLibrary(lib / "otto_kmodcov.ko", _written(lib / "Module.symvers"), None)
    demo = build_consumer(c, library, DEMO_SRC)
    demo2 = build_consumer(c, library, DEMO2_SRC)
    output += demo.output + demo2.output
    STAMP.write_text(c.id + "\n")
    vermagic = _modinfo("vermagic", demo.ko)
    for ko in (library.lib_ko, demo.ko, demo2.ko):
        assert _modinfo("vermagic", ko).startswith(release + " "), (ko, release)
    check_library(library.lib_ko, column.isa)
    versioned = tree_versioned(column.tree)
    control = _expect_versions(
        control_demo(c, column, scratch, vermagic=vermagic), library.lib_ko, versioned=versioned
    )
    build = CellBuild(
        release=release,
        vermagic=vermagic,
        lib_ko=library.lib_ko,
        demo_ko=demo.ko,
        demo2_ko=demo2.ko,
        control=control,
        objects={"otto_kmod_demo": demo.notes, "otto_kmod_demo2": demo2.notes},
        output=output,
        versioned=versioned,
        library_symvers=library.symvers,
        kernel_symvers=column.tree / "Module.symvers",
    )
    assert_versions(build)
    return build


def build_override_library(c: Cell, library: ResidentLibrary, scratch: Path) -> Path:
    """Build, for *c*'s guest, the library whose allocations fail on request; answer its module.

    From a copy of the committed library, out of place and by *c*'s own route, so nothing of
    the cell's build changes. Its exports are those of the cell's *library*, so the cell's
    consumers load against it: what another compiler's library exports, they do not ask for.
    """
    column = _column(c)
    release = kernel_release(column.tree)
    source = stage_override_library(KMODCOV, scratch / "override")
    build = scratch / "override_build"
    build.mkdir(parents=True, exist_ok=True)
    if c.route == "nokbuild":
        # The script builds a consumer in the same run; this one is not used.
        _nokbuild(
            c,
            column,
            DEMO2_SRC,
            _module_name(DEMO2_SRC),
            _vermagic_to_give(column, library),
            out=build,
            extra=nokbuild_options(source),
            lib=source,
        )
        ko = build / "otto_kmodcov.ko"
    else:
        _run(
            column,
            [str(source / "build.sh"), str(build), release],
            cwd=PROJECT5,
            mounts=[scratch, tree_mount(column)],
        )
        ko = build / "lib" / "otto_kmodcov.ko"
    assert _modinfo("vermagic", ko).startswith(release + " "), (ko, release)
    return ko


def _written(path: Path) -> "Path | None":
    return path if path.is_file() else None


_LIBRARY_IGNORE = shutil.ignore_patterns(
    "*.o", "*.ko", "*.mod*", "*.cmd", "Module.symvers", "modules.order", ".*"
)

TOGETHER = BUILD / "together"
"""Where a versioned 2.6.16 tree builds each consumer with the library (:func:`together_layout`)."""


def build_consumer(
    c: Cell,
    library: ResidentLibrary,
    source: Path,
    *,
    aids: "tuple[str, ...]" = (),
    out: "Path | None" = None,
) -> BuiltConsumer:
    """Build the consumer in *source* by *c*'s route against the resident *library*.

    The one builder of a cell's consumers, so each takes the resident library's
    CRCs. kbuild builds *source* in place, as a user does, against the library's
    directory (its Module.symvers, copied beside the consumer before 2.6.26); on
    a versioned 2.6.16 tree, whose modpost reads no other external module's
    symbols, it builds the consumer with a copy of the library in one invocation
    (:func:`together_layout`). The no-kbuild script builds into ``build/nokbuild``
    with the library's Module.symvers when given. *out* builds elsewhere instead
    (kbuild: a copy of *source* under it), for a consumer that must not replace
    the cell's. *aids* are the no-kbuild script's test aids (``--no-versions``,
    ``--drop-version <symbol>``, ...); kbuild has none.
    """
    column = _column(c)
    name = _module_name(source)
    if c.route == "nokbuild":
        extra = list(aids)
        if library.symvers is not None:
            extra = ["--library-symvers", str(library.symvers), *extra]
        vermagic = _vermagic_to_give(column, library)
        target = NOKBUILD_OUT if out is None else out
        output = _nokbuild(c, column, source, name, vermagic, out=target, extra=extra)
        return BuiltConsumer(target / f"{name}.ko", unit_notes(target / name), output)
    assert not aids, f"{c.id}: the kbuild route has no test aids ({' '.join(aids)})"
    lib = library.lib_ko.parent
    if out is None:
        consumer = source
        output = ""
    else:
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        consumer = out / source.name
        shutil.copytree(source, consumer, ignore=_DEMO_IGNORE)
        output = ""
    # The mounts the cell's in-place builds have always had, and *out* when given.
    mounts = [*dict.fromkeys([BUILD, DEMO_SRC, DEMO2_SRC, consumer if out is None else out])]
    mounts.append(tree_mount(column))
    if out is None:
        output += _clean_in_place(column, lib, consumer, mounts)
    if builds_together(column):
        top = (TOGETHER if out is None else out / "together") / source.name
        output += _kbuild_together(column, lib, together_layout(top, lib, consumer), mounts)
        built = top / source.name
    else:
        output += _kbuild_one(column, lib, consumer, mounts)
        built = consumer
    return BuiltConsumer(built / f"{name}.ko", unit_notes(built), output)


def builds_together(column: KernelColumn) -> bool:
    """Whether kbuild builds a consumer with the library in one invocation on *column*.

    A versioned tree whose modpost reads no other external module's symbols
    (2.6.16) does; otherwise the consumer's Makefile hands kbuild the library's
    Module.symvers, copied beside it or named by ``KBUILD_EXTRA_SYMBOLS`` as the
    tree's kbuild takes it (:func:`_kbuild_one`).
    """
    return column.external_symbols == "none" and tree_versioned(column.tree)


def _kbuild_one(column: KernelColumn, lib: Path, consumer: Path, mounts: "list[Path]") -> str:
    """Build *consumer* by its own Makefile, which hands kbuild the library's Module.symvers."""
    if column.external_symbols == "copy":
        shutil.copy(lib / "Module.symvers", consumer / "Module.symvers")
    make = ["make", "-C", str(consumer), f"KDIR={column.tree}", f"KMODCOV={lib}"]
    return _run(column, make, cwd=consumer, mounts=mounts)


def _clean_in_place(column: KernelColumn, lib: Path, directory: Path, mounts: "list[Path]") -> str:
    """Clean a consumer built in place before it is built again."""
    # gcc 4.7 writes a .gcno into an existing file without truncating it, and
    # kbuild's clean before 2.6.31 leaves .gcno files: a longer one from an
    # earlier build (the bed's own gcc) would keep its tail past the new end.
    for stale in [*directory.glob("*.gcno"), *directory.glob("*.gcda")]:
        stale.unlink()
    make = ["make", "-C", str(directory), f"KDIR={column.tree}", f"KMODCOV={lib}"]
    return _run(column, [*make, "clean"], cwd=directory, mounts=mounts)


def together_layout(top: Path, lib: Path, consumer: Path) -> Path:
    """Lay out *top* for one kbuild invocation of the library and *consumer*; answer its path.

    ``<top>/lib`` is a copy of the library's sources in *lib*, ``<top>/<name>`` a
    link to *consumer*, and ``<top>/Kbuild`` names both. The link keeps the build
    in the consumer's own directory: its objects, notes and module land there, and
    each source the notes name resolves to the committed file, which a capture
    anchors to. *top* is made afresh; the link, never its target, is removed.
    """
    if top.is_symlink() or top.is_file():
        top.unlink()
    shutil.rmtree(top, ignore_errors=True)
    top.mkdir(parents=True)
    shutil.copytree(lib, top / "lib", ignore=_LIBRARY_IGNORE)
    (top / consumer.name).symlink_to(consumer.resolve(), target_is_directory=True)
    (top / "Kbuild").write_text(f"obj-m := lib/ {consumer.name}/\n")
    return top / consumer.name


def _kbuild_argv(column: KernelColumn, module: Path, *variables: str) -> "list[str]":
    """Return the ``make`` that has *column*'s kbuild build *module* with no Makefile between.

    The compiler and the column's flags go on the command line: the kernel's own Makefile
    assigns ``CC`` and ``HOSTCC``, and only a command-line value overrides that.
    """
    env = column_env(column)
    cc = [f"CC={env['CC']}"] if "CC" in env else []
    flags = env.get("KMAKEFLAGS", "").split()
    return ["make", "-C", str(column.tree), f"M={module}", *variables, *cc, *flags, "modules"]


def _kbuild_together(column: KernelColumn, lib: Path, consumer: Path, mounts: "list[Path]") -> str:
    """Build the library and *consumer* (laid out by :func:`together_layout`) in one invocation.

    2.6.16's modpost reads only the kernel's Module.symvers for an external
    module, so a consumer built alone gets no version entry for the library's
    symbols; built in the same invocation, modpost sees the library's CRCs. The
    library built there has the CRCs of the one in *lib* (the same sources,
    compiler and tree), which is checked.
    """
    top = consumer.parent
    argv = _kbuild_argv(column, top, f"KMODCOV={top / 'lib'}")
    output = _run(column, argv, cwd=top, mounts=mounts)
    together, resident = top / "lib" / "otto_kmodcov.ko", lib / "otto_kmodcov.ko"
    assert export_crcs(together) == export_crcs(resident), (
        f"{together} and {resident} disagree on their CRCs"
    )
    return output


def _module_name(source: Path) -> str:
    """The module a consumer's Kbuild builds (its first ``obj-m``)."""
    m = re.search(r"^obj-m\s*:?=\s*(\S+)\.o\s*$", (source / "Kbuild").read_text(), re.MULTILINE)
    assert m, f"{source}/Kbuild names no module"
    return m.group(1)


def _names_compiler(column: KernelColumn) -> bool:
    """Whether the tree's version magic names its compiler, so the no-kbuild script needs it."""
    return '"gcc-"' in (column.tree / "include" / "linux" / "vermagic.h").read_text()


def _vermagic_to_give(column: KernelColumn, library: ResidentLibrary) -> "str | None":
    """The version magic a cell's no-kbuild build is given; None leaves the tree's own."""
    return library.vermagic if _names_compiler(column) else None


_FAULT_INJECTION = re.compile(
    r"^ifeq \(\$\(CONFIG_FAULT_INJECTION\),y\)\n(.*?)^endif$", re.MULTILINE | re.DOTALL
)


def fault_injection_options(tree: Path, source: Path) -> "list[str]":
    """What the no-kbuild script is told of *source*'s fault injection file.

    Nothing where *source* has none, or *tree* is a kernel without the fault injector.

    Read from the consumer's own Kbuild file, which decides it for the other route: the
    objects outside its directory are linked without coverage, and a unit's own flags stay
    that unit's. A file that names the configuration and cannot be read this way is an error:
    the demo would be built without the injection, and the two routes would differ unnoticed.
    """
    kbuild = source / "Kbuild"
    text = kbuild.read_text()
    if "CONFIG_FAULT_INJECTION" not in text:
        return []
    own = _FAULT_INJECTION.search(text)
    block = own[1] if own else ""
    asides = re.findall(r"(\S+/\S+)\.o\b", block)
    flags = re.findall(r"^CFLAGS_(\S+)\.o \+= (\S+)$", block, re.MULTILINE)
    if not asides or not flags:
        raise ValueError(
            f"{kbuild} names CONFIG_FAULT_INJECTION, but in its 'ifeq' block no "
            f"{'flag of a unit' if asides else 'object from another directory'} was found"
        )
    if not tree_configured(tree, "CONFIG_FAULT_INJECTION"):
        return []
    options: "list[str]" = []
    for aside in asides:
        options += ["--no-coverage", str(source / f"{aside}.c")]
    for unit, flag in flags:
        options += ["--cflag", f"{unit}.c:{flag}"]
    return options


def build_kernel_gcov_demo(twin: str) -> "tuple[str, str]":
    """Rebuild the demo in place for the kernel's own gcov against *twin*'s tree.

    ``OTTO_KMOD_COVERAGE=kernel`` (the demo's Kbuild) links no library, so only
    the demo's directory and the tree are mounted. Answers the tree's release
    and the build's output.
    """
    column = guest_column(twin)
    release = kernel_release(column.tree)
    mounts = [DEMO_SRC, tree_mount(column)]
    # Notes of the module method's build would be a second candidate for a unit's counters.
    for stale in [*DEMO_SRC.glob("*.gcno"), *DEMO_SRC.glob("*.gcda")]:
        stale.unlink()
    make = ["make", "-C", str(DEMO_SRC), f"KDIR={column.tree}", "OTTO_KMOD_COVERAGE=kernel"]
    output = _run(column, [*make, "clean"], cwd=DEMO_SRC, mounts=mounts)
    output += _run(column, make, cwd=DEMO_SRC, mounts=mounts)
    ko = DEMO_SRC / "otto_kmod_demo.ko"
    assert _modinfo("vermagic", ko).startswith(release + " "), (ko, release)
    assert "kmodcov" not in _modinfo("depends", ko), f"{ko} still depends on the library"
    return release, output


def build_module_in_column(guest: str, source: Path) -> str:
    """Build the plain kbuild module in *source* against *guest*'s tree, in its build column.

    The compiler and flags are the ones the cells build with; the module needs nothing of
    the library. Answers the build's output.
    """
    column = guest_column(guest)
    argv = _kbuild_argv(column, source)
    return _run(column, argv, cwd=source, mounts=[source, tree_mount(column)])


def _gcc_demo(c: Cell, column: KernelColumn, release: str, scratch: Path) -> "tuple[Path, str]":
    """The demo built with the era gcc through kbuild against *c*'s tree, out of place."""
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
    if builds_together(column):
        layout = together_layout(scratch / "gcc_together", lib, demo)
        output += _kbuild_together(column, lib, layout, mounts)
    else:
        output += _kbuild_one(column, lib, demo, mounts)
    ko = demo / "otto_kmod_demo.ko"
    assert _modinfo("vermagic", ko).startswith(release + " "), (ko, release)
    return ko, output


def _nokbuild(
    c: Cell,
    column: KernelColumn,
    source: Path,
    name: str,
    vermagic: "str | None",
    *,
    out: Path = NOKBUILD_OUT,
    extra: "list[str] | None" = None,
    lib: Path = KMODCOV,
) -> str:
    """Run the no-kbuild script for one consumer, as the reference shows a user.

    *lib* is the library's sources. The demo also gets what its Kbuild file gives it on a
    kernel with the fault injector (:func:`fault_injection_options`).
    """
    argv = [
        str(NOKBUILD),
        "--clang",
        str(CLANG),
        "--ld",
        str(CLANG.parent / "ld.lld"),
        "--kdir",
        str(column.tree),
        "--lib",
        str(lib),
        "--demo",
        str(source),
        "--name",
        name,
        "--out",
        str(out),
    ]
    if vermagic is not None:
        argv += ["--vermagic", vermagic]
    argv += [*fault_injection_options(column.tree, source), *(extra or [])]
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
    control = control_demo(c, column, scratch)
    output = control.output
    names_compiler = _names_compiler(column)
    # The reference tells a user to copy the string with modinfo from a module of
    # the kernel's own build, on the target or in its build tree. The guests'
    # published build trees hold no .ko, so there is no such module to read on
    # the build host; a module kbuild builds against the
    # same tree carries the kernel's own string (kbuild takes it from the tree's
    # vermagic.h, which names the gcc that built the kernel), the string a
    # module of the kernel's own build would carry. A 2.6.16 guest refuses any
    # other string at insmod, so every load on it checks this one.
    vermagic = _modinfo("vermagic", control.ko) if names_compiler else None
    shutil.rmtree(NOKBUILD_OUT, ignore_errors=True)
    for directory in (DEMO_SRC, DEMO2_SRC):
        # Notes of an earlier gcc build beside the sources would be a second
        # candidate for a unit's counters: none is left.
        for stale in [*directory.glob("*.gcno"), *directory.glob("*.gcda")]:
            stale.unlink()
    # Each run of the script builds the library too; neither is given a
    # Module.symvers, so each consumer takes the CRCs of the library its run built.
    library = ResidentLibrary(NOKBUILD_OUT / "otto_kmodcov.ko", None, vermagic)
    demo = build_consumer(c, library, DEMO_SRC)
    output += demo.output
    first_lib = scratch / "otto_kmodcov.first.ko"
    shutil.copy(NOKBUILD_OUT / "otto_kmodcov.ko", first_lib)
    demo2 = build_consumer(c, library, DEMO2_SRC)
    output += demo2.output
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
        demo.ko: DEMO_SRC / "otto_kmod_demo.ko",
        demo2.ko: DEMO2_SRC / "otto_kmod_demo2.ko",
    }
    for built, product in placed.items():
        product.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(built, product)
        assert _modinfo("vermagic", product).startswith(release + " "), (product, release)
    check_library(BUILD / "lib" / "otto_kmodcov.ko", column.isa)
    versioned = tree_versioned(column.tree)
    control = _expect_versions(control, BUILD / "lib" / "otto_kmodcov.ko", versioned=versioned)
    STAMP.write_text(c.id + "\n")
    build = CellBuild(
        release=release,
        vermagic=_modinfo("vermagic", DEMO_SRC / "otto_kmod_demo.ko"),
        lib_ko=BUILD / "lib" / "otto_kmodcov.ko",
        demo_ko=DEMO_SRC / "otto_kmod_demo.ko",
        demo2_ko=DEMO2_SRC / "otto_kmod_demo2.ko",
        control=control,
        objects={"otto_kmod_demo": demo.notes, "otto_kmod_demo2": demo2.notes},
        output=output,
        versioned=versioned,
        library_symvers=_written(NOKBUILD_OUT / "Module.symvers"),
        kernel_symvers=column.tree / "Module.symvers",
    )
    assert_versions(build)
    return build


@dataclasses.dataclass(frozen=True)
class ControlBuild:
    """The negative control: the demo built by the other compiler family."""

    ko: Path
    expected_unresolved: "frozenset[str]"
    """What the cell's library refuses: the coverage hooks the control's own ``nm -u``
    lists, and on a versioned tree :attr:`version_mismatches` too."""
    output: str
    version_mismatches: "frozenset[str]" = frozenset()
    """The library exports the control takes at another CRC (:func:`version_mismatches`),
    each refused with one ``disagrees about version of symbol`` line."""


_COVERAGE_HOOK = re.compile(r"^(__gcov_|__llvm_gcov_|llvm_gcda_|llvm_gcov_)")
"""gcc's runtime hooks (``__gcov_*``) and clang's (``llvm_gcda_*``, ``llvm_gcov_*``,
``__llvm_gcov_*``)."""


def coverage_hooks(nm_undefined: str) -> "frozenset[str]":
    """The coverage runtime hooks among the symbols ``nm -u`` printed."""
    names = (row.split()[-1] for row in nm_undefined.splitlines() if row.strip())
    return frozenset(n for n in names if _COVERAGE_HOOK.match(n))


_UNKNOWN_SYMBOL = re.compile(r"Unknown symbol (\S+)(?: \(err -?\d+\))?\s*$")


def unknown_symbol(line: str) -> "str | None":
    """The symbol a kernel ``Unknown symbol <name> [(err <n>)]`` line names, else None."""
    m = _UNKNOWN_SYMBOL.search(line)
    return m.group(1) if m else None


def control_demo(
    c: Cell, column: KernelColumn, scratch: Path, *, vermagic: "str | None" = None
) -> ControlBuild:
    """Build *c*'s negative control against its tree: the demo of the other compiler family.

    A clang cell's is the demo built with the era gcc through kbuild. A gcc
    cell's is the demo built with clang 21 by the no-kbuild script, given
    *vermagic*, on every tree: the control needs only a module whose coverage
    hooks the gcc library does not provide, whether or not the tree's clang
    route is recorded supported.
    """
    if c.route == "nokbuild":
        ko, output = _gcc_demo(c, column, kernel_release(column.tree), scratch)
    else:
        assert vermagic is not None, f"{c.id}: the no-kbuild control needs the tree's vermagic"
        ko, output = _nokbuild_control(c, column, vermagic, scratch)
    nm = subprocess.run(["nm", "-u", str(ko)], check=True, capture_output=True, text=True)
    hooks = coverage_hooks(nm.stdout)
    assert hooks, f"{c.id}: the control {ko} leaves no coverage hook unresolved:\n{nm.stdout}"
    return ControlBuild(ko=ko, expected_unresolved=hooks, output=output)


def _nokbuild_control(
    c: Cell, column: KernelColumn, vermagic: str, scratch: Path
) -> "tuple[Path, str]":
    """The demo built with clang 21 by the no-kbuild script, against the same tree."""
    demo = scratch / "clang_demo"
    shutil.rmtree(demo, ignore_errors=True)
    shutil.copytree(DEMO_SRC, demo, ignore=_DEMO_IGNORE)
    out = scratch / "clang_out"
    shutil.rmtree(out, ignore_errors=True)
    output = _nokbuild(c, column, demo, "otto_kmod_demo", vermagic, out=out)
    ko = out / "otto_kmod_demo.ko"
    assert ko.is_file(), f"{c.id}: the no-kbuild script wrote no {ko}"
    return ko, output


_GCOV_LINE = re.compile(r"^\s*(#####|=====|\d+|-):\s*(\d+):")


def line_counts(
    notes: "dict[str, Path]",
    gcda: "dict[str, bytes]",
    work: Path,
    gcov: "list[str]",
    src_dir: Path,
) -> "dict[str, dict[int, int]]":
    """Each unit's line counts, read by *gcov* from *gcda* (unit name -> file bytes).

    The unit's ``.gcno`` is ``notes[unit]``, from the build that made the module
    (:attr:`CellBuild.objects`), copied under the unit's own name, and its
    source from *src_dir*, the committed sources;
    *gcov* (the column's gcov through its wrapper, or ``llvm-cov gcov``) runs in *work* and
    writes ``<unit>.c.gcov``, whose executable lines carry a count (``#####`` for
    none). Neither is asked for an intermediate format.
    """
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    counts: "dict[str, dict[int, int]]" = {}
    for unit, data in gcda.items():
        shutil.copy(notes[unit], work / f"{unit}.gcno")
        (work / f"{unit}.gcda").write_bytes(data)
        # gcov 11 and 15 write no line rows for a source they cannot open (gcov 4.7
        # wrote ``/*EOF*/`` rows that still carried the counts), and a column's gcov runs
        # in its image, seeing only *work* and the directories of the absolute paths on
        # its command line. Notes that name the source by its absolute path (5.15) find
        # it through that mount; notes that name it relative (6.17) find the copy here.
        shutil.copy(src_dir / f"{unit}.c", work / f"{unit}.c")
        run = subprocess.run(
            [*gcov, "-o", ".", str(src_dir / f"{unit}.c")],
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

    Each test writes a marker line (:meth:`marker_for`) to the kernel log, then reads
    the log once: :meth:`begin` takes what stands before the marker and after the body
    :meth:`end` last read (the unload of what the previous test left loaded), and
    names the test that left the modules; what follows the marker is the new test's,
    read by :meth:`end`. One snapshot split at a marker leaves no gap between two
    reads. :meth:`close` reads what follows the last body once the cell's final
    unload has run, before the guest stops.

    A marker missing from the log means the ring wrapped past it: lines were lost, so
    the read reports that (:meth:`_wrapped`) instead of judging what is left. A marker
    line that stands more than once in a log is refused by every read (:meth:`_lines`).

    A test that predicts version diagnostics (a module the loader must refuse) hands
    them to :meth:`end`: there, and only there, exactly those lines are allowed.
    """

    def __init__(self) -> None:
        self.marker: "str | None" = None
        self.owner: "str | None" = None
        self.owner_of_last_window: "str | None" = None
        self._body: "list[str]" = []
        """The lines after the current marker that :meth:`end` read."""

    @staticmethod
    def marker_for(name: str) -> str:
        """The kernel-log line test *name* writes before its body."""
        return f"OTTO_KMODCOV_TEST {name}"

    @staticmethod
    def _lines(log: str) -> "list[str]":
        """The lines of *log*; an AssertionError where any marker line stands more than once.

        Which of two equal markers opens a stretch cannot be told, and a cut at either
        could leave the lines between them unread.
        """
        lines = log.splitlines()
        texts = (without_kernel_prefix(line) for line in lines)
        times = Counter(text for text in texts if text.startswith(KernelLogWatch.marker_for("")))
        repeated = [f"{m!r} stands {n} times" for m, n in times.items() if n > 1]
        assert not repeated, (
            f"the kernel log cannot be cut at a marker: {'; '.join(repeated)}; each test "
            "of one boot writes a marker of its own, once"
        )
        return lines

    @staticmethod
    def _after(lines: "list[str]", marker: str) -> "int | None":
        """The index after *marker*'s line; None when there is none.

        A marker line is *marker* and nothing else behind the kernel's own prefix. Any
        other line that holds its text (a fault printed onto it) stays in a window.
        """
        at = (i for i, line in enumerate(lines, 1) if without_kernel_prefix(line) == marker)
        return next(at, None)

    @staticmethod
    def tail(log: str, marker: "str | None") -> str:
        """What *log* holds after *marker*'s line, to keep and show; all of it without one."""
        lines = KernelLogWatch._lines(log)
        at = None if marker is None else KernelLogWatch._after(lines, marker)
        return "\n".join(lines[at or 0 :])

    @staticmethod
    def keep(path: Path, log: str, marker: "str | None") -> str:
        """Write :meth:`tail` to *path* and answer it; the whole *log* where it cannot be cut."""
        path.write_text(log)
        tail = KernelLogWatch.tail(log, marker)
        path.write_text(tail)
        return tail

    @staticmethod
    def _wrapped(marker: str) -> str:
        return (
            f"the kernel log wrapped past {marker!r}: lines are lost, so this stretch "
            "cannot be judged; boot the guest with a larger log buffer (log_buf_len=)"
        )

    def _since(self, lines: "list[str]") -> "list[str] | None":
        """The *lines* after the current marker, all before the first; None when it is gone."""
        if self.marker is None:
            return lines
        at = self._after(lines, self.marker)
        return None if at is None else lines[at:]

    def _after_body(self, lines: "list[str]") -> "list[str]":
        """Faults in what followed the body :meth:`end` read.

        The log only grows between two reads, so the body's lines open the stretch
        after its marker; where they do not, the whole stretch is read.
        """
        since = self._since(lines)
        if since is None:
            return [self._wrapped(str(self.marker))]
        if since[: len(self._body)] == self._body:
            since = since[len(self._body) :]
        return kernel_log_faults("\n".join(since))

    def begin(self, log: str, name: str) -> "list[str]":
        """Faults between the previous body and *name*'s marker, which *log* must hold.

        The marker is written before *log* is read; *name* owns the log from there,
        whatever the stretch before it holds.
        """
        lines = self._lines(log)
        marker = self.marker_for(name)
        at = self._after(lines, marker)
        assert at is not None, (
            f"{marker!r} was not written to the kernel log before it was read, or shares a "
            f"line with other text: {[line for line in lines if marker in line]}"
        )
        faults = self._after_body(lines[: at - 1])
        self.owner_of_last_window = self.owner
        self.marker = marker
        self.owner = name
        self._body = []
        return faults

    def end(self, log: str, expected: "tuple[str, ...] | list[str]" = ()) -> "list[str]":
        """Faults since the current test's marker, at the end of its body.

        Each *expected* line allows one line that is that diagnostic
        (:func:`~tests._fixtures.kmodcov_kernel_log.diagnostics_mismatch`); one that
        did not appear is reported as ``missing: <line>``.
        """
        self.owner_of_last_window = self.owner
        body = self._since(self._lines(log))
        if body is None:
            return [self._wrapped(str(self.marker))]
        self._body = body
        unexpected, missing = diagnostics_mismatch(kernel_log_faults("\n".join(body)), expected)
        return [*unexpected, *(f"missing: {line}" for line in missing)]

    def close(self, log: str) -> "list[str]":
        """Faults since the last body, after the cell's final unload."""
        self.owner_of_last_window = self.owner
        return self._after_body(self._lines(log))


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

    The guest's ``toolchain.gcov`` is *gcov* when given (a clang cell's counters are
    read by llvm-cov 21), else the gcov wrapper under this run's kernels directory
    (:func:`gcov_wrapper_path`), which a custom ``OTTO_KMODCOV_KERNELS_DIR`` moves.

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
        if element["name"] == guest:
            reader = gcov if gcov is not None else gcov_wrapper_path(guest, KERNELS_DIR)
            for host in element["hosts"]:
                host["toolchain"] = {**host.get("toolchain", {}), "gcov": str(reader)}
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
