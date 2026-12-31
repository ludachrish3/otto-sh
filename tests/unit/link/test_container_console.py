"""Containers of a docker host that otto reaches through a console, which has one session."""

import asyncio
import os
import pwd
import shlex
import stat
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from otto.host import errors as host_errors
from otto.host.docker_host import DockerContainerHost
from otto.host.errors import PasswordRefusedError
from otto.host.local_host import LocalHost
from otto.host.session import SessionManager
from otto.models.base import Cred

from ._container_model import DockerHost

PASSWORD = "a pass phrase"

_MODEL = """#!/bin/bash
exec 3<>/dev/tcp/127.0.0.1/"$KERNEL"
{ printf '%s\\0' "${0##*/}" "$@"; echo; } >&3
read -r status <&3
cat <&3
exit "$status"
"""
"""A command of the docker host that the model answers."""

_SUDO = """#!/bin/bash
[ "$1" != -S ] || shift
[ -z "$ASKS" ] || {
    printf '%s' "$SUDO_PROMPT" >&2
    stty -echo 2>/dev/null && terminal=1
    IFS= read -r said
    [ -z "$terminal" ] || { stty echo; echo >&2; }
    [ "$said" = "$ASKS" ] || {
        printf 'Sorry, try again.\\n%s' "$SUDO_PROMPT" >&2
        read -r said
        exit 1
    }
}
exec "$@"
"""


_SU = """#!/bin/bash
printf 'Password: ' >&2
stty -echo 2>/dev/null
IFS= read -r said
stty echo 2>/dev/null
echo >&2
[ "$said" = "$ASKS" ] || { echo 'su: Authentication failure' >&2; exit 1; }
[ "$1" = -c ] && exec sh -c "$2"
"""


class Console(LocalHost):
    """A docker host with a real shell in its one session, and the network stack of a model."""

    mechanism = "sudo"

    def _elevation_mechanism(self) -> str:
        return self.mechanism

    def _shares_one_line(self) -> bool:
        return True


async def _serve(
    docker: DockerHost, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    words = (await reader.readuntil(b"\0\n"))[:-2].decode().split("\0")
    if words[:2] == ["docker", "ps"]:
        status, said = 0, "".join(f"{one.id}\n" for one in docker.containers if one.running)
    elif words[0] == "docker":
        shown = [one.shown() for one in docker.containers if one.id in words]
        status, said = 0, "".join(f"{line}\n" for line in shown)
    else:
        answer = docker._change(shlex.join(words))
        status, said = 0 if answer.is_ok else answer.retcode, answer.output
    writer.write(f"{status}\n{said}".encode())
    await writer.drain()
    writer.close()


@pytest.fixture
def path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the commands of the docker host first in the path, and let only one session open."""
    for name, text in {"docker": _MODEL, "nsenter": _MODEL, "sudo": _SUDO, "su": _SU}.items():
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(stat.S_IRWXU)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(host_errors, "is_root", lambda _user: False)

    async def second(*_args: Any, **_kw: Any) -> None:
        raise AssertionError("a console has no second session")

    monkeypatch.setattr(SessionManager, "exec_pooled", second)
    monkeypatch.setattr(SessionManager, "open_session", second)


async def _on_console(monkeypatch: pytest.MonkeyPatch, use: Any, mechanism: str = "sudo") -> None:
    docker = DockerHost(id="local")
    one = docker.add("web", "front")
    server = await asyncio.start_server(lambda r, w: _serve(docker, r, w), "127.0.0.1", 0)
    monkeypatch.setenv("KERNEL", str(server.sockets[0].getsockname()[1]))
    user = pwd.getpwuid(os.getuid()).pw_name
    logins = [Cred(login=name, password=SecretStr(PASSWORD)) for name in (user, "root")]
    parent = Console(creds=logins)
    parent.mechanism = mechanism
    parent.netem_capable, parent.impairer = True, "netem"
    host = DockerContainerHost(
        parent=parent,
        container_id="an-id-from-before",
        project="store",
        service="web",
        compose_project="shop",
    )
    try:
        await asyncio.wait_for(use(host, one.net), 60)
    finally:
        await parent.close()
        server.close()
        await server.wait_closed()
    assert docker.untouched


@pytest.mark.usefixtures("path")
@pytest.mark.parametrize(
    ("mechanism", "asks"),
    [("sudo", True), ("sudo", False), ("su", True)],
    ids=["sudo with a password", "sudo", "su with a password"],
)
def test_its_containers_are_impaired_in_the_one_session(
    monkeypatch: pytest.MonkeyPatch, mechanism: str, asks: bool
) -> None:
    if asks:
        monkeypatch.setenv("ASKS", PASSWORD)

    async def use(host: DockerContainerHost, net: Any) -> None:
        await host.impair(delay="50ms", port="80")
        assert "delay 50ms" in str(await host.impairments())
        async with host.impaired(delay="9ms", port="443"):
            assert "delay 9ms" in str(await host.impairments())
        assert "delay 9ms" not in str(await host.impairments())
        await host.repair()
        assert net.is_clean

    asyncio.run(_on_console(monkeypatch, use, mechanism))


@pytest.mark.usefixtures("path")
def test_a_wrong_password_is_that_and_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASKS", "another one")

    async def use(host: DockerContainerHost, net: Any) -> None:
        with pytest.raises(PasswordRefusedError):
            await host.impair(delay="50ms")
        assert net.commands == []

    asyncio.run(_on_console(monkeypatch, use))
