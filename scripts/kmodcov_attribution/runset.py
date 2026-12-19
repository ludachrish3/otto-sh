"""runset <attrib arguments>: start one attribution run only when this machine can take it.

Waits, in 5-minute steps, until MemAvailable is at least 1500 MB (saying so after 30
minutes), refuses while any QEMU system emulator is alive (one emulator at a time),
then runs ``attrib`` with the same arguments. Run from the checkout root as
``python3 -m scripts.kmodcov_attribution.runset``.
"""

import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from scripts.kmodcov_attribution import attrib

MEM_AVAILABLE_MIN_MB = 1500
WAIT_STEP_S = 300
MEM_WAIT_WARN_MIN = 30


def mem_available_mb(meminfo: str) -> int:
    """MemAvailable from ``/proc/meminfo`` text, in MB."""
    m = re.search(r"^MemAvailable:\s+(\d+) kB", meminfo, re.MULTILINE)
    if m is None:
        raise ValueError("no MemAvailable line in /proc/meminfo")
    return int(m.group(1)) // 1024


def qemu_alive(commands: "list[str]") -> bool:
    """Whether any process command line (``ps -eo args``) runs a QEMU system emulator."""
    return any("qemu-system" in c.split(" ", 1)[0] for c in commands)


def _commands() -> "list[str]":
    return subprocess.run(
        ["ps", "-eo", "args"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()[1:]


def main(argv: "list[str]") -> int:
    """Wait for memory, refuse beside a live emulator, then run ``attrib`` with *argv*."""
    waited = 0
    while mem_available_mb(Path("/proc/meminfo").read_text()) < MEM_AVAILABLE_MIN_MB:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        print(f"{now} MemAvailable low, waiting ({waited} min)")
        if waited >= MEM_WAIT_WARN_MIN:
            print("MEMLOW_30MIN")
        time.sleep(WAIT_STEP_S)
        waited += WAIT_STEP_S // 60
    alive = [c for c in _commands() if qemu_alive([c])]
    if alive:
        print("a QEMU emulator is alive; not starting:\n" + "\n".join(alive))
        return 3
    usage = shutil.disk_usage("/")
    mem = mem_available_mb(Path("/proc/meminfo").read_text())
    print(f"disk free {usage.free >> 20} MB; MemAvailable {mem} MB")
    return attrib.main(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
