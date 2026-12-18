"""One tree walk and one ``mkdir -p``, whichever route runs them (issue #1784).

:func:`~otto.host.recursive_transfer.walk_with` is the walk every caller
uses: the login's own (``PosixFileOps._walk_remote``), a direct-cred user's
(``UnixHost._walker_as``) and an elevated transfer's step as the named user
(``elevated_transfer.walker``). :func:`~otto.host.transfer.base.mkdir_p_command`
is the one skeleton command for the login's ``_mkdir_all`` and the elevated
``mkdir_all``. Each caller is driven through the same assertions here.
"""

import shlex
from pathlib import Path
from typing import Any

import pytest

from otto.host import elevated_transfer
from otto.host.element import Element
from otto.host.recursive_transfer import ListingError, walk_script, walk_with
from otto.host.shell_quote import path_operand
from otto.host.transfer.base import mkdir_p_command
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandResult
from otto.utils import Status

_LISTING = "t d\nf /srv/a b/x\nn 1\n"


def _result(output: str, *, ok: bool = True, status: Status | None = None) -> CommandResult:
    return CommandResult(
        status=status or (Status.Success if ok else Status.Failed),
        command="walk",
        output=output,
        retcode=0 if ok else 1,
    )


def _host() -> UnixHost:
    return UnixHost(ip="10.0.0.1", element=Element(name="box"), log=LogMode.QUIET)


@pytest.mark.asyncio
async def test_walk_with_hands_the_quoted_walk_script_to_its_route_and_parses_it():
    seen: list[str] = []

    async def run(script: str) -> CommandResult:
        seen.append(script)
        return _result(_LISTING)

    listing = await walk_with(run, Path("/srv/a b"))
    assert seen == [walk_script(path_operand(Path("/srv/a b")))]
    assert listing.kind == "d"
    assert listing.files == [Path("/srv/a b/x")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("who", "said"), [(None, "tree listing failed"), ("alice", "as 'alice'")])
async def test_walk_with_names_who_listed_when_the_listing_fails(who: "str | None", said: str):
    async def run(_script: str) -> CommandResult:
        return _result("denied", ok=False)

    with pytest.raises(ListingError, match=said):
        await walk_with(run, Path("/srv"), who=who)


@pytest.mark.asyncio
async def test_walk_with_refuses_a_declined_listing_rather_than_reading_it_as_empty():
    from otto.result import CommandNotRunError

    async def run(_script: str) -> CommandResult:
        return _result("", status=Status.NotRun)

    with pytest.raises(CommandNotRunError):
        await walk_with(run, Path("/srv"))


@pytest.mark.asyncio
async def test_every_walk_caller_sends_the_same_script(monkeypatch: pytest.MonkeyPatch):
    """The login's walk, a direct-cred user's walk and the elevated walk: one script."""
    host = _host()
    path = Path("/srv/a b")
    script = walk_script(path_operand(path))
    sent: dict[str, str] = {}

    async def exec_own(_h: Any, cmd: str, **kw: Any) -> CommandResult:
        sent["direct-user" if kw.get("user") else "login"] = cmd
        return _result(_LISTING)

    async def run_as(_h: Any, _how: str, user: str, cmd: str, **_kw: Any) -> CommandResult:
        sent[f"elevated-{user}"] = cmd
        return _result(_LISTING)

    async def elevation(_h: Any) -> str:
        return "sudo"

    monkeypatch.setattr("otto.host.file_ops.exec_own", exec_own)
    monkeypatch.setattr("otto.host.unix_host.exec_own", exec_own)
    monkeypatch.setattr(elevated_transfer, "run_as", run_as)
    monkeypatch.setattr(elevated_transfer, "transfer_elevation", elevation)

    await host._walk_remote(path)
    await host._walker_as("bob")(path)
    await elevated_transfer.walker(host, "alice")(path)
    assert sent == {
        "login": script,
        "direct-user": script,
        "elevated-alice": f"sh -c {shlex.quote(script)}",
    }


def test_mkdir_p_command_quotes_every_path_and_ends_the_options():
    cmd = mkdir_p_command([Path("/opt/my dir"), Path("-rf")])
    assert cmd == "mkdir -p -- '/opt/my dir' ./-rf"


@pytest.mark.asyncio
async def test_both_mkdir_callers_send_the_one_command(monkeypatch: pytest.MonkeyPatch):
    host = _host()
    paths = [Path("/opt/a"), Path("/opt/b c")]
    sent: list[str] = []

    async def exec_own(_h: Any, cmd: str, **_kw: Any) -> CommandResult:
        sent.append(cmd)
        return _result("")

    async def run_as(_h: Any, _how: str, _user: str, cmd: str, **_kw: Any) -> CommandResult:
        sent.append(cmd)
        return _result("")

    async def elevation(_h: Any) -> str:
        return "sudo"

    monkeypatch.setattr("otto.host.file_ops.exec_own", exec_own)
    monkeypatch.setattr(elevated_transfer, "run_as", run_as)
    monkeypatch.setattr(elevated_transfer, "transfer_elevation", elevation)

    from otto.host.file_ops import PosixFileOps

    await PosixFileOps._mkdir_all(host, paths)
    await elevated_transfer.mkdir_all(host, paths, user="alice")
    assert sent == [mkdir_p_command(paths)] * 2
