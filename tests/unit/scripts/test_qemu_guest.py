"""The guests' one launcher (``scripts/bed/guests/qemu_guest.py``).

A stand-in emulator and a stand-in ``ip`` replace QEMU and the TAP commands, so nothing here needs
root, KVM or QEMU. The stand-in records its arguments, says its pid on stdout and waits for a
signal, or exits at once, as the test asks through its environment.
"""

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import render_chaos_guest_seed as chaos_seed
from scripts.bed.guests import qemu_guest
from scripts.bed.guests.qemu_guest import GuestError, GuestProcess, Tap
from tests._fixtures.paths import CHECKOUT_ROOT

_STAND_IN = """#!{python}
import json, os, signal, sys
with open(os.environ["STAND_IN_RECORD"], "a") as out:
    out.write(json.dumps(sys.argv[1:]) + "\\n")
for arg in sys.argv[1:]:
    if arg.startswith("file:"):
        with open(arg[5:], "a") as log:
            log.write("boot " + os.environ.get("STAND_IN_BOOT", "ok") + "\\n")
if "STAND_IN_MASK" in os.environ:
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    with open(os.environ["STAND_IN_MASK"], "w") as out:
        out.write(json.dumps(sorted(int(sig) for sig in blocked)))
if "STAND_IN_TERM_HELD" in os.environ:
    # Blocked before "started" and taken by sigwait, so one that comes early stays pending. A
    # handler written in Python would lose one that comes just before pause().
    signal.pthread_sigmask(signal.SIG_BLOCK, {{signal.SIGTERM}})
if "STAND_IN_FIFO" in os.environ:
    with open(os.environ["STAND_IN_FIFO"], "w") as fifo:
        fifo.write("started\\n")
if "STAND_IN_EXIT" in os.environ:
    sys.exit(int(os.environ["STAND_IN_EXIT"]))
print(os.getpid(), flush=True)
if "STAND_IN_TERM_HELD" in os.environ:
    signal.sigwait({{signal.SIGTERM}})
    with open(os.environ["STAND_IN_TERM_HELD"], "w") as out:
        out.write("terming\\n")
    with open(os.environ["STAND_IN_TERM_RELEASE"]) as release:
        release.readline()
    sys.exit(0)
signal.pause()
"""

_IP = """#!/bin/sh
echo "$@" >> "$IP_LOG"
if [ "$1 $2" = "${IP_HOLD_ON:-none}" ]; then echo held > "$IP_HELD"; read -r go < "$IP_RELEASE"; fi
[ "$1 $2" = "${IP_FAIL:-none}" ] && exit 1
exit 0
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A stand-in emulator and ``ip`` first on PATH; returns the paths a test reads."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    qemu = bin_dir / "qemu-system-x86_64"
    qemu.write_text(_STAND_IN.format(python=sys.executable))
    ip = bin_dir / "ip"
    ip.write_text(_IP)
    for tool in (qemu, ip):
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STAND_IN_RECORD", str(tmp_path / "record"))
    monkeypatch.setenv("IP_LOG", str(tmp_path / "ip.log"))
    monkeypatch.delenv("STAND_IN_EXIT", raising=False)
    monkeypatch.delenv("STAND_IN_FIFO", raising=False)
    for name in ("STAND_IN_MASK", "STAND_IN_TERM_HELD", "IP_FAIL", "IP_HOLD_ON"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def started(env, monkeypatch):
    """Return a function that blocks until the next stand-in has recorded and logged its start.

    The test holds the fifo's both ends, so the stand-in's write never blocks and an early start
    is not lost.
    """
    fifo = env / "started"
    os.mkfifo(fifo)
    monkeypatch.setenv("STAND_IN_FIFO", str(fifo))
    reader = open(os.open(fifo, os.O_RDWR))  # noqa: SIM115, PTH123
    yield reader.readline
    reader.close()


def make_guest(root: Path, **over) -> GuestProcess:
    kwargs = {
        "name": "g1",
        "binary": "qemu-system-x86_64",
        "machine_args": ["-m", "256", "-smp", "2,sockets=2,cores=1,threads=1", "-nographic"],
        "tap": Tap("tapg1", "203.0.113.1"),
        "accel": "tcg",
        "console_port": None,
        "console_log": root / "state" / "console.log",
        "monitor": root / "state" / "g1.mon",
        "tap_user": "vagrant",
        "elevate": (),
        "stop_grace": 5.0,
    }
    kwargs.update(over)
    return GuestProcess(**kwargs)


def recorded(root: Path) -> list[list[str]]:
    return [json.loads(line) for line in (root / "record").read_text().splitlines()]


def ip_lines(root: Path) -> list[str]:
    path = root / "ip.log"
    return path.read_text().splitlines() if path.exists() else []


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_machine_arguments_are_passed_unchanged_and_no_cpu_is_added(env, started):
    """The caller's arguments come through in order; the launcher adds no -cpu and no -M."""
    guest = make_guest(env)
    with guest:
        started()
        sent = recorded(env)[0]
    assert sent[:5] == ["-m", "256", "-smp", "2,sockets=2,cores=1,threads=1", "-nographic"]
    assert "-cpu" not in sent
    assert "-M" not in sent
    assert sent[sent.index("-accel") + 1] == f"tcg,tb-size={qemu_guest.CODE_CACHE_MB}"
    assert sent[sent.index("-monitor") + 1] == f"unix:{env}/state/g1.mon,server,nowait"
    assert sent[sent.index("-serial") + 1] == f"file:{env}/state/console.log"


def test_the_code_cache_is_64_mb_and_only_an_emulated_guest_has_one(env):
    assert qemu_guest.CODE_CACHE_MB == 64
    emulated = make_guest(env).argv
    assert emulated[emulated.index("-accel") + 1] == "tcg,tb-size=64"
    native = make_guest(env, accel="kvm").argv
    assert native[native.index("-accel") + 1] == "kvm"


def test_no_reboot_is_always_there_exactly_once(env, started):
    """-no-reboot is added when absent and not doubled when the caller has it."""
    with make_guest(env):
        started()
    with make_guest(env, machine_args=["-m", "256", "-no-reboot"]):
        started()
    first, second = recorded(env)
    assert first.count("-no-reboot") == 1
    assert second.count("-no-reboot") == 1


def test_console_port_is_a_telnet_listener_on_loopback_that_also_logs(env, started):
    """The serial console listens on 127.0.0.1:PORT and every byte is also appended to the log."""
    guest = make_guest(env, console_port=45678)
    with guest:
        started()
        sent = recorded(env)[0]
    chardev = sent[sent.index("-chardev") + 1]
    assert "host=127.0.0.1,port=45678,server=on,wait=off,telnet=on" in chardev
    assert f"logfile={env}/state/console.log,logappend=on" in chardev
    assert sent[sent.index("-serial") + 1] == "chardev:console0"


@pytest.mark.parametrize("option", ["-accel", "-enable-kvm", "-serial", "-monitor", "--accel"])
def test_options_the_launcher_owns_are_refused(env, option):
    """A caller cannot name the accelerator, serial or monitor: one decision, one place."""
    with pytest.raises(GuestError, match="owns"):
        make_guest(env, machine_args=["-m", "64", option, "x"])


def test_kvm_without_a_usable_device_fails_before_anything_starts(env):
    """kvm needs its device; there is no tcg fall back, no TAP and no process."""
    guest = make_guest(env, accel="kvm", kvm_device=str(env / "no-kvm"))
    with pytest.raises(GuestError, match="no fall back"):
        guest.start()
    assert not (env / "record").exists()
    assert ip_lines(env) == []


def test_kvm_with_a_usable_device_is_the_accelerator(env, started):
    device = env / "kvm"
    device.write_text("")
    with make_guest(env, accel="kvm", kvm_device=str(device)):
        started()
        sent = recorded(env)[0]
    assert sent[sent.index("-accel") + 1] == "kvm"


def test_a_missing_binary_is_reported_by_name(env):
    with pytest.raises(GuestError, match="qemu-system-nowhere is not installed"):
        make_guest(env, binary="qemu-system-nowhere").start()


def test_early_exit_is_seen_at_once_with_its_code(env, monkeypatch):
    """A guest that dies at start (a panic's end) wakes the waiter; there is no time-out to ride."""
    monkeypatch.setenv("STAND_IN_EXIT", "3")
    with make_guest(env) as guest:
        began = time.monotonic()
        assert guest.wait_exit(60) == 3
        assert time.monotonic() - began < 30
        assert not guest.running


def test_wait_exit_times_out_with_none_while_the_guest_runs(env):
    with make_guest(env) as guest:
        assert guest.wait_exit(0.05) is None
        assert guest.running


def test_exit_fileno_becomes_readable_when_the_guest_ends(env):
    """A caller can wait on the exit beside its own sockets."""
    import select

    with make_guest(env) as guest:
        fd = guest.exit_fileno()
        assert select.select([fd], [], [], 0)[0] == []
        os.kill(guest._proc.pid, signal.SIGTERM)
        assert select.select([fd], [], [], 30)[0] == [fd]
        assert guest.wait_exit(0) == -signal.SIGTERM


def test_tap_is_made_before_and_removed_after(env):
    """The TAP exists for the guest's life: down (leftover), up, then down again at stop."""
    guest = make_guest(env)
    with guest:
        lines = ip_lines(env)
        assert any("tuntap add tapg1 mode tap user vagrant" in line for line in lines)
        assert any("addr add 203.0.113.1/30 dev tapg1" in line for line in lines)
        made = len(lines)
    after = ip_lines(env)[made:]
    assert after == ["link set tapg1 down", "tuntap del tapg1 mode tap"]


def test_stop_after_a_failure_leaves_no_process_tap_or_socket(env):
    """An exception in the body still stops the guest, and removes its TAP and monitor socket."""
    guest = make_guest(env)
    seen = []

    def body() -> None:
        with guest:
            seen.append(guest._proc.pid)
            guest.monitor.write_text("")
            raise ZeroDivisionError

    with pytest.raises(ZeroDivisionError):
        body()
    pid = seen[0]
    assert not alive(pid)
    assert not guest.monitor.exists()
    assert ip_lines(env)[-2:] == ["link set tapg1 down", "tuntap del tapg1 mode tap"]


def test_a_start_that_cannot_watch_its_process_leaves_none(env, monkeypatch):
    """The process and its TAP are gone when the pidfd cannot be had."""
    seen = []

    def refuse(pid: int) -> int:
        seen.append(pid)
        raise OSError("no pidfd")

    monkeypatch.setattr(qemu_guest.os, "pidfd_open", refuse)
    with pytest.raises(OSError, match="no pidfd"):
        make_guest(env).start()
    assert not alive(seen[0])
    assert ip_lines(env)[-2:] == ["link set tapg1 down", "tuntap del tapg1 mode tap"]


def test_stop_is_safe_to_repeat_and_before_start(env):
    guest = make_guest(env)
    guest.stop()
    with guest:
        pass
    guest.stop()


def test_the_console_log_outlives_the_process(env, started):
    """What a boot wrote is still there after stop."""
    guest = make_guest(env)
    with guest:
        started()
    assert guest.console_log.read_text() == "boot ok\n"


def test_each_start_writes_a_fresh_log_and_moves_the_old_one_to_the_next_free_number(
    env, started, monkeypatch
):
    """Boot two reads its own log; boot one's is console.log.1, boot two's is console.log.2."""
    guest = make_guest(env)
    for boot in ("one", "two", "three"):
        monkeypatch.setenv("STAND_IN_BOOT", boot)
        with guest:
            started()
    log = guest.console_log
    assert log.read_text() == "boot three\n"
    assert log.with_name("console.log.1").read_text() == "boot one\n"
    assert log.with_name("console.log.2").read_text() == "boot two\n"
    assert not log.with_name("console.log.3").exists()


def test_a_killed_runs_leftovers_are_removed_at_the_next_start(env):
    """The old QEMU (same binary, same monitor socket), its socket and its TAP are gone."""
    guest = make_guest(env)
    guest.monitor.parent.mkdir(parents=True)
    guest.monitor.write_text("stale")
    with subprocess.Popen(
        [str(env / "bin" / "qemu-system-x86_64"), "-m", "9", "-monitor", guest._monitor_arg],
        stdout=subprocess.PIPE,
        text=True,
    ) as old:
        try:
            assert old.stdout.readline().strip() == str(old.pid)
            with guest:
                assert old.wait(timeout=30) == -signal.SIGTERM
                assert guest._proc.pid != old.pid
            assert ip_lines(env)[0] == "link set tapg1 down"
        finally:
            old.kill()


def test_a_process_that_is_not_this_guests_qemu_is_never_touched(env):
    """Same binary but another monitor, or this monitor but another program: both survive."""
    guest = make_guest(env)
    qemu = str(env / "bin" / "qemu-system-x86_64")
    with (
        subprocess.Popen(
            [qemu, "-monitor", f"unix:{env}/state/other.mon,server,nowait"],
            stdout=subprocess.PIPE,
            text=True,
        ) as other_guest,
        subprocess.Popen(
            [sys.executable, "-c", "import signal; signal.pause()", guest._monitor_arg]
        ) as other_program,
    ):
        try:
            other_guest.stdout.readline()
            with guest:
                pass
            assert other_guest.poll() is None
            assert other_program.poll() is None
        finally:
            other_guest.kill()
            other_program.kill()


_QEMU_IMG = """#!/bin/sh
echo "$@" >> "$QEMU_IMG_LOG"
if [ -n "${QEMU_IMG_FAIL:-}" ]; then echo "qemu-img: no good" >&2; exit 1; fi
for last; do :; done
printf 'new overlay\\n' > "$(eval echo \\${$(($# - 1))})"
"""


@pytest.fixture
def qemu_img(env, monkeypatch):
    """A stand-in ``qemu-img`` first on PATH that writes the overlay it is asked for."""
    tool = env / "bin" / "qemu-img"
    tool.write_text(_QEMU_IMG)
    tool.chmod(0o755)
    monkeypatch.setenv("QEMU_IMG_LOG", str(env / "qemu-img.log"))
    monkeypatch.delenv("QEMU_IMG_FAIL", raising=False)
    return tool


def prepare_command(env: Path) -> "list[str]":
    """The unit's ``ExecStartPre`` for the stand-in guest."""
    return [
        sys.executable,
        str(CHECKOUT_ROOT / "scripts" / "bed" / "guests" / "qemu_guest.py"),
        "prepare",
        "--console-log",
        str(env / "state" / "console.log"),
        "--overlay",
        str(env / "state" / "g1.qcow2"),
        "--image",
        str(env / "state" / "image.img"),
        "--size-gb",
        "4",
    ]


def run_prepare(env: Path) -> "subprocess.CompletedProcess[str]":
    (env / "state").mkdir(exist_ok=True)
    return subprocess.run(prepare_command(env), capture_output=True, text=True, check=False)


def test_prepare_makes_the_overlay_anew_over_the_image_and_leaves_no_part(env, qemu_img):
    overlay = env / "state" / "g1.qcow2"
    (env / "state").mkdir()
    overlay.write_text("the disk of the last start\n")
    done = run_prepare(env)
    assert done.returncode == 0, done.stderr
    assert overlay.read_text() == "new overlay\n"
    assert not overlay.with_name("g1.qcow2.part").exists()
    [call] = (env / "qemu-img.log").read_text().splitlines()
    assert call == (f"create -f qcow2 -b {env}/state/image.img -F qcow2 {overlay}.part 4G")


def test_prepare_moves_a_console_log_that_has_text_and_leaves_none(env, qemu_img):
    log = env / "state" / "console.log"
    (env / "state").mkdir()
    log.write_text("the last start\n")
    assert run_prepare(env).returncode == 0
    assert not log.exists()
    assert log.with_name("console.log.1").read_text() == "the last start\n"


def test_a_failing_qemu_img_leaves_no_overlay_and_names_the_file(env, qemu_img, monkeypatch):
    overlay = env / "state" / "g1.qcow2"
    (env / "state").mkdir()
    overlay.write_text("the disk of the last start\n")
    monkeypatch.setenv("QEMU_IMG_FAIL", "1")
    done = run_prepare(env)
    assert done.returncode == 1
    assert str(overlay) in done.stderr
    assert not overlay.exists()
    assert not overlay.with_name("g1.qcow2.part").exists()


def test_a_run_after_prepare_finds_no_console_log_to_move(env, qemu_img, started):
    log = env / "state" / "console.log"
    (env / "state").mkdir()
    log.write_text("the last start\n")
    assert run_prepare(env).returncode == 0
    with make_guest(env):
        started()
    assert sorted(p.name for p in log.parent.glob("console.log*")) == [
        "console.log",
        "console.log.1",
    ]
    assert log.read_text() == "boot ok\n"


def test_eight_rotations_keep_the_five_newest_and_the_newest_has_the_highest_number(tmp_path):
    log = tmp_path / "console.log"
    for n in range(1, 9):
        log.write_text(f"start {n}\n")
        qemu_guest.rotate_console_log(log)
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"console.log.{n}" for n in range(4, 9)]
    assert qemu_guest.KEEP_CONSOLE_LOGS == 5
    assert (tmp_path / "console.log.8").read_text() == "start 8\n"


def test_a_rotation_numbers_from_the_highest_suffix_never_from_a_gap(tmp_path):
    log = tmp_path / "console.log"
    for n in (2, 7):
        (tmp_path / f"console.log.{n}").write_text("old\n")
    log.write_text("new\n")
    qemu_guest.rotate_console_log(log)
    assert (tmp_path / "console.log.8").read_text() == "new\n"
    assert not (tmp_path / "console.log.1").exists()


def test_a_rotation_of_nothing_or_of_an_empty_log_makes_no_file(tmp_path):
    log = tmp_path / "console.log"
    qemu_guest.rotate_console_log(log)
    log.write_text("")
    qemu_guest.rotate_console_log(log)
    assert list(tmp_path.iterdir()) == []


def cli_command(env: Path) -> "list[str]":
    """The unit's command line for the stand-in guest, with a ``sudo`` that only drops ``-n``."""
    sudo = env / "bin" / "sudo"
    sudo.write_text('#!/bin/sh\nshift\nexec "$@"\n')  # no sudo here: the stand-in `ip` needs none
    sudo.chmod(0o755)
    return [
        sys.executable,
        str(CHECKOUT_ROOT / "scripts" / "bed" / "guests" / "qemu_guest.py"),
        "run",
        "--name",
        "g1",
        "--tap",
        "tapg1",
        "--tap-address",
        "203.0.113.1",
        "--tap-user",
        "vagrant",
        "--accel",
        "tcg",
        "--console-log",
        str(env / "state" / "console.log"),
        "--monitor",
        str(env / "state" / "g1.mon"),
        "--",
        "qemu-system-x86_64",
        "-m",
        "64",
    ]


def guests_processes(monitor: Path) -> "list[int]":
    """The pids of every process whose command line names *monitor*."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            argv = qemu_guest._read_argv(int(entry.name)) or []
            if any(str(monitor) in word for word in argv):
                found.append(int(entry.name))
    return found


def test_sigterm_to_the_foreground_command_stops_the_guest_and_cleans_up(env):
    """The unit's stop: the guest ends, the TAP is removed and the command exits 0."""
    with subprocess.Popen(cli_command(env), stdout=subprocess.PIPE, text=True) as proc:
        try:
            guest_pid = int(proc.stdout.readline())
            proc.send_signal(signal.SIGTERM)
            assert proc.wait(timeout=30) == 0
        finally:
            proc.kill()
    assert not alive(guest_pid)
    assert not (env / "state" / "g1.mon").exists()
    assert ip_lines(env)[-2:] == ["link set tapg1 down", "tuntap del tapg1 mode tap"]


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_that_comes_before_the_guest_is_assigned_still_starts_and_stops_it(
    env, monkeypatch, stop
):
    """The signal is sent while the TAP is being made (the stand-in `ip` is held at a known
    point), so before QEMU exists. Then `ip` is released. QEMU must have been started, and be
    gone, and the TAP removed: a handler that raised would end the start with no QEMU, and no
    handler would kill the command."""
    held, release = env / "held", env / "release"
    os.mkfifo(held)
    os.mkfifo(release)
    monkeypatch.setenv("IP_HOLD_ON", "tuntap add")
    monkeypatch.setenv("IP_HELD", str(held))
    monkeypatch.setenv("IP_RELEASE", str(release))
    with subprocess.Popen(
        cli_command(env), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
    ) as proc:
        try:
            with held.open() as reached:
                assert reached.readline() == "held\n"
            proc.send_signal(stop)
            with release.open("w") as let_go:
                let_go.write("go\n")
            assert proc.wait(timeout=30) == 0
            said = proc.stderr.read()
        finally:
            proc.kill()
    assert "g1: qemu-system-x86_64" in said, "QEMU was started (the command prints it then)"
    assert guests_processes(env / "state" / "g1.mon") == []
    assert ip_lines(env)[-2:] == ["link set tapg1 down", "tuntap del tapg1 mode tap"]
    assert not (env / "state" / "g1.mon").exists()


def test_a_stop_signal_wins_over_a_guest_that_ended_with_it():
    """Both are readable at once: the stop is reported (None), not the guest's exit code."""
    ended, ended_write = os.pipe()
    woken, woken_write = os.pipe()

    class Ended:
        def exit_fileno(self) -> int:
            return ended

        def wait_exit(self, timeout: float) -> int:
            return -15

    try:
        os.write(ended_write, b"x")
        assert qemu_guest._wait_for_guest_or_signal(Ended(), woken) == -15
        os.write(woken_write, b"x")
        assert qemu_guest._wait_for_guest_or_signal(Ended(), woken) is None
    finally:
        for fd in (ended, ended_write, woken, woken_write):
            os.close(fd)


def test_the_emulator_does_not_inherit_a_blocked_signal(env, monkeypatch):
    monkeypatch.setenv("STAND_IN_MASK", str(env / "mask"))
    with subprocess.Popen(cli_command(env), stdout=subprocess.PIPE, text=True) as proc:
        try:
            proc.stdout.readline()
            assert signal.SIGTERM not in json.loads((env / "mask").read_text())
            proc.send_signal(signal.SIGTERM)
            assert proc.wait(timeout=30) == 0
        finally:
            proc.kill()


def test_a_second_sigterm_while_the_guest_is_being_stopped_does_not_cut_the_clean_up(
    env, monkeypatch, started
):
    """The stand-in, when told to end, says so and waits to be released: the command is then in
    its clean-up. The second signal goes to it there, and only then is the guest released. If the
    second signal raised or killed, the TAP and the socket would be left."""
    held, release = env / "term-held", env / "term-release"
    os.mkfifo(held)
    os.mkfifo(release)
    monkeypatch.setenv("STAND_IN_TERM_HELD", str(held))
    monkeypatch.setenv("STAND_IN_TERM_RELEASE", str(release))
    with subprocess.Popen(cli_command(env), stdout=subprocess.PIPE, text=True) as proc:
        try:
            assert started() == "started\n", "the stand-in waits for its signal"
            proc.send_signal(signal.SIGTERM)
            with held.open() as reached:
                assert reached.readline() == "terming\n"
            proc.send_signal(signal.SIGTERM)
            with release.open("w") as let_go:
                let_go.write("go\n")
            assert proc.wait(timeout=30) == 0
        finally:
            proc.kill()
    assert guests_processes(env / "state" / "g1.mon") == []
    assert ip_lines(env)[-2:] == ["link set tapg1 down", "tuntap del tapg1 mode tap"]
    assert not (env / "state" / "g1.mon").exists()


def test_a_tap_made_and_then_failed_is_removed(env, monkeypatch):
    """`ip tuntap add` worked and the address step did not: the device stays unless start
    marked it as its own before the attempt."""
    monkeypatch.setenv("IP_FAIL", "addr add")
    guest = make_guest(env)
    with pytest.raises(GuestError, match="could not be made"):
        guest.start()
    assert ip_lines(env)[-2:] == ["link set tapg1 down", "tuntap del tapg1 mode tap"]
    assert guest._proc is None


def test_a_process_with_the_name_and_the_socket_but_another_program_is_never_touched(env):
    """The identity is the real program and an adjacent -monitor pair, not any word that looks
    right: a copy of the emulator in another place, and a socket that is not after -monitor."""
    guest = make_guest(env)
    elsewhere = env / "elsewhere"
    elsewhere.mkdir()
    copy = elsewhere / "qemu-system-x86_64"
    copy.write_text((env / "bin" / "qemu-system-x86_64").read_text())
    copy.chmod(0o755)
    real = str(env / "bin" / "qemu-system-x86_64")
    with (
        subprocess.Popen(
            [str(copy), "-monitor", guest._monitor_arg], stdout=subprocess.PIPE, text=True
        ) as other_place,
        subprocess.Popen(
            [real, "-monitor", "unix:/x", guest._monitor_arg], stdout=subprocess.PIPE, text=True
        ) as not_adjacent,
    ):
        try:
            other_place.stdout.readline()
            not_adjacent.stdout.readline()
            with guest:
                pass
            assert other_place.poll() is None
            assert not_adjacent.poll() is None
        finally:
            other_place.kill()
            not_adjacent.kill()


def _tap_body(text: str) -> str:
    """The shell command inside ``/bin/sh -c '...'`` on the first matching unit line."""
    match = re.search(r"/bin/sh -c '([^']*)'", text)
    assert match, text
    return match.group(1)


def test_tap_commands_equal_the_libs_and_the_units(tmp_path):
    """The launcher's TAP commands are the bytes of guest_tap_up/down and of render_unit."""
    tap = Tap("tapg1", "203.0.113.1")
    lib = (CHECKOUT_ROOT / "scripts/bed/guests/_lib.sh").read_text()
    up_line = next(x for x in lib.splitlines() if x.lstrip().startswith('echo "ExecStartPre=+'))
    down_line = next(x for x in lib.splitlines() if x.lstrip().startswith('echo "ExecStopPost=+'))
    expand = lambda line: line.replace("$1", "tapg1").replace("$2", "203.0.113.1")  # noqa: E731
    assert qemu_guest.tap_up_command(tap, "vagrant") == _tap_body(expand(up_line))
    assert qemu_guest.tap_down_command(tap) == _tap_body(expand(down_line))

    guest = chaos_seed.CHAOS_GUEST
    nic = chaos_seed.guest_nics(guest)[0]
    unit = chaos_seed.render_unit(guest).splitlines()
    up = next(x for x in unit if x.startswith("ExecStartPre=+"))
    down = next(x for x in unit if x.startswith("ExecStopPost=+"))
    assert _tap_body(up) == qemu_guest.tap_up_command(Tap(nic.tap, nic.host_ip), "vagrant")
    assert _tap_body(down) == qemu_guest.tap_down_command(Tap(nic.tap, nic.host_ip))


def test_a_process_whose_program_cannot_be_read_is_never_touched(env, monkeypatch):
    """No fall back to the name in argv[0]: where /proc/PID/exe says nothing, it is not ours.

    The process is a shell whose argv[0] is the emulator's path, so only its program tells.
    """
    guest = make_guest(env)
    qemu = str(env / "bin" / "qemu-system-x86_64")
    monkeypatch.setattr(qemu_guest, "_read_exe", lambda pid: None)
    with subprocess.Popen(
        [qemu, "-c", "echo up; read -r end", "-monitor", guest._monitor_arg],
        executable="/bin/sh",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as old:
        try:
            assert old.stdout.readline() == "up\n"
            assert qemu_guest._read_argv(old.pid)[0] == qemu
            with guest:
                pass
            assert old.poll() is None
        finally:
            old.kill()


@pytest.mark.skipif(
    os.path.realpath("/bin/sh") == os.path.realpath("/bin/bash"), reason="sh is bash here"
)
def test_another_program_running_the_emulator_file_as_its_argument_is_never_touched(env):
    """The emulator here is a `#!/bin/sh` script, and bash is made to run the same file with the
    guest's -monitor pair: the file is argv[1], and the program is not the script's interpreter."""
    script = env / "other" / "qemu-system-x86_64"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\nsleep 60\n")
    script.chmod(0o755)
    guest = make_guest(env, binary=str(script))
    with subprocess.Popen(["/bin/bash", str(script), "-monitor", guest._monitor_arg]) as other:
        try:
            with guest:
                pass
            assert other.poll() is None
        finally:
            other.kill()
