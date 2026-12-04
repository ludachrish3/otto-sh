"""``parse=`` on ``run``, ``exec``, a named session's ``run`` and ``ShellCommand``."""

import contextlib

import pytest
import pytest_asyncio

from otto.host.host import DEFAULT_COMMAND_TIMEOUT, ShellCommand, exec_own, run_own
from otto.host.local_host import LocalHost
from otto.logger.mode import LogMode
from otto.result import CommandNotRunError, HostCommandError
from otto.utils import Status
from tests.conftest import active_context
from tests.unit.host.test_parsing import Row


@pytest_asyncio.fixture
async def host():
    h = LocalHost()
    try:
        yield h
    finally:
        await h.close()


@contextlib.asynccontextmanager
async def _no_switch(self, *, user):  # the user= arm without a real login
    yield


@pytest.mark.asyncio
async def test_run_exec_and_a_named_session_parse_the_same_output(host):
    want = Row(id=1, name="ann")
    assert (await host.run("printf '1 ann\\n'", parse=Row)).only.parsed == want
    assert (await host.exec("printf '1 ann\\n'", parse=Row)).parsed == want
    async with host.open_session("p") as session:
        assert (await session.run("printf '1 ann\\n'", parse=Row)).only.parsed == want


@pytest.mark.asyncio
async def test_a_command_otto_wrote_is_parsed_like_a_users(host):
    want = Row(id=1, name="ann")
    assert (await exec_own(host, "printf '1 ann\\n'", parse=Row)).parsed == want
    assert (await run_own(host, "printf '1 ann\\n'", parse=Row)).only.parsed == want


@pytest.mark.asyncio
async def test_a_commands_own_parse_wins_and_the_rest_take_the_calls(host):
    res = await host.run(
        ["printf '1 ann\\n'", ShellCommand(cmd="printf '2 bob\\n'", parse=list[Row]), "true"],
        parse=Row,
    )
    assert res.parsed == [Row(id=1, name="ann"), [Row(id=2, name="bob")], None]
    assert res.output == ["1 ann", "2 bob", ""]
    assert (res.status, res[2].msg) == (
        Status.Failed,
        f"Row: no match for pattern {Row.pattern.pattern!r}",
    )
    one = await host.exec(ShellCommand(cmd="printf '2 bob\\n'", parse=list[Row]), parse=Row)
    assert one.parsed == [Row(id=2, name="bob")]


@pytest.mark.asyncio
async def test_a_mismatch_fails_the_result_and_raise_for_status_raises(host):
    result = (await host.run("echo nope", parse=Row)).only
    assert (result.parsed, result.output, result.retcode, result.exit_code) == (None, "nope", 0, 1)
    with pytest.raises(HostCommandError, match="'echo nope' failed: Row: no match"):
        result.raise_for_status()


@pytest.mark.asyncio
async def test_a_failed_command_is_still_parsed(host):
    result = (await host.run("printf '1 ann\\n'; false", parse=Row)).only
    assert (result.parsed, result.retcode, result.status) == (
        Row(id=1, name="ann"),
        1,
        Status.Failed,
    )


@pytest.mark.asyncio
async def test_a_timed_out_or_skipped_command_is_not_parsed(host):
    # the shape tests/unit/host/test_run_timeout.py uses: the second command is
    # skipped by the spent budget or times out itself; neither is parsed
    res = await host.run(["sleep 10", "printf '1 ann\\n'"], parse=list[Row], timeout=0.1)
    assert [r.parsed for r in res] == [None, None]
    assert all(r.timed_out for r in res)
    assert res[0].msg.startswith("Command timed out after ")


@pytest.mark.asyncio
async def test_a_dry_run_declines_and_parses_nothing():
    with active_context(dry_run=True):
        res = await LocalHost().run("printf '1 ann\\n'", parse=Row)
    assert res.only.status is Status.NotRun
    with pytest.raises(CommandNotRunError):
        _ = res.parsed


@pytest.mark.asyncio
async def test_parse_reaches_a_run_as_another_user(host, monkeypatch):
    monkeypatch.setattr(LocalHost, "as_user", _no_switch)
    result = (await host.run("printf '1 ann\\n'", user="someone", parse=Row)).only
    assert result.parsed == Row(id=1, name="ann")


@pytest.mark.asyncio
async def test_an_override_written_before_parse_still_runs_as_another_user(monkeypatch):
    class Audited(LocalHost):  # today's signature exactly: no parse, no **kwargs
        async def run(
            self,
            cmds,
            *,
            expects=None,
            timeout=DEFAULT_COMMAND_TIMEOUT,
            log=LogMode.NORMAL,
            sudo=False,
            user=None,
            terminal=None,
        ):
            return await super().run(
                cmds,
                expects=expects,
                timeout=timeout,
                log=log,
                sudo=sudo,
                user=user,
                terminal=terminal,
            )

    monkeypatch.setattr(Audited, "as_user", _no_switch)
    host = Audited()
    try:
        assert (await host.run("printf ok", user="someone")).only.output == "ok"
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_run_and_an_app_shell_give_the_same_parsed_value(host):
    from otto.examples.app_shell import PyRepl

    ran = (await host.run("printf '1 ann\\n'", parse=Row)).only
    async with host.app_shell(PyRepl) as py:
        typed = await py.cmd("print('1 ann')", parse=Row)
    assert typed.parsed == ran.parsed == Row(id=1, name="ann")
    assert ran.output == "1 ann"
    assert "1 ann" in typed.output  # cmd's text is not reduced here
