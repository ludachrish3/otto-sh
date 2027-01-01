#!/usr/bin/env python3
"""Probe every lab VM + QEMU guest and report health + timestamps.

Reads the lab data (``tests/_fixtures/lab_data/tech1/lab.jsonnet`` by default,
rendered by otto through :mod:`scripts._lab_document`) and, for each defined
host, reports reachability and a timestamp:

* **Unix VMs** (``os_type == "unix"``, no hop) are reached over SSH; the script
  reads each VM's wall clock and prints the **drift** against this machine's
  clock, so you can spot NTP/clock-skew problems at a glance.

* **Console guests behind a hop** are reached by SSHing to the hop and
  telnetting to the guest console (the same path otto uses). Two families
  qualify: the Zephyr instances (the ``EmbeddedHost`` family, no creds of their
  own) and the BusyBox bed guests (unix-family, own creds, but reachable only
  from inside their hop). Zephyr has no RTC, so these report **kernel uptime**
  + console responsiveness rather than wall-clock drift; a BusyBox guest
  answers its telnet ``login:`` prompt and is reported as such.

* **Serial consoles.** Every entry that logs in (has creds), offers
  ``console`` in its term menu (``valid_terms``) and carries
  ``console_options`` gets a SECOND row, of TYPE ``console``, in addition to
  its own: the state that console line is in right now, read from the
  console server exactly the way otto's console term reads it (nudge Enter,
  classify the tail) — ``AT-LOGIN``, ``AT-PASSWORD``, ``LOGGED-IN``,
  ``SILENT`` or ``BUSY``. It is healthy only ``AT-LOGIN``. With
  ``--logout-consoles`` a console found ``LOGGED-IN`` or ``AT-PASSWORD`` is
  reset (Ctrl-C at a password prompt; up to three rounds of Ctrl-C, a wait
  for it to land, then Ctrl-D and Enter) and its row reports where the reset
  left it. No password is ever typed. A credential-less console (Zephyr) gets
  no second row: its own row already dials that console for the uptime, and
  a serial console serves one client, so a second dial would only hold the
  line busy again (its state row would also wait out the full 10 s budget,
  since a shell prompt that is not a login prompt is only knowable that
  way).

With ``--restart-qemu`` the script first restarts the ``zephyr-qemu-*``,
``zephyr-snmp-relay-*`` and ``busybox-qemu-*`` systemd units on each hop VM,
waits for the guests to boot, then runs the health check. Use it to recover a
wedged bed (e.g. after the embedded test gate reports "console wedged").

* **Guest units.** After the table, the report lists every guest unit systemd
  has restarted since its last start (``NRestarts``), with the last crash
  lines of its journal. A guest that crashes is restarted by its unit and
  answers its row as ``up``, so the count is what shows the crash. It does not
  change the exit status.

Exit status is non-zero if any host is unreachable/unresponsive.

Usage::

    uv run python scripts/lab_health.py
    uv run python scripts/lab_health.py --hosts tests/_fixtures/lab_data/tech1/lab.jsonnet
    uv run python scripts/lab_health.py --labs unix
    uv run python scripts/lab_health.py --restart-qemu
    uv run python scripts/lab_health.py --logout-consoles
"""

from __future__ import annotations

import argparse
import contextlib
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from otto.host.secret_wire import reveal  # noqa: E402
from otto.labs.errors import LabRepositoryError  # noqa: E402
from otto.utils import WaitTimeoutError, wait_for  # noqa: E402
from scripts._lab_document import (  # noqa: E402
    add_labs_argument,
    entry_host_id,
    read_cell_document,
    requested_only_labs,
    resolve_labs,
)
from scripts._lab_document import cell_hosts as _load_hosts  # noqa: E402 — the one host walk
from scripts.bed.ubuntu_ready import Answer, OnHop, unit_state  # noqa: E402
from scripts.render_chaos_guest_seed import UbuntuGuest  # noqa: E402
from scripts.render_chaos_guest_seed import module_guests as _module_guest_rows  # noqa: E402
from tests._fixtures.kmodcov_guests import GUESTS as _ON_DEMAND_GUESTS  # noqa: E402

DEFAULT_HOSTS = Path("tests/_fixtures/lab_data/tech1/lab.jsonnet")

# Non-interactive SSH: no host-key prompts, no known_hosts churn (the lab VMs
# get rebuilt often), quiet, and a bounded connect so a dead VM fails fast.
_SSH_OPTS = [
    "-o",
    "StrictHostKeyChecking=no",
    "-o",
    "UserKnownHostsFile=/dev/null",
    "-o",
    "LogLevel=ERROR",
    "-o",
    "ConnectTimeout=10",
]

# Flag a Unix VM whose clock differs from this host by more than this (seconds).
_DRIFT_WARN_S = 2.0

# Boot settle after a restart: Zephyr guests are up in ~5 s, but the
# BusyBox guests boot a full Linux kernel under TCG on a 2-core VM and
# need ~15-30 s before telnetd answers.
_RESTART_SETTLE_S = 20

# A hopped Unix guest (the chaos guest) boots a full Ubuntu under TCG: after a
# restart, or an interrupted reboot, poll for its sshd this long, every
# ``_GUEST_POLL_S`` seconds. It bounds sshd answering after a UNIT restart (a
# cold QEMU start); tests/e2e/chaos/_bed.py's ``wait_for_new_boot`` bounds a new
# boot id after a guest reboot, which also sits out a shutdown hold of up to
# 90 s, so its window is the longer one.
_GUEST_BOOT_S = 300
_GUEST_POLL_S = 10.0

# SSH budget for the AUTHENTICATED console probe. Its four bounded reads (three
# login steps at `step` = 8 s, then uptime at 0.75 * step = 6 s) can spend 30 s
# before it gives up and prints "OK login", which overruns `_run_ssh`'s 25 s
# default — and an ssh timeout there reports HOP-FAIL for a guest that is
# merely slow to answer, i.e. the loudest possible verdict for the mildest
# possible fault. Raise both together if those budgets ever change. The
# credential-less call keeps the default; nothing about it got slower.
_LOGIN_PROBE_SSH_TIMEOUT_S = 45.0

# Runs on the hop VM (which has python3) to probe a guest's sshd: argv is
# ``addr port``. Prints "OK <banner line>" when the first bytes start with
# "SSH-", "NOBANNER" when the socket opened but nothing SSH-like arrived, and
# "CONNFAIL <reason>" when it did not open.
_SSH_BANNER_PROBE = """
import socket, sys
try:
    s = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=10)
except OSError as e:
    print("CONNFAIL", e)
    sys.exit(0)
s.settimeout(10)
try:
    data = s.recv(64)
except OSError:
    data = b""
s.close()
line = data.decode("ascii", "replace").splitlines()[0] if data else ""
print("OK", line) if line.startswith("SSH-") else print("NOBANNER")
"""

# What `kernel uptime` answers on every Zephyr guest.
UPTIME_PATTERN = r"Uptime:\s*(\d+)\s*ms"

# Runs on the hop VM (which has python3) to probe a guest telnet console: open
# the port, nudge the shell, and read what comes back. Prints one of
# "OK <ms>" (an uptime, in milliseconds — from a Zephyr "Uptime: N ms" line, or
# from /proc/uptime once the login branch below has a shell) / "OK login" (a
# telnet login prompt and nothing more: alive and answering, but this probe
# could not get past it) / "OK refused" (the console REFUSED the credentials
# the guest's own lab entry carries — see the login branch) / "OK ?" (talking,
# but neither shape) / "NOOUT" (TCP open but the guest emitted nothing — the
# classic wedge) / "CONNFAIL <err>".
#
# The port is argv[2], NOT hardcoded: the BusyBox guests expose their in-guest
# telnetd on :23 (reached over their TAPs), but the ARM Zephyr consoles are a
# UART bridged to a telnet listener on the console server's 127.0.0.1 at
# console_options.port (2323+). A hardcoded :23 would connect to the server's
# own telnetd and report a false "up" — so the caller passes the port.
#
# argv[3]/argv[4] are an OPTIONAL user/password, and supplying them selects a
# different probe entirely: log in, then read /proc/uptime. Only the BusyBox
# bed guests get them, because only they carry creds of their own (see
# `_check_embedded`). The reason the login is worth the extra reads: the
# guests run under `Restart=always` — a guest kernel panic exits qemu with
# status 0 under -no-reboot, so systemd's only workable policy restarts it —
# and a freshly restarted guest serves the very same "<host> login: " banner as
# one that has been healthy for a day. Without an uptime, "OK login" cannot
# tell a stable bed from one silently panic-looping, which is the bed's actual
# failure mode. The one thing this branch must never print is an uptime it did
# not read.
#
# A login that does not reach a shell fails in two ways, and they are two
# findings, not one. A console that goes QUIET — no challenge, no answer, an
# EOF — keeps the "OK login" fallback: the unauthenticated sighting is still
# true, this probe simply could not measure further, and printing anything
# worse would turn a slow guest into a false alarm. A console that REFUSES the
# credentials is different in kind: those creds come from the guest's own
# committed lab entry, so a refusal is deterministic evidence that the image's
# /etc/shadow and the lab data disagree — a broken credential bake. That prints
# "OK refused" and `_check_embedded` renders it as a not-ok row, which is spec
# §6's requirement that a bad bake fail `vm-health` by name instead of
# surfacing later as the first bed test's login failure.
#
# The credential-less call is untouched, byte for byte. The Zephyr consoles
# reach this same script and have no login to offer; typing a username at that
# shell is the regression this arrangement exists to prevent.
CONSOLE_PROBE = (
    r"""
import re, socket, sys, time
ip = sys.argv[1]
port = int(sys.argv[2])
user, password = (sys.argv[3], sys.argv[4]) if len(sys.argv) > 4 else ("", "")
# Seconds each login step may wait. argv[5] is a TEST AFFORDANCE and nothing
# else: `_check_embedded` never passes it, so every real probe runs on the 8/6
# defaults that `_LOGIN_PROBE_SSH_TIMEOUT_S` is sized against. It exists because
# the branch worth testing -- a console that answers `login:` and then goes
# quiet -- is only reachable by letting a budget expire, and a suite that waits
# 8 real seconds to watch that happen pays it on every hostless gate and every
# CI interpreter. Shortening the budget keeps the observation exactly as it was
# (the console is held open and silent; the probe still times out) and only
# changes how long the test stares at it.
step = float(sys.argv[5]) if len(sys.argv) > 5 else 8.0
uptime_budget = step * 0.75
try:
    s = socket.create_connection((ip, port), timeout=4)
except Exception as e:
    print("CONNFAIL", e)
    raise SystemExit(0)
s.settimeout(4)

def read_until(needles, budget):
    # Read until one of *needles* (lowercase bytes) shows up in the accumulated
    # buffer, or *budget* seconds pass. Returns (needle_or_None, buffer). The
    # needles are ordered by the caller and checked in that order, so a refusal
    # marker is recognised ahead of a prompt character that may share a chunk
    # with it.
    end = time.time() + budget
    buf = b""
    while True:
        left = end - time.time()
        if left <= 0:
            return None, buf
        try:
            s.settimeout(left)
            chunk = s.recv(512)
        except Exception:
            return None, buf
        if not chunk:
            return None, buf
        buf += chunk
        low = buf.lower()
        for n in needles:
            if n in low:
                return n, buf

if user:
    hit, seen = read_until([b"login:"], step)
    if hit is None:
        print("OK ?" if seen else "NOOUT")
        raise SystemExit(0)
    s.sendall(user.encode() + b"\r\n")
    hit, _ = read_until([b"password:"], step)
    if hit is None:
        print("OK login")
        raise SystemExit(0)
    s.sendall(password.encode() + b"\r\n")
    # "incorrect" and a second "login:" are how a refusal announces itself, and
    # "#" is the ash root prompt. Three outcomes, three verdicts: a refusal is a
    # broken credential bake and says so; a timeout or an EOF (hit is None) is
    # an unmeasurable console and keeps the "OK login" fallback; only "#" is a
    # shell to read an uptime from. See the note above the script for why those
    # first two must not be collapsed.
    #
    # Listed refusal-first because read_until scans its needles in order, so a
    # buffer holding both resolves to the refusal. That precedence now picks a
    # VERDICT rather than merely stopping the probe, so what makes it safe is
    # worth stating: the guest images bake no /etc/motd and no /etc/issue
    # (`scripts/build_busybox_guest_images.py` writes passwd/shadow/group and
    # nothing else), so the only thing between the password and the "#" is
    # BusyBox's own ash banner, which contains neither needle.
    hit, _ = read_until([b"incorrect", b"login:", b"#"], step)
    if hit in (b"incorrect", b"login:"):
        print("OK refused")
        raise SystemExit(0)
    if hit != b"#":
        print("OK login")
        raise SystemExit(0)
    s.sendall(b"cat /proc/uptime\r\n")
    end = time.time() + uptime_budget
    up = None
    buf = b""
    while up is None:
        left = end - time.time()
        if left <= 0:
            break
        try:
            s.settimeout(left)
            chunk = s.recv(512)
        except Exception:
            break
        if not chunk:
            break
        buf += chunk
        # The whole /proc/uptime line, not a leading float: the command echo
        # and the prompt share this buffer, and "12.345 98.765" on a line of
        # its own is the only thing in it that is the file's contents.
        m = re.search(rb"(?m)^\s*(\d+\.\d+)\s+\d+\.\d+\s*$", buf)
        if m:
            up = round(float(m.group(1)) * 1000)
    try:
        s.sendall(b"exit\r\n")
    except Exception:
        pass
    s.close()
    print("OK", up if up is not None else "login")
    raise SystemExit(0)

try:
    s.sendall(b"\r\nkernel uptime\r\n")
    time.sleep(1.2)
    data = b""
    while True:
        chunk = s.recv(512)
        if not chunk:
            break
        data += chunk
except Exception:
    pass
finally:
    s.close()
if not data:
    print("NOOUT")
else:
    m = re.search(rb'"""
    + UPTIME_PATTERN
    + r"""', data)
    if m:
        print("OK", m.group(1).decode())
    elif b"login:" in data:
        print("OK login")
    else:
        print("OK", "?")
"""
)

# Budget, in seconds, the console-state probe waits for a prompt after each
# thing it sends — otto's `console_options.login_timeout` default, so the row
# reports what otto's own console term would see.
_CONSOLE_STATE_BUDGET_S = 10.0

# SSH budget for the console-state probe: its hard hold ceiling (34.5 s at the
# default budget, see HOLD below) plus its 4 s connect and the ssh/python
# startup around it. Raise both together.
_CONSOLE_STATE_SSH_TIMEOUT_S = 50.0

# Runs on the console SERVER (which has python3) against its own loopback
# console port — the address otto's `dial: ssh` mode reaches — and prints the
# state that line is in: AT-LOGIN / AT-PASSWORD / LOGGED-IN / SILENT / BUSY, or
# "CONNFAIL <err>". It is otto.host.console's state machine restated, stdlib
# only, because nothing of otto exists on the server: settle 0.5 s (discarded),
# nudge "\r", read until a prompt ends the buffer or the budget runs out, then
# classify the ANSI-stripped, line-end-trimmed tail with the unix OS profile's
# two prompt patterns. Keep the patterns in step with UNIX_LOGIN_PROMPT /
# UNIX_PASSWORD_PROMPT in src/otto/host/os_profile.py.
#
# argv: addr port [budget] [reset]. With "reset", a line found AT-LOGIN is
# nudged once more (getty re-prints its prompt; login(1)'s own retry prompt,
# which looks the same, asks Password: and is then reset), and a line found AT-PASSWORD or
# LOGGED-IN is walked back to its login prompt the way ConsoleClient.reset()
# does it — Ctrl-C at a password prompt (login(1) exits and getty respawns a
# clean prompt; an Enter would leave login(1)'s own retry prompt, which answers
# the next nudge with Password:), then up to three rounds of Ctrl-C, a wait of
# up to STEP for it to land (its ^C echo or a redrawn prompt), then Ctrl-D and
# Enter, classifying after each and stopping at the first login prompt (the
# wait because a tty's ISIG handling of Ctrl-C flushes its input queue: a
# Ctrl-D that arrives before the interrupt is handled is discarded, measured
# on test2's bash) — and a second line says "RESET-OK" or
# "RESET-FAILED <tail>", quoting the last thing the line actually said. The
# probe never types a password; it has none.
#
# Each reset step waits at most STEP = min(budget, 3) s: a getty respawns in
# well under a second, so a full login_timeout per step would only stretch the
# hold. A LOGGED-IN decision always spends the whole budget (no prompt ever
# ends that read), so the hold ceiling is sized to leave every step its own
# real wait after it: HOLD = settle + budget + 2 * STEP + ROUNDS * 2 * STEP,
# 34.5 s at the default budget. A serial console serves ONE client, so the probe never
# holds it past HOLD from connect — a step the deadline would starve is not
# sent at all — and it closes its socket on every path rather than leaving
# that to the interpreter's exit.
_CONSOLE_STATE_PROBE = r"""
import re, socket, sys, time
addr, port = sys.argv[1], int(sys.argv[2])
budget = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0
reset = len(sys.argv) > 4 and sys.argv[4] == "reset"
SETTLE, ROUNDS, WINDOW = 0.5, 3, 4096
STEP = min(budget, 3.0)
HOLD = SETTLE + budget + 2 * STEP + ROUNDS * 2 * STEP
ANSI = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][0-9A-Za-z]|\x1b[@-Z\\-_]"
)
LOGIN, PASSWORD = re.compile(r"login: ?$"), re.compile(r"[Pp]assword: ?$")
LANDED = re.compile(r"\^C|[$#>%] ?$")

def classify(buf):
    tail = ANSI.sub("", buf[-WINDOW:].decode("utf-8", "replace")).rstrip("\r\n\x00")
    if LOGIN.search(tail):
        return "AT-LOGIN"
    if PASSWORD.search(tail):
        return "AT-PASSWORD"
    return None

try:
    s = socket.create_connection((addr, port), timeout=4)
except OSError as e:
    print("CONNFAIL", e)
    raise SystemExit(0)
deadline = time.monotonic() + HOLD

def send(data):
    try:
        s.sendall(data)
        return True
    except OSError:
        return False

def collect(wait, stop):
    # (bytes, eof): read until stop(buf) holds, EOF, or wait (clamped to HOLD).
    end = min(time.monotonic() + wait, deadline)
    buf = b""
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return buf, False
        s.settimeout(left)
        try:
            chunk = s.recv(4096)
        except socket.timeout:
            return buf, False
        except OSError:
            return buf, True
        if not chunk:
            return buf, True
        buf += chunk
        if stop(buf):
            return buf, False

try:
    _, eof = collect(SETTLE, lambda b: False)
    if eof or not send(b"\r"):
        print("BUSY")
        raise SystemExit(0)
    buf, eof = collect(budget, lambda b: classify(b) is not None)
    state = classify(buf) or ("BUSY" if eof else "LOGGED-IN" if buf else "SILENT")
    if reset and state == "AT-LOGIN" and send(b"\r"):
        # Confirm it is getty's prompt: login(1)'s own retry prompt looks the
        # same but takes this Enter as an empty username and asks Password:.
        buf, eof = collect(STEP, lambda b: classify(b) is not None)
        state = classify(buf) or ("BUSY" if eof else "LOGGED-IN" if buf else "SILENT")
    print(state, flush=True)
    if not reset or state not in ("AT-PASSWORD", "LOGGED-IN"):
        raise SystemExit(0)
    at_login = lambda b: classify(b) == "AT-LOGIN"
    landed = lambda b: at_login(b) or LANDED.search(
        ANSI.sub("", b[-WINDOW:].decode("utf-8", "replace")).rstrip("\r\n")
    ) is not None
    done, eof, last = False, False, buf
    if state == "AT-PASSWORD" and send(b"\x03"):
        buf, eof = collect(STEP, at_login)
        last = buf or last
        done = at_login(buf)
    rounds = 0
    while not done and not eof and rounds < ROUNDS:
        if time.monotonic() >= deadline or not send(b"\x03"):
            break
        rounds += 1
        buf, eof = collect(STEP, landed)
        last = buf or last
        done = at_login(buf)
        if done or eof or time.monotonic() >= deadline or not send(b"\x04\r"):
            break
        buf, eof = collect(STEP, at_login)
        last = buf or last
        done = at_login(buf)
    if done:
        print("RESET-OK")
    else:
        tail = ANSI.sub("", last[-200:].decode("utf-8", "replace")).strip()
        print("RESET-FAILED", repr(tail[-60:]))
    raise SystemExit(0)
finally:
    s.close()
"""


def _ssh_user_pass(creds: list[dict]) -> tuple[str, str]:
    """Pick the SSH login. Prefer ``vagrant``; otherwise the first cred entry.

    The password is unwrapped for the ``sshpass`` command by otto's one unwrap
    (:func:`otto.host.secret_wire.reveal`, no newline), and only the chosen one.
    """
    cred = next((c for c in creds if c["login"] == "vagrant"), creds[0])
    return cred["login"], reveal(cred["password"], newline="")


def _run_ssh(
    ip: str, user: str, password: str, remote_cmd: str, timeout: float = 25.0
) -> tuple[int, str, str]:
    """Run ``remote_cmd`` on ``ip`` over password SSH. Returns (rc, out, err)."""
    cmd = ["sshpass", "-p", password, "ssh", *_SSH_OPTS, f"{user}@{ip}", remote_cmd]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603 — trusted args
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"ssh timed out after {timeout:.0f}s"


def _on_hop(hop: dict) -> OnHop:
    """Return the way to run one command on *hop*: ssh with its credentials, argv quoted.

    The one way the scripts ask a hop for a unit's state, the health check, the restart and the
    module guests' start included.
    """
    user, password = _ssh_user_pass(hop["creds"])

    def on(argv: Sequence[str]) -> Answer:
        status, out, err = _run_ssh(hop["ip"], user, password, shlex.join(argv))
        return Answer(status, out, err)

    return on


def forward_command(hop: dict, forward: str) -> list[str]:
    """Return the ssh command that holds the local *forward* (``-L``'s value) through *hop*."""
    user, password = _ssh_user_pass(hop["creds"])
    options = [*_SSH_OPTS, "-o", "ExitOnForwardFailure=yes", "-N", "-L", forward]
    return ["sshpass", "-p", password, "ssh", *options, f"{user}@{hop['ip']}"]


def _host_id(host: dict) -> str:
    """Compose otto's host id from *host*'s element/board/slot fields.

    Delegates to :func:`otto.host.remote_host.make_host_id`, the single source
    of the id format (the Makefile runs this script under ``uv run``, so otto
    is importable). A host with no ``board`` — every Unix VM and every Zephyr
    guest since the board was dropped from the lab data — has the bare element
    as its id; the element's ``id`` is data and never part of it.
    """
    return entry_host_id(host)


def _hop_index(hosts: list[dict]) -> dict[str, dict]:
    """Map an otto host id to its host entry, for hop lookups by ``hop`` value."""
    return {_host_id(h): h for h in hosts}


def direct_ssh_host_ids(path: Path, labs: list[str] | None = None) -> list[str]:
    """Return the ids of the lab file's hosts this script reaches directly over SSH.

    The bed reap's host set (``scripts/bed_reap.py``): the one rule
    :func:`_is_ssh_host` spells, over the same flattened entries. *labs* is
    the run's view (``None``: the whole file).
    """
    return [_host_id(h) for h in _load_hosts(path, labs) if _is_ssh_host(h)]


def hopped_ssh_host_ids(path: Path, labs: list[str] | None = None) -> list[str]:
    """Return the ids of the lab file's hosts :func:`_is_hopped_unix` selects.

    Beside :func:`direct_ssh_host_ids`: the bed reap composes the two.
    """
    return [_host_id(h) for h in _load_hosts(path, labs) if _is_hopped_unix(h)]


def _has_creds(host: dict) -> bool:
    """Say whether *host* carries login credentials of its own.

    The one reading of ``creds`` that routing and the console-row decision
    share: an absent key and an empty list both mean none.
    """
    return bool(host.get("creds"))


def _is_ssh_host(host: dict) -> bool:
    """Return True if we log in directly over SSH (the ``UnixHost`` family).

    Route on shape, not on ``os_type`` literals (see the history below).
    Two shapes are NOT direct-SSH: an embedded console (no ``creds`` of
    its own — it borrows the hop's), and a hop-fronted guest that carries
    its own creds but is only reachable from inside its hop (the BusyBox
    bed guests: ``ip`` is the hop's loopback, so a direct SSH from here
    would hit the wrong machine entirely). A host with creds and NO hop
    stays on the SSH path.

    The history the ``os_type`` half of that rule comes from: the SSH probe
    dereferences the host's own ``creds``, and keying the routing on
    ``os_type == "embedded"`` silently misrouted every console — straight into
    a ``KeyError('creds')`` — once the lab data moved to ``os_type: "zephyr"``
    (commit 41cf70c). Shape-based routing survives the next os_type rename;
    it is also why the BusyBox guests, which ARE ``os_type: "unix"``, need no
    new literal here — their hop is what routes them.
    """
    return _has_creds(host) and not host.get("hop")


def _check_unix(host: dict) -> dict:
    """Reachability + clock drift for a Unix VM."""
    user, password = _ssh_user_pass(host["creds"])
    before = time.time()
    rc, out, err = _run_ssh(host["ip"], user, password, "date -u +%s.%N")
    after = time.time()
    if rc != 0 or not out:
        return {"ok": False, "status": "UNREACHABLE", "info": err or f"rc={rc}"}
    try:
        remote_epoch = float(out.split()[0])
    except (ValueError, IndexError):
        return {"ok": False, "status": "BAD-CLOCK", "info": out[:40]}
    # Compare the remote clock to the midpoint of the request window to absorb
    # most of the round-trip latency.
    drift = remote_epoch - (before + after) / 2
    iso = datetime.fromtimestamp(remote_epoch, timezone.utc).strftime("%H:%M:%S")
    return {"ok": True, "status": "up", "info": f"{iso}Z", "drift": drift}


def _run_probe_on_hop(
    hop: dict, program: str, *args: str, timeout: float = 25.0
) -> tuple[int, str, str]:
    """Run the python3 *program* with *args* on *hop* over SSH; the ``_run_ssh`` triple."""
    user, password = _ssh_user_pass(hop["creds"])
    remote_cmd = f"python3 -c {shlex.quote(program)} " + " ".join(shlex.quote(a) for a in args)
    return _run_ssh(hop["ip"], user, password, remote_cmd, timeout=timeout)


def _is_hopped_unix(host: dict) -> bool:
    """Return True for a Unix host with its own creds behind a hop whose first term is ssh.

    The one rule for "hopped unix host" (the chaos guest). The BusyBox guests have
    the same hop and creds but list ``telnet`` first, so they stay on the console path.
    """
    return (
        host.get("os_type", "unix") == "unix"
        and bool(host.get("hop"))
        and _has_creds(host)
        and (host.get("valid_terms") or ["ssh", "telnet"])[0] == "ssh"
    )


def _check_hopped_unix(host: dict, hops: dict[str, dict]) -> dict:
    """Probe a hopped Unix guest's sshd by banner, from its hop.

    A module guest that is on demand or not provisioned is a stopped row first
    (:func:`_on_demand_stopped`); one whose unit is enabled is probed, so a dead one fails.
    """
    stopped = _on_demand_stopped(host, hops)
    if stopped is not None:
        return stopped
    hop_name = host["hop"]
    hop = hops.get(hop_name)
    if hop is None:
        return {"ok": False, "status": "NO-HOP", "info": f"hop {hop_name!r} not in lab"}
    rc, out, err = _run_probe_on_hop(hop, _SSH_BANNER_PROBE, host["ip"], "22")
    if rc != 0:
        return {"ok": False, "status": "HOP-FAIL", "info": err or f"rc={rc}"}
    if out.startswith("OK"):
        return {"ok": True, "status": "up", "info": out[3:43] or "sshd"}
    if out.startswith("NOBANNER"):
        return {"ok": False, "status": "WEDGED", "info": "TCP open, no SSH banner"}
    return {"ok": False, "status": "DOWN", "info": out[:40] or "no sshd"}


def wait_for_hopped_ssh(
    host: dict, hops: dict[str, dict], *, timeout: float = _GUEST_BOOT_S
) -> dict:
    """Poll :func:`_check_hopped_unix` until ``up`` or *timeout*; the last result.

    A ``STOPPED`` row ends the wait at once: nothing will start that guest.

    Shared by the restart path and the bed reap: a guest interrupted mid-reboot
    is booting, not gone.
    """
    result: dict = {}

    def booted() -> bool:
        result.clear()
        result.update(_check_hopped_unix(host, hops))
        return result["status"] in ("up", _ON_DEMAND_STOPPED)

    with contextlib.suppress(WaitTimeoutError):
        wait_for(booted, timeout, interval=_GUEST_POLL_S, on_timeout="guest sshd never answered")
    return result


def own_row_dials_console(host: dict) -> bool:
    """Say whether *host*'s own row probes its serial console rather than an in-guest telnetd.

    True for a credential-less entry with ``console_options`` (the Zephyr
    consoles): it has no telnetd of its own, so :func:`_check_embedded` dials
    the console port itself. A serial console serves ONE client, so such an
    entry gets no separate console row — see :func:`_has_console_row`.
    """
    return bool(host.get("console_options")) and not _has_creds(host)


def console_target(host: dict) -> tuple[str, str, int]:
    """Return ``(server, address, port)``: where a guest's console is dialled, from *server*.

    THE one decision of it, for the health row and for the bed's bring-up. A guest whose own row
    dials a serial console answers on its console server's loopback at the console's port; any
    other, at its own address over its hop, on its in-guest telnetd (:23 unless the entry's
    ``telnet_options`` name another port).
    """
    if own_row_dials_console(host):
        console = host["console_options"]
        return console["server"], "127.0.0.1", console["port"]
    return host.get("hop", ""), host["ip"], host.get("telnet_options", {}).get("port", 23)


def _check_embedded(host: dict, hops: dict[str, dict]) -> dict:
    """Console responsiveness + uptime for a QEMU guest reached through its hop."""
    # A `term: "console"` host carries `console_options` (server + port): the
    # console-term dials that server's OWN loopback telnet listener — the
    # zephyr hop's ARM QEMU unit now binds it to 127.0.0.1 rather than the
    # guest's own TAP address — instead of dialing the guest directly. This
    # takes over the probe ONLY for a credential-less (Zephyr-shaped) console:
    # a host that also carries its own `creds` (e.g. bb1350, whose console is
    # a SECOND way in alongside its in-guest telnetd) keeps its in-guest
    # telnetd probe here and gets a separate console row from
    # `_check_console`. Creds is what discriminates the shapes, same as
    # `_is_ssh_host`'s rule: both entries list `console` in `valid_terms`, so
    # the term menu cannot tell them apart. `own_row_dials_console` is that
    # rule, and `_has_console_row` reads it too, so the credential-less
    # console this row dials is never dialled a second time.
    stopped = _on_demand_stopped(host, hops)
    if stopped is not None:
        return stopped
    hop_name, addr, port = console_target(host)
    hop = hops.get(hop_name)
    if hop is None:
        kind = "console server" if own_row_dials_console(host) else "hop"
        return {"ok": False, "status": "NO-HOP", "info": f"{kind} {hop_name!r} not in lab"}
    probe_args = [addr, str(port)]
    # A guest carrying creds of ITS OWN can be logged into for a real uptime;
    # that is the BusyBox bed's shape. A Zephyr console carries none (it
    # borrows its hop's, which are already in `user`/`password` above and are
    # the wrong credentials for the guest anyway), so it keeps the two-argument
    # call and the default budget — byte-identical to before this branch
    # existed. Read off the entry's shape, never an os_type literal, for the
    # same reason `_is_ssh_host` does.
    guest_login = ""
    if _has_creds(host):
        guest_user, guest_password = _ssh_user_pass(host["creds"])
        guest_login = guest_user
        probe_args += [guest_user, guest_password]
        rc, out, err = _run_probe_on_hop(
            hop, CONSOLE_PROBE, *probe_args, timeout=_LOGIN_PROBE_SSH_TIMEOUT_S
        )
    else:
        rc, out, err = _run_probe_on_hop(hop, CONSOLE_PROBE, *probe_args)
    if rc != 0:
        return {"ok": False, "status": "HOP-FAIL", "info": err or f"rc={rc}"}
    if out.startswith("OK"):
        parts = out.split()
        ms = parts[1] if len(parts) > 1 else "?"
        if ms == "refused":
            # The console answered, and it turned away the login committed in
            # this guest's OWN lab entry. Not-ok on purpose (spec §6): the row
            # names the guest and the credential, so a bad `/etc/shadow` bake
            # fails `vm-health` here rather than surfacing an hour later as the
            # first bed test's login failure. The probe prints this for the
            # refusal needles ONLY -- a console that merely goes quiet still
            # arrives as `login` below and is still reported healthy.
            return {
                "ok": False,
                "status": "BAD-CREDS",
                "info": f"{guest_login or '?'} login refused",
            }
        if ms == "login":
            return {"ok": True, "status": "up", "info": "login prompt"}
        uptime = f"up {int(ms) // 1000}s" if ms.isdigit() else "up ?"
        return {"ok": True, "status": "up", "info": uptime}
    if out.startswith("NOOUT"):
        return {"ok": False, "status": "WEDGED", "info": "TCP open, no shell output"}
    return {"ok": False, "status": "DOWN", "info": out[:40] or "no console"}


# The kmodcov guests behind test1 run only while a test needs one: each is the
# instance ``kmodcov-guest@<element>`` of a template nothing enables
# (see docs/architecture/subsystems/kmodcov-guests.md, section Lifetime). Stopped is their
# normal state, so it is reported and never fails the check, nor the bed reap's
# console reset; a started one is probed like any other guest. Any state but
# `active` reads as stopped, `failed` (a guest that crashed) and a test1 never
# provisioned (`inactive`) included: a state other than `inactive` is named in
# the info column.
_ON_DEMAND_UNIT = "kmodcov-guest@{}.service"
_ON_DEMAND_STOPPED = "STOPPED"


def on_demand(unit_file_state: str) -> bool:
    """Say whether a module guest's unit is on demand: anything but ``enabled``.

    THE one decision of it: the health row, the restart, the reap's settling of the guests and
    the start command ask it. An enabled unit starts with the bed (a runner's); any other is
    started by the lane that needs it and stopped between runs.
    """
    return unit_file_state != "enabled"


def _module_guest(host: dict) -> UbuntuGuest | None:
    """Return the module guest's table row *host* is, else None."""
    return next((g for g in _module_guest_rows() if g.element == host.get("element")), None)


def _module_guest_stopped(guest: UbuntuGuest, hop: dict) -> dict | None:
    """Return the stopped row of *guest*'s unit (on demand, or not provisioned), else None.

    None: the unit is active, or enabled and not running (the normal probe then fails it).
    """
    state, error = unit_state(_on_hop(hop), guest.unit, hop["element"])
    if error:
        return {"ok": False, "status": "HOP-FAIL", "info": error}
    if state["ActiveState"] == "active":
        return None
    if state["LoadState"] == "not-found":
        return {"ok": True, "status": _ON_DEMAND_STOPPED, "info": "not provisioned"}
    if not on_demand(state.get("UnitFileState", "")):
        return None
    info = (
        "on demand" if state["ActiveState"] == "inactive" else f"on demand, {state['ActiveState']}"
    )
    return {"ok": True, "status": _ON_DEMAND_STOPPED, "info": info[:17]}


def _on_demand_stopped(host: dict, hops: dict[str, dict]) -> dict | None:
    """Return the row of an on-demand guest whose unit is not active, else None.

    None means "probe it normally": the host is not an on-demand guest, or its
    unit is active. A hop that cannot be asked is a failed row, never a pass.
    A module guest is on demand when its unit is not enabled (:func:`on_demand`); a kmodcov
    guest always is.
    """
    guest = _module_guest(host)
    if guest is None and host["element"] not in _ON_DEMAND_GUESTS:
        return None
    hop_name = host.get("hop", "")
    hop = hops.get(hop_name)
    if hop is None:
        return {"ok": False, "status": "NO-HOP", "info": f"hop {hop_name!r} not in lab"}
    if guest is not None:
        return _module_guest_stopped(guest, hop)
    user, password = _ssh_user_pass(hop["creds"])
    unit = _ON_DEMAND_UNIT.format(host["element"])
    rc, out, err = _run_ssh(hop["ip"], user, password, f"systemctl is-active {shlex.quote(unit)}")
    state = out.strip()
    if state == "active":
        return None
    # `systemctl is-active` exits 3 for a unit that is not running; an empty
    # answer is ssh failing, not the unit's state.
    if not state:
        return {"ok": False, "status": "HOP-FAIL", "info": err or f"rc={rc}"}
    # Within the 18-wide info column, so the row stays aligned.
    info = "on demand" if state == "inactive" else f"on demand, {state}"[:17]
    return {"ok": True, "status": _ON_DEMAND_STOPPED, "info": info}


def _has_console_row(host: dict) -> bool:
    """Say whether *host* gets a second, TYPE ``console``, row from :func:`_check_console`.

    It must offer ``console`` in its term menu and name where it is served,
    and its own row must not already have dialled that console
    (:func:`own_row_dials_console`): a second dial of a single-client port
    would hold it for another settle plus the full budget, during which any
    otto run sees the line busy, to report nothing the own row's uptime did
    not already show.
    """
    return (
        bool(host.get("console_options"))
        and "console" in host.get("valid_terms", [])
        and not own_row_dials_console(host)
    )


# What each console state means in the report's info column.
_CONSOLE_STATE_INFO = {
    "AT-LOGIN": "login prompt",
    "AT-PASSWORD": "password prompt",
    "LOGGED-IN": "shell / no prompt",
    "SILENT": "no bytes",
    "BUSY": "port held",
}


CONSOLE_RECOVERY = {
    "SILENT": "`make qemu-restart` (the guest is not answering)",
    "DOWN": "`make qemu-restart` (the guest is not answering)",
    "BUSY": "`make bed-status` (another client holds the console port)",
    "HOP-FAIL": "`make vm-health` (the console server did not answer)",
    "NO-HOP": "`make vm-health` (the console server is not in the lab)",
}
"""What recovers a console :func:`_check_console` could not bring to ``login:``, by
status; any other status (a reset that failed) is ``make console-logout``'s to retry."""


def console_recovery(status: str) -> str:
    """Name what to run for a console left at *status*, for a report line."""
    return CONSOLE_RECOVERY.get(status, "`make console-logout`")


def _console_state_args(console: dict) -> list[str]:
    """Return what :data:`_CONSOLE_STATE_PROBE` is given for the console *console* serves."""
    return ["127.0.0.1", str(int(console["port"])), f"{_CONSOLE_STATE_BUDGET_S:g}"]


def console_state_probe(host: dict) -> tuple[str, str, list[str]] | None:
    """Return ``(server, script, args)`` that reads *host*'s second, serial console, or None.

    For the bed's bring-up, which runs it on the console server: the script prints the console's
    state on its first line, ``AT-LOGIN`` for one that answers. None for a host with no ``console``
    row (:func:`_has_console_row`).
    """
    if not _has_console_row(host):
        return None
    console = host["console_options"]
    return console["server"], _CONSOLE_STATE_PROBE, _console_state_args(console)


def _check_console(host: dict, hops: dict[str, dict], *, logout: bool) -> dict:
    """Report the state of *host*'s serial console, optionally resetting it to ``login:``.

    SSHes to the console SERVER (``console_options.server``) and runs
    :data:`_CONSOLE_STATE_PROBE` against that server's ``127.0.0.1`` at
    ``console_options.port`` — the address otto's ``dial: ssh`` mode uses.
    Only an entry that logs in (carries its own ``creds``) reaches here — a
    credential-less console is its own row's probe (see
    :func:`_has_console_row`), so a Zephyr shell is never sent the reset,
    where Ctrl-D is not a logout — and it is healthy only ``AT-LOGIN``.
    *logout* asks the probe to reset a ``LOGGED-IN`` / ``AT-PASSWORD`` line.
    No password is sent to the probe.

    Raises:
        ValueError: *host* is a credential-less console. Its own row already
            holds that line, and the reset would send Ctrl-D to a Zephyr
            shell; :func:`_has_console_row` never routes one here, so a call
            that does is a routing defect to fix, not a row to report.
    """
    if own_row_dials_console(host):
        msg = f"{host.get('element', '?')}: a credential-less console is probed by its own row"
        raise ValueError(msg)
    stopped = _on_demand_stopped(host, hops)
    if stopped is not None:
        return stopped
    console = host["console_options"]
    server_name = console["server"]
    server = hops.get(server_name)
    if server is None:
        return {
            "ok": False,
            "status": "NO-HOP",
            "info": f"console server {server_name!r} not in lab",
        }
    probe_args = _console_state_args(console)
    if logout:
        probe_args.append("reset")
    rc, out, err = _run_probe_on_hop(
        server, _CONSOLE_STATE_PROBE, *probe_args, timeout=_CONSOLE_STATE_SSH_TIMEOUT_S
    )
    if rc != 0:
        return {"ok": False, "status": "HOP-FAIL", "info": err or f"rc={rc}"}
    lines = out.splitlines() or [""]
    state = lines[0].strip()
    if state not in _CONSOLE_STATE_INFO:
        return {"ok": False, "status": "DOWN", "info": state[:40] or "no answer"}
    if len(lines) > 1 and lines[1].startswith("RESET-OK"):
        return {
            "ok": True,
            "status": "AT-LOGIN",
            "info": f"reset from {state}",
            "reset_from": state,
        }
    if len(lines) > 1 and lines[1].startswith("RESET-FAILED"):
        # The quoted tail is too wide for the info column; it rides at the
        # end of the row instead, where nothing follows it.
        return {
            "ok": False,
            "status": state,
            "info": "reset failed",
            "detail": lines[1][len("RESET-FAILED") :].strip(),
        }
    return {"ok": state == "AT-LOGIN", "status": state, "info": _CONSOLE_STATE_INFO[state]}


def reset_console(host: dict, hosts: list[dict]) -> dict:
    """Bring the console of *host*, one that logs in, to its login prompt; the result row.

    *host* is its flattened lab entry, ``element`` included, and *hosts* the lab's
    flattened entries, among which its console server is found.
    """
    return _check_console(host, _hop_index(hosts), logout=True)


def reset_logged_in_consoles(
    lab_file: Path, labs: list[str] | None = None
) -> list[tuple[str, dict]]:
    """Reset every console that logs in to its login prompt; ``(element, result)`` per console.

    The consoles are the ones :func:`_print_report` gives a ``console`` row
    (:func:`_has_console_row`), each through :func:`reset_console`, so a Zephyr
    console is never dialled and a console already at ``login:`` costs two nudges
    (the probe's and the reset's confirm). The bed reap runs this on every reap
    but ``--full``'s, where ``make console-logout`` (the same reset plus the
    whole-bed health report) runs instead. *labs* is the run's view (``None``:
    the whole file).
    """
    hosts = _load_hosts(lab_file, labs)
    return [
        (host["element"], reset_console(host, hosts)) for host in hosts if _has_console_row(host)
    ]


GUEST_UNIT_GLOBS_BY_LAB: dict[str, tuple[str, ...]] = {
    "embedded": ("zephyr-qemu-*.service", "zephyr-snmp-relay-*.service"),
    "busybox": ("busybox-qemu-*.service",),
    "chaos": ("chaos-qemu-*.service",),
    "modules": ("bed-guest-*.service",),
}
"""The systemd units behind each lab's guests, as globs a hop expands against its loaded units.
A lab not named here (``unix``, ``kmodcov``) has no guest unit."""

GUEST_UNIT_GLOBS = tuple(glob for globs in GUEST_UNIT_GLOBS_BY_LAB.values() for glob in globs)
"""Every guest unit glob. With no view every hop gets every glob: one that matches nothing
there is a no-op. The restart (:func:`_restart_qemu`) and the restart report
(:func:`guest_unit_restarts`) both read it, through :func:`guest_unit_globs`."""


def guest_unit_globs(labs: list[str] | None = None) -> tuple[str, ...]:
    """Return the unit globs of the view *labs* (``None``: every glob), each once.

    A unit of a lab outside the view belongs to guests this run's bed does not
    have: restarting it would reset another run's guest, and its restart count
    would fail a lane that never used it.
    """
    if labs is None:
        return GUEST_UNIT_GLOBS
    return tuple(
        dict.fromkeys(
            glob for lab, globs in GUEST_UNIT_GLOBS_BY_LAB.items() if lab in labs for glob in globs
        )
    )


# What a guest's last crash looks like in its unit's journal, as a journalctl
# ``--grep`` pattern: Zephyr's fatal-error banner and the thread it names (a
# stack overrun under the stack guard reads ">>> ZEPHYR FATAL ERROR 2: Stack
# overflow" then "Current thread: 0x... (shell_telnet)"), and a Linux panic.
_CRASH_LINES = "ZEPHYR FATAL ERROR|Current thread|Kernel panic"

# Runs on a hop VM (which has python3): argv is the crash pattern, then the unit
# globs. Prints one "UNIT<TAB>id<TAB>NRestarts<TAB>ActiveEnterTimestamp" line per
# loaded unit a glob matches and, for a unit systemd has restarted, up to two
# "LOG<TAB>id<TAB>line" lines: the last journal lines matching the pattern, oldest
# first, colour codes removed. NRestarts counts systemd's own restarts
# (Restart=) since the unit was last started by hand, which sets it back to 0.
# Only a restarted unit's journal is read, and for 10 s at most: the BusyBox
# units log their whole console, and a search of all of them takes over 25 s.
_GUEST_UNITS_PROBE = r"""
import re, subprocess, sys
pattern, globs = sys.argv[1], sys.argv[2:]
show = subprocess.run(
    ["systemctl", "show", "-p", "Id", "-p", "NRestarts", "-p", "ActiveEnterTimestamp", *globs],
    capture_output=True, text=True,
).stdout
ANSI = re.compile(r"\x1b\[[0-9;]*m")
for block in show.split("\n\n"):
    unit = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
    if not unit.get("Id"):
        continue
    count = unit.get("NRestarts", "")
    print("UNIT", unit["Id"], count, unit.get("ActiveEnterTimestamp", ""), sep="\t")
    if not count.isdigit() or int(count) == 0:
        continue
    try:
        found = subprocess.run(
            ["journalctl", "-u", unit["Id"], "--no-pager", "-o", "cat", "-r", "-n", "2",
             "-g", pattern],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except subprocess.TimeoutExpired:
        found = ""
    for line in reversed(found.splitlines()):
        line = ANSI.sub("", line).strip()
        if line and not line.startswith("-- "):
            print("LOG", unit["Id"], line[:200], sep="\t")
"""


def _guest_hop_ids(hosts: list[dict]) -> list[str]:
    """Return the ids of the hops that front a guest, sorted.

    Console guests are selected by the SAME shape rule as ``_is_ssh_host`` /
    ``_print_report`` (credentials plus hop), never by an ``os_type``
    literal: keying on ``os_type == "embedded"`` silently matched nothing
    once the lab data moved to ``os_type: "zephyr"`` (commit 41cf70c), and
    would today miss the BusyBox guests, which are ``os_type: "unix"``.
    """
    return sorted({h["hop"] for h in hosts if not _is_ssh_host(h) and h.get("hop")})


def _hops_with_units(hosts: list[dict], globs: tuple[str, ...]) -> list[str]:
    """Return the guest hops to ask about *globs*: none when the view has no guest unit."""
    return _guest_hop_ids(hosts) if globs else []


GuestUnitSelection = tuple[list[str], tuple[str, ...]]
"""``(hops, globs)``: the guest hops to ask and the unit globs to ask them about."""


def _guest_unit_selection(hosts: list[dict], labs: list[str] | None) -> GuestUnitSelection:
    """Return ``(hops, globs)``: the guest hops to ask and the unit globs to ask them about.

    THE one decision of which guest units a view reads. The probe, the restart
    and the bed reap's choice of which recorded counts a narrower look may keep
    all take it from here (the reap through :func:`guest_unit_selection`).
    """
    globs = guest_unit_globs(labs)
    return _hops_with_units(hosts, globs), globs


def _unit_labs(lab_file: Path, labs: list[str] | None) -> list[str] | None:
    """Return the labs whose unit globs the view *labs* reads: the view, or the default labs.

    The hosts are loaded with the view as it was given (:func:`_load_hosts` knows the default
    itself). Only the globs need the names, and only a file with a requested-only lab has a
    default narrower than every glob: any other file keeps ``None``, as it always was.
    """
    if labs is not None or not requested_only_labs(read_cell_document(lab_file)):
        return labs
    return resolve_labs(lab_file, None)


def guest_unit_selection(lab_file: Path, labs: list[str] | None = None) -> GuestUnitSelection:
    """:func:`_guest_unit_selection` over the hosts of the view *labs*.

    No view is the whole bed's default labs (:func:`scripts._lab_document.resolve_labs`), not
    every lab of the file: the guests of a requested-only lab are not in it, so their units are
    neither probed nor restarted.
    """
    return _guest_unit_selection(_load_hosts(lab_file, labs), _unit_labs(lab_file, labs))


def guest_unit_restarts(
    lab_file: Path, labs: list[str] | None = None
) -> tuple[list[dict], list[tuple[str, str]]]:
    """Read how often systemd restarted each guest unit; ``(units, hops that did not answer)``.

    Over the lab file's hosts (:func:`_read_guest_units`): one SSH per hop
    that fronts a guest (:func:`_guest_hop_ids`), running
    :data:`_GUEST_UNITS_PROBE` over the view's :func:`guest_unit_globs`. Each unit is
    ``{"hop", "unit", "restarts", "since", "log"}``: ``restarts`` is the
    unit's ``NRestarts`` (systemd's own restarts since the unit was last
    started by hand), ``since`` when it last came up, and ``log`` the last
    crash lines of a restarted unit's journal. A guest that crashes is
    restarted by its unit (``Restart=``) and answers the next probe as
    healthy, so this count is the only thing that shows the crash. A hop that
    is not in the lab or did not answer is in the second list, as ``(hop, why)``.
    *labs* is the run's view (``None``: the whole file): a view with no guest
    asks no hop.
    """
    hosts = _load_hosts(lab_file, labs)
    selection = _guest_unit_selection(hosts, _unit_labs(lab_file, labs))
    return _read_guest_units(hosts, _hop_index(hosts), selection)


def _read_guest_units(
    hosts: list[dict], hops: dict[str, dict], selection: GuestUnitSelection | None = None
) -> tuple[list[dict], list[tuple[str, str]]]:
    """Ask each hop of *selection* (default: the whole file's) for its units.

    The answer of :func:`guest_unit_restarts`.
    """
    hop_ids, globs = selection if selection is not None else _guest_unit_selection(hosts, None)
    units: list[dict] = []
    unread: list[tuple[str, str]] = []
    for hop_id in hop_ids:
        hop = hops.get(hop_id)
        if hop is None:
            unread.append((hop_id, "not in lab"))
            continue
        rc, out, err = _run_probe_on_hop(hop, _GUEST_UNITS_PROBE, _CRASH_LINES, *globs)
        if rc != 0:
            unread.append((hop_id, err or f"rc={rc}"))
            continue
        by_unit: dict[str, dict] = {}
        for line in out.splitlines():
            kind, _, rest = line.partition("\t")
            if kind == "UNIT":
                unit, count, since = [*rest.split("\t"), "", ""][:3]
                if count.isdigit():
                    by_unit[unit] = {
                        "hop": hop_id,
                        "unit": unit,
                        "restarts": int(count),
                        "since": since,
                        "log": [],
                    }
            elif kind == "LOG":
                unit, _, text = rest.partition("\t")
                if unit in by_unit:
                    by_unit[unit]["log"].append(text)
        units.extend(by_unit[name] for name in sorted(by_unit))
    return units, unread


def _print_guest_units(
    hosts: list[dict], hops: dict[str, dict], selection: GuestUnitSelection | None = None
) -> None:
    """Print the guest units systemd has restarted, each with its last crash lines.

    A report, never a verdict: the exit status of the health check is the
    table's. A restarted guest answers its row as ``up``.
    """
    units, unread = _read_guest_units(hosts, hops, selection)
    restarted = [u for u in units if u["restarts"]]
    print()
    if not restarted:
        print(f"Guest units: none of {len(units)} restarted by systemd since its last start.")
    else:
        print("Guest units restarted by systemd (a guest that crashed) since their last start:")
        for u in restarted:
            since = f", up since {u['since']}" if u["since"] else ""
            print(f"  {u['hop']}  {u['unit']}  {u['restarts']} restart(s){since}")
            for line in u["log"]:
                print(f"      {line}")
    for hop_id, why in unread:
        print(f"Guest units not read on {hop_id}: {why}")


def _enabled_module_units(hosts: list[dict], hop: dict) -> tuple[list[str], list[str]]:
    """Return ``(units, problems)`` for the module guests of *hosts* behind *hop*.

    The units are those that are enabled (a runner's, which start with the bed); the problems say
    why a unit's state could not be read.
    """
    units: list[str] = []
    problems: list[str] = []
    for host in hosts:
        guest = _module_guest(host)
        if guest is None or guest.hop != hop["element"]:
            continue
        state, error = unit_state(_on_hop(hop), guest.unit, hop["element"])
        if error:
            problems.append(error)
        elif state["LoadState"] == "loaded" and not on_demand(state.get("UnitFileState", "")):
            units.append(guest.unit)
    return units, problems


def _restart_qemu(
    hosts: list[dict],
    hops: dict[str, dict],
    selection: GuestUnitSelection | None = None,
    restarted: set[str] | None = None,
) -> int:
    """Restart the units of *selection* (default: the whole file's) on every hop that fronts one.

    The module guests' glob is not in the blanket restart: a guest on demand is left alone (it is
    stopped between runs and is started by the lane that needs it), and each one whose unit is
    enabled is restarted by name; those units are added to *restarted*, the module guests the wait
    after the restart is for.
    """
    hop_ids, globs = selection if selection is not None else _guest_unit_selection(hosts, None)
    module_globs = set(GUEST_UNIT_GLOBS_BY_LAB["modules"])
    globs = tuple(glob for glob in globs if glob not in module_globs)
    if not hop_ids:
        print("No console guests with a hop in the lab; nothing to restart.")
        return 0
    failures = 0
    for hop_id in hop_ids:
        hop = hops.get(hop_id)
        if hop is None:
            print(f"  {hop_id}: not in lab — skipped")
            failures += 1
            continue
        user, password = _ssh_user_pass(hop["creds"])
        # `systemctl restart` accepts a unit glob, expanded against loaded
        # units. sudo -S reads the password from the piped echo. Every hop gets
        # every glob of the view (all of them with no view): on a hop with no
        # busybox units the pattern matches nothing and is a no-op, the same
        # reason the zephyr globs are safe on test1.
        enabled, problems = _enabled_module_units(hosts, hop)
        for why in problems:
            print(f"  {hop['element']} ({hop['ip']}): {why}")
            failures += 1
        wanted = [*globs, *enabled]
        if not wanted:
            continue
        units = " ".join(shlex.quote(glob) for glob in wanted)
        cmd = f"echo {shlex.quote(password)} | sudo -S systemctl restart {units}"
        rc, _out, err = _run_ssh(hop["ip"], user, password, cmd, timeout=60)
        if rc == 0:
            if restarted is not None:
                restarted.update(enabled)
            print(f"  {hop['element']} ({hop['ip']}): restarted QEMU + relay units")
        else:
            print(f"  {hop['element']} ({hop['ip']}): restart FAILED — {err or f'rc={rc}'}")
            failures += 1
    return failures


def _print_report(hosts: list[dict], hops: dict[str, dict], *, logout: bool = False) -> bool:
    """Probe every host, print the table, and return True iff all are healthy.

    An entry :func:`_has_console_row` selects prints a second row,
    TYPE ``console``, right after its own; *logout* is handed to
    :func:`_check_console`.
    """
    local = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    print(f"Local reference clock: {local}Z\n")
    header = f"{'NE':<16}{'IP':<16}{'TYPE':<10}{'STATUS':<13}{'TIMESTAMP/UPTIME':<18}DRIFT"
    print(header)
    print("-" * len(header))

    all_ok = True
    drifts: list[tuple[str, float]] = []
    for host in hosts:
        ostype = host.get("os_type", "?")
        if _is_ssh_host(host):
            res = _check_unix(host)
        elif _is_hopped_unix(host):
            res = _check_hopped_unix(host, hops)
        else:
            res = _check_embedded(host, hops)
        all_ok = all_ok and res["ok"]

        drift_col = "—"
        if "drift" in res:
            drift_col = f"{res['drift']:+.2f}s"
            drifts.append((host["element"], res["drift"]))
        print(
            f"{host['element']:<16}{host['ip']:<16}{ostype:<10}"
            f"{res['status']:<13}{res['info']:<18}{drift_col}"
        )
        if _has_console_row(host):
            con = _check_console(host, hops, logout=logout)
            all_ok = all_ok and con["ok"]
            where = f"{host['console_options']['server']}:{host['console_options']['port']}"
            print(
                f"{host['element']:<16}{where:<16}{'console':<10}"
                f"{con['status']:<13}{con['info']:<18}—"
                + (f"  {con['detail']}" if con.get("detail") else "")
            )

    skewed = [(ne, d) for ne, d in drifts if abs(d) > _DRIFT_WARN_S]
    if skewed:
        print()
        print(
            f"⚠  clock drift > {_DRIFT_WARN_S:.0f}s on: "
            + ", ".join(f"{ne} ({d:+.2f}s)" for ne, d in skewed)
        )
    return all_ok


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, probe lab hosts, print the health table, and return exit status."""
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--hosts",
        type=Path,
        default=DEFAULT_HOSTS,
        help=f"the lab file (default: {DEFAULT_HOSTS})",
    )
    add_labs_argument(parser)
    parser.add_argument(
        "--restart-qemu",
        action="store_true",
        help="restart Zephyr + BusyBox + chaos guest QEMU + relay units on each hop, then check",
    )
    parser.add_argument(
        "--logout-consoles",
        action="store_true",
        help=(
            "reset every console left logged in (or at a password prompt) to its login "
            "prompt — Enter, then up to three rounds of Ctrl-C/Ctrl-D/Enter; never on a "
            "credential-less (Zephyr) console, never typing a password"
        ),
    )
    args = parser.parse_args(argv)

    if shutil.which("sshpass") is None:
        print("error: sshpass not found on PATH (needed for lab SSH).", file=sys.stderr)
        return 2
    if not args.hosts.exists():
        print(f"error: hosts file not found: {args.hosts}", file=sys.stderr)
        return 2

    try:
        hosts = _load_hosts(args.hosts, args.labs)
        unit_labs = _unit_labs(args.hosts, args.labs)
    except LabRepositoryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    hops = _hop_index(hosts)
    selection = _guest_unit_selection(hosts, unit_labs)

    restart_failures = 0
    if args.restart_qemu:
        print("Restarting Zephyr + BusyBox QEMU instances…")
        restarted_units: set[str] = set()
        restart_failures = _restart_qemu(hosts, hops, selection, restarted=restarted_units)
        if restart_failures:
            print(f"{restart_failures} restart(s) failed; health may be incomplete.\n")
        # Give the guests time to boot and the relays to re-peer before probing;
        # a hopped Unix guest is polled until its sshd answers instead.
        time.sleep(_RESTART_SETTLE_S)
        for host in hosts:
            guest = _module_guest(host)
            if _is_hopped_unix(host) and (guest is None or guest.unit in restarted_units):
                wait_for_hopped_ssh(host, hops)
        print()

    healthy = _print_report(hosts, hops, logout=args.logout_consoles)
    _print_guest_units(hosts, hops, selection)
    return 0 if healthy and not restart_failures else 1


if __name__ == "__main__":
    sys.exit(main())
