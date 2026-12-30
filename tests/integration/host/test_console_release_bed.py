"""Releasing a Zephyr telnet console never makes the guest fail a send (#386).

Zephyr's ``shell_telnet`` backend shuts itself down when a send fails because
its client has gone, and on some guests the restart leaves the console refusing
every later connection: ``embedded bed unhealthy`` for the rest of a run, or a
dead shell on a real device. The send fails whenever otto releases the line
while the guest still has output queued. otto therefore drains a single-client
console to quiet inside every client ``close()``.

Each test here releases one guest the same way 30 times, then reads that
guest's own log lines from its hop's journal (by cursor, for its systemd unit
only) and requires zero ``Failed to send``, zero ``Telnet socket … error`` and
no ``Telnet shell backend initialized`` re-init, plus a working re-open after
the last cycle. The arms and their verdicts are in
:mod:`tests._fixtures.console_release_arms`, which a hostless smoke test drives
against fakes.

Before the drain moved into ``close()``, arm A put a ``Failed to send`` on
almost every close of a talking guest (68 across three guests), and arm D
wedged the 3.7 FAT guest at cycle 23 (spec
``2026-11-02-telnet-graceful-close-design.md``, "The RED").

Marked ``release_proof`` as well as ``embedded``: this is the bed proof of the
fix, not a soak, so no default lane, tip or soak runs it. ``make
console-release-bed`` runs it under the bed lease, and ``make
release-campaign`` invokes that target. Each guest's arms run serially on one
worker (its per-device xdist group), and the guests run in parallel::

    make console-release-bed

The last test repeats arms A, D and F while the network between the hop and the
guest loses packets. otto itself impairs the hop's device for the guest, in both
directions, for as long as the arm runs.
"""

from collections.abc import Awaitable, Callable

import pytest

from otto.host.factory import create_host_from_dict
from tests._fixtures.console_release_arms import ArmConfig, run_arm
from tests._fixtures.lossy_guest_line import lossy_network
from tests.conftest import (
    _ZEPHYR_BACKEND_NE as _BACKEND_NE,
)
from tests.conftest import (
    element_for,
    embedded_param_id,
    host_data,
)
from tests.integration.host._hop_journal import GUESTS as _GUESTS
from tests.integration.host._hop_journal import TELNET_GUESTS, open_journal

_TEST_BOUND_S = 1200

pytestmark = [
    pytest.mark.embedded,
    pytest.mark.release_proof,
    pytest.mark.timeout(_TEST_BOUND_S),
]

_LOSS_PERCENT = 3
_LOSSY_GUESTS = pytest.mark.parametrize(
    "backend",
    [
        pytest.param(b, id=embedded_param_id(b))
        for b in TELNET_GUESTS
        # Zephyr 4.4 stops answering on a network that loses packets (#2476), so
        # an arm there would judge that fault and not the release.
        if b != "zephyr_44_lfs"
    ],
)


def _host_factory(backend: str):
    ne = _BACKEND_NE[backend]
    data = {**host_data(ne), "log": "quiet"}  # the flood stays off the test's terminal
    element = element_for(ne)
    return lambda: create_host_from_dict(data, element=element)


@_GUESTS
@pytest.mark.parametrize("arm", ["A", "B", "C", "D", "F"])
@pytest.mark.asyncio
async def test_release_leaves_the_console_clean(backend: str, arm: str) -> None:
    """Arms A to D and F, 30 cycles each: no failed send, no socket error, no backend re-init.

    A: output in flight, then the ordinary close. B: the same, and the close
    must last at least the host's ``release_quiet`` (the drain the diagnostic
    called explicitly now runs inside ``close()``). C: an idle close, then an
    immediate re-open. D: a short command to completion, then an immediate
    close. F: the same with no pause at all, and the end of the command must
    have ended every close, but for those the guest logged a line into: at most
    one in five, and the report names them. No close may abort the connection.
    """
    await _assert_clean(backend, arm)


async def _assert_clean(
    backend: str, arm: str, *, lacking: Callable[[], Awaitable[str | None]] | None = None
) -> None:
    """Run *arm* on *backend* and require a clean outcome; print what its cycles showed."""
    async with open_journal(backend) as journal:
        outcome = await run_arm(
            arm,
            guest=embedded_param_id(backend),
            unit=journal.unit,
            build_host=_host_factory(backend),
            journal=journal,
            cfg=ArmConfig(),
            lacking=lacking,
        )
    print(outcome.report())  # noqa: T201 — a pass has cycles left out to name too
    assert not outcome.failures(), outcome.report()


@_GUESTS
@pytest.mark.asyncio
async def test_cancel_mid_output_leaves_the_console_clean(backend: str) -> None:
    """Arm E: a command cancelled after its first output line, then closed.

    A cycle whose command had finished before the cancel is void and judges
    nothing. When every cycle is void, the guest emits each command's output in
    one burst (the stock ``shell_module`` sample does), so no mid-output cancel
    is possible there, and the test reports that as an expected failure rather
    than a pass. The journal is judged either way.
    """
    async with open_journal(backend) as journal:
        outcome = await run_arm(
            "E",
            guest=embedded_param_id(backend),
            unit=journal.unit,
            build_host=_host_factory(backend),
            journal=journal,
            cfg=ArmConfig(),
        )
    assert not outcome.failures(), outcome.report()
    if outcome.all_void:
        pytest.xfail("guest emits output in one burst")


@_LOSSY_GUESTS
@pytest.mark.parametrize("arm", ["A", "D", "F"])
@pytest.mark.asyncio
async def test_release_under_packet_loss_leaves_the_console_clean(backend: str, arm: str) -> None:
    """Arms A, D and F while 3% of the packets are lost, towards the guest and away from it.

    A lost packet makes the guest pause for 200 to 300 ms in the middle of what
    it sends. A release that takes that pause for the end closes the line under
    the guest, which then logs a failed send. The arm runs more cycles until
    both ways have lost a packet, and fails when they never do.
    """
    async with lossy_network(
        _BACKEND_NE[backend], percent=_LOSS_PERCENT, expire=_TEST_BOUND_S
    ) as lacking:
        await _assert_clean(backend, arm, lacking=lacking)
