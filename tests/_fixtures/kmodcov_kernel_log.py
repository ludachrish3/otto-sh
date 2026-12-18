"""The fault reports the kmodcov guest kernels (2.6.16 to 6.17) print, as regex markers.

One list for the image build's smoke (``scripts/build_kmodcov_guest_images.py``)
and the guest access tests (``tests/e2e/cov/_kmodcov_guests.py``): WARN_ON, BUG(),
an oops, a general protection or invalid-opcode trap, a lockdep report, sleeping
or scheduling in atomic context, a stack dump, a panic, a kmemleak report or its
self-disable, a hung task and an RCU stall. 2.6.16 spells several
without the later ``BUG:``/``WARNING:`` prefix. The markers are unanchored: on
2.6.16's serial line kernel text is spliced onto what userland printed, so a real
report can follow a letter (``Starting dropbeBUG: soft lockup``). The one exception
is ``BUG:`` after ``ODE``, which 2.6.32's debugobjects prints at every boot
(``ODEBUG: 0 of 0 active objects replaced``) and is no fault. Standard library
only: the builder imports it before anything is installed.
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
)


def markers_pattern(*extra: str) -> "re.Pattern[str]":
    """One pattern: *extra* (tried first), then :data:`KERNEL_FAULT_MARKERS`."""
    return re.compile("|".join((*extra, *KERNEL_FAULT_MARKERS)))


_FAULTS = markers_pattern()


def kernel_log_faults(text: str) -> "list[str]":
    """The lines of a guest's kernel log that report a fault, in order."""
    return [line for line in text.splitlines() if _FAULTS.search(line)]
