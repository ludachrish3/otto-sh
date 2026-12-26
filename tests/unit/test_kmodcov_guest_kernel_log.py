"""The kmodcov guests' kernel-log oracle, with no bed.

``tests/e2e/cov/test_kmodcov_guest_access_e2e.py`` fails a guest whose ``dmesg``
after boot holds a fault report. Each line below has the shape one of the guest
kernels (2.6.16.62 to 6.17.13) prints for that fault; each is
checked bare, behind a ``<N>`` log level and behind a printk timestamp.
"""

import pytest

from tests._fixtures.kmodcov_kernel_log import (
    ABSENT_TAINT,
    CHECKPOINT,
    FORCED_MODULE,
    checkpoint_faults,
    diagnostics_mismatch,
    forced_taint,
    kernel_log_faults,
    markers_pattern,
    taint_file_absent,
    taint_value,
)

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
    "kmemleak-leaks": "kmemleak: 2 new suspected memory leaks (see /sys/kernel/debug/kmemleak)",
    "kmemleak-disabled": "kmemleak: Kernel memory leak detector disabled",
    "hung-task": "INFO: task kworker/0:1:12 blocked for more than 120 seconds.",
    "rcu-stall": "rcu: INFO: rcu_preempt detected stalls on CPUs/tasks:",
    "rcu-self-stall": "INFO: rcu_sched self-detected stall on CPU",
    "rcu-stall-suppressed": "rcu: INFO: rcu_preempt detected stall, but suppressed full report",
    "rcu-expedited-stall-4.4": (
        "INFO: rcu_sched detected expedited stalls on CPUs/tasks: { 1-... } 2100 jiffies s: 13"
    ),
    "hung-task-name-with-space": "INFO: task io worker:123 blocked for more than 120 seconds.",
    "hung-task-empty-name": "INFO: task :123 blocked for more than 120 seconds.",
    "hung-task-15-char-name": "INFO: task abcdefghijklmno:7 blocked for more than 120 seconds.",
    "slab-corruption-2616": "Slab corruption: start=ffff81000fb1c000, len=2048",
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


@pytest.mark.parametrize("prefix", list(PREFIXES.values()), ids=list(PREFIXES))
@pytest.mark.parametrize(
    "line",
    [
        "rcu: \tRCU CPU stall warnings timeout set to 21 (rcu_cpu_stall_timeout).",
        "rcu: \tAdditional per-CPU info printed with stalls.",
        "kmemleak: Kernel memory leak detector initialized (mem pool available: 15000)",
        "kmemleak: Automatic memory scanning thread started",
        "RCU lockdep checking is enabled.",
        "INFO: task abcdefghijklmnop:7 blocked for more than 120 seconds.",
        "INFO: task kworker blocked for more than 120 seconds.",
        "INFO: task kworker:12 is not blocked",
    ],
)
def test_modern_boot_banners_are_not_faults(line, prefix):
    assert kernel_log_faults(f"{prefix}{line}\n") == []


# --- Symbol versions: the loader's diagnostics, and the forced-module taint ---

VERSION_LINES = {
    "no-version-for": 'otto_kmod_demo: no version for "struct_module" found: kernel tainted.',
    "no-export-versions": "otto_kmodcov: No versions for exported symbols. Tainting kernel.",
    "disagrees": "otto_kmod_demo: disagrees about version of symbol kmodcov_register",
    "no-symbol-version": "otto_kmod_demo: no symbol version for kmodcov_register",
    "unknown-symbol": "otto_kmod_demo: Unknown symbol kmodcov_register (err -22)",
    "version-magic": (
        "otto_kmod_demo: version magic '2.6.25.20 SMP mod_unload ' "
        "should be '2.6.25.20 SMP mod_unload 686 '"
    ),
}


@pytest.mark.parametrize("prefix", list(PREFIXES.values()), ids=list(PREFIXES))
@pytest.mark.parametrize("line", list(VERSION_LINES.values()), ids=list(VERSION_LINES))
def test_a_version_diagnostic_is_a_fault_of_the_suites(line, prefix):
    assert kernel_log_faults(f"{prefix}{line}\n") == [f"{prefix}{line}"]


def test_the_version_diagnostics_are_not_in_the_image_smokes_markers():
    # The smoke loads its own module, built without versions, on every image.
    for line in VERSION_LINES.values():
        assert markers_pattern().search(line) is None, line


def test_the_out_of_tree_taint_line_is_not_a_fault():
    assert kernel_log_faults("otto_kmodcov: loading out-of-tree module taints kernel.\n") == []


@pytest.mark.parametrize(
    ("output", "taint"),
    [("0", 0), ("4096\n", 4096), ("4098", 4098), (ABSENT_TAINT, None)],
)
def test_the_taint_value_is_read_or_absent(output, taint):
    assert taint_value(output) == taint


@pytest.mark.parametrize("output", ["", "cat: can't open", "12a"])
def test_a_taint_value_that_is_neither_a_number_nor_absent_is_refused(output):
    with pytest.raises(ValueError, match="taint"):
        taint_value(output)


def test_the_forced_bit_is_bit_one():
    assert FORCED_MODULE == 2


@pytest.mark.parametrize(
    ("taint", "log", "forced"),
    [
        (0, "", False),
        (4096, "otto_kmodcov: loading out-of-tree module taints kernel.\n", False),
        (4098, "", True),
        (2, "", True),
        # Read from the kernel, the value is the evidence; the log is not consulted.
        (4096, VERSION_LINES["no-version-for"] + "\n", False),
        # No /proc/sys (the plain 2.6.16 images): the log is the evidence.
        (None, "", False),
        (None, "otto_kmodcov: loading out-of-tree module taints kernel.\n", False),
        (None, VERSION_LINES["no-version-for"] + "\n", True),
        (None, VERSION_LINES["no-export-versions"] + "\n", True),
    ],
)
def test_forced_taint_reads_the_value_or_else_the_log(taint, log, forced):
    assert forced_taint(taint, log) is forced


def test_expected_diagnostics_match_one_to_one_with_or_without_an_err_suffix():
    faults = [
        "<4>[  3.1] otto_kmod_demo: disagrees about version of symbol kmodcov_register",
        "<4>[  3.1] otto_kmod_demo: Unknown symbol kmodcov_register (err -22)",
        "otto_kmod_demo: Unknown symbol __gcov_init",
    ]
    expected = [
        "otto_kmod_demo: Unknown symbol __gcov_init",
        "otto_kmod_demo: disagrees about version of symbol kmodcov_register",
        "otto_kmod_demo: Unknown symbol kmodcov_register",
    ]
    assert diagnostics_mismatch(faults, expected) == ([], [])


def test_an_unexpected_line_and_a_missing_one_are_both_named():
    faults = [
        "otto_kmod_demo: Unknown symbol kmodcov_register_all",
        "WARNING: at kernel/module.c:1 x()",
    ]
    unexpected, missing = diagnostics_mismatch(
        faults, ["otto_kmod_demo: Unknown symbol kmodcov_register"]
    )
    assert unexpected == faults
    assert missing == ["otto_kmod_demo: Unknown symbol kmodcov_register"]


def test_a_line_expected_once_and_printed_twice_is_unexpected_the_second_time():
    line = "otto_kmod_demo: no symbol version for kmodcov_register"
    assert diagnostics_mismatch([line, line], [line]) == ([line], [])


@pytest.mark.parametrize(
    ("release", "absent"),
    [
        ("2.6.16.62", True),
        ("2.6.25.20", False),
        ("2.6.32.71", False),
        ("3.13.11", False),
        ("6.17.13", False),
    ],
)
def test_only_the_2_6_16_guests_have_no_taint_file(release, absent):
    assert taint_file_absent(release) is absent


@pytest.mark.parametrize(
    "line",
    [
        # An independent fault on the line: never consumed by an expected diagnostic.
        "BUG: corrupted state otto_kmod_demo: Unknown symbol kmodcov_register (err -22)",
        # Another module whose name merely ends with the expected one.
        "xotto_kmod_demo: Unknown symbol kmodcov_register",
        "<4>[    3.1] my_otto_kmod_demo: Unknown symbol kmodcov_register",
        # An errno suffix belongs to Unknown symbol lines only.
        "otto_kmod_demo: disagrees about version of symbol kmodcov_register (err -22)",
        # Text after the diagnostic.
        "otto_kmod_demo: Unknown symbol kmodcov_register (err -22) and more",
    ],
)
def test_an_expected_diagnostic_matches_only_its_whole_line(line):
    expected = [
        "otto_kmod_demo: Unknown symbol kmodcov_register",
        "otto_kmod_demo: disagrees about version of symbol kmodcov_register",
    ]
    unexpected, _ = diagnostics_mismatch([line], expected)
    assert unexpected == [line]


@pytest.mark.parametrize("prefix", list(PREFIXES.values()), ids=list(PREFIXES))
# 3.13 and 4.4 print (err 0) for a symbol nothing exports.
@pytest.mark.parametrize("suffix", ["", " (err 0)", " (err -2)", " (err -22)"])
def test_an_expected_unknown_symbol_matches_behind_any_kernel_prefix(prefix, suffix):
    line = f"{prefix}otto_kmod_demo: Unknown symbol kmodcov_register{suffix}"
    assert diagnostics_mismatch([line], ["otto_kmod_demo: Unknown symbol kmodcov_register"]) == (
        [],
        [],
    )


def _drained(*numbers: int, extra: "dict[int, str] | None" = None) -> str:
    """A drained log: a line, then the marker, per number; *extra* follows its number's marker."""
    lines = []
    for n in numbers:
        lines += [f"<6>[   {n}.000000] demo: loaded", f"<12>[   {n}.100000] {CHECKPOINT} {n}"]
        lines += [(extra or {}).get(n, "")]
    return "\n".join(lines) + "\n"


def test_a_whole_clean_log_has_no_fault():
    assert checkpoint_faults(_drained(1, 2, 3), 3) == []
    # 2.6.16 prints no level and no timestamp.
    assert checkpoint_faults(f"{CHECKPOINT} 1\r\n{CHECKPOINT} 2\r\n", 2) == []


def test_a_log_that_wrapped_between_two_checkpoints_is_a_fault():
    (fault,) = checkpoint_faults(_drained(1, 3), 3)
    assert fault.startswith("checkpoint 2 is missing")
    # The last ones too: the text may simply end early.
    assert len(checkpoint_faults(_drained(1), 3)) == 2
    assert len(checkpoint_faults("", 3)) == 3


def test_a_marker_cut_by_the_wrap_does_not_count():
    text = _drained(1, 2).replace(f"{CHECKPOINT} 2", "CHECKPOINT 2")
    assert [f.split(":")[0] for f in checkpoint_faults(text, 2)] == ["checkpoint 2 is missing"]


def test_a_repeated_a_misplaced_and_an_unknown_checkpoint_are_faults():
    assert checkpoint_faults(_drained(1, 2, 2), 2) == ["checkpoint 2 is in the log more than once"]
    assert checkpoint_faults(_drained(1, 3, 2), 3) == ["checkpoint 2 comes after checkpoint 3"]
    assert checkpoint_faults(_drained(1, 2), 1) == ["checkpoint 2 is none of 1 to 1"]


def test_a_report_names_the_checkpoint_before_it():
    report = "Slab corruption: start=ffff81000fb1c000, len=2048"
    assert checkpoint_faults(_drained(1, 2, extra={1: report}), 2) == [
        f"after checkpoint 1: {report}"
    ]
    assert checkpoint_faults(f"{report}\n{_drained(1)}", 1) == [f"after checkpoint 0: {report}"]
