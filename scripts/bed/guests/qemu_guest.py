#!/usr/bin/env python3
"""Run one QEMU guest: its TAP, its process, its console log and its clean-up.

Standard library only, no otto import, so a bare system ``python3`` runs it. It has two users:

* a systemd unit on a bed host runs ``qemu_guest.py run ...`` in the foreground, one boot per
  start (the unit says whether another boot follows: a module guest's does not, see
  ``render_launcher_unit`` in ``scripts/render_chaos_guest_seed.py``). The same unit runs
  ``qemu_guest.py prepare ...`` before it, which gives the guest a new disk;
* a Python caller (a test fixture) builds a :class:`GuestProcess` and boots it several times.

The caller owns the machine: its arguments are passed unchanged, and no CPU model, ACPI choice
or network device is added. The launcher owns what must be the same for every guest: the
accelerator, the serial console, the human monitor, ``-no-reboot``, the TAP the caller names, and
what a killed run left behind. A caller that names ``-accel``, ``-serial``, ``-monitor`` or
``-enable-kvm`` itself is refused, so that one decision has one place.

The exit of QEMU is an event: ``wait_exit`` and ``exit_fileno`` rest on a pidfd, never on a
sleep loop.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import itertools
import os
import select
import shlex
import shutil
import signal
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

# What the launcher decides itself; a caller's machine arguments never carry these.
_OWNED_OPTIONS = frozenset({"accel", "enable-kvm", "serial", "monitor"})
_KVM_DEVICE = "/dev/kvm"
# The code cache of an emulated guest. QEMU's default is far larger than a guest of 512 MB uses;
# the launcher owns ``-accel``, so it owns this too.
CODE_CACHE_MB = 64
# How many rotated console logs (``console.log.N``) stay beside the current one.
KEEP_CONSOLE_LOGS = 5


class GuestError(RuntimeError):
    """A guest cannot be started or cleaned up, and the message says why."""


def _rotated_numbers(log: Path) -> list[int]:
    """Return the numbers N of the ``<log>.N`` files that exist, ascending."""
    prefix = f"{log.name}."
    numbers = [
        int(entry.name.removeprefix(prefix))
        for entry in log.parent.iterdir()
        if entry.name.startswith(prefix) and entry.name.removeprefix(prefix).isdigit()
    ]
    return sorted(numbers)


def rotate_console_log(log: Path) -> None:
    """Move a non-empty ``log`` to ``<log>.N`` and keep the newest :data:`KEEP_CONSOLE_LOGS`.

    N is one above the highest number that exists, so the newest log has the highest number and a
    gap left by an earlier removal is never filled. An empty log is deleted and a missing one is
    left alone: a second call right after the first does nothing.
    """
    if not log.exists():
        return
    if log.stat().st_size == 0:
        log.unlink()
        return
    numbers = _rotated_numbers(log)
    log.rename(log.with_name(f"{log.name}.{numbers[-1] + 1 if numbers else 1}"))
    for number in _rotated_numbers(log)[:-KEEP_CONSOLE_LOGS]:
        log.with_name(f"{log.name}.{number}").unlink()


def make_overlay(overlay: Path, image: Path, size_gb: int) -> None:
    """Make ``overlay`` anew over ``image``: under ``<overlay>.part``, then renamed over it.

    The old overlay is removed first, so a failure leaves none and the guest cannot start on a disk
    of an earlier run. A ``qemu-img`` that fails raises :class:`GuestError` naming the overlay.
    """
    part = overlay.with_name(f"{overlay.name}.part")
    overlay.unlink(missing_ok=True)
    part.unlink(missing_ok=True)
    command = ["qemu-img", "create", "-f", "qcow2", "-b", str(image), "-F", "qcow2"]
    try:
        done = subprocess.run(  # noqa: S603 -- fixed program, the caller's own paths
            [*command, str(part), f"{size_gb}G"], capture_output=True, text=True, check=False
        )
    except OSError as exc:
        raise GuestError(f"{overlay}: qemu-img could not run ({exc})") from exc
    if done.returncode != 0:
        part.unlink(missing_ok=True)
        raise GuestError(f"{overlay}: qemu-img failed: {done.stderr.strip() or done.returncode}")
    part.rename(overlay)


@dataclass(frozen=True)
class Tap:
    """A guest's TAP: the device name and the host side's address, a /30 of its own."""

    name: str
    address: str


def tap_up_command(tap: Tap, user: str) -> str:
    """Return the shell command that makes ``tap``, owned by ``user``, up and addressed.

    These are the commands of ``guest_tap_up`` in ``scripts/bed/guests/_lib.sh`` and of
    ``render_unit`` in ``scripts/render_chaos_guest_seed.py``; neither can be called from here, and
    a test holds the three equal.
    """
    return (
        f"ip link del {tap.name} 2>/dev/null; "
        f"ip tuntap add {tap.name} mode tap user {user} && ip link set {tap.name} up "
        f"&& ip addr add {tap.address}/30 dev {tap.name}"
    )


def tap_down_command(tap: Tap) -> str:
    """Return the shell command that removes ``tap`` (``guest_tap_down`` in ``_lib.sh``)."""
    return (
        f"ip link set {tap.name} down 2>/dev/null; "
        f"ip tuntap del {tap.name} mode tap 2>/dev/null; true"
    )


def _read_argv(pid: int) -> list[str] | None:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return [a.decode(errors="replace") for a in raw.split(b"\0") if a]


def _read_exe(pid: int) -> str | None:
    """Return the real path of the program the process runs, or None when it cannot be read."""
    try:
        return os.path.realpath(Path(f"/proc/{pid}/exe").readlink())
    except OSError:
        return None


def _interpreter_of(path: str) -> str | None:
    """Return the real path of the interpreter on the ``#!`` line of the file *path*, or None."""
    try:
        with open(path, "rb") as handle:  # noqa: PTH123 -- plain
            line = handle.readline(256)
    except OSError:
        return None
    if not line.startswith(b"#!"):
        return None
    words = line[2:].decode(errors="replace").split()
    return os.path.realpath(words[0]) if words else None


def _wait_fd(fd: int, timeout: float | None) -> bool:
    """Return whether ``fd`` became readable within ``timeout`` seconds (None waits for ever)."""
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    millis = None if timeout is None else max(0, int(timeout * 1000 + 0.999))
    return bool(poller.poll(millis))


@dataclass
class GuestProcess:
    """One QEMU guest, started and stopped as a unit.

    ``binary`` is a name or path of the emulator; ``machine_args`` are its arguments, passed
    unchanged (``-no-reboot`` is added only when they lack it). ``console_port`` makes the serial
    console a telnet listener on that loopback port; ``None`` writes the serial output to
    ``console_log`` alone. With a listener, everything is also appended to ``console_log``. Each
    start writes a fresh log: an existing one is first moved by :func:`rotate_console_log`.

    ``accel`` is explicit. ``kvm`` raises :class:`GuestError` when the KVM device is not usable;
    nothing falls back to ``tcg``.

    ``elevate`` is the command prefix for the TAP commands: ``None`` means none as root and
    ``sudo -n`` otherwise. ``tap_user`` owns the TAP and defaults to the user running this.
    """

    name: str
    binary: str
    machine_args: Sequence[str]
    tap: Tap
    accel: Literal["kvm", "tcg"]
    console_port: int | None
    console_log: Path
    monitor: Path
    tap_user: str = field(default_factory=getpass.getuser)
    elevate: Sequence[str] | None = None
    kvm_device: str = _KVM_DEVICE
    stop_grace: float = 10.0
    _proc: subprocess.Popen[bytes] | None = field(default=None, init=False, repr=False)
    _pidfd: int | None = field(default=None, init=False, repr=False)
    _tap_made: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        self.monitor = Path(self.monitor).absolute()
        self.console_log = Path(self.console_log).absolute()
        self.machine_args = list(self.machine_args)
        for arg in self.machine_args:
            if arg.startswith("-") and arg.lstrip("-").split("=")[0] in _OWNED_OPTIONS:
                raise GuestError(f"{self.name}: the launcher owns {arg}; leave it out")

    # -- the command ---------------------------------------------------------------------

    @property
    def argv(self) -> list[str]:
        """The whole command: the binary, the caller's arguments, then the launcher's."""
        accel = "-accel", f"tcg,tb-size={CODE_CACHE_MB}" if self.accel == "tcg" else self.accel
        if self.console_port is None:
            serial = ["-serial", f"file:{self.console_log}"]
        else:
            listener = (
                f"socket,id=console0,host=127.0.0.1,port={self.console_port},server=on,"
                f"wait=off,telnet=on,logfile={self.console_log},logappend=on"
            )
            serial = ["-chardev", listener, "-serial", "chardev:console0"]
        argv = [self.binary, *self.machine_args, *accel, *serial, "-monitor", self._monitor_arg]
        if "-no-reboot" not in self.machine_args:
            argv.append("-no-reboot")
        return argv

    @property
    def _monitor_arg(self) -> str:
        return f"unix:{self.monitor},server,nowait"

    # -- start ---------------------------------------------------------------------------

    def start(self) -> None:
        """Remove what a killed run left, then make the TAP and start QEMU.

        This returns when the process exists. The console port and the monitor socket may not
        listen yet, and an argument QEMU refuses shows only as its exit: connect with a retry, and
        watch :meth:`exit_fileno` meanwhile. If this process is killed outright, the guest runs on
        until its next start.
        """
        if self._proc is not None:
            raise GuestError(f"{self.name}: already started")
        if shutil.which(self.binary) is None:
            raise GuestError(f"{self.name}: {self.binary} is not installed")
        if self.accel == "kvm":
            self._check_kvm()
        self._remove_leftovers()
        rotate_console_log(self.console_log)
        self.monitor.parent.mkdir(parents=True, exist_ok=True)
        self.console_log.parent.mkdir(parents=True, exist_ok=True)
        self.console_log.touch()
        # Ours before the attempt: a command that made the device and then failed leaves it, and
        # stop() removes it.
        self._tap_made = True
        try:
            self._run_tap(tap_up_command(self.tap, self.tap_user), check=True)
            self._proc = subprocess.Popen(  # noqa: S603 -- the caller's own command
                self.argv, stdin=subprocess.DEVNULL
            )
            self._pidfd = os.pidfd_open(self._proc.pid)
        except BaseException:
            self.stop()
            raise

    def _check_kvm(self) -> None:
        try:
            os.close(os.open(self.kvm_device, os.O_RDWR))
        except OSError as exc:
            raise GuestError(
                f"{self.name}: accel kvm needs {self.kvm_device} and it is not usable ({exc}); "
                f"there is no fall back to tcg"
            ) from exc

    def _run_tap(self, command: str, *, check: bool) -> None:
        prefix = self.elevate
        if prefix is None:
            prefix = () if os.geteuid() == 0 else ("sudo", "-n")
        done = subprocess.run([*prefix, "/bin/sh", "-c", command], check=False)  # noqa: S603 -- fixed text
        if check and done.returncode != 0:
            raise GuestError(f"{self.name}: the TAP {self.tap.name} could not be made")

    # -- leftovers -----------------------------------------------------------------------

    def _is_ours(self, pid: int) -> bool:
        """Whether process ``pid`` is this guest's QEMU.

        A pid file is no proof, because pids are reused, and a command line alone is no proof,
        because anyone can write one. Two things must hold. The command line has the pair
        ``-monitor VALUE`` with this guest's own monitor socket, which is unique to the guest. And
        the process runs this guest's emulator: the real path of ``/proc/PID/exe`` is the real
        path of the binary, which is what real QEMU is. A process whose ``exe`` cannot be read is
        not ours. An emulator that is a script (the test's stand-in) runs as its interpreter: the
        binary then starts with ``#!``, ``exe`` is that interpreter's real path, and the second
        argument is the binary itself.
        """
        argv = _read_argv(pid)
        if not argv or ("-monitor", self._monitor_arg) not in itertools.pairwise(argv):
            return False
        found = shutil.which(self.binary)
        exe = _read_exe(pid)
        if found is None or exe is None:
            return False
        wanted = os.path.realpath(found)
        if exe == wanted:
            return True
        if _interpreter_of(wanted) != exe or argv[1:2] == []:
            return False
        script = Path(argv[1])
        if not script.is_absolute():
            try:
                script = Path(f"/proc/{pid}/cwd").readlink() / script
            except OSError:
                return False
        return os.path.realpath(script) == wanted

    def _remove_leftovers(self) -> None:
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit() or int(entry.name) == os.getpid():
                continue
            pid = int(entry.name)
            if self._is_ours(pid):
                self._kill_verified(pid)
        self._run_tap(tap_down_command(self.tap), check=False)
        with contextlib.suppress(FileNotFoundError):
            self.monitor.unlink()

    def _kill_verified(self, pid: int) -> None:
        # Hold the process by pidfd, then look again: a pid that was reused between the scan and
        # here no longer matches, and the pidfd can never point at a later process.
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return
        try:
            if not self._is_ours(pid):
                return
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    signal.pidfd_send_signal(fd, sig)
                except ProcessLookupError:
                    return
                except PermissionError as exc:
                    raise GuestError(
                        f"{self.name}: a leftover QEMU (pid {pid}) is not ours to stop"
                    ) from exc
                if _wait_fd(fd, self.stop_grace):
                    return
            raise GuestError(f"{self.name}: a leftover QEMU (pid {pid}) does not end")
        finally:
            os.close(fd)

    # -- the exit ------------------------------------------------------------------------

    def exit_fileno(self) -> int:
        """Return a file descriptor that becomes readable when QEMU ends.

        A caller that also waits on a socket puts it beside that socket in one ``select``.
        """
        if self._pidfd is None:
            raise GuestError(f"{self.name}: not started")
        return self._pidfd

    def wait_exit(self, timeout: float | None) -> int | None:
        """Return QEMU's exit code when it ends within ``timeout`` seconds, else ``None``.

        A signal's number comes back negative. The wait rests on the process's end itself.
        """
        proc = self._proc
        if proc is None or self._pidfd is None:
            raise GuestError(f"{self.name}: not started")
        if proc.returncode is None:
            if not _wait_fd(self._pidfd, timeout):
                return None
            proc.wait()
        return proc.returncode

    @property
    def running(self) -> bool:
        """Whether QEMU has been started and has not ended."""
        return self._proc is not None and self.wait_exit(0) is None

    # -- stop ----------------------------------------------------------------------------

    def stop(self) -> None:
        """Stop QEMU if it runs, then remove the TAP and the monitor socket. Safe to repeat.

        The console log stays.
        """
        proc = self._proc
        if proc is not None and self._pidfd is None:
            # The start was cut off before the process could be watched.
            proc.kill()
            proc.wait()
        elif proc is not None and proc.returncode is None:
            proc.terminate()
            if self.wait_exit(self.stop_grace) is None:
                proc.kill()
                self.wait_exit(None)
        self._proc = None
        if self._pidfd is not None:
            os.close(self._pidfd)
            self._pidfd = None
        if self._tap_made:
            self._run_tap(tap_down_command(self.tap), check=False)
            self._tap_made = False
        with contextlib.suppress(FileNotFoundError):
            self.monitor.unlink()

    def __enter__(self) -> GuestProcess:  # noqa: PYI034 -- no typing_extensions on a bare python3
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


# -- the command line --------------------------------------------------------------------


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run one QEMU guest in the foreground. Everything after -- is the emulator "
        "and its machine arguments, unchanged."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="boot the guest once and stay until it ends")
    run.add_argument("--name", required=True)
    run.add_argument("--tap", required=True, help="the TAP's device name")
    run.add_argument("--tap-address", required=True, help="the host side's address (a /30)")
    run.add_argument("--tap-user", default=None, help="the TAP's owner, the current user if absent")
    run.add_argument("--accel", required=True, choices=("kvm", "tcg"))
    run.add_argument("--console-port", type=int, default=None)
    run.add_argument("--console-log", required=True, type=Path)
    run.add_argument("--monitor", required=True, type=Path)
    run.add_argument("qemu", nargs=argparse.REMAINDER, help="-- BINARY ARGS...")
    prepare = sub.add_parser(
        "prepare", help="move the old console log away and make the guest's disk anew"
    )
    prepare.add_argument("--console-log", required=True, type=Path)
    prepare.add_argument("--overlay", required=True, type=Path)
    prepare.add_argument("--image", required=True, type=Path, help="the overlay's backing image")
    prepare.add_argument("--size-gb", required=True, type=int)
    args = parser.parse_args(argv)
    if args.command == "run":
        args.qemu = args.qemu[1:] if args.qemu[:1] == ["--"] else args.qemu
        if not args.qemu:
            parser.error("name the emulator after --")
    return args


def _ignore(*_: object) -> None:
    """Do nothing, so that a stop signal raises no exception into the start or the clean-up."""


def _wait_for_guest_or_signal(guest: GuestProcess, wake_fd: int) -> int | None:
    """Return QEMU's exit code, or ``None`` when a stop signal came.

    The signal is looked at first: a stop that also ended the guest is a stop, not a failure.
    """
    poller = select.poll()
    poller.register(guest.exit_fileno(), select.POLLIN)
    poller.register(wake_fd, select.POLLIN)
    ended = {fd for fd, _ in poller.poll()}
    if wake_fd in ended:
        return None
    return guest.wait_exit(0)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the guest once (``run``), or make its disk and move its console log (``prepare``).

    SIGTERM or SIGINT stops a running guest and cleans up.
    """
    args = _parse(argv)
    if args.command == "prepare":
        try:
            rotate_console_log(args.console_log)
            make_overlay(args.overlay, args.image, args.size_gb)
        except (GuestError, OSError) as exc:
            print(f"qemu_guest: {exc}", file=sys.stderr)
            return 1
        return 0
    extra = {} if args.tap_user is None else {"tap_user": args.tap_user}
    guest = GuestProcess(
        name=args.name,
        binary=args.qemu[0],
        machine_args=args.qemu[1:],
        tap=Tap(args.tap, args.tap_address),
        accel=args.accel,
        console_port=args.console_port,
        console_log=args.console_log,
        monitor=args.monitor,
        **extra,
    )
    # SIGTERM and SIGINT raise nothing. Their handler does nothing, and the C-level wakeup writes
    # a byte to a pipe the wait polls beside the guest's pidfd. So a signal at any point (while
    # the guest starts, in the wait, or again during the clean-up) cannot cut a step short: the
    # start ends, the wait sees the byte at once, and the clean-up always runs whole. The first
    # signal ends the run with status 0, as a stop of the unit is not a failure. The pipe is
    # there before the handler: a signal between the two would otherwise be taken and never seen.
    wake_read, wake_write = os.pipe()
    os.set_blocking(wake_write, False)
    before_fd = signal.set_wakeup_fd(wake_write, warn_on_full_buffer=False)
    before = {sig: signal.signal(sig, _ignore) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        try:
            guest.start()
            print(f"{args.name}: {shlex.join(guest.argv)}", file=sys.stderr, flush=True)
            code = _wait_for_guest_or_signal(guest, wake_read)
        except GuestError as exc:
            print(f"qemu_guest: {exc}", file=sys.stderr)
            return 1
        finally:
            guest.stop()
    finally:
        for sig, handler in before.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)
        signal.set_wakeup_fd(before_fd)
        os.close(wake_read)
        os.close(wake_write)
    if code is None:  # a stop signal
        return 0
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main())
