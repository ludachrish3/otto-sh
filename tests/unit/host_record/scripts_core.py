"""The core's recognisers: ``id``, the userland probes, ``su`` and ``exit`` in their plain forms."""

from collections.abc import Callable

from ._record import register_core_steps
from ._shell import BUILTINS, Script, Shell, has_tool, not_found, register_scripts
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

USERLAND_PROBES = (
    Script("userland-probe", "command -v {tool}", _command_v),
    Script("userland-probe", "timeout 1 true", _needs("timeout", "")),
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
