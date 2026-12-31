"""The toolchain proofs' refusal control: what it asks, and what it leaves on the guests.

Two fake guests stand for the lab's two module hosts; no host is asked and nothing is loaded.
"""

import asyncio
import re
from types import SimpleNamespace

import pytest

from tests._fixtures.module_hosts import CleanupError, KernelReleaseError, module_hosts
from tests.e2e.cov import test_kmodcov_toolchains_e2e as toolchains

HOSTS = module_hosts()
FOREIGN = "/tmp/foreign.ko"


def _ok(output: str = "", value=None):
    return SimpleNamespace(is_ok=True, msg="", value=value, only=SimpleNamespace(output=output))


def _failed(msg: str):
    return SimpleNamespace(is_ok=False, msg=msg, value=None, only=SimpleNamespace(output=msg))


class Guest:
    """A module guest that answers what the control asks and records it."""

    def __init__(self, host_id: str, release: str) -> None:
        self.id = host_id
        self.release = release
        self.calls: "list[str]" = []
        self.resident = {"otto_kmod_demo2", "otto_kmod_demo", "otto_kmodcov"}
        self.loaded_any = False
        self.refuse_from_the_start = False
        self.staged: "list[str]" = []
        self.refuse_unload: "set[str]" = set()
        self.keep: "set[str]" = set()
        self.marker = ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def verify_connection(self):
        self.calls.append("verify")

    async def run(self, command: str, sudo: bool = False):
        self.calls.append(command)
        if command == "uname -r":
            return _ok(self.release)
        if command == "cat /proc/modules":
            return _ok("".join(f"{name} 16384 0 - Live 0x0\n" for name in sorted(self.resident)))
        if found := re.search(r"echo (kmodcov-control \w+)", command):
            self.marker = found[1]
            return _ok()
        if "dmesg" in command:
            return _ok(f"{self.marker}\nthe refusal\n")
        raise AssertionError(command)

    async def unload(self, name: str):
        self.calls.append(f"unload {name}")
        if (self.loaded_any or self.refuse_from_the_start) and name in self.refuse_unload:
            return _failed(f"{name}: busy")
        if not self.loaded_any or name not in self.keep:
            self.resident.discard(name)
        return _ok()

    async def load(self, path, name=None, params="", delete=False):
        self.calls.append(f"load {name}")
        if not delete:
            self.staged.append(name)
        self.loaded_any = True
        self.resident.add(name)
        if name == toolchains._DEMO:
            self.resident.discard(name)
            return _failed("refused")
        return _ok()

    async def lsmod(self):
        self.calls.append("lsmod")
        return _ok(value=sorted(self.resident))


@pytest.fixture
def pair():
    first, second = (Guest(i, HOSTS.kernel_release) for i in HOSTS.ids)
    return first, second


def _control(guests):
    return asyncio.run(toolchains._refusal_in(list(guests), FOREIGN))


def test_a_healthy_pair_is_asked_and_the_control_runs_on_the_first(pair):
    first, second = pair
    loaded, log, resident = _control(pair)
    assert loaded is False
    assert "the refusal" in log
    assert toolchains._DEMO not in resident
    assert "uname -r" in first.calls
    assert "uname -r" in second.calls
    assert f"load {toolchains._LIBRARY}" in first.calls
    assert not any(c.startswith("load") for c in second.calls)
    assert first.staged == [], "a module file left on the guest"


def test_a_second_guest_on_another_release_is_refused_before_anything_is_loaded(pair):
    first, second = pair
    second.release = "5.4.0-1-generic"
    with pytest.raises(KernelReleaseError, match=second.id):
        _control(pair)
    assert not any(c.startswith(("load", "unload")) for c in first.calls + second.calls)


def test_a_removal_that_failed_is_an_error_and_the_others_are_still_tried(pair):
    first, _second = pair
    first.refuse_unload = {toolchains._DEMO2}
    with pytest.raises(CleanupError, match="busy"):
        _control(pair)
    tail = [c for c in first.calls if c.startswith("unload")][-3:]
    assert tail == [f"unload {name}" for name in toolchains.DEMO_MODULES]


def test_a_removal_that_failed_before_the_control_is_an_error_and_nothing_is_loaded(pair):
    first, _second = pair
    first.refuse_unload = {toolchains.DEMO_MODULES[0]}
    first.refuse_from_the_start = True
    with pytest.raises(CleanupError, match="busy"):
        _control(pair)
    unloads = [c for c in first.calls if c.startswith("unload")]
    assert unloads == [f"unload {name}" for name in toolchains.DEMO_MODULES]
    assert not any(c.startswith("load") for c in first.calls)


def test_a_module_still_loaded_afterwards_is_an_error(pair):
    first, _second = pair
    first.keep = {toolchains._LIBRARY}
    with pytest.raises(CleanupError, match=f"module {toolchains._LIBRARY} is still loaded"):
        _control(pair)
