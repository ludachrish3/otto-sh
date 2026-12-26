"""The fault reports the kmodcov guest kernels (2.6.16 to 6.17) print, as regex markers.

One list for the image build's smoke (``scripts/build_kmodcov_guest_images.py``)
and the guest access tests (``tests/e2e/cov/_kmodcov_guests.py``): WARN_ON, BUG(),
an oops, a general protection or invalid-opcode trap, a lockdep report, sleeping
or scheduling in atomic context, a stack dump, a panic, a kmemleak report or its
self-disable, a hung task, an RCU stall and the old allocator's corruption report,
which carries no ``BUG:``. 2.6.16 spells several
without the later ``BUG:``/``WARNING:`` prefix. The markers are unanchored: on
2.6.16's serial line kernel text is spliced onto what userland printed, so a real
report can follow a letter (``Starting dropbeBUG: soft lockup``). The one exception
is ``BUG:`` after ``ODE``, which 2.6.32's debugobjects prints at every boot
(``ODEBUG: 0 of 0 active objects replaced``) and is no fault. Standard library
only: the builder imports it before anything is installed.

The suites read the module loader's symbol-version diagnostics as faults too
(:data:`VERSION_DIAGNOSTICS`), so a module that loads with a version line, or is
refused for a symbol, fails the test it loaded in unless that test predicted the
exact line (:func:`diagnostics_mismatch`). The image smoke does not: it loads a
module of its own, built without versions, on every image. The forced-module taint
(:data:`FORCED_MODULE`) is read from ``/proc/sys/kernel/tainted`` where the kernel
has it, otherwise from the log (:func:`forced_taint`).
"""

import re

KERNEL_FAULT_MARKERS: "tuple[str, ...]" = (
    r"WARNING:",
    r"(?<!ODE)BUG:",
    r"Oops",
    r"INFO: possible",
    r"inconsistent lock state",
    r"[Kk]ernel BUG at",
    r"Badness in",
    r"general protection fault",
    r"invalid opcode:",
    r"Unable to handle kernel",
    r"scheduling while atomic",
    r"sleeping function called from invalid context",
    r"Call Trace:",
    r"Kernel panic",
    r"suspected memory leak",
    r"leak detector disabled",
    # A task name may be empty or hold spaces ("io worker"), and is at most 15 characters
    # (TASK_COMM_LEN is 16); it ends at ":<pid>", within the line.
    r"INFO: task [^\r\n]{0,15}:\d+ blocked for more than",
    r"detected (?:expedited )?stalls?\b",
    r"Slab corruption",
)


VERSION_DIAGNOSTICS: "tuple[str, ...]" = (
    # A module with no version for a symbol, before 2.6.32: loaded, the kernel tainted.
    r"no version for",
    # A library whose exports have no CRCs, before 2.6.32: loaded, the kernel tainted.
    r"No versions for exported symbols",
    # A version entry whose CRC is not the exporter's: refused, everywhere.
    r"disagrees about version of symbol",
    # A version entry missing from 2.6.32 on: refused to 4.4, a warning from 5.4.
    r"no symbol version for",
    # A symbol the loader did not resolve, for whatever reason: the load is refused.
    r"Unknown symbol",
    # A module built for another kernel: refused before any symbol is read.
    r"version magic",
)
"""The module loader's symbol-version lines, as markers the suites read and the smoke does not."""


def markers_pattern(*extra: str) -> "re.Pattern[str]":
    """One pattern: *extra* (tried first), then :data:`KERNEL_FAULT_MARKERS`."""
    return re.compile("|".join((*extra, *KERNEL_FAULT_MARKERS)))


_FAULTS = markers_pattern(*VERSION_DIAGNOSTICS)


def kernel_log_faults(text: str) -> "list[str]":
    """The lines of a guest's kernel log that report a fault or a version diagnostic, in order."""
    return [line for line in text.splitlines() if _FAULTS.search(line)]


CHECKPOINT = "OTTO_KMODCOV_CHECKPOINT"
"""The word a lane's guest script writes to the kernel log, with a number, at each checkpoint."""

_CHECKPOINT_LINE = re.compile(rf"\b{CHECKPOINT} (\d+)\s*$")


INJECTED = "FAULT_INJECTION: forcing a failure"
"""How the kernel's fault injector starts each report; the task's stack follows."""

_EXPECTED_STACK = re.compile(
    rf"{INJECTED}|allocation failure|vmalloc error: size|kobject_add(?:_internal)? failed"
)
"""What prints a stack because an allocation was made to fail: the injector itself, the
allocator's own complaint (5.15 words one of a vmalloc differently), and sysfs when it could
not add a directory."""


_PAGE_FAULT = re.compile(r"\bdo_page_fault\b")
"""In the stack of a report about a page fault's allocation: some kernels then call their
out-of-memory killer (4.4 and 3.13 do), however much memory is free."""


def injected_reports(log_text: str) -> "list[str]":
    """Return the injector's reports in *log_text*, each with all that follows it up to the next."""
    return [INJECTED + rest for rest in log_text.split(INJECTED)[1:]]


def _faults_under_injection(lines: "list[str]") -> "set[int]":
    """Return where in *lines* the faults are, leaving out what a failed allocation explains.

    That is one stack per message that prints a stack, the out-of-memory killer's among them
    when a page fault lost the allocation.
    """
    explained = False
    injector = page_fault = False
    found = set()
    for index, line in enumerate(lines):
        if _EXPECTED_STACK.search(line):
            explained = True
            page_fault = False
            injector = INJECTED in line
        elif page_fault and "invoked oom-killer" in line:
            explained = True
            injector = page_fault = False
        elif injector and _PAGE_FAULT.search(line):
            page_fault = True
        elif _FAULTS.search(line):
            if not (explained and "Call Trace:" in line):
                found.add(index)
            explained = False
    return found


def checkpoint_faults(
    log_text: str, expected_markers: int, *, injected: bool = False
) -> "list[str]":
    """Return what is wrong with a kernel log drained at numbered checkpoints.

    *log_text* is every drain, in order. It must hold each checkpoint from 1 to
    *expected_markers* once and in order: a number that is missing means the log wrapped
    between two drains, so what the kernel said there is lost, and that is a fault as much
    as a report is. Those come first, then every fault line with the last checkpoint
    before it. With *injected* allocations were made to fail while the log was written, so
    the stacks that go with that are expected, and nothing else is.
    """
    faults = []
    reports = []
    lines = log_text.splitlines()
    unexpected = _faults_under_injection(lines) if injected else None
    seen: "list[int]" = []
    for index, line in enumerate(lines):
        mark = _CHECKPOINT_LINE.search(line)
        if mark is not None:
            number = int(mark.group(1))
            if number in seen:
                faults.append(f"checkpoint {number} is in the log more than once")
            elif seen and number < max(seen):
                faults.append(f"checkpoint {number} comes after checkpoint {max(seen)}")
            elif not 1 <= number <= expected_markers:
                faults.append(f"checkpoint {number} is none of 1 to {expected_markers}")
            seen.append(number)
        elif _FAULTS.search(line) and (unexpected is None or index in unexpected):
            reports.append(f"after checkpoint {seen[-1] if seen else 0}: {line}")
    missing = sorted(set(range(1, expected_markers + 1)) - set(seen))
    faults += [f"checkpoint {n} is missing: the kernel log wrapped there" for n in missing]
    return faults + reports


FORCED_MODULE = 1 << 1
"""The taint bit a module loaded without the versions the kernel checks sets
(``TAINT_FORCED_MODULE``). From 3.2 every out-of-tree module sets bit 12
(4096), a refused load too; that one is expected, this one never is."""

FORCED_TAINT_LINES = ("kernel tainted", "Tainting kernel")
"""What the loader prints when it sets :data:`FORCED_MODULE` for missing versions."""

ABSENT_TAINT = "absent"
"""What the guest's taint read prints where the kernel has no ``/proc/sys/kernel/tainted``."""

TAINT_READ = f"cat /proc/sys/kernel/tainted 2>/dev/null || echo {ABSENT_TAINT}"
"""The shell command a test reads the taint with; :func:`taint_value` parses its output."""


TAINT_FILE_ABSENT_SERIES = ("2.6.16",)
"""The kernel series whose guests have no ``/proc/sys/kernel/tainted`` (measured: every
2.6.16 guest, debug and plain, reads ``absent``; every other guest a number)."""


def taint_file_absent(release: str) -> bool:
    """Whether a guest of kernel *release* has no taint file, so the log is the evidence."""
    return ".".join(release.split(".")[:3]) in TAINT_FILE_ABSENT_SERIES


def taint_value(output: str) -> "int | None":
    """The taint :data:`TAINT_READ` printed; None where the kernel has no taint file.

    No 2.6.16 guest, debug or plain, has the file (:data:`TAINT_FILE_ABSENT_SERIES`):
    there the log is the evidence.
    """
    text = output.strip()
    if text == ABSENT_TAINT:
        return None
    if not text.isdigit():
        raise ValueError(f"the taint read printed {output!r}, neither a number nor {ABSENT_TAINT}")
    return int(text)


def forced_taint(taint: "int | None", log: str) -> bool:
    """Whether the forced-module taint is set: from *taint* when read, else from *log*."""
    if taint is not None:
        return bool(taint & FORCED_MODULE)
    return any(mark in line for line in log.splitlines() for mark in FORCED_TAINT_LINES)


_KERNEL_PREFIX = re.compile(r"(?:<\d+>)?(?:\[ *\d+\.\d+\] )?")
"""The priority (``<4>``) and printk timestamp (``[   12.5] ``) a kernel line may start with."""

_ERRNO_SUFFIX = re.compile(r" \(err -?\d+\)$")


def without_kernel_prefix(line: str) -> str:
    """*line* without the kernel's own priority and timestamp, or a trailing carriage return."""
    return _KERNEL_PREFIX.sub("", line.rstrip(), count=1)


def _is_diagnostic(line: str, expected: str) -> bool:
    """Whether *line* is *expected* and nothing else, behind the kernel's own prefix.

    An ``Unknown symbol`` line may also carry the ``(err N)`` 3.13 and later print.
    """
    text = without_kernel_prefix(line)
    if "Unknown symbol" in expected:
        text = _ERRNO_SUFFIX.sub("", text)
    return text == expected


def diagnostics_mismatch(
    faults: "list[str]", expected: "list[str] | tuple[str, ...]"
) -> "tuple[list[str], list[str]]":
    """The *faults* no *expected* line accounts for, and the *expected* lines no fault printed.

    Each expected line accounts for one fault line that is that diagnostic and
    nothing else (:func:`_is_diagnostic`), so a line that also reports a fault of
    its own, or names another module, is never excused. A line expected once and
    printed twice is unexpected the second time.
    """
    left = list(expected)
    unexpected = []
    for line in faults:
        match = next((e for e in left if _is_diagnostic(line, e)), None)
        if match is None:
            unexpected.append(line)
        else:
            left.remove(match)
    return unexpected, left
