"""Read one attribution boot's serial log into a verdict, and decode a stopped guest's tasks.

A log is what ``attrib.py`` leaves: the guest's serial output (``AT …`` result
lines on ``/dev/ttyS0``, ``AK_HB …`` heartbeats through the kernel's polled
console, kernel lines) between the harness's own lines (``HOST_BEFORE``,
``HARNESS_CHECKS``, ``HARNESS_CONFIG``, ``HARNESS_STOP``, ``HOST_AFTER``,
``HARNESS_END``). :func:`classify` reads nothing else, so a kept log is
re-read with the same rules it was run under.

A verdict has three layers:

* ``cls``: the class of the boot. A stop (no end marker) is ``kernel hung``
  (no heartbeat after the stop and no CPU's instruction pointer moving),
  ``running without heartbeat`` (no heartbeat, but an instruction pointer
  moved between the monitor samples), ``alive-but-silent`` (heartbeat continues),
  ``crashed`` (oops or panic text), ``halted, end marker lost`` (the guest
  halted without it; the EINTR form names the failed open of ``/dev/ttyS0``),
  or ``harness fault``. QEMU exiting on a signal the harness did not send is
  ``killed by host``, which is no stop. A boot with the end marker is
  ``completed`` or ``completed with failure``.
* ``passed``: the guest script started and reached the end marker, every
  ``AT RC`` is 0 (and a set that loads a module printed its return codes), no
  lock, memory or oops report, and the set's own results (the cycle's ``.gcda``
  sizes, the stress counts, the background dump and reset overlapping the
  exercise in at least one stress round (the count is kept beside the rounds),
  the post-unload checks, an empty leak report where one was taken).
* ``cleared``: passed, and every piece of evidence a clearance needs is in the
  log (``missing`` names what is not): the debug checks shown active, the layout
  self-check line, the post-unload line, a leak report where the kernel's config
  has kmemleak.

A guest's clearance (:func:`guest_rollup`) needs every boot cleared, and is
blocked outright by any stop whose tasks could not be listed (``task_dump=limited``
on its ``HARNESS_STOP`` line). A run with no stop needs no task dump.

Task dumps. A kernel with ``CONFIG_MAGIC_SYSRQ=y`` lists its own tasks
(``sendkey alt-sysrq-t``). Otherwise the harness saves the guest's memory with the
monitor's ``pmemsave`` and :func:`decode_tasks` walks ``init_task.tasks`` in it,
which needs the kernel's :class:`TaskLayout`. To add one for a kernel version:
read the offsets of ``state``, ``tasks``, ``pid`` and ``comm`` in ``struct
task_struct`` from that guest's own build (``pahole`` or ``offsetof`` in a module
built against its published build tree, never from another version or config),
note its ``__START_KERNEL_map`` and ``PAGE_OFFSET``, and add the entry to
:data:`TASK_LAYOUTS` under ``(version, arch)`` with a test that decodes an image
built to those offsets. Without an entry a stop's investigation is ``limited``.
"""

import re
import struct
from dataclasses import dataclass, field

from tests._fixtures.kmodcov_kernel_log import markers_pattern

LOCKMEM = re.compile(r"possible recursive|inconsistent lock|BUG: sleeping|Slab corruption|kmemleak")
BAD = markers_pattern(
    # Tried before the shared markers: the longer forms name the finding more exactly.
    r"WARNING: at",
    r"INFO: inconsistent",
    r"INFO: trying to register",
    r"soft lockup",
    r"kernel BUG",
    r"general protection",
    r"Unable to handle",
    r"Call Trace",
)
"""The kernel's fault reports: the guests' shared markers (which read ``ODEBUG:`` as no
``BUG:``) and the attribution's own longer forms."""
# kmemleak's start-up lines appear on every boot of a kernel that has it and report nothing.
_KMEMLEAK_START = re.compile(
    r"kmemleak: (Automatic memory scanning thread started|Kernel memory leak detector initialized)"
)
_LOCKDEP_FULL = re.compile(r"BUG: MAX_\w+ too low!")
_CRASH = ("Oops", "panic", "BUG", "general protection", "Unable")
_EINTR = "can't create /dev/ttyS0: Interrupted system call"
_RC = re.compile(r"^AT RC ([^=\s]+)=(\d+)", re.MULTILINE)
_LAYOUT = re.compile(
    r"(?:^AT LAYOUT .*?|^)(otto_kmod_demo2?): (\d+) instrumented object\(s\)", re.MULTILINE
)

CONSUMER_SETS = frozenset({"d", "s"})
"""Sets that load a consumer through the library, so the library's layout check runs."""
MODULE_SETS = frozenset({"b", "c", "d", "s", "k"})
"""Sets that load and unload a module, so the post-unload checks apply."""
CYCLE_GCDA_MIN = 4
"""The full cycle dumps at least this many ``.gcda`` files (demo and demo2, two phases)."""
WORD_64 = 64
RC_SETS = frozenset({"b", "c", "d"})
"""Sets that print an ``AT RC`` line for every load and unload."""
REQUIRED_RCS: "dict[str, tuple[str, ...]]" = {
    "b": ("insmod_hello", "rmmod_hello"),
    "c": ("insmod_lib", "rmmod_lib"),
    "d": (
        "insmod_lib",
        "insmod_demo",
        "insmod_demo2",
        "tick",
        "dump",
        "reset",
        "rmmod_demo2",
        "rmmod_demo",
        "rmmod_lib",
    ),
}
"""Every ``AT RC`` name a set's guest script prints: each must be there, each 0."""
STRESS_SETS = frozenset({"s", "k"})
"""Sets whose background loop dumps and resets while the foreground exercises."""


@dataclass
class Verdict:
    """What one boot's log shows."""

    cls: str
    stop: bool
    passed: bool
    cleared: bool
    set: "str | None"
    failures: "list[str]" = field(default_factory=list)
    """Why ``passed`` is False, beyond a missing end marker."""
    missing: "list[str]" = field(default_factory=list)
    """Evidence a clearance needs that the log does not hold."""
    leak_check: str = "not shown"
    """``passed``, ``failed``, ``not available`` (the kernel has no kmemleak) or ``not shown``."""
    debug_off: "list[str]" = field(default_factory=list)
    """Required debug options the log's config shows as not ``=y``."""
    overlap_rounds: int = 0
    """Stress rounds in which the background loop issued at least one dump or reset."""
    stress_rounds: int = 0
    """The rounds the stress result line reports; beside ``overlap_rounds`` it shows a shortfall."""
    task_dump: "str | None" = None
    """For a stop: ``sysrq``, ``memory image`` or ``limited``; None when the harness took none."""


def _config(text: str) -> "dict[str, str] | None":
    """Return the ``CONFIG_X=v`` values the harness or the guest printed, or None if neither did.

    The harness prints the published config's; the guest prints ``/proc/config.gz``'s.
    """
    found = re.findall(
        r"^(?:HARNESS_CONFIG source=\S+|AT CONFIG) CONFIG_(\w+)=(\S+)", text, re.MULTILINE
    )
    return dict(found) if found else None


def _required_checks(text: str) -> "list[str] | None":
    m = re.search(r"^HARNESS_CHECKS (.*)$", text, re.MULTILINE)
    return m.group(1).split() if m else None


def _lock_mem(lines: "list[str]") -> "list[str]":
    return sorted(
        {
            line.strip()
            for line in lines
            if LOCKMEM.search(line)
            and not line.startswith(("AK_HB", "AT "))
            and not _KMEMLEAK_START.search(line)
        }
    )


def _stop_class(text: str, findings: "list[str]") -> str:
    if _EINTR in text:
        return "halted, end marker lost: open of /dev/ttyS0 failed EINTR"
    if any(k in " ".join(findings) for k in _CRASH):
        return "crashed"
    if "System halted" in text or "Power down" in text:
        return "halted, end marker lost"
    stop = re.search(
        r"^HARNESS_STOP heartbeats_after_stop=(\d+) rip_moving=(yes|no)", text, re.MULTILINE
    )
    if stop:
        # A stop line that judged the heartbeats in guest time says so; an older one
        # counted any beat in a fixed host wait.
        judged = re.search(r"^HARNESS_STOP .*\bbeats_alive=(yes|no)", text, re.MULTILINE)
        alive = judged.group(1) == "yes" if judged else int(stop.group(1)) > 0
        if alive:
            return "alive-but-silent"
        return "running without heartbeat" if stop.group(2) == "yes" else "kernel hung"
    return "harness fault"


def _leak(text: str, config: "dict[str, str] | None") -> str:
    # The kernel's config decides whether a leak report is owed; the guest's own
    # "unavailable" line (debugfs not mounted, say) never excuses a configured kmemleak.
    if config is not None and config.get("DEBUG_KMEMLEAK") != "y":
        return "not available"
    if re.search(r"^AT KMEMLEAK read_failed", text, re.MULTILINE):
        return "failed"
    km = re.findall(r"^AT KMEMLEAK bytes=(\d+)", text, re.MULTILINE)
    if km:
        return "passed" if km[-1] == "0" else "failed"
    return "not shown"


def _no_leak_report(text: str, config: "dict[str, str] | None") -> str:
    """Say why a leak report is missing: the detector's presence unknown, or present but silent.

    A kernel without kmemleak owes no report (``not available``) and never gets here.
    """
    if config is None:
        return "no leak report: no kernel config tells whether kmemleak is present"
    if re.search(r"^AT KMEMLEAK unavailable", text, re.MULTILINE):
        return "no leak report: kmemleak is configured but the guest found it unavailable"
    return "no leak report: kmemleak is configured and reported nothing"


def _set_failures(text: str, st: "str | None", *, started: bool, end_marker: bool) -> "list[str]":
    """Return what the set's own results show failed: cycle sizes, return codes, stress, unload."""
    failures: "list[str]" = []
    if st == "d":
        sizes = [int(x) for x in re.findall(r"^AT GCDA_SIZE \S+ \S+ (\d+)", text, re.MULTILINE)]
        if len(sizes) < CYCLE_GCDA_MIN or not all(s and s % 4 == 0 for s in sizes):
            failures.append(f"gcda sizes {sizes}")
    stress = re.findall(r"^AT STRESS ([^\n]*)", text, re.MULTILINE)
    if not started:
        failures.append("the guest script never started")
    elif end_marker and st in RC_SETS and not _RC.search(text):
        failures.append("no return codes")
    elif end_marker and st in RC_SETS:
        printed = {name for name, _ in _RC.findall(text)}
        failures += [f"no return code for {n}" for n in REQUIRED_RCS[st] if n not in printed]
    if (
        st in STRESS_SETS
        and end_marker
        and (not stress or not re.search(r"\bbad=0 bgbad=0\b", stress[-1]))
    ):
        failures.append(f"stress: {stress[-1] if stress else 'no result line'}")
    if st in STRESS_SETS and stress:
        done = re.search(r"\brounds=(\d+)", stress[-1])
        asked = re.search(r"\brequested=(\d+)", stress[-1])
        if done is None:
            failures.append("stress: no round count")
        elif asked and done.group(1) != asked.group(1):
            failures.append(f"stress: {done.group(1)} of {asked.group(1)} requested rounds")
    post = re.findall(r"^AT POSTUNLOAD ([^\n]*)", text, re.MULTILINE)
    if post:
        failures += [f"post-unload: {kv}" for kv in post[-1].split() if not kv.endswith("=0")]
    return failures


_GETTY_PROMPT = re.compile(r"^(?:[\w.-]+ login: )+(?=\S)", re.MULTILINE)


def classify(log: str, expected_set: "str | None" = None) -> Verdict:
    """Return the verdict of one boot's serial log (see the module docstring).

    With *expected_set*, a start line that names another set fails the boot.
    """
    # The getty's prompt shares ttyS0 with the guest script and the kernel console and
    # ends without a newline, so the next line written can follow it on the same line.
    text = _GETTY_PROMPT.sub("", log.replace("\r", ""))
    lines = text.splitlines()
    start = re.search(r"^AT START .*\bset=(\S+)", text, re.MULTILINE)
    st = start.group(1).split("-")[0] if start else None
    end_marker = "AT_END_MARK" in text
    harness_end = re.search(
        r"^HARNESS_END .*qemu_rc=(-?\d+|None) exited_by_itself=(\w+)", text, re.MULTILINE
    )

    failures: "list[str]" = []
    # A kernel line can follow the digits on the same line; only name=digits is read.
    failures += [f"rc {a}={b}" for a, b in _RC.findall(text) if b != "0"]
    # The lockdep table filling is its own failure, not a crash: its BUG: line is read apart.
    findings = sorted({m.group(0) for m in BAD.finditer(_LOCKDEP_FULL.sub("", text))})
    if _LOCKDEP_FULL.search(text):
        failures.append("lockdep table exhausted")
    failures += [f"report: {f}" for f in findings]
    failures += [f"lock/memory: {line}" for line in _lock_mem(lines)]

    config = _config(text)
    leak_check = _leak(text, config)
    if leak_check == "failed":
        km = re.findall(r"^AT KMEMLEAK bytes=(\d+)", text, re.MULTILINE)
        failures.append(
            f"kmemleak bytes={km[-1]}" if km else "kmemleak: its report could not be read"
        )

    stress = re.findall(r"^AT STRESS ([^\n]*)", text, re.MULTILINE)
    post = re.findall(r"^AT POSTUNLOAD ([^\n]*)", text, re.MULTILINE)
    failures += _set_failures(text, st, started=start is not None, end_marker=end_marker)
    if expected_set is not None and start is not None and st != expected_set:
        failures.append(f"the start line names set {st}, not the expected {expected_set}")

    missing: "list[str]" = []
    required = _required_checks(text)
    debug_off: "list[str]" = []
    if required is not None and config is not None:
        debug_off = [c for c in required if config.get(c) != "y"]
    if required is None or config is None or debug_off:
        missing.append("debug checks not shown active")
    if st in CONSUMER_SETS:
        seen = {name for name, n in _LAYOUT.findall(text) if int(n) > 0}
        if seen != {"otto_kmod_demo", "otto_kmod_demo2"}:
            missing.append("no layout self-check line")
    if st in MODULE_SETS and not post:
        missing.append("no post-unload line")
    elif st in MODULE_SETS and "refcnt_nonzero=" not in post[-1]:
        missing.append("post-unload line without the use-count evidence")
    if st in STRESS_SETS and stress and not re.search(r"\brequested=\d+", stress[-1]):
        missing.append("stress: requested round count not shown")
    overlap = 0
    stress_rounds = 0
    if st in STRESS_SETS:
        bg = [(int(r), int(o)) for r, o in re.findall(r"AT BG round=(\d+) ops=(\d+)", text)]
        overlap = sum(1 for _, ops in bg if ops > 0)
        rounds = re.search(r"\brounds=(\d+)", stress[-1]) if stress else None
        stress_rounds = int(rounds.group(1)) if rounds else 0
        # Evidence that dumps and resets ran beside the exercise: at least one round.
        if overlap == 0:
            failures.append("no overlap evidence")
    if leak_check == "not shown":
        missing.append(_no_leak_report(text, config))

    if harness_end is None:
        cls, stop = "harness fault", not end_marker
    elif (
        not end_marker
        and harness_end.group(2) == "True"
        and harness_end.group(1) != "None"
        and int(harness_end.group(1)) < 0
    ):
        cls, stop = "killed by host", False
    elif not end_marker:
        cls, stop = _stop_class(text, findings), True
    else:
        cls, stop = ("completed" if not failures else "completed with failure"), False
    passed = end_marker and harness_end is not None and not failures
    dump = re.search(
        r"^HARNESS_STOP .*\btask_dump=(sysrq|memory image|limited)(?=\s|$)", text, re.MULTILINE
    )
    task_dump = dump.group(1) if dump else None
    if stop and task_dump == "limited":
        missing.append("stop without a task dump")
    return Verdict(
        cls=cls,
        stop=stop,
        passed=passed,
        cleared=passed and not missing,
        set=st,
        failures=failures,
        missing=missing,
        leak_check=leak_check,
        debug_off=debug_off,
        overlap_rounds=overlap,
        stress_rounds=stress_rounds,
        task_dump=task_dump,
    )


@dataclass(frozen=True)
class GuestClearance:
    """Whether one guest's attribution boots clear it."""

    cleared: bool
    blocked_by: "list[str]"
    """Why not: each reason once, a limited stop investigation first."""


def guest_rollup(verdicts: "list[Verdict]") -> GuestClearance:
    """Return a guest's clearance from all its boots' verdicts.

    No boots clears nothing. A stop without a task dump blocks the guest whatever
    else passed; otherwise every boot must be cleared.
    """
    blocked: "list[str]" = []
    if not verdicts:
        blocked.append("no boots")
    if any(v.stop and v.task_dump == "limited" for v in verdicts):
        blocked.append("a stop whose tasks could not be listed (limited)")
    for v in verdicts:
        if not v.cleared:
            why = f"boot of set {v.set}: {v.cls}; " + "; ".join([*v.failures, *v.missing])
            if v.set in STRESS_SETS:
                why += f"; overlap {v.overlap_rounds}/{v.stress_rounds} rounds"
            if why not in blocked:
                blocked.append(why)
    return GuestClearance(cleared=not blocked, blocked_by=blocked)


# ---- task dump --------------------------------------------------------------


@dataclass(frozen=True)
class TaskLayout:
    """Where a guest kernel keeps what the task walk reads, and how its addresses map to the image.

    ``kernel_base`` is subtracted from a kernel-image symbol (``init_task``),
    ``page_offset`` from a direct-mapped pointer (every other task), to give the
    physical address, which is the image offset. The field offsets are into
    ``struct task_struct`` of that kernel version and configuration.
    """

    word: int
    kernel_base: int
    page_offset: int
    state: int
    tasks: int
    pid: int
    comm: int


TASK_LAYOUTS: "dict[tuple[str, str], TaskLayout]" = {}
"""The established task layouts, by (kernel version, arch). None has been established:
an entry needs the offsets read from that guest's own build, not assumed."""


@dataclass(frozen=True)
class TaskDumpPlan:
    """How a stopped guest's tasks are listed, and whether the guest can be cleared without one."""

    method: str
    """``sysrq`` (``sendkey alt-sysrq-t``), ``memory image`` (decode a dump) or ``limited``."""
    blocks_clearance: bool


def task_dump_plan(config: str, version: str, arch: str) -> TaskDumpPlan:
    """Return the task-dump method for a guest from its published config and kernel version.

    A kernel with ``CONFIG_MAGIC_SYSRQ=y`` dumps its own tasks. Without it a
    memory image is decoded, which needs a :data:`TASK_LAYOUTS` entry; with none
    the stop investigation is limited and that blocks the guest's clearance.
    """
    if re.search(r"^CONFIG_MAGIC_SYSRQ=y$", config, re.MULTILINE):
        return TaskDumpPlan("sysrq", blocks_clearance=False)
    if (version, arch) in TASK_LAYOUTS:
        return TaskDumpPlan("memory image", blocks_clearance=False)
    return TaskDumpPlan("limited", blocks_clearance=True)


def symbol_address(system_map: str, name: str) -> int:
    """Return *name*'s address from ``System.map`` text; a KeyError if it is not there."""
    m = re.search(rf"^([0-9a-fA-F]+) \w {re.escape(name)}$", system_map, re.MULTILINE)
    if m is None:
        raise KeyError(f"{name} is not in System.map")
    return int(m.group(1), 16)


class TaskWalkError(ValueError):
    """The task list leads somewhere the image cannot be read."""


@dataclass(frozen=True)
class Task:
    """One task read from a memory image."""

    address: int
    pid: int
    comm: str
    state: int


_TASK_LIMIT = 4096


def decode_tasks(image: bytes, *, init_task: int, layout: TaskLayout) -> "list[Task]":
    """Walk ``init_task.tasks`` around the circular list in *image* (physical memory from 0)."""
    wide = layout.word == WORD_64
    ptr = "<Q" if wide else "<I"
    long_ = "<q" if wide else "<i"
    size = struct.calcsize(ptr)

    def read(phys: int, n: int) -> bytes:
        if phys < 0 or phys + n > len(image):
            raise TaskWalkError(f"address {phys:#x} is outside the {len(image):#x}-byte image")
        return image[phys : phys + n]

    def phys_of(virt: int) -> int:
        base = layout.kernel_base if virt >= layout.kernel_base else layout.page_offset
        return virt - base

    tasks: "list[Task]" = []
    addr = init_task
    for _ in range(_TASK_LIMIT):
        p = phys_of(addr)
        pid = struct.unpack("<i", read(p + layout.pid, 4))[0]
        comm = read(p + layout.comm, 16).split(b"\0", 1)[0].decode("latin1")
        state = struct.unpack(long_, read(p + layout.state, size))[0]
        tasks.append(Task(addr, pid, comm, state))
        nxt = struct.unpack(ptr, read(p + layout.tasks, size))[0] - layout.tasks
        if nxt == init_task or phys_of(nxt) == phys_of(init_task):
            return tasks
        # Validate the next task before reading it, so a bad link names itself.
        read(phys_of(nxt), 1)
        addr = nxt
    raise TaskWalkError(f"no way back to init_task after {_TASK_LIMIT} tasks")


def tasks_from_dump(image: bytes, system_map: str, layout: TaskLayout) -> str:
    """Return the task list of a stopped guest's memory image, one ``pid state comm`` per line.

    ``init_task`` is read from the guest's ``System.map``; a walk that leaves the
    image raises :class:`TaskWalkError`.
    """
    tasks = decode_tasks(image, init_task=symbol_address(system_map, "init_task"), layout=layout)
    return "".join(f"{t.pid} {t.state} {t.comm}\n" for t in tasks)
