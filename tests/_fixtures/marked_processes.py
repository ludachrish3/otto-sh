"""Find, and end, the processes a test started, by a mark in their start environment."""

import contextlib
import os
import signal
from pathlib import Path


def marked_pids(variable: str, token: str) -> list[int]:
    """Pids whose start environment carries *variable* set to *token*."""
    needle = f"{variable}={token}".encode()
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            with contextlib.suppress(OSError):  # gone since, or not ours to read
                if needle in (entry / "environ").read_bytes():
                    found.append(int(entry.name))
    return found


def kill_marked(variable: str, token: str) -> None:
    """Kill every process :func:`marked_pids` finds."""
    for pid in marked_pids(variable, token):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
