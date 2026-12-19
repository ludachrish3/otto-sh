"""Fixtures for the refresher's tests: a recorded spawn, a dead pid and an in-process run."""

import os
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import pytest

from otto import subcache_refresh as sr
from otto.config import completion_cache as cc
from otto.config import refresher
from tests._fixtures.subcache_records import complete_payload

_POPEN = subprocess.Popen
"""The real ``Popen``, for a fixture that must start a process while ``popen`` records spawns."""


class FakeChild:
    """A refresher ``Popen`` that starts nothing: its argv, keyword arguments and a live pid."""

    def __init__(self, args: "list[str]", **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs
        # Alive, and not this process: a TAB's pid and its child's must differ.
        self.pid = os.getppid()

    @property
    def env(self) -> "dict[str, str]":
        return self.kwargs["env"]


@pytest.fixture
def popen(monkeypatch) -> "list[FakeChild]":
    """Record every refresher spawn instead of starting one; the list of children."""
    children: list[FakeChild] = []

    def fake(args, **kwargs):
        child = FakeChild(args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", fake)
    return children


@pytest.fixture
def dead_pid() -> int:
    """A pid that was this host's and is gone (started, exited and reaped)."""
    child = _POPEN([sys.executable, "-c", ""])
    child.wait()
    return child.pid


@pytest.fixture
def niced(monkeypatch) -> "list[int]":
    """Record the refresher's ``os.nice`` calls instead of lowering the test worker's priority."""
    calls: list[int] = []
    monkeypatch.setattr(os, "nice", lambda increment: calls.append(increment) or 0)
    return calls


@pytest.fixture
def run_refresher(tmp_path, monkeypatch, niced) -> "Callable[..., int]":
    """Run :func:`refresher_main` in this process over the workspace ``tmp_path / "ws"``.

    The lock is claimed for it first, as the TAB does; *builders* and
    *checks* fill the refresher's tables for the run; *load* is the bootstrap.
    """
    workspace = tmp_path / "ws"
    monkeypatch.setattr(cc, "workspace_cache_home", lambda home=None: workspace)
    for var in (sr.READY_FD_ENV_VAR, sr.REFRESH_IDS_ENV_VAR, sr.GENERATION_ENV_VAR):
        monkeypatch.delenv(var, raising=False)

    def run(
        ids: "list[str]",
        builders: "dict[str, Any]",
        *,
        checks: "dict[str, Any] | None" = None,
        load: "Callable[[], Any] | None" = None,
        ready_fd: "int | None" = None,
    ) -> int:
        for sub_id, builder in builders.items():
            monkeypatch.setitem(refresher.BUILDERS, sub_id, _completing(sub_id, builder))
        for sub_id, check in (checks or {}).items():
            monkeypatch.setitem(refresher.CHECKS, sub_id, check)
        generation = sr.workspace_lock(str(workspace)).claim(os.getpid())
        assert generation is not None
        monkeypatch.setenv(sr.GENERATION_ENV_VAR, generation)
        monkeypatch.setenv(sr.REFRESH_IDS_ENV_VAR, ",".join(ids))
        if ready_fd is not None:
            monkeypatch.setenv(sr.READY_FD_ENV_VAR, str(ready_fd))
        return refresher.refresher_main(load or _no_bootstrap, lambda _projects: None)

    return run


def _completing(sub_id: str, builder: "Callable[[Any], Any]") -> "Callable[[Any], Any]":
    """*builder*, its payload given every key *sub_id*'s spec holds (``complete_payload``)."""

    def build(ctx: Any) -> Any:
        built = builder(ctx)
        if built is None:
            return None
        return built._replace(payload=complete_payload(sub_id, built.payload))

    return build


def _no_bootstrap() -> Any:
    raise AssertionError("this run needs no bootstrap")
