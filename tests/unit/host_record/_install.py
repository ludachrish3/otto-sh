"""``installed()``: the one context manager that puts the doubles in place and takes them out.

Each double module exposes ``patches(world, recorder, ledger) -> list[Patch]``;
:data:`DOUBLE_MODULES` lists them. Every patched name is put back on exit,
whatever happened inside.

Inside, time is virtual (:class:`VirtualTime`) unless
``OTTO_HOST_RECORD_REAL_TIME=1``: when the loop has nothing ready, its clock
jumps to the next timer, so every wait otto asks for runs at its real value
in no real time, and never before work that is ready. Every delay otto asks
``asyncio.sleep`` for and every timeout that expires is counted, with its
site. While installed, a socket created,
connected or bound, a name resolved, a process started and a signal sent are
faults, caught by one audit hook per process. The hook cannot be removed: it is
inert outside ``installed()``.

The running loop's selector, ``time`` and ``run_in_executor`` are replaced for
the installed span only, the clock state is the span's own (no state shared
between loops or spans), and all three are put back on exit: a loop the harness
has left is the loop it was. An executor job is a fault: generation runs no
thread. A task or timer a call leaves running is a fault on that call.
"""

import asyncio
import contextlib
import functools
import heapq
import importlib
import linecache
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._ledger import HarnessFault, Ledger
from ._record import Recorder
from ._shell import load_scripts
from ._world import World

DOUBLE_MODULES: tuple[str, ...] = (
    "double_ssh",
    "double_local",
    "double_telnet",
    "double_login",
    "double_ftp",
    "double_nc",
    "double_shell_backend",
)
"""The modules whose ``patches()`` are installed, in order."""

REAL_TIME_ENV = "OTTO_HOST_RECORD_REAL_TIME"

FORBIDDEN_EVENTS = frozenset(
    {
        "socket.__new__",
        "socket.connect",
        "socket.bind",
        "socket.sendto",
        "subprocess.Popen",
        "os.fork",
        "os.posix_spawn",
        "os.exec",
        "os.kill",
        "os.killpg",
        "os.system",
        "os.forkpty",
        "os.spawn",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
    }
)
"""Audit events that reach the outside world."""


@dataclass(frozen=True)
class Patch:
    """Set *name* on *target* to *value* while installed."""

    target: Any
    name: str
    value: Any
    on_exit: Callable[[], None] | None = None
    """Run in ``installed()``'s ``finally``, after this name is restored; a failure is a fault."""


def _owns(target: Any, name: str) -> bool:
    """Whether *name* is *target*'s own attribute rather than inherited (or not knowable)."""
    try:
        return name in vars(target)
    except TypeError:
        return True


def _raw(target: Any, name: str) -> Any:
    """The object stored under *name*: a class's ``staticmethod`` as itself, not unwrapped."""
    try:
        return vars(target)[name]
    except (TypeError, KeyError):
        return getattr(target, name)


@dataclass
class Clock:
    """The waits otto asked for while installed."""

    sleeps: list[tuple[float, str]] = field(default_factory=list)
    """Each delay asked of ``asyncio.sleep``, with the site that asked."""
    expired: list[str] = field(default_factory=list)
    """The site of each timeout that expired."""
    virtual_seconds: float = 0.0
    """How far the virtual clock jumped: the waits that cost no real time."""
    waited_out: list[tuple[str, str, str]] = field(default_factory=list)
    """Each budget of :data:`WAITED_OUT` otto sat out: (function, which wait, budget name)."""
    tasks_before: set[Any] = field(default_factory=set, repr=False)
    """The loop's tasks when the call began: any other still alive at its end was left."""
    timers_before: set[Any] = field(default_factory=set, repr=False)

    @property
    def asked(self) -> float:
        """The delays asked for, summed."""
        return sum(delay for delay, _site in self.sleeps)


class _Audit:
    """The one audit hook of the process, on only while installed."""

    hooked = False
    ledger: Ledger | None = None
    recorder: Recorder | None = None
    where = ""
    """The scenario and call being made, named in a fault the loop itself raises."""
    owner: int | None = None
    """The thread whose loop is installed: the one whose ``time.sleep`` is a fault."""

    @classmethod
    def hook(cls, event: str, args: tuple[Any, ...]) -> None:
        ledger = cls.ledger
        if ledger is None or event not in FORBIDDEN_EVENTS:
            return
        cls.ledger = None  # the fault's own work must not re-enter
        try:
            fault = ledger.fault("audit", f"{event} {_brief(args)}")
        finally:
            cls.ledger = ledger
        raise fault

    @classmethod
    def ensure(cls) -> None:
        if not cls.hooked:
            sys.addaudithook(cls.hook)
            cls.hooked = True


def _brief(args: tuple[Any, ...]) -> str:
    return repr(args)[:120]


@functools.cache
def _resolved(filename: str) -> str:
    return str(Path(filename).resolve())


def _site() -> str:
    """The first frame outside asyncio and this harness: where otto asked."""
    frame = sys._getframe(2)
    here = str(Path(__file__).resolve().parent)
    while frame is not None:
        name = frame.f_code.co_filename
        # Resolved both sides: a relative ``sys.path`` entry leaves one of them relative.
        if not _resolved(name).startswith(here) and f"{os.sep}asyncio{os.sep}" not in name:
            marker = f"{os.sep}src{os.sep}"
            short = name.split(marker, 1)[1] if marker in name else Path(name).name
            return f"{short}:{frame.f_lineno}"
        frame = frame.f_back
    return "?"


@dataclass(frozen=True)
class Wait:
    """One timed wait that ran out: what was awaited and the frames above it."""

    awaited: tuple[str, ...]
    """The name of each coroutine awaited (a task's, or the coroutine's own); ``""`` for a
    bare future, such as a ``shield``."""
    via: str
    """``"wait"`` or ``"wait_for"``: which asyncio call timed it."""
    stack: list[Any]
    """The frames above the wrapper, innermost first."""

    def frame(self, suffix: str, function: str) -> Any:
        """The innermost frame of *function* in the module ending *suffix*, or ``None``."""
        suffix = suffix.replace("/", os.sep)
        for f in self.stack:
            if f.f_code.co_filename.endswith(suffix) and f.f_code.co_name == function:
                return f
        return None


def _names(awaited: Any) -> tuple[str, ...]:
    """The awaited coroutines' names; a set's sorted, so the same wait reads the same."""
    is_set = isinstance(awaited, (set, frozenset))
    items = list(awaited) if isinstance(awaited, (set, list, tuple, frozenset)) else [awaited]
    out = []
    for item in items:
        coro = item.get_coro() if isinstance(item, asyncio.Task) else item
        out.append(getattr(coro, "__name__", "") if asyncio.iscoroutine(coro) else "")
    return tuple(sorted(out)) if is_set else tuple(out)


def _called_from(wait: Wait, suffix: str, inner: str, outer: str) -> bool:
    """Whether the innermost *inner* frame (of the module ending *suffix*) was called by *outer*."""
    frame = wait.frame(suffix, inner)
    return frame is not None and frame.f_back is not None and frame.f_back.f_code.co_name == outer


def _is_read_wait(wait: Wait) -> bool:
    """Whether the wait that ran out is one read's own: the innermost timed frame is
    ``await_within`` called from ``_read_within``, not ``cancel_until_done``'s re-cancel
    wait (a read slow to honour its cancellation is never quiet, nor a budget sat out)."""
    if not wait.stack:
        return False
    inner = wait.stack[0]
    suffix = "otto/host/cancel_safe.py".replace("/", os.sep)
    return (
        inner.f_code.co_filename.endswith(suffix)
        and inner.f_code.co_name == "await_within"
        and _called_from(wait, "otto/host/cancel_safe.py", "await_within", "_read_within")
    )


@dataclass(frozen=True)
class QuietWindow:
    """A read until quiet: its one wait running out is the success it waits for.

    Counted as a delay asked for, never as an expired timeout. *matches* names
    that one wait among the function's waits; any other timed wait in the same
    function that runs out is still an expired timeout.
    """

    suffix: str
    function: str
    why: str
    matches: Callable[[Wait], bool]


QUIET_WINDOWS: tuple[QuietWindow, ...] = (
    QuietWindow(
        "otto/host/telnet.py",
        "_drain_to_quiet",
        "reads the line until a window passes with nothing; its one wait is that read",
        lambda w: w.via == "wait" and _is_read_wait(w),
    ),
    QuietWindow(
        "otto/host/interact.py",
        "_run_bridge",
        "once input has ended, the remote pump reads until the 0.2 s drain window passes; "
        "the pump ends only at the remote's EOF, so the window passing is its normal end",
        lambda w: w.via == "wait" and w.awaited == ("_pump_remote_to_stdout",),
    ),
    QuietWindow(
        "otto/host/console.py",
        "_settle",
        "drains whatever is already on the line for the settle budget; nothing stops it early",
        lambda w: (
            w.via == "wait"
            and _is_read_wait(w)
            and _called_from(w, "otto/host/console.py", "_collect", "_settle")
        ),
    ),
)
"""The reads until quiet, each naming its one wait. The 0.5 s ``wait_for`` on the stdin
reader's ``shield`` in ``_run_bridge`` is not one: a stuck reader thread there is expired."""


@dataclass(frozen=True)
class WaitedOut:
    """A budget otto sits out by design at one site: neither a fault nor a quiet window.

    Its expiry is recorded on the call as the note ``waited-out``, naming
    *function*, which of its waits ran out and the *budget* it sat out (the
    option's name, never a number: the record holds behaviour). *which* names
    the wait; ``None`` for a wait it does not know, which is a harness fault.
    """

    suffix: str
    function: str
    budget: str
    reason: str
    which: Callable[[Wait], str | None]


def _logout_wait(wait: Wait) -> str | None:
    """``logout``'s first-bytes wait (``stop`` is ``bool``), or its wait after Ctrl-D."""
    if not _is_read_wait(wait):
        return None
    collect = wait.frame("otto/host/console.py", "_collect")
    if collect is None or collect.f_back is None or collect.f_back.f_code.co_name != "logout":
        return None
    stop = collect.f_locals.get("stop")
    if stop is bool:
        return "first-bytes"
    code = getattr(stop, "__code__", None)
    if code is not None and code.co_name == "<lambda>" and "classify_tail" in code.co_names:
        return "login-after-eof"
    return None


def _prompt_watch(wait: Wait) -> str | None:
    """``_resync_shell``'s watch for the switch's credential prompt: the frame waits at the
    line that awaits ``io.expect(prompt_re, timeout=_PROMPT_WATCH)``, and nothing else."""
    frame = wait.frame("otto/host/login_proxy.py", "_resync_shell")
    if frame is None:
        return None
    line = linecache.getline(frame.f_code.co_filename, frame.f_lineno)
    if "io.expect(prompt_re" in line and "_PROMPT_WATCH" in line:
        return "prompt-watch"
    return None


WAITED_OUT: tuple[WaitedOut, ...] = (
    WaitedOut(
        "otto/host/console.py",
        "logout",
        "login_timeout",
        "When something other than the client read the line (the login bridge), the line "
        "stays silent and the first-bytes wait before Ctrl-D runs its whole login budget.",
        _logout_wait,
    ),
    WaitedOut(
        "otto/host/login_proxy.py",
        "_resync_shell",
        "_PROMPT_WATCH",
        "After a switch whose hop may ask a password, otto watches for the password prompt "
        "before it probes; when none comes, the watch runs its whole budget (login_proxy.py "
        "documents the cost for every unchallenged switch). Excused: any expiry of that one "
        "watch. It can hide a model that wrongly omits ``Password:`` where the switch then "
        "succeeds anyway (the identity probe afterwards agrees); what catches that is the "
        "world's ``su_asks`` fact and the su model's own tests, not this table. A model that "
        "omits it and refuses is caught by the probe: the shell answers as the old user.",
        _prompt_watch,
    ),
)
"""The budgets otto waits out by design. ``logout``'s first-bytes wait is meant; its
wait after Ctrl-D is recorded too, as ``login-after-eof``, so a silent line there shows.
Its ``_settle`` between them is a quiet window, matched first. ``_resync_shell``'s
prompt watch (``login_proxy._PROMPT_WATCH``) is sat out whenever the switch prints no
prompt; any other wait of ``_resync_shell`` that runs out is a fault."""


def _stack() -> list[Any]:
    """The frames above the wrapper that called :func:`_expired`, innermost first."""
    out, frame = [], sys._getframe(3)
    while frame is not None:
        out.append(frame)
        frame = frame.f_back
    return out


def _expired(clock: Clock, timeout: float, awaited: tuple[str, ...], via: str) -> None:
    """Count a timeout that ran out: a quiet window's as a delay, a budget otto waits out
    as a note on the call, an unknown wait at such a site as a fault, any other as expired."""
    wait = Wait(awaited, via, _stack())
    for window in QUIET_WINDOWS:
        if wait.frame(window.suffix, window.function) is not None and window.matches(wait):
            clock.sleeps.append((float(timeout), _site()))
            return
    for entry in WAITED_OUT:
        if wait.frame(entry.suffix, entry.function) is None:
            continue
        which = entry.which(wait)
        if which is None:
            if _Audit.ledger is not None:
                _Audit.ledger.fault(
                    "waited out", f"{entry.function}: a wait it does not know ran out at {_site()}"
                )
            clock.expired.append(_site())
            return
        clock.waited_out.append((entry.function, which, entry.budget))
        if _Audit.recorder is not None:
            _Audit.recorder.note(
                "waited-out", function=entry.function, wait=which, budget=entry.budget
            )
        return
    clock.expired.append(_site())


def _release_waiter(waiter: "asyncio.Future[None]", *_args: Any) -> None:
    if not waiter.done():
        waiter.set_result(None)


async def _cancel_and_wait(fut: "asyncio.Future[Any]") -> None:
    """Cancel *fut* and wait, on a waiter of its own, until it is done (3.11's helper)."""
    waiter = asyncio.get_running_loop().create_future()
    release = functools.partial(_release_waiter, waiter)
    fut.add_done_callback(release)
    try:
        fut.cancel()
        await waiter
    finally:
        fut.remove_done_callback(release)


async def wait_for_through_311(awaitable: Any, timeout: float | None) -> Any:
    """``asyncio.wait_for`` as Python 3.10 and 3.11 wrote it, on every Python.

    Through 3.11, ``wait_for`` ran its awaitable in a task of its own and waited on a
    separate waiter future that the task's completion (or the timeout's handle)
    released: a loop turn to start the task and another to resume the caller. 3.12
    rewrote it on ``asyncio.timeout`` and awaits the awaitable in the caller's task,
    resuming it directly. otto's concurrent work (a transfer's files racing for pooled
    sessions) then interleaves differently, and the record differed by Python. The
    harness owns time, and owns this one scheduling primitive too: it runs this copy
    of the 3.11 algorithm, so one record holds on every supported Python. The cost: on
    3.12 and later the record shows the 3.11 interleaving of concurrent work; values,
    errors and their causes, and cancellation from outside are 3.11's (the parity test
    states each, against a reference written out, on every Python).
    """
    loop = asyncio.get_running_loop()
    if timeout is None:
        return await awaitable
    if timeout <= 0:
        fut = asyncio.ensure_future(awaitable)
        if fut.done():
            return fut.result()
        await _cancel_and_wait(fut)
        try:
            return fut.result()
        except asyncio.CancelledError as exc:
            raise asyncio.TimeoutError from exc
    waiter = loop.create_future()
    timeout_handle = loop.call_later(timeout, _release_waiter, waiter)
    release = functools.partial(_release_waiter, waiter)
    fut = asyncio.ensure_future(awaitable)
    fut.add_done_callback(release)
    try:
        try:
            await waiter
        except asyncio.CancelledError:
            if fut.done():
                return fut.result()
            fut.remove_done_callback(release)
            await _cancel_and_wait(fut)
            raise
        if fut.done():
            return fut.result()
        fut.remove_done_callback(release)
        await _cancel_and_wait(fut)
        try:
            return fut.result()
        except asyncio.CancelledError as exc:
            raise asyncio.TimeoutError from exc
    finally:
        timeout_handle.cancel()


def _time_patches(clock: Clock) -> list[Patch]:
    sleep, wait = asyncio.sleep, asyncio.wait

    async def counted_sleep(delay: float, result: Any = None) -> Any:
        if delay > 0:
            clock.sleeps.append((float(delay), _site()))
        return await sleep(delay, result)

    async def counted_wait_for(awaitable: Any, timeout: float | None) -> Any:
        awaited = _names(awaitable)
        # Its own expiry is the TimeoutError raised from the cancellation of what it
        # awaited; a TimeoutError the awaited code raised is not.
        try:
            return await wait_for_through_311(awaitable, timeout)
        except asyncio.TimeoutError as exc:
            if timeout is not None and isinstance(exc.__cause__, asyncio.CancelledError):
                _expired(clock, timeout, awaited, "wait_for")
            raise

    async def counted_wait(fs: Any, *, timeout: float | None = None, **kwargs: Any) -> Any:
        awaited = _names(fs)
        done, pending = await wait(fs, timeout=timeout, **kwargs)
        if timeout is not None and not done:
            _expired(clock, timeout, awaited, "wait")
        return done, pending

    return [
        Patch(asyncio, "sleep", counted_sleep),
        Patch(asyncio, "wait_for", counted_wait_for),
        Patch(asyncio, "wait", counted_wait),
    ]


class VirtualTime:
    """One installed span's clock on its loop: a held real base plus the jumps made.

    The real part is held at the moment the span began: time moves only by jumps. A
    loop with nothing ready and a timer due later does not wait: the clock jumps by
    the wait and the timer is due at once. So every jump is the distance between
    deadlines the code asked for, never shortened by the real time the code took, and
    ``Clock.virtual_seconds`` is a function of the code (to float rounding). The state is
    this span's own; :meth:`restore` gives the loop back its own selector, ``time`` and
    ``run_in_executor``. Timers the loop had before the span are set aside for it and
    put back after, so no jump fires them. ``time.monotonic`` itself is not changed.
    """

    NEEDS = ("_selector", "_ready", "_scheduled", "_run_once")

    def __init__(self, loop: asyncio.AbstractEventLoop, clock: Clock, ledger: Ledger) -> None:
        from asyncio.selector_events import BaseSelectorEventLoop

        if not isinstance(loop, BaseSelectorEventLoop) or not all(
            hasattr(loop, n) for n in self.NEEDS
        ):
            raise ledger.fault(
                "virtual time", f"{type(loop).__name__} is not a selector loop with {self.NEEDS}"
            )
        self.loop = loop
        self.clock = clock
        self.ledger = ledger
        self.held = time.monotonic()
        self.offset = 0.0
        self._real_selector: Any = None
        self._own: dict[str, Any] = {}
        self._stashed: list[Any] = []
        """The loop's timers from before the span, set aside so no jump reaches them."""

    def jump(self, timeout: float) -> None:
        """Move the clock to the timer the loop waits for (or *timeout* on, where the loop
        capped its wait), landing on or past it: at a large base, adding *timeout* to the
        offset can round to a moment just short of the timer (or onto it, which the loop
        does not count as due), which the loop would then
        wait for again and again."""
        before = self.now()
        target = before + timeout
        scheduled = getattr(self.loop, "_scheduled", None)
        if scheduled and scheduled[0].when() <= target + 1.0:
            target = max(target, scheduled[0].when())
        self.offset = target - self.held
        # Strictly past it: the loop runs a timer only once ``when < time() + resolution``,
        # and at a large base the resolution rounds away.
        while self.now() <= target:
            self.offset += math.ulp(self.now())  # one step of the sum's own grid
        self.clock.virtual_seconds += self.now() - before

    def now(self) -> float:
        """The virtual time: what the loop's ``time()`` returns while installed."""
        return self.held + self.offset

    def install(self) -> None:
        """Give the loop this clock: its selector, ``time`` and ``run_in_executor``."""
        loop = self.loop
        # Timers set before the span are on the real clock: a jump must not fire them.
        self._stashed = list(loop._scheduled)  # type: ignore[attr-defined]
        loop._scheduled.clear()  # type: ignore[attr-defined]
        self._real_selector = loop._selector  # type: ignore[attr-defined]
        self._own = {n: vars(loop)[n] for n in ("time", "run_in_executor") if n in vars(loop)}
        loop._selector = _VirtualSelector(self, self._real_selector)  # type: ignore[attr-defined]
        loop.time = self.now  # type: ignore[method-assign]
        loop.run_in_executor = self._refuse_executor  # type: ignore[method-assign]

    def restore(self) -> None:
        """Put the loop's own three back: a loop the harness left is the loop it was."""
        loop = self.loop
        loop._selector = self._real_selector  # type: ignore[attr-defined]
        for handle in self._stashed:
            if not handle.cancelled():
                heapq.heappush(loop._scheduled, handle)  # type: ignore[attr-defined]
        self._stashed = []
        for name in ("time", "run_in_executor"):
            if name in self._own:
                setattr(loop, name, self._own[name])
            else:
                vars(loop).pop(name, None)

    def _refuse_executor(self, executor: Any, func: Any, *args: Any) -> Any:
        return _refused_executor(self.ledger)(executor, func, *args)


def _refused_executor(ledger: Ledger) -> Callable[..., Any]:
    """``loop.run_in_executor`` while a call is made, in either clock: a fault naming the job."""

    def refuse(executor: Any, func: Any, *args: Any) -> Any:
        target = getattr(func, "func", func)
        name = getattr(target, "__qualname__", None) or repr(target)
        raise ledger.fault("executor", f"run_in_executor({name}) at {_site()}: no threads")

    return refuse


class _VirtualSelector:
    """The loop's selector while installed: real readiness, virtual waiting.

    The real selector is only ever asked with a timeout of 0: nothing waits for real.
    """

    def __init__(self, virtual: VirtualTime, selector: Any) -> None:
        self._virtual = virtual
        self._real = selector

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def select(self, timeout: float | None = None) -> Any:
        events = self._real.select(0)
        if events or timeout == 0:
            return events
        if timeout is None:
            ledger = _Audit.ledger or self._virtual.ledger
            detail = "the loop would wait forever: nothing is ready and no timer is due"
            if _Audit.where:
                detail = f"{detail} ({_Audit.where})"
            raise ledger.fault("virtual time", detail)
        self._virtual.jump(timeout)
        return []


def _seam_patches(now: Callable[[], float]) -> list[Patch]:
    """The product's own clock seams read the virtual clock while installed."""
    from otto.host import daemon, userland

    return [Patch(userland, "_monotonic", now), Patch(daemon, "clock", now)]


def _refused(ledger: Ledger, name: str, why: str) -> Callable[..., Any]:
    """A stand-in for *name* whose every call is a fault naming the caller."""

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise ledger.fault("real clock", f"{name} reached at {_site()}: {why}")

    return refuse


def current_recorder() -> Recorder:
    """The recorder of the call being made: for scenario code that notes what it saw.

    Outside :func:`installed` there is none, and asking is a harness fault.
    """
    if _Audit.recorder is None:
        raise HarnessFault("current_recorder() outside installed(): no call is being made")
    return _Audit.recorder


def _real_clock_patches(ledger: Ledger) -> list[Patch]:
    """What reads or waits on the real clock: reaching one inside generation is a fault.

    ``time.sleep`` on the installed loop's thread would block for real and
    uncounted (no other thread runs: an executor job is refused in either clock). The
    synchronous ``utils.wait_for`` and the survey's ``_Deadline`` read
    ``time.monotonic`` and would be silently wrong under virtual time.
    """
    from otto import utils
    from otto.host.survey import engine

    real_sleep = time.sleep

    def sleep(seconds: float) -> None:
        if threading.get_ident() == _Audit.owner and seconds > 0:
            raise ledger.fault(
                "real clock", f"time.sleep({seconds}) at {_site()}: generation never waits"
            )
        real_sleep(seconds)

    return [
        Patch(time, "sleep", sleep),
        Patch(utils, "wait_for", _refused(ledger, "utils.wait_for", "it reads the real clock")),
        Patch(engine, "_Deadline", _refused(ledger, "survey _Deadline", "it reads the real clock")),
    ]


def _resolver_patch(ledger: Ledger) -> Patch:
    """``socket.getaddrinfo`` parses a numeric address (``AI_NUMERICHOST``: no lookup, as
    asyncssh's known-hosts match asks); any other call resolves a name: a fault. Its audit
    event does not carry the flags, so the name itself is guarded."""
    import socket

    real = socket.getaddrinfo

    def getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        flags = kwargs.get("flags", args[3] if len(args) > 3 else 0)
        if not flags & socket.AI_NUMERICHOST:
            raise ledger.fault("audit", f"socket.getaddrinfo({host!r}) at {_site()}: a lookup")
        return real(host, port, *args, **kwargs)

    return Patch(socket, "getaddrinfo", getaddrinfo)


def _real_time() -> bool:
    """Whether ``OTTO_HOST_RECORD_REAL_TIME=1``: read through the declared opt-in, which
    the suite's strip of ``OTTO_*`` spares (``tests/_ambient_env.py``)."""
    from tests._ambient_env import ambient

    return ambient(REAL_TIME_ENV) == "1"


def all_patches(
    world: World,
    recorder: Recorder,
    ledger: Ledger,
    clock: Clock,
    *,
    now: Callable[[], float] | None = None,
) -> list[Patch]:
    """Every patch ``installed()`` applies, in order; *now*: the virtual clock the product's
    clock seams read (``None``: the real clock, no seams)."""
    out = [*_time_patches(clock), *([] if now is None else _seam_patches(now))]
    out.extend(_real_clock_patches(ledger))
    out.append(_resolver_patch(ledger))
    for name in DOUBLE_MODULES:
        out.extend(
            importlib.import_module(f"{__package__}.{name}").patches(world, recorder, ledger)
        )
    from . import _observe

    out.extend(_observe.patches(recorder, ledger))
    return out


def _live_timers(loop: asyncio.AbstractEventLoop) -> set[Any]:
    """The loop's timers not cancelled: what would run in a later call if left."""
    return {h for h in getattr(loop, "_scheduled", ()) if not h.cancelled()}


def _callback_name(callback: Any) -> str:
    target = getattr(callback, "func", callback)  # a functools.partial
    return getattr(target, "__qualname__", None) or repr(target)


def _leftovers(loop: asyncio.AbstractEventLoop, clock: Clock) -> tuple[list[Any], list[Any]]:
    """The tasks and timers alive now that were not when the call began."""
    current = asyncio.current_task(loop)
    tasks = [
        t for t in asyncio.all_tasks(loop) - clock.tasks_before if not t.done() and t is not current
    ]
    timers = sorted(_live_timers(loop) - clock.timers_before, key=lambda h: h.when())
    return sorted(tasks, key=lambda t: t.get_name()), timers


def _fault_and_cancel(tasks: list[Any], timers: list[Any], ledger: Ledger) -> None:
    for task in tasks:
        coro = task.get_coro()
        ledger.fault("left running", f"task {_callback_name(coro) if coro else repr(task)}")
        task.cancel()
    for handle in timers:
        ledger.fault("left running", f"timer {_callback_name(handle._callback)}")
        handle.cancel()


async def settle(clock: Clock, ledger: Ledger) -> None:
    """End a call while its doubles are still in place: every task or timer it left alive
    is a fault on it, cancelled, and each cancelled task is awaited to its end here."""
    loop = asyncio.get_running_loop()
    # What the call's own close put on the ready queue (``call_soon``, and whatever those
    # schedule in turn) runs here, inside its row, before leftovers are read.
    await _drain_ready(loop, ledger)
    tasks, _timers = _leftovers(loop, clock)
    _fault_and_cancel(tasks, [], ledger)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    # A cancelled task's own timers went with it; what is left was set by the call itself.
    _fault_and_cancel([], _leftovers(loop, clock)[1], ledger)


MOST_TURNS = 1000
"""How many loop turns a call's end may take to empty the ready queue before it is a fault."""


async def _drain_ready(loop: asyncio.AbstractEventLoop, ledger: Ledger) -> None:
    """Turn the loop until a turn leaves nothing ready; a queue that never empties faults."""
    ready = getattr(loop, "_ready", None)
    for _ in range(MOST_TURNS):
        await asyncio.sleep(0)
        if not ready:
            return
    raise ledger.fault("settle", f"the ready queue was not empty after {MOST_TURNS} turns")


def _left_running(loop: asyncio.AbstractEventLoop, clock: Clock, ledger: Ledger) -> None:
    """The backstop at the boundary: anything still alive (a caller that did not
    :func:`settle`) is a fault, and cancelled."""
    _fault_and_cancel(*_leftovers(loop, clock), ledger)


@contextlib.contextmanager
def installed(
    world: World, recorder: Recorder, ledger: Ledger, *, where: str = ""
) -> Iterator[Clock]:
    """Put every double in place; restore every patched name on exit.

    *where* names the scenario and call, for a fault the loop itself raises.
    """
    if _Audit.ledger is not None:
        raise ledger.fault("installed", "installed() is already in place: it does not nest")
    clock = Clock()
    applied: list[tuple[Patch, Any, bool]] = []
    _Audit.ensure()
    load_scripts()
    loop = asyncio.get_running_loop()
    clock.tasks_before, clock.timers_before = set(asyncio.all_tasks(loop)), _live_timers(loop)
    virtual = None if _real_time() else VirtualTime(loop, clock, ledger)
    try:
        now = None if virtual is None else virtual.now
        patches = all_patches(world, recorder, ledger, clock, now=now)
        if virtual is None:  # the virtual clock refuses executor jobs as it installs
            patches.append(Patch(loop, "run_in_executor", _refused_executor(ledger)))
        for patch in patches:
            owned = _owns(patch.target, patch.name)
            applied.append((patch, _raw(patch.target, patch.name), owned))
            setattr(patch.target, patch.name, patch.value)
        if virtual is not None:
            virtual.install()
        _Audit.owner = threading.get_ident()
        _Audit.ledger, _Audit.recorder, _Audit.where = ledger, recorder, where
        yield clock
    finally:
        _left_running(loop, clock, ledger)
        clock.tasks_before, clock.timers_before = set(), set()  # the loop's, not the record's
        _Audit.ledger, _Audit.recorder, _Audit.where = None, None, ""
        _Audit.owner = None
        if virtual is not None and virtual._real_selector is not None:
            virtual.restore()
        for patch, original, owned in reversed(applied):
            if owned:
                setattr(patch.target, patch.name, original)
            else:
                delattr(patch.target, patch.name)
            if patch.on_exit is not None:
                try:
                    patch.on_exit()
                except Exception as exc:  # noqa: BLE001 -- every teardown runs; a failure is a fault
                    ledger.fault("teardown", f"{patch.name}: {type(exc).__name__}: {exc}")


FLOAT_ROUNDING = 1e-6
"""Equal to float rounding, for a virtual time read back: each jump lands on the clock's
float sum one ``math.ulp`` step past its timer (:meth:`VirtualTime.jump`), and that step
grows with the base (``time.monotonic()``, the machine's uptime): about 2e-9 at 100 days,
1.2e-7 at a base of 1e9 seconds. 1e-6 holds to a base of about 8e9 seconds (250 years)."""

__all__ = [
    "FLOAT_ROUNDING",
    "Clock",
    "HarnessFault",
    "Patch",
    "current_recorder",
    "installed",
    "settle",
]
