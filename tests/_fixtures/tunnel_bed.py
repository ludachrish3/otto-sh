"""Shared live-bed helpers for tunnel e2e + stability suites.

Extracted verbatim from tests/e2e/test_tunnel_e2e.py (2026-07-16) so the
single-pass e2e module and tests/e2e/tunnel_stability/ share ONE source of
truth for bed hygiene. See that module's docstring for the unix topology
and the management-ip resolution story.

The CLI-cycle harness (``cli_project_root``, ``run_tunnel_cli``) was added
2026-07-17 so stability tests can drive the real ``otto tunnel`` CLI against
the same unix bed, not just the library API.
"""

import asyncio
import contextlib
import json
import shlex
import socket
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from otto.host.host import exec_own
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.tunnel.discovery import DISCOVERY_PS_COMMAND, parse_process_discovery
from otto.utils import wait_for_async
from tests._fixtures.bed_hygiene import argv_pattern, check_probe_result
from tests._fixtures.labdata import flat_hosts, host_data, lab_json_v2, make_host
from tests._fixtures.project_scaffold import make_project
from tests.e2e._otto_subprocess import PROJECT1, run_otto

UNIX = ("test1", "test2", "test3")

SSH_PORT = 22
REACHABLE_TIMEOUT = 10
LISTEN_TIMEOUT = 20.0
POLL_INTERVAL = 1.0
BIND_CONFIRM_TIMEOUT = 5.0


def build_bed_host(ne: str, **overrides) -> UnixHost:
    """Build a real ``UnixHost`` from the unix lab data (mgmt-ip resolution)."""
    kwargs = {"term": "ssh", "transfer": "scp", "log": LogMode.QUIET}
    kwargs.update(overrides)
    return make_host(ne, **kwargs)


def resolved_ip(ne: str) -> str:
    """The ip ``otto.tunnel.manage.resolve_endpoint`` picks for these test-built hosts.

    These ``UnixHost`` objects never carry a populated ``interfaces`` dict (see
    the module docstring), so ``resolve_endpoint`` always falls back to the host's
    own management ip -- regardless of what ``lab.json`` declares.
    """
    return host_data(ne)["ip"]


async def assert_reachable(element: str, ip: str) -> None:
    """Fail LOUD (host-named) on a down VM -- never skip (dev-VM rule)."""
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(ip, SSH_PORT), timeout=REACHABLE_TIMEOUT
        )
    except (OSError, asyncio.TimeoutError) as exc:
        raise RuntimeError(
            f"{element} ({ip}) unreachable on :{SSH_PORT} -- bed down? "
            f"(otto tunnel e2e must fail loud on host-down, never skip): {exc!r}"
        ) from exc
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()


# Service-port blocks, one per suite that builds tunnels on this bed. Kept in
# step with tests/e2e/tunnel_stability/_harness.py, whose own comment pins
# "the 15100-15199 block, disjoint from test_tunnel_e2e's". The guard uses
# this only to NAME a likely owner in its report -- never to decide pass/fail.
PORT_BLOCKS: tuple[tuple[int, int, str], ...] = (
    (15000, 15099, "tests/e2e/test_tunnel_e2e.py"),
    (15100, 15199, "tests/e2e/tunnel_stability/ (make stability-tunnel)"),
    (15200, 15299, "tests/e2e/chaos/ (make chaos)"),
    (15300, 15399, "tests/e2e/test_tunnel_check_e2e.py"),
    (15400, 15499, "tests/e2e/test_tunnel_ssh_e2e.py"),
)


def owning_suite(service_port: int) -> str | None:
    """Which suite reserves *service_port*'s block, or ``None`` if unreserved."""
    for low, high, owner in PORT_BLOCKS:
        if low <= service_port <= high:
            return owner
    return None


def _format_age(seconds: float | None) -> str:
    """``7h11m`` / ``3m02s`` / ``?`` -- age is the tell that a process is stale."""
    if seconds is None:
        return "?"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def _reap_recipe(tunnel_ids: list[str]) -> str:
    """A copy-pasteable reaper. The CLI needs ``--lab`` and the checkout ships no
    lab.json, so the Python path over this module's own bed helpers is the one
    that actually runs."""
    ids = ", ".join(repr(t) for t in tunnel_ids)
    return (
        '    uv run python -c "import asyncio; from otto.labs.loader import Lab; '
        "from otto.tunnel import remove_tunnel; "
        "from tests._fixtures.tunnel_bed import UNIX, build_bed_host; "
        "lab=Lab(name='reap'); [lab.add_host(build_bed_host(n)) for n in UNIX]; "
        f'[print(asyncio.run(remove_tunnel(lab, t))) for t in [{ids}]]"'
    )


def format_leftover_report(found: list, *, module: str, preexisting: bool) -> str:
    """Explain WHOSE tagged processes *found* are, and how to clear them.

    *found* is a list of ``(host_id, Observation)``. *preexisting* selects the
    two very different claims this guard can make:

    ``True``  -- seen at module SETUP, before any test here ran. Whatever left
    them, it was not this module, and saying so is the whole point: the old
    guard blamed a test whose ports are 15000-15004 for a tunnel on 15130.

    ``False`` -- absent at setup, present at teardown. The bed was verified
    clean on the way in, so this module really did leak them.
    """
    rows, ids = [], []
    for host_id, obs in found:
        tunnel = obs.parsed.tunnel
        ids.append(tunnel.id)
        owner = owning_suite(tunnel.service_port)
        provenance = f"port block owned by {owner}" if owner else "port in no declared block"
        rows.append(
            f"  {host_id} pid={obs.pid} tunnel={tunnel.id} "
            f"port={tunnel.service_port} age={_format_age(obs.age_seconds)}  [{provenance}]"
        )
    if preexisting:
        header = (
            f"otto-tunnel processes were ALREADY on the bed BEFORE {module} ran -- "
            f"they are NOT this module's leak and no test here had run yet.\n"
            f"Most likely an interrupted run of whichever suite owns the port block "
            f"below (a suite that is killed mid-test never reaches its reap teardown).\n"
            f"The bed is shared, so these would also poison every later run until removed."
        )
    else:
        header = (
            f"{module} LEAKED otto-tunnel processes.\n"
            f"The bed was verified clean at this module's setup, so these were "
            f"created by this module and its teardown failed to reap them."
        )
    return "\n".join([header, *rows, "", "Reap them, then re-run:", _reap_recipe(sorted(set(ids)))])


async def observe_tunnel_processes(hosts: tuple[str, ...] = UNIX) -> list:
    r"""Scan *hosts* (default: all three peers); return ``[(host_id, Observation), ...]``.

    Direct-ssh lab VMs only: ``build_bed_host`` makes a bare ``UnixHost`` with
    no lab, so a hopped guest cannot be listed here (the chaos guest has its
    own, ``tests.e2e.chaos._bed.observe_guest_tunnel_processes``).

    Must decode each line through :func:`parse_process_discovery` (the same
    strict sentinel parser production discovery uses) rather than treat any
    non-empty ``DISCOVERY_PS_COMMAND`` output as a leak: that command's own
    ``ps | \grep -a ' otto-tunnel:'`` pipeline always shows up in its own `ps`
    snapshot (the grep argv literally contains the search string), which is a
    self-match, not a real tagged tunnel process. ``parse_process_discovery``
    requires the full 11-segment sentinel and correctly ignores that noise.

    A non-ok discovery result raises through ``check_probe_result`` (the
    same check the hopped guest probe applies), host-named.
    """
    bed_hosts = [build_bed_host(ne) for ne in hosts]
    found: list = []
    try:
        for host in bed_hosts:
            result = await exec_own(host, DISCOVERY_PS_COMMAND, timeout=15, log=LogMode.QUIET)
            # A timed-out or errored discovery raises, never reads as "clean".
            check_probe_result(host.id, result)
            found.extend((host.id, o) for o in parse_process_discovery(result.output))
    finally:
        await asyncio.gather(*(h.close() for h in bed_hosts), return_exceptions=True)
    return found


async def assert_bed_clean_before_module(module: str) -> None:
    """Module SETUP gate: fail fast if anyone else left tunnels on the bed.

    Running a tunnel module against a dirty bed is not worth doing -- the
    results are untrustworthy and the module-final sweep would fail anyway,
    but blaming this module. Failing here instead costs one scan and makes
    the teardown sweep's accusation airtight: the bed was clean on the way in.
    """
    found = await observe_tunnel_processes()
    assert not found, format_leftover_report(found, module=module, preexisting=True)


async def assert_no_leftover_tunnel_processes(module: str = "this module") -> None:
    """Module-final sweep: fail if this module left any tagged process behind."""
    found = await observe_tunnel_processes()
    assert not found, format_leftover_report(found, module=module, preexisting=False)


def listener_script(port: int, outfile: str, timeout: float) -> str:
    """Python source (run remotely) that waits for one UDP datagram and
    records ``"<source-ip> <payload>"`` to *outfile*.

    Binds ``127.0.0.1`` specifically, never the wildcard ``0.0.0.0``: every
    delivery target in this module is exactly ``127.0.0.1`` (the egress
    processes' own hardcoded loopback delivery), and the SAME host always
    also runs the opposite direction's ingress, which binds *its own*
    resolved management ip specifically on the very same port. A wildcard
    bind here would collide with that already-bound specific address.
    """
    return (
        "import socket\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        f"s.bind(('127.0.0.1', {port}))\n"
        f"s.settimeout({timeout})\n"
        "data, addr = s.recvfrom(65535)\n"
        f"open({outfile!r}, 'w').write(addr[0] + ' ' + data.decode('utf-8', 'replace'))\n"
    )


TCP_LISTENERS_COMMAND = "ss -Htln 2>/dev/null || true"
"""The read of a bed host's TCP listeners that :func:`bound_in_ss` reads."""

UDP_SOCKETS_COMMAND = "ss -H -u -a -n 2>/dev/null || true"
"""The read of a bed host's UDP sockets that :func:`bound_in_ss` reads."""


def bound_in_ss(ss_text: str, ip: str, port: int) -> bool:
    """Whether a row of headerless ``ss`` output has *ip*:*port* as its local address.

    The one reading of "is this port bound" for the bed's waits. A row is
    ``State Recv-Q Send-Q Local Peer``; the local address is compared whole,
    so a listener on port 52010 is not one on 5201, and a connection whose
    PEER is *ip*:*port* is not a socket bound there.
    """
    needle = f"{ip}:{port}"
    return any(
        len(fields) >= 5 and fields[3] == needle
        for fields in (line.split() for line in ss_text.splitlines())
    )


async def _wait_for_bound(
    host: UnixHost, command: str, kind: str, ip: str, port: int, timeout: float
) -> None:
    """Poll *command* on *host* until :func:`bound_in_ss` finds *ip*:*port*; the waits' one core."""

    async def _bound() -> bool:
        result = await exec_own(host, command, timeout=15, log=LogMode.QUIET)
        return bound_in_ss(result.output, ip, port)

    await wait_for_async(
        _bound,
        timeout,
        interval=0.1,
        on_timeout=f"host {host.id!r}: no {kind} bound to {ip}:{port} within {timeout}s",
    )


async def wait_for_udp_bound(
    host: UnixHost, ip: str, port: int, timeout: float = BIND_CONFIRM_TIMEOUT
) -> None:
    """Poll until a UDP socket is bound to *ip*:*port* on *host*.

    Closes a real launch race (found live): ``host.exec`` returns as soon
    as the remote shell has *accepted* the backgrounded ``setsid python3 ...
    &`` command, which is well before the python3 interpreter has actually
    started and called ``bind()``. A UDP datagram sent in that gap arrives at
    a not-yet-bound port and is simply dropped (never queued) -- so every
    listener spawn must be followed by this confirmation, not just trusted to
    already be up by the time a sender fires.

    Raises:
        ~otto.utils.WaitTimeoutError: if nothing binds within *timeout*; the
            message names the host and the address.
    """
    await _wait_for_bound(host, UDP_SOCKETS_COMMAND, "UDP socket", ip, port, timeout)


async def spawn_udp_listener(host: UnixHost, port: int, outfile: str, timeout: float) -> None:
    """Start a detached UDP listener on *host* and confirm it is bound before returning.

    See :func:`wait_for_udp_bound` for why the confirmation is required.
    """
    script = listener_script(port, outfile, timeout)
    cmd = f"setsid python3 -c {shlex.quote(script)} </dev/null >/dev/null 2>&1 &"
    await host.exec(cmd, timeout=15, log=LogMode.QUIET)
    await wait_for_udp_bound(host, "127.0.0.1", port)


def udp_echo_script(port: int, lifetime: float) -> str:
    """A UDP echo bound to ``127.0.0.1:port`` that answers every datagram with itself.

    Loopback-only for the same reason as :func:`listener_script`: the tunnel's
    egress delivers to exactly ``127.0.0.1`` and the opposite direction's
    ingress already binds this host's own ip on the same port. Exits after
    *lifetime* seconds without traffic, so a crashed test cannot leave it forever.
    """
    return (
        "import socket\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        f"s.bind(('127.0.0.1', {port}))\n"
        f"s.settimeout({lifetime})\n"
        "while True:\n"
        "    data, addr = s.recvfrom(65535)\n"
        "    s.sendto(data, addr)\n"
    )


async def spawn_udp_echo(host: UnixHost, port: int, *, tag: str, lifetime: float) -> None:
    """Start a detached, *tag*-carrying UDP echo on *host* and confirm it is bound."""
    script = udp_echo_script(port, lifetime)
    cmd = f"setsid python3 -c {shlex.quote(script)} {shlex.quote(tag)} </dev/null >/dev/null 2>&1 &"
    await host.exec(cmd, timeout=15, log=LogMode.QUIET)
    await wait_for_udp_bound(host, "127.0.0.1", port)


async def wait_for_tcp_bound(
    host: UnixHost, ip: str, port: int, timeout: float = BIND_CONFIRM_TIMEOUT
) -> None:
    """Poll until a TCP socket is LISTENing on *ip*:*port* on *host*.

    Same launch race as :func:`wait_for_udp_bound`: ``host.exec`` returns once
    the remote shell has accepted a backgrounded ``setsid python3 ... &`` or
    ``setsid socat TCP4-LISTEN:... &``, which is before the program has
    actually called ``bind``/``listen``. A connection made in that gap is
    refused (#1849). A wildcard listener such as ``socat TCP4-LISTEN`` is
    *ip* ``0.0.0.0``.

    Raises:
        ~otto.utils.WaitTimeoutError: if nothing listens within *timeout*; the
            message names the host and the address.
    """
    await _wait_for_bound(host, TCP_LISTENERS_COMMAND, "TCP listener", ip, port, timeout)


def tcp_echo_script(port: int, lifetime: float) -> str:
    """A TCP echo bound to ``127.0.0.1:port`` that echoes every byte read back
    on the same connection, one connection at a time, in sequence.

    Loopback-only for the same reason as :func:`listener_script`. The listening
    socket's own timeout re-arms after every ``accept()`` returns, so *lifetime*
    is the idle budget between connections, not a hard deadline on the process;
    a crashed test still cannot leave it running forever.
    """
    return (
        "import socket\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        f"s.bind(('127.0.0.1', {port}))\n"
        "s.listen(5)\n"
        f"s.settimeout({lifetime})\n"
        "while True:\n"
        "    conn, _addr = s.accept()\n"
        "    conn.settimeout(30)\n"
        "    try:\n"
        "        while True:\n"
        "            data = conn.recv(65536)\n"
        "            if not data:\n"
        "                break\n"
        "            conn.sendall(data)\n"
        "    finally:\n"
        "        conn.close()\n"
    )


async def spawn_tcp_echo(host: UnixHost, port: int, *, tag: str, lifetime: float) -> None:
    """Start a detached, *tag*-carrying TCP echo on *host* and confirm it is bound."""
    script = tcp_echo_script(port, lifetime)
    cmd = f"setsid python3 -c {shlex.quote(script)} {shlex.quote(tag)} </dev/null >/dev/null 2>&1 &"
    await host.exec(cmd, timeout=15, log=LogMode.QUIET)
    await wait_for_tcp_bound(host, "127.0.0.1", port)


async def kill_tagged(host: UnixHost, tag: str) -> None:
    """Best-effort kill of every process whose argv carries *tag* (never raises)."""
    with contextlib.suppress(Exception):
        await host.exec(
            f"pkill -f {shlex.quote(argv_pattern(tag))} || true", timeout=15, log=LogMode.QUIET
        )


async def wait_for_listener_output(
    host: UnixHost,
    outfile: str,
    timeout: float = LISTEN_TIMEOUT,
    interval: float = POLL_INTERVAL,
) -> str:
    """Poll *outfile* on *host* until it holds ``"<source-ip> <payload>"``."""
    last = ""

    async def _outfile_has_content() -> bool:
        nonlocal last
        result = await exec_own(
            host, f"cat {shlex.quote(outfile)} 2>/dev/null || true", timeout=15, log=LogMode.QUIET
        )
        last = result.output
        return bool(last)

    await wait_for_async(
        _outfile_has_content,
        timeout,
        interval=interval,
        on_timeout=lambda: (
            f"host {host.id!r}: timed out after {timeout}s waiting for a datagram in "
            f"{outfile!r}; last read: {last!r}"
        ),
    )
    return last


async def remove_remote_file(host: UnixHost, path: str) -> None:
    """Best-effort remote cleanup of a scratch file."""
    await host.exec(f"rm -f {shlex.quote(path)}", timeout=15, log=LogMode.QUIET)


def send_udp(ip: str, port: int, payload: bytes) -> None:
    """Send one UDP datagram from this (dev-VM) process to *ip*:*port*.

    Valid because the resolved ingress ip is each host's real, dev-VM-reachable
    management ip for every host built in this module (see the module
    docstring) -- the ingress socat's specific bind still accepts a datagram
    addressed to exactly that ip.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(payload, (ip, port))


def tcp_round_trip(ip: str, port: int, payload: bytes, timeout: float = 10.0) -> bytes:
    """Connect from this process to *ip*:*port*, send *payload*, return what comes back.

    Reads until as many bytes as were sent have arrived or the peer closes,
    so an echo that answers in pieces is still read whole and a connection
    the tunnel dropped returns short (the caller's comparison then fails
    with what did arrive). Blocking, bounded by *timeout* per socket call.
    """
    received = b""
    with socket.create_connection((ip, port), timeout=timeout) as conn:
        conn.sendall(payload)
        while len(received) < len(payload):
            chunk = conn.recv(65536)
            if not chunk:
                break
            received += chunk
    return received


def random_outfile() -> str:
    return f"/tmp/otto_tunnel_e2e_{uuid.uuid4().hex}.out"


def cli_project_root(
    tmp_path: Path,
    *,
    links: Iterable[dict[str, Any]] = (),
    elements: tuple[str, ...] = ("test1", "test2"),
) -> Path:
    """Scaffold a project for CLI-driven tunnel tests: real unix lab + declared containers.

    Extracted verbatim (2026-07-17) from
    the CLI-cycle scaffold in ``tests/e2e/test_tunnel_e2e.py`` so
    ``tests/e2e/tunnel_stability/`` can reuse the same CLI-facing SUT without
    duplicating it. *links* are raw ``lab.json`` link entries written into the
    document as declared; the default declares none, because a tunnel is
    routed by ``--hosts`` and never by the lab's topology
    (docs/cli/tunnel/add.md). The link chaos scenarios pass the one unix link
    (``tests.e2e.chaos._bed.closed_unix_link_target``). Two deliberate
    properties:

    - The host entries are the tech1 fixture's, verbatim — INCLUDING the
      declared ``eth2``/``192.168.1.x`` data-plane interfaces. Unlike the
      library-API tests (whose ``make_host`` never wires ``interfaces``, so
      they bind management ips), the CLI path loads lab data verbatim and
      resolves each endpoint to its declared data-plane ip — so this cycle
      also guards the bed contract that ``192.168.1.x`` is provisioned on the
      peers (Vagrantfile: the dedicated ``eth2`` data-plane NIC); an
      unprovisioned bed fails loudly at the post-add verify.
    - *elements* are the hosts the rendered lab holds, exactly; a hopped element
      keeps its ``hop`` and the hop must be among *elements* (the chaos lab is
      ``("test4", "ubu2404")``).
    - The project is named ``project1`` and declares the same ``api`` compose as
      ``tests/project1``, so lab load registers container-host placeholders —
      the exact issue #139 trigger. Every tunnel command must leave them
      alone: probe liveness quietly, never compose the stack.
    """
    sut = tmp_path / "cli_cycle_sut"
    lab_dir = sut / "lab_data"
    # ``with_labs``: the CLI below runs ``otto --lab unix``, and a lab exists
    # only where a source DECLARES it — so the written document has to carry
    # the elements' membership, which the plain flat dict no longer does.
    by_element = {h["element"]: h for h in flat_hosts(with_labs=True)}
    hosts = [by_element[ne] for ne in elements]
    # Both hosts are ``docker_capable``, so the one parent rule needs a
    # strictly higher ``docker_priority`` on one of them or it ties and no
    # placeholders register. test2 is the parent: the placeholders are
    # ``test2.project1.api`` (issue #139's trigger).
    for host in hosts:
        if host["element"] == "test2":
            host["docker_priority"] = 10
    doc = lab_json_v2(hosts, links)
    # Each declared lab's reservable set is restated rather than hoisted, and
    # DERIVED rather than spelled out: tech1 names every one of these hosts'
    # reservation identifier after its element, so this reproduces the union
    # the v1 document had without becoming a second copy of it that can drift.
    # The assignment OVERWRITES, so it also covers what `lab_json_v2` hoisted
    # from `test2`'s own host-entry `resources` (a v2 entry may carry one; the
    # hoist is v1 semantics, and this bed wants the v1 union either way).
    for name, entry in doc["labs"].items():
        entry["resources"] = [h["element"] for h in hosts if name in h["labs"]]
    return make_project(
        sut,
        name="project1",
        known_hosts=tmp_path / "known_hosts",
        custom_hosts=True,
        extra=(
            f"[[lab.sources]]\n"
            f'backend = "json"\n'
            f'paths = ["{lab_dir}"]\n'
            f"\n"
            f"[[docker.composes]]\n"
            f'name = "core"\n'
            f'path = "{PROJECT1 / "docker" / "compose.yml"}"\n'
            f'services = ["api"]\n'
            f"\n"
            f"[[docker.use_cases]]\n"
            f'name = "project1"\n'
            f'composes = ["core"]\n'
        ),
        files={"lab_data/lab.json": json.dumps(doc)},
    )


def run_tunnel_cli(root: Path, *args: str) -> str:
    """Invoke the real ``otto tunnel`` CLI against *root* and return stdout.

    Same invocation mechanism as
    ``tests/e2e/test_tunnel_e2e.py::test_cli_cycle_add_list_remove_list_docker_free``
    (``run_otto`` with ``lab="unix"`` and a 180s timeout): *args* are the
    tokens after ``tunnel`` (e.g. ``run_tunnel_cli(sut, "list")`` runs
    ``otto --lab unix tunnel list``). Asserts a zero exit so a broken CLI
    invocation fails loud with the real stdout/stderr rather than silently
    mismatching whatever a caller asserts against the returned string.
    """
    proc = run_otto(["tunnel", *args], roots=root, lab="unix", timeout=180)
    assert proc.returncode == 0, (
        f"otto tunnel {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"
    )
    return proc.stdout
