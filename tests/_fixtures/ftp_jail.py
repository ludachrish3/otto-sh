"""The chrooted ftp server on test3, as its provisioning script states it.

The port, the jail root and the writable directory's name are stated once,
in ``tests/_fixtures/guest/ftp_jail.sh``; this reads them off its text.
"""

import functools
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from tests._fixtures.paths import TESTS_ROOT

SCRIPT = TESTS_ROOT / "_fixtures" / "guest" / "ftp_jail.sh"
"""The script that provisions the server, and the one statement of its values."""

_NAMES = ("PORT", "JAIL_ROOT", "WRITABLE")


@dataclass(frozen=True)
class FtpJail:
    """The chrooted server's values."""

    port: int
    """The port the server listens on."""

    root: PurePosixPath
    """The host directory holding one chroot root per login, ``<root>/<login>``."""

    writable: str
    """The name of the login's own directory inside its chroot root."""


def jail_settings(text: str) -> FtpJail:
    """The values *text*'s assignments state, each exactly once.

    Raises:
        ValueError: a value is assigned no times or more than once.
    """
    found: "dict[str, list[str]]" = {name: [] for name in _NAMES}
    for match in re.finditer(r"^([A-Z_]+)=(\S+)$", text, re.MULTILINE):
        if match.group(1) in found:
            found[match.group(1)].append(match.group(2))
    wrong = [name for name, values in found.items() if len(values) != 1]
    if wrong:
        raise ValueError(f"{SCRIPT.name} must assign each of {wrong} exactly once")
    return FtpJail(
        port=int(found["PORT"][0]),
        root=PurePosixPath(found["JAIL_ROOT"][0]),
        writable=found["WRITABLE"][0],
    )


@functools.cache
def ftp_jail() -> FtpJail:
    """The values :data:`SCRIPT` states."""
    return jail_settings(SCRIPT.read_text(encoding="utf-8"))
