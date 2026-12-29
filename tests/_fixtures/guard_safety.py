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

The two sides have a timer each, with a name each. :func:`arm` and
:func:`cancel` are the one place that says when a timer is armed and when it is
gone. They take any host object of otto's, so a test whose own steps run in a
subprocess gives them a host of its probes.

Its sentinel is not otto's ``otto-impair:`` tag, so otto's own timer
cancellation never touches it.
"""

import shlex
from typing import Any

from otto.host.daemon import launch_command
from otto.host.host import exec_own
from otto.lifecycle import compensate
from otto.link.commands import timer_argv, whole_clear_script
from otto.link.hostio import IMPAIR_HOST_TIMEOUT
from otto.link.netem import NetEmImpairer
from otto.link.receive import qdisc_command
from otto.link.timers import confirm_timer, discard_launched
from otto.logger.mode import LogMode
from tests._fixtures.bed_hygiene import argv_pattern

_SENTINEL_PREFIX = "otto-test-guard-safety-"
ROOT = "root"
"""The *hook* of the timer for what an interface sends."""
INGRESS = "ingress"
"""The *hook* of the timer for what an interface receives."""

_PGREP_NONE = 1
"""The exit status of ``pgrep`` when no process matches. A higher one is an error of its own."""


def _sentinel(netdev: str, hook: str) -> str:
    """Return the tag of *netdev*'s safety timer for *hook*, the first word of its command line."""
    return f"{_SENTINEL_PREFIX}{hook}-{netdev}"


def _needle(netdev: str, hook: str) -> str:
    """What only the process of *netdev*'s safety timer for *hook* has in its command line."""
    # With the blank after it, `eth1` is not `eth1.100` too.
    return f"{_sentinel(netdev, hook)} "


def _delay_s(test_bound_s: int) -> int:
    """How long the safety timer of a test sleeps that is ended after *test_bound_s*.

    Twice that: once for the test, which can impair the interface until its
    last moment, and once for the clean-up after it. A timer that came due
    earlier would be gone when a slow test impairs the interface. It would also
    clear what otto's own ``expire`` timer has to clear, and so hide from a
    test which waits for that one that it does not work.
    """
    return 2 * test_bound_s


def _arm_command(netdev: str, delay_s: int, *, device: str | None = None) -> str:
    """Return the command, to run as root, that clears *netdev* after *delay_s*.

    It deletes the qdisc on what the host sends, when that is otto's then.
    With *device*, the ``ifb`` device otto uses for what *netdev* receives, it
    runs the script of otto's own expire timer for that side instead.
    """
    if device is not None:
        clear = whole_clear_script(NetEmImpairer(), device, source=netdev)
        return launch_command(_sentinel(netdev, INGRESS), timer_argv(clear, delay_s))
    is_ottos = " ".join(
        ["grep -qF", *(f"-e {shlex.quote(mark)}" for mark in NetEmImpairer.own_roots)]
    )
    script = (
        f"sleep {delay_s} && {qdisc_command(netdev)} | {is_ottos} && tc qdisc del dev {netdev} root"
    )
    return launch_command(_sentinel(netdev, ROOT), ["bash", "-c", script])


async def _is_there(host: Any, netdev: str, hook: str) -> bool:
    """Whether any process on *host* has the tag of *netdev*'s safety timer for *hook*.

    One that is being launched has it too. No answer to that is a failure.
    """
    probe = f"pgrep -f '{argv_pattern(_needle(netdev, hook))}'"
    found = await exec_own(host, probe, timeout=IMPAIR_HOST_TIMEOUT, log=LogMode.QUIET)
    assert found.retcode in (0, _PGREP_NONE), (
        f"could not look for the {hook} safety timer of {host.id}/{netdev}: {found!r}"
    )
    return found.retcode == 0


async def refuse_old(host: Any, netdev: str, *hooks: str) -> None:
    """Fail when a safety timer of an earlier run for one of *hooks* is still on *host*.

    It would come due too early, and pass for the new one. Whoever calls this
    does it before anything that cancels: the old timer may be all that still
    clears what the earlier run left on *netdev*. It also comes before the
    check that *netdev* is clean, because only this error says what to do.
    """
    for hook in hooks:
        assert not await _is_there(host, netdev, hook), (
            f"the {hook} safety timer of an earlier run is still on {host.id}/{netdev}. It clears "
            f"what that run may have left there, or may still do there, and ends by itself. Wait "
            f"for that: `pgrep -af '{argv_pattern(_needle(netdev, hook))}'` shows its `sleep`"
        )


async def confirm(host: Any, netdev: str, *hooks: str) -> None:
    """Wait until *netdev*'s safety timers for *hooks* are asleep on *host*.

    A process with the tag is not enough: that is there before the timer is,
    and stays a moment when it could not start.
    """

    async def never_early() -> bool:
        return False  # nothing is impaired yet, so no timer can be done already

    for hook in hooks:
        await confirm_timer(host, _sentinel(netdev, hook), known=(), seen=[], cleared=never_early)


async def arm(host: Any, netdev: str, test_bound_s: int, *, device: str | None = None) -> None:
    """Start a safety timer for *netdev* on *host*, and see it asleep.

    *test_bound_s* is where the test is ended whatever it does; how long the
    timer lasts follows from it.

    It is the one for what *netdev* sends, or with *device*, otto's ``ifb``
    device for *netdev*, the one for what it receives (:data:`INGRESS`). An old
    one would pass for it: :func:`refuse_old` comes first.

    An interrupt waits until the timer is accounted for. Whoever calls this
    cancels the timer also when this fails, because a launch without an answer
    may have worked. Whoever closes *host* before the test impairs anything
    calls :func:`confirm` once more, over a new session.
    """
    hook = ROOT if device is None else INGRESS
    what = f"the {hook} safety timer of {host.id}/{netdev}"

    async def launch_and_confirm() -> None:
        launch = _arm_command(netdev, _delay_s(test_bound_s), device=device)
        launched = await exec_own(
            host, launch, sudo=True, timeout=IMPAIR_HOST_TIMEOUT, log=LogMode.QUIET
        )
        assert launched.is_ok, f"could not start {what}: {launched!r}"
        await confirm(host, netdev, hook)

    await compensate(launch_and_confirm(), deadline=test_bound_s, what=what)


async def cancel(host: Any, netdev: str, *hooks: str) -> None:
    """Kill *netdev*'s safety timers for *hooks* on *host*, and see each one gone.

    One that is not there is no failure. Each is tried, whatever happened to
    the one before, and then all failures are raised as one.
    """
    failures: list[str] = []
    for hook in hooks:
        try:
            await discard_launched(host, _sentinel(netdev, hook), known=(), seen=[])
            assert not await _is_there(host, netdev, hook), "a process with its tag is still there"
        except Exception as e:  # noqa: BLE001, PERF203 - the next one is cancelled all the same
            failures.append(f"the {hook} safety timer of {host.id}/{netdev}: {e!r}")
    assert not failures, "; ".join(failures)
