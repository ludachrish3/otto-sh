"""The guest cells of the kmodcov conformance suite: which ones a run measures, how each builds.

A cell is one published base guest (``tests/e2e/cov/_kmodcov_guests.py``) and
one build route (``tests/_fixtures/kmodcov_routes.py``): the guest kernel's era
gcc through kbuild (``gcc``) or clang 21 without kbuild (``clang21``). A guest's
kernel-gcov twin is no cell: it runs only the coverage-method comparison.
``OTTO_KMODCOV_GUEST_CELLS`` names the cells as ``<guest>/<compiler>``
(``kg2625-64/gcc``); the matrix column a cell measures is ``<guest>-gcc`` or
``<guest>-clang`` (``tests/_fixtures/kmodcov_matrix.py``).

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

Those trees are shared: the bed e2es build an AArch64 kernel-module half there
for the bed's hosts, and the kernel-build columns check the demo's tree reads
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
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Literal

from tests._ambient_env import ambient
from tests._fixtures.kmodcov_guests import (
    word_of,
)
from tests._fixtures.kmodcov_kernel_log import kernel_log_faults
from tests._fixtures.kmodcov_matrix import CLEARANCE, base_guest
from tests._fixtures.kmodcov_routes import ROUTES, clang_cells, method_guests, module_guests
from tests._fixtures.kmodcov_toolchain import gcov_wrapper_path, guest_toolchain
from tests._fixtures.labdata import tech1_document
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov._project5_build import (
    BUILD,
    DEFAULT_KERNELS_DIR,
    DEMO2_SRC,
    DEMO_SRC,
    KMODCOV,
    PROJECT5,
    STAMP,
    KernelColumn,
    _overlay,
    column_compiler_version,
    column_env,
    isa_nm,
    kernel_column,
    kernel_release,
    run_in_column,
    snapshot_tree,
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


_CLANG_VERSION = re.compile(r"clang version (\d+\.\d+\.\d+)")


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
        m = _CLANG_VERSION.search(banner)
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
    guests = module_guests()
    if guest not in guests:
        raise ValueError(
            f"{spec!r}: {guest!r} is not a published kmodcov base guest ({', '.join(guests)});"
            " a kernel-gcov twin runs only the coverage-method comparison"
        )
    if compiler not in ROUTES:
        raise ValueError(f"{spec!r}: the compiler is one of {', '.join(ROUTES)}, not {compiler!r}")
    word = int(word_of(guest))
    return Cell(guest, word, compiler, ROUTES[compiler].route)  # type: ignore[arg-type]


def default_cells() -> "list[str]":
    """The cells a run measures when none are named: each published base guest's gcc cell."""
    return [f"{g}/gcc" for g in module_guests()]


def _names(variable: str) -> "list[str]":
    return [n.strip() for n in ambient(variable, "").split(",") if n.strip()]


def cells_from_env() -> "list[Cell]":
    """``OTTO_KMODCOV_GUEST_CELLS`` as cells, in the order given.

    Unset or empty, every gcc cell and the clang cells whose tree the route
    serves (``clang_cells``): an unsupported clang route is left out, neither
    failed nor skipped.
    """
    return [cell(n) for n in _names("OTTO_KMODCOV_GUEST_CELLS") or default_cells() + clang_cells()]


def method_guests_from_env() -> "list[str]":
    """``OTTO_KMODCOV_METHOD_GUESTS`` in the order given; unset or empty, every method guest.

    A name that is not a published kernel-gcov twin, a base guest's id included,
    is a ValueError naming the twins there are.
    """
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
# (`scripts/provision_kmodcov_kernels.sh <tree id>`): it is used as found and
# never cleared. Unset, nothing is provisioned or cleared and a missing tree
# fails its cell as it always has.

PROVISION_SCRIPT = CHECKOUT_ROOT / "scripts" / "provision_kmodcov_kernels.sh"
PROVISION_TIMEOUT_S: float = 1800
"""The bound on one script run: fetching, verifying and unpacking one tree, and
building its column's image when that image is missing too."""
STOP_GRACE_S: float = 10
"""How long a stopped script has after SIGTERM (docker's client forwards it to its
container) before its process group is killed."""
STAGE_LOCK_NAME = ".kmodcov-stage.lock"


def staging_on() -> bool:
    """Whether this run stages guest trees (``OTTO_KMODCOV_STAGE_TREES=1``)."""
    return ambient("OTTO_KMODCOV_STAGE_TREES", "") == "1"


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
    container the run started is removed by its labels (:func:`run_labels`).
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
    if proc.returncode != 0:
        raise AssertionError(
            f"`{command}` exited {proc.returncode}\nstdout:\n{stdout}\nstderr:\n{stderr}"
        )


def _tree_column(tree: str) -> "KernelColumn":
    return kernel_column(tree, kernels_dir=KERNELS_DIR, cross_kdir=Path("/nonexistent"))


def _tree_present(tree: str) -> bool:
    """Whether *tree* is there and valid: stamped, with its release file and ``modpost``."""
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


class TreeStager:
    """The trees a lane holds now: switching to another cell's set clears what it no longer needs.

    One stager serves the whole lane, so cells sharing a tree (a guest's gcc and
    clang cells, then its methods pair) share one staging, and at most the trees
    of one cell or pair are staged at once. Only trees it provisioned are ever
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


_DEMO_IGNORE = shutil.ignore_patterns(
    "*.o", "*.ko", "*.mod*", "*.cmd", "*.gcno", "*.gcda", "Module.symvers", "modules.order", ".*"
)


def build_cell(c: Cell, scratch: Path) -> CellBuild:
    """Build the library, the demo and demo2 for *c*, and the other family's demo."""
    if c.compiler != "gcc":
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
    check_library(lib / "otto_kmodcov.ko", column.isa)
    return CellBuild(
        release=release,
        vermagic=vermagic,
        lib_ko=lib / "otto_kmodcov.ko",
        demo_ko=demo_ko,
        demo2_ko=DEMO2_SRC / "otto_kmod_demo2.ko",
        control=control_demo(c, column, scratch, vermagic=vermagic),
        objects={"otto_kmod_demo": DEMO_SRC, "otto_kmod_demo2": DEMO2_SRC},
        output=output,
    )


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

    ``make -C <tree> M=<source> modules`` with the column's environment, as the
    cells build; the module needs nothing of the library. Answers the build's output.
    """
    column = guest_column(guest)
    return _run(
        column,
        ["make", "-C", str(column.tree), f"M={source}", "modules"],
        cwd=source,
        mounts=[source, tree_mount(column)],
    )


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
    control = control_demo(c, column, scratch)
    output = control.output
    names_compiler = '"gcc-"' in (column.tree / "include" / "linux" / "vermagic.h").read_text()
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
    check_library(BUILD / "lib" / "otto_kmodcov.ko", column.isa)
    STAMP.write_text(c.id + "\n")
    return CellBuild(
        release=release,
        vermagic=_modinfo("vermagic", DEMO_SRC / "otto_kmod_demo.ko"),
        lib_ko=BUILD / "lib" / "otto_kmodcov.ko",
        demo_ko=DEMO_SRC / "otto_kmod_demo.ko",
        demo2_ko=DEMO2_SRC / "otto_kmod_demo2.ko",
        control=control,
        objects={
            "otto_kmod_demo": NOKBUILD_OUT / "otto_kmod_demo",
            "otto_kmod_demo2": NOKBUILD_OUT / "otto_kmod_demo2",
        },
        output=output,
    )


@dataclasses.dataclass(frozen=True)
class ControlBuild:
    """The negative control: the demo built by the other compiler family."""

    ko: Path
    expected_unresolved: "frozenset[str]"
    """The coverage hooks the control's own ``nm -u`` lists: what the library refuses."""
    output: str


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
    if c.compiler != "gcc":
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
        done = subprocess.run(argv, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        raise AssertionError(
            f"{c.id}: the clang demo did not build (exit {exc.returncode})\n"
            f"stdout:\n{exc.stdout}\nstderr:\n{exc.stderr}"
        ) from exc
    ko = out / "otto_kmod_demo.ko"
    assert ko.is_file(), f"{c.id}: the no-kbuild script wrote no {ko}"
    return ko, f"$ {' '.join(argv)}\n{done.stdout}{done.stderr}"


_GCOV_LINE = re.compile(r"^\s*(#####|=====|\d+|-):\s*(\d+):")


def line_counts(
    gcno_dir: Path, gcda: "dict[str, bytes]", work: Path, gcov: "list[str]", src_dir: Path
) -> "dict[str, dict[int, int]]":
    """Each unit's line counts, read by *gcov* from *gcda* (unit name -> file bytes).

    The unit's ``.gcno`` is taken from *gcno_dir*, the build that made the module, and its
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
        shutil.copy(gcno_dir / f"{unit}.gcno", work / f"{unit}.gcno")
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
