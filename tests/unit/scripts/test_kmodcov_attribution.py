"""Unit guards for the kmodcov attribution harness (``scripts/kmodcov_attribution``).

Nothing here boots a guest, runs QEMU or docker, or builds a module. The boot
command line is read from the guest recipe; asset paths are stubbed so no pinned
file is fetched. The classifier is fed trimmed serial logs kept from the 2.6
attribution runs (``data/kmodcov_attribution``, trimmed to the lines it reads)
and synthetic logs; the task-list decoder walks a small synthetic memory image.
"""

import contextlib
import gzip
import json
import lzma
import re
import socket
import struct
import subprocess
import tarfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.kmodcov_attribution import attrib, evaluate, runset
from tests._fixtures.kmodcov_published_all import published_all  # noqa: F401 -- a fixture

DATA = Path(__file__).parent / "data" / "kmodcov_attribution"
GUEST_SCRIPT = Path(attrib.__file__).with_name("guest_script.sh")


@pytest.fixture
def no_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve every asset to a path under /assets instead of fetching it."""
    monkeypatch.setattr(attrib, "asset", lambda name: Path("/assets") / name)
    monkeypatch.delenv("OTTO_KMODCOV_QEMU_PREFIX", raising=False)


# ---- boot command line ------------------------------------------------------


@pytest.mark.usefixtures("published_all", "no_fetch")
def test_a_modern_guest_boots_with_its_recipe_memory_command_line_and_dump_size():
    argv = attrib.boot_argv("kg44-64", mem_dump=True)
    assert argv[0] == "qemu-system-x86_64"
    assert argv[argv.index("-m") + 1] == "512"
    append = argv[argv.index("-append") + 1]
    assert append.startswith("console=ttyS0 panic=1 otto.ip=10.0.2.15 ")
    assert "otto.host=kg44-64" in append
    assert append.endswith("pci=noacpi debug_pagealloc=on")
    assert argv[argv.index("-monitor") + 1] == "unix:monitor.sock,server,nowait"
    assert attrib.pmemsave_command("kg44-64", Path("/r/mem.bin")) == (
        'pmemsave 0 0x20000000 "/r/mem.bin"'
    )
    assert argv[argv.index("-kernel") + 1] == "/assets/kg44-64.bzImage"
    assert argv[argv.index("-smp") + 1] == "2,sockets=2,cores=1,threads=1"
    assert "e1000,netdev=n0" in argv


@pytest.mark.usefixtures("no_fetch")
def test_an_old_guest_keeps_256_mb_and_the_smoke_command_line():
    argv = attrib.boot_argv("kg2616-32", mem_dump=True)
    assert argv[0] == "qemu-system-i386"
    assert argv[argv.index("-m") + 1] == "256"
    assert argv[argv.index("-append") + 1] == (
        "console=ttyS0 panic=1 otto.ip=10.0.2.15 otto.mask=255.255.255.0 "
        "otto.gw=10.0.2.2 otto.host=kg2616-32"
    )
    assert attrib.pmemsave_command("kg2616-32", Path("/m.bin")) == 'pmemsave 0 0x10000000 "/m.bin"'
    assert attrib.dump_size("kg2616-32") == 0x10000000


@pytest.mark.usefixtures("no_fetch")
def test_guest_memory_is_ordinary_ram_with_or_without_a_dump():
    with_dump = attrib.boot_argv("kg2625-64", mem_dump=True)
    assert with_dump == attrib.boot_argv("kg2625-64", mem_dump=False)
    assert not any("memory-backend" in a or "mem-path" in a for a in with_dump)
    assert with_dump[with_dump.index("-m") + 1] == "256"


@pytest.mark.usefixtures("no_fetch")
def test_a_qemu_prefix_names_the_emulator_and_its_firmware(monkeypatch):
    monkeypatch.setenv("OTTO_KMODCOV_QEMU_PREFIX", "/sdk/usr")
    argv = attrib.boot_argv("kg2625-64", mem_dump=False)
    assert argv[:3] == ["/sdk/usr/bin/qemu-system-x86_64", "-L", "/sdk/usr/share/qemu"]


# ---- sets -------------------------------------------------------------------


@pytest.mark.usefixtures("published_all")
def test_a_base_guest_runs_the_four_sets_and_stress_a_twin_three():
    assert attrib.sets_for("kg44-64") == ["a", "b", "c", "d", "s"]
    assert attrib.sets_for("kg44-64-gcov") == ["a", "b", "k"]


@pytest.mark.usefixtures("published_all")
def test_a_twin_runs_no_library_set():
    with pytest.raises(ValueError, match="kernel-gcov twin"):
        attrib.check_set("kg44-64-gcov", "d")
    with pytest.raises(ValueError, match="base guest"):
        attrib.check_set("kg44-64", "k")


def test_stress_is_at_most_150_rounds_per_boot():
    assert attrib.STRESS_ROUNDS_MAX == 150
    with pytest.raises(ValueError, match="at most 150"):
        attrib.check_rounds(151)
    attrib.check_rounds(150)


def test_each_set_injects_its_modules():
    assert attrib.MODULES["a"] == []
    assert attrib.MODULES["b"] == ["hello.ko"]
    assert attrib.MODULES["c"] == ["otto_kmodcov.ko"]
    assert attrib.MODULES["d"] == ["otto_kmodcov.ko", "otto_kmod_demo.ko", "otto_kmod_demo2.ko"]
    assert attrib.MODULES["s"] == attrib.MODULES["d"]
    assert attrib.MODULES["k"] == ["otto_kmod_demo.ko"]


# ---- injected initramfs -----------------------------------------------------


def test_a_newc_archive_reads_back_after_the_published_one():
    published = gzip.compress(attrib.newc([("etc/inittab", 0o100644, b"ttyS0::respawn:x\n")]))
    extra = gzip.compress(attrib.newc([("etc/attrib.sh", 0o100755, b"#!/bin/sh\n")]))
    both = published + extra
    assert attrib.read_newc(gzip.decompress(both), "etc/inittab") == b"ttyS0::respawn:x\n"
    assert attrib.read_newc(gzip.decompress(both), "etc/attrib.sh") == b"#!/bin/sh\n"
    assert attrib.read_newc(gzip.decompress(both), "nope") is None


def test_the_inittab_gains_one_once_line():
    stock = b"::sysinit:/etc/rc\nttyS0::respawn:/sbin/getty -L ttyS0 115200 vt100\n"
    assert attrib.with_attrib_line(stock).endswith(b"::once:/bin/busybox sh /etc/attrib.sh\n")
    with pytest.raises(ValueError, match="ttyS0::respawn"):
        attrib.with_attrib_line(b"::sysinit:/etc/rc\n")


# ---- guest script -----------------------------------------------------------


def _script(st: str, rounds: int = 150) -> str:
    return subprocess.run(
        ["sh", str(GUEST_SCRIPT), st, str(rounds)], check=True, capture_output=True, text=True
    ).stdout


@pytest.mark.parametrize("st", ["a", "b", "c", "d", "s", "k"])
def test_every_set_script_is_valid_shell_and_reaps_the_heartbeat_before_the_end_marker(st):
    text = _script(st)
    subprocess.run(["sh", "-n"], input=text, check=True, text=True)
    assert f"set={st}" in text
    tail = text[text.index("p END") :]
    assert tail.index("wait $HB") < tail.index("AT_END_MARK")
    assert "KMEMLEAK bytes=" in text
    assert "/proc/config.gz" in text


def test_the_stress_script_runs_the_given_rounds_with_a_background_dump_and_reset():
    text = _script("s", 120)
    assert "R=120" in text
    assert "AT BG round=" in text
    assert "POSTUNLOAD $(left otto) refcnt_nonzero=$refbad" in text
    assert "AT LAYOUT" in text


@pytest.mark.parametrize(
    ("st", "module"),
    [
        ("b", "hello"),
        ("c", "otto_kmodcov"),
        ("d", "otto_kmodcov"),
        ("s", "otto_kmodcov"),
        ("k", "otto_kmod_demo"),
    ],
)
def test_every_unloading_set_reads_the_use_count_before_rmmod(st, module):
    text = _script(st)
    read = text.index(f"grep '^{module} ' /proc/modules")
    assert read < text.index(f"rmmod {module}", read)
    assert 'refcnt_nonzero=0"' not in text


def test_the_twin_resets_only_when_its_counters_are_there():
    text = _script("k")
    assert text.index('if [ -n "$fs" ]') < text.index("echo 1 > /dbg/gcov/reset")


def test_the_twin_stress_drives_the_kernel_gcov_files_and_loads_no_library():
    text = _script("k", 150)
    assert "otto_kmodcov.ko" not in text
    assert "/gcov/reset" in text
    assert "cov_dir" not in text


def test_the_guest_script_refuses_an_unknown_set():
    done = subprocess.run(
        ["sh", str(GUEST_SCRIPT), "q", "1"], capture_output=True, text=True, check=False
    )
    assert done.returncode != 0


# ---- classifier on the kept 2.6 logs ----------------------------------------


def _kept(name: str) -> str:
    return (DATA / name).read_text()


EINTR = "halted, end marker lost: open of /dev/ttyS0 failed EINTR"


@pytest.mark.parametrize(
    ("log", "cls", "stop", "passed"),
    [
        ("kg2625-64_a_boot-05.log", EINTR, True, False),
        ("kg2632-64_b_boot-16.log", EINTR, True, False),
        ("kg2616-64_c_boot-28.log", "completed", False, True),
        ("kg2616-64_d_boot-01.log", "completed", False, True),
        ("kg2616-64_s-run2_boot-01.log", "completed", False, True),
        ("kg2625-64_s-run2_boot-01.log", "completed with failure", False, False),
        ("kg2632-64_s-run2_boot-01.log", "completed with failure", False, False),
    ],
)
def test_the_kept_logs_get_their_findings_verdicts(log, cls, stop, passed):
    v = evaluate.classify(_kept(log))
    assert (v.cls, v.stop, v.passed) == (cls, stop, passed)
    # The 2.6 runs predate the evidence lines a clearance now needs.
    assert v.cleared is False
    assert "debug checks not shown active" in v.missing


def test_a_return_code_spliced_with_a_kernel_line_reads_as_its_digits():
    assert evaluate.classify(_kept("kg2616-64_c_boot-28.log")).failures == []


def test_the_lockdep_tables_filling_is_its_own_failure():
    assert (
        "lockdep table exhausted"
        in evaluate.classify(_kept("kg2625-64_s-run2_boot-01.log")).failures
    )


def test_the_2_6_32_stress_leak_fails_the_leak_check():
    v = evaluate.classify(_kept("kg2632-64_s-run2_boot-01.log"))
    assert v.leak_check == "failed"
    assert "lockdep table exhausted" in v.failures
    assert any(f.startswith("kmemleak") for f in v.failures)


def test_the_2_6_16_stress_overlapped_every_round():
    log = _kept("kg2616-64_s-run2_boot-01.log")
    rounds = int(re.search(r"^AT STRESS rounds=(\d+)", log, re.MULTILINE).group(1))
    v = evaluate.classify(log)
    assert "no overlap evidence" not in v.failures
    assert (v.overlap_rounds, v.stress_rounds) == (rounds, rounds)


def test_one_round_short_of_overlap_still_passes_overlap_and_shows_the_shortfall():
    log = _stress_log().replace("AT BG round=2 ops=40", "AT BG round=2 ops=0")
    v = evaluate.classify(log)
    assert (v.passed, v.overlap_rounds, v.stress_rounds) == (True, 2, 3)


def test_the_2_6_25_stress_fails_only_for_the_lockdep_tables():
    v = evaluate.classify(_kept("kg2625-64_s-run2_boot-01.log"))
    assert "no overlap evidence" not in v.failures
    assert (v.overlap_rounds, v.stress_rounds) == (299, 300)
    assert "lockdep table exhausted" in v.failures


def test_the_2_6_16_library_and_demo_cycle_printed_the_layout_line():
    assert (
        "no layout self-check line"
        not in evaluate.classify(_kept("kg2616-64_d_boot-01.log")).missing
    )


# ---- classifier on synthetic logs -------------------------------------------

_CHECKS = "HARNESS_CHECKS DEBUG_KERNEL DEBUG_FS DEBUG_SLAB DEBUG_KMEMLEAK\n"
_CONFIG = (
    "HARNESS_CONFIG source=kg44-64-config CONFIG_DEBUG_KERNEL=y\n"
    "HARNESS_CONFIG source=kg44-64-config CONFIG_DEBUG_FS=y\n"
    "HARNESS_CONFIG source=kg44-64-config CONFIG_DEBUG_SLAB=y\n"
    "HARNESS_CONFIG source=kg44-64-config CONFIG_DEBUG_KMEMLEAK=y\n"
)


def _stress_log(
    *, overlap: bool = True, config: str = _CONFIG, kmemleak: "str | None" = "0"
) -> str:
    rounds = 3
    lines = [
        "HOST_BEFORE utc=x loadavg=0.1 0.1 0.1 1/1 1 | Mem: 1",
        _CHECKS.rstrip("\n"),
        *config.splitlines(),
        "AK_HB 1 step=boot",
        "AT START kernel=4.4.302 arch=x86_64 set=s",
        "otto_kmod_demo: 3 instrumented object(s), .gcda under /tmp/s",
        "otto_kmod_demo2: 1 instrumented object(s), .gcda under /tmp/s2",
    ]
    for i in range(1, rounds + 1):
        lines.append(f"AT round {i}")
        if overlap:
            lines.append(f"AT BG round={i} ops=40 errors=0")
    lines += [
        (
            f"AT STRESS rounds={rounds} requested={rounds} bad=0 bgbad=0 sysmodule_otto=0 "
            "procmodules_otto=0"
        ),
        "AT POSTUNLOAD sysmodule=0 procmodules=0 refcnt_nonzero=0",
    ]
    if kmemleak is not None:
        lines.append(f"AT KMEMLEAK bytes={kmemleak}")
    lines += [
        "AT END",
        "AT_END_MARK",
        "System halted.",
        "HOST_AFTER utc=y",
        "HARNESS_END boot=1 qemu_rc=0 exited_by_itself=True",
    ]
    return "\n".join(lines) + "\n"


def test_a_complete_stress_log_clears():
    v = evaluate.classify(_stress_log())
    assert (v.cls, v.passed, v.missing, v.leak_check) == ("completed", True, [], "passed")
    assert v.cleared is True


def test_a_stress_log_with_no_overlap_evidence_fails():
    v = evaluate.classify(_stress_log(overlap=False))
    assert (v.passed, v.cleared, v.cls) == (False, False, "completed with failure")
    assert "no overlap evidence" in v.failures


def test_a_set_without_background_work_needs_no_overlap():
    log = _stress_log(overlap=False).replace("set=s", "set=a")
    assert "no overlap evidence" not in evaluate.classify(log).failures


def test_a_log_with_only_the_end_markers_fails():
    log = "AT_END_MARK\nHARNESS_END boot=1 qemu_rc=0 exited_by_itself=True\n"
    v = evaluate.classify(log)
    assert v.passed is False
    assert "the guest script never started" in v.failures


def test_a_module_set_that_printed_no_return_codes_fails():
    log = (
        "AT START kernel=4.4.302 arch=x86_64 set=c\nAT_END_MARK\n"
        "HARNESS_END boot=1 qemu_rc=0 exited_by_itself=True\n"
    )
    assert "no return codes" in evaluate.classify(log).failures


def test_a_config_without_kmemleak_marks_leak_checking_not_available():
    config = "".join(line for line in _CONFIG.splitlines(True) if "KMEMLEAK" not in line)
    v = evaluate.classify(_stress_log(config=config, kmemleak=None).replace(" DEBUG_KMEMLEAK", ""))
    assert v.leak_check == "not available"
    assert v.leak_check != "passed"
    assert v.cleared is True


def test_the_guest_s_unavailable_line_does_not_excuse_a_configured_kmemleak():
    v = evaluate.classify(
        _stress_log(kmemleak=None).replace("AT END\n", "AT KMEMLEAK unavailable\nAT END\n")
    )
    assert v.leak_check == "not shown"
    assert "no leak report: kmemleak is configured but the guest found it unavailable" in v.missing
    assert v.cleared is False


def test_a_configured_kmemleak_that_never_reported_is_missing_evidence():
    v = evaluate.classify(_stress_log(kmemleak=None))
    assert v.leak_check == "not shown"
    assert "no leak report: kmemleak is configured and reported nothing" in v.missing
    assert v.cleared is False


def test_a_log_without_any_config_says_the_detector_is_unknown():
    log = "".join(
        line for line in _stress_log(kmemleak=None).splitlines(True) if "CONFIG_" not in line
    )
    assert "no leak report: no kernel config tells whether kmemleak is present" in (
        evaluate.classify(log).missing
    )


def test_a_kernel_without_kmemleak_is_never_reported_as_a_missing_leak_report():
    config = "".join(line for line in _CONFIG.splitlines(True) if "KMEMLEAK" not in line)
    v = evaluate.classify(_stress_log(config=config, kmemleak=None).replace(" DEBUG_KMEMLEAK", ""))
    assert v.leak_check == "not available"
    assert not [m for m in v.missing if "leak" in m]


def test_a_required_debug_check_that_is_off_blocks_clearance():
    log = _stress_log().replace("CONFIG_DEBUG_SLAB=y", "CONFIG_DEBUG_SLAB=n")
    v = evaluate.classify(log)
    assert "debug checks not shown active" in v.missing
    assert v.debug_off == ["DEBUG_SLAB"]


def test_the_guest_s_own_config_counts_as_the_debug_check_source():
    config = "".join(
        line.replace("HARNESS_CONFIG source=kg44-64-config", "AT CONFIG")
        for line in _CONFIG.splitlines(True)
    )
    assert evaluate.classify(_stress_log(config=config)).cleared is True


def test_a_module_left_behind_fails_the_post_unload_check():
    log = _stress_log().replace("refcnt_nonzero=0", "refcnt_nonzero=2")
    v = evaluate.classify(log)
    assert v.passed is False
    assert "post-unload: refcnt_nonzero=2" in v.failures


def test_a_stress_log_without_the_layout_line_is_missing_evidence():
    log = "".join(line for line in _stress_log().splitlines(True) if "instrumented" not in line)
    assert "no layout self-check line" in evaluate.classify(log).missing


def test_a_stop_with_no_heartbeat_but_a_moving_cpu_is_not_kernel_hung():
    log = (
        "AT START kernel=4.4.302 arch=x86_64 set=a\n"
        "HARNESS_STOP heartbeats_after_stop=0 rip_moving=yes task_dump=sysrq\n"
        "HARNESS_END boot=1 qemu_rc=-15 exited_by_itself=False\n"
    )
    assert evaluate.classify(log).cls == "running without heartbeat"


def test_a_failed_capture_is_a_harness_fault_with_a_limited_investigation():
    log = (
        "AT START kernel=4.4.302 arch=x86_64 set=a\nHARNESS_CAPTURE_ERROR OSError()\n"
        "HARNESS_STOP heartbeats_after_stop=unknown rip_moving=unknown task_dump=limited\n"
        "HARNESS_END boot=1 qemu_rc=-15 exited_by_itself=False\n"
    )
    v = evaluate.classify(log)
    assert (v.cls, v.task_dump) == ("harness fault", "limited")


_LIMITED_STOP = (
    "AT START kernel=2.6.16.62 arch=x86_64 set=a\n"
    "HARNESS_STOP heartbeats_after_stop=0 rip_moving=no task_dump=limited\n"
    "HARNESS_END boot=1 qemu_rc=-15 exited_by_itself=False\n"
)


def test_a_stop_without_a_task_dump_is_missing_evidence():
    v = evaluate.classify(_LIMITED_STOP)
    assert v.task_dump == "limited"
    assert "stop without a task dump" in v.missing


def test_a_limited_stop_blocks_the_guest():
    status = evaluate.guest_rollup(
        [evaluate.classify(_stress_log()), evaluate.classify(_LIMITED_STOP)]
    )
    assert status.cleared is False
    assert status.blocked_by[0] == "a stop whose tasks could not be listed (limited)"


def test_a_clean_run_on_a_guest_without_sysrq_needs_no_task_dump():
    v = evaluate.classify(
        _stress_log().replace(
            "CONFIG_DEBUG_KERNEL=y",
            "CONFIG_DEBUG_KERNEL=y\nHARNESS_CONFIG source=kg44-64-config CONFIG_MAGIC_SYSRQ=n",
        )
    )
    assert v.task_dump is None
    assert evaluate.guest_rollup([v, v]) == evaluate.GuestClearance(cleared=True, blocked_by=[])


def test_no_boots_clear_no_guest():
    assert evaluate.guest_rollup([]).cleared is False


def test_a_synthetic_stop_is_kernel_hung():
    log = (
        "AK_HB 1 step=boot\nAT START kernel=4.4.302 arch=x86_64 set=s\nAT round 1\n"
        "AK_HB 2 step=round 1\n"
        "HARNESS_STOP heartbeats_after_stop=0 rip_moving=no task_dump=limited\n"
        "HOST_AFTER utc=y\nHARNESS_END boot=1 qemu_rc=-15 exited_by_itself=False\n"
    )
    v = evaluate.classify(log)
    assert (v.cls, v.stop, v.passed, v.cleared) == ("kernel hung", True, False, False)


def test_a_stop_that_keeps_beating_is_alive_but_silent():
    log = (
        "AT START kernel=4.4.302 arch=x86_64 set=a\n"
        "HARNESS_STOP heartbeats_after_stop=2 rip_moving=yes task_dump=sysrq\n"
        "HARNESS_END boot=1 qemu_rc=-15 exited_by_itself=False\n"
    )
    assert evaluate.classify(log).cls == "alive-but-silent"


def test_an_oops_without_the_end_marker_is_crashed():
    log = (
        "AT START kernel=4.4.302 arch=x86_64 set=d\nOops: 0000 [#1] SMP\n"
        "HARNESS_END boot=1 qemu_rc=0 exited_by_itself=True\n"
    )
    assert evaluate.classify(log).cls == "crashed"


def test_qemu_killed_by_a_signal_is_killed_by_host():
    log = (
        "AT START kernel=4.4.302 arch=x86_64 set=a\n"
        "HARNESS_END boot=1 qemu_rc=-9 exited_by_itself=True\n"
    )
    v = evaluate.classify(log)
    assert (v.cls, v.stop) == ("killed by host", False)


def test_a_log_the_harness_never_closed_is_a_harness_fault():
    assert evaluate.classify("AT START kernel=4.4.302 arch=x86_64 set=a\n").cls == "harness fault"


# ---- task dump ----------------------------------------------------------------


def test_sysrq_is_the_task_dump_where_the_config_has_it():
    plan = evaluate.task_dump_plan("CONFIG_MAGIC_SYSRQ=y\n", "4.4.302", "x86_64")
    assert (plan.method, plan.blocks_clearance) == ("sysrq", False)


def test_without_sysrq_or_an_offset_table_the_investigation_is_limited():
    plan = evaluate.task_dump_plan("# CONFIG_MAGIC_SYSRQ is not set\n", "2.6.16.62", "x86_64")
    assert (plan.method, plan.blocks_clearance) == ("limited", True)


def test_no_guest_version_has_an_offset_table_yet():
    assert evaluate.TASK_LAYOUTS == {}


def test_an_offset_table_makes_the_memory_image_the_task_dump(monkeypatch):
    monkeypatch.setitem(evaluate.TASK_LAYOUTS, ("2.6.16.62", "x86_64"), _LAYOUT)
    plan = evaluate.task_dump_plan("# CONFIG_MAGIC_SYSRQ is not set\n", "2.6.16.62", "x86_64")
    assert (plan.method, plan.blocks_clearance) == ("memory image", False)


def test_system_map_gives_a_symbol_address():
    text = "ffffffff80100000 T _text\nffffffff80300040 D init_task\n"
    assert evaluate.symbol_address(text, "init_task") == 0xFFFFFFFF80300040
    with pytest.raises(KeyError, match="nope"):
        evaluate.symbol_address(text, "nope")


_LAYOUT = evaluate.TaskLayout(
    word=64,
    kernel_base=0xFFFFFFFF80000000,
    page_offset=0xFFFF810000000000,
    state=0x0,
    tasks=0x40,
    pid=0x60,
    comm=0x80,
)


def _image_with_tasks(tasks: "list[tuple[int, int, bytes, int]]", init_phys: int) -> bytes:
    """A memory image holding a circular task list: (phys address, pid, comm, state)."""
    image = bytearray(0x10000)
    lay = _LAYOUT
    addrs = [init_phys + lay.kernel_base] + [p + lay.page_offset for p, *_ in tasks[1:]]
    for k, (phys, pid, comm, state) in enumerate(tasks):
        nxt = addrs[(k + 1) % len(addrs)] + lay.tasks
        struct.pack_into("<q", image, phys + lay.state, state)
        struct.pack_into("<Q", image, phys + lay.tasks, nxt)
        struct.pack_into("<i", image, phys + lay.pid, pid)
        image[phys + lay.comm : phys + lay.comm + 16] = comm.ljust(16, b"\0")
    return bytes(image)


def test_the_decoder_walks_init_task_tasks_from_a_memory_image():
    image = _image_with_tasks(
        [(0x1000, 0, b"swapper", 0), (0x2000, 1, b"init", 1), (0x3000, 42, b"insmod", 2)], 0x1000
    )
    tasks = evaluate.decode_tasks(image, init_task=0xFFFFFFFF80001000, layout=_LAYOUT)
    assert [(t.pid, t.comm, t.state) for t in tasks] == [
        (0, "swapper", 0),
        (1, "init", 1),
        (42, "insmod", 2),
    ]


def test_a_stop_s_tasks_come_from_the_image_and_system_map():
    image = _image_with_tasks([(0x1000, 0, b"swapper", 0), (0x2000, 7, b"sh", 1)], 0x1000)
    system_map = "ffffffff80000000 T _text\nffffffff80001000 D init_task\n"
    assert evaluate.tasks_from_dump(image, system_map, _LAYOUT) == "0 0 swapper\n7 1 sh\n"


def test_the_decoder_stops_at_a_pointer_outside_the_image():
    image = bytearray(
        _image_with_tasks([(0x1000, 0, b"swapper", 0), (0x2000, 1, b"init", 1)], 0x1000)
    )
    struct.pack_into("<Q", image, 0x2000 + _LAYOUT.tasks, _LAYOUT.page_offset + 0x900000)
    with pytest.raises(evaluate.TaskWalkError, match="outside the 0x10000-byte image"):
        evaluate.decode_tasks(bytes(image), init_task=0xFFFFFFFF80001000, layout=_LAYOUT)


# ---- runset -------------------------------------------------------------------


def test_runset_reads_available_memory():
    meminfo = "MemTotal: 8000000 kB\nMemAvailable:    1536000 kB\n"
    assert runset.mem_available_mb(meminfo) == 1500


def test_runset_sees_a_live_emulator():
    assert runset.qemu_alive(["/usr/bin/bash", "/sdk/bin/qemu-system-i386 -m 256"]) is True
    assert runset.qemu_alive(["grep qemu-system", "vim notes"]) is False


# ---- stop-path memory dump --------------------------------------------------

_SIZE = 0x10000


class _FakeMonitor:
    """Answers like the monitor; ``pmemsave`` writes *written* bytes of *image* to its path."""

    def __init__(self, image: bytes, written: "int | None" = None) -> None:
        self.image = image
        self.written = len(image) if written is None else written
        self.saved: "list[str]" = []

    def cmd(self, command: str, wait: float = 0.3) -> str:
        return f"### {command}\n"

    def cmd_until_prompt(self, command: str, ceiling_s: float) -> str:
        self.saved.append(command)
        path = command.split('"')[1]
        Path(path).write_bytes(self.image[: self.written])
        return f"### {command}\n(qemu) "


@pytest.fixture
def sysrq_less_guest(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """kg2616-64 with a small memory and a config without sysrq; answers its stop directory."""
    config = tmp_path / "kg2616-64-config"
    config.write_text("# CONFIG_MAGIC_SYSRQ is not set\n")
    monkeypatch.setattr(attrib, "guest_config", lambda gid: config.read_text())
    monkeypatch.setattr(attrib, "dump_size", lambda gid: _SIZE)
    sd = tmp_path / "boot-01-stop"
    sd.mkdir()
    return sd


def _with_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(evaluate.TASK_LAYOUTS, ("2.6.16.62", "x86_64"), _LAYOUT)


_TASKS_IMAGE = _image_with_tasks([(0x1000, 0, b"swapper", 0), (0x2000, 7, b"sh", 1)], 0x1000)
_MAP = "ffffffff80001000 D init_task\n"


def _roomy(path: Path) -> int:
    return 1 << 40


def test_a_decoded_dump_lists_the_tasks_and_removes_the_image(monkeypatch, sysrq_less_guest):
    _with_layout(monkeypatch)
    dump = attrib.take_task_dump(
        "kg2616-64",
        _FakeMonitor(_TASKS_IMAGE),
        sysrq_less_guest,
        keep_image=False,
        free_bytes=_roomy,
        read_system_map=lambda gid: _MAP,
    )
    assert (dump.method, dump.reason) == ("memory image", "")
    assert (sysrq_less_guest / "tasks.txt").read_text() == "0 0 swapper\n7 1 sh\n"
    assert not (sysrq_less_guest / "mem.bin").exists()


@pytest.mark.parametrize(
    "error",
    [
        tarfile.ReadError("bad tar"),
        lzma.LZMAError("bad xz"),
        MemoryError(),
        OSError("io"),
    ],
)
def test_a_failed_decode_is_limited_and_never_leaves_the_image(
    monkeypatch, sysrq_less_guest, error
):
    _with_layout(monkeypatch)

    def broken(gid: str) -> str:
        raise error

    dump = attrib.take_task_dump(
        "kg2616-64",
        _FakeMonitor(_TASKS_IMAGE),
        sysrq_less_guest,
        keep_image=False,
        free_bytes=_roomy,
        read_system_map=broken,
    )
    assert dump.method == "limited"
    assert dump.reason.startswith("task walk failed: ")
    assert "limited: task walk failed" in (sysrq_less_guest / "tasks.txt").read_text()
    assert not (sysrq_less_guest / "mem.bin").exists()


def test_without_room_for_the_image_no_dump_is_taken(sysrq_less_guest):
    mon = _FakeMonitor(_TASKS_IMAGE)
    dump = attrib.take_task_dump(
        "kg2616-64", mon, sysrq_less_guest, keep_image=True, free_bytes=lambda p: _SIZE
    )
    assert (dump.method, dump.reason) == ("limited", "no disk space for the memory image")
    assert mon.saved == []


def test_a_complete_image_without_a_layout_is_kept_as_evidence(sysrq_less_guest):
    dump = attrib.take_task_dump(
        "kg2616-64",
        _FakeMonitor(_TASKS_IMAGE),
        sysrq_less_guest,
        keep_image=True,
        free_bytes=_roomy,
    )
    assert dump.method == "limited"
    assert dump.reason == "no task layout for 2.6.16.62 x86_64"
    assert (sysrq_less_guest / "mem.bin").stat().st_size == _SIZE


def test_an_incomplete_image_is_removed_even_when_kept(sysrq_less_guest):
    dump = attrib.take_task_dump(
        "kg2616-64",
        _FakeMonitor(_TASKS_IMAGE, written=100),
        sysrq_less_guest,
        keep_image=True,
        free_bytes=_roomy,
    )
    assert dump.reason == "the memory image is incomplete"
    assert not (sysrq_less_guest / "mem.bin").exists()


def test_the_dump_path_is_absolute(monkeypatch, sysrq_less_guest):
    monkeypatch.chdir(sysrq_less_guest.parent)
    mon = _FakeMonitor(_TASKS_IMAGE)
    attrib.take_task_dump(
        "kg2616-64", mon, Path(sysrq_less_guest.name), keep_image=True, free_bytes=_roomy
    )
    assert Path(mon.saved[0].split('"')[1]).is_absolute()


@pytest.mark.parametrize("name", ['a"b', "a\nb", "a\\b"])
def test_a_path_with_a_quote_newline_or_backslash_is_refused(tmp_path, name):
    with pytest.raises(ValueError, match="quote, a newline or a backslash"):
        attrib.check_evidence_path(tmp_path / name)


def test_a_relative_attribution_directory_is_made_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OTTO_KMODCOV_ATTRIBUTION_DIR", "evidence")
    assert attrib.runs_dir() == tmp_path.resolve() / "evidence"


def _failing_xz(*args: object, **kwargs: object) -> None:
    raise subprocess.CalledProcessError(1, "xz")


def test_a_failed_xz_keeps_a_complete_image(tmp_path):
    mem = tmp_path / "mem.bin"
    mem.write_bytes(b"\0" * 64)
    note = attrib.compress_image(mem, 64, run=_failing_xz)
    assert note.endswith("the uncompressed image is kept")
    assert mem.exists()


def test_a_failed_xz_removes_an_incomplete_image(tmp_path):
    mem = tmp_path / "mem.bin"
    mem.write_bytes(b"\0" * 10)
    note = attrib.compress_image(mem, 64, run=_failing_xz)
    assert note.endswith("the incomplete image was removed")
    assert not mem.exists()


def test_a_successful_xz_is_compressed(tmp_path):
    calls: "list[list[str]]" = []
    note = attrib.compress_image(
        tmp_path / "mem.bin", 64, run=lambda argv, **kw: calls.append(argv)
    )
    assert note == "compressed"
    assert calls == [["xz", "-1", "-T1", str(tmp_path / "mem.bin")]]


def test_the_pmemsave_wait_scales_with_the_image():
    assert attrib.pmemsave_ceiling_s("kg2616-64") == attrib.PMEMSAVE_BASE_S + (256 << 20) / (
        4 << 20
    )


@pytest.mark.parametrize(
    "error", [struct.error("unpack"), IndexError("index"), ValueError("value")]
)
def test_a_corrupt_image_s_decode_error_is_a_limited_observation_and_the_kept_image_stays(
    monkeypatch, sysrq_less_guest, error
):
    _with_layout(monkeypatch)

    def corrupt(*args: object) -> str:
        raise error

    monkeypatch.setattr(evaluate, "tasks_from_dump", corrupt)
    dump = attrib.take_task_dump(
        "kg2616-64",
        _FakeMonitor(_TASKS_IMAGE),
        sysrq_less_guest,
        keep_image=True,
        free_bytes=_roomy,
        read_system_map=lambda gid: _MAP,
    )
    assert dump.method == "limited"
    assert dump.reason == f"task walk failed: {error!r}"
    assert (sysrq_less_guest / "mem.bin").stat().st_size == _SIZE


def test_a_failed_pmemsave_carries_qemu_s_error_into_the_reason(sysrq_less_guest):
    class _Refusing(_FakeMonitor):
        def cmd_until_prompt(self, command: str, ceiling_s: float) -> str:
            return (
                f"### {command}\n{command}\r\n\x1b[K"
                "Could not open '/x/mem.bin': No space left on device\r\n(qemu) "
            )

    dump = attrib.take_task_dump(
        "kg2616-64", _Refusing(_TASKS_IMAGE), sysrq_less_guest, keep_image=True, free_bytes=_roomy
    )
    assert dump.reason == (
        "the memory image is incomplete: "
        "QEMU said: Could not open '/x/mem.bin': No space left on device"
    )


# ---- monitor ----------------------------------------------------------------


@pytest.fixture
def monitor_pair() -> "Iterator[tuple[attrib.Monitor, socket.socket]]":
    """A monitor whose socket's other end plays QEMU."""
    ours, qemu = socket.socketpair()
    mon = attrib.Monitor.__new__(attrib.Monitor)
    mon.sock = ours
    yield mon, qemu
    ours.close()
    qemu.close()


def _answer(qemu: socket.socket, reply: bytes) -> threading.Thread:
    def run() -> None:
        qemu.recv(65536)  # the command
        qemu.sendall(reply)

    t = threading.Thread(target=run)
    t.start()
    return t


def test_a_synchronous_command_returns_what_precedes_its_prompt(monitor_pair):
    mon, qemu = monitor_pair
    t = _answer(qemu, b'pmemsave 0 0x10 "/m"\r\n(qemu) ')
    out = mon.cmd_until_prompt('pmemsave 0 0x10 "/m"', 5)
    t.join()
    assert out == '### pmemsave 0 0x10 "/m"\npmemsave 0 0x10 "/m"\r\n(qemu) '


def test_a_stale_prompt_is_drained_before_the_command_is_sent(monitor_pair):
    mon, qemu = monitor_pair
    qemu.sendall(b"late output\r\n(qemu) ")
    time.sleep(0.1)
    t = _answer(qemu, b"done\r\n(qemu) ")
    out = mon.cmd_until_prompt("pmemsave", 5)
    t.join()
    assert out == "### pmemsave\ndone\r\n(qemu) "


def test_a_command_without_a_prompt_times_out(monitor_pair):
    mon, _ = monitor_pair
    with pytest.raises(TimeoutError):
        mon.cmd_until_prompt("pmemsave", 0.2)


# ---- runs ---------------------------------------------------------------------


def test_a_harness_fault_before_the_decode_is_not_a_task_walk_failure(
    monkeypatch, sysrq_less_guest
):
    _with_layout(monkeypatch)

    def refused(gid: str, path: Path) -> str:
        raise ValueError("a harness bug")

    monkeypatch.setattr(attrib, "pmemsave_command", refused)
    with pytest.raises(ValueError, match="a harness bug"):
        attrib.take_task_dump(
            "kg2616-64",
            _FakeMonitor(_TASKS_IMAGE),
            sysrq_less_guest,
            keep_image=True,
            free_bytes=_roomy,
            read_system_map=lambda gid: _MAP,
        )


def test_a_qemu_error_quoting_the_command_survives_in_the_reply():
    command = 'pmemsave 0 0x10 "/m"'
    answer = f"### {command}\n{command}\r\nError: {command} failed: denied\r\n(qemu) "
    assert attrib.monitor_reply(answer, command) == f"Error: {command} failed: denied"


def test_the_harness_digest_walks_files_only(monkeypatch, tmp_path):
    hello = tmp_path / "hello"
    (hello / "sub").mkdir(parents=True)
    (hello / "hello.c").write_text("int x;\n")
    (hello / "sub" / "extra.h").write_text("int y;\n")
    monkeypatch.setattr(attrib, "HELLO_SRC", hello)
    first = attrib.harness_digest()
    (hello / "sub" / "extra.h").write_text("int z;\n")
    assert attrib.harness_digest() != first


# ---- what a clearance cannot do without ----------------------------------------


def test_a_failed_kmemleak_read_is_a_failed_check_not_an_empty_report():
    log = _stress_log(kmemleak=None).replace("AT END\n", "AT KMEMLEAK read_failed\nAT END\n")
    v = evaluate.classify(log)
    assert v.leak_check == "failed"
    assert "kmemleak: its report could not be read" in v.failures
    assert v.cleared is False


def test_the_guest_script_reports_a_failed_kmemleak_read():
    script = _script("a")
    for read in ("kml1", "kml2"):
        assert f"if echo scan > /dbg/kmemleak && cat /dbg/kmemleak > /tmp/{read}; then" in script
    assert script.count('p "KMEMLEAK read_failed"') == 2


@pytest.mark.parametrize("which", [1, 2])
def test_a_failed_kmemleak_scan_reports_read_failed_when_run(tmp_path, which):
    """Run the closing block under sh with a kmemleak file that refuses scan *which*."""
    script = _script("a")
    block = script[script.index("if [ -e /dbg/kmemleak ]") : script.index("p END")]
    dbg = tmp_path / "dbg"
    dbg.mkdir()
    leak = dbg / "kmemleak"
    leak.write_text("")
    block = block.replace("/tmp/", f"{tmp_path}/").replace("/dbg", str(dbg))
    if which == 1:  # the first scan fails, the second would succeed
        leak.chmod(0)
        block = block.replace("sleep 6", f"chmod 644 {leak}")
    else:
        block = block.replace("sleep 6", f"chmod 000 {leak}")
    out = tmp_path / "out"
    prog = f'p() {{ echo "AT $1" >> {out}; }}\n' + block.replace("/dev/ttyS0", str(out))
    subprocess.run(["sh", "-c", prog], check=False, capture_output=True)
    leak.chmod(0o644)
    lines = out.read_text().splitlines()
    assert "AT KMEMLEAK read_failed" in lines
    assert not any(line.startswith("AT KMEMLEAK bytes=") for line in lines)


def _rc_log(st: str, names: "list[str]") -> str:
    rcs = "".join(f"AT RC {n}=0\n" for n in names)
    return (
        f"AT START kernel=4.4.302 arch=x86_64 set={st}\n{rcs}"
        "AT POSTUNLOAD sysmodule=0 procmodules=0 refcnt_nonzero=0\nAT_END_MARK\n"
        "HARNESS_END boot=1 qemu_rc=0 exited_by_itself=True\n"
    )


@pytest.mark.parametrize("st", ["b", "c", "d"])
def test_every_module_step_of_a_set_must_report_its_own_return_code(st):
    names = list(evaluate.REQUIRED_RCS[st])
    assert not [f for f in evaluate.classify(_rc_log(st, names)).failures if "return code" in f]
    v = evaluate.classify(_rc_log(st, names[:1]))
    assert v.passed is False
    assert [f for f in v.failures if "return code" in f] == [
        f"no return code for {n}" for n in names[1:]
    ]


def test_the_guest_script_prints_every_required_return_code():
    for st, names in evaluate.REQUIRED_RCS.items():
        script = _script(st)
        assert all(f"rc {n} $?" in script for n in names), st


def test_a_post_unload_line_without_the_use_count_is_missing_evidence():
    log = _stress_log().replace(" refcnt_nonzero=0", "")
    v = evaluate.classify(log)
    assert "post-unload line without the use-count evidence" in v.missing
    assert v.cleared is False


def test_a_stress_log_without_a_post_unload_line_is_not_excused_by_its_stress_line():
    log = _stress_log().replace("AT POSTUNLOAD sysmodule=0 procmodules=0 refcnt_nonzero=0\n", "")
    v = evaluate.classify(log)
    assert "no post-unload line" in v.missing
    assert v.cleared is False


def test_stress_must_report_the_requested_round_count():
    short = _stress_log().replace(
        "AT STRESS rounds=3 requested=3", "AT STRESS rounds=2 requested=3"
    )
    assert "stress: 2 of 3 requested rounds" in evaluate.classify(short).failures
    unshown = _stress_log().replace(" requested=3", "")
    assert "stress: requested round count not shown" in evaluate.classify(unshown).missing


def test_a_stress_boot_without_its_round_count_fails_its_own_verdict():
    log = _stress_log().replace("AT STRESS rounds=3 requested=3", "AT STRESS requested=3")
    v = evaluate.classify(log)
    assert "stress: no round count" in v.failures
    assert v.passed is False


def test_the_stress_scripts_print_the_requested_rounds():
    for st in ("s", "k"):
        assert 'p "STRESS rounds=$i requested=$R ' in _script(st, 7)


@pytest.mark.parametrize(
    "line",
    [
        "WARNING: CPU: 1 PID: 77 at kernel/module.c:1234 foo+0x1/0x2",
        "WARNING: possible circular locking dependency detected",
        "BUG: KASAN: use-after-free in bar",
        "rcu: INFO: rcu_sched detected stalls on CPUs/tasks:",
        "kmemleak: Kernel memory leak detector disabled",
        "sleeping function called from invalid context at mm/slab.h:1",
    ],
)
def test_the_modern_report_forms_fail_a_boot(line):
    v = evaluate.classify(_stress_log().replace("AT END\n", f"{line}\nAT END\n"))
    assert any(f.startswith("report: ") for f in v.failures), v.failures
    assert v.cleared is False


def test_odebug_is_not_read_as_a_bug():
    log = _stress_log().replace("AT END\n", "ODEBUG: 0 of 0 active objects replaced\nAT END\n")
    v = evaluate.classify(log)
    assert v.failures == []
    assert v.cleared is True


# ---- runs: compression between boots ----------------------------------------


@pytest.fixture
def run_of_boots(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> "list[str]":
    """``main`` with boots that stop and leave a memory image; answers the order of events."""
    monkeypatch.setenv("OTTO_KMODCOV_ATTRIBUTION_DIR", str(tmp_path))
    events: "list[str]" = []

    def fake_initrd(gid: str, st: str, rounds: int, mods: Path, dest: Path) -> None:
        dest.write_bytes(b"")

    def fake_boot(gid, st, n, d, tmo, *, mem_dump, run=""):
        events.append(f"boot {n}")
        stop = d / f"boot-{n:02d}-stop"
        stop.mkdir()
        (stop / "mem.bin").write_bytes(b"\0" * 64)
        return evaluate.Verdict(cls="kernel hung", stop=True, passed=False, cleared=False, set=st)

    def fake_compress(mem: Path, expected: int, **kwargs: object) -> str:
        events.append(f"compress {mem.parent.name}")
        return "compressed"

    monkeypatch.setattr(attrib, "make_initrd", fake_initrd)
    monkeypatch.setattr(attrib, "boot", fake_boot)
    monkeypatch.setattr(attrib, "compress_image", fake_compress)
    monkeypatch.setattr(
        attrib, "guest_status", lambda gid: evaluate.GuestClearance(cleared=False, blocked_by=[])
    )
    return events


@pytest.mark.usefixtures("published_all")
def test_a_stop_s_image_is_compressed_before_the_next_boot_starts(run_of_boots):
    assert attrib.main(["kg44-64", "a", "1", "2"]) == 0
    assert run_of_boots == ["boot 1", "compress boot-01-stop", "boot 2", "compress boot-02-stop"]


@pytest.mark.usefixtures("published_all")
def test_a_compression_whose_record_cannot_be_written_fails_the_run(
    monkeypatch, run_of_boots, tmp_path, capsys
):
    real_write = Path.write_text

    def failing_write(self: Path, *args: object, **kwargs: object) -> int:
        if self.name == "compress.txt":
            raise OSError("disk full")
        return real_write(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", failing_write)
    assert attrib.main(["kg44-64", "a", "1", "1"]) == 1
    out = capsys.readouterr().out
    assert "HARNESS_COMPRESS_FAILED" in out
    assert "disk full" in out
    summary = (tmp_path / "runs" / "kg44-64" / "a" / "summary.txt").read_text()
    assert "compression not recorded 1" in summary


# ---- runs: the guest's roll-up ----------------------------------------------


def _clean_log(st: str) -> str:
    return (
        f"AT START kernel=4.4.302 arch=x86_64 set={st}\nAT_END_MARK\n"
        "HARNESS_END boot=1 qemu_rc=0 exited_by_itself=True\n"
    )


def _killed_log(st: str) -> str:
    return (
        f"AT START kernel=4.4.302 arch=x86_64 set={st}\n"
        "HARNESS_END boot=1 qemu_rc=-9 exited_by_itself=True\n"
    )


def _mods(tmp_path: Path) -> Path:
    mods = tmp_path / "mods" / "kg44-64"
    mods.mkdir(parents=True, exist_ok=True)
    for name in {m for ms in attrib.MODULES.values() for m in ms}:
        (mods / name).write_bytes(name.encode())
    return mods


def _rid(tmp_path: Path, st: str, rounds: int = 150) -> str:
    return attrib.run_id(st, rounds, _mods(tmp_path))


def _kept_boot(
    sets: Path,
    st: str,
    run: "str | None",
    *,
    marker: "str | None" = None,
    n: int = 1,
    boots: "int | None" = 1,
    cls: "str | None" = "completed",
    rounds: int = 150,
) -> None:
    d = sets / st
    d.mkdir(parents=True, exist_ok=True)
    log = _killed_log(st) if cls == "killed by host" else _clean_log(st)
    (d / f"boot-{n:02d}.log").write_text(log)
    record = {"set": st, "run": run, **({"cls": cls} if cls is not None else {})}
    (d / f"boot-{n:02d}.json").write_text(json.dumps(record))
    if marker is not None:
        rounds = rounds if st in evaluate.STRESS_SETS else None
        (d / "run.txt").write_text(attrib.RunMarker(marker, boots, rounds).text())


@pytest.fixture
def clearing_classifier(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every log classifies as a cleared boot of the set it names, stress at 150 rounds."""

    def classify(text: str, expected_set: "str | None" = None) -> evaluate.Verdict:
        st = re.search(r"set=(\S+)", text).group(1)
        return evaluate.Verdict(
            cls="completed",
            stop=False,
            passed=True,
            cleared=True,
            set=st,
            stress_rounds=150 if st in evaluate.STRESS_SETS else 0,
        )

    monkeypatch.setattr(evaluate, "classify", classify)


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("OTTO_KMODCOV_ATTRIBUTION_DIR", str(tmp_path))
    return tmp_path / "runs" / "kg44-64"


@pytest.mark.usefixtures("published_all", "clearing_classifier")
def test_a_guest_with_every_set_current_complete_and_clear_is_cleared(runs, tmp_path):
    for st in attrib.sets_for("kg44-64"):
        _kept_boot(runs, st, _rid(tmp_path, st), marker=_rid(tmp_path, st))
    status = attrib.guest_status("kg44-64")
    assert (status.cleared, status.blocked_by) == (True, [])


@pytest.mark.usefixtures("published_all", "clearing_classifier")
def test_a_set_run_by_another_harness_blocks_the_guest_and_is_named(runs, tmp_path):
    for st in attrib.sets_for("kg44-64"):
        current = _rid(tmp_path, st)
        if st == "d":
            _kept_boot(runs, st, "0123456789ab", marker="0123456789ab")
        else:
            _kept_boot(runs, st, current, marker=current)
    status = attrib.guest_status("kg44-64")
    assert status.cleared is False
    assert status.blocked_by == [
        "set d: its run 0123456789ab is from another harness, not " + attrib.harness_digest()
    ]


@pytest.mark.usefixtures("published_all", "clearing_classifier")
def test_a_set_without_a_run_blocks_the_guest(runs, tmp_path):
    for st in attrib.sets_for("kg44-64"):
        if st == "c":
            _kept_boot(runs, st, None)  # a boot log, but no run.txt
        else:
            _kept_boot(runs, st, _rid(tmp_path, st), marker=_rid(tmp_path, st))
    status = attrib.guest_status("kg44-64")
    assert status.cleared is False
    assert status.blocked_by == ["set c: no current run (no run.txt)"]


@pytest.mark.usefixtures("published_all", "clearing_classifier")
def test_a_current_run_s_older_boots_are_not_counted(runs, tmp_path):
    for st in attrib.sets_for("kg44-64"):
        current = _rid(tmp_path, st, 1)
        _kept_boot(runs, st, _rid(tmp_path, st) if st == "s" else current, marker=current, rounds=1)
    status = attrib.guest_status("kg44-64")
    assert status.blocked_by == [f"set s: no boots in its current run {_rid(tmp_path, 's', 1)}"]


@pytest.mark.usefixtures("published_all", "clearing_classifier")
def test_a_run_without_a_stated_requirement_never_clears(runs, tmp_path):
    for st in attrib.sets_for("kg44-64"):
        _kept_boot(
            runs, st, _rid(tmp_path, st), marker=_rid(tmp_path, st), boots=None if st == "a" else 1
        )
    status = attrib.guest_status("kg44-64")
    assert status.cleared is False
    assert status.blocked_by == [
        f"set a: no requirement stated for run {_rid(tmp_path, 'a')} (start it with --boots N)"
    ]


@pytest.mark.usefixtures("published_all", "clearing_classifier")
def test_a_partial_range_blocks_naming_the_missing_boots(runs, tmp_path):
    for st in attrib.sets_for("kg44-64"):
        rid = _rid(tmp_path, st)
        _kept_boot(runs, st, rid, marker=rid, boots=4 if st == "b" else 1)
    for n in (2, 103):
        _kept_boot(runs, "b", _rid(tmp_path, "b"), n=n)
    status = attrib.guest_status("kg44-64")
    assert status.blocked_by == ["set b: boots missing from 1-4: 3, 4"]


@pytest.mark.usefixtures("published_all", "clearing_classifier")
def test_a_three_digit_boot_number_counts_toward_the_range(runs, tmp_path):
    for st in attrib.sets_for("kg44-64"):
        rid = _rid(tmp_path, st)
        _kept_boot(runs, st, rid, marker=rid, boots=103 if st == "b" else 1)
    for n in range(2, 103):
        _kept_boot(runs, "b", _rid(tmp_path, "b"), n=n)
    assert attrib.guest_status("kg44-64").blocked_by == ["set b: boots missing from 1-103: 103"]
    _kept_boot(runs, "b", _rid(tmp_path, "b"), n=103)
    assert attrib.guest_status("kg44-64").cleared is True


@pytest.mark.usefixtures("published_all", "clearing_classifier")
def test_a_marker_whose_modules_differ_from_the_current_build_is_not_the_current_run(
    runs, tmp_path
):
    for st in attrib.sets_for("kg44-64"):
        _kept_boot(runs, st, _rid(tmp_path, st), marker=_rid(tmp_path, st))
    old = _rid(tmp_path, "c")
    (tmp_path / "mods" / "kg44-64" / "otto_kmodcov.ko").write_bytes(b"rebuilt")
    blocked = attrib.guest_status("kg44-64").blocked_by
    assert f"set c: its run {old} is not this harness's" in blocked[0]


@pytest.mark.usefixtures("published_all", "clearing_classifier")
def test_a_boot_whose_start_line_names_another_set_blocks(runs, tmp_path):
    for st in attrib.sets_for("kg44-64"):
        _kept_boot(runs, st, _rid(tmp_path, st), marker=_rid(tmp_path, st))
    (runs / "s" / "boot-01.log").write_text(_clean_log("a"))
    assert attrib.guest_status("kg44-64").blocked_by == [
        "s/boot-01.log: its start line names set a, not s"
    ]


@pytest.mark.usefixtures("published_all")
def test_a_stress_boot_that_reports_other_rounds_blocks(runs, tmp_path, monkeypatch):
    def classify(text: str, expected_set: "str | None" = None) -> evaluate.Verdict:
        st = re.search(r"set=(\S+)", text).group(1)
        return evaluate.Verdict(
            cls="completed", stop=False, passed=True, cleared=True, set=st, stress_rounds=149
        )

    monkeypatch.setattr(evaluate, "classify", classify)
    for st in attrib.sets_for("kg44-64"):
        _kept_boot(runs, st, _rid(tmp_path, st), marker=_rid(tmp_path, st))
    status = attrib.guest_status("kg44-64")
    assert status.blocked_by == ["s/boot-01.log: reported 149 stress rounds, the run requires 150"]


def test_a_run_id_names_the_harness_the_modules_and_only_a_stress_set_s_rounds(tmp_path):
    mods = _mods(tmp_path)
    assert attrib.run_id("a", 1, mods) == attrib.run_id("a", 150, mods)
    assert attrib.run_id("s", 1, mods) != attrib.run_id("s", 150, mods)
    assert attrib.run_id("s", 1, mods).startswith(attrib.harness_digest())
    before = attrib.run_id("d", 1, mods)
    (mods / "otto_kmod_demo.ko").write_bytes(b"another build")
    assert attrib.run_id("d", 1, mods) != before
    assert attrib.run_id("a", 1, mods) == attrib.harness_digest()


def test_the_requirement_is_stated_once_per_run():
    first = attrib.next_marker(None, "r1", "s", 150, 10)
    assert first == attrib.RunMarker("r1", 10, 150)
    assert attrib.next_marker(first, "r1", "s", 150, None) == first
    with pytest.raises(ValueError, match="started with boots=10"):
        attrib.next_marker(first, "r1", "s", 150, 12)
    unstated = attrib.RunMarker("r1", None, 150)
    with pytest.raises(ValueError, match="started with boots=none"):
        attrib.next_marker(unstated, "r1", "s", 150, 5)
    for bad in (0, -3):
        with pytest.raises(ValueError, match="at least 1"):
            attrib.next_marker(None, "r1", "s", 150, bad)
    assert attrib.next_marker(first, "r2", "s", 150, None) == attrib.RunMarker("r2", None, 150)


def test_a_marker_reads_back(tmp_path):
    path = tmp_path / "run.txt"
    marker = attrib.RunMarker("abc-mdef-r9", 30, 9)
    path.write_text(marker.text())
    assert attrib.read_marker(path) == marker
    path.write_text("abc\n")  # a run started before requirements were recorded
    assert attrib.read_marker(path) == attrib.RunMarker("abc")


def test_only_a_host_killed_boot_is_kept_aside_and_any_other_record_is_refused(tmp_path):
    d = tmp_path / "a"
    _kept_boot(tmp_path, "a", "r", n=3, cls="killed by host")
    _kept_boot(tmp_path, "a", "r", n=4)
    attrib._keep_aside(d, 3)
    assert (d / "boot-03.killed1.log").exists()
    assert not (d / "boot-03.log").exists()
    with pytest.raises(ValueError, match=r"boot-04\.log already records boot 4 \(completed\)"):
        attrib._keep_aside(d, 4)
    assert (d / "boot-04.log").exists()


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("no cls", None),
        ("orphan verdict", "a verdict without its log"),
        ("orphan log", "a log without its verdict"),
        ("claims killed", "inconsistent"),
    ],
)
def test_an_incomplete_or_inconsistent_record_is_never_read_as_none_or_killed(
    tmp_path, damage, reason
):
    d = tmp_path / "a"
    _kept_boot(tmp_path, "a", "r", n=1, cls=None)
    if damage == "orphan verdict":
        (d / "boot-01.log").unlink()
    elif damage == "orphan log":
        (d / "boot-01.json").unlink()
    elif damage == "claims killed":
        (d / "boot-01.json").write_text(json.dumps({"run": "r", "cls": "killed by host"}))
    with pytest.raises(ValueError, match=re.escape(reason or "(completed)")):
        attrib._keep_aside(d, 1)
    assert not list(d.glob("*.killed*"))


@pytest.mark.usefixtures("published_all")
def test_main_refuses_a_boot_range_over_an_earlier_record_before_anything_runs(
    runs, tmp_path, monkeypatch, capsys
):
    _kept_boot(runs, "a", attrib.run_id("a", 150, _mods(tmp_path)), n=2, cls="completed")
    monkeypatch.setattr(attrib, "boot", lambda *a, **k: pytest.fail("booted"))
    monkeypatch.setattr(attrib, "make_initrd", lambda *a, **k: pytest.fail("built"))
    with pytest.raises(SystemExit):
        attrib.main(["kg44-64", "a", "1", "3", "--boots", "3"])
    assert "already records boot 2 (completed)" in capsys.readouterr().err


def test_an_initrd_without_its_modules_names_them_before_any_asset_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(attrib, "asset", lambda name: pytest.fail(f"fetched {name}"))
    with pytest.raises(FileNotFoundError, match=r"(?s)otto_kmodcov\.ko.*build_mods\('kg44-64'\)"):
        attrib.make_initrd("kg44-64", "c", 1, tmp_path, tmp_path / "out.cpio.gz")


def test_a_run_id_over_missing_modules_gives_the_same_clear_message(tmp_path):
    mods = tmp_path / "kg44-64"
    mods.mkdir()
    with pytest.raises(FileNotFoundError, match=r"(?s)otto_kmodcov\.ko.*build_mods\('kg44-64'\)"):
        attrib.run_id("c", 1, mods)


def _boot_counting(monkeypatch: pytest.MonkeyPatch, booted: "list[int]") -> None:
    def fake_boot(gid, st, n, d, tmo, *, mem_dump, run=""):
        booted.append(n)
        attrib._keep_aside(d, n)
        (d / f"boot-{n:02d}.log").write_text(_clean_log(st))
        (d / f"boot-{n:02d}.json").write_text(json.dumps({"run": run, "cls": "completed"}))
        return evaluate.Verdict(cls="completed", stop=False, passed=True, cleared=True, set=st)

    monkeypatch.setattr(attrib, "boot", fake_boot)
    monkeypatch.setattr(attrib, "make_initrd", lambda *a, **k: a[-1].write_bytes(b""))
    monkeypatch.setattr(
        attrib, "guest_status", lambda gid: evaluate.GuestClearance(cleared=False, blocked_by=[])
    )


@pytest.mark.usefixtures("published_all")
def test_a_new_run_moves_the_old_run_s_records_aside_and_starts_at_boot_1(
    runs, tmp_path, monkeypatch
):
    _mods(tmp_path)
    old = "0123456789ab"
    for n in (1, 2):
        _kept_boot(runs, "a", old, n=n, marker=old)
    (runs / "a" / "boot-02-stop").mkdir()
    booted: "list[int]" = []
    _boot_counting(monkeypatch, booted)
    assert attrib.main(["kg44-64", "a", "1", "2", "--boots", "2"]) == 0
    assert booted == [1, 2]
    kept = runs / "a" / old
    assert sorted(p.name for p in kept.iterdir()) == [
        "boot-01.json",
        "boot-01.log",
        "boot-02-stop",
        "boot-02.json",
        "boot-02.log",
    ]
    current = attrib.read_marker(runs / "a" / "run.txt").run
    found = {
        n: json.loads(log.with_suffix(".json").read_text())["run"]
        for n, log in attrib._boot_logs(runs / "a").items()
    }
    assert found == {1: current, 2: current}


@pytest.mark.usefixtures("published_all")
def test_the_same_run_refuses_a_completed_boot_and_keeps_a_killed_one_aside(
    runs, tmp_path, monkeypatch, capsys
):
    rid = attrib.run_id("a", 150, _mods(tmp_path))
    _kept_boot(runs, "a", rid, n=1, cls="killed by host", marker=rid, boots=2)
    booted: "list[int]" = []
    _boot_counting(monkeypatch, booted)
    assert attrib.main(["kg44-64", "a", "1", "1"]) == 0
    assert booted == [1]
    assert (runs / "a" / "boot-01.killed1.log").exists()
    with pytest.raises(SystemExit):
        attrib.main(["kg44-64", "a", "1", "1"])
    assert "already records boot 1 (completed)" in capsys.readouterr().err


@pytest.mark.usefixtures("published_all")
def test_main_builds_missing_modules_first(runs, tmp_path, monkeypatch):
    built: "list[str]" = []

    def build(gid: str) -> Path:
        built.append(gid)
        return _mods(tmp_path)

    monkeypatch.setattr(attrib, "build_mods", build)
    monkeypatch.setattr(attrib, "make_initrd", lambda *a, **k: a[-1].write_bytes(b""))
    monkeypatch.setattr(
        attrib,
        "boot",
        lambda gid, st, n, d, tmo, **k: evaluate.Verdict(
            cls="completed", stop=False, passed=True, cleared=True, set=st
        ),
    )
    monkeypatch.setattr(
        attrib, "guest_status", lambda gid: evaluate.GuestClearance(cleared=False, blocked_by=[])
    )
    assert attrib.main(["kg44-64", "c", "1", "1", "--boots", "1"]) == 0
    assert built == ["kg44-64"]
    marker = attrib.read_marker(runs / "c" / "run.txt")
    assert marker == attrib.RunMarker(attrib.run_id("c", 150, _mods(tmp_path)), 1, None)


def test_a_result_line_behind_the_getty_prompt_is_still_read():
    # Seen on 3.13 and 6.17: the getty's prompt and the guest script share ttyS0.
    log = _stress_log().replace("AT START", "kg313-64 login: AT START")
    v = evaluate.classify(log)
    assert (v.set, v.cleared) == ("s", True)


def test_a_heartbeat_behind_the_getty_prompt_is_not_a_kmemleak_finding():
    beat = "kg313-64 login: AK_HB 2 step=kmemleak_scan1 0: uart:16550A port:000003F8 irq:4"
    log = _stress_log().replace("AT END\n", f"{beat}\nAT END\n")
    v = evaluate.classify(log)
    assert v.failures == []
    assert v.cleared is True


def test_repeated_getty_prompts_on_one_line_are_all_dropped():
    log = _stress_log().replace("AT START", "kg313-64 login: kg313-64 login: AT START")
    assert evaluate.classify(log).set == "s"


def test_a_kernel_line_with_a_colon_before_login_keeps_its_marker():
    log = _stress_log().replace("AT END\n", "BUG: login: x\nAT END\n")
    assert "report: BUG:" in evaluate.classify(log).failures


def test_a_kernel_warning_behind_the_getty_prompt_is_still_seen():
    log = _stress_log().replace(
        "AT END\n", "kg313-64 login: WARNING: at kernel/foo.c:12 bar+0x1/0x2\nAT END\n"
    )
    v = evaluate.classify(log)
    assert any("WARNING: at" in f for f in v.failures)
    assert v.cleared is False


# ---- a stopped guest's heartbeats, in guest time -------------------------------


def _beats(*seqs: int) -> str:
    return "".join(f"AK_HB {n} step=x 0: uart:16550A\n" for n in seqs)


def test_a_fast_guest_clock_gives_a_high_beat_rate_and_the_shortest_wait():
    # 43 beats in 7.5 host seconds, as kg515-32 showed under TCG.
    rate = attrib.beat_rate(_beats(*range(1, 44)), 7.5)
    assert rate == pytest.approx(42 / 7.5)
    assert attrib.heartbeat_wait_s(rate) == attrib.HB_WAIT_MIN_S


def test_a_slow_guest_clock_waits_for_two_beats_at_its_own_rate():
    rate = attrib.beat_rate(_beats(1, 2, 3, 4), 60.0)  # one beat per 20 host seconds
    assert attrib.heartbeat_wait_s(rate) == pytest.approx(60.0)
    assert attrib.heartbeat_wait_s(1 / 1000) == attrib.HB_WAIT_CAP_S


def test_without_a_known_rate_the_wait_is_the_stated_floor():
    assert attrib.beat_rate(_beats(1), 30.0) is None
    assert attrib.heartbeat_wait_s(None) == attrib.HB_WAIT_UNKNOWN_S


class _Clock:
    """A host clock that advances only when the watcher sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.now += s


def test_beats_arriving_after_12_s_but_within_the_wait_are_alive():
    clock = _Clock()

    def after() -> str:  # beats at host 20 s and 40 s after the stop
        return _beats(*[n for n, t in ((8, 20), (9, 40)) if clock.now >= t])

    beats = attrib.watch_heartbeats(after, last_seq=7, wait_s=60, clock=clock, sleep=clock.sleep)
    assert (beats.seen, beats.alive) == ([8, 9], True)
    assert clock.now < 60  # stops waiting once alive


def test_no_beats_after_the_stop_are_not_alive():
    clock = _Clock()
    beats = attrib.watch_heartbeats(
        lambda: "", last_seq=7, wait_s=12, clock=clock, sleep=clock.sleep
    )
    assert (beats.seen, beats.alive) == ([], False)
    assert clock.now >= 12


@pytest.mark.parametrize("seqs", [(7, 7), (8, 8), (9, 8), (8,)])
def test_a_non_increasing_or_single_beat_is_not_alive(seqs):
    clock = _Clock()
    beats = attrib.watch_heartbeats(
        lambda: _beats(*seqs), last_seq=7, wait_s=5, clock=clock, sleep=clock.sleep
    )
    assert beats.alive is False


def _stop_log(fields: str) -> str:
    return (
        "AT START kernel=4.4.302 arch=x86_64 set=a\n"
        f"HARNESS_STOP {fields}\n"
        "HARNESS_END boot=1 qemu_rc=None exited_by_itself=False\n"
    )


def test_a_stop_judged_alive_in_guest_time_is_alive_but_silent():
    log = _stop_log(
        "heartbeats_after_stop=2 rip_moving=no task_dump=sysrq beats_alive=yes "
        "beat_rate_per_s=0.05 wait_s=60"
    )
    assert evaluate.classify(log).cls == "alive-but-silent"


@pytest.mark.parametrize(
    ("rip", "cls"), [("no", "kernel hung"), ("yes", "running without heartbeat")]
)
def test_beats_that_do_not_count_as_alive_fall_to_the_hung_split(rip, cls):
    log = _stop_log(
        f"heartbeats_after_stop=2 rip_moving={rip} task_dump=sysrq beats_alive=no "
        "beat_rate_per_s=unknown wait_s=60"
    )
    assert evaluate.classify(log).cls == cls


class _QuietMonitor:
    """A monitor whose every answer is empty: no instruction pointer is seen moving."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def cmd(self, command: str, wait: float = 0.3) -> str:
        return ""

    def close(self) -> None:
        pass


@pytest.mark.parametrize("method", ["sysrq", "memory image", "limited"])
def test_the_stop_record_capture_stop_writes_reads_back_whole(monkeypatch, tmp_path, method):
    monkeypatch.setattr(attrib, "Monitor", _QuietMonitor)
    monkeypatch.setattr(attrib.time, "sleep", lambda s: None)
    seen_dump: "list[bool]" = []

    def take(gid, mon, sd, *, keep_image):
        seen_dump.append(keep_image)
        return attrib.TaskDump(method, "transcript\n")

    monkeypatch.setattr(attrib, "take_task_dump", take)
    log = tmp_path / "serial.log"
    before = _beats(*range(1, 12))  # beats 1..11 before the stop
    log.write_text(before + _beats(12, 13))  # two more after it
    line = attrib.capture_stop(
        "kg44-64", tmp_path / "stop", log, len(before), mem_dump=True, host_elapsed_s=50.0
    )
    # The mark splits before from after; the rate is 10 beats over 50 host seconds.
    assert line == (
        f"HARNESS_STOP heartbeats_after_stop=2 rip_moving=no task_dump={method} "
        "beats_alive=yes beat_rate_per_s=0.200 wait_s=15\n"
    )
    assert seen_dump == [True]
    v = evaluate.classify(
        "AT START kernel=4.4.302 arch=x86_64 set=a\n"
        + line
        + "HARNESS_END boot=1 qemu_rc=None exited_by_itself=False\n"
    )
    assert (v.task_dump, v.cls) == (method, "alive-but-silent")
    assert ("stop without a task dump" in v.missing) == (method == "limited")


def test_beats_after_the_stop_that_repeat_earlier_numbers_are_not_alive(monkeypatch, tmp_path):
    """Fails unless the last beat before the stop reaches the watcher as ``last_seq``."""
    monkeypatch.setattr(attrib, "Monitor", _QuietMonitor)
    monkeypatch.setattr(attrib.time, "sleep", lambda s: None)
    monkeypatch.setattr(attrib, "take_task_dump", lambda *a, **k: attrib.TaskDump("sysrq", ""))
    monkeypatch.setattr(attrib, "heartbeat_wait_s", lambda rate: 0.0)
    log = tmp_path / "serial.log"
    before = _beats(*range(1, 12))
    log.write_text(before + _beats(10, 11))  # numbers already seen before the stop
    line = attrib.capture_stop(
        "kg44-64", tmp_path / "stop", log, len(before), mem_dump=False, host_elapsed_s=50.0
    )
    assert "beats_alive=no" in line


def _tree(root: Path) -> "dict[str, bytes]":
    return {
        str(p.relative_to(root)): (p.read_bytes() if p.is_file() else b"<dir>")
        for p in sorted(root.rglob("*"))
    }


@pytest.mark.usefixtures("published_all")
def test_returning_to_an_archived_run_identity_is_refused_and_nothing_moves(
    runs, tmp_path, monkeypatch, capsys
):
    _mods(tmp_path)
    booted: "list[int]" = []
    _boot_counting(monkeypatch, booted)
    assert attrib.main(["kg44-64", "s", "1", "1", "--boots", "1", "--rounds", "150"]) == 0
    first = attrib.read_marker(runs / "s" / "run.txt").run
    assert attrib.main(["kg44-64", "s", "1", "1", "--boots", "1", "--rounds", "100"]) == 0
    second = attrib.read_marker(runs / "s" / "run.txt").run
    assert (runs / "s" / first / "boot-01.log").exists()
    before = _tree(runs)
    with pytest.raises(SystemExit):
        attrib.main(["kg44-64", "s", "1", "1", "--boots", "1", "--rounds", "150"])
    err = capsys.readouterr().err
    assert str(runs / "s" / first) in err
    assert "fresh attribution directory" in err
    assert _tree(runs) == before
    assert attrib.read_marker(runs / "s" / "run.txt").run == second


@pytest.mark.usefixtures("published_all")
def test_a_command_refused_by_the_boot_number_check_leaves_the_tree_byte_identical(
    runs, tmp_path, monkeypatch
):
    rid = attrib.run_id("a", 150, _mods(tmp_path))
    _kept_boot(runs, "a", rid, n=2, marker=rid, boots=3)
    _kept_boot(runs, "a", "0123456789ab", n=1)  # another run's record: would be archived
    monkeypatch.setattr(attrib, "boot", lambda *a, **k: pytest.fail("booted"))
    monkeypatch.setattr(attrib, "make_initrd", lambda *a, **k: pytest.fail("built"))
    before = _tree(runs)
    with pytest.raises(SystemExit):
        attrib.main(["kg44-64", "a", "1", "3"])
    assert _tree(runs) == before


@pytest.mark.usefixtures("published_all")
def test_kept_images_in_archived_runs_count_against_the_cap(runs, tmp_path, monkeypatch):
    for k in range(attrib.DUMP_STOPS_PER_GUEST):
        stop = runs / "s" / "0123456789ab" / f"boot-0{k + 1}-stop"
        stop.mkdir(parents=True)
        (stop / "mem.bin.xz").write_bytes(b"x")
    _mods(tmp_path)
    seen: "list[bool]" = []

    def fake_boot(gid, st, n, d, tmo, *, mem_dump, run=""):
        seen.append(mem_dump)
        return evaluate.Verdict(cls="completed", stop=False, passed=True, cleared=True, set=st)

    monkeypatch.setattr(attrib, "boot", fake_boot)
    monkeypatch.setattr(attrib, "make_initrd", lambda *a, **k: a[-1].write_bytes(b""))
    monkeypatch.setattr(
        attrib, "guest_status", lambda gid: evaluate.GuestClearance(cleared=False, blocked_by=[])
    )
    assert attrib.main(["kg44-64", "a", "1", "1", "--boots", "1"]) == 0
    assert seen == [False]


def test_a_boot_whose_start_line_names_another_set_fails_its_own_verdict():
    v = evaluate.classify(_stress_log(), expected_set="d")
    assert "the start line names set s, not the expected d" in v.failures
    assert v.passed is False
    assert evaluate.classify(_stress_log(), expected_set="s").cleared is True


@pytest.mark.usefixtures("published_all")
def test_an_archive_destination_that_is_not_a_directory_refuses_before_anything_moves(
    runs, tmp_path, monkeypatch, capsys
):
    _mods(tmp_path)
    _kept_boot(runs, "a", "0123456789ab", n=1)
    _kept_boot(runs, "a", "0123456789ab", n=2)
    (runs / "a" / "boot-02.json").write_text("{not json")
    (runs / "a" / "unknown-run").write_text("a file, not a directory")
    monkeypatch.setattr(attrib, "boot", lambda *a, **k: pytest.fail("booted"))
    before = _tree(runs)
    with pytest.raises(SystemExit):
        attrib.main(["kg44-64", "a", "1", "2", "--boots", "2"])
    assert "unknown-run exists and is not a directory" in capsys.readouterr().err
    assert _tree(runs) == before


def test_the_build_copies_every_module_and_note_of_a_base_guest(monkeypatch, tmp_path):
    """``CellBuild.objects`` maps a module to its units' notes, one path each."""
    from tests.e2e.cov import _kmodcov_cells as cells

    made = tmp_path / "made"
    made.mkdir()

    def file(name: str) -> Path:
        path = made / name
        path.write_text(name)
        return path

    built = SimpleNamespace(
        lib_ko=file("otto_kmodcov.ko"),
        demo_ko=file("otto_kmod_demo.ko"),
        demo2_ko=file("otto_kmod_demo2.ko"),
        objects={
            "otto_kmod_demo": {u: file(f"{u}.gcno") for u in ("demo_main", "demo_parse")},
            "otto_kmod_demo2": {"demo2_main": file("demo2_main.gcno")},
        },
    )
    monkeypatch.setattr(attrib, "runs_dir", lambda: tmp_path / "runs")
    monkeypatch.setattr(cells, "trees_kept_as_found", lambda *a: contextlib.nullcontext())
    monkeypatch.setattr(cells, "build_cell", lambda c, scratch: built)
    monkeypatch.setattr(
        cells, "build_module_in_column", lambda gid, d: (d / "hello.ko").write_text("hello")
    )
    out = attrib.build_mods("kg44-64")
    assert {p.name for p in out.iterdir()} == {
        "otto_kmodcov.ko",
        "otto_kmod_demo.ko",
        "otto_kmod_demo2.ko",
        "demo_main.gcno",
        "demo_parse.gcno",
        "demo2_main.gcno",
        "hello.ko",
    }
