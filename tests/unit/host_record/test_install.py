"""``installed()``: exact restores, quiet windows, and no nesting."""

import asyncio

import pytest

from . import _install
from ._install import Clock, Patch, installed
from ._ledger import HarnessFault, Ledger
from ._record import Recorder
from .scenarios_ssh import build_world


class _Holder:
    @staticmethod
    def still() -> str:
        return "static"

    @classmethod
    def made(cls) -> str:
        return "class"


def _with_extra(monkeypatch, *extra: Patch) -> None:
    real = _install.all_patches
    monkeypatch.setattr(_install, "all_patches", lambda *a, **k: [*real(*a, **k), *extra])


@pytest.mark.asyncio
async def test_a_staticmethod_and_a_classmethod_are_restored_as_themselves(monkeypatch):
    still, made = vars(_Holder)["still"], vars(_Holder)["made"]
    _with_extra(
        monkeypatch,
        Patch(_Holder, "still", staticmethod(lambda: "patched")),
        Patch(_Holder, "made", classmethod(lambda cls: "patched")),
    )
    ledger = Ledger()
    with installed(build_world("base"), Recorder(ledger), ledger):
        assert (_Holder().still(), _Holder.made()) == ("patched", "patched")
    assert vars(_Holder)["still"] is still
    assert vars(_Holder)["made"] is made
    assert (_Holder().still(), _Holder.made()) == ("static", "class")


async def _drain_to_quiet() -> None:
    """Named as a listed quiet window is, but in this file: not listed."""
    await asyncio.wait({asyncio.ensure_future(asyncio.Event().wait())}, timeout=0.01)


@pytest.mark.asyncio
async def test_a_quiet_window_is_a_delay_and_any_other_expiry_is_expired(monkeypatch):
    clock = Clock()
    patches = _install._time_patches(clock)
    for patch in patches:
        monkeypatch.setattr(patch.target, patch.name, patch.value)

    def window(suffix: str) -> tuple:
        return (_install.QuietWindow(suffix, "_drain_to_quiet", "test", lambda w: True),)

    monkeypatch.setattr(_install, "QUIET_WINDOWS", window("host_record/test_install.py"))
    await _drain_to_quiet()
    assert clock.expired == []
    assert [delay for delay, _site in clock.sleeps] == [0.01]
    monkeypatch.setattr(_install, "QUIET_WINDOWS", window("otto/host/telnet.py"))
    await _drain_to_quiet()
    assert len(clock.expired) == 1
    assert [delay for delay, _site in clock.sleeps] == [0.01]


@pytest.mark.asyncio
async def test_a_nested_installed_is_refused_and_the_outer_stays_guarded():
    world = build_world("base")
    outer, inner = Ledger(), Ledger()
    with installed(world, Recorder(outer), outer):
        with pytest.raises(HarnessFault), installed(world, Recorder(inner), inner):
            pass
        assert _install._Audit.ledger is outer
    assert inner.faults == ["installed: installed() is already in place: it does not nest"]
    assert _install._Audit.ledger is None
