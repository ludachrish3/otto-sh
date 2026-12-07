"""``put``/``get --user`` that elevate, on every pinned BusyBox, through ``su`` (issue #1783).

The ``hops`` bed tests in ``tests/integration/host/test_hop_integration.py``
cover the elevated transfer on test2, a GNU guest whose login has
passwordless sudo. Here the userland is BusyBox's own (1.16 to 1.35), and
the arm is ``su`` with root's password: each test adds a login account
with a password and a second account with none, makes ``/bin/busybox``
setuid (BusyBox's ``su`` refuses to run otherwise; every build in the
matrix has ``FEATURE_SUID``, so the other applets still drop to the caller)
and makes ``/tmp`` sticky (the guests' image ships it 0755, which the
staging check refuses). All of it is undone afterwards, checked.

Not in ``tests/conformance``: that tree asserts contracts that cross a
host's ``(term, transfer)`` cells, and this one does not.

What each guest must show:

- ``--user root`` reads with root's permissions on every version, and lands
  a put on 1.35 (owned by root, with its mode); before 1.33, whose ``mv`` has
  no ``-T``, the put is refused naming that, and nothing lands;
- ``--user <account>`` puts and gets with that account's permissions;
- no staging directory is left behind.
"""

import shlex
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio

from otto.host.factory import create_host_from_dict
from otto.utils import Status
from scripts.build_busybox_guest_images import ROOT_SHADOW_HASH
from tests._fixtures.labdata import element_for, host_data
from tests.integration.busybox_bed.conftest import GUESTS, _require_guest

pytestmark = [pytest.mark.asyncio]

_LOGIN = "o1634l"
"""The account otto logs in as: a password, no sudo (BusyBox has none)."""

_TARGET = "o1634t"
"""The ``--user`` account: no password, so no login of its own; reached by root's ``su``."""

_IMAGE_TMP_MODE = "755"
_IMAGE_BUSYBOX_MODE = "755"
"""``/tmp`` and ``/bin/busybox`` as the guest image ships them, restored after each test."""

_HAS_MV_T = (1, 33)
"""The first BusyBox whose ``mv`` takes ``-T``."""


def _version(text: str) -> "tuple[int, int]":
    major, minor, *_ = (int(p) for p in text.split("."))
    return major, minor


async def _as_root(host, cmd: str) -> str:
    ran = (await host.run(cmd)).only
    assert ran.status == Status.Success, f"{cmd!r} as root failed: {ran.output!r}"
    return ran.output


@pytest_asyncio.fixture(params=GUESTS)
async def su_guest(request) -> "AsyncIterator[tuple[object, object, str]]":
    """(root's host, the login's host, version) with the two accounts in place."""
    ne = request.param
    _require_guest(ne)
    data = host_data(ne)
    root = create_host_from_dict(data, lab_name="busybox", element=element_for(ne))
    [root_cred] = [c for c in data["creds"] if c["login"] == "root"]
    login = create_host_from_dict(
        {
            **data,
            "creds": [
                {"login": _LOGIN, "password": root_cred["password"]},
                # Telnet only: the guests have no sshd for root's own login to
                # be tried on, so root is reached by su with this password.
                {**root_cred, "protocols": ["telnet"]},
            ],
        },
        lab_name="busybox",
        element=element_for(ne),
    )
    setup = [
        f"echo '{_LOGIN}:x:16340:16340::/home/{_LOGIN}:/bin/sh' >> /etc/passwd",
        f"echo '{_TARGET}:x:16341:16341::/home/{_TARGET}:/bin/sh' >> /etc/passwd",
        f"echo {shlex.quote(f'{_LOGIN}:{ROOT_SHADOW_HASH}:0:0:99999:7:::')} >> /etc/shadow",
        f"echo '{_TARGET}:!:0:0:99999:7:::' >> /etc/shadow",
        f"echo '{_LOGIN}:x:16340:' >> /etc/group",
        f"echo '{_TARGET}:x:16341:' >> /etc/group",
        f"mkdir -p /home/{_LOGIN} /home/{_TARGET}",
        f"chown 16340:16340 /home/{_LOGIN}",
        f"chown 16341:16341 /home/{_TARGET}",
        f"chmod 0700 /home/{_LOGIN} /home/{_TARGET}",
        "chmod 4755 /bin/busybox",
        "chmod 1777 /tmp",
    ]
    try:
        # The image's own state (scripts/build_busybox_guest_images.py), checked
        # rather than recorded: a run killed before its teardown would
        # otherwise have its changes recorded as the originals, and kept.
        found = await _as_root(
            root, "stat -c %a /tmp /bin/busybox; grep -c '^o1634' /etc/passwd || true"
        )
        assert found.split() == [_IMAGE_TMP_MODE, _IMAGE_BUSYBOX_MODE, "0"], (
            f"{ne} is not in its image's state (stale changes from an earlier run?): "
            f"{found!r}; the teardown below puts it back"
        )
        for cmd in setup:
            await _as_root(root, cmd)
        yield root, login, data["sw_version"]
    finally:
        await login.close()
        undo = [
            f"chmod {_IMAGE_TMP_MODE} /tmp",
            f"chmod {_IMAGE_BUSYBOX_MODE} /bin/busybox",
            "sed -i '/^o1634[lt]:/d' /etc/passwd /etc/shadow /etc/group",
            f"rm -rf /home/{_LOGIN} /home/{_TARGET}",
            "! grep -q '^o1634' /etc/passwd /etc/shadow /etc/group",
        ]
        failed = []
        for cmd in undo:
            ran = (await root.run(cmd)).only
            if ran.status != Status.Success:
                failed.append(f"{cmd!r}: {ran.output!r}")
        await root.close()
        # A guest left with a setuid busybox or a stray account would change
        # every later test on it: fail loudly, naming what was left.
        assert not failed, f"{ne}: the test's changes were not all undone: {failed}"


def _record_root_dirs(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    from otto.host import elevated_transfer

    made: list[Path] = []
    name = elevated_transfer._new_root_dir

    def recording() -> Path:
        made.append(name())
        return made[-1]

    monkeypatch.setattr(elevated_transfer, "_new_root_dir", recording)
    return made


async def _assert_no_leftovers(root, made: list[Path]) -> None:
    assert made, "no staging directory was named"
    listed = " ".join(str(d) for d in made)
    left = await _as_root(root, f"ls -d {listed} 2>/dev/null || true")
    assert left == "", f"staging directories left behind: {left!r}"


async def test_user_root_reads_on_every_version_and_lands_where_mv_has_dash_t(
    su_guest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    root, login, version = su_guest
    made = _record_root_dirs(monkeypatch)
    name = f"otto-1634-{uuid4().hex[:12]}"
    await _as_root(root, f"echo secret > /root/{name} && chmod 0600 /root/{name}")
    try:
        got = await login.get([Path(f"/root/{name}")], tmp_path, user="root")
        assert got.status == Status.Success, f"get --user root on {version}: {got.msg}"
        assert (tmp_path / name).read_text() == "secret\n"
        assert login._elevated_via == {_LOGIN: "su"}, login._elevated_via

        src = tmp_path / f"{name}.up"
        src.write_text("landed as root")
        put = await login.put([src], Path("/root"), user="root", mode="640")
        if _version(version) >= _HAS_MV_T:
            assert put.status == Status.Success, f"put --user root on {version}: {put.msg}"
            landed = await _as_root(root, f"stat -c %u:%g:%a:%s /root/{src.name}")
            assert landed == f"0:0:640:{len('landed as root')}", landed
        else:
            assert put.status == Status.Error, f"{version} has no mv -T, yet the put landed"
            assert "no -T (BusyBox before 1.33)" in put.value[src].msg, put.value[src].msg
            absent = await _as_root(root, f"[ -e /root/{src.name} ] || echo absent")
            assert absent == "absent"
        await _assert_no_leftovers(root, made)
    finally:
        await _as_root(root, f"rm -f /root/{name} /root/{name}.up")


async def test_another_user_puts_and_gets_with_their_own_permissions(
    su_guest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    root, login, version = su_guest
    made = _record_root_dirs(monkeypatch)
    src = tmp_path / "theirs.txt"
    src.write_text("theirs")

    put = await login.put([src], Path(), user=_TARGET, mode="640")
    assert put.status == Status.Success, f"put --user {_TARGET} on {version}: {put.msg}"
    landed = await _as_root(root, f"stat -c %u:%g:%a /home/{_TARGET}/theirs.txt")
    assert landed == "16341:16341:640", landed

    back = tmp_path / "back"
    back.mkdir()
    got = await login.get([Path("theirs.txt")], back, user=_TARGET)
    assert got.status == Status.Success, f"get --user {_TARGET} on {version}: {got.msg}"
    assert (back / "theirs.txt").read_text() == "theirs"

    shadow = await login.get([Path("/etc/shadow")], back, user=_TARGET)
    assert shadow.status == Status.Error, f"{_TARGET} read /etc/shadow on {version}"
    assert not (back / "shadow").exists()
    await _assert_no_leftovers(root, made)


async def test_a_step_as_another_user_has_no_terminal(su_guest):
    """Issue #1776, on BusyBox's own ``setsid``, ``su`` and ``mktemp``."""
    from otto.host import elevated_transfer

    _root, login, version = su_guest
    how = await elevated_transfer.transfer_elevation(login)
    ran = await elevated_transfer.run_as(
        login,
        how,
        _TARGET,
        "echo tty_nr=$(cut -d' ' -f7 /proc/$$/stat); "
        "for fd in 0 1 2; do [ -t $fd ] && echo tty$fd; done; echo uid=$(id -u)",
    )
    assert ran.status == Status.Success, f"{version}: {ran.output}"
    assert ran.output.split() == ["tty_nr=0", "uid=16341"], f"{version}: {ran.output}"
