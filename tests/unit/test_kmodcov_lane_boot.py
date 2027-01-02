"""One build per guest and compiler for all of a lane's boots, with nothing built and no bed."""

import asyncio
import contextlib
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.cov import _kmodcov_lane_boot as boot
from tests.e2e.cov import _kmodcov_lane_records as records
from tests.e2e.cov import _project5_build as build
from tests.e2e.cov._kmodcov_cells import CellBuild, cell
from tests.e2e.cov._kmodcov_lanes import ChaosCase, ControlKey, StabilityCase
from tests.e2e.cov._kmodcov_session import COV, DEMO, Guest

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic


@pytest.fixture
def built(monkeypatch, tmp_path):
    """A stand-in for the cell build, in a tree that is cleared behind it; how often it ran."""
    calls: "list[str]" = []
    tree = tmp_path / "tree" / "demo"

    def build_cell(c, scratch):
        calls.append(c.guest if c.compiler == "gcc" else f"{c.guest}/{c.compiler}")
        tree.mkdir(parents=True, exist_ok=True)

        def file(name: str) -> Path:
            (tree / name).write_text(f"{name} for {c.guest}")
            return tree / name

        return CellBuild(
            release="5.4",
            vermagic="5.4 SMP",
            lib_ko=file("otto_kmodcov.ko"),
            demo_ko=file("otto_kmod_demo.ko"),
            demo2_ko=file("otto_kmod_demo2.ko"),
            control=None,  # type: ignore[arg-type]
            objects={DEMO: {"demo_main": file(".tmp_demo_main.gcno")}},
            output="built",
            versioned=False,
            library_symvers=None,
        )

    class _Cleared:
        def __init__(self, *args):
            pass

        def __enter__(self):
            pass

        def __exit__(self, *exc):
            for path in tree.iterdir():
                path.unlink()

    monkeypatch.setattr(boot, "build_cell", build_cell)
    monkeypatch.setattr(boot, "trees_kept_as_found", _Cleared)
    monkeypatch.setattr(boot, "build_idle_modules", lambda guest, scratch: [Path(guest)])
    monkeypatch.setattr(boot, "_BUILDS", {})

    monkeypatch.setattr(
        boot, "build_override_library", lambda c, library, scratch: (c.compiler, library)
    )

    def get(
        guest: str,
        scratch: str,
        *,
        idle: bool = False,
        compiler: str = "gcc",
        override: bool = False,
    ):
        c = SimpleNamespace(guest=guest, kernel_id=guest, compiler=compiler)
        stager = SimpleNamespace(hold=lambda ids: None)
        return boot._guest_build(c, tmp_path / scratch, stager, idle=idle, override=override)

    return SimpleNamespace(calls=calls, tree=tree, get=get)


def test_a_guest_is_built_once_for_all_its_boots(built):
    first = built.get("kg54-64", "one")
    assert built.get("kg54-64", "two") is first
    assert built.get("kg44-64", "three") is not first
    assert built.calls == ["kg54-64", "kg44-64"]
    # A build without the extra modules does not serve a lane that needs them.
    assert built.get("kg54-64", "four", idle=True).idle == [Path("kg54-64")]


def test_two_compilers_never_share_a_build(built):
    with_gcc = built.get("kg54-64", "one")
    with_clang = built.get("kg54-64", "two", compiler="clang21")
    assert with_clang is not with_gcc
    assert built.get("kg54-64", "three", compiler="clang21") is with_clang
    assert built.calls == ["kg54-64", "kg54-64/clang21"]


@pytest.mark.parametrize("compiler", ["gcc", "clang21"])
def test_the_override_library_is_built_with_the_modules_own_compiler(built, compiler):
    """The modules of one compiler do not load against the library of the other."""
    made = built.get("kg2616-32", "one", compiler=compiler, override=True)
    with_what, library = made.override
    assert with_what == compiler
    assert library.vermagic == made.cell.vermagic


GCC_4_7_3 = Path(__file__).parent / "fixtures" / "kmodcov_2616_i386"
"""Modules the gcc of the 2.6.16 i386 tree built."""


@pytest.fixture
def node() -> SimpleNamespace:
    """A stand-in for the test whose record the lane writes."""
    return SimpleNamespace(stash=pytest.Stash())


def _judge(node: SimpleNamespace, compiler: str, resolved: str) -> None:
    """Judge the gcc-built modules for a case of *compiler* whose cell is *resolved*."""
    lib, demo = GCC_4_7_3 / "otto_kmodcov.ko", GCC_4_7_3 / "otto_kmod_demo.ko"
    modules = SimpleNamespace(
        cell=SimpleNamespace(lib_ko=lib, demo_ko=demo, demo2_ko=demo), override=None
    )
    case = StabilityCase("kg2616-32", 1, 300, compiler, "ordinary")
    boot._note_the_compiler(node, case, cell(resolved), modules)  # type: ignore[arg-type]


def test_the_record_names_the_compiler_the_modules_were_built_with(node):
    _judge(node, "gcc", "kg2616-32/gcc")
    assert node.stash[records._FACTS] == {"compiler": "gcc 4.7.3", "route": "kbuild"}


@pytest.mark.parametrize("resolved", ["kg2616-32/clang21", "kg2616-32/gcc"])
def test_modules_of_another_compiler_than_the_case_names_fail(node, resolved):
    """Also where the cell was resolved to that other compiler, as the modules then agree with."""
    with pytest.raises(AssertionError, match=r"built by gcc 4\.7\.3, not by clang 21\.1\.8"):
        _judge(node, "clang21", resolved)
    assert node.stash[records._FACTS]["compiler"] == "gcc 4.7.3"


@pytest.fixture
def lane(monkeypatch, tmp_path, built, node):
    """``lane_boot`` itself, with stand-ins for the build and the guest."""
    said = SimpleNamespace(built=built.calls, booted=[], named={}, pushed=[])

    def readelf(ko: Path, *flags: str) -> str:
        return said.named.get(ko.name, said.names)

    @contextlib.contextmanager
    def guest_session(guest, *, results_dir):
        said.booted.append(guest)
        yield SimpleNamespace(image_sha256="0" * 64)

    async def prepare(session, kos) -> str:
        return "5.4.302"

    monkeypatch.setattr(build, "_readelf", readelf)
    monkeypatch.setattr(boot, "NIGHTLY_DIR", tmp_path / "nightly")
    monkeypatch.setattr(boot.guests, "hop_context", contextlib.nullcontext)
    monkeypatch.setattr(boot.guests, "guest_session", guest_session)
    monkeypatch.setattr(boot, "_how_it_runs", lambda guest: {})
    monkeypatch.setattr(boot, "prepare", prepare)

    async def push_override(session, ko) -> None:
        said.pushed.append(ko.name)

    monkeypatch.setattr(boot, "_push_override", push_override)
    monkeypatch.setattr(
        boot, "build_override_library", lambda c, library, scratch: scratch / "overriding.ko"
    )

    def run(case, *, override: bool = False) -> "dict[str, object]":
        request = SimpleNamespace(node=node)
        stager = SimpleNamespace(hold=lambda ids: None)
        with boot.lane_boot(
            request,  # type: ignore[arg-type]
            case,
            tmp_path / "s",
            stager,  # type: ignore[arg-type]
            report="progress",
            override=override,
        ):
            return node.stash[records._FACTS]

    said.run = run
    return said


GCC_9_5_0 = "GCC: (GNU) 9.5.0"
CLANG_21 = "Ubuntu clang version 21.1.8 (++20251221032922)"


@pytest.mark.parametrize(
    "case",
    [
        StabilityCase("kg54-64", 1, 300, "clang21", "ordinary"),
        ControlKey("kg54-64", "clang21", 300, "ordinary"),
        ChaosCase("kg54-64", "writers", "clang21"),
    ],
    ids=lambda case: type(case).__name__,
)
def test_a_lane_builds_and_boots_what_its_case_names(lane, case):
    lane.names = CLANG_21
    noted = lane.run(case)
    assert lane.built == ["kg54-64/clang21"]
    assert lane.booted == ["kg54-64"]
    assert (noted["compiler"], noted["route"]) == ("clang 21.1.8", "nokbuild")


@pytest.mark.parametrize(
    "others",
    [
        pytest.param(["otto_kmodcov.ko", "otto_kmod_demo.ko", "otto_kmod_demo2.ko"], id="all"),
        pytest.param(["otto_kmodcov.ko"], id="the-library"),
        pytest.param(["otto_kmod_demo.ko"], id="the-first-consumer"),
        pytest.param(["otto_kmod_demo2.ko"], id="the-second-consumer"),
    ],
)
def test_no_guest_is_booted_for_modules_of_another_compiler(lane, others):
    lane.names = CLANG_21
    lane.named = dict.fromkeys(others, GCC_9_5_0)
    with pytest.raises(AssertionError, match=r"gcc 9\.5\.0"):
        lane.run(StabilityCase("kg54-64", 1, 300, "clang21", "ordinary"))
    assert lane.built == ["kg54-64/clang21"]
    assert lane.booted == []


def test_the_library_that_fails_allocations_is_of_the_same_compiler_too(lane):
    case = ChaosCase("kg54-64", "allocation-failure", "clang21")
    lane.names = CLANG_21
    lane.run(case, override=True)
    assert lane.pushed == ["overriding.ko"]
    lane.named = {"overriding.ko": CLANG_21.replace("21.1.8", "21.1.7")}
    with pytest.raises(AssertionError, match=r"overriding\.ko were built by more than one"):
        lane.run(case, override=True)
    assert lane.booted == ["kg54-64"]


EPYC = "AMD EPYC 7763 64-Core Processor"


@pytest.mark.parametrize(
    ("lscpu", "processor"),
    [
        (f"Vendor ID: X\nModel name:            {EPYC}\nModel: 1\n", EPYC),
        # One line for each kind of core; the record has room for one.
        (f"Model name:   {EPYC}\nModel: 1\nModel name:   Cortex-A55\nModel: 2\n", EPYC),
        ("Model name:   -\n", None),
        ("Architecture: aarch64\n", None),
    ],
)
@pytest.mark.parametrize("accelerator", ["kvm", "tcg"])
def test_how_a_guest_runs_is_asked_of_the_machine_that_runs_it(
    monkeypatch, tmp_path, lscpu, processor, accelerator
):
    """The real command, with stand-ins for what it asks; a shell stands in for QEMU."""
    argv = "qemu -enable-kvm" if accelerator == "kvm" else "qemu -accel tcg"
    for name, body in {
        "uname": "echo x86_64",
        "lscpu": f"cat <<'EOF'\n{lscpu}EOF",
        "systemctl": "echo self",
        "tr": f"echo '{argv}'",
    }.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n")
        (tmp_path / name).chmod(0o755)

    def hop(command: str) -> "tuple[int, str]":
        done = subprocess.run(
            ["sh", "-c", command],
            env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, done.stdout

    monkeypatch.setattr(boot.guests, "_hop", hop)
    found = boot._how_it_runs("kg54-64")
    assert found["accelerator"] == accelerator
    assert found["host_arch"] == "x86_64"
    assert found["processor"] == processor


def test_the_kept_build_outlives_the_tree_it_was_made_in(built):
    kept = built.get("kg54-64", "one").cell
    built.get("kg44-64", "two")
    assert kept.demo_ko.read_text() == "otto_kmod_demo.ko for kg54-64"
    assert kept.objects[DEMO]["demo_main"].read_text() == ".tmp_demo_main.gcno for kg54-64"


def test_a_counter_file_is_named_by_where_the_unit_was_compiled(built):
    """The compiler baked that directory into the module; where the notes lie now is ours."""
    session = SimpleNamespace(build=built.get("kg54-64", "one").cell)
    guest = Guest(session, None, "m")  # type: ignore[arg-type]
    assert guest.gcda_path(DEMO, "demo_main") == f"{COV[DEMO]}{built.tree}/.tmp_demo_main.gcda"


LEAK = "unreferenced object 0xffff880019359180 (size 80):"
SAYS_SO = "kmemleak: 1 new suspected memory leaks (see /sys/kernel/debug/kmemleak)\n"


@pytest.fixture(autouse=True)
def paused(monkeypatch) -> "list[float]":
    """Every pause made on this machine, none of which takes any time here."""
    made: "list[float]" = []

    async def sleep(seconds: float) -> None:
        made.append(seconds)

    monkeypatch.setattr(boot.asyncio, "sleep", sleep)
    return made


class _DetectorGuest:
    """A guest that answers the leak detector's requests, and notes every command."""

    def __init__(self, lost: str, log: str) -> None:
        self.lost, self.log = lost, log
        self.asked: "list[str]" = []

    async def ok(self, cmd: str, timeout: "float | None" = None) -> str:
        self.asked.append(cmd)
        if cmd.startswith("cat /sys/kernel/debug/kmemleak"):
            return self.lost
        if cmd.startswith("echo clear"):
            self.lost = ""
        return self.log if cmd == "dmesg -c" else ""

    async def sh(self, cmd: str) -> "tuple[int, str]":
        return 0, await self.ok(cmd)


def _forget(tmp_path: Path, guest: _DetectorGuest, *, detector: bool = True) -> None:
    lane = SimpleNamespace(checks=SimpleNamespace(leak_detector=detector), out_dir=tmp_path)
    asyncio.run(boot.forget_earlier_losses(lane, guest))  # type: ignore[arg-type]


def test_what_was_lost_before_the_library_is_recorded_and_left_out_later(tmp_path):
    guest = _DetectorGuest(LEAK, SAYS_SO)
    _forget(tmp_path, guest)
    assert (tmp_path / "lost-before-the-library.txt").read_text() == f"{LEAK}\n"
    assert (tmp_path / "log-before-the-library.txt").read_text() == SAYS_SO
    assert asyncio.run(boot.leak_report(guest)) == ""  # type: ignore[arg-type]
    # Only what a scan has reported can be cleared.
    detector = [c.split()[1] for c in guest.asked if c.startswith("echo")]
    assert detector == ["scan", "scan", "clear", "scan", "scan"]


def test_a_report_at_the_end_of_a_boot_clears_nothing(tmp_path):
    guest = _DetectorGuest(LEAK, "")
    assert asyncio.run(boot.leak_report(guest)) == LEAK  # type: ignore[arg-type]
    assert "echo clear > /sys/kernel/debug/kmemleak" not in guest.asked


def test_the_pause_between_two_scans_starts_no_process_on_the_guest(paused):
    """A ``sleep`` there ended just before the second scan, which then named its credentials."""
    guest = _DetectorGuest("", "")
    asyncio.run(boot.leak_report(guest))  # type: ignore[arg-type]
    assert paused == [boot.LEAK_SCAN_PAUSE_S]
    assert not [c for c in guest.asked if "sleep" in c]


def test_another_fault_before_the_library_still_fails(tmp_path):
    guest = _DetectorGuest(LEAK, SAYS_SO + "BUG: unable to handle kernel paging request\n")
    with pytest.raises(AssertionError, match="unable to handle"):
        _forget(tmp_path, guest)


@pytest.mark.parametrize(("lost", "detector"), [("", True), (LEAK, False)])
def test_a_boot_that_lost_nothing_keeps_its_kernel_log(tmp_path, lost, detector):
    guest = _DetectorGuest(lost, SAYS_SO)
    _forget(tmp_path, guest, detector=detector)
    assert "dmesg -c" not in guest.asked
    assert list(tmp_path.iterdir()) == []
    assert bool(guest.asked) is detector
