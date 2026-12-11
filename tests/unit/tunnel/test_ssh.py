"""The ssh carrier: exact argv, the login it sets up, and its place in ``add_tunnel``."""

import asyncio
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from otto.host.errors import HostCommandError, HostUnreachableError
from otto.result import CommandResult
from otto.tunnel import manage
from otto.tunnel.carrier import CarrierHop, TunnelCarrier, build_carrier
from otto.tunnel.discovery import DISCOVERY_PS_COMMAND
from otto.tunnel.manage import ResolvedHop, _carrier_hop, add_tunnel, add_tunnels
from otto.tunnel.model import Direction, Tunnel, TunnelHop, TunnelSetup
from otto.tunnel.sentinel import encode_sentinel
from otto.tunnel.socat import FREE_PORT_PROBE_COMMAND, SocatCarrier
from otto.tunnel.ssh import (
    IDENTITY_COMMAND,
    KEY_OPTIONS,
    SshCarrier,
    admit_command,
    authorized_line,
    control_path,
    forward_ssh_args,
    login_check_command,
    login_options,
)
from otto.utils import Status
from tests._fixtures.fleet import DoubleLab
from tests.conftest import active_context

_LOGIN = [
    "-i",
    "~/.ssh/otto-tunnel",
    "-o",
    "IdentitiesOnly=yes",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=accept-new",
    "-o",
    "UserKnownHostsFile=~/.ssh/otto-tunnel.known_hosts",
    "-o",
    "NoHostAuthenticationForLocalhost=yes",
    "-o",
    "ConnectTimeout=10",
]


def _master(socket: str, forward: str, peer: str) -> list[str]:
    """The whole argv of one tunnel process, spelled out once for every role's test."""
    return [
        "ssh",
        "-N",
        "-M",
        "-S",
        socket,
        "-o",
        "ControlPersist=no",
        *_LOGIN,
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-L",
        forward,
        peer,
    ]


class TestArgv:
    def test_the_login_options_are_exactly_these(self) -> None:
        assert login_options() == _LOGIN

    def test_ingress_listens_on_the_service_port_and_logs_in_to_the_next_hop(self) -> None:
        argv = SshCarrier().ingress_args(
            "tcp", service_port=8080, bind_ip="10.0.0.1", next_ip="10.0.0.2", carrier_port=61001
        )
        assert argv == _master(
            "~/.ssh/otto-tunnel-10.0.0.1-8080", "10.0.0.1:8080:127.0.0.1:61001", "10.0.0.2"
        )

    def test_relay_listens_on_loopback_and_hands_on_to_the_next_hop_s_loopback(self) -> None:
        argv = SshCarrier().relay_args("tcp", carrier_port=61001, next_ip="10.0.0.3")
        assert argv == _master(
            "~/.ssh/otto-tunnel-127.0.0.1-61001", "127.0.0.1:61001:127.0.0.1:61001", "10.0.0.3"
        )

    def test_egress_logs_in_to_its_own_host_and_delivers_to_the_service(self) -> None:
        argv = SshCarrier().egress_args(
            "tcp", service_port=8080, deliver_ip="127.0.0.1", carrier_port=61001
        )
        assert argv == _master(
            "~/.ssh/otto-tunnel-127.0.0.1-61001", "127.0.0.1:61001:127.0.0.1:8080", "127.0.0.1"
        )

    def test_egress_delivers_to_a_dest_address_from_its_own_host(self) -> None:
        argv = SshCarrier().egress_args(
            "tcp", service_port=8080, deliver_ip="10.0.9.9", carrier_port=61001
        )
        assert argv[-3:] == ["-L", "127.0.0.1:61001:10.0.9.9:8080", "127.0.0.1"]

    def test_an_ipv6_address_is_bracketed_in_the_forward_and_bare_as_the_peer(self) -> None:
        argv = forward_ssh_args(
            listen_ip="fd00::1",
            listen_port=8080,
            target_ip="fd00::2",
            target_port=9,
            peer="fd00::2",
        )
        assert argv[-3:] == ["-L", "[fd00::1]:8080:[fd00::2]:9", "fd00::2"]

    def test_the_control_socket_is_named_for_the_listener(self) -> None:
        assert control_path("10.0.0.1", 8080) == "~/.ssh/otto-tunnel-10.0.0.1-8080"

    def test_a_scope_id_s_percent_is_not_read_as_a_control_path_token(self) -> None:
        assert control_path("fe80::1%eth0", 8080) == "~/.ssh/otto-tunnel-fe80::1%%eth0-8080"

    def test_the_two_processes_of_a_tunnel_on_one_hop_never_share_a_socket(self) -> None:
        carrier = SshCarrier()
        ingress = carrier.ingress_args(
            "tcp", service_port=8080, bind_ip="10.0.0.1", next_ip="10.0.0.2", carrier_port=61001
        )
        egress = carrier.egress_args(
            "tcp", service_port=8080, deliver_ip="127.0.0.1", carrier_port=61002
        )
        assert ingress[4] != egress[4]

    @pytest.mark.parametrize("bad", ["-oProxyCommand=id", "10.0.0.2 -R 1:h:2", "a;b", ""])
    def test_an_address_that_is_not_an_address_never_reaches_the_argv(self, bad: str) -> None:
        with pytest.raises(ValueError, match="is not a valid IP address or DNS hostname"):
            SshCarrier().relay_args("tcp", carrier_port=61001, next_ip=bad)
        with pytest.raises(ValueError, match="is not a valid IP address or DNS hostname"):
            SshCarrier().egress_args("tcp", service_port=80, deliver_ip=bad, carrier_port=61001)
        with pytest.raises(ValueError, match="is not a valid IP address or DNS hostname"):
            login_check_command(bad)

    def test_udp_is_refused_by_every_builder(self) -> None:
        carrier = SshCarrier()
        with pytest.raises(ValueError, match="tcp only"):
            carrier.relay_args("udp", carrier_port=61001, next_ip="10.0.0.2")
        with pytest.raises(ValueError, match="tcp only"):
            carrier.ingress_args(
                "udp", service_port=1, bind_ip="10.0.0.1", next_ip="10.0.0.2", carrier_port=2
            )
        with pytest.raises(ValueError, match="tcp only"):
            carrier.egress_args("udp", service_port=1, deliver_ip="127.0.0.1", carrier_port=2)

    def test_an_idle_timeout_is_refused_by_every_builder(self) -> None:
        with pytest.raises(ValueError, match="idle"):
            SshCarrier().relay_args("tcp", carrier_port=61001, next_ip="10.0.0.2", idle_timeout=5)


class TestContract:
    def test_ssh_is_registered_first_party(self) -> None:
        assert build_carrier(name="ssh") is SshCarrier

    def test_it_forwards_tcp_only_and_never_idles_out(self) -> None:
        assert SshCarrier.supported_protocols == frozenset({"tcp"})
        assert SshCarrier.supports_idle_timeout is False

    def test_the_requirements_probe_asks_for_ssh_ssh_keygen_and_bash(self) -> None:
        assert SshCarrier.requirements_command == (
            "command -v ssh >/dev/null 2>&1 && command -v ssh-keygen >/dev/null 2>&1 "
            "&& command -v bash >/dev/null 2>&1 && echo ok || echo no"
        )

    def test_a_carrier_prepares_nothing_and_idles_out_unless_it_says_otherwise(self) -> None:
        assert TunnelCarrier.supports_idle_timeout is True
        assert TunnelCarrier.preparation == ""
        assert SocatCarrier.preparation == ""
        # The default prepare reaches no hop: this one's `run` would raise.
        asyncio.run(SocatCarrier().prepare(hops=[CarrierHop(name="a", ip="10.0.0.1", run=_never)]))


async def _never(_command: str) -> str:
    raise AssertionError("the default prepare must not run anything")


_KEY_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
_KEY_B = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
_KEY_C = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICcccccccccccccccccccccccccccccccccccccccccc"


def _line(key: str) -> str:
    return f"{KEY_OPTIONS} {key} otto-tunnel"


class TestAuthorizedLine:
    def test_the_key_may_forward_ports_and_run_only_the_login_check(self) -> None:
        assert authorized_line(f"{_KEY_A} someone@host\n") == (
            'command="true",no-agent-forwarding,no-pty,no-user-rc,no-X11-forwarding '
            f"{_KEY_A} otto-tunnel"
        )

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "cat: /home/u/.ssh/otto-tunnel.pub: No such file",
            f"{_KEY_A}' ; rm -rf ~ '",
            "ssh-ed25519",
        ],
    )
    def test_anything_but_one_public_key_is_refused(self, bad: str) -> None:
        with pytest.raises(ValueError, match="not an ssh public key"):
            authorized_line(bad)


def _sh(home: Path, command: str) -> subprocess.CompletedProcess[str]:
    """Run *command* as a hop would, with *home* as the user's home directory."""
    sh = shutil.which("sh")
    assert sh is not None
    return subprocess.run(
        [sh, "-c", command],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


class TestCommandsOnARealShell:
    """The provisioning commands, run for real against a throwaway home directory."""

    def test_admitting_twice_leaves_each_line_once(self, tmp_path: Path) -> None:
        command = admit_command([_line(_KEY_A), _line(_KEY_B)])
        assert _sh(tmp_path, command).returncode == 0
        assert _sh(tmp_path, command).returncode == 0
        keys = tmp_path / ".ssh" / "authorized_keys"
        assert keys.read_text().splitlines() == [_line(_KEY_A), _line(_KEY_B)]
        assert keys.stat().st_mode & 0o777 == 0o600
        assert (tmp_path / ".ssh").stat().st_mode & 0o777 == 0o700

    def test_a_file_without_a_final_newline_keeps_its_last_line_whole(self, tmp_path: Path) -> None:
        (tmp_path / ".ssh").mkdir(mode=0o700)
        keys = tmp_path / ".ssh" / "authorized_keys"
        keys.write_text(f"{_KEY_C} mine")
        assert _sh(tmp_path, admit_command([_line(_KEY_A)])).returncode == 0
        assert keys.read_text().splitlines() == [f"{_KEY_C} mine", _line(_KEY_A)]

    def test_the_user_s_own_lines_are_kept(self, tmp_path: Path) -> None:
        (tmp_path / ".ssh").mkdir(mode=0o700)
        keys = tmp_path / ".ssh" / "authorized_keys"
        keys.write_text(f"{_KEY_C} mine\n")
        assert _sh(tmp_path, admit_command([_line(_KEY_A)])).returncode == 0
        assert keys.read_text() == f"{_KEY_C} mine\n{_line(_KEY_A)}\n"

    def test_the_identity_command_makes_a_key_once_and_prints_it_every_time(
        self, tmp_path: Path
    ) -> None:
        first = _sh(tmp_path, IDENTITY_COMMAND)
        assert first.returncode == 0, first.stderr
        second = _sh(tmp_path, IDENTITY_COMMAND)
        assert second.stdout == first.stdout
        assert first.stdout.startswith("ssh-ed25519 ")
        # What it prints is what gets admitted.
        assert authorized_line(first.stdout).startswith(f"{KEY_OPTIONS} ssh-ed25519 ")
        assert (tmp_path / ".ssh" / "otto-tunnel").stat().st_mode & 0o777 == 0o600


class TestLoginCheck:
    def test_it_makes_the_login_a_tunnel_process_makes_and_forwards_over_it(self) -> None:
        assert login_check_command("10.0.0.2") == (
            "out=$(ssh -i '~/.ssh/otto-tunnel' -o IdentitiesOnly=yes -o BatchMode=yes "
            "-o StrictHostKeyChecking=accept-new "
            "-o 'UserKnownHostsFile=~/.ssh/otto-tunnel.known_hosts' "
            "-o NoHostAuthenticationForLocalhost=yes -o ConnectTimeout=10 "
            "-W 127.0.0.1:22 10.0.0.2 </dev/null 2>&1) && echo ok || "
            'case "$out" in *"open failed: connect failed"*) echo ok ;; '
            "*) printf 'no %s\\n' \"$out\" ;; esac"
        )

    @staticmethod
    def _answer(tmp_path: Path, ssh_script: str) -> str:
        """What the probe prints when the ``ssh`` it runs is *ssh_script*."""
        fake = tmp_path / "bin" / "ssh"
        fake.parent.mkdir()
        fake.write_text(f"#!/bin/sh\n{ssh_script}\n")
        fake.chmod(0o755)
        sh = shutil.which("sh")
        assert sh is not None
        done = subprocess.run(
            [sh, "-c", login_check_command("10.0.0.2")],
            env={**os.environ, "PATH": f"{fake.parent}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert done.returncode == 0
        return done.stdout

    def test_a_forwarded_connection_that_opened_is_ok(self, tmp_path: Path) -> None:
        assert self._answer(tmp_path, "echo SSH-2.0-OpenSSH_9.6; exit 0") == "ok\n"

    def test_a_peer_that_refuses_to_forward_is_not_ok(self, tmp_path: Path) -> None:
        refused = (
            "echo 'channel 0: open failed: administratively prohibited: open failed' >&2; "
            "echo 'stdio forwarding failed' >&2; exit 255"
        )
        answer = self._answer(tmp_path, refused)
        assert answer.startswith("no channel 0: open failed: administratively prohibited")

    def test_a_forward_the_peer_allowed_and_could_not_connect_is_ok(self, tmp_path: Path) -> None:
        # Its sshd is on another port: the forward was allowed, which is the question.
        unanswered = (
            "echo 'channel 0: open failed: connect failed: Connection refused' >&2; "
            "echo 'stdio forwarding failed' >&2; exit 255"
        )
        assert self._answer(tmp_path, unanswered) == "ok\n"

    def test_a_refused_key_is_not_ok(self, tmp_path: Path) -> None:
        answer = self._answer(tmp_path, "echo 'Permission denied (publickey).' >&2; exit 255")
        assert answer == "no Permission denied (publickey).\n"


@dataclass
class _Hop:
    """A scripted hop for ``prepare``: it prints a key, admits, and answers each login check."""

    name: str
    ip: str
    key: str
    refuses: frozenset[str] = frozenset()
    """Peer addresses this hop's login check fails for."""
    identity_output: str | None = None
    commands: list[str] = field(default_factory=list)

    async def run(self, command: str) -> str:
        self.commands.append(command)
        if command == IDENTITY_COMMAND:
            return self.identity_output if self.identity_output is not None else f"{self.key} x\n"
        if command.startswith("out=$(ssh "):
            peer = command.split(" </dev/null", maxsplit=1)[0].rsplit(" ", 1)[-1]
            if peer in self.refuses:
                return "no Permission denied (publickey).\n"
            return "ok\n"
        return ""

    def hop(self) -> CarrierHop:
        return CarrierHop(name=self.name, ip=self.ip, run=self.run)


def _three() -> list[_Hop]:
    return [
        _Hop("a", "10.0.0.1", _KEY_A),
        _Hop("b", "10.0.0.2", _KEY_B),
        _Hop("c", "10.0.0.3", _KEY_C),
    ]


class TestPrepare:
    def test_every_hop_admits_the_hops_that_log_in_to_it(self) -> None:
        hops = _three()
        asyncio.run(SshCarrier().prepare(hops=[h.hop() for h in hops]))
        a, b, c = hops
        # An endpoint admits its neighbour and itself (its egress logs in to its own host).
        assert a.commands[1] == admit_command([_line(_KEY_A), _line(_KEY_B)])
        assert b.commands[1] == admit_command([_line(_KEY_A), _line(_KEY_C)])
        assert c.commands[1] == admit_command([_line(_KEY_B), _line(_KEY_C)])

    def test_every_login_a_process_will_make_is_proven_in_path_order(self) -> None:
        hops = _three()
        asyncio.run(SshCarrier().prepare(hops=[h.hop() for h in hops]))
        a, b, c = hops
        assert a.commands[0] == b.commands[0] == c.commands[0] == IDENTITY_COMMAND
        assert a.commands[2:] == [login_check_command("10.0.0.2"), login_check_command("127.0.0.1")]
        assert b.commands[2:] == [login_check_command("10.0.0.1"), login_check_command("10.0.0.3")]
        assert c.commands[2:] == [login_check_command("10.0.0.2"), login_check_command("127.0.0.1")]

    def test_a_direct_pair_admits_and_proves_both_ways_and_each_loopback(self) -> None:
        a, b = _three()[:2]
        asyncio.run(SshCarrier().prepare(hops=[a.hop(), b.hop()]))
        assert a.commands[1] == admit_command([_line(_KEY_A), _line(_KEY_B)])
        assert b.commands[1] == admit_command([_line(_KEY_A), _line(_KEY_B)])
        assert a.commands[2:] == [login_check_command("10.0.0.2"), login_check_command("127.0.0.1")]
        assert b.commands[2:] == [login_check_command("10.0.0.1"), login_check_command("127.0.0.1")]

    def test_a_refused_login_names_both_hops_and_what_ssh_said(self) -> None:
        hops = _three()
        hops[1].refuses = frozenset({"10.0.0.3"})
        with pytest.raises(HostCommandError) as refused:
            asyncio.run(SshCarrier().prepare(hops=[h.hop() for h in hops]))
        message = str(refused.value)
        assert "host 'b' cannot log in to 'c' (10.0.0.3) over ssh" in message
        assert "Permission denied (publickey)." in message

    def test_an_endpoint_that_cannot_log_in_to_itself_is_named(self) -> None:
        hops = _three()
        hops[2].refuses = frozenset({"127.0.0.1"})
        with pytest.raises(
            HostCommandError, match=r"host 'c' cannot log in to 'c' \(127\.0\.0\.1\)"
        ):
            asyncio.run(SshCarrier().prepare(hops=[h.hop() for h in hops]))

    def test_the_first_refusal_in_path_order_is_the_one_raised(self) -> None:
        hops = _three()
        hops[0].refuses = frozenset({"10.0.0.2"})
        hops[2].refuses = frozenset({"10.0.0.2"})
        with pytest.raises(HostCommandError, match="host 'a' cannot log in to 'b'"):
            asyncio.run(SshCarrier().prepare(hops=[h.hop() for h in hops]))

    @pytest.mark.parametrize("output", ["", "\n", "cat: ~/.ssh/otto-tunnel.pub: No such file\n"])
    def test_a_hop_that_prints_no_key_is_named_and_nothing_is_admitted(self, output: str) -> None:
        hops = _three()
        hops[1].identity_output = output
        with pytest.raises(HostCommandError, match="host 'b' has no usable ssh key"):
            asyncio.run(SshCarrier().prepare(hops=[h.hop() for h in hops]))
        assert all(h.commands == [IDENTITY_COMMAND] for h in hops)


@dataclass
class _Host:
    """A scripted lab host for a whole ``add_tunnel`` over the ssh carrier."""

    id: str
    ip: str
    key: str
    calls: list
    interfaces: dict = field(default_factory=dict)
    has_bash: bool = True
    ps_texts: list = field(default_factory=lambda: [""])
    login_ok: bool = True
    admit_status: Status = Status.Success
    admit_timeout: bool = False
    listening: list = field(default_factory=lambda: [""])
    """Replies to the listening-port probe: each is used once, the last one for ever."""
    killed: bool = False

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.calls.append((self.id, cmd))
        output, status, timed_out = "", Status.Success, False
        if cmd == SshCarrier.requirements_command:
            output = "ok"
        elif cmd == IDENTITY_COMMAND:
            output = f"{self.key} x"
        elif cmd.startswith("out=$(ssh "):
            output = "ok" if self.login_ok else "no Permission denied (publickey)."
        elif cmd.startswith("mkdir -p -m 700 ~/.ssh && touch"):
            status, timed_out = self.admit_status, self.admit_timeout
        elif cmd == DISCOVERY_PS_COMMAND:
            output = self.ps_texts.pop(0) if len(self.ps_texts) > 1 else self.ps_texts[0]
        elif cmd == FREE_PORT_PROBE_COMMAND:
            output = self.listening.pop(0) if len(self.listening) > 1 else self.listening[0]
        elif cmd.startswith("kill "):
            self.killed = True
        return CommandResult(status=status, output=output, command=cmd, timed_out=timed_out)


_LO = 49152
_AB = [("a", None), ("b", None)]


class _Lowest:
    def choice(self, seq: list[int]) -> int:
        return min(seq)


@pytest.fixture(autouse=True)
def _lowest_first_carrier_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    """Carrier ports are drawn at random; pin the draw so each test can name them."""
    monkeypatch.setattr(manage, "_carrier_rng", _Lowest())


def _pair() -> tuple[DoubleLab, list, Tunnel]:
    calls: list = []
    a = _Host("a", "10.0.0.1", _KEY_A, calls)
    b = _Host("b", "10.0.0.2", _KEY_B, calls)
    tunnel = Tunnel(
        protocol="tcp",
        service_port=8080,
        path=(TunnelHop("a"), TunnelHop("b")),
        setup=TunnelSetup(carrier="ssh", delivery="127.0.0.1"),
    )
    return DoubleLab(hosts={"a": a, "b": b}), calls, tunnel


def _ps(tunnel: Tunnel, host_id: str) -> str:
    """The ``ps`` listing of *tunnel*'s two processes on *host_id*, as ssh masters."""
    index = next(i for i, hop in enumerate(tunnel.path) if hop.host == host_id)
    lines = []
    for pid, (host, direction, role) in enumerate(sorted(tunnel.expected_processes(), key=str)):
        if host != host_id:
            continue
        port = _LO if direction is Direction.FWD else _LO + 1
        token = encode_sentinel(
            tunnel=tunnel, direction=direction, role=role, hop_index=index, carrier_port=port
        )
        lines.append(f"  {100 + pid} 00:10 {token} -N -M -S ~/.ssh/otto-tunnel-127.0.0.1-{port}")
    return "\n".join(lines)


def _is_launch(cmd: str) -> bool:
    return cmd.startswith("bash -c 'if command -v systemd-run")


class TestAddOverSsh:
    def test_the_login_is_set_up_after_the_tool_check_and_before_any_launch(self) -> None:
        lab, calls, tunnel = _pair()
        for host in lab.hosts.values():
            host.ps_texts = ["", _ps(tunnel, host.id)]

        added = asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, carrier="ssh"))

        assert added.tunnel.setup == TunnelSetup(carrier="ssh", delivery="127.0.0.1")
        commands = [cmd for _host, cmd in calls]
        first_launch = next(i for i, cmd in enumerate(commands) if _is_launch(cmd))
        last_tool = max(i for i, c in enumerate(commands) if c == SshCarrier.requirements_command)
        logins = [i for i, cmd in enumerate(commands) if cmd.startswith("out=$(ssh ")]
        assert len(logins) == 4
        assert last_tool < min(logins) < max(logins) < first_launch
        launches = [cmd for cmd in commands if _is_launch(cmd)]
        assert len(launches) == 4
        assert all(" ssh -N -M -S " in cmd for cmd in launches)

    def test_the_launched_argv_is_the_carrier_s(self) -> None:
        lab, calls, tunnel = _pair()
        for host in lab.hosts.values():
            host.ps_texts = ["", _ps(tunnel, host.id)]
        asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, carrier="ssh"))
        ingress = next(
            cmd for host, cmd in calls if host == "a" and _is_launch(cmd) and "fwd:ingress" in cmd
        )
        assert f"-L 10.0.0.1:8080:127.0.0.1:{_LO} 10.0.0.2" in ingress
        assert "ssh -N -M -S " in ingress
        assert "~/.ssh/otto-tunnel-10.0.0.1-8080" in ingress

    def test_a_refused_login_stops_the_add_before_anything_is_launched(self) -> None:
        lab, calls, _tunnel = _pair()
        lab.hosts["b"].login_ok = False
        with pytest.raises(HostCommandError, match="host 'b' cannot log in to 'a'"):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, carrier="ssh"))
        assert not any(_is_launch(cmd) for _host, cmd in calls)

    def test_udp_is_refused_before_any_host(self) -> None:
        lab, calls, _tunnel = _pair()
        with pytest.raises(
            ValueError, match=r"carrier 'ssh' does not support protocol 'udp' \(use tcp\)"
        ):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, protocol="udp", carrier="ssh"))
        assert calls == []

    def test_an_idle_timeout_is_refused_before_any_host(self) -> None:
        lab, calls, _tunnel = _pair()
        with pytest.raises(ValueError, match="carrier 'ssh' cannot drop an idle connection"):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, carrier="ssh", idle_timeout=5))
        assert calls == []

    def test_more_ports_than_ssh_takes_are_refused_before_any_host(self) -> None:
        """The cap is the carrier's own: a burst socat takes is too many for ssh."""
        lab, calls, _tunnel = _pair()
        cap = SshCarrier.max_ports
        assert cap < SocatCarrier.max_ports
        with pytest.raises(
            ValueError,
            match=rf"{cap + 1} ports is more than one add takes with carrier 'ssh' \({cap}\)",
        ):
            asyncio.run(add_tunnels(lab, hosts=_AB, ports=range(9000, 9001 + cap), carrier="ssh"))
        assert calls == []

    def test_as_many_ports_as_ssh_takes_are_planned(self) -> None:
        lab, _calls, _tunnel = _pair()
        cap = SshCarrier.max_ports
        with active_context(dry_run=True):
            added = asyncio.run(
                add_tunnels(lab, hosts=_AB, ports=range(9000, 9000 + cap), carrier="ssh")
            )
        assert len(added) == cap

    def test_socat_still_takes_an_idle_timeout(self) -> None:
        lab, calls, _tunnel = _pair()
        with active_context(dry_run=True):
            added = asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, idle_timeout=5))
        assert added.plan is not None
        assert calls == []

    def test_a_dry_run_says_what_it_would_set_up_and_contacts_nothing(self) -> None:
        lab, calls, _tunnel = _pair()
        with active_context(dry_run=True):
            added = asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, carrier="ssh"))
        assert calls == []
        assert added.plan is not None
        would = "\n".join(added.plan.would)
        assert f"first {SshCarrier.preparation}" in added.plan.would
        assert "a fwd/ingress: ssh -N -M -S ~/.ssh/otto-tunnel-10.0.0.1-8080" in would
        assert f"-L 127.0.0.1:{_LO}:127.0.0.1:8080 127.0.0.1" in would
        assert any("ssh, ssh-keygen and/or bash" in line for line in added.plan.unchecked)

    def test_a_socat_dry_run_has_no_set_up_line(self) -> None:
        lab, _calls, _tunnel = _pair()
        with active_context(dry_run=True):
            added = asyncio.run(add_tunnel(lab, hosts=_AB, port=8080))
        assert added.plan is not None
        assert not any(line.startswith("first ") for line in added.plan.would)


def _listening(*ports: int) -> str:
    """An ``ss -Htln`` listing: sshd, and a listener on each of *ports*."""
    return "\n".join(f"LISTEN 0 128 0.0.0.0:{port} 0.0.0.0:*" for port in (22, *ports))


class TestListenersAreAwaited:
    """ssh binds its listener only once it has logged in, so the add waits for it."""

    @pytest.fixture(autouse=True)
    def _fast_poll(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(manage, "_STARTUP_POLL_S", 0.001)

    def _up(self) -> tuple[DoubleLab, list, Tunnel]:
        lab, calls, tunnel = _pair()
        for host in lab.hosts.values():
            host.ps_texts = ["", _ps(tunnel, host.id)]
        return lab, calls, tunnel

    def test_the_add_returns_once_every_process_listens(self) -> None:
        lab, calls, _tunnel = self._up()
        bound = _listening(8080, _LO, _LO + 1)
        # The first reply is the free-port probe's; then a still comes up, and b is there.
        lab.hosts["a"].listening = [_listening(), _listening(), _listening(8080), bound]
        lab.hosts["b"].listening = [_listening(), bound]

        added = asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, carrier="ssh"))

        assert added.created
        probes = [host for host, cmd in calls if cmd == FREE_PORT_PROBE_COMMAND]
        assert probes.count("a") == 4
        assert not lab.hosts["a"].killed

    def test_a_process_that_never_listens_fails_the_add_and_is_rolled_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(SshCarrier, "startup_seconds", 0.05)
        lab, _calls, tunnel = self._up()
        lab.hosts["a"].listening = [_listening(), _listening(_LO + 1)]
        lab.hosts["b"].listening = [_listening(), _listening(8080, _LO)]

        with pytest.raises(HostCommandError) as failed:
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, carrier="ssh"))

        message = str(failed.value)
        assert f"tunnel {tunnel.id} failed post-add verify" in message
        assert "running but not listening after 0.05 s (a: port 8080)" in message
        assert lab.hosts["a"].killed
        assert lab.hosts["b"].killed

    def test_a_hop_that_lists_no_listener_at_all_is_not_waited_for(self) -> None:
        lab, calls, _tunnel = self._up()
        bound = _listening(8080, _LO, _LO + 1)
        lab.hosts["a"].listening = [""]
        lab.hosts["b"].listening = [_listening(), bound]
        asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, carrier="ssh"))
        assert [host for host, cmd in calls if cmd == FREE_PORT_PROBE_COMMAND].count("a") == 2

    def test_a_carrier_that_binds_as_it_starts_is_never_waited_for(self) -> None:
        assert SocatCarrier.startup_seconds == 0
        assert SshCarrier.startup_seconds == 15


class TestCarrierHop:
    def _hop(self, host: _Host) -> CarrierHop:
        resolved = ResolvedHop(hop=TunnelHop("a"), ip=host.ip, host=host)
        return _carrier_hop(resolved, SshCarrier())

    def test_it_carries_the_hop_s_name_and_address_and_runs_on_its_host(self) -> None:
        host = _Host("a", "10.0.0.1", _KEY_A, [])
        hop = self._hop(host)
        assert (hop.name, hop.ip) == ("a", "10.0.0.1")
        assert asyncio.run(hop.run(IDENTITY_COMMAND)) == f"{_KEY_A} x"
        assert host.calls == [("a", IDENTITY_COMMAND)]

    def test_a_command_that_fails_raises_naming_the_hop(self) -> None:
        host = _Host("a", "10.0.0.1", _KEY_A, [], admit_status=Status.Failed)
        with pytest.raises(HostCommandError, match="host 'a' failed preparing for ssh"):
            asyncio.run(self._hop(host).run(admit_command([_line(_KEY_B)])))

    def test_a_command_that_times_out_raises_unreachable_naming_the_hop(self) -> None:
        host = _Host("a", "10.0.0.1", _KEY_A, [], admit_status=Status.Error, admit_timeout=True)
        with pytest.raises(HostUnreachableError, match="host 'a' timed out preparing for ssh"):
            asyncio.run(self._hop(host).run(admit_command([_line(_KEY_B)])))
