"""The tech1 unix guests declare their ``mysql`` proxy user, and the proxy-user tests build from it.

Before the declaration, the app-shell and login-proxy e2e modules and their
stability twins each built their mysql host from an inline entry.
``_INLINE_CREDS`` is that entry's creds as recorded before it was deleted: a
recorded value to compare against, not a source of the creds (the lab file
is). The host those tests now build (:func:`tests._fixtures.app_shells.mysql_bed_host`)
is held to the same login (the first cred), the same ``mysql`` cred, and the
same transport the inline entry built on every guest.
"""

import pytest

from otto.host.element import Element
from otto.host.factory import create_host_from_dict
from tests._fixtures._host_pool import UNIX_POOL
from tests._fixtures.app_shells import mysql_bed_host
from tests._fixtures.labdata import host_data, host_data_as, ssh_host_data_as

_INLINE_CREDS = [
    {"login": "vagrant", "password": "vagrant"},
    {"login": "mysql", "password": "Password1", "proxy": "sudo-su-shell", "via": "vagrant"},
]


def _inline_creds_as(login: str) -> list[dict[str, str]]:
    """The inline creds as the login-proxy e2e ordered them for *login*: that cred first."""
    return sorted(_INLINE_CREDS, key=lambda cred: cred["login"] != login)


@pytest.mark.parametrize("element", UNIX_POOL)
@pytest.mark.parametrize("login", [None, "vagrant", "mysql"])
def test_the_entry_logs_in_as_the_inline_entry_did_and_declares_its_mysql_cred(element, login):
    """The first cred is the inline entry's first, and the `mysql` cred is the inline one."""
    creds = ssh_host_data_as(element, login)["creds"]
    inline = _inline_creds_as(login or "vagrant")
    assert creds[0] == inline[0]
    assert [cred for cred in creds if cred["login"] == "mysql"] == [_INLINE_CREDS[1]]


@pytest.mark.parametrize("element", UNIX_POOL)
def test_the_inline_entry_built_ssh_and_scp_and_the_built_host_still_does(element):
    """The inline entry had no menus, so it built ssh and scp; test2's own entry leads
    with telnet and nc, so the builder pins the pair."""
    inline = create_host_from_dict(
        {"ip": host_data(element)["ip"], "creds": [dict(c) for c in _INLINE_CREDS]},
        element=Element(name=element),
    )
    host = mysql_bed_host(element)
    assert (inline.term, inline.transfer) == ("ssh", "scp")
    assert (host.term, host.transfer) == ("ssh", "scp")


@pytest.mark.parametrize("element", UNIX_POOL)
@pytest.mark.parametrize("login", ["vagrant", "mysql"])
def test_the_built_host_reaches_mysql_from_vagrant(element, login):
    """Building it is also the check that `sudo-su-shell` is registered on this path:
    otto refuses a cred whose proxy is not, when the host is built."""
    host = mysql_bed_host(element, login=login)
    assert host.creds[0].login == login
    mysql = next(cred for cred in host.creds if cred.login == "mysql")
    assert (mysql.proxy, mysql.via) == ("sudo-su-shell", "vagrant")


def test_a_login_the_entry_does_not_declare_is_refused():
    with pytest.raises(ValueError, match="no login 'nobody'"):
        host_data_as("test1", "nobody")


def test_the_proxy_user_is_declared_on_the_unix_guests_only():
    """test4, the embedded and chaos hop, declares no `mysql` cred."""
    assert UNIX_POOL == ("test1", "test2", "test3")
    assert all(cred["login"] != "mysql" for cred in host_data("test4")["creds"])
