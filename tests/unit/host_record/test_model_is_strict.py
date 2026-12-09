"""The model answers nothing it does not know, and a fault always fails generation."""

import dataclasses

import pytest

from . import _shell, double_ssh
from ._generate import generate, run_call
from ._ledger import HarnessFault
from ._marks import GENERATION
from ._outcome import HARNESS_FAULT
from ._shell import Script, load_scripts
from .calls import Call
from .scenarios import scenarios


def _replace(monkeypatch, text: str, make) -> None:
    """Swap the recogniser whose text is *text* for ``make(it)``, for this test only."""
    load_scripts()
    scripts = list(_shell.SCRIPTS)
    index = next(i for i, s in enumerate(scripts) if s.text == text)
    scripts[index] = make(scripts[index])
    monkeypatch.setattr(_shell, "SCRIPTS", scripts)


def _scenario():
    return scenarios()["unix-ssh"]


def _call(command: str) -> Call:
    async def run(host, scenario, kind):
        return await host.run(command)

    return Call("probe", "run", None, "baseline", "", run)


@pytest.mark.asyncio
async def test_an_unknown_line_is_a_fault_and_ends_the_call():
    part, clock = await run_call(_scenario(), _call("frobnicate"), dry_run=False)
    outcome = part["outcome"]
    assert outcome["outcome"] == HARNESS_FAULT
    assert outcome["faults"] == ["shell c1.ch1: no recogniser for the command 'frobnicate'"]
    assert clock.expired == []


@GENERATION
@pytest.mark.asyncio
async def test_an_altered_script_is_a_fault(monkeypatch):
    _replace(monkeypatch, "su - {user}", lambda s: dataclasses.replace(s, text="su -- {user}"))
    with pytest.raises(HarnessFault) as raised:
        await generate("unix-ssh")
    assert "run-user-own-credential (live)" in str(raised.value)
    assert "su - bob" in str(raised.value)


@pytest.mark.asyncio
async def test_a_fault_otto_swallows_still_fails_generation(monkeypatch):
    def broken(shell, holes):
        raise RuntimeError("the double broke")

    _replace(monkeypatch, "id -un", lambda s: Script(s.step, s.text, broken))
    part, _clock = await run_call(_scenario(), _call("id -un"), dry_run=False)
    assert part["outcome"]["outcome"] == HARNESS_FAULT
    assert "RuntimeError" in part["outcome"]["faults"][0]


@pytest.mark.asyncio
async def test_a_fault_in_cleanup_fails_generation(monkeypatch):
    def close(self):
        raise RuntimeError("close is not modelled")

    monkeypatch.setattr(double_ssh._Connection, "_close", close)
    part, _clock = await run_call(_scenario(), _call("id -un"), dry_run=False)
    assert part["outcome"]["outcome"] == HARNESS_FAULT
    assert part["outcome"]["where"] == "cleanup"
    assert "ssh close: RuntimeError: close is not modelled" in part["outcome"]["faults"]
