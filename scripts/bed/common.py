"""What the bed's scripts share and that needs nothing else of the project.

Standard library only, and no import of the project: a script that must stay small (the one that
unpacks the kernel headers) reads these without reaching the runner's bring-up or the image store.
"""

import hashlib
import platform
from pathlib import Path


class BedError(RuntimeError):
    """The bed cannot be brought up, or a need is missing; the message says which.

    A failed command carries its ``stdout`` and ``stderr``, because the tools that explain a
    failure (``lab_health.py``'s table, ``ci_apt_install.sh``'s source list) print to stdout.
    """

    def __init__(self, message: str, *, stdout: str = "", stderr: str = "") -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr


def sha256_of(path: Path) -> str:
    """Return the hex sha256 of the file *path*, read in blocks."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def machine_architecture() -> str:
    """Return the image architecture of this machine: ``amd64`` or ``arm64``.

    Raises:
        BedError: The machine is neither.
    """
    machine = platform.machine().lower()
    found = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if found is None:
        raise BedError(f"no base images for the machine type {machine}")
    return found
