"""Boot one old-kernel kmodcov guest behind test1 for as long as a test needs it.

The guests (docs/architecture/subsystems/kmodcov-guests.md) are on demand: each is
the instance ``kmodcov-guest@<id>`` of a template nothing enables. :func:`guest_session`
checks that the kernel image installed on test1 is the one this checkout pins,
starts that instance through otto on test1, waits for the guest's telnet ``login:``
and, where the lab entry lists ssh, for the ssh port to accept a connection,
checks that the image was not replaced meanwhile, and on exit stops the unit and
copies the guest's console log next to the run's other results. A guest that does
not answer raises :class:`GuestStopped`; there is no restart path, so a crash stays
visible as a stopped unit and its console log.

Readiness is judged over telnet, never the serial console: on 2.6.16 a write to an
idle serial terminal stalls until the kernel next prints.
"""

import asyncio
import contextlib
import dataclasses
import os
import shlex
import sys
from collections.abc import Iterator
from pathlib import Path

from otto.context import OttoContext, set_context
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.logger.mode import LogMode
from scripts.bed import module_guests
from scripts.bed.common import BedError
from tests._ambient_env import ambient
from tests._fixtures import module_hosts
from tests._fixtures.kmodcov_guests import (
    GUEST_HOME,
    GUESTS,
    installed_assets,
    installed_name,
    pinned_sha256,
    release_of,
    tree_id,
)
from tests._fixtures.kmodcov_nightly_plan import guests_asked
from tests._fixtures.labdata import element_for, host_data
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.run_state import preserved_run_state

HOP = "test1"
LAB = "kmodcov"
LOGIN_BUDGET_S = 120.0
RESULTS_DIR = CHECKOUT_ROOT / "reports" / "kmodcov-guests"
CONSOLE_LOG_DIR = Path("/var/log/kmodcov-guests")

RELEASES = {g: release_of(g) for g in GUESTS}
"""The ``uname -r`` each guest's kernel reports."""

# Runs on test1 (python3): argv is the guest address, the unit, the budget, the
# telnet port and the ssh port (0: the guest has no ssh daemon).
# Until one deadline (every wait is cut to what is left of it), about once a
# second it asks systemd whether the unit still runs ("STOPPED <state>" the
# moment it does not) and dials the guest's telnetd for its ``login:``. A
# connection that opens and closes before the prompt is the guest still
# booting, not a fault: telnetd may be up before inetd's child can serve, so
# the dial is repeated until the deadline ("TIMEOUT"). With an ssh port it then
# dials that port until it accepts a connection ("NOSSH" at the deadline): the
# daemon makes its host key at first start, and on 6.17 that leaves the port
# refusing for a second or more after the prompt. Accepting is the whole test:
# the daemon greets a connection only after 5 s (measured on 5.15 and 6.17),
# which a client waits out.
# "LOGIN <seconds>" carries the time of the telnet prompt either way.
_WAIT_FOR_LOGIN = r"""
import socket, subprocess, sys, time
ip, unit, budget = sys.argv[1], sys.argv[2], float(sys.argv[3])
telnet_port, ssh_port = int(sys.argv[4]), int(sys.argv[5])
start = time.monotonic()
deadline = start + budget
left = lambda: deadline - time.monotonic()

def running():
    state = subprocess.run(["systemctl", "is-active", unit], capture_output=True,
                           text=True).stdout.strip()
    if state != "active":
        print("STOPPED", state or "?")
        sys.exit(0)

def greeting(port, want):
    try:
        s = socket.create_connection((ip, port), timeout=max(0.1, min(2, left())))
    except OSError:
        return False
    s.settimeout(1)
    seen, until = b"", min(time.monotonic() + 5, deadline)
    while time.monotonic() < until and want not in seen:
        try:
            chunk = s.recv(256)
        except OSError:
            chunk = None
        if chunk == b"":
            break
        if chunk:
            seen += chunk
    s.close()
    return want in seen

def accepts(port):
    try:
        socket.create_connection((ip, port), timeout=max(0.1, min(2, left()))).close()
    except OSError:
        return False
    return True

login = None
while left() > 0:
    running()
    if login is None and greeting(telnet_port, b"login:"):
        login = round(time.monotonic() - start, 1)
    if login is not None and (not ssh_port or accepts(ssh_port)):
        print("LOGIN", login)
        sys.exit(0)
    time.sleep(max(0, min(1, left())))
print("TIMEOUT" if login is None else "NOSSH")
"""


class GuestStopped(AssertionError):  # noqa: N818 -- the name the design gives it
    """A kmodcov guest that did not reach its telnet ``login:``; its console log is attached."""

    def __init__(self, guest_id: str, why: str, console_log: Path) -> None:
        super().__init__(f"kmodcov guest {guest_id} {why}; console log: {console_log}")
        self.guest_id = guest_id
        self.console_log = console_log


@dataclasses.dataclass(frozen=True)
class GuestSession:
    """A booted guest: its otto host id, where its console log will be copied, its boot time."""

    host_id: str
    console_log: Path
    boot_to_login_s: float
    image_sha256: str
    """The kernel image it booted, compared with the pin before the start and after the login."""


def selected_guests() -> "list[str]":
    """``OTTO_KMODCOV_GUESTS`` as a list of guest ids; unset or empty, every published guest.

    In a GitHub job (``tests/_fixtures/kmodcov_nightly_plan.py``), the guests of its kernel.
    """
    guests = guests_asked("access")
    if guests is not None:
        return list(guests)
    names = [n.strip() for n in ambient("OTTO_KMODCOV_GUESTS", "").split(",") if n.strip()]
    unknown = [n for n in names if n not in GUESTS]
    if unknown:
        raise ValueError(
            f"OTTO_KMODCOV_GUESTS names {', '.join(unknown)}; the guests are {', '.join(GUESTS)}"
        )
    return names or list(GUESTS)


def ssh_port_of(guest_id: str) -> int:
    """The port the boot wait dials for the ssh daemon; 0 where the lab entry lists no ssh."""
    return 22 if "ssh" in host_data(guest_id)["valid_terms"] else 0


def hop_host() -> UnixHost:
    """test1, built from its lab entry, quiet."""
    data = host_data(HOP)
    return UnixHost(
        ip=data["ip"],
        element=element_for(HOP),
        creds=[Cred(**c) for c in data["creds"]],
        board=data.get("board"),
        is_virtual=True,
        log=LogMode.QUIET,
    )


@contextlib.contextmanager
def hop_context() -> Iterator[None]:
    """Install test1 in the active context so a guest's ``hop: test1`` resolves."""
    lab = Lab(name=LAB)
    lab.add_host(hop_host())
    with preserved_run_state():
        set_context(OttoContext(lab=lab))
        yield


async def _on_hop(cmd: str, *, timeout: float = 30.0) -> "tuple[int, str]":
    host = hop_host()
    try:
        res = await host.exec(cmd, timeout=timeout)
    finally:
        await host.close()
    return res.retcode, res.output


def _hop(cmd: str, *, timeout: float = 30.0) -> "tuple[int, str]":
    return asyncio.run(_on_hop(cmd, timeout=timeout))


@contextlib.contextmanager
def guest_session(guest_id: str, *, results_dir: Path) -> Iterator[GuestSession]:
    """Boot *guest_id*, wait until its declared logins answer, yield it; stop it, keep its log.

    A unit that is already active is refused, never reused: its kernel log and
    boot time would not be this boot's, and it is not this session's to stop.
    It is refused too while a module guest runs, or cannot be asked whether it does
    (:class:`ModuleGuestRunning`): the two kinds of guest never run side by side on one machine's
    memory. An installed kernel image or initramfs that is not the pinned one is refused before the
    start (:class:`GuestImageMismatch`). Both are hashed again once the guest has logged in, when
    QEMU has long read them: a provisioner may have replaced one between the first hash and
    the start, so a file that is no longer its pin fails the same way, and the unit is stopped.
    """
    if guest_id not in GUESTS:
        raise ValueError(f"{guest_id} is not a kmodcov guest; expected one of {', '.join(GUESTS)}")
    unit = f"kmodcov-guest@{guest_id}.service"
    ip = host_data(guest_id)["ip"]
    console_log = results_dir / f"{guest_id}.serial"
    results_dir.mkdir(parents=True, exist_ok=True)
    _rc, state = _hop(f"systemctl is-active {shlex.quote(unit)}")
    if state.strip() == "active":
        raise GuestAlreadyRunning(f"{unit} is already active on {HOP}; refusing to reuse it")
    _refuse_beside_module_guests(guest_id)
    # Read once: both checks hold a file to one pin, whatever happens to the pin file.
    pinned = {installed_name(asset): pinned_sha256(asset) for asset in installed_assets(guest_id)}
    _verify_installed(guest_id, pinned, "not started")
    try:
        rc, out = _hop(f"sudo -n systemctl start {shlex.quote(unit)}")
        if rc != 0:
            raise GuestStopped(guest_id, f"did not start ({unit}: rc={rc} {out!r})", console_log)
        probe = "python3 -c " + " ".join(
            shlex.quote(a)
            for a in (
                _WAIT_FOR_LOGIN,
                ip,
                unit,
                str(LOGIN_BUDGET_S),
                "23",
                str(ssh_port_of(guest_id)),
            )
        )
        rc, out = _hop(probe, timeout=LOGIN_BUDGET_S + 30)
        verdict = out.strip().split()
        if rc != 0 or not verdict or verdict[0] != "LOGIN":
            why = {
                "STOPPED": f"stopped before its telnet login ({unit} is {' '.join(verdict[1:])})",
                "TIMEOUT": f"gave no telnet login within {LOGIN_BUDGET_S:.0f} s",
                "NOSSH": f"gave a telnet login but refused ssh for {LOGIN_BUDGET_S:.0f} s",
            }.get(verdict[0] if verdict else "", f"could not be probed (rc={rc} {out!r})")
            raise GuestStopped(guest_id, why, console_log)
        changed = "refused, a file it boots from changed while it was starting"
        _verify_installed(guest_id, pinned, changed)
        yield GuestSession(
            host_id=f"{guest_id}-qemu",
            console_log=console_log,
            boot_to_login_s=float(verdict[1]),
            image_sha256=pinned["bzImage"],
        )
    finally:
        _tear_down(guest_id, unit, console_log, in_flight=sys.exc_info()[1])


class GuestAlreadyRunning(AssertionError):  # noqa: N818 -- reads as the state it reports
    """The guest's unit was active before this session started it."""


@contextlib.contextmanager
def module_guests_of_this_process() -> Iterator[None]:
    """Hold the module guests for a process that loads modules in them, then stop them.

    The guests are the lane's (``make kmodcov`` started them); this process must be in the run
    that holds the lease, and finds both ready, before its first test. Whatever happens in the
    tests, the guests are settled at the end (:func:`scripts.bed.module_guests.leave`): an
    old-kernel guest is refused while one runs. A guest lost during the run, a stop that did not
    take or a hop that did not answer is an error of the caller.

    Raises:
        BedError: The lease is not this run's, or the settling found a fault.
        GuestsNotReadyError: A guest is not ready or the headers are not unpacked.
    """
    cell = module_hosts.bed_cell()
    me = os.getpid()
    module_guests.hold(cell, me)
    try:
        module_hosts.require_guests()
        yield
    finally:
        module_guests.leave(cell, me)


class ModuleGuestRunning(AssertionError):  # noqa: N818 -- reads as the state it reports
    """A module guest behind the hop is not stopped, or the hop did not say: no old-kernel guest."""


def _refuse_beside_module_guests(guest_id: str) -> None:
    """Refuse *guest_id* while the module guest behind its hop is not stopped, or cannot be asked.

    Only the guest behind :data:`HOP` is asked: the two kinds share the memory of one machine.
    """
    try:
        up = module_guests.running(module_hosts.bed_cell(), [HOP])
    except BedError as exc:
        raise ModuleGuestRunning(
            f"kmodcov guest {guest_id} not started: the module guests could not be asked ({exc}); "
            "an old-kernel guest never runs beside a module guest"
        ) from exc
    if up:
        raise ModuleGuestRunning(
            f"kmodcov guest {guest_id} not started: {', '.join(up)} runs, and an old-kernel guest "
            "never runs beside a module guest; stop it with `make bed-reap`. In `make kmodcov` the "
            "compiler tests (test_kmodcov_toolchains_e2e.py) stop the module guests at their end: "
            "this run may have left them out"
        )


class GuestImageMismatch(AssertionError):  # noqa: N818 -- reads as the state it reports
    """The kernel image or the initramfs installed on test1 is not the one this checkout pins."""


def _verify_installed(guest_id: str, pinned: "dict[str, str]", refusal: str) -> None:
    """Refuse *guest_id* unless each file test1 boots it from has its sha256 in *pinned*.

    *pinned* is by the file's name there. *refusal* says in the error what the guest is refused for.

    test1 holds one set of files per guest id, installed by whichever checkout provisioned it
    last, so they may be another release's.
    """
    for name, pin in pinned.items():
        path = f"{GUEST_HOME}/{guest_id}/{name}"
        rc, out = _hop(f"sha256sum {shlex.quote(path)}")
        found = out.split()[0] if rc == 0 and out.strip() else f"unreadable (rc={rc} {out!r})"
        if found != pin:
            raise GuestImageMismatch(
                f"kmodcov guest {guest_id} {refusal}: the sha256 of {HOP}:{path} is {found}, "
                f"this checkout pins {pin}; install the pinned files with `vagrant provision "
                f"{HOP} --provision-with kmodcov-guests`, run on the Vagrant host from a checkout "
                f"with these pins ({HOP} reads them from /vagrant); this replaces them for "
                "every checkout using the bed. Its build tree comes from "
                f"`scripts/provision_kmodcov_kernels.sh {tree_id(guest_id)}`"
            )


class GuestTeardownFailed(AssertionError):  # noqa: N818 -- reads as the state it reports
    """Stopping a guest or copying its console log failed after a session that passed."""


def _tear_down(
    guest_id: str, unit: str, console_log: Path, *, in_flight: "BaseException | None"
) -> None:
    """Stop *unit* and copy its console log; report what failed without hiding *in_flight*.

    Both steps always run. A failure of either fails the session when nothing
    else did; when an error is already on its way out (a :class:`GuestStopped`,
    a failing test), the teardown failure is written to stderr beside it instead of
    replacing it.
    """
    problems: "list[str]" = []
    try:
        rc, out = _hop(f"sudo -n systemctl stop {shlex.quote(unit)}")
        if rc != 0:
            problems.append(f"stopping {unit} failed (rc={rc} {out!r}); it may still run")
    except Exception as exc:  # noqa: BLE001 -- reported below, never swallowed
        problems.append(f"stopping {unit} raised {exc!r}; it may still run")
    try:
        _copy_console_log(guest_id, console_log)
    except Exception as exc:  # noqa: BLE001 -- reported below, never swallowed
        problems.append(f"copying the console log of {guest_id} failed: {exc!r}")
    if not problems:
        return
    message = f"kmodcov guest {guest_id} teardown: " + "; ".join(problems)
    if in_flight is None:
        raise GuestTeardownFailed(message)
    sys.stderr.write(message + "\n")


def _copy_console_log(guest_id: str, dest: Path) -> None:
    async def _go() -> None:
        host = hop_host()
        try:
            res = await host.get(CONSOLE_LOG_DIR / f"{guest_id}.serial", dest.parent)
        finally:
            await host.close()
        assert res.status.is_ok, f"the console log of {guest_id} was not copied: {res}"

    asyncio.run(_go())
