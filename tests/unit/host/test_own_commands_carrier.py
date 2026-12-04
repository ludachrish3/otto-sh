"""The ``owned`` carrier: a command otto wrote reaches its frame marked otto's own (#1405).

otto types its own commands inside the frame's own-command wrapper
(:meth:`~otto.host.command_frame.BashFrame.own_body`), so a user's alias
cannot rewrite them. What decides the wrapping is one keyword, ``owned``,
carried from otto's private entries (``_exec_own``, ``_run_in_turn``, the
sudo probe) down every host and session-manager hop to
:func:`~otto.host.session.render_payload`. Each test drives a real path and
reads what the frame was handed, through a spy on ``render_payload``.

Two contracts ride along. A receiver written before the keyword (a session
manager's stand-in, a ``_run_one`` or ``_run_exec`` override) sees an unowned
call exactly as before, because ``owned`` is passed only when set; and the
one crossing into a family's ``_run_exec`` passes it only to an override that
says it takes it (``_takes_own``).
"""

import inspect
from typing import Any
from unittest.mock import AsyncMock

import pytest

from otto.host import session as session_mod
from otto.host.command_frame import BashFrame, ExecInput
from otto.host.docker_host import DockerContainerHost
from otto.host.host import (
    _TAKES_KEYWORD,
    _exec_needs_shell,
    _owned_choice,
    _takes_own,
    own_exec_needs_shell,
)
from otto.host.session import SessionManager
from otto.host.unix_host import UnixHost
from otto.logger.mode import ExecLogContext, LogMode
from otto.result import CommandResult, NotRunResult
from otto.utils import Status
from tests._fixtures.fake_shell import parse_bash_frame
from tests.conftest import active_context
from tests.unit.host._exec_log import all_records, close_ssh_parent, ssh_parent_over_shells
from tests.unit.host._pty_session import PTY_SHELLS, console_session
from tests.unit.host.conftest import _SYNTHETIC, _owned_of
from tests.unit.host.test_host_exec_core import _Recording
from tests.unit.host.test_privilege import _host_with_userland
from tests.unit.host.test_sudo_form import _ADMIN, _record_exec_one
from tests.unit.host.test_terminal_switch import _EitherConnection, _unix

# ---------------------------------------------------------------------------
# Each entry reaches the frame owned
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_own_exec_reaches_the_frame_owned_on_a_pooled_session(piped, frames):
    host, _conn = piped
    assert (await host._exec_own("true")).retcode == 0
    assert _owned_of(frames, "true") == [True]
    frames.clear()
    assert (await host.exec("true")).retcode == 0
    assert _owned_of(frames, "true") == [False]


@pytest.mark.asyncio
async def test_an_own_exec_reaches_the_frame_owned_on_a_console(frames, monkeypatch):
    from tests.unit.host.test_unix_host import TestConsoleTermTransfers

    reached: list[dict[str, Any]] = []
    real = SessionManager.exec_on_default_session

    async def spy(self, **kw):
        reached.append(kw)
        return await real(self, **kw)

    monkeypatch.setattr(SessionManager, "exec_on_default_session", spy)
    async with console_session(PTY_SHELLS[0]) as s:
        host = TestConsoleTermTransfers()._console_host()
        host._live_session_mgr()._session = s
        assert (await host._exec_own("true")).retcode == 0
        assert (await host.exec("true")).retcode == 0
    assert [kw.get("owned") for kw in reached] == [True, None]
    assert _owned_of(frames, "true") == [True, False]


@pytest.mark.asyncio
async def test_an_owned_run_reaches_the_frame_owned(piped, frames):
    host, _conn = piped
    async with host._host_entry("run"):
        r = await host._run_in_turn(
            "true", expects=None, timeout=5, log=LogMode.NEVER, sudo=False, user=None, owned=True
        )
    assert r.only.retcode == 0
    assert _owned_of(frames, "true") == [True]
    frames.clear()
    assert (await host.run("true")).only.retcode == 0
    assert _owned_of(frames, "true") == [False]


@pytest.mark.asyncio
async def test_the_delegated_and_spawned_execs_are_owned(piped, frames):
    host, _conn = piped
    xl = ExecLogContext(
        command="true",
        mode=LogMode.NEVER,
        log_command=lambda _c, _m: None,
        log_output=lambda _o, _m: None,
    )
    assert (await host._exec_delegated("true", exec_log=xl, expects=None, timeout=5)).retcode == 0
    assert (await (await host._exec_spawned("true", timeout=5))).retcode == 0
    assert _owned_of(frames, "true") == [True, True]


@pytest.mark.asyncio
async def test_the_sudo_probe_is_owned():
    host = await _host_with_userland("sudo", _ADMIN)
    seen = _record_exec_one(host, [CommandResult(status=Status.Success, output="", retcode=0)])
    assert await host._probe_sudo_shell(None) is True
    (probe,) = seen
    assert probe["owned"] is True
    assert probe["needs_shell"] is True


# ---------------------------------------------------------------------------
# Receivers written before the keyword
# ---------------------------------------------------------------------------


class _PreKeywordRunOne(_Recording):
    """A ``_run_one`` override with the signature it had before ``owned``."""

    async def _run_one(
        self, cmd, timeout, expects=None, log=LogMode.NORMAL, user=None, exec_escapes=False
    ):
        self.run_calls.append({"cmd": cmd})
        return CommandResult(status=Status.Success, output="out", command=cmd, retcode=0)


def _close_the_entries(mgr: SessionManager) -> "list[str]":
    """Give *mgr* ``run_cmd`` and ``exec_pooled`` with the signatures they had before ``owned``.

    A stand-in's entries, on an otherwise real manager: anything else the host
    reads of its manager is the real one's.
    """
    calls: list[str] = []

    async def run_cmd(
        *,
        cmd,
        expects=None,
        timeout=5.0,
        log=LogMode.NORMAL,
        write_progress=None,
        exec_input=None,
        terminal=None,
        exec_escapes=False,
    ):
        calls.append(f"run:{cmd}")
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

    async def exec_pooled(
        *, cmd, timeout, log, expects=None, user=None, exec_input=None, plain=False
    ):
        calls.append(f"exec:{cmd}")
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

    mgr.run_cmd = run_cmd  # ty: ignore[invalid-assignment]
    mgr.exec_pooled = exec_pooled  # ty: ignore[invalid-assignment]
    return calls


@pytest.mark.asyncio
async def test_an_unowned_call_passes_no_owned_keyword():
    host = _unix()
    calls = _close_the_entries(host._session_mgr)
    assert (await host.run("true")).only.retcode == 0
    assert (await host.exec("true")).retcode == 0
    assert calls == ["run:true", "exec:true"]

    # A `_run_one` override written before the keyword serves an unowned run
    # and exec alike; only an owned call needs a receiver that takes it.
    rec = _PreKeywordRunOne()
    assert (await rec.run("true")).only.retcode == 0
    assert (await rec.exec("true")).retcode == 0
    assert rec.run_calls[0]["cmd"] == "true"
    assert rec.exec_calls[0]["owned"] is False
    async with rec._host_entry("run"):
        with pytest.raises(TypeError, match="owned"):
            await rec._run_in_turn(
                "true",
                expects=None,
                timeout=5,
                log=LogMode.NEVER,
                sudo=False,
                user=None,
                owned=True,
            )


def test_owned_choice_passes_the_keyword_only_when_set():
    assert _owned_choice(False) == {}
    assert _owned_choice(True) == {"owned": True}


@pytest.mark.asyncio
async def test_a_run_exec_override_without_owned_runs_unwrapped(tmp_path, frames):
    class _OldRunExec(UnixHost):
        async def _run_exec(self, *, cmd, timeout, log, user, expects, exec_input, plain):
            return await self._exec_on_manager(
                cmd=cmd,
                timeout=timeout,
                log=log,
                user=user,
                expects=expects,
                exec_input=exec_input,
                plain=plain,
            )

    host = _OldRunExec(  # ty: ignore[invalid-argument-type]
        ip="10.0.0.1",
        element=_unix().element,
        creds=_unix().creds,
        term="ssh",
        log=LogMode.QUIET,
    )
    conn = _EitherConnection(tmp_path)
    host._connections.ssh = AsyncMock(return_value=conn)  # ty: ignore[invalid-assignment]
    try:
        assert (await host._exec_own("true")).retcode == 0
    finally:
        await host.close()
        await conn.reap()
    assert _owned_of(frames, "true") == [False]


# ---------------------------------------------------------------------------
# _takes_own: the one test of "does this method accept the keyword"
# ---------------------------------------------------------------------------


class _Methods:
    async def keyword_only(self, *, _own=False):
        return _own

    async def positional_or_keyword(self, cmd, owned=False):
        return owned

    async def positional_only(self, owned=False, /):
        return owned

    async def kwargs_only(self, **kwargs):
        return kwargs


def test_takes_own_reads_the_keyword_and_caches_by_function_and_name():
    m = _Methods()
    assert _takes_own(m.keyword_only) is True
    assert _takes_own(m.positional_or_keyword, "owned") is True
    assert _takes_own(m.positional_only, "owned") is False
    assert _takes_own(m.kwargs_only) is False
    assert _takes_own(m.kwargs_only, "owned") is False
    assert _takes_own(AsyncMock()) is False
    with pytest.raises(ValueError, match="no signature found"):
        inspect.signature(max)  # a builtin with no one signature
    assert _takes_own(max) is False
    not_callable = object()
    with pytest.raises(TypeError):
        inspect.signature(not_callable)
    assert _takes_own(not_callable) is False

    # An instance attribute that replaces the method is judged by the replacement.
    async def replacement(*, owned=False):
        return owned

    m.kwargs_only = replacement  # ty: ignore[invalid-assignment]
    assert _takes_own(m.kwargs_only, "owned") is True

    # The cache key is (the function behind the method, the name): one
    # function asked about two names gets two answers, each cached.
    assert _takes_own(m.keyword_only, "_own") is True
    assert _takes_own(m.keyword_only, "owned") is False
    func = _Methods.keyword_only
    assert _TAKES_KEYWORD[(func, "_own")] is True
    assert _TAKES_KEYWORD[(func, "owned")] is False


class _Unhashable:
    """A callable instance with ``__eq__`` and no ``__hash__``: it cannot be a dict key."""

    __hash__ = None  # ty: ignore[invalid-assignment]

    def __eq__(self, other: object) -> bool:
        return self is other

    async def __call__(self, *, _own: bool = False) -> bool:
        return _own


def test_takes_own_caches_only_bound_methods():
    """Only a bound method's class function is cached; anything else is read afresh, uncached."""
    before = dict(_TAKES_KEYWORD)

    unhashable = _Unhashable()
    with pytest.raises(TypeError, match="unhashable"):
        hash(unhashable)
    assert _takes_own(unhashable) is True

    mock = AsyncMock()
    assert _takes_own(mock) is False
    assert _takes_own(mock, "owned") is False

    async def closure(*, owned=False):
        return owned

    assert _takes_own(closure, "owned") is True
    assert dict(_TAKES_KEYWORD) == before

    m = _Methods()
    assert _takes_own(m.positional_or_keyword, "owned") is True
    assert set(_TAKES_KEYWORD) - set(before) <= {(_Methods.positional_or_keyword, "owned")}
    assert _TAKES_KEYWORD[(_Methods.positional_or_keyword, "owned")] is True


# ---------------------------------------------------------------------------
# What is logged and declined names otto's command, never the wrapper
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_log_and_a_dry_run_name_otto_s_command_not_the_wrapper(tmp_path):
    host, dial = ssh_parent_over_shells(UnixHost, tmp_path)
    try:
        with all_records() as records:
            assert (await host._exec_own("rm -f /tmp/x")).retcode == 0
    finally:
        await close_ssh_parent(host, dial)
    # The host's command and output records: the DEBUG wire-payload record is
    # a diagnostic of the session, untagged, and is left out.
    mine = [r.getMessage() for r in records if getattr(r, "host", None) is host]
    assert any("rm -f /tmp/x" in m for m in mine), mine
    assert not [m for m in mine if "\\unalias" in m], mine

    dry = _unix()
    with active_context(dry_run=True), all_records() as records:
        declined = await dry._exec_own("rm -f /tmp/x")
    assert isinstance(declined, NotRunResult)
    assert (declined.status, declined.command) == (Status.NotRun, "rm -f /tmp/x")
    announced = [r.getMessage() for r in records if "[DRY RUN]" in r.getMessage()]
    assert announced, "the dry run announced nothing"
    assert all("rm -f /tmp/x" in m and "unalias" not in m for m in announced), announced


_DOCKER = """\
[ "$1" = exec ] || exit 99
shift
while :; do
  case "$1" in
    -i|-it) shift;;
    -u) shift 2;;
    *) break;;
  esac
done
shift
[ "$1" = sh ] && [ "$2" = -c ] || exit 98
sh -c "$3"
"""
"""A ``docker`` stand-in: runs ``docker exec [-i] [-u U] ID sh -c CMD`` as a local ``sh -c``."""


@pytest.mark.asyncio
async def test_a_containers_delegated_exec_logs_the_containers_command(tmp_path):
    from unittest.mock import patch

    parent, dial = ssh_parent_over_shells(UnixHost, tmp_path, {"docker": _DOCKER}, login=True)
    container = DockerContainerHost(
        parent=parent,
        container_id="abc123def456",
        project="project1",
        service="api",
        compose_project="otto-project1-vagrant",
    )
    container.log = LogMode.NORMAL
    try:
        with (
            patch.object(DockerContainerHost, "_ensure_running", AsyncMock(return_value=None)),
            all_records() as records,
        ):
            r = await container.exec("echo inside")
    finally:
        await close_ssh_parent(parent, dial)
    assert (r.status, r.output) == (Status.Success, "inside")
    mine = [m.getMessage() for m in records if getattr(m, "host", None) is container]
    assert any(m.endswith("echo inside") for m in mine), mine
    tagged = [m.getMessage() for m in records if getattr(m, "host", None) in (container, parent)]
    assert not [m for m in tagged if "\\unalias" in m], tagged


# ---------------------------------------------------------------------------
# terminal_by_need: the renamed keyword still predicts the mode
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_terminal_by_need_still_predicts_the_mode():
    stock = _Recording()
    await stock._exec_own("id")
    assert stock.exec_calls[0]["needs_shell"] is own_exec_needs_shell(stock) is False
    assert stock.exec_calls[0]["owned"] is True
    # A user's unset terminal wants one; otto's own entry takes only what it needs.
    assert _exec_needs_shell(for_itself=False, terminal=None, terminal_by_need=False) is True
    assert _exec_needs_shell(for_itself=False, terminal=None, terminal_by_need=True) is False
    assert _exec_needs_shell(for_itself=True, terminal=None, terminal_by_need=True) is True

    class _Overridden(_Recording):
        async def exec(self, cmd, **kw):  # ty: ignore[invalid-method-override]
            return await super().exec(cmd, **kw)

    # On a host whose exec is not otto's own, otto's command reaches the
    # public exec with terminal unset: a terminal, as a user's call gets.
    assert own_exec_needs_shell(_Overridden()) is True


# ---------------------------------------------------------------------------
# The test side's one frame reader sees through the wrapper
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("exec_input", [None, ExecInput(stdin_eof=True)])
@pytest.mark.parametrize("owned", [False, True])
def test_the_test_side_frame_reader_reads_an_owned_command_as_otto_wrote_it(exec_input, owned):
    """The scripted doubles answer otto's command, wrapped or not: the reader unwraps it."""
    cmd = "printf '%s' \"it's\""
    payload = session_mod.render_payload(
        BashFrame(), cmd, m=_SYNTHETIC, exec_input=exec_input, terminal=True, owned=owned
    )
    framed = parse_bash_frame(payload)
    assert framed is not None
    assert (framed.cmd, framed.owned, framed.isolated) == (cmd, owned, exec_input is not None)
