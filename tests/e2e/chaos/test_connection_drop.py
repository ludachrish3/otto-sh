"""Connection-drop chaos: blackhole the SSH port mid-command with otto's own
port-scoped netem, on the test1->test2 eth2 data-plane hop (mgmt path is
guard-protected and must stay up). Asserts otto surfaces the drop, tears down
with no local orphan, and leaves no qdisc/timer behind on EITHER test1 or
test2 after ``otto link repair``. Self-healing ``--expire`` backstop on
every impairment; teardown repairs unconditionally, in a ``finally``, even on
assertion failure.

THE BUSYBOX GUEST ARM BELOW IMPAIRS THE GUEST'S ONLY WIRE FROM ITS HOP, and
pins that otto keeps the guest while it does (#596). From test1, the TAP is
impaired behind a guard whose exempt traffic includes the TCP port test1
dials to log in to the guest, so the guest stays reachable through the hop
while every other packet to it is lost. The guest is not marked
``netem_capable``, so what it sends is impaired on test1 too, where the TAP
receives it. The history below is why
that arm was a refusal until the guard existed.

The 2026-08-22 TAP move removed the old blocker exactly as
that day's open item predicted: a guest's ``eth0`` now has a far end that
lives on a lab host, ``test1:bbeth-1350 <-> bb1350-qemu:eth0`` IS
declared in ``tech1/lab.jsonnet``, and there is finally something for ``otto
link impair`` (whose only argument is a DECLARED LINK id -- there is no
host-and-netdev verb, by design) to name. Measurement then found the next
blocker, which is not about naming at all.

MEASURED ON THE LIVE BED, 2026-08-22, in this order:

1. The qdisc takes on the TAP, and it BITES the guest. ``--delay 300`` on
   ``test1/bbeth-1350`` moved test1->guest ping RTT from 2.65ms to
   302.5ms. A port-scoped ``--port 23 --proto tcp --loss 100`` built the
   full prio/netem/u32 tree on the TAP, left ICMP at 0.96ms (so the wire and
   the guest were both fine, and only telnet was blackholed), and made
   ``otto host bb1350-qemu run`` fail with rc 1 after 134s -- stalled in
   ``Performing telnet login``, with the impairment verified still in place
   at the moment of failure. The ``--expire`` backstop then cleared the whole
   tree on schedule and the guest answered again immediately, no restart.
   Emulation at the far end changes nothing: a TCG guest's e1000 is a netdev
   peer like any other.

2. Until #596, otto REFUSED to place any of it through the declared link,
   from either end: test1's ``bbeth-1350`` carried bb1350's management
   transit, and the guest's ``eth0`` carried the guest's own management ip.
   A guest with ONE NIC has no data plane distinct from its management path.
   #596 replaced both refusals with a guard: on an interface otto depends
   on, the impairment sits behind a ``prio`` root whose first band carries
   otto's login traffic unimpaired. test1's end is now impaired that way, in
   both directions. The guest has no ``tc`` (BusyBox) and is never asked.

The numbers in (1) were obtained by naming the link from ``-l unix``, where
the guest was not a loaded host and the hop-transit guard therefore could not
see the dependent it protects. THAT ROUTE NO LONGER EXISTS: ``impair`` refuses
a link whose endpoints the loaded lab cannot all see, because the guard reads
the loaded lab to find who depends on an interface. ``repair`` does not work
out a guard at all (clearing a qdisc cannot lock anyone out), and it clears
the placements it can resolve instead of aborting on the ones it cannot. So
the ``finally`` below is a real teardown rather than an aspirational one. See
``tests/unit/link/test_impair_repair_symmetry.py``.

A selector naming the port test1 dials the guest on is refused (the guard
keeps that port unimpaired, and otto says so rather than accept a selector
that could not bite); the arm below asserts that too. Severing the guest
completely is still not a chaos injection otto offers: it means stopping
its QEMU process, which is a bed power operation.

Path A used (spec's "blackhole the SSH port"), not the SIGSTOP fallback.
Feasibility was checked live BEFORE writing the impairing test: test1 and
test2 share the ``192.168.1.0/24`` eth2 subnet directly (no VLAN/test3
routing needed, unlike ``tests/e2e/test_link_impair_e2e.py``'s mgmt-only
bed), and a hop-routed ``otto host <target> run true`` (target = test2
reached via ``hop=test1``, with its PRIMARY address resolved to its
eth2 ip) connected clean end to end. The declared ``test1:eth2 <->
test2:eth2`` link is exactly the netdev that session rides, so
``otto link impair <link> --port 22 --proto tcp --loss 100`` genuinely
blackholes it.

The surfacing mechanism observed live (see task-6-report.md for the timed
spike): with SSH-level keepalive configured on the hop-routed target
(``keepalive_interval``/``keepalive_count_max`` -- a LOCAL give-up decision
that does not require the dead peer to answer), asyncssh raises
``ConnectionLost: Server not responding to keepalive`` a few seconds after
the blackhole lands; it is not one of the exception types
``SessionManager.run_cmd`` translates into a graceful ``CommandResult``, so
it surfaces as an uncaught exception (rich traceback, non-zero exit) rather
than a "Command timed out" message. Either way the CLI process exits
non-zero well inside its own ``--timeout`` backstop, which is all this test
requires -- the exact exception class is an asyncssh/otto-internals detail,
not part of the asserted contract.
"""

import dataclasses
import re
import signal
import time

import pytest

from otto.link.placement import parse_ip_addr
from otto.link.receive import ifb_name
from otto.logger.mode import LogMode
from scripts.process_group import drain_after_kill
from tests._fixtures import guard_safety
from tests._fixtures.bed_hygiene import argv_pattern
from tests._fixtures.labdata import host_data, write_lab_json
from tests._fixtures.project_scaffold import make_project
from tests.e2e.chaos._bed import (
    BUSYBOX_CHAOS_ELEMENT,
    BUSYBOX_CHAOS_HOST_ID,
    BUSYBOX_TAP_NETDEV,
    busybox_link_id,
    busybox_probe_text,
    probe_text,
    run_probe,
    unix_link_id,
)
from tests.e2e.chaos._seed import offset_in
from tests.integration.chaos._driver import OttoProc, spawn_otto
from tests.integration.chaos._target import ChaosTarget, make_bed_target

_TEST_BOUND_S = 300
"""Where a test here is ended, whatever it does."""

pytestmark = [
    pytest.mark.chaos,
    pytest.mark.stability,
    pytest.mark.integration,
    pytest.mark.hops,
    pytest.mark.xdist_group("chaos_lane"),
    pytest.mark.timeout(_TEST_BOUND_S),
]

_CMD = "sleep 120 # otto-chaos-drop"
_RUN_TIMEOUT = 120.0
_KEEPALIVE_INTERVAL = 2.0
_KEEPALIVE_COUNT_MAX = 3
_TAP_ADDR = "198.51.100.18"
"""test1's end of bb1350's /30. Read back off the live host below rather than
trusted: this address existing ON ``bbeth-1350`` is what makes the declared
link a description of a real wire instead of a plausible sentence."""
_IMPAIR_EXPIRE = 60


def _make_hop_target(tmp_path) -> ChaosTarget:
    """Build a tiny SUT whose ``test2`` host is reached over eth2 via test1.

    Mirrors ``tests/integration/chaos/_target.py::make_bed_target`` /
    ``tests/_fixtures/tunnel_bed.py::cli_project_root``'s shape, but this lab's
    ``test2`` entry resolves to its DATA-PLANE address instead of its
    management ip: the real ``tech1`` lab (what ``make_bed_target``/
    ``chaos_bed`` use) gives test2 ``ip=10.10.200.12`` (mgmt, directly
    reachable, never impaired) with ``eth2`` only as a secondary
    ``interfaces`` entry -- a hop through that record would still ride mgmt.
    Here test2's PRIMARY ``ip`` IS its eth2 address (192.168.1.12) and
    ``hop: test1`` sends the session there via
    ``RemoteHost._build_hop_transport``, which tunnels through test1's own
    (mgmt-reachable, never-impaired) SSH connection and opens a
    ``direct-tcpip`` channel from test1 to 192.168.1.12:22 -- test1's own
    kernel routes that over ITS eth2 interface (same ``192.168.1.0/24``
    subnet as test2's, confirmed reachable live), which is exactly the
    netdev ``otto link impair --port 22`` scopes on both ends.

    ``keepalive_interval``/``keepalive_count_max`` are set on test2's
    ``ssh_options`` deliberately: a bare blackholed TCP connection can sit
    silent for the OS's own multi-minute retransmission ceiling before
    either kernel gives up, but asyncssh's SSH-level keepalive is a LOCAL
    give-up decision that never needs the dead peer to answer. Confirmed
    live (task-6 spike, see task-6-report.md): with these values the client
    gives up after a handful of missed keepalive replies and raises
    ``ConnectionLost`` in ~7s -- comfortably inside the ``--timeout``
    backstop below, and the actual bound this test's "surfaces the drop"
    assertion relies on.
    """
    test1 = host_data("test1")
    test2 = host_data("test2")
    tech_dir = tmp_path / "hop_labdata" / "chaosdrop"
    tech_dir.mkdir(parents=True)
    write_lab_json(
        tech_dir / "lab.json",
        [
            {
                "ip": test1["ip"],
                "element": "test1",
                "os_type": "unix",
                "valid_terms": ["ssh"],
                "valid_transfers": ["scp", "sftp"],
                "is_virtual": True,
                "creds": test1["creds"],
                "resources": ["test1"],
                "labs": ["chaosdrop"],
            },
            {
                "ip": test2["interfaces"]["eth2"]["ip"],
                "element": "test2",
                "os_type": "unix",
                "valid_terms": ["ssh"],
                "valid_transfers": ["scp", "sftp"],
                "is_virtual": True,
                "creds": test2["creds"],
                "resources": ["test2"],
                "hop": "test1",
                "ssh_options": {
                    "keepalive_interval": _KEEPALIVE_INTERVAL,
                    "keepalive_count_max": _KEEPALIVE_COUNT_MAX,
                },
                "labs": ["chaosdrop"],
            },
        ],
    )
    sut = make_project(
        tmp_path / "hop_sut",
        name="chaosdrop_harness",
        custom_hosts=True,
        known_hosts=tmp_path / "known_hosts",
        version="0.1.0",
        extra=f"""\
[[lab.sources]]
backend = "json"
paths = ["{tech_dir}"]
""",
    )
    test2_cred = test2["creds"][0]
    return ChaosTarget(
        root=sut,
        lab="chaosdrop",
        host_id="test2",
        ssh_host=test2["interfaces"]["eth2"]["ip"],
        ssh_port=22,
        ssh_username=test2_cred["login"],
        ssh_client_key=None,
        ssh_password=test2_cred["password"],
    )


@pytest.mark.no_hygiene_bracket  # eth2 is deliberately dirtied then repaired; brackets manually
def test_ssh_blackhole_mid_command_is_survivable_and_repairs_clean(chaos_rng, tmp_path):
    """otto blackholes test2's SSH (port 22/tcp) on eth2 mid-command via a
    hop-routed session; asserts the run fails and ``otto link repair``
    restores an impairment-free eth2 on both endpoints.

    This scenario is inherently two-host and hop-routed, so it pins test1
    (hop) + test2 (target) explicitly rather than using the leased
    ``chaos_bed`` element (which is arbitrary and not part of this pair),
    and brackets BedHygiene manually across both hosts instead of relying
    on the (single-host) autouse bracket.
    """
    import asyncio

    from tests._fixtures.bed_hygiene import diff_snapshots, format_hygiene_report, snapshot_host
    from tests.e2e.chaos._bed import probe_host

    link_id = unix_link_id()
    unix_target = make_bed_target("test1")

    async def _snap(elem: str):
        async with probe_host(elem) as h:
            return await snapshot_host(h)

    before = {e: asyncio.run(_snap(e)) for e in ("test1", "test2")}
    p = None  # bound inside the try; finally must not assume it got there
    try:
        # 1) Start a long command against test2 over the test1 hop on eth2.
        run_xdir = tmp_path / "run"
        run_xdir.mkdir()
        target = _make_hop_target(tmp_path)
        p = spawn_otto(
            ["host", target.host_id, "exec", _CMD, "--timeout", str(int(_RUN_TIMEOUT))],
            xdir=run_xdir,
            target=target,
        )
        # phase: session established over the hop
        p.wait_for_log(re.escape(f"| {_CMD}"), timeout=60.0)

        # the ONE deliberate sleep: seeded injection offset
        time.sleep(offset_in(chaos_rng, 2.0, 8.0))

        # 2) Blackhole SSH on eth2 with an --expire backstop (100% loss, tcp/22).
        impair_xdir = tmp_path / "impair"
        impair_xdir.mkdir()
        drop = spawn_otto(
            [
                "link",
                "impair",
                link_id,
                "--port",
                "22",
                "--proto",
                "tcp",
                "--loss",
                "100",
                "--expire",
                str(_IMPAIR_EXPIRE),
            ],
            xdir=impair_xdir,
            target=unix_target,
        )
        assert drop.wait(timeout=60.0) == 0, drop.stderr_text()

        # 3) otto must notice the dead session and exit non-zero within a
        #    bound (channel keepalive/read timeout), never hang past the test
        #    timeout, and leave no local orphan.
        rc = p.wait(timeout=_RUN_TIMEOUT + 30.0)
        assert rc != 0, f"blackholed session should fail, not succeed\nstderr:\n{p.stderr_text()}"
        p.assert_no_process_group()
    finally:
        # Belt for the assert-failure path: `p.wait_for_log` above can raise
        # before `p` is ever signaled/reaped, leaving the local subprocess
        # running. SIGKILL it if it's still alive before doing anything else.
        if p is not None and p.proc.poll() is None:
            p.signal(9)
        # 4) Repair unconditionally, both directions, and verify clean eth2 --
        #    even on assertion failure above.
        repair_xdir = tmp_path / "repair"
        repair_xdir.mkdir()
        rep = spawn_otto(["link", "repair", link_id], xdir=repair_xdir, target=unix_target)
        assert rep.wait(timeout=60.0) == 0, rep.stderr_text()

        # Best-effort: the abandoned foreground `sleep 120` on test2 is not
        # otto-tagged (BedHygiene's diff below can't see it) and would
        # otherwise only die on its own 120s ceiling or the connection's
        # eventual TCP-level recovery. Clear it explicitly; this probe rides
        # the mgmt path (eth1), never impaired, so it works regardless of
        # eth2's state.
        #
        # otto's `run` verb types commands into a persistent PTY shell, which
        # strips everything after a `#` before exec'ing -- so the real
        # remote argv is exactly "sleep 120", never "otto-chaos-drop"; target
        # that instead of the (invisible) trailing comment.
        run_probe(
            "test2",
            lambda h: h.exec(
                f"pkill -f '{argv_pattern('sleep 120')}' || true", timeout=15, log=LogMode.QUIET
            ),
        )

        after = {e: asyncio.run(_snap(e)) for e in ("test1", "test2")}
        leftovers = []
        for e in ("test1", "test2"):
            leftovers += [f"{e}: {x}" for x in diff_snapshots(before[e], after[e])]
        assert not leftovers, format_hygiene_report("test1+test2", leftovers)


@dataclasses.dataclass(frozen=True)
class _LinkAttempt:
    """One completed ``otto link`` invocation, split the way the CLI writes it."""

    rc: int
    out: str
    """STDOUT, whitespace-collapsed to one line.

    Collapsed, not raw: ``otto.cli.invoke.fail`` renders refusals through
    ``rich.print``, which hard-wraps at the non-tty console width, so ``it
    carries the management path to`` arrives split across two lines. Matching
    raw text would pass or fail on where the wrap happened to land.

    Measured, because it is not what the stream names suggest: the DEBUG
    transcript ``spawn_otto`` forces shares THIS stream with the refusal
    (rich's console is stdout for both), and stderr carries almost nothing.
    So callers must match a distinctive sentence of otto's ANSWER here --
    never merely assert the string is non-empty, which the log alone
    satisfies."""

    diag: str
    """``rc`` plus both streams, for assertion messages only."""


def _exit_status(p: OttoProc, timeout: float) -> int:
    """Wait for *p* and return its exit status. A wait that is cut short ends *p* first.

    An ``otto link`` that is still running could impair the link after the
    repair. So it is killed with everything it started, and seen gone, before
    the error goes on. One that a signal ended was cut short as well.
    """
    try:
        status = p.wait(timeout=timeout)
    except BaseException:
        drain_after_kill(p.proc)
        raise
    # otto itself exits with 128 and the number of the signal, when it can still do that.
    if status < 0 or status in (128 + signal.SIGINT, 128 + signal.SIGTERM):
        raise RuntimeError(f"a signal ended otto (exit status {status}): {p.stderr_text()}")
    return status


def _link_attempt(xdir, target, argv: list) -> _LinkAttempt:
    """Run one ``otto link`` command to completion and report how it went."""
    xdir.mkdir()
    p = spawn_otto(argv, xdir=xdir, target=target)
    rc = _exit_status(p, 120.0)
    out = " ".join(p.stdout_text().split())
    return _LinkAttempt(
        rc=rc, out=out, diag=f"rc={rc}\n--- stdout ---\n{out}\n--- stderr ---\n{p.stderr_text()}"
    )


def _assert_tap_unimpaired(qdisc: str, why: str) -> None:
    """Assert test1's TAP carries no otto-placed qdisc.

    Both spellings are checked, because otto places two different trees: a
    whole-link impairment is a root ``netem``, and a port-scoped one is a root
    ``prio`` whose netem lives in a band. Looking for only ``netem`` would
    still catch the scoped tree's leaf, but looking for only ``prio`` would
    miss the whole-link shape entirely — and a clean TAP is ``fq_codel``, so
    neither word is background noise.
    """
    assert "netem" not in qdisc, f"{why}: netem on test1/{BUSYBOX_TAP_NETDEV}: {qdisc!r}"
    assert "prio" not in qdisc, f"{why}: prio root on test1/{BUSYBOX_TAP_NETDEV}: {qdisc!r}"
    assert "ingress" not in qdisc, f"{why}: redirect on test1/{BUSYBOX_TAP_NETDEV}: {qdisc!r}"


_GUEST_DIAL_PORT = 23
"""The TCP port test1 dials to log in to the guest: bb1350's lab term is
``telnet`` (the first of its ``valid_terms``) with no ``telnet_options``, so
the default port. The guard on the TAP exempts it as a destination port."""

_TAP_HOOKS = (guard_safety.ROOT, guard_safety.INGRESS)
"""What test1's safety timers for the TAP clear, one each."""


@pytest.mark.no_hygiene_bracket  # the guest is not the unix host the autouse bracket leases
def test_the_busybox_guests_only_wire_is_impaired_behind_a_guard_from_its_hop(
    busybox_chaos_bed, tmp_path
):
    """The guest arm: from test1, ``otto link impair`` places 100% loss on the
    TAP behind a guard, and the guest stays reachable through the hop; a
    selector on the guest's login port is refused.

    See the module docstring for the history. The TAP is the guest's only
    wire, and test1 dials the guest's login over it, so the TAP carries a
    connection otto depends on (otto's path to the guest). Before #596 that
    was refused; now the impairment sits behind a ``prio`` root whose first
    band carries the guest's login port unimpaired.

    Four attempts, in this order:

    * ``--from test1 --port 23`` is refused: the selector names the port the
      guard keeps unimpaired, and nothing is placed on the TAP;
    * ``--from test1 --loss 100`` is applied and its report names the exempt
      destination port. While it is live, a fresh telnet login through the
      hop still runs a command on the guest, and test1's ping to the guest
      loses every packet. ``otto link repair`` then clears the TAP;
    * a bare ``impair`` (both directions) and ``--from`` the guest are placed
      on the TAP as well, since the guest is not marked ``netem_capable``: the
      guest stays reachable, and ``otto link repair`` removes the redirect.

    Safety: before anything is impaired, test1 gets two host-local timers
    (``tests/_fixtures/guard_safety.py``) that clear the TAP's two sides
    once no test can still run, whatever otto does, so a wrong guard cannot
    strand the guest. They are cancelled in the ``finally``, after the repair,
    unless an ``otto`` was cut short and could still impair the TAP. Every impair
    also passes ``--expire``, otto's own safety net, for longer than the test
    may take, so that it cannot stand in for a repair.
    """
    link_id = busybox_link_id()  # resolved by otto's own loader, not spelled here
    target = busybox_chaos_bed.target
    test1_mgmt = host_data("test1")["ip"]
    guest_ip = host_data(BUSYBOX_CHAOS_ELEMENT)["ip"]
    expire = ["--expire", str(_TEST_BOUND_S)]

    def tap_qdisc() -> str:
        return probe_text("test1", f"tc qdisc show dev {BUSYBOX_TAP_NETDEV}")

    # 0) The wire is real, and the TAP is not test1's management interface.
    #    Both are read off the live host: the guard this arm expects on the
    #    TAP is the one for otto's path to the guest, not test1's own session.
    addrs = parse_ip_addr(probe_text("test1", "ip -o addr show"))
    assert _TAP_ADDR in {str(a.ip) for a in addrs.get(BUSYBOX_TAP_NETDEV, [])}, (
        f"test1 has no {_TAP_ADDR} on {BUSYBOX_TAP_NETDEV} -- the declared link "
        f"describes a wire the bed does not have: {sorted(addrs)}"
    )
    mgmt_netdevs = {n for n, ifs in addrs.items() if any(str(a.ip) == test1_mgmt for a in ifs)}
    assert mgmt_netdevs, (
        f"test1's management ip {test1_mgmt} is on none of its netdevs {sorted(addrs)}"
    )
    assert BUSYBOX_TAP_NETDEV not in mgmt_netdevs, (
        f"test1's management ip {test1_mgmt} sits on {sorted(mgmt_netdevs)} -- the "
        f"guard on the TAP would be for test1's own session, not the guest's path"
    )
    # The safety timers go over a probe's own session: `otto` itself runs in a subprocess.
    run_probe("test1", lambda h: guard_safety.refuse_old(h, BUSYBOX_TAP_NETDEV, *_TAP_HOOKS))
    _assert_tap_unimpaired(
        tap_qdisc(),
        "a stranded qdisc from an earlier run was already here BEFORE this test ran",
    )

    index = probe_text("test1", f"cat /sys/class/net/{BUSYBOX_TAP_NETDEV}/ifindex")
    cut_short = False
    try:
        for device in (None, ifb_name(int(index))):
            run_probe(
                "test1",
                lambda h, device=device: guard_safety.arm(
                    h, BUSYBOX_TAP_NETDEV, _TEST_BOUND_S, device=device
                ),
            )

        # Both sessions that launched them are closed. The timers have to outlive those.
        run_probe("test1", lambda h: guard_safety.confirm(h, BUSYBOX_TAP_NETDEV, *_TAP_HOOKS))

        # 1) A selector on the guest's login port: refused, nothing placed.
        port = _link_attempt(
            tmp_path / "port",
            target,
            [
                "link",
                "impair",
                link_id,
                "--from",
                "test1",
                "--port",
                str(_GUEST_DIAL_PORT),
                "--proto",
                "tcp",
                "--loss",
                "100",
                *expire,
            ],
        )
        assert port.rc != 0, f"otto accepted a selector on the guest's login port:\n{port.diag}"
        assert (
            f"refusing to impair port {_GUEST_DIAL_PORT} on 'test1'/'{BUSYBOX_TAP_NETDEV}': "
            f"TCP port {_GUEST_DIAL_PORT} carries"
        ) in port.out, port.diag
        _assert_tap_unimpaired(tap_qdisc(), "a refused selector placed state on the TAP")

        # 2) The whole TAP at 100% loss from test1: impaired behind the guard.
        tap = _link_attempt(
            tmp_path / "tap",
            target,
            ["link", "impair", link_id, "--from", "test1", "--loss", "100", *expire],
        )
        assert tap.rc == 0, f"otto did not impair test1/{BUSYBOX_TAP_NETDEV}:\n{tap.diag}"
        assert f"exempt on test1/{BUSYBOX_TAP_NETDEV}:" in tap.out, tap.diag
        assert f"TCP destination port {_GUEST_DIAL_PORT}" in tap.out, tap.diag
        shown = tap_qdisc()
        assert "prio 1: root" in shown, shown
        assert "netem 20: parent 1:2" in shown, shown

        # The guest is still reachable through the hop: each probe is a fresh
        # telnet login over the impaired TAP.
        assert "GUEST-BEHIND-GUARD" in busybox_probe_text("echo GUEST-BEHIND-GUARD"), (
            f"{busybox_chaos_bed.element}: lost behind the guard on test1/{BUSYBOX_TAP_NETDEV}"
        )
        # Everything else to the guest is lost.
        ping = probe_text("test1", f"ping -c 3 -W 1 {guest_ip} || true")
        assert "100% packet loss" in ping, ping

        repaired = _link_attempt(tmp_path / "repair-tap", target, ["link", "repair", link_id])
        assert repaired.rc == 0, repaired.diag
        _assert_tap_unimpaired(tap_qdisc(), "repair left the guarded tree on the TAP")

        # 3) Both directions -- what a user actually types -- and the one that
        #    starts at the guest. The guest is not marked netem_capable
        #    (BusyBox has no tc), so test1 impairs what it receives from it.
        for extra in ([], ["--from", BUSYBOX_CHAOS_HOST_ID]):
            received = _link_attempt(
                tmp_path / f"received-{len(extra)}",
                target,
                ["link", "impair", link_id, *extra, "--loss", "100", *expire],
            )
            assert received.rc == 0, received.diag
            assert f"exempt on test1/{BUSYBOX_TAP_NETDEV} (in):" in received.out, received.diag
            assert f"TCP source port {_GUEST_DIAL_PORT}" in received.out, received.diag
            assert "qdisc ingress ffff:" in tap_qdisc(), received.diag
            assert "GUEST-STILL-ANSWERS" in busybox_probe_text("echo GUEST-STILL-ANSWERS")
            ping = probe_text("test1", f"ping -c 3 -W 1 {guest_ip} || true")
            assert "100% packet loss" in ping, ping
            repaired = _link_attempt(
                tmp_path / f"repair-received-{len(extra)}", target, ["link", "repair", link_id]
            )
            assert repaired.rc == 0, repaired.diag
            _assert_tap_unimpaired(tap_qdisc(), "repair left state on the TAP")
    except BaseException as e:
        # A failed assertion is about an `otto` that had ended. After anything else one may
        # have been cut short, and a command it had sent may still be on its way on test1.
        cut_short = not isinstance(e, AssertionError)
        raise
    finally:
        # A real teardown: `repair` works out no guard, so it reaches the TAP
        # whatever the attempts above did. The safety timers go only once the
        # TAP is seen to be clean. Where it is not, they stay and end by themselves.
        # They stay as well when an `otto` of this test was cut short.
        last = _link_attempt(tmp_path / "repair", target, ["link", "repair", link_id])
        assert last.rc == 0, last.diag
        _assert_tap_unimpaired(tap_qdisc(), "the TAP is not clean after the repair")
        if not cut_short:
            run_probe("test1", lambda h: guard_safety.cancel(h, BUSYBOX_TAP_NETDEV, *_TAP_HOOKS))
        # The guest is the thing the guard protects; prove it still answers.
        assert "GUEST-REACHABLE" in busybox_probe_text("echo GUEST-REACHABLE"), (
            f"{busybox_chaos_bed.element}: unreachable after the guest arm"
        )
