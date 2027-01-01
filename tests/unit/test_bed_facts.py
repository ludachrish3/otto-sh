"""What the conformance suite's locks take from the bed file (``tests/_fixtures/bed_facts.py``)."""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.bed import bed_file
from scripts.bed.bed_file import BedFile
from tests._fixtures import bed_facts
from tests._fixtures._console_lock import RESOURCE_NAME
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance import _console_safety, conftest
from tests.conformance._bed import BED_BUSYBOX, bed_topology

pytestmark = pytest.mark.interpreter_agnostic

PROBE_FLAG = "_TEST_OTTO_BED_FACTS_PROBE"


@pytest.fixture
def bed(tmp_path, monkeypatch):
    """Name a bed file of the given facts; the cached read is forgotten before and after."""

    def name(*, own_bed: bool = True, guests_share_cpu: bool = False) -> Path:
        path = tmp_path / "bed.json"
        bed_file.write(path, BedFile(own_bed=own_bed, guests_share_cpu=guests_share_cpu))
        monkeypatch.setenv(bed_facts.BED_FILE_ENV, str(path))
        bed_facts.bed_facts.cache_clear()
        return path

    monkeypatch.delenv(bed_facts.BED_FILE_ENV, raising=False)
    bed_facts.bed_facts.cache_clear()
    yield name
    bed_facts.bed_facts.cache_clear()


def _taken(path: Path) -> bool:
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def test_a_named_file_that_is_missing_is_an_error_and_not_the_local_bed(bed):
    bed().unlink()
    with pytest.raises(FileNotFoundError):
        bed_facts.bed_facts()


def test_on_the_runs_own_bed_each_device_has_its_own_console_lock(bed, tmp_path):
    bed()
    with _console_safety.serialized_console(tmp_path, device="zephyr37_fat"):
        assert _console_safety.unhonored_console_lock() is None
        assert _taken(tmp_path / "console.zephyr37_fat.resource")
        assert not _taken(tmp_path / RESOURCE_NAME)
        with _console_safety.serialized_console(tmp_path, device="bb1350"):
            assert _console_safety.unhonored_console_lock() is None
            assert _taken(tmp_path / "console.bb1350.resource")


@pytest.mark.parametrize("file", [False, True], ids=["no bed file", "a shared bed's"])
def test_on_a_bed_that_others_may_use_every_console_has_the_one_lock(bed, tmp_path, file):
    if file:
        bed(own_bed=False)
    with _console_safety.serialized_console(tmp_path, device="zephyr37_fat"):
        assert _taken(tmp_path / RESOURCE_NAME)
        assert not list(tmp_path.glob("console.zephyr37_fat*"))


@pytest.mark.parametrize("shared", [False, True])
def test_guests_that_share_no_processor_take_no_lock_for_one(bed, shared):
    bed(guests_share_cpu=shared)
    cells = [*((c.kind, c.cell.element) for c in bed_topology()), ("bed-unix", "ubu2404")]
    locked = {e for kind, e in cells if _console_safety.shared_cpu_lock(kind, e) is not None}
    busybox = {e for kind, e in cells if kind == BED_BUSYBOX}
    assert locked == ({*busybox, "ubu2404"} if shared else set())


def test_the_console_fixture_locks_the_console_of_the_host_its_cell_reaches(monkeypatch):
    """A cell that reaches another element's host is on that host's line."""
    asked = []
    cell = SimpleNamespace(host_element="bb1350", cell=SimpleNamespace(element="bb1350-other"))
    monkeypatch.setattr(conftest, "_cell_under_test", lambda _node: cell)
    monkeypatch.setattr(conftest, "opens_a_single_client_console", lambda _cell: True)
    monkeypatch.setattr(
        conftest,
        "serialized_console",
        lambda *, device: asked.append(device) or pytest.MonkeyPatch.context(),
    )
    fixture = conftest._single_client_console
    steps = getattr(fixture, "__wrapped__", fixture)(SimpleNamespace(node=None), None)
    next(steps)
    assert asked == ["bb1350"]
    with pytest.raises(StopIteration):
        next(steps)


@pytest.mark.skipif(PROBE_FLAG not in os.environ, reason="run by the test below, in a child")
def test_probe_the_bed_file_reaches_a_test():
    assert bed_facts.bed_facts() == BedFile(own_bed=True, guests_share_cpu=False)


def test_the_suite_does_not_strip_the_setting(bed):
    """An ``OTTO_*`` name nobody declared is dropped, and every item would wait as at the lab."""
    path = bed()
    probe = f"{__file__}::test_probe_the_bed_file_reaches_a_test"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "--no-cov", "-n0", "-q", "-p", "no:cacheprovider", probe],
        cwd=CHECKOUT_ROOT,
        env={**os.environ, bed_facts.BED_FILE_ENV: str(path), PROBE_FLAG: "1"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 passed" in done.stdout
