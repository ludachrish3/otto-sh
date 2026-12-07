"""``RemoteHost.session_dials``: the rule otto connects by, as data."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from asyncssh import SSHClientConnection

from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.options import ConsoleOptions, SshOptions, TelnetOptions
from otto.host.remote_host import ConsoleRoute, Dial
from otto.host.survey.engine import _declared_port_unix
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.logger.mode import LogMode


def _unix(name: str, ip: str, **extra) -> UnixHost:
    return UnixHost(
        ip=ip,
        element=Element(name=name),
        creds=[Cred(login="user", password="pass")],
        log=LogMode.QUIET,
        **extra,
    )


def _lab(*hosts: UnixHost) -> Lab:
    lab = Lab(name="dials")
    for host in hosts:
        lab.add_host(host)
    return lab


def _console(name: str, ip: str, **opts) -> UnixHost:
    return _unix(
        name, ip, valid_terms=["console"], term="console", console_options=ConsoleOptions(**opts)
    )


def test_direct_ssh_host_is_one_dial_from_otto():
    target = _unix("target", "10.0.0.2", ssh_options=SshOptions(port=2200))
    _lab(target)
    assert target.session_dials() == [
        Dial(dialer=None, host_id="target", address="10.0.0.2", port=2200, kind="ssh")
    ]


@pytest.mark.asyncio
async def test_two_hop_chain_lists_each_ssh_dial_in_order():
    """The dials agree with the tunnel the connection layer really opens."""
    outer = _unix("outer", "10.0.0.1", ssh_options=SshOptions(port=2201))
    inner = _unix("inner", "10.0.0.5", hop="outer", ssh_options=SshOptions(port=2202))
    target = _unix("target", "10.0.0.9", hop="inner", ssh_options=SshOptions(port=2203))
    _lab(outer, inner, target)

    assert target.session_dials() == [
        Dial(dialer=None, host_id="outer", address="10.0.0.1", port=2201, kind="ssh"),
        Dial(dialer="outer", host_id="inner", address="10.0.0.5", port=2202, kind="ssh"),
        Dial(dialer="inner", host_id="target", address="10.0.0.9", port=2203, kind="ssh"),
    ]

    conn = MagicMock(spec=SSHClientConnection)
    with patch("asyncssh.connect", AsyncMock(return_value=conn)) as connect:
        await target._connections._hop.get_tunnel()
    opened = [(c.args[0], c.kwargs["port"]) for c in connect.await_args_list]
    assert opened == [(d.address, d.port) for d in target.session_dials()[:-1]]


def test_telnet_host_behind_a_hop_is_dialled_at_its_telnet_port():
    hop = _unix("hop", "10.0.0.1")
    target = _unix(
        "target",
        "10.0.0.9",
        hop="hop",
        valid_terms=["ssh", "telnet"],
        term="telnet",
        telnet_options=TelnetOptions(port=2323),
    )
    _lab(hop, target)
    assert target.session_dials() == [
        Dial(dialer=None, host_id="hop", address="10.0.0.1", port=22, kind="ssh"),
        Dial(dialer="hop", host_id="target", address="10.0.0.9", port=2323, kind="telnet"),
    ]


def test_console_direct_dials_the_server_console_port_from_the_servers_hop():
    hop = _unix("hop", "10.0.0.1")
    server = _unix("server", "10.0.0.5", hop="hop")
    dev = _console("dev", "10.0.0.9", server="server", port=7001, dial="direct")
    _lab(hop, server, dev)
    assert dev.console_route() == ConsoleRoute(server_id="server", dial="direct", port=7001)
    assert dev.session_dials() == [
        Dial(dialer=None, host_id="hop", address="10.0.0.1", port=22, kind="ssh"),
        Dial(dialer="hop", host_id="server", address="10.0.0.5", port=7001, kind="console"),
    ]


def test_console_over_ssh_has_no_console_port_leg():
    server = _unix("server", "10.0.0.5", ssh_options=SshOptions(port=2222))
    dev = _console("dev", "10.0.0.9", server="server", port=7001, dial="ssh")
    _lab(server, dev)
    assert dev.session_dials() == [
        Dial(dialer=None, host_id="server", address="10.0.0.5", port=2222, kind="ssh")
    ]


def test_console_over_ssh_to_a_telnet_server_is_an_ssh_login_at_its_ssh_port():
    hop = _unix("hop", "10.0.0.1")
    server = _unix(
        "server",
        "10.0.0.5",
        hop="hop",
        valid_terms=["ssh", "telnet"],
        term="telnet",
        ssh_options=SshOptions(port=2222),
        telnet_options=TelnetOptions(port=2323),
    )
    dev = _console("dev", "10.0.0.9", server="server", port=7001, dial="ssh")
    _lab(hop, server, dev)
    assert dev.session_dials() == [
        Dial(dialer=None, host_id="hop", address="10.0.0.1", port=22, kind="ssh"),
        Dial(dialer="hop", host_id="server", address="10.0.0.5", port=2222, kind="ssh"),
    ]


def test_console_over_ssh_to_a_console_managed_server_is_an_ssh_login():
    root = _unix("root", "10.0.0.1")
    server = _console("server", "10.0.0.5", server="root", port=7000, dial="direct")
    dev = _console("dev", "10.0.0.9", server="server", port=7001, dial="ssh")
    _lab(root, server, dev)
    assert dev.session_dials() == [
        Dial(dialer=None, host_id="server", address="10.0.0.5", port=22, kind="ssh")
    ]


def test_a_custom_term_has_its_hops_and_a_final_dial_of_unknown_port():
    hop = _unix("hop", "10.0.0.1")
    target = _unix("target", "10.0.0.9", hop="hop")
    _lab(hop, target)
    target.term = "myterm"
    assert target.session_dials() == [
        Dial(dialer=None, host_id="hop", address="10.0.0.1", port=22, kind="ssh"),
        Dial(dialer="hop", host_id="target", address="10.0.0.9", port=None, kind="myterm"),
    ]
    assert target.dial_port() is None


def test_cycle_raises_the_tunnel_text():
    a = _unix("hosta", "10.0.0.1", hop="hostb")
    b = _unix("hostb", "10.0.0.2", hop="hosta")
    _lab(a, b)
    with pytest.raises(ValueError, match="Circular hop detected: 'hostb' already in chain"):
        a.session_dials()


def test_host_outside_a_lab_has_only_its_own_dial():
    target = _unix("target", "10.0.0.2")
    assert target.session_dials() == [
        Dial(dialer=None, host_id="target", address="10.0.0.2", port=22, kind="ssh")
    ]
    behind = _unix("behind", "10.0.0.3", hop="jump")
    assert behind.session_dials() == [
        Dial(dialer="jump", host_id="behind", address="10.0.0.3", port=22, kind="ssh")
    ]


@pytest.mark.parametrize("term", ["ssh", "telnet"])
def test_survey_declared_port_and_dial_port_agree(term: str):
    host = _unix(
        "target",
        "10.0.0.2",
        valid_terms=["ssh", "telnet"],
        term=term,
        ssh_options=SshOptions(port=2222),
        telnet_options=TelnetOptions(port=2323),
    )
    for name in ("ssh", "telnet"):
        assert _declared_port_unix(host, name, "term") == host.dial_port(name)
    assert _declared_port_unix(host, "shell", "transfer") == host.dial_port()
