"""The ssh carrier: every tunnel process is an OpenSSH master holding one local forward.

Each tagged process is ``ssh -N -M -S <control socket> -L <listen>:<target>
<peer>``: an ingress and a relay log in to the next hop, an egress to its own
host's loopback, so the tunnel keeps otto's 2n process topology and nothing
but ssh crosses the wire between hops. The process is its own connection's
master (``ControlMaster``), with its control socket under ``~/.ssh``; it stays
in the foreground (``ControlPersist=no``), so the pid otto tagged is the pid
that holds the listener, and a ``kill`` ends the forward and removes the
socket.

Hop-to-hop login is set up by :meth:`SshCarrier.prepare`: one key per hop,
admitted on the hops it dials for port forwarding only. The argv builders are
pure, like socat's; ``prepare`` reaches a hop only through the
:class:`~otto.tunnel.carrier.CarrierHop` it is handed.
"""

import re
import shlex
from collections.abc import Sequence
from typing import ClassVar

from typing_extensions import final, override

from ..host.address import validate_address
from ..host.errors import HostCommandError
from .carrier import CarrierHop, TunnelCarrier

LOOPBACK = "127.0.0.1"
"""Where a relay and an egress listen, and the peer an egress logs in to."""

KEY_PATH = "~/.ssh/otto-tunnel"
"""The private key every hop's tunnel processes log in with; ``prepare`` creates it once."""

KNOWN_HOSTS_PATH = "~/.ssh/otto-tunnel.known_hosts"
"""Host keys the tunnel processes have accepted, kept apart from the user's own file."""

KEY_OPTIONS = 'command="true",no-agent-forwarding,no-pty,no-user-rc,no-X11-forwarding'
"""An admitted key may forward ports, and any command it asks for runs ``true`` instead.

Spelled option by option, not as ``restrict,port-forwarding``, so an sshd
older than OpenSSH 7.2 reads the line too."""

_KEY_COMMENT = "otto-tunnel"

CONNECT_TIMEOUT_S = 10
"""Seconds ssh waits for a hop to accept the connection, in a process and in the login check."""

_ALIVE_INTERVAL_S = 15
_ALIVE_COUNT = 3

_PUBLIC_KEY_RE = re.compile(r"^((?:ssh|ecdsa|sk)-[A-Za-z0-9@.-]+) ([A-Za-z0-9+/]+={0,3})(?: .*)?$")
"""One ``authorized_keys``-style public key line: type, base64 blob, optional comment."""


def control_path(listen_ip: str, listen_port: int) -> str:
    """Return the control socket of the process listening on *listen_ip*:*listen_port*.

    Named for the listener, which only one process on a host can hold, so two
    tunnel processes never share a socket. It is short on purpose: a unix
    socket path holds about 100 bytes, and ssh adds 17 of its own while it
    binds.
    """
    # ssh expands %-tokens in a control path; an IPv6 scope ID carries a literal one.
    return f"~/.ssh/otto-tunnel-{_host(listen_ip)}-{listen_port}".replace("%", "%%")


def _host(value: str) -> str:
    """Return *value* if it is an IP address or a hostname, so it can add no ssh option."""
    validate_address(value, allow_hostname=True)
    return value


def _forward_host(value: str) -> str:
    """Return *value* as one address of a ``-L`` spec, an IPv6 literal in brackets."""
    return f"[{_host(value)}]" if ":" in value else _host(value)


def login_options() -> list[str]:
    """Return the options that decide how a hop logs in to its peer.

    Shared by every tunnel process and by the login check, so the check
    proves the login the processes will make. ``BatchMode`` never prompts;
    only otto's key is offered; a hop's host key is accepted the first time
    it is seen and must match after that; a loopback peer (an egress's own
    host) is not checked against the file, since ``127.0.0.1`` is a
    different host on every hop.
    """
    return [
        "-i",
        KEY_PATH,
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f"UserKnownHostsFile={KNOWN_HOSTS_PATH}",
        "-o",
        "NoHostAuthenticationForLocalhost=yes",
        "-o",
        f"ConnectTimeout={CONNECT_TIMEOUT_S}",
    ]


def forward_ssh_args(
    *, listen_ip: str, listen_port: int, target_ip: str, target_port: int, peer: str
) -> list[str]:
    """Build one tunnel process: a master logged in to *peer*, forwarding one port.

    It listens on *listen_ip*:*listen_port* on its own host and connects each
    client, from *peer*, to *target_ip*:*target_port*. ``-N`` runs no remote
    command. ``ExitOnForwardFailure`` ends it when the listener cannot bind,
    so a taken port is a missing process at the post-add verify, never a
    tunnel that is up and deaf. The keepalives end it when the peer stops
    answering, which ``otto tunnel list`` then shows as degraded.
    """
    forward = f"{_forward_host(listen_ip)}:{listen_port}:{_forward_host(target_ip)}:{target_port}"
    return [
        "ssh",
        "-N",
        "-M",
        "-S",
        control_path(listen_ip, listen_port),
        "-o",
        "ControlPersist=no",
        *login_options(),
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        f"ServerAliveInterval={_ALIVE_INTERVAL_S}",
        "-o",
        f"ServerAliveCountMax={_ALIVE_COUNT}",
        "-L",
        forward,
        _host(peer),
    ]


IDENTITY_COMMAND: str = (
    "mkdir -p -m 700 ~/.ssh && "
    f"{{ [ -f {KEY_PATH} ] || ssh-keygen -q -t ed25519 -N '' -C {_KEY_COMMENT} "
    f"-f {KEY_PATH} </dev/null >/dev/null 2>&1; }}; "
    f"cat {KEY_PATH}.pub"
)
"""Create the hop's tunnel key if it has none, and print its public half.

``ssh-keygen`` never overwrites: with its stdin closed, a key another add
made in the meantime is kept, and that is the key printed."""


def authorized_line(public_key: str) -> str:
    """Return the ``authorized_keys`` line admitting *public_key* for forwarding only.

    Raises:
        ValueError: *public_key* is not one public key line.
    """
    match = _PUBLIC_KEY_RE.match(public_key.strip())
    if match is None:
        raise ValueError(f"not an ssh public key: {public_key!r}")
    return f"{KEY_OPTIONS} {match[1]} {match[2]} {_KEY_COMMENT}"


def admit_command(lines: Sequence[str]) -> str:
    """Build the command that adds each of *lines* to ``authorized_keys`` unless it is there.

    A file whose last line has no newline gets one first, so the new line
    never joins it.
    """
    keys = "~/.ssh/authorized_keys"
    quoted = " ".join(shlex.quote(line) for line in lines)
    return (
        f"mkdir -p -m 700 ~/.ssh && touch {keys} && chmod 600 {keys} && "
        f"for k in {quoted}; do "
        f'grep -qxF -- "$k" {keys} || '
        f'{{ [ -z "$(tail -c 1 {keys})" ] || echo >> {keys}; printf \'%s\\n\' "$k" >> {keys}; }}; '
        "done"
    )


FORWARD_PROBE_TARGET = f"{LOOPBACK}:22"
"""The address the login check asks the peer's sshd to connect to, which is the peer's own sshd.

The check needs a forward the peer will be asked for, not one that must
succeed. An sshd that refuses forwarding answers before it tries the address;
one that tries and finds nothing listening there has allowed it."""

_CONNECT_FAILED = "open failed: connect failed"
"""What ssh prints when the peer's sshd allowed a forward and its target did not answer."""


def login_check_command(peer: str) -> str:
    """Build the probe that prints ``ok`` iff this hop can log in to *peer* and forward through it.

    It makes the login a tunnel process makes, and opens one forwarded
    connection over it (``-W``), which is the request every client of the
    tunnel will cause. So a peer whose sshd refuses the key, and one that
    accepts it and refuses to forward (``AllowTcpForwarding no``), both fail
    here, before anything is launched. Otherwise it prints ``no`` and what
    ssh said, and still exits 0, so the answer is read from the output and a
    refusal is never taken for a host that failed to run the probe. ssh's
    stdin is closed: on a typed session it would otherwise read the commands
    that follow, and the forwarded connection ends at once.
    """
    probe = shlex.join(["ssh", *login_options(), "-W", FORWARD_PROBE_TARGET, _host(peer)])
    return (
        f"out=$({probe} </dev/null 2>&1) && echo ok || "
        f'case "$out" in *"{_CONNECT_FAILED}"*) echo ok ;; '
        "*) printf 'no %s\\n' \"$out\" ;; esac"
    )


def _dialled(index: int, hops: Sequence[CarrierHop]) -> list[int]:
    """Return the chain positions hop *index*'s processes log in to.

    Its neighbours (the next hop for the forward chain, the previous one for
    the reverse chain), and itself when it is an endpoint: an egress logs in
    to its own host.
    """
    last = len(hops) - 1
    peers = [i for i in (index - 1, index + 1) if 0 <= i <= last]
    if index in (0, last):
        peers.append(index)
    return peers


@final
class SshCarrier(TunnelCarrier):
    """OpenSSH local port forwarding, one master connection per tunnel process."""

    supported_protocols: ClassVar[frozenset[str]] = frozenset({"tcp"})
    requirements_command: ClassVar[str] = (
        "command -v ssh >/dev/null 2>&1 && command -v ssh-keygen >/dev/null 2>&1 "
        "&& command -v bash >/dev/null 2>&1 && echo ok || echo no"
    )
    tools_description: ClassVar[str] = "ssh, ssh-keygen and/or bash"
    supports_idle_timeout: ClassVar[bool] = False
    startup_seconds: ClassVar[float] = CONNECT_TIMEOUT_S + 5
    max_ports: ClassVar[int] = 32
    """Each port is two ssh clients on every hop, and the sshd sessions answering them.

    That is six processes and up to about 7 MB of memory per port on each hop,
    measured on the lab's 1 GB hosts, where 32 ports took about a quarter of
    the free memory and 64 took half."""
    preparation: ClassVar[str] = (
        f"create an ssh key on each hop that has none ({KEY_PATH}), add it to "
        "~/.ssh/authorized_keys on the hops that hop logs in to (its neighbours, and "
        "itself for an endpoint), allowed port forwarding only, and confirm each of "
        "those logins works without a password and may forward a port"
    )

    @override
    async def prepare(self, *, hops: Sequence[CarrierHop]) -> None:
        """Give every hop a key, admit it where the hop logs in, and prove each login.

        Three rounds, each on every hop at once: read (or create) the key,
        admit the keys of the hops that dial this one, then make every login
        a tunnel process will make and forward one connection over it.
        Nothing is launched unless all of them work.

        Raises:
            otto.host.errors.HostCommandError: a hop printed no usable key,
                or cannot log in to a hop it dials and forward through it; the
                message names both hops and carries what ssh said.
        """
        # Function-scope, like manage's: the check package is not needed to build argv.
        from ..check.hosts import on_every_host

        names = [hop.name for hop in hops]
        printed = await on_every_host((_send(hop, IDENTITY_COMMAND) for hop in hops), lanes=names)
        lines = [_admitted_line(hop, output) for hop, output in zip(hops, printed, strict=True)]
        admitted: list[list[str]] = [[] for _ in hops]
        for index in range(len(hops)):
            for peer in _dialled(index, hops):
                admitted[peer].append(lines[index])
        await on_every_host(
            (_send(hop, admit_command(keys)) for hop, keys in zip(hops, admitted, strict=True)),
            lanes=names,
        )

        async def check(index: int) -> None:
            hop = hops[index]
            for peer in _dialled(index, hops):
                address = LOOPBACK if peer == index else hops[peer].ip
                output = await _send(hop, login_check_command(address))
                answer = output.strip().splitlines()[-1:] or [""]
                if answer != ["ok"]:
                    said = output.strip().removeprefix("no ").strip() or "nothing"
                    raise HostCommandError(
                        f"host {hop.name!r} cannot log in to {hops[peer].name!r} ({address}) "
                        f"over ssh with {KEY_PATH} and forward a port through it, which the "
                        f"ssh carrier needs: {said}"
                    )

        await on_every_host((check(index) for index in range(len(hops))), lanes=names)

    @override
    def ingress_args(
        self,
        protocol: str,
        *,
        service_port: int,
        bind_ip: str,
        next_ip: str,
        carrier_port: int,
        idle_timeout: int | None = None,
    ) -> list[str]:
        """Listen on the service port; the next hop's sshd hands on to its loopback carrier port."""
        _refuse_unsupported(protocol, idle_timeout)
        return forward_ssh_args(
            listen_ip=bind_ip,
            listen_port=service_port,
            target_ip=LOOPBACK,
            target_port=carrier_port,
            peer=next_ip,
        )

    @override
    def relay_args(
        self, protocol: str, *, carrier_port: int, next_ip: str, idle_timeout: int | None = None
    ) -> list[str]:
        """Listen on this hop's loopback carrier port; hand on to the next hop's."""
        _refuse_unsupported(protocol, idle_timeout)
        return forward_ssh_args(
            listen_ip=LOOPBACK,
            listen_port=carrier_port,
            target_ip=LOOPBACK,
            target_port=carrier_port,
            peer=next_ip,
        )

    @override
    def egress_args(
        self,
        protocol: str,
        *,
        service_port: int,
        deliver_ip: str,
        carrier_port: int,
        idle_timeout: int | None = None,
    ) -> list[str]:
        """Listen on this hop's loopback carrier port; its own sshd delivers to the service."""
        _refuse_unsupported(protocol, idle_timeout)
        return forward_ssh_args(
            listen_ip=LOOPBACK,
            listen_port=carrier_port,
            target_ip=deliver_ip,
            target_port=service_port,
            peer=LOOPBACK,
        )


def _admitted_line(hop: CarrierHop, printed: str) -> str:
    """Return the line admitting the key *hop* printed, or raise naming the hop."""
    try:
        return authorized_line((printed.strip().splitlines() or [""])[-1])
    except ValueError:
        raise HostCommandError(
            f"host {hop.name!r} has no usable ssh key for tunnels at {KEY_PATH}.pub "
            f"(ssh-keygen said: {printed.strip()!r})"
        ) from None


def _refuse_unsupported(protocol: str, idle_timeout: int | None) -> None:
    """Refuse what ``add_tunnels`` refuses first, for a caller that builds argv directly."""
    if protocol not in SshCarrier.supported_protocols:
        raise ValueError(f"the ssh carrier forwards tcp only (got {protocol!r})")
    if idle_timeout is not None:
        raise ValueError("the ssh carrier cannot drop an idle connection (idle_timeout)")


async def _send(hop: CarrierHop, command: str) -> str:
    """Run *command* on *hop*: the one place this module reaches a host."""
    return await hop.run(command)
