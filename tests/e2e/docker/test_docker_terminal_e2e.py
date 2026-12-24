"""End-to-end: the terminal a container's session gives its programs (#1889).

``docker exec -t`` sets ``TERM=xterm`` inside the container, whatever the
parent's pty is, so a program in a container used to colour and redraw its
prompt where the same program on an ssh session wrote plain lines: Python
3.13's REPL never matched an application shell's ``>>> \\Z``, and bash wrapped
every reply in bracketed-paste sequences. Each test here drives a throwaway
``ubuntu:22.04`` container on test3 (which test3's own setup
pulls, ``images`` of scripts/bed/hosts.json) and checks that the container's terminal is
:data:`~otto.host.terminal_mapping.SESSION_TERM`, as every other session's is,
from ``run``, a named session and an application shell, and that bash in an
application shell answers with plain text.

The container is removed whatever a test did; its name carries an
``otto-term-e2e-`` prefix and a random suffix.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from typing import ClassVar

import pytest

from otto import AppShell
from otto.host.terminal_mapping import SESSION_TERM
from tests._fixtures.bed_images import UBUNTU

from ._containers import on_container, throwaway_container

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("docker_e2e")]

_IMAGE = UBUNTU
_CALL_TIMEOUT = 20.0
_PROMPT_TIMEOUT = 15.0


class _Bash(AppShell):
    """bash on a terminal, with no rc files and a prompt otto can find."""

    launch = "bash"
    args: ClassVar[list[str]] = ["--norc", "--noprofile", "-i"]
    env: ClassVar[dict[str, str]] = {"PS1": "repl> "}
    prompt = re.compile(r"repl> \Z")
    quit_cmd = "exit"


@pytest.fixture
def container() -> Iterator[str]:
    """Lease test3 and start an ``ubuntu:22.04`` container; remove it afterwards."""
    with throwaway_container("otto-term-e2e-", _IMAGE) as name:
        yield name


def test_run_a_named_session_and_an_app_shell_see_the_session_terminal(container):
    async def body(host):
        ran = (await host.run("echo $TERM", timeout=_CALL_TIMEOUT)).only.output
        async with host.open_session("term-e2e") as session:
            named = (await session.run("echo $TERM", timeout=_CALL_TIMEOUT)).only.output
        async with _Bash(host, timeout=_PROMPT_TIMEOUT) as bash:
            app = (await bash.cmd("echo $TERM")).output
        return ran, named, app

    assert asyncio.run(on_container(container, body)) == (SESSION_TERM,) * 3


def test_bash_in_an_app_shell_answers_in_plain_text(container):
    """On ``TERM=xterm`` bash 5.1 wrapped each reply in bracketed-paste sequences."""

    async def body(host):
        async with _Bash(host, timeout=_PROMPT_TIMEOUT) as bash:
            first = (await bash.cmd("echo app_$((6*7))")).output
            second = (await bash.cmd("echo second")).output
        return first, second, bash.exit_status

    assert asyncio.run(on_container(container, body)) == ("app_42", "second", 0)
