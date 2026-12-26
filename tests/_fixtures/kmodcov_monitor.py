"""The QEMU human monitor of a kmodcov guest: what each CPU is doing, and the guest's own tasks.

Standard library only and self-contained, because it also runs on another machine: the
guests' monitor sockets are on ``test1``, so the lanes send this file's text there and run
it with ``python3 -c`` (:func:`main`). ``scripts/kmodcov_attribution`` imports it and talks
to a guest on its own machine.
"""

import contextlib
import re
import socket
import sys
import time
from pathlib import Path

SAMPLES = 3
"""How often each CPU's registers are read: one reading cannot tell a loop from a stop."""


class Monitor:
    """The QEMU human monitor on a unix socket."""

    def __init__(self, path: Path) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(str(path))
        self.sock.settimeout(3)
        self.read()

    def read(self) -> str:
        """Return what the monitor printed up to its next prompt, or until it is quiet."""
        buf = b""
        with contextlib.suppress(socket.timeout):
            while True:
                d = self.sock.recv(65536)
                if not d:
                    break
                buf += d
                if buf.endswith(b"(qemu) "):
                    break
        return buf.decode("latin1")

    def cmd_until_prompt(self, command: str, ceiling_s: float) -> str:
        """Send a synchronous command and wait for the prompt that follows it, up to *ceiling_s*.

        Whatever the monitor printed before the command (a late prompt after a
        command whose read ended on quiet) is drained first, so it cannot end the
        wait early. A command still running at the ceiling is an OSError
        (``TimeoutError``).
        """
        self._drain()
        self.sock.sendall(command.encode() + b"\n")
        deadline = time.monotonic() + ceiling_s
        buf = b""
        while not buf.endswith(b"(qemu) "):
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"no monitor prompt {ceiling_s:.0f} s after {command!r}")
            self.sock.settimeout(left)
            d = self.sock.recv(65536)
            if not d:
                raise ConnectionError(f"the monitor closed during {command!r}")
            buf += d
        self.sock.settimeout(3)
        return f"### {command}\n" + buf.decode("latin1")

    def _drain(self) -> None:
        """Discard what the monitor has already sent, without waiting for more."""
        self.sock.setblocking(False)
        try:
            while self.sock.recv(65536):
                pass
        except BlockingIOError:
            pass
        finally:
            self.sock.settimeout(3)

    def cmd(self, command: str, wait: float = 0.3) -> str:
        """Send one command and return its output behind a ``### <command>`` line."""
        self.sock.sendall(command.encode() + b"\n")
        time.sleep(wait)
        return f"### {command}\n" + self.read()

    def close(self) -> None:
        """Close the socket; QEMU keeps running."""
        self.sock.close()


def register_samples(mon: Monitor, *, pause_s: float = 2.0) -> "list[str]":
    """Return each CPU's registers, read :data:`SAMPLES` times with *pause_s* between."""
    out = []
    for _ in range(SAMPLES):
        out.append(mon.cmd("info cpus"))
        for cpu in (0, 1):
            out.append(mon.cmd(f"cpu {cpu}"))
            out.append(mon.cmd("info registers", 1.0))
        time.sleep(pause_s)
    return out


def list_tasks(mon: Monitor) -> str:
    """Have the kernel print its tasks to its console, through the serial line.

    A break and then the key, since several of the kernels have no keyboard driver. The
    console is a telnet listener on this machine, whose port QEMU itself names.
    """
    said = mon.cmd("info chardev")
    found = re.search(r"^con0: .*127\.0\.0\.1:(\d+)", said, re.MULTILINE)
    if found is None:
        raise ConnectionError(f"QEMU names no console port: {said!r}")
    with socket.create_connection(("127.0.0.1", int(found.group(1))), timeout=5) as console:
        said += mon.cmd("chardev-send-break con0")
        console.sendall(b"t")
        # The list is long and the line is slow; QEMU's log has it, not this connection.
        time.sleep(5)
    return said


def main(argv: "list[str]") -> int:
    """Print the register samples of the guest on socket *argv[0]*.

    With ``sysrq`` as *argv[1]* the guest is then told to list its tasks, which it prints
    to its own console, so the list is in the console log and not in this output.
    """
    mon = Monitor(Path(argv[0]))
    try:
        sys.stdout.write("".join(register_samples(mon)))
        if argv[1:] == ["sysrq"]:
            sys.stdout.write(list_tasks(mon))
    finally:
        mon.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
