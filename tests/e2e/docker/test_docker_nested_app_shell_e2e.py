"""End-to-end: one application inside another in a container's session (#1899).

Each test drives a throwaway ``ubuntu:22.04`` container on test3 (which test3's own
setup pulls, ``images`` of scripts/bed/hosts.json), where nesting was asked for: an
``AppShell`` whose target is another entered ``AppShell`` runs inside it on the
container's one session, a failed inner launch gives the outer back, and an
inner that timed out is interrupted and left while the outer stays usable.

The container is removed whatever a test did; its name carries an
``otto-nest-e2e-`` prefix and a random suffix.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from typing import ClassVar

import pytest

from otto import AppShell
from otto.host.app_shell import (
    AppShellActiveError,
    AppShellLaunchError,
    AppShellTimeoutError,
)
from tests._fixtures.bed_images import UBUNTU

from ._containers import on_container, throwaway_container

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("docker_e2e")]

_IMAGE = UBUNTU
_PROMPT_TIMEOUT = 15.0


class _Outer(AppShell):
    """bash on the container's session: a POSIX shell, so what runs in it is quoted."""

    launch = "bash"
    args: ClassVar[list[str]] = ["--norc", "--noprofile", "-i"]
    env: ClassVar[dict[str, str]] = {"PS1": "outer> "}
    prompt = re.compile(r"outer> \Z")
    quit_cmd = "exit"
    posix_shell = True


class _Inner(_Outer):
    """A second bash, run inside :class:`_Outer`."""

    env: ClassVar[dict[str, str]] = {"PS1": "inner> "}
    prompt = re.compile(r"inner> \Z")


class _Third(AppShell):
    """dash, run inside :class:`_Inner`: the third level."""

    launch = "sh"
    args: ClassVar[list[str]] = ["-i"]
    env: ClassVar[dict[str, str]] = {"PS1": "third> "}
    prompt = re.compile(r"third> \Z")
    quit_cmd = "exit"


@pytest.fixture
def container() -> Iterator[str]:
    """Lease test3 and start an ``ubuntu:22.04`` container; remove it afterwards."""
    with throwaway_container("otto-nest-e2e-", _IMAGE) as name:
        yield name


def test_three_applications_nest_on_one_container_session(container):
    async def body(host):
        async with host.open_session("nest-e2e") as session:
            async with _Outer(session, timeout=_PROMPT_TIMEOUT) as outer:
                await outer.cmd("export WHERE=outer-only")
                async with _Inner(outer, env={"SAID": "it's  spaced"}) as inner:
                    said = (await inner.cmd('echo "$WHERE|$SAID"')).output
                    async with _Third(inner) as third:
                        deepest = (await third.cmd("echo $PS1")).output
                        with pytest.raises(AppShellActiveError, match="_Third"):
                            await outer.cmd("echo nope")
                    back_in_inner = (await inner.cmd("echo $PS1")).output
                back_in_outer = (await outer.cmd("echo $PS1")).output
            shell = (await session.run("echo shell")).only.output
            return said, deepest, back_in_inner, back_in_outer, inner.exit_status, shell

    assert asyncio.run(on_container(container, body)) == (
        "outer-only|it's  spaced",
        "third>",
        "inner>",
        "outer>",
        None,
        "shell",
    )


def test_a_failed_inner_launch_gives_the_outer_back(container):
    class Missing(AppShell):
        launch = "otto_no_such_program_1899"
        prompt = re.compile(r"never> \Z")

    async def body(host):
        async with _Outer(host, timeout=_PROMPT_TIMEOUT) as outer:
            with pytest.raises(AppShellLaunchError) as raised:
                async with Missing(outer):
                    pass
            return raised.value.retcode, (await outer.cmd("echo outer")).output

    assert asyncio.run(on_container(container, body)) == (None, "outer")


def test_a_timed_out_inner_is_interrupted_and_the_outer_answers(container):
    async def body(host):
        async with _Outer(host, timeout=_PROMPT_TIMEOUT) as outer:
            async with _Inner(outer) as inner:
                with pytest.raises(AppShellTimeoutError):
                    await inner.cmd("sleep 60", timeout=1.0)
            return (await outer.cmd("echo outer")).output

    assert asyncio.run(on_container(container, body)) == "outer"
