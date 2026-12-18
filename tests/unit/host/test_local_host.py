import asyncio
import contextlib
import logging
import os
import pwd
import re
import shlex
import signal
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import SecretStr

from otto.host import login_proxy
from otto.host.host import (
    SuppressCommandOutput,
    _HostFilter,
    get_logging_command_output_enabled,
)
from otto.host.inventory_ref import InventoryRef
from otto.host.local_host import LocalHost
from otto.host.login_proxy import Cred
from otto.host.session import SessionManager
from otto.invocation import current_policy
from otto.logger.mode import LogMode
from otto.utils import Status, wait_for_async
from tests.conftest import active_context
from tests.unit.host.conftest import FAKE_ELEVATION_PASSWORD

# ---------------------------------------------------------------------------
# Basic construction
# ---------------------------------------------------------------------------


def test_localhost_name():
    host = LocalHost()
    assert host.name == "localhost"


def test_localhost_carries_an_empty_inventory_ref():
    """The builtin ``local`` host is never resolved from an inventory record."""
    assert LocalHost().inventory_ref == InventoryRef()


# ---------------------------------------------------------------------------
# run (session-based)  # noqa: ERA001 — section divider comment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_string_command():
    host = LocalHost()
    try:
        result = (await host.run("echo hello")).only
        assert result.status == Status.Success
        assert result.command == "echo hello"
        assert "hello" in result.output
        assert result.retcode == 0
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_run_command_with_failure():
    host = LocalHost()
    try:
        result = (await host.run("asdf_nonexistent_cmd_12345")).only
        assert result.status == Status.Failed
        assert result.retcode != 0
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_run_commands_with_success_and_failure():
    host = LocalHost()
    try:
        cmds = ["echo ok", "asdf_nonexistent_cmd_12345"]
        result = await host.run(cmds)
        assert result.status == Status.Failed
        assert result[0].status == Status.Success
        assert result[1].status == Status.Failed
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_run_one_cmd_with_output():
    host = LocalHost()
    try:
        result = await host.run(["echo hello world"])
        assert result.status == Status.Success
        assert result[0].output == "hello world"
        assert result[0].retcode == 0
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_run_multiline_output():
    host = LocalHost()
    try:
        result = (await host.run("echo line1; echo line2; echo line3")).only
        assert result.status == Status.Success
        assert result.output == "line1\nline2\nline3"
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_run_keeps_a_multi_byte_character_whole():
    """``é`` (2 bytes) and ``€`` (3 bytes) come back as themselves, never U+FFFD.

    The local shell session reads one byte at a time, so every multi-byte
    character arrives split across reads; each read decoded alone gave one
    U+FFFD per byte.
    """
    host = LocalHost()
    try:
        result = (await host.run(r"printf '\303\251\342\202\254\n'")).only
        e_acute_euro = "\N{LATIN SMALL LETTER E WITH ACUTE}\N{EURO SIGN}"
        assert result.output == e_acute_euro, repr(result.output)
    finally:
        await host.close()


# ---------------------------------------------------------------------------
# State persistence (session-based run)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cd_persists_between_commands():
    host = LocalHost()
    try:
        await host.run("cd /tmp")
        result = (await host.run("pwd")).only
        assert result.status == Status.Success
        assert result.output == "/tmp"
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_env_var_persists():
    host = LocalHost()
    try:
        await host.run("export OTTO_LOCAL_TEST=xyz789")
        result = (await host.run("echo $OTTO_LOCAL_TEST")).only
        assert result.status == Status.Success
        assert "xyz789" in result.output
    finally:
        await host.close()


# ---------------------------------------------------------------------------
# exec (stateless subprocess)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exec_basic():
    host = LocalHost()
    result = await host.exec("echo exec_test")
    assert result.status == Status.Success
    assert "exec_test" in result.output


@pytest.mark.asyncio
async def test_exec_failure():
    host = LocalHost()
    result = await host.exec("asdf_nonexistent_cmd_12345")
    assert result.status == Status.Failed
    assert result.retcode != 0


@pytest.mark.asyncio
async def test_exec_is_stateless():
    """exec() should NOT persist state between calls."""
    host = LocalHost()
    await host.exec("export OTTO_EXEC_VAR=nope")
    result = await host.exec("echo ${OTTO_EXEC_VAR:-empty}")
    assert "empty" in result.output


@pytest.mark.asyncio
async def test_exec_follows_the_python_process_s_directory_and_environment(tmp_path, monkeypatch):
    """Each call opens its own shell, so it sees the process as it is now, warm or cold."""
    host = LocalHost()
    try:
        await host.exec("true")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("OTTO_LOCAL_EXEC_VAR", "now")
        result = await host.exec('echo "$PWD $OTTO_LOCAL_EXEC_VAR"')
        assert result.output == f"{tmp_path} now"
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_exec_keeps_no_session_after_the_call():
    host = LocalHost()
    try:
        await asyncio.gather(*(host.exec("echo $$") for _ in range(3)))
        mgr = host._session_mgr
        assert not mgr._named_sessions
        assert not any(mgr._exec_pools.values())
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_a_detached_process_an_exec_left_survives_it_and_a_later_timeout(tmp_path):
    host = LocalHost()
    pid_file = tmp_path / "pid"
    try:
        await host.exec(f"setsid sh -c 'echo $$ > {pid_file}; exec sleep 60' >/dev/null 2>&1 &")
        from otto.utils import wait_for_async

        await wait_for_async(
            lambda: pid_file.exists() and pid_file.read_text().strip() != "",
            10,
            on_timeout="the detached process never started",
        )
        pid = int(pid_file.read_text())
        os.kill(pid, 0)
        timed_out = await host.exec("sleep 30", timeout=0.5)
        assert timed_out.timed_out
        os.kill(pid, 0)
    finally:
        await host.close()
        with contextlib.suppress(ProcessLookupError, ValueError, FileNotFoundError):
            os.kill(int(pid_file.read_text()), 9)


@pytest.mark.asyncio
async def test_a_background_process_that_keeps_the_exec_s_output_cannot_write_after_it(tmp_path):
    """Not promised: once the exec returns, the shell's output pipe is released.

    A process an exec left in the background that still holds the shell's
    stdout gets ``EPIPE`` on its next write; one that should outlive the call
    redirects its output (and detaches, as the survivor test above does).
    """
    pid, go, wrote, failed = (tmp_path / n for n in ("pid", "go", "wrote", "failed"))
    host = LocalHost()
    try:
        script = (
            f"trap '' PIPE; echo $$ > {pid}; "
            f"while [ ! -e {go} ]; do sleep 0.02; done; "
            f"if echo late; then touch {wrote}; else touch {failed}; fi"
        )
        # One literal argument, so the child's own shell expands `$$`.
        result = await host.exec(f"setsid sh -c {shlex.quote(script)} </dev/null &")
        assert result.retcode == 0
        await wait_for_async(
            lambda: pid.exists() and pid.read_text().endswith("\n"),
            10,
            on_timeout="the child never started",
        )
        go.touch()
        await wait_for_async(
            lambda: wrote.exists() or failed.exists(), 10, on_timeout="the child never wrote"
        )
        assert failed.exists()
        assert "late" not in result.output
    finally:
        go.touch()  # releases a child still waiting, whatever failed above
        await host.close()
        with contextlib.suppress(ProcessLookupError, ValueError, FileNotFoundError):
            os.kill(int(pid.read_text()), 9)


def _pipes_held_here() -> set[str]:
    """The pipes this process holds open, read from ``/proc/self/fd`` without yielding."""
    held = set()
    for fd in Path("/proc/self/fd").iterdir():
        with contextlib.suppress(OSError):
            link = str(fd.readlink())
            if link.startswith("pipe:"):
                held.add(link)
    return held


_PROC_FDS = pytest.mark.skipif(
    not Path("/proc/self/fd").is_dir(), reason="reads open fds from /proc/self/fd"
)


@_PROC_FDS
@pytest.mark.asyncio
async def test_an_exec_has_released_its_shell_s_output_pipe_when_it_returns(tmp_path):
    """The pipe is closed in this process before exec returns, not on a later loop turn.

    A background process that keeps the shell's output holds the pipe's write
    end, so the pipe never reaches its end: only otto's close releases the
    read end. Everything after the exec runs without yielding to the loop.
    """
    pid = tmp_path / "pid"
    host = LocalHost()
    try:
        await host.exec(f"sleep 30 </dev/null & echo $! > {pid}")
        child_output = str(Path(f"/proc/{int(pid.read_text())}/fd/1").readlink())
        assert child_output.startswith("pipe:")
        assert child_output not in _pipes_held_here()
    finally:
        await host.close()
        with contextlib.suppress(ProcessLookupError, ValueError, FileNotFoundError):
            os.kill(int(pid.read_text()), 9)


@pytest.mark.asyncio
async def test_a_local_session_close_never_waits_past_its_bound_on_pipes_still_open(monkeypatch):
    """A close whose pipes never report lost still returns, after the bound, without raising."""
    from otto.host import session as session_module
    from otto.host.session import LocalSession

    monkeypatch.setattr(session_module, "_LOCAL_EOF_EXIT_WAIT", 0.05)
    session = LocalSession()
    await session.open_transport()
    session._pipes_closed = asyncio.Event()  # never set
    # A bound that only turns a hang into a failure, never a pass.
    await asyncio.wait_for(session.close(), 10)
    assert not session.alive


def _signals_with_numbers() -> list[int]:
    numbers = [int(signal.SIGTERM)]
    if hasattr(signal, "SIGRTMIN"):
        numbers.append(int(signal.SIGRTMIN) + 1)
    return numbers


@pytest.mark.parametrize("number", _signals_with_numbers())
@pytest.mark.asyncio
async def test_a_command_killed_by_a_signal_reports_128_plus_it_and_exec_goes_on(number):
    """A child the command started and a signal killed: its status, and the exec returns."""
    host = LocalHost()
    try:
        killed = await host.exec(f"sh -c 'kill -{number} $$'", timeout=10)
        nxt = await host.exec("echo ok", timeout=10)
    finally:
        await host.close()
    assert (killed.timed_out, killed.retcode) == (False, 128 + number)
    assert (nxt.output, nxt.retcode) == ("ok", 0)


# ---------------------------------------------------------------------------
# exec / run with expects=, sudo= and user=: the pooled local shell
# ---------------------------------------------------------------------------

_INVOKING = pwd.getpwuid(os.geteuid()).pw_name
_OTHER = "otto-cf-svc"
"""A user no machine has: only the stand-in ``su - USER`` can become them."""


@pytest.fixture
def stand_in_elevation(fake_sudo_on_path, monkeypatch):
    """The stand-in ``sudo``, ``su`` and ``id`` first on ``PATH`` for every shell otto spawns.

    Its ``sudo`` asks for :data:`FAKE_ELEVATION_PASSWORD`; its ``reads`` file
    counts every password line it read.
    """
    for name, value in fake_sudo_on_path.items():
        monkeypatch.setenv(name, value)
    return Path(fake_sudo_on_path["FAKE_SUDO_DIR"])


@pytest.fixture
def unprompted_switch(stand_in_elevation) -> "list[Cred]":
    """The stand-in elevation, and the creds of a host whose only elevation is ``su - USER``.

    The stand-in ``su - USER`` asks nothing, and a switch that may be asked
    costs the whole watch for its prompt (``login_proxy._PROMPT_WATCH``, five
    seconds, by design): these tests sat it out once per switch, 35 s between
    three of them (#1988). The creds returned here declare the second user as
    one nobody is asked a password for (``expect_prompt: False``), which is
    how an inventory says it of such a host, so the switch takes the shipped
    path of a hop that cannot be challenged: no watch, and the resync's own
    settle before its first probe. The watch is never shortened. A test hands
    them to its host (``LocalHost(creds=unprompted_switch)``); one that
    answers a prompt takes ``stand_in_elevation`` and the shipped watch, and
    the watch itself is ``tests/unit/host/test_login_proxy.py``'s to prove.
    """
    assert stand_in_elevation.is_dir()
    return [Cred(login=_OTHER, params={"expect_prompt": False})]


def _password_reads(state: Path) -> int:
    reads = state / "reads"
    return len(reads.read_text().splitlines()) if reads.exists() else 0


@pytest.mark.asyncio
async def test_exec_answers_a_prompt_with_expects_on_the_pooled_shell():
    host = LocalHost()
    try:
        r = await host.exec(
            "printf 'name? '; read n; echo got-$n", timeout=5, expects=[(r"name\? ", "otto\n")]
        )
    finally:
        await host.close()
    assert (r.status, r.output.endswith("got-otto")) == (Status.Success, True)


@pytest.mark.asyncio
async def test_exec_sudo_is_answered_once_from_the_invoking_user_s_credential(stand_in_elevation):
    host = LocalHost(creds=[Cred(login=_INVOKING, password=FAKE_ELEVATION_PASSWORD)])
    try:
        r = await host.exec("id -un", timeout=10, sudo=True)
    finally:
        await host.close()
    # The prompt otto answered is the shell's output, ahead of the command's.
    # The prompt is fresh per call (otto-sudo- and 16 letters and digits).
    assert (r.status, bool(re.fullmatch(r"otto-sudo-[A-Za-z0-9]{16}:root", r.output))) == (
        Status.Success,
        True,
    ), r.output
    assert FAKE_ELEVATION_PASSWORD not in r.output
    assert _password_reads(stand_in_elevation) == 1


@pytest.mark.asyncio
async def test_exec_sudo_without_a_credential_fails_as_sudo_fails_within_the_timeout(
    stand_in_elevation,
):
    """No credential: nothing answers the prompt, sudo reads end of file and fails; never a hang."""
    host = LocalHost()
    try:
        r = await host.exec("id -un", timeout=5, sudo=True)
    finally:
        await host.close()
    assert (r.status, r.timed_out, r.retcode != 0) == (Status.Failed, False, True)
    assert not r.output.endswith("root")


@pytest.mark.asyncio
async def test_run_and_exec_with_user_run_as_that_user(unprompted_switch):
    host = LocalHost(creds=unprompted_switch)
    try:
        ran = (await host.run("id -un", timeout=10, user=_OTHER)).only
        execd = await host.exec("id -un", timeout=10, user=_OTHER)
        after = (await host.run("id -un", timeout=10)).only
    finally:
        await host.close()
    assert (ran.output, execd.output) == (_OTHER, _OTHER)
    assert after.output == _INVOKING  # run(user=) restores the session's user after


@pytest.mark.asyncio
async def test_an_unprompted_switch_waits_as_a_shipped_switch_that_cannot_be_asked_does(
    unprompted_switch, monkeypatch
):
    """The fixture's switches settle before the first probe, on the shipped watch.

    A declared prompt replaces the settle with the watch for it, so a watch
    cut to nothing left neither and the first probe went out straight behind
    ``su - USER``: a timing no shipped switch has. The fixture's switches
    take the path of a hop that cannot be challenged, which settles first.
    """
    watch = login_proxy._PROMPT_WATCH
    settles: "list[float]" = []
    confirm_live = login_proxy.confirm_live

    async def recording(*args, settle, **kwargs):
        settles.append(settle)
        return await confirm_live(*args, settle=settle, **kwargs)

    monkeypatch.setattr(login_proxy, "confirm_live", recording)
    host = LocalHost(creds=unprompted_switch)
    try:
        execd = await host.exec("id -un", timeout=10, user=_OTHER)
    finally:
        await host.close()
    assert execd.output == _OTHER
    assert settles, "the switch never resynced"
    # The switch's resync is the first; the proof after the session's setup
    # (``prove_identity``) follows it and settles nothing, as shipped.
    assert settles[0] == login_proxy._RESYNC_SETTLE
    assert watch == login_proxy._PROMPT_WATCH > login_proxy._RESYNC_SETTLE > 0


@pytest.mark.asyncio
async def test_exec_inside_as_user_runs_as_the_switched_user(unprompted_switch):
    host = LocalHost(creds=unprompted_switch)
    try:
        async with host.as_user(user=_OTHER):
            inside = await host.exec("id -un", timeout=10)
        outside = await host.exec("id -un", timeout=10)
    finally:
        await host.close()
    assert (inside.output, outside.output) == (_OTHER, _INVOKING)


@pytest.mark.asyncio
async def test_unix_and_local_hosts_answer_sudo_from_one_lookup():
    """The same creds give the same answer: the acting user's password, through one lookup."""
    from otto.host.element import Element
    from otto.host.unix_host import UnixHost

    creds = [
        Cred(login=_INVOKING, password="mine"),
        Cred(login=_OTHER, password="theirs"),
    ]
    unix = UnixHost(ip="10.0.0.1", element=Element(name="box"), creds=creds, log=LogMode.QUIET)
    local = LocalHost(creds=creds)
    assert unix._sudo_password() == local._sudo_password() == SecretStr("mine")
    assert unix._sudo_password(_OTHER) == local._sudo_password(_OTHER) == SecretStr("theirs")
    assert unix._sudo_password("nobody-here") is local._sudo_password("nobody-here") is None
    assert LocalHost()._sudo_password() is None


@pytest.mark.asyncio
async def test_a_plain_exec_opens_one_session_and_spawns_no_process():
    host = LocalHost()
    loop = asyncio.get_running_loop()
    try:
        with (
            patch.object(loop, "subprocess_exec", wraps=loop.subprocess_exec) as spawn,
            patch.object(loop, "subprocess_shell", wraps=loop.subprocess_shell) as shell_spawn,
            patch.object(
                SessionManager,
                "open_session",
                autospec=True,
                side_effect=SessionManager.open_session,
            ) as open_session,
        ):
            r = await host.exec("true", timeout=5)
    finally:
        await host.close()
    # The one process is the session's shell.
    assert (r.status, open_session.call_count) == (Status.Success, 1)
    assert (spawn.call_count, shell_spawn.call_count) == (1, 0)


@pytest.mark.asyncio
async def test_two_optioned_execs_each_open_a_session_of_their_own():
    """The local host keeps no idle session: each call's shell is its own, and closed after."""
    host = LocalHost()
    loop = asyncio.get_running_loop()
    try:
        with (
            patch.object(loop, "subprocess_exec", wraps=loop.subprocess_exec) as spawn,
            patch.object(loop, "subprocess_shell", wraps=loop.subprocess_shell) as shell_spawn,
            patch.object(
                SessionManager,
                "open_session",
                autospec=True,
                side_effect=SessionManager.open_session,
            ) as open_session,
        ):
            for _ in range(2):
                r = await host.exec("echo hi", timeout=5, expects=[("never-printed", "x\n")])
                assert (r.status, r.output) == (Status.Success, "hi")
                assert [s for s in host._session_mgr._named_sessions.values() if s.alive] == []
    finally:
        await host.close()
    assert (open_session.call_count, spawn.call_count, shell_spawn.call_count) == (2, 2, 0)


# ---------------------------------------------------------------------------
# send / expect
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_and_expect():
    host = LocalHost()
    try:
        await host.send("echo otto_send_test\n")
        output = await host.expect(r"otto_send_test", timeout=5.0)
        assert "otto_send_test" in output
    finally:
        await host.close()


# ---------------------------------------------------------------------------
# open_session (named sessions)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_open_session():
    host = LocalHost()
    try:
        session = await host.open_session("test_sess")
        result = (await session.run("echo from_named_session")).only
        assert result.status == Status.Success
        assert "from_named_session" in result.output
        await session.close()
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_open_session_context_manager():
    host = LocalHost()
    try:
        async with await host.open_session("ctx") as sess:
            result = (await sess.run("echo ctx_test")).only
            assert result.status == Status.Success
            assert "ctx_test" in result.output
    finally:
        await host.close()


# ---------------------------------------------------------------------------
# File transfer (local copy)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_files(tmp_path: Path):
    host = LocalHost()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("aaa")
    (src_dir / "b.txt").write_text("bbb")

    dest_dir = tmp_path / "dest"
    result = await host.get(
        [src_dir / "a.txt", src_dir / "b.txt"],
        dest_dir,
    )
    assert result.status == Status.Success
    assert (dest_dir / "a.txt").read_text() == "aaa"
    assert (dest_dir / "b.txt").read_text() == "bbb"


@pytest.mark.asyncio
async def test_put_files(tmp_path: Path):
    host = LocalHost()
    src = tmp_path / "file.txt"
    src.write_text("data")

    dest_dir = tmp_path / "remote"
    result = await host.put(src, dest_dir)
    assert result.status == Status.Success
    assert (dest_dir / "file.txt").read_text() == "data"


@pytest.mark.asyncio
async def test_get_files_nonexistent_source(tmp_path: Path):
    host = LocalHost()
    result = await host.get(
        [tmp_path / "no_such_file.txt"],
        tmp_path / "dest",
    )
    assert result.status == Status.Error
    assert result.msg  # should have an error message


@pytest.mark.asyncio
async def test_a_missing_source_does_not_skip_the_files_after_it(tmp_path: Path):
    """A failing source is its own entry; the files after it still copy."""
    host = LocalHost()
    good = tmp_path / "good.txt"
    good.write_text("ok")
    missing = tmp_path / "missing.txt"

    result = await host.get([missing, good], tmp_path / "dest")

    assert result.status == Status.Error
    assert not result.value[missing].is_ok
    assert result.value[good].is_ok, result.value[good].msg
    assert (tmp_path / "dest" / "good.txt").read_text() == "ok"


@pytest.mark.asyncio
async def test_put_user_refused_on_local(tmp_path: Path):
    """`user` is a container-only concept; a local copy keeps the invoking
    user's ownership. Enter at the public method — the refusal lives
    directly in `put`, above the dry-run arm."""
    host = LocalHost()
    with pytest.raises(
        NotImplementedError, match=r"put\(user=\.\.\.\) is not supported on LocalHost"
    ):
        await host.put(tmp_path / "a", tmp_path / "dest", user="root")


@pytest.mark.asyncio
async def test_get_user_refused_on_local(tmp_path: Path):
    host = LocalHost()
    with pytest.raises(
        NotImplementedError, match=r"get\(user=\.\.\.\) is not supported on LocalHost"
    ):
        await host.get(tmp_path / "a", tmp_path / "dest", user="root")


# ---------------------------------------------------------------------------
# Logging suppression
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_command_with_global_suppression(caplog):
    host = LocalHost()
    try:
        with active_context(log_command_output=True):
            with SuppressCommandOutput():
                await host.run(["echo hello world"])
                assert get_logging_command_output_enabled() is False
                for log in caplog.records:
                    assert _HostFilter().filter(log) is False
                assert host.log is LogMode.NORMAL
            assert get_logging_command_output_enabled() is True
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_run_command_with_local_suppression():
    host = LocalHost()
    host.log = LogMode.QUIET

    # Capture via a handler on the otto logger directly — robust to the otto
    # logger's ``propagate`` toggling between tests (caplog uses the root).
    captured: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record)

    handler = _Capture()
    handler.setLevel(logging.DEBUG)
    otto_logger = logging.getLogger("otto")
    prev_level = otto_logger.level
    otto_logger.setLevel(logging.DEBUG)
    otto_logger.addHandler(handler)
    try:
        # A QUIET host folds its standing mode into each record's ``log_mode``
        # at the emit seam (``_effective_log``), so the records it emits carry
        # ``log_mode=LogMode.QUIET`` and _HostFilter drops them — the filter no
        # longer reads ``host.log`` directly.
        assert get_logging_command_output_enabled() is True
        host._log_command("echo hello world", host._effective_log(LogMode.NORMAL))
        host._log_output("hello world", host._effective_log(LogMode.NORMAL))
        cmd_records = [r for r in captured if getattr(r, "host", None) is host]
        assert cmd_records
        for record in cmd_records:
            assert getattr(record, "log_mode", None) is LogMode.QUIET
            assert _HostFilter().filter(record) is False
    finally:
        otto_logger.removeHandler(handler)
        otto_logger.setLevel(prev_level)
        await host.close()


def test_per_host_suppression_restores_prior_state():
    host = LocalHost()
    host.log = LogMode.NORMAL
    with SuppressCommandOutput(host=host):
        assert host._effective_log(LogMode.NORMAL) is LogMode.QUIET
        assert host.log is LogMode.NORMAL  # the shared host's own mode is never written
    assert host._effective_log(LogMode.NORMAL) is LogMode.NORMAL


def test_global_suppression_restores_prior_state():
    # Snapshot True → suppress → restore True
    with active_context(log_command_output=True):
        assert get_logging_command_output_enabled() is True
        with SuppressCommandOutput():
            assert get_logging_command_output_enabled() is False
        assert get_logging_command_output_enabled() is True

    # Snapshot False → suppress → restore False (the pre-fix bug path)
    with active_context(log_command_output=False):
        assert get_logging_command_output_enabled() is False
        with SuppressCommandOutput():
            assert get_logging_command_output_enabled() is False
        assert get_logging_command_output_enabled() is False


def test_per_host_suppression_does_not_touch_global():
    host = LocalHost()
    host.log = LogMode.NORMAL
    with active_context(log_command_output=True):
        assert get_logging_command_output_enabled() is True
        with SuppressCommandOutput(host=host):
            assert get_logging_command_output_enabled() is True
        assert get_logging_command_output_enabled() is True

    # And in the reverse: pre-fix bug flipped the global flag to True on
    # exit of a per-host context; verify it doesn't any more.
    with active_context(log_command_output=False):
        host.log = LogMode.NORMAL
        assert get_logging_command_output_enabled() is False
        with SuppressCommandOutput(host=host):
            assert get_logging_command_output_enabled() is False
        assert get_logging_command_output_enabled() is False


def test_nested_global_then_host():
    host = LocalHost()
    host.log = LogMode.NORMAL
    with active_context(log_command_output=True):
        with SuppressCommandOutput():
            assert get_logging_command_output_enabled() is False
            with SuppressCommandOutput(host=host):
                assert host._effective_log(LogMode.NORMAL) is LogMode.QUIET
                assert get_logging_command_output_enabled() is False
            # Inner exit must leave the outer's global suppression intact,
            # which still quiets this host as it quiets every host.
            assert get_logging_command_output_enabled() is False
            assert host._effective_log(LogMode.NORMAL) is LogMode.QUIET
        assert get_logging_command_output_enabled() is True
        assert host._effective_log(LogMode.NORMAL) is LogMode.NORMAL


def test_nested_host_then_global():
    host = LocalHost()
    host.log = LogMode.NORMAL
    with active_context(log_command_output=True):
        with SuppressCommandOutput(host=host):
            assert host._effective_log(LogMode.NORMAL) is LogMode.QUIET
            with SuppressCommandOutput():
                assert get_logging_command_output_enabled() is False
                assert host._effective_log(LogMode.NORMAL) is LogMode.QUIET
            # Inner exit must leave the outer's per-host suppression intact.
            assert host._effective_log(LogMode.NORMAL) is LogMode.QUIET
            assert get_logging_command_output_enabled() is True
        assert host._effective_log(LogMode.NORMAL) is LogMode.NORMAL


def test_nested_global_then_global():
    with active_context(log_command_output=True):
        assert get_logging_command_output_enabled() is True
        with SuppressCommandOutput():
            assert get_logging_command_output_enabled() is False
            with SuppressCommandOutput():
                assert get_logging_command_output_enabled() is False
            # Inner must restore the outer's prior value (still False), not True.
            assert get_logging_command_output_enabled() is False
        assert get_logging_command_output_enabled() is True


@pytest.mark.asyncio
async def test_concurrent_per_host_suppression_does_not_conflict_globally():
    host_a = LocalHost()
    host_b = LocalHost()
    host_a.log = LogMode.NORMAL
    host_b.log = LogMode.NORMAL

    # The per-host standing mode is folded into the record's ``log_mode`` at the
    # emit seam (``_effective_log``), so a record's disposition is whatever the
    # host's mode was when it was emitted — captured here at make-time.
    def make_record(host: LocalHost) -> logging.LogRecord:
        record = logging.LogRecord(
            name="otto",
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg="cmd",
            args=(),
            exc_info=None,
        )
        record.host = host  # type: ignore[attr-defined]
        record.log_mode = host._effective_log(LogMode.NORMAL)  # type: ignore[attr-defined]
        return record

    both_inside = asyncio.Event()
    pending = {"count": 2}
    lock = asyncio.Lock()

    async def run_with_suppression(host: LocalHost) -> None:
        with SuppressCommandOutput(host=host):
            async with lock:
                pending["count"] -= 1
                if pending["count"] == 0:
                    both_inside.set()
            # Wait until both tasks are inside their per-host contexts, so
            # we can assert the two contexts really do overlap.
            await asyncio.wait_for(both_inside.wait(), timeout=2.0)
            assert host._effective_log(LogMode.NORMAL) is LogMode.QUIET
            assert get_logging_command_output_enabled() is True
            # Under overlap: each host's own records (emitted now, while QUIET)
            # are filtered out, and the global flag is unaffected for other hosts.
            assert _HostFilter().filter(make_record(host)) is False

    try:
        await asyncio.gather(
            run_with_suppression(host_a),
            run_with_suppression(host_b),
        )
        # Global flag untouched throughout.
        assert get_logging_command_output_enabled() is True
        # Both hosts restored to their prior values.
        assert host_a.log is LogMode.NORMAL
        assert host_b.log is LogMode.NORMAL
        # Post-restoration, records emitted now are NORMAL and would be allowed.
        assert _HostFilter().filter(make_record(host_a)) is True
        assert _HostFilter().filter(make_record(host_b)) is True
    finally:
        await host_a.close()
        await host_b.close()


# ---------------------------------------------------------------------------
# login (still not implemented)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_host_login():
    host = LocalHost()
    with pytest.raises(NotImplementedError):
        await host.login()


# ---------------------------------------------------------------------------
# close
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_close():
    host = LocalHost()
    await host.run("echo init")
    await host.close()
    # After close, a new run should still work (session is recreated)
    result = (await host.run("echo after_close")).only
    assert result.status == Status.Success
    assert "after_close" in result.output
    await host.close()


# ---------------------------------------------------------------------------
# exec timeout: pipe ownership
# ---------------------------------------------------------------------------


def _open_fds() -> set[str]:
    """This process's currently-open file descriptors."""
    return {entry.name for entry in Path("/proc/self/fd").iterdir()}


@pytest.mark.asyncio
async def test_timed_out_exec_does_not_leak_its_pipe_fds():
    """A timed-out command must release its pipes, not leave them to the GC.

    asyncio retires a subprocess transport only once the child has exited AND
    every pipe has reached EOF. The timeout path cancels the output drain, so
    stdout never reaches EOF — the child is reaped, but the read-pipe
    transport, that pipe's fd and the subprocess transport itself all survived
    until the collector complained. Three ResourceWarnings per timed-out
    command, and because unraisable warnings are attributed to whoever is
    running when the GC notices them, they landed on an unrelated test in a
    different file each run. That is why this was a drifting CI flake and
    never a failure of the code that caused it.

    Counts descriptors rather than watching for those ResourceWarnings ON
    PURPOSE. A first cut of this test did watch for them and PASSED against
    the unfixed code: inside a test the loop is still open, so nothing is
    collectable yet and no warning has fired — the leak is entirely real and
    entirely invisible at that moment, which is the same property that made it
    land on a stranger in CI. The descriptor is either open or it is not.

    The command loops forever, so the timeout is what ends it on any machine
    at any load — there is no race here to lose, and nothing to widen.
    """
    host = LocalHost()
    await host.exec("true", timeout=5.0, log=LogMode.NEVER)  # let the loop take its own fds first
    before = _open_fds()

    result = await host.exec(
        "while true; do echo tick; sleep 0.05; done", timeout=0.5, log=LogMode.NEVER
    )
    assert result.timed_out is True, "premise: this must take the timeout path"

    # Closing a pipe transport schedules the descriptor's actual close through
    # call_soon, so yield once to let that callback run. This is a handoff to
    # an already-queued callback, not a wait for anything timing-dependent.
    await asyncio.sleep(0)

    leaked = _open_fds() - before
    assert not leaked, f"timed-out exec leaked file descriptor(s) {sorted(leaked)}"


@pytest.mark.asyncio
async def test_put_and_get_recursive_roundtrip(tmp_path: Path):
    host = LocalHost()
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "empty").mkdir()
    (tree / "a.txt").write_text("a")
    (tree / "sub" / "b.bin").write_bytes(b"\x00\xff")
    remote = tmp_path / "remote"
    remote.mkdir()

    put = await host.put(tree, remote, recursive=True)
    assert put.status == Status.Success, put.msg
    back = tmp_path / "back"
    got = await host.get(remote / "tree", back, recursive=True)
    assert got.status == Status.Success, got.msg

    assert (back / "tree" / "a.txt").read_text() == "a"
    assert (back / "tree" / "sub" / "b.bin").read_bytes() == b"\x00\xff"
    assert (back / "tree" / "empty").is_dir()


@pytest.mark.asyncio
async def test_recursive_on_a_plain_file_is_harmless(tmp_path: Path):
    host = LocalHost()
    src = tmp_path / "file.txt"
    src.write_text("data")
    result = await host.put(src, tmp_path / "remote", recursive=True)
    assert result.status == Status.Success
    assert result.value[src].value == tmp_path / "remote" / "file.txt"


@pytest.mark.asyncio
async def test_put_and_get_pass_concurrent_to_the_backend(monkeypatch, tmp_path: Path):
    """A local copy carries one file at a time, but the keyword must still
    reach the backend: the backend, not the family, is where the fan-out
    decision lives, so a family that swallowed it would make
    ``--no-concurrent`` a silent no-op on this host alone."""
    from otto.result import Result

    host = LocalHost()
    src = tmp_path / "a.txt"
    src.write_text("a")
    seen: dict[str, object] = {}

    async def put_files(*, src_files, dest_dir, show_progress, mode, concurrent):
        files = src_files
        seen["put"] = concurrent
        return Result(
            status=Status.Success,
            value={f: Result(status=Status.Success, value=dest_dir / f.name) for f in files},
        )

    async def get_files(*, src_files, dest_dir, show_progress, concurrent):
        files = src_files
        seen["get"] = concurrent
        return Result(
            status=Status.Success,
            value={f: Result(status=Status.Success, value=dest_dir / f.name) for f in files},
        )

    monkeypatch.setattr(host._file_transfer, "put_files", put_files)
    monkeypatch.setattr(host._file_transfer, "get_files", get_files)

    await host.put([src], tmp_path / "dest", concurrent=False)
    await host.get([src], tmp_path / "back", concurrent=False)

    assert seen == {"put": False, "get": False}


def test_local_transfer_is_one_file_at_a_time() -> None:
    """A local copy keeps exactly one file in flight.

    Inheritance from the base makes it true today; the point of writing it
    down is that a future override fails HERE, beside the promise. The
    families table in ``docs/api/host/transfer.rst`` and both
    ``Host.put``/``Host.get`` docstrings name this backend as one that runs
    one file at a time whatever ``concurrent`` says, and nothing else checks
    that claim against the class.
    """
    from otto.host.local_host import LocalFileTransfer

    assert LocalFileTransfer(name="local").concurrency_limit == 1


# ---------------------------------------------------------------------------
# What a command may end with (#678)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_backgrounded_command_returns_at_once():
    """`cmd &` used to frame as `cmd &; echo END`, a syntax error the shell
    rejected whole: no marker came back and the call waited out its timeout."""
    host = LocalHost()
    try:
        result = (await host.run("sleep 30 >/dev/null 2>&1 &", timeout=5)).only
        assert not result.timed_out, result.output
        assert result.status == Status.Success, result.output
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_a_trailing_comment_does_not_swallow_the_end_marker():
    host = LocalHost()
    try:
        result = (await host.run("echo hi # a note", timeout=5)).only
        assert not result.timed_out
        assert result.output == "hi"
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_a_multi_line_command_prints_no_prompt_into_its_output():
    host = LocalHost()
    try:
        result = (await host.run("echo one\necho two", timeout=5)).only
        assert result.output == "one\ntwo", result.output
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_a_host_suppression_quiets_its_own_task_and_spawn_but_not_a_sibling():
    """A transfer's quiet output is its own: a sibling task's commands on the same
    host (a container's, run through its parent) still log."""
    host = LocalHost()
    host.log = LogMode.NORMAL
    inside, sibling_done = asyncio.Event(), asyncio.Event()
    seen: dict[str, LogMode] = {}

    async def read() -> LogMode:
        return host._effective_log(LogMode.NORMAL)

    async def transfer() -> None:
        with SuppressCommandOutput(host=host):
            inside.set()
            seen["own"] = await read()
            seen["spawned"] = await asyncio.create_task(read())
            await asyncio.wait_for(sibling_done.wait(), timeout=2.0)

    async def sibling() -> None:
        await asyncio.wait_for(inside.wait(), timeout=2.0)
        seen["sibling"] = await read()
        sibling_done.set()

    await asyncio.gather(transfer(), sibling())

    assert seen == {"own": LogMode.QUIET, "spawned": LogMode.QUIET, "sibling": LogMode.NORMAL}


@pytest.mark.asyncio
async def test_overlapping_host_suppressions_leave_the_hosts_own_mode():
    """Two suppressions of one host that overlap without nesting (A enters, B
    enters, A exits, B exits) must not strand the host quiet."""
    host = LocalHost()
    host.log = LogMode.NORMAL
    a_in, b_in, a_out = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def first() -> None:
        with SuppressCommandOutput(host=host):
            a_in.set()
            await asyncio.wait_for(b_in.wait(), timeout=2.0)
        a_out.set()

    async def second() -> None:
        await asyncio.wait_for(a_in.wait(), timeout=2.0)
        with SuppressCommandOutput(host=host):
            b_in.set()
            await asyncio.wait_for(a_out.wait(), timeout=2.0)

    await asyncio.gather(first(), second())

    assert host.log is LogMode.NORMAL
    assert host._effective_log(LogMode.NORMAL) is LogMode.NORMAL


@pytest.mark.asyncio
async def test_overlapping_global_suppressions_leave_command_output_on():
    """Two global suppressions that overlap without nesting (A enters, B enters,
    A exits, B exits) must not strand command output off, and the run policy's
    own setting is never written."""
    with active_context(log_command_output=True):
        a_in, b_in, a_out = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def first() -> None:
            with SuppressCommandOutput():
                a_in.set()
                await asyncio.wait_for(b_in.wait(), timeout=2.0)
            a_out.set()

        async def second() -> None:
            await asyncio.wait_for(a_in.wait(), timeout=2.0)
            with SuppressCommandOutput():
                b_in.set()
                assert get_logging_command_output_enabled() is False
                await asyncio.wait_for(a_out.wait(), timeout=2.0)

        await asyncio.gather(first(), second())

        assert get_logging_command_output_enabled() is True
        assert current_policy().log_command_output is True


@pytest.mark.asyncio
async def test_a_login_name_in_the_environment_never_stands_for_the_shells_user(
    unprompted_switch, monkeypatch
):
    """``LOGNAME``/``USER`` name the second user: ``exec(user=)`` and ``as_user()`` still switch."""
    monkeypatch.setenv("LOGNAME", _OTHER)
    monkeypatch.setenv("USER", _OTHER)
    host = LocalHost(creds=unprompted_switch)
    try:
        assert host.configured_login_user() == _INVOKING
        named = await host.exec("id -un", timeout=10, user=_OTHER)
        async with host.as_user(user=_OTHER):
            inside = await host.exec("id -un", timeout=10)
    finally:
        await host.close()
    assert (named.output, inside.output) == (_OTHER, _OTHER)


@pytest.mark.asyncio
async def test_a_stale_root_user_in_the_environment_still_elevates_through_sudo(
    stand_in_elevation, monkeypatch
):
    """``USER=root``, a non-root process: sudo is typed and answered from that user's cred."""
    if _INVOKING == "root":
        pytest.fail("this test needs a non-root process user; the dev VM runs as one")
    monkeypatch.setenv("USER", "root")
    monkeypatch.setenv("LOGNAME", "root")
    host = LocalHost(creds=[Cred(login=_INVOKING, password=FAKE_ELEVATION_PASSWORD)])
    try:
        r = (await host.run("id -un", timeout=10, sudo=True)).only
    finally:
        await host.close()
    assert re.fullmatch(r"otto-sudo-[A-Za-z0-9]{16}:root", r.output), r.output
    assert _password_reads(stand_in_elevation) == 1
