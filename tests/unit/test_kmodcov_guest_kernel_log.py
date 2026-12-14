"""The kmodcov guests' kernel-log oracle, with no bed.

``tests/e2e/cov/test_kmodcov_guest_access_e2e.py`` fails a guest whose ``dmesg``
after boot holds a fault report. Each line below has the shape one of the three
guest kernels (2.6.16.62, 2.6.25.20, 2.6.32.71) prints for that fault; each is
checked bare, behind a ``<N>`` log level and behind a printk timestamp.
"""

import pytest

from tests._fixtures.kmodcov_kernel_log import kernel_log_faults

FAULT_LINES = {
    "warn-on": "WARNING: at drivers/base/core.c:122 device_release+0x5c/0x70()",
    "bug-generic": "BUG: unable to handle kernel NULL pointer dereference at 0000000000000008",
    "oops": "Oops: 0002 [#1] SMP",
    "lockdep-possible": "[ INFO: possible circular locking dependency detected ]",
    "lockdep-inconsistent": "[ INFO: inconsistent lock state ]",
    "bug-at": "kernel BUG at mm/slab.c:2794!",
    "bug-at-2616-x86_64": "Kernel BUG at mm/slab:2794",
    "badness-2616": "Badness in local_bh_enable at kernel/softirq.c:140",
    "gpf": "general protection fault: 0000 [#1] SMP",
    "invalid-opcode": "invalid opcode: 0000 [#1] SMP",
    "null-2616": "Unable to handle kernel NULL pointer dereference at 0000000000000008 RIP:",
    "atomic-2616": "scheduling while atomic: swapper/0x00000002/1",
    "atomic": "BUG: scheduling while atomic: swapper/0/0x00000002",
    "sleeping-2616": "Debug: sleeping function called from invalid context at mm/slab.c:2063",
    "sleeping": "BUG: sleeping function called from invalid context at mm/slab.c:3055",
    "call-trace": "Call Trace:",
    "panic": "Kernel panic - not syncing: Attempted to kill init!",
}

PREFIXES = {"bare": "", "level": "<4>", "timestamp": "[    1.234567] ", "both": "<1>[   12.5] "}


@pytest.mark.parametrize("prefix", list(PREFIXES.values()), ids=list(PREFIXES))
@pytest.mark.parametrize("line", list(FAULT_LINES.values()), ids=list(FAULT_LINES))
def test_a_fault_line_is_found(line, prefix):
    text = f"Linux version 2.6.16.62\n{prefix}{line}\nFreeing unused kernel memory: 200k freed\n"
    assert kernel_log_faults(text) == [f"{prefix}{line}"]


@pytest.mark.parametrize("prefix", list(PREFIXES.values()), ids=list(PREFIXES))
def test_the_debugobjects_boot_summary_is_not_a_fault(prefix):
    assert kernel_log_faults(f"{prefix}ODEBUG: 0 of 0 active objects replaced\n") == []


def test_a_clean_boot_has_no_faults():
    clean = (
        "Linux version 2.6.32.71 (gcc version 4.7.4)\n"
        "Checking 'hlt' instruction... OK.\n"
        "debug: unmapping init memory ffffffff81400000..ffffffff8146e000\n"
        "e1000: eth0: e1000_probe: Intel(R) PRO/1000 Network Connection\n"
    )
    assert kernel_log_faults(clean) == []


@pytest.mark.parametrize(
    "line",
    ["Starting dropbeBUG: soft lockup detected on CPU#0!", "rcS: startingBadness in foo at x.c:1"],
)
def test_a_fault_spliced_onto_user_text_is_still_a_fault(line):
    assert kernel_log_faults(line + "\n") == [line]
