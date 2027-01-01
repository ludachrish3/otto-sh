"""Routing regression tests for ``scripts/lab_health.py``.

Guards the os_type-literal rot exposed when commit 41cf70c renamed the lab
data's console hosts from ``os_type: "embedded"`` to ``os_type: "zephyr"``: the
health probe kept routing only ``os_type == "embedded"`` to the console check,
so every Zephyr host fell into the SSH check and crashed on the missing
``creds`` key. The contract under test is reach-path, not a literal: a host
without its own ``creds`` must be probed via the hop/console path, never the
direct-SSH path.

The BusyBox bed widened that contract without changing its nature — the reach
path is still read off the entry's shape, but a hop now outranks creds. Those
guests are ``os_type: "unix"`` WITH their own root login, yet their ``ip`` is
``127.0.0.1`` on their hop, so an SSH probe would silently interrogate whatever
machine runs this script and report a healthy bed no matter what the guests are
doing.
"""

import shlex
import socket
import socketserver
import subprocess
import sys
import threading
import time
from typing import ClassVar

import pytest

from scripts import lab_health
from scripts.lab_health import (
    _CONSOLE_STATE_PROBE,
    CONSOLE_PROBE,
    DEFAULT_HOSTS,
    _hop_index,
    _host_id,
    _load_hosts,
    _print_report,
)
from tests._fixtures.kmodcov_guests import GUESTS
from tests._fixtures.labdata import flat_hosts
from tests._fixtures.loopback_servers import closed_port

pytestmark = pytest.mark.interpreter_agnostic

_MODULE_GLOB = "bed-guest-*.service"


def _show(*, load="loaded", enabled="disabled", active="inactive", invocation="") -> str:
    """What ``systemctl show`` prints of one module guest's unit, in the order it is asked."""
    return (
        f"LoadState={load}\nUnitFileState={enabled}\nActiveState={active}\nNRestarts=0\n"
        f"InvocationID={invocation}"
    )


def _is_module_unit_read(cmd: str) -> bool:
    return cmd.startswith("systemctl show ") and "bed-guest-ubumod" in cmd


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"element": "test1"}, "test1"),
        ({"element": "bb", "board": "Qemu", "slot": 0}, "bb-qemu-0"),
        ({"element": "Edge Node", "board": "line", "slot": 3}, "edge-node-line-3"),
        # the element's ``id`` is data and never part of the host id
        ({"element": "bb", "element_id": 7, "board": "q", "slot": 1}, "bb-q-1"),
    ],
)
def test_host_id_is_make_host_id(entry, expected):
    """The hop index keys hosts by the id otto composes — one format, one source."""
    from otto.host.remote_host import make_host_id

    assert _host_id(entry) == expected
    assert _host_id(entry) == make_host_id(entry["element"], entry.get("board"), entry.get("slot"))


def test_the_ssh_login_prefers_vagrant_and_unwraps_its_wrapped_password():
    """otto's reader wraps each password; the sshpass command gets the chosen one's text."""
    from pydantic import SecretStr

    creds = [
        {"login": "root", "password": SecretStr("r00t")},
        {"login": "vagrant", "password": SecretStr("vagr4nt")},
    ]
    assert lab_health._ssh_user_pass(creds) == ("vagrant", "vagr4nt")
    assert lab_health._ssh_user_pass(creds[:1]) == ("root", "r00t")


def _route_probes(monkeypatch):
    """Run ``_print_report`` over the real lab data with both probes stubbed,
    recording which host each probe was asked to handle."""
    hosts = _load_hosts(DEFAULT_HOSTS)
    hops = _hop_index(hosts)
    seen: dict[str, list[str]] = {"unix": [], "embedded": [], "hopped": []}

    def fake_unix(host):
        seen["unix"].append(host["element"])
        return {"ok": True, "status": "up", "info": ""}

    def fake_embedded(host, hops):
        seen["embedded"].append(host["element"])
        return {"ok": True, "status": "up", "info": ""}

    def fake_hopped(host, hops):
        seen["hopped"].append(host["element"])
        return {"ok": True, "status": "up", "info": ""}

    monkeypatch.setattr(lab_health, "_check_unix", fake_unix)
    monkeypatch.setattr(lab_health, "_check_embedded", fake_embedded)
    monkeypatch.setattr(lab_health, "_check_hopped_unix", fake_hopped)
    monkeypatch.setattr(
        lab_health,
        "_check_console",
        lambda host, hops, *, logout: {"ok": True, "status": "AT-LOGIN", "info": ""},
    )
    _print_report(hosts, hops)
    return hosts, seen


def test_no_credless_host_is_sent_to_the_ssh_probe(monkeypatch):
    """The SSH probe dereferences ``host['creds']``; routing a credential-less
    host there is exactly the 41cf70c crash. Such hosts must use the console
    probe instead."""
    hosts, seen = _route_probes(monkeypatch)
    assert any("creds" not in h for h in hosts), (
        "fixture sanity: expected some credential-less hosts in the lab data — "
        "with none, every assertion below is skipped and this guard cannot fail"
    )
    for host in hosts:
        if "creds" not in host:
            assert host["element"] not in seen["unix"], (
                f"{host['element']} (os_type={host.get('os_type')!r}) was routed to "
                "the SSH probe but carries no creds"
            )
            assert host["element"] in seen["embedded"]


def test_zephyr_hosts_route_to_console_probe(monkeypatch):
    hosts, seen = _route_probes(monkeypatch)
    zephyr = [h["element"] for h in hosts if h.get("os_type") == "zephyr"]
    assert zephyr, "fixture sanity: expected some zephyr hosts in the lab data"
    assert set(zephyr) <= set(seen["embedded"])
    assert not (set(zephyr) & set(seen["unix"]))


def test_unix_hosts_route_to_ssh_probe(monkeypatch):
    """Creds AND no hop is the direct-SSH shape. The `not h.get("hop")` half
    arrived with the BusyBox bed: those guests are ``os_type: "unix"`` and carry
    their own creds, but their ``ip`` is their hop's loopback, so the SSH path
    would probe the machine running this script. They are pinned to the console
    path by the companion assertion below, not merely excluded from this one."""
    hosts, seen = _route_probes(monkeypatch)
    ssh_hosts = {h["element"] for h in hosts if "creds" in h and not h.get("hop")}
    assert ssh_hosts, "fixture sanity: expected some credentialed hopless unix hosts"
    assert ssh_hosts <= set(seen["unix"])
    assert not (ssh_hosts & set(seen["embedded"]))

    hop_fronted = {
        h["element"]
        for h in hosts
        if "creds" in h and h.get("hop") and not lab_health._is_hopped_unix(h)
    }
    assert hop_fronted, (
        "fixture sanity: expected cred-carrying hop-fronted guests (the BusyBox "
        "bed) in the lab data — with none, the routing half this test guards is "
        "never exercised"
    )
    assert hop_fronted <= set(seen["embedded"])
    assert not (hop_fronted & set(seen["unix"]))


def test_a_cred_carrying_guest_behind_a_hop_is_probed_via_the_hop(monkeypatch):
    """bb guests have creds AND a hop, so routing must take the console path.

    Their addresses live on a /30 that exists only on the hop's own TAP, so
    ``_is_ssh_host`` treating them as ordinary Unix hosts would aim ssh at an
    address the machine running this script cannot reach at all.

    The entry declares NO ``telnet_options``, exactly as the committed bed
    entries do since the guests moved onto real NICs — so this also covers the
    default-23 branch of the port lookup, which is the branch the whole BusyBox
    bed now depends on. (Port HONORING is pinned separately, by the ARM serial
    console's 2323 in
    ``test_check_embedded_appends_creds_only_for_a_guest_that_has_its_own``.)
    """
    guest = {
        "ip": "198.51.100.1",
        "element": "bb1161",
        "os_type": "unix",
        "hop": "test1",
        "creds": [{"login": "root", "password": "otto"}],
    }
    assert lab_health._is_ssh_host(guest) is False
    hop = {
        "ip": "10.10.200.11",
        "element": "test1",
        "creds": [{"login": "vagrant", "password": "vagrant"}],
    }
    assert lab_health._is_ssh_host(hop) is True

    seen = {}

    def fake_run_ssh(ip, user, password, cmd, timeout=25.0):
        seen["ip"] = ip
        seen["cmd"] = cmd
        return 0, "OK login", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_run_ssh)
    res = lab_health._check_embedded(guest, {"test1": hop})
    assert seen["ip"] == "10.10.200.11"  # probed FROM the hop
    assert " 198.51.100.1 23 " in seen["cmd"]  # the guest's own address, on :23
    assert res == {"ok": True, "status": "up", "info": "login prompt"}


def test_the_console_probe_reports_a_login_prompt_as_ok():
    """Drive the real probe script against a scripted telnet-ish server.

    The fake serves what a BusyBox guest's telnetd actually answers with — an
    IAC option negotiation byte run followed by the login banner — so the probe
    is exercised end to end, script text included, rather than through a stub
    of its own output.
    """
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        conn, _ = srv.accept()
        with conn:
            conn.recv(64)
            conn.sendall(b"\xff\xfd\x18bb1161 login: ")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        proc = subprocess.run(
            [sys.executable, "-c", CONSOLE_PROBE, "127.0.0.1", str(port)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        # Bounded: the server has already answered by the time the probe exits,
        # so this only reaps the thread — it is not a wait FOR the answer.
        thread.join(timeout=5)
    finally:
        srv.close()
    assert proc.stdout.strip() == "OK login"


def test_restart_units_include_the_busybox_bed(monkeypatch):
    """``make qemu-restart`` is the bed's recovery command; a glob naming only
    the zephyr units would restart nothing at all on test1."""
    captured = {}

    def fake_run_ssh(ip, user, password, cmd, timeout=25.0):
        captured["cmd"] = cmd
        return 0, "", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_run_ssh)
    hosts = [
        {
            "ip": "10.10.200.11",
            "element": "test1",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        },
        {
            "ip": "127.0.0.1",
            "element": "bb1161",
            "hop": "test1",
            "creds": [{"login": "root", "password": "otto"}],
        },
    ]
    rc = lab_health._restart_qemu(hosts, lab_health._hop_index(hosts))
    assert rc == 0
    assert "busybox-qemu-*.service" in captured["cmd"]
    assert "zephyr-qemu-*.service" in captured["cmd"]


# ---------------------------------------------------------------------------
# Authenticated uptime (spec §6 amendment)
#
# "OK login" is a real answer, but a thin one: it says a telnetd is listening
# and got as far as printing a prompt. It cannot distinguish a guest that has
# been serving that prompt happily for a day from one that panicked and was
# restarted by systemd forty seconds ago, and that restart loop is the failure
# mode the bed actually has (``Restart=always``, because a guest panic exits
# qemu with status 0 under ``-no-reboot``). The BusyBox entries carry their own
# root creds, so the probe can log in and read ``/proc/uptime`` — the same
# number the Zephyr consoles report, arriving through a different door.
#
# The Zephyr consoles carry NO creds of their own (they borrow the hop's), and
# that absence is what keeps them on the two-argument call. This is the half of
# the change with something to lose: the console probe is one script shared by
# both families, and a login attempt against a Zephyr shell would type a
# username into it. The tests below pin both directions — the bb shape gets
# creds appended, the Zephyr shape gets a command byte-identical to the one it
# got before this existed.
# ---------------------------------------------------------------------------


def _scripted_console(script, *, hold=False):
    """Serve one connection through *script*; return (port, server, thread, tail).

    *script* is a list of steps: a ``bytes`` step is written to the client, and
    ``None`` means "read whatever the client says next and discard it". That
    covers every console shape these tests need — banner, credential challenge,
    prompt, command echo — without a second fake server per case.

    *hold* keeps the connection open after the script runs out instead of
    closing it, which is what makes *tail* collectable — and it costs real
    seconds, so it is opt-in. A probe reading from a held-open silent socket
    has no way to know the conversation is over and waits out its whole budget;
    against a server that closes, the same read ends on EOF immediately. Two of
    the tests below want the first (a console that goes quiet IS the wedge they
    describe) and the rest only want their script delivered, so the default is
    to close. Measured on this file: the credential-less Zephyr case ran 5.25 s
    held open and 1.2 s closed, for an assertion that never looked at *tail*.

    *tail* is a ``bytearray`` collecting everything the probe says AFTER the
    script runs out, up to the moment it hangs up (empty unless *hold*). That is the observable the
    refusal guard needs: what the probe must not do at a console that never
    gave it a shell is TYPE AT IT, and typing is not visible in the probe's
    stdout — a bad-credential console produces "OK login" whether the probe
    stopped at the refusal or barrelled on and issued a command into the login
    prompt. Reading the wire, not the verdict, is what tells those two apart
    (measured: with only the stdout assertion, deleting the refusal guard
    outright left all eleven tests green).
    """
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    tail = bytearray()

    def serve():
        # One try around the whole conversation: any OSError here means the
        # probe hung up, which is a normal end for every script below and never
        # something a test asserts on. Per-step handlers would say the same
        # thing five times (and trip PERF203).
        try:
            conn, _ = srv.accept()
            with conn:
                for step in script:
                    if step is None:
                        conn.recv(256)
                    else:
                        conn.sendall(step)
                if not hold:
                    return
                # Hold the connection open until the probe hangs up, recording
                # whatever else it says. Closing instead hands the probe an EOF
                # it reads as "the console stopped talking" — a different
                # stimulus from a console that stays up and says nothing, which
                # is what the callers passing hold=True are asking about.
                while True:
                    chunk = conn.recv(256)
                    if not chunk:
                        return
                    tail.extend(chunk)
        except OSError:
            return

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return port, srv, thread, tail


def _run_probe(port, *creds, timeout=60):
    """Drive the real ``CONSOLE_PROBE`` script as a subprocess, as the hop does."""
    proc = subprocess.run(
        [sys.executable, "-c", CONSOLE_PROBE, "127.0.0.1", str(port), *creds],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.stdout.strip()


def test_an_authenticated_console_probe_reports_the_guests_own_uptime():
    """Given creds, the probe logs in and reads ``/proc/uptime``.

    The scripted server is a BusyBox guest's actual login sequence: option
    negotiation, a login banner, a ``Password:`` challenge, the ash banner and
    prompt, then the two-float ``/proc/uptime`` line echoed after the command.
    ``12.345`` seconds is 12345 ms, which is the number ``_check_embedded``
    then renders as ``up 12s`` — so this pins the whole chain, not just the
    regex.
    """
    port, srv, thread, _tail = _scripted_console(
        [
            b"\xff\xfd\x18bb1161 login: ",
            None,  # the username
            b"\r\nPassword: ",
            None,  # the password
            b"\r\n\r\nBusyBox v1.35.0 built-in shell (ash)\r\n\r\n~ # ",
            None,  # `cat /proc/uptime`
            b"cat /proc/uptime\r\n12.345 98.765\r\n~ # ",
        ]
    )
    try:
        out = _run_probe(port, "root", "otto")
        thread.join(timeout=5)
    finally:
        srv.close()
    assert out == "OK 12345"


def test_a_console_that_never_challenges_for_a_password_gets_no_password():
    """A login that stalls degrades to the unauthenticated sighting — quietly.

    A guest whose telnetd answers ``login:`` and then goes silent is alive and
    reachable, which is exactly what ``OK login`` has always meant. Reporting it
    as WEDGED or DOWN because the *new* half of the probe could not finish would
    turn a working guest into a false alarm and make this amendment a regression
    for every case it cannot improve.

    The second assertion is the one that can fail. ``OK login`` is reached by
    more than one route — a read that times out, a read that hits EOF, and (if
    the timeout arm ever stopped reporting "nothing happened") a read that
    wrongly claims it saw the challenge — and all of them print the same word.
    What separates them is whether the probe went on to TYPE THE PASSWORD at a
    console that never asked for one. Positive control (2026-08-21): making
    ``read_until``'s recv-timeout arm return a match instead of ``None`` leaves
    the verdict assertion green and reds this one with ``b'otto\\r\\n'`` — a
    credential emitted onto a console that never challenged for it.

    Mutate the RECV-TIMEOUT arm, not the deadline check above it. A silent
    peer never gets as far as ``left <= 0``: ``recv`` blocks for the whole
    remaining budget and raises, so the ``except`` is the arm this scenario
    actually runs. Mutating the deadline check instead leaves all eleven tests
    green and looks like a hole in this guard — it is a hole in the mutation.

    ``hold=True`` is load-bearing for that: the server stays up and silent (a
    wedged guest holds its socket open, it does not close it), so the tail
    records anything the probe says next. The short step budget only shortens
    the wait — see the argv[5] note in ``CONSOLE_PROBE``.
    """
    port, srv, thread, tail = _scripted_console([b"\xff\xfd\x18bb1161 login: ", None], hold=True)
    try:
        out = _run_probe(port, "root", "otto", "1.5")
        thread.join(timeout=5)
    finally:
        srv.close()
    assert out == "OK login"
    assert bytes(tail) == b"", (
        f"the probe sent {bytes(tail)!r} to a console that never challenged for a "
        "password — the credential went onto the wire on the strength of a read "
        "that returned nothing"
    )


@pytest.mark.parametrize(
    "announcement",
    [
        pytest.param(b"\r\nLogin incorrect\r\nbb1161 login: ", id="incorrect_then_reprompt"),
        pytest.param(b"\r\nbb1161 login: ", id="bare_reprompt"),
    ],
)
def test_a_refused_login_is_reported_as_refused_and_never_typed_at(announcement):
    """``Login incorrect`` is a live console, and it is a BROKEN CREDENTIAL BAKE.

    Two claims, and they fail for different reasons.

    The VERDICT is ``OK refused`` — spec §6's requirement that a bad
    ``/etc/shadow`` in an image fail ``vm-health`` by name rather than surface
    later as the first bed test's login failure. The creds this probe types are
    the ones committed in the guest's own lab entry, so a refusal is not an
    ambiguous sighting: the image and the lab data disagree, deterministically,
    and no amount of waiting will change it. That is what separates it from the
    silent console two tests below, which keeps ``OK login``. Positive control
    (2026-08-21): restoring the collapsed branch (``if hit != b"#": print("OK
    login")``) reds both parameters here, and ONLY here — every other test in
    this file stays green, which is exactly the hole this closes.

    Both announcement shapes are driven because the probe watches for two
    needles: BusyBox's ``Login incorrect`` and the bare re-prompt a console can
    answer with instead. A guard that only ever saw the first would leave the
    second needle unpinned and free to be deleted.

    The WIRE is the subtler half and is still asserted, because a correct
    verdict does not prove the probe behaved: ``cat /proc/uptime`` typed at a
    ``login:`` prompt is a bogus username and the ``exit`` after it a bogus
    password, i.e. this probe manufacturing failed-login records on a device it
    was only asked to look at. Positive control (2026-08-21), chosen so it
    separates the two claims: issuing the uptime command BEFORE reading the
    refusal needle — the optimistic-pipelining shape a refactor would reach for
    — leaves the verdict assertion green and reds this one with
    ``b'cat /proc/uptime\\r\\n'``.
    """
    port, srv, thread, tail = _scripted_console(
        [
            b"\xff\xfd\x18bb1161 login: ",
            None,
            b"\r\nPassword: ",
            None,
            announcement,
        ],
        hold=True,  # `tail` is the second assertion; without this there is nothing to collect
    )
    try:
        out = _run_probe(port, "root", "wrong")
        thread.join(timeout=5)
    finally:
        srv.close()
    assert out == "OK refused", (
        f"a console that refused the entry's own committed creds reported {out!r} — "
        "a broken credential bake must not read as the benign unauthenticated state"
    )
    assert bytes(tail) == b"", (
        f"the probe kept typing at a console that refused its login: {bytes(tail)!r}"
    )


def test_a_console_silent_after_the_password_keeps_the_login_fallback():
    """The other half of the refusal split, and the one with something to lose.

    A guest that challenges for a password, takes it, and then says nothing has
    told this probe nothing about its credentials: the shell may be slow, the
    console may be wedged, the read budget may simply be short. Reporting that
    as ``BAD-CREDS`` would invent a broken image bake out of a timeout — the
    false alarm the spec's own wording guards against by keeping the
    unauthenticated fallback for every unanswered login.

    So this is the discriminator for the branch above: it is the case a
    verdict split done carelessly (``if hit != b"#": print("OK refused")``)
    gets wrong, and it reds under exactly that mutation while the refusal test
    stays green.

    ``hold=True`` is load-bearing — a wedged guest holds its socket open rather
    than closing it, and closing would hand the probe an EOF, a different
    stimulus. The short step budget only shortens the wait (see the argv[5]
    note in ``CONSOLE_PROBE``).
    """
    port, srv, thread, _tail = _scripted_console(
        [
            b"\xff\xfd\x18bb1161 login: ",
            None,
            b"\r\nPassword: ",
            None,
        ],
        hold=True,
    )
    try:
        out = _run_probe(port, "root", "otto", "1.5")
        thread.join(timeout=5)
    finally:
        srv.close()
    assert out == "OK login", (
        f"a console that went quiet after the password reported {out!r} — silence is "
        "not a credential verdict, and calling it one turns a slow guest into a false "
        "alarm about its image"
    )


def test_the_zephyr_uptime_path_is_unchanged_without_creds():
    """Two arguments, ``kernel uptime``, ``Uptime: N ms`` — exactly as before.

    This is the byte-identical half. The Zephyr consoles reach the same script
    the BusyBox guests do; if the login branch ever ran for them it would type
    a username at a shell that has no login to offer.
    """
    port, srv, thread, _tail = _scripted_console([b"\r\nUptime: 140860 ms\r\nuart:~$ "])
    try:
        out = _run_probe(port)
        thread.join(timeout=5)
    finally:
        srv.close()
    assert out == "OK 140860"


def test_check_embedded_appends_creds_only_for_a_guest_that_has_its_own(monkeypatch):
    """The routing half: creds on the ENTRY are what select the login branch.

    A Zephyr console has none (it borrows its hop's), so its probe command must
    carry exactly two arguments after the script — the shape it had before this
    amendment. A BusyBox guest has its own root login, so its command carries
    four. Asserted on the command text, because that string is the entire
    interface between ``_check_embedded`` and the script running on the hop.
    """
    hop = {
        "ip": "10.10.200.11",
        "element": "test1",
        "creds": [{"login": "vagrant", "password": "vagrant"}],
    }
    hops = {"test1": hop, "test4": hop}
    captured = {}

    def fake_run_ssh(ip, user, password, cmd, timeout=25.0):
        captured["cmd"] = cmd
        captured["timeout"] = timeout
        return 0, "OK login", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_run_ssh)

    lab_health._check_embedded(
        {
            "ip": "198.51.100.1",
            "element": "bb1161",
            "hop": "test1",
            "creds": [{"login": "root", "password": "otto"}],
        },
        hops,
    )
    bb_tail = captured["cmd"].split(" 198.51.100.1 ", 1)[1]
    assert bb_tail == "23 root otto", f"BusyBox guest probe did not carry its creds: {bb_tail!r}"
    # The login path's four bounded reads can spend 30 s, so it must be given
    # more than `_run_ssh`'s 25 s default — otherwise ssh times out first and a
    # guest that is merely slow is reported as HOP-FAIL, the loudest verdict
    # for the mildest fault. Nothing else observes this wiring: drop the kwarg
    # and every other test here stays green while the false alarm only ever
    # appears against a live bed. Assert the value, not just "not the default",
    # so the constant and the budgets it is sized against move together.
    assert captured["timeout"] == 45.0, (
        f"login probe was given {captured['timeout']}s of ssh — its own reads can "
        "spend 30s, so anything at or below the 25s default reports HOP-FAIL for a "
        "slow-but-healthy guest"
    )

    lab_health._check_embedded(
        {
            "ip": "192.0.2.1",
            "element": "zephyr37_fat",
            "hop": "test4",
            "telnet_options": {"port": 2323},
        },
        hops,
    )
    zephyr_tail = captured["cmd"].split(" 192.0.2.1 ", 1)[1]
    assert zephyr_tail == "2323", (
        f"credential-less Zephyr console was handed a login: {zephyr_tail!r}"
    )
    # ...and is still called with no timeout of its own, so it keeps `_run_ssh`'s
    # default. The byte-identical claim covers the budget too, not just the argv.
    assert captured["timeout"] == 25.0, (
        f"the Zephyr console call grew a timeout of its own ({captured['timeout']}s); "
        "nothing about that path got slower"
    )


def _bb_entry(element="bb1161", ip="198.51.100.1"):
    return {
        "ip": ip,
        "element": element,
        "hop": "test1",
        "creds": [{"login": "root", "password": "otto"}],
    }


_HOP = {
    "ip": "10.10.200.11",
    "element": "test1",
    "creds": [{"login": "vagrant", "password": "vagrant"}],
}


def test_a_refused_verdict_becomes_a_not_ok_row_and_a_login_verdict_does_not(monkeypatch):
    """The mapping half of the credential-bake contract.

    ``OK refused`` and ``OK login`` differ by one word on the wire and by
    everything in the report: the first must make ``vm-health`` fail and name
    what to look at, the second must stay a healthy row. Both directions are
    asserted here because the failure this closes was the two collapsing into
    one — pinning only the new branch would leave a fix that reds the whole bed
    on every slow login looking correct.

    The info string is asserted for the LOGIN NAME, not just for not-ok: the
    row has to tell an operator which credential the image disagrees with, and
    "some guest is unhappy" is what the probe already said before this existed.
    """
    verdicts = iter(["OK refused", "OK login"])

    def fake_run_ssh(ip, user, password, cmd, timeout=25.0):
        return 0, next(verdicts), ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_run_ssh)

    refused = lab_health._check_embedded(_bb_entry(), {"test1": _HOP})
    assert refused["ok"] is False, (
        f"a console that refused the guest's committed creds reported {refused!r} — "
        "vm-health stays green and the broken bake surfaces as the first bed test's "
        "login failure, which is the outcome spec §6 exists to prevent"
    )
    assert refused["status"] == "BAD-CREDS", refused
    assert "root" in refused["info"], (
        f"the failing row does not name the login that was refused: {refused['info']!r}"
    )

    silent = lab_health._check_embedded(_bb_entry(), {"test1": _HOP})
    assert silent == {"ok": True, "status": "up", "info": "login prompt"}, (
        f"the unauthenticated fallback changed: {silent!r} — an unanswered login is a "
        "sighting, not a verdict about the image"
    )


def test_a_refused_guest_fails_the_whole_report_by_name(monkeypatch, capsys):
    """End to end over the real lab data: the exit status and the named row.

    ``vm-health`` is ``_print_report``'s return value (``main`` turns False into
    exit 1), so "fails vm-health by name" is two observations — the run is not
    green, and the table says which guest and why. Neither is visible from
    ``_check_embedded`` alone: an ``ok: False`` that some later aggregation
    swallowed would satisfy the unit test above and still ship a green bed.

    The stub answers by SHAPE, not by element: only an entry carrying its own
    creds gets the four-argument login probe, so only those commands can come
    back refused. The Zephyr consoles keep their uptime, the Unix VMs their
    stubbed clock — so what turns the report red is the bb rows and nothing
    else.
    """

    def fake_run_ssh(ip, user, password, cmd, timeout=25.0):
        return (0, "OK refused", "") if cmd.endswith(" root otto") else (0, "OK 140860", "")

    monkeypatch.setattr(lab_health, "_run_ssh", fake_run_ssh)
    monkeypatch.setattr(
        lab_health, "_check_unix", lambda host: {"ok": True, "status": "up", "info": ""}
    )

    hosts = _load_hosts(DEFAULT_HOSTS)
    hops = _hop_index(hosts)
    ok = _print_report(hosts, hops)
    table = capsys.readouterr().out

    assert ok is False, "a bed guest refusing its own committed creds left vm-health green"
    named = [
        line
        for line in table.splitlines()
        if "BAD-CREDS" in line and line.split()[0].startswith("bb")
    ]
    assert len(named) == 5, (
        f"the refusal did not surface as a named row per guest: {named!r}\n{table}"
    )
    assert all("root login refused" in line for line in named), named


# ---------------------------------------------------------------------------
# console_options (spec 2026-09-24 §7 / console-term)
#
# A host whose term is "console" carries console_options (server + port)
# instead of telnet_options: it dials the console-term's own telnet server
# (the zephyr hop, on the loopback port the ARM QEMU unit now binds to)
# rather than the guest's own address. The lab data migration to
# term: "console" is a later task (#14); until then _check_embedded must
# handle BOTH shapes, so this pins the new one without disturbing the
# telnet_options path pinned above.
# ---------------------------------------------------------------------------


def test_embedded_probe_dials_the_console_server_port_when_console_options_are_declared(
    monkeypatch,
):
    """``console_options`` routes the probe through ITS OWN server/port, not the
    guest's address — the console-term reaches the guest via the zephyr hop's
    own loopback telnet listener, not by dialing the guest directly."""
    from scripts import lab_health

    seen = {}

    def fake_ssh(ip, user, password, remote_cmd, timeout=25.0):
        seen["ip"], seen["cmd"] = ip, remote_cmd
        return 0, "OK 1234", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_ssh)
    # `hop` is deliberately a THIRD host (test9), distinct from the console
    # server (test4): the console path must dial the server named in
    # `console_options`, never the entry's own `hop`, and a real host dict
    # with both pointing the same place (test4 == test4) would let a mutant
    # such as `hops.get(host.get("hop") or console["server"])` pass unnoticed.
    host = {
        "element": "zephyr37_nofs",
        "ip": "192.0.2.37",
        "os_type": "zephyr",
        "hop": "test9",
        "console_options": {"server": "test4", "port": 2325},
    }
    hops = {
        "test4": {
            "element": "test4",
            "ip": "10.10.200.14",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        },
        "test9": {
            "element": "test9",
            "ip": "10.10.200.19",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        },
    }
    res = lab_health._check_embedded(host, hops)
    assert res["ok"]
    assert seen["ip"] == "10.10.200.14"
    assert "127.0.0.1 2325" in seen["cmd"]
    assert "192.0.2.37" not in seen["cmd"], (
        f"the guest's own address leaked into the console probe: {seen['cmd']!r}"
    )


def test_a_creds_carrying_console_host_keeps_the_telnet_options_probe(monkeypatch):
    """``console_options`` alone must NOT take over a host that also has its own
    creds — the bb1350 shape Task 14 adds. bb1350 keeps `creds` + `hop: test1`
    (its in-guest telnetd is still its primary reach path) and separately
    grows `console_options` pointing at its ttyS1 serial getty; Task 15 adds
    a console row for it IN ADDITION to this one. If this probe silently
    switched to the console path once console_options showed up, the
    authenticated `/proc/uptime` read (and the in-guest telnetd check
    entirely) would be lost with no sign of it — the console UART0 getty was
    long past its login prompt by the time the probe connects (QEMU's
    `nowait` discards anything printed before the client attaches), so the
    swapped-in probe would report a false ``up`` instead."""
    from scripts import lab_health

    seen = {}

    def fake_ssh(ip, user, password, remote_cmd, timeout=25.0):
        seen["ip"], seen["cmd"] = ip, remote_cmd
        return 0, "OK login", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_ssh)
    host = {
        "element": "bb1350",
        "ip": "198.51.100.17",
        "os_type": "unix",
        "hop": "test1",
        "creds": [{"login": "root", "password": "otto"}],
        "console_options": {"server": "test1", "port": 2450},
    }
    hops = {
        "test1": {
            "element": "test1",
            "ip": "10.10.200.11",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
        }
    }
    res = lab_health._check_embedded(host, hops)
    assert res["ok"]
    assert seen["ip"] == "10.10.200.11"
    assert "198.51.100.17 23" in seen["cmd"], (
        f"a creds-carrying console host was probed on the console path instead of "
        f"its own telnetd: {seen['cmd']!r}"
    )
    assert seen["cmd"].endswith(" root otto"), (
        f"the login branch's own creds did not survive: {seen['cmd']!r}"
    )


# ---------------------------------------------------------------------------
# The console-state probe (spec 2026-09-24, "health probe")
#
# Every entry that offers `console` in its term menu gets one extra row: the
# state its serial console is in right now, read the way otto's ConsoleClient
# reads it (nudge CR, classify the ANSI-stripped tail). `--logout-consoles`
# additionally runs the bounded reset on lines left logged in.
# ---------------------------------------------------------------------------


class _Console(socketserver.BaseRequestHandler):
    reply: bytes = b""
    close_at_once: bool = False

    def handle(self):
        if self.close_at_once:
            return
        self.request.settimeout(2)
        try:
            while True:
                data = self.request.recv(64)
                if not data:
                    return
                if b"\r" in data and self.reply:
                    self.request.sendall(self.reply)
        except OSError:
            return


def _serve(reply: bytes, close_at_once: bool = False):
    handler = type("H", (_Console,), {"reply": reply, "close_at_once": close_at_once})
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _probe(port: int, *extra: str) -> str:
    out = subprocess.run(
        [sys.executable, "-c", _CONSOLE_STATE_PROBE, "127.0.0.1", str(port), "1.0", *extra],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return out.stdout.strip()


@pytest.mark.parametrize(
    ("reply", "close_at_once", "expected"),
    [
        (b"\r\ntest2 login: ", False, "AT-LOGIN"),
        (b"Password: ", False, "AT-PASSWORD"),
        (b"\r\ntest@test2:~$ ", False, "LOGGED-IN"),
        (b"", False, "SILENT"),
        (b"", True, "BUSY"),
    ],
)
def test_console_probe_script_classifies_each_state(reply, close_at_once, expected):
    srv = _serve(reply, close_at_once)
    try:
        assert _probe(srv.server_address[1]) == expected
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        # A getty that paints its banner in colour: the ANSI has to go before
        # the tail is classified, or `login: ?$` never matches.
        (b"\r\n\x1b[1mtest2\x1b[0m login: \x1b[0m", "AT-LOGIN"),
        # A prompt followed by stray line ends is still that prompt.
        (b"\r\ntest2 login: \r\n", "AT-LOGIN"),
        # A MOTD's "Last login:" mid-buffer is not a login prompt: only the tail decides.
        (b"Last login: Mon\r\n# ", "LOGGED-IN"),
        # Zephyr's shell prompt: bytes, no prompt of either kind.
        (b"\r\nuart:~$ ", "LOGGED-IN"),
    ],
)
def test_console_probe_classifies_the_stripped_tail(reply, expected):
    srv = _serve(reply)
    try:
        assert _probe(srv.server_address[1]) == expected
    finally:
        srv.shutdown()
        srv.server_close()


def test_console_probe_reports_a_refused_connect():
    with closed_port() as port:  # bound, never listening, held through the dial
        assert _probe(port).startswith("CONNFAIL")


def test_console_probe_reset_ends_a_shell():
    # A shell that answers Ctrl-C/Ctrl-D/CR with a login prompt.
    class _Shell(_Console):
        def handle(self):
            self.request.settimeout(2)
            seen = b""
            while True:
                data = self.request.recv(64)
                if not data:
                    return
                seen += data
                self.request.sendall(
                    b"\r\ntest2 login: " if b"\x04" in seen else b"\r\ntest@test2:~$ "
                )

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Shell)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert _probe(srv.server_address[1], "reset").splitlines()[-1] == "RESET-OK"
    finally:
        srv.shutdown()
        srv.server_close()


class _RecordingConsole:
    """One connection: answer each write with ``respond(everything_seen)``; record every byte."""

    def __init__(self, respond, idle=5.0):
        self.respond = respond
        self.idle = idle
        self.received = bytearray()
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            conn, _ = self.srv.accept()
            with conn:
                conn.settimeout(self.idle)
                while True:
                    chunk = conn.recv(64)
                    if not chunk:
                        return
                    self.received.extend(chunk)
                    reply = self.respond(bytes(self.received))
                    if reply:
                        conn.sendall(reply)
        except OSError:
            return

    def close(self):
        self.thread.join(timeout=5)
        self.srv.close()


def test_reset_sends_ctrl_c_ctrl_d_cr_in_order_and_stops_at_the_first_login_prompt():
    """One round is enough when the first Ctrl-D ends the shell: the probe must
    not keep typing at a line that is already back at ``login:``."""

    def shell(seen):
        return b"\r\ntest2 login: " if b"\x04" in seen else b"\r\nroot@test2:~# "

    con = _RecordingConsole(shell)
    try:
        out = _probe(con.port, "reset").splitlines()
    finally:
        con.close()
    assert out == ["LOGGED-IN", "RESET-OK"], out
    assert bytes(con.received) == b"\r" + b"\x03\x04\r", bytes(con.received)


def test_reset_writes_ctrl_d_apart_from_the_ctrl_c_whose_flush_would_eat_it():
    """A tty's ISIG handling of Ctrl-C flushes its input queue: a Ctrl-D that
    arrives in the same burst never reaches the shell (measured on test2's
    bash, where every burst round only redrew the prompt). The fake models
    it per received chunk, so a probe that sends the two together fails."""
    delivered = bytearray()
    consumed = [0]

    def tty(seen):
        chunk = seen[consumed[0] :]
        consumed[0] = len(seen)
        if b"\x03" in chunk:
            chunk = chunk[: chunk.index(b"\x03") + 1]
        delivered.extend(chunk)
        return b"\r\ntest2 login: " if b"\x04" in delivered else b"\r\ntest@test2:~$ "

    con = _RecordingConsole(tty)
    try:
        out = _probe(con.port, "reset").splitlines()
    finally:
        con.close()
    assert out == ["LOGGED-IN", "RESET-OK"], out


def test_reset_at_a_password_prompt_sends_only_ctrl_c():
    """At ``Password:`` the reset's first move is Ctrl-C: login(1) exits and
    getty respawns a clean prompt. It never types a password, and no Enter
    follows (an Enter would leave login(1)'s own retry prompt, which answers
    the next nudge with ``Password:``)."""

    def getty(seen):
        if seen.endswith(b"\x03"):
            return b"\r\r\nUbuntu test2 ttyV0\r\n\r\ntest2 login: "
        return b"Password: "

    con = _RecordingConsole(getty)
    try:
        out = _probe(con.port, "reset").splitlines()
    finally:
        con.close()
    assert out == ["AT-PASSWORD", "RESET-OK"], out
    assert bytes(con.received) == b"\r\x03", bytes(con.received)


def test_reset_at_a_password_prompt_does_not_stop_at_login_1s_retry_prompt():
    """Measured on the bed: an Enter at login(1)'s Password: lands at login(1)'s
    retry prompt, whose next nudge answers ``Password:`` again. The fake
    answers an Enter that way, so a probe that sends one reports a reset it
    did not do only if it stops there; Ctrl-C is the only way to getty."""

    def login1(seen):
        if seen.endswith(b"\x03"):
            return b"\r\r\nUbuntu test2 ttyV0\r\n\r\ntest2 login: "
        if seen == b"\r\r":
            return b"\r\nLogin incorrect\r\ntest2 login: "
        return b"\r\nPassword: "

    con = _RecordingConsole(login1)
    try:
        out = _probe(con.port, "reset").splitlines()
    finally:
        con.close()
    assert out == ["AT-PASSWORD", "RESET-OK"], out
    assert bytes(con.received) == b"\r\x03", "the password prompt got Ctrl-C, not Enter"


def test_reset_gives_up_after_three_rounds_and_quotes_the_tail():
    def stuck(seen):
        return b"\r\n(stuck)> "

    con = _RecordingConsole(stuck)
    try:
        out = _probe(con.port, "reset").splitlines()
    finally:
        con.close()
    assert out[0] == "LOGGED-IN"
    assert out[-1].startswith("RESET-FAILED"), out
    assert "(stuck)>" in out[-1]
    assert bytes(con.received) == b"\r" + b"\x03\x04\r" * 3, bytes(con.received)


def test_reset_is_never_attempted_on_a_line_already_at_login():
    con = _RecordingConsole(lambda seen: b"\r\ntest2 login: ")
    try:
        out = _probe(con.port, "reset").splitlines()
    finally:
        con.close()
    assert out == ["AT-LOGIN"], out
    assert bytes(con.received) == b"\r\r", "two nudges (the second confirms getty), no reset"


def test_reset_tells_login_1s_retry_prompt_from_gettys_and_ends_login_1():
    """login(1)'s own retry prompt looks like getty's but answers an Enter with
    Password: (an empty username). The confirming nudge sees that and the
    reset ends login(1) with Ctrl-C."""

    def login1(seen):
        if seen.endswith(b"\x03"):
            return b"\r\r\nUbuntu test2 ttyV0\r\n\r\ntest2 login: "
        if seen == b"\r":
            return b"\r\nLogin incorrect\r\ntest2 login: "
        return b"\r\nPassword: "

    con = _RecordingConsole(login1)
    try:
        out = _probe(con.port, "reset").splitlines()
    finally:
        con.close()
    assert out == ["AT-PASSWORD", "RESET-OK"], out
    assert bytes(con.received) == b"\r\r\x03", bytes(con.received)


def test_a_plain_health_probe_nudges_once():
    """Without ``reset`` the probe is read-only past its one Enter: a second
    Enter at login(1)'s retry prompt would move the line to Password:."""
    con = _RecordingConsole(lambda seen: b"\r\ntest2 login: ")
    try:
        out = _probe(con.port).splitlines()
    finally:
        con.close()
    assert out == ["AT-LOGIN"], out
    assert bytes(con.received) == b"\r"


class _ClosingSocket:
    """Wrap a real socket and record whether the probe closed it itself."""

    closed: ClassVar[list[bool]] = []

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def close(self):
        _ClosingSocket.closed.append(True)
        self._real.close()


@pytest.mark.parametrize(
    ("reply", "close_at_once", "extra"),
    [
        (b"\r\ntest2 login: ", False, []),
        (b"\r\n# ", False, []),
        (b"", False, []),
        (b"", True, []),
        (b"\r\n# ", False, ["reset"]),
    ],
    ids=["at-login", "logged-in", "silent", "busy", "failed-reset"],
)
def test_the_probe_closes_its_socket_on_every_path(
    monkeypatch, capsys, reply, close_at_once, extra
):
    """A serial console serves ONE client: a probe that leaves its socket to
    the interpreter's exit is a probe that can wedge the line if it ever runs
    longer than planned. Run the script in-process and watch ``close()``."""
    real_connect = socket.create_connection
    _ClosingSocket.closed = []
    monkeypatch.setattr(
        socket, "create_connection", lambda *a, **k: _ClosingSocket(real_connect(*a, **k))
    )
    srv = _serve(reply, close_at_once)
    monkeypatch.setattr(sys, "argv", ["-c", "127.0.0.1", str(srv.server_address[1]), "0.3", *extra])
    try:
        with pytest.raises(SystemExit):
            exec(compile(_CONSOLE_STATE_PROBE, "<probe>", "exec"), {"__name__": "__main__"})  # noqa: S102
    finally:
        srv.shutdown()
        srv.server_close()
    assert capsys.readouterr().out.strip()
    assert _ClosingSocket.closed == [True]


# -- _check_console ----------------------------------------------------------

# Sentinels that must never leave the entry they sit in.
_GUEST_PASSWORD = "s3cr3t-guest-pw"
_HOP_PASSWORD = "s3cr3t-hop-pw"


def _console_entry(*, creds: bool, element="test2", server="test1", port=4001):
    host = {
        "element": element,
        "ip": "10.10.200.12",
        "valid_terms": ["telnet", "ssh", "console"] if creds else ["console"],
        "console_options": {"server": server, "port": port},
    }
    if creds:
        host["creds"] = [{"login": "test", "password": _GUEST_PASSWORD}]
    return host


_SERVER = {
    "element": "test1",
    "ip": "10.10.200.11",
    "creds": [{"login": "vagrant", "password": _HOP_PASSWORD}],
}


def _fake_ssh(monkeypatch, out, rc=0, err=""):
    calls = []

    def fake(ip, user, password, cmd, timeout=25.0):
        calls.append({"ip": ip, "user": user, "cmd": cmd, "timeout": timeout})
        return rc, out, err

    monkeypatch.setattr(lab_health, "_run_ssh", fake)
    return calls


def test_check_console_dials_the_servers_loopback_port_from_the_server(monkeypatch):
    calls = _fake_ssh(monkeypatch, "AT-LOGIN")
    res = lab_health._check_console(_console_entry(creds=True), {"test1": _SERVER}, logout=False)
    assert res["ok"] is True
    assert res["status"] == "AT-LOGIN"
    (call,) = calls
    assert call["ip"] == "10.10.200.11"
    assert call["user"] == "vagrant"
    assert " 127.0.0.1 4001 " in call["cmd"] + " "
    assert not call["cmd"].rstrip().endswith("reset")


@pytest.mark.parametrize(
    ("out", "ok"),
    [
        ("AT-LOGIN", True),
        ("LOGGED-IN", False),
        ("AT-PASSWORD", False),
        ("SILENT", False),
        ("BUSY", False),
    ],
)
def test_check_console_is_healthy_only_at_login(monkeypatch, out, ok):
    _fake_ssh(monkeypatch, out)
    res = lab_health._check_console(_console_entry(creds=True), {"test1": _SERVER}, logout=False)
    assert res["ok"] is ok, res
    assert res["status"] == out


def test_logout_consoles_resets_a_console_that_logs_in(monkeypatch):
    """The Zephyr half -- never send the reset to a credential-less console --
    is ``test_check_console_refuses_a_credless_console_without_dialling``."""
    calls = _fake_ssh(monkeypatch, "LOGGED-IN\nRESET-OK")
    res = lab_health._check_console(_console_entry(creds=True), {"test1": _SERVER}, logout=True)
    assert calls[-1]["cmd"].rstrip().endswith("reset")
    assert res["ok"] is True
    assert res["status"] == "AT-LOGIN"
    assert "LOGGED-IN" in res["info"]


@pytest.mark.parametrize("creds", [None, []])
def test_an_empty_creds_list_reads_as_no_creds_at_every_routing_site(creds):
    """Routing and the console-row decision share one reading of ``creds``,
    so they cannot disagree about an entry: an empty list is no creds."""
    entry = _console_entry(creds=False, element="zephyr37_llext", port=2323)
    entry["valid_terms"] = ["ssh", "console"]
    if creds is not None:
        entry["creds"] = creds
    assert not lab_health._is_ssh_host(entry)
    assert not lab_health._is_hopped_unix({**entry, "hop": "test4"})
    assert lab_health.own_row_dials_console(entry)
    assert not lab_health._has_console_row(entry)


def test_reset_console_resets_one_console_through_the_server_among_the_hosts(monkeypatch):
    asked = []

    def check(host, hops, *, logout):
        asked.append((host, hops, logout))
        return {"ok": True}

    monkeypatch.setattr(lab_health, "_check_console", check)
    entry = _console_entry(creds=True)
    assert lab_health.reset_console(entry, [_SERVER, entry]) == {"ok": True}
    [(host, hops, logout)] = asked
    assert host is entry
    assert hops[lab_health._host_id(_SERVER)] is _SERVER
    assert logout is True


def test_check_console_refuses_a_credless_console_without_dialling(monkeypatch):
    """The never-Ctrl-D-a-Zephyr-shell guard is the routing decision itself:
    a credential-less console reaching the state probe is a routing defect, so
    it is refused before any SSH, reset or not."""
    calls = _fake_ssh(monkeypatch, "LOGGED-IN")
    zephyr = _console_entry(creds=False, element="zephyr37_llext", server="test1", port=2323)
    with pytest.raises(ValueError, match="zephyr37_llext"):
        lab_health._check_console(zephyr, {"test1": _SERVER}, logout=True)
    assert calls == []


def test_a_failed_reset_is_a_not_ok_row_that_keeps_the_state(monkeypatch):
    _fake_ssh(monkeypatch, "LOGGED-IN\nRESET-FAILED '(stuck)> '")
    res = lab_health._check_console(_console_entry(creds=True), {"test1": _SERVER}, logout=True)
    assert res["ok"] is False
    assert res["status"] == "LOGGED-IN"
    assert "reset failed" in res["info"]


@pytest.mark.parametrize(
    ("rc", "out", "status"),
    [(0, "CONNFAIL [Errno 111] Connection refused", "DOWN"), (255, "", "HOP-FAIL")],
)
def test_check_console_failures(monkeypatch, rc, out, status):
    _fake_ssh(monkeypatch, out, rc=rc, err="boom" if rc else "")
    res = lab_health._check_console(_console_entry(creds=True), {"test1": _SERVER}, logout=False)
    assert res["ok"] is False
    assert res["status"] == status


def test_check_console_names_a_missing_server(monkeypatch):
    _fake_ssh(monkeypatch, "AT-LOGIN")
    res = lab_health._check_console(_console_entry(creds=True), {}, logout=False)
    assert res == {"ok": False, "status": "NO-HOP", "info": "console server 'test1' not in lab"}


def test_no_password_reaches_the_probe_or_the_report(monkeypatch, capsys):
    assert _GUEST_PASSWORD not in _CONSOLE_STATE_PROBE
    calls = _fake_ssh(monkeypatch, "LOGGED-IN\nRESET-OK")
    monkeypatch.setattr(
        lab_health, "_check_unix", lambda host: {"ok": True, "status": "up", "info": ""}
    )
    host = _console_entry(creds=True)
    lab_health._print_report([host, {**_SERVER}], {"test1": _SERVER}, logout=True)
    table = capsys.readouterr().out
    for call in calls:
        assert _GUEST_PASSWORD not in call["cmd"]
        assert _HOP_PASSWORD not in call["cmd"]
    assert _GUEST_PASSWORD not in table
    assert _HOP_PASSWORD not in table


def _rows(table: str, element: str) -> list[str]:
    return [line for line in table.splitlines() if line.split()[:1] == [element]]


@pytest.mark.parametrize("logout", [False, True])
def test_a_credless_console_is_dialled_once_per_report(monkeypatch, capsys, logout):
    """A Zephyr console serves ONE client, and a credential-less entry's own
    row already dials it (``_check_embedded``'s console path), so the report
    must not dial the same port again for a separate console row: every
    second hold is another settle-plus-budget during which any otto run sees
    the line busy (#449). Both probes run for real here; only the SSH is
    faked, so the count is of dials the report actually makes."""
    calls = []

    def fake(ip, user, password, cmd, timeout=25.0):
        calls.append({"ip": ip, "user": user, "cmd": cmd, "timeout": timeout})
        # Each probe answers in its own shape, so neither row fails on a reply
        # meant for the other and only the dial count can fail this test.
        return 0, ("LOGGED-IN" if "AT-PASSWORD" in cmd else "OK 1234"), ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake)
    host = _console_entry(creds=False, element="zephyr37_llext", server="test1", port=2323)
    assert lab_health._print_report([host], {"test1": _SERVER}, logout=logout) is True
    # The probe's argv follows the quoted program text.
    dials = [c["cmd"].rsplit("'", 1)[-1] for c in calls if " 127.0.0.1 2323" in c["cmd"]]
    assert len(dials) == 1, dials
    rows = _rows(capsys.readouterr().out, "zephyr37_llext")
    assert len(rows) == 1, rows
    assert "up 1s" in rows[0]


@pytest.mark.parametrize(
    ("element", "n_rows"), [("bb1350", 2), ("test2", 2), ("zephyr37_llext", 1)]
)
def test_console_rows_follow_the_entry_shape(monkeypatch, capsys, element, n_rows):
    """Over the real lab data: the console row is IN ADDITION to the entry's
    existing probe, never instead of it; a host without `console` in its term
    menu gets no console row at all, and neither does a credential-less
    console, whose own row is the dial of that console."""
    seen: list[str] = []
    monkeypatch.setattr(
        lab_health, "_check_unix", lambda host: {"ok": True, "status": "up", "info": ""}
    )
    monkeypatch.setattr(
        lab_health,
        "_check_embedded",
        lambda host, hops: {"ok": True, "status": "up", "info": ""},
    )

    def fake_console(host, hops, *, logout):
        seen.append(host["element"])
        return {"ok": True, "status": "AT-LOGIN", "info": "login prompt"}

    monkeypatch.setattr(lab_health, "_check_console", fake_console)
    monkeypatch.setattr(
        lab_health,
        "_check_hopped_unix",
        lambda host, hops: {"ok": True, "status": "up", "info": ""},
    )
    hosts = _load_hosts(DEFAULT_HOSTS)
    assert _print_report(hosts, _hop_index(hosts)) is True
    rows = _rows(capsys.readouterr().out, element)
    assert len(rows) == n_rows, rows
    assert rows[0].split()[2] != "console"
    if n_rows == 2:
        assert rows[1].split()[2] == "console"
        assert "AT-LOGIN" in rows[1]
    expected = {
        h["element"]
        for h in hosts
        if h.get("console_options") and "console" in h.get("valid_terms", []) and h.get("creds")
    }
    assert sorted(seen) == sorted(expected)
    assert "test1" not in seen


def test_a_not_ok_console_row_fails_the_report(monkeypatch, capsys):
    monkeypatch.setattr(
        lab_health, "_check_unix", lambda host: {"ok": True, "status": "up", "info": ""}
    )
    monkeypatch.setattr(
        lab_health,
        "_check_console",
        lambda host, hops, *, logout: {"ok": False, "status": "BUSY", "info": "port held"},
    )
    host = _console_entry(creds=True)
    assert lab_health._print_report([host, {**_SERVER}], {"test1": _SERVER}) is False


def test_main_passes_logout_consoles_through(monkeypatch, tmp_path):
    seen = {}
    lab = tmp_path / "lab.json"
    lab.write_text('{"elements": []}')
    monkeypatch.setattr(lab_health.shutil, "which", lambda name: "/usr/bin/sshpass")

    def fake_report(hosts, hops, *, logout=False):
        seen["logout"] = logout
        return True

    monkeypatch.setattr(lab_health, "_print_report", fake_report)
    assert lab_health.main(["--hosts", str(lab), "--logout-consoles"]) == 0
    assert seen["logout"] is True
    assert lab_health.main(["--hosts", str(lab)]) == 0
    assert seen["logout"] is False


def test_a_console_that_hangs_up_on_the_nudge_is_busy_not_silent():
    """The server accepts, stays quiet through the settle, then drops the line
    on the Enter: the EOF after the nudge is what BUSY means, not zero bytes."""

    class _HangUpOnEnter(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(5)
            try:
                self.request.recv(64)
            except OSError:
                return

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _HangUpOnEnter)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert _probe(srv.server_address[1]) == "BUSY"
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_nested_shell_needing_two_rounds_resets_at_the_real_budget():
    """A shell nested in a shell needs two Ctrl-D rounds. At the REAL default
    budget the LOGGED-IN decision alone spends the full 10 s, and the reset
    rounds must still each get a real wait of their own afterwards, rather than
    being fired blind past a hold ceiling and reported as a failure."""

    consumed = [0]

    def nested(seen):
        chunk = seen[consumed[0] :]
        consumed[0] = len(seen)
        rounds = seen.count(b"\x04")
        if b"\x04" in chunk:
            # Each logout takes a moment to land, as a real shell exit + getty
            # respawn does: two of these do not fit in what a 15 s hold would
            # leave after the 10.5 s LOGGED-IN decision.
            time.sleep(2.5)
        return b"\r\ntest2 login: " if rounds >= 2 else b"\r\nroot@test2:~# "

    # The server must outwait the probe's 10 s LOGGED-IN decision.
    con = _RecordingConsole(nested, idle=20.0)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _CONSOLE_STATE_PROBE, "127.0.0.1", str(con.port), "10", "reset"],
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )
    finally:
        con.close()
    assert proc.stdout.split() == ["LOGGED-IN", "RESET-OK"], proc.stdout
    assert bytes(con.received) == b"\r" + b"\x03\x04\r" * 2, bytes(con.received)


def test_a_failed_reset_quotes_the_last_thing_the_line_said():
    """A line that answers the first round and then goes quiet: the failure
    must quote what it last said, not the empty read of the final round."""

    def goes_quiet(seen):
        rounds = seen.count(b"\x04")
        if rounds == 0:
            return b"\r\nroot@test2:~# "
        return b"\r\n(stuck)> " if rounds == 1 else b""

    con = _RecordingConsole(goes_quiet)
    try:
        out = _probe(con.port, "reset").splitlines()
    finally:
        con.close()
    assert out[-1].startswith("RESET-FAILED"), out
    assert "(stuck)>" in out[-1], out


def test_the_ssh_timeout_covers_the_probes_whole_hold():
    step = min(lab_health._CONSOLE_STATE_BUDGET_S, 3.0)
    hold = 0.5 + lab_health._CONSOLE_STATE_BUDGET_S + 2 * step + 3 * 2 * step
    assert 4 + hold + 10 <= lab_health._CONSOLE_STATE_SSH_TIMEOUT_S


def test_a_failed_reset_row_keeps_the_info_column_and_puts_the_tail_last(monkeypatch, capsys):
    _fake_ssh(monkeypatch, "LOGGED-IN\nRESET-FAILED '(stuck in a very long prompt)> '")
    monkeypatch.setattr(
        lab_health, "_check_unix", lambda host: {"ok": True, "status": "up", "info": ""}
    )
    lab_health._print_report(
        [_console_entry(creds=True), {**_SERVER}], {"test1": _SERVER}, logout=True
    )
    (row,) = [line for line in capsys.readouterr().out.splitlines() if " console " in line]
    info = row[16 + 16 + 10 + 13 :][:18]
    assert info.rstrip() == "reset failed", row
    assert row.endswith("'(stuck in a very long prompt)> '"), row


def test_direct_ssh_host_ids_are_the_unix_vms_of_the_lab_file():
    """The bed reap's host set: lab_health's own SSH rule over the lab file, as otto ids."""
    from tests._fixtures.labdata import lab_data_path

    ids = lab_health.direct_ssh_host_ids(lab_data_path("tech1"))
    assert ids == ["test1", "test2", "test3", "test4"], ids


# ---------------------------------------------------------------------------
# The chaos guest: a Unix host behind a hop, probed by its sshd banner
# ---------------------------------------------------------------------------

_GUEST = {
    "element": "ubu2404",
    "os_type": "unix",
    "ip": "203.0.113.1",
    "hop": "test4",
    "valid_terms": ["ssh"],
    "creds": [{"login": "vagrant", "password": "vagrant"}],
}
_TEST4 = {
    "element": "test4",
    "ip": "10.10.200.14",
    "creds": [{"login": "vagrant", "password": "vagrant"}],
}


def test_restart_units_include_the_chaos_guest(monkeypatch):
    captured = {}

    def fake_run_ssh(ip, user, password, cmd, timeout=25.0):
        captured["cmd"] = cmd
        return 0, "", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_run_ssh)
    hosts = [_TEST4, _GUEST]
    rc = lab_health._restart_qemu(hosts, lab_health._hop_index(hosts))
    assert rc == 0
    assert "'chaos-qemu-*.service'" in captured["cmd"]


def test_only_a_ssh_first_hopped_unix_host_is_probed_by_banner():
    bb1350 = {**_GUEST, "element": "bb1350", "valid_terms": ["telnet", "ssh", "console"]}
    bb1161 = {**_GUEST, "element": "bb1161", "valid_terms": ["telnet"]}
    assert lab_health._is_hopped_unix(_GUEST)
    assert not lab_health._is_hopped_unix(bb1350)
    assert not lab_health._is_hopped_unix(bb1161)
    assert not lab_health._is_ssh_host(_GUEST)


def test_an_empty_valid_terms_list_routes_like_an_absent_one():
    """No ``IndexError``: an empty list falls back to the default term order."""
    absent = {k: v for k, v in _GUEST.items() if k != "valid_terms"}
    empty = {**_GUEST, "valid_terms": []}
    assert lab_health._is_hopped_unix(empty) == lab_health._is_hopped_unix(absent)


def test_a_hopped_unix_host_is_probed_by_ssh_banner_through_its_hop(monkeypatch):
    calls = []

    def fake_run_ssh(ip, user, password, cmd, timeout=25.0):
        calls.append((ip, cmd))
        return 0, "OK SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13\n", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_run_ssh)
    res = lab_health._check_hopped_unix(_GUEST, {"test4": _TEST4})
    assert res["status"] == "up"
    assert calls[0][0] == "10.10.200.14"
    assert "203.0.113.1 22" in calls[0][1]


@pytest.mark.parametrize(
    ("out", "status"), [("NOBANNER\n", "WEDGED"), ("CONNFAIL refused\n", "DOWN")]
)
def test_a_hopped_unix_probe_maps_the_probe_words_to_statuses(monkeypatch, out, status):
    monkeypatch.setattr(lab_health, "_run_ssh", lambda *a, **k: (0, out.strip(), ""))
    res = lab_health._check_hopped_unix(_GUEST, {"test4": _TEST4})
    assert res["status"] == status
    assert not res["ok"]


def test_a_hopped_unix_probe_without_its_hop_is_no_hop():
    assert lab_health._check_hopped_unix(_GUEST, {})["status"] == "NO-HOP"


def test_the_tech1_lab_file_routes_the_ubuntu_guests_and_only_them_to_the_hopped_probe():
    hosts = lab_health._load_hosts(lab_health.DEFAULT_HOSTS)
    assert [h["element"] for h in hosts if lab_health._is_hopped_unix(h)] == [
        "ubu2404",
        "ubumod1",
        "ubumod2",
    ]


def test_hopped_ssh_host_ids_names_the_ubuntu_guests_and_nothing_else():
    assert lab_health.hopped_ssh_host_ids(lab_health.DEFAULT_HOSTS) == [
        "ubu2404-qemu",
        "ubumod1-qemu",
        "ubumod2-qemu",
    ]


def test_after_a_restart_a_hopped_unix_row_is_polled_until_up(monkeypatch):
    statuses = iter(["DOWN", "DOWN", "up"])
    polled = []

    def fake_check(host, hops):
        polled.append(host["element"])
        status = next(statuses)
        return {"ok": status == "up", "status": status, "info": ""}

    monkeypatch.setattr(lab_health, "_check_hopped_unix", fake_check)
    restarted_with = []

    def restart(hosts, hops, selection, restarted=None):
        restarted_with.append(selection)
        return 0

    monkeypatch.setattr(lab_health, "_restart_qemu", restart)
    monkeypatch.setattr(lab_health, "_print_report", lambda hosts, hops, logout=False: True)
    monkeypatch.setattr(lab_health, "_read_guest_units", lambda hosts, hops, globs: ([], []))
    monkeypatch.setattr(lab_health, "_RESTART_SETTLE_S", 0)
    monkeypatch.setattr(lab_health, "_GUEST_POLL_S", 0.01)
    monkeypatch.setattr(lab_health.shutil, "which", lambda name: "/usr/bin/sshpass")
    monkeypatch.setattr(
        lab_health, "_run_ssh", lambda ip, user, password, cmd, timeout=25.0: (0, _show(), "")
    )
    assert lab_health.main(["--restart-qemu"]) == 0
    assert polled == ["ubu2404"] * 3, "a module guest that is on demand is not waited for"
    [(_hops, globs)] = restarted_with
    assert globs == _default_globs(), "no view: the default labs' globs"


def test_a_restart_that_failed_is_not_a_green_exit_whatever_the_report_says(monkeypatch, capsys):
    monkeypatch.setattr(lab_health, "_restart_qemu", lambda *a, **k: 2)
    monkeypatch.setattr(lab_health, "wait_for_hopped_ssh", lambda host, hops: {})
    monkeypatch.setattr(lab_health, "_print_report", lambda hosts, hops, logout=False: True)
    monkeypatch.setattr(lab_health, "_read_guest_units", lambda hosts, hops, globs: ([], []))
    monkeypatch.setattr(lab_health, "_RESTART_SETTLE_S", 0)
    monkeypatch.setattr(lab_health.shutil, "which", lambda name: "/usr/bin/sshpass")
    assert lab_health.main(["--restart-qemu"]) == 1
    assert "2 restart(s) failed" in capsys.readouterr().out


# -- reset_logged_in_consoles ------------------------------------------------


def test_reset_logged_in_consoles_resets_only_the_consoles_that_log_in(monkeypatch, tmp_path):
    """The reap's console step (#1124): every console with its own row, reset, none other.

    A Zephyr console (credential-less, its own row dials it) is never sent the
    reset, and an SSH-only host has no console to reset.
    """
    calls = _fake_ssh(monkeypatch, "LOGGED-IN\nRESET-OK")
    zephyr = {
        "element": "z1",
        "ip": "10.10.200.40",
        "valid_terms": ["console"],
        "console_options": {"server": "test1", "port": 5000},
    }
    plain = {
        "element": "test3",
        "ip": "10.10.200.13",
        "valid_terms": ["ssh"],
        "creds": [{"login": "vagrant", "password": "x"}],
    }
    lab_file = tmp_path / "lab.json"
    hosts = [_console_entry(creds=True), zephyr, plain, _SERVER]
    monkeypatch.setattr(
        lab_health, "_load_hosts", lambda path, labs=None: hosts if path == lab_file else []
    )

    results = lab_health.reset_logged_in_consoles(lab_file)

    assert [(element, res["status"], res["reset_from"]) for element, res in results] == [
        ("test2", "AT-LOGIN", "LOGGED-IN")
    ]
    assert len(calls) == 1
    assert calls[0]["cmd"].rstrip().endswith(" reset")


def test_the_reap_and_console_logout_reset_the_same_consoles_the_same_way(monkeypatch, tmp_path):
    """One decision: ``make console-logout`` (``_print_report(logout=True)``) and the bed
    reap's ``reset_logged_in_consoles`` dial the same console probes over the same lab."""
    zephyr = {
        "element": "z1",
        "ip": "10.10.200.40",
        "valid_terms": ["console"],
        "console_options": {"server": "test1", "port": 5000},
    }
    hosts = [_console_entry(creds=True), zephyr, _SERVER]
    lab_file = tmp_path / "lab.json"
    monkeypatch.setattr(lab_health, "_load_hosts", lambda path, labs=None: hosts)

    def console_dials(run):
        calls = _fake_ssh(monkeypatch, "LOGGED-IN\nRESET-OK")
        run()
        probe = shlex.quote(lab_health._CONSOLE_STATE_PROBE)
        return [(c["ip"], c["cmd"]) for c in calls if probe in c["cmd"]]

    logout = console_dials(
        lambda: lab_health._print_report(hosts, lab_health._hop_index(hosts), logout=True)
    )
    reap = console_dials(lambda: lab_health.reset_logged_in_consoles(lab_file))
    assert reap == logout
    assert len(reap) == 1


# -- guest units systemd restarted (#1389) -------------------------------------


_SHOW = """\
NRestarts=0
Id=zephyr-qemu-v3_7_lfs.service
ActiveEnterTimestamp=Fri 2026-11-27 06:49:56 CST

NRestarts=3
Id=zephyr-qemu-v4_4_lfs.service
ActiveEnterTimestamp=Fri 2026-11-27 05:10:21 CST
"""
_JOURNAL_NEWEST_FIRST = (
    "[07:57:42.300,000] \x1b[1;31m<err> os: Current thread: 0x1842a0 (logging)\x1b[0m\n"
    "[07:57:42.300,000] <err> os: >>> ZEPHYR FATAL ERROR 0: CPU exception on CPU 0\n"
)


def _run_guest_units_probe(tmp_path, *, journal: str = _JOURNAL_NEWEST_FIRST) -> tuple[str, str]:
    """Run the probe with ``systemctl`` and ``journalctl`` doubles; (stdout, the journal calls)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "show.txt").write_text(_SHOW)
    (tmp_path / "journal.txt").write_text(journal)
    (bin_dir / "systemctl").write_text(f'#!/bin/sh\ncat "{tmp_path}/show.txt"\n')
    (bin_dir / "journalctl").write_text(
        f'#!/bin/sh\necho "$@" >> "{tmp_path}/journal.calls"\ncat "{tmp_path}/journal.txt"\n'
    )
    for tool in ("systemctl", "journalctl"):
        (bin_dir / tool).chmod(0o755)
    proc = subprocess.run(  # the probe under test, with the doubles first on PATH
        [sys.executable, "-c", lab_health._GUEST_UNITS_PROBE, "FATAL|panic", "zephyr-qemu-*"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
    )
    calls = tmp_path / "journal.calls"
    return proc.stdout, calls.read_text() if calls.exists() else ""


def test_the_guest_units_probe_prints_each_unit_and_a_restarted_units_last_crash(tmp_path):
    """A restarted unit's crash lines come oldest first, colour codes removed; a unit that
    never restarted has its journal left alone (a search of every journal took over 25 s)."""
    out, journal_calls = _run_guest_units_probe(tmp_path)
    log = "LOG\tzephyr-qemu-v4_4_lfs.service\t"
    assert out.splitlines() == [
        "UNIT\tzephyr-qemu-v3_7_lfs.service\t0\tFri 2026-11-27 06:49:56 CST",
        "UNIT\tzephyr-qemu-v4_4_lfs.service\t3\tFri 2026-11-27 05:10:21 CST",
        f"{log}[07:57:42.300,000] <err> os: >>> ZEPHYR FATAL ERROR 0: CPU exception on CPU 0",
        f"{log}[07:57:42.300,000] <err> os: Current thread: 0x1842a0 (logging)",
    ]
    (call,) = journal_calls.splitlines()
    assert "-u zephyr-qemu-v4_4_lfs.service" in call
    assert call.endswith("-g FATAL|panic")


def test_the_guest_units_probe_drops_journalctls_no_entries_line(tmp_path):
    out, _ = _run_guest_units_probe(tmp_path, journal="-- No entries --\n")
    assert [line for line in out.splitlines() if line.startswith("LOG")] == []


_ZEPHYR_HOP = {
    "element": "test4",
    "ip": "10.10.200.14",
    "creds": [{"login": "vagrant", "password": _HOP_PASSWORD}],
}
_GUEST_LAB = [
    _SERVER,
    _ZEPHYR_HOP,
    {"element": "plain", "ip": "10.10.200.13", "creds": [{"login": "vagrant", "password": "x"}]},
    {
        "element": "bb1161",
        "ip": "198.51.100.1",
        "hop": "test1",
        "creds": [{"login": "r", "password": "o"}],
    },
    {"element": "z44", "ip": "192.0.2.4", "hop": "test4"},
    {"element": "lost", "ip": "192.0.2.5", "hop": "gone"},
]


def test_guest_unit_restarts_asks_each_guest_hop_once_for_the_restart_globs(monkeypatch):
    zephyr_hop_says = (
        "UNIT\tzephyr-qemu-v4_4_lfs.service\t2\tFri 2026-11-27\n"
        "LOG\tzephyr-qemu-v4_4_lfs.service\t>>> ZEPHYR FATAL ERROR 2: Stack overflow\n"
        "LOG\tzephyr-qemu-v4_4_lfs.service\tCurrent thread: 0x1 (shell_telnet)\n"
        "UNIT\tzephyr-qemu-cov.service\t0\tWed 2026-11-11"
    )
    answers = {
        "10.10.200.11": (0, "UNIT\tbusybox-qemu-1.16.1.service\t0\tWed 2026-11-11", ""),
        "10.10.200.14": (0, zephyr_hop_says, ""),
    }
    calls = []

    def fake(ip, user, password, cmd, timeout=25.0):
        calls.append((ip, cmd))
        return answers[ip]

    monkeypatch.setattr(lab_health, "_run_ssh", fake)
    monkeypatch.setattr(lab_health, "_load_hosts", lambda path, labs=None: _GUEST_LAB)

    units, unread = lab_health.guest_unit_restarts(DEFAULT_HOSTS)

    assert [ip for ip, _ in calls] == ["10.10.200.11", "10.10.200.14"], "guest hops only, once"
    for _, cmd in calls:
        for glob in _default_globs():
            assert shlex.quote(glob) in cmd
    assert unread == [("gone", "not in lab")]
    assert units == [
        {
            "hop": "test1",
            "unit": "busybox-qemu-1.16.1.service",
            "restarts": 0,
            "since": "Wed 2026-11-11",
            "log": [],
        },
        {
            "hop": "test4",
            "unit": "zephyr-qemu-cov.service",
            "restarts": 0,
            "since": "Wed 2026-11-11",
            "log": [],
        },
        {
            "hop": "test4",
            "unit": "zephyr-qemu-v4_4_lfs.service",
            "restarts": 2,
            "since": "Fri 2026-11-27",
            "log": [
                ">>> ZEPHYR FATAL ERROR 2: Stack overflow",
                "Current thread: 0x1 (shell_telnet)",
            ],
        },
    ]


def test_a_hop_that_does_not_answer_is_named_and_the_others_are_still_read(monkeypatch):
    def fake(ip, user, password, cmd, timeout=25.0):
        if ip == "10.10.200.11":
            return 255, "", "ssh: connect timed out"
        return 0, "UNIT\tzephyr-qemu-v4_4_lfs.service\t0\tFri", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake)
    units, unread = lab_health._read_guest_units(_GUEST_LAB, _hop_index(_GUEST_LAB))
    assert [u["unit"] for u in units] == ["zephyr-qemu-v4_4_lfs.service"]
    assert unread == [("gone", "not in lab"), ("test1", "ssh: connect timed out")]


def test_the_restart_and_the_restart_report_read_one_list_of_unit_globs(monkeypatch):
    """One decision: a guest unit `make qemu-restart` restarts is one the report watches."""
    lab = [*_GUEST_LAB[:2], _GUEST_LAB[4]]
    calls = _fake_ssh(monkeypatch, "")
    lab_health._restart_qemu(lab, _hop_index(lab))
    lab_health._read_guest_units(lab, _hop_index(lab))
    restart, report = (c["cmd"] for c in calls)
    quoted = " ".join(shlex.quote(glob) for glob in lab_health.GUEST_UNIT_GLOBS)
    blanket = " ".join(
        shlex.quote(glob) for glob in lab_health.GUEST_UNIT_GLOBS if glob != _MODULE_GLOB
    )
    assert restart.endswith(f"systemctl restart {blanket}")
    assert report.endswith(quoted)
    assert _MODULE_GLOB not in restart, "a module guest is restarted by name, never by its glob"


def test_the_report_names_a_restarted_guest_unit_with_its_crash_lines(monkeypatch, capsys):
    monkeypatch.setattr(
        lab_health,
        "_read_guest_units",
        lambda hosts, hops, globs: (
            [
                {"hop": "test4", "unit": "a.service", "restarts": 0, "since": "Wed", "log": []},
                {
                    "hop": "test4",
                    "unit": "zephyr-qemu-v4_4_lfs.service",
                    "restarts": 253,
                    "since": "Fri 2026-11-27 05:10:21 CST",
                    "log": [">>> ZEPHYR FATAL ERROR 0", "Current thread: 0x1842a0 (logging)"],
                },
            ],
            [("test1", "rc=255")],
        ),
    )
    lab_health._print_guest_units([], {})
    out = capsys.readouterr().out
    assert (
        "  test4  zephyr-qemu-v4_4_lfs.service  253 restart(s), up since "
        "Fri 2026-11-27 05:10:21 CST\n"
        "      >>> ZEPHYR FATAL ERROR 0\n"
        "      Current thread: 0x1842a0 (logging)\n"
    ) in out
    assert "a.service" not in out
    assert "Guest units not read on test1: rc=255" in out


def test_a_bed_with_no_restarted_guest_unit_says_so_in_one_line(monkeypatch, capsys):
    unit = {"hop": "test4", "unit": "a.service", "restarts": 0, "since": "Wed", "log": []}
    monkeypatch.setattr(lab_health, "_read_guest_units", lambda hosts, hops, globs: ([unit], []))
    lab_health._print_guest_units([], {})
    assert capsys.readouterr().out.strip() == (
        "Guest units: none of 1 restarted by systemd since its last start."
    )


@pytest.mark.parametrize("healthy", [True, False])
def test_a_restarted_guest_unit_does_not_change_the_health_checks_exit_status(
    monkeypatch, tmp_path, capsys, healthy
):
    """The count is a report: the table alone decides the status."""
    lab = tmp_path / "lab.json"
    lab.write_text('{"elements": []}')
    monkeypatch.setattr(lab_health.shutil, "which", lambda name: "/usr/bin/sshpass")
    monkeypatch.setattr(lab_health, "_print_report", lambda hosts, hops, *, logout=False: healthy)
    unit = {"hop": "test4", "unit": "z.service", "restarts": 9, "since": "Fri", "log": []}
    monkeypatch.setattr(lab_health, "_read_guest_units", lambda hosts, hops, globs: ([unit], []))
    assert lab_health.main(["--hosts", str(lab)]) == (0 if healthy else 1)
    assert "z.service  9 restart(s)" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# On-demand guests: the kmodcov guests behind test1 are stopped unless a test
# started one. Stopped is reported as such and keeps vm-health green; a
# started one is probed like any other guest.
# ---------------------------------------------------------------------------

_KMODCOV_GUEST_HOSTS = [h for h in flat_hosts("tech1") if h["element"] in GUESTS]
_KMODCOV_GUEST_IPS = {h["ip"] for h in _KMODCOV_GUEST_HOSTS}
_KMODCOV_CONSOLE_PORTS = {h["console_options"]["port"] for h in _KMODCOV_GUEST_HOSTS}


def _report_with_unit_state(monkeypatch, state: str, rc: int, module: "str | None" = None):
    sent: list[str] = []

    def fake_run_ssh(ip, user, password, cmd, timeout=25.0):
        sent.append(cmd)
        if _is_module_unit_read(cmd):
            return 0, module if module is not None else _show(), ""
        if cmd.startswith("systemctl is-active kmodcov-guest@"):
            return rc, state, ""
        return 0, "OK 140860", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_run_ssh)
    monkeypatch.setattr(
        lab_health, "_check_unix", lambda host: {"ok": True, "status": "up", "info": ""}
    )
    monkeypatch.setattr(
        lab_health,
        "_check_console",
        lambda host, hops, *, logout: {"ok": True, "status": "AT-LOGIN", "info": ""},
    )
    hosts = _load_hosts(DEFAULT_HOSTS)
    return _print_report(hosts, _hop_index(hosts)), sent


def test_a_stopped_on_demand_guest_is_reported_stopped_and_keeps_the_check_green(
    monkeypatch, capsys
):
    ok, sent = _report_with_unit_state(monkeypatch, "inactive", 3)
    table = capsys.readouterr().out

    assert ok is True, table
    stopped = [line for line in table.splitlines() if line.split()[3:5] == ["STOPPED", "on"]]
    expected = sorted([*GUESTS, "ubumod1", "ubumod2"])
    assert sorted(line.split()[0] for line in stopped) == expected, table
    probed = [cmd for cmd in sent if any(f" {ip} " in f"{cmd} " for ip in _KMODCOV_GUEST_IPS)]
    assert probed == [], "a stopped guest was dialled"


def test_a_started_on_demand_guest_is_probed_normally(monkeypatch, capsys):
    ok, sent = _report_with_unit_state(monkeypatch, "active", 0, module=_show(active="active"))
    table = capsys.readouterr().out

    assert ok is True, table
    assert " STOPPED " not in table
    for ip in _KMODCOV_GUEST_IPS:
        assert any(f" {ip} " in f"{cmd} " for cmd in sent), f"{ip} was not probed"


def test_an_unanswered_unit_query_fails_the_row(monkeypatch, capsys):
    ok, _ = _report_with_unit_state(monkeypatch, "", 255)
    assert ok is False
    assert "HOP-FAIL" in capsys.readouterr().out


def _real_consoles_with_unit_state(monkeypatch, state: str, rc: int):
    """Fake only the ssh: the units answer *state*; any console that is dialled is not there."""
    sent: list[str] = []

    def fake_run_ssh(ip, user, password, cmd, timeout=25.0):
        sent.append(cmd)
        if _is_module_unit_read(cmd):
            return 0, _show(), ""
        if cmd.startswith("systemctl is-active kmodcov-guest@"):
            return rc, state, ""
        if _kmodcov_console_dials([cmd]):
            return 0, "CONNFAIL [Errno 111] Connection refused", ""
        if shlex.quote(lab_health._CONSOLE_STATE_PROBE) in cmd:
            return 0, "AT-LOGIN", ""
        return 0, "OK 140860", ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake_run_ssh)
    monkeypatch.setattr(
        lab_health, "_check_unix", lambda host: {"ok": True, "status": "up", "info": ""}
    )
    return sent


def _kmodcov_console_dials(sent: "list[str]") -> "list[str]":
    probe = shlex.quote(lab_health._CONSOLE_STATE_PROBE)
    ports = [f" 127.0.0.1 {p} " for p in sorted(_KMODCOV_CONSOLE_PORTS)]
    return [c for c in sent if probe in c and any(p in c + " " for p in ports)]


def test_vm_health_never_dials_the_console_of_a_stopped_on_demand_guest(monkeypatch, capsys):
    sent = _real_consoles_with_unit_state(monkeypatch, "inactive", 3)
    hosts = _load_hosts(DEFAULT_HOSTS)
    ok = _print_report(hosts, _hop_index(hosts))
    table = capsys.readouterr().out
    kg_down = [line for line in table.splitlines() if line.startswith("kg") and "DOWN" in line]
    assert kg_down == [], table
    assert _kmodcov_console_dials(sent) == []
    assert ok is True, table


def test_the_reap_does_not_count_a_stopped_on_demand_guests_console(monkeypatch):
    sent = _real_consoles_with_unit_state(monkeypatch, "inactive", 3)
    results = dict(lab_health.reset_logged_in_consoles(DEFAULT_HOSTS))
    for guest in GUESTS:
        assert results[guest]["ok"] is True, results[guest]
        assert results[guest]["status"] == "STOPPED"
        assert results[guest]["info"] == "on demand"
    assert _kmodcov_console_dials(sent) == []


def test_the_reap_resets_the_console_of_a_started_on_demand_guest(monkeypatch):
    sent = _real_consoles_with_unit_state(monkeypatch, "active", 0)
    results = dict(lab_health.reset_logged_in_consoles(DEFAULT_HOSTS))
    assert results["kg2616-64"]["status"] == "DOWN"
    assert len(_kmodcov_console_dials(sent)) == len(GUESTS)


# -- the module guests: on demand where nothing enables the unit ----------------------------


def _module_row(monkeypatch, shown: "tuple[int, str, str]", banner: str = "OK SSH-2.0-x"):
    """The row of ``ubumod1`` when its unit read answers *shown* and its sshd answers *banner*."""
    sent: list[str] = []

    def fake(ip, user, password, cmd, timeout=25.0):
        sent.append(cmd)
        if _is_module_unit_read(cmd):
            return shown
        return 0, banner, ""

    monkeypatch.setattr(lab_health, "_run_ssh", fake)
    hosts = _load_hosts(DEFAULT_HOSTS, ["modules"])
    [guest] = [h for h in hosts if h["element"] == "ubumod1"]
    return lab_health._check_hopped_unix(guest, _hop_index(hosts)), sent


@pytest.mark.parametrize("enabled", ["disabled", "static", "masked", ""])
def test_a_module_guest_whose_unit_is_not_enabled_and_not_running_is_on_demand(
    monkeypatch, enabled
):
    row, sent = _module_row(monkeypatch, (0, _show(enabled=enabled), ""))
    assert row == {"ok": True, "status": "STOPPED", "info": "on demand"}
    assert not [c for c in sent if "203.0.113" in c], "a stopped guest was dialled"


def test_a_module_guest_that_does_not_exist_is_not_provisioned_and_the_check_stays_green(
    monkeypatch,
):
    shown = (0, _show(load="not-found", enabled=""), "")
    row, _ = _module_row(monkeypatch, shown)
    assert row == {"ok": True, "status": "STOPPED", "info": "not provisioned"}


def test_an_enabled_module_guest_that_is_not_running_fails_the_normal_probe(monkeypatch):
    row, sent = _module_row(
        monkeypatch, (0, _show(enabled="enabled", active="failed"), ""), banner="CONNFAIL refused"
    )
    assert row["ok"] is False
    assert row["status"] == "DOWN"
    assert [c for c in sent if "203.0.113" in c], "the dead guest was not probed"


def test_a_running_module_guest_is_probed_whether_or_not_its_unit_is_enabled(monkeypatch):
    for enabled in ("enabled", "disabled"):
        row, _ = _module_row(monkeypatch, (0, _show(enabled=enabled, active="active"), ""))
        assert row["ok"] is True
        assert row["status"] == "up"


@pytest.mark.parametrize(
    "unit", [{"load": "not-found", "enabled": ""}, {"load": "masked", "enabled": "masked"}]
)
def test_a_running_module_guest_is_probed_whatever_its_unit_file_says(monkeypatch, unit):
    row, sent = _module_row(monkeypatch, (0, _show(active="active", **unit), ""))
    assert row["status"] == "up"
    assert [c for c in sent if "203.0.113" in c], "the running guest was not probed"


def test_a_stopped_row_ends_the_wait_for_a_hopped_guest_at_once_as_not_up(monkeypatch):
    asked = []

    def row(host, hops):
        asked.append(host["element"])
        return {"ok": True, "status": "STOPPED", "info": "on demand"}

    monkeypatch.setattr(lab_health, "_check_hopped_unix", row)
    monkeypatch.setattr(lab_health, "_GUEST_POLL_S", 0.01)
    result = lab_health.wait_for_hopped_ssh({"element": "ubumod1"}, {}, timeout=0.5)
    assert result["status"] == "STOPPED"
    assert asked == ["ubumod1"], "nothing will start that guest: no second look"


def test_a_module_guest_whose_hop_cannot_be_asked_is_a_failed_row(monkeypatch):
    row, _ = _module_row(monkeypatch, (255, "", "ssh: connect timed out"))
    assert row["ok"] is False
    assert row["status"] == "HOP-FAIL"
    assert "bed-guest-ubumod1.service" in row["info"]


def test_on_demand_is_anything_but_enabled():
    assert [lab_health.on_demand(s) for s in ("enabled", "disabled", "static", "")] == [
        False,
        True,
        True,
        True,
    ]


def test_the_stopped_status_fits_its_column():
    """The STATUS column is 13 wide: a longer status runs into the info column."""
    assert len(lab_health._ON_DEMAND_STOPPED) <= 12
    assert len("not provisioned") <= 17


# -- the view: the labs a run's bed has ----------------------------------------


def _fail_if_dialled(monkeypatch):
    """Every outward call of the script raises: a view that touches a host it should not fails."""

    def refuse(*args, **kwargs):
        raise AssertionError(f"dialled a host: {args[:2]}")

    for name in ("_run_ssh", "_run_probe_on_hop", "wait_for_hopped_ssh"):
        monkeypatch.setattr(lab_health, name, refuse)


def test_the_host_id_sets_follow_the_view():
    from tests._fixtures.labdata import lab_data_path

    lab = lab_data_path("tech1")
    assert lab_health.direct_ssh_host_ids(lab, ["unix"]) == ["test1", "test2", "test3"]
    assert lab_health.hopped_ssh_host_ids(lab, ["unix"]) == []
    assert lab_health.direct_ssh_host_ids(lab, ["chaos"]) == ["test4"]
    assert lab_health.hopped_ssh_host_ids(lab, ["chaos"]) == ["ubu2404-qemu"]
    assert lab_health.direct_ssh_host_ids(lab, None) == lab_health.direct_ssh_host_ids(lab)
    assert lab_health.hopped_ssh_host_ids(lab, None) == lab_health.hopped_ssh_host_ids(lab)


def test_the_module_guests_are_in_the_whole_bed_and_the_view_that_names_them():
    from tests._fixtures.labdata import lab_data_path

    lab = lab_data_path("tech1")
    guests = ["ubumod1-qemu", "ubumod2-qemu"]
    assert lab_health.direct_ssh_host_ids(lab, ["modules"]) == ["test1", "test2"]
    assert lab_health.hopped_ssh_host_ids(lab, ["modules"]) == guests
    assert set(guests) <= set(lab_health.hopped_ssh_host_ids(lab, None))
    for view in (["unix"], ["unix", "busybox", "embedded", "chaos", "kmodcov"]):
        assert not set(guests) & set(lab_health.hopped_ssh_host_ids(lab, view)), view
        assert not {h["element"] for h in lab_health._load_hosts(lab, view)} & {
            "ubumod1",
            "ubumod2",
        }


def _default_globs() -> "tuple[str, ...]":
    """The globs of the labs a run with no view has."""
    from scripts._lab_document import resolve_labs

    return lab_health.guest_unit_globs(resolve_labs(DEFAULT_HOSTS, None))


def test_the_default_view_reads_a_module_guest_unit_and_restarts_it_only_by_name(monkeypatch):
    from scripts._lab_document import resolve_labs

    assert "modules" in resolve_labs(DEFAULT_HOSTS, None)
    _hops, globs = lab_health.guest_unit_selection(DEFAULT_HOSTS)
    assert _MODULE_GLOB in globs
    asked = []

    def probe(hop, script, *args):
        asked.append(args[1:])
        return 0, "", ""

    monkeypatch.setattr(lab_health, "_run_probe_on_hop", probe)
    lab_health.guest_unit_restarts(DEFAULT_HOSTS)
    assert asked
    assert all(_MODULE_GLOB in globs for globs in asked)


def test_a_view_with_no_guest_reads_no_guest_unit_and_asks_no_hop(monkeypatch):
    _fail_if_dialled(monkeypatch)
    assert lab_health.guest_unit_selection(DEFAULT_HOSTS, ["unix"]) == ([], ())
    assert lab_health.guest_unit_restarts(DEFAULT_HOSTS, ["unix"]) == ([], [])


def test_the_guest_selection_is_the_whole_beds_when_no_view_is_named():
    hops, globs = lab_health.guest_unit_selection(DEFAULT_HOSTS)
    assert hops == lab_health._guest_hop_ids(_load_hosts(DEFAULT_HOSTS))
    assert globs == _default_globs()
    assert _MODULE_GLOB in globs
    assert lab_health.guest_unit_selection(DEFAULT_HOSTS, ["embedded"]) == (
        ["test4"],
        lab_health.guest_unit_globs(["embedded"]),
    )


def _record_consoles(monkeypatch):
    seen: list[str] = []

    def check(host, hops, *, logout):
        seen.append(host["element"])
        return {"ok": True, "status": "AT-LOGIN", "info": "", "reset_from": None}

    monkeypatch.setattr(lab_health, "_check_console", check)
    return seen


def test_the_console_reset_of_a_view_reaches_only_its_consoles(monkeypatch):
    seen = _record_consoles(monkeypatch)
    lab_health.reset_logged_in_consoles(DEFAULT_HOSTS, ["unix"])
    assert seen == ["test2"], "test2's console is the unix lab's only"


def test_the_console_reset_without_a_view_is_the_whole_beds_as_before(monkeypatch):
    seen = _record_consoles(monkeypatch)
    lab_health.reset_logged_in_consoles(DEFAULT_HOSTS)
    every = [h["element"] for h in _load_hosts(DEFAULT_HOSTS) if lab_health._has_console_row(h)]
    assert seen == every
    assert {"test2", "bb1350"} <= set(every)


def _main_with_probes(monkeypatch, capsys, *argv):
    """Run ``main`` with the table's probes stubbed; the hosts probed and consoles looked at."""
    monkeypatch.setattr(lab_health.shutil, "which", lambda name: "/usr/bin/" + name)
    _fail_if_dialled(monkeypatch)
    probed: list[str] = []
    consoles: list[str] = []

    def unix(host):
        probed.append(host["element"])
        return {"ok": True, "status": "up", "info": "00:00:00", "drift": 0.0}

    def console(host, hops, *, logout):
        consoles.append(host["element"])
        return {"ok": True, "status": "AT-LOGIN", "info": ""}

    monkeypatch.setattr(lab_health, "_check_unix", unix)
    monkeypatch.setattr(lab_health, "_check_console", console)
    monkeypatch.setattr(lab_health, "_check_hopped_unix", lambda host, hops: unix(host))
    monkeypatch.setattr(lab_health, "_check_embedded", lambda host, hops: unix(host))
    monkeypatch.setattr(lab_health, "_print_guest_units", lambda hosts, hops, globs=None: None)
    monkeypatch.setattr(lab_health.time, "sleep", lambda s: None)
    status = lab_health.main(["--hosts", str(DEFAULT_HOSTS), *argv])
    return status, probed, consoles, capsys.readouterr()


def test_the_health_check_of_a_view_probes_its_hosts_and_test2s_console(monkeypatch, capsys):
    status, probed, consoles, out = _main_with_probes(monkeypatch, capsys, "--labs", "unix")
    assert status == 0
    assert probed == ["test1", "test2", "test3"]
    assert consoles == ["test2"]
    assert "bb1350" not in out.out


def test_the_health_check_without_a_view_probes_every_host_as_before(monkeypatch, capsys):
    status, probed, consoles, _ = _main_with_probes(monkeypatch, capsys)
    whole = _load_hosts(DEFAULT_HOSTS)
    assert status == 0
    assert probed == [h["element"] for h in whole]
    assert consoles == [h["element"] for h in whole if lab_health._has_console_row(h)]


def test_a_restart_of_a_view_with_no_guest_restarts_nothing(monkeypatch, capsys):
    status, _, _, out = _main_with_probes(monkeypatch, capsys, "--labs", "unix", "--restart-qemu")
    assert status == 0
    assert "nothing to restart" in out.out


@pytest.mark.parametrize("labs", ["nope", ""])
def test_a_bad_view_is_refused_before_any_probe(monkeypatch, capsys, labs):
    status, probed, consoles, out = _main_with_probes(monkeypatch, capsys, "--labs", labs)
    assert status == 2
    assert probed == [] == consoles
    assert out.out == ""
    assert "error:" in out.err
    if labs:
        assert "'nope'" in out.err


def test_each_lab_reads_only_its_own_guest_units():
    assert lab_health.guest_unit_globs(None) == lab_health.GUEST_UNIT_GLOBS
    assert lab_health.guest_unit_globs(["embedded"]) == (
        "zephyr-qemu-*.service",
        "zephyr-snmp-relay-*.service",
    )
    assert lab_health.guest_unit_globs(["chaos"]) == ("chaos-qemu-*.service",)
    assert lab_health.guest_unit_globs(["unix"]) == ()
    both = lab_health.guest_unit_globs(["chaos", "embedded"])
    assert set(both) == {*lab_health.guest_unit_globs(["embedded"]), "chaos-qemu-*.service"}
    assert set(lab_health.GUEST_UNIT_GLOBS) == {
        glob for globs in lab_health.GUEST_UNIT_GLOBS_BY_LAB.values() for glob in globs
    }


def test_the_module_guests_units_are_the_modules_labs_and_no_other_labs():
    from fnmatch import fnmatchcase

    from scripts.render_chaos_guest_seed import GUESTS as UBUNTU_GUESTS

    [glob] = lab_health.guest_unit_globs(["modules"])
    for guest in UBUNTU_GUESTS.values():
        owner = [
            lab
            for lab, globs in lab_health.GUEST_UNIT_GLOBS_BY_LAB.items()
            if any(fnmatchcase(guest.unit, g) for g in globs)
        ]
        assert owner == [guest.lab], (guest.element, owner)
    assert set(lab_health.guest_unit_globs(["chaos", "modules"])) == {"chaos-qemu-*.service", glob}


@pytest.mark.parametrize(
    ("lab", "globs"),
    [
        ("embedded", ("zephyr-qemu-*.service", "zephyr-snmp-relay-*.service")),
        ("chaos", ("chaos-qemu-*.service",)),
    ],
)
def test_a_view_asks_test4_for_its_own_unit_names_only(monkeypatch, lab, globs):
    asked = []

    def probe(hop, script, *args):
        asked.append((hop["element"], args[1:]))
        return 0, "", ""

    monkeypatch.setattr(lab_health, "_run_probe_on_hop", probe)
    lab_health.guest_unit_restarts(DEFAULT_HOSTS, [lab])
    assert asked == [("test4", globs)]


def test_the_unit_read_without_a_view_asks_every_guest_hop_every_glob(monkeypatch):
    asked = []

    def probe(hop, script, *args):
        asked.append((hop["element"], args[1:]))
        return 0, "", ""

    monkeypatch.setattr(lab_health, "_run_probe_on_hop", probe)
    lab_health.guest_unit_restarts(DEFAULT_HOSTS)
    hops = lab_health._guest_hop_ids(_load_hosts(DEFAULT_HOSTS))
    assert asked == [(hop, _default_globs()) for hop in hops]
    assert "test4" in hops


def test_a_view_with_guests_but_no_guest_unit_asks_no_hop(monkeypatch):
    """kmodcov's guests sit behind test1 but run under no systemd unit of the bed's."""
    _fail_if_dialled(monkeypatch)
    kmodcov = _load_hosts(DEFAULT_HOSTS, ["kmodcov"])
    assert lab_health._guest_hop_ids(kmodcov) == ["test1"]
    assert lab_health.guest_unit_selection(DEFAULT_HOSTS, ["kmodcov"]) == ([], ())
    assert lab_health.guest_unit_restarts(DEFAULT_HOSTS, ["kmodcov"]) == ([], [])


def test_a_restart_of_a_view_restarts_only_its_labs_units(monkeypatch, capsys):
    sent = []

    def ssh(ip, user, password, cmd, timeout=0):
        sent.append(cmd)
        return 0, "", ""

    monkeypatch.setattr(lab_health, "_run_ssh", ssh)
    hosts = _load_hosts(DEFAULT_HOSTS, ["chaos"])
    selection = lab_health._guest_unit_selection(hosts, ["chaos"])
    assert lab_health._restart_qemu(hosts, _hop_index(hosts), selection) == 0
    [cmd] = sent
    assert "chaos-qemu-*.service" in cmd
    assert "zephyr" not in cmd
    assert "busybox" not in cmd


# -- main() drives the view all the way to the commands it sends -------------------


def _drive_main(monkeypatch, *argv, enabled="disabled"):
    """Run ``main`` with every outward command recorded: ssh lines and polled guests."""
    monkeypatch.setattr(lab_health.shutil, "which", lambda name: "/usr/bin/" + name)
    sent: list[str] = []
    polled: list[str] = []

    def ssh(ip, user, password, cmd, timeout=0):
        sent.append(cmd)
        return 0, (_show(enabled=enabled) if _is_module_unit_read(cmd) else ""), ""

    monkeypatch.setattr(lab_health, "_run_ssh", ssh)
    monkeypatch.setattr(
        lab_health, "wait_for_hopped_ssh", lambda host, hops: polled.append(host["element"])
    )
    monkeypatch.setattr(lab_health, "_print_report", lambda hosts, hops, *, logout=False: True)
    monkeypatch.setattr(lab_health.time, "sleep", lambda s: None)
    assert lab_health.main(["--hosts", str(DEFAULT_HOSTS), *argv]) == 0
    restarts = [c for c in sent if "systemctl restart" in c]
    probes = [c for c in sent if c.startswith("python3 -c")]
    return restarts, probes, polled


@pytest.mark.parametrize("lab", ["chaos", "embedded"])
def test_main_restarts_and_reports_only_the_views_unit_patterns(monkeypatch, capsys, lab):
    mine = lab_health.guest_unit_globs([lab])
    others = [g for g in lab_health.GUEST_UNIT_GLOBS if g not in mine]
    restarts, probes, _ = _drive_main(monkeypatch, "--labs", lab, "--restart-qemu")
    assert len(restarts) == 1, "one hop (test4) fronts this lab's guests"
    assert len(probes) == 1
    for sent in (restarts[0], probes[0]):
        for glob in mine:
            assert shlex.quote(glob) in sent
        for glob in others:
            assert glob not in sent, (lab, glob)


def test_main_restarts_and_reports_every_unit_pattern_with_no_view(monkeypatch, capsys):
    restarts, probes, _ = _drive_main(monkeypatch, "--restart-qemu")
    assert restarts
    assert probes
    for sent in probes:
        for glob in _default_globs():
            assert shlex.quote(glob) in sent
    for sent in restarts:
        for glob in _default_globs():
            assert (shlex.quote(glob) in sent) == (glob != _MODULE_GLOB)


def test_qemu_restart_restarts_a_zephyr_unit_and_not_a_unit_that_is_not_enabled(monkeypatch):
    restarts, _, _ = _drive_main(monkeypatch, "--restart-qemu")
    assert any("zephyr-qemu-*.service" in cmd for cmd in restarts)
    assert not [cmd for cmd in restarts if "bed-guest" in cmd]


def test_the_wait_after_a_restart_asks_no_unit_again_and_skips_a_guest_on_demand(monkeypatch):
    reads = []
    real = lab_health._run_ssh

    def counting(ip, user, password, cmd, timeout=0):
        if _is_module_unit_read(cmd):
            reads.append(cmd)
        return 0, (_show() if _is_module_unit_read(cmd) else ""), ""

    monkeypatch.setattr(lab_health, "_run_ssh", counting)
    monkeypatch.setattr(lab_health.shutil, "which", lambda name: "/usr/bin/" + name)
    polled = []
    monkeypatch.setattr(
        lab_health, "wait_for_hopped_ssh", lambda host, hops: polled.append(host["element"])
    )
    monkeypatch.setattr(lab_health, "_print_report", lambda hosts, hops, *, logout=False: True)
    monkeypatch.setattr(lab_health.time, "sleep", lambda s: None)
    assert lab_health.main(["--hosts", str(DEFAULT_HOSTS), "--restart-qemu"]) == 0
    assert len(reads) == 2, "one read of each module unit, by the restart; none by the wait"
    assert not {"ubumod1", "ubumod2"} & set(polled)
    assert real is not None


def test_qemu_restart_restarts_each_enabled_module_unit_by_name_on_its_own_hop(monkeypatch):
    restarts, _, polled = _drive_main(monkeypatch, "--restart-qemu", enabled="enabled")
    [on_test1] = [cmd for cmd in restarts if "bed-guest-ubumod1.service" in cmd]
    [on_test2] = [cmd for cmd in restarts if "bed-guest-ubumod2.service" in cmd]
    assert "ubumod2" not in on_test1
    assert "ubumod1" not in on_test2
    assert not [cmd for cmd in restarts if _MODULE_GLOB in cmd]
    assert {"ubumod1", "ubumod2"} <= set(polled), "an enabled guest is waited for"


def test_a_module_unit_whose_state_cannot_be_read_fails_the_restart_and_leaves_the_rest(
    monkeypatch, capsys
):
    sent = []

    def ssh(ip, user, password, cmd, timeout=25.0):
        sent.append(cmd)
        return (255, "", "ssh: refused") if _is_module_unit_read(cmd) else (0, "", "")

    monkeypatch.setattr(lab_health, "_run_ssh", ssh)
    hosts = _load_hosts(DEFAULT_HOSTS, ["modules", "embedded"])
    selection = lab_health._guest_unit_selection(hosts, ["modules", "embedded"])
    assert lab_health._restart_qemu(hosts, _hop_index(hosts), selection) == 2
    restarts = [cmd for cmd in sent if "systemctl restart" in cmd]
    assert any("zephyr-qemu-*.service" in cmd for cmd in restarts)
    assert not [cmd for cmd in restarts if "bed-guest" in cmd]


def test_main_polls_the_chaos_guest_only_for_a_view_that_holds_it(monkeypatch, capsys):
    _, _, polled = _drive_main(monkeypatch, "--labs", "chaos", "--restart-qemu")
    assert polled == ["ubu2404"]
    _, _, polled = _drive_main(monkeypatch, "--labs", "embedded", "--restart-qemu")
    assert polled == []


def test_a_lab_file_that_cannot_be_read_is_a_message_and_status_2_with_or_without_a_view(
    tmp_path, monkeypatch, capsys
):
    """Not a traceback: the reader's refusal is named on stderr."""
    monkeypatch.setattr(lab_health.shutil, "which", lambda name: "/usr/bin/" + name)
    broken = tmp_path / "lab.json"
    broken.write_text("{")
    assert lab_health.main(["--hosts", str(broken)]) == 2
    first = capsys.readouterr()
    assert "error:" in first.err
    assert first.out == ""
    assert lab_health.main(["--hosts", str(broken), "--labs", "unix"]) == 2
    assert "error:" in capsys.readouterr().err


def test_a_file_that_leaves_no_lab_out_reads_every_glob_and_is_loaded_as_given(
    monkeypatch, tmp_path
):
    """No requested-only lab, or no labs table at all: the view is as on main (every glob), and
    the hosts are loaded with the labs argument that was given, not with resolved names."""
    lab = tmp_path / "lab.json"
    lab.write_text('{"elements": []}')
    seen = []

    def load(path, labs=None):
        seen.append(labs)
        return []

    monkeypatch.setattr(lab_health, "_load_hosts", load)
    assert lab_health.guest_unit_selection(lab) == ([], lab_health.GUEST_UNIT_GLOBS)
    assert lab_health.guest_unit_restarts(lab) == ([], [])
    assert seen == [None, None]
