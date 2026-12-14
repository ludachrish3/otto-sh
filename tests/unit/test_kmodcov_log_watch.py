"""The guest cells' kernel-log windows: every line printed in a cell is read by some check.

A test's own window runs from its marker to the end of its body. Two stretches lie
outside every test body: the unload of what a test left loaded (done by the next
test's setup, exit dumps included) and the cell's final unload before the guest stops.
"""

import pytest

from tests.e2e.cov._kmodcov_cells import KernelLogWatch

pytestmark = pytest.mark.interpreter_agnostic

BOOT = "Linux version 2.6.25.20\nOTTO_GUEST_UP kernel=2.6.25.20\n"


def test_a_fault_while_unloading_a_tests_leftovers_is_seen_and_named_for_that_test():
    watch = KernelLogWatch()
    first = watch.marker_for("test_modes")
    assert watch.begin(BOOT, "test_modes") == []
    log = BOOT + first + "\notto_kmod_demo: 3 instrumented object(s)\n"
    assert watch.end(log) == []
    # The next test's setup unloads what test_modes left; the exit dump faults.
    log += "WARNING: at kernel/module.c:123 free_module()\n"
    faults = watch.begin(log, "test_reset")
    assert faults == ["WARNING: at kernel/module.c:123 free_module()"]
    assert watch.owner_of_last_window == "test_modes"


def test_a_fault_in_the_cells_final_unload_is_seen():
    watch = KernelLogWatch()
    marker = watch.marker_for("test_last")
    watch.begin(BOOT, "test_last")
    log = BOOT + marker + "\nloaded, queue capacity 8\n"
    assert watch.end(log) == []
    log += "BUG: unable to handle kernel paging request\n"
    assert watch.close(log) == ["BUG: unable to handle kernel paging request"]
    assert watch.owner_of_last_window == "test_last"


def test_a_clean_log_passes_every_window():
    watch = KernelLogWatch()
    log = BOOT
    for name in ("test_a", "test_b"):
        assert watch.begin(log, name) == []
        log += watch.marker_for(name) + "\nunloaded after 3 enqueue(s), 3 dropped\n"
        assert watch.end(log) == []
    assert watch.close(log) == []
