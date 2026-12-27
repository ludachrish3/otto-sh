"""One dispatcher sends otto's own ``run`` and ``exec`` (#1405).

:func:`~otto.host.host.exec_own` and :func:`~otto.host.host.run_own` are thin
calls of one dispatcher, ``_own_call``. An ``exec`` on a host whose ``exec`` is
otto's own (:func:`~otto.host.host.runs_stock`, the one stock test) takes the
private entry, ``_exec_own``. Every other call is the public verb, with
``_own=True`` only where that method takes the keyword. otto's own ``run``
takes it, so a stock host's ``run`` is marked ``owned`` through its one body,
and its session types the command inside the frame's own-command wrapper. An
override that declares ``_own`` opts in; one that does not (or a structural
stand-in) gets exactly the caller's keywords.

The frames spy (``frames``, in this directory's conftest) reads what each
session handed :func:`~otto.host.session.render_payload` to type.
"""

import functools
from contextlib import asynccontextmanager, nullcontext
from typing import Any
from unittest.mock import AsyncMock

import pytest

from otto.host.host import (
    DEFAULT_COMMAND_TIMEOUT,
    BaseHost,
    _exec_needs_shell,
    exec_own,
    run_own,
    runs_stock,
    runs_stock_exec,
)
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.project.plan import _replaced
from otto.result import CommandResult, Results
from otto.utils import Status
from tests.unit.host.conftest import _owned_of
from tests.unit.host.test_sudo_form import _record_exec_one
from tests.unit.host.test_terminal_switch import _EitherConnection, _unix


def _ok(cmd: str = "") -> CommandResult:
    return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)


def _of(cls: "type[UnixHost]") -> UnixHost:
    """A host of *cls* with ``_unix()``'s fields: nothing is opened until a command runs."""
    base = _unix()
    return cls(  # ty: ignore[invalid-argument-type]
        ip="10.0.0.1", element=base.element, creds=base.creds, term="ssh", log=LogMode.QUIET
    )


@asynccontextmanager
async def _piped(cls: "type[UnixHost]", tmp_path):
    """A host of *cls* whose connection opens real local shells, as the ``piped`` fixture's."""
    host = _of(cls)
    conn = _EitherConnection(tmp_path)
    host._connections.ssh = AsyncMock(return_value=conn)  # ty: ignore[invalid-assignment]
    try:
        yield host
    finally:
        await host.close()
        await conn.reap()


class _OwnExec(UnixHost):
    async def exec(self, cmd, **kw):  # ty: ignore[invalid-method-override]
        return await super().exec(cmd, **kw)


class _OwnRun(UnixHost):
    async def run(self, cmds, **kw):  # ty: ignore[invalid-method-override]
        return await super().run(cmds, **kw)


# ---------------------------------------------------------------------------
# runs_stock: the one stock test
# ---------------------------------------------------------------------------


def test_runs_stock_is_the_one_stock_test():
    plain = _unix()
    own_exec = _of(_OwnExec)
    own_run = _of(_OwnRun)
    replaced = _unix()
    replaced.exec = AsyncMock()  # ty: ignore[invalid-assignment]

    assert runs_stock(plain, "exec")
    assert runs_stock(plain, "run")
    assert not runs_stock(own_exec, "exec")
    assert runs_stock(own_exec, "run")
    assert not runs_stock(own_run, "run")
    assert runs_stock(own_run, "exec")
    # An instance-level replacement is not otto's own either.
    assert not runs_stock(replaced, "exec")
    assert runs_stock(replaced, "run")
    assert not runs_stock(object(), "exec")
    assert not runs_stock(AsyncMock(), "run")
    # Any BaseHost method, not only the two verbs.
    assert runs_stock(plain, "install")

    for host in (plain, own_exec, own_run, replaced, object()):
        assert runs_stock_exec(host) == runs_stock(host, "exec")


def test_the_plan_reads_overrides_through_runs_stock():
    class _OwnInstall(UnixHost):
        async def install(self, **kw):  # ty: ignore[invalid-method-override]
            return await super().install(**kw)

    assert _replaced(_unix(), "install") is None
    replaced = _of(_OwnInstall)
    assert _replaced(replaced, "install") == (
        f"`{__name__}.{_OwnInstall.__qualname__}.install` replaces the default"
    )
    instance = _unix()
    instance.install = AsyncMock()  # ty: ignore[invalid-assignment]
    assert _replaced(instance, "install") is not None


# ---------------------------------------------------------------------------
# _own_call: the private entry, the opted-in override, the plain public verb
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_stock_exec_takes_the_private_entry(monkeypatch):
    own_exec = AsyncMock(return_value=_ok("x"))
    monkeypatch.setattr(BaseHost, "_exec_own", own_exec)
    await exec_own(_unix(), "x", timeout=3)
    own_exec.assert_awaited_once_with("x", timeout=3)


@pytest.mark.asyncio
async def test_a_stock_run_is_the_public_run_with_own(piped, frames, monkeypatch):
    """A stock host's ``run_own`` is ``BaseHost.run`` itself: one sequence for a run."""
    host, _conn = piped
    calls: list[dict[str, Any]] = []
    real = BaseHost.run

    # Wrapped, so the signature `_own_call` reads is BaseHost.run's own.
    @functools.wraps(real)
    async def spy(self, cmds, **kw):
        calls.append(kw)
        return await real(self, cmds, **kw)

    monkeypatch.setattr(BaseHost, "run", spy)
    assert (await run_own(host, "true", timeout=5)).only.retcode == 0
    assert calls == [{"timeout": 5, "_own": True}]
    assert _owned_of(frames, "true") == [True]


@pytest.mark.asyncio
async def test_an_override_that_declares_own_receives_it(tmp_path, frames):
    got: list[tuple[str, bool]] = []

    class _OptsIn(UnixHost):
        async def exec(self, cmd, *, _own: bool = False, **kw):  # ty: ignore[invalid-method-override]
            got.append(("exec", _own))
            return await super().exec(cmd, _own=_own, **kw)

        async def run(self, cmds, *, _own: bool = False, **kw):  # ty: ignore[invalid-method-override]
            got.append(("run", _own))
            return await super().run(cmds, _own=_own, **kw)

    async with _piped(_OptsIn, tmp_path) as host:
        assert (await exec_own(host, "true")).retcode == 0
        assert (await run_own(host, "true")).only.retcode == 0
        assert got == [("exec", True), ("run", True)]
        assert _owned_of(frames, "true") == [True, True]

        got.clear()
        frames.clear()
        assert (await host.exec("true")).retcode == 0
        assert (await host.run("true")).only.retcode == 0
    assert got == [("exec", False), ("run", False)]
    assert _owned_of(frames, "true") == [False, False]


@pytest.mark.asyncio
async def test_an_override_without_own_gets_none():
    got: list[tuple[str, dict[str, Any]]] = []

    class _Closed(UnixHost):
        async def exec(self, cmd, **kw):  # ty: ignore[invalid-method-override]
            got.append(("exec", kw))
            return _ok(cmd)

        async def run(  # ty: ignore[invalid-method-override]
            self, cmds, *, timeout=DEFAULT_COMMAND_TIMEOUT, log=LogMode.NORMAL
        ):
            got.append(("run", {"timeout": timeout, "log": log}))
            return Results.collect(items=[_ok(cmds)])

    host = _of(_Closed)
    await exec_own(host, "x", timeout=3)
    await run_own(host, "x", timeout=3)
    assert got == [
        ("exec", {"timeout": 3}),
        ("run", {"timeout": 3, "log": LogMode.NORMAL}),
    ]


@pytest.mark.asyncio
async def test_a_stock_exec_with_an_overridden_run_reaches_the_override(monkeypatch):
    reached: list[str] = []
    own_exec = AsyncMock(return_value=_ok("x"))
    monkeypatch.setattr(BaseHost, "_exec_own", own_exec)

    class _RunOnly(UnixHost):
        async def run(self, cmds, **kw):  # ty: ignore[invalid-method-override]
            reached.append(cmds)
            return Results.collect(items=[_ok(cmds)])

    host = _of(_RunOnly)
    await run_own(host, "x")
    await exec_own(host, "y")
    assert reached == ["x"]
    own_exec.assert_awaited_once_with("y")


@pytest.mark.asyncio
async def test_a_structural_stand_in_gets_its_public_verb_and_no_own():
    mock = AsyncMock()
    await run_own(mock, "x", timeout=3)
    await exec_own(mock, "y", log=LogMode.QUIET)
    mock.run.assert_awaited_once_with("x", timeout=3)
    mock.exec.assert_awaited_once_with("y", log=LogMode.QUIET)

    got: list[tuple[str, str, dict[str, Any]]] = []

    class _Structural:
        """Implements the ``Host`` protocol's ``run`` and ``exec``, with no ``_own``."""

        async def run(self, cmds, *, timeout=DEFAULT_COMMAND_TIMEOUT, **kw):
            got.append(("run", cmds, {"timeout": timeout, **kw}))
            return Results.collect(items=[_ok(cmds)])

        async def exec(self, cmd, *, timeout=DEFAULT_COMMAND_TIMEOUT, **kw):
            got.append(("exec", cmd, {"timeout": timeout, **kw}))
            return _ok(cmd)

    stand_in = _Structural()
    await run_own(stand_in, "x", timeout=3)
    await exec_own(stand_in, "y", sudo=True)
    assert got == [
        ("run", "x", {"timeout": 3}),
        ("exec", "y", {"timeout": DEFAULT_COMMAND_TIMEOUT, "sudo": True}),
    ]


# ---------------------------------------------------------------------------
# The run(user=) recursion, and the public keyword
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_run_user_recursion_stays_owned(piped, frames, monkeypatch):
    host, _conn = piped
    assert host.capabilities.run_user.value == "switch"
    monkeypatch.setattr(host, "as_user", lambda **_: nullcontext())

    assert (await run_own(host, "true", user="bob")).only.retcode == 0
    assert _owned_of(frames, "true") == [True]
    frames.clear()
    assert (await host.run("true", user="bob")).only.retcode == 0
    assert _owned_of(frames, "true") == [False]


@pytest.mark.parametrize("owned", [False, True])
@pytest.mark.asyncio
async def test_the_run_user_recursion_passes_the_same_keywords_owned_or_not(owned, monkeypatch):
    """The owned and unowned recursions under a user switch hand the inner run one input."""
    host = _unix()
    assert host.capabilities.run_user.value == "switch"
    monkeypatch.setattr(host, "as_user", lambda **_: nullcontext())
    outer = host._run_in_turn
    inner: list[dict[str, Any]] = []

    async def spy(cmds, **kw):
        if kw["user"] is not None:
            return await outer(cmds, **kw)
        inner.append(kw)
        return Results.collect(items=[_ok(cmds)])

    monkeypatch.setattr(host, "_run_in_turn", spy)
    await host.run("true", user="bob", terminal=True, timeout=7, sudo=False, _own=owned)
    assert inner == [
        {
            "expects": None,
            "timeout": 7,
            "log": LogMode.DEFAULT,
            "sudo": False,
            "user": None,
            "terminal": True,
            "owned": owned,
        }
    ]


@pytest.mark.asyncio
async def test_public_run_and_exec_take_own(piped, frames):
    host, _conn = piped
    assert (await host.exec("true", _own=True)).retcode == 0
    assert (await host.run("true", _own=True)).only.retcode == 0
    assert _owned_of(frames, "true") == [True, True]


@pytest.mark.asyncio
async def test_the_public_own_exec_takes_the_public_default_mode():
    host = _unix()
    seen = _record_exec_one(host, [])
    await host.exec("true", _own=True)
    await host.exec("true")
    await host._exec_own("true")
    users_mode = _exec_needs_shell(for_itself=False, terminal=None, terminal_by_need=False)
    assert [call["needs_shell"] for call in seen] == [users_mode, users_mode, not users_mode]
    assert [call.get("owned") for call in seen] == [True, None, True]
