"""The survey's check of otto's own commands: no alias reaches them; which functions do.

otto types its own commands inside a wrapper that clears the session's
aliases for that command alone (:meth:`otto.host.command_frame.CommandFrame.own_body`).
The survey proves that on the session it opens, and no more: a throwaway
alias must expand through a plain run first (the positive control), then the
same word, run as otto's own, must not. A shell function is not an alias, and
the wrapper cannot stop one, so the survey also names every function that
shadows a utility otto's own commands run.

The utility list is built from the lists that already name what otto runs,
plus one core tuple for the names no list holds, and is never restated. The
two check lists live here, below ``otto.check``, so the survey can build it
without importing the check layer; ``otto.check.fingerprint`` re-exports them.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

LINK_TOOLS = ["tc", "ip", "ping", "socat", "python3", "bash"]

TUNNEL_TOOLS = ["socat", "bash", "cksum", "mktemp", "head", "tr", "wc"]
"""Tools the tunnel check's probes run on a hop; socat plays every role (spec §5.1)."""

_CORE_OWN_TOOLS: tuple[str, ...] = (
    "rm",
    "ls",
    "cat",
    "cp",
    "mv",
    "mkdir",
    "rmdir",
    "ln",
    "chmod",
    "stat",
    "test",
    "grep",
    "sed",
    "awk",
    "ps",
    "kill",
    "sudo",
    "su",
    "base64",
    "uuencode",
    "uudecode",
    "dd",
    "printf",
    "echo",
    "uname",
    "id",
    "df",
    "sh",
    "docker",
    "insmod",
    "rmmod",
    "reboot",
    "shutdown",
    "poweroff",
    "find",
    "tar",
    "chown",
    "od",
    "readlink",
    "pkill",
    "timeout",
    "nc",
    "ss",
    "netstat",
    "sleep",
    "modinfo",
    "md5sum",
    "true",
    "date",
    "setsid",
    "systemd-run",
    "command",
    "python",
    "lcov",
    "cd",
    "read",
    "sort",
    "wait",
    "[",
    "dirname",
    "loginctl",
    "type",
    "eval",
    "unalias",
)
"""The utilities otto's own commands run that no other list names, plus the wrapper's two words.

A census of every command otto sends as its own found them: the first word of
each simple command that is a utility or a regular builtin (not a shell keyword
or a special builtin), wherever it sits in the line. A word inside a ``sh -c``
or ``bash -c`` script counts too, because an exported bash function or
``$BASH_ENV`` reaches that shell. ``type`` is the function report's own word;
``eval`` and ``unalias`` are the wrapper's: a function of any of them defeats
what it does."""

OWN_COMMAND_UTILITIES: tuple[str, ...] = tuple(
    dict.fromkeys((*LINK_TOOLS, *TUNNEL_TOOLS, *_CORE_OWN_TOOLS))
)
"""Every utility otto's own commands run, each once: the check lists, then the core tuple."""

TYPE_QUERY = "LC_ALL=C type " + " ".join(OWN_COMMAND_UTILITIES)
"""The one own command the function report runs: ``type`` over every utility otto runs.

``LC_ALL=C`` keeps bash's answers in the English this module reads, as
otto's other parsed messages are kept (``product.gcda_check_cmd``); the
``eval`` control still catches output that is unreadable for any other
reason."""

ALIASED_MARK = "__otto_aliased"
"""What the throwaway alias prints: in an owned run's output, an alias reached it."""

RAN_MARK = "__otto_ran"
"""What the owned run prints once it ran: without it, the run proved nothing."""

ALIAS_USE = "__otto_t"
"""The positive control, a plain run: it prints ``__otto_aliased`` where aliases expand."""

ALIAS_DEFINE = f"alias {ALIAS_USE}='echo {ALIASED_MARK}'"
"""The self-test's throwaway alias, defined by a plain run."""

ALIAS_OWN = f"{ALIAS_USE}; echo __otto_r''an"
"""The test, run as otto's own: the alias must not expand, and the marker must print.

The marker is split by an empty quote, so an echoed copy of this line never
holds ``__otto_ran``: only a run that reached the ``echo`` prints it."""

ALIAS_CLEANUP = f"\\unalias {ALIAS_USE} 2>&- || :"
"""Remove the throwaway alias, after any outcome; a shell with no ``unalias`` carries on."""

CLEANUP_TIMEOUT_S = 2.0
"""The cleanup's own bound: it runs even when the survey's budget is spent."""

OwnCheckState = Literal["passed", "failed", "not checked"]

_FUNCTION_LINE = re.compile(r"^(\S+) is an? (?:\S+ )*function")

_TYPE_CONTROL = "eval"
"""The utility whose ``type`` line proves the output was read: a special builtin in every shell."""

_CONTROL_LINE = re.compile(rf"^{_TYPE_CONTROL} is a (?:special )?shell builtin")


@dataclass(frozen=True)
class OwnCommandsCheck:
    """What the survey found about otto's own commands, from one vantage.

    Attributes:
        vantage: Where the check ran: the session, its user, and whether the
            command was typed into a terminal or a pipe. It certifies no other.
        aliases: Whether the alias self-test showed otto's own command
            escaping an alias. ``not checked`` when the test proved nothing,
            a shell that expands no aliases included.
        aliases_detail: Why the self-test failed or was not checked; empty
            when it passed.
        functions: ``failed`` when a shell function shadows a utility of
            :data:`OWN_COMMAND_UTILITIES`; ``not checked`` when ``type``
            gave no answer.
        shadowed: The utilities a shell function shadows, in list order.
        functions_detail: Why the function report was not checked; empty
            otherwise.
    """

    vantage: str
    aliases: OwnCheckState
    aliases_detail: str
    functions: OwnCheckState
    shadowed: tuple[str, ...]
    functions_detail: str


def shadowing_functions(type_output: str, names: Sequence[str]) -> list[str]:
    """Return each of *names* that ``type`` reported as a shell function, in *names*' order.

    bash prints ``rm is a function``, dash and BusyBox ash ``rm is a shell
    function``, zsh ``rm is a shell function from <file>`` or ``rm is an
    autoload shell function``, ksh93 ``rm is an undefined function`` for one
    not yet loaded. Every other line (a missing name's complaint, a path, a
    function body bash prints after its name) is not one, so the output is
    read whatever ``type`` exited.
    """
    found = set()
    for line in type_output.splitlines():
        match = _FUNCTION_LINE.match(line)
        if match is not None:
            found.add(match.group(1))
    return [name for name in names if name in found]


def type_output_readable(type_output: str) -> bool:
    """Whether *type_output* holds ``type``'s answer for ``eval`` in a form this module reads.

    The function report's positive control: ``eval`` is in the query, and
    every shell answers ``eval is a shell builtin`` or ``eval is a special
    shell builtin`` for it, or names it a function when one shadows it. A
    shell whose messages are translated (bash under another locale), or
    output that holds no such line, is not read: no function line found in
    it would prove that none exists.
    """
    lines = type_output.splitlines()
    if any(_CONTROL_LINE.match(line) for line in lines):
        return True
    return _TYPE_CONTROL in shadowing_functions(type_output, [_TYPE_CONTROL])
