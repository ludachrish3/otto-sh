"""One build per guest for all of a lane's boots, with nothing built and no bed."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.cov import _kmodcov_lane_boot as boot
from tests.e2e.cov._kmodcov_cells import CellBuild
from tests.e2e.cov._kmodcov_session import COV, DEMO, Guest

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic


@pytest.fixture
def built(monkeypatch, tmp_path):
    """A stand-in for the cell build, in a tree that is cleared behind it; how often it ran."""
    calls: "list[str]" = []
    tree = tmp_path / "tree" / "demo"

    def build_cell(c, scratch):
        calls.append(c.guest)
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

    def get(guest: str, scratch: str, *, idle: bool = False):
        c = SimpleNamespace(guest=guest, kernel_id=guest)
        stager = SimpleNamespace(hold=lambda ids: None)
        return boot._guest_build(c, tmp_path / scratch, stager, idle=idle, override=False)

    return SimpleNamespace(calls=calls, tree=tree, get=get)


def test_a_guest_is_built_once_for_all_its_boots(built):
    first = built.get("kg54-64", "one")
    assert built.get("kg54-64", "two") is first
    assert built.get("kg44-64", "three") is not first
    assert built.calls == ["kg54-64", "kg44-64"]
    # A build without the extra modules does not serve a lane that needs them.
    assert built.get("kg54-64", "four", idle=True).idle == [Path("kg54-64")]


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
