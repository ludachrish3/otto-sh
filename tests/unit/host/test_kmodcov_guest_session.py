"""A kmodcov guest starts only on the kernel image and the initramfs this checkout pins.

test1 is a fake here: it answers the commands the session sends it, in order.
"""

import re
from pathlib import Path
from typing import Any

import pytest

from scripts.bed.common import BedError
from tests._fixtures import kmodcov_guests, module_hosts
from tests.e2e.cov import _kmodcov_guests as guests

GUEST = "kg54-64"
INITRAMFS = "initramfs-64.cpio.gz"
UNIT = f"kmodcov-guest@{GUEST}.service"
OTHER = "0" * 64


class _Hop:
    """test1 with *installed* as the answer to ``sha256sum`` of the image, recording every command.

    *replaced*, when given, is the answer once the unit has been started. *initramfs* is the
    answers for that file, before the start and after it; without it they are the pin.
    """

    def __init__(
        self,
        installed: "tuple[int, str]",
        state: str = "inactive",
        replaced: "tuple[int, str] | None" = None,
        initramfs: "tuple[tuple[int, str], tuple[int, str]] | None" = None,
    ) -> None:
        pinned = _hashed(kmodcov_guests.pinned_sha256(INITRAMFS), "initramfs")
        self.initramfs = (pinned, pinned) if initramfs is None else initramfs
        self.installed = installed
        self.replaced = installed if replaced is None else replaced
        self.state = state
        self.calls: "list[str]" = []

    def __call__(self, cmd: str, *, timeout: float = 30.0) -> "tuple[int, str]":
        self.calls.append(cmd)
        if cmd.startswith("systemctl is-active"):
            return (0 if self.state == "active" else 3), f"{self.state}\n"
        if cmd.startswith("sha256sum") and cmd.endswith("/initramfs"):
            return self.initramfs[self.started]
        if cmd.startswith("sha256sum"):
            return self.replaced if self.started else self.installed
        if cmd.startswith("python3 -c"):
            return 0, "LOGIN 3.5\n"
        return 0, ""

    @property
    def started(self) -> bool:
        return any("systemctl start" in c for c in self.calls)


def _module_guests(monkeypatch, answer: "list[str] | BedError" = ()) -> "list[object]":
    """Make the module guests' hops answer *answer* (units up, or an error); return cells asked."""
    asked: "list[object]" = []

    def running(cell, hops):
        asked.append((cell, tuple(hops)))
        if isinstance(answer, BedError):
            raise answer
        return list(answer)

    monkeypatch.setattr(module_hosts, "bed_cell", lambda: "the bed's cell")
    monkeypatch.setattr(guests.module_guests, "running", running)
    return asked


def _bed(monkeypatch, installed: "tuple[int, str]", **kw: Any) -> _Hop:
    _module_guests(monkeypatch)
    hop = _Hop(installed, **kw)
    monkeypatch.setattr(guests, "_hop", hop)
    monkeypatch.setattr(guests, "_copy_console_log", lambda _guest, _dest: None)
    return hop


def _hashed(digest: str, name: str) -> "tuple[int, str]":
    return 0, f"{digest}  {kmodcov_guests.GUEST_HOME}/{GUEST}/{name}\n"


def _image(digest: str) -> "tuple[int, str]":
    return _hashed(digest, "bzImage")


def _boot(results: Path) -> guests.GuestSession:
    with guests.guest_session(GUEST, results_dir=results) as session:
        return session


def test_both_pinned_files_are_checked_before_the_start_and_before_the_guest_is_yielded(
    monkeypatch, tmp_path
):
    pins = {n: kmodcov_guests.pinned_sha256(n) for n in (f"{GUEST}.bzImage", INITRAMFS)}
    pin = pins[f"{GUEST}.bzImage"]
    hop = _bed(monkeypatch, _image(pin))
    asked: "list[str]" = []

    def pin_of(name: str) -> str:
        asked.append(name)
        return pins[name]

    monkeypatch.setattr(guests, "pinned_sha256", pin_of)
    home = f"{kmodcov_guests.GUEST_HOME}/{GUEST}"
    with guests.guest_session(GUEST, results_dir=tmp_path) as session:
        assert session.image_sha256 == pin
        before_the_yield = list(hop.calls)
    assert asked == list(pins), "both checks compare with one reading of the pins"
    hashing = [f"sha256sum {home}/bzImage", f"sha256sum {home}/initramfs"]
    start = before_the_yield.index(f"sudo -n systemctl start {UNIT}")
    login = next(i for i, c in enumerate(before_the_yield) if c.startswith("python3 -c"))
    assert start < login
    assert before_the_yield[start - 2 : start] == hashing
    assert before_the_yield[login + 1 :] == hashing


def test_another_image_is_refused_and_the_unit_never_touched(monkeypatch, tmp_path):
    hop = _bed(monkeypatch, _image(OTHER))
    with pytest.raises(guests.GuestImageMismatch) as caught:
        _boot(tmp_path)
    message = str(caught.value)
    assert GUEST in message
    assert OTHER in message
    assert kmodcov_guests.pinned_sha256(f"{GUEST}.bzImage") in message
    # The first installs the image on test1, the second its build tree here.
    assert "vagrant provision test1 --provision-with kmodcov-guests" in message
    assert "from a checkout with these pins (test1 reads them from /vagrant)" in message
    assert "scripts/provision_kmodcov_kernels.sh 5.4-x86_64" in message
    assert not hop.started
    assert not any("systemctl stop" in c for c in hop.calls)


@pytest.mark.parametrize(
    "answer", [(1, "sha256sum: bzImage: No such file or directory\n"), (0, "")]
)
def test_an_image_that_cannot_be_hashed_is_refused(monkeypatch, tmp_path, answer):
    hop = _bed(monkeypatch, answer)
    with pytest.raises(guests.GuestImageMismatch, match=re.escape(repr(answer[1]))):
        _boot(tmp_path)
    assert not hop.started


@pytest.mark.parametrize("replaced", [_image(OTHER), (1, "sha256sum: gone\n")])
def test_an_image_replaced_while_the_guest_starts_stops_the_unit_and_fails(
    monkeypatch, tmp_path, replaced
):
    pin = kmodcov_guests.pinned_sha256(f"{GUEST}.bzImage")
    hop = _bed(monkeypatch, _image(pin), replaced=replaced)
    with (
        pytest.raises(guests.GuestImageMismatch) as caught,
        guests.guest_session(GUEST, results_dir=tmp_path),
    ):
        pytest.fail("unverified guest was yielded")
    message = str(caught.value)
    assert f"{GUEST} refused, a file it boots from changed while it was starting" in message
    assert (OTHER if replaced[0] == 0 else "unreadable") in message
    assert pin in message
    assert "vagrant provision test1 --provision-with kmodcov-guests" in message
    assert hop.started
    assert hop.calls[-1] == f"sudo -n systemctl stop {UNIT}"


def test_another_initramfs_is_refused_as_another_image_is(monkeypatch, tmp_path):
    image = _image(kmodcov_guests.pinned_sha256(f"{GUEST}.bzImage"))
    mine, other = (
        _hashed(d, "initramfs") for d in (kmodcov_guests.pinned_sha256(INITRAMFS), OTHER)
    )
    hop = _bed(monkeypatch, image, initramfs=(other, other))
    with pytest.raises(guests.GuestImageMismatch, match=rf"not started: .*/initramfs is {OTHER}"):
        _boot(tmp_path)
    assert not hop.started
    hop = _bed(monkeypatch, image, initramfs=(mine, other))
    with pytest.raises(guests.GuestImageMismatch, match=rf"refused, .*/initramfs is {OTHER}"):
        _boot(tmp_path)
    assert hop.calls[-1] == f"sudo -n systemctl stop {UNIT}"


def test_an_active_unit_is_still_refused_as_active(monkeypatch, tmp_path):
    hop = _bed(monkeypatch, _image(OTHER), state="active")
    with pytest.raises(guests.GuestAlreadyRunning):
        _boot(tmp_path)
    assert not hop.started


def test_an_old_kernel_guest_is_refused_while_a_module_guest_runs(monkeypatch, tmp_path):
    hop = _bed(monkeypatch, _image(kmodcov_guests.pinned_sha256(f"{GUEST}.bzImage")))
    asked = _module_guests(monkeypatch, ["ubumod2.service"])
    with pytest.raises(guests.ModuleGuestRunning) as refused:
        _boot(tmp_path)
    assert asked == [("the bed's cell", (guests.HOP,))], "only test1 is asked"
    message = str(refused.value)
    assert "ubumod2.service" in message
    assert GUEST in message
    assert "make bed-reap" in message
    assert "compiler tests" in message, "a run that left them out says where the stop comes from"
    assert not any(c.startswith("sha256sum") for c in hop.calls), "refused before the hash"
    assert not hop.started


def test_an_old_kernel_guest_is_refused_when_the_module_guests_cannot_be_asked(
    monkeypatch, tmp_path
):
    hop = _bed(monkeypatch, _image(kmodcov_guests.pinned_sha256(f"{GUEST}.bzImage")))
    _module_guests(monkeypatch, BedError("the state of ubumod1.service could not be read in test1"))
    with pytest.raises(guests.ModuleGuestRunning, match="could not be read in test1"):
        _boot(tmp_path)
    assert not any(c.startswith("sha256sum") for c in hop.calls)
    assert not hop.started


def test_an_old_kernel_guest_starts_when_no_module_guest_runs(monkeypatch, tmp_path):
    pin = kmodcov_guests.pinned_sha256(f"{GUEST}.bzImage")
    hop = _bed(monkeypatch, _image(pin))
    asked = _module_guests(monkeypatch, [])
    assert _boot(tmp_path).image_sha256 == pin
    assert len(asked) == 1
    assert hop.started


def _process_and_guests(
    monkeypatch, *, held: "BedError | None" = None, leaving=None
) -> "list[str]":
    """Script the lease check, the readiness check and the leaving; return what they saw."""
    seen: "list[str]" = []

    def hold(cell, pid):
        seen.append(f"hold {cell} {pid}")
        if held is not None:
            raise held

    def leave(cell, pid):
        seen.append(f"leave {cell} {pid}")
        if leaving is not None:
            raise leaving

    monkeypatch.setattr(module_hosts, "bed_cell", lambda: "the cell")
    monkeypatch.setattr(guests.module_guests, "hold", hold)
    monkeypatch.setattr(guests.module_guests, "leave", leave)
    monkeypatch.setattr(module_hosts, "require_guests", lambda: seen.append("ready"))
    return seen


def test_the_compiler_tests_hold_the_lease_find_the_guests_ready_and_stop_them_at_the_end(
    monkeypatch,
):
    import os

    seen = _process_and_guests(monkeypatch)
    with guests.module_guests_of_this_process():
        seen.append("tests")
    me = os.getpid()
    assert seen == [f"hold the cell {me}", "ready", "tests", f"leave the cell {me}"]


def test_a_process_without_the_lease_fails_before_the_first_test_and_names_the_command(
    monkeypatch,
):
    from scripts.bed import module_guests

    seen = _process_and_guests(monkeypatch, held=BedError(module_guests.NOT_HELD))
    with (
        pytest.raises(BedError, match="make bed-lease"),
        guests.module_guests_of_this_process(),
    ):
        seen.append("tests")
    assert "tests" not in seen
    assert not any(line.startswith("leave") for line in seen)


def test_a_guest_lost_or_not_stopped_is_an_error_of_the_module(monkeypatch):
    seen = _process_and_guests(monkeypatch, leaving=BedError("module guest ubumod1 on test1 ended"))
    with pytest.raises(BedError, match="ended"), guests.module_guests_of_this_process():
        seen.append("tests")
    assert "tests" in seen


def test_the_leaving_is_made_when_a_test_failed_too(monkeypatch):
    seen = _process_and_guests(monkeypatch)
    with (
        pytest.raises(AssertionError, match="a test failed"),
        guests.module_guests_of_this_process(),
    ):
        raise AssertionError("a test failed")
    assert sum(line.startswith("leave") for line in seen) == 1
