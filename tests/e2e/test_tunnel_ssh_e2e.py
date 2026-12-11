"""Live-bed e2e tests for the ``ssh`` tunnel carrier (``otto tunnel add --carrier ssh``).

Drives the real ``otto.tunnel`` library API and the ``otto tunnel`` CLI
against the three-VM unix bed (test1/test2/test3), with the same host
construction, fail-loud-on-host-down rule and module hygiene bracket as
``tests/e2e/test_tunnel_e2e.py`` (see its docstring for the topology and why
these library-built hosts resolve to their management ips).

What the ssh carrier adds to the bed, and so what this module checks beyond
the socat one:

- every tagged process is an OpenSSH master (``ssh -N -M -S <socket> … -L …``)
  holding one local forward, with its control socket under ``~/.ssh``
  (``otto.tunnel.ssh.control_path``), named for the listener it holds;
- one add of several ports (``add_tunnels``) is one set of masters per port,
  and a port whose listener cannot bind takes the whole burst down with it;
- ``remove_tunnel`` kills by pid, and the dying ssh deletes its own socket,
  so after a remove no ``~/.ssh/otto-tunnel-<ip>-<port>`` is left on any hop.

The hop-to-hop login ``SshCarrier.prepare`` sets up (``~/.ssh/otto-tunnel``,
its ``.pub``, ``otto-tunnel.known_hosts`` and the ``authorized_keys`` lines)
stays after a remove by design, and nothing here counts it as a leftover.

Guaranteed teardown
--------------------
Each test tracks every tunnel id it creates in ``reap_tunnels``. The module
bracket (``_final_leftover_sweep``) proves the bed free of tagged tunnel
processes and of control sockets going in, and FAILS (never skips) if either
is there coming out.

Service ports come from the 15400-15499 block in
``tests/_fixtures/tunnel_bed.py``'s ``PORT_BLOCKS``.
"""

import asyncio
import contextlib
import re
import shlex
import uuid
from collections.abc import Iterable
from pathlib import Path

import pytest
import pytest_asyncio

from otto.check import Verdict
from otto.host.errors import HostCommandError
from otto.host.host import Host, exec_own
from otto.labs.loader import Lab
from otto.logger.mode import LogMode
from otto.tunnel import add_tunnel, add_tunnels, discover_tunnels, remove_tunnel
from otto.tunnel.check import check_tunnel
from otto.tunnel.discovery import DISCOVERY_PS_COMMAND, parse_process_discovery
from otto.tunnel.manage import AddedTunnel
from otto.tunnel.ssh import LOOPBACK, control_path
from tests._fixtures.labdata import host_data
from tests._fixtures.tunnel_bed import (
    UNIX,
    assert_bed_clean_before_module,
    assert_no_leftover_tunnel_processes,
    assert_reachable,
    build_bed_host,
    cli_project_root,
    kill_tagged,
    resolved_ip,
    spawn_tcp_echo,
    tcp_round_trip,
    wait_for_tcp_bound,
)
from tests.e2e._otto_subprocess import run_otto

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hops,
    pytest.mark.xdist_group("link_tunnels_e2e"),
]

_PORT_MULTIHOP = 15400
_PORT_CHECK = 15401
_PORT_DIRECT_A = 15402
_PORT_DIRECT_B = 15403
_PORT_REFUSED = 15404
_PORT_CLI_CYCLE = 15405
_PORTS_BURST = (15410, 15411, 15412)
_PORTS_ROLLBACK = (15420, 15421, 15422)

_MODULE_ID = "tests/e2e/test_tunnel_ssh_e2e.py"

_PATH = [("test1", None), ("test2", None), ("test3", None)]
_DIRECT = [("test1", None), ("test2", None)]

_ECHO_LIFETIME_S = 120.0
"""Idle budget of a test's TCP echo: it outlives the test, and a crashed test cannot leave it."""

_SOCKET_SCAN = "ls ~/.ssh/ 2>/dev/null | \\grep -E '^otto-tunnel-.+-[0-9]+$' || true"
"""List a host's tunnel control sockets, by name.

The pattern is ``control_path``'s shape (``otto-tunnel-<listen ip>-<listen
port>``), which the files ``prepare`` keeps (``otto-tunnel``,
``otto-tunnel.pub``, ``otto-tunnel.known_hosts``) do not have."""

_MASTER_FLAGS_RE = re.compile(r" -N -M -S (\S+) ")
"""The start of every ssh carrier process's argv, capturing its control socket."""

_MASTER_PID_RE = re.compile(r"Master running \(pid=(\d+)\)")
"""What ``ssh -O check`` prints for a live master."""


# ---------------------------------------------------------------------------
# Lab and bed hygiene
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def tunnel_lab():
    """Real ``Lab`` over the 3-VM unix bed (test1/test2/test3)."""
    for ne in UNIX:
        await assert_reachable(ne, host_data(ne)["ip"])

    lab = Lab(name="tunnel_ssh_e2e")
    for ne in UNIX:
        lab.add_host(build_bed_host(ne))
    yield lab
    await asyncio.gather(*(h.close() for h in lab.hosts.values()), return_exceptions=True)


@pytest_asyncio.fixture
async def reap_tunnels(tunnel_lab):
    """Guaranteed teardown: reap every tunnel this test created, even on failure."""
    created: list[str] = []
    yield created
    for tunnel_id in created:
        with contextlib.suppress(Exception):
            await remove_tunnel(tunnel_lab, tunnel_id=tunnel_id)


async def _control_sockets(hosts: Iterable[Host]) -> list[tuple[str, str]]:
    """Every tunnel control socket under ``~/.ssh`` on *hosts*, as ``(host, name)``."""
    found: list[tuple[str, str]] = []
    for host in hosts:
        result = await exec_own(host, _SOCKET_SCAN, timeout=15, log=LogMode.QUIET)
        assert result.is_ok, f"control socket scan failed on {host.id}: {result.output!r}"
        found.extend((host.id, name) for name in result.output.split())
    return found


async def _bed_control_sockets() -> list[tuple[str, str]]:
    """:func:`_control_sockets` over all three peers, on hosts of its own.

    For the callers with no lab open: the module bracket and the CLI cycle.
    """
    hosts = [build_bed_host(ne) for ne in UNIX]
    try:
        return await _control_sockets(hosts)
    finally:
        await asyncio.gather(*(h.close() for h in hosts), return_exceptions=True)


def _socket_report(found: list[tuple[str, str]], claim: str) -> str:
    rows = [f"  {host} ~/.ssh/{name}" for host, name in found]
    return "\n".join([claim, *rows])


@pytest.fixture(scope="module", autouse=True)
def _final_leftover_sweep():
    """Bed hygiene bracketing the module: no tunnel process and no control socket, in and out.

    The same bracket as ``tests/e2e/test_tunnel_e2e.py``'s, plus the ssh
    carrier's sockets: clean on the way in is what makes a leftover on the
    way out this module's. A socket left by a killed earlier run would also
    make this module's own masters fail to bind theirs.
    """
    asyncio.run(assert_bed_clean_before_module(_MODULE_ID))
    found = asyncio.run(_bed_control_sockets())
    assert not found, _socket_report(
        found,
        f"ssh carrier control sockets were ALREADY on the bed BEFORE {_MODULE_ID} ran -- "
        "not this module's leak; no tunnel process holds them, so remove each (rm) and re-run:",
    )
    yield
    asyncio.run(assert_no_leftover_tunnel_processes(_MODULE_ID))
    found = asyncio.run(_bed_control_sockets())
    assert not found, _socket_report(found, f"{_MODULE_ID} LEAKED ssh carrier control sockets:")


async def _assert_nothing_left(lab: Lab) -> None:
    """No tagged tunnel process and no control socket is on any hop."""
    for host in lab.hosts.values():
        result = await exec_own(host, DISCOVERY_PS_COMMAND, timeout=15, log=LogMode.QUIET)
        assert result.is_ok, f"tunnel scan failed on {host.id}: {result.output!r}"
        left = parse_process_discovery(result.output)
        assert not left, f"tunnel processes are left on {host.id}: " + ", ".join(
            f"pid {o.pid} {o.parsed.tunnel.id}" for o in left
        )
    sockets = await _control_sockets(lab.hosts.values())
    assert not sockets, _socket_report(sockets, "ssh carrier control sockets are left:")


# ---------------------------------------------------------------------------
# What a live ssh-carrier tunnel looks like on its hops
# ---------------------------------------------------------------------------


def _expected_sockets(added: AddedTunnel, names: list[str]) -> dict[str, set[str]]:
    """Each hop's control sockets for *added* over *names*, by the listener each process holds.

    First hop: the fwd ingress on its tunnel ip and service port, the rev
    egress on its loopback rev carrier port. Last hop: the mirror image. A
    hop in between: one relay per direction, on its loopback carrier ports.
    """
    fwd, rev = added.carrier_fwd, added.carrier_rev
    assert fwd is not None, "a real add reports its fwd carrier port"
    assert rev is not None, "a real add reports its rev carrier port"
    port = added.tunnel.service_port
    first, last = names[0], names[-1]
    expected = {name: {control_path(LOOPBACK, fwd), control_path(LOOPBACK, rev)} for name in names}
    expected[first] = {control_path(resolved_ip(first), port), control_path(LOOPBACK, rev)}
    expected[last] = {control_path(resolved_ip(last), port), control_path(LOOPBACK, fwd)}
    return expected


async def _assert_ssh_masters(lab: Lab, added: AddedTunnel, names: list[str]) -> None:
    """On every hop, *added*'s two tagged processes are ssh masters holding their sockets.

    Three things per hop: the tagged processes' argv is the ssh carrier's,
    naming exactly the control sockets this hop's listeners give; each of
    those is a socket on disk; and the master answering on each is one of the
    tagged pids, so a kill of the tagged pid is a kill of the forward.
    """
    tunnel_id = added.tunnel.id
    for name, sockets in _expected_sockets(added, names).items():
        host = lab.hosts[name]
        scan = await exec_own(host, DISCOVERY_PS_COMMAND, timeout=15, log=LogMode.QUIET)
        assert scan.is_ok, f"tunnel scan failed on {name}: {scan.output!r}"
        pids = {
            o.pid for o in parse_process_discovery(scan.output) if o.parsed.tunnel.id == tunnel_id
        }
        assert len(pids) == 2, f"expected 2 tagged processes of {tunnel_id} on {name}, got {pids}"
        # The scan's own grep is in its listing too, but carries no tunnel id.
        lines = [line for line in scan.output.splitlines() if tunnel_id in line]
        assert len(lines) == 2, f"expected 2 ps lines for {tunnel_id} on {name}: {lines!r}"
        named: set[str] = set()
        for line in lines:
            match = _MASTER_FLAGS_RE.search(line)
            assert match, f"{name}: a tagged process is not an ssh carrier master: {line!r}"
            named.add(Path(match[1]).name)
        assert named == {Path(s).name for s in sockets}, (
            f"{name}: the tagged processes name control sockets {sorted(named)}, "
            f"expected {sorted(sockets)}"
        )
        for sock in sorted(sockets):
            # Unquoted on purpose: the host's shell expands the leading ``~``.
            is_socket = await exec_own(host, f"test -S {sock}", timeout=15, log=LogMode.QUIET)
            assert is_socket.is_ok, f"{name}: {sock} is not a socket: {is_socket.output!r}"
            check = await exec_own(
                host, f"ssh -S {sock} -O check x 2>&1", timeout=15, log=LogMode.QUIET
            )
            assert check.is_ok, f"{name}: no master answers on {sock}: {check.output!r}"
            master = _MASTER_PID_RE.search(check.output)
            assert master, f"{name}: unexpected -O check answer on {sock}: {check.output!r}"
            assert int(master[1]) in pids, (
                f"{name}: the master on {sock} is pid {master[1]}, not one of the tagged {pids}"
            )


async def _assert_listed_ok(lab: Lab, added: AddedTunnel, *, processes: int) -> None:
    """``discover_tunnels`` shows *added* healthy, whole, and built by the ssh carrier."""
    discovery = await discover_tunnels(lab)
    found = next((d for d in discovery.tunnels if d.tunnel.id == added.tunnel.id), None)
    assert found is not None, f"tunnel {added.tunnel.id!r} not in discover_tunnels"
    assert found.status == "ok", f"expected status 'ok', got {found.status!r}"
    assert len(found.present) == processes, (
        f"expected {processes} processes, got {len(found.present)}"
    )
    assert found.tunnel.setup is not None, "the tunnel's processes do not record its setup"
    assert found.tunnel.setup.carrier == "ssh", found.tunnel.setup


def _assert_echoed(ne: str, port: int, label: str) -> None:
    """A client on this machine, connecting to *ne*'s tunnel ip, gets its payload back."""
    payload = f"otto-tunnel-ssh-e2e-{label}-{uuid.uuid4().hex}".encode()
    received = tcp_round_trip(resolved_ip(ne), port, payload)
    assert received == payload, (
        f"{label}: sent {payload!r} to {ne}:{port}, the tunnel returned {received!r}"
    )


# ---------------------------------------------------------------------------
# Test 1: three hops, both directions, and what is on the hops meanwhile
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ssh_multihop_carries_tcp_both_ways_and_removes_clean(
    tunnel_lab, reap_tunnels
) -> None:
    """test1 -> test2 -> test3 over ssh: TCP echoes both ways, 6 ssh masters, clean remove."""
    names = [name for name, _iface in _PATH]
    test1, test3 = tunnel_lab.hosts["test1"], tunnel_lab.hosts["test3"]
    port = _PORT_MULTIHOP
    tag = f"otto-tunnel-ssh-e2e-echo-{uuid.uuid4().hex[:8]}"
    try:
        added = await add_tunnel(tunnel_lab, hosts=_PATH, port=port, protocol="tcp", carrier="ssh")
        reap_tunnels.append(added.tunnel.id)

        # FWD: a client at test1's ip reaches the echo on test3's loopback.
        await spawn_tcp_echo(test3, port, tag=tag, lifetime=_ECHO_LIFETIME_S)
        _assert_echoed("test1", port, "fwd")
        # REV: a client at test3's ip reaches the echo on test1's loopback.
        await spawn_tcp_echo(test1, port, tag=tag, lifetime=_ECHO_LIFETIME_S)
        _assert_echoed("test3", port, "rev")

        await _assert_listed_ok(tunnel_lab, added, processes=6)
        await _assert_ssh_masters(tunnel_lab, added, names)

        report = await remove_tunnel(tunnel_lab, tunnel_id=added.tunnel.id)
        assert added.tunnel.id in report.removed_ids
        assert report.survivors == [], f"survivors after remove: {report.survivors!r}"
        reap_tunnels.remove(added.tunnel.id)

        post = await discover_tunnels(tunnel_lab)
        assert not any(d.tunnel.id == added.tunnel.id for d in post.tunnels), (
            f"{added.tunnel.id!r} still discoverable after remove_tunnel"
        )
        await _assert_nothing_left(tunnel_lab)
    finally:
        await kill_tagged(test3, tag)
        await kill_tagged(test1, tag)


# ---------------------------------------------------------------------------
# Test 2: `otto tunnel check --carrier ssh`
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ssh_tunnel_check_passes_over_three_hops(tunnel_lab) -> None:
    """The check's throwaway ssh tunnel passes every TCP row, and leaves nothing behind."""
    report = await check_tunnel(
        lab=tunnel_lab, hosts=_PATH, port=_PORT_CHECK, protocol="tcp", carrier="ssh"
    )

    assert report.refusal is None, report.refusal
    assert [c.protocol for c in report.columns] == ["tcp"]
    bad = [
        (c.protocol, r.feature, r.verdict.value, r.detail)
        for c in report.columns
        for r in c.results
        if r.verdict is not Verdict.PASS
    ]
    assert not bad, bad
    assert not report.failed()
    assert report.proven == "hop chain: payload-verified (tcp)"
    await _assert_nothing_left(tunnel_lab)


# ---------------------------------------------------------------------------
# Test 3: a second add along the same path while the first is up
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_second_ssh_add_on_the_same_path_shares_nothing(tunnel_lab, reap_tunnels) -> None:
    """Two ssh tunnels test1 <-> test2, added one after the other, each stand alone.

    The second add runs ``prepare`` again on hops the first already set up,
    and its masters bind sockets beside the first's. Both carry payload; the
    second still does once the first is removed.
    """
    names = [name for name, _iface in _DIRECT]
    test2 = tunnel_lab.hosts["test2"]
    tag = f"otto-tunnel-ssh-e2e-echo-{uuid.uuid4().hex[:8]}"
    try:
        first = await add_tunnel(
            tunnel_lab, hosts=_DIRECT, port=_PORT_DIRECT_A, protocol="tcp", carrier="ssh"
        )
        reap_tunnels.append(first.tunnel.id)
        second = await add_tunnel(
            tunnel_lab, hosts=_DIRECT, port=_PORT_DIRECT_B, protocol="tcp", carrier="ssh"
        )
        reap_tunnels.append(second.tunnel.id)

        assert first.tunnel.id != second.tunnel.id
        assert {first.carrier_fwd, first.carrier_rev}.isdisjoint(
            {second.carrier_fwd, second.carrier_rev}
        )
        for name in names:
            shared = _expected_sockets(first, names)[name] & _expected_sockets(second, names)[name]
            assert not shared, f"both tunnels would use {sorted(shared)} on {name}"

        for added in (first, second):
            port = added.tunnel.service_port
            await spawn_tcp_echo(test2, port, tag=tag, lifetime=_ECHO_LIFETIME_S)
            _assert_echoed("test1", port, f"port-{port}")
            await _assert_listed_ok(tunnel_lab, added, processes=4)
            await _assert_ssh_masters(tunnel_lab, added, names)

        report = await remove_tunnel(tunnel_lab, tunnel_id=first.tunnel.id)
        assert report.survivors == [], f"survivors after remove: {report.survivors!r}"
        reap_tunnels.remove(first.tunnel.id)

        # Removing the first took none of the second's processes or sockets.
        _assert_echoed("test1", _PORT_DIRECT_B, "second-after-first-removed")
        await _assert_listed_ok(tunnel_lab, second, processes=4)
        await _assert_ssh_masters(tunnel_lab, second, names)

        report = await remove_tunnel(tunnel_lab, tunnel_id=second.tunnel.id)
        assert report.survivors == [], f"survivors after remove: {report.survivors!r}"
        reap_tunnels.remove(second.tunnel.id)

        post = await discover_tunnels(tunnel_lab)
        assert post.tunnels == [], [d.tunnel.id for d in post.tunnels]
        await _assert_nothing_left(tunnel_lab)
    finally:
        await kill_tagged(test2, tag)


# ---------------------------------------------------------------------------
# Test 3b: several ports in ONE add, and the burst's all-or-nothing rollback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_ssh_add_of_three_ports_carries_each_and_removes_clean(
    tunnel_lab, reap_tunnels
) -> None:
    """One ``add_tunnels`` of three ports over three hops: each port is a whole ssh tunnel.

    Every port carries a payload of its own to an echo of its own, shows as
    6 ssh masters on sockets no other port's tunnel names, and after the
    removes no process and no control socket is left on any hop.
    """
    names = [name for name, _iface in _PATH]
    test3 = tunnel_lab.hosts["test3"]
    tag = f"otto-tunnel-ssh-e2e-echo-{uuid.uuid4().hex[:8]}"
    try:
        added = await add_tunnels(
            tunnel_lab, hosts=_PATH, ports=_PORTS_BURST, protocol="tcp", carrier="ssh"
        )
        reap_tunnels.extend(a.tunnel.id for a in added)

        assert [a.tunnel.service_port for a in added] == list(_PORTS_BURST)
        assert all(a.created for a in added)
        assert len({a.tunnel.id for a in added}) == len(_PORTS_BURST)
        carrier_ports = [p for a in added for p in (a.carrier_fwd, a.carrier_rev)]
        assert len(set(carrier_ports)) == 2 * len(_PORTS_BURST), carrier_ports

        for one in added:
            port = one.tunnel.service_port
            await spawn_tcp_echo(test3, port, tag=tag, lifetime=_ECHO_LIFETIME_S)
            _assert_echoed("test1", port, f"burst-port-{port}")
        for one in added:
            await _assert_listed_ok(tunnel_lab, one, processes=6)
            await _assert_ssh_masters(tunnel_lab, one, names)

        for one in added:
            report = await remove_tunnel(tunnel_lab, tunnel_id=one.tunnel.id)
            assert one.tunnel.id in report.removed_ids
            assert report.survivors == [], f"survivors after remove: {report.survivors!r}"
            reap_tunnels.remove(one.tunnel.id)

        post = await discover_tunnels(tunnel_lab)
        assert post.tunnels == [], [d.tunnel.id for d in post.tunnels]
        await _assert_nothing_left(tunnel_lab)
    finally:
        await kill_tagged(test3, tag)


def _port_holder_script(port: int, lifetime: float) -> str:
    """A listener on EVERY address of the host at *port*, which answers nothing.

    The wildcard bind is what makes an ssh ingress's bind of the same port on
    the host's tunnel address fail. It exits on its own after *lifetime*.
    """
    return (
        "import socket, time\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        f"s.bind(('0.0.0.0', {port}))\n"
        "s.listen(1)\n"
        f"time.sleep({lifetime})\n"
    )


@pytest.mark.asyncio
async def test_a_port_that_cannot_bind_rolls_back_the_whole_ssh_burst(tunnel_lab) -> None:
    """Another program holds the third port on test1: the add fails, and nothing is left.

    The first two ports' tunnels launch whole and the third's test1 ingress
    exits at its bind (``ExitOnForwardFailure``). The verify names that
    process, and the rollback removes all three tunnels, sockets included.
    """
    test1 = tunnel_lab.hosts["test1"]
    held = _PORTS_ROLLBACK[-1]
    tag = f"otto-tunnel-ssh-e2e-holder-{uuid.uuid4().hex[:8]}"
    script = _port_holder_script(held, _ECHO_LIFETIME_S)
    try:
        await test1.exec(
            f"setsid python3 -c {shlex.quote(script)} {shlex.quote(tag)} "
            "</dev/null >/dev/null 2>&1 &",
            timeout=15,
            log=LogMode.QUIET,
        )
        await wait_for_tcp_bound(test1, "0.0.0.0", held)

        with pytest.raises(HostCommandError, match="failed post-add verify") as raised:
            await add_tunnels(
                tunnel_lab, hosts=_PATH, ports=_PORTS_ROLLBACK, protocol="tcp", carrier="ssh"
            )
        message = str(raised.value)
        assert f"-{held}'" in message, f"the failure does not name port {held}'s tunnel: {message}"
        assert "test1/fwd/ingress" in message, message

        discovery = await discover_tunnels(tunnel_lab)
        assert discovery.tunnels == [], [d.tunnel.id for d in discovery.tunnels]
        await _assert_nothing_left(tunnel_lab)
    finally:
        await kill_tagged(test1, tag)


# ---------------------------------------------------------------------------
# Test 4: what the ssh carrier refuses, it refuses before launching anything
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "message"),
    [
        pytest.param(
            {"protocol": "udp"},
            "carrier 'ssh' does not support protocol 'udp' (use tcp)",
            id="udp",
        ),
        pytest.param(
            {"protocol": "tcp", "idle_timeout": 5},
            "cannot drop an idle connection",
            id="idle-timeout",
        ),
    ],
)
async def test_ssh_carrier_refusal_launches_nothing(tunnel_lab, options, message) -> None:
    """A UDP tunnel and an idle timeout are refused, and the bed shows no tunnel after."""
    with pytest.raises(ValueError, match=re.escape(message)):
        await add_tunnel(tunnel_lab, hosts=_PATH, port=_PORT_REFUSED, carrier="ssh", **options)

    discovery = await discover_tunnels(tunnel_lab)
    assert discovery.tunnels == [], [d.tunnel.id for d in discovery.tunnels]
    await _assert_nothing_left(tunnel_lab)


# ---------------------------------------------------------------------------
# Test 5: the CLI cycle, `--carrier ssh`
# ---------------------------------------------------------------------------


@pytest.mark.timeout(900)
def test_cli_cycle_add_list_remove_list_with_the_ssh_carrier(tmp_path: Path) -> None:
    """add → list → remove → list through the real ``otto`` CLI, with ``--carrier ssh``.

    The CLI loads the lab data verbatim, so unlike the library tests above
    this tunnel's hops log in to each other over the declared data plane
    (``192.168.1.x`` on ``eth2``).
    """
    for ne in ("test1", "test2"):
        asyncio.run(assert_reachable(ne, host_data(ne)["ip"]))
    project_root = cli_project_root(tmp_path)

    def run(*args: str):
        return run_otto(["tunnel", *args], roots=project_root, lab="unix", timeout=180)

    cleanup_id = ""
    try:
        add = run(
            "add",
            "--hosts",
            "test1@eth2,test2",
            "--port",
            str(_PORT_CLI_CYCLE),
            "--protocol",
            "tcp",
            "--carrier",
            "ssh",
        )
        assert add.returncode == 0, f"add failed:\n{add.stdout}\n{add.stderr}"
        match = re.search(r"added (tun-[0-9a-f]{12}-\d+)", add.stdout)
        assert match, f"no tunnel id in add output:\n{add.stdout}"
        tid = cleanup_id = match.group(1)

        listed = run("list")
        assert listed.returncode == 0, f"list failed:\n{listed.stdout}\n{listed.stderr}"
        assert tid in listed.stdout, f"{tid!r} missing from list:\n{listed.stdout}"
        row = next(line for line in listed.stdout.splitlines() if tid in line)
        assert row.rstrip().endswith(" ok"), f"expected status 'ok' in row: {row!r}"
        sockets = asyncio.run(_bed_control_sockets())
        assert sorted(host for host, _name in sockets) == ["test1", "test1", "test2", "test2"], (
            _socket_report(sockets, "expected two control sockets on each of test1 and test2:")
        )

        removed = run("remove", tid)
        assert removed.returncode == 0, f"remove failed:\n{removed.stdout}\n{removed.stderr}"
        assert tid in removed.stdout, f"remove did not name {tid!r}:\n{removed.stdout}"
        cleanup_id = ""  # removed cleanly; disarm the safety net

        relisted = run("list")
        assert relisted.returncode == 0, f"re-list failed:\n{relisted.stdout}\n{relisted.stderr}"
        assert tid not in relisted.stdout, f"{tid!r} survived remove:\n{relisted.stdout}"
        sockets = asyncio.run(_bed_control_sockets())
        assert not sockets, _socket_report(sockets, "control sockets survived the CLI remove:")
    finally:
        if cleanup_id:
            with contextlib.suppress(Exception):
                run("remove", cleanup_id)
