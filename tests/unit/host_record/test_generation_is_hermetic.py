"""Generation reaches nothing outside the process, leaves nothing patched, and repeats itself."""

import os
import socket
import subprocess

import pytest

from ._generate import RECORD_DIR, check_steps, collected, generate, run_call
from ._install import Clock, Patch, all_patches, installed
from ._ledger import HarnessFault, Ledger
from ._marks import GENERATION
from ._record import Recorder, canonical
from .scenarios_ssh import build_world


@GENERATION
@pytest.mark.asyncio
async def test_generation_creates_no_socket_starts_no_process_and_sends_no_signal():
    generation = await collected("unix-ssh")
    assert generation.faults == []

    ledger = Ledger()
    with installed(build_world("base"), Recorder(ledger), ledger):
        with pytest.raises(HarnessFault):
            socket.socket()
        with pytest.raises(HarnessFault):
            subprocess.Popen(["true"])  # noqa: ASYNC220 -- refused before it starts
        with pytest.raises(HarnessFault):
            os.kill(os.getpid(), 0)
    assert [fault.split(" ", 2)[1] for fault in ledger.faults] == [
        "socket.__new__",
        "subprocess.Popen",
        "os.kill",
    ]


@pytest.mark.asyncio
async def test_every_patch_is_restored():
    ledger = Ledger()
    recorder = Recorder(ledger)
    world = build_world("base")
    targets = [(p.target, p.name) for p in all_patches(world, recorder, ledger, Clock())]
    originals = [getattr(target, name) for target, name in targets]
    owned = [_own(t, n) for t, n in targets]
    raw = [vars(t)[n] if o else None for (t, n), o in zip(targets, owned, strict=True)]
    inside = []

    def leave_early() -> None:
        with installed(world, recorder, ledger):
            inside.extend(getattr(t, n) for t, n in targets)
            raise RuntimeError("leave early")

    with pytest.raises(RuntimeError):
        leave_early()
    assert not any(now is o for now, o in zip(inside, originals, strict=True))
    assert all(getattr(t, n) is o for (t, n), o in zip(targets, originals, strict=True))
    from .calls import calls_for
    from .scenarios import scenarios

    ssh = scenarios()["unix-ssh"]
    await run_call(ssh, calls_for(ssh)[0], dry_run=False)
    assert all(getattr(t, n) is o for (t, n), o in zip(targets, originals, strict=True))
    assert [_own(t, n) for t, n in targets] == owned
    after = [vars(t)[n] if o else None for (t, n), o in zip(targets, owned, strict=True)]
    assert all(a is b for a, b in zip(after, raw, strict=True))


def _own(target, name) -> bool:
    try:
        return name in vars(target)
    except TypeError:
        return True


class _Base:
    flag = 0

    def hook(self) -> str:
        return "base"


class _Derived(_Base):
    pass


def _with_extra(monkeypatch, *extra: Patch) -> None:
    from . import _install

    real = _install.all_patches
    monkeypatch.setattr(_install, "all_patches", lambda *a, **k: [*real(*a, **k), *extra])


@pytest.mark.asyncio
async def test_an_inherited_name_is_inherited_again_after_the_restore(monkeypatch):
    _with_extra(monkeypatch, Patch(_Derived, "hook", lambda self: "patched"))
    ledger = Ledger()
    with installed(build_world("base"), Recorder(ledger), ledger):
        assert _Derived().hook() == "patched"
    assert "hook" not in vars(_Derived)
    assert _Derived().hook() == "base"


@pytest.mark.asyncio
async def test_on_exit_runs_once_on_a_normal_exit_and_once_when_the_body_raises(monkeypatch):
    calls = []

    def broken() -> None:
        raise OSError("teardown broke")

    _with_extra(
        monkeypatch,
        Patch(_Derived, "hook", lambda self: "patched", on_exit=lambda: calls.append("hook")),
        Patch(_Base, "flag", 1, on_exit=broken),
    )
    world = build_world("base")
    ledger = Ledger()
    with installed(world, Recorder(ledger), ledger):
        pass
    assert calls == ["hook"]
    assert ledger.faults == ["teardown: flag: OSError: teardown broke"]
    with pytest.raises(RuntimeError), installed(world, Recorder(Ledger()), Ledger()):
        raise RuntimeError("the body raised")
    assert calls == ["hook", "hook"]
    assert _Base.flag == 0


@GENERATION
@pytest.mark.asyncio
async def test_two_runs_are_byte_identical():
    first = canonical(await generate("unix-ssh"))
    second = canonical(await generate("unix-ssh"))
    assert first == second


def _scenario_ids() -> list[str]:
    from .scenarios import scenarios

    return list(scenarios())


@GENERATION
@pytest.mark.asyncio
@pytest.mark.parametrize("scenario_id", _scenario_ids())
async def test_no_timeout_expires_unexplained_and_nothing_waits_for_real(scenario_id):
    """Every scenario: a timeout expires only in a call otto records as timed out, or at a
    site the tables name (a thread job or a real wait would be a fault on its row)."""
    generation = await collected(scenario_id)
    assert generation.unexplained == []
    assert generation.faults == []


@pytest.mark.asyncio
async def test_an_unexplained_expiry_fails_generation(monkeypatch):
    from . import _generate

    async def faulty(scenario_id):
        return _generate.Generation({}, unexplained=["s c (live): otto/host/x.py:1"])

    monkeypatch.setattr(_generate, "collect", faulty)
    with pytest.raises(HarnessFault, match="unexplained expiry: s c"):
        await generate("unix-ssh")


def test_the_committed_steps_table_matches_the_committed_scenarios():
    assert check_steps(RECORD_DIR) == ([], [])
