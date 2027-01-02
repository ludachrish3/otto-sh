"""Fixtures shared by the tunnel unit tests."""

from dataclasses import dataclass

import pytest

from otto.host import daemon


@dataclass
class SettleClock:
    now: float = 0.0


@pytest.fixture
def settle_clock(monkeypatch) -> SettleClock:
    """Run the post-kill settle (``otto.host.daemon``'s seams) on a virtual clock."""
    fake = SettleClock()

    async def no_wait(seconds: float) -> None:
        fake.now += seconds

    monkeypatch.setattr(daemon, "sleep", no_wait)
    monkeypatch.setattr(daemon, "clock", lambda: fake.now)
    return fake
