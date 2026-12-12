"""Application shells the bed's tests drive, shared by every suite that launches them.

:class:`MySql` is the interactive ``mysql`` client on the unix guests
(test1, test2, test3), entered as the ``mysql`` user that the lab file
declares for them: reached from ``vagrant`` through the ``sudo-su-shell``
login proxy that ``tests/custom_hosts`` registers. :func:`mysql_bed_host` is
the host those tests build for it.
"""

import re
from typing import TYPE_CHECKING

from otto import AppShell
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
