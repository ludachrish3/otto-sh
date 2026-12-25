"""scripts/bed/guests/_lib.sh: the one rule for when a guest restarts, driven through both scripts.

The BusyBox script and the Zephyr script decide a restart through the same functions; each case
below is given to both with the same input, and a script that decided it for itself would answer
one of them differently. What each script writes and the details of its guests are tested beside
each script (``test_bed_guest_busybox``, ``test_bed_guest_zephyr``).
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from scripts.build_busybox_guest_images import GUEST_TABLE
from tests.unit.scripts._bed_guest_harness import GuestBed, GuestScriptBed, restarts
from tests.unit.scripts._zephyr_guest_harness import GUESTS, ZephyrGuestBed

pytestmark = pytest.mark.interpreter_agnostic


@dataclass
class Case:
    """A bed with guests, the units they run, and what the case's script calls its two verbs."""

    bed: GuestScriptBed
    units: "list[str]"
    install: str
    start: str
    index: int
    """Which guest a case edits."""
    record: "Callable[[int], Path]"
    """Where the record of the guest at an index is."""

    def unit_file(self) -> Path:
        return self.bed.root / "etc/systemd/system" / self.units[self.index]

    def converge(self, **env: str):
        return (
            self.bed.run_guest(self.install, **env),
            self.bed.run_guest(self.start, **env),
        )

    def restart_call(self) -> str:
        return f"systemctl restart {self.units[self.index]}"


def _busybox(tmp_path: Path) -> Case:
    bed = GuestBed(tmp_path)
    bed.seed()
    units = [f"busybox-qemu-{guest.version}.service" for guest in GUEST_TABLE]
    versions = [guest.version for guest in GUEST_TABLE]
    return Case(bed, units, "install", "start", 2, lambda i: bed.bed / f"started-{versions[i]}")


def _zephyr(tmp_path: Path) -> Case:
    bed = ZephyrGuestBed(tmp_path)
    bed.prepare()
    units = [f"zephyr-qemu-{guest['unit']}.service" for guest in GUESTS]
    return Case(
        bed, units, "install-guests", "start-guests", 2, lambda i: bed.record(GUESTS[i]["unit"])
    )


@pytest.fixture(params=[_busybox, _zephyr], ids=["busybox", "zephyr"])
def case(request, tmp_path) -> Case:
    found = request.param(tmp_path)
    install, start = found.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert restarts(start) == found.units, "a first start restarts every guest"
    return found


def test_a_second_run_restarts_nothing_loads_nothing_and_writes_nothing(case):
    before = case.bed.snapshot()
    install, start = case.converge()
    assert (install.returncode, start.returncode) == (0, 0)
    assert restarts(start) == []
    assert [c for c in start.calls if c.startswith("systemctl daemon-reload")] == []
    assert case.bed.snapshot() == before


def test_an_edited_unit_file_restarts_that_guest_alone_after_a_reload(case):
    path = case.unit_file()
    path.write_text(path.read_text() + "# edited\n")
    start = case.bed.run_guest(case.start)
    assert restarts(start) == [case.units[case.index]]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(case.restart_call())


def test_a_stopped_guest_is_restarted_alone_after_a_reload(case):
    case.bed.set_active(case.units[case.index], False)
    start = case.bed.run_guest(case.start)
    assert restarts(start) == [case.units[case.index]]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(case.restart_call())


def test_a_failed_restart_then_a_revert_reloads_before_restarting(case):
    path = case.unit_file()
    original = path.read_text()
    path.write_text(original + "# edited\n")
    failed = case.bed.run_guest(case.start, fail_on=case.restart_call())
    assert failed.returncode != 0
    path.write_text(original)
    start = case.bed.run_guest(case.start)
    assert start.returncode == 0, start.stderr
    assert restarts(start) == [case.units[case.index]]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(case.restart_call())


def test_a_start_cut_off_after_the_restart_restarts_the_guest_again_after_a_revert(case):
    path = case.unit_file()
    original = path.read_text()
    path.write_text(original + "# edited\n")
    cut = case.bed.run_guest(case.start, kill_after=case.restart_call())
    assert cut.returncode == -9, "the cut was not reached"
    path.write_text(original)
    start = case.bed.run_guest(case.start)
    assert restarts(start) == [case.units[case.index]]
    assert "systemctl daemon-reload" in start.calls


def test_a_start_cut_off_at_the_reload_is_repaired_by_the_next(case):
    path = case.unit_file()
    path.write_text(path.read_text() + "# edited\n")
    cut = case.bed.run_guest(case.start, kill_on="systemctl daemon-reload")
    assert cut.returncode == -9, "the cut was not reached"
    start = case.bed.run_guest(case.start)
    assert restarts(start) == [case.units[case.index]]
    assert restarts(case.bed.run_guest(case.start)) == []


def test_a_missing_file_stops_start_naming_it_before_any_unit_or_record_is_touched(case):
    path = case.unit_file()
    before = case.bed.snapshot()
    path.unlink()
    run = case.bed.run_guest(case.start)
    assert run.returncode == 1
    assert path.name in run.stderr
    assert [c for c in run.calls if c.startswith("systemctl")] == []
    gone = path.relative_to(case.bed.root).as_posix()
    assert case.bed.snapshot() == {name: row for name, row in before.items() if name != gone}


def test_a_guest_that_did_not_come_up_is_not_recorded_as_started(case):
    path = case.unit_file()
    path.write_text(path.read_text() + "# edited\n")
    case.bed.set_active(case.units[case.index], False)
    stub = case.bed.stubs / "systemctl"
    # a systemctl whose restart leaves the unit down
    stub.write_text(stub.read_text().replace("start | restart)", "start)"))
    start = case.bed.run_guest(case.start)
    assert start.returncode == 1, "a guest left down is a failed provision"
    unit = case.units[case.index]
    assert f"{unit} is not active after its restart" in start.stderr
    assert restarts(start) == [unit]
    assert not case.record(case.index).exists()
    assert case.record(0).exists(), "the guests that are up keep their records"
    again = case.bed.run_guest(case.start)
    assert restarts(again) == [case.units[case.index]]
