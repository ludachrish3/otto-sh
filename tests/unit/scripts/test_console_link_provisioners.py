"""Unit guards for the provision scripts of test2's serial console.

test2's serial console is a virtual null-modem built inside the guests:
VirtualBox on arm64 exposes no UART to them. On test2 (the console HOST) a
socat unit holds a pty at ``/dev/ttyV0`` and listens for its far end on the
lab address; a getty answers that pty. On test1 (the console SERVER) a socat
unit dials test2 and holds the other pty, and ser2net serves it on port 4001
single-client. The lab data (``console_options: {"server": "test1", "port":
4001}``) is what otto sees.

The roles are ``scripts/bed/provision/console_host.sh`` and ``console_server.sh``,
whose units name the addresses and ports by shell variable, read off
``scripts/bed/hosts.json``. The guards run the real scripts in a scratch root with the system
commands stubbed (``_bed_provision_harness.py``) and compare the unit files they wrote with the
literal lines a guest must hold: this is the one thing between a transposed address or a swapped
role and a bed that silently offers no console.
"""

import re

import pytest
import yaml

from scripts.bed.hosts import read_hosts
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_provision_harness import PROVISION, Bed

_TEST2_LAB_IP = "10.10.200.12"
_LINK_PORT = 4102
_KEEPALIVE = "keepalive,keepidle=10,keepintvl=5,keepcnt=3"
"""TCP keepalives on both ends of the link.

An idle console sends nothing, so a hard-stopped peer never produces a RST:
without keepalives the surviving socat holds a dead socket forever and the
console goes silent. With them the peer is declared dead ~25 s into the
silence, socat exits, and its unit restarts.
"""

_LINK_UNIT = "/etc/systemd/system/console-link.service"
_GETTY_UNIT = "/etc/systemd/system/serial-getty@ttyV0.service"


def _code(script: str) -> str:
    """The script's text without its comment lines (a role's prose may name what it is not)."""
    lines = (PROVISION / f"{script}.sh").read_text().splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#")) + "\n"


@pytest.fixture
def host(tmp_path) -> Bed:
    """test2 after the console host role ran for real, in a scratch root."""
    (tmp_path / "host").mkdir()
    bed = Bed(tmp_path / "host")
    assert bed.run("console_host", "install", "test2").returncode == 0
    return bed


@pytest.fixture
def server(tmp_path) -> Bed:
    """test1 after the console server role ran for real, in a scratch root."""
    (tmp_path / "server").mkdir()
    bed = Bed(tmp_path / "server")
    assert bed.run("console_server", "install", "test1").returncode == 0
    return bed


def test_a_role_run_on_the_wrong_host_is_refused(tmp_path):
    bed = Bed(tmp_path)
    assert "is not the console host" in bed.run("console_host", "install", "test1").stderr
    assert "is not the console server" in bed.run("console_server", "install", "test2").stderr


# --- test2: the console host --------------------------------------------------


def test_the_host_socat_listens_on_the_lab_address_only(host):
    """test2's pty is reachable from test1 over the lab wire and nowhere else.

    ``bind=`` pins the listener to test2's lab address: without it (or with
    ``0.0.0.0``) the console is also offered on the NAT and data-plane NICs.
    ``reuseaddr`` lets a restart rebind at once.

    NO ``fork``: a serial line has one peer. With ``fork`` the pty is opened
    once in the parent and each connection's child unlinks ``/dev/ttyV0`` on
    exit, so the next getty respawn waits for a link that never returns.
    Without it socat exits when test1 disconnects, and the unit's restart
    makes a new pty and link that the getty follows.
    """
    body = host.read(_LINK_UNIT)
    expected = (
        "ExecStart=/usr/bin/socat -d -d pty,raw,echo=0,link=/dev/ttyV0 "
        f"tcp-listen:{_LINK_PORT},bind={_TEST2_LAB_IP},reuseaddr,{_KEEPALIVE}\n"
    )
    assert expected in body
    assert ",fork" not in body


def test_the_host_socat_unit_restarts_without_limit(host):
    """socat exits on every test1 disconnect; systemd must never give up on it."""
    unit = host.read(_LINK_UNIT)
    assert "\nRestart=always\n" in unit
    assert "\nStartLimitIntervalSec=0\n" in unit


def test_the_host_answers_its_pty_with_a_getty(host):
    """A getty on ttyV0 is what puts ``test2 login:`` on the line."""
    body = host.read(_GETTY_UNIT)
    assert re.search(r"^ExecStart=-/sbin/agetty -L .*\bttyV0\b", body, re.MULTILINE)
    enabled = {path.name for path in (host.state / "enabled").iterdir()}
    assert {"console-link.service", "serial-getty@ttyV0.service"} <= enabled


def test_the_host_getty_follows_the_socat_unit_across_restarts(host):
    """The getty's pty is REPLACED each time socat restarts.

    Survival is a ``Restart=`` policy, not ``BindsTo``: agetty exits on the
    hangup of the vanished pty, ``Restart=always`` brings it back, and its
    ``ExecStartPre`` waits for the new link. ``BindsTo`` would stop the getty
    with socat and leave it stopped after socat's own automatic restart.
    """
    unit = host.read(_GETTY_UNIT)
    for line in [
        "Wants=console-link.service",
        "After=console-link.service",
        "StartLimitIntervalSec=0",
        "Restart=always",
        # The stock serial-getty ordering: no login before user sessions are
        # allowed (pam_nologin), and none in rescue mode.
        "After=systemd-user-sessions.service",
        "Before=getty.target",
        "Conflicts=rescue.service",
    ]:
        assert f"\n{line}\n" in unit, line
    assert "BindsTo=" not in unit
    assert re.search(r"^ExecStartPre=.*until \[ -e /dev/ttyV0 \]", unit, re.MULTILINE)
    # The template's udev binding would wait forever: a socat pty link is not
    # a udev device, so dev-ttyV0.device never appears.
    assert "dev-%i.device" not in unit
    assert "dev-ttyV0.device" not in unit


def test_the_host_runs_no_ser2net_and_dials_nobody(host):
    """Role guard: the console HOST neither serves ser2net nor dials test2."""
    body = _code("console_host") + host.read(_LINK_UNIT)
    assert "ser2net" not in body
    assert f"tcp:{_TEST2_LAB_IP}" not in body
    assert not host.exists("/etc/ser2net.yaml")


# --- test1: the console server ------------------------------------------------


def test_the_server_socat_dials_test2_and_retries(server):
    """test1's end of the null-modem dials test2's listener and never gives up.

    test2 may boot after test1 (or be halted): the dial fails, socat exits,
    and ``Restart=always`` with a short ``RestartSec`` tries again, with no
    start limit: five failed dials in ten seconds must not stop the retries.
    """
    unit = server.read(_LINK_UNIT)
    expected = (
        "ExecStart=/usr/bin/socat pty,raw,echo=0,link=/dev/ttyV0 "
        f"tcp:{_TEST2_LAB_IP}:{_LINK_PORT},{_KEEPALIVE}\n"
    )
    assert expected in unit
    assert "\nRestart=always\n" in unit
    assert "\nStartLimitIntervalSec=0\n" in unit
    restart_sec = re.search(r"^RestartSec=(\d+)$", unit, re.MULTILINE)
    assert restart_sec
    assert 0 < int(restart_sec.group(1)) <= 5


def test_ser2net_serves_the_pty_single_client_on_4001(server):
    """The one telnet listener both console dial modes reach.

    No host in the accepter: bound on every address, so ``dial: ssh``
    (localhost:4001 inside test1) and ``dial: direct`` (10.10.200.11:4001)
    meet the same listener. A serial line is single-client.
    """
    config = yaml.safe_load(server.read("/etc/ser2net.yaml"))
    [connection] = [value for key, value in config.items() if key.startswith("connection")]
    assert connection["accepter"] == "telnet(rfc2217),tcp,4001"
    assert connection["connector"] == "serialdev,/dev/ttyV0,115200n81,local"
    assert connection["options"]["max-connections"] == 1


def test_the_server_runs_no_getty_and_listens_for_nobody(server):
    """Role guard: the console SERVER answers no login and opens no link port."""
    body = _code("console_server") + server.read(_LINK_UNIT)
    assert "getty" not in body
    assert "tcp-listen" not in body
    assert not server.exists(_GETTY_UNIT)


# --- both --------------------------------------------------------------------


def test_the_console_roles_are_the_hosts_json_roles_of_exactly_their_hosts():
    """test1 serves, test2 hosts, test3 does neither; the table, not a Vagrantfile line, says so."""
    table = read_hosts()
    roles = {key: host["roles"] for key, host in table["host"].items()}
    assert {key for key, found in roles.items() if "console_server" in found} == {
        table["console"]["server"]
    }
    assert {key for key, found in roles.items() if "console_host" in found} == {
        table["console"]["host"]
    }
    assert (table["console"]["server"], table["console"]["host"]) == ("test1", "test2")
    text = (CHECKOUT_ROOT / "Vagrantfile").read_text()
    assert "console-link" not in text, "a console unit is stated in the scripts alone"
    assert "ser2net" not in text


def test_the_console_units_are_started_and_a_changed_one_is_restarted(host, server):
    """`start` brings both units up; the first run marked them, so each is restarted once."""
    for bed, script, host_id, units in (
        (host, "console_host", "test2", ["console-link.service", "serial-getty@ttyV0.service"]),
        (server, "console_server", "test1", ["console-link.service", "ser2net.service"]),
    ):
        start = bed.run(script, "start", host_id)
        assert start.returncode == 0, start.stderr
        assert "systemctl daemon-reload" in start.calls
        for unit in units:
            assert f"systemctl restart {unit}" in start.calls, (script, unit)
        again = bed.run(script, "start", host_id)
        assert [call for call in again.calls if "restart" in call] == []
        for unit in units:
            assert f"systemctl start {unit}" in again.calls


def test_both_provisioners_are_non_interactive_and_idempotent():
    """Re-provisioning either host is safe and never stops at a prompt.

    Every file is written whole by ``bed_put`` (never appended to), and only when its text
    differs; a changed file marks its unit, and ``start`` restarts just a marked unit.
    """
    lib = (PROVISION / "_lib.sh").read_text()
    assert "export DEBIAN_FRONTEND=noninteractive" in lib
    # A conffile we overwrite (/etc/ser2net.yaml) would otherwise make a
    # later package upgrade stop at dpkg's prompt; DEBIAN_FRONTEND does
    # not cover conffile prompts.
    assert "apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold" in lib
    for script in ("console_host", "console_server"):
        body = _code(script)
        assert ">>" not in body
        assert "cat >" not in body
        assert "systemctl restart" not in body
