"""The guest cells' kernel-log windows: every line printed in a cell is read by some check.

A test's own window runs from its marker to the end of its body. Two stretches lie
outside every test body: the unload of what a test left loaded (done by the next
test's setup, exit dumps included) and the cell's final unload before the guest stops.
The next test writes its marker first and reads the log once: what precedes its marker
is the leftovers' stretch, so no line falls between two reads. A ring that wrapped past
a marker is reported, never guessed around.
"""

import pytest

from tests.e2e.cov._kmodcov_cells import KernelLogWatch

pytestmark = pytest.mark.interpreter_agnostic

BOOT = "Linux version 2.6.25.20\nOTTO_GUEST_UP kernel=2.6.25.20\n"
M = KernelLogWatch.marker_for


def test_a_fault_while_unloading_a_tests_leftovers_is_seen_and_named_for_that_test():
    watch = KernelLogWatch()
    log = BOOT + M("test_modes") + "\n"
    assert watch.begin(log, "test_modes") == []
    log += "otto_kmod_demo: 3 instrumented object(s)\n"
    assert watch.end(log) == []
    # The next test's setup unloads what test_modes left; the exit dump faults.
    log += "WARNING: at kernel/module.c:123 free_module()\n" + M("test_reset") + "\n"
    faults = watch.begin(log, "test_reset")
    assert faults == ["WARNING: at kernel/module.c:123 free_module()"]
    assert watch.owner_of_last_window == "test_modes"
    assert watch.owner == "test_reset"


def test_a_line_printed_after_the_new_marker_belongs_to_the_new_test():
    # One snapshot after the marker is written: nothing falls between two reads.
    watch = KernelLogWatch()
    log = BOOT + M("test_a") + "\n"
    watch.begin(log, "test_a")
    log += "body\n"
    watch.end(log)
    log += M("test_b") + "\nBUG: unable to handle kernel paging request\n"
    assert watch.begin(log, "test_b") == []
    assert watch.end(log) == ["BUG: unable to handle kernel paging request"]


def test_a_fault_in_the_cells_final_unload_is_seen():
    watch = KernelLogWatch()
    log = BOOT + M("test_last") + "\n"
    watch.begin(log, "test_last")
    log += "loaded, queue capacity 8\n"
    assert watch.end(log) == []
    log += "BUG: unable to handle kernel paging request\n"
    assert watch.close(log) == ["BUG: unable to handle kernel paging request"]
    assert watch.owner_of_last_window == "test_last"


def test_a_clean_log_passes_every_window():
    watch = KernelLogWatch()
    log = BOOT
    for name in ("test_a", "test_b"):
        log += M(name) + "\n"
        assert watch.begin(log, name) == []
        log += "unloaded after 3 enqueue(s), 3 dropped\n"
        assert watch.end(log) == []
    assert watch.close(log) == []


REFUSAL = (
    "otto_kmod_demo: disagrees about version of symbol kmodcov_register\n"
    "otto_kmod_demo: Unknown symbol kmodcov_register (err -22)\n"
)
PREDICTED = (
    "otto_kmod_demo: disagrees about version of symbol kmodcov_register",
    "otto_kmod_demo: Unknown symbol kmodcov_register",
)


def test_predicted_diagnostics_are_allowed_inside_their_test_only():
    watch = KernelLogWatch()
    log = BOOT + M("test_refused") + "\n"
    watch.begin(log, "test_refused")
    log += REFUSAL
    assert watch.end(log, expected=PREDICTED) == []
    # The next test's setup reads only what followed the refused test's body.
    log += M("test_next") + "\n"
    assert watch.begin(log, "test_next") == []
    log += REFUSAL
    assert watch.end(log) == REFUSAL.splitlines()


def test_a_predicted_diagnostic_that_does_not_appear_fails_its_test():
    watch = KernelLogWatch()
    log = BOOT + M("test_refused") + "\n"
    watch.begin(log, "test_refused")
    log += REFUSAL.splitlines()[1] + "\n"
    assert watch.end(log, expected=PREDICTED) == [f"missing: {PREDICTED[0]}"]


def test_a_fault_after_a_test_body_is_read_once_by_the_next_setup():
    watch = KernelLogWatch()
    log = BOOT + M("test_a") + "\n"
    watch.begin(log, "test_a")
    log += "WARNING: at x.c:1 y()\n"
    assert watch.end(log) == ["WARNING: at x.c:1 y()"]
    log += "BUG: unable to handle kernel paging request\n" + M("test_b") + "\n"
    assert watch.begin(log, "test_b") == ["BUG: unable to handle kernel paging request"]


def test_a_crlf_log_is_cut_exactly_after_the_body():
    watch = KernelLogWatch()
    log = BOOT + M("test_refused") + "\r\n"
    watch.begin(log, "test_refused")
    log += REFUSAL.replace("\n", "\r\n")
    assert watch.end(log, expected=PREDICTED) == []
    log += "WARNING: at x.c:1 y()\r\n" + M("test_next") + "\r\n"
    assert watch.begin(log, "test_next") == ["WARNING: at x.c:1 y()"]


def test_lines_after_the_body_that_repeat_its_last_lines_are_all_read():
    watch = KernelLogWatch()
    log = BOOT + M("test_a") + "\n"
    watch.begin(log, "test_a")
    body = "unloading\nunloaded after 3 enqueue(s), 3 dropped\nlibrary gone\n"
    log += body
    assert watch.end(log) == []
    log += "BUG: unable to handle kernel paging request\n" + body + M("test_b") + "\n"
    assert watch.begin(log, "test_b") == ["BUG: unable to handle kernel paging request"]


def test_a_ring_that_wrapped_past_the_previous_marker_fails_the_next_setup_loudly():
    watch = KernelLogWatch()
    log = BOOT + M("test_refused") + "\n"
    watch.begin(log, "test_refused")
    body = "".join(f"filler {i}\n" for i in range(5)) + REFUSAL
    log += body
    assert watch.end(log, expected=PREDICTED) == []
    # The ring wraps: the boot, the marker and the body's head are gone, and the
    # body's last lines repeat before a fault.
    wrapped = (
        "filler 4\n" + REFUSAL + "BUG: lost\n" + "filler 4\n" + REFUSAL + M("test_next") + "\n"
    )
    faults = watch.begin(wrapped, "test_next")
    assert len(faults) == 1
    assert "wrapped past" in faults[0]
    assert M("test_refused") in faults[0]
    assert "log_buf_len" in faults[0]
    # The new marker is established all the same: the next read starts from it.
    assert watch.owner == "test_next"
    assert watch.end(wrapped) == []


def test_a_ring_that_wrapped_past_the_current_marker_fails_the_test_loudly():
    watch = KernelLogWatch()
    log = BOOT + M("test_a") + "\n"
    watch.begin(log, "test_a")
    faults = watch.end("only the newest lines\n")
    assert len(faults) == 1
    assert "wrapped past" in faults[0]


def test_a_setup_without_its_own_marker_in_the_log_is_refused():
    watch = KernelLogWatch()
    with pytest.raises(AssertionError, match="test_a"):
        watch.begin(BOOT, "test_a")


PREFIXES = ["", "<4>", "[   12.345678] ", "<4>[   12.345678] "]


@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_marker_is_found_behind_the_kernels_own_prefix(prefix):
    watch = KernelLogWatch()
    log = f"BUG: at boot\n{prefix}{M('B')}\nbody\n"
    assert watch.begin(log, "B") == ["BUG: at boot"]
    assert watch.end(log + "WARNING: after\n") == ["WARNING: after"]


FAULTY = f"BUG: corrupted state {M('B')}"


def test_a_fault_line_that_ends_with_the_marker_is_read_before_the_marker():
    log = f"{FAULTY}\n{M('B')}\n"
    assert KernelLogWatch().begin(log, "B") == [FAULTY]


def test_a_fault_line_that_ends_with_the_marker_is_read_after_the_marker():
    watch = KernelLogWatch()
    log = f"{M('B')}\nbody\n"
    assert watch.begin(log, "B") == []
    assert watch.end(f"{log}{FAULTY}\nmore\n") == [FAULTY]


def test_a_fault_line_that_ends_with_the_marker_is_no_marker():
    with pytest.raises(AssertionError, match="shares a line with other text"):
        KernelLogWatch().begin(f"{FAULTY}\n", "B")


@pytest.mark.parametrize("line", [f"{M('B')} again", f"x {M('B')}", f"[1.0] <4>[2.0] {M('B')}"])
def test_a_line_that_only_contains_the_marker_does_not_cut_the_kept_log(line):
    assert KernelLogWatch.tail(f"boot\n{M('B')}\nbody\n{line}\nend\n", M("B")) == (
        f"body\n{line}\nend"
    )


def test_the_kept_log_is_all_of_it_where_the_marker_is_gone():
    assert KernelLogWatch.tail("a\nb\n", M("B")) == "a\nb"


BETWEEN = f"{M('B')}\nBUG: fault between markers\n{M('B')}\n"
TWICE = "'OTTO_KMODCOV_TEST B' stands 2 times"


def test_a_marker_that_stands_twice_is_refused_at_the_end_of_the_body():
    watch = KernelLogWatch()
    assert watch.begin(f"{M('B')}\n", "B") == []
    with pytest.raises(AssertionError, match=TWICE):
        watch.end(BETWEEN)


def test_a_marker_that_stands_twice_is_refused_at_the_start_of_the_body():
    with pytest.raises(AssertionError, match=TWICE):
        KernelLogWatch().begin(BETWEEN, "B")


def test_the_previous_tests_marker_standing_twice_is_refused_on_either_side_of_the_new_one():
    for log in (f"{BETWEEN}{M('C')}\n", f"{M('B')}\n{M('C')}\n{M('B')}\n"):
        watch = KernelLogWatch()
        watch.begin(f"{M('B')}\n", "B")
        with pytest.raises(AssertionError, match=TWICE):
            watch.begin(log, "C")


def test_a_marker_that_stands_twice_is_refused_after_the_final_unload():
    watch = KernelLogWatch()
    watch.begin(f"{M('B')}\n", "B")
    with pytest.raises(AssertionError, match=TWICE):
        watch.close(BETWEEN)


def test_a_log_is_not_cut_at_a_marker_that_stands_twice():
    with pytest.raises(AssertionError, match=TWICE):
        KernelLogWatch.tail(BETWEEN, M("B"))
    # Behind another prefix it is the same marker line.
    with pytest.raises(AssertionError, match=TWICE):
        KernelLogWatch.tail(f"<4>{M('B')}\n[   12.5] {M('B')}\n", M("B"))


def test_the_kept_log_is_whole_where_it_cannot_be_cut(tmp_path):
    kept = tmp_path / "b.dmesg"
    assert KernelLogWatch.keep(kept, f"boot\n{M('B')}\nbody\n", M("B")) == "body"
    assert kept.read_text() == "body"
    with pytest.raises(AssertionError, match=TWICE):
        KernelLogWatch.keep(kept, BETWEEN, M("B"))
    assert kept.read_text() == BETWEEN


def test_a_marker_printed_onto_another_line_is_reported_with_that_line():
    with pytest.raises(AssertionError, match=r"shares a line with other text.*usb 1-1: new"):
        KernelLogWatch().begin(f"boot\nusb 1-1: new {M('B')}\n", "B")
