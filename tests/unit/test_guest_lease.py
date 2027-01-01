"""Leasing the copies of a bed guest (``tests/_fixtures/guest_lease.py``): no VM.

The bed file is a scratch one named by ``OTTO_BED_FILE``, and every lock lives in a
temporary directory.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import IO

import pytest

from scripts import lab_health
from scripts.bed import guest_copies
from scripts.bed.guest_copies import BedFile, Copy
from tests._fixtures import guest_lease
from tests._fixtures._host_pool import lease_lock_path
from tests._fixtures.bed_locks import BED_LOCK_ROOT_ENV
from tests._fixtures.labdata import host_data, host_data_as
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

ELEMENT = "bb1350"
PROBE_FLAG = "_TEST_OTTO_GUEST_LEASE_PROBE"


def first_copy() -> Copy:
    """Copy 1 of the guest: what the lab file says."""
    entry = host_data(ELEMENT)
    return Copy(
        element=ELEMENT,
        number=1,
        ip=entry["ip"],
        host_ip="198.51.100.2",
        tap="bbeth-1350",
        console_port=entry["console_options"]["port"],
        key="1.35.0",
    )


def write_bed(path: Path, count: int, *, own_bed: bool = True, shared_cpu=None) -> Path:
    guest_copies.write(
        path,
        BedFile(
            copies=guest_copies.expand(first_copy(), count),
            shared_cpu=shared_cpu or {},
            own_bed=own_bed,
        ),
    )
    return path


@pytest.fixture(autouse=True)
def _bed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """No bed file and a private lock directory, unless the test names a file."""
    if PROBE_FLAG not in os.environ:  # the probe reads what its parent handed it
        monkeypatch.delenv(guest_lease.BED_FILE_ENV, raising=False)
    monkeypatch.setenv(BED_LOCK_ROOT_ENV, str(tmp_path / "locks"))
    guest_lease.bed_file.cache_clear()
    yield
    guest_lease.bed_file.cache_clear()


@pytest.fixture
def copies(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """A factory: name a bed file of *count* copies of the guest in the environment."""

    def name(count: int, **kwargs) -> Path:
        path = write_bed(tmp_path / "bed.json", count, **kwargs)
        monkeypatch.setenv(guest_lease.BED_FILE_ENV, str(path))
        guest_lease.bed_file.cache_clear()
        return path

    return name


def _fake_reset(monkeypatch, result):
    asked = []

    def reset(host, hosts):
        asked.append((host, hosts))
        return result

    monkeypatch.setattr(lab_health, "reset_console", reset)
    return asked


# -- without a bed file -----------------------------------------------------


def test_without_a_bed_file_the_entry_is_the_labs_and_nothing_is_leased(tmp_path):
    assert guest_lease.bed_file() is None
    assert guest_lease.copies_of(ELEMENT) == ()
    assert guest_lease.bed_entry(ELEMENT) == host_data(ELEMENT)
    assert guest_lease.bed_entry("test1", "test") == host_data_as("test1", "test")
    with guest_lease.lease_copy(ELEMENT) as leased:
        assert leased is None
        assert guest_lease.leased(ELEMENT) is None
        assert guest_lease.leased_lock(ELEMENT) is None
    guest_lease.require_first_copy(ELEMENT)
    assert not (tmp_path / "locks").exists(), "a lock file was made with no bed file"


@pytest.mark.parametrize("content", [None, "{", "[]"])
def test_a_named_bed_file_that_cannot_be_read_raises(monkeypatch, tmp_path, content):
    path = tmp_path / "bed.json"
    if content is not None:
        path.write_text(content)
    monkeypatch.setenv(guest_lease.BED_FILE_ENV, str(path))
    guest_lease.bed_file.cache_clear()
    with pytest.raises((OSError, ValueError)):
        guest_lease.bed_file()


def test_the_bed_file_is_read_once(copies):
    path = copies(2)
    first = guest_lease.bed_file()
    path.unlink()
    assert guest_lease.bed_file() is first


def test_one_copy_is_no_copies(copies):
    copies(1)
    assert guest_lease.copies_of(ELEMENT) == ()
    assert guest_lease.bed_entry(ELEMENT) == host_data(ELEMENT)


# -- the lease --------------------------------------------------------------


def test_with_copies_the_entry_is_refused_without_a_lease(copies):
    copies(3)
    with pytest.raises(guest_lease.UnleasedCopyError, match=ELEMENT):
        guest_lease.bed_entry(ELEMENT)
    assert guest_lease.bed_entry("test1") == host_data("test1")


def test_the_leased_entry_is_the_copys_and_copy_one_comes_last(copies):
    copies(3)
    with guest_lease.lease_copy(ELEMENT) as leased:
        assert leased is not None
        assert leased.number == 2
        assert guest_lease.leased(ELEMENT) == leased
        entry = guest_lease.bed_entry(ELEMENT)
        assert entry["ip"] == leased.ip
        assert entry["console_options"]["port"] == leased.console_port
        assert guest_lease.leased_lock(ELEMENT) == lease_lock_path(f"{ELEMENT}.2")
    assert guest_lease.leased(ELEMENT) is None


def test_a_second_lease_of_one_guest_in_one_process_is_refused(copies):
    copies(3)
    with guest_lease.lease_copy(ELEMENT), pytest.raises(RuntimeError, match="already"):
        guest_lease.lease_copy(ELEMENT).__enter__()


@pytest.mark.parametrize("first_only", [True, False])
def test_only_copy_one_passes_the_first_copy_check(copies, first_only):
    copies(3)
    with pytest.raises(guest_lease.UnleasedCopyError):
        guest_lease.require_first_copy(ELEMENT)
    with guest_lease.lease_copy(ELEMENT, first_only=first_only) as leased:
        assert leased is not None
        if first_only:
            assert leased.number == 1
            guest_lease.require_first_copy(ELEMENT)
            assert guest_lease.bed_entry(ELEMENT) == host_data(ELEMENT)
        else:
            with pytest.raises(guest_lease.UnleasedCopyError, match="copy 2"):
                guest_lease.require_first_copy(ELEMENT)


# -- across processes -------------------------------------------------------

_HOLDER = """
    import sys
    import time
    from tests._fixtures import guest_lease

    sleep = time.sleep

    def found_all_taken(seconds):
        print("waits", flush=True)
        sleep(seconds)

    time.sleep = found_all_taken
    with guest_lease.lease_copy(sys.argv[1], first_only=sys.argv[2] == "first") as copy:
        print(copy.number, flush=True)
        sys.stdin.readline()
"""


@pytest.fixture
def holder(copies):
    """Start a process that leases a copy and holds it until its stdin gets a line.

    It prints ``waits`` each time it found every copy it may use taken, then the copy's number.
    """
    copies(2)
    started: list[subprocess.Popen[str]] = []

    def start(which: str = "any") -> subprocess.Popen[str]:
        process = subprocess.Popen(
            [sys.executable, "-c", textwrap.dedent(_HOLDER), ELEMENT, which],
            cwd=CHECKOUT_ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        started.append(process)
        return process

    yield start
    for process in started:
        process.kill()
        process.communicate()


def _line(stream: IO[str] | None) -> str:
    assert stream is not None
    return stream.readline().strip()


def _copy_after_waiting(process: subprocess.Popen[str]) -> str:
    while (line := _line(process.stdout)) == "waits":
        pass
    return line


def _release(process: subprocess.Popen[str]) -> None:
    process.communicate("go\n", timeout=30)


def _is_held(number: int) -> bool:
    fd = os.open(str(lease_lock_path(f"{ELEMENT}.{number}")), os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


@pytest.mark.timeout(90)
def test_two_processes_never_hold_one_copy_and_a_third_waits(holder):
    one, two = holder(), holder()
    held = {_line(one.stdout): one, _line(two.stdout): two}
    assert set(held) == {"1", "2"}, "both processes hold one copy"
    third = holder()
    assert _line(third.stdout) == "waits"
    _release(held["1"])
    assert _copy_after_waiting(third) == "1"
    assert _is_held(1)
    assert _is_held(2)


@pytest.mark.timeout(90)
def test_who_can_use_only_copy_one_waits_for_it_while_another_is_free(holder):
    first = holder("first")
    assert _line(first.stdout) == "1"
    login = holder("first")
    assert _line(login.stdout) == "waits"
    assert not _is_held(2)
    _release(first)
    assert _copy_after_waiting(login) == "1"


@pytest.mark.timeout(90)
def test_a_killed_holder_frees_its_copy_and_the_next_resets_its_console(holder, monkeypatch):
    asked = _fake_reset(monkeypatch, {"ok": True, "status": "AT-LOGIN", "info": "login prompt"})
    login = holder("first")
    assert _line(login.stdout) == "1"
    assert _is_held(1)
    login.kill()
    login.wait(timeout=30)
    assert not _is_held(1)
    with guest_lease.lease_copy(ELEMENT, first_only=True) as leased:
        assert leased is not None
        assert leased.number == 1
        guest_lease.reset_leased_console(ELEMENT)
    [(host, _hosts)] = asked
    assert host["console_options"]["port"] == leased.console_port


# -- the console reset ------------------------------------------------------


def test_the_reset_is_of_the_leased_copys_console(copies, monkeypatch):
    copies(3)
    asked = _fake_reset(monkeypatch, {"ok": True, "status": "AT-LOGIN", "info": "login prompt"})
    with guest_lease.lease_copy(ELEMENT) as leased:
        assert leased is not None
        guest_lease.reset_leased_console(ELEMENT)
    [(host, hosts)] = asked
    assert host["element"] == ELEMENT
    assert host["console_options"]["port"] == leased.console_port
    assert host["ip"] == leased.ip
    assert {"test1", ELEMENT} <= {one["element"] for one in hosts}


@pytest.mark.parametrize("taken", ["BUSY", "SILENT"])
def test_a_line_that_a_killed_holders_reset_still_has_is_waited_for(copies, monkeypatch, taken):
    copies(2)
    answers = [{"ok": False, "status": taken, "info": ""}, {"ok": True, "status": "AT-LOGIN"}]
    monkeypatch.setattr(lab_health, "reset_console", lambda _host, _hosts: answers.pop(0))
    with guest_lease.lease_copy(ELEMENT):
        guest_lease.reset_leased_console(ELEMENT)
    assert answers == []


def test_a_console_that_is_not_taken_is_reset_once(copies, monkeypatch):
    copies(2)
    answers = [{"ok": False, "status": "LOGGED-IN", "info": "still logged in"}]
    monkeypatch.setattr(lab_health, "reset_console", lambda _host, _hosts: answers.pop(0))
    with guest_lease.lease_copy(ELEMENT), pytest.raises(RuntimeError, match="LOGGED-IN"):
        guest_lease.reset_leased_console(ELEMENT)


def test_a_reset_that_fails_names_the_copy(copies, monkeypatch):
    copies(3)
    monkeypatch.setattr(guest_lease, "ORPHAN_RESET_S", 0)
    _fake_reset(monkeypatch, {"ok": False, "status": "BUSY", "info": "port held"})
    with (
        guest_lease.lease_copy(ELEMENT),
        pytest.raises(RuntimeError, match=f"{ELEMENT} copy 2.*BUSY"),
    ):
        guest_lease.reset_leased_console(ELEMENT)


def test_no_lease_no_reset(monkeypatch):
    asked = _fake_reset(monkeypatch, {"ok": True})
    guest_lease.reset_leased_console(ELEMENT)
    assert asked == []


# -- the setting arrives ----------------------------------------------------


@pytest.mark.skipif(PROBE_FLAG not in os.environ, reason="probe for the subprocess pin below")
def test_probe_the_bed_file_arrives():
    bed = guest_lease.bed_file.__wrapped__()
    assert bed is not None, "the suite stripped OTTO_BED_FILE"
    sys.stdout.write(f"COPIES={len(bed.copies)}\n")


def test_a_child_pytest_run_sees_the_copies(tmp_path):
    path = write_bed(tmp_path / "bed.json", 3)
    child = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            f"{__file__}::test_probe_the_bed_file_arrives",
            "-s",
            "-q",
            "-n0",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            f"--basetemp={tmp_path / 'child'}",
        ],
        cwd=CHECKOUT_ROOT,
        env={**os.environ, guest_lease.BED_FILE_ENV: str(path), PROBE_FLAG: "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    assert "COPIES=3" in child.stdout


def test_an_ottos_own_child_is_not_told_of_the_bed_file(copies, tmp_path):
    """A login child reads the lab file, which is copy 1, and holds no lease."""
    from tests.e2e._otto_subprocess import otto_subprocess_env

    copies(3)
    assert guest_lease.BED_FILE_ENV not in otto_subprocess_env(xdir=tmp_path)
