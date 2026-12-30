"""A host-local safety timer for a bed test that impairs an interface otto depends on.

A test that impairs the interface otto logs in through trusts the guard otto
builds there. If the guard is wrong, otto can lose the host before its own
``expire`` timer is even launched, and nothing would clear the interface. So
such a test arms this timer FIRST, through its own root shell: a detached
process on the host that deletes the interface's root qdisc, or what otto put
on its receiving side, after a delay, whatever otto does. It looks first, and
deletes only what is otto's: anything else there is somebody's, and is no
danger that the test brought. It is started with :func:`otto.host.daemon.short_launch_command`,
so it survives the test's session. The test cancels it once the interface is
repaired.

The two sides have a timer each, with a name each. :func:`arm` and
:func:`cancel` are the one place that says when a timer is armed and when it is
gone, and :func:`kept_safe` puts a whole test between the two. They take any
host object of otto's, so a test whose own steps run in a subprocess gives them
a host of its probes.

Its sentinel is not otto's ``otto-impair:`` tag, so otto's own timer
cancellation never touches it.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from otto.host.daemon import short_launch_command
from otto.host.host import exec_own
from otto.lifecycle import compensate, held_cancellation
from otto.link.commands import timer_argv, whole_clear_script
from otto.link.hostio import IMPAIR_HOST_TIMEOUT
from otto.link.netem import NetEmImpairer
from otto.link.params import ScopedState
from otto.link.placement import parse_ip_addr
from otto.link.receive import (
    HookKind,
    ReceiveSide,
    ensure_qdiscs_readable,
    filter_command,
    owns_root,
    qdisc_command,
    read_receive_side,
)
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.link.site import Site
from otto.link.sitecore import read_site
from otto.link.timers import confirm_timer, discard_groups, timer_groups
from otto.logger.mode import LogMode
from tests._fixtures.bed_hygiene import argv_pattern, impair_timers_listed

logger = logging.getLogger(__name__)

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

    It runs the script of otto's own expire timer for what the host sends, or
    with *device*, the ``ifb`` device otto uses for what *netdev* receives, the
    one for that side. Unlike otto's it takes any root of otto's, because the
    test may impair a port as well as the whole interface.
    """
    if device is None:
        clear, hook = whole_clear_script(NetEmImpairer(), netdev, any_root=True), ROOT
    else:
        clear = whole_clear_script(NetEmImpairer(), device, source=netdev, any_root=True)
        hook = INGRESS
    return short_launch_command(_sentinel(netdev, hook), timer_argv(clear, delay_s))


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
            tag = _needle(netdev, hook)
            groups = await timer_groups(host)
            tagged = [g for g, ms in groups.items() if any(m.args.startswith(tag) for m in ms)]
            await discard_groups(host, tagged)
            assert not await _is_there(host, netdev, hook), "a process with its tag is still there"
        except Exception as e:  # noqa: BLE001, PERF203 - the next one is cancelled all the same
            failures.append(f"the {hook} safety timer of {host.id}/{netdev}: {e!r}")
    assert not failures, "; ".join(failures)


async def assert_sends_unimpaired(host: Any, netdev: str) -> None:
    """What *host* sends on *netdev* passes nothing that otto would delete.

    That is any netem, whoever's it is, and any root of a kind and handle that
    otto writes: an empty ``prio 1:`` reads as clean, and the safety timer
    deletes it all the same.
    """
    shown = await exec_own(
        host, qdisc_command(netdev), timeout=IMPAIR_HOST_TIMEOUT, log=LogMode.QUIET
    )
    assert shown.is_ok, f"could not read what {netdev} sends through: {shown!r}"
    ensure_qdiscs_readable(shown.output)
    assert "netem" not in shown.output, shown.output
    assert not owns_root(NetEmImpairer(), shown.output), shown.output
    tree = await read_site(host, NetEmImpairer(), Site(host.id, netdev))
    assert tree == ScopedState.clean(), f"{netdev} is not clean: {tree}"


async def _shown(host: Any, command: str) -> str:
    """Return what *command* prints on *host*. No answer to it is a failure."""
    result = await exec_own(host, command, timeout=IMPAIR_HOST_TIMEOUT, log=LogMode.QUIET)
    assert result.is_ok, f"{command} failed on {host.id}: {result!r}"
    return result.output


async def netdev_of(host: Any) -> str:
    """The interface that carries *host*'s lab ``ip``, read off the host's own address table."""
    table = parse_ip_addr(await _shown(host, "ip -o addr show"))
    devs = sorted(dev for dev, ifs in table.items() if any(str(i.ip) == host.ip for i in ifs))
    assert len(devs) == 1, f"{host.id}: {host.ip} is on {devs!r}, not on exactly one interface"
    return devs[0]


def sport_key(port: int) -> str:
    """How ``tc filter show`` prints ``match ip sport <port> 0xffff``: a u32 key at offset 20."""
    return f"match {port:04x}0000/ffff0000 at 20"


def dport_key(port: int) -> str:
    """How ``tc filter show`` prints ``match ip dport <port> 0xffff``."""
    return f"match 0000{port:04x}/0000ffff at 20"


async def assert_loses_all_but_logins(host: Any, netdev: str, port: int) -> None:
    """``tc`` shows 100% loss both ways on *netdev*, with logins to *port* kept out of it.

    That is both trees, the redirect of what the host receives, and an expire timer for each way.
    """
    side = await read_receive_side(host, netdev, strict=True)
    assert side.hook is HookKind.OURS, side
    for device, login in ((netdev, sport_key(port)), (side.device, dport_key(port))):
        shown = await _shown(host, qdisc_command(device))
        assert "prio 1: root" in shown, shown
        assert "loss 100%" in shown, shown
        filters = await _shown(host, filter_command(device, "1:"))
        assert login in filters, filters
    timers = await expire_timers(host)
    assert sorted((timer.netdev, timer.way.value) for timer in timers) == [
        (netdev, "in"),
        (netdev, "out"),
    ], timers


async def assert_unimpaired(host: Any, netdev: str) -> ReceiveSide:
    """Nothing is on *netdev* that otto would delete, and nothing of otto's on the whole *host*.

    Returns the receiving side of *netdev*, which has no redirect and no device.
    """
    side = await read_receive_side(host, netdev, strict=True)
    assert (side.hook, side.info) == (HookKind.NONE, None), f"{netdev} is not clean: {side}"
    await assert_sends_unimpaired(host, netdev)
    assert await expire_timers(host) == []
    found = await host.impairments()
    assert (found.entries, found.unread) == ((), ()), f"{host.id} is not clean: {found}"
    return side


async def expire_timers(host: Any) -> list[Any]:
    """The expire timers of otto's that *host* lists. No answer to that is a failure."""
    listed = await exec_own(host, IMPAIR_PS_COMMAND, timeout=IMPAIR_HOST_TIMEOUT, log=LogMode.QUIET)
    assert listed.is_ok, repr(listed)
    return impair_timers_listed(listed.output, host.id)


@contextlib.asynccontextmanager
async def kept_safe(
    host: Any,
    netdev: str,
    test_bound_s: int,
    clear: Callable[[], Awaitable[object]],
    *,
    sends: bool = True,
) -> AsyncIterator[None]:
    """*netdev* of *host* has a safety timer for each way a test impairs, and is clean at the end.

    That is what it receives, and with *sends* also what it sends. On exit
    *clear* runs, and the host holds no redirect, no device, no timer of
    otto's and no safety timer.

    *clear* would also clear what was there before, whoever put it there. So
    nothing is touched unless the host is clean: neither way of *netdev*
    holds anything that *clear* or a safety timer would delete, and the
    host has nothing of otto's on any other. A set-up that fails cancels what
    it armed, and clears nothing.

    What the safety timers do not restore: they end an impairment, and no more.
    One that finds otto's device already without its tree, or an ingress hook
    without a filter, leaves both. The host then answers as always, and the
    next run refuses to start. A lost host that was repaired only half-way can
    be left like that. Both go by hand: ``tc qdisc del dev <netdev> ingress``,
    then ``ip link del dev`` with the name of the device.
    """
    await refuse_old(host, netdev, ROOT, INGRESS)
    side = await assert_unimpaired(host, netdev)

    armed: list[str] = []
    ready = False
    what = f"the clean-up of {host.id}/{netdev}"

    async def clean_up() -> None:
        if ready:
            await clear()
            # Past here the host is safe. Where it is not, the timers stay and end by
            # themselves.
            assert await read_receive_side(host, netdev, strict=True) == side
            await assert_sends_unimpaired(host, netdev)
        failures: list[str] = []
        try:
            await cancel(host, netdev, *armed)
        except AssertionError as e:
            failures.append(str(e))
        try:
            if left := await expire_timers(host):
                failures.append(f"expire timers are left: {left}")
        except Exception as e:  # noqa: BLE001 - a cancel that failed is named all the same
            failures.append(f"could not list the expire timers: {e!r}")
        assert not failures, "; ".join(failures)

    try:
        # Each is noted first: a launch without an answer may have worked.
        if sends:
            armed.append(ROOT)
            await arm(host, netdev, test_bound_s)
        armed.append(INGRESS)
        await arm(host, netdev, test_bound_s, device=side.device)
        ready = True
        yield
    except BaseException as exc:
        held = held_cancellation(exc)
        try:
            await compensate(clean_up(), deadline=test_bound_s, what=what, held=held)
        except asyncio.CancelledError:
            if held is None:  # it goes on as the cancellation, which hides the test's error
                logger.error(  # noqa: TRY400 - the traceback to show is the one of the test
                    f"{what} was cancelled, after this error of the test", exc_info=exc
                )
            raise
        except Exception:
            logger.exception(f"{what} failed as well, after the error of the test")
        raise
    await compensate(clean_up(), deadline=test_bound_s, what=what)
