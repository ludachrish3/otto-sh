"""A host-local safety timer for a bed test that impairs an interface otto depends on.

A test that impairs the interface otto logs in through trusts the guard otto
builds there. If the guard is wrong, otto can lose the host before its own
``expire`` timer is even launched, and nothing would clear the interface. So
such a test arms this timer FIRST, through its own root shell: a detached
process on the host that deletes the interface's root qdisc, or what otto put
on its receiving side, after a delay, whatever otto does. It looks first, and
deletes only what is otto's: anything else there is somebody's, and is no
danger that the test brought. It is started with :func:`otto.host.daemon.launch_command`,
so it survives the test's session. The test cancels it once the interface is
repaired.

The two sides have a timer each, with a name each, so a test
that needs both can see that both run.

Its sentinel is not otto's ``otto-impair:`` tag, so otto's own timer
cancellation never touches it.
"""

import shlex

from otto.host.daemon import launch_command
from otto.link.commands import timer_argv, whole_clear_script
from otto.link.netem import NetEmImpairer
from otto.link.receive import qdisc_command
from tests._fixtures.bed_hygiene import argv_pattern

_SENTINEL_PREFIX = "otto-test-guard-safety-"
INGRESS = "ingress"
"""The *hook* of the timer for what an interface receives."""


def sentinel(netdev: str, hook: str = "root") -> str:
    """Return the tag of *netdev*'s safety timer for *hook*, the first word of its command line."""
    return f"{_SENTINEL_PREFIX}{hook}-{netdev}"


def _needle(netdev: str, hook: str) -> str:
    """What only the process of *netdev*'s safety timer for *hook* has in its command line."""
    # With the blank after it, `eth1` is not `eth1.100` too.
    return f"{sentinel(netdev, hook)} "


def arm_command(netdev: str, delay_s: int, *, device: str | None = None) -> str:
    """Return the command, to run as root, that clears *netdev* after *delay_s*.

    It deletes the qdisc on what the host sends, when that is otto's then.
    With *device*, the ``ifb`` device otto uses for what *netdev* receives, it
    runs the script of otto's own expire timer for that side instead.
    """
    if device is not None:
        clear = whole_clear_script(NetEmImpairer(), device, source=netdev)
        return launch_command(sentinel(netdev, INGRESS), timer_argv(clear, delay_s))
    is_ottos = " ".join(
        ["grep -qF", *(f"-e {shlex.quote(mark)}" for mark in NetEmImpairer.own_roots)]
    )
    script = (
        f"sleep {delay_s} && {qdisc_command(netdev)} | {is_ottos} && tc qdisc del dev {netdev} root"
    )
    return launch_command(sentinel(netdev), ["bash", "-c", script])


def probe_command(netdev: str, *, hook: str = "root") -> str:
    """Return a command that exits 0 only while *netdev*'s safety timer for *hook* runs."""
    return f"pgrep -f '{argv_pattern(_needle(netdev, hook))}'"


def cancel_command(netdev: str, *, hook: str = "root") -> str:
    """Return the command, to run as root, that stops *netdev*'s safety timer (idempotent)."""
    return f"pkill -f '{argv_pattern(_needle(netdev, hook))}' || true"
