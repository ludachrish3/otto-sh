"""A kmodcov guest starts only on the kernel image this checkout pins.

test1 is a fake here: it answers the commands the session sends it, in order.
"""

import re
from pathlib import Path
from typing import Any

import pytest

from tests._fixtures import kmodcov_guests
from tests.e2e.cov import _kmodcov_guests as guests

GUEST = "kg54-64"
UNIT = f"kmodcov-guest@{GUEST}.service"
OTHER = "0" * 64


class _Hop:
    """test1 with *installed* as the answer to ``sha256sum``, recording every command.

    *replaced*, when given, is the answer once the unit has been started.
    """

    def __init__(
        self,
        installed: "tuple[int, str]",
        state: str = "inactive",
        replaced: "tuple[int, str] | None" = None,
    ) -> None:
        self.installed = installed
        self.replaced = installed if replaced is None else replaced
        self.state = state
        self.calls: "list[str]" = []

    def __call__(self, cmd: str, *, timeout: float = 30.0) -> "tuple[int, str]":
        self.calls.append(cmd)
        if cmd.startswith("systemctl is-active"):
            return (0 if self.state == "active" else 3), f"{self.state}\n"
        if cmd.startswith("sha256sum"):
            return self.replaced if self.started else self.installed
        if cmd.startswith("python3 -c"):
            return 0, "LOGIN 3.5\n"
        return 0, ""

    @property
    def started(self) -> bool:
        return any("systemctl start" in c for c in self.calls)


def _bed(monkeypatch, installed: "tuple[int, str]", **kw: Any) -> _Hop:
    hop = _Hop(installed, **kw)
    monkeypatch.setattr(guests, "_hop", hop)
    monkeypatch.setattr(guests, "_copy_console_log", lambda _guest, _dest: None)
    return hop


def _image(digest: str) -> "tuple[int, str]":
    return 0, f"{digest}  {kmodcov_guests.GUEST_HOME}/{GUEST}/bzImage\n"


def _boot(results: Path) -> guests.GuestSession:
    with guests.guest_session(GUEST, results_dir=results) as session:
        return session


def test_the_pinned_image_is_checked_before_the_start_and_yielded(monkeypatch, tmp_path):
    pin = kmodcov_guests.pinned_sha256(f"{GUEST}.bzImage")
    hop = _bed(monkeypatch, _image(pin))
    asked: "list[str]" = []

    def pin_of(name: str) -> str:
        asked.append(name)
        return pin

    monkeypatch.setattr(guests, "pinned_sha256", pin_of)
    hashing = f"sha256sum {kmodcov_guests.GUEST_HOME}/{GUEST}/bzImage"
    with guests.guest_session(GUEST, results_dir=tmp_path) as session:
        assert session.image_sha256 == pin
        assert hop.calls.count(hashing) == 2, "yielded before the second check"
    assert asked == [f"{GUEST}.bzImage"], "both checks compare with one reading of the pin"
    check = hop.calls.index(hashing)
    start = hop.calls.index(f"sudo -n systemctl start {UNIT}")
    login = next(i for i, c in enumerate(hop.calls) if c.startswith("python3 -c"))
    again = len(hop.calls) - 1 - hop.calls[::-1].index(hashing)
    assert check < start < login < again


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
    assert f"{GUEST} refused, its image changed while the guest was starting" in message
    assert (OTHER if replaced[0] == 0 else "unreadable") in message
    assert pin in message
    assert "vagrant provision test1 --provision-with kmodcov-guests" in message
    assert hop.started
    assert hop.calls[-1] == f"sudo -n systemctl stop {UNIT}"


def test_an_active_unit_is_still_refused_as_active(monkeypatch, tmp_path):
    hop = _bed(monkeypatch, _image(OTHER), state="active")
    with pytest.raises(guests.GuestAlreadyRunning):
        _boot(tmp_path)
    assert not hop.started
