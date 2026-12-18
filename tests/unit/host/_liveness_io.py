"""The probe a liveness test sends and the answer it reads, with one fixed marker set,
and the one send/expect fake the liveness tests drive ``confirm_live`` with."""

import asyncio
import re

from otto.host.command_frame import SessionMarkers

FIXED = SessionMarkers.for_session(session_id="cafef00d")


def render(m: SessionMarkers) -> str:
    return f"probe {m.end_prefix}\n"


def pattern(m: SessionMarkers) -> re.Pattern[str]:
    return re.compile(re.escape(m.end_prefix) + r"(\d+)__")


def fixed_markers() -> SessionMarkers:
    return FIXED


class FakeIO:
    """send/expect fake: expect times out *fail_times* times, then matches.

    A timed-out read waits out its timeout first when *sleep_on_fail*. The
    *block*-th send never returns (``None``: none blocks). Each text sent,
    each read's timeout and the count of reads are kept; ``blocked`` is set
    once a send blocks and ``reading`` once a read starts.
    """

    def __init__(self, fail_times: int, sleep_on_fail: bool = False, block: "int | None" = None):
        self.sent: list[str] = []
        self.timeouts: list[float] = []
        self._fail_times = fail_times
        self._sleep_on_fail = sleep_on_fail
        self.block = block
        self.calls = 0
        self.blocked = asyncio.Event()
        self.reading = asyncio.Event()

    async def send(self, text: str) -> None:
        self.sent.append(text)
        if len(self.sent) == self.block:
            self.blocked.set()
            await asyncio.get_running_loop().create_future()

    async def expect(self, wanted: re.Pattern[str], timeout: float) -> str:
        self.calls += 1
        self.timeouts.append(timeout)
        self.reading.set()
        if self.calls <= self._fail_times:
            if self._sleep_on_fail:
                await asyncio.sleep(timeout)
            raise asyncio.TimeoutError
        return "matched"
