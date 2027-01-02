"""``accepts_iac_nop`` against a real BusyBox ``telnetd`` behind a real ssh hop (#2542).

The unit tests prove what otto sends to a model server. Here the server, its
terminal and the hop are real: each piece of output is answered with the two
bytes at once, unless other bytes wait to be sent, and the shell reads every
command as it was typed.
"""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from otto.host.factory import create_host_from_dict
from otto.host.survey import run_survey
from otto.host.telnet import NOOPS_BETWEEN_WRITES
from tests._fixtures._host_pool import lease_unix_host
from tests._fixtures.labdata import element_for, host_data

from .conftest import _build_guest, _require_guest

_NOP = b"\xff\xf1"
_COMMANDS = 20
_OLDEST, _NEWEST = "bb1161", "bb1350"
_DIRECT = "test1"
HOP_ID = "test1"
"""The hop ``hop_on_this_loop`` (tests/integration/conftest.py) rebuilds per test and closes."""


@pytest.fixture
def element(request) -> Iterator[str]:
    """The host to log in to: a guest that answers, or the leased ``test1``."""
    if request.param != _DIRECT:
        _require_guest(request.param)
        yield request.param
        return
    with lease_unix_host((_DIRECT,)) as leased:
        yield leased


def _telnet_host(element: str, *, accepts: bool) -> Any:
    """Build the host over telnet with the setting; its lab entry stays as it is."""
    entry = host_data(element)
    overrides = {
        "term": "telnet",
        "telnet_options": {**entry.get("telnet_options", {}), "accepts_iac_nop": accepts},
    }
    if element == _DIRECT:
        return create_host_from_dict({**entry, **overrides}, element=element_for(element))
    host, _version = _build_guest(element, **overrides)
    return host


@pytest.mark.timeout(120)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("element", "accepts", "answers"),
    [
        (_OLDEST, True, True),
        (_NEWEST, True, True),
        (_NEWEST, False, False),
        (_DIRECT, True, False),  # a direct connection: nothing is sent, whatever the setting says
    ],
    ids=["oldest-on", "newest-on", "newest-off", "direct-on"],
    indirect=["element"],
)
async def test_the_output_of_each_command_behind_the_hop_is_answered(element, accepts, answers):
    host = _telnet_host(element, accepts=accepts)
    try:
        await host.run("true")
        client = host._connections._telnet_conn
        transport = client.writer.transport
        # What happened on the stream, in order. Output is recorded as the reader
        # gets it, before otto decodes it, and with whether bytes waited to be sent
        # then: those carry the acknowledgement themselves, so no answer is due.
        happened: list[tuple[str, bytes]] = []
        hear, send = client.reader.feed_data, transport.write

        def heard(data: bytes) -> None:
            # A NUL alone can be the second half of a line end, which is no output.
            if data.strip(b"\x00"):
                waiting = transport.get_write_buffer_size()
                happened.append(("output-while-writing" if waiting else "output", bytes(data)))
            hear(data)

        def sent(data: bytes) -> None:
            happened.append(("sent", bytes(data)))
            send(data)

        with (
            patch.object(client.reader, "feed_data", heard),
            patch.object(transport, "write", sent),
        ):
            for count in range(_COMMANDS):
                done = (await host.run(f"echo first-{count}; echo second-{count}")).only
                assert (done.retcode, done.output.split()) == (
                    0,
                    [f"first-{count}", f"second-{count}"],
                )
    finally:
        await host.close()
    everything = [data for what, data in happened if what == "sent"]
    assert (_NOP in everything) is answers
    # Never inside something else that was sent.
    assert all(data == _NOP or _NOP not in data for data in everything)
    if answers:
        left = 0  # how many answers are due until the next ordinary write
        for at, (what, data) in enumerate(happened):
            if what == "output" and left:
                assert happened[at + 1 : at + 2] == [("sent", _NOP)], happened[: at + 2]
            elif data == _NOP:
                left -= 1
            elif what == "sent" and not data.startswith(b"\xff"):  # no telnet command
                left = NOOPS_BETWEEN_WRITES


@pytest.mark.timeout(180)
@pytest.mark.asyncio
@pytest.mark.parametrize("element", [_OLDEST, _NEWEST], ids=["oldest", "newest"], indirect=True)
async def test_probe_sees_that_the_word_arrives_intact(hop_on_this_loop, element):
    """Whatever the lab entry says of the setting: the survey measures, it does not read."""
    host, _version = _build_guest(element, term="telnet")
    declared = host_data(element).get("telnet_options", {}).get("accepts_iac_nop", False)
    try:
        found = await run_survey(host)
        assert found.noop is not None
        assert (found.noop.term, found.noop.on) == ("telnet", declared)
        assert found.noop.answer.intact, found.noop
        assert (await host.run("echo fine")).only.output == "fine"
    finally:
        await host.close()
