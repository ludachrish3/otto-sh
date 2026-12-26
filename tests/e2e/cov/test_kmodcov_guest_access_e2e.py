"""otto reaches each old-kernel kmodcov guest behind test1: exec, both transfers, ssh, a clean boot.

    OTTO_KMODCOV_GUESTS=kg2616-64 uv run pytest \\
        tests/e2e/cov/test_kmodcov_guest_access_e2e.py -m kmodcov -n0 --no-cov

Each guest is booted for its own tests and stopped after them
(tests/e2e/cov/_kmodcov_guests.py), one at a time; its console log is copied to
``reports/kmodcov-guests/``. Every result is taken over telnet or ssh, never the
serial console. Carries ``kmodcov``: excluded from every default lane.
"""

import hashlib
import random
from pathlib import Path

import pytest
import pytest_asyncio

from otto.host.factory import create_host_from_dict
from tests._fixtures.kmodcov_kernel_log import kernel_log_faults
from tests._fixtures.labdata import element_for, host_data
from tests.e2e.cov._kmodcov_guests import (
    LAB,
    RELEASES,
    RESULTS_DIR,
    guest_session,
    hop_context,
    selected_guests,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.asyncio,
    pytest.mark.xdist_group("kmodcov_guests"),
]

_GUESTS = selected_guests()
_SSH_GUESTS = [g for g in _GUESTS if "ssh" in host_data(g)["valid_terms"]]
_PAYLOAD = random.Random(1956).randbytes(256 * 1024)  # noqa: S311 -- test bytes, not a secret


@pytest.fixture(scope="module", params=_GUESTS)
def booted(request):
    """The guest id, booted for this module's tests on it and stopped after them."""
    with hop_context(), guest_session(request.param, results_dir=RESULTS_DIR) as session:
        with (RESULTS_DIR / "boot-to-login.txt").open("a") as log:
            log.write(f"{request.param} {session.boot_to_login_s}\n")
        yield request.param


async def _host(guest_id: str, **overrides):
    return create_host_from_dict(
        {**host_data(guest_id), **overrides}, lab_name=LAB, element=element_for(guest_id)
    )


@pytest_asyncio.fixture
async def guest(booted):
    """The booted guest over telnet with the shell transfer, named, not left to the lab's order."""
    host = await _host(booted, term="telnet", transfer="shell")
    yield booted, host
    await host.close()


async def test_sleep_takes_its_time(guest):
    """The guest's shell and kernel agree on a clock: a program built for one word size
    on a kernel without its time calls returns from ``sleep`` at once."""
    guest_id, host = guest
    before, after = (
        float(v)
        for v in (
            await host.exec(
                "a=$(cut -d' ' -f1 /proc/uptime); sleep 2; b=$(cut -d' ' -f1 /proc/uptime); "
                'echo "$a $b"'
            )
        ).output.split()
    )
    assert after - before >= 1.9, f"sleep 2 took {after - before:.2f} s on {guest_id}"


async def _round_trip(guest_id: str, host, tmp_path: Path) -> None:
    src = tmp_path / "payload.bin"
    src.write_bytes(_PAYLOAD)
    back = tmp_path / "back"
    back.mkdir()
    sent = hashlib.md5(_PAYLOAD).hexdigest()  # noqa: S324 -- the guest's own md5sum is the oracle

    d = Path("/tmp")
    put = await host.put(src, d)
    assert put.status.is_ok, f"put to {guest_id} failed: {put}"
    there = await host.exec(f"md5sum {d / src.name}")
    assert there.retcode == 0, f"md5sum on {guest_id} failed: {there.output!r}"
    assert there.output.split()[0] == sent, f"{guest_id} holds md5 {there.output!r}, not {sent}"

    got = await host.get(d / src.name, back)
    assert got.status.is_ok, f"get from {guest_id} failed: {got}"
    came = hashlib.md5((back / src.name).read_bytes()).hexdigest()  # noqa: S324
    assert came == sent, f"the round trip from {guest_id} came back as md5 {came}, not {sent}"
    await host.exec(f"rm -f {d / src.name}")


async def test_exec_answers_with_the_guest_release(guest):
    guest_id, host = guest
    res = await host.exec("uname -r")
    assert res.retcode == 0, f"uname on {guest_id} failed: {res.output!r}"
    assert res.output == RELEASES[guest_id]


async def test_shell_transfer_round_trips_256k(guest, tmp_path):
    guest_id, host = guest
    await _round_trip(guest_id, host, tmp_path)


async def test_nc_transfer_round_trips_256k(booted, tmp_path):
    host = await _host(booted, term="telnet", transfer="nc")
    try:
        await _round_trip(booted, host, tmp_path)
    finally:
        await host.close()


@pytest.mark.parametrize("booted", _SSH_GUESTS, indirect=True)
async def test_ssh_exec_answers(booted):
    """Only on a guest whose lab entry lists ssh."""
    host = await _host(booted, term="ssh")
    try:
        res = await host.exec("uname -r")
    finally:
        await host.close()
    assert res.retcode == 0, f"ssh exec on {booted} failed: {res.output!r}"
    assert res.output == RELEASES[booted]


async def test_the_kernel_log_is_clean_after_boot(guest):
    """Reads the whole kernel log since boot, after whichever of this guest's tests ran first."""
    guest_id, host = guest
    res = await host.exec("dmesg")
    assert res.retcode == 0, f"dmesg on {guest_id} failed: {res.output!r}"
    faults = kernel_log_faults(res.output)
    assert faults == [], f"{guest_id}'s kernel log after boot:\n" + "\n".join(faults)
