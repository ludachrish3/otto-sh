"""A host-local safety timer for a bed test that impairs an interface otto depends on.

A test that impairs the interface otto logs in through trusts the guard otto
builds there. If the guard is wrong, otto can lose the host before its own
``expire`` timer is even launched, and nothing would clear the interface. So
such a test arms this timer FIRST, through its own root shell: a detached
process on the host that deletes the interface's root qdisc after a delay,
whatever otto does. It is started with :func:`otto.host.daemon.launch_command`,
so it survives the test's session. The test cancels it in its ``finally``,
after it has repaired the interface.

Its sentinel is not otto's ``otto-impair:`` tag, so otto's own timer
cancellation never touches it.
"""

from otto.host.daemon import launch_command
from tests._fixtures.bed_hygiene import argv_pattern

_SENTINEL_PREFIX = "otto-test-guard-safety-"


def _sentinel(netdev: str) -> str:
    """The process name of the safety timer for *netdev*."""
    return f"{_SENTINEL_PREFIX}{netdev}"


def arm_command(netdev: str, delay_s: int) -> str:
    """Return the command, to run as root, that deletes *netdev*'s root qdisc after *delay_s*."""
    script = f"sleep {delay_s} && tc qdisc del dev {netdev} root"
    return launch_command(_sentinel(netdev), ["bash", "-c", script])


def probe_command(netdev: str) -> str:
    """Return a command that exits 0 only while *netdev*'s safety timer runs."""
    return f"pgrep -f '{argv_pattern(_sentinel(netdev))}'"


def cancel_command(netdev: str) -> str:
    """Return the command, to run as root, that stops *netdev*'s safety timer (idempotent)."""
    return f"pkill -f '{argv_pattern(_sentinel(netdev))}' || true"
