"""The core's recognisers: ``id``, the userland probes, ``su`` and ``exit`` in their plain forms."""

import re
from collections.abc import Callable

from ._record import register_core_steps
from ._shell import BUILTINS, Script, Shell, has_tool, not_found, recognise, register_scripts
from .su_model import SU_SCRIPTS


def _id_un(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    return f"{shell.user}\n", 0


def _exit(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    before = shell.user
    words = shell.leaving_words()  # read before the pop: the shell that is leaving says it
    if shell.pop():
        shell.recorder.step("returned", channel=shell.channel, to=shell.user, left=before)
    return words, 0


def _command_v(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    tool = holes["tool"]
    if tool in BUILTINS:
        return f"{tool}\n", 0
    if has_tool(shell, tool):
        return f"/usr/bin/{tool}\n", 0
    return "", 1


def _needs(tool: str, output: str) -> "Callable[[Shell, dict[str, str]], tuple[str, int]]":
    def apply(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
        if has_tool(shell, tool):
            return output, 0
        return not_found(shell, tool)

    return apply


def _applets(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    names = holes["names"].split(" ")
    return "".join(f"{n}={int(has_tool(shell, n))}\n" for n in names), 0


def _bash(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    return "", 0 if shell.world.accounts[shell.user].shell.endswith("/bash") else 1


_EMPTY_MD5 = "d41d8cd98f00b204e9800998ecf8427e  -\n"


def _rejects_dash_t(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    """``timeout -t 1 true`` on the world's coreutils ``timeout``, which has no ``-t``."""
    if has_tool(shell, "timeout"):
        return "timeout: invalid option -- 't'\n", 125
    return not_found(shell, "timeout")


_ROUND_EACH = ";echo @@$?"
"""What follows each command in otto's round batch (``otto.host.userland._round_batch_command``)."""


def _round(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    """The round batch: each command it carries, answered by its own recogniser, then its mark.

    A command no recogniser knows is a harness fault, as it would be asked alone.
    Standard error is the batch's ``2>/dev/null``: what a missing tool's shell
    prints (status 127) is dropped.
    """
    parts = holes["body"].split(_ROUND_EACH)
    if parts[-1] != "":
        raise shell.fault(f"a round batch that does not end with a mark: {holes['body']!r}")
    out = []
    for command in (p.removeprefix(";") for p in parts[:-1]):
        found = recognise(command)
        if found is None or found[0].step != "userland-probe":
            raise shell.fault(f"no userland-probe recogniser for {command!r} in the round batch")
        script, inner = found
        text, status = script.apply(shell, inner)
        text = "" if status in (125, 127) else text
        out.append(f"{text}@@{status}\n")
    return "".join(out), 0


USERLAND_PROBES = (
    Script("userland-probe", "command -v {tool}", _command_v),
    Script("userland-probe", "timeout 1 true", _needs("timeout", "")),
    Script("userland-probe", "timeout -t 1 true", _rejects_dash_t),
    Script("userland-probe", "echo aGk= | base64 -d", _needs("base64", "hi")),
    Script("userland-probe", "echo aGk= | base64 --decode", _needs("base64", "hi")),
    Script("userland-probe", "stat -c %s /dev/null", _needs("stat", "0\n")),
    Script("userland-probe", "wc -c < /dev/null", _needs("wc", "0\n")),
    Script("userland-probe", "md5sum < /dev/null", _needs("md5sum", _EMPTY_MD5)),
    Script("userland-probe", 'test -n "$BASH_VERSION"', _bash),
    Script(
        "userland-probe",
        'for a in {names}; do command -v "$a" >/dev/null 2>&1 && echo "$a=1" || echo "$a=0"; done',
        _applets,
    ),
    Script(
        "userland-probe",
        "({body}) 2>/dev/null",
        _round,
        holes={"body": rf".*{re.escape(_ROUND_EACH)}"},
    ),
)
"""What otto's userland resolution asks a host, each answered from the world's tools."""


def _nothing(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    return "", 0


def _marked(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    shell.session_mark = holes["mark"]
    return "", 0


def register() -> None:
    """Add the core's steps and recognisers."""
    register_core_steps()
    register_scripts(
        Script("opened-with", 'OTTO_SESSION={mark} exec "${SHELL:-/bin/sh}" -l 2>&1', _marked),
        Script("ran", "id -un", _id_un),
        *SU_SCRIPTS,
        Script("typed", "exit", _exit),
        *USERLAND_PROBES,
    )
