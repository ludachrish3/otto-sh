"""Whether the BusyBox guests on ``test1`` run on KVM, decided once per session (#1729).

The BusyBox cells serialize on one family lock because five TCG guests on
``test1``'s two cores starved each other (``_console_safety.py``'s BusyBox
paragraph). When ``test1`` has VirtualBox nested virtualization
(``OTTO_TEST1_NESTED_VIRT=1`` in the Vagrantfile) the guests' launchers get
KVM, and that lock can narrow: one item per GUEST, at most ``nproc(test1)``
of them at once. Measured on 2026-12-06: conformance-bed 984 s with per-guest
locks on KVM, against 1226 s with the family lock on KVM and about 1280 s on TCG.

WHY A PROBE AND NOT A LAB-DATA FACT. The checked-in lab data serves every
lab, and nested virtualization is a per-lab opt-in, so a declared fact would
be false on every lab that has not opted in. And "``/dev/kvm`` exists" is
weaker than what the lock needs: a guest started before ``vagrant`` joined the
``kvm`` group, or from an older launcher, runs on TCG beside a ``/dev/kvm``.
So the probe asks each guest's QEMU process whether it holds KVM vCPU file
descriptors (``anon_inode:kvm-vcpu``), which only a KVM-accelerated QEMU has.

WHAT IT DECIDES. The lock narrows only when EVERY expected guest
(``scripts/build_busybox_guest_images.py``'s ``GUEST_TABLE``) reports KVM;
any guest down, on TCG, missing or unreadable, and any probe failure or
timeout, keeps today's family lock. ``OTTO_BUSYBOX_CPU_LOCK=family`` forces
the family lock without probing.

WHEN IT DECIDES. Once per session: the xdist controller decides (its report
header prints the decision) and hands it to each worker through
``workerinput``; a process without that hand-off (``-n0``, or a run in which
this conftest is not an initial one) probes for itself, once. Two processes
that decide differently are still safe, because a narrowed item holds the
family lock SHARED (``_console_safety.serialized_shared_cpu``), which the
family-lock holders' EXCLUSIVE hold excludes.

WHAT IT DOES NOT CATCH: a guest that loses KVM mid-session. ``/dev/kvm`` only
goes away when ``test1`` is reloaded without nested virtualization, which the
bed lease rules out during a lane; a guest that crashes restarts on the same
launcher and gets KVM again.
"""

import asyncio
import concurrent.futures
import dataclasses
import re
import threading

from tests._ambient_env import ambient
from tests.conformance._venue import BED, current_venue

LOCK_KNOB = "OTTO_BUSYBOX_CPU_LOCK"
"""``auto`` (default): probe ``test1``. ``family``: the family lock, no probe."""

LOCK_MODES = ("auto", "family")

PROBE_HOST = "test1"
"""The BusyBox guests' hop, where their ``busybox-qemu-<version>`` units run."""

PROBE_TIMEOUT = 30.0
"""Wall-clock cap on the whole probe (connect + exec). Past it: the family lock."""

WORKERINPUT_KEY = "otto_busybox_accel"


@dataclasses.dataclass(frozen=True)
class BusyBoxAccel:
    """The session's decision: narrow the BusyBox lock or not, and why.

    ``slots`` is how many BusyBox items may run at once when narrowed:
    ``test1``'s vCPU count, so narrowing never puts more busy guests on the
    VM than it has cores. Zero when not narrowed (the family lock admits one).
    """

    narrow: bool
    slots: int
    reason: str

    def describe(self) -> str:
        if self.narrow:
            return f"per guest, at most {self.slots} at once ({self.reason})"
        return f"BusyBox family, one at a time ({self.reason})"

    def to_wire(self) -> "dict[str, object]":
        return dataclasses.asdict(self)

    @classmethod
    def from_wire(cls, wire: "dict[str, object]") -> "BusyBoxAccel":
        return cls(
            narrow=bool(wire["narrow"]), slots=int(wire["slots"]), reason=str(wire["reason"])
        )  # type: ignore[call-overload]


def family(reason: str) -> BusyBoxAccel:
    """The decision that keeps today's family lock."""
    return BusyBoxAccel(narrow=False, slots=0, reason=reason)


def lock_mode() -> str:
    """``OTTO_BUSYBOX_CPU_LOCK``, validated. Anything but ``auto``/``family`` raises."""
    raw = ambient(LOCK_KNOB, "auto").strip().lower() or "auto"
    if raw not in LOCK_MODES:
        raise ValueError(f"{LOCK_KNOB}={raw!r}: expected one of {', '.join(LOCK_MODES)}")
    return raw


def expected_units() -> "list[str]":
    """The systemd unit of every BusyBox guest the bed provisions, in table order."""
    from scripts.build_busybox_guest_images import GUEST_TABLE

    return [f"busybox-qemu-{g.version}.service" for g in GUEST_TABLE]


def probe_command(units: "list[str]") -> str:
    """The shell the probe runs on ``test1``: its vCPU count, then each unit's accelerator.

    A unit's ``MainPID`` is its QEMU (the launcher ``exec``s it); 0 means the
    unit is not running. KVM vCPU fds are ``anon_inode:kvm-vcpu:N`` symlinks
    under ``/proc/<pid>/fd``, readable by the user QEMU runs as (``vagrant``,
    the probe's own login). Prints ``nproc N`` and one ``unit <name> kvm|tcg|down``.
    """
    names = " ".join(units)
    return (
        'echo "nproc $(nproc)"; '
        f"for u in {names}; do "
        'pid=$(systemctl show -p MainPID --value "$u" 2>/dev/null); a=down; '
        'if [ -n "$pid" ] && [ "$pid" != 0 ]; then '
        "if ls -l /proc/$pid/fd 2>/dev/null | grep -q 'anon_inode:kvm-vcpu'; "
        "then a=kvm; else a=tcg; fi; fi; "
        'echo "unit $u $a"; done'
    )


_NPROC = re.compile(r"^nproc (\d+)$")
_UNIT = re.compile(r"^unit (\S+) (kvm|tcg|down)$")


def decide(output: str, units: "list[str]") -> BusyBoxAccel:
    """Read the probe's *output* into a decision over the expected *units*.

    Narrows only when every expected unit says ``kvm`` and the vCPU count is
    readable; a missing unit, a line in no known shape, or a repeated unit is
    read as "cannot tell", which keeps the family lock.
    """
    nproc: int | None = None
    seen: "dict[str, str]" = {}
    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        if m := _NPROC.match(line):
            nproc = int(m.group(1))
        elif (m := _UNIT.match(line)) and m.group(1) not in seen:
            seen[m.group(1)] = m.group(2)
        else:
            return family(f"unreadable probe line {line!r}")
    if not units:
        return family("no BusyBox guest is expected")
    missing = [u for u in units if u not in seen]
    if missing:
        return family(f"no probe answer for {', '.join(missing)}")
    not_kvm = [f"{u}={seen[u]}" for u in units if seen[u] != "kvm"]
    if not_kvm:
        return family(f"not every guest is on KVM: {', '.join(not_kvm)}")
    if not nproc:
        return family(f"{PROBE_HOST}'s vCPU count is unreadable")
    slots = min(nproc, len(units))
    return BusyBoxAccel(
        narrow=True,
        slots=slots,
        reason=f"all {len(units)} guests on KVM, {PROBE_HOST} has {nproc} vCPUs",
    )


async def _probe_output(command: str) -> str:
    """Run *command* on ``test1`` over a fresh ssh session; the checked output."""
    from otto.host.host import exec_own
    from otto.logger.mode import LogMode
    from tests._fixtures.bed_hygiene import check_probe_result
    from tests._fixtures.labdata import make_host
    from tests.conformance._framing import framing_leak

    host = make_host(PROBE_HOST, term="ssh", transfer="scp", log=LogMode.QUIET)
    try:
        result = await exec_own(  # value judged by _probe_output
            host, command, timeout=PROBE_TIMEOUT, log=LogMode.QUIET
        )
        check_probe_result(PROBE_HOST, result)
        leak = framing_leak(result.output, command)
        if leak is not None:
            raise ValueError(leak)
        return result.output
    finally:
        await host.close()


def probe() -> BusyBoxAccel:
    """Probe ``test1`` and decide. Never raises: any failure keeps the family lock.

    Run on a thread of its own with its own event loop, because the caller may
    be a fixture running while a test's loop is current, and capped at
    :data:`PROBE_TIMEOUT` so an unreachable ``test1`` costs the session that
    long and no more. A DAEMON thread rather than an executor's: a probe wedged
    past its cap (a ``close()`` that never returns) must not hold the
    interpreter's exit, and Python joins an executor's threads at exit.
    """
    units = expected_units()
    answer: "concurrent.futures.Future[str]" = concurrent.futures.Future()

    def _run() -> None:
        try:
            answer.set_result(
                asyncio.run(asyncio.wait_for(_probe_output(probe_command(units)), PROBE_TIMEOUT))
            )
        except BaseException as exc:  # noqa: BLE001 -- handed to the caller, which decides
            answer.set_exception(exc)

    threading.Thread(target=_run, name="busybox-accel", daemon=True).start()
    try:
        output = answer.result(timeout=PROBE_TIMEOUT + 5)
    except Exception as exc:  # noqa: BLE001 -- every failure means "cannot tell": the family lock
        return family(f"probe of {PROBE_HOST} failed: {type(exc).__name__}: {exc}")
    return decide(output, units)


def decide_for_session() -> BusyBoxAccel:
    """The decision for a session that has none yet: the knob, the venue, then the probe."""
    if lock_mode() == "family":
        return family(f"{LOCK_KNOB}=family")
    if current_venue() != BED:
        return family("hermetic venue")
    return probe()
