"""A console ``put`` of a new file makes the device log no error (#972).

On a Zephyr device the telnet shell is also a log backend: every log line is
written to whoever holds the console about a second after the event that caused
it. A put used to begin with ``fs rm <dest>``, which fails on a new file, so the
device logged ``failed to unlink path (-2)`` a second later, and a close landing
on that line could kill the guest's telnet backend for its life. A put now
writes and then truncates, which fails nowhere on the sunny-day path.

The test puts a NEW file, then runs a command that must fail and waits until the
guest's own journal on its hop (the shared
:class:`~tests.integration.host._hop_journal.HopJournal`) shows that error. The
guest logs in order, so everything the put caused is there by then, and that one
error must be the only one since the test began. Lines are judged by the guest's
clock (:mod:`tests._fixtures.guest_log`), because a line that the test before
caused can still arrive in this one. The guests whose only term is ``console``
(behind ser2net) have no unit mapping and are left out, exactly as in
``test_console_release_bed``.
"""

import uuid
from pathlib import Path

import pytest

from otto.host.factory import create_host_from_dict
from otto.utils import Status
from tests._fixtures.console_release_arms import texts_of
from tests._fixtures.guest_log import (
    errors_beside_control,
    read_to_control,
    read_uptime,
    run_control,
)
from tests.conftest import _ZEPHYR_BACKEND_NE as _BACKEND_NE
from tests.conftest import element_for, host_data
from tests.integration.host._hop_journal import GUESTS, open_journal

pytestmark = [pytest.mark.embedded, pytest.mark.timeout(120)]

# The guest logs a line about a second after its cause. This only ends the wait for a
# line that never comes.
_LOG_TIMEOUT = 30.0


@GUESTS
@pytest.mark.asyncio
async def test_put_of_a_new_file_logs_no_device_error(backend: str, tmp_path: Path) -> None:
    ne = _BACKEND_NE[backend]
    data = {**host_data(ne), "log": "quiet"}
    host = create_host_from_dict(data, element=element_for(ne))
    mount = host.filesystem.mount
    assert mount is not None, f"{backend} has no filesystem to put to"
    # A name no earlier run left behind, so the file is NEW on the device.
    name = f"put972_{uuid.uuid4().hex[:8]}.bin"
    src = tmp_path / name
    src.write_bytes(b"otto 972 new file\n")

    async with open_journal(backend) as journal:
        position = await journal.mark()

        async def read() -> list[str]:
            return texts_of(await journal.since(position), journal.unit)

        try:
            start = await read_uptime(host)
            result = await host.put([src], Path(mount))
            assert result.status == Status.Success, result.msg
            # Removing a file that exists logs nothing, so the cleanup is judged too.
            await host.rm(f"{mount}/{name}")
            control = await run_control(host)
            reading = await read_to_control(read, control, _LOG_TIMEOUT)
        finally:
            await host.close()
    assert reading.error is None, reading.error
    bad = errors_beside_control(reading.lines, start, control)
    assert bad == [], f"the guest logged an error during a put of a new file: {bad}"
