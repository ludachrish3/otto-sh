"""End-to-end: who a command runs as inside a docker container (#1788, #1793).

On a container otto picks the user with ``docker exec -u`` when a channel
opens, and never types ``su`` or ``sudo`` inside the container. Each test here
drives :class:`~otto.host.docker_host.DockerContainerHost` (or the CLI) against
two throwaway containers on test3, started from ``alpine:3.20``:

- ``root``: runs as root, the image's default;
- ``app``: runs as uid 1000 (``docker run --user 1000:1000``), the shape of a
  hardened image.

Both have a passworded ``app`` user and a passworded root, and both have a
TRAP in place of ``sudo`` and ``su``: a script that records its call and then
waits for a password nobody will type. otto typing either one therefore shows
twice: the call hangs until its timeout, and the trap's log is not empty. That
is the hang the issue reports (``--user`` "hung up on user credentials"), and
every test asserts the log stays empty. test3 has no internet, so a real
``sudo`` cannot be installed; the trap needs none.

The containers are removed whatever a test did; their names carry an
``otto-ident-e2e-`` prefix and a random suffix.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from tests._fixtures._host_pool import DOCKER_HOST, docker_host_lease
from tests._fixtures.app_shells import InteractiveSh
from tests._fixtures.docker_base import SAMPLE_BASE_IMAGE
from tests._fixtures.labdata import make_host

from ._cli import _PROJECT1_USE_CASE, _run_otto
from ._containers import (
    cleaned_up_by,
    container_host,
    on_docker_host,
    on_parent,
    remove_each,
    start_container,
)

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("docker_e2e")]

_IMAGE = SAMPLE_BASE_IMAGE
_TRAP_LOG = "/tmp/otto-trap.log"
# Records the call, then waits for a password: what a real sudo or su does to a
# caller with no credentials. `read` with nothing typed never returns.
# One line on purpose: printf expands each backslash-n, so no newline is typed into a shell.
_TRAP = rf'#!/bin/sh\necho "$0 $*" >> {_TRAP_LOG}\nprintf "Password: "\nread -r _\nexit 1\n'
# A call that typed the trap waits out its own timeout; every call here gets
# this one, and a test asserts it returned well before it.
_CALL_TIMEOUT = 20.0
_PROMPT_TIMEOUT = 15.0


def _arm_script(name: str) -> str:
    """The test3 shell line that arms the traps in the running container *name*."""
    inner = (
        "adduser -D -u 1000 app 2>/dev/null; "
        "echo app:secret | chpasswd; echo root:rootpw | chpasswd; "
        f": > {_TRAP_LOG}; chmod 666 {_TRAP_LOG}; "
        "rm -f /bin/su /usr/bin/sudo; "
        f"printf '{_TRAP}' > /usr/local/bin/sudo; cp /usr/local/bin/sudo /bin/su; "
        "chmod 755 /usr/local/bin/sudo /bin/su"
    )
    inner = inner.replace("'", "'\\''")
    return f"docker exec -u root {name} sh -c '{inner}' && echo armed"


@dataclass(frozen=True)
class _Containers:
    root: str
    app: str


@pytest.fixture
def containers() -> Iterator[_Containers]:
    """Lease test3 and start the ``root`` and ``app`` containers; remove them afterwards."""
    tag = uuid.uuid4().hex[:8]
    found = _Containers(root=f"otto-ident-e2e-root-{tag}", app=f"otto-ident-e2e-app-{tag}")

    async def remove_both(parent) -> None:
        failed = await remove_each(parent, [found.root, found.app])
        if failed:
            raise RuntimeError(f"could not remove {failed} on {parent.id}")

    def remove() -> None:
        asyncio.run(on_docker_host(remove_both))

    with docker_host_lease(), cleaned_up_by(remove):
        for name, user in ((found.root, None), (found.app, "1000:1000")):
            asyncio.run(
                on_docker_host(
                    lambda parent, name=name, user=user: start_container(
                        parent, _IMAGE, name, user=user
                    )
                )
            )
            out = asyncio.run(on_parent(_arm_script(name)))
            assert "armed" in out, f"could not arm {name} on {DOCKER_HOST}:\n{out}"
        yield found


async def _trapped(parent, container: str) -> str:
    """What the container's sudo/su trap recorded: empty when otto typed neither."""
    out = await parent.exec(f"docker exec -u root {container} cat {_TRAP_LOG}", timeout=60)
    return out.output


async def _with_hosts(container: str, body, **kwargs) -> tuple[object, str, float]:
    """Run *body(host)* on a fresh host of *container*; return its value, the trap log, seconds."""
    parent = make_host(DOCKER_HOST)
    host = container_host(parent, container, **kwargs)
    start = time.monotonic()
    try:
        value = await body(host)
        elapsed = time.monotonic() - start
        return value, await _trapped(parent, container), elapsed
    finally:
        try:
            await host.close()
        finally:
            await parent.close()


async def _run_user(host, cmd: str, **kwargs) -> str:
    result = await host.run(cmd, timeout=_CALL_TIMEOUT, **kwargs)
    only = result.only
    assert only.status.name == "Success", f"run({cmd!r}, {kwargs}) -> {only.status}: {only.output}"
    return only.output


async def _exec_user(host, cmd: str, **kwargs) -> str:
    result = await host.exec(cmd, timeout=_CALL_TIMEOUT, **kwargs)
    assert result.status.name == "Success", (
        f"exec({cmd!r}, {kwargs}) -> {result.status}: {result.output}"
    )
    return result.output


@pytest.mark.parametrize("which", ["root", "app"])
def test_run_with_sudo_runs_as_root_and_types_no_sudo(containers, which):
    container = getattr(containers, which)

    async def body(host):
        return await _run_user(host, "id -u", sudo=True)

    uid, trapped, elapsed = asyncio.run(_with_hosts(container, body))
    assert uid == "0"
    assert trapped == "", f"otto typed sudo or su inside the container: {trapped}"
    assert elapsed < _CALL_TIMEOUT / 2


def test_one_host_runs_as_several_users_in_turn(containers):
    async def body(host):
        return [
            await _run_user(host, "id -un"),
            await _run_user(host, "id -un", user="nobody"),
            await _run_user(host, "id -un", user="app"),
            await _run_user(host, "id -un", user="nobody"),
            await _run_user(host, "id -un"),
            await _run_user(host, "id -un", sudo=True),
        ]

    names, trapped, _ = asyncio.run(_with_hosts(containers.root, body))
    assert names == ["root", "nobody", "app", "nobody", "root", "root"]
    assert trapped == ""


def test_each_users_channel_keeps_its_own_directory(containers):
    async def body(host):
        await _run_user(host, "cd /tmp")
        await _run_user(host, "cd /etc", user="app")
        return [await _run_user(host, "pwd"), await _run_user(host, "pwd", user="app")]

    dirs, trapped, _ = asyncio.run(_with_hosts(containers.root, body))
    assert dirs == ["/tmp", "/etc"]
    assert trapped == ""


def test_a_non_root_image_runs_as_its_own_user_and_as_root_on_request(containers):
    async def body(host):
        return [
            await _run_user(host, "id -u"),
            await _run_user(host, "id -u", user="root"),
            await _exec_user(host, "id -u"),
            await _exec_user(host, "id -u", sudo=True),
            await _exec_user(host, "id -u", user="root"),
        ]

    uids, trapped, _ = asyncio.run(_with_hosts(containers.app, body))
    assert uids == ["1000", "0", "1000", "0", "0"]
    assert trapped == ""


def test_a_declared_user_is_the_default_and_sudo_still_means_root(containers):
    async def body(host):
        return [
            await _run_user(host, "id -un"),
            await _exec_user(host, "id -un"),
            await _run_user(host, "id -un", sudo=True),
        ]

    names, trapped, _ = asyncio.run(_with_hosts(containers.root, body, user="nobody"))
    assert names == ["nobody", "nobody", "root"]
    assert trapped == ""


def test_as_user_routes_run_and_exec_and_types_nothing(containers):
    async def body(host):
        seen = [await _run_user(host, "id -u")]
        async with host.as_user(user="root"):
            seen += [await _run_user(host, "id -u"), await _exec_user(host, "id -u")]
        seen.append(await _run_user(host, "id -u"))
        return seen

    uids, trapped, _ = asyncio.run(_with_hosts(containers.app, body))
    assert uids == ["1000", "0", "0", "1000"]
    assert trapped == ""


def test_an_unknown_user_fails_fast_with_dockers_message(containers):
    async def body(host):
        with pytest.raises(Exception) as raised:  # noqa: PT011 — the type is the product's; the text is docker's
            await host.run("id", user="otto-no-such-user", timeout=_CALL_TIMEOUT)
        return str(raised.value)

    message, trapped, elapsed = asyncio.run(_with_hosts(containers.root, body))
    assert "otto-no-such-user" in message
    assert elapsed < 10
    assert trapped == ""


@pytest.mark.parametrize(
    ("which", "user", "want"),
    [
        ("root", None, "root"),
        ("root", "app", "app"),
        ("root", "nobody", "nobody"),
        ("app", None, "app"),
        ("app", "root", "root"),
    ],
)
def test_an_app_shell_runs_as_its_user(containers, which, user, want):
    async def body(host):
        async with InteractiveSh(
            host, timeout=_PROMPT_TIMEOUT, **({"user": user} if user else {})
        ) as sh:
            return (await sh.cmd("id -un")).output

    name, trapped, elapsed = asyncio.run(_with_hosts(getattr(containers, which), body))
    assert name == want
    assert trapped == "", f"otto typed sudo or su inside the container: {trapped}"
    assert elapsed < _CALL_TIMEOUT


def test_an_app_shell_runs_on_a_session_opened_as_a_user(containers):
    async def body(host):
        async with (
            host.open_session("ident-e2e", user="nobody") as session,
            InteractiveSh(session, timeout=_PROMPT_TIMEOUT) as sh,
        ):
            return (await sh.cmd("id -un")).output

    name, trapped, _ = asyncio.run(_with_hosts(containers.root, body))
    assert name == "nobody"
    assert trapped == ""


def test_the_cli_user_and_sudo_options_reach_the_container(
    teardown_default_parent_after, default_parent_host, built_images_default_parent, tmp_path
):
    """``otto host <container> exec --user/--sudo``, the shape the issue was reported in."""
    suffix = teardown_default_parent_after
    up = _run_otto(
        "docker",
        "compose",
        "up",
        _PROJECT1_USE_CASE,
        "--parent",
        default_parent_host,
        xdir=tmp_path,
        compose_suffix=suffix,
    )
    assert up.returncode == 0, up.stderr
    target = f"{default_parent_host}.project1.api"
    cases = [
        (("exec", "--sudo", "id -u"), "0"),
        (("exec", "--user", "nobody", "id -un"), "nobody"),
    ]
    for argv, want in cases:
        result = _run_otto("host", target, *argv, xdir=tmp_path, compose_suffix=suffix, timeout=120)
        assert result.returncode == 0, f"{argv}:\n{result.stdout}\n{result.stderr}"
        assert want in result.stdout.split(), f"{argv}: {result.stdout!r}"
