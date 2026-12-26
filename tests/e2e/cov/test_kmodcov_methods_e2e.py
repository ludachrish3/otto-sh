"""otto's module coverage method against the kernel's own gcov, on a kernel-gcov twin.

    OTTO_KMODCOV_METHOD_GUESTS=kg54-64-gcov uv run pytest \\
        tests/e2e/cov/test_kmodcov_methods_e2e.py -m kmodcov -n0 --no-cov

Per twin (``OTTO_KMODCOV_METHOD_GUESTS``, read at collection; every published
twin when unset): the module method runs first, on the base guest. The cell's
gcc build leaves the library, the demo and the second consumer in project5's
trees; the base guest boots and the workload runs in three phases, one
``otto test --cov TestKmodGuest`` run and ``otto cov report`` each
(``OTTO_KMODCOV_METHODS_PHASE``: the mix; the second sequence; the unload). Every
run cleans after its fetch through the product's own reset, so each phase's store
holds only what ran since the previous fetch. Each phase's report and ``.gcda`` files, and the
kernel log, are saved under
``reports/kmodcov-guests/methods/<twin>/module/``. Only then is the demo
rebuilt in place for the kernel method (``OTTO_KMOD_COVERAGE=kernel``) and run
on the twin the same way, through the kernel product an overlay declares,
saving under ``.../kernel/``. On the twin no ``--cov-clean`` runs before the
first phase: that clean would run before ``tests/project5/tests/test_kmod_guest.py``
mounts debugfs, and with no gcov root the kernel reset fails (a missing module
tree alone would be nothing to clear). The test mounts debugfs and clears the
kernel's counters through the global reset file before it installs. The trees are kept
as found across both builds, installs, captures and reports.

At every phase each store must hold exactly that phase's expected counts, as the
guest's gcov reads them (``_kmodcov_methods.expectation_findings``), and the two
must agree counter by counter over the demo's own units
(``_kmodcov_methods.compare``).
"""

import asyncio
import dataclasses
import shutil
import sys
from pathlib import Path

import pytest

from otto import layout
from otto.coverage.store.model import CoverageStore
from otto.host.factory import create_host_from_dict
from tests._fixtures.kmodcov_matrix import base_guest
from tests._fixtures.kmodcov_toolchain import guest_toolchain
from tests._fixtures.labdata import element_for, host_data
from tests.e2e._otto_subprocess import PROJECT5, run_otto
from tests.e2e.cov._kmodcov_cells import (
    CELL_LAB,
    CELL_REPORT_LAB,
    IN_PLACE_TREES,
    build_cell,
    build_kernel_gcov_demo,
    cell,
    cell_overlay,
    method_guests_from_env,
    methods_pair_trees,
    trees_kept_as_found,
)
from tests.e2e.cov._kmodcov_guests import LAB, RESULTS_DIR, guest_session, hop_context
from tests.e2e.cov._kmodcov_methods import (
    EXCEPTIONS,
    PHASES,
    MethodsPair,
    compare,
    expectation_findings,
    gcov_release,
)
from tests.e2e.cov._project5_build import Toolchain, kernel_overlay_project, note_toolchain

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.xdist_group("kmodcov_guests"),
]

TWINS = method_guests_from_env()
METHODS_DIR = RESULTS_DIR / "methods"
DEBUGFS = "/sys/kernel/debug"
DEMO = "otto_kmod_demo"
DEMO2 = "otto_kmod_demo2"
LIB = "otto_kmodcov"


@dataclasses.dataclass(frozen=True)
class _Run:
    """One method's run on one guest: where it was saved, its image and its store."""

    release: str
    image: str
    saved: Path
    stores: "dict[str, CoverageStore]"


async def _guest_host(guest: str):
    return create_host_from_dict(
        {**host_data(guest), "term": "telnet", "transfer": "nc"},
        lab_name=LAB,
        element=element_for(guest),
    )


async def _on_guest(guest: str, *commands: str) -> "list[str]":
    """Run *commands* on *guest* over telnet, in order, whatever each one returns."""
    host = await _guest_host(guest)
    try:
        return [(await host.exec(command)).output for command in commands]
    finally:
        await host.close()


def _otto(
    argv: "list[str]", *, lab: str, xdir: Path, env: "dict[str, str]", log: Path, timeout: int
):
    result = run_otto(argv, xdir=xdir, roots=PROJECT5, lab=lab, extra_env=env, timeout=timeout)
    log.write_text(
        f"$ otto --lab {lab} {' '.join(argv)}\nexit {result.returncode}\n"
        f"{result.stdout}\n{result.stderr}"
    )
    assert result.returncode == 0, (
        f"otto --lab {lab} {' '.join(argv)} exited {result.returncode}\n"
        f"{result.stdout}\n{result.stderr}"
    )


def _capture(
    saved: Path, work: Path, overlays: "list[Path]", *, clean: bool
) -> "dict[str, CoverageStore]":
    """One ``otto test --cov`` of TestKmodGuest and its report per phase; each saved under *saved*.

    Every phase is a run of its own (``OTTO_KMODCOV_METHODS_PHASE``), and every run
    cleans after its fetch, so each fetch reads what ran since the previous one:
    the mix with the module loaded, the second sequence still loaded, and the
    unload. *clean* asks for ``--cov-clean`` before the first run only; every other
    run says ``--no-cov-clean``, since ``otto test --cov`` also cleans before a run
    by default.
    """
    ottopath = ":".join(str(p) for p in (PROJECT5, *overlays))
    stores = {}
    for phase in PHASES:
        out = saved / phase
        out.mkdir(parents=True)
        xdir = work / phase / "xdir"
        xdir.mkdir(parents=True)
        env = {"OTTOPATH": ottopath, "OTTO_KMODCOV_METHODS_PHASE": phase}
        cov_clean = "--cov-clean" if clean and phase == PHASES[0] else "--no-cov-clean"
        test = ["test", "--cov", cov_clean, "TestKmodGuest"]
        _otto(test, lab=CELL_LAB, xdir=xdir, env=env, log=out / "otto-test.log", timeout=900)
        (log_dir,) = sorted(layout.command_output_dir(xdir, "test").glob("*"))
        for gcda in log_dir.rglob("*.gcda"):
            target = out / "gcda" / gcda.relative_to(log_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(gcda, target)
        report = ["cov", "report", str(log_dir), "--dir", str(out / "report")]
        _otto(
            report,
            lab=CELL_REPORT_LAB,
            xdir=xdir,
            env=env,
            log=out / "otto-cov-report.log",
            timeout=300,
        )
        stores[phase] = CoverageStore.load(path=out / "report" / "store.json")
    return stores


def _clean_up(guest: str, saved: Path, commands: "list[str]", in_flight) -> None:
    """Read the kernel log, then run *commands* on *guest*; save what they printed.

    While *in_flight* (the body's exception) propagates, a cleanup failure is
    recorded beside the results and printed, never raised: it would replace the
    failure that matters. After a body that passed, it fails the test.
    """
    try:
        log, *said = asyncio.run(_on_guest(guest, "dmesg", *commands))
    except Exception as exc:
        if in_flight is None:
            raise
        why = f"cleanup on {guest} failed while {in_flight!r} propagated: {exc!r}\n"
        (saved / "cleanup-error.txt").write_text(why)
        sys.stderr.write(why)
        return
    (saved / "kernel.log").write_text(log)
    (saved / "cleanup.log").write_text(
        "".join(f"$ {c}\n{out}\n" for c, out in zip(commands, said, strict=True))
    )


def _fresh(directory: Path) -> Path:
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    return directory


def _module_method(base: str, saved: Path, scratch: Path) -> _Run:
    """Build the base guest's gcc cell, boot it, run the mix through the module method."""
    built = build_cell(cell(f"{base}/gcc"), scratch / "build")
    (saved / "build.log").write_text(built.output)
    overlay = cell_overlay(scratch / "overlays", base)
    with hop_context(), guest_session(base, results_dir=saved) as booted:
        unload = [f"rmmod {DEMO2}", f"rmmod {DEMO}", f"rmmod {LIB}"]
        try:
            # The first phase's fetch dumps through the library while the module is
            # loaded; the final one reads the exit routine's dump.
            stores = _capture(saved, scratch / "run", [overlay], clean=True)
        except BaseException as exc:
            _clean_up(base, saved, unload, exc)
            raise
        _clean_up(base, saved, unload, None)
    return _Run(built.release, booted.image_sha256, saved, stores)


def _kernel_method(twin: str, saved: Path, scratch: Path) -> _Run:
    """Rebuild the demo for the kernel's gcov, boot the twin, run the workload through its product.

    debugfs is mounted by TestKmodGuest before the install and stays mounted for
    the fetch and the report; whatever happened, the demo is unloaded and debugfs
    unmounted here before the guest stops.
    """
    release, output = build_kernel_gcov_demo(twin)
    (saved / "build.log").write_text(output)
    overlays = [
        cell_overlay(scratch / "overlays", twin),
        kernel_overlay_project(scratch / "kernel"),
    ]
    undo = [f"rmmod {DEMO}", f"umount {DEBUGFS}"]
    with hop_context(), guest_session(twin, results_dir=saved) as booted:
        try:
            # No --cov-clean: debugfs is not mounted until TestKmodGuest's first
            # step, so a pre-run clean finds no gcov root and fails. TestKmodGuest
            # mounts it, then clears the kernel's counters through the global
            # reset file before it installs (install_steps). The kernel method has no
            # dump step: each phase's fetch reads the live tree, and the final one the
            # counters the kernel keeps for an unloaded module (gcov_persist, on by
            # default).
            stores = _capture(saved, scratch / "run", overlays, clean=False)
        except BaseException as exc:
            _clean_up(twin, saved, undo, exc)
            raise
        _clean_up(twin, saved, undo, None)
    return _Run(release, booted.image_sha256, saved, stores)


def build_methods_pair(base: str, twin: str, scratch: Path) -> MethodsPair:
    """Run the module method on *base*, then the kernel method on *twin*; answer both stores.

    The caller keeps project5's trees as found around this whole call.
    """
    root = METHODS_DIR / twin
    module = _module_method(base, _fresh(root / "module"), scratch / "module")
    kernel = _kernel_method(twin, _fresh(root / "kernel"), scratch / "kernel")
    return MethodsPair(
        base=base,
        twin=twin,
        module_dir=module.saved,
        kernel_dir=kernel.saved,
        module=module.stores,
        kernel=kernel.stores,
        base_release=module.release,
        twin_release=kernel.release,
        base_image=module.image,
        twin_image=kernel.image,
    )


@pytest.fixture(scope="module", params=TWINS, ids=TWINS)
def kmodcov_methods_guest(request, tmp_path_factory, kmodcov_tree_stager) -> MethodsPair:
    """Both methods' stores for one twin, built and run once, outside any event loop."""
    twin = request.param
    base = base_guest(twin)
    # Both trees stay staged across the pair's whole run.
    kmodcov_tree_stager.hold(methods_pair_trees(twin))
    with trees_kept_as_found(IN_PLACE_TREES, tmp_path_factory.mktemp(f"{twin}-trees")):
        pair = build_methods_pair(base, twin, tmp_path_factory.mktemp(twin))
    for gid, release, image in (
        (base, pair.base_release, pair.base_image),
        (twin, pair.twin_release, pair.twin_image),
    ):
        note_toolchain(
            request.config,
            Toolchain(
                gid,
                {},
                compiler_version=guest_toolchain(gid).gcc_version,
                kernel_release=release,
                image_sha256=image,
            ),
        )
    return pair


def _series(release: str) -> str:
    return ".".join(release.split(".")[:2])


def test_both_methods_agree(kmodcov_methods_guest):
    """Each method counts the workload exactly at every phase, and the two agree there."""
    pair = kmodcov_methods_guest
    series = _series(pair.twin_release)
    applicable = [e for e in EXCEPTIONS if series in e.versions]
    gcov = {
        "module": gcov_release(guest_toolchain(pair.base).gcc_version),
        "kernel": gcov_release(guest_toolchain(pair.twin).gcc_version),
    }
    findings = []
    for phase in PHASES:
        findings += expectation_findings("module", phase, pair.module[phase], gcov["module"])
        findings += expectation_findings("kernel", phase, pair.kernel[phase], gcov["kernel"])
        findings += [
            f"{phase}: {f}"
            for f in compare(phase, pair.module[phase], pair.kernel[phase], applicable)
        ]
    (pair.kernel_dir.parent / "findings.txt").write_text("".join(f"{f}\n" for f in findings))
    assert findings == [], f"{pair.twin}: the methods disagree:\n" + "\n".join(findings)
