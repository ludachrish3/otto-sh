"""Application shells the bed's tests drive, shared by every suite that launches them.

:class:`MySql` is the interactive ``mysql`` client on the unix guests
(test1, test2, test3), entered as the ``mysql`` user that the lab file
declares for them: reached from ``vagrant`` through the ``sudo-su-shell``
login proxy that ``tests/custom_hosts`` registers. :func:`mysql_bed_host` is
the host those tests build for it.

:class:`InteractiveSh` is ``sh -i`` with a prompt otto can find: the plainest
application shell, on any host whose shell is POSIX.
"""

import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar

from otto import AppShell
from otto.result import ShellResult
from tests._fixtures.labdata import element_for, ssh_host_data_as

if TYPE_CHECKING:
    from otto.host.remote_host import RemoteHost


class MySql(AppShell):
    """The interactive ``mysql`` client on the ``otto_test`` database, as an app shell.

    ``user = "mysql"`` makes the shell's entry switch the session to the
    ``mysql`` OS user (through the ``sudo-su-shell`` proxy) before launching
    the client.

    The client takes its default database user from the terminal's login
    name (``getlogin()``, the ssh login ``vagrant``), not from the switched
    user, so a bare ``mysql`` connects as ``vagrant@localhost`` and is
    denied. The launch therefore names ``-u mysql``; with the ``mysql`` OS
    user's socket peer credential, ``auth_socket`` lets ``mysql@localhost``
    in with no password. ``--pager=cat`` prints results instead of paging
    them through ``less``.
    """

    launch = "mysql -u mysql --pager=cat otto_test"
    prompt = re.compile(r"mysql> \Z")
    quit_cmd = "quit"
    user = "mysql"


class InteractiveSh(AppShell):
    """``sh -i`` with a set prompt: an application shell that answers any POSIX command.

    ``PS1`` is set on the launch line, so the prompt is one otto can find
    whatever the user's own rc files set; ``-i`` makes the shell prompt on a
    pipe as well as on a terminal. ``ENV=/dev/null``: an interactive ``sh``
    reads the file ``$ENV`` names, which could reset ``PS1`` and leave the
    shell's prompt unfound until the wait runs out.
    """

    launch = "sh"
    args: ClassVar[Sequence[str]] = ("-i",)
    env: ClassVar[Mapping[str, str]] = MappingProxyType({"PS1": "repl> ", "ENV": "/dev/null"})
    prompt = re.compile(r"repl> \Z")
    quit_cmd = "exit"
    posix_shell = True


def mysql_bed_host(element: str, *, login: str = "vagrant", **overrides: object) -> "RemoteHost":
    """*element*'s host from its lab entry, on ssh and scp, its session landing on *login*.

    The one builder for the proxy-user tests: a protocol logs in as the first
    cred that applies, so *login*'s cred is moved first
    (:func:`tests._fixtures.labdata.ssh_host_data_as`); *overrides* replace
    entry fields (``transfer``). Built, never opened.
    """
    from otto.host.factory import create_host_from_dict

    return create_host_from_dict(
        {**ssh_host_data_as(element, login), **overrides}, element=element_for(element)
    )


class RunAnsweredShell:
    """A stand-in application shell whose every line is answered as its target's ``run`` answers it.

    For a scripted or fake host in the unit tests, where there is no shell to
    launch: what those tests prove is how a contract judges a reply, not the
    launch. *target* is anything with an awaitable ``run`` returning
    :class:`~otto.result.Results`.
    """

    def __init__(self, target: Any, **_options: object) -> None:
        self._target = target

    async def __aenter__(self) -> "RunAnsweredShell":  # noqa: PYI034 -- typing.Self is 3.11+
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def cmd(self, line: str) -> ShellResult:
        """*line*'s reply: the target's answer to it, as a shell reply."""
        answer = (await self._target.run(line)).only
        return ShellResult(status=answer.status, command=line, output=answer.output)
